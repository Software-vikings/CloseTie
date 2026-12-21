"""clearing-rec: processor math, 3-way tie-out, failure detectors, balanced AJEs, CSV safety, CLI."""
import csv
import json
from decimal import Decimal as D
from pathlib import Path

import pytest

from closetie.cli import main
from closetie.clearing_rec import bdays, run_clearing_rec
from closetie.tabular import InputError
from datetime import date

PH = ["payout_id", "payout_date", "gross_sales", "processing_fees", "refunds", "disputes_chargebacks", "reserve_hold", "net_payout"]
BH = ["bank_date", "bank_ref", "description", "amount"]
GH = ["gl_date", "txn_id", "memo", "debit", "credit"]
PE = "2026-11-30"


def _w(path, header, rows):
    with open(path, "w", newline="") as f:
        c = csv.writer(f)
        c.writerow(header)
        c.writerows(rows)


def rows(p):
    with open(p, newline="") as f:
        return list(csv.DictReader(f))


def clean_gl(pid="po_1", gross="1000.00", fee="30.00", net="970.00", day="2026-11-03", pay_day="2026-11-05"):
    return [(day, f"S-{pid}", f"Stripe sales {pid}", gross, ""), (day, f"F-{pid}", f"Stripe fees {pid}", "", fee), (pay_day, f"D-{pid}", f"Stripe payout {pid}", "", net)]


def make(tmp_path, payouts=None, bank=None, gl=None, processor="stripe"):
    payouts = payouts if payouts is not None else [("po_1", "2026-11-03", "1000.00", "30.00", "0.00", "0.00", "0.00", "970.00")]
    bank = bank if bank is not None else [("2026-11-05", "ACH1", "STRIPE TRANSFER po_1", "970.00")]
    gl = gl if gl is not None else clean_gl()
    src = tmp_path / "in"
    src.mkdir(parents=True, exist_ok=True)
    _w(src / "processor_payouts.csv", PH, payouts)
    _w(src / "bank_deposits.csv", BH, bank)
    _w(src / "clearing_gl.csv", GH, gl)
    out = tmp_path / "out"
    return run_clearing_rec(src, out, processor=processor, period_end=PE), out


def codes(out):
    return {(r["code"], r["severity"]) for r in rows(out / "findings.csv")}


def test_clean_three_way_match(tmp_path):
    s, out = make(tmp_path)
    assert s["counts"] == {"block": 0, "warn": 0, "info": 0, "by_code": {}}
    assert s["matched_three_way"] == 1 and D(s["clearing_balance"]) == 0 and D(s["unexplained_clearing"]) == 0
    r = rows(out / "three_way_rec.csv")[0]
    assert r["status"] == "MATCHED" and r["bank_lag_bdays"] == "2" and r["gl_payout_amount"] == "970.00"


def test_processor_math_blocks(tmp_path):
    s, out = make(tmp_path, payouts=[("po_1", "2026-11-03", "1000.00", "30.00", "0.00", "0.00", "0.00", "965.00")],
                  bank=[("2026-11-05", "A", "po_1", "965.00")], gl=clean_gl(net="965.00"))
    f = [r for r in rows(out / "findings.csv") if r["code"] == "PAYOUT_MATH"]
    assert f and f[0]["severity"] == "block" and f[0]["dollar_impact"] == "5.00"


def test_fee_journal_missing_drafts_fee_aje(tmp_path):
    gl = [("2026-11-03", "S", "Stripe sales po_1", "1000.00", ""), ("2026-11-05", "D", "Stripe payout po_1", "", "970.00")]
    s, out = make(tmp_path, gl=gl)
    assert ("FEE_JOURNAL_MISSING", "warn") in codes(out)
    aje = rows(out / "clearing_ajes.csv")
    assert [(r["account"], r["debit"], r["credit"]) for r in aje] == [("Payment Processing Fees", "30.00", ""), ("Stripe Clearing", "", "30.00")]
    assert D(s["clearing_balance"]) == D("30.00") and D(s["unexplained_clearing"]) == 0


def test_sales_booked_net_of_fees_grosses_up_revenue(tmp_path):
    gl = [("2026-11-03", "S", "Stripe sales po_1 net", "970.00", ""), ("2026-11-05", "D", "Stripe payout po_1", "", "970.00")]
    s, out = make(tmp_path, gl=gl)
    assert ("GROSS_BOOKED_NET", "warn") in codes(out)
    assert {(r["account"], r["debit"], r["credit"]) for r in rows(out / "clearing_ajes.csv")} == {("Payment Processing Fees", "30.00", ""), ("Sales Revenue", "", "30.00")}


