"""What closetie learns about each vendor from the invoices a person confirmed (C21).

From the text of each confirmed invoice: the IBANs printed on it (checked with the ISO 13616 mod-97 check
digits, so a misread digit is not stored) and the VAT / tax numbers. A later invoice from the same vendor is
then held when:
- it prints an IBAN and none of them is one this vendor used before (BANK_DETAILS_CHANGED: "our bank details
  have changed" is the commonest invoice fraud; a person confirms the change with the vendor by phone);
- it prints tax numbers and none of them is this vendor's (VENDOR_TAX_ID_DIFFERS: the page may belong to
  another company, or the model took the wrong party as the vendor).
A tax number printed on invoices from two or more vendors is the buyer's own (yours) and is not used.
The memory is a JSON file on your computer; nothing is sent anywhere.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import re

LEGAL_SUFFIXES = {
    "llc", "inc", "incorporated", "ltd", "limited", "corp", "corporation", "co",
    "company", "pvt", "plc", "llp", "lp", "gmbh", "pllc",
}
YES = {"y", "yes", "true", "1"}


def vendor_key(name: str) -> str:
    """'Acme, L.L.C.' and 'ACME LLC' and 'Acme Inc.' all become 'acme'."""
    text = name.lower().replace(".", "").replace("&", " and ")
    tokens = re.sub(r"[^a-z0-9]+", " ", text).split()
    while tokens and tokens[-1] in LEGAL_SUFFIXES:
        tokens.pop()
    return " ".join(tokens)

IBAN_RE = re.compile(r"\b([A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]){11,30})\b")
VAT_RE = re.compile(r"\b(AT ?U\d{8}|BE ?[01]\d{9}|DE ?\d{9}|FR ?[0-9A-Z]{2}\d{9}|GB ?\d{9}(?:\d{3})?|NL ?\d{9}B\d{2}|"
                    r"ES ?[0-9A-Z]\d{7}[0-9A-Z]|IT ?\d{11}|IE ?\d{7}[A-Z]{1,2}|LU ?\d{8}|CHE[- ]?\d{3}\.?\d{3}\.?\d{3})\b")


def iban_valid(iban: str) -> bool:
    s = iban.replace(" ", "").upper()
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{11,30}", s):
        return False
    digits = "".join(str(int(c, 36)) for c in s[4:] + s[:4])
    return int(digits) % 97 == 1


def ibans(text: str) -> set[str]:
    out = set()
    for m in IBAN_RE.finditer(str(text).upper()):
        cand = m.group(1).replace(" ", "")
        for end in range(len(cand), 14, -1):          # the regex can run into the next word: try shorter
            if iban_valid(cand[:end]):
                out.add(cand[:end])
                break
    return out


def tax_ids(text: str) -> set[str]:
    return {re.sub(r"[ .\-]", "", m.group(1)) for m in VAT_RE.finditer(str(text).upper())}


def load(path) -> dict:
    p = Path(path)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"vendors": {}}


def save(memory: dict, path) -> None:
    Path(path).write_text(json.dumps(memory, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def learn(memory: dict, vendor: str, text: str, currency: str | None = None) -> None:
    v = memory.setdefault("vendors", {}).setdefault(vendor_key(vendor), {"name": vendor, "ibans": [], "tax_ids": [],
                                                                          "currencies": [], "confirmed": 0})
    v["ibans"] = sorted(set(v["ibans"]) | ibans(text))
    v["tax_ids"] = sorted(set(v["tax_ids"]) | tax_ids(text))
    if currency:
        v["currencies"] = sorted(set(v["currencies"]) | {currency.upper()})
    v["confirmed"] += 1


def _shared(memory: dict) -> set[str]:
    seen: dict[str, int] = {}
    for v in memory.get("vendors", {}).values():
        for t in v.get("tax_ids", []):
            seen[t] = seen.get(t, 0) + 1
    return {t for t, n in seen.items() if n > 1}


def problems(memory: dict, vendor: str, text: str) -> list[tuple[str, str]]:
    """(code, message) for each way this page differs from what the vendor's confirmed invoices showed."""
    v = memory.get("vendors", {}).get(vendor_key(vendor))
    if not v or not text:
        return []
    out = []
    page_ibans = ibans(text)
    if page_ibans and v.get("ibans") and not page_ibans & set(v["ibans"]):
        out.append(("BANK_DETAILS_CHANGED", f"this invoice asks for payment to {', '.join(sorted(page_ibans))}, not to "
                    f"the account {vendor!r} used before ({', '.join(v['ibans'])}): confirm the change with the vendor "
                    "by phone, on a number you already had, before paying"))
    shared = _shared(memory)
    known = set(v.get("tax_ids", [])) - shared
    page_tax = tax_ids(text) - shared
    if known and page_tax and not page_tax & known:
        out.append(("VENDOR_TAX_ID_DIFFERS", f"the tax numbers on this page ({', '.join(sorted(page_tax))}) are not "
                    f"{vendor!r}'s ({', '.join(sorted(known))}): the page may be another company's"))
    return out


