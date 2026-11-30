"""Analyst panels draft theses for held names (#416, retrospective
2026-10-28 E item 4): target order, public-only packets, the scenario
mapping, and held names as targets rather than exclusions."""
import hashlib
import json
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

# Operator tooling (ops/) is not part of the shared core; these tests run where it is installed.
_ops_analyst_budget = pytest.importorskip("ops.analyst_budget")
BudgetLedger = _ops_analyst_budget.BudgetLedger
ledger_for_state_root = _ops_analyst_budget.ledger_for_state_root
_ops_analyst_schedule = pytest.importorskip("ops.analyst_schedule")
run_schedule = _ops_analyst_schedule.run_schedule
_ops_astra_analysts = pytest.importorskip("ops.astra_analysts")
SEC_ARCHIVE_URL = _ops_astra_analysts.SEC_ARCHIVE_URL
SEC_COMPANYFACTS_URL = _ops_astra_analysts.SEC_COMPANYFACTS_URL
SEC_FILING_INDEX_JSON_URL = _ops_astra_analysts.SEC_FILING_INDEX_JSON_URL
SEC_SEARCH_URL = _ops_astra_analysts.SEC_SEARCH_URL
SEC_SUBMISSIONS_URL = _ops_astra_analysts.SEC_SUBMISSIONS_URL
THESIS_SCHEMA = _ops_astra_analysts.THESIS_SCHEMA
THESIS_TASKS = _ops_astra_analysts.THESIS_TASKS
FetchResult = _ops_astra_analysts.FetchResult
PanelError = _ops_astra_analysts.PanelError
assert_public_packet = _ops_astra_analysts.assert_public_packet
build_request = _ops_astra_analysts.build_request
_dividend_row = _ops_astra_analysts._dividend_row
build_thesis_packet = _ops_astra_analysts.build_thesis_packet
companyfacts_excerpt = _ops_astra_analysts.companyfacts_excerpt
sec_dividend_seen = _ops_astra_analysts.sec_dividend_seen
html_text = _ops_astra_analysts.html_text
run_panel = _ops_astra_analysts.run_panel
verified_dividend = _ops_astra_analysts.verified_dividend
_ops_publish_analyst_panels = pytest.importorskip("ops.publish_analyst_panels")
draft_skip_reason = _ops_publish_analyst_panels.draft_skip_reason
panel_skip_reason = _ops_publish_analyst_panels.panel_skip_reason
publish_panels = _ops_publish_analyst_panels.publish_panels
_ops_thesis_targets = pytest.importorskip("ops.thesis_targets")
THESIS_RULE = _ops_thesis_targets.THESIS_RULE
alpaca_market = _ops_thesis_targets.alpaca_market
held_exposure_order = _ops_thesis_targets.held_exposure_order
operator_views = _ops_thesis_targets.operator_views
prior_thesis = _ops_thesis_targets.prior_thesis
results_timing = _ops_thesis_targets.results_timing
select_thesis_targets = _ops_thesis_targets.select_thesis_targets
thesis_history = _ops_thesis_targets.thesis_history
with_flex_dividend = _ops_thesis_targets.with_flex_dividend
from runtime.research_inbox import load_inbox_record
from runtime.test_astra_analysts import (
    BEAR_QUOTE,
    BULL_QUOTE,
    CHALLENGE,
    COMPANYFACTS,
    IR_HTML,
    Caller,
    Publisher,
    exclusions,
    retire_ceremony,
    scan_name,
    write_scan_lead,
)
_ops_dividend_records = pytest.importorskip("ops.dividend_records")
FlexDividend = _ops_dividend_records.FlexDividend
flex_dividends = _ops_dividend_records.flex_dividends
public_facts = _ops_dividend_records.public_facts
from runtime.theses import DRAFT_ROLE, draft_problem, load_thesis_drafts

NOW = datetime(2026, 10, 29, 8, 0, tzinfo=timezone.utc)
SNAPSHOT_COLUMNS = (
    "symbol", "underlying", "asset_category", "put_call", "strike",
    "multiplier", "fx", "position", "mark_price", "report_date",
)
AGENT = "agent on the operator's behalf"
QKVQ_ANSWERS = [
    {"instruction_id": "105", "answer": "rejected",
     "words": "I rejected one options contract for sell call for QKVQ",
     "at": "2026-10-28T09:35:00Z", "recorded_by": AGENT},
    {"instruction_id": "100", "answer": "rejected",
     "words": "I'd reject hood beacuse I think it will go much higher than "
              "100, and selling a call for 100 might mean I need to loose my "
              "stocks for horribly low price",
     "at": "2026-10-28T15:22:20Z", "recorded_by": AGENT},
    {"instruction_id": "101", "answer": "rejected",
     "words": "I think we should hold 500 shares of QZXX", "at": "2026-10-28T16:00:00Z",
     "recorded_by": AGENT},
]
# DQ14: every verdict reason on the name, newest first, in the words both
# private-text filters pass ("my stocks" fails: that clause becomes [...]).
QKVQ_VIEWS = [
    {"date": "2026-10-28", "verdict": "rejected",
     "words": "I'd reject hood beacuse I think it will go much higher than 100, [...]"},
    {"date": "2026-10-28", "verdict": "rejected",
     "words": "I rejected one options contract for sell call for QKVQ"},
]


def write_book(root: Path) -> None:
    rows = [
        ("QZXX", "QZXX", "STK", None, None, 1, 1.0, 100, 500.0, "2026-10-28"),
        ("QKVQ", "QKVQ", "STK", None, None, 1, 1.0, 300, 100.0, "2026-10-28"),
        ("QKVQ 290119P00090000", "QKVQ", "OPT", "P", 90.0, 100, 1.0, -1, 30.0, "2026-10-28"),
        ("QWJJ", "QWJJ", "STK", None, None, 1, 1.0, 1000, 25.0, "2026-10-28"),
        ("AAA", "AAA", "STK", None, None, 1, 1.1, 100, 150.0, "2026-10-28"),
        ("CCC", "CCC", "STK", None, None, 1, 1.0, 100, 100.0, "2026-10-28"),
        ("DDD", "DDD", "STK", None, None, 1, 1.0, 100, 80.0, "2026-10-28"),
        ("ZZZ 290119C00050000", "ZZZ", "OPT", "C", 50.0, 100, 1.0, -1, 4.0, "2026-10-28"),
        ("OLD", "OLD", "STK", None, None, 1, 1.0, 1000, 900.0, "2026-10-01"),
    ]
    root.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(root / "book.sqlite")
    connection.execute(f"CREATE TABLE position_snapshots ({', '.join(SNAPSHOT_COLUMNS)})")
    connection.executemany(
        f"INSERT INTO position_snapshots VALUES ({', '.join('?' * len(SNAPSHOT_COLUMNS))})",
        rows,
    )
    connection.commit()
    connection.close()


# cik, then (accession, form, filed, document, items), newest first.
FILINGS = {
    "QZXX": (11, [
        ("0000000011-26-000201", "8-K", "2026-10-28", "qzxx-8k.htm", "2.02,9.01"),
        ("0000000011-26-000150", "10-K", "2026-07-30", "qzxx-10k.htm", ""),
        ("0000000011-26-000140", "8-K", "2026-07-29", "qzxx-8k-q4.htm", "2.02,9.01"),
        ("0000000011-25-000300", "8-K", "2025-10-29", "qzxx-8k-old.htm", "2.02,9.01"),
    ]),
    "QKVQ": (22, [
        ("0000000022-26-000090", "10-Q", "2026-07-31", "hood-10q.htm", ""),
        ("0000000022-26-000088", "8-K", "2026-07-30", "hood-8k.htm", "2.02,9.01"),
        ("0000000022-25-000200", "8-K", "2025-11-05", "hood-8k-old.htm", "2.02"),
    ]),
    "QWJJ": (33, [
        ("0000000033-26-000070", "10-Q", "2026-08-01", "qwjj-10q.htm", ""),
        ("0000000033-26-000069", "8-K", "2026-07-31", "qwjj-8k.htm", "2.02"),
    ]),
    "AAA": (44, [
        ("0000000044-26-000050", "10-Q", "2026-08-06", "aaa-10q.htm", ""),
        ("0000000044-26-000049", "8-K", "2026-08-05", "aaa-8k.htm", "2.02"),
        ("0000000044-25-000100", "8-K", "2025-11-20", "aaa-8k-old.htm", "2.02"),
    ]),
    "CCC": (55, [
        ("0000000055-26-000030", "10-Q", "2026-08-07", "ccc-10q.htm", ""),
        ("0000000055-26-000029", "8-K", "2026-08-06", "ccc-8k.htm", "2.02"),
        ("0000000055-25-000080", "8-K", "2025-11-25", "ccc-8k-old.htm", "2.02"),
    ]),
    "DDD": (66, [
        ("0000000066-26-000040", "10-Q", "2026-08-08", "ddd-10q.htm", ""),
        ("0000000066-26-000039", "8-K", "2026-08-07", "ddd-8k.htm", "2.02"),
    ]),
}


def archive(cik: int, accession: str, name: str) -> str:
    return SEC_ARCHIVE_URL.format(cik=cik, folder=accession.replace("-", ""), name=name)


class SecFixture:
    """SEC responses for FILINGS; every other URL is a 403."""

    def __init__(self, release_html: str = IR_HTML, companyfacts: dict = COMPANYFACTS):
        self.urls: list[str] = []
        self.release_html = release_html
        self.companyfacts = companyfacts

    def __call__(self, url: str) -> FetchResult:
        self.urls.append(url)
        for symbol, (cik, rows) in FILINGS.items():
            if url == SEC_SEARCH_URL + symbol:
                return FetchResult(200, "application/json", json.dumps({"hits": {"hits": [
                    {"_id": str(cik), "_source": {"tickers": symbol}}]}}).encode())
            if url == SEC_SUBMISSIONS_URL.format(cik=cik):
                return FetchResult(200, "application/json", json.dumps({
                    "investorWebsite": f"ir.{symbol.lower()}.example", "website": "",
                    "filings": {"recent": {
                        key: [row[index] for row in rows]
                        for index, key in enumerate((
                            "accessionNumber", "form", "filingDate",
                            "primaryDocument", "items"))
                    }},
                }).encode())
            if url == SEC_COMPANYFACTS_URL.format(cik=cik):
                return FetchResult(200, "application/json",
                                   json.dumps(self.companyfacts).encode())
            release = rows[0] if rows[0][1] == "8-K" else rows[1]
            if url == SEC_FILING_INDEX_JSON_URL.format(
                    cik=cik, folder=release[0].replace("-", "")):
                return FetchResult(200, "application/json", json.dumps({"directory": {"item": [
                    {"name": release[3]}, {"name": f"{symbol.lower()}-ex99-1.htm"}]}}).encode())
            if url == archive(cik, release[0], f"{symbol.lower()}-ex99-1.htm"):
                return FetchResult(200, "text/html", self.release_html.encode())
            if url.startswith(f"https://www.sec.gov/Archives/edgar/data/{cik}/"):
                return FetchResult(200, "text/html", (
                    "<p>The quarterly report discusses revenue, operating margin "
                    "and cash flow for the quarter in detail.</p>").encode())
        return FetchResult(403, "text/html", b"")


class StubAlpaca:
    """Read-only Alpaca market data: spot 100, a rising year of closes and
    puts at two expiries; the longest is 2029-01-19 at 40% near the money."""

    def stock_snapshots(self, symbols):
        return {symbols[0]: {"latestTrade": {"p": 100.0, "t": "2026-10-28T19:59:00Z"}}}

    def daily_bars(self, symbols, *, start):
        return {symbols[0]: [
            {"c": 70 + index * 0.12, "t": f"bar-{index}"} for index in range(260)]}

    def put_contracts(self, symbol, *, gte, lte):
        if gte < NOW.date() + timedelta(days=365):
            return []
        return [
            {"symbol": "P2801", "expiration_date": "2028-01-21", "strike_price": "100"},
            {"symbol": "P2901A", "expiration_date": "2029-01-19", "strike_price": "90"},
            {"symbol": "P2901B", "expiration_date": "2029-01-19", "strike_price": "105"},
        ]

    def put_chain(self, symbol, *, expiration):
        assert expiration == "2029-01-19"
        return {"P2901A": {"impliedVolatility": 0.45},
                "P2901B": {"impliedVolatility": 0.40}}


def market(symbol: str, today: date) -> dict:
    return alpaca_market(symbol, today=today, client=StubAlpaca())


def write_profile(root: Path, *, answers=QKVQ_ANSWERS) -> Path:
    (root / "host_input").mkdir(parents=True)
    (root / "operator").mkdir()
    (root / "operator" / "instruction_answers.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in answers), encoding="utf-8")
    feedback = {"opportunity_ledger": {"not_shown": 0, "items": [{
        "opportunity_id": "opp-qwjj", "state": "watch",
        "identity": {"instrument": "qwjj", "instrument_type": "equity"},
        "research_state": {"review_triggers": [{
            "status": "active",
            "condition": "FixtureQwjj publishes Q3 2026 results on October 30, 2026.",
        }]},
    }]}}
    path = root / "host_input" / "FEEDBACK.json"
    path.write_text(json.dumps(feedback), encoding="utf-8")
    return path


def write_draft(state: Path, symbol: str, basis: dict, *, observed="2026-10-20T07:25:00Z"):
    """A completed thesis panel's pointer and the draft record it wrote."""
    outbox = state / "outbox"
    outbox.mkdir(parents=True, exist_ok=True)
    draft_id = f"thesis-draft-{symbol.lower()}-x"
    (outbox / f"azure-a-analysts-{symbol}.json").write_text(json.dumps({
        "status": "completed", "observed_at": observed,
        "request": {"role": "analyst_panel"},
        "result": {"thesis_draft": {
            "symbol": symbol, "status": "written", "record_id": draft_id,
            "basis_filings": basis,
        }},
    }), encoding="utf-8")
    (outbox / f"{draft_id}.json").write_text(json.dumps({
        "observed_at": observed, "request": {"role": "thesis_draft"},
        "result": {"symbol": symbol, "horizon": "2029-01-19", "scenarios": {
            "bear": {"p": 0.3, "price": 90.0}, "base": {"p": 0.5, "price": 150.0},
            "bull": {"p": 0.2, "price": 210.0}},
            "kill_signals": [{"signal": "Margin below 20 percent", "by": "2027-02-01"}]},
    }), encoding="utf-8")


def write_version(profile: Path, symbol: str, written_at: str) -> None:
    """An adopted thesis version in the journal (runtime/theses.py)."""
    (profile / "audit").mkdir(exist_ok=True)
    with (profile / "audit" / "theses.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"record_type": "thesis_version", "payload": {
            "symbol": symbol, "version": 1, "version_id": f"thesis:{symbol}:v1",
            "written_at": written_at, "horizon": "2029-01-19",
            "scenarios": {"bear": {"p": 0.2, "price": 400.0},
                          "base": {"p": 0.6, "price": 550.0},
                          "bull": {"p": 0.2, "price": 700.0}},
            "market_contrast_note": "No edge versus the market.",
        }}) + "\n")


def test_held_names_are_ordered_by_results_then_exposure_and_due_by_event(
    tmp_path: Path,
) -> None:
    write_book(tmp_path / "private")
    # Long stock at its mark plus short-put strike notional, base currency;
    # a short call adds nothing; an older snapshot is ignored.
    assert held_exposure_order(tmp_path / "private" / "book.sqlite") == [
        "QZXX", "QKVQ", "QWJJ", "AAA", "CCC", "DDD", "ZZZ"]
    profile = tmp_path / "profile"
    feedback = json.loads(write_profile(profile).read_text())
    # Adopted versions: QZXX's predates its 10-28 results, DDD's postdates
    # its newest filing (2026-08-08).
    write_version(profile, "QZXX", "2026-10-01T20:00:00Z")
    write_version(profile, "DDD", "2026-09-01T20:00:00Z")
    state = tmp_path / "state"
    write_draft(state, "AAA", {"periodic_accession": "0000000044-26-000010",
                               "results_accession": "0000000044-26-000009"})
    write_draft(state, "CCC", {"periodic_accession": "0000000055-26-000030",
                               "results_accession": "0000000055-26-000029"})
    targets, log = select_thesis_targets(
        profile_root=profile, private_root=tmp_path / "private",
        state_root=state, feedback=feedback, now=NOW, fetcher=SecFixture(),
    )
    # QZXX reported yesterday and QKVQ reports within 10 trading days (the
    # same quarter a year earlier plus 52 weeks): results near, by exposure.
    # Then AAA (stale: SEC lists newer filings than its draft).
    assert [t["thesis"]["symbol"] for t in targets] == ["QZXX", "QKVQ", "AAA"]
    assert log["selected"] == ["QZXX", "QKVQ", "AAA"]
    qzxx, hood, aaa = targets
    assert qzxx["trigger_reasons"] == ["held_thesis", "stale_by_event", "results_near"]
    assert hood["trigger_reasons"] == ["held_thesis", "never_drafted", "results_near"]
    assert qzxx["thesis"]["results"]["latest_results_filed"] == "2026-10-28"
    assert hood["thesis"]["results"]["next_expected"] == "2026-11-04"
    assert hood["thesis"]["results"]["next_basis"] == "same_quarter_last_year"
    assert aaa["trigger_reasons"] == ["held_thesis", "stale_by_event"]
    skipped = {row["symbol"]: row.get("skipped") for row in log["considered"]}
    # QWJJ reports tomorrow (a dated public event in the ledger): a draft now
    # would be stale within hours. CCC's draft rests on the newest filings;
    # DDD's adopted version is newer than its filings. ZZZ has no SEC record,
    # so no public packet.
    assert skipped == {"QZXX": None, "QKVQ": None, "QWJJ": "results_imminent",
                       "AAA": None, "CCC": "thesis_draft_current",
                       "DDD": "thesis_version_current", "ZZZ": "no_sec_filer"}
    # Only symbols and reasons leave the ranking: no exposure figure.
    for row in log["considered"]:
        assert set(row) <= {"symbol", "sec", "skipped", "staleness", "results_near"}
    assert "50000" not in json.dumps(log) and "39000" not in json.dumps(targets)
    assert hood["thesis"]["investor_views"] == QKVQ_VIEWS
    assert qzxx["thesis"]["investor_views"] == []
    # The challenger revises the adopted version, else the panel's last draft.
    assert qzxx["thesis"]["prior_thesis"]["id"] == "thesis:QZXX:v1"
    assert qzxx["thesis"]["prior_thesis"]["scenarios"]["base"] == {"p": 0.6, "price": 550.0}
    assert aaa["thesis"]["prior_thesis"]["id"] == "thesis-draft-aaa-x"
    assert aaa["thesis"]["prior_thesis"]["kill_signals"] == ["Margin below 20 percent"]
    assert hood["thesis"]["prior_thesis"] is None
    for target in (qzxx, aaa):
        assert_public_packet({"thesis": {"prior_thesis": target["thesis"]["prior_thesis"]}})
    names, _ = select_thesis_targets(
        profile_root=profile, private_root=tmp_path / "private", state_root=state,
        feedback=feedback, now=NOW, fetcher=SecFixture(), names=2,
    )
    assert [t["thesis"]["symbol"] for t in names] == ["QZXX", "QKVQ"]
    # A name without an SEC record takes no slot.
    filer, log = select_thesis_targets(
        profile_root=profile, private_root=tmp_path / "private", state_root=state,
        feedback=feedback, now=NOW, fetcher=SecFixture(), names=1,
        ranking=lambda _db: ["ZZZ", "QKVQ", "QZXX"],
    )
    assert [t["thesis"]["symbol"] for t in filer] == ["QKVQ"]
    assert [row["symbol"] for row in log["considered"]] == ["ZZZ", "QKVQ"]
    missing, unread = select_thesis_targets(
        profile_root=profile, private_root=tmp_path / "nowhere", state_root=state,
        feedback=feedback, now=NOW, fetcher=SecFixture(),
    )
    assert (missing, unread["status"]) == ([], "book_unavailable:private_book_missing")


