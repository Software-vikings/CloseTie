"""UK tax checks for 2026/27: VAT (threshold, Flat Rate Scheme, blocked and reverse-charge VAT, Boxes 1-9),
Corporation Tax with marginal relief and capital allowances, director's loans (s.455 and beneficial loan), staff
benefits and mileage, payroll, CIS, and Making Tax Digital for Income Tax.

Every rate and threshold is read from knowledge/01_uk_tax_2026_27_master.json and the flat rate sectors from
02_uk_vat_flat_rate_sectors.csv. Anything the input does not say goes to a person: VAT is never reclaimed on a
purchase whose treatment is unclear, and nothing is posted.
"""
from __future__ import annotations

import csv
import json
import re
from collections import defaultdict
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from pathlib import Path

from .cleanup_audit import _h, fmt, table
from .findings import BLOCK, INFO, WARN, summarize, write_json
from .money import q, to_decimal, to_money
from .provenance import csv_record, run_timestamp
from .tabular import InputError, parse_date, read_csv, write_csv
from .workpaper import FINDING_OUT_FIELDS, finding_rows, head, register, sort_found, tail
from .workpaper import finding as _finding

KNOWLEDGE = Path(__file__).parent / "knowledge"
REPORT = "uk_tax_report.html"
ZERO = Decimal("0.00")
HUNDRED = Decimal(100)
YEAR_START, YEAR_END = date(2026, 4, 6), date(2027, 4, 5)
FYA_2027, MAIN_2026, MAIN_2027 = date(2027, 1, 1), date(2026, 4, 1), date(2027, 4, 1)
WDA_BEFORE_2026 = Decimal("18.00")                    # main pool rate before 1 April 2026
INPUT_FILES = ("uk_company.csv", "uk_sales.csv", "uk_purchases.csv", "uk_ct.csv", "uk_dla.csv", "uk_staff.csv", "uk_payroll.csv", "uk_mtd.csv")
SALE_TREATMENTS = ("standard", "reduced", "zero", "exempt", "outside_scope", "ni_eu_dispatch", "domestic_reverse_charge")
TAXABLE_SALES = ("standard", "reduced", "zero", "ni_eu_dispatch", "domestic_reverse_charge")
SETTINGS = ("vat_registered", "vat_period_start", "vat_period_end", "flat_rate_sector", "flat_rate_first_year", "period_start",
            "period_end", "associated_companies", "single_director_only", "employment_allowance_claimed")
CT_ITEMS = ("accounting_profit", "depreciation", "client_entertaining", "fines_penalties", "political_donations",
            "other_disallowable", "exempt_dividends", "full_expensing", "aia", "fya", "main_pool", "special_pool")
CATEGORIES = ("client_entertaining", "staff_entertaining", "insurance", "rail", "airfare", "overseas_service", "cis", "other")


