"""Multi-entity month-end close binder (offline).

`closetie close-binder --in DIR --period-end D --group NAME --out DIR [--materiality-pct 15] [--materiality-amt 500]`

Reads current and prior trial balances for every entity, a schedule file that supports the balance sheet, and the
intercompany balances. Runs balance sheet substantiation, month-over-month flux, intercompany tie-out with draft
elimination entries, and a consolidated trial balance, then writes one printable binder. Standard library only.

Conventions (written in the binder too):
  * trial balance P&L accounts hold the month's activity, not year to date;
  * a schedule balance is stated in the account's natural sign: assets as debits, liabilities and equity as credits
    (accumulated depreciation is therefore negative);
  * an intercompany balance is signed debit +, credit -.
"""
from __future__ import annotations

import html
from collections import defaultdict
from datetime import date
import re
from decimal import Decimal
from pathlib import Path

from .provenance import csv_record, footer_html, run_timestamp
from .cleanup_audit import (fix_guide, CSS, STATUS, Raw, _h, brief_box, code_cell, code_title, filterable_findings_table, fmt, issue_cell, memo_strip, render_journal_entries, sev_label, signoff_block, status_line, table)
from .findings import BLOCK, FINDING_FIELDS, INFO, WARN, Finding, summarize, write_json
from .money import q, to_decimal, to_money
from .tabular import InputError, guard_formula, parse_date, read_csv, write_csv

ZERO = Decimal("0.00")
FINDING_OUT_FIELDS = tuple(FINDING_FIELDS) + ("dollar_impact",)
BS_FIELDS = ("entity", "account", "account_type", "tb_balance", "schedule_type", "schedule_balance", "variance",
             "preparer", "evidence_ref", "status")
FLUX_FIELDS = ("entity", "account", "account_type", "statement", "prior", "current", "change", "pct_change", "flag")
IC_FIELDS = ("pair", "entity_a", "entity_b", "a_balance", "b_balance", "net", "status")
ELIM_FIELDS = ("je_id", "date", "entity", "account", "debit", "credit", "memo", "finding_code", "status")
PL_WORDS = ("income", "revenue", "expense", "cost of goods", "cogs")
CREDIT_WORDS = ("liabilit", "payable", "credit card", "equity", "income", "revenue")
DIFF_ACCOUNT = "Unreconciled Intercompany Difference"
SEV_RANK = {BLOCK: 0, WARN: 1, INFO: 2}


def is_pl(account_type: str) -> bool:
    t = account_type.lower()
    return any(w in t for w in PL_WORDS)


def is_expense(account_type: str) -> bool:
    t = account_type.lower()
    return "expense" in t or "cost of goods" in t or "cogs" in t


def natural(net: Decimal, account_type: str) -> Decimal:
    t = account_type.lower()
    return -net if any(w in t for w in CREDIT_WORDS) else net


EQ_FIELDS = ("entity", "assets", "liabilities", "equity", "net_income", "unreconciled_difference", "proof", "status")
ABBREVIATIONS = {"ins": "insurance", "exp": "expense", "exps": "expenses", "acct": "account", "accts": "accounts", "rec": "receivable",
                 "recv": "receivable", "accum": "accumulated", "depr": "depreciation", "deprec": "depreciation", "ppd": "prepaid",
                 "maint": "maintenance", "svc": "service", "rev": "revenue", "misc": "miscellaneous", "equip": "equipment"}


def name_key(account: str) -> str:
    """Account name with casing, punctuation, "(A/P)"-style notes and common abbreviations removed."""
    text = re.sub(r"\([^)]*\)", " ", account.lower()).replace("a/r", "accounts receivable").replace("a/p", "accounts payable").replace("&", " and ")
    return " ".join(ABBREVIATIONS.get(w, w) for w in re.findall(r"[a-z0-9]+", text))


def account_class(account_type: str) -> str:
    """assets / liabilities / equity / net_income, or "" when the type names none of them."""
    t = account_type.lower()
    if is_pl(t):
        return "net_income"
    if "equity" in t:
        return "equity"
    if any(w in t for w in ("liabilit", "payable", "credit card")):
        return "liabilities"
    if any(w in t for w in ("asset", "bank", "receivable", "inventory", "cash")):
        return "assets"
    return ""


