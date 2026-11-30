"""A new sale needs a current, pre-registered thesis (R1, #416).

runtime/thesis_required_sale.py: once the gated revision
thesis_required_sale is active for a cycle, admission refuses a new sale
whose decision.thesis_version_id does not cite a current thesis version
journaled before the cycle; before that the same check is a warning that
drops nothing. Rolls and closes are never checked. Synthetic data only.
"""
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pytest
# Operator tooling (ops/) is not part of the shared core; these tests run where it is installed.
cli = pytest.importorskip("ops.cutover_activation")
from . import cutover_activation as ca
from .admission_policy import (
    classify_error,
    normalize_opportunity_research_state_shape,
)
from .audit_store import AuditJournal
from .decision_cards import build_decision_cards
from .engine import canonical_json, make_record
from .host_feedback import explain
from .run_host_cycle import main
from .staged_intake import process_staging
from .test_instruction_run_leniency import CYCLE_ID, instruction_run
from .test_put_cash_coverage_cutover import PUT_ID, admit, new_option
from .thesis_required_sale import (
    CARD_KEY,
    CARD_PREFIX,
    CODE,
    REASONS,
    THESIS_REQUIRED_SALE_EFFECTIVE_AT,
    sale_without_thesis_errors,
    thesis_required_sale_applies,
)

ROOT = Path(__file__).resolve().parents[1]
ELIGIBLE_PATCH = (
    "runtime.thesis_required_sale.THESIS_REQUIRED_SALE_EFFECTIVE_AT")
# Before the fixture's as_of (2026-09-17T16:00Z).
PAST = "2026-09-01T00:00:00Z"
WRITTEN = "2026-09-16T20:00:00Z"
JOURNALED = "2026-09-16T20:05:00+00:00"


def version(number=1, *, symbol="QWK", cycle_id="cycle-thesis-qwk",
            written_at=WRITTEN, created_at=JOURNALED):
    """One journal thesis_version (runtime/theses.py shape)."""
    scenarios = {
        name: {"p": p, "price": price, "drivers": [
            {"claim": f"{name} driver", "source": "10-Q filed 2026-08-01",
             "observed_at": "2026-09-10"}]}
        for name, p, price in (("bear", 0.25, 30.0), ("base", 0.5, 45.0),
                               ("bull", 0.25, 70.0))
    }
    return {
        "record_id": f"thesis-version:{symbol}:v{number}",
        "record_type": "thesis_version",
        "created_at": created_at,
        "payload": {
            "schema_version": 1, "symbol": symbol, "version": number,
            "version_id": f"thesis:{symbol}:v{number}",
            "written_at": written_at, "cycle_id": cycle_id,
            "horizon": "2029-01-19", "scenarios": scenarios,
            "market_contrast_note": "No edge on the base case.",
            "kill_signals": [], "upgrade_signals": [], "operator_views": [],
            "challenger": None,
            "provenance": {"kind": "host", "cycle_id": cycle_id,
                           "draft_ids": [], "adopted_draft_id": None},
            "supersedes": (None if number == 1
                           else f"thesis:{symbol}:v{number - 1}"),
        },
    }


def results_after_thesis():
    """An idea review trigger that dates QWK results after WRITTEN (a date
    without a time counts from 21:00 UTC)."""
    return {
        "record_id": "opportunity-event:qwk-results",
        "record_type": "opportunity_event",
        "created_at": "2026-09-10T08:00:00+00:00",
        "payload": {
            "identity": {"instrument": "QWK"},
            "research_state": {"review_triggers": [
                {"condition": "QWK quarterly results 2026-09-16"}]},
        },
    }


def covered_call(cite=None):
    value = new_option(right="Call", phrase=False)
    if cite is not None:
        value["decision"]["thesis_version_id"] = cite
    return value


def codes(result):
    return sorted(code for code in [*result.quality_warnings,
                                    *result.integrity_errors]
                  if code.startswith(CODE))


