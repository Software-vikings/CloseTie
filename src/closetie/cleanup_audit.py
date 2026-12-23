"""Forensic cleanup and migration audit pack (offline).

`closetie cleanup-audit --in DIR --period-end D --lock-date D --company NAME --out DIR`

Reads four CSV exports (trial_balance, general_ledger, ar_aging, ap_aging), runs eleven forensic checks, and writes
findings, draft adjusting journal entries (never posted, always balanced), a before/after trial balance, a JSON
summary and one printable HTML report. Standard library only, deterministic, no network. Anything ambiguous is
flagged for a person; only exact reclasses and exact reversals are drafted.
"""
from __future__ import annotations

import html
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

from .how_to_fix import HOW_TO_FIX
from .provenance import csv_record, footer_html, run_timestamp
from .findings import BLOCK, FINDING_FIELDS, INFO, WARN, Finding, summarize, write_json
from .money import q, to_decimal, to_money
from .tabular import InputError, parse_date, read_csv, write_csv

STATUS = "DRAFT - REQUIRES REVIEWER APPROVAL"
AP_VOID_NOTE = " (preferred in QBO/Xero: void duplicate bill so AP sub-ledger stays tied; JE shown for TB impact)"
FINDING_OUT_FIELDS = tuple(FINDING_FIELDS) + ("dollar_impact",)
AJE_FIELDS = ("aje_id", "date", "account", "debit", "credit", "memo", "finding_code", "status")
TB_OUT_FIELDS = ("account", "account_type", "unadjusted_net", "aje_adjustment", "adjusted_net")
BUCKETS = ("current", "d_1_30", "d_31_60", "d_61_90", "d_90_plus")
ZERO = Decimal("0.00")

UNDEPOSITED_DAYS_WARN = 30
AGED_DAYS_BLOCK = 60          # Undeposited Funds escalates to BLOCK; bank/card uncleared items are flagged beyond it

RE_OBE = re.compile(r"opening balance( equity)?", re.I)
RE_RE = re.compile(r"retained earnings", re.I)
RE_UF = re.compile(r"undeposited funds", re.I)
RE_SUSPENSE = re.compile(r"suspense|uncategori[sz]ed|ask my accountant", re.I)
RE_CLEARING = re.compile(r"clearing", re.I)
CLEARED_TRUE = {"y", "yes", "true", "1", "x", "r", "c", "cleared", "reconciled"}

# Risk grade: points = 10 per block + 2 per warn. A trial balance that does not balance is always an F.
POINTS = {BLOCK: to_decimal("10"), WARN: to_decimal("2"), INFO: to_decimal("0")}
GRADE_LIMITS = (("A", 2), ("B", 8), ("C", 20), ("D", 40), ("E", 70))
SEVERITY_RANK = {BLOCK: 0, WARN: 1, INFO: 2}
# detail lines of an account-level finding: shown in the register, not added again to the dollar exposure
DETAIL_CODES = {"UNDEPOSITED_ITEM", "DIRECT_SUBLEDGER_JE"}
RE_JE_REF = re.compile(r"^(AJE|JE|JNL|GJ|JV)[-_ #]?\d", re.I)
POSSIBLE_DUP_DAYS = 3


@dataclass
class Exc:
    finding: Finding
    impact: Decimal = ZERO


@dataclass
class Aje:
    aje_id: str
    when: date
    code: str
    lines: list = field(default_factory=list)   # (account, debit, credit, memo)


# ------------------------------------------------------------------ reading
def _money(raw, fname: str, row: int, col: str) -> Decimal:
    s = (raw or "").strip()
    if not s:
        return ZERO
    try:
        return to_money(s)
    except ValueError as exc:
        raise InputError(f"{fname} row {row}: {col}: {exc}") from None


def _date(raw, fname: str, row: int, col: str) -> date:
    s = (raw or "").strip()
    if len(s) > 10 and s[10] in "T ":          # 2026-11-12T09:30:00 or "2026-11-12 09:30"
        s = s[:10]
    try:
        return parse_date(s)
    except ValueError as exc:
        raise InputError(f"{fname} row {row}: {col}: {exc}") from None


def _norm_name(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).split())


def _load_tb(path: Path):
    rows = read_csv(path, required=("account", "account_type", "debit", "credit"))
    accounts: dict[str, dict] = {}
    tot_d = tot_c = ZERO
    for r in rows:
        name = r["account"]
        if not name:
            raise InputError(f"trial_balance.csv row {r['_row']}: account is empty")
        d, c = _money(r["debit"], "trial_balance.csv", r["_row"], "debit"), _money(r["credit"], "trial_balance.csv", r["_row"], "credit")
        tot_d += d
        tot_c += c
        a = accounts.setdefault(name, {"type": r["account_type"], "net": ZERO, "row": r["_row"]})
        a["net"] += d - c
    return accounts, tot_d, tot_c


def _load_gl(path: Path):
    rows = read_csv(path, required=("date", "txn_id", "account", "debit", "credit"),
                    optional=("name", "memo", "cleared", "created_date"))
    out = []
    for r in rows:
        n = r["_row"]
        out.append({
            "row": n, "date": _date(r["date"], "general_ledger.csv", n, "date"), "txn_id": r["txn_id"], "account": r["account"],
            "name": r["name"], "memo": r["memo"], "cleared": r["cleared"].strip().lower() in CLEARED_TRUE,
            "created": _date(r["created_date"], "general_ledger.csv", n, "created_date") if r["created_date"].strip() else None,
            "net": _money(r["debit"], "general_ledger.csv", n, "debit") - _money(r["credit"], "general_ledger.csv", n, "credit"),
            "debit": _money(r["debit"], "general_ledger.csv", n, "debit"),
            "credit": _money(r["credit"], "general_ledger.csv", n, "credit"),
        })
        if not r["txn_id"] or not r["account"]:
            raise InputError(f"general_ledger.csv row {n}: txn_id and account are required")
    return out


def _load_aging(path: Path, key: str, fname: str):
    rows = read_csv(path, required=(key, "total"), optional=BUCKETS)
    entries, footing, stated_total = [], [], None
    for r in rows:
        n = r["_row"]
        total = _money(r["total"], fname, n, "total")
        if r[key].strip().lower() in ("total", "totals", "grand total"):
            stated_total = total
            continue
        cells = [_money(r[b], fname, n, b) for b in BUCKETS]
        if any(r[b].strip() for b in BUCKETS) and sum(cells) != total:
            footing.append((r[key], n, total, sum(cells)))
        entries.append((r[key], total, n))
    return entries, sum((e[1] for e in entries), ZERO), stated_total, footing


def _is_type(account_type: str, *words: str) -> bool:
    t = account_type.strip().lower()
    return any(t.startswith(w) for w in words)


def _is_ar(name: str, a: dict) -> bool:
    """Accounts receivable by type, or (Xero exports type it "Current Asset") by its name."""
    return _is_type(a["type"], "accounts receivable", "ar") or _norm_name(name) == "accounts receivable"


def _is_ap(name: str, a: dict) -> bool:
    return _is_type(a["type"], "accounts payable", "ap") or _norm_name(name) == "accounts payable"


def fmt(v: Decimal) -> str:
    v = q(v)
    return f"({abs(v):,.2f})" if v < 0 else f"{v:,.2f}"


def side(v: Decimal) -> str:
    """A balance with its side: 18,750.00 Cr."""
    if q(v) == 0:
        return "0.00"
    return f"{abs(q(v)):,.2f} {'Dr' if v > 0 else 'Cr'}"


