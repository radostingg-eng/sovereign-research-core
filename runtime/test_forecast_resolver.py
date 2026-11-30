"""Phase 2a (#416): Mac-side SEC XBRL forecast resolution.

Every SEC response here is a recorded fixture for FIXTUREQQQQ INC. (CIK
0000796343): fixtures/sec_xbrl/adbe_revenues_companyconcept.json (us-gaap
Revenues) and fixtures/sec_xbrl/adbe_submissions.json (filings.recent),
both trimmed. Nothing in this file touches the network: fetchers are
injected and urllib is patched where fetch itself is under test.
"""

import copy
import json
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from . import forecast_resolver as resolver_module
from .admission_policy import classify_error, quarantine_quality_errors
from .audit_store import AuditJournal
from .calibration_dataset import empirical_calibration_summary
from .forecast_outcomes import (
    calibration_forecast_outcomes,
    forecast_outcome_summary,
    validate_forecast_outcomes,
)
from .forecast_resolver import (
    ResolverConflict,
    ResolverSourceError,
    ResolverSourceNotFound,
    fetch_sec_document,
    persist_resolver_outcome,
    public_results_disclosure,
    resolver_enabled,
    run_executor_pass,
    run_forecast_resolver,
)
from .forecasts import (
    _payload,
    forecast_ledger_summary,
    validate_forecast_registrations,
)
from .input_artifacts import journal_artifact_references
from .run_host_cycle import main as run_host_cycle_main
from .run_host_cycle import run_one
from .test_forecast_outcomes import forecast_payload, outcome_input
from .test_forecasts import forecast, forecast_input
from .tool_artifacts import canonical_json_bytes, content_sha256, verify_artifact_records
from .work_order import _build_due_forecasts

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "sec_xbrl"
FIXTURE = FIXTURES / "adbe_revenues_companyconcept.json"
SUBMISSIONS_FIXTURE = FIXTURES / "adbe_submissions.json"
FORECAST_ID = "forecast-qqqq-q3fy26-revenue"
URL = (
    "https://data.sec.gov/api/xbrl/companyconcept/"
    "CIK0000796343/us-gaap/Revenues.json"
)
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK0000796343.json"
NOW = datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc)
TARGET_PERIOD = {"start": "2026-05-30", "end": "2026-08-28"}
# FixtureQqqq's fiscal Q3 2026 results 8-K (item 2.02), from the fixture.
Q3_RELEASE_ACCESSION = "0000796343-26-000147"


def fixture_json():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def submissions_json():
    return json.loads(SUBMISSIONS_FIXTURE.read_text(encoding="utf-8"))


def fixture_bytes(document=None):
    return json.dumps(document or fixture_json()).encode("utf-8")


def sec_fetcher(document=None, submissions=None, calls=None):
    """Serve the recorded companyconcept and submissions documents."""

    def fetch(url):
        if calls is not None:
            calls.append(url)
        if url == SUBMISSIONS_URL:
            return json.dumps(submissions or submissions_json()).encode()
        concept = document or fixture_json()
        tag = url.rsplit("/", 1)[-1].removesuffix(".json")
        return json.dumps(dict(concept, tag=tag)).encode()

    return fetch


def resolution(**overrides):
    value = {
        "kind": "sec_xbrl",
        "cik": "0000796343",
        "taxonomy": "us-gaap",
        "concept": "Revenues",
        "unit": "USD",
        "currency": "USD",
        "divisor": 1_000_000,
        "period": dict(TARGET_PERIOD),
        "forms": ["10-Q"],
        "baseline_fact": {
            "accn": "0000796343-25-000107",
            "start": "2025-05-31",
            "end": "2025-08-29",
            "value": 5_988_000_000,
        },
    }
    value.update(overrides)
    return value


def sec_metric(baseline_value=5988.0):
    return {
        "name": "adbe_q3_fy2026_revenue_usd_millions",
        "unit": "currency",
        "baseline_value": baseline_value,
        "baseline_observed_at": "2026-09-01T12:00:00Z",
        "source": {
            "tool": "SEC EDGAR XBRL companyconcept",
            "field": "units.USD.val",
            "instrument_ref": "QQQQ",
            "stable_ref": "sec://CIK0000796343/us-gaap/Revenues",
        },
    }


DIRECTION_UP = {
    "kind": "direction",
    "direction": "up",
    "lower_bound": None,
    "upper_bound": None,
}


def sec_forecast_payload(
    *,
    forecast_id=FORECAST_ID,
    expectation=None,
    target_at="2026-09-21T00:00:00Z",
    window=7 * 86400,
    contract=None,
    registered_at="2026-09-01T12:00:00Z",
):
    expectation = dict(expectation or DIRECTION_UP)
    if expectation["kind"] == "range":
        rule = "inside_inclusive_range"
    elif expectation["direction"] == "down":
        rule = "strictly_below_baseline_ties_false"
    else:
        rule = "strictly_above_baseline_ties_false"
    payload = forecast_payload(
        forecast_id=forecast_id,
        horizon={
            "label": "FixtureQqqq fiscal Q3 2026 10-Q",
            "target_at": target_at,
            "observation_window_seconds": window,
        },
    )
    payload.update({
        "registered_at": registered_at,
        "metric": {**sec_metric(), "baseline_age_seconds": 0},
        "expectation": {**expectation, "resolution_rule": rule},
        "confidence_probability": 0.8,
        "resolution": contract or resolution(),
    })
    return payload


def forecast_registered(payload):
    return {
        "record_id": f"forecast:{payload['forecast_id']}",
        "record_type": "forecast_registered",
        "payload": payload,
    }


