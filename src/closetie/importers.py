"""Turn real exports (.xlsx, CSV, pasted cells) into the canonical CSVs the checks read.

Standard library only. Nothing is guessed: a column, date or amount that can be read two ways stops with an InputError.
Row numbers are preserved, so a finding's row number points at the row in the user's own file.
"""
from __future__ import annotations

import csv
import io
import re
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Context, Decimal, InvalidOperation
from pathlib import Path

from .money import to_money
from .tabular import InputError, norm_header, parse_date, write_csv

MAX_XLSX_UNCOMPRESSED = 120 * 1024 * 1024
MAX_ROWS = 200_000
MAX_COLS = 200
HEADER_SCAN_ROWS = 40
_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_DATE_FMT_IDS = set(range(14, 23)) | {27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 45, 46, 47, 50, 51, 52, 53, 54, 55, 56, 57, 58}


# ------------------------------------------------------------------ reading files
def excel_serial_to_date(serial: Decimal, date1904: bool = False) -> date:
    """Excel serial day number to a date. The 1900 system counts a 29 February 1900 that never existed."""
    days = int(serial)
    if days < 0 or days > 2958465:
        raise InputError(f"not an Excel date serial: {serial}")
    if date1904:
        return date(1904, 1, 1) + timedelta(days=days)
    if days == 60:
        raise InputError("Excel serial 60 is 29 February 1900, which does not exist")
    if days == 0:
        raise InputError("Excel serial 0 is not a date")
    return (date(1899, 12, 31) if days < 60 else date(1899, 12, 30)) + timedelta(days=days)


def _xml(archive: zipfile.ZipFile, name: str):
    try:
        data = archive.read(name)
    except KeyError:
        return None
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise InputError("this workbook contains an XML DOCTYPE or ENTITY and was refused")
    try:
        return ET.fromstring(data)
    except ET.ParseError:
        raise InputError(f"this workbook is damaged ({name})") from None


def _number_text(raw: str) -> str:
    """Excel keeps 15 significant digits; round there so 0.1+0.2 noise does not look like a third decimal."""
    try:
        value = Context(prec=15).create_decimal(raw)
    except InvalidOperation:
        return raw
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _date_styles(archive) -> set[int]:
    root = _xml(archive, "xl/styles.xml")
    if root is None:
        return set()
    custom = set()
    for fmt in root.iter(f"{_MAIN}numFmt"):
        code = re.sub(r'"[^"]*"|\[[^\]]*\]|\\.', "", fmt.get("formatCode", "")).lower()
        if re.search(r"[dy]", code):
            custom.add(int(fmt.get("numFmtId", "0")))
    xfs = root.find(f"{_MAIN}cellXfs")
    if xfs is None:
        return set()
    return {i for i, xf in enumerate(xfs) if int(xf.get("numFmtId", "0")) in _DATE_FMT_IDS | custom}


def _col_index(ref: str) -> int:
    n = 0
    for ch in ref:
        if not ch.isalpha():
            break
        n = n * 26 + ord(ch.upper()) - 64
    return n - 1