class GateTests(unittest.TestCase):
    def test_before_activation_a_sale_without_thesis_is_a_warning(self):
        # Eligible but not activated (the committed record's default).
        with patch(ELIGIBLE_PATCH, PAST), ca.state_override(ca.EMPTY_STATE):
            data, result = admit(covered_call(), [])
        self.assertFalse(result.refused, result.integrity_errors)
        expected = f"{CODE}:no_thesis:QWK"
        self.assertEqual(result.quality_warnings.count(expected), 1)
        self.assertIn({"error": expected, "code": CODE,
                       "action": "warned_only"}, result.quarantine_actions)
        # Nothing is dropped: the instruction and its evidence stay.
        self.assertEqual(
            result.data, normalize_opportunity_research_state_shape(data))
        self.assertEqual(classify_error(expected, data), "quality")

    def test_before_the_eligibility_date_it_is_a_warning(self):
        # Activated in every interval, but the cycle is before its date.
        self.assertGreater(THESIS_REQUIRED_SALE_EFFECTIVE_AT,
                           "2026-09-17T16:00:00Z")
        _data, result = admit(covered_call(), [])
        self.assertFalse(result.refused, result.integrity_errors)
        self.assertEqual(codes(result), [f"{CODE}:no_thesis:QWK"])

    def test_active_refuses_a_sale_without_any_thesis(self):
        with patch(ELIGIBLE_PATCH, PAST):
            data, result = admit(covered_call(), [])
            self.assertTrue(thesis_required_sale_applies(data))
            self.assertEqual(classify_error(f"{CODE}:no_thesis:QWK"),
                             "quality")
        self.assertTrue(result.refused)
        self.assertEqual(result.integrity_errors, [f"{CODE}:no_thesis:QWK"])

    def test_active_refuses_a_stale_thesis(self):
        records = [results_after_thesis(), version()]
        with patch(ELIGIBLE_PATCH, PAST):
            _data, result = admit(covered_call("thesis:QWK:v1"), records)
        self.assertTrue(result.refused)
        self.assertEqual(result.integrity_errors, [f"{CODE}:stale:QWK"])

    def test_active_refuses_a_thesis_the_results_calendar_made_stale(self):
        def calendar(created_at):
            # runtime/results_calendar.py: QWK reported after WRITTEN.
            return {
                "record_id": f"results-calendar:QWK:{created_at[:10]}",
                "record_type": "results_calendar", "created_at": created_at,
                "payload": {"schema_version": 1, "symbol": "QWK",
                            "observed_at": created_at, "scheduled": [],
                            "reported": [{"source": "host_reported",
                                          "date": "2026-09-16",
                                          "ref": "https://example.com/c"}]},
            }
        for created_at, refused in (("2026-09-17T08:00:00+00:00", True),
                                    ("2026-09-17T17:00:00+00:00", False)):
            with self.subTest(created_at), patch(ELIGIBLE_PATCH, PAST):
                _data, result = admit(covered_call("thesis:QWK:v1"),
                                      [version(), calendar(created_at)])
                self.assertEqual(result.refused, refused)
                self.assertEqual(codes(result),
                                 [f"{CODE}:stale:QWK"] if refused else [])

    def test_active_accepts_a_current_preregistered_thesis(self):
        with patch(ELIGIBLE_PATCH, PAST):
            _data, result = admit(covered_call("thesis:QWK:v1"), [version()])
        self.assertFalse(result.refused, result.integrity_errors)
        self.assertEqual(codes(result), [])

    def test_rolls_and_closes_are_never_checked(self):
        cases = {
            "roll combo": instruction_run(),
            "buy to close": new_option(action="BUY_TO_CLOSE", side="BUY",
                                       phrase=False),
            "sell to close": new_option(action="SELL_TO_CLOSE",
                                        phrase=False),
        }
        for name, value in cases.items():
            with self.subTest(name), patch(ELIGIBLE_PATCH, PAST):
                _data, result = admit(value, [])
                self.assertFalse(result.refused, result.integrity_errors)
                self.assertEqual(codes(result), [])

    def test_a_thesis_written_in_the_same_cycle_does_not_count(self):
        own = version(cycle_id=CYCLE_ID, written_at="2026-09-17T16:00:00Z",
                      created_at="2026-09-17T16:00:00+00:00")
        later = version(cycle_id="cycle-later",
                        created_at="2026-09-17T16:00:01+00:00")
        prior_and_own = [version(), version(2, cycle_id=CYCLE_ID,
                                            written_at="2026-09-17T16:00:00Z",
                                            created_at="2026-09-17T16:30:00Z")]
        cases = (
            ([own], "thesis:QWK:v1", "no_thesis"),
            # Journaled after the as_of: not in any NEXT_RUN the host read.
            ([later], "thesis:QWK:v1", "no_thesis"),
            (prior_and_own, "thesis:QWK:v2", "not_recorded"),
        )
        for records, cite, reason in cases:
            with self.subTest(reason=reason, cite=cite), \
                    patch(ELIGIBLE_PATCH, PAST):
                _data, result = admit(covered_call(cite), records)
                self.assertTrue(result.refused)
                self.assertEqual(result.integrity_errors,
                                 [f"{CODE}:{reason}:QWK"])

    def test_each_citation_problem_is_named(self):
        cases = (
            ([version()], None, "not_cited"),
            ([version(), version(2, created_at="2026-09-17T09:00:00Z",
                                 written_at="2026-09-17T08:55:00Z",
                                 cycle_id="cycle-thesis-qwk-2")],
             "thesis:QWK:v1", "superseded"),
            ([version(), version(symbol="ABC")], "thesis:ABC:v1",
             "other_symbol"),
        )
        for records, cite, reason in cases:
            with self.subTest(reason), patch(ELIGIBLE_PATCH, PAST):
                _data, result = admit(covered_call(cite), records)
                self.assertEqual(result.integrity_errors,
                                 [f"{CODE}:{reason}:QWK"])
                self.assertIn(reason, REASONS)

    def test_a_re_admission_reads_only_what_was_journaled_by_as_of(self):
        data, _result = admit(covered_call("thesis:QWK:v1"), [version()])
        later = [results_after_thesis() | {
            "created_at": "2026-09-18T08:00:00+00:00"}, version()]
        self.assertEqual(sale_without_thesis_errors(data, [version()]), [])
        self.assertEqual(sale_without_thesis_errors(data, later), [])

    def test_guidance_says_delete_and_get_a_thesis(self):
        entry = explain(f"{CODE}:stale:QWK")
        self.assertEqual(entry["code"], CODE)
        self.assertEqual(entry["detail"], "stale:QWK")
        self.assertIn("decision.thesis_version_id", entry["means"])
        self.assertIn("REFUSED", entry["means"])
        self.assertIn("delete that saved instruction (B7", entry["fix"])
        self.assertIn("run an off-hours thesis run", entry["fix"])
        self.assertIn("stale, refresh it", entry["fix"])


