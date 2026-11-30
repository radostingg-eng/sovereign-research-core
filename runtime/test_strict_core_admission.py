"""Strict-core admission (operator decision 2026-10-14).

Only account evidence, schedule context, the decision status and
file/journal integrity may refuse a cycle. Malformed research bookkeeping is
dropped or defaulted, named in a warning, and the cycle still executes,
persists and finalizes. These tests run the real staging -> run_one path.
"""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from .accepted_inputs import finalized_cycle_ids
from .audit_store import AuditJournal
from .run_host_cycle import run_one
from .semantic_best_effort import (
    build_semantic_candidate_best_effort,
    semantic_issue_is_strict,
)
from .semantic_candidate import SemanticIssue
from .staged_intake import process_staging
from . import test_semantic_candidate as fixtures


class StrictCoreAdmissionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="strict-core-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.inputs = self.root / "host_input"
        self.staging = self.root / "host_staging"
        self.inputs.mkdir()
        self.staging.mkdir()
        (self.inputs / ".promotion_policy.json").write_text(
            json.dumps({"schema_version": 1, "legacy_files": []}),
            encoding="utf-8",
        )
        self.journal = AuditJournal(self.root / "audit" / "host-cycle.jsonl")

    def stage(self, value, name="cycle-strict-core.semantic.json"):
        (self.staging / name).write_text(
            json.dumps(value, indent=2) + "\n", encoding="utf-8",
        )
        return process_staging(
            self.staging, self.inputs, records=self.journal.read(),
        )

    def execute(self, promoted):
        with patch("runtime.integrity.AUDIT_DIR", self.root / "audit"):
            return run_one(
                self.inputs / promoted,
                self.journal,
                executor_origin="local_primary",
            )

    def assert_accepted_with_warnings(self, value, expected_pointers):
        promoted, refused = self.stage(value)
        self.assertEqual(refused, [], refused and refused[0]["reason"])
        self.assertEqual(len(promoted), 1)
        receipt = self.execute(promoted[0])
        self.assertEqual(receipt["status"], "completed")
        self.assertEqual(receipt["evidence_completeness"], "complete")
        self.assertIn(value["cycle_id"], finalized_cycle_ids(self.journal.read()))
        self.assertTrue(self.journal.validate()["valid"])
        warnings = receipt["admission_warnings"]
        for pointer in expected_pointers:
            self.assertTrue(
                any(
                    warning.startswith("semantic_best_effort_dropped:")
                    and f"|{pointer}" in warning
                    for warning in warnings
                ),
                f"{pointer} not named in {warnings}",
            )
        return receipt

    def source(self):
        value = fixtures.semantic_candidate()
        value["cycle_id"] = "cycle-strict-core"
        return value

    # -- best-effort: accepted with warnings ---------------------------------

    def test_malformed_research_tool_call_is_dropped(self):
        value = self.source()
        value["research"][0]["tool_calls"].append({
            "tool_call_id": "research-bad",
            "tool": "web.search",
        })
        receipt = self.assert_accepted_with_warnings(
            value, ["/research/0/tool_calls/1"],
        )
        self.assertTrue(any(
            row["action"] == "dropped:research[0].tool_calls[1]"
            for row in receipt["admission_quarantine"]
        ))

    def test_malformed_scout_tool_call_is_dropped(self):
        value = self.source()
        value["market_scout_report"]["tool_calls"].append({
            "tool_call_id": "scout-bad",
            "capture_origin": "not_an_origin",
        })
        self.assert_accepted_with_warnings(
            value, ["/market_scout_report/tool_calls/1"],
        )

    def test_unusable_stage_evidence_status_defaults_to_unknown(self):
        value = self.source()
        value["stage_outputs"]["adversarial"]["evidence_status"] = {
            "label": "complete",
        }
        self.assert_accepted_with_warnings(
            value, ["/stage_outputs/adversarial/evidence_status"],
        )
        stage = next(
            record["payload"]["output"]
            for record in self.journal.read()
            if record.get("record_type") == "cycle_stage"
            and record["payload"].get("agent_id") == "adversarial"
        )
        self.assertEqual(stage["evidence_status"], "unknown")

    def test_malformed_opportunity_update_is_quarantined(self):
        value = self.source()
        value["opportunity_updates"] = [{"opportunity_id": "op-broken"}]
        receipt = self.assert_accepted_with_warnings(value, [])
        self.assertTrue(any(
            warning.startswith("opportunity_")
            for warning in receipt["admission_warnings"]
        ), receipt["admission_warnings"])
        self.assertIn(
            "dropped:opportunity_updates[0]",
            {row["action"] for row in receipt["admission_quarantine"]},
        )

    def test_malformed_market_sessions_evidence_row_is_dropped(self):
        value = self.source()
        row = next(
            row for row in value["evidence_calls"]
            if row["producer"] == "market_sessions"
        )
        index = value["evidence_calls"].index(row)
        del row["call"]["observed_at"]
        self.assert_accepted_with_warnings(
            value, [f"/evidence_calls/{index}"],
        )

    # -- strict core: still refused -------------------------------------------

    def assert_refused(self, value, fragment):
        promoted, refused = self.stage(value)
        self.assertEqual(promoted, [])
        self.assertEqual(len(refused), 1)
        self.assertIn(fragment, refused[0]["reason"])

    def test_attestation_forbidden_key_refuses(self):
        value = fixtures.attested_semantic_candidate()
        value["cycle_id"] = "cycle-strict-core"
        for row in value["evidence_calls"]:
            if row["producer"] == "portfolio":
                row["call"]["result"]["market_value"] = 1000.0
        self.assert_refused(value, "account_attestation_invalid:portfolio")

    def test_missing_account_orders_producer_refuses(self):
        value = self.source()
        value["evidence_calls"] = [
            row for row in value["evidence_calls"]
            if row["producer"] != "account_orders"
        ]
        self.assert_refused(value, "evidence_producer_missing:account_orders")

    def test_invalid_schedule_context_refuses(self):
        runs = self.root / "runs"
        runs.mkdir()
        (runs / "SCHEDULE.json").write_text(json.dumps({
            "schema_version": 1,
            "enabled": True,
            "task_id": "Sovereign Research IBKR hourly v2",
            "task_name": "Sovereign Research IBKR hourly v2",
            "timezone": "Europe/Prague",
            "cadence_minutes": 60,
            "anchor_at": "2026-09-01T00:57:00Z",
            "reliability_gate_activation_at": "2026-09-23T14:57:00Z",
            "grace_minutes": 15,
            "source_max_age_minutes": 30,
            "accounting_window_hours": 48,
            "min_workflow_version": 2,
            "effective_core_commit": "a" * 40,
            "effective_prompt_sha256": "b" * 64,
            "effective_host_input_schema_version": 1,
        }), encoding="utf-8")
        value = self.source()
        value["schedule_context"] = {"task_id": "someone else"}
        self.assert_refused(value, "schedule_context_")

    def test_missing_decision_status_refuses(self):
        value = self.source()
        del value["decision"]["status"]
        self.assert_refused(value, "missing_decision")

    def test_raw_portfolio_mixed_with_attestation_refuses(self):
        value = fixtures.attested_semantic_candidate()
        value["cycle_id"] = "cycle-strict-core"
        raw = next(
            row for row in fixtures.semantic_candidate()["evidence_calls"]
            if row["producer"] == "portfolio"
        )
        value["evidence_calls"].append(deepcopy(raw))
        promoted, refused = self.stage(value)
        self.assertEqual(promoted, [])
        self.assertTrue(
            "mixed_origin" in refused[0]["reason"]
            or "attestation" in refused[0]["reason"],
            refused[0]["reason"],
        )

    def test_unredacted_credential_in_research_call_refuses(self):
        value = self.source()
        value["research"][0]["tool_calls"][0]["arguments"] = {
            "api_key": "sk-abcdefghijklmnop",
        }
        value["research"][0]["tool_calls"][0][
            "capture_origin"
        ] = "direct_connector_response"
        value["research"][0]["tool_calls"][0]["result"] = {"ok": True}
        promoted, refused = self.stage(value)
        self.assertEqual(promoted, [])
        self.assertIn("credential", refused[0]["reason"])


class SemanticIssueSplitTests(unittest.TestCase):
    def test_account_evidence_rows_are_strict_market_rows_are_not(self):
        value = fixtures.semantic_candidate()
        producers = [row["producer"] for row in value["evidence_calls"]]
        for index, producer in enumerate(producers):
            issue = SemanticIssue(
                "semantic_tool_call_missing",
                f"/evidence_calls/{index}/call/result",
                "result",
            )
            with self.subTest(producer=producer):
                self.assertEqual(
                    semantic_issue_is_strict(issue, value),
                    producer != "market_sessions",
                )

    def test_unfixable_best_effort_issue_still_refuses_with_its_code(self):
        value = fixtures.semantic_candidate()
        # The only selected specialist cannot be deselected (the builder
        # needs one), so its missing output keeps refusing.
        selected = next(
            row["candidate_id"]
            for row in value["research_agenda"]["candidates"]
            if row.get("selected") is True
        )
        del value["stage_outputs"][selected]
        with self.assertRaises(Exception) as raised:
            build_semantic_candidate_best_effort(
                value, filename="cycle-x.semantic.json",
            )
        self.assertIn("semantic_stage_output_missing", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
