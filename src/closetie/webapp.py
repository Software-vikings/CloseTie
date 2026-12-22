"""`closetie ui`: a local browser workspace over the same five checks.

Bound to 127.0.0.1 only. No outbound connection is ever made. Uploaded files live in a private temporary folder that is
deleted on "Clear Session Data" and on shutdown. Every POST needs the per-run token embedded in the served page, and the
Host header must be this computer, so another website open in the browser cannot read or drive the app.
"""
from __future__ import annotations

import base64
import csv
import email
import html
import io
import json
import re
import secrets
import shutil
import signal
import sys
import tempfile
import threading
import webbrowser
import zipfile
from email.policy import HTTP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import importers
from .bank_audit import run_bank_audit
from .cleanup_audit import code_title, fmt, run_cleanup_audit
from .clearing_rec import run_clearing_rec
from .close_binder import run_close_binder
from .forensic_diff import run_forensic_diff
from .how_to_fix import HOW_TO_FIX
from .money import to_money
from .provenance import input_record, run_timestamp, sha256_bytes
from .statements import drill, statements
from .tabular import InputError, parse_date, write_csv

HOST = "127.0.0.1"
DEFAULT_PORT = 8765
MAX_FILE = 25 * 1024 * 1024
MAX_REQUEST = 110 * 1024 * 1024
ASSETS = Path(__file__).parent / "ui_assets"
SAMPLES = Path(__file__).resolve().parents[2] / "examples" / "input"
CONTENT_TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                 ".svg": "image/svg+xml", ".csv": "text/csv; charset=utf-8", ".json": "application/json; charset=utf-8", ".zip": "application/zip"}
MODULES = {"cleanup": "Forensic Cleanup Audit", "binder": "Month-End Close Binder", "clearing": "3-Way Clearing Reconciliation",
           "bank": "Bank Feed & AI-Blunder Audit", "forensic": "Forensic Diff & Anomalies"}
REPORT_FILE = {"cleanup": "cleanup_audit_pack.html", "binder": "close_binder.html", "clearing": "clearing_rec_report.html",
               "bank": "bank_audit_report.html", "forensic": "forensic_diff_report.html"}
FINDINGS_FILE = {"forensic": "forensic_findings.csv"}      # the others write findings.csv
AJE_FILE = {"cleanup": "draft_ajes.csv", "binder": "elimination_jes.csv", "clearing": "clearing_ajes.csv"}
SAMPLE_PARAMS = {
    "cleanup": {"company": "Northstar Services LLC", "period_end": "2026-11-30", "lock_date": "2026-09-30"},
    "binder": {"group": "Northstar Holdings", "period_end": "2026-11-30", "materiality_pct": "15", "materiality_amt": "500"},
    "clearing": {"processor": "stripe", "period_end": "2026-11-30"},
    "bank": {"company": "Northstar Services LLC", "owners": "Jordan Avery", "mixed_threshold": "250"},
    "forensic": {"company": "Northstar Services LLC", "lock_date": "2026-09-30", "approval_threshold": "5000", "weekend_materiality": "500"},
}
SAMPLE_FOLDERS = {"cleanup": "cleanup_audit", "binder": "close_binder", "clearing": "clearing_rec", "bank": "bank_audit",
                  "forensic": "forensic_diff"}
STATEMENT_FILES = {"cleanup": ("trial_balance.csv", "general_ledger.csv"), "forensic": ("tb_after.csv", "gl_after.csv")}
REVIEW_STATUSES = ("", "approved", "flagged")


def safe_name(name: str) -> str:
    """A file name that cannot leave its folder or hide."""
    name = re.split(r"[\\/]", str(name or ""))[-1]
    name = re.sub(r"[^A-Za-z0-9._ -]+", "_", name).strip(" .")
    return name[-100:] or "file"