# ------------------------------------------------------------------ the audit
def audit(tb_path: Path, gl_path: Path, ar_path: Path, ap_path: Path, period_end: date, lock_date: date) -> dict:
    accounts, tot_d, tot_c = _load_tb(tb_path)
    gl_all = _load_gl(gl_path)
    gl = [g for g in gl_all if g["date"] <= period_end]          # rows dated after the period end are not part of this close
    gl_ignored = len(gl_all) - len(gl)
    ar_entries, ar_total, ar_stated, ar_foot = _load_aging(ar_path, "customer", "ar_aging.csv")
    ap_entries, ap_total, ap_stated, ap_foot = _load_aging(ap_path, "vendor", "ap_aging.csv")

    exc: list[Exc] = []
    ajes: list[Aje] = []

    def add(code, severity, message, ref="", row=None, impact=ZERO):
        exc.append(Exc(Finding(code, severity, message, ref, row), q(abs(impact))))

    def new_aje(code: str, lines: list) -> Aje:
        lines = sorted(lines, key=lambda ln: ln[2] > 0)    # debit lines first, then credit lines (stable)
        a = Aje(f"AJE-{len(ajes) + 1:03d}", period_end, code, lines)
        if sum((ln[1] for ln in lines), ZERO) != sum((ln[2] for ln in lines), ZERO):   # invariant: never emit an unbalanced entry
            raise ValueError(f"{a.aje_id} does not balance")
        ajes.append(a)
        return a

    # 1. trial balance equilibrium
    diff = tot_d - tot_c
    by_txn: dict[str, list] = {}
    for g in gl:
        by_txn.setdefault(g["txn_id"], []).append(g)
    unbalanced = {t: sum((r["net"] for r in rows), ZERO) for t, rows in by_txn.items() if sum((r["net"] for r in rows), ZERO) != 0}
    gl_balances = bool(gl) and not unbalanced
    if diff != 0:
        msg = (f"Trial balance debits {fmt(tot_d)} and credits {fmt(tot_c)} differ by {fmt(diff)}; "
               "find the one-sided or half-imported entry before anything else.")
        if gl_balances:
            msg += (" Every general ledger transaction through the period end balances, so look for a missing or truncated account row "
                    "or a corrupted opening balance in trial_balance.")
        add("TB_OUT_OF_BALANCE", BLOCK, msg, "trial_balance", None, diff)

    # 10. every general ledger transaction balances on its own
    for txn, gap in unbalanced.items():
        rows = by_txn[txn]
        add("UNBALANCED_GL_TXN", BLOCK, f"{txn} dated {', '.join(sorted({str(r['date']) for r in rows}))} ({', '.join(dict.fromkeys(r['account'] for r in rows))}): "
            f"debits {fmt(sum((r['debit'] for r in rows), ZERO))} and credits {fmt(sum((r['credit'] for r in rows), ZERO))} differ by {fmt(gap)}.",
            txn, rows[0]["row"], gap)

    # 2. Opening Balance Equity
    re_name = next((n for n in accounts if RE_RE.search(n)), "Retained Earnings")
    for name, a in accounts.items():
        if RE_OBE.search(name) and a["net"] != 0:
            net = a["net"]
            add("OBE_NONZERO", BLOCK, f"{name} holds {side(net)}: a migration or opening-balance entry was never "
                f"reclassified. Draft AJE reclasses it to {re_name}, pending partner sign-off.", name, a["row"], net)
            memo = f"Reclass {name} to {re_name} - PENDING PARTNER SIGN-OFF"
            new_aje("OBE_NONZERO", [(name, max(-net, ZERO), max(net, ZERO), memo), (re_name, max(net, ZERO), max(-net, ZERO), memo)])

    # 3. Undeposited Funds
    uf_items = [g for g in gl if RE_UF.search(g["account"]) and not g["cleared"] and g["net"] != 0
                and (period_end - g["date"]).days > UNDEPOSITED_DAYS_WARN]
    for g in uf_items:
        age = (period_end - g["date"]).days
        sev = BLOCK if age > AGED_DAYS_BLOCK else WARN
        add("UNDEPOSITED_ITEM", sev, f"Uncleared {side(g['net'])} in {g['account']} for {age} days ({g['name'] or 'no name'}): "
            "match it to a bank deposit or find out why it was never deposited.", g["txn_id"], g["row"], g["net"])
    for name, a in accounts.items():
        if RE_UF.search(name):
            mine = [g for g in uf_items if g["account"] == name]
            if a["net"] != 0 or mine:
                oldest = max(((period_end - g["date"]).days for g in mine), default=0)
                sev = BLOCK if oldest > AGED_DAYS_BLOCK else WARN
                add("UNDEPOSITED_FUNDS", sev, f"{name} balance is {side(a['net'])} at period end with {len(mine)} uncleared item(s) older than "
                    f"{UNDEPOSITED_DAYS_WARN} days (oldest {oldest} days). It should be zero after deposits are matched.",
                    name, a["row"], a["net"] if a["net"] != 0 else sum((g["net"] for g in mine), ZERO))

    # 4. suspense-type accounts
    for name, a in accounts.items():
        if RE_SUSPENSE.search(name) and a["net"] != 0:
            add("SUSPENSE_BALANCE", WARN, f"{name} holds {side(a['net'])}: each item needs a real account. Not reclassified automatically.",
                name, a["row"], a["net"])

    # 5. sub-ledger tie-out
    ar_tb = sum((a["net"] for n, a in accounts.items() if _is_ar(n, a)), ZERO)
    ap_tb = -sum((a["net"] for n, a in accounts.items() if _is_ap(n, a)), ZERO)
    ar_var, ap_var = ar_total - ar_tb, ap_total - ap_tb
    for label, agg, tbv, var in (("Accounts Receivable", ar_total, ar_tb, ar_var), ("Accounts Payable", ap_total, ap_tb, ap_var)):
        if var != 0:
            add(f"{'AR' if 'Rec' in label else 'AP'}_TIEOUT", BLOCK, f"{label} aging total {fmt(agg)} does not equal the trial balance {fmt(tbv)}: "
                f"variance {fmt(var)}. Look for journal entries posted straight to {label} or backdated payments.", label, None, var)
    # 11. entries posted straight to AR / AP, as likely causes of a failed tie-out
    for label, is_side, var, sign in (("Accounts Receivable", _is_ar, ar_var, 1), ("Accounts Payable", _is_ap, ap_var, -1)):
        if var == 0:
            continue
        names = {n for n, a in accounts.items() if is_side(n, a)}
        hits: dict[str, list] = {}
        for g in gl:
            if (g["account"] in names or _norm_name(g["account"]) == _norm_name(label)) and (not g["name"].strip() or RE_JE_REF.match(g["txn_id"])):
                hits.setdefault(g["txn_id"], []).append(g)
        effect = sum((g["net"] * sign for rows in hits.values() for g in rows), ZERO)
        severity = BLOCK if effect == -var else WARN        # block when these entries explain the variance to the cent
        for txn, rows in hits.items():
            net = sum((g["net"] for g in rows), ZERO)
            add("DIRECT_SUBLEDGER_JE", severity, f"{txn} dated {rows[0]['date']} posts {side(net)} straight to {label} "
                f"({'no customer or vendor name' if not rows[0]['name'].strip() else 'a journal entry'}), so the aging cannot include it: a likely cause of the "
                f"{fmt(var)} tie-out variance.", txn, rows[0]["row"], net)
    for label, entries, code, fname in (("customer", ar_entries, "NEGATIVE_AR_BALANCE", "ar_aging.csv"), ("vendor", ap_entries, "NEGATIVE_AP_BALANCE", "ap_aging.csv")):
        for name, total, n in entries:
            if total < 0:
                add(code, WARN, f"Negative {label} balance {fmt(total)}: an unapplied credit or a payment applied to the wrong {label}.", name, n, total)
    for fname, foot, stated, total in (("ar_aging.csv", ar_foot, ar_stated, ar_total), ("ap_aging.csv", ap_foot, ap_stated, ap_total)):
        for name, n, tot, cells in foot:
            add("AGING_ROW_FOOTING", WARN, f"{fname}: {name} total {fmt(tot)} differs from its aging buckets {fmt(cells)}.", name, n, tot - cells)
        if stated is not None and stated != total:
            add("AGING_TOTAL_FOOTING", WARN, f"{fname}: the printed total {fmt(stated)} differs from the sum of its rows {fmt(total)}.", fname, None, stated - total)

    # cleanly voided pairs (same date, account and name, equal and opposite) are neither duplicates nor stale items
    voided: set[int] = set()
    opposite: dict[tuple, list] = defaultdict(list)
    for g in gl:
        nm = _norm_name(g["name"])
        if nm and g["net"] != 0:
            waiting = opposite[(g["date"], g["account"], nm, -g["net"])]
            if waiting:
                voided.update((g["row"], waiting.pop(0)))
            else:
                opposite[(g["date"], g["account"], nm, g["net"])].append(g["row"])

    # 6. aged uncleared bank / credit card items
    for g in gl:
        if g["row"] in voided:
            continue
        a = accounts.get(g["account"])
        if (a and _is_type(a["type"], "bank", "credit card") and not RE_UF.search(g["account"]) and not g["cleared"] and g["net"] != 0
                and (period_end - g["date"]).days > AGED_DAYS_BLOCK):
            add("STALE_UNCLEARED", WARN, f"{g['account']}: {side(g['net'])} ({g['name'] or 'no name'}) still uncleared after "
                f"{(period_end - g['date']).days} days. Void, re-issue or find the bank record.", g["txn_id"], g["row"], g["net"])

    # 7. backdated post-lock entries
    back: dict[str, list] = defaultdict(list)
    for g in gl:
        if g["created"] is not None and g["date"] <= lock_date < g["created"]:
            back[g["txn_id"]].append(g)
    for txn, rows in back.items():
        first = rows[0]
        add("BACKDATED_POST_LOCK", BLOCK, f"Entry dated {first['date']} (books locked through {lock_date}) was created on {first['created']}: "
            "a change inside a closed period. Confirm who approved it. Not reversed automatically.", txn, first["row"],
            max(sum((r["debit"] for r in rows), ZERO), sum((r["credit"] for r in rows), ZERO)))
    missing = sum(1 for g in gl if g["created"] is None)
    if missing:
        add("CREATED_DATE_MISSING", INFO, f"{missing} general ledger row(s) have no created_date, so the backdating check could not look at them.",
            "general_ledger", None)

    # 8. duplicate transactions
    groups: dict[tuple, list] = {}
    for g in gl:
        nm = _norm_name(g["name"])
        if nm and g["net"] != 0 and g["row"] not in voided:
            ids = groups.setdefault((g["date"], g["account"], nm, g["net"]), [])
            if g["txn_id"] not in ids:
                ids.append(g["txn_id"])
    dup_of: dict[str, dict[str, int]] = {}
    for ids in groups.values():
        for d in ids[1:]:
            dup_of.setdefault(d, {})
            dup_of[d][ids[0]] = dup_of[d].get(ids[0], 0) + 1
    for d, origins in dup_of.items():
        lines = by_txn[d]
        amount = sum((ln["debit"] for ln in lines), ZERO)
        balanced = amount == sum((ln["debit"] - ln["net"] for ln in lines), ZERO)
        orig = next(iter(origins))
        full = len(origins) == 1 and origins[orig] == len(lines) and len(by_txn[orig]) == len(lines) and balanced
        if full:
            add("DUPLICATE_TXN", WARN, f"{d} repeats {orig} (same date, account, name and amount on every line). Draft AJE reverses {d}; "
                "confirm it is not a real second purchase.", d, lines[0]["row"], amount)
            memo = f"Reverse duplicate {d} (duplicate of {orig})"
            if any(accounts.get(ln["account"]) and _is_type(accounts[ln["account"]]["type"], "accounts payable", "ap") for ln in lines):
                memo += AP_VOID_NOTE
            new_aje("DUPLICATE_TXN", [(ln["account"], max(-ln["net"], ZERO), max(ln["net"], ZERO), memo) for ln in lines])
        else:
            add("DUPLICATE_TXN", WARN, f"{d} partly matches {', '.join(origins)} (same date, account, name and amount on {sum(origins.values())} line(s)). "
                "Not drafted: a person must compare them.", d, lines[0]["row"], amount)

    # 8b. near-duplicates 1 to 3 days apart: flagged only, never drafted
    near: dict[tuple, list] = defaultdict(list)
    for g in gl:
        nm = _norm_name(g["name"])
        if nm and g["net"] != 0 and g["row"] not in voided:
            near[(g["account"], nm, g["net"])].append(g)
    seen_pairs: set[tuple] = set()
    for rows in near.values():
        rows.sort(key=lambda r: (r["date"], r["row"]))
        for first, later in zip(rows, rows[1:]):
            gap = (later["date"] - first["date"]).days
            pair = (first["txn_id"], later["txn_id"])
            if 1 <= gap <= POSSIBLE_DUP_DAYS and pair[0] != pair[1] and pair not in seen_pairs and later["txn_id"] not in dup_of:
                seen_pairs.add(pair)
                add("POSSIBLE_DUPLICATE_TXN", WARN, f"{pair[1]} looks like {pair[0]}: same name, account and {side(later['net'])}, {gap} day(s) apart. "
                    "Not drafted: compare the documents.", pair[1], later["row"], later["net"])

    # 9. clearing accounts
    for name, a in accounts.items():
        if RE_CLEARING.search(name) and a["net"] != 0:
            add("CLEARING_BALANCE", WARN, f"{name} should be zero but holds {side(a['net'])}: clearing accounts only hold items in transit.",
                name, a["row"], a["net"])

    if ajes and period_end <= lock_date:
        add("AJE_IN_LOCKED_PERIOD", INFO, f"The draft entries are dated {period_end}, inside the lock (through {lock_date}); the lock must be lifted to post them.",
            "draft_ajes")

    # before / after trial balance
    adj: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for a in ajes:
        for acct, d, c, _ in a.lines:
            adj[acct] += d - c
    tb_rows = [{"account": n, "account_type": a["type"], "unadjusted_net": a["net"], "aje_adjustment": adj.get(n, ZERO),
                "adjusted_net": a["net"] + adj.get(n, ZERO)} for n, a in accounts.items()]
    for n in adj:
        if n not in accounts:
            tb_rows.append({"account": n, "account_type": "Equity" if RE_RE.search(n) else "(not in trial balance)",
                            "unadjusted_net": ZERO, "aje_adjustment": adj[n], "adjusted_net": adj[n]})
    totals = {k: sum((r[k] for r in tb_rows), ZERO) for k in TB_OUT_FIELDS[2:]}

    exc.sort(key=lambda e: (SEVERITY_RANK[e.finding.severity], -e.impact, e.finding.code, e.finding.ref))
    findings = [e.finding for e in exc]
    counts = summarize(findings)
    points = sum((POINTS[f.severity] for f in findings), ZERO)
    grade = "F" if diff != 0 else next((g for g, limit in GRADE_LIMITS if points <= limit), "F")
    return {"exceptions": exc, "findings": findings, "ajes": ajes, "tb_rows": tb_rows, "tb_totals": totals, "counts": counts,
            "points": points, "grade": grade, "exposure": sum((e.impact for e in exc if e.finding.code not in DETAIL_CODES), ZERO),
            "tie": [("Accounts Receivable", "AR aging", ar_total, ar_tb, ar_var), ("Accounts Payable", "AP aging", ap_total, ap_tb, ap_var)],
            "tb_debits": tot_d, "tb_credits": tot_c, "gl_ignored": gl_ignored,
            "gl_excluded": [g for g in gl_all if g["date"] > period_end], "gl_balances": gl_balances}


