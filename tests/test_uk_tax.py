"""UK 2026/27 tax checks, the UK choice in the Categorizer and Entry Advisor, and the statement reader."""
import csv
import json
import shutil
import subprocess
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from closetie import advisor, categorizer, cli, doc_extract, importers, studio, studio_tools, uk_tax
from closetie.tabular import InputError

ROOT = Path(__file__).parents[1]
SAMPLE = ROOT / "examples" / "input" / "uk_tax"
D = Decimal


def run(tmp_path, as_of="2026-11-30", **files):
    src = tmp_path / "in"
    src.mkdir(exist_ok=True)
    for name, text in files.items():
        (src / f"uk_{name}.csv").write_text(text, encoding="utf-8")
    return uk_tax.run_uk_tax(src, tmp_path / "out", company="Test Ltd", as_of=as_of)


def rows(tmp_path, name):
    with (tmp_path / "out" / name).open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def codes(tmp_path):
    return [r["code"] for r in rows(tmp_path, "findings.csv")]


def settings(**kw):
    return "setting,value\n" + "".join(f"{k},{v}\n" for k, v in kw.items())


VAT_SETTINGS = dict(vat_registered="yes", vat_period_start="2026-09-01", vat_period_end="2026-11-30")
PURCHASES = "date,supplier,net_amount,vat_amount,category,supplier_country,supplier_vat_registered,cis_status,materials,cis_deducted,goods\n"


def boxes(tmp_path):
    return {r["box"]: D(r["amount"]) for r in rows(tmp_path, "vat_boxes.csv")}


def test_vat_boxes_blocked_entertaining_insurance_and_travel(tmp_path):
    run(tmp_path, company=settings(**VAT_SETTINGS),
        sales="date,net_amount,vat_amount\n2026-09-10,10000.00,2000.00\n",
        purchases=PURCHASES + "2026-09-02,Dishoom,200.00,40.00,client_entertaining,GB,,,,,\n"
                              "2026-09-03,Hiscox UK,500.00,60.00,,GB,,,,,\n"
                              "2026-09-04,Trainline,100.00,20.00,,GB,,,,,\n"
                              "2026-09-05,British Airways,300.00,60.00,,GB,,,,,\n"
                              "2026-09-06,BT Business,90.00,18.00,,GB,,,,,\n")
    b = boxes(tmp_path)
    assert (b["Box 1"], b["Box 3"], b["Box 4"], b["Box 5"]) == (D("2000.00"), D("2000.00"), D("18.00"), D("1982.00"))
    assert (b["Box 6"], b["Box 7"]) == (D("10000.00"), D("1190.00"))
    assert sorted(codes(tmp_path)) == ["BLOCKED_INPUT_VAT", "EXEMPT_IPT_NOT_VAT", "ZERO_RATED_VAT_ERROR", "ZERO_RATED_VAT_ERROR"]
    je = rows(tmp_path, "uk_draft_je.csv")
    assert sum(D(r["debit"] or 0) for r in je) == sum(D(r["credit"] or 0) for r in je) == D("180.00")


def test_reverse_charge_on_services_from_abroad(tmp_path):
    run(tmp_path, company=settings(**VAT_SETTINGS), purchases=PURCHASES + "2026-10-02,Figma,300.00,0.00,,US,,,,,\n")
    b = boxes(tmp_path)
    assert (b["Box 1"], b["Box 4"], b["Box 5"], b["Box 6"], b["Box 7"]) == (D("60.00"), D("60.00"), D("0.00"), D("300.00"), D("300.00"))
    assert codes(tmp_path) == ["MISSING_REVERSE_CHARGE_VAT"]


def test_cis_reverse_charge_and_deduction_on_labour_only(tmp_path):
    run(tmp_path, company=settings(**VAT_SETTINGS),
        purchases=PURCHASES + "2026-10-20,Joiner A,5000.00,1000.00,cis,GB,yes,verified,1500.00,1000.00,\n"
                              "2026-10-21,Joiner B,1000.00,0.00,cis,GB,yes,unverified,0,300.00,\n"
                              "2026-10-22,Joiner C,1000.00,0.00,cis,GB,yes,gross,0,0.00,\n")
    paid = {r["subcontractor"]: D(r["deduction"]) for r in rows(tmp_path, "cis.csv")}
    assert paid == {"Joiner A": D("700.00"), "Joiner B": D("300.00"), "Joiner C": D("0.00")}
    assert sorted(codes(tmp_path)) == ["CIS_DEDUCTION_MISMATCH", "CIS_DOMESTIC_REVERSE_CHARGE_ERROR"]
    b = boxes(tmp_path)
    assert b["Box 1"] == b["Box 4"] == D("1400.00") and b["Box 6"] == D("0.00")


