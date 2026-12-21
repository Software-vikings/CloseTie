"""One shape for every problem the tools find, so reports look the same everywhere."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Iterable

BLOCK, WARN, INFO = "block", "warn", "info"


@dataclass(frozen=True)
class Finding:
    code: str
    severity: str  # block = do not post/pay; warn = a person should look; info = FYI
    message: str
    ref: str = ""
    row: int | None = None

    def as_row(self) -> dict:
        return {
            "severity": self.severity,
            "code": self.code,
            "ref": self.ref,
            "row": "" if self.row is None else self.row,
            "message": self.message,
        }


FINDING_FIELDS = ("severity", "code", "ref", "row", "message")


def has_blocks(findings: Iterable[Finding]) -> bool:
    return any(f.severity == BLOCK for f in findings)


def summarize(findings: Iterable[Finding]) -> dict:
    findings = list(findings)
    return {
        "block": sum(f.severity == BLOCK for f in findings),
        "warn": sum(f.severity == WARN for f in findings),
        "info": sum(f.severity == INFO for f in findings),
        "by_code": dict(sorted(Counter(f.code for f in findings).items())),
    }


def write_json(path, obj) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)

    def default(o):
        if isinstance(o, Decimal):
            return format(o, "f")
        return str(o)

    p.write_text(json.dumps(obj, indent=2, sort_keys=True, default=default) + "\n", encoding="utf-8")
    return p