# ------------------------------------------------------------------ report
CSS = """
*{box-sizing:border-box}
body{font:10pt/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;color:#2A2A2C;margin:0;background:#F6F4EE;padding:28px 20px}
main{max-width:1160px;margin:0 auto;padding:42px 48px 48px;background:#fff;border:1px solid #E5E0D5;border-top:6px solid #161719;border-radius:6px;box-shadow:0 4px 20px rgba(15,23,42,.07)}
header.doc-head{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:flex-start;gap:18px;padding-bottom:22px;border-bottom:2px solid #B08D57;margin-bottom:28px}
.eyebrow{font-size:8pt;font-weight:700;letter-spacing:.1em;text-transform:uppercase;color:#8A6A3B;margin:0 0 6px}
h1{font-family:Georgia,"Iowan Old Style",serif;font-size:25pt;font-weight:400;line-height:1.15;margin:0 0 12px;color:#161719;letter-spacing:-.01em}
h2{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;font-size:13.5pt;font-weight:700;line-height:1.3;margin:38px 0 16px;color:#161719;padding:9px 14px;background:#FAF8F3;border-left:4px solid #B08D57;border-bottom:1.5px solid #E5E0D5;letter-spacing:-.01em}
h3{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;font-size:11pt;font-weight:700;line-height:1.3;margin:24px 0 12px;color:#161719}
.meta-pills{display:flex;flex-wrap:wrap;gap:8px;margin:0}
.pill{display:inline-block;font-size:8.6pt;color:#44403C;background:#FAF8F3;border:1px solid #E5E0D5;border-radius:4px;padding:4px 10px}
.pill strong{color:#161719;font-weight:600}
.status{display:inline-block;font-size:8pt;font-weight:700;letter-spacing:.06em;text-transform:uppercase;color:#161719;background:#F4F1EA;border:1px solid #E5E0D5;border-left:3.5px solid #161719;border-radius:4px;padding:6px 12px;margin:2px 0;white-space:nowrap}
.memo{display:table;width:calc(100% + 16px);margin:14px -8px 20px;border-collapse:separate;border-spacing:8px 0;table-layout:fixed;break-inside:avoid}
.memo>div{display:table-cell;vertical-align:top;padding:14px 14px 13px;background:#FAF8F3;border:1px solid #E5E0D5;border-top:3.5px solid #161719;border-radius:5px}
.memo b{display:block;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;font-size:16.5pt;font-weight:700;line-height:1.2;letter-spacing:-.02em;color:#161719;font-variant-numeric:tabular-nums lining-nums;margin-bottom:5px;white-space:nowrap}
.memo span{display:block;font-size:7.4pt;font-weight:700;color:#78716C;text-transform:uppercase;letter-spacing:.06em;line-height:1.35}
.memo .gr{border-top-color:#D92D20}.memo .gr b{color:#B42318}
.memo .gr.good{border-top-color:#15803D}.memo .gr.good b{color:#15803D}
.memo .kpi-block{border-top-color:#D92D20}.memo .kpi-block b{color:#B42318}
.memo .kpi-warn{border-top-color:#EAB308}.memo .kpi-warn b{color:#A16207}
.brief{background:#FAF8F3;border:1px solid #E5E0D5;border-left:4px solid #161719;border-radius:5px;padding:15px 18px;margin:16px 0 18px;break-inside:avoid}
.brief.callout-warn{background:#FEFCE8;border-color:#FDE047;border-left-color:#EAB308}
.brief-title{font-size:8.2pt;font-weight:700;text-transform:uppercase;letter-spacing:.07em;color:#161719;margin:0 0 8px}
.brief.callout-warn .brief-title{color:#854D0E}
.brief ul{margin:0;padding-left:20px;font-size:9.5pt;line-height:1.65;color:#2A2A2C}
.brief li{margin:4px 0}
.brief p{margin:0;font-size:9.4pt;line-height:1.6;color:#2A2A2C}
.brief strong{color:#161719}
.filter-wrap input.flt-radio{position:absolute;opacity:0;pointer-events:none}
.filter-bar{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin:10px 0 14px}
.filter-bar .flt-lbl{font-size:8pt;font-weight:700;text-transform:uppercase;letter-spacing:.06em;color:#78716C;margin-right:4px}
.filter-bar label{cursor:pointer;font-size:8.6pt;font-weight:600;color:#44403C;background:#FAF8F3;border:1px solid #E5E0D5;border-radius:4px;padding:5px 12px;user-select:none}
.filter-bar label:hover{background:#EAE6DC;color:#161719}
.filter-wrap input.flt-all:checked ~ .filter-bar label.lbl-all,
.filter-wrap input.flt-block:checked ~ .filter-bar label.lbl-block,
.filter-wrap input.flt-warn:checked ~ .filter-bar label.lbl-warn,
.filter-wrap input.flt-info:checked ~ .filter-bar label.lbl-info{background:#161719;color:#fff;border-color:#161719}
.filter-wrap input.flt-block:checked ~ table tbody tr.row-warn,
.filter-wrap input.flt-block:checked ~ table tbody tr.row-info{display:none}
.filter-wrap input.flt-warn:checked ~ table tbody tr.row-block,
.filter-wrap input.flt-warn:checked ~ table tbody tr.row-info{display:none}
.filter-wrap input.flt-info:checked ~ table tbody tr.row-block,
.filter-wrap input.flt-info:checked ~ table tbody tr.row-warn{display:none}
.fix-guide{display:grid;grid-template-columns:repeat(auto-fill,minmax(330px,1fr));gap:12px;margin:10px 0 20px}
.fix-card{border:1px solid #E5E0D5;border-radius:6px;padding:11px 14px;break-inside:avoid;background:#fff}
.fix-card ol{margin:6px 0 0;padding-left:18px;font-size:8.8pt}
.audit-foot{margin-top:30px}.audit-foot td{padding:6px 10px}
details.appendix{margin:14px 0 20px}details.appendix summary{cursor:pointer;font-weight:700;color:#161719}
@media print{details.appendix::details-content{content-visibility:visible;height:auto}}
table{width:100%;border-collapse:collapse;font-size:9.3pt;line-height:1.55;margin:12px 0 22px}
thead th{background:#F4F1EA;color:#161719;text-align:left;padding:11px 12px;border-top:1px solid #E5E0D5;border-bottom:2px solid #161719;font-weight:700;font-size:8.2pt;text-transform:uppercase;letter-spacing:.04em;vertical-align:bottom}
td{padding:11px 12px;border-bottom:1px solid #EFECE4;vertical-align:top;color:#2A2A2C;overflow-wrap:break-word}
tbody tr:nth-child(even){background:#FCFBF8}
table,.je-card{font-variant-numeric:tabular-nums lining-nums}
td.n,th.n,td.d,th.d,td.i,th.i{font-variant-numeric:tabular-nums lining-nums;white-space:nowrap}
td.n,th.n{text-align:right}
td.i,th.i{white-space:nowrap}
tr.subtot td{font-weight:600;border-top:1px solid #E5E0D5;background:#FAF8F3;color:#44403C}
tr.tot td{font-weight:700;border-top:1.5px solid #A8A29E;border-bottom:3px double #161719;background:#F4F1EA;color:#161719}
tr.tot.tot-bad td{color:#B42318;background:#FEF2F2}
tr.row-block td:first-child{border-left:4px solid #D92D20}
tr.row-warn td:first-child{border-left:4px solid #EAB308}
tr.row-info td:first-child{border-left:4px solid #0284C7}
.badge{display:inline-block;font-size:7.6pt;font-weight:700;letter-spacing:.05em;text-transform:uppercase;padding:3px 8px;border-radius:3px;white-space:nowrap}
.badge.block{color:#991B1B;background:#FEE2E2;border:1px solid #FCA5A5}
.badge.warn{color:#713F12;background:#FEF9C3;border:1px solid #EAB308}
.badge.info{color:#075985;background:#E0F2FE;border:1px solid #0284C7}
.issue-title{font-weight:700;color:#161719;font-size:9.4pt;display:block;margin-bottom:4px}
.issue-meta{font-size:8.1pt;color:#57534E;display:block;line-height:1.45}
.issue-meta code{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:7.6pt;color:#57534E;background:#F4F1EA;padding:1px 5px;border-radius:3px}
.ev-ref{font-size:8.1pt;color:#78716C;display:block;margin-top:3px;overflow-wrap:anywhere}
td.c,.code{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:7.8pt;color:#57534E}
.ok{color:#15803D;font-weight:700;white-space:nowrap}.bad{color:#B42318;font-weight:700;white-space:nowrap}.warn-txt{color:#A16207;font-weight:600}
.note{color:#57534E;font-size:8.9pt;line-height:1.55;margin:10px 0 18px}
.je-card{border:1px solid #E5E0D5;border-radius:6px;margin:14px 0 18px;overflow:hidden;break-inside:avoid;background:#fff}
.je-head{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:10px;background:#F4F1EA;border-bottom:1.5px solid #E5E0D5;padding:10px 14px}
.je-id{font-weight:800;color:#161719;font-size:9.8pt;margin-right:8px}
.je-date{font-size:8.6pt;color:#57534E;font-variant-numeric:tabular-nums lining-nums;margin-right:10px}
.je-reason{font-size:9pt;font-weight:600;color:#2A2A2C}
.je-bal{font-size:8.2pt;font-weight:700;color:#15803D;background:#DCFCE7;border:1px solid #86EFAC;border-radius:4px;padding:2px 8px;font-variant-numeric:tabular-nums lining-nums;white-space:nowrap}
.je-table{width:100%;border-collapse:collapse;margin:0;font-size:9.3pt}
.je-table thead th{background:#FAF8F3;color:#57534E;font-size:7.8pt;padding:7px 14px;border-top:0;border-bottom:1px solid #EFECE4}
.je-table td{padding:8px 14px;border-bottom:1px solid #F4F1EA;background:#fff}
.je-table tbody tr:nth-child(even) td{background:#fff}
.je-table td.cr-acct{padding-left:38px;color:#44403C}
.je-table td.dr-acct{font-weight:600;color:#161719}
.je-memo{padding:9px 14px;background:#FCFBF8;border-top:1px solid #EFECE4;font-size:8.8pt;color:#57534E;line-height:1.5}
.je-memo strong{color:#44403C;font-weight:600}
.signoff-table{width:100%;border-collapse:collapse;margin:14px 0 16px;border:1px solid #E5E0D5}
.signoff-table thead th{background:#F4F1EA;color:#161719;font-size:8.2pt;text-transform:uppercase;letter-spacing:.05em;padding:10px 14px;border-bottom:2px solid #161719}
.signoff-table td{padding:16px 14px;border-bottom:1px solid #EFECE4;background:#fff;vertical-align:bottom}
.signoff-table tr:nth-child(even) td{background:#fff}
.signoff-table td.sig-role{width:14%;font-weight:700;font-size:10pt;color:#161719;padding-bottom:17px}
.signoff-table td.sig-field{width:32%}
.signoff-table td.sig-date{width:22%}
.sig-write{border-bottom:1.5px solid #57534E;height:32px;width:100%}
main nav.binder-nav{background:#FAF8F3;border-color:#E5E0D5}
main nav.binder-nav b{color:#8A6A3B}
main nav.binder-nav a{color:#161719;border-color:#E5E0D5}
main nav.binder-nav a:hover{background:#161719;color:#fff;border-color:#161719}
@page{size:letter portrait;margin:13mm}
@media print{body{background:#fff;padding:0;font-size:9pt}main{background:#fff;max-width:none;padding:0;border:0;border-top:4px solid #161719;border-radius:0;box-shadow:none}h1{font-size:20pt}h2{break-after:avoid;margin-top:24px;font-size:12pt}tr{break-inside:avoid}thead{display:table-header-group}.filter-bar,.flt-radio{display:none!important}.filter-wrap tbody tr{display:table-row!important}.brief,.je-card,.signoff-table{break-inside:avoid}.memo b{font-size:13.5pt}*{-webkit-print-color-adjust:exact;print-color-adjust:exact}}
"""
GRADE_COLOURS = {"A": "#1e7a3c", "B": "#4c8c2b", "C": "#b28900", "D": "#c46a00", "E": "#b3261e", "F": "#7a1010"}

