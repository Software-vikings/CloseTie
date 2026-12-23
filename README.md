<p align="center"><img src="docs/assets/hero-banner.svg" alt="CloseTie: offline, deterministic accounting close and forensic cleanup" width="100%"></p>

<p align="center"><img src="docs/assets/pills.svg" alt="Python 3.10+, zero dependencies, 304 tests passing, 100% offline, proprietary license"></p>

# CloseTie

A full-cycle, deterministic accounting intelligence workbench.

**[Launch Live Offline Web App (No Install, Airplane Mode Safe)](https://software-vikings.github.io/CloseTie/app/index.html)**

Offline, deterministic month-end close, forensic cleanup, reconciliation and tax review workpapers in Python (standard library only). Drop in your CSV or Excel exports, review what is broken, and download a workpaper pack for sign-off.

![Forensic Cleanup Audit: summary cards, exception register, draft journal entries and trial balance before and after](docs/assets/screen-cleanup-audit.png)

*All screens show the bundled, fictional Northstar sample data.*

## Preview Sample CPA Workpapers (No Install)

Open real CloseTie output in your browser:

- [Forensic Cleanup Audit](https://software-vikings.github.io/CloseTie/demo/cleanup_audit_pack.html)
- [Month-End Close Binder](https://software-vikings.github.io/CloseTie/demo/close_binder.html)
- [3-Way Clearing Reconciliation](https://software-vikings.github.io/CloseTie/demo/clearing_rec_report.html)
- [Bank Feed & AI-Blunder Audit](https://software-vikings.github.io/CloseTie/demo/bank_audit_report.html)
- [Forensic Diff & Anomalies](https://software-vikings.github.io/CloseTie/demo/forensic_diff_report.html)
- [US Tax & Nexus (2026)](https://software-vikings.github.io/CloseTie/demo/us_tax_report.html)
- [UK Tax 2026/27](https://software-vikings.github.io/CloseTie/demo/uk_tax_report.html)

## Live Offline Web App

**[Launch Live Offline Web App (No Install, Airplane Mode Safe)](https://software-vikings.github.io/CloseTie/app/index.html)**

The whole workbench runs inside your browser. Open it once, and after that it works in airplane mode. Files are read on your device and are never uploaded.

- **US 2026 and UK 2026/27 tax reviews:** state economic nexus, SaaS sales and use tax, 1099-NEC, Schedule M-1; VAT boxes, Corporation Tax, director's loans, payroll and CIS.
- **Categorizer review queue:** suggested accounts for bank lines from client history, 166 merchant category codes and US and UK merchant rules. It remembers the vendors you approve, per client.
- **Document reader and entry advisor:** reads checks, bills, payroll summaries and statements, including PDFs and photos, and shows what to enter, from 48 playbooks.
- **Exports:** files for QuickBooks, Xero, NetSuite and Tally.
- **Statements:** Profit & Loss beside Balance Sheet, indirect cash flow and 20 ratios.

## Why Deterministic Controls Matter Alongside AI Agents

AI agents such as ChatGPT Skydive can operate accounting software and do bookkeeping tasks. Controls are how a Controller checks what was done, whether a person or an agent did it.

| Question a reviewer asks | AI agent (for example ChatGPT Skydive) | Deterministic controls (CloseTie) |
|---|---|---|
| What is it for? | Doing the work: reading documents, entering and coding transactions | Checking the work before close |
| Same input, same answer? | Model output can differ between runs | Yes: fixed rules, identical figures |
| Why was this flagged or suggested? | An explanation written by the model | A named rule, the ledger rows and the amounts |
| Two sets of invoices fit one deposit | Uses judgment | Lists every combination and leaves the choice to a person |
| Did anything change in a locked period? | Depends on what it was asked to look at | Compares every transaction in both snapshots |
| Where does the data go? | To the AI provider | Stays on your computer |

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

The bundled data in `examples/input/` shows QuickBooks Online, Xero and Stripe style exports for a fictional group called Northstar, included for demonstration.

```bash
closetie cleanup-audit --in examples/input/cleanup_audit --period-end 2026-11-30 --lock-date 2026-09-30 --company "Northstar Services LLC" --out out/cleanup_audit
```

```bash
closetie close-binder --in examples/input/close_binder --period-end 2026-11-30 --group "Northstar Holdings" --out out/close_binder
```

```bash
closetie clearing-rec --in examples/input/clearing_rec --processor stripe --period-end 2026-11-30 --out out/clearing_rec
```

```bash
closetie bank-audit --in examples/input/bank_audit --company "Northstar Services LLC" --owner "Jordan Avery" --out out/bank_audit
```

```bash
closetie forensic-diff --in examples/input/forensic_diff --company "Northstar Services LLC" --lock-date 2026-09-30 --out out/forensic_diff
```

```bash
closetie us-tax --in examples/input/us_tax --company "Northstar Services LLC" --as-of 2026-12-15 --out out/us_tax
```

```bash
closetie uk-tax --in examples/input/uk_tax --company "Northstar UK Ltd" --as-of 2026-11-30 --out out/uk_tax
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

**Bank Feed & AI-Blunder Audit:** miscoding, unsplit payroll, bounced deposits and lump-sum matches.

![Bank feed audit with exception register and lump-sum match candidates](docs/assets/screen-bank-audit.png)

| US Tax & Nexus (2026) | UK Tax 2026/27 |
|---|---|
| ![US tax review with nexus, 1099 and Schedule M-1 findings](docs/assets/screen-us-tax.png) | ![UK tax review with VAT, Corporation Tax and director's loan findings](docs/assets/screen-uk-tax.png) |

**Forensic Diff & Anomalies:** what changed between two snapshots of the books.

![Forensic diff with locked-period changes and accounts that moved](docs/assets/screen-forensic-diff.png)

**Financial Statements (Split View):** Profit & Loss beside Balance Sheet with a Net Income cross-tie. Click any account to see its ledger lines.

![Profit and Loss beside Balance Sheet with a net income cross-tie](docs/assets/screen-split-statements.png)

## Commands

| Command | What it checks | Files it writes |
|---|---|---|
| `ui` | Opens the browser workspace for every check and tool (`--port`, `--no-browser`) | Downloads a `.zip` workpaper pack |
| `us-tax` | 2026 state economic nexus, SaaS sales and use tax, 1099-NEC, Schedule M-1, payroll caps, mileage (`--as-of`) | `findings.csv`, schedules as CSV, `us_tax_report.html` |
| `uk-tax` | UK 2026/27 VAT, Corporation Tax, director's loans, staff benefits, payroll, CIS, Making Tax Digital (`--as-of`) | `findings.csv`, schedules as CSV, `uk_tax_report.html` |
| `cleanup-audit` | Trial balance equilibrium, Opening Balance Equity, Undeposited Funds aging, suspense accounts, AR and AP tie-out to aging, stale uncleared bank items, entries backdated into a locked period, duplicate transactions, clearing accounts | `findings.csv`, `draft_ajes.csv`, `before_after_tb.csv`, `summary.json`, [`cleanup_audit_pack.html`](examples/output/cleanup_audit/cleanup_audit_pack.html) |
| `close-binder` | Balance sheet accounts against supporting schedules, month over month flux, intercompany tie-out with draft eliminations, consolidated trial balance | `bs_tieout.csv`, `flux_analysis.csv`, `ic_eliminations.csv`, `elimination_jes.csv`, `consolidated_tb.csv`, `findings.csv`, `summary.json`, [`close_binder.html`](examples/output/close_binder/close_binder.html) |
| `clearing-rec` | Stripe or PayPal payouts against bank deposits and the clearing account: payout math, unbooked fees, refunds, disputes and reserves, settlement lag, unexplained clearing balance | `three_way_rec.csv`, `clearing_ajes.csv`, `findings.csv`, `summary.json`, [`clearing_rec_report.html`](examples/output/clearing_rec/clearing_rec_report.html) |
| `bank-audit` | Card payments booked as expense, unsplit payroll, vendor category drift, blank payees, mixed-goods purchases, owner money in the P&L, direction mismatches, inverted card signs, bounced deposits, uncategorized postings, exact multi-invoice and multi-bill matching | `findings.csv`, `categorization_suggestions.csv`, `multi_matches.csv`, `summary.json`, [`bank_audit_report.html`](examples/output/bank_audit/bank_audit_report.html) |
| `forensic-diff` | Added, deleted and edited transactions, locked-period and Retained Earnings changes, split charges under an approval limit, Median + MAD outliers, round-number clusters, weekend journal entries, Benford first digits | `snapshot_diff.csv`, `tb_delta.csv`, `forensic_findings.csv`, `summary.json`, [`forensic_diff_report.html`](examples/output/forensic_diff/forensic_diff_report.html) |

Also checked: ledger transactions that do not balance, entries posted straight to AR or AP when the aging fails to tie, possible duplicates days apart, the accounting equation per entity and consolidated, account names that drift between entities, mid-year Retained Earnings movement, and two equally likely bank or ledger matches (never picked for you). The binder also writes `accounting_equation.csv`. Every finding carries a short How to fix checklist, and every report ends with the input files' SHA-256 fingerprints and run time.

Every check takes `--in` (folder of CSVs), `--out` (folder for results) and `--strict`. The cleanup, binder and clearing checks also take `--period-end`; `forensic-diff` takes `--lock-date`. With `--strict` the exit code is 1 when any finding blocks. Exit codes: 0 success, 1 blocking findings under `--strict`, 2 bad input.

## Accounting Controls & Scope

**Why these rules**

- **Exact `Decimal` math.** Binary floating point cannot hold cents exactly. Money is `Decimal` with half-up rounding, never `float`.
- **No auto-plug.** A difference is reported, never forced to balance. A plug hides the error that has to be found.
- **No posting without sign-off.** Entries are drafts, and nothing is written to any accounting system.
- **Client data stays local.** No cloud upload, no AI call, no telemetry. Vendors you approve are remembered on your own device (`closetie ui` keeps them in `~/.closetie/`). This supports strict confidentiality duties such as IRS Section 7216 and the FTC Safeguards Rule.

**What is built in**

- Every draft entry is balanced by invariant: the code refuses to emit one whose debits and credits differ. Debits are listed before credits.
- A duplicate AP bill gets a reversing entry plus a note that voiding the bill in QuickBooks or Xero keeps the AP sub-ledger tied.
- Reclassing Opening Balance Equity to Retained Earnings is marked as pending partner sign-off.
- Flux lines and missed-accrual flags are gated by materiality (`--materiality-pct`, `--materiality-amt`), so small movements stay quiet.
- Ambiguous items are never drafted or picked: a person resolves them first.
- An account is suggested only from an explicit rule or from at least three consistent earlier postings.
- Malformed or ambiguous input stops the run with exit code 2.
- The same input gives the same figures. Text cells written to CSV are escaped against spreadsheet formula injection.
- CloseTie opens no outbound network connection (`closetie ui` only listens on your own computer).

**Scope**

- CloseTie works from CSV and Excel exports. It reviews the books kept in QuickBooks, Xero or another system and does not replace or connect to them.
- On the command line, dates are `YYYY-MM-DD` or US `MM/DD/YYYY`. The browser app also reads `DD/MM/YYYY` and asks when a date is ambiguous.
- The forensic comparison covers date, account, name, memo, debit and credit for each transaction.
- Reports are review workpapers with a sign-off table for people; they are not an audit opinion.

## License

Copyright (c) 2026 Simran Tanwar. All rights reserved. Provided for portfolio review and non-commercial evaluation only. 
See [LICENSE](LICENSE).

The offline web app in `docs/app/` includes Pyodide (Mozilla Public License 2.0), PDF.js and Tesseract.js (Apache License 2.0), shipped unchanged with their own licence files.