def read_xlsx(data: bytes) -> list[tuple[str, list[list[str]]]]:
    """[(sheet name, rows of text)] in workbook order. Formulas give their saved values."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise InputError("not a valid .xlsx workbook (old .xls files must be saved as .xlsx first)") from None
    with archive:
        if sum(i.file_size for i in archive.infolist()) > MAX_XLSX_UNCOMPRESSED:
            raise InputError("this workbook is too large once unpacked")
        book, rels = _xml(archive, "xl/workbook.xml"), _xml(archive, "xl/_rels/workbook.xml.rels")
        if book is None or rels is None:
            raise InputError("not a valid .xlsx workbook")
        targets = {r.get("Id"): r.get("Target", "") for r in rels}
        pr = book.find(f"{_MAIN}workbookPr")
        date1904 = pr is not None and pr.get("date1904", "").lower() in ("1", "true")
        shared_root = _xml(archive, "xl/sharedStrings.xml")
        shared = []
        if shared_root is not None:
            for si in shared_root.findall(f"{_MAIN}si"):
                texts = si.findall(f"{_MAIN}t") + si.findall(f"{_MAIN}r/{_MAIN}t")
                shared.append("".join(t.text or "" for t in texts))
        date_styles = _date_styles(archive)
        sheets = []
        for sheet in book.iter(f"{_MAIN}sheet"):
            target = targets.get(sheet.get(_REL_ID), "").lstrip("/")
            root = _xml(archive, target if target.startswith("xl/") else f"xl/{target}")
            if root is None:
                continue
            rows: list[list[str]] = []
            for row in root.iter(f"{_MAIN}row"):
                number = int(row.get("r") or len(rows) + 1)
                if number > MAX_ROWS:
                    raise InputError(f"sheet has more than {MAX_ROWS:,} rows")
                while len(rows) < number - 1:
                    rows.append([])
                cells: list[str] = []
                for c in row.findall(f"{_MAIN}c"):
                    i = _col_index(c.get("r", "")) if c.get("r") else len(cells)
                    if i >= MAX_COLS:
                        continue
                    kind, v = c.get("t", "n"), c.find(f"{_MAIN}v")
                    value = v.text if v is not None and v.text is not None else ""
                    if kind == "s" and value:
                        value = shared[int(value)]
                    elif kind == "inlineStr":
                        value = "".join(t.text or "" for t in c.iter(f"{_MAIN}t"))
                    elif kind == "e":
                        raise InputError(f"cell {c.get('r')} holds a spreadsheet error {value}; fix it in the file first")
                    elif kind == "b":
                        value = "TRUE" if value == "1" else "FALSE"
                    elif kind == "n" and value:
                        if int(c.get("s", "0")) in date_styles:
                            value = excel_serial_to_date(Decimal(value), date1904).isoformat()
                        else:
                            value = _number_text(value)
                    elif not value and c.find(f"{_MAIN}f") is not None:
                        raise InputError(f"cell {c.get('r')} is a formula with no saved value; open and save the file in Excel first")
                    cells.extend([""] * (i - len(cells)))
                    cells.append(value.strip())
                rows.append(cells)
            sheets.append((sheet.get("name", "Sheet"), rows))
    return sheets


def decode_text(data: bytes) -> str:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            return data.decode("cp1252")
        except UnicodeDecodeError:
            raise InputError("cannot read the file's text encoding; save it as CSV UTF-8") from None


def read_delimited(text: str) -> list[list[str]]:
    """CSV text, or tab-separated cells pasted from Excel or Google Sheets."""
    delimiter = "\t" if "\t" in text[:20000] else ","
    try:
        rows = [[c.strip() for c in r] for r in csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)]
    except csv.Error as exc:
        raise InputError(f"cannot read the rows: {exc}") from None
    if len(rows) > MAX_ROWS:
        raise InputError(f"more than {MAX_ROWS:,} rows")
    return rows


@dataclass
class Source:
    name: str
    sheets: list          # [(sheet name, rows)]
    is_xlsx: bool = False
    date1904: bool = False

    def rows(self, sheet: str | None = None) -> list[list[str]]:
        if sheet:
            for name, rows in self.sheets:
                if name == sheet:
                    return rows
            raise InputError(f"{self.name}: no worksheet named {sheet!r}")
        return next((rows for _, rows in self.sheets if any(any(r) for r in rows)), [])


def load_source(name: str, data: bytes) -> Source:
    if not data.strip():
        raise InputError(f"{name}: file is empty")
    if data[:4] == b"PK\x03\x04" or name.lower().endswith(".xlsx"):
        return Source(name, read_xlsx(data), is_xlsx=True)
    if name.lower().endswith(".xls"):
        raise InputError(f"{name}: old .xls format; save it as .xlsx or CSV first")
    return Source(name, [("", read_delimited(decode_text(data)))])


# ------------------------------------------------------------------ what each document needs
BUCKETS = ("current", "d_1_30", "d_31_60", "d_61_90", "d_90_plus")


@dataclass(frozen=True)
class Kind:
    label: str
    required: tuple
    optional: tuple = ()
    dates: tuple = ()
    amounts: dict = field(default_factory=dict)    # column -> "dr" (Dr positive), "cr" (Cr positive) or "" (no Dr/Cr allowed)


_DC = {"debit": "dr", "credit": "cr"}
_AGE_OPT = BUCKETS
KINDS: dict[str, Kind] = {
    "trial_balance": Kind("Trial Balance", ("account", "account_type", "debit", "credit"), amounts=_DC),
    "general_ledger": Kind("General Ledger", ("date", "txn_id", "account", "debit", "credit"), ("name", "memo", "cleared", "created_date"),
                           ("date", "created_date"), _DC),
    "ar_aging": Kind("AR Aging", ("customer", "total"), _AGE_OPT, amounts={c: "dr" for c in BUCKETS + ("total",)}),
    "ap_aging": Kind("AP Aging", ("vendor", "total"), _AGE_OPT, amounts={c: "cr" for c in BUCKETS + ("total",)}),
    "tb_current": Kind("Trial Balance (current month)", ("entity", "account", "account_type", "debit", "credit"), amounts=_DC),
    "tb_prior": Kind("Trial Balance (prior month)", ("entity", "account", "account_type", "debit", "credit"), amounts=_DC),
    "schedules": Kind("Supporting Schedules", ("entity", "account", "schedule_type", "schedule_ending_balance"), ("preparer", "evidence_ref"),
                      amounts={"schedule_ending_balance": ""}),
    "intercompany": Kind("Intercompany Balances", ("entity", "counterparty", "account", "balance"), amounts={"balance": "dr"}),
    "processor_payouts": Kind("Processor Payouts", ("payout_id", "payout_date", "gross_sales", "processing_fees", "net_payout"),
                              ("refunds", "disputes_chargebacks", "reserve_hold"), ("payout_date",),
                              {c: "" for c in ("gross_sales", "processing_fees", "refunds", "disputes_chargebacks", "reserve_hold", "net_payout")}),
    "bank_deposits": Kind("Bank Deposits", ("bank_date", "amount"), ("bank_ref", "description"), ("bank_date",), {"amount": ""}),
    "clearing_gl": Kind("Clearing Account Ledger", ("gl_date", "txn_id", "memo", "debit", "credit"), dates=("gl_date",), amounts=_DC),
    "bank_feed": Kind("Bank / Card Feed", ("date", "description", "amount"), ("account", "account_type", "mcc"), ("date",), {"amount": ""}),
    "posted_gl": Kind("Posted General Ledger", ("date", "txn_id", "account", "debit", "credit"), ("name", "memo", "account_type"), ("date",), _DC),
    "open_ar_ap": Kind("Open Invoices & Bills", ("item_type", "doc_id", "party", "date", "amount"), dates=("date",), amounts={"amount": ""}),
    "vendor_rules": Kind("Vendor Rules", ("pattern", "account"), ("payee", "direction")),
    "gl_before": Kind("Ledger: earlier snapshot", ("date", "txn_id", "account", "debit", "credit"), ("name", "memo"), ("date",), _DC),
    "gl_after": Kind("Ledger: later snapshot", ("date", "txn_id", "account", "debit", "credit"), ("name", "memo"), ("date",), _DC),
    "tb_before": Kind("Trial Balance: earlier snapshot", ("account", "account_type", "debit", "credit"), amounts=_DC),
    "tb_after": Kind("Trial Balance: later snapshot", ("account", "account_type", "debit", "credit"), amounts=_DC),
    "tax_sales": Kind("Sales by ship-to state", ("date", "state", "amount"), ("item_type", "customer_type", "tax_collected"), ("date",),
                      {"amount": "", "tax_collected": ""}),
    "tax_vendor_payments": Kind("Vendor Payments", ("date", "vendor", "amount", "method"), ("entity_type", "category"), ("date",), {"amount": ""}),
    "tax_expenses": Kind("Expense Ledger", ("date", "account", "amount"), ("vendor", "memo"), ("date",), {"amount": ""}),
    "tax_purchases": Kind("Purchases for use tax", ("date", "vendor", "ship_to_state", "amount", "tax_paid"), ("vendor_state", "item_type", "account"),
                          ("date",), {"amount": "", "tax_paid": ""}),
    "tax_payroll": Kind("Payroll year to date", ("employee", "wages", "ss_withheld"), ("futa_tax",), amounts={"wages": "", "ss_withheld": "", "futa_tax": ""}),
    "tax_mileage": Kind("Mileage log", ("date", "miles", "rate"), ("traveler",), ("date",)),
    "uk_company": Kind("UK company settings", ("setting", "value")),
    "uk_sales": Kind("UK sales", ("date", "net_amount", "vat_amount"), ("treatment", "customer"), ("date",), {"net_amount": "", "vat_amount": ""}),
    "uk_purchases": Kind("UK purchases", ("date", "supplier", "net_amount", "vat_amount"),
                         ("description", "category", "supplier_country", "goods", "reverse_charge_done", "supplier_vat_registered",
                          "end_user", "cis_status", "materials", "cis_deducted"), ("date",),
                         {"net_amount": "", "vat_amount": "", "materials": "", "cis_deducted": ""}),
    "uk_ct": Kind("Corporation Tax figures", ("ct_item", "amount"), ("date",), ("date",), {"amount": ""}),
    "uk_dla": Kind("Director's loan account", ("date", "director", "amount"), ("interest_rate_pct",), ("date",), {"amount": ""}),
    "uk_staff": Kind("Staff benefits and mileage", ("date", "benefit_type", "amount"),
                     ("person", "heads", "miles", "rate_paid", "director", "vehicle"), ("date",), {"amount": ""}),
    "uk_payroll": Kind("UK payroll", ("employee", "annual_salary"),
                       ("age", "hourly_rate", "apprentice", "region", "tax_code", "tax_deducted", "employer_nic", "awe_weekly",
                        "ssp_paid_weekly"), amounts={c: "" for c in ("annual_salary", "tax_deducted", "employer_nic", "awe_weekly",
                                                                       "ssp_paid_weekly")}),
    "uk_mtd": Kind("Self-employment and property income", ("name", "trader_type", "basis_year", "qualifying_income"),
                   amounts={"qualifying_income": ""}),
}
MODULE_KINDS = {
    "cleanup": ("trial_balance", "general_ledger", "ar_aging", "ap_aging"),
    "binder": ("tb_current", "tb_prior", "schedules", "intercompany"),
    "clearing": ("processor_payouts", "bank_deposits", "clearing_gl"),
    "bank": ("bank_feed", "posted_gl", "open_ar_ap", "vendor_rules"),
    "forensic": ("gl_before", "gl_after", "tb_before", "tb_after"),
    "uk_tax": ("uk_company", "uk_sales", "uk_purchases", "uk_ct", "uk_dla", "uk_staff", "uk_payroll", "uk_mtd"),
    "tax": ("tax_sales", "tax_vendor_payments", "tax_expenses", "tax_purchases", "tax_payroll", "tax_mileage"),
}
OPTIONAL_KINDS = ("open_ar_ap", "vendor_rules") + MODULE_KINDS["tax"] + MODULE_KINDS["uk_tax"]   # the tax reviews run on whichever files are given

# header aliases (normalised), best first
ALIASES: dict[str, tuple] = {
    "mcc": ("mcc", "merchant_category_code", "merchant_category"),
    "account": ("account", "account_name", "full_name", "account_full_name"),
    "account_type": ("account_type", "type"),
    "debit": ("debit", "debit_amount", "debits", "debit_usd"),
    "credit": ("credit", "credit_amount", "credits", "credit_usd"),
    "date": ("date", "transaction_date", "txn_date", "journal_date"),
    "txn_id": ("txn_id", "num", "no", "transaction_id", "trans_no", "reference", "journal_no", "journal_number", "ref_no"),
    "name": ("name", "contact", "payee", "customer_vendor"),
    "memo": ("memo", "memo_description", "description", "narration", "details", "split"),
    "cleared": ("cleared", "clr", "reconciled"),
    "created_date": ("created_date", "create_date", "created", "created_on", "date_created"),
    "customer": ("customer", "contact", "name", "customer_name"),
    "vendor": ("vendor", "supplier", "contact", "name", "vendor_name", "supplier_name"),
    "total": ("total", "total_due", "balance"),
    "current": ("current",),
    "d_1_30": ("d_1_30", "1_30", "1_30_days"),
    "d_31_60": ("d_31_60", "31_60", "31_60_days"),
    "d_61_90": ("d_61_90", "61_90", "61_90_days"),
    "d_90_plus": ("d_90_plus", "91_and_over", "90_and_over", "over_90", "90_days", "91_days", "older"),
    "entity": ("entity", "company", "organisation", "organization"),
    "counterparty": ("counterparty", "counter_party", "intercompany_with"),
    "schedule_type": ("schedule_type", "schedule"),
    "schedule_ending_balance": ("schedule_ending_balance", "schedule_balance", "ending_balance"),
    "preparer": ("preparer", "prepared_by"),
    "evidence_ref": ("evidence_ref", "evidence", "workpaper_ref"),
    "balance": ("balance", "amount"),
    "payout_id": ("payout_id", "automatic_payout_id", "payout", "id", "transaction_id"),
    "payout_date": ("payout_date", "arrival_date_utc", "arrival_date", "automatic_payout_effective_at_utc", "created_utc", "created", "date"),
    "gross_sales": ("gross_sales", "gross", "gross_amount", "amount"),
    "processing_fees": ("processing_fees", "fee", "fees"),
    "refunds": ("refunds", "refunded", "refund_amount"),
    "disputes_chargebacks": ("disputes_chargebacks", "disputes", "chargebacks"),
    "reserve_hold": ("reserve_hold", "reserve", "reserves"),
    "net_payout": ("net_payout", "net", "net_amount"),
    "bank_date": ("bank_date", "date", "posting_date", "transaction_date"),
    "bank_ref": ("bank_ref", "reference", "ref", "check_number", "transaction_id"),
    "description": ("description", "memo", "details", "payee", "name"),
    "amount": ("amount", "gross", "deposit", "credit"),
    "gl_date": ("gl_date", "date", "transaction_date"),
    "item_type": ("item_type", "type", "ar_ap"),
    "state": ("state", "ship_to_state", "ship_state", "shipping_state", "ship_to"),
    "ship_to_state": ("ship_to_state", "ship_state", "shipping_state", "state"),
    "tax_collected": ("tax_collected", "sales_tax", "tax"),
    "customer_type": ("customer_type", "b2b_b2c"),
    "entity_type": ("entity_type", "tax_classification", "business_type"),
    "method": ("method", "payment_method", "pay_method"),
    "tax_paid": ("tax_paid", "sales_tax_paid", "sales_tax", "tax"),
    "vendor_state": ("vendor_state", "seller_state"),
    "employee": ("employee", "employee_name", "name"),
    "wages": ("wages", "gross_wages", "ytd_wages", "gross_pay"),
    "ss_withheld": ("ss_withheld", "social_security", "social_security_withheld", "oasdi"),
    "futa_tax": ("futa_tax", "futa"),
    "miles": ("miles", "business_miles", "distance"),
    "rate": ("rate", "rate_paid", "rate_per_mile", "mileage_rate"),
    "traveler": ("traveler", "driver", "employee"),
    "doc_id": ("doc_id", "num", "invoice_no", "bill_no", "doc_number"),
    "party": ("party", "customer", "vendor", "name"),
}
# where one document needs a narrower meaning for a column than the others do
KIND_ALIASES: dict[tuple, tuple] = {
    ("bank_feed", "amount"): ("amount",),                      # a one-sided "credit" column is not the signed amount
    ("open_ar_ap", "amount"): ("amount", "open_balance", "balance"),
    ("posted_gl", "account_type"): ("account_type",),          # "type" in a ledger export is the transaction type
}
_PROCESSOR_DEDUCTIONS = ("processing_fees", "refunds", "disputes_chargebacks")


@dataclass
class Table:
    kind: str
    header_row: int                 # 1-based row in the source file
    headers: list
    mapping: dict                   # canonical column -> header index
    data: list                      # [(source row number, {canonical: raw text})]
    missing: list
    notes: list


def auto_map(kind: str, headers: list[str]) -> dict[str, int]:
    norm = [norm_header(h) for h in headers]
    mapping: dict[str, int] = {}
    spec = KINDS[kind]
    for column in spec.required + spec.optional:
        for alias in KIND_ALIASES.get((kind, column), ALIASES.get(column, (column,))):
            hit = next((i for i, h in enumerate(norm) if h == alias and i not in mapping.values()), None)
            if hit is not None:
                mapping[column] = hit
                break
    # QuickBooks leaves the account / contact column heading blank
    for column in ("account", "customer", "vendor"):
        if column in spec.required and column not in mapping and headers and not headers[0].strip() and 0 not in mapping.values():
            mapping[column] = 0
    return mapping


def find_header(kind: str, rows: list) -> int:
    """Index of the real header row: the early row that names the most of this document's columns."""
    best, best_score = None, (0, 0)
    for i, row in enumerate(rows[:HEADER_SCAN_ROWS]):
        mapping = auto_map(kind, row)
        score = (sum(c in mapping for c in KINDS[kind].required), len(mapping))
        if sum(bool(c.strip()) for c in row) >= 2 and score > best_score:
            best, best_score = i, score
    if best is None:
        best = next((i for i, row in enumerate(rows) if sum(bool(c) for c in row) >= 2), None)
    if best is None:
        raise InputError("no header row with column names was found")
    return best


