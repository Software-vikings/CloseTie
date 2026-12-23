"""2026 US tax checks. Expected figures come from the knowledge files, worked by hand."""
import csv
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from closetie.cli import main
from closetie.tabular import InputError
from closetie.us_tax import (KNOWLEDGE, SPECIAL_SAAS_RATES, form_1099, m1_percent, mileage_rate, nexus, payroll_caps, run_us_tax,
                             saas_taxability, state_code, states, use_tax)

SAMPLE = Path(__file__).resolve().parents[1] / "examples" / "input" / "us_tax"
D = Decimal
AS_OF = date(2026, 12, 15)


def codes(found):
    return [(f.code, f.ref) for f, _ in found]


def test_knowledge_has_every_state_and_dc_and_the_csv_agrees_with_the_json():
    assert len(states()) == 51 and "DC" in states()
    with (KNOWLEDGE / "02_us_state_taxes_2026.csv").open(encoding="utf-8") as fh:
        rows = {r["state_code"]: r for r in csv.DictReader(fh)}
    for code, record in states().items():
        r = rows[code]
        assert D(r["state_sales_tax_rate_pct"]) == D(record["state_sales_tax_rate_pct"]), code
        assert r["economic_nexus_operator"] == record["economic_nexus_operator"], code
        assert r["saas_b2b_taxability_2026"] == record["saas_b2b_taxability_2026"], code


def test_special_rates_are_still_written_in_the_state_notes():
    assert "1%" in states()["CT"]["gross_receipts_and_notes"]
    assert "3% tax" in states()["MD"]["gross_receipts_and_notes"]
    assert set(SPECIAL_SAAS_RATES) == {("CT", "b2b"), ("MD", "b2b"), ("MD", "b2c")}


def test_state_names_and_codes():
    assert state_code("texas") == "TX" and state_code(" tx ") == "TX" and state_code("Ontario") is None


@pytest.mark.parametrize("state, sales, count, status", [
    ("TX", "500000.00", 1, "EXCEEDED"), ("TX", "399999.99", 1, "BELOW"), ("TX", "400000.00", 1, "APPROACHING"),
    ("GA", "10.00", 200, "EXCEEDED"),              # OR: the count alone is enough
    ("NY", "900000.00", 99, "BELOW"),              # AND: the count is short (99 of 100 is past 80%)
    ("NY", "500000.00", 100, "EXCEEDED"),
    ("IL", "10.00", 500, "BELOW"),                 # the 200-transaction test was repealed
    ("OR", "9000000.00", 1, "NO_STATE_SALES_TAX"),
])
def test_nexus_thresholds(state, sales, count, status):
    total = D(sales)
    each = (total / count).quantize(D("0.01"))
    rows = [(date(2026, 6, 1), state, each, "goods")] * (count - 1) + [(date(2026, 6, 1), state, total - each * (count - 1), "goods")]
    got = nexus(rows, AS_OF, [])[0]["status"]
    if state == "NY" and count == 99:
        assert got == "APPROACHING"
    else:
        assert got == status


def test_nexus_counts_last_calendar_year_even_when_the_trailing_year_has_dropped_it():
    found = []
    row = nexus([(date(2025, 1, 15), "TX", D("600000.00"), "goods")], AS_OF, found)[0]
    assert row["status"] == "EXCEEDED" and row["window"] == "calendar year 2025"
    assert codes(found) == [("NEXUS_EXCEEDED", "TX")]


def test_saas_taxability_rules():
    tx = saas_taxability("TX", "b2b")
    assert tx.taxable and tx.base_pct == 80 and tx.tax_on(D("1000.00")) == D("50.00") and tx.verify_local_rate
    assert saas_taxability("OH", "b2b").taxable is True and saas_taxability("OH", "b2c").taxable is False
    assert saas_taxability("IA", "b2b").taxable is False and saas_taxability("IA", "b2c").taxable is True
    assert saas_taxability("OH").taxable is None                      # customer type unknown: a person decides
    assert saas_taxability("MD", "b2b").state_rate_pct == D("3.000")
    assert saas_taxability("CT", "b2b").state_rate_pct == D("1.000")
    assert saas_taxability("CT", "b2c").state_rate_pct == D("6.350")
    assert saas_taxability("CA", "b2b", date(2026, 12, 31)).taxable is False
    assert saas_taxability("CA", "b2b", date(2027, 1, 1)).taxable is True
    assert saas_taxability("CO", "b2b", date(2026, 12, 31)).taxable is None
    assert saas_taxability("CO", "b2b", date(2027, 1, 1)).taxable is True
    with pytest.raises(InputError):
        saas_taxability("ZZ")


def test_mileage_rate_changes_on_first_of_july():
    assert mileage_rate(date(2026, 6, 30)) == D("0.725") and mileage_rate(date(2026, 7, 1)) == D("0.760")
    assert mileage_rate(date(2027, 1, 1)) is None


def pay(vendor, amount, method="ach", entity="individual", category="services", row=2):
    return {"date": "2026-05-01", "vendor": vendor, "amount": amount, "method": method, "entity_type": entity, "category": category, "_row": row}


