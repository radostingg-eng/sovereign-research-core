import copy
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from .audit_store import AuditJournal
from .forecast_outcomes import (
    backfill_forecast_outcomes,
    forecast_invalidation_warnings,
    forecast_outcome_summary,
    persist_forecast_outcomes,
    recover_stable_ref_outcomes,
    validate_forecast_outcomes,
)
from .semantic_candidate import _canonical_call
from .forecasts import (
    forecast_ledger_summary,
    overdue_forecast_ids,
    validate_forecast_registrations,
)
from .test_forecasts import forecast
from .test_research_allocation import valid_input


FORECAST_ID = "forecast-vrt-price-short"


def forecast_payload(**overrides):
    row = forecast(
        forecast_id=FORECAST_ID,
        horizon={
            "label": "short measurement horizon",
            "target_at": "2026-09-17T15:50:00Z",
            "observation_window_seconds": 3600,
        },
    )
    row.update(overrides)
    return {
        "schema_version": 1,
        "forecast_id": row["forecast_id"],
        "cycle_id": "cycle-registration",
        "registered_at": "2026-09-17T15:00:00Z",
        "opportunity_id": row["opportunity_id"],
        "opportunity": {
            "opportunity_id": row["opportunity_id"],
            "record_id": "opportunity-event:vrt-new",
            "discovered_at": "2026-09-17T14:00:00Z",
            "state_at_registration": "researching",
        },
        "supersedes_forecast_id": row["supersedes_forecast_id"],
        "thesis": row["thesis"],
        "metric": {
            **row["metric"],
            "baseline_age_seconds": 0,
        },
        "horizon": row["horizon"],
        "expectation": {
            **row["expectation"],
            "resolution_rule": "strictly_above_baseline_ties_false",
        },
        "confidence_probability": row["confidence_probability"],
        "benchmark": row["benchmark"],
        "entry_context": row["entry_context"],
        "risk_assumptions": row["risk_assumptions"],
        "portfolio_context": row["portfolio_context"],
        "invalidation_condition": row["invalidation_condition"],
        "evidence": row["evidence"],
        "evidence_record_ids": [
            "cycle-stage:cycle-registration:research_director",
        ],
        "decision": {
            "cycle_id": "cycle-registration",
            "status": "researching",
            "record_id": "cycle-stage:cycle-registration:decision",
            "snapshot_hash": "a" * 64,
        },
    }


def forecast_record(**overrides):
    payload = forecast_payload(**overrides)
    return {
        "record_id": f"forecast:{payload['forecast_id']}",
        "record_type": "forecast_registered",
        "payload": payload,
    }


def outcome_input(
    *,
    observed_at="2026-09-17T16:01:00Z",
    value=130.0,
    origin="connector_response",
    stable_ref="ibkr://price/VRT",
    structured=False,
    event_ts=None,
):
    data = valid_input()
    data["cycle_id"] = "cycle-outcome"
    data["as_of"] = "2026-09-17T16:02:00Z"
    data["snapshot"]["as_of"] = "2026-09-17T16:02:00Z"
    sessions = data["market_sessions"]
    sessions["observed_at"] = "2026-09-17T16:02:00Z"
    sessions["markets"][0]["local_time"] = (
        "2026-09-17T18:02:00+02:00"
    )
    sessions["markets"][1]["local_time"] = (
        "2026-09-17T12:02:00-04:00"
    )
    call = data["research"][0]["tool_calls"][0]
    call["tool"] = "Interactive Brokers (IBKR)"
    if structured:
        if event_ts is None:
            event_ts = "2026-09-17T15:55:00Z"
        call["result"] = {
            "last": {
                "price": value,
                "ts": event_ts,
                "halted": False,
                "is_close": False,
            }
        }
    else:
        call["result"] = {"last": value}
    call["provenance"].update({
        "result_origin": origin,
        "observed_at": observed_at,
        "source_refs": [{"kind": "uri", "value": stable_ref}],
        "capture": {
            "schema_version": 1,
            "representation": (
                "host_summary_no_response"
                if origin == "host_summary"
                else "canonical_response"
            ),
            "redactions": [],
        },
        "web_sources": [],
    })
    data["forecast_outcomes"] = [{
        "forecast_id": FORECAST_ID,
        "tool_call_id": call["tool_call_id"],
        "invalidation_reason": None,
        "evidence": ["stage:research_director"],
    }]
    data["forecast_registrations"] = []
    data["opportunity_updates"] = []
    return data


