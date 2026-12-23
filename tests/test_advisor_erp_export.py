import csv
import datetime as dt
import io
import xml.etree.ElementTree as ET
import zipfile
from decimal import Decimal

import pytest

from closetie import advisor, doc_extract, netsuite, tally
from closetie.qbo import Journal, JournalLine
from closetie.tabular import InputError

D = Decimal


def journal(memo="Rent", account="Rent Expense"):
    return Journal("J-1", dt.date(2026, 11, 3), [JournalLine(account, D("10.00")), JournalLine("Checking Account", credit=D("10.00"))], memo)


def rows(path):
    with path.open(newline="", encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


def test_all_forty_events_render_for_four_systems():
    assert len(advisor.events()) == 40
    for e in advisor.events():
        bp = advisor.blueprint(e["event_id"])
        assert all(bp["steps"][k] for k in ("qbo", "xero", "netsuite", "tally"))
    assert advisor.search("loan payment")[0]["event_id"] == "EVT_021"


def test_an_unbalanced_entry_is_refused():
    with pytest.raises(InputError):
        advisor.blueprint("EVT_021", lines=[{"code": "1000", "account": "Checking", "debit": "1.00", "credit": ""}])


def test_netsuite_journal(tmp_path):
    out = netsuite.write_journal_csv(tmp_path / "j.csv", [journal()], subsidiary="North")
    got = rows(out)
    assert got[0]["Date"] == "11/03/2026" and got[0]["Posting Period"] == "Nov 2026" and got[1]["Credit"] == "10.00"


def test_tally_sheet_and_xml():
    with pytest.raises(ValueError):
        tally.voucher_xml([{"journal": journal(memo="=cmd")}])
    vouchers = [{"journal": journal(memo="A & <x>"), "type": "Payment"}]
    with zipfile.ZipFile(io.BytesIO(tally.xlsx_bytes(vouchers))) as z:
        sheet = z.read("xl/worksheets/sheet1.xml").decode()
        ET.fromstring(sheet)
    assert "<f>" not in sheet and "Ledger Amount Dr/Cr" in sheet
    root = ET.fromstring(tally.voucher_xml(vouchers))
    entries = root.findall(".//LEDGERENTRIES.LIST")
    assert [(e.findtext("ISDEEMEDPOSITIVE"), e.findtext("AMOUNT")) for e in entries] == [("Yes", "-10.00"), ("No", "10.00")]
    assert root.findtext(".//DATE") == "20261103" and sum(D(e.findtext("AMOUNT")) for e in entries) == 0


def test_text_a_spreadsheet_would_run_is_refused(tmp_path):
    with pytest.raises(ValueError):
        netsuite.write_journal_csv(tmp_path / "j.csv", [journal()], subsidiary="=HYPERLINK(1)")


def test_a_bill_becomes_bill_files_and_never_a_journal(tmp_path):
    doc = doc_extract.extract("Comcast Business\nINVOICE\nInvoice Number: 7\nInvoice Date: 2026-11-01\nSubtotal: 10.00\nTax: 1.00\nTotal: 11.00")
    bp = advisor.from_document(doc)
    assert bp["record_as"] == "bill" and bp["total"] == "11.00"
    held = advisor.export_blueprint(tmp_path, bp, subsidiary="N")
    names = {p.name for p in tmp_path.iterdir()}
    assert {"qbo_bills.csv", "xero_bills.csv", "netsuite_vendor_bills.csv", "tally_vouchers.xml"} <= names
    assert not any("journal" in n for n in names) and held


def test_payroll_entry_balances(tmp_path):
    doc = doc_extract.extract("Pay Date: 2026-11-13\nGross Pay: 100.00\nTaxes Withheld: 20.00\nNet Pay: 80.00\nEmployer Taxes: 7.65")
    bp = advisor.from_document(doc)
    assert bp["total"] == "107.65"
    advisor.export_blueprint(tmp_path, bp, subsidiary="N")
    assert {"qbo_journal.csv", "netsuite_journal.csv", "xero_manual_journal.csv"} <= {p.name for p in tmp_path.iterdir()}


def test_a_quarantined_document_gets_no_entry():
    doc = doc_extract.extract("Payment Date: 2026-11-05\nPrincipal: 10.00\nInterest: 2.00\nPayment Amount: 13.00")
    assert advisor.from_document(doc) is None