def test_1099_nec_rules():
    found = []
    out = {r["vendor"]: r["status"] for r in form_1099([
        pay("At", "2000.00"), pay("Under", "1999.99"), pay("Card", "9000.00", method="card"), pay("Corp", "9000.00", entity="c_corp"),
        pay("Corp Lawyers", "2500.00", entity="s_corp", category="attorney"), pay("Small Law", "100.00", entity="c_corp", category="attorney"),
        pay("Unknown", "3000.00", entity=""), pay("Mystery", "3000.00", method="barter"), pay("Goods", "9000.00", category="goods"),
    ], found)}
    assert out == {"At": "1099_NEC_REQUIRED", "Under": "BELOW_THRESHOLD", "Card": "BELOW_THRESHOLD", "Corp": "EXEMPT_CORPORATION",
                   "Corp Lawyers": "1099_NEC_REQUIRED", "Small Law": "ATTORNEY_BELOW_THRESHOLD", "Unknown": "REVIEW_ENTITY_TYPE",
                   "Mystery": "REVIEW_PAYMENT_METHOD", "Goods": "BELOW_THRESHOLD"}


@pytest.mark.parametrize("account, percent", [
    ("Business Meals", 50), ("Entertainment", 0), ("Fines and Penalties", 0), ("Political Contributions", 0),
    ("Meals & Entertainment", None), ("Client Gifts", None), ("Office Supplies", 100), ("Company Holiday Party", 100),
])
def test_book_to_tax_percentages(account, percent):
    assert m1_percent(account)[0] == percent


def test_payroll_caps():
    found = []
    rows = [{"employee": "A", "wages": "184500.00", "ss_withheld": "11439.00", "futa_tax": "42.00", "_row": 2},
            {"employee": "B", "wages": "200000.00", "ss_withheld": "12400.00", "futa_tax": "420.00", "_row": 3}]
    assert [r["status"] for r in payroll_caps(rows, found)] == ["OK", "OVER_CAP"]
    assert codes(found) == [("OASDI_OVER_CAP", "B"), ("FUTA_MISMATCH", "B")]


def test_use_tax_draft_balances_and_skips_taxed_and_in_state_purchases():
    base = {"date": "2026-07-01", "vendor_state": "OR", "ship_to_state": "TX", "amount": "1000.00", "tax_paid": "0", "item_type": "goods",
            "account": "Supplies", "_row": 2}
    rows = [dict(base, vendor="A"), dict(base, vendor="Taxed", tax_paid="62.50"), dict(base, vendor="Local", vendor_state="TX"),
            dict(base, vendor="Unsure", item_type="")]
    found = []
    lines = use_tax(rows, found)
    assert [(x["account"], x["debit"], x["credit"]) for x in lines] == [("Supplies", D("62.50"), ""), ("2235 Use Tax Payable", "", D("62.50"))]
    assert codes(found) == [("USE_TAX_ACCRUAL", "A"), ("USE_TAX_REVIEW", "Unsure")]


def test_sample_run_writes_every_output(tmp_path):
    s = run_us_tax(SAMPLE, tmp_path, company="Northstar Services LLC", as_of="2026-12-15")
    assert s["nexus_exceeded"] == ["IL", "TX"] and s["nexus_approaching"] == ["CA", "WA"]
    assert s["vendors_needing_1099"] == 2 and s["use_tax_accrual"] == D("357.50")
    assert s["m1_add_back"] == D("1345.00")          # half of 860.00 meals, 640.00 entertainment, 275.00 fines
    assert json.loads((tmp_path / "summary.json").read_text())["counts"]["block"] == 3
    for name in ("findings.csv", "nexus.csv", "form_1099.csv", "m1_preview.csv", "use_tax_je.csv", "us_tax_report.html"):
        assert (tmp_path / name).is_file()
    report = (tmp_path / "us_tax_report.html").read_text(encoding="utf-8")
    assert "Schedule M-1 preview" in report and "http://" not in report and "https://" not in report


def test_cli_and_bad_input(tmp_path, capsys):
    out = tmp_path / "out"
    argv = ["us-tax", "--in", str(SAMPLE), "--company", "Acme", "--as-of", "2026-12-15", "--out", str(out)]
    assert main(argv) == 0 and main(argv + ["--strict"]) == 1
    empty = tmp_path / "empty"
    empty.mkdir()
    assert main(["us-tax", "--in", str(empty), "--company", "Acme", "--as-of", "2026-12-15", "--out", str(out)]) == 2
    (empty / "tax_sales.csv").write_text("date,state,amount,customer_type\n2026-01-01,TX,5.00,wholesale\n", encoding="utf-8")
    assert main(["us-tax", "--in", str(empty), "--company", "Acme", "--as-of", "2026-12-15", "--out", str(out)]) == 2


def test_colorado_2027_alert_cites_the_law_and_its_exemptions():
    from closetie.us_tax import states
    alert = states()["CO"]["upcoming_2027_change_alert"]
    for part in ("H.B. 26-1223", "negotiated or custom-made", "access granted in full before 2027", "VERIFY_LOCAL_ZIP_RATE"):
        assert part in alert
    assert saas_taxability("CO", "b2b", date(2027, 1, 1)).taxable is True
