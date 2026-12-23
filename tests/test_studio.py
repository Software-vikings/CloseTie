"""The dashboard: the same checks over 127.0.0.1, with a session token and nothing loaded from elsewhere."""
import base64
import io
import json
import re
import threading
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import pytest

from closetie.studio import MODULES
from closetie.webapp import ASSETS, Server


@pytest.fixture
def app(tmp_path):
    server = Server(0, tmp_path / "vendor_memory.json")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    page = urllib.request.urlopen(base + "/").read().decode()
    token = re.search(r'name="closetie-token" content="([^"]+)"', page)[1]
    yield base, token, page, server
    server.shutdown()
    server.server_close()


def call(base, path, token, data=None, headers=None):
    req = urllib.request.Request(base + path, json.dumps(data or {}).encode(),
                                 {"Content-Type": "application/json", "X-CloseTie-Token": token, **(headers or {})})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def get(url, headers=None):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers or {})) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_page_and_assets_load_nothing_from_outside(app):
    base, _, page, _ = app
    assert 'aria-label="CloseTie"' in page and "__TOKEN__" not in page and "__BOOT__" not in page
    for name in ("index.html", "app.js", "app.css"):
        text = (ASSETS / name).read_text(encoding="utf-8").replace("http://www.w3.org/2000/svg", "").replace("http%3A%2F%2Fwww.w3.org", "")
        assert not re.search(r"https?://|https?%3A|@import|url\(//", text), name
    assert get(base + "/assets/app.js")[0] == 200 and get(base + "/assets/../webapp.py")[0] == 404
    assert get(base + "/", {"Host": "evil.example"})[0] == 403


def test_posts_need_the_token_and_this_computer(app):
    base, token, _, _ = app
    assert call(base, "/api/sample", "wrong", {"module": "tax"})[0] == 403
    assert call(base, "/api/sample", token, {"module": "tax"}, {"Origin": "http://evil.example"})[0] == 403
    assert call(base, "/api/nothing", token)[0] == 404
    assert call(base, "/api/sample", token, {"module": "nope"})[0] == 400


def test_every_check_runs_from_the_screen_and_downloads(app):
    base, token, _, _ = app
    status, body = call(base, "/api/sample", token, {"module": "everything"})
    assert status == 200 and [s["module"] for s in body["sessions"]] == ["cleanup", "binder", "clearing", "bank", "forensic"]
    sessions = body["sessions"] + [call(base, "/api/sample", token, {"module": m})[1] for m in ("uk_tax", "tax")]
    assert [s["module"] for s in sessions] == list(MODULES)
    for session in sessions:
        assert session["kpis"] and session["findings"], session["module"]
        code, pack = get(f"{base}/api/download/{session['id']}.zip")
        names = zipfile.ZipFile(io.BytesIO(pack)).namelist()
        assert code == 200 and "reviewer_notes.csv" in names
        assert get(f"{base}/api/report/{session['id']}")[0] == 200
    tax = sessions[-1]
    assert [k["label"] for k in tax["kpis"]] == ["Nexus Reached", "Blocking Issues", "Warnings", "1099-NEC To File", "M-1 Add-Back"]
    assert [a["id"] for a in tax["ajes"]] == ["UT-01", "UT-02"] and all(f["how_to_fix"] for f in tax["findings"])


def test_tax_check_accepts_one_uploaded_file(app):
    base, token, _, _ = app
    csv = "date,state,amount\n2026-05-01,Texas,600000.00\n"
    _, up = call(base, "/api/inspect", token, {"files": [{"name": "tax_sales.csv", "content_base64": base64.b64encode(csv.encode()).decode()}]})
    assert up["files"][0]["kind"] == "tax_sales"
    status, view = call(base, "/api/run", token, {"module": "tax", "upload_id": up["upload_id"], "params": {"company": "A", "as_of": "2026-12-01"},
                                                  "files": [{"file_id": up["files"][0]["file_id"], "kind": "tax_sales"}]})
    assert status == 200 and view["findings"][0]["code"] == "NEXUS_EXCEEDED"


def test_tax_lookup_and_temporary_files_go_on_close(app):
    base, token, _, server = app
    status, body = call(base, "/api/tax-lookup", token, {"state": "TX", "customer_type": "b2b"})
    assert status == 200 and ["Share of the price taxed", "80%"] in body["rows"]
    root = Path(server.workspace.root)
    server.workspace.close()
    assert not root.exists()