class CutoverControlTests(unittest.TestCase):
    def test_status_lists_the_revision_eligible_but_not_active(self):
        record = json.loads((ROOT / ca.RECORD_PATH).read_text(encoding="utf-8"))
        record["revisions"]["thesis_required_sale"]["events"] = []
        with tempfile.TemporaryDirectory(prefix="trs-status-") as tmp:
            path = Path(tmp) / ca.RECORD_PATH
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(record), encoding="utf-8")
            rows = {
                when: {row["revision"]: row for row in cli.status(
                    Path(tmp), None, datetime.fromisoformat(when))["revisions"]}
                for when in ("2026-10-29T12:00:00+00:00",
                             "2026-10-30T12:00:00+00:00")
            }
        before, after = (rows[when]["thesis_required_sale"]
                         for when in sorted(rows))
        self.assertEqual(before["status"], "not_eligible")
        self.assertEqual(
            {key: after[key] for key in (
                "kind", "eligible_at", "status", "canary", "activations")},
            {"kind": ca.GATED, "eligible_at": "2026-10-30T00:00:00Z",
             "status": "eligible_not_active", "canary": None,
             "activations": 0})


class EndToEndTests(unittest.TestCase):
    """Staging, execution and the decision card on a temporary profile."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="thesis-sale-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.inputs = self.root / "host_input"
        self.staging = self.root / "host_staging"
        self.inputs.mkdir()
        self.staging.mkdir()
        (self.inputs / ".promotion_policy.json").write_text(
            json.dumps({"schema_version": 1, "legacy_files": []}),
            encoding="utf-8")
        (self.root / "audit").mkdir()
        self.journal_path = self.root / "audit" / "host-cycle.jsonl"
        prior, lines = None, []
        for row in [version()]:
            record = make_record(
                row["record_id"], row["record_type"], "sovereign-host",
                row["payload"], (), prior, created_at=row["created_at"])
            prior = record["record_hash"]
            lines.append(canonical_json(record))
        self.journal_path.write_text("\n".join(lines) + "\n",
                                     encoding="utf-8")
        self.journal = AuditJournal(self.journal_path)

    def stage(self, value):
        name = f"{value['cycle_id']}.semantic.json"
        (self.staging / name).write_text(
            json.dumps(value, indent=2) + "\n", encoding="utf-8")
        return process_staging(self.staging, self.inputs,
                               records=self.journal.read())

    def test_warning_mode_keeps_the_cycle_and_the_card_says_so(self):
        with patch(ELIGIBLE_PATCH, PAST), ca.state_override(ca.EMPTY_STATE):
            promoted, refused = self.stage(covered_call())
            self.assertEqual(refused, [], refused and refused[0]["reason"])
            self.assertEqual(len(promoted), 1)
            with patch("runtime.integrity.AUDIT_DIR", self.root / "audit"):
                self.assertEqual(main([
                    "--input-dir", str(self.inputs),
                    "--journal", str(self.journal_path)]), 0)
        receipt = next(
            record["payload"] for record in self.journal.read()
            if record["record_type"] == "cycle_receipt")
        self.assertEqual(receipt["status"], "completed")
        self.assertIn(f"{CODE}:not_cited:QWK", receipt["admission_warnings"])
        [card] = [card for card in build_decision_cards(self.journal.read())
                  if PUT_ID in card["instruction_ids"]]
        self.assertEqual(card[CARD_KEY],
                         f"{CARD_PREFIX}: {REASONS['not_cited']}")

    def test_active_refuses_at_staging(self):
        with patch(ELIGIBLE_PATCH, PAST):
            promoted, refused = self.stage(covered_call())
        self.assertEqual(promoted, [])
        self.assertEqual(len(refused), 1)
        self.assertIn(f"{CODE}:not_cited:QWK", refused[0]["reason"])

    def test_active_promotes_a_sale_citing_a_current_thesis(self):
        with patch(ELIGIBLE_PATCH, PAST):
            promoted, refused = self.stage(covered_call("thesis:QWK:v1"))
        self.assertEqual(refused, [], refused and refused[0]["reason"])
        self.assertEqual(len(promoted), 1)


if __name__ == "__main__":
    unittest.main()
