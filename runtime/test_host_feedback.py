"""The runtime has to answer the host, not just refuse it."""

import copy
import json
import subprocess
import tempfile
import unittest
from functools import lru_cache
from pathlib import Path
from unittest.mock import patch

import pytest

from .feedback_diet import load_read_model
from .host_feedback import (
    CANONICAL_EXAMPLE,
    FEEDBACK_FILENAME,
    REFUSAL_GUIDANCE,
    explain,
    parse_reason,
    refusal_pattern_summary,
    write_feedback,
)
from .host_publication import content_sha256, marker_path
from .run_host_cycle import validate_input


def mark_promoted(path: Path) -> None:
    marker = marker_path(path.parent, path.name)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(content_sha256(path) + "\n", encoding="utf-8")


class HostPreflightJSONTests(unittest.TestCase):
    def test_duplicate_json_key_is_rejected_before_staging(self):
        from host_tools.preflight import preflight

        candidate = '{"cycle_id":"cycle-test","cycle_id":"duplicate"}'
        result = preflight(candidate)
        self.assertEqual(result["ok"], False)
        self.assertEqual(result["problems"][0]["code"], "duplicate_json_key")
        self.assertIn("cycle_id", result["problems"][0]["fix"])


class EveryRefusalCanExplainItselfTests(unittest.TestCase):
    """A code with no guidance is a refusal the host cannot act on.

    The host cannot run anything here and cannot read a terminal. If the
    runtime refuses an input and says only "missing_research", acting on it
    means guessing the shape, and the next scheduled run repeats the mistake.
    So a new validator error must not be able to ship as an unexplained one.
    """

    def emitted_codes(self):
        """Every code validate_input can produce, read off the source."""
        import re
        source = "\n".join(
            Path(__file__).with_name(name).read_text(encoding="utf-8")
            for name in (
                "run_host_cycle.py",
                "market_sessions.py",
                "learning_dispositions.py",
                "opportunity_ledger.py",
                "research_allocation.py",
                "forecasts.py",
                "forecast_outcomes.py",
                "instruction_reconciliation.py",
                "calibration_dataset.py",
                "research_value.py",
                "tool_inventory.py",
                "tool_provenance.py",
                "decision_repetition.py",
            )
        )
        codes = set()
        for match in re.finditer(r'errors\.append\(\s*f?"([a-z_]+)', source):
            codes.add(match.group(1))
        for match in re.finditer(r'errors\.append\(\s*\n\s*f?"([a-z_]+)', source):
            codes.add(match.group(1))
        # A trailing underscore means the name is completed by interpolation,
        # e.g. f"contradictory_{field}"; those are covered by name below.
        return {c for c in codes if not c.endswith("_")}

    def test_every_emitted_code_has_guidance(self):
        missing = sorted(self.emitted_codes() - set(REFUSAL_GUIDANCE))
        self.assertEqual(missing, [], f"refusal codes with no guidance: {missing}")

    def test_contradiction_codes_are_covered(self):
        """These are built by interpolation, so the scan above cannot see them."""
        for field in ("source", "as_of", "order_submission_used"):
            self.assertIn(f"contradictory_{field}", REFUSAL_GUIDANCE)

    def test_lesson_codes_are_covered(self):
        for code in (
            "lessons_must_be_a_list",
            "lesson_not_an_object",
            "lesson_missing_lesson",
            "lesson_missing_evidence",
            "lesson_missing_falsified_if",
            "lesson_cause_invalid",
            "lesson_preventable_invalid",
            "lesson_reviews_invalid",
        ):
            self.assertIn(code, REFUSAL_GUIDANCE)

    def test_guidance_says_what_to_do_not_only_what_broke(self):
        for code, entry in REFUSAL_GUIDANCE.items():
            with self.subTest(code=code):
                self.assertTrue(entry["means"].strip())
                self.assertTrue(entry["fix"].strip())
                self.assertGreater(len(entry["fix"]), 20)

    def test_an_unknown_code_is_reported_as_a_runtime_defect(self):
        """Never silently drop a refusal the runtime cannot explain."""
        entry = explain("some_code_nobody_wrote_guidance_for")
        self.assertIn("defect", entry["means"] + entry["fix"])

    def test_the_detail_after_a_code_is_preserved(self):
        entry = explain("research_without_tool_calls:Where is the risk?")
        self.assertEqual(entry["code"], "research_without_tool_calls")
        self.assertEqual(entry["detail"], "Where is the risk?")

    def test_allocation_variance_refusal_names_exceeded_buckets(self):
        entry = explain(
            "research_allocation_variance_invalid:"
            "required:portfolio_risk|follow_up"
        )
        self.assertEqual(
            entry["detail"], "required:portfolio_risk|follow_up"
        )
        self.assertIn("portfolio_risk, follow_up", entry["fix"])
        self.assertIn("current-cycle evidence", entry["fix"])
        self.assertIn("do not inflate limits", entry["fix"])

    def test_portfolio_projection_refusal_points_to_the_helper_not_carry(self):
        # qxvyroll1 -> dailyriskdigest5 (2026-10-28): "prefer carry-forward"
        # here led the next run to declare the carry beside the helper row.
        entry = explain("evidence_projection_missing:portfolio:/snapshot/positions")
        self.assertIn("buildAccountEvidence", entry["fix"])
        self.assertIn("Do not also list portfolio_positions", entry["fix"])
        self.assertNotIn("Prefer carry-forward", entry["fix"])
        other = explain("evidence_projection_missing:account_orders:/snapshot/open_orders")
        self.assertNotIn("portfolio_positions", other["fix"])

    def test_refused_account_evidence_explains_the_helper_rebuild(self):
        # The value-free reasons of qxvyroll1 and dailyriskdigest6
        # (2026-10-28), cycle ids anonymized.
        flat = parse_reason(
            "ValueError: invalid_host_input:cycle-x.semantic.json:"
            "evidence_producer_missing:portfolio,"
            "evidence_projection_missing:saved_instructions:/order_instructions"
        )
        for entry in flat:
            self.assertIn("A=buildAccountEvidence(", entry["fix"])
            self.assertIn("assembleStrictCore(", entry["fix"])
        self.assertIn("flat tool-call rows", flat[0]["means"])
        self.assertIn("savedInstructionsResult", flat[1]["fix"])
        wrapped, other = parse_reason(
            "ValueError: invalid_host_input:cycle-y.semantic.json:"
            "semantic_candidate_invalid:semantic_tool_call_missing|"
            "/evidence_calls/0/call/result|result,"
            "semantic_candidate_invalid:semantic_tool_call_missing|"
            "/research/0/tool_calls/1/tool|tool"
        )
        self.assertIn("beside producer instead of inside call", wrapped["fix"])
        self.assertIn("IBKR lists LONG or SHORT", wrapped["fix"])
        self.assertIn("actually called", other["fix"])

    def test_account_attestation_refusal_explains_the_value_free_contract(self):
        """#416: emitted directly (evidence_coverage.py's own validator path)."""
        entry = explain(
            "account_attestation_invalid:portfolio:forbidden_key:"
            "/positions/0/market_value"
        )
        self.assertEqual(entry["code"], "account_attestation_invalid")
        self.assertIn("value-free", entry["means"])
        self.assertIn("position_count/cash_pct/positions", entry["fix"])

    def test_account_attestation_refusal_explains_itself_when_nested(self):
        """#416: emitted via the semantic-candidate builder path, nested
        inside a semantic_candidate_invalid refusal string."""
        reason = (
            "ValueError: invalid_host_input:cycle-x.semantic.json:"
            "semantic_candidate_invalid:account_attestation_invalid:"
            "portfolio:position_count_mismatch|/evidence_calls/0/call/result|"
        )
        [entry] = parse_reason(reason)
        self.assertEqual(entry["code"], "semantic_candidate_invalid")
        self.assertIn("position_count/cash_pct/positions", entry["fix"])

    def test_web_capture_refusal_explains_origin_without_upgrading_evidence(self):
        reason = (
            "ValueError: invalid_host_input:cycle-v77.semantic.json:"
            "semantic_candidate_invalid:semantic_capture_origin|"
            "/market_scout_report/tool_calls/0/capture_origin|"
            "connector_response,semantic_candidate_invalid:"
            "semantic_tool_call_missing|/evidence_calls/6/tool|tool"
        )

        capture, missing_tool = parse_reason(reason)

        self.assertEqual(capture["code"], "semantic_candidate_invalid")
        self.assertIn(
            "/market_scout_report/tool_calls/0/capture_origin",
            capture["detail"],
        )
        self.assertIn("capture_origin=host_summary", capture["fix"])
        self.assertIn("connector_response belongs to result_origin", capture["fix"])
        self.assertIn("never upgrade a summary", capture["fix"])
        self.assertNotIn("never upgrade a summary", missing_tool["fix"])

    def test_conflicting_unprojectable_call_preserves_real_observations(self):
        reason = (
            "ValueError: invalid_host_input:cycle-v103.semantic.json:"
            "semantic_candidate_invalid:semantic_tool_call_missing|"
            "/evidence_calls/6/tool|tool,"
            "semantic_candidate_invalid:semantic_tool_call_id_conflict|"
            "/evidence_calls/6/tool_call_id|/research/1/tool_calls/0,"
            "semantic_candidate_invalid:semantic_evidence_target_missing|"
            "/evidence_calls/6|option_research"
        )

        missing, conflict, target = parse_reason(reason)

        self.assertIn("actually called", missing["fix"])
        self.assertIn("actual captured response", conflict["fix"])
        self.assertIn("Preserve all genuine observations", conflict["fix"])
        self.assertIn("never discard genuine observations", target["fix"])
        self.assertIn("research[].tool_calls", target["fix"])
        self.assertIn("market_sessions", target["fix"])
        self.assertIn("pending", target["fix"])

    def test_unknown_manifest_action_says_remove_the_report_once(self):
        # rollpremium1 (2026-10-28): 70 targets at one pointer.
        entry = explain(
            "semantic_candidate_invalid:semantic_tool_manifest_action_unknown|"
            "/tool_manifest_report/connectors|mcp__Example__new_action"
        )
        self.assertIn("ONE remove operation on /tool_manifest_report",
                      entry["fix"])
        self.assertIn("IBKR instruction", entry["fix"])
        other = explain(
            "semantic_candidate_invalid:semantic_tool_call_missing|"
            "/evidence_calls/6/tool|tool"
        )
        self.assertNotIn("/tool_manifest_report", other["fix"])

    def test_no_manifest_guidance_invites_a_report(self):
        # R8 (#416): every tool_manifest_* refusal says remove it and never
        # send it; the best-effort drop warning (#718) is not a refusal, so
        # it says there is nothing to retry, and never asks for a manifest.
        for code in REFUSAL_GUIDANCE:
            if not code.startswith("tool_manifest_"):
                continue
            with self.subTest(code=code):
                fix = explain(code)["fix"]
                self.assertIn("never send it", fix)
                self.assertNotIn("Send a manifest", fix)
        self.assertIn("nothing to retry",
                      explain("tool_manifest_dropped:not_an_object")["fix"])

    def test_unselected_agenda_explains_duty_run_candidate(self):
        # qqyroll4 (2026-10-27): a roll run rejected every agenda candidate.
        entry = explain(
            "semantic_candidate_invalid:semantic_selected_specialist_required|"
            "/research_agenda/candidates|"
        )
        self.assertIn("exactly one", entry["means"])
        self.assertIn("agenda-roll-census-<YYYYMMDD>", entry["fix"])
        self.assertIn("stage_outputs", entry["fix"])
        self.assertIn("outside the core chain", entry["fix"])

    def test_flat_evidence_rows_point_at_the_strict_core_helpers(self):
        entry = explain(
            "semantic_candidate_invalid:semantic_evidence_target_missing|"
            "/evidence_calls/0|"
        )
        self.assertIn("STRICT-CORE", entry["fix"])
        self.assertIn("never hand-write flat call rows", entry["fix"])

    def test_missing_calendar_target_explains_binding_not_producer_relocation(self):
        code = (
            "semantic_candidate_invalid:semantic_evidence_target_missing|"
            "/evidence_calls/7|market_sessions"
        )
        entry = explain(code)
        self.assertEqual(
            entry["detail"],
            "semantic_evidence_target_missing|/evidence_calls/7|market_sessions",
        )
        self.assertIn("/evidence_calls/7", entry["fix"])
        self.assertIn("market_region", entry["fix"])
        self.assertIn("evidence_tool_call_ids", entry["fix"])
        self.assertIn("exactly one", entry["fix"])
        self.assertIn("structured JSON", entry["fix"])
        self.assertIn("Never invent", entry["fix"])
        self.assertNotIn("research[].tool_calls", entry["fix"])

    def test_supported_snapshot_target_is_not_an_unsupported_producer(self):
        entry = explain(
            "semantic_candidate_invalid:semantic_evidence_target_missing|"
            "/evidence_calls/2|account_orders"
        )
        self.assertIn("account_orders", entry["fix"])
        self.assertIn("/evidence_calls/2", entry["fix"])
        self.assertIn("target", entry["means"])
        self.assertNotIn("research[].tool_calls", entry["fix"])
        unsupported = explain(
            "semantic_candidate_invalid:semantic_evidence_producer_invalid|"
            "/evidence_calls/2/producer|market_research"
        )
        self.assertIn("research[].tool_calls", unsupported["fix"])

    def test_schema_patch_failure_requires_full_source_not_another_patch(self):
        entry = explain("semantic_patch_invalid:base_schema")
        self.assertEqual(entry["detail"], "base_schema")
        self.assertIn("semantic_input_schema_version", entry["fix"])
        self.assertIn("1", entry["fix"])
        self.assertIn("complete semantic source", entry["fix"])
        self.assertIn("corrects_candidate_id", entry["fix"])
        self.assertIn("Never edit the archive", entry["fix"])
        self.assertNotIn("punctuation edits", entry["fix"])

    def test_web_source_object_refusal_explains_truthful_semantic_shape(self):
        reason = (
            "ValueError: invalid_host_input:cycle-v87.semantic.json:"
            "semantic_candidate_invalid:semantic_web_source_object|"
            "/research/0/tool_calls/0/web_sources/0|"
        )

        entry = parse_reason(reason)[0]

        self.assertEqual(entry["code"], "semantic_candidate_invalid")
        self.assertIn("/research/0/tool_calls/0/web_sources/0", entry["detail"])
        for field in ("url", "title", "retrieved_at", "published_at"):
            self.assertIn(field, entry["fix"])
        self.assertIn("null when unknown", entry["fix"])
        self.assertIn("source_refs", entry["fix"])
        self.assertIn("Do not invent", entry["fix"])
        self.assertNotIn("canonical provenance wrappers", entry["fix"])

    def test_missing_selected_specialist_requires_host_authored_stage(self):
        reason = (
            "ValueError: invalid_host_input:cycle-v90.semantic.json:"
            "semantic_candidate_invalid:semantic_stage_output_missing|"
            "/stage_outputs/specialist_meta_v2r90|actual_keys=portfolio"
        )

        entry = parse_reason(reason)[0]

        self.assertEqual(entry["code"], "semantic_candidate_invalid")
        self.assertIn("/stage_outputs/specialist_meta_v2r90", entry["detail"])
        for field in (
            "status", "tools_used", "observations", "confidence",
            "evidence_status", "blockers", "next_actions",
        ):
            self.assertIn(field, entry["fix"])
        self.assertIn("Do not invent", entry["fix"])
        self.assertIn("pending_builder", entry["fix"])

    def test_stage_output_missing_fix_names_the_specialist_stage_id(self):
        # Naming the exact id the host must add (rather than only "the
        # named stage_outputs key") lets a same-slot retry act on the
        # message without re-deriving the id from the detail itself.
        reason = (
            "ValueError: invalid_host_input:cycle-v2r122.semantic.json:"
            "semantic_candidate_invalid:semantic_stage_output_missing|"
            "/stage_outputs/hood_live_option_followup_v2r122|"
            "actual_keys=decision|portfolio"
        )

        entry = parse_reason(reason)[0]

        self.assertIn(
            "/stage_outputs/hood_live_option_followup_v2r122", entry["fix"]
        )
        self.assertIn("hood_live_option_followup_v2r122", entry["fix"])
        self.assertIn("same-slot retries", entry["fix"])

    def test_selected_specialist_mismatch_fix_names_candidate_and_stage_ids(
        self,
    ):
        reason = (
            "ValueError: invalid_host_input:cycle-v2r122.semantic.json:"
            "semantic_candidate_invalid:semantic_selected_specialist_"
            "mismatch|/research_agenda/candidates/1/candidate_id|"
            "candidate_id=gnrc_worker_test_v2r122;specialist_stage_ids="
            "hood_live_option_followup_v2r122|worker_lead_test"
        )

        entry = parse_reason(reason)[0]

        self.assertIn("gnrc_worker_test_v2r122", entry["fix"])
        self.assertIn("hood_live_option_followup_v2r122", entry["fix"])
        self.assertIn("worker_lead_test", entry["fix"])

    def test_dangling_ref_fix_names_the_available_stage_and_finding_ids(self):
        reason = (
            "ValueError: invalid_host_input:cycle-fresh2.semantic.json:"
            "opportunity_evidence_invalid:1:dangling_ref:"
            "stage:gnrc_research_20260927:available="
            "finding:finding-gnrc-amazon-20260927;"
            "stage:hood_live_option_followup_20260927"
        )

        entry = parse_reason(reason)[0]

        self.assertIn("stage:gnrc_research_20260927", entry["fix"])
        self.assertIn("finding:finding-gnrc-amazon-20260927", entry["fix"])
        self.assertIn("stage:hood_live_option_followup_20260927", entry["fix"])

    def test_revisit_trigger_unknown_fix_names_the_active_trigger_ids(self):
        reason = (
            "ValueError: invalid_host_input:cycle-fresh2.semantic.json:"
            "opportunity_revisit_invalid:0:trigger_unknown:available="
            "qkvq-option-chain-evidence-available"
        )

        entry = parse_reason(reason)[0]

        self.assertIn("qkvq-option-chain-evidence-available", entry["fix"])
        self.assertIn("Never invent", entry["fix"])

    def test_identity_changed_fix_names_expected_and_supplied_values(self):
        reason = (
            "ValueError: invalid_host_input:cycle-fresh2.semantic.json:"
            "opportunity_identity_changed:0:"
            "opportunity-qkvq-covered-premium-option-economics-20260925"
            "|direction:expected=hedge:supplied=long"
            "|thesis_key:expected=hood_large_exposure_mixed_catalysts_"
            "20260925:supplied=qkvq-covered-premium-option-economics"
        )

        entry = parse_reason(reason)[0]

        for text in (
            "hedge", "long",
            "hood_large_exposure_mixed_catalysts_20260925",
            "qkvq-covered-premium-option-economics",
        ):
            self.assertIn(text, entry["fix"])

    def test_research_state_changed_fix_names_expected_and_supplied_text(
        self,
    ):
        reason = (
            "ValueError: invalid_host_input:cycle-fresh2.semantic.json:"
            "opportunity_research_state_invalid:0:missing_information:"
            "changed:qkvq-covered-premium-option-economics:question"
            "|expected=What current QKVQ covered-call premiums are "
            "available?|supplied=What executable covered-call premium "
            "is available?"
        )

        entry = parse_reason(reason)[0]

        self.assertIn("qkvq-covered-premium-option-economics", entry["fix"])
        self.assertIn(
            "What current QKVQ covered-call premiums are available?",
            entry["fix"],
        )
        self.assertIn(
            "What executable covered-call premium is available?",
            entry["fix"],
        )

    def test_committed_question_unaddressed_fix_names_the_exact_ids(self):
        reason = (
            "ValueError: invalid_host_input:cycle-fresh2.semantic.json:"
            "research_direction_committed_question_unaddressed:"
            "opportunity-gnrc-amazon-power-20260917:"
            "gnrc-incremental-economics-bridge"
        )

        entry = parse_reason(reason)[0]

        self.assertIn("opportunity-gnrc-amazon-power-20260917", entry["fix"])
        self.assertIn("gnrc-incremental-economics-bridge", entry["fix"])

    def test_unavailable_platform_run_id_guidance_never_invents_one(self):
        reason = (
            "ValueError: invalid_host_input:cycle-v96.semantic.json:"
            "schedule_context_platform_run_id"
        )
        entry = parse_reason(reason)[0]
        self.assertEqual(entry["code"], "schedule_context_platform_run_id")
        for text in (
            "schema_version 2", "platform_run_id null",
            "platform_run_id_status unavailable", "Never substitute cycle_id",
        ):
            self.assertIn(text, entry["fix"])
        status = parse_reason(
            "ValueError: invalid_host_input:cycle-v96.semantic.json:"
            "schedule_context_platform_run_id_status"
        )[0]
        self.assertIn("unavailable with null", status["fix"])
        self.assertIn("Gate A", status["fix"])

    def test_commas_inside_error_details_are_not_split(self):
        reason = (
            "ValueError: invalid_host_input:x.json:"
            "evidence_arbitration_dependencies_mismatch:"
            "expected=full_cycle,actual=specialist,"
            "research_binding_invalid:0:not_selected:specialist"
        )
        entries = parse_reason(reason)
        self.assertEqual(
            [entry["code"] for entry in entries],
            [
                "evidence_arbitration_dependencies_mismatch",
                "research_binding_invalid",
            ],
        )
        self.assertIn("actual=specialist", entries[0]["detail"])

    def test_multiple_codes_still_split(self):
        reason = (
            "ValueError: invalid_host_input:x.json:"
            "missing_research,evidence_arbitration_dependencies_mismatch:"
            "expected=a,b:actual=c"
        )
        entries = parse_reason(reason)
        self.assertEqual(
            [entry["code"] for entry in entries],
            ["missing_research", "evidence_arbitration_dependencies_mismatch"],
        )

    def test_a_code_without_detail_starts_after_a_comma(self):
        reason = (
            "ValueError: invalid_host_input:x.json:"
            "memory_object_invalid:memory_objects:memory-one:missing:claim_ids,"
            "tool_manifest_connectors_must_be_nonempty_list,"
            "research_agenda_invalid:missing"
        )
        entries = parse_reason(reason)
        self.assertEqual(
            [entry["code"] for entry in entries],
            [
                "memory_object_invalid",
                "tool_manifest_connectors_must_be_nonempty_list",
                "research_agenda_invalid",
            ],
        )
        self.assertEqual(
            entries[0]["detail"],
            "memory_objects:memory-one:missing:claim_ids",
        )


