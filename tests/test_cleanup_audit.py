"""cleanup-audit: nine forensic checks, balanced draft AJEs, before/after trial balance, CSV safety, CLI."""
import csv
import json
from decimal import Decimal as D
from pathlib import Path

import pytest

from closetie.cleanup_audit import STATUS, run_cleanup_audit
from closetie.cli import main
from closetie.tabular import InputError

PE, LOCK = "2026-11-30", "2026-09-30"
GL_HEAD = ["date", "txn_id", "account", "name", "memo", "debit", "credit", "cleared", "created_date"]
AGE_HEAD = ["{k}", "current", "d_1_30", "d_31_60", "d_61_90", "d_90_plus", "total"]

BASE_TB = [  # balanced: debits 1000 + 500 = credits 1500
    ("Business Checking", "Bank", "1000.00", ""),
    ("Accounts Receivable", "Accounts Receivable", "500.00", ""),
    ("Accounts Payable", "Accounts Payable", "", "300.00"),
    ("Owner Equity", "Equity", "", "1200.00"),
]
BASE_AR = [("Acme", "500.00", "", "", "", "", "500.00")]
BASE_AP = [("Vend", "300.00", "", "", "", "", "300.00")]


def _w(path, header, rows):
    with open(path, "w", newline="") as f:
        c = csv.writer(f)
        c.writerow(header)
        c.writerows(rows)


def make(tmp_path, tb=BASE_TB, gl=(), ar=BASE_AR, ap=BASE_AP, lock=LOCK):
    src = tmp_path / "in"
    src.mkdir(exist_ok=True)
    _w(src / "trial_balance.csv", ["account", "account_type", "debit", "credit"], tb)
    _w(src / "general_ledger.csv", GL_HEAD, gl)
    _w(src / "ar_aging.csv", [h.format(k="customer") for h in AGE_HEAD], ar)
    _w(src / "ap_aging.csv", [h.format(k="vendor") for h in AGE_HEAD], ap)
    out = tmp_path / "out"
    s = run_cleanup_audit(src, out, period_end=PE, lock_date=lock, company="Test Co")
    return s, out


