"""runtime.held_quantities and the gated revision held_quantity_text: the
operator's held quantities never reach a published file. The private book
here is a synthetic sqlite file; every symbol and number is invented."""
import json
import sqlite3
from pathlib import Path

import pytest

from runtime import cutover_activation as ca
from runtime import held_quantity_cutover as hc
from runtime import held_quantities as hq
from runtime.admission_policy import admit_with_quarantine
from runtime.feedback_diet import load_read_model
from runtime.host_feedback import write_feedback
from runtime.run_host_cycle import validate_input
from runtime.test_run_host_cycle import full_cycle_input

AFTER = "2026-11-02T15:00:00Z"
LEAK = ("What premium is available against the existing 1,234-share "
        "position?")


@pytest.fixture
def book(tmp_path, monkeypatch):
    root = tmp_path / "private"
    root.mkdir()
    connection = sqlite3.connect(root / hq.BOOK_NAME)
    connection.execute("CREATE TABLE position_snapshots (symbol, underlying, "
                       "asset_category, position, report_date)")
    connection.executemany(
        "INSERT INTO position_snapshots VALUES (?, ?, ?, ?, ?)",
        [("QRS", "QRS", "STK", 1234, "20261028"),
         ("QRS", "QRS", "STK", 860, "20260901"),
         ("QRS 270115C00050000", "QRS", "OPT", -103, "20261028")])
    connection.execute("CREATE TABLE stock_lots (symbol, qty_open, remaining)")
    connection.execute("INSERT INTO stock_lots VALUES ('QRS', 412, 0)")
    connection.execute("CREATE TABLE cash_balances (currency, ending_cash)")
    connection.execute("INSERT INTO cash_balances VALUES ('USD', 104729.37)")
    connection.commit()
    connection.close()
    monkeypatch.setenv(hq.PRIVATE_ROOT_ENV, str(root))
    return hq.load_held()


@pytest.mark.parametrize("text", [
    LEAK,
    "QRS covered calls on 1,230 shares",          # rounding, symbol named
    "QRS: shares: 860",                           # historical, before form
    "the 412-share QRS lot",                       # a lot
    "short 103 QRS contracts",                     # option count
    "We hold 107 QRS shares",                      # any number, held words
    "the operator's 3,000 shares",
])
def test_held_quantities_are_replaced(book, text):
    redacted, count = hq.redact_text(text, book)
    assert count == 1 and hq.PLACEHOLDER in redacted
    assert not any(ch.isdigit() for ch in redacted.split(hq.PLACEHOLDER)[0][-3:])


@pytest.mark.parametrize("text", [
    "QRS repurchased 10 million shares in the quarter.",
    "A warrant covers up to 1,693,745 QRS shares at $200.93.",
    "QRS diluted shares: 7,465 million",
    "CLOSE 2026-11-20 40 PUT / SELL TO OPEN 2026-12-18 35 PUT",
    "QRS JAN 27 150 Call",
    "ABC issued 1,230 shares",                     # not held, not exact
])
def test_company_figures_and_strikes_stay(book, text):
    assert hq.redact_text(text, book) == (text, 0)


@pytest.mark.parametrize("text", [
    "Net liquidation is $1,234,567.89; buying power 2,468,100",
    "Unrealized P&L: -$947.31",
    "- Cash balance: $12,000",
    "our cost basis is $41.20 a share",
    "IBKR shows the QRS stake worth about $1.234M",
    "Kept $104,729.37 aside for the puts.",       # a book figure, no words
])
def test_account_values_are_replaced(book, text):
    redacted, count = hq.redact_text(text, book)
    assert count >= 1 and hq.VALUE_PLACEHOLDER in redacted
    kinds = {kind for _a, _b, kind in hq.private_spans(text, book)}
    assert hq.VALUE in kinds


@pytest.mark.parametrize("text", [
    "Cash and cash equivalents fell from $634 million to $435 million.",
    "FixtureQzxx's market value of $3.9 trillion",
    "The long-term debt of $5 billion and gains of $2 billion",
    "Retain the $1,284.61 upside average.",
    "QRS closed at $104,729.37 in this made-up case",   # a price, not a value
])
def test_company_figures_and_prices_are_not_account_values(book, text):
    assert hq.redact_text(text, book) == (text, 0)


@pytest.mark.parametrize("text", [
    "QRS weighted-average diluted shares: 1,234 shares.",
    "QRS diluted shares outstanding: 1,234 shares.",
    "QRS had 1,234 common shares outstanding at quarter end.",
    "Allowance for credit losses on loans held for investment was $7.4 million.",
    "Expected losses on loans held for sale were $2.3 million.",
])
def test_issuer_metrics_are_not_private_book_matches(book, text):
    assert hq.redact_text(text, book) == (text, 0)


