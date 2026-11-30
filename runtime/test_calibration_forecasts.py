"""#416 brain review item 9: fast calibration forecasts (duty, base rate,
market baseline, counters, defer-to-market rule)."""
import json
import pathlib
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from .calibration_forecasts import (
    DEFER_RULE_ID,
    DUTY_ID,
    EVENT_FEED_ORIGIN,
    EVENT_FEED_WORKER,
    attach_calibration_duty,
    calibration_duty,
    NO_MEASURED_BASE_RATE,
    calibration_summary,
    is_fast,
    market_prior,
    question_type,
)
from .forecast_skill import frozen_base_rates
from .calibration_forecasts import SEC_XBRL, TEMPLATES
from .forecasts import (
    FORECAST_REGISTRATION_FIELDS,
    SEC_XBRL_RESOLUTION_FIELDS,
    validate_forecast_assessment,
    validate_forecast_registrations,
)
from .us_trading_calendar import NEW_YORK, is_trading_day
from .work_order import write_next_run

REPO = pathlib.Path(__file__).resolve().parent.parent
NOW = datetime(2026, 10, 28, 14, 0, tzinfo=timezone.utc)  # Wed 10:00 NY
IBKR = "Interactive Brokers (IBKR)"


def iso(value):
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def opportunity(opportunity_id, instrument, *, state="watch",
                observed_at=NOW - timedelta(days=3)):
    return {
        "record_id": f"opportunity-event:{opportunity_id}:{state}",
        "record_type": "opportunity_event",
        "created_at": iso(observed_at),
        "payload": {
            "opportunity_id": opportunity_id,
            "to_state": state,
            "observed_at": iso(observed_at),
            "identity": {"instrument": instrument,
                         "instrument_type": "equity"},
        },
    }


def registration(forecast_id, *, symbol="QKVQ", opportunity_id=None,
                 registered_at=NOW - timedelta(hours=1), days=7,
                 tool=IBKR, field="last.price", name="instrument_price",
                 kind="direction", probability=0.6, benchmark=None,
                 resolution=None):
    registered = registered_at
    payload = {
        "forecast_id": forecast_id,
        "cycle_id": f"cycle-{forecast_id}",
        "opportunity_id": opportunity_id or f"opp-{symbol.lower()}",
        "registered_at": iso(registered),
        "metric": {
            "name": name, "unit": "currency", "baseline_value": 100.0,
            "baseline_observed_at": iso(registered),
            "source": {"tool": tool, "field": field, "instrument_ref": symbol,
                       "stable_ref": f"{symbol}/STK/SMART"},
        },
        "horizon": {"label": "x",
                    "target_at": iso(registered + timedelta(days=days)),
                    "observation_window_seconds": 86400},
        "expectation": {"kind": kind,
                        "direction": "up" if kind == "direction" else None},
        "confidence_probability": probability,
        "benchmark": benchmark,
    }
    if resolution is not None:
        payload["resolution"] = resolution
    return {
        "record_id": f"forecast:{forecast_id}",
        "record_type": "forecast_registered",
        "created_at": iso(registered),
        "payload": payload,
    }


def resolved(forecast_id, *, outcome, probability=0.6, symbol="QKVQ",
             registered_at, benchmark=None, kind="direction"):
    """Receipt, registration, and an outcome measured and journaled one day
    after a one-day target."""
    target = registered_at + timedelta(days=1)
    observed = target + timedelta(minutes=5)
    return [
        {"record_id": f"cycle-receipt:cycle-{forecast_id}",
         "record_type": "cycle_receipt", "created_at": iso(registered_at),
         "payload": {"cycle_id": f"cycle-{forecast_id}"}},
        registration(forecast_id, symbol=symbol, registered_at=registered_at,
                     days=1, probability=probability, benchmark=benchmark,
                     kind=kind),
        {"record_id": f"forecast-outcome:{forecast_id}",
         "record_type": "forecast_outcome", "created_at": iso(observed),
         "payload": {"forecast_id": forecast_id, "resolved_outcome": outcome,
                     "confidence_probability": probability,
                     "observed_at": iso(observed), "invalidated": False,
                     "observed_value": 101.0}},
    ]


