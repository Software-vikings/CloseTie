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

    ba = sub.add_parser("bank-audit", help="bank feed and AI-blunder audit: clean merchants, suggest accounts, ten misclassification checks, exact lump-sum matching")
    ba.add_argument("--in", dest="in_dir", required=True, help="folder with bank_feed.csv, posted_gl.csv and optionally open_ar_ap.csv, vendor_rules.csv")
    ba.add_argument("--company", required=True)
    ba.add_argument("--owner", action="append", default=[], help="an owner's name, to catch owner money in the P&L (repeat for more)")
    ba.add_argument("--mixed-threshold", default="250", help="receipt review above this amount at mixed-goods merchants (default 250)")
    ba.add_argument("--strict", action="store_true", help="exit 1 if any blocking finding")
    ba.add_argument("--out", required=True)

    fd = sub.add_parser("forensic-diff", help="compare two snapshots of the books and scan the newer one for anomaly patterns")
    fd.add_argument("--in", dest="in_dir", required=True, help="folder with gl_before.csv, gl_after.csv, tb_before.csv, tb_after.csv")
    fd.add_argument("--company", required=True)
    fd.add_argument("--lock-date", required=True, help="books are locked through this date (YYYY-MM-DD)")
    fd.add_argument("--approval-threshold", default="5000", help="purchase approval limit for the split-charge test (default 5000)")
    fd.add_argument("--weekend-materiality", default="500", help="smallest weekend journal entry to report (default 500)")
    fd.add_argument("--strict", action="store_true", help="exit 1 if any blocking finding")
    fd.add_argument("--out", required=True)

    tax = sub.add_parser("us-tax", help="2026 US tax review: state economic nexus, SaaS sales and use tax, 1099-NEC, Schedule M-1, payroll caps, mileage")
    tax.add_argument("--in", dest="in_dir", required=True, help="folder with any of tax_sales.csv, tax_vendor_payments.csv, tax_expenses.csv, tax_purchases.csv, tax_payroll.csv, tax_mileage.csv")
    tax.add_argument("--company", required=True)
    tax.add_argument("--as-of", required=True, help="YYYY-MM-DD; sales are counted up to this day")
    tax.add_argument("--strict", action="store_true", help="exit 1 if any blocking finding")
    tax.add_argument("--out", required=True)

    uk = sub.add_parser("uk-tax", help="UK 2026/27 tax review: VAT boxes, Corporation Tax, director's loans, staff benefits, payroll, CIS, MTD")
    uk.add_argument("--in", dest="in_dir", required=True, help="folder with any of uk_sales.csv, uk_purchases.csv, uk_ct.csv, uk_dla.csv, uk_staff.csv, uk_payroll.csv, uk_mtd.csv, plus uk_company.csv")
    uk.add_argument("--company", required=True)
    uk.add_argument("--as-of", required=True, help="YYYY-MM-DD")
    uk.add_argument("--strict", action="store_true", help="exit 1 if any blocking finding")
    uk.add_argument("--out", required=True)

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
        elif args.command == "bank-audit":
            from .bank_audit import run_bank_audit
            summary = run_bank_audit(args.in_dir, args.out, company=args.company, owners=args.owner, mixed_threshold=args.mixed_threshold)
        elif args.command == "forensic-diff":
            from .forensic_diff import run_forensic_diff
            summary = run_forensic_diff(args.in_dir, args.out, company=args.company, lock_date=args.lock_date,
                                        approval_threshold=args.approval_threshold, weekend_materiality=args.weekend_materiality)
        elif args.command == "us-tax":
            from .us_tax import run_us_tax
            summary = run_us_tax(args.in_dir, args.out, company=args.company, as_of=args.as_of)
        elif args.command == "uk-tax":
            from .uk_tax import run_uk_tax
            summary = run_uk_tax(args.in_dir, args.out, company=args.company, as_of=args.as_of)
        else:  # pragma: no cover
            raise AssertionError(args.command)
    except InputError as exc:
        print(f"closetie: {exc}", file=sys.stderr)
        return 2
    _print(summary)
    return 1 if args.strict and summary["counts"]["block"] else 0
