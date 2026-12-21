"""close-binder: schedule tie-out, flux, intercompany eliminations, consolidated TB, CSV safety, CLI."""
import csv
import json
from decimal import Decimal as D
from pathlib import Path

import pytest

from closetie.cli import main
from closetie.close_binder import run_close_binder
from closetie.tabular import InputError

TBH = ["entity", "account", "account_type", "debit", "credit"]
SCH = ["entity", "account", "schedule_type", "schedule_ending_balance", "preparer", "evidence_ref"]
ICH = ["entity", "counterparty", "account", "balance"]


def _w(path, header, rows):
    with open(path, "w", newline="") as f:
        c = csv.writer(f)
        c.writerow(header)
        c.writerows(rows)


def rows(p):
    with open(p, newline="") as f:
        return list(csv.DictReader(f))


# A and B, balanced. Cash is the bank account; Sales is month activity.
CUR = [("A", "Cash", "Bank", "1000.00", ""), ("A", "Due from B", "Other Current Asset", "200.00", ""), ("A", "Equity", "Equity", "", "700.00"),
       ("A", "Sales", "Income", "", "500.00"),
       ("B", "Cash", "Bank", "300.00", ""), ("B", "Due to A", "Other Current Liability", "", "200.00"), ("B", "Equity", "Equity", "", "100.00")]
PRI = [("A", "Cash", "Bank", "900.00", ""), ("A", "Due from B", "Other Current Asset", "200.00", ""), ("A", "Equity", "Equity", "", "700.00"),
       ("A", "Sales", "Income", "", "400.00"),
       ("B", "Cash", "Bank", "300.00", ""), ("B", "Due to A", "Other Current Liability", "", "200.00"), ("B", "Equity", "Equity", "", "100.00")]
SCHEDS = [("A", "Cash", "Bank Rec", "1000.00", "pat", "BR-1"), ("A", "Due from B", "IC Confirm", "200.00", "pat", "IC-1"),
          ("A", "Equity", "Rollforward", "700.00", "pat", "EQ-1"), ("B", "Cash", "Bank Rec", "300.00", "pat", "BR-2"),
          ("B", "Due to A", "IC Confirm", "200.00", "pat", "IC-2"), ("B", "Equity", "Rollforward", "100.00", "pat", "EQ-2")]
IC = [("A", "B", "Due from B", "200.00"), ("B", "A", "Due to A", "-200.00")]


def make(tmp_path, cur=CUR, pri=PRI, sch=SCHEDS, ic=IC, **kw):
    src = tmp_path / "in"
    src.mkdir(parents=True, exist_ok=True)
    _w(src / "tb_current.csv", TBH, cur)
    _w(src / "tb_prior.csv", TBH, pri)
    _w(src / "schedules.csv", SCH, sch)
    _w(src / "intercompany.csv", ICH, ic)
    out = tmp_path / "out"
    return run_close_binder(src, out, period_end="2026-11-30", group="G", **kw), out


def codes(out):
    return {(r["code"], r["severity"]) for r in rows(out / "findings.csv")}


def test_clean_group(tmp_path):
    s, out = make(tmp_path)
    assert s["counts"]["block"] == 0 and s["binder_status"] == "READY FOR REVIEW"
    assert D(s["consolidated_total"]) == 0 and s["bs_ties"] == s["bs_accounts_tested"] == 6


def test_schedule_variance_block_vs_warn(tmp_path):
    sch = [r if r[:2] != ("A", "Cash") else ("A", "Cash", "Bank Rec", "1600.00", "pat", "BR-1") for r in SCHEDS]
    sch = [r if r[:2] != ("B", "Cash") else ("B", "Cash", "Bank Rec", "250.00", "pat", "BR-2") for r in sch]
    s, out = make(tmp_path, sch=sch)
    got = {(r["ref"], r["severity"]) for r in rows(out / "findings.csv") if r["code"] == "SCHEDULE_VARIANCE"}
    assert got == {("A | Cash", "block"), ("B | Cash", "warn")}
    tie = {(r["entity"], r["account"]): r for r in rows(out / "bs_tieout.csv")}
    assert D(tie[("A", "Cash")]["variance"]) == D("600.00") and tie[("B", "Cash")]["status"] == "VARIANCE"


def test_missing_schedule_and_materiality_option(tmp_path):
    sch = [r for r in SCHEDS if r[:2] != ("A", "Cash")]
    s, out = make(tmp_path, sch=sch)
    assert ("SCHEDULE_MISSING", "block") in codes(out) and s["schedules_missing"] == 1
    s2, out2 = make(tmp_path / "x", sch=sch, materiality_amt="5000")
    assert ("SCHEDULE_MISSING", "warn") in codes(out2)


def test_schedule_without_evidence(tmp_path):
    sch = [r if r[:2] != ("A", "Cash") else ("A", "Cash", "Bank Rec", "1000.00", "pat", "") for r in SCHEDS]
    s, out = make(tmp_path, sch=sch)
    assert ("SCHEDULE_NO_EVIDENCE", "warn") in codes(out)