def test_results_estimate_is_due_any_day_while_a_week_late() -> None:
    calendar = {"results": [{"filed": "2026-07-23"}, {"filed": "2025-10-23"}],
                "periodic": {"filed": "2026-07-24"}}
    # The same quarter last year plus 52 weeks is 2026-10-22: six days late
    # and unreported, so due any day; a week later the estimate is dropped.
    late = results_timing(calendar, date(2026, 10, 28))
    assert (late["next_expected"], late["next_basis"]) == (
        "2026-10-28", "same_quarter_last_year")
    assert results_timing(calendar, date(2026, 11, 2))["next_expected"] == "2027-07-22"
    out = results_timing({"results": [{"filed": "2026-10-29"}, *calendar["results"]]},
                         date(2026, 10, 30))
    assert (out["latest_results_filed"], out["next_expected"]) == (
        "2026-10-29", "2027-07-22")


def test_operator_views_carry_every_verdict_reason_in_public_words(tmp_path: Path) -> None:
    write_profile(tmp_path)
    # No journal binds the instruction ids here, so an answer belongs to the
    # names its words name.
    assert operator_views(tmp_path, "QKVQ") == QKVQ_VIEWS
    # "we should hold 500 shares" names a size and a holding: dropped.
    assert operator_views(tmp_path, "QZXX") == []
    assert operator_views(tmp_path, "QWJJ") == []
    # A dated view in OPERATOR_PREFERENCES.md joins them.
    (tmp_path / "OPERATOR_PREFERENCES.md").write_text(
        "- His dated views (inputs, not rules): QKVQ, 2026-10-29: expects "
        "it to go much higher than 100; QZXX, 2026-10-27: no view yet.\n",
        encoding="utf-8")
    assert operator_views(tmp_path, "QKVQ")[0] == {
        "date": "2026-10-29", "words": "expects it to go much higher than 100"}
    assert operator_views(tmp_path, "QZXX") == [
        {"date": "2026-10-27", "words": "no view yet."}]


def hood_target(tmp_path: Path) -> dict:
    write_book(tmp_path / "private")
    profile = tmp_path / "profile"
    feedback = json.loads(write_profile(profile).read_text())
    targets, _log = select_thesis_targets(
        profile_root=profile, private_root=tmp_path / "private",
        state_root=tmp_path / "state", feedback=feedback, now=NOW,
        fetcher=SecFixture(), ranking=lambda _db: ["QKVQ"],
    )
    return targets[0]


def test_thesis_packet_is_public_and_the_guards_refuse_private_fields(
    tmp_path: Path,
) -> None:
    target = hood_target(tmp_path)
    data = market("QKVQ", NOW.date())
    assert (data["expiry"], data["atm_strike"], data["atm_iv"]) == ("2029-01-19", 105.0, 0.4)
    assert data["quantiles"]["p50"] < 100.0 < data["quantiles"]["p75"]
    packet = build_thesis_packet(target, market=data, now=NOW, fetcher=SecFixture())
    assert [(s["source_id"], s["kind"]) for s in packet["sources"]] == [
        ("S1", "sec_companyfacts"), ("S2", "mac_market_data"),
        ("S3", "sec_filing"), ("S4", "sec_filing"),
    ]
    assert packet["sources"][2]["url"] == archive(22, "0000000022-26-000088", "qkvq-ex99-1.htm")
    assert "Longest listed option expiry 2029-01-19" in packet["sources"][1]["excerpt"]
    assert packet["question"].startswith("Draft a dated thesis for QKVQ at the 2029-01-19")
    assert packet["thesis"]["investor_views"] == QKVQ_VIEWS
    # The listing held, so the panel takes that class's dividend.
    assert packet["thesis"]["held_listing"] == {"ticker": "QKVQ"}
    body = {role: build_request(role, packet, max_output_tokens=10, reasoning_effort="low",
                                claims={"bull": {}, "bear": {}} if role == "challenger" else None)
            for role in ("bull", "bear", "challenger")}
    # Blind sides read the same evidence; only the adjudicator weighs views.
    assert body["bull"]["input"] == body["bear"]["input"]
    assert "much higher than 100" not in body["bull"]["input"]
    assert "much higher than 100" in body["challenger"]["input"]
    assert "scenario" in body["bull"]["text"]["format"]["schema"]["required"]
    assert "thesis" in body["challenger"]["text"]["format"]["schema"]["required"]
    sent = json.dumps(body)
    for private in ("selling a call", "my stocks", "500 shares", "book.sqlite"):
        assert private not in sent
    for leak, code in (
        ({"thesis": {**packet["thesis"], "market": {
            **packet["thesis"]["market"], "position_size": 300}}}, "private_key"),
        ({"thesis": {**packet["thesis"], "cost_basis": 41.2}}, "private_key"),
        ({"thesis": {**packet["thesis"], "investor_views": [
            {"date": "2026-10-28", "words": "we own 300 shares at a cost of 41"}]}},
         "private_text"),
        ({"subject": {"ticker": "QKVQ", "quantity": 300}}, "private_key"),
    ):
        with pytest.raises(PanelError, match=code):
            assert_public_packet({**packet, **leak})
    assert_public_packet(packet)


def thesis_side(summary: str, claims, price: float, drivers) -> dict:
    return {
        "summary": summary,
        "claims": [
            {"claim_id": f"c{index}", "claim": text, "source_id": "S3", "quote": quote}
            for index, (text, quote) in enumerate(claims, 1)
        ],
        "gaps": [], "would_change_view": ["Guidance cut"],
        "scenario": {"price_at_horizon": price, "drivers": [
            {"driver": text, "claim_id": claim_id} for text, claim_id in drivers]},
    }


VOL_QUOTE = "At-the-money implied volatility at that expiry 40.0%"


def thesis_outputs(odds=(0.25, 0.5, 0.26), prices=(60.0, 105.0, 160.0),
                   *, unresolved_point=True, treat_all=True) -> dict:
    unresolved = {
        "topic": "Durability of trading revenue",
        "bull_claim_ids": ["bull-1"], "bear_claim_ids": ["bear-1"],
        "verdict": "unresolved", "reasoning": "The sources do not settle it.",
        "citations": [],
    }
    return {
        "bull": thesis_side("Up.", [("Revenue grew.", BULL_QUOTE)], 160.0, [
            ("Revenue growth near 8 percent a year", "c1"),
            ("A driver resting on no claim", "c9"),
            ("Our 300 shares double by then", "c1")]),
        "bear": thesis_side("Down.", [("Cash falls.", BEAR_QUOTE)], 60.0, [
            ("Free cash flow declines in Q4", "c1")]),
        "challenger": {
            **CHALLENGE,
            "disagreements": [
                {**CHALLENGE["disagreements"][0],
                 "citations": [{"source_id": "S3", "quote": BEAR_QUOTE}]},
                *([unresolved] if unresolved_point else []),
            ],
            "adjudication": {**CHALLENGE["adjudication"],
                             "citations": [{"source_id": "S3", "quote": BEAR_QUOTE}]},
            "rebuttal_source_request": None,
            "thesis": {
                "scenarios": {
                    name: {"probability": p, "price_at_horizon": price, "rationale": name}
                    for name, p, price in zip(("bear", "base", "bull"), odds, prices)},
                "base_drivers": [
                    {"driver": "Volatility near 40 percent", "source_id": "S2",
                     "quote": VOL_QUOTE},
                    {"driver": "Invented", "source_id": "S2", "quote": "not in the excerpt at all"}],
                "edge_vs_market": "Slightly more upside than the market prices.",
                "kill_signals": [
                    {"signal": "Q4 free cash flow below guidance", "observable_by": "2027-02-05"},
                    {"signal": "Too far out", "observable_by": "2029-01-01"}],
                "upgrade_signals": [
                    {"signal": "Revenue growth above 10 percent", "observable_by": "2027-01-28"}],
                "investor_view_treatments": [
                    {"view": 1, "how_treated": "Agree that the bull case is underpriced."},
                    *([{"view": 2, "how_treated": "Noted: no case was made then."}]
                      if treat_all else [])],
            },
        },
    }


def thesis_panel(tmp_path: Path, outputs: dict, fixture: SecFixture | None = None,
                 flex: list | None = None, target: dict | None = None) -> dict:
    fixture = fixture or SecFixture()
    target = with_flex_dividend(target or hood_target(tmp_path), flex, NOW.date())
    packet = build_thesis_packet(target, market=market("QKVQ", NOW.date()), now=NOW,
                                 fetcher=fixture)
    thesis = outputs["challenger"]["thesis"]
    outputs = {**outputs, "repair": outputs.get("repair", {
        "scenarios": thesis["scenarios"],
        "scenario_drivers": {name: [] for name in ("bear", "base", "bull")},
        "dividend": thesis.get("dividend"),
        "edge_vs_market": thesis["edge_vs_market"], "changes": []})}
    state = tmp_path / "state"
    BudgetLedger.initialize(state / "budget-ledger.jsonl", now=NOW)
    path = run_panel(
        feedback_path=tmp_path / "profile" / "host_input" / "FEEDBACK.json",
        state_root=state, endpoint="https://e", deployment="gpt-6-astra-analysts",
        subscription_id="sub", dry_run=False, now=NOW, caller=Caller(outputs),
        fetcher=fixture, ledger=ledger_for_state_root(state, alert_sink=None),
        sleeper=lambda _s: None, target=target, packet=packet, rebuttal=False,
        expires_at=NOW + timedelta(days=14),
    )
    return load_inbox_record(path)


def draft_record(tmp_path: Path, pointer: dict) -> dict:
    return load_inbox_record(tmp_path / "state" / "outbox" / f"{pointer['record_id']}.json")


def test_panel_output_maps_onto_the_thesis_record_draft(tmp_path: Path) -> None:
    record = thesis_panel(tmp_path, thesis_outputs())
    pointer = record["result"]["thesis_draft"]
    assert (pointer["status"], pointer["problems"]) == ("written", [])
    assert pointer["record_id"].startswith("thesis-draft-hood-")
    # A private driver resting on a grounded claim is dropped by the thesis
    # record's own cleaner and listed.
    assert pointer["parts_dropped"] == ["/scenarios/bull/drivers/1:private_text"]
    assert pointer["basis_filings"] == {
        "periodic_accession": "0000000022-26-000090",
        "results_accession": "0000000022-26-000088"}
    draft = draft_record(tmp_path, pointer)
    # Built by ops/thesis_draft.py: role thesis_draft, provenance panel, and
    # the thesis record still reads it as a draft.
    assert draft["request"]["role"] == DRAFT_ROLE
    assert draft["request"]["provenance"] == "panel"
    problem, payload = draft_problem(draft)
    assert problem is None and payload["symbol"] == "QKVQ"
    assert payload["parts_dropped"] == []
    result = draft["result"]
    assert (result["symbol"], result["horizon"]) == ("QKVQ", "2029-01-19")
    scenarios = result["scenarios"]
    assert [(scenarios[n]["p"], scenarios[n]["price"]) for n in ("bear", "base", "bull")] == [
        (0.25, 60.0), (0.5, 105.0), (0.26, 160.0)]
    release = archive(22, "0000000022-26-000088", "qkvq-ex99-1.htm")
    # Drivers rest on verified quotes: one citing no claim and one with an
    # invented quote never reach the draft.
    assert scenarios["bull"]["drivers"] == [{
        "claim": "Revenue growth near 8 percent a year", "source": release,
        "observed_at": "2026-10-29"}]
    assert scenarios["bear"]["drivers"][0]["source"] == release
    assert [d["claim"] for d in scenarios["base"]["drivers"]] == ["Volatility near 40 percent"]
    assert scenarios["base"]["drivers"][0]["source"].startswith("https://data.alpaca.markets/")
    assert result["market_contrast_note"] == "Slightly more upside than the market prices."
    assert result["kill_signals"][0] == {
        "signal": "Q4 free cash flow below guidance", "by": "2027-02-05"}
    # Each view and verdict reason carries the challenger's own treatment.
    assert result["operator_views"] == [
        {"words": QKVQ_VIEWS[0]["words"], "at": "2026-10-28",
         "how_treated": "Agree that the bull case is underpriced."},
        {"words": QKVQ_VIEWS[1]["words"], "at": "2026-10-28",
         "how_treated": "Noted: no case was made then."}]
    # The Mac's reading of the scenarios as bands comes first among the
    # open points (its own test: test_mac_checks_catch_a_scenario_set_*).
    band_check, *unresolved = result["challenger"]["unresolved"]
    assert band_check.startswith("Mac check: read as bands, the scenarios imply")
    assert "40.0% at-the-money implied" in band_check
    assert result["challenger"] | {"unresolved": unresolved} == {
        "by": f"analyst panel {record['record_id']} (gpt-6-astra-analysts), challenger",
        "points": ["Growth versus cash conversion: ruled for the bear (round 1)"],
        "unresolved": ["Durability of trading revenue"]}
    assert pointer["consistency"] == [band_check]
    assert panel_skip_reason(record, now=NOW + timedelta(hours=1)) is None
    assert draft_skip_reason(draft, now=NOW + timedelta(hours=1)) is None
    assert draft_skip_reason(draft, now=NOW + timedelta(days=15)) == "expired"


CLASS_QUOTE = ("declared a dividend of USD 0.25 per Class A share and USD 0.30 per "
               "Class B share for the first quarter of 2027")
DIVIDEND_HTML = IR_HTML.replace(
    "</body>", "<p>The board " + CLASS_QUOTE + ", ex-dividend on 20 March 2027.</p></body>")


def test_the_panel_writes_a_cited_dividend_and_never_a_guess(tmp_path: Path) -> None:
    # Strict schema: null for a non-payer, else one variant that always
    # carries an amount, the share class and the period it covers.
    dividend = THESIS_SCHEMA["properties"]["dividend"]["anyOf"]
    assert dividend[0] == {"type": "null"}
    for variant in dividend[1:]:
        assert {"per_share_per_year", "yield_per_year", "per_share"} & set(variant["required"])
        assert {"share_class", "period", "currency", "quote"} <= set(variant["required"])
    assert "held_listing" in THESIS_TASKS["challenger"]
    estimate = {"ex_date": "2027-03-20", "per_share": 0.25, "later_ex_dates": [],
                "currency": "usd", "share_class": "Class A", "period": "Q1 2027",
                "source_id": "S3", "quote": CLASS_QUOTE}
    cited = thesis_outputs()
    cited["challenger"]["thesis"]["dividend"] = estimate
    record = thesis_panel(tmp_path / "cited", cited, SecFixture(DIVIDEND_HTML))
    pointer = record["result"]["thesis_draft"]
    assert "dividend_dropped" not in pointer
    assert draft_record(tmp_path / "cited", pointer)["result"]["dividend"] == {
        "ex_dates": [{"date": "2027-03-20", "per_share": 0.25}],
        "currency": "USD", "share_class": "Class A", "period": "Q1 2027",
        "observed_at": "2026-10-29",
        "source": archive(22, "0000000022-26-000088", "qkvq-ex99-1.htm")}
    # The 08:25Z QQY answer: a verified quote naming both classes' amounts
    # but no amount in the fields. One unchanged repair cannot publish it.
    named_only = thesis_outputs()
    named_only["challenger"]["thesis"]["dividend"] = {
        "ex_dates": [], "per_share_per_year": None, "yield_per_year": None,
        "currency": "USD", "source_id": "S3", "quote": CLASS_QUOTE}
    record = thesis_panel(tmp_path / "named", named_only, SecFixture(DIVIDEND_HTML))
    pointer = record["result"]["thesis_draft"]
    assert pointer["dividend_dropped"].startswith("the panel gave no amount")
    assert pointer["status"] == "inconsistent"
    assert pointer["record_id"] is None
    assert CLASS_QUOTE in pointer["dividend_dropped"]
    assert list((tmp_path / "named" / "state" / "outbox").glob("thesis-draft-*.json")) == []


