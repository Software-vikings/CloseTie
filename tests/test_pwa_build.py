"""packaging/build_pwa.py: the offline web app folder, built with a stand-in Pyodide so no network is needed."""
import importlib.util
import io
import json
import re
import zipfile
from pathlib import Path

import pytest

from closetie.studio import Workspace, offline_request

ROOT = Path(__file__).parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build_pwa = load("build_pwa", "packaging/build_pwa.py")


READERS = ("pdfjs/pdf.min.mjs", "pdfjs/pdf.worker.min.mjs", "tesseract/tesseract.esm.min.js", "tesseract/worker.min.js",
           "tesseract/tesseract-core-simd-lstm.wasm.js", "ocr/eng.traineddata.gz")


@pytest.fixture
def built(tmp_path, monkeypatch):
    monkeypatch.setattr(build_pwa, "third_party_readers", lambda: {name: b"stand-in" for name in READERS})
    fake = tmp_path / "pyodide"
    fake.mkdir()
    for name in build_pwa.RUNTIME:
        (fake / name).write_bytes(b"stand-in")
    out = tmp_path / "pwa"
    build_pwa.build(out, fake)
    return out


def test_every_file_is_there_and_cached_for_offline_use(built):
    worker = (built / "sw.js").read_text(encoding="utf-8")
    cached = json.loads(re.search(r"const FILES = (\[.*?\]);", worker)[1])
    for name in ("index.html", "manifest.json", "engine.zip", "worker.js", "assets/app.js", "assets/app.css",
                 "pyodide/pyodide.asm.wasm", "icons/icon-192.png", "icons/icon-512.png"):
        assert (built / name).is_file() and name in cached
    assert "__VERSION__" not in worker and re.search(r'"closetie-[^"]+-[0-9a-f]{12}"', worker)


def test_page_loads_nothing_from_outside(built):
    page = (built / "index.html").read_text(encoding="utf-8")
    assert 'name="closetie-mode" content="offline"' in page and "__TOKEN__" not in page and "__BOOT__" not in page
    assert not re.findall(r'(?:src|href)="(?:https?:)?//', page) and 'src="/' not in page
    for name in ("worker.js", "sw.js", "assets/app.js"):
        assert not re.search(r"https?://(?!www\.w3\.org)", (built / name).read_text(encoding="utf-8"))
    assert json.loads((built / "manifest.json").read_text())["display"] == "standalone"


def test_engine_zip_holds_the_engine_and_knowledge(built):
    with zipfile.ZipFile(built / "engine.zip") as z:
        names = z.namelist()
    assert "src/closetie/studio.py" in names and "examples/input/docs/check.txt" in names
    assert "src/closetie/knowledge/06_chart_of_accounts_4erp_crosswalk.json" in names
    assert not [n for n in names if "__pycache__" in n]


def test_a_wrong_download_is_refused(tmp_path, monkeypatch):
    cache = tmp_path / ".cache" / "closetie"
    cache.mkdir(parents=True)
    (cache / f"pyodide-{build_pwa.PYODIDE}.tgz").write_bytes(b"not it")
    monkeypatch.setattr(build_pwa.Path, "home", classmethod(lambda cls: tmp_path))
    with pytest.raises(SystemExit, match="checksum"):
        build_pwa.runtime(None)


def test_the_same_requests_work_without_a_server(tmp_path):
    ws = Workspace(tmp_path / "vendor_memory.json")
    try:
        status, ctype, _, body = offline_request(ws, "POST", "/api/document", '{"sample": "loan_statement"}')
        answer = json.loads(body)
        assert status == 200 and ctype.startswith("application/json") and answer["blueprint"]["total"] == "2400.00"
        status, _, name, body = offline_request(ws, "GET", f"/api/file/{answer['id']}/tally_vouchers.xlsx")
        assert status == 200 and name == "tally_vouchers.xlsx" and zipfile.is_zipfile(io.BytesIO(body))
        assert offline_request(ws, "GET", "/api/file/x/..")[0] == 404
        assert offline_request(ws, "POST", "/api/nothing")[0] == 404
        assert offline_request(ws, "POST", "/api/document", "[]")[0] == 400
    finally:
        ws.close()


def test_pdf_and_picture_readers_are_bundled_and_local(built):
    cached = json.loads(re.search(r"const FILES = (\[.*?\]);", (built / "sw.js").read_text(encoding="utf-8"))[1])
    ours = ["assets/" + p.name for p in (ROOT / "packaging" / "pwa" / "ocr").glob("*.js")]
    assert "assets/doc_ocr.js" in ours
    for name in (*READERS, *ours):
        assert (built / name).is_file() and name in cached
    for name in ours:
        assert not re.search(r"https?://|\beval\(|new Function", (built / name).read_text(encoding="utf-8"))
    page = (built / "index.html").read_text(encoding="utf-8")
    assert "script-src 'self' 'wasm-unsafe-eval'" in page and "'unsafe-eval'" not in page.replace("'wasm-unsafe-eval'", "")


def test_reader_packages_are_pinned_and_checked(tmp_path, monkeypatch):
    assert all(len(sha) == 88 and wanted for _, _, sha, wanted in build_pwa.READERS)
    cache = tmp_path / ".cache" / "closetie"
    cache.mkdir(parents=True)
    name, version, sha, _ = build_pwa.READERS[0]
    (cache / f"{name}-{version}.tgz").write_bytes(b"not it")
    monkeypatch.setattr(build_pwa.Path, "home", classmethod(lambda cls: tmp_path))
    with pytest.raises(SystemExit, match="checksum"):
        build_pwa.package(name, version, sha)