class Profile:
    """A temp profile root with audit/host-cycle.jsonl, as production."""

    def __init__(self, *payloads):
        self.root = Path(tempfile.mkdtemp(prefix="forecast-resolver-"))
        self.journal = AuditJournal(self.root / "audit" / "host-cycle.jsonl")
        for payload in payloads:
            self.journal.append(
                record_id=f"forecast:{payload['forecast_id']}",
                record_type="forecast_registered",
                agent="sovereign-host",
                payload=payload,
            )

    def run(self, document=None, *, submissions=None, fetch=None, now=NOW,
            **kwargs):
        calls = []
        report = run_forecast_resolver(
            self.journal,
            profile_root=self.root,
            now=now,
            fetch=fetch or sec_fetcher(document, submissions, calls),
            **kwargs,
        )
        return report, calls

    def outcome(self, forecast_id=FORECAST_ID):
        return next(
            (
                record for record in self.journal.read()
                if record["record_id"] == f"forecast-outcome:{forecast_id}"
            ),
            None,
        )

    def artifacts(self):
        store = self.root / "tool_artifacts" / "sha256"
        return sorted(store.glob("*/*.json")) if store.exists() else []


class ResolverSelectionTests(unittest.TestCase):
    def test_exact_first_filed_fact_resolves_and_is_stored_as_artifact(self):
        profile = Profile(sec_forecast_payload())
        report, calls = profile.run()

        self.assertEqual(calls, [URL, SUBMISSIONS_URL])
        self.assertEqual(report["written"], 1)
        record = profile.outcome()
        payload = record["payload"]
        self.assertEqual(record["record_type"], "forecast_outcome")
        self.assertEqual(record["agent"], "runtime-forecast-resolver")
        self.assertEqual(record["caused_by"], [f"forecast:{FORECAST_ID}"])
        self.assertEqual(payload["provenance"], "mac_resolver")
        self.assertEqual(payload["status"], "resolved")
        self.assertEqual(payload["source_url"], URL)
        self.assertEqual(payload["fetched_at"], "2026-10-01T12:00:00Z")
        self.assertEqual(payload["selected_fact"], {
            "accn": "0000796343-26-000156",
            "filed": "2026-09-22",
            "form": "10-Q",
            "fy": 2026,
            "fp": "Q3",
            "frame": "CY2026Q3",
            "start": "2026-05-30",
            "end": "2026-08-28",
            "val": 6_760_000_000,
        })
        self.assertEqual(payload["observed_value"], 6760.0)
        self.assertEqual(payload["resolved_outcome"], 1)
        self.assertEqual(payload["delta_from_baseline"], 772.0)
        self.assertEqual(payload["lateness_seconds"], 0)
        self.assertTrue(payload["baseline_fact_verified"])
        # FixtureQqqq's results 8-K (2026-09-10) came after this registration.
        self.assertIsNone(payload["public_disclosure"])
        self.assertEqual(payload["submissions_url"], SUBMISSIONS_URL)
        submissions_digest = content_sha256(
            canonical_json_bytes(submissions_json())
        )
        self.assertEqual(
            payload["submissions_artifact_sha256"], submissions_digest,
        )

        content = canonical_json_bytes(fixture_json())
        digest = content_sha256(content)
        self.assertEqual(payload["artifact_sha256"], digest)
        self.assertEqual(payload["artifact_byte_length"], len(content))
        artifact = profile.root / "tool_artifacts" / "sha256" / digest[:2] / (
            f"{digest}.json"
        )
        self.assertEqual(artifact.read_bytes(), content)
        records = profile.journal.read()
        self.assertEqual(
            verify_artifact_records(records, profile_root=profile.root), [],
        )
        self.assertLessEqual(
            {digest, submissions_digest},
            journal_artifact_references(tuple(records)),
        )

    def test_range_and_down_expectations_use_existing_scoring(self):
        for name, expectation, expected in (
            ("inside-range", {
                "kind": "range", "direction": None,
                "lower_bound": 6500.0, "upper_bound": 7000.0,
            }, 1),
            ("outside-range", {
                "kind": "range", "direction": None,
                "lower_bound": 6000.0, "upper_bound": 6500.0,
            }, 0),
            ("down", {
                "kind": "direction", "direction": "down",
                "lower_bound": None, "upper_bound": None,
            }, 0),
        ):
            with self.subTest(name=name):
                profile = Profile(sec_forecast_payload(expectation=expectation))
                profile.run()
                self.assertEqual(
                    profile.outcome()["payload"]["resolved_outcome"], expected,
                )

    def test_original_filing_wins_over_a_later_comparative(self):
        # Fiscal Q3 2025 also appears in the FY2026 Q3 10-Q as a comparative
        # (filed 2026-09-22); the original 2025-09-24 filing is selected.
        contract = resolution(
            period={"start": "2025-05-31", "end": "2025-08-29"},
            baseline_fact={
                "accn": "0000796343-25-000073",
                "start": "2025-03-01",
                "end": "2025-05-30",
                "value": 5_873_000_000,
            },
        )
        payload = sec_forecast_payload(
            contract=contract,
            target_at="2025-09-01T00:00:00Z",
            registered_at="2025-07-01T00:00:00Z",
        )
        payload["metric"]["baseline_value"] = 5873.0
        profile = Profile(payload)
        profile.run()
        fact = profile.outcome()["payload"]["selected_fact"]
        self.assertEqual(fact["accn"], "0000796343-25-000107")
        self.assertEqual(fact["filed"], "2025-09-24")
        self.assertIsNone(fact["frame"])

    def test_distinct_same_day_values_are_ambiguous_not_a_miss(self):
        document = fixture_json()
        document["units"]["USD"].append({
            **TARGET_PERIOD, "val": 6_700_000_000,
            "accn": "0000796343-26-000157", "fy": 2026, "fp": "Q3",
            "form": "10-Q", "filed": "2026-09-22",
        })
        profile = Profile(sec_forecast_payload())
        report, _ = profile.run(document)

        payload = profile.outcome()["payload"]
        self.assertEqual(payload["status"], "ambiguous")
        self.assertIsNone(payload["resolved_outcome"])
        self.assertIsNone(payload["observed_value"])
        self.assertEqual(
            [row["accn"] for row in payload["conflicting_facts"]],
            ["0000796343-26-000156", "0000796343-26-000157"],
        )
        self.assertEqual(report["unresolvable"][0]["status"], "ambiguous")
        records = profile.journal.read()
        ledger = forecast_ledger_summary(records, now=NOW)
        self.assertEqual(ledger["items"][0]["measurement_status"], "unresolvable")
        self.assertEqual(ledger["unresolvable_count"], 1)
        summary = forecast_outcome_summary(records)
        self.assertEqual(summary["resolver_calibration"]["n"], 0)
        self.assertEqual(summary["outcome_counts"]["resolved_false"], 0)
        self.assertEqual(summary["matured_count"], 1)
        self.assertEqual(summary["measurement_coverage"], 0.0)

    def test_identical_duplicate_facts_collapse_and_still_resolve(self):
        document = fixture_json()
        target = next(
            row for row in document["units"]["USD"]
            if row["start"] == TARGET_PERIOD["start"]
            and row["end"] == TARGET_PERIOD["end"]
        )
        document["units"]["USD"].append(dict(target, frame=None))
        profile = Profile(sec_forecast_payload())
        profile.run(document)
        self.assertEqual(profile.outcome()["payload"]["status"], "resolved")

    def test_amendment_is_never_selected(self):
        document = fixture_json()
        document["units"]["USD"].append({
            **TARGET_PERIOD, "val": 1_000_000_000,
            "accn": "0000796343-26-000150", "fy": 2026, "fp": "Q3",
            "form": "10-Q/A", "filed": "2026-09-21",
        })
        profile = Profile(sec_forecast_payload())
        profile.run(document)
        payload = profile.outcome()["payload"]
        self.assertEqual(payload["status"], "resolved")
        self.assertEqual(payload["selected_fact"]["form"], "10-Q")
        self.assertEqual(payload["observed_value"], 6760.0)

        only_amendment = fixture_json()
        only_amendment["units"]["USD"] = [
            dict(row, form="10-Q/A")
            if (row["start"], row["end"]) == tuple(TARGET_PERIOD.values())
            else row
            for row in only_amendment["units"]["USD"]
        ]
        pending = Profile(sec_forecast_payload())
        report, _ = pending.run(only_amendment)
        self.assertEqual(report["pending"], [FORECAST_ID])
        self.assertIsNone(pending.outcome())

    def test_unverifiable_baseline_is_terminal_and_not_a_miss(self):
        for name, baseline in (
            ("wrong-accession", {
                "accn": "0000796343-25-000999", "start": "2025-05-31",
                "end": "2025-08-29", "value": 5_988_000_000,
            }),
            ("wrong-value", {
                "accn": "0000796343-25-000107", "start": "2025-05-31",
                "end": "2025-08-29", "value": 5_900_000_000,
            }),
        ):
            with self.subTest(name=name):
                payload = sec_forecast_payload(
                    contract=resolution(baseline_fact=baseline),
                )
                payload["metric"]["baseline_value"] = baseline["value"] / 1e6
                profile = Profile(payload)
                report, _ = profile.run()
                outcome = profile.outcome()["payload"]
                self.assertEqual(outcome["status"], "baseline_unverified")
                self.assertFalse(outcome["baseline_fact_verified"])
                self.assertIsNone(outcome["resolved_outcome"])
                self.assertEqual(
                    report["unresolvable"][0]["status"],
                    "baseline_unverified",
                )

    def test_value_filed_on_or_before_registration_day_is_not_scored(self):
        for registered_at in ("2026-09-22T23:00:00Z", "2026-09-23T09:00:00Z"):
            with self.subTest(registered_at=registered_at):
                profile = Profile(sec_forecast_payload(
                    registered_at=registered_at,
                    target_at="2026-09-24T00:00:00Z",
                ))
                profile.run()
                payload = profile.outcome()["payload"]
                self.assertEqual(
                    payload["status"], "filed_before_registration",
                )
                self.assertIsNone(payload["resolved_outcome"])
                self.assertEqual(
                    calibration_forecast_outcomes(profile.journal.read()), [],
                )

    def test_results_released_before_registration_are_not_scored(self):
        # The 8-K item 2.02 was accepted 2026-09-10T20:06:14Z.
        for registered_at, status in (
            ("2026-09-10T19:00:00Z", "resolved"),
            ("2026-09-10T20:06:14Z", "public_before_registration"),
            ("2026-09-15T00:00:00Z", "public_before_registration"),
        ):
            with self.subTest(registered_at=registered_at):
                profile = Profile(sec_forecast_payload(
                    registered_at=registered_at,
                ))
                profile.run()
                payload = profile.outcome()["payload"]
                self.assertEqual(payload["status"], status)
                if status == "resolved":
                    self.assertEqual(payload["resolved_outcome"], 1)
                    continue
                self.assertIsNone(payload["resolved_outcome"])
                self.assertEqual(
                    payload["public_disclosure"]["accessionNumber"],
                    Q3_RELEASE_ACCESSION,
                )
                self.assertEqual(
                    forecast_outcome_summary(
                        profile.journal.read(),
                    )["resolver_calibration"]["n"],
                    0,
                )

    def test_public_results_check_falls_back_to_filing_date(self):
        rows = [{
            "accessionNumber": Q3_RELEASE_ACCESSION,
            "form": "8-K",
            "items": "2.02,9.01",
            "acceptanceDateTime": "",
            "filingDate": "2026-09-10",
        }]
        period_end = datetime(2026, 8, 28).date()
        self.assertIsNotNone(public_results_disclosure(
            rows, period_end=period_end,
            registered=datetime(2026, 9, 10, 23, tzinfo=timezone.utc),
        ))
        self.assertIsNone(public_results_disclosure(
            rows, period_end=period_end,
            registered=datetime(2026, 9, 9, 23, tzinfo=timezone.utc),
        ))
        other_item = [dict(rows[0], items="5.02,7.01")]
        self.assertIsNone(public_results_disclosure(
            other_item, period_end=period_end,
            registered=datetime(2026, 9, 30, tzinfo=timezone.utc),
        ))

    def test_submissions_failure_or_gap_never_scores(self):
        for name, submissions, reason in (
            ("offline", None, "submissions_network_URLError"),
            ("gap", "gap", "submissions_window_uncovered"),
        ):
            with self.subTest(name=name):
                profile = Profile(sec_forecast_payload())
                document = submissions_json()
                if submissions == "gap":
                    recent = document["filings"]["recent"]
                    keep = [
                        index for index, filed in enumerate(
                            recent["filingDate"])
                        if filed > TARGET_PERIOD["end"]
                    ]
                    for column, values in recent.items():
                        recent[column] = [values[i] for i in keep]
                concept = sec_fetcher(submissions=document)

                def fetch(url, concept=concept, name=name):
                    if name == "offline" and url == SUBMISSIONS_URL:
                        raise ResolverSourceError("network_URLError")
                    return concept(url)

                report, _ = profile.run(fetch=fetch)
                self.assertEqual(
                    report["source_failures"][0]["reason"], reason,
                )
                self.assertIsNone(profile.outcome())
                self.assertEqual(profile.artifacts(), [])

    def test_http_404_is_terminal_source_not_found(self):
        profile = Profile(sec_forecast_payload())

        def missing(_url):
            raise ResolverSourceNotFound("http_404")

        report, _ = profile.run(fetch=missing)
        payload = profile.outcome()["payload"]
        self.assertEqual(payload["status"], "source_not_found")
        self.assertIsNone(payload["artifact_ref"])
        self.assertIsNone(payload["resolved_outcome"])
        self.assertEqual(report["unresolvable"][0]["status"], "source_not_found")
        records = profile.journal.read()
        self.assertEqual(
            verify_artifact_records(records, profile_root=profile.root), [],
        )
        self.assertEqual(
            forecast_ledger_summary(records, now=NOW)["items"][0][
                "measurement_status"],
            "unresolvable",
        )
        report, calls = profile.run()
        self.assertEqual((report["eligible"], calls), ([], []))

    def test_no_matching_fact_turns_terminal_120_days_after_the_window(self):
        document = fixture_json()
        document["units"]["USD"] = [
            row for row in document["units"]["USD"]
            if row["end"] != TARGET_PERIOD["end"]
        ]
        deadline = datetime(2026, 9, 28, tzinfo=timezone.utc)
        early = Profile(sec_forecast_payload())
        report, _ = early.run(document, now=deadline + timedelta(days=119))
        self.assertEqual(report["pending"], [FORECAST_ID])
        self.assertIsNone(early.outcome())

        late = Profile(sec_forecast_payload())
        report, _ = late.run(document, now=deadline + timedelta(days=121))
        payload = late.outcome()["payload"]
        self.assertEqual(payload["status"], "no_matching_fact")
        self.assertIsNone(payload["resolved_outcome"])
        self.assertEqual(len(late.artifacts()), 1)
        self.assertEqual(
            verify_artifact_records(
                late.journal.read(), profile_root=late.root,
            ),
            [],
        )

    def test_no_fact_yet_is_pending_and_records_nothing(self):
        document = fixture_json()
        document["units"]["USD"] = [
            row for row in document["units"]["USD"]
            if row["end"] != TARGET_PERIOD["end"]
        ]
        profile = Profile(sec_forecast_payload())
        before = len(profile.journal.read())
        report, _ = profile.run(document)

        self.assertEqual(report["pending"], [FORECAST_ID])
        self.assertEqual(len(profile.journal.read()), before)
        self.assertEqual(profile.artifacts(), [])

    def test_forecast_before_target_or_host_measured_is_not_eligible(self):
        early = Profile(sec_forecast_payload(target_at="2026-10-02T00:00:00Z"))
        report, calls = early.run()
        self.assertEqual((report["eligible"], calls), ([], []))

        host_measured = sec_forecast_payload()
        del host_measured["resolution"]
        report, calls = Profile(host_measured).run()
        self.assertEqual((report["eligible"], calls), ([], []))