@lru_cache(maxsize=None)
def master() -> dict:
    return json.loads((KNOWLEDGE / "01_uk_tax_2026_27_master.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=None)
def flat_rates() -> dict:
    with (KNOWLEDGE / "02_uk_vat_flat_rate_sectors.csv").open(newline="", encoding="utf-8-sig") as fh:
        return {r["sector_name"].lower(): (r["sector_name"], Decimal(r["flat_rate_pct"])) for r in csv.DictReader(fh)}


@lru_cache(maxsize=None)
def merchant_rules() -> tuple:
    with (KNOWLEDGE / "03_uk_merchant_and_vat_rules.csv").open(newline="", encoding="utf-8-sig") as fh:
        return tuple((re.compile(r"(?<![A-Z0-9])(?:" + r["regex_pattern"] + ")", re.I), r) for r in csv.DictReader(fh))


def merchant_rule(text: str) -> dict | None:
    return next((r for p, r in merchant_rules() if p.search(text.upper())), None)


def D(value) -> Decimal:
    return Decimal(str(value))


def pct(amount: Decimal, rate: Decimal) -> Decimal:
    return q(amount * rate / HUNDRED)


def finding(code: str, severity: str, message: str, ref: str = "", row: int | None = None, impact: Decimal = ZERO):
    return _finding(code, severity, message, ref, row, impact)


def _key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(text or "").strip().lower()).strip("_")


def _yes(text: str) -> bool:
    value = _key(text)
    if value in ("yes", "y", "true", "1"):
        return True
    if value in ("", "no", "n", "false", "0"):
        return False
    raise InputError(f"expected yes or no, not {text!r}")


def _money(row: dict, column: str, fname: str) -> Decimal:
    try:
        return to_money(str(row.get(column) or "0").replace("£", ""))
    except ValueError as exc:
        raise InputError(f"{fname} row {row['_row']}: {column}: {exc}") from None


def _number(row: dict, column: str, fname: str) -> Decimal:
    try:
        return to_decimal(row.get(column) or "0")
    except ValueError as exc:
        raise InputError(f"{fname} row {row['_row']}: {column}: {exc}") from None


def _date(text: str, label: str) -> date:
    try:
        return parse_date(text)
    except (ValueError, InputError) as exc:
        raise InputError(f"{label}: {exc}") from None


def _rows(src: Path, name: str, required: tuple, optional: tuple = ()) -> list[dict]:
    path = src / name
    return read_csv(path, required, optional) if path.is_file() else []


def _months_before(day: date) -> date:
    """The first day of the twelve months that end on `day`."""
    try:
        return day.replace(year=day.year - 1) + timedelta(days=1)
    except ValueError:                                  # 29 February
        return date(day.year - 1, 3, 1)


def _journal(lines: list, je_id: str, day: date, debit: str, credit: str, amount: Decimal, memo: str, code: str) -> None:
    for account, dr, cr in ((debit, amount, ""), (credit, "", amount)):
        lines.append({"je_id": je_id, "date": day, "account": account, "debit": dr, "credit": cr, "memo": memo,
                      "finding_code": code, "status": "DRAFT - REQUIRES REVIEWER APPROVAL"})


# ------------------------------------------------------------------ 1. VAT
def _category(row: dict) -> tuple[str, dict | None]:
    """What a purchase is: the category column, else the merchant rules. "review" when neither settles it."""
    category = _key(row["category"])
    rule = merchant_rule(f"{row['supplier']} {row['description']}")
    if category:
        if category not in CATEGORIES:
            raise InputError(f"uk_purchases.csv row {row['_row']}: category must be one of {', '.join(CATEGORIES)}")
        return category, rule
    text = f"{row['supplier']} {row['description']}".lower()
    if _key(row["cis_status"]):
        return "cis", rule
    if re.search(r"client.*(lunch|dinner|meal|drinks|entertain)|(lunch|dinner|drinks|entertain).*client", text):
        return "client_entertaining", rule
    if re.search(r"\binsurance\b|\bpolicy premium\b", text) or (rule and rule["gl_account"] == "Business Insurance"):
        return "insurance", rule
    if rule:
        if rule["uk_vat_treatment"] == "ZERO_0PCT":
            return ("airfare" if "Airfare" in rule["gl_account"] else "rail"), rule
        if rule["uk_vat_treatment"] == "REVERSE_CHARGE_20PCT":
            return "overseas_service", rule
        if rule["uk_vat_treatment"] in ("BLOCKED_ENTERTAINING", "REVIEW_RECEIPT"):
            return "review", rule
    return "other", rule


def vat(sales: list, purchases: list, settings: dict, as_of: date, found: list, journal: list) -> dict:
    v = master()["vat"]
    standard = D(v["standard_rate_pct"])
    registered = _yes(settings.get("vat_registered", ""))
    end = _date(settings["vat_period_end"], "vat_period_end") if settings.get("vat_period_end") else as_of
    start = _date(settings["vat_period_start"], "vat_period_start") if settings.get("vat_period_start") else _months_before(end)
    if start > end:
        raise InputError("vat_period_start is after vat_period_end")
    year_from = _months_before(end)
    box = {n: ZERO for n in range(1, 10)}
    turnover = inclusive = goods = ZERO
    first_sale = None
    for row in sales:
        day = _date(row["date"], f"uk_sales.csv row {row['_row']}: date")
        net, tax = _money(row, "net_amount", "uk_sales.csv"), _money(row, "vat_amount", "uk_sales.csv")
        treatment = _key(row["treatment"]) or "standard"
        if treatment not in SALE_TREATMENTS:
            raise InputError(f"uk_sales.csv row {row['_row']}: treatment must be one of {', '.join(SALE_TREATMENTS)}")
        first_sale = day if first_sale is None else min(first_sale, day)
        if year_from <= day <= end:
            if treatment in TAXABLE_SALES:
                turnover += net
            if treatment != "outside_scope":
                inclusive += net + tax
        if start <= day <= end and treatment != "outside_scope":
            box[6] += net
            box[1] += tax
            if treatment == "ni_eu_dispatch":
                box[8] += net
    n = 0
    reverse_charge_year = ZERO
    for row in purchases:
        day = _date(row["date"], f"uk_purchases.csv row {row['_row']}: date")
        net, tax = _money(row, "net_amount", "uk_purchases.csv"), _money(row, "vat_amount", "uk_purchases.csv")
        category, rule = _category(row)
        country = str(row["supplier_country"] or "").strip().upper()
        abroad = country not in ("", "GB", "UK")
        who, ref = row["supplier"], row["supplier"]
        in_period = start <= day <= end
        account = rule["gl_account"] if rule else "Purchases"
        if category == "overseas_service" or (abroad and category == "other" and not _yes(row["goods"])):
            if tax == 0 and (abroad or (category == "overseas_service" and country == "")):
                notional = pct(net, standard)
                if year_from <= day <= end:
                    reverse_charge_year += net
                if registered and in_period:
                    box[1] += notional
                    box[4] += notional
                    box[6] += net
                    box[7] += net
                    if not _yes(row["reverse_charge_done"]):
                        n += 1
                        found.append(finding("MISSING_REVERSE_CHARGE_VAT", WARN,
                                             f"{who}: £{fmt(net)} of services from abroad with no VAT charged. Account for £{fmt(notional)} "
                                             "of reverse charge VAT in Box 1 and reclaim it in Box 4; put the net value in Box 6 and Box 7.",
                                             ref, row["_row"], notional))
                        _journal(journal, f"VAT-{n:02d}", day, "VAT Control Account (input)", "VAT Control Account (output)", notional,
                                 f"Reverse charge on {who}, {day.isoformat()}", "MISSING_REVERSE_CHARGE_VAT")
                continue
        if not (registered and in_period):
            continue
        box[7] += net
        if _yes(row["goods"]):
            goods += net + tax
        if category == "cis":
            if _yes(row["supplier_vat_registered"]) and not _yes(row["end_user"]):
                due = pct(net, standard)
                box[1] += due
                box[4] += due
                if tax:
                    found.append(finding("CIS_DOMESTIC_REVERSE_CHARGE_ERROR", BLOCK,
                                         f"{who}: £{fmt(tax)} VAT charged on construction services that fall under the domestic reverse "
                                         "charge. Do not pay or reclaim it: ask for a corrected invoice with reverse charge wording.",
                                         ref, row["_row"], tax))
                continue
            box[4] += tax
            continue
        blocked = {"client_entertaining": ("BLOCKED_INPUT_VAT", BLOCK, "VAT on client entertaining cannot be reclaimed."),
                   "insurance": ("EXEMPT_IPT_NOT_VAT", BLOCK, "Insurance is VAT exempt; the tax on the premium is Insurance "
                                 "Premium Tax, which cannot be reclaimed."),
                   "rail": ("ZERO_RATED_VAT_ERROR", BLOCK, "UK passenger transport is zero-rated: there is no VAT to reclaim."),
                   "airfare": ("ZERO_RATED_VAT_ERROR", BLOCK, "Passenger air travel is zero-rated: there is no VAT to reclaim.")}.get(category)
        if tax and blocked:
            code, severity, why = blocked
            n += 1
            found.append(finding(code, severity, f"{who}: £{fmt(tax)} of VAT claimed. {why}", ref, row["_row"], tax))
            _journal(journal, f"VAT-{n:02d}", day, account, "VAT Control Account (input)", tax,
                     f"Remove input VAT claimed on {who}, {day.isoformat()}", code)
        elif tax and rule and rule["uk_vat_treatment"] in ("EXEMPT", "OUTSIDE_SCOPE") and category == "other":
            found.append(finding("VAT_ON_EXEMPT_SUPPLY", WARN, f"{who}: £{fmt(tax)} of VAT claimed on a supply that normally carries "
                                 "none. Not counted in Box 4: check the invoice.", ref, row["_row"], tax))
        elif tax and category == "review":
            found.append(finding("VAT_RECEIPT_REVIEW", WARN, f"{who}: £{fmt(tax)} of VAT claimed, but the treatment depends on what "
                                 "was bought. Not counted in Box 4 until the receipt is checked.", ref, row["_row"], tax))
        else:
            box[4] += tax

    taxable = turnover + reverse_charge_year
    limit, leave = to_money(v["registration_threshold_gbp"]), to_money(v["deregistration_threshold_gbp"])
    full_year = first_sale is not None and first_sale <= year_from + timedelta(days=31)
    if sales or reverse_charge_year:
        if not registered and taxable > limit:
            found.append(finding("VAT_REGISTRATION_REQUIRED", BLOCK, f"Taxable turnover in the 12 months to {end.isoformat()} is "
                                 f"£{fmt(taxable)}, above the £{fmt(limit)} registration threshold. Register for VAT.", "VAT", impact=taxable))
        elif not registered and taxable > limit * Decimal("0.8"):
            found.append(finding("VAT_THRESHOLD_APPROACHING", WARN, f"Taxable turnover is £{fmt(taxable)}, at least 80% of the "
                                 f"£{fmt(limit)} registration threshold. Check it every month.", "VAT", impact=taxable))
        elif registered and full_year and taxable < leave:
            found.append(finding("VAT_DEREGISTRATION_AVAILABLE", INFO, f"Taxable turnover is £{fmt(taxable)}, below £{fmt(leave)}. "
                                 "You may apply to deregister if the next 12 months will stay below it.", "VAT", impact=taxable))

    scheme, rate = "Standard accounting", None
    sector = " ".join(str(settings.get("flat_rate_sector") or "").split())
    if sector and registered:
        if sector.lower() not in flat_rates():
            raise InputError(f"flat_rate_sector {sector!r} is not in the flat rate sector list")
        name, rate = flat_rates()[sector.lower()]
        join, out_at = to_money(v["schemes"]["flat_rate_join_max_gbp"]), to_money(v["schemes"]["flat_rate_leave_over_gbp"])
        if inclusive > out_at:
            found.append(finding("FRS_MUST_LEAVE", BLOCK, f"VAT-inclusive turnover of £{fmt(inclusive)} is above £{fmt(out_at)}: "
                                 "leave the Flat Rate Scheme.", "VAT", impact=inclusive))
        elif turnover > join:
            found.append(finding("FRS_NOT_ELIGIBLE_TO_JOIN", WARN, f"Taxable turnover of £{fmt(turnover)} is above the £{fmt(join)} "
                                 "limit for joining the Flat Rate Scheme. Check you were eligible when you joined.", "VAT", impact=turnover))
        flat_turnover = gross = ZERO
        for row in sales:
            day = _date(row["date"], "date")
            treatment = _key(row["treatment"]) or "standard"
            if start <= day <= end and treatment not in ("outside_scope", "domestic_reverse_charge"):
                flat_turnover += _money(row, "net_amount", "uk_sales.csv") + _money(row, "vat_amount", "uk_sales.csv")
        months = max(1, (end.year - start.year) * 12 + end.month - start.month + 1)
        floor = max(pct(flat_turnover, Decimal(2)), q(Decimal(1000) * months / 12))
        if goods < floor:
            rate = D(v["schemes"]["flat_rate_limited_cost_trader_pct"])
            name = "Limited cost business"
            found.append(finding("FRS_LIMITED_COST_TRADER", WARN, f"Relevant goods of £{fmt(goods)} are below £{fmt(floor)}: use the "
                                 f"{rate}% limited cost rate for this period.", "VAT", impact=pct(flat_turnover, rate)))
        if _yes(settings.get("flat_rate_first_year", "")):
            rate -= D(v["schemes"]["flat_rate_first_year_discount_pct"])
        scheme = f"Flat Rate Scheme: {name}, {rate}%"
        # Reverse charges are accounted for outside the scheme (Boxes 1 and 4); other input VAT is not reclaimed.
        outside = ZERO
        for row in purchases:
            day = _date(row["date"], "date")
            category, _ = _category(row)
            country = str(row["supplier_country"] or "").strip().upper()
            net = _money(row, "net_amount", "uk_purchases.csv")
            is_rc = (category == "cis" and _yes(row["supplier_vat_registered"]) and not _yes(row["end_user"])) or (
                _money(row, "vat_amount", "uk_purchases.csv") == 0 and (category == "overseas_service" or (category == "other" and country not in ("", "GB", "UK") and not _yes(row["goods"]))))
            if start <= day <= end and is_rc:
                outside += pct(net, standard)
        services = sum((_money(r, "net_amount", "uk_purchases.csv") for r in purchases
                        if start <= _date(r["date"], "date") <= end and _money(r, "vat_amount", "uk_purchases.csv") == 0
                        and _category(r)[0] == "overseas_service"), ZERO)
        box[1], box[4] = pct(flat_turnover, rate) + outside, outside
        box[6] = flat_turnover + services

    box[3] = box[1] + box[2]
    box[5] = box[3] - box[4]
    labels = v["vat_return_boxes"]
    boxes = [{"box": f"Box {i}", "meaning": labels[f"box_{i}"], "amount": box[i]} for i in range(1, 10)] if registered else []
    return {"boxes": boxes, "registered": registered, "scheme": scheme if registered else "Not VAT registered", "period_start": start,
            "period_end": end, "taxable_turnover_12m": taxable, "net_vat": box[5] if registered else ZERO}


# ------------------------------------------------------------------ 2. Corporation Tax
def _days(start: date, end: date) -> int:
    return (end - start).days + 1 if end >= start else 0


def _year_fraction(start: date, end: date) -> Decimal:
    return min(Decimal(1), Decimal(_days(start, end)) / Decimal(365))


def main_pool_rate(start: date, end: date) -> Decimal:
    """The main pool writing down rate for a period; time-apportioned when the period straddles a rate change."""
    ca = master()["corporation_tax"]["capital_allowances"]
    spans = ((date.min, MAIN_2026 - timedelta(days=1), WDA_BEFORE_2026),
             (MAIN_2026, MAIN_2027 - timedelta(days=1), D(ca["main_pool_wda_2026_pct"])),
             (MAIN_2027, date.max, D(ca["main_pool_wda_2027_pct"])))
    total = sum((rate * _days(max(start, lo), min(end, hi)) for lo, hi, rate in spans), Decimal(0))
    return (total / _days(start, end)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def corporation_tax(rows: list, settings: dict, found: list, journal: list) -> dict:
    empty = {"lines": [], "tax": ZERO, "taxable_profit": ZERO}
    if not rows:
        return empty
    if not settings.get("period_start") or not settings.get("period_end"):
        raise InputError("uk_company.csv: give period_start and period_end for the Corporation Tax computation")
    start, end = _date(settings["period_start"], "period_start"), _date(settings["period_end"], "period_end")
    if not 0 < _days(start, end) <= 366:
        raise InputError("a Corporation Tax accounting period is at most 12 months: split a longer one")
    if end < MAIN_2026:
        raise InputError("this computation covers accounting periods ending on or after 1 April 2026")
    ct = master()["corporation_tax"]
    ca = ct["capital_allowances"]
    associated = str(settings.get("associated_companies") or "0").strip()
    if not associated.isdigit():
        raise InputError("associated_companies must be a whole number")
    fraction = _year_fraction(start, end)
    total: dict[str, Decimal] = defaultdict(lambda: ZERO)
    fya_allowance = fya_cost = ZERO
    for row in rows:
        item = _key(row["ct_item"])
        if item not in CT_ITEMS:
            raise InputError(f"uk_ct.csv row {row['_row']}: ct_item must be one of {', '.join(CT_ITEMS)}")
        amount = _money(row, "amount", "uk_ct.csv")
        total[item] += amount
        if item == "fya":
            spent = _date(row["date"], f"uk_ct.csv row {row['_row']}: date") if row["date"] else None
            if spent is None and start < FYA_2027 <= end:
                raise InputError(f"uk_ct.csv row {row['_row']}: give the date of this first-year allowance spend; the rate changes on 1 January 2027")
            late = (spent or start) >= FYA_2027
            rate = D(ca["main_rate_fya_2027_pct" if late else "main_rate_fya_2026_pct"])
            fya_cost += amount
            fya_allowance += pct(amount, rate)
    aia_limit = q(to_money(ca["aia_annual_investment_allowance_gbp"]) * fraction)
    aia = min(total["aia"], aia_limit)
    excess = total["aia"] - aia
    if excess:
        found.append(finding("AIA_LIMIT_EXCEEDED", WARN, f"£{fmt(excess)} is above the Annual Investment Allowance of £{fmt(aia_limit)} "
                             "for this period; it has been added to the main pool.", "CT", impact=excess))
    main_rate = main_pool_rate(start, end)
    main_wda = q((total["main_pool"] + excess) * main_rate / HUNDRED * fraction)
    special_wda = q(total["special_pool"] * D(ca["special_rate_pool_wda_pct"]) / HUNDRED * fraction)
    addbacks = [(label, total[key]) for key, label in
                (("depreciation", "Add back depreciation"), ("client_entertaining", "Add back client entertaining"),
                 ("fines_penalties", "Add back fines and penalties"), ("political_donations", "Add back political donations"),
                 ("other_disallowable", "Add back other disallowable costs"))]
    allowances = [("Full expensing (100%)", total["full_expensing"]), ("Annual Investment Allowance", aia),
                  ("First-year allowance", fya_allowance), (f"Main pool writing down allowance ({main_rate}%)", main_wda),
                  (f"Special rate pool writing down allowance ({ca['special_rate_pool_wda_pct']}%)", special_wda)]
    profit = total["accounting_profit"] + sum((a for _, a in addbacks), ZERO) - sum((a for _, a in allowances), ZERO)
    taxable = max(ZERO, profit)
    augmented = taxable + total["exempt_dividends"]
    divisor = Decimal(1 + int(associated))
    lower = q(to_money(ct["lower_limit_gbp"]) * fraction / divisor)
    upper = q(to_money(ct["upper_limit_gbp"]) * fraction / divisor)
    small, main = D(ct["small_profits_rate_pct"]), D(ct["main_rate_pct"])
    relief = ZERO
    if not taxable:
        tax, band = ZERO, "No taxable profit"
    elif augmented <= lower:
        tax, band = pct(taxable, small), f"Small profits rate {small}%"
    elif augmented >= upper:
        tax, band = pct(taxable, main), f"Main rate {main}%"
    else:
        relief = q(Decimal(ct["marginal_relief_fraction_num"]) / Decimal(ct["marginal_relief_fraction_den"])
                   * (upper - augmented) * taxable / augmented)
        tax, band = pct(taxable, main) - relief, f"Main rate {main}% less marginal relief"
    if profit < 0:
        found.append(finding("CT_TRADING_LOSS", INFO, f"The computation gives a loss of £{fmt(-profit)}: no tax is due. Decide how to use the loss.",
                             "CT", impact=-profit))
    if fya_cost and (end >= FYA_2027) or (total["main_pool"] and end >= MAIN_2027):
        found.append(finding("CT_2027_RATES_ANNOUNCED", INFO, "Rates from 2027 (50% first-year allowance, 12% main pool) are "
                             "announced and due to be legislated in Finance Bill 2026-27.", "CT"))
    lines = [("Accounting profit", total["accounting_profit"])] + [x for x in addbacks if x[1]]
    lines += [(f"Less: {label}", -amount) for label, amount in allowances if amount]
    lines += [("Taxable profit" if profit >= 0 else "Trading loss", profit), ("Lower limit", lower), ("Upper limit", upper)]
    if relief:
        lines += [(f"Tax at {main}%", pct(taxable, main)), ("Less: marginal relief", -relief)]
    lines += [(f"Corporation Tax ({band})", tax)]
    carried = fya_cost - fya_allowance
    if carried:
        lines.append(("Main pool addition for next period (rest of first-year allowance spend)", carried))
    if tax:
        _journal(journal, "CT-01", end, "Corporation Tax Expense", "Corporation Tax Payable", tax,
                 f"Corporation Tax for the period to {end.isoformat()}", "CT_LIABILITY")
    return {"lines": [{"line": a, "amount": b} for a, b in lines], "tax": tax, "taxable_profit": taxable}


# ------------------------------------------------------------------ 3. director's loan account
def director_loans(rows: list, settings: dict, as_of: date, found: list, journal: list) -> list[dict]:
    rules = master()["directors_loans_and_dividends_2026_27"]
    by_director: dict[str, list] = defaultdict(list)
    for row in rows:
        day = _date(row["date"], f"uk_dla.csv row {row['_row']}: date")
        rate = _number(row, "interest_rate_pct", "uk_dla.csv")
        by_director[row["director"].strip()].append((day, _money(row, "amount", "uk_dla.csv"), rate, row["_row"]))
    period_end = _date(settings["period_end"], "period_end") if settings.get("period_end") else as_of
    out = []
    official = D(rules["hmrc_official_rate_of_interest_2026_27_pct"])
    threshold = to_money(rules["beneficial_loan_bik_threshold_gbp"])
    change = date(2026, 4, 6)
    for name in sorted(by_director):
        moves = sorted(by_director[name], key=lambda m: (m[0], m[3]))
        # s.455: advances up to the year end; repayments up to 9 months and 1 day later, oldest advance first
        month = period_end.month + 9
        deadline = date(period_end.year + (month - 1) // 12, (month - 1) % 12 + 1, 1)
        next_month = date(deadline.year + deadline.month // 12, deadline.month % 12 + 1, 1)
        last = next_month - timedelta(days=1)
        is_month_end = (period_end + timedelta(days=1)).day == 1
        deadline = (last if is_month_end else deadline.replace(day=min(period_end.day, last.day))) + timedelta(days=1)
        advances: list[list] = []
        credit = ZERO
        for day, amount, _, _ in moves:
            if amount > 0 and day <= period_end:
                used = min(credit, amount)
                credit -= used
                advances.append([day, amount - used])
            elif amount < 0 and day <= deadline:
                left = -amount
                for a in advances:
                    take = min(a[1], left)
                    a[1] -= take
                    left -= take
                credit += left
        before = sum((a[1] for a in advances if a[0] < change), ZERO)
        after = sum((a[1] for a in advances if a[0] >= change), ZERO)
        old_rate, new_rate = D(rules["section_455_rate_pre_2026_04_06_pct"]), D(rules["section_455_rate_from_2026_04_06_pct"])
        charge = pct(before, old_rate) + pct(after, new_rate)
        if charge:
            found.append(finding("S455_CHARGE", BLOCK, f"{name}: £{fmt(before + after)} still owed to the company. Section 455 tax of "
                                 f"£{fmt(charge)} is due unless repaid by {deadline.isoformat()} (£{fmt(before)} at {old_rate}%, "
                                 f"£{fmt(after)} at {new_rate}%).", name, impact=charge))
            _journal(journal, f"S455-{len(out) + 1:02d}", period_end, "S455 Tax Recoverable", "Corporation Tax Payable", charge,
                     f"Section 455 on {name}'s loan account", "S455_CHARGE")
        began = _date(settings["period_start"], "period_start") if settings.get("period_start") else None
        earlier = sum((a[1] for a in advances if began and a[0] < began), ZERO)
        if earlier:
            found.append(finding("S455_EARLIER_PERIOD", WARN, f"{name}: £{fmt(earlier)} of this was advanced before the accounting period "
                                 f"began on {began.isoformat()}. It belongs to the earlier year, with an earlier repayment date.", name,
                                 impact=earlier))
        repayments = [(d, -a) for d, a, _, _ in moves if a < 0 and -a >= 5000]
        if any(a >= 5000 and 0 <= (day - paid).days <= 30 for paid, _ in repayments for day, a, _, row in moves):
            found.append(finding("S455_REPAY_AND_REBORROW", WARN, f"{name}: £5,000 or more was repaid and borrowed again within 30 days. "
                                 "The repayment may not count against section 455.", name))
        # beneficial loan: balance and interest day by day in the tax year
        stop = min(max(as_of, YEAR_START), YEAR_END)
        balance = interest = peak = ZERO
        paid_rate = ZERO
        daily = defaultdict(lambda: ZERO)
        rates = {}
        for day, amount, rate, _ in moves:
            daily[max(day, YEAR_START)] += amount
            rates[max(day, YEAR_START)] = rate
        day = YEAR_START
        benefit = Decimal(0)
        while day <= stop:
            balance += daily.get(day, ZERO)
            paid_rate = rates.get(day, paid_rate)
            if balance > 0:
                peak = max(peak, balance)
                benefit += balance * max(Decimal(0), official - paid_rate) / HUNDRED / Decimal(365)
            day += timedelta(days=1)
        bik = q(benefit) if peak > threshold else ZERO
        nic = pct(bik, D(master()["paye_nic_and_employment_2026_27"]["class_1_nic"]["class_1a_bik_rate_pct"]))
        if bik:
            found.append(finding("BENEFICIAL_LOAN_BIK", WARN, f"{name}: the loan reached £{fmt(peak)}, above £{fmt(threshold)}, with "
                                 f"interest below the {official}% official rate. Benefit to {stop.isoformat()}: £{fmt(bik)}; "
                                 f"Class 1A NIC £{fmt(nic)}. Report it on form P11D.", name, impact=bik))
        out.append({"director": name, "owed_before_6_apr_2026": before, "owed_from_6_apr_2026": after, "s455_tax": charge,
                    "repay_by": deadline, "peak_balance_2026_27": peak, "benefit_in_kind": bik, "class_1a_nic": nic})
    return out


# ------------------------------------------------------------------ 4. staff benefits and mileage
def _tax_year(day: date) -> str:
    year = day.year if (day.month, day.day) >= (4, 6) else day.year - 1
    return f"{year}-{(year + 1) % 100:02d}"


def _best_exempt(events: list, limit: Decimal) -> set:
    """Which annual events to treat as exempt: the set with the largest per-head total that fits the limit."""
    best: tuple[Decimal, set] = (ZERO, set())
    sets: list[tuple[Decimal, set]] = [(ZERO, set())]
    for i, (per_head, _) in enumerate(events[:12]):
        sets += [(total + per_head, chosen | {i}) for total, chosen in sets if total + per_head <= limit]
    for total, chosen in sets:
        if total > best[0]:
            best = (total, chosen)
    return best[1]


def staff_benefits(rows: list, found: list) -> list[dict]:
    rules = master()["allowable_expenses_and_ct600_addbacks"]
    limit = to_money(rules["staff_annual_event_bik_exemption_per_head_gbp"])
    item_limit = to_money(rules["trivial_benefits_limit_per_item_gbp"])
    director_cap = to_money(rules["trivial_benefits_close_company_director_annual_cap_gbp"])
    amap = rules["hmrc_amap_mileage_gbp_per_mile"]
    class_1a = D(master()["paye_nic_and_employment_2026_27"]["class_1_nic"]["class_1a_bik_rate_pct"])
    out, events, directors, driven = [], defaultdict(list), defaultdict(lambda: ZERO), defaultdict(lambda: ZERO)

    def add(day, kind, who, cost, taxable, note):
        out.append({"date": day, "benefit_type": kind, "person": who, "amount": cost, "taxable": taxable,
                    "class_1a_nic": pct(taxable, class_1a) if kind != "mileage" else ZERO, "note": note})

    for row in sorted(rows, key=lambda r: (_date(r["date"], "date"), r["_row"])):
        day = _date(row["date"], f"uk_staff.csv row {row['_row']}: date")
        kind, who = _key(row["benefit_type"]), row["person"].strip()
        amount = _money(row, "amount", "uk_staff.csv")
        if kind == "annual_event":
            heads = _number(row, "heads", "uk_staff.csv")
            if heads <= 0:
                raise InputError(f"uk_staff.csv row {row['_row']}: heads must be above zero")
            events[_tax_year(day)].append((q(amount / heads), (day, who or "Annual event", amount, row["_row"])))
        elif kind == "trivial":
            taxable, note = ZERO, "Exempt trivial benefit"
            if amount > item_limit:
                taxable, note = amount, f"Above £{fmt(item_limit)}: the whole amount is taxable"
                found.append(finding("TRIVIAL_BENEFIT_OVER_LIMIT", WARN, f"{who}: £{fmt(amount)} is above the £{fmt(item_limit)} trivial "
                                     "benefit limit; the whole amount is taxable.", who, row["_row"], amount))
            elif _yes(row["director"]):
                key = (who, _tax_year(day))
                directors[key] += amount
                if directors[key] > director_cap:
                    taxable, note = amount, f"Above the director's £{fmt(director_cap)} yearly cap"
                    found.append(finding("TRIVIAL_DIRECTOR_CAP", WARN, f"{who}: trivial benefits this tax year reach £{fmt(directors[key])}, "
                                         f"above the £{fmt(director_cap)} cap for a director.", who, row["_row"], amount))
            add(day, kind, who, amount, taxable, note)
        elif kind == "mileage":
            miles, rate_paid = _number(row, "miles", "uk_staff.csv"), _number(row, "rate_paid", "uk_staff.csv")
            vehicle = _key(row["vehicle"]) or "car"
            if vehicle in ("car", "van"):
                first = D(amap["car_van_first_10000" if day >= YEAR_START else "car_van_first_10000_before_2026_04_06"])
                key = (who, _tax_year(day))
                low = max(Decimal(0), min(miles, Decimal(10000) - driven[key]))
                driven[key] += miles
                allowed = q(low * first + (miles - low) * D(amap["car_van_over_10000"]))
            elif vehicle in ("motorcycle", "bicycle"):
                allowed = q(miles * D(amap[vehicle]))
            else:
                raise InputError(f"uk_staff.csv row {row['_row']}: vehicle must be car, van, motorcycle or bicycle")
            paid = q(miles * rate_paid)
            over = max(ZERO, paid - allowed)
            if over:
                found.append(finding("MILEAGE_OVER_AMAP", WARN, f"{who}: paid £{fmt(paid)} for {miles} miles; the approved amount is "
                                     f"£{fmt(allowed)}. £{fmt(over)} is taxable pay.", who, row["_row"], over))
            add(day, kind, who, paid, over, f"Approved amount £{fmt(allowed)}")
        else:
            raise InputError(f"uk_staff.csv row {row['_row']}: benefit_type must be annual_event, trivial or mileage")
    for year, held in sorted(events.items()):
        exempt = _best_exempt(held, limit)
        for i, (per_head, (day, who, amount, row)) in enumerate(held):
            if i in exempt:
                add(day, "annual_event", who, amount, ZERO, f"£{fmt(per_head)} a head: within the £{fmt(limit)} exemption")
                continue
            add(day, "annual_event", who, amount, amount, f"£{fmt(per_head)} a head: the whole cost is taxable")
            found.append(finding("STAFF_EVENT_OVER_150", BLOCK, f"{who} ({year}): £{fmt(per_head)} a head is not covered by the £{fmt(limit)} "
                                 f"exemption, so the whole £{fmt(amount)} is a taxable benefit. Class 1A NIC £{fmt(pct(amount, class_1a))}.",
                                 who, row, amount))
    return sorted(out, key=lambda x: (x["date"], x["benefit_type"], x["person"]))


# ------------------------------------------------------------------ 5. payroll
def income_tax(salary: Decimal, scotland: bool) -> Decimal:
    """Tax for a year on salary alone, with the personal allowance taper."""
    p = master()["paye_nic_and_employment_2026_27"]
    allowance = to_money(p["personal_allowance_annual_gbp"])
    start = to_money(p["personal_allowance_taper_start_gbp"])
    reduced = max(ZERO, allowance - q(max(ZERO, salary - start) / 2))
    taxable = max(ZERO, salary - reduced)
    bands = p["income_tax_scotland_2026_27" if scotland else "income_tax_england_wales_ni"][1:]
    top = to_money(p["income_tax_england_wales_ni"][2]["to_gbp"])          # higher / advanced rate ends at £125,140
    tax, floor = Decimal(0), ZERO
    for band in bands:
        ceiling = None
        if band["to_gbp"] is not None:
            ceiling = to_money(band["to_gbp"])
            ceiling = top if ceiling == top else ceiling - allowance
        upper = taxable if ceiling is None else min(taxable, ceiling)
        tax += max(ZERO, upper - floor) * D(band["rate_pct"]) / HUNDRED
        floor = ceiling if ceiling is not None else floor
    return q(tax)


def payroll(rows: list, settings: dict, found: list) -> list[dict]:
    p = master()["paye_nic_and_employment_2026_27"]
    nic, wage, sick = p["class_1_nic"], p["national_minimum_wage_april_2026_gbp_per_hr"], p["statutory_pay_2026_27"]
    threshold = to_money(nic["secondary_threshold_annual_gbp"])
    zero_to = to_money(nic["employer_under21_apprentice_veteran_zero_up_to_gbp"])
    rate = D(nic["employer_rate_cat_a_pct"])
    out, employer_total = [], ZERO
    for row in rows:
        name = row["employee"].strip()
        salary = _money(row, "annual_salary", "uk_payroll.csv")
        age = int(_number(row, "age", "uk_payroll.csv")) if row["age"] else None
        apprentice = _yes(row["apprentice"])
        code = str(row["tax_code"] or "").strip().upper()
        region = _key(row["region"])
        scotland = code.startswith("S") if code else region == "scotland"
        if code and region and scotland != (region == "scotland"):
            found.append(finding("SCOTTISH_TAX_CODE", WARN, f"{name}: tax code {code} does not match the home region ({region}). "
                                 "Scottish residents need an S code.", name, row["_row"]))
            scotland = region == "scotland"
        if row["hourly_rate"] and age is not None and age >= 16:
            hourly = _money(row, "hourly_rate", "uk_payroll.csv")
            key = "apprentice" if apprentice else "nlw_21_and_over" if age >= 21 else "age_18_to_20" if age >= 18 else "under_18"
            minimum = to_money(wage[key])
            if hourly < minimum:
                found.append(finding("NLW_UNDERPAID", BLOCK, f"{name}: £{fmt(hourly)} an hour is below the £{fmt(minimum)} minimum "
                                     f"for {'an apprentice' if apprentice else f'age {age}'}.", name, row["_row"], minimum - hourly))
        relieved = age is not None and (age < 21 or (apprentice and age < 25))
        employer = pct(max(ZERO, salary - (zero_to if relieved else threshold)), rate)
        employer_total += employer
        if row["employer_nic"]:
            recorded = _money(row, "employer_nic", "uk_payroll.csv")
            if abs(recorded - employer) > Decimal("1.00"):
                found.append(finding("EMPLOYER_NIC_MISMATCH", WARN, f"{name}: employer NIC recorded £{fmt(recorded)}; {rate}% above "
                                     f"the threshold is £{fmt(employer)}.", name, row["_row"], abs(recorded - employer)))
        tax = income_tax(salary, scotland)
        if row["tax_deducted"]:
            recorded = _money(row, "tax_deducted", "uk_payroll.csv")
            if abs(recorded - tax) > Decimal("1.00"):
                found.append(finding("PAYE_MISMATCH", WARN, f"{name}: £{fmt(recorded)} tax deducted; the "
                                     f"{'Scottish' if scotland else 'rest of UK'} bands give £{fmt(tax)} on a standard allowance.",
                                     name, row["_row"], abs(recorded - tax)))
        ssp = ZERO
        if row["awe_weekly"]:
            awe = _money(row, "awe_weekly", "uk_payroll.csv")
            ssp = min(to_money(sick["ssp_weekly_flat_gbp"]), pct(awe, D(sick["ssp_pct_of_awe_cap"])))
            if row["ssp_paid_weekly"]:
                paid = _money(row, "ssp_paid_weekly", "uk_payroll.csv")
                if paid < ssp:
                    found.append(finding("SSP_UNDERPAID", BLOCK, f"{name}: £{fmt(paid)} sick pay a week; £{fmt(ssp)} is due from the "
                                         "first day of sickness.", name, row["_row"], ssp - paid))
        out.append({"employee": name, "region": "Scotland" if scotland else "Rest of UK", "annual_salary": salary, "income_tax": tax,
                    "employer_nic": employer, "ssp_weekly": ssp if row["awe_weekly"] else ""})
    if out:
        allowance = to_money(nic["employment_allowance_gbp"])
        claimed = _yes(settings.get("employment_allowance_claimed", ""))
        if _yes(settings.get("single_director_only", "")):
            if claimed:
                found.append(finding("EMPLOYMENT_ALLOWANCE_INELIGIBLE", BLOCK, "A company whose only employee paid above the threshold "
                                     "is its director cannot claim the Employment Allowance. Remove the claim.", "Payroll",
                                     impact=min(allowance, employer_total)))
        elif not claimed and employer_total:
            found.append(finding("EMPLOYMENT_ALLOWANCE_UNCLAIMED", INFO, f"Employment Allowance of up to £{fmt(allowance)} is not marked "
                                 "as claimed. Check eligibility.", "Payroll", impact=min(allowance, employer_total)))
    return out


# ------------------------------------------------------------------ 6. CIS
def cis(purchases: list, found: list) -> list[dict]:
    rules = master()["cis_construction_industry_scheme"]
    rates = {"verified": D(rules["verified_subcontractor_rate_pct"]), "unverified": D(rules["unverified_subcontractor_rate_pct"]),
             "gross": D(rules["gross_payment_status_rate_pct"])}
    out = []
    for row in purchases:
        status = _key(row["cis_status"])
        if not status:
            continue
        if status not in rates:
            raise InputError(f"uk_purchases.csv row {row['_row']}: cis_status must be verified, unverified or gross")
        net, materials = _money(row, "net_amount", "uk_purchases.csv"), _money(row, "materials", "uk_purchases.csv")
        if materials > net:
            raise InputError(f"uk_purchases.csv row {row['_row']}: materials are more than the net amount")
        labour = net - materials
        due = pct(labour, rates[status])
        recorded = _money(row, "cis_deducted", "uk_purchases.csv") if row["cis_deducted"] else None
        who = row["supplier"]
        if recorded is None or recorded != due:
            said = "nothing recorded" if recorded is None else f"£{fmt(recorded)} recorded"
            found.append(finding("CIS_DEDUCTION_MISMATCH", BLOCK if recorded is not None else WARN,
                                 f"{who}: CIS deduction should be £{fmt(due)} ({rates[status]}% of £{fmt(labour)} labour, excluding "
                                 f"materials and VAT); {said}.", who, row["_row"], abs(due - (recorded or ZERO))))
        out.append({"subcontractor": who, "status": status, "net": net, "materials": materials, "labour": labour,
                    "rate_pct": rates[status], "deduction": due, "pay_to_subcontractor": net - due})
    return out


# ------------------------------------------------------------------ 7. Making Tax Digital for Income Tax
def mtd(rows: list, found: list) -> list[dict]:
    rules = master()["mtd_for_income_tax_itsa"]
    phases = {"2024-25": ("phase_1_threshold_gbp", "phase_1_effective"), "2025-26": ("phase_2_threshold_gbp", "phase_2_effective"),
              "2026-27": ("phase_3_threshold_gbp", "phase_3_effective")}
    income: dict[tuple, Decimal] = defaultdict(lambda: ZERO)
    for row in rows:
        kind = _key(row["trader_type"])
        if kind not in ("sole_trader", "landlord", "company", "partnership"):
            raise InputError(f"uk_mtd.csv row {row['_row']}: trader_type must be sole_trader, landlord, partnership or company")
        year = str(row["basis_year"]).strip()
        if year not in phases:
            raise InputError(f"uk_mtd.csv row {row['_row']}: basis_year must be one of {', '.join(phases)}")
        if kind in ("sole_trader", "landlord"):
            income[(row["name"].strip(), year)] += _money(row, "qualifying_income", "uk_mtd.csv")
    out = []
    for (name, year), total in sorted(income.items()):
        limit_key, when_key = phases[year]
        limit, when = to_money(rules[limit_key]), rules[when_key]
        required = total > limit
        if required:
            found.append(finding("MTD_ITSA_REQUIRED", WARN, f"{name}: qualifying income of £{fmt(total)} in {year} is above £{fmt(limit)}. "
                                 f"Making Tax Digital for Income Tax applies from {when}.", name, impact=total))
        out.append({"name": name, "basis_year": year, "qualifying_income": total, "threshold": limit,
                    "starts": when if required else "Not from this year's income"})
    return out


# ------------------------------------------------------------------ everything together
def _settings(src: Path) -> dict:
    out = {}
    for row in _rows(src, "uk_company.csv", ("setting", "value")):
        key = _key(row["setting"])
        if key not in SETTINGS:
            raise InputError(f"uk_company.csv row {row['_row']}: unknown setting {row['setting']!r}; use one of {', '.join(SETTINGS)}")
        out[key] = row["value"].strip()
    return out


def audit(src: Path, as_of: date) -> dict:
    found: list = []
    journal: list = []
    settings = _settings(src)
    purchases = _rows(src, "uk_purchases.csv", ("date", "supplier", "net_amount", "vat_amount"),
                      ("description", "category", "supplier_country", "goods", "reverse_charge_done", "supplier_vat_registered",
                       "end_user", "cis_status", "materials", "cis_deducted"))
    sales = _rows(src, "uk_sales.csv", ("date", "net_amount", "vat_amount"), ("treatment", "customer"))
    result = {"vat": None, "ct": corporation_tax([], settings, found, journal)}
    if sales or purchases:
        result["vat"] = vat(sales, purchases, settings, as_of, found, journal)
    result["ct"] = corporation_tax(_rows(src, "uk_ct.csv", ("ct_item", "amount"), ("date",)), settings, found, journal)
    result["dla"] = director_loans(_rows(src, "uk_dla.csv", ("date", "director", "amount"), ("interest_rate_pct",)), settings, as_of, found, journal)
    result["staff"] = staff_benefits(_rows(src, "uk_staff.csv", ("date", "benefit_type", "amount"),
                                           ("person", "heads", "miles", "rate_paid", "director", "vehicle")), found)
    result["payroll"] = payroll(_rows(src, "uk_payroll.csv", ("employee", "annual_salary"),
                                      ("age", "hourly_rate", "apprentice", "region", "tax_code", "tax_deducted", "employer_nic",
                                       "awe_weekly", "ssp_paid_weekly")), settings, found)
    result["cis"] = cis(purchases, found)
    result["mtd"] = mtd(_rows(src, "uk_mtd.csv", ("name", "trader_type", "basis_year", "qualifying_income")), found)
    debits = sum((x["debit"] or ZERO for x in journal), ZERO)
    if debits != sum((x["credit"] or ZERO for x in journal), ZERO):
        raise InputError("the draft entries do not balance")
    result["journal"] = journal
    result["found"] = sort_found(found)
    result["counts"] = summarize([f for f, _ in found])
    return result


SECTIONS = (
    ("vat_boxes", "VAT return boxes", "vat_boxes.csv", ("box", "meaning", "amount")),
    ("ct", "Corporation Tax computation", "ct_computation.csv", ("line", "amount")),
    ("dla", "Director's loan account", "dla_s455.csv", ("director", "owed_before_6_apr_2026", "owed_from_6_apr_2026", "s455_tax",
                                                       "repay_by", "peak_balance_2026_27", "benefit_in_kind", "class_1a_nic")),
    ("staff", "Staff benefits and mileage", "staff_benefits.csv", ("date", "benefit_type", "person", "amount", "taxable", "class_1a_nic", "note")),
    ("payroll", "Payroll for the year", "payroll_uk.csv", ("employee", "region", "annual_salary", "income_tax", "employer_nic", "ssp_weekly")),
    ("cis", "CIS deductions", "cis.csv", ("subcontractor", "status", "net", "materials", "labour", "rate_pct", "deduction", "pay_to_subcontractor")),
    ("mtd", "Making Tax Digital for Income Tax", "mtd_itsa.csv", ("name", "basis_year", "qualifying_income", "threshold", "starts")),
    ("journal", "Draft journal entries", "uk_draft_je.csv", ("je_id", "date", "account", "debit", "credit", "memo", "finding_code", "status")),
)
_MONEY_COLUMNS = {"amount", "debit", "credit", "owed_before_6_apr_2026", "owed_from_6_apr_2026", "s455_tax", "peak_balance_2026_27",
                  "benefit_in_kind", "class_1a_nic", "taxable", "annual_salary", "income_tax", "employer_nic", "ssp_weekly", "net",
                  "materials", "labour", "deduction", "pay_to_subcontractor", "qualifying_income", "threshold"}


def _cell(column: str, value):
    if column in _MONEY_COLUMNS and isinstance(value, Decimal):
        return fmt(value)
    return value.isoformat() if isinstance(value, date) else value


def _section(r: dict, key: str) -> list:
    if key == "vat_boxes":
        return r["vat"]["boxes"] if r["vat"] else []
    return r["ct"]["lines"] if key == "ct" else r[key]


def build_html(company: str, as_of: date, r: dict) -> str:
    out = [head(f"{company}: UK Tax Review", "UK Tax 2026/27", [("Company", company), ("As of", as_of.isoformat())]),
           register("uk_tax", 1, r["found"], r["counts"])]
    number = 2
    for key, title, _, columns in SECTIONS:
        rows = _section(r, key)
        if not rows:
            continue
        if key == "vat_boxes":
            title = f"{title}, {r['vat']['period_start']} to {r['vat']['period_end']} ({r['vat']['scheme']})"
        out.append(f"<h2>{number}. {_h(title)}</h2>" + table(
            [(c.replace("_", " ").title(), 1 if c in _MONEY_COLUMNS else 0) for c in columns],
            [[_cell(c, row[c]) for c in columns] for row in rows]))
        number += 1
    out.append(f'<p class="note">Amounts in pounds sterling. Rates and thresholds for {_h(master()["tax_year"])} from GOV.UK and '
               "legislation.gov.uk.</p>")
    out.append(tail(number, r["inputs"], r["run_at"]))
    return "".join(out)


def run_uk_tax(in_dir, out_dir, *, company: str, as_of, inputs: list | None = None) -> dict:
    src, dst = Path(in_dir), Path(out_dir)
    if not src.is_dir():
        raise InputError(f"--in: not a folder: {src}")
    if not str(company).strip():
        raise InputError("--company: give the company name")
    if not isinstance(as_of, date):
        as_of = _date(as_of, "as-of date")
    present = [n for n in INPUT_FILES if (src / n).is_file()]
    if not [n for n in present if n != "uk_company.csv"]:
        raise InputError(f"--in: none of {', '.join(INPUT_FILES[1:])} is in {src}")
    r = audit(src, as_of)
    r["inputs"] = inputs or [csv_record(src / n) for n in present]
    r["run_at"] = run_timestamp()
    write_csv(dst / "findings.csv", FINDING_OUT_FIELDS, finding_rows(r["found"]))
    for key, _, filename, columns in SECTIONS:
        write_csv(dst / filename, columns, _section(r, key))
    (dst / REPORT).write_text(build_html(str(company), as_of, r), encoding="utf-8")
    summary = {
        "company": str(company), "as_of": as_of, "counts": r["counts"],
        "vat_registered": bool(r["vat"] and r["vat"]["registered"]),
        "net_vat": r["vat"]["net_vat"] if r["vat"] else ZERO,
        "vat_scheme": r["vat"]["scheme"] if r["vat"] else "No VAT files",
        "corporation_tax": r["ct"]["tax"], "taxable_profit": r["ct"]["taxable_profit"],
        "s455_tax": sum((x["s455_tax"] for x in r["dla"]), ZERO),
        "total_dollar_exposure": sum((i or ZERO for f, i in r["found"] if f.severity != INFO), ZERO),
        "inputs": r["inputs"], "run_at_utc": r["run_at"],
    }
    write_json(dst / "summary.json", summary)
    summary["out"] = str(dst)
    return summary