@pytest.mark.parametrize("registered,net,code", [("no", "90000.01", "VAT_REGISTRATION_REQUIRED"), ("no", "90000.00", "VAT_THRESHOLD_APPROACHING"),
                                                 ("yes", "87999.99", "VAT_DEREGISTRATION_AVAILABLE")])
def test_registration_thresholds(tmp_path, registered, net, code):
    run(tmp_path, company=settings(vat_registered=registered, vat_period_start="2026-09-01", vat_period_end="2026-11-30"),
        sales=f"date,net_amount,vat_amount\n2025-12-05,{net},0.00\n")
    assert codes(tmp_path) == [code]


def test_flat_rate_limited_cost_trader(tmp_path):
    out = run(tmp_path, company=settings(**VAT_SETTINGS, flat_rate_sector="Computer and IT consultancy or data processing"),
              sales="date,net_amount,vat_amount\n2026-09-10,10000.00,2000.00\n",
              purchases=PURCHASES + "2026-09-06,BT Business,90.00,18.00,,GB,,,,,\n")
    assert "16.50%" in out["vat_scheme"] and "FRS_LIMITED_COST_TRADER" in codes(tmp_path)
    assert boxes(tmp_path)["Box 1"] == D("1980.00") and boxes(tmp_path)["Box 4"] == D("0.00")


CT = "ct_item,amount,date\n"
YEAR = dict(period_start="2026-04-01", period_end="2027-03-31")


@pytest.mark.parametrize("profit,associated,tax", [("50000", "0", "9500.00"), ("250000", "0", "62500.00"), ("100000", "0", "22750.00"),
                                                   ("91350", "1", "22332.75"), ("150000", "1", "37500.00")])
def test_marginal_relief_and_associated_companies(tmp_path, profit, associated, tax):
    out = run(tmp_path, company=settings(**YEAR, associated_companies=associated), ct=CT + f"accounting_profit,{profit},\n")
    assert out["corporation_tax"] == D(tax)


def test_add_backs_and_capital_allowances(tmp_path):
    out = run(tmp_path, company=settings(**YEAR), ct=CT + "accounting_profit,100000,\ndepreciation,10000,\nclient_entertaining,2000,\n"
                                                          "fines_penalties,500,\nfull_expensing,5000,\naia,20000,\nfya,1000,2026-05-01\n"
                                                          "fya,1000,2027-02-01\nmain_pool,10000,\nspecial_pool,10000,\n")
    # 112,500 - 5,000 - 20,000 - 900 (40% + 50%) - 1,400 (14%) - 600 (6%)
    assert out["taxable_profit"] == D("84600.00")


def test_main_pool_rate_is_apportioned_across_changes():
    assert uk_tax.main_pool_rate(date(2026, 4, 1), date(2027, 3, 31)) == D("14.00")
    assert uk_tax.main_pool_rate(date(2027, 4, 1), date(2028, 3, 31)) == D("12.00")
    assert D("14") < uk_tax.main_pool_rate(date(2026, 1, 1), date(2026, 12, 31)) < D("18")
    with pytest.raises(InputError):
        uk_tax.corporation_tax([{"ct_item": "aia", "amount": "1", "date": "", "_row": 2}],
                               {"period_start": "2026-01-01", "period_end": "2027-06-30"}, [], [])


def test_section_455_splits_at_6_april_2026(tmp_path):
    out = run(tmp_path, company=settings(period_start="2025-07-01", period_end="2026-06-30"),
              dla="date,director,amount,interest_rate_pct\n2026-04-05,Sam,1000,0\n2026-04-06,Sam,1000,0\n")
    assert out["s455_tax"] == D("337.50") + D("357.50")


def test_beneficial_loan_over_10000(tmp_path):
    run(tmp_path, as_of="2027-04-05", company=settings(**YEAR), dla="date,director,amount,interest_rate_pct\n2026-04-06,Sam,20000,0\n")
    row = rows(tmp_path, "dla_s455.csv")[0]
    assert D(row["benefit_in_kind"]) == D("750.00") and D(row["class_1a_nic"]) == D("112.50")


STAFF = "date,benefit_type,person,amount,heads,miles,rate_paid,director,vehicle\n"


