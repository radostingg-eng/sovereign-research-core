"""Best-effort semantic build: only a small strict core may refuse a cycle.

Operator decision (2026-10-14): "Stop validating free-form LLM text if not
needed." The host writes a large semantic candidate every hour and every run
invents slightly different shapes for research bookkeeping. Only the strict
core below may still refuse a cycle at build time; for anything else the
offending element is dropped or defaulted, a warning
``semantic_best_effort_dropped:<code>|<pointer>`` is recorded, and the build
is retried to a bounded fixpoint.

STRICT CORE (a semantic builder issue whose pointer lands here refuses):

  * account evidence: ``/evidence_calls/<i>`` rows for the account
    producers (portfolio, account_orders, account_trades, saved_instructions,
    plus the raw account_summary/balances shapes) or any row whose
    projection binds ``/snapshot`` or ``/order_instructions``;
  * ``/snapshot``, ``/order_instructions``, ``/order_instruction_activity``,
    ``/instruction_*``, ``/as_of``, ``/source``, ``/order_submission_used``;
  * ``/schedule_context``;
  * ``/decision`` itself and ``/decision/status``;
  * file/journal integrity: ``/cycle_id``, version fields,
    ``/corrects_candidate_id`` (retry lineage), ``/unchanged_from_prior`` and
    ``/carry_forward`` (journal carry-forward), ``/learning_stage_dispositions``
    (required for finalization), ``/tool_manifest_report`` and whole-document
    serialization problems (pointer ``/``).

Protocol v2 slice 3 (compact ``stage_status``): a missing core-stage row, a
status outside completed | blocked | skipped, a duplicate stage id or a
non-list ``stage_status`` refuse; a stage is never marked completed for the
host. A bad summary is put on one line and cut to 300 characters, bad
evidence refs, blockers or confidence are dropped (the field then becomes an
explicit not_provided marker), and a specialist whose row is missing or
invalid is deselected or unbound.

Verified instruction runs (``runtime/instruction_run_leniency.py``, cycles
after its cutover with a recommended decision and a create a later get
lists): the last selected specialist may be deselected, no selection means
no specialist stage, and a market_scout_report problem no row drop fixes
replaces the report with the empty default. Those warnings use the prefix
``instruction_run_leniency:<code>|<pointer>``.

Everything else (research[] and its tool calls/provenance/web sources,
findings, market_scout_report and its tool calls/candidates, research_agenda,
stage outputs, opportunity_updates, memory_distillation, decision
change_conditions / reviews / repetition_review / forecast_assessment, worker
dispositions, adversarial disputes, goals, market_sessions and its evidence
rows) is BEST-EFFORT and never refuses on its own. Admission
(`runtime/admission_policy.py`) applies the same split to `validate_input`
codes after the build.
"""

from __future__ import annotations

import dataclasses
import re
from copy import deepcopy
from typing import Any, Callable, Mapping, Sequence

from .compact_stage_status import (
    MAX_EVIDENCE_REFS,
    STAGE_STATUS_FIELD,
    one_line_summary,
)
from .instruction_run_leniency import (
    LENIENCY_PREFIX,
    instruction_run_leniency_applies,
    leniency_action,
)
from .research_agenda_cutover import research_agenda_absent
from .semantic_candidate import (
    CORE_STAGE_IDS,
    COGNITIVE_EVIDENCE_STATUS_VALUES,
    EVIDENCE_STATUS_ALIASES,
    BuiltSemanticCandidate,
    SemanticCandidateError,
    SemanticIssue,
    build_semantic_candidate,
)

