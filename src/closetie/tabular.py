"""CSV in, CSV out, with errors a finance person can act on."""

from __future__ import annotations

import csv
import re
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Iterable, Sequence


class InputError(Exception):
    """Bad input file or config. Reported as a message, never a stack trace."""


def norm_header(header: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", header.strip().lower()).strip("_")


def read_csv(path, required: Sequence[str], optional: Sequence[str] = ()) -> list[dict]:
    """Read a CSV into dicts keyed by normalised header. Adds `_row` (file line number)."""
    p = Path(path)
    if not p.exists():
        raise InputError(f"file not found: {p}")
    with p.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.reader(fh)
        try:
            header = next(reader)
        except StopIteration:
            raise InputError(f"{p.name}: file is empty") from None
        cols = [norm_header(h) for h in header]
        if len(set(cols)) != len(cols):
            raise InputError(f"{p.name}: duplicate column names in header {cols}")
        missing = [c for c in required if c not in cols]
        if missing:
            raise InputError(f"{p.name}: missing required column(s) {missing}; found {cols}")
        rows = []
        for lineno, record in enumerate(reader, start=2):
            if not any(cell.strip() for cell in record):
                continue
            row = {c: (record[i].strip() if i < len(record) else "") for i, c in enumerate(cols)}
            for c in optional:
                row.setdefault(c, "")
            row["_row"] = lineno
            rows.append(row)
    return rows


# CSV (formula) injection: Excel, Numbers and Google Sheets run a cell that starts with one of these as a formula,
# so a vendor named =HYPERLINK(...) in a report would become a live link or worse when the report is opened.
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
FORMULA_START_TEXT = "=, +, -, @, a tab or a carriage return"   # for messages
_PLAIN_NUMBER = re.compile(r"[+-]?\d+(\.\d+)?")


def formula_like(text: str) -> bool:
    """True if a spreadsheet would read this text as a formula. Text that is only a number (-45.00, +3) is not:
    it cannot hold a formula."""
    return text.startswith(FORMULA_START) and not _PLAIN_NUMBER.fullmatch(text)


def guard_formula(text: str) -> str:
    """Put a single quote before text a spreadsheet would run as a formula, so it is shown as text.
    A cell that is only a number is left alone: it must stay a number."""
    return "'" + text if formula_like(text) else text


def _cell(value, guard: bool = False) -> str:
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, date):
        return value.isoformat()
    if value is None:
        return ""
    if isinstance(value, (int, float)):  # numbers (and bools) are never guarded
        return str(value)
    text = str(value)
    return guard_formula(text) if guard else text


def write_csv(path, fieldnames: Sequence[str], rows: Iterable[dict], *, guard_formulas: bool = True) -> Path:
    """Write a CSV. By default every text cell is passed through `guard_formula`: right for reports a person opens
    in a spreadsheet (findings, holds, exceptions, balances, checks).

    guard_formulas=False writes text unchanged. Use it only for files another program reads: QuickBooks and Xero
    import files, and the ledger/bill CSVs one CloseTie command writes for another. Those importers take a cell's
    text literally (a leading quote is not an escape in CSV), so a guarded memo "- reversal" would be booked as
    "'- reversal", and a guarded vendor, account or reference would no longer match the existing one.
    Formula-like text is kept out of import files instead: FORMULA_TEXT findings hold it, and the QuickBooks and
    Xero writers refuse it (qbo.check_import_text)."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(fieldnames)
        for row in rows:
            writer.writerow([_cell(row.get(f, ""), guard_formulas) for f in fieldnames])
    return p


DATE_FORMATS = ("auto-iso", "mdy", "dmy")
_NUMERIC_DATE = re.compile(r"(\d{1,2})([/.-])(\d{1,2})\2(\d{4})")
_ISO_DATE = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})")
_WORD_DATES = ("%d %b %Y", "%d %B %Y", "%b %d, %Y", "%B %d, %Y", "%d-%b-%Y", "%d-%b-%y")


def parse_date(text, date_format: str | None = None) -> date:
    """Parse a date.

    Without `date_format` (the command line): ISO (2026-11-30) or US (11/30/2026), as before.
    With "auto-iso": ISO, a written month, or a numeric date that can only be read one way; 04/05/2026 is an
    InputError because it could be 5 April or 4 May. With "mdy" or "dmy": numeric dates are read in that order.
    """
    if isinstance(text, date):
        return text
    s = str(text).strip()
    if date_format is None:
        for fmt in ("%Y-%m-%d", "%m/%d/%Y"):
            try:
                return datetime.strptime(s, fmt).date()
            except ValueError:
                continue
        raise ValueError(f"unrecognised date {s!r} (use YYYY-MM-DD or MM/DD/YYYY)")
    if date_format not in DATE_FORMATS:
        raise InputError(f"unknown date format {date_format!r}")
    s = re.sub(r"[T ]\d{1,2}:\d{2}.*$", "", s)                 # drop a time of day
    m = _ISO_DATE.fullmatch(s)
    if m:
        return date(int(m[1]), int(m[2]), int(m[3]))
    for fmt in _WORD_DATES:
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    m = _NUMERIC_DATE.fullmatch(s)
    if not m:
        raise ValueError(f"unrecognised date {s!r}")
    a, b, year = int(m[1]), int(m[3]), int(m[4])
    if date_format == "auto-iso":
        if a <= 12 and b <= 12 and a != b:
            raise InputError(f"ambiguous date {s!r}: choose MM/DD/YYYY (US) or DD/MM/YYYY (UK / India / Intl)")
        date_format = "dmy" if a > 12 else "mdy"
    month, day = (a, b) if date_format == "mdy" else (b, a)
    return date(year, month, day)
