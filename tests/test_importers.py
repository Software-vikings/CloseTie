"""importers: .xlsx, pasted cells, real-export clean-up, amounts, dates, column overrides, hashes."""
import hashlib
import io
import json
import zipfile
from decimal import Decimal as D
from xml.sax.saxutils import escape

import pytest

from closetie import importers as im
from closetie.clearing_rec import run_clearing_rec
from closetie.money import to_money
from closetie.tabular import InputError, parse_date, read_csv

NS = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
REL = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'


def xlsx(sheets, *, shared=(), date1904=False, extra_workbook=""):
    """Build a small workbook. sheets: {name: [row xml strings]}. Style 1 is a date, style 2 a custom date."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        tabs = "".join(f'<sheet name="{n}" sheetId="{i}" r:id="rId{i}"/>' for i, n in enumerate(sheets, 1))
        pr = '<workbookPr date1904="1"/>' if date1904 else ""
        z.writestr("xl/workbook.xml", f"{extra_workbook}<workbook {NS} {REL}>{pr}<sheets>{tabs}</sheets></workbook>")
        z.writestr("xl/_rels/workbook.xml.rels", "<Relationships>" + "".join(
            f'<Relationship Id="rId{i}" Target="worksheets/sheet{i}.xml"/>' for i in range(1, len(sheets) + 1)) + "</Relationships>")
        z.writestr("xl/styles.xml", f'<styleSheet {NS}><numFmts><numFmt numFmtId="170" formatCode="dd\\-mmm\\-yyyy"/></numFmts>'
                   '<cellXfs><xf numFmtId="0"/><xf numFmtId="14"/><xf numFmtId="170"/></cellXfs></styleSheet>')
        z.writestr("xl/sharedStrings.xml", f"<sst {NS}>" + "".join(f"<si><t>{escape(s)}</t></si>" for s in shared) + "</sst>")
        for i, rows in enumerate(sheets.values(), 1):
            z.writestr(f"xl/worksheets/sheet{i}.xml", f"<worksheet {NS}><sheetData>{''.join(rows)}</sheetData></worksheet>")
    return buf.getvalue()


def s(ref, index):
    return f'<c r="{ref}" t="s"><v>{index}</v></c>'


def inline(ref, text):
    return f'<c r="{ref}" t="inlineStr"><is><t>{text}</t></is></c>'


def num(ref, value, style=0, formula=""):
    f = f"<f>{formula}</f>" if formula else ""
    return f'<c r="{ref}" s="{style}">{f}<v>{value}</v></c>'


def row(n, *cells):
    return f'<row r="{n}">{"".join(cells)}</row>'


def test_xlsx_shared_inline_formulas_dates_and_gaps():
    data = xlsx({"Empty": [], "GL": [
        row(1, s("A1", 0), s("B1", 1), s("C1", 2)),
        row(3, num("A3", "46357", 1), inline("B3", "Inline name"), num("C3", "0.30000000000000004", formula="0.1+0.2")),
        row(4, num("A4", "46357", 2), f'<c r="B4" t="str"><f>A1</f><v>cached text</v></c>', num("C4", "1234.5")),
    ]}, shared=("Date", "Name", "Total"))
    source = im.load_source("book.xlsx", data)
    rows = source.rows()                                     # first non-empty sheet
    assert rows == [["Date", "Name", "Total"], [], ["2026-12-01", "Inline name", "0.3"], ["2026-12-01", "cached text", "1234.5"]]
    assert source.rows("Empty") == []


def test_xlsx_refuses_entities_errors_and_formulas_without_values():
    with pytest.raises(InputError, match="DOCTYPE"):
        im.load_source("x.xlsx", xlsx({"a": []}, extra_workbook='<!DOCTYPE w [<!ENTITY a "b">]>'))
    with pytest.raises(InputError, match="spreadsheet error"):
        im.load_source("x.xlsx", xlsx({"a": [row(1, '<c r="A1" t="e"><v>#REF!</v></c>')]}))
    with pytest.raises(InputError, match="no saved value"):
        im.load_source("x.xlsx", xlsx({"a": [row(1, '<c r="A1"><f>1+1</f></c>')]}))
    with pytest.raises(InputError):
        im.load_source("x.xlsx", b"not a zip")


def test_excel_serial_dates_1900_and_1904():
    conv = lambda n, m=False: im.excel_serial_to_date(D(n), m).isoformat()
    assert conv(1) == "1900-01-01" and conv(59) == "1900-02-28" and conv(61) == "1900-03-01"
    with pytest.raises(InputError):
        conv(60)                                             # the 29 February 1900 that never was
    assert conv(44895, True) == "2026-12-01" and conv(46357) == "2026-12-01"
    source = im.load_source("mac.xlsx", xlsx({"a": [row(1, num("A1", "44895", 1))]}, date1904=True))
    assert source.rows() == [["2026-12-01"]]


def test_pasted_tsv_and_csv_text():
    assert im.load_source("p.tsv", b"a\tb\n1\t2,5\n").rows() == [["a", "b"], ["1", "2,5"]]
    assert im.load_source("p.csv", b'a,b\n1,"2,000.00"\n').rows()[1] == ["1", "2,000.00"]
    assert im.load_source("w.csv", "name,amount\nCaf\u00e9,\u00a35\n".encode("cp1252")).rows()[1] == ["Caf\u00e9", "\u00a35"]


def test_quickbooks_banners_blank_account_heading_total_and_footer():
    text = ('Acme Co\nTrial Balance\nAs of November 30, 2026\n\n,Account Type,Debit,Credit\nChecking,Bank,"$1,000.00",\n'
            'Equity,Equity,,"1,000.00"\nTOTAL,,"$1,000.00","$1,000.00"\n\n"Accrual Basis  Tuesday, December 1, 2026 09:00 AM GMT"\n')
    rows = im.load_source("tb.csv", text.encode()).rows()
    table = im.extract("trial_balance", rows)
    assert table.header_row == 5 and table.missing == []
    columns, data, notes = im.normalise(table)
    assert [(n, r["account"], r["debit"], r["credit"]) for n, r in data] == [(6, "Checking", "1000.00", ""), (7, "Equity", "", "1000.00")]
    assert any("total or footer" in n for n in table.notes)


def test_row_numbers_survive_normalising(tmp_path):
    table = im.extract("trial_balance", [["Title"], [], ["account", "account_type", "debit", "credit"], ["Cash", "Bank", "1", ""]])
    columns, data, _ = im.normalise(table)
    out = im.write_canonical(tmp_path / "tb.csv", columns, data)
    assert read_csv(out, required=("account",))[0]["_row"] == 4


def test_xero_aliases_and_section_headings():
    rows = [["Supplier", "Total Due"], ["Vend", "10.00"], ["Total", "10.00"]]
    table = im.extract("ap_aging", rows)
    assert table.missing == [] and [r["vendor"] for _, r in table.data] == ["Vend", "Total"]   # the printed total is kept for footing
    gl = [["Date", "Num", "Name", "Debit", "Credit"], ["Checking"], ["11/02/2026", "1", "A", "5.00", ""], ["Total for Checking", "", "", "5.00", ""]]
    table = im.extract("general_ledger", gl)
    assert table.missing == [] and table.data[0][1]["account"] == "Checking" and len(table.data) == 1


@pytest.mark.parametrize("raw, expected", [
    ("$1,234.50", "1234.50"), ("\u00a31,234.50", "1234.50"), ("\u20ac1.234,50", "1234.50"), ("\u20b91,23,456.00", "123456.00"),
    ("(1,250.00)", "-1250.00"), ("$(5.00)", "-5.00"), ("1250.00-", "-1250.00"), ("\u22125.00", "-5.00"), ("500.00 Dr", "500.00"), ("500.00 Cr", "-500.00")])
def test_amount_formats(raw, expected):
    assert to_money(raw) == D(expected)


@pytest.mark.parametrize("raw", ["(5.00) Cr", "-5.00-", "1,23,456", "12.345"])
def test_unclear_amounts_are_refused(raw):
    with pytest.raises(ValueError):
        to_money(raw)


def test_dr_cr_follow_the_column():
    table = im.extract("trial_balance", [["account", "account_type", "debit", "credit"], ["Eq", "Equity", "", "500.00 Cr"]])
    assert im.normalise(table)[1][0][1]["credit"] == "500.00"
    table = im.extract("schedules", [["entity", "account", "schedule_type", "schedule_balance"], ["A", "Cash", "Rec", "5.00 Cr"]])
    with pytest.raises(InputError, match="Dr/Cr"):
        im.normalise(table)


def test_ambiguous_slash_date_is_refused_under_auto_iso():
    with pytest.raises(InputError, match="ambiguous"):
        parse_date("04/05/2026", "auto-iso")
    assert parse_date("04/05/2026", "mdy").isoformat() == "2026-04-05"
    assert parse_date("04/05/2026", "dmy").isoformat() == "2026-05-04"
    assert parse_date("25/11/2026", "auto-iso").isoformat() == "2026-11-25"
    assert parse_date("05/05/2026", "auto-iso").isoformat() == "2026-05-05"
    assert parse_date("Nov 3, 2026", "auto-iso").isoformat() == "2026-11-03"
    with pytest.raises(ValueError):
        parse_date("25/11/2026", "mdy")
    table = im.extract("bank_deposits", [["Date", "Amount"], ["04/05/2026", "1.00"]])
    with pytest.raises(InputError, match="row 2"):
        im.normalise(table)


def test_column_overrides():
    rows = [["Ledger line", "Kind", "In", "Out"], ["Cash", "Bank", "1.00", ""]]
    assert im.extract("trial_balance", rows).missing == ["account", "account_type", "debit", "credit"]
    table = im.extract("trial_balance", rows, {"account": "Ledger line", "account_type": 1, "debit": "In", "credit": "Out"})
    assert table.missing == [] and im.normalise(table)[1][0][1]["debit"] == "1.00"
    with pytest.raises(InputError):
        im.extract("trial_balance", rows, {"account": "No such column"})


def test_processor_export_headers_and_negative_fees(tmp_path):
    rows = [["id", "Created (UTC)", "Gross", "Fee", "Net"], ["po_1", "2026-11-03 10:00", "100.00", "-3.00", "97.00"]]
    table = im.extract("processor_payouts", rows)
    assert table.missing == []
    columns, data, notes = im.normalise(table)
    rec = data[0][1]
    assert (rec["payout_id"], rec["payout_date"], rec["processing_fees"], rec["refunds"]) == ("po_1", "2026-11-03", "3.00", "0.00")
    assert any("negative" in n for n in notes)


def test_detect_kind():
    assert im.detect_kind([["customer", "total"]], "x.csv") == "ar_aging"
    head = [["entity", "account", "account_type", "debit", "credit"]]
    assert im.detect_kind(head, "tb_prior.csv") == "tb_prior" and im.detect_kind(head, "tb_current.csv") == "tb_current"


def test_summary_and_report_carry_input_hashes(tmp_path, monkeypatch):
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "0")
    files = {"processor_payouts.csv": "payout_id,payout_date,gross_sales,processing_fees,refunds,disputes_chargebacks,reserve_hold,net_payout\n",
             "bank_deposits.csv": "bank_date,bank_ref,description,amount\n", "clearing_gl.csv": "gl_date,txn_id,memo,debit,credit\n"}
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    out = tmp_path / "out"
    run_clearing_rec(tmp_path, out, processor="stripe", period_end="2026-11-30")
    j = json.loads((out / "summary.json").read_text())
    assert j["run_at_utc"] == "1970-01-01T00:00:00Z"
    digest = hashlib.sha256(files["bank_deposits.csv"].encode()).hexdigest()[:16]
    assert {"file": "bank_deposits.csv", "rows": 0, "sha256": digest} in j["inputs"]
    assert digest in (out / "clearing_rec_report.html").read_text()