@pytest.mark.parametrize("idx,code,account", [(4, "REFUND_NOT_BOOKED", "Sales Refunds and Returns"), (5, "DISPUTE_NOT_BOOKED", "Chargeback Losses"),
                                               (6, "RESERVE_NOT_BOOKED", "Stripe Reserve Receivable")])
def test_unbooked_deductions_get_balanced_aje(tmp_path, idx, code, account):
    p = ["po_1", "2026-11-03", "1000.00", "30.00", "0.00", "0.00", "0.00", "920.00"]
    p[idx] = "50.00"                                          # refunds, disputes or reserve: processor deducted 50.00 the ledger never saw
    s, out = make(tmp_path, payouts=[tuple(p)], bank=[("2026-11-05", "A", "po_1", "920.00")], gl=clean_gl(net="920.00"))
    assert (code, "warn") in codes(out)
    aje = rows(out / "clearing_ajes.csv")
    assert [r["account"] for r in aje] == [account, "Stripe Clearing"] and aje[0]["debit"] == "50.00" and aje[1]["credit"] == "50.00"
    assert D(s["unexplained_clearing"]) == 0


def test_every_aje_balances_and_status(tmp_path):
    gl = [("2026-11-03", "S", "Stripe sales po_1", "1000.00", ""), ("2026-11-05", "D", "Stripe payout po_1", "", "970.00")]
    s, out = make(tmp_path, gl=gl)
    per = {}
    for r in rows(out / "clearing_ajes.csv"):
        d, c = per.setdefault(r["aje_id"], [D(0), D(0)])
        per[r["aje_id"]] = [d + D(r["debit"] or 0), c + D(r["credit"] or 0)]
        assert r["status"] == "DRAFT - REQUIRES REVIEWER APPROVAL"
    assert per and all(d == c > 0 for d, c in per.values())


def test_bank_deposit_missing_from_gl_ages(tmp_path):
    gl = clean_gl()[:2]
    for day, expect in (("2026-11-25", "info"), ("2026-11-15", "warn"), ("2026-10-05", "block")):
        sub = tmp_path / day
        s, out = make(sub, payouts=[("po_1", day, "1000.00", "30.00", "0.00", "0.00", "0.00", "970.00")], bank=[(day, "A", "po_1", "970.00")],
                      gl=[(day, "S", "Stripe sales po_1", "1000.00", ""), (day, "F", "Stripe fees po_1", "", "30.00")])
        assert ("BANK_NOT_IN_GL", expect) in codes(out), day


def test_payout_not_deposited_ages(tmp_path):
    for day, expect in (("2026-11-27", "info"), ("2026-11-15", "warn"), ("2026-10-10", "block")):
        s, out = make(tmp_path / day, payouts=[("po_1", day, "1000.00", "30.00", "0.00", "0.00", "0.00", "970.00")], bank=[],
                      gl=clean_gl(day=day, pay_day=day))
        assert ("PAYOUT_NOT_DEPOSITED", expect) in codes(out), day


def test_settlement_lag_and_business_days(tmp_path):
    assert bdays(date(2026, 11, 6), date(2026, 11, 9)) == 1          # Friday -> Monday
    s, out = make(tmp_path, bank=[("2026-11-17", "A", "po_1", "970.00")], gl=clean_gl(pay_day="2026-11-17"))
    assert ("SETTLEMENT_LAG", "warn") in codes(out)
    s2, out2 = make(tmp_path / "ok", bank=[("2026-11-10", "A", "po_1", "970.00")], gl=clean_gl(pay_day="2026-11-10"))   # 5 business days: fine
    assert not any(c == "SETTLEMENT_LAG" for c, _ in codes(out2))


def test_unmatched_bank_deposit_and_untagged_ledger_entry(tmp_path):
    bank = [("2026-11-05", "ACH1", "STRIPE po_1", "970.00"), ("2026-11-20", "ACH9", "STRIPE TRANSFER", "640.00")]
    gl = clean_gl() + [("2026-11-21", "J1", "misc adjustment", "", "10.00")]
    s, out = make(tmp_path, bank=bank, gl=gl)
    c = codes(out)
    assert ("UNMATCHED_BANK_DEPOSIT", "warn") in c and ("GL_UNTAGGED_ENTRY", "warn") in c
    assert ("CLEARING_UNEXPLAINED", "block") in c and D(s["unexplained_clearing"]) == D("-10.00")