class ResolverFailureTests(unittest.TestCase):
    def test_network_failure_is_retryable_and_never_a_miss(self):
        profile = Profile(sec_forecast_payload())

        def offline(_url):
            raise ResolverSourceError("network_URLError")

        report, _ = profile.run(fetch=offline)
        self.assertEqual(report["source_failures"][0]["reason"], "network_URLError")
        self.assertIsNone(profile.outcome())
        self.assertEqual(profile.artifacts(), [])
        ledger = forecast_ledger_summary(profile.journal.read(), now=NOW)
        self.assertEqual(ledger["items"][0]["measurement_status"], "overdue")
        self.assertEqual(ledger["measured_count"], 0)

        report, _ = profile.run()
        self.assertEqual(profile.outcome()["payload"]["status"], "resolved")

    def test_unexpected_fetch_error_does_not_break_the_executor_pass(self):
        profile = Profile(sec_forecast_payload())

        def broken(_url):
            raise RuntimeError("socket exploded")

        report = run_executor_pass(
            profile.journal,
            executor_origin="local_primary",
            environ={},
            profile_root=profile.root,
            fetch=broken,
            now=NOW,
        )
        self.assertEqual(
            report["source_failures"][0]["reason"],
            "fetch_failed_RuntimeError",
        )
        self.assertIsNone(profile.outcome())

    def test_fetch_declares_user_agent_and_maps_http_errors(self):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b"{}"
        with patch(
            "runtime.forecast_resolver.urllib.request.urlopen",
            return_value=response,
        ) as urlopen:
            self.assertEqual(fetch_sec_document(URL, timeout=3), b"{}")
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, URL)
        self.assertEqual(
            request.get_header("User-agent"),
            "SovereignResearch research-bot contact via repository owner",
        )
        self.assertEqual(urlopen.call_args.kwargs["timeout"], 3)

        for error, reason in (
            (urllib.error.HTTPError(URL, 503, "busy", {}, None), "http_503"),
            (urllib.error.URLError("offline"), "network_URLError"),
            (TimeoutError(), "network_TimeoutError"),
        ):
            with self.subTest(reason=reason), patch(
                "runtime.forecast_resolver.urllib.request.urlopen",
                side_effect=error,
            ):
                with self.assertRaisesRegex(ResolverSourceError, reason) as raised:
                    fetch_sec_document(URL)
                self.assertNotIsInstance(
                    raised.exception, ResolverSourceNotFound,
                )
        with patch(
            "runtime.forecast_resolver.urllib.request.urlopen",
            side_effect=urllib.error.HTTPError(URL, 404, "nf", {}, None),
        ), self.assertRaises(ResolverSourceNotFound):
            fetch_sec_document(URL)

    def test_wrong_document_is_a_source_failure(self):
        document = fixture_json()
        document["cik"] = 320193
        profile = Profile(sec_forecast_payload())
        report, _ = profile.run(document)
        self.assertEqual(
            report["source_failures"][0]["reason"], "response_identity",
        )
        self.assertIsNone(profile.outcome())

    def test_fetch_budget_is_bounded_per_pass(self):
        payloads = [
            sec_forecast_payload(
                forecast_id=f"forecast-{concept}",
                contract=resolution(concept=concept),
            )
            for concept in ("Revenues", "Alpha", "Beta")
        ]
        profile = Profile(*payloads)
        calls = []

        def offline(url):
            calls.append(url)
            raise ResolverSourceError("network_URLError")

        report, _ = profile.run(fetch=offline, max_fetches=2)
        self.assertEqual(len(calls), 2)
        self.assertEqual(report["fetches"], 2)
        self.assertEqual(len(report["deferred_fetch_budget"]), 1)

    def test_stuck_forecasts_cannot_starve_a_resolvable_one(self):
        # Six older forecasts never settle (three sources keep failing,
        # three concepts have no fact yet); the newest one is resolvable.
        # Whatever hour the first pass runs, the rotating window reaches it
        # within ceil(7 / 5) = 2 hourly passes.
        stuck_failing = ("Alpha", "Beta", "Gamma")
        stuck_pending = ("Delta", "Epsilon", "Zeta")
        no_fact = fixture_json()
        no_fact["units"]["USD"] = [
            row for row in no_fact["units"]["USD"]
            if row["end"] != TARGET_PERIOD["end"]
        ]
        serve = sec_fetcher()
        serve_pending = sec_fetcher(no_fact)

        def fetch(url):
            concept = url.rsplit("/", 1)[-1].removesuffix(".json")
            if concept in stuck_failing:
                raise ResolverSourceError("network_URLError")
            if concept in stuck_pending:
                return serve_pending(url)
            return serve(url)

        for hour in range(7):
            with self.subTest(first_pass_hour=hour):
                profile = Profile(
                    *(
                        sec_forecast_payload(
                            forecast_id=f"forecast-stuck-{concept}",
                            contract=resolution(concept=concept),
                            target_at="2026-09-20T00:00:00Z",
                        )
                        for concept in stuck_failing + stuck_pending
                    ),
                    sec_forecast_payload(),
                )
                first = NOW.replace(minute=0) + timedelta(hours=hour)
                for pass_now in (first, first + timedelta(hours=1)):
                    report, _ = profile.run(fetch=fetch, now=pass_now)
                    self.assertLessEqual(report["fetches"], 5)
                    if profile.outcome() is not None:
                        break
                self.assertEqual(
                    profile.outcome()["payload"]["status"], "resolved",
                )

    def test_late_filing_resolves_with_lateness_and_calibrates(self):
        profile = Profile(sec_forecast_payload(
            target_at="2026-09-10T00:00:00Z",
            window=86400,
        ))
        profile.run()
        payload = profile.outcome()["payload"]
        self.assertEqual(payload["status"], "resolved")
        self.assertEqual(payload["resolved_outcome"], 1)
        self.assertEqual(payload["lateness_seconds"], 11 * 86400)
        summary = forecast_outcome_summary(profile.journal.read())
        self.assertEqual(summary["resolver_calibration"]["n"], 1)
        self.assertEqual(summary["calibration"]["n"], 0)


