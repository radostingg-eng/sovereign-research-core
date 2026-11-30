import hashlib
import json
import pathlib
import re
import tempfile
import unittest
from unittest.mock import patch

from .profile_paths import code_root
from .accepted_inputs import input_fingerprint
from .host_publication import (
    content_sha256,
    marker_path,
    verify_canonical_inputs,
)
from .opportunity_ledger import (
    identity_fingerprint,
    soft_identity_fingerprint,
)
from .admission_policy import classify_error
from .refusal_audit import retry_lineage_errors
from .option_tick import OFF_TICK_CODE
from .roll_expiry import UNSTATED_CODE
from .run_host_cycle import validate_input
from .staged_intake import (
    StagingIntakeInfrastructureError,
    _correction_targets,
    _retry_targets,
    _retry_preflight_codes_for_value,
    _target_satisfied,
    candidate_paths,
    main,
    process_staging,
)
from .semantic_candidate import (
    build_semantic_candidate,
    probe_semantic_candidate,
)
from .test_forecasts import forecast, forecast_input
from .test_forecast_outcomes import (
    forecast_record,
    outcome_input,
)
from .test_instruction_reconciliation import (
    proposal_record,
    reconciliation_input,
)
from .test_run_host_cycle import (
    add_market_scout,
    full_cycle_input,
    goal_creation,
    goal_close,
    goal_progress,
    open_goal_record,
    post_effective_full_cycle as _post_effective_full_cycle,
)
from .test_instruction_run_leniency import instruction_run
from .test_tool_provenance import upgrade_tool_calls_to_v4
from .test_semantic_candidate import (
    attested_semantic_candidate,
    semantic_candidate,
)


FIXTURES_DIR = pathlib.Path(__file__).resolve().parent / "fixtures"
SEMANTIC_PROBE_DIR = FIXTURES_DIR / "semantic_probe"
SEMANTIC_PROBE_EXPECTED = FIXTURES_DIR / "semantic_probe_expected.json"
MALFORMED_INTAKE_DIR = FIXTURES_DIR / "staged_intake_malformed"


def _learning_dispositions():
    return [
        {
            "stage_id": stage_id,
            "disposition": "no_change",
            "rationale": f"No durable change supported for {stage_id}.",
            "evidence": [f"stage:{stage_id}"],
        }
        for stage_id in (
            "learning_audit",
            "meta_research",
            "self_improvement",
        )
    ]


def test_retry_schedule_target_accepts_honest_unavailable_run_id():
    target = {
        "json_pointer": "/schedule_context",
        "required_state": "complete_schedule_context",
    }
    context = {
        "schema_version": 2,
        "task_id": "task-hourly-1",
        "platform_run_id": None,
        "platform_run_id_status": "unavailable",
        "expected_slot": "2026-09-19T10:00:00Z",
        "started_at": "2026-09-19T10:00:00Z",
        "source_observed_at": "2026-09-19T10:00:00Z",
        "trigger": "scheduled",
        "intervention": "none",
    }
    assert _target_satisfied({"schedule_context": context}, target)
    assert not _target_satisfied(
        {"schedule_context": {**context, "platform_run_id": "invented"}},
        target,
    )


def sample_input(**over):
    data = full_cycle_input(
        host_input_schema_version=3,
        learning_stage_dispositions=_learning_dispositions(),
    )
    data["decision"]["change_conditions"] = [{
        "id": "reconsider",
        "condition": "New evidence changes the research premise.",
        "observation_rule": "Compare the next verified research result.",
        "evidence": ["stage:research_director"],
    }]
    data.update(over)
    return upgrade_tool_calls_to_v4(add_market_scout(data))


def retry_union_candidate(*, additional_defect=False):
    value = sample_input(cycle_id="cycle-sample-retry")
    value["lessons"] = [{
        "lesson": "SAMPLE",
        "evidence": "SAMPLE",
        "falsified_if": "",
    }]
    memory = {
        "memory_id": "sample-memory",
        "layer": "active_brain",
        "status": "active",
        "as_of": "2000-01-01T00:00:00Z",
        "claim": "SAMPLE",
        "source_ids": ["sample-source"],
        "evidence_status": "verified",
        "confidence": 0.5,
        "reconstruction_status": "passed",
        "claim_ids": [],
    }
    value["memory_distillation"] = {
        "distillation_id": "sample-distillation",
        "source_ids": ["sample-source"],
        "source_time_bounds": {
            "from": "2000-01-01T00:00:00Z",
            "to": "2000-01-01T01:00:00Z",
        },
        "memory_objects": [memory],
        "claim_ids": ["sample-claim"],
        "contradiction_groups": {},
        "active_brain_proposals": [],
        "retirements": [],
        "reconstruction_spec": {
            "required_claim_ids": [],
            "distilled_claim_ids": [],
            "source_claim_ids": [],
            "distilled_contradiction_groups": {},
        },
        "compression_metrics": {
            "raw_units": 10,
            "distilled_units": 1,
        },
        "blockers": [],
        "ex_post_material": [],
        "brain_version": 1,
    }
    value["tool_manifest_report"] = {
        "observed_at": "2000-01-01T00:00:00Z",
        "complete_for_current_session": True,
        "connectors": [],
    }
    director = next(
        stage
        for stage in value["cognitive_stages"]
        if stage["stage_id"] == "research_director"
    )
    director["output"].pop("research_agenda")
    if additional_defect:
        value["learning_stage_dispositions"] = []
    return value


def seed_stale_semantic_retry(staging):
    parent = semantic_candidate()
    parent["research_agenda"]["candidates"][0]["candidate_id"] = (
        "scout-macro-specialist"
    )
    # Two non-core stage_outputs keys: genuinely ambiguous, so the widened
    # stale-specialist repair declines and this parent stays invalid for
    # _retry_targets' fresh re-validation of the archive.
    parent["stage_outputs"]["scout-other-specialist"] = dict(
        parent["stage_outputs"]["macro_specialist"]
    )
    input_name = "cycle-parent.semantic.json"
    body = json.dumps(parent, indent=2) + "\n"
    digest = hashlib.sha256(body.encode()).hexdigest()
    archive = f"cycle-parent.semantic-{digest}.json"
    rejected = staging / "rejected"
    rejected.mkdir()
    (rejected / archive).write_text(body, encoding="utf-8")
    candidate_id = f"{input_name}@sha256:{digest}"
    event = {
        "candidate_id": candidate_id,
        "input": input_name,
        "cycle_id": parent["cycle_id"],
        "sha256": digest,
        "archive": archive,
        "refused_at": "2026-09-23T11:02:04Z",
        "codes": [
            "semantic_candidate_invalid:semantic_stage_output_missing",
            "retry_target_unsatisfied:/|semantic_builder_valid",
        ],
        "correction_targets": [
            {
                "code": "semantic_stage_output_missing",
                "json_pointer": "/stage_outputs/scout-macro-specialist",
                "required_state": "semantic_builder_valid",
            },
            {
                "code": "retry_target_unsatisfied:/|semantic_builder_valid",
                "json_pointer": "/",
                "required_state": "semantic_builder_valid",
            },
        ],
    }
    (rejected / "REJECTIONS.jsonl").write_text(
        json.dumps(event) + "\n",
        encoding="utf-8",
    )
    return candidate_id


def post_effective_full_cycle(**over):
    data = _post_effective_full_cycle(
        host_input_schema_version=3,
        learning_stage_dispositions=_learning_dispositions(),
    )
    data["decision"]["change_conditions"] = [{
        "id": "reconsider",
        "condition": "New evidence changes the research premise.",
        "observation_rule": "Compare the next verified research result.",
        "evidence": ["stage:research_director"],
    }]
    data.update(over)
    return upgrade_tool_calls_to_v4(add_market_scout(data))


def opportunity_record():
    identity = {
        "instrument": "VRT",
        "instrument_type": "equity",
        "strategy_family": "special_situations",
        "direction": "long",
        "thesis_key": "data-center power acquisition",
    }
    return {
        "record_id": "opportunity-event:seed",
        "record_type": "opportunity_event",
        "payload": {
            "schema_version": 2,
            "cycle_id": "cycle-seed",
            "event_id": "vrt-seed",
            "opportunity_id": "vrt-special-situation",
            "identity": identity,
            "identity_fingerprint": identity_fingerprint(identity),
            "soft_identity_fingerprint": soft_identity_fingerprint(identity),
            "from_state": None,
            "to_state": "new",
            "research_state": {
                "missing_information": [{
                    "id": "valuation-bridge",
                    "question": "What cash-flow value is attributable?",
                    "why_it_matters": "It determines if repricing is valid.",
                    "status": "open",
                }],
                "uncertainties": [{
                    "id": "economics-uncertain",
                    "description": "Incremental economics are not measured.",
                    "status": "open",
                }],
                "review_triggers": [{
                    "id": "new-company-economics",
                    "condition": "Fresh economics evidence appears.",
                    "status": "active",
                }],
                "next_question_id": "valuation-bridge",
            },
        },
    }