@pytest.mark.parametrize(("row", "kept", "why"), [
    ({"per_share_per_year": 5.2, "currency": "EUR"}, 5.2, None),
    ({"per_share_per_year": 5.26, "currency": "EUR", "share_class": ""}, None,
     "the quote gives several amounts and the panel named no share class"),
    ({"per_share_per_year": 5.3, "currency": "EUR"}, None, "5.3 EUR a share is not in the quote"),
    ({"per_share_per_year": 5.2, "currency": "USD"}, None, "5.2 USD a share is not in the quote"),
    ({"per_share_per_year": 5.2, "currency": ""}, None, "an amount without a currency"),
    ({"yield_per_year": 0.035}, 0.035, None),
    ({"yield_per_year": 0.04}, None, "a yield of 0.04 is not in the quote"),
])
def test_a_dividend_amount_is_kept_only_when_the_quote_states_it(row, kept, why) -> None:
    quote = ("a dividend of EUR 5.20 per ordinary share and 5,26 EUR per preference "
             "share, a yield of 3.5 %")
    sources = {"S6": {"source_id": "S6", "url": "https://ir.example/dividend",
                      "excerpt": "The AGM " + quote + " on the closing price."}}
    value = _dividend_row({"share_class": "ordinary", "period": "FY2025", **row,
                           "source_id": "S6", "quote": quote})
    dividend, dropped = verified_dividend(value, sources, "2026-10-29")
    assert (dropped or "").startswith(why or "") and (dropped is None) == (why is None)
    if kept is not None:
        amount = "yield_per_year" if "yield_per_year" in row else "per_share_per_year"
        assert dividend[amount] == kept and dividend["source"] == "https://ir.example/dividend"
    else:
        assert dividend is None
    # A quote not in its source drops the dividend however well it reads.
    assert verified_dividend({**value, "quote": "EUR 9.99 per share"}, sources,
                             "2026-10-29")[1] == "the quote is not in source S6"
    assert verified_dividend(None, sources, "2026-10-29") == (None, None)


# A QYKX-shaped payer (#416, the 10:25Z QYKX draft): quarterly dividends
# declared per share in its XBRL facts, and ex-dates in the Mac's Flex book.
def dividend_fact(start, end, val, form, fp, filed):
    return {"start": start, "end": end, "val": val, "form": form, "fy": int(end[:4]),
            "fp": fp, "filed": filed}


PAYER_FACTS = {"facts": {"us-gaap": {
    **COMPANYFACTS["facts"]["us-gaap"],
    "CommonStockDividendsPerShareDeclared": {"units": {"USD/shares": [
        dividend_fact("2025-01-01", "2025-12-31", 2.1, "10-K", "FY", "2026-01-29"),
        dividend_fact("2026-04-01", "2026-06-30", 0.525, "10-Q", "Q2", "2026-07-30"),
        dividend_fact("2026-07-01", "2026-09-30", 0.525, "10-Q", "Q3", "2026-10-22"),
    ]}},
}}}
SEC_SAYS = ("SEC XBRL CommonStockDividendsPerShareDeclared (10-Q filed 2026-10-22) shows a "
            "dividend declared for the quarter ended 2026-09-30 (USD 0.525 a share)")
FLEX_ROWS = [{"kind": "dividend", "symbol": "QKVQ", "ex_date": "20260921",
              "date": "20260930", "currency": "USD",
              "description": "QKVQ(US0000000000) CASH DIVIDEND USD 0.525 PER SHARE (Ordinary Dividend)"}]


def test_a_non_payer_the_sec_facts_or_flex_contradict_is_held_after_one_repair(
    tmp_path: Path,
) -> None:
    nonpayer = thesis_outputs()
    nonpayer["challenger"]["thesis"]["dividend"] = None
    # The SEC facts show a dividend declared last quarter: kept in the packet
    # after the other facts (unchanged) so the panel can cite it.
    record = thesis_panel(tmp_path / "sec", nonpayer, SecFixture(companyfacts=PAYER_FACTS))
    facts = record["result"]["packet"]
    pointer = record["result"]["thesis_draft"]
    assert pointer["status"] == "inconsistent"
    assert pointer["dividend_dropped"] == "panel said non-payer, but " + SEC_SAYS
    assert pointer["consistency"][-1] == f"Mac check: panel said non-payer, but {SEC_SAYS}."
    assert pointer["record_id"] is None
    assert [attempt["role"] for attempt in record["request"]["attempts"]].count("repair") == 1
    assert list((tmp_path / "sec" / "state" / "outbox").glob("thesis-draft-*.json")) == []
    excerpt = companyfacts_excerpt(json.dumps(PAYER_FACTS).encode(), 7_700)
    assert excerpt.startswith(companyfacts_excerpt(json.dumps(COMPANYFACTS).encode(), 7_700))
    assert ("CommonStockDividendsPerShareDeclared | 10-Q FY2026 Q3 | period "
            "2026-07-01..2026-09-30 | USD/shares 0.525 | filed 2026-10-22") in excerpt
    assert facts["sources"][0]["excerpt_sha256"] == hashlib.sha256(excerpt.encode()).hexdigest()
    # A legacy draft's recorded contradiction still reaches a later panel.
    legacy = thesis_panel(tmp_path / "legacy", thesis_outputs())
    draft = draft_record(tmp_path / "legacy", legacy["result"]["thesis_draft"])
    draft["result"]["dividend_dropped"] = pointer["dividend_dropped"]
    outbox = tmp_path / "legacy" / "state" / "outbox"
    (outbox / f"{draft['record_id']}.json").write_text(json.dumps(draft))
    prior = prior_thesis(None, thesis_history(outbox)["QKVQ"], outbox)
    assert prior["dividend_dropped"] == pointer["dividend_dropped"]
    target = hood_target(tmp_path / "next")
    target["thesis"]["prior_thesis"] = prior
    packet = build_thesis_packet(target, market=market("QKVQ", NOW.date()), now=NOW,
                                 fetcher=SecFixture(companyfacts=PAYER_FACTS))
    assert packet["thesis"]["prior_thesis"]["dividend_dropped"] == pointer["dividend_dropped"]
    assert "dividend_dropped" in THESIS_TASKS["challenger"]
    # Which it can now fill from the facts line: the amount is in the quote.
    cited = thesis_outputs()
    cited["challenger"]["thesis"]["dividend"] = {
        "per_share_per_year": 2.1, "currency": "USD", "share_class": "Class A",
        "period": "FY2025", "source_id": "S1",
        "quote": "CommonStockDividendsPerShareDeclared | 10-K FY2025 FY | period "
                 "2025-01-01..2025-12-31 | USD/shares 2.1"}
    record = thesis_panel(tmp_path / "cited", cited, SecFixture(companyfacts=PAYER_FACTS))
    pointer = record["result"]["thesis_draft"]
    assert "dividend_dropped" not in pointer
    assert draft_record(tmp_path / "cited", pointer)["result"]["dividend"][
        "per_share_per_year"] == 2.1
    # No dividend fact: the Mac's own Flex ex-date in the last year says it.
    record = thesis_panel(tmp_path / "flex", nonpayer, flex=flex_dividends(FLEX_ROWS))
    assert record["result"]["thesis_draft"]["status"] == "inconsistent"
    assert "ex-date 2026-09-21" in record["result"]["thesis_draft"]["dividend_dropped"]
    # Neither: a non-payer stands.
    record = thesis_panel(tmp_path / "none", nonpayer)
    assert "dividend_dropped" not in record["result"]["thesis_draft"]


def test_the_dividend_cross_checks_read_only_the_last_year() -> None:
    def packet(*lines):
        return {"sources": [{"kind": "sec_companyfacts", "excerpt": "\n".join(lines)}]}

    latest = "NetIncomeLoss | 10-Q FY2026 Q3 | period 2026-07-01..2026-09-30 | USD 100 | filed 2026-10-22"
    stale = ("CommonStockDividendsPerShareDeclared | 10-K FY2023 FY | period "
             "2023-01-01..2023-12-31 | USD/shares 1.0 | filed 2024-02-01")
    paid = ("PaymentsOfDividends | 10-Q FY2026 Q2 | period 2026-04-01..2026-06-30 "
            "| USD 1353000000 | filed 2026-07-30")
    assert sec_dividend_seen(packet(latest, stale)) is None
    assert sec_dividend_seen(packet(latest, stale, paid)) == (
        "SEC XBRL PaymentsOfDividends (10-Q filed 2026-07-30) shows a dividend paid for "
        "the quarter ended 2026-06-30 (USD 1353000000 in total)")
    target = {"instrument": "hood", "thesis": {"symbol": "QKVQ"}}
    flex = flex_dividends(FLEX_ROWS)
    assert with_flex_dividend(target, flex, date(2026, 10, 29))["thesis"][
        "flex_dividend_ex_date"] == "2026-09-21"
    assert "flex_dividend_ex_date" not in with_flex_dividend(
        target, flex, date(2027, 10, 1))["thesis"]
    assert with_flex_dividend(target, None, date(2026, 10, 29)) == target


def test_a_view_the_challenger_did_not_treat_writes_no_draft(tmp_path: Path) -> None:
    record = thesis_panel(tmp_path, thesis_outputs(treat_all=False))
    pointer = record["result"]["thesis_draft"]
    # The second verdict reason has no how_treated: the writer refuses.
    assert (pointer["status"], pointer["record_id"], pointer["problems"]) == (
        "invalid", None, ["operator_view_untreated:2026-10-28:2"])


def test_invalid_scenarios_write_no_draft(tmp_path: Path) -> None:
    outputs = thesis_outputs(odds=(0.25, 0.5, 0.25), prices=(120.0, 105.0, 160.0))
    outputs["bear"]["scenario"]["price_at_horizon"] = 120.0
    outputs["challenger"]["disagreements"] = [outputs["challenger"]["disagreements"][1]]
    record = thesis_panel(tmp_path, outputs)
    pointer = record["result"]["thesis_draft"]
    # The thesis record's section check: prices must be ordered.
    assert (pointer["status"], pointer["record_id"], pointer["problems"]) == (
        "invalid", None, ["price_order"])
    outbox = tmp_path / "state" / "outbox"
    assert [path.name for path in outbox.glob("thesis-draft-*.json")] == []
    assert panel_skip_reason(record, now=NOW + timedelta(hours=1)) == (
        "not_adjudicated_with_verified_citations")


def test_schedule_drafts_a_held_name_that_the_finalist_rule_excludes(
    tmp_path: Path,
) -> None:
    profile = tmp_path / "profile"
    write_profile(profile)
    write_scan_lead(profile, "mac-leaps-scan-20261024T083000Z-1",
                    [scan_name("QKVQ", 1), scan_name("EEE", 2)],
                    observed="2026-10-28T08:30:00Z", expires="2026-11-04T08:30:00Z")
    state = tmp_path / "state"
    state.mkdir()
    BudgetLedger.initialize(state / "budget-ledger.jsonl", now=NOW)
    ledger = ledger_for_state_root(state, alert_sink=None)
    caller = Caller(thesis_outputs(unresolved_point=False))

    def schedule(now):
        return run_schedule(
            feedback_path=profile / "host_input" / "FEEDBACK.json",
            profile_root=profile, state_root=state,
            azure={"endpoint": "https://e", "deployment": "gpt-6-astra-analysts",
                   "subscription_id": "sub"},
            now=now, caller=caller, fetcher=SecFixture(), ledger=ledger,
            sleeper=lambda _s: None, private_root=tmp_path,
            finalist_exclusions_loader=exclusions(held={"QKVQ"}),
            thesis_ranking=lambda _db: ["QKVQ"], market_loader=market,
        )

    first = schedule(NOW)
    assert first["action"] == "ran"
    [row] = first["targets"]
    assert (row["rule"], row["instrument"]) == (THESIS_RULE, "QKVQ")
    assert row["thesis_draft"]["status"] == "written"
    # The finalist rule still excludes the held name: a finalist is new.
    assert first["finalists"]["excluded_held"] == 1
    record = load_inbox_record(Path(row["record_path"]))
    assert record["selection"]["rule"] == THESIS_RULE
    assert record["selection"]["staleness"] == "never_drafted"
    assert record["target"]["question"].startswith("Draft a dated thesis for QKVQ")
    assert record["expires_at"] == "2026-11-12T08:00:00Z"
    sent = json.dumps(caller.bodies)
    assert "much higher than 100" in sent and "my stocks" not in sent
    later = schedule(NOW + timedelta(hours=2))
    assert later["thesis"]["considered"] == [
        {"symbol": "QKVQ", "sec": "ok", "skipped": "thesis_paneled_today"}]
    assert all(row["rule"] != THESIS_RULE for row in later["targets"])
    # The gated publisher takes the draft with the panel; once in
    # research_inbox the thesis record loads it as a valid draft.
    retire_ceremony(profile / "host_input" / "FEEDBACK.json")
    publisher = Publisher()
    done = publish_panels(
        profile_root=profile, feedback_path=profile / "host_input" / "FEEDBACK.json",
        state_root=state, now=NOW + timedelta(hours=3), publisher=publisher)
    assert done["action"] == "published"
    draft_name = f"{row['thesis_draft']['record_id']}.json"
    staged = publisher.calls[0]
    assert draft_name in staged and Path(row["record_path"]).name in staged
    inbox = profile / "research_inbox" / "azure-a-analysts"
    inbox.mkdir(parents=True)
    (inbox / draft_name).write_text(json.dumps(staged[draft_name]), encoding="utf-8")
    valid, invalid = load_thesis_drafts(profile)
    assert ([d["draft_id"] for d in valid], invalid) == (
        [row["thesis_draft"]["record_id"]], [])


# Plan item 38, reframed by the 2026-10-28 redesign: a scan finalist (a new
# name) gets a thesis draft in the same shape before any put is considered.
FINALIST_LEAD = "mac-leaps-scan-20261028T083000Z-1"


def finalist_schedule(profile: Path, state: Path, caller, ledger, *, now=NOW,
                      held=("QKVQ",)):
    return run_schedule(
        feedback_path=profile / "host_input" / "FEEDBACK.json",
        profile_root=profile, state_root=state,
        azure={"endpoint": "https://e", "deployment": "gpt-6-astra-analysts",
               "subscription_id": "sub"},
        now=now, caller=caller, fetcher=SecFixture(), ledger=ledger,
        sleeper=lambda _s: None, private_root=state,
        finalist_exclusions_loader=exclusions(held=set(held)),
        thesis_names=0, market_loader=market,
    )


def finalist_profile(tmp_path: Path) -> tuple[Path, Path]:
    profile = tmp_path / "profile"
    write_profile(profile)
    write_scan_lead(profile, FINALIST_LEAD, [
        scan_name("QKVQ", 1), scan_name("AAA", 2), scan_name("CCC", 3),
        scan_name("ZZZ", 4), scan_name("DDD", 5)],
        observed="2026-10-28T08:30:00Z", expires="2026-11-04T08:30:00Z")
    state = tmp_path / "state"
    state.mkdir()
    BudgetLedger.initialize(state / "budget-ledger.jsonl", now=NOW)
    return profile, state


def test_scan_finalists_get_a_thesis_draft_before_any_put(tmp_path: Path) -> None:
    from ops.astra_analysts import WORKER_ID
    from runtime.idea_funnel import SCAN_FINALIST_RULE, finalist_panels
    from runtime.scan_candidates import summarise

    profile, state = finalist_profile(tmp_path)
    ledger = ledger_for_state_root(state, alert_sink=None)
    caller = Caller(thesis_outputs(unresolved_point=False))

    first = finalist_schedule(profile, state, caller, ledger)

    assert first["action"] == "ran"
    # Held names stay excluded and unnamed; a name without an SEC record
    # has no public packet and takes no place in the week's two.
    assert first["finalists"]["considered"] == [
        {"symbol": "AAA", "rank": 2, "selected": True},
        {"symbol": "CCC", "rank": 3, "selected": True},
        {"symbol": "ZZZ", "rank": 4, "skipped": "window_quota"},
        {"symbol": "DDD", "rank": 5, "skipped": "window_quota"},
    ]
    assert first["finalists"]["excluded_held"] == 1
    [row] = first["targets"]
    assert (row["rule"], row["instrument"]) == (SCAN_FINALIST_RULE, "AAA")
    assert row["thesis_draft"]["status"] == "written"
    record = load_inbox_record(Path(row["record_path"]))
    selection = record["selection"]
    assert {key: selection[key] for key in (
        "rule", "trigger_reasons", "scan_lead_record_id", "scan_id",
        "scan_rank", "staleness")} == {
        "rule": SCAN_FINALIST_RULE,
        "trigger_reasons": ["scan_finalist", "never_drafted"],
        "scan_lead_record_id": FINALIST_LEAD,
        "scan_id": "mac-leaps-scan-20261028T083000Z", "scan_rank": 2,
        "staleness": "never_drafted"}
    assert "glad_to_own_strike" not in selection
    assert record["target"]["question"].startswith(
        "Draft a dated thesis for AAA at the 2029-01-19 horizon")
    # The panel lives as long as its draft, never less than its lead.
    assert record["expires_at"] == "2026-11-12T08:00:00Z"
    # A belief, never a sale: no glad-to-own strike reaches a model.
    sent = json.dumps(caller.bodies)
    assert "glad" not in sent.lower() and "$50.00" not in sent
    draft = load_inbox_record(
        state / "outbox" / f"{row['thesis_draft']['record_id']}.json")
    problem, payload = draft_problem(draft)
    assert problem is None
    assert (payload["symbol"], payload["provenance"], draft["worker_id"]) == (
        "AAA", "panel", WORKER_ID)

    # The funnel keeps its link; the candidates view names the draft, and
    # once journaled the name's next step is to adopt or reject it.
    assert finalist_panels([record], NOW)[0]["lead_record_id"] == FINALIST_LEAD
    lead = load_inbox_record(
        profile / "research_inbox" / "mac-leaps-scan" / f"{FINALIST_LEAD}.json")
    journaled = {"record_type": "thesis_draft", "payload": payload}
    view = summarise([journaled], now=NOW, inbox_records=[lead, record])
    aaa = next(row for row in view["candidates"] if row["symbol"] == "AAA")
    assert aaa["panel"]["draft_id"] == payload["draft_id"]
    assert aaa["thesis"] == {"status": "draft", "draft_id": payload["draft_id"]}

    # The next run panels CCC; then the week's two are used.
    second = finalist_schedule(profile, state, caller, ledger,
                               now=NOW + timedelta(hours=2))
    assert [(r["rule"], r["instrument"]) for r in second["targets"]][:1] == [
        (SCAN_FINALIST_RULE, "CCC")]
    third = finalist_schedule(profile, state, caller, ledger,
                              now=NOW + timedelta(hours=4))
    assert third["finalists"]["status"] == "window_quota_used"


