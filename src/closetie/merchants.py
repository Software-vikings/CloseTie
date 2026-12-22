"""Turn a raw bank string into a clean merchant name. The raw string is always kept next to it; this never replaces it."""
from __future__ import annotations

import re

# known merchants, first match wins
_KNOWN = (
    ("Card Payment Received", r"PAYMENT.*THANK ?YOU|THANK ?YOU.*PAYMENT"),
    ("American Express", r"\bAMEX\b|AMERICAN EXPRESS"),
    ("Chase Card", r"CHASE (CARD|CREDIT C(AR)?D)"),
    ("Capital One", r"CAPITAL ONE"),
    ("Citi Card", r"\bCITI ?CARD"),
    ("Discover", r"\bDISCOVER\b"),
    ("Card Services", r"\bCARD SERVICES\b|\bCARDMEMBER SERV"),
    ("ADP", r"\bADP\b"),
    ("Gusto", r"\bGUSTO\b"),
    ("Paychex", r"\bPAYCHEX\b"),
    ("Rippling", r"\bRIPPLING\b"),
    ("Amazon", r"\bAMZN\b|\bAMAZON\b"),
    ("Walmart", r"\bWAL-?MART\b|\bWM SUPERCENTER\b"),
    ("Target", r"\bTARGET\b"),
    ("Costco", r"\bCOSTCO\b"),
    ("Apple Store", r"\bAPPLE STORE\b"),
    ("Microsoft", r"\bMICROSOFT\b|\bMSFT\b"),
    ("Google", r"\bGOOGLE\b"),
    ("Avis", r"\bAVIS\b"),
    ("Hertz", r"\bHERTZ\b"),
    ("Uber", r"\bUBER\b"),
    ("Lyft", r"\bLYFT\b"),
    ("Staples", r"\bSTAPLES\b"),
    ("Comcast", r"\bCOMCAST\b"),
    ("Verizon", r"\bVERIZON\b"),
    ("FedEx", r"\bFEDEX\b"),
    ("Uline", r"\bULINE\b"),
    ("Zoom", r"\bZOOM(\.US)?\b"),
    ("Slack", r"\bSLACK\b"),
    ("Starbucks", r"\bSTARBUCKS\b"),
)
_PREFIX = re.compile(r"^(SQ ?\*|TST ?\*|SP ?\*|PAYPAL ?\*|PP ?\*)\s*")
_NOISE = re.compile(r"\b(POS|DEBIT|CREDIT|PURCHASE|CHECKCARD|CHECK|CHK|RECURRING|PAYMENT|PMT|EPAYMENT|ACH|PPD|CCD|WEB|ID|REF|"
                    r"AUTH|AUTHORIZED|ON|CARD|MOBILE|DEPOSIT|ONLINE|RETURNED|ITEM|NSF)\b")

ISSUERS = ("American Express", "Chase Card", "Capital One", "Citi Card", "Discover", "Card Services")
PAYROLL_PROCESSORS = ("ADP", "Gusto", "Paychex", "Rippling")
MIXED_MERCHANTS = ("Amazon", "Walmart", "Target", "Costco", "Apple Store")


def clean_merchant(raw: str) -> str:
    """The canonical merchant token for a raw bank string, the same every time for the same string."""
    text = " ".join(str(raw or "").upper().split())
    for name, pattern in _KNOWN:
        if re.search(pattern, text):
            return name
    rest = _NOISE.sub(" ", _PREFIX.sub("", text))
    words = [w for w in re.split(r"[^A-Z0-9&']+", rest) if w and not any(c.isdigit() for c in w)]
    return " ".join(w.capitalize() for w in words[:6]) or text