def market_benchmark(market_id, value, *, side="yes", at=NOW):
    return {"name": "event_market_probability", "unit": "ratio",
            "baseline_value": value, "baseline_observed_at": iso(at),
            "source": {"tool": "event_probabilities", "field": side,
                       "instrument_ref": "S&P 500 above a level",
                       "stable_ref": market_id}}


class Profile(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp(prefix="calibration-"))
        self.addCleanup(shutil.rmtree, self.root)

    def summary(self, records, now=NOW, **kwargs):
        return calibration_summary(records, profile_root=self.root, now=now,
                                   **kwargs)

    def event_record(self, name, *, observed_at, markets, hours=30):
        directory = self.root / "research_inbox" / EVENT_FEED_WORKER
        directory.mkdir(parents=True, exist_ok=True)
        (directory / f"{name}.json").write_text(json.dumps({
            "origin": EVENT_FEED_ORIGIN, "status": "completed",
            "observed_at": iso(observed_at),
            "expires_at": iso(observed_at + timedelta(hours=hours)),
            "result": {"markets": markets},
        }), encoding="utf-8")

    def copy_defer_rule(self):
        rules = self.root / "brain" / "rules"
        rules.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO / "brain" / "rules" / f"{DEFER_RULE_ID}.json", rules)


POOL = [opportunity("opp-qkvq", "qkvq", state="researching"),
        opportunity("opp-qjk", "qjk", state="new"),
        opportunity("opp-vst", "vst"),
        opportunity("opp-old", "old", state="rejected")]


