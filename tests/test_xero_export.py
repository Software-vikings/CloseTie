import csv
import datetime as dt
from decimal import Decimal as D

import pytest

from closetie.qbo import Journal, JournalLine
from closetie.xero import write_bills_csv, write_manual_journals_csv

CHART = {"477": "Expense", "825": "Current Liability", "855": "Current Liability", "090": "Bank"}


def _je(net_pay="855"):
    return Journal("PR-261130-HLD", dt.date(2026, 11, 30), [
        JournalLine("477", debit=D("10765.00"), description="Gross wages + ER tax"),
        JournalLine(net_pay, credit=D("8050.00"), description="Net pay"),
        JournalLine("825", credit=D("2715.00"), description="Taxes payable", klass="Ops")], memo="Payroll")


def test_journal_signed_amounts_codes_and_narration(tmp_path):
    [p] = write_manual_journals_csv(tmp_path / "je", [_je()], chart=CHART)
    rows = list(csv.DictReader(open(p)))
    assert [r["*Amount"] for r in rows] == ["10765.00", "-8050.00", "-2715.00"]
    assert sum(D(r["*Amount"]) for r in rows) == 0
    assert {r["*Narration"] for r in rows} == {"PR-261130-HLD Payroll"}
    assert rows[2]["TrackingName1"] == "Class" and rows[2]["TrackingOption1"] == "Ops"
    assert rows[0]["*Date"] == "30 Nov 2026"  # Xero import pages: "25 Dec 2026" is an accepted example


def test_bank_account_in_journal_is_refused_like_xero_live(tmp_path):
    # Live 7 Dec 2026: "Account code '090' is not a valid code for this document"
    with pytest.raises(ValueError, match="bank account"):
        write_manual_journals_csv(tmp_path / "je", [_je(net_pay="090")], chart=CHART)


def test_unknown_code_and_name_instead_of_code_are_refused(tmp_path):
    with pytest.raises(ValueError, match="not in the Xero chart"):
        write_manual_journals_csv(tmp_path / "je", [_je(net_pay="Payroll Clearing")], chart=CHART)


def test_unbalanced_journal_refused(tmp_path):
    j = _je(); j.lines[0].debit = D("10000.00")
    with pytest.raises(ValueError, match="out of balance"):
        write_manual_journals_csv(tmp_path / "je", [j], chart=CHART)


def test_bills_one_line_each(tmp_path):
    bills = [{"invoice_no": "NW-2000", "vendor": "Northwind Traders LLC", "invoice_date": dt.date(2026, 11, 2),
              "due_date": dt.date(2026, 12, 2), "account": "477", "description": "Services", "amount": D("1796.61")}]
    [p] = write_bills_csv(tmp_path / "bills", bills, chart=CHART)
    r = list(csv.DictReader(open(p)))[0]
    assert (r["*ContactName"], r["*InvoiceNumber"], r["*Quantity"], r["*UnitAmount"], r["*AccountCode"]) == \
        ("Northwind Traders LLC", "NW-2000", "1", "1796.61", "477")


def test_headers_match_xero_templates_exactly(tmp_path):
    # first rows of ManualJournal.csv and BillTemplate.csv downloaded from Xero, 8 Dec 2026
    mj = "*Narration,*Date,Description,*AccountCode,*TaxRate,*Amount,TrackingName1,TrackingOption1,TrackingName2,TrackingOption2"
    bt = ("*ContactName,EmailAddress,POAddressLine1,POAddressLine2,POAddressLine3,POAddressLine4,POCity,PORegion,"
          "POPostalCode,POCountry,*InvoiceNumber,*InvoiceDate,*DueDate,Total,InventoryItemCode,Description,*Quantity,"
          "*UnitAmount,*AccountCode,*TaxType,TaxAmount,TrackingName1,TrackingOption1,TrackingName2,TrackingOption2,Currency")
    [pj] = write_manual_journals_csv(tmp_path / "je", [_je()], chart=CHART)
    bills = [{"invoice_no": "X1", "vendor": "V", "invoice_date": dt.date(2026, 11, 2), "account": "477", "amount": D("1")}]
    [pb] = write_bills_csv(tmp_path / "b", bills, chart=CHART)
    assert open(pj).readline().strip() == mj
    assert open(pb).readline().strip() == bt
