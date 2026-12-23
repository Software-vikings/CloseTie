from datetime import date
from decimal import Decimal

import pytest

from closetie.qbo import Journal, JournalLine, write_journal_csvs
from closetie.tabular import InputError, parse_date, read_csv, write_csv

from conftest import read_rows

D = Decimal


def test_read_csv_reports_missing_columns_clearly(write):
    path = write("x.csv", ["Vendor", "Amount"], [["A", "1"]])
    with pytest.raises(InputError, match="missing required column"):
        read_csv(path, ["vendor", "invoice_no"])


def test_read_csv_normalises_headers_strips_bom_and_skips_blank_rows(tmp_path):
    path = tmp_path / "b.csv"
    path.write_bytes("\ufeffVendor Name,Invoice No.\r\n Acme ,INV-1\r\n,\r\n".encode("utf-8"))
    rows = read_csv(path, ["vendor_name", "invoice_no"])
    assert rows == [{"vendor_name": "Acme", "invoice_no": "INV-1", "_row": 2}]


def test_read_csv_missing_file_and_empty_file(tmp_path):
    with pytest.raises(InputError, match="not found"):
        read_csv(tmp_path / "nope.csv", ["a"])
    empty = tmp_path / "e.csv"
    empty.write_text("")
    with pytest.raises(InputError, match="empty"):
        read_csv(empty, ["a"])


def test_parse_date_formats():
    assert parse_date("2026-11-30") == date(2026, 11, 30)
    assert parse_date("11/30/2026") == date(2026, 11, 30)
    with pytest.raises(ValueError):
        parse_date("30/11/2026")


def test_write_csv_formats_decimals_without_exponents(tmp_path):
    path = write_csv(tmp_path / "o.csv", ["a", "b"], [{"a": D("1E+2"), "b": date(2026, 1, 2)}])
    assert read_rows(path) == [{"a": "100", "b": "2026-01-02"}]


def journal(number, amount="10.00", lines=2):
    parts = [JournalLine("Expense", debit=D(amount))] + [JournalLine("Cash", credit=D(amount))]
    return Journal(number, date(2026, 11, 30), parts[:lines] if lines == 2 else parts)


def test_journal_must_balance():
    bad = Journal("J1", date(2026, 1, 1), [JournalLine("A", debit=D("10")), JournalLine("B", credit=D("9.99"))])
    with pytest.raises(ValueError, match="out of balance"):
        bad.validate()


def test_journal_line_needs_exactly_one_side():
    bad = Journal("J1", date(2026, 1, 1), [JournalLine("A", debit=D("5"), credit=D("5")), JournalLine("B", credit=D("0"))])
    with pytest.raises(ValueError):
        bad.validate()


def test_journal_number_limit_matches_quickbooks():
    with pytest.raises(ValueError, match="21"):
        journal("X" * 22).validate()


def test_duplicate_journal_numbers_are_rejected(tmp_path):
    with pytest.raises(ValueError, match="duplicate"):
        write_journal_csvs(tmp_path / "j", [journal("J1"), journal("J1")])


def test_large_runs_are_split_without_splitting_a_journal(tmp_path):
    journals = [journal(f"J{i}") for i in range(5)]  # 2 lines each
    files = write_journal_csvs(tmp_path / "j", journals, max_rows=5)
    assert len(files) == 3
    seen = []
    for f in files:
        rows = read_rows(f)
        assert len(rows) <= 5
        by_number = {}
        for r in rows:
            by_number.setdefault(r["Journal No."], 0)
            by_number[r["Journal No."]] += 1
        assert all(n == 2 for n in by_number.values())
        seen += by_number
    assert sorted(seen) == [f"J{i}" for i in range(5)]


def test_single_file_has_plain_name_and_qbo_headers(tmp_path):
    (path,) = write_journal_csvs(tmp_path / "plain", [journal("J1")])
    assert path.name == "plain.csv"
    assert list(read_rows(path)[0]) == ["Journal No.", "Journal Date", "Account Name", "Description", "Debits", "Credits", "Name"]