class DutyTests(Profile):
    def test_an_invitation_never_due_with_resolver_compatible_suggestions(
            self):
        # Quota review 2026-10-28 finding 12: "Register 2 fast forecasts
        # ... today" stayed due_now until two were registered.
        records = [*POOL, registration("qkvq-1")]
        duty = calibration_duty(self.summary(records), now=NOW,
                                names=["QJK"])
        self.assertEqual(duty["id"], DUTY_ID)
        self.assertEqual(duty["status"], "optional")
        self.assertTrue(duty["label"].startswith("Calibration, optional"))
        self.assertNotRegex(duty["label"], r"\d+ fast forecasts|today")
        self.assertEqual(duty["registered_today"], 1)
        self.assertEqual(duty["due_at"], "2026-10-28T00:00:00-04:00")
        # NEXT_RUN names first, today's subject and closed ideas left out.
        self.assertEqual([row["subject"] for row in duty["suggestions"]],
                         ["QJK", "VST"])
        self.assertEqual(duty["suggestions"][0]["opportunity_id"], "opp-qjk")
        self.assertEqual(
            duty["suggestions"][0]["question"],
            "QJK IBKR last at or after 10:00 New York on 2026-11-04 above "
            "(up) or below (down) your live last now; thesis: base_rate and "
            "your reason to deviate from it")
        self.assertIn("Each thesis states the base rate and your reason to "
                      "deviate from it", duty["label"])
        for row in duty["suggestions"]:
            target = datetime.fromisoformat(
                row["target_at"].replace("Z", "+00:00"))
            local = target.astimezone(NEW_YORK)
            self.assertEqual((local.hour, local.minute), (10, 0))
            self.assertTrue(is_trading_day(local.date()))
            self.assertTrue(
                timedelta(days=5) <= target - NOW <= timedelta(days=30))
        # A second forecast on the same subject is not a second subject.
        records.append(registration("qkvq-2", days=9))
        self.assertEqual(
            calibration_duty(self.summary(records), now=NOW)[
                "registered_today"], 1)
        records.append(registration("vst-1", symbol="VST",
                                    opportunity_id="opp-vst"))
        duty = calibration_duty(self.summary(records), now=NOW)
        # No number to reach: still optional, still suggesting.
        self.assertEqual((duty["status"], duty["registered_today"]),
                         ("optional", 2))
        self.assertEqual([row["subject"] for row in duty["suggestions"]],
                         ["QJK"])
        self.assertNotIn("per_trading_day", self.summary(records))
        # Yesterday's subjects do not count today.
        tomorrow = NOW + timedelta(days=1)
        self.assertEqual(
            calibration_duty(self.summary(records, now=tomorrow),
                             now=tomorrow)["registered_today"], 0)

    def test_a_repeat_of_an_open_forecast_within_3_trading_days_never_counts(
            self):
        # 2026-10-28: QKVQ and QZJ re-registered a trading day after open
        # forecasts on the same subjects and metric (QKVQ range and QZJ lower
        # for 11-03, then lower for 11-04).
        yesterday = NOW - timedelta(hours=20)  # Tue 13:00 New York
        qzj = {"symbol": "QZJ", "opportunity_id": "opp-qzj"}
        records = [
            *POOL, opportunity("opp-qzj", "qzj"),
            registration("qkvq-range-1103", registered_at=yesterday,
                         kind="range"),
            registration("qzj-down-1103", registered_at=yesterday, **qzj),
            registration("qkvq-down-1104"),
            registration("qzj-down-1104", **qzj),
        ]
        today = self.summary(records)["today"]
        self.assertEqual((today["registered"], today["forecast_ids"]), (0, []))
        self.assertEqual(today["duplicates"], [
            {"forecast_id": "qkvq-down-1104", "duplicates": "qkvq-range-1103"},
            {"forecast_id": "qzj-down-1104", "duplicates": "qzj-down-1103"}])
        summary = self.summary(records)
        duty = calibration_duty(summary, now=NOW, names=["QKVQ", "QZJ"])
        self.assertEqual((duty["status"], duty["registered_today"]),
                         ("optional", 0))
        self.assertEqual(duty["not_counted"], today["duplicates"])
        # A suggestion would repeat the open QKVQ and QZJ forecasts too.
        self.assertEqual(
            {row["subject"]: row.get("open_forecast", {}).get("forecast_id")
             for row in summary["subjects"]},
            {"QKVQ": "qkvq-range-1103", "QZJ": "qzj-down-1103",
             "QJK": None, "VST": None})
        self.assertEqual([row["subject"] for row in duty["suggestions"]],
                         ["VST", "QJK"])

        # Not repeats: the open forecast was measured or superseded before
        # the new one, the targets are 5 trading days apart, or the metric
        # differs.
        outcome = {"record_id": "forecast-outcome:qkvq-range-1103",
                   "record_type": "forecast_outcome",
                   "created_at": iso(NOW - timedelta(hours=2)),
                   "payload": {"forecast_id": "qkvq-range-1103"}}
        superseding = registration("qzj-down-1104", **qzj)
        superseding["payload"]["supersedes_forecast_id"] = "qzj-down-1103"
        sec = registration("vst-rev", symbol="VST", opportunity_id="opp-vst",
                           tool="SEC", field="value", name="revenue",
                           resolution={"kind": "sec_xbrl", "cik": "1",
                                       "concept": "Revenues"})
        records = [
            *POOL, opportunity("opp-qzj", "qzj"),
            registration("qkvq-range-1103", registered_at=yesterday,
                         kind="range"),
            registration("qzj-down-1103", registered_at=yesterday, **qzj),
            registration("vst-1029", symbol="VST", opportunity_id="opp-vst",
                         registered_at=yesterday, days=1),
            outcome, registration("qkvq-down-1104"), superseding,
            registration("vst-down-1104", symbol="VST",
                         opportunity_id="opp-vst"),
            sec,
        ]
        today = self.summary(records)["today"]
        self.assertEqual(today["duplicates"], [])
        self.assertEqual(sorted(today["subjects"]), sorted(["QKVQ", "VST", "QZJ"]))

    def test_only_fast_forecasts_the_mac_can_score_count(self):
        sec = {"kind": "sec_xbrl", "cik": "0000796343"}
        rows = {
            "web": registration("web", tool="web", symbol="AAA"),
            "slow": registration("slow", days=45, symbol="BBB"),
            "named": registration("named", name="QKVQ last trade",
                                  symbol="CCC"),
            "sec": registration("sec", tool="SEC", field="value",
                                name="revenue", symbol="DDD",
                                resolution=sec),
        }
        self.assertIsNone(question_type(rows["web"]["payload"]))
        self.assertIsNone(question_type(rows["named"]["payload"]))
        self.assertEqual(question_type(rows["slow"]["payload"]), "ibkr_last")
        self.assertFalse(is_fast(rows["slow"]["payload"]))
        self.assertEqual(question_type(rows["sec"]["payload"]), "sec_xbrl")
        today = self.summary(list(rows.values()))["today"]
        self.assertEqual((today["registered"], today["subjects"]),
                         (1, ["DDD"]))

    def test_a_suggestion_registers_with_the_existing_shape(self):
        records = [*POOL]
        duty = calibration_duty(self.summary(records), now=NOW)
        row = duty["suggestions"][0]
        as_of = iso(NOW)
        forecast = {
            "forecast_id": "calibration-qkvq-20261028",
            "opportunity_id": row["opportunity_id"],
            "supersedes_forecast_id": None,
            "thesis": "QKVQ holds above today's last into next week "
                      "(forecastex:FES_X).",
            "metric": {"name": "instrument_price", "unit": "currency",
                       "baseline_value": 96.05, "baseline_observed_at": as_of,
                       "source": {"tool": IBKR, "field": "last.price",
                                  "instrument_ref": row["subject"],
                                  "stable_ref": "QKVQ/STK/SMART"}},
            "horizon": {"label": "IBKR last after 10:00 New York",
                        "target_at": row["target_at"],
                        "observation_window_seconds": 86400},
            "expectation": {"kind": "direction", "direction": "up",
                            "lower_bound": None, "upper_bound": None},
            "confidence_probability": 0.55,
            "benchmark": market_benchmark("forecastex:FES_X", 0.48),
            "entry_context": None,
            "risk_assumptions": ["no halt"],
            "portfolio_context": "informs the QKVQ premium decision",
            "invalidation_condition": "trading halted at target",
            "evidence": ["finding:f1"],
        }
        data = {"host_input_schema_version": 3, "cycle_id": "cycle-x",
                "as_of": as_of, "findings": [{"id": "f1"}],
                "forecast_registrations": [forecast]}
        self.assertEqual(validate_forecast_registrations(
            [forecast], data=data, records=records), [])
        persisted = {**forecast, "registered_at": as_of}
        self.assertEqual(question_type(persisted), "ibkr_last")
        self.assertTrue(is_fast(persisted))

    def test_weekend_is_upcoming_and_feedback_without_section_adds_none(self):
        saturday = datetime(2026, 10, 31, 15, 0, tzinfo=timezone.utc)
        duty = calibration_duty(self.summary(POOL, now=saturday),
                                now=saturday)
        self.assertEqual((duty["status"], duty["due_at"]),
                         ("upcoming", "2026-11-02T00:00:00-05:00"))
        self.assertIsNone(calibration_duty({}, now=NOW))
        order = {"duties": [], "premium_hints": [{"underlying": "VST"}]}
        self.assertTrue(attach_calibration_duty(
            order, self.summary(POOL), now=NOW))
        self.assertEqual(order["duties"][0]["suggestions"][0]["subject"],
                         "VST")

    def test_next_run_carries_the_duty_from_feedback(self):
        inputs = self.root / "host_input"
        inputs.mkdir()
        bare = json.loads(write_next_run(inputs, feedback={}, now=NOW)
                          .read_text(encoding="utf-8"))
        self.assertNotIn(DUTY_ID, [row["id"] for row in bare["duties"]])
        order = json.loads(write_next_run(
            inputs, feedback={"forecast_calibration": self.summary(POOL)},
            now=NOW).read_text(encoding="utf-8"))
        duty = next(row for row in order["duties"] if row["id"] == DUTY_ID)
        self.assertEqual(duty["status"], "optional")
        self.assertEqual(len(duty["suggestions"]), 3)


