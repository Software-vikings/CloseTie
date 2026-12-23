"""TallyPrime files: the Accounting Vouchers Excel sheet and an XML voucher request. Files only: nothing is sent.

XML shape and signs follow Tally's sample page (help.tallysolutions.com/sample-xml/, read 22 Dec 2026): a debit line is
ISDEEMEDPOSITIVE Yes with a negative AMOUNT, a credit line No with a positive AMOUNT, dates YYYYMMDD.
"""
from __future__ import annotations

import io
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

from .qbo import check_import_text

COLUMNS = ["Voucher Date", "Voucher Type Name", "Voucher Number", "Ledger Name", "Ledger Amount", "Ledger Amount Dr/Cr",
           "Bill Name (Ref)", "Instrument/Cheque No.", "Narration"]
VOUCHER_TYPES = ("Payment", "Receipt", "Contra", "Journal", "Sales", "Purchase", "Credit Note", "Debit Note")


def _checked(vouchers) -> list:
    for v in vouchers:
        j = v["journal"]
        j.validate()
        if v.get("type", "Journal") not in VOUCHER_TYPES:
            raise ValueError(f"unknown Tally voucher type {v.get('type')!r}")
        check_import_text(f"voucher {j.number}", {"reference": v.get("ref", ""), "cheque number": v.get("instrument", "")})
    return list(vouchers)


def _column(i: int) -> str:
    return "ABCDEFGHI"[i]


def xlsx_bytes(vouchers) -> bytes:
    """One sheet, every cell a plain value (inline text or number), so nothing in it can run as a formula."""
    rows = [[(c, False) for c in COLUMNS]]
    for v in _checked(vouchers):
        j = v["journal"]
        for l in j.lines:
            rows.append([(f"{j.date:%d-%m-%Y}", False), (v.get("type", "Journal"), False), (j.number, False), (l.account, False),
                         (format(l.debit or l.credit, "f"), True), ("Dr" if l.debit else "Cr", False),
                         (v.get("ref", ""), False), (v.get("instrument", ""), False), (j.memo, False)])
    sheet = []
    for r, row in enumerate(rows, 1):
        cells = "".join(f'<c r="{_column(i)}{r}"><v>{escape(value)}</v></c>' if number else
                        f'<c r="{_column(i)}{r}" t="inlineStr"><is><t xml:space="preserve">{escape(value)}</t></is></c>'
                        for i, (value, number) in enumerate(row) if value != "")
        sheet.append(f'<row r="{r}">{cells}</row>')
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    pkg = "http://schemas.openxmlformats.org/package/2006"
    kind = "application/vnd.openxmlformats-officedocument.spreadsheetml"
    parts = {
        "[Content_Types].xml": f'<Types xmlns="{pkg}/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                               f'<Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="{kind}.sheet.main+xml"/>'
                               f'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="{kind}.worksheet+xml"/></Types>',
        "_rels/.rels": f'<Relationships xmlns="{pkg}/relationships"><Relationship Id="rId1" Type="{rel}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/workbook.xml": f'<workbook xmlns="{main}" xmlns:r="{rel}"><sheets><sheet name="Accounting Vouchers" sheetId="1" r:id="rId1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": f'<Relationships xmlns="{pkg}/relationships"><Relationship Id="rId1" Type="{rel}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>',
        "xl/worksheets/sheet1.xml": f'<worksheet xmlns="{main}"><sheetData>{"".join(sheet)}</sheetData></worksheet>',
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, body in parts.items():
            z.writestr(name, '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' + body)
    return out.getvalue()


def write_xlsx(path: Path, vouchers) -> Path:
    Path(path).write_bytes(xlsx_bytes(vouchers))
    return Path(path)


def voucher_xml(vouchers) -> str:
    """The XML a person can import in TallyPrime (or post to its local port 9000). This only builds the text."""
    out = ["<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Import</TALLYREQUEST><TYPE>Data</TYPE><ID>Vouchers</ID></HEADER>",
           "<BODY><DESC></DESC><DATA><TALLYMESSAGE>"]
    for v in _checked(vouchers):
        j, kind = v["journal"], v.get("type", "Journal")
        out.append(f"<VOUCHER><DATE>{j.date:%Y%m%d}</DATE><VOUCHERTYPENAME>{kind}</VOUCHERTYPENAME>"
                   f"<VOUCHERNUMBER>{escape(j.number)}</VOUCHERNUMBER><PERSISTEDVIEW>Accounting Voucher View</PERSISTEDVIEW>"
                   f"<ISINVOICE>No</ISINVOICE><NARRATION>{escape(j.memo)}</NARRATION>")
        for l in j.lines:
            flag, amount = ("Yes", -l.debit) if l.debit else ("No", l.credit)
            out.append(f"<LEDGERENTRIES.LIST><LEDGERNAME>{escape(l.account)}</LEDGERNAME><ISDEEMEDPOSITIVE>{flag}</ISDEEMEDPOSITIVE>"
                       f"<AMOUNT>{amount:.2f}</AMOUNT></LEDGERENTRIES.LIST>")
        out.append("</VOUCHER>")
    out.append("</TALLYMESSAGE></DATA></BODY></ENVELOPE>")
    return "".join(out)