class ForecastOutcomeSummaryCalibrationTests(unittest.TestCase):
    def test_immature_persisted_outcome_does_not_enter_calibration(self):
        # Summary code must not trust a malformed journal outcome merely
        # because it carries probability/outcome fields. The observation is
        # before the forecast target, so it is not a matured forecast result.
        outcome = {
            "record_id": f"forecast-outcome:{FORECAST_ID}",
            "record_type": "forecast_outcome",
            "payload": {
                "forecast_id": FORECAST_ID,
                "confidence_probability": 0.99,
                "resolved_outcome": 1,
                "observed_at": "2026-09-17T15:49:59Z",
            },
        }
        summary = forecast_outcome_summary([
            forecast_record(),
            outcome,
        ])
        self.assertEqual(summary["calibration"]["n"], 0)
        self.assertIsNone(summary["calibration"]["brier"])

    def test_structured_quote_event_at_is_exposed_and_invalid_versions_are_excluded(self):
        valid_outcome = {
            "record_id": f"forecast-outcome:{FORECAST_ID}",
            "record_type": "forecast_outcome",
            "payload": {
                "schema_version": 2,
                "forecast_id": FORECAST_ID,
                "confidence_probability": 0.99,
                "resolved_outcome": 1,
                "observed_at": "2026-09-17T16:01:00Z",
                "event_at": "2026-09-17T15:55:00Z",
                "observed_value": 151.0,
            },
        }
        summary = forecast_outcome_summary([
            forecast_record(),
            valid_outcome,
        ])
        self.assertEqual(summary["calibration"]["n"], 1)
        self.assertEqual(summary["recent"][0]["event_at"], "2026-09-17T15:55:00Z")

        for name, version, event_at in (
            ("missing-event", 2, None),
            ("malformed-event", 2, "not-a-timestamp"),
            ("before-target", 2, "2026-09-17T15:49:59Z"),
            ("after-capture", 2, "2026-09-17T16:01:01Z"),
            ("unknown-version", 99, "2026-09-17T15:55:00Z"),
            ("boolean-version", True, "2026-09-17T15:55:00Z"),
            ("noninteger-version", 2.0, "2026-09-17T15:55:00Z"),
        ):
            with self.subTest(name=name):
                payload = dict(valid_outcome["payload"], schema_version=version)
                if event_at is None:
                    del payload["event_at"]
                else:
                    payload["event_at"] = event_at
                summary = forecast_outcome_summary([
                    forecast_record(),
                    {
                        "record_id": f"forecast-outcome:{FORECAST_ID}",
                        "record_type": "forecast_outcome",
                        "payload": payload,
                    },
                ])
                self.assertEqual(summary["calibration"]["n"], 0)