CODE_TITLES = {
    "TB_OUT_OF_BALANCE": "Trial Balance Out of Balance",
    "OBE_NONZERO": "Opening Balance Equity Not Cleared",
    "UNDEPOSITED_FUNDS": "Aged Undeposited Funds Balance",
    "UNDEPOSITED_ITEM": "Uncleared Customer Payment in Undeposited Funds",
    "SUSPENSE_BALANCE": "Unclassified Suspense / Holding Account",
    "AR_TIEOUT": "AR Aging Does Not Tie to Trial Balance",
    "AP_TIEOUT": "AP Aging Does Not Tie to Trial Balance",
    "NEGATIVE_AR_BALANCE": "Negative Customer Balance (Unapplied Credit)",
    "NEGATIVE_AP_BALANCE": "Negative Vendor Balance (Unapplied Credit)",
    "AGING_ROW_FOOTING": "Aging Schedule Row Footing Error",
    "AGING_TOTAL_FOOTING": "Aging Schedule Total Footing Error",
    "STALE_UNCLEARED": "Stale Uncleared Bank / Card Transaction",
    "BACKDATED_POST_LOCK": "Backdated Entry Inside Locked Period",
    "CREATED_DATE_MISSING": "Missing Creation Date in General Ledger",
    "DUPLICATE_TXN": "Duplicate Transaction Detected",
    "CLEARING_BALANCE": "Non-Zero Clearing Account Balance",
    "AJE_IN_LOCKED_PERIOD": "Draft Entries Dated Inside Locked Period",
    "UNBALANCED_GL_TXN": "Unbalanced General Ledger Transaction",
    "DIRECT_SUBLEDGER_JE": "Entry Posted Straight to AR / AP",
    "POSSIBLE_DUPLICATE_TXN": "Possible Duplicate (Days Apart)",
    "ACCOUNTING_EQ_CHECK": "Accounting Equation Cannot Be Proved",
    "ACCOUNT_NAME_DRIFT": "Same Account Named Differently Across Entities",
    "PRIOR_RE_CHANGE": "Retained Earnings Moved Mid-Year",
    "AMBIGUOUS_BANK_MATCH": "Two Bank Deposits Fit One Payout",
    "AMBIGUOUS_GL_MATCH": "Two Ledger Credits Fit One Payout",
    "ENTITY_TB_OUT_OF_BALANCE": "Entity Trial Balance Out of Balance",
    "SCHEDULE_MISSING": "Missing Supporting Balance Sheet Schedule",
    "SCHEDULE_VARIANCE": "Schedule Balance Differs from Trial Balance",
    "SCHEDULE_NO_EVIDENCE": "Incomplete Audit Trail (Missing Preparer / Evidence)",
    "EXPLANATION_REQUIRED": "Material Month-over-Month Variance",
    "MISSED_ACCRUAL_SUSPECT": "Possible Missed Recurring Expense Accrual",
    "IC_MISMATCH": "Intercompany Balance Mismatch",
    "IC_ELIMINATION": "Balanced Intercompany Elimination",
    "IC_TB_VARIANCE": "Intercompany Schedule Differs from Trial Balance",
    "IC_UNKNOWN_ENTITY": "Unknown Entity in Intercompany Schedule",
    "IC_ACCOUNT_NOT_IN_TB": "Intercompany Account Missing from Trial Balance",
    "PAYOUT_MATH": "Processor Payout Math Discrepancy",
    "SALES_NOT_IN_GL": "Sales Missing from Clearing Ledger",
    "SALES_BOOKING_MISMATCH": "Sales Amount Mismatch in Clearing Ledger",
    "FEE_JOURNAL_MISSING": "Unbooked Processing Fees",
    "FEES_MISMATCH": "Processing Fees Amount Mismatch",
    "GROSS_BOOKED_NET": "Sales Booked Net of Processing Fees",
    "REFUND_NOT_BOOKED": "Unbooked Customer Refunds",
    "REFUNDS_MISMATCH": "Refund Amount Mismatch",
    "DISPUTE_NOT_BOOKED": "Unbooked Disputes / Chargebacks",
    "DISPUTE_MISMATCH": "Dispute / Chargeback Amount Mismatch",
    "RESERVE_NOT_BOOKED": "Unbooked Processor Reserve Hold",
    "RESERVE_RELEASE_NOT_BOOKED": "Unbooked Processor Reserve Release",
    "RESERVE_MISMATCH": "Reserve Amount Mismatch",
    "BANK_BEFORE_PAYOUT": "Bank Deposit Dated Before Payout",
    "SETTLEMENT_LAG": "Extended Bank Settlement Lag",
    "PAYOUT_NOT_DEPOSITED": "Payout Not Yet Received in Bank",
    "BANK_NOT_IN_GL": "Bank Deposit Not Recorded in Clearing GL",
    "GL_PAYOUT_AMOUNT_MISMATCH": "Ledger Payout Amount Mismatch",
    "GL_TIMING": "Bank vs. Ledger Payout Date Gap",
    "UNMATCHED_BANK_DEPOSIT": "Bank Deposit With No Matching Payout",
    "GL_UNTAGGED_ENTRY": "Untagged Clearing Ledger Entry",
    "CLEARING_UNEXPLAINED": "Unexplained Residual Clearing Balance",
    "CC_PAYMENT_EXPENSED": "Credit Card Payment Booked as Expense",
    "PAYROLL_NET_NOT_SPLIT": "Payroll Withdrawal Not Split",
    "VENDOR_CATEGORY_DRIFT": "Same Vendor, Different Accounts",
    "BLANK_PAYEE_POSTING": "Posting With No Vendor Name",
    "MIXED_MERCHANT_REVIEW": "Mixed-Goods Purchase Needs Receipt",
    "OWNER_EQUITY_LEAK": "Owner Money in Profit and Loss",
    "DIRECTION_MISMATCH": "Money Direction Contradicts Account",
    "CARD_SIGN_INVERSION": "Card Feed Signs Inverted",
    "NSF_BOUNCED_CHECK_CHAIN": "Bounced Deposit: Reopen the Invoice",
    "UNCATEGORIZED_DUMP": "Parked in an Uncategorized Account",
    "UNIQUE_MULTI_MATCH": "One Exact Combination of Open Items",
    "AMBIGUOUS_MULTI_MATCH": "Several Combinations Fit One Amount",
    "MATCH_SEARCH_INCOMPLETE": "Too Many Combinations to Match",
    "ACCOUNT_TYPE_UNKNOWN": "Account Type Not Recognised",
    "ADDED_TXN": "Transaction Added",
    "DELETED_TXN": "Transaction Deleted",
    "MODIFIED_TXN": "Transaction Edited",
    "LOCKED_PERIOD_MUTATION": "Locked Period Changed",
    "PRIOR_RE_MUTATION": "Retained Earnings Changed",
    "TB_DELTA_UNEXPLAINED": "Balance Moved Without Ledger Support",
    "SNAPSHOT_TB_UNBALANCED": "Snapshot Does Not Balance",
    "SPLIT_STRUCTURING": "Charges Split Under Approval Limit",
    "STATISTICAL_SPEND_OUTLIER": "Unusual Charge for This Vendor",
    "ROUND_NUMBER_CLUSTER": "Cluster of Round Amounts",
    "WEEKEND_MANUAL_JE": "Weekend Journal Entry",
    "BENFORD_DEVIATION": "First-Digit Pattern Off Benford",
}


