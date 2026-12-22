"""forensic-diff: the snapshot comparison, the locked-period and Retained Earnings firewalls and the population tests."""
import csv
import hashlib
from decimal import Decimal as D
from pathlib import Path

import pytest

from closetie.cli import main
from closetie.forensic_diff import benford, median, run_forensic_diff
from closetie.how_to_fix import HOW_TO_FIX
from closetie.tabular import InputError

SAMPLE = Path(__file__).resolve().parents[1] / "examples" / "input" / "forensic_diff"


def rows(path):
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def expense(day, txn, amount, name="Acme", account="Office Supplies"):
    return [f"{day},{txn},{account},{name},,{amount},", f"{day},{txn},Business Checking,{name},,,{amount}"]


def run(tmp_path, before, after, *, lock="2026-09-30", tb_before=None, tb_after=None, **kw):
    src = tmp_path / "in"
    src.mkdir(exist_ok=True)
    for tag, lines, tb in (("before", before, tb_before), ("after", after, tb_after)):
        flat = [x for t in lines for x in t]
        (src / f"gl_{tag}.csv").write_text("date,txn_id,account,name,memo,debit,credit\n" + "".join(x + "\n" for x in flat), encoding="utf-8")
        if tb is None:                                              # a trial balance that agrees with the ledger
            net = {}
            for x in flat:
                p = x.split(",")
                net[p[2]] = net.get(p[2], D(0)) + D(p[5] or "0") - D(p[6] or "0")
            tb = [f"{a},{'Bank' if a == 'Business Checking' else 'Expense'},{max(v, D(0))},{max(-v, D(0))}" for a, v in net.items()]
        (src / f"tb_{tag}.csv").write_text("account,account_type,debit,credit\n" + "".join(x + "\n" for x in tb), encoding="utf-8")
    summary = run_forensic_diff(src, tmp_path / "out", company="Test Co", lock_date=lock, **kw)
    return summary, rows(tmp_path / "out" / "forensic_findings.csv")


def codes(found):
    return sorted(f["code"] for f in found)


def test_identical_snapshots_are_silent(tmp_path):
    books = [expense("2026-10-05", "E1", "120.55")]
    summary, found = run(tmp_path, books, books)
    assert found == [] and rows(tmp_path / "out" / "snapshot_diff.csv") == []
    assert all(r["net_change"] == "0.00" for r in rows(tmp_path / "out" / "tb_delta.csv"))


def test_add_delete_edit_and_line_order(tmp_path):
    a, b = expense("2026-10-05", "E1", "10.00"), expense("2026-10-06", "E2", "20.00")
    summary, found = run(tmp_path, [a, b], [list(reversed(a)), expense("2026-10-07", "E3", "30.00")])
    assert codes(found) == ["ADDED_TXN", "DELETED_TXN"] and summary["locked_changes"] == 0
    _, found = run(tmp_path, [a], [expense("2026-10-05", "E1", "11.00")])
    assert codes(found) == ["MODIFIED_TXN"] and "debit" in found[0]["message"]


@pytest.mark.parametrize("day,locked", [("2026-09-30", True), ("2026-10-01", False)])
def test_locked_period(tmp_path, day, locked):
    _, found = run(tmp_path, [], [expense(day, "E1", "10.00")])
    assert ("LOCKED_PERIOD_MUTATION" in codes(found)) is locked


def test_moving_a_transaction_out_of_the_locked_period_is_blocked(tmp_path):
    _, found = run(tmp_path, [expense("2026-09-10", "E1", "10.00")], [expense("2026-10-10", "E1", "10.00")])
    assert "LOCKED_PERIOD_MUTATION" in codes(found)


def test_retained_earnings_changed_without_a_ledger_entry(tmp_path):
    books = [expense("2026-10-05", "E1", "10.00")]
    old = ["Office Supplies,Expense,10,", "Business Checking,Bank,90,", "Retained Earnings,Equity,,100"]
    new = ["Office Supplies,Expense,10,", "Business Checking,Bank,140,", "Retained Earnings,Equity,,150"]
    _, found = run(tmp_path, books, books, tb_before=old, tb_after=new)
    assert codes(found) == ["PRIOR_RE_MUTATION", "TB_DELTA_UNEXPLAINED", "TB_DELTA_UNEXPLAINED"]
    assert "no ledger entry" in next(f for f in found if f["code"] == "PRIOR_RE_MUTATION")["message"]


def test_unbalanced_snapshot_is_blocked(tmp_path):
    _, found = run(tmp_path, [], [], tb_before=["Business Checking,Bank,5,"], tb_after=["Business Checking,Bank,5,"])
    assert codes(found) == ["SNAPSHOT_TB_UNBALANCED", "SNAPSHOT_TB_UNBALANCED"]


