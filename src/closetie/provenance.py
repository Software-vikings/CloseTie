"""Audit trail: which files a workpaper was built from (name, rows, SHA-256) and when."""
from __future__ import annotations

import csv
import hashlib
import html
import io
import os
from datetime import datetime, timezone
from pathlib import Path


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def input_record(name: str, data: bytes, rows: int) -> dict:
    return {"file": name, "rows": rows, "sha256": sha256_bytes(data)[:16]}


def csv_record(path) -> dict:
    p = Path(path)
    data = p.read_bytes()
    records = csv.reader(io.StringIO(data.decode("utf-8-sig", errors="replace"), newline=""))
    rows = sum(1 for r in records if any(c.strip() for c in r))
    return input_record(p.name, data, max(rows - 1, 0))


def run_timestamp() -> str:
    """UTC time of the run. SOURCE_DATE_EPOCH fixes it, so the same input can give byte-identical output."""
    epoch = os.environ.get("SOURCE_DATE_EPOCH")
    now = datetime.fromtimestamp(int(epoch), timezone.utc) if epoch else datetime.now(timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%SZ")


def footer_html(inputs: list[dict], run_at: str) -> str:
    rows = "".join(
        f'<tr><td>{html.escape(str(i["file"]))}</td><td class="n">{int(i["rows"])}</td><td class="c">{html.escape(i["sha256"])}</td></tr>'
        for i in inputs)
    return ('<div class="audit-foot"><h3>Audit trail: input files</h3><table><thead><tr><th>File</th><th class="n">Data rows</th>'
            f'<th>SHA-256 (first 16)</th></tr></thead><tbody>{rows}</tbody></table><p class="note">Run at {html.escape(run_at)} (UTC).</p></div>')
