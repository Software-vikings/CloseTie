"""Read a check, bill or invoice, payroll summary, bank statement or loan statement from its text, and prove its math.

Fixed patterns, exact Decimal arithmetic, no model. A document whose numbers do not add up to the cent is
quarantined: it gets findings and no entry.
"""
from __future__ import annotations

import re
from datetime import date
from decimal import Decimal

from .findings import Finding
from .tabular import InputError, parse_date

KINDS = {"check": "Check", "bill": "Vendor Bill or Invoice", "payroll": "Payroll Summary", "bank_statement": "Bank Statement",
         "loan_statement": "Loan Statement"}

_UNITS = {w: n for n, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
                                     "fifteen sixteen seventeen eighteen nineteen".split())}
_TENS = {w: n * 10 for n, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
_SCALES = {"thousand": 1000, "million": 1000000, "billion": 1000000000}


def words_to_decimal(text: str) -> Decimal:
    """'One thousand two hundred and 56/100 dollars' -> Decimal('1200.56'). Anything else is an InputError."""
    clean = " ".join(str(text).lower().replace("-", " ").replace(",", " ").replace("*", " ").split())
    clean = re.sub(r"\s*\b(dollars?|only|exactly)\b", "", clean).strip(" .")
    cents = Decimal("0")
    fraction = re.search(r"(?:\band\s+)?\b(\d{1,2}|no|xx)\s*/\s*100$", clean)
    if fraction:
        cents = Decimal(int(fraction[1]) if fraction[1].isdigit() else 0) / 100
        clean = clean[:fraction.start()].strip()

    def below_thousand(words: list[str]) -> int:
        total = 0
        if len(words) >= 2 and words[1] == "hundred":
            if not 0 < _UNITS.get(words[0], 0):
                raise InputError(f"cannot read the written amount near {' '.join(words[:2])!r}")
            total, words = _UNITS[words[0]] * 100, words[2:]
            if words[:1] == ["and"]:
                words = words[1:]
        if words[:1] and words[0] in _TENS:
            total, words = total + _TENS[words[0]], words[1:]
            if words[:1] and 0 < _UNITS.get(words[0], 0) < 10:
                total, words = total + _UNITS[words[0]], words[1:]
        elif words[:1] and words[0] in _UNITS:
            total, words = total + _UNITS[words[0]], words[1:]
        if words:
            raise InputError(f"cannot read the written amount near {' '.join(words)!r}")
        return total

    words, whole, last, group = clean.split(), 0, None, []
    if not words:
        raise InputError("no written amount")
    for w in words:
        if w in _SCALES:
            if not group or (last is not None and _SCALES[w] >= last):
                raise InputError("the written amount is out of order")
            whole, last, group = whole + below_thousand(group) * _SCALES[w], _SCALES[w], []
        else:
            group.append(w)
    if group[:1] == ["and"] and whole:
        group = group[1:]
    if group:
        whole += below_thousand(group)
    return (Decimal(whole) + cents).quantize(Decimal("0.01"))


# ------------------------------------------------------------------ shared reading
_MONEY = r"-?\s*[$£€₹]?\s*-?\*{0,3}\s*(\d{1,3}(?:,\d{3})+\.\d{2}|\d+\.\d{2})"
_DATE = r"(\d{4}-\d{2}-\d{2}|\d{1,2}[/-]\d{1,2}[/-]\d{4}|[A-Za-z]{3,9}\.? \d{1,2},? \d{4}|\d{1,2} [A-Za-z]{3,9} \d{4})"


class Doc:
    def __init__(self, kind: str, text: str, date_format: str):
        self.kind, self.text, self.date_format = kind, text, date_format
        self.fields: dict[str, str] = {}
        self.findings: list[Finding] = []

    def flag(self, code: str, message: str, severity: str = "block") -> None:
        self.findings.append(Finding(code, severity, message, ref=KINDS[self.kind]))

    def one(self, pattern: str, label: str) -> str:
        """The single value a pattern finds. Two different values are ambiguous, so neither is used."""
        found = []
        for m in re.finditer(pattern, self.text, re.I | re.M):
            value = m[1].strip()
            if value and value not in found:
                found.append(value)
        if len(found) > 1:
            self.flag("AMBIGUOUS_FIELD", f"{label} appears as {' and '.join(found)}: keep one and read it again")
            return ""
        return found[0] if found else ""

    def money(self, field: str, labels: str, required: bool = False) -> Decimal | None:
        raw = self.one(rf"^[ \t]*(?:total[ \t]+)?(?:{labels})[ \t]*(?:\([^)\n]*\))?[ \t]*[:=]?[ \t]*{_MONEY}", field.replace("_", " "))
        if not raw:
            if required:
                self.flag("FIELD_MISSING", f"no {field.replace('_', ' ')} was found")
            return None
        value = Decimal(raw.replace(",", ""))
        self.fields[field] = format(value, "f")
        return value

    def day(self, field: str, labels: str, required: bool = True) -> date | None:
        raw = self.one(rf"(?:{labels})[ \t]*[:#]?[ \t]*{_DATE}", field.replace("_", " "))
        if not raw:
            if required:
                self.flag("FIELD_MISSING", f"no {field.replace('_', ' ')} was found")
            return None
        try:
            value = parse_date(raw.replace(".", ""), self.date_format)
        except (InputError, ValueError) as exc:
            self.flag("AMBIGUOUS_DATE", str(exc))
            return None
        self.fields[field] = value.isoformat()
        return value

    def words(self, field: str, pattern: str) -> str:
        value = " ".join(self.one(pattern, field.replace("_", " ")).split())
        if value:
            self.fields[field] = value
        return value

    def tie(self, code: str, label: str, computed: Decimal, printed: Decimal) -> None:
        if computed != printed:
            self.flag(code, f"{label}: the parts give {computed:,.2f} but the document says {printed:,.2f}")


def detect_kind(text: str) -> str:
    t = text.upper()
    for kind, words in (("check", ("PAY TO THE ORDER OF",)), ("payroll", ("NET PAY",)), ("loan_statement", ("PRINCIPAL", "INTEREST")),
                        ("bank_statement", ("ENDING BALANCE",)), ("bank_statement", ("CLOSING BALANCE",)), ("bill", ("INVOICE",)),
                        ("bill", ("BILL",))):
        if all(w in t for w in words):
            return kind
    raise InputError("could not tell what this document is: choose the document type")


def _same_party(a: str, b: str) -> bool:
    norm = lambda s: re.sub(r"[^a-z0-9]", "", re.sub(r"\b(llc|inc|ltd|corp|co|company|pvt|limited)\b\.?", "", s.lower()))
    return bool(norm(a)) and norm(a) == norm(b)


def _check(doc: Doc, company: str, lock_date: date | None) -> None:
    doc.words("check_number", r"(?:check[ \t]*(?:no\.?|number|#)|chk[ \t]*#)[ \t]*[:#]?[ \t]*(\d{3,10})")
    doc.words("payee", r"pay[ \t]+to[ \t]+the[ \t]+order[ \t]+of[ \t]*:?[ \t]*([^\n$]+?)[ \t]*(?:\$|$)")
    doc.words("memo", r"^[ \t]*(?:memo|for)[ \t]*:?[ \t]*([^\n]+)")
    when = doc.day("date", r"date")
    numeric = doc.one(r"\$[ \t]*\*{0,3}[ \t]*(\d{1,3}(?:,\d{3})+\.\d{2}|\d+\.\d{2})", "amount in figures")
    written = doc.one(r"^[ \t*]*([A-Za-z][A-Za-z ,\-]*?(?:(?:and )?(?:\d{1,2}|no|xx)/100)?)[ \t*]*dollars\b", "amount in words")
    if numeric:
        doc.fields["amount"] = format(Decimal(numeric.replace(",", "")), "f")
    else:
        doc.flag("FIELD_MISSING", "no amount in figures was found")
    if not written:
        doc.flag("FIELD_MISSING", "no amount in words was found, so the figures cannot be proved")
    else:
        doc.fields["amount_in_words"] = written.strip()
        try:
            value = words_to_decimal(written)
        except InputError as exc:
            doc.flag("WRITTEN_AMOUNT_UNREADABLE", str(exc))
        else:
            doc.fields["words_value"] = format(value, "f")
            if numeric:
                doc.tie("LEGAL_AMOUNT_MISMATCH", "amount in words (which legally prevails) against figures",
                        value, Decimal(doc.fields["amount"]))
    if not doc.fields.get("payee"):
        doc.flag("FIELD_MISSING", "no payee was found")
    if not company:
        doc.flag("DIRECTION_UNKNOWN", "enter your company name: it decides whether this check comes in or goes out")
    elif doc.fields.get("payee"):
        doc.fields["direction"] = "incoming" if _same_party(doc.fields["payee"], company) else "outgoing"
    if when and lock_date and when <= lock_date:
        doc.flag("BACKDATED_CHECK_PRIOR_PERIOD", f"dated {when.isoformat()}, on or before the lock date {lock_date.isoformat()}")


def _bill(doc: Doc, company: str, lock_date: date | None) -> None:
    lines = [" ".join(l.split()) for l in doc.text.splitlines() if l.strip()]
    heading = next((l for l in lines if not re.match(r"(tax )?(invoice|bill)\b|bill to", l, re.I)), "")
    bill_to = doc.words("bill_to", r"^[ \t]*bill(?:ed)?[ \t]+to[ \t]*:?[ \t]*\n?[ \t]*([^\n]+)")
    vendor = doc.words("vendor", r"^[ \t]*(?:vendor|supplier|from)[ \t]*:[ \t]*([^\n]+)") or heading
    doc.fields["vendor"] = vendor
    doc.fields["direction"] = "sales_invoice" if company and _same_party(vendor, company) else "vendor_bill"
    if company and bill_to and doc.fields["direction"] == "vendor_bill" and not _same_party(bill_to, company):
        doc.flag("BILL_TO_ANOTHER_PARTY", f"billed to {bill_to!r}, not {company!r}", "warn")
    number = doc.words("invoice_number", r"(?:invoice|bill)[ \t]*(?:no\.?|number|#)[ \t]*[:#]?[ \t]*([A-Za-z0-9\-_/]*\d[A-Za-z0-9\-_/]*)")
    if not number:
        doc.flag("FIELD_MISSING", "no invoice number was found")
    when = doc.day("invoice_date", r"(?:invoice|bill)[ \t]*date|date[ \t]+issued|^[ \t]*date")
    doc.day("due_date", r"due[ \t]*date|payment[ \t]+due", required=False)
    subtotal = doc.money("subtotal", r"sub[ \t-]*total")
    tax = doc.money("tax", r"sales[ \t]+tax|tax|vat|gst|igst")
    total = doc.money("total", r"amount[ \t]+due|balance[ \t]+due|grand[ \t]+total|invoice[ \t]+total|due|total")
    if total is None:
        doc.flag("FIELD_MISSING", "no total was found")
    elif subtotal is None:
        doc.flag("TOTAL_UNVERIFIED", "there is no subtotal, so the total has nothing to be checked against", "warn")
    else:
        doc.tie("INVOICE_MATH_ERROR", "subtotal plus tax against the total", subtotal + (tax or Decimal("0")), total)
    if when and lock_date and when <= lock_date:
        doc.flag("BACKDATED_PRIOR_PERIOD", f"dated {when.isoformat()}, on or before the lock date {lock_date.isoformat()}")


def _payroll(doc: Doc, company: str, lock_date: date | None) -> None:
    when = doc.day("pay_date", r"(?:check|pay)[ \t]*date")
    gross = doc.money("gross_wages", r"gross[ \t]*(?:pay|wages)", True)
    held = doc.money("withholdings", r"(?:employee[ \t]+)?(?:taxes[ \t]+withheld|taxes|withholdings?)", True)
    deductions = doc.money("deductions", r"(?:employee[ \t]+)?deductions")
    net = doc.money("net_pay", r"net[ \t]*pay", True)
    if doc.money("employer_taxes", r"employer[ \t]+taxes?") is None:
        doc.flag("EMPLOYER_TAXES_MISSING", "no employer taxes on the summary: the entry leaves them out", "warn")
    doc.money("employer_benefits", r"(?:employer|company)[ \t]+benefits?")
    if None not in (gross, held, net):
        doc.tie("PAYROLL_MATH_ERROR", "gross less withholdings and deductions against net pay",
                gross - held - (deductions or Decimal("0")), net)
    if when and lock_date and when <= lock_date:
        doc.flag("BACKDATED_PRIOR_PERIOD", f"dated {when.isoformat()}, on or before the lock date {lock_date.isoformat()}")


def _bank_statement(doc: Doc, company: str, lock_date: date | None) -> None:
    doc.day("statement_end_date", r"through|period[ \t]+ending|statement[ \t]*date")
    opening = doc.money("opening_balance", r"(?:beginning|opening)[ \t]+balance", True)
    deposits = doc.money("deposits", r"deposits(?:[ \t]+(?:and|&)[ \t]+(?:additions|credits))?", True)
    out = doc.money("withdrawals", r"withdrawals(?:[ \t]+(?:and|&)[ \t]+(?:debits|subtractions))?|checks[ \t]+(?:and|&)[ \t]+debits", True)
    fees = doc.money("fees", r"(?:service[ \t]+)?fees")
    closing = doc.money("closing_balance", r"(?:ending|closing)[ \t]+balance", True)
    if None not in (opening, deposits, out, closing):
        doc.tie("STATEMENT_MATH_ERROR", "opening plus deposits less withdrawals against the closing balance",
                opening + deposits - out - (fees or Decimal("0")), closing)


def _loan_statement(doc: Doc, company: str, lock_date: date | None) -> None:
    doc.day("payment_date", r"payment[ \t]+date|statement[ \t]*date|due[ \t]+date")
    doc.words("lender", r"^[ \t]*lender[ \t]*:[ \t]*([^\n]+)")
    principal = doc.money("principal", r"principal(?:[ \t]+portion|[ \t]+paid)?", True)
    interest = doc.money("interest", r"interest(?:[ \t]+portion|[ \t]+paid)?", True)
    payment = doc.money("payment", r"payment(?:[ \t]+amount)?|amount[ \t]+paid", True)
    if None not in (principal, interest, payment):
        doc.tie("LOAN_MATH_ERROR", "principal plus interest against the payment", principal + interest, payment)


_READERS = {"check": _check, "bill": _bill, "payroll": _payroll, "bank_statement": _bank_statement, "loan_statement": _loan_statement}


def extract(text: str, kind: str = "", *, company: str = "", lock_date: date | None = None, date_format: str = "auto-iso") -> dict:
    if not str(text).strip():
        raise InputError("there is no text to read")
    kind = kind or detect_kind(text)
    if kind not in KINDS:
        raise InputError("unknown document type")
    doc = Doc(kind, text.replace("\r", "").replace("\t", "  "), date_format)
    _READERS[kind](doc, company.strip(), lock_date)
    return {"kind": kind, "label": KINDS[kind], "fields": doc.fields, "findings": doc.findings,
            "quarantined": any(f.severity == "block" for f in doc.findings)}
