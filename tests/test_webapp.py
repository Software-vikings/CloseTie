"""closetie ui: a live server on 127.0.0.1, driven with the standard library only."""
import base64
import http.client
import io
import json
import re
import threading
import zipfile
from pathlib import Path

import pytest

from closetie import webapp
from test_importers import inline, row, xlsx

ROOT = Path(__file__).resolve().parents[1]
CLEANUP = ROOT / "examples" / "input" / "cleanup_audit"
PARAMS = {"company": "Test Co", "period_end": "2026-11-30", "lock_date": "2026-09-30"}


@pytest.fixture
def server():
    srv = webapp.Server(0)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def call(server, method, path, body=None, headers=None, token=True):
    conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=20)
    headers = dict(headers or {})
    if token and method == "POST":
        headers["X-CloseTie-Token"] = server.token
    if isinstance(body, dict):
        body = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    conn.request(method, path, body=body, headers=headers)
    response = conn.getresponse()
    data = response.read()
    conn.close()
    return response.status, data, dict(response.getheaders())


def post(server, path, body=None, **kw):
    status, data, _ = call(server, "POST", path, body if body is not None else {}, **kw)
    return status, json.loads(data)


def multipart(server, files):
    boundary = "xxBOUNDARYxx"
    body = b"".join(f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="{n}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode()
                    + d + b"\r\n" for n, d in files) + f"--{boundary}--\r\n".encode()
    status, data, _ = call(server, "POST", "/api/inspect", body, {"Content-Type": f"multipart/form-data; boundary={boundary}"})
    return status, json.loads(data)


def choices(result):
    return [{"file_id": f["file_id"], "kind": f["kind"], "sheet": ""} for f in result["files"]]


def test_page_and_assets_are_local_only(server):
    assert server.server_address[0] == "127.0.0.1"
    status, page, headers = call(server, "GET", "/")
    assert status == 200 and server.token.encode() in page and "default-src 'self'" in headers["Content-Security-Policy"]
    served = [page]
    for asset in re.findall(rb'(?:src|href)="(/assets/[^"]+)"', page):
        status, data, _ = call(server, "GET", asset.decode())
        assert status == 200
        served.append(data)
    assert len(served) == 3
    for data in served:
        assert b"http://" not in data and b"https://" not in data and b"@import" not in data
    for bad in ("/assets/../webapp.py", "/assets/%2e%2e/webapp.py", "/assets/index.html", "/webapp.py"):
        assert call(server, "GET", bad)[0] == 404


def test_post_needs_token_and_local_host(server):
    for path in ("/api/sample", "/api/shutdown", "/api/clear-session", "/api/run", "/api/inspect", "/api/review-state"):
        assert call(server, "POST", path, {}, token=False)[0] == 403
        assert call(server, "POST", path, {}, {"X-CloseTie-Token": "wrong"}, token=False)[0] == 403
    assert call(server, "GET", "/", headers={"Host": "evil.example"})[0] == 403


def test_oversized_request_is_refused_before_reading(server):
    status = call(server, "POST", "/api/inspect", b"", {"Content-Length": str(webapp.MAX_REQUEST + 1)})[0]
    assert status == 413


def test_file_names_are_sanitised():
    assert webapp.safe_name("../../etc/passwd") == "passwd"
    assert webapp.safe_name("C:\\x\\..\\a<b>.csv") == "a_b_.csv"
    assert webapp.safe_name("...") == "file"


def test_sample_review_report_download_and_clear(server):
    status, view = post(server, "/api/sample", {"module": "cleanup"})
    assert status == 200 and view["module"] == "cleanup" and len(view["ajes"]) == 3 and len(view["kpis"]) == 5
    assert all(f["how_to_fix"] and f["walk"] for f in view["findings"])
    sid = view["id"]
    assert post(server, "/api/review-state", {"session_id": sid, "item": "AJE-001", "status": "approved", "note": "<b>ok</b>", "checks": [0]})[0] == 200
    assert post(server, "/api/review-state", {"session_id": sid, "item": "nope", "status": "approved"})[0] == 400
    status, report, headers = call(server, "GET", f"/api/report/{sid}")
    assert status == 200 and b"Reviewer notes" in report and b"&lt;b&gt;ok&lt;/b&gt;" in report and "default-src 'none'" in headers["Content-Security-Policy"]
    status, data, headers = call(server, "GET", f"/api/download/{sid}.zip")
    assert status == 200 and "attachment" in headers["Content-Disposition"]
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert {"cleanup_audit_pack.html", "findings.csv", "draft_ajes.csv", "before_after_tb.csv", "summary.json", "reviewer_notes.csv",
                "reviewer_notes.json"} <= set(z.namelist())
        assert json.loads(z.read("reviewer_notes.json"))[0]["status"] == "approved"
    root = server.workspace.root
    assert post(server, "/api/clear-session")[0] == 200
    assert list(root.iterdir()) == [] and call(server, "GET", f"/api/report/{sid}")[0] == 404