class TheCanonicalExampleIsActuallyValidTests(unittest.TestCase):
    """The example is the shape the host copies.

    An example that would itself be refused is worse than none: it teaches
    the drift it was written to correct.
    """

    def test_the_worked_example_passes_validation(self):
        self.assertEqual(validate_input(CANONICAL_EXAMPLE, "example"), [])

    def test_the_worked_example_is_the_current_v3_contract(self):
        self.assertEqual(CANONICAL_EXAMPLE["host_input_schema_version"], 4)
        stage_ids = {
            row["stage_id"] for row in CANONICAL_EXAMPLE["cognitive_stages"]
        }
        self.assertIn("evidence_arbitration", stage_ids)
        self.assertIn("governance_review", stage_ids)
        self.assertIn("learning_audit", stage_ids)
        self.assertIn("meta_research", stage_ids)
        self.assertEqual(
            {
                row["stage_id"]
                for row in CANONICAL_EXAMPLE[
                    "learning_stage_dispositions"
                ]
            },
            {"learning_audit", "meta_research", "self_improvement"},
        )

    def test_the_worked_example_is_loaded_from_the_committed_template(self):
        from .host_feedback import CANONICAL_EXAMPLE_PATH

        self.assertEqual(
            json.loads(CANONICAL_EXAMPLE_PATH.read_text(encoding="utf-8")),
            CANONICAL_EXAMPLE,
        )

    def test_the_worked_example_contains_no_runtime_ignored_top_level_field(self):
        from .schema_invariants import unconsumed_top_level_fields

        self.assertEqual(unconsumed_top_level_fields(CANONICAL_EXAMPLE), [])


