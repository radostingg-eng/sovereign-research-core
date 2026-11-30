"""Mac event-probability feed (#416 brain review item 7).

Fixtures in runtime/fixtures/event_probabilities: the ForecastEx files are
real responses recorded on 2026-10-28 (00:05 UTC) and trimmed to a few
products; the Kalshi file is synthetic (kalshi.com is blocked here) and says
so in its ``_fixture_note``. No test touches the network.
"""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

# Operator tooling (ops/) is not part of the shared core; these tests run where it is installed.
feed = pytest.importorskip("ops.event_probabilities")
from runtime.event_probabilities import (
    EVENT_PROBABILITIES_ORIGIN,
    NEXT_RUN_KEY,
    attach_next_run_pointer,
)
from runtime.idea_funnel import inbox_leads, lead_symbol
from runtime.research_inbox import research_inbox_summary, validate_inbox_record
from runtime.test_calibration_dataset import resolved_forecast

FIXTURES = Path(__file__).parent / "fixtures" / "event_probabilities"
NOW = datetime(2026, 10, 28, 0, 30, tzinfo=timezone.utc)
NEXT_RUN = {
    "candidates": [{"kind": "premium", "id": "premium-QXVY"}],
    "roll_queue": [{"underlying": "QZJ", "options": "puts"}],
    "duties": [{"id": "new_name_slot", "suggestions": [
        {"symbol": "GNRC", "lead_record_id": "azure-a-discovery-1"}]}],
    "premium_hints": [{"type": "covered_call_capacity", "underlying": "QZXX"}],
    "risk_flags": [{"type": "short_put_deep_itm", "underlying": "QJK"}],
    "open_cards": [{"subject": "hood"}],
}


def fixture(name):
    return (FIXTURES / name).read_bytes()


def scoped_map(*, kalshi_enabled=False, series=("FFDEC", "FES", "TROPA", "CPIC")):
    event_map, _sha = feed.load_map()
    rows = [row for row in event_map["series"]
            if row["source"] == "kalshi" or row["series"] in series]
    sources = json.loads(json.dumps(event_map["sources"]))
    sources["kalshi"]["enabled"] = kalshi_enabled
    return {**event_map, "series": rows, "sources": sources}




class Transport:
    """Recorded ForecastEx responses; a missing one is an HTTP 500."""

    def __init__(self, *, prices=True, kalshi=None):
        self.calls = []
        self.prices = prices
        self.kalshi = kalshi

    def __call__(self, url):
        self.calls.append(url)
        parts = urlsplit(url)
        query = parse_qs(parts.query)
        if parts.hostname == "forecastex.com":
            if parts.path == "/api/download" and self.prices:
                if query["date"] == ["20261027"]:
                    return fixture("forecastex_prices_20261027.csv")
            if parts.path == "/api/contracts":
                path = FIXTURES / f"forecastex_contracts_{query['productId'][0]}.json"
                if path.exists():
                    return path.read_bytes()
        if parts.hostname == "api.elections.kalshi.com" and self.kalshi:
            return self.kalshi(url)
        raise feed.SourceUnavailable("http_500", url)


def run(event_map, transport, next_run=NEXT_RUN):
    return feed.fetch_record(
        event_map=event_map, map_sha256="0" * 64, next_run=next_run,
        now=NOW, transport=transport, sleep=lambda _s: None)


def markets(record):
    return {row["market_id"]: row for row in record["result"]["markets"]}


# --------------------------------------------------------------- parsing

def test_forecastex_daily_file_keeps_yes_rows_with_aware_close_times():
    rows = feed.parse_forecastex_prices(
        fixture("forecastex_prices_20261027.csv").decode())
    dec = rows["FFDEC_120926_E0"]
    assert dec["settlement"] == 0.22 and dec["open_interest"] == 94609
    assert dec["volume"] == 0 and dec["price_date"] == "2026-10-27"
    assert dec["close_time"].utcoffset() == timedelta(hours=-6)
    # A blank settlement price stays unknown rather than becoming zero.
    assert rows["CPIC_1126_1.9"]["settlement"] is None
    assert all("_" in key for key in rows)


