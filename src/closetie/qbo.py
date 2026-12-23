"""Writers for QuickBooks Online's import files.

Rules baked in here come from Intuit's own import documentation:
  * a journal-entry file needs Journal No., Journal Date, Account Name, a
    description, Debits and Credits; lines sharing a Journal No. form one entry
  * every entry must balance
  * an import file may hold fewer than 1,000 rows, so large runs are split
    into parts without ever splitting one journal across two files
And one rule of our own: no text cell may start like a spreadsheet formula (check_import_text).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
import datetime as dt
from decimal import Decimal
from pathlib import Path
from typing import Iterable

from .tabular import FORMULA_START_TEXT, formula_like, write_csv

ZERO = Decimal("0.00")
MAX_ROWS = 900  # safely under QBO's 1,000-row import limit
# Bill fields that reach a QuickBooks or Xero bill import file as text.
BILL_TEXT_FIELDS = ("vendor", "invoice_no", "description", "account", "source_file", "currency")


def check_import_text(where: str, values: dict) -> None:
    """Refuse text that starts like a spreadsheet formula. Import files are written unchanged (no quote guard,
    see tabular.write_csv), so such a cell would run as a formula when the file is opened in a spreadsheet, and
    QuickBooks or Xero would store it as written. The commands hold these items first (FORMULA_TEXT findings);
    this is the last line, for any other caller."""
    for label, value in values.items():
        if formula_like(str(value or "")):
            raise ValueError(f"{where}: {label} starts with {FORMULA_START_TEXT}; refused, because a spreadsheet "
                             "opening the import file would run it as a formula")


def short_code(name: str, length: int = 3) -> str:
    """Stable short label for an entity, used inside journal numbers."""
    letters = re.sub(r"[^A-Za-z0-9]", "", name).upper()
    return letters[:length] or "X"


@dataclass
class JournalLine:
    account: str
    debit: Decimal = ZERO
    credit: Decimal = ZERO
    description: str = ""
    name: str = ""
    klass: str = ""


@dataclass
class Journal:
    number: str
    date: dt.date
    lines: list[JournalLine] = field(default_factory=list)
    memo: str = ""

    def total_debits(self) -> Decimal:
        return sum((l.debit for l in self.lines), ZERO)

    def total_credits(self) -> Decimal:
        return sum((l.credit for l in self.lines), ZERO)

    def validate(self) -> None:
        if not self.number:
            raise ValueError("journal has no number")
        if len(self.number) > 21:
            raise ValueError(f"journal number {self.number!r} is longer than QuickBooks' 21 characters")
        if len(self.lines) < 2:
            raise ValueError(f"journal {self.number}: needs at least two lines")
        check_import_text(f"journal {self.number}", {"journal number": self.number, "memo": self.memo})
        for line in self.lines:
            check_import_text(f"journal {self.number}", {"account": line.account, "description": line.description,
                                                         "name": line.name, "class": line.klass})
            if not line.account:
                raise ValueError(f"journal {self.number}: a line has no account")
            if line.debit < 0 or line.credit < 0:
                raise ValueError(f"journal {self.number}: negative debit/credit on {line.account}")
            if (line.debit > 0) == (line.credit > 0):
                raise ValueError(
                    f"journal {self.number}: line for {line.account} must have exactly one of debit or credit"
                )
        diff = self.total_debits() - self.total_credits()
        if diff != 0:
            raise ValueError(f"journal {self.number} is out of balance by {diff}")


def debit_line(account: str, amount: Decimal, *, description: str = "", klass: str = "") -> list[JournalLine]:
    """A debit for positive amounts, a credit for negative ones, nothing for zero."""
    if amount == 0:
        return []
    if amount > 0:
        return [JournalLine(account, debit=amount, description=description, klass=klass)]
    return [JournalLine(account, credit=-amount, description=description, klass=klass)]


def credit_line(account: str, amount: Decimal, *, description: str = "", klass: str = "") -> list[JournalLine]:
    return debit_line(account, -amount, description=description, klass=klass)


def _part_path(prefix: Path, index: int, total: int) -> Path:
    return prefix.with_suffix(".csv") if total == 1 else prefix.with_name(f"{prefix.name}_part{index}.csv")


def _chunks(items: list, sizes: list[int], max_rows: int) -> list[list]:
    chunks: list[list] = []
    current: list = []
    used = 0
    for item, size in zip(items, sizes):
        if size > max_rows:
            raise ValueError(f"one entry has {size} lines, more than the {max_rows}-row import limit")
        if current and used + size > max_rows:
            chunks.append(current)
            current, used = [], 0
        current.append(item)
        used += size
    if current:
        chunks.append(current)
    return chunks


def write_journal_csvs(
    prefix: Path,
    journals: Iterable[Journal],
    *,
    max_rows: int = MAX_ROWS,
    date_format: str = "%m/%d/%Y",
) -> list[Path]:
    journals = list(journals)
    if not journals:
        return []
    seen: set[str] = set()
    for j in journals:
        j.validate()
        if j.number in seen:
            raise ValueError(f"duplicate journal number {j.number}")
        seen.add(j.number)
    with_class = any(l.klass for j in journals for l in j.lines)
    fields = ["Journal No.", "Journal Date", "Account Name", "Description", "Debits", "Credits", "Name"]
    if with_class:
        fields.append("Class")
    parts = _chunks(journals, [len(j.lines) for j in journals], max_rows)
    paths = []
    for index, part in enumerate(parts, start=1):
        rows = []
        for j in part:
            for line in j.lines:
                rows.append(
                    {
                        "Journal No.": j.number,
                        "Journal Date": j.date.strftime(date_format),
                        "Account Name": line.account,
                        "Description": line.description or j.memo,
                        "Debits": line.debit if line.debit else "",
                        "Credits": line.credit if line.credit else "",
                        "Name": line.name,
                        "Class": line.klass,
                    }
                )
        # import file: text goes to QuickBooks unchanged (see tabular.write_csv)
        paths.append(write_csv(_part_path(Path(prefix), index, len(parts)), fields, rows, guard_formulas=False))
    return paths


# QBO's bill import is now Gear > Import data > Bills > "QuickBooks Batch transactions" (live, 8 Dec 2026).
# Its column matching requires a line *Type ("Category Details" for an expense-account line) and did not
# auto-match "Bill No." or "Account"; it matched Vendor, Bill Date, Due Date, Line Description, Line Amount.
# "Bill Number" and "Category" follow the screen's own field names; whether they auto-match: not yet tested.
BILL_FIELDS = ["Bill Number", "Vendor", "Bill Date", "Due Date", "Memo", "Type", "Category", "Line Description",
               "Line Amount"]
BILL_LINE_TYPE = "Category Details"


def write_bills_csv(path: Path, bills: list[dict], *, max_rows: int = MAX_ROWS, date_format: str = "%m/%d/%Y") -> list[Path]:
    """One line per bill. `bills` need invoice_no, vendor, invoice_date, due_date, account, description, amount."""
    if not bills:
        return []
    for b in bills:
        check_import_text(f"bill {b.get('invoice_no')!r}", {f: b.get(f) for f in BILL_TEXT_FIELDS})
    parts = _chunks(bills, [1] * len(bills), max_rows)
    paths = []
    for index, part in enumerate(parts, start=1):
        rows = [
            {
                "Bill Number": b["invoice_no"],
                "Vendor": b["vendor"],
                "Bill Date": b["invoice_date"].strftime(date_format),
                "Due Date": b["due_date"].strftime(date_format) if b.get("due_date") else "",
                "Memo": b.get("source_file", ""),
                "Type": BILL_LINE_TYPE,
                "Category": b["account"],
                "Line Description": b.get("description", ""),
                "Line Amount": b["amount"],
            }
            for b in part
        ]
        # import file: text goes to QuickBooks unchanged (see tabular.write_csv)
        paths.append(write_csv(_part_path(Path(path), index, len(parts)), BILL_FIELDS, rows, guard_formulas=False))
    return paths
