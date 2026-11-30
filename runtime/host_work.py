"""Deterministic host-work validation and projection."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from .tool_artifacts import _credential_paths
from .schema_versions import HOST_WORK_SCHEMA_VERSION

HOST_WORK_RECEIPT_SCHEMA_VERSION = 1
_PORTABLE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,159}$")
_WORK_STATUSES = frozenset({"completed", "in_progress", "blocked"})
_DECISION_STATUSES = frozenset({"wait", "researching", "blocked"})
_DECISION_FULL_CYCLE_STATUSES = frozenset({"recommended", "experiment"})
ALLOWED_EVIDENCE_STAGE_REFS = frozenset(
    {"stage:portfolio", "stage:host_work", "stage:decision"}
)
_FULL_REVIEW_FIELDS = (
    "mutation",
    "mutation_proposals",
    "memory_distillation",
    "lessons",
    "goal_observations",
    "forecast_registrations",
    "forecast_outcomes",
    "instruction_reconciliations",
    "instruction_expiry",
    "instruction_expiry_decisions",
    "order_instruction_activity",
    "instruction_lifecycle_updates",
    "adversarial_disputes",
)


def _text(value: Any) -> str:
    return value.strip() if type(value) is str else ""


def _has_content(value: Any) -> bool:
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, Mapping):
        return bool(value)
    if isinstance(value, Sequence):
        return bool(value)
    return value not in (None, False)


def _is_portable_id(value: Any) -> bool:
    return type(value) is str and bool(_PORTABLE_ID.fullmatch(value))


def _is_nonempty_text(value: Any) -> bool:
    return type(value) is str and bool(value.strip())


def _truncate_text(value: str, limit: int) -> tuple[str, bool]:
    if len(value) <= limit:
        return value, False
    return value[:limit], True


def is_host_work(data: Mapping[str, Any]) -> bool:
    """True when input is canonical host-work schema version 5."""
    version = data.get("host_input_schema_version")
    return type(version) is int and version == HOST_WORK_SCHEMA_VERSION


def _current_finding_ids(data: Mapping[str, Any]) -> set[str]:
    return {
        _text(row.get("id"))
        for row in data.get("findings") or ()
        if isinstance(row, Mapping) and _is_nonempty_text(row.get("id"))
    }


def _evidence_ref_resolves(ref: str, current_findings: set[str]) -> bool:
    if ref in ALLOWED_EVIDENCE_STAGE_REFS:
        return True
    return (
        ref.startswith("finding:")
        and ref.removeprefix("finding:") in current_findings
    )


def evidence_ref_validity(data: Mapping[str, Any]) -> list[bool]:
    """Per-entry validity of ``host_work.evidence`` under the same rule
    ``validate_host_work`` applies with ``check_evidence=True``: a stage
    ref this focused run records, or ``finding:<id>`` naming a finding in
    this cycle. Empty when the evidence list itself is absent/malformed."""
    host_work = data.get("host_work") if isinstance(data, Mapping) else None
    evidence = host_work.get("evidence") if isinstance(host_work, Mapping) else None
    if not isinstance(evidence, list):
        return []
    current_findings = _current_finding_ids(data)
    return [
        type(item) is str and _evidence_ref_resolves(_text(item), current_findings)
        for item in evidence
    ]


def validate_host_work(
    data: Mapping[str, Any],
    *,
    records: Sequence[Mapping[str, Any]] = (),
    check_resume: bool = True,
    check_evidence: bool = True,
) -> list[str]:
    """Validate host-work payloads for focused sessions and receipts."""
    if not isinstance(data, Mapping):
        return ["host_work_schema_required"]

    errors: list[str] = []
    host_work = data.get("host_work")
    host_work_present = "host_work" in data and host_work is not None

    if not is_host_work(data):
        if host_work_present:
            return ["host_work_schema_required"]
        return []

    if not isinstance(host_work, Mapping):
        return ["host_work_required"]

    errors.extend(
        f"host_work_credential_forbidden:{path}"
        for path in sorted(_credential_paths(host_work))
    )

    schema_version = host_work.get("schema_version")
    if type(schema_version) is not int or schema_version != HOST_WORK_RECEIPT_SCHEMA_VERSION:
        errors.append("host_work_schema_version_invalid")

    work_id = host_work.get("work_id")
    if not _is_portable_id(work_id):
        errors.append("host_work_work_id_invalid")

    if not _is_nonempty_text(host_work.get("focus")):
        errors.append("host_work_focus_invalid")

    if not _is_nonempty_text(host_work.get("question")):
        errors.append("host_work_question_invalid")

    status = host_work.get("status")
    if type(status) is not str or status not in _WORK_STATUSES:
        errors.append("host_work_status_invalid")

    if not _is_nonempty_text(host_work.get("result")):
        errors.append("host_work_result_invalid")

    next_step = host_work.get("next_step")
    if isinstance(status, str) and status in {"in_progress", "blocked"}:
        if not _is_nonempty_text(next_step):
            errors.append("host_work_next_step_invalid")
    elif next_step is not None and not _is_nonempty_text(next_step):
        errors.append("host_work_next_step_invalid")

    evidence = host_work.get("evidence")
    evidence_refs = [
        _text(item) if type(item) is str else ""
        for item in evidence
    ] if isinstance(evidence, list) else []
    if not evidence_refs:
        errors.append("host_work_evidence_required")
    else:
        current_findings = _current_finding_ids(data)
        for index, ref in enumerate(evidence_refs):
            if not ref:
                errors.append(f"host_work_evidence_invalid:{index}")
                continue
            if check_evidence and not _evidence_ref_resolves(ref, current_findings):
                errors.append(f"host_work_evidence_invalid:{index}")

    blockers = host_work.get("blockers")
    blockers_list = blockers if isinstance(blockers, list) else None
    if blockers_list is None:
        errors.append("host_work_blockers_invalid")
    else:
        if not all(_is_nonempty_text(item) for item in blockers_list):
            errors.append("host_work_blockers_invalid")
        elif status == "blocked" and not blockers_list:
            errors.append("host_work_blockers_required")

    resumes_cycle_id = host_work.get("resumes_cycle_id")
    if resumes_cycle_id is not None:
        current_cycle_id = _text(data.get("cycle_id"))
        if not _is_portable_id(resumes_cycle_id) or resumes_cycle_id == current_cycle_id:
            errors.append("host_work_resume_invalid")
        elif check_resume:
            from .accepted_inputs import finalized_cycle_ids

            finalized = finalized_cycle_ids(records or ())
            if resumes_cycle_id not in finalized:
                errors.append("host_work_resume_invalid")
            else:
                prior_payload = None
                for record in records or ():
                    if record.get("record_type") != "cycle_receipt":
                        continue
                    payload = record.get("payload")
                    if not isinstance(payload, Mapping):
                        continue
                    if _text(payload.get("cycle_id")) == _text(resumes_cycle_id):
                        prior_payload = payload
                        break
                prior_host_work = (
                    prior_payload.get("host_work")
                    if isinstance(prior_payload, Mapping)
                    else None
                )
                if not isinstance(prior_host_work, Mapping):
                    errors.append("host_work_resume_invalid")
                elif _text(prior_host_work.get("work_id")) != _text(work_id):
                    errors.append("host_work_resume_invalid")

    decision = data.get("decision")
    if isinstance(decision, Mapping):
        decision_status = decision.get("status")
        if type(decision_status) is not str:
            errors.append("host_work_decision_invalid_status")
        elif decision_status in _DECISION_FULL_CYCLE_STATUSES:
            errors.append("host_work_decision_requires_full_cycle")
        elif decision_status not in _DECISION_STATUSES:
            errors.append("host_work_decision_invalid_status")
        elif not _is_nonempty_text(decision.get("rationale")):
            errors.append("host_work_decision_rationale_required")
    elif "decision" in data and decision is not None:
        errors.append("host_work_decision_invalid")

    for field in _FULL_REVIEW_FIELDS:
        if field in data and _has_content(data.get(field)):
            errors.append(f"host_work_full_review_required:{field}")

    learning = data.get("learning_stage_dispositions")
    if _has_content(learning):
        if isinstance(learning, list) and all(
            isinstance(row, Mapping)
            and row.get("disposition") == "no_change"
            and not _has_content(row.get("artifact_refs"))
            for row in learning
        ):
            errors.append("focused_learning_metadata_not_processed")
        else:
            errors.append("host_work_full_review_required:learning_stage_dispositions")
    workers = data.get("worker_research_dispositions")
    if _has_content(workers):
        errors.append("focused_worker_metadata_not_processed")
    for field, value in (
        ("learning_stage_dispositions", learning),
        ("worker_research_dispositions", workers),
    ):
        errors.extend(
            f"host_work_credential_forbidden:/{field}{path}"
            for path in sorted(_credential_paths(value))
        )
    return errors


def research_delivery(
    data: Mapping[str, Any],
    *,
    warnings: Sequence[Any] = (),
    quarantine: Sequence[Any] = (),
) -> dict[str, Any]:
    """Mechanical preservation report for warnings and quarantines."""
    host_work = data.get("host_work") if isinstance(data, Mapping) else None
    host_reported_work_status = (
        _text(host_work.get("status"))
        if isinstance(host_work, Mapping)
        else None
    ) or None
    warning_items = [
        item if type(item) is str else str(item)
        for item in warnings or ()
    ]
    quarantine_actions = []
    for row in quarantine or ():
        if isinstance(row, Mapping):
            action = row.get("action")
            quarantine_actions.append(action if type(action) is str else str(action))
        else:
            quarantine_actions.append(row if type(row) is str else str(row))
    affected: list[str] = []
    seen: set[str] = set()
    for item in [*warning_items, *quarantine_actions]:
        if item not in seen:
            seen.add(item)
            affected.append(item)
    status = (
        "degraded"
        if any(action.startswith("dropped:") for action in quarantine_actions)
        else "retained"
        if isinstance(host_work, Mapping)
        else "unverified"
    )
    content_changed = any(
        action.startswith(("dropped:", "synced:", "repaired:"))
        for action in quarantine_actions
    )
    shown = [item[:300] for item in affected[:20]]
    explanation = (
        "Mechanical preservation only; retained does NOT prove research "
        "truth/coverage."
    )
    report: dict[str, Any] = {
        "status": status,
        "host_reported_work_status": host_reported_work_status,
        "warning_count": len(warning_items),
        "content_changed": content_changed,
        "affected": shown,
        "affected_not_shown": max(0, len(affected) - len(shown)),
        "affected_truncated": any(len(item) > 300 for item in affected[:20]),
        "explanation": explanation,
    }
    return report


def latest_host_work(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Project latest finalized host work for feedback."""
    from .accepted_inputs import finalized_cycle_ids

    finalized = finalized_cycle_ids(records or ())
    latest_record: Mapping[str, Any] | None = None
    latest_payload: Mapping[str, Any] | None = None
    for record in records or ():
        if record.get("record_type") != "cycle_receipt":
            continue
        payload = record.get("payload")
        if not isinstance(payload, Mapping):
            continue
        if not is_host_work(payload):
            continue
        cycle_id = _text(payload.get("cycle_id"))
        if not cycle_id or cycle_id not in finalized:
            continue
        if validate_host_work(
            payload,
            records=records,
            check_resume=False,
            check_evidence=False,
        ):
            continue
        host_work = payload.get("host_work")
        if not isinstance(host_work, Mapping):
            continue
        latest_record = record
        latest_payload = payload

    if latest_record is None or latest_payload is None:
        return {"available": False, "latest": None}

    host_work = latest_payload["host_work"]
    result_text = _text(host_work.get("result"))
    next_step_value = host_work.get("next_step")
    next_step_text = _text(next_step_value) if next_step_value is not None else None
    truncated_fields: list[str] = []
    result_output, result_truncated = _truncate_text(result_text, 1200)
    if result_truncated:
        truncated_fields.append("result")
    if next_step_text is None:
        next_step_output = None
    else:
        next_step_output, next_step_truncated = _truncate_text(next_step_text, 600)
        if next_step_truncated:
            truncated_fields.append("next_step")

    latest = {
        "cycle_id": _text(latest_payload.get("cycle_id")),
        "receipt_record_id": _text(latest_record.get("record_id")),
        "finalized": True,
        "work_id": _text(host_work.get("work_id")),
        "focus": _text(host_work.get("focus")),
        "question": _text(host_work.get("question")),
        "status": _text(host_work.get("status")),
        "result": result_output,
        "next_step": next_step_output,
        "blockers": list(host_work.get("blockers") or []),
        "evidence": list(host_work.get("evidence") or []),
        "resumes_cycle_id": host_work.get("resumes_cycle_id"),
        "source": "host_authored",
        "research_delivery": latest_payload.get("research_delivery"),
        "truncated_fields": truncated_fields,
    }
    host_metadata = latest_payload.get("host")
    input_name = host_metadata.get("input") if isinstance(host_metadata, Mapping) else None
    latest["canonical_input"] = (
        f"host_input/{input_name}"
        if isinstance(input_name, str) and input_name.endswith(".json")
        and "/" not in input_name and "\\" not in input_name
        else None
    )
    for field, limit in (("focus", 400), ("question", 800)):
        latest[field], truncated = _truncate_text(latest[field], limit)
        if truncated:
            truncated_fields.append(field)
    for field, count, limit in (("blockers", 5, 300), ("evidence", 8, 240)):
        values = latest[field]
        latest[field] = [value[:limit] for value in values[:count]]
        if len(values) > count or any(len(value) > limit for value in values[:count]):
            truncated_fields.append(field)
    return {
        "available": True,
        "latest": latest,
        "instruction": (
"Host chooses next useful job; resume or change focus with a "
            "reason; this is not a ranking/schedule. To resume, keep "
            "the same work_id and set resumes_cycle_id to that "
            "finalized cycle; for new work, use a new work_id and "
            "resumes_cycle_id null."
        ),
    }
