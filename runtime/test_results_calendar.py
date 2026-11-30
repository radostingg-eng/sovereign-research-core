"""Results calendar for held names (runtime/results_calendar.py).

Every response here is synthetic: SEC submissions and ticker documents are
built in the test, fetchers are injected, nothing touches the network.
"""

import json
import shutil
import tempfile
import unittest
from unittest.mock import patch
from datetime import datetime, timezone
from pathlib import Path

from .audit_store import AuditJournal
from .forecast_resolver import ResolverSourceError
from .results_calendar import (
    RECORD_TYPE,
    SEC_TICKERS_URL,
    calendar_events,
    load_sources,
    run_executor_pass,
    run_results_calendar,
    sec_results,
)
from .theses import RECORD_TYPE as THESIS_RECORD_TYPE
from .theses import (
    effective_results,
    next_run_block,
    results_calendar,
    version_rows,
    work_order_inputs,
)
from .work_order import build_work_order

QZXX_CIK = 789019
SUBMISSIONS = "https://data.sec.gov/submissions/CIK0000789019.json"
SOURCES = {
    "QZXX": {"sec": True, "ir_calendar_url": None,
             "ir_domains": ["fixtureqzxx.com"]},
    "QWK": {"sec": False, "ir_calendar_url": None,
            "ir_domains": ["group.fixtureqwk-benz.com"]},
}


