"""Profit & Loss and Balance Sheet from a trial balance, with the ledger lines behind every balance.

Balances come from the trial balance; the drill-down comes from the ledger. When the two differ the difference is shown,
never plugged.
"""
from __future__ import annotations

import json
from decimal import ROUND_HALF_UP, Decimal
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


# ------------------------------------------------------------------ indirect cash flow and ratios
_CURRENT_ASSET = ("bank", "accounts receivable", "other current asset", "current asset", "inventory", "prepayment")
_CURRENT_LIABILITY = ("accounts payable", "credit card", "other current liability", "current liability")


def _model(tb_path: Path) -> dict:
    """Each trial-balance account with its Dr-positive net, family, chart record and type. A TB that does not balance is refused."""
    from .categorizer import account_for
    out = {}
    for name, a in _balances(tb_path).items():
        known = account_for(name)
        kind = " ".join((a["type"] or (known["type"] if known else "")).lower().replace("-", " ").split())
        out[name] = {"net": a["net"], "family": classify(name, a["type"]), "type": kind, "chart": known}
    total = sum((a["net"] for a in out.values()), ZERO)
    if total:
        raise InputError(f"{tb_path.name}: debits and credits differ by {fmt(abs(total))}; fix the trial balance first")
    unknown = [n for n, a in out.items() if a["family"] == "unknown" and a["net"]]
    if unknown:
        raise InputError(f"{tb_path.name}: give these accounts an account type: {', '.join(unknown[:5])}")
    return out


def _is_cash(a: dict) -> bool:
    return a["chart"]["cf_section"] == "Cash" if a["chart"] else a["family"] == BANK


def _section(name: str, a: dict) -> str:
    if a["chart"] and a["chart"]["cf_section"] in ("Operating", "Investing", "Financing"):
        return a["chart"]["cf_section"]
    if a["family"] == EQUITY or a["type"] == "long term liability" or "loan" in name.lower():
        return "Financing"
    if "accumulated" in name.lower():
        return "Operating"
    return "Investing" if a["type"] in ("fixed asset", "other asset", "non current asset") else "Operating"


def _retained(name: str) -> bool:
    return "retained earnings" in name.lower()


def _income(model: dict) -> Decimal:
    return -sum((a["net"] for a in model.values() if a["family"] in (INCOME, COGS, EXPENSE)), ZERO)


def cash_flow(prior_tb: Path, current_tb: Path) -> dict:
    """Indirect method between two trial balances. Both balance, so the three sections must equal the change in cash."""
    prior, current = _model(prior_tb), _model(current_tb)
    nothing = {"net": ZERO}
    names = list(current) + [n for n in prior if n not in current]
    income_prior, income_now = _income(prior), _income(current)
    retained_change = sum((current.get(n, nothing)["net"] - prior.get(n, nothing)["net"] for n in names if _retained(n)), ZERO)
    # a year end between the two: last year's profit moved into retained earnings, and the P&L started again
    closed = income_prior != 0 and retained_change == -income_prior
    net_income = income_now if closed else income_now - income_prior
    lines = {"Operating": [], "Investing": [], "Financing": []}
    begin = end = ZERO
    for n in names:
        a = current.get(n) or prior[n]
        was, now = prior.get(n, nothing)["net"], current.get(n, nothing)["net"]
        if a["family"] in (INCOME, COGS, EXPENSE):
            continue
        if _is_cash(a):
            begin, end = begin + was, end + now
            continue
        delta = now - was + (income_prior if closed and _retained(n) else ZERO)
        if delta:
            lines[_section(n, a)].append({"account": n, "amount": -delta})
    totals = {k: sum((l["amount"] for l in v), ZERO) for k, v in lines.items()}
    totals["Operating"] += net_income
    change = sum(totals.values(), ZERO)
    sections = [{"title": k + " activities", "total": fmt(totals[k]),
                 "lines": ([{"account": "Net income", "amount": fmt(net_income)}] if k == "Operating" else [])
                          + [{"account": l["account"], "amount": fmt(l["amount"])} for l in lines[k]]} for k in lines]
    return {"sections": sections, "beginning_cash": fmt(begin), "ending_cash": fmt(end), "net_change": fmt(change),
            "operating": totals["Operating"], "tied": begin + change == end, "year_closed_between": closed}