def rows(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def codes(out):
    return {(r["code"], r["severity"]) for r in rows(out / "findings.csv")}


def txn(tid, date, lines, name="Vendor X", created=None, cleared="Y"):
    return [(date, tid, a, name, "memo", d, c, cleared, created or date) for a, d, c in lines]


def test_clean_books_grade_a(tmp_path):
    s, out = make(tmp_path)
    assert s["counts"]["block"] == s["counts"]["warn"] == 0
    assert s["cleanup_risk_grade"] == "A" and s["aje_count"] == 0
    assert D(s["tb_unadjusted_total"]) == D(s["tb_adjusted_total"]) == 0


def test_check1_tb_out_of_balance(tmp_path):
    tb = [("Business Checking", "Bank", "1000.00", ""), ("Owner Equity", "Equity", "", "900.00")]
    s, out = make(tmp_path, tb=tb, ar=[], ap=[])
    assert ("TB_OUT_OF_BALANCE", "block") in codes(out)
    assert s["cleanup_risk_grade"] == "F" and D(s["tb_difference"]) == D("100.00")


def test_check2_obe_and_aje(tmp_path):
    tb = BASE_TB[:3] + [("Opening Balance Equity", "Equity", "", "700.00"), ("Retained Earnings", "Equity", "", "500.00")]
    s, out = make(tmp_path, tb=tb)
    assert ("OBE_NONZERO", "block") in codes(out)
    aje = rows(out / "draft_ajes.csv")
    by = {r["account"]: r for r in aje}
    assert by["Opening Balance Equity"]["debit"] == "700.00" and by["Retained Earnings"]["credit"] == "700.00"
    assert all(r["status"] == STATUS for r in aje)
    adj = {r["account"]: D(r["adjusted_net"]) for r in rows(out / "before_after_tb.csv")}
    assert adj["Opening Balance Equity"] == 0


def test_check2_debit_obe_and_missing_retained_earnings(tmp_path):
    tb = [("Business Checking", "Bank", "1000.00", ""), ("Opening Balance Equity", "Equity", "200.00", ""), ("Owner Equity", "Equity", "", "1200.00")]
    s, out = make(tmp_path, tb=tb, ar=[], ap=[])
    by = {r["account"]: r for r in rows(out / "draft_ajes.csv")}
    assert by["Retained Earnings"]["debit"] == "200.00" and by["Opening Balance Equity"]["credit"] == "200.00"
    assert any(r["account"] == "Retained Earnings" for r in rows(out / "before_after_tb.csv"))


def test_check3_undeposited_funds_escalates(tmp_path):
    tb = BASE_TB[:3] + [("Undeposited Funds", "Other Current Asset", "300.00", ""), ("Owner Equity", "Equity", "", "1500.00")]
    gl = (txn("P1", "2026-10-20", [("Undeposited Funds", "100.00", ""), ("Accounts Receivable", "", "100.00")], cleared="")      # 41 days: warn
          + txn("P2", "2026-09-01", [("Undeposited Funds", "200.00", ""), ("Accounts Receivable", "", "200.00")], cleared="")   # 90 days: block
          + txn("P3", "2026-11-20", [("Undeposited Funds", "50.00", ""), ("Accounts Receivable", "", "50.00")], cleared=""))    # 10 days: not flagged
    s, out = make(tmp_path, tb=tb, gl=gl)
    got = {(r["ref"], r["severity"]) for r in rows(out / "findings.csv") if r["code"] == "UNDEPOSITED_ITEM"}
    assert got == {("P1", "warn"), ("P2", "block")}
    assert ("UNDEPOSITED_FUNDS", "block") in codes(out)


def test_check3_undeposited_warn_only(tmp_path):
    tb = BASE_TB[:3] + [("Undeposited Funds", "Other Current Asset", "100.00", ""), ("Owner Equity", "Equity", "", "1300.00")]
    gl = txn("P1", "2026-10-20", [("Undeposited Funds", "100.00", ""), ("Accounts Receivable", "", "100.00")], cleared="")
    s, out = make(tmp_path, tb=tb, gl=gl)
    assert ("UNDEPOSITED_FUNDS", "warn") in codes(out)


def test_check4_suspense_family(tmp_path):
    tb = BASE_TB[:3] + [("Suspense", "Other Current Asset", "10.00", ""), ("Uncategorized Income", "Income", "", "20.00"),
                       ("Ask My Accountant", "Other Current Liability", "", "5.00"), ("Owner Equity", "Equity", "", "1185.00")]
    s, out = make(tmp_path, tb=tb)
    refs = {r["ref"] for r in rows(out / "findings.csv") if r["code"] == "SUSPENSE_BALANCE"}
    assert refs == {"Suspense", "Uncategorized Income", "Ask My Accountant"}
    assert all(sev == "warn" for c, sev in codes(out) if c == "SUSPENSE_BALANCE")


def test_check5_tieout_and_negative_balances(tmp_path):
    ar = [("Acme", "", "", "", "", "", "700.00"), ("Beta", "", "", "", "", "", "-200.00")]
    ap = [("Vend", "", "", "", "", "", "-50.00"), ("Other", "", "", "", "", "", "400.00")]
    s, out = make(tmp_path, ar=ar, ap=ap)
    assert D(s["ar_variance"]) == D("0.00") and D(s["ap_variance"]) == D("50.00")
    c = codes(out)
    assert ("AP_TIEOUT", "block") in c and ("AR_TIEOUT", "block") not in c
    assert ("NEGATIVE_AR_BALANCE", "warn") in c and ("NEGATIVE_AP_BALANCE", "warn") in c


def test_check5_ar_variance_blocks(tmp_path):
    s, out = make(tmp_path, ar=[("Acme", "", "", "", "", "", "525.50")])
    assert D(s["ar_variance"]) == D("25.50") and ("AR_TIEOUT", "block") in codes(out)


def test_check6_aged_uncleared_bank_and_card(tmp_path):
    tb = BASE_TB + [("Visa", "Credit Card", "", ""), ]
    gl = (txn("C1", "2026-08-01", [("Business Checking", "", "75.00"), ("Accounts Payable", "75.00", "")], cleared="")     # 121 days
          + txn("C2", "2026-10-15", [("Business Checking", "", "20.00"), ("Accounts Payable", "20.00", "")], cleared="")   # 46 days: no
          + txn("C3", "2026-08-01", [("Business Checking", "", "30.00"), ("Accounts Payable", "30.00", "")], cleared="Y")) # cleared: no
    s, out = make(tmp_path, tb=tb, gl=gl)
    refs = [r["ref"] for r in rows(out / "findings.csv") if r["code"] == "STALE_UNCLEARED"]
    assert refs == ["C1"]


def test_check7_backdated_post_lock(tmp_path):
    gl = (txn("B1", "2026-09-15", [("Accounts Payable", "", "400.00"), ("Business Checking", "400.00", "")], created="2026-11-02")   # flagged
          + txn("B2", "2026-09-15", [("Accounts Payable", "", "10.00"), ("Business Checking", "10.00", "")], created="2026-09-20")  # created before lock
          + txn("B3", "2026-10-15", [("Accounts Payable", "", "10.00"), ("Business Checking", "10.00", "")], created="2026-11-02")) # dated after lock
    s, out = make(tmp_path, gl=gl)
    f = [r for r in rows(out / "findings.csv") if r["code"] == "BACKDATED_POST_LOCK"]
    assert [r["ref"] for r in f] == ["B1"] and f[0]["severity"] == "block" and f[0]["dollar_impact"] == "400.00"


def test_check7_missing_created_date_is_reported(tmp_path):
    gl = [("2026-09-15", "M1", "Accounts Payable", "V", "", "", "5.00", "Y", ""), ("2026-09-15", "M1", "Business Checking", "V", "", "5.00", "", "Y", "")]
    s, out = make(tmp_path, gl=gl)
    assert ("CREATED_DATE_MISSING", "info") in codes(out)


def test_check8_duplicates_and_reversal(tmp_path):
    gl = (txn("D1", "2026-11-03", [("Rent", "800.00", ""), ("Accounts Payable", "", "800.00")], name="Landlord LLC")
          + txn("D2", "2026-11-03", [("Rent", "800.00", ""), ("Accounts Payable", "", "800.00")], name="LANDLORD  llc.")       # normalised name
          + txn("D3", "2026-11-04", [("Rent", "800.00", ""), ("Accounts Payable", "", "800.00")], name="Landlord LLC")          # other date
          + txn("D4", "2026-11-03", [("Rent", "800.00", ""), ("Accounts Payable", "", "800.00")], name="Someone Else"))         # other name
    s, out = make(tmp_path, gl=gl)
    f = [r for r in rows(out / "findings.csv") if r["code"] == "DUPLICATE_TXN"]
    assert [r["ref"] for r in f] == ["D2"] and f[0]["severity"] == "warn"
    aje = rows(out / "draft_ajes.csv")
    assert {(r["account"], r["debit"], r["credit"]) for r in aje} == {("Rent", "", "800.00"), ("Accounts Payable", "800.00", "")}


def test_check8_partial_match_is_flagged_not_drafted(tmp_path):
    gl = (txn("P1", "2026-11-03", [("Rent", "800.00", ""), ("Accounts Payable", "", "800.00")], name="Landlord")
          + txn("P2", "2026-11-03", [("Rent", "800.00", ""), ("Utilities", "", "800.00")], name="Landlord"))
    s, out = make(tmp_path, gl=gl)
    assert ("DUPLICATE_TXN", "warn") in codes(out) and s["aje_count"] == 0


def test_check9_clearing_accounts(tmp_path):
    tb = BASE_TB[:3] + [("Payroll Clearing", "Other Current Liability", "40.00", ""), ("Merchant CLEARING", "Other Current Liability", "", "0.00"),
                       ("Owner Equity", "Equity", "", "1240.00")]
    s, out = make(tmp_path, tb=tb)
    refs = [r["ref"] for r in rows(out / "findings.csv") if r["code"] == "CLEARING_BALANCE"]
    assert refs == ["Payroll Clearing"]


def test_every_aje_balances_and_tb_proves_out(tmp_path):
    tb = BASE_TB[:3] + [("Opening Balance Equity", "Equity", "", "700.00"), ("Retained Earnings", "Equity", "", "500.00"), ("Rent", "Expense", "", "0.00")]
    gl = (txn("D1", "2026-11-03", [("Rent", "800.00", ""), ("Accounts Payable", "", "800.00")], name="L")
          + txn("D2", "2026-11-03", [("Rent", "800.00", ""), ("Accounts Payable", "", "800.00")], name="L"))
    s, out = make(tmp_path, tb=tb, gl=gl)
    per = {}
    for r in rows(out / "draft_ajes.csv"):
        d, c = per.setdefault(r["aje_id"], [D(0), D(0)])
        per[r["aje_id"]] = [d + D(r["debit"] or "0"), c + D(r["credit"] or "0")]
    assert len(per) == s["aje_count"] == 2 and all(d == c and d > 0 for d, c in per.values())
    tbr = rows(out / "before_after_tb.csv")
    total = tbr[-1]
    assert total["account"] == "TOTAL" and D(total["aje_adjustment"]) == 0
    body = tbr[:-1]
    assert sum(D(r["unadjusted_net"]) for r in body) == D(total["unadjusted_net"]) == 0 == D(total["adjusted_net"])
    assert all(D(r["unadjusted_net"]) + D(r["aje_adjustment"]) == D(r["adjusted_net"]) for r in body)


def test_formula_injection_is_escaped(tmp_path):
    ar = [("=HYPERLINK(\"http://evil\")", "", "", "", "", "", "-5.00"), ("Acme", "", "", "", "", "", "505.00")]
    s, out = make(tmp_path, ar=ar)
    text = (out / "findings.csv").read_text()
    assert "'=HYPERLINK" in text and ",=HYPERLINK" not in text
    assert any(r["ref"].startswith("'=") for r in rows(out / "findings.csv"))
    html = (out / "cleanup_audit_pack.html").read_text()
    assert "<script" not in html and "=HYPERLINK(&quot;" in html


def test_summary_and_html_contents(tmp_path):
    s, out = make(tmp_path, ar=[("Acme", "", "", "", "", "", "525.50")])
    j = json.loads((out / "summary.json").read_text())
    for k in ("company", "period_end", "lock_date", "counts", "total_dollar_exposure", "ar_variance", "ap_variance", "aje_count", "cleanup_risk_grade"):
        assert k in j
    html = (out / "cleanup_audit_pack.html").read_text()
    for h in ("Executive scorecard", "Sub-ledger tie-out", "Prioritized exception register", "Proposed adjusting journal entries",
              "Before vs after trial balance", "Sign-off"):
        assert h in html
    assert "http://" not in html and "https://" not in html and "<link" not in html


def test_bad_input_fails_closed(tmp_path):
    tb = [("Business Checking", "Bank", "12.345", "")]
    with pytest.raises(InputError):
        make(tmp_path, tb=tb)
    with pytest.raises(InputError):
        run_cleanup_audit(tmp_path / "nope", tmp_path / "o", period_end=PE, lock_date=LOCK, company="X")


def test_cli_end_to_end_on_sample(tmp_path, capsys):
    sample = Path(__file__).resolve().parents[1] / "examples" / "input" / "cleanup_audit"
    argv = ["cleanup-audit", "--in", str(sample), "--period-end", PE, "--lock-date", LOCK, "--company", "Northstar Services LLC", "--out", str(tmp_path)]
    assert main(argv) == 0
    j = json.loads(capsys.readouterr().out)
    assert j["cleanup_risk_grade"] == "F" and j["aje_count"] == 3
    assert {"TB_OUT_OF_BALANCE", "OBE_NONZERO", "UNDEPOSITED_FUNDS", "SUSPENSE_BALANCE", "AR_TIEOUT", "AP_TIEOUT", "STALE_UNCLEARED",
            "BACKDATED_POST_LOCK", "DUPLICATE_TXN", "CLEARING_BALANCE"} <= set(j["counts"]["by_code"])
    assert main(argv + ["--strict"]) == 1
    assert main(["cleanup-audit", "--in", str(sample), "--period-end", "bad", "--lock-date", LOCK, "--company", "X", "--out", str(tmp_path)]) == 2


def test_aje_debits_first_and_ap_duplicate_note(tmp_path):
    gl = (txn("D1", "2026-11-03", [("Rent", "800.00", ""), ("Accounts Payable", "", "800.00")], name="L")
          + txn("D2", "2026-11-03", [("Rent", "800.00", ""), ("Accounts Payable", "", "800.00")], name="L")
          + txn("E1", "2026-11-04", [("Rent", "60.00", ""), ("Business Checking", "", "60.00")], name="M")
          + txn("E2", "2026-11-04", [("Rent", "60.00", ""), ("Business Checking", "", "60.00")], name="M"))
    s, out = make(tmp_path, gl=gl)
    by = {}
    for r in rows(out / "draft_ajes.csv"):
        by.setdefault(r["aje_id"], []).append(r)
    assert len(by) == 2
    for lines in by.values():
        assert lines[0]["debit"] and not lines[0]["credit"] and lines[1]["credit"] and not lines[1]["debit"]
    memos = {lines[0]["memo"] for lines in by.values()}
    assert sum("void duplicate bill" in m for m in memos) == 1


# ---- edge-case fixes
def test_xero_style_ar_ap_typed_current_asset_still_tie_out(tmp_path):
    tb = [("Business Checking", "Bank", "1000.00", ""), ("Accounts Receivable", "Current Asset", "500.00", ""),
          ("Accounts Payable", "Current Liability", "", "300.00"), ("Owner Equity", "Equity", "", "1200.00")]
    s, out = make(tmp_path, tb=tb)
    assert not {c for c, _ in codes(out)} & {"AR_TIEOUT", "AP_TIEOUT"} and D(s["ar_variance"]) == 0 and D(s["ap_variance"]) == 0
    tb[1] = ("Accounts Receivable", "Current Asset", "450.00", "")                      # a real variance is still caught through the name
    tb[3] = ("Owner Equity", "Equity", "", "1150.00")
    (tmp_path / "v").mkdir()
    s, out = make(tmp_path / "v", tb=tb)
    assert ("AR_TIEOUT", "block") in codes(out) and D(s["ar_variance"]) == D("50.00")


def test_backdated_credit_only_entry_reports_its_amount(tmp_path):
    gl = [("2026-09-15", "C1", "Accounts Payable", "V", "", "", "400.00", "Y", "2026-11-02")]
    s, out = make(tmp_path, gl=gl)
    f = [r for r in rows(out / "findings.csv") if r["code"] == "BACKDATED_POST_LOCK"]
    assert f[0]["dollar_impact"] == "400.00"


def test_gl_rows_after_period_end_are_ignored_and_counted(tmp_path):
    dup = (txn("F1", "2026-12-05", [("Rent", "800.00", ""), ("Accounts Payable", "", "800.00")], name="Landlord")
           + txn("F2", "2026-12-05", [("Rent", "800.00", ""), ("Accounts Payable", "", "800.00")], name="Landlord"))
    stale = [("2026-12-10", "F3", "Business Checking", "V", "", "", "90.00", "", "2026-12-10")]
    s, out = make(tmp_path, gl=dup + stale)
    assert "DUPLICATE_TXN" not in {c for c, _ in codes(out)} and s["aje_count"] == 0
    assert s["gl_rows_after_period_end_ignored"] == 5
    assert json.loads((out / "summary.json").read_text())["gl_rows_after_period_end_ignored"] == 5


def test_side_of_zero_has_no_credit_suffix():
    from decimal import Decimal
    from closetie.cleanup_audit import side
    assert side(Decimal("0.00")) == "0.00" and side(Decimal("0.004")) == "0.00"
    assert side(Decimal("5.00")) == "5.00 Dr" and side(Decimal("-5.00")) == "5.00 Cr"
