"""Run one host cycle from a committed input file.

The point of this module is to remove the human from the loop. The host has
IBKR access and can write to the repository but cannot execute anything; an
executor with the repository can execute but has no IBKR. Neither can close
the loop alone, so the host commits what it observed and decided, and this
runs the cycle against it and persists a real receipt.

The receipt is produced by ProductionHostExecutor, not reconstructed. That is
the whole distinction: the previous cycle's reasoning existed only in a chat
transcript and had to be persisted as findings, because nothing had actually
executed stages. Here something does.

What this deliberately does NOT do is decide anything. Every judgement in the
input -- what to research, what it means, what to do -- came from the host.
This supplies handlers that return the host's own observations and let the
gates rule on them.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
import traceback
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from .audit_store import AuditJournal
from .accepted_inputs import canonical_input_sha256, input_fingerprint
from .account_data_cutover import private_account_data_errors
from .buy_to_open_cutover import buy_to_open_errors
from .cycle_finalization import (
    finalization_record_id,
    persist_cycle_finalization,
)
from .cycle_receipt import ALLOWED_DECISIONS, ALLOWED_EXECUTOR_ORIGINS
from .decision_repetition import (
    decision_repetition_feedback,
    decision_repetition_receipt_context,
    experiment_contract_errors,
    validate_decision_repetition_review,
)
from .instruction_delete_evidence_cutover import (
    explicit_deletion_evidence, instruction_delete_evidence_applies,
)
from .decision_change_conditions import (
    validate_decision_change_conditions,
)
from .effectiveness import build_ex_ante_snapshot, verify_snapshot_integrity
from .evaluation_records import (
    evaluation_record_ids,
    evaluation_summary,
    persist_evaluation_outcomes,
    persist_evaluation_record,
)
from .evidence_coverage import validate_evidence_coverage
from .forecasts import (
    backfill_forecast_registrations,
    forecast_assessment_record_ids,
    forecast_assessment_summary,
    forecast_ledger_summary,
    persist_forecast_assessment,
    persist_forecast_registrations,
    validate_forecast_assessment,
    validate_forecast_registrations,
)
from .forecast_outcomes import (
    backfill_forecast_outcomes,
    forecast_invalidation_warnings,
    forecast_outcome_summary,
    persist_forecast_outcomes,
    recover_stable_ref_outcomes,
    validate_forecast_outcomes,
)
from .host_feedback import (
    FEEDBACK_FILENAME,
    admission_feedback,
    refusal_correction_join,
    write_feedback,
)
from .integrity import load_journal_records
from .instruction_reconciliation import (
    backfill_instruction_reconciliations,
    instruction_reconciliation_summary,
    persist_instruction_reconciliations,
    validate_instruction_reconciliations,
)
from .instruction_binding_cutover import lifecycle_binding_errors
from .instruction_fill_allocation_cutover import (
    allocation_metadata, fill_allocation_applies, fill_allocation_decisions,
    fill_allocation_errors,
)
from .instruction_evidence_cutover import (
    instruction_evidence_cutover_applies,
    no_change_lifecycle_row,
    recreate_create_indexes,
    zero_limit_allowed,
)
from .instruction_expiry import (
    instruction_expiry_record_ids,
    instruction_expiry_summary,
    persist_instruction_expiry_decisions,
    validate_instruction_expiry_decisions,
)
from .output_review import feedback_section as output_review_feedback
from .put_cash_coverage_cutover import put_cash_coverage_errors
from .roll_verdict_gate import roll_verdict_errors
from .thesis_required_sale import sale_without_thesis_errors
from .call_coverage import (
    call_coverage_cutover_applies, call_coverage_summary,
    call_coverage_warnings, private_state_dir,
)
from .input_artifacts import (
    input_document_from_value,
    load_input_data,
    load_input_document,
    normalize_input_for_identity,
)
from .learning_dispositions import (
    LEARNING_DISPOSITION_SCHEMA_VERSIONS,
    LEARNING_STAGES,
    learning_disposition_shape_errors,
    learning_disposition_summary,
    persist_learning_dispositions,
    validate_learning_dispositions,
)
from .learning_dispositions_cutover import (
    implied_learning_stages,
    learning_dispositions_template_sparse,
)
from .schema_versions import (
    CANONICAL_STAGED_INPUT_VERSIONS,
    CAPTURE_HOST_INPUT_VERSIONS,
    CURRENT_FULL_CYCLE_SCHEMA_VERSION,
    SUPPORTED_FULL_CYCLE_VERSIONS,
    SUPPORTED_HOST_INPUT_VERSIONS,
)
from .host_work import is_host_work, research_delivery, validate_host_work
from .candidate_registry import (
    candidate_registry_summary,
    validate_rediscovery_candidates,
)
from .admission_policy import (
    admit_with_quarantine,
    normalize_opportunity_research_state_shape,
    quarantine_quality_errors,
)
from .market_scout import market_scout_summary, validate_market_scout
from .market_scout_cutover import market_scout_template_retired
from .orchestrator import AgentJob
from .book_events import settled_events as settled_events_of
from .opportunity_ledger import (
    backfill_opportunity_events,
    opportunity_ledger_summary,
    persist_opportunity_updates,
    validate_opportunity_updates,
    with_broker_settled,
)
from .research_value import (
    backfill_adversarial_disputes,
    persist_adversarial_disputes,
    research_value_census,
    validate_adversarial_disputes,
)
from .research_inbox import (
    research_inbox_summary,
    research_inbox_all_records_by_worker,
)
from .worker_health_incidents import (
    get_active_incidents,
    get_known_incident_ids,
    replay_worker_incidents_from_records,
    apply_stale_detection_latest_only,
)
from .refusal_audit import retry_lineage_errors, sync_rejection_ledger
from .semantic_candidate import (
    canonical_only_keys,
    host_preflight,
    is_semantic_candidate,
)
from .research_allocation import validate_research_allocation
from .reopen_link_cutover import reopen_links_published
from .research_agenda_cutover import (
    RESEARCH_BINDING_ANCHOR_STAGES,
    research_agenda_optional,
    research_agenda_template_retired,
)
from .compact_stage_status import (
    NOT_PROVIDED,
    compact_stage_output_accepted,
    compact_stage_output_errors,
    compact_stage_template_enabled,
)
from .semantic_best_effort import (
    build_semantic_candidate_best_effort,
    staging_admission_carry,
    with_staging_admission,
)
from .self_improvement import (
    MUTATION_PROPOSAL_FIELDS,
    mutation_proposal_from_mapping,
    mutation_proposal_reference,
    mutation_proposal_summary,
    persist_mutation_proposal,
    validate_mutation_proposal_envelope,
)
from .tool_provenance import (
    build_tool_provenance_index,
    latest_tool_provenance,
    persisted_tool_provenance_errors,
    provenance_required,
    validate_tool_call_id_consistency,
    validate_tool_call_provenance,
)
from .tool_artifacts import (
    build_artifact_specs,
    iter_tool_calls,
    materialize_artifacts,
    profile_root_for_journal,
)
from .tool_probation import (
    persist_tool_probations,
    probation_record_ids,
    tool_probation_summary,
    validate_tool_probations,
)
from .worker_research_dispositions import (
    compute_worker_lead_test_status,
    persist_worker_leads_used,
    persist_worker_research_dispositions,
    validate_worker_leads_used,
    validate_worker_research_dispositions,
    worker_ceremony_template_retired,
    worker_leads_used_record_ids,
    worker_research_adoption_summary,
    worker_research_disposition_record_ids,
)
from .worker_projection import persist_worker_projection
from .production_host import ProductionHostExecutor, _STAGE_STATUSES
from .profile_paths import code_root, profile_root
from .timestamps import effective_as_of, parse_iso_timestamp

# The journal follows the operator, not the working directory. Resolving
# it from cwd let a CLI run from the wrong directory write a second
# journal beside whatever happened to be there.
# None resolves per call to the attached profile's audit/, so a profile set
# after import (an executor, a test) is the one written. Tests may patch it.
JOURNAL_DIR: Path | None = None


def _journal_dir() -> Path:
    return JOURNAL_DIR if JOURNAL_DIR is not None else profile_root() / "audit"
PROCESSED_MARKER = "cycle_id"
FULL_HOST_INPUT_SCHEMA_VERSION = CURRENT_FULL_CYCLE_SCHEMA_VERSION
MAX_STAGED_FUTURE_SKEW = timedelta(minutes=15)
GOAL_OBSERVATION_MODES = frozenset({"create", "progress", "close"})
LEGACY_UNTYPED_GOAL_INPUT_FINGERPRINTS = frozenset({
    "74c9e9974fa2248e",
})
ADVISORY_EVIDENCE_PROBLEMS = frozenset({
    "capture_missing",
    "provenance_v4_fields",
    "web_sources_not_list",
})
ADVISORY_WEB_SOURCE_PROBLEM = re.compile(
    r"web_source_\d+_(?:fields|reconstruction_status)$"
)
FULL_CYCLE_CORE_STAGES = frozenset({
    "portfolio",
    "market_scout",
    "research_director",
    "memory_retrieval",
    "evidence_arbitration",
    "portfolio_fit",
    "counterfactual",
    "adversarial",
    "governance_review",
    "decision",
    "learning_audit",
    "meta_research",
    "self_improvement",
})


def schema_version(data: Mapping[str, Any]) -> int | None:
    """Return the declared host-input schema version when it is integral."""
    value = data.get("host_input_schema_version")
    if value is None or isinstance(value, bool):
        return None
    try:
        version = int(value)
    except (TypeError, ValueError):
        return None
    return version


def is_full_cycle(data: Mapping[str, Any]) -> bool:
    """Whether the input uses any supported full-cycle schema."""
    return schema_version(data) in SUPPORTED_FULL_CYCLE_VERSIONS


def required_finalization_record_types(
    data: Mapping[str, Any],
    receipt: Mapping[str, Any],
    records: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, str]:
    """Closed set of post-receipt records required for this input."""
    cycle_id = str(receipt["cycle_id"])
    required: dict[str, str] = {}
    if receipt.get(
        "host_input_schema_version"
    ) in LEARNING_DISPOSITION_SCHEMA_VERSIONS:
        required.update({
            f"learning-disposition:{cycle_id}:{stage_id}":
                "learning_disposition"
            for stage_id in LEARNING_STAGES
        })
    as_of = effective_snapshot(data).get("as_of")
    if (
        receipt.get("evidence_completeness") != "partial"
        and (is_full_cycle(data) or is_host_work(data))
        and (
            data.get("host_input_schema_version") in CAPTURE_HOST_INPUT_VERSIONS
            or provenance_required(as_of)
        )
    ):
        required[f"tool-provenance:{cycle_id}"] = "tool_provenance"
    self_improvement = receipt.get("self_improvement")
    proposal = (
        self_improvement.get("proposal")
        if isinstance(self_improvement, Mapping)
        else None
    )
    if isinstance(proposal, Mapping):
        record_id = str(proposal.get("record_id", "")).strip()
        if record_id:
            required[record_id] = "mutation_proposal"
    required.update(probation_record_ids(data, cycle_id=cycle_id))
    if receipt.get("host_input_schema_version") == 4:
        required.update(worker_research_disposition_record_ids(
            data,
            cycle_id=cycle_id,
            records=records,
        ))
    required.update(worker_leads_used_record_ids(data, cycle_id=cycle_id))
    required.update(instruction_expiry_record_ids(
        data,
        cycle_id=cycle_id,
    ))
    required.update(forecast_assessment_record_ids(
        data,
        cycle_id=cycle_id,
    ))
    required.update(evaluation_record_ids(data, receipt))
    return required


def verify_learning_disposition_shape(
    data: Mapping[str, Any],
    journal: AuditJournal,
    receipt: Mapping[str, Any],
) -> None:
    """Protocol v2 slice 5: before the manifest hashes them, the persisted
    learning records must match the input's sparse-v1 marker exactly."""
    if not implied_learning_stages(data):
        return
    errors = learning_disposition_shape_errors(
        data, journal.read(), cycle_id=str(receipt.get("cycle_id", "")),
    )
    if errors:
        raise ValueError(
            "cycle_finalization_learning_shape_invalid:" + ",".join(errors)
        )


def _advisory_evidence_error(error: str) -> bool:
    parts = error.split(":")
    if len(parts) >= 4 and parts[0] == "evidence_call_invalid":
        if parts[2] != "provenance":
            return False
        problem = ":".join(parts[3:])
        return (
            problem in ADVISORY_EVIDENCE_PROBLEMS
            or ADVISORY_WEB_SOURCE_PROBLEM.fullmatch(problem) is not None
        )
    if (
        len(parts) >= 4
        and parts[0] == "tool_provenance_invalid"
    ):
        problem = ":".join(parts[3:])
        return ADVISORY_WEB_SOURCE_PROBLEM.fullmatch(problem) is not None
    if (
        len(parts) >= 3
        and parts[0] == "market_scout_tool_provenance_invalid"
    ):
        problem = ":".join(parts[2:])
        return ADVISORY_WEB_SOURCE_PROBLEM.fullmatch(problem) is not None
    return False


def partial_cycle_guard_errors(
    data: Mapping[str, Any],
) -> list[str]:
    errors = []
    if data.get("forecast_outcomes"):
        errors.append("partial_cycle_forecast_outcome_forbidden")
    if data.get("tool_probations"):
        errors.append("partial_cycle_tool_probation_forbidden")
    for index, row in enumerate(
        data.get("order_instruction_activity") or ()
    ):
        if (
            isinstance(row, Mapping)
            and str(row.get("operation", "")).strip().lower()
            in {"create", "delete"}
        ):
            errors.append(
                "partial_cycle_instruction_mutation_forbidden:"
                f"{index}"
            )
    no_change_droppable = instruction_evidence_cutover_applies(data)
    for index, row in enumerate(
        data.get("instruction_lifecycle_updates") or ()
    ):
        if not isinstance(row, Mapping):
            continue
        # instruction_evidence_cutover (L12): a no-change row records
        # nothing; admission drops it, so it cannot make a partial cycle
        # mutate lifecycle state.
        if no_change_droppable and no_change_lifecycle_row(row, data):
            continue
        if str(row.get("to_state", "")).strip().lower() in {
            "approved",
            "submitted",
            "executed",
            "deleted",
            "instruction_created",
        }:
            errors.append(
                "partial_cycle_instruction_lifecycle_forbidden:"
                f"{index}"
            )
    for index, row in enumerate(
        data.get("instruction_expiry_decisions") or ()
    ):
        if (
            isinstance(row, Mapping)
            and row.get("decision") in {"delete", "recreate"}
        ):
            errors.append(
                "partial_cycle_instruction_expiry_mutation_forbidden:"
                f"{index}"
            )
    return errors


def partition_validation_errors(
    data: Mapping[str, Any],
    errors: Sequence[str],
) -> tuple[list[str], list[str]]:
    advisory = sorted({
        error for error in errors
        if _advisory_evidence_error(error)
    })
    blocking = sorted({
        error for error in errors
        if error not in advisory
    })
    if advisory:
        blocking.extend(partial_cycle_guard_errors(data))
    return sorted(set(blocking)), advisory


def _memory_version_record_id(
    prefix: str,
    cycle_id: str,
    memory_id: str,
) -> str:
    identity = json.dumps(
        [cycle_id, memory_id],
        ensure_ascii=True,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:20]
    return f"{prefix}:{digest}"


def _research_memory_payload(
    item: Mapping[str, Any],
    distillation: Mapping[str, Any],
    evaluation: Mapping[str, Any],
) -> dict[str, Any]:
    payload = dict(item)
    payload.update({
        "distillation_id": str(distillation.get("distillation_id", "")),
        "brain_version": (
            item.get("brain_version")
            or distillation.get("brain_version")
        ),
        "research_admitted": (
            evaluation.get(
                "research_admitted",
                evaluation.get("admitted"),
            ) is True),
        "distillation_admitted": evaluation.get("admitted") is True,
    })
    return payload


def _without_record_descendants(
    records: Sequence[Mapping[str, Any]],
    root_id: str,
) -> list[Mapping[str, Any]]:
    """Remove one prior partial write and everything causally below it."""
    removed = {root_id}
    changed = True
    while changed:
        changed = False
        for record in records:
            record_id = str(record.get("record_id", ""))
            if not record_id or record_id in removed:
                continue
            if removed.intersection(
                str(value) for value in record.get("caused_by") or ()
            ):
                removed.add(record_id)
                changed = True
    return [
        record for record in records
        if str(record.get("record_id", "")) not in removed
    ]


COGNITIVE_OUTPUT_FIELDS = frozenset({
    "observations", "evidence_status", "blockers", "confidence",
    "next_actions",
})
COGNITIVE_EVIDENCE_STATUSES = frozenset({
    "verified", "cross_checked", "partial", "unknown", "not_applicable",
})
ORDER_INSTRUCTION_OPERATIONS = frozenset({"get", "create", "delete"})
ORDER_INSTRUCTION_ID_KEYS = (
    "id", "instruction_id", "order_instruction_id", "order_id", "orderId",
)


def load_input(path: Path) -> dict[str, Any]:
    return load_input_data(path)


def effective_snapshot(data: Mapping[str, Any]) -> dict[str, Any]:
    """The snapshot the handlers will actually consume.

    Validation used to read top-level source/as_of/order_submission_used
    while the handlers read the NESTED snapshot, so an input whose top level
    said "ibkr" and whose snapshot said "guesswork", carried an invalid
    timestamp and declared order_submission_used=True was accepted and
    executed. The live-order denial was bypassed by disagreeing with itself.

    One object now, built once, validated and executed. A nested value WINS
    over the top level, because that is what the handler would have used and
    validating anything else validates a different input.
    """
    snapshot = dict(data.get("snapshot") or {})
    for field in ("source", "as_of", "order_submission_used"):
        if field not in snapshot and field in data:
            snapshot[field] = data[field]
    return snapshot


def effective_order_instructions(
    data: Mapping[str, Any],
    snapshot: Mapping[str, Any] | None = None,
) -> Any:
    """Return the authoritative post-operation IBKR instruction state."""
    snapshot = snapshot if snapshot is not None else effective_snapshot(data)
    instructions = data.get("order_instructions")
    if instructions is None:
        instructions = snapshot.get("order_instructions")
    if instructions is None:
        instructions = snapshot.get("saved_order_instructions")
    return instructions


def order_instruction_ids(instructions: Any) -> set[str]:
    """Extract connector instruction ids without assuming one field spelling."""
    if not isinstance(instructions, list):
        return set()
    ids = set()
    for instruction in instructions:
        if not isinstance(instruction, Mapping):
            continue
        for key in ORDER_INSTRUCTION_ID_KEYS:
            value = instruction.get(key)
            if value is not None and str(value).strip():
                ids.add(str(value))
                break
    return ids


def current_goal_cause_ids(data: Mapping[str, Any]) -> set[str]:
    """IDs this cycle actually supplied and a new goal may cite."""
    causes = {
        str(value)
        for value in (
            data.get("decision", {}).get("rests_on", ())
            if isinstance(data.get("decision"), Mapping)
            else ()
        )
        if str(value).strip()
    }
    for finding in data.get("findings") or ():
        if isinstance(finding, Mapping) and str(
                finding.get("id", "")).strip():
            causes.add(str(finding["id"]))
    for stage in data.get("cognitive_stages") or ():
        if not isinstance(stage, Mapping):
            continue
        stage_id = str(stage.get("stage_id", "")).strip()
        if stage_id:
            causes.add(stage_id)
    return causes