CODE_TITLES.update({
    'NEXUS_EXCEEDED': 'Sales Tax Nexus Reached',
    'NEXUS_APPROACHING_80PCT': 'Near a Sales Tax Threshold',
    'UPCOMING_2027_SAAS_TAX': 'SaaS Becomes Taxable in 2027',
    'SAAS_TAXABILITY_REVIEW': 'SaaS Taxability Needs a Decision',
    'SALES_TAX_UNDER_COLLECTED': 'Sales Tax Under-Collected',
    'VERIFY_LOCAL_ZIP_RATE': 'Check the Local Rate',
    'USE_TAX_ACCRUAL': 'Use Tax to Accrue',
    'USE_TAX_REVIEW': 'Use Tax Needs a Decision',
    'UNKNOWN_STATE': 'State Not Recognised',
    '1099_NEC_REQUIRED': 'Form 1099-NEC Due',
    '1099_MISC_REVIEW': 'Form 1099-MISC to Consider',
    '1099_REVIEW': '1099 Needs More Information',
    '1099_ATTORNEY_PAYMENT': 'Attorney Payment',
    'M1_REVIEW': 'Deductibility Needs a Decision',
    'M1_NON_DEDUCTIBLE': 'Not Deductible',
    'CAPEX_REVIEW': 'Possible Fixed Asset',
    'OASDI_OVER_CAP': 'Social Security Over the Cap',
    'OASDI_MISMATCH': 'Social Security Does Not Match Wages',
    'FUTA_MISMATCH': 'FUTA Does Not Match',
    'MILEAGE_OVER_RATE': 'Mileage Above the IRS Rate',
    'MILEAGE_REVIEW': 'Mileage Date Outside 2026',
})


