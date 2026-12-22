"""The page frame shared by the bank audit and forensic diff reports, in the same design as the other workpapers."""
from __future__ import annotations

from .cleanup_audit import CSS, _h, filterable_findings_table, fix_guide, fmt, issue_cell, sev_label, signoff_block, status_line
from .findings import BLOCK, FINDING_FIELDS, INFO, WARN, Finding
from .provenance import footer_html

FINDING_OUT_FIELDS = tuple(FINDING_FIELDS) + ("dollar_impact",)
SEVERITY_RANK = {BLOCK: 0, WARN: 1, INFO: 2}


def sort_found(found: list) -> list:
    """(Finding, impact) pairs, blocking first, then by size."""
    return sorted(found, key=lambda x: (SEVERITY_RANK[x[0].severity], -x[1], x[0].code, x[0].ref, x[0].row or 0))


def finding_rows(found: list):
    return ({**f.as_row(), "dollar_impact": impact} for f, impact in found)


def head(title: str, eyebrow: str, pills: list[tuple[str, str]]) -> str:
    chips = "".join(f'<span class="pill">{_h(label)}: <strong>{_h(value)}</strong></span>' for label, value in pills)
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>{_h(title)}</title><style>{CSS}</style></head><body><main>'
            f'<header class="doc-head"><div><div class="eyebrow">{_h(eyebrow)}</div><h1>{_h(title)}</h1><div class="meta-pills">{chips}'
            '<span class="pill">Mode: <strong>Offline &middot; Deterministic</strong></span></div></div>' + status_line() + "</header>")


def register(uid: str, number: int, found: list, counts: dict) -> str:
    title = f"<h2>{number}. Prioritized exception register</h2>"
    if not found:
        return title + "<p>No exceptions found.</p>"
    rows = [[i, sev_label(f.severity), issue_cell(f.code, f.ref), f.message, fmt(impact)] for i, (f, impact) in enumerate(found, 1)]
    columns = [("#", "i"), ("Severity", 0), ("Issue & Reference", 0), ("What Happened & Action Required", 0), ("$ Impact", 1)]
    return (title + filterable_findings_table(uid, columns, rows, [f"row-{f.severity}" for f, _ in found], counts)
            + fix_guide(f.code for f, _ in found))


def tail(number: int, inputs: list, run_at: str) -> str:
    return (f"<h2>{number}. Sign-off</h2>" + signoff_block()
            + '<p class="note">Nothing here has been posted. Every correction is made by a person in the accounting system.</p>'
            + footer_html(inputs, run_at) + "</main></body></html>")


def finding(code: str, severity: str, message: str, ref: str = "", row: int | None = None, impact=None):
    return Finding(code, severity, message, ref, row), impact
