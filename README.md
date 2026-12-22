<p align="center"><img src="docs/assets/hero-banner.svg" alt="CloseTie: offline, deterministic accounting close and forensic cleanup" width="100%"></p>

<p align="center"><img src="docs/assets/pills.svg" alt="Python 3.10+, zero dependencies, 142 tests passing, 100% offline, proprietary license"></p>

# CloseTie

Offline, deterministic month-end close, forensic cleanup, and reconciliation workpapers in Python (standard library only). Drop in your CSV or Excel exports, review what is broken, and download a workpaper pack for sign-off.

![Forensic Cleanup Audit: summary cards, exception register, draft journal entries and trial balance before and after](docs/assets/screen-cleanup-audit.png)

*All screens show the bundled, fictional Northstar sample data.*

## How It Works

![Offline pipeline: exports, Decimal engine, local audit screen, workpaper pack](docs/assets/pipeline-flow.svg)

## Non-Technical Quick Start (Double-Click, No Terminal)

1. Install Python 3.10 or newer from python.org/downloads (once).
2. On GitHub press **Code**, then **Download ZIP**, and unzip it.
3. Double-click **Start CloseTie.command** (Mac) or **Start CloseTie.bat** (Windows). Your browser opens CloseTie.
4. Press **Try Sample Pack** to see it work on fictional companies, or drag your own `.csv` or `.xlsx` exports onto the page. Check the column matches, fill in the dates, press **Run check**.
5. Press **Download Pack (.zip)** to keep the report, CSVs and your reviewer notes. Press **Quit Server** when done: uploaded files are deleted.

The first time, a Mac may refuse to open a downloaded file. Open **System Settings**, **Privacy & Security**, and press **Open Anyway**. Windows may show a blue notice: press **More info**, then **Run anyway**.

The page is served only to your own computer (`127.0.0.1`), so it works in airplane mode.

What your files need:

- A trial balance needs an **account type** column (Bank, Accounts Receivable, Equity and so on). The QuickBooks trial balance export has none, so add one.
- A ledger needs separate **debit** and **credit** columns and a transaction number.
- If a date such as `04/05/2026` could be read two ways, CloseTie stops and asks you to pick the date format.


## Command Line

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


## Platform Tour

**Home workbench:** drop files, paste cells or load the sample companies.

![Home workbench with drop area and workflow list](docs/assets/screen-home.png)

**Audit Inspector:** each finding with its draft entry, the math, and a fix checklist for QuickBooks Online or Xero.

![Audit Inspector with draft entry, reconciliation math and checklist](docs/assets/screen-inspector.png)

| Month-End Close Binder | 3-Way Clearing Reconciliation |
|---|---|
| ![Close binder with schedules, flux and intercompany findings](docs/assets/screen-close-binder.png) | ![Stripe clearing reconciliation with unexplained residual](docs/assets/screen-clearing-rec.png) |

## Commands

| Command | What it checks | Files it writes |
|---|---|---|
| `ui` | Opens the browser workspace for the three checks below (`--port`, `--no-browser`) | Downloads a `.zip` workpaper pack |
| `cleanup-audit` | Trial balance equilibrium, Opening Balance Equity, Undeposited Funds aging, suspense accounts, AR and AP tie-out to aging, stale uncleared bank items, entries backdated into a locked period, duplicate transactions, clearing accounts | `findings.csv`, `draft_ajes.csv`, `before_after_tb.csv`, `summary.json`, [`cleanup_audit_pack.html`](examples/output/cleanup_audit/cleanup_audit_pack.html) |
| `close-binder` | Balance sheet accounts against supporting schedules, month over month flux, intercompany tie-out with draft eliminations, consolidated trial balance | `bs_tieout.csv`, `flux_analysis.csv`, `ic_eliminations.csv`, `elimination_jes.csv`, `consolidated_tb.csv`, `findings.csv`, `summary.json`, [`close_binder.html`](examples/output/close_binder/close_binder.html) |
| `clearing-rec` | Stripe or PayPal payouts against bank deposits and the clearing account: payout math, unbooked fees, refunds, disputes and reserves, settlement lag, unexplained clearing balance | `three_way_rec.csv`, `clearing_ajes.csv`, `findings.csv`, `summary.json`, [`clearing_rec_report.html`](examples/output/clearing_rec/clearing_rec_report.html) |

Also checked: ledger transactions that do not balance, entries posted straight to AR or AP when the aging fails to tie, possible duplicates days apart, the accounting equation per entity and consolidated, account names that drift between entities, mid-year Retained Earnings movement, and two equally likely bank or ledger matches (never picked for you). The binder also writes `accounting_equation.csv`. Every finding carries a short How to fix checklist, and every report ends with the input files' SHA-256 fingerprints and run time.

The last three commands take `--in` (folder of CSVs), `--out` (folder for results), `--period-end`, and `--strict`. With `--strict` the exit code is 1 when any finding blocks. Exit codes: 0 success, 1 blocking findings under `--strict`, 2 bad input.

## Accounting Controls & Non-Goals

**Why these rules**

- **Exact `Decimal` math.** Binary floating point cannot hold cents exactly. Money is `Decimal` with half-up rounding, never `float`.
- **No auto-plug.** An out-of-balance trial balance is reported, never forced to balance. A plug hides the error that has to be found.
- **No posting without sign-off.** Entries are drafts, and nothing is written to any accounting system.
- **Client data stays local.** No cloud upload, no AI call, no telemetry. This supports strict confidentiality duties such as IRS Section 7216 and the FTC Safeguards Rule.

**What is built in**

- Draft AJEs list debits before credits.
- A duplicate AP bill gets a reversing entry plus a note that voiding the bill in QuickBooks or Xero keeps the AP sub-ledger tied.
- Reclassing Opening Balance Equity to Retained Earnings is marked as pending partner sign-off.
- Flux lines and missed-accrual flags are gated by materiality (`--materiality-pct`, `--materiality-amt`), so small movements stay quiet.
- No AJE is drafted from a corrupted payout report or from an ambiguous item. Those are flagged for a person to resolve first.
- Ledger rows dated after the period end are ignored and counted in the summary.
- Malformed or ambiguous input stops the run with exit code 2 instead of being guessed.
- Every draft entry is balanced by invariant: the code refuses to emit one whose debits and credits differ.
- The same input gives the same figures. Every text cell written to a CSV is escaped against spreadsheet formula injection.
- CloseTie opens no outbound network connection (`closetie ui` only listens on your own computer).

**Non-goals**

- It is not a bookkeeping system and does not connect to QuickBooks, Xero, Stripe, PayPal or a bank.
- It does not decide ambiguous dates, tied matches or suspense accounts. A person does.
- It does not give an audit opinion. The pack has a sign-off table for people to sign; it is not digitally signed.

## Limits

The checks were developed and tested on synthetic data only. The importer has not been tried on real QuickBooks, Xero, Stripe or PayPal export files, and the double-click launchers have not been tried on a real Mac or Windows computer. On the command line a slash date is still read as US `MM/DD/YYYY`; the browser app asks instead. Treat every finding as a prompt for review, not as a conclusion.

## License

Copyright (c) 2026 Simran Tanwar. All rights reserved. Provided for portfolio review and non-commercial evaluation only. 
See [LICENSE](LICENSE).