class StagedHostIntakeTests(unittest.TestCase):
    def test_forecast_assessment_refusal_targets_decision_assessment(self):
        targets = _correction_targets(
            "ValueError: invalid_host_input:cycle.json:"
            "forecast_assessment_required",
            {"decision": {"status": "wait"}},
        )

        self.assertEqual(targets, [{
            "code": "forecast_assessment_required",
            "json_pointer": "/decision/forecast_assessment",
            "required_state": "complete_decision_forecast_assessment",
        }])

    def test_not_required_assessment_satisfies_retry_without_registrations(
        self,
    ):
        value = {
            "decision": {
                "forecast_assessment": {
                    "status": "not_required",
                    "material_premise": None,
                    "rationale": (
                        "No decision-material falsifiable premise exists."
                    ),
                    "forecast_ids": [],
                },
            },
        }
        target = {
            "code": "forecast_assessment_required",
            "json_pointer": "/decision/forecast_assessment",
            "required_state": "complete_decision_forecast_assessment",
        }

        self.assertTrue(_target_satisfied(value, target))

    def test_decision_stage_forecast_assessment_targets_stage_copy(self):
        assessment = {
            "status": "not_required",
            "material_premise": None,
            "rationale": "No material premise.",
            "forecast_ids": [],
        }
        value = {
            "decision": {"forecast_assessment": assessment},
            "cognitive_stages": [{
                "stage_id": "decision",
                "output": {"forecast_assessment": None},
            }],
        }
        targets = _correction_targets(
            "ValueError: invalid_host_input:cycle.json:"
            "decision_stage_forecast_assessment_mismatch",
            value,
        )

        self.assertEqual(targets, [{
            "code": "decision_stage_forecast_assessment_mismatch",
            "json_pointer": (
                "/cognitive_stages/0/output/forecast_assessment"
            ),
            "required_state": "matches_decision_forecast_assessment",
        }])
        value["cognitive_stages"][0]["output"][
            "forecast_assessment"
        ] = assessment
        self.assertTrue(_target_satisfied(value, targets[0]))

    def test_repetition_review_refusal_has_actionable_target(self):
        value = {
            "decision": {
                "status": "wait",
            },
        }
        targets = _correction_targets(
            "ValueError: invalid_host_input:cycle.json:"
            "decision_repetition_review_required:cycle-prior:wait",
            value,
        )
        self.assertEqual(targets, [{
            "code": (
                "decision_repetition_review_required:cycle-prior:wait"
            ),
            "json_pointer": "/decision/repetition_review",
            "required_state": "complete_decision_repetition_review",
        }])

    def test_v54_blocking_errors_all_have_actionable_targets(self):
        value = {
            "evidence_calls": [
                {"producer": "portfolio", "call": {"tool_call_id": "summary"}},
                {"producer": "portfolio", "call": {"tool_call_id": "positions"}},
                {"producer": "saved_instructions", "call": {
                    "tool_call_id": "instructions",
                }},
                {"producer": "account_orders", "call": {"tool_call_id": "orders"}},
                {"producer": "account_trades", "call": {"tool_call_id": "trades"}},
                {"producer": "market_sessions", "call": {"tool_call_id": "eu"}},
                {"producer": "market_sessions", "call": {"tool_call_id": "us"}},
                {"producer": "market_scout", "call": {
                    "tool_call_id": "scout-shared",
                }},
                {"producer": "specialist", "call": {
                    "tool_call_id": "research-shared",
                }},
            ],
            "cognitive_stages": [
                {
                    "stage_id": "market_scout",
                    "output": {
                        "market_scout_report": {
                            "tool_calls": [{
                                "tool_call_id": "scout-shared",
                            }],
                        },
                    },
                },
                {
                    "stage_id": "research_director",
                    "output": {
                        "research_agenda": {
                            "candidates": [],
                        },
                    },
                },
            ],
            "research": [{
                "tool_calls": [{
                    "tool_call_id": "research-shared",
                }],
            }],
            "snapshot": {"order_instructions": []},
            "order_instructions": [],
            "worker_research_dispositions": [],
        }
        reason = (
            "ValueError: invalid_host_input:cycle.json:"
            "evidence_call_invalid:1:projection,"
            "evidence_call_invalid:7:producer,"
            "evidence_call_invalid:7:provenance:"
            "host_summary_stable_ref_required,"
            "evidence_projection_missing:portfolio:/snapshot/positions,"
            "order_instruction_projection_conflict,"
            "research_direction_committed_question_unaddressed:"
            "opportunity-gnrc:gnrc-margin,"
            "research_direction_open_question_unaddressed,"
            "tool_call_id_conflict:scout-shared,"
            "tool_call_id_conflict:research-shared,"
            "worker_research_disposition_missing:azure-a-record"
        )

        targets = {
            target["code"]: target
            for target in _correction_targets(reason, value)
        }

        self.assertEqual(
            targets["evidence_call_invalid:1:projection"],
            {
                "code": "evidence_call_invalid:1:projection",
                "json_pointer": "/evidence_calls/1/projection",
                "required_state": "valid_evidence_call",
            },
        )
        self.assertEqual(
            targets["evidence_call_invalid:7:producer"]["json_pointer"],
            "/evidence_calls/7/producer",
        )
        self.assertEqual(
            targets[
                "evidence_call_invalid:7:provenance:"
                "host_summary_stable_ref_required"
            ]["json_pointer"],
            "/evidence_calls/7/call/provenance/source_refs",
        )
        self.assertEqual(
            targets[
                "evidence_projection_missing:portfolio:/snapshot/positions"
            ]["required_state"],
            "evidence_projection_bound",
        )
        self.assertEqual(
            targets["order_instruction_projection_conflict"],
            {
                "code": "order_instruction_projection_conflict",
                "json_pointer": "/snapshot/order_instructions",
                "required_state": "matches_top_level_order_instructions",
            },
        )
        self.assertEqual(
            targets[
                "research_direction_committed_question_unaddressed:"
                "opportunity-gnrc:gnrc-margin"
            ]["required_state"],
            "addresses_committed_question",
        )
        self.assertEqual(
            targets["research_direction_open_question_unaddressed"][
                "required_state"
            ],
            "candidate_with_opportunity_question_link",
        )
        self.assertEqual(
            targets["tool_call_id_conflict:scout-shared"]["json_pointer"],
            (
                "/cognitive_stages/0/output/market_scout_report/"
                "tool_calls/0"
            ),
        )
        self.assertEqual(
            targets["tool_call_id_conflict:research-shared"][
                "json_pointer"
            ],
            "/research/0/tool_calls/0",
        )
        self.assertEqual(
            targets[
                "worker_research_disposition_missing:azure-a-record"
            ]["required_state"],
            "worker_research_disposition_for_record",
        )

    def test_specific_retry_targets_require_the_actual_fix(self):
        value = {
            "research_agenda": {
                "candidates": [{
                    "opportunity_id": "opportunity-gnrc",
                    "target_missing_information_id": "gnrc-margin",
                }],
            },
            "snapshot": {"order_instructions": [{"id": "101"}]},
            "order_instructions": [{"id": "101"}],
            "worker_research_dispositions": [{
                "worker_record_id": "azure-a-record",
            }],
        }

        self.assertTrue(_target_satisfied(value, {
            "code": (
                "research_direction_committed_question_unaddressed:"
                "opportunity-gnrc:gnrc-margin"
            ),
            "json_pointer": "/research_agenda/candidates",
            "required_state": "addresses_committed_question",
        }))
        self.assertTrue(_target_satisfied(value, {
            "code": "worker_research_disposition_missing:azure-a-record",
            "json_pointer": "/worker_research_dispositions",
            "required_state": "worker_research_disposition_for_record",
        }))
        self.assertTrue(_target_satisfied(value, {
            "code": "order_instruction_projection_conflict",
            "json_pointer": "/snapshot/order_instructions",
            "required_state": "matches_top_level_order_instructions",
        }))

    def test_stale_worker_disposition_target_requires_row_removal(self):
        value = {
            "worker_research_dispositions": [
                {"worker_record_id": "stale-record"},
                {"worker_record_id": "current-record"},
            ],
        }
        target = _correction_targets(
            "ValueError: invalid_host_input:cycle.json:"
            "worker_research_disposition_unexpected:stale-record",
            value,
        )[0]

        self.assertEqual(target, {
            "code": (
                "worker_research_disposition_unexpected:stale-record"
            ),
            "json_pointer": "/worker_research_dispositions",
            "required_state": "worker_research_disposition_absent",
        })
        self.assertFalse(_target_satisfied(value, target))
        value["worker_research_dispositions"].pop(0)
        self.assertTrue(_target_satisfied(value, target))

    def test_duplicate_worker_disposition_targets_second_row(self):
        value = {
            "worker_research_dispositions": [
                {"worker_record_id": "duplicate-record"},
                {"worker_record_id": "duplicate-record"},
            ],
        }
        target = _correction_targets(
            "ValueError: invalid_host_input:cycle.json:"
            "worker_research_disposition_duplicate:duplicate-record",
            value,
        )[0]

        self.assertEqual(
            target["json_pointer"],
            "/worker_research_dispositions",
        )
        self.assertEqual(
            target["required_state"],
            "worker_research_disposition_unique",
        )
        self.assertFalse(_target_satisfied(value, target))
        value["worker_research_dispositions"].pop()
        self.assertTrue(_target_satisfied(value, target))

    def test_worker_authority_target_requires_reference_removal(self):
        value = {
            "decision": {
                "rests_on": ["worker-record-id"],
            },
        }
        target = _correction_targets(
            "ValueError: invalid_host_input:cycle.json:"
            "worker_research_record_authority_forbidden:"
            "/decision/rests_on/0",
            value,
        )[0]

        self.assertEqual(target["json_pointer"], "/decision/rests_on/0")
        self.assertEqual(target["required_state"], "removed")

    def test_unexpected_repetition_review_targets_null(self):
        targets = _correction_targets(
            "ValueError: invalid_host_input:cycle.json:"
            "decision_repetition_review_unexpected",
            {"decision": {"repetition_review": {"junk": True}}},
        )
        self.assertEqual(targets, [{
            "code": "decision_repetition_review_unexpected",
            "json_pointer": "/decision/repetition_review",
            "required_state": "null",
        }])

    def test_unknown_wait_question_targets_the_id_list(self):
        targets = _correction_targets(
            "ValueError: invalid_host_input:cycle.json:"
            "decision_repetition_unresolved_question_id_unknown:invented",
            {"decision": {"repetition_review": {
                "unresolved_question_ids": ["invented"],
            }}},
        )
        self.assertEqual(targets, [{
            "code": (
                "decision_repetition_unresolved_question_id_unknown:"
                "invented"
            ),
            "json_pointer": (
                "/decision/repetition_review/unresolved_question_ids"
            ),
            "required_state": "non_empty_string_list",
        }])

    def test_worker_disposition_row_satisfies_row_level_retry_target(self):
        value = {
            "worker_research_dispositions": [{
                "worker_record_id": "azure-a-sample",
                "disposition": "deferred",
                "evidence": ["stage:research_director"],
                "rationale": "Lower current decision value.",
                "revisit_condition": "Fresh primary evidence arrives.",
            }],
        }
        target = {
            "json_pointer": "/worker_research_dispositions/0",
            "required_state": "worker_research_disposition_row",
        }

        self.assertTrue(_target_satisfied(value, target))

    def test_synthetic_semantic_case_reports_all_targets_in_one_pass(self):
        manifest = json.loads(
            SEMANTIC_PROBE_EXPECTED.read_text(encoding="utf-8")
        )
        source_name, case = max(
            manifest["cases"].items(),
            key=lambda item: len(item[1]["defects"]),
        )
        self.assertGreaterEqual(len(case["defects"]), 30)
        source = SEMANTIC_PROBE_DIR / source_name
        value = json.loads(source.read_text(encoding="utf-8"))
        value["semantic_input_schema_version"] = 1
        self.write(case["source_filename"], value)

        promoted, refusals = process_staging(
            self.staging,
            self.inputs,
            records=[],
        )

        self.assertEqual(promoted, [])
        self.assertGreaterEqual(
            len(refusals[0]["correction_targets"]),
            30,
        )
        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text()
        )
        self.assertGreaterEqual(
            len(feedback["retry_contract"]["targets"]),
            30,
        )
        self.assertEqual(
            feedback["retry_contract"]["patch_base"]["path"],
            "schemas/host_semantic_v1.example.json",
        )
        self.assertEqual(
            feedback["retry_contract"]["patch_base"]["source_kind"],
            "schema_exemplar",
        )
        self.assertTrue(feedback["retry_contract"]["refused_source"]["repair_only"])
        self.assertIn(
            "copy refused_source.path",
            feedback["retry_contract"]["instruction"],
        )
        self.assertNotIn(
            "patch that exact semantic source",
            feedback["retry_contract"]["instruction"],
        )
        self.assertIn(
            "Compare preservation_manifest before committing",
            feedback["retry_contract"]["instruction"],
        )
        manifest = feedback["retry_contract"]["preservation_manifest"]
        self.assertIn("findings", manifest["required_top_level_keys"])
        self.assertIn(
            "research_director",
            manifest["required_core_stage_output_ids"],
        )
        self.assertEqual(
            manifest["required_stage_output_fields"],
            [
                "blockers",
                "confidence",
                "evidence_status",
                "next_actions",
                "observations",
                "status",
                "tools_used",
            ],
        )
        self.assertEqual(
            manifest["required_learning_disposition_stage_ids"],
            ["learning_audit", "meta_research", "self_improvement"],
        )
        self.assertTrue(manifest["require_selected_stage_outputs"])
        self.assertEqual(manifest["evidence_call_shape"], "flat")
        self.assertTrue(manifest["forbid_nested_call_wrapper"])
        self.assertIn(
            "stage_outputs",
            manifest["patch_base_top_level_keys"],
        )

    def test_retry_uses_schema_exemplar_without_an_accepted_source(self):
        invalid = semantic_candidate()
        invalid["cycle_id"] = "cycle-invalid-first"
        del invalid["evidence_calls"]
        self.write("cycle-invalid-first.semantic.json", invalid)

        promoted, refusals = process_staging(
            self.staging,
            self.inputs,
            records=[],
        )

        self.assertEqual(promoted, [])
        self.assertEqual(len(refusals), 1)
        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text()
        )
        self.assertIsNone(feedback["last_accepted_semantic_source"])
        patch_base = feedback["retry_contract"]["patch_base"]
        self.assertEqual(
            patch_base["path"],
            "schemas/host_semantic_v1.example.json",
        )
        self.assertFalse(patch_base["accepted"])
        self.assertEqual(patch_base["source_kind"], "schema_exemplar")
        self.assertTrue(patch_base["structural_template_only"])

    def test_retry_has_no_patch_base_without_known_good_source(self):
        invalid = attested_semantic_candidate()
        invalid["cycle_id"] = "cycle-invalid-no-safe-base"
        del invalid["evidence_calls"]
        self.write("cycle-invalid-no-safe-base.semantic.json", invalid)

        with patch(
            "runtime.host_feedback._schema_exemplar_patch_base",
            return_value=None,
        ):
            promoted, refusals = process_staging(
                self.staging,
                self.inputs,
                records=[],
            )

        self.assertEqual(promoted, [])
        self.assertEqual(len(refusals), 1)
        self.assertTrue(refusals[0]["archive"])
        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text()
        )
        self.assertIsNone(feedback["last_accepted_semantic_source"])
        self.assertIsNone(feedback["retry_contract"])

    def test_feedback_names_last_accepted_semantic_patch_base(self):
        self.write(
            "cycle-semantic.semantic.json",
            semantic_candidate(),
        )
        promoted, refusals = process_staging(
            self.staging,
            self.inputs,
            records=[],
        )
        self.assertEqual(promoted, ["cycle-semantic.json"])
        self.assertEqual(refusals, [])

        invalid = semantic_candidate()
        invalid["cycle_id"] = "cycle-invalid-next"
        del invalid["evidence_calls"]
        self.write("cycle-invalid-next.semantic.json", invalid)
        _, refusals = process_staging(
            self.staging,
            self.inputs,
            records=[],
        )
        self.assertEqual(len(refusals), 1)

        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text()
        )
        source = feedback["last_accepted_semantic_source"]
        self.assertTrue(source["path"].startswith(
            "host_staging/accepted_sources/"
        ))
        self.assertEqual(source["cycle_id"], "cycle-semantic")
        self.assertEqual(len(source["sha256"]), 64)
        patch_base = feedback["retry_contract"]["patch_base"]
        self.assertEqual(patch_base["path"], source["path"])
        self.assertEqual(patch_base["sha256"], source["sha256"])
        self.assertTrue(patch_base["accepted"])
        self.assertEqual(
            patch_base["source_kind"],
            "accepted_semantic_source",
        )
        manifest = feedback["retry_contract"]["preservation_manifest"]
        self.assertIn(
            "evidence_calls",
            manifest["patch_base_top_level_keys"],
        )
        self.assertIn(
            "stage_outputs",
            manifest["required_top_level_keys"],
        )
        self.assertEqual(manifest["evidence_call_shape"], "nested")
        self.assertFalse(manifest["forbid_nested_call_wrapper"])

    def test_malformed_retry_uses_current_refusal_and_prior_comparison(self):
        self.write(
            "cycle-semantic.semantic.json",
            semantic_candidate(),
        )
        promoted, refusals = process_staging(
            self.staging,
            self.inputs,
            records=[],
        )
        self.assertEqual(promoted, ["cycle-semantic.json"])
        self.assertEqual(refusals, [])

        malformed = self.staging / "cycle-malformed.semantic.json"
        malformed.write_text(
            '{"semantic_input_schema_version":1,"cycle_id":',
            encoding="utf-8",
        )
        promoted, refusals = process_staging(
            self.staging,
            self.inputs,
            records=[],
        )

        self.assertEqual(promoted, [])
        self.assertEqual(len(refusals), 1)
        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text()
        )
        retry = feedback["retry_contract"]
        self.assertEqual(retry["targets"], [])
        self.assertEqual(retry["must_change_paths"], [])
        self.assertEqual(
            retry["patch_base"]["source_kind"],
            "accepted_semantic_source",
        )
        self.assertEqual(
            retry["refused_source"]["candidate_id"],
            refusals[0]["candidate_id"],
        )
        self.assertEqual(
            retry["semantic_patch"]["base_candidate_id"],
            refusals[0]["candidate_id"],
        )
        self.assertIn("strict parsing", retry["instruction"])

    def test_semantic_candidate_promotes_built_bytes_and_archives_source(self):
        semantic = semantic_candidate()
        source = self.write(
            "cycle-semantic.semantic.json",
            semantic,
        )
        source_bytes = source.read_bytes()
        expected_bytes = build_semantic_candidate(
            semantic,
            filename=source.name,
        ).canonical_bytes

        promoted, refusals = process_staging(
            self.staging,
            self.inputs,
            records=[],
        )

        self.assertEqual(promoted, ["cycle-semantic.json"])
        self.assertEqual(refusals, [])
        target = self.inputs / "cycle-semantic.json"
        self.assertTrue(target.is_file())
        self.assertEqual(target.read_bytes(), expected_bytes)
        self.assertEqual(
            marker_path(self.inputs, target.name).read_text().strip(),
            f"{target.name}@sha256:{content_sha256(target)}",
        )
        archived = list(
            path for path in (
                self.staging / "accepted_sources"
            ).glob("cycle-semantic.semantic-*.json")
            if not path.name.endswith(".build.json")
        )
        self.assertEqual(len(archived), 1)
        self.assertEqual(archived[0].read_bytes(), source_bytes)
        metadata = json.loads(
            archived[0].with_suffix(
                archived[0].suffix + ".build.json"
            ).read_text()
        )
        self.assertEqual(metadata["canonical_filename"], target.name)
        self.assertEqual(metadata["builder_version"], 2)
        self.assertEqual(
            metadata["source_sha256"],
            hashlib.sha256(source_bytes).hexdigest(),
        )
        canonical_digest = hashlib.sha256(target.read_bytes()).hexdigest()
        self.assertEqual(metadata["canonical_sha256"], canonical_digest)
        self.assertEqual(
            marker_path(self.inputs, target.name).read_text().strip(),
            f"{target.name}@sha256:{canonical_digest}",
        )

    def test_semantic_candidate_never_overwrites_derived_target(self):
        target = self.inputs / "cycle-semantic.json"
        existing_promoted = build_semantic_candidate(
            semantic_candidate(),
            filename="cycle-semantic.semantic.json",
        )
        target.write_bytes(existing_promoted.canonical_bytes)
        marker = marker_path(self.inputs, target.name)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(
            f"{target.name}@sha256:{content_sha256(target)}\n",
            encoding="utf-8",
        )
        self.write(
            "cycle-semantic.semantic.json",
            semantic_candidate(),
        )

        promoted, refusals = process_staging(
            self.staging,
            self.inputs,
            records=[],
        )

        self.assertEqual(promoted, [])
        self.assertIn(
            "staged_input_filename_collision:cycle-semantic.json",
            refusals[0]["reason"],
        )
        self.assertEqual(target.read_bytes(), existing_promoted.canonical_bytes)

    def test_canonical_v4_with_semantic_suffix_requires_semantic_v1(self):
        value = post_effective_full_cycle(
            cycle_id="cycle-canonical-alias",
        )
        self.write(
            "cycle-canonical-alias.semantic.json",
            value,
        )

        promoted, refusals = process_staging(
            self.staging,
            self.inputs,
            records=[],
        )

        self.assertEqual(promoted, [])
        self.assertEqual(len(refusals), 1)
        self.assertEqual(
            refusals[0]["reason"],
            "ValueError: invalid_host_input:"
            "cycle-canonical-alias.semantic.json:"
            "semantic_input_schema_version_required",
        )
        # Its snapshot net liquidation value is an account-summary field:
        # the refused bytes stay out of the repository.
        self.assertTrue(refusals[0]["erased"])
        expected_target = {
            "code": "semantic_input_schema_version_required",
            "json_pointer": "/semantic_input_schema_version",
            "required_state": "semantic_builder_valid",
        }
        self.assertEqual(
            refusals[0]["correction_targets"],
            [expected_target],
        )
        process_staging(
            self.staging,
            self.inputs,
            records=[],
            refresh_feedback=True,
        )
        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text()
        )
        self.assertEqual(
            feedback["retry_contract"]["targets"],
            [expected_target],
        )
        self.assertEqual(
            feedback["retry_contract"]["patch_base"]["path"],
            "schemas/host_semantic_v1.example.json",
        )
        self.assertEqual(
            feedback["retry_contract"]["patch_base"]["source_kind"],
            "schema_exemplar",
        )
        self.assertEqual(
            [row["code"] for row in feedback["refused"][0]["what_to_fix"]],
            ["semantic_input_schema_version_required",
             "raw_account_shapes_withheld"],
        )
        fix = feedback["refused"][0]["what_to_fix"][0]["fix"]
        self.assertIn("schemas/host_semantic_v1.example.json", fix)
        self.assertIn("Do not emit cognitive_stages", fix)

    def test_versionless_semantic_defaults_version_and_promotes_with_warning(
        self,
    ):
        # Strict-core split (operator decision 2026-10-14; real refusal
        # qzjdeliverable10, 2026-10-23): a .semantic.json source that only
        # omitted the version can mean only the current version.
        semantic = semantic_candidate()
        semantic["cycle_id"] = "cycle-versionless-semantic"
        semantic.pop("semantic_input_schema_version")
        semantic["market_scout_report"]["budget"]["external_searches"] = 0
        self.write("cycle-versionless.semantic.json", semantic)

        promoted, refusals = process_staging(
            self.staging,
            self.inputs,
            records=[],
        )

        self.assertEqual(refusals, [])
        self.assertEqual(promoted, ["cycle-versionless.json"])
        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text()
        )
        warned = feedback["staging_intake"]["promoted_with_warnings"]
        self.assertEqual(len(warned), 1)
        self.assertIn(
            "semantic_best_effort_dropped:"
            "semantic_input_schema_version_required|"
            "/semantic_input_schema_version",
            warned[0]["quality_warnings"],
        )
        canonical = json.loads(
            (self.inputs / "cycle-versionless.json").read_text()
        )
        self.assertIn(
            "semantic_best_effort_dropped:"
            "semantic_input_schema_version_required|"
            "/semantic_input_schema_version",
            canonical["staging_admission"]["quality_warnings"],
        )

    def test_present_but_wrong_semantic_version_still_refuses(self):
        for index, version in enumerate((None, 2, "1")):
            with self.subTest(version=version):
                semantic = semantic_candidate()
                semantic["cycle_id"] = f"cycle-bad-version-{index}"
                semantic["semantic_input_schema_version"] = version
                self.write(f"cycle-bad-version-{index}.semantic.json", semantic)

                promoted, refusals = process_staging(
                    self.staging,
                    self.inputs,
                    records=[],
                )

                self.assertEqual(promoted, [])
                self.assertEqual(len(refusals), 1)
                self.assertRegex(
                    refusals[0]["reason"],
                    "semantic_input_schema_version_required"
                    "|semantic_schema_version",
                )

    def test_conflicting_non_account_evidence_row_is_dropped_with_warning(
        self,
    ):
        # Best-effort since 2026-10-14: an evidence row with an invented
        # producer that reuses a research call id is not account evidence,
        # so it is dropped (and named) instead of refusing the cycle. The
        # research call it conflicted with is kept unchanged.
        semantic = semantic_candidate()
        research_call = semantic["research"][0]["tool_calls"][0]
        semantic["evidence_calls"].append({
            "producer": "option_research",
            "tool_call_id": research_call["tool_call_id"],
            "action": research_call["action"],
            "arguments": research_call["arguments"],
            "result": {"observations": [{"status": "DELAYED"}]},
            "observed_at": research_call["observed_at"],
        })
        self.write("cycle-conflicting-call.semantic.json", semantic)

        promoted, refusals = process_staging(
            self.staging,
            self.inputs,
            records=[],
        )

        self.assertEqual(refusals, [])
        self.assertEqual(promoted, ["cycle-conflicting-call.json"])
        canonical = json.loads(
            (self.inputs / "cycle-conflicting-call.json").read_text()
        )
        self.assertNotIn(
            "option_research",
            [row["producer"] for row in canonical["evidence_calls"]],
        )
        self.assertEqual(
            canonical["research"][0]["tool_calls"][0]["tool_call_id"],
            research_call["tool_call_id"],
        )
        warnings = canonical["staging_admission"]["quality_warnings"]
        self.assertTrue(any(
            warning.startswith("semantic_best_effort_dropped:")
            and "|/evidence_calls/6" in warning
            for warning in warnings
        ), warnings)
        feedback = json.loads((self.staging / "FEEDBACK.json").read_text())
        self.assertEqual(
            feedback["staging_intake"]["promoted_with_warnings"][0]["input"],
            "cycle-conflicting-call.json",
        )

    def test_corrected_semantic_v1_retry_promotes(self):
        canonical = post_effective_full_cycle(
            cycle_id="cycle-canonical-alias",
        )
        self.write("first.semantic.json", canonical)
        _, refusals = process_staging(
            self.staging,
            self.inputs,
            records=[],
        )

        corrected = semantic_candidate()
        corrected["cycle_id"] = "cycle-semantic-correction"
        corrected["corrects_candidate_id"] = refusals[0]["candidate_id"]
        self.write("second.semantic.json", corrected)
        promoted, second_refusals = process_staging(
            self.staging,
            self.inputs,
            records=[],
        )

        self.assertEqual(promoted, ["second.json"])
        self.assertEqual(second_refusals, [])

    def test_canonical_v4_without_semantic_suffix_stays_byte_for_byte(self):
        semantic = semantic_candidate()
        semantic["cycle_id"] = "cycle-canonical-v4"
        value = build_semantic_candidate(
            semantic,
            filename="cycle-canonical-v4.semantic.json",
        ).canonical
        source = self.write("cycle-canonical-v4.json", value)
        source_bytes = source.read_bytes()

        promoted, refusals = process_staging(
            self.staging,
            self.inputs,
            records=[],
        )

        self.assertEqual(promoted, ["cycle-canonical-v4.json"])
        self.assertEqual(refusals, [])
        self.assertEqual(
            (self.inputs / "cycle-canonical-v4.json").read_bytes(),
            source_bytes,
        )

    def test_semantic_builder_error_points_to_semantic_source(self):
        semantic = semantic_candidate()
        # A missing stage status has no safe default (observations etc. are
        # defaulted best-effort since 2026-10-14), so it still refuses.
        del semantic["stage_outputs"]["adversarial"]["status"]
        self.write("cycle-semantic.semantic.json", semantic)

        promoted, refusals = process_staging(
            self.staging,
            self.inputs,
            records=[],
        )

        self.assertEqual(promoted, [])
        self.assertEqual(
            refusals[0]["correction_targets"][0]["json_pointer"],
            "/stage_outputs/adversarial/status",
        )

    def test_quality_agenda_error_warns_and_promotes_with_pointer(self):
        # research_agenda_invalid is QUALITY (warn-and-continue, operator
        # decision 2026-10-13): a missing candidate field no longer refuses
        # the whole candidate, it is reported as a warning and the candidate
        # still promotes. Canonical-to-semantic pointer translation for
        # REFUSING codes is covered elsewhere (e.g.
        # test_adversarial_dispute_error_maps_back_to_semantic_pointer-style
        # tests); this test only needs to confirm the warning survives with
        # its canonical pointer intact.
        semantic = semantic_candidate()
        del semantic["research_agenda"]["candidates"][0]["trigger"]
        self.write("cycle-semantic.semantic.json", semantic)

        promoted, refusals = process_staging(
            self.staging,
            self.inputs,
            records=[],
        )

        self.assertIn("cycle-semantic.json", promoted)
        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text()
        )
        warned = feedback["staging_intake"]["promoted_with_warnings"]
        self.assertEqual(len(warned), 1)
        self.assertEqual(warned[0]["input"], "cycle-semantic.json")
        self.assertIn(
            "research_agenda_invalid:candidate:0:trigger",
            warned[0]["quality_warnings"],
        )

    def test_semantic_dense_line_is_reformatted_after_parse(self):
        semantic = semantic_candidate()
        source = self.staging / "cycle-dense.semantic.json"
        source.write_text(json.dumps(semantic), encoding="utf-8")
        source_bytes = source.read_bytes()

        promoted, refusals = process_staging(
            self.staging,
            self.inputs,
            records=[],
        )

        self.assertEqual(promoted, ["cycle-dense.json"])
        self.assertEqual(refusals, [])
        archived = next(
            path for path in (
                self.staging / "accepted_sources"
            ).glob("cycle-dense.semantic-*.json")
            if not path.name.endswith(".build.json")
        )
        self.assertEqual(archived.read_bytes(), source_bytes)
        metadata = json.loads(
            archived.with_suffix(
                archived.suffix + ".build.json"
            ).read_text()
        )
        self.assertTrue(metadata["source_reformatted"])
        self.assertGreater(metadata["source_longest_line_chars"], 1000)

    def test_malformed_semantic_dense_line_prioritizes_parser_error(self):
        source = self.staging / "cycle-dense.semantic.json"
        dense_prefix = '      "dense_observation": "'
        dense_suffix = '",'
        dense_line = (
            dense_prefix
            + ("x" * (3031 - len(dense_prefix) - len(dense_suffix)))
            + dense_suffix
        )
        lines = [
            "{",
            '  "semantic_input_schema_version": 1,',
            '  "research": [',
            "    {",
            dense_line,
            *[
                f'      "synthetic_{index:02d}": "'
                + ("x" * (110 if index < 65 else 141))
                + '",'
                for index in range(66)
            ],
            "    }",
        ]
        self.assertEqual(len(lines), 72)
        source.write_text(
            "\n".join(lines),
            encoding="utf-8",
        )

        promoted, refusals = process_staging(
            self.staging,
            self.inputs,
            records=[],
        )

        self.assertEqual(promoted, [])
        reason = refusals[0]["reason"]
        self.assertTrue(reason.startswith(
            "JSONDecodeError: Expecting property name enclosed "
            "in double quotes;"
        ))
        for detail in (
            "line=72",
            "column=5",
            "char=12105",
            "open_depth=3",
            "open_containers=",
            "context=",
        ):
            self.assertIn(detail, reason)
        self.assertNotIn("semantic_json_line_too_long", reason)
        line_target = {
            "code": "semantic_json_line_too_long",
            "json_pointer": "/",
            "required_state": "semantic_builder_valid",
            "detail": "3031>1000",
        }
        self.assertEqual(
            refusals[0]["correction_targets"],
            [line_target],
        )
        rejection = json.loads(
            (self.staging / "rejected" / "REJECTIONS.jsonl")
            .read_text()
            .splitlines()[-1]
        )
        self.assertEqual(rejection["codes"], ["malformed_json"])
        self.assertEqual(rejection["correction_targets"], [line_target])

        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text()
        )
        parser_fix = feedback["refused"][0]["what_to_fix"][0]
        self.assertEqual(parser_fix["code"], "malformed_json")
        for detail in (
            "line=72",
            "column=5",
            "char=12105",
            "open_depth=3",
            "open_containers=",
            "context=",
        ):
            self.assertIn(detail, parser_fix["detail"])
        self.assertEqual(
            feedback["retry_contract"]["targets"],
            [line_target],
        )
        self.assertEqual(
            feedback["retry_contract"]["patch_base"]["source_kind"],
            "schema_exemplar",
        )

    def test_duplicate_key_retry_preserves_all_predecode_targets(self):
        semantic = semantic_candidate()
        source = self.staging / "cycle-duplicate.semantic.json"
        compact = json.dumps(semantic, separators=(",", ":"))
        source.write_text(
            compact[:-1]
            + ',"findings":[{"id":"duplicate","statement":"conflict"}]}',
            encoding="utf-8",
        )

        promoted, refusals = process_staging(
            self.staging,
            self.inputs,
            records=[],
        )

        self.assertEqual(promoted, [])
        self.assertIn(
            "duplicate_json_key:findings",
            refusals[0]["reason"],
        )
        candidate_id = refusals[0]["candidate_id"]
        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text()
        )
        targets = feedback["retry_contract"]["targets"]
        self.assertEqual(
            [target["code"] for target in targets],
            [
                "duplicate_json_key",
                "semantic_json_line_too_long",
            ],
        )
        self.assertTrue(all(
            target["json_pointer"] == "/"
            and target["required_state"] == "semantic_builder_valid"
            for target in targets
        ))
        self.assertEqual(targets[0]["detail"], "findings")

        process_staging(
            self.staging,
            self.inputs,
            records=[],
            refresh_feedback=True,
        )
        refreshed = json.loads(
            (self.staging / "FEEDBACK.json").read_text()
        )
        self.assertEqual(
            refreshed["retry_contract"]["targets"],
            targets,
        )

        corrected = semantic_candidate()
        corrected["cycle_id"] = "cycle-duplicate-corrected"
        corrected["corrects_candidate_id"] = candidate_id
        self.write("cycle-duplicate-corrected.semantic.json", corrected)

        promoted, refusals = process_staging(
            self.staging,
            self.inputs,
            records=[],
        )

        self.assertEqual(promoted, ["cycle-duplicate-corrected.json"])
        self.assertEqual(refusals, [])

    def test_bound_projection_supersedes_stale_worker_retry_targets(self):
        """v2r108: a retry bound to the new worker projection was refused
        because the parent's feedback demanded a disposition for a worker
        record the current projection no longer requires. Record-scoped
        worker targets outside the bound projection are superseded;
        targets for records still in the projection stay enforced.
        """
        parent_id = (
            "cycle-20260925T235546Z-v2r107.semantic.json@sha256:" + "a6" * 32
        )
        history = [{
            "candidate_id": parent_id,
            "input": "cycle-20260925T235546Z-v2r107.semantic.json",
            "cycle_id": "cycle-20260925T235546Z-v2r107",
            "correction_targets": [
                {
                    "code": (
                        "worker_research_disposition_missing:"
                        "azure-a-20260925T182004Z"
                    ),
                    "json_pointer": "/worker_research_dispositions",
                    "required_state": "worker_research_disposition_for_record",
                },
                {
                    "code": (
                        "worker_research_disposition_missing:"
                        "azure-b-20260925T234309Z"
                    ),
                    "json_pointer": "/worker_research_dispositions",
                    "required_state": "worker_research_disposition_for_record",
                },
            ],
        }]
        retry = {
            "cycle_id": "cycle-20260926T003300Z-v2r108",
            "corrects_candidate_id": parent_id,
            "worker_research_projection_id": (
                "worker-research-projection:v1:" + "c1" * 32
            ),
            "worker_research_dispositions": [],
        }
        kwargs = {
            "input_name": "cycle-20260926T003300Z-v2r108.semantic.json",
            "history": history,
            "candidate_id": (
                "cycle-20260926T003300Z-v2r108.semantic.json@sha256:"
                + "0" * 64
            ),
        }
        stale_code = (
            "retry_target_unsatisfied:/worker_research_dispositions|"
            "worker_research_disposition_for_record"
        )
        with patch(
            "runtime.staged_intake.load_worker_projection",
            return_value=[{"record_id": "azure-b-20260925T234309Z"}],
        ):
            codes = _retry_preflight_codes_for_value(retry, **kwargs)
            self.assertEqual(codes.count(stale_code), 1)
            retry["worker_research_dispositions"] = [
                {"worker_record_id": "azure-b-20260925T234309Z"},
            ]
            codes = _retry_preflight_codes_for_value(retry, **kwargs)
            self.assertNotIn(stale_code, codes)

        unbound = dict(retry)
        del unbound["worker_research_projection_id"]
        codes = _retry_preflight_codes_for_value(unbound, **kwargs)
        self.assertIn(stale_code, codes)

    def test_a_fresh_cycle_is_not_blocked_by_an_outstanding_refusal(self):
        """An unrepairable refusal must not wedge the producer forever.

        v2r93 was refused, the host read "recovery is mandatory", and then
        staged nothing for two days. Intake never actually required that
        repair: a fresh cycle carrying no corrects_candidate_id has no retry
        targets and no lineage edge. This pins that, so the escape added to
        the standing prompt stays truthful about what intake accepts.
        """
        history = [{
            "candidate_id": (
                "cycle-20260924T105901Z-v2r93.semantic.json@sha256:"
                + "0b" * 32
            ),
            "input": "cycle-20260924T105901Z-v2r93.semantic.json",
            "cycle_id": "cycle-20260924T105901Z-v2r93",
            "correction_targets": [{
                "code": "semantic_top_level_missing",
                "json_pointer": "/evidence_calls",
                "required_state": "semantic_builder_valid",
                "detail": "evidence_calls",
            }],
        }]
        fresh = {"cycle_id": "cycle-20260925T180000Z-v2r102"}
        self.assertNotIn("corrects_candidate_id", fresh)

        codes = _retry_preflight_codes_for_value(
            fresh,
            input_name="cycle-20260925T180000Z-v2r102.semantic.json",
            history=history,
            candidate_id=(
                "cycle-20260925T180000Z-v2r102.semantic.json@sha256:"
                + "0" * 64
            ),
            builder_succeeded=True,
        )
        self.assertEqual(codes, [])
        self.assertEqual(
            retry_lineage_errors(
                fresh,
                refusals=history,
                candidate_id=(
                    "cycle-20260925T180000Z-v2r102.semantic.json@sha256:"
                    + "0" * 64
                ),
            ),
            [],
        )

    def test_mixed_canonical_refusal_is_not_offered_as_repair_source(self):
        semantic = attested_semantic_candidate()
        semantic.pop("stage_outputs", None)
        semantic["cognitive_stages"] = []
        semantic["execution_receipt"] = {}
        semantic["generated_at"] = "2026-09-26T07:59:59Z"
        (self.staging / "cycle-v2r114.semantic.json").write_text(
            json.dumps(semantic), encoding="utf-8",
        )

        promoted, refusals = process_staging(
            self.staging, self.inputs, records=[],
        )

        self.assertEqual(promoted, [])
        self.assertEqual(len(refusals), 1)
        feedback = json.loads((self.staging / "FEEDBACK.json").read_text())
        contract = feedback["retry_contract"]
        self.assertNotIn("refused_source", contract)
        self.assertEqual(
            contract["refused_shape"]["canonical_only_keys"],
            ["cognitive_stages", "execution_receipt", "generated_at"],
        )
        self.assertIn("not repair material", contract["instruction"])
        self.assertNotIn("copy refused_source.path", contract["instruction"])

    def test_v78_duplicate_dispositions_repair_copies_immutable_archive(self):
        from .host_feedback import _retry_refused_source
        from .host_input_validator import (
            DuplicateJsonKeyError,
            decode_json,
        )

        semantic = attested_semantic_candidate()
        semantic["worker_research_dispositions"] = []
        compact = json.dumps(semantic, separators=(",", ":"))
        source = self.staging / "cycle-v78.semantic.json"
        source.write_text(
            compact[:-1] + ',"worker_research_dispositions":[]}',
            encoding="utf-8",
        )

        promoted, refusals = process_staging(
            self.staging, self.inputs, records=[],
        )

        self.assertEqual(promoted, [])
        self.assertIn(
            "duplicate_json_key:worker_research_dispositions",
            refusals[0]["reason"],
        )
        candidate_id = refusals[0]["candidate_id"]
        archived = self.staging / "rejected" / refusals[0]["archive"]
        immutable_bytes = archived.read_bytes()
        with self.assertRaises(DuplicateJsonKeyError):
            decode_json(immutable_bytes.decode("utf-8"))
        feedback = json.loads((self.staging / "FEEDBACK.json").read_text())
        contract = feedback["retry_contract"]
        refused_source = contract["refused_source"]
        self.assertEqual(
            refused_source["sha256"],
            hashlib.sha256(immutable_bytes).hexdigest(),
        )
        self.assertFalse(refused_source["accepted"])
        self.assertTrue(refused_source["repair_only"])
        self.assertIn("copy refused_source.path", contract["instruction"])
        self.assertIn("feedback publisher verified", contract["instruction"])
        self.assertIn("no host-side SHA-256 tool", contract["instruction"])
        self.assertNotIn("Verify refused_source.sha256", contract["instruction"])
        self.assertIn("never edit the archive", contract["instruction"])
        self.assertNotIn(
            "patch that exact semantic source", contract["instruction"],
        )
        self.assertIn("copy", refused_source["instruction"].lower())
        self.assertNotIn("edit this file in place", refused_source["instruction"])

        prefix, separator, suffix = immutable_bytes.decode("utf-8").rpartition(
            ',"worker_research_dispositions":[]}'
        )
        self.assertTrue(separator)
        self.assertEqual(suffix, "")
        corrected = decode_json(prefix + "}")
        corrected["cycle_id"] = "cycle-v78-corrected"
        corrected["corrects_candidate_id"] = candidate_id
        self.write("cycle-v78-corrected.semantic.json", corrected)

        promoted, refusals = process_staging(
            self.staging, self.inputs, records=[],
        )

        self.assertEqual(promoted, ["cycle-v78-corrected.json"])
        self.assertEqual(refusals, [])
        self.assertEqual(archived.read_bytes(), immutable_bytes)

        archived.write_bytes(immutable_bytes + b"\n")
        with self.assertRaisesRegex(
            ValueError, "refused_source_archive_digest_mismatch",
        ):
            _retry_refused_source(
                self.staging,
                {
                    "input": source.name,
                    "archive": archived.name,
                    "candidate_id": candidate_id,
                    "sha256": hashlib.sha256(immutable_bytes).hexdigest(),
                },
                [{"code": "duplicate_json_key"}],
            )

        tampered_retry = dict(corrected)
        tampered_retry["cycle_id"] = "cycle-v78-tampered-retry"
        self.write("cycle-v78-tampered-retry.semantic.json", tampered_retry)
        promoted, refusals = process_staging(
            self.staging, self.inputs, records=[],
        )
        self.assertEqual(promoted, [])
        self.assertIn(
            "retry_lineage_archive_digest_mismatch",
            refusals[0]["reason"],
        )

    def test_refused_slot_reflects_schedule_context_and_scopes_repair(self):
        semantic = semantic_candidate()
        semantic["cycle_id"] = "cycle-v120-slot"
        semantic["schedule_context"] = {
            "schema_version": 1,
            "task_id": "Sovereign Research IBKR hourly v2",
            "platform_run_id": semantic["cycle_id"],
            "expected_slot": "2026-09-26T16:57:00+00:00",
            "started_at": "2026-09-26T16:57:00+00:00",
            "source_observed_at": "2026-09-26T16:57:00+00:00",
            "trigger": "scheduled",
            "intervention": "none",
        }
        semantic["worker_research_dispositions"] = []
        compact = json.dumps(semantic, separators=(",", ":"))
        source = self.staging / "cycle-v120-slot.semantic.json"
        source.write_text(
            compact[:-1] + ',"worker_research_dispositions":[]}',
            encoding="utf-8",
        )

        promoted, refusals = process_staging(
            self.staging, self.inputs, records=[],
        )

        self.assertEqual(promoted, [])
        self.assertEqual(len(refusals), 1)
        feedback = json.loads((self.staging / "FEEDBACK.json").read_text())
        contract = feedback["retry_contract"]
        self.assertEqual(
            contract["refused_slot"], "2026-09-26T16:57:00+00:00",
        )
        self.assertIn("Same-slot only", contract["instruction"])
        self.assertIn(
            "retry_contract.refused_slot (2026-09-26T16:57:00+00:00)",
            contract["instruction"],
        )
        self.assertIn(
            "In any later slot, do not repair it; stage a fresh candidate "
            "for your own slot from next_candidate_template",
            contract["instruction"],
        )

    def test_refused_slot_falls_back_to_unknown_default_without_context(self):
        semantic = semantic_candidate()
        semantic["worker_research_dispositions"] = []
        compact = json.dumps(semantic, separators=(",", ":"))
        source = self.staging / "cycle-no-slot.semantic.json"
        source.write_text(
            compact[:-1] + ',"worker_research_dispositions":[]}',
            encoding="utf-8",
        )

        promoted, refusals = process_staging(
            self.staging, self.inputs, records=[],
        )

        self.assertEqual(promoted, [])
        self.assertEqual(len(refusals), 1)
        feedback = json.loads((self.staging / "FEEDBACK.json").read_text())
        contract = feedback["retry_contract"]
        self.assertIsNone(contract["refused_slot"])
        self.assertIn(
            "retry_contract.refused_slot could not be determined",
            contract["instruction"],
        )
        self.assertIn(
            "stage a fresh candidate for your own slot from "
            "next_candidate_template",
            contract["instruction"],
        )

    def test_parseable_v79_semantic_refusal_reuses_current_cycle_copy(self):
        from .host_input_validator import decode_json

        semantic = attested_semantic_candidate()
        semantic["cycle_id"] = "cycle-v79-current"
        semantic["worker_research_dispositions"] = []
        # Account evidence stays strict; the same origin defect on a scout
        # call is best-effort (dropped) since 2026-10-14.
        account_call = semantic["evidence_calls"][0]["call"]
        original_origin = account_call.get("capture_origin")
        account_call["capture_origin"] = "not_a_capture_origin"
        source = self.staging / "cycle-v79.semantic.json"
        source.write_text(json.dumps(semantic, indent=2) + "\n", encoding="utf-8")

        promoted, refusals = process_staging(
            self.staging, self.inputs, records=[],
        )

        self.assertEqual(promoted, [])
        self.assertIn("semantic_capture_origin", refusals[0]["reason"])
        archive = self.staging / "rejected" / refusals[0]["archive"]
        original = archive.read_bytes()
        feedback = json.loads((self.staging / "FEEDBACK.json").read_text())
        contract = feedback["retry_contract"]
        self.assertEqual(
            contract["refused_source"]["sha256"],
            hashlib.sha256(original).hexdigest(),
        )
        self.assertIn("copy refused_source.path", contract["instruction"])
        self.assertIn("structural comparison", contract["instruction"])
        self.assertNotIn(
            "patch that exact semantic source", contract["instruction"],
        )

        corrected = decode_json(original.decode("utf-8"))
        corrected["cycle_id"] = "cycle-v79-corrected"
        corrected["corrects_candidate_id"] = refusals[0]["candidate_id"]
        if original_origin is None:
            corrected["evidence_calls"][0]["call"].pop("capture_origin")
        else:
            corrected["evidence_calls"][0]["call"][
                "capture_origin"
            ] = original_origin
        self.write("cycle-v79-corrected.semantic.json", corrected)

        promoted, refusals = process_staging(
            self.staging, self.inputs, records=[],
        )

        self.assertEqual(promoted, ["cycle-v79-corrected.json"])
        self.assertEqual(refusals, [])
        self.assertEqual(archive.read_bytes(), original)

    def test_unparseable_semantic_refusal_exposes_verified_repair_source(self):
        source = self.staging / "cycle-broken.semantic.json"
        source.write_text('{"semantic_input_schema_version":1,', encoding="utf-8")

        promoted, refusals = process_staging(
            self.staging, self.inputs, records=[],
        )

        self.assertEqual(promoted, [])
        self.assertEqual(len(refusals), 1)
        feedback = json.loads((self.staging / "FEEDBACK.json").read_text())
        repair = feedback["retry_contract"]["refused_source"]
        self.assertEqual(
            repair["sha256"],
            hashlib.sha256(
                (self.root / repair["path"]).read_bytes()
            ).hexdigest(),
        )
        self.assertTrue(repair["repair_only"])
        self.assertIn(
            "lexical_edits_if_malformed",
            feedback["retry_contract"]["semantic_patch"],
        )

    def test_duplicate_key_predecode_surfaces_latent_semantic_targets(self):
        semantic = attested_semantic_candidate()
        existing_call = dict(semantic["evidence_calls"][0]["call"])
        existing_call.pop("tool", None)
        semantic["evidence_calls"].append({
            "producer": "web_research_alpha",
            "call": dict(existing_call),
        })
        semantic["evidence_calls"].append({
            "producer": "web_research_beta",
            "call": dict(existing_call),
        })
        source = self.staging / "cycle-latent.semantic.json"
        compact = json.dumps(semantic, separators=(",", ":"))
        source.write_text(
            compact[:-1]
            + ',"findings":[{"id":"duplicate","statement":"conflict"}]}',
            encoding="utf-8",
        )

        promoted, refusals = process_staging(
            self.staging,
            self.inputs,
            records=[],
        )

        self.assertEqual(promoted, [])
        self.assertIn(
            "duplicate_json_key:findings",
            refusals[0]["reason"],
        )
        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text()
        )
        targets = feedback["retry_contract"]["targets"]
        codes_with_pointers = [
            (target["code"], target["json_pointer"])
            for target in targets
        ]
        self.assertIn(("duplicate_json_key", "/"), codes_with_pointers)
        self.assertIn(
            ("semantic_tool_call_missing", "/evidence_calls/6/call/tool"),
            codes_with_pointers,
        )
        self.assertIn(
            ("semantic_tool_call_missing", "/evidence_calls/7/call/tool"),
            codes_with_pointers,
        )
        refused_source = feedback["retry_contract"].get("refused_source")
        self.assertIsNotNone(refused_source)
        self.assertTrue(refused_source["path"].startswith(
            f"{self.staging.name}/rejected/"
        ))
        self.assertEqual(refused_source["accepted"], False)
        self.assertEqual(refused_source["repair_only"], True)
        archive_name = refused_source["path"].rsplit("/", 1)[1]
        archived_path = self.staging / "rejected" / archive_name
        self.assertTrue(archived_path.is_file())
        self.assertEqual(
            hashlib.sha256(archived_path.read_bytes()).hexdigest(),
            refused_source["sha256"],
        )

    def test_conflicting_duplicate_scalar_stays_unprobeable(self):
        semantic = semantic_candidate()
        source = self.staging / "cycle-conflict.semantic.json"
        compact = json.dumps(semantic, separators=(",", ":"))
        source.write_text(
            compact[:-1] + ',"cycle_id":"cycle-conflict-different"}',
            encoding="utf-8",
        )

        promoted, refusals = process_staging(
            self.staging,
            self.inputs,
            records=[],
        )

        self.assertEqual(promoted, [])
        self.assertIn(
            "duplicate_json_key:cycle_id",
            refusals[0]["reason"],
        )
        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text()
        )
        targets = feedback["retry_contract"]["targets"]
        codes = {target["code"] for target in targets}
        self.assertIn("duplicate_json_key", codes)
        self.assertNotIn("semantic_tool_call_missing", codes)

    def test_malformed_semantic_recovers_top_level_schedule_context(self):
        semantic = attested_semantic_candidate()
        semantic["cycle_id"] = "cycle-20260923T005700Z-context"
        semantic["schedule_context"] = {
            "schema_version": 1,
            "task_id": "Sovereign Research IBKR hourly v2",
            "platform_run_id": semantic["cycle_id"],
            "expected_slot": "2026-09-23T00:57:00+00:00",
            "started_at": "2026-09-23T00:57:00+00:00",
            "source_observed_at": "2026-09-23T00:57:00+00:00",
            "trigger": "scheduled",
            "intervention": "none",
        }
        source = self.staging / "cycle-context.semantic.json"
        text = json.dumps(semantic, indent=2)
        malformed = text[:-2] + ',\n  BROKEN\n}'
        source.write_text(malformed, encoding="utf-8")

        promoted, refusals = process_staging(
            self.staging,
            self.inputs,
            records=[],
        )

        self.assertEqual(promoted, [])
        self.assertEqual(len(refusals), 1)
        rejection = json.loads(
            (self.staging / "rejected" / "REJECTIONS.jsonl")
            .read_text()
            .splitlines()[-1]
        )
        self.assertEqual(
            rejection["cycle_id"],
            "cycle-20260923T005700Z-context",
        )
        self.assertEqual(
            rejection["schedule_context"],
            semantic["schedule_context"],
        )
        archived = self.staging / "rejected" / rejection["archive"]
        self.assertEqual(
            archived.read_text(encoding="utf-8"),
            malformed,
        )

    def test_semantic_retry_lineage_survives_new_name_and_cycle_id(self):
        first = semantic_candidate()
        # An invalid decision status is strict core; research shape
        # (e.g. a missing finding) is best-effort since 2026-10-14 and no
        # longer refuses, so it can't exercise retry lineage anymore.
        first["decision"]["status"] = "maybe"
        self.write("first.semantic.json", first)
        _, refusals = process_staging(
            self.staging,
            self.inputs,
            records=[],
        )
        candidate_id = refusals[0]["candidate_id"]

        corrected = semantic_candidate()
        corrected["cycle_id"] = "cycle-semantic-correction"
        corrected["corrects_candidate_id"] = candidate_id
        self.write("second.semantic.json", corrected)
        promoted, second_refusals = process_staging(
            self.staging,
            self.inputs,
            records=[],
        )

        self.assertEqual(promoted, ["second.json"])
        self.assertEqual(second_refusals, [])
        canonical = json.loads(
            (self.inputs / "second.json").read_text(encoding="utf-8")
        )
        self.assertEqual(
            canonical["corrects_candidate_id"],
            candidate_id,
        )
        metadata = next(
            (
                path for path in (
                    self.staging / "accepted_sources"
                ).glob("second.semantic-*.json.build.json")
            ),
        )
        self.assertEqual(
            json.loads(metadata.read_text())["corrects_candidate_id"],
            candidate_id,
        )

    def test_retry_lineage_requires_an_existing_refusal(self):
        candidate = semantic_candidate()
        candidate["corrects_candidate_id"] = (
            "missing.semantic.json@sha256:" + "a" * 64
        )
        self.write("bad-reference.semantic.json", candidate)

        promoted, refusals = process_staging(
            self.staging,
            self.inputs,
            records=[],
        )

        self.assertEqual(promoted, [])
        self.assertIn(
            "retry_lineage_reference_missing:",
            refusals[0]["reason"],
        )

    def test_retry_lineage_rejects_self_reference(self):
        candidate_id = "self.semantic.json@sha256:" + "a" * 64
        value = {"corrects_candidate_id": candidate_id}

        codes = retry_lineage_errors(
            value,
            refusals=[],
            candidate_id=candidate_id,
        )

        self.assertEqual(codes, ["retry_lineage_self_reference"])

    def test_retry_lineage_stops_at_combined_invalid_ancestor(self):
        parent = "parent.semantic.json@sha256:" + "a" * 64
        codes = retry_lineage_errors(
            {"corrects_candidate_id": parent},
            refusals=[{
                "candidate_id": parent,
                "codes": [
                    "semantic_candidate_invalid:semantic_capture_origin|"
                    "/research/0/tool_calls/0/capture_origin|bad,"
                    "retry_lineage_reference_missing:older",
                ],
            }],
            candidate_id=(
                "child.semantic.json@sha256:" + "b" * 64
            ),
        )

        self.assertEqual(codes, [])

    def test_retry_lineage_rejects_existing_cycle(self):
        first = "first.semantic.json@sha256:" + "a" * 64
        second = "second.semantic.json@sha256:" + "b" * 64
        history = [
            {
                "candidate_id": first,
                "corrects_candidate_id": second,
                "codes": [],
            },
            {
                "candidate_id": second,
                "corrects_candidate_id": first,
                "codes": [],
            },
        ]

        codes = retry_lineage_errors(
            {"corrects_candidate_id": first},
            refusals=history,
            candidate_id="third.semantic.json@sha256:" + "c" * 64,
        )

        self.assertEqual(codes, [f"retry_lineage_cycle:{first}"])

    def test_privacy_refusal_erases_candidate_but_keeps_ledger_digest(self):
        value = sample_input(cycle_id="cycle-secret-erasure")
        call = value["research"][0]["tool_calls"][0]
        call["provenance"]["capture"].update({
            "schema_version": 2,
            "capture_origin": "direct_connector_response",
            "request_redactions": [],
            "reconstruction_status": "exact_response",
        })
        call["call"]["arguments"] = {
            "api_key": "sk-abcdefghijklmnop",
        }
        source = self.write("cycle-secret.json", value)

        promoted, refusals = process_staging(
            self.staging,
            self.inputs,
            records=[],
        )

        self.assertEqual(promoted, [])
        self.assertEqual(len(refusals), 1)
        self.assertTrue(refusals[0]["erased"])
        self.assertFalse(source.exists())
        self.assertFalse(list(
            (self.staging / "rejected").glob("cycle-secret-*.json")
        ))
        ledger = [
            json.loads(line)
            for line in (
                self.staging / "rejected" / "REJECTIONS.jsonl"
            ).read_text().splitlines()
        ]
        self.assertTrue(ledger[-1]["erased"])
        self.assertEqual(
            ledger[-1]["erasure_reason"],
            "unredacted_credential",
        )

    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp(prefix="host-staging-"))
        self.staging = self.root / "host_staging"
        self.inputs = self.root / "host_input"
        self.staging.mkdir()
        self.inputs.mkdir()
        (self.inputs / ".promotion_policy.json").write_text(
            json.dumps({"schema_version": 1, "legacy_files": []}),
            encoding="utf-8",
        )

    def write(self, name, value):
        path = self.staging / name
        text = value if isinstance(value, str) else json.dumps(value, indent=2)
        path.write_text(text, encoding="utf-8")
        return path

    def assert_best_effort_promotes(self, name, value, code, *, records):
        """``code`` is still detected but only warned (strict-core
        decision 2026-10-14): the candidate promotes byte-for-byte."""
        self.write(name, value)
        promoted, refusals = process_staging(
            self.staging, self.inputs, records=records,
        )
        self.assertEqual(refusals, [])
        self.assertEqual(promoted, [name])
        errors = validate_input(
            value,
            name,
            records=records,
            input_dir=self.inputs,
            require_full_schema=True,
        )
        detected = [error for error in errors if error.startswith(code)]
        self.assertTrue(detected, errors)
        self.assertEqual(
            {classify_error(error, value) for error in detected},
            {"quality"},
        )

    def write_schedule_contract(self):
        runs = self.root / "runs"
        runs.mkdir()
        (runs / "SCHEDULE.json").write_text(
            json.dumps({
                "schema_version": 1,
                "enabled": True,
                "task_id": "Sovereign Research IBKR hourly v2",
                "task_name": "Sovereign Research IBKR hourly v2",
                "timezone": "Europe/Prague",
                "cadence_minutes": 60,
                "anchor_at": "2026-09-20T12:57:00Z",
                "reliability_gate_activation_at": (
                    "2026-09-23T14:57:00Z"
                ),
                "grace_minutes": 15,
                "source_max_age_minutes": 30,
                "accounting_window_hours": 48,
                "min_workflow_version": 2,
                "effective_core_commit": "a" * 40,
                "effective_prompt_sha256": "b" * 64,
                "effective_host_input_schema_version": 1,
            }),
            encoding="utf-8",
        )

    def test_valid_candidate_is_promoted_byte_for_byte(self):
        source = self.write(
            "cycle-good.json",
            sample_input(cycle_id="cycle-good"),
        )
        original = source.read_bytes()
        promoted, refusals = process_staging(
            self.staging, self.inputs, records=[])
        target = self.inputs / "cycle-good.json"
        self.assertEqual(promoted, ["cycle-good.json"])
        self.assertEqual(refusals, [])
        self.assertFalse(source.exists())
        self.assertEqual(target.read_bytes(), original)
        self.assertEqual(
            marker_path(self.inputs, target.name).read_text().strip(),
            f"{target.name}@sha256:{content_sha256(target)}",
        )
        self.assertEqual(verify_canonical_inputs(self.inputs), [])

    def test_invalid_candidate_is_archived_and_never_promoted(self):
        self.write("cycle-bad.json", "PLACEHOLDER")
        promoted, refusals = process_staging(
            self.staging, self.inputs, records=[])
        self.assertEqual(promoted, [])
        self.assertEqual(len(refusals), 1)
        self.assertIn(
            "host_input_not_json_sentinel",
            refusals[0]["reason"],
        )
        rejected = list((self.staging / "rejected").glob("cycle-bad-*.json"))
        self.assertEqual(len(rejected), 1)
        self.assertEqual(rejected[0].read_text(), "PLACEHOLDER")
        self.assertFalse((self.inputs / "cycle-bad.json").exists())
        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text())
        self.assertEqual(feedback["staging_intake"]["promoted"], [])
        self.assertEqual(
            feedback["staging_intake"]["rejected"], ["cycle-bad.json"])

    def test_valid_candidate_survives_beside_a_refused_sibling(self):
        valid = self.write(
            "cycle-valid.json",
            sample_input(cycle_id="cycle-valid"),
        )
        valid_bytes = valid.read_bytes()
        self.write("cycle-invalid.json", "PLACEHOLDER")

        promoted, refusals = process_staging(
            self.staging,
            self.inputs,
            records=[],
        )

        self.assertEqual(promoted, ["cycle-valid.json"])
        self.assertEqual(len(refusals), 1)
        self.assertEqual(
            (self.inputs / "cycle-valid.json").read_bytes(),
            valid_bytes,
        )

    def test_missing_research_agenda_is_warned_not_refused(self):
        value = sample_input(cycle_id="cycle-missing-agenda")
        director = next(
            row for row in value["cognitive_stages"]
            if row["stage_id"] == "research_director")
        del director["output"]["research_agenda"]
        # Best-effort since the 2026-10-14 strict-core decision: warned
        # at admission (and quarantined at execution), not refused.
        self.assert_best_effort_promotes(
            "cycle-missing-agenda.json",
            value,
            "research_agenda_invalid:missing",
            records=[],
        )

    def test_future_as_of_points_to_the_timestamp(self):
        value = sample_input(cycle_id="cycle-future-time")
        future = "2999-09-18T18:45:00Z"
        value["as_of"] = future
        value["snapshot"]["as_of"] = future
        self.write("cycle-future-time.json", value)

        promoted, refusals = process_staging(
            self.staging, self.inputs, records=[])

        self.assertEqual(promoted, [])
        self.assertIn("as_of_in_future", refusals[0]["reason"])
        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text())
        self.assertIn(
            "/as_of",
            feedback["retry_contract"]["must_change_paths"],
        )

    def test_missing_research_allocation_is_warned_not_refused(self):
        value = sample_input(cycle_id="cycle-missing-allocation")
        director = next(
            row for row in value["cognitive_stages"]
            if row["stage_id"] == "research_director"
        )
        del director["output"]["research_agenda"]["allocation_plan"]
        # Best-effort since the 2026-10-14 strict-core decision: warned
        # at admission (and quarantined at execution), not refused.
        self.assert_best_effort_promotes(
            "cycle-missing-allocation.json",
            value,
            "research_allocation_required",
            records=[],
        )

    def test_invalid_forecast_is_warned_not_refused(self):
        value = forecast_input(
            forecast(),
            cycle_id="cycle-invalid-forecast",
        )
        del value["forecast_registrations"][0]["metric"]["source"]["field"]
        # Best-effort since the 2026-10-14 strict-core decision: warned
        # at admission (and quarantined at execution), not refused.
        self.assert_best_effort_promotes(
            "cycle-invalid-forecast.json",
            value,
            "forecast_source_invalid:0:metric:source:fields",
            records=[],
        )

    def test_uncorrected_forecast_promotes_without_retry(self):
        first = forecast_input(
            forecast(),
            cycle_id="cycle-forecast-retry",
        )
        del first["forecast_registrations"][0]["metric"]["source"]["field"]
        # Best-effort since the 2026-10-14 strict-core decision: the
        # uncorrected candidate is warned, not refused, so no retry is
        # needed to promote it.
        self.assert_best_effort_promotes(
            "cycle-forecast-retry.json",
            first,
            "forecast_source_invalid:0:metric:source:fields",
            records=[],
        )

    def test_invalid_forecast_outcome_is_warned_not_refused(self):
        value = outcome_input(stable_ref="ibkr://price/OTHER")
        # Best-effort since the 2026-10-14 strict-core decision: warned
        # at admission (and quarantined at execution), not refused.
        self.assert_best_effort_promotes(
            "cycle-invalid-outcome.json",
            value,
            "forecast_outcome_tool_call_invalid:0:stable_ref",
            records=[forecast_record()],
        )

    def test_uncorrected_forecast_outcome_promotes_without_retry(self):
        first = outcome_input(stable_ref="ibkr://price/OTHER")
        # Best-effort since the 2026-10-14 strict-core decision: the
        # uncorrected candidate is warned, not refused, so no retry is
        # needed to promote it.
        self.assert_best_effort_promotes(
            "cycle-outcome-retry.json",
            first,
            "forecast_outcome_tool_call_invalid:0:stable_ref",
            records=[forecast_record()],
        )

    def test_invalid_instruction_reconciliation_points_to_row(self):
        value = reconciliation_input()
        value["instruction_reconciliations"][0]["operator_observation"][
            "quote"
        ] = ""
        self.write("cycle-invalid-reconciliation.json", value)

        promoted, refusals = process_staging(
            self.staging,
            self.inputs,
            records=[proposal_record()],
        )

        self.assertEqual(promoted, [])
        self.assertIn(
            "instruction_reconciliation_operator_invalid:0:quote",
            refusals[0]["reason"],
        )
        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text())
        self.assertIn(
            "/instruction_reconciliations/0",
            feedback["retry_contract"]["must_change_paths"],
        )

    def test_corrected_instruction_reconciliation_can_promote(self):
        first = reconciliation_input()
        first["instruction_reconciliations"][0]["operator_observation"][
            "quote"
        ] = ""
        self.write("cycle-reconciliation-retry.json", first)
        promoted, refusals = process_staging(
            self.staging,
            self.inputs,
            records=[proposal_record()],
        )
        self.assertEqual(promoted, [])
        self.assertTrue(refusals)

        corrected = reconciliation_input()
        self.write("cycle-reconciliation-retry-fixed.json", corrected)
        promoted, refusals = process_staging(
            self.staging,
            self.inputs,
            records=[proposal_record()],
        )
        self.assertEqual(
            promoted,
            ["cycle-reconciliation-retry-fixed.json"],
        )
        self.assertEqual(refusals, [])

    def test_uncorrected_research_allocation_promotes_without_retry(self):
        first = sample_input(cycle_id="cycle-allocation-retry")
        director = next(
            row for row in first["cognitive_stages"]
            if row["stage_id"] == "research_director"
        )
        director["output"]["research_agenda"]["allocation_plan"][
            "rationale"
        ] = ""
        # Best-effort since the 2026-10-14 strict-core decision: the
        # uncorrected candidate is warned, not refused, so no retry is
        # needed to promote it.
        self.assert_best_effort_promotes(
            "cycle-allocation-retry.json",
            first,
            "research_allocation_plan_invalid",
            records=[],
        )

    def test_corrected_candidate_retry_can_use_durable_follow_up_ref(self):
        first = sample_input(cycle_id="cycle-allocation-candidate-retry")
        director = next(
            row for row in first["cognitive_stages"]
            if row["stage_id"] == "research_director"
        )
        del director["output"]["research_agenda"]["candidates"][0][
            "allocation_factors"
        ]
        # Best-effort since the 2026-10-14 strict-core decision: the
        # defective allocation candidate is warned, not refused.
        self.assert_best_effort_promotes(
            "cycle-allocation-candidate-retry.json",
            first,
            "research_allocation_candidate_invalid",
            records=[],
        )

        corrected = sample_input(
            cycle_id="cycle-allocation-candidate-retry-durable",
        )
        director = next(
            row for row in corrected["cognitive_stages"]
            if row["stage_id"] == "research_director"
        )
        agenda = director["output"]["research_agenda"]
        selected = agenda["candidates"][0]
        selected["portfolio_risk_ref"] = None
        selected["follow_up_ref"] = "candidate:prior-specialist"
        agenda["allocation_plan"]["portfolio_risk"] = 0
        agenda["allocation_plan"]["follow_up"] = 1
        records = [{
            "record_type": "cycle_stage",
            "payload": {
                "agent_id": "research_director",
                "output": {
                    "research_agenda": {
                        "candidates": [{
                            "candidate_id": "prior-specialist",
                        }],
                    },
                },
            },
        }]
        self.write("cycle-allocation-candidate-retry-fixed.json", corrected)
        promoted, refusals = process_staging(
            self.staging,
            self.inputs,
            records=records,
        )
        self.assertEqual(
            promoted,
            ["cycle-allocation-candidate-retry-fixed.json"],
        )
        self.assertEqual(refusals, [])

    def test_every_retry_required_state_has_a_satisfaction_handler(self):
        source = pathlib.Path(
            __file__
        ).with_name("staged_intake.py").read_text(encoding="utf-8")
        emitted = set(re.findall(
            r'required_state = "([a-z0-9_]+)"',
            source,
        ))
        handled = set(re.findall(
            r'required_state == "([a-z0-9_]+)"',
            source,
        ))
        handled.update(
            value
            for group in re.findall(
                r'required_state in \{([^}]+)\}',
                source,
                flags=re.DOTALL,
            )
            for value in re.findall(r'"([a-z0-9_]+)"', group)
        )
        self.assertEqual(
            emitted - handled,
            set(),
            f"retry states without handlers: {sorted(emitted - handled)}",
        )

    def test_missing_market_scout_stage_is_structural_refusal(self):
        value = sample_input(cycle_id="cycle-missing-market-scout")
        value["cognitive_stages"] = [
            row for row in value["cognitive_stages"]
            if row["stage_id"] != "market_scout"
        ]
        director = next(
            row for row in value["cognitive_stages"]
            if row["stage_id"] == "research_director"
        )
        director["depends_on"] = ["portfolio"]
        self.write("cycle-missing-market-scout.json", value)

        promoted, refusals = process_staging(
            self.staging, self.inputs, records=[])

        # market_scout_required is best-effort now, but a canonical input
        # whose stage graph lacks a core stage is structurally unexecutable
        # (strict core: the builder always emits every core stage).
        self.assertEqual(promoted, [])
        self.assertIn(
            "full_cycle_stage_missing:market_scout", refusals[0]["reason"],
        )
        self.assertNotIn("market_scout_required", refusals[0]["reason"])

    def test_missing_research_tool_provenance_is_warned_not_refused(self):
        value = post_effective_full_cycle(cycle_id="cycle-no-provenance")
        del value["research"][0]["tool_calls"][0]["provenance"]
        # Best-effort since the 2026-10-14 strict-core decision: warned
        # at admission (and quarantined at execution), not refused.
        self.assert_best_effort_promotes(
            "cycle-no-provenance.json",
            value,
            "tool_provenance_invalid:0:0:provenance_missing",
            records=[],
        )

    def test_invalid_opportunity_is_warned_not_refused(self):
        value = post_effective_full_cycle(
            cycle_id="cycle-invalid-opportunity",
            opportunity_updates=[{
                "event_id": "vrt-new",
                "opportunity_id": "vrt-special-situation",
                "from_state": None,
                "to_state": "new",
                "identity": {
                    "instrument": "VRT",
                    "instrument_type": "equity",
                    "strategy_family": "special_situations",
                    "direction": "long",
                },
                "thesis": "A corporate action may change earnings power.",
                "rationale": "Fresh evidence makes the idea worth retaining.",
                "evidence": ["stage:research_director"],
            }],
        )
        # Best-effort since the 2026-10-14 strict-core decision: warned
        # at admission (and quarantined at execution), not refused.
        self.assert_best_effort_promotes(
            "cycle-invalid-opportunity.json",
            value,
            "opportunity_update_identity_invalid:0:missing_fields:thesis_key",
            records=[],
        )

    def test_agenda_opportunity_error_is_warned_not_refused(self):
        value = post_effective_full_cycle(
            cycle_id="cycle-agenda-revisit-missing",
            opportunity_updates=[],
        )
        director = next(
            row for row in value["cognitive_stages"]
            if row["stage_id"] == "research_director"
        )
        candidates = director["output"]["research_agenda"]["candidates"]
        candidates.insert(0, {
            "candidate_id": "rejected-first",
            "scout_candidate_id": None,
            "opportunity_id": None,
            "distinct_from_opportunity_ids": [],
            "distinctness_reason": None,
            "instrument": "QQQQ",
            "strategy_family": "quality_at_discount",
            "trigger": "Fresh evidence rejected after comparison.",
            "selected": False,
            "selection_reason": "Lower expected information gain.",
            "rejection_reason": "No fresh valuation evidence.",
            "specialist_stage_id": "value_alternative",
        })
        selected = candidates[1]
        selected.update({
            "instrument": "VRT",
            "strategy_family": "special_situations",
            "opportunity_id": "vrt-special-situation",
        })
        scout = next(
            row for row in value["cognitive_stages"]
            if row["stage_id"] == "market_scout"
        )
        scout["output"]["market_scout_report"]["candidates"][0][
            "identity"
        ] = opportunity_record()["payload"]["identity"]
        # Best-effort since the 2026-10-14 strict-core decision: warned
        # at admission (and quarantined at execution), not refused.
        self.assert_best_effort_promotes(
            "cycle-agenda-revisit-missing.json",
            value,
            "opportunity_agenda_revisit_required:1:vrt-special-situation",
            records=[opportunity_record()],
        )

    def test_invalid_goal_creation_is_warned_not_refused(self):
        value = sample_input(
            cycle_id="cycle-invalid-goal",
            goal_observations=[goal_creation(baseline="unknown")],
        )
        # Best-effort since the 2026-10-14 strict-core decision: warned
        # at admission (and quarantined at execution), not refused.
        self.assert_best_effort_promotes(
            "cycle-invalid-goal.json",
            value,
            "goal_creation_invalid:0:baseline_not_numeric",
            records=[],
        )

    def test_missing_goal_mode_is_warned_not_refused(self):
        value = sample_input(
            cycle_id="cycle-missing-goal-mode",
            goal_observations=[{"goal_id": "goal-one"}],
        )
        # Best-effort since the 2026-10-14 strict-core decision: warned
        # at admission (and quarantined at execution), not refused.
        self.assert_best_effort_promotes(
            "cycle-missing-goal-mode.json",
            value,
            "goal_mode_invalid:0:missing",
            records=[],
        )

    def test_invalid_goal_progress_is_warned_not_refused(self):
        value = sample_input(
            cycle_id="cycle-invalid-progress",
            as_of="2026-09-16T15:00:00Z",
            goal_observations=[goal_progress(status="met")],
        )
        # Best-effort since the 2026-10-14 strict-core decision: warned
        # at admission (and quarantined at execution), not refused.
        self.assert_best_effort_promotes(
            "cycle-invalid-progress.json",
            value,
            "goal_progress_invalid:0:unexpected_field_status",
            records=[open_goal_record()],
        )

    def test_invalid_goal_close_is_warned_not_refused(self):
        value = sample_input(
            cycle_id="cycle-invalid-close",
            as_of="2026-09-17T15:00:00Z",
            goal_observations=[goal_close(status="met")],
        )
        sessions = value["market_sessions"]
        sessions["observed_at"] = "2026-09-17T15:00:00Z"
        sessions["overlap"] = "both_open"
        director = next(
            row for row in value["cognitive_stages"]
            if row["stage_id"] == "research_director"
        )
        director["output"]["research_agenda"]["allocation_plan"][
            "market_session_context"
        ] = "both_open"
        for market, local_time, next_close in (
            (
                sessions["markets"][0],
                "2026-09-17T17:00:00+02:00",
                "2026-09-17T17:30:00+02:00",
            ),
            (
                sessions["markets"][1],
                "2026-09-17T11:00:00-04:00",
                "2026-09-17T16:00:00-04:00",
            ),
        ):
            market["local_time"] = local_time
            market["status"] = "open"
            market["is_open"] = True
            market["next_close"] = next_close
        # Best-effort since the 2026-10-14 strict-core decision: warned
        # at admission (and quarantined at execution), not refused.
        self.assert_best_effort_promotes(
            "cycle-invalid-close.json",
            value,
            "goal_close_invalid:0:unexpected_field_status",
            records=[open_goal_record()],
        )

    def test_same_rejected_bytes_count_once(self):
        for _ in range(2):
            self.write("cycle-repeat.json", "PLACEHOLDER")
            process_staging(self.staging, self.inputs, records=[])
        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text())
        recurrence = feedback["refusal_recurrence"]
        self.assertEqual(
            recurrence["counts_by_code"]["host_input_not_json_sentinel"],
            1,
        )
        ledger = (
            self.staging / "rejected" / "REJECTIONS.jsonl"
        ).read_text().splitlines()
        self.assertEqual(len(ledger), 1)

    def test_distinct_rejected_bytes_under_same_name_count_separately(self):
        for content in ("PLACEHOLDER", "TODO"):
            self.write("cycle-repeat.json", content)
            process_staging(self.staging, self.inputs, records=[])
        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text())
        recurrence = feedback["refusal_recurrence"]
        self.assertEqual(
            recurrence["counts_by_code"]["host_input_not_json_sentinel"],
            2,
        )
        self.assertEqual(
            recurrence["inputs_by_code"]["host_input_not_json_sentinel"],
            ["cycle-repeat.json"],
        )
        self.assertEqual(
            len(recurrence["candidate_ids_by_code"][
                "host_input_not_json_sentinel"
            ]),
            2,
        )

    def test_no_candidate_refresh_updates_only_derived_feedback(self):
        structured = sample_input(cycle_id="cycle-structured")
        # A strict-core defect (lessons are best-effort since 2026-10-14).
        structured["as_of"] = "2999-09-18T18:45:00Z"
        structured["snapshot"]["as_of"] = "2999-09-18T18:45:00Z"
        self.write("cycle-structured.json", structured)
        process_staging(self.staging, self.inputs, records=[])
        path = self.staging / "FEEDBACK.json"
        stale = json.loads(path.read_text(encoding="utf-8"))
        original_reason = stale["refused"][0]["reason"]
        original_recurrence = stale["refusal_recurrence"]
        original_retry = stale["retry_contract"]
        original_last_validation = stale["last_validation"]
        original_older = stale["older_refusals_not_shown"]
        original_staging = stale["staging_intake"]
        stale["read_this_first"] = "No staged submission has been checked yet."
        stale["canonical_schema"] = {"path": "stale", "violations": ["old"]}
        stale["expected_input_shape"] = {"stale": True}
        path.write_text(json.dumps(stale, indent=2) + "\n", encoding="utf-8")

        process_staging(
            self.staging,
            self.inputs,
            records=[],
            refresh_feedback=True,
        )
        refreshed = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(refreshed["refused"][0]["reason"], original_reason)
        self.assertEqual(refreshed["refusal_recurrence"], original_recurrence)
        self.assertEqual(refreshed["retry_contract"], original_retry)
        self.assertEqual(
            refreshed["last_validation"], original_last_validation)
        self.assertEqual(
            refreshed["older_refusals_not_shown"], original_older)
        self.assertEqual(refreshed["staging_intake"], original_staging)
        self.assertNotIn("stale", refreshed["expected_input_shape"])
        self.assertEqual(refreshed["canonical_schema"]["violations"], [])
        self.assertIn(
            "json_pointer",
            refreshed["refused"][0]["what_to_fix"][0],
        )

        first_refresh = path.read_bytes()
        process_staging(
            self.staging,
            self.inputs,
            records=[],
            refresh_feedback=True,
        )
        self.assertEqual(path.read_bytes(), first_refresh)

    def test_refresh_reprobes_latest_archived_semantic_candidate(self):
        root = pathlib.Path(__file__).resolve().parent.parent
        matches = list(
            (root / "host_staging" / "rejected").glob(
                "*r112x9*.json"
            )
        )
        if not matches:
            self.skipTest("profile rejection corpus not present")
        source = matches[0]
        rejected = self.staging / "rejected"
        rejected.mkdir()
        archive = source.name
        (rejected / archive).write_bytes(source.read_bytes())
        input_name = (
            source.name.split(".semantic-", 1)[0]
            + ".semantic.json"
        )
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        candidate_id = f"{input_name}@sha256:{digest}"
        event = {
            "candidate_id": candidate_id,
            "input": input_name,
            "sha256": digest,
            "archive": archive,
            "refused_at": "2026-09-20T03:49:50Z",
            "codes": [
                "semantic_candidate_invalid:"
                "semantic_top_level_missing|"
                "/learning_stage_dispositions|"
                "learning_stage_dispositions"
            ],
            "correction_targets": [{
                "code": "semantic_top_level_missing",
                "json_pointer": "/learning_stage_dispositions",
                "required_state": "semantic_builder_valid",
            }],
        }
        (rejected / "REJECTIONS.jsonl").write_text(
            json.dumps(event) + "\n",
            encoding="utf-8",
        )
        (self.staging / "FEEDBACK.json").write_text(
            json.dumps({
                "refused": [{
                    "input": input_name,
                    "reason": (
                        "ValueError: invalid_host_input:"
                        f"{input_name}:semantic_candidate_invalid:"
                        "semantic_top_level_missing|"
                        "/learning_stage_dispositions|"
                        "learning_stage_dispositions"
                    ),
                    "candidate_id": candidate_id,
                    "archive": archive,
                    "what_to_fix": [],
                }],
                "retry_contract": {
                    "must_change_paths": [
                        "/learning_stage_dispositions"
                    ],
                },
            }),
            encoding="utf-8",
        )

        process_staging(
            self.staging,
            self.inputs,
            records=[],
            refresh_feedback=True,
        )

        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text()
        )
        self.assertGreaterEqual(
            len(feedback["retry_contract"]["targets"]),
            30,
        )

    def test_refresh_revalidates_built_archived_semantic_candidate(self):
        semantic = semantic_candidate()
        semantic["evidence_calls"].append({
            "producer": "market_scout",
            "tool_call_id": "scout-extra",
            "kind": "external_search",
            "tool": "web.search",
            "action": "web.search",
            "arguments": {"query": "fresh evidence"},
            "result": "Fresh evidence.",
            "observed_at": semantic["as_of"],
        })
        input_name = "cycle-refresh-built.semantic.json"
        body = json.dumps(semantic, indent=2) + "\n"
        digest = hashlib.sha256(body.encode()).hexdigest()
        archive = (
            "cycle-refresh-built.semantic-"
            f"{digest}.json"
        )
        rejected = self.staging / "rejected"
        rejected.mkdir()
        (rejected / archive).write_text(body, encoding="utf-8")
        candidate_id = f"{input_name}@sha256:{digest}"
        stale_target = {
            "code": "semantic_top_level_missing",
            "json_pointer": "/learning_stage_dispositions",
            "required_state": "semantic_builder_valid",
        }
        event = {
            "candidate_id": candidate_id,
            "input": input_name,
            "sha256": digest,
            "archive": archive,
            "refused_at": "2026-09-23T03:56:24Z",
            "codes": ["semantic_top_level_missing"],
            "correction_targets": [stale_target],
        }
        (rejected / "REJECTIONS.jsonl").write_text(
            json.dumps(event) + "\n",
            encoding="utf-8",
        )
        (self.staging / "FEEDBACK.json").write_text(
            json.dumps({
                "refused": [{
                    "input": input_name,
                    "reason": (
                        "ValueError: invalid_host_input:"
                        f"{input_name}:semantic_top_level_missing"
                    ),
                    "candidate_id": candidate_id,
                    "archive": archive,
                    "what_to_fix": [],
                }],
                "retry_contract": {
                    "targets": [stale_target],
                    "must_change_paths": [
                        "/learning_stage_dispositions"
                    ],
                },
            }),
            encoding="utf-8",
        )

        process_staging(
            self.staging,
            self.inputs,
            records=[],
            refresh_feedback=True,
        )

        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text()
        )
        target_codes = {
            target["code"]
            for target in feedback["retry_contract"]["targets"]
        }
        self.assertTrue(
            any(
                (
                    code.startswith("evidence_call_invalid:")
                    and code.endswith(":producer")
                )
                or code == "semantic_evidence_producer_invalid"
                for code in target_codes
            ),
            target_codes,
        )
        self.assertNotIn("semantic_top_level_missing", target_codes)

    def test_semantic_refusal_unions_schema_schedule_and_lineage_targets(self):
        self.write_schedule_contract()
        parent = semantic_candidate()
        parent["cycle_id"] = "cycle-20260923T145706Z-v2r66"
        parent["schedule_context"] = {
            "schema_version": 1,
            "task_id": "Sovereign Research IBKR hourly v2",
            "platform_run_id": parent["cycle_id"],
            "expected_slot": "2026-09-23T14:57:00Z",
            "started_at": "2026-09-23T14:57:06Z",
            "source_observed_at": "2026-09-23T14:57:06Z",
            "trigger": "scheduled",
            "intervention": "none",
        }
        del parent["learning_stage_dispositions"]
        parent_name = "cycle-20260923T145706Z-v2r66.semantic.json"
        self.write(parent_name, parent)
        _, parent_refusals = process_staging(
            self.staging,
            self.inputs,
            records=[],
        )
        self.assertEqual(len(parent_refusals), 1)

        child = semantic_candidate()
        child["cycle_id"] = "cycle-20260923T165706Z-v2r67"
        child["corrects_candidate_id"] = parent_name
        child["schedule_context"] = {
            "schema_version": 1,
            "task_id": "Sovereign Research IBKR hourly v2",
            "platform_run_id": child["cycle_id"],
            "expected_slot": "2026-09-23T16:57:00Z",
            "started_at": "2026-09-23T14:57:06Z",
            "source_observed_at": "2026-09-23T14:57:06Z",
            "trigger": "scheduled",
            "intervention": "none",
        }
        del child["learning_stage_dispositions"]
        child_name = "cycle-20260923T165706Z-v2r67.semantic.json"
        self.write(child_name, child)

        promoted, refusals = process_staging(
            self.staging,
            self.inputs,
            records=[],
        )

        self.assertEqual(promoted, [])
        self.assertEqual(len(refusals), 1)
        reason = refusals[0]["reason"]
        for code in (
            "semantic_candidate_invalid:semantic_top_level_missing",
            "schedule_context_expected_slot_mismatch",
            f"retry_lineage_reference_missing:{parent_name}",
        ):
            self.assertIn(code, reason)
        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text()
        )
        targets = {
            (
                target["code"].split(":", 1)[0],
                target["json_pointer"],
            )
            for target in feedback["retry_contract"]["targets"]
        }
        expected = {
            (
                "semantic_top_level_missing",
                "/learning_stage_dispositions",
            ),
            (
                "schedule_context_expected_slot_mismatch",
                "/schedule_context",
            ),
            (
                "retry_lineage_reference_missing",
                "/corrects_candidate_id",
            ),
        }
        self.assertTrue(expected <= targets, targets)
        lineage_fix = next(
            row
            for row in feedback["refused"][0]["what_to_fix"]
            if row["code"] == "retry_lineage_reference_missing"
        )
        self.assertIn("@sha256", lineage_fix["fix"])

        process_staging(
            self.staging,
            self.inputs,
            records=[],
            refresh_feedback=True,
        )
        refreshed = json.loads(
            (self.staging / "FEEDBACK.json").read_text()
        )
        refreshed_targets = {
            (
                target["code"].split(":", 1)[0],
                target["json_pointer"],
            )
            for target in refreshed["retry_contract"]["targets"]
        }
        self.assertTrue(expected <= refreshed_targets, refreshed_targets)

    def test_no_candidate_without_refresh_leaves_feedback_untouched(self):
        path = self.staging / "FEEDBACK.json"
        path.write_text('{"legacy":true}\n', encoding="utf-8")
        process_staging(self.staging, self.inputs, records=[])
        self.assertEqual(path.read_text(encoding="utf-8"), '{"legacy":true}\n')

    def test_refresh_refuses_malformed_existing_feedback(self):
        path = self.staging / "FEEDBACK.json"
        path.write_text('{"broken":', encoding="utf-8")
        with self.assertRaisesRegex(
            ValueError,
            "validation_feedback_unreadable",
        ):
            process_staging(
                self.staging,
                self.inputs,
                records=[],
                refresh_feedback=True,
            )

    def test_retry_is_bound_to_all_previous_correction_targets(self):
        candidate = self.staging / "cycle-sample-retry.json"
        first = retry_union_candidate()
        candidate.write_text(json.dumps(first, indent=2), encoding="utf-8")
        process_staging(self.staging, self.inputs, records=[])
        second = retry_union_candidate(additional_defect=True)
        candidate.write_text(json.dumps(second, indent=2), encoding="utf-8")
        _, refusals = process_staging(self.staging, self.inputs, records=[])
        reason = refusals[0]["reason"]
        # Only strict-core targets bind a retry since 2026-10-14: the
        # lesson, memory and research-agenda defects in this fixture are
        # best-effort (warned at execution), so they never became targets.
        repeated_targets = {"/tool_manifest_report/connectors"}
        for pointer in repeated_targets:
            self.assertIn(
                f"retry_target_unsatisfied:{pointer}|",
                reason,
            )
        for best_effort in (
            "/lessons/0/falsified_if",
            "/memory_distillation/memory_objects/0/claim_ids",
            "research_agenda|",
        ):
            self.assertNotIn(best_effort, reason)

        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text())
        recurrence = feedback["refusal_recurrence"]
        self.assertEqual(
            recurrence["counts_by_code"][
                "tool_manifest_connectors_must_be_nonempty_list"
            ],
            2,
        )
        for code in (
            "lesson_missing_falsified_if",
            "memory_object_invalid",
            "research_agenda_invalid",
        ):
            self.assertNotIn(code, recurrence["counts_by_code"])
        self.assertEqual(
            set(feedback["retry_contract"]["must_change_paths"]),
            repeated_targets | {
                "/learning_stage_dispositions",
            },
        )
        fixes = {
            row["code"]: row
            for row in feedback["refused"][0]["what_to_fix"]
        }
        self.assertEqual(
            fixes["tool_manifest_connectors_must_be_nonempty_list"][
                "json_pointer"
            ],
            "/tool_manifest_report/connectors",
        )

    def test_builder_blocker_does_not_falsely_fail_canonical_evidence(self):
        from .evidence_coverage import validate_evidence_coverage

        value = semantic_candidate()
        canonical = build_semantic_candidate(
            value, filename="cycle-valid.semantic.json",
        ).canonical
        self.assertFalse([
            code for code in validate_evidence_coverage(canonical)
            if code.startswith("evidence_call_invalid:4:")
        ])
        self.assertTrue(any(
            code.startswith("evidence_call_invalid:4:")
            for code in validate_evidence_coverage(value)
        ))
        selected = next(
            row["candidate_id"]
            for row in value["research_agenda"]["candidates"]
            if row["selected"] is True
        )
        del value["stage_outputs"][selected]
        parent = "cycle-parent.semantic.json@sha256:" + "a" * 64
        value["cycle_id"] = "cycle-child"
        value["corrects_candidate_id"] = parent
        target = {
            "code": (
                "evidence_call_invalid:4:provenance:"
                "host_summary_result_not_nonempty_string"
            ),
            "json_pointer": "/evidence_calls/4/call",
            "canonical_json_pointer": "/evidence_calls/4/call/provenance",
            "required_state": "valid_evidence_call",
        }
        current_targets = [{
            "code": issue.code,
            "json_pointer": issue.pointer,
            "required_state": "semantic_builder_valid",
        } for issue in probe_semantic_candidate(
            value, filename="cycle-child.semantic.json",
        )]
        self.assertIn(
            "/stage_outputs/" + selected,
            [row["json_pointer"] for row in current_targets],
        )
        history = [{
            "candidate_id": parent,
            "input": "cycle-parent.semantic.json",
            "correction_targets": [target],
        }]

        codes = _retry_preflight_codes_for_value(
            value,
            input_name="cycle-child.semantic.json",
            history=history,
            candidate_id="cycle-child.semantic.json@sha256:" + "b" * 64,
            builder_succeeded=False,
            current_semantic_targets=current_targets,
        )

        self.assertNotIn(
            "retry_target_unsatisfied:/evidence_calls/4/call|"
            "valid_evidence_call",
            codes,
        )

        bad = semantic_candidate()
        bad["cycle_id"] = "cycle-bad-evidence"
        bad["corrects_candidate_id"] = parent
        bad_call = bad["evidence_calls"][4]["call"]
        bad_call["result"] = ""
        bad_call["capture_origin"] = "host_summary"
        canonical_bad = build_semantic_candidate(
            bad, filename="cycle-bad-evidence.semantic.json",
        ).canonical
        bad_codes = _retry_preflight_codes_for_value(
            bad,
            input_name="cycle-bad-evidence.semantic.json",
            history=history,
            candidate_id="cycle-bad-evidence.semantic.json@sha256:" + "c" * 64,
            canonical_value=canonical_bad,
            builder_succeeded=True,
        )
        self.assertIn(
            "retry_target_unsatisfied:/evidence_calls/4/call|"
            "valid_evidence_call",
            bad_codes,
        )

    def test_retry_restores_distinct_original_targets_from_ancestor(self):
        parent = "cycle-parent.semantic.json@sha256:" + "a" * 64
        child = "cycle-child.semantic.json@sha256:" + "b" * 64
        pointer = "/research_agenda/candidates"
        required_state = "addresses_committed_question"
        original_targets = [{
            "code": (
                "research_direction_committed_question_unaddressed:"
                f"opportunity-{index}:question-{index}"
            ),
            "json_pointer": pointer,
            "required_state": required_state,
        } for index in (1, 2)]
        original_targets.append({
            "code": (
                "evidence_call_invalid:4:provenance:"
                "host_summary_result_not_nonempty_string"
            ),
            "json_pointer": "/evidence_calls/4/call",
            "canonical_json_pointer": "/evidence_calls/4/call/provenance",
            "required_state": "valid_evidence_call",
        })
        history = [{
            "candidate_id": parent,
            "input": "cycle-parent.semantic.json",
            "correction_targets": original_targets,
        }, {
            "candidate_id": child,
            "input": "cycle-child.semantic.json",
            "corrects_candidate_id": parent,
            "correction_targets": [{
                "code": (
                    f"retry_target_unsatisfied:{pointer}|{required_state}"
                ),
                "json_pointer": pointer,
                "required_state": required_state,
            }, {
                "code": (
                    "retry_target_unsatisfied:"
                    "/evidence_calls/4/call|valid_evidence_call"
                ),
                "json_pointer": "/evidence_calls/4/call",
                "required_state": "valid_evidence_call",
            }],
        }]

        targets = _retry_targets(
            history,
            input_name="cycle-next.semantic.json",
            cycle_id="cycle-next",
            corrects_candidate_id=child,
            lineage_declared=True,
        )

        self.assertEqual(
            {target["code"] for target in targets},
            {target["code"] for target in original_targets},
        )
        self.assertEqual(len(targets), 3)

    def test_pending_canonical_evidence_survives_reprobe_until_builder_recovers(
        self,
    ):
        # Row 1 (saved_instructions) stays INTEGRITY; market-session rows
        # now warn under warn-and-continue.
        parent = semantic_candidate()
        parent["cycle_id"] = "cycle-evidence-parent"
        call = parent["evidence_calls"][1]["call"]
        call["result"] = ""
        call["capture_origin"] = "host_summary"
        self.write("cycle-evidence-parent.semantic.json", parent)
        _, parent_refusals = process_staging(
            self.staging, self.inputs, records=[],
        )
        self.assertIn(
            "evidence_call_invalid:1:", parent_refusals[0]["reason"],
        )

        child = semantic_candidate()
        child["cycle_id"] = "cycle-builder-blocked"
        child["corrects_candidate_id"] = parent_refusals[0]["candidate_id"]
        selected = next(
            row["candidate_id"]
            for row in child["research_agenda"]["candidates"]
            if row["selected"] is True
        )
        del child["stage_outputs"][selected]
        self.write("cycle-builder-blocked.semantic.json", child)
        _, child_refusals = process_staging(
            self.staging, self.inputs, records=[],
        )
        self.assertIn(
            "semantic_stage_output_missing", child_refusals[0]["reason"],
        )
        self.assertNotIn(
            "retry_target_unsatisfied:/evidence_calls/1",
            child_refusals[0]["reason"],
        )
        feedback = json.loads((self.staging / "FEEDBACK.json").read_text())
        pending = [
            target for target in feedback["retry_contract"]["targets"]
            if target["code"].startswith("evidence_call_invalid:1:")
        ]
        self.assertTrue(pending)
        self.assertTrue(all(
            target.get("verification_status") == "pending_builder"
            for target in pending
        ))

        process_staging(
            self.staging, self.inputs, records=[], refresh_feedback=True,
        )
        refreshed = json.loads((self.staging / "FEEDBACK.json").read_text())
        self.assertTrue(any(
            target["code"].startswith("evidence_call_invalid:1:")
            and target.get("verification_status") == "pending_builder"
            for target in refreshed["retry_contract"]["targets"]
        ))

        corrected = semantic_candidate()
        corrected["cycle_id"] = "cycle-canonical-recovered"
        corrected["corrects_candidate_id"] = child_refusals[0]["candidate_id"]
        self.write("cycle-canonical-recovered.semantic.json", corrected)
        promoted, refusals = process_staging(
            self.staging, self.inputs, records=[],
        )

        self.assertEqual(promoted, ["cycle-canonical-recovered.json"])
        self.assertEqual(refusals, [])

    def test_retry_revalidates_parent_targets_before_enforcement(self):
        parent_id = seed_stale_semantic_retry(self.staging)
        child = semantic_candidate()
        child["cycle_id"] = "cycle-corrected-with-new-defect"
        child["corrects_candidate_id"] = parent_id
        child["unchanged_from_prior"] = ["decision"]
        candidate = self.staging / "cycle-child.semantic.json"
        candidate.write_text(
            json.dumps(child, indent=2) + "\n",
            encoding="utf-8",
        )

        _, refusals = process_staging(
            self.staging,
            self.inputs,
            records=[],
        )

        reason = refusals[0]["reason"]
        self.assertIn(
            "semantic_candidate_invalid:carry_forward_forbidden",
            reason,
        )
        self.assertNotIn("retry_target_unsatisfied", reason)
        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text()
        )
        self.assertEqual(
            feedback["retry_contract"]["must_change_paths"],
            ["/unchanged_from_prior"],
        )
        ledger = (
            self.staging / "rejected" / "REJECTIONS.jsonl"
        ).read_text(encoding="utf-8").splitlines()
        original = json.loads(ledger[0])
        self.assertEqual(
            original["correction_targets"][0]["json_pointer"],
            "/stage_outputs/scout-macro-specialist",
        )

    def test_retry_keeps_revalidated_target_when_still_invalid(self):
        parent_id = seed_stale_semantic_retry(self.staging)
        child = semantic_candidate()
        child["cycle_id"] = "cycle-still-mismatched"
        child["corrects_candidate_id"] = parent_id
        child["research_agenda"]["candidates"][0]["candidate_id"] = (
            "scout-macro-specialist"
        )
        # Two non-core stage_outputs keys: genuinely ambiguous, so the
        # widened stale-specialist repair declines and the mismatch this
        # test exercises still fires.
        child["stage_outputs"]["scout-other-specialist"] = dict(
            child["stage_outputs"]["macro_specialist"]
        )
        candidate = self.staging / "cycle-child.semantic.json"
        candidate.write_text(
            json.dumps(child, indent=2) + "\n",
            encoding="utf-8",
        )

        _, refusals = process_staging(
            self.staging,
            self.inputs,
            records=[],
        )

        reason = refusals[0]["reason"]
        # The renamed selected candidate is best-effort (deselected), but
        # the parent's still-unsatisfied target keeps binding the retry:
        # retry lineage is strict core.
        pointer = "/stage_outputs/scout-macro-specialist"
        self.assertIn(
            f"retry_target_unsatisfied:{pointer}|"
            "semantic_builder_valid",
            reason,
        )

    def test_long_valid_json_line_is_not_treated_as_a_syntax_error(self):
        value = sample_input(cycle_id="cycle-wide")
        value["research"][0]["finding"] = "x" * 12000
        source = self.write(
            "cycle-wide.json",
            json.dumps(value, separators=(",", ":")),
        )
        self.assertGreater(
            max(len(line) for line in source.read_text().splitlines()),
            10000,
        )
        promoted, refusals = process_staging(
            self.staging, self.inputs, records=[])
        self.assertEqual(promoted, ["cycle-wide.json"])
        self.assertEqual(refusals, [])

    def test_cli_returns_two_for_handled_candidate_refusal(self):
        self.write("cycle-bad.json", "PLACEHOLDER")
        result = main([
            "--staging-dir", str(self.staging),
            "--input-dir", str(self.inputs),
        ])
        self.assertEqual(result, 2)

    def test_non_utf8_file_is_archived_without_blocking_valid_candidate(self):
        bad = self.staging / "cycle-bad.json"
        original = b'{"cycle_id":"cycle-bad","value":"\xff"}'
        bad.write_bytes(original)
        self.write("cycle-good.json", sample_input(cycle_id="cycle-good"))
        promoted, refusals = process_staging(
            self.staging, self.inputs, records=[])
        self.assertEqual(promoted, ["cycle-good.json"])
        self.assertIn("host_input_not_utf8:", refusals[0]["reason"])
        rejected = list(
            (self.staging / "rejected").glob("cycle-bad-*.json"))
        self.assertEqual(len(rejected), 1)
        self.assertEqual(rejected[0].read_bytes(), original)

    def test_duplicate_json_key_is_refused(self):
        value = sample_input(cycle_id="cycle-original")
        text = '{"cycle_id":"cycle-duplicate",' + json.dumps(value)[1:]
        self.write("cycle-duplicate.json", text)
        promoted, refusals = process_staging(
            self.staging, self.inputs, records=[])
        self.assertEqual(promoted, [])
        self.assertIn(
            "duplicate_json_key:cycle_id",
            refusals[0]["reason"],
        )

    def test_malformed_feedback_includes_precise_context(self):
        self.write(
            "cycle-context.json",
            '{"cycle_id":"cycle-context","snapshot":{"source":"ibkr"}',
        )
        _, refusals = process_staging(
            self.staging, self.inputs, records=[])
        reason = refusals[0]["reason"]
        self.assertIn("line=1", reason)
        self.assertIn("column=", reason)
        self.assertIn("char=", reason)
        self.assertIn("open_depth=", reason)
        self.assertIn("open_containers=", reason)
        self.assertIn("context=", reason)
        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text())
        detail = feedback["refused"][0]["what_to_fix"][0]["detail"]
        self.assertIn("context=", detail)

    def test_synthetic_malformed_corpus_is_never_promoted(self):
        sources = sorted(MALFORMED_INTAKE_DIR.glob("cycle-sample-*.json"))
        self.assertEqual(len(sources), 7)
        originals = {}
        for source in sources:
            original = source.read_bytes()
            originals[source.name] = original
            (self.staging / source.name).write_bytes(original)
        promoted, refusals = process_staging(
            self.staging, self.inputs, records=[])
        self.assertEqual(promoted, [])
        self.assertEqual(
            {row["input"] for row in refusals},
            set(originals),
        )
        for name, original in originals.items():
            archived = list(
                (self.staging / "rejected").glob(
                    f"{pathlib.Path(name).stem}-*.json"))
            self.assertEqual(len(archived), 1)
            self.assertEqual(archived[0].read_bytes(), original)

    def test_multiline_malformed_archive_is_invalid_and_byte_preserved(self):
        source = (
            MALFORMED_INTAKE_DIR
            / "cycle-sample-multiline-truncated.json"
        )
        original = source.read_bytes()
        with self.assertRaises(json.JSONDecodeError) as caught:
            json.loads(original)
        self.assertGreater(caught.exception.lineno, 1)

        candidate = self.staging / source.name
        candidate.write_bytes(original)
        promoted, refusals = process_staging(
            self.staging, self.inputs, records=[])
        self.assertEqual(promoted, [])
        self.assertEqual([row["input"] for row in refusals], [source.name])
        archived = list(
            (self.staging / "rejected").glob(f"{source.stem}-*.json"))
        self.assertEqual(len(archived), 1)
        self.assertEqual(archived[0].read_bytes(), original)

    def test_marker_exists_before_candidate_moves_to_canonical(self):
        source = self.write(
            "cycle-atomic.json",
            sample_input(cycle_id="cycle-atomic"),
        )
        original_replace = pathlib.Path.replace

        def fail_candidate_move(path, target):
            if path == source:
                raise OSError("simulated move failure")
            return original_replace(path, target)

        with patch.object(pathlib.Path, "replace", fail_candidate_move):
            with self.assertRaisesRegex(
                StagingIntakeInfrastructureError,
                "simulated move failure",
            ):
                process_staging(self.staging, self.inputs, records=[])
        self.assertTrue(
            marker_path(self.inputs, source.name).exists(),
        )
        self.assertFalse((self.inputs / source.name).exists())
        self.assertEqual(verify_canonical_inputs(self.inputs), [])

    def test_promotion_failure_does_not_block_other_candidates(self):
        failed = self.write(
            "cycle-a-failed.json",
            sample_input(cycle_id="cycle-a-failed"),
        )
        self.write(
            "cycle-b-good.json",
            sample_input(cycle_id="cycle-b-good"),
        )
        original_replace = pathlib.Path.replace

        def fail_one_candidate(path, target):
            if path == failed:
                raise OSError("simulated promotion failure")
            return original_replace(path, target)

        with patch.object(pathlib.Path, "replace", fail_one_candidate):
            with self.assertRaisesRegex(
                StagingIntakeInfrastructureError,
                "simulated promotion failure",
            ):
                process_staging(self.staging, self.inputs, records=[])
        self.assertTrue(failed.exists())
        self.assertTrue((self.inputs / "cycle-b-good.json").exists())
        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text())
        self.assertEqual(
            feedback["staging_intake"]["promoted"],
            ["cycle-b-good.json"],
        )
        self.assertEqual(
            feedback["staging_intake"]["infrastructure_failures"][0]["input"],
            "cycle-a-failed.json",
        )

    def test_archive_failure_does_not_block_valid_candidate(self):
        failed = self.write("cycle-a-bad.json", "PLACEHOLDER")
        self.write(
            "cycle-b-good.json",
            sample_input(cycle_id="cycle-b-good"),
        )
        with patch(
            "runtime.staged_intake._archive_rejected",
            side_effect=OSError("simulated archive failure"),
        ):
            with self.assertRaisesRegex(
                StagingIntakeInfrastructureError,
                "simulated archive failure",
            ):
                process_staging(self.staging, self.inputs, records=[])
        self.assertTrue(failed.exists())
        self.assertTrue((self.inputs / "cycle-b-good.json").exists())

    def test_cli_returns_one_after_draining_an_io_failure(self):
        failed = self.write(
            "cycle-a-failed.json",
            sample_input(cycle_id="cycle-a-failed"),
        )
        self.write(
            "cycle-b-good.json",
            sample_input(cycle_id="cycle-b-good"),
        )
        original_replace = pathlib.Path.replace

        def fail_one_candidate(path, target):
            if path == failed:
                raise OSError("simulated promotion failure")
            return original_replace(path, target)

        with (
            patch.object(pathlib.Path, "replace", fail_one_candidate),
            patch(
                "runtime.staged_intake.load_journal_records",
                return_value=[],
            ),
        ):
            result = main([
                "--staging-dir", str(self.staging),
                "--input-dir", str(self.inputs),
            ])
        self.assertEqual(result, 1)
        self.assertTrue((self.inputs / "cycle-b-good.json").exists())

    def test_all_pending_candidates_are_drained(self):
        self.write("cycle-a.json", sample_input(cycle_id="cycle-a"))
        self.write("cycle-b.json", sample_input(cycle_id="cycle-b"))
        promoted, refusals = process_staging(
            self.staging, self.inputs, records=[])
        self.assertEqual(promoted, ["cycle-a.json", "cycle-b.json"])
        self.assertEqual(refusals, [])
        self.assertEqual(candidate_paths(self.staging), [])

    def test_filename_collision_is_rejected_without_overwrite(self):
        target = self.inputs / "cycle-same.json"
        promoted_bytes = json.dumps(
            sample_input(cycle_id="cycle-same"),
            indent=2,
        ).encode("utf-8")
        target.write_bytes(promoted_bytes)
        marker = marker_path(self.inputs, target.name)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(
            f"{target.name}@sha256:{content_sha256(target)}\n",
            encoding="utf-8",
        )
        self.write(
            "cycle-same.json",
            sample_input(cycle_id="cycle-new"),
        )
        _, refusals = process_staging(
            self.staging, self.inputs, records=[])
        self.assertIn(
            "staged_input_filename_collision:cycle-same.json",
            refusals[0]["reason"],
        )
        self.assertEqual(target.read_bytes(), promoted_bytes)

    def test_persisted_cycle_id_collision_is_rejected(self):
        value = sample_input(cycle_id="cycle-existing")
        self.write("cycle-new-name.json", value)
        _, refusals = process_staging(
            self.staging,
            self.inputs,
            records=[{
                "record_type": "cycle_receipt",
                "record_id": "cycle-receipt:cycle-existing",
                "payload": {
                    "snapshot_id": (
                        "old:" + input_fingerprint(value)
                    ),
                },
            }],
        )
        self.assertIn(
            "staged_cycle_id_collision:cycle-existing",
            refusals[0]["reason"],
        )

    def test_unexecuted_canonical_cycle_id_collision_is_rejected(self):
        (self.inputs / "existing.json").write_text(
            json.dumps(sample_input(cycle_id="cycle-existing")),
            encoding="utf-8",
        )
        (self.inputs / ".promotion_policy.json").write_text(
            json.dumps({
                "schema_version": 1,
                "legacy_files": ["existing.json"],
            }),
            encoding="utf-8",
        )
        self.write(
            "new-name.json",
            sample_input(cycle_id="cycle-existing"),
        )
        _, refusals = process_staging(
            self.staging, self.inputs, records=[])
        self.assertIn(
            "staged_cycle_id_collision:cycle-existing",
            refusals[0]["reason"],
        )

    def test_malformed_canonical_filename_still_reserves_cycle_id(self):
        (self.inputs / "cycle-existing.json").write_text(
            '{"cycle_id":"cycle-existing"',
            encoding="utf-8",
        )
        (self.inputs / ".promotion_policy.json").write_text(
            json.dumps({
                "schema_version": 1,
                "legacy_files": ["cycle-existing.json"],
            }),
            encoding="utf-8",
        )
        self.write(
            "new-name.json",
            sample_input(cycle_id="cycle-existing"),
        )
        _, refusals = process_staging(
            self.staging, self.inputs, records=[])
        self.assertIn(
            "staged_cycle_id_collision:cycle-existing",
            refusals[0]["reason"],
        )

    def test_direct_unpromoted_canonical_file_fails_verification(self):
        (self.inputs / "direct.json").write_text("{}", encoding="utf-8")
        self.assertEqual(
            verify_canonical_inputs(self.inputs),
            ["host_input_not_promoted:direct.json"],
        )

    def test_missing_policy_fails_closed(self):
        (self.inputs / ".promotion_policy.json").unlink()
        _, refusals = process_staging(
            self.staging, self.inputs, records=[])
        self.assertEqual(
            refusals,
            [{
                "input": "host_input",
                "reason": "ValueError: host_promotion_policy_missing",
            }],
        )

    def test_missing_policy_never_moves_a_valid_candidate(self):
        (self.inputs / ".promotion_policy.json").unlink()
        candidate = self.write(
            "cycle-policy-blocked.json",
            sample_input(cycle_id="cycle-policy-blocked"),
        )

        promoted, refusals = process_staging(
            self.staging,
            self.inputs,
            records=[],
        )

        self.assertEqual(promoted, [])
        self.assertTrue(candidate.is_file())
        self.assertFalse(
            (self.inputs / "cycle-policy-blocked.json").exists()
        )
        self.assertEqual(
            refusals[0]["reason"],
            "ValueError: host_promotion_policy_missing",
        )

    def test_missing_policy_does_not_mark_direct_input_promoted(self):
        (self.inputs / ".promotion_policy.json").unlink()
        direct = self.inputs / "direct.json"
        direct.write_text(
            json.dumps(sample_input(cycle_id="cycle-direct-policy")),
            encoding="utf-8",
        )
        from .host_publication import is_promoted_input

        self.assertFalse(is_promoted_input(direct))

    def test_missing_policy_keeps_pre_policy_legacy_replay_compatible(self):
        (self.inputs / ".promotion_policy.json").unlink()
        legacy = self.inputs / "legacy.json"
        legacy.write_text(
            json.dumps({"source": "legacy"}),
            encoding="utf-8",
        )
        from .host_publication import is_promoted_input

        self.assertTrue(is_promoted_input(legacy))