def detect_kind(rows: list, filename: str = "") -> str:
    """Best guess at what a file is. The user confirms it before anything runs."""
    stem = norm_header(Path(filename).stem)
    hints = {"trial_balance": ("trial_balance", "tb"), "general_ledger": ("general_ledger", "gl", "journal"), "ar_aging": ("ar_aging", "receivable"),
             "ap_aging": ("ap_aging", "payable"), "tb_current": ("tb_current", "current"), "tb_prior": ("tb_prior", "prior"),
             "schedules": ("schedule",), "intercompany": ("intercompany",), "processor_payouts": ("payout", "stripe", "paypal"),
             "bank_deposits": ("bank", "deposit"), "clearing_gl": ("clearing",), "bank_feed": ("bank_feed", "card_feed"),
             "posted_gl": ("posted_gl", "posted"), "open_ar_ap": ("open_ar_ap", "open_items"), "vendor_rules": ("vendor_rules", "rules"),
             "gl_before": ("gl_before",), "gl_after": ("gl_after",), "tb_before": ("tb_before",), "tb_after": ("tb_after",),
             "tax_sales": ("tax_sales", "sales_by_state"), "tax_vendor_payments": ("tax_vendor", "vendor_payments"),
             "tax_expenses": ("tax_expenses", "expense"), "tax_purchases": ("tax_purchases", "purchases"),
             "tax_payroll": ("tax_payroll", "payroll"), "tax_mileage": ("mileage",),
             **{k: (k,) for k in MODULE_KINDS["uk_tax"]}}

    def score(kind):
        try:
            mapping = auto_map(kind, rows[find_header(kind, rows)])
        except InputError:
            return (0,)
        spec = KINDS[kind]
        hit = sum(c in mapping for c in spec.required)
        hint = max((len(h) for h in hints[kind] if re.search(rf"(^|_){h}", stem)), default=0)
        return (hit == len(spec.required), hint, hit / len(spec.required), len(mapping))

    return max(KINDS, key=score)


