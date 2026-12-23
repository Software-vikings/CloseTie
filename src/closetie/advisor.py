"""The Entry Advisor: 40 accounting events, what to enter on each screen, and the draft entry with its import files.

A document whose math failed gets no entry. A journal is never offered for Accounts Receivable, Accounts Payable or
sales tax: those are recorded on the invoice, bill or payment screen, so the customer and vendor balances stay right.
"""
from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal
from functools import lru_cache

from . import netsuite, qbo, tally, uk_tax, xero
from .categorizer import KNOWLEDGE, account_for, merchant_rules
from .qbo import Journal, JournalLine
from .tabular import InputError

# accounts that only an invoice, bill or payment may touch: AR, AP, sales tax
SUBLEDGER = ("1100", "2000", "2230")


@lru_cache(maxsize=None)
def events() -> tuple:
    data = json.loads((KNOWLEDGE / "05_accounting_events_playbook_40.json").read_text(encoding="utf-8"))
    return tuple(data if isinstance(data, list) else max((v for v in data.values() if isinstance(v, list)), key=len))


@lru_cache(maxsize=None)
def uk_events() -> tuple:
    return tuple(json.loads((KNOWLEDGE / "04_uk_accounting_events_playbook.json").read_text(encoding="utf-8")))


def event(event_id: str) -> dict:
    for e in events() + uk_events():
        if e["event_id"] == event_id:
            return e
    raise InputError("unknown accounting event")


def search(query: str, jurisdiction: str = "US") -> list[dict]:
    """Events ranked by how many words of the question their title and keywords share."""
    words = {w for w in "".join(c if c.isalnum() else " " for c in query.lower()).split() if len(w) > 2}
    scored = []
    for e in uk_events() if jurisdiction == "UK" else events():
        keys = " ".join(e.get("trigger_keywords") or [e.get("rules", "")]).lower()
        title = (e["title"] + " " + e["domain"]).lower()
        score = sum((3 if w in keys else 0) + (2 if w in title else 0) for w in words)
        if score or not words:
            scored.append((-score, e["event_id"], e))
    return [{"event_id": e["event_id"], "title": e["title"], "domain": e["domain"]} for _, _, e in sorted(scored)]


def _line(code: str, debit=None, credit=None, account: str = "") -> dict:
    known = account_for(code=code)
    return {"code": code, "account": account or (known["name"] if known else code),
            "debit": format(debit, "f") if debit else "", "credit": format(credit, "f") if credit else ""}


def blueprint(event_id: str, *, lines: list | None = None, date: str = "", party: str = "", ref: str = "", memo: str = "",
              record_as: str = "journal") -> dict:
    """The field guide, steps and statement impact of one event, with real amounts when a document supplied them."""
    e = event(event_id)
    if event_id.startswith("UK_"):
        return {"event_id": event_id, "title": e["title"], "domain": e["domain"], "bank_feed_action": "", "record_as": record_as,
                "field_guide": [["Rule", e["rules"]]], "total": None, "steps": None, "impact": None, "mistakes": e["common_mistakes"],
                "journal": [{"code": l["code"], "account": l["account"], "debit": l["amount"] if l["side"] == "Dr" else "",
                             "credit": l["amount"] if l["side"] == "Cr" else ""} for l in e["journal_entry"]],
                "date": "", "party": "", "ref": "", "memo": e["title"]}
    if lines is None:
        journal = [{"code": l["code"], "account": l["account"], "debit": l["amount"] if l["side"] == "Dr" else "",
                    "credit": l["amount"] if l["side"] == "Cr" else ""} for l in e["journal_entry"]]
        balanced = None
    else:
        journal = [l for l in lines if l["debit"] or l["credit"]]
        dr = sum((Decimal(l["debit"]) for l in journal if l["debit"]), Decimal("0"))
        cr = sum((Decimal(l["credit"]) for l in journal if l["credit"]), Decimal("0"))
        if dr != cr:
            raise InputError(f"the entry does not balance: debits {dr} against credits {cr}")
        balanced = format(dr, "f")
    guide = e["field_guide"]
    # the playbook writes its codes as NONE_YET, MATCH and so on
    action = e["bank_feed_action"].replace("NONE_YET", "Nothing yet").replace("_", " ")
    return {"event_id": event_id, "title": e["title"], "domain": e["domain"], "bank_feed_action": action,
            "record_as": record_as,
            "field_guide": [["Date", date or guide.get("date", "")], ["From / To", party or guide.get("from_to", "")],
                            ["Check / Ref #", ref or guide.get("ref_check_no", "")], ["Memo", memo or guide.get("description_memo", "")],
                            ["Category", guide.get("category", "")], ["Bank feed action", action]],
            "journal": journal, "total": balanced, "steps": e["multi_screen_steps"], "impact": e["statement_impact"],
            "mistakes": e["common_mistakes"], "date": date, "party": party, "ref": ref, "memo": memo or e["title"]}