class BaseRateTests(Profile):
    def test_suggestion_base_rate_is_what_a_registration_freezes(self):
        start = NOW - timedelta(days=20)
        records = [*POOL]
        for index, outcome in enumerate([1] * 9 + [0] * 3):
            records += resolved(f"r{index}", outcome=outcome,
                                registered_at=start + timedelta(hours=index))
        duty = calibration_duty(self.summary(records), now=NOW)
        row = duty["suggestions"][0]
        self.assertEqual((row["base_rate"], row["base_rate_n"]), (0.75, 12))
        # Range forecasts are a separate stratum with no history yet.
        rates = {(r["template"], r["expectation_kind"]): r
                 for r in self.summary(records)["base_rates"]}
        self.assertEqual(rates[("ibkr_last", "range")]["base_rate"], 0.5)
        later = records + resolved("new", outcome=1, registered_at=NOW)
        self.assertEqual(frozen_base_rates(later)["new"],
                         {"base_rate": 0.75, "prior_resolved": 12})

    def test_a_suggestion_never_publishes_the_fallback_as_a_rate(self):
        """Adversarial round 4: one resolved outcome published base_rate
        0.5 with base_rate_n 1, the fallback constant read as a rate."""
        records = [*POOL, *resolved("r0", outcome=1,
                                    registered_at=NOW - timedelta(days=20))]
        summary = self.summary(records)
        rates = {(r["template"], r["expectation_kind"]): r
                 for r in summary["base_rates"]}
        self.assertEqual(rates[("ibkr_last", "direction")],
                         {**rates[("ibkr_last", "direction")],
                          "base_rate": 0.5, "prior_resolved": 1,
                          "measured": False})
        row = calibration_duty(summary, now=NOW)["suggestions"][0]
        self.assertEqual((row["base_rate"], row["base_rate_n"]),
                         (NO_MEASURED_BASE_RATE, 1))
        # Scoring still freezes the fallback reference.
        later = records + resolved("new", outcome=1, registered_at=NOW)
        self.assertEqual(frozen_base_rates(later)["new"],
                         {"base_rate": 0.5, "prior_resolved": 1})


