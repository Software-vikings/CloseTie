"""Build the offline web app into docs/app: the dashboard, the Python engine as engine.zip, the Pyodide runtime,
and the PDF and picture readers (PDF.js, Tesseract.js and the English language file).

    python packaging/build_pwa.py                 # downloads the pinned packages once, checks them, caches them
    python packaging/build_pwa.py --pyodide DIR   # uses an unpacked Pyodide instead

Upload the folder to any static host. Build-time only: closetie itself keeps no runtime dependencies.
Third-party files are shipped unchanged, with their notices: Pyodide (MPL-2.0); PDF.js, Tesseract.js,
tesseract.js-core and the tessdata language file (Apache-2.0).
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import re
import shutil
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from closetie import __version__, studio  # noqa: E402

PYODIDE = "314.0.8"
PYODIDE_URL = f"https://registry.npmjs.org/pyodide/-/pyodide-{PYODIDE}.tgz"
PYODIDE_SHA512 = "74Wq1kXOC+CCEzAfxuRAO701nAcCMLjf8NrwvWpu8S41dVMXwXmLQ05dYB+F4e46AdnGo0oq7YHSVUpHsoarLQ=="
RUNTIME = ("pyodide.mjs", "pyodide.asm.mjs", "pyodide.asm.wasm", "python_stdlib.zip", "pyodide-lock.json")
# (package, version, sha512 from the npm registry, files taken: path inside the package -> path in the app)
PDFJS, TESSERACT = "6.5.438", "7.0.0"
READERS = (
    ("pdfjs-dist", PDFJS, "vg8Pw1x+AFKy4AMDvhuWl5cOYV8d698UoEANoFFhc79hqXDnZQqnOXoxw3HG907WHOg1JYOvLhP756boddFxpA==",
     {"build/pdf.min.mjs": "pdfjs/pdf.min.mjs", "build/pdf.worker.min.mjs": "pdfjs/pdf.worker.min.mjs", "LICENSE": "pdfjs/LICENSE",
      "cmaps/": "pdfjs/cmaps/", "standard_fonts/": "pdfjs/standard_fonts/", "iccs/": "pdfjs/iccs/", "wasm/": "pdfjs/wasm/"}),
    ("tesseract.js", TESSERACT, "exPBkd+z+wM1BuMkx/Bjv43OeLBxhL5kKWsz/9JY+DXcXdiBjiAch0V49QR3oAJqCaL5qURE0vx9Eo+G5YE7mA==",
     {"dist/tesseract.esm.min.js": "tesseract/tesseract.esm.min.js", "dist/worker.min.js": "tesseract/worker.min.js",
      "dist/worker.min.js.LICENSE.txt": "tesseract/worker.min.js.LICENSE.txt", "LICENSE.md": "tesseract/LICENSE.md"}),
    ("tesseract.js-core", TESSERACT, "WnNH518NzmbSq9zgTPeoF8c+xmilS8rFIl1YKbk/ptuuc7p6cLNELNuPAzcmsYw450ca6bLa8j3t0VAtq435Vw==",
     {"tesseract-core-simd-lstm.wasm.js": "tesseract/tesseract-core-simd-lstm.wasm.js", "LICENSE": "tesseract/LICENSE-core"}),
    ("@tesseract.js-data/eng", "1.0.0", "mbTumm6KQPUHyzTPQaF3ObXYnx0SqqfV2nabqFVQBwD6Kl7PhGSLSzOlfFTWy0P3BjghaSKA2W9GB19Jk+ZcTg==",
     {"4.0.0/eng.traineddata.gz": "ocr/eng.traineddata.gz"}),
)
CSP = ("default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; worker-src 'self'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data: blob:; base-uri 'none'; form-action 'self'")
NOTICE = ("Pyodide " + PYODIDE + " (https://github.com/pyodide/pyodide), Mozilla Public License 2.0, shipped unchanged.\n"
          "Licence text: https://www.mozilla.org/en-US/MPL/2.0/\n")


def runtime(source: Path | None) -> dict[str, bytes]:
    if source:
        return {name: (source / name).read_bytes() for name in RUNTIME}
    cache = Path.home() / ".cache" / "closetie" / f"pyodide-{PYODIDE}.tgz"
    if not cache.exists():
        cache.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(PYODIDE_URL, timeout=120) as answer:
            cache.write_bytes(answer.read())
    data = cache.read_bytes()
    if base64.b64encode(hashlib.sha512(data).digest()).decode() != PYODIDE_SHA512:
        cache.unlink()
        raise SystemExit("the Pyodide download does not match its pinned checksum; nothing was built")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        return {name: tar.extractfile(f"package/{name}").read() for name in RUNTIME}


def package(name: str, version: str, sha512: str) -> bytes:
    """One pinned npm package, downloaded once and checked against its checksum every time."""
    cache = Path.home() / ".cache" / "closetie" / f"{name.replace('/', '-').lstrip('@')}-{version}.tgz"
    if not cache.exists():
        cache.parent.mkdir(parents=True, exist_ok=True)
        url = f"https://registry.npmjs.org/{name}/-/{name.split('/')[-1]}-{version}.tgz"
        with urllib.request.urlopen(url, timeout=180) as answer:
            cache.write_bytes(answer.read())
    data = cache.read_bytes()
    if base64.b64encode(hashlib.sha512(data).digest()).decode() != sha512:
        cache.unlink()
        raise SystemExit(f"the {name} download does not match its pinned checksum; nothing was built")
    return data


def third_party_readers() -> dict[str, bytes]:
    out = {}
    for name, version, sha512, wanted in READERS:
        with tarfile.open(fileobj=io.BytesIO(package(name, version, sha512)), mode="r:gz") as tar:
            for member in tar.getmembers():
                path = member.name.split("/", 1)[-1]
                if not member.isfile() or "quickjs" in path.lower():       # the form-script sandbox is not used
                    continue
                target = wanted.get(path)
                if target is None:
                    folder = next((k for k in wanted if k.endswith("/") and path.startswith(k)), None)
                    target = wanted[folder] + path[len(folder):] if folder else None
                if target:
                    if ".." in target.split("/"):
                        raise SystemExit(f"unsafe path in {name}; nothing was built")
                    out[target] = tar.extractfile(member).read()
    return out


def engine_zip() -> bytes:
    """src/closetie (with its knowledge files) and the sample files, with fixed timestamps."""
    files = [p for p in (ROOT / "src" / "closetie").rglob("*")
             if p.is_file() and "__pycache__" not in p.parts and "ui_assets" not in p.parts]
    files += [p for p in (ROOT / "examples" / "input").rglob("*") if p.is_file()]
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for p in sorted(files):
            info = zipfile.ZipInfo(p.relative_to(ROOT).as_posix(), (2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, p.read_bytes())
    return out.getvalue()


def index_page() -> str:
    page = (ROOT / "src" / "closetie" / "ui_assets" / "index.html").read_text(encoding="utf-8")
    boot = {"recent": [],
            "states": sorted(((c, r["state_name"]) for c, r in studio.states().items()), key=lambda x: x[1])}
    head = ('<meta name="closetie-mode" content="offline">\n'
            f'<meta http-equiv="Content-Security-Policy" content="{CSP}">\n'
            '<meta name="theme-color" content="#161719">\n'
            '<link rel="manifest" href="manifest.json">\n<link rel="apple-touch-icon" href="icons/icon-192.png">\n')
    page = page.replace("__TOKEN__", "offline").replace("__BOOT__", json.dumps(boot).replace("<", "\\u003c"))
    page = page.replace('"/assets/', '"assets/')
    return page.replace('<meta name="closetie-token"', head + '<meta name="closetie-token"', 1)


def manifest() -> str:
    icon = lambda size: {"src": f"icons/icon-{size}.png", "sizes": f"{size}x{size}", "type": "image/png", "purpose": "any"}
    return json.dumps({"name": "CloseTie", "short_name": "CloseTie", "description": "Month-end checks that run on this computer.",
                       "start_url": "./index.html", "scope": "./", "display": "standalone", "background_color": "#F6F4EE",
                       "theme_color": "#161719", "icons": [icon(192), icon(512)]}, indent=1) + "\n"


def build(out: Path, pyodide: Path | None = None) -> list[str]:
    files: dict[str, bytes] = {
        "index.html": index_page().encode("utf-8"),
        "manifest.json": manifest().encode("utf-8"),
        "engine.zip": engine_zip(),
        "worker.js": (ROOT / "packaging" / "pwa" / "worker.js").read_bytes(),
        "assets/app.js": (ROOT / "src" / "closetie" / "ui_assets" / "app.js").read_bytes(),
        "assets/app.css": (ROOT / "src" / "closetie" / "ui_assets" / "app.css").read_bytes(),
        **{f"icons/{p.name}": p.read_bytes() for p in sorted((ROOT / "packaging" / "pwa" / "icons").glob("*.png"))},
        **{f"pyodide/{name}": body for name, body in runtime(pyodide).items()},
        **{f"assets/{p.name}": p.read_bytes() for p in sorted((ROOT / "packaging" / "pwa" / "ocr").glob("*.js"))},
        **third_party_readers(),
    }
    version = hashlib.sha256(b"".join(name.encode() + body for name, body in sorted(files.items()))).hexdigest()[:12]
    worker = (ROOT / "packaging" / "pwa" / "sw.js").read_text(encoding="utf-8")
    worker = worker.replace("__VERSION__", f"closetie-{__version__}-{version}")
    files["sw.js"] = worker.replace("__FILES__", json.dumps(["./", *sorted(files)])).encode("utf-8")
    files["pyodide/NOTICE.txt"] = NOTICE.encode("utf-8")
    if out.exists():
        shutil.rmtree(out)
    for name, body in files.items():
        (out / name).parent.mkdir(parents=True, exist_ok=True)
        (out / name).write_bytes(body)
    return sorted(files)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=ROOT / "docs" / "app")
    ap.add_argument("--pyodide", type=Path)
    a = ap.parse_args(argv)
    names = build(a.out, a.pyodide)
    size = sum((a.out / n).stat().st_size for n in names)
    print(f"{len(names)} files, {size / 1024 / 1024:.1f} MB in {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