class Raw(str):
    """Markup that is already safe: not escaped again."""


def _h(x) -> str:
    return str(x) if isinstance(x, Raw) else html.escape(str(x), quote=True)


CODE_TITLES.update({
    "BLOCKED_INPUT_VAT": "Blocked input VAT", "EXEMPT_IPT_NOT_VAT": "Insurance tax claimed as VAT",
    "ZERO_RATED_VAT_ERROR": "VAT claimed on zero-rated travel", "MISSING_REVERSE_CHARGE_VAT": "Reverse charge VAT missing",
    "CIS_DOMESTIC_REVERSE_CHARGE_ERROR": "VAT charged on a CIS reverse charge supply", "VAT_ON_EXEMPT_SUPPLY": "VAT on an exempt supply",
    "VAT_RECEIPT_REVIEW": "VAT receipt to check", "VAT_REGISTRATION_REQUIRED": "VAT registration required",
    "VAT_THRESHOLD_APPROACHING": "VAT threshold approaching", "VAT_DEREGISTRATION_AVAILABLE": "VAT deregistration available",
    "FRS_MUST_LEAVE": "Must leave the Flat Rate Scheme", "FRS_NOT_ELIGIBLE_TO_JOIN": "Flat Rate Scheme eligibility",
    "FRS_LIMITED_COST_TRADER": "Limited cost rate applies", "AIA_LIMIT_EXCEEDED": "Annual Investment Allowance limit",
    "CT_TRADING_LOSS": "Trading loss", "CT_2027_RATES_ANNOUNCED": "Announced 2027 rates used", "CT_LIABILITY": "Corporation Tax liability",
    "S455_CHARGE": "Section 455 charge", "S455_EARLIER_PERIOD": "Loan from an earlier period",
    "S455_REPAY_AND_REBORROW": "Repaid and borrowed again", "BENEFICIAL_LOAN_BIK": "Beneficial loan benefit",
    "STAFF_EVENT_OVER_150": "Staff event over £150 a head", "TRIVIAL_BENEFIT_OVER_LIMIT": "Trivial benefit over £50",
    "TRIVIAL_DIRECTOR_CAP": "Director's trivial benefit cap", "MILEAGE_OVER_AMAP": "Mileage above the approved rate",
    "NLW_UNDERPAID": "Below the minimum wage", "SSP_UNDERPAID": "Sick pay underpaid", "SCOTTISH_TAX_CODE": "Scottish tax code",
    "EMPLOYER_NIC_MISMATCH": "Employer NIC differs", "PAYE_MISMATCH": "Income tax differs",
    "EMPLOYMENT_ALLOWANCE_INELIGIBLE": "Employment Allowance not available",
    "EMPLOYMENT_ALLOWANCE_UNCLAIMED": "Employment Allowance not claimed", "CIS_DEDUCTION_MISMATCH": "CIS deduction wrong",
    "MTD_ITSA_REQUIRED": "Making Tax Digital applies",
})


def code_title(code: str) -> str:
    return CODE_TITLES.get(code, code.replace("_", " ").title())


def issue_cell(code: str, ref: str = "") -> Raw:
    meta = []
    if ref:
        meta.append(f"Ref: <strong>{_h(ref)}</strong>")
    meta.append(f"<code>{_h(code)}</code>")
    return Raw(f'<span class="issue-title">{_h(code_title(code))}</span><span class="issue-meta">{" &middot; ".join(meta)}</span>')


def table(headers: list, rows: list, total_row: list | None = None, row_classes: list[str] | None = None, extra_footer_rows: list[tuple[list, str]] | None = None) -> str:
    """headers: (label, kind); kind 0 text, 1 number, "d" date, "c" code, "i" id. Cells are escaped unless Raw."""
    def cls(kind):
        c = {1: "n", "d": "d", "c": "c", "i": "i"}.get(kind, "")
        return f' class="{c}"' if c else ""

    def line(cells, tag, row_cls=""):
        rc = f' class="{row_cls}"' if row_cls else ""
        return f"<tr{rc}>" + "".join(f"<{tag}{cls(headers[i][1])}>{_h(c)}</{tag}>" for i, c in enumerate(cells)) + "</tr>"

    out = ["<table><thead>", line([h for h, _ in headers], "th"), "</thead><tbody>"]
    for idx, r in enumerate(rows):
        rc = row_classes[idx] if row_classes and idx < len(row_classes) else ""
        out.append(line(r, "td", rc))
    if extra_footer_rows:
        for frow, fcls in extra_footer_rows:
            out.append(line(frow, "td", fcls))
    if total_row:
        out.append(line(total_row, "td", "tot"))
    return "".join(out) + "</tbody></table>"


def sev_label(s: str) -> Raw:
    label = {"block": "Blocking", "warn": "Warning", "info": "Info"}.get(s, s.capitalize())
    return Raw(f'<span class="badge {s}">{label}</span>')


def code_cell(c) -> Raw:
    return Raw(f'<span class="issue-title">{_h(code_title(str(c)))}</span><span class="issue-meta"><code>{_h(c)}</code></span>')


def memo_strip(items: list, grade: str | None = None) -> str:
    """Summary scorecard strip. items: (label, value) or (label, value, css_cls)."""
    parts = []
    if grade:
        good = " good" if grade in "ABC" else ""
        parts.append(f'<div class="gr{good}"><b>Grade {_h(grade)}</b><span>Cleanup Risk Grade</span></div>')
    for it in items:
        l, v = it[0], it[1]
        cls = f' class="{it[2]}"' if len(it) > 2 and it[2] else ""
        parts.append(f"<div{cls}><b>{_h(v)}</b><span>{_h(l)}</span></div>")
    return '<div class="memo">' + "".join(parts) + "</div>"


def status_line() -> str:
    return '<p class="status">Status: Draft &mdash; Requires Reviewer Approval</p>'