class ResolverOwnershipTests(unittest.TestCase):
    def test_rerun_is_idempotent_and_does_not_refetch(self):
        profile = Profile(sec_forecast_payload())
        profile.run()
        records = profile.journal.read()
        report, calls = profile.run()
        self.assertEqual((report["eligible"], calls, report["written"]), ([], [], 0))
        self.assertEqual(profile.journal.read(), records)

        retry = copy.deepcopy(profile.outcome()["payload"])
        retry["fetched_at"] = retry["observed_at"] = "2026-10-02T00:00:00Z"
        retry["artifact_sha256"] = "f" * 64
        self.assertFalse(persist_resolver_outcome(profile.journal, retry))
        self.assertEqual(profile.journal.read(), records)

    def test_conflicting_second_value_is_refused(self):
        profile = Profile(sec_forecast_payload())
        profile.run()
        records = profile.journal.read()
        conflicting = copy.deepcopy(profile.outcome()["payload"])
        conflicting["selected_fact"]["val"] = 6_000_000_000
        conflicting["observed_value"] = 6000.0
        with self.assertRaisesRegex(ResolverConflict, FORECAST_ID):
            persist_resolver_outcome(profile.journal, conflicting)
        self.assertEqual(profile.journal.read(), records)

    def test_concurrent_conflict_writes_nothing_and_leaves_no_orphan(self):
        profile = Profile(sec_forecast_payload())
        racing = Profile(sec_forecast_payload())
        racing.run()
        rival = copy.deepcopy(racing.outcome()["payload"])
        rival["status"] = "ambiguous"
        rival["resolved_outcome"] = None

        serve = sec_fetcher()

        def fetch_while_another_writer_lands(url):
            if url == URL:
                profile.journal.append(
                    record_id=f"forecast-outcome:{FORECAST_ID}",
                    record_type="forecast_outcome",
                    agent="runtime-forecast-resolver",
                    caused_by=[f"forecast:{FORECAST_ID}"],
                    payload=rival,
                )
            return serve(url)

        report, _ = profile.run(fetch=fetch_while_another_writer_lands)
        self.assertEqual(
            report["conflicts"][0]["reason"],
            f"forecast_resolver_conflict:{FORECAST_ID}",
        )
        self.assertEqual(profile.outcome()["payload"]["status"], "ambiguous")
        self.assertEqual(profile.artifacts(), [])

    def test_host_outcome_for_resolver_owned_forecast_is_quarantined(self):
        data = outcome_input()
        data["forecast_outcomes"].append({
            "forecast_id": "forecast-other",
            "tool_call_id": data["forecast_outcomes"][0]["tool_call_id"],
            "invalidation_reason": None,
            "evidence": ["stage:research_director"],
        })
        resolver_owned = forecast_payload()
        resolver_owned["resolution"] = resolution()
        records = [forecast_registered(resolver_owned)]
        errors = validate_forecast_outcomes(
            data["forecast_outcomes"], data=data, records=records,
        )
        code = f"forecast_outcome_resolver_owned:0:{resolver_owned['forecast_id']}"
        self.assertIn(code, errors)
        self.assertEqual(classify_error(code), "quality")
        cleaned, actions = quarantine_quality_errors(data, [code])
        self.assertEqual(
            [row["forecast_id"] for row in cleaned["forecast_outcomes"]],
            ["forecast-other"],
        )
        self.assertEqual(actions[0]["action"], "dropped:forecast_outcomes[0]")

    def test_host_invalidation_cannot_erase_a_resolver_outcome(self):
        profile = Profile(sec_forecast_payload())
        profile.run()
        data = outcome_input()
        data["forecast_outcomes"][0].update({
            "forecast_id": FORECAST_ID,
            "invalidation_reason": "Host thinks the filing does not count.",
        })
        records = profile.journal.read()
        errors = validate_forecast_outcomes(
            data["forecast_outcomes"], data=data, records=records,
        )
        self.assertEqual(
            errors, [f"forecast_outcome_resolver_owned:0:{FORECAST_ID}"],
        )

        forged = {
            "record_id": "forecast-outcome-forged",
            "record_type": "forecast_outcome",
            "agent": "sovereign-host",
            "payload": {
                "forecast_id": FORECAST_ID,
                "observed_at": "2026-09-22T00:00:00Z",
                "observed_value": 1.0,
                "confidence_probability": 0.8,
                "resolved_outcome": 0,
                "invalidated": True,
                "invalidation_reason": "forged",
            },
        }
        calibrated = calibration_forecast_outcomes([*records, forged])
        self.assertEqual(len(calibrated), 1)
        self.assertEqual(calibrated[0]["provenance"], "mac_resolver")
        self.assertFalse(calibrated[0]["invalidated"])

    def test_ledger_marks_resolver_owned_forecasts_and_work_order_skips_them(self):
        profile = Profile(sec_forecast_payload(target_at="2026-10-01T18:00:00Z"))
        ledger = forecast_ledger_summary(profile.journal.read(), now=NOW)
        item = ledger["items"][0]
        self.assertEqual(item["measured_by"], "mac_resolver")
        self.assertEqual(item["measurement_status"], "open")
        self.assertEqual(_build_due_forecasts(ledger["items"], NOW), [])
        host_item = dict(item)
        del host_item["measured_by"]
        self.assertEqual(len(_build_due_forecasts([host_item], NOW)), 1)

    def test_tampered_resolver_artifact_fails_integrity(self):
        profile = Profile(sec_forecast_payload())
        profile.run()
        for artifact, label in zip(
            sorted(
                profile.artifacts(),
                key=lambda path: path.stem
                != profile.outcome()["payload"]["artifact_sha256"],
            ),
            ("artifact", "submissions_artifact"),
        ):
            with self.subTest(label=label):
                original = artifact.read_bytes()
                artifact.write_bytes(original + b" ")
                problems = verify_artifact_records(
                    profile.journal.read(), profile_root=profile.root,
                )
                artifact.write_bytes(original)
                self.assertIn(
                    f"forecast-outcome:{FORECAST_ID}:{label}_hash_mismatch",
                    problems,
                )


