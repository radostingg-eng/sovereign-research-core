"""runtime/quarantine_target_cutover.py: id-keyed quarantine targets (#416).

Every test pins which side of QUARANTINE_TARGET_EFFECTIVE_AT the cycle sits
on: after it the row a code names by id or pointer is dropped, before it
today's handler runs unchanged (it found nothing and dropped nothing). The
read-side note makes a handler that cannot find its row visible.
"""
import copy
import tempfile
import unittest
from pathlib import Path

from .admission_policy import (
    admit_with_quarantine,
    quarantine_quality_errors,
    quarantine_target_not_found_notes,
)
from .audit_store import AuditJournal
from .host_feedback import admission_feedback
from .run_host_cycle import required_finalization_record_types
from .test_worker_research_dispositions import cycle_data
from .worker_projection import persist_worker_projection, worker_projection_id
from .worker_research_dispositions import (
    validate_worker_research_dispositions,
)

AFTER = "2026-10-31T01:00:00Z"
BEFORE = "2026-10-30T23:00:00Z"


def at(as_of, **sections):
    return {"snapshot": {"as_of": as_of}, **copy.deepcopy(sections)}


def disposition(record_id, disposition="rejected"):
    return {
        "worker_record_id": record_id,
        "disposition": disposition,
        "evidence": ["stage:research_director"],
        "rationale": "Independent current-cycle work assessed the lead.",
        "revisit_condition": None,
    }


def goal_row(mode, goal_id, value=1.0):
    return {"mode": mode, "goal_id": goal_id, "observed_value": value}


# (code, sections, sections after the cutover's drop)
CASES = [
    (
        "worker_research_disposition_unexpected:lead-gone",
        {"worker_research_dispositions": [
            disposition("lead-kept"), disposition("lead-gone"),
        ]},
        {"worker_research_dispositions": [disposition("lead-kept")]},
    ),
    (
        "worker_research_disposition_duplicate:lead-twice",
        {"worker_research_dispositions": [
            disposition("lead-twice"),
            disposition("lead-kept"),
            disposition("lead-twice", "used_as_lead"),
        ]},
        {"worker_research_dispositions": [disposition("lead-kept")]},
    ),
    (
        "worker_research_record_authority_forbidden:"
        "/findings/0/evidence_refs/1",
        {"findings": [{"id": "f1", "evidence_refs": ["stage:a", "lead-x"]}]},
        {"findings": [{"id": "f1", "evidence_refs": ["stage:a"]}]},
    ),
    (
        "goal_progress_invalid:multiple_progress:g1",
        {"goal_observations": [
            goal_row("progress", "g1"),
            goal_row("progress", "g2"),
            goal_row("progress", "g1", 2.0),
        ]},
        {"goal_observations": [goal_row("progress", "g2")]},
    ),
    (
        "goal_close_invalid:multiple_closes:g1",
        {"goal_observations": [
            goal_row("close", "g1"), goal_row("close", "g1", 2.0),
        ]},
        {"goal_observations": []},
    ),
    (
        "goal_close_invalid:multiple_updates:g1",
        {"goal_observations": [
            goal_row("progress", "g1"), goal_row("close", "g1"),
        ]},
        {"goal_observations": [goal_row("progress", "g1")]},
    ),
    (
        "opportunity_updates_must_be_a_list",
        {"opportunity_updates": {"event_id": "e1"}},
        {},
    ),
    (
        "opportunity_updates_require_schema_v3",
        {"opportunity_updates": [{"event_id": "e1"}]},
        {},
    ),
]


class IdKeyedQuarantineTests(unittest.TestCase):
    def test_each_code_drops_its_row_after_the_cutover(self):
        for code, sections, expected in CASES:
            with self.subTest(code=code):
                cleaned, actions = quarantine_quality_errors(
                    at(AFTER, **sections), [code],
                )
                self.assertEqual(cleaned, at(AFTER, **expected))
                self.assertTrue(actions[0]["action"].startswith("dropped:"))

    def test_each_code_keeps_its_row_before_the_cutover(self):
        for code, sections, _expected in CASES:
            with self.subTest(code=code):
                cleaned, actions = quarantine_quality_errors(
                    at(BEFORE, **sections), [code],
                )
                self.assertEqual(cleaned, at(BEFORE, **sections))
                self.assertEqual(actions[0]["action"], "warned_only")

    def test_index_forms_keep_their_index_handler_after_the_cutover(self):
        rows = [goal_row("progress", "g1"), goal_row("close", "g2")]
        for code, kept in (
            ("goal_progress_invalid:0:goal_id_missing", [rows[1]]),
            ("goal_close_invalid:1:analysis_missing", [rows[0]]),
        ):
            with self.subTest(code=code):
                cleaned, _ = quarantine_quality_errors(
                    at(AFTER, goal_observations=rows), [code],
                )
                self.assertEqual(cleaned["goal_observations"], kept)

    def test_authority_in_a_strict_section_is_never_dropped(self):
        data = at(AFTER, decision={"rests_on": ["lead-x"]})
        code = (
            "worker_research_record_authority_forbidden:/decision/rests_on/0"
        )
        cleaned, actions = quarantine_quality_errors(data, [code])
        self.assertEqual(cleaned, data)
        self.assertEqual(
            quarantine_target_not_found_notes(actions),
            ["quarantine_target_not_found:"
             "worker_research_record_authority_forbidden"],
        )

    def test_a_row_another_code_dropped_in_the_same_pass_counts_as_found(self):
        data = at(AFTER, worker_research_dispositions=[
            disposition("lead-kept"), {"worker_record_id": "lead-gone"},
        ])
        cleaned, actions = quarantine_quality_errors(data, [
            "worker_research_disposition_invalid:1:fields",
            "worker_research_disposition_unexpected:lead-gone",
        ])
        self.assertEqual(
            cleaned["worker_research_dispositions"], [disposition("lead-kept")],
        )
        self.assertEqual(
            [row["action"] for row in actions],
            ["dropped:worker_research_dispositions[1]"] * 2,
        )
        self.assertEqual(quarantine_target_not_found_notes(actions), [])

    def test_replaying_recorded_errors_on_cleaned_data_drops_nothing(self):
        for code, sections, expected in CASES:
            with self.subTest(code=code):
                cleaned, _ = quarantine_quality_errors(
                    at(AFTER, **sections), [code],
                )
                again, _ = quarantine_quality_errors(cleaned, [code])
                self.assertEqual(again, at(AFTER, **expected))