def test_a_declined_finalist_takes_no_place_in_the_quota(tmp_path: Path) -> None:
    from ops.analyst_schedule import select_scan_finalists

    profile, state = finalist_profile(tmp_path)
    targets, log = select_scan_finalists(
        profile_root=profile, private_root=state, history=[], now=NOW,
        exclusions=exclusions(held={"QKVQ"}, dispositioned={"AAA"}),
        thesis=lambda target: (None, "results_imminent")
        if target["instrument"] == "ccc" else (target, None))
    assert [t["instrument"] for t in targets] == ["zzz", "ddd"]
    assert log["considered"] == [
        {"symbol": "AAA", "rank": 2, "skipped": "dispositioned_by_host"},
        {"symbol": "CCC", "rank": 3, "skipped": "results_imminent"},
        {"symbol": "ZZZ", "rank": 4, "selected": True},
        {"symbol": "DDD", "rank": 5, "selected": True},
    ]


def test_the_budget_guard_refuses_a_finalist_thesis_panel(tmp_path: Path) -> None:
    profile, state = finalist_profile(tmp_path)
    (state / "budget-config.json").write_text(json.dumps({
        "monthly_hard_stop_eur": "30", "daily_cap_eur": "1.2",
    }))
    caller = Caller({})
    refused = finalist_schedule(
        profile, state, caller, ledger_for_state_root(state, alert_sink=None))
    assert refused["reason"] == "budget_guard_refused"
    assert refused["finalists"]["status"] == "selected"
    [row] = refused["targets"]
    assert (row["rule"], row["skipped"]) == (
        "analyst_schedule_scan_finalist", "analyst_budget_day_cap")
    assert caller.bodies == []
    assert not list((state / "outbox").glob("*.json"))


# European listings (ops/european_evidence.py): synthetic names EUA (results
# on 2026-10-29, as QQY's Q1 to Q3) and EUB, IR sites that refuse automated
# clients, a press site and a filing store that answer, Eurex statistics and
# a public quote in EUR.
EU_FORWARD, EU_DISCOUNT, EU_VOL = 50.0, 0.95, 0.30
EU_EXPIRY = date(2030, 12, 20)


def eu_config(symbol: str, *, press: str) -> dict:
    lower = symbol.lower()
    return {
        "issuer": f"{symbol} AG", "isin": "XX0000000000", "currency": "EUR",
        "venue": "XETRA", "quote_symbol": f"{symbol}.DE", "match": [lower],
        "eurex": {"product": symbol, "product_id": "123",
                  "page": f"https://www.eurex.example/{lower}-options"},
        "evidence": {
            "results_release": [
                {"route": "company_ir", "url": f"https://ir.{lower}.example/results",
                 "follow": True, "results_page": True},
                {"route": "company_press", "url": press, "follow": True},
            ],
            "interim_report": [
                {"route": "company_ir", "url": f"https://ir.{lower}.example/reports",
                 "follow": True},
                {"route": "national_oam", "url": f"https://oam.example/{lower}/interim",
                 "follow": False},
            ],
            "ir_presentation": [
                {"route": "company_ir", "url": f"https://ir.{lower}.example/presentations",
                 "follow": True},
            ],
            "dividend_policy": [
                {"route": "company_ir", "url": f"https://ir.{lower}.example/dividend",
                 "follow": False},
            ],
        },
    }


# Press releases: (path, headline, dateline). Each article page carries its
# own headline and dateline, as media.fixtureqwk-benz.com's do.
EU_ARTICLES = {
    "/article/q3": ("EUA erzielt 1,2 Mrd. EUR EBIT im dritten Quartal",
                    "Stuttgart, 29. Oktober 2026"),
    "/article/deliveries": ("EUA steigert Auslieferungen im dritten Quartal",
                            "Stuttgart, 12. Oktober 2026"),
    "/article/h1": ("EUA: Ergebnis im ersten Halbjahr deutlich verbessert",
                    "Stuttgart, 24. Juli 2026"),
    "/h1": ("EUB half-year results, EBIT margin of 7 percent", "Munich, 30 July 2026"),
}


def eu_listing(*, q3_out: bool) -> str:
    rows = ["/article/deliveries", "/article/h1"]
    if q3_out:
        rows.insert(0, "/article/q3")
    items = "".join(
        f'<li><a href="{path}">{EU_ARTICLES[path][1]} {EU_ARTICLES[path][0]}</a></li>'
        for path in rows)
    return f"<html><body><ul>{items}</ul></body></html>"


def eu_article(path: str) -> str:
    headline, dateline = EU_ARTICLES[path]
    return (f"<html><head><title>{headline} | Press</title></head><body>"
            f"<nav>Press releases Media Contact Login</nav><h1>{headline}</h1>"
            f"<p>{dateline}</p>{IR_HTML}</body></html>")


class EuroFixture:
    """Public European sources for EUA and EUB; the IR sites answer 403, as
    group.fixtureqwk-benz.com does. Anything else goes to the SEC fixture."""

    def __init__(self, *, q3_out: bool = True, currency: str = "EUR"):
        self.q3_out = q3_out
        self.currency = currency
        self.sec = SecFixture()
        self.urls: list[str] = []

    def __call__(self, url: str) -> FetchResult:
        from ops.european_evidence import EUREX_DETAIL_URL, EUREX_OVERVIEW_URL, black76

        self.urls.append(url)
        host = url.split("/")[2]
        if host.startswith("ir.eu"):
            return FetchResult(403, "text/html", b"Forbidden")
        if url == "https://press.eua.example/":
            return FetchResult(200, "text/html", eu_listing(q3_out=self.q3_out).encode())
        if url == "https://press.eub.example/":
            return FetchResult(200, "text/html", (
                '<ul><li><a href="/h1">Munich, 30 July 2026: EUB half-year results, '
                'EBIT margin of 7 percent</a></li></ul>').encode())
        path = "/" + url.split("/", 3)[3] if host.startswith("press.eu") else ""
        if path in EU_ARTICLES:
            return FetchResult(200, "text/html", eu_article(path).encode())
        if host == "oam.example":
            return FetchResult(200, "text/html", (
                "<p>Interim statement for the nine months: revenue of 35.2 billion "
                "euros, operating margin of 6.1 percent, net liquidity of 9.8 "
                "billion euros in the industrial business.</p>").encode())
        if "finance.yahoo.com" in host:
            start = int(datetime(2025, 10, 28, tzinfo=timezone.utc).timestamp())
            return FetchResult(200, "application/json", json.dumps({"chart": {"result": [{
                "meta": {"currency": self.currency, "regularMarketPrice": 50.0,
                         "regularMarketTime": int(datetime(
                             2026, 10, 28, 16, 35, tzinfo=timezone.utc).timestamp())},
                "timestamp": [start + day * 86400 for day in range(260)],
                "indicators": {"quote": [{"close": [40 + day * 0.04 for day in range(260)]}]},
            }]}}).encode())
        header = {"tradingDates": ["28-10-2026 12:00", "27-10-2026 12:00"]}
        if url == EUREX_OVERVIEW_URL.format(product="123", day="20261029"):
            return FetchResult(200, "application/json", json.dumps({"header": header}).encode())
        if url == EUREX_OVERVIEW_URL.format(product="123", day="20261028"):
            return FetchResult(200, "application/json", json.dumps({"header": header, "dataRows": [
                {"date": "20261106", "contractType": "W"},
                {"date": "20261218", "contractType": "M"},
                {"date": "20301220", "contractType": "M"},
                {"date": "20291221", "contractType": "M"},
            ]}).encode())
        if url == EUREX_DETAIL_URL.format(product="123", expiry="20301220", day="20261028"):
            years = (EU_EXPIRY - date(2026, 10, 28)).days / 365
            rows = {side: [
                {"callOrPut": side, "strike": strike, "dSettle": round(black76(
                    EU_FORWARD, strike, years, EU_VOL, EU_DISCOUNT, side == "Call"), 4)}
                for strike in range(30, 85, 5)] for side in ("Call", "Put")}
            return FetchResult(200, "application/json", json.dumps({
                "dataRowsCall": rows["Call"], "dataRowsPut": rows["Put"]}).encode())
        return self.sec(url)


def eu_journal(profile: Path) -> None:
    """Results calendar records (runtime/results_calendar.py): EUA reports
    on 2026-10-29 (its IR calendar), EUB reported 07-30 and reports 11-05."""
    (profile / "audit").mkdir(parents=True, exist_ok=True)
    rows = [
        {"symbol": "EUA", "observed_at": "2026-10-28T20:30:22Z", "reported": [],
         "scheduled": [{"source": "ir_calendar", "date": "2026-10-29",
                        "ref": "https://ir.eua.example/calendar"}]},
        {"symbol": "EUB", "observed_at": "2026-10-28T20:30:22Z",
         "reported": [{"source": "host_reported", "date": "2026-07-30",
                       "ref": "https://ir.eub.example/calendar"}],
         "scheduled": [{"source": "ir_calendar", "date": "2026-11-05",
                        "ref": "https://ir.eub.example/calendar"}]},
    ]
    with (profile / "audit" / "results.jsonl").open("w", encoding="utf-8") as handle:
        for payload in rows:
            handle.write(json.dumps({
                "record_type": "results_calendar",
                "record_id": f"results-calendar:{payload['symbol']}:x",
                "payload": {"schema_version": 1, **payload}}) + "\n")


EU_SOURCES = {
    "EUA": {**eu_config("EUA", press="https://press.eua.example/"), "share_class": "ordinary"},
    "EUB": eu_config("EUB", press="https://press.eub.example/"),
}


def test_european_packet_reads_ir_material_past_a_403_in_the_listing_currency(
    tmp_path: Path,
) -> None:
    from ops.european_evidence import (
        SourceUnavailable, detect_release, european_evidence, european_market)

    fixture = EuroFixture()
    release, attempts = detect_release(EU_SOURCES["EUA"], fetch=fixture, now=NOW)
    # The IR site refuses; the company's press site has the dated release.
    # A deliveries headline is not a results release.
    assert release == {"date": "2026-10-29", "url": "https://press.eua.example/article/q3",
                       "route": "company_press"}
    assert attempts == [{"url": "https://ir.eua.example/results", "kind": "company_ir",
                         "route": "company_ir", "status": "fetch_failed:403"}]
    data = european_market("EUA", EU_SOURCES["EUA"], today=NOW.date(), fetch=fixture)
    # The longest listed monthly Eurex expiry is the horizon; the volatility
    # comes back from the settlement prices through the parity forward.
    assert (data["expiry"], data["currency"], data["spot"]) == ("2030-12-20", "EUR", 50.0)
    assert data["atm_strike"] == 50.0 and abs(data["atm_iv"] - EU_VOL) < 0.002
    assert "forward of 50.00 EUR and a discount factor of 0.9500" in data["excerpt"]
    assert "Last price 50.00 EUR" in data["blocks"][0]["excerpt"]
    with pytest.raises(SourceUnavailable, match="quote_currency_mismatch"):
        european_market("EUA", EU_SOURCES["EUA"], today=NOW.date(),
                        fetch=EuroFixture(currency="USD"))
    built, missing = european_evidence(
        EU_SOURCES["EUA"], fetch=fixture, now=NOW, char_budget=16_000, release=release)
    assert [(s["evidence"], s["route"], s["kind"], s["url"]) for s in built] == [
        ("results_release", "company_press", "company_ir", "https://press.eua.example/article/q3"),
        ("interim_report", "national_oam", "oam_filing", "https://oam.example/eua/interim"),
    ]
    # Every route that failed is recorded with its status; nothing stands
    # in for the presentation and the dividend page the IR site refused.
    assert {(row["url"], row["status"]) for row in missing} == {
        ("https://ir.eua.example/reports", "fetch_failed:403"),
        ("https://ir.eua.example/presentations", "fetch_failed:403"),
        ("https://ir.eua.example/dividend", "fetch_failed:403"),
    }
    target = {"instrument": "eua", "thesis": {
        "symbol": "EUA", "results": {"latest_results_filed": "2026-10-29"},
        "investor_views": [], "prior_thesis": None}}
    packet = build_thesis_packet(target, market=data, now=NOW, fetcher=fixture,
                                 evidence=(built, missing))
    assert [(s["source_id"], s["kind"]) for s in packet["sources"]] == [
        ("S1", "mac_market_data"), ("S2", "mac_market_data"),
        ("S3", "company_ir"), ("S4", "oam_filing")]
    assert packet["sources"][2]["route"] == "company_press"
    assert packet["thesis"]["horizon"] == {
        "expiry": "2030-12-20", "days": 1513, "basis": "longest_listed_eurex_expiry"}
    assert packet["thesis"]["market"]["currency"] == "EUR"
    assert packet["question"].endswith("Share prices in EUR, the listing currency.")
    assert not any(url.startswith("https://www.sec.gov") or "efts.sec.gov" in url
                   for url in fixture.urls)
    assert_public_packet(packet)


def test_target_order_includes_european_names_right_after_their_results(
    tmp_path: Path,
) -> None:
    profile = tmp_path / "profile"
    feedback = json.loads(write_profile(profile).read_text())
    eu_journal(profile)
    state = tmp_path / "state"
    ranking = ["QZXX", "EUA", "QKVQ", "EUB", "XNS", "QWJJ", "AAA"]

    def select(now, fixture):
        return select_thesis_targets(
            profile_root=profile, private_root=tmp_path / "private", state_root=state,
            feedback=feedback, now=now, fetcher=fixture, ranking=lambda _db: ranking,
            european=EU_SOURCES, not_sec=frozenset({"XNS"}),
        )

    # Before the release is out, EUA reports today: a draft now would be
    # stale within hours. EUB reports within 10 trading days.
    early = EuroFixture(q3_out=False)
    targets, log = select(NOW.replace(hour=5), early)
    assert [t["thesis"]["symbol"] for t in targets] == ["QZXX", "QKVQ", "EUB", "AAA"]
    rows = {row["symbol"]: row for row in log["considered"]}
    assert rows["EUA"]["skipped"] == "results_imminent"
    assert rows["EUA"]["release"] == "2026-07-24 company_press"
    # A name the results calendar marks as not an SEC filer is never looked
    # up on EDGAR and takes no slot.
    assert rows["XNS"] == {"symbol": "XNS", "skipped": "no_public_source"}
    assert not any("XNS" in url for url in early.urls)
    eub = targets[2]
    assert eub["thesis"]["results"] == {
        "latest_results_filed": "2026-07-30", "latest_periodic_filed": None,
        "next_expected": "2026-11-05", "next_basis": "ir_calendar"}
    assert eub["thesis"]["currency"] == "EUR" and eub["sec_cik"] is None
    # The release is out (QQY reports Q1 to Q3 on 2026-10-29): the next run
    # targets EUA right after, among the results-near names by exposure.
    later = EuroFixture(q3_out=True)
    targets, log = select(NOW, later)
    assert [t["thesis"]["symbol"] for t in targets] == ["QZXX", "EUA", "QKVQ", "EUB", "AAA"]
    eua = targets[1]
    assert eua["trigger_reasons"] == ["held_thesis", "never_drafted", "results_near"]
    assert eua["thesis"]["results"]["latest_results_filed"] == "2026-10-29"
    assert eua["thesis"]["results"]["next_expected"] is None
    assert eua["thesis"]["release"]["url"] == "https://press.eua.example/article/q3"
    assert eua["thesis"]["basis_filings"] == {"results_date": "2026-10-29"}
    assert eua["european"]["eurex"]["product_id"] == "123"
    # The class held (ordinary, not a preference line) from public identity.
    assert eua["thesis"]["held_listing"] == {
        "ticker": "EUA", "isin": "XX0000000000", "venue": "XETRA", "share_class": "ordinary"}
    # Within the hour the release check is cached: no second fetch.
    fetched = len(later.urls)
    again, _log = select(NOW + timedelta(minutes=20), later)
    assert [t["thesis"]["symbol"] for t in again][:2] == ["QZXX", "EUA"]
    assert not any("press.eua" in url for url in later.urls[fetched:])
    # A draft on the release keeps EUA current until a newer results date.
    write_draft(state, "EUA", {"results_date": "2026-10-29"},
                observed="2026-10-28T07:25:00Z")
    current, log = select(NOW + timedelta(minutes=30), later)
    assert "EUA" not in [t["thesis"]["symbol"] for t in current]
    assert {row["symbol"]: row.get("skipped") for row in log["considered"]}["EUA"] == (
        "thesis_draft_current")
    for row in log["considered"]:
        assert set(row) <= {"symbol", "sec", "source", "release", "skipped",
                            "staleness", "results_near"}