class CalibrationStrataTests(unittest.TestCase):
    def test_resolver_and_host_strata_are_never_pooled(self):
        profile = Profile(sec_forecast_payload())
        profile.run()
        host = forecast_payload(forecast_id="forecast-host")
        host_records = [
            forecast_registered(host),
            {
                "record_id": "forecast-outcome:forecast-host",
                "record_type": "forecast_outcome",
                "agent": "sovereign-host",
                "payload": {
                    "forecast_id": "forecast-host",
                    "observed_at": "2026-09-17T16:01:00Z",
                    "observed_value": 110.0,
                    "confidence_probability": 0.65,
                    "resolved_outcome": 0,
                    "delta_from_baseline": -10.0,
                    "invalidated": False,
                },
            },
        ]
        records = [*profile.journal.read(), *host_records]

        outcome_summary = forecast_outcome_summary(records)
        self.assertEqual(outcome_summary["calibration"]["n"], 1)
        self.assertEqual(outcome_summary["calibration"]["brier"], 0.65 ** 2)
        resolver = outcome_summary["resolver_calibration"]
        self.assertEqual((resolver["n"], resolver["stratum"]), (1, "mac_resolver:sec_xbrl"))
        self.assertAlmostEqual(resolver["brier"], 0.2 ** 2)

        summary = empirical_calibration_summary(records)
        self.assertEqual(summary["forecast_outcome_calibration"]["n"], 1)
        self.assertEqual(summary["resolver_forecast_outcome_calibration"]["n"], 1)
        self.assertEqual(
            {row["forecast_id"]: row["stratum"] for row in summary["recent_rows"]},
            {
                FORECAST_ID: "mac_resolver:sec_xbrl",
                "forecast-host": "host_measured",
            },
        )
        self.assertEqual(
            {row["stratum"] for row in summary["timing_groups"]},
            {"mac_resolver:sec_xbrl", "host_measured"},
        )
        self.assertEqual(
            summary["directional_decision_metrics"]
            ["recommended_direction_forecast_true_rate"]["denominator"]
            + summary["resolver_directional_decision_metrics"]
            ["recommended_direction_forecast_true_rate"]["denominator"],
            0,
        )