def test_all_samples(server):
    status, result = post(server, "/api/sample", {"module": "all"})
    assert status == 200 and [v["module"] for v in result["sessions"]] == ["cleanup", "binder", "clearing"]


def test_multipart_upload_inspect_and_run(server):
    files = [(p.name, p.read_bytes()) for p in sorted(CLEANUP.glob("*.csv"))]
    status, result = multipart(server, files)
    assert status == 200 and {f["kind"] for f in result["files"]} == {"trial_balance", "general_ledger", "ar_aging", "ap_aging"}
    assert not any(f["problems"] for f in result["files"]) and all(len(f["preview"]) == 3 for f in result["files"])
    status, view = post(server, "/api/run", {"module": "cleanup", "upload_id": result["upload_id"], "files": choices(result), "params": PARAMS})
    assert status == 200 and view["entity"] == "Test Co" and view["counts"]["block"] == 9
    assert {i["file"] for i in view["inputs"]} == {n for n, _ in files}
    status, error = post(server, "/api/run", {"module": "cleanup", "upload_id": result["upload_id"], "files": choices(result)[:2], "params": PARAMS})
    assert status == 400 and "still needed" in error["error"]


def test_xlsx_upload_and_pasted_data(server):
    cells = [["account", "account_type", "debit", "credit"], ["Cash", "Bank", "5.00", ""], ["Capital", "Equity", "", "5.00"]]
    book = xlsx({"TB": [row(i, *(inline(f"{c}{i}", v) for c, v in zip("ABCD", line) if v)) for i, line in enumerate(cells, 1)]})
    status, result = multipart(server, [("trial_balance.xlsx", book)])
    assert status == 200 and result["files"][0]["kind"] == "trial_balance" and not result["files"][0]["problems"]
    uid = result["upload_id"]
    for name, head in (("general_ledger", "date\ttxn_id\taccount\tdebit\tcredit"), ("ar_aging", "customer\ttotal"), ("ap_aging", "vendor\ttotal")):
        status, more = post(server, "/api/inspect", {"upload_id": uid, "paste": head + "\n", "name": name + ".tsv"})
        assert status == 200
        result["files"] += more["files"]
    status, view = post(server, "/api/run", {"module": "cleanup", "upload_id": uid, "files": choices(result), "params": PARAMS})
    assert status == 200, view
    assert view["counts"]["block"] == 0
    encoded = base64.b64encode(book).decode()
    assert post(server, "/api/inspect", {"files": [{"name": "tb.xlsx", "content_base64": encoded}]})[0] == 200


def test_ambiguous_date_is_reported_not_guessed(server):
    status, result = post(server, "/api/inspect", {"paste": "Date\tAmount\n04/05/2026\t1.00\n", "name": "bank.tsv"})
    assert status == 200 and "ambiguous" in result["files"][0]["problems"][0]
    again = {"upload_id": result["upload_id"], "file_id": result["files"][0]["file_id"], "kind": "bank_deposits", "date_format": "dmy"}
    assert post(server, "/api/inspect", again)[1]["files"][0]["problems"] == []


def test_bad_input_gives_a_message_not_a_traceback(server):
    status, error = post(server, "/api/inspect", {"paste": "   ", "name": "x.tsv"})
    assert status == 400 and "empty" in error["error"]
    assert call(server, "POST", "/api/inspect", b"{not json", {"Content-Type": "application/json"})[0] == 400


