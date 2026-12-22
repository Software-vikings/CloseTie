"""Profit & Loss and Balance Sheet from a trial balance, with the ledger lines behind every balance.

Balances come from the trial balance; the drill-down comes from the ledger. When the two differ the difference is shown,
never plugged.
"""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from .accounts import AP, AR, ASSET, BANK, CARD, COGS, EQUITY, EXPENSE, INCOME, LIABILITY, classify
from .cleanup_audit import ZERO, _money, fmt, side
from .tabular import InputError, read_csv

# (title, statement, account families, sign applied to the Dr-positive balance for display)
SECTIONS = (
    ("Income", "pl", (INCOME,), -1),
    ("Cost of Goods Sold", "pl", (COGS,), 1),
    ("Expenses", "pl", (EXPENSE,), 1),
    ("Assets", "bs", (BANK, AR, ASSET), 1),
    ("Liabilities", "bs", (CARD, AP, LIABILITY), -1),
    ("Equity", "bs", (EQUITY,), -1),
)


def _balances(tb_path: Path) -> dict[str, dict]:
    accounts: dict[str, dict] = {}
    for r in read_csv(tb_path, required=("account", "account_type", "debit", "credit")):
        name = " ".join(r["account"].split())
        a = accounts.setdefault(name, {"type": r["account_type"], "net": ZERO})
        a["net"] += _money(r["debit"], tb_path.name, r["_row"], "debit") - _money(r["credit"], tb_path.name, r["_row"], "credit")
    return accounts


def statements(tb_path: Path) -> dict:
    accounts = _balances(tb_path)
    family = {name: classify(name, a["type"]) for name, a in accounts.items()}
    sections, totals = {"pl": [], "bs": []}, {}
    for title, statement, families, sign in SECTIONS:
        names = [n for n in accounts if family[n] in families]
        total = sum((sign * accounts[n]["net"] for n in names), ZERO)
        totals[title] = total
        sections[statement].append({"title": title, "total": fmt(total or ZERO),
                                    "lines": [{"account": n, "amount": fmt(sign * accounts[n]["net"] or ZERO)} for n in names]})
    known = {f for _, _, families, _ in SECTIONS for f in families}
    unclassified = [{"account": n, "amount": side(a["net"])} for n, a in accounts.items() if family[n] not in known]
    pl_income = totals["Income"] - totals["Cost of Goods Sold"] - totals["Expenses"]
    bs_income = totals["Assets"] - totals["Liabilities"] - totals["Equity"]
    variance = bs_income - pl_income
    return {"profit_and_loss": sections["pl"], "balance_sheet": sections["bs"], "unclassified": unclassified,
            "gross_profit": fmt(totals["Income"] - totals["Cost of Goods Sold"]), "net_income": fmt(pl_income),
            "balance_sheet_net_income": fmt(bs_income), "variance": fmt(variance), "tied": variance == 0,
            "total_assets": fmt(totals["Assets"]), "total_liabilities_and_equity": fmt(totals["Liabilities"] + totals["Equity"] + bs_income)}


def drill(tb_path: Path, gl_path: Path, account: str) -> dict:
    """Every ledger line on one account, a running balance, and how that compares with the trial balance."""
    accounts = _balances(tb_path)
    if account not in accounts:
        raise InputError("that account is not in the trial balance")
    balance, running, entries = accounts[account]["net"], Decimal("0.00"), []
    rows = read_csv(gl_path, required=("date", "txn_id", "account", "debit", "credit"), optional=("name", "memo"))
    for r in sorted((r for r in rows if " ".join(r["account"].split()) == account), key=lambda r: (r["date"], r["_row"])):
        debit = _money(r["debit"], gl_path.name, r["_row"], "debit")
        credit = _money(r["credit"], gl_path.name, r["_row"], "credit")
        running += debit - credit
        entries.append({"date": r["date"], "txn_id": r["txn_id"], "name": r["name"], "memo": r["memo"], "row": r["_row"],
                        "debit": fmt(debit) if debit else "", "credit": fmt(credit) if credit else "", "balance": side(running)})
    return {"account": account, "entries": entries, "ledger_total": side(running), "trial_balance": side(balance),
            "variance": fmt(balance - running), "tied": balance == running}