def test_party_cliff_edge_trivial_benefits_and_mileage(tmp_path):
    run(tmp_path, staff=STAFF + "2026-12-11,annual_event,Winter,1500.00,10,,,,\n2026-07-01,annual_event,Summer,10.00,10,,,,\n"
                                "2026-10-01,trivial,Ann,50.00,,,,no,\n2026-10-02,trivial,Ann,50.01,,,,no,\n"
                                "2026-05-01,mileage,Bo,0,,10000,0.55,no,car\n2026-05-02,mileage,Bo,0,,100,0.55,no,car\n"
                                "2026-03-31,mileage,Cy,0,,100,0.55,no,car\n")
    found = codes(tmp_path)
    assert found.count("STAFF_EVENT_OVER_150") == 1          # £150 is exempt; the £1 summer event pushes past it, so it is taxable
    assert found.count("TRIVIAL_BENEFIT_OVER_LIMIT") == 1 and found.count("MILEAGE_OVER_AMAP") == 2
    events = {r["person"]: D(r["taxable"]) for r in rows(tmp_path, "staff_benefits.csv") if r["benefit_type"] == "annual_event"}
    assert events == {"Winter": D("0.00"), "Summer": D("10.00")}


def test_party_one_penny_over_is_taxable_in_full(tmp_path):
    run(tmp_path, staff=STAFF + "2026-12-11,annual_event,Winter,1500.10,10,,,,\n")
    assert D(rows(tmp_path, "staff_benefits.csv")[0]["taxable"]) == D("1500.10")


def test_director_trivial_cap(tmp_path):
    run(tmp_path, staff=STAFF + "".join(f"2026-05-{d:02d},trivial,Dee,50,,,,yes,\n" for d in range(1, 8)))
    assert codes(tmp_path) == ["TRIVIAL_DIRECTOR_CAP"]


PAY = "employee,annual_salary,age,hourly_rate,apprentice,region,tax_code,tax_deducted,employer_nic,awe_weekly,ssp_paid_weekly\n"


def test_employer_nic_scottish_bands_minimum_wage_and_sick_pay(tmp_path):
    run(tmp_path, company=settings(employment_allowance_claimed="yes"),
        payroll=PAY + "Scot,45000,34,,no,scotland,S1257L,,,,\nRuk,45000,34,,no,england,1257L,,,,\n"
                      "Low,20000,21,12.70,no,england,,,,461.54,123.25\nTeen,20000,19,10.85,no,england,,,,100,80\n")
    r = {x["employee"]: x for x in rows(tmp_path, "payroll_uk.csv")}
    assert D(r["Scot"]["employer_nic"]) == D("6000.00") and D(r["Teen"]["employer_nic"]) == D("0.00")
    assert D(r["Scot"]["income_tax"]) == D("6882.05") and D(r["Ruk"]["income_tax"]) == D("6486.00")
    assert codes(tmp_path) == ["NLW_UNDERPAID"]
    assert D(r["Teen"]["ssp_weekly"]) == D("80.00") and D(r["Low"]["ssp_weekly"]) == D("123.25")


def test_tapered_personal_allowance():
    assert uk_tax.income_tax(D("130000"), False) == D("44703.00")
    assert uk_tax.income_tax(D("12570"), True) == D("0.00")


def test_employment_allowance_for_a_single_director(tmp_path):
    run(tmp_path, company=settings(single_director_only="yes", employment_allowance_claimed="yes"),
        payroll=PAY + "Solo,50000,40,,no,england,,,,,\n")
    assert codes(tmp_path) == ["EMPLOYMENT_ALLOWANCE_INELIGIBLE"]


def test_mtd_for_income_tax_phases(tmp_path):
    run(tmp_path, mtd="name,trader_type,basis_year,qualifying_income\nA,sole_trader,2024-25,50000.01\nB,landlord,2025-26,30000\n"
                      "C,sole_trader,2026-27,20000.01\nD,company,2024-25,900000\n")
    r = {x["name"]: x["starts"] for x in rows(tmp_path, "mtd_itsa.csv")}
    assert r == {"A": "2026-04-06", "B": "Not from this year's income", "C": "2028-04-06"}


def test_bad_input_is_refused(tmp_path):
    for files in ({"company": settings(nonsense="1"), "ct": CT + "aia,1,\n"}, {"ct": CT + "guess,1,\n", "company": settings(**YEAR)},
                  {"company": settings(flat_rate_sector="Wizardry", **VAT_SETTINGS), "sales": "date,net_amount,vat_amount\n2026-09-01,1,0\n"}):
        shutil.rmtree(tmp_path / "in", ignore_errors=True)
        with pytest.raises(InputError):
            run(tmp_path, **files)