class ForecastOutcomeValidationTests(unittest.TestCase):
    def test_transcribed_connector_result_cannot_settle_forecast(self):
        data = outcome_input()
        capture = data["research"][0]["tool_calls"][0][
            "provenance"
        ]["capture"]
        capture.update({
            "schema_version": 2,
            "capture_origin": "host_transcribed_response",
            "request_redactions": [],
            "reconstruction_status": "exact_response",
        })

        self.assertIn(
            "forecast_outcome_tool_call_invalid:0:capture_origin",
            validate_forecast_outcomes(
                data["forecast_outcomes"],
                data=data,
                records=[forecast_record()],
            ),
        )

    def test_valid_connector_outcome_is_accepted(self):
        data = outcome_input()
        self.assertEqual(
            validate_forecast_outcomes(
                data["forecast_outcomes"],
                data=data,
                records=[forecast_record()],
            ),
            [],
        )

    def test_structured_quote_rejects_invalid_event_time_values(self):
        cases = (
            (
                "missing-ts",
                lambda last: last.pop("ts"),
            ),
            (
                "malformed-ts",
                lambda last: last.__setitem__("ts", "not-a-timestamp"),
            ),
            (
                "naive-iso-ts",
                lambda last: last.__setitem__("ts", "2026-09-17T15:55:00"),
            ),
            (
                "out-of-range-ts",
                lambda last: last.__setitem__("ts", 10**20),
            ),
            ("overflow-ts", lambda last: last.__setitem__("ts", 10**1000)),
            ("null-ts", lambda last: last.__setitem__("ts", None)),
            ("boolean-ts", lambda last: last.__setitem__("ts", True)),
            ("infinite-ts", lambda last: last.__setitem__("ts", float("inf"))),
            ("nan-ts", lambda last: last.__setitem__("ts", float("nan"))),
            ("numeric-string-ts", lambda last: last.__setitem__("ts", "1792195184")),
        )
        for name, mutate in cases:
            with self.subTest(name=name):
                data = outcome_input(structured=True)
                mutate(data["research"][0]["tool_calls"][0]["result"]["last"])
                expected = (
                    "forecast_outcome_tool_call_invalid:0:unknown"
                    if name in {"infinite-ts", "nan-ts"}
                    else "forecast_outcome_time_invalid:0:event_at"
                )
                self.assertEqual(
                    validate_forecast_outcomes(
                        data["forecast_outcomes"],
                        data=data,
                        records=[forecast_record()],
                    ),
                    [expected],
                )

    def test_structured_quote_rejects_invalid_prices(self):
        for name, value in (
            ("missing", None),
            ("null", None),
            ("boolean", True),
            ("string", "130.0"),
            ("nan", float("nan")),
            ("infinity", float("inf")),
            ("overflow", 10**1000),
        ):
            with self.subTest(name=name):
                data = outcome_input(structured=True)
                last = data["research"][0]["tool_calls"][0]["result"]["last"]
                if name == "missing":
                    del last["price"]
                else:
                    last["price"] = value
                suffix = "field" if name == "missing" else "number"
                expected = (
                    "forecast_outcome_tool_call_invalid:0:unknown"
                    if name in {"nan", "infinity"}
                    else f"forecast_outcome_value_invalid:0:{suffix}"
                )
                self.assertEqual(
                    validate_forecast_outcomes(
                        data["forecast_outcomes"],
                        data=data,
                        records=[forecast_record()],
                    ),
                    [expected],
                )

    def test_structured_quote_accepts_epoch_seconds_and_inclusive_boundaries(self):
        for field, capture, event, cycle in (
            (
                "last", "2026-09-17T16:01:00Z",
                "2026-09-17T15:55:00Z", "2026-09-17T16:02:00Z",
            ),
            (
                "last.price", "2026-09-17T16:01:00Z",
                "2026-09-17T15:55:00Z", "2026-09-17T16:02:00Z",
            ),
            (
                "last", "2026-09-17T15:50:00Z",
                "2026-09-17T15:50:00Z", "2026-09-17T16:02:00Z",
            ),
            (
                "last", "2026-09-17T16:50:00Z",
                "2026-09-17T16:50:00Z", "2026-09-17T16:50:00Z",
            ),
        ):
            with self.subTest(field=field, event=event):
                timestamp = int(datetime.fromisoformat(
                    event.replace("Z", "+00:00"),
                ).timestamp())
                data = outcome_input(
                    structured=True, observed_at=capture, event_ts=timestamp,
                )
                data["as_of"] = data["snapshot"]["as_of"] = cycle
                registered = forecast_record()
                registered["payload"]["metric"]["source"]["field"] = field
                self.assertEqual(
                    validate_forecast_outcomes(
                        data["forecast_outcomes"], data=data, records=[registered],
                    ),
                    [],
                )

    def test_structured_quote_rejects_event_time_order_violations(self):
        cases = (
            {
                "name": "before-target",
                "data": outcome_input(
                    structured=True,
                    observed_at="2026-10-17T20:07:32.379Z",
                    event_ts=1792195184,
                ),
                "forecast": forecast_record(
                    horizon={
                        "label": "stale observation",
                        "target_at": "2026-10-17T20:00:00Z",
                        "observation_window_seconds": 3600,
                    }
                ),
                "expected": ["forecast_outcome_time_invalid:0:event_before_target"],
                "field": "last.price",
                "as_of": "2026-10-17T20:08:00Z",
            },
            {
                "name": "after-capture",
                "data": outcome_input(
                    structured=True,
                    observed_at="2026-09-17T16:01:00Z",
                    event_ts="2026-09-17T16:02:00Z",
                ),
                "forecast": forecast_record(),
                "expected": ["forecast_outcome_time_invalid:0:event_after_capture"],
            },
            {
                "name": "after-window",
                "data": outcome_input(
                    structured=True,
                    observed_at="2026-09-17T16:50:01Z",
                    event_ts="2026-09-17T16:50:01Z",
                ),
                "forecast": forecast_record(),
                "expected": [
                    "forecast_outcome_time_invalid:0:after_window",
                    "forecast_outcome_time_invalid:0:event_after_window",
                ],
                "as_of": "2026-09-17T16:51:00Z",
            },
            {
                "name": "after-cycle",
                "data": outcome_input(
                    structured=True,
                    observed_at="2026-09-17T16:03:00Z",
                    event_ts="2026-09-17T16:03:00Z",
                ),
                "forecast": forecast_record(),
                "expected": [
                    "forecast_outcome_time_invalid:0:after_cycle",
                    "forecast_outcome_time_invalid:0:event_after_cycle",
                ],
                "as_of": "2026-09-17T16:02:00Z",
            },
        )
        for case in cases:
            with self.subTest(name=case["name"]):
                data = case["data"]
                if "as_of" in case:
                    data["as_of"] = case["as_of"]
                    data["snapshot"]["as_of"] = case["as_of"]
                forecast = case["forecast"]
                if case.get("field") is not None:
                    forecast["payload"]["metric"]["source"]["field"] = case["field"]
                self.assertEqual(
                    validate_forecast_outcomes(
                        data["forecast_outcomes"],
                        data=data,
                        records=[forecast],
                    ),
                    case["expected"],
                )

    def test_host_cannot_supply_an_observed_value_or_grade(self):
        data = outcome_input()
        data["forecast_outcomes"][0]["observed_value"] = 999.0
        self.assertIn(
            "forecast_outcome_invalid:0:fields",
            validate_forecast_outcomes(
                data["forecast_outcomes"],
                data=data,
                records=[forecast_record()],
            ),
        )

    def test_observation_before_target_is_refused(self):
        data = outcome_input(observed_at="2026-09-17T15:49:59Z")
        self.assertIn(
            "forecast_outcome_time_invalid:0:before_target",
            validate_forecast_outcomes(
                data["forecast_outcomes"],
                data=data,
                records=[forecast_record()],
            ),
        )

    def test_nested_cycle_time_blocks_a_late_observation(self):
        data = outcome_input(observed_at="2026-09-17T16:03:00Z")
        data["as_of"] = "2026-09-17T16:04:00Z"
        data["snapshot"]["as_of"] = "2026-09-17T16:00:00Z"
        self.assertIn(
            "forecast_outcome_time_invalid:0:after_cycle",
            validate_forecast_outcomes(
                data["forecast_outcomes"],
                data=data,
                records=[forecast_record()],
            ),
        )

    def test_observation_after_window_is_refused(self):
        data = outcome_input(observed_at="2026-09-17T16:50:01Z")
        data["as_of"] = "2026-09-17T16:51:00Z"
        data["snapshot"]["as_of"] = "2026-09-17T16:51:00Z"
        self.assertIn(
            "forecast_outcome_time_invalid:0:after_window",
            validate_forecast_outcomes(
                data["forecast_outcomes"],
                data=data,
                records=[forecast_record()],
            ),
        )

    def test_source_mismatch_is_refused(self):
        data = outcome_input(stable_ref="ibkr://price/OTHER")
        self.assertIn(
            "forecast_outcome_tool_call_invalid:0:stable_ref",
            validate_forecast_outcomes(
                data["forecast_outcomes"],
                data=data,
                records=[forecast_record()],
            ),
        )

    def test_host_summary_cannot_measure_forecast(self):
        data = outcome_input(origin="host_summary")
        self.assertIn(
            "forecast_outcome_tool_call_invalid:0:capture_origin",
            validate_forecast_outcomes(
                data["forecast_outcomes"],
                data=data,
                records=[forecast_record()],
            ),
        )

    def test_unrelated_provider_or_metric_dict_is_not_treated_as_structured_quote(self):
        cases = (
            (
                "other-metric",
                lambda forecast: forecast["payload"]["metric"].__setitem__(
                    "name",
                    "closing_price",
                ),
                [],
            ),
            (
                "other-provider",
                lambda forecast: forecast["payload"]["metric"]["source"].__setitem__(
                    "tool",
                    "Other Broker",
                ),
                ["forecast_outcome_tool_call_invalid:0:tool"],
            ),
        )
        for name, mutate, extra_errors in cases:
            with self.subTest(name=name):
                data = outcome_input(structured=True)
                forecast = forecast_record()
                mutate(forecast)
                errors = validate_forecast_outcomes(
                    data["forecast_outcomes"],
                    data=data,
                    records=[forecast],
                )
                self.assertIn("forecast_outcome_value_invalid:0:number", errors)
                for error in extra_errors:
                    self.assertIn(error, errors)

    def test_malformed_provenance_is_a_refusal_not_a_crash(self):
        data = outcome_input()
        del data["research"][0]["tool_calls"][0]["provenance"]
        self.assertIn(
            "forecast_outcome_tool_call_invalid:0:unknown",
            validate_forecast_outcomes(
                data["forecast_outcomes"],
                data=data,
                records=[forecast_record()],
            ),
        )

    def test_one_terminal_row_per_forecast(self):
        data = outcome_input()
        data["forecast_outcomes"].append(
            dict(data["forecast_outcomes"][0])
        )
        self.assertIn(
            f"forecast_outcome_duplicate_forecast:1:{FORECAST_ID}",
            validate_forecast_outcomes(
                data["forecast_outcomes"],
                data=data,
                records=[forecast_record()],
            ),
        )

    def test_existing_terminal_record_is_refused(self):
        data = outcome_input()
        outcome = {
            "record_id": f"forecast-outcome:{FORECAST_ID}",
            "record_type": "forecast_outcome",
            "payload": {"forecast_id": FORECAST_ID},
        }
        self.assertIn(
            f"forecast_outcome_already_measured:0:{FORECAST_ID}",
            validate_forecast_outcomes(
                data["forecast_outcomes"],
                data=data,
                records=[forecast_record(), outcome],
            ),
        )


class ForecastOutcomePersistenceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="forecast-outcome-"))
        self.journal = AuditJournal(self.root / "journal.jsonl")
        self.forecast = forecast_record()
        self.journal.append(
            record_id=self.forecast["record_id"],
            record_type=self.forecast["record_type"],
            agent="test",
            payload=dict(self.forecast["payload"]),
        )
        for record_id, record_type in (
            ("cycle-receipt:cycle-outcome", "cycle_receipt"),
            ("cycle-stage:cycle-outcome:decision", "cycle_stage"),
            ("tool-provenance:cycle-outcome", "tool_provenance"),
            ("cycle-stage:cycle-outcome:research_director", "cycle_stage"),
        ):
            self.journal.append(
                record_id=record_id,
                record_type=record_type,
                agent="test",
                payload={
                    "cycle_id": "cycle-outcome",
                    **({
                        "snapshot_id": "outcome.json:pending",
                    } if record_type == "cycle_receipt" else {}),
                },
            )

    def test_runtime_extracts_and_resolves_connector_value(self):
        data = outcome_input(value=130.0)
        added = persist_forecast_outcomes(
            data,
            self.journal,
            {"cycle_id": "cycle-outcome"},
            all_records=self.journal.read(),
        )
        self.assertEqual(added, 1)
        record = next(
            row for row in self.journal.read()
            if row.get("record_type") == "forecast_outcome"
        )
        self.assertEqual(
            record["record_id"],
            f"forecast-outcome:{FORECAST_ID}",
        )
        self.assertEqual(record["payload"]["schema_version"], 1)
        self.assertNotIn("event_at", record["payload"])
        self.assertEqual(record["payload"]["observed_value"], 130.0)
        self.assertEqual(record["payload"]["resolved_outcome"], 1)
        self.assertNotIn("brier_component", record["payload"])
        self.assertTrue(self.journal.validate()["valid"])

    def test_structured_quote_persists_schema_two_and_normalizes_event_at(self):
        data = outcome_input(
            structured=True,
            value=151.0,
            event_ts="2026-09-17T17:55:00+02:00",
        )
        data_copy = copy.deepcopy(data["research"][0]["tool_calls"][0]["result"])
        forecast_copy = copy.deepcopy(self.forecast["payload"])
        added = persist_forecast_outcomes(
            data,
            self.journal,
            {"cycle_id": "cycle-outcome"},
            all_records=self.journal.read(),
        )
        self.assertEqual(added, 1)
        record = next(
            row for row in self.journal.read()
            if row.get("record_type") == "forecast_outcome"
        )
        self.assertEqual(record["payload"]["schema_version"], 2)
        self.assertEqual(record["payload"]["event_at"], "2026-09-17T15:55:00Z")
        self.assertEqual(record["payload"]["observed_at"], "2026-09-17T16:01:00Z")
        self.assertEqual(record["payload"]["observed_value"], 151.0)
        self.assertEqual(record["payload"]["resolved_outcome"], 1)
        self.assertEqual(data["research"][0]["tool_calls"][0]["result"], data_copy)
        self.assertEqual(self.forecast["payload"], forecast_copy)
        self.assertEqual(
            persist_forecast_outcomes(
                data,
                self.journal,
                {"cycle_id": "cycle-outcome"},
                all_records=self.journal.read(),
            ),
            0,
        )
        self.assertTrue(self.journal.validate()["valid"])

    def test_structured_quote_dotted_price_field_rejects_stale_event_before_write(self):
        forecast = forecast_record(
            forecast_id="forecast-vrt-price-stale",
            horizon={
                "label": "stale observation",
                "target_at": "2026-10-17T20:00:00Z",
                "observation_window_seconds": 3600,
            },
        )
        forecast["payload"]["metric"]["source"]["field"] = "last.price"
        self.journal.append(
            record_id=forecast["record_id"],
            record_type=forecast["record_type"],
            agent="test",
            payload=dict(forecast["payload"]),
        )
        data = outcome_input(
            structured=True,
            observed_at="2026-10-17T20:07:32.379Z",
            event_ts=1792195184,
            value=151.0,
        )
        data["as_of"] = "2026-10-17T20:08:00Z"
        data["snapshot"]["as_of"] = "2026-10-17T20:08:00Z"
        data["forecast_outcomes"][0]["forecast_id"] = forecast["payload"][
            "forecast_id"
        ]
        with self.assertRaisesRegex(
            ValueError,
            "forecast_outcome_reconciliation_failed:forecast_outcome_time_invalid:0:event_before_target",
        ):
            persist_forecast_outcomes(
                data,
                self.journal,
                {"cycle_id": "cycle-outcome"},
                all_records=self.journal.read(),
            )
        self.assertFalse(
            any(
                row.get("record_type") == "forecast_outcome"
                and row.get("payload", {}).get("forecast_id")
                == forecast["payload"]["forecast_id"]
                for row in self.journal.read()
            )
        )

    def test_epoch_second_quote_persists_without_mutating_input(self):
        event = datetime(2026, 9, 17, 15, 55, tzinfo=timezone.utc)
        data = outcome_input(structured=True, event_ts=int(event.timestamp()))
        before = copy.deepcopy(data)
        self.assertEqual(
            persist_forecast_outcomes(
                data, self.journal, {"cycle_id": "cycle-outcome"},
                all_records=self.journal.read(),
            ),
            1,
        )
        payload = self.journal.read()[-1]["payload"]
        self.assertEqual(payload["schema_version"], 2)
        self.assertEqual(payload["event_at"], "2026-09-17T15:55:00Z")
        self.assertEqual(payload["observed_at"], "2026-09-17T16:01:00Z")
        self.assertEqual(payload["observed_value"], 130.0)
        self.assertEqual(data, before)
        self.assertEqual(
            persist_forecast_outcomes(
                data, self.journal, {"cycle_id": "cycle-outcome"},
                all_records=self.journal.read(),
            ),
            0,
        )

    def test_invalidation_remains_measured(self):
        data = outcome_input(value=100.0)
        data["forecast_outcomes"][0]["invalidation_reason"] = (
            "A current filing invalidated the thesis."
        )
        persist_forecast_outcomes(
            data,
            self.journal,
            {"cycle_id": "cycle-outcome"},
            all_records=self.journal.read(),
        )
        summary = forecast_outcome_summary(self.journal.read())
        self.assertEqual(summary["measured_count"], 1)
        self.assertNotIn("event_at", summary["recent"][0])
        self.assertEqual(summary["invalidated_count"], 1)
        self.assertEqual(summary["matured_count"], 1)
        self.assertEqual(summary["calibration"]["n"], 1)
        self.assertEqual(
            summary["calibration"]["source"],
            "persisted_forecast_outcomes",
        )

    def test_overdue_forecast_stays_in_matured_denominator(self):
        now = datetime(2026, 9, 17, 17, 0, tzinfo=timezone.utc)
        ledger = forecast_ledger_summary(self.journal.read(), now=now)
        self.assertEqual(ledger["overdue_count"], 1)
        self.assertEqual(
            overdue_forecast_ids(self.journal.read(), now=now),
            [FORECAST_ID],
        )
        summary = forecast_outcome_summary(self.journal.read())
        # Wall-clock summary remains descriptive; deterministic deadline
        # behavior is covered by the injected ledger assertion above.
        self.assertEqual(summary["measured_count"], 0)

    def test_overdue_forecast_does_not_block_new_registration(self):
        data = valid_input()
        self.journal.append(
            record_id="opportunity-event:vrt-special-situation",
            record_type="opportunity_event",
            agent="test",
            payload={"opportunity_id": "vrt-special-situation"},
        )
        data["forecast_registrations"] = [forecast(
            forecast_id="new-forecast",
            horizon={
                "label": "later",
                "target_at": "2026-10-01T20:00:00Z",
                "observation_window_seconds": 3600,
            },
        )]
        errors = validate_forecast_registrations(
            data["forecast_registrations"],
            data=data,
            records=self.journal.read(),
        )
        self.assertEqual(errors, [])

    def test_superseded_unmeasured_forecast_still_becomes_overdue(self):
        revised = forecast_payload(
            forecast_id="forecast-revision",
            supersedes_forecast_id=FORECAST_ID,
            horizon={
                "label": "later horizon",
                "target_at": "2026-10-01T20:00:00Z",
                "observation_window_seconds": 3600,
            },
        )
        self.journal.append(
            record_id="forecast:forecast-revision",
            record_type="forecast_registered",
            agent="test",
            payload=revised,
        )
        self.assertIn(
            FORECAST_ID,
            overdue_forecast_ids(
                self.journal.read(),
                now=datetime(
                    2026, 9, 17, 17, 0, tzinfo=timezone.utc,
                ),
            ),
        )

    def test_backfill_recovers_only_journal_bound_observation(self):
        data = outcome_input()
        path = self.root / "outcome.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        from .accepted_inputs import input_fingerprint

        receipt = copy.deepcopy(next(
            row for row in self.journal.read()
            if row.get("record_id") == "cycle-receipt:cycle-outcome"
        ))
        receipt["payload"]["snapshot_id"] = (
            f"outcome:{input_fingerprint(data)}"
        )
        # Replace the test journal with the same records and corrected receipt.
        lines = []
        for row in self.journal.read():
            if row.get("record_id") == receipt["record_id"]:
                row = receipt
            lines.append(json.dumps(row))
        self.journal.path.write_text("\n".join(lines) + "\n")

        self.assertEqual(
            backfill_forecast_outcomes(
                [path],
                self.journal,
                all_records=self.journal.read(),
            ),
            1,
        )
        self.assertEqual(
            backfill_forecast_outcomes(
                [path],
                self.journal,
                all_records=self.journal.read(),
            ),
            0,
        )

    def test_backfill_skips_forecast_measured_by_another_cycle(self):
        # 2026-10-30 executor crash: a forecast measured by one cycle (or the
        # stable_ref recovery) and carried by another accepted input made
        # every pass raise forecast_outcome_already_measured.
        data = outcome_input()
        path = self.root / "outcome.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        from .accepted_inputs import input_fingerprint

        receipt = copy.deepcopy(next(
            row for row in self.journal.read()
            if row.get("record_id") == "cycle-receipt:cycle-outcome"
        ))
        receipt["payload"]["snapshot_id"] = (
            f"outcome:{input_fingerprint(data)}"
        )
        lines = []
        for row in self.journal.read():
            if row.get("record_id") == receipt["record_id"]:
                row = receipt
            lines.append(json.dumps(row))
        self.journal.path.write_text("\n".join(lines) + "\n")
        persist_forecast_outcomes(
            data,
            self.journal,
            {"cycle_id": "cycle-earlier-measure"},
            all_records=self.journal.read(),
        )
        outcome_ids = [
            row["record_id"] for row in self.journal.read()
            if row.get("record_type") == "forecast_outcome"
        ]

        self.assertEqual(
            backfill_forecast_outcomes(
                [path],
                self.journal,
                all_records=self.journal.read(),
            ),
            0,
        )
        self.assertEqual(
            [
                row["record_id"] for row in self.journal.read()
                if row.get("record_type") == "forecast_outcome"
            ],
            outcome_ids,
        )

    def test_singular_outcome_key_is_refused(self):
        data = outcome_input()
        del data["forecast_outcomes"]
        data["forecast_outcome"] = []
        from .run_host_cycle import validate_input

        self.assertIn(
            "forecast_outcome_lookalike_key_unsupported:forecast_outcome",
            validate_input(
                data,
                "lookalike.json",
                records=[forecast_record()],
                require_full_schema=True,
            ),
        )


