"""Three tiers that suggest where a bank line goes. No model and no outside service.

1. What this client's books already say for the vendor (vendor_memory).
2. Structural guards, the master merchant rules and the ISO 18245 merchant category codes (knowledge/*.csv).
3. A TF-IDF similarity score against the client's own ledger history.
A line none of them is sure about is NEEDS_HUMAN_REVIEW with up to three candidates. Nothing is guessed.
"""
from __future__ import annotations

import csv
import json
import math
import re
from collections import Counter
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from . import subset_match, uk_tax, vendor_memory
from .accounts import AP, AR, BANK, CARD, COGS, EXPENSE, INCOME, classify
from .merchants import clean_merchant

KNOWLEDGE = Path(__file__).parent / "knowledge"
MIN_CONFIDENCE = 0.85
MIN_MARGIN = 0.15
CAPEX_LIMIT = Decimal("2500")


@lru_cache(maxsize=None)
def _rows(name: str) -> tuple:
    with (KNOWLEDGE / name).open(newline="", encoding="utf-8-sig") as fh:
        return tuple(csv.DictReader(fh))


@lru_cache(maxsize=None)
def merchant_rules() -> tuple:
    return tuple((re.compile(r"(?<![A-Z0-9])(?:" + r["regex_pattern"] + ")", re.I), r) for r in _rows("04_master_merchant_and_keyword_rules.csv"))


@lru_cache(maxsize=None)
def mcc_map() -> dict:
    return {r["mcc"]: r for r in _rows("03_iso18245_mcc_accounting_map.csv")}


@lru_cache(maxsize=None)
def chart() -> tuple:
    data = json.loads((KNOWLEDGE / "06_chart_of_accounts_4erp_crosswalk.json").read_text(encoding="utf-8"))
    return tuple(data if isinstance(data, list) else max((v for v in data.values() if isinstance(v, list)), key=len))


def account_for(name: str = "", code: str = "") -> dict | None:
    """The crosswalk record for a GL code, or for an account name that matches it exactly (ignoring the bracketed part)."""
    plain = lambda s: " ".join(re.sub(r"\(.*?\)", " ", s).lower().split())
    for a in chart():
        if (code and a["code"] == code) or (name and plain(a["name"]) == plain(name)):
            return a
    return None


# ------------------------------------------------------------------ the client's ledger history
def history_rows(gl_rows: list[dict]) -> list[dict]:
    """The income and expense side of each ledger line, as vendor + account. Bank, card, A/R and A/P lines are left out."""
    out = []
    for r in gl_rows:
        account = " ".join((r.get("account") or "").split())
        family = classify(account, r.get("account_type", ""))
        if not account or family in (BANK, CARD, AR, AP):
            continue
        text = (r.get("name") or "").strip() or (r.get("memo") or "").strip()
        if not text:
            continue
        known = account_for(account)
        amount = r.get("debit") or r.get("credit") or ""
        out.append({"vendor": clean_merchant(text), "text": f"{r.get('name', '')} {r.get('memo', '')}", "account": account,
                    "account_code": known["code"] if known else "", "amount": amount, "family": family})
    return out


# words that say how money moved, not who was paid: two "CHECK 2214" lines are not alike
_NOISE = frozenset("check chk ach ppd ccd web pos debit credit purchase payment pmt transfer deposit withdrawal online card ref id "
                   "recurring auth authorized mobile checkcard".split())


def _tokens(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z]{2,}", text.lower()) if w not in _NOISE]


class Scorer:
    """Cosine similarity of TF-IDF vectors against each ledger line; an account scores its closest line."""

    def __init__(self, history: list[dict]):
        docs = [(h["account"], Counter(_tokens(h["text"]))) for h in history]
        df = Counter(t for _, d in docs for t in d)
        self.idf = {t: math.log((1 + len(docs)) / (1 + n)) + 1 for t, n in df.items()}
        self.unseen = math.log(1 + len(docs)) + 1
        self.docs = [(account, self._vector(d)) for account, d in docs if d]

    def _vector(self, counts: Counter) -> dict:
        v = {t: n * self.idf.get(t, self.unseen) for t, n in counts.items()}
        size = math.sqrt(sum(x * x for x in v.values())) or 1.0
        return {t: x / size for t, x in v.items()}

    def top(self, text: str) -> list[tuple[str, float]]:
        query = self._vector(Counter(_tokens(text)))
        best: dict[str, float] = {}
        for account, doc in self.docs:
            score = sum(x * doc.get(t, 0.0) for t, x in query.items())
            if score > best.get(account, 0.0):
                best[account] = score
        return sorted(best.items(), key=lambda kv: (-kv[1], kv[0]))[:3]


