"""Oracle NetSuite CSV Import files: journal entries and vendor bills. Text that a spreadsheet would run is refused."""
from __future__ import annotations

from pathlib import Path

from .qbo import check_import_text
from .tabular import write_csv

JOURNAL_FIELDS = ["External ID", "Entry No.", "Subsidiary", "Date", "Posting Period", "Currency", "Exchange Rate", "Reversal Date",
                  "Memo (Main)", "Account", "Debit", "Credit", "Line Memo", "Name", "Department", "Class", "Location"]
BILL_FIELDS = ["External ID", "Vendor", "Subsidiary", "Reference No.", "Date", "Due Date", "Posting Period", "Currency", "Memo",
               "Expense Account", "Expense Amount", "Expense Memo", "Department", "Class", "Location"]


def write_journal_csv(path: Path, journals, *, subsidiary: str, currency: str = "USD", accounts: dict | None = None) -> Path:
    rows = []
    for j in journals:
        j.validate()
        check_import_text(f"journal {j.number}", {"subsidiary": subsidiary})
        for l in j.lines:
            rows.append({"External ID": f"{j.number}-{j.date:%Y%m}", "Entry No.": j.number, "Subsidiary": subsidiary,
                         "Date": f"{j.date:%m/%d/%Y}", "Posting Period": f"{j.date:%b %Y}", "Currency": currency, "Exchange Rate": "1.00",
                         "Memo (Main)": j.memo, "Account": (accounts or {}).get(l.account, l.account), "Debit": l.debit or "",
                         "Credit": l.credit or "", "Line Memo": l.description or j.memo, "Name": l.name, "Class": l.klass})
    return write_csv(path, JOURNAL_FIELDS, rows)


def write_bills_csv(path: Path, bills: list[dict], *, subsidiary: str, currency: str = "USD") -> Path:
    rows = []
    for b in bills:
        check_import_text(f"bill {b.get('invoice_no')!r}", {"vendor": b["vendor"], "reference": b["invoice_no"],
                                                             "account": b["account"], "memo": b.get("description", ""),
                                                             "subsidiary": subsidiary})
        day = b["invoice_date"]
        rows.append({"External ID": f"BILL-{b['invoice_no']}", "Vendor": b["vendor"], "Subsidiary": subsidiary,
                     "Reference No.": b["invoice_no"], "Date": f"{day:%m/%d/%Y}",
                     "Due Date": f"{b['due_date']:%m/%d/%Y}" if b.get("due_date") else "", "Posting Period": f"{day:%b %Y}",
                     "Currency": currency, "Memo": b.get("description", ""), "Expense Account": b["account"],
                     "Expense Amount": b["amount"], "Expense Memo": b.get("description", "")})
    return write_csv(path, BILL_FIELDS, rows)
