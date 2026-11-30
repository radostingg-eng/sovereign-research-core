import copy
import unittest

from .decision_change_conditions import (
    decision_change_condition_feedback,
    validate_decision_change_conditions,
)
from .test_decision_repetition import finalized_decision_records
from .test_semantic_candidate import semantic_candidate


class DecisionChangeConditionValidationTests(unittest.TestCase):
    def _add_condition(self):
        data = semantic_candidate()
        data["decision"]["change_conditions"] = [{
            "id": "cond-1",
            "condition": "Fresh evidence invalidates the current thesis.",
            "observation_rule": "Re-read the cited evidence and compare the stated premise.",
            "evidence": ["finding:x"],
        }]
        return data

    def test_valid_conditions_pass(self):
        data = self._add_condition()
        self.assertEqual(
            validate_decision_change_conditions(data),
            [],
        )

    def test_missing_evidence_reference_fails_closed(self):
        data = self._add_condition()
        data["decision"]["change_conditions"][0]["evidence"] = ["finding:missing"]
        self.assertIn(
            "decision_change_condition_evidence_invalid:0:0",
            validate_decision_change_conditions(data),
        )

    def test_review_requires_prior_condition(self):
        data = self._add_condition()
        data["decision"]["change_condition_reviews"] = [{
            "condition_id": "cond-1",
            "status": "observed",
            "evidence": ["finding:x"],
            "rationale": "The condition was observed but the current decision remains unchanged.",
        }]
        records = finalized_decision_records("cycle-prior", "wait")
        errors = validate_decision_change_conditions(
            data,
            records=records,
        )
        self.assertIn(
            "decision_change_condition_review_unknown_condition:cond-1",
            errors,
        )

    def test_review_binds_to_prior_condition(self):
        prior = semantic_candidate()
        prior["cycle_id"] = "cycle-prior"
        prior["decision"]["change_conditions"] = [{
            "id": "cond-1",
            "condition": "Fresh evidence invalidates the current thesis.",
            "observation_rule": "Re-read the cited evidence and compare the stated premise.",
            "evidence": ["finding:x"],
        }]
        records = finalized_decision_records("cycle-prior", "wait")
        for record in records:
            if record["record_type"] == "cycle_finalization":
                record["payload"]["cycle_id"] = "cycle-prior"
        data = self._add_condition()
        data["cycle_id"] = "cycle-current"
        data["decision"]["change_condition_reviews"] = [{
            "condition_id": "cond-1",
            "status": "observed",
            "evidence": ["finding:x"],
            "rationale": "The condition was observed and the unchanged decision is addressed explicitly.",
        }]
        # Build a minimal durable prior receipt containing the condition.
        records.append({
            "record_type": "cycle_receipt",
            "created_at": "2026-09-17T16:05:00Z",
            "payload": {
                "cycle_id": "cycle-prior",
                "completed_at": "2026-09-17T16:05:00Z",
                "decision_status": "wait",
                "decision_change_conditions": copy.deepcopy(
                    prior["decision"]["change_conditions"]
                ),
            },
        })
        self.assertEqual(
            validate_decision_change_conditions(
                data,
                records=records,
            ),
            [],
        )

    def test_feedback_exposes_latest_conditions(self):
        records = finalized_decision_records("cycle-prior", "wait")
        records[0]["payload"]["decision_change_conditions"] = [{
            "id": "cond-1",
            "condition": "Something changes.",
            "observation_rule": "Observe it directly.",
            "evidence": ["finding:x"],
        }]
        result = decision_change_condition_feedback(
            records,
            current_cycle_id="cycle-current",
        )
        self.assertEqual(result["prior_cycle_id"], "cycle-prior")
        self.assertEqual(result["conditions"][0]["id"], "cond-1")


class ReceiptAgreesWithAdmissionTests(unittest.TestCase):
    """A shape admission accepts (dropping a malformed change condition with
    a warning) is never refused at the receipt (cycle-20261029T145500Z-
    rollcensus1, 2026-10-29)."""

    def test_run_one_journals_the_receipt_without_the_dropped_condition(self):
        import json
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from .audit_store import AuditJournal
        from .run_host_cycle import run_one
        from .test_research_allocation import valid_input

        data = valid_input()
        row = {"id": "live-quote-check",
               "condition": "Refresh both leg quotes before transmission.",
               "evidence": ["stage:research_director"]}
        data["decision"]["change_conditions"] = [row]
        # The semantic builder mirrors the decision into its stage output.
        stage = next(stage for stage in data["cognitive_stages"]
                     if stage["stage_id"] == "decision")
        stage["output"]["change_conditions"] = [dict(row)]
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "cycle-condition.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            journal = AuditJournal(Path(temp) / "journal.jsonl")
            with patch("runtime.run_host_cycle.load_journal_records",
                       side_effect=lambda: journal.read()):
                receipt = run_one(path, journal)
        self.assertEqual(receipt["status"], "completed")
        self.assertNotIn("decision_change_conditions", receipt)
        self.assertIn("decision_change_condition_fields:0",
                      receipt["admission_warnings"])

    def test_the_receipt_refusal_explains_itself(self):
        from .host_feedback import parse_reason

        [entry] = parse_reason("ValueError: invalid_cycle_receipt:"
                               "invalid_decision_change_condition_fields:0")
        self.assertEqual((entry["code"], entry["detail"]), (
            "invalid_cycle_receipt",
            "invalid_decision_change_condition_fields:0"))
        self.assertIn("Mac defect", entry["means"])
        self.assertIn("observation_rule", entry["fix"])


if __name__ == "__main__":
    unittest.main()