def _uk_bill(party: str, total: Decimal, tax: Decimal, common: dict, number: str) -> dict:
    """A supplier bill under UK rules: input VAT is split out only when the supplier is known to charge reclaimable VAT."""
    rule = uk_tax.merchant_rule(party)
    code, account = (rule["gl_code"], rule["gl_account"]) if rule and rule["action"] != "TRANSFER" else \
        ("6990", "Uncategorized Expense / Ask My Accountant (Must Clear to Zero)")
    treatment = rule["uk_vat_treatment"] if rule else ""
    split = tax and treatment == "STD_20PCT"
    lines = [_line(code, debit=total - tax if split else total, account=account)]
    if split:
        lines.append(_line("2230", debit=tax, account="VAT Control Account (input VAT)"))
    lines.append(_line("2000", credit=total))
    out = blueprint("EVT_007", lines=lines, record_as="bill", memo=f"Bill {number} from {party}", **common)
    notes = [rule["guidance_memo"]] if rule else ["Choose the expense account: no UK merchant rule matches this supplier."]
    if tax and not split:
        notes.append("The VAT on this bill is not set to be reclaimed. Check the VAT invoice and the treatment first.")
    out["notes"] = notes
    out["no_files"] = bool(split)
    return out


def from_document(doc: dict, jurisdiction: str = "US") -> dict | None:
    """The entry for a document that passed its math checks; None for a quarantined one."""
    if doc["quarantined"]:
        return None
    f, kind = doc["fields"], doc["kind"]
    amt = lambda name: Decimal(f.get(name) or "0")
    if kind == "check":
        value, common = amt("amount"), {"date": f.get("date", ""), "ref": f.get("check_number", ""), "memo": f.get("memo", "")}
        if f.get("direction") == "incoming":
            return blueprint("EVT_002", lines=[_line("1050", debit=value), _line("1100", credit=value)], record_as="receipt", **common)
        return blueprint("EVT_008", party=f.get("payee", ""), record_as="payment",
                         lines=[_line("2000", debit=value), _line("1000", credit=value)], **common)
    if kind == "bill":
        total = amt("total")
        tax = amt("tax")
        net = total - tax
        party = f.get("vendor", "") if f.get("direction") == "vendor_bill" else f.get("bill_to", "")
        common = {"date": f.get("invoice_date", ""), "ref": f.get("invoice_number", ""), "party": party}
        if f.get("direction") == "sales_invoice":
            return blueprint("EVT_001", lines=[_line("1100", debit=total), _line("4000", credit=net), _line("2230", credit=tax)],
                             record_as="invoice", memo=f"Invoice {f.get('invoice_number', '')}", **common)
        if jurisdiction == "UK":
            out = _uk_bill(party, total, tax, common, f.get("invoice_number", ""))
            out["due_date"] = f.get("due_date", "")
            return out
        rule = next((r for p, r in merchant_rules() if p.search(party.upper())), None)
        code, account = (rule["gl_code"], rule["gl_account"]) if rule and rule["action"] in ("CATEGORIZE", "REVIEW_RECEIPT") else \
            ("6990", "Uncategorized Expense / Ask My Accountant (Must Clear to Zero)")
        out = blueprint("EVT_007", lines=[_line(code, debit=total, account=account), _line("2000", credit=total)],
                        record_as="bill", memo=f"Bill {f.get('invoice_number', '')} from {party}", **common)
        out["due_date"] = f.get("due_date", "")
        notes = []
        if not rule:
            notes.append("Choose the expense account: no merchant rule matches this vendor.")
        if rule and rule["check_1099"] == "Yes":
            notes.append("Vendor may need a Form 1099-NEC: collect a W-9.")
        if total >= Decimal("2500"):
            notes.append("2,500 or more: if this buys equipment, record it as a fixed asset.")
        out["notes"] = notes
        return out
    if kind == "payroll":
        gross, er, ben = amt("gross_wages"), amt("employer_taxes"), amt("employer_benefits")
        held = amt("withholdings") + amt("deductions")
        lines = [_line("6000", debit=gross), _line("6010", debit=er), _line("6020", debit=ben),
                 _line("2220", credit=held + er + ben), _line("2350", credit=amt("net_pay"))]
        return blueprint("EVT_016", lines=lines, date=f.get("pay_date", ""), memo=f"Payroll {f.get('pay_date', '')}")
    if kind == "loan_statement":
        lines = [_line("2500", debit=amt("principal")), _line("7100", debit=amt("interest")), _line("1000", credit=amt("payment"))]
        return blueprint("EVT_021", lines=lines, date=f.get("payment_date", ""), party=f.get("lender", ""), memo="Loan payment")
    return None      # a bank statement is reconciled, not entered