def test_schedule_drafts_a_european_name_from_its_public_sources(tmp_path: Path) -> None:
    from ops.european_evidence import EUREX_DETAIL_URL
    from ops.thesis_targets import thesis_market_loader

    profile = tmp_path / "profile"
    write_profile(profile)
    eu_journal(profile)
    state = tmp_path / "state"
    state.mkdir()
    BudgetLedger.initialize(state / "budget-ledger.jsonl", now=NOW)
    outputs = thesis_outputs(unresolved_point=False)
    outputs["challenger"]["thesis"]["base_drivers"][0] = {
        "driver": "Listed horizon", "source_id": "S2",
        "quote": "Longest listed option expiry 2030-12-20"}
    outputs["repair"] = {
        "scenarios": outputs["challenger"]["thesis"]["scenarios"],
        "scenario_drivers": {"bear": [], "base": [], "bull": []},
        "dividend": None, "edge_vs_market": "", "changes": []}
    caller = Caller(outputs)
    fixture = EuroFixture()
    # The Mac's Flex book shows EUA went ex-dividend in May.
    with sqlite3.connect(tmp_path / "book.sqlite") as book:
        book.execute("CREATE TABLE cash_transactions (symbol, underlying, kind, ex_date, "
                     "date, currency, description)")
        book.execute("INSERT INTO cash_transactions VALUES ('EUA', 'EUA', 'dividend', "
                     "'20260508', '20260512', 'EUR', 'EUA CASH DIVIDEND EUR 1.10 PER SHARE')")
    book.close()
    result = run_schedule(
        feedback_path=profile / "host_input" / "FEEDBACK.json",
        profile_root=profile, state_root=state,
        azure={"endpoint": "https://e", "deployment": "gpt-6-astra-analysts",
               "subscription_id": "sub"},
        now=NOW, caller=caller, fetcher=fixture,
        ledger=ledger_for_state_root(state, alert_sink=None), sleeper=lambda _s: None,
        private_root=tmp_path, finalist_exclusions_loader=exclusions(held={"EUA"}),
        thesis_ranking=lambda _db: ["EUA"],
        market_loader=thesis_market_loader(tmp_path, european=EU_SOURCES, fetcher=fixture),
        thesis_european=EU_SOURCES,
    )
    [row] = result["targets"]
    assert (row["rule"], row["instrument"], row["thesis_draft"]["status"]) == (
        THESIS_RULE, "EUA", "inconsistent")
    record = load_inbox_record(Path(row["record_path"]))
    packet = record["result"]["packet"]
    # The record names the route each source came by and the routes that
    # failed.
    assert [(s["kind"], s.get("route")) for s in packet["sources"]] == [
        ("mac_market_data", None), ("mac_market_data", None),
        ("company_ir", "company_press"), ("oam_filing", "national_oam")]
    assert {"url": "https://ir.eua.example/results", "kind": "company_ir",
            "route": "company_ir", "status": "fetch_failed:403"} in (
        packet["unavailable_sources"])
    assert packet["thesis"]["market"]["currency"] == "EUR"
    assert packet["thesis"]["horizon"]["expiry"] == "2030-12-20"
    assert packet["sources"][1]["url"] == EUREX_DETAIL_URL.format(
        product="123", expiry="20301220", day="20261028")
    assert "Share prices in EUR" in json.dumps(caller.bodies)
    assert "2026-05-08" in row["thesis_draft"]["problems"][0]
    assert "2026-05-08" in json.dumps(caller.bodies)
    assert not list((state / "outbox").glob("thesis-draft-*.json"))


# The QXX page shape (2026-10-29): the IR page links "Quarterly Statement to
# 30 September 2026" to the company-reports index, whose text carries a
# teaser date (08 October 2026), a future download date and older report
# dates. The old parser dated QXX's latest results 2026-10-08 from it.
QXX_IR = "https://www.bmwgroup.com/en/investor-relations.html"
QXX_REPORTS = "https://www.bmwgroup.com/en/investor-relations/company-reports.html"
QXX_PRESS = "https://www.press.bmwgroup.com/global/article/topic/803/corporate"
QXX_STATEMENT = ("https://www.press.bmwgroup.com/global/article/detail/T0459740EN/"
                 "statement-conference-call-quarterly-report-to-30-june-2026")
QXX_STATEMENT_HEADLINE = (
    "Statement Dr. Milan Nedeljkovic, Chairman of the Board of Management of QXX AG, "
    "Conference Call Quarterly Report to 30 June 2026")
QXX_PAGES = {
    QXX_IR: (
        "<html><head><title>Investor Relations | QXX Group</title></head><body>"
        "<h1>Investor Relations</h1><div><p>News 08 October 2026: QXX Group Capital "
        "Markets update</p></div><div><a href=\"/en/investor-relations/company-reports.html\">"
        "Quarterly Statement to 30 September 2026</a><p>Download available on 04 November "
        "2026.</p></div></body></html>"),
    QXX_REPORTS: (
        "<html><head><title>QXX Group Company Reports | QXX Group</title></head><body>"
        "<h1>QXX Group Company Reports.</h1><p>News 08 October 2026: QXX Group Capital "
        "Markets update.</p><h2>QXX Group quarterly reports/statements.</h2>"
        "<h3>Quarterly Statement to 30 September 2026.</h3><p>All facts and figures in our "
        "latest report. Download available on 04 November 2026.</p>"
        "<h3>QXX Group Report 2025.</h3><p>Download possible from 12 March 2026.</p>"
        "</body></html>"),
    QXX_PRESS: (
        "<html><body><ul><li><a href=\"/global/article/detail/T0461724EN/"
        "qxx-group-records-third-quarter-growth\">Tue Oct 13 11:00:00 CEST 2026 Press "
        "Release QXX Group records third-quarter growth in Europe and the US</a></li>"
        f"<li><a href=\"{QXX_STATEMENT}\">{QXX_STATEMENT_HEADLINE}</a></li></ul></body></html>"),
    QXX_STATEMENT: (
        f"<html><head><title>{QXX_STATEMENT_HEADLINE} | QXX Group PressClub</title></head>"
        f"<body><h1>{QXX_STATEMENT_HEADLINE}</h1><p>Thu Jul 30 08:37:53 CEST 2026 Speech</p>"
        "<p>Group revenues in the second quarter reached 33.9 billion euros and the EBT "
        "margin was 7.9 percent, with free cash flow in the Automotive segment of 1.9 "
        "billion euros.</p></body></html>"),
    "https://www.eqs-news.com/": "<html><body><h1>EQS News</h1></body></html>",
}


def pages_fetcher(pages):
    def fetch(url: str) -> FetchResult:
        if url in pages:
            return FetchResult(200, "text/html; charset=utf-8", pages[url].encode())
        return FetchResult(404, "text/html", b"")
    return fetch


def test_bmw_release_date_comes_from_the_release_never_an_index_page() -> None:
    from ops.european_evidence import (
        load_european_sources, detect_release, release_document)

    qxx = load_european_sources()["QXX"]
    release, attempts = detect_release(qxx, fetch=pages_fetcher(QXX_PAGES), now=NOW)
    # The PressClub statement on the quarterly report carries its own stamp.
    assert release == {"date": "2026-07-30", "url": QXX_STATEMENT, "route": "company_press"}
    # The company-reports index is refused, not dated 2026-10-08.
    assert {"url": QXX_REPORTS, "kind": "company_ir", "route": "company_ir",
            "status": "not_a_results_release"} in attempts
    page = FetchResult(200, "text/html", QXX_PAGES[QXX_REPORTS].encode())
    assert release_document(page, html_text(page.body, page.content_type),
                            order=None, today=NOW.date()) == (None, "not_a_results_release")


ALLIANZ_REPORTS = (
    "<html><head><title>Half-year Report | FixtureQkj</title></head><body>"
    "<h1>Half-year Report</h1><p>The FixtureQkj Group Half-year Report 2026 was released on "
    "August 7, 2026.</p><table>"
    + "".join(
        f"<tr><td><a href=\"/results/{year}-2q/{year}-2q-interim-report.pdf\">Half-year "
        f"Report {year}</a></td><td>August {day}, {year}</td></tr>"
        for year, day in ((2026, 7), (2025, 7), (2024, 8), (2023, 10)))
    + "</table></body></html>")


def test_a_list_of_publications_is_never_a_release() -> None:
    from ops.european_evidence import item_dates, release_document

    # FixtureQkj's half-year report page: a results heading over a list of
    # reports and their dates (2026-10-29, when fixtureqkj.com answered).
    page = FetchResult(200, "text/html", ALLIANZ_REPORTS.encode())
    assert release_document(page, html_text(page.body, page.content_type),
                            order=None, today=NOW.date()) == (None, "listing_page")
    # A stamp may run into the next word; a slash date reads only one way
    # unless the site's order is configured.
    assert item_dates("10/29/2026Press Release") == [date(2026, 10, 29)]
    assert item_dates("10/09/2026 Press Release") == []
    assert item_dates("10/09/2026 Press Release", "mdy") == [date(2026, 10, 9)]


def test_no_configured_european_source_dates_a_release_from_an_index() -> None:
    from ops.european_evidence import detect_release, load_european_sources

    # Every route page of every configured name is an index with a teaser
    # date, linking a results-sounding page that is itself a list: no
    # release and no date, for any name.
    listing = (
        "<html><head><title>Results and reports</title></head><body><h1>Results and "
        "reports</h1><ul>"
        + "".join(f"<li><a href=\"/q{q}-{year}\">Q{q} {year} results</a> {day}.{month}.{year}"
                  "</li>" for q, year, day, month in (
                      (3, 2026, 29, 10), (2, 2026, 30, 7), (1, 2026, 29, 4)))
        + "</ul></body></html>")
    index = ("<html><head><title>Investor Relations</title></head><body><h1>Investor "
             "Relations</h1><p>News 08.10.2026: capital markets update</p>"
             "<a href=\"/results-q3-2026\">Q3 2026 results and interim statement</a>"
             "</body></html>")

    sources = load_european_sources()
    assert len(sources) >= 9
    for name, config in sources.items():
        pages = {}
        for routes in config["evidence"].values():
            for route in routes:
                pages[route["url"]] = index
                origin = "/".join(route["url"].split("/")[:3])
                pages[f"{origin}/results-q3-2026"] = listing
                for q, year in ((3, 2026), (2, 2026), (1, 2026)):
                    pages[f"{origin}/q{q}-{year}"] = listing
        release, attempts = detect_release(config, fetch=pages_fetcher(pages), now=NOW)
        assert release is None, name
        assert {row["status"] for row in attempts} <= {
            "not_a_results_release", "listing_page", "no_matching_link"}, name


def test_a_release_cached_by_the_old_parser_is_checked_again(tmp_path: Path) -> None:
    from ops.european_evidence import load_european_sources
    from ops.thesis_targets import EUROPEAN_CACHE, european_release

    state = tmp_path / "state"
    state.mkdir()
    # What the scheduler held on 2026-10-29 06:25Z, from the old parser.
    (state / EUROPEAN_CACHE).write_text(json.dumps({"names": {"QXX": {
        "checked_at": "2026-10-29T06:25:11Z",
        "release": {"date": "2026-10-08", "route": "company_ir", "url": QXX_REPORTS},
    }}}), encoding="utf-8")
    release, _attempts = european_release(
        state, "QXX", load_european_sources()["QXX"], events=(), upcoming=(),
        fetcher=pages_fetcher(QXX_PAGES), now=NOW)
    assert release["date"] == "2026-07-30"
    cached = json.loads((state / EUROPEAN_CACHE).read_text())["names"]["QXX"]
    assert cached["release"]["date"] == "2026-07-30" and cached["parser"] >= 2


# The first panel thesis draft (QQY, 2026-10-29): the bull analyst priced
# bear 35, base 86, bull 130 in its summary; the challenger set the three
# prices to the packet's option-implied 25th, 50th and 90th percentiles.
QQY_QUANTILES = {"p10": 23.0, "p25": 34.62, "p50": 54.55, "p75": 85.93, "p90": 129.37}
QQY_PACKET = {"thesis": {
    "horizon": {"expiry": "2030-12-20", "days": 1513},
    "market": {"spot": 68.45, "atm_iv": 0.331, "realized_vol": 0.296,
               "quantiles": QQY_QUANTILES},
}}
QQY_SIDES = {
    "bull": {"summary": (
        "Analyst-assigned scenarios, all in EUR per share and excluding dividends: bear "
        "€35, 25% probability, assuming 2030 adjusted operating margin of 2-3% and "
        "annual Automotive net cash flow of €0-2 billion; base €86, 45%, assuming "
        "margin of 4-5% and cash flow of €3-6 billion; bull €130, 30%, assuming margin "
        "of 6%."), "gaps": [
        "The sources do not supply an EPS or share-count bridge to derive €35, €86 or "
        "€130 fundamentally."], "scenario": {"price_at_horizon": 130.0, "drivers": []}},
    "bear": {"summary": "The bear scenario is EUR 34.62 per share, the supplied lower "
                        "quartile.", "gaps": [],
             "scenario": {"price_at_horizon": 34.62, "drivers": []}},
}


def vow_thesis(prices=(34.62, 54.55, 129.37), odds=(0.3, 0.45, 0.25), rationale=""):
    return {"scenarios": {
        name: {"probability": p, "price_at_horizon": price, "rationale": rationale}
        for name, p, price in zip(("bear", "base", "bull"), odds, prices)},
        "edge_vs_market": "no edge", "checks": []}


def test_mac_checks_catch_a_scenario_set_that_restates_the_market() -> None:
    from ops.astra_analysts import scenario_consistency

    copied, base, bands = scenario_consistency(QQY_PACKET, QQY_SIDES, vow_thesis())
    assert copied == (
        "Mac check: the bear price 34.62 is the option-implied p25, base price 54.55 is "
        "the option-implied p50, bull price 129.37 is the option-implied p90 of the "
        "market source: a restatement of the market, not a valuation.")
    # The bull's 35 and 130 round the draft's prices; its base of 86 does not.
    assert base == "Mac check: the bull analyst prices the base at 86.00; the draft's base is 54.55."
    assert bands == (
        "Mac check: read as bands, the scenarios imply a lognormal with mean 67.28 "
        "against a last price of 68.45 and a spread of 26.5% a year against 33.1% "
        "at-the-money implied and 29.6% one-year realized; band fit error 12.3%.")
    # Prices from a stated frame that the panel quotes the same way: only
    # the band reading. A price near a percentile (86 against 85.93) is not
    # a copy.
    framed = vow_thesis(prices=(30.0, 86.0, 140.0), odds=(0.3, 0.45, 0.25),
                        rationale="base 86 EUR at 7x EPS of about 12")
    agreeing = {
        "bull": {"summary": "bear €30, base €86, bull €140", "gaps": [],
                 "scenario": {"price_at_horizon": 140.0, "drivers": []}},
        "bear": {"summary": "The bear scenario is EUR 30.40.", "gaps": [],
                 "scenario": {"price_at_horizon": 30.0, "drivers": []}},
    }
    [only] = scenario_consistency(QQY_PACKET, agreeing, framed)
    assert only.startswith("Mac check: read as bands") and "mean 82.70" in only


def test_quoted_scenario_prices_are_share_prices_only() -> None:
    from ops.astra_analysts import quoted_scenario_prices

    text = ("base case assumes €3\u20136 billion net cash flow, a bull case margin of 6%, "
            "bear €35, base EUR 86.50 and the bull scenario is 130 EUR; base 1,77 Mrd. €")
    assert quoted_scenario_prices(text, spot=68.45) == [
        ("bear", 35.0), ("base", 86.5), ("bull", 130.0)]
    # A range of amounts is not a price even where a share costs as much.
    assert quoted_scenario_prices("the base keeps €3-6bn of cash flow", spot=4.0) == []
    # Nor is a band's edge.
    assert quoted_scenario_prices("Bear band below $469.80; bull band from $939.60",
                                  spot=616.26) == []