def validate_goal_observations(
    data: Mapping[str, Any],
    records: Sequence[Mapping[str, Any]],
) -> list[str]:
    """Refuse invalid goal creation, progress, or closure before execution."""
    from .governance import (
        created_goal_states,
        goal_invalidation_declined,
        latest_goal_states,
        validate_goal_close,
        validate_goal_creation,
        validate_goal_progress,
    )

    from .self_set_goals import (
        mac_graded_update_problems,
        self_set_goals_apply,
        validate_self_set_creates,
    )

    requests = data.get("goal_observations")
    if not isinstance(requests, list):
        return []
    create_rows = [
        (index, row)
        for index, row in enumerate(requests)
        if isinstance(row, Mapping) and row.get("mode") == "create"
    ]
    errors = []
    cycle_as_of = str(effective_snapshot(data).get("as_of", ""))
    # runtime/self_set_goals.py: after its cutover up to three allowlisted,
    # Mac-graded goals may be open and one cycle may create several.
    self_set = self_set_goals_apply(cycle_as_of)
    if len(create_rows) > 1 and not self_set:
        errors.append("goal_creation_invalid:multiple_creates")
    latest_goals = latest_goal_states(records)
    created_goals = created_goal_states(records)
    open_goals = {
        goal_id: payload
        for goal_id, payload in latest_goals.items()
        if payload.get("status") == "open"
    }
    allowed_causes = current_goal_cause_ids(data)
    if self_set:
        errors.extend(validate_self_set_creates(
            create_rows,
            cycle_as_of=cycle_as_of,
            allowed_causes=sorted(allowed_causes),
            latest_goals=latest_goals,
        ))
    for index, row in ([] if self_set else create_rows):
        problems = validate_goal_creation(
            row,
            cycle_as_of=cycle_as_of,
            allowed_causes=sorted(allowed_causes),
        )
        goal = row.get("goal")
        goal = goal if isinstance(goal, Mapping) else {}
        goal_id = str(goal.get("goal_id", "")).strip()
        if open_goals:
            problems.append("open_goal_exists")
        if goal_id and goal_id in latest_goals:
            problems.append("goal_id_conflict")
        statement = str(goal.get("statement", "")).strip().casefold()
        metric = str(goal.get("success_metric", "")).strip().casefold()
        for payload in open_goals.values():
            existing = payload.get("goal")
            if not isinstance(existing, Mapping):
                continue
            if statement and statement == str(
                    existing.get("statement", "")).strip().casefold():
                problems.append("duplicate_open_statement")
            if metric and metric == str(
                    existing.get("success_metric", "")).strip().casefold():
                problems.append("duplicate_open_metric")
        errors.extend(
            f"goal_creation_invalid:{index}:{problem}"
            for problem in sorted(set(problems))
        )
    progress_rows = [
        (index, row)
        for index, row in enumerate(requests)
        if isinstance(row, Mapping) and row.get("mode") == "progress"
    ]
    progress_goal_ids = [
        str(row.get("goal_id", "")).strip()
        for _, row in progress_rows
        if str(row.get("goal_id", "")).strip()
    ]
    for goal_id in sorted(set(progress_goal_ids)):
        if progress_goal_ids.count(goal_id) > 1:
            errors.append(
                f"goal_progress_invalid:multiple_progress:{goal_id}")
    for index, row in progress_rows:
        goal_id = str(row.get("goal_id", "")).strip()
        problems = validate_goal_progress(
            row,
            cycle_as_of=cycle_as_of,
            allowed_causes=sorted(allowed_causes),
            open_goal=open_goals.get(goal_id),
        )
        if self_set:
            problems += mac_graded_update_problems(created_goals.get(goal_id))
        errors.extend(
            f"goal_progress_invalid:{index}:{problem}"
            for problem in sorted(set(problems))
        )
    close_rows = [
        (index, row)
        for index, row in enumerate(requests)
        if isinstance(row, Mapping) and row.get("mode") == "close"
    ]
    close_goal_ids = [
        str(row.get("goal_id", "")).strip()
        for _, row in close_rows
        if str(row.get("goal_id", "")).strip()
    ]
    for goal_id in sorted(set(close_goal_ids)):
        if close_goal_ids.count(goal_id) > 1:
            errors.append(
                f"goal_close_invalid:multiple_closes:{goal_id}")
        if goal_id in progress_goal_ids:
            errors.append(
                f"goal_close_invalid:multiple_updates:{goal_id}")
    for index, row in close_rows:
        goal_id = str(row.get("goal_id", "")).strip()
        problems = validate_goal_close(
            row,
            cycle_as_of=cycle_as_of,
            allowed_causes=sorted(allowed_causes),
            open_goal=open_goals.get(goal_id),
            created_goal=created_goals.get(goal_id),
        )
        if self_set:
            problems += mac_graded_update_problems(created_goals.get(goal_id))
        errors.extend(
            f"goal_close_invalid:{index}:{problem}"
            for problem in sorted(set(problems))
        )
        creation = created_goals.get(goal_id) or {}
        created_goal = creation.get("goal")
        # N10: a valid close that invalidates at or after the deadline is
        # persisted as missed, not dropped; this only warns the host.
        if not problems and isinstance(created_goal, Mapping) and (
            goal_invalidation_declined(
                created_goal, row, cycle_as_of=cycle_as_of)
        ):
            errors.append(
                f"goal_invalidation_after_deadline:{index}:{goal_id}")
    full_cycle = is_full_cycle(data)
    legacy_untyped = (
        input_fingerprint(data) in LEGACY_UNTYPED_GOAL_INPUT_FINGERPRINTS
    )
    for index, row in enumerate(requests):
        if not isinstance(row, Mapping):
            errors.append(f"goal_mode_invalid:{index}:not_an_object")
            continue
        mode = row.get("mode")
        if full_cycle:
            if mode is None and legacy_untyped:
                continue
            if not isinstance(mode, str) or not mode.strip():
                errors.append(f"goal_mode_invalid:{index}:missing")
            elif mode == "grade":
                errors.append(f"goal_mode_invalid:{index}:legacy_grade")
            elif mode not in GOAL_OBSERVATION_MODES:
                errors.append(f"goal_mode_invalid:{index}:unknown")
        elif mode not in {
            None, "grade", *GOAL_OBSERVATION_MODES,
        }:
            errors.append(f"goal_close_invalid:{index}:mode_unknown")
    return errors


def _strict_json_equal(left: Any, right: Any) -> bool:
    return json.dumps(
        left, sort_keys=True, separators=(",", ":"),
    ) == json.dumps(
        right, sort_keys=True, separators=(",", ":"),
    )


def _timezone_value(value: Any) -> datetime | None:
    parsed = parse_iso_timestamp(value)
    if parsed is None:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed


def _known_recovery_is_armed(
    input_dir: Path,
    source_name: str,
    source_sha256: str,
) -> bool:
    from .host_publication import load_policy

    policy = load_policy(input_dir)
    if policy is None:
        return False
    recovery_sources = (
        policy.get("required_recovery_sources", ())
    )
    return isinstance(recovery_sources, list) and any(
        isinstance(source, Mapping)
        and source.get("file") == source_name
        and source.get("sha256") == source_sha256
        for source in recovery_sources
    )


