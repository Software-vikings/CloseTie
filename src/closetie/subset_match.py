"""Exact subset-sum: which open invoices or bills add up to one bank amount, to the cent.

Works in integer cents. Items are taken in the order given (callers pass them date-ordered), so the result is deterministic.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Sequence

MAX_ITEMS = 6
MAX_NODES = 2_000_000
MAX_MATCHES = 200


def solve(amounts: Sequence[Decimal], target: Decimal, *, max_items: int = MAX_ITEMS, max_nodes: int = MAX_NODES,
          max_matches: int = MAX_MATCHES) -> tuple[list[tuple[int, ...]], bool]:
    """(every index combination of up to `max_items` that sums to `target`, search was complete).

    `complete` is False when a limit stopped the search; a single match must then not be called unique.
    Amounts that are zero or negative are never used.
    """
    cents = [int(a * 100) for a in amounts]
    goal = int(target * 100)
    usable = [i for i, c in enumerate(cents) if 0 < c <= goal]
    values = [cents[i] for i in usable]
    n = len(values)
    largest = [0] * (n + 1)          # largest value from position k on
    total = [0] * (n + 1)            # sum of values from position k on
    where: dict[int, list[int]] = {}
    for k in range(n - 1, -1, -1):
        largest[k] = max(largest[k + 1], values[k])
        total[k] = total[k + 1] + values[k]
    for k, v in enumerate(values):
        where.setdefault(v, []).append(k)

    found: list[tuple[int, ...]] = []
    nodes = 0
    complete = True

    def search(start: int, remaining: int, slots: int, chosen: list[int]) -> None:
        nonlocal nodes, complete
        for k in where.get(remaining, ()):              # finish with exactly one more item
            if k >= start:
                if len(found) >= max_matches:
                    complete = False
                    return
                found.append(tuple(usable[j] for j in chosen + [k]))
        if slots == 1:
            return
        for k in range(start, n):
            if not complete:
                return
            if total[k] < remaining or largest[k] * slots < remaining:
                return                                  # nothing from here on can reach the target
            if values[k] >= remaining:
                continue
            nodes += 1
            if nodes > max_nodes:
                complete = False
                return
            chosen.append(k)
            search(k + 1, remaining - values[k], slots - 1, chosen)
            chosen.pop()

    if goal > 0 and n:
        search(0, goal, max_items, [])
    found.sort(key=lambda combo: (len(combo), combo))
    return found, complete
