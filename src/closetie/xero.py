"""Writers for Xero's CSV import files (manual journals and bills).

What is known (measured live against the Xero Demo Company, 7 Dec 2026):
  * Xero refers to accounts by code, not name.
  * Xero refuses a BANK account in a manual journal ("Account code '090' is not a valid code for this
    document"), so a journal line on a bank account is refused here before the file is written.
  * Lines are signed: a debit is a positive amount, a credit a negative one.

  * Headers and column order are copied from the templates downloaded inside Xero (8 Dec 2026).
  * Dates: both import pages say dates are read in English (Canada) format, e.g. "25 Dec 2026".
"""
from __future__ import annotations

import csv
from decimal import Decimal
from pathlib import Path
from typing import Iterable

from .qbo import BILL_TEXT_FIELDS, MAX_ROWS, Journal, _chunks, _part_path, check_import_text
from .tabular import write_csv

# Header rows copied from the templates downloaded inside Xero (Demo Company (Global), 8 Dec 2026):
# Accounting > Manual journals > Import (ManualJournal.csv) and Bills > Import from CSV (BillTemplate.csv).
JOURNAL_FIELDS = ["*Narration", "*Date", "Description", "*AccountCode", "*TaxRate", "*Amount",
                  "TrackingName1", "TrackingOption1", "TrackingName2", "TrackingOption2"]
BILL_FIELDS = ["*ContactName", "EmailAddress", "POAddressLine1", "POAddressLine2", "POAddressLine3", "POAddressLine4",
               "POCity", "PORegion", "POPostalCode", "POCountry", "*InvoiceNumber", "*InvoiceDate", "*DueDate", "Total",
               "InventoryItemCode", "Description", "*Quantity", "*UnitAmount", "*AccountCode", "*TaxType", "TaxAmount",
               "TrackingName1", "TrackingOption1", "TrackingName2", "TrackingOption2", "Currency"]
NO_TAX = "Tax Exempt"


def load_chart(path) -> dict[str, str]:
    """A Xero chart-of-accounts export (CSV with *Code and Type / Code and Type columns) -> {code: type}."""
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    out = {}
    for r in rows:
        code = (r.get("*Code") or r.get("Code") or "").strip()
        typ = (r.get("*Type") or r.get("Type") or "").strip()
        if code:
            out[code] = typ
    return out


def _check_accounts(codes: Iterable[str], chart: dict[str, str] | None, *, journal: bool, where: str) -> None:
    for code in codes:
        if not code:
            raise ValueError(f"{where}: a line has no account code")
        if chart is None:
            continue
        if code not in chart:
            raise ValueError(f"{where}: account code {code!r} is not in the Xero chart of accounts")
        if journal and chart[code].strip().lower() in ("bank", "bank account"):
            raise ValueError(f"{where}: account {code} is a bank account; Xero refuses bank accounts in manual journals")


def write_manual_journals_csv(prefix: Path, journals: Iterable[Journal], *, chart: dict[str, str] | None = None,
                              tax_rate: str = NO_TAX, max_rows: int = MAX_ROWS,
                              date_format: str = "%d %b %Y") -> list[Path]:
    """One row per line. The journal number goes into the narration so each journal stays its own entry."""
    journals = list(journals)
    if not journals:
        return []
    seen: set[str] = set()
    for j in journals:
        j.validate()
        if j.number in seen:
            raise ValueError(f"duplicate journal number {j.number}")
        seen.add(j.number)
        _check_accounts((l.account for l in j.lines), chart, journal=True, where=f"journal {j.number}")
    paths = []
    parts = _chunks(journals, [len(j.lines) for j in journals], max_rows)
    for index, part in enumerate(parts, start=1):
        rows = []
        for j in part:
            narration = f"{j.number} {j.memo}".strip()
            for l in j.lines:
                amount: Decimal = l.debit if l.debit else -l.credit
                rows.append({"*Narration": narration, "*Date": j.date.strftime(date_format),
                             "Description": l.description or j.memo, "*AccountCode": l.account,
                             "*TaxRate": tax_rate, "*Amount": amount,
                             "TrackingName1": "Class" if l.klass else "", "TrackingOption1": l.klass})
        # import file: text goes to Xero unchanged (see tabular.write_csv)
        paths.append(write_csv(_part_path(Path(prefix), index, len(parts)), JOURNAL_FIELDS, rows, guard_formulas=False))
    return paths


def write_bills_csv(path: Path, bills: list[dict], *, chart: dict[str, str] | None = None, tax_type: str = NO_TAX,
                    max_rows: int = MAX_ROWS, date_format: str = "%d %b %Y") -> list[Path]:
    """One line per bill. `bills` need invoice_no, vendor, invoice_date, due_date, account, description, amount."""
    if not bills:
        return []
    for b in bills:
        check_import_text(f"bill {b.get('invoice_no')!r}", {f: b.get(f) for f in BILL_TEXT_FIELDS})
    _check_accounts((b["account"] for b in bills), chart, journal=False, where="bills")
    paths = []
    parts = _chunks(bills, [1] * len(bills), max_rows)
    for index, part in enumerate(parts, start=1):
        rows = [{"*ContactName": b["vendor"], "*InvoiceNumber": b["invoice_no"],
                 "*InvoiceDate": b["invoice_date"].strftime(date_format),
                 "*DueDate": (b.get("due_date") or b["invoice_date"]).strftime(date_format),
                 "Description": b.get("description", ""), "*Quantity": 1, "*UnitAmount": b["amount"],
                 "*AccountCode": b["account"], "*TaxType": tax_type, "Currency": b.get("currency", "")}
                for b in part]
        # import file: text goes to Xero unchanged (see tabular.write_csv)
        paths.append(write_csv(_part_path(Path(path), index, len(parts)), BILL_FIELDS, rows, guard_formulas=False))
    return paths
