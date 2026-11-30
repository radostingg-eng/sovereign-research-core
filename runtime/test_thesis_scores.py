"""Thesis scores at results (runtime/thesis_scores.py, R9): where the price
landed against the bands of the version written before the results, and
what the next version did with each named driver. Synthetic journals."""

import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from .audit_store import AuditJournal
from .thesis_scores import (
    RECORD_TYPE, evaluate, landed, pass_enabled, run_executor_pass,
    summarise,
)


def record(record_id, record_type, payload, created_at):
    return {"record_id": record_id, "record_type": record_type,
            "created_at": created_at, "payload": payload, "caused_by": []}


def version(number, written_at, *, drivers=("Azure growth 39% (10-Q)",)):
    return {
        "symbol": "QZXX", "version": number,
        "version_id": f"thesis:QZXX:v{number}", "written_at": written_at,
        "horizon": "2029-01-19",
        "scenarios": {
            "bear": {"p": 0.25, "price": 400, "drivers": [
                {"claim": "Capex outruns revenue", "source": "10-Q",
                 "observed_at": "2026-07-30"}]},
            "base": {"p": 0.5, "price": 600, "drivers": [
                {"claim": claim, "source": "10-Q",
                 "observed_at": "2026-07-30"} for claim in drivers]},
            "bull": {"p": 0.25, "price": 850, "drivers": []}},
    }


RESULTS = record("results-calendar:QZXX:1", "results_calendar", {
    "schema_version": 1, "symbol": "QZXX",
    "observed_at": "2026-10-28T21:00:00Z",
    "reported": [{"source": "sec_8k", "date": "2026-10-28",
                  "at": "2026-10-28T20:04:44Z", "ref": "0000950170-26-1"}],
    "scheduled": []}, "2026-10-28T21:00:01Z")


def price(value, at, forecast_id="qzxx-price-1"):
    return record(f"forecast:{forecast_id}", "forecast_registered", {
        "forecast_id": forecast_id, "metric": {
            "name": "instrument_price", "baseline_value": value,
            "baseline_observed_at": at,
            "source": {"instrument_ref": "QZXX"}}}, at)


def at(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


V1 = record("thesis-version:QZXX:v1", "thesis_version",
            version(1, "2026-10-20T12:00:00Z"), "2026-10-20T12:00:01Z")


class EvaluateTests(unittest.TestCase):

    def test_pending_until_a_price_and_the_next_version_exist(self):
        result = evaluate([V1, RESULTS], now=at("2026-10-29T08:00:00Z"))
        self.assertEqual(result["due"], [])
        self.assertEqual(result["pending"], [{
            "symbol": "QZXX", "version_id": "thesis:QZXX:v1",
            "results": "2026-10-28 sec_8k",
            "waiting_for": ["a post-results price",
                            "a thesis version written after the results"],
            "write_by": "2026-11-04T20:04:44Z"}])

    def test_scored_with_the_band_and_what_the_next_version_kept(self):
        v2 = record("thesis-version:QZXX:v2", "thesis_version", version(
            2, "2026-10-30T09:00:00Z",
            drivers=("Azure growth 37% (10-Q)",)), "2026-10-30T09:00:01Z")
        records = [V1, price(510.0, "2026-10-28T19:00:00Z", "before"),
                   RESULTS, price(560.0, "2026-10-29T15:00:00Z"),
                   price(580.0, "2026-10-29T18:00:00Z", "later"), v2]
        result = evaluate(records, now=at("2026-10-30T10:00:00Z"))
        self.assertEqual(result["pending"], [])
        [(identity, payload)] = result["due"]
        self.assertEqual(identity, "thesis-score:QZXX:v1:20261028T200444Z")
        self.assertEqual(payload["price"], {
            "value": 560.0, "observed_at": "2026-10-29T15:00:00Z"})
        self.assertEqual((payload["landed"], payload["vs_base_pct"],
                          payload["successor_version_id"]),
                         ("bear_to_base", -6.7, "thesis:QZXX:v2"))
        self.assertEqual(
            [(row["scenario"], row["moved"]) for row in payload["drivers"]],
            [("bear", "unchanged"), ("base", "restated")])
        self.assertEqual(payload["results"]["source"], "sec_8k")

    def test_after_the_window_it_is_written_with_what_exists(self):
        result = evaluate([V1, RESULTS], now=at("2026-11-05T00:00:00Z"))
        [(_identity, payload)] = result["due"]
        self.assertEqual((payload["price"], payload["landed"]),
                         (None, "unknown"))
        self.assertEqual({row["moved"] for row in payload["drivers"]},
                         {"not_reviewed"})

    def test_a_version_written_after_the_results_is_not_scored_for_them(self):
        late = record("thesis-version:QZXX:v1", "thesis_version",
                      version(1, "2026-10-29T08:00:00Z"),
                      "2026-10-29T08:00:01Z")
        self.assertEqual(evaluate([late, RESULTS],
                                  now=at("2026-11-10T00:00:00Z")),
                         {"due": [], "pending": []})

    def test_bands(self):
        bands = {"bear": 400, "base": 600, "bull": 850}
        self.assertEqual([landed(value, bands) for value in (
            399, 400, 599.9, 600, 850, 851, None)],
            ["below_bear", "bear_to_base", "bear_to_base", "base_to_bull",
             "base_to_bull", "above_bull", "unknown"])


class PassTests(unittest.TestCase):

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.journal = AuditJournal(self.root / "audit" / "journal.jsonl")
        for row in (V1, RESULTS, price(560.0, "2026-10-29T15:00:00Z")):
            self.journal.append_idempotent(
                record_id=row["record_id"], record_type=row["record_type"],
                agent="test", payload=row["payload"])

    def test_the_pass_appends_once_and_feedback_shows_the_line(self):
        now = at("2026-11-06T00:00:00Z")
        env = {"SOVEREIGN_THESIS_SCORES": "1"}
        first = run_executor_pass(self.journal, executor_origin="manual",
                                  canonical_journal=False, environ=env,
                                  now=now)
        self.assertEqual(first, ["thesis-score:QZXX:v1:20261028T200444Z"])
        self.assertEqual(run_executor_pass(
            self.journal, executor_origin="manual", canonical_journal=False,
            environ=env, now=now), [])
        records = self.journal.read()
        self.assertEqual(sum(1 for row in records
                             if row["record_type"] == RECORD_TYPE), 1)
        section = summarise(records, now=now)
        self.assertEqual(section["count"], 1)
        self.assertEqual(section["recent"][0]["line"], (
            "QZXX thesis:QZXX:v1 after 2026-10-28 sec_8k results: price 560 "
            "between bear and base (bear 400, base 600, bull 850); drivers: "
            "2 not reviewed; price context only, horizon 2029-01-19 "
            "not scored here"))

    def test_off_under_replay_and_for_other_writers(self):
        self.assertFalse(pass_enabled("local_primary", canonical_journal=True,
                                      environ={"SOVEREIGN_THESIS_SCORES": "0"}))
        self.assertFalse(pass_enabled("manual", canonical_journal=True,
                                      environ={}))
        self.assertTrue(pass_enabled("local_primary", canonical_journal=True,
                                     environ={}))
        self.assertIsNone(run_executor_pass(
            self.journal, executor_origin="manual", canonical_journal=True,
            environ={}))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
