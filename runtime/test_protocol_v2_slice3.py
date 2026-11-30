"""Protocol v2 slice 3: compact stage status instead of full stage_outputs.

docs/PROTOCOL_V2.md. After COMPACT_STAGE_STATUS_EFFECTIVE_AT a full cycle may
send one stage_status row per required stage. The builder expands it into
the canonical stage fields without inventing content, validators accept the
explicit not_provided markers only for compact-v1, the host alone marks a
stage completed, and pre-cutover cycles keep today's rules.
"""
from datetime import datetime, timezone
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from .audit_store import AuditJournal
from .compact_stage_status import (
    COMPACT_STAGE_SHAPE,
    PROTOCOL_V2_SLICE3_TEMPLATE_ENV,
    compact_stage_status_allowed,
    compact_stage_template_enabled,
    expand_compact_stage,
    uses_compact_stage_status,
)
from .decision_cards import build_decision_cards
from .delivery_acceptance import _is_full_cycle_receipt
from .host_feedback import _retry_preservation_manifest, explain
from .next_candidate_template import build_next_candidate_template
from .research_value import research_value_census
from .run_host_cycle import run_one, validate_full_cycle_stages
from .semantic_best_effort import build_semantic_candidate_best_effort
from .semantic_candidate import (
    CORE_STAGE_GRAPH,
    CORE_STAGE_IDS,
    SemanticCandidateError,
    build_semantic_candidate,
)
from .staged_intake import process_staging
from . import test_semantic_candidate as fixtures

CUTOVER_PATCH = (
    "runtime.compact_stage_status.COMPACT_STAGE_STATUS_EFFECTIVE_AT"
)
AGENDA_CUTOVER_PATCH = (
    "runtime.research_agenda_cutover.RESEARCH_AGENDA_OPTIONAL_EFFECTIVE_AT"
)
# Before every fixture's as_of (2026-09-16/17), so the slice 3 rules apply.
PAST = "2026-09-01T00:00:00Z"
FILENAME = "cycle-semantic.semantic.json"


def compact_source(value=None, *, evidence=None):
    """The fixture candidate with its stage_outputs rewritten as compact
    stage_status rows (status, blockers and confidence copied, the first
    observation as the summary)."""
    value = copy.deepcopy(value or fixtures.semantic_candidate())
    outputs = value.pop("stage_outputs")
    value["stage_status"] = [
        {
            "stage_id": stage_id,
            "status": output["status"],
            "summary": f"{stage_id} summary line",
            "evidence": list(evidence or ["finding:x"]),
            "blockers": list(output.get("blockers") or ()),
            "confidence": output.get("confidence"),
        }
        for stage_id, output in outputs.items()
    ]
    return value


def row(value, stage_id):
    return next(r for r in value["stage_status"] if r["stage_id"] == stage_id)


def stage(canonical, stage_id):
    return next(
        r for r in canonical["cognitive_stages"] if r["stage_id"] == stage_id
    )


def build(value, **kwargs):
    return build_semantic_candidate_best_effort(value, filename=FILENAME, **kwargs)


class CutoverGateTests(unittest.TestCase):
    def test_gate_is_strictly_after_the_effective_as_of(self):
        self.assertFalse(compact_stage_status_allowed({"as_of": "2026-10-31T00:00:00Z"}))
        self.assertTrue(compact_stage_status_allowed({"as_of": "2026-10-31T00:00:01Z"}))
        self.assertFalse(compact_stage_status_allowed({
            "as_of": "2026-11-02T00:00:00Z",
            "snapshot": {"as_of": "2026-10-30T00:00:00Z"},
        }))
        for value in (None, "", "not a time", "2026-11-01T00:00:00"):
            self.assertFalse(compact_stage_status_allowed({"as_of": value}), value)
        with patch(CUTOVER_PATCH, PAST):
            self.assertTrue(compact_stage_status_allowed({"as_of": "2026-09-16T14:00:00Z"}))

    def test_template_switch_needs_operator_switch_and_cutover(self):
        after = datetime(2026, 10, 31, 1, tzinfo=timezone.utc)
        before = datetime(2026, 10, 30, 23, tzinfo=timezone.utc)
        on = {PROTOCOL_V2_SLICE3_TEMPLATE_ENV: "1"}
        self.assertTrue(compact_stage_template_enabled(after, environ=on))
        self.assertFalse(compact_stage_template_enabled(before, environ=on))
        self.assertFalse(compact_stage_template_enabled(after, environ={}))
        self.assertFalse(compact_stage_template_enabled(
            after, environ={PROTOCOL_V2_SLICE3_TEMPLATE_ENV: "0"},
        ))

    def test_full_stage_outputs_win_when_both_are_sent(self):
        value = compact_source()
        self.assertFalse(uses_compact_stage_status(value))
        with patch(CUTOVER_PATCH, PAST):
            self.assertTrue(uses_compact_stage_status(value))
            value["stage_outputs"] = fixtures.semantic_candidate()["stage_outputs"]
            self.assertFalse(uses_compact_stage_status(value))
            built = build(value)
        self.assertIn(
            "stage_status_ignored:full_stage_outputs_present",
            built.admission_warnings,
        )
        self.assertNotIn(
            "stage_output_shape", stage(built.canonical, "portfolio")["output"],
        )