class FeedbackIsWrittenForTheHostTests(unittest.TestCase):

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="sovereign-feedback-"))

    def read(self, **kwargs):
        kwargs.setdefault("accepted", [])
        kwargs.setdefault("refusals", [])
        kwargs.setdefault("skipped", [])
        path = write_feedback(self.dir, **kwargs)
        return load_read_model(path)

    def test_a_refusal_carries_the_fix_not_just_the_code(self):
        payload = self.read(refusals=[{
            "input": "c.json",
            "reason": "ValueError: invalid_host_input:c.json:missing_research,missing_decision"}])
        fixes = payload["refused"][0]["what_to_fix"]
        self.assertEqual([f["code"] for f in fixes],
                         ["missing_research", "missing_decision"])
        self.assertIn("status", fixes[1]["fix"])

    def test_already_persisted_names_are_not_repeated(self):
        payload = self.read(skipped=[f"cycle-{index}.json" for index in range(8)])
        self.assertEqual(payload["last_pass"]["already_persisted"], 8)
        self.assertNotIn("already_persisted", payload)

    def test_reliability_gate_summary_is_visible_to_the_host(self):
        gate_summary = {
            "provenance": "host_claimed",
            "gate_a": {"status": "pending"},
            "gate_b": {"status": "blocked"},
        }

        payload = self.read(reliability={
            "gate_summary": gate_summary,
        })

        self.assertEqual(
            payload["reliability"]["gate_summary"],
            gate_summary,
        )

    def test_prompt_pinned_guidance_is_removed_only_from_allowlist(self):
        payload = self.read(
            recent_reasoning={
                "cycles": [],
                "what_this_means": "Prompt-pinned recent reasoning guidance.",
            },
            strategy_coverage={
                "cycles_examined": 0,
                "what_this_means": "Prompt-pinned strategy guidance.",
            },
            open_experiments={
                "count": 0,
                "open": [],
                "what_this_means": "Prompt-pinned experiment guidance.",
            },
            recent_input_selection={
                "inputs_considered": [],
                "what_this_means": "Prompt-pinned input guidance.",
            },
            goal_attribution={
                "sample_count": 0,
                "what_this_means": "Prompt-pinned attribution guidance.",
            },
            open_recommendations={
                "count": 0,
                "open": [],
                "what_this_means": "Prompt-pinned recommendation guidance.",
            },
            lessons={
                "count": 0,
                "lessons": [],
                "what_this_means": "Prompt-pinned lesson guidance.",
            },
            tool_inventory={
                "available": True,
                "what_this_means": "Prompt-pinned inventory guidance.",
                "changes": {
                    "what_this_means": "Prompt-pinned change guidance.",
                },
            },
        )
        self.assertNotIn("what_this_means", payload["recent_reasoning"])
        # The trimmed standing prompt no longer explains these sections, so
        # FEEDBACK must keep their guidance.
        self.assertIn("what_this_means", payload["strategy_coverage"])
        self.assertIn("what_this_means", payload["tool_inventory"])
        self.assertIn(
            "what_this_means", payload["tool_inventory"]["changes"],
        )
        self.assertNotIn("what_this_means", payload["open_experiments"])
        self.assertNotIn(
            "what_this_means", payload["recent_input_selection"],
        )
        self.assertNotIn("what_this_means", payload["goal_attribution"])
        self.assertNotIn("what_this_means", payload["open_recommendations"])
        self.assertNotIn("what_this_means", payload["lessons"])

    def test_research_agenda_history_is_exposed(self):
        agenda = {
            "cycles_examined": 1,
            "recent": [{"cycle_id": "cycle-one"}],
            "selection_counts": {"QQQQ|quality_at_discount": 1},
        }
        payload = self.read(research_agenda=agenda)
        self.assertEqual(payload["research_agenda"], agenda)

    def test_market_scout_summary_is_exposed(self):
        summary = {
            "available": True,
            "cycle_id": "cycle-one",
            "budget": {"external_searches": 1},
            "usage": {"external_searches": 1},
            "candidates": [],
        }
        payload = self.read(market_scout=summary)
        self.assertEqual(payload["market_scout"], summary)

    def test_learning_dispositions_are_exposed(self):
        summary = {
            "count": 1,
            "recent": [{
                "record_id": "learning-disposition:c1:learning_audit",
                "stage_id": "learning_audit",
                "disposition": "no_change",
                "rationale": "No durable change was supported.",
                "evidence": ["stage:learning_audit"],
                "artifact_refs": [],
            }],
            "not_shown": 0,
        }
        payload = self.read(learning_dispositions=summary)
        self.assertEqual(payload["learning_dispositions"], summary)

    def test_opportunity_ledger_is_exposed(self):
        summary = {
            "total": 1,
            "counts_by_state": {"new": 1},
            "items": [{"opportunity_id": "vrt-special-situation"}],
            "not_shown": 0,
            "soft_identity_collisions": [],
        }
        payload = self.read(opportunity_ledger=summary)
        self.assertEqual(payload["opportunity_ledger"], summary)

    def test_forecast_ledger_is_exposed(self):
        summary = {
            "total": 1,
            "open_count": 1,
            "measured_count": 0,
            "overdue_count": 0,
            "superseded_count": 0,
            "items": [{
                "forecast_id": "forecast-one",
                "measurement_status": "open",
            }],
            "not_shown": 0,
        }
        payload = self.read(forecast_ledger=summary)
        self.assertEqual(payload["forecast_ledger"], summary)

    def test_forecast_outcomes_are_exposed(self):
        summary = {
            "measured_count": 1,
            "overdue_count": 0,
            "open_count": 0,
            "matured_count": 1,
            "measurement_coverage": 1.0,
            "invalidated_count": 0,
            "outcome_counts": {
                "resolved_true": 1,
                "resolved_false": 0,
            },
            "calibration": {
                "source": "persisted_forecast_outcomes",
                "n": 1,
                "status": "insufficient_data",
            },
            "recent": [{"forecast_id": "forecast-one"}],
        }
        payload = self.read(forecast_outcomes=summary)
        self.assertEqual(payload["forecast_outcomes"], summary)

    def test_instruction_reconciliation_is_exposed(self):
        summary = {
            "total_records": 1,
            "active_count": 1,
            "counts_by_status": {"deleted_saved_only": 1},
            "items": [{
                "instruction_id": "102",
                "status": "deleted_saved_only",
            }],
            "not_shown": 0,
        }
        payload = self.read(instruction_reconciliation=summary)
        self.assertEqual(payload["instruction_reconciliation"], summary)

    def test_empirical_calibration_is_exposed(self):
        summary = {
            "forecast_rows": 1,
            "exact_forecast_reconciliation_matches": 0,
            "forecast_outcome_calibration": {
                "source": "persisted_forecast_outcomes",
                "n": 0,
                "status": "insufficient_data",
            },
            "unresolved": {"open_forecasts": 1},
        }
        payload = self.read(empirical_calibration=summary)
        self.assertEqual(payload["empirical_calibration"], summary)

    def test_tool_provenance_is_exposed_with_stable_zero_state(self):
        zero = self.read()["tool_provenance"]
        self.assertEqual(zero["call_count"], 0)
        self.assertEqual(zero["rows"], [])
        provenance = {
            "cycle_id": "cycle-one",
            "call_count": 1,
            "connector_response_count": 1,
            "host_summary_count": 0,
            "rows": [{"result_sha256": "a" * 64}],
            "not_shown": 0,
            "what_this_means": "Hashes do not prove capture truth.",
        }
        payload = self.read(tool_provenance=provenance)
        self.assertEqual(payload["tool_provenance"], provenance)

    def test_open_goals_are_exposed(self):
        goals = {
            "open_count": 1,
            "expired_count": 0,
            "open": [{"goal_id": "goal-one", "status": "open"}],
        }
        payload = self.read(goals=goals)
        self.assertEqual(payload["goals"], goals)

    def test_closed_goal_analysis_is_exposed(self):
        goals = {
            "open_count": 0,
            "expired_count": 0,
            "open": [],
            "closed_count": 1,
            "invalidated_count": 0,
            "recent_closed": [{
                "goal_id": "goal-one",
                "status": "closed",
                "terminal_status": "missed",
                "analysis": {
                    "causal_summary": "The evidence arrived too late.",
                },
            }],
        }
        payload = self.read(goals=goals)
        self.assertEqual(
            payload["goals"]["recent_closed"][0]["terminal_status"],
            "missed",
        )

    def test_goal_attribution_is_exposed(self):
        attribution = {
            "sample_count": 1,
            "outcome_counts": {
                "met": 1,
                "partially_met": 0,
                "missed": 0,
                "invalidated": 0,
            },
        }
        payload = self.read(goal_attribution=attribution)
        self.assertEqual(payload["goal_attribution"], attribution)

    def test_the_expected_shape_is_included_when_something_was_refused(self):
        """The host should not have to find the schema elsewhere -- when it
        needs it. Sending a 670-byte example every cycle to a host that has
        been committing valid input for hours is pure cost, and the feedback
        file had grown to the point of competing with the instructions."""
        payload = self.read(refusals=[{"input": "c.json",
                                       "reason": "ValueError: invalid_host_input:c.json:missing_research"}])
        self.assertIn("research", payload["expected_input_shape"])
        self.assertIn("decision", payload["expected_input_shape"])
        self.assertEqual(
            payload["expected_input_shape"]["host_input_schema_version"], 4)
        self.assertIn(
            "cognitive_stages", payload["expected_input_shape"])
        self.assertIn(
            "experiment", payload["expected_input_shape"]["decision"])
        self.assertEqual(payload["canonical_schema"]["violations"], [])

    def test_ignored_schema_fields_are_not_sent_back_to_the_host(self):
        poisoned = dict(CANONICAL_EXAMPLE)
        poisoned["guidance_the_runtime_ignores"] = {"wrong": True}
        with patch(
            "runtime.host_feedback.canonical_schema_status",
            return_value=(
                {
                    key: value
                    for key, value in poisoned.items()
                    if key != "guidance_the_runtime_ignores"
                },
                {
                    "path": "schemas/host_input_v2.example.json",
                    "violations": [
                        "canonical_schema_field_not_consumed:"
                        "guidance_the_runtime_ignores",
                    ],
                },
            ),
        ):
            payload = self.read(refusals=[{
                "input": "c.json",
                "reason": (
                    "ValueError: invalid_host_input:c.json:missing_research"
                ),
            }])
        self.assertNotIn(
            "guidance_the_runtime_ignores",
            payload["expected_input_shape"],
        )
        self.assertEqual(
            payload["canonical_schema"]["violations"],
            [
                "canonical_schema_field_not_consumed:"
                "guidance_the_runtime_ignores",
            ],
        )

    def test_malformed_schema_does_not_block_actionable_feedback(self):
        with patch(
            "runtime.host_feedback.canonical_schema_status",
            return_value=(
                {},
                {
                    "path": "schemas/host_input_v2.example.json",
                    "violations": [
                        "canonical_schema_invalid_json:"
                        "line=2:column=3:char=4",
                    ],
                },
            ),
        ):
            payload = self.read(refusals=[{
                "input": "c.json",
                "reason": (
                    "ValueError: invalid_host_input:c.json:missing_research"
                ),
            }])
        self.assertEqual(payload["expected_input_shape"], {})
        self.assertEqual(
            payload["canonical_schema"]["violations"],
            ["canonical_schema_invalid_json:line=2:column=3:char=4"],
        )
        self.assertEqual(
            payload["refused"][0]["what_to_fix"][0]["code"],
            "missing_research",
        )

    def test_the_schema_is_omitted_on_a_clean_pass(self):
        self.assertIsNone(self.read()["expected_input_shape"])

    def test_only_the_most_recent_refusals_are_sent(self):
        """Six stale refusals were re-sent every cycle after the host had
        already corrected all of them. A refusal it has superseded is
        history, not feedback."""
        many = [{"input": f"c{i}.json",
                 "reason": f"ValueError: invalid_host_input:c{i}.json:missing_research"}
                for i in range(6)]
        payload = self.read(refusals=many)
        self.assertEqual(len(payload["refused"]), 3)
        self.assertEqual(payload["older_refusals_not_shown"], 3)
        self.assertEqual(payload["last_pass"]["refused"], 6)

    def test_recorded_refusals_are_history_not_current_failures(self):
        known = [{
            "input": "old.json",
            "reason": (
                "ValueError: invalid_host_input:old.json:missing_research"
            ),
            "first_seen_this_pass": False,
        }]

        payload = self.read(refusals=known)

        self.assertEqual(payload["last_pass"]["refused"], 0)
        self.assertEqual(payload["refused"], [])
        self.assertEqual(payload["older_refusals_not_shown"], 0)
        self.assertIsNone(payload["expected_input_shape"])
        self.assertEqual(payload["refusal_patterns"]["cycles_analyzed"], 1)
        self.assertEqual(payload["refusal_patterns"]["current_cycles"], 0)
        self.assertEqual(payload["refusal_patterns"]["historical_cycles"], 1)

    def test_mixed_pass_exposes_only_the_new_refusal(self):
        reason = "ValueError: invalid_host_input:{name}:missing_research"
        mixed = [
            {
                "input": "old.json",
                "reason": reason.format(name="old.json"),
                "first_seen_this_pass": False,
            },
            {
                "input": "new.json",
                "reason": reason.format(name="new.json"),
                "first_seen_this_pass": True,
            },
        ]

        payload = self.read(refusals=mixed)

        self.assertEqual(payload["last_pass"]["refused"], 1)
        self.assertEqual(
            [row["input"] for row in payload["refused"]],
            ["new.json"],
        )
        self.assertIsNotNone(payload["expected_input_shape"])
        self.assertEqual(payload["refusal_patterns"]["cycles_analyzed"], 2)
        self.assertEqual(payload["refusal_patterns"]["current_cycles"], 1)
        self.assertEqual(payload["refusal_patterns"]["historical_cycles"], 1)
        self.assertEqual(
            payload["refusal_patterns"]["counts_by_code"][
                "missing_research"
            ],
            2,
        )

    def test_refusal_patterns_count_cycles_not_duplicate_fields(self):
        repeated = (
            "ValueError: invalid_host_input:c.json:"
            "tool_manifest_actions_must_be_objects:one,"
            "tool_manifest_actions_must_be_objects:two"
        )
        summary = refusal_pattern_summary([
            {"input": "a.json", "reason": repeated},
            {"input": "b.json", "reason": repeated},
        ])
        self.assertEqual(
            summary["counts_by_code"]["tool_manifest_actions_must_be_objects"],
            2,
        )
        self.assertEqual(
            summary["repeated"][0]["latest_input"],
            "b.json",
        )
        self.assertEqual(summary["current_cycles"], 2)
        self.assertEqual(summary["historical_cycles"], 0)

    def test_it_is_written_even_when_nothing_was_refused(self):
        """A file that appears only on failure cannot be told from a stale one."""
        payload = self.read(accepted=[{"input": "a.json", "cycle_id": "c",
                                       "status": "completed",
                                       "decision_status": "wait"}])
        self.assertEqual(payload["last_pass"]["refused"], 0)
        self.assertEqual(payload["accepted"][0]["cycle_id"], "c")

    def test_decision_repetition_feedback_is_visible(self):
        repetition = {
            "latest_finalized_cycle_id": "cycle-prior",
            "latest_finalized_decision_status": "wait",
            "review_required_for_repeated_status": True,
            "recent_reviews": [],
            "not_shown": 0,
            "advisories": [],
        }
        payload = self.read(decision_repetition=repetition)
        self.assertEqual(payload["decision_repetition"], repetition)

    def test_the_feedback_file_is_not_itself_an_input(self):
        """The runner globs this directory; its own reply is not a cycle."""
        from .run_host_cycle import main
        write_feedback(self.dir, accepted=[], refusals=[], skipped=[])
        journal = self.dir / "audit.jsonl"
        code = main(["--input-dir", str(self.dir), "--journal", str(journal)])
        payload = load_read_model((self.dir / FEEDBACK_FILENAME))
        self.assertEqual(payload["last_pass"]["refused"], 0)
        self.assertEqual(code, 0)


