"""Protocol v2 slice 5: learning dispositions only for rows with an artifact.

docs/PROTOCOL_V2.md. After LEARNING_DISPOSITIONS_SPARSE_EFFECTIVE_AT a full
cycle may omit the learning rows whose disposition would be no_change. The
builder marks such an input ``learning_dispositions_shape: "sparse-v1"``,
persistence records each omitted stage as an exact implied no_change, and
finalization binds all three records. A row that carries an artifact is still
required and validated as before; pre-cutover cycles keep today's rules.
"""
import contextlib
import copy
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from .audit_store import AuditJournal
from .host_feedback import _retry_preservation_manifest, explain
from .learning_dispositions import (
    disposition_reconciliation_errors,
    learning_disposition_shape_errors,
    learning_disposition_summary,
    persist_learning_dispositions,
    validate_learning_dispositions,
)
from .learning_dispositions_cutover import (
    IMPLIED_NO_CHANGE_RATIONALE,
    LEARNING_DISPOSITIONS_SPARSE_EFFECTIVE_AT,
    PROTOCOL_V2_SLICE5_TEMPLATE_ENV,
    implied_learning_stages,
    implied_no_change_payload,
    learning_dispositions_template_sparse,
    sparse_learning_dispositions_allowed,
)
from .next_candidate_template import build_next_candidate_template
from .prompt_invariants import check_host_task, check_host_task_prompt
from .reliability import operational_reliability
from .run_host_cycle import run_one, verify_learning_disposition_shape
from .semantic_best_effort import build_semantic_candidate_best_effort
from .semantic_candidate import build_semantic_candidate, probe_semantic_candidate
from .staged_intake import process_staging
from . import test_semantic_candidate as fixtures

CUTOVER_PATCH = (
    "runtime.learning_dispositions_cutover."
    "LEARNING_DISPOSITIONS_SPARSE_EFFECTIVE_AT"
)
# Before every fixture's as_of (2026-09-16/17), so the slice 5 rules apply.
PAST = "2026-09-01T00:00:00Z"
FILENAME = "cycle-semantic.semantic.json"
ROOT = Path(__file__).resolve().parents[1]
STAGES = ("learning_audit", "meta_research", "self_improvement")
LESSON = {
    "lesson_id": "lesson-s5",
    "lesson": "Keep learning evidence identifiers closed.",
    "evidence": ["stage:learning_audit"],
    "falsified_if": "A free-text reference becomes verifiable.",
}
ARTIFACT_ROW = {
    "stage_id": "learning_audit",
    "disposition": "artifact",
    "rationale": "Recorded one lesson about closed evidence refs.",
    "evidence": ["stage:learning_audit"],
    "artifact_refs": ["lesson:lesson-s5"],
}


def sparse(value=None, *, rows=()):
    """The fixture candidate as a slice 5 host writes it."""
    value = copy.deepcopy(value or fixtures.semantic_candidate())
    value["learning_stage_dispositions"] = [copy.deepcopy(r) for r in rows]
    return value


def with_lesson(value):
    value = copy.deepcopy(value)
    value["lessons"] = [copy.deepcopy(LESSON)]
    return value


def build(value):
    return build_semantic_candidate_best_effort(value, filename=FILENAME)


def learning_errors(errors):
    return [e for e in errors if e.startswith("learning_")]


