"""Command-line entry point: `closetie <command> ...`."""
from __future__ import annotations

import argparse
import json
import sys
from decimal import Decimal

from . import __version__
from .tabular import InputError


def _print(summary: dict) -> None:
    def default(o):
        return format(o, "f") if isinstance(o, Decimal) else str(o)

    print(json.dumps(summary, indent=2, sort_keys=True, default=default))


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="closetie", description="Offline month-end close, forensic cleanup and reconciliation workpapers.")
    p.add_argument("--version", action="version", version=f"closetie {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    ca = sub.add_parser("cleanup-audit", help="forensic cleanup and migration audit of four CSV exports (trial balance, ledger, AR and AP aging): findings, draft AJEs, before/after trial balance, printable report")
    ca.add_argument("--in", dest="in_dir", required=True, help="folder with trial_balance.csv, general_ledger.csv, ar_aging.csv, ap_aging.csv")
    ca.add_argument("--period-end", required=True, help="YYYY-MM-DD; ages are counted to this day")
    ca.add_argument("--lock-date", required=True, help="YYYY-MM-DD; books are closed through this day")
    ca.add_argument("--company", required=True)
    ca.add_argument("--strict", action="store_true", help="exit 1 if any blocking finding")
    ca.add_argument("--out", required=True)

    cb = sub.add_parser("close-binder", help="multi-entity close binder: balance sheet tie-out to schedules, flux, intercompany eliminations, consolidated trial balance, printable binder")
    cb.add_argument("--in", dest="in_dir", required=True, help="folder with tb_current.csv, tb_prior.csv, schedules.csv, intercompany.csv")
    cb.add_argument("--period-end", required=True, help="YYYY-MM-DD")
    cb.add_argument("--group", required=True, help="the group or client name printed on the binder")
    cb.add_argument("--materiality-pct", default="15", help="flux: flag moves above this percent AND the amount (default 15)")
    cb.add_argument("--materiality-amt", default="500", help="flux and schedule variances: dollar threshold (default 500)")
    cb.add_argument("--strict", action="store_true", help="exit 1 if any blocking finding")
    cb.add_argument("--out", required=True)

    cr = sub.add_parser("clearing-rec", help="3-way reconciliation of a payment processor (Stripe or PayPal): payouts vs bank deposits vs the clearing account, with draft AJEs")
    cr.add_argument("--in", dest="in_dir", required=True, help="folder with processor_payouts.csv, bank_deposits.csv, clearing_gl.csv")
    cr.add_argument("--processor", required=True, choices=["stripe", "paypal"])
    cr.add_argument("--period-end", required=True, help="YYYY-MM-DD; ages are counted to this day")
    cr.add_argument("--strict", action="store_true", help="exit 1 if any blocking finding")
    cr.add_argument("--out", required=True)

    ui = sub.add_parser("ui", help="open the local browser workspace (127.0.0.1 only, no internet)")
    ui.add_argument("--port", type=int, default=8765)
    ui.add_argument("--no-browser", action="store_true", help="do not open a browser window")
    return p


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        if args.command == "ui":
            from .webapp import serve
            return serve(args.port, open_browser=not args.no_browser)
        if args.command == "cleanup-audit":
            from .cleanup_audit import run_cleanup_audit
            summary = run_cleanup_audit(args.in_dir, args.out, period_end=args.period_end, lock_date=args.lock_date, company=args.company)
        elif args.command == "close-binder":
            from .close_binder import run_close_binder
            summary = run_close_binder(args.in_dir, args.out, period_end=args.period_end, group=args.group,
                                       materiality_pct=args.materiality_pct, materiality_amt=args.materiality_amt)
        elif args.command == "clearing-rec":
            from .clearing_rec import run_clearing_rec
            summary = run_clearing_rec(args.in_dir, args.out, processor=args.processor, period_end=args.period_end)
        else:  # pragma: no cover
            raise AssertionError(args.command)
    except InputError as exc:
        print(f"closetie: {exc}", file=sys.stderr)
        return 2
    _print(summary)
    return 1 if args.strict and summary["counts"]["block"] else 0