def _read_rows(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _unguard(text: str) -> str:
    return text[1:] if text[:2] in ("'=", "'+", "'-", "'@") else text


def _amount(text: str):
    return to_money(text, strict=False) if text not in ("", None) else to_money("0")


class Workspace:
    """Everything the server remembers, all of it inside one temporary folder."""

    def __init__(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="closetie-"))
        self.uploads: dict[str, dict] = {}
        self.sessions: dict[str, dict] = {}
        self.lock = threading.RLock()

    def close(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def clear(self) -> None:
        with self.lock:
            self.uploads.clear()
            self.sessions.clear()
            shutil.rmtree(self.root, ignore_errors=True)
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)

    # -------------------------------------------------------------- inspect
    def add_files(self, files: list[tuple[str, bytes]], upload_id: str | None = None, date_format: str = "auto-iso") -> dict:
        with self.lock:
            if upload_id is None:
                upload_id = secrets.token_urlsafe(12)
                self.uploads[upload_id] = {}
            upload = self._upload(upload_id)
            added = []
            for name, data in files:
                if len(data) > MAX_FILE:
                    raise InputError(f"{safe_name(name)}: larger than the 25 MB limit")
                name = safe_name(name)
                source = importers.load_source(name, data)       # parsed only; never executed
                file_id = secrets.token_urlsafe(8)
                upload[file_id] = {"name": name, "data": data, "source": source}
                added.append(self.describe(upload_id, file_id, date_format=date_format))
            return {"upload_id": upload_id, "files": added}

    def _upload(self, upload_id: str) -> dict:
        if upload_id not in self.uploads:
            raise InputError("that upload is no longer in this session; add the file again")
        return self.uploads[upload_id]

    def describe(self, upload_id: str, file_id: str, kind: str | None = None, sheet: str | None = None, mapping: dict | None = None,
                 date_format: str = "auto-iso") -> dict:
        upload = self._upload(upload_id)
        if file_id not in upload:
            raise InputError("that file is no longer in this session; add it again")
        item = upload[file_id]
        source = item["source"]
        rows = source.rows(sheet or None)
        if not sheet:
            sheet = next((n for n, r in source.sheets if r is rows), "")
        kind = kind or importers.detect_kind(rows, item["name"])
        info = {"file_id": file_id, "name": item["name"], "sheets": [n for n, _ in source.sheets if n], "sheet": sheet, "kind": kind,
                "kinds": {k: v.label for k, v in importers.KINDS.items()},
                "module": next(m for m, ks in importers.MODULE_KINDS.items() if kind in ks), "headers": [], "mapping": {}, "columns": [],
                "preview": [], "notes": [], "problems": []}
        try:
            table = importers.extract(kind, rows, mapping)
            spec = importers.KINDS[kind]
            info.update(headers=table.headers, mapping=table.mapping, notes=list(table.notes), header_row=table.header_row,
                        columns=[{"name": c, "required": c in spec.required, "matched": c in table.mapping or c not in table.missing and c in spec.required}
                                 for c in spec.required + spec.optional],
                        preview=[(r + [""] * len(table.headers))[: len(table.headers)] for r in rows[table.header_row:][:3]], row_count=len(table.data))
            if table.missing:
                info["problems"].append("Choose the column for: " + ", ".join(c.replace("_", " ") for c in table.missing) + ".")
            else:
                info["notes"] += importers.normalise(table, date_format=date_format, is_xlsx=source.is_xlsx)[2]
        except InputError as exc:
            info["problems"].append(str(exc))
        return info

    # -------------------------------------------------------------- run
    def run(self, module: str, upload_id: str, choices: list[dict], params: dict) -> dict:
        if module not in MODULES:
            raise InputError("unknown module")
        with self.lock:
            upload = self._upload(upload_id)
            session_id = secrets.token_urlsafe(16)
            folder = self.root / session_id
            src, out = folder / "in", folder / "out"
            src.mkdir(parents=True)
            try:
                date_format = params.get("date_format") or "auto-iso"
                chosen: dict[str, dict] = {}
                for c in choices:
                    if c.get("kind") in importers.MODULE_KINDS[module]:
                        if c["kind"] in chosen:
                            raise InputError(f"two files are marked as {importers.KINDS[c['kind']].label}; keep one")
                        chosen[c["kind"]] = c
                missing = [importers.KINDS[k].label for k in importers.MODULE_KINDS[module] if k not in chosen and k not in importers.OPTIONAL_KINDS]
                if missing:
                    raise InputError(f"still needed for this check: {', '.join(missing)}")
                records, notes, fingerprints = [], [], {}
                for kind in (k for k in importers.MODULE_KINDS[module] if k in chosen):
                    c = chosen[kind]
                    if c.get("file_id") not in upload:
                        raise InputError("a chosen file is no longer in this session; add it again")
                    item = upload[c["file_id"]]
                    source = item["source"]
                    table = importers.extract(kind, source.rows(c.get("sheet") or None), c.get("mapping"))
                    columns, data, extra = importers.normalise(table, date_format=date_format, is_xlsx=source.is_xlsx)
                    importers.write_canonical(src / f"{kind}.csv", columns, data)
                    label = item["name"] + (f" [{c['sheet']}]" if c.get("sheet") and len(source.sheets) > 1 else "")
                    records.append(input_record(label, item["data"], len(data)))
                    fingerprints[f"{kind}.csv"] = sha256_bytes(item["data"])
                    notes += [f"{item['name']}: {n}" for n in table.notes + extra]
                self._engine(module, src, out, params, date_format, records, fingerprints)
            except Exception:
                shutil.rmtree(folder, ignore_errors=True)
                raise
            self.sessions[session_id] = {"id": session_id, "module": module, "out": out, "params": params, "review": {}, "notes": notes}
            return self.view(session_id)

    def _engine(self, module, src, out, params, date_format, records, fingerprints) -> None:
        def day(key, label):
            value = str(params.get(key) or "").strip()
            if not value:
                raise InputError(f"enter the {label}")
            try:
                return parse_date(value, date_format)
            except ValueError as exc:
                raise InputError(f"{label}: {exc}") from None

        company = str(params.get("company") or "")
        if module == "bank":
            run_bank_audit(src, out, company=company, owners=str(params.get("owners") or "").split(","),
                           mixed_threshold=str(params.get("mixed_threshold") or "250"), inputs=records)
            return
        if module == "forensic":
            run_forensic_diff(src, out, company=company, lock_date=day("lock_date", "lock date"),
                              approval_threshold=str(params.get("approval_threshold") or "5000"),
                              weekend_materiality=str(params.get("weekend_materiality") or "500"), inputs=records, fingerprints=fingerprints)
            return
        period_end = day("period_end", "period end date")
        if module == "cleanup":
            run_cleanup_audit(src, out, period_end=period_end, lock_date=day("lock_date", "lock date"),
                              company=str(params.get("company") or ""), inputs=records)
        elif module == "binder":
            run_close_binder(src, out, period_end=period_end, group=str(params.get("group") or ""),
                             materiality_pct=str(params.get("materiality_pct") or "15"), materiality_amt=str(params.get("materiality_amt") or "500"),
                             inputs=records)
        else:
            run_clearing_rec(src, out, processor=str(params.get("processor") or ""), period_end=period_end, inputs=records)

    def sample(self, module: str) -> dict:
        if module not in MODULES:
            raise InputError("unknown module")
        folder = SAMPLES / SAMPLE_FOLDERS[module]
        if not folder.is_dir():
            raise InputError("the sample data is not installed with this copy")
        upload = self.add_files([(p.name, p.read_bytes()) for p in sorted(folder.glob("*.csv"))])
        choices = [{"file_id": f["file_id"], "kind": Path(f["name"]).stem, "sheet": ""} for f in upload["files"]]
        return self.run(module, upload["upload_id"], choices, dict(SAMPLE_PARAMS[module], date_format="auto-iso"))

    # -------------------------------------------------------------- results
    def session(self, session_id: str) -> dict:
        if session_id not in self.sessions:
            raise InputError("that session has been cleared")
        return self.sessions[session_id]

    def view(self, session_id: str) -> dict:
        s = self.session(session_id)
        module, out, params = s["module"], s["out"], s["params"]
        summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
        counts = summary["counts"]
        ajes: dict[str, dict] = {}
        for r in _read_rows(out / AJE_FILE[module]) if module in AJE_FILE else []:
            a = ajes.setdefault(r["aje_id" if "aje_id" in r else "je_id"], {
                "date": r["date"], "code": r["finding_code"], "title": code_title(r["finding_code"]), "memo": _unguard(r["memo"]),
                "badge": "Draft Reversal" if r["finding_code"] == "DUPLICATE_TXN" else "Pending Partner Sign-Off", "lines": [], "_total": to_money("0")})
            a["_total"] += _amount(r["debit"])
            a["lines"].append({"entity": _unguard(r.get("entity", "")), "account": _unguard(r["account"]),
                               "debit": fmt(_amount(r["debit"])) if r["debit"] else "", "credit": fmt(_amount(r["credit"])) if r["credit"] else ""})
        aje_list = [{"id": k, **{x: y for x, y in a.items() if x != "_total"}, "total": fmt(a["_total"])} for k, a in ajes.items()]

        tb = self._tb_view(module, out, summary)
        findings = []
        for i, r in enumerate(_read_rows(out / FINDINGS_FILE.get(module, "findings.csv"))):
            ref, code = _unguard(r["ref"]), r["code"]
            linked = [a for a in aje_list if a["code"] == code and ref and (ref in a["memo"] or any(line["account"] == ref for line in a["lines"]))]
            findings.append({"key": f"F{i}", "severity": r["severity"], "code": code, "title": code_title(code), "ref": ref, "row": r["row"],
                             "message": _unguard(r["message"]), "impact": fmt(_amount(r["dollar_impact"])), "how_to_fix": list(HOW_TO_FIX.get(code, ())),
                             "aje_ids": [a["id"] for a in linked], "walk": self._walk(code, ref, r, linked, tb, summary)})
        return {"id": session_id, "module": module, "module_label": MODULES[module],
                "entity": params.get("company") or params.get("group") or f"{str(params.get('processor', '')).title().replace('Paypal', 'PayPal')} Clearing",
                "subtitle": self._subtitle(module, summary, params), "counts": counts, "kpis": self._kpis(module, summary, counts),
                "findings": findings, "ajes": aje_list, "tb": tb, "side": self._side(module, out), "has_statements": module in STATEMENT_FILES, "notes": s["notes"], "inputs": summary["inputs"], "run_at": summary["run_at_utc"],
                "files": sorted(p.name for p in out.iterdir()), "review": s["review"]}

    @staticmethod
    def _subtitle(module, summary, params) -> str:
        if module == "bank":
            return f"Bank Lines: {summary['bank_lines']} \u00b7 Posted Transactions: {summary['posted_transactions']}"
        if module == "forensic":
            return f"Locked Through: {summary['lock_date']} \u00b7 Transactions: {summary['transactions_before']} \u2192 {summary['transactions_after']}"
        text = f"Period End: {summary['period_end']}"
        if module == "cleanup":
            return f"{text} \u00b7 Lock Date: {summary['lock_date']}"
        if module == "binder":
            return f"{text} \u00b7 Entities: {', '.join(summary['entities'])}"
        return f"{text} \u00b7 Processor: {summary['processor']}"

    @staticmethod
    def _kpis(module, summary, counts) -> list:
        def kpi(label, value, tone, action="", money=False, sub=""):
            return {"label": label, "value": str(value), "tone": tone, "action": action, "money": money, "sub": sub}

        blocking = kpi("Blocking Issues", counts["block"], "crimson" if counts["block"] else "emerald", "block",
                       sub="Require resolution before close" if counts["block"] else "Nothing blocks the close")
        warnings = kpi("Warnings", counts["warn"], "golden" if counts["warn"] else "emerald", "warn",
                       sub="Flagged for manual review" if counts["warn"] else "Nothing flagged")
        if module == "bank":
            kinds, matches = summary["classification"], summary["multi_match"]
            return [kpi("Suggested Accounts", f"{kinds['EXACT_RULE'] + kinds['HISTORICAL_CONSENSUS']}/{sum(kinds.values())}", "cobalt", "tb",
                        sub="From rules or consistent history"), blocking, warnings,
                    kpi("Exposure", fmt(_amount(summary["total_dollar_exposure"])), "cobalt", "all", True, sub="Total exception scope"),
                    kpi("Lump-Sum Matches", f"{matches['UNIQUE_MULTI_MATCH']} \u00b7 {matches['AMBIGUOUS_MULTI_MATCH']}", "cobalt", "tb",
                        sub="Unique \u00b7 ambiguous")]
        if module == "forensic":
            n = summary["changes"]
            return [kpi("Changes", sum(n.values()), "cobalt", "tb", sub=f"{n['ADDED_TXN']} added \u00b7 {n['DELETED_TXN']} deleted \u00b7 {n['MODIFIED_TXN']} edited"),
                    blocking, warnings,
                    kpi("Locked Period", summary["locked_changes"], "crimson" if summary["locked_changes"] else "emerald", "block",
                        sub="Changes inside the lock" if summary["locked_changes"] else "Untouched"),
                    kpi("Transactions", f"{summary['transactions_before']} \u2192 {summary['transactions_after']}", "cobalt", "tb", sub="Earlier to later snapshot")]
        if module == "cleanup":
            diff, grade = _amount(summary["tb_difference"]), summary["cleanup_risk_grade"]
            risk = "Low Risk" if grade in "AB" else "Moderate Risk" if grade == "C" else "High Risk"
            return [kpi("Cleanup Risk Grade", grade, "emerald" if grade in "ABC" else "crimson", "all",
                        sub=f"{_amount(summary['risk_points']).to_integral_value()} Risk Points \u00b7 {risk}"),
                    blocking, warnings, kpi("Cleanup Exposure", fmt(_amount(summary["total_dollar_exposure"])), "cobalt", "all", True, sub="Total exception scope"),
                    kpi("TB Difference", fmt(diff), "crimson" if diff else "emerald", "tb", True,
                        sub="Out of balance (Debits \u2260 Credits)" if diff else "Debits equal credits")]
        if module == "binder":
            total = _amount(summary["consolidated_total"])
            return [kpi("Close Status", "Ready" if not counts["block"] else "Not Ready", "emerald" if not counts["block"] else "crimson", "all",
                        sub="Ready for reviewer sign-off" if not counts["block"] else "Clear blocking items first"),
                    blocking, warnings, kpi("Entities \u00b7 Schedules Tied", f"{len(summary['entities'])} \u00b7 {summary['bs_ties']}/{summary['bs_accounts_tested']}", "cobalt", "reports",
                                            sub="Balance sheet accounts that tie"),
                    kpi("Consolidated Total", fmt(total), "emerald" if not total else "crimson", "tb", True,
                        sub="Nets to zero" if not total else "Does not net to zero")]
        unexplained = _amount(summary["unexplained_clearing"])
        return [kpi("3-Way Matched", f"{summary['matched_three_way']}/{summary['payouts']}", "cobalt", "all", sub="Payouts tied three ways"), blocking, warnings,
                kpi("Clearing Balance", fmt(_amount(summary["clearing_balance"])), "cobalt", "tb", True, sub="Ledger balance at period end"),
                kpi("Unexplained Residual", fmt(unexplained), "crimson" if unexplained else "emerald", "tb", True,
                    sub="Not explained by drafts or timing" if unexplained else "Fully explained")]

    @staticmethod
    def _side(module, out):
        """The overview table beside the register, for checks that draft no journal entries."""
        def money(v):
            return fmt(_amount(v))

        if module == "bank":
            rows = [[r["bank_date"], money(r["bank_amount"]), r["result"].split("_")[0].title(), _unguard(r["item_ids"])]
                    for r in _read_rows(out / "multi_matches.csv")]
            return {"title": "Lump-Sum Matches", "columns": ["Date", "Amount", "Result", "Items"], "rows": rows, "numeric": [1],
                    "note": "Ambiguous lines list every combination; check the deposit slip."}
        if module == "forensic":
            rows = [[_unguard(r["account"]), money(r["before"]), money(r["after"]), money(r["net_change"])]
                    for r in _read_rows(out / "tb_delta.csv") if _amount(r["net_change"])]
            return {"title": "Accounts That Moved", "columns": ["Account", "Before", "After", "Net Change"], "rows": rows, "numeric": [1, 2, 3],
                    "note": "Debits positive, credits negative."}
        return None

    @staticmethod
    def _tb_view(module, out, summary) -> dict:
        def money(v):
            return fmt(_amount(v))

        def sides(label, values) -> dict:            # Decimal totals of the debit and credit balances, for display
            nets = [_amount(v) for v in values]
            debit, credit = sum((n for n in nets if n > 0), to_money("0")), -sum((n for n in nets if n < 0), to_money("0"))
            return {"label": label, "debit": fmt(debit), "credit": fmt(credit), "diff": fmt(debit - credit)}

        if module == "cleanup":
            rows = _read_rows(out / "before_after_tb.csv")
            body, total = rows[:-1], rows[-1]
            note = ("Balanced AJEs cannot clear a one-sided source error, so the difference is kept, not plugged. Fix the source ledger first."
                    if _amount(total["adjusted_net"]) else "Debits equal credits before and after the drafted entries.")
            return {"summary_lines": [sides("Unadjusted TB", [r["unadjusted_net"] for r in body]), sides("Adjusted TB", [r["adjusted_net"] for r in body])],
                    "title": "Before vs After Trial Balance", "columns": ["Account", "Type", "Unadjusted", "AJE Impact", "Adjusted"],
                    "rows": [[_unguard(r["account"]), r["account_type"], money(r["unadjusted_net"]), money(r["aje_adjustment"]), money(r["adjusted_net"])] for r in body],
                    "total": ["Net Difference (Dr+ / Cr-)", "", money(total["unadjusted_net"]), money(total["aje_adjustment"]), money(total["adjusted_net"])],
                    "note": note, "highlight": bool(_amount(total["adjusted_net"]))}
        if module == "bank":
            rows = [[r["date"], _unguard(r["raw_description"]), _unguard(r["cleaned_payee"]), money(r["amount"]),
                     r["classification"].replace("_", " ").title(), _unguard(r["suggested_account"]), _unguard(r["basis"])]
                    for r in _read_rows(out / "categorization_suggestions.csv")]
            return {"title": "Categorization Suggestions", "columns": ["Date", "Raw Bank String", "Payee", "Amount", "Source", "Suggested Account", "Basis"],
                    "rows": rows, "total": None, "numeric": [3], "note": "The raw bank string is kept beside the cleaned payee. Nothing is posted.",
                    "highlight": False}
        if module == "forensic":
            body = _read_rows(out / "tb_delta.csv")
            total = [fmt(sum((_amount(r[k]) for r in body), to_money("0"))) for k in ("before", "after", "net_change")]
            return {"title": "Trial Balance Delta", "columns": ["Account", "Type", "Before", "After", "Net Change"],
                    "rows": [[_unguard(r["account"]), r["account_type"], money(r["before"]), money(r["after"]), money(r["net_change"])] for r in body],
                    "total": ["Total (Dr+ / Cr-)", "", *total], "numeric": [2, 3, 4], "note": "Each column should total 0.00.", "highlight": False}
        if module == "binder":
            with (out / "consolidated_tb.csv").open(newline="", encoding="utf-8") as fh:
                table = list(csv.reader(fh))
            head, body, total = table[0], table[1:-1], table[-1]
            return {"summary_lines": [sides("Combined TB", [r[head.index("combined")] for r in body]), sides("Consolidated TB", [r[head.index("consolidated")] for r in body])],
                    "title": "Consolidated Trial Balance (Dr+ / Cr-)", "columns": [_unguard(h).replace("_", " ").title() if i < 2 or h in ("combined", "eliminations", "consolidated") else _unguard(h) for i, h in enumerate(head)],
                    "rows": [[_unguard(r[0]), r[1], *map(money, r[2:])] for r in body], "total": ["Total", "", *map(money, total[2:])],
                    "note": "Each column should total 0.00.", "highlight": bool(_amount(total[-1]))}
        rows = [["Clearing account per ledger", money(summary["clearing_balance"])], ["Effect of the drafted entries", money(summary["aje_effect_on_clearing"])],
                ["Less: payouts with no ledger credit yet", money(-_amount(summary["payouts_awaiting_ledger_credit"]))]]
        causes = [[c["cause"], money(c["amount"])] for c in summary.get("residual_candidates", [])]
        return {"title": "Clearing Balance Walk", "columns": ["Step", "Amount (Dr+ / Cr-)"], "rows": rows,
                "total": ["Unexplained (should be 0.00)", money(summary["unexplained_clearing"])], "causes": causes,
                "note": "Candidate causes are listed to check; they need not add up to the residual." if causes else "", "highlight": bool(_amount(summary["unexplained_clearing"]))}

    @staticmethod
    def _walk(code, ref, row, linked, tb, summary) -> list:
        impact = fmt(_amount(row["dollar_impact"]))
        if linked and tb["title"].startswith("Before"):
            wanted = {line["account"] for a in linked for line in a["lines"]}
            return [[f"{r[0]}: unadjusted {r[2]}, adjustment {r[3]}", f"adjusted {r[4]}"] for r in tb["rows"] if r[0] in wanted]
        if code in ("AR_TIEOUT", "AP_TIEOUT"):
            return [["Aging less trial balance", fmt(_amount(summary["ar_variance" if code == "AR_TIEOUT" else "ap_variance"]))],
                    ["Proposed adjustment (none: find the source entries)", "0.00"], ["Target variance", "0.00"]]
        if code == "TB_OUT_OF_BALANCE":
            return [["Debits less credits", fmt(_amount(summary["tb_difference"]))], ["Effect of balanced draft entries", "0.00"], ["Target after fixing the source", "0.00"]]
        if code in ("UNDEPOSITED_FUNDS", "SUSPENSE_BALANCE", "CLEARING_BALANCE") and tb["title"].startswith("Before"):
            for r in tb["rows"]:
                if r[0] == ref:
                    return [["Unadjusted balance", r[2]], ["Proposed adjustment (none drafted)", r[3]], ["Target balance", "0.00"]]
        if code == "CLEARING_UNEXPLAINED":
            return tb["rows"] + [tb["total"]]
        return [["Amount in question", impact], ["Proposed adjustment", linked[0]["total"] if linked else "none drafted"]]

    # -------------------------------------------------------------- financial statements
    def statements(self, session_id: str, account: str | None = None) -> dict:
        with self.lock:
            s = self.session(session_id)
            if s["module"] not in STATEMENT_FILES:
                raise InputError("financial statements need a trial balance and a ledger: run the Cleanup Audit or Forensic Diff")
            tb, gl = (s["out"].parent / "in" / name for name in STATEMENT_FILES[s["module"]])
            return drill(tb, gl, account) if account else dict(statements(tb), session_id=session_id)

    # -------------------------------------------------------------- review state and exports
    def set_review(self, session_id: str, item: str, data: dict) -> dict:
        with self.lock:
            s = self.session(session_id)
            view = self.view(session_id)
            known = {a["id"] for a in view["ajes"]} | {f["key"] for f in view["findings"]}
            if item not in known:
                raise InputError("unknown entry or finding")
            current = s["review"].setdefault(item, {"status": "", "note": "", "checks": []})
            if "status" in data:
                if data["status"] not in REVIEW_STATUSES:
                    raise InputError("unknown review status")
                current["status"] = data["status"]
            if "note" in data:
                current["note"] = str(data["note"])[:4000]
            if "checks" in data:
                current["checks"] = sorted({int(i) for i in data["checks"] if 0 <= int(i) < 20})
            current["updated_at_utc"] = run_timestamp()
            return {"review": s["review"]}

    def _review_rows(self, session_id: str) -> list[dict]:
        s = self.session(session_id)
        names = {f["key"]: f"{f['code']} {f['ref']}" for f in self.view(session_id)["findings"]}
        return [{"item": names.get(k, k), "status": v["status"], "reviewer_note": v["note"],
                 "checklist_steps_done": ", ".join(str(i + 1) for i in v["checks"]), "updated_at_utc": v.get("updated_at_utc", "")}
                for k, v in s["review"].items() if v["status"] or v["note"] or v["checks"]]

    def report_html(self, session_id: str) -> bytes:
        s = self.session(session_id)
        text = (s["out"] / REPORT_FILE[s["module"]]).read_text(encoding="utf-8")
        rows = self._review_rows(session_id)
        if rows:
            body = "".join("<tr>" + "".join(f"<td>{html.escape(str(v))}</td>" for v in r.values()) + "</tr>" for r in rows)
            section = ('<h2>Reviewer notes and approvals</h2><table><thead><tr><th>Item</th><th>Status</th><th>Note</th><th>Checklist steps done</th>'
                       f'<th>Updated (UTC)</th></tr></thead><tbody>{body}</tbody></table>')
            text = text.replace("</main></body></html>", section + "</main></body></html>")
        return text.encode("utf-8")

    def pack(self, session_id: str) -> bytes:
        s = self.session(session_id)
        rows = self._review_rows(session_id)
        notes = write_csv(s["out"].parent / "reviewer_notes.csv", ("item", "status", "reviewer_note", "checklist_steps_done", "updated_at_utc"), rows)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
            for p in sorted(s["out"].iterdir()):
                z.writestr(p.name, self.report_html(session_id) if p.name == REPORT_FILE[s["module"]] else p.read_bytes())
            z.writestr("reviewer_notes.csv", notes.read_bytes())
            z.writestr("reviewer_notes.json", json.dumps(rows, indent=2))
        return buffer.getvalue()

    def recent(self) -> list:
        with self.lock:
            out = []
            for sid in reversed(list(self.sessions)):
                v = self.view(sid)
                out.append({k: v[k] for k in ("id", "module", "module_label", "entity", "subtitle", "counts")})
            return out


