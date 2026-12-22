"""bank-audit: merchant cleaning, the ten checks, suggestions, the exact subset-sum solver and the command itself."""
import csv
import json
from decimal import Decimal as D
from pathlib import Path

import pytest

from closetie.accounts import classify
from closetie.bank_audit import run_bank_audit
from closetie.cli import main
from closetie.how_to_fix import HOW_TO_FIX
from closetie.merchants import clean_merchant
from closetie.subset_match import solve
from closetie.tabular import InputError

SAMPLE = Path(__file__).resolve().parents[1] / "examples" / "input" / "bank_audit"
CHECKS = ("CC_PAYMENT_EXPENSED", "PAYROLL_NET_NOT_SPLIT", "VENDOR_CATEGORY_DRIFT", "BLANK_PAYEE_POSTING", "MIXED_MERCHANT_REVIEW",
          "OWNER_EQUITY_LEAK", "DIRECTION_MISMATCH", "CARD_SIGN_INVERSION", "NSF_BOUNCED_CHECK_CHAIN", "UNCATEGORIZED_DUMP")


def rows(path):
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def run(tmp_path, feed, ledger="", items=None, rules=None, **kw):
    """Small books. feed lines: "date,description,amount[,account,type]"; ledger: (date, txn, name, memo, debit account, credit account, amount)."""
    src = tmp_path / "in"
    src.mkdir(exist_ok=True)
    (src / "bank_feed.csv").write_text("date,description,amount,account,account_type\n" + "\n".join(feed) + "\n", encoding="utf-8")
    lines = []
    for day, txn, name, memo, dr, cr, amount in ledger or []:
        lines += [f"{day},{txn},{dr},{name},{memo},{amount},", f"{day},{txn},{cr},{name},{memo},,{amount}"]
    (src / "posted_gl.csv").write_text("date,txn_id,account,name,memo,debit,credit\n" + "\n".join(lines) + "\n", encoding="utf-8")
    if items:
        (src / "open_ar_ap.csv").write_text("item_type,doc_id,party,date,amount\n" + "\n".join(items) + "\n", encoding="utf-8")
    if rules:
        (src / "vendor_rules.csv").write_text("pattern,account,payee,direction\n" + "\n".join(rules) + "\n", encoding="utf-8")
    summary = run_bank_audit(src, tmp_path / "out", company="Test Co", **kw)
    return summary, rows(tmp_path / "out" / "findings.csv")


def codes(found):
    return [f["code"] for f in found]


def test_merchant_cleaning_keeps_to_known_names():
    assert clean_merchant("MICROSOFT*OFFICE 365 CARD 4173") == "Microsoft"
    assert clean_merchant("AMEX EPAYMENT ACH PMT") == "American Express"
    assert clean_merchant("ADP PAYROLL FEES 88412") == "ADP"
    assert clean_merchant("AMZN MKTP US*2K9X1") == "Amazon"
    assert clean_merchant("SQ *BLUE BOTTLE COFFEE 0093") == "Blue Bottle Coffee"
    assert clean_merchant("DISCOVERY TOURS 22") == "Discovery Tours"      # not the card issuer


def test_account_families():
    assert classify("Payroll Liabilities") == "liability" and classify("Equipment Rental") == "expense"
    assert classify("Bank Charges") == "expense" and classify("Business Checking") == "bank"
    assert classify("Anything", "Other Current Liability") == "liability" and classify("Mystery Box") == "unknown"


def test_solver_unique_ambiguous_and_limits():
    money = [D("7000.00"), D("5000.00"), D("2000.00"), D("7000.00")]
    combos, complete = solve(money, D("14000.00"))
    assert complete and combos == [(0, 3), (0, 1, 2), (1, 2, 3)]           # every combination, not just the first
    assert solve([D("0.10"), D("0.20"), D("0.31")], D("0.30")) == ([(0, 1)], True)
    assert solve([D("1.00")] * 7, D("7.00")) == ([], True)                 # no more than six items
    assert solve([D("-5.00"), D("15.00")], D("10.00")) == ([], True)       # credits are never used
    assert solve([D("1.00")] * 30, D("6.00"), max_nodes=10)[1] is False


def test_sample_fires_all_ten_checks_and_writes_every_output(tmp_path):
    summary = run_bank_audit(SAMPLE, tmp_path, company="Northstar Services LLC", owners=["Jordan Avery"])
    found = rows(tmp_path / "findings.csv")
    assert set(CHECKS) <= set(codes(found))
    assert summary["counts"]["block"] == 6 and summary["multi_match"]["AMBIGUOUS_MULTI_MATCH"] == 1
    assert all(f["code"] in HOW_TO_FIX for f in found)
    for name in ("categorization_suggestions.csv", "multi_matches.csv", "summary.json", "bank_audit_report.html"):
        assert (tmp_path / name).stat().st_size
    ambiguous = [m for m in rows(tmp_path / "multi_matches.csv") if m["result"] == "AMBIGUOUS_MULTI_MATCH"]
    assert [m["item_ids"] for m in ambiguous] == ["INV-101 + INV-104", "INV-101 + INV-102 + INV-103", "INV-102 + INV-103 + INV-104"]
    suggestions = rows(tmp_path / "categorization_suggestions.csv")
    office = suggestions[0]
    assert office["raw_description"] == "MICROSOFT*OFFICE 365 CARD 4173" and office["cleaned_payee"] == "Microsoft"
    assert office["classification"] == "HISTORICAL_CONSENSUS" and office["suggested_account"] == "Software Subscriptions"
    assert "Office 365" not in office["basis"]                               # no earlier memo travels into a suggestion
    page = (tmp_path / "bank_audit_report.html").read_text(encoding="utf-8")
    assert "SHA-256" in page and "How to fix" in page and "http://" not in page and "https://" not in page
    assert json.loads((tmp_path / "summary.json").read_text())["inputs"][0]["file"] == "bank_feed.csv"