ACCOUNT_EVIDENCE_PRODUCERS = frozenset({
    "portfolio",
    "account_orders",
    "account_trades",
    "saved_instructions",
})
# Raw connector account shapes the builder already treats as account data
# (semantic_candidate._STRAY_REDUNDANT_EVIDENCE_PRODUCERS).
_ACCOUNT_LIKE_PRODUCERS = ACCOUNT_EVIDENCE_PRODUCERS | {
    "account_summary",
    "balances",
}
STRICT_POINTER_PREFIXES = (
    "/snapshot",
    "/order_instructions",
    "/order_instruction_activity",
    "/instruction_",
    "/schedule_context",
    "/decision/status",
    "/cycle_id",
    "/as_of",
    "/source",
    "/order_submission_used",
    "/semantic_input_schema_version",
    "/host_input_schema_version",
    "/evidence_coverage_schema_version",
    "/corrects_candidate_id",
    "/unchanged_from_prior",
    "/carry_forward",
    "/learning_stage_dispositions",
    "/tool_manifest_report",
    "/mutation",
    "/host_work",
)
STRICT_EXACT_POINTERS = frozenset({"", "/", "/decision", "/evidence_calls"})
STRICT_SEMANTIC_CODES = frozenset({
    "semantic_schema_version",
    "semantic_corrects_candidate_id",
    "semantic_canonical_version_forbidden",
    "semantic_learning_disposition_missing",
    "semantic_learning_dispositions_list",
    "semantic_root_object_required",
    "semantic_filename",
    # Protocol v2 slice 3: the stage list itself and a row's status/identity.
    "semantic_stage_status_list",
    "semantic_stage_status_duplicate",
})
# Strict only for a core stage (a specialist is deselected or unbound).
STRICT_CORE_STAGE_CODES = frozenset({
    "semantic_stage_status_missing",
    "semantic_stage_status_invalid",
})
# Codes the builder raises for journal carry-forward / account derivation;
# never best-effort regardless of pointer.
STRICT_CODE_PREFIXES = (
    "carry_forward_",
    "account_attestation_",
    "semantic_attestation_",
    "semantic_portfolio_",
)
WARNING_PREFIX = "semantic_best_effort_dropped"
MAX_BEST_EFFORT_ITERATIONS = 20

_EVIDENCE_ROW = re.compile(r"^/evidence_calls/(\d+)(?:/|$)")
_RESEARCH_CALL = re.compile(r"^/research/(\d+)/tool_calls/(\d+)(?:/|$)")
_RESEARCH_CALLS = re.compile(r"^/research/(\d+)/tool_calls$")
_RESEARCH_ROW = re.compile(r"^/research/(\d+)$")
_SCOUT_CALL = re.compile(r"^/market_scout_report/tool_calls/(\d+)(?:/|$)")
_SCOUT_CANDIDATE = re.compile(r"^/market_scout_report/candidates/(\d+)(?:/|$)")
_WEB_SOURCE = re.compile(r"^(.*/web_sources)(?:/(\d+))?(?:/.*)?$")
_STAGE_FIELD = re.compile(r"^/stage_outputs/([^/]+)/([^/]+)$")
_COMPACT_ROW = re.compile(r"^/stage_status/(\d+)(?:/([a-z_]+)(?:/(\d+))?)?$")
_AGENDA_CANDIDATE = re.compile(r"^/research_agenda/candidates/(\d+)(?:/|$)")
_MARKET = re.compile(r"^/market_sessions/markets/(\d+)(?:/|$)")
_LIST_ROW = re.compile(r"^/([a-z_]+)/(\d+)(?:/|$)")
# Optional top-level lists whose rows can be dropped individually.
BEST_EFFORT_LIST_SECTIONS = frozenset({
    "findings",
    "opportunity_updates",
    "adversarial_disputes",
    "goal_observations",
    "worker_research_dispositions",
    "worker_leads_used",
    "lessons",
    "forecast_registrations",
    "forecast_outcomes",
    "tool_probations",
})
# Optional top-level sections that can be removed whole.
BEST_EFFORT_OBJECT_SECTIONS = frozenset({
    "memory_distillation",
})
_DECISION_FIELDS = {
    "change_conditions": ("change_conditions", "change_condition_reviews"),
    "change_condition_reviews": ("change_condition_reviews",),
    "repetition_review": ("repetition_review",),
    "forecast_assessment": ("forecast_assessment",),
}
STAGE_OUTPUT_DEFAULTS: dict[str, Callable[[], Any]] = {
    "tools_used": list,
    "observations": list,
    "blockers": list,
    "next_actions": list,
    "evidence_status": lambda: "unknown",
    "confidence": lambda: None,
}
# Top-level sections the builder requires but that are pure research
# bookkeeping; an absent one is defaulted to an empty shape.
TOP_LEVEL_DEFAULTS: dict[str, Callable[[], Any]] = {
    "findings": list,
    "market_scout_report": lambda: {"tool_calls": [], "candidates": []},
}


class _Dropped:
    __slots__ = ()