class ExpansionTests(unittest.TestCase):
    def test_a_complete_row_expands_without_invented_content(self):
        expanded = expand_compact_stage({
            "stage_id": "adversarial",
            "status": "completed",
            "summary": "  The thesis survives the strongest counterargument. ",
            "evidence": ["finding:x", "stage:counterfactual"],
            "blockers": [],
            "confidence": 0.7,
        })
        self.assertEqual(expanded, {
            "status": "completed",
            "tools_used": [],
            "stage_output_shape": COMPACT_STAGE_SHAPE,
            "observations": ["The thesis survives the strongest counterargument."],
            "evidence": ["finding:x", "stage:counterfactual"],
            "evidence_status": "not_provided",
            "blockers": [],
            "confidence": 0.7,
            "next_actions": [],
            "not_provided": ["evidence_status", "next_actions", "tools_used"],
        })

    def test_omitted_fields_become_explicit_markers(self):
        expanded = expand_compact_stage({
            "stage_id": "counterfactual", "status": "skipped_with_reason",
        })
        self.assertEqual(expanded["status"], "skipped")
        self.assertEqual(expanded["observations"], [])
        self.assertIsNone(expanded["confidence"])
        self.assertEqual(expanded["not_provided"], [
            "blockers", "confidence", "evidence", "evidence_status",
            "next_actions", "observations", "tools_used",
        ])

    def test_builder_carries_only_the_hosts_row_into_each_stage(self):
        value = compact_source()
        row(value, "counterfactual")["status"] = "blocked"
        row(value, "counterfactual")["blockers"] = ["No comparable period."]
        for later in ("adversarial", "governance_review", "decision",
                      "learning_audit", "meta_research", "self_improvement"):
            row(value, later)["status"] = "skipped"
        with patch(CUTOVER_PATCH, PAST):
            built = build(value)
        canonical = built.canonical
        self.assertNotIn("stage_status", canonical)
        self.assertEqual(
            [r["stage_id"] for r in canonical["cognitive_stages"]][:4],
            [stage_id for stage_id, _p, _d in CORE_STAGE_GRAPH][:4],
        )
        for source_row in value["stage_status"]:
            if source_row["stage_id"] not in {
                r["stage_id"] for r in canonical["cognitive_stages"]
            }:
                continue
            got = stage(canonical, source_row["stage_id"])
            self.assertEqual(got["status"], source_row["status"])
            self.assertEqual(got["tools_used"], [])
            output = got["output"]
            self.assertEqual(output["stage_output_shape"], COMPACT_STAGE_SHAPE)
            self.assertEqual(output["observations"], [source_row["summary"]])
            self.assertEqual(output["evidence"], source_row["evidence"])
            self.assertEqual(output["blockers"], source_row["blockers"])
            self.assertEqual(output["confidence"], source_row["confidence"])
            self.assertEqual(output["evidence_status"], "not_provided")
            self.assertEqual(output["next_actions"], [])
        # Only the runtime's own fields join the host's line: the scout
        # report, the agenda and the decision fields, as for full outputs.
        self.assertIn("market_scout_report", stage(canonical, "market_scout")["output"])
        self.assertEqual(
            stage(canonical, "decision")["output"]["rationale"],
            canonical["decision"]["rationale"],
        )
        self.assertEqual(
            built.pointer_map["/cognitive_stages/0"], "/stage_status/0",
        )

    def test_omitted_fields_warn_and_extra_keys_are_not_carried(self):
        value = compact_source()
        target = row(value, "memory_retrieval")
        del target["evidence"]
        del target["confidence"]
        target["observations"] = ["A longer note."]
        with patch(CUTOVER_PATCH, PAST):
            built = build(value)
        output = stage(built.canonical, "memory_retrieval")["output"]
        self.assertNotIn("A longer note.", json.dumps(output))
        self.assertEqual(output["evidence"], [])
        self.assertIn("evidence", output["not_provided"])
        self.assertIn("confidence", output["not_provided"])
        self.assertIn(
            "stage_status_not_provided:memory_retrieval:evidence|confidence",
            built.admission_warnings,
        )
        self.assertIn(
            "stage_status_fields_ignored:memory_retrieval:observations",
            built.admission_warnings,
        )
        for warning in built.admission_warnings:
            self.assertNotIn("defect", explain(warning)["fix"], warning)