class UnvalidatedCanonicalQuarantineTests(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp(prefix="host-unvalidated-"))
        self.staging = self.root / "host_staging"
        self.inputs = self.root / "host_input"
        self.staging.mkdir()
        self.inputs.mkdir()
        (self.inputs / ".promotion_policy.json").write_text(
            json.dumps({"schema_version": 1, "legacy_files": []}),
            encoding="utf-8",
        )

    def write_input(self, name, body):
        path = self.inputs / name
        if isinstance(body, bytes):
            path.write_bytes(body)
        else:
            path.write_text(body, encoding="utf-8")
        return path

    def write_staging(self, name, value):
        path = self.staging / name
        text = value if isinstance(value, str) else json.dumps(value, indent=2)
        path.write_text(text, encoding="utf-8")
        return path

    def quarantine_archive(self, name, digest):
        path = pathlib.Path(name)
        return (
            self.staging / "rejected" / "unvalidated"
            / f"{path.stem}-{digest}{path.suffix}"
        )

    def marker_archive(self, name, digest):
        path = pathlib.Path(name)
        return (
            self.staging / "rejected" / "unvalidated"
            / f"{path.stem}-{digest}{path.suffix}"
        )

    def test_missing_marker_quarantines_exact_bytes_and_is_idempotent(self):
        body = b'{"cycle_id":"cycle-quarantine"}\n'
        self.write_input("cycle-quarantine.json", body)

        promoted, refusals = process_staging(self.staging, self.inputs, records=[])

        self.assertEqual(promoted, [])
        self.assertEqual([row["input"] for row in refusals], [
            "cycle-quarantine.json",
        ])
        self.assertIn(
            "host_input_not_promoted:cycle-quarantine.json",
            refusals[0]["reason"],
        )
        digest = hashlib.sha256(body).hexdigest()
        archive = self.quarantine_archive("cycle-quarantine.json", digest)
        self.assertEqual(archive.read_bytes(), body)
        self.assertFalse((self.inputs / "cycle-quarantine.json").exists())
        self.assertEqual(verify_canonical_inputs(self.inputs), [])

        self.write_input("cycle-quarantine.json", body)
        promoted_again, refusals_again = process_staging(
            self.staging, self.inputs, records=[]
        )

        self.assertEqual(promoted_again, [])
        self.assertEqual([row["input"] for row in refusals_again], [
            "cycle-quarantine.json",
        ])
        self.assertEqual(archive.read_bytes(), body)
        self.assertFalse((self.inputs / "cycle-quarantine.json").exists())
        self.assertEqual(verify_canonical_inputs(self.inputs), [])

    def test_mismatched_marker_quarantines_marker_bytes_exactly(self):
        body = b'{"cycle_id":"cycle-marker"}\n'
        marker_bytes = b"cycle-marker.json@sha256:deadbeef\n"
        self.write_input("cycle-marker.json", body)
        marker = marker_path(self.inputs, "cycle-marker.json")
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_bytes(marker_bytes)

        promoted, refusals = process_staging(self.staging, self.inputs, records=[])

        self.assertEqual(promoted, [])
        self.assertEqual([row["input"] for row in refusals], [
            "cycle-marker.json",
        ])
        source_digest = hashlib.sha256(body).hexdigest()
        marker_digest = hashlib.sha256(marker_bytes).hexdigest()
        source_archive = self.quarantine_archive(
            "cycle-marker.json",
            source_digest,
        )
        marker_archive_path = self.marker_archive(
            "cycle-marker.json.sha256",
            marker_digest,
        )
        self.assertEqual(source_archive.read_bytes(), body)
        self.assertEqual(marker_archive_path.read_bytes(), marker_bytes)
        self.assertFalse((self.inputs / "cycle-marker.json").exists())
        self.assertFalse(marker.exists())
        self.assertEqual(verify_canonical_inputs(self.inputs), [])

    def test_accepted_input_never_moves_even_if_parse_fails(self):
        body = b'{"cycle_id":"accepted"\n'
        self.write_input("accepted.json", body)

        with self.assertRaises(StagingIntakeInfrastructureError) as ctx:
            process_staging(
                self.staging,
                self.inputs,
                records=[{
                    "record_type": "cycle_receipt",
                    "record_id": "cycle-receipt:cycle-accepted",
                    "payload": {
                        "snapshot_id": "accepted:abc123",
                        "cycle_id": "cycle-accepted",
                    },
                }],
            )

        self.assertIn("host_input_already_accepted:accepted.json", str(ctx.exception))
        self.assertEqual((self.inputs / "accepted.json").read_bytes(), body)
        self.assertFalse((self.staging / "rejected").exists())

    def test_accepted_input_never_moves_when_cycle_id_matches_receipt(self):
        body = json.dumps({"cycle_id": "cycle-accepted"}).encode("utf-8")
        self.write_input("fresh.json", body)

        with self.assertRaises(StagingIntakeInfrastructureError) as ctx:
            process_staging(
                self.staging,
                self.inputs,
                records=[{
                    "record_type": "cycle_receipt",
                    "record_id": "cycle-receipt:cycle-accepted",
                    "payload": {
                        "snapshot_id": "other:abc123",
                        "cycle_id": "cycle-accepted",
                    },
                }],
            )

        self.assertIn("host_input_already_accepted:fresh.json", str(ctx.exception))
        self.assertEqual((self.inputs / "fresh.json").read_bytes(), body)
        self.assertFalse((self.staging / "rejected").exists())

    def test_unvalidated_poison_does_not_block_valid_staging_candidate(self):
        poison = b'{"cycle_id":"cycle-poison"}\n'
        self.write_input("cycle-poison.json", poison)
        self.write_staging(
            "cycle-v89.semantic.json",
            semantic_candidate(),
        )

        promoted, refusals = process_staging(self.staging, self.inputs, records=[])

        self.assertEqual(promoted, ["cycle-v89.json"])
        self.assertEqual([row["input"] for row in refusals], [
            "cycle-poison.json",
        ])
        digest = hashlib.sha256(poison).hexdigest()
        archive = self.quarantine_archive("cycle-poison.json", digest)
        self.assertEqual(archive.read_bytes(), poison)
        self.assertFalse((self.inputs / "cycle-poison.json").exists())
        self.assertTrue((self.inputs / "cycle-v89.json").exists())
        self.assertEqual(verify_canonical_inputs(self.inputs), [])

    def test_unvalidated_archive_collision_fails_closed_without_overwrite(self):
        body = b'{"cycle_id":"cycle-collision"}\n'
        self.write_input("cycle-collision.json", body)
        digest = hashlib.sha256(body).hexdigest()
        archive = self.quarantine_archive("cycle-collision.json", digest)
        archive.parent.mkdir(parents=True, exist_ok=True)
        archive.write_bytes(b"preexisting-different-bytes")

        with self.assertRaises(StagingIntakeInfrastructureError) as ctx:
            process_staging(self.staging, self.inputs, records=[])

        self.assertIn("rejected_archive_collision", str(ctx.exception))
        self.assertEqual((self.inputs / "cycle-collision.json").read_bytes(), body)
        self.assertEqual(
            archive.read_bytes(),
            b"preexisting-different-bytes",
        )