class ParsingARefusalReasonTests(unittest.TestCase):

    def test_a_validation_reason_splits_into_its_codes(self):
        entries = parse_reason(
            "ValueError: invalid_host_input:x.json:missing_as_of,source_must_be_ibkr")
        self.assertEqual([e["code"] for e in entries],
                         ["missing_as_of", "source_must_be_ibkr"])

    def test_a_non_validation_reason_still_explains(self):
        entries = parse_reason(
            "ValueError: cannot_verify_input_unchanged:legacy.json: cycle was persisted")
        self.assertEqual(entries[0]["code"], "cannot_verify_input_unchanged")
        self.assertIn("NEW file", entries[0]["fix"])


class RelayAndMisplacedFileGuidanceTests(unittest.TestCase):
    """New refusal codes must explain themselves, same as any other."""

    def test_relay_pointer_invalid_names_every_reason_and_the_fix(self):
        for reason in (
            "shape", "sha_format", "commit_not_found", "multi_file",
            "path_mismatch", "path_not_top_level", "not_ancestor",
            "too_large", "conflicting_existing", "fetch_failed",
        ):
            entry = explain(f"relay_pointer_invalid:{reason}")
            with self.subTest(reason=reason):
                self.assertEqual(entry["code"], "relay_pointer_invalid")
                self.assertEqual(entry["detail"], reason)
                self.assertIn(reason, entry["means"])
                self.assertGreater(len(entry["fix"]), 20)

    def test_staging_file_misplaced_tells_the_host_to_use_top_level(self):
        entry = explain("staging_file_misplaced:candidates/x.semantic.json")
        self.assertEqual(entry["code"], "staging_file_misplaced")
        self.assertIn("host_staging/ top level", entry["fix"])

    def test_array_guard_not_unique_points_at_expected_item(self):
        entry = explain(
            "semantic_patch_invalid:array_guard_not_unique:"
            "/opportunity_updates/4/opportunity_id"
        )
        self.assertEqual(entry["code"], "semantic_patch_invalid")
        self.assertIn("expected_item", entry["fix"])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()


class TheValidatorEnforcesWhatItClaimsTests(unittest.TestCase):
    """The comment promised the conclusion carries the evidence that produced it.

    Only the presence of a non-empty list was ever checked, so a row with no
    question, no finding and the integer 1 as its sole tool call passed, then
    crashed the research handler mid-cycle after the portfolio stage had
    already been journaled.
    """

    def input_with(self, **over):
        import copy
        data = copy.deepcopy(CANONICAL_EXAMPLE)
        for key, value in over.items():
            data[key] = value
        return data

    def codes(self, data):
        return {c.split(":", 1)[0] for c in validate_input(data, "t.json")}

    def test_the_baseline_is_valid(self):
        self.assertEqual(validate_input(self.input_with(), "t.json"), [])

    def test_a_research_row_must_say_what_was_asked(self):
        data = self.input_with()
        data["research"][0].pop("question")
        self.assertIn("research_without_question", self.codes(data))

    def test_a_research_row_must_say_what_was_concluded(self):
        data = self.input_with()
        data["research"][0].pop("finding")
        self.assertIn("research_without_finding", self.codes(data))

    def test_a_tool_call_must_be_an_object(self):
        data = self.input_with()
        data["research"][0]["tool_calls"] = [1]
        self.assertIn("tool_call_not_an_object", self.codes(data))

    def test_a_tool_call_must_name_its_tool(self):
        data = self.input_with()
        data["research"][0]["tool_calls"][0].pop("tool")
        self.assertIn("tool_call_without_tool", self.codes(data))

    def test_a_tool_call_must_carry_a_result(self):
        """A call that returned nothing is not evidence."""
        data = self.input_with()
        data["research"][0]["tool_calls"][0].pop("result")
        self.assertIn("tool_call_without_result", self.codes(data))

    def test_an_empty_result_is_still_a_result(self):
        """{"orders": []} is a real answer and must not be refused."""
        data = self.input_with()
        data["research"][0]["tool_calls"][0]["result"] = {"orders": []}
        self.assertEqual(validate_input(data, "t.json"), [])

    def test_a_naive_timestamp_is_refused(self):
        """The 14:01 cycle executed with "2026-09-16 14:01:25" and no offset.

        datetime.fromisoformat accepts it, so the receipt is anchored to a
        moment that is ambiguous by the local offset. An observation time
        that cannot be placed is not an observation time.
        """
        data = self.input_with(as_of="2026-09-16 14:01:25")
        self.assertIn("as_of_without_timezone", self.codes(data))

    def test_an_offset_other_than_utc_is_accepted(self):
        """The requirement is that it can be placed, not that it is UTC."""
        data = self.input_with(as_of="2026-09-17T00:00:00+02:00")
        self.assertEqual(validate_input(data, "t.json"), [])

    def test_a_bare_date_is_still_refused_as_unparseable_or_naive(self):
        data = self.input_with(as_of="2026-09-16")
        self.assertTrue(
            {"as_of_without_timezone", "unparseable_as_of"} & self.codes(data))

    def test_an_unrecognised_decision_status_is_refused(self):
        """The executor silently rewrites an unknown status to "blocked", so
        accepting one records a decision the host did not make."""
        data = self.input_with()
        data["decision"]["status"] = "sell_everything"
        self.assertIn("decision_status_not_allowed", self.codes(data))

    def test_a_decision_must_carry_its_reasoning(self):
        data = self.input_with()
        data["decision"].pop("rationale")
        self.assertIn("decision_without_rationale", self.codes(data))

    def test_the_drifted_object_shaped_research_is_refused(self):
        """One shared tool_calls bag cannot show which evidence produced which
        finding, so it is refused rather than normalised."""
        data = self.input_with(research={"question": "x", "tool_calls": [
            {"tool": "IBKR", "call": "c", "result": {}}]})
        self.assertIn("missing_research", self.codes(data))

    def test_the_drifted_decision_field_names_are_refused(self):
        data = self.input_with(decision={"decision_status": "wait",
                                         "reasoning": "because"})
        self.assertIn("missing_decision", self.codes(data))


