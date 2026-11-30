"""Validate staged host cycles before publishing them to the executor."""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import traceback
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from .profile_paths import profile_root
from .host_feedback import (
    FEEDBACK_FILENAME,
    _verified_refused_archive,
    parse_reason,
    refresh_validation_feedback,
    write_validation_feedback,
)
from .held_quantities import (
    private_root, redact_diagnostics, redact_published,
)
from .host_publication import (
    content_sha256,
    is_promoted_input,
    load_policy,
    marker_path,
    verify_canonical_inputs,
)
from .host_input_validator import (
    DuplicateJsonKeyError,
    decode_json,
    diagnostic_decode_json,
    validate_path,
)
from .integrity import load_journal_records
from .admission_policy import admit_with_quarantine
from .input_artifacts import InputArtifactError, input_document_from_value
from .json_fragments import extract_top_level_field
from .raw_account_shapes import text_shapes
from .option_tick import off_tick_warnings
from .refusal_audit import retry_lineage_errors
from .rejected_resale import resale_warnings
from .roll_expiry import unstated_warnings as roll_expiry_warnings
from .decision_card_file import (
    CARD_ID, CODE as DECISION_CARD_CODE, DIRECTORY as DECISION_CARDS_DIRECTORY,
    card_problems,
)
from .run_notes import (
    CYCLE_ID as RUN_NOTE_CYCLE_ID, RUN_NOTE_CODE, RUN_NOTES_DIRECTORY,
    note_problems,
)
from .run_host_cycle import partition_validation_errors, validate_input
from .schedule_ledger import (
    load_schedule_contract,
    platform_run_id_errors,
    validate_schedule_context,
)
from .semantic_candidate import (
    SEMANTIC_INPUT_SCHEMA_VERSION,
    BuiltSemanticCandidate,
    SemanticCandidateError,
    _fill_schedule_context_mechanics,
    canonical_only_keys,
    is_semantic_candidate,
    probe_semantic_candidate,
    translate_pointer,
)
from .semantic_best_effort import (
    WARNING_PREFIX as SEMANTIC_BEST_EFFORT_WARNING_PREFIX,
    build_semantic_candidate_best_effort,
    partition_semantic_issues,
    with_staging_admission,
)
from .semantic_patch import (
    MaterializedSemanticPatch,
    SemanticPatchError,
    materialize_semantic_patch,
)
from .tool_artifacts import _credential_paths
from .account_data_cutover import (
    PRIVATE_ACCOUNT_DATA_CODE, private_account_data_errors,
)
from .worker_projection import load_worker_projection

SAFE_FILENAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}\.json")
REJECTED_DIRECTORY = "rejected"
UNVALIDATED_DIRECTORY = "unvalidated"
REJECTION_LEDGER = "REJECTIONS.jsonl"
SEMANTIC_MAX_LINE_CHARS = 1000
CANONICAL_RETRY_STATES = frozenset({
    "valid_evidence_call",
    "evidence_projection_bound",
    "consistent_tool_call_id",
    "valid_research_allocation_plan",
    "valid_research_allocation_variance",
})

# Reserved host_staging/ subdirectories the intake pipeline itself owns.
# Anything else nested under host_staging/ is a misplaced staged file: the
# top-level *.json glob in candidate_paths() never sees it, so a host that
# stages into a subdirectory it invented is silently ignored forever.
RELAY_DIRECTORY = "relay"
ACCEPTED_SOURCES_DIRECTORY = "accepted_sources"
ACCEPTED_PATCHES_DIRECTORY = "accepted_patches"
RESERVED_STAGING_SUBDIRS = frozenset({
    REJECTED_DIRECTORY,
    ACCEPTED_SOURCES_DIRECTORY,
    ACCEPTED_PATCHES_DIRECTORY,
    RELAY_DIRECTORY,
    # Run notes (runtime/run_notes.py): never candidates; checked by
    # _process_run_notes, a valid one stays, anything else is erased.
    RUN_NOTES_DIRECTORY,
    # Decision cards (runtime/decision_card_file.py, #914): the same rule.
    DECISION_CARDS_DIRECTORY,
})

# A relay pointer lands a commit the host already built (create_blob,
# create_tree, create_commit all succeeded) but whose update_ref was
# refused. update_ref carries no content, only a ref move, so a classifier
# that judges conversation context rather than payload bytes can still
# block it and strand the commit, unreferenced, in the repository.
RELAY_POINTER_KEYS = frozenset({"schema_version", "commit", "path"})
RELAY_SHA_PATTERN = re.compile(r"[0-9a-f]{40}")
RELAY_PATH_PATTERN = re.compile(r"host_staging/[^/]+\.json")
RELAY_MAX_BLOB_BYTES = 1_000_000
RELAY_GIT_TIMEOUT_SECONDS = 60

_SEMANTIC_PATCH_REQUIRED_KEYS = frozenset({
    "schema_version", "base_candidate_id", "output_filename", "operations",
})
_SEMANTIC_PATCH_OPTIONAL_KEYS = frozenset({"lexical_edits"})


class _RelayPointerError(ValueError):
    """str(error) is one of the fixed relay_pointer_invalid reason codes."""


class RejectedArchiveCollisionError(RuntimeError):
    pass


class StagingIntakeInfrastructureError(RuntimeError):
    def __init__(self, failures: Sequence[Mapping[str, str]]):
        self.failures = [dict(failure) for failure in failures]
        detail = "; ".join(
            f"{failure['input']}:{failure['error']}"
            for failure in self.failures
        )
        super().__init__(f"staging_intake_infrastructure_failure:{detail}")


def _full_refusal_code(entry: Mapping[str, Any]) -> str:
    code = str(entry.get("code", ""))
    detail = str(entry.get("detail", ""))
    if code == "malformed_json":
        return code
    return f"{code}:{detail}" if detail else code


def _rejection_codes(reason: str) -> list[str]:
    return [_full_refusal_code(entry) for entry in parse_reason(reason)]