def test_the_challenger_reconciles_the_analysts_scenarios_and_checks_its_own(
    tmp_path: Path,
) -> None:
    from ops.astra_analysts import (
        THESIS_CHALLENGER_SCHEMA, challenger_claims, ground_side, parse_side)

    target = hood_target(tmp_path)
    packet = build_thesis_packet(target, market=market("QKVQ", NOW.date()), now=NOW,
                                 fetcher=SecFixture())
    sources = {source["source_id"]: source for source in packet["sources"]}
    outputs = thesis_outputs()
    sides = {role: ground_side(role, parse_side(json.dumps(outputs[role])), sources)
             for role in ("bull", "bear")}
    claims = challenger_claims(sides["bull"], sides["bear"])
    # Each side's scenario reaches the challenger, its drivers by the
    # challenger's own claim ids; a driver on no verified claim does not.
    assert claims["bull"]["scenario"] == {"price_at_horizon": 160.0, "drivers": [
        {"driver": "Revenue growth near 8 percent a year", "claim_id": "bull-1"},
        {"driver": "Our 300 shares double by then", "claim_id": "bull-1"}]}
    assert claims["bear"]["scenario"]["price_at_horizon"] == 60.0
    body = build_request("challenger", packet, max_output_tokens=10,
                         reasoning_effort="low", claims=claims)
    assert '"scenario": {"drivers"' in body["input"]
    for role in ("bull", "bear", "challenger"):
        text = build_request(role, packet, max_output_tokens=10, reasoning_effort="low",
                             claims=claims if role == "challenger" else None)["instructions"]
        assert "Never use a percentile of the option-implied distribution" in text
        assert "band's average price" in text
    assert "the base is your central case" in body["instructions"]
    assert "checks" in body["text"]["format"]["schema"]["properties"]["thesis"]["required"]
    assert THESIS_CHALLENGER_SCHEMA["properties"]["checks"]["items"]["required"] == [
        "change", "finding", "topic"]
    plain = build_request("bull", {**packet, "thesis": None}, max_output_tokens=10,
                          reasoning_effort="low")
    assert "option-implied" not in plain["instructions"]
    # Room for that work: the thesis challenger's output cap, and with it
    # its read timeout, are larger than an event panel's.
    from ops.analyst_budget import BudgetConfig
    from ops.astra_analysts import model_timeout_seconds, panel_estimates
    thesis_caps = panel_estimates(packet, config=BudgetConfig())["caps"]
    event_caps = panel_estimates({**packet, "thesis": None}, config=BudgetConfig())["caps"]
    assert (thesis_caps["challenger"], event_caps["challenger"]) == (16000, 10000)
    assert model_timeout_seconds(thesis_caps["challenger"]) == 920
    # The challenger's checks become the draft's challenger points.
    outputs["challenger"]["thesis"]["checks"] = [
        {"topic": "tail calibration", "finding": "The bands imply 26% a year against "
         "40% implied.", "change": "Widened the bull band to 175."},
        {"topic": "valuation bridge", "finding": "No share count in the sources.",
         "change": ""}]
    record = thesis_panel(tmp_path / "panel", outputs)
    points = draft_record(tmp_path / "panel", record["result"]["thesis_draft"])[
        "result"]["challenger"]["points"]
    assert points[1:] == [
        "Checked tail calibration: The bands imply 26% a year against 40% implied. "
        "Changed: Widened the bull band to 175.",
        "Checked valuation bridge: No share count in the sources."]


# The 8-K Meta filed on 2026-10-21 (items 1.01, 2.02, 8.01, 9.01), on a
# synthetic name: a one-for-one distribution of a new non-voting class,
# dated by the restated charter's effective date in the sentence before.
ACTION_8K = ("0000000022-26-000095", "8-K", "2026-10-21", "hood-8k-action.htm", "1.01,8.01,9.01")
ACTION_HTML = (
    "<p>On October 19, 2026, the Board approved an amended and restated certificate of "
    "incorporation (the \u201cRestated Charter\u201d). The Company expects to file the "
    "Restated Charter with the Secretary of State of the State of Delaware on or about "
    "October 21, 2026 with an effective date of January 19, 2027.</p><p>Also on October "
    "19, 2026, in connection with the Recapitalization, the Board declared a one-time stock "
    "dividend of one share of the Company\u2019s non-voting Class C common stock for each "
    "share of the Company's outstanding Class A common stock and Class B common stock (the "
    "\u201cStock Dividend\u201d), contingent upon the effectiveness of the Restated "
    "Charter.</p><p>We may effect a reverse stock split in the future if required.</p>")
ACTION_URL = archive(22, ACTION_8K[0], ACTION_8K[3])
ACTION_ID = "QKVQ-2027-01-stock_distribution"


class ActionFixture(SecFixture):
    """QKVQ's SEC record with one more 8-K: the Class C distribution."""

    def __call__(self, url: str) -> FetchResult:
        if url == SEC_SUBMISSIONS_URL.format(cik=22):
            self.urls.append(url)
            rows = [ACTION_8K, *FILINGS["QKVQ"][1]]
            return FetchResult(200, "application/json", json.dumps({
                "investorWebsite": "ir.hood.example", "website": "",
                "filings": {"recent": {
                    key: [row[index] for row in rows] for index, key in enumerate((
                        "accessionNumber", "form", "filingDate", "primaryDocument", "items"))
                }}}).encode())
        if url == ACTION_URL:
            self.urls.append(url)
            return FetchResult(200, "text/html", ACTION_HTML.encode())
        return super().__call__(url)


def action_target(tmp_path: Path, fixture: SecFixture | None = None) -> dict:
    profile = tmp_path / "profile"
    if not (profile / "host_input").exists():
        write_book(tmp_path / "private")
        write_profile(profile)
    feedback = json.loads((profile / "host_input" / "FEEDBACK.json").read_text())
    targets, _log = select_thesis_targets(
        profile_root=profile, private_root=tmp_path / "private",
        state_root=tmp_path / "state", feedback=feedback, now=NOW,
        fetcher=fixture or ActionFixture(), ranking=lambda _db: ["QKVQ"],
    )
    return targets[0]


def test_action_text_reads_announcements_not_mentions() -> None:
    from ops.corporate_action_sources import actions_from_text

    [action] = actions_from_text(html_text(ACTION_HTML.encode(), "text/html"), symbol="QKVQ",
                                 announced=date(2026, 10, 21), source=ACTION_URL)
    assert {key: action[key] for key in ("action_id", "kind", "ratio", "expected_by")} == {
        "action_id": ACTION_ID, "kind": "stock_distribution",
        "ratio": {"receive": 1, "per": 1, "of": "non-voting Class C common stock"},
        "expected_by": "2027-01-19"}
    # The quote is the announcing sentence and the one that dates it.
    assert action["quote"].startswith("Also on October 19, 2026")
    assert action["quote"].endswith("with an effective date of January 19, 2027.")
    [split] = actions_from_text(
        "The Board approved a 2-for-1 stock split. Shares will begin trading on a "
        "split-adjusted basis on March 3, 2027.", symbol="ABC",
        announced=date(2026, 10, 21), source="https://x.example/")
    assert (split["action_id"], split["ex_date"], split["post_per_pre"]) == (
        "ABC-2027-03-split", "2027-03-03", 2.0)
    # A possibility and a past split a report recalls are not announcements.
    assert actions_from_text(
        "We may effect a reverse stock split if required. Following the 2:1 share split "
        "in 2014, the share count doubled.", symbol="ABC", announced=date(2026, 10, 21),
        source="https://x.example/") == []


def test_an_announced_share_distribution_reaches_every_role_with_its_source(
    tmp_path: Path,
) -> None:
    from ops.astra_analysts import THESIS_CHALLENGER_SCHEMA

    fixture = ActionFixture()
    target = action_target(tmp_path, fixture)
    cache = json.loads((tmp_path / "state" / "thesis-calendar.json").read_text())
    assert cache["version"] == 3
    action = {"action_id": ACTION_ID, "kind": "stock_distribution",
              "description": "one share of the Company\u2019s non-voting Class C common "
                             "stock for each share",
              "ratio": {"receive": 1, "per": 1, "of": "non-voting Class C common stock"},
              "expected_by": "2027-01-19", "announced": "2026-10-21", "source": ACTION_URL}
    packet = build_thesis_packet(target, market=market("QKVQ", NOW.date()), now=NOW,
                                 fetcher=fixture)
    assert packet["thesis"]["corporate_actions"] == [action]
    # The announcing sentences are a quotable SEC source of their own,
    # after the regular ones (their ids stay put) and beyond their cap.
    assert [(s["source_id"], s["kind"], s.get("evidence")) for s in packet["sources"]] == [
        ("S1", "sec_companyfacts", None), ("S2", "mac_market_data", None),
        ("S3", "sec_filing", None), ("S4", "sec_filing", None),
        ("S5", "sec_filing", "corporate_action")]
    block = packet["sources"][4]
    assert block["url"] == ACTION_URL
    assert "stock dividend of one share" in block["excerpt"]
    assert "effective date of January 19, 2027" in block["excerpt"]
    assert "reverse stock split" not in block["excerpt"]
    for role in ("bull", "bear", "challenger"):
        body = build_request(role, packet, max_output_tokens=10, reasoning_effort="low",
                             claims={"bull": {}, "bear": {}} if role == "challenger" else None)
        assert ACTION_ID in body["input"]
        assert "share basis" in body["instructions"]
    side = build_request("bull", packet, max_output_tokens=10, reasoning_effort="low")
    assert "share_basis" in side["text"]["format"]["schema"]["properties"]["scenario"]["required"]
    assert THESIS_CHALLENGER_SCHEMA["properties"]["share_basis"]["required"] == ["as_of", "note"]
    # The profile's own record of the action (runtime/corporate_actions.py
    # load_actions) wins and keeps the 8-K's quote; a malformed one is
    # dropped there.
    (tmp_path / "profile" / "corporate_actions.json").write_text(json.dumps({"actions": [{
        "action_id": "QKVQ-2027-01-class-c", "symbol": "QKVQ", "kind": "stock_distribution",
        "description": "one Class C share per Class A or B share", "post_per_pre": 2,
        "expected_by": "2027-01-19", "announced": "2026-10-21",
        "source": "https://investor.hood.example/class-c", "observed_at": "2026-10-29",
        "deliverable": None}, {"action_id": "QKVQ-2027-02-split", "symbol": "QKVQ",
                               "kind": "split", "description": "no date or source"}]}))
    recorded = build_thesis_packet(action_target(tmp_path), market=market("QKVQ", NOW.date()),
                                   now=NOW, fetcher=fixture)
    assert [(row["action_id"], row.get("post_per_pre")) for row in
            recorded["thesis"]["corporate_actions"]] == [("QKVQ-2027-01-class-c", 2)]
    assert recorded["sources"][4]["url"] == ACTION_URL


def test_a_calendar_cached_before_actions_were_read_is_read_again(tmp_path: Path) -> None:
    from ops.thesis_targets import load_calendars

    state = tmp_path / "state"
    state.mkdir()
    (state / "thesis-calendar.json").write_text(json.dumps({
        "date": NOW.date().isoformat(), "names": {"QKVQ": {"status": "ok", "cik": 22}}}))
    names = load_calendars(state, ["QKVQ"], fetcher=ActionFixture(), today=NOW.date())
    assert [row["action_id"] for row in names["QKVQ"]["corporate_actions"]] == [ACTION_ID]


QYKX_ACTION = {"action_id": "QYKX-2027-01-stock_distribution", "kind": "stock_distribution",
               "description": "one share of non-voting Class C common stock for each share",
               "expected_by": "2027-01-19", "announced": "2026-10-21",
               "source": "https://www.sec.gov/Archives/edgar/data/1/x/meta-8k.htm"}
QYKX_PACKET = {"as_of": "2026-10-29T10:25:22Z", "thesis": {
    "horizon": {"expiry": "2029-01-19", "days": 813},
    "market": {"spot": 616.26, "atm_iv": 0.38, "realized_vol": 0.428, "quantiles": {}},
    "corporate_actions": [QYKX_ACTION]}}
QYKX_BASIS = {"as_of": "2026-10-29", "note": (
    "Per Class A share as listed on 2026-10-29, before the January 2027 Class C "
    "distribution: one such share is one Class A and one Class C share at the horizon.")}


def meta_sides(bear_driver: str, bull_driver: str) -> dict:
    def side(name: str, price: float, driver: str) -> dict:
        return {"summary": "", "gaps": [], "claims": [
            {"claim_id": f"{name}-1", "model_claim_id": "c1", "grounded": True,
             "url": "https://www.sec.gov/x"}],
            "scenario": {"price_at_horizon": price,
                         "drivers": [{"driver": driver, "claim_id": "c1"}]}}
    return {"bear": side("bear", 308.24, bear_driver), "bull": side("bull", 1284.61, bull_driver)}


def meta_thesis(*, basis=None, checks=()) -> dict:
    return {"scenarios": {
        name: {"probability": p, "price_at_horizon": price, "rationale": rationale}
        for name, p, price, rationale in (
            ("bear", 0.45, 308.24, "Bear band below $469.80, 45% probability."),
            ("base", 0.35, 710.18, "8% EPS growth at 24x."),
            ("bull", 0.20, 1284.61, "Bull at 40x."))},
        "edge_vs_market": (
            "The probability-weighted price is $644.19, 4.5% above $616.26. At the common "
            "$469.80/$939.60 edges the supplied lognormal gives approximately "
            "46.2%/37.3%/16.5% market-model band odds, versus 45%/35%/20% here."),
        "checks": list(checks), "share_basis": basis or {"as_of": "", "note": ""}}


def test_mac_flags_a_share_basis_left_unstated_and_odds_the_text_contradicts() -> None:
    from ops.astra_analysts import scenario_consistency

    # The QYKX draft of 2026-10-29: its drivers gave the bear 55% and the
    # bull 30% where its table had 0.45 and 0.20, and it priced pre-
    # distribution earnings without saying which share its prices were per.
    sides = meta_sides(
        "Bear band: $0\u2013below $500 at 2029-01-19, with 55% subjective probability. "
        "EPS frame: FY2025 $23.49 compounded at -5% annually.",
        "Bull band probability 30%, with a $939.60 inclusive lower boundary and $1,284.61 "
        "conditional average; boundary equals FY2025 EPS $23.49\u00d740.")
    checks = [{"topic": "Bear scenario's weakest driver", "finding": "A -10% annual EPS "
               "decline is a stress assumption.", "change": "assign 45% downside probability"}]
    found = scenario_consistency(QYKX_PACKET, sides, meta_thesis(checks=checks))
    assert found[:3] == [
        "Mac check: QYKX-2027-01-stock_distribution changes the per-share basis before "
        "the horizon; the draft does not state its share basis.",
        "Mac check: the bull driver gives the bull a 30% probability; the draft's bull p "
        "is 0.20.",
        "Mac check: the bear driver gives the bear a 55% probability; the draft's bear p "
        "is 0.45."]
    assert len(found) == 4 and found[3].startswith("Mac check: read as bands")
    # Odds that agree within rounding, market odds, and a stated basis: only
    # the band reading.
    agreeing = meta_sides("Bear band below $500, 45.2% probability.", "Bull band odds 20%.")
    [only] = scenario_consistency(QYKX_PACKET, agreeing, meta_thesis(basis=QYKX_BASIS))
    assert only.startswith("Mac check: read as bands")
    # A note that does not place the prices before or after the action is
    # no basis; an action already past is not ahead of the prices.
    vague = meta_thesis(basis={"as_of": "2026-10-29", "note": "Per share."})
    assert scenario_consistency(QYKX_PACKET, agreeing, vague)[0].startswith(
        "Mac check: QYKX-2027-01-stock_distribution")
    past = {**QYKX_PACKET, "thesis": {**QYKX_PACKET["thesis"], "corporate_actions": [
        {**QYKX_ACTION, "expected_by": "2026-09-30"}]}}
    assert len(scenario_consistency(past, agreeing, vague)) == 1


def test_the_draft_states_the_share_basis_or_its_open_points_lead_with_it(
    tmp_path: Path,
) -> None:
    outputs = thesis_outputs()
    record = thesis_panel(tmp_path / "unstated", outputs,
                          target=action_target(tmp_path / "unstated"), fixture=ActionFixture())
    pointer = record["result"]["thesis_draft"]
    flag = (f"Mac check: {ACTION_ID} changes the per-share basis before the horizon; the "
            "draft does not state its share basis.")
    assert pointer["consistency"][0] == flag
    assert pointer["status"] == "inconsistent"
    assert f"consistency: {flag}" in pointer["problems"]
    assert not list((tmp_path / "unstated" / "state" / "outbox").glob("thesis-draft-*.json"))
    outputs["challenger"]["thesis"]["share_basis"] = {
        "as_of": "2026-10-29", "note": "Per Class A share before the Class C distribution: "
        "one such share is one Class A and one Class C share at the horizon."}
    record = thesis_panel(tmp_path / "stated", outputs,
                          target=action_target(tmp_path / "stated"), fixture=ActionFixture())
    pointer = record["result"]["thesis_draft"]
    assert flag not in pointer["consistency"]
    # The thesis record's own share_basis (runtime/theses.py), which
    # runtime/corporate_actions.py reads the prices by.
    result = draft_record(tmp_path / "stated", pointer)["result"]
    assert result["share_basis"] == outputs["challenger"]["thesis"]["share_basis"]
    assert result["market_contrast_note"] == "Slightly more upside than the market prices."


def test_a_european_release_announcing_a_split_reaches_the_packet(tmp_path: Path) -> None:
    from ops.european_evidence import european_evidence, european_market

    class SplitFixture(EuroFixture):
        def __call__(self, url: str) -> FetchResult:
            if url.split("/")[2] == "oam.example":
                self.urls.append(url)
                return FetchResult(200, "text/html", (
                    "<p>Interim statement for the nine months: revenue of 35.2 billion "
                    "euros, operating margin of 6.1 percent.</p><p>The Supervisory Board "
                    "approved a 2-for-1 share split. The new shares will begin trading on a "
                    "split-adjusted basis on 10 June 2027.</p>").encode())
            return super().__call__(url)

    fixture = SplitFixture()
    data = european_market("EUA", EU_SOURCES["EUA"], today=NOW.date(), fetch=fixture)
    built, missing = european_evidence(EU_SOURCES["EUA"], fetch=fixture, now=NOW,
                                       char_budget=16_000, symbol="EUA")
    target = {"instrument": "eua", "thesis": {
        "symbol": "EUA", "results": {"latest_results_filed": "2026-10-29"},
        "investor_views": [], "prior_thesis": None}}
    packet = build_thesis_packet(target, market=data, now=NOW, fetcher=fixture,
                                 evidence=(built, missing))
    assert packet["thesis"]["corporate_actions"] == [{
        "action_id": "EUA-2027-06-split", "kind": "split", "description": "2-for-1 split",
        "ratio": {"receive": 2, "per": 1, "of": "EUA common stock"}, "post_per_pre": 2.0,
        "ex_date": "2027-06-10", "source": "https://oam.example/eua/interim"}]
    # Quoted from the interim report's own source, not a second copy.
    [interim] = [s for s in packet["sources"] if s["url"] == "https://oam.example/eua/interim"]
    assert "approved a 2-for-1 share split" in interim["excerpt"]
    assert_public_packet(packet)


