"""Bank feed and AI-blunder audit (offline).

`closetie bank-audit --in DIR --company NAME --out DIR [--owner NAME] [--mixed-threshold 250]`

Reads bank_feed.csv and posted_gl.csv (plus open_ar_ap.csv and vendor_rules.csv when present). It cleans merchant names,
suggests an account for each bank line from explicit rules or consistent history, runs ten misclassification checks on what
was posted, and finds which open invoices or bills add up to each unposted lump sum. Nothing is posted.

Bank amounts are signed: money out is negative, on bank and credit card accounts alike.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

from .accounts import ASSET, BANK, CARD, CASH, COGS, EXPENSE, INCOME, PROFIT_AND_LOSS, UNKNOWN, classify
from .cleanup_audit import Raw, _h, brief_box, fmt, memo_strip, table
from .findings import BLOCK, INFO, WARN, summarize, write_json
from .merchants import ISSUERS, MIXED_MERCHANTS, PAYROLL_PROCESSORS, clean_merchant
from .money import q, to_money
from .provenance import csv_record, run_timestamp
from .subset_match import MAX_ITEMS, solve
from .tabular import InputError, parse_date, read_csv, write_csv
from .workpaper import FINDING_OUT_FIELDS, finding, finding_rows, head, register, sort_found, tail

ZERO = Decimal("0.00")
REPORT = "bank_audit_report.html"
EXACT_RULE, CONSENSUS, REVIEW = "EXACT_RULE", "HISTORICAL_CONSENSUS", "NEEDS_HUMAN_REVIEW"
CONSENSUS_MIN = 3
LINK_DAYS = 3
NSF_DAYS = 10
NSF_FEE = (Decimal("15.00"), Decimal("50.00"))

SUGGESTION_FIELDS = ("row", "date", "bank_account", "raw_description", "cleaned_payee", "amount", "classification",
                     "suggested_account", "basis", "posted_txn_id", "posted_account")
MATCH_FIELDS = ("bank_row", "bank_date", "bank_amount", "raw_description", "side", "result", "candidate", "item_count",
                "item_ids", "item_amounts", "parties")

RE_UNCATEGORIZED = re.compile(r"uncategori[sz]ed|ask my accountant", re.I)
RE_WAGES = re.compile(r"wages|salar|payroll", re.I)
RE_NOT_WAGES = re.compile(r"fee|processing|service|tax|software", re.I)
RE_BANK_COST = re.compile(r"bank (service )?(charge|fee)|interest", re.I)
RE_CONTRACTOR = re.compile(r"contractor|subcontract|1099", re.I)
RE_REFUND = re.compile(r"\b(REFUND|RETURN(ED)?|REVERSAL|REBATE|CREDIT MEMO)\b", re.I)
RE_TRANSFER = re.compile(r"\b(ZELLE|VENMO|TRANSFER|XFER|WIRE)\b", re.I)
RE_BOUNCE = re.compile(r"\b(NSF|RETURN(ED)?|BOUNCED?|REJECTED|UNPAID|DISHONOU?RED|INSUFFICIENT)\b", re.I)
RE_CARD_PAYMENT = re.compile(r"PAYMENT.*THANK|THANK YOU.*PAYMENT|AUTO ?PAY|ONLINE PAYMENT|PAYMENT RECEIVED", re.I)


@dataclass
class BankLine:
    row: int
    when: date
    raw: str
    amount: Decimal
    account: str
    family: str                 # bank or card
    merchant: str
    linked: str = ""            # txn_id of the posting this line is


@dataclass
class Posting:
    """One ledger transaction, seen from the point of view of the money that moved."""
    txn_id: str
    when: date
    row: int
    lines: list = field(default_factory=list)       # ledger rows
    bank: BankLine | None = None

    @property
    def others(self) -> list:
        return [g for g in self.lines if g["family"] not in CASH]

    @property
    def name(self) -> str:
        return next((g["name"] for g in self.lines if g["name"].strip()), "")

    @property
    def text(self) -> str:
        parts = [self.bank.raw if self.bank else ""] + [f"{g['name']} {g['memo']}" for g in self.lines]
        return " ".join(parts).upper()

    @property
    def merchant(self) -> str:
        if self.bank:
            return self.bank.merchant
        return clean_merchant(self.name or next((g["memo"] for g in self.lines if g["memo"].strip()), ""))

    @property
    def cash(self) -> Decimal:
        """Money in (+) or out (-) of the bank; of a card when no bank account is involved."""
        if self.bank:
            return self.bank.amount
        for family in CASH:
            mine = [g["net"] for g in self.lines if g["family"] == family]
            if mine:
                return sum(mine, ZERO)
        return ZERO

    @property
    def from_bank(self) -> bool:
        if self.bank:
            return self.bank.family == BANK
        return any(g["family"] == BANK for g in self.lines)

    @property
    def amount(self) -> Decimal:
        return abs(self.cash) or sum((g["debit"] for g in self.lines), ZERO)


# ------------------------------------------------------------------ reading
def _money(raw, fname: str, row: int, col: str, blank_ok: bool = True) -> Decimal:
    s = (raw or "").strip()
    if not s:
        if blank_ok:
            return ZERO
        raise InputError(f"{fname} row {row}: {col} is empty")
    try:
        return to_money(s)
    except ValueError as exc:
        raise InputError(f"{fname} row {row}: {col}: {exc}") from None


def _day(raw, fname: str, row: int, col: str) -> date:
    try:
        return parse_date((raw or "").strip())
    except ValueError as exc:
        raise InputError(f"{fname} row {row}: {col}: {exc}") from None


def load_bank_feed(path: Path) -> list[BankLine]:
    rows = read_csv(path, required=("date", "description", "amount"), optional=("account", "account_type"))
    out = []
    for r in rows:
        n = r["_row"]
        if not r["description"]:
            raise InputError(f"{path.name} row {n}: description is empty")
        family = classify(r["account"], r["account_type"]) if (r["account"] or r["account_type"]) else BANK
        if family not in CASH:
            if r["account_type"]:
                raise InputError(f"{path.name} row {n}: account_type {r['account_type']!r} is not a bank or credit card")
            family = BANK
        out.append(BankLine(n, _day(r["date"], path.name, n, "date"), r["description"],
                            _money(r["amount"], path.name, n, "amount", blank_ok=False), r["account"], family,
                            clean_merchant(r["description"])))
    return out


def load_ledger(path: Path, feed_accounts: dict[str, str]) -> list[dict]:
    rows = read_csv(path, required=("date", "txn_id", "account", "debit", "credit"), optional=("name", "memo", "account_type"))
    out = []
    for r in rows:
        n = r["_row"]
        if not r["txn_id"] or not r["account"]:
            raise InputError(f"{path.name} row {n}: txn_id and account are required")
        debit, credit = _money(r["debit"], path.name, n, "debit"), _money(r["credit"], path.name, n, "credit")
        family = classify(r["account"], r["account_type"])
        if not r["account_type"]:
            family = feed_accounts.get(r["account"], family)
        out.append({"row": n, "date": _day(r["date"], path.name, n, "date"), "txn_id": r["txn_id"], "account": r["account"],
                    "name": r["name"], "memo": r["memo"], "family": family, "debit": debit, "credit": credit, "net": debit - credit})
    return out


def load_open_items(path: Path) -> list[dict]:
    rows = read_csv(path, required=("item_type", "doc_id", "party", "date", "amount"))
    out, seen = [], set()
    for r in rows:
        n = r["_row"]
        side = r["item_type"].strip().upper()
        side = {"AR": "AR", "INVOICE": "AR", "AP": "AP", "BILL": "AP"}.get(side)
        if side is None:
            raise InputError(f"{path.name} row {n}: item_type must be AR (invoice) or AP (bill)")
        if (side, r["doc_id"]) in seen or not r["doc_id"]:
            raise InputError(f"{path.name} row {n}: doc_id is empty or listed twice")
        seen.add((side, r["doc_id"]))
        out.append({"row": n, "side": side, "id": r["doc_id"], "party": r["party"], "date": _day(r["date"], path.name, n, "date"),
                    "amount": _money(r["amount"], path.name, n, "amount", blank_ok=False)})
    return sorted(out, key=lambda x: (x["date"], x["id"]))


def load_rules(path: Path) -> list[dict]:
    rows = read_csv(path, required=("pattern", "account"), optional=("payee", "direction"))
    out = []
    for r in rows:
        n = r["_row"]
        direction = r["direction"].strip().lower() or "any"
        if direction not in ("in", "out", "any"):
            raise InputError(f"{path.name} row {n}: direction must be in, out or blank")
        if not r["pattern"].strip() or not r["account"]:
            raise InputError(f"{path.name} row {n}: pattern and account are required")
        pattern = re.escape(" ".join(r["pattern"].upper().split()))
        out.append({"row": n, "regex": re.compile(rf"(?<![A-Z0-9]){pattern}(?![A-Z0-9])"), "pattern": r["pattern"],
                    "account": r["account"], "payee": r["payee"], "direction": direction})
    return out


# ------------------------------------------------------------------ linking the feed to the ledger
def _words(text: str) -> set[str]:
    return set(re.findall(r"[A-Z]{3,}", text.upper()))


def link(feed: list[BankLine], postings: dict[str, Posting]) -> None:
    """Attach each bank line to the one posting with the same amount within a few days. A tie is left unlinked."""
    cash_lines = defaultdict(lambda: ZERO)
    for p in postings.values():
        for g in p.lines:
            if g["family"] in CASH:
                cash_lines[(p.txn_id, g["account"])] += g["net"]
    by_amount = defaultdict(list)
    for (txn, account), net in cash_lines.items():
        by_amount[net].append((txn, account))
    used: set[tuple] = set()
    for b in sorted(feed, key=lambda x: (x.when, x.row)):
        options = []
        for txn, account in by_amount.get(b.amount, []):
            p = postings[txn]
            gap = abs((p.when - b.when).days)
            if (txn, account) in used or gap > LINK_DAYS or (b.account and account != b.account):
                continue
            shared = len(_words(b.raw + " " + b.merchant) & _words(p.text))
            options.append(((gap, -shared), txn, account))
        if not options:
            continue
        best = min(o[0] for o in options)
        top = sorted(o for o in options if o[0] == best)
        coding = {tuple(sorted(g["account"] for g in postings[o[1]].others)) for o in top}
        if len(top) > 1 and len(coding) > 1:
            continue
        _, txn, account = top[0]
        used.add((txn, account))
        b.linked = txn
        if postings[txn].bank is None or b.family == BANK:
            postings[txn].bank = b


# ------------------------------------------------------------------ the checks
def inverted_cards(feed: list[BankLine]) -> dict[str, list[BankLine]]:
    """Card accounts whose payments are negative and whose charges are mostly positive: the signs are the wrong way round."""
    cards = defaultdict(list)
    for b in feed:
        if b.family == CARD:
            cards[b.account].append(b)
    out = {}
    for account, lines in cards.items():
        payments = [b for b in lines if RE_CARD_PAYMENT.search(b.raw)]
        charges = [b for b in lines if not RE_CARD_PAYMENT.search(b.raw)]
        if payments and all(b.amount < 0 for b in payments) and charges and 2 * sum(b.amount > 0 for b in charges) > len(charges):
            out[account] = lines
    return out


def bounced_deposits(feed: list[BankLine]) -> list[tuple[BankLine, BankLine, BankLine | None]]:
    """(deposit, withdrawal, fee): the same amount back out within 10 days, marked as returned, from the same party, or with a bounce fee."""
    used: set[int] = set()
    chains = []
    ordered = sorted(feed, key=lambda b: (b.when, b.row))
    for deposit in ordered:
        if deposit.amount <= 0 or deposit.family != BANK:
            continue
        for back in ordered:
            if (back.row in used or back.account != deposit.account or back.amount != -deposit.amount
                    or not 1 <= (back.when - deposit.when).days <= NSF_DAYS):
                continue
            fee = next((f for f in ordered if f.row not in used and f.account == back.account and NSF_FEE[0] <= -f.amount <= NSF_FEE[1]
                        and 0 <= (f.when - back.when).days <= 3 and RE_BOUNCE.search(f.raw)), None)
            same_party = bool((_words(deposit.merchant) & _words(back.merchant)) - {"TRANSFER", "THE", "INC", "LLC"})
            if not (RE_BOUNCE.search(back.raw) or same_party or fee):
                continue
            used.update({back.row} | ({fee.row} if fee else set()))
            chains.append((deposit, back, fee))
            break
    return chains


def check_postings(postings: list[Posting], owners: list[str], threshold: Decimal) -> list:
    found = []
    owner_patterns = [(o, re.compile(rf"(?<![A-Z]){re.escape(' '.join(o.upper().split()))}(?![A-Z])")) for o in owners if o.strip()]
    drift: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))

    for p in postings:
        others, cash, merchant, amount = p.others, p.cash, p.merchant, p.amount
        pl = [g for g in others if g["family"] in PROFIT_AND_LOSS]
        spend = [g for g in others if g["family"] in (EXPENSE, COGS)]
        label = f"{p.txn_id} on {p.when}"

        if merchant in ISSUERS and p.from_bank and cash < 0 and spend:
            found.append(finding("CC_PAYMENT_EXPENSED", BLOCK, f"{label}: payment of {fmt(-cash)} to {merchant} is booked to "
                f"{spend[0]['account']}. Paying a card moves money to the card liability account; booked as expense, the charges are counted twice.",
                p.txn_id, spend[0]["row"], amount))
        if (merchant in PAYROLL_PROCESSORS and p.from_bank and cash < 0 and len(others) == 1 and others[0]["family"] == EXPENSE
                and RE_WAGES.search(others[0]["account"]) and not RE_NOT_WAGES.search(others[0]["account"])):
            found.append(finding("PAYROLL_NET_NOT_SPLIT", BLOCK, f"{label}: {fmt(-cash)} to {merchant} is one line to {others[0]['account']}. "
                "A payroll withdrawal is net pay plus taxes and deductions; split it from the payroll register so wages are gross and liabilities are recorded.",
                p.txn_id, others[0]["row"], amount))
        for g in others:
            if RE_UNCATEGORIZED.search(g["account"]):
                size = abs(g["net"])
                found.append(finding("UNCATEGORIZED_DUMP", BLOCK if size >= threshold else WARN,
                    f"{label}: {fmt(size)} ({merchant}) is parked in {g['account']}. Give it a real account before close.", p.txn_id, g["row"], size))
        blank = [g for g in others if not g["name"].strip() and not RE_BANK_COST.search(g["account"])
                 and not RE_UNCATEGORIZED.search(g["account"])
                 and (g["family"] in (EXPENSE, COGS) or RE_CONTRACTOR.search(g["account"]))]
        if blank and not p.name:
            found.append(finding("BLANK_PAYEE_POSTING", WARN, f"{label}: {fmt(abs(blank[0]['net']))} to {blank[0]['account']} has no vendor name, "
                "so it is missing from 1099 totals and the vendor history.", p.txn_id, blank[0]["row"], abs(blank[0]["net"])))
        if not RE_REFUND.search(p.text):
            if cash > 0:
                wrong = [g for g in spend if g["net"] < 0]
                if wrong:
                    found.append(finding("DIRECTION_MISMATCH", BLOCK, f"{label}: money came in ({fmt(cash)}, {merchant}) but is coded to the expense "
                        f"account {wrong[0]['account']}. Confirm whether this is income, a refund or a transfer.", p.txn_id, wrong[0]["row"], amount))
            elif cash < 0:
                wrong = [g for g in others if g["family"] == INCOME and g["net"] > 0]
                if wrong:
                    found.append(finding("DIRECTION_MISMATCH", BLOCK, f"{label}: money went out ({fmt(-cash)}, {merchant}) but is coded to the revenue "
                        f"account {wrong[0]['account']}. Confirm whether this is an expense, a customer refund or a transfer.", p.txn_id, wrong[0]["row"], amount))
        if pl:
            owner = next((o for o, pattern in owner_patterns if pattern.search(p.text)), "")
            round_transfer = bool(RE_TRANSFER.search(p.text)) and amount >= 100 and amount % 100 == 0
            if owner or round_transfer:
                why = f"names the owner {owner}" if owner else "looks like a round-dollar transfer"
                found.append(finding("OWNER_EQUITY_LEAK", WARN, f"{label}: {fmt(amount)} {why} but hits {pl[0]['account']}. Owner money belongs in "
                    "equity (contributions or distributions), not revenue or expense.", p.txn_id, pl[0]["row"], amount))
        single = [g for g in others if g["family"] in (EXPENSE, COGS, ASSET)]
        # payroll processors and card issuers legitimately post to several accounts (wages and fees, interest and payoff)
        if len(single) == 1 and p.name and merchant not in ISSUERS + PAYROLL_PROCESSORS and not RE_UNCATEGORIZED.search(single[0]["account"]):
            drift[merchant][single[0]["account"]].append(p)

    for merchant, accounts in sorted(drift.items()):
        if len(accounts) > 1:
            items = [p for rows in accounts.values() for p in rows]
            where = "; ".join(f"{account} ({', '.join(p.txn_id for p in rows)})" for account, rows in sorted(accounts.items()))
            usual = max(sorted(accounts), key=lambda a: len(accounts[a]))
            odd = sum((p.amount for a, rows in accounts.items() if a != usual for p in rows), ZERO)
            found.append(finding("VENDOR_CATEGORY_DRIFT", WARN, f"{merchant} is booked to {len(accounts)} different accounts: {where}. "
                "Pick one account unless the purchases really differ.", merchant, min(p.row for p in items), odd))
    return found


def _mixed(merchant: str, amount: Decimal, threshold: Decimal) -> bool:
    return merchant in MIXED_MERCHANTS and -amount > threshold


# ------------------------------------------------------------------ suggestions
def suggest(feed: list[BankLine], postings: dict[str, Posting], rules: list[dict], threshold: Decimal, held: dict[int, str]) -> list[dict]:
    history: dict[tuple, list[Posting]] = defaultdict(list)
    for p in postings.values():
        if p.others and p.cash:
            history[(p.merchant, p.cash > 0)].append(p)
    out = []
    for b in feed:
        posted = postings.get(b.linked)
        row = {"row": b.row, "date": b.when, "bank_account": b.account, "raw_description": b.raw, "cleaned_payee": b.merchant,
               "amount": b.amount, "classification": REVIEW, "suggested_account": "", "basis": "", "posted_txn_id": b.linked,
               "posted_account": "; ".join(dict.fromkeys(g["account"] for g in posted.others)) if posted else ""}
        haystacks = (b.raw.upper(), b.merchant.upper())
        hits = [r for r in rules if r["direction"] in ("any", "in" if b.amount > 0 else "out") and any(r["regex"].search(h) for h in haystacks)]
        if b.row in held:
            row["basis"] = held[b.row]
        elif _mixed(b.merchant, b.amount, threshold):
            row["basis"] = f"mixed-goods merchant above {fmt(threshold)}: check the receipt"
        elif hits and len({r["account"] for r in hits}) > 1:
            row["basis"] = "rules disagree: rows " + ", ".join(str(r["row"]) for r in hits)
        elif hits:
            row.update(classification=EXACT_RULE, suggested_account=hits[0]["account"], basis=f"rule row {hits[0]['row']}: {hits[0]['pattern']}")
            if hits[0]["payee"]:
                row["cleaned_payee"] = hits[0]["payee"]
        else:
            prior = [p for p in history.get((b.merchant, b.amount > 0), []) if p.when < b.when and p.txn_id != b.linked]
            accounts = {tuple(sorted({g["account"] for g in p.others})) for p in prior}
            if len(prior) >= CONSENSUS_MIN and len(accounts) == 1 and len(next(iter(accounts))) == 1 and not RE_UNCATEGORIZED.search(next(iter(accounts))[0]):
                row.update(classification=CONSENSUS, suggested_account=next(iter(accounts))[0], basis=f"{len(prior)} of {len(prior)} earlier postings")
            elif len(accounts) > 1:
                row["basis"] = "earlier postings use different accounts"
            else:
                row["basis"] = f"no rule, and fewer than {CONSENSUS_MIN} consistent earlier postings"
        out.append(row)
    return out


# ------------------------------------------------------------------ lump-sum matching
def match_lump_sums(feed: list[BankLine], postings: dict[str, Posting], items: list[dict], skip: set[int]) -> tuple[list, list]:
    """(findings, multi_matches rows) for bank lines not yet posted to a real account."""
    results = []
    for b in feed:
        posted = postings.get(b.linked)
        done = posted is not None and not all(RE_UNCATEGORIZED.search(g["account"]) for g in posted.others or [{"account": ""}])
        if done or b.row in skip or b.family != BANK or b.amount == 0 or b.merchant in ISSUERS + PAYROLL_PROCESSORS:
            continue
        side = "AR" if b.amount > 0 else "AP"
        pool = [i for i in items if i["side"] == side and i["date"] <= b.when]
        combos, complete = solve([i["amount"] for i in pool], abs(b.amount))
        if combos or not complete:
            results.append((b, side, [[pool[k] for k in combo] for combo in combos], complete))

    claims = defaultdict(set)
    for b, side, combos, complete in results:
        if len(combos) == 1 and complete:
            for item in combos[0]:
                claims[(side, item["id"])].add(b.row)

    found, rows = [], []
    for b, side, combos, complete in results:
        noun = "invoices" if side == "AR" else "bills"
        kind = "deposit" if side == "AR" else "payment"
        listed = " | ".join("[" + " + ".join(f"{i['id']} {fmt(i['amount'])}" for i in combo) + "]" for combo in combos)
        shared = len(combos) == 1 and any(len(claims[(side, i["id"])]) > 1 for i in combos[0])
        head_text = f"Bank row {b.row} on {b.when}: {kind} of {fmt(abs(b.amount))} ({b.raw})"
        if not complete:
            result = "SEARCH_INCOMPLETE"
            found.append(finding("MATCH_SEARCH_INCOMPLETE", WARN, f"{head_text} has too many possible combinations of open {noun} to list them all "
                f"({len(combos)} found so far). Match it from the remittance advice.", f"BANK-{b.row}", b.row, abs(b.amount)))
        elif len(combos) > 1 or shared:
            result = "AMBIGUOUS_MULTI_MATCH"
            why = "the same " + noun + " also fit another bank line" if shared and len(combos) == 1 else f"{len(combos)} different combinations fit"
            found.append(finding("AMBIGUOUS_MULTI_MATCH", WARN, f"{head_text}: {why}: {listed}. Check the deposit slip or remittance; "
                "none has been chosen.", f"BANK-{b.row}", b.row, abs(b.amount)))
        elif len(combos[0]) > 1:
            result = "UNIQUE_MULTI_MATCH"
            found.append(finding("UNIQUE_MULTI_MATCH", INFO, f"{head_text} equals exactly one combination of open {noun}: {listed}.",
                f"BANK-{b.row}", b.row, abs(b.amount)))
        else:
            result = "SINGLE_MATCH"
        for number, combo in enumerate(combos, 1):
            rows.append({"bank_row": b.row, "bank_date": b.when, "bank_amount": b.amount, "raw_description": b.raw, "side": side,
                         "result": result, "candidate": number, "item_count": len(combo), "item_ids": " + ".join(i["id"] for i in combo),
                         "item_amounts": " + ".join(format(i["amount"], "f") for i in combo),
                         "parties": "; ".join(dict.fromkeys(i["party"] for i in combo))})
    return found, rows


# ------------------------------------------------------------------ the audit
def audit(src: Path, owners: list[str], threshold: Decimal) -> dict:
    feed = load_bank_feed(src / "bank_feed.csv")
    feed_accounts = {b.account: b.family for b in feed if b.account}
    ledger = load_ledger(src / "posted_gl.csv", feed_accounts)
    items = load_open_items(src / "open_ar_ap.csv") if (src / "open_ar_ap.csv").is_file() else []
    rules = load_rules(src / "vendor_rules.csv") if (src / "vendor_rules.csv").is_file() else []

    postings: dict[str, Posting] = {}
    for g in ledger:
        p = postings.setdefault(g["txn_id"], Posting(g["txn_id"], g["date"], g["row"]))
        p.lines.append(g)

    inverted = inverted_cards(feed)
    held: dict[int, str] = {}
    found = []
    for account, lines in sorted(inverted.items()):
        for b in lines:
            held[b.row] = "card feed signs are inverted: fix the file first"
        found.append(finding("CARD_SIGN_INVERSION", BLOCK, f"{account or 'The card feed'}: payments are negative and charges are positive, the reverse of "
            f"the bank convention ({len(lines)} line(s) starting at row {min(b.row for b in lines)}). Re-export or flip the sign before importing.",
            account or "card feed", min(b.row for b in lines), sum((abs(b.amount) for b in lines), ZERO)))
    link([b for b in feed if b.row not in held], postings)

    for deposit, back, fee in bounced_deposits(feed):
        for b in (deposit, back, fee):
            if b:
                held.setdefault(b.row, "part of a bounced deposit: reopen the invoice before coding")
        charge = f", with a {fmt(-fee.amount)} bank fee (row {fee.row})" if fee else ""
        found.append(finding("NSF_BOUNCED_CHECK_CHAIN", BLOCK, f"Deposit of {fmt(deposit.amount)} on {deposit.when} (row {deposit.row}: {deposit.raw}) "
            f"went back out on {back.when} (row {back.row}: {back.raw}){charge}. Reopen the customer's invoice and record the fee.",
            f"BANK-{deposit.row}", deposit.row, deposit.amount))

    found += check_postings(list(postings.values()), owners, threshold)

    for b in feed:
        if b.row not in held and _mixed(b.merchant, b.amount, threshold):
            found.append(finding("MIXED_MERCHANT_REVIEW", WARN, f"Bank row {b.row} on {b.when}: {fmt(-b.amount)} at {b.merchant} ({b.raw}). Get the receipt "
                "and separate office supplies, fixed assets and personal purchases.", b.linked or f"BANK-{b.row}", b.row, -b.amount))

    unknown = sorted({g["account"] for g in ledger if g["family"] == UNKNOWN and not RE_UNCATEGORIZED.search(g["account"])})
    if unknown:
        found.append(finding("ACCOUNT_TYPE_UNKNOWN", INFO, f"No account family could be read for: {', '.join(unknown)}. Add an account_type column "
            "to posted_gl so the expense and revenue checks cover them.", "posted_gl", None, ZERO))

    nsf_rows = {row for row, why in held.items()}
    match_found, matches = match_lump_sums(feed, postings, items, nsf_rows)
    found += match_found
    found = sort_found([(f, q(impact)) for f, impact in found])
    return {"feed": feed, "found": found, "matches": matches, "suggestions": suggest(feed, postings, rules, threshold, held),
            "postings": len(postings), "open_items": len(items), "rules": len(rules), "counts": summarize([f for f, _ in found])}


# ------------------------------------------------------------------ report
def build_html(company: str, threshold: Decimal, r: dict) -> str:
    c = r["counts"]
    by_class = {k: sum(s["classification"] == k for s in r["suggestions"]) for k in (EXACT_RULE, CONSENSUS, REVIEW)}
    ambiguous = len({m["bank_row"] for m in r["matches"] if m["result"] == "AMBIGUOUS_MULTI_MATCH"})
    unique = len({m["bank_row"] for m in r["matches"] if m["result"] == "UNIQUE_MULTI_MATCH"})
    out = [
        head("Bank Feed & AI-Blunder Audit", "CloseTie Workpaper · Bank Feed Review",
             [("Client", company), ("Bank lines", len(r["feed"])), ("Posted transactions", r["postings"])]),
        "<h2>1. Executive scorecard</h2>",
        memo_strip([("Blocking Issues", c["block"], "kpi-block" if c["block"] else ""), ("Warnings", c["warn"], "kpi-warn" if c["warn"] else ""),
                    ("Matched by Rule", by_class[EXACT_RULE]), ("From History", by_class[CONSENSUS]), ("Needs Review", by_class[REVIEW])]),
        brief_box("Review Brief", [
            ("Posted books", f"{c['block']} blocking and {c['warn']} warning item(s) across {r['postings']} posted transaction(s) and {len(r['feed'])} bank line(s)."),
            ("Lump sums", f"{unique} bank line(s) match exactly one combination of open items; {ambiguous} fit more than one and are left for a person."),
            ("Suggestions", "An account is suggested only from an explicit rule or from at least three consistent earlier postings."),
        ]),
        register("ba", 2, r["found"], c),
    ]
    out.append("<h2>3. Lump-sum match candidates</h2>")
    if r["matches"]:
        labels = {"UNIQUE_MULTI_MATCH": ("ok", "Unique"), "SINGLE_MATCH": ("ok", "Single item"),
                  "AMBIGUOUS_MULTI_MATCH": ("warn-txt", "Ambiguous"), "SEARCH_INCOMPLETE": ("bad", "Incomplete")}
        out.append(f'<p class="note">Every combination of up to {MAX_ITEMS} open items that adds up to the bank amount to the cent.</p>' + table(
            [("Bank Row", "i"), ("Date", "d"), ("Amount", 1), ("Result", 0), ("Option", "i"), ("Items", 0), ("Item Amounts", 0), ("Parties", 0)],
            [[m["bank_row"], m["bank_date"], fmt(m["bank_amount"]), Raw(f'<span class="{labels[m["result"]][0]}">{labels[m["result"]][1]}</span>'),
              m["candidate"], m["item_ids"], m["item_amounts"], m["parties"]] for m in r["matches"]]))
    else:
        out.append("<p>No unposted lump sum matches an open item.</p>")
    tags = {EXACT_RULE: ("ok", "Rule"), CONSENSUS: ("ok", "History"), REVIEW: ("warn-txt", "Review")}
    out.append("<h2>4. Categorization suggestions</h2>"
               f'<p class="note">The raw bank string is kept beside the cleaned payee. Mixed-goods purchases above {_h(fmt(threshold))} always go to review.</p>'
               + table([("Date", "d"), ("Raw Bank String", 0), ("Payee", 0), ("Amount", 1), ("Source", 0), ("Suggested Account", 0), ("Basis", 0)],
                       [[s["date"], s["raw_description"], s["cleaned_payee"], fmt(s["amount"]),
                         Raw(f'<span class="{tags[s["classification"]][0]}">{tags[s["classification"]][1]}</span>'),
                         s["suggested_account"], s["basis"]] for s in r["suggestions"]]))
    out.append(tail(5, r["inputs"], r["run_at"]))
    return "".join(out)


# ------------------------------------------------------------------ entry point
INPUT_FILES = ("bank_feed.csv", "posted_gl.csv", "open_ar_ap.csv", "vendor_rules.csv")


def run_bank_audit(in_dir, out_dir, *, company: str, owners: list[str] | None = None, mixed_threshold="250",
                   inputs: list | None = None) -> dict:
    src, dst = Path(in_dir), Path(out_dir)
    if not src.is_dir():
        raise InputError(f"--in: not a folder: {src}")
    if not company.strip():
        raise InputError("--company: give the company name")
    try:
        threshold = to_money(str(mixed_threshold))
    except ValueError as exc:
        raise InputError(f"mixed-merchant threshold: {exc}") from None
    if threshold < 0:
        raise InputError("mixed-merchant threshold: must not be negative")
    r = audit(src, [o.strip() for o in owners or [] if o.strip()], threshold)
    r["inputs"] = inputs or [csv_record(src / n) for n in INPUT_FILES if (src / n).is_file()]
    r["run_at"] = run_timestamp()

    write_csv(dst / "findings.csv", FINDING_OUT_FIELDS, finding_rows(r["found"]))
    write_csv(dst / "categorization_suggestions.csv", SUGGESTION_FIELDS, r["suggestions"])
    write_csv(dst / "multi_matches.csv", MATCH_FIELDS, r["matches"])
    (dst / REPORT).write_text(build_html(company, threshold, r), encoding="utf-8")
    summary = {
        "company": company, "counts": r["counts"], "bank_lines": len(r["feed"]), "posted_transactions": r["postings"],
        "open_items": r["open_items"], "rules": r["rules"], "mixed_threshold": threshold,
        "classification": {k: sum(s["classification"] == k for s in r["suggestions"]) for k in (EXACT_RULE, CONSENSUS, REVIEW)},
        "multi_match": {k: len({m["bank_row"] for m in r["matches"] if m["result"] == k})
                        for k in ("UNIQUE_MULTI_MATCH", "AMBIGUOUS_MULTI_MATCH", "SINGLE_MATCH", "SEARCH_INCOMPLETE")},
        "total_dollar_exposure": sum((impact for f, impact in r["found"] if f.severity != INFO), ZERO),
        "inputs": r["inputs"], "run_at_utc": r["run_at"],
    }
    write_json(dst / "summary.json", summary)
    summary["out"] = str(dst)
    return summary