class MarketTests(Profile):
    def test_market_baseline_is_optional(self):
        summary = self.summary(POOL)
        self.assertIsNone(summary["market_feed"])
        self.assertEqual(summary["markets"], {})
        duty = calibration_duty(summary, now=NOW)
        self.assertTrue(all("market" not in row for row in duty["suggestions"]))

    def test_a_fresh_event_record_puts_the_market_next_to_the_base_rate(self):
        observed = NOW - timedelta(hours=2)
        self.event_record("old", observed_at=NOW - timedelta(days=3),
                          markets=[{"market_id": "forecastex:OLD",
                                    "implied_probability": 0.9,
                                    "close_time": iso(NOW + timedelta(days=3)),
                                    "names": ["QKVQ"]}])
        self.event_record("new", observed_at=observed, markets=[
            {"market_id": "forecastex:FAR", "implied_probability": 0.2,
             "close_time": iso(NOW + timedelta(days=40)), "names": ["QKVQ"]},
            {"market_id": "forecastex:FES_X", "implied_probability": 0.4,
             "question": "S&P 500 above a level",
             "close_time": iso(NOW + timedelta(days=9)),
             "names": ["QKVQ", "QZXX"]},
        ])
        summary = self.summary(POOL)
        self.assertEqual(summary["market_feed"]["observed_at"], iso(observed))
        self.assertEqual(set(summary["markets"]), {"QKVQ"})
        duty = calibration_duty(summary, now=NOW)
        row = next(r for r in duty["suggestions"] if r["subject"] == "QKVQ")
        self.assertEqual(row["market"]["id"], "forecastex:FES_X")
        self.assertEqual(row["market"]["p"], 0.4)
        self.assertEqual(row["market"]["at"], iso(observed))
        self.assertEqual(row["base_rate"], NO_MEASURED_BASE_RATE)

    def test_market_prior_is_checked_against_snapshots(self):
        at = NOW - timedelta(hours=3)
        snapshots = [(at, {"forecastex:A": 0.4})]

        def prior(benchmark, registered_at=NOW):
            return market_prior(registration(
                "x", registered_at=registered_at,
                benchmark=benchmark)["payload"], snapshots)

        self.assertIsNone(prior(None))
        self.assertEqual(prior(market_benchmark("forecastex:A", 0.4)),
                         ("verified", 0.4))
        self.assertEqual(
            prior(market_benchmark("forecastex:A", 0.6, side="no")),
            ("verified", 0.6))
        self.assertEqual(prior(market_benchmark("forecastex:A", 0.5)),
                         ("mismatch", None))
        self.assertEqual(prior(market_benchmark("forecastex:B", 0.5)),
                         ("unverifiable", 0.5))
        # A snapshot after registration or over 48 hours old never verifies.
        self.assertEqual(prior(market_benchmark("forecastex:A", 0.4),
                               registered_at=at - timedelta(minutes=1)),
                         ("unverifiable", 0.4))
        self.assertEqual(prior(market_benchmark("forecastex:A", 0.4),
                               registered_at=at + timedelta(hours=49)),
                         ("unverifiable", 0.4))
        self.assertEqual(
            prior({**market_benchmark("forecastex:A", 0.4), "unit": "percent"}),
            ("invalid", None))


