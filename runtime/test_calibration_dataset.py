import hashlib
import json
import unittest
from datetime import date, datetime, timedelta, timezone

from .calibration_dataset import empirical_calibration_summary
from .forecast_skill import frozen_base_rates
from .us_trading_calendar import (
    nyse_holidays,
    session_date,
    trading_days_after,
)


def forecast_record(
    forecast_id,
    *,
    cycle_id,
    decision_status="recommended",
    kind="direction",
    direction="up",
    unit="currency",
    target_at="2026-09-18T10:00:00Z",
    opportunity_id="opportunity-one",
    probability=0.7,
    registered_at=None,
):
    return {
        "record_id": f"forecast:{forecast_id}",
        "record_type": "forecast_registered",
        "payload": {
            **(
                {"registered_at": registered_at}
                if registered_at is not None
                else {}
            ),
            "forecast_id": forecast_id,
            "cycle_id": cycle_id,
            "opportunity_id": opportunity_id,
            "decision": {
                "cycle_id": cycle_id,
                "status": decision_status,
            },
            "metric": {
                "unit": unit,
                "baseline_value": 100.0,
            },
            "horizon": {
                "target_at": target_at,
                "observation_window_seconds": 3600,
            },
            "expectation": {
                "kind": kind,
                "direction": direction,
            },
            "confidence_probability": probability,
        },
    }


def outcome_record(
    forecast_id,
    *,
    resolved=1,
    delta=5.0,
    invalidated=False,
    schema_version=None,
    event_at=None,
    probability=0.7,
    observed_at="2026-09-18T10:05:00Z",
):
    payload = {
        "record_id": f"forecast-outcome:{forecast_id}",
        "record_type": "forecast_outcome",
        "payload": {
            "forecast_id": forecast_id,
            "resolved_outcome": resolved,
            "delta_from_baseline": delta,
            "invalidated": invalidated,
            "confidence_probability": probability,
            "observed_at": observed_at,
            "observed_value": 105.0,
        },
    }
    if schema_version is not None:
        payload["payload"]["schema_version"] = schema_version
    if event_at is not None:
        payload["payload"]["event_at"] = event_at
    return payload


def reconciliation(reconciliation_id, *, recommendation_id,
                   status="accepted_unchanged", supersedes=None,
                   execution_state="executed", field_changes=()):
    return {
        "record_id": f"instruction-reconciliation:{reconciliation_id}",
        "record_type": "instruction_reconciliation",
        "payload": {
            "reconciliation_id": reconciliation_id,
            "supersedes_reconciliation_id": supersedes,
            "recommendation_id": recommendation_id,
            "instruction_id": "102",
            "status": status,
            "submission_state": "submitted",
            "execution_state": execution_state,
            "field_changes": list(field_changes),
            "disagreements": [],
        },
    }


def receipt(cycle_id):
    return {
        "record_id": f"cycle-receipt:{cycle_id}",
        "record_type": "cycle_receipt",
        "payload": {"cycle_id": cycle_id},
    }


def opportunity_event(opportunity_id, *, instrument,
                      instrument_type="equity"):
    return {
        "record_id": f"opportunity-event:{opportunity_id}",
        "record_type": "opportunity_event",
        "payload": {
            "opportunity_id": opportunity_id,
            "identity": {
                "instrument": instrument,
                "instrument_type": instrument_type,
            },
        },
    }