def validate_known_instruction_recovery(
    data: Mapping[str, Any],
    *,
    records: Sequence[Mapping[str, Any]],
    input_dir: Path,
) -> list[str]:
    """Require genuine r27 lineage until the staged-instruction proof lands."""
    from .delivery_acceptance import acceptance_status, live_proofs

    if live_proofs(records)["staged_order_instruction"]:
        return []
    contract = acceptance_status(records)["contracts"][
        "staged_order_instruction"
    ]["known_recovery_source"]
    instruction_id = str(contract["instruction_id"])
    source_name = Path(str(contract["source_file"])).name
    if not _known_recovery_is_armed(
        input_dir,
        source_name,
        str(contract["source_sha256"]),
    ):
        return []

    source_path = input_dir / source_name
    if not source_path.exists():
        return [f"known_instruction_recovery_source_missing:{source_name}"]
    try:
        source_bytes = source_path.read_bytes()
        source = json.loads(source_bytes.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return [f"known_instruction_recovery_source_invalid:{source_name}"]
    if hashlib.sha256(source_bytes).hexdigest() != contract["source_sha256"]:
        return [f"known_instruction_recovery_source_hash_mismatch:{source_name}"]
    if not isinstance(source, Mapping):
        return [f"known_instruction_recovery_source_invalid:{source_name}"]

    recovery = data.get("staged_order_instruction_recovery")
    if not isinstance(recovery, Mapping):
        return [f"known_instruction_recovery_required:{instruction_id}"]
    errors = []
    if not is_full_cycle(data):
        errors.append("known_instruction_recovery_requires_schema_version")
    if recovery.get("source_cycle_id") != contract["source_cycle_id"]:
        errors.append(
            f"known_instruction_recovery_source_cycle_mismatch:{instruction_id}")
    if recovery.get("source_sha256") != contract["source_sha256"]:
        errors.append(
            f"known_instruction_recovery_source_hash_required:{instruction_id}")

    source_decision = source.get("decision")
    source_decision = (
        source_decision if isinstance(source_decision, Mapping) else {}
    )
    if recovery.get("source_decision_status") != source_decision.get("status"):
        errors.append(
            f"known_instruction_recovery_decision_status_mismatch:"
            f"{instruction_id}")

    source_activity = source.get("order_instruction_activity")
    source_create = (
        source_activity[0]
        if isinstance(source_activity, list)
        and source_activity
        and isinstance(source_activity[0], Mapping)
        else None
    )
    create_activity = recovery.get("create_activity")
    if not isinstance(create_activity, Mapping):
        errors.append(
            f"known_instruction_recovery_create_missing:{instruction_id}")
    elif source_create is None or not _strict_json_equal(
            create_activity, source_create):
        errors.append(
            f"known_instruction_recovery_create_mismatch:{instruction_id}")

    fresh_get = recovery.get("fresh_get")
    current_as_of = _timezone_value(effective_snapshot(data).get("as_of"))
    if not isinstance(fresh_get, Mapping):
        errors.append(
            f"known_instruction_recovery_fresh_get_required:{instruction_id}")
        fresh_result = None
    else:
        fresh_result = fresh_get.get("result")
        if str(fresh_get.get("operation", "")).lower() != "get":
            errors.append(
                f"known_instruction_recovery_fresh_get_operation:"
                f"{instruction_id}")
        if not str(fresh_get.get("tool", "")).strip():
            errors.append(
                f"known_instruction_recovery_fresh_get_tool:{instruction_id}")
        observed_at = _timezone_value(fresh_get.get("observed_at"))
        if observed_at is None or current_as_of is None:
            errors.append(
                f"known_instruction_recovery_fresh_get_time_invalid:"
                f"{instruction_id}")
        elif observed_at != current_as_of:
            errors.append(
                f"known_instruction_recovery_fresh_get_not_current_cycle:"
                f"{instruction_id}")

    instructions = effective_order_instructions(data)
    fresh_instructions = (
        fresh_result.get("order_instructions")
        if isinstance(fresh_result, Mapping)
        else None
    )
    if not isinstance(fresh_instructions, list) or not _strict_json_equal(
            fresh_instructions, instructions):
        errors.append(
            f"known_instruction_recovery_get_state_mismatch:{instruction_id}")

    status = str(recovery.get("status", "")).lower()
    if status not in {"present", "absent"}:
        errors.append(
            f"known_instruction_recovery_status_invalid:{instruction_id}")
    present_ids = order_instruction_ids(instructions)
    fresh_ids = order_instruction_ids(fresh_instructions)
    if status == "present":
        if instruction_id not in present_ids or instruction_id not in fresh_ids:
            errors.append(
                f"known_instruction_recovery_present_id_missing:"
                f"{instruction_id}")
        instruction = recovery.get("instruction")
        if not isinstance(instruction, Mapping):
            errors.append(
                f"known_instruction_recovery_instruction_required:"
                f"{instruction_id}")
        else:
            for field in (
                "action",
                "quantity",
                "order_type",
                "time_in_force",
                "rationale_one_line",
                "review_condition",
                "rollback_condition",
            ):
                field_value = instruction.get(field)
                if field_value is None or (
                    isinstance(field_value, str) and not field_value.strip()
                ):
                    errors.append(
                        f"known_instruction_recovery_instruction_field:"
                        f"{field}")
            if not any(
                str(instruction.get(field, "")).strip()
                for field in (
                    "symbol", "contract_description", "contract_id_ex",
                )
            ):
                errors.append(
                    "known_instruction_recovery_instruction_identity")
            source_instruction = source_decision.get("instruction")
            source_instruction = (
                source_instruction
                if isinstance(source_instruction, Mapping)
                else {}
            )
            for field in ("action", "quantity", "order_type", "limit_price"):
                if field in source_instruction and not _strict_json_equal(
                        instruction.get(field), source_instruction[field]):
                    errors.append(
                        f"known_instruction_recovery_instruction_mismatch:"
                        f"{field}")
            source_request = (
                source_create.get("request")
                if isinstance(source_create, Mapping)
                and isinstance(source_create.get("request"), Mapping)
                else {}
            )
            if instruction.get("time_in_force") != source_request.get(
                    "time_in_force"):
                errors.append(
                    "known_instruction_recovery_instruction_mismatch:"
                    "time_in_force")
            if instruction.get("contract_id_ex") != source_request.get(
                    "contract_id_ex"):
                errors.append(
                    "known_instruction_recovery_instruction_mismatch:"
                    "contract_id_ex")
    elif status == "absent" and (
        instruction_id in present_ids or instruction_id in fresh_ids
    ):
        errors.append(
            f"known_instruction_recovery_absent_id_present:{instruction_id}")
    return errors


def validate_input(
    data: Mapping[str, Any],
    name: str,
    *,
    records: Sequence[Mapping[str, Any]] | None = None,
    input_dir: Path | None = None,
    require_full_schema: bool = False,
    enforce_runtime_time_bounds: bool = False,
    validation_now: datetime | None = None,
) -> list[str]:
    """Refuse an input that cannot support a receipt.

    These are the same requirements the handler factories enforce, checked
    before anything is appended so a bad input fails loudly instead of
    half-writing a cycle into an append-only journal.
    """
    errors: list[str] = []
    snapshot = effective_snapshot(data)
    if input_dir is not None:
        from .schedule_ledger import (
            load_schedule_contract,
            validate_schedule_context,
        )

        profile_root = input_dir.resolve().parent
        try:
            schedule_contract = load_schedule_contract(profile_root)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            errors.append(f"schedule_contract_invalid:{exc}")
        else:
            errors.extend(
                validate_schedule_context(
                    data.get("schedule_context"),
                    contract=schedule_contract,
                    candidate_as_of=snapshot.get("as_of"),
                    candidate_cycle_id=data.get("cycle_id"),
                )
            )
    if not isinstance(data.get("snapshot"), Mapping):
        errors.append("missing_snapshot")
    # Disagreement between the two levels is itself a defect: one of them is
    # wrong and nothing here can tell which.
    for field in ("source", "as_of", "order_submission_used"):
        if field in data and field in (data.get("snapshot") or {}):
            if data[field] != data["snapshot"][field]:
                errors.append(f"contradictory_{field}")
    if str(snapshot.get("source", "")).lower() != "ibkr":
        errors.append("source_must_be_ibkr")
    as_of = str(snapshot.get("as_of", "") or "").strip()
    if not as_of:
        errors.append("missing_as_of")
    else:
        parsed = parse_iso_timestamp(as_of)
        if parsed is None:
            errors.append(f"unparseable_as_of:{as_of}")
        else:
            if parsed.tzinfo is None or parsed.utcoffset() is None:
                errors.append(f"as_of_without_timezone:{as_of}")
            elif (
                require_full_schema or enforce_runtime_time_bounds
            ) and parsed > (
                validation_now or datetime.now(timezone.utc)
            ) + MAX_STAGED_FUTURE_SKEW:
                errors.append(f"as_of_in_future:{as_of}")
    declared = snapshot.get("order_submission_used")
    if declared is None:
        errors.append("order_submission_declaration_required")
    elif declared is not False:
        errors.append("live_order_submission_forbidden")
    # No account data (after its cutover): a private account field outside
    # host-task.md PRIVATE BOOK exceptions refuses (account_data_cutover).
    errors.extend(private_account_data_errors(data))
    research = data.get("research")
    if not isinstance(research, list) or (not research and not is_host_work(data)):
        errors.append("missing_research")
    else:
        # A research pass with no tool_calls is a conclusion without the
        # evidence that produced it, which cannot be audited later. That is
        # the gap that made every earlier cycle unverifiable, so an empty
        # list is refused rather than accepted as "no tools needed": a pass
        # that genuinely used none should not be reported as research.
        for index, row in enumerate(research):
            if not isinstance(row, Mapping):
                errors.append(f"research_entry_not_an_object:{index}")
                continue
            label = row.get("question", index)
            # The comment above promises the conclusion carries the evidence
            # that produced it, but only the presence of a non-empty list was
            # ever checked. A row with no question, no finding and the integer
            # 1 as its sole tool call passed here and then crashed the
            # research handler mid-cycle, after the portfolio stage had
            # already been journaled. Checking the whole shape up front is
            # what makes "refused before anything is appended" true.
            if not str(row.get("question", "")).strip():
                errors.append(f"research_without_question:{index}")
            if not str(row.get("finding", "")).strip():
                errors.append(f"research_without_finding:{label}")
            calls = row.get("tool_calls")
            if not isinstance(calls, list) or not calls:
                errors.append(f"research_without_tool_calls:{label}")
                continue
            for call_index, call in enumerate(calls):
                if not isinstance(call, Mapping):
                    errors.append(f"tool_call_not_an_object:{label}:{call_index}")
                    continue
                if not str(call.get("tool", "")).strip():
                    errors.append(f"tool_call_without_tool:{label}:{call_index}")
                # An empty result is legitimate -- {"orders": []} is a real
                # answer -- but an absent one means nothing came back, and a
                # call that returned nothing is not evidence.
                if "result" not in call:
                    errors.append(f"tool_call_without_result:{label}:{call_index}")
                if (is_full_cycle(data) or is_host_work(data)) and (
                    schema_version(data) in CAPTURE_HOST_INPUT_VERSIONS
                    or provenance_required(as_of)
                ):
                    for problem in validate_tool_call_provenance(
                        call,
                        cycle_as_of=as_of,
                        schema_version=schema_version(data),
                        validation_now=validation_now,
                    ):
                        errors.append(
                            f"tool_provenance_invalid:{index}:"
                            f"{call_index}:{problem}"
                        )
    # IBKR is the authority on what instructions exist, not our journal. A
    # cycle that does not look cannot know whether something it staged days
    # ago is still sitting there, transmittable, on a thesis that has since
    # broken. The last three cycles sent no order data at all.
    #
    # An ABSENT field is refused rather than read as "none", the same rule as
    # order_submission_used: not looking and finding nothing are different
    # facts, and only one of them is evidence. An empty list is a real answer
    # and is accepted.
    instructions = effective_order_instructions(data, snapshot)
    if instructions is None:
        errors.append("order_instructions_required")
    elif not isinstance(instructions, list):
        errors.append("order_instructions_must_be_a_list")
    activity = data.get("order_instruction_activity")
    activity_rows: list[Mapping[str, Any]] = []
    if activity is not None:
        if not isinstance(activity, list):
            errors.append("order_instruction_activity_must_be_a_list")
        else:
            for index, row in enumerate(activity):
                if not isinstance(row, Mapping):
                    errors.append(
                        f"order_instruction_activity_not_object:{index}")
                    continue
                activity_rows.append(row)
                operation = str(row.get("operation", "")).lower()
                if operation not in ORDER_INSTRUCTION_OPERATIONS:
                    errors.append(
                        f"order_instruction_operation_invalid:{index}:"
                        f"{operation}")
                if not str(row.get("tool", "")).strip():
                    errors.append(
                        f"order_instruction_tool_required:{index}")
                if "result" not in row:
                    errors.append(
                        f"order_instruction_result_required:{index}")
                if operation in {"create", "delete"} and "request" not in row:
                    errors.append(
                        f"order_instruction_request_required:{index}")
    lifecycle_updates = data.get("instruction_lifecycle_updates")
    if lifecycle_updates is not None:
        if not isinstance(lifecycle_updates, list):
            errors.append("instruction_lifecycle_updates_must_be_a_list")
        else:
            from .lifecycle import validate_event_mapping

            for index, row in enumerate(lifecycle_updates):
                if not isinstance(row, Mapping):
                    errors.append(
                        f"instruction_lifecycle_update_not_object:{index}")
                    continue
                errors.extend(
                    f"instruction_lifecycle_update_invalid:{index}:{error}"
                    for error in validate_event_mapping(row)
                )
                evidence = row.get("evidence")
                if not isinstance(evidence, list) or not evidence:
                    errors.append(
                        f"instruction_lifecycle_evidence_required:{index}")
                    continue
                evidence_tools = []
                for evidence_index, item in enumerate(evidence):
                    if (
                        not isinstance(item, Mapping)
                        or not str(item.get("tool", "")).strip()
                        or "result" not in item
                    ):
                        errors.append(
                            "instruction_lifecycle_evidence_invalid:"
                            f"{index}:{evidence_index}")
                    elif isinstance(item, Mapping):
                        evidence_tools.append(
                            str(item.get("tool", "")).strip().lower())
                to_state = str(row.get("to_state", "")).lower()
                if (
                    to_state in {"approved", "submitted"}
                    and not any("get account orders" in tool
                                for tool in evidence_tools)
                ):
                    errors.append(
                        "instruction_submission_requires_account_orders:"
                        f"{index}")
                if (
                    to_state == "executed"
                    and not any("get account trades" in tool
                                for tool in evidence_tools)
                ):
                    errors.append(
                        f"instruction_execution_requires_account_trades:{index}")
                if to_state == "deleted":
                    metadata = row.get("metadata")
                    instruction_id = ""
                    if isinstance(metadata, Mapping):
                        instruction_id = str(
                            metadata.get("ibkr_instruction_id", "")
                        ).strip()
                    if not instruction_id:
                        evidence_ids = row.get("evidence_ids")
                        if isinstance(evidence_ids, list) and evidence_ids:
                            instruction_id = str(evidence_ids[0]).strip()
                    explicit = any(
                        "delete order instruction" in tool
                        or "operator confirmation" in tool
                        for tool in evidence_tools
                    )
                    # Gated revision instruction_delete_evidence: the
                    # connector's own tool names, or this cycle's delete
                    # and read-back of the instruction, are explicit too.
                    if not explicit and instruction_delete_evidence_applies(
                            data):
                        explicit = explicit_deletion_evidence(
                            evidence_tools, data, instruction_id)
                    if not explicit:
                        errors.append(
                            f"instruction_deletion_requires_explicit_evidence:"
                            f"{index}")
                    if (
                        instruction_id
                        and instruction_id in order_instruction_ids(instructions)
                    ):
                        errors.append(
                            "instruction_deletion_conflicts_with_fresh_"
                            f"connector_state:{index}:{instruction_id}")
            # instruction_binding_cutover (L22): after its cutover a
            # submitted or executed row's account evidence must be rows of
            # this cycle's own read, of the instruction's contract.
            errors.extend(lifecycle_binding_errors(
                data, instructions=instructions, records=records))
            errors.extend(fill_allocation_errors(
                data, instructions=instructions, records=records or ()))
    errors.extend(validate_instruction_reconciliations(
        data.get("instruction_reconciliations"),
        data=data,
        records=records or (),
    ))
    errors.extend(validate_instruction_expiry_decisions(
        data.get("instruction_expiry_decisions"),
        data=data,
        records=records or (),
    ))
    errors.extend(validate_mutation_block(data))
    from .lessons import validate_lessons
    errors.extend(validate_lessons(data))
    from .memory import validate_distillation_envelope
    errors.extend(validate_distillation_envelope(
        data.get("memory_distillation")))
    from .tool_inventory import (
        lookalike_manifest_preview,
        validate_tool_manifest_report,
    )
    tool_manifest_report = data.get("tool_manifest_report")
    if not isinstance(tool_manifest_report, Mapping):
        for key in data:
            normalized_key = str(key).casefold()
            for separator in ("_", "-", " "):
                normalized_key = normalized_key.replace(separator, "")
            if (
                key != "tool_manifest_report"
                and normalized_key.startswith("tool")
                and (
                    "manifest" in normalized_key
                    or "inventory" in normalized_key
                )
            ):
                errors.append(
                    f"tool_manifest_lookalike_key_unsupported:{key}")
                errors.extend(lookalike_manifest_preview(data.get(key), key))
    for key in data:
        normalized_key = str(key).casefold().replace("-", "_").replace(
            " ", "_")
        if (
            normalized_key.startswith("forecast_outcome")
            and key != "forecast_outcomes"
        ):
            errors.append(
                f"forecast_outcome_lookalike_key_unsupported:{key}"
            )
    errors.extend(validate_tool_manifest_report(tool_manifest_report))
    errors.extend(validate_tool_probations(
        data.get("tool_probations"),
        data=data,
        records=records or (),
    ))
    for field, expected in (
        ("portfolio_mechanics", Mapping),
        ("historical_backfill", Mapping),
        ("expressions", list),
        ("covered_call_candidates", list),
        ("source_arbitrations", list),
        ("backtests", list),
        ("calibration_requests", list),
        ("experiment_evaluations", list),
        ("goal_observations", list),
    ):
        if field in data and not isinstance(data[field], expected):
            errors.append(f"mechanical_input_invalid:{field}")
    errors.extend(validate_goal_observations(data, records or ()))
    decision = data.get("decision")
    if not isinstance(decision, Mapping):
        errors.append("missing_decision")
    else:
        status = str(decision.get("status", "")).strip().lower()
        if not status:
            errors.append("missing_decision")
        elif status not in ALLOWED_DECISIONS:
            # Any non-empty string used to pass, and the executor silently
            # rewrites an unrecognised status to "blocked". A decision the
            # host meant as one thing being recorded as another is the kind
            # of quiet substitution this runtime exists to prevent.
            errors.append(f"decision_status_not_allowed:{status}")
        if not str(decision.get("rationale", "")).strip():
            errors.append("decision_without_rationale")
        if status == "experiment":
            errors.extend(experiment_contract_errors(
                decision.get("experiment")
            ))
        operations = {
            str(row.get("operation", "")).lower()
            for row in activity_rows
        }
        if status == "recommended":
            instruction = decision.get("instruction")
            if not isinstance(instruction, Mapping):
                errors.append("recommended_instruction_required")
            else:
                for field in (
                    "action",
                    "quantity",
                    "order_type",
                    "time_in_force",
                    "rationale_one_line",
                    "review_condition",
                    "rollback_condition",
                ):
                    value = instruction.get(field)
                    if value is None or (
                        isinstance(value, str) and not value.strip()
                    ):
                        errors.append(
                            f"recommended_instruction_field_required:{field}")
                if not any(
                    str(instruction.get(field, "")).strip()
                    for field in (
                        "symbol", "contract_description", "contract_id_ex",
                    )
                ):
                    errors.append("recommended_instruction_identity_required")
                quantity = instruction.get("quantity")
                if (
                    isinstance(quantity, bool)
                    or not isinstance(quantity, (int, float))
                    or quantity <= 0
                ):
                    errors.append("recommended_instruction_quantity_invalid")
                # A post-cutover ROLL may be staged at zero net
                # (instruction_evidence_cutover, L7); 0 stays invalid
                # for every other limit instruction.
                if (
                    "limit" in str(
                        instruction.get("order_type", "")).lower()
                    and (
                        isinstance(instruction.get("limit_price"), bool)
                        or not isinstance(
                            instruction.get("limit_price"), (int, float))
                        or instruction["limit_price"] < 0
                        or (
                            instruction["limit_price"] == 0
                            and not zero_limit_allowed(instruction, data)
                        )
                    )
                ):
                    errors.append("recommended_instruction_limit_price_invalid")
            if decision.get("instruction_staged") is not True:
                errors.append("recommended_instruction_not_staged")
            instruction_id = str(
                decision.get("ibkr_instruction_id", "")).strip()
            if not instruction_id:
                errors.append("recommended_instruction_id_required")
            if "create" not in operations:
                errors.append("recommended_instruction_create_evidence_required")
            if "get" not in operations:
                errors.append("recommended_instruction_post_get_required")
            if (
                instruction_id
                and isinstance(instructions, list)
                and instruction_id not in order_instruction_ids(instructions)
            ):
                errors.append(
                    "recommended_instruction_missing_from_post_state:"
                    f"{instruction_id}")
        elif "create" in operations:
            # Part B B8 expiry recreate: after the cutover a create bound
            # to a valid recreate decision is not a new recommendation.
            recreates = recreate_create_indexes(data, records or ())
            if any(
                str(row.get("operation", "")).lower() == "create"
                and index not in recreates
                for index, row in enumerate(
                    activity if isinstance(activity, list) else ())
                if isinstance(row, Mapping)
            ):
                errors.append(
                    f"instruction_created_without_recommendation:{status}")
    # Put cash coverage (after its cutover): a new short put staged without
    # a covered NEXT_RUN and the covered phrase is warned and flagged.
    errors.extend(put_cash_coverage_errors(data, records or ()))
    raw_version = data.get("host_input_schema_version")
    # Never buy to open (after its cutover): an option a verified create
    # buys without a short of it in the book is warned and flagged.
    errors.extend(buy_to_open_errors(data, records or ()))
    # A new sale needs a current, pre-registered thesis
    # (runtime/thesis_required_sale.py): refuses once its gated revision is
    # active for the cycle, a warning before.
    errors.extend(sale_without_thesis_errors(data, records or ()))
    # A staged roll the Mac's valuation puts behind keep, close or
    # assignment (runtime/roll_verdict_gate.py): refuses once its gated
    # revision is active for the cycle, a warning before.
    errors.extend(roll_verdict_errors(data, records or ()))
    errors.extend(validate_host_work(data, records=records or ()))
    if is_host_work(data):
        errors.extend(validate_decision_change_conditions(data, records=records or ()))
    if require_full_schema and raw_version is None:
        errors.append("host_input_schema_version_required")
    version = schema_version(data)
    errors.extend(validate_opportunity_updates(
        data.get("opportunity_updates"),
        data=data,
        records=records or (),
        require_research_state=require_full_schema,
    ))
    errors.extend(validate_forecast_registrations(
        data.get("forecast_registrations"),
        data=data,
        records=records or (),
    ))
    # A frozen source that cannot resolve the forecast
    # (runtime/forecast_sources.py): a warning, refused once gated.
    from .forecast_sources import registration_source_errors

    errors.extend(registration_source_errors(
        data.get("forecast_registrations"), data=data))
    decision = data.get("decision")
    decision = decision if isinstance(decision, Mapping) else {}
    errors.extend(validate_forecast_assessment(
        decision.get("forecast_assessment"),
        data=data,
        required=(
            require_full_schema
            and version == CURRENT_FULL_CYCLE_SCHEMA_VERSION
        ),
    ))
    outcome_errors = validate_forecast_outcomes(
        data.get("forecast_outcomes"),
        data=data,
        records=records or (),
    )
    errors.extend(outcome_errors)
    if not outcome_errors:
        errors.extend(forecast_invalidation_warnings(
            data.get("forecast_outcomes"),
            data=data,
            records=records or (),
        ))
    errors.extend(validate_adversarial_disputes(
        data.get("adversarial_disputes"),
        data=data,
        records=records or (),
    ))
    # What changed my mind (runtime/belief_updates.py): QUALITY only, for
    # cycles after BELIEF_UPDATES_EFFECTIVE_AT.
    from .belief_updates import belief_update_errors

    errors.extend(belief_update_errors(data, records))
    # Versioned theses (runtime/theses.py): an optional, best-effort
    # thesis_update; QUALITY only, a malformed part or section is dropped.
    from .theses import thesis_update_errors

    errors.extend(thesis_update_errors(data, records))
    from .theses import thesis_decision_errors

    errors.extend(thesis_decision_errors(data))
    from .thesis_premises import errors as premise_errors

    errors.extend(premise_errors(data, records))
    # The host's verdict on a thesis draft (runtime/thesis_draft_review.py):
    # optional, QUALITY warnings only, nothing dropped.
    from .thesis_draft_review import review_errors

    errors.extend(review_errors(data, records))
    # The operator's held quantities in host text (gated revision
    # held_quantity_text, runtime/held_quantity_cutover.py): QUALITY, the
    # number is replaced in place.
    from .held_quantity_cutover import held_quantity_errors

    errors.extend(held_quantity_errors(data))
    if raw_version is not None:
        if version is None:
            errors.append("invalid_host_input_schema_version")
        else:
            if version not in SUPPORTED_HOST_INPUT_VERSIONS:
                errors.append(
                    f"unsupported_host_input_schema_version:{version}")
            else:
                require_market_scout = (
                    require_full_schema
                    and version in CANONICAL_STAGED_INPUT_VERSIONS
                    and not is_host_work(data)
                )
                errors.extend(validate_full_cycle_stages(
                    data,
                    require_market_scout=require_market_scout,
                ))
                errors.extend(validate_market_scout(
                    data,
                    required=require_market_scout,
                    validation_now=validation_now,
                ))
                errors.extend(validate_tool_call_id_consistency(data))
                if (
                    data.get("evidence_coverage_schema_version") is not None
                    or data.get("evidence_calls") is not None
                    or version in CAPTURE_HOST_INPUT_VERSIONS
                ):
                    errors.extend(validate_evidence_coverage(
                        data,
                        validation_now=validation_now,
                    ))
                errors.extend(validate_rediscovery_candidates(
                    data,
                    records=records or (),
                    enforce=require_market_scout,
                    cycle_id=str(
                        data.get("cycle_id") or f"cycle-{Path(name).stem}"
                    ),
                ))
                errors.extend(validate_research_allocation(
                    data,
                    required=require_market_scout,
                    records=records or (),
                ))
                from .market_sessions import validate_market_sessions

                errors.extend(validate_market_sessions(
                    data.get("market_sessions"),
                    expected_at=effective_snapshot(data).get("as_of"),
                ))
                if version in LEARNING_DISPOSITION_SCHEMA_VERSIONS:
                    errors.extend(validate_learning_dispositions(
                        data.get("learning_stage_dispositions"),
                        data=data,
                        records=records or (),
                    ))
                if version == 4:
                    errors.extend(
                        validate_worker_research_dispositions(
                            data.get("worker_research_dispositions"),
                            data=data,
                            profile_root=(
                                input_dir.resolve().parent
                                if input_dir is not None
                                else None
                            ),
                            records=records or (),
                            require_projection=require_full_schema,
                            projection_id=data.get(
                                "worker_research_projection_id"
                            ),
                        )
                    )
                errors.extend(validate_worker_leads_used(
                    data.get("worker_leads_used"),
                    data=data,
                    records=records or (),
                ))
                # Cited memory ids (runtime/memory_packets.py): QUALITY,
                # only for cycles after MEMORY_CITATIONS_EFFECTIVE_AT.
                from .memory_packets import memory_citation_errors

                errors.extend(memory_citation_errors(data, records))
                if (
                    require_full_schema
                    and version not in CANONICAL_STAGED_INPUT_VERSIONS
                ):
                    errors.append(
                        "staged_host_input_schema_version_required:"
                        f"{version}"
                    )
                if version == CURRENT_FULL_CYCLE_SCHEMA_VERSION:
                    errors.extend(validate_decision_repetition_review(
                        data,
                        records=records or (),
                        required=require_full_schema,
                    ))
                    errors.extend(validate_decision_change_conditions(
                        data,
                        records=records or (),
                        required=require_full_schema,
                    ))
    if records is not None and input_dir is not None:
        errors.extend(validate_known_instruction_recovery(
            data,
            records=records,
            input_dir=input_dir,
        ))
    return errors


def validate_full_cycle_stages(
    data: Mapping[str, Any],
    *,
    require_market_scout: bool = False,
) -> list[str]:
    """Validate a v2 host-authored cognitive plan and its outputs."""
    rows = data.get("cognitive_stages")
    if not isinstance(rows, list) or not rows:
        return ["cognitive_stages_must_be_nonempty_list"]
    errors: list[str] = []
    ids = []
    by_id: dict[str, Mapping[str, Any]] = {}
    for index, row in enumerate(rows):
        if not isinstance(row, Mapping):
            errors.append(f"cognitive_stage_not_an_object:{index}")
            continue
        stage_id = str(row.get("stage_id", "")).strip()
        if not stage_id:
            errors.append(f"cognitive_stage_missing:stage_id:{index}")
            continue
        ids.append(stage_id)
        by_id[stage_id] = row
        for field in ("phase", "status", "output", "tools_used", "depends_on"):
            if field not in row:
                errors.append(f"cognitive_stage_missing:{field}:{stage_id}")
        if not isinstance(row.get("output"), Mapping):
            errors.append(f"cognitive_stage_output_not_object:{stage_id}")
        else:
            output = row["output"]
            missing_output = sorted(COGNITIVE_OUTPUT_FIELDS - set(output))
            if missing_output:
                errors.append(
                    f"cognitive_stage_output_missing:{stage_id}:"
                    + "|".join(missing_output))
            for field in ("observations", "blockers", "next_actions"):
                if field in output and not isinstance(output[field], list):
                    errors.append(
                        f"cognitive_stage_output_not_list:{field}:{stage_id}")
            evidence_status = output.get("evidence_status")
            # Protocol v2 slice 3: a compact-v1 output marks the evidence
            # status it never carries as not_provided.
            if (
                "evidence_status" in output
                and evidence_status not in COGNITIVE_EVIDENCE_STATUSES
                and not (
                    evidence_status == NOT_PROVIDED
                    and compact_stage_output_accepted(data, output)
                )
            ):
                errors.append(
                    f"cognitive_stage_evidence_status_invalid:{stage_id}:"
                    f"{evidence_status}")
            confidence = output.get("confidence")
            if confidence is not None and (
                isinstance(confidence, bool)
                or not isinstance(confidence, (int, float))
                or not 0.0 <= float(confidence) <= 1.0
            ):
                errors.append(
                    f"cognitive_stage_confidence_invalid:{stage_id}")
            if (
                row.get("status") in {"blocked", "failed"}
                and isinstance(output.get("blockers"), list)
                and not output["blockers"]
            ):
                errors.append(
                    f"cognitive_stage_blockers_empty:{stage_id}")
        errors.extend(compact_stage_output_errors(data, row))
        if not isinstance(row.get("tools_used"), list):
            errors.append(f"cognitive_stage_tools_not_list:{stage_id}")
        if not isinstance(row.get("depends_on"), list):
            errors.append(f"cognitive_stage_dependencies_not_list:{stage_id}")
        if row.get("status") not in _STAGE_STATUSES:
            errors.append(
                f"cognitive_stage_status_invalid:{stage_id}:"
                f"{row.get('status')}")
    if len(ids) != len(set(ids)):
        errors.append("duplicate_cognitive_stage_id")
    if is_host_work(data):
        expected = {
            "portfolio": [],
            "host_work": ["portfolio"],
            "decision": ["host_work"],
        }
        if set(ids) != set(expected):
            errors.append("host_work_stage_plan")
        for stage_id, dependencies in expected.items():
            row = by_id.get(stage_id)
            if row is None:
                continue
            if row.get("depends_on") != dependencies or row.get("required") is not True:
                errors.append(f"host_work_stage_plan:{stage_id}")
        work = data.get("host_work")
        work_stage = by_id.get("host_work", {})
        work_output = work_stage.get("output")
        if isinstance(work, Mapping) and isinstance(work_output, Mapping):
            expected_status = "blocked" if work.get("status") == "blocked" else "completed"
            if (
                work_output.get("observations") != [work.get("result")]
                or work_stage.get("status") != expected_status
            ):
                errors.append("host_work_stage_payload_mismatch")
        decision = data.get("decision")
        decision_stage = by_id.get("decision", {})
        output = decision_stage.get("output")
        if isinstance(decision, Mapping) and isinstance(output, Mapping):
            if output.get("decision_status") != decision.get("status"):
                errors.append("decision_stage_disagrees_with_decision")
            if output.get("rationale") != decision.get("rationale"):
                errors.append("host_work_stage_payload_mismatch:decision")
        return errors
    required_core_stages = FULL_CYCLE_CORE_STAGES
    if not require_market_scout:
        required_core_stages -= {"market_scout"}
    missing = sorted(required_core_stages - set(ids))
    errors.extend(f"full_cycle_stage_missing:{stage_id}" for stage_id in missing)
    for stage_id in FULL_CYCLE_CORE_STAGES.intersection(by_id):
        if by_id[stage_id].get("required") is not True:
            errors.append(f"full_cycle_stage_not_required:{stage_id}")

    specialist_ids = set(ids) - FULL_CYCLE_CORE_STAGES
    for stage_id in sorted(specialist_ids):
        row = by_id[stage_id]
        if row.get("required") is not True:
            errors.append(f"full_cycle_specialist_not_required:{stage_id}")
        if row.get("depends_on") != ["memory_retrieval"]:
            errors.append(
                f"full_cycle_specialist_not_isolated:{stage_id}:"
                "depends_on_must_be_memory_retrieval")
    arbitration = by_id.get("evidence_arbitration")
    if isinstance(arbitration, Mapping):
        arbitration_dependencies = arbitration.get("depends_on")
        if isinstance(arbitration_dependencies, list):
            expected = specialist_ids or {"memory_retrieval"}
            if set(arbitration_dependencies) != expected:
                errors.append(
                    "evidence_arbitration_dependencies_mismatch:"
                    f"expected={','.join(sorted(expected))}:"
                    f"actual={','.join(sorted(map(str, arbitration_dependencies)))}"
                )

    director = by_id.get("research_director")
    agenda: Mapping[str, Any] | None = None
    if isinstance(director, Mapping):
        output = director.get("output")
        if isinstance(output, Mapping):
            candidate = output.get("research_agenda")
            if isinstance(candidate, Mapping):
                agenda = candidate
    # Protocol v2 slice 2: after the cutover the agenda is optional and a
    # research row may bind to nothing, to the decision, or to a specialist
    # stage the host authored. Pre-cutover cycles keep today's rules.
    agenda_optional = research_agenda_optional(data)
    if agenda is None and agenda_optional:
        errors.extend(_validate_optional_research_binding(
            data, allowed=specialist_ids | RESEARCH_BINDING_ANCHOR_STAGES,
        ))
    elif agenda is None:
        errors.append("research_agenda_invalid:missing")
    else:
        drivers = agenda.get("drivers")
        if not isinstance(drivers, list) or not drivers:
            errors.append("research_agenda_invalid:drivers")
        else:
            for index, driver in enumerate(drivers):
                if not isinstance(driver, Mapping):
                    errors.append(
                        f"research_agenda_invalid:driver:{index}:object")
                    continue
                for field in ("observation", "source", "portfolio_relevance"):
                    if not str(driver.get(field, "")).strip():
                        errors.append(
                            "research_agenda_invalid:"
                            f"driver:{index}:{field}")

        candidates = agenda.get("candidates")
        selected_ids: set[str] = set()
        rejected_count = 0
        if not isinstance(candidates, list) or not candidates:
            errors.append("research_agenda_invalid:candidates")
        else:
            candidate_ids: set[str] = set()
            for index, candidate in enumerate(candidates):
                if not isinstance(candidate, Mapping):
                    errors.append(
                        f"research_agenda_invalid:candidate:{index}:object")
                    continue
                for field in (
                    "candidate_id",
                    "instrument",
                    "strategy_family",
                    "trigger",
                    "selection_reason",
                ):
                    if not str(candidate.get(field, "")).strip():
                        errors.append(
                            "research_agenda_invalid:"
                            f"candidate:{index}:{field}")
                candidate_id = str(
                    candidate.get("candidate_id", "")
                ).strip()
                if candidate_id:
                    if candidate_id in candidate_ids:
                        errors.append(
                            "research_agenda_invalid:"
                            f"duplicate_candidate:{candidate_id}")
                    candidate_ids.add(candidate_id)
                selected = candidate.get("selected")
                if not isinstance(selected, bool):
                    errors.append(
                        "research_agenda_invalid:"
                        f"candidate:{index}:selected")
                elif selected:
                    if candidate_id:
                        selected_ids.add(candidate_id)
                    if candidate_id and candidate_id not in specialist_ids:
                        errors.append(
                            "research_agenda_invalid:"
                            f"selected_specialist:{candidate_id}")
                else:
                    rejected_count += 1
                    if not str(candidate.get("rejection_reason", "")).strip():
                        errors.append(
                            "research_agenda_invalid:"
                            f"candidate:{index}:rejection_reason")
            if not selected_ids:
                errors.append("research_agenda_invalid:selected")
            if rejected_count == 0:
                errors.append(
                    "research_agenda_invalid:rejected_alternative")

        if not str(agenda.get("selection_rationale", "")).strip():
            errors.append(
                "research_agenda_invalid:selection_rationale")

        if agenda_optional:
            errors.extend(_validate_optional_research_binding(
                data, allowed=selected_ids | RESEARCH_BINDING_ANCHOR_STAGES,
            ))
        for index, row in enumerate(
            () if agenda_optional else data.get("research") or ()
        ):
            if not isinstance(row, Mapping):
                continue
            stage_id = str(row.get("specialist_stage_id", "")).strip()
            if not stage_id:
                errors.append(
                    f"research_binding_invalid:{index}:missing")
            elif stage_id not in selected_ids:
                errors.append(
                    f"research_binding_invalid:{index}:not_selected:{stage_id}")

    for stage_id, row in by_id.items():
        if row.get("status") != "completed":
            continue
        depends = row.get("depends_on")
        if not isinstance(depends, list):
            continue
        noncompleted = sorted(
            dependency
            for dependency in depends
            if isinstance(by_id.get(str(dependency)), Mapping)
            and by_id[str(dependency)].get("status") != "completed"
        )
        if noncompleted:
            errors.append(
                f"cognitive_stage_completed_after_noncompleted_dependency:"
                f"{stage_id}:{'|'.join(noncompleted)}")

    jobs = []
    for row in rows:
        if not isinstance(row, Mapping) or not row.get("stage_id"):
            continue
        depends = row.get("depends_on")
        if not isinstance(depends, list):
            continue
        jobs.append(AgentJob(
            str(row["stage_id"]),
            str(row.get("phase", "")),
            tuple(str(value) for value in depends),
            bool(row.get("required", True)),
            str(row.get("reason", "")),
        ))
    from .orchestrator import validate_plan

    errors.extend(f"cognitive_plan:{error}" for error in validate_plan(jobs))
    decision = data.get("decision")
    decision_stage = by_id.get("decision")
    if isinstance(decision, Mapping) and isinstance(decision_stage, Mapping):
        output = decision_stage.get("output")
        output = output if isinstance(output, Mapping) else {}
        if str(output.get("decision_status", "")).lower() != str(
                decision.get("status", "")).lower():
            errors.append("decision_stage_disagrees_with_decision")
        if not str(output.get("rationale", "")).strip():
            errors.append("decision_stage_missing_rationale")
        if output.get("repetition_review") != decision.get(
                "repetition_review"):
            errors.append("decision_stage_repetition_review_mismatch")
        if output.get("forecast_assessment") != decision.get(
                "forecast_assessment"):
            errors.append("decision_stage_forecast_assessment_mismatch")
    return errors


def _validate_optional_research_binding(
    data: Mapping[str, Any],
    *,
    allowed: set[str] | frozenset[str],
) -> list[str]:
    """Post-cutover research binding: none, or a stage this cycle runs."""
    errors = []
    for index, row in enumerate(data.get("research") or ()):
        if not isinstance(row, Mapping):
            continue
        stage_id = str(row.get("specialist_stage_id") or "").strip()
        if stage_id and stage_id not in allowed:
            errors.append(
                f"research_binding_invalid:{index}:not_selected:{stage_id}")
    return errors


def _mechanical_analysis(data: Mapping[str, Any]) -> dict[str, Any]:
    """Run deterministic components the host explicitly supplied."""
    from .ibkr_backfill import evaluate_host_backfill
    from .effectiveness import evaluate_calibration_requests
    from .engine import evaluate_backtests, evaluate_source_arbitrations
    from .experiments import evaluate_experiment_requests
    from .governance import evaluate_goal_observations
    from .instruments import evaluate_expressions
    from .opportunity import evaluate_covered_calls
    from .research import evaluate_portfolio_mechanics

    result: dict[str, Any] = {}
    portfolio = data.get("portfolio_mechanics")
    if isinstance(portfolio, Mapping):
        result["portfolio"] = evaluate_portfolio_mechanics(portfolio)
    expressions = data.get("expressions")
    if isinstance(expressions, list):
        result["expressions"] = evaluate_expressions(expressions)
    covered_calls = data.get("covered_call_candidates")
    if isinstance(covered_calls, list):
        result["covered_calls"] = evaluate_covered_calls(covered_calls)
    backfill = data.get("historical_backfill")
    if isinstance(backfill, Mapping):
        result["historical_backfill"] = evaluate_host_backfill(backfill)
    arbitrations = data.get("source_arbitrations")
    if isinstance(arbitrations, list):
        result["source_arbitrations"] = evaluate_source_arbitrations(
            arbitrations)
    backtests = data.get("backtests")
    if isinstance(backtests, list):
        result["backtests"] = evaluate_backtests(backtests)
    calibrations = data.get("calibration_requests")
    if isinstance(calibrations, list):
        result["calibration"] = [
            {
                **row,
                "source": "host_supplied_unverified",
            }
            for row in evaluate_calibration_requests(calibrations)
        ]
    experiments = data.get("experiment_evaluations")
    if isinstance(experiments, list):
        result["experiments"] = evaluate_experiment_requests(experiments)
    goals = data.get("goal_observations")
    if isinstance(goals, list):
        result["goals"] = evaluate_goal_observations(goals)
    return result


def _handlers(data: Mapping[str, Any]) -> dict[str, Any]:
    """Handlers that return the host's own observations, unmodified."""
    snapshot = effective_snapshot(data)
    research_rows = [dict(row) for row in data.get("research") or ()
                     if isinstance(row, Mapping)]
    research_trace = [
        {
            "question": row.get("question"),
            "tools": [
                call.get("tool")
                for call in row.get("tool_calls") or ()
                if isinstance(call, Mapping)
            ],
        }
        for row in research_rows
    ]
    ex_ante = build_ex_ante_snapshot(
        portfolio=snapshot,
        evidence=research_rows,
        research_trace=research_trace,
        system_version=str(data.get("system_version", "unknown")),
    )
    snapshot_errors = verify_snapshot_integrity(ex_ante)
    if snapshot_errors:
        raise RuntimeError(
            "ex_ante_snapshot_invalid:" + ",".join(snapshot_errors))
    mechanical = _mechanical_analysis(data)

    def portfolio(job: AgentJob, _context: Any, _deps: Any) -> dict[str, Any]:
        return {"stage": job.agent_id, "status": "completed", "snapshot": snapshot,
                "ibkr_as_of": snapshot.get("as_of"),
                "ex_ante_snapshot_hash": ex_ante["snapshot_hash"],
                "mechanical_analysis": mechanical.get("portfolio"),
                "tools_used": ["Interactive Brokers (IBKR)"]}

    def research(job: AgentJob, _context: Any, _deps: Any) -> dict[str, Any]:
        rows = research_rows
        calls = [c for row in rows for c in (row.get("tool_calls") or [])]
        return {"stage": job.agent_id, "status": "completed", "research": rows,
                "tool_calls": calls,
                "mechanical_analysis": {
                    key: value for key, value in mechanical.items()
                    if key != "portfolio"
                },
                "tools_used": sorted({str(c.get("tool", "unknown")) for c in calls})}

    def decision(job: AgentJob, _context: Any, _deps: Any) -> dict[str, Any]:
        row = dict(data.get("decision") or {})
        output = {"stage": job.agent_id, "status": "completed",
                  "decision_status": str(row.get("status", "")).lower(),
                # Carried through so the open-recommendation board can tell a
                # staged instruction from a bare proposal. One sits in IBKR
                # and can still be transmitted; the other does not exist
                # anywhere the operator will see it.
                "instruction": row.get("instruction"),
                "instruction_staged": bool(row.get("instruction_staged")),
                "ibkr_instruction_id": row.get("ibkr_instruction_id"),
                "snapshot_hash": ex_ante["snapshot_hash"],
                "ex_ante_snapshot": ex_ante,
                "mechanical_analysis": mechanical,
                "rationale": row.get("rationale"), "rests_on": row.get("rests_on"),
                "findings": list(data.get("findings") or []), "tools_used": []}
        if "repetition_review" in row:
            output["repetition_review"] = deepcopy(
                row["repetition_review"]
            )
        return output

    return {"portfolio": portfolio, "research": research, "decision": decision}


def _full_cycle(data: Mapping[str, Any]) -> tuple[list[AgentJob],
                                                   dict[str, Any]]:
    """Replay the exact cognitive plan and outputs the host committed."""
    mechanical = _mechanical_analysis(data)
    snapshot = effective_snapshot(data)
    research_rows = [dict(row) for row in data.get("research") or ()
                     if isinstance(row, Mapping)]
    ex_ante = build_ex_ante_snapshot(
        portfolio=snapshot,
        evidence=research_rows,
        research_trace=[
            {
                "question": row.get("question"),
                "tools": [
                    call.get("tool")
                    for call in row.get("tool_calls") or ()
                    if isinstance(call, Mapping)
                ],
            }
            for row in research_rows
        ],
        system_version=str(data.get("system_version", "unknown")),
    )
    snapshot_errors = verify_snapshot_integrity(ex_ante)
    if snapshot_errors:
        raise RuntimeError(
            "ex_ante_snapshot_invalid:" + ",".join(snapshot_errors))

    jobs = []
    handlers: dict[str, Any] = {}
    for row in data["cognitive_stages"]:
        stage_id = str(row["stage_id"])
        jobs.append(AgentJob(
            stage_id,
            str(row["phase"]),
            tuple(str(value) for value in row["depends_on"]),
            bool(row.get("required", True)),
            str(row.get("reason", "")),
        ))
        committed_output = dict(row["output"])
        committed_output["status"] = row["status"]
        committed_output["tools_used"] = list(row["tools_used"])
        if stage_id == "portfolio":
            committed_output["snapshot"] = snapshot
            committed_output["market_sessions"] = data.get("market_sessions")
            committed_output["ex_ante_snapshot_hash"] = ex_ante[
                "snapshot_hash"]
            committed_output["mechanical_analysis"] = mechanical.get(
                "portfolio")
        elif stage_id == "evidence_arbitration":
            committed_output["mechanical_analysis"] = {
                key: value for key, value in mechanical.items()
                if key != "portfolio"
            }
        elif stage_id == "decision":
            committed_output["decision_status"] = str(
                data["decision"]["status"]).lower()
            if "repetition_review" in data["decision"]:
                committed_output["repetition_review"] = deepcopy(
                    data["decision"]["repetition_review"]
                )
            else:
                committed_output.pop("repetition_review", None)
            committed_output["findings"] = list(data.get("findings") or ())
            committed_output["instruction"] = data["decision"].get(
                "instruction")
            committed_output["instruction_staged"] = data["decision"].get(
                "instruction_staged") is True
            committed_output["ibkr_instruction_id"] = data["decision"].get(
                "ibkr_instruction_id")
            committed_output["order_instruction_activity"] = list(
                data.get("order_instruction_activity") or ())
            committed_output["snapshot_hash"] = ex_ante["snapshot_hash"]
            committed_output["ex_ante_snapshot"] = ex_ante
            committed_output["mechanical_analysis"] = mechanical

        def make_handler(output: Mapping[str, Any]):
            def handler(_job: AgentJob, _context: Any,
                        _dependencies: Any) -> dict[str, Any]:
                return dict(output)
            return handler

        handlers[stage_id] = make_handler(committed_output)
    return jobs, handlers


def persist_order_instruction_activity(
    data: Mapping[str, Any],
    journal: AuditJournal,
    receipt: Mapping[str, Any],
) -> None:
    """Persist host-observed instruction operations after a completed cycle."""
    activity = data.get("order_instruction_activity")
    if not isinstance(activity, list):
        return
    decision = data.get("decision")
    decision = decision if isinstance(decision, Mapping) else {}
    instructions = effective_order_instructions(data)
    post_ids = order_instruction_ids(instructions)
    cycle_id = str(receipt["cycle_id"])
    receipt_id = f"cycle-receipt:{cycle_id}"
    cycle_as_of = effective_as_of(data)

    for index, row in enumerate(activity):
        if not isinstance(row, Mapping):
            continue
        operation = str(row.get("operation", "")).lower()
        instruction_id = str(
            row.get("instruction_id")
            or decision.get("ibkr_instruction_id")
            or ""
        ).strip()
        record_id = f"order-instruction:{cycle_id}:{index}:{operation}"
        if any(r.get("record_id") == record_id for r in journal.read()):
            continue
        verified_present = (
            operation == "create"
            and bool(instruction_id)
            and instruction_id in post_ids
        )
        verified_absent = (
            operation == "delete"
            and bool(instruction_id)
            and instruction_id not in post_ids
        )
        # A two-leg roll stages two DISTINCT instructions (BUY to close,
        # SELL to open) in one cycle: two "create" rows under the same
        # cycle_id, each with its own side/quantity/contract. Falling back
        # to the single cycle-wide decision.instruction here would record
        # the SAME composite terms for both legs, so reconciliation could
        # never match either leg's actual account order by side or
        # instrument. Each create row's own exact request IS the per-leg
        # proposal that was sent to create_order_instruction, so it is the
        # correct source when present; only a row without one (get/delete,
        # or an older single-instruction input) falls back to the
        # cycle-wide decision.instruction.
        row_request = row.get("request")
        instruction_detail = (
            row_request
            if operation == "create" and isinstance(row_request, Mapping)
            else decision.get("instruction")
        )
        journal.append(
            record_id=record_id,
            record_type="order_instruction_event",
            agent="sovereign-host",
            caused_by=(receipt_id,),
            payload={
                "cycle_id": cycle_id,
                "decision_status": decision.get("status"),
                "operation": operation,
                "tool": row.get("tool"),
                "request": row.get("request"),
                "result": row.get("result"),
                "instruction": instruction_detail,
                "instruction_id": instruction_id or None,
                "verified_present": verified_present,
                "verified_absent": verified_absent,
                "post_state_count": (
                    len(instructions) if isinstance(instructions, list)
                    else None
                ),
                "order_submission_used": False,
                "at": cycle_as_of,
            },
        )
        if verified_present:
            lifecycle_id = (
                f"lifecycle:{cycle_id}:instruction_created:{instruction_id}")
            if not any(
                r.get("record_id") == lifecycle_id for r in journal.read()
            ):
                journal.append(
                    record_id=lifecycle_id,
                    record_type="lifecycle_event",
                    agent="sovereign-host",
                    caused_by=(receipt_id, record_id),
                    payload={
                        "recommendation_id": cycle_id,
                        "event_id": lifecycle_id,
                        "from_state": "recommended",
                        "to_state": "instruction_created",
                        "evidence_ids": [record_id],
                        "metadata": {
                            "ibkr_instruction_id": instruction_id,
                        },
                    },
                )


def persist_staged_order_instruction_recovery(
    data: Mapping[str, Any],
    journal: AuditJournal,
    receipt: Mapping[str, Any],
) -> None:
    """Persist recovered historical create lineage without replaying it."""
    recovery = data.get("staged_order_instruction_recovery")
    if not isinstance(recovery, Mapping):
        return
    status = str(recovery.get("status", "")).lower()
    if status not in {"present", "absent"}:
        return
    create_activity = recovery.get("create_activity")
    create_activity = (
        create_activity if isinstance(create_activity, Mapping) else {}
    )
    instruction_id = str(
        create_activity.get("instruction_id", "")
    ).strip()
    if not instruction_id:
        return
    cycle_id = str(receipt["cycle_id"])
    receipt_id = f"cycle-receipt:{cycle_id}"
    record_id = f"order-instruction-recovery:{cycle_id}:{instruction_id}"
    if any(r.get("record_id") == record_id for r in journal.read()):
        return
    fresh_get = recovery.get("fresh_get")
    fresh_get = fresh_get if isinstance(fresh_get, Mapping) else {}
    journal.append(
        record_id=record_id,
        record_type="order_instruction_event",
        agent="sovereign-host",
        caused_by=(receipt_id,),
        payload={
            "cycle_id": cycle_id,
            "decision_status": recovery.get("source_decision_status"),
            "current_decision_status": (
                data.get("decision", {}).get("status")
                if isinstance(data.get("decision"), Mapping)
                else None
            ),
            "operation": (
                "recovered_create" if status == "present"
                else "recovery_absent"
            ),
            "tool": create_activity.get("tool"),
            "request": create_activity.get("request"),
            "result": create_activity.get("result"),
            "instruction": recovery.get("instruction"),
            "instruction_id": instruction_id,
            "verified_present": status == "present",
            "verified_absent": status == "absent",
            "order_submission_used": False,
            "recovered_from_cycle": recovery.get("source_cycle_id"),
            "source_sha256": recovery.get("source_sha256"),
            "fresh_get": dict(fresh_get),
            "at": fresh_get.get("observed_at"),
        },
    )


def persist_instruction_lifecycle_updates(
    data: Mapping[str, Any],
    journal: AuditJournal,
    receipt: Mapping[str, Any],
) -> None:
    """Persist explicit operator engagement or execution evidence."""
    updates = data.get("instruction_lifecycle_updates")
    if not isinstance(updates, list):
        return
    receipt_id = f"cycle-receipt:{receipt['cycle_id']}"
    for index, row in enumerate(updates):
        if not isinstance(row, Mapping):
            continue
        event_id = str(row.get("event_id", "")).strip()
        if not event_id:
            continue
        record_id = (
            event_id if event_id.startswith("lifecycle:")
            else f"lifecycle:{event_id}"
        )
        if any(r.get("record_id") == record_id for r in journal.read()):
            continue
        payload = dict(row)
        payload["event_id"] = record_id
        if fill_allocation_applies(data):
            def allowed(records: Sequence[Mapping[str, Any]]) -> bool:
                errors, claims = fill_allocation_decisions(
                    data, instructions=effective_order_instructions(data),
                    records=records)
                if any(error.split(":")[1] == str(index) for error in errors):
                    import warnings

                    warnings.warn(
                        "instruction_lifecycle_fill_allocation: execution "
                        "claim dropped at persistence", RuntimeWarning)
                    return False
                if index in claims:
                    terms, identifiers = claims[index]
                    payload["metadata"] = {
                        **dict(payload.get("metadata") or {}),
                        **allocation_metadata(terms, identifiers),
                    }
                return True

            journal.append_guarded(
                record_id=record_id, record_type="lifecycle_event",
                agent="sovereign-host", caused_by=(receipt_id,),
                payload=payload, allowed=allowed)
            continue
        journal.append(
            record_id=record_id,
            record_type="lifecycle_event",
            agent="sovereign-host",
            caused_by=(receipt_id,),
            payload=payload,
        )


def persist_tool_inventory(
    data: Mapping[str, Any],
    journal: AuditJournal,
    receipt: Mapping[str, Any],
) -> None:
    """Persist the host-visible connector action inventory."""
    report = data.get("tool_manifest_report")
    if not isinstance(report, Mapping):
        return
    cycle_id = str(receipt["cycle_id"])
    record_id = f"tool-inventory:{cycle_id}"
    if any(r.get("record_id") == record_id for r in journal.read()):
        return
    from .tool_inventory import inventory_diff, latest_tool_inventory

    payload = dict(report)
    previous_inventory = latest_tool_inventory(journal.read())
    payload["changes"] = inventory_diff(previous_inventory, report)
    payload["changes"]["baseline_established"] = not bool(
        previous_inventory)
    journal.append(
        record_id=record_id,
        record_type="tool_inventory",
        agent="sovereign-host",
        caused_by=(f"cycle-receipt:{cycle_id}",),
        payload=payload,
    )


def persist_tool_provenance(
    data: Mapping[str, Any],
    journal: AuditJournal,
    receipt: Mapping[str, Any],
    *,
    artifact_specs: Mapping[
        tuple[str, int, int], Mapping[str, Any]
    ] | None = None,
) -> bool:
    """Persist one idempotent result-hash and source-reference index."""
    as_of = effective_snapshot(data).get("as_of")
    if not (is_full_cycle(data) or is_host_work(data)) or (
        data.get("host_input_schema_version") not in CAPTURE_HOST_INPUT_VERSIONS
        and not provenance_required(as_of)
    ):
        return False
    cycle_id = str(receipt["cycle_id"])
    record_id = f"tool-provenance:{cycle_id}"
    existing = next(
        (
            record for record in journal.read()
            if record.get("record_id") == record_id
        ),
        None,
    )
    specs = artifact_specs
    if data.get("host_input_schema_version") in CAPTURE_HOST_INPUT_VERSIONS:
        specs = specs or build_artifact_specs(
            data,
            records=journal.read(),
        )
        completed_at = parse_iso_timestamp(receipt.get("completed_at"))
        for descriptor in iter_tool_calls(data):
            provenance = descriptor["call"].get("provenance")
            observed_at = parse_iso_timestamp(
                provenance.get("observed_at")
                if isinstance(provenance, Mapping)
                else None
            )
            if (
                observed_at is None
                or completed_at is None
                or observed_at > completed_at
            ):
                raise ValueError(
                    "tool_provenance_after_receipt:"
                    f"{descriptor['call'].get('tool_call_id')}"
                )
    if existing is not None:
        payload = existing.get("payload")
        if not isinstance(payload, Mapping):
            raise ValueError(
                f"tool_provenance_payload_mismatch:{record_id}:"
                "payload_not_object"
            )
        errors = persisted_tool_provenance_errors(
            data,
            payload,
            cycle_id=cycle_id,
            recorded_at=existing.get("created_at"),
            artifact_specs=specs,
        )
        if errors:
            raise ValueError(
                f"tool_provenance_payload_mismatch:{record_id}:"
                + "|".join(errors)
            )
        if data.get("host_input_schema_version") in CAPTURE_HOST_INPUT_VERSIONS:
            materialize_artifacts(
                specs,
                profile_root=profile_root_for_journal(journal.path),
            )
        return False
    if data.get("host_input_schema_version") in CAPTURE_HOST_INPUT_VERSIONS:
        materialize_artifacts(
            specs,
            profile_root=profile_root_for_journal(journal.path),
        )
    payload = build_tool_provenance_index(
        data,
        cycle_id=cycle_id,
        artifact_specs=specs,
    )
    journal.append(
        record_id=record_id,
        record_type="tool_provenance",
        agent="sovereign-host",
        caused_by=(f"cycle-receipt:{cycle_id}",),
        payload=payload,
    )
    return True


def persist_market_sessions(
    data: Mapping[str, Any],
    journal: AuditJournal,
    receipt: Mapping[str, Any],
) -> None:
    """Persist source-backed EU/US session state for the completed cycle."""
    if not (is_full_cycle(data) or is_host_work(data)):
        return
    sessions = data.get("market_sessions")
    if not isinstance(sessions, Mapping):
        return
    cycle_id = str(receipt["cycle_id"])
    record_id = f"market-sessions:{cycle_id}"
    if any(r.get("record_id") == record_id for r in journal.read()):
        return
    journal.append(
        record_id=record_id,
        record_type="market_sessions",
        agent="sovereign-host",
        caused_by=(f"cycle-receipt:{cycle_id}",),
        payload=dict(sessions),
    )


def persist_goal_observations(
    data: Mapping[str, Any],
    journal: AuditJournal,
    receipt: Mapping[str, Any],
) -> None:
    """Persist validated creation, progress, or closure after the receipt."""
    from .governance import (
        GOAL_TERMINAL_STATUSES,
        created_goal_states,
        goal_close_terminal_status,
        goal_invalidation_declined,
        latest_goal_states,
    )
    from .miss_scoring_cutover import GOAL_INVALIDATION_AFTER_DEADLINE

    requests = data.get("goal_observations")
    if not isinstance(requests, list):
        return
    for request in requests:
        if (
            not isinstance(request, Mapping)
            or request.get("mode") != "create"
            or not isinstance(request.get("goal"), Mapping)
        ):
            continue
        goal = dict(request["goal"])
        goal_id = str(goal.get("goal_id", "")).strip()
        if not goal_id:
            continue
        record_id = f"goal:{goal_id}"
        if any(r.get("record_id") == record_id for r in journal.read()):
            continue
        journal.append(
            record_id=record_id,
            record_type="goal_event",
            agent="sovereign-host",
            caused_by=(f"cycle-receipt:{receipt['cycle_id']}",),
            payload={
                "goal_id": goal_id,
                "event": "created",
                "status": "open",
                "opened_at": goal.get("created_at"),
                "source_cycle_id": receipt["cycle_id"],
                "goal": goal,
            },
        )
    from .self_set_goals import persist_supersessions
    persist_supersessions(
        data, journal, receipt,
        cycle_as_of=effective_snapshot(data).get("as_of"),
    )
    for request in requests:
        if (
            not isinstance(request, Mapping)
            or request.get("mode") != "progress"
        ):
            continue
        goal_id = str(request.get("goal_id", "")).strip()
        state = latest_goal_states(journal.read()).get(goal_id)
        if not goal_id or not isinstance(state, Mapping):
            continue
        goal = state.get("goal")
        if not isinstance(goal, Mapping):
            continue
        previous_value = state.get(
            "observed_value", goal.get("baseline"))
        observed_value = request.get("observed_value")
        if not isinstance(previous_value, (int, float)) or not isinstance(
                observed_value, (int, float)):
            continue
        target = float(goal["success_target"])
        observed = float(observed_value)
        direction = str(goal.get("direction", ""))
        remaining = (
            max(target - observed, 0.0)
            if direction == "higher_is_better"
            else max(observed - target, 0.0)
        )
        cycle_id = str(receipt["cycle_id"])
        record_id = f"goal:{goal_id}:progress:{cycle_id}"
        if any(r.get("record_id") == record_id for r in journal.read()):
            continue
        journal.append(
            record_id=record_id,
            record_type="goal_event",
            agent="sovereign-host",
            caused_by=(f"cycle-receipt:{cycle_id}",),
            payload={
                "goal_id": goal_id,
                "event": "progress",
                "status": "open",
                "goal": dict(goal),
                "opened_at": state.get("opened_at"),
                "observed_at": request.get("observed_at"),
                "previous_value": previous_value,
                "observed_value": observed_value,
                "delta": observed - float(previous_value),
                "remaining_to_target": remaining,
                "assessment": request.get("assessment"),
                "evidence": list(request.get("evidence") or ()),
                "cognitive_causes": list(
                    request.get("caused_by") or ()),
                "source_cycle_id": cycle_id,
            },
        )
    for request in requests:
        if (
            not isinstance(request, Mapping)
            or request.get("mode") != "close"
        ):
            continue
        goal_id = str(request.get("goal_id", "")).strip()
        records = journal.read()
        state = latest_goal_states(records).get(goal_id)
        creation = created_goal_states(records).get(goal_id)
        if (
            not goal_id
            or not isinstance(state, Mapping)
            or state.get("status") != "open"
            or not isinstance(creation, Mapping)
        ):
            raise RuntimeError(
                f"goal_close_persistence_state_invalid:{goal_id}")
        goal_value = creation.get("goal")
        if not isinstance(goal_value, Mapping):
            raise RuntimeError(
                f"goal_close_creation_snapshot_missing:{goal_id}")
        goal = dict(goal_value)
        basis = str(request.get("closure_basis", ""))
        cycle_as_of = effective_snapshot(data).get("as_of")
        terminal_status = goal_close_terminal_status(
            goal, request, cycle_as_of=cycle_as_of)
        invalidation_declined = goal_invalidation_declined(
            goal, request, cycle_as_of=cycle_as_of)
        if terminal_status not in GOAL_TERMINAL_STATUSES:
            raise RuntimeError(
                f"goal_close_terminal_status_invalid:{goal_id}")
        cycle_id = str(receipt["cycle_id"])
        record_id = f"goal:{goal_id}:closed:{cycle_id}"
        if any(r.get("record_id") == record_id for r in records):
            continue
        progress_count = sum(
            1
            for record in records
            if record.get("record_type") == "goal_event"
            and isinstance(record.get("payload"), Mapping)
            and record["payload"].get("goal_id") == goal_id
            and record["payload"].get("event") == "progress"
        )
        partial = goal.get("partial_target")
        partial_available = (
            isinstance(partial, (int, float))
            and not isinstance(partial, bool)
            and math.isfinite(float(partial))
        )
        journal.append(
            record_id=record_id,
            record_type="goal_event",
            agent="sovereign-host",
            caused_by=(f"cycle-receipt:{cycle_id}",),
            payload={
                "goal_id": goal_id,
                "event": "closed",
                "status": "closed",
                "terminal_status": terminal_status,
                "closure_basis": basis,
                "goal": goal,
                "opened_at": creation.get("opened_at"),
                "closed_at": request.get("observed_at"),
                "created_cycle_id": creation.get("source_cycle_id"),
                "source_cycle_id": cycle_id,
                "last_observed_value": state.get(
                    "observed_value", goal.get("baseline")),
                **({
                    "observed_value": request.get("observed_value"),
                } if basis == "measurement" else {}),
                "partial_grading_available": partial_available,
                "invalidation_reason": request.get(
                    "invalidation_reason"),
                **({
                    "invalidation_declined":
                        GOAL_INVALIDATION_AFTER_DEADLINE,
                } if invalidation_declined else {}),
                "evidence": list(request.get("evidence") or ()),
                "cognitive_causes": list(
                    request.get("caused_by") or ()),
                "analysis": dict(request.get("analysis") or {}),
                "progress_count": progress_count,
            },
        )


def _validate_executor_origin(origin: str | None) -> None:
    on_actions = os.environ.get("GITHUB_ACTIONS") == "true"
    # Set by Azure Container Apps on every job execution.
    on_azure_job = bool(
        os.environ.get("CONTAINER_APP_JOB_EXECUTION_NAME", "").strip()
    )
    if origin == "github_fallback" and not on_actions:
        raise ValueError("fallback_origin_requires_github_actions")
    if origin == "github_event" and (not on_actions or on_azure_job):
        raise ValueError("github_event_origin_requires_github_actions")
    if origin == "azure_fallback" and (on_actions or not on_azure_job):
        raise ValueError("azure_fallback_origin_requires_container_apps_job")
    if origin == "local_primary" and on_actions:
        raise ValueError("local_primary_origin_on_github_actions")
    if origin == "local_primary" and on_azure_job:
        raise ValueError("local_primary_origin_in_container_apps_job")


def _load_execution_document(
    path: Path,
    *,
    input_dir: Path,
    records: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any], bool]:
    """Load canonical input or normalize a misplaced semantic source in memory."""
    document = load_input_document(path)
    data = document.hydrated
    if (
        is_semantic_candidate(data, filename=path.name)
        and not path.name.endswith(".semantic.json")
        and not canonical_only_keys(data)
    ):
        from .schedule_ledger import load_schedule_contract

        try:
            schedule_contract = load_schedule_contract(
                input_dir.resolve().parent
            )
        except (OSError, ValueError, json.JSONDecodeError):
            schedule_contract = None
        built = build_semantic_candidate_best_effort(
            data,
            filename=path.stem + ".semantic.json",
            records=records,
            schedule_contract=schedule_contract,
        )
        document = input_document_from_value(
            with_staging_admission(
                built.canonical,
                built.admission_warnings,
                built.admission_quarantine,
            ),
            profile_root=input_dir.resolve().parent,
        )
        return document.hydrated, document.normalized, True
    return document.hydrated, document.normalized, False