class StrictCoreTests(unittest.TestCase):
    def refused(self, value):
        with patch(CUTOVER_PATCH, PAST):
            with self.assertRaises(SemanticCandidateError) as caught:
                build(value)
        return [issue.code for issue in caught.exception.issues]

    def test_a_missing_core_row_refuses(self):
        value = compact_source()
        value["stage_status"] = [
            r for r in value["stage_status"] if r["stage_id"] != "governance_review"
        ]
        self.assertIn("semantic_stage_status_missing", self.refused(value))

    def test_a_status_outside_the_vocabulary_is_never_completed_for_the_host(self):
        value = compact_source()
        row(value, "portfolio_fit")["status"] = "partial"
        self.assertIn("semantic_stage_status_invalid", self.refused(value))
        # Full stage_outputs keep their existing partial -> completed repair.
        full = fixtures.semantic_candidate()
        full["stage_outputs"]["portfolio_fit"]["status"] = "partial"
        with patch(CUTOVER_PATCH, PAST):
            built = build(full)
        self.assertEqual(stage(built.canonical, "portfolio_fit")["status"], "completed")

    def test_duplicate_rows_refuse(self):
        value = compact_source()
        value["stage_status"].append(copy.deepcopy(row(value, "decision")))
        self.assertIn("semantic_stage_status_duplicate", self.refused(value))

    def test_a_blocked_dependency_is_reported_not_repaired(self):
        value = compact_source()
        row(value, "counterfactual")["status"] = "blocked"
        row(value, "counterfactual")["blockers"] = ["No data."]
        with patch(CUTOVER_PATCH, PAST):
            built = build(value)
            errors = validate_full_cycle_stages(built.canonical)
        self.assertEqual(stage(built.canonical, "adversarial")["status"], "completed")
        self.assertIn(
            "cognitive_stage_completed_after_noncompleted_dependency:"
            "adversarial:counterfactual",
            errors,
        )