class NotFoundNoteTests(unittest.TestCase):
    def test_only_locating_handlers_that_dropped_nothing_are_noted(self):
        rows = [
            {"error": "worker_research_disposition_unexpected:lead-gone",
             "code": "worker_research_disposition_unexpected",
             "action": "warned_only"},
            {"error": "goal_invalidation_after_deadline:0:g1",
             "code": "goal_invalidation_after_deadline",
             "action": "warned_only"},
            {"error": "worker_research_disposition_missing:lead-new",
             "code": "worker_research_disposition_missing",
             "action": "warned_only"},
            {"error": "goal_mode_invalid:0:unknown",
             "code": "goal_mode_invalid",
             "action": "dropped:goal_observations[0]"},
        ]
        self.assertEqual(quarantine_target_not_found_notes(rows), [
            "quarantine_target_not_found:"
            "worker_research_disposition_unexpected",
        ])

    def test_feedback_reports_the_note_from_the_latest_receipt(self):
        def receipt(quarantine):
            return {
                "record_id": "cycle-receipt:cycle-a",
                "record_type": "cycle_receipt",
                "payload": {
                    "cycle_id": "cycle-a",
                    "status": "completed",
                    "admission_quarantine": quarantine,
                },
            }

        noted = admission_feedback([receipt([{
            "error": "worker_research_disposition_unexpected:lead-gone",
            "code": "worker_research_disposition_unexpected",
            "action": "warned_only",
        }])])
        self.assertEqual(noted["quarantine_notes"], [
            "quarantine_target_not_found:"
            "worker_research_disposition_unexpected",
        ])
        self.assertNotIn(
            "quarantine_notes", admission_feedback([receipt([])]),
        )


class IncidentShapeTests(unittest.TestCase):
    """etfreview3 (2026-10-28): the host disposed a worker record the
    research inbox had rolled off; the bound projection no longer held it."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="quarantine-target-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.journal = AuditJournal(self.root / "audit" / "projection.jsonl")
        summary = {
            "items": [{
                "record_id": "lead-kept",
                "worker_id": "worker-a",
                "lead_priority": "normal",
                "status": "completed",
                "observed_at": "2026-09-20T11:00:00Z",
                "target": {"question_id": "q1", "question": "Q?"},
                "result": {"summary": "A lead."},
            }],
            "adoption_required_record_ids": ["lead-kept"],
        }
        summary["projection_id"] = worker_projection_id(summary)
        persist_worker_projection(summary, self.journal)
        self.projection_id = summary["projection_id"]

    def data(self, as_of):
        return {
            **cycle_data([disposition("lead-kept"), disposition("lead-gone")]),
            "snapshot": {"as_of": as_of},
            "worker_research_projection_id": self.projection_id,
        }

    def admit(self, data):
        records = self.journal.read()

        def validate(candidate):
            return validate_worker_research_dispositions(
                candidate.get("worker_research_dispositions"),
                data=candidate, profile_root=self.root, records=records,
            )

        return admit_with_quarantine(data, data, validate=validate)

    def test_admission_drops_the_rolled_off_disposition_after_the_cutover(self):
        result = self.admit(self.data(AFTER))

        self.assertFalse(result.refused)
        self.assertIn(
            "worker_research_disposition_unexpected:lead-gone",
            result.quality_warnings,
        )
        for admitted in (result.data, result.persisted_data):
            self.assertEqual(
                [row["worker_record_id"]
                 for row in admitted["worker_research_dispositions"]],
                ["lead-kept"],
            )
        # Even without the journal (#671's guard) finalization no longer
        # waits for the dropped row.
        required = required_finalization_record_types(
            result.data, {"cycle_id": "cycle-x", "host_input_schema_version": 4},
        )
        self.assertNotIn(
            "worker-research-disposition:cycle-x:lead-gone", required,
        )
        self.assertEqual(
            quarantine_target_not_found_notes(result.quarantine_actions), [],
        )

    def test_admission_before_the_cutover_is_unchanged_and_noted(self):
        data = self.data(BEFORE)
        result = self.admit(data)

        self.assertFalse(result.refused)
        self.assertEqual(result.data, data)
        self.assertEqual(
            [row["action"] for row in result.quarantine_actions],
            ["warned_only"],
        )
        self.assertEqual(
            quarantine_target_not_found_notes(result.quarantine_actions),
            ["quarantine_target_not_found:"
             "worker_research_disposition_unexpected"],
        )


if __name__ == "__main__":
    unittest.main()