# ------------------------------------------------------------------ categories a person confirmed, or the ledger shows
CATEGORY_FIELDS = ("account_code", "account", "sub_category", "class", "tax_code", "is_1099")
MIN_GL_POSTINGS = 3
MAX_AMOUNTS = 24


def _entry(memory: dict, vendor: str) -> dict:
    return memory.setdefault("vendors", {}).setdefault(vendor_key(vendor), {"name": vendor, "ibans": [], "tax_ids": [],
                                                                            "currencies": [], "confirmed": 0})


def approve(memory: dict, vendor: str, *, account: str, account_code: str = "", sub_category: str = "", klass: str = "",
            tax_code: str = "", is_1099: bool = False, amount: str = "") -> dict:
    """Store what a person approved for this vendor. The IBAN and tax-number records are left as they are."""
    if not vendor_key(vendor) or not account.strip():
        raise ValueError("a vendor and an account are needed")
    v = _entry(memory, vendor)
    v["category"] = {"account_code": account_code, "account": account.strip(), "sub_category": sub_category, "class": klass,
                     "tax_code": tax_code, "is_1099": bool(is_1099), "source": "approved"}
    if amount:
        v["amounts"] = (v.get("amounts", []) + [str(amount)])[-MAX_AMOUNTS:]
    return v


def category(memory: dict, vendor: str) -> dict | None:
    return memory.get("vendors", {}).get(vendor_key(vendor), {}).get("category")


def learn_from_gl(memory: dict, rows) -> dict[str, list[str]]:
    """Learn from historical postings. `rows` are dicts with vendor, account and amount (the income or expense side only).

    A vendor is learned after at least three postings that all hit one account. Returns the vendors with more than one
    account: they are not learned. An approval by a person is never overwritten.
    """
    seen: dict[str, list[dict]] = {}
    for r in rows:
        key = vendor_key(r.get("vendor", ""))
        if key and r.get("account"):
            seen.setdefault(key, []).append(r)
    conflicts = {}
    for posts in seen.values():
        vendor, accounts = posts[-1]["vendor"], sorted({p["account"] for p in posts})
        current = category(memory, vendor)
        if current and current.get("source") == "approved":
            continue
        if len(accounts) > 1:
            conflicts[vendor] = accounts
            if current:
                del memory["vendors"][vendor_key(vendor)]["category"]
        elif len(posts) >= MIN_GL_POSTINGS:
            v = _entry(memory, vendor)
            v["category"] = {"account_code": posts[-1].get("account_code", ""), "account": accounts[0], "sub_category": "",
                             "class": "", "tax_code": "", "is_1099": False, "source": "ledger"}
            v["amounts"] = [str(p.get("amount", "")) for p in posts if p.get("amount")][-MAX_AMOUNTS:]
    return conflicts