def extract(kind: str, rows: list, overrides: dict | None = None) -> Table:
    """Find the header, map the columns and drop title, total and footer lines."""
    if kind not in KINDS:
        raise InputError(f"unknown document type {kind!r}")
    spec = KINDS[kind]
    h = find_header(kind, rows)
    headers = [c.strip() for c in rows[h]]
    mapping = auto_map(kind, headers)
    for column, choice in (overrides or {}).items():
        if column not in spec.required + spec.optional:
            raise InputError(f"{spec.label}: unknown column {column!r}")
        if choice in (None, ""):
            mapping.pop(column, None)
            continue
        if isinstance(choice, str) and choice not in headers:
            raise InputError(f"{spec.label}: the file has no column called {choice!r}")
        index = headers.index(choice) if isinstance(choice, str) else int(choice)
        if not 0 <= index < len(headers):
            raise InputError(f"{spec.label}: column number out of range")
        mapping[column] = index
    notes = []
    if kind in ("ar_aging", "ap_aging") and 0 < sum(b in mapping for b in BUCKETS) < len(BUCKETS):
        for b in BUCKETS:
            mapping.pop(b, None)
        notes.append("Aging buckets were not all recognised, so row footing is not checked (totals are).")
    missing = [c for c in spec.required if c not in mapping]
    if h:
        notes.append(f"Skipped {h} title line(s) above the column names.")
    if kind == "processor_payouts" and "type" in [norm_header(x) for x in headers]:
        notes.append("This file has a Type column: it looks like a transaction list, not one line per payout. Check before running.")

    data, skipped = [], []
    section = ""
    fill_section = kind == "general_ledger" and "account" not in mapping
    for number, row in enumerate(rows[h + 1:], start=h + 2):
        filled = [c for c in row if c.strip()]
        if not filled:
            continue
        rec = {column: (row[i].strip() if i < len(row) else "") for column, i in mapping.items()}
        first = filled[0].strip().lower()
        if len(filled) == 1:
            if fill_section and row and row[0].strip() and not first.startswith("total"):
                section = row[0].strip()            # QuickBooks prints the account as a heading above its lines
            else:
                skipped.append(number)
            continue
        is_total = first in ("total", "totals", "grand total") or first.startswith("total for ")
        if kind not in ("ar_aging", "ap_aging", "vendor_rules") and (is_total or (first.startswith("total ") and not rec.get("account_type") and not rec.get("date"))):
            skipped.append(number)
            continue
        if kind == "general_ledger" and "beginning balance" in (c.strip().lower() for c in filled):
            skipped.append(number)
            continue
        if fill_section and section:
            rec["account"] = section
        data.append((number, rec))
    if fill_section and section:
        missing = [c for c in missing if c != "account"]
        notes.append("Account names were taken from the section headings in the ledger.")
    if skipped:
        shown = ", ".join(map(str, skipped[:12])) + (" ..." if len(skipped) > 12 else "")
        notes.append(f"Skipped {len(skipped)} total or footer line(s): row {shown}.")
    for column in ("refunds", "disputes_chargebacks", "reserve_hold"):
        if kind == "processor_payouts" and column not in mapping:
            notes.append(f"No {column.replace('_', ' ')} column: treated as 0.00 (payout math will show any gap).")
    return Table(kind, h + 1, headers, mapping, data, missing, notes)


