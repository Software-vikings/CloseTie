"""US tax checks for tax year 2026: economic nexus, sales and use tax on SaaS, Form 1099-NEC readiness,
a book-to-tax (Schedule M-1) preview, payroll caps and mileage.

Every rate, threshold and state rule is read from knowledge/01_us_federal_tax_2026.json and
knowledge/02_us_state_taxes_2026.json. City and county rates are never estimated: a state that has them is
reported as VERIFY_LOCAL_ZIP_RATE. Anything the input does not say (customer type, vendor entity type, an
account that mixes meals with entertainment) goes to a person.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from .cleanup_audit import Raw, _h, fmt, table
from .findings import BLOCK, INFO, WARN, summarize, write_json
from .money import q, to_decimal, to_money
from .provenance import csv_record, run_timestamp
from .tabular import InputError, parse_date, read_csv, write_csv
from .workpaper import FINDING_OUT_FIELDS, finding_rows, head, register, sort_found, tail
from .workpaper import finding as _finding

KNOWLEDGE = Path(__file__).parent / "knowledge"
REPORT = "us_tax_report.html"
ZERO = Decimal("0.00")
HUNDRED = Decimal(100)
TAX_YEAR = 2026
USE_TAX_ACCOUNT = "2235 Use Tax Payable"
INPUT_FILES = ("tax_sales.csv", "tax_vendor_payments.csv", "tax_expenses.csv", "tax_purchases.csv", "tax_payroll.csv", "tax_mileage.csv")

# Two states tax software at a rate other than the general one. Both rates are written in that state's note in
# 02_us_state_taxes_2026.json; a test checks the note still says so.
SPECIAL_SAAS_RATES = {("CT", "b2b"): Decimal("1.000"), ("MD", "b2b"): Decimal("3.000"), ("MD", "b2c"): Decimal("3.000")}

NEC_METHODS = {"check", "cheque", "ach", "zelle", "wire", "cash", "bank", "bank_transfer", "eft", "echeck"}
K_METHODS = {"card", "credit_card", "creditcard", "debit_card", "paypal", "stripe", "venmo_business", "amex", "visa", "mastercard"}
CORPORATIONS = {"c_corp", "s_corp", "ccorp", "scorp", "corporation", "corp", "inc"}
NON_CORPORATIONS = {"individual", "sole_proprietor", "sole_prop", "llc", "single_member_llc", "partnership", "llp", "trust", "estate"}

# Schedule M-1: (pattern on account, vendor and memo, deductible percent or None for "a person decides", reason)
M1_RULES = (
    (r"meals?\b.*\bentertain|entertain.*\bmeals?\b", None, "Mixes meals (50%) and entertainment (0%): split the account"),
    (r"\b(holiday|company|team|staff|office)\b.*\b(party|picnic|event|social)\b", 100, "Company-wide social event"),
    (r"\bentertain|\bsporting event|\bconcert|\bgolf\b|\btickets?\b", 0, "Client entertainment"),
    (r"\bfines?\b|\bpenalt|\bcitation", 0, "Government fines and penalties"),
    (r"\bpolitical|\blobby|\bcampaign contribution", 0, "Political and lobbying spend"),
    (r"\b(officer|key ?person|keyman)\b.*\blife insurance|life insurance.*\b(officer|key ?person)\b", 0, "Officer life insurance"),
    (r"\bgifts?\b", None, "Business gifts are capped at $25 per recipient: list the recipients"),
    (r"\bmeals?\b|\brestaurant|\bdining", 50, "Business meals"),
)
CAPITAL_WORDS = re.compile(r"equipment|computer|laptop|server|furniture|machin|vehicle|hardware|appliance|fixture|improvement|camera|printer", re.I)


@lru_cache(maxsize=None)
def federal() -> dict:
    return json.loads((KNOWLEDGE / "01_us_federal_tax_2026.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=None)
def states() -> dict:
    """State code -> record, for the 50 states and DC."""
    data = json.loads((KNOWLEDGE / "02_us_state_taxes_2026.json").read_text(encoding="utf-8"))
    records = data if isinstance(data, list) else max((v for v in data.values() if isinstance(v, list)), key=len)
    return {r["state_code"]: r for r in records}


def state_code(text: str) -> str | None:
    """A two-letter code from a code or a full state name; None when it is neither."""
    t = str(text or "").strip()
    if t.upper() in states():
        return t.upper()
    names = {r["state_name"].lower(): code for code, r in states().items()}
    return names.get(t.lower())


@dataclass(frozen=True)
class Taxability:
    state: str
    customer_type: str
    taxable: bool | None          # None: a person has to decide
    base_pct: Decimal             # share of the price that is taxed
    state_rate_pct: Decimal
    verify_local_rate: bool
    rule: str
    note: str

    def tax_on(self, amount: Decimal) -> Decimal:
        """State-level tax only; local tax is never estimated."""
        if not self.taxable:
            return ZERO
        return q(amount * self.base_pct / HUNDRED * self.state_rate_pct / HUNDRED)


def saas_taxability(state: str, customer_type: str = "", on: date | None = None) -> Taxability:
    """How `state` taxes SaaS sold to a b2b or b2c customer on a date."""
    code = state_code(state)
    if code is None:
        raise InputError(f"unknown state {state!r}")
    record = states()[code]
    rule = record["saas_b2b_taxability_2026"]
    who = str(customer_type or "").strip().lower()
    if who not in ("", "b2b", "b2c"):
        raise InputError(f"customer type must be b2b or b2c, not {customer_type!r}")
    on = on or date(TAX_YEAR, 12, 31)
    new_law = on >= date(2027, 1, 1) and "2027-01-01" in record.get("upcoming_2027_change_alert", "") and "tax" in record["upcoming_2027_change_alert"].lower()
    base = HUNDRED
    if rule == "TAXABLE" or (rule in ("EXEMPT_UNTIL_2027_01_01", "EXEMPT_STATE_LOCAL_VARIES") and new_law):
        taxable = True
    elif rule == "TAXABLE_80_PCT":
        taxable, base = True, Decimal(80)
    elif rule == "TAXABLE_B2B_ONLY":
        taxable = None if not who else who == "b2b"
    elif rule == "EXEMPT_B2B_ONLY":
        taxable = None if not who else who == "b2c"
    elif rule == "EXEMPT_STATE_LOCAL_VARIES":
        taxable = None                                 # exempt at state level; some cities tax it
    elif rule in ("EXEMPT", "EXEMPT_UNTIL_2027_01_01", "NO_STATE_SALES_TAX"):
        taxable = False
    else:
        taxable = None
    rate = to_decimal(record["state_sales_tax_rate_pct"])
    if (code, "b2b") in SPECIAL_SAAS_RATES:
        if not who and SPECIAL_SAAS_RATES[(code, "b2b")] != SPECIAL_SAAS_RATES.get((code, "b2c"), rate):
            taxable = None
        rate = SPECIAL_SAAS_RATES.get((code, who), rate)
    return Taxability(code, who, taxable, base, rate, bool(record["has_local_sales_tax"]), rule, record.get("gross_receipts_and_notes", ""))


def finding(code: str, severity: str, message: str, ref: str = "", row: int | None = None, impact: Decimal = ZERO):
    return _finding(code, severity, message, ref, row, impact)


# ------------------------------------------------------------------ reading the input
def _rows(src: Path, name: str, required: tuple, optional: tuple = ()) -> list[dict]:
    path = src / name
    return read_csv(path, required, optional) if path.is_file() else []


def _money(row: dict, column: str, fname: str) -> Decimal:
    try:
        return to_money(row.get(column) or "0")
    except ValueError as exc:
        raise InputError(f"{fname} row {row['_row']}: {column}: {exc}") from None


def _date(row: dict, fname: str) -> date:
    try:
        return parse_date(row["date"])
    except (ValueError, InputError) as exc:
        raise InputError(f"{fname} row {row['_row']}: date: {exc}") from None


def _key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(text or "").strip().lower()).strip("_")


def _year_before(day: date) -> date:
    """The first day of the twelve months that end on `day`."""
    try:
        return day.replace(year=day.year - 1) + timedelta(days=1)
    except ValueError:                                  # 29 February
        return date(day.year - 1, 3, 1)


# ------------------------------------------------------------------ 1. economic nexus
def nexus(sales: list, as_of: date, found: list) -> list[dict]:
    """sales: (date, state code, amount, item type). Each state is tested over the trailing twelve months, this
    calendar year and last calendar year, because states differ on which they measure; any one of them counts."""
    windows = (("trailing 12 months", _year_before(as_of), as_of),
               (f"calendar year {as_of.year}", date(as_of.year, 1, 1), as_of),
               (f"calendar year {as_of.year - 1}", date(as_of.year - 1, 1, 1), date(as_of.year - 1, 12, 31)))
    by_state: dict[str, list] = defaultdict(list)
    for day, code, amount, item in sales:
        by_state[code].append((day, amount, item))
    out = []
    for code in sorted(by_state):
        record = states()[code]
        operator = record["economic_nexus_operator"]
        limit = None if record["economic_nexus_sales_usd"] is None else to_money(record["economic_nexus_sales_usd"])
        count_limit = record["economic_nexus_transactions"]
        measured = []
        for label, start, end in windows:
            picked = [a for d, a, _ in by_state[code] if start <= d <= end]
            measured.append((label, sum(picked, ZERO), len(picked)))
        status, best = "BELOW", measured[0]
        if operator == "NONE" or limit is None:
            status = "NO_STATE_SALES_TAX"
        else:
            def reached(total, count, share):
                by_sales = total >= limit * share
                by_count = count_limit is not None and Decimal(count) >= Decimal(count_limit) * share
                if operator == "OR":
                    return by_sales or by_count
                if operator == "AND":
                    return by_sales and by_count
                return by_sales

            for share, label in ((Decimal(1), "EXCEEDED"), (Decimal("0.8"), "APPROACHING")):
                hit = next((m for m in measured if reached(m[1], m[2], share)), None)
                if hit:
                    status, best = label, hit
                    break
        need = "" if limit is None else f"${fmt(limit)}" + (
            "" if count_limit is None else f" {'or' if operator == 'OR' else 'and'} {count_limit} transactions")
        out.append({"state": code, "state_name": record["state_name"], "window": best[0], "sales": best[1], "transactions": best[2],
                    "threshold": need, "status": status})
        seen = f"{record['state_name']}: ${fmt(best[1])} in {best[2]} sale(s), {best[0]}; threshold {need}."
        if status == "EXCEEDED":
            found.append(finding("NEXUS_EXCEEDED", BLOCK, f"{seen} The economic nexus threshold is reached: check registration and collection.",
                                 code, impact=best[1]))
        elif status == "APPROACHING":
            found.append(finding("NEXUS_APPROACHING_80PCT", WARN, f"{seen} At least 80% of the threshold.", code, impact=best[1]))
        change = record.get("upcoming_2027_change_alert", "")
        if "saas" in change.lower():
            saas = sum((a for d, a, item in by_state[code] if item == "saas" and d >= windows[0][1]), ZERO)
            found.append(finding("UPCOMING_2027_SAAS_TAX", WARN if saas else INFO,
                                 f"{record['state_name']}: {change}. SaaS sales in the last 12 months: ${fmt(saas)}.", code, impact=saas))
    return out


# ------------------------------------------------------------------ 2. sales and use tax
def sales_tax(rows: list, found: list) -> list[dict]:
    """State-level tax expected on SaaS sales, beside what was collected."""
    totals: dict[tuple, list] = defaultdict(lambda: [ZERO, ZERO, ZERO, 0])
    for day, code, amount, item, who, collected in rows:
        if item != "saas":
            continue
        t = saas_taxability(code, who, day)
        group = totals[(code, who, t.taxable)]
        group[0] += amount
        group[1] += t.tax_on(amount)
        group[2] += collected
        group[3] += 1
    out = []
    for (code, who, taxable), (amount, expected, collected, count) in sorted(totals.items(), key=lambda x: (x[0][0], x[0][1], str(x[0][2]))):
        t = saas_taxability(code, who)
        record = states()[code]
        answer = "Review" if taxable is None else "Taxable" if taxable else "Exempt"
        out.append({"state": code, "customer_type": who or "not given", "sales": amount, "lines": count, "taxable": answer,
                    "taxable_base_pct": t.base_pct, "state_rate_pct": t.state_rate_pct, "expected_state_tax": expected,
                    "tax_collected": collected, "local_rate": "VERIFY_LOCAL_ZIP_RATE" if t.verify_local_rate else "statewide"})
        name = record["state_name"]
        if taxable is None:
            found.append(finding("SAAS_TAXABILITY_REVIEW", WARN,
                                 f"{name}: whether these SaaS sales are taxable depends on the customer type or the city (rule {t.rule}). "
                                 f"${fmt(amount)} to check.", code, impact=amount))
        elif taxable and collected < expected:
            found.append(finding("SALES_TAX_UNDER_COLLECTED", WARN,
                                 f"{name}: ${fmt(amount)} of taxable SaaS sales ({who or 'all customers'}) carries ${fmt(expected)} state tax; "
                                 f"${fmt(collected)} was collected.", code, impact=expected - collected))
        if taxable and t.verify_local_rate:
            found.append(finding("VERIFY_LOCAL_ZIP_RATE", INFO,
                                 f"{name} has local sales tax on top of the {t.state_rate_pct}% state rate: look up each ship-to ZIP.", code))
    return out


def use_tax(rows: list, found: list) -> list[dict]:
    """Untaxed purchases from another state. Drafts the state-level accrual, balanced; local tax is not estimated."""
    lines, n = [], 0
    for row in rows:
        day, amount, paid = _date(row, "tax_purchases.csv"), _money(row, "amount", "tax_purchases.csv"), _money(row, "tax_paid", "tax_purchases.csv")
        home = state_code(row["ship_to_state"])
        ref = row["vendor"]
        if home is None:
            found.append(finding("UNKNOWN_STATE", WARN, f"Purchase from {ref}: ship-to state {row['ship_to_state']!r} is not a US state.",
                                 ref, row["_row"], amount))
            continue
        vendor_state = state_code(row["vendor_state"])
        if paid != 0 or amount <= 0 or vendor_state == home:
            continue
        record = states()[home]
        rate = to_decimal(record["state_sales_tax_rate_pct"])
        item = _key(row["item_type"])
        base = HUNDRED
        if item == "saas":
            t = saas_taxability(home, "b2b", day)
            if t.taxable is None:
                found.append(finding("USE_TAX_REVIEW", WARN, f"Untaxed SaaS from {ref}: {record['state_name']} depends on the city "
                                     f"(rule {t.rule}).", ref, row["_row"], amount))
                continue
            if not t.taxable:
                continue
            rate, base = t.state_rate_pct, t.base_pct
        elif item not in ("goods", "tangible", "equipment", "supplies", "hardware"):
            found.append(finding("USE_TAX_REVIEW", WARN, f"Untaxed purchase from {ref}: say whether it is goods or SaaS before accruing use tax.",
                                 ref, row["_row"], amount))
            continue
        tax = q(amount * base / HUNDRED * rate / HUNDRED)
        if not tax:
            continue
        n += 1
        entry = f"UT-{n:02d}"
        memo = f"Use tax on {ref}, {day.isoformat()}: {record['state_code']} state rate {rate}%"
        debit = row["account"] or "Use Tax Expense"
        for account, dr, cr in ((debit, tax, ZERO), (USE_TAX_ACCOUNT, ZERO, tax)):
            lines.append({"je_id": entry, "date": day, "account": account, "debit": dr or "", "credit": cr or "", "memo": memo,
                          "finding_code": "USE_TAX_ACCRUAL", "status": "DRAFT - REQUIRES REVIEWER APPROVAL"})
        local = " Local use tax may also apply: VERIFY_LOCAL_ZIP_RATE." if record["has_local_sales_tax"] else ""
        found.append(finding("USE_TAX_ACCRUAL", WARN, f"${fmt(amount)} bought from {ref} with no sales tax: accrue ${fmt(tax)} to "
                             f"{USE_TAX_ACCOUNT}.{local}", ref, row["_row"], tax))
    debits = sum((x["debit"] or ZERO for x in lines), ZERO)
    credits = sum((x["credit"] or ZERO for x in lines), ZERO)
    if debits != credits:
        raise InputError(f"use tax draft does not balance ({debits} / {credits})")
    return lines


# ------------------------------------------------------------------ 3. Form 1099-NEC
def form_1099(rows: list, found: list) -> list[dict]:
    threshold = to_money(federal()["information_returns_2026"]["form_1099_nec_threshold_usd"])
    vendors: dict[str, dict] = {}
    for row in rows:
        day, amount = _date(row, "tax_vendor_payments.csv"), _money(row, "amount", "tax_vendor_payments.csv")
        if day.year != TAX_YEAR:
            continue
        name = row["vendor"].strip()
        v = vendors.setdefault(name.lower(), {"vendor": name, "reportable": ZERO, "card_or_app": ZERO, "other_method": ZERO,
                                              "entities": set(), "categories": set(), "row": row["_row"]})
        method, category = _key(row["method"]), _key(row["category"])
        v["entities"].add(_key(row["entity_type"]))
        v["categories"].add(category)
        if category in ("goods", "merchandise", "inventory", "product", "supplies"):
            continue
        if method in NEC_METHODS:
            v["reportable"] += amount
        elif method in K_METHODS:
            v["card_or_app"] += amount
        else:
            v["other_method"] += amount
    out = []
    for key in sorted(vendors):
        v = vendors[key]
        entities = v["entities"] - {""}
        attorney = bool(v["categories"] & {"attorney", "legal", "legal_fees", "law_firm"}) or bool(re.search(r"\blaw\b|attorney|\besq\b", v["vendor"], re.I))
        rent = "rent" in v["categories"]
        entity = next(iter(entities)) if len(entities) == 1 else ""
        total, status = v["reportable"], "BELOW_THRESHOLD"
        exempt = entity in CORPORATIONS and not attorney and "medical" not in v["categories"]
        if exempt:
            status = "EXEMPT_CORPORATION"
        elif total + v["other_method"] >= threshold:
            if v["other_method"]:
                status = "REVIEW_PAYMENT_METHOD"
                found.append(finding("1099_REVIEW", WARN, f"{v['vendor']}: ${fmt(v['other_method'])} has no recognised payment method; "
                                     "say how it was paid before deciding.", v["vendor"], v["row"], v["other_method"]))
            elif entity not in NON_CORPORATIONS and not attorney:
                status = "REVIEW_ENTITY_TYPE"
                found.append(finding("1099_REVIEW", WARN, f"{v['vendor']}: paid ${fmt(total)} by check or bank transfer, but the entity "
                                     "type is missing or unclear. Get a Form W-9.", v["vendor"], v["row"], total))
            elif rent:
                status = "REVIEW_1099_MISC"
                found.append(finding("1099_MISC_REVIEW", WARN, f"{v['vendor']}: rent of ${fmt(total)} is reported on Form 1099-MISC, "
                                     "not 1099-NEC.", v["vendor"], v["row"], total))
            else:
                status = "1099_NEC_REQUIRED"
                found.append(finding("1099_NEC_REQUIRED", WARN, f"{v['vendor']}: ${fmt(total)} paid by check or bank transfer in {TAX_YEAR}, "
                                     f"at or above ${fmt(threshold)}. Collect a Form W-9 and prepare Form 1099-NEC.", v["vendor"], v["row"], total))
        elif attorney and total:
            status = "ATTORNEY_BELOW_THRESHOLD"
            found.append(finding("1099_ATTORNEY_PAYMENT", INFO, f"{v['vendor']}: attorney fees of ${fmt(total)}, below ${fmt(threshold)}. "
                                 "Attorneys are not exempt as corporations; watch the total.", v["vendor"], v["row"], total))
        out.append({"vendor": v["vendor"], "entity_type": ", ".join(sorted(entities)) or "not given", "reportable": total,
                    "card_or_app_excluded": v["card_or_app"], "status": status})
    return out


# ------------------------------------------------------------------ 4. book to tax
def m1_percent(account: str, vendor: str = "", memo: str = "") -> tuple[int | None, str]:
    """Deductible percent of an expense and why; None when a person has to decide."""
    text = f"{account} {vendor} {memo}".lower()
    for pattern, percent, reason in M1_RULES:
        if re.search(pattern, text):
            return percent, reason
    return 100, "Ordinary business expense"


def schedule_m1(rows: list, found: list) -> list[dict]:
    limits = federal()["deductibility_and_capitalization_2026"]
    safe_harbor = to_money(limits["de_minimis_safe_harbor_no_afs_usd"])
    groups: dict[tuple, list] = defaultdict(lambda: [ZERO, ZERO, ZERO])
    for row in rows:
        day, amount = _date(row, "tax_expenses.csv"), _money(row, "amount", "tax_expenses.csv")
        if day.year != TAX_YEAR:
            continue
        percent, reason = m1_percent(row["account"], row["vendor"], row["memo"])
        group = groups[(row["account"], "review" if percent is None else str(percent), reason)]
        group[0] += amount
        ref = row["vendor"] or row["account"]
        if percent is None:
            found.append(finding("M1_REVIEW", WARN, f"{row['account']} ${fmt(amount)} ({ref}): {reason}.", ref, row["_row"], amount))
            continue
        deductible = q(amount * percent / HUNDRED)
        group[1] += deductible
        group[2] += amount - deductible
        if percent == 0:
            found.append(finding("M1_NON_DEDUCTIBLE", WARN, f"{row['account']} ${fmt(amount)} ({ref}): {reason} is not deductible.",
                                 ref, row["_row"], amount))
        elif percent == 100 and amount >= safe_harbor and CAPITAL_WORDS.search(f"{row['account']} {row['memo']}"):
            found.append(finding("CAPEX_REVIEW", WARN, f"{row['account']} ${fmt(amount)} ({ref}) is at or above the ${fmt(safe_harbor)} "
                                 f"de minimis safe harbor: capitalize it, then consider Section 179 (limit "
                                 f"${fmt(to_money(limits['section_179_max_deduction_2026_usd']))}) or {limits['bonus_depreciation_2026_pct'].split('.')[0]}% "
                                 "bonus depreciation.", ref, row["_row"], amount))
    return [{"account": account, "deductible_pct": pct, "reason": reason, "book_expense": v[0], "tax_deductible": v[1] if pct != "review" else "",
             "m1_add_back": v[2] if pct != "review" else ""} for (account, pct, reason), v in sorted(groups.items())]


# ------------------------------------------------------------------ 5. payroll caps and mileage
def payroll_caps(rows: list, found: list) -> list[dict]:
    p = federal()["payroll_taxes"]
    base, rate = to_money(p["oasdi_wage_base_2026_usd"]), to_decimal(p["oasdi_social_security_employee_pct"])
    top = to_money(p["oasdi_max_tax_each_2026_usd"])
    futa_base, futa_rate = to_money(p["futa_wage_base_usd"]), to_decimal(p["futa_effective_rate_pct"])
    tolerance = Decimal("1.00")                        # pay-run rounding
    out = []
    for row in rows:
        name = row["employee"]
        wages = _money(row, "wages", "tax_payroll.csv")
        withheld = _money(row, "ss_withheld", "tax_payroll.csv")
        expected = q(min(wages, base) * rate / HUNDRED)
        status = "OK"
        if withheld > top:
            status = "OVER_CAP"
            found.append(finding("OASDI_OVER_CAP", BLOCK, f"{name}: ${fmt(withheld)} Social Security withheld; the 2026 maximum is ${fmt(top)} "
                                 f"(wage base ${fmt(base)}).", name, row["_row"], withheld - top))
        elif abs(withheld - expected) > tolerance:
            status = "MISMATCH"
            found.append(finding("OASDI_MISMATCH", WARN, f"{name}: ${fmt(withheld)} withheld on ${fmt(wages)} of wages; "
                                 f"{rate}% of the capped wages is ${fmt(expected)}.", name, row["_row"], abs(withheld - expected)))
        futa_expected = q(min(wages, futa_base) * futa_rate / HUNDRED)
        futa = None
        if row["futa_tax"]:
            futa = _money(row, "futa_tax", "tax_payroll.csv")
            if abs(futa - futa_expected) > tolerance:
                status = "FUTA_MISMATCH" if status == "OK" else status
                found.append(finding("FUTA_MISMATCH", WARN, f"{name}: FUTA ${fmt(futa)}; {futa_rate}% of the first ${fmt(futa_base)} is "
                                     f"${fmt(futa_expected)} (a credit-reduction state pays more).", name, row["_row"], abs(futa - futa_expected)))
        out.append({"employee": name, "wages": wages, "ss_withheld": withheld, "ss_expected": expected,
                    "futa_tax": "" if futa is None else futa, "futa_expected": futa_expected, "status": status})
    return out


def mileage_rate(day: date) -> Decimal | None:
    """The 2026 business rate on a date (it changed on 1 July); None outside 2026."""
    if day.year != TAX_YEAR:
        return None
    limits = federal()["deductibility_and_capitalization_2026"]
    return to_decimal(limits["business_mileage_rate_h1_2026_usd" if day.month <= 6 else "business_mileage_rate_h2_2026_usd"])


def mileage(rows: list, found: list) -> list[dict]:
    out = []
    for row in rows:
        day = _date(row, "tax_mileage.csv")
        try:
            miles = to_decimal(row["miles"])
            paid = to_decimal(row["rate"])
        except ValueError as exc:
            raise InputError(f"tax_mileage.csv row {row['_row']}: {exc}") from None
        rate = mileage_rate(day)
        who = row["traveler"] or day.isoformat()
        if rate is None:
            found.append(finding("MILEAGE_REVIEW", WARN, f"{who}: {day.isoformat()} is outside {TAX_YEAR}; no rate applied.", who, row["_row"]))
            continue
        allowed, reimbursed = q(miles * rate), q(miles * paid)
        if paid > rate:
            found.append(finding("MILEAGE_OVER_RATE", WARN, f"{who}: {miles} miles on {day.isoformat()} paid at ${paid}; the rate then was "
                                 f"${rate}. ${fmt(reimbursed - allowed)} is taxable pay.", who, row["_row"], reimbursed - allowed))
        out.append({"date": day, "traveler": row["traveler"], "miles": miles, "rate_paid": paid, "irs_rate": rate,
                    "reimbursed": reimbursed, "tax_free_limit": allowed})
    return out


# ------------------------------------------------------------------ everything together
def audit(src: Path, as_of: date) -> dict:
    found: list = []
    sales = []
    for row in _rows(src, "tax_sales.csv", ("date", "state", "amount"), ("item_type", "customer_type", "tax_collected")):
        day, amount = _date(row, "tax_sales.csv"), _money(row, "amount", "tax_sales.csv")
        code = state_code(row["state"])
        if code is None:
            found.append(finding("UNKNOWN_STATE", WARN, f"Sale of ${fmt(amount)}: {row['state']!r} is not a US state, so it is in no state total.",
                                 row["state"], row["_row"], amount))
            continue
        who = _key(row["customer_type"])
        if who not in ("", "b2b", "b2c"):
            raise InputError(f"tax_sales.csv row {row['_row']}: customer_type must be b2b or b2c")
        sales.append((day, code, amount, _key(row["item_type"]), who, _money(row, "tax_collected", "tax_sales.csv")))
    past = [s for s in sales if s[0] <= as_of]
    result = {
        "nexus": nexus([s[:4] for s in past], as_of, found),
        "sales_tax": sales_tax([s for s in past if s[0] >= _year_before(as_of)], found),
        "use_tax": use_tax(_rows(src, "tax_purchases.csv", ("date", "vendor", "ship_to_state", "amount", "tax_paid"),
                                 ("vendor_state", "item_type", "account")), found),
        "form_1099": form_1099(_rows(src, "tax_vendor_payments.csv", ("date", "vendor", "amount", "method"), ("entity_type", "category")), found),
        "m1": schedule_m1(_rows(src, "tax_expenses.csv", ("date", "account", "amount"), ("vendor", "memo")), found),
        "payroll": payroll_caps(_rows(src, "tax_payroll.csv", ("employee", "wages", "ss_withheld"), ("futa_tax",)), found),
        "mileage": mileage(_rows(src, "tax_mileage.csv", ("date", "miles", "rate"), ("traveler",)), found),
    }
    result["found"] = sort_found(found)
    result["counts"] = summarize([f for f, _ in found])
    return result


SECTIONS = (
    ("nexus", "Economic nexus by ship-to state", "nexus.csv",
     ("state", "state_name", "window", "sales", "transactions", "threshold", "status")),
    ("sales_tax", "SaaS sales tax, last 12 months", "sales_tax.csv",
     ("state", "customer_type", "sales", "lines", "taxable", "taxable_base_pct", "state_rate_pct", "expected_state_tax", "tax_collected", "local_rate")),
    ("use_tax", "Draft use tax accrual", "use_tax_je.csv", ("je_id", "date", "account", "debit", "credit", "memo", "finding_code", "status")),
    ("form_1099", "Form 1099-NEC readiness", "form_1099.csv", ("vendor", "entity_type", "reportable", "card_or_app_excluded", "status")),
    ("m1", "Schedule M-1 preview", "m1_preview.csv", ("account", "deductible_pct", "reason", "book_expense", "tax_deductible", "m1_add_back")),
    ("payroll", "Social Security and FUTA caps", "payroll_caps.csv",
     ("employee", "wages", "ss_withheld", "ss_expected", "futa_tax", "futa_expected", "status")),
    ("mileage", "Mileage reimbursement", "mileage.csv", ("date", "traveler", "miles", "rate_paid", "irs_rate", "reimbursed", "tax_free_limit")),
)
_MONEY_COLUMNS = {"sales", "expected_state_tax", "tax_collected", "debit", "credit", "reportable", "card_or_app_excluded", "book_expense",
                  "tax_deductible", "m1_add_back", "wages", "ss_withheld", "ss_expected", "futa_tax", "futa_expected", "reimbursed",
                  "tax_free_limit"}


def _cell(column: str, value):
    if column in _MONEY_COLUMNS:
        return "" if value == "" else fmt(value)
    return Raw(_h(value.isoformat())) if isinstance(value, date) else value


def build_html(company: str, as_of: date, r: dict) -> str:
    out = [head("US Tax & Nexus Review (2026)", "CloseTie workpaper · US tax",
                [("Client", company), ("As of", as_of.isoformat()), ("Blocking", str(r["counts"]["block"])), ("Warnings", str(r["counts"]["warn"]))]),
           register("tax", 1, r["found"], r["counts"])]
    number = 2
    for key, title, _, columns in SECTIONS:
        if not r[key]:
            continue
        out.append(f"<h2>{number}. {_h(title)}</h2>" + table(
            [(c.replace("_", " ").title(), 1 if c in _MONEY_COLUMNS else 0) for c in columns],
            [[_cell(c, row[c]) for c in columns] for row in r[key]]))
        number += 1
    sources = ", ".join(federal()["sources"])
    out.append(f'<p class="note">Tax year {TAX_YEAR}. Federal rates and thresholds: {_h(sources)}. Sales tax shown is state-level; '
               "local rates are looked up by ZIP.</p>")
    out.append(tail(number, r["inputs"], r["run_at"]))
    return "".join(out)


def run_us_tax(in_dir, out_dir, *, company: str, as_of, inputs: list | None = None) -> dict:
    src, dst = Path(in_dir), Path(out_dir)
    if not src.is_dir():
        raise InputError(f"--in: not a folder: {src}")
    if not str(company).strip():
        raise InputError("--company: give the company name")
    if not isinstance(as_of, date):
        try:
            as_of = parse_date(as_of)
        except ValueError as exc:
            raise InputError(f"as-of date: {exc}") from None
    present = [n for n in INPUT_FILES if (src / n).is_file()]
    if not present:
        raise InputError(f"--in: none of {', '.join(INPUT_FILES)} is in {src}")
    r = audit(src, as_of)
    r["inputs"] = inputs or [csv_record(src / n) for n in present]
    r["run_at"] = run_timestamp()
    write_csv(dst / "findings.csv", FINDING_OUT_FIELDS, finding_rows(r["found"]))
    for key, _, filename, columns in SECTIONS:
        write_csv(dst / filename, columns, r[key])
    (dst / REPORT).write_text(build_html(str(company), as_of, r), encoding="utf-8")
    summary = {
        "company": str(company), "as_of": as_of, "counts": r["counts"],
        "states_sold_to": len(r["nexus"]), "nexus_exceeded": [x["state"] for x in r["nexus"] if x["status"] == "EXCEEDED"],
        "nexus_approaching": [x["state"] for x in r["nexus"] if x["status"] == "APPROACHING"],
        "vendors_needing_1099": sum(x["status"] == "1099_NEC_REQUIRED" for x in r["form_1099"]),
        "m1_add_back": sum((x["m1_add_back"] or ZERO for x in r["m1"]), ZERO),
        "use_tax_accrual": sum((x["credit"] or ZERO for x in r["use_tax"]), ZERO),
        "total_dollar_exposure": sum((i or ZERO for f, i in r["found"] if f.severity != INFO), ZERO),
        "inputs": r["inputs"], "run_at_utc": r["run_at"],
    }
    write_json(dst / "summary.json", summary)
    summary["out"] = str(dst)
    return summary