_DROPPED = _Dropped()


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _evidence_rows(value: Mapping[str, Any]) -> list:
    rows = value.get("evidence_calls")
    return rows if isinstance(rows, list) else []


def _row_projection_targets(wrapper: Mapping[str, Any]) -> list[str]:
    projection = wrapper.get("projection")
    bindings = (
        projection.get("bindings")
        if isinstance(projection, Mapping)
        else None
    )
    return [
        _text(binding.get("target_path"))
        for binding in bindings or ()
        if isinstance(binding, Mapping)
    ]


def strict_evidence_row(value: Mapping[str, Any], index: int) -> bool:
    """True when ``evidence_calls[index]`` is account evidence (strict core).

    A malformed row whose producer cannot be read is NOT strict: dropping it
    can only make account evidence disappear, which the evidence-coverage
    check then refuses as ``evidence_producer_missing`` for that producer.
    """
    rows = _evidence_rows(value)
    if not 0 <= index < len(rows):
        return False
    wrapper = rows[index]
    if not isinstance(wrapper, Mapping):
        return False
    if _text(wrapper.get("producer")) in _ACCOUNT_LIKE_PRODUCERS:
        return True
    return any(
        target.startswith(("/snapshot", "/order_instructions"))
        for target in _row_projection_targets(wrapper)
    )


def _pointer_is_strict(pointer: str, value: Mapping[str, Any]) -> bool:
    if pointer in STRICT_EXACT_POINTERS:
        return True
    if pointer.startswith(STRICT_POINTER_PREFIXES):
        return True
    match = _EVIDENCE_ROW.match(pointer)
    if match:
        return strict_evidence_row(value, int(match.group(1)))
    return False


def semantic_issue_is_strict(
    issue: SemanticIssue,
    value: Mapping[str, Any],
) -> bool:
    if issue.code in STRICT_SEMANTIC_CODES:
        return True
    if issue.code.startswith(STRICT_CODE_PREFIXES):
        return True
    if _pointer_is_strict(issue.pointer, value):
        return True
    if issue.code == "semantic_tool_call_id_conflict":
        # The detail names the earlier call reusing this id; an account
        # evidence call on either side keeps the conflict strict.
        return _pointer_is_strict(issue.detail, value)
    if issue.code == "semantic_top_level_missing":
        return issue.pointer.lstrip("/") not in TOP_LEVEL_DEFAULTS
    if issue.code in STRICT_CORE_STAGE_CODES:
        return _compact_issue_stage_id(issue, value) in CORE_STAGE_IDS
    return False


def _compact_row(value: Mapping[str, Any], index: int) -> Any:
    rows = value.get(STAGE_STATUS_FIELD)
    if isinstance(rows, list) and 0 <= index < len(rows):
        return rows[index]
    return None


def _compact_issue_stage_id(issue: SemanticIssue, value: Mapping[str, Any]) -> str:
    """The stage a compact stage_status issue is about."""
    if issue.code == "semantic_stage_status_missing":
        return issue.detail
    match = _COMPACT_ROW.match(issue.pointer)
    row = _compact_row(value, int(match.group(1))) if match else None
    return _text(row.get("stage_id")) if isinstance(row, Mapping) else ""


def partition_semantic_issues(
    issues: Sequence[SemanticIssue],
    value: Mapping[str, Any],
) -> tuple[list[SemanticIssue], list[SemanticIssue]]:
    """Split builder/probe issues into (strict, best_effort)."""
    strict = [i for i in issues if semantic_issue_is_strict(i, value)]
    best_effort = [i for i in issues if i not in strict]
    return strict, best_effort


# ---------------------------------------------------------------------------
# Drop / default actions (operate on the semantic source, tombstone + sweep)
# ---------------------------------------------------------------------------

def _mark(container: Any, index: int) -> bool:
    if isinstance(container, list) and 0 <= index < len(container):
        if container[index] is _DROPPED:
            return True
        container[index] = _DROPPED
        return True
    return False


def _sweep(value: Any) -> Any:
    if isinstance(value, dict):
        for key, item in list(value.items()):
            value[key] = _sweep(item)
        return value
    if isinstance(value, list):
        return [_sweep(item) for item in value if item is not _DROPPED]
    return value


