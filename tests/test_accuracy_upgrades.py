"""v2 checks: ledger balance, sub-ledger causes, voids, near-duplicates, clawbacks, ties, equation, name drift, RE, fix guides."""
import re
from decimal import Decimal as D
from pathlib import Path

from closetie.cleanup_audit import CODE_TITLES
from closetie.how_to_fix import HOW_TO_FIX

from test_cleanup_audit import BASE_TB, codes, make, rows, txn
from test_clearing_rec import clean_gl
from test_clearing_rec import make as clearing
from test_close_binder import CUR, PRI
from test_close_binder import make as binder


def found(out, code):
    return [r for r in rows(out / "findings.csv") if r["code"] == code]


def test_unbalanced_gl_txn_is_pinpointed(tmp_path):
    gl = txn("OK", "2026-11-02", [("Rent", "5.00", ""), ("Business Checking", "", "5.00")]) + txn("BAD", "2026-11-03", [("Rent", "100.00", ""), ("Business Checking", "", "90.00")])
    s, out = make(tmp_path, gl=gl)
    [f] = found(out, "UNBALANCED_GL_TXN")
    assert f["ref"] == "BAD" and f["severity"] == "block" and f["dollar_impact"] == "10.00"
    assert all(x in f["message"] for x in ("2026-11-03", "Rent", "Business Checking"))


def test_tb_gap_with_balanced_ledger_points_at_the_tb(tmp_path):
    tb = [("Business Checking", "Bank", "1000.00", ""), ("Owner Equity", "Equity", "", "900.00")]
    gl = txn("OK", "2026-11-02", [("Rent", "5.00", ""), ("Business Checking", "", "5.00")])
    s, out = make(tmp_path, tb=tb, ar=[], ap=[], gl=gl)
    assert "missing or truncated account row" in found(out, "TB_OUT_OF_BALANCE")[0]["message"]
    assert "missing or truncated account row" in (out / "cleanup_audit_pack.html").read_text()


def test_direct_subledger_entries_are_cited(tmp_path):
    ar = [("Acme", "", "", "", "", "", "450.00")]                       # aging is 50 short of the trial balance
    gl = txn("JE-7", "2026-11-02", [("Accounts Receivable", "50.00", ""), ("Rent", "", "50.00")], name="Journal")
    gl += txn("INV-1", "2026-11-02", [("Accounts Receivable", "10.00", ""), ("Rent", "", "10.00")], name="Acme")
    s, out = make(tmp_path, ar=ar, gl=gl)
    [f] = found(out, "DIRECT_SUBLEDGER_JE")
    assert f["ref"] == "JE-7" and f["severity"] == "block"             # it explains the variance to the cent
    blank = txn("X1", "2026-11-02", [("Accounts Receivable", "7.00", ""), ("Rent", "", "7.00")], name="")
    (tmp_path / "w").mkdir()
    s, out = make(tmp_path / "w", ar=ar, gl=blank)
    assert [(x["ref"], x["severity"]) for x in found(out, "DIRECT_SUBLEDGER_JE")] == [("X1", "warn")]


def test_voided_pair_is_neither_duplicate_nor_stale(tmp_path):
    pay = [("Rent", "800.00", ""), ("Business Checking", "", "800.00")]
    void = [("Rent", "", "800.00"), ("Business Checking", "800.00", "")]
    gl = txn("A", "2026-08-01", pay, name="L", cleared="") + txn("V", "2026-08-01", void, name="L", cleared="")
    s, out = make(tmp_path, gl=gl)
    assert not found(out, "DUPLICATE_TXN") and not found(out, "STALE_UNCLEARED") and not found(out, "POSSIBLE_DUPLICATE_TXN")


def test_possible_duplicate_within_three_days_is_never_drafted(tmp_path):
    lines = [("Rent", "800.00", ""), ("Business Checking", "", "800.00")]
    gl = txn("A", "2026-11-01", lines, name="L") + txn("B", "2026-11-04", lines, name="L") + txn("C", "2026-11-20", lines, name="L")
    s, out = make(tmp_path, gl=gl)
    f = found(out, "POSSIBLE_DUPLICATE_TXN")
    assert f and {x["ref"] for x in f} == {"B"} and all(x["severity"] == "warn" for x in f) and s["aje_count"] == 0


def test_negative_clawback_payout_ties_three_ways(tmp_path):
    payouts = [("po_1", "2026-11-03", "0.00", "0.00", "100.00", "0.00", "0.00", "-100.00")]
    gl = [("2026-11-03", "R", "Stripe refund po_1", "", "100.00"), ("2026-11-05", "D", "Stripe payout po_1", "100.00", "")]
    s, out = clearing(tmp_path, payouts=payouts, bank=[("2026-11-05", "DB1", "STRIPE po_1", "-100.00")], gl=gl)
    assert s["matched_three_way"] == 1 and s["counts"]["block"] == s["counts"]["warn"] == 0
    assert D(s["clearing_balance"]) == 0 and D(s["unexplained_clearing"]) == 0