def sec_registration(**overrides):
    row = forecast(
        forecast_id=FORECAST_ID,
        metric=sec_metric(),
        horizon={
            "label": "FixtureQqqq fiscal Q3 2026 10-Q",
            "target_at": "2026-12-20T00:00:00Z",
            "observation_window_seconds": 7 * 86400,
        },
        entry_context=None,
        resolution=resolution(),
    )
    row.update(overrides)
    return row


POST_CUTOVER = "2026-09-01T00:00:00Z"


class RegistrationContractTests(unittest.TestCase):
    def errors(self, row, *, cutover=POST_CUTOVER):
        data = forecast_input(row)
        with patch(
            "runtime.forecasts.FORECAST_RESOLUTION_EFFECTIVE_AT", cutover,
        ):
            return validate_forecast_registrations(
                [row], data=data, records=[],
            )

    def test_valid_contract_is_accepted_after_cutover(self):
        self.assertEqual(self.errors(sec_registration()), [])
        self.assertEqual(
            self.errors(dict(sec_registration(), resolution=None)), [],
        )

    def test_pre_cutover_resolution_key_keeps_old_behaviour(self):
        row = sec_registration()
        errors = self.errors(row, cutover="2027-01-01T00:00:00Z")
        self.assertEqual(errors, ["forecast_registration_invalid:0:fields"])
        data = forecast_input(row)
        cleaned, actions = quarantine_quality_errors(data, errors)
        self.assertNotIn("forecast_registrations", cleaned)
        self.assertEqual(actions[0]["action"], "dropped:forecast_registrations")

    def test_invalid_contracts_are_rejected_with_specific_codes(self):
        base = resolution()
        cases = (
            ("cik", {"cik": "796343"}),
            ("kind", {"kind": "yahoo_close"}),
            ("taxonomy", {"taxonomy": "ifrs-full"}),
            ("concept", {"concept": "us-gaap:Revenues"}),
            ("unit", {"unit": "EUR"}),
            ("divisor", {"divisor": 100}),
            ("period", {"period": {"start": "2026-08-28", "end": "2026-05-30"}}),
            ("forms_amendment", {"forms": ["10-Q/A"]}),
            ("forms", {"forms": ["8-K"]}),
            ("baseline_fact_accn", {
                "baseline_fact": {**base["baseline_fact"], "accn": "x"},
            }),
            ("period_order", {
                "period": {"start": "2025-03-01", "end": "2025-05-30"},
            }),
            ("fields", {"extra": True}),
        )
        for detail, change in cases:
            with self.subTest(detail=detail):
                row = sec_registration(resolution={**base, **change})
                self.assertIn(
                    f"forecast_resolution_invalid:0:{detail}",
                    self.errors(row),
                )

    def test_metric_scale_and_unit_must_match_the_contract(self):
        cases = (
            ("metric_unit", {"metric": {**sec_metric(), "unit": "percent"}}),
            ("baseline_value_mismatch", {
                "metric": sec_metric(baseline_value=5_988_000_000.0),
            }),
            ("expectation_scale", {"expectation": {
                "kind": "range", "direction": None,
                "lower_bound": 6.5e9, "upper_bound": 7e9,
            }}),
        )
        for detail, change in cases:
            with self.subTest(detail=detail):
                self.assertIn(
                    f"forecast_resolution_invalid:0:{detail}",
                    self.errors(sec_registration(**change)),
                )

    def test_invalid_contract_drops_only_that_forecast_row(self):
        code = "forecast_resolution_invalid:1:cik"
        data = {"forecast_registrations": [{"forecast_id": "a"}, {"forecast_id": "b"}]}
        self.assertEqual(classify_error(code), "quality")
        cleaned, actions = quarantine_quality_errors(data, [code])
        self.assertEqual(cleaned["forecast_registrations"], [{"forecast_id": "a"}])
        self.assertEqual(actions[0]["action"], "dropped:forecast_registrations[1]")