def _admit_host_input(
    path: Path,
    journal: AuditJournal,
    data: Mapping[str, Any],
    persisted_data: Mapping[str, Any],
    *,
    records: Sequence[Mapping[str, Any]] | None = None,
    validation_now: datetime | None = None,
):
    """Run the same admit_with_quarantine admission run_one performs before
    persisting anything, against the CURRENT admission_policy rules and the
    journal's CURRENT refusal history.

    Factored out so the incomplete-finalization recovery path in main() can
    reproduce the exact admitted data a prior run_one pass already persisted
    under rules that have since advanced (#416), after the raw-data and
    recorded-quarantine-replay reconstructions both fail to match.
    ``records`` and ``validation_now`` replace the current journal and
    clock only for that recovery (see _readmit_as_finalized).
    """
    records_at_admission = (
        journal.read() if records is None else list(records)
    )
    refusal_records = [
        record for record in records_at_admission
        if record.get("record_type") == "host_input_refusal"
    ]
    candidate_id = (
        f"{path.name}@sha256:"
        f"{hashlib.sha256(path.read_bytes()).hexdigest()}"
    )

    def _validate_for_admission(
        candidate_data: Mapping[str, Any],
    ) -> list[str]:
        validation_errors = validate_input(
            candidate_data,
            path.name,
            records=records_at_admission,
            input_dir=path.parent,
            enforce_runtime_time_bounds=True,
            validation_now=(
                validation_now
                if validation_now is not None
                else datetime.now(timezone.utc)
            ),
        )
        validation_errors.extend(retry_lineage_errors(
            candidate_data,
            refusals=refusal_records,
            candidate_id=candidate_id,
        ))
        return validation_errors

    # Quality/governance refusal codes are warned and their offending
    # optional row quarantined rather than refusing the whole cycle; only an
    # INTEGRITY error still refuses. See runtime/admission_policy.py.
    return admit_with_quarantine(
        data, persisted_data, validate=_validate_for_admission,
    )