def test_tied_bank_deposits_are_not_picked(tmp_path):
    bank = [("2026-11-05", "ACH1", "STRIPE TRANSFER", "970.00"), ("2026-11-05", "ACH2", "STRIPE TRANSFER", "970.00")]
    s, out = clearing(tmp_path, bank=bank)
    assert found(out, "AMBIGUOUS_BANK_MATCH")[0]["severity"] == "warn"
    assert not found(out, "PAYOUT_NOT_DEPOSITED") and s["matched_three_way"] == 0
    assert rows(out / "three_way_rec.csv")[0]["bank_ref"] == ""


def test_tied_ledger_credits_are_not_picked(tmp_path):
    gl = clean_gl()[:2] + [("2026-11-04", "U1", "transfer", "", "970.00"), ("2026-11-02", "U2", "transfer", "", "970.00")]
    s, out = clearing(tmp_path, gl=gl)
    assert found(out, "AMBIGUOUS_GL_MATCH") and not found(out, "BANK_NOT_IN_GL")
    assert rows(out / "three_way_rec.csv")[0]["gl_payout_amount"] == ""
    assert "Candidate causes" in (out / "clearing_rec_report.html").read_text()      # both credits leave a residual


def test_accounting_equation_check(tmp_path):
    s, out = binder(tmp_path)
    assert [r["status"] for r in rows(out / "accounting_equation.csv")] == ["PROVED"] * 3
    cur = [r if r[:2] != ("A", "Cash") else ("A", "Cash", "Mystery", "1000.00", "") for r in CUR]
    s, out = binder(tmp_path / "x", cur=cur)
    assert "A" in {r["ref"] for r in found(out, "ACCOUNTING_EQ_CHECK")}


def test_account_name_drift(tmp_path):
    cur = CUR + [("A", "Accounts Payable", "Accounts Payable", "", "1.00"), ("A", "Suspense", "Other Current Asset", "1.00", ""),
                 ("B", "Accounts Payable (A/P)", "Accounts Payable", "", "1.00"), ("B", "Suspense", "Other Current Asset", "1.00", ""),
                 ("A", "Prepaid Insurance", "Other Current Asset", "0.00", ""), ("B", "Prepaid Ins.", "Other Current Asset", "0.00", "")]
    s, out = binder(tmp_path, cur=cur)
    assert {r["ref"] for r in found(out, "ACCOUNT_NAME_DRIFT")} == {"Accounts Payable / Accounts Payable (A/P)", "Prepaid Ins. / Prepaid Insurance"}


def test_retained_earnings_movement_outside_year_end(tmp_path):
    cur = CUR + [("A", "Retained Earnings", "Equity", "", "100.00"), ("A", "Cash two", "Bank", "100.00", "")]
    pri = PRI + [("A", "Retained Earnings", "Equity", "", "60.00"), ("A", "Cash two", "Bank", "60.00", "")]
    s, out = binder(tmp_path, cur=cur, pri=pri)
    assert found(out, "PRIOR_RE_CHANGE")[0]["severity"] == "warn"
    from closetie.close_binder import run_close_binder
    run_close_binder(tmp_path / "in", tmp_path / "ye", period_end="2026-12-31", group="G")
    assert not found(tmp_path / "ye", "PRIOR_RE_CHANGE")


def test_every_finding_code_has_a_title_and_fix_steps():
    source = "".join((Path(__file__).resolve().parents[1] / "src" / "closetie" / n).read_text() for n in ("cleanup_audit.py", "close_binder.py", "clearing_rec.py"))
    used = set(re.findall(r'add\(\s*"([A-Z][A-Z_]+)"', source)) | set(CODE_TITLES)
    used |= set(re.findall(r'"([A-Z]+(?:_[A-Z]+)+)"', source)) & set(CODE_TITLES)
    used |= {"FEES_MISMATCH", "REFUNDS_MISMATCH", "DISPUTE_MISMATCH", "RESERVE_MISMATCH", "AR_TIEOUT", "AP_TIEOUT"}
    missing = sorted(c for c in used if not HOW_TO_FIX.get(c))
    assert not missing and used <= set(CODE_TITLES)
    assert all(1 <= len(v) <= 4 for v in HOW_TO_FIX.values())


def test_reports_show_fix_guides_and_excluded_rows(tmp_path):
    gl = txn("LATE", "2026-12-05", [("Rent", "5.00", ""), ("Business Checking", "", "5.00")])
    tb = BASE_TB[:3] + [("Suspense", "Other Current Asset", "1.00", ""), ("Owner Equity", "Equity", "", "1201.00")]
    s, out = make(tmp_path, tb=tb, gl=gl)
    page = (out / "cleanup_audit_pack.html").read_text()
    assert "How to fix" in page and "<details class=\"appendix\">" in page and "LATE" in page and "Audit trail" in page