def _inputs(model: dict, income: Decimal) -> dict:
    pick = lambda test: sum((a["net"] for n, a in model.items() if test(n, a)), ZERO)
    family = lambda *f: pick(lambda n, a: a["family"] in f)
    named = lambda word, *f: pick(lambda n, a: word in n.lower() and a["family"] in f)
    revenue = -pick(lambda n, a: a["family"] == INCOME and a["type"] != "other income")
    cogs = family(COGS)
    interest = named("interest", EXPENSE)
    below = pick(lambda n, a: a["family"] in (INCOME, EXPENSE) and (a["type"] in ("other income", "other expense") or "interest" in n.lower()
                                                                    or "income tax" in n.lower()))
    liabilities = -family(CARD, AP, LIABILITY)
    assets = family(BANK, AR, ASSET)
    return {"cash": pick(lambda n, a: _is_cash(a)), "receivables": family(AR), "inventory": named("inventory", ASSET),
            "payables": -family(AP), "current_assets": pick(lambda n, a: a["family"] in (BANK, AR, ASSET) and a["type"] in _CURRENT_ASSET),
            "current_liabilities": -pick(lambda n, a: a["family"] in (CARD, AP, LIABILITY) and a["type"] in _CURRENT_LIABILITY),
            "untyped": [n for n, a in model.items() if a["net"] and a["type"] in ("asset", "liability")],
            "assets": assets, "liabilities": liabilities, "equity": assets - liabilities, "revenue": revenue, "cogs": cogs,
            "expenses": family(EXPENSE), "operating_income": income + below, "interest": interest,
            "depreciation": named("depreciation", EXPENSE) + named("amortization", EXPENSE), "income": income}


def _div(a: Decimal, b: Decimal) -> Decimal | None:
    return a / b if b else None


def _values(x: dict, months: int | None, flow: Decimal | None, average: dict) -> dict:
    days = Decimal(months * 365) / 12 if months else None
    annual = Decimal(12) / months if months else None
    pct = lambda a, b: None if not b else a / b * 100
    day_count = lambda a, b: None if days is None or not b else a / b * days
    burn = None if flow is None or not months else max(-flow / months, ZERO)
    v = {"CURRENT_RATIO": _div(x["current_assets"], x["current_liabilities"]),
         "QUICK_RATIO": _div(x["cash"] + x["receivables"], x["current_liabilities"]),
         "CASH_RATIO": _div(x["cash"], x["current_liabilities"]),
         "WORKING_CAPITAL": x["current_assets"] - x["current_liabilities"],
         "GROSS_MARGIN": pct(x["revenue"] - x["cogs"], x["revenue"]),
         "OPERATING_MARGIN": pct(x["operating_income"], x["revenue"]),
         "EBITDA_MARGIN": pct(x["operating_income"] + x["depreciation"], x["revenue"]),
         "NET_MARGIN": pct(x["income"], x["revenue"]),
         "ROA": None if annual is None else pct(x["income"] * annual, average["assets"]),
         "ROE": None if annual is None else pct(x["income"] * annual, average["equity"]),
         "DEBT_TO_EQUITY": _div(x["liabilities"], x["equity"]),
         "DEBT_TO_ASSETS": pct(x["liabilities"], x["assets"]),
         "INTEREST_COVERAGE": _div(x["operating_income"], x["interest"]),
         "DSO": day_count(x["receivables"], x["revenue"]),
         "DPO": day_count(x["payables"], x["cogs"] + x["expenses"] - x["depreciation"]),
         "DIO": day_count(x["inventory"], x["cogs"]),
         "AR_TO_REVENUE": None if not months else pct(x["receivables"], x["revenue"] / months),
         "NET_BURN": burn,
         "RUNWAY_MONTHS": None if not burn else x["cash"] / burn}
    v["CCC"] = None if None in (v["DSO"], v["DPO"]) or (v["DIO"] is None and x["inventory"]) else v["DSO"] + (v["DIO"] or ZERO) - v["DPO"]
    if x["untyped"]:
        for key in ("CURRENT_RATIO", "QUICK_RATIO", "CASH_RATIO", "WORKING_CAPITAL"):
            v[key] = None
    return v