class CutoverGateTests(unittest.TestCase):
    def test_gate_is_strictly_after_the_effective_as_of(self):
        self.assertEqual(LEARNING_DISPOSITIONS_SPARSE_EFFECTIVE_AT, "2026-11-03T00:00:00Z")
        allowed = sparse_learning_dispositions_allowed
        self.assertFalse(allowed({"as_of": "2026-11-03T00:00:00Z"}))
        self.assertTrue(allowed({"as_of": "2026-11-03T00:00:01Z"}))
        self.assertFalse(allowed({
            "as_of": "2026-11-04T00:00:00Z",
            "snapshot": {"as_of": "2026-11-02T00:00:00Z"},
        }))
        for value in (None, "", "not a time", "2026-11-04T00:00:00"):
            self.assertFalse(allowed({"as_of": value}), value)
        with patch(CUTOVER_PATCH, PAST):
            self.assertTrue(allowed({"as_of": "2026-09-17T16:00:00Z"}))

    def test_template_switch_needs_operator_switch_and_cutover(self):
        after = datetime(2026, 11, 3, 1, tzinfo=timezone.utc)
        before = datetime(2026, 11, 2, 23, tzinfo=timezone.utc)
        on = {PROTOCOL_V2_SLICE5_TEMPLATE_ENV: "1"}
        self.assertTrue(learning_dispositions_template_sparse(after, environ=on))
        self.assertFalse(learning_dispositions_template_sparse(before, environ=on))
        self.assertFalse(learning_dispositions_template_sparse(after, environ={}))
        self.assertFalse(learning_dispositions_template_sparse(
            after, environ={PROTOCOL_V2_SLICE5_TEMPLATE_ENV: "0"},
        ))

    def test_committed_switch_is_off(self):
        data = json.loads((ROOT / "operator" / "protocol_switches.json").read_text())
        self.assertIs(data["switches"][PROTOCOL_V2_SLICE5_TEMPLATE_ENV], False)


class BuilderTests(unittest.TestCase):
    def test_before_the_cutover_omitted_rows_still_refuse(self):
        value = sparse()
        canonical = build(value).canonical
        self.assertNotIn("learning_dispositions_shape", canonical)
        self.assertEqual(
            learning_errors(validate_learning_dispositions(
                canonical["learning_stage_dispositions"], data=canonical, records=(),
            )),
            [f"learning_disposition_missing_stage:{stage}" for stage in STAGES],
        )
        self.assertEqual(
            sorted(issue.detail for issue in probe_semantic_candidate(value, filename=FILENAME)
                   if issue.code == "semantic_learning_disposition_missing"),
            sorted(STAGES),
        )
        del value["learning_stage_dispositions"]
        self.assertIn(
            "semantic_top_level_missing",
            [issue.code for issue in probe_semantic_candidate(value, filename=FILENAME)],
        )

    def test_full_rows_are_byte_identical_on_both_sides_of_the_cutover(self):
        value = fixtures.semantic_candidate()
        before = build(value).canonical_bytes
        with patch(CUTOVER_PATCH, PAST):
            after = build(value).canonical_bytes
        self.assertEqual(before, after)
        self.assertNotIn(b"learning_dispositions_shape", after)

    def test_omitted_rows_after_the_cutover_are_marked_sparse(self):
        for rows in ("delete", None, []):
            value = sparse()
            if rows == "delete":
                del value["learning_stage_dispositions"]
            else:
                value["learning_stage_dispositions"] = rows
            with self.subTest(rows=rows), patch(CUTOVER_PATCH, PAST):
                self.assertEqual(probe_semantic_candidate(value, filename=FILENAME), [])
                canonical = build_semantic_candidate(value, filename=FILENAME).canonical
                self.assertEqual(canonical["learning_stage_dispositions"], [])
                self.assertEqual(canonical["learning_dispositions_shape"], "sparse-v1")
                self.assertEqual(implied_learning_stages(canonical), list(STAGES))
                self.assertEqual(validate_learning_dispositions(
                    canonical["learning_stage_dispositions"], data=canonical, records=(),
                ), [])

    def test_a_host_written_marker_is_replaced_by_the_builders(self):
        value = fixtures.semantic_candidate()
        value["learning_dispositions_shape"] = "sparse-v1"
        with patch(CUTOVER_PATCH, PAST):
            self.assertNotIn(
                "learning_dispositions_shape", build(value).canonical,
            )
            value = sparse(value)
            value["learning_dispositions_shape"] = "other"
            self.assertEqual(
                build(value).canonical["learning_dispositions_shape"], "sparse-v1",
            )