def test_unexplained_clearing_balance(tmp_path):
    gl = clean_gl() + [("2026-11-21", "J1", "Stripe correction po_1", "75.00", "")]
    s, out = make(tmp_path, gl=gl)
    assert ("CLEARING_UNEXPLAINED", "block") in codes(out) and D(s["unexplained_clearing"]) == D("75.00")


def test_untagged_credit_equal_to_net_still_matches(tmp_path):
    gl = clean_gl()[:2] + [("2026-11-05", "D", "Stripe transfer to bank", "", "970.00")]
    s, out = make(tmp_path, gl=gl)
    assert s["matched_three_way"] == 1 and s["counts"]["warn"] == 0


def test_rows_after_period_end_are_ignored(tmp_path):
    p = [("po_1", "2026-11-03", "1000.00", "30.00", "0.00", "0.00", "0.00", "970.00"), ("po_2", "2026-12-02", "500.00", "10.00", "0.00", "0.00", "0.00", "490.00")]
    s, out = make(tmp_path, payouts=p)
    assert s["payouts"] == 1 and s["rows_after_period_end_ignored"] == 1 and s["counts"]["block"] == 0


def test_paypal_names_and_bad_processor(tmp_path):
    gl = [("2026-11-03", "S", "PayPal sales po_1", "1000.00", ""), ("2026-11-05", "D", "PayPal payout po_1", "", "970.00")]
    s, out = make(tmp_path, gl=gl, processor="paypal")
    assert {r["account"] for r in rows(out / "clearing_ajes.csv")} == {"Payment Processing Fees", "PayPal Clearing"}
    with pytest.raises(InputError):
        make(tmp_path / "x", processor="square")


def test_csv_injection_escaped_and_html_safe(tmp_path):
    evil = "=HYPERLINK(\"http://evil\")"
    bank = [("2026-11-05", "ACH1", "STRIPE po_1", "970.00"), ("2026-11-20", evil, evil, "640.00")]
    gl = clean_gl() + [("2026-11-21", evil, evil, "", "10.00")]
    s, out = make(tmp_path, bank=bank, gl=gl)
    for name in ("findings.csv", "three_way_rec.csv", "clearing_ajes.csv"):
        text = (out / name).read_text()
        assert ",=HYPERLINK" not in text and "\n=HYPERLINK" not in text, name
    assert "'=HYPERLINK" in (out / "findings.csv").read_text()
    html = (out / "clearing_rec_report.html").read_text()
    assert "<script" not in html and "https://" not in html
    assert "=HYPERLINK(&quot;" in html and "<a href=\"http" not in html


def test_duplicate_payout_id_and_bad_amount_fail_closed(tmp_path):
    p = [("po_1", "2026-11-03", "1.00", "0.00", "0.00", "0.00", "0.00", "1.00")] * 2
    with pytest.raises(InputError):
        make(tmp_path, payouts=p)
    with pytest.raises(InputError):
        make(tmp_path / "b", payouts=[("po_1", "2026-11-03", "1.005", "0", "0", "0", "0", "1.00")])
    with pytest.raises(InputError):
        make(tmp_path / "c", payouts=[("po_1", "11/31/2026", "1", "0", "0", "0", "0", "1.00")])


def test_html_report_sections_and_summary(tmp_path):
    gl = [("2026-11-03", "S", "Stripe sales po_1", "1000.00", ""), ("2026-11-05", "D", "Stripe payout po_1", "", "970.00")]
    s, out = make(tmp_path, gl=gl)
    html = (out / "clearing_rec_report.html").read_text()
    for h in ("Processor payout math", "Three-way tie-out", "Findings register", "Proposed adjusting journal entries", "Clearing balance walk", "Sign-off", "Preparer", "Reviewer", "Partner"):
        assert h in html
    j = json.loads((out / "summary.json").read_text())
    assert j["processor"] == "Stripe" and j["aje_count"] == 1


def test_cli_end_to_end_on_sample(tmp_path, capsys):
    sample = Path(__file__).resolve().parents[1] / "examples" / "input" / "clearing_rec"
    argv = ["clearing-rec", "--in", str(sample), "--processor", "stripe", "--period-end", PE, "--out", str(tmp_path)]
    assert main(argv) == 0
    j = json.loads(capsys.readouterr().out)
    assert {"PAYOUT_MATH", "FEE_JOURNAL_MISSING"} - set(j["counts"]["by_code"]) == {"FEE_JOURNAL_MISSING"}
    assert {"REFUND_NOT_BOOKED", "GROSS_BOOKED_NET", "DISPUTE_NOT_BOOKED", "RESERVE_NOT_BOOKED", "BANK_NOT_IN_GL", "PAYOUT_NOT_DEPOSITED", "SETTLEMENT_LAG",
            "UNMATCHED_BANK_DEPOSIT", "CLEARING_UNEXPLAINED"} <= set(j["counts"]["by_code"])
    assert j["aje_count"] == 4 and D(j["unexplained_clearing"]) == D("-67.00")
    assert main(argv + ["--strict"]) == 1
    assert main(["clearing-rec", "--in", str(sample), "--processor", "stripe", "--period-end", "nope", "--out", str(tmp_path)]) == 2