# ------------------------------------------------------------------ HTTP
class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, port: int = DEFAULT_PORT):
        super().__init__((HOST, port), Handler)
        self.token = secrets.token_urlsafe(32)
        self.workspace = Workspace()

    @property
    def url(self) -> str:
        return f"http://{HOST}:{self.server_address[1]}/"

    def server_close(self) -> None:
        super().server_close()
        workspace = getattr(self, "workspace", None)
        if workspace:
            workspace.close()


def parse_multipart(content_type: str, body: bytes) -> tuple[list, dict]:
    message = email.message_from_bytes(b"Content-Type: " + content_type.encode("latin-1") + b"\r\nMIME-Version: 1.0\r\n\r\n" + body, policy=HTTP)
    if not message.is_multipart():
        raise InputError("the upload could not be read")
    files, fields = [], {}
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        filename = part.get_filename()
        data = part.get_payload(decode=True) or b""
        if filename is not None:
            files.append((filename, data))
        elif name:
            fields[name] = data.decode("utf-8", errors="replace")
    return files, fields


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
                boot = json.dumps({"recent": ws.recent()}).replace("<", "\\u003c")
                page = page.replace("__TOKEN__", self.server.token).replace("__BOOT__", boot)
                return self._send(200, page.encode("utf-8"), CONTENT_TYPES[".html"])
            if path.startswith("/assets/"):
                name = path[len("/assets/"):]
                file = ASSETS / name
                if name != safe_name(name) or not file.is_file() or file.suffix not in (".css", ".js", ".svg"):
                    return self._fail(404, "not found")
                return self._send(200, file.read_bytes(), CONTENT_TYPES[file.suffix])
            match = re.fullmatch(r"/api/report/([A-Za-z0-9_-]+)", path)
            if match:
                return self._send(200, ws.report_html(match[1]), CONTENT_TYPES[".html"], csp="default-src 'none'; style-src 'unsafe-inline'")
            match = re.fullmatch(r"/api/download/([A-Za-z0-9_-]+)\.zip", path)
            if match:
                module = ws.session(match[1])["module"]
                return self._send(200, ws.pack(match[1]), CONTENT_TYPES[".zip"], download=f"closetie_{module}_workpapers.zip")
            return self._fail(404, "not found")
        except InputError as exc:
            return self._fail(404, str(exc))

    def do_POST(self) -> None:
        if not self._local():
            return self._fail(403, "this app only answers on this computer")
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
            if path == "/api/inspect":
                if data.get("paste"):
                    files.append((data.get("name") or "pasted.tsv", str(data["paste"]).encode("utf-8")))
                for f in data.get("files") or []:
                    files.append((f["name"], base64.b64decode(f["content_base64"], validate=True)))
                if files:
                    result = ws.add_files(files, data.get("upload_id") or None, data.get("date_format") or "auto-iso")
                else:
                    result = {"upload_id": data["upload_id"], "files": [ws.describe(data["upload_id"], data["file_id"], data.get("kind"),
                                                                                    data.get("sheet"), data.get("mapping"), data.get("date_format") or "auto-iso")]}
            elif path == "/api/run":
                result = ws.run(data.get("module", ""), data.get("upload_id", ""), data.get("files") or [], data.get("params") or {})
            elif path == "/api/sample":
                wanted = data.get("module")
                modules = (["cleanup", "binder", "clearing"] if wanted in (None, "", "all")
                           else list(MODULES) if wanted == "everything" else [wanted])
                views = [ws.sample(m) for m in modules]
                result = views[0] if len(views) == 1 else {"sessions": views}
            elif path == "/api/statements":
                result = ws.statements(data.get("session_id", ""), data.get("account") or None)
            elif path == "/api/review-state":
                if data.get("item"):
                    result = ws.set_review(data.get("session_id", ""), data["item"], data)
                else:
                    result = ws.view(data.get("session_id", ""))
            elif path == "/api/clear-session":
                ws.clear()
                result = {"cleared": True}
            elif path == "/api/shutdown":
                self._json({"stopped": True})
                self.close_connection = True
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return None
            else:
                return self._fail(404, "not found")
        except InputError as exc:
            return self._fail(400, str(exc))
        except (KeyError, TypeError, ValueError) as exc:
            return self._fail(400, f"that request could not be read ({type(exc).__name__})")
        except Exception as exc:                      # never show a traceback in the browser
            print(f"closetie ui: {type(exc).__name__}: {exc}", file=sys.stderr)
            return self._fail(500, "something went wrong while processing; see the window that started CloseTie")
        return self._json(result)


def serve(port: int = DEFAULT_PORT, open_browser: bool = True) -> int:
    server = None
    for candidate in (range(port, port + 10) if port else [0]):
        try:
            server = Server(candidate)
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