@pytest.mark.parametrize("second_day,amounts,flagged", [
    ("2026-10-11", ("4800.00", "200.00"), True),       # six days apart, sum equals the limit
    ("2026-10-12", ("4800.00", "200.00"), False),      # outside the 7-day window
    ("2026-10-06", ("5000.00", "200.00"), False),      # one is already at the limit, so it was approved
    ("2026-10-06", ("4800.00", "199.99"), False)])
def test_split_structuring(tmp_path, second_day, amounts, flagged):
    books = [expense("2026-10-05", "E1", amounts[0]), expense(second_day, "E2", amounts[1])]
    _, found = run(tmp_path, books, books)
    assert ("SPLIT_STRUCTURING" in codes(found)) is flagged


def test_outlier_needs_four_earlier_charges_and_a_real_difference(tmp_path):
    history = [expense(f"2026-0{m}-05", f"E{m}", a) for m, a in zip(range(1, 5), ("100.00", "110.00", "95.00", "105.00"))]
    for latest, earlier, flagged in (("600.00", history, True), ("600.00", history[:3], False), ("340.00", history, False)):
        books = earlier + [expense("2026-10-05", "E9", latest)]
        _, found = run(tmp_path, books, books)
        assert ("STATISTICAL_SPEND_OUTLIER" in codes(found)) is flagged
    assert median([D("1"), D("3"), D("2"), D("10")]) == D("2.5")


def test_round_cluster_and_weekend_entry(tmp_path):
    round_ones = [expense(f"2026-0{m}-05", f"E{m}", "300.00") for m in range(1, 4)] + [expense("2026-04-05", "E4", "312.40")]
    saturday = expense("2026-11-14", "JE-9", "500.00", name="")
    _, found = run(tmp_path, round_ones + [saturday], round_ones + [saturday])
    assert codes(found) == ["ROUND_NUMBER_CLUSTER", "WEEKEND_MANUAL_JE"]
    small = [expense("2026-11-14", "JE-9", "499.99", name="")]
    assert run(tmp_path, small, small)[1] == []


def test_benford_is_silent_below_one_hundred():
    def gl(n, digit):
        return {f"E{i}": [{"debit": D(f"{digit}00.00")}] for i in range(n)}
    assert benford(gl(99, 9)) == ([], {"population": 99, "tested": False, "chi_square": None})
    found, info = benford(gl(100, 9))
    assert found[0][0].code == "BENFORD_DEVIATION" and found[0][0].severity == "warn" and info["tested"]
    natural = {f"E{i}": [{"debit": D("1.07") ** i}] for i in range(200)}
    assert benford(natural)[0] == []


def test_sample_fires_every_planted_change(tmp_path):
    summary = run_forensic_diff(SAMPLE, tmp_path, company="Northstar Services LLC", lock_date="2026-09-30")
    found = rows(tmp_path / "forensic_findings.csv")
    assert set(codes(found)) == {"ADDED_TXN", "DELETED_TXN", "MODIFIED_TXN", "LOCKED_PERIOD_MUTATION", "PRIOR_RE_MUTATION",
                                 "SPLIT_STRUCTURING", "STATISTICAL_SPEND_OUTLIER", "ROUND_NUMBER_CLUSTER", "WEEKEND_MANUAL_JE"}
    assert summary["changes"] == {"ADDED_TXN": 4, "DELETED_TXN": 1, "MODIFIED_TXN": 1} and summary["locked_changes"] == 3
    assert all(f["code"] in HOW_TO_FIX for f in found)
    delta = rows(tmp_path / "tb_delta.csv")
    assert sum(D(r["net_change"]) for r in delta) == 0
    digest = hashlib.sha256((SAMPLE / "gl_after.csv").read_bytes()).hexdigest()
    page = (tmp_path / "forensic_diff_report.html").read_text(encoding="utf-8")
    assert summary["snapshot_sha256"]["gl_after.csv"] == digest and digest in page
    assert "http://" not in page and "https://" not in page


def test_cli_and_bad_input(tmp_path):
    args = ["forensic-diff", "--in", str(SAMPLE), "--company", "N", "--lock-date", "2026-09-30", "--out", str(tmp_path)]
    assert main(args) == 0 and main(args + ["--strict"]) == 1
    assert main(args[:5] + ["--lock-date", "soon", "--out", str(tmp_path)]) == 2
    with pytest.raises(InputError, match="more than zero"):
        run_forensic_diff(SAMPLE, tmp_path, company="N", lock_date="2026-09-30", approval_threshold="0")