def _load_rejection_history(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    history = []
    for line_number, line in enumerate(
            path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        value = json.loads(line)
        if not isinstance(value, Mapping) or not value.get("candidate_id"):
            raise ValueError(
                f"rejection_ledger_invalid:{path.name}:{line_number}")
        history.append(dict(value))
    return history


def _append_rejection_event(
    path: Path,
    event: Mapping[str, Any],
) -> list[dict[str, Any]]:
    history = _load_rejection_history(path)
    candidate_id = str(event["candidate_id"])
    if any(
        str(previous.get("candidate_id", "")) == candidate_id
        for previous in history
    ):
        return history
    # Privacy (#416): the published ledger never carries a held quantity or
    # an account value; candidate ids and digests are untouched.
    event = redact_diagnostics(dict(event))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(dict(event), sort_keys=True) + "\n")
    return history + [dict(event)]


def _candidate_value(path: Path) -> Mapping[str, Any] | None:
    try:
        value = decode_json(path.read_text(encoding="utf-8"))
    except (
        json.JSONDecodeError,
        UnicodeDecodeError,
        DuplicateJsonKeyError,
    ):
        return None
    return value if isinstance(value, Mapping) else None


def _json_pointer_token(value: str) -> str:
    return value.replace("~", "~0").replace("/", "~1")


def _memory_object_pointer(
    value: Mapping[str, Any],
    collection_name: str,
    identifier: str,
    field: str,
) -> str | None:
    distillation = value.get("memory_distillation")
    if not isinstance(distillation, Mapping):
        return None
    collection = distillation.get(collection_name)
    if not isinstance(collection, Sequence) or isinstance(
            collection, (str, bytes)):
        return None
    index = None
    for candidate_index, item in enumerate(collection):
        if (
            isinstance(item, Mapping)
            and str(item.get("memory_id", "")) == identifier
        ):
            index = candidate_index
            break
    if index is None and identifier.isdigit():
        numeric_index = int(identifier)
        if 0 <= numeric_index < len(collection):
            index = numeric_index
    if index is None:
        return None
    return (
        f"/memory_distillation/{_json_pointer_token(collection_name)}/"
        f"{index}/{_json_pointer_token(field)}"
    )


def _duplicate_tool_call_pointer(
    value: Mapping[str, Any],
    tool_call_id: str,
) -> str:
    paths: list[str] = []
    for index, wrapper in enumerate(value.get("evidence_calls") or ()):
        call = wrapper.get("call") if isinstance(wrapper, Mapping) else None
        if (
            isinstance(call, Mapping)
            and str(call.get("tool_call_id", "")).strip() == tool_call_id
        ):
            paths.append(f"/evidence_calls/{index}/call")
    for stage_index, stage in enumerate(value.get("cognitive_stages") or ()):
        if not isinstance(stage, Mapping) or stage.get("stage_id") != "market_scout":
            continue
        output = stage.get("output")
        report = (
            output.get("market_scout_report")
            if isinstance(output, Mapping)
            else None
        )
        calls = report.get("tool_calls") if isinstance(report, Mapping) else ()
        for call_index, call in enumerate(calls or ()):
            if (
                isinstance(call, Mapping)
                and str(call.get("tool_call_id", "")).strip()
                == tool_call_id
            ):
                paths.append(
                    f"/cognitive_stages/{stage_index}/output/"
                    f"market_scout_report/tool_calls/{call_index}"
                )
    for research_index, research in enumerate(value.get("research") or ()):
        calls = (
            research.get("tool_calls")
            if isinstance(research, Mapping)
            else ()
        )
        for call_index, call in enumerate(calls or ()):
            if (
                isinstance(call, Mapping)
                and str(call.get("tool_call_id", "")).strip()
                == tool_call_id
            ):
                paths.append(
                    f"/research/{research_index}/tool_calls/{call_index}"
                )
    return paths[1] if len(paths) > 1 else paths[0] if paths else "/"


def _correction_targets(
    reason: str,
    value: Mapping[str, Any] | None,
) -> list[dict[str, str]]:
    targets = []
    for entry in parse_reason(reason):
        code = str(entry["code"])
        detail = str(entry.get("detail", ""))
        pointer = ""
        required_state = ""
        if code.startswith("lesson_missing_") and detail.isdigit():
            field = code.removeprefix("lesson_missing_")
            pointer = f"/lessons/{detail}/{_json_pointer_token(field)}"
            required_state = (
                "non_empty"
                if field == "evidence"
                else "non_empty_string"
            )
        elif code == "host_input_schema_version_required":
            pointer = "/host_input_schema_version"
            required_state = "schema_version_4"
        elif code == "staged_host_input_schema_version_required":
            pointer = "/host_input_schema_version"
            required_state = "schema_version_4"
        elif code == "decision_repetition_review_field_required":
            pointer = "/decision/repetition_review"
            required_state = (
                "null_or_complete_decision_repetition_review"
            )
        elif code in {
            "decision_repetition_review_required",
            "decision_repetition_review_not_object",
            "decision_repetition_review_fields",
        }:
            pointer = "/decision/repetition_review"
            required_state = "complete_decision_repetition_review"
        elif code == "decision_repetition_prior_cycle_mismatch":
            pointer = "/decision/repetition_review/prior_cycle_id"
            required_state = "exact_prior_cycle_id"
        elif code == "decision_repetition_disposition_invalid":
            pointer = "/decision/repetition_review/disposition"
            required_state = "decision_repetition_disposition"
        elif code == "decision_repetition_review_unexpected":
            pointer = "/decision/repetition_review"
            required_state = "null"
        elif code in {
            "decision_repetition_evidence_delta_not_list",
            "decision_repetition_evidence_delta_required",
            "decision_repetition_evidence_ref_invalid",
        }:
            pointer = "/decision/repetition_review/evidence_delta"
            required_state = "current_cycle_evidence_refs"
        elif code in {
            "decision_repetition_unresolved_question_ids_not_list",
            "decision_repetition_unresolved_question_ids_required",
            "decision_repetition_unresolved_question_id_invalid",
            "decision_repetition_unresolved_question_id_unknown",
        }:
            pointer = (
                "/decision/repetition_review/unresolved_question_ids"
            )
            required_state = "non_empty_string_list"
        elif code == "decision_repetition_rationale_required":
            pointer = "/decision/repetition_review/rationale"
            required_state = "non_empty_string"
        elif code == "decision_stage_repetition_review_mismatch":
            stage_index = next((
                index
                for index, stage in enumerate(
                    value.get("cognitive_stages") or ()
                )
                if isinstance(stage, Mapping)
                and stage.get("stage_id") == "decision"
            ), None) if value is not None else None
            if stage_index is not None:
                pointer = (
                    f"/cognitive_stages/{stage_index}/output/"
                    "repetition_review"
                )
                required_state = "matches_decision_repetition_review"
        elif code == "decision_stage_forecast_assessment_mismatch":
            stage_index = next((
                index
                for index, stage in enumerate(
                    value.get("cognitive_stages") or ()
                )
                if isinstance(stage, Mapping)
                and stage.get("stage_id") == "decision"
            ), None) if value is not None else None
            if stage_index is not None:
                pointer = (
                    f"/cognitive_stages/{stage_index}/output/"
                    "forecast_assessment"
                )
                required_state = "matches_decision_forecast_assessment"
        elif code == "experiment_contract_required":
            pointer = "/decision/experiment"
            required_state = "complete_decision_experiment"
        elif code == "experiment_field_required":
            pointer = (
                "/decision/experiment/"
                f"{_json_pointer_token(detail)}"
            )
            required_state = "non_empty_string"
        elif code.startswith("retry_lineage_"):
            pointer = "/corrects_candidate_id"
            required_state = "non_empty_string"
        elif code == "schedule_context_required":
            pointer = "/schedule_context"
            required_state = "complete_schedule_context"
        elif code.startswith("schedule_context_"):
            pointer = "/schedule_context"
            required_state = "complete_schedule_context"
        elif code.startswith("worker_research_projection_"):
            pointer = "/worker_research_projection_id"
            required_state = "non_empty_string"
        elif code == "worker_research_disposition_missing":
            pointer = "/worker_research_dispositions"
            required_state = "worker_research_disposition_for_record"
        elif (
            code in {
                "worker_research_disposition_unexpected",
                "worker_research_disposition_duplicate",
            }
            and value is not None
        ):
            pointer = "/worker_research_dispositions"
            required_state = (
                "worker_research_disposition_absent"
                if code == "worker_research_disposition_unexpected"
                else "worker_research_disposition_unique"
            )
        elif code == "worker_research_record_authority_forbidden":
            pointer = detail if detail.startswith("/") else "/"
            required_state = "removed"
        elif code in {
            "worker_research_dispositions_required",
            "worker_research_dispositions_must_be_a_list",
        }:
            pointer = "/worker_research_dispositions"
            required_state = "worker_research_disposition_list"
        elif code == "worker_research_disposition_invalid":
            parts = detail.split(":")
            pointer = "/worker_research_dispositions"
            if parts and parts[0].isdigit():
                pointer += f"/{parts[0]}"
            required_state = "worker_research_disposition_row"
        elif code == "worker_research_test_required":
            pointer = "/worker_research_dispositions"
            required_state = "worker_research_disposition_tested"
        elif code in {
            "learning_dispositions_required",
            "learning_disposition_missing_stage",
        }:
            pointer = "/learning_stage_dispositions"
            required_state = "three_required_stage_rows"
        elif code == "learning_disposition_artifact_row_missing":
            # Protocol v2 slice 5: a declared artifact needs its row.
            pointer = "/learning_stage_dispositions"
            required_state = "non_empty_list"
        elif code == "learning_disposition_invalid":
            parts = detail.split(":")
            if parts and parts[0].isdigit():
                index = parts[0]
                problem = parts[1] if len(parts) > 1 else ""
                field = {
                    "unknown_stage": "stage_id",
                    "duplicate_stage": "stage_id",
                    "disposition": "disposition",
                    "rationale_empty": "rationale",
                    "rationale_too_long": "rationale",
                }.get(problem)
                pointer = f"/learning_stage_dispositions/{index}"
                if field:
                    pointer += f"/{field}"
                required_state = "valid_learning_disposition"
        elif code == "learning_disposition_evidence_invalid":
            parts = detail.split(":")
            if parts and parts[0].isdigit():
                pointer = (
                    f"/learning_stage_dispositions/{parts[0]}/evidence"
                )
                required_state = "current_cycle_evidence_refs"
        elif code in {
            "learning_disposition_artifact_invalid",
            "learning_artifact_id_reused",
        }:
            parts = detail.split(":")
            if code == "learning_disposition_artifact_invalid" and (
                parts and parts[0].isdigit()
            ):
                pointer = (
                    f"/learning_stage_dispositions/{parts[0]}/artifact_refs"
                )
            else:
                pointer = "/learning_stage_dispositions"
            required_state = "same_cycle_unique_artifact_refs"
        elif code == "market_scout_required":
            pointer = "/cognitive_stages"
            required_state = "contains_market_scout_stage"
        elif code.startswith("market_scout_") and value is not None:
            stage_index = next((
                index
                for index, stage in enumerate(
                    value.get("cognitive_stages") or ()
                )
                if isinstance(stage, Mapping)
                and stage.get("stage_id") == "market_scout"
            ), None)
            if stage_index is not None:
                pointer = (
                    f"/cognitive_stages/{stage_index}/output/"
                    "market_scout_report"
                )
                required_state = "valid_market_scout_report"
                if code == "market_scout_stage_invalid":
                    pointer = f"/cognitive_stages/{stage_index}"
                    required_state = "valid_market_scout_stage"
        elif code == "research_agenda_invalid" and value is not None:
            stage_index = next((
                index
                for index, stage in enumerate(
                    value.get("cognitive_stages") or ())
                if isinstance(stage, Mapping)
                and stage.get("stage_id") == "research_director"
            ), None)
            if stage_index is not None:
                base = (
                    f"/cognitive_stages/{stage_index}/output/"
                    "research_agenda"
                )
                parts = detail.split(":")
                if detail == "missing":
                    pointer = base
                    required_state = "non_empty_object"
                elif detail == "drivers":
                    pointer = f"{base}/drivers"
                    required_state = "non_empty_list"
                elif detail == "candidates":
                    pointer = f"{base}/candidates"
                    required_state = "non_empty_list"
                elif detail == "rejected_alternative":
                    pointer = f"{base}/candidates"
                    required_state = "contains_rejected_candidate"
                elif detail == "selection_rationale":
                    pointer = f"{base}/selection_rationale"
                    required_state = "non_empty_string"
                elif len(parts) >= 3 and parts[0] in {
                    "driver", "candidate",
                } and parts[1].isdigit():
                    pointer = (
                        f"{base}/{parts[0]}s/{parts[1]}/"
                        f"{_json_pointer_token(parts[2])}"
                    )
                    required_state = "present"
                else:
                    pointer = base
                    required_state = "non_empty_object"
        elif code == "research_binding_invalid":
            parts = detail.split(":")
            if parts and parts[0].isdigit():
                pointer = (
                    f"/research/{parts[0]}/specialist_stage_id"
                )
                required_state = "non_empty_string"
        elif code == "evidence_call_invalid":
            parts = detail.split(":")
            if parts and parts[0].isdigit():
                base = f"/evidence_calls/{parts[0]}"
                problem = ":".join(parts[1:])
                pointer = base
                if problem == "producer":
                    pointer = f"{base}/producer"
                elif problem.startswith("projection"):
                    pointer = f"{base}/projection"
                elif problem.startswith("provenance:"):
                    provenance_problem = problem.removeprefix("provenance:")
                    pointer = f"{base}/call/provenance"
                    if (
                        "stable_ref" in provenance_problem
                        or provenance_problem.startswith("source_ref")
                    ):
                        pointer += "/source_refs"
                    elif provenance_problem.startswith("web_source"):
                        pointer += "/web_sources"
                    elif provenance_problem.startswith("observed_at"):
                        pointer += "/observed_at"
                    elif provenance_problem.startswith("capture"):
                        pointer += "/capture"
                elif problem in {"call", "tool", "tool_call_id"}:
                    pointer = (
                        f"{base}/call"
                        if problem == "call"
                        else f"{base}/call/{problem}"
                    )
                required_state = "valid_evidence_call"
        elif code == "evidence_projection_missing":
            pointer = "/evidence_calls"
            required_state = "evidence_projection_bound"
        elif code == "order_instruction_projection_conflict":
            pointer = "/snapshot/order_instructions"
            required_state = "matches_top_level_order_instructions"
        elif code == "tool_call_id_conflict" and value is not None:
            pointer = _duplicate_tool_call_pointer(value, detail)
            required_state = "consistent_tool_call_id"
        elif code in {"as_of_in_future", "as_of_without_timezone"}:
            pointer = "/as_of"
            required_state = "timezone_timestamp_not_future"
        elif code.startswith("research_allocation_") and value is not None:
            stage_index = next((
                index
                for index, stage in enumerate(
                    value.get("cognitive_stages") or ()
                )
                if isinstance(stage, Mapping)
                and stage.get("stage_id") == "research_director"
            ), None)
            if stage_index is not None:
                base = (
                    f"/cognitive_stages/{stage_index}/output/"
                    "research_agenda"
                )
                parts = detail.split(":")
                if code == "research_allocation_candidate_invalid" and (
                    parts and parts[0].isdigit()
                ):
                    pointer = f"{base}/candidates/{parts[0]}"
                    required_state = "valid_research_allocation_candidate"
                elif code == "research_allocation_variance_invalid":
                    pointer = f"{base}/allocation_variance"
                    required_state = "valid_research_allocation_variance"
                else:
                    pointer = f"{base}/allocation_plan"
                    required_state = "valid_research_allocation_plan"
        elif (
            code == "research_direction_open_question_unaddressed"
            and value is not None
        ):
            stage_index = next((
                index
                for index, stage in enumerate(
                    value.get("cognitive_stages") or ()
                )
                if isinstance(stage, Mapping)
                and stage.get("stage_id") == "research_director"
            ), None)
            if stage_index is not None:
                pointer = (
                    f"/cognitive_stages/{stage_index}/output/"
                    "research_agenda/candidates"
                )
                required_state = "candidate_with_opportunity_question_link"
        elif (
            code == "research_direction_committed_question_unaddressed"
            and value is not None
        ):
            stage_index = next((
                index
                for index, stage in enumerate(
                    value.get("cognitive_stages") or ()
                )
                if isinstance(stage, Mapping)
                and stage.get("stage_id") == "research_director"
            ), None)
            if stage_index is not None:
                pointer = (
                    f"/cognitive_stages/{stage_index}/output/"
                    "research_agenda/candidates"
                )
                required_state = "addresses_committed_question"
        elif code in {
            "opportunity_agenda_link_invalid",
            "opportunity_agenda_revisit_required",
        } and value is not None:
            parts = detail.split(":")
            stage_index = next((
                index
                for index, stage in enumerate(
                    value.get("cognitive_stages") or ()
                )
                if isinstance(stage, Mapping)
                and stage.get("stage_id") == "research_director"
            ), None)
            if (
                parts
                and parts[0].isdigit()
                and stage_index is not None
            ):
                pointer = (
                    f"/cognitive_stages/{stage_index}/output/"
                    f"research_agenda/candidates/{parts[0]}"
                )
                required_state = "valid_opportunity_link"
        elif code.startswith("opportunity_"):
            parts = detail.split(":")
            if parts and parts[0].isdigit():
                pointer = f"/opportunity_updates/{parts[0]}"
                required_state = "valid_opportunity_update"
            else:
                pointer = "/opportunity_updates"
                required_state = "non_empty_list"
        elif (
            code == "forecast_assessment_required"
            or code.startswith("forecast_assessment_invalid")
        ):
            pointer = "/decision/forecast_assessment"
            required_state = "complete_decision_forecast_assessment"
        elif code.startswith("forecast_"):
            parts = detail.split(":")
            if code == "forecast_registrations_require_schema_v3":
                pointer = "/host_input_schema_version"
                required_state = "schema_version_4"
            elif code in {
                "forecast_registrations_must_be_a_list",
                "forecast_registrations_too_many",
            }:
                pointer = "/forecast_registrations"
                required_state = "forecast_registration_list"
            elif parts and parts[0].isdigit():
                if code.startswith("forecast_outcome_"):
                    pointer = f"/forecast_outcomes/{parts[0]}"
                    required_state = "valid_forecast_outcome"
                else:
                    pointer = f"/forecast_registrations/{parts[0]}"
                    required_state = "valid_forecast_registration"
            else:
                if code == "forecast_outcome_lookalike_key_unsupported":
                    pointer = "/forecast_outcomes"
                    required_state = "forecast_outcome_list"
                elif code.startswith("forecast_outcome"):
                    pointer = "/forecast_outcomes"
                    required_state = "forecast_outcome_list"
                else:
                    pointer = "/forecast_registrations"
                    required_state = "forecast_registration_list"
        elif code.startswith("instruction_reconciliation"):
            parts = detail.split(":")
            if code == "instruction_reconciliations_require_schema_v3":
                pointer = "/host_input_schema_version"
                required_state = "schema_version_4"
            elif code in {
                "instruction_reconciliations_must_be_a_list",
                "instruction_reconciliations_too_many",
            }:
                pointer = "/instruction_reconciliations"
                required_state = "instruction_reconciliation_list"
            elif parts and parts[0].isdigit():
                pointer = f"/instruction_reconciliations/{parts[0]}"
                required_state = "valid_instruction_reconciliation"
            else:
                pointer = "/instruction_reconciliations"
                required_state = "instruction_reconciliation_list"
        elif code.startswith("adversarial_dispute"):
            parts = detail.split(":")
            if code == "adversarial_disputes_require_schema_v3":
                pointer = "/host_input_schema_version"
                required_state = "schema_version_4"
            elif code in {
                "adversarial_disputes_must_be_a_list",
                "adversarial_disputes_too_many",
            }:
                pointer = "/adversarial_disputes"
                required_state = "adversarial_dispute_list"
            elif parts and parts[0].isdigit():
                pointer = f"/adversarial_disputes/{parts[0]}"
                required_state = "valid_adversarial_dispute"
            else:
                pointer = "/adversarial_disputes"
                required_state = "adversarial_dispute_list"
        elif code == "tool_provenance_invalid":
            parts = detail.split(":")
            if (
                len(parts) >= 3
                and parts[0].isdigit()
                and parts[1].isdigit()
            ):
                base = (
                    f"/research/{parts[0]}/tool_calls/{parts[1]}"
                )
                problem = ":".join(parts[2:])
                pointer = f"{base}/provenance"
                required_state = "non_empty_object"
                if problem.startswith("result_origin"):
                    pointer = f"{pointer}/result_origin"
                    required_state = "non_empty_string"
                elif problem.startswith("observed_at"):
                    pointer = f"{pointer}/observed_at"
                    required_state = "non_empty_string"
                elif (
                    problem.startswith("source_ref")
                    or "stable_ref" in problem
                ):
                    pointer = f"{pointer}/source_refs"
                    required_state = "non_empty_list"
                elif problem.startswith("host_summary_result"):
                    pointer = f"{base}/result"
                    required_state = "non_empty_string"
                elif (
                    problem.startswith("result_not")
                    or problem.startswith("connector_result")
                    or problem.startswith("capture_artifact")
                ):
                    pointer = f"{base}/result"
                    required_state = "present"
                elif problem.startswith("call_"):
                    pointer = f"{base}/call"
                    required_state = "normalized_action_and_arguments"
                elif problem.startswith("tool_call_id"):
                    pointer = f"{base}/tool_call_id"
                    required_state = "non_empty_string"
                elif problem.startswith("tool_call_kind"):
                    pointer = f"{base}/kind"
                    required_state = "non_empty_string"
                elif problem.startswith("capture_"):
                    pointer = f"{pointer}/capture"
                    required_state = "valid_capture_contract"
                elif problem.startswith("web_source"):
                    pointer = f"{pointer}/web_sources"
                    required_state = "valid_web_source_metadata"
        elif code == "goal_mode_invalid":
            parts = detail.split(":")
            if parts and parts[0].isdigit():
                index = parts[0]
                problem = parts[1] if len(parts) > 1 else ""
                if problem == "not_an_object":
                    pointer = f"/goal_observations/{index}"
                    required_state = "non_empty_object"
                else:
                    pointer = f"/goal_observations/{index}/mode"
                    required_state = "supported_goal_mode"
        elif code == "goal_creation_invalid":
            parts = detail.split(":")
            if detail == "multiple_creates":
                pointer = "/goal_observations"
                required_state = "single_or_empty_create"
            elif parts and parts[0].isdigit():
                index = parts[0]
                problem = parts[1] if len(parts) > 1 else ""
                field_by_problem = {
                    "missing_created_at": "created_at",
                    "empty_created_at": "created_at",
                    "created_at_invalid": "created_at",
                    "created_at_timezone_required": "created_at",
                    "created_at_must_equal_cycle_as_of": "created_at",
                    "missing_direction": "direction",
                    "empty_direction": "direction",
                    "direction_invalid": "direction",
                    "baseline_not_numeric": "baseline",
                    "partial_target_not_numeric": "partial_target",
                    "partial_target_not_between_baseline_and_target":
                        "partial_target",
                    "success_target_not_numeric": "success_target",
                    "metric_type_not_controllable": "metric_type",
                    "deadline_invalid": "deadline",
                    "deadline_timezone_required": "deadline",
                    "deadline_not_future": "deadline",
                    "caused_by_empty": "caused_by",
                    "caused_by_not_in_current_cycle": "caused_by",
                }
                if problem in {
                    "open_goal_exists",
                    "goal_id_conflict",
                    "duplicate_open_statement",
                    "duplicate_open_metric",
                }:
                    pointer = f"/goal_observations/{index}"
                    required_state = "removed"
                elif problem == "goal_not_an_object":
                    pointer = f"/goal_observations/{index}/goal"
                    required_state = "non_empty_object"
                elif problem == "mode_unknown":
                    pointer = f"/goal_observations/{index}/mode"
                    required_state = "non_empty_string"
                elif field := field_by_problem.get(problem):
                    pointer = (
                        f"/goal_observations/{index}/goal/"
                        f"{_json_pointer_token(field)}"
                    )
                    required_state = (
                        "numeric"
                        if field in {
                            "baseline", "partial_target", "success_target",
                        }
                        else "present"
                    )
                else:
                    pointer = f"/goal_observations/{index}"
                    required_state = "non_empty_object"
        elif code == "goal_progress_invalid":
            parts = detail.split(":")
            if parts and parts[0] == "multiple_progress":
                pointer = "/goal_observations"
                required_state = "single_or_empty_progress"
            elif parts and parts[0].isdigit():
                index = parts[0]
                problem = parts[1] if len(parts) > 1 else ""
                base = f"/goal_observations/{index}"
                if problem.startswith("unexpected_field_"):
                    field = problem.removeprefix("unexpected_field_")
                    pointer = f"{base}/{_json_pointer_token(field)}"
                    required_state = "removed"
                elif problem in {
                    "goal_not_open",
                    "goal_id_not_open",
                }:
                    pointer = base
                    required_state = "removed"
                elif problem.startswith("evidence_"):
                    pointer = f"{base}/evidence"
                    required_state = "non_empty_list"
                else:
                    field_by_problem = {
                        "goal_id_missing": "goal_id",
                        "observed_at_missing": "observed_at",
                        "observed_at_invalid": "observed_at",
                        "observed_at_timezone_required": "observed_at",
                        "observed_at_must_equal_cycle_as_of": "observed_at",
                        "observed_at_not_after_previous": "observed_at",
                        "previous_goal_time_invalid": "observed_at",
                        "observed_value_not_finite_number":
                            "observed_value",
                        "assessment_missing": "assessment",
                        "assessment_too_long": "assessment",
                        "evidence_empty": "evidence",
                        "evidence_too_many": "evidence",
                        "caused_by_empty": "caused_by",
                        "caused_by_not_in_current_cycle": "caused_by",
                    }
                    field = field_by_problem.get(problem)
                    pointer = (
                        f"{base}/{_json_pointer_token(field)}"
                        if field
                        else base
                    )
                    required_state = (
                        "numeric"
                        if field == "observed_value"
                        else "present"
                    )
        elif code == "goal_close_invalid":
            parts = detail.split(":")
            if parts and parts[0] in {
                "multiple_closes",
                "multiple_updates",
            }:
                pointer = "/goal_observations"
                required_state = "single_goal_update"
            elif parts and parts[0].isdigit():
                index = parts[0]
                problem = parts[1] if len(parts) > 1 else ""
                base = f"/goal_observations/{index}"
                if problem.startswith("unexpected_field_"):
                    field = problem.removeprefix("unexpected_field_")
                    pointer = f"{base}/{_json_pointer_token(field)}"
                    required_state = "removed"
                elif problem.startswith("analysis_"):
                    pointer = f"{base}/analysis"
                    required_state = "complete_goal_analysis"
                elif problem.startswith("evidence_"):
                    pointer = f"{base}/evidence"
                    required_state = "non_empty_list"
                elif problem in {
                    "goal_not_open",
                    "goal_creation_event_missing",
                    "measurement_before_deadline",
                    "goal_ungradable",
                    "legacy_mode_forbidden",
                }:
                    pointer = base
                    required_state = "removed"
                else:
                    field_by_problem = {
                        "goal_id_missing": "goal_id",
                        "goal_id_not_open": "goal_id",
                        "mode_unknown": "mode",
                        "closure_basis_invalid": "closure_basis",
                        "observed_at_missing": "observed_at",
                        "observed_at_invalid": "observed_at",
                        "observed_at_timezone_required": "observed_at",
                        "observed_at_must_equal_cycle_as_of": "observed_at",
                        "observed_at_not_after_previous": "observed_at",
                        "previous_goal_time_invalid": "observed_at",
                        "goal_deadline_invalid": "observed_at",
                        "observed_value_not_finite_number":
                            "observed_value",
                        "observed_value_forbidden_for_invalidation":
                            "observed_value",
                        "invalidation_reason_missing":
                            "invalidation_reason",
                        "invalidation_reason_too_long":
                            "invalidation_reason",
                        "invalidation_reason_forbidden":
                            "invalidation_reason",
                        "caused_by_empty": "caused_by",
                        "caused_by_not_in_current_cycle": "caused_by",
                        "analysis_not_object": "analysis",
                    }
                    field = field_by_problem.get(problem)
                    pointer = (
                        f"{base}/{_json_pointer_token(field)}"
                        if field
                        else base
                    )
                    required_state = (
                        "removed"
                        if problem in {
                            "observed_value_forbidden_for_invalidation",
                            "invalidation_reason_forbidden",
                        }
                        else "numeric"
                        if field == "observed_value"
                        else "present"
                    )
        elif code == "memory_object_invalid" and value is not None:
            parts = detail.split(":")
            if len(parts) >= 4 and parts[-2] in {"missing", "empty", "invalid"}:
                collection_name, identifier = parts[0], parts[1]
                field = parts[-1]
                pointer = _memory_object_pointer(
                    value,
                    collection_name,
                    identifier,
                    field,
                ) or ""
                required_state = (
                    "non_empty_list"
                    if field in {"claim_ids", "source_ids"}
                    else "present"
                )
        elif code == "tool_manifest_connectors_must_be_nonempty_list":
            pointer = "/tool_manifest_report/connectors"
            required_state = "non_empty_list"
        elif code == "memory_distillation_not_performed_object":
            pointer = "/memory_distillation"
            required_state = "null_or_complete_object"
        elif code == "tool_manifest_lookalike_key_unsupported":
            pointer = "/tool_manifest_report"
            required_state = "non_empty_object"
        elif code in {
            "known_instruction_recovery_required",
            "known_instruction_recovery_requires_schema_version",
            "known_instruction_recovery_source_cycle_mismatch",
            "known_instruction_recovery_source_hash_required",
            "known_instruction_recovery_decision_status_mismatch",
            "known_instruction_recovery_status_invalid",
        }:
            pointer = "/staged_order_instruction_recovery"
            required_state = "non_empty_object"
        elif code in {
            "known_instruction_recovery_create_missing",
            "known_instruction_recovery_create_mismatch",
        }:
            pointer = "/staged_order_instruction_recovery/create_activity"
            required_state = "non_empty_object"
        elif code.startswith("known_instruction_recovery_fresh_get_") or (
            code == "known_instruction_recovery_get_state_mismatch"
        ):
            pointer = "/staged_order_instruction_recovery/fresh_get"
            required_state = "non_empty_object"
        elif code in {
            "known_instruction_recovery_present_id_missing",
            "known_instruction_recovery_absent_id_present",
        }:
            pointer = "/staged_order_instruction_recovery/status"
            required_state = "non_empty_string"
        elif code in {
            "known_instruction_recovery_instruction_required",
            "known_instruction_recovery_instruction_identity",
            "known_instruction_recovery_instruction_mismatch",
        }:
            pointer = "/staged_order_instruction_recovery/instruction"
            required_state = "non_empty_object"
        elif code == "known_instruction_recovery_instruction_field":
            pointer = (
                "/staged_order_instruction_recovery/instruction/"
                f"{_json_pointer_token(detail)}"
            )
            required_state = "non_empty"
        elif code == "retry_target_unsatisfied" and "|" in detail:
            pointer, required_state = detail.rsplit("|", 1)
        if pointer and required_state:
            targets.append({
                "code": _full_refusal_code(entry),
                "json_pointer": pointer,
                "required_state": required_state,
            })
    return targets


_MISSING = object()


def _pointer_value(value: Mapping[str, Any], pointer: str) -> Any:
    current: Any = value
    for raw_token in pointer.strip("/").split("/"):
        if not raw_token:
            continue
        token = raw_token.replace("~1", "/").replace("~0", "~")
        if isinstance(current, Mapping):
            if token not in current:
                return _MISSING
            current = current[token]
        elif (
            isinstance(current, Sequence)
            and not isinstance(current, (str, bytes))
            and token.isdigit()
            and int(token) < len(current)
        ):
            current = current[int(token)]
        else:
            return _MISSING
    return current


def _target_satisfied(value: Mapping[str, Any], target: Mapping[str, Any]) -> bool:
    observed = _pointer_value(value, str(target["json_pointer"]))
    required_state = str(target["required_state"])
    if required_state == "non_empty_string":
        return isinstance(observed, str) and bool(observed.strip())
    if required_state == "non_empty":
        return observed is not _MISSING and bool(observed)
    if required_state == "non_empty_list":
        return isinstance(observed, list) and bool(observed)
    if required_state == "non_empty_object":
        return isinstance(observed, Mapping) and bool(observed)
    if required_state == "supported_goal_mode":
        return observed in {"create", "progress", "close"}
    if required_state == "null_or_complete_object":
        return observed is None or (
            isinstance(observed, Mapping)
            and observed.get("status") != "not_performed"
        )
    if required_state == "schema_version_2":
        return observed == 2
    if required_state == "schema_version_3":
        return observed == 3
    if required_state == "schema_version_4":
        return observed == 4
    if required_state == "complete_schedule_context":
        return (
            isinstance(observed, Mapping)
            and not platform_run_id_errors(observed)
            and all(
                isinstance(observed.get(field), str)
                and bool(observed[field].strip())
                for field in (
                    "task_id",
                    "expected_slot",
                    "started_at",
                    "source_observed_at",
                )
            )
            and observed.get("trigger") in {
                "scheduled",
                "manual",
                "recovery",
            }
            and observed.get("intervention") in {
                "none",
                "operator",
                "automation",
            }
        )
    if required_state == "normalized_action_and_arguments":
        return (
            isinstance(observed, Mapping)
            and set(observed) == {"action", "arguments"}
            and isinstance(observed.get("action"), str)
            and bool(observed["action"].strip())
            and (
                observed.get("arguments") is None
                or isinstance(observed.get("arguments"), Mapping)
            )
        )
    if required_state == "valid_capture_contract":
        return (
            isinstance(observed, Mapping)
            and observed.get("schema_version") == 1
            and observed.get("representation") in {
                "canonical_response",
                "redacted_canonical_response",
                "host_summary_no_response",
            }
            and isinstance(observed.get("redactions"), list)
        )
    if required_state == "valid_web_source_metadata":
        return isinstance(observed, list)
    if required_state == "valid_evidence_call":
        from .evidence_coverage import validate_evidence_coverage

        parts = str(target.get("code", "")).split(":")
        if len(parts) < 2 or not parts[1].isdigit():
            return False
        prefix = f"evidence_call_invalid:{parts[1]}:"
        return not any(
            error.startswith(prefix)
            for error in validate_evidence_coverage(value)
        )
    if required_state == "evidence_projection_bound":
        from .evidence_coverage import validate_evidence_coverage

        code = str(target.get("code", ""))
        return code not in validate_evidence_coverage(value)
    if required_state == "matches_top_level_order_instructions":
        return (
            observed is not _MISSING
            and observed == value.get("order_instructions")
        )
    if required_state == "consistent_tool_call_id":
        from .tool_provenance import validate_tool_call_id_consistency

        code = str(target.get("code", ""))
        return code not in validate_tool_call_id_consistency(value)
    if required_state == "timezone_timestamp_not_future":
        from .timestamps import parse_iso_timestamp

        parsed = parse_iso_timestamp(observed)
        return (
            parsed is not None
            and parsed.tzinfo is not None
            and parsed.utcoffset() is not None
            and parsed <= datetime.now(timezone.utc) + timedelta(minutes=15)
        )
    if required_state == "three_required_stage_rows":
        if not isinstance(observed, list):
            return False
        stages = [
            str(row.get("stage_id", ""))
            for row in observed
            if isinstance(row, Mapping)
        ]
        return (
            len(observed) == 3
            and sorted(stages) == [
                "learning_audit",
                "meta_research",
                "self_improvement",
            ]
        )
    if required_state == "contains_market_scout_stage":
        return (
            isinstance(observed, list)
            and any(
                isinstance(row, Mapping)
                and row.get("stage_id") == "market_scout"
                for row in observed
            )
        )
    if required_state == "valid_market_scout_stage":
        return (
            isinstance(observed, Mapping)
            and observed.get("phase") == "discovery"
            and observed.get("depends_on") == ["portfolio"]
            and observed.get("required") is True
            and observed.get("status") == "completed"
        )
    if required_state == "valid_market_scout_report":
        return (
            isinstance(observed, Mapping)
            and isinstance(observed.get("scope"), Mapping)
            and isinstance(observed.get("budget"), Mapping)
            and isinstance(observed.get("tool_calls"), list)
            and bool(observed["tool_calls"])
            and isinstance(observed.get("candidates"), list)
            and "budget_variance" in observed
        )
    if required_state == "valid_learning_disposition":
        return (
            isinstance(observed, Mapping)
            and observed.get("stage_id") in {
                "learning_audit", "meta_research", "self_improvement",
            }
            and observed.get("disposition") in {"artifact", "no_change"}
            and isinstance(observed.get("rationale"), str)
            and 0 < len(observed["rationale"].strip()) <= 600
        )
    if required_state == "valid_opportunity_update":
        return (
            isinstance(observed, Mapping)
            and all(
                isinstance(observed.get(field), str)
                and bool(observed[field].strip())
                for field in (
                    "event_id",
                    "opportunity_id",
                    "to_state",
                    "thesis",
                    "rationale",
                )
            )
            and isinstance(observed.get("identity"), Mapping)
            and isinstance(observed.get("evidence"), list)
            and bool(observed["evidence"])
        )
    if required_state == "forecast_registration_list":
        return isinstance(observed, list)
    if required_state == "valid_forecast_registration":
        return (
            isinstance(observed, Mapping)
            and all(
                field in observed
                for field in (
                    "forecast_id",
                    "opportunity_id",
                    "supersedes_forecast_id",
                    "thesis",
                    "metric",
                    "horizon",
                    "expectation",
                    "confidence_probability",
                    "benchmark",
                    "entry_context",
                    "risk_assumptions",
                    "portfolio_context",
                    "invalidation_condition",
                    "evidence",
                )
            )
            and isinstance(observed.get("metric"), Mapping)
            and isinstance(observed.get("horizon"), Mapping)
            and isinstance(observed.get("expectation"), Mapping)
            and isinstance(observed.get("risk_assumptions"), list)
            and isinstance(observed.get("evidence"), list)
        )
    if required_state == "forecast_outcome_list":
        return isinstance(observed, list)
    if required_state == "valid_forecast_outcome":
        return (
            isinstance(observed, Mapping)
            and set(observed) == {
                "forecast_id",
                "tool_call_id",
                "invalidation_reason",
                "evidence",
            }
            and isinstance(observed.get("forecast_id"), str)
            and bool(observed["forecast_id"].strip())
            and isinstance(observed.get("tool_call_id"), str)
            and bool(observed["tool_call_id"].strip())
            and isinstance(observed.get("evidence"), list)
            and bool(observed["evidence"])
        )
    if required_state == "instruction_reconciliation_list":
        return isinstance(observed, list)
    if required_state == "valid_instruction_reconciliation":
        return (
            isinstance(observed, Mapping)
            and set(observed) == {
                "reconciliation_id",
                "recommendation_id",
                "instruction_id",
                "supersedes_reconciliation_id",
                "operator_observation",
                "account_orders_tool_call_id",
                "account_trades_tool_call_id",
                "evidence",
            }
            and isinstance(observed.get("operator_observation"), Mapping)
            and isinstance(observed.get("evidence"), list)
            and bool(observed["evidence"])
        )
    if required_state == "adversarial_dispute_list":
        return isinstance(observed, list)
    if required_state == "valid_adversarial_dispute":
        return (
            isinstance(observed, Mapping)
            and set(observed) == {
                "dispute_id",
                "opportunity_id",
                "emerging_position",
                "adversarial_position",
                "disputed_claims",
                "governance_resolution",
                "final_decision_changed",
                "evidence",
            }
            and isinstance(observed.get("disputed_claims"), list)
            and bool(observed["disputed_claims"])
            and isinstance(observed.get("evidence"), list)
            and bool(observed["evidence"])
        )
    if required_state == "valid_opportunity_link":
        return (
            isinstance(observed, Mapping)
            and (
                bool(str(observed.get("opportunity_id", "")).strip())
                or (
                    isinstance(
                        observed.get("distinct_from_opportunity_ids"),
                        list,
                    )
                    and bool(observed["distinct_from_opportunity_ids"])
                    and bool(str(
                        observed.get("distinctness_reason", "")
                    ).strip())
                )
            )
        )
    if required_state == "valid_research_allocation_candidate":
        factors = (
            observed.get("allocation_factors")
            if isinstance(observed, Mapping)
            else None
        )
        return (
            isinstance(observed, Mapping)
            and isinstance(factors, Mapping)
            and set(factors) == {
                "novelty",
                "portfolio_impact",
                "missing_information",
                "expected_information_gain",
            }
            and all(
                isinstance(factors.get(field), str)
                and bool(factors[field].strip())
                for field in factors
            )
            and all(
                observed.get(field) is None
                or (
                    isinstance(observed.get(field), str)
                    and bool(observed[field].strip())
                )
                for field in ("portfolio_risk_ref", "follow_up_ref")
            )
            and (
                observed.get("selected") is not True
                or bool(str(
                    observed.get("follow_up_ref")
                    or observed.get("portfolio_risk_ref")
                    or observed.get("opportunity_id")
                    or observed.get("scout_candidate_id")
                    or ""
                ).strip())
            )
            and (
                not str(
                    observed.get("target_missing_information_id", "")
                ).strip()
                or bool(str(observed.get("opportunity_id", "")).strip())
            )
        )
    if required_state == "candidate_with_opportunity_question_link":
        return (
            isinstance(observed, list)
            and any(
                isinstance(candidate, Mapping)
                and bool(str(
                    candidate.get("opportunity_id", "")
                ).strip())
                and bool(str(
                    candidate.get("target_missing_information_id", "")
                ).strip())
                for candidate in observed
            )
        )
    if required_state == "addresses_committed_question":
        detail = str(target.get("code", "")).split(":", 1)[-1]
        opportunity_id, separator, question_id = detail.partition(":")
        return (
            bool(separator)
            and isinstance(observed, list)
            and any(
                isinstance(candidate, Mapping)
                and str(candidate.get("opportunity_id", "")).strip()
                == opportunity_id
                and str(
                    candidate.get("target_missing_information_id", "")
                ).strip() == question_id
                for candidate in observed
            )
        )
    if required_state in {
        "valid_research_allocation_plan",
        "valid_research_allocation_variance",
    }:
        from .research_allocation import validate_research_allocation

        allocation_errors = validate_research_allocation(
            value,
            required=True,
        )
        if required_state == "valid_research_allocation_plan":
            return not any(
                error == "research_allocation_required"
                or error.startswith("research_allocation_plan_invalid:")
                for error in allocation_errors
            )
        if required_state == "valid_research_allocation_variance":
            return not any(
                error.startswith("research_allocation_variance_invalid:")
                for error in allocation_errors
            )
    if required_state == "current_cycle_evidence_refs":
        return (
            isinstance(observed, list)
            and bool(observed)
            and len(observed) <= 12
            and all(
                isinstance(ref, str)
                and (
                    ref.startswith("stage:")
                    or ref.startswith("finding:")
                )
                for ref in observed
            )
        )
    if required_state == "non_empty_string_list":
        return (
            isinstance(observed, list)
            and bool(observed)
            and all(
                isinstance(item, str) and bool(item.strip())
                for item in observed
            )
        )
    if required_state == "decision_repetition_disposition":
        return observed in {
            "new_evidence",
            "bounded_experiment",
            "deliberate_wait",
        }
    if required_state == "complete_decision_repetition_review":
        from .decision_repetition import REPETITION_REVIEW_FIELDS

        disposition = (
            observed.get("disposition")
            if isinstance(observed, Mapping)
            else None
        )
        evidence = (
            observed.get("evidence_delta")
            if isinstance(observed, Mapping)
            else None
        )
        unresolved = (
            observed.get("unresolved_question_ids")
            if isinstance(observed, Mapping)
            else None
        )
        return (
            isinstance(observed, Mapping)
            and set(observed) == REPETITION_REVIEW_FIELDS
            and disposition in {
                "new_evidence",
                "bounded_experiment",
                "deliberate_wait",
            }
            and isinstance(evidence, list)
            and all(
                isinstance(ref, str) and bool(ref.strip())
                for ref in evidence
            )
            and isinstance(unresolved, list)
            and all(
                isinstance(item, str) and bool(item.strip())
                for item in unresolved
            )
            and isinstance(observed.get("rationale"), str)
            and bool(observed["rationale"].strip())
            and (disposition != "new_evidence" or bool(evidence))
            and (disposition != "deliberate_wait" or bool(unresolved))
        )
    if required_state == "null_or_complete_decision_repetition_review":
        if observed is None:
            return True
        target = dict(target)
        target["required_state"] = "complete_decision_repetition_review"
        return _target_satisfied(value, target)
    if required_state == "exact_prior_cycle_id":
        detail = str(target.get("code", "")).split(":", 1)[-1]
        expected = detail.split(":actual=", 1)[0].removeprefix(
            "expected="
        )
        return isinstance(observed, str) and observed == expected
    if required_state == "complete_decision_experiment":
        from .decision_repetition import experiment_contract_errors

        return not experiment_contract_errors(observed)
    if required_state == "matches_decision_repetition_review":
        decision = value.get("decision")
        return (
            isinstance(decision, Mapping)
            and observed == decision.get("repetition_review")
        )
    if required_state == "complete_decision_forecast_assessment":
        return (
            isinstance(observed, Mapping)
            and set(observed) == {
                "status",
                "material_premise",
                "rationale",
                "forecast_ids",
            }
        )
    if required_state == "matches_decision_forecast_assessment":
        decision = value.get("decision")
        return (
            isinstance(decision, Mapping)
            and observed == decision.get("forecast_assessment")
        )
    if required_state == "null":
        return observed is None
    if required_state == "worker_research_disposition_list":
        return (
            isinstance(observed, list)
            and all(isinstance(row, Mapping) for row in observed)
        )
    if required_state == "worker_research_disposition_for_record":
        record_id = str(target.get("code", "")).split(":", 1)[-1]
        return (
            isinstance(observed, list)
            and any(
                isinstance(row, Mapping)
                and str(row.get("worker_record_id", "")).strip()
                == record_id
                for row in observed
            )
        )
    if required_state == "worker_research_disposition_absent":
        record_id = str(target.get("code", "")).split(":", 1)[-1]
        return (
            isinstance(observed, list)
            and all(
                not isinstance(row, Mapping)
                or str(row.get("worker_record_id", "")).strip()
                != record_id
                for row in observed
            )
        )
    if required_state == "worker_research_disposition_unique":
        record_id = str(target.get("code", "")).split(":", 1)[-1]
        return (
            isinstance(observed, list)
            and sum(
                1
                for row in observed
                if (
                    isinstance(row, Mapping)
                    and str(row.get("worker_record_id", "")).strip()
                    == record_id
                )
            ) <= 1
        )
    if required_state == "worker_research_disposition_row":
        if not isinstance(observed, Mapping):
            return False
        expected = {
            "worker_record_id",
            "disposition",
            "evidence",
            "rationale",
            "revisit_condition",
        }
        disposition = observed.get("disposition")
        revisit = observed.get("revisit_condition")
        return (
            set(observed) == expected
            and isinstance(observed.get("worker_record_id"), str)
            and bool(observed["worker_record_id"].strip())
            and disposition in {"used_as_lead", "rejected", "deferred"}
            and isinstance(observed.get("evidence"), list)
            and isinstance(observed.get("rationale"), str)
            and bool(observed["rationale"].strip())
            and (
                (
                    disposition == "deferred"
                    and isinstance(revisit, str)
                    and bool(revisit.strip())
                )
                or (
                    disposition != "deferred"
                    and revisit is None
                )
            )
        )
    if required_state == "worker_research_disposition_tested":
        return (
            isinstance(observed, list)
            and any(
                isinstance(row, Mapping)
                and row.get("disposition") in {"used_as_lead", "rejected"}
                and isinstance(row.get("evidence"), list)
                and bool(row.get("evidence"))
                for row in observed
            )
        )
    if required_state == "same_cycle_unique_artifact_refs":
        return observed is _MISSING or (
            isinstance(observed, list)
            and bool(observed)
            and len(observed) <= 12
            and len(observed) == len(set(map(str, observed)))
        )
    if required_state == "contains_rejected_candidate":
        return (
            isinstance(observed, list)
            and any(
                isinstance(candidate, Mapping)
                and candidate.get("selected") is False
                and bool(str(
                    candidate.get("rejection_reason", "")
                ).strip())
                for candidate in observed
            )
        )
    if required_state == "removed":
        return observed is _MISSING
    if required_state == "numeric":
        return (
            isinstance(observed, (int, float))
            and not isinstance(observed, bool)
            and math.isfinite(float(observed))
        )
    if required_state == "single_or_empty_create":
        return (
            isinstance(observed, list)
            and sum(
                1 for request in observed
                if isinstance(request, Mapping)
                and request.get("mode") == "create"
            ) <= 1
        )
    if required_state == "single_or_empty_progress":
        goal_ids = [
            str(request.get("goal_id", "")).strip()
            for request in observed
            if isinstance(request, Mapping)
            and request.get("mode") == "progress"
            and str(request.get("goal_id", "")).strip()
        ] if isinstance(observed, list) else []
        return (
            isinstance(observed, list)
            and len(goal_ids) == len(set(goal_ids))
        )
    if required_state == "single_goal_update":
        if not isinstance(observed, list):
            return False
        modes_by_goal: dict[str, list[str]] = {}
        for request in observed:
            if not isinstance(request, Mapping):
                continue
            mode = str(request.get("mode", ""))
            goal_id = str(request.get("goal_id", "")).strip()
            if mode in {"progress", "close"} and goal_id:
                modes_by_goal.setdefault(goal_id, []).append(mode)
        return all(len(modes) <= 1 for modes in modes_by_goal.values())
    if required_state == "complete_goal_analysis":
        return (
            isinstance(observed, Mapping)
            and all(
                isinstance(observed.get(field), str)
                and bool(str(observed[field]).strip())
                for field in (
                    "causal_summary",
                    "counterfactual",
                    "next_change",
                )
            )
            and all(
                isinstance(observed.get(field), list)
                for field in ("worked", "failed")
            )
        )
    if required_state == "present":
        return observed is not _MISSING
    return False


def _canonical_retry_target(target: Mapping[str, Any]) -> bool:
    return bool(target.get("canonical_json_pointer")) or (
        target.get("required_state") in CANONICAL_RETRY_STATES
    )


def _journaled_retry_targets(
    event: Mapping[str, Any],
    history: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    by_id = {
        str(row.get("candidate_id")): row
        for row in history
        if row.get("candidate_id")
    }

    def originals(
        target: Mapping[str, Any],
        row: Mapping[str, Any],
        visited: set[str],
    ) -> list[dict[str, Any]]:
        if not str(target.get("code", "")).startswith(
            "retry_target_unsatisfied:"
        ):
            return [dict(target)]
        parent_id = str(row.get("corrects_candidate_id", ""))
        parent = by_id.get(parent_id)
        if not parent_id or parent_id in visited or parent is None:
            return [dict(target)]
        matching = [
            prior
            for prior in parent.get("correction_targets", ())
            if isinstance(prior, Mapping)
            and prior.get("json_pointer") == target.get("json_pointer")
            and prior.get("required_state") == target.get("required_state")
        ]
        if not matching:
            return [dict(target)]
        return [
            original
            for prior in matching
            for original in originals(
                prior, parent, visited | {parent_id},
            )
        ]

    result: list[dict[str, Any]] = []
    seen: set[tuple[Any, Any, Any]] = set()
    for target in event.get("correction_targets", ()):
        if not isinstance(target, Mapping):
            continue
        for original in originals(
            target, event, {str(event.get("candidate_id", ""))},
        ):
            identity = (
                original.get("code"),
                original.get("json_pointer"),
                original.get("required_state"),
            )
            if identity not in seen:
                result.append(original)
                seen.add(identity)
    return result


def _retry_targets(
    history: Sequence[Mapping[str, Any]],
    *,
    input_name: str,
    cycle_id: str,
    corrects_candidate_id: str | None = None,
    lineage_declared: bool = False,
    staging_dir: Path | None = None,
    input_dir: Path | None = None,
    records: Sequence[Mapping[str, Any]] = (),
) -> list[Mapping[str, Any]]:
    event = None
    if lineage_declared:
        if corrects_candidate_id is None:
            return []
        event = next(
            (
                row for row in history
                if str(row.get("candidate_id", ""))
                == corrects_candidate_id
            ),
            None,
        )
    else:
        event = next(
            (
                row for row in reversed(history)
                if (
                    (
                        cycle_id
                        and str(row.get("cycle_id", "")) == cycle_id
                    )
                    or str(row.get("input", "")) == input_name
                )
            ),
            None,
        )
    if event is None:
        return []
    journaled = _journaled_retry_targets(event, history)
    if staging_dir is None or input_dir is None:
        return journaled
    archive = event.get("archive")
    prior_input = event.get("input")
    if (
        not isinstance(archive, str)
        or not archive.strip()
        or not isinstance(prior_input, str)
        or not prior_input.strip()
    ):
        return journaled
    archive = archive.strip()
    prior_input = prior_input.strip()
    archived_path = staging_dir / REJECTED_DIRECTORY / archive
    prior_value = _candidate_value(archived_path)
    if (
        prior_value is None
        or not is_semantic_candidate(prior_value, filename=prior_input)
    ):
        return journaled
    _built, reason, current_targets = _semantic_reason(
        Path(prior_input),
        prior_value,
        input_dir=input_dir,
        records=records,
    )
    if reason is None:
        return []
    if _built is None:
        for target in journaled:
            if not _canonical_retry_target(target):
                continue
            identity = (
                target.get("code"),
                target.get("json_pointer"),
                target.get("required_state"),
            )
            if not any(
                (
                    existing.get("code"),
                    existing.get("json_pointer"),
                    existing.get("required_state"),
                ) == identity
                for existing in current_targets
            ):
                current_targets.append({
                    **target,
                    "verification_status": "pending_builder",
                })
    return current_targets or journaled


def _pointer_overlap(left: str, right: str) -> bool:
    left = left.rstrip("/") or "/"
    right = right.rstrip("/") or "/"
    if "/" in {left, right}:
        return True
    return (
        left == right
        or left.startswith(right + "/")
        or right.startswith(left + "/")
    )


def _semantic_builder_target_satisfied(
    target: Mapping[str, Any],
    current_targets: Sequence[Mapping[str, Any]],
    *,
    builder_succeeded: bool,
) -> bool:
    if not current_targets:
        return builder_succeeded
    target_code = str(target.get("code", "")).split(":", 1)[0]
    target_pointers = {
        str(target.get(field, "")).strip()
        for field in ("json_pointer", "canonical_json_pointer")
        if str(target.get(field, "")).strip()
    }
    for current in current_targets:
        current_code = str(current.get("code", "")).split(":", 1)[0]
        if target_code and current_code == target_code:
            return False
        current_pointers = {
            str(current.get(field, "")).strip()
            for field in ("json_pointer", "canonical_json_pointer")
            if str(current.get(field, "")).strip()
        }
        if any(
            _pointer_overlap(target_pointer, current_pointer)
            for target_pointer in target_pointers
            for current_pointer in current_pointers
        ):
            return False
    return True


def _retry_archive_integrity_codes(
    history: Sequence[Mapping[str, Any]],
    reference: Any,
    staging_dir: Path | None,
) -> list[str]:
    if not isinstance(reference, str) or not reference or staging_dir is None:
        return []
    refusal = next(
        (row for row in reversed(history) if row.get("candidate_id") == reference),
        None,
    )
    if refusal is None or refusal.get("erased") is True:
        return []
    archive = refusal.get("archive")
    if archive is None:
        return []
    if not isinstance(archive, str) or not archive or Path(archive).name != archive:
        return ["retry_lineage_archive_invalid"]
    path = staging_dir / REJECTED_DIRECTORY / archive
    if not path.is_file():
        return ["retry_lineage_archive_missing"]
    try:
        _verified_refused_archive(
            path,
            expected_digest=str(refusal.get("sha256") or "").strip(),
            candidate_id=reference,
        )
    except ValueError:
        return ["retry_lineage_archive_digest_mismatch"]
    return []


_RECORD_SCOPED_WORKER_STATES = frozenset({
    "worker_research_disposition_for_record",
    "worker_research_disposition_unique",
})


def _bound_worker_projection_ids(
    value: Mapping[str, Any],
    records: Sequence[Mapping[str, Any]],
) -> set[str] | None:
    projection_id = value.get("worker_research_projection_id")
    if projection_id is None:
        return None
    try:
        projected = load_worker_projection(projection_id, records)
    except ValueError:
        return None
    return {
        str(row.get("record_id", "")).strip()
        for row in projected
        if str(row.get("record_id", "")).strip()
    }


def _retry_preflight_codes_for_value(
    value: Mapping[str, Any],
    *,
    input_name: str,
    history: Sequence[Mapping[str, Any]],
    candidate_id: str,
    canonical_value: Mapping[str, Any] | None = None,
    builder_succeeded: bool = True,
    current_semantic_targets: Sequence[Mapping[str, Any]] = (),
    staging_dir: Path | None = None,
    input_dir: Path | None = None,
    records: Sequence[Mapping[str, Any]] = (),
    deferred_targets: list[dict[str, Any]] | None = None,
) -> list[str]:
    cycle_id = str(value.get("cycle_id", "")).strip()
    lineage_codes = retry_lineage_errors(
        value,
        refusals=history,
        candidate_id=candidate_id,
    )
    lineage_codes += _retry_archive_integrity_codes(
        history, value.get("corrects_candidate_id"), staging_dir,
    )
    lineage_declared = "corrects_candidate_id" in value
    raw_reference = value.get("corrects_candidate_id")
    corrects_candidate_id = (
        raw_reference
        if isinstance(raw_reference, str)
        and raw_reference
        and raw_reference == raw_reference.strip()
        else None
    )
    targets = _retry_targets(
        history,
        input_name=input_name,
        cycle_id=cycle_id,
        corrects_candidate_id=corrects_candidate_id,
        lineage_declared=lineage_declared,
        staging_dir=staging_dir,
        input_dir=input_dir,
        records=records,
    )
    codes = list(lineage_codes)
    projected_worker_ids = _bound_worker_projection_ids(value, records)
    for target in targets:
        required_state = str(target.get("required_state", ""))
        if (
            projected_worker_ids is not None
            and required_state in _RECORD_SCOPED_WORKER_STATES
            and str(target.get("code", "")).split(":", 1)[-1]
            not in projected_worker_ids
        ):
            # A newer bound projection supersedes record-scoped targets for
            # workers it no longer requires; projection validation governs.
            continue
        if not builder_succeeded and _canonical_retry_target(target):
            if deferred_targets is not None:
                deferred_targets.append({
                    **target,
                    "verification_status": "pending_builder",
                })
            continue
        if required_state == "semantic_builder_valid":
            satisfied = _semantic_builder_target_satisfied(
                target,
                current_semantic_targets,
                builder_succeeded=builder_succeeded,
            )
        else:
            pointer = str(
                target.get("canonical_json_pointer")
                or target.get("json_pointer")
                or ""
            )
            evaluation_target = dict(target)
            evaluation_target["json_pointer"] = pointer
            candidate = canonical_value or value
            satisfied = _target_satisfied(candidate, evaluation_target)
        if not satisfied:
            codes.append(
                "retry_target_unsatisfied:"
                f"{target['json_pointer']}|{required_state}"
            )
    return codes


def _retry_preflight_codes(
    path: Path,
    history: Sequence[Mapping[str, Any]],
    *,
    candidate_id: str,
) -> list[str]:
    value = _candidate_value(path)
    if value is None:
        return []
    return _retry_preflight_codes_for_value(
        value,
        input_name=path.name,
        history=history,
        candidate_id=candidate_id,
    )


def _with_additional_codes(
    reason: str | None,
    *,
    input_name: str,
    codes: Sequence[str],
) -> str | None:
    if not codes:
        return reason
    if reason is None:
        return (
            f"ValueError: invalid_host_input:{input_name}:"
            + ",".join(codes)
        )
    marker = f"invalid_host_input:{input_name}:"
    if marker in reason:
        return reason + "," + ",".join(codes)
    return reason


# A candidate whose validation raised instead of returning codes (round 5
# L33: "decision": null, an enum sent as a list, an int where a list goes).
CANDIDATE_CRASH_CODE = "staged_candidate_crash"
_CRASH_MESSAGE_TYPES = (TypeError, AttributeError)
_CRASH_MESSAGE_CHARS = 160


def _candidate_crash_detail(error: BaseException) -> str:
    """The exception type, plus the message for TypeError and
    AttributeError only: those name Python types and attributes, never a
    value from the candidate, so no account data reaches FEEDBACK."""
    detail = type(error).__name__
    if isinstance(error, _CRASH_MESSAGE_TYPES):
        # Commas separate codes in a refusal reason.
        message = " ".join(str(error).split()).replace(",", ";")
        if message:
            detail += "|" + message[:_CRASH_MESSAGE_CHARS]
    return detail


def _candidate_crash_reason(
    input_name: str,
    error: BaseException,
    value: Any,
) -> str:
    codes = [f"{CANDIDATE_CRASH_CODE}:{_candidate_crash_detail(error)}"]
    # Validation stopped before the credential checks ran, so scan the whole
    # candidate the way a staged patch is scanned; a hit erases the file.
    try:
        credentials = sorted(_credential_paths(value)) if value else []
    except Exception:  # noqa: BLE001 - unscannable: erase, never archive
        credentials = ["/"]
    codes.extend(
        f"capture_unredacted_credential:{pointer}" for pointer in credentials
    )
    return (
        f"ValueError: invalid_host_input:{input_name}:" + ",".join(codes)
    )


def _report_candidate_crash(
    input_name: str,
    error: BaseException,
    *,
    stage: str = "validation",
) -> None:
    """Name the exception and the innermost runtime frame on stderr for the
    operator; the message is left out because it may quote the candidate."""
    where = "unknown"
    for frame in reversed(traceback.extract_tb(error.__traceback__)):
        if "runtime" in Path(frame.filename).parts:
            where = f"runtime/{Path(frame.filename).name}:{frame.lineno}"
            break
    print(
        f"{input_name}: {type(error).__name__} raised during {stage} at "
        f"{where}",
        file=sys.stderr,
    )


def candidate_paths(staging_dir: Path | str) -> list[Path]:
    staging_dir = Path(staging_dir)
    return [
        path for path in sorted(staging_dir.glob("*.json"))
        if path.name != FEEDBACK_FILENAME and not path.name.startswith(".")
    ]


def _semantic_longest_line(path: Path) -> int | None:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except UnicodeDecodeError:
        return None
    return max((len(line) for line in lines), default=0)


def _semantic_format_reason(path: Path) -> str | None:
    longest = _semantic_longest_line(path)
    if longest is None:
        return None
    if longest > SEMANTIC_MAX_LINE_CHARS:
        return (
            "ValueError: invalid_host_input:"
            f"{path.name}:semantic_json_line_too_long:"
            f"{longest}>{SEMANTIC_MAX_LINE_CHARS}"
        )
    return None


def _predecode_semantic_targets(
    path: Path,
    reason: str,
    *,
    input_dir: Path | None = None,
    records: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, str]]:
    targets: list[dict[str, str]] = []
    entries = list(parse_reason(reason))
    if not any(
        entry["code"] == "duplicate_json_key"
        for entry in entries
    ):
        try:
            decode_json(path.read_text(encoding="utf-8"))
        except DuplicateJsonKeyError as error:
            entries.append({
                "code": "duplicate_json_key",
                "detail": error.key,
            })
        except (json.JSONDecodeError, UnicodeDecodeError):
            pass
    for entry in entries:
        if entry["code"] == "duplicate_json_key":
            targets.append({
                "code": "duplicate_json_key",
                "json_pointer": "/",
                "required_state": "semantic_builder_valid",
                "detail": str(entry.get("detail", "")),
            })
    format_reason = _semantic_format_reason(path)
    if format_reason is not None:
        targets.append({
            "code": "semantic_json_line_too_long",
            "json_pointer": "/",
            "required_state": "semantic_builder_valid",
            "detail": format_reason.rsplit(":", 1)[-1],
        })
    if input_dir is not None and any(
        target["code"] == "duplicate_json_key" for target in targets
    ):
        diagnostic = _diagnostic_semantic_targets(
            path,
            input_dir=input_dir,
            records=records,
        )
        for candidate in diagnostic:
            identity = (
                candidate.get("code"),
                candidate.get("json_pointer"),
                candidate.get("required_state"),
                candidate.get("detail"),
            )
            if not any(
                (
                    existing.get("code"),
                    existing.get("json_pointer"),
                    existing.get("required_state"),
                    existing.get("detail"),
                ) == identity
                for existing in targets
            ):
                targets.append(candidate)
    return targets


def _diagnostic_semantic_targets(
    path: Path,
    *,
    input_dir: Path,
    records: Sequence[Mapping[str, Any]],
) -> list[dict[str, str]]:
    """Probe latent semantic and schedule targets behind duplicate keys.

    Never authorises promotion. Uses :func:`diagnostic_decode_json` to build
    a lossless projection of the refused source solely so hidden semantic
    defects can appear alongside the duplicate-key target in one retry
    contract. Fails closed on conflicting scalars or objects.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    try:
        value, _merged = diagnostic_decode_json(text)
    except (json.JSONDecodeError, ValueError):
        return []
    if not isinstance(value, Mapping):
        return []
    if not is_semantic_candidate(value, filename=path.name):
        return []
    if (
        path.name.endswith(".semantic.json")
        and value.get("semantic_input_schema_version") is None
    ):
        return []
    targets: list[dict[str, str]] = []
    try:
        probe_issues = probe_semantic_candidate(
            value,
            filename=path.name,
            records=records,
        )
    except Exception:
        probe_issues = ()
    for issue in probe_issues:
        row: dict[str, str] = {
            "code": issue.code,
            "json_pointer": issue.pointer,
            "required_state": "semantic_builder_valid",
        }
        if issue.detail:
            row["detail"] = issue.detail
        targets.append(row)
    try:
        schedule_errors = _semantic_schedule_errors(
            value,
            input_dir=input_dir,
        )
    except Exception:
        schedule_errors = []
    if schedule_errors:
        schedule_reason = (
            f"ValueError: invalid_host_input:{path.name}:"
            + ",".join(schedule_errors)
        )
        for target in _correction_targets(schedule_reason, value):
            identity = (
                target.get("code"),
                target.get("json_pointer"),
                target.get("required_state"),
                target.get("detail"),
            )
            if not any(
                (
                    existing.get("code"),
                    existing.get("json_pointer"),
                    existing.get("required_state"),
                    existing.get("detail"),
                ) == identity
                for existing in targets
            ):
                targets.append(target)
    return targets


def _reason_for(
    path: Path,
    *,
    input_dir: Path,
    records: Sequence[Mapping[str, Any]],
    seen_cycle_ids: set[str],
) -> str | None:
    if not SAFE_FILENAME.fullmatch(path.name):
        return f"ValueError: staged_input_filename_invalid:{path.name}"
    if (input_dir / path.name).exists():
        return f"ValueError: staged_input_filename_collision:{path.name}"
    refusal = validate_path(
        path,
        records=records,
        canonical_input_dir=input_dir,
    )
    if refusal is not None:
        return refusal["reason"]
    value = decode_json(path.read_text(encoding="utf-8"))
    cycle_id = str(value.get("cycle_id", "")).strip()
    if cycle_id and (
        cycle_id in seen_cycle_ids
        or any(
            record.get("record_id") == f"cycle-receipt:{cycle_id}"
            for record in records
        )
    ):
        return f"ValueError: staged_cycle_id_collision:{cycle_id}"
    if cycle_id:
        seen_cycle_ids.add(cycle_id)
    return None


def _canonical_cycle_ids(input_dir: Path) -> set[str]:
    from .work_order import NEXT_RUN_FILENAME
    cycle_ids = set()
    for path in input_dir.glob("*.json"):
        if path.name in (FEEDBACK_FILENAME, NEXT_RUN_FILENAME) or path.name.startswith("."):
            continue
        try:
            value = decode_json(path.read_text(encoding="utf-8"))
        except (
            json.JSONDecodeError,
            UnicodeDecodeError,
            DuplicateJsonKeyError,
        ):
            if path.stem.startswith("cycle-"):
                cycle_ids.add(path.stem)
            continue
        if not isinstance(value, Mapping):
            continue
        cycle_id = str(value.get("cycle_id", "")).strip()
        if cycle_id:
            cycle_ids.add(cycle_id)
    return cycle_ids


def _archive_target(
    path: Path,
    archive_dir: Path,
    *,
    digest: str | None = None,
) -> Path:
    digest = digest or content_sha256(path)
    return archive_dir / f"{path.stem}-{digest}{path.suffix}"


def _archive_exact_bytes(
    path: Path,
    target: Path,
    content: bytes,
) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with target.open("xb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
    except FileExistsError:
        if target.read_bytes() != content:
            raise RejectedArchiveCollisionError(
                f"rejected_archive_collision:{target.name}")
    path.unlink()
    return target


# Refused bytes with a raw IBKR position row or account-summary field
# (runtime/raw_account_shapes.py) never enter the published tree (#416,
# round 4: bookreconcile1's lifecycle evidence). They move to the private
# root under the digest the rejection ledger records, and the refusal reads
# as an erasure: the receipt keeps its whole-file sha256, the refusal its
# codes and correction targets (FEEDBACK adds the guidance
# ``raw_account_shapes_withheld`` from the erasure reason), and nobody can
# patch bytes that were not kept.
RAW_SHAPES_ERASURE = "raw_account_shapes"
PRIVATE_REFUSED_DIRECTORY = "refused"


def _raw_shapes(path: Path) -> bool:
    try:
        text = path.read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return False
    return bool(text_shapes(path.name, text))


def _withhold_private(*paths: Path) -> None:
    """Move refused files out of the repository into
    ``<private root>/refused/<stem>-<sha256><suffix>`` (0700/0600). A copy
    that cannot be written is dropped, never published: the ledger's
    digest still binds the bytes."""
    folder = private_root() / PRIVATE_REFUSED_DIRECTORY
    for path in dict.fromkeys(paths):
        try:
            data = path.read_bytes()
        except OSError:
            continue
        digest = hashlib.sha256(data).hexdigest()
        try:
            folder.mkdir(parents=True, exist_ok=True)
            os.chmod(folder, 0o700)
            target = folder / f"{path.stem}-{digest}{path.suffix}"
            if not target.exists():
                temp = target.with_name(f".{target.name}.partial")
                temp.write_bytes(data)
                os.chmod(temp, 0o600)
                os.replace(temp, target)
        except OSError:
            pass
        path.unlink(missing_ok=True)


def _archive_rejected(path: Path, rejected_dir: Path) -> Path:
    content = path.read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    target = _archive_target(path, rejected_dir, digest=digest)
    return _archive_exact_bytes(path, target, content)


def _active_receipt_identifiers(
    records: Sequence[Mapping[str, Any]],
) -> tuple[set[str], set[str]]:
    snapshot_prefixes = set()
    cycle_ids = set()
    for record in records:
        if record.get("record_type") != "cycle_receipt":
            continue
        payload = record.get("payload")
        if not isinstance(payload, Mapping):
            continue
        snapshot_id = str(payload.get("snapshot_id", "")).strip()
        if snapshot_id:
            snapshot_prefixes.add(snapshot_id.split(":", 1)[0])
        cycle_id = str(payload.get("cycle_id", "")).strip()
        if cycle_id:
            cycle_ids.add(cycle_id)
        record_id = str(record.get("record_id", "")).strip()
        if record_id.startswith("cycle-receipt:"):
            cycle_ids.add(record_id.split(":", 1)[1])
    return snapshot_prefixes, cycle_ids


def _input_cycle_id(path: Path) -> str | None:
    value = _candidate_value(path)
    if isinstance(value, Mapping):
        cycle_id = str(value.get("cycle_id", "")).strip()
        if cycle_id:
            return cycle_id
    recovered = extract_top_level_field(path, "cycle_id")
    if recovered is None:
        return None
    cycle_id = str(recovered).strip()
    return cycle_id or None


def _quarantine_unpromoted_inputs(
    staging_dir: Path,
    input_dir: Path,
    *,
    records: Sequence[Mapping[str, Any]],
    rejection_history: list[dict[str, Any]],
) -> tuple[list[dict[str, str]], list[dict[str, Any]], list[dict[str, str]]]:
    policy = load_policy(input_dir)
    quarantine_dir = staging_dir / REJECTED_DIRECTORY / UNVALIDATED_DIRECTORY
    snapshot_prefixes, receipt_cycle_ids = _active_receipt_identifiers(records)
    from .work_order import NEXT_RUN_FILENAME
    pending = [
        path for path in sorted(input_dir.glob("*.json"))
        if path.name not in (FEEDBACK_FILENAME, NEXT_RUN_FILENAME)
        and not path.name.startswith(".")
        and not is_promoted_input(path, policy)
    ]
    plans: list[dict[str, Any]] = []
    infrastructure_failures: list[dict[str, str]] = []
    for path in pending:
        cycle_id = _input_cycle_id(path)
        if (
            path.stem in snapshot_prefixes
            or path.name in snapshot_prefixes
            or (cycle_id is not None and cycle_id in receipt_cycle_ids)
        ):
            infrastructure_failures.append({
                "input": path.name,
                "error": f"host_input_already_accepted:{path.name}",
            })
            continue
        source_bytes = path.read_bytes()
        source_digest = hashlib.sha256(source_bytes).hexdigest()
        source_target = _archive_target(
            path,
            quarantine_dir,
            digest=source_digest,
        )
        if source_target.exists() and source_target.read_bytes() != source_bytes:
            infrastructure_failures.append({
                "input": path.name,
                "error": (
                    "RejectedArchiveCollisionError: "
                    f"rejected_archive_collision:{source_target.name}"
                ),
            })
            continue
        marker = marker_path(input_dir, path.name)
        marker_bytes = None
        marker_target = None
        if marker.exists():
            marker_bytes = marker.read_bytes()
            marker_digest = hashlib.sha256(marker_bytes).hexdigest()
            marker_target = _archive_target(
                marker,
                quarantine_dir,
                digest=marker_digest,
            )
            if (
                marker_target.exists()
                and marker_target.read_bytes() != marker_bytes
            ):
                infrastructure_failures.append({
                    "input": path.name,
                    "error": (
                        "RejectedArchiveCollisionError: "
                        f"rejected_archive_collision:{marker_target.name}"
                    ),
                })
                continue
        plans.append({
            "path": path,
            "cycle_id": cycle_id or "",
            "source_bytes": source_bytes,
            "source_digest": source_digest,
            "source_target": source_target,
            "marker": marker if marker.exists() else None,
            "marker_bytes": marker_bytes,
            "marker_target": marker_target,
        })
    if infrastructure_failures:
        return [], rejection_history, infrastructure_failures

    refusals: list[dict[str, str]] = []
    for plan in plans:
        path = plan["path"]
        withheld = _raw_shapes(path)
        if withheld:
            _withhold_private(path)
        archived = None if withheld else _archive_exact_bytes(
            path,
            plan["source_target"],
            plan["source_bytes"],
        )
        marker_archive = None
        if plan["marker"] is not None and plan["marker_target"] is not None:
            marker_archive = _archive_exact_bytes(
                plan["marker"],
                plan["marker_target"],
                plan["marker_bytes"],
            )
        reason = f"ValueError: host_input_not_promoted:{path.name}"
        event: dict[str, Any] = {
            "candidate_id": (
                f"{path.name}@sha256:{plan['source_digest']}"
            ),
            "input": path.name,
            "cycle_id": plan["cycle_id"],
            "sha256": plan["source_digest"],
            "archive": (f"unvalidated/{archived.name}"
                        if archived is not None else None),
            "erased": withheld,
            "refused_at": datetime.now(timezone.utc).isoformat(),
            "codes": _rejection_codes(reason),
            "correction_targets": [],
        }
        if withheld:
            event["erasure_reason"] = RAW_SHAPES_ERASURE
        if marker_archive is not None:
            event["marker_archive"] = f"unvalidated/{marker_archive.name}"
        rejection_history = _append_rejection_event(
            quarantine_dir.parent / REJECTION_LEDGER,
            event,
        )
        refusal: dict[str, str] = {
            "input": path.name,
            "reason": reason,
            "candidate_id": event["candidate_id"],
            "archive": event["archive"],
            "erased": withheld,
            **({"erasure_reason": RAW_SHAPES_ERASURE} if withheld else {}),
        }
        if marker_archive is not None:
            refusal["marker_archive"] = f"unvalidated/{marker_archive.name}"
        refusals.append(refusal)
    return refusals, rejection_history, []


def _semantic_file_is_patch_shaped(path: Path) -> bool:
    """Deterministic shape check only: does this decode to a v1/v2 patch?

    A ``.semantic.json`` file is meant to hold a complete candidate. When its
    top-level keys are exactly the compact-patch shape instead, the full
    validator refuses it for missing every canonical field (``as_of``,
    ``cycle_id``, ``decision``, ...) rather than for being a patch in the
    wrong place. Route it through the same expansion path
    ``.semantic-patch.json`` uses instead of the full-candidate path.
    """
    if not path.name.endswith(".semantic.json"):
        return False
    try:
        value = decode_json(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, DuplicateJsonKeyError,
            json.JSONDecodeError, ValueError):
        return False
    if not isinstance(value, Mapping):
        return False
    keys = set(value)
    return keys == _SEMANTIC_PATCH_REQUIRED_KEYS or keys == (
        _SEMANTIC_PATCH_REQUIRED_KEYS | _SEMANTIC_PATCH_OPTIONAL_KEYS
    )


def _misplaced_staging_files(staging_dir: Path) -> list[Path]:
    """Every *.json file staged under a subdirectory the pipeline ignores.

    candidate_paths() only globs staging_dir/*.json, so anything a host
    stages one directory deeper -- host_staging/candidates/x.semantic.json,
    say -- is never read, never refused, and never explained. It just sits
    there forever with no feedback.
    """
    if not staging_dir.is_dir():
        return []
    found: list[Path] = []
    for entry in sorted(staging_dir.iterdir()):
        if not entry.is_dir() or entry.name in RESERVED_STAGING_SUBDIRS:
            continue
        found.extend(sorted(entry.rglob("*.json")))
    return found


def _process_misplaced_staging_files(
    staging_dir: Path,
    *,
    rejected_dir: Path,
    ledger_path: Path,
    rejection_history: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    refusals: list[dict[str, Any]] = []
    for path in _misplaced_staging_files(staging_dir):
        relative = path.relative_to(staging_dir).as_posix()
        digest = content_sha256(path)
        candidate_id = f"{relative}@sha256:{digest}"
        reason = f"ValueError: staging_file_misplaced:{relative}"
        # Archiving (not leaving it in place) is what makes this idempotent:
        # the file is gone from the offending subdirectory, so the next pass
        # never rediscovers and re-refuses the same bytes.
        withheld = _raw_shapes(path)
        if withheld:
            _withhold_private(path)
        archive = None if withheld else _archive_rejected(
            path, rejected_dir).name
        event = {
            "candidate_id": candidate_id,
            "input": path.name,
            "cycle_id": "",
            "sha256": digest,
            "archive": archive,
            "erased": withheld,
            "erasure_reason": RAW_SHAPES_ERASURE if withheld else None,
            "refused_at": datetime.now(timezone.utc).isoformat(),
            "codes": _rejection_codes(reason),
            "correction_targets": [],
            "schedule_context": None,
        }
        rejection_history = _append_rejection_event(ledger_path, event)
        refusals.append({
            "input": path.name,
            "reason": reason,
            "candidate_id": candidate_id,
            "archive": archive,
            "erased": withheld,
            **({"erasure_reason": RAW_SHAPES_ERASURE} if withheld else {}),
            "correction_targets": [],
        })
    return refusals, rejection_history


def _process_run_notes(
    staging_dir: Path,
    *,
    ledger_path: Path,
    rejection_history: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Check every file under host_staging/run_notes/. A valid note stays
    for the readers; anything else is refused and erased, never archived
    (it may hold account detail, runtime/run_notes.py). Candidates are
    never read here, so no candidate's admission changes."""
    return _process_host_files(
        staging_dir, RUN_NOTES_DIRECTORY, note_problems, RUN_NOTE_CODE,
        lambda stem: stem if RUN_NOTE_CYCLE_ID.fullmatch(stem) else "",
        ledger_path=ledger_path, rejection_history=rejection_history)


def _process_decision_cards(
    staging_dir: Path,
    *,
    ledger_path: Path,
    rejection_history: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """host_staging/cards/ (#914), by the run-note rule: a valid card stays
    for the executor to freeze, anything else is refused and erased."""
    return _process_host_files(
        staging_dir, DECISION_CARDS_DIRECTORY, card_problems,
        DECISION_CARD_CODE,
        lambda stem: stem.rsplit(".", 1)[0] if CARD_ID.fullmatch(stem) else "",
        ledger_path=ledger_path, rejection_history=rejection_history)


def _process_host_files(
    staging_dir: Path,
    directory: str,
    problems_of: Any,
    code: str,
    cycle_of: Any,
    *,
    ledger_path: Path,
    rejection_history: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    notes_dir = staging_dir / directory
    if not notes_dir.is_dir():
        return [], rejection_history
    refusals: list[dict[str, Any]] = []
    for path in sorted(item for item in notes_dir.rglob("*") if item.is_file()):
        relative = path.relative_to(notes_dir).as_posix()
        data = path.read_bytes()
        problems = problems_of(relative, data)
        if not problems:
            continue
        digest = hashlib.sha256(data).hexdigest()
        staged = f"{directory}/{relative}"
        candidate_id = f"{staged}@sha256:{digest}"
        reason = (f"ValueError: {code}:{staged}:"
                  + ";".join(problems))
        path.unlink()
        stem = path.name[:-len(".json")] if path.name.endswith(".json") else ""
        event = {
            "candidate_id": candidate_id,
            "input": path.name,
            "cycle_id": cycle_of(stem),
            "sha256": digest,
            "archive": None,
            "erased": True,
            "erasure_reason": code,
            "refused_at": datetime.now(timezone.utc).isoformat(),
            "codes": _rejection_codes(reason),
            "correction_targets": [],
            "schedule_context": None,
        }
        rejection_history = _append_rejection_event(ledger_path, event)
        refusals.append({
            "input": path.name,
            "reason": reason,
            "candidate_id": candidate_id,
            "archive": None,
            "erased": True,
            "correction_targets": [],
        })
    return refusals, rejection_history


def _relay_pointer_paths(staging_dir: Path) -> list[Path]:
    relay_dir = staging_dir / RELAY_DIRECTORY
    if not relay_dir.is_dir():
        return []
    return sorted(relay_dir.glob("*.json"))


def _parse_relay_pointer(path: Path) -> dict[str, str]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise _RelayPointerError("shape") from None
    try:
        value = decode_json(text)
    except (DuplicateJsonKeyError, json.JSONDecodeError, ValueError):
        raise _RelayPointerError("shape") from None
    if (
        not isinstance(value, Mapping)
        or set(value) != RELAY_POINTER_KEYS
        or value.get("schema_version") != 1
    ):
        raise _RelayPointerError("shape")
    commit = value.get("commit")
    if not isinstance(commit, str) or not RELAY_SHA_PATTERN.fullmatch(commit):
        raise _RelayPointerError("sha_format")
    target = value.get("path")
    if (
        not isinstance(target, str)
        or not RELAY_PATH_PATTERN.fullmatch(target)
        or target == f"host_staging/{FEEDBACK_FILENAME}"
        or not SAFE_FILENAME.fullmatch(target.split("/", 1)[1])
    ):
        raise _RelayPointerError("path_not_top_level")
    return {"commit": commit, "path": target}


class _RelayGitResult:
    """Enough of subprocess.CompletedProcess for the relay call sites."""

    __slots__ = ("returncode", "stdout", "stderr")

    def __init__(self, returncode: int, stdout, stderr):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


# A sentinel returncode distinct from any real git exit code, so a fetch
# call site can tell "the process hung or errored before git even replied"
# apart from "git replied and refused" -- the first is fetch_failed
# (infrastructure, retry later), the second is commit_not_found (the SHA is
# simply wrong).
_RELAY_GIT_TIMED_OUT = 124


def _relay_git(
    repo_root: Path,
    *args: str,
    text: bool = True,
) -> _RelayGitResult:
    # Every relay git call is bounded, and a timeout is caught here rather
    # than left to propagate: a hung or unreachable fetch must refuse the
    # one pointer it belongs to, never stall or crash the whole intake pass
    # for every other pending candidate in the same run.
    try:
        result = subprocess.run(
            ["git", "-C", str(repo_root), *args],
            capture_output=True,
            text=text,
            timeout=RELAY_GIT_TIMEOUT_SECONDS,
        )
    except (subprocess.TimeoutExpired, OSError):
        empty = "" if text else b""
        return _RelayGitResult(_RELAY_GIT_TIMED_OUT, empty, empty)
    return _RelayGitResult(result.returncode, result.stdout, result.stderr)


def _relay_repo_root(staging_dir: Path) -> Path:
    result = _relay_git(staging_dir, "rev-parse", "--show-toplevel")
    if result.returncode:
        raise _RelayPointerError("commit_not_found")
    return Path(result.stdout.strip())


def _relay_fetch(repo_root: Path, want: str) -> None:
    """Fetch one object (commit or blob) by SHA, bounded and fail-closed.

    GitHub serves any object it has ever received, referenced or not, so
    this works against a normal full or partial (`filter: blob:none`)
    checkout in both the Mac worktree and the Actions runner without any
    special checkout configuration -- it just needs network access to
    origin, which both already have. A partial-clone checkout omits blob
    content from this call automatically (its own configured filter still
    applies), which is why the blob is fetched again explicitly, by its own
    SHA, once its path is known.
    """
    fetch = _relay_git(repo_root, "fetch", "--quiet", "origin", want)
    if fetch.returncode == _RELAY_GIT_TIMED_OUT:
        raise _RelayPointerError("fetch_failed")
    if fetch.returncode:
        raise _RelayPointerError("commit_not_found")


def _relay_fetch_and_resolve_parent(repo_root: Path, commit: str) -> str:
    """Fetch the dangling commit by SHA and return its sole parent's SHA."""
    _relay_fetch(repo_root, commit)
    verify = _relay_git(
        repo_root, "cat-file", "-e", f"{commit}^{{commit}}",
    )
    if verify.returncode:
        raise _RelayPointerError("commit_not_found")
    parents = _relay_git(
        repo_root, "rev-list", "--parents", "-n", "1", commit,
    )
    tokens = parents.stdout.split()
    if parents.returncode or len(tokens) != 2:
        raise _RelayPointerError("commit_not_found")
    return tokens[1]


def _relay_single_changed_path(
    repo_root: Path, parent: str, commit: str,
) -> str:
    diff = _relay_git(
        repo_root, "diff", "--name-status", "--no-renames", parent, commit,
    )
    if diff.returncode:
        raise _RelayPointerError("commit_not_found")
    rows = [
        line.partition("\t") for line in diff.stdout.splitlines() if line
    ]
    changed = [name for status, _, name in rows if status[:1] in ("A", "M")]
    if len(changed) != len(rows) or len(changed) != 1:
        raise _RelayPointerError("multi_file")
    return changed[0]


def _relay_blob_bytes(repo_root: Path, commit: str, path: str) -> bytes:
    # Trees are always fully fetched even under `blob:none`, so the blob's
    # own SHA can be resolved locally without touching the network.
    blob_sha_result = _relay_git(repo_root, "rev-parse", f"{commit}:{path}")
    if blob_sha_result.returncode:
        raise _RelayPointerError("commit_not_found")
    blob_sha = blob_sha_result.stdout.strip()
    # Explicit rather than relying on partial-clone's implicit lazy fetch:
    # deterministic, boundable with the same 60s timeout, and a no-op (fast,
    # already-local) on a full clone.
    fetch = _relay_git(repo_root, "fetch", "--quiet", "origin", blob_sha)
    if fetch.returncode:
        raise _RelayPointerError("fetch_failed")
    read = _relay_git(repo_root, "cat-file", "-p", blob_sha, text=False)
    if read.returncode:
        raise _RelayPointerError("fetch_failed")
    return read.stdout


def _land_relay_pointer(repo_root: Path, staging_dir: Path, commit: str,
                         target: str) -> None:
    parent = _relay_fetch_and_resolve_parent(repo_root, commit)
    changed = _relay_single_changed_path(repo_root, parent, commit)
    if changed != target:
        raise _RelayPointerError("path_mismatch")
    head = _relay_git(repo_root, "rev-parse", "HEAD").stdout.strip()
    ancestor = _relay_git(
        repo_root, "merge-base", "--is-ancestor", parent, head,
    )
    if ancestor.returncode:
        raise _RelayPointerError("not_ancestor")
    blob = _relay_blob_bytes(repo_root, commit, target)
    if len(blob) > RELAY_MAX_BLOB_BYTES:
        raise _RelayPointerError("too_large")
    destination = repo_root / target
    if destination.exists():
        if destination.read_bytes() == blob:
            return
        raise _RelayPointerError("conflicting_existing")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(blob)


def _process_relay_pointers(
    staging_dir: Path,
    *,
    rejected_dir: Path,
    ledger_path: Path,
    rejection_history: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    pointer_paths = _relay_pointer_paths(staging_dir)
    refusals: list[dict[str, Any]] = []
    if not pointer_paths:
        return refusals, rejection_history
    try:
        repo_root = _relay_repo_root(staging_dir)
    except _RelayPointerError:
        repo_root = None
    for pointer_path in pointer_paths:
        digest = content_sha256(pointer_path)
        candidate_id = f"relay/{pointer_path.name}@sha256:{digest}"
        try:
            pointer = _parse_relay_pointer(pointer_path)
            if repo_root is None:
                raise _RelayPointerError("commit_not_found")
            _land_relay_pointer(
                repo_root, staging_dir, pointer["commit"], pointer["path"],
            )
        except _RelayPointerError as error:
            reason = f"ValueError: relay_pointer_invalid:{error}"
            archived = _archive_rejected(pointer_path, rejected_dir)
            event = {
                "candidate_id": candidate_id,
                "input": pointer_path.name,
                "cycle_id": "",
                "sha256": digest,
                "archive": archived.name,
                "erased": False,
                "erasure_reason": None,
                "refused_at": datetime.now(timezone.utc).isoformat(),
                "codes": _rejection_codes(reason),
                "correction_targets": [],
                "schedule_context": None,
            }
            rejection_history = _append_rejection_event(ledger_path, event)
            refusals.append({
                "input": pointer_path.name,
                "reason": reason,
                "candidate_id": candidate_id,
                "archive": archived.name,
                "erased": False,
                "correction_targets": [],
            })
        else:
            # Landed (or already-identical, which is the idempotent no-op
            # case): the pointer is spent either way and the target bytes,
            # if newly written, fall through to the normal candidate scan
            # started right after this function returns in the same pass.
            pointer_path.unlink()
    return refusals, rejection_history


def _expand_staged_patch(
    path: Path,
    *,
    scratch_dir: Path,
    rejected_dir: Path,
    history: Sequence[Mapping[str, Any]],
) -> tuple[Path, MaterializedSemanticPatch]:
    try:
        patch = decode_json(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, DuplicateJsonKeyError):
        raise SemanticPatchError("semantic_patch_invalid:decode") from None
    if not isinstance(patch, Mapping):
        raise SemanticPatchError("semantic_patch_invalid:schema")
    if _credential_paths(patch):
        raise SemanticPatchError(
            "semantic_patch_invalid:capture_unredacted_credential"
        )
    base_id = patch.get("base_candidate_id")
    refusal = next(
        (
            row for row in reversed(history)
            if row.get("candidate_id") == base_id
        ),
        None,
    )
    if refusal is None:
        raise SemanticPatchError("semantic_patch_invalid:base_not_refused")
    archive = refusal.get("archive")
    if (
        not isinstance(archive, str)
        or not archive
        or Path(archive).name != archive
        or refusal.get("erased")
    ):
        raise SemanticPatchError("semantic_patch_invalid:base_archive")
    source = rejected_dir / archive
    if not source.is_file():
        raise SemanticPatchError("semantic_patch_invalid:base_missing")
    materialized = materialize_semantic_patch(
        path.read_bytes(),
        archive_name=archive,
        archive_bytes=source.read_bytes(),
        refusal=refusal,
    )
    expanded = scratch_dir / materialized.output_name
    expanded.write_bytes(materialized.source_bytes)
    if _credential_paths(decode_json(materialized.source_bytes.decode())):
        raise SemanticPatchError(
            "semantic_patch_invalid:capture_unredacted_credential"
        )
    return expanded, materialized


def _profile_schedule_contract(
    input_dir: Path,
) -> Mapping[str, Any] | None:
    try:
        return load_schedule_contract(input_dir.resolve().parent)
    except (OSError, ValueError, json.JSONDecodeError):
        return None


def _semantic_schedule_errors(
    value: Mapping[str, Any],
    *,
    input_dir: Path,
    contract: Mapping[str, Any] | None = None,
) -> list[str]:
    if contract is None:
        contract = _profile_schedule_contract(input_dir)
        if contract is None:
            return []
    # Validate the context the builder will actually emit: absent mechanical
    # constants are filled there, so reporting them here would send the host
    # to fix fields that are not wrong.
    context = value.get("schedule_context")
    if isinstance(context, Mapping):
        filled = {"schedule_context": deepcopy(dict(context))}
        _fill_schedule_context_mechanics(filled, schedule_contract=contract)
        context = filled["schedule_context"]
    return validate_schedule_context(
        context,
        contract=contract,
        candidate_as_of=value.get("as_of"),
        candidate_cycle_id=value.get("cycle_id"),
    )


# Full-review-only sections a focused (host_work) run may not carry. They are
# dropped with a warning instead of refusing the run: forecasts need the
# decision snapshot only a full review has (metapostearningsreview1,
# 2026-10-26, refused for one forecast). Instruction sections are NOT here:
# dropping instruction evidence would hide a broker write, so those still
# refuse and the host stages instructions only in full reviews.
FOCUSED_DROPPABLE_FIELDS = (
    "forecast_registrations",
    "forecast_outcomes",
    "lessons",
    "memory_distillation",
    "goal_observations",
    "mutation",
    "mutation_proposals",
)


def _drop_focused_full_review_fields(
    value: Any,
) -> tuple[Any, tuple[str, ...]]:
    if not isinstance(value, Mapping) or not isinstance(
        value.get("host_work"), Mapping,
    ):
        return value, ()
    present = [
        field for field in FOCUSED_DROPPABLE_FIELDS
        if value.get(field) not in (None, [], {}, "")
    ]
    if not present:
        return value, ()
    cleaned = {k: v for k, v in value.items() if k not in present}
    return cleaned, tuple(
        f"{SEMANTIC_BEST_EFFORT_WARNING_PREFIX}:"
        f"focused_run_full_review_field_dropped|/{field}"
        for field in present
    )


def _semantic_reason(
        path: Path,
        value: Mapping[str, Any],
        *,
        input_dir: Path,
        records: Sequence[Mapping[str, Any]],
        extra_warnings: Sequence[str] = (),
) -> tuple[
        BuiltSemanticCandidate | None,
        str | None,
        list[dict[str, str]],
]:
    """Admission of one semantic candidate. A candidate that makes the
    probe, the builder or validation raise (a field of the wrong type,
    round 5 L33) is refused as staged_candidate_crash; it is never built."""
    try:
        return _semantic_reason_checked(
            path,
            value,
            input_dir=input_dir,
            records=records,
            extra_warnings=extra_warnings,
        )
    except (OSError, RejectedArchiveCollisionError):
        raise
    except Exception as error:  # noqa: BLE001 - refuse, never abort intake
        _report_candidate_crash(path.name, error)
        return None, _candidate_crash_reason(path.name, error, value), []


def _semantic_reason_checked(
        path: Path,
        value: Mapping[str, Any],
        *,
        input_dir: Path,
        records: Sequence[Mapping[str, Any]],
        extra_warnings: Sequence[str] = (),
) -> tuple[
        BuiltSemanticCandidate | None,
        str | None,
        list[dict[str, str]],
]:
        # No account data (after its cutover), on the bytes the host
        # published: the builder never sees a field it drops.
        private = private_account_data_errors(value)
        if private:
            return (
                None,
                f"ValueError: invalid_host_input:{path.name}:"
                + ",".join(private),
                [],
            )
        schedule_contract = _profile_schedule_contract(input_dir)
        schedule_errors = _semantic_schedule_errors(
            value,
            input_dir=input_dir,
            contract=schedule_contract,
        )
        schedule_reason = (
            f"ValueError: invalid_host_input:{path.name}:"
            + ",".join(schedule_errors)
            if schedule_errors
            else None
        )
        schedule_targets = (
            _correction_targets(schedule_reason, value)
            if schedule_reason is not None
            else []
        )
        probe_issues = probe_semantic_candidate(
            value,
            filename=path.name,
            records=records,
        )
        # Strict-core split (operator decision 2026-10-14): a probe issue
        # outside the strict core never refuses here; the best-effort build
        # below drops or defaults it and records a warning instead.
        strict_probe_issues, _best_effort_probe_issues = (
            partition_semantic_issues(probe_issues, value)
        )
        if strict_probe_issues:
            targets = [{
                "code": issue.code,
                "json_pointer": issue.pointer,
                "required_state": "semantic_builder_valid",
                **({"detail": issue.detail} if issue.detail else {}),
            } for issue in probe_issues]
            targets.extend(schedule_targets)
            reason = (
                f"ValueError: invalid_host_input:{path.name}:"
                + ",".join(
                    f"semantic_candidate_invalid:{issue.code}|"
                    f"{issue.pointer}|{issue.detail}"
                    for issue in probe_issues
                )
                + (
                    "," + ",".join(schedule_errors)
                    if schedule_errors
                    else ""
                )
            )
            return None, reason, targets
        try:
            built = build_semantic_candidate_best_effort(
                value,
                filename=path.name,
                records=records,
                schedule_contract=schedule_contract,
            )
        except SemanticCandidateError as error:
            targets = [{
                "code": issue.code,
                "json_pointer": issue.pointer,
                "required_state": "semantic_builder_valid",
                **({"detail": issue.detail} if issue.detail else {}),
            } for issue in error.issues]
            targets.extend(schedule_targets)
            reason = (
                f"ValueError: invalid_host_input:{path.name}:"
                + ",".join(
                    f"semantic_candidate_invalid:{issue.code}|"
                    f"{issue.pointer}|{issue.detail}"
                    for issue in error.issues
                )
                + (
                    "," + ",".join(schedule_errors)
                    if schedule_errors
                    else ""
                )
            )
            return None, reason, targets
        return _built_candidate_reason(
            path,
            built,
            input_dir=input_dir,
            records=records,
            extra_warnings=extra_warnings,
        )


def _built_candidate_reason(
        path: Path,
        built: BuiltSemanticCandidate,
        *,
        input_dir: Path,
        records: Sequence[Mapping[str, Any]],
        extra_warnings: Sequence[str] = (),
) -> tuple[
            BuiltSemanticCandidate,
            str | None,
            list[dict[str, str]],
]:
        profile_root = input_dir.resolve().parent
        try:
            input_document_from_value(built.canonical, profile_root=profile_root)
        except InputArtifactError as error:
            return (
                built,
                f"ValueError: invalid_host_input:{path.name}:{error}",
                [],
            )

        def _validate(candidate: Mapping[str, Any]) -> list[str]:
            try:
                document = input_document_from_value(
                    candidate, profile_root=profile_root,
                )
            except InputArtifactError as error:
                return [f"input_artifact_invalid:{error}"]
            return validate_input(
                document.hydrated,
                built.target_name,
                records=records,
                input_dir=input_dir,
                require_full_schema=True,
            )

        # Quality/governance refusal codes are warned and the offending
        # optional row quarantined from the canonical candidate rather than
        # refusing the whole candidate; only an INTEGRITY error still
        # refuses. See runtime/admission_policy.py.
        admission = admit_with_quarantine(
            built.canonical, built.canonical, validate=_validate,
        )
        if admission.refused:
            reason = (
                f"ValueError: invalid_host_input:{path.name}:"
                + ",".join(admission.integrity_errors)
            )
            targets = _correction_targets(reason, built.canonical)
            for target in targets:
                canonical_pointer = str(target.get("json_pointer", ""))
                target["canonical_json_pointer"] = canonical_pointer
                target["json_pointer"] = translate_pointer(
                    canonical_pointer,
                    built.pointer_map,
                )
            return built, reason, targets
        # Builder best-effort drops (semantic_best_effort) come first, then
        # admission's own warnings/quarantine on the built canonical, then a
        # ROLL that does not say which expiry it took, an option limit off
        # its price tick and a sale repeating one the operator rejected
        # without a newer thesis (warnings only).
        warnings = [
            *extra_warnings,
            *built.admission_warnings,
            *(
                warning for warning in admission.quality_warnings
                if warning not in built.admission_warnings
            ),
            *roll_expiry_warnings(admission.data),
            *off_tick_warnings(admission.data),
            *resale_warnings(admission.data, records,
                             profile_root=profile_root),
        ]
        quarantine = [
            *(dict(row) for row in built.admission_quarantine),
            *(dict(row) for row in admission.quarantine_actions),
        ]
        if warnings or quarantine:
            # Embedded so run_one's receipt reports what staging dropped:
            # re-admitting the already-cleaned canonical cannot see it.
            canonical = with_staging_admission(
                admission.data, warnings, quarantine,
            )
            canonical_bytes = (
                json.dumps(
                    canonical,
                    indent=2,
                    ensure_ascii=True,
                    sort_keys=False,
                    allow_nan=False,
                )
                + "\n"
            ).encode("utf-8")
            built = dataclasses.replace(
                built,
                canonical=canonical,
                canonical_bytes=canonical_bytes,
                admission_warnings=tuple(warnings),
                admission_quarantine=tuple(quarantine),
            )
        return built, None, []


def _refresh_semantic_rejection_history(
    staging_dir: Path,
    input_dir: Path,
    history: Sequence[Mapping[str, Any]],
    *,
    records: Sequence[Mapping[str, Any]],
    active_candidate_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    refreshed = []
    for event in history:
        row = dict(event)
        if (
            active_candidate_ids is not None
            and str(row.get("candidate_id", "")) not in active_candidate_ids
        ):
            refreshed.append(row)
            continue
        archive = str(row.get("archive", "")).strip()
        input_name = str(row.get("input", "")).strip()
        path = staging_dir / REJECTED_DIRECTORY / archive
        if not archive or not input_name or not path.is_file():
            refreshed.append(row)
            continue
        value = _candidate_value(path)
        if value is None and input_name.endswith(".semantic.json"):
            targets = _predecode_semantic_targets(
                path,
                str(row.get("reason", "")),
                input_dir=input_dir,
                records=records,
            )
            if targets:
                row["correction_targets"] = targets
            refreshed.append(row)
            continue
        if (
            not is_semantic_candidate(value, filename=input_name)
            or (
                input_name.endswith(".semantic.json")
                and value.get("semantic_input_schema_version") is None
            )
        ):
            refreshed.append(row)
            continue
        try:
            _built, reason, targets = _semantic_reason(
                Path(input_name),
                value,
                input_dir=input_dir,
                records=records,
            )
            if _built is None:
                for target in _journaled_retry_targets(event, history):
                    if not _canonical_retry_target(target):
                        continue
                    identity = (
                        target.get("code"),
                        target.get("json_pointer"),
                        target.get("required_state"),
                    )
                    if not any(
                        (
                            existing.get("code"),
                            existing.get("json_pointer"),
                            existing.get("required_state"),
                        ) == identity
                        for existing in targets
                    ):
                        targets.append({
                            **target,
                            "verification_status": "pending_builder",
                        })
            lineage_codes = retry_lineage_errors(
                value,
                refusals=history,
                candidate_id=str(row.get("candidate_id", "")),
            )
            reason = _with_additional_codes(
                reason,
                input_name=input_name,
                codes=lineage_codes,
            )
            if reason is not None:
                for target in _correction_targets(reason, value):
                    identity = (
                        target.get("code"),
                        target.get("json_pointer"),
                        target.get("required_state"),
                        target.get("detail"),
                    )
                    if not any(
                        (
                            existing.get("code"),
                            existing.get("json_pointer"),
                            existing.get("required_state"),
                            existing.get("detail"),
                        ) == identity
                        for existing in targets
                    ):
                        targets.append(target)
                row["reason"] = reason
                row["codes"] = _rejection_codes(reason)
                row["correction_targets"] = targets
        except (OSError, RejectedArchiveCollisionError):
            raise
        except Exception as error:  # noqa: BLE001 - keep the recorded refusal
            _report_candidate_crash(input_name, error, stage="refresh")
            row = dict(event)
        refreshed.append(row)
    return refreshed


def _promote_semantic_candidate(
        path: Path,
        built: BuiltSemanticCandidate,
        *,
        input_dir: Path,
        source_digest: str,
        source_reformatted: bool = False,
        source_longest_line_chars: int | None = None,
        accepted_dir: Path | None = None,
        patch_provenance: Mapping[str, Any] | None = None,
) -> Path:
        target = input_dir / built.target_name
        if target.exists():
            raise FileExistsError(
                f"staged_input_filename_collision:{built.target_name}"
            )
        accepted = accepted_dir or (path.parent / "accepted_sources")
        accepted.mkdir(parents=True, exist_ok=True)
        source_target = (
            accepted
            / f"{path.stem}-{source_digest}{path.suffix}"
        )
        metadata_target = source_target.with_suffix(
            source_target.suffix + ".build.json"
        )
        if (
            source_target.exists()
            and source_target.read_bytes() != path.read_bytes()
        ):
            raise RejectedArchiveCollisionError(
                f"semantic_source_collision:{source_target.name}"
            )
        shutil.copyfile(path, source_target)
        metadata_target.write_text(
            json.dumps({
                "semantic_input_schema_version": 1,
                "builder_version": built.builder_version,
                "source_sha256": source_digest,
                "canonical_sha256": hashlib.sha256(
                    built.canonical_bytes
                ).hexdigest(),
                "canonical_filename": built.target_name,
                "source_reformatted": source_reformatted,
                "source_longest_line_chars": source_longest_line_chars,
                **(
                    {
                        "corrects_candidate_id":
                        built.canonical.get("corrects_candidate_id")
                    }
                    if "corrects_candidate_id" in built.canonical
                    else {}
                ),
                **(
                    {"patch_provenance": patch_provenance}
                    if patch_provenance is not None
                    else {}
                ),
            }, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            dir=target.parent,
            prefix=f".{target.name}.",
            delete=False,
        ) as handle:
            temp = Path(handle.name)
            handle.write(built.canonical_bytes)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.replace(temp, target)
        finally:
            temp.unlink(missing_ok=True)
        marker = marker_path(input_dir, target.name)
        marker.parent.mkdir(parents=True, exist_ok=True)
        digest = content_sha256(target)
        marker.write_text(
            f"{target.name}@sha256:{digest}\n",
            encoding="utf-8",
        )
        path.unlink()
        return target


def process_staging(
    staging_dir: Path | str,
    input_dir: Path | str,
    *,
    records: Sequence[Mapping[str, Any]],
    refresh_feedback: bool = False,
) -> tuple[list[str], list[dict[str, str]]]:
    staging_dir = Path(staging_dir)
    input_dir = Path(input_dir)
    input_dir.mkdir(parents=True, exist_ok=True)
    try:
        policy = load_policy(input_dir)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        raise StagingIntakeInfrastructureError([{
            "input": "host_input",
            "error": f"{type(error).__name__}: {error}",
        }]) from error
    if policy is None:
        refusals = [{
            "input": "host_input",
            "reason": "ValueError: host_promotion_policy_missing",
        }]
        write_validation_feedback(
            staging_dir,
            checked=[],
            refusals=refusals,
            refusal_history=_load_rejection_history(
                staging_dir / REJECTED_DIRECTORY / REJECTION_LEDGER
            ),
        )
        return [], refusals
    promoted: list[str] = []
    promoted_with_warnings: list[dict[str, Any]] = []
    refusals: list[dict[str, str]] = []
    infrastructure_failures: list[dict[str, str]] = []
    rejected_dir = staging_dir / REJECTED_DIRECTORY
    ledger_path = rejected_dir / REJECTION_LEDGER
    rejection_history = _load_rejection_history(ledger_path)
    quarantine_refusals, rejection_history, direct_failures = (
        _quarantine_unpromoted_inputs(
            staging_dir,
            input_dir,
            records=records,
            rejection_history=rejection_history,
        )
    )
    if direct_failures:
        raise StagingIntakeInfrastructureError(direct_failures)
    refusals.extend(quarantine_refusals)
    # Relay pointers and misplaced files are handled before the normal
    # candidate scan so that anything a relay pointer lands into
    # host_staging/ this pass is validated by the same pass, exactly like a
    # directly staged file. Neither writes to the executor's audit journal
    # (runtime.integrity's hash chain, passed in as `records`); both only
    # touch the staging-local rejection ledger every other refusal already
    # uses.
    relay_refusals, rejection_history = _process_relay_pointers(
        staging_dir,
        rejected_dir=rejected_dir,
        ledger_path=ledger_path,
        rejection_history=rejection_history,
    )
    refusals.extend(relay_refusals)
    misplaced_refusals, rejection_history = _process_misplaced_staging_files(
        staging_dir,
        rejected_dir=rejected_dir,
        ledger_path=ledger_path,
        rejection_history=rejection_history,
    )
    refusals.extend(misplaced_refusals)
    note_refusals, rejection_history = _process_run_notes(
        staging_dir,
        ledger_path=ledger_path,
        rejection_history=rejection_history,
    )
    refusals.extend(note_refusals)
    card_refusals, rejection_history = _process_decision_cards(
        staging_dir,
        ledger_path=ledger_path,
        rejection_history=rejection_history,
    )
    refusals.extend(card_refusals)
    paths = candidate_paths(staging_dir)
    seen_cycle_ids = _canonical_cycle_ids(input_dir)
    seen_target_names = {
        path.name for path in input_dir.glob("*.json")
    }
    for path in paths:
        original_path = path
        scratch = None
        patch_result: MaterializedSemanticPatch | None = None
        patch_error: SemanticPatchError | None = None
        expanding_patch = False
        digest: str | None = None
        value: Mapping[str, Any] | None = None
        try:
            # Everything up to a reason or a built candidate only reads the
            # candidate. An unexpected exception in it (a field of the wrong
            # type reaching a builder, round 5 L33) refuses this candidate
            # instead of aborting the run; it can never promote it.
            try:
                if path.name.endswith(
                    ".semantic-patch.json"
                ) or _semantic_file_is_patch_shaped(path):
                    scratch = tempfile.TemporaryDirectory(
                        prefix=".semantic-patch-",
                        dir=staging_dir,
                    )
                    expanding_patch = True
                    try:
                        path, patch_result = _expand_staged_patch(
                            path,
                            scratch_dir=Path(scratch.name),
                            rejected_dir=rejected_dir,
                            history=rejection_history,
                        )
                    except SemanticPatchError as error:
                        patch_error = error
                    expanding_patch = False
                digest = content_sha256(path)
                candidate_id = f"{path.name}@sha256:{digest}"
                value = _candidate_value(path)
                built = None
                semantic_targets: list[dict[str, str]] = []
                deferred_targets: list[dict[str, Any]] = []
                semantic = is_semantic_candidate(
                    value,
                    filename=path.name,
                )
                semantic_schema_missing = bool(
                    semantic
                    and value is not None
                    and value.get("semantic_input_schema_version") is None
                )
                # Strict-core split (operator decision 2026-10-14): a .semantic.json
                # source that only omitted the version, with no canonical
                # host_input_schema_version or canonical-only wrapper, can mean
                # only the single current semantic version. Default it and warn
                # (real refusal qzjdeliverable10, 2026-10-23); a wrong value, or a
                # canonical file renamed .semantic.json, still refuses below.
                semantic_schema_warnings: tuple[str, ...] = ()
                if (
                    semantic_schema_missing
                    and isinstance(value, dict)
                    and path.name.endswith(".semantic.json")
                    and "semantic_input_schema_version" not in value
                    and "host_input_schema_version" not in value
                    and not canonical_only_keys(value)
                ):
                    value = {
                        **value,
                        "semantic_input_schema_version": (
                            SEMANTIC_INPUT_SCHEMA_VERSION
                        ),
                    }
                    semantic_schema_missing = False
                    semantic_schema_warnings = (
                        f"{SEMANTIC_BEST_EFFORT_WARNING_PREFIX}:"
                        "semantic_input_schema_version_required|"
                        "/semantic_input_schema_version",
                    )
                format_reason = _semantic_format_reason(path)
                source_longest_line_chars = _semantic_longest_line(path)
                source_reformatted = bool(
                    semantic
                    and value is not None
                    and format_reason is not None
                )
                if patch_error is not None:
                    reason = (
                        f"ValueError: invalid_host_input:{path.name}:"
                        f"{patch_error}"
                    )
                    retry_codes = []
                elif semantic and value is None:
                    built = None
                    reason = _reason_for(
                        path,
                        input_dir=input_dir,
                        records=records,
                        seen_cycle_ids=seen_cycle_ids,
                    )
                    semantic_targets = _predecode_semantic_targets(
                        path,
                        reason,
                        input_dir=input_dir,
                        records=records,
                    )
                    retry_codes = []
                elif semantic and value is not None:
                    if semantic_schema_missing:
                        version_target = {
                            "code": "semantic_input_schema_version_required",
                            "json_pointer": "/semantic_input_schema_version",
                            "required_state": "semantic_builder_valid",
                        }
                        if "host_input_schema_version" not in value:
                            # The builder's version default is diagnostic only.
                            _, reason, semantic_targets = _semantic_reason(
                                path,
                                value,
                                input_dir=input_dir,
                                records=records,
                            )
                            reason = _with_additional_codes(
                                reason,
                                input_name=path.name,
                                codes=["semantic_input_schema_version_required"],
                            )
                            semantic_targets.insert(0, version_target)
                        else:
                            reason = (
                                f"ValueError: invalid_host_input:{path.name}:"
                                "semantic_input_schema_version_required"
                            )
                            semantic_targets = [version_target]
                        retry_codes = []
                    else:
                        value, focused_drops = _drop_focused_full_review_fields(
                            value,
                        )
                        built, reason, semantic_targets = _semantic_reason(
                            path,
                            value,
                            input_dir=input_dir,
                            records=records,
                            extra_warnings=(
                                *semantic_schema_warnings, *focused_drops,
                            ),
                        )
                    if built is not None:
                        if built.target_name in seen_target_names:
                            reason = (
                                "ValueError: staged_input_filename_collision:"
                                f"{built.target_name}"
                            )
                        cycle_id = str(
                            built.canonical.get("cycle_id", "")
                        ).strip()
                        if reason is None and cycle_id and (
                            cycle_id in seen_cycle_ids
                            or any(
                                record.get("record_id")
                                == f"cycle-receipt:{cycle_id}"
                                for record in records
                            )
                        ):
                            reason = (
                                "ValueError: staged_cycle_id_collision:"
                                f"{cycle_id}"
                            )
                    if not semantic_schema_missing:
                        retry_codes = _retry_preflight_codes_for_value(
                            value,
                            input_name=path.name,
                            history=rejection_history,
                            candidate_id=candidate_id,
                            canonical_value=(
                                built.canonical if built is not None else None
                            ),
                            builder_succeeded=built is not None,
                            current_semantic_targets=semantic_targets,
                            staging_dir=staging_dir,
                            input_dir=input_dir,
                            records=records,
                            deferred_targets=deferred_targets,
                        )
                else:
                    retry_codes = _retry_preflight_codes(
                        path,
                        rejection_history,
                        candidate_id=candidate_id,
                    )
                    reason = _reason_for(
                        path,
                        input_dir=input_dir,
                        records=records,
                        seen_cycle_ids=seen_cycle_ids,
                    )
                reason = _with_additional_codes(
                    reason,
                    input_name=path.name,
                    codes=retry_codes,
                )
            except (OSError, RejectedArchiveCollisionError):
                raise
            except Exception as error:  # noqa: BLE001 - refuse, never abort
                _report_candidate_crash(original_path.name, error)
                if digest is None:
                    digest = content_sha256(path)
                    candidate_id = f"{path.name}@sha256:{digest}"
                if value is None:
                    value = _candidate_value(path)
                if expanding_patch:
                    # An untrusted patch that crashed expansion is erased
                    # like every other invalid patch.
                    patch_error = SemanticPatchError(
                        "semantic_patch_invalid:staged_candidate_crash"
                    )
                built = None
                semantic_targets = []
                deferred_targets = []
                reason = _candidate_crash_reason(path.name, error, value)
            if reason is not None:
                recovered_cycle_id = (
                    extract_top_level_field(path, "cycle_id")
                    if value is None
                    else None
                )
                recovered_schedule_context = (
                    extract_top_level_field(path, "schedule_context")
                    if value is None
                    else None
                )
                targets = list(semantic_targets)
                try:
                    reason_targets = _correction_targets(reason, value)
                except Exception as error:  # noqa: BLE001 - hints only
                    _report_candidate_crash(
                        original_path.name, error, stage="correction_targets")
                    reason_targets = []
                for target in [
                    *deferred_targets,
                    *reason_targets,
                ]:
                    identity = (
                        target.get("json_pointer"),
                        target.get("required_state"),
                    )
                    if not any(
                        (
                            existing.get("json_pointer"),
                            existing.get("required_state"),
                        ) == identity
                        for existing in targets
                    ):
                        targets.append(target)
                privacy_erased = (
                    "capture_unredacted_credential" in reason
                    or PRIVATE_ACCOUNT_DATA_CODE in reason
                    or patch_error is not None
                )
                raw_withheld = not privacy_erased and (
                    _raw_shapes(path) or _raw_shapes(original_path))
                archived = None
                if privacy_erased:
                    path.unlink()
                    if path != original_path:
                        original_path.unlink()
                elif raw_withheld:
                    _withhold_private(path, original_path)
                    privacy_erased = True
                else:
                    archived = _archive_rejected(path, rejected_dir)
                patch_provenance = None
                if patch_result is not None and not privacy_erased:
                    patch_archive = _archive_rejected(
                        original_path, rejected_dir / "patches"
                    )
                    patch_provenance = {
                        "input": original_path.name,
                        "sha256": patch_result.patch_sha256,
                        "archive": (
                            f"rejected/patches/{patch_archive.name}"
                        ),
                        "base_candidate_id": (
                            patch_result.base_candidate_id
                        ),
                    }
                event = {
                    "candidate_id": candidate_id,
                    "input": path.name,
                    "cycle_id": (
                        str(value.get("cycle_id", "")).strip()
                        if value is not None
                        else (
                            str(recovered_cycle_id).strip()
                            if isinstance(recovered_cycle_id, str)
                            else ""
                        )
                    ),
                    "sha256": digest,
                    "archive": archived.name if archived else None,
                    "erased": privacy_erased,
                    "erasure_reason": (
                        "unredacted_credential"
                        if "capture_unredacted_credential" in reason
                        else "private_account_data"
                        if PRIVATE_ACCOUNT_DATA_CODE in reason
                        else RAW_SHAPES_ERASURE
                        if raw_withheld
                        else "invalid_patch_untrusted"
                        if privacy_erased else None
                    ),
                    "refused_at": datetime.now(timezone.utc).isoformat(),
                    "codes": _rejection_codes(reason),
                    "correction_targets": targets,
                    "schedule_context": (
                        dict(value["schedule_context"])
                        if value is not None
                        and isinstance(
                            value.get("schedule_context"),
                            Mapping,
                        )
                        else (
                            dict(recovered_schedule_context)
                            if isinstance(
                                recovered_schedule_context,
                                Mapping,
                            )
                            else None
                        )
                    ),
                }
                if (
                    value is not None
                    and "corrects_candidate_id" in value
                ):
                    event["corrects_candidate_id"] = value.get(
                        "corrects_candidate_id"
                    )
                if patch_provenance is not None:
                    event["patch_provenance"] = patch_provenance
                patch_base_id = (
                    value.get("base_candidate_id")
                    if patch_error is not None
                    and isinstance(value, Mapping)
                    and isinstance(value.get("base_candidate_id"), str)
                    and "capture_unredacted_credential" not in reason
                    else None
                )
                if patch_base_id is not None:
                    event["base_candidate_id"] = patch_base_id
                rejection_history = _append_rejection_event(
                    ledger_path,
                    event,
                )
                refusals.append({
                    "input": path.name,
                    "reason": reason,
                    "candidate_id": candidate_id,
                    "archive": archived.name if archived else None,
                    "erased": privacy_erased,
                    **({"erasure_reason": RAW_SHAPES_ERASURE}
                       if raw_withheld else {}),
                    "correction_targets": targets,
                    **(
                        {"patch_provenance": patch_provenance}
                        if patch_provenance is not None else {}
                    ),
                    **(
                        {"base_candidate_id": patch_base_id}
                        if patch_base_id is not None else {}
                    ),
                })
                continue
            if built is not None:
                patch_provenance = None
                if patch_result is not None:
                    patch_archive = _archive_rejected(
                        original_path, staging_dir / "accepted_patches"
                    )
                    patch_provenance = {
                        "input": original_path.name,
                        "sha256": patch_result.patch_sha256,
                        "archive": (
                            f"accepted_patches/{patch_archive.name}"
                        ),
                        "base_candidate_id": (
                            patch_result.base_candidate_id
                        ),
                    }
                target = _promote_semantic_candidate(
                    path,
                    built,
                    input_dir=input_dir,
                    source_digest=digest,
                    source_reformatted=source_reformatted,
                    source_longest_line_chars=source_longest_line_chars,
                    accepted_dir=(
                        staging_dir / "accepted_sources"
                        if patch_result is not None else None
                    ),
                    patch_provenance=patch_provenance,
                )
                promoted.append(target.name)
                if built.admission_warnings or built.admission_quarantine:
                    promoted_with_warnings.append({
                        "input": target.name,
                        "quality_warnings": list(built.admission_warnings),
                        "quarantined": [
                            dict(row)
                            for row in built.admission_quarantine
                        ],
                    })
                seen_target_names.add(target.name)
                cycle_id = str(
                    built.canonical.get("cycle_id", "")
                ).strip()
                if cycle_id:
                    seen_cycle_ids.add(cycle_id)
                continue
            target = input_dir / path.name
            marker = marker_path(input_dir, target.name)
            marker.parent.mkdir(parents=True, exist_ok=True)
            digest = content_sha256(path)
            marker.write_text(
                f"{target.name}@sha256:{digest}\n",
                encoding="utf-8",
            )
            target.parent.mkdir(parents=True, exist_ok=True)
            path.replace(target)
            promoted.append(target.name)
        except (OSError, RejectedArchiveCollisionError) as error:
            infrastructure_failures.append({
                "input": path.name,
                "error": f"{type(error).__name__}: {error}",
            })
        except Exception as error:  # noqa: BLE001 - later candidates still run
            # Raised after this candidate's outcome was decided, while it was
            # being archived or promoted: not a refusal, an intake failure.
            _report_candidate_crash(original_path.name, error, stage="apply")
            infrastructure_failures.append({
                "input": path.name,
                "error": f"{type(error).__name__} while applying the outcome",
            })
        finally:
            if scratch is not None:
                scratch.cleanup()

    direct_errors = verify_canonical_inputs(input_dir)
    refusals.extend({
        "input": (
            error.split(":", 1)[-1]
            if ":" in error
            else "host_input"
        ),
        "reason": f"ValueError: {error}",
    } for error in direct_errors)

    if paths or direct_errors or infrastructure_failures or refusals:
        feedback_path = write_validation_feedback(
            staging_dir,
            checked=[path.name for path in paths],
            refusals=refusals,
            refusal_history=rejection_history,
        )
        feedback = json.loads(feedback_path.read_text(encoding="utf-8"))
        feedback["staging_intake"] = {
            "promoted": promoted,
            "promoted_with_warnings": promoted_with_warnings,
            "rejected": [row["input"] for row in refusals],
            "infrastructure_failures": infrastructure_failures,
        }
        # Privacy (#416): no held quantity in the published file.
        feedback, _replaced = redact_published(feedback)
        feedback_path.write_text(
            json.dumps(feedback, indent=2, sort_keys=False) + "\n",
            encoding="utf-8",
        )
    elif refresh_feedback:
        ledger_history = rejection_history
        feedback_path = staging_dir / FEEDBACK_FILENAME
        active_candidate_ids: set[str] = set()
        if feedback_path.exists():
            try:
                existing = json.loads(feedback_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as error:
                raise ValueError(
                    f"validation_feedback_unreadable:{feedback_path}:"
                    f"{type(error).__name__}:{error}"
                ) from error
            if not isinstance(existing, Mapping):
                raise ValueError(
                    f"validation_feedback_root_must_be_object:{feedback_path}"
                )
            active_candidate_ids.update(
                str(row["candidate_id"])
                for row in existing.get("refused", [])
                if isinstance(row, Mapping) and row.get("candidate_id")
            )
            retry = existing.get("retry_contract")
            if isinstance(retry, Mapping) and retry.get("corrects_candidate_id"):
                active_candidate_ids.add(str(retry["corrects_candidate_id"]))
        # Only surfaced refusals need current repair guidance. Revalidating
        # every archive on idle passes exceeded intake's 120-second deadline.
        # Keep the full immutable history for lineage and recurrence counts.
        rejection_history = _refresh_semantic_rejection_history(
            staging_dir,
            input_dir,
            rejection_history,
            records=records,
            active_candidate_ids=active_candidate_ids,
        )
        refresh_validation_feedback(
            staging_dir,
            refusal_history=rejection_history,
            recurrence_history=ledger_history,
        )
    if infrastructure_failures:
        raise StagingIntakeInfrastructureError(infrastructure_failures)
    return promoted, refusals


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--staging-dir",
                        default=str(profile_root() / "host_staging"))
    parser.add_argument("--input-dir",
                        default=str(profile_root() / "host_input"))
    parser.add_argument("--verify-canonical", action="store_true")
    parser.add_argument(
        "--refresh-feedback",
        action="store_true",
        help=(
            "Refresh schema-derived staging feedback even when no candidate "
            "is pending."
        ),
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.verify_canonical:
        errors = verify_canonical_inputs(args.input_dir)
        for error in errors:
            print(error)
        return 1 if errors else 0

    try:
        promoted, refusals = process_staging(
            args.staging_dir,
            args.input_dir,
            records=load_journal_records(),
            refresh_feedback=args.refresh_feedback,
        )
    except StagingIntakeInfrastructureError as error:
        for failure in error.failures:
            print(
                f"{failure['input']}: INFRASTRUCTURE FAILURE "
                f"{failure['error']}",
                file=sys.stderr,
            )
        return 1
    for name in promoted:
        print(f"{name}: promoted")
    for refusal in refusals:
        print(f"{refusal['input']}: REFUSED {refusal['reason']}")
    print(f"promoted {len(promoted)}, refused {len(refusals)}")
    # Refused input was handled: exact bytes were archived and feedback was
    # published. Exit 1 remains reserved for unhandled process failures.
    return 2 if refusals else 0


if __name__ == "__main__":
    raise SystemExit(main())