def _research_row(value: Mapping[str, Any], index: int) -> Any:
    rows = value.get("research")
    if isinstance(rows, list) and 0 <= index < len(rows):
        return rows[index]
    return None


def _scout(value: Mapping[str, Any]) -> dict[str, Any] | None:
    report = value.get("market_scout_report")
    return report if isinstance(report, dict) else None


def _call_id(call: Any) -> str:
    if not isinstance(call, Mapping):
        return ""
    nested = call.get("call")
    if isinstance(nested, Mapping) and _text(nested.get("tool_call_id")):
        return _text(nested.get("tool_call_id"))
    return _text(call.get("tool_call_id"))


def _unlink_market_session_call(value: Mapping[str, Any], call_id: str) -> None:
    if not call_id:
        return
    sessions = value.get("market_sessions")
    markets = (
        sessions.get("markets") if isinstance(sessions, Mapping)
        else sessions if isinstance(sessions, list)
        else None
    )
    for market in markets or ():
        ids = market.get("evidence_tool_call_ids") if isinstance(market, dict) else None
        if isinstance(ids, list) and call_id in ids:
            market["evidence_tool_call_ids"] = [v for v in ids if v != call_id]


def _drop_evidence_row(value: dict[str, Any], index: int) -> str | None:
    rows = _evidence_rows(value)
    if not 0 <= index < len(rows) or rows[index] is _DROPPED:
        return None
    wrapper = rows[index]
    _unlink_market_session_call(value, _call_id(wrapper))
    _mark(rows, index)
    producer = _text(wrapper.get("producer")) if isinstance(wrapper, Mapping) else ""
    return f"evidence_calls[{index}]({producer or 'unknown'})"


def _drop_web_source(
    container_pointer: str, index: str | None, value: dict[str, Any],
) -> str | None:
    parent = _resolve(value, container_pointer.rsplit("/", 1)[0])
    key = container_pointer.rsplit("/", 1)[1]
    if not isinstance(parent, dict) or key not in parent:
        return None
    sources = parent[key]
    if index is None or not isinstance(sources, list):
        del parent[key]
        return container_pointer.lstrip("/").replace("/", ".")
    if _mark(sources, int(index)):
        return f"{container_pointer.lstrip('/').replace('/', '.')}[{index}]"
    return None


def _resolve(value: Any, pointer: str) -> Any:
    current = value
    for token in [t for t in pointer.split("/") if t]:
        token = token.replace("~1", "/").replace("~0", "~")
        if isinstance(current, dict):
            current = current.get(token)
        elif isinstance(current, list) and token.isdigit():
            index = int(token)
            current = current[index] if index < len(current) else None
        else:
            return None
    return current


def _market_index_rows(value: Mapping[str, Any], market_index: int) -> list[int]:
    sessions = value.get("market_sessions")
    markets = sessions.get("markets") if isinstance(sessions, Mapping) else None
    if not isinstance(markets, list) or not 0 <= market_index < len(markets):
        return []
    market = markets[market_index]
    if not isinstance(market, Mapping):
        return []
    region = _text(market.get("region")).upper()
    ids = set(market.get("evidence_tool_call_ids") or ())
    rows = []
    for index, wrapper in enumerate(_evidence_rows(value)):
        if not isinstance(wrapper, Mapping):
            continue
        if _text(wrapper.get("producer")) != "market_sessions":
            continue
        if (
            _text(wrapper.get("market_region")).upper() == region
            or _call_id(wrapper) in ids
        ):
            rows.append(index)
    return rows


def _deselect_specialist(value: dict[str, Any], stage_id: str) -> str | None:
    """A selected specialist whose stage output is missing/malformed is
    deselected (never a core stage: those stay unfixable and refuse)."""
    agenda = value.get("research_agenda")
    candidates = agenda.get("candidates") if isinstance(agenda, Mapping) else None
    for index, candidate in enumerate(candidates or ()):
        if (
            isinstance(candidate, dict)
            and candidate.get("selected") is True
            and _text(candidate.get("candidate_id")) == stage_id
        ):
            return _deselect_index(
                candidates, index,
                allow_last=instruction_run_leniency_applies(value),
            )
    return None


