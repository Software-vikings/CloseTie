from decimal import Decimal

import pytest

from closetie.statements import cash_flow, ratios, statements
from closetie.tabular import InputError

HEAD = "account,account_type,debit,credit\n"


def tb(tmp_path, name, *rows):
    path = tmp_path / f"{name}.csv"
    path.write_text(HEAD + "".join(r + "\n" for r in rows), encoding="utf-8")
    return path


PRIOR = ("Checking,Bank,1000,0", "Accounts Receivable,Accounts Receivable,0,0", "Common Stock,Equity,0,1000")
NOW = ("Checking,Bank,1400,0", "Accounts Receivable,Accounts Receivable,300,0", "Equipment,Fixed Asset,500,0",
       "Term Loan,Long Term Liability,0,700", "Common Stock,Equity,0,1000", "Sales,Income,0,900", "Rent,Expense,400,0")


def test_cash_flow_ties_to_the_cent(tmp_path):
    flow = cash_flow(tb(tmp_path, "p", *PRIOR), tb(tmp_path, "c", *NOW))
    total = {s["title"].split()[0]: s["total"] for s in flow["sections"]}
    assert total == {"Operating": "200.00", "Investing": "(500.00)", "Financing": "700.00"}
    assert flow["tied"] and (flow["beginning_cash"], flow["ending_cash"]) == ("1,000.00", "1,400.00")


def test_cash_flow_across_a_year_end(tmp_path):
    prior = tb(tmp_path, "p", "Checking,Bank,100,0", "Sales,Income,0,100", "Retained Earnings,Equity,0,0")
    now = tb(tmp_path, "c", "Checking,Bank,130,0", "Sales,Income,0,30", "Retained Earnings,Equity,0,100")
    flow = cash_flow(prior, now)
    assert flow["year_closed_between"] and flow["tied"] and flow["sections"][0]["total"] == "30.00"


def test_unbalanced_or_unclassified_is_refused(tmp_path):
    with pytest.raises(InputError):
        cash_flow(tb(tmp_path, "p", *PRIOR), tb(tmp_path, "c", "Checking,Bank,1,0"))
    with pytest.raises(InputError):
        ratios(tb(tmp_path, "c", "Mystery,,5,0", "Other Mystery,,0,5"))


def test_statements_balance_and_twenty_ratios(tmp_path):
    current = tb(tmp_path, "c", *NOW)
    view = statements(current)
    assert view["tied"] and view["net_income"] == view["balance_sheet_net_income"]
    got = {r["id"]: r for r in ratios(current, tb(tmp_path, "p", *PRIOR), months=1)}
    assert len(got) == 20
    assert got["NET_MARGIN"]["value"] == "55.6%" and got["NET_MARGIN"]["badge"] == "Healthy"
    assert got["DEBT_TO_EQUITY"]["value"] == "0.47x"
    assert "up from" in got["DEBT_TO_EQUITY"]["note"]
    assert got["DSO"]["value"] != "n/a"


def test_figures_that_need_the_months_are_not_guessed(tmp_path):
    got = {r["id"]: r for r in ratios(tb(tmp_path, "c", *NOW))}
    assert got["DSO"]["value"] == "n/a" and got["ROA"]["value"] == "n/a" and not got["DSO"]["badge"]