class ResolverExecutionBoundaryTests(unittest.TestCase):
    def test_enablement_defaults_to_local_primary_and_env_disables(self):
        self.assertTrue(resolver_enabled("local_primary", {}))
        for origin in ("manual", "github_fallback", None):
            self.assertFalse(resolver_enabled(origin, {}))
        self.assertFalse(resolver_enabled(
            "local_primary", {"SOVEREIGN_FORECAST_RESOLVER": "0"},
        ))
        self.assertTrue(resolver_enabled(
            "manual", {"SOVEREIGN_FORECAST_RESOLVER": "1"},
        ))
        self.assertIsNone(run_executor_pass(
            MagicMock(), executor_origin="manual", environ={},
        ))

    def test_history_replay_disables_the_resolver_in_both_subprocesses(self):
        from ops import history_replay_check

        completed = MagicMock(returncode=0, stdout="")
        with patch.object(
            history_replay_check.subprocess, "run", return_value=completed,
        ) as run:
            history_replay_check.run_cycle(
                "python3", Path("."), timeout_seconds=1,
            )
        self.assertEqual(run.call_count, 2)
        for call in run.call_args_list:
            self.assertEqual(call.kwargs["env"]["SOVEREIGN_FORECAST_RESOLVER"], "0")

    def run_main(self, origin, environ):
        root = Path(tempfile.mkdtemp(prefix="resolver-main-"))
        inputs = root / "host_input"
        inputs.mkdir()
        (inputs / "broken.json").write_text("{", encoding="utf-8")
        # Core runs promoted inputs only (runtime/host_publication.py).
        from .host_publication import content_sha256, marker_path
        marker = marker_path(inputs, "broken.json")
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(content_sha256(inputs / "broken.json") + "\n",
                          encoding="utf-8")
        (inputs / ".promotion_policy.json").write_text(
            json.dumps({"schema_version": 1, "legacy_files": []}),
            encoding="utf-8")
        resolve = MagicMock(return_value={"eligible": [], "resolved": [],
                                          "unresolvable": [], "pending": [],
                                          "source_failures": [], "conflicts": [],
                                          "deferred_fetch_budget": [],
                                          "fetches": 0, "written": 0})
        args = ["--input-dir", str(inputs), "--journal", str(root / "audit.jsonl")]
        if origin is not None:
            args += ["--executor-origin", origin]
        with patch.object(resolver_module, "run_forecast_resolver", resolve), \
                patch.dict("os.environ", environ, clear=False):
            run_host_cycle_main(args)
        return resolve

    def test_executor_pass_invokes_resolver_once_only_when_enabled(self):
        with patch.dict("os.environ", {"GITHUB_ACTIONS": "false"}):
            self.assertEqual(
                self.run_main("local_primary", {"SOVEREIGN_FORECAST_RESOLVER": ""})
                .call_count,
                1,
            )
            self.assertEqual(
                self.run_main("local_primary", {"SOVEREIGN_FORECAST_RESOLVER": "0"})
                .call_count,
                0,
            )
            self.assertEqual(
                self.run_main("manual", {"SOVEREIGN_FORECAST_RESOLVER": ""})
                .call_count,
                0,
            )

    def test_admission_and_readmission_never_reach_the_resolver(self):
        root = Path(tempfile.mkdtemp(prefix="resolver-admission-"))
        journal = AuditJournal(root / "journal.jsonl")
        row = sec_registration(horizon={
            "label": "FixtureQqqq fiscal Q3 2026 10-Q",
            "target_at": "2026-09-21T00:00:00Z",
            "observation_window_seconds": 7 * 86400,
        })
        row["metric"]["baseline_observed_at"] = "2026-09-17T16:00:00Z"
        data = forecast_input(row)
        path = root / "cycle.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        tripwire = MagicMock(side_effect=AssertionError("network in admission"))
        with patch(
            "runtime.forecasts.FORECAST_RESOLUTION_EFFECTIVE_AT", POST_CUTOVER,
        ), patch(
            "runtime.run_host_cycle.load_journal_records", return_value=[],
        ), patch.object(
            resolver_module, "fetch_sec_document", tripwire,
        ), patch.object(resolver_module, "run_forecast_resolver", tripwire):
            run_one(path, journal)
            registered = next(
                record["payload"] for record in journal.read()
                if record["record_type"] == "forecast_registered"
            )
            self.assertEqual(registered["resolution"], resolution())
            # Re-admission recomputes the identical payload (idempotent).
            self.assertEqual(
                _payload(row, data=data, records=journal.read()),
                registered,
            )
        tripwire.assert_not_called()

        # The Mac resolver then scores it; replaying the journal needs only
        # the persisted record and artifact.
        # This cycle registered at 2026-09-17T16:00Z, after FixtureQqqq's Q3
        # results 8-K (accepted 2026-09-10T20:06Z), so it is not scored.
        report = run_forecast_resolver(
            journal,
            profile_root=root,
            now=NOW,
            fetch=sec_fetcher(),
        )
        self.assertEqual(
            report["unresolvable"][0]["status"], "public_before_registration",
        )
        records = journal.read()
        self.assertEqual(
            verify_artifact_records(records, profile_root=root), [],
        )
        outcome = next(
            record["payload"] for record in records
            if record["record_type"] == "forecast_outcome"
        )
        self.assertEqual(
            outcome["public_disclosure"]["accessionNumber"],
            Q3_RELEASE_ACCESSION,
        )
        self.assertIsNone(outcome["resolved_outcome"])
        ledger = forecast_ledger_summary(records, now=NOW)
        self.assertEqual(
            ledger["items"][0]["measurement_status"], "unresolvable",
        )


if __name__ == "__main__":
    unittest.main()