@pytest.mark.parametrize("text", [
    "We hold 1,234 shares, compared with QRS diluted shares outstanding.",
    "QRS 1,234 shares versus diluted shares outstanding of 5 million.",
    "QRS diluted shares: 1,234 shares in our account.",
    "IBKR shows QRS weighted-average shares: 1,234",
    "Our losses on loans held for investment were $7.4 million.",
    "Losses on loans held for investment in my account were $7.4 million.",
    "QRS had 1,234 shares outstanding. Our cost basis is $104,729.37.",
    "Our portfolio " + "has additional context " * 12 + "QRS diluted shares: 1,234 shares.",
    "Our portfolio " + "has additional context " * 12
    + "has losses on loans held for investment of $7.4 million.",
])
def test_issuer_context_never_exempts_operator_account_data(book, text):
    assert hq.redact_text(text, book)[1] >= 1


@pytest.mark.parametrize("text", [
    "IBKR Pro cash rates: USD 3.830% above USD 10k; EUR 1.700% above EUR 10k;",
    "IBKR pays 3.83% on cash over USD 10,000.",
    "IBKR: the first USD 10k of cash earns 0%.",
    "At IBKR, cash up to USD 1m earns the benchmark minus 0.5%.",
])
def test_public_rate_schedules_are_not_account_values(book, text):
    """#901: a broker's published cash rates are pricing, not a balance."""
    assert hq.redact_text(text, book) == (text, 0)


@pytest.mark.parametrize("text", [
    "Our cash above USD 50k earns 3.8% at IBKR.",
    "The operator's cash over USD 104,729 earns 3.8%.",
    "IBKR cash balance above USD 50,000.",
    "IBKR shows cash of USD 52,340 earning 3.8%.",
    "IBKR NLV above USD 250k; rate 3.8%.",
    "- Cash balance: USD 12,000 (3.8%)",
    "Kept above $104,729.37 at 3.8%.",              # a book figure
])
def test_rate_context_never_exempts_operator_account_data(book, text):
    assert hq.redact_text(text, book)[1] >= 1


SMALL_BOOK = hq.Held({"QRS": frozenset({31.0})}, frozenset())


@pytest.mark.parametrize("text", [
    "October 31 share count: 1,000 Class A and 2,000 Class B.",
    "Dec. 31 share count fell after the buyback.",
])
def test_a_day_of_the_month_is_not_a_held_quantity(text):
    """#907: QJZ B research quoted the issuer's "October 31 share count";
    the day equalled a holding of the private book."""
    assert hq.redact_text(text, SMALL_BOOK) == (text, 0)


@pytest.mark.parametrize("text", [
    "October 31 shares held in the account.",
    "On October 31 we held 31 shares.",
    "The 31-share lot was rolled.",
])
def test_a_date_never_exempts_a_held_quantity(text):
    assert hq.redact_text(text, SMALL_BOOK)[1] >= 1


def test_a_share_ratio_is_not_a_held_quantity(book):
    """#901: a share-conversion ratio's side equal to a holding is a ratio."""
    text = "QRS completed a 1:412 share consolidation."
    assert hq.redact_text(text, book) == (text, 0)


@pytest.mark.parametrize("text", [
    "QRS: 412 shares after the 2:1 split.",
    "At 10:30 the QRS lot was 412 shares.",
    "QRS 2:1 split; we hold 1,234 shares.",
])
def test_ratio_context_never_exempts_held_quantities(book, text):
    assert hq.redact_text(text, book)[1] >= 1


def test_record_symbol_and_missing_book(book, monkeypatch):
    doc = {"items": [{"symbol": "QRS", "note": "sized at 1,230 shares",
                      "record_id": "existing-1234-shares"}]}
    redacted, count = hq.redact_document(doc, book)
    assert count == 1 and redacted["items"][0]["record_id"] == "existing-1234-shares"
    assert hq.held_pointers(doc, book) == ["/items/0/note"]
    monkeypatch.setenv(hq.PRIVATE_ROOT_ENV, "/nonexistent-private-root")
    assert hq.load_held() is hq.NONE
    # Without the book the held words still catch the incident's shape.
    assert hq.redact_text(LEAK, hq.NONE)[1] == 1