def test_recent_unposted_bank_deposit_status_wording(tmp_path):
    """A recent bank deposit with no ledger credit is an unposted deposit (info), not money in transit; the CSV and HTML agree."""
    gl = clean_gl()[:2]
    bank = [("2026-11-25", "ACH1", "STRIPE TRANSFER po_1", "970.00")]
    payouts = [("po_1", "2026-11-23", "1000.00", "30.00", "0.00", "0.00", "0.00", "970.00")]
    s, out = make(tmp_path, payouts=payouts, bank=bank, gl=gl)
    assert rows(out / "three_way_rec.csv")[0]["status"] == "TIMING (unposted bank deposit)"
    assert "TIMING (unposted bank deposit)" in (out / "clearing_rec_report.html").read_text()


# ---- edge-case fixes
def test_unbooked_reserve_release_is_flagged_and_drafted(tmp_path):
    payouts = [("po_1", "2026-11-03", "1000.00", "30.00", "0.00", "0.00", "-100.00", "1070.00")]
    gl = [("2026-11-03", "S1", "Stripe sales po_1", "1000.00", ""), ("2026-11-03", "F1", "Stripe fees po_1", "", "30.00"),
          ("2026-11-05", "D1", "Stripe payout po_1", "", "1070.00")]
    bank = [("2026-11-05", "ACH1", "STRIPE TRANSFER po_1", "1070.00")]
    s, out = make(tmp_path, payouts=payouts, bank=bank, gl=gl)
    assert ("RESERVE_RELEASE_NOT_BOOKED", "warn") in codes(out)
    aje = rows(out / "clearing_ajes.csv")
    assert [(r["account"], r["debit"], r["credit"]) for r in aje] == [("Stripe Clearing", "100.00", ""), ("Stripe Reserve Receivable", "", "100.00")]
    assert D(s["clearing_balance"]) == D("-100.00") and D(s["unexplained_clearing"]) == 0
    assert ("CLEARING_UNEXPLAINED", "block") not in codes(out)


def test_no_entries_drafted_from_a_payout_that_fails_math(tmp_path):
    payouts = [("po_1", "2026-11-03", "1000.00", "30.00", "0.00", "0.00", "0.00", "960.00")]      # should be 970.00
    gl = [("2026-11-03", "S1", "Stripe sales po_1", "1000.00", ""), ("2026-11-05", "D1", "Stripe payout po_1", "", "960.00")]
    bank = [("2026-11-05", "ACH1", "STRIPE TRANSFER po_1", "960.00")]
    s, out = make(tmp_path, payouts=payouts, bank=bank, gl=gl)
    assert ("PAYOUT_MATH", "block") in codes(out)
    assert s["aje_count"] == 0 and "FEE_JOURNAL_MISSING" not in {c for c, _ in codes(out)}


def test_untagged_credit_pairs_only_inside_the_date_window(tmp_path):
    payouts = [("po_A", "2026-11-03", "1000.00", "30.00", "0.00", "0.00", "0.00", "970.00"),
               ("po_B", "2026-11-24", "1000.00", "30.00", "0.00", "0.00", "0.00", "970.00")]
    gl = ([(d, f"S-{p}", f"Stripe sales {p}", "1000.00", "") for p, d in (("po_A", "2026-11-03"), ("po_B", "2026-11-24"))]
          + [(d, f"F-{p}", f"Stripe fees {p}", "", "30.00") for p, d in (("po_A", "2026-11-03"), ("po_B", "2026-11-24"))]
          + [("2026-11-26", "U1", "Stripe transfer to bank", "", "970.00")])
    bank = [("2026-11-05", "ACH1", "STRIPE TRANSFER po_A", "970.00"), ("2026-11-26", "ACH2", "STRIPE TRANSFER po_B", "970.00")]
    s, out = make(tmp_path, payouts=payouts, bank=bank, gl=gl)
    r = {x["payout_id"]: x for x in rows(out / "three_way_rec.csv") if x["payout_id"]}
    assert r["po_A"]["gl_payout_amount"] == "" and r["po_B"]["gl_payout_amount"] == "970.00"