class SelfImprovementIsReachableFromTheCycleTests(unittest.TestCase):
    """The receipt reported {"status": "none"} no matter what the host sent.

    evaluate_mutation had no production caller at all, so the sandbox,
    measurement and evidence gates were exercised only by their own tests.
    A cycle where the host DID propose a mutation also reported "none", which
    is not a summary of the stage, it is a false one.
    """

    def proposal(self, **over):
        from .run_host_cycle import _MUTATION_FIELDS
        mutation = {field: f"value-for-{field}" for field in _MUTATION_FIELDS}
        mutation.update({"mutation_id": "m-1", "targets": ["runtime/x.py"],
                         "failure_ids": ["f-1"], "counter_metrics": ["cost"],
                         "sample_requirement": 30})
        mutation.update(over)
        return mutation

    def state(self, mutation, **kwargs):
        from .run_host_cycle import self_improvement_state
        return self_improvement_state({"mutation": mutation}, **kwargs)

    def test_no_proposal_is_still_none(self):
        self.assertEqual(self.state(None)["status"], "none")

    def test_a_proposal_is_not_reported_as_none(self):
        state = self.state(self.proposal())
        self.assertNotEqual(state["status"], "none")
        self.assertEqual(state["mutation_ids"], ["m-1"])

    def test_without_the_opt_in_no_verdict_is_implied(self):
        """Withheld must read as withheld, never as a pass."""
        state = self.state(self.proposal())
        self.assertEqual(state["status"], "proposed_not_evaluated")
        self.assertEqual(state["gates"]["candidate_execution"], "not_enabled")
        self.assertNotIn(state["status"], {"eligible", "promoted", "passed"})

    def test_the_opt_in_is_off_by_default(self):
        """Running model-proposed patches is the operator's decision.

        The sandbox is isolated, but measurement executes the candidate to
        compare it against baseline, so an unattended hourly loop must not
        acquire that behaviour merely because the stage was wired up.
        """
        import inspect
        from .run_host_cycle import self_improvement_state
        signature = inspect.signature(self_improvement_state)
        self.assertIs(signature.parameters["allow_execution"].default, False)

    def test_a_partial_proposal_is_refused(self):
        from .run_host_cycle import validate_mutation_block
        mutation = self.proposal()
        mutation.pop("rollback_condition")
        codes = validate_mutation_block({"mutation": mutation})
        self.assertIn("mutation_missing_field:rollback_condition", codes)

    def test_a_non_object_proposal_is_refused(self):
        from .run_host_cycle import validate_mutation_block
        self.assertEqual(validate_mutation_block({"mutation": "a patch"}),
                         ["mutation_not_an_object"])

    def test_omitting_a_proposal_is_not_an_error(self):
        from .run_host_cycle import validate_mutation_block
        self.assertEqual(validate_mutation_block({}), [])

    def test_the_receipt_actually_carries_the_proposal(self):
        """Testing the function is not testing the wiring.

        self_improvement_state can be perfectly correct while the receipt
        still hardcodes "none", which is the bug this closed.
        """
        import copy
        import tempfile
        from .run_host_cycle import _MUTATION_FIELDS, main
        directory = Path(tempfile.mkdtemp(prefix="sovereign-si-"))
        data = copy.deepcopy(CANONICAL_EXAMPLE)
        data["mutation"] = self.proposal()
        data["cycle_id"] = "cycle-si-wired"
        path = directory / "c.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        (directory / ".promotion_policy.json").write_text(
            json.dumps({"schema_version": 1, "legacy_files": []}),
            encoding="utf-8",
        )
        mark_promoted(path)
        journal_path = directory / "audit.jsonl"
        self.assertEqual(main(["--input-dir", str(directory),
                               "--journal", str(journal_path)]), 0)
        receipts = [json.loads(line) for line in
                    journal_path.read_text(encoding="utf-8").splitlines()]
        receipt = next(r for r in receipts if r["record_type"] == "cycle_receipt")
        state = receipt["payload"]["self_improvement"]
        self.assertEqual(state["status"], "proposed_not_evaluated")
        self.assertEqual(state["mutation_ids"], ["m-1"])
        self.assertEqual(
            state["proposal"]["record_id"],
            "mutation-proposal:m-1",
        )

    def test_proposal_is_durable_causal_finalized_and_idempotent(self):
        import copy
        import tempfile
        from .audit_store import AuditJournal
        from .run_host_cycle import _MUTATION_FIELDS, main
        from .self_improvement import (
            mutation_proposal_from_mapping,
            proposal_digest,
        )

        directory = Path(tempfile.mkdtemp(prefix="sovereign-si-audit-"))
        data = copy.deepcopy(CANONICAL_EXAMPLE)
        mutation = self.proposal()
        data["mutation"] = mutation
        data["cycle_id"] = "cycle-si-audit"
        path = directory / "c.json"
        path.write_text(
            json.dumps(data),
            encoding="utf-8",
        )
        (directory / ".promotion_policy.json").write_text(
            json.dumps({"schema_version": 1, "legacy_files": []}),
            encoding="utf-8",
        )
        mark_promoted(path)
        journal_path = directory / "audit.jsonl"
        journal = AuditJournal(journal_path)
        journal.append(
            record_id="failure-record:f-1",
            record_type="failure_record",
            agent="sovereign-host",
            payload={"failure_id": "f-1"},
        )

        with patch(
            "runtime.run_host_cycle.evaluate_proposed_mutation",
        ) as evaluate:
            self.assertEqual(main([
                "--input-dir",
                str(directory),
                "--journal",
                str(journal_path),
            ]), 0)
            first_count = len(journal.read())
            self.assertEqual(main([
                "--input-dir",
                str(directory),
                "--journal",
                str(journal_path),
            ]), 0)
            evaluate.assert_not_called()

        records = journal.read()
        self.assertEqual(len(records), first_count)
        proposal_records = [
            record for record in records
            if record["record_type"] == "mutation_proposal"
        ]
        self.assertEqual(len(proposal_records), 1)
        proposal_record = proposal_records[0]
        self.assertEqual(
            proposal_record["record_id"],
            "mutation-proposal:m-1",
        )
        self.assertEqual(
            proposal_record["caused_by"],
            [
                "cycle-receipt:cycle-si-audit",
                "failure-record:f-1",
            ],
        )
        proposal = mutation_proposal_from_mapping(mutation)
        for field in _MUTATION_FIELDS:
            self.assertEqual(
                proposal_record["payload"][field],
                mutation[field],
            )
        self.assertEqual(
            proposal_record["payload"]["proposal_digest"],
            proposal_digest(proposal),
        )
        self.assertEqual(
            proposal_record["payload"]["status"],
            "proposed_not_evaluated",
        )
        finalization = next(
            record for record in records
            if record["record_type"] == "cycle_finalization"
        )
        required = {
            row["record_id"]
            for row in finalization["payload"]["required_records"]
        }
        self.assertIn("mutation-proposal:m-1", required)
        feedback = load_read_model(
            (directory / "FEEDBACK.json"))
        durable = feedback["mutation_proposals"]
        self.assertEqual(durable["count"], 1)
        self.assertEqual(
            durable["items"][0]["proposal_digest"],
            proposal_digest(proposal),
        )
        self.assertIn(
            "not promotion records",
            durable["what_this_means"],
        )
        self.assertEqual(journal.validate()["chain_errors"], [])

    def test_invalid_proposal_blocks_before_receipt_or_execution(self):
        import copy
        import tempfile
        from .audit_store import AuditJournal
        from .run_host_cycle import main

        directory = Path(tempfile.mkdtemp(prefix="sovereign-si-invalid-"))
        data = copy.deepcopy(CANONICAL_EXAMPLE)
        data["mutation"] = self.proposal(targets=["SYSTEM.md"])
        data["cycle_id"] = "cycle-si-invalid"
        path = directory / "c.json"
        path.write_text(
            json.dumps(data),
            encoding="utf-8",
        )
        (directory / ".promotion_policy.json").write_text(
            json.dumps({"schema_version": 1, "legacy_files": []}),
            encoding="utf-8",
        )
        mark_promoted(path)
        journal_path = directory / "audit.jsonl"

        with patch(
            "runtime.run_host_cycle.evaluate_proposed_mutation",
        ) as evaluate:
            self.assertEqual(main([
                "--input-dir",
                str(directory),
                "--journal",
                str(journal_path),
            ]), 1)
            evaluate.assert_not_called()

        records = AuditJournal(journal_path).read()
        self.assertFalse(any(
            record["record_type"] == "cycle_receipt"
            for record in records
        ))
        self.assertFalse(any(
            record["record_type"] == "mutation_proposal"
            for record in records
        ))

    def test_validate_input_refuses_a_malformed_proposal(self):
        """The block check has to be reachable from the real entry point."""
        import copy
        data = copy.deepcopy(CANONICAL_EXAMPLE)
        data["mutation"] = "not an object"
        self.assertIn("mutation_not_an_object", validate_input(data, "t.json"))


class ARepeatedRefusalIsNotANewAlarmTests(unittest.TestCase):
    """A file the host cannot or will not fix sits in the directory forever.

    Counting it on every hourly pass made the exit code a permanent 1, which
    is the same as no alarm at all: nothing could distinguish "one old file is
    still bad" from "this cycle just broke". The refusal is still printed and
    still in the journal; it simply stops re-raising the alert.
    """

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="sovereign-repeat-"))
        self.journal = self.dir / "audit.jsonl"
        (self.dir / ".promotion_policy.json").write_text(
            json.dumps({"schema_version": 1, "legacy_files": []}),
            encoding="utf-8",
        )

    def write(self, name, **over):
        import copy
        data = copy.deepcopy(CANONICAL_EXAMPLE)
        data.update(over)
        path = self.dir / name
        path.write_text(json.dumps(data), encoding="utf-8")
        mark_promoted(path)

    def run_pass(self):
        from .run_host_cycle import main
        return main(["--input-dir", str(self.dir), "--journal", str(self.journal)])

    def test_a_new_refusal_raises_the_alarm(self):
        self.write("bad.json", decision={"status": "nonsense"})
        self.assertEqual(self.run_pass(), 1)

    def test_the_same_refusal_next_pass_does_not(self):
        self.write("bad.json", decision={"status": "nonsense"})
        self.assertEqual(self.run_pass(), 1)
        self.assertEqual(self.run_pass(), 0)
        self.assertEqual(self.run_pass(), 0)

    def test_a_changed_file_that_is_still_bad_is_news_again(self):
        """Different content is a different refusal, even under one name."""
        self.write("bad.json", decision={"status": "nonsense"})
        self.assertEqual(self.run_pass(), 1)
        self.write("bad.json", decision={"status": "also nonsense"})
        self.assertEqual(self.run_pass(), 1)

    def test_runtime_bookkeeping_is_not_mistaken_for_an_input(self):
        """pathlib's glob matches dotfiles, unlike a shell's.

        The truncation mark lives in the audit directory, which is the input
        directory in some configurations, and an unfiltered glob handed the
        executor its own state file and refused it as a malformed cycle.
        """
        (self.dir / ".high_water.json").write_text('{"records": 1}',
                                                   encoding="utf-8")
        self.write("good.json", cycle_id="cycle-not-confused")
        self.assertEqual(self.run_pass(), 0)

    def test_a_good_file_still_runs_alongside_a_known_bad_one(self):
        self.write("bad.json", decision={"status": "nonsense"})
        self.run_pass()
        self.write("good.json", cycle_id="cycle-good-one")
        self.assertEqual(self.run_pass(), 0)
        from .audit_store import AuditJournal
        from .run_host_cycle import already_persisted
        self.assertTrue(already_persisted(AuditJournal(self.journal),
                                          "cycle-good-one"))