def test_forecastex_contract_questions_lose_their_tag_parentheses():
    rows, next_page = feed.parse_forecastex_contracts(
        fixture("forecastex_contracts_FFDEC.json"))
    by_id = {row["contract"]: row for row in rows}
    assert by_id["FFDEC_120926_E0"]["question"] == (
        "Will the Fed leave the rate unchanged in December 2026?")
    assert next_page is None
    # The API's naive times are ForecastEx's Chicago wall clock.
    assert by_id["FFDEC_120926_E0"]["close_time"].isoformat() == (
        "2026-12-09T13:00:00-06:00")


def test_kalshi_probability_is_the_yes_bid_ask_mid_and_reads_legacy_cents():
    rows, cursor = feed.parse_kalshi_markets(
        fixture("kalshi_markets_KXFEDDECISION.synthetic.json"),
        series="KXFEDDECISION", theme="fed_path")
    by_id = {row.contract: row for row in rows}
    hold = by_id["KXFEDDECISION-26DEC-H0"]
    assert (hold.implied_probability, hold.probability_basis) == (
        0.22, "yes_bid_ask_mid")
    assert (hold.yes_bid, hold.yes_ask, hold.open_interest) == (
        0.21, 0.23, 98000)
    assert hold.question == "Fed decision in December 2026?: Hold rates"
    cut = by_id["KXFEDDECISION-26DEC-C25"]
    assert (cut.yes_bid, cut.yes_ask, cut.implied_probability) == (
        0.01, 0.03, 0.02)
    no_quote = by_id["KXFEDDECISION-26DEC-C50"]
    assert (no_quote.implied_probability, no_quote.probability_basis) == (
        0.01, "last_trade")
    assert cursor is None


# ------------------------------------------------- selection and mapping

def test_selection_keeps_liquid_open_contracts_nearest_fifty_percent():
    record = run(scoped_map(), Transport())
    rows = markets(record)
    # Expired, thin (open interest 63) and, for index levels, daily
    # contracts (min_days_to_close 20) are never selected.
    assert "forecastex:FES_102626_7475" not in rows
    assert "forecastex:FFDEC_102826_M-50" not in rows
    assert "forecastex:FES_102826_7750" not in rows
    assert {"forecastex:FES_123126_8000", "forecastex:FES_123126_7600",
            "forecastex:FES_123126_8400"} <= set(rows)
    assert "forecastex:FES_123126_6000" not in rows  # 0.96: least informative
    dec = rows["forecastex:FFDEC_120926_E0"]
    assert dec["implied_probability"] == 0.22
    assert dec["probability_basis"] == "daily_settlement"
    assert dec["price_date"] == "2026-10-27"
    assert (dec["yes_bid"], dec["yes_ask"]) == (None, None)
    assert dec["fetched_at"] == "2026-10-28T00:30:00Z"
    assert dec["volume"] == 0 and dec["open_interest"] == 94609
    assert dec["close_time"] == "2026-12-09T13:00:00-06:00"
    assert "QZJ" in dec["names"] and "SGOV" in dec["names"]


def test_names_join_next_run_and_read_as_funnel_tickers():
    record = run(scoped_map(), Transport())
    flags = {flag["name"]: flag for flag in record["result"]["flags"]}
    assert set(flags) == {"QXVY", "QKVQ", "QZXX", "QJK", "QZJ", "GNRC"}
    assert flags["QZJ"]["next_run"] == ["roll_queue"]
    assert flags["QXVY"]["next_run"] == ["candidates"]
    assert flags["GNRC"]["next_run"] == ["new_name_slot"]
    assert all(mid.startswith("forecastex:TROPA_")
               for mid in flags["GNRC"]["market_ids"])
    for row in record["result"]["markets"]:
        assert lead_symbol(row["subject"]) == row["names"][0]
        assert row["subject"].endswith(f"({', '.join(row['names'])})")


def test_a_failed_contracts_call_keeps_daily_prices_with_a_plain_question():
    record = run(scoped_map(), Transport())
    rows = markets(record)
    cpi = rows["forecastex:CPIC_1126_2.7"]
    assert cpi["question"] == "ForecastEx contract CPIC_1126_2.7"
    assert cpi["implied_probability"] == 0.66
    forecastex = record["result"]["sources"][0]
    assert forecastex["status"] == "ok"
    assert forecastex["reason"] == "partial: see notes"
    assert any("contracts CPIC" in note for note in forecastex["notes"])