MISS_SCORING_CUTOVER = "runtime.miss_scoring_cutover.MISS_SCORING_EFFECTIVE_AT"


class AdverseInvalidationScoringTests(unittest.TestCase):
    """N10: a forecast is not invalidated by its own falsifier. The outcome
    cycle's as_of is 2026-09-17T16:02:00Z; the cutover is patched around it.
    """

    setUp = ForecastOutcomePersistenceTests.setUp

    def persist(self, value, reason):
        data = outcome_input(value=value)
        data["forecast_outcomes"][0]["invalidation_reason"] = reason
        warnings = forecast_invalidation_warnings(
            data["forecast_outcomes"],
            data=data,
            records=self.journal.read(),
        )
        persist_forecast_outcomes(
            data,
            self.journal,
            {"cycle_id": "cycle-outcome"},
            all_records=self.journal.read(),
        )
        payload = next(
            row["payload"] for row in self.journal.read()
            if row.get("record_type") == "forecast_outcome"
        )
        return warnings, payload

    def test_adverse_outcome_invalidated_by_its_own_falsifier_is_a_miss(self):
        reason = "VRT ended below its baseline, so the up call is invalid."
        with mock.patch(MISS_SCORING_CUTOVER, "2026-09-17T00:00:00Z"):
            warnings, payload = self.persist(100.0, reason)
        self.assertEqual(
            warnings,
            [f"forecast_adverse_invalidation_declined:0:{FORECAST_ID}"],
        )
        self.assertEqual(payload["resolved_outcome"], 0)
        self.assertIs(payload["invalidated"], False)
        self.assertEqual(
            payload["invalidation_declined"], "adverse_outcome_is_a_miss")
        self.assertEqual(payload["invalidation_reason"], reason)
        summary = forecast_outcome_summary(self.journal.read())
        self.assertEqual(summary["invalidated_count"], 0)
        self.assertEqual(summary["outcome_counts"]["resolved_false"], 1)

    def test_before_cutover_the_declared_invalidation_is_kept(self):
        with mock.patch(MISS_SCORING_CUTOVER, "2026-09-18T00:00:00Z"):
            warnings, payload = self.persist(100.0, "A filing broke it.")
        self.assertEqual(warnings, [])
        self.assertIs(payload["invalidated"], True)
        self.assertNotIn("invalidation_declined", payload)

    def test_invalidated_hit_hides_no_miss_and_is_unchanged(self):
        with mock.patch(MISS_SCORING_CUTOVER, "2026-09-17T00:00:00Z"):
            warnings, payload = self.persist(130.0, "A filing broke it.")
        self.assertEqual(warnings, [])
        self.assertEqual(payload["resolved_outcome"], 1)
        self.assertIs(payload["invalidated"], True)
        self.assertNotIn("invalidation_declined", payload)


