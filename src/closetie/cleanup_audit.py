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
body{font:10.5pt/1.4 "Helvetica Neue",Helvetica,Arial,sans-serif;color:#111827;margin:0;background:#fff}
main{max-width:1000px;margin:0 auto;padding:0 30px 26px;background:#fff;border-top:4px solid #1B365D}
h1{font:700 24pt/1.15 Georgia,"Times New Roman",serif;margin:20px 0 4px;color:#1B365D}
h2{font:700 13.5pt/1.25 Georgia,"Times New Roman",serif;margin:22px 0 8px;color:#1B365D}
.sub{color:#475569;margin:0 0 6px;font-size:10pt}
.status{font-style:italic;font-variant:small-caps;letter-spacing:.03em;color:#475569;margin:2px 0 8px}
.memo{display:flex;flex-wrap:wrap;background:#F8FAFC;border-top:1.5px solid #1B365D;border-bottom:1px solid #CBD5E1;margin:8px 0 6px}
.memo>div{flex:1;min-width:110px;padding:9px 12px;border-left:1px solid #CBD5E1}.memo>div:first-child{border-left:0}
.memo b{display:block;font:700 16pt/1.2 Georgia,"Times New Roman",serif;color:#111827;font-variant-numeric:tabular-nums}
.memo span{font-size:8.5pt;color:#475569;text-transform:uppercase;letter-spacing:.05em}
.memo .gr b{color:#991B1B}.memo .gr.good b{color:#111827}
table{width:100%;border-collapse:collapse;font-size:10pt;margin-top:6px}
thead th{background:#EEF2F6;color:#1B365D;text-align:left;padding:6px 8px;border:0;border-bottom:1.5px solid #1B365D;font-weight:700}
td{padding:4px 8px;border:0;vertical-align:top;color:#111827}
tbody tr:nth-child(even){background:#F8FAFC}
td.n,th.n,td.d,th.d,td.i,th.i{font-variant-numeric:tabular-nums;white-space:nowrap}td.n,th.n{text-align:right}
tr.tot td{font-weight:700;border-top:1px solid #CBD5E1;border-bottom:3px double #1B365D;background:#fff}
.sev{font-size:10pt}.sev.block{color:#991B1B;font-weight:700}.sev.warn{color:#92400E;font-weight:600}.sev.info{color:#475569}
td.c,.code{font-size:8.5pt;color:#475569;font-weight:400}
.ok{color:#111827}.bad{color:#991B1B;font-weight:700}
.note{color:#475569;font-size:9pt}
.signoff{width:100%;margin-top:10px}.sigrow{display:flex;align-items:flex-end;gap:28px;margin:0 0 16px}
.sigrow .role{width:90px;font-weight:700;font-family:Georgia,"Times New Roman",serif;color:#1B365D}
.sigcell{flex:1}.sigcell .line{border-bottom:1px solid #111827;height:26px}.sigcell span{font-size:8pt;color:#475569;text-transform:uppercase;letter-spacing:.05em}
@page{size:letter;margin:14mm}
@media print{main{max-width:none;padding:0 0 10px}h2{break-after:avoid}tr{break-inside:avoid}thead{display:table-header-group}.signoff{break-inside:avoid}*{-webkit-print-color-adjust:exact;print-color-adjust:exact}}
"""
GRADE_COLOURS = {"A": "#1e7a3c", "B": "#4c8c2b", "C": "#b28900", "D": "#c46a00", "E": "#b3261e", "F": "#7a1010"}   # kept for compatibility; the report uses ink text


class Raw(str):
    """Markup that is already safe: not escaped again."""


def _h(x) -> str:
    return str(x) if isinstance(x, Raw) else html.escape(str(x), quote=True)


def table(headers: list, rows: list, total_row: list | None = None) -> str:
    """headers: (label, kind); kind 0 text, 1 number, "d" date, "c" code. Cells are escaped unless Raw."""
    def cls(kind):
        c = {1: "n", "d": "d", "c": "c", "i": "i"}.get(kind, "")
        return f' class="{c}"' if c else ""

    def line(cells, tag, row_cls=""):
        return f"<tr{row_cls}>" + "".join(f"<{tag}{cls(headers[i][1])}>{_h(c)}</{tag}>" for i, c in enumerate(cells)) + "</tr>"

    out = ["<table><thead>", line([h for h, _ in headers], "th"), "</thead><tbody>"]
    out += [line(r, "td") for r in rows]
    if total_row:
        out.append(line(total_row, "td", ' class="tot"'))
    return "".join(out) + "</tbody></table>"


def sev_label(s: str) -> Raw:
    return Raw(f"<span class=\"sev {s}\">{s.capitalize()}</span>")


def code_cell(c) -> Raw:
    return Raw(f"<span class=\"code\">{_h(c)}</span>")


def memo_strip(items: list, grade: str | None = None) -> str:
    """Flat summary strip. items: (label, value). grade: optional letter shown first as 'Grade X'."""
    parts = []
    if grade:
        good = " good" if grade in "ABC" else ""
        parts.append(f"<div class=\"gr{good}\"><b>Grade {_h(grade)}</b><span>Cleanup risk grade</span></div>")
    parts += [f"<div><b>{_h(v)}</b><span>{_h(l)}</span></div>" for l, v in items]
    return "<div class=\"memo\">" + "".join(parts) + "</div>"


def status_line() -> str:
    return "<p class=\"status\">Status: Draft &mdash; Requires Reviewer Approval</p>"


def signoff_block() -> str:
    rows = "".join(f"<div class=\"sigrow\"><div class=\"role\">{r}</div>"
                   + "".join(f"<div class=\"sigcell\"><div class=\"line\"></div><span>{x}</span></div>" for x in ("Name", "Signature", "Date"))
                   + "</div>" for r in ("Preparer", "Reviewer", "Partner"))
    return f"<div class=\"signoff\">{rows}</div>"


def build_html(company: str, period_end: date, lock_date: date, r: dict) -> str:
    c = r["counts"]
    tbt = r["tb_totals"]
    out = [f"<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>Cleanup audit - {_h(company)}</title><style>{CSS}</style></head><body><main>",
           f"<h1>Forensic Cleanup &amp; Migration Audit</h1><p class=\"sub\">{_h(company)} &middot; period end {period_end} &middot; books locked through {lock_date}"
           " &middot; prepared offline by CloseTie (no live data, no AI)</p>", status_line(),
           "<h2>1. Executive scorecard</h2>",
           memo_strip([("Blocking", c["block"]), ("Warnings", c["warn"]), ("Info", c["info"]), ("Dollar exposure", fmt(r["exposure"])),
                       ("Draft AJEs", len(r["ajes"])), ("TB difference", fmt(r["tb_debits"] - r["tb_credits"]))], grade=r["grade"]),
           "<p class=\"note\">Grade: 10 points per blocking finding, 2 per warning. A 0-2, B 3-8, C 9-20, D 21-40, E 41-70, F above 70, "
           f"and F whenever the trial balance does not balance. This file: {_h(r['points'])} points. Dollar exposure adds the absolute value of each "
           "exception once; it is a size of the clean-up, not a loss figure.</p>"]

    rows = []
    for label, _, agg, tbv, var in r["tie"]:
        ok = var == 0
        rows.append([label, fmt(agg), fmt(tbv), fmt(var), Raw(f"<span class=\"{'ok' if ok else 'bad'}\">{'Ties' if ok else 'Does not tie'}</span>")])
    out.append("<h2>2. Sub-ledger tie-out</h2>" + table([("Account", 0), ("Aging report", 1), ("Trial balance", 1), ("Variance", 1), ("Result", 0)], rows))

    out.append("<h2>3. Prioritized exception register</h2>")
    if r["exceptions"]:
        out.append(table([("#", "i"), ("Severity", 0), ("Code", "c"), ("Reference", 0), ("What was found", 0), ("$ impact", 1)],
                         [[i, sev_label(e.finding.severity), e.finding.code, e.finding.ref, e.finding.message, fmt(e.impact)]
                          for i, e in enumerate(r["exceptions"], 1)]))
    else:
        out.append("<p>No exceptions found.</p>")

    out.append("<h2>4. Proposed adjusting journal entries</h2>" + status_line())
    if r["ajes"]:
        out.append("<p class=\"note\">Only exact reclasses and exact reversals are drafted. Every other exception needs a person to investigate first.</p>"
                   + table([("AJE", "i"), ("Date", "d"), ("Account", 0), ("Debit", 1), ("Credit", 1), ("Memo", 0), ("Finding", "c")],
                           [[a.aje_id, a.when, acct, fmt(d) if d else "", fmt(cr) if cr else "", memo, a.code] for a in r["ajes"] for acct, d, cr, memo in a.lines]))
    else:
        out.append("<p>No entries drafted.</p>")

    out.append("<h2>5. Before vs after trial balance</h2>" + table(
        [("Account", 0), ("Type", 0), ("Unadjusted (Dr+/Cr-)", 1), ("AJE", 1), ("Adjusted", 1)],
        [[t["account"], t["account_type"], fmt(t["unadjusted_net"]), fmt(t["aje_adjustment"]), fmt(t["adjusted_net"])] for t in r["tb_rows"]],
        ["TOTAL (should be 0.00)", "", fmt(tbt["unadjusted_net"]), fmt(tbt["aje_adjustment"]), fmt(tbt["adjusted_net"])]))

    out.append("<h2>6. Sign-off</h2>" + signoff_block()
               + "<p class=\"note\">Partner sign-off is required for equity reclasses. No entry above has been posted anywhere. Nothing is posted until a reviewer approves it.</p></main></body></html>")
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