def test_without_the_daily_file_probabilities_are_honest_last_trades():
    record = run(scoped_map(), Transport(prices=False))
    dec = markets(record)["forecastex:FFDEC_120926_E0"]
    assert (dec["probability_basis"], dec["price_date"]) == ("last_trade", None)
    assert (dec["volume"], dec["volume_basis"]) == (None, None)


# --------------------------------------------------- sources and legality

def test_kalshi_disabled_by_the_map_is_never_requested():
    transport = Transport()
    record = run(scoped_map(), transport)
    assert not any("kalshi" in url for url in transport.calls)
    sources = {row["source"]: row for row in record["result"]["sources"]}
    assert sources["kalshi"]["status"] == "unavailable"
    assert "Czech Ministry of Finance" in sources["kalshi"]["reason"]
    assert sources["forecastex_ibkr"]["status"] == "unavailable"
    assert sources["polymarket"]["status"] == "excluded"


def test_a_blocked_kalshi_is_recorded_once_and_never_retried():
    calls = []

    def blocked(url):
        calls.append(url)
        raise feed.SourceUnavailable("blocked_or_intercepted", "ISP block page")

    record = run(scoped_map(kalshi_enabled=True), Transport(kalshi=blocked))
    sources = {row["source"]: row for row in record["result"]["sources"]}
    assert len(calls) == 1
    assert sources["kalshi"]["status"] == "unavailable"
    assert sources["kalshi"]["reason"].startswith("blocked_or_intercepted")


def test_kalshi_markets_join_the_record_when_lawfully_reachable():
    record = run(
        scoped_map(kalshi_enabled=True),
        Transport(kalshi=lambda _url: fixture(
            "kalshi_markets_KXFEDDECISION.synthetic.json")))
    hold = markets(record)["kalshi:KXFEDDECISION-26DEC-H0"]
    assert (hold["implied_probability"], hold["probability_basis"]) == (
        0.22, "yes_bid_ask_mid")
    assert (hold["yes_bid"], hold["yes_ask"]) == (0.21, 0.23)


def test_polymarket_is_never_fetched_or_mapped(tmp_path):
    transport = Transport()
    fetcher = feed.Fetcher(transport=transport, sleep=lambda _s: None)
    with pytest.raises(ValueError, match="never_fetched"):
        fetcher.get("https://gamma-api.polymarket.com/markets")
    assert transport.calls == []
    event_map = json.loads(feed.MAP_PATH.read_text())
    assert all(row["source"] != "polymarket" for row in event_map["series"])
    event_map["sources"]["polymarket"] = {"enabled": True}
    path = tmp_path / "map.json"
    path.write_text(json.dumps(event_map))
    with pytest.raises(ValueError, match="event_map_source:polymarket"):
        feed.load_map(path)


def test_requests_are_paced_and_capped():
    waits = []
    clock = iter(range(100))
    fetcher = feed.Fetcher(
        transport=lambda _url: b"", min_interval_seconds=1.0, max_requests=2,
        sleep=waits.append, clock=lambda: next(clock) * 0.25)
    fetcher.get("https://forecastex.com/a")
    fetcher.get("https://forecastex.com/b")
    with pytest.raises(feed.SourceUnavailable, match="request_cap"):
        fetcher.get("https://forecastex.com/c")
    assert waits == [0.75]


# ------------------------------------------------------- record contract

def test_the_record_is_a_valid_account_free_inbox_record(tmp_path):
    record = run(scoped_map(), Transport())
    content = feed.record_bytes(record)
    assert validate_inbox_record(record, byte_length=len(content)) == []
    assert record["origin"] == EVENT_PROBABILITIES_ORIGIN
    assert record["result"]["information_only"] is True
    text = content.decode()
    for word in ("account", "positions", "quantity", "net_liquidation"):
        assert f'"{word}' not in text
    impostor = {**record, "origin": "worker_attested"}
    assert "research_inbox_origin" in validate_inbox_record(
        impostor, byte_length=len(content))
    renamed = {**record, "worker_id": "azure-a"}
    assert "research_inbox_origin" in validate_inbox_record(
        renamed, byte_length=len(content))