def brief_box(title: str, items: list[tuple[str, str]]) -> str:
    lis = "".join(f"<li><strong>{_h(lead)}:</strong> {_h(body)}</li>" for lead, body in items)
    return f'<div class="brief"><div class="brief-title">{_h(title)}</div><ul>{lis}</ul></div>'


def render_journal_entries(entries: list[dict], *, show_entity: bool = False) -> str:
    """Render grouped CPA-style journal entries (one card per entry, debits flush left, credits indented, single memo)."""
    cards = []
    for e in entries:
        tot_dr = sum((ln["debit"] for ln in e["lines"]), ZERO)
        header_cols = '<th>Entity</th><th>Account</th><th class="n">Debit</th><th class="n">Credit</th>' if show_entity else '<th>Account</th><th class="n">Debit</th><th class="n">Credit</th>'
        body_rows = []
        for ln in e["lines"]:
            is_cr = ln["credit"] > 0 and ln["debit"] == 0
            acct_cls = "cr-acct" if is_cr else "dr-acct"
            prefix = "To " if is_cr else ""
            d_str = fmt(ln["debit"]) if ln["debit"] > 0 else ""
            c_str = fmt(ln["credit"]) if ln["credit"] > 0 else ""
            ent_td = f"<td>{_h(ln.get('entity', ''))}</td>" if show_entity else ""
            body_rows.append(f'<tr>{ent_td}<td class="{acct_cls}">{prefix}{_h(ln["account"])}</td><td class="n">{d_str}</td><td class="n">{c_str}</td></tr>')
        reason_html = f'<span class="je-reason">{_h(code_title(e["code"]))} <code>{_h(e["code"])}</code></span>' if e.get("code") else ""
        cards.append(
            '<div class="je-card">'
            '<div class="je-head">'
            f'<div><span class="je-id">{_h(e["id"])}</span><span class="je-date">Date: {_h(e["date"])}</span>{reason_html}</div>'
            f'<span class="je-bal">Balanced &middot; {fmt(tot_dr)}</span>'
            "</div>"
            f'<table class="je-table"><thead><tr>{header_cols}</tr></thead><tbody>{"".join(body_rows)}</tbody></table>'
            f'<div class="je-memo"><strong>Narration:</strong> {_h(e["memo"])}</div>'
            "</div>"
        )
    return "".join(cards)


def filterable_findings_table(uid: str, headers: list, rows: list, row_classes: list[str], counts: dict) -> str:
    total = len(rows)
    b_cnt = counts.get("block", 0)
    w_cnt = counts.get("warn", 0)
    i_cnt = counts.get("info", 0)
    tbl = table(headers, rows, row_classes=row_classes)
    return (
        f'<div class="filter-wrap">'
        f'<input type="radio" name="flt-{uid}" id="flt-{uid}-all" class="flt-radio flt-all" checked>'
        f'<input type="radio" name="flt-{uid}" id="flt-{uid}-block" class="flt-radio flt-block">'
        f'<input type="radio" name="flt-{uid}" id="flt-{uid}-warn" class="flt-radio flt-warn">'
        f'<input type="radio" name="flt-{uid}" id="flt-{uid}-info" class="flt-radio flt-info">'
        f'<div class="filter-bar"><span class="flt-lbl">Filter view:</span>'
        f'<label for="flt-{uid}-all" class="lbl-all">All ({total})</label>'
        f'<label for="flt-{uid}-block" class="lbl-block">Blocking ({b_cnt})</label>'
        f'<label for="flt-{uid}-warn" class="lbl-warn">Warnings ({w_cnt})</label>'
        f'<label for="flt-{uid}-info" class="lbl-info">Info ({i_cnt})</label>'
        f'</div>{tbl}</div>'
    )


def fix_guide(codes) -> str:
    """One "How to fix" card per finding code present, in register order."""
    cards = "".join(
        f'<div class="fix-card"><span class="issue-title">{_h(code_title(c))}</span><span class="issue-meta"><code>{_h(c)}</code></span>'
        f'<ol>{"".join(f"<li>{_h(step)}</li>" for step in HOW_TO_FIX[c])}</ol></div>'
        for c in dict.fromkeys(codes) if c in HOW_TO_FIX)
    return f'<h3>How to fix</h3><div class="fix-guide">{cards}</div>' if cards else ""


def signoff_block() -> str:
    rows = "".join(
        f'<tr><td class="sig-role">{r}</td>'
        '<td class="sig-field"><div class="sig-write"></div></td>'
        '<td class="sig-field"><div class="sig-write"></div></td>'
        '<td class="sig-date"><div class="sig-write"></div></td></tr>'
        for r in ("Preparer", "Reviewer", "Partner")
    )
    return (
        '<table class="signoff-table"><thead><tr>'
        "<th>Role</th><th>Printed Name</th><th>Signature</th><th>Date</th>"
        f"</tr></thead><tbody>{rows}</tbody></table>"
    )