# The QQQQ draft the host rejected on 2026-10-30
# (thesis-draft-qqqq-20261030T062530Z): the challenger moved the bear to
# 110.88 while the bear analyst's driver still derived 184.80 inside a
# 160 to 210 band. Synthetic numbers of the same shape.
QQQQ_BEAR_DRIVER = (
    "Terminal valuation assumption: 10\u00d7 diluted EPS, versus 13.42\u00d7 the same "
    "annualized EPS at the supplied current price. $18.48 \u00d7 10 = $184.80, the assumed "
    "average within the $160\u2013$210 unfavorable band.")


def adbe_content(bear_price=110.88, note_mean="302.16", bear_driver=QQQQ_BEAR_DRIVER) -> dict:
    def driver(claim: str) -> dict:
        return {"claim": claim, "source": "https://www.sec.gov/x", "observed_at": "2026-10-30"}
    return {"symbol": "QQQQ", "horizon": "2029-01-19", "scenarios": {
        "bear": {"p": 0.3, "price": bear_price, "drivers": [
            driver("Starting annualized diluted EPS for Q3 FY2026: $4.62 \u00d7 4 = $18.48 "
                   "per currently listed share."), driver(bear_driver)]},
        "base": {"p": 0.45, "price": 290.7, "drivers": [
            driver("Starting annualized GAAP diluted EPS is $4.62 \u00d7 4 = $18.48."),
            driver("Apply an analyst-selected 14\u00d7 terminal equity P/E, versus "
                   "approximately 13.42\u00d7 the $18.48 run-rate EPS at the supplied "
                   "$248.05 price.")]},
        "bull": {"p": 0.25, "price": 463.63, "drivers": [
            driver("Terminal GAAP P/E of 18\u201322 times projected EPS defines the "
                   "$417.26\u2013$509.99 band; 20 times gives its modeled average of "
                   "$463.63.")]}},
        "market_contrast_note": (
            f"The probability-weighted band mean is ${note_mean}, above the $248.05 last "
            "price. At the same $200 and $375 band edges, the option-implied lognormal "
            "gives approximately 51.5%/31.2%/17.3%.")}


def test_self_consistency_catches_the_adbe_contradiction() -> None:
    from ops.draft_consistency import check_draft

    result = check_draft(adbe_content())
    assert result["status"] == "failed"
    assert [(row["check"], row["scenario"], row["where"]) for row in result["problems"]] == [
        ("derivation", "bear", "scenarios.bear.drivers[1]"),
        ("band", "bear", "scenarios.bear.drivers[1]"),
        ("mean", None, "market_contrast_note")]
    assert result["problems"][0]["detail"] == (
        "derives the bear price as $18.48 \u00d7 10 = $184.80, but the bear price is 110.88")
    assert result["problems"][1]["detail"].endswith("the bear price 110.88 lies outside it")
    assert result["problems"][2]["detail"] == (
        "states a probability-weighted mean of 302.16, but the sum of p times price is 279.99")
    # The internally consistent set the host computed passes: bear 184.80,
    # mean 302.16.
    assert check_draft(adbe_content(bear_price=184.8))["status"] == "passed"
    # Probabilities that do not sum to one fail (and so does the mean the
    # note states for the old ones).
    broken = adbe_content(bear_price=184.8)
    broken["scenarios"]["bull"]["p"] = 0.3
    assert [row["check"] for row in check_draft(broken)["problems"]] == [
        "probability_sum", "mean"]
    # A stated product that is wrong is a contradiction even when it is not
    # the price.
    wrong = adbe_content(bear_price=184.8, bear_driver=(
        "Terminal EPS of $18.48 \u00d7 10 = $194.80 sets the bear average."))
    assert check_draft(wrong)["problems"][0]["detail"] == (
        "states $18.48 \u00d7 10 = $194.80, but the product is 184.80")


def test_self_consistency_does_not_read_ambiguous_prose_as_a_contradiction() -> None:
    from ops.draft_consistency import check_draft

    prose = [
        # A product whose result is EPS, revenue or a multiple, not a price.
        "Starting EPS of $4.62 \u00d7 4 = $18.48 per share, an annualization.",
        "Revenue of $6.76 billion \u00d7 4 = $27.04 billion of run-rate sales.",
        # No equals sign: a multiple and an amount, not a stated derivation.
        "A 10\u00d7 multiple on $18.48 would put the price near $185.",
        # Part of a larger expression.
        "Book value of $20.76 + 2 \u00d7 3 = $26.76 per share average.",
        # A band of another quantity, a market band, a band with no band word.
        "Cash flow of $3\u20136 billion a year in the unfavorable band.",
        "The option-implied band runs from $150 to $350.",
        "In a recession the shares could trade at $120\u2013$140.",
        # A sentence naming two scenarios belongs to neither.
        "The bull band starts where the bear band ends, $200\u2013$375.",
        # A product the sentence gives to another scenario, which agrees.
        "The bull average is $23.181312 \u00d7 20 = $463.63.",
    ]
    content = adbe_content(bear_price=184.8, bear_driver=prose[0])
    content["scenarios"]["bear"]["drivers"] = [
        {"claim": text, "source": "https://www.sec.gov/x", "observed_at": "2026-10-30"}
        for text in prose]
    # Nothing is a problem. The book-value sum is evaluated (right, and not
    # a price); the revenue product with words inside cannot be read and is
    # listed, so the draft passes with it unchecked, not as checked.
    assert check_draft(content) == {
        "version": 6, "status": "passed_with_unchecked",
        "checks": ["derivation", "band", "mean", "probability_sum",
                   "dividend", "scenario_consistency"], "problems": [],
        "unchecked": [
            {"where": "scenarios.bear.drivers[1]",
             "text": "Revenue of $6.76 billion \u00d7 4 = $27.04 billion of run-rate sales."}]}


def test_an_inconsistent_panel_draft_is_repaired_once_before_it_is_written(
    tmp_path: Path,
) -> None:
    outputs = thesis_outputs(odds=(0.25, 0.5, 0.25), prices=(40.0, 105.0, 160.0))
    # The bear analyst derived 60 inside a 55 to 65 band; the challenger
    # moved the bear to 40 and the analyst's driver stayed.
    outputs["bear"]["scenario"]["drivers"] = [{
        "driver": "Terminal EPS of $6.00 \u00d7 10 = $60.00, the assumed average within the "
                  "$55\u2013$65 unfavorable band.", "claim_id": "c1"}]
    outputs["repair"] = {
        "scenarios": outputs["challenger"]["thesis"]["scenarios"],
        "scenario_drivers": {"bear": [{
            "driver": "Cash falls: terminal EPS of $5.00 \u00d7 8 = $40.00, the bear band "
                      "average.", "source_id": "S3", "quote": BEAR_QUOTE}],
            "base": [], "bull": []},
        "edge_vs_market": "The probability-weighted mean is $102.50.",
        "changes": ["Bear drivers now derive the bear price of 40.00."]}
    record = thesis_panel(tmp_path, outputs)
    pointer = record["result"]["thesis_draft"]
    assert pointer["status"] == "written"
    check = pointer["self_consistency"]
    assert (check["status"], check["remedy"]) == ("passed", "repaired")
    assert check["runs"][0]["problems"] == [
        "consistency: Mac check: the bear analyst prices the bear at 60.00; "
        "the draft's bear is 40.00.",
        "scenarios.bear.drivers[0]: derives the bear price as $6.00 \u00d7 10 = $60.00, but "
        "the bear price is 40.00",
        "scenarios.bear.drivers[0]: states the bear band as $55\u2013$65, but the bear "
        "price 40.00 lies outside it"]
    assert check["runs"][1] == {"status": "passed", "problems": [], "unchecked": []}
    assert check["repair_changes"] == ["Bear drivers now derive the bear price of 40.00."]
    draft = draft_record(tmp_path, pointer)
    # The check's record rides beside the draft's provenance.
    assert draft["request"]["provenance"] == "panel"
    assert draft["request"]["self_consistency"] == check
    result = draft["result"]
    assert [row["claim"] for row in result["scenarios"]["bear"]["drivers"]] == [
        "Cash falls: terminal EPS of $5.00 \u00d7 8 = $40.00, the bear band average."]
    assert result["market_contrast_note"] == "The probability-weighted mean is $102.50."
    # The repair read the draft, the thesis and the contradictions.
    roles = [attempt["role"] for attempt in record["request"]["attempts"]]
    assert roles[-1] == "repair"
    assert draft_skip_reason(draft, now=NOW + timedelta(hours=1)) is None


def test_a_draft_still_inconsistent_after_its_repair_is_not_written(tmp_path: Path) -> None:
    outputs = thesis_outputs(odds=(0.25, 0.5, 0.25), prices=(40.0, 105.0, 160.0))
    outputs["bear"]["scenario"]["drivers"] = [{
        "driver": "Terminal EPS of $6.00 \u00d7 10 = $60.00, the assumed average within the "
                  "$55\u2013$65 unfavorable band.", "claim_id": "c1"}]
    outputs["repair"] = {
        "scenarios": outputs["challenger"]["thesis"]["scenarios"],
        "scenario_drivers": {"bear": [], "base": [], "bull": []},
        "edge_vs_market": "", "changes": []}
    record = thesis_panel(tmp_path, outputs)
    pointer = record["result"]["thesis_draft"]
    assert (pointer["status"], pointer["record_id"]) == ("inconsistent", None)
    assert pointer["self_consistency"]["remedy"] == "repaired"
    assert [run["status"] for run in pointer["self_consistency"]["runs"]] == [
        "failed", "failed"]
    assert any(problem.startswith("scenarios.bear.drivers[0]: derives the bear")
               for problem in pointer["problems"])
    assert list((tmp_path / "state" / "outbox").glob("thesis-draft-*.json")) == []
    # The repair's output stays in the panel record for a later reread.
    assert pointer["repair_output"]["scenarios"]["bear"]["price_at_horizon"] == 40.0


def test_a_written_draft_that_contradicts_itself_is_not_published(tmp_path: Path) -> None:
    record = thesis_panel(tmp_path, thesis_outputs())
    pointer = record["result"]["thesis_draft"]
    assert (pointer["self_consistency"]["status"], pointer["self_consistency"]["remedy"]) == (
        "passed", "none")
    draft = draft_record(tmp_path, pointer)
    assert draft_skip_reason(draft, now=NOW + timedelta(hours=1)) is None
    draft["result"]["scenarios"]["bear"]["drivers"].append({
        "claim": "$7.00 \u00d7 10 = $70.00 is the bear average.",
        "source": draft["result"]["scenarios"]["bear"]["drivers"][0]["source"],
        "observed_at": "2026-10-29"})
    assert draft_skip_reason(draft, now=NOW + timedelta(hours=1)) == (
        "thesis_draft_self_inconsistent")


def test_public_dividend_terms_reach_every_role_and_a_repair_can_save_the_panel(
    tmp_path: Path,
) -> None:
    flex = [FlexDividend("QKVQ", date(2026, 5, 14), 4.4, "USD", date(2026, 5, 19))]
    fact = public_facts(flex, "QKVQ", NOW.date())[0]
    target = with_flex_dividend(hood_target(tmp_path / "input"), flex, NOW.date())
    packet = build_thesis_packet(target, market=market("QKVQ", NOW.date()),
                                 now=NOW, fetcher=SecFixture())
    for role in ("bull", "bear", "challenger"):
        body = build_request(
            role, packet, max_output_tokens=10, reasoning_effort="low",
            claims={"bull": {}, "bear": {}} if role == "challenger" else None)
        payload = json.loads(body["input"])["packet"]
        assert payload["dividend_facts"] == [fact]
        assert payload["held_listing"] == {"ticker": "QKVQ"}
        assert "book.sqlite" not in body["input"]
        assert "2026-05-19" not in body["input"]
    outputs = thesis_outputs(odds=(0.25, 0.5, 0.25))
    outputs["repair"] = {
        "scenarios": {
            **outputs["challenger"]["thesis"]["scenarios"],
            "base": {"probability": 0.5, "price_at_horizon": 110.0,
                     "rationale": "Reconsidered the dividend-supported valuation."}},
        "scenario_drivers": {
            name: [{"driver": f"{name} valuation reconsidered with the known cash dividend.",
                    "source_id": "S3", "quote": BULL_QUOTE}]
            for name in ("bear", "base", "bull")},
        "dividend": {"ex_date": fact["ex_date"], "per_share": fact["per_share"],
                     "later_ex_dates": [], "currency": fact["currency"],
                     "source_id": fact["source_id"], "quote": fact["quote"],
                     "share_class": "common", "period": "Declared 2026 payment"},
        "edge_vs_market": "Known payment is historical, not an automatic future payout.",
        "changes": ["Reconsidered every scenario with the dated dividend evidence."]}
    record = thesis_panel(tmp_path / "panel", outputs, flex=flex)
    pointer = record["result"]["thesis_draft"]
    assert pointer["status"] == "written"
    assert pointer["self_consistency"]["remedy"] == "repaired"
    assert [row["status"] for row in pointer["self_consistency"]["runs"]] == [
        "failed", "passed"]
    assert [row["role"] for row in record["request"]["attempts"]].count("repair") == 1
    draft = draft_record(tmp_path / "panel", pointer)
    assert draft["result"]["scenarios"]["base"]["price"] == 110.0
    assert draft["result"]["dividend"]["ex_dates"] == [
        {"date": "2026-05-14", "per_share": 4.4}]
    assert draft["request"]["dividend_facts"] == [fact]
    assert "dividend_dropped" not in draft["result"]
    assert draft_skip_reason(draft, now=NOW) is None
    # Merely attaching a dividend while retaining every old driver is held.
    outputs["repair"]["scenario_drivers"] = {"bear": [], "base": [], "bull": []}
    partial = thesis_panel(tmp_path / "partial", outputs, flex=flex)["result"]["thesis_draft"]
    assert partial["status"] == "inconsistent"
    assert "reconsider every scenario" in partial["problems"][-1]


@pytest.mark.parametrize("quote", [
    "We have never paid any cash dividends. Earnings were USD 4.40 per share.",
    "Earnings were USD 4.40 per share.",
])
def test_invented_dividend_for_a_nonpayer_is_repaired_or_held(
    tmp_path: Path, quote: str,
) -> None:
    fixture = SecFixture(IR_HTML.replace("</body>", f"<p>{quote}</p></body>"))
    outputs = thesis_outputs()
    outputs["challenger"]["thesis"]["dividend"] = {
        "per_share_per_year": 4.4, "currency": "USD", "share_class": "common",
        "period": "2026", "source_id": "S3", "quote": quote}
    held = thesis_panel(tmp_path / "held", outputs, fixture)
    pointer = held["result"]["thesis_draft"]
    assert pointer["status"] == "inconsistent"
    assert "dividend" in pointer["problems"][0]
    assert not list((tmp_path / "held" / "state" / "outbox").glob("thesis-draft-*.json"))
    outputs["repair"] = {
        "scenarios": outputs["challenger"]["thesis"]["scenarios"],
        "scenario_drivers": {
            name: [{"driver": f"{name} valuation excludes the unsupported dividend.",
                    "source_id": "S3", "quote": quote}]
            for name in ("bear", "base", "bull")},
        "dividend": None, "edge_vs_market": "No dividend is supported by the evidence.",
        "changes": ["Removed the invented dividend and reconsidered the scenarios."]}
    saved = thesis_panel(tmp_path / "repaired", outputs, fixture)
    pointer = saved["result"]["thesis_draft"]
    assert pointer["status"] == "written"
    assert "dividend" not in draft_record(tmp_path / "repaired", pointer)["result"]
    assert [row["role"] for row in saved["request"]["attempts"]].count("repair") == 1


def test_legacy_or_newly_contradicted_dividend_draft_is_held_by_publisher(
    tmp_path: Path, monkeypatch,
) -> None:
    from ops import publish_analyst_panels
    from ops.thesis_draft import build_draft_record

    record = thesis_panel(tmp_path, thesis_outputs())
    pointer = record["result"]["thesis_draft"]
    draft = draft_record(tmp_path, pointer)
    flex = [FlexDividend("QKVQ", date(2026, 5, 14), 4.4, "USD", None)]
    facts = public_facts(flex, "QKVQ", NOW.date())
    assert draft_skip_reason(draft, now=NOW, dividend_facts=facts) == (
        "thesis_draft_dividend_inconsistent")
    draft["result"]["dividend_dropped"] = (
        "panel said non-payer, but a public dividend record shows ex-date 2026-05-14")
    assert draft_skip_reason(draft, now=NOW) == "thesis_draft_dividend_inconsistent"
    assert build_draft_record(
        draft["result"], worker_id=draft["worker_id"], provenance="panel",
        now=NOW)[0] is None
    # Even removing the old warning cannot bypass the publisher's fresh facts.
    monkeypatch.setattr(publish_analyst_panels, "read_private", lambda _root: flex)
    profile = tmp_path / "profile"
    retire_ceremony(profile / "host_input" / "FEEDBACK.json")
    publisher = Publisher()
    decision = publish_panels(
        profile_root=profile, feedback_path=profile / "host_input" / "FEEDBACK.json",
        state_root=tmp_path / "state", now=NOW + timedelta(hours=1), publisher=publisher)
    row = next(row for row in decision["records"] if row["record_id"] == draft["record_id"])
    assert row["skipped"] == "thesis_draft_dividend_inconsistent"
    assert all(f"{draft['record_id']}.json" not in call for call in publisher.calls)
    log = (tmp_path / "state" / "publish-log.jsonl").read_text()
    assert "thesis_draft_dividend_inconsistent" in log


