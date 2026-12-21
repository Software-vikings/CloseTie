import random
from decimal import Decimal

import pytest

from closetie.money import allocate, q, to_decimal, to_money

D = Decimal


@pytest.mark.parametrize(
    "raw, expected",
    [("1,234.50", D("1234.50")), ("$12", D("12.00")), ("(45.00)", D("-45.00")), (12.5, D("12.50")), (7, D("7.00")), (" 3.10 ", D("3.10"))],
)
def test_to_money_accepts_common_formats(raw, expected):
    assert to_money(raw) == expected


@pytest.mark.parametrize("raw", ["", "abc", "12O0.00", None, True, "NaN", "Infinity", "10.005"])
def test_to_money_rejects_bad_values(raw):
    with pytest.raises(ValueError):
        to_money(raw)


def test_to_money_non_strict_rounds_half_up():
    assert to_money("10.005", strict=False) == D("10.01")


def test_to_decimal_handles_percent():
    assert to_decimal("33.33%") == D("33.33")


def test_allocate_three_way_split_is_exact_and_deterministic():
    assert allocate(D("100.00"), [D(1), D(1), D(1)]) == [D("33.34"), D("33.33"), D("33.33")]


def test_allocate_negative_and_weighted():
    assert allocate(D("-100.00"), [D(1), D(1), D(1)]) == [D("-33.34"), D("-33.33"), D("-33.33")]
    assert allocate(D("100.00"), [D(60), D(40)]) == [D("60.00"), D("40.00")]
    assert allocate(D("0.00"), [D(1), D(2)]) == [D("0.00"), D("0.00")]


def test_allocate_always_adds_back_to_the_total():
    rng = random.Random(11)
    for _ in range(500):
        total = D(rng.randint(-5_000_000, 5_000_000)) / 100
        weights = [D(rng.randint(0, 100)) for _ in range(rng.randint(1, 6))]
        if sum(weights) == 0:
            continue
        parts = allocate(total, weights)
        assert sum(parts) == q(total)
        assert all(p == q(p) for p in parts)


def test_allocate_rejects_bad_weights():
    with pytest.raises(ValueError):
        allocate(D("10"), [])
    with pytest.raises(ValueError):
        allocate(D("10"), [D(0), D(0)])
    with pytest.raises(ValueError):
        allocate(D("10"), [D(-1), D(2)])


def test_european_decimal_comma_is_not_multiplied():
    from decimal import Decimal as D
    from closetie.money import to_money
    assert to_money("529,87") == D("529.87")          # was 52987 before the fix
    assert to_money("1.234,50") == D("1234.50")
    assert to_money("12,5") == D("12.50") or to_money("12,5") == D("12.5")
    assert to_money("€ 56,87") == D("56.87")
    assert to_money("1,234.50") == D("1234.50")       # US unchanged
    assert to_money("1,234") == D("1234")
    assert to_money("(1.234,50)") == D("-1234.50")


def test_ambiguous_separators_are_refused():
    import pytest
    from closetie.money import to_money
    for bad in ("1,2345", "12,345,67", "1.234.567", "1,23,456"):
        with pytest.raises(ValueError):
            to_money(bad)


def test_quantity_with_unit_and_european_unit_price():
    import pytest
    from decimal import Decimal as D
    from closetie.money import to_decimal
    assert to_decimal("20 Stk") == D("20")
    assert to_decimal("2.5 kg") == D("2.5")
    assert to_decimal("9,90") == D("9.90")
    assert to_decimal("1.234,5000") == D("1234.5000")
    assert to_decimal("19%") == D("19")
    for bad in ("20 Stk 3", "abc", "1,2,3", "12 very long unit name here"):
        with pytest.raises(ValueError):
            to_decimal(bad)