def _money(raw, fname: str, row: int, col: str) -> Decimal:
    s = (raw or "").strip()
    if not s:
        return ZERO
    try:
        return to_money(s)
    except ValueError as exc:
        raise InputError(f"{fname} row {row}: {col}: {exc}") from None


def _load_tb(path: Path):
    fname = path.name
    rows = read_csv(path, required=("entity", "account", "account_type", "debit", "credit"))
    bal: dict[tuple, dict] = {}
    tot: dict[str, list] = defaultdict(lambda: [ZERO, ZERO])
    for r in rows:
        if not r["entity"] or not r["account"]:
            raise InputError(f"{fname} row {r['_row']}: entity and account are required")
        d, c = _money(r["debit"], fname, r["_row"], "debit"), _money(r["credit"], fname, r["_row"], "credit")
        b = bal.setdefault((r["entity"], r["account"]), {"type": r["account_type"], "net": ZERO})
        b["net"] += d - c
        tot[r["entity"]][0] += d
        tot[r["entity"]][1] += c
    return bal, dict(tot)


def _load_schedules(path: Path):
    rows = read_csv(path, required=("entity", "account", "schedule_type", "schedule_ending_balance"), optional=("preparer", "evidence_ref"))
    out: dict[tuple, dict] = {}
    for r in rows:
        key = (r["entity"], r["account"])
        s = out.setdefault(key, {"type": [], "bal": ZERO, "preparer": [], "evidence": [], "row": r["_row"]})
        s["bal"] += _money(r["schedule_ending_balance"], path.name, r["_row"], "schedule_ending_balance")
        for k, v in (("type", r["schedule_type"]), ("preparer", r["preparer"]), ("evidence", r["evidence_ref"])):
            if v and v not in s[k]:
                s[k].append(v)
    return out


def _load_ic(path: Path):
    rows = read_csv(path, required=("entity", "counterparty", "account", "balance"))
    out = []
    for r in rows:
        if r["entity"] == r["counterparty"]:
            raise InputError(f"{path.name} row {r['_row']}: an entity cannot be its own counterparty")
        out.append({"entity": r["entity"], "cp": r["counterparty"], "account": r["account"],
                    "bal": _money(r["balance"], path.name, r["_row"], "balance"), "row": r["_row"]})
    return out