if __name__ == "__main__":
    unittest.main()


# 2026-10-30 (#416): qzj-price-direction-20261029-v1 froze stable_ref
# "NYSE:QZJ"; the host's measuring calls declared it as provenance
# stable_ref (qzjforecast3, nested) or the call's stable_ref (qzjoutcome2,
# flat), next to a uri source ref with the contract id. The semantic
# builder dropped it and admission dropped every outcome as
# forecast_outcome_tool_call_invalid:0:stable_ref.
QZJ_REF = "NYSE:QZJ"


def whr_semantic_call(*, stable_ref=QZJ_REF, flat=False):
    """qzjforecast3's measuring call, synthetic price and times."""
    provenance = {
        "result_origin": "connector_response",
        "stable_ref": stable_ref,
        "observed_at": "2026-09-17T16:01:00Z",
        "source_refs": [{"kind": "uri",
                         "value": "ibkr://contract/13751/last"}],
        "capture": {"capture_origin": "direct_connector_response",
                    "redactions": [], "representation": "canonical_response",
                    "request_redactions": [], "schema_version": 1},
        "web_sources": [],
    }
    call = {
        "tool_call_id": "qzj-last-forecast", "kind": "connector_lookup",
        "tool": "Interactive Brokers (IBKR)", "action": "get_price_snapshot",
        "arguments": {"contract_id": 13751,
                      "market_data_names": ["last", "top_status"]},
        "result": {"last": 130.0, "top-status": {"status": "REALTIME"}},
        "observed_at": "2026-09-17T16:01:00Z",
        "source_refs": list(provenance["source_refs"]),
    }
    if flat:
        return {**call, "stable_ref": stable_ref, "source_refs": []}
    return {**call, "provenance": provenance}