def test_sample_data_cli_and_dashboard(tmp_path):
    assert cli.main(["uk-tax", "--in", str(SAMPLE), "--company", "Northstar UK Ltd", "--as-of", "2026-11-30", "--out", str(tmp_path / "o")]) == 0
    assert cli.main(["uk-tax", "--in", str(SAMPLE), "--company", "N", "--as-of", "2026-11-30", "--strict", "--out", str(tmp_path / "s")]) == 1
    summary = json.loads((tmp_path / "o" / "summary.json").read_text())
    assert summary["net_vat"] == "8354.00" and summary["corporation_tax"] == "22332.75" and summary["s455_tax"] == "4230.00"
    ws = studio.Workspace()
    try:
        view = ws.sample("uk_tax")
        assert view["module_label"] == "UK Tax 2026/27" and view["tb"]["title"].startswith("VAT Return")
        assert len(view["ajes"]) == 6 and all(f["how_to_fix"] for f in view["findings"])
    finally:
        ws.close()
    for path in SAMPLE.glob("*.csv"):
        assert importers.detect_kind(importers.load_source(path.name, path.read_bytes()).rows(), path.name) == path.stem


def test_verified_mileage_rates_are_shipped():
    amap = uk_tax.master()["allowable_expenses_and_ct600_addbacks"]["hmrc_amap_mileage_gbp_per_mile"]
    assert amap["car_van_first_10000"] == "0.55" and amap["car_van_first_10000_before_2026_04_06"] == "0.45"


def test_uk_merchant_rules_and_playbook():
    line = {"description": "OPENAI SUBSCRIPTION", "amount": "-18.00", "date": "2026-11-01"}
    out = categorizer.categorize([line], {"vendors": {}}, jurisdiction="UK")["rows"][0]
    assert out["account"] == "Software & Subscriptions" and out["sub_category"] == "VAT reverse charge" and out["status"] == "NEEDS_HUMAN_REVIEW"
    assert advisor.search("reverse charge", "UK")[0]["event_id"] == "UK_EVT_002"
    assert len(advisor.search("", "UK")) == 8 and len(advisor.search("")) == 40
    bp = advisor.blueprint("UK_EVT_003")
    assert bp["steps"] is None and bp["journal"] and bp["mistakes"]


def test_uk_bill_splits_vat_only_when_the_supplier_charges_it():
    text = "Screwfix\nINVOICE\nInvoice Number: S-1\nInvoice Date: 2026-11-03\nSubtotal: £100.00\nVAT: £20.00\nTotal Due: £120.00\n"
    bp = advisor.from_document(doc_extract.extract(text), "UK")
    assert [(l["code"], l["debit"], l["credit"]) for l in bp["journal"]] == [(bp["journal"][0]["code"], "100.00", ""), ("2230", "20.00", ""), ("2000", "", "120.00")]
    assert bp["no_files"]
    dinner = advisor.from_document(doc_extract.extract(text.replace("Screwfix", "Dishoom")), "UK")
    assert [l["debit"] for l in dinner["journal"] if l["debit"]] == ["120.00"]


def test_dashboard_refuses_an_unknown_jurisdiction():
    ws = studio.Workspace()
    try:
        with pytest.raises(InputError):
            studio_tools.advise(ws, {"query": "x", "jurisdiction": "FR"})
        assert studio_tools.categorize(ws, {"sample": True, "jurisdiction": "UK"})["company"] == "Northstar UK Ltd"
    finally:
        ws.close()


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_statement_reader_money_dates_and_layout(tmp_path):
    for p in (ROOT / "packaging" / "pwa" / "ocr").glob("*.js"):
        shutil.copy(p, tmp_path / p.name)
    (tmp_path / "package.json").write_text('{"type": "module"}')
    (tmp_path / "t.js").write_text("""
import { parseAmount, parseDate, detectDateOrder } from "./statement_table.js";
import { wordsToReadingOrderText } from "./ocr_layout.js";
const W = (text, x0, w = 60) => ({ text, confidence: 90, bbox: { x0, y0: 0, x1: x0 + w, y1: 20 } });
console.log(JSON.stringify([parseAmount("\\u00a31,234.56").cents, parseAmount("(5.00)").cents, parseAmount("12345"),
  parseDate("03/04/2026", "mdy").toISOString().slice(0, 10), detectDateOrder(["03/04/2026", "25/03/2026"]),
  detectDateOrder(["03/04/2026", "05/04/2026"]).sure, wordsToReadingOrderText([W("Total", 0), W("\\u00a3", 600, 12), W("12.50", 618)])]));
""", encoding="utf-8")
    out = subprocess.run(["node", "t.js"], cwd=tmp_path, capture_output=True, text=True, check=True, encoding="utf-8").stdout
    assert json.loads(out) == [123456, -500, None, "2026-03-04", {"order": "dmy", "sure": True}, False, "Total    £12.50"]
