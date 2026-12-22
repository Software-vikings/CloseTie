"""Money helpers. Ledger amounts are always Decimal, never float."""

from __future__ import annotations

import re
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Sequence

CENT = Decimal("0.01")
_STRIP = re.compile(r"[,$\s]")


def q(value: Decimal) -> Decimal:
    """Round to cents, half-up (the convention accountants expect)."""
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def to_decimal(raw) -> Decimal:
    """Parse a plain number (rate, percentage, quantity). Accepts a trailing %."""
    if isinstance(raw, Decimal):
        return raw
    if isinstance(raw, bool):
        raise ValueError(f"not a number: {raw!r}")
    if isinstance(raw, (int, float)):
        return Decimal(repr(raw))
    text = str(raw).strip().rstrip("%").strip()
    if not text:
        raise ValueError("empty number")
    # a quantity with its unit word, as printed: "20 Stk", "3 hrs", "2.5 kg" (model output, Kaggle run 8 Dec 2026)
    m = re.fullmatch(r"(-?[\d.,]+)\s*[A-Za-zÄÖÜäöüß][A-Za-zÄÖÜäöüß.]{0,11}", text)
    if m:
        text = m.group(1)
    if "," in text:
        if re.fullmatch(r"-?\d+,\d{1,4}", text):
            text = text.replace(",", ".")
        elif re.fullmatch(r"-?\d{1,3}(\.\d{3})+,\d{1,4}", text):
            text = text.replace(".", "").replace(",", ".")
        elif re.fullmatch(r"-?\d{1,3}(,\d{3})+(\.\d+)?", text):
            text = text.replace(",", "")
        else:
            raise ValueError(f"ambiguous number separators: {raw!r}")
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise ValueError(f"not a number: {raw!r}") from None
    if not value.is_finite():
        raise ValueError(f"not a finite number: {raw!r}")
    return value


_US = re.compile(r"^-?\d{1,3}(,\d{3})+(\.\d+)?$")        # 1,234 / 1,234.50
_EU = re.compile(r"^-?\d{1,3}(\.\d{3})+,\d{1,2}$")        # 1.234,50
_EU_PLAIN = re.compile(r"^-?\d+,\d{1,2}$")                 # 529,87 / 12,5
_IN = re.compile(r"^-?\d{1,2}(,\d{2})+,\d{3}(\.\d+)?$")      # 1,23,456.00
_DRCR = re.compile(r"\s*(dr|cr)\.?$", re.I)


def _separators(text: str, raw) -> str:
    """Decide what the comma means, or refuse. A comma used to be stripped everywhere, which turned the
    European "529,87" into 52987 (found on real invoices read by a model, Kaggle run 8 Dec 2026)."""
    t = re.sub(r"[$€£₹\s]", "", text).replace("\u00a0", "")
    if "," not in t:
        return t
    if "₹" in text and _IN.match(t):                      # Indian lakh grouping, only when marked as rupees
        return t.replace(",", "")
    if _US.match(t):
        return t.replace(",", "")
    if _EU.match(t):
        return t.replace(".", "").replace(",", ".")
    if _EU_PLAIN.match(t):
        return t.replace(",", ".")
    raise ValueError(f"ambiguous amount separators: {raw!r}")


def to_money(raw, *, strict: bool = True) -> Decimal:
    """Parse a money amount: "1,234.50", "$12", "(45.00)" (negative), 12.5.

    strict=True rejects more than two decimal places instead of silently rounding.
    """
    if isinstance(raw, bool) or raw is None:
        raise ValueError(f"not an amount: {raw!r}")
    if isinstance(raw, Decimal):
        value = raw
    elif isinstance(raw, int):
        value = Decimal(raw)
    elif isinstance(raw, float):
        value = Decimal(repr(raw))
    elif isinstance(raw, str):
        text = raw.strip()
        if not text:
            raise ValueError("empty amount")
        text = text.replace("\u2212", "-")                  # typographic minus
        credit = False
        side = _DRCR.search(text)                           # "500.00 Cr": Dr is positive, Cr is negative
        if side:
            credit = side.group(1).lower() == "cr"
            text = text[: side.start()].strip()
        negative = text.startswith("(") and text.endswith(")")
        if not negative and re.match(r"^[$€£₹]\s*\(.*\)$", text):
            negative, text = True, text[1:].strip()
        if negative:
            text = text[1:-1]
        elif text.endswith("-") and len(text) > 1:           # trailing minus: 1250.00-
            negative, text = True, text[:-1].strip()
        if (side and negative) or ((side or negative) and "-" in text):
            raise ValueError(f"two signs in one amount: {raw!r}")
        negative = negative != credit
        text = _separators(text, raw)
        try:
            value = Decimal(text)
        except InvalidOperation:
            raise ValueError(f"not an amount: {raw!r}") from None
        if negative:
            value = -value
    else:
        raise ValueError(f"unsupported amount type: {type(raw).__name__}")
    if not value.is_finite():
        raise ValueError(f"not a finite amount: {raw!r}")
    if strict and value != q(value):
        raise ValueError(f"more than 2 decimal places: {raw!r}")
    return q(value)


def allocate(total: Decimal, weights: Sequence[Decimal]) -> list[Decimal]:
    """Split `total` by `weights` so the parts add back to the total to the cent.

    Largest-remainder method: every part is rounded down to a cent, then the
    leftover cents go to the parts with the biggest fractional remainders
    (ties go to the earlier part, so the result is deterministic).
    """
    if not weights:
        raise ValueError("allocate: no weights")
    if any(w < 0 for w in weights):
        raise ValueError("allocate: negative weight")
    weight_sum = sum(weights)
    if weight_sum <= 0:
        raise ValueError("allocate: weights sum to zero")
    total = q(total)
    sign = -1 if total < 0 else 1
    cents = int(abs(total) / CENT)
    raw = [Decimal(cents) * w / weight_sum for w in weights]
    floors = [int(r.to_integral_value(rounding=ROUND_FLOOR)) for r in raw]
    leftover = cents - sum(floors)
    order = sorted(range(len(weights)), key=lambda i: (-(raw[i] - floors[i]), i))
    for i in order[:leftover]:
        floors[i] += 1
    return [Decimal(sign * c) * CENT for c in floors]
