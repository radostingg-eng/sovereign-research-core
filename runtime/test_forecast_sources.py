"""Forecasts whose frozen source cannot resolve them (runtime/forecast_sources.py).

Synthetic forecasts shaped like the three that sat due in NEXT_RUN on
2026-10-30: a source naming last year's period (QQY), an investor-relations
URL the host could not read (GNRC) and a search pseudo-reference (TLN).
"""
import copy
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from . import cutover_activation as ca
from . import forecast_sources as fs
from .admission_policy import quarantine_quality_errors
from .audit_store import AuditJournal
from .forecast_outcomes import (
    forecast_outcome_summary,
    persist_forecast_outcomes,
    validate_forecast_outcomes,
)
from .forecasts import forecast_ledger_summary
from .run_host_cycle import validate_input
from .test_forecast_outcomes import FORECAST_ID, forecast_record, outcome_input
from .test_forecasts import forecast, forecast_input
from .work_order import build_work_order

NOW = datetime(2026, 9, 17, 16, 30, tzinfo=timezone.utc)
EARLY = "2026-09-01T00:00:00Z"


def web_source(stable_ref, instrument_ref="EXM Q3 2026 release and 10-Q"):
    return {"tool": "Web search", "field": "binding_terms_count",
            "instrument_ref": instrument_ref, "stable_ref": stable_ref}


def document_record(forecast_id=FORECAST_ID, *, stable_ref,
                    instrument_ref="EXM Q3 2026 release and 10-Q",
                    label="After EXM Q3 2026 release and 10-Q"):
    record = forecast_record()
    payload = record["payload"]
    payload["forecast_id"] = forecast_id
    payload["metric"] = {**payload["metric"], "name": "binding_terms_count",
                         "unit": "count",
                         "source": web_source(stable_ref, instrument_ref)}
    payload["horizon"] = {**payload["horizon"], "label": label}
    record["record_id"] = f"forecast:{forecast_id}"
    return record


QQY = dict(stable_ref="https://issuer.example.com/press/q3-2025-results",
           instrument_ref="Issuer Q3 2025 official results",
           label="Issuer Interim Report January-September 2026")
TLN = dict(stable_ref="web://search/revised-filing",
           instrument_ref="Revised system-wide filing", label="By Friday")
GNRC = dict(stable_ref="https://investor.example.com/")


def active(revision_from=EARLY):
    """The revision eligible from ``revision_from`` and active."""
    start = ca._instant(revision_from)
    return (patch.object(fs, "FORECAST_SOURCE_INVALID_EFFECTIVE_AT",
                         revision_from),
            ca.state_override(ca.ActivationState(
                intervals={fs.REVISION_ID: ((start, None),)})))


FAILED = "The frozen URL failed on the read and one retry."


def declaration_input(record, *, observed_at="2026-09-17T16:01:00Z",
                      reason=fs.URL_UNRETRIEVABLE, result=FAILED,
                      request=True):
    stable_ref = record["payload"]["metric"]["source"]["stable_ref"]
    data = outcome_input(observed_at=observed_at,
                         stable_ref=stable_ref.rstrip("/"),
                         origin="host_summary")
    call = data["research"][0]["tool_calls"][0]
    call["tool"] = "web.open" if request else "web.search"
    call["call"] = (
        {"action": "web.open", "arguments": {"url": stable_ref.rstrip("/")}}
        if request else
        {"action": "web.search", "arguments": {"query": "issuer results"}})
    call["result"] = result
    data["forecast_outcomes"] = [{
        "forecast_id": record["payload"]["forecast_id"],
        "source_invalid": reason,
        "tool_call_id": call["tool_call_id"],
        "evidence": ["stage:research_director"],
    }]
    return data


def later(record, target_at="2026-09-20T15:50:00Z"):
    record["payload"]["horizon"] = {**record["payload"]["horizon"],
                                    "target_at": target_at}
    return record