class AnIdlePassSaysNothingNewTests(unittest.TestCase):
    """The scheduler committed a one-line change on every idle run.

    generated_at always differs, so rewriting the file unconditionally made
    the tree dirty every pass and the scheduler pushed a junk commit each
    time it ran and found nothing to do. That buries the real receipts, and
    it gets worse the more often the executor polls, which is exactly what
    you want to do when the producer's cadence is unknown.
    """

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="sovereign-quiet-"))

    def write(self, **kwargs):
        kwargs.setdefault("accepted", [])
        kwargs.setdefault("refusals", [])
        kwargs.setdefault("skipped", [])
        return write_feedback(self.dir, **kwargs)

    def test_an_unchanged_message_is_not_rewritten(self):
        path = self.write(skipped=["a.json"])
        first = path.read_text(encoding="utf-8")
        mtime = path.stat().st_mtime_ns
        self.write(skipped=["a.json"])
        self.assertEqual(path.read_text(encoding="utf-8"), first)
        self.assertEqual(path.stat().st_mtime_ns, mtime)

    def test_json_equivalent_tuple_does_not_rewrite_feedback(self):
        probes = {
            "contracts": {
                "instruction": {
                    "required_operations": ("create", "get"),
                },
            },
        }
        path = self.write(delivery_probes=probes)
        first = path.read_text(encoding="utf-8")
        mtime = path.stat().st_mtime_ns
        self.write(delivery_probes=probes)
        self.assertEqual(path.read_text(encoding="utf-8"), first)
        self.assertEqual(path.stat().st_mtime_ns, mtime)

    def test_a_real_change_still_lands(self):
        path = self.write(skipped=["a.json"])
        first = path.read_text(encoding="utf-8")
        self.write(accepted=[{"input": "b.json", "cycle_id": "c",
                              "status": "completed", "decision_status": "wait"}])
        self.assertNotEqual(path.read_text(encoding="utf-8"), first)

    def test_a_corrupt_existing_file_is_replaced_rather_than_trusted(self):
        path = self.dir / FEEDBACK_FILENAME
        path.write_text("{not json", encoding="utf-8")
        self.write(skipped=["a.json"])
        self.assertEqual(load_read_model(path)
                         ["last_pass"]["already_persisted"], 1)


class HostFeedbackStagingCompositionTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="feedback-composition-"))
        self.host_input = self.root / "host_input"
        self.host_staging = self.root / "host_staging"
        self.host_input.mkdir()
        self.host_staging.mkdir()

    def write(self, **kwargs):
        kwargs.setdefault("accepted", [])
        kwargs.setdefault("refusals", [])
        kwargs.setdefault("skipped", [])
        return write_feedback(self.host_input, **kwargs)

    def write_staging(self, value):
        (self.host_staging / FEEDBACK_FILENAME).write_text(
            json.dumps(value),
            encoding="utf-8",
        )

    def test_clean_staging_refresh_does_not_erase_runtime_blocker(self):
        reason = "ValueError: invalid_host_input:new.json:missing_research"
        self.write(refusals=[{"input": "new.json", "reason": reason}])
        before = load_read_model(self.host_input / FEEDBACK_FILENAME)
        self.write_staging({
            "refused": [], "retry_contract": None,
            "last_validation": {"checked": ["new.semantic.json"], "refused": 0},
        })

        value = load_read_model(self.write(refresh_only=True))

        self.assertEqual(value["execution_blockers"], before["execution_blockers"])
        self.assertEqual(value["last_pass"]["refused"], 1)
        self.assertEqual(value["refused"][0]["input"], "new.json")
        self.assertEqual(value["last_validation"]["refused"], 0)
        self.assertEqual(value["last_execution_at"], before["last_execution_at"])

    def test_executor_preserves_actionable_staging_retry(self):
        retry_contract = {
            "mode": "repair_refused_candidate",
            "refused_input": "cycle-v42.json",
            "patch_base": {"input": "cycle-v24.json"},
            "required_corrections": ["research_question_missing"],
        }
        expected_shape = {"cycle_id": "unique-cycle-id"}
        self.write_staging({
            "refused": [{
                "input": "cycle-v42.json",
                "reason": "research_question_missing",
                "candidate_id": "v42",
                "what_to_fix": ["supply a current research question"],
            }],
            "retry_contract": retry_contract,
            "expected_input_shape": expected_shape,
            "last_validation": {"checked": ["cycle-v42.json"], "refused": 1},
        })

        value = load_read_model(self.write(
            reliability={"candidate_attempts": {"total": 42}},
        ))

        self.assertEqual(value["retry_contract"], retry_contract)
        self.assertEqual(value["expected_input_shape"], expected_shape)
        self.assertEqual(value["refused"][0]["candidate_id"], "v42")
        self.assertEqual(value["last_pass"]["refused"], 1)
        self.assertEqual(
            value["reliability"]["candidate_attempts"]["total"],
            42,
        )

    def test_clean_staging_validation_clears_previous_retry(self):
        self.write_staging({
            "refused": [{"input": "cycle-v42.json", "reason": "invalid"}],
            "retry_contract": {"refused_input": "cycle-v42.json"},
            "expected_input_shape": {"cycle_id": "unique-cycle-id"},
        })
        self.write()
        self.write_staging({
            "refused": [],
            "retry_contract": None,
            "expected_input_shape": None,
            "last_validation": {"checked": ["cycle-v43.json"], "refused": 0},
        })

        value = load_read_model(self.write(
            reliability={"candidate_attempts": {"total": 43}},
        ))

        self.assertEqual(value["refused"], [])
        self.assertIsNone(value["retry_contract"])
        self.assertIsNone(value["expected_input_shape"])
        self.assertEqual(value["last_pass"]["refused"], 0)

    def test_malformed_staging_feedback_does_not_erase_retry(self):
        self.write_staging({
            "refused": [{"input": "cycle-v42.json", "reason": "invalid"}],
            "retry_contract": {"refused_input": "cycle-v42.json"},
        })
        self.write()
        (self.host_staging / FEEDBACK_FILENAME).write_text(
            "{not-json",
            encoding="utf-8",
        )

        value = load_read_model(self.write(
            reliability={"candidate_attempts": {"total": 43}},
        ))

        self.assertEqual(
            value["retry_contract"]["refused_input"],
            "cycle-v42.json",
        )
        self.assertEqual(value["refused"][0]["input"], "cycle-v42.json")

    def test_absent_staging_does_not_preserve_plain_executor_refusal(self):
        self.write(refusals=[{
            "input": "old.json",
            "reason": "ValueError: invalid_host_input:old.json:missing_as_of",
        }])

        value = load_read_model(self.write(
            reliability={"candidate_attempts": {"total": 1}},
        ))

        self.assertEqual(value["refused"], [])
        self.assertEqual(value["last_pass"]["refused"], 0)


class TheFallbackLeavesFreshInputsAloneTests(unittest.TestCase):
    """Two executors, one append-only hash chain.

    Two writers picking the same parent is how this journal forks
    irreversibly, and it has happened here before. The fallback therefore
    only ever touches inputs the primary executor has already had its chance
    at: a minimum age means the local agent, which polls every ten minutes,
    always gets first refusal, and the fallback sees only what the laptop was
    asleep for.
    """

    def repo_with_input(self, name="c.json", *, age_days=0):
        import copy
        import subprocess
        import tempfile
        root = Path(tempfile.mkdtemp(prefix="sovereign-age-"))
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(["git", "config", "user.email", "t@example.com"],
                       cwd=root, check=True)
        subprocess.run(["git", "config", "user.name", "t"], cwd=root, check=True)
        inputs = root / "host_input"
        inputs.mkdir()
        (inputs / ".promotion_policy.json").write_text(
            json.dumps({"schema_version": 1, "legacy_files": []}),
            encoding="utf-8",
        )
        data = copy.deepcopy(CANONICAL_EXAMPLE)
        data["cycle_id"] = "cycle-age-test"
        path = inputs / name
        path.write_text(json.dumps(data), encoding="utf-8")
        mark_promoted(path)
        env = None
        if age_days:
            from datetime import datetime, timedelta, timezone
            when = (datetime.now(timezone.utc)
                    - timedelta(days=age_days)).isoformat()
            env = {"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
        subprocess.run(["git", "add", "-A"], cwd=root, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "input"], cwd=root,
                       check=True, env={**__import__("os").environ, **(env or {})})
        return root, inputs

    def run_pass(self, inputs, journal, min_age):
        from .run_host_cycle import main
        return main(["--input-dir", str(inputs), "--journal", str(journal),
                     "--min-input-age-minutes", str(min_age)])

    def test_a_fresh_input_is_left_to_the_primary_executor(self):
        root, inputs = self.repo_with_input()
        journal = root / "audit.jsonl"
        self.run_pass(inputs, journal, 20)
        from .audit_store import AuditJournal
        from .run_host_cycle import already_persisted
        self.assertFalse(already_persisted(AuditJournal(journal),
                                           "cycle-age-test"))

    def test_an_input_the_primary_never_took_is_executed(self):
        root, inputs = self.repo_with_input(age_days=1)
        journal = root / "audit.jsonl"
        self.run_pass(inputs, journal, 20)
        from .audit_store import AuditJournal
        from .run_host_cycle import already_persisted
        self.assertTrue(already_persisted(AuditJournal(journal),
                                          "cycle-age-test"))

    def test_the_gate_is_off_by_default(self):
        """The primary executor must not defer to anyone."""
        root, inputs = self.repo_with_input()
        journal = root / "audit.jsonl"
        self.run_pass(inputs, journal, 0)
        from .audit_store import AuditJournal
        from .run_host_cycle import already_persisted
        self.assertTrue(already_persisted(AuditJournal(journal),
                                          "cycle-age-test"))

    def test_an_unmeasurable_age_does_not_strand_the_input(self):
        """Outside a git repo there is no commit time.

        Refusing to execute on the strength of an age nobody could measure
        would leave the input undrained forever, which is worse than the race
        the gate exists to prevent.
        """
        import tempfile
        from .run_host_cycle import input_age_minutes
        loose = Path(tempfile.mkdtemp(prefix="sovereign-nogit-")) / "x.json"
        loose.write_text("{}", encoding="utf-8")
        self.assertIsNone(input_age_minutes(loose))