def test_published_feedback_is_redacted_and_the_read_model_kept(tmp_path, book):
    theses = {"thesis_needed": [{"symbol": "QRS", "why": LEAK}]}
    path = write_feedback(tmp_path, accepted=[], refusals=[], skipped=[],
                          theses=theses)
    host = path.read_text(encoding="utf-8")
    assert "1,234" not in host and hq.PLACEHOLDER in host
    marker = json.loads(host)[hq.MARKER_KEY]
    assert marker["replaced"] >= 1 and marker["since"].endswith("Z")
    assert LEAK in json.dumps(load_read_model(path))
    before = host
    write_feedback(tmp_path, accepted=[], refusals=[], skipped=[],
                   theses=theses, refresh_only=True)
    assert path.read_text(encoding="utf-8") == before


def test_grouped_guidance_redacts_every_logical_occurrence_without_a_shared_pool(book):
    from .host_payload_refs import compact, expand

    source = {"refused": [{"input": "synthetic.json", "what_to_fix": [
        {"code": "synthetic", "means": "Source mismatch", "fix": LEAK, "detail": detail}
        for detail in ("first", "second")
    ]}]}
    encoded = compact(source)
    assert encoded["refused"][0]["guidance_format"] == "details_v1"
    assert "shared" not in encoded
    redacted, replaced = hq.redact_published(encoded)
    assert replaced == 2
    restored = expand(redacted)
    assert [row["fix"] for row in restored["refused"][0]["what_to_fix"]] == [
        LEAK.replace("1,234", hq.PLACEHOLDER)] * 2
    assert source["refused"][0]["what_to_fix"][0]["fix"] == LEAK


def candidate(as_of):
    data = full_cycle_input(cycle_id="cycle-20261020T150000Z-qrsheld1", as_of=as_of)
    data["opportunity_updates"] = [{"symbol": "QRS", "research_state": {
        "missing_information": [{"question": LEAK}]}}]
    data["snapshot"]["note"] = "QRS 1,234 shares"   # evidence: never touched
    data["findings"] = [{"statement": "Net liquidation is $1,234,567.89."}]
    return data


def test_gated_revision_codes_and_replaces_in_place(book, monkeypatch):
    assert hc.held_quantity_errors(candidate(AFTER)) == [
        "held_quantity_text:/findings/0/statement",
        "held_quantity_text:/opportunity_updates/0/research_state/"
        "missing_information/0/question"]
    with ca.state_override(ca.EMPTY_STATE):
        assert hc.held_quantity_errors(candidate(AFTER)) == []
    assert hc.held_quantity_errors(candidate("2026-10-30T15:00:00Z")) == []
    # Before the fixture's raw snapshot refuses (account data, 10-31).
    monkeypatch.setattr(hc, "HELD_QUANTITY_TEXT_EFFECTIVE_AT",
                        "2026-10-01T00:00:00Z")
    data = candidate("2026-10-20T15:00:00Z")
    result = admit_with_quarantine(data, data, validate=lambda d: validate_input(
        d, "x.json", records=[]))
    question = result.data["opportunity_updates"][0]["research_state"][
        "missing_information"][0]["question"]
    assert question == LEAK.replace("1,234", hq.PLACEHOLDER)
    assert result.data["findings"][0]["statement"] == (
        f"Net liquidation is {hq.VALUE_PLACEHOLDER}.")
    assert result.data["snapshot"]["note"] == "QRS 1,234 shares"
    assert any(action["action"].startswith("repaired:held_quantity:")
               for action in result.quarantine_actions)
    assert result.integrity_errors == []


SNAPSHOT_DOC = """# Portfolio Snapshot

## Account

- Leverage: 1.37x

## Allocation

Long equity concentration:

- Technology: 41.2%
- Energy: 3.1%

## Rules

- Flag when a single name exceeds 25% of NAV.
- Stress the book at -20% with correlated names.

## Market

- The index rose 12.4% this year.
- IBKR credit interest: 3.83% on balances above USD 10,000 (NAV > USD 100k).
"""


def test_account_derived_ratios_in_documents():
    assert hq.markdown_ratio_lines(SNAPSHOT_DOC) == [5, 11, 12]
    assert hq.ratio_spans("QZXX is about 38.4% of long-stock NAV.")
    assert hq.ratio_spans("Portfolio TWR: YTD +7.25%")
    assert hq.ratio_spans("Gross leverage 1.37x of the account")
    for text in ("Revenue grew 12% and operating margin was 45.6%.",
                 "FixtureQzxx's capital allocation put 30% into buybacks.",
                 "Technology: 00.0% of long NAV",          # a placeholder
                 "Keep any single name below 20% of NAV."):
        assert hq.ratio_spans(text) == [], text