class MacSourceCheckTests(unittest.TestCase):
    def test_the_three_shapes_and_what_is_never_checked(self):
        cases = {
            "period": (document_record(**QQY), fs.PERIOD_MISMATCH),
            "pseudo": (document_record(**TLN), fs.PSEUDO_REFERENCE),
            "search page": (document_record(
                stable_ref="https://www.google.com/search?q=filing"),
                fs.PSEUDO_REFERENCE),
            "period in the url only": (document_record(
                stable_ref="https://ir.example.com/2025/Reports-2025-Third-"
                           "Quarter-Results/default.aspx",
                instrument_ref="Issuer official results",
                label="Issuer Q3 2026 earnings release"), fs.PERIOD_MISMATCH),
            "unreadable url": (document_record(**GNRC), None),
            "same period": (document_record(
                stable_ref="https://ir.example.com/q3-2026",
                instrument_ref="Q3 FY2026 results",
                label="third quarter 2026"), None),
            "ibkr": (forecast_record(), None),
        }
        for name, (record, reason) in cases.items():
            with self.subTest(name):
                issue = fs.source_issue(record["payload"])
                self.assertEqual(issue and issue[0], reason)
        resolver = document_record(**TLN)["payload"]
        resolver["resolution"] = {"kind": "sec_xbrl"}
        self.assertIsNone(fs.source_issue(resolver))

    def test_ledger_moves_them_out_of_due_and_the_matured_denominator(self):
        records = [document_record("f-vow", **QQY),
                   document_record("f-tln", **TLN),
                   document_record("f-gnrc", **GNRC), forecast_record()]
        ledger = forecast_ledger_summary(records, now=NOW)
        status = {row["forecast_id"]: (row["measurement_status"],
                                       row.get("unresolvable_reason"))
                  for row in ledger["items"]}
        self.assertEqual(status["f-vow"], ("unresolvable", "period_mismatch"))
        self.assertEqual(status["f-tln"], ("unresolvable", "pseudo_reference"))
        self.assertEqual(status["f-gnrc"][0], "open")
        self.assertEqual(ledger["source_invalid"], [
            "f-tln (pseudo_reference, mac)", "f-vow (period_mismatch, mac)"])
        summary = forecast_outcome_summary(records)
        self.assertEqual(summary["source_invalid_count"], 2)
        self.assertEqual(summary["matured_count"], summary["overdue_count"])

        order = build_work_order(now=NOW - timedelta(minutes=35),
                                 forecast_items=ledger["items"])
        self.assertEqual(
            sorted(row["forecast_id"] for row in order["due_forecasts"]),
            ["f-gnrc", FORECAST_ID])
        self.assertEqual(order["unresolvable_forecasts"], [
            "f-tln (pseudo_reference)", "f-vow (period_mismatch)"])
        later = build_work_order(now=NOW + timedelta(days=9),
                                 forecast_items=ledger["items"])
        self.assertEqual(later["unresolvable_forecasts"], [])


class RegistrationTests(unittest.TestCase):
    def registration(self, as_of):
        row = forecast(forecast_id="forecast-exm-terms")
        row["metric"]["source"] = web_source("web://search/exm-filing")
        data = forecast_input(row)
        data["as_of"] = as_of
        return data

    def test_warned_now_and_refused_only_once_the_revision_is_active(self):
        code = "forecast_source_unresolvable:0:pseudo_reference"
        before = self.registration("2026-10-30T22:59:00Z")
        self.assertEqual(fs.registration_source_errors(
            before["forecast_registrations"], data=before), [])
        data = self.registration("2026-10-30T23:30:00Z")
        self.assertIn(code, validate_input(data, "cycle-forecast.json"))
        with ca.state_override(ca.EMPTY_STATE):
            kept, actions = quarantine_quality_errors(data, [code])
        self.assertEqual(len(kept["forecast_registrations"]), 1)
        self.assertEqual(actions[0]["action"], "warned_only")
        eligible, state = active("2026-10-30T23:00:00Z")
        with eligible, state:
            refused, actions = quarantine_quality_errors(data, [code])
        self.assertEqual(refused["forecast_registrations"], [])
        self.assertEqual(actions[0]["action"],
                         "dropped:forecast_registrations[0]")


class HostDeclarationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="forecast-source-"))
        self.journal = AuditJournal(self.root / "journal.jsonl")
        self.record = document_record(**GNRC)
        for record_id, record_type, payload in (
            (self.record["record_id"], "forecast_registered",
             self.record["payload"]),
            ("cycle-receipt:cycle-outcome", "cycle_receipt",
             {"cycle_id": "cycle-outcome", "snapshot_id": "o.json:pending"}),
            ("cycle-stage:cycle-outcome:decision", "cycle_stage",
             {"cycle_id": "cycle-outcome"}),
            ("tool-provenance:cycle-outcome", "tool_provenance",
             {"cycle_id": "cycle-outcome"}),
            ("cycle-stage:cycle-outcome:research_director", "cycle_stage",
             {"cycle_id": "cycle-outcome"}),
        ):
            self.journal.append(record_id=record_id, record_type=record_type,
                                agent="test", payload=dict(payload))

    def validate(self, data, records=None):
        return validate_forecast_outcomes(
            data["forecast_outcomes"], data=data,
            records=records if records is not None else [self.record])

    def test_refused_before_the_revision_and_journaled_unresolvable_after(self):
        data = declaration_input(self.record)
        with ca.state_override(ca.EMPTY_STATE):
            self.assertIn("forecast_outcome_invalid:0:fields",
                          self.validate(data))
        eligible, state = active()
        with eligible, state:
            self.assertEqual(self.validate(data), [])
            added = persist_forecast_outcomes(
                data, self.journal, {"cycle_id": "cycle-outcome"},
                all_records=self.journal.read())
            self.assertEqual(added, 1)
            records = self.journal.read()
            self.assertIn("forecast_outcome_already_measured:0:"
                          + FORECAST_ID, self.validate(data, records))
        self.assertEqual(records[-1]["payload"]["read_error"], FAILED)
        self.assertEqual(
            [row["record_type"] for row in records][-1], fs.RECORD_TYPE)
        self.assertNotIn("forecast_outcome",
                         {row["record_type"] for row in records})
        ledger = forecast_ledger_summary(records, now=NOW)
        item = ledger["items"][0]
        self.assertEqual((item["measurement_status"],
                          item["unresolvable_reason"],
                          item["unresolvable_by"]),
                         ("unresolvable", "url_unretrievable", "host"))
        summary = forecast_outcome_summary(records)
        self.assertEqual((summary["matured_count"],
                          summary["calibration"]["n"]), (0, 0))

    def test_each_reason_must_agree_with_the_evidence(self):
        """Adversarial round 5: a false declaration removed a forecast's
        scoring exposure, some before its target date."""
        ibkr = forecast_record()
        vow, tln = document_record(**QQY), document_record(**TLN)
        upcoming = later(document_record(**GNRC))

        def code(name):
            return f"forecast_source_invalid_row:0:{name}"

        connector = declaration_input(ibkr)
        connector["research"][0]["tool_calls"][0]["provenance"][
            "source_refs"] = [{"kind": "uri", "value": "ibkr://price/VRT"}]
        other_ref = declaration_input(self.record)
        other_ref["research"][0]["tool_calls"][0]["provenance"][
            "source_refs"] = [{"kind": "url", "value": "https://other.example"}]
        read_ok = declaration_input(
            self.record, result="Q3 2026 release read; 3 binding terms.")
        retried_ok = declaration_input(self.record)
        calls = retried_ok["research"][0]["tool_calls"]
        calls.append({**copy.deepcopy(calls[0]), "tool_call_id": "reread",
                      "result": "Opened the Q3 2026 release; 2 terms."})
        captured = declaration_input(self.record)
        captured["research"][0]["tool_calls"][0]["provenance"][
            "web_sources"] = [{"url": "https://investor.example.com",
                               "excerpt": "Q3 2026 results ..."}]
        refused = {
            "early read": (declaration_input(
                self.record, observed_at="2026-09-17T15:40:00Z"),
                [self.record], "before_target"),
            "before the target date": (declaration_input(upcoming),
                                       [upcoming], "before_target"),
            "connector": (connector, [ibkr], "connector_source"),
            "another source": (other_ref, [self.record], "stable_ref"),
            "unknown reason": (declaration_input(
                self.record, reason="paywalled"), [self.record], "reason"),
            "period the mac cannot see": (declaration_input(
                self.record, reason=fs.PERIOD_MISMATCH), [self.record],
                "reason_unverified"),
            "pseudo ref that is a url": (declaration_input(
                self.record, reason=fs.PSEUDO_REFERENCE), [self.record],
                "reason_unverified"),
            "unretrievable pseudo ref": (declaration_input(tln), [tln],
                                         "reason_unverified"),
            "successful read": (read_ok, [self.record], "no_read_error"),
            "successful read, same run": (read_ok, [self.record],
                                          "url_read_succeeded"),
            "a reread succeeded": (retried_ok, [self.record],
                                   "url_read_succeeded"),
            "content captured": (captured, [self.record],
                                 "url_read_succeeded"),
            "a search is no read": (declaration_input(
                self.record, request=False), [self.record], "no_read_error"),
        }
        eligible, state = active()
        with eligible, state:
            for name, (data, records, expected) in refused.items():
                with self.subTest(name):
                    self.assertIn(code(expected), self.validate(data, records))
            # The Mac proves these from the registration, so any time.
            self.assertEqual(self.validate(declaration_input(
                later(vow), reason=fs.PERIOD_MISMATCH,
                result="The frozen URL reports Q3 2025."), [vow]), [])
            self.assertEqual(self.validate(declaration_input(
                tln, reason=fs.PSEUDO_REFERENCE, request=False,
                result="No retrievable page."), [tln]), [])

    def test_a_journaled_declaration_counts_only_when_consistent(self):
        def declaration(**payload):
            return {"record_id": "forecast-source-invalid:x",
                    "record_type": fs.RECORD_TYPE,
                    "payload": {"forecast_id": FORECAST_ID,
                                "attempted_at": "2026-09-17T16:01:00Z",
                                "read_error": FAILED,
                                "reason": fs.URL_UNRETRIEVABLE, **payload}}

        for name, record, status in (
            ("read error after target", declaration(), "unresolvable"),
            ("no read error", declaration(read_error=None), "overdue"),
            ("before target", declaration(
                attempted_at="2026-09-17T15:40:00Z"), "overdue"),
            ("reason the mac denies", declaration(
                reason=fs.PERIOD_MISMATCH), "overdue"),
        ):
            with self.subTest(name):
                items = forecast_ledger_summary(
                    [self.record, record],
                    now=NOW + timedelta(hours=1))["items"]
                self.assertEqual(items[0]["measurement_status"], status)

    def test_read_errors(self):
        for result, expected in (
            ("Internal Error: the frozen URL was not accessible.", True),
            ({"error": "HTTP 403 Forbidden"}, True),
            ({"status_code": 404}, True),
            ("Retrieved successfully; no error.", False),
            ("Q3 2026 release: 2 binding terms.", False),
            ({"terms": 2}, False),
            (None, False),
        ):
            with self.subTest(str(result)):
                self.assertEqual(
                    fs.read_error({"result": result}) is not None, expected)