def test_liability_schedule_uses_natural_sign(tmp_path):
    # B's Due to A is a credit of 200; the schedule says +200 and must tie
    s, out = make(tmp_path)
    tie = {(r["entity"], r["account"]): r for r in rows(out / "bs_tieout.csv")}
    assert tie[("B", "Due to A")]["tb_balance"] == "200.00" and tie[("B", "Due to A")]["status"] == "TIES"


def test_flux_needs_both_thresholds(tmp_path):
    cur = [r if r[:2] != ("A", "Cash") else ("A", "Cash", "Bank", "1300.00", "") for r in CUR]
    cur = [r if r[:2] != ("A", "Equity") else ("A", "Equity", "Equity", "", "1000.00") for r in cur]
    s, out = make(tmp_path, cur=cur)                      # cash +400 (44%): amount below 500 -> not flagged
    assert not any(r["code"] == "EXPLANATION_REQUIRED" for r in rows(out / "findings.csv"))
    s2, out2 = make(tmp_path / "b", cur=cur, materiality_amt="300")
    assert any(r["code"] == "EXPLANATION_REQUIRED" and r["ref"] == "A | Cash" for r in rows(out2 / "findings.csv"))
    # a big dollar move that is a tiny percent is not flagged either
    s3, out3 = make(tmp_path / "c", cur=cur, materiality_amt="300", materiality_pct="60")
    assert not any(r["code"] == "EXPLANATION_REQUIRED" for r in rows(out3 / "findings.csv"))


def test_flux_new_account_and_missed_accrual(tmp_path):
    cur = CUR[:3] + [("A", "Sales", "Income", "", "500.00"), ("A", "Marketing", "Expense", "900.00", ""), ("A", "Cash", "Bank", "1000.00", "")]
    cur = [("A", "Cash", "Bank", "100.00", "")] + [r for r in cur if r[1] not in ("Cash",)] + CUR[4:]
    pri = [r for r in PRI if r[0] == "A" and r[1] != "Cash"] + [("A", "Rent", "Expense", "600.00", ""), ("A", "Cash", "Bank", "", "")] + [r for r in PRI if r[0] == "B"]
    s, out = make(tmp_path, cur=cur, pri=pri)
    f = {(r["ref"], r["code"]) for r in rows(out / "findings.csv")}
    assert ("A | Rent", "MISSED_ACCRUAL_SUSPECT") in f
    assert ("A | Marketing", "EXPLANATION_REQUIRED") in f


def test_entity_tb_out_of_balance(tmp_path):
    cur = CUR[:-1] + [("B", "Equity", "Equity", "", "90.00")]
    s, out = make(tmp_path, cur=cur)
    assert ("ENTITY_TB_OUT_OF_BALANCE", "block") in codes(out)


def test_intercompany_match_eliminates_to_zero(tmp_path):
    s, out = make(tmp_path)
    assert s["ic_mismatches"] == 0 and s["elimination_je_count"] == 1
    je = rows(out / "elimination_jes.csv")
    assert sum(D(r["debit"] or 0) for r in je) == sum(D(r["credit"] or 0) for r in je) == D("200.00")
    assert je[0]["debit"] and not je[0]["credit"]               # debits first


def test_intercompany_mismatch_blocks_and_je_balances(tmp_path):
    ic = [("A", "B", "Due from B", "200.00"), ("B", "A", "Due to A", "-150.00")]
    cur = [r if r[:2] != ("B", "Due to A") else ("B", "Due to A", "Other Current Liability", "", "150.00") for r in CUR]
    cur = [r if r[:2] != ("B", "Cash") else ("B", "Cash", "Bank", "350.00", "") for r in cur]
    cur = [r if r[:2] != ("B", "Equity") else ("B", "Equity", "Equity", "", "200.00") for r in cur]
    s, out = make(tmp_path, cur=cur, ic=ic)
    assert ("IC_MISMATCH", "block") in codes(out) and s["ic_mismatches"] == 1
    je = rows(out / "elimination_jes.csv")
    assert sum(D(r["debit"] or 0) for r in je) == sum(D(r["credit"] or 0) for r in je)
    assert any(r["account"] == "Unreconciled Intercompany Difference" for r in je)
    cons = rows(out / "consolidated_tb.csv")
    assert D(cons[-1]["consolidated"]) == 0 and cons[-1]["account"] == "TOTAL"


def test_ic_listing_must_agree_with_tb(tmp_path):
    ic = [("A", "B", "Due from B", "250.00"), ("B", "A", "Due to A", "-250.00")]
    s, out = make(tmp_path, ic=ic)
    assert ("IC_TB_VARIANCE", "block") in codes(out) and s["binder_status"].startswith("NOT READY")


def test_consolidated_tb_columns_prove_balance(tmp_path):
    s, out = make(tmp_path)
    cons = rows(out / "consolidated_tb.csv")
    total = cons[-1]
    assert all(D(total[k]) == 0 for k in ("A", "B", "combined", "eliminations", "consolidated"))
    body = cons[:-1]
    assert all(D(r["A"]) + D(r["B"]) == D(r["combined"]) and D(r["combined"]) + D(r["eliminations"]) == D(r["consolidated"]) for r in body)
    assert {r["account"]: D(r["consolidated"]) for r in body}["Due from B"] == 0