# ------------------------------------------------------------------ one bank line
def _suggest(**kw) -> dict:
    base = {"status": "SUGGESTED", "action": "CATEGORIZE", "account_code": "", "account": "", "sub_category": "", "class": "",
            "deductible_pct": "", "is_1099": False, "flags": [], "candidates": [], "why": "", "tier": ""}
    base.update(kw)
    return base


def _from_rule(rule: dict, source: str) -> dict:
    return {"account_code": rule["gl_code"], "account": rule["gl_account"], "sub_category": rule["sub_category"],
            "class": rule["default_class"], "deductible_pct": rule["irs_deductibility_pct"],
            "is_1099": rule.get("check_1099", rule.get("check_1099_eligible", "No")) == "Yes",
            "action": rule.get("action") or rule.get("bank_feed_action") or "CATEGORIZE", "tier": source}


VAT_LABEL = {"STD_20PCT": "VAT 20%", "REVERSE_CHARGE_20PCT": "VAT reverse charge", "EXEMPT": "VAT exempt",
             "ZERO_0PCT": "Zero rated", "OUTSIDE_SCOPE": "Outside the scope of VAT",
             "BLOCKED_ENTERTAINING": "VAT blocked: entertaining", "REVIEW_RECEIPT": "VAT: check the receipt"}


def _uk_rule(description: str) -> tuple[dict | None, str, list[str]]:
    rule = uk_tax.merchant_rule(description)
    if not rule:
        return None, "", []
    allowable = rule["ct_allowable_pct"]
    out = {"account_code": rule["gl_code"], "account": rule["gl_account"], "class": "", "is_1099": False, "tier": "MERCHANT_RULE",
           "sub_category": VAT_LABEL.get(rule["uk_vat_treatment"], rule["uk_vat_treatment"]), "action": rule["action"],
           "deductible_pct": allowable if allowable.isdigit() else ""}
    if rule["action"] == "REVIEW_RECEIPT":
        out["status"] = "NEEDS_HUMAN_REVIEW"
    return out, rule["merchant_name"], []


def _rule_for(description: str, mcc: str, jurisdiction: str = "US") -> tuple[dict | None, str, list[str]]:
    """(suggestion, why, flags) from the merchant rules first (they are more specific), then the category code."""
    if jurisdiction == "UK":            # the category-code map and capital limit are US rules
        return _uk_rule(description)
    for pattern, rule in merchant_rules():
        if pattern.search(description):
            out = _from_rule(rule, "MERCHANT_RULE")
            flags = ["CAPEX_CHECK"] if rule["capex_2500_check"] == "Yes" else []
            return out, rule["merchant_name"], flags
    row = mcc_map().get(mcc.strip())
    if row:
        return _from_rule(row, "MCC"), f"merchant category {mcc}: {row['mcc_description']}", []
    return None, "", []


def categorize_line(line: dict, memory: dict, scorer: Scorer | None, jurisdiction: str = "US") -> dict:
    description, amount = line["description"], Decimal(line["amount"])
    vendor = clean_merchant(description)
    rule, why, flags = _rule_for(description.upper(), str(line.get("mcc", "")), jurisdiction)
    learned = vendor_memory.category(memory, vendor)
    # structure first: a transfer, a card payment, payroll or a loan is what it is, whatever history says
    structural = rule and rule["action"] in ("TRANSFER", "SPLIT_REQUIRED", "MATCH_INVOICE_OR_BILL")
    if learned and not structural:
        out = _suggest(tier="CLIENT_HISTORY", account=learned["account"], account_code=learned.get("account_code", ""),
                       sub_category=learned.get("sub_category", ""), is_1099=learned.get("is_1099", False),
                       why=f"the {'approved entry' if learned.get('source') == 'approved' else 'ledger'} for {vendor}")
        out["class"] = learned.get("class", "")
        out["flags"] = flags
        posted = (line.get("account") or "").strip()
        known = account_for(learned["account"], learned.get("account_code", ""))
        out["deductible_pct"] = known["irs_deduct_pct"] if known else ""
        if posted and posted != learned["account"] and classify(posted, line.get("account_type", "")) in (COGS, EXPENSE, INCOME):
            out["flags"] = out["flags"] + ["VENDOR_CATEGORY_DRIFT"]
        if amount > 0 and classify(learned["account"]) != INCOME:
            out.update(status="NEEDS_HUMAN_REVIEW", action="REVIEW_RECEIPT",
                       why=f"money came in, but {vendor} is normally an expense: refund or credit?")
    elif rule:
        out = _suggest(**rule)
        out.update(why=why, flags=flags)
        if out["action"] == "CATEGORIZE" and amount > 0:
            out.update(status="NEEDS_HUMAN_REVIEW", action="REVIEW_RECEIPT", why=f"{why}, but money came in: refund or credit?")
        elif out["account_code"] == "6990":
            out["status"] = "NEEDS_HUMAN_REVIEW"
    else:
        top = scorer.top(f"{vendor} {description}") if scorer else []
        first = top[0][1] if top else 0.0
        margin = first - (top[1][1] if len(top) > 1 else 0.0)
        candidates = [{"account": a, "score": f"{s:.2f}"} for a, s in top]
        if first >= MIN_CONFIDENCE and margin >= MIN_MARGIN and amount < 0:
            known = account_for(top[0][0])
            out = _suggest(tier="SIMILARITY", account=top[0][0], account_code=known["code"] if known else "",
                           deductible_pct=known["irs_deduct_pct"] if known else "", candidates=candidates,
                           why=f"like earlier postings to this account (score {first:.2f})")
        else:
            out = _suggest(status="NEEDS_HUMAN_REVIEW", action="REVIEW_RECEIPT", tier="NONE", candidates=candidates,
                           why="no history, rule or clear match for this payee")
    if "CAPEX_CHECK" in out["flags"]:
        out["flags"].remove("CAPEX_CHECK")
        if abs(amount) >= CAPEX_LIMIT:
            out["flags"].append("CAPEX_REVIEW_2500")
            out["action"] = "REVIEW_RECEIPT"
            out["status"] = "NEEDS_HUMAN_REVIEW"
    out["vendor"] = vendor
    return out