def bank_line(row: dict, bank_account: str = "Checking Account") -> Journal | None:
    """The entry for one approved bank line: money out debits its account, money in credits it."""
    amount = Decimal(row["amount"])
    if not amount or not row["account"]:
        return None
    value, day = abs(amount), dt.date.fromisoformat(row["date"])
    other, bank = JournalLine(row["account"], name=row.get("vendor", "")), JournalLine(bank_account)
    if amount < 0:
        other.debit, bank.credit = value, value
        lines = [other, bank]
    else:
        bank.debit, other.credit = value, value
        lines = [bank, other]
    return Journal(f"BNK-{day:%y%m%d}-{row['n'] + 1:03d}", day, lines, memo=row.get("description", "")[:200])


def export_files(folder, *, journals: list = (), bills: list = (), vouchers: list = (), bank_rows: list = (), subsidiary: str,
                 date: dt.date | None = None) -> list[str]:
    """Write every import file that applies into `folder`. Returns the reasons for any that were not written."""
    from .tabular import write_csv
    held = []
    subledger = {account_for(code=c)["name"] for c in SUBLEDGER}
    free = [j for j in journals if not subledger & {l.account for l in j.lines}]
    if len(free) < len(list(journals)):
        held.append("No journal file for entries on Accounts Receivable, Accounts Payable or sales tax: record them on the "
                    "invoice, bill or payment screen so the customer or vendor balance stays right.")
    if free:
        qbo.write_journal_csvs(folder / "qbo_journal", free)
        netsuite.write_journal_csv(folder / "netsuite_journal.csv", free, subsidiary=subsidiary)
        codes, banks = {}, False
        for j in free:
            for l in j.lines:
                known = account_for(l.account)
                codes[l.account] = known["xero"].split()[0] if known and known["xero"][:1].isdigit() else ""
                banks |= bool(known and known["type"] == "Bank")
        if banks:
            held.append("No Xero manual journal for entries on a bank account (Xero refuses them): import the bank lines instead.")
        usable = [j for j in free if all(codes[l.account] and (account_for(l.account) or {}).get("type") != "Bank" for l in j.lines)]
        if usable:
            coded = [Journal(j.number, j.date, [JournalLine(codes[l.account], l.debit, l.credit, l.description, l.name, l.klass)
                                                for l in j.lines], j.memo) for j in usable]
            xero.write_manual_journals_csv(folder / "xero_manual_journal", coded)
        if len(usable) < len(free) and not banks:
            held.append("No Xero manual journal for accounts without a Xero code in the chart.")
    if bills:
        qbo.write_bills_csv(folder / "qbo_bills", list(bills))
        netsuite.write_bills_csv(folder / "netsuite_vendor_bills.csv", list(bills), subsidiary=subsidiary)
        coded = [{**b, "account": b["xero_code"]} for b in bills if b.get("xero_code")]
        if coded:
            xero.write_bills_csv(folder / "xero_bills", coded)
    if bank_rows:
        rows = [{"*Date": f"{dt.date.fromisoformat(r['date']):%d %b %Y}", "*Amount": Decimal(r["amount"]), "Payee": r.get("vendor", ""),
                 "Description": r.get("description", ""), "Reference": r.get("account", "")} for r in bank_rows]
        write_csv(folder / "xero_bank_statement.csv", ["*Date", "*Amount", "Payee", "Description", "Reference"], rows)
    if vouchers:
        tally.write_xlsx(folder / "tally_vouchers.xlsx", vouchers)
        (folder / "tally_vouchers.xml").write_text(tally.voucher_xml(vouchers), encoding="utf-8")
    return held


def export_blueprint(folder, bp: dict, *, subsidiary: str) -> list[str]:
    """Import files for one document's entry."""
    if not bp["date"] or bp["total"] is None:
        raise InputError("this entry has no date and amounts to export")
    day = dt.date.fromisoformat(bp["date"])
    lines = [JournalLine(l["account"], Decimal(l["debit"] or "0"), Decimal(l["credit"] or "0"), name=bp["party"]) for l in bp["journal"]]
    journal = Journal(f"{bp['event_id'].replace('EVT_', 'E')}-{day:%y%m%d}", day, lines, memo=bp["memo"][:200])
    kind = {"bill": "Purchase", "invoice": "Sales", "payment": "Payment", "receipt": "Receipt"}.get(bp["record_as"], "Journal")
    bills = []
    if bp["record_as"] == "bill":
        if not bp["party"] or not bp["ref"]:
            raise InputError("a bill needs a vendor and a bill number")
        first = bp["journal"][0]
        known = account_for(code=first["code"])
        bills = [{"invoice_no": bp["ref"], "vendor": bp["party"], "invoice_date": day, "account": first["account"],
                  "due_date": dt.date.fromisoformat(bp["due_date"]) if bp.get("due_date") else None, "description": bp["memo"],
                  "amount": Decimal(bp["total"]), "xero_code": known["xero"].split()[0] if known and known["xero"][:1].isdigit() else ""}]
    return export_files(folder, journals=[journal], bills=bills, subsidiary=subsidiary,
                        vouchers=[{"journal": journal, "type": kind, "ref": bp["ref"],
                                   "instrument": bp["ref"] if bp["record_as"] == "payment" else ""}])
