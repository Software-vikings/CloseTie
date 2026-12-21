# CloseTie

Offline, deterministic month-end close, forensic cleanup, and reconciliation workpapers in Python (standard library only).

## Why Offline & Deterministic

CloseTie reads CSV exports from your accounting system and writes review files. It never opens a network connection.

- No external AI calls and no cloud ledger uploads, so client data stays on the machine. This supports strict confidentiality duties such as IRS Section 7216 and the FTC Safeguards Rule.
- The same input always gives the same output. Money is `Decimal` with half-up rounding, never `float`.
- Every draft adjusting journal entry (AJE) is balanced by invariant: the code refuses to emit an entry whose debits and credits differ.
- Every text cell written to a CSV is escaped against spreadsheet formula injection.
- Nothing is posted anywhere. Each draft is marked "Draft, requires reviewer approval".

## Commands

| Command | What it checks | Files it writes |
|---|---|---|
| `cleanup-audit` | Trial balance equilibrium, Opening Balance Equity, Undeposited Funds aging, suspense accounts, AR and AP tie-out to aging, stale uncleared bank items, entries backdated into a locked period, duplicate transactions, clearing accounts | `findings.csv`, `draft_ajes.csv`, `before_after_tb.csv`, `summary.json`, [`cleanup_audit_pack.html`](examples/output/cleanup_audit/cleanup_audit_pack.html) |
| `close-binder` | Balance sheet accounts against supporting schedules, month over month flux, intercompany tie-out with draft eliminations, consolidated trial balance | `bs_tieout.csv`, `flux_analysis.csv`, `ic_eliminations.csv`, `elimination_jes.csv`, `consolidated_tb.csv`, `findings.csv`, `summary.json`, [`close_binder.html`](examples/output/close_binder/close_binder.html) |
| `clearing-rec` | Stripe or PayPal payouts against bank deposits and the clearing account: payout math, unbooked fees, refunds, disputes and reserves, settlement lag, unexplained clearing balance | `three_way_rec.csv`, `clearing_ajes.csv`, `findings.csv`, `summary.json`, [`clearing_rec_report.html`](examples/output/clearing_rec/clearing_rec_report.html) |

Each command takes `--in` (folder of CSVs), `--out` (folder for results), `--period-end`, and `--strict`. With `--strict` the exit code is 1 when any finding blocks. Exit codes: 0 success, 1 blocking findings under `--strict`, 2 bad input.

## Quick Start

Python 3.10 or newer. No runtime dependencies.

```bash
pip install -e .
```

The bundled data in `examples/input/` is synthetic: invented QuickBooks Online, Xero and Stripe style exports for a fictional group called Northstar, included for demonstration only.

```bash
closetie cleanup-audit --in examples/input/cleanup_audit --period-end 2026-11-30 --lock-date 2026-09-30 --company "Northstar Services LLC" --out out/cleanup_audit
```

```bash
closetie close-binder --in examples/input/close_binder --period-end 2026-11-30 --group "Northstar Holdings" --out out/close_binder
```

```bash
closetie clearing-rec --in examples/input/clearing_rec --processor stripe --period-end 2026-11-30 --out out/clearing_rec
```

Open the `.html` file in each output folder to see the printable report. To run the tests:

```bash
pip install -e ".[dev]" && python -m pytest -q
```

## Accounting Controls Built In

- Draft AJEs list debits before credits.
- A duplicate AP bill gets a reversing entry plus a note that voiding the bill in QuickBooks or Xero keeps the AP sub-ledger tied.
- Reclassing Opening Balance Equity to Retained Earnings is marked as pending partner sign-off.
- Flux lines and missed-accrual flags are gated by materiality (`--materiality-pct`, `--materiality-amt`), so small movements stay quiet.
- No AJE is drafted from a corrupted payout report or from an ambiguous item. Those are flagged for a person to resolve first.
- Ledger rows dated after the period end are ignored and counted in the summary.
- Malformed or ambiguous input stops the run with exit code 2 instead of being guessed.

## Limits

The checks were developed and tested on synthetic data only. Treat every finding as a prompt for review, not as a conclusion.

## License

Copyright (c) 2026 Simran Tanwar. All rights reserved. Provided for portfolio review and non-commercial evaluation only. 
See [LICENSE](LICENSE).