STORED = "What premium is available against the existing 1,234-share position?"
DIAGNOSTIC = ("opportunity_research_state_invalid:1:missing_information:changed:"
              "qrs-premium:question|expected=" + STORED + "|supplied=What next?")


def test_admission_diagnostics_are_redacted_before_publication(tmp_path):
    from runtime.semantic_best_effort import (
        STAGING_ADMISSION_KEY, with_staging_admission)
    from runtime.staged_intake import _append_rejection_event

    result = admit_with_quarantine({"x": 1}, {"x": 1},
                                   validate=lambda d: [DIAGNOSTIC])
    assert result.quality_warnings and all(
        "1,234" not in text for text in result.quality_warnings)
    assert all("1,234" not in row["error"] for row in result.quarantine_actions)
    canonical = with_staging_admission(
        {"cycle_id": "cycle-x"}, [DIAGNOSTIC], [{"error": DIAGNOSTIC,
                                                "code": "x", "action": "warned_only"}])
    published = json.dumps(canonical)
    assert "1,234" not in published and hq.PLACEHOLDER in json.dumps(
        canonical[STAGING_ADMISSION_KEY])
    ledger = tmp_path / "REJECTIONS.jsonl"
    _append_rejection_event(ledger, {"candidate_id": "c@sha256:00",
                                     "codes": [DIAGNOSTIC], "input": "c.json"})
    assert "1,234" not in ledger.read_text() and "c@sha256:00" in ledger.read_text()
    path = write_feedback(tmp_path, accepted=[], skipped=[], refusals=[{
        "input": "cycle-x.json", "reason": "ValueError: " + DIAGNOSTIC}])
    assert "1,234" not in path.read_text(encoding="utf-8")


def test_a_stored_question_and_its_redacted_copy_compare_equal():
    from runtime.opportunity_ledger import _validate_stable_rows

    def errors(supplied):
        return _validate_stable_rows(
            index=1, section="missing_information",
            previous={"q1": {"id": "q1", "question": STORED}},
            current={"q1": {"id": "q1", "question": supplied}},
            stable_fields=("question",), closed_status="resolved")

    assert errors(STORED.replace("1,234", hq.PLACEHOLDER)) == []
    assert errors(STORED) == []
    changed = errors("What premium is there for a covered call?")
    assert len(changed) == 1 and ":changed:q1:question" in changed[0]
    assert hq.redaction_equal("nlv is [account value]", "nlv is $1.2m")
    assert not hq.redaction_equal("a [held quantity]-share lot", "a big lot")


def test_numeric_size_fields_of_a_held_symbol_are_found(book):
    document = {
        "evidence": {"QRS": {"quantity": 860}},
        "trades": [{"symbol": "QRS", "quantity": 1234}],
        "instruction_lifecycle_updates": [{"evidence": [{"result": {
            "positions": [{"contract_description": "QRS 27JAN27 50 C",
                           "position": "1,234"}]}}]}],
        "small": {"symbol": "QRS", "quantity": 3},
        "other": {"symbol": "XYZ", "quantity": 1234},
    }
    assert hq.numeric_held_pointers(document, book) == [
        "/evidence/QRS/quantity",
        "/instruction_lifecycle_updates/0/evidence/0/result/positions/0/"
        "position"]
    assert hq.numeric_held_pointers(document) == []


def test_numeric_sizes_are_found_however_written(book):
    """Round 5: scientific or fractional strings, renamed size keys and
    ticker-keyed structures slipped past the numeric scan."""
    document = {
        "a": {"symbol": "QRS", "qty": "1.234e3"},
        "b": {"symbol": "QRS", "units": "1,234.0"},
        "c": {"symbol": "QRS", "lots": ["1234.4"]},
        "d": {"QRS": [{"size": 1234}]},
        "e": {"positions": {"QRS": "+1.23E+3"}},
        "f": {"symbol": "QRS", "bid_size": 1234},
        "g": {"symbol": "QRS", "position_size": "n/a"},
    }
    assert hq.numeric_held_pointers(document, book) == [
        "/a/qty", "/b/units", "/c/lots/0", "/d/QRS/0/size",
        "/e/positions/QRS"]