class BestEffortTests(unittest.TestCase):
    def test_bad_refs_are_dropped_and_none_left_means_not_provided(self):
        value = compact_source()
        row(value, "adversarial")["evidence"] = ["finding:x", "finding:ghost"]
        row(value, "counterfactual")["evidence"] = ["finding:ghost"]
        with patch(CUTOVER_PATCH, PAST):
            built = build(value)
        self.assertEqual(
            stage(built.canonical, "adversarial")["output"]["evidence"], ["finding:x"],
        )
        counterfactual = stage(built.canonical, "counterfactual")["output"]
        self.assertEqual(counterfactual["evidence"], [])
        self.assertIn("evidence", counterfactual["not_provided"])
        self.assertTrue(any(
            "semantic_stage_status_evidence_ref_invalid" in w
            for w in built.admission_warnings
        ))

    def test_bare_ids_get_their_prefix(self):
        value = compact_source(evidence=["x", "research_director"])
        with patch(CUTOVER_PATCH, PAST):
            built = build(value)
        self.assertEqual(
            stage(built.canonical, "portfolio")["output"]["evidence"],
            ["finding:x", "stage:research_director"],
        )

    def test_summary_is_put_on_one_line_and_bad_values_dropped(self):
        value = compact_source()
        row(value, "portfolio")["summary"] = "line one\nline two " + "y" * 400
        row(value, "decision")["confidence"] = 7
        row(value, "decision")["blockers"] = "none"
        with patch(CUTOVER_PATCH, PAST):
            built = build(value)
        summary = stage(built.canonical, "portfolio")["output"]["observations"][0]
        self.assertTrue(summary.startswith("line one line two y"))
        self.assertEqual(len(summary), 300)
        decision = stage(built.canonical, "decision")["output"]
        self.assertIsNone(decision["confidence"])
        self.assertEqual(decision["blockers"], [])
        self.assertIn("confidence", decision["not_provided"])
        self.assertIn("blockers", decision["not_provided"])

    def test_an_invalid_bound_specialist_is_unbound_not_completed(self):
        value = compact_source()
        del value["research_agenda"]
        row(value, "macro_specialist")["status"] = "done"
        with patch(CUTOVER_PATCH, PAST), patch(AGENDA_CUTOVER_PATCH, PAST):
            built = build(value)
        stages = {r["stage_id"] for r in built.canonical["cognitive_stages"]}
        self.assertEqual(stages, set(CORE_STAGE_IDS))
        self.assertTrue(built.canonical["research"])
        self.assertNotIn("specialist_stage_id", built.canonical["research"][0])


class CanonicalValidatorTests(unittest.TestCase):
    def built(self):
        with patch(CUTOVER_PATCH, PAST):
            return build(compact_source()).canonical

    def test_compact_markers_are_accepted_only_after_the_cutover(self):
        canonical = self.built()
        with patch(CUTOVER_PATCH, PAST):
            errors = validate_full_cycle_stages(canonical)
        self.assertFalse([
            e for e in errors
            if "evidence_status" in e or "compact" in e or "output_missing" in e
        ], errors)
        before = validate_full_cycle_stages(canonical)
        self.assertIn(
            "cognitive_stage_compact_shape_before_cutover:portfolio", before,
        )
        self.assertIn(
            "cognitive_stage_evidence_status_invalid:portfolio:not_provided", before,
        )

    def test_not_provided_needs_the_compact_shape(self):
        canonical = self.built()
        output = stage(canonical, "portfolio")["output"]
        del output["stage_output_shape"]
        with patch(CUTOVER_PATCH, PAST):
            errors = validate_full_cycle_stages(canonical)
        self.assertIn(
            "cognitive_stage_evidence_status_invalid:portfolio:not_provided", errors,
        )

    def test_a_malformed_compact_output_is_reported(self):
        canonical = self.built()
        output = stage(canonical, "adversarial")["output"]
        output["evidence"] = [f"finding:{n}" for n in range(9)]
        output["next_actions"] = ["Invented follow-up."]
        output["not_provided"] = ["tools_used"]
        with patch(CUTOVER_PATCH, PAST):
            errors = validate_full_cycle_stages(canonical)
        for field in ("evidence", "next_actions", "not_provided"):
            self.assertIn(
                f"cognitive_stage_compact_output_invalid:adversarial:{field}",
                errors,
            )


class PreCutoverTests(unittest.TestCase):
    def test_compact_source_before_the_cutover_is_refused_as_today(self):
        with self.assertRaises(SemanticCandidateError) as caught:
            build(compact_source())
        self.assertIn(
            ("semantic_top_level_missing", "/stage_outputs"),
            [(i.code, i.pointer) for i in caught.exception.issues],
        )

    def test_full_stage_outputs_build_identically_on_both_sides(self):
        value = fixtures.semantic_candidate()
        before = build_semantic_candidate(value, filename=FILENAME)
        with patch(CUTOVER_PATCH, PAST):
            after = build_semantic_candidate(value, filename=FILENAME)
        self.assertEqual(before.canonical_bytes, after.canonical_bytes)
        self.assertEqual(before.admission_warnings, after.admission_warnings)

    def test_a_stray_stage_status_is_left_alone_before_the_cutover(self):
        value = fixtures.semantic_candidate()
        value["stage_status"] = []
        before = build_semantic_candidate(value, filename=FILENAME)
        self.assertIn("stage_status", before.canonical)
        with patch(CUTOVER_PATCH, PAST):
            after = build_semantic_candidate(value, filename=FILENAME)
        self.assertNotIn("stage_status", after.canonical)