def build_html(company: str, period_end: date, lock_date: date, r: dict) -> str:
    c = r["counts"]
    tbt = r["tb_totals"]
    tb_diff = r["tb_debits"] - r["tb_credits"]

    brief_items = [
        (
            "Overall Verdict",
            f"Cleanup Risk Grade {r['grade']} ({r['points']} risk points) with {c['block']} blocking issue(s) and {c['warn']} warning(s) totaling {fmt(r['exposure'])} in cleanup scope."
            if c["block"]
            else f"Cleanup Risk Grade {r['grade']} with zero blocking issues and {c['warn']} warning(s) for review.",
        ),
        (
            "Ledger Integrity",
            f"Trial balance is out of balance by {fmt(tb_diff)} (Debits {fmt(r['tb_debits'])} vs. Credits {fmt(r['tb_credits'])}); resolve this one-sided source error before posting adjustments."
            if tb_diff != 0
            else "Trial balance debits and credits are in equilibrium.",
        ),
        (
            "Prepared Workpapers",
            f"{len(r['ajes'])} balanced draft adjusting journal entry(ies) generated below for exact reclassifications and duplicates; all require reviewer approval prior to posting.",
        ),
    ]

    out = [
        f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Cleanup audit - {_h(company)}</title><style>{CSS}</style></head><body><main>',
        '<header class="doc-head"><div>'
        '<div class="eyebrow">CloseTie Workpaper &middot; Offline Forensic Review</div>'
        "<h1>Forensic Cleanup &amp; Migration Audit</h1>"
        '<div class="meta-pills">'
        f'<span class="pill">Client: <strong>{_h(company)}</strong></span>'
        f'<span class="pill">Period End: <strong>{period_end}</strong></span>'
        f'<span class="pill">Locked Through: <strong>{lock_date}</strong></span>'
        '<span class="pill">Mode: <strong>Offline &middot; Deterministic</strong></span>'
        "</div></div>"
        + status_line()
        + "</header>",
        "<h2>1. Executive scorecard</h2>",
        memo_strip(
            [
                ("Blocking Issues", c["block"], "kpi-block" if c["block"] else ""),
                ("Warnings", c["warn"], "kpi-warn" if c["warn"] else ""),
                ("Info", c["info"]),
                ("Cleanup Exposure", fmt(r["exposure"])),
                ("Draft AJEs", len(r["ajes"])),
                ("TB Difference", fmt(tb_diff), "kpi-block" if tb_diff != 0 else ""),
            ],
            grade=r["grade"],
        ),
        brief_box("Executive Brief", brief_items),
        '<p class="note">Scoring: 10 points per blocking finding, 2 per warning (A: 0 to 2, B: 3 to 8, C: 9 to 20, D: 21 to 40, E: 41 to 70, F: above 70 or whenever the trial balance is out of balance). '
        "Cleanup exposure sums the absolute value of each primary exception once to measure cleanup scope, not financial loss.</p>",
    ]

    tie_rows = []
    for label, _, agg, tbv, var in r["tie"]:
        ok = var == 0
        tie_rows.append([label, fmt(agg), fmt(tbv), fmt(var), Raw(f'<span class="{"ok" if ok else "bad"}">{"Ties" if ok else "Does not tie"}</span>')])
    out.append(
        "<h2>2. Sub-ledger tie-out</h2>"
        + table([("Account", 0), ("Aging Report", 1), ("Trial Balance", 1), ("Variance", 1), ("Result", 0)], tie_rows)
    )

    out.append("<h2>3. Prioritized exception register</h2>")
    if r["exceptions"]:
        exc_rows = [
            [i, sev_label(e.finding.severity), issue_cell(e.finding.code, e.finding.ref), e.finding.message, fmt(e.impact)]
            for i, e in enumerate(r["exceptions"], 1)
        ]
        exc_cls = [f"row-{e.finding.severity}" for e in r["exceptions"]]
        out.append(
            filterable_findings_table(
                "ca",
                [("#", "i"), ("Severity", 0), ("Issue & Reference", 0), ("What Happened & Action Required", 0), ("$ Impact", 1)],
                exc_rows,
                exc_cls,
                c,
            )
        )
    else:
        out.append("<p>No exceptions found.</p>")
    out.append(fix_guide(e.finding.code for e in r["exceptions"]))

    out.append("<h2>4. Proposed adjusting journal entries</h2>" + status_line())
    if r["ajes"]:
        je_cards = [
            {
                "id": a.aje_id,
                "date": a.when.isoformat(),
                "code": a.code,
                "memo": a.lines[0][3] if a.lines else "",
                "lines": [{"account": acct, "debit": d, "credit": cr} for acct, d, cr, _ in a.lines],
            }
            for a in r["ajes"]
        ]
        out.append(
            '<p class="note">Each block below represents one balanced adjusting journal entry (debits first, credits indented). Only exact reclassifications and exact duplicate reversals are drafted automatically.</p>'
            + render_journal_entries(je_cards)
        )
    else:
        out.append("<p>No entries drafted.</p>")

    # Section 5: Before vs. After Trial Balance + clear explanation if pre-existing TB imbalance remains
    unadj_dr = sum((t["unadjusted_net"] for t in r["tb_rows"] if t["unadjusted_net"] > 0), ZERO)
    unadj_cr = sum((-t["unadjusted_net"] for t in r["tb_rows"] if t["unadjusted_net"] < 0), ZERO)
    adj_dr = sum((t["adjusted_net"] for t in r["tb_rows"] if t["adjusted_net"] > 0), ZERO)
    adj_cr = sum((-t["adjusted_net"] for t in r["tb_rows"] if t["adjusted_net"] < 0), ZERO)
    tot_aje_dr = sum((d for a in r["ajes"] for _, d, _, _ in a.lines), ZERO)

    tb_callout = ""
    if tbt["adjusted_net"] != 0:
        tb_callout = (
            '<div class="brief callout-warn">'
            '<div class="brief-title">Why Adjusted Total Still Shows an Out-of-Balance Difference</div>'
            f'<p>The unadjusted trial balance is out of balance by <strong>{fmt(tbt["unadjusted_net"])}</strong> '
            f'(Total Debits {fmt(r["tb_debits"])} vs. Total Credits {fmt(r["tb_credits"])}; see Finding <code>TB_OUT_OF_BALANCE</code> above). '
            f'Because all {len(r["ajes"])} drafted AJEs are balanced double-entry journals (Debits {fmt(tot_aje_dr)} = Credits {fmt(tot_aje_dr)}, net effect <strong>0.00</strong>), '
            f'they cannot clear a one-sided source ledger error. CloseTie intentionally preserves the <strong>{fmt(tbt["adjusted_net"])}</strong> difference rather than forcing an unsupported plug; locate and correct the one-sided entry in the source ledger before posting these AJEs.</p>'
            + ("<p>Every general ledger transaction through the period end balances, so the gap comes from a missing or truncated account row, "
               "or a corrupted opening balance, in the trial balance.</p>" if r["gl_balances"] else "")
            + "</div>"
        )

    tb_extra_footer = [
        (["Total Debit Balances", "", fmt(unadj_dr), fmt(tot_aje_dr), fmt(adj_dr)], "subtot"),
        (["Total Credit Balances", "", fmt(-unadj_cr), fmt(-tot_aje_dr), fmt(-adj_cr)], "subtot"),
        (
            [
                "NET DIFFERENCE (Dr+ / Cr-, must equal 0.00)",
                "",
                fmt(tbt["unadjusted_net"]),
                fmt(tbt["aje_adjustment"]),
                fmt(tbt["adjusted_net"]),
            ],
            "tot tot-bad" if tbt["adjusted_net"] != 0 else "tot",
        ),
    ]

    out.append(
        "<h2>5. Before vs after trial balance</h2>"
        + tb_callout
        + table(
            [("Account", 0), ("Type", 0), ("Unadjusted (Dr+/Cr-)", 1), ("AJE Impact", 1), ("Adjusted", 1)],
            [[t["account"], t["account_type"], fmt(t["unadjusted_net"]), fmt(t["aje_adjustment"]), fmt(t["adjusted_net"])] for t in r["tb_rows"]],
            extra_footer_rows=tb_extra_footer,
        )
    )

    if r["gl_excluded"]:
        out.append(
            f'<details class="appendix"><summary>Appendix: {len(r["gl_excluded"])} general ledger line(s) dated after {period_end}, excluded from this audit</summary>'
            + table([("Date", "d"), ("Txn", "i"), ("Account", 0), ("Name", 0), ("Debit", 1), ("Credit", 1)],
                    [[g["date"], g["txn_id"], g["account"], g["name"], fmt(g["debit"]), fmt(g["credit"])] for g in r["gl_excluded"]])
            + "</details>")

    out.append(
        "<h2>6. Sign-off</h2>"
        + signoff_block()
        + '<p class="note">Partner sign-off is required for equity reclassifications. No entry above has been posted anywhere; reviewer approval is required before posting.</p>' + footer_html(r.get("inputs", []), r.get("run_at", "")) + '</main></body></html>'
    )
    return "".join(out)


# ------------------------------------------------------------------ entry point
def run_cleanup_audit(in_dir, out_dir, *, period_end, lock_date, company: str, inputs: list | None = None) -> dict:
    src, dst = Path(in_dir), Path(out_dir)
    if not src.is_dir():
        raise InputError(f"--in: not a folder: {src}")
    if not company.strip():
        raise InputError("--company: give the company name")
    try:
        period_end, lock_date = parse_date(period_end), parse_date(lock_date)
    except ValueError as exc:
        raise InputError(str(exc)) from None
    r = audit(src / "trial_balance.csv", src / "general_ledger.csv", src / "ar_aging.csv", src / "ap_aging.csv", period_end, lock_date)

    r["inputs"] = inputs or [csv_record(src / n) for n in ("trial_balance.csv", "general_ledger.csv", "ar_aging.csv", "ap_aging.csv")]
    r["run_at"] = run_timestamp()

    write_csv(dst / "findings.csv", FINDING_OUT_FIELDS,
              ({**e.finding.as_row(), "dollar_impact": e.impact} for e in r["exceptions"]), guard_formulas=True)
    write_csv(dst / "draft_ajes.csv", AJE_FIELDS,
              ({"aje_id": a.aje_id, "date": a.when, "account": acct, "debit": d if d else "", "credit": cr if cr else "", "memo": memo,
                "finding_code": a.code, "status": STATUS} for a in r["ajes"] for acct, d, cr, memo in a.lines), guard_formulas=True)
    tb_out = list(r["tb_rows"]) + [{"account": "TOTAL", "account_type": "", **r["tb_totals"]}]
    write_csv(dst / "before_after_tb.csv", TB_OUT_FIELDS, tb_out, guard_formulas=True)
    (dst / "cleanup_audit_pack.html").write_text(build_html(company, period_end, lock_date, r), encoding="utf-8")

    ar, ap = r["tie"]
    summary = {
        "company": company, "period_end": period_end.isoformat(), "lock_date": lock_date.isoformat(),
        "counts": r["counts"], "total_dollar_exposure": r["exposure"], "ar_variance": ar[4], "ap_variance": ap[4],
        "aje_count": len(r["ajes"]), "aje_lines": sum(len(a.lines) for a in r["ajes"]), "cleanup_risk_grade": r["grade"],
        "risk_points": r["points"], "tb_difference": r["tb_debits"] - r["tb_credits"],
        "tb_unadjusted_total": r["tb_totals"]["unadjusted_net"], "tb_adjusted_total": r["tb_totals"]["adjusted_net"],
        "aje_net_effect": r["tb_totals"]["aje_adjustment"], "gl_rows_after_period_end_ignored": r["gl_ignored"],
        "inputs": r["inputs"], "run_at_utc": r["run_at"],
    }
    write_json(dst / "summary.json", summary)
    summary["out"] = str(dst)
    return summary