@pytest.mark.usefixtures("cached_head_export")
class TheOptInPathIsActuallyExercisedTests(unittest.TestCase):
    """This shipped raising TypeError on the first line of real work.

    Every test asserted the DEFAULT (allow_execution=False), so the branch
    that does the work was never once executed: run_candidate was called
    without repo_root, measure_candidate without repo_root, load_tasks
    without a path, and evaluate_mutation without sandbox_passed. Four
    signature errors behind one untested flag.

    Testing a function and testing the wiring are different things, which is
    the same lesson that put self_improvement_state here in the first place.
    """

    PATCH = ("--- a/runtime/scratch_probe.py\n"
             "+++ b/runtime/scratch_probe.py\n"
             "@@ -0,0 +1 @@\n"
             "+PROBE = 1\n")

    @classmethod
    def proposal(cls, **over):
        from .run_host_cycle import _MUTATION_FIELDS
        mutation = {field: f"v-{field}" for field in _MUTATION_FIELDS}
        mutation.update({
            "mutation_id": "m-optin", "targets": ["runtime/scratch_probe.py"],
            "failure_ids": ["f1"], "counter_metrics": ["cost"],
            "sample_requirement": 30, "patch": cls.PATCH,
            "created_at": "2026-09-16T00:00:00Z"})
        mutation.update(over)
        return mutation

    @staticmethod
    @lru_cache(maxsize=2)
    def _default_state_at_head(head):
        from .run_host_cycle import self_improvement_state
        mutation = TheOptInPathIsActuallyExercisedTests.proposal()
        return self_improvement_state(
            {"mutation": mutation}, allow_execution=True,
        )

    def state(self, **over):
        from .run_host_cycle import self_improvement_state
        if not over:
            root = Path(__file__).resolve().parents[1]
            head = subprocess.run(
                ["git", "-C", str(root), "rev-parse", "HEAD"],
                check=True, capture_output=True, text=True,
            ).stdout.strip()
            return copy.deepcopy(self._default_state_at_head(head))
        return self_improvement_state({"mutation": self.proposal(**over)},
                                      allow_execution=True)

    def test_the_opt_in_path_does_not_crash(self):
        state = self.state()
        self.assertNotEqual(state["status"], "evaluation_failed",
                            f"opt-in path errored: {state.get('note')}")

    def test_it_reaches_a_real_verdict_with_a_real_reason(self):
        state = self.state()
        self.assertIn(state["status"],
                      {"eligible", "testing", "rejected"})
        self.assertTrue(str(state["note"]).strip())
        self.assertEqual(state["mutation_ids"], ["m-optin"])

    def test_the_sandbox_actually_ran(self):
        """The gates must report a real sandbox outcome, not a placeholder."""
        self.assertIn(self.state()["gates"].get("sandbox"),
                      {"passed", "failed"})

    def test_a_cached_verdict_is_private_to_its_test(self):
        state = self.state()
        state["gates"]["sandbox"] = "changed"
        self.assertIn(self.state()["gates"]["sandbox"], {"passed", "failed"})

    def test_a_bad_patch_does_not_take_the_cycle_down(self):
        """A proposal is optional extra work attached to a cycle.

        The sandbox refusing it says something about the proposal and nothing
        about the portfolio observation or the decision, so letting it
        propagate would refuse the whole input over a bad patch.
        """
        state = self.state(patch="")
        self.assertEqual(state["status"], "evaluation_failed")
        self.assertIn("empty_patch", state["note"])
        self.assertEqual(state["gates"]["candidate_execution"], "errored")


class AMalformedFileGetsActionableFeedbackTests(unittest.TestCase):
    """The host was told its own bad JSON was a runtime defect to report.

    parse_reason only understood validation codes, so an exception string
    fell through to the unknown-code branch. That is both wrong and
    unactionable on the single most likely thing to go wrong: the host emits
    JSON by hand, and a trailing comma is the classic way to get this.
    """

    REASON = ("JSONDecodeError: Expecting property name enclosed in double "
              "quotes: line 116 column 9 (char 11619)")

    def test_it_is_named_as_malformed_json(self):
        self.assertEqual(parse_reason(self.REASON)[0]["code"], "malformed_json")

    def test_it_does_not_blame_the_runtime(self):
        entry = parse_reason(self.REASON)[0]
        self.assertNotIn("runtime defect", entry["fix"])

    def test_it_names_the_usual_causes(self):
        fix = parse_reason(self.REASON)[0]["fix"]
        self.assertIn("trailing comma", fix)

    def test_the_parser_location_is_preserved(self):
        """Without the line and column the host cannot find the problem."""
        self.assertIn("line 116", parse_reason(self.REASON)[0]["detail"])

    def test_extra_data_guidance_explains_an_early_root_close(self):
        fix = REFUSAL_GUIDANCE["malformed_json"]["fix"]
        self.assertIn("Extra data", fix)
        self.assertIn("open_depth=0", fix)
        self.assertIn("tool_manifest_report", fix)
        self.assertIn("tool_provenance", fix)

    def test_revisit_guidance_says_reuse_exact_ledger_ids(self):
        # trigger_id/target_missing_information_id must match an id the
        # ledger already has -- the builder overlay carries forward
        # unstated identity/thesis/research_state fields, but it never
        # invents a revisit target, so the host needs this spelled out.
        fix = REFUSAL_GUIDANCE["opportunity_revisit_invalid"]["fix"]
        self.assertIn("exact id already recorded in the ledger", fix)
        self.assertIn("never invent a new one", fix)

    def test_validation_reasons_still_parse_normally(self):
        entries = parse_reason(
            "ValueError: invalid_host_input:x.json:missing_as_of")
        self.assertEqual([e["code"] for e in entries], ["missing_as_of"])


ACCEPTED_ROW = {"input": "one.json", "cycle_id": "cycle-1",
                "status": "completed", "decision_status": "wait"}


class RefreshFeedbackOnlyPreservesExecutionResultsTests(unittest.TestCase):
    def test_first_execution_after_refresh_records_execution_time(self):
        with tempfile.TemporaryDirectory(prefix="first-execution-") as tmp:
            root = Path(tmp)
            path = write_feedback(
                root, accepted=[], refusals=[], skipped=[], refresh_only=True,
            )
            self.assertIsNone(load_read_model(path)["last_execution_at"])
            write_feedback(root, accepted=[ACCEPTED_ROW], refusals=[],
                           skipped=[])
            self.assertIsNotNone(load_read_model(path)["last_execution_at"])

    def test_a_pass_that_ran_nothing_keeps_the_execution_time(self):
        """2026-10-31: a pass whose 235 inputs were all persisted already
        wrote last_execution_at as its own clock, with admission a cycle
        from hours before."""
        with tempfile.TemporaryDirectory(prefix="idle-pass-") as tmp:
            root = Path(tmp)
            path = write_feedback(root, accepted=[ACCEPTED_ROW], refusals=[],
                                  skipped=[])
            ran = load_read_model(path)["last_execution_at"]
            for _ in range(2):
                write_feedback(root, accepted=[], refusals=[],
                               skipped=["one.json"])
                idle = load_read_model(path)
                self.assertEqual(idle["last_execution_at"], ran)
                self.assertEqual(idle["last_pass"]["already_persisted"], 1)
                self.assertGreater(idle["generated_at"], ran)
            # A refusal or an incomplete execution is a pass that ran.
            for extra in ({"refusals": [{
                    "input": "bad.json",
                    "reason": "ValueError: invalid_host_input:bad.json:"
                              "missing_research"}]},
                          {"incomplete_executions": [{
                              "input": "one.json", "cycle_id": "cycle-1"}]}):
                before = load_read_model(path)["last_execution_at"]
                write_feedback(root, **{"accepted": [], "refusals": [],
                                        "skipped": [], **extra})
                self.assertGreater(
                    load_read_model(path)["last_execution_at"], before)

    def test_an_idle_pass_with_no_execution_recorded_stays_unknown(self):
        with tempfile.TemporaryDirectory(prefix="never-ran-") as tmp:
            root = Path(tmp)
            path = write_feedback(root, accepted=[], refusals=[],
                                  skipped=["one.json"])
            first = load_read_model(path)
            self.assertIsNone(first["last_execution_at"])
            # Nothing changed: the file is not written again.
            write_feedback(root, accepted=[], refusals=[],
                           skipped=["one.json"])
            self.assertEqual(load_read_model(path)["generated_at"],
                             first["generated_at"])

    def test_blockers_are_bounded_and_clear_after_a_clean_execution(self):
        with tempfile.TemporaryDirectory(prefix="blocked-feedback-") as tmp:
            root = Path(tmp)
            rows = [
                {
                    "input": f"bad-{index}.json",
                    "reason": (
                        f"ValueError: invalid_host_input:bad-{index}.json:"
                        "missing_research"
                    ),
                    "first_seen_this_pass": False,
                }
                for index in range(6)
            ]
            path = write_feedback(root, accepted=[], refusals=rows, skipped=[])
            blocked = load_read_model(path)
            self.assertEqual(blocked["refused"], [])
            self.assertEqual(blocked["execution_blockers"]["count"], 6)
            self.assertEqual(
                [row["input"] for row in blocked["execution_blockers"]["recent"]],
                ["bad-3.json", "bad-4.json", "bad-5.json"],
            )
            self.assertEqual(
                blocked["execution_blockers"]["recent"][0]["what_to_fix"][0]["code"],
                "missing_research",
            )

            write_feedback(root, accepted=[], refusals=[], skipped=[])
            clean = load_read_model(path)
            self.assertEqual(clean["execution_blockers"], {"count": 0, "recent": []})

    def test_blocker_explains_a_repeated_code_once_without_losing_details(self):
        with tempfile.TemporaryDirectory(prefix="blocker-dedup-") as tmp:
            code = "tool_manifest_missing_known_ibkr_action"
            row = {
                "input": "bad.json",
                "reason": (
                    "ValueError: invalid_host_input:bad.json:"
                    f"{code}:create alert,{code}:delete alert,missing_research"
                ),
                "first_seen_this_pass": False,
            }
            path = write_feedback(
                Path(tmp), accepted=[], refusals=[row], skipped=[])
            fixes = load_read_model(path)[
                "execution_blockers"]["recent"][0]["what_to_fix"]
            self.assertEqual(
                [(fix["code"], fix.get("detail")) for fix in fixes],
                [
                    (entry["code"], entry.get("detail"))
                    for entry in parse_reason(row["reason"])
                ],
            )
            self.assertEqual(
                [("means" in fix, "fix" in fix) for fix in fixes],
                [(True, True), (False, False), (True, True)],
            )

    def test_blocker_keeps_same_code_overrides_and_reexplains_after_a_change(self):
        from .host_feedback import _compact_execution_blockers

        base = {"code": "synthetic", "means": "Source mismatch", "fix": "First fix"}
        entries = [
            {**base, "detail": "first"},
            {**base, "detail": "second"},
            {**base, "detail": "third", "fix": "Override fix"},
            {**base, "detail": "fourth"},
            {**base, "detail": "fifth", "recorded_deletion": {"proof": "synthetic"}},
        ]
        result = _compact_execution_blockers({"recent": [{"what_to_fix": entries}]})
        fixes = result["recent"][0]["what_to_fix"]
        self.assertEqual([row["detail"] for row in fixes],
                         [row["detail"] for row in entries])
        self.assertEqual([row.get("fix") for row in fixes],
                         ["First fix", None, "Override fix", "First fix", "First fix"])
        self.assertEqual(fixes[-1]["recorded_deletion"], entries[-1]["recorded_deletion"])
        self.assertEqual(entries[1]["fix"], "First fix")

    def test_executor_feedback_copies_recurrence_counts_not_identities(self):
        with tempfile.TemporaryDirectory(prefix="recurrence-copy-") as tmp:
            staging = Path(tmp) / "host_staging"
            inputs = Path(tmp) / "host_input"
            staging.mkdir()
            inputs.mkdir()
            recurrence = {
                "candidate_ids_by_code": {"missing_as_of": ["a@sha256:1"]},
                "inputs_by_code": {"missing_as_of": ["a.json"]},
                "counts_by_code": {"missing_as_of": 4},
                "input_counts_by_code": {"missing_as_of": 2},
                "repeated": [{
                    "code": "missing_as_of",
                    "occurrences": 4,
                    "latest_input": "a.json",
                    "latest_candidate_id": "a@sha256:1",
                }],
            }
            (staging / FEEDBACK_FILENAME).write_text(json.dumps({
                "retry_contract": None,
                "refusal_recurrence": recurrence,
            }))
            path = write_feedback(inputs, accepted=[], refusals=[], skipped=[])
            copied = load_read_model(path)["refusal_recurrence"]
            self.assertNotIn("candidate_ids_by_code", copied)
            self.assertNotIn("inputs_by_code", copied)
            for key in ("counts_by_code", "input_counts_by_code", "repeated"):
                self.assertEqual(copied[key], recurrence[key])
            self.assertIn("host_staging/FEEDBACK.json", copied["identities_in"])

    def test_refresh_without_execution_has_unknown_execution_time(self):
        with tempfile.TemporaryDirectory(prefix="unknown-execution-") as tmp:
            path = write_feedback(
                Path(tmp), accepted=[], refusals=[], skipped=[], refresh_only=True,
            )
            value = load_read_model(path)
            self.assertIsNone(value["last_execution_at"])

    def test_full_execution_writes_accepted_and_timestamps(self):
        with tempfile.TemporaryDirectory(prefix="refresh-test-") as tmp:
            input_dir = Path(tmp) / "host_input"
            input_dir.mkdir()
            write_feedback(
                input_dir,
                accepted=[{"input": "one.json", "cycle_id": "cycle-1",
                           "status": "completed", "decision_status": "wait"}],
                refusals=[],
                skipped=[],
            )
            data = load_read_model((input_dir / FEEDBACK_FILENAME))
            self.assertEqual(data["last_pass"]["accepted"], 1)
            self.assertEqual(data["last_pass"]["refused"], 0)
            self.assertIsNotNone(data["last_execution_at"])

    def test_refresh_only_preserves_execution_results(self):
        with tempfile.TemporaryDirectory(prefix="refresh-test-") as tmp:
            input_dir = Path(tmp) / "host_input"
            input_dir.mkdir()
            write_feedback(
                input_dir,
                accepted=[{"input": "one.json", "cycle_id": "cycle-1",
                           "status": "completed", "decision_status": "wait"}],
                refusals=[],
                skipped=["prior.json"],
            )
            before = load_read_model((input_dir / FEEDBACK_FILENAME))
            write_feedback(
                input_dir,
                accepted=[], refusals=[], skipped=[],
                refresh_only=True,
                worker_lead_test={"due": True, "primary_record_ids": ["worker-one"]},
            )
            data = load_read_model((input_dir / FEEDBACK_FILENAME))
            self.assertEqual(data["last_pass"], before["last_pass"])
            self.assertEqual(data["accepted"], before["accepted"])
            self.assertEqual(data["last_execution_at"], before["last_execution_at"])
            self.assertEqual(data["worker_lead_test"]["primary_record_ids"], ["worker-one"])


