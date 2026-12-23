"""`closetie ui`: the local browser workspace.

Bound to 127.0.0.1 only. No outbound connection is ever made. Uploaded files live in a private temporary folder that is
deleted on "Clear Session Data" and on shutdown. Every POST needs the per-run token embedded in the served page, and the
Host header must be this computer, so another website open in the browser cannot read or drive the app.
The screens' requests are answered by studio.py, which the offline web app (docs/app) runs unchanged in the browser.
"""
from __future__ import annotations

import json
import re
import secrets
import signal
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import studio
from .studio import (ASSETS, CONTENT_TYPES, MAX_FILE, MAX_REQUEST, MODULES, REPORT_FILE, SAMPLE_FOLDERS, Workspace,  # noqa: F401
                     parse_multipart, safe_name)
from .tabular import InputError

HOST = "127.0.0.1"
DEFAULT_PORT = 8765


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, port: int = DEFAULT_PORT, memory: Path | None = None):
        super().__init__((HOST, port), Handler)
        self.token = secrets.token_urlsafe(32)
        self.workspace = Workspace(Path(memory) if memory else None)

    @property
    def url(self) -> str:
        return f"http://{HOST}:{self.server_address[1]}/"

    def server_close(self) -> None:
        super().server_close()
        workspace = getattr(self, "workspace", None)
        if workspace:
            workspace.close()


class Handler(BaseHTTPRequestHandler):
    server: Server
    server_version = "CloseTie"
    sys_version = ""
    timeout = 60

    def log_message(self, *args) -> None:           # no request log: file names and ids stay private
        pass

    def _send(self, status: int, body: bytes, content_type: str, *, csp: str = "", download: str = "") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", csp or "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
        if download:
            self.send_header("Content-Disposition", f'attachment; filename="{download}"')
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, status: int = 200) -> None:
        self._send(status, json.dumps(obj).encode("utf-8"), CONTENT_TYPES[".json"])

    def _fail(self, status: int, message: str) -> None:
        self.close_connection = True
        self._json({"error": message}, status)

    def _local(self) -> bool:
        port = self.server.server_address[1]
        return self.headers.get("Host", "") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def do_GET(self) -> None:
        if not self._local():
            return self._fail(403, "this app only answers on this computer")
        path = self.path.split("?", 1)[0]
        ws = self.server.workspace
        try:
            if path == "/":
                page = (ASSETS / "index.html").read_text(encoding="utf-8")
                boot = json.dumps({"recent": ws.recent(), "states": sorted(((c, r["state_name"]) for c, r in studio.states().items()),
                                                                              key=lambda x: x[1])}).replace("<", "\\u003c")
                page = page.replace("__TOKEN__", self.server.token).replace("__BOOT__", boot)
                return self._send(200, page.encode("utf-8"), CONTENT_TYPES[".html"])
            if path.startswith("/assets/"):
                name = path[len("/assets/"):]
                file = ASSETS / name
                if name != safe_name(name) or not file.is_file() or file.suffix not in (".css", ".js", ".svg"):
                    return self._fail(404, "not found")
                return self._send(200, file.read_bytes(), CONTENT_TYPES[file.suffix])
            found = studio.get_file(ws, path)
            if found:
                ctype, name, body = found
                return self._send(200, body, ctype, csp="" if name else "default-src 'none'; style-src 'unsafe-inline'", download=name)
            return self._fail(404, "not found")
        except InputError as exc:
            return self._fail(404, str(exc))

    def do_POST(self) -> None:
        if not self._local():
            return self._fail(403, "this app only answers on this computer")
        port = self.server.server_address[1]
        if self.headers.get("Origin") not in (None, "null", f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
            return self._fail(403, "this app only answers its own page")
        if not secrets.compare_digest(self.headers.get("X-CloseTie-Token", "").encode(), self.server.token.encode()):
            return self._fail(403, "missing or wrong session token; reload the page")
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self._fail(400, "bad request")
        if length < 0 or length > MAX_REQUEST:
            return self._fail(413, "too much data at once (25 MB per file)")
        body = self.rfile.read(length)
        content_type = self.headers.get("Content-Type", "")
        path = self.path.split("?", 1)[0]
        ws = self.server.workspace
        try:
            files, data = [], {}
            if content_type.startswith("multipart/form-data"):
                files, data = parse_multipart(content_type, body)
            elif body:
                data = json.loads(body.decode("utf-8"))
                if not isinstance(data, dict):
                    raise InputError("bad request")
            if path == "/api/shutdown":
                self._json({"stopped": True})
                self.close_connection = True
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return None
            result = studio.api_post(ws, path, data, files)
        except InputError as exc:
            return self._fail(400, str(exc))
        except KeyError as exc:
            missing = exc.args == (path,)
            return self._fail(404 if missing else 400, "not found" if missing else "that request could not be read")
        except (TypeError, ValueError) as exc:
            return self._fail(400, f"that request could not be read ({type(exc).__name__})")
        except Exception as exc:                      # never show a traceback in the browser
            print(f"closetie ui: {type(exc).__name__}: {exc}", file=sys.stderr)
            return self._fail(500, "something went wrong while processing; see the window that started CloseTie")
        return self._json(result)


def serve(port: int = DEFAULT_PORT, open_browser: bool = True) -> int:
    server = None
    for candidate in (range(port, port + 10) if port else [0]):
        try:
            server = Server(candidate, Path.home() / ".closetie" / "vendor_memory.json")
            break
        except OSError:
            continue
    if server is None:
        raise InputError(f"ports {port} to {port + 9} are all in use; try --port")

    def stop(*_):
        raise KeyboardInterrupt

    if threading.current_thread() is threading.main_thread():
        for name in ("SIGTERM", "SIGHUP"):
            if hasattr(signal, name):
                signal.signal(getattr(signal, name), stop)
    print(f"CloseTie is running at {server.url} (this computer only). Press Quit Server in the app, or Ctrl+C here, to stop.", flush=True)
    if open_browser:
        threading.Timer(0.4, webbrowser.open, args=(server.url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    print("CloseTie stopped. Temporary files were deleted.")
    return 0
