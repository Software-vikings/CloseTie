"""The dashboard's Categorizer Review Queue, Entry Advisor and document reader, and trial-balance statements."""
from __future__ import annotations

import base64
import datetime as dt
import json
import secrets
import shutil
import subprocess
from decimal import Decimal
from pathlib import Path

from . import advisor, categorizer, doc_extract, importers, uk_tax, vendor_memory
from .statements import cash_flow, drill, ratios, statements
from .tabular import InputError, parse_date, write_csv

SAMPLES = Path(__file__).resolve().parents[2] / "examples" / "input"
DOC_SAMPLES = ("check", "bill", "payroll", "bank_statement", "loan_statement")
MAX_FILE = 25 * 1024 * 1024


def _files(data: dict) -> dict[str, tuple[str, bytes]]:
    out = {}
    for f in data.get("files") or []:
        body = base64.b64decode(f["content_base64"], validate=True)
        if len(body) > MAX_FILE:
            raise InputError(f"{f.get('name')}: larger than the 25 MB limit")
        out[f["slot"]] = (str(f.get("name") or f["slot"]), body)
    return out


def _sample(*parts: str) -> tuple[str, bytes]:
    path = SAMPLES.joinpath(*parts)
    if not path.is_file():
        raise InputError("the sample data is not installed with this copy")
    return path.name, path.read_bytes()


def _records(kind: str, name: str, body: bytes, date_format: str) -> list[dict]:
    source = importers.load_source(name, body)
    table = importers.extract(kind, source.rows())
    _, records, _ = importers.normalise(table, date_format=date_format, is_xlsx=source.is_xlsx)
    return [r for _, r in records]


def _folder(ws) -> tuple[str, Path]:
    op_id = secrets.token_urlsafe(16)
    out = ws.root / op_id / "out"
    out.mkdir(parents=True)
    ws.ops[op_id] = {"out": out}
    return op_id, out


def _names(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir() if p.is_file())


def _date(data: dict, key: str) -> dt.date | None:
    if not data.get(key):
        return None
    try:
        return parse_date(data[key], "auto-iso")
    except ValueError as exc:
        raise InputError(str(exc)) from None


def _client(data: dict) -> str:
    company = " ".join(str(data.get("company") or "").split())
    if not company:
        raise InputError("enter the client's company name: what is learned is kept separately for each client")
    return company


def _save_memory(ws) -> None:
    if ws.memory_path:
        Path(ws.memory_path).parent.mkdir(parents=True, exist_ok=True)
        vendor_memory.save(ws.memory, ws.memory_path)


def _memory(ws, company: str) -> dict:
    return ws.memory.setdefault("clients", {}).setdefault(company.lower(), {"vendors": {}})


def _jurisdiction(data: dict) -> str:
    value = str(data.get("jurisdiction") or "US").upper()
    if value not in ("US", "UK"):
        raise InputError("jurisdiction must be US or UK")
    return value


# ------------------------------------------------------------------ review queue
def categorize(ws, data: dict) -> dict:
    with ws.lock:
        date_format = data.get("date_format") or "auto-iso"
        jurisdiction = _jurisdiction(data)
        if data.get("sample") and jurisdiction == "UK":
            company = "Northstar UK Ltd"
            files = {"bank_feed": _sample("uk_bank", "bank_feed.csv")}
        elif data.get("sample"):
            company = "Northstar Services LLC"
            files = {k: _sample("bank_audit", f"{k}.csv") for k in ("bank_feed", "posted_gl", "open_ar_ap")}
        else:
            company, files = _client(data), _files(data)
        if "bank_feed" not in files:
            raise InputError("add the bank or card lines")
        read = lambda kind: _records(kind, *files[kind], date_format) if kind in files else []
        memory = _memory(ws, company)
        result = categorizer.categorize(read("bank_feed"), memory, read("posted_gl"), read("open_ar_ap"), jurisdiction)
        _save_memory(ws)
        queue_id = secrets.token_urlsafe(16)
        ws.queues[queue_id] = {"company": company, "rows": result["rows"]}
        names = {r["gl_account"] for _, r in uk_tax.merchant_rules()} if jurisdiction == "UK" else {a["name"] for a in categorizer.chart()}
        accounts = sorted(names | {h["account"] for h in categorizer.history_rows(read("posted_gl"))})
        return {"id": queue_id, "company": company, "accounts": accounts, "vendors_known": len(memory["vendors"]), **result}


