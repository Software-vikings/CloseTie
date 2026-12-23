from decimal import Decimal

from closetie import categorizer as c, vendor_memory


def line(description, amount, **kw):
    return {"date": "2026-11-02", "description": description, "amount": amount, **kw}


def gl(name, account, memo="", amount="10.00"):
    return {"name": name, "account": account, "memo": memo, "debit": amount, "credit": "", "account_type": "Expense"}


def one(description, amount="-10.00", memory=None, history=(), items=(), **kw):
    return c.categorize([line(description, amount, **kw)], {} if memory is None else memory, list(history), list(items))["rows"][0]


def test_knowledge_is_complete():
    assert len(c.mcc_map()) == 166 and len(c.merchant_rules()) == 172


def test_ledger_teaches_after_three_consistent_postings_only():
    memory = {}
    two = [gl("Acme Widgets", "Office Supplies")] * 2
    assert one("ACME WIDGETS", memory=memory, history=two)["tier"] != "CLIENT_HISTORY"
    assert one("ACME WIDGETS", memory=memory, history=two + two[:1])["tier"] == "CLIENT_HISTORY"
    mixed = [gl("Acme Widgets", "Office Supplies")] * 3 + [gl("Acme Widgets", "Utilities")]
    result = c.categorize([line("ACME WIDGETS", "-10.00")], memory, mixed)
    assert result["conflicts"] and result["rows"][0]["tier"] != "CLIENT_HISTORY"
    assert "VENDOR_CATEGORY_DRIFT" in result["rows"][0]["flags"]


def test_an_approval_wins_over_the_ledger_and_keeps_bank_details():
    memory = {}
    vendor_memory.learn(memory, "Acme Widgets", "IBAN GB82 WEST 1234 5698 7654 32", "GBP")
    vendor_memory.approve(memory, "Acme Widgets", account="Utilities")
    vendor_memory.learn_from_gl(memory, [{"vendor": "Acme Widgets", "account": "Office Supplies"}] * 3)
    entry = memory["vendors"][next(iter(memory["vendors"]))]
    assert entry["category"]["account"] == "Utilities" and entry["ibans"]
    assert one("ACME WIDGETS", memory=memory)["account"] == "Utilities"


def test_structure_beats_history():
    memory = {}
    vendor_memory.approve(memory, "American Express", account="Office Supplies")
    row = one("AMEX EPAYMENT ACH PMT", "-4820.55", memory=memory)
    assert row["action"] == "TRANSFER" and row["account"] != "Office Supplies"


def test_category_code_is_used_when_no_rule_matches():
    code = next(k for k, v in c.mcc_map().items() if v["bank_feed_action"] == "CATEGORIZE")
    row = one("ZZQX 991", mcc=code)
    assert row["tier"] == "MCC" and row["account_code"] == c.mcc_map()[code]["gl_code"]


def test_unknown_payee_is_not_guessed_and_money_in_is_reviewed():
    row = one("ZZQX HOLDINGS")
    assert row["status"] == "NEEDS_HUMAN_REVIEW" and row["account"] == "" and row["action"] == "REVIEW_RECEIPT"
    assert one("STAPLES 00417", "25.00")["status"] == "NEEDS_HUMAN_REVIEW"


def test_similarity_needs_a_clear_winner():
    history = [gl("Harbor Crane Hire", "Equipment Rental", "crane hire"), gl("Unit", "Utilities", "water")]
    clear = c.Scorer(c.history_rows(history))
    assert clear.top("Harbor Crane Hire crane hire")[0][0] == "Equipment Rental"
    assert clear.top("CHECK 2214") == []


def test_lump_sums_unique_and_ambiguous():
    item = lambda n, amount, kind="AR": {"item_type": kind, "doc_id": n, "party": "p", "date": "2026-10-01", "amount": amount}
    found = c.match_open_items(Decimal("30.00"), [item("A", "10.00"), item("B", "20.00"), item("C", "99.00")])
    assert found["status"] == "UNIQUE_MULTI_MATCH"
    found = c.match_open_items(Decimal("30.00"), [item("A", "10.00"), item("B", "20.00"), item("C", "30.00")])
    assert found["status"] == "AMBIGUOUS_MULTI_MATCH"
    assert c.match_open_items(Decimal("-30.00"), [item("A", "30.00")]) is None
    assert one("LOCKBOX", "30.01", items=[item("A", "30.00")])["tier"] != "OPEN_ITEMS"


def test_equipment_over_2500_is_held():
    assert "CAPEX_REVIEW_2500" not in one("BEST BUY 00417", "-2499.99")["flags"]
    row = one("BEST BUY 00417", "-2500.00")
    assert "CAPEX_REVIEW_2500" in row["flags"] and row["status"] == "NEEDS_HUMAN_REVIEW"