def _deselect_index(
    candidates: list, index: int, *, allow_last: bool = False,
) -> str | None:
    """Deselect one agenda candidate, never the last selected one: the
    builder needs a selected specialist, so that would only trade this
    issue for an unfixable one. A verified instruction run may run without
    a specialist (``allow_last``, instruction_run_leniency), so there the
    last one is deselected too and the action names the leniency."""
    selected = [
        row for row in candidates
        if isinstance(row, Mapping) and row.get("selected") is True
    ]
    if len(selected) <= 1 and not allow_last:
        return None
    candidates[index]["selected"] = False
    action = f"research_agenda.candidates[{index}].selected=False"
    return leniency_action(action) if len(selected) <= 1 else action


def _neutralize(value: dict[str, Any], issue: SemanticIssue) -> str | None:
    """Drop/default the best-effort element ``issue`` points at.

    Returns a short description of what changed, or ``None`` when nothing
    safe could be done (the caller then refuses exactly as before).
    """
    pointer = issue.pointer
    if issue.code == "semantic_top_level_missing":
        field = pointer.lstrip("/")
        factory = TOP_LEVEL_DEFAULTS.get(field)
        if factory is None or field in value:
            return None
        value[field] = factory()
        return f"{field}=default"

    web = _WEB_SOURCE.match(pointer)
    if web and issue.code.startswith("semantic_web_source"):
        return _drop_web_source(web.group(1), web.group(2), value)

    match = _RESEARCH_CALL.match(pointer)
    if match:
        row = _research_row(value, int(match.group(1)))
        calls = row.get("tool_calls") if isinstance(row, Mapping) else None
        if _mark(calls, int(match.group(2))):
            return f"research[{match.group(1)}].tool_calls[{match.group(2)}]"
        return None
    match = _RESEARCH_CALLS.match(pointer)
    if match:
        row = _research_row(value, int(match.group(1)))
        if isinstance(row, dict) and not isinstance(row.get("tool_calls"), list):
            row["tool_calls"] = []
            return f"research[{match.group(1)}].tool_calls=[]"
        return None
    match = _RESEARCH_ROW.match(pointer)
    if match:
        rows = value.get("research")
        live = [r for r in rows or () if r is not _DROPPED]
        if len(live) > 1 and _mark(rows, int(match.group(1))):
            return f"research[{match.group(1)}]"
        return None

    match = _SCOUT_CALL.match(pointer)
    if match:
        report = _scout(value)
        if report is not None and _mark(report.get("tool_calls"), int(match.group(1))):
            return f"market_scout_report.tool_calls[{match.group(1)}]"
        return None
    if pointer == "/market_scout_report/tool_calls":
        report = _scout(value)
        if report is not None and not isinstance(report.get("tool_calls"), list):
            report["tool_calls"] = []
            return "market_scout_report.tool_calls=[]"
        return None
    match = _SCOUT_CANDIDATE.match(pointer)
    if match:
        report = _scout(value)
        if report is not None and _mark(report.get("candidates"), int(match.group(1))):
            return f"market_scout_report.candidates[{match.group(1)}]"
        return None

    match = _EVIDENCE_ROW.match(pointer)
    if match:
        return _drop_evidence_row(value, int(match.group(1)))

    match = _MARKET.match(pointer)
    if match:
        dropped = [
            _drop_evidence_row(value, index)
            for index in _market_index_rows(value, int(match.group(1)))
        ]
        dropped = [row for row in dropped if row]
        return "+".join(dropped) or None

    if issue.code in {
        "semantic_stage_output_missing", "semantic_stage_output_object",
    } and pointer.startswith("/stage_outputs/"):
        stage_id = pointer.split("/", 2)[2].replace("~1", "/").replace("~0", "~")
        return _deselect_specialist(value, stage_id)

    match = _STAGE_FIELD.match(pointer)
    if match and issue.code == "semantic_stage_field_missing":
        stage_id = match.group(1).replace("~1", "/").replace("~0", "~")
        field = match.group(2)
        stages = value.get("stage_outputs")
        stage = stages.get(stage_id) if isinstance(stages, Mapping) else None
        factory = STAGE_OUTPUT_DEFAULTS.get(field)
        if isinstance(stage, dict) and factory is not None and field not in stage:
            stage[field] = factory()
            return f"stage_outputs.{stage_id}.{field}=default"
        return None

    if issue.code.startswith("semantic_stage_status_"):
        return _neutralize_compact(value, issue)

    match = _AGENDA_CANDIDATE.match(pointer)
    if match and issue.code == "semantic_selected_specialist_mismatch":
        agenda = value.get("research_agenda")
        candidates = agenda.get("candidates") if isinstance(agenda, Mapping) else None
        index = int(match.group(1))
        if (
            isinstance(candidates, list)
            and 0 <= index < len(candidates)
            and isinstance(candidates[index], dict)
            and candidates[index].get("selected") is True
        ):
            return _deselect_index(
                candidates, index,
                allow_last=instruction_run_leniency_applies(value),
            )
        return None

    if pointer.startswith("/decision/"):
        field = pointer.split("/")[2]
        decision = value.get("decision")
        removed = [
            name for name in _DECISION_FIELDS.get(field, ())
            if isinstance(decision, dict) and decision.pop(name, None) is not None
        ]
        return "+".join(f"decision.{name}" for name in removed) or None

    match = _LIST_ROW.match(pointer)
    if match and match.group(1) in BEST_EFFORT_LIST_SECTIONS:
        if _mark(value.get(match.group(1)), int(match.group(2))):
            return f"{match.group(1)}[{match.group(2)}]"
        return None
    section = pointer.lstrip("/").split("/", 1)[0]
    if section in BEST_EFFORT_OBJECT_SECTIONS and section in value:
        del value[section]
        return section
    return None


