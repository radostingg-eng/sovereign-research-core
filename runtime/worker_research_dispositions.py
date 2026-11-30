"""Validate and persist host dispositions for projected worker research."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Sequence

from .accepted_inputs import FEEDBACK_RECEIPT_STATUSES, finalized_cycle_ids
from .audit_store import AuditJournal
from .cycle_receipt import validate_audit_receipt_record
from .operator_switches import switch_on
from .opportunity_ledger import _current_state, _fold
from .research_inbox import load_inbox_record, research_inbox_summary
from .timestamps import effective_as_of, parse_iso_timestamp
from .worker_projection import load_worker_projection

# Protocol v2 slice 1 (docs/PROTOCOL_V2.md). For a cycle whose effective
# as_of is strictly after this instant, worker_research_dispositions,
# worker_lead_test and worker_research_projection_id are optional: absent
# means no warning and no required records, present is validated as before.
# The optional worker_leads_used list replaces them. Every pass re-admits
# not-yet-finalized history, so a pre-cutover cycle keeps today's rules
# exactly (same gate shape as admission_policy's *_EFFECTIVE_AT cutovers).
WORKER_CEREMONY_RETIRED_EFFECTIVE_AT = "2026-10-29T00:00:00Z"
# The FEEDBACK template keeps asking for the ceremony until the operator
# turns this on after one canary run, and even then only after the cutover.
PROTOCOL_V2_SLICE1_TEMPLATE_ENV = "SOVEREIGN_PROTOCOL_V2_SLICE1_TEMPLATE"
WORKER_LEADS_USED_SCHEMA_VERSION = 1
MAX_WORKER_LEADS_USED = 12
WORKER_ADOPTION_SOURCES = ("worker_research_dispositions", "worker_leads_used")

WORKER_RESEARCH_DISPOSITION_SCHEMA_VERSION = 1
WORKER_RESEARCH_DISPOSITIONS = frozenset({
    "used_as_lead",
    "rejected",
    "deferred",
})
MAX_TEXT_CHARS = 600
MAX_EVIDENCE_REFS = 8
MAX_FEEDBACK_ROWS = 12
MAX_QUESTION_ADOPTIONS = 4
MAX_DISTILLED_TEXT_CHARS = 400
MAX_DISTILLED_ITEMS = 3
MAX_DISTILLED_FALSIFICATION_CONDITIONS = 1
MAX_ADOPTED_LEAD_FEEDBACK_ROWS = 3
WORKER_LEAD_TEST_STATUS_DEFAULT = {
    "due": False,
    "primary_record_ids": [],
    "last_tested_cycle_id": None,
}
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,159}$")
_EVIDENCE_REF = re.compile(
    r"^(?:stage|finding):[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}$"
)
_ROW_FIELDS = frozenset({
    "worker_record_id",
    "disposition",
    "evidence",
    "rationale",
    "revisit_condition",
})
_EVIDENCE_KEYS = frozenset({
    "account_orders_tool_call_id",
    "account_trades_tool_call_id",
    "caused_by",
    "evidence",
    "evidence_ids",
    "evidence_refs",
    "evidence_tool_call_ids",
    "rests_on",
    "source_refs",
    "tool_call_id",
})


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _source_observed_at(data: Mapping[str, Any]) -> str:
    context = data.get("schedule_context")
    if not isinstance(context, Mapping):
        return ""
    return _text(context.get("source_observed_at"))


def _after_worker_ceremony_cutover(observed: datetime | None) -> bool:
    # Read the module global at call time so a parity run can patch it.
    cutover = parse_iso_timestamp(WORKER_CEREMONY_RETIRED_EFFECTIVE_AT)
    return (
        observed is not None and observed.tzinfo is not None
        and cutover is not None and cutover.tzinfo is not None
        and observed > cutover
    )


def worker_ceremony_retired(data: Mapping[str, Any]) -> bool:
    """True when this cycle's effective as_of is strictly after the cutover.

    A missing or unparseable as_of stays on the pre-cutover side.
    """
    value = effective_as_of(data) if isinstance(data, Mapping) else None
    return _after_worker_ceremony_cutover(
        parse_iso_timestamp(value) if isinstance(value, str) else None
    )


def worker_ceremony_template_retired(
    now: datetime,
    *,
    environ: Mapping[str, str] | None = None,
    profile_root: Path | str | None = None,
) -> bool:
    """True when FEEDBACK should stop asking for the worker ceremony.

    Needs both the operator switch and a time after the admission cutover,
    so the template never asks a host to omit rows admission still wants.
    """
    return switch_on(
        PROTOCOL_V2_SLICE1_TEMPLATE_ENV, environ=environ, profile_root=profile_root,
    ) and _after_worker_ceremony_cutover(now)


def projected_worker_records(
    profile_root: Path | str | None,
    *,
    source_observed_at: str,
) -> list[dict[str, Any]]:
    """Rebuild the completed worker rows visible in the bounded host context."""
    if profile_root is None:
        return []
    observed_at = parse_iso_timestamp(source_observed_at)
    if observed_at is None or observed_at.utcoffset() is None:
        return []
    summary = research_inbox_summary(
        profile_root,
        now=observed_at,
    )
    return [
        dict(row)
        for row in summary.get("items") or ()
        if isinstance(row, Mapping)
        and row.get("status") == "completed"
        and _text(row.get("record_id"))
    ]


def _known_worker_record_ids(
    profile_root: Path | str | None,
) -> set[str]:
    if profile_root is None:
        return set()
    root = Path(profile_root) / "research_inbox"
    ids = set()
    for path in sorted(root.glob("*/*.json")) if root.is_dir() else ():
        try:
            row = load_inbox_record(path)
        except (OSError, ValueError):
            continue
        record_id = _text(row.get("record_id"))
        if record_id:
            ids.add(record_id)
    return ids


def _decision_stage_persisted(
    records: Sequence[Mapping[str, Any]],
    cycle_id: str,
) -> bool:
    decision_record_id = f"cycle-stage:{cycle_id}:decision"
    return any(
        record.get("record_id") == decision_record_id
        and record.get("record_type") == "cycle_stage"
        for record in records
    )


def _current_evidence_anchors(
    data: Mapping[str, Any],
    records: Sequence[Mapping[str, Any]] = (),
) -> dict[str, str]:
    cycle_id = _text(data.get("cycle_id"))
    anchors = {
        f"stage:{stage_id}": f"cycle-stage:{cycle_id}:{stage_id}"
        for row in data.get("cognitive_stages") or ()
        if isinstance(row, Mapping)
        and (stage_id := _text(row.get("stage_id")))
    }
    # A blocked cycle can end before its decision stage ever runs, so
    # "cycle-stage:<cycle>:decision" is never persisted (#416). Fall back to
    # the cycle receipt, which is always persisted before this is computed
    # (see run_host_cycle.run_one), rather than anchoring to a record that
    # does not exist.
    decision_id = (
        f"cycle-stage:{cycle_id}:decision"
        if _decision_stage_persisted(records, cycle_id)
        else f"cycle-receipt:{cycle_id}"
    )
    anchors.update({
        f"finding:{finding_id}": decision_id
        for row in data.get("findings") or ()
        if isinstance(row, Mapping)
        and (finding_id := _text(row.get("id")))
    })
    return anchors


def _projected_primary_ids(projected: Sequence[Mapping[str, Any]]) -> list[str]:
    return [
        _text(row.get("record_id"))
        for row in projected
        if row.get("status") == "completed"
        and _text(row.get("record_id"))
        and _text(row.get("lead_priority")) == "primary"
    ]


def _tested_worker_record_ids(
    rows: Any,
    *,
    data: Mapping[str, Any],
) -> set[str]:
    if not isinstance(rows, list):
        return set()
    anchors = _current_evidence_anchors(data)
    tested: set[str] = set()
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        if _text(row.get("disposition")) not in ("used_as_lead", "rejected"):
            continue
        evidence = row.get("evidence")
        if not isinstance(evidence, list) or not evidence:
            continue
        if all(_text(ref) in anchors for ref in evidence):
            record_id = _text(row.get("worker_record_id"))
            if record_id:
                tested.add(record_id)
    return tested


def _accepted_finalized_cycle_ids(
    records: Sequence[Mapping[str, Any]],
) -> set[str] | None:
    finalized = finalized_cycle_ids(records)
    accepted: set[str] = set()
    for record in records:
        payload = record.get("payload")
        if (
            record.get("record_type") != "cycle_receipt"
            or not isinstance(payload, Mapping)
            or payload.get("status") not in FEEDBACK_RECEIPT_STATUSES
            or validate_audit_receipt_record(record)
        ):
            continue
        cycle_id = _text(payload.get("cycle_id"))
        if (
            payload.get("finalization_schema_version") == 1
            and cycle_id not in finalized
        ):
            continue
        if cycle_id:
            accepted.add(cycle_id)
    return accepted


def _cycle_completed_at(
    records: Sequence[Mapping[str, Any]],
    cycle_id: str,
    fallback_index: int,
) -> tuple[str, int]:
    for record in records:
        payload = record.get("payload")
        if (
            record.get("record_type") == "cycle_receipt"
            and isinstance(payload, Mapping)
            and _text(payload.get("cycle_id")) == cycle_id
        ):
            return (_text(payload.get("completed_at")), fallback_index)
    return ("", fallback_index)


def _projection_for_dispositions(
    rows: Sequence[Mapping[str, Any]],
    records: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]] | None:
    projection_ids = {
        _text(row.get("worker_research_projection_id"))
        for row in rows
        if _text(row.get("worker_research_projection_id"))
    }
    if not projection_ids:
        return [
            {
                "record_id": _text(row.get("worker_record_id")),
                "lead_priority": "normal",
            }
            for row in rows
            if _text(row.get("worker_record_id"))
        ]
    if len(projection_ids) != 1:
        return None
    try:
        return load_worker_projection(next(iter(projection_ids)), records)
    except ValueError:
        return None


def _cycle_was_tested(
    rows: Sequence[Mapping[str, Any]],
    *,
    projected: Sequence[Mapping[str, Any]],
) -> bool:
    tested = {
        _text(row.get("worker_record_id"))
        for row in rows
        if _text(row.get("disposition")) in ("used_as_lead", "rejected")
        and row.get("evidence")
        and _text(row.get("worker_record_id"))
    }
    primary_ids = set(_projected_primary_ids(projected))
    if primary_ids:
        return bool(tested & primary_ids)
    return bool(tested)


def compute_worker_lead_test_status(
    records: Sequence[Mapping[str, Any]],
    *,
    projected: Sequence[Mapping[str, Any]] = (),
    current_cycle_id: str | None = None,
    retired: bool = False,
) -> dict[str, Any]:
    """Return whether the next projected worker-lead cycle owes a test."""
    status = dict(WORKER_LEAD_TEST_STATUS_DEFAULT)
    if retired:
        status.update({
            "primary_record_ids": [],
            "status": "retired",
            "retired_effective_at": WORKER_CEREMONY_RETIRED_EFFECTIVE_AT,
            "replacement": "worker_leads_used",
        })
        return status
    status["primary_record_ids"] = _projected_primary_ids(projected)
    accepted = _accepted_finalized_cycle_ids(records)
    if accepted is None:
        status["due"] = True
        status["history_unreadable"] = True
        return status
    rows_by_cycle: dict[str, list[Mapping[str, Any]]] = {}
    cycle_order: dict[str, int] = {}
    for index, record in enumerate(records):
        if record.get("record_type") != "worker_research_disposition":
            continue
        payload = record.get("payload")
        if not isinstance(payload, Mapping):
            status["due"] = True
            status["history_unreadable"] = True
            return status
        cycle_id = _text(payload.get("cycle_id"))
        if (
            not cycle_id
            or cycle_id == _text(current_cycle_id)
            or cycle_id not in accepted
        ):
            continue
        rows_by_cycle.setdefault(cycle_id, []).append(payload)
        cycle_order.setdefault(cycle_id, index)
    if not rows_by_cycle:
        return status
    ordered = sorted(
        rows_by_cycle,
        key=lambda cycle_id: _cycle_completed_at(
            records, cycle_id, cycle_order[cycle_id]
        ),
    )
    latest_cycle_id = ordered[-1]
    latest_rows = rows_by_cycle[latest_cycle_id]
    projected_prior = _projection_for_dispositions(latest_rows, records)
    if projected_prior is None:
        status["due"] = True
        status["history_unreadable"] = True
        return status
    if _cycle_was_tested(latest_rows, projected=projected_prior):
        status["last_tested_cycle_id"] = latest_cycle_id
        status["due"] = False
    else:
        status["due"] = True
    return status


def worker_research_finalized_verdicts(
    records: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    accepted = _accepted_finalized_cycle_ids(records) or set()
    verdicts: dict[str, dict[str, Any]] = {}
    for record in records:
        payload = record.get("payload")
        if (
            record.get("record_type") == "worker_leads_used"
            and isinstance(payload, Mapping)
            and _text(payload.get("cycle_id")) in accepted
        ):
            for lead in payload.get("leads") or ():
                record_id = (
                    _text(lead.get("worker_record_id"))
                    if isinstance(lead, Mapping)
                    else ""
                )
                if record_id:
                    verdicts[record_id] = {
                        "worker_record_id": record_id,
                        "disposition": "used_as_lead",
                        "rationale": "",
                        "evidence": [],
                        "revisit_condition": "",
                        "source": "worker_leads_used",
                    }
            continue
        if record.get("record_type") != "worker_research_disposition":
            continue
        if not isinstance(payload, Mapping):
            continue
        if _text(payload.get("cycle_id")) not in accepted:
            continue
        record_id = _text(payload.get("worker_record_id"))
        if not record_id:
            continue
        verdicts[record_id] = {
            "worker_record_id": record_id,
            "disposition": _text(payload.get("disposition")),
            "rationale": _text(payload.get("rationale")),
            "evidence": list(payload.get("evidence") or ()),
            "revisit_condition": _text(payload.get("revisit_condition")),
        }
    return verdicts


def _worker_authority_errors(
    value: Any,
    *,
    worker_ids: set[str],
    pointer: str = "",
    evidence_context: bool = False,
) -> list[str]:
    errors = []
    if isinstance(value, Mapping):
        for raw_key, child in value.items():
            key = str(raw_key)
            child_pointer = f"{pointer}/{key}"
            errors.extend(_worker_authority_errors(
                child,
                worker_ids=worker_ids,
                pointer=child_pointer,
                evidence_context=(
                    evidence_context or key in _EVIDENCE_KEYS
                ),
            ))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            errors.extend(_worker_authority_errors(
                child,
                worker_ids=worker_ids,
                pointer=f"{pointer}/{index}",
                evidence_context=evidence_context,
            ))
    elif evidence_context and _text(value) in worker_ids:
        errors.append(
            f"worker_research_record_authority_forbidden:{pointer}"
        )
    return errors


def validate_worker_research_dispositions(
    value: Any,
    *,
    data: Mapping[str, Any],
    profile_root: Path | str | None,
    records: Sequence[Mapping[str, Any]] = (),
    require_projection: bool = False,
    projection_id: Any = None,
) -> list[str]:
    if projection_id is None:
        projection_id = data.get("worker_research_projection_id")
    retired = worker_ceremony_retired(data)
    if retired and projection_id is None and (value is None or value == []):
        # Protocol v2 slice 1: absent (or the example's empty placeholder)
        # is not a finding after the cutover.
        return []
    if projection_id is not None:
        try:
            projected = load_worker_projection(projection_id, records)
        except ValueError as error:
            return [str(error)]
    else:
        projected = projected_worker_records(
            profile_root,
            source_observed_at=_source_observed_at(data),
        )
        if (
            require_projection
            and any(
                row.get("record_type") == "worker_research_projection"
                for row in records
            )
        ):
            return ["worker_research_projection_id_required"]
    projected_ids = {
        _text(row.get("record_id"))
        for row in projected
        if _text(row.get("record_id"))
    }
    if value is None:
        return (
            ["worker_research_dispositions_required"]
            if projected_ids and not retired
            else []
        )
    if not isinstance(value, list):
        return ["worker_research_dispositions_must_be_a_list"]

    errors: list[str] = []
    seen_ids: set[str] = set()
    anchors = _current_evidence_anchors(data, records)
    worker_ids = _known_worker_record_ids(profile_root) | projected_ids
    errors.extend(_worker_authority_errors(
        data,
        worker_ids=worker_ids,
    ))
    tested_ids: set[str] = set()
    for index, row in enumerate(value):
        prefix = f"worker_research_disposition_invalid:{index}"
        if not isinstance(row, Mapping):
            errors.append(f"{prefix}:object")
            continue
        if set(row) != _ROW_FIELDS:
            errors.append(f"{prefix}:fields")

        worker_record_id = _text(row.get("worker_record_id"))
        if (
            not worker_record_id
            or _SAFE_ID.fullmatch(worker_record_id) is None
        ):
            errors.append(f"{prefix}:worker_record_id")
        elif worker_record_id in seen_ids:
            errors.append(
                "worker_research_disposition_duplicate:"
                f"{worker_record_id}"
            )
        seen_ids.add(worker_record_id)

        disposition = _text(row.get("disposition"))
        if disposition not in WORKER_RESEARCH_DISPOSITIONS:
            errors.append(f"{prefix}:disposition")

        rationale = _text(row.get("rationale"))
        if not rationale or len(rationale) > MAX_TEXT_CHARS:
            errors.append(f"{prefix}:rationale")

        evidence = row.get("evidence")
        if not isinstance(evidence, list):
            errors.append(f"{prefix}:evidence")
            evidence = []
        elif (
            len(evidence) > MAX_EVIDENCE_REFS
            or len(evidence) != len(set(map(str, evidence)))
        ):
            errors.append(f"{prefix}:evidence")
        if disposition == "used_as_lead" and not evidence:
            errors.append(f"{prefix}:evidence_required")
        evidence_refs_ok = True
        for evidence_index, raw_ref in enumerate(evidence):
            ref = _text(raw_ref)
            if (
                not ref
                or _EVIDENCE_REF.fullmatch(ref) is None
                or ref not in anchors
            ):
                errors.append(
                    f"{prefix}:evidence_ref:{evidence_index}"
                )
                evidence_refs_ok = False
            if ref in worker_ids:
                errors.append(
                    f"{prefix}:worker_record_is_not_evidence:"
                    f"{evidence_index}"
                )
        if (
            disposition in ("used_as_lead", "rejected")
            and evidence
            and evidence_refs_ok
        ):
            tested_ids.add(worker_record_id)

        revisit = row.get("revisit_condition")
        if disposition == "deferred":
            if (
                not _text(revisit)
                or len(_text(revisit)) > MAX_TEXT_CHARS
            ):
                errors.append(f"{prefix}:revisit_condition")
        elif revisit is not None:
            errors.append(f"{prefix}:revisit_condition_forbidden")

    for record_id in sorted(projected_ids - seen_ids):
        errors.append(
            f"worker_research_disposition_missing:{record_id}"
        )
    for record_id in sorted(seen_ids - projected_ids):
        errors.append(
            f"worker_research_disposition_unexpected:{record_id}"
        )
    if projected_ids:
        test_status = compute_worker_lead_test_status(
            records,
            projected=projected,
            current_cycle_id=_text(data.get("cycle_id")),
        )
        if test_status.get("due"):
            primary_ids = set(test_status.get("primary_record_ids") or ())
            if primary_ids:
                if not tested_ids & primary_ids:
                    errors.append("worker_research_test_required:primary")
            elif not tested_ids:
                errors.append(
                    "worker_research_test_required:consecutive_skip"
                )
    return sorted(set(errors))


def _projection_sha256(row: Mapping[str, Any]) -> str:
    encoded = json.dumps(
        row,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _record_id(cycle_id: str, worker_record_id: str) -> str:
    return (
        f"worker-research-disposition:{cycle_id}:"
        f"{worker_record_id}"
    )


def _worker_question_adoptions(
    data: Mapping[str, Any],
    projected_row: Mapping[str, Any],
    *,
    prior_opportunities: Mapping[str, Mapping[str, Any]],
    claimed_questions: set[tuple[str, str]],
) -> tuple[list[dict[str, str]], int]:
    result = projected_row.get("result")
    if not isinstance(result, Mapping):
        return ([], 0)
    proposals: dict[str, tuple[str, str]] = {}
    suggested = _text(result.get("suggested_next_question"))
    if suggested:
        proposals[_fold(suggested)] = (
            "suggested_next_question",
            suggested,
        )
    for index, raw_question in enumerate(result.get("evidence_needed") or ()):
        question = _text(raw_question)
        if question:
            proposals.setdefault(
                _fold(question),
                (f"evidence_needed:{index}", question),
            )
    target = projected_row.get("target")
    target = target if isinstance(target, Mapping) else {}
    proposals.pop(_fold(_text(target.get("question"))), None)

    adoptions = []
    match_count = 0
    for update in data.get("opportunity_updates") or ():
        if not isinstance(update, Mapping):
            continue
        event_id = _text(update.get("event_id"))
        opportunity_id = _text(update.get("opportunity_id"))
        research_state = update.get("research_state")
        if (
            not event_id
            or not opportunity_id
            or not isinstance(research_state, Mapping)
        ):
            continue
        prior = prior_opportunities.get(opportunity_id)
        prior_state = (
            prior.get("research_state")
            if isinstance(prior, Mapping)
            else None
        )
        prior_ids = {
            _text(row.get("id"))
            for row in (
                prior_state.get("missing_information") or ()
                if isinstance(prior_state, Mapping)
                else ()
            )
            if isinstance(row, Mapping)
        }
        for row in research_state.get("missing_information") or ():
            if not isinstance(row, Mapping):
                continue
            question = _text(row.get("question"))
            proposal = proposals.get(_fold(question))
            missing_information_id = _text(row.get("id"))
            if (
                proposal is None
                or not missing_information_id
                or missing_information_id in prior_ids
                or _text(row.get("status")).casefold() != "open"
            ):
                continue
            key = (opportunity_id, missing_information_id)
            if key in claimed_questions:
                continue
            claimed_questions.add(key)
            match_count += 1
            if len(adoptions) >= MAX_QUESTION_ADOPTIONS:
                continue
            source, worker_question = proposal
            adoptions.append({
                "opportunity_id": opportunity_id,
                "opportunity_event_record_id":
                    f"opportunity-event:{event_id}",
                "missing_information_id": missing_information_id,
                "question": question,
                "worker_question": worker_question,
                "worker_question_source": source,
            })
    return (adoptions, match_count)


def _distilled_text(value: Any) -> str:
    return _text(value)[:MAX_DISTILLED_TEXT_CHARS]


def _distilled_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [
        text
        for item in value[:MAX_DISTILLED_ITEMS]
        if (text := _distilled_text(item))
    ]


def _adopted_lead_digest(
    projected_row: Mapping[str, Any],
) -> dict[str, Any] | None:
    result = projected_row.get("result")
    if not isinstance(result, Mapping):
        return None
    target = projected_row.get("target")
    target = target if isinstance(target, Mapping) else {}
    digest = {
        "role": _distilled_text(result.get("role")) or None,
        "output_contract_version": result.get("output_contract_version"),
        "target_question_id": _distilled_text(
            target.get("question_id")
        ) or None,
        "target_question": _distilled_text(target.get("question")) or None,
        "summary": _distilled_text(result.get("summary")),
        "suggested_next_question": _distilled_text(
            result.get("suggested_next_question")
        ),
        "evidence_needed": _distilled_list(result.get("evidence_needed")),
        "counterevidence": _distilled_list(result.get("counterevidence")),
        "falsification_conditions": [
            {
                field: _distilled_text(condition.get(field))
                for field in ("claim", "condition", "evidence_needed")
            }
            for condition in (
                result.get("falsification_conditions") or ()
            )[:MAX_DISTILLED_FALSIFICATION_CONDITIONS]
            if isinstance(condition, Mapping)
        ],
    }
    return digest if digest["summary"] else None


def _bound_projection_ids(
    data: Mapping[str, Any],
    records: Sequence[Mapping[str, Any]] | None,
) -> set[str] | None:
    """Worker record ids of the projection this input bound, or None when
    there is no bound projection to check against."""
    projection_id = data.get("worker_research_projection_id")
    if projection_id is None or records is None:
        return None
    try:
        projected = load_worker_projection(projection_id, records)
    except ValueError:
        return None
    return {_text(row.get("record_id")) for row in projected}


def worker_research_disposition_record_ids(
    data: Mapping[str, Any],
    *,
    cycle_id: str | None = None,
    records: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, str]:
    """One required record per disposition row, except a row whose worker
    record is outside the bound projection: the persister skips it, so
    finalization must not wait for it."""
    resolved_cycle_id = _text(cycle_id) or _text(data.get("cycle_id"))
    bound = _bound_projection_ids(data, records)
    return {
        _record_id(
            resolved_cycle_id,
            _text(row.get("worker_record_id")),
        ): "worker_research_disposition"
        for row in data.get("worker_research_dispositions") or ()
        if isinstance(row, Mapping)
        and _text(row.get("worker_record_id"))
        and (bound is None or _text(row.get("worker_record_id")) in bound)
    }


def persist_worker_research_dispositions(
    data: Mapping[str, Any],
    journal: AuditJournal,
    receipt: Mapping[str, Any],
    *,
    profile_root: Path | str,
) -> int:
    if receipt.get("host_input_schema_version") != 4:
        return 0
    rows = data.get("worker_research_dispositions")
    if (
        worker_ceremony_retired(data)
        and data.get("worker_research_projection_id") is None
        and (rows is None or rows == [])
    ):
        return 0
    records = journal.read()
    projection_id = data.get("worker_research_projection_id")
    if projection_id is not None:
        projected = load_worker_projection(projection_id, records)
    else:
        projected = projected_worker_records(
            profile_root,
            source_observed_at=_source_observed_at(data),
        )
    if rows is None and not projected:
        return 0
    from .admission_policy import integrity_only

    errors = integrity_only(validate_worker_research_dispositions(
        rows,
        data=data,
        profile_root=profile_root,
        records=records,
    ))
    if errors:
        raise ValueError(
            "worker_research_disposition_reconciliation_failed:"
            + ",".join(errors)
        )
    if not isinstance(rows, list):
        # Missing dispositions were warned at admission (quality).
        return 0

    cycle_id = _text(receipt.get("cycle_id"))
    receipt_id = f"cycle-receipt:{cycle_id}"
    by_id = {
        _text(record.get("record_id")): record
        for record in records
        if _text(record.get("record_id"))
    }
    if receipt_id not in by_id:
        raise ValueError(
            f"worker_research_disposition_receipt_missing:{receipt_id}"
        )
    projected_by_id = {
        _text(row.get("record_id")): row
        for row in projected
    }
    prior_opportunities, _identities = _current_state(
        records,
        exclude_cycle_id=cycle_id,
    )
    claimed_questions: set[tuple[str, str]] = set()
    anchors = _current_evidence_anchors(data, records)
    written = 0
    for row in rows:
        worker_record_id = _text(row.get("worker_record_id"))
        projected_row = projected_by_id.get(worker_record_id)
        if projected_row is None:
            # Not in the bound projection: admission warned it as
            # worker_research_disposition_unexpected, whose quarantine
            # handler expects an index and so cannot drop the row. Persist
            # nothing for it rather than abort the cycle (etfreview3,
            # 2026-10-28: a rolled-off record left the cycle incomplete and
            # integrity blocked every publication).
            continue
        disposition_record_id = _record_id(cycle_id, worker_record_id)
        existing_record = by_id.get(disposition_record_id)
        existing_payload = (
            existing_record.get("payload")
            if isinstance(existing_record, Mapping)
            and existing_record.get("record_type")
            == "worker_research_disposition"
            else None
        )
        evidence = [_text(ref) for ref in row.get("evidence") or ()]
        evidence_record_ids = []
        for ref in evidence:
            evidence_record_id = anchors.get(ref)
            record = by_id.get(evidence_record_id or "")
            payload = (
                record.get("payload")
                if isinstance(record, Mapping)
                else None
            )
            if (
                not evidence_record_id
                or not isinstance(record, Mapping)
                # finding refs fall back to the cycle receipt when the
                # decision stage never persisted (#416); stage refs always
                # resolve to a real cycle_stage record.
                or record.get("record_type")
                not in ("cycle_stage", "cycle_receipt")
                or not isinstance(payload, Mapping)
                or _text(payload.get("cycle_id")) != cycle_id
            ):
                raise ValueError(
                    "worker_research_disposition_evidence_unresolved:"
                    f"{worker_record_id}:{ref}"
                )
            evidence_record_ids.append(evidence_record_id)

        question_adoptions, question_adoption_count = (
            _worker_question_adoptions(
                data,
                projected_row,
                prior_opportunities=prior_opportunities,
                claimed_questions=claimed_questions,
            )
            if row.get("disposition") == "used_as_lead"
            else ([], 0)
        )
        question_event_ids = []
        for adoption in question_adoptions:
            event_record_id = adoption["opportunity_event_record_id"]
            event_record = by_id.get(event_record_id)
            event_payload = (
                event_record.get("payload")
                if isinstance(event_record, Mapping)
                else None
            )
            if (
                not isinstance(event_record, Mapping)
                or event_record.get("record_type") != "opportunity_event"
                or not isinstance(event_payload, Mapping)
                or _text(event_payload.get("cycle_id")) != cycle_id
            ):
                raise ValueError(
                    "worker_question_adoption_event_unresolved:"
                    f"{worker_record_id}:{event_record_id}"
                )
            question_event_ids.append(event_record_id)

        payload = {
            "schema_version":
                WORKER_RESEARCH_DISPOSITION_SCHEMA_VERSION,
            "cycle_id": cycle_id,
            "worker_record_id": worker_record_id,
            "worker_id": projected_row.get("worker_id"),
            "worker_observed_at": projected_row.get("observed_at"),
            "source_observed_at": _source_observed_at(data),
            "projection_sha256": _projection_sha256(projected_row),
            "disposition": row.get("disposition"),
            "evidence": evidence,
            "rationale": row.get("rationale"),
            "revisit_condition": row.get("revisit_condition"),
        }
        if projection_id is not None:
            payload["worker_research_projection_id"] = projection_id
        if (
            question_adoptions
            and (
                existing_payload is None
                or "question_adoptions" in existing_payload
            )
        ):
            payload["question_adoptions"] = question_adoptions
            payload["question_adoptions_not_shown"] = max(
                0,
                question_adoption_count - len(question_adoptions),
            )
        adopted_lead = (
            _adopted_lead_digest(projected_row)
            if row.get("disposition") == "used_as_lead"
            else None
        )
        if (
            adopted_lead is not None
            and (
                existing_payload is None
                or "adopted_lead" in existing_payload
            )
        ):
            payload["adopted_lead"] = adopted_lead
        _record, created = journal.append_idempotent(
            record_id=disposition_record_id,
            record_type="worker_research_disposition",
            agent="sovereign-host",
            caused_by=list(dict.fromkeys([
                receipt_id,
                *([projection_id] if projection_id is not None else []),
                *evidence_record_ids,
                *question_event_ids,
            ])),
            payload=payload,
        )
        written += int(created)
        if created:
            by_id[_text(_record.get("record_id"))] = _record
    return written


def _worker_leads_used_record_id(cycle_id: str) -> str:
    return f"worker-leads-used:{cycle_id}"


def _cycle_as_of(data: Mapping[str, Any]) -> datetime | None:
    value = effective_as_of(data)
    return parse_iso_timestamp(value) if isinstance(value, str) else None


def _published_projection_items(
    records: Sequence[Mapping[str, Any]],
    *,
    not_after: datetime | None,
) -> dict[str, tuple[str, dict[str, Any]]]:
    """Map each completed worker record id to the newest runtime-published
    projection item that carried it, created no later than ``not_after``.

    Bounding by the cycle's as_of keeps re-admission deterministic: a
    projection published after the host observed its sources cannot change
    which ids this cycle could have used.
    """
    if not_after is None:
        return {}
    published: dict[str, tuple[datetime, str, dict[str, Any]]] = {}
    for record in records:
        payload = record.get("payload")
        projection_id = _text(record.get("record_id"))
        if (
            record.get("record_type") != "worker_research_projection"
            or record.get("agent") != "runtime-host-cycle"
            or not projection_id
            or not isinstance(payload, Mapping)
        ):
            continue
        created = parse_iso_timestamp(_text(record.get("created_at")))
        if created is None or created.tzinfo is None or created > not_after:
            continue
        for row in payload.get("items") or ():
            if not isinstance(row, Mapping) or row.get("status") != "completed":
                continue
            record_id = _text(row.get("record_id"))
            prior = published.get(record_id)
            if record_id and (prior is None or created >= prior[0]):
                published[record_id] = (created, projection_id, dict(row))
    return {
        record_id: (projection_id, row)
        for record_id, (_created, projection_id, row) in published.items()
    }


def validate_worker_leads_used(
    value: Any,
    *,
    data: Mapping[str, Any],
    records: Sequence[Mapping[str, Any]] = (),
) -> list[str]:
    """Best-effort check of the optional post-cutover worker_leads_used list.

    Every id must be a completed worker record in a projection the runtime
    published by this cycle's as_of. Bad rows are quarantined one by one by
    admission; nothing here can refuse a cycle. Pre-cutover cycles ignore the
    field, exactly as before it existed.
    """
    if value is None or not worker_ceremony_retired(data):
        return []
    if not isinstance(value, list):
        return ["worker_leads_used_must_be_a_list"]
    published = _published_projection_items(
        records,
        not_after=_cycle_as_of(data),
    )
    errors: list[str] = []
    seen: set[str] = set()
    for index, raw in enumerate(value):
        prefix = f"worker_leads_used_invalid:{index}"
        record_id = _text(raw)
        if not record_id or _SAFE_ID.fullmatch(record_id) is None:
            errors.append(f"{prefix}:id")
            continue
        if record_id in seen:
            errors.append(f"{prefix}:duplicate")
            continue
        seen.add(record_id)
        if index >= MAX_WORKER_LEADS_USED:
            errors.append(f"{prefix}:too_many")
        elif record_id not in published:
            errors.append(f"{prefix}:unpublished")
    if seen:
        errors.extend(_worker_authority_errors(
            data,
            worker_ids=set(published) | seen,
        ))
    return sorted(set(errors))


def _admitted_worker_leads_used(data: Mapping[str, Any]) -> list[str]:
    if not worker_ceremony_retired(data):
        return []
    rows = data.get("worker_leads_used")
    if not isinstance(rows, list):
        return []
    return list(dict.fromkeys(
        record_id for row in rows if (record_id := _text(row))
    ))


def worker_leads_used_record_ids(
    data: Mapping[str, Any],
    *,
    cycle_id: str | None = None,
) -> dict[str, str]:
    resolved_cycle_id = _text(cycle_id) or _text(data.get("cycle_id"))
    if not resolved_cycle_id or not _admitted_worker_leads_used(data):
        return {}
    return {
        _worker_leads_used_record_id(resolved_cycle_id): "worker_leads_used",
    }


def persist_worker_leads_used(
    data: Mapping[str, Any],
    journal: AuditJournal,
    receipt: Mapping[str, Any],
) -> int:
    """Persist one compact record of the worker leads this cycle used."""
    lead_ids = _admitted_worker_leads_used(data)
    if not lead_ids:
        return 0
    records = journal.read()
    cycle_id = _text(receipt.get("cycle_id"))
    receipt_id = f"cycle-receipt:{cycle_id}"
    by_id = {
        _text(record.get("record_id")): record
        for record in records
        if _text(record.get("record_id"))
    }
    if receipt_id not in by_id:
        raise ValueError(f"worker_leads_used_receipt_missing:{receipt_id}")
    published = _published_projection_items(
        records,
        not_after=_cycle_as_of(data),
    )
    prior_opportunities, _identities = _current_state(
        records,
        exclude_cycle_id=cycle_id,
    )
    claimed_questions: set[tuple[str, str]] = set()
    leads = []
    causes = [receipt_id]
    for worker_record_id in lead_ids:
        resolved = published.get(worker_record_id)
        if resolved is None:
            raise ValueError(
                f"worker_leads_used_unresolved:{worker_record_id}"
            )
        projection_id, item = resolved
        adoptions, adoption_count = _worker_question_adoptions(
            data,
            item,
            prior_opportunities=prior_opportunities,
            claimed_questions=claimed_questions,
        )
        for adoption in adoptions:
            event_record_id = adoption["opportunity_event_record_id"]
            event_record = by_id.get(event_record_id)
            event_payload = (
                event_record.get("payload")
                if isinstance(event_record, Mapping)
                else None
            )
            if (
                not isinstance(event_record, Mapping)
                or event_record.get("record_type") != "opportunity_event"
                or not isinstance(event_payload, Mapping)
                or _text(event_payload.get("cycle_id")) != cycle_id
            ):
                raise ValueError(
                    "worker_question_adoption_event_unresolved:"
                    f"{worker_record_id}:{event_record_id}"
                )
            causes.append(event_record_id)
        causes.append(projection_id)
        leads.append({
            "worker_record_id": worker_record_id,
            "worker_id": item.get("worker_id"),
            "worker_observed_at": item.get("observed_at"),
            "lead_priority": _text(item.get("lead_priority")) or "normal",
            "worker_research_projection_id": projection_id,
            "projection_sha256": _projection_sha256(item),
            "question_adoptions": adoptions,
            "question_adoptions_not_shown": max(
                0, adoption_count - len(adoptions),
            ),
        })
    _record, created = journal.append_idempotent(
        record_id=_worker_leads_used_record_id(cycle_id),
        record_type="worker_leads_used",
        agent="sovereign-host",
        caused_by=list(dict.fromkeys(causes)),
        payload={
            "schema_version": WORKER_LEADS_USED_SCHEMA_VERSION,
            "cycle_id": cycle_id,
            "source_observed_at": _source_observed_at(data),
            "leads": leads,
        },
    )
    return int(created)


def _projection_items_by_id(
    records: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, Mapping[str, Any]]]:
    index: dict[str, dict[str, Mapping[str, Any]]] = {}
    for record in records:
        payload = record.get("payload")
        if (
            record.get("record_type") != "worker_research_projection"
            or not isinstance(payload, Mapping)
        ):
            continue
        index[_text(record.get("record_id"))] = {
            _text(row.get("record_id")): row
            for row in payload.get("items") or ()
            if isinstance(row, Mapping) and _text(row.get("record_id"))
        }
    return index


def _question_adoption_view(adoptions: Any) -> list[dict[str, Any]]:
    return [
        {
            key: adoption.get(key)
            for key in (
                "opportunity_id",
                "opportunity_event_record_id",
                "missing_information_id",
                "worker_question_source",
            )
        }
        for adoption in adoptions or ()
        if isinstance(adoption, Mapping)
    ]


def _worker_leads_used_rows(
    record: Mapping[str, Any],
    payload: Mapping[str, Any],
    projections: Mapping[str, Mapping[str, Mapping[str, Any]]],
) -> list[dict[str, Any]]:
    rows = []
    for lead in payload.get("leads") or ():
        if not isinstance(lead, Mapping):
            continue
        worker_record_id = lead.get("worker_record_id")
        item = projections.get(
            _text(lead.get("worker_research_projection_id")), {},
        ).get(_text(worker_record_id))
        rows.append({
            "record_id": record.get("record_id"),
            "source": "worker_leads_used",
            "cycle_id": payload.get("cycle_id"),
            "worker_record_id": worker_record_id,
            "worker_id": lead.get("worker_id"),
            "disposition": "used_as_lead",
            "evidence": [],
            "rationale": None,
            "revisit_condition": None,
            "question_adoptions": _question_adoption_view(
                lead.get("question_adoptions")
            ),
            "question_adoptions_not_shown": lead.get(
                "question_adoptions_not_shown",
                0,
            ),
            "adopted_lead": (
                _adopted_lead_digest(item)
                if isinstance(item, Mapping)
                else None
            ),
            "source_observed_at": payload.get("source_observed_at"),
        })
    return rows


def worker_research_adoption_summary(
    records: Sequence[Mapping[str, Any]],
    *,
    limit: int = MAX_FEEDBACK_ROWS,
    ceremony_retired: bool = False,
) -> dict[str, Any]:
    """Worker-lead adoption from both protocol sources, labelled per row.

    ``worker_research_dispositions`` rows come from the pre-cutover
    disposition ceremony; ``worker_leads_used`` rows from the compact list
    that replaced it (docs/PROTOCOL_V2.md slice 1). ``ceremony_retired``
    reports whether FEEDBACK's template still asks for dispositions.
    """
    rows = []
    projections: dict[str, dict[str, Mapping[str, Any]]] | None = None
    for record in records:
        payload = record.get("payload")
        if not isinstance(payload, Mapping):
            continue
        if record.get("record_type") == "worker_leads_used":
            if projections is None:
                projections = _projection_items_by_id(records)
            rows.extend(_worker_leads_used_rows(record, payload, projections))
            continue
        if record.get("record_type") != "worker_research_disposition":
            continue
        rows.append({
            "record_id": record.get("record_id"),
            "source": "worker_research_dispositions",
            "cycle_id": payload.get("cycle_id"),
            "worker_record_id": payload.get("worker_record_id"),
            "worker_id": payload.get("worker_id"),
            "disposition": payload.get("disposition"),
            "evidence": list(payload.get("evidence") or ()),
            "rationale": payload.get("rationale"),
            "revisit_condition": payload.get("revisit_condition"),
            "question_adoptions": _question_adoption_view(
                payload.get("question_adoptions")
            ),
            "question_adoptions_not_shown": payload.get(
                "question_adoptions_not_shown",
                0,
            ),
            "adopted_lead": (
                dict(payload["adopted_lead"])
                if isinstance(payload.get("adopted_lead"), Mapping)
                else None
            ),
            "source_observed_at": payload.get("source_observed_at"),
        })
    counts = {
        disposition: sum(
            row.get("disposition") == disposition
            for row in rows
        )
        for disposition in sorted(WORKER_RESEARCH_DISPOSITIONS)
    }
    adopted_indexes = [
        index
        for index, row in enumerate(rows)
        if row.get("adopted_lead") is not None
    ]
    recent_start = max(0, len(rows) - limit)
    recent_indexes = set(range(recent_start, len(rows)))
    shown_adopted_indexes = set(
        adopted_indexes[-MAX_ADOPTED_LEAD_FEEDBACK_ROWS:]
    ) & recent_indexes
    for index, row in enumerate(rows):
        if (
            row.get("adopted_lead") is not None
            and index not in shown_adopted_indexes
        ):
            row["adopted_lead"] = None
    recent = rows[-limit:]
    return {
        "total_records": len(rows),
        "counts_by_disposition": counts,
        "counts_by_source": {
            source: sum(row.get("source") == source for row in rows)
            for source in WORKER_ADOPTION_SOURCES
        },
        "disposition_ceremony": {
            "status": "retired" if ceremony_retired else "active",
            "optional_for_cycles_after": WORKER_CEREMONY_RETIRED_EFFECTIVE_AT,
            "replacement": "worker_leads_used",
        },
        "question_adoption_count": (
            len({
                (
                    adoption.get("opportunity_id"),
                    adoption.get("missing_information_id"),
                )
                for row in rows
                for adoption in row.get("question_adoptions") or ()
                if isinstance(adoption, Mapping)
            })
            + sum(
                int(row.get("question_adoptions_not_shown") or 0)
                for row in rows
            )
        ),
        "adopted_lead_count": len(adopted_indexes),
        "adopted_lead_not_shown": max(
            0,
            len(adopted_indexes) - len(shown_adopted_indexes),
        ),
        "recent": recent,
        "not_shown": max(0, len(rows) - len(recent)),
        "what_this_means": (
            "These measure host handling of optional worker leads. "
            "source labels each row: worker_research_dispositions rows come "
            "from the disposition ceremony (optional for cycles after "
            "disposition_ceremony.optional_for_cycles_after) and their "
            "used_as_lead rows cite independent current-cycle evidence; "
            "worker_leads_used rows are ids a later host listed as actually "
            "used, with no rejected or deferred verdicts. "
            "question_adoptions link exact worker-proposed questions to "
            "brain-authored opportunity events without granting the worker "
            "authority to mutate the ledger. adopted_lead retains bounded "
            "content only for used leads after raw inbox expiry. "
            "worker records are never connector or decision authority."
        ),
    }