class StagedWorkflowContractTests(unittest.TestCase):
    def test_promoting_workflow_is_serial_and_fails_publication_errors(self):
        root = code_root()
        text = (
            root
            / "profile_templates"
            / ".github"
            / "workflows"
            / "host-cycle.yml"
        ).read_text()
        self.assertIn("cancel-in-progress: false", text)
        self.assertIn("--staging-dir host_staging", text)
        self.assertIn("--verify-canonical", text)
        self.assertIn("publication failed after 3 attempts", text)
        self.assertIn("steps.intake.outputs.rc == '2'", text)
        self.assertIn("Candidate refused safely", text)
        self.assertIn('if [ "$rc" != "0" ] && [ "$rc" != "2" ]', text)
        self.assertIn("python3 -P -m runtime.run_host_cycle", text)
        self.assertIn("AuditJournal", text)
        self.assertNotIn("Fail the run if an input was refused", text)
        self.assertNotIn("rebase conflicted; a later push already moved", text)
        self.assertIn("git add -A tool_artifacts/", text)
        self.assertIn("github.event.repository.private", text)
        self.assertIn("python3 -P -m runtime.profile_health", text)
        self.assertIn("profile code shadow present", text)
        self.assertIn("name: Execute or finalize accepted inputs", text)
        self.assertNotIn(
            "name: Execute accepted candidate\n"
            "        if: steps.intake.outputs.promoted != '0'",
            text,
        )
        self.assertIn("steps.intake.outputs.promoted != '0'", text)