def test_feedback_shows_the_digest_and_the_funnel_takes_no_leads(tmp_path):
    record = run(scoped_map(), Transport())
    folder = tmp_path / "research_inbox" / record["worker_id"]
    folder.mkdir(parents=True)
    (folder / f"{record['record_id']}.json").write_bytes(
        feed.record_bytes(record))
    summary = research_inbox_summary(tmp_path, now=NOW + timedelta(minutes=5))
    assert summary["invalid"] == [] and summary["incomplete_result_count"] == 0
    (item,) = summary["items"]
    digest = item["result"]
    assert digest["role"] == "event_probabilities"
    assert set(digest["role_output"]["flagged_names"]) == {
        "QXVY", "GNRC", "QKVQ", "QZXX", "QJK", "QZJ"}
    themes = [row["theme"] for row in digest["role_output"]["markets"]]
    assert themes[:4] == [
        "fed_path", "inflation", "us_equity_level", "atlantic_storms"]
    assert inbox_leads(summary)["leads"] == []


def test_no_market_at_all_is_a_no_work_record_with_its_reason():
    record = run(scoped_map(series=()), Transport())
    assert record["status"] == "no_work"
    assert record["error"]["code"] == "no_lawful_market_data"
    assert validate_inbox_record(
        record, byte_length=len(feed.record_bytes(record))) == []


# --------------------------------------------------------- NEXT_RUN pointer

def _publish(tmp_path, record):
    folder = tmp_path / "research_inbox" / record["worker_id"]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{record['record_id']}.json").write_bytes(
        feed.record_bytes(record))


def test_next_run_pointer_names_the_record_and_flagged_themes(tmp_path):
    _publish(tmp_path, run(scoped_map(), Transport()))
    order = json.loads(json.dumps(NEXT_RUN))
    assert attach_next_run_pointer(
        order, tmp_path, now=NOW + timedelta(hours=1), max_bytes=24 * 1024)
    pointer = order[NEXT_RUN_KEY]
    assert pointer["record"].startswith(
        "research_inbox/mac-event-probabilities/")
    assert pointer["flagged"]["QZJ"] == ["fed_path", "inflation"]
    assert pointer["flagged"]["GNRC"] == ["atlantic_storms"]
    assert pointer["information_only"] is True


def test_next_run_pointer_never_breaks_the_budget_or_outlives_its_record(
        tmp_path):
    _publish(tmp_path, run(scoped_map(), Transport()))
    order = json.loads(json.dumps(NEXT_RUN))
    from runtime.next_run_diet import host_bytes
    size = host_bytes(order)
    assert not attach_next_run_pointer(
        order, tmp_path, now=NOW + timedelta(hours=1), max_bytes=size + 100)
    assert order == NEXT_RUN
    assert not attach_next_run_pointer(
        order, tmp_path, now=NOW + timedelta(hours=31), max_bytes=24 * 1024)
    assert NEXT_RUN_KEY not in order


# ------------------------------------------------------- calibration hook

def _history(*snapshots):
    return [
        {"fetched_at": at, "record_id": f"r-{at}", "markets": values,
         "_at": datetime.fromisoformat(at.replace("Z", "+00:00"))}
        for at, values in snapshots]


def test_market_baseline_is_frozen_at_registration_never_later():
    history = _history(
        ("2026-09-17T08:00:00Z", {"forecastex:A": 0.30}),
        ("2026-09-18T08:00:00Z", {"forecastex:A": 0.40}),
        ("2026-09-18T12:00:00Z", {"forecastex:A": 0.90}))
    at = datetime(2026, 9, 18, 9, 59, tzinfo=timezone.utc)
    found = feed.market_baseline(
        history, "forecastex:A", registered_at=at, max_age=timedelta(hours=48))
    assert found["probability"] == 0.40
    assert feed.market_baseline(
        history, "forecastex:A", registered_at=at,
        max_age=timedelta(hours=1)) is None


