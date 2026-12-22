"""Which family an account belongs to: from its account type, or from well-known words in its name.

An account that cannot be placed is "unknown". Callers report unknown accounts; they never guess a family for them.
"""
from __future__ import annotations

import re

BANK, CARD, AR, ASSET, AP, LIABILITY, EQUITY, INCOME, COGS, EXPENSE, UNKNOWN = (
    "bank", "card", "ar", "asset", "ap", "liability", "equity", "income", "cogs", "expense", "unknown")
ASSETS = (BANK, AR, ASSET)
LIABILITIES = (CARD, AP, LIABILITY)
CASH = (BANK, CARD)
PROFIT_AND_LOSS = (INCOME, COGS, EXPENSE)

_TYPES = {
    "bank": BANK, "cash": BANK, "cash and cash equivalents": BANK,
    "credit card": CARD,
    "accounts receivable": AR, "ar": AR,
    "asset": ASSET, "current asset": ASSET, "other current asset": ASSET, "fixed asset": ASSET, "other asset": ASSET,
    "non current asset": ASSET, "inventory": ASSET, "prepayment": ASSET,
    "accounts payable": AP, "ap": AP,
    "liability": LIABILITY, "current liability": LIABILITY, "other current liability": LIABILITY, "long term liability": LIABILITY,
    "non current liability": LIABILITY,
    "equity": EQUITY,
    "income": INCOME, "other income": INCOME, "revenue": INCOME, "sales": INCOME,
    "cost of goods sold": COGS, "cogs": COGS, "direct costs": COGS,
    "expense": EXPENSE, "expenses": EXPENSE, "other expense": EXPENSE, "overhead": EXPENSE, "depreciation": EXPENSE,
}

# first match wins, so the order matters: "Payroll Liabilities" is a liability, "Equipment Rental" is an expense
_NAMES = (
    (CARD, r"credit card|\bvisa\b|mastercard"),
    (AP, r"accounts payable"),
    (LIABILITY, r"liabilit|payable|\bloan\b|accrued"),
    (EQUITY, r"equity|retained earnings|owner|distribution|contribution|capital stock"),
    (AR, r"receivable"),
    (ASSET, r"prepaid|undeposited|accumulated"),
    (COGS, r"cost of (goods|sales)|\bcogs\b"),
    (INCOME, r"revenue|\bincome\b|\bsales\b"),
    (EXPENSE, r"expense|fees?\b|charges|supplies|\brent\b|rental|travel|utilities|insurance|advertising|subscription|wages|salar|"
              r"payroll|meals|repairs|software|fuel|contractor|professional|postage|shipping|marketing|depreciation"),
    (ASSET, r"equipment|furniture|vehicle|computer|building|inventory"),
    (BANK, r"checking|savings|\bcash\b|\bbank\b"),
)


def classify(name: str, account_type: str = "") -> str:
    kind = " ".join(re.sub(r"[^a-z]+", " ", (account_type or "").lower()).split())
    if kind:
        return _TYPES.get(kind, UNKNOWN)
    text = (name or "").lower()
    return next((family for family, pattern in _NAMES if re.search(pattern, text)), UNKNOWN)