class HostFeedbackScheduleContractAndOrderingTests(unittest.TestCase):
    """Regression tests for issue #416: write_feedback mechanically projects
    runs/SCHEDULE.json into a top-level ``schedule_contract``, and orders
    the output so the host's immediate-action fields are read before the
    read models -- ``retry_contract`` previously landed at byte offset
    ~361K in a ~930 KB file because it is only known after the dict literal
    below is built (merged in from staged validation feedback).
    """

    def setUp(self):
        self.root = Path(
            tempfile.mkdtemp(prefix="feedback-schedule-contract-")
        )
        self.host_input = self.root / "host_input"
        self.host_staging = self.root / "host_staging"
        self.host_input.mkdir()
        self.host_staging.mkdir()
        (self.root / "runs").mkdir()
        (self.root / "runs" / "SCHEDULE.json").write_text(
            json.dumps({
                "schema_version": 1,
                "enabled": True,
                "task_id": "Sovereign Research IBKR hourly v2",
                "task_name": "Sovereign Research IBKR hourly v2",
                "timezone": "Europe/Prague",
                "cadence_minutes": 60,
                "anchor_at": "2026-09-20T12:57:00+00:00",
                "grace_minutes": 30,
                "source_max_age_minutes": 30,
                "accounting_window_hours": 48,
                "min_workflow_version": 2,
                "effective_core_commit": "a" * 40,
                "effective_host_input_schema_version": 1,
                "effective_prompt_sha256": "b" * 64,
            }),
            encoding="utf-8",
        )

    def write(self, **kwargs):
        kwargs.setdefault("accepted", [])
        kwargs.setdefault("refusals", [])
        kwargs.setdefault("skipped", [])
        return write_feedback(self.host_input, **kwargs)

    def test_schedule_contract_matches_schedule_json(self):
        value = load_read_model(self.write())

        self.assertEqual(value["schedule_contract"], {
            "task_id": "Sovereign Research IBKR hourly v2",
            "timezone": "Europe/Prague",
            "anchor_at": "2026-09-20T12:57:00+00:00",
            "cadence_minutes": 60,
            "grace_minutes": 30,
            "source_max_age_minutes": 30,
        })

    def test_the_hosts_feedback_carries_the_run_note_contract(self):
        from .feedback_diet import host_feedback
        from .run_notes import FEEDBACK_SECTION

        value = host_feedback(load_read_model(self.write()))
        self.assertEqual(value["run_note"], FEEDBACK_SECTION)
        self.assertEqual(value["run_note"]["path"],
                         "host_staging/run_notes/<cycle_id>.json")

    def test_staging_receipt_guides_to_templates_and_preserves_note_fallback(self):
        from .host_feedback import write_validation_feedback, refresh_validation_feedback
        from .run_notes import FEEDBACK_SECTION

        path = write_validation_feedback(self.host_staging, checked=[], refusals=[])
        value = json.loads(path.read_text())
        self.assertEqual(value["run_note"], FEEDBACK_SECTION)
        self.assertIn("host_input/FEEDBACK.json", value["read_this_first"])
        self.assertIn("not a candidate template", value["read_this_first"])
        self.assertNotIn("next_candidate_template", value)
        del value["run_note"]
        path.write_text(json.dumps(value))
        refresh_validation_feedback(self.host_staging, refusal_history=[])
        self.assertEqual(json.loads(path.read_text())["run_note"], FEEDBACK_SECTION)

    def test_retry_prefix_precedes_guidance_and_large_validation_lists(self):
        from .host_feedback import write_validation_feedback, refresh_validation_feedback

        path = write_validation_feedback(
            self.host_staging,
            checked=[f"synthetic-input-{index}.json" for index in range(100)],
            refusals=[],
        )
        for refresh in (False, True):
            if refresh:
                value = json.loads(path.read_text())
                value["read_this_first"] = "Synthetic guidance. " * 1000
                value["retry_contract"] = value.pop("retry_contract")
                path.write_text(json.dumps(value))
                refresh_validation_feedback(self.host_staging, refusal_history=[])
            text = path.read_text()
            offset = text.index('\n  "retry_contract":')
            self.assertLess(offset, 1024)
            for key in ("read_this_first", "last_validation", "run_note"):
                self.assertLess(offset, text.index(f'\n  "{key}":'))

    def test_call_shapes_moved_from_brief_survive_host_feedback_diet(self):
        from .feedback_diet import host_feedback
        from .host_feedback import HOST_HELPER_ASSEMBLY_TEXT

        template = {"instructions": "Fill the template."}
        value = host_feedback(load_read_model(self.write(next_candidate_template=template)))
        self.assertIn(HOST_HELPER_ASSEMBLY_TEXT, value["next_candidate_template"]["instructions"])
        self.assertEqual(template, {"instructions": "Fill the template."})

    def test_call_accounting_and_trade_read_guidance_reach_the_host(self):
        from .feedback_diet import host_feedback

        archives = self.host_staging / "accepted_sources"
        archives.mkdir(exist_ok=True)
        source = {
            "cycle_id": "cycle-20261101T120000Z-synthetic",
            "research_call_count": 0,
            "research": [{"tool_calls": [{
                "tool_call_id": "synthetic-research", "tool": "Web",
                "call": {"action": "search", "arguments": {}},
            }]}],
        }
        (archives / ("cycle-synthetic.semantic-" + "a" * 64 + ".json")).write_text(
            json.dumps(source))
        (self.root / "prompts").mkdir(exist_ok=True)
        (self.root / "prompts" / "host-task.md").write_text("At most 20 research calls.")
        value = host_feedback(load_read_model(self.write(
            next_candidate_template={"instructions": "Fill the template."},
        )))
        accounting = value["research_call_accounting"]
        self.assertEqual(accounting["evidenced_lookup_units"], 1)
        self.assertEqual(accounting["budget"], 20)
        self.assertEqual(accounting["warnings"],
                         ["reported_research_call_count_differs_from_evidence"])
        instructions = value["next_candidate_template"]["instructions"]
        self.assertIn("later empty response", instructions)
        self.assertIn("own arguments and observed_at", instructions)
        self.assertIn("warnings, never admission refusals", instructions)

    def test_absent_schedule_json_yields_null_schedule_contract(self):
        (self.root / "runs" / "SCHEDULE.json").unlink()

        value = load_read_model(self.write())

        self.assertIsNone(value["schedule_contract"])

    def test_priority_keys_appear_first_before_any_read_model(self):
        (self.host_staging / FEEDBACK_FILENAME).write_text(json.dumps({
            "refused": [{"input": "cycle-v42.json", "reason": "invalid"}],
            "retry_contract": {"refused_input": "cycle-v42.json"},
        }), encoding="utf-8")

        value = load_read_model(self.write(
            refusals=[{
                "input": "cycle-v42.json",
                "reason": "ValueError: invalid_host_input:cycle-v42.json:x",
            }],
        ))

        keys = list(value.keys())
        required_order = [
            "read_this_first", "refused", "incomplete_executions",
            "retry_contract", "schedule_contract", "next_candidate_template",
        ]
        positions = [keys.index(key) for key in required_order]
        self.assertEqual(positions, sorted(positions))
        read_model_first_position = min(
            keys.index(key) for key in (
                "open_recommendations", "strategy_coverage",
                "source_coverage", "opportunity_ledger",
            )
        )
        self.assertLess(max(positions), read_model_first_position)


class LatestReceiptOutcomeTests(unittest.TestCase):
    """The host cannot read the audit journal, so FEEDBACK must say whether
    the latest cycle completed and finalized."""

    @staticmethod
    def _receipt(cycle_id):
        return {
            "record_id": f"cycle-receipt:{cycle_id}",
            "record_type": "cycle_receipt",
            "payload": {
                "cycle_id": cycle_id,
                "status": "completed",
                "evidence_completeness": "complete",
            },
        }

    def test_reports_finalized_latest_cycle(self):
        from .cycle_finalization import finalization_record_id
        from .host_feedback import admission_feedback

        records = [
            self._receipt("cycle-a"),
            {"record_id": finalization_record_id("cycle-a"),
             "record_type": "cycle_finalization", "payload": {}},
        ]

        section = admission_feedback(records)

        self.assertEqual(section["cycle_id"], "cycle-a")
        self.assertEqual(section["receipt_status"], "completed")
        self.assertEqual(section["evidence_completeness"], "complete")
        self.assertTrue(section["finalized"])

    def test_reports_unfinalized_latest_cycle(self):
        from .host_feedback import admission_feedback

        section = admission_feedback([self._receipt("cycle-b")])

        self.assertFalse(section["finalized"])

    def test_exposes_intended_retained_and_quarantined_counts(self):
        """N6: FEEDBACK shows what the host sent next to what was kept."""
        from .host_feedback import admission_feedback

        receipt = self._receipt("cycle-c")
        receipt["payload"]["admission_retained"] = {
            "opportunity_updates": {"intended": 3, "retained": 2},
        }
        receipt["payload"]["admission_quarantine"] = [{
            "action": "dropped:opportunity_updates[1]",
            "code": "opportunity_research_state_invalid",
            "error": "opportunity_research_state_invalid:1:next_question_id",
        }]

        section = admission_feedback([receipt])

        self.assertEqual(section["intended"], {"opportunity_updates": 3})
        self.assertEqual(
            section["retained"],
            {"opportunity_updates": {"intended": 3, "retained": 2}},
        )
        self.assertEqual(len(section["quarantined"]), 1)
        self.assertEqual(admission_feedback([])["intended"], {})