def run_binder(src: Path, period_end: date, pct: Decimal, amt: Decimal, fiscal_year_end_month: int = 12) -> dict:
    cur, cur_tot = _load_tb(src / "tb_current.csv")
    pri, pri_tot = _load_tb(src / "tb_prior.csv")
    sched = _load_schedules(src / "schedules.csv")
    ic = _load_ic(src / "intercompany.csv")
    entities = sorted({e for e, _ in cur} | set(cur_tot))

    found: list[tuple[Finding, Decimal]] = []

    def add(code, sev, msg, ref="", row=None, impact=ZERO):
        found.append((Finding(code, sev, msg, ref, row), q(abs(impact))))

    # each entity's own trial balance must balance
    for label, tot in (("current", cur_tot), ("prior", pri_tot)):
        for e, (d, c) in sorted(tot.items()):
            if d != c:
                add("ENTITY_TB_OUT_OF_BALANCE", BLOCK, f"{e}: {label} trial balance debits {fmt(d)} and credits {fmt(c)} differ by {fmt(d - c)}.", e, None, d - c)

    # 1. balance sheet substantiation
    bs_rows = []
    for key in sorted(set(k for k, v in cur.items() if not is_pl(v["type"])) | set(sched)):
        ent, acct = key
        t, s = cur.get(key), sched.get(key)
        if t and is_pl(t["type"]):
            continue
        acct_type = t["type"] if t else (s["type"][0] if s else "")
        tb_bal = natural(t["net"], acct_type) if t else ZERO
        ref = f"{ent} | {acct}"
        if s is None:
            if tb_bal == 0:
                continue
            sev = BLOCK if abs(tb_bal) > amt else WARN
            add("SCHEDULE_MISSING", sev, f"No supporting schedule for {acct} ({fmt(tb_bal)}).", ref, None, tb_bal)
            bs_rows.append({"entity": ent, "account": acct, "account_type": acct_type, "tb_balance": tb_bal, "schedule_type": "",
                            "schedule_balance": "", "variance": tb_bal, "preparer": "", "evidence_ref": "", "status": "MISSING SCHEDULE"})
            continue
        var = s["bal"] - tb_bal
        status = "TIES" if var == 0 else "VARIANCE"
        if var != 0:
            add("SCHEDULE_VARIANCE", BLOCK if abs(var) > amt else WARN,
                f"{acct}: schedule {fmt(s['bal'])} vs trial balance {fmt(tb_bal)}, variance {fmt(var)}.", ref, s["row"], var)
        if not s["evidence"] or not s["preparer"]:
            missing_what = ("neither a preparer nor an evidence reference" if not s["preparer"] and not s["evidence"]
                            else "no preparer" if not s["preparer"] else "no evidence reference")
            add("SCHEDULE_NO_EVIDENCE", WARN, f"{acct}: the schedule has {missing_what}; a reviewer cannot trace it.", ref, s["row"])
        bs_rows.append({"entity": ent, "account": acct, "account_type": acct_type, "tb_balance": tb_bal, "schedule_type": "; ".join(s["type"]),
                        "schedule_balance": s["bal"], "variance": var, "preparer": "; ".join(s["preparer"]),
                        "evidence_ref": "; ".join(s["evidence"]), "status": status})

    # 2. flux
    flux_rows = []
    for key in sorted(set(cur) | set(pri)):
        ent, acct = key
        typ = (cur.get(key) or pri.get(key))["type"]
        c = natural(cur[key]["net"], typ) if key in cur else ZERO
        p = natural(pri[key]["net"], typ) if key in pri else ZERO
        if c == 0 and p == 0:
            continue
        change = c - p
        pct_change = (change / abs(p) * 100).quantize(Decimal("0.1")) if p != 0 else None
        flag, ref = "", f"{ent} | {acct}"
        if is_pl(typ) and is_expense(typ) and p > amt and c == 0:
            flag = "MISSED_ACCRUAL_SUSPECT"
            add(flag, WARN, f"{acct} was {fmt(p)} last month and is zero now (100% drop): a recurring expense may be missing an accrual.", ref, None, p)
        elif abs(change) > amt and (p == 0 or abs(change) * 100 > pct * abs(p)):
            flag = "EXPLANATION_REQUIRED"
            how = "new this month" if p == 0 else f"{pct_change}%"
            add(flag, WARN, f"{acct} moved {fmt(change)} ({how}), above both {pct}% and {fmt(amt)}: get an explanation.", ref, None, change)
        flux_rows.append({"entity": ent, "account": acct, "account_type": typ, "statement": "P&L" if is_pl(typ) else "BS", "prior": p,
                          "current": c, "change": change, "pct_change": "" if pct_change is None else pct_change, "flag": flag})

    # 3. intercompany
    names = set(entities)
    for n in sorted({x for r in ic for x in (r["entity"], r["cp"])} - names):
        add("IC_UNKNOWN_ENTITY", WARN, f"{n} appears in intercompany.csv but has no trial balance.", n)
    by_acct: dict[tuple, Decimal] = defaultdict(lambda: ZERO)
    for r in ic:
        by_acct[(r["entity"], r["account"])] += r["bal"]
    for (ent, acct), tot in sorted(by_acct.items()):
        t = cur.get((ent, acct))
        if t is None:
            add("IC_ACCOUNT_NOT_IN_TB", WARN, f"{ent}: intercompany account {acct} ({fmt(tot)}) is not in the trial balance.", f"{ent} | {acct}", None, tot)
        elif t["net"] != tot:
            add("IC_TB_VARIANCE", BLOCK, f"{ent}: intercompany listing for {acct} is {fmt(tot)} but the trial balance shows {fmt(t['net'])}.",
                f"{ent} | {acct}", None, tot - t["net"])
    pairs: dict[tuple, list] = defaultdict(list)
    for r in ic:
        pairs[tuple(sorted((r["entity"], r["cp"])))].append(r)
    ic_rows, elim, elim_by_account = [], [], defaultdict(lambda: ZERO)
    for n, (pair, rs) in enumerate(sorted(pairs.items()), 1):
        a_bal = sum((r["bal"] for r in rs if r["entity"] == pair[0]), ZERO)
        b_bal = sum((r["bal"] for r in rs if r["entity"] == pair[1]), ZERO)
        net = a_bal + b_bal
        pid = f"IC-{n:02d}"
        ic_rows.append({"pair": pid, "entity_a": pair[0], "entity_b": pair[1], "a_balance": a_bal, "b_balance": b_bal, "net": net,
                        "status": "ELIMINATES" if net == 0 else "MISMATCH"})
        if net != 0:
            add("IC_MISMATCH", BLOCK, f"{pair[0]} and {pair[1]} do not agree: {pair[0]} shows {fmt(a_bal)}, {pair[1]} shows {fmt(b_bal)}, "
                f"net {fmt(net)} instead of 0.00. Agree the balance with both entities. The draft elimination parks the difference in {DIFF_ACCOUNT}.",
                f"{pair[0]} / {pair[1]}", None, net)
        lines = [(r["entity"], r["account"], max(-r["bal"], ZERO), max(r["bal"], ZERO)) for r in rs if r["bal"] != 0]
        if not lines:
            continue
        memo = f"Eliminate intercompany {pair[0]} / {pair[1]}" + ("" if net == 0 else f" - MISMATCH {fmt(net)}: investigate before posting")
        if net != 0:
            lines.append(("(group)", DIFF_ACCOUNT, max(net, ZERO), max(-net, ZERO)))
        lines.sort(key=lambda ln: ln[3] > 0)           # debits first
        if sum((ln[2] for ln in lines), ZERO) != sum((ln[3] for ln in lines), ZERO):
            raise ValueError(f"elimination {pid} does not balance")
        for ent, acct, d, c in lines:
            elim.append({"je_id": f"ELIM-{n:02d}", "date": period_end, "entity": ent, "account": acct, "debit": d if d else "", "credit": c if c else "",
                         "memo": memo, "finding_code": "IC_ELIMINATION" if net == 0 else "IC_MISMATCH", "status": STATUS})
            elim_by_account[acct] += d - c

    # 4. consolidated trial balance
    accts: dict[str, str] = {}
    for (e, a), v in cur.items():
        accts.setdefault(a, v["type"])
    for a in elim_by_account:
        accts.setdefault(a, "(elimination difference)" if a == DIFF_ACCOUNT else "(not in trial balance)")
    cols = {e: guard_formula(e) for e in entities}
    cons_fields = ["account", "account_type"] + list(cols.values()) + ["combined", "eliminations", "consolidated"]
    cons_rows = []
    for a in sorted(accts):
        row = {"account": a, "account_type": accts[a]}
        for e in entities:
            row[cols[e]] = cur[(e, a)]["net"] if (e, a) in cur else ZERO
        row["combined"] = sum((row[cols[e]] for e in entities), ZERO)
        row["eliminations"] = elim_by_account.get(a, ZERO)
        row["consolidated"] = row["combined"] + row["eliminations"]
        cons_rows.append(row)
    totals = {k: sum((r[k] for r in cons_rows), ZERO) for k in cons_fields[2:]}

    # 5. accounting equation proof, per entity and consolidated
    def prove(label: str, lines: list) -> dict:
        sums = {k: ZERO for k in ("assets", "liabilities", "equity", "net_income", "unreconciled_difference")}
        unknown = []
        for account, account_type, net in lines:
            cls = "unreconciled_difference" if account == DIFF_ACCOUNT else account_class(account_type)
            if not cls:
                unknown.append(f"{account} ({account_type or 'no type'})")
            else:
                sums[cls] += net if cls == "assets" else -net
        proof = sums["assets"] - sums["liabilities"] - sums["equity"] - sums["net_income"] - sums["unreconciled_difference"]
        ok = proof == 0 and not unknown
        if not ok:
            why = (f"account types that are neither asset, liability, equity, income nor expense: {', '.join(unknown)}" if unknown
                   else f"assets less liabilities, equity and net income leaves {fmt(proof)}")
            add("ACCOUNTING_EQ_CHECK", BLOCK, f"{label}: {why}.", label, None, proof)
        return {"entity": label, **sums, "proof": proof, "status": "PROVED" if ok else "NOT PROVED"}

    equation = [prove(e, [(a, v["type"], v["net"]) for (ent, a), v in sorted(cur.items()) if ent == e]) for e in entities]
    equation.append(prove("Consolidated", [(r["account"], r["account_type"], r["consolidated"]) for r in cons_rows]))

    # 6. one account, several spellings across entities
    spellings: dict[str, dict] = defaultdict(lambda: defaultdict(set))
    for e, a in cur:
        spellings[name_key(a)][a].add(e)
    for key, names in sorted(spellings.items()):
        if len(names) > 1 and len(set().union(*names.values())) > 1:
            listing = "; ".join(f"'{a}' in {', '.join(sorted(es))}" for a, es in sorted(names.items()))
            add("ACCOUNT_NAME_DRIFT", WARN, f"Likely the same account under different names: {listing}. The consolidation keeps them as separate lines.",
                " / ".join(sorted(names)))

    # 7. retained earnings should not move mid-year
    if period_end.month not in (fiscal_year_end_month, fiscal_year_end_month % 12 + 1):
        for e, a in sorted(set(cur) | set(pri)):
            if "retained earnings" in a.lower():
                now = -cur[(e, a)]["net"] if (e, a) in cur else ZERO
                before = -pri[(e, a)]["net"] if (e, a) in pri else ZERO
                if now != before:
                    add("PRIOR_RE_CHANGE", WARN, f"{e}: {a} moved from {fmt(before)} to {fmt(now)} outside the year-end months (fiscal year end month "
                        f"{fiscal_year_end_month}).", f"{e} | {a}", None, now - before)

    found.sort(key=lambda x: (SEV_RANK[x[0].severity], -x[1], x[0].code, x[0].ref))
    return {"found": found, "bs": bs_rows, "flux": flux_rows, "ic": ic_rows, "elim": elim, "cons": cons_rows, "cons_fields": cons_fields,
            "cons_totals": totals, "equation": equation, "entities": entities, "elim_count": len({e["je_id"] for e in elim})}