def test_dividend_fact_dates_cannot_be_projected_or_changed() -> None:
    from ops.draft_consistency import check_draft

    facts = public_facts(
        [FlexDividend("AAA", date(2026, 5, 14), 4.4, "EUR", None)], "AAA", NOW.date())
    fact = facts[0]
    value = _dividend_row({
        "source_id": "D1", "quote": fact["quote"], "currency": "EUR",
        "ex_date": "2027-05-14", "per_share": 4.4, "later_ex_dates": []})
    assert verified_dividend(value, {}, "2026-10-29", facts)[1] == (
        "the ex-date differs from the cited dividend fact")
    value = _dividend_row({
        "source_id": "D1", "quote": fact["quote"], "currency": "EUR",
        "per_share_per_year": 4.4})
    assert verified_dividend(value, {}, "2026-10-29", facts)[0] is None
    content = {"dividend": {"currency": "EUR",
                           "ex_dates": [{"date": fact["ex_date"], "per_share": 9.9}]}}
    assert check_draft(content, dividend_facts=facts)["status"] == "failed"
    assert public_facts(None, "AAA", NOW.date()) == []
    upcoming = FlexDividend("AAA", date(2026, 12, 1), 0.8, "EUR", None)
    target = with_flex_dividend({"instrument": "AAA", "thesis": {}}, [upcoming], NOW.date())
    assert target["thesis"]["dividend_facts"][0]["ex_date"] == "2026-12-01"
    assert "flex_dividend_ex_date" not in target["thesis"]
    unknown_amount = public_facts(
        [FlexDividend("AAA", date(2026, 5, 14), None, "EUR", None)], "AAA", NOW.date())
    assert "per_share" not in unknown_amount[0]
    assert check_draft({}, dividend_facts=unknown_amount)["status"] == "failed"


@pytest.mark.parametrize("contradiction", ["dividend", "anchor"])
def test_repair_budget_refusal_holds_without_an_extra_model_call(
    tmp_path: Path, monkeypatch, contradiction: str,
) -> None:
    from ops.analyst_budget import BudgetExceeded

    reserve = BudgetLedger.reserve
    attempts = []

    def bounded(self, **kwargs):
        attempts.append(kwargs["role"])
        if kwargs["role"] == "repair":
            raise BudgetExceeded("day_cap")
        return reserve(self, **kwargs)

    monkeypatch.setattr(BudgetLedger, "reserve", bounded)
    flex = ([FlexDividend("QKVQ", date(2026, 5, 14), 4.4, "USD", None)]
            if contradiction == "dividend" else None)
    outputs = thesis_outputs(prices=(60.0, 105.0, 300.0) if contradiction == "anchor"
                              else (60.0, 105.0, 160.0))
    record = thesis_panel(tmp_path, outputs, flex=flex)
    pointer = record["result"]["thesis_draft"]
    assert pointer["status"] == "inconsistent"
    assert pointer["self_consistency"]["repair_error"] == "day_cap"
    assert pointer["self_consistency"]["remedy"] == "repair_failed"
    assert attempts == ["bull", "bear", "challenger", "repair"]
    assert [row["role"] for row in record["request"]["attempts"]] == [
        "bull", "bear", "challenger"]
    assert not list((tmp_path / "state" / "outbox").glob("thesis-draft-*.json"))


def test_analyst_anchor_mismatch_is_repaired_once_or_held_with_its_flag(tmp_path: Path) -> None:
    outputs = thesis_outputs(odds=(0.25, 0.5, 0.25), prices=(60.0, 105.0, 300.0))
    flag = "Mac check: the bull analyst prices the bull at 160.00; the draft's bull is 300.00."
    held = thesis_panel(tmp_path / "held", outputs)["result"]["thesis_draft"]
    assert held["status"] == "inconsistent"
    assert flag in held["consistency"]
    assert f"consistency: {flag}" in held["problems"]
    assert [row["status"] for row in held["self_consistency"]["runs"]] == ["failed", "failed"]
    assert not list((tmp_path / "held" / "state" / "outbox").glob("thesis-draft-*.json"))

    outputs["repair"] = {
        "scenarios": {**outputs["challenger"]["thesis"]["scenarios"],
                      "bull": {"probability": 0.25, "price_at_horizon": 180.0,
                               "rationale": "The sourced bridge supports the changed price."}},
        "scenario_drivers": {
            "bear": [], "base": [],
            "bull": [{"driver": "$10.00 x 18 = $180.00 is the bull average.",
                      "source_id": "S3", "quote": BULL_QUOTE}]},
        "edge_vs_market": "The corrected upside is less than the first draft assumed.",
        "dividend": None, "checks": [],
        "share_basis": {"as_of": "2026-10-29", "note": "Per listed common share."},
        "changes": ["Replaced the unsupported bull price with a sourced numeric bridge."]}
    record = thesis_panel(tmp_path / "repaired", outputs)
    pointer = record["result"]["thesis_draft"]
    assert pointer["status"] == "written"
    assert pointer["self_consistency"]["runs"][0]["problems"] == [f"consistency: {flag}"]
    assert pointer["self_consistency"]["runs"][1]["status"] == "passed"
    assert [row["role"] for row in record["request"]["attempts"]].count("repair") == 1
    draft = draft_record(tmp_path / "repaired", pointer)
    assert draft["result"]["scenarios"]["bull"]["price"] == 180.0
    assert not any("analyst prices" in text for text in draft["result"]["challenger"]["unresolved"])
    assert draft_skip_reason(draft, now=NOW) is None

    # A generic sourced sentence cannot erase the still-unexplained anchor gap.
    outputs["repair"]["scenario_drivers"]["bull"][0]["driver"] = "Revenue grew."
    unsupported = thesis_panel(tmp_path / "unsupported", outputs)["result"]["thesis_draft"]
    assert unsupported["status"] == "inconsistent"
    assert any("draft's bull is 180.00" in text for text in unsupported["consistency"])
    # Restoring the original anchor is also a valid correction.
    outputs["repair"]["scenarios"]["bull"]["price_at_horizon"] = 160.0
    restored = thesis_panel(tmp_path / "restored", outputs)["result"]["thesis_draft"]
    assert restored["status"] == "written"


def test_legacy_mac_failure_flags_block_writing_and_publication(tmp_path: Path) -> None:
    from ops.draft_consistency import check_draft
    from ops.thesis_draft import build_draft_record

    record = thesis_panel(tmp_path, thesis_outputs())
    draft = draft_record(tmp_path, record["result"]["thesis_draft"])
    assert check_draft(draft["result"])["status"] == "passed"
    flag = "Mac check: the bull analyst prices the bull at 160.00; the draft's bull is 300.00."
    draft["result"]["challenger"]["unresolved"].insert(0, flag)
    draft["result"]["scenarios"]["bull"]["price"] = 300.0
    assert check_draft(draft["result"])["problems"][0]["detail"] == flag
    assert draft_skip_reason(draft, now=NOW) == "thesis_draft_self_inconsistent"
    written, problems = build_draft_record(
        draft["result"], worker_id=draft["worker_id"], provenance="panel", now=NOW)
    assert written is None
    assert f"consistency: {flag}" in problems



def test_self_consistency_checks_both_ends_of_a_range_and_lists_what_it_cannot_read() -> None:
    from ops.draft_consistency import check_draft

    # The QXX panel draft of 2026-10-30: a range operand and a range result
    # ("0.90-1.10 x EUR 81.38 = EUR 73.24-89.52", en dashes in the source).
    # #776 read "1.10 x 81.38 = 73.24" and refused a consistent draft.
    content = adbe_content(bear_price=184.8)
    content["scenarios"]["bull"]["drivers"] = [{
        "claim": "Favorable valuation band: 0.90\u20131.10 \u00d7 EUR 81.38 = EUR "
                 "73.24\u201389.52; assumed symmetric band average EUR 463.63.",
        "source": "https://www.sec.gov/x", "observed_at": "2026-10-30"}]
    assert check_draft(content)["status"] == "passed"
    for text in ("0.90-1.10 x EUR 81.38 = EUR 73.24-89.52.",
                 "$18.48 \u00d7 18 to 22 = $332.64 to $406.56."):
        content["scenarios"]["bull"]["drivers"][0]["claim"] = text
        assert check_draft(content)["status"] == "passed", text
    # Each end is checked: a wrong high end is a problem.
    content["scenarios"]["bull"]["drivers"][0]["claim"] = (
        "0.90\u20131.10 \u00d7 EUR 81.38 = EUR 73.24\u201399.52.")
    [row] = check_draft(content)["problems"]
    assert row["detail"] == ("states 0.90\u20131.10 \u00d7 EUR 81.38 = EUR 73.24\u201399.52, "
                             "but the product is 73.24 to 89.52")
    # A range against a single number cannot be read: listed, not refused.
    content["scenarios"]["bull"]["drivers"][0]["claim"] = (
        "0.90\u20131.10 \u00d7 EUR 81.38 = EUR 81.38 on average.")
    result = check_draft(content)
    assert (result["status"], result["problems"]) == ("passed_with_unchecked", [])
    # A derivation inside a larger expression ("$184.80 + 0") is not
    # checked, so the draft does not report a plain pass: the bear at 110.88
    # beside it stays visible as unchecked.
    hidden = adbe_content(bear_price=110.88, note_mean="279.99", bear_driver=(
        "Terminal valuation: $18.48 \u00d7 10 = $184.80 + 0, the assumed bear average."))
    result = check_draft(hidden)
    assert result["status"] == "passed_with_unchecked"
    assert result["unchecked"] == [{
        "where": "scenarios.bear.drivers[1]",
        "text": "$18.48 \u00d7 10 = $184.80 + 0"}]


def test_a_draft_the_host_rejected_makes_the_name_due_again(tmp_path: Path) -> None:
    # QQY and QYKX on 2026-10-29: the host rejected each panel draft, and the
    # schedule kept skipping both as thesis_draft_current.
    write_book(tmp_path / "private")
    profile = tmp_path / "profile"
    feedback = json.loads(write_profile(profile).read_text())
    state = tmp_path / "state"
    write_draft(state, "CCC", {"periodic_accession": "0000000055-26-000030",
                               "results_accession": "0000000055-26-000029"})

    def select(now=NOW):
        return select_thesis_targets(
            profile_root=profile, private_root=tmp_path / "private", state_root=state,
            feedback=feedback, now=now, fetcher=SecFixture(),
            ranking=lambda _db: ["CCC"])

    targets, log = select()
    assert targets == [] and log["considered"][0]["skipped"] == "thesis_draft_current"
    (profile / "audit").mkdir(exist_ok=True)
    with (profile / "audit" / "theses.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"record_type": "thesis_draft_review", "payload": {
            "draft_id": "thesis-draft-ccc-x", "symbol": "CCC", "verdict": "rejected",
            "reason": "The bear, base and bull prices are copied from the option-implied "
                      "percentiles. My 500 shares are not the point."}}) + "\n")
    [target], log = select()
    assert target["trigger_reasons"] == ["held_thesis", "rejected_retry"]
    # The challenger revises that draft knowing why it was rejected; words
    # that fail the private-text filters are left out.
    prior = target["thesis"]["prior_thesis"]
    assert prior["id"] == "thesis-draft-ccc-x"
    assert prior["host_rejection"] == {
        "draft_id": "thesis-draft-ccc-x",
        "reason": "The bear, base and bull prices are copied from the option-implied "
                  "percentiles. [...]"}
    assert_public_packet({"thesis": {"prior_thesis": prior}})
    assert "host_rejection" in THESIS_TASKS["challenger"]
    # Still once a day: a draft written today is not redone today.
    write_draft(state, "CCC", {"periodic_accession": "0000000055-26-000030",
                               "results_accession": "0000000055-26-000029"},
                observed=NOW.isoformat().replace("+00:00", "Z"))
    assert select()[1]["considered"][0]["skipped"] == "thesis_paneled_today"


def test_a_results_release_filed_under_its_own_name_is_found() -> None:
    from ops.astra_analysts import results_release_url

    def index(names):
        def fetch(url: str) -> FetchResult:
            assert url == SEC_FILING_INDEX_JSON_URL.format(cik=66, folder="000006626000042")
            return FetchResult(200, "application/json", json.dumps(
                {"directory": {"item": [{"name": name} for name in names]}}).encode())
        return fetch

    # QKW, QZWK and QYZW filed their 2026-10-27 releases so; the packets of a
    # post-results refresh had no release.
    assert results_release_url(66, "0000066-26-000042", index([
        "0000066-26-000042-index.html", "R1.htm", "a2026q3earningsrelease.htm",
        "qkw-20261027.htm"])) == archive(66, "0000066-26-000042", "a2026q3earningsrelease.htm")
    # An exhibit 99 file still comes first, 99.1 before 99.2.
    assert results_release_url(66, "0000066-26-000042", index([
        "q3earningsrelease.htm", "x-ex99-2.htm", "x-ex99-1.htm"])).endswith("x-ex99-1.htm")
    # Nothing named as a release: none.
    assert results_release_url(66, "0000066-26-000042", index([
        "0000066-26-000042-index.html", "R1.htm", "qkw-20261027.htm"])) is None



def test_self_consistency_reads_a_band_only_beside_its_band_word() -> None:
    from ops.draft_consistency import check_draft

    # The QYZW panel of 2026-10-30 was refused for a "base band" of $1.25 to
    # $5.00: an EPS annualization in a sentence that also named the band,
    # then, after the repair, "$1.25 ... and $5.00 annualized EPS". Both are
    # amounts of something else; a band the sentence says it replaces is not
    # the scenario's either.
    content = adbe_content(bear_price=184.8)
    content["scenarios"]["base"]["drivers"] = [{"claim": text, "source": "https://www.sec.gov/x",
                                                "observed_at": "2026-10-30"} for text in (
        "Earnings and valuation: mechanically annualize quarterly diluted EPS of $1.25 to "
        "$5.00, assume no subsequent EPS growth, and apply an assumed 12\u00d7 P/E to obtain "
        "the $60 central band average.",
        "The base driver's $1.25 quarterly EPS and $5.00 annualized EPS are earnings inputs, "
        "not a price band.",
        "Replaced the stale $30\u2013$42 band and its $4.00 \u00d7 9 = $36.00 average with "
        "the thesis band.")]
    assert check_draft(content)["problems"] == []
    # A band beside its band word still counts, with "between ... and" too.
    for text in ("The central band lies between $160 and $210.",
                 "At 2029-01-19, band $160 to below $210; assumed conditional average."):
        content["scenarios"]["base"]["drivers"][0]["claim"] = text
        [row] = check_draft(content)["problems"]
        assert (row["check"], row["scenario"]) == ("band", "base"), text



def test_self_consistency_evaluates_quotients_and_sums_of_numbers() -> None:
    from ops.draft_consistency import check_draft

    # The QQY panel draft of 2026-10-30 (thesis-draft-vow-20261030T140603Z):
    # the bear analyst's dividend bridge "EUR 3.12 / 0.08 = EUR 39 average"
    # beside a bear price of 26.00. #781 listed the quotient as unchecked and
    # the draft was published.
    content = adbe_content(bear_price=184.8)
    content["scenarios"]["bear"]["drivers"][1]["claim"] = (
        "Dividend-capitalization frame: 8% required yield; EUR 3.12 / 0.08 = EUR 39 "
        "average, with EUR 32.50-45.50 endpoints.")
    [row] = check_draft(content)["problems"]
    assert row["detail"] == ("derives the bear price as EUR 3.12 / 0.08 = EUR 39, but the "
                             "bear price is 184.80")
    # Sums, quotients, percentages and parentheses of numbers are checked.
    for text, status in (
            ("($17.85 + $17.95) / 2 = $17.90 guidance midpoint.", "passed"),
            ("EUR 58.02 + 1.00 \u00d7 (EUR 81.38 \u2212 EUR 58.02) = EUR 81.38.", "passed"),
            ("$17.90 \u00d7 80% = $14.32 terminal EPS.", "passed"),
            ("($17.85 + $17.95) / 2 = $18.90 guidance midpoint.", "failed")):
        content["scenarios"]["bear"]["drivers"][1]["claim"] = text
        assert check_draft(content)["status"] == status, text
    # Arithmetic that runs into words is not read: "$2.155bn quarterly
    # revenue x 4 x 0.90^2" is not "4 x 0.90^2" (QWQQ, 2026-10-30).
    content["scenarios"]["bear"]["drivers"][1]["claim"] = (
        "Bear revenue: $2.155bn quarterly revenue \u00d7 4 \u00d7 0.90\u00b2 = $6.9822bn.")
    result = check_draft(content)
    assert (result["status"], result["problems"]) == ("passed_with_unchecked", [])


def test_market_and_replaced_words_reach_only_their_own_clause() -> None:
    from ops.draft_consistency import check_draft

    # Adversarial round 3 (2026-10-30): ", whereas the market disagrees"
    # added to the QQQQ sentence dropped its band and its derivation, and
    # the contradictory draft passed.
    content = adbe_content(note_mean="279.99", bear_driver=(
        "$18.48 \u00d7 10 = $184.80, the assumed average within the $160\u2013$210 "
        "unfavorable band, whereas the market disagrees."))
    assert [row["check"] for row in check_draft(content)["problems"]] == [
        "derivation", "band"]
    content["scenarios"]["bear"]["drivers"][1]["claim"] = (
        "The bear band is $160\u2013$210, rather than the analyst view.")
    assert [row["check"] for row in check_draft(content)["problems"]] == ["band"]
    # A band its own clause calls implied, or replaced, is still not read.
    for text in ("Our bear band is $0 to below $200 versus an implied band of $150\u2013$350.",
                 "Replaced the stale bear $160\u2013$210 band with the thesis band $0 to "
                 "below $200."):
        content["scenarios"]["bear"]["drivers"][1]["claim"] = text
        assert check_draft(content)["problems"] == [], text