def _neutralize_compact(value: dict[str, Any], issue: SemanticIssue) -> str | None:
    """Protocol v2 slice 3: repair one compact stage_status defect without
    inventing anything. A dropped field becomes a not_provided marker."""
    stage_id = _compact_issue_stage_id(issue, value)
    if issue.code in STRICT_CORE_STAGE_CODES:
        # Only reached for a specialist: never a core stage.
        return (
            _deselect_specialist(value, stage_id)
            or _unbind_specialist(value, stage_id)
        )
    match = _COMPACT_ROW.match(issue.pointer)
    if not match:
        return None
    index = int(match.group(1))
    field = match.group(2)
    item = match.group(3)
    label = f"stage_status[{index}]"
    if issue.code in {
        "semantic_stage_status_object", "semantic_stage_status_stage_id",
    }:
        return label if _mark(value.get(STAGE_STATUS_FIELD), index) else None
    row = _compact_row(value, index)
    if not isinstance(row, dict) or field not in row:
        return None
    if item is not None:
        return (
            f"{label}.{field}[{item}]"
            if _mark(row[field], int(item)) else None
        )
    if (
        field == "summary"
        and issue.detail in {"multi_line", "too_long"}
        and isinstance(row[field], str)
    ):
        row[field] = one_line_summary(row[field])
        return f"{label}.summary=one_line"
    if (
        field == "evidence"
        and issue.detail == "too_many"
        and isinstance(row[field], list)
    ):
        del row[field][MAX_EVIDENCE_REFS:]
        return f"{label}.evidence=first_{MAX_EVIDENCE_REFS}"
    del row[field]
    return f"{label}.{field}=not_provided"


def _unbind_specialist(value: dict[str, Any], stage_id: str) -> str | None:
    """Without an agenda a specialist exists only through research binding
    (slice 2): removing the binding removes the stage, never the research."""
    if (
        not stage_id or stage_id in CORE_STAGE_IDS
        or not research_agenda_absent(value)
    ):
        return None
    unbound = []
    for index, row in enumerate(value.get("research") or ()):
        if isinstance(row, dict) and _text(row.get("specialist_stage_id")) == stage_id:
            del row["specialist_stage_id"]
            unbound.append(f"research[{index}].specialist_stage_id")
    return "+".join(unbound) or None