# ------------------------------------------------------------------ binder
EXTRA_CSS = """
@page{size:letter landscape;margin:11mm}
nav.binder-nav{display:flex;flex-wrap:wrap;align-items:center;gap:8px;background:#F8FAFC;border:1px solid #CBD5E1;border-radius:5px;padding:10px 14px;margin:0 0 22px}
nav.binder-nav b{font-size:8pt;text-transform:uppercase;letter-spacing:.06em;color:#64748B;margin-right:4px}
nav.binder-nav a{font-size:8.6pt;font-weight:600;color:#0F2942;background:#fff;border:1px solid #CBD5E1;border-radius:4px;padding:4px 10px;text-decoration:none}
nav.binder-nav a:hover{background:#0F2942;color:#fff;border-color:#0F2942}
section{break-before:page}section:first-of-type{break-before:auto}
@media print{body{font-size:8.8pt}table{font-size:8.2pt}thead th{padding:7px 8px}td{padding:6px 8px}nav.binder-nav{margin-bottom:10px}}
"""
sev_badge = sev_label


def _flux_flag_cell(flag: str) -> Raw:
    if not flag:
        return Raw("")
    cls = "bad" if flag == "MISSED_ACCRUAL_SUSPECT" else "warn-txt"
    return Raw(f'<span class="{cls}">{_h(code_title(flag))}</span><span class="issue-meta"><code>{_h(flag)}</code></span>')