class CounterTests(Profile):
    def test_week_counts_brier_and_skills_from_the_journal(self):
        start = NOW - timedelta(days=6)
        history = self.root / "history.jsonl"
        snapshot = start - timedelta(hours=1)
        history.write_text(json.dumps({
            "fetched_at": iso(snapshot),
            "markets": {"forecastex:M": 0.5}}) + "\n", encoding="utf-8")
        records = [*POOL]
        # Ten old misses make the frozen base rate 0.0 for this week's ones.
        for index in range(10):
            records += resolved(f"old{index}", outcome=0, probability=0.3,
                                registered_at=start - timedelta(days=20)
                                + timedelta(hours=index))
        outcomes = [1, 1, 1, 1, 1, 1, 1, 1, 0, 0, 1]
        for index, outcome in enumerate(outcomes):
            benchmark = market_benchmark("forecastex:M", 0.5, at=snapshot)
            if index == 10:  # a fabricated market price never counts
                benchmark = market_benchmark("forecastex:M", 0.9, at=snapshot)
            records += resolved(f"w{index}", outcome=outcome, probability=0.8,
                                registered_at=start + timedelta(minutes=index),
                                benchmark=benchmark)
        records.append(registration("slow", days=60, symbol="QJK",
                                    opportunity_id="opp-qjk"))
        summary = self.summary(records, event_history=history)
        week = summary["counters"]["last_7_days"]
        self.assertEqual(week["registered"], 12)
        self.assertEqual(week["registered_fast"], 11)
        self.assertEqual(week["resolved"], 11)
        brier = (9 * 0.2 ** 2 + 2 * 0.8 ** 2) / 11
        self.assertAlmostEqual(week["brier"], round(brier, 6))
        self.assertAlmostEqual(week["skill_vs_base_rate"],
                               round(1 - brier / (9 / 11), 6))
        host = (8 * 0.2 ** 2 + 2 * 0.8 ** 2) / 10
        self.assertEqual(week["vs_market"]["n"], 10)
        self.assertAlmostEqual(week["vs_market"]["brier_market"], 0.25)
        self.assertAlmostEqual(week["vs_market"]["skill"],
                               round(1 - host / 0.25, 6))
        self.assertEqual(summary["market_baselines"],
                         {"verified": 10, "unverifiable": 0, "mismatch": 1,
                          "invalid": 0})
        month = summary["counters"]["last_28_days"]
        self.assertEqual(month["resolved"], 21)
        # Without the snapshot history the same prices are unverifiable.
        self.assertEqual(self.summary(records)["market_baselines"],
                         {"verified": 0, "unverifiable": 11, "mismatch": 0,
                          "invalid": 0})