def at(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def submissions(*rows, report_dates=True):
    """A submissions document with ``filings.recent`` columns; without
    ``report_dates`` EDGAR gives no period of report."""
    columns = ("accessionNumber", "form", "items", "acceptanceDateTime",
               "filingDate", "reportDate")[:6 if report_dates else 5]
    return json.dumps({
        "cik": f"{QZXX_CIK:010d}", "name": "FIXTUREQZXX CORP",
        "filings": {"recent": {
            column: [row[index] for row in rows]
            for index, column in enumerate(columns)}},
    }).encode()


TICKERS = json.dumps({"0": {"cik_str": QZXX_CIK, "ticker": "QZXX",
                            "title": "FIXTUREQZXX CORP"}}).encode()
# An 8-K's period of report is its event date, a 10-Q or 10-K's its
# period end.
JULY = [
    ("0000000001-26-000003", "8-K", "7.01,9.01", "2026-09-02T20:30:24.000Z",
     "2026-09-02", "2026-09-02"),
    ("0000000001-26-000002", "10-K", "", "2026-07-29T20:08:01.000Z",
     "2026-07-29", "2026-06-30"),
    ("0000000001-26-000001", "8-K", "2.02,9.01", "2026-07-29T20:04:53.000Z",
     "2026-07-29", "2026-07-29"),
]
Q3_8K = ("0000000001-26-000005", "8-K", "2.02,9.01",
         "2026-10-28T20:04:10.000Z", "2026-10-28", "2026-10-28")
Q3_10Q = ("0000000001-26-000004", "10-Q", "", "2026-10-28T20:07:30.000Z",
          "2026-10-28", "2026-09-30")
# The next quarter's 10-Q with no results 8-K before it.
Q4_10Q = ("0000000001-27-000001", "10-Q", "", "2027-01-27T21:05:00.000Z",
          "2027-01-27", "2026-12-31")
OCTOBER = [Q3_8K, Q3_10Q, *JULY]


def thesis(name, written_at):
    return {"record_id": f"thesis-version:{name}:v1",
            "record_type": THESIS_RECORD_TYPE, "agent": "sovereign-host",
            "payload": {"symbol": name, "version": 1,
                        "version_id": f"thesis:{name}:v1",
                        "written_at": written_at, "horizon": "2029-01-19",
                        "scenarios": {"bear": {"p": 0.25, "price": 1},
                                      "base": {"p": 0.5, "price": 2},
                                      "bull": {"p": 0.25, "price": 1e9}}}}


class _Fetch:
    def __init__(self, documents):
        self.documents = documents
        self.urls = []

    def __call__(self, url):
        self.urls.append(url)
        value = self.documents[url]
        if isinstance(value, Exception):
            raise value
        return value


class ResultsCalendarTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.journal = AuditJournal(self.tmp / "audit" / "journal.jsonl")

    def add_thesis(self, name, written_at):
        record = thesis(name, written_at)
        self.journal.append(record_id=record["record_id"],
                            record_type=record["record_type"],
                            agent=record["agent"], payload=record["payload"])

    def run_pass(self, fetch, now, **kwargs):
        return run_results_calendar(
            self.journal, now=at(now), fetch=fetch, sleep=lambda _s: None,
            cache_dir=self.tmp / "state", sources=SOURCES, **kwargs)

    def rows(self, now):
        return {row["symbol"]: row
                for row in version_rows(self.journal.read(), now=at(now))}

    def test_sec_8k_item_202_is_the_results_release(self):
        found = sec_results(submissions(
            ("0000000001-26-000009", "8-K/A", "2.02", "2026-11-02T13:00:00Z",
             "2026-11-02", "2026-10-28"),
            ("0000000001-26-000008", "10-Q/A", "", "2026-11-01T13:00:00Z",
             "2026-11-01", "2026-09-30"),
            *OCTOBER), QZXX_CIK)
        self.assertEqual(found, [
            {"source": "sec_8k", "date": "2026-10-28",
             "at": "2026-10-28T20:04:10Z", "ref": "0000000001-26-000005"},
            {"source": "sec_10q", "date": "2026-10-28",
             "at": "2026-10-28T20:07:30Z", "ref": "0000000001-26-000004",
             "period": "2026-09-30"},
        ])
        with self.assertRaises(ResolverSourceError):
            sec_results(submissions(*JULY), 1)

    def test_thesis_goes_stale_when_a_newer_results_date_arrives(self):
        self.add_thesis("QZXX", "2026-10-20T12:00:00Z")
        fetch = _Fetch({SEC_TICKERS_URL: TICKERS,
                        SUBMISSIONS: submissions(*JULY)})
        report = self.run_pass(fetch, "2026-10-28T12:00:00Z")
        self.assertEqual(len(report["written"]), 1)
        row = self.rows("2026-10-28T12:00:00Z")["QZXX"]
        # The 10-K follows its own quarter's 8-K: the 8-K is the event.
        self.assertEqual((row["stale"], row["last_results"]),
                         (False, "2026-07-29 sec_8k"))

        fetch.documents[SUBMISSIONS] = submissions(*OCTOBER)
        # Cached for SEC_MAX_AGE: nothing new an hour later.
        self.assertEqual(self.run_pass(fetch, "2026-10-28T13:00:00Z")[
            "written"], [])
        report = self.run_pass(fetch, "2026-10-28T21:00:00Z")
        self.assertEqual(report["written"],
                         ["results-calendar:QZXX:20261028T210000Z"])
        row = self.rows("2026-10-28T21:00:00Z")["QZXX"]
        self.assertTrue(row["stale"])
        self.assertEqual(row["reason"], "results 2026-10-28 (sec_8k) after "
                                        "written 2026-10-20")
        self.assertEqual(row["last_results"], "2026-10-28 sec_8k")
        later = thesis("QZXX", "2026-10-28T20:05:00Z")["payload"]
        later.update(version=2, version_id="thesis:QZXX:v2")
        self.journal.append(record_id="thesis-version:QZXX:v2",
                            record_type=THESIS_RECORD_TYPE,
                            agent="sovereign-host", payload=later)
        row = self.rows("2026-10-29T08:00:00Z")["QZXX"]
        self.assertEqual((row["stale"], row["last_results"]),
                         (False, "2026-10-28 sec_8k"))

    def test_a_same_period_10q_is_not_a_new_results_event(self):
        # With EDGAR's period of report, and without it (the 45-day rule).
        for report_dates in (True, False):
            with self.subTest(report_dates=report_dates):
                self.setUp()
                self.add_thesis("QZXX", "2026-10-28T20:05:00Z")
                fetch = _Fetch({SEC_TICKERS_URL: TICKERS})

                def events(now, *rows):
                    fetch.documents[SUBMISSIONS] = submissions(
                        *rows, report_dates=report_dates)
                    self.run_pass(fetch, now)
                    found = effective_results(results_calendar(
                        self.journal.read())["QZXX"], at(now))
                    return [(row.at.date().isoformat(), row.source)
                            for row in found
                            if row.at > at("2026-10-01T00:00:00Z")]

                # 8-K, then the same quarter's 10-Q: one event.
                self.assertEqual(
                    events("2026-10-28T20:06:00Z", Q3_8K, *JULY),
                    [("2026-10-28", "sec_8k")])
                self.assertEqual(
                    events("2026-10-29T00:00:00Z", Q3_8K, Q3_10Q, *JULY),
                    [("2026-10-28", "sec_8k")])
                row = self.rows("2026-10-29T00:00:00Z")["QZXX"]
                self.assertEqual((row["stale"], row["last_results"]),
                                 (False, "2026-10-28 sec_8k"))
                # Then the next quarter's 10-Q without an 8-K: two events.
                self.assertEqual(
                    events("2027-01-27T22:00:00Z", Q4_10Q, Q3_8K, Q3_10Q,
                           *JULY),
                    [("2026-10-28", "sec_8k"), ("2027-01-27", "sec_10q")])
                row = self.rows("2027-01-27T22:00:00Z")["QZXX"]
                self.assertEqual(row["reason"], "results 2027-01-27 "
                                 "(sec_10q) after written 2026-10-28")

    def test_non_sec_name_takes_a_host_reported_date(self):
        accepted = [{
            "cycle_id": "cycle-20261026T120000Z-qwkcal1",
            "as_of": "2026-10-26T12:00:00Z",
            "snapshot": {"positions": [{"symbol": "QWK"}]},
            "research": [{"tool_calls": [{
                "call": {"arguments": {"url": (
                    "https://group.fixtureqwk-benz.com/investors/events/"
                    "financial-calendar/")}},
                "result": ("The financial calendar lists the Q3 2026 results "
                           "on 28 October 2026. The Annual General Meeting "
                           "follows on 7 May 2027."),
                "provenance": {"observed_at": "2026-10-26T12:00:00Z"},
            }]}],
        }]
        fetch = _Fetch({})
        self.run_pass(fetch, "2026-10-27T12:00:00Z", accepted_inputs=accepted)
        self.assertEqual(fetch.urls, [])  # never looked up on EDGAR
        block = next_run_block(
            work_order_inputs(self.journal.read(),
                              now=at("2026-10-27T12:00:00Z")),
            held=["QWK"])
        self.assertEqual(
            {key: block["thesis_needed"][0][key] for key in (
                "symbol", "last_results", "next_results")},
            {"symbol": "QWK", "last_results": "unknown",
             "next_results": "2026-10-28 host_reported"})

        self.add_thesis("QWK", "2026-10-20T12:00:00Z")
        row = self.rows("2026-10-29T12:00:00Z")["QWK"]
        self.assertEqual(row["reason"], "results 2026-10-28 (host_reported) "
                                        "after written 2026-10-20")
        report = self.run_pass(fetch, "2026-10-29T12:00:00Z",
                               accepted_inputs=accepted)
        self.assertEqual(len(report["written"]), 1)
        payload = self.journal.read()[-1]["payload"]
        self.assertEqual(payload["reported"], [{
            "source": "host_reported", "date": "2026-10-28",
            "ref": ("https://group.fixtureqwk-benz.com/investors/events/"
                    "financial-calendar/")}])
        self.assertEqual(payload["scheduled"], [])

    def test_network_failure_leaves_unknown_and_never_fails_the_pass(self):
        self.add_thesis("QZXX", "2026-10-20T12:00:00Z")
        down = ResolverSourceError("network_URLError")
        fetch = _Fetch({SEC_TICKERS_URL: down, SUBMISSIONS: down})
        environ = {"SOVEREIGN_RESULTS_CALENDAR": "1",
                   "SOVEREIGN_SEC_USER_AGENT": "test contact",
                   "SOVEREIGN_RESULTS_CALENDAR_STATE": str(self.tmp / "s")}
        report = run_executor_pass(
            self.journal, executor_origin="local_primary",
            canonical_journal=True, environ=environ, fetch=fetch,
            now=at("2026-10-28T21:00:00Z"))
        self.assertEqual(report["failures"],
                         [{"symbol": None, "reason": "network_URLError"}])
        self.assertEqual((report["written"], report["unknown"]), ([], ["QZXX"]))
        self.assertFalse(any(r["record_type"] == RECORD_TYPE
                             for r in self.journal.read()))
        row = self.rows("2026-10-28T21:00:00Z")["QZXX"]
        self.assertEqual((row["stale"], row["last_results"],
                          row["next_results"]),
                         (False, "unknown", "unknown"))
        # Retried after RETRY_AFTER_FAILURE, not on the next pass.
        run_executor_pass(
            self.journal, executor_origin="local_primary",
            canonical_journal=True, environ=environ, fetch=fetch,
            now=at("2026-10-28T21:10:00Z"))
        self.assertEqual(fetch.urls, [SEC_TICKERS_URL])
        # Off without the env switch outside the primary's own journal.
        self.assertIsNone(run_executor_pass(
            self.journal, executor_origin="local_primary",
            canonical_journal=False, environ={}, fetch=fetch))

    def test_ir_calendar_pairs_each_date_with_its_own_event(self):
        page = """<html><body><nav>Annual Reports Quarterly Statements</nav>
        <a><p>October 1, 2026 &bull; Results</p><h5>Start of Quiet Period</h5></a>
        <a><div><div>29</div><div>Oct 2026</div></div>
           <div>Interim Report January - September 2026</div></a>
        <a><p>November 4, 2026 &bull; Roadshows</p><h5>Q3 results roadshow</h5></a>
        <div>Webinar <span>October 6, 2025</span> <a>Learn more</a></div>
        <div>H1 2026 Release <span>30.07.2026</span></div>
        </body></html>"""
        self.assertEqual(
            [(day.isoformat(), label) for day, label in calendar_events(page)],
            [("2026-07-30", "H1 2026 Release 30.07.2026"),
             ("2026-10-29",
              "29 Oct 2026 Interim Report January - September 2026")])

    def test_confirmed_primary_event_survives_a_blocked_calendar(self):
        url = "https://investor.example.com/events/results"
        source = self.tmp / "sources.json"
        source.write_text(json.dumps({"names": {"RRR": {
            "sec": False, "ir_calendar_url": url,
            "ir_domains": ["example.com"],
            "confirmed_events": [
                {"date": "2026-11-05", "at": "2026-11-05T11:30:00Z",
                 "ref": url},
                {"date": "2026-11-06", "ref": "https://not-example.com/events"},
                {"date": "2026-11-07", "at": "2026-11-08T11:30:00Z",
                 "ref": url},
            ]}}}))
        sources = load_sources(source)
        self.add_thesis("RRR", "2026-11-01T12:00:00Z")
        fetch = _Fetch({url: ResolverSourceError("http_403")})
        report = run_results_calendar(
            self.journal, sources=sources, fetch=fetch, sleep=lambda _: None,
            now=at("2026-11-04T22:00:00Z"))
        self.assertEqual(report["observed"]["RRR"]["scheduled"], [{
            "source": "ir_calendar", "date": "2026-11-05",
            "at": "2026-11-05T11:30:00Z", "ref": url}])
        self.assertFalse(self.rows("2026-11-05T11:29:00Z")["RRR"]["stale"])
        self.assertTrue(self.rows("2026-11-05T11:30:00Z")["RRR"]["stale"])
        order = build_work_order(
            now=at("2026-11-05T22:00:00Z"),
            discovery={"runs": [{"cycle_id": "cycle-20261104T200000Z-held",
                                  "positions": ["RRR"]}]},
            theses=work_order_inputs(
                self.journal.read(), now=at("2026-11-05T22:00:00Z")))
        refresh = next(row for row in order["duties"]
                       if row["id"] == "thesis_refresh")
        self.assertEqual((refresh["symbol"], refresh["status"], refresh["by"]),
                         ("RRR", "due_now", "2026-11-12"))
        self.assertEqual(order["theses"]["thesis_needed"][0]["refresh_due_by"],
                         "2026-11-12")

    def test_confirmed_timed_event_replaces_a_cached_date_only_duplicate(self):
        url = "https://investor.example.com/events/results"
        self.add_thesis("RRR", "2026-11-01T12:00:00Z")
        state = self.tmp / "state"
        state.mkdir()
        (state / "cache.json").write_text(json.dumps({
            "version": 1, "names": {"RRR": {"page": {
                "url": url, "checked_at": "2026-11-05T11:00:00Z",
                "reported": [], "scheduled": [{
                    "source": "ir_calendar", "date": "2026-11-05",
                    "ref": url}]}}}}))
        report = run_results_calendar(
            self.journal, now=at("2026-11-05T12:00:00Z"),
            cache_dir=state, fetch=_Fetch({}), sources={"RRR": {
                "sec": False, "ir_calendar_url": url,
                "confirmed_events": [{
                    "source": "ir_calendar", "date": "2026-11-05",
                    "at": "2026-11-05T11:30:00Z", "ref": url}]}})
        self.assertEqual(report["observed"]["RRR"]["scheduled"], [])
        self.assertEqual(report["observed"]["RRR"]["reported"][0]["at"],
                         "2026-11-05T11:30:00Z")

    def test_executor_keeps_primary_facts_without_an_edgar_contact(self):
        self.add_thesis("RRR", "2026-11-01T12:00:00Z")
        sources = {"RRR": {"sec": True, "ir_calendar_url": None,
                          "confirmed_events": [{
                              "source": "ir_calendar", "date": "2026-11-05",
                              "ref": "https://investor.example.com/events"}]}}
        with patch("runtime.results_calendar.load_sources", return_value=sources), \
                patch("runtime.results_calendar.default_fetch") as fetch:
            report = run_executor_pass(
                self.journal, executor_origin="local_primary",
                canonical_journal=True,
                environ={"SOVEREIGN_RESULTS_CALENDAR_STATE": str(
                    self.tmp / "state")},
                now=at("2026-11-04T22:00:00Z"))
        fetch.assert_not_called()
        self.assertEqual(report["sec_fetches"], 0)
        self.assertEqual(report["observed"]["RRR"]["scheduled"][0]["date"],
                         "2026-11-05")

    def test_executor_calendar_covers_an_otm_name_omitted_from_host_hints(self):
        from .book_events import FEED_KIND, feed_payload
        from .roll_verdicts import short_options_payload, write_short_options

        state = self.tmp / "flex"
        write_short_options(state, short_options_payload("2026-10-30", [{
            "symbol": "RRR", "right": "PUT", "strike": 30.0,
            "expiry": "2028-01-21", "multiplier": 100.0,
            "currency": "USD", "mark": 0.2, "spot": 80.0,
            "vol": 0.3, "rate": 0.04, "model_roll": None}]))
        self.journal.append(
            record_id="synthetic-feed", record_type=FEED_KIND, agent="test",
            payload=feed_payload("ok", "2026-10-30", None,
                                 at("2026-11-01T12:00:00Z")))
        sources = {"RRR": {"sec": False, "ir_calendar_url": None,
                          "confirmed_events": [{
                              "source": "ir_calendar", "date": "2026-11-05",
                              "ref": "https://investor.example.com/events"}]}}
        with patch("runtime.results_calendar.load_sources", return_value=sources), \
                patch("runtime.call_coverage.default_state_dir", return_value=state), \
                patch("runtime.results_calendar.default_fetch") as fetch:
            report = run_executor_pass(
                self.journal, executor_origin="local_primary",
                canonical_journal=True, accepted_inputs=[],
                environ={"SOVEREIGN_RESULTS_CALENDAR_STATE": str(
                    self.tmp / "calendar")},
                now=at("2026-11-04T22:00:00Z"))
        fetch.assert_not_called()
        self.assertEqual(report["observed"]["RRR"]["scheduled"][0]["date"],
                         "2026-11-05")


if __name__ == "__main__":
    unittest.main()
