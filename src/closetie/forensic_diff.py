"""forensic-diff: what changed between two snapshots of the books, and which patterns in the newer one deserve a second look.

Every test is a fixed rule over the whole population, in exact Decimal arithmetic. Nothing is sampled and nothing is posted.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path

from .accounts import ASSET, COGS, EXPENSE, classify
from .cleanup_audit import RE_JE_REF, RE_RE, ZERO, Raw, _date, _h, _money, _norm_name, fmt, memo_strip, side, table, brief_box
from .findings import BLOCK, INFO, WARN, summarize, write_json
from .money import q, to_money
from .provenance import csv_record, run_timestamp, sha256_bytes
from .tabular import InputError, parse_date, read_csv, write_csv
from .workpaper import FINDING_OUT_FIELDS, finding, finding_rows, head, register, sort_found, tail

REPORT = "forensic_diff_report.html"
INPUT_FILES = ("gl_before.csv", "gl_after.csv", "tb_before.csv", "tb_after.csv")
DIFF_FIELDS = ("change", "txn_id", "snapshot", "date", "account", "name", "memo", "debit", "credit", "in_locked_period")
DELTA_FIELDS = ("account", "account_type", "before", "after", "net_change")
ADDED, DELETED, MODIFIED = "ADDED_TXN", "DELETED_TXN", "MODIFIED_TXN"

SPLIT_WINDOW_DAYS = 7
OUTLIER_MADS = Decimal("3.5")
OUTLIER_MIN_HISTORY = 4
OUTLIER_MIN_DELTA = Decimal("250.00")
ROUND_UNIT = Decimal("100")
ROUND_MIN_COUNT = 4
ROUND_MIN_SHARE = Decimal("0.75")
BENFORD_MIN_POPULATION = 100
CHI_SQUARE_WARN = Decimal("20.090")      # 8 degrees of freedom, p = 0.01
CHI_SQUARE_INFO = Decimal("15.507")      # 8 degrees of freedom, p = 0.05


# ------------------------------------------------------------------ reading
def _load_gl(path: Path) -> dict[str, list[dict]]:
    """Lines grouped by txn_id, in file order."""
    fname = path.name
    txns: dict[str, list[dict]] = defaultdict(list)
    for r in read_csv(path, required=("date", "txn_id", "account", "debit", "credit"), optional=("name", "memo")):
        n = r["_row"]
        if not r["txn_id"] or not r["account"]:
            raise InputError(f"{fname} row {n}: txn_id and account are required")
        txns[r["txn_id"]].append({
            "row": n, "date": _date(r["date"], fname, n, "date"), "account": " ".join(r["account"].split()),
            "name": " ".join(r["name"].split()), "memo": " ".join(r["memo"].split()),
            "debit": _money(r["debit"], fname, n, "debit"), "credit": _money(r["credit"], fname, n, "credit")})
    return dict(txns)


def _load_tb(path: Path) -> dict[str, dict]:
    fname = path.name
    accounts: dict[str, dict] = {}
    for r in read_csv(path, required=("account", "account_type", "debit", "credit")):
        n = r["_row"]
        name = " ".join(r["account"].split())
        if not name:
            raise InputError(f"{fname} row {n}: account is empty")
        a = accounts.setdefault(name, {"type": r["account_type"], "net": ZERO, "debit": ZERO, "credit": ZERO})
        d, c = _money(r["debit"], fname, n, "debit"), _money(r["credit"], fname, n, "credit")
        a["debit"] += d
        a["credit"] += c
        a["net"] += d - c
    return accounts


def _lines(txn: list[dict]) -> Counter:
    return Counter((x["date"], x["account"], x["name"], x["memo"], x["debit"], x["credit"]) for x in txn)


def _total(txn: list[dict]) -> Decimal:
    return sum((x["debit"] for x in txn), ZERO)


def _describe(txn: list[dict]) -> str:
    who = next((x["name"] for x in txn if x["name"]), "no name")
    return f"{min(x['date'] for x in txn).isoformat()}, {who}, {fmt(_total(txn))}"


def _net_by_account(gl: dict) -> Counter:
    out: Counter = Counter()
    for txn in gl.values():
        for x in txn:
            out[x["account"]] += x["debit"] - x["credit"]
    return out


# ------------------------------------------------------------------ before vs after
def compare(before: dict, after: dict, tb_before: dict, tb_after: dict, lock_date: date):
    found, diff_rows = [], []
    for txn_id in sorted(set(before) | set(after)):
        old, new = before.get(txn_id), after.get(txn_id)
        if old and new and _lines(old) == _lines(new):
            continue
        change = ADDED if old is None else DELETED if new is None else MODIFIED
        locked = any(x["date"] <= lock_date for x in (old or []) + (new or []))
        impact = _total(new or old) if change != MODIFIED else (abs(_total(new) - _total(old)) or _total(new))
        if change == ADDED:
            message, severity = f"Added since the earlier snapshot: {_describe(new)}.", INFO
        elif change == DELETED:
            message, severity = f"Removed since the earlier snapshot: {_describe(old)}.", WARN
        else:
            gone, came = _lines(old) - _lines(new), _lines(new) - _lines(old)
            fields = ("date", "account", "name", "memo", "debit", "credit")
            changed = [f for i, f in enumerate(fields) if sorted(str(k[i]) for k in gone.elements()) != sorted(str(k[i]) for k in came.elements())]
            message = (f"Edited since the earlier snapshot ({', '.join(changed) or 'lines'}). "
                       f"Was {_describe(old)}; now {_describe(new)}.")
            severity = WARN
        row = (new or old)[0]["row"]
        found.append(finding(change, severity, message, txn_id, row, impact))
        if locked:
            word = {ADDED: "added to", DELETED: "deleted from", MODIFIED: "edited in"}[change]
            found.append(finding("LOCKED_PERIOD_MUTATION", BLOCK,
                                 f"Transaction {word} the period locked through {lock_date.isoformat()}: {_describe(new or old)}. "
                                 "Restore it or approve a documented reopening.", txn_id, row, impact))
        for label, txn in (("before", old), ("after", new)):
            for x in txn or []:
                diff_rows.append({"change": change, "txn_id": txn_id, "snapshot": label, **{k: x[k] for k in ("date", "account", "name", "memo", "debit", "credit")},
                                  "in_locked_period": "yes" if locked else "no"})

    delta, gl_old, gl_new = [], _net_by_account(before), _net_by_account(after)
    for name in sorted(set(tb_before) | set(tb_after)):
        a, b = tb_before.get(name), tb_after.get(name)
        was, now = (a["net"] if a else ZERO), (b["net"] if b else ZERO)
        kind = (b or a)["type"]
        delta.append({"account": name, "account_type": kind, "before": was, "after": now, "net_change": now - was})
    for d in delta:
        name, change = d["account"], d["net_change"]
        ledger = gl_new.get(name, ZERO) - gl_old.get(name, ZERO)
        if RE_RE.search(name) and (change or ledger):
            txns = sorted({r["txn_id"] for r in diff_rows if r["account"] == name})
            found.append(finding("PRIOR_RE_MUTATION", BLOCK,
                                 f"{name} moved from {side(d['before'])} to {side(d['after'])} between snapshots"
                                 + (f" through {', '.join(txns)}" if txns else " with no ledger entry behind it")
                                 + ". Retained Earnings should not change after a year is closed.", name, None, abs(change or ledger)))
        if change != ledger:
            found.append(finding("TB_DELTA_UNEXPLAINED", WARN,
                                 f"{name}: the trial balance moved by {fmt(change)} but the two ledgers explain {fmt(ledger)}.",
                                 name, None, abs(change - ledger)))
    for label, tb in (("earlier", tb_before), ("later", tb_after)):
        dr, cr = sum((a["debit"] for a in tb.values()), ZERO), sum((a["credit"] for a in tb.values()), ZERO)
        if dr != cr:
            found.append(finding("SNAPSHOT_TB_UNBALANCED", BLOCK, f"The {label} trial balance does not balance: debits {fmt(dr)}, credits {fmt(cr)}.",
                                 label, None, abs(dr - cr)))
    return found, diff_rows, delta


# ------------------------------------------------------------------ patterns in the newer ledger
def vendor_charges(gl: dict, types: dict) -> dict[str, list[dict]]:
    """One charge per bill or expense: what it debited to cost or asset accounts. Journal entries are not vendor charges."""
    out: dict[str, list[dict]] = defaultdict(list)
    for txn_id, txn in gl.items():
        if RE_JE_REF.match(txn_id):
            continue
        amount = sum((x["debit"] for x in txn if classify(x["account"], types.get(x["account"], "")) in (EXPENSE, COGS, ASSET)), ZERO)
        vendor = next((x["name"] for x in txn if x["name"]), "")
        if amount > 0 and vendor:
            out[_norm_name(vendor)].append({"txn_id": txn_id, "date": min(x["date"] for x in txn), "amount": amount, "vendor": vendor, "row": txn[0]["row"]})
    for charges in out.values():
        charges.sort(key=lambda c: (c["date"], c["txn_id"]))
    return dict(out)


def split_structuring(charges: dict, threshold: Decimal) -> list:
    found = []
    for key in sorted(charges):
        small = [c for c in charges[key] if c["amount"] < threshold]
        i = 0
        while i < len(small):
            window = [c for c in small[i:] if (c["date"] - small[i]["date"]).days < SPLIT_WINDOW_DAYS]
            total = sum((c["amount"] for c in window), ZERO)
            if len(window) >= 2 and total >= threshold:
                parts = ", ".join(f"{c['txn_id']} {fmt(c['amount'])}" for c in window)
                found.append(finding("SPLIT_STRUCTURING", WARN,
                                     f"{window[0]['vendor']}: {len(window)} charges within {SPLIT_WINDOW_DAYS} days, each under the {fmt(threshold)} "
                                     f"approval limit, total {fmt(total)} ({parts}). Confirm they are separate purchases.",
                                     window[0]["txn_id"], window[0]["row"], total))
                i += len(window)
            else:
                i += 1
    return found


def median(values: list[Decimal]) -> Decimal:
    ordered = sorted(values)
    mid = len(ordered) // 2
    return ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2


def spend_outliers(charges: dict, changed: set[str]) -> list:
    """Each new or edited charge, and each vendor's latest, against that vendor's earlier charges."""
    found = []
    for key in sorted(charges):
        history = charges[key]
        for i, c in enumerate(history):
            earlier = [h["amount"] for h in history[:i]]
            if len(earlier) < OUTLIER_MIN_HISTORY or not (c["txn_id"] in changed or i == len(history) - 1):
                continue
            mid = median(earlier)
            mad = median([abs(a - mid) for a in earlier])
            if c["amount"] > mid + OUTLIER_MADS * mad and c["amount"] - mid >= OUTLIER_MIN_DELTA:
                found.append(finding("STATISTICAL_SPEND_OUTLIER", WARN,
                                     f"{c['vendor']}: {fmt(c['amount'])} against a median of {fmt(q(mid))} over {len(earlier)} earlier charges "
                                     f"(median absolute deviation {fmt(q(mad))}).", c["txn_id"], c["row"], q(c["amount"] - mid)))
    return found


def round_clusters(charges: dict) -> list:
    found = []
    for key in sorted(charges):
        history = charges[key]
        rounded = [c for c in history if c["amount"] % ROUND_UNIT == 0]
        if len(history) >= ROUND_MIN_COUNT and len(rounded) >= ROUND_MIN_SHARE * len(history):
            total = sum((c["amount"] for c in rounded), ZERO)
            found.append(finding("ROUND_NUMBER_CLUSTER", WARN,
                                 f"{history[0]['vendor']}: {len(rounded)} of {len(history)} charges are exact multiples of 100 "
                                 f"({fmt(total)}). Ask for the invoices behind them.", history[0]["vendor"], None, total))
    return found


def weekend_entries(gl: dict, materiality: Decimal) -> list:
    found = []
    for txn_id in sorted(gl):
        txn = gl[txn_id]
        when, total = min(x["date"] for x in txn), _total(txn)
        if RE_JE_REF.match(txn_id) and when.weekday() >= 5 and total >= materiality:
            found.append(finding("WEEKEND_MANUAL_JE", WARN,
                                 f"Manual journal entry of {fmt(total)} dated {when.strftime('%A')} {when.isoformat()}. Confirm who posted and approved it.",
                                 txn_id, txn[0]["row"], total))
    return found


def benford(gl: dict) -> tuple[list, dict]:
    """First-digit test over one total per transaction. Silent below 100 transactions: small samples prove nothing."""
    digits = Counter()
    for txn in gl.values():
        total = _total(txn)
        if total > 0:
            digits[int(next(ch for ch in format(total, "f") if ch not in "0."))] += 1
    n = sum(digits.values())
    info = {"population": n, "tested": n >= BENFORD_MIN_POPULATION, "chi_square": None}
    if not info["tested"]:
        return [], info
    chi = ZERO
    for d in range(1, 10):
        expected = Decimal(n) * (Decimal(1) + Decimal(1) / Decimal(d)).log10()
        chi += (digits[d] - expected) ** 2 / expected
    info["chi_square"] = chi.quantize(Decimal("0.001"))
    if chi <= CHI_SQUARE_INFO:
        return [], info
    severity = WARN if chi > CHI_SQUARE_WARN else INFO
    return [finding("BENFORD_DEVIATION", severity,
                    f"First digits of {n} transaction totals differ from Benford's Law (chi-square {info['chi_square']}, 8 degrees of freedom). "
                    "Look for fixed fees, price lists or invented amounts.", "population", None, ZERO)], info


# ------------------------------------------------------------------ report
def build_html(company: str, r: dict) -> str:
    c, lock = r["counts"], r["lock_date"]
    moved = [d for d in r["delta"] if d["net_change"]]
    n = r["changes"]
    out = [
        head("Forensic Diff & Anomalies", "CloseTie Workpaper · Snapshot Comparison",
             [("Client", company), ("Locked through", lock.isoformat()), ("Transactions", f"{r['txns_before']} → {r['txns_after']}")]),
        "<h2>1. Executive scorecard</h2>",
        memo_strip([("Blocking Issues", c["block"], "kpi-block" if c["block"] else ""), ("Warnings", c["warn"], "kpi-warn" if c["warn"] else ""),
                    ("Added", n[ADDED]), ("Deleted", n[DELETED]), ("Edited", n[MODIFIED])]),
        brief_box("Review Brief", [
            ("Changes", f"{n[ADDED]} added, {n[DELETED]} deleted and {n[MODIFIED]} edited transaction(s); {len(moved)} account balance(s) moved."),
            ("Locked period", f"{r['locked']} change(s) fall on or before {lock.isoformat()}."),
            ("Population tests", "Run over every transaction in the newer ledger."
             + (f" Benford chi-square {r['benford']['chi_square']}." if r["benford"]["tested"] else
                f" The Benford test needs {BENFORD_MIN_POPULATION} transactions and was not run on {r['benford']['population']}.")),
        ]),
        register("fd", 2, r["found"], c),
        "<h2>3. Trial balance delta</h2>",
    ]
    if moved:
        totals = [sum((d[k] for d in moved), ZERO) for k in ("before", "after", "net_change")]
        out.append('<p class="note">Debits positive, credits negative. Only accounts that moved.</p>' + table(
            [("Account", 0), ("Type", 0), ("Before", 1), ("After", 1), ("Net Change", 1)],
            [[d["account"], d["account_type"], fmt(d["before"]), fmt(d["after"]), fmt(d["net_change"])] for d in moved],
            total_row=["Total", "", fmt(totals[0]), fmt(totals[1]), fmt(totals[2])]))
    else:
        out.append("<p>No account balance moved.</p>")
    out.append("<h2>4. Line-level changes</h2>")
    if r["diff_rows"]:
        out.append(table(
            [("Change", 0), ("Transaction", "c"), ("Snapshot", 0), ("Date", "d"), ("Account", 0), ("Name", 0), ("Memo", 0), ("Debit", 1), ("Credit", 1), ("Locked", 0)],
            [[x["change"].split("_")[0].title(), x["txn_id"], x["snapshot"].title(), x["date"].isoformat(), x["account"], x["name"], x["memo"],
              fmt(x["debit"]) if x["debit"] else "", fmt(x["credit"]) if x["credit"] else "",
              Raw('<span class="bad">Yes</span>') if x["in_locked_period"] == "yes" else "No"] for x in r["diff_rows"]]))
    else:
        out.append("<p>The two ledgers are identical.</p>")
    out.append("<h2>5. Snapshot fingerprints</h2>" + table(
        [("Snapshot file", 0), ("SHA-256", "c")], [[name, digest] for name, digest in r["sha256"].items()]))
    out.append(tail(6, r["inputs"], r["run_at"]))
    return "".join(out)


# ------------------------------------------------------------------ entry point
def run_forensic_diff(in_dir, out_dir, *, company: str, lock_date, approval_threshold="5000", weekend_materiality="500",
                      inputs: list | None = None, fingerprints: dict | None = None) -> dict:
    """fingerprints: SHA-256 of the original files, when `in_dir` holds converted copies of them."""
    src, dst = Path(in_dir), Path(out_dir)
    if not src.is_dir():
        raise InputError(f"--in: not a folder: {src}")
    if not company.strip():
        raise InputError("--company: give the company name")
    try:
        lock = parse_date(lock_date)
    except ValueError as exc:
        raise InputError(f"--lock-date: {exc}") from None
    limits = {}
    for label, raw in (("approval threshold", approval_threshold), ("weekend materiality", weekend_materiality)):
        try:
            limits[label] = to_money(str(raw))
        except ValueError as exc:
            raise InputError(f"{label}: {exc}") from None
        if limits[label] <= 0:
            raise InputError(f"{label}: must be more than zero")

    before, after = _load_gl(src / "gl_before.csv"), _load_gl(src / "gl_after.csv")
    tb_before, tb_after = _load_tb(src / "tb_before.csv"), _load_tb(src / "tb_after.csv")
    found, diff_rows, delta = compare(before, after, tb_before, tb_after, lock)
    types = {name: a["type"] for tb in (tb_before, tb_after) for name, a in tb.items()}
    changed = {r["txn_id"] for r in diff_rows}
    charges = vendor_charges(after, types)
    benford_found, benford_info = benford(after)
    found += (split_structuring(charges, limits["approval threshold"]) + spend_outliers(charges, changed) + round_clusters(charges)
              + weekend_entries(after, limits["weekend materiality"]) + benford_found)
    found = sort_found(found)

    ids = {k: {r["txn_id"] for r in diff_rows if r["change"] == k} for k in (ADDED, DELETED, MODIFIED)}
    r = {"found": found, "counts": summarize(f for f, _ in found), "diff_rows": diff_rows, "delta": delta, "lock_date": lock,
         "changes": {k: len(v) for k, v in ids.items()},
         "locked": len({r["txn_id"] for r in diff_rows if r["in_locked_period"] == "yes"}),
         "txns_before": len(before), "txns_after": len(after), "benford": benford_info,
         "sha256": fingerprints or {n: sha256_bytes((src / n).read_bytes()) for n in INPUT_FILES},
         "inputs": inputs or [csv_record(src / n) for n in INPUT_FILES], "run_at": run_timestamp()}

    write_csv(dst / "forensic_findings.csv", FINDING_OUT_FIELDS, finding_rows(found))
    write_csv(dst / "snapshot_diff.csv", DIFF_FIELDS, diff_rows)
    write_csv(dst / "tb_delta.csv", DELTA_FIELDS, delta)
    (dst / REPORT).write_text(build_html(company, r), encoding="utf-8")
    summary = {
        "company": company, "lock_date": lock.isoformat(), "counts": r["counts"], "changes": r["changes"], "locked_changes": r["locked"],
        "transactions_before": r["txns_before"], "transactions_after": r["txns_after"], "benford": benford_info,
        "approval_threshold": limits["approval threshold"], "weekend_materiality": limits["weekend materiality"],
        "snapshot_sha256": r["sha256"], "inputs": r["inputs"], "run_at_utc": r["run_at"],
    }
    write_json(dst / "summary.json", summary)
    summary["out"] = str(dst)
    return summary