class SemanticScheduleErrorsUseFilledContextTests(unittest.TestCase):
    def test_absent_mechanical_constants_report_no_extra_schedule_errors(self):
        from .schedule_ledger import load_schedule_contract
        from .staged_intake import _semantic_schedule_errors

        root = pathlib.Path(tempfile.mkdtemp(prefix="schedule-fill-"))
        (root / "runs").mkdir()
        (root / "runs" / "SCHEDULE.json").write_text(json.dumps({
            "schema_version": 1,
            "enabled": True,
            "task_id": "synthetic-hourly",
            "task_name": "synthetic-hourly",
            "timezone": "UTC",
            "cadence_minutes": 60,
            "anchor_at": "2026-10-12T08:57:00+00:00",
            "grace_minutes": 30,
            "source_max_age_minutes": 30,
            "accounting_window_hours": 48,
            "min_workflow_version": 2,
            "effective_core_commit": "a" * 40,
            "effective_prompt_sha256": "b" * 64,
            "effective_host_input_schema_version": 1,
        }), encoding="utf-8")
        contract = load_schedule_contract(root)
        context = {
            "platform_run_id": None,
            "expected_slot": "2026-10-12T08:57:00+00:00",
            "started_at": "2026-10-12T09:01:56+00:00",
            "source_observed_at": "2026-10-12T09:24:37+00:00",
            "trigger": "scheduled",
            "intervention": "none",
        }
        value = {
            "cycle_id": "cycle-20261012T090156Z-fill",
            "as_of": "2026-10-12T09:24:37+00:00",
            "schedule_context": dict(context),
        }
        explicit = dict(value, schedule_context={
            **context,
            "schema_version": 2,
            "task_id": contract["task_id"],
            "platform_run_id_status": "unavailable",
        })

        absent_errors = _semantic_schedule_errors(
            value, input_dir=root / "host_input", contract=contract,
        )
        explicit_errors = _semantic_schedule_errors(
            explicit, input_dir=root / "host_input", contract=contract,
        )

        self.assertEqual(absent_errors, explicit_errors)
        for code in ("schedule_context_schema_version",
                     "schedule_context_task_id",
                     "schedule_context_platform_run_id"):
            self.assertFalse(any(e.startswith(code) for e in absent_errors))
        self.assertNotIn("schema_version", value["schedule_context"])