def _normalize_stage_outputs(value: dict[str, Any]) -> list[tuple[str, str, str]]:
    """Default stage-output labels the executor cannot use.

    Returns ``(code, pointer, action)`` per change. The builder already maps
    an unknown *string* evidence_status to "unknown" silently; this records
    a warning for it and also handles non-string labels and malformed
    list/confidence fields, which would otherwise crash or refuse.
    """
    changes: list[tuple[str, str, str]] = []
    stages = value.get("stage_outputs")
    if not isinstance(stages, Mapping):
        return changes
    for stage_id, stage in stages.items():
        if not isinstance(stage, dict):
            continue
        pointer = f"/stage_outputs/{stage_id}"
        if "evidence_status" in stage:
            status = stage["evidence_status"]
            valid = isinstance(status, str) and (
                status in COGNITIVE_EVIDENCE_STATUS_VALUES
                or status in EVIDENCE_STATUS_ALIASES
            )
            if not valid:
                stage["evidence_status"] = "unknown"
                changes.append((
                    "semantic_stage_evidence_status",
                    f"{pointer}/evidence_status",
                    f"stage_outputs.{stage_id}.evidence_status=unknown",
                ))
        for field in ("observations", "blockers", "next_actions", "tools_used"):
            if field in stage and not isinstance(stage[field], list):
                stage[field] = []
                changes.append((
                    "semantic_stage_field_not_list",
                    f"{pointer}/{field}",
                    f"stage_outputs.{stage_id}.{field}=[]",
                ))
        confidence = stage.get("confidence")
        if confidence is not None and (
            isinstance(confidence, bool)
            or not isinstance(confidence, (int, float))
            or not 0.0 <= float(confidence) <= 1.0
        ):
            stage["confidence"] = None
            changes.append((
                "semantic_stage_confidence",
                f"{pointer}/confidence",
                f"stage_outputs.{stage_id}.confidence=null",
            ))
    return changes


def _warning(code: str, pointer: str, action: str = "") -> str:
    # An action only the instruction-run leniency allows names it.
    prefix = (
        LENIENCY_PREFIX if action.startswith(f"{LENIENCY_PREFIX}:")
        else WARNING_PREFIX
    )
    return f"{prefix}:{code}|{pointer}"


def _lenient_neutralize(value: dict[str, Any], issue: SemanticIssue) -> str | None:
    """instruction_run_leniency: a market_scout_report problem the row-level
    drops above could not fix replaces the whole report with the empty
    default (never invented content)."""
    pointer = issue.pointer
    if not (
        pointer == "/market_scout_report"
        or pointer.startswith("/market_scout_report/")
    ) or not instruction_run_leniency_applies(value):
        return None
    default = TOP_LEVEL_DEFAULTS["market_scout_report"]()
    if value.get("market_scout_report") == default:
        return None
    value["market_scout_report"] = default
    return leniency_action("market_scout_report=default")


def _action_row(code: str, pointer: str, detail: str, action: str) -> dict[str, str]:
    return {
        "error": f"semantic_candidate_invalid:{code}|{pointer}|{detail}",
        "code": code,
        "action": f"dropped:{action}",
    }


@dataclasses.dataclass
class BestEffortOutcome:
    """What the best-effort pass did to a semantic source."""

    warnings: list[str] = dataclasses.field(default_factory=list)
    actions: list[dict[str, str]] = dataclasses.field(default_factory=list)


def neutralize_issues(
    value: dict[str, Any],
    issues: Sequence[SemanticIssue],
    outcome: BestEffortOutcome,
) -> bool:
    """Apply one round of drops for best-effort ``issues`` in place.

    Returns True when at least one issue changed ``value``.
    """
    progressed = False
    for issue in issues:
        try:
            action = _neutralize(value, issue)
            if action is None:
                action = _lenient_neutralize(value, issue)
        except Exception:
            action = None
        if action is None:
            continue
        progressed = True
        outcome.warnings.append(_warning(issue.code, issue.pointer, action))
        outcome.actions.append(
            _action_row(issue.code, issue.pointer, issue.detail, action)
        )
    _sweep(value)  # dicts are swept in place
    return progressed


def prenormalize(value: dict[str, Any], outcome: BestEffortOutcome) -> None:
    for code, pointer, action in _normalize_stage_outputs(value):
        outcome.warnings.append(_warning(code, pointer))
        outcome.actions.append(_action_row(code, pointer, "", action))


def best_effort_semantic_source(
    value: Mapping[str, Any],
    issues: Sequence[SemanticIssue],
) -> tuple[dict[str, Any], BestEffortOutcome] | None:
    """Neutralize probe issues on a copy of ``value`` (probe-only callers).

    ``None`` when any issue is strict-core or one cannot be neutralized.
    """
    strict, best_effort = partition_semantic_issues(issues, value)
    if strict:
        return None
    working = deepcopy(dict(value))
    outcome = BestEffortOutcome()
    prenormalize(working, outcome)
    if best_effort and not neutralize_issues(working, best_effort, outcome):
        return None
    return working, outcome