class EndToEndTests(unittest.TestCase):
    """Real staging -> run_one -> finalization, then the record consumers."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="pv2-slice3-e2e-")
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

    def run_cycle(self, value):
        name = f"{value['cycle_id']}.semantic.json"
        (self.staging / name).write_text(
            json.dumps(value, indent=2) + "\n", encoding="utf-8",
        )
        promoted, refused = process_staging(
            self.staging, self.inputs, records=self.journal.read(),
        )
        self.assertEqual(refused, [], refused and refused[0]["reason"])
        with patch("runtime.integrity.AUDIT_DIR", self.root / "audit"):
            receipt = run_one(
                self.inputs / promoted[0], self.journal,
                executor_origin="local_primary",
            )
        return receipt

    def test_compact_cycle_keeps_receipt_gate_and_proof_semantics(self):
        full = fixtures.semantic_candidate()
        full["cycle_id"] = "cycle-pv2s3-e2e"
        with patch(CUTOVER_PATCH, PAST):
            full_receipt = self.run_cycle(full)
            full_records = self.journal.read()
            self.setUp()
            receipt = self.run_cycle(compact_source(full))
        records = self.journal.read()
        self.assertEqual(receipt["status"], "completed")
        for key in ("evidence_completeness", "decision_status", "mode"):
            self.assertEqual(receipt.get(key), full_receipt.get(key), key)
        self.assertEqual(
            [(s["stage_id"], s["status"]) for s in receipt["stages"]],
            [(s["stage_id"], s["status"]) for s in full_receipt["stages"]],
        )
        stage_records = {
            r["payload"]["stage_id"]: r["payload"] for r in records
            if r["record_type"] == "cycle_stage"
        }
        self.assertEqual(set(stage_records), set(CORE_STAGE_IDS) | {"macro_specialist"})
        for payload in stage_records.values():
            self.assertEqual(
                payload["output"]["stage_output_shape"], COMPACT_STAGE_SHAPE,
            )
        self.assertTrue(any(
            r["record_type"] == "cycle_finalization" for r in records
        ))
        self.assertTrue(self.journal.validate()["valid"])
        # delivery_acceptance: the host-marked completed stages are the proof.
        receipt_record = next(
            r for r in records if r["record_type"] == "cycle_receipt"
        )
        full_receipt_record = next(
            r for r in full_records if r["record_type"] == "cycle_receipt"
        )
        self.assertTrue(_is_full_cycle_receipt(receipt_record))
        self.assertTrue(_is_full_cycle_receipt(full_receipt_record))
        # decision cards read only runtime-injected decision fields.
        cards = build_decision_cards(records)
        full_cards = build_decision_cards(full_records)
        self.assertEqual(
            [(c.get("rationale"), c.get("status")) for c in cards],
            [(c.get("rationale"), c.get("status")) for c in full_cards],
        )
        # research_value says which stages carry only the compact line.
        census = research_value_census(records)["dimensions"]["portfolio_fit"]
        self.assertEqual(census["completed_stages"], 1)
        self.assertEqual(census["compact_status_only"], 1)
        full_census = research_value_census(full_records)["dimensions"]["portfolio_fit"]
        self.assertEqual(full_census["compact_status_only"], 0)


class FeedbackTests(unittest.TestCase):
    def test_retry_manifest_follows_a_compact_patch_base(self):
        with tempfile.TemporaryDirectory(prefix="pv2-slice3-fb-") as name:
            staging = Path(name) / "host_staging"
            staging.mkdir()
            value = compact_source()
            (staging / "base.semantic.json").write_text(json.dumps(value))
            base = {"path": "host_staging/base.semantic.json"}
            full = _retry_preservation_manifest(staging, base)
            self.assertIn("observations", full["required_stage_output_fields"])
            self.assertNotIn("stage_shape", full)
            with patch(CUTOVER_PATCH, PAST):
                compact = _retry_preservation_manifest(staging, base)
        self.assertEqual(compact["stage_shape"], COMPACT_STAGE_SHAPE)
        self.assertIn("summary", compact["required_stage_output_fields"])
        self.assertNotIn("observations", compact["required_stage_output_fields"])
        self.assertIn("stage_status", compact["required_top_level_keys"])
        self.assertNotIn("stage_outputs", compact["required_top_level_keys"])

    def test_compact_refusals_explain_the_shape(self):
        entry = explain(
            "semantic_candidate_invalid:semantic_stage_status_missing|"
            "/stage_status|governance_review"
        )
        self.assertIn("never marks a stage completed", entry["fix"])
        for code in (
            "stage_status_not_provided", "stage_status_fields_ignored",
            "stage_status_ignored", "cognitive_stage_compact_output_invalid",
            "cognitive_stage_compact_shape_before_cutover",
        ):
            self.assertNotIn("defect", explain(code)["fix"], code)


class TemplateSwitchTests(unittest.TestCase):
    def test_default_template_does_not_ask_for_stage_status(self):
        template = build_next_candidate_template([])
        self.assertNotIn("stage_status", template)
        self.assertNotIn("stage_status_legend", template)
        self.assertNotIn("stage_status", template["instructions"])

    def test_switched_template_asks_for_one_row_per_core_stage(self):
        template = build_next_candidate_template([], compact_stage_status=True)
        self.assertEqual(
            [r["stage_id"] for r in template["stage_status"]],
            [stage_id for stage_id, _p, _d in CORE_STAGE_GRAPH],
        )
        self.assertEqual(
            set(template["stage_status"][0]),
            {"stage_id", "status", "summary", "evidence", "blockers", "confidence"},
        )
        self.assertIn("omit stage_outputs", template["instructions"])
        self.assertIn("never mark a stage completed", template["instructions"])
        self.assertIn(
            "matching specialist research and a stage_status row",
            template["instructions"],
        )
        both = build_next_candidate_template(
            [], compact_stage_status=True, research_agenda_retired=True,
        )
        self.assertIn("to a stage_status row you wrote", both["instructions"])
        self.assertNotIn("stage_outputs key", both["instructions"])


class ParityConversionTests(unittest.TestCase):
    def test_conversion_copies_status_and_never_completes_a_stage(self):
        from ops.protocol_v2_parity import to_compact

        value = fixtures.semantic_candidate()
        value["stage_outputs"]["counterfactual"].update(
            status="blocked", blockers=["No data."],
            observations=["First line.\nSecond line.", "More."],
        )
        converted, reason = to_compact(value)
        self.assertEqual(reason, "")
        self.assertNotIn("stage_outputs", converted)
        rows = {r["stage_id"]: r for r in converted["stage_status"]}
        self.assertEqual(set(rows), set(value["stage_outputs"]))
        for stage_id, output in value["stage_outputs"].items():
            self.assertEqual(rows[stage_id]["status"], output["status"])
            self.assertEqual(rows[stage_id]["blockers"], output["blockers"])
        self.assertEqual(rows["counterfactual"]["summary"], "First line.")
        self.assertEqual(to_compact(dict(value, host_work={}))[1], "focused")
        with patch(CUTOVER_PATCH, PAST):
            built = build(converted)
        self.assertEqual(
            stage(built.canonical, "counterfactual")["status"], "blocked",
        )


class PreflightMirrorTests(unittest.TestCase):
    def test_preflight_accepts_compact_rows_only_after_the_cutover(self):
        from host_tools import preflight

        value = compact_source()

        def problems(candidate):
            return preflight.preflight(json.dumps(candidate))["problems"]

        self.assertIn("/stage_outputs", [p["where"] for p in problems(value)])
        value["as_of"] = "2026-10-31T00:00:01Z"
        self.assertFalse([
            p for p in problems(value)
            if p["where"] in ("/stage_outputs", "/stage_status")
        ])
        value["stage_status"] = value["stage_status"][1:]
        missing = [
            p for p in problems(value)
            if p["code"] == "semantic_stage_status_missing:portfolio"
        ]
        self.assertTrue(missing and missing[0]["blocking"])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