class ValidationTests(unittest.TestCase):
    def canonical(self, value):
        with patch(CUTOVER_PATCH, PAST):
            return build(value).canonical

    def errors(self, canonical):
        with patch(CUTOVER_PATCH, PAST):
            return validate_learning_dispositions(
                canonical["learning_stage_dispositions"], data=canonical, records=(),
            )

    def test_missing_artifact_row_still_refuses(self):
        canonical = self.canonical(with_lesson(sparse()))
        self.assertEqual(
            self.errors(canonical),
            ["learning_disposition_artifact_row_missing:lesson:lesson-s5"],
        )
        # A no_change row cannot carry it either: the artifact needs its row.
        noted = self.canonical(with_lesson(sparse(
            rows=fixtures.semantic_candidate()["learning_stage_dispositions"][:1],
        )))
        self.assertIn(
            "learning_disposition_artifact_row_missing:lesson:lesson-s5",
            self.errors(noted),
        )
        # Before the cutover the same omission refuses as a missing stage.
        before = build(with_lesson(sparse())).canonical
        self.assertIn(
            "learning_disposition_missing_stage:learning_audit",
            validate_learning_dispositions([], data=before, records=()),
        )

    def test_an_artifact_row_is_validated_as_before(self):
        canonical = self.canonical(with_lesson(sparse(rows=[ARTIFACT_ROW])))
        self.assertEqual(self.errors(canonical), [])
        with patch(CUTOVER_PATCH, PAST):
            self.assertEqual(
                implied_learning_stages(canonical),
                ["meta_research", "self_improvement"],
            )
        broken = copy.deepcopy(canonical)
        broken["learning_stage_dispositions"][0]["artifact_refs"] = ["lesson:other"]
        self.assertEqual(self.errors(broken), [
            "learning_disposition_artifact_invalid:0:dangling_ref:lesson:other",
            "learning_disposition_artifact_row_missing:lesson:lesson-s5",
        ])
        mutation = copy.deepcopy(canonical)
        mutation["learning_stage_dispositions"][0]["evidence"] = ["free text"]
        self.assertIn(
            "learning_disposition_evidence_invalid:0:invalid_ref:0",
            self.errors(mutation),
        )

    def test_the_marker_is_exact(self):
        canonical = self.canonical(sparse())
        wrong = dict(canonical, learning_dispositions_shape="sparse-v2")
        self.assertEqual(self.errors(wrong), [
            "learning_disposition_missing_stage:learning_audit",
            "learning_disposition_missing_stage:meta_research",
            "learning_disposition_missing_stage:self_improvement",
            "learning_disposition_shape_invalid:value",
        ])
        full = self.canonical(fixtures.semantic_candidate())
        full["learning_dispositions_shape"] = "sparse-v1"
        self.assertEqual(
            self.errors(full), ["learning_disposition_shape_invalid:no_omitted_stage"],
        )
        unmarked = dict(canonical)
        del unmarked["learning_dispositions_shape"]
        self.assertEqual(len(self.errors(unmarked)), 3)

    def test_a_marker_before_the_cutover_is_ignored(self):
        canonical = self.canonical(sparse())
        self.assertEqual(
            validate_learning_dispositions([], data=canonical, records=()),
            [f"learning_disposition_missing_stage:{stage}" for stage in STAGES],
        )
        full = build(fixtures.semantic_candidate()).canonical
        full["learning_dispositions_shape"] = "sparse-v1"
        self.assertEqual(validate_learning_dispositions(
            full["learning_stage_dispositions"], data=full, records=(),
        ), [])