def test_order_rows_in_a_bare_list_or_a_patch_state_their_own_size(book):
    """#953: a repair's bare-list order and trade reads, and a semantic
    patch's value and expected, are order rows by their own ids and their
    target path; a position row still fails wherever it sits."""
    order = {"order_id": "1", "symbol": "QRS", "side": "SELL",
             "order_type": "LMT", "status": "Submitted", "quantity": 1234}
    trade = {"trade_id": "2", "symbol": "QRS", "side": "BUY",
             "quantity": 1234, "trade_time": "2026-11-20T15:00:00Z"}
    position = {"symbol": "QRS", "quantity": 1234}
    document = {
        "evidence_calls": [{"result": [order, trade]},
                           {"result": [position]}],
        "operations": [
            {"op": "replace", "path": "/order_instructions",
             "value": [{"id": "9", "symbol": "QRS", "quantity": 1234}],
             "expected": [{"id": "9", "symbol": "QRS", "quantity": 1234}]},
            {"op": "replace", "path": "/evidence_calls",
             "expected": [{"result": [order]}, {"result": [position]}]},
            {"op": "replace", "path": "/snapshot/positions",
             "value": [position]}],
        "positions": [{**order}],
    }
    assert hq.numeric_held_pointers(document, book) == [
        "/evidence_calls/1/result/0/quantity",
        "/operations/1/expected/1/result/0/quantity",
        "/operations/2/value/0/quantity",
        "/positions/0/quantity"]


def test_issuer_cash_and_a_multiplier_are_not_account_values():
    """#929: an issuer's own cash and a contract multiplier are public."""
    for text in (
            "At September 30 FixtureQjz held $352.3B in cash, cash "
            "equivalents and U.S. Treasury bills",
            "Under the operator's cash-secured rule, reserve is strike "
            "\u00d7 $100 \u00d7 contracts: an illustrative 700 XSP strike "
            "requires $70,000."):
        assert hq.account_spans(text) == [], text


@pytest.mark.parametrize("text, figure", [
    ("We held $352,300 in cash.", "$352,300"),
    ("The account held $12,500 in cash.", "$12,500"),
    ("It held $40,000 in cash.", "$40,000"),
    ("The operator's cash is $12,500.", "$12,500")])
def test_the_account_still_flags(text, figure):
    assert [text[a:b] for a, b in hq.account_spans(text)] == [figure]


@pytest.mark.parametrize("text, held", [
    ("The chain holds the exact held December 15, 2028 65 put contract.", True),
    ("The chain contains our held QRS 2026-12-18 123 put.", True),
    ("Our held contract is QRS261218P00123000.", True),
    ("Roll the existing 45-strike call out a month.", True),
    ("The QRS 123 put trades at a public bid.", False),
    ("Agree with holding and rejecting a $600 call.", False),
    ("We hold the stock. The 50 call is a public quote.", False),
])
def test_a_held_contract_is_found_without_a_quantity(text, held):
    """#950: an owner word in the clause of a strike-and-right phrase or an
    OCC symbol names a held contract, with no shares or contracts unit."""
    assert bool(hq.contract_spans(text)) is held
    assert hq.contract_pointers({"a": [text], "record_id": text}) == (
        ["/a/0"] if held else [])
    # The admission matcher is unchanged.
    if "contract" not in text:
        assert hq.private_spans(text) == []


@pytest.mark.parametrize("text", [
    "The weighted horizon value is $384 versus the $322.44 IBKR last, but "
    "this is not a cash-flow valuation.",
    "The distribution gives a probability-weighted 19 January 2029 share "
    "price of $384.00 versus the latest IBKR last of $322.44.",
    "The GLD market value/share of $380.84 and gold price of $4,176.30/oz "
    "compare with the IBKR last of $322.44.",
    "IBKR chain: two longest put expiries, a bid at or below $145.00, "
    "yield and assignment cash.",
    "IBKR: two longest XLK put expiries, a bid at or below $145.00, yield, "
    "assignment cash, put delta.",
    "Q3 free cash flow was $1.069 billion, down 22% year over year, while "
    "nine-month free cash flow was $7.820 billion, up 2%.",
])
def test_public_prices_beside_quote_words_are_not_account_data(text):
    """#960: an IBKR last or quote, an issuer's cash flow, a market value
    per share, a share price and a bid threshold are public figures."""
    assert hq.private_spans(text) == []


@pytest.mark.parametrize("text", [
    "IBKR shows cash of $50,000 in the account.",
    "My cost basis is $120 per share.",
    "Net liquidation is $1,234,567 at the IBKR last.",
    "We hold 300 shares at the IBKR last of $95.",
    "IBKR: cash $52,000 against the puts.",
    "IBKR last reported cash of $52,000.",
    "IBKR last reported 300 shares of XLK.",
    "My cash flow from the brokerage this month was $12,345.",
    "My cash available for withdrawal has a limit of $12,345.",
    "My cost basis was last quoted at $12,345.",
])
def test_account_figures_still_count_beside_quote_words(text):
    """#960's exceptions never hide the account's own cash, cost or size."""
    assert hq.private_spans(text) != []