def _finalizing_admission_cuts(
    records: Sequence[Mapping[str, Any]],
    cycle_id: str,
) -> list[int]:
    """Journal prefixes the pass that finalized ``cycle_id`` admitted against.

    run_one admits before it appends anything, so the view it validated
    ends just before that pass's first record for this cycle. When one pass
    wrote the whole cycle that is the cycle's first stage or receipt; when
    a later recovery pass finished it (``recovered incomplete
    finalization``) it is the run of this cycle's own records directly
    before the finalization. The finalization's input hash decides which
    view, if any, was the real one.
    """
    receipt_id = f"cycle-receipt:{cycle_id}"
    finalization_id = finalization_record_id(cycle_id)
    position = next(
        (
            index for index, record in enumerate(records)
            if record.get("record_id") == finalization_id
        ),
        None,
    )
    if position is None:
        return []

    def own(record: Mapping[str, Any]) -> bool:
        record_id = str(record.get("record_id", ""))
        if record_id == receipt_id or record_id.startswith(
            f"cycle-stage:{cycle_id}:"
        ):
            return True
        return (
            record.get("record_type") != "cycle_receipt"
            and receipt_id in (record.get("caused_by") or ())
        )

    block = position
    while block > 0 and own(records[block - 1]):
        block -= 1
    first = next(
        (index for index in range(position) if own(records[index])),
        position,
    )
    cuts: list[int] = []
    for cut in (block, position, first):
        if cut not in cuts:
            cuts.append(cut)
    return cuts


def _readmit_as_finalized(
    path: Path,
    journal: AuditJournal,
    data: Mapping[str, Any],
    persisted_data: Mapping[str, Any],
    *,
    cycle_id: str,
) -> dict[str, Any] | None:
    """Re-admit ``data`` against the journal and clock its finalizing pass saw.

    Current admission reads the whole journal, so a record appended after
    the finalization (an opportunity event resolving a question a selected
    candidate targeted, a goal closing) changes what it quarantines and
    therefore the input hash, although the finalized input never changed
    (#416). Only data whose canonical hash equals the finalization's
    recorded input hash is returned, so nothing is written for a view that
    is not the one that was committed.
    """
    records = journal.read()
    finalization = next(
        (
            record for record in records
            if record.get("record_id") == finalization_record_id(cycle_id)
        ),
        None,
    )
    payload = (
        finalization.get("payload")
        if isinstance(finalization, Mapping)
        else None
    )
    recorded = payload.get("input") if isinstance(payload, Mapping) else None
    if not isinstance(recorded, Mapping) or recorded.get("name") != path.name:
        return None
    expected = str(recorded.get("canonical_sha256", ""))
    if not expected:
        return None
    for cut in _finalizing_admission_cuts(records, cycle_id):
        admitted_at = _timezone_value(records[cut].get("created_at"))
        if admitted_at is None:
            continue
        try:
            admitted = _admit_host_input(
                path,
                journal,
                data,
                persisted_data,
                records=records[:cut],
                validation_now=admitted_at,
            )
        except Exception:
            continue
        if (
            not admitted.refused
            and canonical_input_sha256(admitted.data) == expected
        ):
            return admitted.data
    return None


def run_one(path: Path, journal: AuditJournal, *, cycle_id: str | None = None,
            allow_candidate_execution: bool = False,
            executor_origin: str | None = None) -> dict[str, Any]:
    _validate_executor_origin(executor_origin)
    data, persisted_data, semantic_normalized = _load_execution_document(
        path,
        input_dir=path.parent,
        records=journal.read(),
    )
    if semantic_normalized:
        print(
            path.name + ": normalized misplaced semantic source "
            "in memory before execution"
        )
    # The receipt's snapshot_id names the FILE as loaded, before admission
    # quarantine edits it. Every reader (the already-persisted check, the
    # opportunity/forecast backfills, --status) fingerprints the loaded file,
    # so fingerprinting the quarantined copy made such a cycle look rewritten
    # on the next pass and stranded it without finalization.
    input_identity = input_fingerprint(data)
    loaded_data = data
    admission = _admit_host_input(path, journal, data, persisted_data)
    if admission.refused:
        raise ValueError(
            f"invalid_host_input:{path.name}:"
            + ",".join(admission.integrity_errors)
        )
    data = admission.data
    persisted_data = admission.persisted_data
    evidence_advisories = admission.evidence_advisories
    # What staging (or the in-memory best-effort build above) already
    # dropped is invisible to this re-admission of the cleaned canonical;
    # it travels in the candidate itself so the receipt still reports it.
    carried_warnings, carried_quarantine = staging_admission_carry(data)
    # Call coverage (after its cutover): a call sold on shares the Mac's
    # private check does not show as free is warned and flagged; only the
    # primary executor's canonical journal reads that check.
    call_warnings = call_coverage_warnings(
        data, journal.read(), state_dir=private_state_dir(
            executor_origin,
            canonical_journal=journal.path == _journal_dir() / "host-cycle.jsonl"),
    ) if call_coverage_cutover_applies(data) else []
    admission_warnings = sorted(
        set(carried_warnings) | set(admission.quality_warnings)
        | set(call_warnings)
    )
    admission_quarantine = [
        *carried_quarantine,
        *(
            dict(row) for row in admission.quarantine_actions
            if dict(row) not in carried_quarantine
        ),
    ]
    admission_retained = admission.retained
    cycle_as_of = effective_as_of(data)

    full_cycle = is_full_cycle(data)
    if full_cycle or is_host_work(data):
        jobs, handlers = _full_cycle(persisted_data)
        if is_host_work(data):
            mode = "production-host-work-session"
            host_claim = (
                f"the host supplied focused work in {path.name}; only its "
                "portfolio evidence, host_work result and decision were "
                "recorded. Other cognitive stages were not performed.")
        else:
            mode = "production-host-full-cycle"
            host_claim = (
                f"the host committed a cognitive plan and outputs in "
                f"{path.name}; the executor persisted the admitted stages. "
                "See research_delivery for content changed by admission.")
    else:
        jobs = [
            AgentJob("portfolio", "observe"),
            AgentJob("research", "research", ("portfolio",)),
            AgentJob("decision", "decide", ("portfolio", "research")),
        ]
        handlers = _handlers(persisted_data)
        mode = "host_input_replay"
        host_claim = (
            f"host reasoning committed in {path.name}; stages executed by "
            "run_host_cycle against that committed input. THREE stages ran: "
            "portfolio, research, decision. Governance, adversarial "
            "re-derivation, counterfactual and learning did NOT run here -- "
            "this replays a committed host input and is not a full cognitive "
            "cycle, which is why mode is host_input_replay rather than "
            "production.")
    executor = ProductionHostExecutor(journal, all_records=load_journal_records)
    executor_kwargs = {}
    if executor_origin is not None:
        from .run_observations import host_run_metrics, runtime_identity
        from .schedule_ledger import _git_metadata
        profile_root = path.parent.resolve().parent
        executor_kwargs = {
            "executor_origin": executor_origin,
            "input_git_metadata": _git_metadata(
                profile_root, path.resolve()
            ),
            # Observations only (#416 P0-4, N8): what this pass actually ran
            # and what the host run cost, beside the receipt it explains.
            "runtime_identity": runtime_identity(profile_root),
            "host_run_metrics": host_run_metrics(
                profile_root, path.resolve(), loaded_data,
            ),
        }
    _result, receipt, _resume = executor.run(
        jobs=jobs, handlers=handlers,
        mode=mode,
        context={"snapshot_id": f"{path.stem}:{input_identity}",
                 "host_input": path.name},
        cycle_id=str(cycle_id or data.get("cycle_id") or f"cycle-{path.stem}"),
        run_id=str(data.get("run_id") or f"run-{path.stem}-{input_identity}"),
        host_claim=host_claim,
        self_improvement=self_improvement_state(
            data, allow_execution=allow_candidate_execution),
        host_input_schema_version=schema_version(data),
        corrects_candidate_id=(
            data.get("corrects_candidate_id")
            if "corrects_candidate_id" in data
            else None
        ),
        corrects_candidate_id_declared=(
            "corrects_candidate_id" in data
        ),
        carry_forward=(
            data.get("carry_forward")
            if isinstance(data.get("carry_forward"), Mapping)
            else None
        ),
        evidence_completeness=(
            "partial" if evidence_advisories else "complete"
        ),
        evidence_advisories=evidence_advisories,
        decision_repetition=decision_repetition_receipt_context(
            data,
            records=journal.read(),
        ),
        admission_warnings=admission_warnings,
        admission_quarantine=admission_quarantine,
        admission_retained=admission_retained,
        host_work=(
            data["host_work"] if is_host_work(data) else None
        ),
        research_delivery=research_delivery(
            data,
            warnings=admission_warnings,
            quarantine=admission_quarantine,
        ),
        admitted_decision=(
            data["decision"] if isinstance(data.get("decision"), Mapping)
            else None
        ),
        **executor_kwargs,
    )
    persist_mutation_proposal(data, journal, receipt)
    persist_instruction_reconciliations(
        data,
        journal,
        receipt,
        all_records=journal.read(),
    )
    persist_instruction_expiry_decisions(data, journal, receipt)
    persist_goal_observations(data, journal, receipt)
    # Persist any lessons the host drew with THIS input. Its conclusion about
    # how it decides would otherwise die with the cycle that produced it,
    # which is the same cold-start problem as memory and theses, one level up.
    from .lessons import outcome_review_fields
    for index, row in enumerate(data.get("lessons") or ()):
        if not isinstance(row, Mapping):
            continue
        lesson_id = str(row.get("lesson_id") or f"{receipt['cycle_id']}:lesson:{index}")
        record_id = f"lesson:{lesson_id}"
        if any(r.get("record_id") == record_id for r in journal.read()):
            continue
        journal.append(
            record_id=record_id, record_type="lesson", agent="sovereign-host",
            caused_by=(f"cycle-receipt:{receipt['cycle_id']}",),
            payload={"lesson_id": lesson_id, "lesson": row.get("lesson"),
                     "evidence": row.get("evidence"),
                     "falsified_if": row.get("falsified_if"),
                     "supersedes": list(row.get("supersedes") or ()),
                     "status": row.get("status", "held"),
                     "at": cycle_as_of,
                     **outcome_review_fields(row, data)})

    distillation = data.get("memory_distillation")
    if isinstance(distillation, Mapping):
        from .memory import evaluate_distillation, evaluate_retirements

        cycle_id = str(receipt["cycle_id"])
        record_id = f"memory-distillation:{cycle_id}"
        records_before = journal.read()
        evaluation_records = _without_record_descendants(
            records_before,
            record_id,
        )
        evaluation = evaluate_distillation(distillation)
        distillation_id = str(distillation["distillation_id"])
        reused_distillation_id = any(
            record.get("record_type") == "memory_distillation"
            and isinstance(record.get("payload"), Mapping)
            and record["payload"].get("distillation_id") == distillation_id
            for record in evaluation_records
        )
        if reused_distillation_id:
            evaluation = dict(evaluation)
            evaluation["admitted"] = False
            evaluation["research_admitted"] = False
            evaluation["errors"] = list(evaluation.get("errors") or ()) + [
                f"distillation_id_reused:{distillation_id}"]
            evaluation["research_errors"] = list(
                evaluation.get("research_errors") or ()) + [
                    f"distillation_id_reused:{distillation_id}"]

        retirement_evaluation = evaluate_retirements(
            distillation,
            evaluation_records,
            research_admitted=(
                evaluation.get("research_admitted") is True),
        )
        research_objects = [
            dict(item)
            for item in distillation.get("memory_objects") or ()
            if isinstance(item, Mapping)
            and item.get("layer") == "research_memory"
        ]
        ignored_objects = [
            {
                "memory_id": item.get("memory_id"),
                "layer": item.get("layer"),
                "disposition": "not_research_memory",
            }
            for item in distillation.get("memory_objects") or ()
            if isinstance(item, Mapping)
            and item.get("layer") != "research_memory"
        ]
        active_proposals = [
            dict(item)
            for item in distillation.get("active_brain_proposals") or ()
            if isinstance(item, Mapping)
        ]
        lifecycle = {
            "research_memory": [
                {
                    "memory_id": item.get("memory_id"),
                    "disposition": (
                        "persisted_available_candidate"
                        if (
                            evaluation.get("research_admitted") is True
                            and item.get("status") == "validated"
                            and item.get("reconstruction_status") == "passed"
                        )
                        else "persisted_inactive"
                    ),
                }
                for item in research_objects
            ],
            "ignored_memory_objects": ignored_objects,
            "active_brain": [
                {
                    "memory_id": item.get("memory_id"),
                    "disposition": (
                        "persisted"
                        if evaluation.get("admitted") is True
                        else "not_admitted"
                    ),
                }
                for item in active_proposals
            ],
            "retirements_applied": [
                row.get("memory_id")
                for row in retirement_evaluation["applied"]
            ],
            "retirements_rejected": list(
                retirement_evaluation["rejected"]),
        }
        distillation_record, _created = journal.append_idempotent(
            record_id=record_id,
            record_type="memory_distillation",
            agent="sovereign-host",
            caused_by=(f"cycle-receipt:{cycle_id}",),
            payload={
                "distillation_id": distillation_id,
                "source_ids": list(distillation.get("source_ids") or ()),
                "source_time_bounds": dict(
                    distillation.get("source_time_bounds") or {}),
                "brain_version": distillation.get("brain_version"),
                "evaluation": evaluation,
                "lifecycle": lifecycle,
                "blockers": list(distillation.get("blockers") or ()),
                "at": cycle_as_of,
            },
        )
        persisted_payload = distillation_record.get("payload")
        if not isinstance(persisted_payload, Mapping):
            raise ValueError(
                f"memory_distillation_payload_invalid:{record_id}"
            )
        persisted_evaluation = persisted_payload.get("evaluation")
        if not isinstance(persisted_evaluation, Mapping):
            raise ValueError(
                f"memory_distillation_evaluation_invalid:{record_id}"
            )
        evaluation = persisted_evaluation
        for item in research_objects:
            memory_id = str(item.get("memory_id", "")).strip()
            if not memory_id:
                continue
            journal.append_idempotent(
                record_id=_memory_version_record_id(
                    "research-memory", cycle_id, memory_id),
                record_type="research_memory",
                agent="sovereign-host",
                caused_by=(record_id,),
                payload=_research_memory_payload(
                    item, distillation, evaluation),
            )
        if evaluation["admitted"]:
            for item in active_proposals:
                memory_id = str(item.get("memory_id", "")).strip()
                if not memory_id:
                    continue
                payload = dict(item)
                payload.update({
                    "distillation_id": distillation_id,
                    "brain_version": (
                        item.get("brain_version")
                        or distillation.get("brain_version")
                    ),
                    "distillation_admitted": True,
                })
                journal.append_idempotent(
                    record_id=_memory_version_record_id(
                        "memory", cycle_id, memory_id),
                    record_type="memory",
                    agent="sovereign-host",
                    caused_by=(record_id,),
                    payload=payload,
                )
        for retirement in retirement_evaluation["applied"]:
            memory_id = str(retirement.get("memory_id", "")).strip()
            if not memory_id:
                continue
            journal.append_idempotent(
                record_id=_memory_version_record_id(
                    "memory-retirement", cycle_id, memory_id),
                record_type="memory_retirement",
                agent="sovereign-host",
                caused_by=(record_id,),
                payload={
                    **dict(retirement),
                    "distillation_id": distillation_id,
                    "brain_version": distillation.get("brain_version"),
                    "at": cycle_as_of,
                },
                )

    persist_order_instruction_activity(data, journal, receipt)
    persist_staged_order_instruction_recovery(data, journal, receipt)
    persist_instruction_lifecycle_updates(data, journal, receipt)
    persist_tool_inventory(data, journal, receipt)
    persist_tool_probations(data, journal, receipt)
    persist_market_sessions(data, journal, receipt)
    persist_opportunity_updates(data, journal, receipt)
    persist_forecast_registrations(
        data,
        journal,
        receipt,
        all_records=journal.read(),
    )
    persist_forecast_assessment(data, journal, receipt)
    persist_forecast_outcomes(
        data,
        journal,
        receipt,
        all_records=journal.read(),
    )
    persist_adversarial_disputes(data, journal, receipt)
    from .belief_updates import persist_belief_updates
    try:
        persist_belief_updates(data, journal, receipt)
    except Exception as error:  # noqa: BLE001 - best-effort rows never sink a cycle
        print(f"belief updates: {type(error).__name__}: {error}")
    from .theses import persist_thesis_decision, persist_thesis_update
    try:
        persist_thesis_update(data, journal, receipt)
        persist_thesis_decision(data, journal, receipt)
    except Exception as error:  # noqa: BLE001 - a best-effort section never sinks a cycle
        print(f"thesis update: {type(error).__name__}: {error}")
    from .thesis_premises import persist as persist_premise_observations
    try:
        persist_premise_observations(data, journal, receipt)
    except Exception as error:  # noqa: BLE001 - optional scoring never sinks a cycle
        print(f"thesis premise observation: {type(error).__name__}: {error}")
    from .thesis_draft_review import persist_draft_reviews
    try:
        persist_draft_reviews(data, journal, receipt)
    except Exception as error:  # noqa: BLE001 - a best-effort section never sinks a cycle
        print(f"thesis draft review: {type(error).__name__}: {error}")
    # R9 (runtime/decision_ledger.py): the staging run's recommendation,
    # payoff and cited thesis, frozen once before any operator answer.
    from .decision_ledger import persist_decision_freeze
    try:
        persist_decision_freeze(data, journal, receipt)
    except Exception as error:  # noqa: BLE001 - a best-effort record never sinks a cycle
        print(f"decision freeze: {type(error).__name__}: {error}")
    persist_learning_dispositions(data, journal, receipt)
    persist_worker_research_dispositions(
        data,
        journal,
        receipt,
        profile_root=path.parent.resolve().parent,
    )
    persist_worker_leads_used(data, journal, receipt)
    if receipt.get("evidence_completeness") != "partial":
        persist_tool_provenance(data, journal, receipt)
    # Last, so it reads every side effect above; before the manifest,
    # which hashes it.
    persist_evaluation_record(data, journal, receipt)
    verify_learning_disposition_shape(data, journal, receipt)
    persist_cycle_finalization(
        data,
        journal,
        receipt,
        input_name=path.name,
        required_record_types=required_finalization_record_types(
            data,
            receipt,
            journal.read(),
        ),
    )
    return receipt