def _queue(ws, data: dict) -> dict:
    queue = ws.queues.get(data.get("id", ""))
    if not queue:
        raise InputError("that review queue has been cleared")
    return queue


def approve(ws, data: dict) -> dict:
    """Mark lines approved (with the account chosen on screen) and remember the vendor for this client."""
    with ws.lock:
        queue = _queue(ws, data)
        rows = {r["n"]: r for r in queue["rows"]}
        row = rows.get(data.get("n"))
        if row is None:
            raise InputError("unknown line")
        account = str(data.get("account") or row["account"]).strip()
        if not account:
            raise InputError("choose an account before approving")
        if account != row["account"]:
            known = categorizer.account_for(account)
            row.update(account=account, account_code=known["code"] if known else "", sub_category="")
            row["deductible_pct"] = known["irs_deduct_pct"] if known else ""
        row["status"] = "APPROVED"
        if row["action"] in ("CATEGORIZE", "REVIEW_RECEIPT"):
            vendor_memory.approve(_memory(ws, queue["company"]), row["vendor"], account=account, account_code=row["account_code"],
                                  sub_category=row["sub_category"], klass=row["class"], is_1099=row["is_1099"],
                                  amount=str(abs(Decimal(row["amount"]))))
            _save_memory(ws)
        return {"rows": queue["rows"]}


def export_queue(ws, data: dict) -> dict:
    with ws.lock:
        queue = _queue(ws, data)
        approved = [r for r in queue["rows"] if r["status"] == "APPROVED"]
        if not approved:
            raise InputError("approve at least one line first")
        op_id, out = _folder(ws)
        journals, vouchers, bank_rows = [], [], []
        for r in approved:
            journal = advisor.bank_line(r)
            if journal is None:
                continue
            money_out = Decimal(r["amount"]) < 0
            kind = "Contra" if r["account_code"] in ("1010", "1020") else "Payment" if money_out else "Receipt"
            journals.append(journal)
            vouchers.append({"journal": journal, "type": kind})
            bank_rows.append(r)
        write_csv(out / "approved_lines.csv", ["date", "description", "vendor", "amount", "account_code", "account", "sub_category",
                                               "class", "deductible_pct", "is_1099", "action"], approved)
        held = advisor.export_files(out, journals=journals, vouchers=vouchers, bank_rows=bank_rows, subsidiary=queue["company"])
        return {"id": op_id, "files": _names(out), "held": held}


# ------------------------------------------------------------------ documents and the advisor
def _pdf_text(body: bytes) -> str:
    tool = shutil.which("pdftotext")
    if not tool:
        raise InputError("this copy cannot open PDFs: open the PDF, select all, copy and paste the text here")
    run = subprocess.run([tool, "-layout", "-", "-"], input=body, capture_output=True, timeout=60)
    if run.returncode:
        raise InputError("that PDF could not be read")
    return run.stdout.decode("utf-8", errors="replace")


def document_text(name: str, body: bytes) -> str:
    if body[:5] == b"%PDF-":
        return _pdf_text(body)
    if name.lower().endswith((".csv", ".xlsx", ".tsv")):
        rows = importers.load_source(name, body).rows()
        return "\n".join("  ".join(c for c in r if c.strip()) for r in rows)
    if name.lower().endswith((".png", ".jpg", ".jpeg", ".heic", ".gif", ".tif", ".tiff")):
        raise InputError("pictures cannot be read here: paste the document's text")
    return importers.decode_text(body)


def document(ws, data: dict) -> dict:
    with ws.lock:
        sample = data.get("sample")
        if sample:
            if sample not in DOC_SAMPLES:
                raise InputError("unknown sample")
            text = _sample("docs", f"{sample}.txt")[1].decode("utf-8")
            company, kind = "Northstar Services LLC", sample
        else:
            files = _files(data)
            text = document_text(*files["document"]) if "document" in files else str(data.get("text") or "")
            company, kind = str(data.get("company") or ""), str(data.get("kind") or "")
        doc = doc_extract.extract(text, kind, company=company, lock_date=_date(data, "lock_date"),
                                  date_format=data.get("date_format") or "auto-iso")
        out = {"kind": doc["kind"], "label": doc["label"], "quarantined": doc["quarantined"], "text": text[:20000],
               "fields": [[k.replace("_", " ").title(), v.replace("_", " ") if k == "direction" else v] for k, v in doc["fields"].items()],
               "findings": [f.as_row() for f in doc["findings"]], "blueprint": advisor.from_document(doc, _jurisdiction(data)),
               "files": [], "held": []}
        bp = out["blueprint"]
        if bp and bp.get("no_files"):
            out["held"] = ["Enter this bill in your accounting system with its VAT code, so the VAT is recorded."]
        elif bp and bp["date"] and bp["total"] is not None:
            out["id"], folder = _folder(ws)
            try:
                out["held"] = advisor.export_blueprint(folder, bp, subsidiary=company or "Company")
            except (InputError, ValueError) as exc:
                out["held"] = [str(exc)]
            out["files"] = _names(folder)
        return out