def _sched_cell(sched_type: str, ev_ref: str) -> Raw:
    if not sched_type and not ev_ref:
        return Raw('<span class="issue-meta">None provided</span>')
    parts = []
    if sched_type:
        parts.append(f"<strong>{_h(sched_type)}</strong>")
    if ev_ref:
        parts.append(f'<span class="ev-ref">{_h(ev_ref)}</span>')
    else:
        parts.append('<span class="ev-ref">No evidence reference</span>')
    return Raw("".join(parts))


def build_html(group: str, period_end: date, pct: Decimal, amt: Decimal, r: dict, counts: dict) -> str:
    sections = [("s1", "1. Summary"), ("s2", "2. Balance Sheet"), ("s3", "3. Flux Analysis"), ("s4", "4. Intercompany"),
                ("s5", "5. Consolidated TB"), ("s6", "6. Findings"), ("s7", "7. Sign-Off")]
    ready = counts["block"] == 0
    tbs = r["cons_totals"]
    tied = sum(x["status"] == "TIES" for x in r["bs"])
    total_bs = len(r["bs"])
    flagged = [x for x in r["flux"] if x["flag"]]

    brief_items = [
        (
            "Close Status",
            "Ready for reviewer sign-off with zero blocking items."
            if ready
            else f"Not ready to lock books: {counts['block']} blocking issue(s) must be cleared first.",
        ),
        (
            "Substantiation",
            f"{tied} of {total_bs} balance sheet accounts tie cleanly to supporting schedules.",
        ),
        (
            "Flux & Consolidation",
            f"{len(flagged)} material variance(s) flagged above {pct}% / {fmt(amt)}; {r['elim_count']} balanced elimination JE(s) drafted; consolidated TB nets to {fmt(tbs['consolidated'])}.",
        ),
    ]

    out = [
        f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Close binder - {_h(group)} - {period_end}</title><style>{CSS}{EXTRA_CSS}</style></head><body><main>',
        '<header class="doc-head"><div>'
        '<div class="eyebrow">CloseTie Workpaper &middot; Multi-Entity Close Pack</div>'
        "<h1>Month-End Close Binder</h1>"
        '<div class="meta-pills">'
        f'<span class="pill">Group: <strong>{_h(group)}</strong></span>'
        f'<span class="pill">Period End: <strong>{period_end}</strong></span>'
        f'<span class="pill">Entities: <strong>{_h(", ".join(r["entities"]))}</strong></span>'
        '<span class="pill">Mode: <strong>Offline &middot; Deterministic</strong></span>'
        "</div></div>"
        + status_line()
        + "</header>"
        + '<nav class="binder-nav"><b>Index</b>' + "".join(f'<a href="#{i}">{t}</a>' for i, t in sections) + "</nav>",
    ]

    out.append(
        '<section id="s1"><h2>1. Summary</h2>'
        + memo_strip([
            ("Blocking Issues", counts["block"], "kpi-block" if counts["block"] else ""),
            ("Warnings", counts["warn"], "kpi-warn" if counts["warn"] else ""),
            ("Info", counts["info"]),
            ("Entities", len(r["entities"])),
            ("Elimination JEs", r["elim_count"]),
            ("Consolidated Total", fmt(tbs["consolidated"])),
        ])
        + brief_box("Close Readiness Summary", brief_items)
        + f'<p class="note">Flux materiality threshold: movement greater than {pct}% and greater than {fmt(amt)}. '
          f'Schedule variances above {fmt(amt)} block close; smaller variances warn. '
          "P&amp;L accounts represent period activity. Schedule balances use natural account signs (assets debit, liabilities and equity credit). Intercompany balances are signed Dr+ / Cr-.</p></section>"
    )

    out.append(
        '<section id="s2"><h2>2. Balance sheet substantiation</h2>'
        + table(
            [("Entity", 0), ("Account", 0), ("TB Balance", 1), ("Schedule & Evidence", 0), ("Schedule Bal.", 1), ("Variance", 1), ("Preparer", 0), ("Result", 0)],
            [
                [
                    x["entity"],
                    x["account"],
                    fmt(x["tb_balance"]),
                    _sched_cell(x["schedule_type"], x["evidence_ref"]),
                    fmt(x["schedule_balance"]) if x["schedule_balance"] != "" else "",
                    fmt(x["variance"]),
                    x["preparer"] or Raw('<span class="issue-meta">Unassigned</span>'),
                    Raw(f'<span class="{"ok" if x["status"] == "TIES" else "bad"}">{"Ties" if x["status"] == "TIES" else "Missing Schedule" if x["status"] == "MISSING SCHEDULE" else "Variance"}</span>'),
                ]
                for x in r["bs"]
            ],
        )
        + "</section>"
    )

    out.append(
        '<section id="s3"><h2>3. Flux analysis (flagged lines; full list in flux_analysis.csv)</h2>'
        + (
            table(
                [("Entity", 0), ("Account", 0), ("Prior", 1), ("Current", 1), ("Change", 1), ("%", 1), ("Flag & Code", 0)],
                [[x["entity"], x["account"], fmt(x["prior"]), fmt(x["current"]), fmt(x["change"]), f"{x['pct_change']}%" if x["pct_change"] != "" else "New", _flux_flag_cell(x["flag"])] for x in flagged],
            )
            if flagged
            else "<p>No flagged movements.</p>"
        )
        + "</section>"
    )

    # Group elimination JE lines by je_id into CPA journal cards
    elim_groups: dict[str, dict] = {}
    for x in r["elim"]:
        g = elim_groups.setdefault(
            x["je_id"],
            {"id": x["je_id"], "date": x["date"].isoformat(), "code": x["finding_code"], "memo": x["memo"], "lines": []},
        )
        g["lines"].append({
            "entity": x["entity"],
            "account": x["account"],
            "debit": x["debit"] if x["debit"] != "" else ZERO,
            "credit": x["credit"] if x["credit"] != "" else ZERO,
        })

    out.append(
        '<section id="s4"><h2>4. Intercompany eliminations</h2>'
        + table(
            [("Pair", "i"), ("Entity A", 0), ("Entity B", 0), ("Entity A Balance", 1), ("Entity B Balance", 1), ("Net", 1), ("Result", 0)],
            [
                [
                    x["pair"], x["entity_a"], x["entity_b"], fmt(x["a_balance"]), fmt(x["b_balance"]), fmt(x["net"]),
                    Raw(f'<span class="{"ok" if x["status"] == "ELIMINATES" else "bad"}">{"Eliminates" if x["status"] == "ELIMINATES" else "Mismatch"}</span>'),
                ]
                for x in r["ic"]
            ],
        )
        + "<h3>Draft elimination journal entries</h3>"
        + status_line()
        + (render_journal_entries(list(elim_groups.values()), show_entity=True) if elim_groups else "<p>No elimination entries drafted.</p>")
        + "</section>"
    )

    hdr = [("Account", 0)] + [(e, 1) for e in r["entities"]] + [("Combined", 1), ("Eliminations", 1), ("Consolidated", 1)]
    body = [[x["account"]] + [fmt(x[guard_formula(e)]) for e in r["entities"]] + [fmt(x["combined"]), fmt(x["eliminations"]), fmt(x["consolidated"])] for x in r["cons"]]
    tot = ["TOTAL (should be 0.00)"] + [fmt(tbs[guard_formula(e)]) for e in r["entities"]] + [fmt(tbs["combined"]), fmt(tbs["eliminations"]), fmt(tbs["consolidated"])]
    eq_table = table(
        [("Entity", 0), ("Assets", 1), ("Liabilities", 1), ("Equity", 1), ("Net Income", 1), ("Unreconciled IC", 1), ("Proof (0.00)", 1), ("Result", 0)],
        [[x["entity"], *(fmt(x[k]) for k in EQ_FIELDS[1:-1]),
          Raw(f'<span class="{"ok" if x["status"] == "PROVED" else "bad"}">{"Proved" if x["status"] == "PROVED" else "Not proved"}</span>')] for x in r["equation"]])
    out.append('<section id="s5"><h2>5. Consolidated trial balance (Dr+ / Cr-)</h2>' + table(hdr, body, tot)
               + "<h3>Accounting equation: assets = liabilities + equity + net income</h3>" + eq_table + "</section>")

    if r["found"]:
        f_rows = [[i, sev_badge(f.severity), issue_cell(f.code, f.ref), f.message, fmt(imp)] for i, (f, imp) in enumerate(r["found"], 1)]
        f_cls = [f"row-{f.severity}" for f, _ in r["found"]]
        out.append(
            '<section id="s6"><h2>6. Findings register</h2>'
            + filterable_findings_table(
                "cb",
                [("#", "i"), ("Severity", 0), ("Issue & Reference", 0), ("What Happened & Action Required", 0), ("$ Impact", 1)],
                f_rows,
                f_cls,
                counts,
            )
            + fix_guide(f.code for f, _ in r["found"])
            + "</section>"
        )
    else:
        out.append('<section id="s6"><h2>6. Findings register</h2><p>No findings.</p></section>')

    out.append(
        '<section id="s7"><h2>7. Sign-off</h2>'
        + signoff_block()
        + '<p class="note">Nothing in this binder has been posted. Draft entries require reviewer approval before posting.</p></section>' + footer_html(r.get("inputs", []), r.get("run_at", "")) + '</main></body></html>'
    )
    return "".join(out)


