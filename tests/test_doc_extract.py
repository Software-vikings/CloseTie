from datetime import date
from decimal import Decimal

import pytest

from closetie import doc_extract as d
from closetie.tabular import InputError

CHECK = """Check No. 101
Date: 2026-11-18
PAY TO THE ORDER OF: Harbor Properties   $3,250.00
Three thousand two hundred fifty and 00/100 DOLLARS
"""


@pytest.mark.parametrize("words,value", [("Five and 05/100", "5.05"), ("One hundred and five dollars", "105.00"),
                                         ("Twelve hundred and no/100", "1200.00"), ("Two million, three thousand one and 99/100", "2003001.99")])
def test_written_amounts(words, value):
    assert d.words_to_decimal(words) == Decimal(value)


@pytest.mark.parametrize("words", ["", "about fifty", "fifty twelve", "thousand five", "one thousand two million"])
def test_unreadable_words_are_refused(words):
    with pytest.raises(InputError):
        d.words_to_decimal(words)


def codes(doc):
    return {f.code for f in doc["findings"] if f.severity == "block"}


def test_check_ties_words_to_figures_and_knows_direction():
    doc = d.extract(CHECK, company="Northstar LLC")
    assert doc["kind"] == "check" and not doc["quarantined"] and doc["fields"]["direction"] == "outgoing"
    assert d.extract(CHECK, company="Harbor Properties Inc.")["fields"]["direction"] == "incoming"
    assert codes(d.extract(CHECK.replace("fifty and", "forty and"), company="N")) == {"LEGAL_AMOUNT_MISMATCH"}
    assert "DIRECTION_UNKNOWN" in codes(d.extract(CHECK))
    assert "BACKDATED_CHECK_PRIOR_PERIOD" in codes(d.extract(CHECK, company="N", lock_date=date(2026, 11, 30)))


@pytest.mark.parametrize("text,kind,code", [
    ("Payroll\nPay Date: 2026-11-13\nGross Pay: 100.00\nTaxes Withheld: 20.00\nNet Pay: 80.01", "payroll", "PAYROLL_MATH_ERROR"),
    ("Statement Date: 2026-11-30\nBeginning Balance: 100.00\nDeposits: 10.00\nWithdrawals: 5.00\nEnding Balance: 105.01", "bank_statement", "STATEMENT_MATH_ERROR"),
    ("Payment Date: 2026-11-05\nPrincipal: 10.00\nInterest: 2.00\nPayment Amount: 12.01", "loan_statement", "LOAN_MATH_ERROR"),
    ("Acme\nINVOICE\nInvoice Number: 7\nInvoice Date: 2026-11-01\nSubtotal: 10.00\nTax: 1.00\nTotal: 11.01", "bill", "INVOICE_MATH_ERROR"),
])
def test_one_cent_off_is_quarantined(text, kind, code):
    doc = d.extract(text)
    assert doc["kind"] == kind and doc["quarantined"] and code in codes(doc)


def test_two_different_totals_are_not_chosen_between():
    doc = d.extract("Acme\nINVOICE\nInvoice Number: 7\nInvoice Date: 2026-11-01\nTotal: 11.00\nTotal Due: 12.00")
    assert "AMBIGUOUS_FIELD" in codes(doc)


def test_an_ambiguous_date_is_not_guessed():
    doc = d.extract("Payment Date: 03/04/2026\nPrincipal: 10.00\nInterest: 2.00\nPayment Amount: 12.00")
    assert "AMBIGUOUS_DATE" in codes(doc)