def test_csv_formula_injection_escaped(tmp_path):
    evil = '=HYPERLINK("http://evil")'
    cur = [(evil if e == "A" else e, a, t, d, c) for e, a, t, d, c in CUR]
    pri = [(evil if e == "A" else e, a, t, d, c) for e, a, t, d, c in PRI]
    sch = [(evil if e == "A" else e, *rest) for e, *rest in SCHEDS]
    ic = [(evil if e == "A" else e, evil if cp == "A" else cp, a, b) for e, cp, a, b in IC]
    sch = [r if r[1] != "Cash" or r[0] != evil else (r[0], "Cash", "Bank Rec", "1100.00", "pat", "BR") for r in sch]
    s, out = make(tmp_path, cur=cur, pri=pri, sch=sch, ic=ic)
    for name in ("findings.csv", "bs_tieout.csv", "flux_analysis.csv", "ic_eliminations.csv", "elimination_jes.csv", "consolidated_tb.csv"):
        text = (out / name).read_text()
        assert ",=HYPERLINK" not in text and "\n=HYPERLINK" not in text, name
    assert "'=HYPERLINK" in (out / "bs_tieout.csv").read_text()
    assert "'=HYPERLINK" in (out / "consolidated_tb.csv").read_text().splitlines()[0]
    html = (out / "close_binder.html").read_text()
    assert "<script" not in html and "<a href=\"http" not in html and "https://" not in html


def test_binder_html_and_summary(tmp_path):
    s, out = make(tmp_path)
    html = (out / "close_binder.html").read_text()
    for h in ("Index", "Balance sheet substantiation", "Flux analysis", "Intercompany eliminations", "Consolidated trial balance", "Findings register", "Sign-off", "Preparer", "Reviewer", "Partner"):
        assert h in html
    assert 'href="#s2"' in html
    j = json.loads((out / "summary.json").read_text())
    assert j["group"] == "G" and j["elimination_je_count"] == 1


def test_bad_input_fails_closed(tmp_path):
    with pytest.raises(InputError):
        make(tmp_path, cur=[("A", "Cash", "Bank", "1.234", "")])
    with pytest.raises(InputError):
        make(tmp_path / "z", ic=[("A", "A", "Due", "1.00")])
    with pytest.raises(InputError):
        run_close_binder(tmp_path / "nope", tmp_path / "o", period_end="2026-11-30", group="G")


def test_cli_end_to_end_on_sample(tmp_path, capsys):
    sample = Path(__file__).resolve().parents[1] / "examples" / "input" / "close_binder"
    argv = ["close-binder", "--in", str(sample), "--period-end", "2026-11-30", "--group", "Northstar Holdings", "--out", str(tmp_path)]
    assert main(argv) == 0
    j = json.loads(capsys.readouterr().out)
    assert {"SCHEDULE_MISSING", "SCHEDULE_VARIANCE", "SCHEDULE_NO_EVIDENCE", "EXPLANATION_REQUIRED", "MISSED_ACCRUAL_SUSPECT", "IC_MISMATCH"} <= set(j["counts"]["by_code"])
    assert D(j["consolidated_total"]) == 0 and j["elimination_je_count"] == 2
    assert main(argv + ["--strict"]) == 1
    assert main(argv[:-2] + ["--materiality-pct", "abc", "--out", str(tmp_path)]) == 2


# ---- edge-case fixes
def test_missed_accrual_respects_materiality_amount(tmp_path):
    pri = [r for r in PRI if r[0] == "A"] + [("A", "Postage", "Expense", "400.00", "")] + [r for r in PRI if r[0] == "B"]
    s, out = make(tmp_path, pri=pri)
    assert "MISSED_ACCRUAL_SUSPECT" not in {c for c, _ in codes(out)}              # 400 is under the default 500
    s, out = make(tmp_path / "low", pri=pri, materiality_amt="300")
    assert ("MISSED_ACCRUAL_SUSPECT", "warn") in codes(out)


def test_schedule_with_neither_preparer_nor_evidence(tmp_path):
    sch = [r if r[:2] != ("A", "Cash") else ("A", "Cash", "Bank Rec", "1000.00", "", "") for r in SCHEDS]
    s, out = make(tmp_path, sch=sch)
    f = [r for r in rows(out / "findings.csv") if r["code"] == "SCHEDULE_NO_EVIDENCE"]
    assert len(f) == 1 and "neither a preparer nor an evidence reference" in f[0]["message"]


def test_ic_tb_variance_blocks_the_binder(tmp_path):
    ic = [("A", "B", "Due from B", "250.00"), ("B", "A", "Due to A", "-250.00")]
    s, out = make(tmp_path, ic=ic)
    assert ("IC_TB_VARIANCE", "block") in codes(out) and s["binder_status"].startswith("NOT READY")