def test_skill_compares_cited_host_forecasts_with_the_market():
    records = []
    for index, outcome in enumerate([1, 0, 1]):
        rows = resolved_forecast(
            f"f{index}", resolved=outcome, probability=0.7,
            target_at=f"2026-09-{18 + index}T10:00:00Z")
        rows[1]["payload"]["thesis"] = (
            f"Same event as forecastex:FFDEC_0{index} YES.")
        records.extend(rows)
    records.extend(resolved_forecast(
        "uncited", resolved=1, target_at="2026-09-25T10:00:00Z"))
    history = _history(*(
        (f"2026-09-{18 + index}T08:00:00Z",
         {f"forecastex:FFDEC_0{index}": 0.5})
        for index in range(3)))
    result = feed.market_skill(records, history, max_age=timedelta(hours=48))
    assert (result["cited"], result["resolved"]) == (3, 3)
    assert result["brier_market"] == pytest.approx(0.25)
    assert result["brier_host"] == pytest.approx((0.09 + 0.49 + 0.09) / 3)
    assert result["skill_vs_market"] is None
    assert result["reason"] == "n_below_minimum"
    assert {row["market_id"] for row in result["rows"]} == {
        "forecastex:FFDEC_00", "forecastex:FFDEC_01", "forecastex:FFDEC_02"}


# ------------------------------------------------------------------ CLI

def test_fetch_refuses_to_write_inside_the_checkout(tmp_path, monkeypatch):
    record = run(scoped_map(), Transport())
    monkeypatch.setattr(feed, "fetch_record", lambda **_kw: record)
    repo = tmp_path / "repo"
    (repo / "host_input").mkdir(parents=True)
    code = feed.main([
        "fetch", "--repo", str(repo), "--out", str(repo / "x.json"),
        "--state-root", str(tmp_path / "state")])
    assert code == 1
    assert not (repo / "x.json").exists()
    out = tmp_path / "sample.json"
    assert feed.main([
        "fetch", "--repo", str(repo), "--out", str(out),
        "--state-root", str(tmp_path / "state")]) == 0
    assert json.loads(out.read_text())["status"] == "completed"
    history = (tmp_path / "state" / feed.HISTORY_FILE).read_text().splitlines()
    assert json.loads(history[0])["markets"]["forecastex:FFDEC_120926_E0"] == 0.22


def test_publication_waits_while_a_record_would_create_a_host_duty(tmp_path):
    repo = tmp_path / "repo"
    (repo / "host_input").mkdir(parents=True)
    (repo / "host_input" / "FEEDBACK.json").write_text(json.dumps({
        "worker_research_adoption": {
            "disposition_ceremony": {"status": "active"}}}))
    path = tmp_path / "record.json"
    path.write_bytes(feed.record_bytes(run(scoped_map(), Transport())))
    published = []
    hold = feed.publish_record(
        path, repo=repo, state_root=tmp_path / "state",
        now=datetime(2026, 11, 2, tzinfo=timezone.utc),
        publisher=lambda **kw: published.append(kw) or [])
    assert hold == {"action": "hold",
                    "reason": "worker_disposition_ceremony_active"}
    assert published == []
    (repo / "host_input" / "FEEDBACK.json").write_text(json.dumps({
        "worker_research_adoption": {
            "disposition_ceremony": {"status": "retired"}}}))
    done = feed.publish_record(
        path, repo=repo, state_root=tmp_path / "state",
        now=datetime(2026, 11, 2, tzinfo=timezone.utc),
        publisher=lambda **kw: published.append(kw) or ["x"])
    assert done["action"] == "published"
    assert (published[0]["outbox_dir"] / path.name).read_bytes() == (
        path.read_bytes())


def test_the_launchd_template_is_a_daily_publishing_fetch():
    import plistlib

    plist = plistlib.loads(
        (Path(feed.ROOT) / "ops" / "com.sovereign.event-probabilities.plist")
        .read_bytes())
    args = plist["ProgramArguments"]
    assert args[1:4] == ["-m", "ops.event_probabilities", "fetch"]
    assert "--publish" in args and plist["RunAtLoad"] is False
    assert len(plist["StartCalendarInterval"]) == 2