# (healthy, risk) tests from the ratio definitions; anything between is Watch
_BANDS = {
    "CURRENT_RATIO": (lambda v: v >= Decimal("1.5"), lambda v: v < 1),
    "QUICK_RATIO": (lambda v: v >= 1, lambda v: v < Decimal("0.8")),
    "CASH_RATIO": (lambda v: v >= Decimal("0.5"), lambda v: v < Decimal("0.2")),
    "WORKING_CAPITAL": (lambda v: v > 0, lambda v: v < 0),
    "GROSS_MARGIN": (lambda v: v >= 50, lambda v: v < 0),
    "OPERATING_MARGIN": (lambda v: v >= 15, lambda v: v < 0),
    "EBITDA_MARGIN": (lambda v: v >= 20, lambda v: v < 0),
    "NET_MARGIN": (lambda v: v >= 10, lambda v: v < 0),
    "ROA": (lambda v: v >= 5, lambda v: v < 0),
    "ROE": (lambda v: v >= 15, lambda v: v < 0),
    "DEBT_TO_EQUITY": (lambda v: 0 <= v <= 2, lambda v: v > 3 or v < 0),
    "DEBT_TO_ASSETS": (lambda v: v <= 60, lambda v: v > 80),
    "INTEREST_COVERAGE": (lambda v: v >= 3, lambda v: v < Decimal("1.5")),
    "DSO": (lambda v: v <= 45, lambda v: v > 60),
    "DPO": (lambda v: 30 <= v <= 45, lambda v: v > 60),
    "CCC": (lambda v: v < 45, lambda v: False),
    "AR_TO_REVENUE": (lambda v: v <= 120, lambda v: v > 200),
    "NET_BURN": (lambda v: v == 0, lambda v: False),
    "RUNWAY_MONTHS": (lambda v: v >= 12, lambda v: v < 6),
}


def _show(value: Decimal | None, unit: str) -> str:
    if value is None:
        return "n/a"
    if unit.startswith("currency"):
        return f"{value:,.2f}"
    text = f"{value.quantize(Decimal('0.01') if unit == 'x' else Decimal('0.1'), rounding=ROUND_HALF_UP):,}"
    return text + {"x": "x", "%": "%", "days": " days", "months": " months"}.get(unit, "")


def ratios(current_tb: Path, prior_tb: Path | None = None, *, months: int | None = None) -> list[dict]:
    """The twenty ratios. `months` is how many months of profit and loss the trial balance holds."""
    from .categorizer import KNOWLEDGE
    spec = json.loads((KNOWLEDGE / "07_erp_templates_extractors_ratios.json").read_text(encoding="utf-8"))
    current = _model(current_tb)
    x = _inputs(current, _income(current))
    before, flow, previous = None, None, {}
    if prior_tb:
        before = _inputs(_model(prior_tb), _income(_model(prior_tb)))
        flow = cash_flow(prior_tb, current_tb)["operating"]
        previous = _values(before, months, None, before)
    average = {k: (x[k] + before[k]) / 2 if before else x[k] for k in ("assets", "equity")}
    now = _values(x, months, flow, average)
    out = []
    for r in spec["financial_ratios_and_cash_flow_spec"]["financial_ratios"]:
        value, unit, band = now[r["id"]], r["unit"], _BANDS.get(r["id"])
        badge = "" if value is None or not band else "Healthy" if band[0](value) else "Risk" if band[1](value) else "Watch"
        if r["id"] in ("DEBT_TO_EQUITY", "ROE") and x["equity"] < 0:
            badge = "Risk"
        was = previous.get(r["id"])
        if value is None:
            note = ("Needs account types on every asset and liability." if x["untyped"] and r["category"] == "Liquidity" else
                    "Not computed: " + ("enter the months covered." if not months else "a figure it divides by is zero or missing."))
        elif was is None:
            note = f"{r['name']} is {_show(value, unit)}. Guide: {r['healthy']}."
        else:
            move = value - was
            word = "unchanged from" if not move else f"{'up' if move > 0 else 'down'} from"
            note = f"{r['name']} is {_show(value, unit)}, {word} {_show(was, unit)}. Guide: {r['healthy']}."
        out.append({"id": r["id"], "name": r["name"], "category": r["category"], "formula": r["formula"], "value": _show(value, unit),
                    "badge": badge, "note": note})
    return out