def advise(ws, data: dict) -> dict:
    if data.get("event_id"):
        return {"blueprint": advisor.blueprint(data["event_id"])}
    return {"events": advisor.search(str(data.get("query") or ""), _jurisdiction(data))}


# ------------------------------------------------------------------ statements from trial balances
def finance(ws, data: dict) -> dict:
    with ws.lock:
        if data.get("account"):
            paths = ws.ops.get(data.get("id", ""), {}).get("finance")
            if not paths or not paths.get("gl"):
                raise InputError("add the general ledger to see the lines behind a balance")
            return drill(paths["current"], paths["gl"], data["account"])
        if data.get("sample"):
            files = {"current": _sample("forensic_diff", "tb_after.csv"), "prior": _sample("forensic_diff", "tb_before.csv"),
                     "gl": _sample("forensic_diff", "gl_after.csv")}
            months = 9
        else:
            files = _files(data)
            months = str(data.get("months") or "").strip()
            if months and not (months.isdigit() and 1 <= int(months) <= 24):
                raise InputError("months covered must be a whole number from 1 to 24")
            months = int(months) if months else None
        session = ws.sessions.get(data.get("session_id", ""))
        paths: dict[str, Path] = {}
        op_id, out = _folder(ws)
        source = out.parent / "in"
        source.mkdir()
        if session and not files:
            names = {"forensic": {"current": "tb_after.csv", "prior": "tb_before.csv", "gl": "gl_after.csv"},
                     "cleanup": {"current": "trial_balance.csv", "gl": "general_ledger.csv"}}.get(session["module"])
            if not names:
                raise InputError("statements need a trial balance: run the Cleanup Audit or Forensic Diff, or add the files here")
            paths = {k: session["out"].parent / "in" / n for k, n in names.items()}
        else:
            if "current" not in files:
                raise InputError("add the current trial balance")
            kinds = {"current": "trial_balance", "prior": "trial_balance", "gl": "general_ledger"}
            date_format = data.get("date_format") or "auto-iso"
            for slot, (name, body) in files.items():
                if slot not in kinds:
                    raise InputError("unknown file slot")
                table = importers.extract(kinds[slot], importers.load_source(name, body).rows())
                columns, records, _ = importers.normalise(table, date_format=date_format, is_xlsx=name.lower().endswith(".xlsx"))
                paths[slot] = importers.write_canonical(source / f"{slot}.csv", columns, records)
        ws.ops[op_id]["finance"] = paths
        result = {"id": op_id, "statements": statements(paths["current"]), "cash_flow": None, "months": months, "ratios": [], "notes": []}
        try:
            if "prior" in paths:
                flow = cash_flow(paths["prior"], paths["current"])
                flow.pop("operating")
                result["cash_flow"] = flow
            else:
                result["notes"].append("Add the prior trial balance to see the cash flow statement.")
            result["ratios"] = ratios(paths["current"], paths.get("prior"), months=months)
        except InputError as exc:
            result["notes"].append(str(exc))
        write_csv(out / "ratios.csv", ["category", "name", "value", "badge", "formula", "note"], result["ratios"])
        if result["cash_flow"]:
            write_csv(out / "cash_flow.csv", ["section", "account", "amount"],
                      [{"section": s["title"], **line} for s in result["cash_flow"]["sections"] for line in s["lines"]])
        result["files"] = _names(out)
        return result


def forget(ws, data: dict) -> dict:
    """Delete everything learned about every client's vendors."""
    with ws.lock:
        ws.memory = {"clients": {}}
        ws.queues.clear()
        _save_memory(ws)
        return {"forgotten": True}


ROUTES = {"/api/forget-memory": forget, "/api/categorize": categorize, "/api/approve": approve, "/api/export-queue": export_queue, "/api/document": document,
          "/api/advisor": advise, "/api/finance": finance}