def backfill_research_memory(
    inputs: Sequence[Path],
    journal: AuditJournal,
) -> int:
    """Append missing Research Memory records from already accepted cycles."""
    from .memory import validate_memory_object

    added = 0
    records = journal.read()
    existing_ids = {
        str(record.get("record_id", ""))
        for record in records
    }
    for path in inputs:
        try:
            data = load_input(path)
        except (ValueError, TypeError, json.JSONDecodeError):
            continue
        cycle_id = str(data.get("cycle_id") or f"cycle-{path.stem}")
        receipt_id = f"cycle-receipt:{cycle_id}"
        if receipt_id not in existing_ids:
            continue
        distillation = data.get("memory_distillation")
        if not isinstance(distillation, Mapping):
            continue
        distillation_record = next(
            (
                record
                for record in records
                if record.get("record_type") == "memory_distillation"
                and receipt_id in record.get("caused_by", ())
            ),
            None,
        )
        if not isinstance(distillation_record, Mapping):
            continue
        distillation_payload = distillation_record.get("payload")
        if not isinstance(distillation_payload, Mapping):
            continue
        evaluation = distillation_payload.get("evaluation")
        if not isinstance(evaluation, Mapping):
            continue
        for item in distillation.get("memory_objects") or ():
            if (
                not isinstance(item, Mapping)
                or item.get("layer") != "research_memory"
                or not validate_memory_object(item).valid
            ):
                continue
            memory_id = str(item.get("memory_id", "")).strip()
            if not memory_id:
                continue
            record_id = _memory_version_record_id(
                "research-memory", cycle_id, memory_id)
            if record_id in existing_ids:
                continue
            journal.append(
                record_id=record_id,
                record_type="research_memory",
                agent="sovereign-runtime",
                caused_by=(str(distillation_record["record_id"]),),
                payload={
                    **_research_memory_payload(
                        item, distillation, evaluation),
                    "backfilled": True,
                },
            )
            existing_ids.add(record_id)
            added += 1
    return added


def already_persisted(journal: AuditJournal, cycle_id: str) -> bool:
    return any(r.get("record_id") == f"cycle-receipt:{cycle_id}" for r in journal.read())


def persisted_snapshot_id(records: Sequence[Mapping[str, Any]], cycle_id: str) -> str | None:
    for record in records:
        if record.get("record_id") == f"cycle-receipt:{cycle_id}":
            payload = record.get("payload") or {}
            return str(payload.get("snapshot_id", "")) or None
    return None