def _amount(raw: str, orientation: str) -> Decimal | str:
    if not raw or raw in ("-", "\u2013", "\u2014"):
        return ""
    if re.search(r"(dr|cr)\.?\s*$", raw, re.I):
        if not orientation:
            raise ValueError(f"Dr/Cr is not clear for this column: {raw!r}; enter a plain signed number")
        value = to_money(raw)
        return -value if orientation == "cr" else value
    return to_money(raw)


def normalise(table: Table, *, date_format: str = "auto-iso", is_xlsx: bool = False) -> tuple[list[str], list, list[str]]:
    """(columns, [(source row, record)], notes) with ISO dates and plain decimal amounts."""
    spec = KINDS[table.kind]
    if table.missing:
        raise InputError(f"{spec.label}: no column found for {', '.join(table.missing)}. Choose the column in the column mapper.")
    columns = [c for c in spec.required + spec.optional]
    out, notes = [], []
    for number, rec in table.data:
        new = {c: rec.get(c, "") for c in columns}
        for c in spec.dates:
            raw = new.get(c, "")
            if not raw:
                continue
            try:
                if is_xlsx and re.fullmatch(r"[2-7]\d{4}(\.\d+)?", raw):
                    new[c] = excel_serial_to_date(Decimal(raw)).isoformat()
                else:
                    new[c] = parse_date(raw, date_format).isoformat()
            except (InputError, ValueError) as exc:
                raise InputError(f"{spec.label} row {number}: {c}: {exc}") from None
        for c, orientation in spec.amounts.items():
            try:
                value = _amount(new.get(c, ""), orientation)
            except ValueError as exc:
                raise InputError(f"{spec.label} row {number}: {c}: {exc}") from None
            new[c] = "" if value == "" else format(value, "f")
        out.append((number, new))

    # processor exports print deductions as negatives; the check expects them as positive amounts taken off
    if table.kind == "processor_payouts":
        for c in _PROCESSOR_DEDUCTIONS:
            index = table.mapping.get(c)
            values = [Decimal(r[c]) for _, r in out if r.get(c) and Decimal(r[c]) != 0]
            if index is not None and norm_header(table.headers[index]) != c and values and all(v < 0 for v in values):
                for _, r in out:
                    if r.get(c):
                        r[c] = format(abs(Decimal(r[c])), "f")
                notes.append(f"'{table.headers[index]}' is negative in this export; read as amounts deducted.")
        for _, r in out:
            for c in ("refunds", "disputes_chargebacks", "reserve_hold"):
                r[c] = r[c] or "0.00"
    return columns, out, notes


def write_canonical(path, columns: list[str], records: list) -> Path:
    """Write the normalised CSV, keeping each record on its original line number (empty rows fill the gaps)."""
    rows, line = [], 1
    for number, rec in records:
        while line + 1 < number:
            rows.append({})
            line += 1
        rows.append(rec)
        line += 1
    return write_csv(path, columns, rows)