class EndToEndTests(unittest.TestCase):
    """Real staging -> run_one -> finalization, then the record consumers."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="pv2-slice5-e2e-")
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
        (self.root / "audit").mkdir()
        self.journal = AuditJournal(self.root / "audit" / "host-cycle.jsonl")

    def stage(self, value):
        name = f"{value['cycle_id']}.semantic.json"
        (self.staging / name).write_text(
            json.dumps(value, indent=2) + "\n", encoding="utf-8",
        )
        return process_staging(self.staging, self.inputs, records=self.journal.read())

    def run_cycle(self, value):
        promoted, refused = self.stage(value)
        self.assertEqual(refused, [], refused and refused[0]["reason"])
        path = self.inputs / promoted[0]
        with patch("runtime.integrity.AUDIT_DIR", self.root / "audit"):
            receipt = run_one(path, self.journal, executor_origin="local_primary")
        return receipt, json.loads(path.read_text(encoding="utf-8"))

    def learning_records(self, cycle_id):
        return {
            r["payload"]["stage_id"]: r for r in self.journal.read()
            if r["record_type"] == "learning_disposition"
            and r["record_id"].startswith(f"learning-disposition:{cycle_id}:")
        }

    def test_sparse_cycle_persists_marked_records_bound_by_finalization(self):
        value = sparse()
        value["cycle_id"] = "cycle-pv2s5-e2e"
        with patch(CUTOVER_PATCH, PAST):
            receipt, canonical = self.run_cycle(value)
            records = self.journal.read()
            self.assertEqual(receipt["status"], "completed")
            self.assertEqual(
                [w for w in receipt.get("admission_warnings") or () if "learning" in w], [],
            )
            self.assertEqual(canonical["learning_dispositions_shape"], "sparse-v1")
            learning = self.learning_records("cycle-pv2s5-e2e")
            self.assertEqual(sorted(learning), sorted(STAGES))
            for stage_id, record in learning.items():
                self.assertEqual(record["payload"], implied_no_change_payload(
                    stage_id, host_input_schema_version=4, as_of="2026-09-17T16:00:00Z",
                ))
                self.assertEqual(record["caused_by"], ["cycle-receipt:cycle-pv2s5-e2e"])
            finalization = next(
                r for r in records if r["record_type"] == "cycle_finalization"
            )
            bound = {
                row["record_id"]: row["record_hash"]
                for row in finalization["payload"]["required_records"]
            }
            for record in learning.values():
                self.assertEqual(bound[record["record_id"]], record["record_hash"])
            receipt_record = next(
                r for r in records if r["record_type"] == "cycle_receipt"
            )
            self.assertEqual(disposition_reconciliation_errors(receipt_record, records), [])
            self.assertEqual(learning_disposition_shape_errors(
                canonical, records, cycle_id="cycle-pv2s5-e2e",
            ), [])
            verify_learning_disposition_shape(canonical, self.journal, receipt)
            score = operational_reliability(records, journal_path=self.journal.path)
            self.assertEqual(score["cognitive_qualification_streak"]["current"], 1)
            summary = learning_disposition_summary(records)
            self.assertEqual(
                [row.get("learning_dispositions_shape") for row in summary["recent"]],
                ["sparse-v1"] * 3,
            )
            # Replay is exact: persisting again appends nothing, and the
            # same records under an unmarked input are refused.
            count = len(self.journal.read())
            persist_learning_dispositions(canonical, self.journal, receipt)
            self.assertEqual(len(self.journal.read()), count)
            unmarked = dict(canonical, learning_stage_dispositions=(
                fixtures.semantic_candidate()["learning_stage_dispositions"]
            ))
            del unmarked["learning_dispositions_shape"]
            with self.assertRaisesRegex(ValueError, "learning_disposition_payload_mismatch"):
                persist_learning_dispositions(unmarked, self.journal, receipt)
        self.assertTrue(self.journal.validate()["valid"])

    def test_artifact_row_with_omitted_stages(self):
        value = with_lesson(sparse(rows=[ARTIFACT_ROW]))
        value["cycle_id"] = "cycle-pv2s5-art"
        with patch(CUTOVER_PATCH, PAST):
            receipt, canonical = self.run_cycle(value)
        self.assertEqual(receipt["status"], "completed")
        learning = self.learning_records("cycle-pv2s5-art")
        self.assertEqual(learning["learning_audit"]["payload"], {
            "host_input_schema_version": 4,
            "stage_id": "learning_audit",
            "disposition": "artifact",
            "rationale": ARTIFACT_ROW["rationale"],
            "evidence": ["stage:learning_audit"],
            "artifact_refs": ["lesson:lesson-s5"],
        })
        for stage_id in ("meta_research", "self_improvement"):
            self.assertEqual(
                learning[stage_id]["payload"]["rationale"], IMPLIED_NO_CHANGE_RATIONALE,
            )
        self.assertTrue(any(
            r["record_id"] == "lesson:lesson-s5" for r in self.journal.read()
        ))

    def test_blocked_learning_stages_still_finalize(self):
        # Parity 2026-10-27 (qxyzq4playbook1): a blocked learning_audit means
        # no meta_research/self_improvement stage records, so an implied row
        # must not cite stage:<id>; it carries no evidence at all.
        value = sparse()
        value["cycle_id"] = "cycle-pv2s5-blocked"
        for stage_id in STAGES:
            value["stage_outputs"][stage_id].update({
                "status": "blocked", "evidence_status": "unknown",
                "blockers": ["receipt verification blocked"],
            })
        with patch(CUTOVER_PATCH, PAST):
            receipt, _canonical = self.run_cycle(value)
        records = self.journal.read()
        self.assertEqual(receipt["status"], "blocked")
        self.assertNotIn(
            "cycle-stage:cycle-pv2s5-blocked:meta_research",
            {r["record_id"] for r in records},
        )
        self.assertEqual(
            [r["payload"]["evidence"] for r in self.learning_records(
                "cycle-pv2s5-blocked").values()],
            [[], [], []],
        )
        self.assertTrue(any(
            r["record_id"] == "cycle-finalization:cycle-pv2s5-blocked"
            for r in records
        ))

    def test_missing_artifact_row_refuses_the_cycle(self):
        value = with_lesson(sparse())
        value["cycle_id"] = "cycle-pv2s5-refused"
        with patch(CUTOVER_PATCH, PAST):
            promoted, refused = self.stage(value)
        self.assertEqual(promoted, [])
        self.assertIn(
            "learning_disposition_artifact_row_missing:lesson:lesson-s5",
            refused[0]["reason"],
        )

    def test_before_the_cutover_a_sparse_candidate_is_refused(self):
        value = sparse()
        value["cycle_id"] = "cycle-pv2s5-pre"
        promoted, refused = self.stage(value)
        self.assertEqual(promoted, [])
        self.assertIn("semantic_learning_disposition_missing", refused[0]["reason"])

    def test_tampered_implied_records_do_not_reconcile(self):
        value = sparse()
        value["cycle_id"] = "cycle-pv2s5-tamper"
        with patch(CUTOVER_PATCH, PAST):
            receipt, canonical = self.run_cycle(value)
        records = self.journal.read()
        receipt_record = next(r for r in records if r["record_type"] == "cycle_receipt")

        def tampered(stage_id, **changes):
            out = copy.deepcopy(records)
            for record in out:
                if record["record_id"].endswith(f":{stage_id}") and (
                    record["record_type"] == "learning_disposition"
                ):
                    record["payload"].update(changes)
            return out

        with patch(CUTOVER_PATCH, PAST):
            self.assertEqual(
                disposition_reconciliation_errors(
                    receipt_record, tampered("meta_research", rationale="Edited."),
                ),
                ["learning_disposition_implied_payload_mismatch:meta_research"],
            )
            self.assertEqual(
                learning_disposition_shape_errors(
                    canonical, tampered("meta_research", as_of="2026-09-18T00:00:00Z"),
                    cycle_id="cycle-pv2s5-tamper",
                ),
                ["learning_disposition_shape_mismatch:meta_research:not_implied"],
            )
            full = dict(canonical, learning_stage_dispositions=(
                fixtures.semantic_candidate()["learning_stage_dispositions"]
            ))
            del full["learning_dispositions_shape"]
            self.assertEqual(
                learning_disposition_shape_errors(
                    full, records, cycle_id="cycle-pv2s5-tamper",
                ),
                [f"learning_disposition_shape_mismatch:{stage}:implied_without_omission"
                 for stage in STAGES],
            )
        # Outside the patch the implied records predate the real cutover.
        self.assertEqual(
            disposition_reconciliation_errors(receipt_record, records),
            [f"learning_disposition_implied_before_cutover:{stage}" for stage in STAGES],
        )

        class Journal:
            def read(self):
                return tampered("self_improvement", evidence=["stage:decision"])

        with patch(CUTOVER_PATCH, PAST), self.assertRaisesRegex(
            ValueError,
            "cycle_finalization_learning_shape_invalid:"
            "learning_disposition_shape_mismatch:self_improvement:not_implied",
        ):
            verify_learning_disposition_shape(canonical, Journal(), receipt)


class FeedbackTests(unittest.TestCase):
    def test_guidance_names_the_cutover_and_covers_the_new_codes(self):
        for code in (
            "learning_dispositions_required",
            "learning_disposition_missing_stage:learning_audit",
        ):
            self.assertIn(LEARNING_DISPOSITIONS_SPARSE_EFFECTIVE_AT, explain(code)["fix"], code)
        for code in (
            "learning_disposition_artifact_row_missing:lesson:x",
            "learning_disposition_shape_invalid:value",
            "learning_disposition_implied_payload_mismatch:meta_research",
            "learning_disposition_implied_before_cutover:meta_research",
            "learning_disposition_shape_mismatch:meta_research:not_implied",
        ):
            self.assertNotEqual(explain(code)["means"], "Unrecognised refusal code.", code)

    def test_retry_manifest_keeps_only_artifact_rows_after_the_cutover(self):
        with tempfile.TemporaryDirectory(prefix="pv2-slice5-fb-") as name:
            staging = Path(name) / "host_staging"
            staging.mkdir()
            base = with_lesson(sparse(rows=[ARTIFACT_ROW]))
            (staging / "base.semantic.json").write_text(json.dumps(base))
            patch_base = {"path": "host_staging/base.semantic.json"}
            before = _retry_preservation_manifest(staging, patch_base)
            with patch(CUTOVER_PATCH, PAST):
                after = _retry_preservation_manifest(staging, patch_base)
        self.assertIn("learning_stage_dispositions", before["required_top_level_keys"])
        self.assertEqual(before["required_learning_disposition_stage_ids"], list(STAGES))
        self.assertNotIn("learning_stage_dispositions", after["required_top_level_keys"])
        self.assertEqual(after["required_learning_disposition_stage_ids"], ["learning_audit"])


class TemplateSwitchTests(unittest.TestCase):
    def test_default_template_still_asks_for_three_rows(self):
        template = build_next_candidate_template([])
        self.assertEqual(
            [row["stage_id"] for row in template["learning_stage_dispositions"]],
            list(STAGES),
        )
        self.assertNotIn("learning_stage_dispositions_legend", template)
        self.assertNotIn("only needed when they carry an artifact", template["instructions"])

    def test_switched_template_asks_only_for_artifact_rows(self):
        template = build_next_candidate_template([], learning_dispositions_sparse=True)
        self.assertEqual(template["learning_stage_dispositions"], [])
        self.assertEqual(
            template["learning_stage_dispositions_legend"]["disposition"], "artifact",
        )
        self.assertIn("only needed when they carry an artifact", template["instructions"])
        self.assertIn("omit no_change rows", template["instructions"])
        self.assertNotIn("no_change|", json.dumps(template))
        default = build_next_candidate_template([])
        self.assertEqual(
            {k: v for k, v in template.items()
             if k not in ("instructions", "learning_stage_dispositions",
                          "learning_stage_dispositions_legend")},
            {k: v for k, v in default.items()
             if k not in ("instructions", "learning_stage_dispositions")},
        )

    def test_feedback_writer_reads_the_committed_switch(self):
        from . import run_host_cycle

        def feedback(root, now):
            class Frozen(datetime):
                @classmethod
                def now(cls, tz=None):
                    return now if tz is None else now.astimezone(tz)

            inputs = root / "host_input"
            env = {
                key: value for key, value in os.environ.items()
                if key != PROTOCOL_V2_SLICE5_TEMPLATE_ENV
            }
            with patch.dict(os.environ, env, clear=True), patch.object(
                run_host_cycle, "datetime", Frozen,
            ), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(run_host_cycle.main([
                    "--input-dir", str(inputs),
                    "--journal", str(root / "audit" / "host-cycle.jsonl"),
                    "--refresh-feedback-only",
                ]), 0)
            return json.loads((inputs / "FEEDBACK.json").read_text())

        with tempfile.TemporaryDirectory(prefix="pv2-slice5-switch-") as name:
            root = Path(name)
            (root / "host_input").mkdir()
            (root / "audit").mkdir()
            (root / "operator").mkdir()
            (root / "operator" / "protocol_switches.json").write_text(json.dumps({
                "schema_version": 1,
                "switches": {PROTOCOL_V2_SLICE5_TEMPLATE_ENV: True},
            }))
            after = feedback(root, datetime(2026, 11, 3, 1, tzinfo=timezone.utc))
            before = feedback(root, datetime(2026, 11, 2, 23, tzinfo=timezone.utc))
        self.assertEqual(after["next_candidate_template"]["learning_stage_dispositions"], [])
        self.assertEqual(
            len(before["next_candidate_template"]["learning_stage_dispositions"]), 3,
        )


class PromptTests(unittest.TestCase):
    def test_host_task_states_the_sparse_rule(self):
        self.assertEqual(check_host_task_prompt(), [])

    def test_dropping_the_rule_is_reported(self):
        task = (ROOT / "prompts" / "host-task.md").read_text()
        cut = task.replace("dense until artifact-only", "")
        self.assertTrue([
            p for p in check_host_task(cut)
            if p.startswith("host_task_sparse_learning_dispositions:")
        ])


class PreflightMirrorTests(unittest.TestCase):
    def test_constant_mirrors_the_runtime(self):
        from host_tools import preflight

        self.assertEqual(
            preflight.LEARNING_DISPOSITIONS_SPARSE_EFFECTIVE_AT,
            LEARNING_DISPOSITIONS_SPARSE_EFFECTIVE_AT,
        )

    def test_preflight_accepts_an_absent_list_only_after_the_cutover(self):
        from host_tools import preflight

        def learning_problems(candidate):
            return [
                p for p in preflight.preflight(json.dumps(candidate))["problems"]
                if p["where"].startswith("/learning_stage_dispositions")
            ]

        value = sparse()
        del value["learning_stage_dispositions"]
        self.assertEqual(
            [p["code"] for p in learning_problems(value)], ["semantic_top_level_missing"],
        )
        value["as_of"] = "2026-11-03T00:00:01Z"
        self.assertEqual(learning_problems(value), [])
        value["learning_stage_dispositions"] = []
        self.assertEqual(learning_problems(value), [])


class CanaryTests(unittest.TestCase):
    """ops/protocol_canary.py slice 5 (synthetic journal, as in
    test_protocol_canary; the real records are covered end to end above)."""

    CYCLE = "cycle-20261103T010000Z-s5"
    AS_OF = "2026-11-03T01:00:00Z"

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="pv2-slice5-canary-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for name in ("host_input", "audit", "operator"):
            (self.root / name).mkdir()
        (self.root / "operator" / "protocol_switches.json").write_text(json.dumps({
            "schema_version": 1,
            "switches": {PROTOCOL_V2_SLICE5_TEMPLATE_ENV: True},
        }))
        (self.root / "host_input" / "FEEDBACK.json").write_text(json.dumps({
            "generated_at": "2026-11-03T05:00:00Z",
            "next_candidate_template": build_next_candidate_template(
                [], learning_dispositions_sparse=True,
            ),
        }))

    def source(self, rows=(), *, marker=True):
        value = {
            "cycle_id": self.CYCLE, "as_of": self.AS_OF,
            "learning_stage_dispositions": list(rows),
        }
        if marker:
            value["learning_dispositions_shape"] = "sparse-v1"
        (self.root / "host_input" / f"{self.CYCLE}.json").write_text(json.dumps(value))

    def records(self, *, warnings=(), payloads=None):
        payloads = payloads or {
            stage: implied_no_change_payload(
                stage, host_input_schema_version=4, as_of=self.AS_OF,
            )
            for stage in STAGES
        }
        learning = [
            {"record_type": "learning_disposition",
             "record_id": f"learning-disposition:{self.CYCLE}:{stage}",
             "record_hash": f"hash-{stage}",
             "created_at": "2026-11-03T01:20:01+00:00",
             "payload": payloads[stage]}
            for stage in STAGES
        ]
        return [
            {"record_type": "cycle_receipt",
             "record_id": f"cycle-receipt:{self.CYCLE}",
             "created_at": "2026-11-03T01:20:00+00:00",
             "payload": {
                 "cycle_id": self.CYCLE, "mode": "production-host-full-cycle",
                 "admission_warnings": list(warnings),
                 "evidence_completeness": "complete", "evidence_advisories": [],
                 "host": {"input": f"{self.CYCLE}.json"},
             }},
            *learning,
            {"record_type": "cycle_finalization",
             "record_id": f"cycle-finalization:{self.CYCLE}",
             "created_at": "2026-11-03T01:20:02+00:00",
             "payload": {"cycle_id": self.CYCLE, "required_records": [
                 {"record_id": r["record_id"], "record_type": r["record_type"],
                  "record_hash": r["record_hash"]}
                 for r in learning
             ]}},
        ]

    def journal(self, records):
        (self.root / "audit" / "host-cycle.jsonl").write_text(
            "".join(json.dumps(record) + "\n" for record in records)
        )

    def check(self):
        from ops.protocol_canary import check

        result = check(
            self.root, slices=(5,), environ={},
            now=datetime(2026, 11, 3, 6, tzinfo=timezone.utc),
        )
        return result["slices"][0], result["exit_code"]

    def test_canary_passes_with_marker_and_verified_finalization(self):
        self.source()
        self.journal(self.records())
        report, code = self.check()
        self.assertEqual(report["verdict"], "canary_passed", report)
        self.assertEqual(report["canary"]["implied_stages"], list(STAGES))
        self.assertTrue(report["canary"]["finalization_verified"])
        self.assertEqual(report["canary"]["no_change_rows_sent"], 0)
        self.assertEqual(code, 0)

    def test_no_change_rows_a_host_still_sends_are_informational(self):
        rows = fixtures.semantic_candidate()["learning_stage_dispositions"]
        self.source(rows, marker=False)
        self.journal(self.records(payloads={
            row["stage_id"]: {"host_input_schema_version": 4, **row, "artifact_refs": []}
            for row in rows
        }))
        report, _ = self.check()
        self.assertEqual(report["verdict"], "canary_passed", report)
        self.assertEqual(report["canary"]["implied_stages"], [])
        self.assertEqual(report["canary"]["no_change_rows_sent"], 3)

    def test_canary_fails_on_warning_missing_marker_or_unbound_record(self):
        self.source()
        records = self.records(warnings=[
            "semantic_best_effort_dropped:x|/learning_stage_dispositions/0",
        ])
        for record in records:
            if record["record_id"].endswith(":meta_research"):
                record["payload"].pop("learning_dispositions_shape")
            if record["record_id"].endswith(":self_improvement"):
                record["record_hash"] = "changed"
        self.journal(records)
        report, code = self.check()
        self.assertEqual(
            report["verdict"],
            "canary_failed:learning_warning:semantic_best_effort_dropped,"
            "marker_missing:meta_research,"
            "finalization_learning_hash_mismatch:self_improvement",
        )
        self.assertFalse(report["canary"]["finalization_verified"])
        self.assertEqual(code, 1)
        self.journal(self.records()[:-1])
        report, _ = self.check()
        self.assertEqual(report["verdict"], "canary_failed:finalization_missing")

    def test_template_shape_detector(self):
        from ops.protocol_canary import template_shape

        self.assertEqual(template_shape(5, build_next_candidate_template([])), "old")
        self.assertEqual(template_shape(5, build_next_candidate_template(
            [], learning_dispositions_sparse=True,
        )), "new")


class ParityStripTests(unittest.TestCase):
    def test_strip_removes_only_no_change_rows(self):
        from ops.protocol_v2_parity import strip_no_change

        value = with_lesson(fixtures.semantic_candidate())
        value["learning_stage_dispositions"][0] = copy.deepcopy(ARTIFACT_ROW)
        stripped, reason = strip_no_change(value)
        self.assertEqual(reason, "")
        self.assertEqual(stripped["learning_stage_dispositions"], [ARTIFACT_ROW])
        self.assertEqual(
            {k: v for k, v in stripped.items() if k != "learning_stage_dispositions"},
            {k: v for k, v in value.items() if k != "learning_stage_dispositions"},
        )
        self.assertEqual(strip_no_change(dict(value, host_work={}))[1], "focused")
        self.assertEqual(strip_no_change(sparse(rows=[ARTIFACT_ROW]))[1], "no_no_change_rows")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