class DiscriminationCaseTests(unittest.TestCase):
    def test_the_synthetic_case_adds_a_row_to_a_real_read_of_the_frozen_ref(self):
        record = document_record(**GNRC)
        record["created_at"] = "2026-09-17T15:00:00Z"
        receipt = {"record_type": "cycle_receipt", "payload": {
            "cycle_id": "cycle-read", "status": "completed",
            "started_at": "2026-09-17T16:00:00Z"}}
        semantic = {"cycle_id": "cycle-read", "findings": [
            {"id": "other", "source_refs": []},
            {"id": "frozen-source", "source_refs": ["https://investor.example.com"]}],
            "research": [{"tool_calls": [{
                "tool_call_id": "gnrc-search", "action": "web.search",
                "arguments": {"query": "issuer results"},
                "result": "Search failed.",
                "observed_at": "2026-09-17T16:01:00Z",
                "source_refs": [{"kind": "url",
                                 "value": "https://investor.example.com"}]}, {
                "tool_call_id": "gnrc-read", "action": "web.open",
                "arguments": {"url": "https://investor.example.com"},
                "result": "The frozen URL failed on the read and a retry.",
                "observed_at": "2026-09-17T16:01:00Z",
                "source_refs": [{"kind": "url",
                                 "value": "https://investor.example.com"}]}]}]}
        with tempfile.TemporaryDirectory() as temp:
            sources = Path(temp) / "host_staging" / "accepted_sources"
            sources.mkdir(parents=True)
            (sources / "cycle-read.semantic-abc.json").write_text(
                json.dumps(semantic), encoding="utf-8")
            cases = fs.discrimination_cases(Path(temp), [record, receipt])
            self.assertEqual(fs.discrimination_cases(Path(temp), [
                record, receipt, {"record_type": fs.RECORD_TYPE, "payload": {
                    "forecast_id": FORECAST_ID, "reason": fs.URL_UNRETRIEVABLE,
                    "attempted_at": "2026-09-17T16:01:00Z",
                    "read_error": FAILED}}]), [])
        self.assertEqual(len(cases), 1)
        self.assertEqual(cases[0]["semantic"]["forecast_outcomes"], [{
            "forecast_id": FORECAST_ID, "source_invalid": "url_unretrievable",
            "tool_call_id": "gnrc-read", "evidence": ["finding:frozen-source"]}])
        self.assertEqual(copy.deepcopy(cases[0])["input"],
                         "cycle-read.semantic.json")


if __name__ == "__main__":
    unittest.main()