class DeferRuleTests(Profile):
    def records(self):
        start = NOW - timedelta(days=10)
        records = [*POOL]
        # The market called every one right at 0.9; the host said 0.6.
        for index in range(DEFER_MIN):
            records += resolved(
                f"d{index}", outcome=1, probability=0.6,
                registered_at=start + timedelta(minutes=index),
                benchmark=market_benchmark("forecastex:M", 0.9,
                                           at=start - timedelta(hours=1)))
        return records

    def test_condition_binds_only_after_the_operator_approves(self):
        self.copy_defer_rule()
        records = self.records()
        defer = self.summary(records)["defer_to_market"]
        self.assertEqual(defer["rule_state"], "proposed")
        self.assertEqual(defer["n"], DEFER_MIN)
        self.assertLess(defer["skill_vs_market"], 0)
        self.assertTrue(defer["condition_met"])
        self.assertFalse(defer["in_force"])
        self.assertNotIn("defer_to_market",
                         calibration_duty(self.summary(records), now=NOW))
        # One fewer resolved forecast: the condition does not hold.
        self.assertFalse(self.summary(records[:-3])["defer_to_market"][
            "condition_met"])
        operator = self.root / "operator"
        operator.mkdir()
        (operator / "rule_dispositions.jsonl").write_text(json.dumps({
            "rule_id": DEFER_RULE_ID, "disposition": "approve",
            "at": iso(NOW - timedelta(days=1))}) + "\n", encoding="utf-8")
        summary = self.summary(records)
        self.assertTrue(summary["defer_to_market"]["in_force"])
        self.assertIn("in force",
                      calibration_duty(summary, now=NOW)["defer_to_market"])

    def test_absent_rule_never_binds(self):
        defer = self.summary(self.records())["defer_to_market"]
        self.assertEqual(defer["rule_state"], "absent")
        self.assertFalse(defer["in_force"])


class RegistrationTemplateTests(unittest.TestCase):
    """R8 (#416): host-task.md FORECASTS points here for the row, so the
    template must name every key admission requires, and nothing drifts."""

    def test_the_template_names_every_key_admission_requires(self):
        for field in FORECAST_REGISTRATION_FIELDS:
            with self.subTest(field=field):
                self.assertIn(field, TEMPLATES["registration"])
        for field in SEC_XBRL_RESOLUTION_FIELDS:
            with self.subTest(field=field):
                self.assertIn(field, TEMPLATES[SEC_XBRL])

    def test_the_no_view_assessment_shown_is_one_admission_accepts(self):
        # host-task.md FORECASTS points here for forecast_assessment too.
        text = TEMPLATES["registration"]
        start = text.index('{"status":"not_required"')
        shown = json.loads(text[start:text.index("}", start) + 1])
        self.assertEqual(validate_forecast_assessment(
            shown, data={}, required=True), [])
        self.assertIn('{"status":"required"', text)


DEFER_MIN = 20


if __name__ == "__main__":
    unittest.main()