if __name__ == "__main__":
    unittest.main()


class IdleHistoryRefreshTests(unittest.TestCase):
    def test_idle_refresh_does_not_revalidate_unsurfaced_archives(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            staging, inputs = root / "host_staging", root / "host_input"
            rejected = staging / "rejected"
            rejected.mkdir(parents=True)
            inputs.mkdir()
            (inputs / ".promotion_policy.json").write_text(json.dumps({
                "schema_version": 1, "legacy_files": [],
            }))
            history = []
            for index in range(3):
                name = f"cycle-old-{index}.semantic.json"
                archive = f"archive-{index}.json"
                (rejected / archive).write_text(json.dumps({
                    "semantic_input_schema_version": 1,
                    "cycle_id": f"cycle-old-{index}",
                }))
                history.append({
                    "input": name, "archive": archive,
                    "candidate_id": f"{name}@sha256:{index}",
                })
            ledger = rejected / "REJECTIONS.jsonl"
            body = "".join(json.dumps(row) + "\n" for row in history)
            ledger.write_text(body)
            (staging / "FEEDBACK.json").write_text(json.dumps({"refused": []}))
            with patch(
                "runtime.staged_intake._semantic_reason",
                return_value=(None, None, []),
            ) as revalidate:
                promoted, refused = process_staging(
                    staging, inputs, records=[], refresh_feedback=True,
                )
            revalidate.assert_not_called()
            self.assertEqual((promoted, refused), ([], []))
            self.assertEqual(ledger.read_text(), body)


class FocusedRunFullReviewFieldTests(unittest.TestCase):
    def test_forecast_in_focused_run_is_dropped_with_warning(self):
        from runtime.staged_intake import _drop_focused_full_review_fields
        value = {
            "host_work": {"work_id": "w"},
            "forecast_registrations": [{"forecast_id": "f"}],
            "order_instruction_activity": [{"operation": "create"}],
            "findings": [],
        }
        cleaned, warnings = _drop_focused_full_review_fields(value)
        self.assertNotIn("forecast_registrations", cleaned)
        self.assertIn("order_instruction_activity", cleaned)
        self.assertEqual(len(warnings), 1)
        self.assertIn("/forecast_registrations", warnings[0])

    def test_full_review_is_untouched(self):
        from runtime.staged_intake import _drop_focused_full_review_fields
        value = {"forecast_registrations": [{"forecast_id": "f"}]}
        cleaned, warnings = _drop_focused_full_review_fields(value)
        self.assertIs(cleaned, value)
        self.assertEqual(warnings, ())


class CandidateCrashRefusalTests(unittest.TestCase):
    """Desk validation round 5 L33: a semantic candidate whose validation
    raised (``"decision": null``, an enum sent as a list, an int where a
    list goes) aborted the whole intake run. The file stayed in
    host_staging/, the host got no refusal, and every later-sorted candidate
    was blocked. It is now an archived staged_candidate_crash refusal."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="crash-intake-")
        self.addCleanup(temporary.cleanup)
        self.root = pathlib.Path(temporary.name)
        self.staging = self.root / "host_staging"
        self.inputs = self.root / "host_input"
        self.staging.mkdir()
        self.inputs.mkdir()
        (self.inputs / ".promotion_policy.json").write_text(
            json.dumps({"schema_version": 1, "legacy_files": []}),
            encoding="utf-8",
        )

    def stage(self, name, value):
        (self.staging / name).write_text(
            json.dumps(value, indent=2), encoding="utf-8")

    def stage_pair(self, mutate):
        bad = attested_semantic_candidate()
        bad["cycle_id"] = "cycle-a-bad"
        mutate(bad)
        good = attested_semantic_candidate()
        good["cycle_id"] = "cycle-b-good"
        self.stage("cycle-a-bad.semantic.json", bad)
        self.stage("cycle-b-good.semantic.json", good)

    def ledger(self):
        path = self.staging / "rejected" / "REJECTIONS.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()]

    def test_crash_is_refused_archived_and_the_next_candidate_promotes(self):
        self.stage_pair(lambda value: value.__setitem__("decision", None))

        with patch("sys.stderr"):
            promoted, refusals = process_staging(
                self.staging, self.inputs, records=[])

        self.assertEqual(promoted, ["cycle-b-good.json"])
        self.assertEqual(len(refusals), 1)
        refusal = refusals[0]
        self.assertEqual(refusal["input"], "cycle-a-bad.semantic.json")
        self.assertIn(
            "staged_candidate_crash:AttributeError|'NoneType' object has no "
            "attribute 'get'",
            refusal["reason"],
        )
        self.assertFalse(refusal["erased"])
        self.assertTrue((self.staging / "rejected" / refusal["archive"])
                        .is_file())
        self.assertFalse(
            (self.staging / "cycle-a-bad.semantic.json").exists())
        self.assertEqual(
            [row["candidate_id"] for row in self.ledger()],
            [refusal["candidate_id"]],
        )
        self.assertEqual(self.ledger()[0]["codes"], [
            "staged_candidate_crash:AttributeError|'NoneType' object has no "
            "attribute 'get'",
        ])
        feedback = json.loads((self.staging / "FEEDBACK.json").read_text())
        fixes = feedback["refused"][-1]["what_to_fix"]
        self.assertEqual(fixes[0]["code"], "staged_candidate_crash")
        self.assertIn("wrong type", fixes[0]["means"])
        self.assertEqual(
            feedback["staging_intake"]["promoted"], ["cycle-b-good.json"])

    def test_every_round_five_shape_is_refused_never_promoted(self):
        shapes = {
            "decision_string": lambda v: v.__setitem__("decision", "WAIT"),
            "findings_int": lambda v: v.__setitem__("findings", 3),
            "research_int": lambda v: v.__setitem__("research", 7),
            "overlap_list": lambda v: v["market_sessions"].__setitem__(
                "overlap", ["both_open"]),
        }
        for label, mutate in shapes.items():
            with self.subTest(label):
                self.setUp()
                self.stage_pair(mutate)
                with patch("sys.stderr"):
                    promoted, refusals = process_staging(
                        self.staging, self.inputs, records=[])
                self.assertEqual(promoted, ["cycle-b-good.json"])
                self.assertEqual(
                    [row["input"] for row in refusals],
                    ["cycle-a-bad.semantic.json"],
                )
                self.assertIn("staged_candidate_crash:", refusals[0]["reason"])
                self.assertFalse((self.inputs / "cycle-a-bad.json").exists())

    def test_main_reports_a_handled_refusal_not_a_process_failure(self):
        self.stage_pair(lambda value: value.__setitem__("decision", None))
        with patch("runtime.staged_intake.load_journal_records",
                   return_value=[]), patch("sys.stderr"), patch("sys.stdout"):
            code = main([
                "--staging-dir", str(self.staging),
                "--input-dir", str(self.inputs),
            ])
        # 2 = refused input handled; 1 is reserved for process failures.
        self.assertEqual(code, 2)
        self.assertTrue((self.inputs / "cycle-b-good.json").exists())

    def test_idle_refresh_and_a_corrected_retry_survive_the_crash_refusal(self):
        self.stage_pair(lambda value: value.__setitem__("findings", 3))
        with patch("sys.stderr"):
            _, refusals = process_staging(
                self.staging, self.inputs, records=[])
            self.assertEqual(
                process_staging(self.staging, self.inputs, records=[],
                                refresh_feedback=True),
                ([], []),
            )
            fixed = semantic_candidate()
            fixed["cycle_id"] = "cycle-a-bad"
            fixed["corrects_candidate_id"] = refusals[0]["candidate_id"]
            self.stage("cycle-a-bad-2.semantic.json", fixed)
            promoted, retry_refusals = process_staging(
                self.staging, self.inputs, records=[])
        self.assertEqual(retry_refusals, [])
        self.assertEqual(promoted, ["cycle-a-bad-2.json"])

    def test_a_crash_outside_the_semantic_builder_is_refused_too(self):
        self.stage_pair(lambda value: None)
        real = _retry_preflight_codes_for_value

        def raising(value, **kwargs):
            if kwargs["input_name"].startswith("cycle-a-bad"):
                raise KeyError("decision")
            return real(value, **kwargs)

        with patch("runtime.staged_intake._retry_preflight_codes_for_value",
                   side_effect=raising), patch("sys.stderr"):
            promoted, refusals = process_staging(
                self.staging, self.inputs, records=[])
        self.assertEqual(promoted, ["cycle-b-good.json"])
        # Only the type: a KeyError message can quote candidate data.
        self.assertTrue(refusals[0]["reason"].endswith(
            ":staged_candidate_crash:KeyError"))
        self.assertTrue(refusals[0]["archive"])

    def test_a_crashing_candidate_carrying_a_credential_is_erased(self):
        def mutate(value):
            value["decision"] = None
            value["research"][0]["api_key"] = "sk-" + "a" * 24

        self.stage_pair(mutate)
        with patch("sys.stderr"):
            _, refusals = process_staging(
                self.staging, self.inputs, records=[])
        self.assertTrue(refusals[0]["erased"])
        self.assertIsNone(refusals[0]["archive"])
        self.assertIn("capture_unredacted_credential:", refusals[0]["reason"])
        self.assertEqual(self.ledger()[0]["erasure_reason"],
                         "unredacted_credential")


    def test_a_refused_candidate_with_a_raw_account_row_stays_private(self):
        """Round 4 (bookreconcile1): a raw IBKR positions row in follow-up
        evidence was archived in host_staging/rejected as it came. Every
        figure here is invented."""
        row = {"contract_description": "QRS", "position": 70707,
               "market_value": 7777.77, "unrealized_pnl": -5555.55}

        def mutate(value):
            value["decision"] = None
            value["instruction_lifecycle_updates"] = [{"evidence": [
                {"tool": "get account positions",
                 "result": {"positions": [row]}}]}]

        self.stage_pair(mutate)
        source = self.staging / "cycle-a-bad.semantic.json"
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        private = self.root / "private"
        with patch.dict("os.environ", {"SOVEREIGN_PRIVATE_ROOT": str(private)}), \
                patch("sys.stderr"):
            promoted, refusals = process_staging(
                self.staging, self.inputs, records=[])
        self.assertEqual(promoted, ["cycle-b-good.json"])
        refusal = refusals[0]
        self.assertTrue(refusal["erased"])
        self.assertIsNone(refusal["archive"])
        # The refusal reason is unchanged; the erasure says why.
        self.assertNotIn("raw_account_shapes", refusal["reason"])
        self.assertEqual(refusal["erasure_reason"], "raw_account_shapes")
        published = [path for path in self.staging.rglob("*.json")
                     if "7777.77" in path.read_text()]
        self.assertEqual(published, [])
        self.assertFalse(source.exists())
        ledger = self.ledger()[0]
        self.assertEqual((ledger["sha256"], ledger["erased"],
                          ledger["erasure_reason"]),
                         (digest, True, "raw_account_shapes"))
        kept = private / "refused" / f"cycle-a-bad.semantic-{digest}.json"
        self.assertEqual(hashlib.sha256(kept.read_bytes()).hexdigest(),
                         digest)

    def test_a_hyphenated_account_field_is_withheld_too(self):
        """Round 5: the prefilter missed spellings the parser reads, so
        intake archived this refusal publicly. Invented figure."""
        def mutate(value):
            value["decision"] = None
            value["instruction_lifecycle_updates"] = [{"evidence": [
                {"tool": "get account summary",
                 "result": {"Accrued-Cash": 98765.43}}]}]

        self.stage_pair(mutate)
        private = self.root / "private"
        with patch.dict("os.environ", {"SOVEREIGN_PRIVATE_ROOT": str(private)}), \
                patch("sys.stderr"):
            _, refusals = process_staging(
                self.staging, self.inputs, records=[])
        self.assertTrue(refusals[0]["erased"])
        self.assertEqual([path for path in self.staging.rglob("*.json")
                          if "98765.43" in path.read_text()], [])

    def test_a_refused_candidate_without_raw_rows_is_archived_as_before(self):
        self.stage_pair(lambda value: value.__setitem__("decision", None))
        with patch("sys.stderr"):
            _, refusals = process_staging(
                self.staging, self.inputs, records=[])
        self.assertFalse(refusals[0]["erased"])
        self.assertTrue((self.staging / "rejected"
                         / refusals[0]["archive"]).is_file())
        self.assertNotIn("erasure_reason", refusals[0])

class RollExpiryChoiceWarningTests(unittest.TestCase):
    """OPERATOR_PREFERENCES.md "Roll expiry" (operator 2026-10-28: "I would
    have probably gone for the furthest expiration"): a ROLL whose decision
    does not say which expiry it took is promoted with a warning, never
    refused."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="roll-expiry-")
        self.addCleanup(temporary.cleanup)
        root = pathlib.Path(temporary.name)
        self.staging = root / "host_staging"
        self.inputs = root / "host_input"
        self.staging.mkdir()
        self.inputs.mkdir()
        (self.inputs / ".promotion_policy.json").write_text(
            json.dumps({"schema_version": 1, "legacy_files": []}),
            encoding="utf-8",
        )

    def staged_warnings(self, value):
        (self.staging / f"{value['cycle_id']}.semantic.json").write_text(
            json.dumps(value, indent=2), encoding="utf-8",
        )
        promoted, refusals = process_staging(
            self.staging, self.inputs, records=[],
        )
        self.assertEqual(refusals, [], refusals and refusals[0]["reason"])
        canonical = json.loads(
            (self.inputs / promoted[0]).read_text(encoding="utf-8"),
        )
        return (canonical.get("staging_admission") or {}).get(
            "quality_warnings", [])

    def test_a_roll_that_states_its_expiry_choice_is_not_warned(self):
        for index, (field, text) in enumerate((
            ("rationale_one_line",
             "Furthest listed expiry, strike improved for a 0.50 credit."),
            ("rationale", "Nearer than furthest: the 2028 leg had no bid."),
        )):
            with self.subTest(field=field):
                value = instruction_run()
                value["cycle_id"] = f"cycle-roll-stated-{index}"
                target = (value["decision"] if field == "rationale"
                          else value["decision"]["instruction"])
                target[field] = text
                self.assertNotIn(UNSTATED_CODE, self.staged_warnings(value))

    def test_a_roll_that_does_not_state_it_is_promoted_with_the_warning(self):
        value = instruction_run()
        self.assertIn(UNSTATED_CODE, self.staged_warnings(value))
        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text(encoding="utf-8"))
        self.assertIn(
            UNSTATED_CODE,
            feedback["staging_intake"]["promoted_with_warnings"][0][
                "quality_warnings"],
        )

    def test_an_instruction_that_is_not_a_roll_is_not_warned(self):
        value = instruction_run()
        value["cycle_id"] = "cycle-not-a-roll"
        value["decision"]["instruction"]["action"] = "SELL_TO_OPEN"
        self.assertNotIn(UNSTATED_CODE, self.staged_warnings(value))


class OptionTickWarningTests(unittest.TestCase):
    """Instruction 100 (2026-10-28) was staged at limit 32.725, which IBKR
    rejects or adjusts at transmit: a limit off every valid option tick is
    promoted with a warning, never refused."""

    setUp = RollExpiryChoiceWarningTests.setUp
    staged_warnings = RollExpiryChoiceWarningTests.staged_warnings

    def covered_call(self, limit_price):
        value = instruction_run()
        value["cycle_id"] = f"cycle-call-{limit_price}".replace(".", "-")
        instruction = value["decision"]["instruction"]
        del instruction["legs"], instruction["side"]
        instruction.update({
            "action": "SELL_TO_OPEN", "symbol": "QKVQ",
            "contract_description": "QKVQ JAN 19 '29 100 Call",
            "contract_id_ex": "923534447@SMART", "limit_price": limit_price,
        })
        return value

    def test_a_limit_off_its_tick_is_promoted_with_the_warning(self):
        self.assertIn(OFF_TICK_CODE,
                      self.staged_warnings(self.covered_call(32.725)))
        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text(encoding="utf-8"))
        self.assertIn(
            OFF_TICK_CODE,
            feedback["staging_intake"]["promoted_with_warnings"][0][
                "quality_warnings"],
        )

    def test_limits_on_a_valid_tick_are_not_warned(self):
        # The roll: IBKR combo limit -1.10, decision limit_price +1.10.
        for value in (self.covered_call(32.70), self.covered_call(2.83),
                      instruction_run(limit_price=1.10)):
            with self.subTest(cycle_id=value["cycle_id"]):
                self.assertNotIn(OFF_TICK_CODE, self.staged_warnings(value))