def build_semantic_candidate_best_effort(
    value: Mapping[str, Any],
    *,
    filename: str,
    records: Sequence[Mapping[str, Any]] = (),
    schedule_contract: Mapping[str, Any] | None = None,
    max_iterations: int = MAX_BEST_EFFORT_ITERATIONS,
) -> BuiltSemanticCandidate:
    """``build_semantic_candidate`` that drops best-effort defects.

    Raises ``SemanticCandidateError`` (unchanged issues) when a strict-core
    issue appears, when a best-effort issue cannot be neutralized, or when
    the bounded fixpoint does not converge. The returned candidate carries
    every drop in ``admission_warnings`` / ``admission_quarantine``.
    """
    working = deepcopy(dict(value))
    outcome = BestEffortOutcome()
    prenormalize(working, outcome)
    last_error: SemanticCandidateError | None = None
    neutralized: list[SemanticIssue] = []

    def _refusal(error: SemanticCandidateError) -> SemanticCandidateError:
        # The refusal lists the blocking issues plus every issue dropped on
        # the way: a later blocker may only exist because of an earlier
        # drop, and the host fixes its source, not our intermediate copy.
        issues = list(error.issues)
        issues.extend(i for i in neutralized if i not in issues)
        return SemanticCandidateError(issues)

    for _iteration in range(max_iterations):
        try:
            built = build_semantic_candidate(
                working,
                filename=filename,
                records=records,
                schedule_contract=schedule_contract,
            )
        except SemanticCandidateError as error:
            last_error = error
            strict, best_effort = partition_semantic_issues(
                error.issues, working,
            )
            if strict or not best_effort:
                raise _refusal(error) from None
            if not neutralize_issues(working, best_effort, outcome):
                raise _refusal(error) from None
            neutralized.extend(best_effort)
            continue
        if not outcome.warnings:
            return built
        # Builder repairs (e.g. a split opportunity creation) follow the
        # best-effort drops that made this build possible.
        return dataclasses.replace(
            built,
            admission_warnings=(
                *outcome.warnings, *built.admission_warnings,
            ),
            admission_quarantine=(
                *outcome.actions, *built.admission_quarantine,
            ),
        )
    assert last_error is not None
    raise _refusal(last_error)


def staging_admission_carry(
    data: Mapping[str, Any],
) -> tuple[list[str], list[dict[str, str]]]:
    """Read warnings/quarantine rows the staging pass embedded in a
    canonical candidate (``staging_admission``). Malformed content is
    ignored: it is a report, never an authority."""
    carry = data.get(STAGING_ADMISSION_KEY)
    if not isinstance(carry, Mapping):
        return [], []
    warnings = [
        str(item) for item in carry.get("quality_warnings") or ()
        if isinstance(item, str)
    ]
    actions = [
        {str(k): str(v) for k, v in row.items()}
        for row in carry.get("quarantine") or ()
        if isinstance(row, Mapping)
    ]
    return warnings, actions


STAGING_ADMISSION_KEY = "staging_admission"


def with_staging_admission(
    canonical: Mapping[str, Any],
    warnings: Sequence[str],
    actions: Sequence[Mapping[str, str]],
) -> dict[str, Any]:
    """Embed staging-time warnings so the receipt can report them later.
    Redacted first (runtime/held_quantities.py ``redact_diagnostics``): the
    canonical file is hashed and published with them."""
    from .held_quantities import redact_diagnostics

    result = dict(canonical)
    if warnings or actions:
        result[STAGING_ADMISSION_KEY] = {
            "quality_warnings": sorted({str(w) for w in redact_diagnostics(
                [str(w) for w in warnings])}),
            "quarantine": [dict(row) for row in redact_diagnostics(
                [dict(row) for row in actions])],
        }
    return result


__all__ = [
    "ACCOUNT_EVIDENCE_PRODUCERS",
    "STAGING_ADMISSION_KEY",
    "BestEffortOutcome",
    "best_effort_semantic_source",
    "build_semantic_candidate_best_effort",
    "partition_semantic_issues",
    "semantic_issue_is_strict",
    "staging_admission_carry",
    "strict_evidence_row",
    "with_staging_admission",
]