def whr_forecast_record():
    metric = copy.deepcopy(forecast_payload()["metric"])
    metric.pop("baseline_age_seconds", None)
    metric["source"] = {**metric["source"], "stable_ref": QZJ_REF,
                        "instrument_ref": "QZJ"}
    return forecast_record(metric=metric)


def whr_input(semantic_call):
    data = outcome_input()
    built = _canonical_call(semantic_call, pointer="/research/0/tool_calls/0",
                            pointer_map={},
                            canonical_pointer="/research/0/tool_calls/0")
    built["tool_call_id"] = data["research"][0]["tool_calls"][0][
        "tool_call_id"]
    data["research"][0]["tool_calls"][0] = built
    return data


class DeclaredStableRefTests(unittest.TestCase):

    def errors(self, data):
        return validate_forecast_outcomes(
            data["forecast_outcomes"], data=data,
            records=[whr_forecast_record()])

    def test_the_declared_stable_ref_reaches_the_canonical_call(self):
        for flat in (False, True):
            with self.subTest(flat=flat):
                data = whr_input(whr_semantic_call(flat=flat))
                refs = data["research"][0]["tool_calls"][0]["provenance"][
                    "source_refs"]
                self.assertIn({"kind": "stable_ref", "value": QZJ_REF}, refs)
                self.assertEqual(self.errors(data), [])

    def test_another_instrument_still_does_not_measure_it(self):
        for flat in (False, True):
            with self.subTest(flat=flat):
                data = whr_input(whr_semantic_call(stable_ref="NYSE:XYZ",
                                                   flat=flat))
                self.assertIn(
                    "forecast_outcome_tool_call_invalid:0:stable_ref",
                    self.errors(data))
        # No declared stable_ref: the contract uri alone is not the frozen
        # reference.
        call = whr_semantic_call()
        del call["provenance"]["stable_ref"]
        self.assertIn("forecast_outcome_tool_call_invalid:0:stable_ref",
                      self.errors(whr_input(call)))


