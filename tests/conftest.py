import csv
from pathlib import Path

import pytest


@pytest.fixture
def write(tmp_path):
    """write(name, header, rows) -> Path of a CSV in tmp_path."""

    def _write(name, header, rows):
        path = tmp_path / name
        with path.open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(header)
            w.writerows(rows)
        return path

    return _write


def read_rows(path: Path) -> list[dict]:
    with Path(path).open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))
