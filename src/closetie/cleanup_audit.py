"""Forensic cleanup and migration audit pack (offline).

`closetie cleanup-audit --in DIR --period-end D --lock-date D --company NAME --out DIR`

Reads four CSV exports (trial_balance, general_ledger, ar_aging, ap_aging), runs nine forensic checks, and writes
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
DETAIL_CODES = {"UNDEPOSITED_ITEM"}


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
    if diff != 0:
        add("TB_OUT_OF_BALANCE", BLOCK, f"Trial balance debits {fmt(tot_d)} and credits {fmt(tot_c)} differ by {fmt(diff)}; "
            "find the one-sided or half-imported entry before anything else.", "trial_balance", None, diff)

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
    for label, entries, code, fname in (("customer", ar_entries, "NEGATIVE_AR_BALANCE", "ar_aging.csv"), ("vendor", ap_entries, "NEGATIVE_AP_BALANCE", "ap_aging.csv")):
        for name, total, n in entries:
            if total < 0:
                add(code, WARN, f"Negative {label} balance {fmt(total)}: an unapplied credit or a payment applied to the wrong {label}.", name, n, total)
    for fname, foot, stated, total in (("ar_aging.csv", ar_foot, ar_stated, ar_total), ("ap_aging.csv", ap_foot, ap_stated, ap_total)):
        for name, n, tot, cells in foot:
            add("AGING_ROW_FOOTING", WARN, f"{fname}: {name} total {fmt(tot)} differs from its aging buckets {fmt(cells)}.", name, n, tot - cells)
        if stated is not None and stated != total:
            add("AGING_TOTAL_FOOTING", WARN, f"{fname}: the printed total {fmt(stated)} differs from the sum of its rows {fmt(total)}.", fname, None, stated - total)

    # 6. aged uncleared bank / credit card items
    for g in gl:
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
    by_txn: dict[str, list] = {}
    for g in gl:
        by_txn.setdefault(g["txn_id"], []).append(g)
    groups: dict[tuple, list] = {}
    for g in gl:
        nm = _norm_name(g["name"])
        if nm and g["net"] != 0:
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
            "tb_debits": tot_d, "tb_credits": tot_c, "gl_ignored": gl_ignored}


# ------------------------------------------------------------------ report
CSS = """
*{box-sizing:border-box}
body{font:10pt/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI","Helvetica Neue",Helvetica,Arial,sans-serif;color:#1E293B;margin:0;background:#F1F5F9;padding:20px 16px}
main{max-width:1120px;margin:0 auto;padding:32px 38px 36px;background:#fff;border-top:5px solid #1B365D;box-shadow:0 1px 4px rgba(15,23,42,.08)}
header.doc-head{padding-bottom:16px;border-bottom:1px solid #CBD5E1;margin-bottom:20px}
h1{font:700 22pt/1.2 Georgia,"Times New Roman",serif;margin:0 0 6px;color:#1B365D;letter-spacing:-.01em}
h2{font:700 13pt/1.3 Georgia,"Times New Roman",serif;margin:28px 0 10px;color:#1B365D;padding-bottom:5px;border-bottom:1.5px solid #E2E8F0}
h3{font:700 10.5pt/1.3 Georgia,"Times New Roman",serif;margin:18px 0 8px;color:#1B365D}
.sub{color:#475569;margin:0 0 8px;font-size:9.5pt;line-height:1.5}
.status{display:inline-block;font-size:8.5pt;font-weight:700;letter-spacing:.06em;text-transform:uppercase;color:#1B365D;background:#EEF2F6;padding:4px 10px;border-left:3px solid #1B365D;margin:4px 0 10px}
.memo{display:table;width:100%;table-layout:fixed;background:#F8FAFC;border:1px solid #CBD5E1;border-top:2px solid #1B365D;margin:12px 0 14px;break-inside:avoid}
.memo>div{display:table-cell;vertical-align:top;padding:11px 12px;border-left:1px solid #E2E8F0}
.memo>div:first-child{border-left:0}
.memo b{display:block;font:700 15.5pt/1.25 Georgia,"Times New Roman",serif;color:#0F172A;font-variant-numeric:tabular-nums;margin-bottom:3px}
.memo span{display:block;font-size:7.8pt;font-weight:600;color:#475569;text-transform:uppercase;letter-spacing:.05em;line-height:1.3}
.memo .gr b{color:#991B1B}.memo .gr.good b{color:#166534}
.takeaway{background:#F8FAFC;border:1px solid #CBD5E1;border-left:4px solid #1B365D;padding:12px 16px;margin:14px 0 16px}
.takeaway.alert{border-left-color:#991B1B;background:#FEF2F2;border-color:#FECACA}
.takeaway .tk-title{font:700 9.5pt/1.3 Georgia,"Times New Roman",serif;color:#0F172A;text-transform:uppercase;letter-spacing:.04em;margin:0 0 6px}
.takeaway ul{margin:0;padding-left:18px;font-size:9.5pt;line-height:1.55;color:#1E293B}
.takeaway li{margin:2px 0}
table{width:100%;border-collapse:collapse;font-size:9.2pt;line-height:1.45;margin:10px 0 16px}
thead th{background:#EEF2F6;color:#1B365D;text-align:left;padding:9px 10px;border-top:1px solid #CBD5E1;border-bottom:2px solid #1B365D;font-weight:700;font-size:8.5pt;letter-spacing:.02em;vertical-align:bottom}
td{padding:8px 10px;border-bottom:1px solid #E2E8F0;vertical-align:top;color:#1E293B;overflow-wrap:break-word}
tbody tr:nth-child(even){background:#FAFCFF}
td.n,th.n,td.d,th.d,td.i,th.i{font-variant-numeric:tabular-nums;white-space:nowrap}
td.n,th.n{text-align:right}
td.i,th.i{white-space:nowrap}
tr.tot td{font-weight:700;border-top:1.5px solid #94A3B8;border-bottom:3px double #1B365D;background:#F8FAFC;color:#0F172A}
tr.row-block td:first-child{border-left:3px solid #991B1B}
tr.row-warn td:first-child{border-left:3px solid #B45309}
tr.row-info td:first-child{border-left:3px solid #64748B}
.sev{display:inline-block;font-size:8.2pt;font-weight:700;letter-spacing:.03em;text-transform:uppercase;white-space:nowrap}
.sev.block{color:#991B1B}.sev.warn{color:#B45309}.sev.info{color:#475569}
.issue-title{font-weight:700;color:#0F172A;display:block;margin-bottom:2px}
.issue-ref{font-size:8.6pt;color:#334155;display:block;margin-bottom:2px}
.issue-code{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:7.6pt;color:#64748B;display:block}
.ev-ref{font-size:8pt;color:#64748B;display:block;margin-top:2px;overflow-wrap:anywhere}
td.c,.code{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:8pt;color:#475569}
.ok{color:#166534;font-weight:700;white-space:nowrap}.bad{color:#991B1B;font-weight:700;white-space:nowrap}.warn-txt{color:#B45309;font-weight:600}
.note{color:#475569;font-size:8.8pt;line-height:1.5;margin:8px 0 12px}
.signoff-table{width:100%;border-collapse:collapse;margin:12px 0 14px;border:1px solid #CBD5E1}
.signoff-table thead th{background:#EEF2F6;color:#1B365D;font-size:8.5pt;text-transform:uppercase;letter-spacing:.04em;padding:9px 12px;border-bottom:2px solid #1B365D}
.signoff-table td{padding:14px 12px 12px;border-bottom:1px solid #E2E8F0;background:#fff;vertical-align:bottom}
.signoff-table tr:nth-child(even) td{background:#fff}
.signoff-table td.sig-role{width:14%;font:700 10pt/1.2 Georgia,"Times New Roman",serif;color:#1B365D;vertical-align:bottom;padding-bottom:14px}
.signoff-table td.sig-field{width:32%}
.signoff-table td.sig-date{width:22%}
.sig-write{border-bottom:1.5px solid #334155;height:30px;width:100%}
@page{size:letter portrait;margin:13mm}
@media print{body{background:#fff;padding:0;font-size:9.3pt}main{max-width:none;padding:0;box-shadow:none}h2{break-after:avoid;margin-top:20px}tr{break-inside:avoid}thead{display:table-header-group}.takeaway,.signoff-table{break-inside:avoid}*{-webkit-print-color-adjust:exact;print-color-adjust:exact}}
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
}


class Raw(str):
    """Markup that is already safe: not escaped again."""


def _h(x) -> str:
    return str(x) if isinstance(x, Raw) else html.escape(str(x), quote=True)


def code_title(code: str) -> str:
    return CODE_TITLES.get(code, code.replace("_", " ").title())


def issue_cell(code: str, ref: str = "") -> Raw:
    parts = [f'<span class="issue-title">{_h(code_title(code))}</span>']
    if ref:
        parts.append(f'<span class="issue-ref">{_h(ref)}</span>')
    parts.append(f'<span class="issue-code">Code: {_h(code)}</span>')
    return Raw("".join(parts))


def table(headers: list, rows: list, total_row: list | None = None, row_classes: list[str] | None = None) -> str:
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
    if total_row:
        out.append(line(total_row, "td", "tot"))
    return "".join(out) + "</tbody></table>"


def sev_label(s: str) -> Raw:
    label = {"block": "Blocking", "warn": "Warning", "info": "Info"}.get(s, s.capitalize())
    return Raw(f'<span class="sev {s}">{label}</span>')


def code_cell(c) -> Raw:
    return Raw(f'<span class="issue-title">{_h(code_title(str(c)))}</span><span class="issue-code">{_h(c)}</span>')


def memo_strip(items: list, grade: str | None = None) -> str:
    """Summary scorecard strip. items: (label, value). grade: optional letter shown first as 'Grade X'."""
    parts = []
    if grade:
        good = " good" if grade in "ABC" else ""
        parts.append(f'<div class="gr{good}"><b>Grade {_h(grade)}</b><span>Cleanup Risk Grade</span></div>')
    parts += [f"<div><b>{_h(v)}</b><span>{_h(l)}</span></div>" for l, v in items]
    return '<div class="memo">' + "".join(parts) + "</div>"


def status_line() -> str:
    return '<p class="status">Status: Draft &mdash; Requires Reviewer Approval</p>'


def takeaway_box(title: str, bullets: list[str], *, alert: bool = False) -> str:
    cls = "takeaway alert" if alert else "takeaway"
    lis = "".join(f"<li>{_h(b)}</li>" for b in bullets)
    return f'<div class="{cls}"><div class="tk-title">{_h(title)}</div><ul>{lis}</ul></div>'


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

    bullets = []
    if c["block"]:
        bullets.append(
            f"Cleanup Risk Grade {r['grade']} ({r['points']} risk points): {c['block']} blocking issue(s) and {c['warn']} warning(s) "
            f"identified across {fmt(r['exposure'])} in total cleanup exposure."
        )
    else:
        bullets.append(f"Cleanup Risk Grade {r['grade']}: no blocking items detected ({c['warn']} warning(s) for review).")
    if tb_diff != 0:
        bullets.append(f"Trial balance is out of balance by {fmt(tb_diff)} and must be resolved before posting adjusting entries.")
    if r["ajes"]:
        bullets.append(f"{len(r['ajes'])} balanced draft adjusting journal entry(ies) prepared below; all require reviewer approval before posting.")

    out = [
        f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Cleanup audit - {_h(company)}</title><style>{CSS}</style></head><body><main>',
        f'<header class="doc-head"><h1>Forensic Cleanup &amp; Migration Audit</h1>'
        f'<p class="sub"><strong>{_h(company)}</strong> &middot; Period End: {period_end} &middot; Books Locked Through: {lock_date} '
        "&middot; Prepared offline by CloseTie (no live data, no AI)</p>"
        + status_line() + "</header>",
        "<h2>1. Executive scorecard</h2>",
        memo_strip(
            [
                ("Blocking Issues", c["block"]),
                ("Warnings", c["warn"]),
                ("Info", c["info"]),
                ("Cleanup Exposure", fmt(r["exposure"])),
                ("Draft AJEs", len(r["ajes"])),
                ("TB Difference", fmt(tb_diff)),
            ],
            grade=r["grade"],
        ),
        takeaway_box("Key Audit Takeaways", bullets, alert=bool(c["block"])),
        '<p class="note">Scoring: 10 points per blocking finding, 2 per warning (A: 0 to 2, B: 3 to 8, C: 9 to 20, D: 21 to 40, E: 41 to 70, F: above 70 or whenever the trial balance is out of balance). '
        "Cleanup exposure sums the absolute value of each primary exception once to show cleanup scope, not financial loss.</p>",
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
            table(
                [("#", "i"), ("Severity", 0), ("Issue & Reference", 0), ("Explanation & Next Step", 0), ("$ Impact", 1)],
                exc_rows,
                row_classes=exc_cls,
            )
        )
    else:
        out.append("<p>No exceptions found.</p>")

    out.append("<h2>4. Proposed adjusting journal entries</h2>" + status_line())
    if r["ajes"]:
        out.append(
            '<p class="note">Only exact reclassifications and exact duplicate reversals are drafted automatically. Every other exception requires human investigation first.</p>'
            + table(
                [("AJE", "i"), ("Date", "d"), ("Account", 0), ("Debit", 1), ("Credit", 1), ("Memo", 0), ("Reason / Finding", 0)],
                [[a.aje_id, a.when, acct, fmt(d) if d else "", fmt(cr) if cr else "", memo, code_cell(a.code)] for a in r["ajes"] for acct, d, cr, memo in a.lines],
            )
        )
    else:
        out.append("<p>No entries drafted.</p>")

    out.append(
        "<h2>5. Before vs after trial balance</h2>"
        + table(
            [("Account", 0), ("Type", 0), ("Unadjusted (Dr+/Cr-)", 1), ("AJE", 1), ("Adjusted", 1)],
            [[t["account"], t["account_type"], fmt(t["unadjusted_net"]), fmt(t["aje_adjustment"]), fmt(t["adjusted_net"])] for t in r["tb_rows"]],
            ["TOTAL (should be 0.00)", "", fmt(tbt["unadjusted_net"]), fmt(tbt["aje_adjustment"]), fmt(tbt["adjusted_net"])],
        )
    )

    out.append(
        "<h2>6. Sign-off</h2>"
        + signoff_block()
        + '<p class="note">Partner sign-off is required for equity reclassifications. No entry above has been posted anywhere; reviewer approval is required before posting.</p></main></body></html>'
    )
    return "".join(out)


# ------------------------------------------------------------------ entry point
def run_cleanup_audit(in_dir, out_dir, *, period_end, lock_date, company: str) -> dict:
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
    }
    write_json(dst / "summary.json", summary)
    summary["out"] = str(dst)
    return summary