class StableRefRecoveryTests(unittest.TestCase):
    """The outcomes admission dropped for the lost stable_ref are recorded
    from the accepted semantic sources on the next pass, earliest first."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="stable-ref-recovery-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.root))
        (self.root / "host_input").mkdir()
        (self.root / "host_staging" / "accepted_sources").mkdir(parents=True)
        self.journal = AuditJournal(self.root / "audit" / "journal.jsonl")
        forecast = whr_forecast_record()
        self.journal.append(record_id=forecast["record_id"],
                            record_type=forecast["record_type"],
                            agent="test", payload=dict(forecast["payload"]))

    def accepted(self, cycle_id, semantic_call, *, codes=("stable_ref",)):
        """An accepted cycle whose admission dropped its outcome row."""
        data = outcome_input()
        data["cycle_id"] = cycle_id
        canonical = whr_input(semantic_call)["research"][0]["tool_calls"][0]
        # The persisted canonical input, built before the fix: no
        # stable_ref source ref, no outcome row.
        canonical["provenance"]["source_refs"] = [
            ref for ref in canonical["provenance"]["source_refs"]
            if ref["kind"] != "stable_ref"]
        data["research"][0]["tool_calls"][0] = canonical
        row = {**data.pop("forecast_outcomes")[0],
               "tool_call_id": semantic_call["tool_call_id"]}
        canonical["tool_call_id"] = semantic_call["tool_call_id"]
        data["forecast_outcomes"] = None
        (self.root / "host_input" / f"{cycle_id}.json").write_text(
            json.dumps(data))
        semantic = {"cycle_id": cycle_id, "forecast_outcomes": [row],
                    "research": [{"tool_calls": [semantic_call]}]}
        (self.root / "host_staging" / "accepted_sources"
         / f"{cycle_id}.semantic-{'a' * 64}.json").write_text(
             json.dumps(semantic))
        for record_id, record_type, payload in (
                (f"cycle-stage:{cycle_id}:research_director", "cycle_stage",
                 {"cycle_id": cycle_id}),
                (f"tool-provenance:{cycle_id}", "tool_provenance",
                 {"cycle_id": cycle_id}),
                (f"cycle-receipt:{cycle_id}", "cycle_receipt", {
                    "cycle_id": cycle_id, "status": "completed",
                    "host": {"input": f"{cycle_id}.json"},
                    "admission_quarantine": [
                        {"code": "forecast_outcome_tool_call_invalid",
                         "error": f"forecast_outcome_tool_call_invalid:0:{code}"}
                        for code in codes]})):
            self.journal.append(record_id=record_id, record_type=record_type,
                                agent="test", payload=payload)

    def recover(self):
        return recover_stable_ref_outcomes(self.root, self.journal,
                                           all_records=self.journal.read())

    def outcomes(self):
        return [row for row in self.journal.read()
                if row["record_type"] == "forecast_outcome"]

    def test_the_earliest_declared_measurement_is_recorded_once(self):
        undeclared = whr_semantic_call()
        del undeclared["provenance"]["stable_ref"]
        undeclared["tool_call_id"] = "qzj-last-1"
        flat = {**whr_semantic_call(flat=True), "tool_call_id": "qzj-last-2"}
        nested = {**whr_semantic_call(), "tool_call_id": "qzj-last-3"}
        self.accepted("cycle-20260917T155500Z-qzj1", undeclared)
        self.accepted("cycle-20260917T160000Z-qzj2", flat)
        self.accepted("cycle-20260917T160100Z-qzj3", nested)
        self.assertEqual(self.recover(), [FORECAST_ID])
        [record] = self.outcomes()
        payload = record["payload"]
        self.assertEqual((payload["cycle_id"], payload["tool_call_id"],
                          payload["observed_value"]),
                         ("cycle-20260917T160000Z-qzj2", "qzj-last-2", 130.0))
        self.assertEqual(payload["recovered_from"], {
            "source": "host_staging/accepted_sources/"
                      f"cycle-20260917T160000Z-qzj2.semantic-{'a' * 64}.json",
            "dropped_as": "forecast_outcome_tool_call_invalid:0:stable_ref",
            "stable_ref": QZJ_REF})
        self.assertEqual(self.recover(), [])
        self.assertEqual(len(self.outcomes()), 1)

    def test_nothing_for_another_instrument_or_another_drop(self):
        self.accepted("cycle-20260917T160000Z-qzj2",
                      whr_semantic_call(stable_ref="NYSE:XYZ"))
        self.accepted("cycle-20260917T160100Z-qzj3", whr_semantic_call(),
                      codes=("stable_ref", "capture_origin"))
        self.assertEqual(self.recover(), [])
        self.assertEqual(self.outcomes(), [])