def _utc(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _iso(value):
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def resolved_forecast(forecast_id, *, resolved, probability=0.7,
                      kind="direction", target_at="2026-09-18T10:00:00Z",
                      opportunity_id="opportunity-one", invalidated=False,
                      with_receipt=True, registered_at=None):
    """Receipt, registration (one minute before target unless given) and an
    outcome observed five minutes after target, in journal order."""
    target = _utc(target_at)
    observed = _iso(target + timedelta(minutes=5))
    cycle_id = f"cycle-{forecast_id}"
    return [
        *([receipt(cycle_id)] if with_receipt else []),
        forecast_record(
            forecast_id,
            cycle_id=cycle_id,
            kind=kind,
            target_at=target_at,
            opportunity_id=opportunity_id,
            probability=probability,
            registered_at=(
                registered_at or _iso(target - timedelta(minutes=1))),
        ),
        outcome_record(
            forecast_id,
            resolved=resolved,
            probability=probability,
            observed_at=observed,
            invalidated=invalidated,
        ),
    ]


def series(prefix, outcomes, *, start="2026-09-18T10:00:00Z", **kwargs):
    """Sequential forecasts ten minutes apart, so each outcome is observed
    before the next registration."""
    return [
        record
        for index, value in enumerate(outcomes)
        for record in resolved_forecast(
            f"{prefix}{index}",
            resolved=value,
            target_at=_iso(_utc(start) + timedelta(minutes=10 * index)),
            **kwargs,
        )
    ]


NEW_FIELDS = ("skill_vs_frozen_base_rate", "clustered")


def existing_fields_fixture():
    return [
        forecast_record("f1", cycle_id="r1"),
        outcome_record("f1", resolved=1),
        reconciliation("x1", recommendation_id="r1"),
        forecast_record("f2", cycle_id="r2"),
        outcome_record("f2", resolved=0, invalidated=True),
        forecast_record(
            "f3", cycle_id="r3", kind="range", direction=None,
            unit="percent",
        ),
        outcome_record("f3", resolved=1, delta=-2.0),
        reconciliation(
            "x2", recommendation_id="r3", status="rejected",
            execution_state="not_observed",
        ),
        forecast_record(
            "f4", cycle_id="research", decision_status="researching"),
        reconciliation("x3", recommendation_id="other"),
        opportunity_event("opportunity-one", instrument="qxyz"),
        *series("s", [1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 1, 0]),
    ]


class EmpiricalCalibrationTests(unittest.TestCase):
    def test_directional_accepted_forecast_is_measured_without_accuracy_label(self):
        records = [
            forecast_record("f1", cycle_id="r1"),
            outcome_record("f1", resolved=1),
            reconciliation("x1", recommendation_id="r1"),
        ]
        summary = empirical_calibration_summary(records)
        self.assertNotIn("event_at", summary["recent_rows"][0])
        directional = summary["directional_decision_metrics"]
        self.assertEqual(
            directional["accepted_direction_forecast_true_rate"],
            {
                "numerator": 1,
                "denominator": 1,
                "value": 1.0,
                "status": "denominator_present",
            },
        )
        self.assertNotIn("accuracy", str(summary).lower())

    def test_invalidated_outcomes_count_only_in_the_inclusive_metrics(self):
        records = [
            forecast_record("f1", cycle_id="r1"),
            outcome_record("f1", resolved=1),
            forecast_record("f2", cycle_id="r2"),
            outcome_record("f2", resolved=0, invalidated=True),
        ]
        summary = empirical_calibration_summary(records)
        existing = summary["directional_decision_metrics"]
        inclusive = summary["directional_including_invalidated"]
        self.assertEqual(
            existing["recommended_direction_forecast_true_rate"],
            {
                "numerator": 1,
                "denominator": 1,
                "value": 1.0,
                "status": "denominator_present",
            },
        )
        self.assertEqual(existing["invalidated_direction_rows_excluded"], 1)
        self.assertNotIn("invalidated_direction_rows_included", existing)
        self.assertEqual(
            inclusive["recommended_direction_forecast_true_rate"],
            {
                "numerator": 1,
                "denominator": 2,
                "value": 0.5,
                "status": "denominator_present",
            },
        )
        self.assertEqual(inclusive["invalidated_direction_rows_included"], 1)
        self.assertNotIn("invalidated_direction_rows_excluded", inclusive)
        self.assertEqual(
            summary["resolver_directional_including_invalidated"][
                "recommended_direction_forecast_true_rate"
            ]["denominator"],
            0,
        )

    def test_range_forecasts_never_enter_directional_metrics(self):
        records = [
            forecast_record(
                "f1",
                cycle_id="r1",
                kind="range",
                direction=None,
            ),
            outcome_record("f1", resolved=1),
            reconciliation("x1", recommendation_id="r1"),
        ]
        summary = empirical_calibration_summary(records)
        self.assertEqual(
            summary["directional_decision_metrics"][
                "accepted_direction_forecast_true_rate"
            ]["denominator"],
            0,
        )
        self.assertEqual(
            summary["forecast_outcome_calibration"]["n"],
            1,
        )

    def test_rejected_true_rate_is_not_called_trade_counterfactual(self):
        records = [
            forecast_record("f1", cycle_id="r1"),
            outcome_record("f1", resolved=1),
            reconciliation(
                "x1",
                recommendation_id="r1",
                status="rejected",
                execution_state="not_observed",
            ),
        ]
        summary = empirical_calibration_summary(records)
        metric = summary["directional_decision_metrics"][
            "rejected_direction_forecast_true_rate"
        ]
        self.assertEqual(metric["value"], 1.0)
        self.assertIn("not a fill", metric["what_this_means"])

    def test_unmatched_records_remain_visible(self):
        records = [
            forecast_record(
                "f1",
                cycle_id="research-cycle",
                decision_status="researching",
            ),
            reconciliation("x1", recommendation_id="other-cycle"),
        ]
        summary = empirical_calibration_summary(records)
        self.assertEqual(
            summary["unresolved"]["unmatched_forecasts"], 1)
        self.assertEqual(
            summary["unresolved"]["unmatched_reconciliations"], 1)

    def test_multiple_reconciliations_are_not_collapsed(self):
        records = [
            forecast_record("f1", cycle_id="r1"),
            outcome_record("f1"),
            reconciliation("x1", recommendation_id="r1"),
            reconciliation(
                "x2",
                recommendation_id="r1",
                status="rejected",
            ),
        ]
        summary = empirical_calibration_summary(records)
        row = summary["recent_rows"][0]
        self.assertEqual(len(row["reconciliation_ids"]), 2)
        self.assertTrue(row["reconciliation_conflict"])
        self.assertIsNone(row["reconciliation_status"])

    def test_timing_deltas_are_stratified_by_unit_kind_direction(self):
        records = [
            forecast_record("f1", cycle_id="r1"),
            outcome_record("f1", delta=5.0),
            forecast_record(
                "f2",
                cycle_id="r2",
                unit="percent",
                direction="down",
            ),
            outcome_record("f2", delta=-2.0),
        ]
        groups = empirical_calibration_summary(records)["timing_groups"]
        self.assertEqual(len(groups), 2)
        self.assertEqual(
            {(row["unit"], row["direction"]) for row in groups},
            {("currency", "up"), ("percent", "down")},
        )

    def test_implementation_preserves_modified_and_no_fill_counts(self):
        records = [
            reconciliation(
                "x1",
                recommendation_id="r1",
                status="accepted_modified",
                execution_state="not_observed",
                field_changes=({
                    "field": "limit_price",
                    "proposed": 10,
                    "submitted": 9.5,
                },),
            ),
        ]
        implementation = empirical_calibration_summary(records)[
            "implementation"
        ]
        self.assertEqual(
            implementation["counts_by_status"],
            {"accepted_modified": 1},
        )
        self.assertEqual(
            implementation["modification_field_counts"],
            {"limit_price": 1},
        )
        self.assertEqual(
            implementation["accepted_without_fill_count"], 1)

    def test_invalidated_forecast_stays_in_probability_calibration(self):
        records = [
            forecast_record("f1", cycle_id="r1"),
            outcome_record("f1", invalidated=True),
        ]
        summary = empirical_calibration_summary(records)
        self.assertEqual(
            summary["forecast_outcome_calibration"]["n"], 1)
        self.assertEqual(
            summary["directional_decision_metrics"][
                "invalidated_direction_rows_excluded"
            ],
            1,
        )

    def test_structured_quote_recent_feedback_exposes_event_at(self):
        records = [
            forecast_record("f1", cycle_id="r1"),
            outcome_record(
                "f1",
                resolved=1,
                schema_version=2,
                event_at="2026-09-18T10:05:00Z",
            ),
        ]
        summary = empirical_calibration_summary(records)
        self.assertEqual(summary["forecast_outcome_calibration"]["n"], 1)
        self.assertEqual(summary["recent_rows"][0]["event_at"], "2026-09-18T10:05:00Z")

    def test_invalid_v2_or_unknown_versions_are_excluded_from_calibration(self):
        cases = (
            (
                "malformed-v2",
                outcome_record(
                    "f1",
                    schema_version=2,
                    event_at="not-a-timestamp",
                ),
            ),
            (
                "unknown-version",
                outcome_record(
                    "f1",
                    schema_version=99,
                    event_at="2026-09-18T10:05:00Z",
                ),
            ),
        )
        for name, outcome in cases:
            with self.subTest(name=name):
                summary = empirical_calibration_summary([
                    forecast_record("f1", cycle_id="r1"),
                    outcome,
                ])
                self.assertEqual(summary["forecast_outcome_calibration"]["n"], 0)
                self.assertEqual(
                    summary["directional_decision_metrics"][
                        "recommended_direction_forecast_true_rate"
                    ]["denominator"],
                    0,
                )
                self.assertEqual(summary["timing_groups"], [])


def only_stratum(summary, field):
    strata = summary[field]["strata"]
    assert len(strata) == 1, strata
    return strata[0]


class FrozenBaseRateSkillTests(unittest.TestCase):
    def test_base_rate_is_frozen_from_the_prefix_before_the_receipt(self):
        records = [
            *series("t", [1] * 10),
            # The late cycle was admitted here, but its registration is
            # re-admitted only after ten misses were measured. They are
            # observed before its registration time, so only journal order
            # keeps them out.
            receipt("cycle-late"),
            *series("m", [0] * 10, start="2026-09-19T10:00:00Z"),
            *resolved_forecast(
                "late", resolved=1, with_receipt=False,
                target_at="2026-09-20T10:00:00Z",
            ),
        ]
        rates = frozen_base_rates(records)
        self.assertEqual(
            rates["late"], {"base_rate": 1.0, "prior_resolved": 10})
        self.assertEqual(
            rates["m9"], {"base_rate": 10 / 19, "prior_resolved": 19})
        later = frozen_base_rates([*records, *series("z", [0] * 5)])
        self.assertEqual({key: later[key] for key in rates}, rates)
        for end in range(len(records)):
            prefix = frozen_base_rates(records[:end])
            self.assertEqual(
                prefix, {key: rates[key] for key in prefix}, end)

    def test_base_rate_falls_back_below_ten_prior_in_the_stratum(self):
        records = [
            *series("t", [1] * 9),
            *series("r", [0] * 5, kind="range", start="2026-09-18T12:00:00Z"),
            *series("u", [1, 1], start="2026-09-18T14:00:00Z"),
        ]
        rates = frozen_base_rates(records)
        self.assertEqual(rates["t8"], {"base_rate": 0.5, "prior_resolved": 8})
        self.assertEqual(rates["u0"], {"base_rate": 0.5, "prior_resolved": 9})
        self.assertEqual(rates["u1"], {"base_rate": 1.0, "prior_resolved": 10})
        self.assertEqual(rates["r4"], {"base_rate": 0.5, "prior_resolved": 4})

    def test_late_admitted_cycle_ignores_outcomes_observed_after_it(self):
        # Registered (as_of) at 12:00 but admitted only after five misses
        # observed later that day were journaled.
        records = [
            *series("early", [1] * 9),
            # Observed exactly at the registration time: known by then.
            *resolved_forecast(
                "edge", resolved=1, target_at="2026-09-18T11:55:00Z"),
            *series("after", [0] * 5, start="2026-09-18T13:00:00Z"),
            *resolved_forecast(
                "late", resolved=1,
                target_at="2026-09-19T10:00:00Z",
                registered_at="2026-09-18T12:00:00Z",
            ),
        ]
        rates = frozen_base_rates(records)
        self.assertEqual(
            rates["late"], {"base_rate": 1.0, "prior_resolved": 10})
        # A registration time that cannot be read never counts priors.
        unreadable = next(
            record["payload"] for record in records
            if record["record_id"] == "forecast:late"
        )
        unreadable["registered_at"] = "not-a-time"
        self.assertEqual(
            frozen_base_rates(records)["late"],
            {"base_rate": 0.5, "prior_resolved": 0},
        )

    def test_brier_skill_matches_a_hand_computed_stratum(self):
        outcomes = [1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 1]
        records = [
            *series("s", outcomes),
            *resolved_forecast(
                "s11", resolved=0, invalidated=True,
                target_at="2026-09-18T11:50:00Z",
            ),
        ]
        summary = empirical_calibration_summary(records)
        row = only_stratum(summary, "skill_vs_frozen_base_rate")
        brier = (8 * 0.3 ** 2 + 4 * 0.7 ** 2) / 12
        # Ten forecasts below the minimum use 0.5; s10 sees 7 of 10 true
        # and the invalidated s11 sees 8 of 11.
        reference = (10 * 0.5 ** 2 + (1 - 0.7) ** 2 + (8 / 11) ** 2) / 12
        self.assertEqual(
            (row["stratum"], row["expectation_kind"], row["unit"]),
            ("host_measured", "direction", "currency"),
        )
        self.assertEqual(row["n"], 12)
        self.assertAlmostEqual(row["brier"], brier)
        self.assertAlmostEqual(
            row["brier"], summary["forecast_outcome_calibration"]["brier"])
        self.assertAlmostEqual(row["frozen_base_rate_brier"], reference)
        self.assertAlmostEqual(row["brier_skill"], 1 - brier / reference)
        self.assertIsNone(row["reason"])
        self.assertEqual(row["fallback_base_rate_n"], 10)
        self.assertEqual(row["invalidated_included"], 1)

    def test_brier_skill_is_null_with_a_reason(self):
        small = only_stratum(
            empirical_calibration_summary(series("s", [1] * 9)),
            "skill_vs_frozen_base_rate",
        )
        self.assertEqual(
            (small["n"], small["brier_skill"], small["reason"]),
            (9, None, "n_below_minimum"),
        )
        # Resolved outcomes without a usable probability still set the base
        # rate; every scored forecast then has a base rate equal to its
        # outcome, so the reference Brier is 0.
        records = [
            *series("p", [1] * 10, probability=None),
            *series("q", [1] * 10, start="2026-09-18T12:00:00Z"),
        ]
        zero = only_stratum(
            empirical_calibration_summary(records),
            "skill_vs_frozen_base_rate",
        )
        self.assertEqual(
            (zero["n"], zero["frozen_base_rate_brier"], zero["brier_skill"],
             zero["reason"]),
            (10, 0.0, None, "reference_brier_zero"),
        )


class ClusteredCalibrationTests(unittest.TestCase):
    def test_nyse_calendar_counts_weekends_and_holidays(self):
        self.assertEqual(
            sorted(nyse_holidays(2026)),
            [
                date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16),
                date(2026, 4, 3), date(2026, 5, 25), date(2026, 6, 19),
                date(2026, 7, 3), date(2026, 9, 7), date(2026, 11, 26),
                date(2026, 12, 25),
            ],
        )
        self.assertEqual(
            trading_days_after(date(2026, 10, 23), date(2026, 10, 28), cap=3),
            3,
        )
        self.assertEqual(
            trading_days_after(date(2026, 10, 23), date(2026, 10, 29), cap=3),
            4,
        )
        self.assertEqual(
            trading_days_after(date(2026, 11, 25), date(2026, 12, 1), cap=3),
            3,
        )
        utc = timezone.utc
        self.assertEqual(
            session_date(datetime(2026, 10, 24, 15, tzinfo=utc)),
            date(2026, 10, 26),
        )
        self.assertEqual(
            session_date(datetime(2026, 10, 24, 2, tzinfo=utc)),
            date(2026, 10, 23),
        )

    def test_clusters_span_weekends_and_holidays_by_single_linkage(self):
        def on(forecast_id, opportunity_id, target_day, resolved=1):
            return resolved_forecast(
                forecast_id,
                resolved=resolved,
                target_at=f"{target_day}T20:00:00Z",
                opportunity_id=opportunity_id,
            )

        records = [
            opportunity_event("opp-qxyz", instrument="qxyz"),
            opportunity_event("opp-qzxx", instrument="qzxx"),
            opportunity_event("opp-qyjk", instrument="qyjk"),
            # Friday to Wednesday is three trading days.
            *on("a1", "opp-qxyz", "2026-10-23"),
            *on("a2", "opp-qxyz", "2026-10-28"),
            # Thanksgiving: Wednesday to Tuesday is three trading days.
            *on("a3", "opp-qxyz", "2026-11-25"),
            *on("a4", "opp-qxyz", "2026-12-01", resolved=0),
            *on("a5", "opp-qxyz", "2026-12-07", resolved=0),
            *on("m1", "opp-qzxx", "2026-10-23"),
            # A chain: first and last are six trading days apart.
            *on("n1", "opp-qyjk", "2026-11-02"),
            *on("n2", "opp-qyjk", "2026-11-05"),
            *on("n3", "opp-qyjk", "2026-11-10"),
        ]
        row = only_stratum(
            empirical_calibration_summary(records), "clustered")
        self.assertEqual(
            (row["n"], row["effective_n"], row["largest_cluster"]),
            (9, 5, 3),
        )
        self.assertEqual(
            (row["underlying_fallback_n"], row["undated_n"]), (0, 0))

    def test_options_map_to_their_underlying_only_when_identity_names_it(self):
        target = "2026-10-23T20:00:00Z"
        records = [
            opportunity_event("opp-qxyz", instrument="qxyz"),
            opportunity_event(
                "opp-occ", instrument="qxyz  261120p00150000",
                instrument_type="opt",
            ),
            opportunity_event(
                "opp-bare", instrument="qxyz", instrument_type="option"),
            opportunity_event(
                "opp-free", instrument="qxyz nov26 150 put",
                instrument_type="option",
            ),
            *resolved_forecast(
                "e1", resolved=1, target_at=target, opportunity_id="opp-qxyz"),
            *resolved_forecast(
                "o1", resolved=1, target_at=target, opportunity_id="opp-occ"),
            *resolved_forecast(
                "o2", resolved=1, target_at=target, opportunity_id="opp-bare"),
            *resolved_forecast(
                "o3", resolved=1, target_at=target, opportunity_id="opp-free"),
        ]
        # The registered opportunity link wins over the opportunity id.
        linked = next(
            record["payload"] for record in records
            if record["record_id"] == "forecast:o1"
        )
        linked["opportunity_id"] = "opp-unknown"
        linked["opportunity"] = {"record_id": "opportunity-event:opp-occ"}
        row = only_stratum(
            empirical_calibration_summary(records), "clustered")
        self.assertEqual(
            (row["n"], row["effective_n"], row["underlying_fallback_n"]),
            (4, 2, 1),
        )

    def test_each_cluster_weighs_one_and_members_one_over_size(self):
        records = [
            opportunity_event("opp-qxyz", instrument="qxyz"),
            opportunity_event("opp-qzxx", instrument="qzxx"),
            *series(
                "a", [1, 1, 1], probability=0.8, opportunity_id="opp-qxyz"),
            *series("m", [0], probability=0.8, opportunity_id="opp-qzxx"),
        ]
        row = only_stratum(
            empirical_calibration_summary(records), "clustered")
        self.assertEqual((row["n"], row["effective_n"]), (4, 2))
        self.assertAlmostEqual(row["resolved_true_rate"], 0.75)
        self.assertAlmostEqual(row["cluster_weighted_resolved_true_rate"], 0.5)
        self.assertAlmostEqual(row["brier"], (3 * 0.04 + 0.64) / 4)
        self.assertAlmostEqual(
            row["cluster_weighted_brier"], (0.04 + 0.64) / 2)

    def test_existing_fields_are_byte_identical(self):
        summary = empirical_calibration_summary(existing_fields_fixture())
        existing = {
            key: value for key, value in summary.items()
            if key not in NEW_FIELDS
        }
        # Pinned with origin/main 4c35e5ad, before slice 3 existed.
        self.assertEqual(
            hashlib.sha256(json.dumps(existing).encode()).hexdigest(),
            "8260e6e0a2a7553e45de4886d8903d6b87ecd04c6f572a4a78abc805d355375b",
        )
        host_n = sum(
            row["n"]
            for row in summary["skill_vs_frozen_base_rate"]["strata"]
            if row["stratum"] == "host_measured"
        )
        self.assertEqual(
            host_n, summary["forecast_outcome_calibration"]["n"])


if __name__ == "__main__":
    unittest.main()