# ------------------------------------------------------------------ lump sums
def match_open_items(amount: Decimal, items: list[dict]) -> dict | None:
    """Which open invoices (money in) or bills (money out) add up to this bank amount, to the cent."""
    want = "AR" if amount > 0 else "AP"
    pool = sorted((i for i in items if i["item_type"].strip().upper() == want), key=lambda i: (i["date"], i["doc_id"]))
    if not pool:
        return None
    found, complete = subset_match.solve([Decimal(i["amount"]) for i in pool], abs(amount))
    if not found:
        return None
    combos = [[{"doc_id": pool[k]["doc_id"], "party": pool[k]["party"], "amount": pool[k]["amount"]} for k in c] for c in found[:5]]
    unique = len(found) == 1 and complete
    status = "AMBIGUOUS_MULTI_MATCH" if not unique else "UNIQUE_MULTI_MATCH" if len(found[0]) > 1 else "UNIQUE_MATCH"
    return {"status": status, "side": want, "combinations": combos}


def categorize(bank_rows: list[dict], memory: dict, gl_rows: list[dict] = (), open_items: list[dict] = (),
               jurisdiction: str = "US") -> dict:
    """Run the whole queue. `memory` learns from the ledger first (three or more consistent postings)."""
    history = history_rows(list(gl_rows))
    conflicts = vendor_memory.learn_from_gl(memory, history)
    scorer = Scorer(history) if history else None
    out = []
    for n, line in enumerate(bank_rows):
        s = categorize_line(line, memory, scorer, jurisdiction)
        # a transfer or a split (card payment, payout, payroll, loan) is never an invoice receipt or a bill payment
        match = None if s["action"] in ("TRANSFER", "SPLIT_REQUIRED") else match_open_items(Decimal(line["amount"]), list(open_items))
        if match:
            s["match"] = match
            unique = match["status"].startswith("UNIQUE")
            docs = ", ".join(d["doc_id"] for d in match["combinations"][0])
            s.update(action="MATCH_INVOICE_OR_BILL", tier="OPEN_ITEMS", status="SUGGESTED" if unique else "NEEDS_HUMAN_REVIEW",
                     account="Accounts Receivable (A/R)" if match["side"] == "AR" else "Accounts Payable (A/P)",
                     account_code="1100" if match["side"] == "AR" else "2000", sub_category="", deductible_pct="",
                     why=f"the amount equals {docs}" if unique else "more than one set of open items adds to this amount")
        if s["vendor"] in conflicts and s["tier"] != "CLIENT_HISTORY":
            s["flags"].append("VENDOR_CATEGORY_DRIFT")
        s.update(n=n, date=line["date"], description=line["description"], amount=format(Decimal(line["amount"]), "f"))
        out.append(s)
    counts = Counter(s["status"] for s in out)
    return {"rows": out, "conflicts": conflicts, "suggested": counts["SUGGESTED"], "needs_review": counts["NEEDS_HUMAN_REVIEW"]}
