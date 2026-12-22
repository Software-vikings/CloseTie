"""3-way payment-processor clearing reconciliation (offline): Stripe or PayPal.

`closetie clearing-rec --in DIR --processor stripe|paypal --period-end D --out DIR`

Ties each payout's net amount three ways: the processor's payout report, the bank deposit, and the clearing account in
the general ledger. Finds the usual failures (fees or refunds never booked, sales booked net of fees, deposits missing
from the ledger, late settlement, an unexplained clearing balance) and drafts balanced journal entries for the ones
that have one exact fix. Standard library only, deterministic, no network.

Booking model assumed (written in the report too):
  sale     Dr Clearing (gross)   Cr Sales Revenue
  fees     Dr Processing Fees    Cr Clearing        refund   Dr Refunds        Cr Clearing
  dispute  Dr Chargeback Losses  Cr Clearing        reserve  Dr Reserve Rec.   Cr Clearing
  payout   Dr Bank (net)         Cr Clearing
A ledger line is tied to a payout when its memo contains the payout id. Credit memos are classified by the first of
these words found: dispute/chargeback, refund, reserve, fee, payout/deposit/transfer/settlement.
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from .provenance import csv_record, footer_html, run_timestamp
from .cleanup_audit import fix_guide, CSS, STATUS, Raw, _h, brief_box, code_cell, code_title, filterable_findings_table, fmt, issue_cell, memo_strip, render_journal_entries, side, sev_label, signoff_block, status_line, table
REC_CSS = "@page{size:letter landscape;margin:11mm}@media print{body{font-size:8.9pt}table{font-size:8.2pt}thead th{padding:7px 7px}td{padding:6px 7px}}"
from .findings import BLOCK, FINDING_FIELDS, INFO, WARN, Finding, summarize, write_json
from .money import q, to_money
from .tabular import InputError, parse_date, read_csv, write_csv

ZERO = Decimal("0.00")
FINDING_OUT_FIELDS = tuple(FINDING_FIELDS) + ("dollar_impact",)
AJE_FIELDS = ("aje_id", "date", "account", "debit", "credit", "memo", "finding_code", "status")
REC_FIELDS = ("payout_id", "payout_date", "net_payout", "bank_date", "bank_ref", "bank_amount", "bank_lag_bdays", "gl_payout_date",
              "gl_payout_amount", "gl_sales", "gl_fees", "gl_refunds", "gl_disputes", "gl_reserve", "status")
UNTAGGED_BEFORE_DAYS, UNTAGGED_AFTER_DAYS = 3, 14      # an untagged ledger credit pairs with a payout only inside this window
MAX_LAG_BDAYS = 5       # normal settlement lag, business days
AGED_WARN_DAYS = 7      # a timing difference older than this is a warning
AGED_BLOCK_DAYS = 30    # ... and older than this blocks
SEV_RANK = {BLOCK: 0, WARN: 1, INFO: 2}
CLASSES = (("disputes", r"dispute|chargeback"), ("refunds", r"refund"), ("reserve", r"reserve"), ("fees", r"\bfees?\b"),
           ("payout", r"payout|deposit|transfer|settlement"))


@dataclass
class Aje:
    aje_id: str
    code: str
    lines: list          # (account, debit, credit, memo)


def bdays(a: date, b: date) -> int:
    """Business days after a up to and including b (negative if b is before a)."""
    if b < a:
        return -bdays(b, a)
    n, d = 0, a
    while d < b:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return n


def aged_severity(age: int) -> str:
    return BLOCK if age > AGED_BLOCK_DAYS else WARN if age > AGED_WARN_DAYS else INFO


def _money(raw, fname: str, row: int, col: str) -> Decimal:
    s = (raw or "").strip()
    if not s:
        return ZERO
    try:
        return to_money(s)
    except ValueError as exc:
        raise InputError(f"{fname} row {row}: {col}: {exc}") from None


def _date(raw, fname: str, row: int, col: str) -> date:
    try:
        return parse_date((raw or "").strip())
    except ValueError as exc:
        raise InputError(f"{fname} row {row}: {col}: {exc}") from None


def classify_credit(memo: str) -> str:
    for name, rx in CLASSES:
        if re.search(rx, memo, re.I):
            return name
    return "other"


def _load(src: Path):
    f = "processor_payouts.csv"
    payouts, seen = [], set()
    for r in read_csv(src / f, required=("payout_id", "payout_date", "gross_sales", "processing_fees", "refunds", "disputes_chargebacks",
                                        "reserve_hold", "net_payout")):
        n = r["_row"]
        if not r["payout_id"]:
            raise InputError(f"{f} row {n}: payout_id is empty")
        if r["payout_id"].lower() in seen:
            raise InputError(f"{f} row {n}: payout_id {r['payout_id']} appears twice")
        seen.add(r["payout_id"].lower())
        payouts.append({"id": r["payout_id"], "date": _date(r["payout_date"], f, n, "payout_date"), "row": n,
                        **{k: _money(r[c], f, n, c) for k, c in (("gross", "gross_sales"), ("fees", "processing_fees"), ("refunds", "refunds"),
                                                                 ("disputes", "disputes_chargebacks"), ("reserve", "reserve_hold"), ("net", "net_payout"))}})
    f = "bank_deposits.csv"
    bank = [{"row": r["_row"], "date": _date(r["bank_date"], f, r["_row"], "bank_date"), "ref": r["bank_ref"], "desc": r["description"],
             "amount": _money(r["amount"], f, r["_row"], "amount"), "used": False}
            for r in read_csv(src / f, required=("bank_date", "bank_ref", "description", "amount"))]
    f = "clearing_gl.csv"
    gl = []
    for r in read_csv(src / f, required=("gl_date", "txn_id", "memo", "debit", "credit")):
        n = r["_row"]
        gl.append({"row": n, "date": _date(r["gl_date"], f, n, "gl_date"), "txn": r["txn_id"], "memo": r["memo"],
                   "net": _money(r["debit"], f, n, "debit") - _money(r["credit"], f, n, "credit")})
    return payouts, bank, gl


def audit(src: Path, processor: str, period_end: date) -> dict:
    P = {"stripe": "Stripe", "paypal": "PayPal"}[processor]
    A = {"clearing": f"{P} Clearing", "fees": "Payment Processing Fees", "refunds": "Sales Refunds and Returns",
         "disputes": "Chargeback Losses", "reserve": f"{P} Reserve Receivable", "revenue": "Sales Revenue"}
    payouts_all, bank_all, gl_all = _load(src)
    payouts = [p for p in payouts_all if p["date"] <= period_end]
    bank = [b for b in bank_all if b["date"] <= period_end]
    gl = [g for g in gl_all if g["date"] <= period_end]
    ignored = (len(payouts_all) - len(payouts)) + (len(bank_all) - len(bank)) + (len(gl_all) - len(gl))

    found: list[tuple[Finding, Decimal]] = []
    ajes: list[Aje] = []
    per_payout: dict[str, list] = {p["id"]: [] for p in payouts}      # non-info finding codes per payout, for the 3-way status

    def add(code, sev, msg, ref="", row=None, impact=ZERO, payout=None):
        found.append((Finding(code, sev, msg, ref, row), q(abs(impact))))
        if payout and sev != INFO:
            per_payout[payout].append(code)

    def new_aje(code, lines):
        lines = sorted(lines, key=lambda ln: ln[2] > 0)           # debits first
        if sum((ln[1] for ln in lines), ZERO) != sum((ln[2] for ln in lines), ZERO):
            raise ValueError("a drafted entry does not balance")
        ajes.append(Aje(f"CLR-{len(ajes) + 1:03d}", code, lines))

    # ledger lines tied to payouts
    ids = sorted((p["id"] for p in payouts_all), key=len, reverse=True)
    rx = {i: re.compile(r"(?<![A-Za-z0-9])" + re.escape(i) + r"(?![A-Za-z0-9])", re.I) for i in ids}
    led = {p["id"]: {"sales": ZERO, "fees": ZERO, "refunds": ZERO, "disputes": ZERO, "reserve": ZERO, "payout": [], "other": ZERO} for p in payouts}
    untagged = []
    nets = {p["id"]: p["net"] for p in payouts}
    for g in gl:
        pid = next((i for i in ids if rx[i].search(g["memo"])), None)
        if pid is None or pid not in led:
            untagged.append(g)
            continue
        e, amount = led[pid], abs(g["net"])
        if g["net"] > 0 and nets[pid] < 0 and classify_credit(g["memo"]) == "payout":
            e["payout"].append(g)                               # clawback: the processor debited the bank
        elif g["net"] > 0:
            if re.search(r"reserve", g["memo"], re.I):
                e["reserve"] -= amount                          # reserve released
            else:
                e["sales"] += amount
        elif g["net"] < 0:
            cls = classify_credit(g["memo"])
            if cls == "payout":
                e["payout"].append(g)
            else:
                e[cls] += amount
    for p in payouts:                                           # second pass: an untagged credit equal to the net payout
        e = led[p["id"]]
        if not e["payout"] and p["net"] != 0:
            near = [g for g in untagged if g["net"] == -p["net"] and -UNTAGGED_BEFORE_DAYS <= (g["date"] - p["date"]).days <= UNTAGGED_AFTER_DAYS]
            hit = min(near, key=lambda g: (abs((g["date"] - p["date"]).days), g["row"]), default=None)
            tied = [g for g in near if hit and abs((g["date"] - p["date"]).days) == abs((hit["date"] - p["date"]).days)]
            if len(tied) > 1:                                   # never pick between equals
                p["gl_tie"] = tied
            elif hit:
                untagged.remove(hit)
                e["payout"].append(hit)

    # bank matching
    for p in sorted(payouts, key=lambda x: (x["date"], x["id"])):
        cands = [b for b in bank if not b["used"] and b["amount"] == p["net"]
                 and (rx[p["id"]].search(b["desc"] + " " + b["ref"]) or not any(r.search(b["desc"] + " " + b["ref"]) for r in rx.values()))]
        if p["net"] == 0 or not cands:
            p["bank"] = None
            continue
        cands.sort(key=lambda b: (0 if rx[p["id"]].search(b["desc"] + " " + b["ref"]) else 1, 0 if b["date"] >= p["date"] else 1, abs((b["date"] - p["date"]).days)))
        first = cands[0]
        tied = [b for b in cands if abs((b["date"] - p["date"]).days) == abs((first["date"] - p["date"]).days)]
        if len(tied) > 1 and not any(rx[p["id"]].search(b["desc"] + " " + b["ref"]) for b in cands):
            p["bank"], p["bank_tie"] = None, tied
            for b in tied:
                b["used"] = True
            continue
        p["bank"] = first
        first["used"] = True

    rec_rows = []
    for p in payouts:
        pid, e, b = p["id"], led[p["id"]], p["bank"]
        gl_amt = sum((-g["net"] for g in e["payout"]), ZERO)
        gl_date = min((g["date"] for g in e["payout"]), default=None)
        info_flag = False
        # 1. processor math
        computed = p["gross"] - p["fees"] - p["refunds"] - p["disputes"] - p["reserve"]
        if computed != p["net"]:
            add("PAYOUT_MATH", BLOCK, f"{pid}: gross {fmt(p['gross'])} less fees, refunds, disputes and reserve is {fmt(computed)}, but the report says net {fmt(p['net'])} "
                f"(difference {fmt(p['net'] - computed)}). Get a corrected payout report; no entries are drafted from this payout until it is fixed.", pid, p["row"], p["net"] - computed, pid)
        # 3. booking failures
        basis = "gross" if e["sales"] == p["gross"] else "net_of_fees" if e["sales"] == p["gross"] - p["fees"] else "none" if e["sales"] == 0 else "unknown"
        if basis == "none":
            add("SALES_NOT_IN_GL", WARN, f"{pid}: no sales for this payout in the clearing account (processor gross {fmt(p['gross'])}). Not drafted.", pid, p["row"], p["gross"], pid)
        elif basis == "unknown":
            add("SALES_BOOKING_MISMATCH", WARN, f"{pid}: sales in the clearing account are {fmt(e['sales'])}; processor gross is {fmt(p['gross'])} "
                f"(or {fmt(p['gross'] - p['fees'])} net of fees). A person must compare them. Not drafted.", pid, p["row"], e["sales"] - p["gross"], pid)
        ok = basis in ("gross", "net_of_fees") and computed == p["net"]       # no entries from a payout row that does not add up
        for key, label, code, acct in (("fees", "processing fees", "FEE_JOURNAL_MISSING", "fees"), ("refunds", "refunds", "REFUND_NOT_BOOKED", "refunds"),
                                       ("disputes", "disputes/chargebacks", "DISPUTE_NOT_BOOKED", "disputes"), ("reserve", "reserve hold", "RESERVE_NOT_BOOKED", "reserve")):
            want, have = p[key], e[key]
            release = key == "reserve" and want < 0 and have == 0 and ok
            if want <= 0 and have == 0 and not release:
                continue
            if have != 0 and have != want:
                add(f"{key.upper()}_MISMATCH".replace("DISPUTES", "DISPUTE"), WARN, f"{pid}: {label} booked {fmt(have)} but the processor reports {fmt(want)}. Not drafted.",
                    pid, p["row"], want - have, pid)
                continue
            if have != 0 or not ok:
                continue
            if release:
                amt = abs(want)
                add("RESERVE_RELEASE_NOT_BOOKED", WARN, f"{pid}: {P} released {fmt(amt)} of reserve in this payout, but the release was never booked. "
                    "Draft AJE moves it from the reserve receivable back to clearing.", pid, p["row"], amt, pid)
                memo = f"Record reserve release for {pid}"
                new_aje("RESERVE_RELEASE_NOT_BOOKED", [(A["clearing"], amt, ZERO, memo), (A["reserve"], ZERO, amt, memo)])
            elif key == "fees" and basis == "net_of_fees":
                add("GROSS_BOOKED_NET", WARN, f"{pid}: sales were booked net of fees ({fmt(e['sales'])} instead of {fmt(p['gross'])}), so {label} of {fmt(want)} never reached "
                    "the P&L. Draft AJE grosses up revenue and expenses the fees.", pid, p["row"], want, pid)
                memo = f"Gross up {pid}: sales booked net of processing fees"
                new_aje("GROSS_BOOKED_NET", [(A["fees"], want, ZERO, memo), (A["revenue"], ZERO, want, memo)])
            else:
                add(code, WARN, f"{pid}: {P} deducted {fmt(want)} for {label}, but it was never booked. Draft AJE records it against clearing.", pid, p["row"], want, pid)
                memo = f"Record {label} for {pid}"
                new_aje(code, [(A[acct], want, ZERO, memo), (A["clearing"], ZERO, want, memo)])
        for code, tie, what in (("AMBIGUOUS_BANK_MATCH", p.get("bank_tie"), "bank deposits"), ("AMBIGUOUS_GL_MATCH", p.get("gl_tie"), "ledger credits")):
            if tie:
                refs = ", ".join(str(t.get("ref") or t.get("txn")) + f" on {t['date']}" for t in tie)
                add(code, WARN, f"{pid}: {len(tie)} {what} of {fmt(abs(p['net']))} are equally close and none names the payout ({refs}). Not matched: a person must choose.",
                    pid, tie[0]["row"], p["net"], pid)
        # 2. bank and ledger timing
        if b is not None:
            lag = bdays(p["date"], b["date"])
            if lag < 0:
                add("BANK_BEFORE_PAYOUT", WARN, f"{pid}: the bank shows {b['date']}, before the payout date {p['date']}.", pid, b["row"], p["net"], pid)
            elif lag > MAX_LAG_BDAYS:
                add("SETTLEMENT_LAG", WARN, f"{pid}: the deposit arrived {lag} business days after the payout date; normal is 0 to {MAX_LAG_BDAYS}.", pid, b["row"], p["net"], pid)
        elif p["net"] != 0 and not p.get("bank_tie"):
            age = (period_end - p["date"]).days
            sev = aged_severity(age)
            info_flag |= sev == INFO
            add("PAYOUT_NOT_DEPOSITED", sev, f"{pid}: net {fmt(p['net'])} {'clawback (net debit)' if p['net'] < 0 else 'paid out'} {age} days ago and not in the bank deposits"
                f"{' (the ledger already records it)' if e['payout'] else ''}.", pid, p["row"], p["net"], pid)
        if e["payout"]:
            if gl_amt != p["net"]:
                add("GL_PAYOUT_AMOUNT_MISMATCH", WARN, f"{pid}: the clearing account was credited {fmt(gl_amt)} for the payout; the report says {fmt(p['net'])}.", pid, e["payout"][0]["row"], p["net"] - gl_amt, pid)
            if b is not None and abs((gl_date - b["date"]).days) > AGED_WARN_DAYS:
                gap = abs((gl_date - b["date"]).days)
                add("GL_TIMING", BLOCK if gap > AGED_BLOCK_DAYS else WARN, f"{pid}: the ledger records the payout on {gl_date}, the bank on {b['date']} ({gap} days apart).",
                    pid, e["payout"][0]["row"], p["net"], pid)
        elif b is not None and not p.get("gl_tie"):
            age = (period_end - b["date"]).days
            sev = aged_severity(age)
            info_flag |= sev == INFO
            add("BANK_NOT_IN_GL", sev, f"{pid}: the bank received {fmt(b['amount'])} on {b['date']} ({age} days ago) but the clearing account was never credited. "
                "Not drafted: the bank-side entry may exist elsewhere.", pid, b["row"], b["amount"], pid)
        issues = per_payout[pid]
        status = ("EXCEPTION: " + ", ".join(dict.fromkeys(issues))) if issues else ("TIMING (unposted bank deposit)" if b is not None and not e["payout"] else "TIMING (in transit)") if info_flag else "MATCHED"
        rec_rows.append({"payout_id": pid, "payout_date": p["date"], "net_payout": p["net"], "bank_date": b["date"] if b else "", "bank_ref": b["ref"] if b else "",
                         "bank_amount": b["amount"] if b else "", "bank_lag_bdays": bdays(p["date"], b["date"]) if b else "",
                         "gl_payout_date": gl_date or "", "gl_payout_amount": gl_amt if e["payout"] else "", "gl_sales": e["sales"], "gl_fees": e["fees"],
                         "gl_refunds": e["refunds"], "gl_disputes": e["disputes"], "gl_reserve": e["reserve"], "status": status})
    for b in bank:
        if not b["used"]:
            age = (period_end - b["date"]).days
            add("UNMATCHED_BANK_DEPOSIT", BLOCK if age > AGED_BLOCK_DAYS else WARN, f"Bank deposit {fmt(b['amount'])} on {b['date']} ({b['desc'] or b['ref']}) matches no payout.",
                b["ref"], b["row"], b["amount"])
            rec_rows.append({"payout_id": "", "payout_date": "", "net_payout": "", "bank_date": b["date"], "bank_ref": b["ref"], "bank_amount": b["amount"],
                             "bank_lag_bdays": "", "gl_payout_date": "", "gl_payout_amount": "", "gl_sales": "", "gl_fees": "", "gl_refunds": "", "gl_disputes": "",
                             "gl_reserve": "", "status": "BANK DEPOSIT WITH NO PAYOUT"})
    for g in untagged:
        add("GL_UNTAGGED_ENTRY", WARN, f"Clearing entry {g['txn']} for {side(g['net'])} ({g['memo'] or 'no memo'}) names no payout, so it cannot be tied.", g["txn"], g["row"], g["net"])
        rec_rows.append({"payout_id": "", "payout_date": "", "net_payout": "", "bank_date": "", "bank_ref": "", "bank_amount": "", "bank_lag_bdays": "",
                         "gl_payout_date": g["date"], "gl_payout_amount": -g["net"], "gl_sales": "", "gl_fees": "", "gl_refunds": "", "gl_disputes": "",
                         "gl_reserve": "", "status": "LEDGER ENTRY WITH NO PAYOUT"})

    # unexplained clearing balance
    balance = sum((g["net"] for g in gl), ZERO)
    aje_effect = sum((d - c for a in ajes for acct, d, c, _ in a.lines if acct == A["clearing"]), ZERO)
    awaiting = sum((p["net"] for p in payouts if not led[p["id"]]["payout"] and p["net"] != 0), ZERO)
    unexplained = balance + aje_effect - awaiting
    if unexplained != 0:
        add("CLEARING_UNEXPLAINED", BLOCK, f"{A['clearing']} is {fmt(balance)} at period end. Drafted entries explain {fmt(-aje_effect)}, payouts not yet credited in the ledger explain "
            f"{fmt(awaiting)}; {fmt(unexplained)} is unexplained.", A["clearing"], None, unexplained)
    elif balance != 0:
        add("CLEARING_BALANCE", INFO, f"{A['clearing']} is {fmt(balance)}: fully explained by drafted entries and payouts awaiting a ledger credit.", A["clearing"])

    found.sort(key=lambda x: (SEV_RANK[x[0].severity], -x[1], x[0].code, x[0].ref))
    causes = []
    if unexplained != 0:
        for g in untagged:
            causes.append((f"Untagged ledger entry {g['txn']} on {g['date']} ({g['memo'] or 'no memo'})", g["net"]))
        for p in payouts:
            gap = p["net"] - (p["gross"] - p["fees"] - p["refunds"] - p["disputes"] - p["reserve"])
            if gap:
                causes.append((f"Payout math discrepancy on {p['id']}", gap))
        for f, impact in found:
            if f.code.endswith("_MISMATCH") or f.code in ("SALES_NOT_IN_GL", "AMBIGUOUS_GL_MATCH"):
                causes.append((f"{code_title(f.code)}: {f.ref}", impact))
    return {"found": found, "causes": causes, "ajes": ajes, "rec": rec_rows, "payouts": payouts, "led": led, "processor": P, "accounts": A, "ignored": ignored,
            "walk": {"balance": balance, "aje_effect": aje_effect, "awaiting": awaiting, "unexplained": unexplained}}


# ------------------------------------------------------------------ report
def _rec_status_cell(status: str) -> Raw:
    if status == "MATCHED":
        return Raw('<span class="ok">Matched</span>')
    if status.startswith("TIMING"):
        return Raw(f'<span class="warn-txt">{_h(status)}</span>')
    if status.startswith("EXCEPTION: "):
        codes = [c.strip() for c in status[len("EXCEPTION: "):].split(",") if c.strip()]
        titles = "; ".join(code_title(c) for c in codes)
        code_str = ", ".join(codes)
        return Raw(f'<span class="bad">{_h(titles)}</span><span class="issue-meta"><code>{_h(code_str)}</code></span>')
    if status == "BANK DEPOSIT WITH NO PAYOUT":
        return Raw('<span class="warn-txt">Bank Deposit (No Payout)</span><span class="issue-meta"><code>UNMATCHED_BANK_DEPOSIT</code></span>')
    if status == "LEDGER ENTRY WITH NO PAYOUT":
        return Raw('<span class="warn-txt">Ledger Entry (No Payout)</span><span class="issue-meta"><code>GL_UNTAGGED_ENTRY</code></span>')
    return Raw(_h(status))


def build_html(period_end: date, r: dict, counts: dict) -> str:
    P, w = r["processor"], r["walk"]
    matched = sum(x["status"] == "MATCHED" for x in r["rec"])
    brief_items = [
        (
            "3-Way Tie-Out",
            f"{matched} of {len(r['payouts'])} {P} payout(s) matched cleanly across processor report, bank deposits, and clearing GL.",
        ),
        (
            "Exceptions & AJEs",
            f"{counts['block']} blocking issue(s) and {counts['warn']} warning(s) flagged; {len(r['ajes'])} balanced draft AJE(s) prepared (net clearing effect: {fmt(w['aje_effect'])}).",
        ),
        (
            "Clearing Walk",
            f"Ending GL clearing balance is {fmt(w['balance'])}; after drafted entries ({fmt(w['aje_effect'])}) and payouts awaiting ledger credit ({fmt(-w['awaiting'])}), {fmt(w['unexplained'])} remains unexplained.",
        ),
    ]

    out = [
        f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>{P} clearing reconciliation - {period_end}</title><style>{CSS}{REC_CSS}</style></head><body><main>',
        '<header class="doc-head"><div>'
        f'<div class="eyebrow">CloseTie Workpaper &middot; {P} Clearing Tie-Out</div>'
        f"<h1>{P} Clearing Reconciliation</h1>"
        '<div class="meta-pills">'
        f'<span class="pill">Processor: <strong>{P}</strong></span>'
        f'<span class="pill">Period End: <strong>{period_end}</strong></span>'
        '<span class="pill">Scope: <strong>Payouts &harr; Bank &harr; Clearing GL</strong></span>'
        '<span class="pill">Mode: <strong>Offline &middot; Deterministic</strong></span>'
        "</div></div>"
        + status_line()
        + "</header>",
        memo_strip([
            ("Payouts", len(r["payouts"])),
            ("Fully Matched", matched),
            ("Blocking Issues", counts["block"], "kpi-block" if counts["block"] else ""),
            ("Warnings", counts["warn"], "kpi-warn" if counts["warn"] else ""),
            ("Info", counts["info"]),
            ("Clearing Balance", fmt(w["balance"])),
            ("Unexplained", fmt(w["unexplained"]), "kpi-block" if w["unexplained"] != 0 else ""),
            ("Draft AJEs", len(r["ajes"])),
        ]),
        brief_box("Reconciliation Brief", brief_items),
    ]

    out.append("<h2>1. Processor payout math</h2>")
    math_rows = []
    for p in r["payouts"]:
        comp = p["gross"] - p["fees"] - p["refunds"] - p["disputes"] - p["reserve"]
        math_rows.append([
            p["id"], p["date"], fmt(p["gross"]), fmt(p["fees"]), fmt(p["refunds"]), fmt(p["disputes"]), fmt(p["reserve"]), fmt(comp), fmt(p["net"]),
            Raw('<span class="ok">OK</span>' if comp == p["net"] else f'<span class="bad">OFF {fmt(p["net"] - comp)}</span>'),
        ])
    out.append(
        table(
            [("Payout", "i"), ("Date", "d"), ("Gross", 1), ("Fees", 1), ("Refunds", 1), ("Disputes", 1), ("Reserve", 1), ("Computed Net", 1), ("Reported Net", 1), ("Math", 0)],
            math_rows,
        )
    )

    out.append(
        "<h2>2. Three-way tie-out</h2>"
        + table(
            [("Payout", "i"), ("Net", 1), ("Bank Date", "d"), ("Bank Amount", 1), ("Lag (Bus. Days)", 1), ("Ledger Date", "d"), ("Ledger Amount", 1), ("Status & Code", 0)],
            [
                [
                    x["payout_id"],
                    fmt(x["net_payout"]) if x["net_payout"] != "" else "",
                    x["bank_date"],
                    fmt(x["bank_amount"]) if x["bank_amount"] != "" else "",
                    x["bank_lag_bdays"],
                    x["gl_payout_date"],
                    fmt(x["gl_payout_amount"]) if x["gl_payout_amount"] != "" else "",
                    _rec_status_cell(x["status"]),
                ]
                for x in r["rec"]
            ],
        )
    )

    if r["found"]:
        f_rows = [[i, sev_label(f.severity), issue_cell(f.code, f.ref), f.message, fmt(imp)] for i, (f, imp) in enumerate(r["found"], 1)]
        f_cls = [f"row-{f.severity}" for f, _ in r["found"]]
        out.append(
            "<h2>3. Findings register</h2>"
            + filterable_findings_table(
                "cr",
                [("#", "i"), ("Severity", 0), ("Issue & Reference", 0), ("What Happened & Action Required", 0), ("$ Impact", 1)],
                f_rows,
                f_cls,
                counts,
            )
        )
    else:
        out.append("<h2>3. Findings register</h2><p>No findings.</p>")
    out.append(fix_guide(f.code for f, _ in r["found"]))

    out.append("<h2>4. Proposed adjusting journal entries</h2>" + status_line())
    if r["ajes"]:
        je_cards = [
            {
                "id": a.aje_id,
                "date": period_end.isoformat(),
                "code": a.code,
                "memo": a.lines[0][3] if a.lines else "",
                "lines": [{"account": acct, "debit": d, "credit": c} for acct, d, c, _ in a.lines],
            }
            for a in r["ajes"]
        ]
        out.append(
            '<p class="note">Each block below represents one balanced adjusting journal entry (debits first, credits indented). Reviewer approval is required before posting.</p>'
            + render_journal_entries(je_cards)
        )
    else:
        out.append("<p>No entries drafted.</p>")

    out.append(
        "<h2>5. Clearing balance walk</h2>"
        + table(
            [("Step", 0), ("Amount (Dr+ / Cr-)", 1)],
            [
                [f"{r['accounts']['clearing']} per ledger at {period_end}", fmt(w["balance"])],
                ["Effect of the drafted entries", fmt(w["aje_effect"])],
                ["Less: payouts with no ledger credit yet (each listed above)", fmt(-w["awaiting"])],
            ],
            extra_footer_rows=[(["Unexplained (should be 0.00)", fmt(w["unexplained"])], "tot tot-bad" if w["unexplained"] != 0 else "tot")],
        )
    )
    if r["causes"]:
        out.append("<h3>Candidate causes of the unexplained residual</h3>"
                   + table([("Candidate cause (check each; they need not add up to the residual)", 0), ("Amount", 1)], [[t, fmt(v)] for t, v in r["causes"]]))
    out.append(
        '<p class="note">Booking model: sales debit clearing at gross; processing fees, refunds, disputes, and reserves credit clearing; bank payouts credit clearing for net cash received. Ledger lines tie to payouts via the payout ID in the memo.</p>'
        "<h2>6. Sign-off</h2>"
        + signoff_block()
        + '<p class="note">Nothing here has been posted. Draft entries require reviewer approval before posting.</p>' + footer_html(r.get("inputs", []), r.get("run_at", "")) + '</main></body></html>'
    )
    return "".join(out)


def run_clearing_rec(in_dir, out_dir, *, processor: str, period_end, inputs: list | None = None) -> dict:
    src, dst = Path(in_dir), Path(out_dir)
    if not src.is_dir():
        raise InputError(f"--in: not a folder: {src}")
    processor = (processor or "").lower()
    if processor not in ("stripe", "paypal"):
        raise InputError("--processor: use stripe or paypal")
    try:
        period_end = parse_date(period_end)
    except ValueError as exc:
        raise InputError(str(exc)) from None
    r = audit(src, processor, period_end)
    r["inputs"] = inputs or [csv_record(src / n) for n in ("processor_payouts.csv", "bank_deposits.csv", "clearing_gl.csv")]
    r["run_at"] = run_timestamp()
    counts = summarize([f for f, _ in r["found"]])
    write_csv(dst / "three_way_rec.csv", REC_FIELDS, r["rec"])
    write_csv(dst / "clearing_ajes.csv", AJE_FIELDS, ({"aje_id": a.aje_id, "date": period_end, "account": acct, "debit": d if d else "", "credit": c if c else "",
                                                      "memo": memo, "finding_code": a.code, "status": STATUS} for a in r["ajes"] for acct, d, c, memo in a.lines))
    write_csv(dst / "findings.csv", FINDING_OUT_FIELDS, ({**f.as_row(), "dollar_impact": imp} for f, imp in r["found"]))
    (dst / "clearing_rec_report.html").write_text(build_html(period_end, r, counts), encoding="utf-8")
    w = r["walk"]
    summary = {"processor": r["processor"], "period_end": period_end.isoformat(), "payouts": len(r["payouts"]),
               "matched_three_way": sum(x["status"] == "MATCHED" for x in r["rec"]), "counts": counts, "aje_count": len(r["ajes"]),
               "clearing_balance": w["balance"], "aje_effect_on_clearing": w["aje_effect"], "payouts_awaiting_ledger_credit": w["awaiting"],
               "unexplained_clearing": w["unexplained"], "total_dollar_exposure": sum((imp for f, imp in r["found"] if f.severity != INFO), ZERO),
               "rows_after_period_end_ignored": r["ignored"], "inputs": r["inputs"], "run_at_utc": r["run_at"],
               "residual_candidates": [{"cause": t, "amount": v} for t, v in r["causes"]]}
    write_json(dst / "summary.json", summary)
    summary["out"] = str(dst)
    return summary