def test_clean_books_raise_nothing(tmp_path):
    summary, found = run(tmp_path, ["2026-11-03,COMCAST BUSINESS,-189.40"],
                         [("2026-11-03", "E1", "Comcast", "Internet", "Utilities", "Business Checking", "189.40")])
    assert found == [] and summary["counts"]["block"] == 0


@pytest.mark.parametrize("account,flagged", [("Office Expense", True), ("Corporate Credit Card", False)])
def test_card_payment(tmp_path, account, flagged):
    _, found = run(tmp_path, ["2026-11-04,AMEX EPAYMENT ACH PMT,-900.00"],
                   [("2026-11-04", "E1", "American Express", "Pay", account, "Business Checking", "900.00")])
    assert ("CC_PAYMENT_EXPENSED" in codes(found)) is flagged


def test_payroll_split_is_accepted(tmp_path):
    src = tmp_path / "in"
    src.mkdir()
    (src / "bank_feed.csv").write_text("date,description,amount\n2026-11-05,GUSTO PAYROLL,-1000.00\n", encoding="utf-8")
    (src / "posted_gl.csv").write_text("date,txn_id,account,name,memo,debit,credit\n2026-11-05,P1,Wages Expense,Gusto,,900.00,\n"
                                       "2026-11-05,P1,Payroll Tax Expense,Gusto,,100.00,\n2026-11-05,P1,Business Checking,Gusto,,,1000.00\n", encoding="utf-8")
    run_bank_audit(src, tmp_path / "out", company="T")
    assert "PAYROLL_NET_NOT_SPLIT" not in codes(rows(tmp_path / "out" / "findings.csv"))


def test_a_refund_is_not_a_direction_mismatch(tmp_path):
    _, found = run(tmp_path, ["2026-11-10,STAPLES REFUND,40.00"],
                   [("2026-11-10", "D1", "Staples", "Refund", "Business Checking", "Office Supplies", "40.00")])
    assert "DIRECTION_MISMATCH" not in codes(found)


def test_equal_in_and_out_with_unrelated_parties_is_not_a_bounce(tmp_path):
    _, found = run(tmp_path, ["2026-11-01,DEPOSIT REDWOOD DENTAL,5000.00", "2026-11-03,EASTGATE PROPERTIES RENT,-5000.00"])
    assert "NSF_BOUNCED_CHECK_CHAIN" not in codes(found)


def test_correct_card_signs_are_left_alone(tmp_path):
    _, found = run(tmp_path, ["2026-11-02,UBER TRIP,-20.00,Card,Credit Card", "2026-11-09,PAYMENT THANK YOU,20.00,Card,Credit Card"])
    assert "CARD_SIGN_INVERSION" not in codes(found)


def test_rules_that_disagree_go_to_a_person(tmp_path):
    run(tmp_path, ["2026-11-02,UBER EATS 1,-20.00"], rules=["UBER,Travel,,", "UBER EATS,Meals,,"])
    line = rows(tmp_path / "out" / "categorization_suggestions.csv")[0]
    assert line["classification"] == "NEEDS_HUMAN_REVIEW" and line["suggested_account"] == ""


def test_history_with_one_conflict_is_not_consensus(tmp_path):
    past = [(f"2026-0{m}-02", f"E{m}", "Zoom", "", "Software Subscriptions" if m < 9 else "Utilities", "Business Checking", "15.00") for m in (6, 7, 8, 9)]
    run(tmp_path, ["2026-11-02,ZOOM.US 999,-15.00"], past)
    assert rows(tmp_path / "out" / "categorization_suggestions.csv")[0]["classification"] == "NEEDS_HUMAN_REVIEW"


def test_the_same_invoice_is_never_claimed_twice(tmp_path):
    _, found = run(tmp_path, ["2026-11-02,DEPOSIT A,300.00", "2026-11-03,DEPOSIT B,300.00"],
                   items=["AR,I-1,X,2026-10-01,100.00", "AR,I-2,Y,2026-10-02,200.00"])
    assert codes(found) == ["AMBIGUOUS_MULTI_MATCH", "AMBIGUOUS_MULTI_MATCH"]


def test_bad_input_is_refused(tmp_path):
    with pytest.raises(InputError, match="amount is empty"):
        run(tmp_path, ["2026-11-02,X,"])
    with pytest.raises(InputError, match="direction"):
        run(tmp_path, ["2026-11-02,X,1.00"], rules=["X,Travel,,sideways"])
    with pytest.raises(InputError, match="company"):
        run_bank_audit(SAMPLE, tmp_path / "o", company=" ")


def test_cli(tmp_path, capsys):
    args = ["bank-audit", "--in", str(SAMPLE), "--company", "Northstar", "--owner", "Jordan Avery", "--out", str(tmp_path)]
    assert main(args) == 0
    assert main(args + ["--strict"]) == 1
    assert main(["bank-audit", "--in", str(tmp_path / "missing"), "--company", "N", "--out", str(tmp_path)]) == 2