def latest_mechanical_analysis(
    records: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Most recent persisted decision-stage mechanical output."""
    for record in reversed(list(records)):
        if record.get("record_type") != "cycle_stage":
            continue
        payload = record.get("payload")
        if not isinstance(payload, Mapping) or payload.get(
                "stage_id") != "decision":
            continue
        output = payload.get("output")
        if not isinstance(output, Mapping):
            continue
        analysis = output.get("mechanical_analysis")
        if isinstance(analysis, Mapping):
            return dict(analysis)
    return {}


HOST_INPUT_COMMITTED = "host_input_committed"
PUBLICATION_UNVALIDATED = "publication_unvalidated"
EXECUTION_VERIFIED = "execution_verified"
EXECUTION_FAILED = "execution_failed"


def all_host_input_paths(input_dir: Path | str) -> list[Path]:
    """Cycle inputs only, excluding runtime-owned feedback and state files."""
    from .work_order import NEXT_RUN_FILENAME
    return [
        path for path in sorted(Path(input_dir).glob("*.json"))
        if path.name not in (FEEDBACK_FILENAME, NEXT_RUN_FILENAME)
        and not path.name.startswith(".")
    ]


def host_input_paths(input_dir: Path | str) -> list[Path]:
    """Canonical inputs only; staged or direct unvalidated files are inert."""
    from .host_publication import is_promoted_input, load_policy

    policy = load_policy(input_dir)
    return [
        path for path in all_host_input_paths(input_dir)
        if is_promoted_input(path, policy)
    ]


def execution_status(input_dir: Path | str,
                     records: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Per-input state, DERIVED from the journal rather than declared.

    "The host succeeded" and "the cycle executed" are different facts, and
    collapsing them is how a system reports E2E PASS when only the front half
    ran. A committed input with no receipt is not a failure of the host; it
    is a cycle that has not been executed yet, and it must not read as either
    success or as the host's fault.

    Derived because a status field somebody writes by hand drifts from what
    it describes and then outranks it -- which is exactly what STATE.json did
    while claiming the first receipt was still pending.
    """
    from .cycle_receipt import ALLOWED_DECISIONS, validate_audit_receipt_record

    receipts = {
        str(r.get("record_id", "")): r for r in records
        if r.get("record_type") == "cycle_receipt"
    }
    rows: list[dict[str, Any]] = []
    from .host_publication import is_promoted_input, load_policy

    policy = load_policy(input_dir)
    for path in all_host_input_paths(input_dir):
        if not is_promoted_input(path, policy):
            rows.append({
                "input": path.name,
                "state": PUBLICATION_UNVALIDATED,
                "receipt": None,
                "detail": (
                    "no matching promotion marker; the executor will ignore "
                    "this direct publication"
                ),
            })
            continue
        try:
            data, _normalized, _semantic_normalized = _load_execution_document(
                path,
                input_dir=Path(input_dir),
                records=records,
            )
        except (ValueError, TypeError, json.JSONDecodeError) as error:
            rows.append({
                "input": path.name,
                "state": EXECUTION_FAILED,
                "receipt": None,
                "detail": f"input unreadable: {error}",
            })
            continue
        fingerprint = f"{path.stem}:{input_fingerprint(data)}"
        matched = [
            r for r in receipts.values()
            if str((r.get("payload") or {}).get("snapshot_id", "")) == fingerprint
        ]
        if not matched:
            rows.append({"input": path.name, "state": HOST_INPUT_COMMITTED,
                         "receipt": None,
                         "detail": "no receipt carries this input's fingerprint; "
                                   "the executor has not run it"})
            continue
        record = matched[0]
        errors = validate_audit_receipt_record(record)
        rows.append({
            "input": path.name,
            "state": EXECUTION_VERIFIED if not errors else EXECUTION_FAILED,
            "receipt": record.get("record_id"),
            "detail": "receipt validates" if not errors else ";".join(errors),
        })
    return rows


_MUTATION_FIELDS = MUTATION_PROPOSAL_FIELDS


def validate_mutation_block(data: Mapping[str, Any]) -> list[str]:
    """Check a host-proposed mutation before anything acts on it."""
    return validate_mutation_proposal_envelope(data.get("mutation"))


def self_improvement_state(data: Mapping[str, Any], *,
                           allow_execution: bool = False) -> dict[str, Any]:
    """What the self-improvement stage actually did this cycle.

    This used to be hardcoded to {"status": "none"} regardless of what the
    host sent, which made the whole stack unreachable: evaluate_mutation had
    no production caller at all, so the sandbox, measurement and evidence
    gates were only ever exercised by their own tests. A receipt that reports
    "none" for a cycle where the host DID propose a mutation is also simply
    false.

    Executing a candidate is held behind an explicit opt-in. The sandbox is
    isolated, but measurement runs the candidate's code to compare it against
    baseline, and an unattended hourly loop that executes model-proposed
    patches on the operator's machine is a decision the operator makes, not
    one this module makes quietly by being wired up. Without the opt-in the
    proposal is recorded and the verdict is withheld -- which is reported as
    withheld, not as a pass.
    """
    mutation = data.get("mutation")
    if not isinstance(mutation, Mapping):
        return {"status": "none", "mutation_ids": [], "gates": {}}
    proposal = mutation_proposal_from_mapping(mutation)
    mutation_id = proposal.mutation_id
    if not allow_execution:
        return {
            "status": "proposed_not_evaluated",
            "mutation_ids": [mutation_id],
            "gates": {"candidate_execution": "not_enabled"},
            "proposal": mutation_proposal_reference(
                proposal,
                status="proposed_not_evaluated",
            ),
            "note": ("The host proposed this mutation. Evaluating it means "
                     "running its code, which requires explicit operator "
                     "opt-in (--allow-candidate-execution). No verdict was "
                     "produced, and none is implied."),
        }
    try:
        verdict = evaluate_proposed_mutation(mutation)
    except Exception as error:
        # A proposal is optional extra work attached to a cycle. The sandbox
        # refusing it, or the measurement harness failing, says something
        # about the PROPOSAL; it says nothing about the portfolio observation
        # or the decision, and letting it propagate would refuse the whole
        # input over a bad patch. Recorded as a failed evaluation, which is
        # not the same as a rejection on evidence.
        return {
            "status": "evaluation_failed",
            "mutation_ids": [mutation_id],
            "gates": {"candidate_execution": "errored"},
            "proposal": mutation_proposal_reference(
                proposal,
                status="testing",
            ),
            "note": f"{type(error).__name__}: {error}",
        }
    return {
        "status": verdict["status"],
        "mutation_ids": [mutation_id],
        "gates": verdict["gates"],
        "proposal": mutation_proposal_reference(
            proposal,
            status="testing",
        ),
        "note": verdict["reason"],
    }


def evaluate_proposed_mutation(mutation: Mapping[str, Any]) -> dict[str, Any]:
    """Sandbox, measure and rule on one host-proposed mutation.

    Imported here rather than at module scope on purpose: these are the only
    parts of the runtime that need a shell, and a host with repository access
    but no shell must still be able to run a full cognitive cycle.
    """
    from .measurement import default_tasks, measure_candidate
    from .sandbox import run_candidate
    from .self_improvement import evaluate_mutation, mutation_allowed_prefixes

    repo_root = code_root()
    proposal = mutation_proposal_from_mapping(mutation)
    allowed_prefixes = mutation_allowed_prefixes(proposal)
    report = run_candidate(
        proposal, repo_root=repo_root,
        allowed_prefixes=allowed_prefixes,
    )
    # default_tasks() reads the committed corpus. A caller that assembles its
    # own tasks per run can pick ones that flatter the candidate.
    suite = measure_candidate(
        proposal, default_tasks(), repo_root=repo_root,
        allowed_prefixes=allowed_prefixes,
    )
    verdict = evaluate_mutation(
        proposal, sandbox_report=report, measurement_suite=suite,
        sample_size=int(mutation.get("sample_size", 0)),
        primary_delta=None,
        counter_metric_deltas=dict(mutation.get("counter_metric_deltas") or {}),
        counter_metric_directions=dict(
            mutation.get("counter_metric_directions") or {}),
        out_of_sample=False,
        sandbox_passed=report.passed,
        rollback_triggered=False,
    )
    return {"status": verdict.status, "reason": verdict.reason,
            "gates": {"sandbox": "passed" if report.passed else "failed",
                      "measurement": "produced",
                      "evidence": verdict.reason}}


def input_age_minutes(path: Path) -> float | None:
    """How long ago this input landed, by commit time, or None if unknown.

    Commit time rather than mtime: a fresh checkout stamps every file with
    the clone time, so on a CI runner mtime says "seconds old" for an input
    committed hours ago, which would make a staleness gate refuse everything
    forever.

    Returns None when git cannot answer. The caller treats unknown as "do not
    skip", because refusing to execute an input on the strength of an age
    nobody could measure would strand it permanently.
    """
    import subprocess
    try:
        result = subprocess.run(
            ["git", "log", "-1", "--format=%ct", "--", path.name],
            capture_output=True, text=True, timeout=30, cwd=path.parent)
    except (OSError, subprocess.SubprocessError):
        return None
    stamp = result.stdout.strip()
    if result.returncode != 0 or not stamp:
        return None
    try:
        committed = datetime.fromtimestamp(int(stamp), tz=timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None
    return (datetime.now(timezone.utc) - committed).total_seconds() / 60.0


def _refusal_record_id(path: Path) -> str:
    fingerprint = hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    return f"host-input-refusal:{path.stem}:{fingerprint}"


def refusals_before_gate_window(
    records: Sequence[Mapping[str, Any]],
    profile_root: Path,
) -> dict[str, str]:
    """Refusals that are final because they predate the current Gate window.

    Each pass re-validates every file still in host_input. When admission is
    relaxed, content refused weeks ago starts passing and gets executed as if
    it were new: on 2026-10-13 warn-and-continue ran four cycles from
    2026-09-29..10-10, writing their stale stages into today's journal.
    The Gate window is the boundary the operator already uses for "this
    deployment changed behavior", so a refusal recorded before it stands.
    Refusals inside the window can still be re-judged after a runtime fix.
    """
    from .schedule_ledger import load_schedule_contract

    try:
        contract = load_schedule_contract(profile_root)
    except (OSError, ValueError, json.JSONDecodeError):
        return {}
    if not isinstance(contract, Mapping):
        return {}
    try:
        window_start = datetime.fromisoformat(
            str(contract.get("reliability_gate_activation_at") or "")
            .replace("Z", "+00:00")
        )
    except ValueError:
        return {}
    if window_start.tzinfo is None:
        return {}
    final: dict[str, str] = {}
    for record in records:
        if record.get("record_type") != "host_input_refusal":
            continue
        payload = record.get("payload")
        if not isinstance(payload, Mapping):
            continue
        try:
            at = datetime.fromisoformat(
                str(payload.get("at") or "").replace("Z", "+00:00"))
        except ValueError:
            continue
        if at.tzinfo is not None and at < window_start:
            final[str(record.get("record_id"))] = str(
                payload.get("reason") or "")
    return final


def record_refusal(
    journal: AuditJournal,
    path: Path,
    reason: str,
    *,
    pass_id: str | None = None,
    corrects_candidate_id: Any = None,
    corrects_candidate_id_declared: bool = False,
) -> bool:
    """Persist why one input was refused, so the host can read it next run.

    One malformed file used to abort the whole pass, so every LATER valid
    cycle was lost to it: the host drifted once at 13:03, corrected itself by
    14:01, and the corrected cycle never ran because the runner never got
    past the bad one. A refusal must not become a queue-wide poison pill.

    It must also not be silent. An input that was refused leaves a durable,
    machine-readable record keyed by its content, which is the feedback the
    host needs to fix itself without a human reading a terminal. Keyed by
    content so re-running does not append the same refusal twice, and so a
    CORRECTED file of the same name records a new one.
    """
    fingerprint = hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    record_id = _refusal_record_id(path)
    if any(r.get("record_id") == record_id for r in journal.read()):
        return False
    from .held_quantities import redact_diagnostics

    payload = {
        "input": path.name,
        "input_sha256_12": fingerprint,
        "reason": redact_diagnostics(reason),
        "at": datetime.now(timezone.utc).isoformat(),
    }
    if pass_id:
        payload["pass_id"] = pass_id
    if corrects_candidate_id_declared:
        payload["corrects_candidate_id"] = corrects_candidate_id
    journal.append(
        record_id=record_id, record_type="host_input_refusal",
        agent="sovereign-runtime", caused_by=(),
        payload=payload,
    )
    return True


# Desk validation round 5: one field in one accepted input reached one read
# projection and aborted the pass, so FEEDBACK and NEXT_RUN were never
# written (the 03:05Z incident, then L32). Every per-pass projection that
# admission does not read runs through _projection instead.
_UNAVAILABLE = object()


def unavailable_section(error_type: str) -> dict[str, Any]:
    """The FEEDBACK section written for a projection that raised."""
    return {
        "available": False,
        "projection_error": error_type,
        "what_this_means": (
            "The Mac could not compute this section this pass; "
            "projection_errors names it. Treat it as unknown, not as "
            "empty: its absence does not mean nothing is open or due."
        ),
    }


def _projection(
    errors: list[dict[str, str]],
    section: str,
    build: Any,
    default: Any = _UNAVAILABLE,
) -> Any:
    """``build()``, or ``default`` (an unavailable_section by default) when
    it raises. The section and exception type go to ``errors`` (FEEDBACK
    projection_errors) and stderr; the message stays out of both because it
    can quote host input."""
    try:
        return build()
    except Exception as error:  # noqa: BLE001 - one projection must not sink the pass
        error_type = type(error).__name__
        errors.append({"section": section, "error": error_type})
        where = "unknown"
        for frame in reversed(traceback.extract_tb(error.__traceback__)):
            if "runtime" in Path(frame.filename).parts:
                where = f"runtime/{Path(frame.filename).name}:{frame.lineno}"
                break
        print(
            f"PROJECTION FAILED {section}: {error_type} at {where}; "
            "FEEDBACK and NEXT_RUN still written",
            file=sys.stderr,
        )
        return unavailable_section(error_type) if default is _UNAVAILABLE \
            else default


def _with_standing_lessons(summary: Mapping[str, Any],
                           profile_root: Path) -> dict[str, Any]:
    """FEEDBACK lessons plus ``standing``: the active nightly lessons that
    name no ticker (runtime/nightly_lessons.standing_lessons, #963), which
    no per-name packet carries. Omitted when there are none; an unreadable
    book never sinks FEEDBACK."""
    out = dict(summary)
    try:
        from .nightly_lessons import load_lesson_book, standing_lessons

        standing = standing_lessons(load_lesson_book(profile_root))
    except Exception:  # noqa: BLE001 - advisory input
        standing = []
    if standing:
        out["standing"] = standing
    return out


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir",
                        default=str(profile_root() / "host_input"))
    parser.add_argument("--journal", default=None,
                        help="journal file; defaults to audit/host-cycle.jsonl")
    parser.add_argument("--status", action="store_true",
                        help="report per-input execution state and exit without running")
    parser.add_argument(
        "--refresh-feedback-only",
        action="store_true",
        help=(
            "Regenerate host feedback from current durable state without "
            "executing or refusing any input."
        ),
    )
    parser.add_argument(
        "--allow-candidate-execution", action="store_true",
        help="Evaluate a host-proposed mutation by actually running it. The "
             "sandbox is isolated, but measurement executes the candidate's "
             "code to compare it against baseline. Off by default: an "
             "unattended hourly loop that runs model-proposed patches is the "
             "operator's decision, not a side effect of the stage existing.")
    parser.add_argument(
        "--min-input-age-minutes", type=float, default=0.0,
        help="Skip inputs that landed more recently than this. Used by the "
             "fallback executor so the primary one, which polls far more "
             "often, always gets first refusal and the two cannot both "
             "append to the journal for the same cycle.")
    parser.add_argument(
        "--executor-origin",
        choices=sorted(ALLOWED_EXECUTOR_ORIGINS),
        default=None,
        help="Runner identity; absent means unknown, not local primary.",
    )
    parser.add_argument("--cycle-id", default=None,
                        help=("identity for this run, when the input file was refreshed in "
                              "place. Preferred over editing a host-committed file, which is "
                              "evidence: the name is addressing, the content is the record."))
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        _validate_executor_origin(args.executor_origin)
    except ValueError as error:
        parser.error(str(error))
    executor_kwargs = (
        {"executor_origin": args.executor_origin}
        if args.executor_origin is not None else {}
    )

    journal_path = (
        Path(args.journal)
        if args.journal
        else _journal_dir() / "host-cycle.jsonl"
    )
    if args.journal is None:
        audit_scope = _journal_dir()
    elif journal_path.parent.name == "audit":
        audit_scope = journal_path.parent
    else:
        audit_scope = None
    journal = AuditJournal(journal_path, audit_dir=audit_scope)

    if args.status:
        for row in execution_status(args.input_dir, journal.read()):
            print(f"{row['state']:22s} {row['input']:34s} {row['detail']}")
        return 0

    # docs/FLEX_DAILY.md: sanitized IBKR book facts from the Mac's private
    # spool, appended before any input so FEEDBACK and NEXT_RUN see them.
    from .book_events import book_feed_summary, ingest_for_executor_pass
    book_ingest = ingest_for_executor_pass(
        journal, canonical_journal=args.journal is None,
        executor_origin=args.executor_origin,
    )
    if book_ingest.get("appended") or book_ingest.get("rejected"):
        print(f"book events: {book_ingest}")

    profile_directory = Path(args.input_dir).resolve().parent
    refusal_count = sync_rejection_ledger(
        profile_directory / "host_staging" / "rejected" / "REJECTIONS.jsonl",
        journal,
    )
    if refusal_count:
        print(
            f"backfilled {refusal_count} staged refusal record(s) "
            "into the audit journal"
        )

    # Decision cards (#914, runtime/decision_card_file.py): every pass, even
    # one with no input, so a card from a run that staged nothing is frozen.
    if args.journal is None:
        from .decision_card_file import freeze_cards
        cards = freeze_cards(profile_directory, journal)
        if cards["appended"] or cards["conflicts"]:
            print(f"decision cards: {cards}")

    # The feedback file lives in the input directory so the host reads it in
    # the same place it writes, but it is the runtime's reply, not an input.
    # Globbing it made the runner refuse its own message every pass.
    # pathlib's glob matches dotfiles, unlike a shell's. A host input is
    # never hidden, while the runtime's own bookkeeping (.high_water.json)
    # is, so an unfiltered glob hands the executor its own state file and
    # refuses it as a malformed cycle.
    inputs = host_input_paths(args.input_dir)
    if not inputs and not args.refresh_feedback_only:
        print(f"no host input in {args.input_dir}/; nothing to run")
        return 0

    ran = 0
    refused = 0
    incomplete = 0
    pass_id = (
        "executor-pass:"
        + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    )
    accepted: list[dict[str, Any]] = []
    refusals: list[dict[str, Any]] = []
    incomplete_executions: list[dict[str, Any]] = []
    skipped: list[str] = []
    final_refusals = refusals_before_gate_window(
        journal.read(),
        Path(args.input_dir).resolve().parent,
    )
    # #416: outcomes dropped because the semantic builder lost the call's
    # declared stable_ref, recovered from the accepted semantic sources
    # before this pass's inputs, so the earliest measurement wins.
    recovered_forecast_outcomes = [] if args.refresh_feedback_only else (
        recover_stable_ref_outcomes(
            Path(args.input_dir).resolve().parent, journal,
            all_records=journal.read()))
    if recovered_forecast_outcomes:
        print("recovered forecast outcome(s) dropped for a lost "
              "stable_ref: " + ", ".join(recovered_forecast_outcomes))
    for path in (() if args.refresh_feedback_only else inputs):
        data: dict[str, Any] | None = None
        cycle_id: str | None = None
        # The fallback executor must not race the primary one. Both append to
        # one hash chain, and two writers picking the same parent is how an
        # append-only journal forks irreversibly. A minimum age means the
        # local agent, which polls far more often, always gets first refusal;
        # the fallback only ever sees what the laptop was asleep for.
        if args.min_input_age_minutes > 0:
            age = input_age_minutes(path)
            if age is not None and age < args.min_input_age_minutes:
                print(f"{path.name}: {age:.1f} min old, leaving it to the "
                      f"primary executor")
                continue
        # Each input stands or falls on its own. Raising out of the loop
        # meant one bad file outranked every good one behind it.
        try:
            data, persisted_data, semantic_normalized = _load_execution_document(
                path,
                input_dir=Path(args.input_dir),
                records=journal.read(),
            )
            if semantic_normalized:
                print(
                    path.name + ": normalized misplaced semantic source "
                    "in memory before execution"
                )
            cycle_id = str(args.cycle_id or data.get("cycle_id") or f"cycle-{path.stem}")
            if already_persisted(journal, cycle_id):
                # Re-running must not append the same cycle twice. But a file
                # REWRITTEN in place -- which is what a daily cron does when it
                # runs twice in one day -- keeps the same derived cycle_id while
                # carrying different analysis. Skipping that silently discards a
                # real cycle and prints a line that reads like success.
                previous = persisted_snapshot_id(journal.read(), cycle_id)
                current = f"{path.stem}:{input_fingerprint(data)}"
                # A receipt persisted before snapshot_id carried a fingerprint
                # has no hash to compare, so it cannot be judged either way.
                # A receipt persisted before inputs were fingerprinted has
                # nothing to compare against. That is NOT evidence the input is
                # unchanged, and treating it as such let the first real rewritten
                # input through silently -- the exact bug, surviving inside the
                # carve-out written to avoid a cosmetic failure on one legacy
                # record.
                #
                # Cannot-verify-it-is-the-same is not it-is-the-same, the same
                # distinction as unknown-is-not-zero and silence-is-not-a-denial
                # elsewhere here.
                comparable = previous is not None and ":" in previous
                if previous is None or not comparable:
                    raise ValueError(
                        f"cannot_verify_input_unchanged:{path.name}: cycle {cycle_id} was "
                        f"persisted before inputs were fingerprinted, so this file cannot be "
                        f"shown to be the same one. Give this cycle its own cycle_id."
                    )
                if previous != current:
                    raise ValueError(
                        f"input_changed_after_persist:{path.name}: cycle {cycle_id} was "
                        f"persisted from different content. Give this cycle its own "
                        f"cycle_id (or filename) rather than overwriting the previous one."
                    )
                receipt = next(
                    (
                        record.get("payload")
                        for record in journal.read()
                        if record.get("record_type") == "cycle_receipt"
                        and isinstance(record.get("payload"), Mapping)
                        and record["payload"].get("cycle_id") == cycle_id
                    ),
                    None,
                )
                if not isinstance(receipt, Mapping):
                    raise ValueError(
                        f"persisted_receipt_payload_missing:{cycle_id}"
                    )
                finalization_id = finalization_record_id(cycle_id)
                has_finalization = any(
                    record.get("record_id") == finalization_id
                    for record in journal.read()
                )
                requires_finalization = (
                    receipt.get("finalization_schema_version") == 1
                )
                if not requires_finalization:
                    pass
                elif has_finalization:
                    # The original successful run admitted this input
                    # through admit_with_quarantine before persisting
                    # anything, so when that quarantined something (e.g.
                    # a deselected agenda candidate, a dropped decision
                    # section), the persisted records -- including the
                    # finalization record's "input" hash -- were computed
                    # from the QUARANTINED data, never the raw file.
                    # Recovering a still-incomplete cycle by re-persisting
                    # from the raw, un-admitted `data` loaded above then
                    # recomputes a different hash and trips
                    # cycle_finalization_payload_mismatch (or a
                    # tool_provenance/forecast_assessment payload
                    # mismatch) forever, even though the accepted input
                    # never changed (#416).
                    #
                    # The overwhelming majority of already-finalized
                    # cycles need no reconstruction at all: raw `data` IS
                    # what was persisted (nothing was quarantined, or
                    # nothing persist-time cares about was). Recomputing
                    # every retry's `data` via admission_policy's
                    # cutover-gated quarantine replay regardless of
                    # whether it was ever needed changed what dozens of
                    # untouched historical cycles recompute too -- a
                    # found-in-production-replay regression. So the raw
                    # path runs FIRST, unchanged, exactly as before; only
                    # on an actual mismatch does a second attempt replay
                    # the receipt's own recorded quarantine actions
                    # (rather than re-running admission, which could
                    # refuse on unrelated journal state that accrued
                    # since) to deterministically reconstruct the exact
                    # data already committed.
                    #
                    # Neither of those covers a cycle whose finalization
                    # was itself written by a PRIOR run_one pass under the
                    # CURRENT admission_policy rules (e.g. this receipt
                    # predates a quarantine-cutover and never ran
                    # admit_with_quarantine at all, so there is no
                    # recorded quarantine to replay, yet the first
                    # finalization-writing pass re-admitted through
                    # run_one and persisted that). A third attempt
                    # reproduces exactly that: re-running the CURRENT
                    # admission on the raw data, the same call run_one
                    # makes before persisting anything. If admission
                    # refuses or this also mismatches, the original
                    # exception from the first attempt is what surfaces
                    # -- not a new one -- since it is the one closest to
                    # the ground truth of what is actually missing.
                    #
                    # That third attempt validates against the WHOLE
                    # current journal and clock, so a record appended
                    # after the finalization (e.g. an opportunity event
                    # resolving a question one agenda candidate targeted)
                    # changes what it quarantines and the hash with it:
                    # one accepted cycle passed for days
                    # and then failed every pass from 2026-11-01. A fourth
                    # attempt re-admits against the journal prefix and
                    # time the finalizing pass admitted at, and is used
                    # only when its hash equals the recorded one.
                    def _persist_recovery_effects(candidate: dict[str, Any]) -> None:
                        persist_mutation_proposal(
                            candidate,
                            journal,
                            receipt,
                        )
                        if (
                            receipt.get("evidence_completeness")
                            != "partial"
                        ):
                            persist_tool_provenance(
                                candidate,
                                journal,
                                receipt,
                            )
                        persist_forecast_assessment(
                            candidate,
                            journal,
                            receipt,
                        )
                        persist_evaluation_record(
                            candidate,
                            journal,
                            receipt,
                        )
                        verify_learning_disposition_shape(
                            candidate,
                            journal,
                            receipt,
                        )
                        persist_cycle_finalization(
                            candidate,
                            journal,
                            receipt,
                            input_name=path.name,
                            required_record_types=(
                                required_finalization_record_types(
                                    candidate,
                                    receipt,
                                    journal.read(),
                                )
                            ),
                        )

                    try:
                        _persist_recovery_effects(data)
                    except ValueError as original_mismatch:
                        reconstructed = normalize_opportunity_research_state_shape(
                            data,
                        )
                        recorded_quarantine_errors = [
                            str(row["error"])
                            for row in (
                                receipt.get("admission_quarantine") or ()
                            )
                            if isinstance(row, Mapping) and row.get("error")
                        ]
                        if recorded_quarantine_errors:
                            reconstructed, _ = quarantine_quality_errors(
                                reconstructed, recorded_quarantine_errors,
                            )
                        try:
                            _persist_recovery_effects(reconstructed)
                        except ValueError:
                            try:
                                admitted = _admit_host_input(
                                    path, journal, data, persisted_data,
                                )
                            except Exception:
                                admitted = None
                            readmitted = None
                            if admitted is not None and not admitted.refused:
                                try:
                                    _persist_recovery_effects(admitted.data)
                                    readmitted = admitted.data
                                except ValueError:
                                    readmitted = None
                            if readmitted is None:
                                readmitted = _readmit_as_finalized(
                                    path,
                                    journal,
                                    data,
                                    persisted_data,
                                    cycle_id=cycle_id,
                                )
                                if readmitted is None:
                                    raise original_mismatch from None
                                try:
                                    _persist_recovery_effects(readmitted)
                                except ValueError:
                                    raise original_mismatch from None
                            reconstructed = readmitted
                        data = reconstructed
                else:
                    run_one(
                        path,
                        journal,
                        cycle_id=cycle_id,
                        allow_candidate_execution=(
                            args.allow_candidate_execution
                        ),
                        **executor_kwargs,
                    )
                    print(
                        f"{path.name}: recovered incomplete finalization "
                        f"for {cycle_id}"
                    )
                print(f"{path.name}: already persisted as {cycle_id}, skipping")
                skipped.append(path.name)
                continue
            final_reason = final_refusals.get(_refusal_record_id(path))
            if final_reason is not None:
                refusals.append({"input": path.name, "reason": final_reason,
                                 "first_seen_this_pass": False})
                print(f"{path.name}: REFUSED (already recorded, before the "
                      f"current Gate window) {final_reason}")
                continue
            receipt = run_one(path, journal, cycle_id=cycle_id,
                              allow_candidate_execution=args.allow_candidate_execution,
                              **executor_kwargs)
            ran += 1
            accepted.append({"input": path.name, "cycle_id": receipt["cycle_id"],
                             "status": receipt["status"],
                             "decision_status": receipt["decision_status"]})
            print(f"{path.name}: persisted {receipt['cycle_id']} "
                  f"status={receipt['status']} decision={receipt['decision_status']}")
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
            previous = (
                persisted_snapshot_id(journal.read(), cycle_id)
                if cycle_id is not None
                else None
            )
            current = (
                f"{path.stem}:{input_fingerprint(data)}"
                if isinstance(data, Mapping)
                else None
            )
            if previous is not None and previous == current:
                reason = f"{type(error).__name__}: {error}"
                incomplete += 1
                incomplete_executions.append({
                    "input": path.name,
                    "cycle_id": cycle_id,
                    "reason": reason,
                })
                print(f"{path.name}: INCOMPLETE {reason}")
                continue
            # Refused, recorded, and the pass continues. The record is the
            # feedback channel back to the host, which cannot read a
            # terminal; the non-zero exit is the alert to the operator, who
            # can.
            reason = f"{type(error).__name__}: {error}"
            # record_refusal reports whether this content was already refused.
            # A file the host cannot or will not fix sits here forever, and
            # counting it every hour made the exit code a constant alarm,
            # which is the same as no alarm. Only a refusal nobody has seen
            # before is news; the rest is still printed and still in the
            # journal, it simply does not re-raise the alert.
            is_new = record_refusal(
                journal,
                path,
                reason,
                pass_id=pass_id,
                corrects_candidate_id=(
                    data.get("corrects_candidate_id")
                    if isinstance(data, Mapping)
                    else None
                ),
                corrects_candidate_id_declared=(
                    isinstance(data, Mapping)
                    and "corrects_candidate_id" in data
                ),
            )
            refusals.append({"input": path.name, "reason": reason,
                             "first_seen_this_pass": is_new})
            if is_new:
                refused += 1
            print(f"{path.name}: REFUSED{'' if is_new else ' (already recorded)'} "
                  f"{reason}")
            continue
    backfill_inputs = [] if incomplete else inputs
    backfilled_memory = backfill_research_memory(backfill_inputs, journal)
    if backfilled_memory:
        print(
            f"backfilled {backfilled_memory} research memory record(s) "
            "from accepted inputs")
    backfilled_opportunities = backfill_opportunity_events(
        backfill_inputs,
        journal,
    )
    if backfilled_opportunities:
        print(
            f"backfilled {backfilled_opportunities} opportunity event(s) "
            "from accepted inputs")
    backfilled_forecasts = backfill_forecast_registrations(
        backfill_inputs,
        journal,
        all_records=journal.read(),
    )
    if backfilled_forecasts:
        print(
            f"backfilled {backfilled_forecasts} forecast record(s) "
            "from accepted inputs")
    backfilled_forecast_outcomes = backfill_forecast_outcomes(
        backfill_inputs,
        journal,
        all_records=journal.read(),
    )
    if backfilled_forecast_outcomes:
        print(
            "backfilled "
            f"{backfilled_forecast_outcomes} forecast outcome record(s) "
            "from accepted inputs")
    backfilled_instruction_reconciliations = (
        backfill_instruction_reconciliations(
            backfill_inputs,
            journal,
            all_records=journal.read(),
        )
    )
    if backfilled_instruction_reconciliations:
        print(
            "backfilled "
            f"{backfilled_instruction_reconciliations} instruction "
            "reconciliation record(s) from accepted inputs")
    backfilled_disputes = backfill_adversarial_disputes(
        backfill_inputs, journal)
    if backfilled_disputes:
        print(
            f"backfilled {backfilled_disputes} adversarial dispute "
            "record(s) from accepted inputs")
    # #416 Phase 2a: score matured sec_xbrl forecasts from SEC filings once
    # per executor pass, after every cycle is processed and before FEEDBACK
    # is generated so FEEDBACK reflects the resolutions. Never part of
    # admission or replay; disabled by SOVEREIGN_FORECAST_RESOLVER=0 and,
    # by default, for every runner except the local primary executor.
    if not args.refresh_feedback_only:
        from .forecast_resolver import run_executor_pass
        run_executor_pass(journal, executor_origin=args.executor_origin)
        # runtime/self_set_goals.py: close Mac-graded goals whose deadline
        # passed, from the journal as it stood at the deadline. Appends
        # nothing before the first such goal exists.
        from .self_set_goals import persist_goal_grades
        try:
            goal_grades = persist_goal_grades(
                journal, now=datetime.now(timezone.utc))
        except Exception as error:  # noqa: BLE001 - grading must not sink the pass
            print(f"goal grading: {type(error).__name__}: {error}")
        else:
            if goal_grades["created"]:
                print(f"graded {len(goal_grades['created'])} goal(s): "
                      + ", ".join(goal_grades["created"]))
            for record_id in goal_grades["conflicts"]:
                print(f"goal grading: CONFLICT {record_id}; existing record "
                      "differs, refused to rewrite")
    # #416 Phase 2b: evaluation outcomes are later facts. Appended after
    # every cycle is finalized and every outcome is persisted, caused by the
    # evaluation record, so no finalization manifest changes. Skipped, like
    # the backfills, while a cycle is incomplete.
    if not incomplete:
        evaluation_outcomes = persist_evaluation_outcomes(journal)
        if evaluation_outcomes["created"]:
            print(
                f"appended {len(evaluation_outcomes['created'])} "
                "evaluation outcome record(s)")
        for record_id in evaluation_outcomes["late_measurements"]:
            print(
                f"evaluation_outcomes: {record_id} stays unmeasured; its "
                "forecast was measured after the window closed")
        for record_id in evaluation_outcomes["conflicts"]:
            print(
                f"evaluation_outcomes: CONFLICT {record_id}; existing "
                "record differs, refused to rewrite")
        # #416 Phase 5: advisory checks of operator-approved rules, appended
        # the same way. Nothing is written until a rule is approved.
        from .decision_rules import persist_rule_checks
        rule_checks = persist_rule_checks(
            journal, profile_root=Path(args.input_dir).resolve().parent)
        if rule_checks["created"]:
            print(
                f"appended {len(rule_checks['created'])} rule check "
                "record(s)")
        for record_id in rule_checks["conflicts"]:
            print(
                f"rule_checks: CONFLICT {record_id}; existing record "
                "differs, refused to rewrite")
        for warning in rule_checks["warnings"][:5]:
            print(f"rule_checks: {warning}")
        # Stage 4 prospective shadow of proposed rules, appended the same way
        # for decisions from RULE_SHADOW_START. It binds nothing.
        from .decision_rules import persist_rule_shadows
        rule_shadows = persist_rule_shadows(
            journal, profile_root=Path(args.input_dir).resolve().parent)
        if rule_shadows["created"]:
            print(
                f"appended {len(rule_shadows['created'])} rule shadow "
                "record(s)")
        for record_id in rule_shadows["conflicts"]:
            print(
                f"rule_shadows: CONFLICT {record_id}; existing record "
                "differs, refused to rewrite")
    # Advance the truncation mark after any work. It is monotonic, so this
    # cannot launder a truncation by running afterwards; it only ever records
    # that the journal has been at least this long.
    from .high_water import update_mark
    update_mark(journal.read(), journal_path.parent)

    # Written every pass, including a clean one, so the host can always tell
    # the difference between "my last input was accepted" and "the runner has
    # not run since I committed". A file that only appears on failure is
    # indistinguishable from a stale one.
    from .recommendations import summarise
    from .reliability import operational_reliability
    from .decision_outcomes import summarise as outcome_summary
    from .decision_cards import (
        load_dispositions, load_instruction_answers,
        summarise_with_epoch_cards,
    )
    from .instruction_chain import CandidateArchives
    from .calibration_dataset import empirical_calibration_summary
    from .calibration_forecasts import (
        calibration_summary, default_event_history,
    )
    from .delivery_acceptance import acceptance_status
    from .governance import summarise_goal_attribution, summarise_goals
    from .self_set_goals import with_mac_grading
    from .belief_updates import summarise as belief_update_summary
    from .lessons import summarise as lesson_summary
    from .decision_rules import summarise as rules_summary
    from .memory import (
        active_memory,
        latest_distillation_evaluation,
        research_memory,
    )
    from .market_sessions import latest_market_sessions
    from .theses import summarise as thesis_summary
    from .thesis_premises import calibration as premise_calibration
    from .strategy_coverage import (
        candidates_for, coverage, load_accepted_inputs, open_experiments,
        recent_reasoning, research_agenda_summary, source_coverage)
    from .research_tree import load_all_accepted_inputs, research_tree_summary
    from .tool_inventory import tool_inventory_feedback
    records = journal.read()
    recent_inputs, recent_input_selection = load_accepted_inputs(
        args.input_dir, records)
    all_accepted_inputs = load_all_accepted_inputs(args.input_dir, records)
    # Results calendar (runtime/results_calendar.py): last and next results
    # per held name from SEC, IR calendars and accepted host research,
    # journaled on change before FEEDBACK and NEXT_RUN read the theses.
    # Mac primary only, never in a FEEDBACK-only refresh; never fatal.
    if not args.refresh_feedback_only:
        from .results_calendar import run_executor_pass as results_pass
        calendar_report = results_pass(
            journal, executor_origin=args.executor_origin,
            canonical_journal=args.journal is None,
            accepted_inputs=all_accepted_inputs)
        if calendar_report and calendar_report.get("written"):
            records = journal.read()
        # Thesis scores (runtime/thesis_scores.py): where the price landed
        # against each thesis band after results, once per version and
        # results date. Mac primary only; no network; never fatal.
        from .thesis_scores import run_executor_pass as thesis_score_pass
        if thesis_score_pass(
                journal, executor_origin=args.executor_origin,
                canonical_journal=args.journal is None):
            records = journal.read()
    profile_directory = Path(args.input_dir).resolve().parent
    # Read-only: refused and pending candidates name the real creator of an
    # instruction and the broker effects of a failed publication.
    candidate_archives = CandidateArchives(profile_directory / "host_staging")
    active_incidents = get_active_incidents(records)

    # Replay all historical records chronologically to catch transient failures
    # Determine now for consistent stale/future annotations
    observed_now = datetime.now(timezone.utc)
    
    # Projections below run through _projection: one that raises becomes an
    # unavailable section named in FEEDBACK projection_errors, and the pass
    # still writes FEEDBACK and NEXT_RUN. Left unwrapped on purpose: the
    # accepted-input loaders above (every section would read as empty),
    # get_active_incidents, research_inbox_summary and
    # persist_worker_projection (admission binds worker leads to the
    # persisted projection, runtime/worker_projection.py), and the template
    # cutover flags (operator configuration and the clock, no host data).
    projection_errors: list[dict[str, str]] = []

    def projection(section: str, build: Any, default: Any = _UNAVAILABLE):
        return _projection(projection_errors, section, build, default)

    def replay_worker_incidents() -> tuple[dict[str, Any], list[Any]]:
        worker_records = research_inbox_all_records_by_worker(
            profile_directory, now=observed_now)
        known_ids = get_known_incident_ids(records)
        active_ids = set(active_incidents.keys())
        events = replay_worker_incidents_from_records(
            worker_records,
            known_incident_ids=known_ids,
            active_incident_ids=active_ids,
            active_incidents=active_incidents,
        )
        # Apply stale detection only to latest records (not historical)
        events = apply_stale_detection_latest_only(
            worker_records,
            active_incidents,
            events,
        )
        return worker_records, events

    # A replay that raises appends no incident this pass, so the projection
    # below reads the incidents the journal already holds.
    worker_records, events = projection(
        "worker_incident_replay", replay_worker_incidents, ({}, []))

    for event in events:
        if event["event_type"] == "open":
            journal.append_idempotent(
                record_id=event["incident_id"],
                record_type="worker_health_incident",
                agent="runtime-host-cycle",
                payload=event,
            )
        elif event["event_type"] == "resolve":
            journal.append_idempotent(
                record_id=f"{event['incident_id']}:resolve",
                record_type="worker_health_incident",
                agent="runtime-host-cycle",
                payload=event,
            )
    if events:
        records = journal.read()
        active_incidents = get_active_incidents(records)
    research_inbox = research_inbox_summary(
        profile_directory,
        now=observed_now,
        active_incidents=active_incidents,
    )
    persist_worker_projection(research_inbox, journal)
    # Thesis drafts in research_inbox are journaled once (so a host
    # thesis_update can adopt one by id, replay-stably) and every recorded
    # version is rendered to theses/<SYM>.md (runtime/theses.py).
    from .theses import persist_thesis_drafts, render_theses
    if projection("thesis_drafts", lambda: persist_thesis_drafts(
            profile_directory, journal), 0):
        records = journal.read()
    projection("thesis_render", lambda: render_theses(
        records, profile_directory / "theses"), [])
    # Scan candidates (runtime/scan_candidates.py): every LEAPs-scan name,
    # ticker discovery lead and finalist panel is journaled once, so the
    # candidates view outlives the research_inbox records.
    from .scan_candidates import (
        dispositions_from_runs, persist_scan_candidates, recent_held,
        summarise as scan_candidates_summary)
    inbox_rows = [row for rows in worker_records.values() for row in rows]
    if projection("scan_candidates_journal", lambda: persist_scan_candidates(
            inbox_rows, journal, now=observed_now), 0):
        records = journal.read()
    worker_ceremony_retired = worker_ceremony_template_retired(
        observed_now, profile_root=profile_directory,
    )
    research_agenda_retired = research_agenda_template_retired(
        observed_now, profile_root=profile_directory,
    )
    compact_stage_template = compact_stage_template_enabled(
        observed_now, profile_root=profile_directory,
    )
    market_scout_retired = market_scout_template_retired(
        observed_now, profile_root=profile_directory,
    )
    learning_dispositions_sparse = learning_dispositions_template_sparse(
        observed_now, profile_root=profile_directory,
    )
    worker_lead_test = projection(
        "worker_lead_test",
        lambda: compute_worker_lead_test_status(
            records,
            projected=[
                row for row in research_inbox.get("items", ())
                if isinstance(row, Mapping)
            ],
            retired=worker_ceremony_retired,
        ),
    )
    from .next_candidate_template import (
        build_next_candidate_template,
        build_next_work_template,
    )
    from .candidate_agenda_cutover import candidate_agenda_delta_applies
    next_candidate_template = projection(
        "next_candidate_template",
        lambda: build_next_candidate_template(
            records,
            research_inbox=research_inbox,
            profile_root=profile_root_for_journal(journal.path),
            worker_lead_test=worker_lead_test,
            worker_ceremony_retired=worker_ceremony_retired,
            research_agenda_retired=research_agenda_retired,
            compact_stage_status=compact_stage_template,
            market_scout_retired=market_scout_retired,
            learning_dispositions_sparse=learning_dispositions_sparse,
            candidate_agenda_delta=candidate_agenda_delta_applies(
                {"as_of": observed_now.isoformat()}, profile_root=profile_directory,
            ),
            reopen_links=reopen_links_published(observed_now),
            preflight=host_preflight(
                observed_now.isoformat(),
                compact_stage_status=compact_stage_template,
            ),
        ),
    )
    next_work_template = projection(
        "next_work_template",
        lambda: build_next_work_template(records, profile_root=profile_directory),
    )
    from .repair_work import repair_plans
    repair_work = projection(
        "repair",
        lambda: repair_plans(profile_directory, records=records, now=observed_now),
        [],
    )

    # Passing strikes (runtime/passing_strikes.py, DQ4): per name with a
    # recorded thesis, the strikes of the newest accepted chain read that
    # pass under it, derived every pass and never stored. FEEDBACK theses,
    # the decision ledger rows and their cards show the line.
    from .passing_strikes import (
        annotate_cards as passing_cards, annotate_ledger as passing_ledger,
        derive as derive_passing,
    )
    passing_strikes = projection("passing_strikes", lambda: derive_passing(
        records, now=observed_now, accepted_inputs=all_accepted_inputs,
        profile_root=profile_directory), {})

    # Every card's epochs, for NEXT_RUN fill_observations (L51); empty when
    # the cards fail, then the rows name their epoch only.
    epoch_cards: dict[tuple[str, str], dict[str, Any]] = {}
    # Every card and its cycles, for the decision ledger below.
    ledger_inputs: dict[str, Any] = {}
    ledger_answers: list[dict[str, Any]] = []

    def build_decision_cards() -> dict[str, Any]:
        operator_dispositions, disposition_warnings = load_dispositions(
            profile_directory / "operator" / "dispositions.jsonl"
        )
        if disposition_warnings:
            print(
                f"{len(disposition_warnings)} malformed operator disposition "
                "line(s) skipped: " + "; ".join(disposition_warnings[:5])
            )
        instruction_answers, answer_warnings = load_instruction_answers(
            profile_directory / "operator" / "instruction_answers.jsonl"
        )
        if answer_warnings:
            print(
                f"{len(answer_warnings)} malformed operator instruction "
                "answer line(s) skipped: " + "; ".join(answer_warnings[:5])
            )
        summary, cards_by_epoch = summarise_with_epoch_cards(
            records, dispositions=operator_dispositions,
            instruction_answers=instruction_answers,
            provenance=candidate_archives, ledger=ledger_inputs,
        )
        ledger_answers.extend(instruction_answers)
        epoch_cards.update(cards_by_epoch)
        return summary

    decision_cards = projection("decision_cards", build_decision_cards)

    def build_decision_ledger() -> dict[str, Any]:
        """runtime/decision_ledger.py: the operator's verdict on every
        decision card, from the cards built above."""
        from .decision_ledger import (
            DecisionCardsUnavailable, StagingSources, ledger_rows,
            monthly_mark_status, summarise as ledger_summary,
        )
        from .thesis_scores import summarise as thesis_score_summary
        if "cards" not in ledger_inputs:
            raise DecisionCardsUnavailable()
        rows = ledger_rows(
            ledger_inputs["cards"], records,
            card_cycles=ledger_inputs["card_cycles"],
            instruction_answers=ledger_answers,
            sources=StagingSources(profile_directory,
                                   accepted_inputs=all_accepted_inputs,
                                   archives=candidate_archives))
        ledger_inputs["rows"] = passing_ledger(rows, passing_strikes)
        return ledger_summary(
            rows, now=observed_now,
            thesis_scores=thesis_score_summary(records, now=observed_now),
            monthly_mark=monthly_mark_status(private_state_dir(
                args.executor_origin,
                canonical_journal=args.journal is None)))

    decision_ledger = projection("decision_ledger", build_decision_ledger)
    from .decision_cards import MAX_FEEDBACK_BYTES as CARDS_MAX_BYTES
    projection("passing_strikes_cards", lambda: passing_cards(
        decision_cards, ledger_inputs.get("rows", ()), passing_strikes,
        max_bytes=CARDS_MAX_BYTES), None)

    def build_active_memory() -> dict[str, Any]:
        items = active_memory(records)
        return {"count": len(items), "items": items}

    feedback_sections = {
        "open_recommendations": lambda: summarise(
            records, provenance=candidate_archives),
        "strategy_coverage": lambda: coverage(recent_inputs),
        "source_coverage": lambda: source_coverage(recent_inputs),
        "recent_reasoning": lambda: recent_reasoning(recent_inputs),
        "decision_repetition": lambda: decision_repetition_feedback(records),
        "research_agenda": lambda: research_agenda_summary(
            recent_inputs, template_retired=research_agenda_retired,
        ),
        "research_tree": lambda: research_tree_summary(all_accepted_inputs),
        "market_scout": lambda: market_scout_summary(
            records, template_retired=market_scout_retired,
        ),
        "candidate_registry": lambda: candidate_registry_summary(records),
        # A name the broker statement settled an assignment or exercise
        # for says so on its items (runtime/book_events.py settled_events).
        "opportunity_ledger": lambda: with_broker_settled(
            opportunity_ledger_summary(records),
            settled_events_of(records)),
        "forecast_ledger": lambda: forecast_ledger_summary(records),
        "forecast_assessment": lambda: forecast_assessment_summary(records),
        "evaluation_summary": lambda: evaluation_summary(records),
        "forecast_outcomes": lambda: forecast_outcome_summary(records),
        "forecast_calibration": lambda: calibration_summary(
            records, profile_root=profile_directory, now=observed_now,
            event_history=default_event_history()),
        "instruction_reconciliation": lambda: (
            instruction_reconciliation_summary(records)),
        "instruction_expiry": lambda: instruction_expiry_summary(
            records,
            latest_input=(
                recent_inputs[-1] if recent_inputs else None
            ),
            recent_inputs=recent_inputs,
        ),
        "empirical_calibration": lambda: {
            **empirical_calibration_summary(records),
            "thesis_premises": premise_calibration(records),
        },
        "research_value_census": lambda: research_value_census(records),
        "worker_research_adoption": lambda: worker_research_adoption_summary(
            records,
            ceremony_retired=worker_ceremony_retired,
        ),
        "learning_dispositions": lambda: learning_disposition_summary(records),
        "goals": lambda: with_mac_grading(
            summarise_goals(records), records, now=observed_now),
        "goal_attribution": lambda: summarise_goal_attribution(records),
        "reliability": lambda: operational_reliability(
            records, journal_path=journal_path),
        "open_experiments": lambda: open_experiments(recent_inputs),
        "theses": lambda: thesis_summary(
            records, now=observed_now, profile_root=profile_directory,
            passing=passing_strikes),
        "scan_candidates": lambda: scan_candidates_summary(
            records, now=observed_now, inbox_records=inbox_rows,
            held=recent_held(records, all_accepted_inputs, now=observed_now),
            dispositions=dispositions_from_runs(all_accepted_inputs)),
        "decision_outcomes": lambda: outcome_summary(recent_inputs),
        "belief_updates": lambda: belief_update_summary(
            records, now=observed_now),
        "lessons": lambda: _with_standing_lessons(
            lesson_summary(records), profile_directory),
        "rules": lambda: rules_summary(records, profile_root=profile_directory),
        "research_candidates": lambda: candidates_for(recent_inputs),
        "active_memory": build_active_memory,
        "research_memory": lambda: research_memory(records),
        "memory_distillation": lambda: (
            latest_distillation_evaluation(records)),
        "mutation_proposals": lambda: mutation_proposal_summary(records),
        "tool_inventory": lambda: tool_inventory_feedback(
            records, journal_path=journal_path),
        "tool_probation": lambda: tool_probation_summary(records),
        "tool_provenance": lambda: latest_tool_provenance(records),
        "market_sessions": lambda: latest_market_sessions(records),
        "mechanical_analysis": lambda: latest_mechanical_analysis(records),
        "delivery_probes": lambda: acceptance_status(records),
        "admission": lambda: admission_feedback(records),
        # The latest reviewed day's outputs read as the operator would,
        # counts only (runtime/output_review.py; the private report with
        # each item is ops/daily_output_review.py).
        "output_review": lambda: output_review_feedback(
            records, profile_root=profile_directory, now=observed_now),
    }
    sections = {
        name: projection(name, build)
        for name, build in feedback_sections.items()
    }
    # with_refusal_corrections reads this as a join, so a failure omits it.
    refusal_corrections = projection(
        "refusal_corrections",
        lambda: refusal_correction_join(records),
        None,
    )
    # Deletions the cards recorded from archived runs' own delete and
    # read-back: a refused row resubmitting one says so.
    from .decision_cards import recorded_host_deletions
    recorded_deletions = projection(
        "recorded_deletions",
        lambda: recorded_host_deletions(ledger_inputs.get("cards") or ()),
        [])
    # The book feed (before the feedback, for its reconciliation word and
    # fill observations, which FEEDBACK carries for NEXT_RUN to point to).
    # No feed reads as a missing book: put_cash_coverage stays unknown.
    from .work_order import book_diagnostics
    book_feed = projection(
        "book_feed", lambda: book_feed_summary(
            records, instruction_cards=epoch_cards), None)
    from .risk_followthrough import summary as risk_followthrough_summary
    risk_rows = projection(
        "risk_followthrough", lambda: risk_followthrough_summary(
            state_dir=private_state_dir(
                args.executor_origin, canonical_journal=args.journal is None),
            next_run=Path(args.input_dir) / "NEXT_RUN.json",
            candidates=all_accepted_inputs, records=records,
            now=datetime.now(timezone.utc)), []) if isinstance(book_feed, dict) else []
    if isinstance(book_feed, dict):
        book_feed["risk_followthrough"] = risk_rows
    feedback = write_feedback(
        Path(args.input_dir), accepted=accepted, refusals=refusals,
        refusal_corrections=refusal_corrections,
        recorded_deletions=recorded_deletions,
        skipped=skipped, incomplete_executions=incomplete_executions,
        refresh_only=args.refresh_feedback_only,
        research_inbox=research_inbox,
        worker_lead_test=worker_lead_test,
        recent_input_selection=recent_input_selection,
        decision_cards=decision_cards,
        decision_ledger=decision_ledger,
        risk_followthrough=risk_rows,
        next_candidate_template=next_candidate_template,
        next_work_template=next_work_template,
        repair_work=repair_work,
        projection_errors=projection_errors,
        **book_diagnostics(book_feed),
        **sections)
    print(f"feedback for the host written to {feedback}")
    from .feedback_diet import load_read_model
    from .work_order import write_next_run
    # The Mac's full read model (runtime/feedback_diet.py), not the host's
    # trimmed FEEDBACK.json.
    try:
        feedback_payload = load_read_model(feedback)
    except (OSError, json.JSONDecodeError):
        feedback_payload = {}
    # Accepted cycles from the last two days, so a duty performed early in
    # its window stays done after later runs (FEEDBACK keeps only 3).
    recent_cycle_ids = [
        str(record["payload"].get("cycle_id"))
        for record in records
        if record.get("record_type") == "cycle_receipt"
        and isinstance(record.get("payload"), Mapping)
        and str(record["payload"].get("cycle_id", "")) >= (
            "cycle-" + (datetime.now(timezone.utc) - timedelta(days=2))
            .strftime("%Y%m%dT%H%M%S")
        )
    ]
    if isinstance(book_feed, dict):
        state_dir = private_state_dir(
            args.executor_origin, canonical_journal=args.journal is None)
        book_feed["call_coverage"] = projection(
            "call_coverage", lambda: call_coverage_summary(
                records, now=datetime.now(timezone.utc),
                state_dir=state_dir, archives=candidate_archives), None)
        # The Mac's roll verdict per in-the-money short option, this pass
        # (runtime/roll_verdicts.py): the roll_run duty's mac_verdicts.
        from .roll_verdicts import roll_verdicts_summary

        book_feed["roll_verdicts"] = projection(
            "roll_verdicts", lambda: roll_verdicts_summary(
                records, state_dir=state_dir,
                accepted_inputs=all_accepted_inputs,
                now=datetime.now(timezone.utc)), None)
        from .stress_close import summary as stress_close_summary

        book_feed["stress_close"] = projection(
            "stress_close", lambda: stress_close_summary(
                state_dir=state_dir,
                next_run=Path(args.input_dir) / "NEXT_RUN.json",
                accepted_inputs=all_accepted_inputs,
                now=datetime.now(timezone.utc)), None)
    def _coverage_symbols() -> list[str]:
        # Symbols only, the five largest exposures. Figures stay in the
        # book read. A missing book leaves the public results order.
        try:
            from ops.thesis_targets import held_exposure_order
            from .held_quantities import BOOK_NAME, private_root
            book = private_root() / BOOK_NAME
            return [name for name in held_exposure_order(book)[:5]
                    if isinstance(name, str)]
        except Exception:  # noqa: BLE001 - no book, no coverage list
            return []

    next_run = write_next_run(
        Path(args.input_dir), feedback=feedback_payload,
        recent_cycle_ids=recent_cycle_ids,
        book_feed=book_feed,
        accepted_inputs=recent_inputs,
        executor_origin=args.executor_origin,
        records=records,
        history_inputs=all_accepted_inputs,
        inbox_records=[
            row for rows in worker_records.values() for row in rows],
        projection_errors=projection_errors,
        coverage_order=_coverage_symbols(),
    )
    print(f"work order for the host written to {next_run}")
    if ran == 0 and not refused and not incomplete:
        print("every input was already persisted; no cycle receipt added")
    if refused or incomplete:
        # Valid cycles still ran. The non-zero exit says something was
        # refused, which is not the same as saying nothing worked.
        print(
            f"{refused} input(s) refused, "
            f"{incomplete} cycle(s) incomplete, "
            f"{ran} cycle(s) persisted"
        )
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover - module entry point
    raise SystemExit(main())