# ------------------------------------------------------------------ entry point
def run_close_binder(in_dir, out_dir, *, period_end, group: str, materiality_pct="15", materiality_amt="500",
                     fiscal_year_end_month: int = 12, inputs: list | None = None) -> dict:
    src, dst = Path(in_dir), Path(out_dir)
    if not src.is_dir():
        raise InputError(f"--in: not a folder: {src}")
    if not group.strip():
        raise InputError("--group: give the group name")
    try:
        period_end = parse_date(period_end)
        pct, amt = to_decimal(materiality_pct), q(to_decimal(materiality_amt))
    except ValueError as exc:
        raise InputError(str(exc)) from None
    if pct < 0 or amt < 0:
        raise InputError("materiality must not be negative")
    r = run_binder(src, period_end, pct, amt, int(fiscal_year_end_month))
    r["inputs"] = inputs or [csv_record(src / n) for n in ("tb_current.csv", "tb_prior.csv", "schedules.csv", "intercompany.csv")]
    r["run_at"] = run_timestamp()
    findings = [f for f, _ in r["found"]]
    counts = summarize(findings)

    write_csv(dst / "bs_tieout.csv", BS_FIELDS, r["bs"])
    write_csv(dst / "flux_analysis.csv", FLUX_FIELDS, r["flux"])
    write_csv(dst / "ic_eliminations.csv", IC_FIELDS, r["ic"])
    write_csv(dst / "elimination_jes.csv", ELIM_FIELDS, r["elim"])
    write_csv(dst / "consolidated_tb.csv", r["cons_fields"], r["cons"] + [{"account": "TOTAL", "account_type": "", **r["cons_totals"]}])
    write_csv(dst / "findings.csv", FINDING_OUT_FIELDS, ({**f.as_row(), "dollar_impact": imp} for f, imp in r["found"]))
    write_csv(dst / "accounting_equation.csv", EQ_FIELDS, r["equation"])
    (dst / "close_binder.html").write_text(build_html(group, period_end, pct, amt, r, counts), encoding="utf-8")
    summary = {
        "group": group, "period_end": period_end.isoformat(), "materiality_pct": pct, "materiality_amt": amt, "entities": r["entities"],
        "counts": counts, "binder_status": "READY FOR REVIEW" if counts["block"] == 0 else f"NOT READY: {counts['block']} blocking item(s)",
        "bs_accounts_tested": len(r["bs"]), "bs_ties": sum(x["status"] == "TIES" for x in r["bs"]),
        "schedules_missing": sum(x["status"] == "MISSING SCHEDULE" for x in r["bs"]),
        "flux_flags": sum(bool(x["flag"]) for x in r["flux"]), "ic_pairs": len(r["ic"]), "ic_mismatches": sum(x["status"] == "MISMATCH" for x in r["ic"]),
        "elimination_je_count": r["elim_count"], "combined_total": r["cons_totals"]["combined"], "eliminations_total": r["cons_totals"]["eliminations"],
        "consolidated_total": r["cons_totals"]["consolidated"],
        "total_dollar_exposure": sum((imp for f, imp in r["found"]), ZERO),
        "inputs": r["inputs"], "run_at_utc": r["run_at"],
    }
    write_json(dst / "summary.json", summary)
    summary["out"] = str(dst)
    return summary