def test_shutdown_stops_server_and_deletes_temp_files():
    srv = webapp.Server(0)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    root = srv.workspace.root
    assert post(srv, "/api/shutdown") == (200, {"stopped": True})
    thread.join(10)
    assert not thread.is_alive()
    srv.server_close()
    assert not root.exists()


def test_sample_pack_runs_all_five_checks(server):
    status, result = post(server, "/api/sample", {"module": "everything"})
    assert status == 200 and [v["module"] for v in result["sessions"]] == ["cleanup", "binder", "clearing", "bank", "forensic"]
    for view in result["sessions"][3:]:
        assert view["findings"] and view["ajes"] == [] and view["side"]["rows"]
        assert all(f["how_to_fix"] for f in view["findings"])
        status, data, _ = call(server, "GET", f"/api/download/{view['id']}.zip")
        names = zipfile.ZipFile(io.BytesIO(data)).namelist()
        assert status == 200 and webapp.REPORT_FILE[view["module"]] in names and "reviewer_notes.csv" in names
        status, page, _ = call(server, "GET", f"/api/report/{view['id']}")
        assert status == 200 and b"http://" not in page and b"https://" not in page


def test_statements_cross_tie_and_drill_down(server):
    view = post(server, "/api/sample", {"module": "forensic"})[1]
    status, book = post(server, "/api/statements", {"session_id": view["id"]})
    assert status == 200 and book["tied"] and book["net_income"] == book["balance_sheet_net_income"] == "63,109.09"
    assert book["total_assets"] == book["total_liabilities_and_equity"] and book["unclassified"] == []
    accounts = [line["account"] for part in ("profit_and_loss", "balance_sheet") for section in book[part] for line in section["lines"]]
    for account in accounts:                     # every balance on either statement ties to its ledger lines
        status, detail = post(server, "/api/statements", {"session_id": view["id"], "account": account})
        assert status == 200 and detail["tied"] and detail["variance"] == "0.00", account
    assert post(server, "/api/statements", {"session_id": view["id"], "account": "Nope"})[0] == 400


def test_statements_show_a_difference_instead_of_plugging_it(server):
    view = post(server, "/api/sample", {"module": "cleanup"})[1]
    book = post(server, "/api/statements", {"session_id": view["id"]})[1]
    assert not book["tied"] and book["variance"] == "125.00"      # the sample trial balance is out by 125.00
    other = post(server, "/api/sample", {"module": "bank"})[1]
    assert post(server, "/api/statements", {"session_id": other["id"]})[0] == 400


def test_new_checks_accept_uploads_and_their_optional_files(server):
    folder = ROOT / "examples" / "input" / "bank_audit"
    files = [(p.name, p.read_bytes()) for p in sorted(folder.glob("*.csv"))]
    status, result = multipart(server, files)
    assert status == 200 and {f["kind"] for f in result["files"]} == {"bank_feed", "posted_gl", "open_ar_ap", "vendor_rules"}
    assert not any(f["problems"] for f in result["files"])
    needed = [c for c in choices(result) if c["kind"] in ("bank_feed", "posted_gl")]
    status, view = post(server, "/api/run", {"module": "bank", "upload_id": result["upload_id"], "files": needed, "params": {"company": "T"}})
    assert status == 200 and view["side"]["rows"] == []                       # no open items given, so nothing to match
    folder = ROOT / "examples" / "input" / "forensic_diff"
    status, result = multipart(server, [(p.name, p.read_bytes()) for p in sorted(folder.glob("*.csv"))])
    assert {f["kind"] for f in result["files"]} == {"gl_before", "gl_after", "tb_before", "tb_after"}
    params = {"company": "T", "lock_date": "2026-09-30"}
    status, view = post(server, "/api/run", {"module": "forensic", "upload_id": result["upload_id"], "files": choices(result), "params": params})
    assert status == 200 and view["counts"]["block"] == 4


def test_published_demo_reports_match_the_sample_outputs():
    demo = ROOT / "docs" / "demo"
    index = (ROOT / "docs" / "index.html").read_text(encoding="utf-8")
    for module, name in webapp.REPORT_FILE.items():
        source = ROOT / "examples" / "output" / webapp.SAMPLE_FOLDERS[module] / name
        assert (demo / name).read_bytes() == source.read_bytes(), name
        assert f'href="demo/{name}"' in index
    assert "http://" not in index and "https://" not in index
