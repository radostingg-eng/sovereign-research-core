"""Build full-review or focused-work inputs from host-authored semantics."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .accepted_inputs import finalized_cycle_ids as _accepted_finalized_cycle_ids
from .account_attestation import (
    ATTESTED_PRODUCERS as ACCOUNT_ATTESTATION_PRODUCERS,
    ATTESTED_PORTFOLIO_FORBIDDEN_SNAPSHOT_FIELDS,
    ATTESTED_SNAPSHOT_TARGETS,
    attested_snapshot_value,
    validate_attestation_shape,
)
from .compact_stage_status import (
    COMPACT_STAGE_STATUSES,
    COMPACT_STATUS_ALIASES,
    COMPACT_STAGE_STATUS_EFFECTIVE_AT,
    STAGE_STATUS_FIELD,
    compact_row_issues,
    compact_row_warnings,
    compact_stage_map,
    compact_stage_status_allowed,
    compact_stage_status_ignored,
    expand_compact_stage,
    host_stage_outputs,
    is_compact_stage_output,
    uses_compact_stage_status,
)
from .decision_repetition import _current_evidence_refs
from .host_work import (
    ALLOWED_EVIDENCE_STAGE_REFS as HOST_WORK_EVIDENCE_STAGE_REFS,
    HOST_WORK_RECEIPT_SCHEMA_VERSION,
)
from .instruction_run_leniency import (
    instruction_run_leniency_applies,
    leniency_action,
    leniency_warning,
)
from .learning_dispositions_cutover import (
    LEARNING_DISPOSITIONS_FIELD,
    mark_sparse_learning_dispositions,
    sparse_learning_dispositions_allowed,
)
from .manifest_best_effort_cutover import (
    ACTION_UNKNOWN,
    CARRY_FORWARD_SOURCE_INVALID,
    CONNECTORS_NOT_LIST,
    NOT_AN_OBJECT,
    invalid_reason,
    manifest_best_effort_applies,
    manifest_dropped_warning,
)
from .market_scout_cutover import (
    market_scout_optional,
    market_scout_report_absent,
)
from .market_sessions import (
    MAX_OBSERVATION_SKEW_SECONDS,
    _parse_timestamp as _parse_market_timestamp,
)
from .admission_repair_cutover import (
    admission_repair_applies,
    restored_text_warning,
)
from .opportunity_ledger import (
    IDENTITY_FIELDS,
    TRANSITIONS,
    _ID as _OPPORTUNITY_ID_PATTERN,
    _current_state,
    _fold as _opportunity_fold,
    _previous_state_rows,
)
from .research_allocation import POSITION_IDENTIFIER_FIELDS
from .reopen_link_cutover import REOPEN_LINK_FIELD, reopen_links_apply
from .research_agenda_cutover import (
    RESEARCH_BINDING_ANCHOR_STAGES,
    research_agenda_absent,
    research_agenda_optional,
    research_bound_specialists,
)
from .schedule_ledger import SCHEDULE_CONTEXT_SCHEMA_VERSION
from .schema_versions import HOST_WORK_SCHEMA_VERSION
from .timestamps import effective_as_of, parse_iso_timestamp
from .tool_artifacts import CAPTURE_ORIGINS, canonical_json_bytes, json_pointer_value
from .production_host import _STAGE_STATUSES
from .tool_inventory import validate_tool_manifest_report
from .tool_provenance import _timestamp as _provenance_timestamp
from .profile_paths import code_root

SEMANTIC_INPUT_SCHEMA_VERSION = 1
SEMANTIC_BUILDER_VERSION = 2
_DATE_ONLY_PUBLISHED_AT = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SEMANTIC_EXAMPLE_PATH = (
    code_root()
    / "schemas"
    / "host_semantic_v1.example.json"
)

CORE_STAGE_GRAPH = (
    ("portfolio", "observe", ()),
    ("market_scout", "discovery", ("portfolio",)),
    ("research_director", "direct", ("market_scout",)),
    ("memory_retrieval", "memory", ("research_director",)),
    ("evidence_arbitration", "gate", ()),
    ("portfolio_fit", "gate", ("evidence_arbitration",)),
    ("counterfactual", "gate", ("portfolio_fit",)),
    ("adversarial", "gate", ("counterfactual",)),
    ("governance_review", "governance", ("adversarial",)),
    ("decision", "decision", ("governance_review",)),
    ("learning_audit", "learning", ("decision",)),
    ("meta_research", "meta_research", ("learning_audit",)),
    ("self_improvement", "self_improvement", ("meta_research",)),
)
CORE_STAGE_IDS = frozenset(row[0] for row in CORE_STAGE_GRAPH)
SPECIALIST_DEPENDENCIES = ("memory_retrieval",)


def _arbitration_dependencies(specialists: Sequence[str]) -> tuple[str, ...]:
    return tuple(specialists) or SPECIALIST_DEPENDENCIES


WORK_SESSION_ONLY_FIELDS = frozenset({
    "market_scout_report", "research_agenda", "stage_outputs",
    "learning_stage_dispositions", "order_instructions",
})
REQUIRED_TOP_LEVEL = frozenset({
    "cycle_id",
    "as_of",
    "source",
    "order_submission_used",
    "order_instructions",
    "snapshot",
    "market_sessions",
    "evidence_calls",
    "market_scout_report",
    "research_agenda",
    "research",
    "findings",
    "decision",
    "stage_outputs",
    "learning_stage_dispositions",
})
# The JSON type of every top-level key the host's preflight checks
# (host_preflight below; JavaScript typeof names, "array" for a list).
TOP_LEVEL_TYPES = {
    "semantic_input_schema_version": "number",
    "cycle_id": "string",
    "as_of": "string",
    "source": "string",
    "order_submission_used": "boolean",
    "snapshot": "object",
    "market_sessions": "object",
    "evidence_calls": "array",
    "market_scout_report": "object",
    "research_agenda": "object",
    "research": "array",
    "findings": "array",
    "decision": "object",
    "stage_outputs": "object",
    STAGE_STATUS_FIELD: "array",
    "learning_stage_dispositions": "array",
    "order_instructions": "array",
}
# What preflight checks a value's text against besides its type: the
# template's literals, the cycle-id prefix (a <FILL: ...> left in fails)
# and a time with its offset (the STRICT-CORE helpers' Z).
HOST_PREFLIGHT_PATTERNS = {
    "semantic_input_schema_version": f"^{SEMANTIC_INPUT_SCHEMA_VERSION}$",
    "cycle_id": r"^cycle-\S",
    "as_of": r"T\d\d:\d\d.*(Z|[+-]\d\d:\d\d)$",
    "source": "^ibkr$",
    "order_submission_used": "^false$",
}
RESERVED_TOP_LEVEL = frozenset({
    "semantic_input_schema_version",
    "corrects_candidate_id",
    "unchanged_from_prior",
    "carry_forward",
    "market_scout_report",
    "research_agenda",
    "stage_outputs",
})
CARRY_FORWARD_LIMITS = {
    "market_scout_report": 3,
    "research_agenda": 3,
    "tool_manifest_report": 24,
    # Backstops only -- the real bounds are the per-field prior-
    # observation-age guards in _apply_portfolio_field_carry_forward (72h
    # closed / 24h open for positions, 72h for balances). 96 gives an
    # hourly cadence margin above the tightest of those without ever
    # being the guard that actually fires in practice.
    "portfolio_positions": 96,
    "portfolio_balances": 96,
}
CARRY_FORWARD_STAGE_IDS = {
    "market_scout_report": "market_scout",
    "research_agenda": "research_director",
}
# portfolio_positions/portfolio_balances are handled by
# _apply_portfolio_carry_forward, not the generic
# _latest_finalized_stage_field lookup: each fills different snapshot.*
# subfields under its own mechanical guards (no new trades, prior age --
# open-market-only additionally forbids carrying balances at all), not
# one whole top-level field copied verbatim.
PORTFOLIO_POSITIONS_FIELD = "portfolio_positions"
PORTFOLIO_BALANCES_FIELD = "portfolio_balances"
# Positions may carry regardless of market status: 72h bound while every
# market is closed (covers a weekend), tightened to 24h the moment any
# market is open, so a full refresh is forced at least once a trading
# day. Balances (net_liquidation_value/cash) are only ever reachable via
# _apply_portfolio_field_carry_forward's refuse_when_open=True path when
# every market is closed, so they always use the closed-market bound.
PORTFOLIO_POSITIONS_MAX_AGE_HOURS_CLOSED = 72
PORTFOLIO_POSITIONS_MAX_AGE_HOURS_OPEN = 24
PORTFOLIO_BALANCES_MAX_AGE_HOURS = 72
PORTFOLIO_CARRY_FORWARD_REASON = "no_new_trades_since_prior_observation"
_PORTFOLIO_FIELD_TARGETS = {
    PORTFOLIO_POSITIONS_FIELD: ("/snapshot/positions",),
    PORTFOLIO_BALANCES_FIELD: (
        "/snapshot/net_liquidation_value", "/snapshot/cash",
    ),
}
_PORTFOLIO_FIELD_REQUIRED_SNAPSHOT_KEYS = {
    PORTFOLIO_POSITIONS_FIELD: ("positions",),
    PORTFOLIO_BALANCES_FIELD: ("net_liquidation_value", "cash"),
}
# account_summary/balances (the raw connector's OPTIONAL extended
# holdings fields -- unrelated name collision with the portfolio_balances
# carry-forward field above) travel with positions, per spec.
_PORTFOLIO_FIELD_OPTIONAL_SNAPSHOT_KEYS = {
    PORTFOLIO_POSITIONS_FIELD: ("account_summary", "balances"),
    PORTFOLIO_BALANCES_FIELD: (),
}
_PORTFOLIO_FIELD_STAGE_KEY = {
    PORTFOLIO_POSITIONS_FIELD: "portfolio_positions_snapshot",
    PORTFOLIO_BALANCES_FIELD: "portfolio_balances_snapshot",
}
# Connector trade rows use whichever of these key names the broker's raw
# shape happens to carry; instruction_reconciliation.py's _normalize_terms
# does the same multi-key lookup for the same reason.
_TRADE_TIMESTAMP_KEYS = (
    "trade_time", "execution_time", "executed_at", "fill_time",
    "time", "timestamp", "trans_time",
)
_SCOUT_FEEDBACK_DERIVED_KEYS = ("identity_fingerprint", "matching_opportunity_ids")
STAGE_MECHANIC_FIELDS = frozenset({"status", "tools_used"})
STAGE_OUTPUT_REQUIRED_FIELDS = frozenset({
    "status",
    "tools_used",
    "observations",
    "evidence_status",
    "blockers",
    "confidence",
    "next_actions",
})
TOOL_CALL_REQUIRED_FIELDS = (
    "tool_call_id", "kind", "tool", "action", "arguments", "result", "observed_at",
)
# Mirrors run_host_cycle.COGNITIVE_EVIDENCE_STATUSES (not imported: cycle).
COGNITIVE_EVIDENCE_STATUS_VALUES = frozenset({
    "verified", "cross_checked", "partial", "unknown", "not_applicable",
})
EVIDENCE_STATUS_ALIASES = {
    "partially_verified": "partial",
}
MARKET_STATUS_ALIASES = {
    "closed_weekend": "closed",
}
CAPTURE_ORIGIN_ALIASES = {
    # qzxxmaia1: the host_summary representation name used as the origin.
    "host_summary_no_response": "host_summary",
    "web_source": "host_summary",
    "web_search_result": "host_summary",
    "external_search": "host_summary",
    "web_search": "host_summary",
    "search_result": "host_summary",
    "direct_web_search": "host_summary",
    "direct_web_response": "host_summary",
    "direct_web_result": "host_summary",
    "web_result_summary": "host_summary",
    "direct_file_analysis": "host_transcribed_response",
}
RESULT_ORIGIN_ALIASES = {
    "web_response": "host_summary",
    "web_source": "host_summary",
    "web_search": "host_summary",
}
EVIDENCE_TOOL_DEFAULTS = {
    "portfolio": "IBKR",
    "saved_instructions": "IBKR",
    "account_orders": "IBKR",
    "account_trades": "IBKR",
    "market_sessions": "market clock",
    "market_scout": "web.search",
}
DERIVABLE_EVIDENCE_PRODUCERS = frozenset({
    "portfolio",
    "saved_instructions",
    "account_orders",
    "account_trades",
    "market_sessions",
})
# A stray top-level evidence_calls row the host emits for the connector's
# raw account-summary/balances shape. Neither producer projects to any
# canonical target (DERIVABLE_EVIDENCE_PRODUCERS/EVIDENCE_PRODUCERS above
# have no entry for either), so the row would otherwise fail
# semantic_evidence_target_missing/semantic_tool_call_missing every time.
# Dropped only when genuinely redundant -- see
# _has_sanctioned_portfolio_balance_evidence -- never for any other
# unsanctioned producer, which keeps failing as before.
_STRAY_REDUNDANT_EVIDENCE_PRODUCERS = frozenset({"account_summary", "balances"})
# The exact top-level result keys _derive_projection/portfolio binds to
# /snapshot/net_liquidation_value and /snapshot/cash (mirrors
# _SNAPSHOT_DERIVATION_TARGETS["portfolio"] below).
_PORTFOLIO_BALANCE_RESULT_KEYS = frozenset({"net_liquidation_value", "cash"})


@dataclass(frozen=True)
class SemanticIssue:
    code: str
    pointer: str
    detail: str = ""


@dataclass(frozen=True)
class BuiltSemanticCandidate:
    canonical: dict[str, Any]
    canonical_bytes: bytes
    target_name: str
    pointer_map: dict[str, str]
    builder_version: int
    # Audit trail for _derive_snapshot_from_evidence: which absent
    # snapshot/order_instructions target got filled from which evidence
    # call, and which target was left absent because two-plus calls of the
    # right producer disagreed. Builder-internal metadata, not part of the
    # canonical JSON -- the canonical bytes are unaffected either way.
    snapshot_derivations: tuple[dict[str, Any], ...] = ()
    snapshot_derivation_issues: tuple[SemanticIssue, ...] = ()
    # Audit trail for _drop_redundant_stray_evidence_calls: which original
    # evidence_calls index/producer/tool_call_id was dropped as redundant,
    # and why. Builder-internal metadata, same reasoning as
    # snapshot_derivations above.
    dropped_evidence_calls: tuple[dict[str, Any], ...] = ()
    # Audit trail for _fill_schedule_context_mechanics: which ABSENT
    # schedule_context field got filled with which mechanical constant, and
    # from where (the active schedule contract, or a fixed default). A
    # host-supplied value is never listed here -- it was left untouched, so
    # validate_schedule_context in schedule_ledger.py still refuses a wrong
    # one. Builder-internal metadata, same reasoning as snapshot_derivations
    # above.
    schedule_context_fill: tuple[dict[str, Any], ...] = ()
    # Warn-and-continue admission (operator decision 2026-10-13): QUALITY
    # refusal codes this candidate triggered that were warned instead of
    # refusing, and what optional row was quarantined (or, for a new
    # opportunity created straight into a later state, repaired) for each.
    # Empty for every candidate that needed neither -- which is most of them.
    # See runtime/admission_policy.py.
    admission_warnings: tuple[str, ...] = ()
    admission_quarantine: tuple[dict[str, str], ...] = ()


class SemanticCandidateError(ValueError):
    def __init__(self, issues: Sequence[SemanticIssue]):
        self.issues = tuple(issues)
        super().__init__(
            ",".join(
                f"{issue.code}|{issue.pointer}|{issue.detail}"
                for issue in self.issues
            )
        )


# Canonical host_input wrappers the deterministic builder creates; a semantic
# candidate carrying them was copied from a canonical file (v2r113, v2r114).
CANONICAL_ONLY_TOP_LEVEL = frozenset({
    "cognitive_stages",
    "execution_receipt",
    "generated_at",
})


# Our builder pretty-prints canonical JSON, so a long line can only be one
# long prose string (qzjpr1: 1103 chars). The limit only guards against
# minified one-line output; host source files keep their own check.
CANONICAL_MAX_LINE_CHARS = 20000
CANONICAL_JSON_INDENT = 2
CANONICAL_ENSURE_ASCII = True
CANONICAL_CONNECTOR_TEXT_KEY = "text"

class _CanonicalDuplicateJsonKeyError(ValueError):
    def __init__(self, key: str):
        super().__init__(key)
        self.key = key

def _canonical_unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise _CanonicalDuplicateJsonKeyError(key)
        value[key] = item
    return value

def validate_canonical_bytes(
    canonical_bytes: bytes,
    expected: Mapping[str, Any],
) -> list[str]:
    """Validate the exact bytes that cross the publication boundary."""
    issues: list[str] = []
    try:
        text = canonical_bytes.decode("utf-8")
    except UnicodeDecodeError as error:
        return [f"semantic_canonical_utf8:{error.start}"]
    if not text.endswith("\n") or text.endswith("\n\n"):
        issues.append("semantic_canonical_trailing_newline")
    for index, line in enumerate(text.splitlines(), start=1):
        if len(line) > CANONICAL_MAX_LINE_CHARS:
            issues.append(f"semantic_canonical_line_too_long:{index}:{len(line)}")
    try:
        parsed = json.loads(
            text,
            object_pairs_hook=_canonical_unique_pairs,
            parse_constant=lambda value: (_ for _ in ()).throw(
                ValueError(f"non_json_constant:{value}")
            ),
        )
    except _CanonicalDuplicateJsonKeyError as error:
        issues.append(f"semantic_canonical_duplicate_json_key:{error.key}")
        return issues
    except (json.JSONDecodeError, ValueError) as error:
        issues.append(f"semantic_canonical_json_invalid:{type(error).__name__}:{error}")
        return issues
    if not isinstance(parsed, Mapping):
        issues.append("semantic_canonical_root_not_object")
    elif parsed != expected:
        issues.append("semantic_canonical_content_mismatch")
    return issues
def canonical_only_keys(value: Any) -> list[str]:
    if not isinstance(value, Mapping):
        return []
    return sorted(CANONICAL_ONLY_TOP_LEVEL & set(value))


def is_semantic_candidate(value: Any, *, filename: str = "") -> bool:
    return (
        isinstance(value, Mapping)
        and value.get("semantic_input_schema_version") is not None
    ) or filename.endswith(".semantic.json")


def canonical_target_name(filename: str) -> str:
    if not filename.endswith(".semantic.json"):
        raise SemanticCandidateError((
            SemanticIssue(
                "semantic_filename_required",
                "/",
                "filename must end with .semantic.json",
            ),
        ))
    return filename.removesuffix(".semantic.json") + ".json"


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _pointer_token(value: str) -> str:
    return value.replace("~", "~0").replace("/", "~1")


def _canonical_equal(left: Any, right: Any) -> bool:
    try:
        return canonical_json_bytes(left) == canonical_json_bytes(right)
    except (TypeError, ValueError):
        return False


def _matching_source_paths(value: Any, target: Any, prefix: str = "") -> list[str]:
    matches = []
    if _canonical_equal(value, target):
        matches.append(prefix or "/")
    if isinstance(value, Mapping):
        for key, child in value.items():
            matches.extend(_matching_source_paths(
                child,
                target,
                f"{prefix}/{_pointer_token(str(key))}",
            ))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            matches.extend(_matching_source_paths(
                child,
                target,
                f"{prefix}/{index}",
            ))
    return matches


def _source_path_for_target(result: Any, target: Any, target_path: str) -> str:
    # Connector responses can expose the same field both at the top level and
    # inside a convenience wrapper (for example:
    # {"net_liquidation_value": 123, "balances": {"net_liquidation_value": 123}}).
    # The direct field is the canonical connector binding for that target. Use
    # it when it exactly matches the canonical value instead of treating the
    # nested convenience copy as a second, conflicting source.
    leaf = target_path.rsplit("/", 1)[-1]
    if isinstance(result, Mapping) and leaf in result:
        direct_path = f"/{_pointer_token(leaf)}"
        if _canonical_equal(result[leaf], target):
            return direct_path

    matches = _matching_source_paths(result, target)
    leaf_matches = [
        path for path in matches
        if path.rsplit("/", 1)[-1] == leaf
    ]
    selected = leaf_matches or matches
    if len(selected) != 1:
        raise SemanticCandidateError((
            SemanticIssue(
                "semantic_projection_source_ambiguous",
                target_path,
                f"matches={len(selected)}",
            ),
        ))
    return selected[0]


def _normalized_published_at(value: Any) -> Any:
    """Format-normalize a date-only ``published_at`` to a full timestamp.

    ``tool_provenance._timestamp`` requires a timezone-aware ISO-8601
    string; a bare ``YYYY-MM-DD`` (a common host shorthand for "this day's
    article") fails that parse even though the date itself is fully
    determined. Anchoring it at midnight UTC is a pure format fix -- it adds
    no date/content the host didn't supply. Anything else (missing,
    unparseable, already timestamped) passes through unchanged so a real
    problem still surfaces as an error.
    """
    if isinstance(value, str) and _DATE_ONLY_PUBLISHED_AT.match(value):
        return f"{value}T00:00:00Z"
    return value


def _derive_source_refs_from_web_sources(
    source_refs: list[Any],
    web_sources: Sequence[Mapping[str, Any]],
) -> list[Any]:
    """Add the ``url`` source ref a matching ``web_sources`` row implies.

    ``web_sources`` is the authoritative, fully-validated side (it carries
    title/dates/excerpt and is checked field-by-field); ``source_refs`` is
    the bare locator list. When a web source's URL has no ``url``/``link``
    entry in ``source_refs``, that is a pure projection gap: the URL is
    already validated evidence, so we add the missing reference. We never
    fabricate a ``web_sources`` row from a bare ``source_ref`` -- that would
    require inventing a title, dates, and an excerpt the host never gave us
    -- so an extra ``source_ref`` with no matching web source is left as a
    validation error; it means the host asserted a source without the
    detail the contract requires.
    """
    existing = {
        _text(ref.get("value"))
        for ref in source_refs
        if isinstance(ref, Mapping)
        and _text(ref.get("kind")).casefold() in {"url", "link"}
    }
    result = list(source_refs)
    derived_url_ref = False
    for source in web_sources:
        url = _text(source.get("url"))
        if url and url not in existing:
            result.append({"kind": "url", "value": url})
            existing.add(url)
            derived_url_ref = True
    if derived_url_ref:
        result = [
            ref
            for ref in result
            if not (
                isinstance(ref, Mapping)
                and set(ref).issubset({"ref_id", "source_type"})
            )
        ]
    return result


def _web_sources(
    value: Any,
    *,
    pointer: str,
) -> list[dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise SemanticCandidateError((
            SemanticIssue("semantic_web_sources_list", pointer),
        ))
    rows = []
    for index, item in enumerate(value):
        item_pointer = f"{pointer}/{index}"
        if not isinstance(item, Mapping):
            raise SemanticCandidateError((
                SemanticIssue("semantic_web_source_object", item_pointer),
            ))
        excerpt = item.get("excerpt")
        if excerpt is not None and not isinstance(excerpt, str):
            raise SemanticCandidateError((
                SemanticIssue(
                    "semantic_web_source_excerpt",
                    f"{item_pointer}/excerpt",
                ),
            ))
        rows.append({
            "url": item.get("url"),
            "title": item.get("title"),
            "published_at": _normalized_published_at(
                item.get("published_at")
            ),
            "retrieved_at": item.get("retrieved_at"),
            "excerpt": excerpt,
            "excerpt_sha256": (
                hashlib.sha256(excerpt.encode("utf-8")).hexdigest()
                if excerpt
                else None
            ),
            "reconstruction_status": (
                "bounded_source_excerpt" if excerpt else "locator_only"
            ),
        })
    return rows


STABLE_REF_KIND = "stable_ref"
MAX_SOURCE_REFS = 10


def declared_stable_ref(call: Any) -> str:
    """The stable reference a semantic tool call declares in its provenance
    (``provenance.stable_ref``, else a flat call's ``stable_ref``), as
    FEEDBACK's forecast_outcome_tool_call_invalid guidance asks; "" when
    none."""
    if not isinstance(call, Mapping):
        return ""
    provenance = call.get("provenance")
    value = (provenance.get("stable_ref")
             if isinstance(provenance, Mapping) else None)
    if value is None:
        value = call.get("stable_ref")
    return value.strip() if isinstance(value, str) else ""


def with_declared_stable_ref(source_refs: list[Any],
                             stable_ref: Any) -> list[Any]:
    """``source_refs`` plus ``{"kind": "stable_ref", "value": <it>}`` for
    the call's declared stable reference, the canonical place a stable
    reference lives (a forecast outcome binds to the forecast's frozen
    stable_ref among its call's source_refs values). 2026-10-30, #416:
    qzjforecast3 declared provenance.stable_ref "NYSE:QZJ", the builder
    dropped it and every QZJ forecast outcome was dropped as
    forecast_outcome_tool_call_invalid:stable_ref. Unchanged when the value
    is already a source ref, empty, too long or the list is full. The kind
    is no locator (tool_provenance.STABLE_LOCATOR_KINDS), so a host
    summary still needs its own."""
    text = stable_ref.strip() if isinstance(stable_ref, str) else ""
    if not text or len(text) > 1000 or len(source_refs) >= MAX_SOURCE_REFS \
            or any(isinstance(ref, Mapping) and isinstance(
                ref.get("value"), str) and ref["value"].strip() == text
                   for ref in source_refs):
        return source_refs
    return [*source_refs, {"kind": STABLE_REF_KIND, "value": text}]


def _nested_call_source(value: Mapping[str, Any]) -> str | None:
    if not isinstance(value.get("provenance"), Mapping):
        return None
    if isinstance(value.get("call"), Mapping):
        return "call"
    action = value.get("action")
    if isinstance(action, Mapping) and (
        "action" in action or "arguments" in action
    ):
        return "action"
    return None


def _call_source_pointer(
    pointer: str,
    field: str,
    *,
    nested: str | None,
) -> str:
    if not nested:
        return f"{pointer}/{field}"
    if field in {"action", "arguments"}:
        return f"{pointer}/{nested}/{field}"
    if field == "capture_origin":
        return f"{pointer}/provenance/capture/capture_origin"
    if field in {"redactions", "request_redactions"}:
        return f"{pointer}/provenance/capture/{field}"
    if field in {
        "result_origin",
        "observed_at",
        "source_refs",
        "web_sources",
    }:
        return f"{pointer}/provenance/{field}"
    return f"{pointer}/{field}"


def _compact_call_values(value: Mapping[str, Any]) -> dict[str, Any]:
    nested = _nested_call_source(value)
    nested_call = value.get(nested) if nested else None
    provenance = value.get("provenance")
    if (
        isinstance(nested_call, Mapping)
        and isinstance(provenance, Mapping)
    ):
        result = {
            "tool_call_id": value.get("tool_call_id"),
            "kind": value.get("kind"),
            "tool": value.get("tool"),
            "action": nested_call.get("action"),
            "arguments": deepcopy(nested_call.get("arguments")),
            "result": deepcopy(value.get("result")),
        }
    else:
        result = deepcopy(dict(value))
    if isinstance(provenance, Mapping):
        capture = provenance.get("capture")
        capture = capture if isinstance(capture, Mapping) else {}
        provenance_fields = {
            "capture_origin": capture.get("capture_origin"),
            "result_origin": provenance.get("result_origin"),
            "observed_at": provenance.get("observed_at"),
            "source_refs": deepcopy(provenance.get("source_refs")),
            "stable_ref": provenance.get("stable_ref"),
            "web_sources": deepcopy(provenance.get("web_sources")),
            "redactions": deepcopy(capture.get("redactions")),
            "request_redactions": deepcopy(
                capture.get("request_redactions")
            ),
        }
        for field, item in provenance_fields.items():
            if field not in result and item is not None:
                result[field] = item
    action = result.get("action")
    if (
        isinstance(action, Mapping)
        and isinstance(action.get("name"), str)
        and action["name"].strip()
        and "arguments" not in result
    ):
        result["action"] = action["name"].strip()
        result["arguments"] = {
            key: deepcopy(item)
            for key, item in action.items()
            if key != "name"
        }
    return result


def _capture_origin(value: Mapping[str, Any]) -> str:
    # A historical host bug sometimes placed result_origin=connector_response
    # into capture_origin. Resolve that field-specific mistake from the actual
    # tool identity without upgrading web prose into an exact connector capture.
    explicit = value.get("capture_origin")
    if _text(explicit) == "connector_response":
        tool = _text(value.get("tool")).lower()
        if tool.startswith("web."):
            return "host_summary"
        return "direct_connector_response"
    if explicit is not None:
        return CAPTURE_ORIGIN_ALIASES.get(
            _text(explicit),
            _text(explicit),
        )
    if (
        _text(value.get("action"))
        and isinstance(value.get("result"), (Mapping, list))
    ):
        return "direct_connector_response"
    return "host_summary"


def _canonical_call(
    value: Any,
    *,
    pointer: str,
    pointer_map: dict[str, str],
    canonical_pointer: str,
) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise SemanticCandidateError((
            SemanticIssue("semantic_tool_call_object", pointer),
        ))
    nested = _nested_call_source(value)
    value = _compact_call_values(value)
    required = (
        "tool_call_id",
        "kind",
        "tool",
        "action",
        "arguments",
        "result",
        "observed_at",
    )
    issues = [
        SemanticIssue(
            "semantic_tool_call_missing",
            _call_source_pointer(pointer, field, nested=nested),
            field,
        )
        for field in required
        if field not in value
    ]
    if issues:
        raise SemanticCandidateError(issues)
    origin = _capture_origin(value)
    if origin not in {
        "direct_connector_response",
        "host_transcribed_response",
        "host_summary",
        "host_attestation",
    }:
        raise SemanticCandidateError((
            SemanticIssue(
                "semantic_capture_origin",
                _call_source_pointer(
                    pointer,
                    "capture_origin",
                    nested=nested,
                ),
                origin,
            ),
        ))
    web_sources = _web_sources(
        value.get("web_sources"),
        pointer=_call_source_pointer(
            pointer,
            "web_sources",
            nested=nested,
        ),
    )
    result_origin = (
        value.get("result_origin")
        if value.get("result_origin") is not None
        else "host_summary"
        if origin == "host_summary"
        else "host_attestation"
        if origin == "host_attestation"
        else "connector_response"
    )
    result_origin = RESULT_ORIGIN_ALIASES.get(
        _text(result_origin),
        _text(result_origin),
    )
    raw_result = value.get("result")
    if (
        result_origin == "host_summary"
        and isinstance(raw_result, Mapping)
        and "attestation_schema_version" in raw_result
    ):
        # qxkvq3playbook1 (2026-10-26): the host labelled the helper's
        # structured account attestation as a host_summary, whose result
        # must be prose. A result carrying attestation_schema_version is an
        # attestation by construction.
        result_origin = "host_attestation"
    if result_origin == "host_attestation":
        # An explicit result_origin can declare an attestation (#416) even
        # when the host set no explicit capture_origin; the capture_origin
        # metadata always reflects "host-derived, not raw capture" for an
        # attested result, overriding the action/result-shape heuristic
        # _capture_origin used above.
        origin = "host_attestation"
    result = value.get("result")
    if result_origin == "connector_response" and isinstance(result, str):
        result = {CANONICAL_CONNECTOR_TEXT_KEY: result}
    if result_origin not in {
        "connector_response", "host_summary", "host_attestation",
    }:
        raise SemanticCandidateError((
            SemanticIssue(
                "semantic_result_origin",
                _call_source_pointer(
                    pointer,
                    "result_origin",
                    nested=nested,
                ),
                _text(result_origin),
            ),
        ))
    redactions = list(value.get("redactions") or ())
    request_redactions = list(value.get("request_redactions") or ())
    source_refs = with_declared_stable_ref(
        _derive_source_refs_from_web_sources(
            list(value.get("source_refs") or ()),
            web_sources,
        ),
        value.get("stable_ref"),
    )
    capture = {
        "schema_version": 2,
        "representation": (
            "host_summary_no_response"
            if origin == "host_summary"
            else "host_attestation_response"
            if origin == "host_attestation"
            else "redacted_canonical_response"
            if redactions
            else "canonical_response"
        ),
        "redactions": redactions,
        "capture_origin": origin,
        "request_redactions": request_redactions,
        "reconstruction_status": (
            "bounded_source_excerpt"
            if origin == "host_summary"
            and any(source.get("excerpt") for source in web_sources)
            else "locator_only"
            if origin == "host_summary"
            else "host_attestation_exact"
            if origin == "host_attestation"
            else "exact_response"
        ),
    }
    call = {
        "tool_call_id": value.get("tool_call_id"),
        "kind": value.get("kind"),
        "tool": value.get("tool"),
        "call": {
            "action": value.get("action"),
            "arguments": deepcopy(value.get("arguments")),
        },
        "result": deepcopy(result),
        "provenance": {
            "result_origin": result_origin,
            "observed_at": value.get("observed_at"),
            "source_refs": deepcopy(source_refs),
            "capture": capture,
            "web_sources": web_sources,
        },
    }
    pointer_map[canonical_pointer] = pointer
    pointer_map[f"{canonical_pointer}/call"] = (
        f"{pointer}/call" if nested else pointer
    )
    pointer_map[f"{canonical_pointer}/call/action"] = (
        _call_source_pointer(pointer, "action", nested=nested)
    )
    pointer_map[f"{canonical_pointer}/call/arguments"] = (
        _call_source_pointer(pointer, "arguments", nested=nested)
    )
    pointer_map[f"{canonical_pointer}/provenance"] = (
        f"{pointer}/provenance" if nested else pointer
    )
    pointer_map[f"{canonical_pointer}/provenance/capture"] = (
        f"{pointer}/provenance/capture" if nested else pointer
    )
    pointer_map[
        f"{canonical_pointer}/provenance/capture/capture_origin"
    ] = _call_source_pointer(
        pointer,
        "capture_origin",
        nested=nested,
    )
    pointer_map[f"{canonical_pointer}/provenance/web_sources"] = (
        _call_source_pointer(pointer, "web_sources", nested=nested)
    )
    return call


def _probe_call(value: Any, *, pointer: str) -> list[SemanticIssue]:
    if not isinstance(value, Mapping):
        return [SemanticIssue("semantic_tool_call_object", pointer)]
    nested = _nested_call_source(value)
    compact = _compact_call_values(value)
    issues = [
        SemanticIssue(
            "semantic_tool_call_missing",
            _call_source_pointer(pointer, field, nested=nested),
            field,
        )
        for field in TOOL_CALL_REQUIRED_FIELDS
        if field not in compact
    ]
    explicit_origin = compact.get("capture_origin")
    if explicit_origin is not None:
        origin = CAPTURE_ORIGIN_ALIASES.get(
            _text(explicit_origin),
            _text(explicit_origin),
        )
        if origin not in {
            "direct_connector_response",
            "host_transcribed_response",
            "host_summary",
            "host_attestation",
        }:
            issues.append(SemanticIssue(
                "semantic_capture_origin",
                _call_source_pointer(
                    pointer,
                    "capture_origin",
                    nested=nested,
                ),
                origin,
            ))
    web_sources = compact.get("web_sources")
    web_pointer = _call_source_pointer(
        pointer,
        "web_sources",
        nested=nested,
    )
    if web_sources is not None and not isinstance(web_sources, list):
        issues.append(SemanticIssue(
            "semantic_web_sources_list",
            web_pointer,
        ))
    elif isinstance(web_sources, list):
        for index, item in enumerate(web_sources):
            item_pointer = f"{web_pointer}/{index}"
            if not isinstance(item, Mapping):
                issues.append(SemanticIssue(
                    "semantic_web_source_object",
                    item_pointer,
                ))
                continue
            excerpt = item.get("excerpt")
            if excerpt is not None and not isinstance(excerpt, str):
                issues.append(SemanticIssue(
                    "semantic_web_source_excerpt",
                    f"{item_pointer}/excerpt",
                ))
    return issues


def _probe_call_id_reuse(
    value: Any,
    *,
    pointer: str,
    observed: dict[str, tuple[dict[str, Any], str]],
) -> list[SemanticIssue]:
    """Expose contradictory call IDs before a malformed wrapper stops building."""
    if not isinstance(value, Mapping):
        return []
    compact = _compact_call_values(value)
    call_id = _text(compact.get("tool_call_id"))
    if not call_id:
        return []
    previous = observed.get(call_id)
    if previous is None:
        observed[call_id] = (compact, pointer)
        return []
    prior_call, prior_pointer = previous
    identity_fields = ("action", "arguments", "result", "observed_at")
    if not all(field in prior_call for field in identity_fields):
        if all(field in compact for field in identity_fields):
            observed[call_id] = (compact, pointer)
        return []
    if not all(field in compact for field in identity_fields):
        return []
    if any(
        field in compact
        and field in prior_call
        and not _canonical_equal(compact[field], prior_call[field])
        for field in (*identity_fields, "tool", "kind")
    ):
        return [SemanticIssue(
            "semantic_tool_call_id_conflict",
            _call_source_pointer(
                pointer, "tool_call_id",
                nested=_nested_call_source(value),
            ),
            prior_pointer,
        )]
    return []


def _rewrite_stage_id_refs(
    source: dict[str, Any], *, old_id: str, new_id: str,
) -> None:
    """Rewrite literal ``"stage:<old_id>"`` refs left by a stage rename.

    Scoped to the exact containers that carry ``stage:<id>``/``finding:
    <id>`` evidence refs (``findings[].evidence``,
    ``decision.repetition_review.evidence_delta``,
    ``learning_stage_dispositions[].evidence``) and any
    ``evidence_calls[].projection.bindings[].{source_path,target_path}``
    JSON pointer rooted at ``/stage_outputs/<old_id>`` -- never a blanket
    string walk, which could rewrite unrelated host prose.
    """
    old_ref = f"stage:{old_id}"
    new_ref = f"stage:{new_id}"

    def _rewrite_list(container: Any, key: str) -> None:
        if not isinstance(container, Mapping):
            return
        rows = container.get(key)
        if not isinstance(rows, list):
            return
        for index, item in enumerate(rows):
            if item == old_ref:
                rows[index] = new_ref

    for finding in source.get("findings") or ():
        _rewrite_list(finding, "evidence")
    decision = source.get("decision")
    if isinstance(decision, Mapping):
        _rewrite_list(decision.get("repetition_review"), "evidence_delta")
    for row in source.get("learning_stage_dispositions") or ():
        _rewrite_list(row, "evidence")

    old_prefix = f"/stage_outputs/{old_id}"
    new_prefix = f"/stage_outputs/{new_id}"
    for wrapper in source.get("evidence_calls") or ():
        if not isinstance(wrapper, Mapping):
            continue
        projection = wrapper.get("projection")
        if not isinstance(projection, Mapping):
            continue
        for binding in projection.get("bindings") or ():
            if not isinstance(binding, Mapping):
                continue
            for field in ("source_path", "target_path"):
                path = binding.get(field)
                if isinstance(path, str) and (
                    path == old_prefix or path.startswith(old_prefix + "/")
                ):
                    binding[field] = new_prefix + path[len(old_prefix):]


_DISPUTE_CLAIM_ALIASES = {"claim": "emerging_claim", "counterclaim": "adversarial_claim"}


def _normalize_dispute_claim_aliases(source: dict[str, Any]) -> None:
    """Rename the host's recurring ``{claim, counterclaim, evidence}`` claim
    shape to the contract's ``{claim_id, emerging_claim, adversarial_claim}``.

    Same meaning, different key names (real refusal vstppa1, 2026-10-12).
    Only a claim using exclusively alias keys is rewritten; mixed or unknown
    shapes are left for the validator. A missing ``claim_id`` becomes
    ``claim-<n>``. Per-claim evidence refs move to the dispute's own
    ``evidence`` list, which the validator still checks against this
    cycle's stage/finding anchors.
    """
    disputes = source.get("adversarial_disputes")
    if not isinstance(disputes, list):
        return
    allowed = set(_DISPUTE_CLAIM_ALIASES) | {"evidence", "claim_id"}
    for dispute in disputes:
        if not isinstance(dispute, dict):
            continue
        claims = dispute.get("disputed_claims")
        if not isinstance(claims, list):
            continue
        for number, claim in enumerate(claims, 1):
            if not (
                isinstance(claim, dict)
                and set(_DISPUTE_CLAIM_ALIASES) <= set(claim)
                and set(claim) <= allowed
            ):
                continue
            refs = claim.get("evidence")
            if refs is not None:
                if not (
                    isinstance(refs, list)
                    and all(isinstance(ref, str) for ref in refs)
                ):
                    continue
                evidence = dispute.setdefault("evidence", [])
                if not isinstance(evidence, list):
                    continue
                for ref in refs:
                    if ref not in evidence:
                        evidence.append(ref)
            claims[number - 1] = {
                "claim_id": claim.get("claim_id") or f"claim-{number}",
                "emerging_claim": claim["claim"],
                "adversarial_claim": claim["counterclaim"],
            }


def _link_market_session_evidence_by_call_id(source: dict[str, Any]) -> None:
    """Link market_sessions evidence calls to market rows when the host gave
    neither ``market_region`` nor ``evidence_tool_call_ids`` (real refusal
    vstpwr1 and warning qkvqchain1, 2026-10-13/14). The host's tool_call_ids
    name the region as a token ("market-session-us-cycle-..."). A call is
    linked only when exactly one current market region appears among its
    id tokens; anything ambiguous is left for the validator to report."""
    markets = [
        market for market in _market_session_markets(
            source.get("market_sessions")
        )
        if isinstance(market, dict) and _text(market.get("region"))
    ]
    regions = {_text(market["region"]).lower(): market for market in markets}
    if not regions:
        return
    for wrapper in source.get("evidence_calls") or ():
        if (
            not isinstance(wrapper, dict)
            or wrapper.get("producer") != "market_sessions"
            or _text(wrapper.get("market_region"))
        ):
            continue
        call = wrapper.get("call")
        call_id = _text(call.get("tool_call_id")) if isinstance(call, dict) else ""
        if not call_id:
            continue
        tokens = set(re.split(r"[^a-z0-9]+", call_id.lower()))
        found = [region for region in regions if region in tokens]
        if len(found) != 1:
            continue
        market = regions[found[0]]
        existing = market.get("evidence_tool_call_ids")
        if existing is None:
            market["evidence_tool_call_ids"] = [call_id]
        elif isinstance(existing, list) and call_id not in existing:
            continue
        wrapper["market_region"] = _text(market["region"])


def _normalize_evidence_wrapper_provenance(source: dict[str, Any]) -> None:
    """vstval5 (2026-10-14): canonical-shape evidence calls with
    ``provenance`` on the wrapper instead of inside ``call``. Move it in
    only when ``call`` has none, so nothing is overwritten."""
    for wrapper in source.get("evidence_calls") or ():
        if not isinstance(wrapper, dict) or "provenance" not in wrapper:
            continue
        call = wrapper.get("call")
        if isinstance(call, dict) and "provenance" not in call:
            call["provenance"] = wrapper.pop("provenance")


_MEMORY_DISTILLATION_REPORT_KEYS = frozenset({"admitted", "research_admitted"})


def _drop_feedback_memory_distillation_echo(source: dict[str, Any]) -> None:
    """vstval5 copied FEEDBACK's memory_distillation status report (it has
    ``admitted``/``research_admitted``, which no input distillation carries)
    into the candidate. A report is not an input; treat it as absent."""
    value = source.get("memory_distillation")
    if isinstance(value, dict) and _MEMORY_DISTILLATION_REPORT_KEYS & set(value):
        source["memory_distillation"] = None


def _lift_nested_tool_call_request(source: dict[str, Any]) -> None:
    """Research and market-scout tool calls carry ``action``/``arguments``
    flat on the row. The host sometimes copies the evidence-call shape and
    nests them as ``call: {action, arguments}`` (real refusal vstp1,
    2026-10-13). Lift them only when the row lacks them and ``call`` holds
    nothing else, so no information is dropped."""
    rows: list[Any] = []
    for research in source.get("research") or ():
        if isinstance(research, dict):
            rows.extend(research.get("tool_calls") or ())
    scout = source.get("market_scout_report")
    if isinstance(scout, dict):
        rows.extend(scout.get("tool_calls") or ())
    for row in rows:
        # Canonical rows legitimately nest call and carry provenance.
        if not isinstance(row, dict) or "provenance" in row:
            continue
        nested = row.get("call")
        if (
            not isinstance(nested, dict)
            or not nested
            or set(nested) - {"action", "arguments"}
        ):
            continue
        if any(
            row.get(key) not in (None, nested.get(key))
            for key in nested
        ):
            continue
        for key, value in nested.items():
            row[key] = value
        del row["call"]


def _normalize_feedback_source_ref_echo(value: Any) -> None:
    """Drop ``value_truncated: false`` from every source_ref (real refusal
    gnrc1, 2026-10-13). FEEDBACK shows source refs in a bounded summary shape
    ``{kind, value, value_truncated}`` and the host copies that shape. When
    the flag is false the value is the full locator, so the flag carries no
    information. A truncated value is left alone: it is not a full locator
    and the validator should still refuse it."""
    if isinstance(value, dict):
        refs = value.get("source_refs")
        if isinstance(refs, list):
            for ref in refs:
                if (
                    isinstance(ref, dict)
                    and ref.get("value_truncated") is False
                ):
                    del ref["value_truncated"]
        for child in value.values():
            _normalize_feedback_source_ref_echo(child)
    elif isinstance(value, list):
        for child in value:
            _normalize_feedback_source_ref_echo(child)


def _drop_attestation_projections(source: dict[str, Any]) -> None:
    """qqqqaudit1 (2026-10-23): attestation rows carried explicit projections.
    An attestation derives its snapshot targets itself, so a host-written
    projection on a host_attestation row is dropped (the runtime's own
    derivation is authoritative and the attestation shape is still checked)."""
    for wrapper in source.get("evidence_calls") or ():
        if not isinstance(wrapper, dict) or wrapper.get("projection") is None:
            continue
        call = wrapper.get("call")
        if not isinstance(call, dict):
            continue
        provenance = call.get("provenance")
        capture = provenance.get("capture") if isinstance(provenance, dict) else None
        origins = {
            provenance.get("result_origin") if isinstance(provenance, dict) else None,
            capture.get("capture_origin") if isinstance(capture, dict) else None,
            call.get("capture_origin"),
            call.get("result_origin"),
        }
        if "host_attestation" in origins:
            wrapper["projection"] = None


def _normalize_string_projections(source: dict[str, Any]) -> None:
    """A bare target-path string in ``projection`` (real refusal euroauto3)
    carries no source binding; treat it as absent so the builder derives
    the binding from this call's own result, exactly as for a null
    projection. The derived binding is still validated downstream."""
    for wrapper in source.get("evidence_calls") or ():
        if isinstance(wrapper, dict) and isinstance(wrapper.get("projection"), str):
            wrapper["projection"] = None
        # vstcpi1: bindings written as {from, to} instead of the canonical
        # binding shape. Treat as absent so the builder derives them.
        projection = wrapper.get("projection") if isinstance(wrapper, dict) else None
        bindings = (
            projection.get("bindings") if isinstance(projection, dict) else None
        )
        if isinstance(bindings, list) and bindings and all(
            isinstance(row, dict) and set(row) <= {"from", "to"}
            for row in bindings
        ):
            wrapper["projection"] = None


def _normalize_web_source_published_at(value: Any) -> None:
    """Repair or drop an unparseable optional ``web_sources[].published_at``
    (real quarantine vstval1, 2026-10-13: a year-only ``"2025"`` cost a whole
    evidence row). ``published_at`` is optional and ``None`` is accepted, so a
    value ``tool_provenance._timestamp`` cannot parse carries no usable date.
    A date-only ``YYYY-MM-DD`` is anchored at midnight UTC; anything else
    unparseable is removed. Valid values are left untouched."""
    if isinstance(value, dict):
        rows = value.get("web_sources")
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, dict) or "published_at" not in row:
                    continue
                published = row["published_at"]
                if published is None or _provenance_timestamp(published):
                    continue
                if isinstance(published, str) and _DATE_ONLY_PUBLISHED_AT.match(
                    published
                ):
                    anchored = f"{published}T00:00:00Z"
                    if _provenance_timestamp(anchored):
                        row["published_at"] = anchored
                        continue
                del row["published_at"]
        for child in value.values():
            _normalize_web_source_published_at(child)
    elif isinstance(value, list):
        for child in value:
            _normalize_web_source_published_at(child)


_PARTIAL_STAGE_STATUSES = frozenset({
    "partial", "incomplete", "in_progress", "degraded",
})


def _normalize_partial_stage_status(source: dict[str, Any]) -> None:
    """offhoursassignmentmechanics1 / qxkvq3playbook1 (2026-10-26): the
    host wrote status "partial" for stages that ran with incomplete evidence.
    Stage status is completed|blocked|skipped|failed; partial evidence is
    carried by evidence_status and blockers, so such a stage completed."""
    outputs = source.get("stage_outputs")
    rows = outputs.values() if isinstance(outputs, dict) else outputs or ()
    for row in rows:
        if (
            isinstance(row, dict)
            and isinstance(row.get("status"), str)
            and row["status"].strip().casefold() in _PARTIAL_STAGE_STATUSES
        ):
            row["status"] = "completed"


def _null_empty_mutation(source: dict[str, Any]) -> None:
    """vstvaluationbridge1 (2026-10-26): the host wrote mutation {} instead
    of null; an empty object proposes nothing but was validated as a
    mutation missing every field."""
    if source.get("mutation") == {}:
        source["mutation"] = None


def _normalize_staged_instruction_shape(source: dict[str, Any]) -> None:
    """Normalize the qwkroll1 wrapper and derive staging only from a
    matching create response followed by a consistent instruction readback.
    Existing mutation and evidence validation still checks the terms."""
    raw = source.get("order_instructions")
    if isinstance(raw, dict) and isinstance(raw.get("instructions"), list):
        source["order_instructions"] = raw["instructions"]
    decision = source.get("decision")
    if not isinstance(decision, dict) or decision.get("status") != "recommended":
        return
    if "instruction_staged" in decision:
        return
    wanted = _text(decision.get("ibkr_instruction_id"))
    if not wanted:
        return
    activity = source.get("order_instruction_activity")
    if not isinstance(activity, list):
        return
    for index in range(len(activity) - 1, -1, -1):
        row = activity[index]
        if not isinstance(row, Mapping) or _text(row.get("operation")) != "get":
            continue
        result = row.get("result")
        listing = (
            result.get("instructions") if isinstance(result, Mapping) else result
        )
        if not isinstance(listing, list) or listing != source.get("order_instructions"):
            return
        if not any(
            isinstance(item, Mapping) and _text(item.get("id")) == wanted
            for item in listing
        ):
            return
        created = any(
            isinstance(prior, Mapping)
            and prior.get("operation") == "create"
            and _text(prior.get("instruction_id")) == wanted
            and isinstance(prior.get("result"), Mapping)
            and _text(prior["result"].get("id")) == wanted
            for prior in activity[:index]
        )
        if created:
            decision["instruction_staged"] = True
        return


_REVIEW_STATUS_ALIASES = {
    "not_triggered": "not_observed",
    "triggered": "observed",
}


def _normalize_change_condition_reviews(source: dict[str, Any]) -> None:
    """Normalize qwkroll1's id/not_triggered spellings; leave condition
    lineage and unsupported reviews to validation and visible quarantine."""
    decision = source.get("decision")
    if not isinstance(decision, dict):
        return
    reviews = decision.get("change_condition_reviews")
    if not isinstance(reviews, list):
        return
    for row in reviews:
        if not isinstance(row, dict):
            continue
        if "condition_id" not in row and "id" in row:
            row["condition_id"] = row.pop("id")
        status = row.get("status")
        if isinstance(status, str):
            row["status"] = _REVIEW_STATUS_ALIASES.get(
                status.strip().casefold(), status,
            )


def _drop_empty_change_conditions(source: dict[str, Any]) -> None:
    """Roll readiness (2026-10-25): an empty decision.change_conditions list is
    graded QUALITY at admission but fails execution in cycle_receipt
    (1-8 rows or null). An empty list states nothing, so it becomes null."""
    decision = source.get("decision")
    if isinstance(decision, dict) and decision.get("change_conditions") == []:
        decision["change_conditions"] = None


def _drop_empty_no_change_artifact_refs(source: dict[str, Any]) -> None:
    """fullreview2 (2026-10-25): no_change learning dispositions carried an
    empty artifact_refs list, which the validator forbids. An empty list says
    nothing, so it is dropped; a non-empty one is left to be refused."""
    for row in source.get("learning_stage_dispositions") or ():
        if (
            isinstance(row, dict)
            and row.get("disposition") == "no_change"
            and row.get("artifact_refs") == []
        ):
            del row["artifact_refs"]


_FORECAST_UNIT_ALIASES = {
    "usd": "currency", "eur": "currency", "czk": "currency",
    "gbp": "currency", "$": "currency", "dollars": "currency",
    "%": "percent", "pct": "percent", "percentage": "percent",
    "bps": "basis_points", "bp": "basis_points",
    "x": "ratio", "multiple": "ratio",
    "shares": "count", "contracts": "count", "units": "count",
}


def _normalize_forecast_registrations(source: dict[str, Any]) -> None:
    """qkvqq3earningsquality1 (2026-10-25): the host's first fundamental
    forecast used unit "USD" and supplied expectation.resolution_rule, which
    the runtime derives itself. Map unit aliases onto FORECAST_UNITS and drop
    the derived key so the forecast is validated on its substance."""
    for row in source.get("forecast_registrations") or ():
        if not isinstance(row, dict):
            continue
        for key in ("metric", "benchmark"):
            metric = row.get(key)
            if isinstance(metric, dict) and isinstance(metric.get("unit"), str):
                unit = metric["unit"].strip().casefold()
                metric["unit"] = _FORECAST_UNIT_ALIASES.get(unit, metric["unit"])
        expectation = row.get("expectation")
        if isinstance(expectation, dict):
            expectation.pop("resolution_rule", None)


def _normalize_bare_evidence_refs(source: dict[str, Any]) -> None:
    """Restore the ``finding:``/``stage:`` prefix on bare evidence ids
    (real quarantine vstval1, 2026-10-13: bare finding ids in
    ``decision.change_conditions[].evidence`` dropped every condition).

    Only lists validated against ``finding:<findings[].id>`` /
    ``stage:<cognitive_stages[].stage_id>`` are touched. A string without
    ``:`` that exactly equals a current finding id or a stage id this build
    will emit (core stages plus selected specialists) gets its prefix; every
    other value is left for the validator to report.
    """
    finding_ids = {
        row["id"]
        for row in source.get("findings") or ()
        if isinstance(row, Mapping) and isinstance(row.get("id"), str)
        and row["id"]
    }
    stage_ids = set(CORE_STAGE_IDS)
    agenda = source.get("research_agenda")
    if research_agenda_absent(source):
        stage_ids.update(_research_bound_specialists(source))
    elif isinstance(agenda, Mapping):
        stage_ids.update(
            candidate["candidate_id"]
            for candidate in agenda.get("candidates") or ()
            if isinstance(candidate, Mapping)
            and candidate.get("selected") is True
            and isinstance(candidate.get("candidate_id"), str)
            and candidate["candidate_id"]
        )

    def _rewrite(container: Any, key: str) -> None:
        if not isinstance(container, Mapping):
            return
        refs = container.get(key)
        if not isinstance(refs, list):
            return
        for index, ref in enumerate(refs):
            if not isinstance(ref, str):
                continue
            # vstp1: "finding:X" written for finding id "finding-X".
            if ref.startswith("finding:"):
                rest = ref[len("finding:"):]
                if rest not in finding_ids and f"finding-{rest}" in finding_ids:
                    refs[index] = f"finding:finding-{rest}"
                continue
            if ":" in ref:
                continue
            if ref in finding_ids:
                refs[index] = f"finding:{ref}"
            elif ref in stage_ids:
                refs[index] = f"stage:{ref}"

    decision = source.get("decision")
    if isinstance(decision, Mapping):
        for field in ("change_conditions", "change_condition_reviews"):
            rows = decision.get(field)
            if isinstance(rows, list):
                for row in rows:
                    _rewrite(row, "evidence")
        _rewrite(decision.get("repetition_review"), "evidence_delta")
    updates = source.get("opportunity_updates")
    if isinstance(updates, list):
        for row in updates:
            _rewrite(row, "evidence")
            if isinstance(row, Mapping):
                _rewrite(row.get("revisit"), "evidence")
    for row in source.get("learning_stage_dispositions") or ():
        _rewrite(row, "evidence")
    compact_rows = (
        source.get(STAGE_STATUS_FIELD)
        if uses_compact_stage_status(source) else None
    )
    for row in compact_rows if isinstance(compact_rows, list) else ():
        _rewrite(row, "evidence")


def _research_bound_specialists(source: Mapping[str, Any]) -> list[str]:
    """Protocol v2 slice 2: without an agenda, the specialist stages are the
    host-authored stage_outputs keys (slice 3: stage_status rows) that
    research rows bind to."""
    return research_bound_specialists(
        source.get("research"),
        host_stage_outputs(source),
        core_stage_ids=CORE_STAGE_IDS,
    )


def _compact_stage_issues(
    source: Mapping[str, Any], specialists: Sequence[str],
) -> list[SemanticIssue]:
    """Protocol v2 slice 3: defects of a compact ``stage_status`` list for
    the stages this build emits (core stages plus the specialists)."""
    required = [row[0] for row in CORE_STAGE_GRAPH] + [
        stage_id for stage_id in specialists if stage_id not in CORE_STAGE_IDS
    ]
    current_refs = {f"stage:{stage_id}" for stage_id in required} | {
        f"finding:{finding_id}"
        for row in source.get("findings") or ()
        if isinstance(row, Mapping) and (finding_id := _text(row.get("id")))
    }
    return [
        SemanticIssue(code, pointer, detail)
        for code, pointer, detail in compact_row_issues(
            source.get(STAGE_STATUS_FIELD),
            required_stage_ids=required,
            current_refs=current_refs,
        )
    ]


def _normalize_known_opportunity_follow_up_refs(
    source: dict[str, Any],
    records: Sequence[Mapping[str, Any]],
    *,
    cycle_id: str | None = None,
) -> None:
    """Prefix bare agenda follow-up refs that exactly match known opportunity ids.

    This is purely mechanical. A bare ``follow_up_ref`` is only rewritten when
    it exactly equals an opportunity id already present in the current ledger
    projection. Unknown values stay untouched so the validator can still refuse
    them.
    """
    current, _ = _current_state(records, exclude_cycle_id=cycle_id)
    known_opportunity_ids = set(current)
    if not known_opportunity_ids:
        return
    agenda = source.get("research_agenda")
    if not isinstance(agenda, dict):
        return

    def _rewrite(container: Any) -> None:
        if not isinstance(container, dict):
            return
        follow_up_ref = container.get("follow_up_ref")
        if (
            isinstance(follow_up_ref, str)
            and follow_up_ref in known_opportunity_ids
        ):
            container["follow_up_ref"] = f"opportunity:{follow_up_ref}"

    _rewrite(agenda)
    for candidate in agenda.get("candidates") or ():
        _rewrite(candidate)


def _normalize_specialist_stage_id_alias(source: dict[str, Any]) -> None:
    """Repair the legacy research.stage_id spelling in one unambiguous case."""
    agenda = source.get("research_agenda")
    research = source.get("research")
    if not isinstance(agenda, Mapping) or not isinstance(research, list):
        return
    selected_ids = [
        _text(candidate.get("candidate_id"))
        for candidate in agenda.get("candidates") or ()
        if (
            isinstance(candidate, Mapping)
            and candidate.get("selected") is True
            and _text(candidate.get("candidate_id"))
        )
    ]
    if len(selected_ids) != 1:
        return
    candidate_id = selected_ids[0]
    existing = {
        _text(row.get("specialist_stage_id"))
        for row in research
        if isinstance(row, Mapping) and _text(row.get("specialist_stage_id"))
    }
    if candidate_id in existing:
        return
    aliases = [
        row for row in research
        if (
            isinstance(row, Mapping)
            and not _text(row.get("specialist_stage_id"))
            and _text(row.get("stage_id"))
            and _text(row.get("stage_id")) not in CORE_STAGE_IDS
        )
    ]
    if len(aliases) == 1:
        aliases[0]["specialist_stage_id"] = candidate_id


def _normalize_stale_specialist_stage_ids(source: dict[str, Any]) -> None:
    """Repair a renamed agenda candidate whose research rows (and,
    sometimes, ``stage_outputs`` itself) still cite the old
    ``specialist_stage_id``.

    Narrow and mechanical, in two cases:

    1. ``stage_outputs`` already has a ``X`` entry (the host renamed the
       stage output too) -- rewrite every dangling
       ``research[].specialist_stage_id``, as before.
    2. ``stage_outputs`` has no ``X`` entry, but has exactly one non-core
       key, or exactly one non-core key cited by research explicitly bound
       to the selected candidate. The host
       renamed the agenda candidate but never renamed its stage output.
       That key is the old name for ``X``: rename it
       in ``stage_outputs``, rewrite every dangling
       ``research[].specialist_stage_id`` (including the just-renamed
       key), and rewrite any ``"stage:<old>"`` evidence ref or
       ``/stage_outputs/<old>`` JSON pointer that cites it.

    Ambiguous shapes (multiple selected candidates, multiple cited non-core
    keys, or a stale id that resolves to another real stage) stay untouched so
    ``semantic_selected_specialist_mismatch``/``semantic_stage_output_
    missing`` still fires. All mutation happens only after every guard
    passes, so an aborted repair never leaves a partially-renamed
    candidate.
    """
    agenda = source.get("research_agenda")
    stage_outputs = source.get("stage_outputs")
    research = source.get("research")
    if (
        not isinstance(agenda, Mapping)
        or not isinstance(stage_outputs, Mapping)
        or not isinstance(research, list)
    ):
        return
    selected_ids = [
        _text(candidate.get("candidate_id"))
        for candidate in agenda.get("candidates") or ()
        if (
            isinstance(candidate, Mapping)
            and candidate.get("selected") is True
            and _text(candidate.get("candidate_id"))
        )
    ]
    if len(selected_ids) != 1:
        return
    candidate_id = selected_ids[0]
    stage_keys = set(stage_outputs)
    renamed_from: str | None = None
    if candidate_id not in stage_keys:
        non_core_keys = [key for key in stage_keys if key not in CORE_STAGE_IDS]
        if len(non_core_keys) != 1:
            # qwkroll1 (2026-10-26): a template specialist output
            # (macro_specialist) sat beside the real one. Use the single
            # non-core key that the research rows actually cite.
            cited = {
                _text(row.get("specialist_stage_id"))
                for row in research
                if isinstance(row, Mapping)
                and _text(row.get("candidate_id")) == candidate_id
            } & set(non_core_keys)
            if len(cited) != 1:
                return
            non_core_keys = sorted(cited)
        renamed_from = non_core_keys[0]
        # Prospective only: validate against the post-rename key set
        # before mutating anything, so an aborted repair (a research row
        # citing a genuinely different real stage) leaves the candidate
        # untouched.
        stage_keys = (stage_keys - {renamed_from}) | {candidate_id}
    rows_to_fix = []
    for row in research:
        if not isinstance(row, Mapping):
            continue
        stage_id = _text(row.get("specialist_stage_id"))
        if not stage_id or stage_id == candidate_id:
            continue
        if stage_id in stage_keys:
            return
        rows_to_fix.append(row)
    if renamed_from is not None:
        stage_outputs[candidate_id] = stage_outputs.pop(renamed_from)
    for row in rows_to_fix:
        row["specialist_stage_id"] = candidate_id
    if renamed_from is not None:
        _rewrite_stage_id_refs(source, old_id=renamed_from, new_id=candidate_id)



def probe_semantic_candidate(
    value: Mapping[str, Any],
    *,
    filename: str,
    records: Sequence[Mapping[str, Any]] = (),
) -> list[SemanticIssue]:
    """Enumerate structural defects without synthesizing a candidate."""
    source = deepcopy(dict(value))
    source.setdefault("snapshot", {})
    _normalize_host_work_progress(source)
    if source.get("host_work") is not None:
        try:
            build_semantic_candidate(source, filename=filename, records=records)
        except SemanticCandidateError as error:
            return list(error.issues)
        return []
    _normalize_evidence_wrapper_provenance(source)
    _drop_feedback_memory_distillation_echo(source)
    _lift_nested_tool_call_request(source)
    _link_market_session_evidence_by_call_id(source)
    _normalize_feedback_source_ref_echo(source)
    _normalize_web_source_published_at(source)
    _drop_empty_no_change_artifact_refs(source)
    _normalize_staged_instruction_shape(source)
    _normalize_change_condition_reviews(source)
    _drop_empty_change_conditions(source)
    _null_empty_mutation(source)
    _normalize_partial_stage_status(source)
    _normalize_forecast_registrations(source)
    _drop_attestation_projections(source)
    _normalize_string_projections(source)
    _normalize_specialist_stage_id_alias(source)
    _normalize_dispute_claim_aliases(source)
    _normalize_stale_specialist_stage_ids(source)
    cycle_id = _text(source.get("cycle_id"))
    if not cycle_id and filename.endswith(".semantic.json"):
        derived_cycle_id = Path(filename).name.removesuffix(
            ".semantic.json"
        )
        if derived_cycle_id.startswith("cycle-"):
            cycle_id = derived_cycle_id
    _normalize_known_opportunity_follow_up_refs(
        source,
        records,
        cycle_id=cycle_id or None,
    )
    _normalize_bare_evidence_refs(source)
    _drop_redundant_stray_evidence_calls(source)
    _drop_redundant_nested_evidence_calls(source)
    issues: list[SemanticIssue] = []
    version = source.get("semantic_input_schema_version")
    if version is not None and version != SEMANTIC_INPUT_SCHEMA_VERSION:
        issues.append(SemanticIssue(
            "semantic_schema_version",
            "/semantic_input_schema_version",
        ))
    if "corrects_candidate_id" in source:
        corrects_candidate_id = source.get("corrects_candidate_id")
        if (
            corrects_candidate_id is not None
            and (
                not isinstance(corrects_candidate_id, str)
                or not corrects_candidate_id
                or corrects_candidate_id != corrects_candidate_id.strip()
            )
        ):
            issues.append(SemanticIssue(
                "semantic_corrects_candidate_id",
                "/corrects_candidate_id",
            ))
    if not _text(source.get("cycle_id")):
        try:
            target_name = canonical_target_name(filename)
        except SemanticCandidateError as error:
            issues.extend(error.issues)
        else:
            if not Path(target_name).stem.startswith("cycle-"):
                issues.append(SemanticIssue(
                    "semantic_top_level_missing",
                    "/cycle_id",
                    "cycle_id",
                ))

    declaration = source.get("unchanged_from_prior")
    carry_fields = (
        set(declaration)
        if isinstance(declaration, list)
        else set()
    )
    required = REQUIRED_TOP_LEVEL - {
        field for field in carry_fields
        if field in CARRY_FORWARD_LIMITS
    }
    if research_agenda_optional(source):
        required = required - {"research_agenda"}
    if market_scout_optional(source):
        required = required - {"market_scout_report"}
    if uses_compact_stage_status(source):
        required = required - {"stage_outputs"}
    # Protocol v2 slice 5: rows are needed only when they carry an artifact.
    sparse_learning = sparse_learning_dispositions_allowed(source)
    if sparse_learning:
        required = required - {LEARNING_DISPOSITIONS_FIELD}
    issues.extend(
        SemanticIssue(
            "semantic_top_level_missing",
            f"/{field}",
            field,
        )
        for field in sorted(required - set(source))
    )

    observed_call_ids: dict[str, tuple[dict[str, Any], str]] = {}
    research = source.get("research")
    if isinstance(research, list):
        for research_index, row in enumerate(research):
            pointer = f"/research/{research_index}"
            if not isinstance(row, Mapping):
                issues.append(SemanticIssue(
                    "semantic_research_object",
                    pointer,
                ))
                continue
            calls = row.get("tool_calls")
            if not isinstance(calls, list):
                issues.append(SemanticIssue(
                    "semantic_tool_calls_list",
                    f"{pointer}/tool_calls",
                ))
                continue
            for call_index, call in enumerate(calls):
                call_pointer = f"{pointer}/tool_calls/{call_index}"
                issues.extend(_probe_call(call, pointer=call_pointer))
                issues.extend(_probe_call_id_reuse(
                    call, pointer=call_pointer, observed=observed_call_ids,
                ))

    scout = source.get("market_scout_report")
    if isinstance(scout, Mapping):
        calls = scout.get("tool_calls")
        if calls is not None and not isinstance(calls, list):
            issues.append(SemanticIssue(
                "semantic_tool_calls_list",
                "/market_scout_report/tool_calls",
            ))
        elif isinstance(calls, list):
            for call_index, call in enumerate(calls):
                call_pointer = f"/market_scout_report/tool_calls/{call_index}"
                issues.extend(_probe_call(call, pointer=call_pointer))
                issues.extend(_probe_call_id_reuse(
                    call, pointer=call_pointer, observed=observed_call_ids,
                ))

    evidence_calls = source.get("evidence_calls")
    if isinstance(evidence_calls, list):
        for index, wrapper in enumerate(evidence_calls):
            pointer = f"/evidence_calls/{index}"
            if not isinstance(wrapper, Mapping):
                issues.append(SemanticIssue(
                    "semantic_evidence_call_object",
                    pointer,
                ))
                continue
            producer = _text(wrapper.get("producer"))
            call_input = _evidence_call_input(
                wrapper,
                producer=producer,
            )
            call_pointer = (
                f"{pointer}/call" if "call" in wrapper else pointer
            )
            issues.extend(_probe_call(call_input, pointer=call_pointer))
            issues.extend(_probe_call_id_reuse(
                call_input,
                pointer=call_pointer,
                observed=observed_call_ids,
            ))
            compact = (
                _compact_call_values(call_input)
                if isinstance(call_input, Mapping)
                else {}
            )
            origin = _capture_origin(compact)
            if (
                "projection" not in wrapper
                and origin != "host_summary"
                and producer not in DERIVABLE_EVIDENCE_PRODUCERS
            ):
                issues.append(SemanticIssue(
                    "semantic_evidence_target_missing",
                    pointer,
                    producer,
                ))
            elif producer and producer not in DERIVABLE_EVIDENCE_PRODUCERS:
                # Host summaries skip projection, so an invented producer
                # otherwise surfaces only after the builder, one retry later.
                issues.append(SemanticIssue(
                    "semantic_evidence_producer_invalid",
                    f"{pointer}/producer",
                    producer,
                ))

    agenda = source.get("research_agenda")
    selected: list[str] = []
    selected_rows: list[tuple[int, str]] = []
    if research_agenda_absent(source):
        selected = _research_bound_specialists(source)
    elif isinstance(agenda, Mapping):
        for candidate_index, candidate in enumerate(
            agenda.get("candidates") or ()
        ):
            if (
                isinstance(candidate, Mapping)
                and candidate.get("selected") is True
                and _text(candidate.get("candidate_id"))
            ):
                candidate_id = _text(candidate.get("candidate_id"))
                selected.append(candidate_id)
                selected_rows.append((candidate_index, candidate_id))
        if not selected and not instruction_run_leniency_applies(source):
            # A verified instruction run may select no specialist
            # (instruction_run_leniency); the builder then emits none.
            issues.append(SemanticIssue(
                "semantic_selected_specialist_required",
                "/research_agenda/candidates",
            ))
    research_stage_ids = {
        _text(row.get("specialist_stage_id"))
        for row in source.get("research") or ()
        if (
            isinstance(row, Mapping)
            and _text(row.get("specialist_stage_id"))
        )
    }
    mismatched_selected = set()
    for candidate_index, candidate_id in selected_rows:
        if candidate_id in research_stage_ids:
            continue
        mismatched_selected.add(candidate_id)
        issues.append(SemanticIssue(
            "semantic_selected_specialist_mismatch",
            f"/research_agenda/candidates/{candidate_index}/candidate_id",
            (
                f"candidate_id={candidate_id};"
                "specialist_stage_ids="
                + "|".join(sorted(research_stage_ids))
            ),
        ))
    stage_outputs = source.get("stage_outputs")
    if uses_compact_stage_status(source):
        issues.extend(_compact_stage_issues(source, [
            item for item in selected if item not in mismatched_selected
        ]))
    elif isinstance(stage_outputs, Mapping):
        actual = sorted(str(key) for key in stage_outputs)
        for stage_id in [
            *CORE_STAGE_IDS,
            *(item for item in selected if item not in mismatched_selected),
        ]:
            pointer = f"/stage_outputs/{_pointer_token(stage_id)}"
            stage = stage_outputs.get(stage_id)
            if stage is None:
                issues.append(SemanticIssue(
                    "semantic_stage_output_missing",
                    pointer,
                    "actual_keys=" + "|".join(actual),
                ))
                continue
            if not isinstance(stage, Mapping):
                issues.append(SemanticIssue(
                    "semantic_stage_output_object",
                    pointer,
                ))
                continue
            for field in STAGE_OUTPUT_REQUIRED_FIELDS:
                if field not in stage:
                    issues.append(SemanticIssue(
                        "semantic_stage_field_missing",
                        f"{pointer}/{field}",
                        field,
                    ))
    elif stage_outputs is not None:
        issues.append(SemanticIssue(
            "semantic_stage_outputs_object",
            "/stage_outputs",
        ))

    dispositions = source.get("learning_stage_dispositions")
    if isinstance(dispositions, list):
        observed = {
            _text(row.get("stage_id"))
            for row in dispositions
            if isinstance(row, Mapping)
        }
        for stage_id in (
            "learning_audit",
            "meta_research",
            "self_improvement",
        ):
            # Protocol v2 slice 5: an omitted stage is implied no_change.
            if stage_id not in observed and not sparse_learning:
                issues.append(SemanticIssue(
                    "semantic_learning_disposition_missing",
                    "/learning_stage_dispositions",
                    stage_id,
                ))
    elif dispositions is not None:
        issues.append(SemanticIssue(
            "semantic_learning_dispositions_list",
            "/learning_stage_dispositions",
        ))

    unique = {
        (issue.code, issue.pointer, issue.detail): issue
        for issue in issues
    }
    return [
        unique[key] for key in sorted(
            unique,
            key=lambda item: (item[1], item[0], item[2]),
        )
    ]


def _evidence_call_input(
    wrapper: Mapping[str, Any],
    *,
    producer: str,
) -> Any:
    value = wrapper.get("call")
    if (
        isinstance(value, Mapping)
        and value
        and set(value) <= {"action", "arguments"}
        and any(key in wrapper for key in ("tool_call_id", "result"))
    ):
        # Flattened row (real refusal euroauto3, 2026-10-13): call fields sit
        # on the wrapper and ``call`` holds only the action envelope. Same
        # data one level up; rebuild the flat call form.
        flattened = {
            key: deepcopy(item)
            for key, item in wrapper.items()
            if key not in {"producer", "projection", "market_region", "call"}
        }
        flattened.setdefault("action", deepcopy(value.get("action")))
        flattened.setdefault("arguments", deepcopy(value.get("arguments", {})))
        value = flattened
    if value is None:
        value = {
            key: deepcopy(item)
            for key, item in wrapper.items()
            if key not in {"producer", "projection", "market_region"}
        }
    if not isinstance(value, Mapping):
        return value
    result = deepcopy(dict(value))
    result.setdefault("kind", "connector_lookup")
    default_tool = EVIDENCE_TOOL_DEFAULTS.get(producer)
    if default_tool:
        result.setdefault("tool", default_tool)
    return result


def _evidence_call_raw_result(wrapper: Mapping[str, Any]) -> Any:
    """Peek at a raw (pre-canonicalization) evidence_calls wrapper's result,
    under either its flat or ``{"call": {...}}``-nested shape."""
    call = wrapper.get("call")
    source = call if isinstance(call, Mapping) else wrapper
    return source.get("result")


def _has_sanctioned_portfolio_balance_evidence(
    evidence_calls: Sequence[Any],
) -> bool:
    """True when this cycle already carries a sanctioned ``portfolio``
    evidence call whose own connector result binds
    ``/snapshot/net_liquidation_value`` or ``/snapshot/cash`` (the same
    top-level keys ``_SNAPSHOT_DERIVATION_TARGETS["portfolio"]`` reads).
    Used to decide whether a stray, unsanctioned account_summary/balances
    row is genuinely redundant, not the only balance evidence this cycle.
    """
    for wrapper in evidence_calls:
        if not isinstance(wrapper, Mapping):
            continue
        if _text(wrapper.get("producer")) != "portfolio":
            continue
        result = _evidence_call_raw_result(wrapper)
        if isinstance(result, Mapping) and (
            _PORTFOLIO_BALANCE_RESULT_KEYS & set(result)
        ):
            return True
    return False


def _nested_duplicate_call_identity(value: Mapping[str, Any]) -> dict[str, Any]:
    """Return the semantic identity used when the same call is referenced twice.

    Capture-envelope metadata is intentionally excluded. It describes how the
    host captured an already-identical observation, while the call ID, tool,
    action, arguments, result, and observation time establish whether the two
    rows are actually the same evidence call. This matches the existing
    tool-call ID conflict boundary used by _probe_call_id_reuse.
    """
    compact = _compact_call_values(value)
    return {
        field: deepcopy(compact[field])
        for field in (
            "tool_call_id",
            "kind",
            "tool",
            "action",
            "arguments",
            "result",
            "observed_at",
        )
        if field in compact
    }


def _nested_duplicate_calls_equal(
    left: Mapping[str, Any],
    right: Mapping[str, Any],
) -> bool:
    """Compare two evidence calls at the semantic call-identity boundary."""
    left_identity = _nested_duplicate_call_identity(left)
    right_identity = _nested_duplicate_call_identity(right)
    required = (
        "tool_call_id",
        "kind",
        "tool",
        "action",
        "arguments",
        "result",
        "observed_at",
    )
    if any(
        field not in left_identity or field not in right_identity
        for field in required
    ):
        return False
    return all(
        _canonical_equal(left_identity[field], right_identity[field])
        for field in required
    )


def _drop_redundant_nested_evidence_calls(
    value: dict[str, Any],
) -> list[dict[str, Any]]:
    """Drop semantic duplicate top-level evidence rows already preserved in
    their canonical nested section.

    market_scout_report.tool_calls and research[].tool_calls are the
    authoritative locations for those observations. A host can repeat the
    same call in top-level evidence_calls with richer or differently shaped
    capture-envelope metadata. When the semantic call identity matches, the
    top-level row adds no evidence and can be removed mechanically. A reused
    ID with different call identity is never removed and continues to fail
    the existing checks.
    """
    evidence_calls = value.get("evidence_calls")
    if not isinstance(evidence_calls, list) or not evidence_calls:
        return []

    nested_by_producer: dict[str, list[tuple[str, Mapping[str, Any]]]] = {
        "market_scout": [],
        "research": [],
    }
    scout = value.get("market_scout_report")
    if isinstance(scout, Mapping):
        calls = scout.get("tool_calls")
        if isinstance(calls, list):
            nested_by_producer["market_scout"].extend(
                (f"/market_scout_report/tool_calls/{index}", call)
                for index, call in enumerate(calls)
                if isinstance(call, Mapping)
            )
    research = value.get("research")
    if isinstance(research, list):
        for research_index, row in enumerate(research):
            if not isinstance(row, Mapping):
                continue
            calls = row.get("tool_calls")
            if not isinstance(calls, list):
                continue
            nested_by_producer["research"].extend(
                (
                    f"/research/{research_index}/tool_calls/{call_index}",
                    call,
                )
                for call_index, call in enumerate(calls)
                if isinstance(call, Mapping)
            )

    kept: list[Any] = []
    dropped: list[dict[str, Any]] = []
    for index, wrapper in enumerate(evidence_calls):
        producer = (
            _text(wrapper.get("producer"))
            if isinstance(wrapper, Mapping)
            else ""
        )
        if producer not in nested_by_producer:
            kept.append(wrapper)
            continue
        call_input = _evidence_call_input(
            wrapper,
            producer=producer,
        )
        if not isinstance(call_input, Mapping):
            kept.append(wrapper)
            continue
        compact = _nested_duplicate_call_identity(call_input)
        call_id = _text(compact.get("tool_call_id"))
        if not call_id:
            kept.append(wrapper)
            continue
        match_pointer = None
        for nested_pointer, nested_call in nested_by_producer[producer]:
            nested_identity = _nested_duplicate_call_identity(nested_call)
            if (
                _text(nested_identity.get("tool_call_id")) == call_id
                and _nested_duplicate_calls_equal(call_input, nested_call)
            ):
                match_pointer = nested_pointer
                break
        if match_pointer is None:
            kept.append(wrapper)
            continue
        dropped.append({
            "evidence_call_index": index,
            "producer": producer,
            "tool_call_id": call_id,
            "nested_pointer": match_pointer,
            "reason": "exact_duplicate_of_nested_tool_call",
        })
    if dropped:
        value["evidence_calls"] = kept
    return dropped

def _drop_redundant_stray_evidence_calls(
    value: dict[str, Any],
) -> list[dict[str, Any]]:
    """Drop a stray top-level account_summary/balances evidence row instead
    of failing the whole build, when it is genuinely redundant.

    The host occasionally emits an extra evidence_calls row for the
    connector's raw account-summary/balances shape. Its producer is not
    one of the sanctioned EVIDENCE_PRODUCERS/DERIVABLE_EVIDENCE_PRODUCERS,
    so it has no projection target and no EVIDENCE_TOOL_DEFAULTS entry,
    and fails semantic_evidence_target_missing/semantic_tool_call_missing
    every time. When this same cycle already carries a sanctioned
    ``portfolio`` call binding /snapshot/net_liquidation_value or
    /snapshot/cash, the row is strictly redundant: dropping it is less
    account data in the canonical candidate, never more. When there is NO
    such sanctioned balance evidence, the row is left in place and keeps
    failing -- it may be the only balance evidence this cycle has.

    Mutates ``value["evidence_calls"]`` in place (removing dropped rows)
    and returns an audit record per drop: which original index, producer,
    and tool_call_id, and why. Called identically from
    probe_semantic_candidate (so the drop is invisible to the preflight
    check) and build_semantic_candidate (so the audit trail is available
    on BuiltSemanticCandidate.dropped_evidence_calls).
    """
    evidence_calls = value.get("evidence_calls")
    if not isinstance(evidence_calls, list) or not evidence_calls:
        return []
    if not _has_sanctioned_portfolio_balance_evidence(evidence_calls):
        return []
    kept: list[Any] = []
    dropped: list[dict[str, Any]] = []
    for index, wrapper in enumerate(evidence_calls):
        producer = (
            _text(wrapper.get("producer"))
            if isinstance(wrapper, Mapping)
            else ""
        )
        if producer in _STRAY_REDUNDANT_EVIDENCE_PRODUCERS:
            call = wrapper.get("call") if isinstance(wrapper, Mapping) else None
            call_source = call if isinstance(call, Mapping) else wrapper
            dropped.append({
                "evidence_call_index": index,
                "producer": producer,
                "tool_call_id": (
                    _text(call_source.get("tool_call_id"))
                    if isinstance(call_source, Mapping)
                    else ""
                ),
                "reason": "redundant_with_portfolio_balances",
            })
            continue
        kept.append(wrapper)
    if dropped:
        value["evidence_calls"] = kept
    return dropped


def _selected_specialists(agenda: Any) -> list[str]:
    if not isinstance(agenda, Mapping):
        raise SemanticCandidateError((
            SemanticIssue(
                "semantic_research_agenda_object",
                "/research_agenda",
            ),
        ))
    selected = []
    for index, candidate in enumerate(agenda.get("candidates") or ()):
        if not isinstance(candidate, Mapping):
            continue
        if candidate.get("selected") is True:
            candidate_id = _text(candidate.get("candidate_id"))
            if candidate_id:
                selected.append(candidate_id)
    if not selected:
        raise SemanticCandidateError((
            SemanticIssue(
                "semantic_selected_specialist_required",
                "/research_agenda/candidates",
            ),
        ))
    return selected


def _stage_row(
    stage_id: str,
    phase: str,
    depends_on: Sequence[str],
    value: Any,
    *,
    extra_output: Mapping[str, Any] | None,
    pointer_map: dict[str, str],
    index: int,
    source_pointer: str | None = None,
) -> dict[str, Any]:
    pointer = source_pointer or f"/stage_outputs/{_pointer_token(stage_id)}"
    if value is None:
        raise SemanticCandidateError((
            SemanticIssue(
                "semantic_stage_output_missing",
                pointer,
                stage_id,
            ),
        ))
    if not isinstance(value, Mapping):
        raise SemanticCandidateError((
            SemanticIssue("semantic_stage_output_object", pointer),
        ))
    issues = [
        SemanticIssue(
            "semantic_stage_field_missing",
            f"{pointer}/{field}",
            field,
        )
        for field in STAGE_OUTPUT_REQUIRED_FIELDS
        if field not in value
    ]
    if issues:
        raise SemanticCandidateError(issues)
    output = {
        key: deepcopy(item)
        for key, item in value.items()
        if key not in STAGE_MECHANIC_FIELDS
    }
    evidence_status = output.get("evidence_status")
    # Protocol v2 slice 3: a compact-v1 output keeps its not_provided marker.
    compact_output = is_compact_stage_output(output)
    if not compact_output and evidence_status in EVIDENCE_STATUS_ALIASES:
        output["evidence_status"] = EVIDENCE_STATUS_ALIASES[evidence_status]
    elif (
        not compact_output
        and "evidence_status" in output
        and evidence_status not in COGNITIVE_EVIDENCE_STATUS_VALUES
    ):
        # vstp1 wrote "complete" (stage completion, not evidence quality).
        # "unknown" is the one label that never overclaims evidence.
        output["evidence_status"] = "unknown"
    if extra_output:
        output.update(deepcopy(dict(extra_output)))
    canonical_pointer = f"/cognitive_stages/{index}"
    pointer_map[canonical_pointer] = pointer
    pointer_map[f"{canonical_pointer}/output"] = pointer
    return {
        "stage_id": stage_id,
        "phase": phase,
        "depends_on": list(depends_on),
        "required": True,
        "status": value.get("status"),
        "tools_used": deepcopy(value.get("tools_used")),
        "output": output,
    }


def _market_session_markets(value: Any) -> list[Any]:
    """Return market rows from either accepted candidate shape.

    The semantic input may arrive with `market_sessions` as the canonical
    object (`{"markets": [...]}`) or as the raw market-row list. Builder-time
    access must not crash on the latter; downstream schema validation still
    owns the canonical object contract.
    """
    if isinstance(value, Mapping):
        markets = value.get("markets")
        return markets if isinstance(markets, list) else []
    if isinstance(value, list):
        return value
    return []


def _market_region_for_evidence_call(
    sessions: Any,
    wrapper: Mapping[str, Any],
    call: Mapping[str, Any],
) -> str:
    """Resolve a market evidence call to exactly one current-cycle market.

    An explicit region remains the primary binding. If it is omitted, the
    market's evidence_tool_call_ids provides a deterministic identity link.
    Zero or multiple matches stay unresolved rather than guessing a target.
    """
    explicit_region = _text(wrapper.get("market_region"))
    if explicit_region:
        return explicit_region
    call_id = _text(call.get("tool_call_id"))
    if not call_id:
        return ""
    matches = []
    for market in _market_session_markets(sessions):
        if not isinstance(market, Mapping):
            continue
        call_ids = market.get("evidence_tool_call_ids")
        if not isinstance(call_ids, list) or call_id not in call_ids:
            continue
        region = _text(market.get("region"))
        if region:
            matches.append(region)
    return matches[0] if len(matches) == 1 else ""


def _validate_market_session_evidence_times(
    sessions: Any,
    canonicalized_calls: Sequence[tuple[int, str, Mapping[str, Any], str, Mapping[str, Any]]],
) -> None:
    """Require captured market-session calls to be contemporaneous with the envelope.

    The market-session envelope is authoritative for the cycle observation time.
    Each top-level market_sessions connector call must be captured within the
    same bounded skew so stale regional clocks cannot silently feed a current
    cycle. The same 15-minute boundary used by market_sessions.validate_market_sessions
    is used here.
    """
    if not isinstance(sessions, Mapping):
        return
    envelope_observed_at = _parse_market_timestamp(sessions.get("observed_at"))
    if envelope_observed_at is None:
        return
    for index, pointer, wrapper, producer, call in canonicalized_calls:
        if producer != "market_sessions":
            continue
        observed_at = _parse_market_timestamp(call.get("provenance", {}).get("observed_at"))
        if observed_at is None:
            continue
        delta_seconds = abs((observed_at - envelope_observed_at).total_seconds())
        if delta_seconds > MAX_OBSERVATION_SKEW_SECONDS:
            region = _market_region_for_evidence_call(sessions, wrapper, call) or "unknown"
            raise SemanticCandidateError((
                SemanticIssue(
                    "semantic_market_session_evidence_time_mismatch",
                    f"{pointer}/call/observed_at",
                    f"region={region};delta_seconds={int(delta_seconds)}",
                ),
            ))


def _derive_projection(
    producer: str,
    result: Any,
    canonical: Mapping[str, Any],
    *,
    market_region: str,
    pointer: str,
) -> dict[str, Any] | None:
    if producer == "market_sessions" and market_region:
        sessions = canonical.get("market_sessions")
        markets = _market_session_markets(sessions)
        index = next((
            index for index, market in enumerate(markets)
            if isinstance(market, Mapping)
            and _text(market.get("region")).upper() == market_region.upper()
        ), None)
        target_prefix = (
            "/market_sessions/markets"
            if isinstance(sessions, Mapping)
            else "/market_sessions"
        )
        targets = (
            [f"{target_prefix}/{index}/is_open"]
            if index is not None
            else []
        )
    elif producer == "portfolio":
        targets = [
            path for path in (
                "/snapshot/net_liquidation_value",
                "/snapshot/cash",
                "/snapshot/positions",
            )
            if _pointer_exists(canonical, path)
        ]
    elif producer == "saved_instructions":
        targets = [
            path for path in (
                "/order_instructions",
                "/snapshot/order_instructions",
                "/snapshot/saved_order_instructions",
            )
            if _pointer_exists(canonical, path)
        ]
    elif producer == "account_orders":
        targets = [
            "/snapshot/open_orders"
        ] if _pointer_exists(canonical, "/snapshot/open_orders") else []
    elif producer == "account_trades":
        targets = [
            "/snapshot/trades"
        ] if _pointer_exists(canonical, "/snapshot/trades") else []
    else:
        targets = []
    if not targets:
        raise SemanticCandidateError((
            SemanticIssue(
                "semantic_evidence_target_missing",
                pointer,
                producer,
            ),
        ))
    bindings = []
    for target_path in targets:
        target = json_pointer_value(canonical, target_path)
        try:
            source_path = _source_path_for_target(
                result,
                target,
                target_path,
            )
        except SemanticCandidateError as error:
            if (
                len(error.issues) == 1
                and error.issues[0].code
                == "semantic_projection_source_ambiguous"
                and error.issues[0].detail == "matches=0"
            ):
                continue
            raise
        bindings.append({
            "source_path": source_path,
            "target_path": target_path,
        })
    if not bindings:
        return None
    return {"extractor": "json_pointer_v1", "bindings": bindings}


# Evidence-connector shape mapping only (mechanical plumbing, not a
# strategy/threshold): which absent canonical target each producer's
# top-level result key can fill, taken from the accepted, drift-free
# cycles that already use these key names (two accepted operator
# cycles). A producer/target pair not listed here is never derived.
_SNAPSHOT_DERIVATION_TARGETS: dict[str, tuple[tuple[str, tuple[str, ...]], ...]] = {
    "portfolio": (
        ("/snapshot/net_liquidation_value", ("net_liquidation_value",)),
        ("/snapshot/cash", ("cash",)),
        ("/snapshot/positions", ("positions",)),
    ),
    "saved_instructions": (
        (
            "/snapshot/order_instructions",
            ("instructions", "order_instructions"),
        ),
        ("/order_instructions", ("instructions", "order_instructions")),
    ),
    "account_orders": (
        ("/snapshot/open_orders", ("orders", "open_orders")),
    ),
    "account_trades": (
        ("/snapshot/trades", ("trades",)),
    ),
}


def _wrap_bare_saved_instructions_result(
    producer: str, call: dict[str, Any],
) -> None:
    """Key a bare-list saved_instructions connector result as
    ``{"instructions": [...]}`` (real refusal qzjdeliverable6, 2026-10-23).

    The IBKR read returned the instruction list itself, and a json_pointer_v1
    binding cannot address a result root, so ``/order_instructions`` could
    neither be derived nor bound. Same mechanical wrap as the string
    connector result -> ``{"text": ...}`` in ``_canonical_call``: the list is
    kept exactly. Any other shape (or a list holding a non-object) is left
    alone so the existing refusal still fires.
    """
    if producer != "saved_instructions":
        return
    if call["provenance"].get("result_origin") != "connector_response":
        return
    result = call.get("result")
    if isinstance(result, list) and all(
        isinstance(item, Mapping) for item in result
    ):
        call["result"] = {"instructions": result}


def _normalize_attested_result_origin(
    producer: str, call: dict[str, Any],
) -> None:
    """Let the attestation result decide a contradictory origin pair (real
    refusal qzjaccount9, 2026-10-23): ``capture_origin`` host_attestation
    with ``result_origin`` connector_response on an account producer whose
    result is a valid value-free attestation is an attestation. A result
    that fails the attestation validators keeps the declared origin, so
    the existing capture/projection refusals still fire."""
    if producer not in ACCOUNT_ATTESTATION_PRODUCERS:
        return
    provenance = call["provenance"]
    if (
        provenance["capture"].get("capture_origin") != "host_attestation"
        or provenance.get("result_origin") != "connector_response"
    ):
        return
    if validate_attestation_shape(producer, call.get("result")):
        return
    provenance["result_origin"] = "host_attestation"


def _snapshot_derivation_source(
    result: Any, keys: tuple[str, ...],
) -> tuple[bool, Any, str]:
    if not isinstance(result, Mapping):
        return False, None, ""
    for key in keys:
        if key in result:
            return True, result[key], key
    return False, None, ""


def _derive_snapshot_from_evidence(
    canonical: dict[str, Any],
    evidence_records: Sequence[tuple[int, str, Mapping[str, Any]]],
) -> tuple[list[SemanticIssue], list[dict[str, Any]]]:
    """Fill an absent snapshot/order_instructions target from this cycle's
    own evidence connector results.

    The host used to keep two copies of the same IBKR read: once inside
    ``evidence_calls[*].call.result`` (the connector response) and again,
    independently re-keyed, as ``snapshot.*``. The copies drifted
    (re-keyed, trimmed, stale), so ``_derive_projection`` below could not
    find an exact subtree and the cycle was refused with
    ``evidence_projection_missing``. Only an ABSENT target is filled here
    -- a host-supplied value (even one that later fails to bind) is left
    untouched -- and only ``connector_response`` results are read (a
    ``host_summary`` string is never a structured source).

    When two-plus calls of the right producer carry the same top-level key
    with DIFFERENT values, deriving would silently pick a winner among
    conflicting connector reads. The target is left absent instead (the
    existing ``evidence_projection_missing`` check still fires downstream)
    and a ``semantic_snapshot_derivation_ambiguous`` issue is returned so
    the conflict is visible rather than silently resolved.
    """
    per_target: dict[str, list[tuple[int, str, Any, str]]] = {}
    for index, producer, call in evidence_records:
        provenance = call.get("provenance")
        if not isinstance(provenance, Mapping):
            continue
        if provenance.get("result_origin") != "connector_response":
            continue
        result = call.get("result")
        for target_path, keys in _SNAPSHOT_DERIVATION_TARGETS.get(
            producer, (),
        ):
            found, value, key = _snapshot_derivation_source(result, keys)
            if found:
                per_target.setdefault(target_path, []).append((
                    index,
                    _text(call.get("tool_call_id")),
                    value,
                    key,
                ))

    issues: list[SemanticIssue] = []
    derivations: list[dict[str, Any]] = []
    for target_path, sources in per_target.items():
        if _pointer_exists(canonical, target_path):
            continue
        first_value = sources[0][2]
        if any(
            not _canonical_equal(first_value, value)
            for _index, _call_id, value, _key in sources[1:]
        ):
            issues.append(SemanticIssue(
                "semantic_snapshot_derivation_ambiguous",
                target_path,
                ",".join(
                    call_id or str(index)
                    for index, call_id, _value, _key in sources
                ),
            ))
            continue
        if target_path.startswith("/snapshot/"):
            snapshot = canonical.get("snapshot")
            if not isinstance(snapshot, dict):
                continue
            snapshot[target_path.rsplit("/", 1)[-1]] = deepcopy(first_value)
        else:
            canonical[target_path[1:]] = deepcopy(first_value)
        source_index, source_call_id, _value, source_key = sources[0]
        derivations.append({
            "target_path": target_path,
            "evidence_call_index": source_index,
            "tool_call_id": source_call_id,
            "source_path": "/" + _pointer_token(source_key),
        })
    return issues, derivations


def _bind_derived_targets(
    projection: Any,
    index: int,
    derivations: Sequence[Mapping[str, Any]],
) -> Any:
    """Add a binding for every target the builder filled from THIS call's
    result, when the host declared an explicit json_pointer_v1 projection
    that does not already bind it. The value was copied from that exact
    source path, so the binding states a fact rather than inventing one;
    without it the coverage check reports the derived target missing."""
    if not (
        isinstance(projection, dict)
        and projection.get("extractor") == "json_pointer_v1"
        and isinstance(projection.get("bindings"), list)
    ):
        return projection
    bound = {
        binding.get("target_path")
        for binding in projection["bindings"]
        if isinstance(binding, Mapping)
    }
    for derivation in derivations:
        source_path = derivation.get("source_path")
        target_path = derivation.get("target_path")
        if (
            derivation.get("evidence_call_index") == index
            and isinstance(source_path, str)
            and target_path not in bound
        ):
            projection["bindings"].append({
                "source_path": source_path,
                "target_path": target_path,
            })
            bound.add(target_path)
    return projection


def _derive_snapshot_from_attestation(
    canonical: dict[str, Any],
    evidence_records: Sequence[tuple[int, str, Mapping[str, Any]]],
) -> tuple[list[SemanticIssue], list[dict[str, Any]]]:
    """Fill snapshot targets from a ``host_attestation`` evidence call (#416):
    the value-free counterpart to ``_derive_snapshot_from_evidence`` above.

    Unlike that function's soft "leave it absent" handling of an ambiguous
    connector read, every failure mode here is a hard refusal: a shape
    violation, a forbidden key, a host-supplied snapshot value that
    conflicts with the attestation, or an attested-and-raw producer in the
    same cycle are all "account_attestation_invalid:<producer>:<reason>",
    raised immediately rather than left for a generic
    ``evidence_projection_missing`` to surface one retry later.
    """
    by_producer: dict[str, list[tuple[int, str, Any]]] = {}
    raw_producers: set[str] = set()
    for index, producer, call in evidence_records:
        if producer not in ACCOUNT_ATTESTATION_PRODUCERS:
            continue
        provenance = call.get("provenance")
        origin = (
            provenance.get("result_origin")
            if isinstance(provenance, Mapping)
            else None
        )
        if origin == "connector_response":
            raw_producers.add(producer)
        elif origin == "host_attestation":
            by_producer.setdefault(producer, []).append((
                index, _text(call.get("tool_call_id")), call.get("result"),
            ))

    issues: list[SemanticIssue] = []
    derivations: list[dict[str, Any]] = []
    for producer, rows in by_producer.items():
        pointer = f"/evidence_calls/{rows[0][0]}/call/result"
        if producer in raw_producers:
            issues.append(SemanticIssue(
                f"account_attestation_invalid:{producer}:mixed_origin",
                pointer,
            ))
            continue
        if len(rows) > 1:
            first_result = rows[0][2]
            if any(
                not _canonical_equal(first_result, result)
                for _index, _call_id, result in rows[1:]
            ):
                issues.append(SemanticIssue(
                    "semantic_snapshot_derivation_ambiguous",
                    pointer,
                    ",".join(
                        call_id or str(index)
                        for index, call_id, _result in rows
                    ),
                ))
                continue
        index, call_id, result = rows[0]
        shape_issues = validate_attestation_shape(producer, result)
        if shape_issues:
            issues.extend(
                SemanticIssue(
                    f"account_attestation_invalid:{producer}:{reason}",
                    pointer,
                )
                for reason in shape_issues
            )
            continue
        producer_conflict = False
        if producer == "portfolio":
            for field in ATTESTED_PORTFOLIO_FORBIDDEN_SNAPSHOT_FIELDS:
                if _pointer_exists(canonical, f"/snapshot/{field}"):
                    issues.append(SemanticIssue(
                        f"account_attestation_invalid:portfolio:"
                        f"raw_value_present:{field}",
                        f"/snapshot/{field}",
                    ))
                    producer_conflict = True
        for target_path in ATTESTED_SNAPSHOT_TARGETS[producer]:
            attested_value = attested_snapshot_value(target_path, result)
            if _pointer_exists(canonical, target_path):
                existing = json_pointer_value(canonical, target_path)
                if not _canonical_equal(existing, attested_value):
                    issues.append(SemanticIssue(
                        f"account_attestation_invalid:{producer}:"
                        "snapshot_conflict",
                        target_path,
                    ))
                continue
            if producer_conflict:
                continue
            snapshot = canonical.get("snapshot")
            if not isinstance(snapshot, dict):
                continue
            snapshot[target_path.rsplit("/", 1)[-1]] = deepcopy(
                attested_value,
            )
            derivations.append({
                "target_path": target_path,
                "evidence_call_index": index,
                "tool_call_id": call_id,
                "via": "host_attestation",
            })
    return issues, derivations


def _derive_bound_targets_from_projections(
    canonical: dict[str, Any],
    calls: Sequence[tuple[int, Mapping[str, Any], Mapping[str, Any]]],
) -> tuple[list[SemanticIssue], list[dict[str, Any]]]:
    """Fill an ABSENT binding target from the value its own declared
    ``json_pointer_v1`` binding names in this cycle's connector result.

    IBKR names fields differently from the snapshot (e.g. account summary
    ``/net_liquidation`` -> ``/snapshot/net_liquidation_value``), so the
    key-match derivation above cannot reach them and the host had to copy
    each value by hand. The host still declares every binding; this only
    performs the copy the equality check would demand. A host-supplied target
    is never overwritten, only ``connector_response`` results are read, an
    unresolvable source is left for the existing ``unresolved`` refusal, and
    two bindings that would write different values to one target leave it
    absent with ``semantic_snapshot_derivation_ambiguous``.
    """
    per_target: dict[str, list[tuple[int, str, Any]]] = {}
    for index, wrapper, call in calls:
        provenance = call.get("provenance")
        if not isinstance(provenance, Mapping):
            continue
        if provenance.get("result_origin") != "connector_response":
            continue
        projection = wrapper.get("projection")
        if not isinstance(projection, Mapping):
            continue
        if projection.get("extractor") != "json_pointer_v1":
            continue
        result = call.get("result")
        if isinstance(result, Mapping) and "$artifact" in result:
            continue
        for binding in projection.get("bindings") or ():
            if not isinstance(binding, Mapping):
                continue
            source_path = binding.get("source_path")
            target_path = binding.get("target_path")
            if not (
                isinstance(source_path, str)
                and isinstance(target_path, str)
                and target_path.startswith("/")
                and "~" not in target_path
                and target_path.count("/") <= 2
            ):
                continue
            try:
                value = json_pointer_value(result, source_path)
            except (KeyError, ValueError):
                continue
            per_target.setdefault(target_path, []).append((
                index, _text(call.get("tool_call_id")), value,
            ))

    issues: list[SemanticIssue] = []
    derivations: list[dict[str, Any]] = []
    for target_path, sources in per_target.items():
        if _pointer_exists(canonical, target_path):
            continue
        first_value = sources[0][2]
        if any(
            not _canonical_equal(first_value, value)
            for _index, _call_id, value in sources[1:]
        ):
            issues.append(SemanticIssue(
                "semantic_snapshot_derivation_ambiguous",
                target_path,
                ",".join(
                    call_id or str(index)
                    for index, call_id, _value in sources
                ),
            ))
            continue
        parts = target_path[1:].split("/")
        if len(parts) == 1:
            canonical[parts[0]] = deepcopy(first_value)
        else:
            parent = canonical.get(parts[0])
            if not isinstance(parent, dict):
                continue
            parent[parts[1]] = deepcopy(first_value)
        source_index, source_call_id, _value = sources[0]
        derivations.append({
            "target_path": target_path,
            "evidence_call_index": source_index,
            "tool_call_id": source_call_id,
            "via": "declared_binding",
        })
    return issues, derivations


def _fill_schedule_context_mechanics(
    canonical: dict[str, Any],
    *,
    schedule_contract: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    """Fill ABSENT schedule_context mechanical constants from the active
    schedule contract.

    Real traffic showed the host reconstructing ``schedule_context`` from
    memory instead of copying it from
    ``next_candidate_template.schedule_context``, omitting
    ``schema_version``/``task_id`` while adding echo keys the template never
    emits. Only an ABSENT field is filled here -- a host-supplied value, even
    a wrong one, is left untouched so ``validate_schedule_context`` in
    schedule_ledger.py still refuses it (a wrong task_id must still fail).
    The host's own claims about ``trigger``, ``intervention``,
    ``started_at``, ``expected_slot`` and ``source_observed_at`` are never
    touched here -- Gate A/B provenance depends on those being exactly what
    the host claimed.
    """
    context = canonical.get("schedule_context")
    if not isinstance(context, dict):
        return []
    filled: list[dict[str, Any]] = []
    if "schema_version" not in context:
        context["schema_version"] = SCHEDULE_CONTEXT_SCHEMA_VERSION
        filled.append({
            "field": "schema_version",
            "value": SCHEDULE_CONTEXT_SCHEMA_VERSION,
            "source": "fixed_default",
        })
    if (
        "task_id" not in context
        and schedule_contract is not None
        and isinstance(schedule_contract.get("task_id"), str)
    ):
        context["task_id"] = schedule_contract["task_id"]
        filled.append({
            "field": "task_id",
            "value": schedule_contract["task_id"],
            "source": "schedule_contract",
        })
    if (
        "platform_run_id" in context
        and context.get("platform_run_id") is None
        and "platform_run_id_status" not in context
    ):
        context["platform_run_id_status"] = "unavailable"
        filled.append({
            "field": "platform_run_id_status",
            "value": "unavailable",
            "source": "fixed_default",
        })
    return filled


def _pointer_exists(value: Mapping[str, Any], path: str) -> bool:
    try:
        json_pointer_value(value, path)
    except (KeyError, ValueError):
        return False
    return True


def _finalized_cycle_ids(
    records: Sequence[Mapping[str, Any]],
) -> set[str]:
    return {
        _text((record.get("payload") or {}).get("cycle_id"))
        for record in records
        if record.get("record_type") == "cycle_finalization"
        and isinstance(record.get("payload"), Mapping)
        and _text((record.get("payload") or {}).get("cycle_id"))
    }


def _latest_finalized_stage_field(
    records: Sequence[Mapping[str, Any]],
    *,
    field: str,
) -> tuple[Any, str, int] | None:
    stage_id = CARRY_FORWARD_STAGE_IDS[field]
    finalized = _finalized_cycle_ids(records)
    for record in reversed(records):
        if record.get("record_type") != "cycle_stage":
            continue
        payload = record.get("payload")
        if not isinstance(payload, Mapping):
            continue
        cycle_id = _text(payload.get("cycle_id"))
        if (
            cycle_id not in finalized
            or payload.get("agent_id") != stage_id
        ):
            continue
        output = payload.get("output")
        if not isinstance(output, Mapping) or field not in output:
            continue
        carried = output.get("carry_forward")
        carried = carried if isinstance(carried, Mapping) else {}
        metadata = carried.get(field)
        metadata = metadata if isinstance(metadata, Mapping) else {}
        count = metadata.get("count", 0)
        count = count if isinstance(count, int) else 0
        source_cycle_id = _text(
            metadata.get("source_cycle_id")
        ) or cycle_id
        return deepcopy(output[field]), source_cycle_id, count
    return None


def _latest_finalized_tool_inventory(
    records: Sequence[Mapping[str, Any]],
) -> tuple[Mapping[str, Any], str, int] | None:
    finalized = _finalized_cycle_ids(records)
    for record in reversed(records):
        if record.get("record_type") != "tool_inventory":
            continue
        caused_by = [
            _text(value) for value in record.get("caused_by") or ()
        ]
        cycle_id = next((
            value.removeprefix("cycle-receipt:")
            for value in caused_by
            if value.startswith("cycle-receipt:")
        ), "")
        if cycle_id not in finalized:
            continue
        payload = record.get("payload")
        if not isinstance(payload, Mapping):
            continue
        carried = payload.get("carry_forward")
        carried = carried if isinstance(carried, Mapping) else {}
        count = carried.get("count", 0)
        count = count if isinstance(count, int) else 0
        source_cycle_id = _text(
            carried.get("source_cycle_id")
        ) or cycle_id
        return payload, source_cycle_id, count
    return None


def _carry_forward_tool_manifest(
    latest_row: tuple[Mapping[str, Any], str, int],
) -> tuple[dict[str, Any], dict[str, Any]]:
    latest_payload, source_cycle_id, prior_count = latest_row
    count = prior_count + 1
    # Past the limit the inventory keeps carrying, marked stale with its
    # count, instead of refusing the whole cycle (qxxclassaudit1,
    # 2026-10-22). The inventory lists available connector actions; it is
    # not evidence. FEEDBACK surfaces staleness so the host can refresh it.
    result = deepcopy(dict(latest_payload))
    result.pop("changes", None)
    result["stale"] = True
    result["carry_forward"] = {
        "source_cycle_id": source_cycle_id,
        "count": count,
    }
    return result, {
        "source_cycle_id": source_cycle_id,
        "count": count,
    }


class _ManifestDropped(Exception):
    """manifest_best_effort: the report is dropped for ``reason``."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _cycle_tool_manifest(
    value: Any,
    records: Sequence[Mapping[str, Any]],
    *,
    best_effort: bool,
) -> tuple[Any, dict[str, Any] | None, tuple[str, ...]]:
    """``_tool_manifest`` plus, once manifest_best_effort is active for the
    cycle, a drop instead of any manifest refusal: the last accepted
    inventory is carried forward and ``tool_manifest_dropped:<reason>`` is
    warned (runtime/manifest_best_effort_cutover.py)."""
    if not best_effort:
        return (*_tool_manifest(value, records), ())
    try:
        return (*_tool_manifest(value, records, best_effort=True), ())
    except _ManifestDropped as dropped:
        warnings = (manifest_dropped_warning(dropped.reason),)
    latest_row = _latest_finalized_tool_inventory(records)
    if latest_row is not None and not validate_tool_manifest_report(
        latest_row[0]
    ):
        return (*_carry_forward_tool_manifest(latest_row), warnings)
    return None, None, warnings


def _tool_manifest(
    value: Any,
    records: Sequence[Mapping[str, Any]],
    *,
    best_effort: bool = False,
) -> tuple[Any, dict[str, Any] | None]:
    latest_row = _latest_finalized_tool_inventory(records)
    latest = (
        latest_row[0]
        if latest_row is not None
        else next((
            record.get("payload")
            for record in reversed(records)
            if record.get("record_type") == "tool_inventory"
            and isinstance(record.get("payload"), Mapping)
        ), None)
    )
    if value is None:
        if latest_row is None:
            return None, None
        _payload, source_cycle_id, prior_count = latest_row
        source_errors = validate_tool_manifest_report(_payload)
        if source_errors:
            if best_effort:
                raise _ManifestDropped(CARRY_FORWARD_SOURCE_INVALID)
            raise SemanticCandidateError(tuple(
                SemanticIssue(
                    "semantic_tool_manifest_carry_forward_source_invalid",
                    "/tool_manifest_report",
                    error,
                )
                for error in source_errors
            ))
        count = prior_count + 1
        # Keep carrying past the limit (see _carry_forward_tool_manifest).
        result = deepcopy(dict(latest))
        result.pop("changes", None)
        result["stale"] = True
        result["carry_forward"] = {
            "source_cycle_id": source_cycle_id,
            "count": count,
        }
        return result, {
            "source_cycle_id": source_cycle_id,
            "count": count,
        }
    if not isinstance(value, Mapping):
        if best_effort:
            raise _ManifestDropped(NOT_AN_OBJECT)
        if latest_row is not None and not validate_tool_manifest_report(
            latest_row[0]
        ):
            return _carry_forward_tool_manifest(latest_row)
        return deepcopy(value), None

    connectors = value.get("connectors")
    if not isinstance(connectors, list):
        if best_effort:
            raise _ManifestDropped(CONNECTORS_NOT_LIST)
        # A malformed host-authored manifest cannot safely describe callable
        # capability. When a finalized complete inventory exists, ignore the
        # malformed copy and carry that trusted inventory forward instead.
        if latest_row is not None:
            _payload, source_cycle_id, prior_count = latest_row
            count = prior_count + 1
            result = deepcopy(dict(_payload))
            result.pop("changes", None)
            result["stale"] = True
            result["carry_forward"] = {
                "source_cycle_id": source_cycle_id,
                "count": count,
            }
            return result, {
                "source_cycle_id": source_cycle_id,
                "count": count,
            }
        return deepcopy(value), None
    known_connectors = {
        _text(connector.get("name")).casefold(): connector
        for connector in (
            latest.get("connectors") or ()
            if isinstance(latest, Mapping)
            else ()
        )
        if isinstance(connector, Mapping)
    }
    result = deepcopy(dict(value))
    result.pop("carry_forward", None)
    result.pop("stale", None)
    expanded = []
    unknown_actions = 0
    for connector in connectors:
        if not isinstance(connector, Mapping):
            expanded.append(deepcopy(connector))
            continue
        row = deepcopy(dict(connector))
        actions = row.get("actions")
        if (
            isinstance(actions, list)
            and actions
            and all(isinstance(action, str) for action in actions)
        ):
            known = known_connectors.get(
                _text(row.get("name")).casefold()
            )
            known_actions = {
                _text(action.get("name")).casefold(): action
                for action in (
                    known.get("actions") or ()
                    if isinstance(known, Mapping)
                    else ()
                )
                if isinstance(action, Mapping)
            }
            missing = [
                action for action in actions
                if action.casefold() not in known_actions
            ]
            if missing and best_effort:
                unknown_actions += len(missing)
                continue
            if missing:
                raise SemanticCandidateError(tuple(
                    SemanticIssue(
                        "semantic_tool_manifest_action_unknown",
                        "/tool_manifest_report/connectors",
                        action,
                    )
                    for action in missing
                ))
            row["actions"] = [
                deepcopy(dict(known_actions[action.casefold()]))
                for action in actions
            ]
        expanded.append(row)
    result["connectors"] = expanded
    if best_effort:
        if unknown_actions:
            raise _ManifestDropped(f"{ACTION_UNKNOWN}:{unknown_actions}")
        try:
            current_errors = validate_tool_manifest_report(result)
        except Exception:
            current_errors = ["tool_manifest_validation_error"]
        if current_errors:
            raise _ManifestDropped(invalid_reason(current_errors))
        return result, None
    if latest_row is not None:
        try:
            current_errors = validate_tool_manifest_report(result)
        except Exception:
            current_errors = ["tool_manifest_validation_error"]
        if current_errors and not validate_tool_manifest_report(latest_row[0]):
            return _carry_forward_tool_manifest(latest_row)
    return result, None


def _carry_forward_fields(
    value: dict[str, Any],
    records: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    declaration = value.get("unchanged_from_prior")
    if declaration is None:
        fields: list[Any] = []
    elif isinstance(declaration, list):
        fields = declaration
    else:
        raise SemanticCandidateError((
            SemanticIssue(
                "carry_forward_fields_must_be_list",
                "/unchanged_from_prior",
            ),
        ))
    invalid = sorted({
        str(field)
        for field in fields
        if field not in CARRY_FORWARD_LIMITS
    })
    if invalid:
        raise SemanticCandidateError(tuple(
            SemanticIssue(
                "carry_forward_forbidden",
                "/unchanged_from_prior",
                field,
            )
            for field in invalid
        ))
    metadata: dict[str, dict[str, Any]] = {}
    for field in fields:
        if (
            field == "tool_manifest_report"
            or field in (PORTFOLIO_POSITIONS_FIELD, PORTFOLIO_BALANCES_FIELD)
            or field in value
        ):
            continue
        prior = _latest_finalized_stage_field(
            records,
            field=field,
        )
        if prior is None:
            raise SemanticCandidateError((
                SemanticIssue(
                    "carry_forward_missing_prior",
                    f"/{field}",
                    field,
                ),
            ))
        prior_value, source_cycle_id, prior_count = prior
        count = prior_count + 1
        if count > CARRY_FORWARD_LIMITS[field]:
            raise SemanticCandidateError((
                SemanticIssue(
                    "carry_forward_exhausted",
                    f"/{field}",
                    field,
                ),
            ))
        value[field] = prior_value
        metadata[field] = {
            "source_cycle_id": source_cycle_id,
            "count": count,
        }
    return metadata


def _carry_forward_guard_issues(
    value: Mapping[str, Any],
    carried: Mapping[str, Any],
) -> list[SemanticIssue]:
    # A carried tool manifest is connector inventory, not account or market
    # evidence. The host omits it every run by design, so counting it here
    # refused every forecast and every saved-instruction create
    # (qkvqq3earningsquality1, 2026-10-25).
    if not any(field != "tool_manifest_report" for field in carried):
        return []
    issues = []
    if value.get("forecast_registrations"):
        issues.append(SemanticIssue(
            "carry_forward_forecast_forbidden",
            "/forecast_registrations",
        ))
    for index, row in enumerate(
        value.get("order_instruction_activity") or ()
    ):
        if (
            isinstance(row, Mapping)
            and _text(row.get("operation")).lower()
            in {"create", "delete"}
        ):
            issues.append(SemanticIssue(
                "carry_forward_instruction_mutation_forbidden",
                f"/order_instruction_activity/{index}/operation",
            ))
    return issues


def _parse_aware_timestamp(value: Any) -> datetime | None:
    parsed = parse_iso_timestamp(value)
    if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed


def _portfolio_field_snapshot_complete(field: str, snapshot: Any) -> bool:
    return isinstance(snapshot, Mapping) and all(
        key in snapshot
        for key in _PORTFOLIO_FIELD_REQUIRED_SNAPSHOT_KEYS[field]
    )


def _trade_observed_at(row: Mapping[str, Any]) -> str | None:
    for key in _TRADE_TIMESTAMP_KEYS:
        value = row.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _evidence_binds_any_target(
    canonical: Mapping[str, Any], targets: Sequence[str],
) -> bool:
    """True when some evidence_calls projection this cycle already binds
    one of the given canonical snapshot targets -- i.e. the host actually
    supplied fresh evidence for that specific field, not merely SOME
    'portfolio'-producer call (which may bind only the OTHER field)."""
    for wrapper in canonical.get("evidence_calls") or ():
        if not isinstance(wrapper, Mapping):
            continue
        projection = wrapper.get("projection")
        bindings = (
            projection.get("bindings")
            if isinstance(projection, Mapping)
            else None
        )
        for binding in bindings or ():
            if (
                isinstance(binding, Mapping)
                and binding.get("target_path") in targets
            ):
                return True
    return False


def _latest_finalized_portfolio_field_snapshot(
    records: Sequence[Mapping[str, Any]],
    *,
    field: str,
) -> tuple[dict[str, Any], str, int] | None:
    """Latest genuinely finalized, accepted cycle's persisted snapshot for
    one portfolio carry-forward field (positions or balances).

    Uses ``accepted_inputs.finalized_cycle_ids`` -- schema_version=1 with
    a causally-linked, structurally matching cycle_receipt -- rather than
    the weaker local ``_finalized_cycle_ids`` used for market_scout_report
    /research_agenda carry-forward. A stale or unmatched brokerage
    statement silently reused is a real-money risk those two narrative
    fields do not carry, so the prior source here is held to the
    stricter acceptance bar.
    """
    stage_key = _PORTFOLIO_FIELD_STAGE_KEY[field]
    finalized = _accepted_finalized_cycle_ids(records)
    for record in reversed(records):
        if record.get("record_type") != "cycle_stage":
            continue
        payload = record.get("payload")
        if not isinstance(payload, Mapping):
            continue
        cycle_id = _text(payload.get("cycle_id"))
        if cycle_id not in finalized or payload.get("agent_id") != "portfolio":
            continue
        output = payload.get("output")
        if not isinstance(output, Mapping):
            continue
        snapshot = output.get(stage_key)
        if isinstance(snapshot, Mapping) and _portfolio_field_snapshot_complete(
            field, snapshot
        ):
            carry_meta = snapshot.get("carry_forward")
            carry_meta = carry_meta if isinstance(carry_meta, Mapping) else {}
            count = carry_meta.get("count", 0)
            count = count if isinstance(count, int) else 0
            source_cycle_id = (
                _text(carry_meta.get("source_cycle_id")) or cycle_id
            )
            return deepcopy(dict(snapshot)), source_cycle_id, count
        # Legacy fallback: cycles finalized before this stage-key existed
        # stored the raw connector data at output.snapshot directly. Accept
        # that as the field's prior snapshot when it carries the required
        # keys plus an as_of stamp, so the very first carry-forward attempt
        # after this code lands is not blocked by no_prior.
        legacy = output.get("snapshot")
        if (
            isinstance(legacy, Mapping)
            and _portfolio_field_snapshot_complete(field, legacy)
            and isinstance(legacy.get("as_of"), str)
        ):
            projected = {
                key: legacy[key]
                for key in _PORTFOLIO_FIELD_REQUIRED_SNAPSHOT_KEYS[field]
            }
            for key in _PORTFOLIO_FIELD_OPTIONAL_SNAPSHOT_KEYS[field]:
                if key in legacy:
                    projected[key] = legacy[key]
            projected["observed_at"] = legacy["as_of"]
            return deepcopy(projected), cycle_id, 0
        continue
    return None


def _prior_portfolio_result_sha256(
    records: Sequence[Mapping[str, Any]],
    source_cycle_id: str,
    *,
    field: str,
) -> str | None:
    """The source cycle's own audited hash for whichever portfolio evidence
    call bound this field's targets, when a tool_provenance record for it
    is still in the journal.

    Best-effort: absence does not block a carry (the journal may have
    rotated), it only omits the extra auditability field.
    """
    targets = _PORTFOLIO_FIELD_TARGETS[field]
    for record in records:
        if record.get("record_type") != "tool_provenance":
            continue
        payload = record.get("payload")
        if not isinstance(payload, Mapping):
            continue
        if _text(payload.get("cycle_id")) != source_cycle_id:
            continue
        for row in payload.get("calls") or ():
            if not isinstance(row, Mapping) or row.get("producer") != "portfolio":
                continue
            bindings = row.get("projection_bindings") or ()
            bound_here = any(
                isinstance(binding, Mapping)
                and binding.get("target_path") in targets
                for binding in bindings
            )
            if (
                bound_here
                and isinstance(row.get("result_sha256"), str)
                and row["result_sha256"]
            ):
                return row["result_sha256"]
    return None


def _fresh_portfolio_field_stage_extra(
    canonical: Mapping[str, Any],
    *,
    field: str,
) -> dict[str, Any] | None:
    """This cycle's own persistable snapshot for one portfolio
    carry-forward field, for a LATER cycle's carry-forward lookup. None
    when this cycle's own snapshot is incomplete for this field (nothing
    usable to carry from)."""
    snapshot = canonical.get("snapshot")
    snapshot = snapshot if isinstance(snapshot, Mapping) else {}
    if not _portfolio_field_snapshot_complete(field, snapshot):
        return None
    extra = {
        key: deepcopy(snapshot[key])
        for key in _PORTFOLIO_FIELD_REQUIRED_SNAPSHOT_KEYS[field]
    }
    for key in _PORTFOLIO_FIELD_OPTIONAL_SNAPSHOT_KEYS[field]:
        if key in snapshot:
            extra[key] = deepcopy(snapshot[key])
    targets = _PORTFOLIO_FIELD_TARGETS[field]
    observed_at = None
    for wrapper in canonical.get("evidence_calls") or ():
        if not isinstance(wrapper, Mapping):
            continue
        projection = wrapper.get("projection")
        bindings = (
            projection.get("bindings")
            if isinstance(projection, Mapping)
            else None
        )
        if not any(
            isinstance(binding, Mapping)
            and binding.get("target_path") in targets
            for binding in bindings or ()
        ):
            continue
        call = wrapper.get("call")
        provenance = (
            call.get("provenance") if isinstance(call, Mapping) else None
        )
        candidate = (
            provenance.get("observed_at")
            if isinstance(provenance, Mapping)
            else None
        )
        if isinstance(candidate, str) and candidate.strip():
            if observed_at is None or candidate > observed_at:
                observed_at = candidate
    extra["observed_at"] = observed_at or effective_as_of(canonical)
    return extra


def _apply_portfolio_field_carry_forward(
    field: str,
    value: Mapping[str, Any],
    canonical: dict[str, Any],
    records: Sequence[Mapping[str, Any]],
    *,
    all_markets_closed: bool,
    refuse_when_open: bool,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Carry one portfolio carry-forward field (positions or balances)
    forward from the latest finalized, accepted prior cycle when this
    cycle declares it in ``unchanged_from_prior`` and genuinely omits
    fresh evidence/snapshot data for it.

    Returns ``(carry_forward_metadata, field_stage_extra)``. The second
    element is always populated whenever this cycle's OWN snapshot ends
    up complete for this field (fresh or carried), so a later cycle has
    something to carry from in turn.

    A host that declares carry AND still supplies fresh evidence or a
    complete raw snapshot value for THIS field is not actually carrying
    it: fresh data wins and the declaration becomes a no-op, so only true
    omission of both triggers a carry.
    """
    declaration = value.get("unchanged_from_prior")
    declared_fields = declaration if isinstance(declaration, list) else []
    declared = field in declared_fields

    raw_snapshot = value.get("snapshot")
    raw_snapshot = raw_snapshot if isinstance(raw_snapshot, Mapping) else {}
    targets = _PORTFOLIO_FIELD_TARGETS[field]
    prefers_fresh = (
        _evidence_binds_any_target(canonical, targets)
        or _portfolio_field_snapshot_complete(field, raw_snapshot)
    )

    if not declared or prefers_fresh:
        return None, _fresh_portfolio_field_stage_extra(canonical, field=field)

    def _refuse(reason: str) -> None:
        raise SemanticCandidateError((
            SemanticIssue(
                f"portfolio_carry_forward_invalid:{reason}",
                "/unchanged_from_prior",
                field,
            ),
        ))

    # Balances (net_liquidation_value/cash) must be fresh the moment any
    # market is open -- outcome measurement (decision_outcomes.py) needs a
    # real net_liquidation reading while positions can still move.
    if refuse_when_open and not all_markets_closed:
        _refuse("balances_must_be_fresh_while_market_open")

    # A prior finalized, accepted cycle with a complete snapshot for this
    # field must exist.
    prior = _latest_finalized_portfolio_field_snapshot(records, field=field)
    if prior is None:
        _refuse("no_prior")
    prior_snapshot, source_cycle_id, prior_count = prior
    prior_observed_at = prior_snapshot.get("observed_at")
    prior_observed = _parse_aware_timestamp(prior_observed_at)

    # Prior observation age: positions get 72h while every market is
    # closed, tightened to 24h the moment any market is open (forces a
    # full refresh at least once a trading day); balances only ever reach
    # this point while every market is closed (refuse_when_open above),
    # so they always use the closed-market bound.
    if field == PORTFOLIO_POSITIONS_FIELD:
        max_age_hours = (
            PORTFOLIO_POSITIONS_MAX_AGE_HOURS_CLOSED
            if all_markets_closed
            else PORTFOLIO_POSITIONS_MAX_AGE_HOURS_OPEN
        )
    else:
        max_age_hours = PORTFOLIO_BALANCES_MAX_AGE_HOURS
    cycle_as_of = _parse_aware_timestamp(effective_as_of(canonical))
    if prior_observed is None or cycle_as_of is None:
        _refuse("prior_too_old")
    age = cycle_as_of - prior_observed
    if age < timedelta(0) or age > timedelta(hours=max_age_hours):
        _refuse("prior_too_old")

    # This cycle's own account_trades evidence -- presence and freshness
    # are already enforced unconditionally by evidence_coverage -- must
    # contain no trade at/after the prior observation for this field.
    trades_snapshot = canonical.get("snapshot")
    trades = (
        trades_snapshot.get("trades")
        if isinstance(trades_snapshot, Mapping)
        else None
    )
    if trades is None:
        _refuse("trades_unverifiable")
    trade_rows = trades if isinstance(trades, list) else [trades]
    for row in trade_rows:
        if not isinstance(row, Mapping):
            continue
        observed_at = _trade_observed_at(row)
        trade_time = (
            _parse_aware_timestamp(observed_at)
            if observed_at is not None
            else None
        )
        if observed_at is None or trade_time is None:
            _refuse("trades_unverifiable")
        if trade_time >= prior_observed:
            _refuse("trades_since_prior")

    count = prior_count + 1
    if count > CARRY_FORWARD_LIMITS[field]:
        raise SemanticCandidateError((
            SemanticIssue(
                "carry_forward_exhausted",
                "/unchanged_from_prior",
                field,
            ),
        ))

    snapshot = canonical.get("snapshot")
    if not isinstance(snapshot, dict):
        snapshot = {}
        canonical["snapshot"] = snapshot
    for key in _PORTFOLIO_FIELD_REQUIRED_SNAPSHOT_KEYS[field]:
        snapshot[key] = deepcopy(prior_snapshot[key])
    for key in _PORTFOLIO_FIELD_OPTIONAL_SNAPSHOT_KEYS[field]:
        if key in prior_snapshot:
            snapshot[key] = deepcopy(prior_snapshot[key])

    metadata = {
        "source_cycle_id": source_cycle_id,
        "count": count,
        "observed_at": prior_observed_at,
        "reason": PORTFOLIO_CARRY_FORWARD_REASON,
    }
    prior_hash = _prior_portfolio_result_sha256(
        records, source_cycle_id, field=field,
    )
    if prior_hash is not None:
        metadata["prior_result_sha256"] = prior_hash

    stage_extra = _fresh_portfolio_field_stage_extra(canonical, field=field)
    if stage_extra is not None:
        # Chain to the ORIGINAL observation time, not today's as_of, so
        # the age guard keeps measuring true staleness across a re-carry.
        stage_extra["observed_at"] = prior_observed_at
        stage_extra["carry_forward"] = {
            "source_cycle_id": source_cycle_id,
            "count": count,
        }
    return metadata, stage_extra


def _apply_portfolio_carry_forward(
    value: Mapping[str, Any],
    canonical: dict[str, Any],
    records: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Apply both portfolio carry-forward fields (positions, balances)
    independently. Every closed-market cycle otherwise has to republish a
    full brokerage statement -- 220 positions, market value, cost basis,
    cash, net liquidation -- even though nothing could have changed, and
    that full statement is exactly the payload OpenAI's safety classifier
    stochastically blocks when the host tries to publish it through the
    GitHub connector. Positions may now carry during open-market cycles
    too (tighter 24h bound); balances never do -- net_liquidation must
    stay a real reading whenever a market could move it.

    Returns ``(carry_forward_metadata, portfolio_stage_extra)``, both
    dicts (possibly empty) keyed by field name / stage-extra key
    respectively.
    """
    sessions = canonical.get("market_sessions")
    markets = [
        market
        for market in (
            sessions.get("markets")
            if isinstance(sessions, Mapping)
            else None
        ) or ()
        if isinstance(market, Mapping)
    ]
    all_markets_closed = bool(markets) and all(
        market.get("is_open") is False for market in markets
    )

    positions_metadata, positions_extra = _apply_portfolio_field_carry_forward(
        PORTFOLIO_POSITIONS_FIELD, value, canonical, records,
        all_markets_closed=all_markets_closed, refuse_when_open=False,
    )
    balances_metadata, balances_extra = _apply_portfolio_field_carry_forward(
        PORTFOLIO_BALANCES_FIELD, value, canonical, records,
        all_markets_closed=all_markets_closed, refuse_when_open=True,
    )

    carry_metadata = {}
    if positions_metadata is not None:
        carry_metadata[PORTFOLIO_POSITIONS_FIELD] = positions_metadata
    if balances_metadata is not None:
        carry_metadata[PORTFOLIO_BALANCES_FIELD] = balances_metadata

    stage_extra = {}
    if positions_extra is not None:
        stage_extra[
            _PORTFOLIO_FIELD_STAGE_KEY[PORTFOLIO_POSITIONS_FIELD]
        ] = positions_extra
    if balances_extra is not None:
        stage_extra[
            _PORTFOLIO_FIELD_STAGE_KEY[PORTFOLIO_BALANCES_FIELD]
        ] = balances_extra
    return carry_metadata, stage_extra


def translate_pointer(
    pointer: str,
    pointer_map: Mapping[str, str],
) -> str:
    match = max(
        (
            prefix for prefix in pointer_map
            if pointer == prefix or pointer.startswith(prefix + "/")
        ),
        key=len,
        default=None,
    )
    if match is None:
        return pointer
    return pointer_map[match] + pointer[len(match):]


def _derive_opportunity_update_event_id(
    rows: Any,
    cycle_id: str,
) -> None:
    """Fill an absent/blank ``opportunity_updates[i].event_id`` deterministically.

    The host occasionally omits ``event_id`` entirely. A missing id is not
    a real authoring choice the way a wrong one is, so it is synthesized
    from ``cycle_id`` + the row's own index within this cycle's updates:
    ``evt-<cycle_id>-<index>``. The index makes every derived id unique
    within the cycle by construction (two rows never share an index), and
    the same cycle_id/index pair always derives the same id, so a retried
    identical row keeps its id across attempts.

    A host-supplied event_id (any non-blank value, including one that
    later fails ``opportunity_update_identity_invalid``) is NEVER
    overridden -- a wrong explicit id is a real authoring error the
    validator must still refuse, not something to silently paper over. A
    derived id that happens to collide with an event already in the
    immutable journal is also left alone: ``validate_opportunity_updates``
    already refuses that as ``opportunity_event_id_reused`` against
    ``records``, exactly as it would a host-supplied duplicate.
    """
    if not isinstance(rows, list) or not cycle_id:
        return
    for row_index, row in enumerate(rows):
        if not isinstance(row, dict) or _text(row.get("event_id")):
            continue
        derived = f"evt-{cycle_id}-{row_index}"
        if _OPPORTUNITY_ID_PATTERN.fullmatch(derived) is None:
            # cycle_id carries a character the ledger's id pattern forbids
            # (rare -- ids are otherwise alnum/._/- only): fall back to a
            # short stable hash so the row still gets a valid, collision-
            # resistant id rather than one the validator refuses outright.
            derived = "evt-" + hashlib.sha256(
                f"{cycle_id}:{row_index}".encode("utf-8")
            ).hexdigest()[:32]
        row["event_id"] = derived


def _derive_opportunity_update_from_state(
    rows: Any,
    records: Sequence[Mapping[str, Any]],
    cycle_id: str,
) -> None:
    """Fill an absent ``opportunity_updates[i].from_state`` from the ledger.

    Reuses ``opportunity_ledger._current_state``, the same prior-state
    lookup ``validate_opportunity_updates`` uses, so the host is never
    required to copy a value the runtime already knows. Only an absent
    key is filled: an explicitly supplied ``from_state`` (including an
    explicit ``null``) is left untouched, because a wrong explicit value
    is a stale-read signal the validator must still refuse.
    """
    if not isinstance(rows, list):
        return
    current, _identities = _current_state(records, exclude_cycle_id=cycle_id)
    for row in rows:
        if not isinstance(row, dict) or "from_state" in row:
            continue
        opportunity_id = _text(row.get("opportunity_id"))
        previous = current.get(opportunity_id) if opportunity_id else None
        if previous is not None:
            row["from_state"] = previous.get("to_state")


def _derive_opportunity_update_to_state(
    rows: Any,
    records: Sequence[Mapping[str, Any]],
    cycle_id: str,
) -> None:
    """Fill an absent ``opportunity_updates[i].to_state`` from the ledger.

    A host that says nothing about a state change means no change: this
    mirrors ``_derive_opportunity_update_from_state`` so a pure research
    revisit (no transition, just new evidence against the durable
    question) does not have to restate the opportunity's current state.
    Only an absent key is filled; an explicit ``to_state`` (including a
    wrong one) is left untouched so the transition/mismatch checks still
    refuse it.
    """
    if not isinstance(rows, list):
        return
    current, _identities = _current_state(records, exclude_cycle_id=cycle_id)
    for row in rows:
        if not isinstance(row, dict) or "to_state" in row:
            continue
        opportunity_id = _text(row.get("opportunity_id"))
        previous = current.get(opportunity_id) if opportunity_id else None
        if previous is not None:
            row["to_state"] = previous.get("to_state")


def _derive_opportunity_update_thesis(
    rows: Any,
    records: Sequence[Mapping[str, Any]],
    cycle_id: str,
) -> None:
    """Fill an absent/blank ``opportunity_updates[i].thesis`` from the ledger.

    ``opportunity_ledger._payload`` persists the accepted thesis text
    verbatim, so a host revisiting an existing opportunity without a new
    thesis claim does not have to retype the durable one. Only an absent
    or blank thesis is filled; an explicit, different, non-blank thesis
    is left untouched -- it becomes the new record.
    """
    if not isinstance(rows, list):
        return
    current, _identities = _current_state(records, exclude_cycle_id=cycle_id)
    for row in rows:
        if not isinstance(row, dict) or _text(row.get("thesis")):
            continue
        opportunity_id = _text(row.get("opportunity_id"))
        previous = current.get(opportunity_id) if opportunity_id else None
        if previous is not None and _text(previous.get("thesis")):
            row["thesis"] = previous["thesis"]


def _derive_opportunity_update_identity(
    rows: Any,
    records: Sequence[Mapping[str, Any]],
    cycle_id: str,
) -> None:
    """Fill absent/blank identity fields from the ledger's stored identity.

    ``opportunity_ledger.IDENTITY_FIELDS`` are copied field-by-field when
    the host's row omits the whole ``identity`` object or leaves a field
    out/blank -- the same "unstated" reading
    ``opportunity_identity_changed`` itself treats as absent. A field the
    host explicitly supplies with different, non-blank content is left
    untouched: that is a real identity claim, and if it disagrees with
    the ledger the fingerprint mismatch still refuses it, because a
    genuine identity change is a different opportunity.
    """
    if not isinstance(rows, list):
        return
    current, _identities = _current_state(records, exclude_cycle_id=cycle_id)
    for row in rows:
        if not isinstance(row, dict):
            continue
        opportunity_id = _text(row.get("opportunity_id"))
        previous = current.get(opportunity_id) if opportunity_id else None
        if previous is None:
            continue
        previous_identity = previous.get("identity")
        if not isinstance(previous_identity, Mapping):
            continue
        identity = row.get("identity")
        if not isinstance(identity, dict):
            identity = {}
            row["identity"] = identity
        for field in IDENTITY_FIELDS:
            if not _text(identity.get(field)):
                identity[field] = previous_identity.get(field)


_STABLE_RESEARCH_STATE_SECTIONS = (
    ("missing_information", "question"),
    ("uncertainties", "description"),
    ("review_triggers", "condition"),
)


def _derive_stable_research_state_fields(
    rows: Any,
    records: Sequence[Mapping[str, Any]],
    cycle_id: str,
) -> None:
    """Fill an absent stable-row text field from the prior ledger row.

    Reuses ``opportunity_ledger._current_state`` and
    ``_previous_state_rows``, the same prior-state lookup
    ``_validate_stable_rows`` uses, so the host never has to retype the
    ``question``/``description``/``condition`` text of a row that already
    exists in the ledger. Only an absent or empty field is filled: an
    explicitly supplied, different, non-empty value is left untouched so
    the ``changed`` error still fires.
    """
    if not isinstance(rows, list):
        return
    current, _identities = _current_state(records, exclude_cycle_id=cycle_id)
    for row in rows:
        if not isinstance(row, dict):
            continue
        opportunity_id = _text(row.get("opportunity_id"))
        previous = current.get(opportunity_id) if opportunity_id else None
        if previous is None:
            continue
        research_state = row.get("research_state")
        if not isinstance(research_state, dict):
            continue
        _, previous_missing, previous_uncertainties, previous_triggers = (
            _previous_state_rows(previous)
        )
        previous_rows_by_section = {
            "missing_information": previous_missing,
            "uncertainties": previous_uncertainties,
            "review_triggers": previous_triggers,
        }
        for section, field in _STABLE_RESEARCH_STATE_SECTIONS:
            previous_rows = previous_rows_by_section[section]
            if not previous_rows:
                continue
            current_rows = research_state.get(section)
            if not isinstance(current_rows, list):
                continue
            for current_row in current_rows:
                if not isinstance(current_row, dict):
                    continue
                item_id = _text(current_row.get("id"))
                prior_row = previous_rows.get(item_id) if item_id else None
                if prior_row is None:
                    continue
                if not _text(current_row.get(field)):
                    current_row[field] = prior_row.get(field)


_RESEARCH_STATE_SECTION_FIELDS = {
    "missing_information": ("question", "why_it_matters"),
    "uncertainties": ("description",),
    "review_triggers": ("condition",),
}


def _derive_research_state_overlay(
    rows: Any,
    records: Sequence[Mapping[str, Any]],
    cycle_id: str,
) -> None:
    """Overlay a host ``research_state`` onto the ledger's prior rows by id.

    The host only has to say what changed this cycle. Reusing
    ``opportunity_ledger._current_state``/``_previous_state_rows``, the
    same prior-row lookup ``_validate_stable_rows`` uses:

    * A section list (``missing_information``/``uncertainties``/
      ``review_triggers``) the host omits entirely is filled with the
      ledger's prior rows for that section, unchanged.
    * A prior row the host's list does not mention by id is carried
      forward verbatim -- an omission is read as "unchanged", not as a
      silent removal (removal still needs the row's own explicit
      ``resolved``/``retired`` status, which this never rewrites).
    * A row the host resends by id but leaves an additional field
      (``why_it_matters``, ``status``) absent or blank is completed from
      the same prior row.

    This never touches a field the host supplied with different,
    non-blank content: ``_validate_stable_rows`` still refuses a resent
    row whose immutable ``question``/``description``/``condition`` text
    was actually changed, and a still-mentioned row's real status change
    (e.g. closing an item) is always the host's own explicit value.
    """
    if not isinstance(rows, list):
        return
    current, _identities = _current_state(records, exclude_cycle_id=cycle_id)
    for row in rows:
        if not isinstance(row, dict):
            continue
        research_state = row.get("research_state")
        if not isinstance(research_state, dict):
            continue
        opportunity_id = _text(row.get("opportunity_id"))
        previous = current.get(opportunity_id) if opportunity_id else None
        if previous is None:
            continue
        _, previous_missing, previous_uncertainties, previous_triggers = (
            _previous_state_rows(previous)
        )
        previous_by_section = {
            "missing_information": previous_missing,
            "uncertainties": previous_uncertainties,
            "review_triggers": previous_triggers,
        }
        for section, previous_rows in previous_by_section.items():
            if not previous_rows:
                continue
            current_rows = research_state.get(section)
            if not isinstance(current_rows, list):
                if section in research_state:
                    # Present but malformed (e.g. not a list): a real
                    # shape error, leave it for the validator to refuse.
                    continue
                current_rows = []
                research_state[section] = current_rows
            fields = _RESEARCH_STATE_SECTION_FIELDS[section]
            seen_ids = set()
            for current_row in current_rows:
                if not isinstance(current_row, dict):
                    continue
                item_id = _text(current_row.get("id"))
                if not item_id:
                    continue
                seen_ids.add(item_id)
                prior_row = previous_rows.get(item_id)
                if prior_row is None:
                    continue
                for field in (*fields, "status"):
                    if not _text(current_row.get(field)):
                        current_row[field] = prior_row.get(field)
            for item_id, prior_row in previous_rows.items():
                if item_id not in seen_ids:
                    current_rows.append(deepcopy(prior_row))


def _restore_stable_research_state_text(
    rows: Any,
    records: Sequence[Mapping[str, Any]],
    cycle_id: str,
) -> tuple[list[str], list[dict[str, str]]]:
    """Keep the ledger's stable text on a row the host paraphrased.

    runtime/admission_repair_cutover.py (cycles after its cutover): a
    resent research_state row whose ``question``/``description``/
    ``condition`` differs from the prior ledger row with the same id (the
    ``changed`` error ``_validate_stable_rows`` raises, which drops the
    whole update) gets the ledger's text back. Its status and every other
    row stay the host's. The ledger text of an id never changes, so a
    rebuild on a later pass restores the same words. Returns one warning
    and one ``repaired:`` action per restored field, indexed by the
    host's own row (this runs before the creation split).
    """
    if not isinstance(rows, list):
        return [], []
    current, _identities = _current_state(records, exclude_cycle_id=cycle_id)
    warnings: list[str] = []
    actions: list[dict[str, str]] = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        research_state = row.get("research_state")
        opportunity_id = _text(row.get("opportunity_id"))
        previous = current.get(opportunity_id) if opportunity_id else None
        if previous is None or not isinstance(research_state, dict):
            continue
        _, previous_missing, previous_uncertainties, previous_triggers = (
            _previous_state_rows(previous)
        )
        previous_by_section = {
            "missing_information": previous_missing,
            "uncertainties": previous_uncertainties,
            "review_triggers": previous_triggers,
        }
        for section, field in _STABLE_RESEARCH_STATE_SECTIONS:
            current_rows = research_state.get(section)
            if not isinstance(current_rows, list):
                continue
            for current_row in current_rows:
                if not isinstance(current_row, dict):
                    continue
                item_id = _text(current_row.get("id"))
                prior_row = previous_by_section[section].get(item_id)
                prior_text = (
                    prior_row.get(field) if isinstance(prior_row, Mapping)
                    else None
                )
                supplied = _text(current_row.get(field))
                if (
                    not isinstance(prior_text, str)
                    or not prior_text.strip()
                    or not supplied
                    or _opportunity_fold(supplied)
                    == _opportunity_fold(prior_text)
                ):
                    continue
                current_row[field] = prior_text
                warning, action = restored_text_warning(
                    index, section, item_id, field,
                )
                warnings.append(warning)
                actions.append(action)
    return warnings, actions


# Splitting a new idea's one-row creation shortcut changes admitted data, so
# it is gated by the cycle's effective as_of with the same cutover shape as
# ``admission_policy.RESEARCH_STATE_ROW_QUARANTINE_EFFECTIVE_AT``: anything
# that rebuilds a pre-cutover source (e.g. the executor's in-memory rebuild
# of a misplaced semantic input on every pass) must get exactly the
# canonical it always had, or records already persisted for that cycle trip
# *_payload_mismatch (#416).
OPPORTUNITY_CREATION_SPLIT_EFFECTIVE_AT = "2026-10-27T00:00:00Z"
_OPPORTUNITY_CREATION_FIELDS = (
    "identity", "thesis", "rationale", "evidence", "research_state",
)


def _opportunity_creation_split_applies(data: Mapping[str, Any]) -> bool:
    observed = parse_iso_timestamp(effective_as_of(data))
    effective = parse_iso_timestamp(OPPORTUNITY_CREATION_SPLIT_EFFECTIVE_AT)
    return (
        observed is not None and observed.tzinfo is not None
        and effective is not None and effective.tzinfo is not None
        and observed > effective
    )


def _opportunity_creation_event_id(
    event_id: str,
    cycle_id: str,
    taken: set[str],
) -> str | None:
    for candidate in (
        f"{event_id}-created",
        "evt-" + hashlib.sha256(
            f"{cycle_id}:{event_id}:created".encode("utf-8")
        ).hexdigest()[:32],
    ):
        if (
            _OPPORTUNITY_ID_PATTERN.fullmatch(candidate) is not None
            and candidate not in taken
        ):
            return candidate
    return None


def _split_opportunity_creation_intent(
    rows: Any,
    records: Sequence[Mapping[str, Any]],
    cycle_id: str,
    pointer_map: dict[str, str],
    move_reopen_link: bool = False,
) -> tuple[list[str], list[dict[str, str]]]:
    """Repair a new idea created straight into a later state.

    The ledger requires a never-seen opportunity's first event to be
    ``from_state: null -> to_state: "new"``. A row whose opportunity_id is
    unknown to the ledger (``_current_state``, the lookup
    ``validate_opportunity_updates`` uses) and not named by an earlier row
    of this candidate, with ``from_state`` absent/null or ``"new"`` and a
    ``to_state`` that ``TRANSITIONS["new"]`` allows, has one unambiguous
    intent: create the idea and place it in ``to_state``. It becomes a
    creation event (same opportunity_id, identity, thesis, rationale,
    evidence and research_state; id ``<event_id>-created``) followed by
    the host's own row from ``"new"``, instead of admission dropping the
    row and, with it, every forecast and assessment that cites the idea.
    Any other initial shape is left for ``opportunity_initial_state_invalid``.
    With ``move_reopen_link`` (runtime/reopen_link_cutover.py) the row's
    ``reopens_event_id`` moves to the creation event, the only event of a
    new idea that may link another opportunity's earlier event.

    Returns one warning (the code admission would have raised) and one
    ``repaired:`` action row per split, indexed by the host's own row, so
    FEEDBACK shows the host the shape it should write.
    """
    if not isinstance(rows, list):
        return [], []
    current, _identities = _current_state(records, exclude_cycle_id=cycle_id)
    taken = {
        _text(row.get("event_id"))
        for row in rows
        if isinstance(row, Mapping)
    } | {
        _text(record.get("record_id")).removeprefix("opportunity-event:")
        for record in records
        if isinstance(record, Mapping)
        and record.get("record_type") == "opportunity_event"
        and isinstance(record.get("payload"), Mapping)
        and _text(record["payload"].get("cycle_id")) != cycle_id
    }
    seen_opportunity_ids: set[str] = set()
    repaired: list[Any] = []
    source_indices: list[int] = []
    warnings: list[str] = []
    actions: list[dict[str, str]] = []
    for index, row in enumerate(rows):
        opportunity_id = (
            _text(row.get("opportunity_id")) if isinstance(row, Mapping)
            else ""
        )
        first_mention = (
            bool(opportunity_id)
            and opportunity_id not in current
            and opportunity_id not in seen_opportunity_ids
        )
        if opportunity_id:
            seen_opportunity_ids.add(opportunity_id)
        if not first_mention or not isinstance(row, dict):
            repaired.append(row)
            source_indices.append(index)
            continue
        raw_from_state = row.get("from_state")
        from_state = (
            None if raw_from_state is None
            else _text(raw_from_state).lower()
        )
        to_state = _text(row.get("to_state")).lower()
        event_id = _text(row.get("event_id"))
        created_id = (
            _opportunity_creation_event_id(event_id, cycle_id, taken)
            if from_state in (None, "new")
            and to_state in TRANSITIONS["new"]
            and _OPPORTUNITY_ID_PATTERN.fullmatch(event_id) is not None
            else None
        )
        if created_id is None:
            repaired.append(row)
            source_indices.append(index)
            continue
        taken.add(created_id)
        created = {
            "event_id": created_id,
            "opportunity_id": row.get("opportunity_id"),
            "from_state": None,
            "to_state": "new",
        }
        for field in _OPPORTUNITY_CREATION_FIELDS:
            if field in row:
                created[field] = deepcopy(row[field])
        if move_reopen_link and REOPEN_LINK_FIELD in row:
            created[REOPEN_LINK_FIELD] = row.pop(REOPEN_LINK_FIELD)
        row["from_state"] = "new"
        repaired.extend((created, row))
        source_indices.extend((index, index))
        warning = (
            f"opportunity_initial_state_invalid:{index}:"
            f"{from_state}->{to_state}"
        )
        warnings.append(warning)
        actions.append({
            "error": warning,
            "code": "opportunity_initial_state_invalid",
            "action": (
                f"repaired:opportunity_updates[{index}]:split_initial_state"
            ),
        })
    if not warnings:
        return [], []
    rows[:] = repaired
    for canonical_index, source_index in enumerate(source_indices):
        if canonical_index != source_index:
            pointer_map[f"/opportunity_updates/{canonical_index}"] = (
                f"/opportunity_updates/{source_index}"
            )
    return warnings, actions


def _derive_market_session_local_time(sessions: Any) -> None:
    """Fill an absent or stale ``market_sessions.markets[i].local_time``.

    ``local_time`` is a pure function of ``observed_at`` and the market's
    IANA ``timezone``, the same conversion
    ``market_sessions.validate_market_sessions`` checks it against. Reuses
    that validator's own tz-aware timestamp parsing so this derivation
    cannot drift from the check it feeds. Left alone when the timezone is
    missing/invalid or ``observed_at`` does not parse, so the existing
    error still fires.
    """
    if not isinstance(sessions, Mapping):
        return
    observed_at = _parse_market_timestamp(sessions.get("observed_at"))
    if observed_at is None:
        return
    markets = sessions.get("markets")
    if not isinstance(markets, list):
        return
    for market in markets:
        if not isinstance(market, dict):
            continue
        timezone_name = _text(market.get("timezone"))
        try:
            timezone = ZoneInfo(timezone_name)
        except (ZoneInfoNotFoundError, ValueError):
            continue
        expected = observed_at.astimezone(timezone)
        local_time = _parse_market_timestamp(market.get("local_time"))
        if (
            local_time is None
            or abs((local_time - expected).total_seconds()) > 60
            or local_time.utcoffset() != expected.utcoffset()
        ):
            market["local_time"] = expected.isoformat()


def _derive_decision_repetition_evidence_delta(
    canonical: dict[str, Any],
    *,
    stage_ids: Sequence[str],
) -> None:
    """Normalize ``decision.repetition_review.evidence_delta`` refs.

    Reuses ``decision_repetition._current_evidence_refs`` (the exact set
    ``decision_repetition_evidence_ref_invalid`` checks against) against a
    synthetic document carrying this cycle's real ``findings`` and the
    ``stage_ids`` this build will assign to ``cognitive_stages`` -- the
    real ``cognitive_stages`` list isn't built yet at this point in
    ``build_semantic_candidate`` (it embeds a deep-copy of this very
    ``repetition_review``, so the fix must land first). Two distinct
    fixes:

    1. An item that omits the ``finding:``/``stage:`` prefix but otherwise
       matches a current finding/stage id exactly is a pure format gap --
       the id is unambiguous, so the prefix is added.
    2. An item that is not a current ref at all (free-form prose, a stale
       cycle-suffixed id, an invented id) cannot be mapped to one specific
       finding without guessing. Only when new_evidence findings actually
       exist for this cycle, every such invalid item is replaced by the
       full set of current-cycle ``finding:<id>`` refs, and the host's
       original text is appended to ``rationale`` so nothing written is
       lost. With no current findings, nothing is changed: an unfixable
       "new evidence" claim with no new evidence is a real error.
    """
    decision = canonical.get("decision")
    if not isinstance(decision, Mapping):
        return
    review = decision.get("repetition_review")
    if not isinstance(review, Mapping):
        return
    if _text(review.get("disposition")) != "new_evidence":
        return
    evidence_delta = review.get("evidence_delta")
    if not isinstance(evidence_delta, list):
        return
    synthetic_document = {
        "cognitive_stages": [
            {"stage_id": stage_id} for stage_id in stage_ids
        ],
        "findings": canonical.get("findings"),
    }
    current_refs = _current_evidence_refs(synthetic_document)
    finding_ids = {
        ref.removeprefix("finding:")
        for ref in current_refs
        if ref.startswith("finding:")
    }
    stage_id_set = {
        ref.removeprefix("stage:")
        for ref in current_refs
        if ref.startswith("stage:")
    }
    normalized: list[str] = []
    invalid_original: list[str] = []
    changed = False
    for item in evidence_delta:
        text = _text(item) if isinstance(item, str) else ""
        if text in current_refs:
            normalized.append(text)
            continue
        if text in finding_ids:
            normalized.append(f"finding:{text}")
            changed = True
            continue
        if text in stage_id_set:
            normalized.append(f"stage:{text}")
            changed = True
            continue
        invalid_original.append(item if isinstance(item, str) else repr(item))
        changed = True
    if not changed:
        return
    if invalid_original:
        if not finding_ids:
            return
        for finding_id in sorted(finding_ids):
            ref = f"finding:{finding_id}"
            if ref not in normalized:
                normalized.append(ref)
        preserved = "; ".join(invalid_original)
        rationale = _text(review.get("rationale"))
        review["rationale"] = (
            f"{rationale} [host evidence_delta preserved: {preserved}]"
            if rationale
            else f"[host evidence_delta preserved: {preserved}]"
        )
    review["evidence_delta"] = normalized


def _normalize_host_work_progress(source: dict[str, Any]) -> None:
    """Keep the host's own progress text when it used the older field name,
    and fill the host_work receipt ``schema_version`` only when it is
    unambiguous (real refusal qzjaccount9, 2026-10-23: omitted). Missing
    becomes the single current version; the numeric string of that version
    becomes the int. Any other value is left for host_work validation to
    refuse."""
    work = source.get("host_work")
    if not isinstance(work, dict):
        return
    if "schema_version" not in work:
        work["schema_version"] = HOST_WORK_RECEIPT_SCHEMA_VERSION
    elif (
        isinstance(work["schema_version"], str)
        and work["schema_version"].strip()
        == str(HOST_WORK_RECEIPT_SCHEMA_VERSION)
    ):
        work["schema_version"] = HOST_WORK_RECEIPT_SCHEMA_VERSION
    if "result" in work:
        return
    progress = work.get("last_completed_step")
    if isinstance(progress, str) and progress.strip():
        work["result"] = progress


def required_top_level(
    value: Mapping[str, Any], *, focused: bool,
) -> frozenset[str]:
    """The top-level keys build_semantic_candidate refuses as
    semantic_top_level_missing for this source (after carry-forward)."""
    required = (
        REQUIRED_TOP_LEVEL - WORK_SESSION_ONLY_FIELDS if focused
        else REQUIRED_TOP_LEVEL
    )
    if research_agenda_optional(value):
        required = required - {"research_agenda"}
    # Protocol v2 slice 4: a post-cutover cycle may omit market_scout_report.
    if market_scout_optional(value):
        required = required - {"market_scout_report"}
    # Protocol v2 slice 3: a post-cutover full cycle may send stage_status
    # instead of stage_outputs.
    if not focused and uses_compact_stage_status(value):
        required = required - {"stage_outputs"}
    # Protocol v2 slice 5: a post-cutover full cycle sends learning rows only
    # for stages that carry an artifact (mark_sparse_learning_dispositions).
    if not focused and sparse_learning_dispositions_allowed(value):
        required = required - {LEARNING_DISPOSITIONS_FIELD}
    return frozenset(required)


def host_preflight(
    as_of: str, *, compact_stage_status: bool = False,
) -> dict[str, Any]:
    """FEEDBACK next_candidate_template.preflight: admission's structural
    rules for a cycle at ``as_of``, which preflight(candidate,FEEDBACK) in the
    host's STRICT-CORE HELPERS (host_tools/host_helpers.js) checks before the
    staging write.

    ``top_level`` maps every top-level key build_semantic_candidate refuses
    as missing (plus the schema version the template carries) to its type,
    and ``patterns`` pin the text of some of them; a focused run (host_work
    set) skips ``full_review_only``, and a key the candidate lists in
    unchanged_from_prior may be omitted (admission checks the carry). When
    the template asks for ``compact_stage_status`` rows (slice 3, after its
    cutover) ``stage_status`` replaces ``stage_outputs``. Every
    evidence_calls producer must be one of ``producers``. A full review has
    a stage output (or stage_status row) for every id in ``stages``, every
    selected research_agenda candidate and every
    research[].specialist_stage_id but ``stage_anchors``. A focused run's
    host_work.evidence is a non-empty list of ``host_work_evidence`` refs
    or finding:<id> of one of its findings (runtime/host_work.py).
    """
    probe: dict[str, Any] = {"as_of": as_of}
    if compact_stage_status:
        probe[STAGE_STATUS_FIELD] = []
    required = set(required_top_level(probe, focused=False)) | {
        "semantic_input_schema_version"}
    if uses_compact_stage_status(probe):
        required.add(STAGE_STATUS_FIELD)
    return {
        "stage_fields": sorted(STAGE_OUTPUT_REQUIRED_FIELDS),
        "stage_formats": {
            "stage_outputs": {
                "statuses": sorted(_STAGE_STATUSES),
                "completed_aliases": sorted(_PARTIAL_STAGE_STATUSES),
            },
            "stage_status": {
                "statuses": sorted(COMPACT_STAGE_STATUSES),
                "aliases": dict(COMPACT_STATUS_ALIASES),
                "allowed_after": COMPACT_STAGE_STATUS_EFFECTIVE_AT,
            },
        },
        "call_fields": list(TOOL_CALL_REQUIRED_FIELDS),
        "capture_origins": sorted(CAPTURE_ORIGINS),
        "capture_aliases": dict(CAPTURE_ORIGIN_ALIASES),
        "result_origin_aliases": dict(RESULT_ORIGIN_ALIASES),
        "canonical_result_lines": {
            "max_chars": CANONICAL_MAX_LINE_CHARS,
            "indent": CANONICAL_JSON_INDENT,
            "ensure_ascii": CANONICAL_ENSURE_ASCII,
            "connector_text_key": CANONICAL_CONNECTOR_TEXT_KEY,
            "depths": {"evidence": 4, "research": 5, "scout": 7},
        },
        "top_level": {
            key: kind for key, kind in TOP_LEVEL_TYPES.items()
            if key in required
        },
        "patterns": {
            key: value for key, value in HOST_PREFLIGHT_PATTERNS.items()
            if key in required
        },
        "full_review_only": sorted(
            required & (WORK_SESSION_ONLY_FIELDS | {STAGE_STATUS_FIELD})),
        "producers": sorted(DERIVABLE_EVIDENCE_PRODUCERS),
        "stages": [row[0] for row in CORE_STAGE_GRAPH],
        "stage_dependencies": {
            stage_id: list(_arbitration_dependencies(()) if stage_id == "evidence_arbitration" else dependencies)
            for stage_id, _phase, dependencies in CORE_STAGE_GRAPH
        },
        "specialist_dependencies": list(SPECIALIST_DEPENDENCIES),
        "stage_anchors": sorted(
            RESEARCH_BINDING_ANCHOR_STAGES - CORE_STAGE_IDS),
        "host_work_evidence": sorted(HOST_WORK_EVIDENCE_STAGE_REFS),
    }


def build_semantic_candidate(
    value: Mapping[str, Any],
    *,
    filename: str,
    records: Sequence[Mapping[str, Any]] = (),
    schedule_contract: Mapping[str, Any] | None = None,
) -> BuiltSemanticCandidate:
    value = deepcopy(dict(value))
    value.setdefault("snapshot", {})
    _normalize_host_work_progress(value)
    focused = value.get("host_work") is not None
    if focused:
        for field, default in (("research", []), ("findings", [])):
            value.setdefault(field, default)
    _normalize_evidence_wrapper_provenance(value)
    _drop_feedback_memory_distillation_echo(value)
    _lift_nested_tool_call_request(value)
    _link_market_session_evidence_by_call_id(value)
    _normalize_feedback_source_ref_echo(value)
    _normalize_web_source_published_at(value)
    _drop_empty_no_change_artifact_refs(value)
    _normalize_staged_instruction_shape(value)
    _normalize_change_condition_reviews(value)
    _drop_empty_change_conditions(value)
    _null_empty_mutation(value)
    _normalize_partial_stage_status(value)
    _normalize_forecast_registrations(value)
    _drop_attestation_projections(value)
    _normalize_string_projections(value)
    _normalize_specialist_stage_id_alias(value)
    _normalize_dispute_claim_aliases(value)
    _normalize_stale_specialist_stage_ids(value)
    cycle_id = _text(value.get("cycle_id"))
    if not cycle_id and filename.endswith(".semantic.json"):
        derived_cycle_id = Path(filename).name.removesuffix(
            ".semantic.json"
        )
        if derived_cycle_id.startswith("cycle-"):
            cycle_id = derived_cycle_id
    _normalize_known_opportunity_follow_up_refs(
        value,
        records,
        cycle_id=cycle_id or None,
    )
    _normalize_bare_evidence_refs(value)
    dropped_evidence_calls = _drop_redundant_stray_evidence_calls(value)
    dropped_evidence_calls.extend(_drop_redundant_nested_evidence_calls(value))
    if value.get("semantic_input_schema_version") is None:
        value["semantic_input_schema_version"] = (
            SEMANTIC_INPUT_SCHEMA_VERSION
        )
    value.pop("host_input_schema_version", None)
    if not _text(value.get("cycle_id")):
        target_name = canonical_target_name(filename)
        derived_cycle_id = Path(target_name).stem
        if derived_cycle_id.startswith("cycle-"):
            value["cycle_id"] = derived_cycle_id
    carry_forward = _carry_forward_fields(value, records)
    issues = []
    if value.get("semantic_input_schema_version") != (
        SEMANTIC_INPUT_SCHEMA_VERSION
    ):
        issues.append(SemanticIssue(
            "semantic_schema_version",
            "/semantic_input_schema_version",
        ))
    if "corrects_candidate_id" in value:
        corrects_candidate_id = value.get("corrects_candidate_id")
        if (
            corrects_candidate_id is not None
            and (
                not isinstance(corrects_candidate_id, str)
                or not corrects_candidate_id
                or corrects_candidate_id != corrects_candidate_id.strip()
            )
        ):
            issues.append(SemanticIssue(
                "semantic_corrects_candidate_id",
                "/corrects_candidate_id",
            ))
    if "host_input_schema_version" in value:
        issues.append(SemanticIssue(
            "semantic_canonical_version_forbidden",
            "/host_input_schema_version",
        ))
    required_fields = required_top_level(value, focused=focused)
    compact_stages = not focused and uses_compact_stage_status(value)
    issues.extend(
        SemanticIssue(
            "semantic_top_level_missing",
            f"/{field}",
            field,
        )
        for field in sorted(required_fields - set(value))
    )
    if issues:
        raise SemanticCandidateError(issues)

    pointer_map: dict[str, str] = {}
    reserved = RESERVED_TOP_LEVEL | (
        {STAGE_STATUS_FIELD} if compact_stage_status_allowed(value)
        else frozenset()
    )
    canonical = {
        key: deepcopy(item)
        for key, item in value.items()
        if key not in reserved
    }
    canonical.pop("semantic_input_schema_version", None)
    if "corrects_candidate_id" in value:
        canonical["corrects_candidate_id"] = value.get(
            "corrects_candidate_id"
        )
    canonical["host_input_schema_version"] = HOST_WORK_SCHEMA_VERSION if focused else 4
    canonical["evidence_coverage_schema_version"] = 1
    schedule_context_fill = _fill_schedule_context_mechanics(
        canonical,
        schedule_contract=schedule_contract,
    )
    _opportunity_updates_cycle_id = _text(canonical.get("cycle_id"))
    _derive_opportunity_update_event_id(
        canonical.get("opportunity_updates"),
        _opportunity_updates_cycle_id,
    )
    _derive_opportunity_update_from_state(
        canonical.get("opportunity_updates"),
        records,
        _opportunity_updates_cycle_id,
    )
    _derive_opportunity_update_to_state(
        canonical.get("opportunity_updates"),
        records,
        _opportunity_updates_cycle_id,
    )
    _derive_opportunity_update_thesis(
        canonical.get("opportunity_updates"),
        records,
        _opportunity_updates_cycle_id,
    )
    _derive_opportunity_update_identity(
        canonical.get("opportunity_updates"),
        records,
        _opportunity_updates_cycle_id,
    )
    _derive_stable_research_state_fields(
        canonical.get("opportunity_updates"),
        records,
        _opportunity_updates_cycle_id,
    )
    _derive_research_state_overlay(
        canonical.get("opportunity_updates"),
        records,
        _opportunity_updates_cycle_id,
    )
    restored_text_warnings, restored_text_actions = (
        _restore_stable_research_state_text(
            canonical.get("opportunity_updates"),
            records,
            _opportunity_updates_cycle_id,
        )
        if admission_repair_applies(canonical)
        else ([], [])
    )
    opportunity_creation_warnings, opportunity_creation_actions = (
        _split_opportunity_creation_intent(
            canonical.get("opportunity_updates"),
            records,
            _opportunity_updates_cycle_id,
            pointer_map,
            move_reopen_link=reopen_links_apply(canonical),
        )
        if _opportunity_creation_split_applies(canonical)
        else ([], [])
    )
    (
        canonical["tool_manifest_report"],
        tool_manifest_carry,
        tool_manifest_warnings,
    ) = _cycle_tool_manifest(
        canonical.get("tool_manifest_report"),
        records,
        best_effort=manifest_best_effort_applies(canonical),
    )
    if tool_manifest_carry is not None:
        carry_forward["tool_manifest_report"] = tool_manifest_carry
    issues = _carry_forward_guard_issues(value, carry_forward)
    if issues:
        raise SemanticCandidateError(issues)
    if carry_forward:
        canonical["carry_forward"] = {
            "fields": deepcopy(carry_forward),
        }

    sessions = canonical.get("market_sessions")
    if isinstance(sessions, Mapping):
        for market in sessions.get("markets") or ():
            if not isinstance(market, dict):
                continue
            status = market.get("status")
            if status in MARKET_STATUS_ALIASES:
                market["status"] = MARKET_STATUS_ALIASES[status]
        _derive_market_session_local_time(sessions)

    for research_index, research in enumerate(
        canonical.get("research") or ()
    ):
        if not isinstance(research, dict):
            continue
        calls = []
        for call_index, call in enumerate(research.get("tool_calls") or ()):
            calls.append(_canonical_call(
                call,
                pointer=f"/research/{research_index}/tool_calls/{call_index}",
                pointer_map=pointer_map,
                canonical_pointer=(
                    f"/research/{research_index}/tool_calls/{call_index}"
                ),
            ))
        research["tool_calls"] = calls

    # Protocol v2 slice 4: a post-cutover full cycle may omit the report. The
    # market_scout stage stays required, with the host's own output and no
    # report key: no scout calls, candidates or budget are derived.
    scout_absent = not focused and market_scout_report_absent(value)
    scout_report = (
        None if scout_absent
        else deepcopy(value.get("market_scout_report", {}))
    )
    if isinstance(scout_report, dict):
        calls = []
        for call_index, call in enumerate(
            scout_report.get("tool_calls") or ()
        ):
            calls.append(_canonical_call(
                call,
                pointer=f"/market_scout_report/tool_calls/{call_index}",
                pointer_map=pointer_map,
                canonical_pointer=(
                    "/market_scout_report/tool_calls/"
                    f"{call_index}"
                ),
            ))
        scout_report["tool_calls"] = calls
        for candidate in scout_report.get("candidates") or ():
            if isinstance(candidate, dict):
                # Runtime-derived keys from the FEEDBACK market_scout view.
                for key in _SCOUT_FEEDBACK_DERIVED_KEYS:
                    candidate.pop(key, None)

    # Pass 1: canonicalize every evidence call up front (no projection
    # yet) so the snapshot derivation below can read every producer's
    # connector result before any target's binding is computed.
    canonicalized_calls = []
    for index, wrapper in enumerate(value.get("evidence_calls") or ()):
        pointer = f"/evidence_calls/{index}"
        if not isinstance(wrapper, Mapping):
            raise SemanticCandidateError((
                SemanticIssue("semantic_evidence_call_object", pointer),
            ))
        producer = _text(wrapper.get("producer"))
        call_pointer = (
            f"{pointer}/call"
            if "call" in wrapper
            else pointer
        )
        call = _canonical_call(
            _evidence_call_input(
                wrapper,
                producer=producer,
            ),
            pointer=call_pointer,
            pointer_map=pointer_map,
            canonical_pointer=f"/evidence_calls/{index}/call",
        )
        _wrap_bare_saved_instructions_result(producer, call)
        _normalize_attested_result_origin(producer, call)
        canonicalized_calls.append((index, pointer, wrapper, producer, call))

    _validate_market_session_evidence_times(
        canonical.get("market_sessions"),
        canonicalized_calls,
    )

    snapshot_derivation_issues, snapshot_derivations = (
        _derive_snapshot_from_evidence(
            canonical,
            [
                (index, producer, call)
                for index, _pointer, _wrapper, producer, call
                in canonicalized_calls
            ],
        )
    )
    binding_issues, binding_derivations = (
        _derive_bound_targets_from_projections(
            canonical,
            [
                (index, wrapper, call)
                for index, _pointer, wrapper, _producer, call
                in canonicalized_calls
            ],
        )
    )
    snapshot_derivation_issues.extend(binding_issues)
    snapshot_derivations.extend(binding_derivations)

    attestation_issues, attestation_derivations = (
        _derive_snapshot_from_attestation(
            canonical,
            [
                (index, producer, call)
                for index, _pointer, _wrapper, producer, call
                in canonicalized_calls
            ],
        )
    )
    if attestation_issues:
        raise SemanticCandidateError(attestation_issues)
    snapshot_derivations.extend(attestation_derivations)

    # Pass 2: derive each producer's projection now that any absent
    # snapshot target has been filled from this cycle's own evidence.
    evidence_calls = []
    for index, pointer, wrapper, producer, call in canonicalized_calls:
        origin = call["provenance"]["capture"]["capture_origin"]
        market_region = (
            _market_region_for_evidence_call(
                canonical.get("market_sessions"), wrapper, call,
            )
            if producer == "market_sessions"
            else _text(wrapper.get("market_region"))
        )
        explicit_projection = wrapper.get("projection")
        projection = (
            _bind_derived_targets(
                deepcopy(explicit_projection), index, snapshot_derivations,
            )
            if explicit_projection is not None
            else None
            if origin in ("host_summary", "host_attestation")
            else _derive_projection(
                producer,
                call.get("result"),
                canonical,
                market_region=market_region,
                pointer=pointer,
            )
        )
        evidence_calls.append({
            "producer": producer,
            "projection": projection,
            "call": call,
        })
        if producer == "market_sessions":
            for market in _market_session_markets(
                canonical.get("market_sessions")
            ):
                if (
                    isinstance(market, dict)
                    and _text(market.get("region")).upper() == market_region.upper()
                ):
                    evidence_ids = market.setdefault(
                        "evidence_tool_call_ids",
                        [],
                    )
                    call_id = call["tool_call_id"]
                    if isinstance(evidence_ids, list) and call_id not in evidence_ids:
                        evidence_ids.append(call_id)
    canonical["evidence_calls"] = evidence_calls

    portfolio_carry_metadata, portfolio_stage_extra = (
        _apply_portfolio_carry_forward(value, canonical, records)
    )
    if portfolio_carry_metadata:
        existing_carry_forward = canonical.get("carry_forward")
        if not isinstance(existing_carry_forward, dict):
            existing_carry_forward = {"fields": {}}
            canonical["carry_forward"] = existing_carry_forward
        existing_carry_forward.setdefault("fields", {}).update(
            portfolio_carry_metadata
        )

    # Protocol v2 slice 2: a post-cutover full cycle may omit the agenda.
    # The research_director stage stays required, with the host's compact
    # output and no agenda key; research binding then selects specialists.
    agenda_absent = not focused and research_agenda_absent(value)
    agenda = (
        None if agenda_absent
        else deepcopy(value.get("research_agenda", {}))
    )
    leniency_warnings: list[str] = []
    leniency_actions: list[dict[str, str]] = []
    if focused:
        specialists = []
    elif agenda_absent:
        specialists = _research_bound_specialists(value)
    else:
        try:
            specialists = _selected_specialists(agenda)
        except SemanticCandidateError as error:
            # instruction_run_leniency: a verified instruction run without a
            # usable agenda selection runs no specialist stage instead of
            # being refused; nothing is selected or invented for it.
            if not instruction_run_leniency_applies(value):
                raise
            specialists = []
            for issue in error.issues:
                leniency_warnings.append(
                    leniency_warning(issue.code, issue.pointer)
                )
                leniency_actions.append({
                    "error": (
                        "semantic_candidate_invalid:"
                        f"{issue.code}|{issue.pointer}|{issue.detail}"
                    ),
                    "code": issue.code,
                    "action": "dropped:" + leniency_action(
                        "no_specialist_stage"
                    ),
                })
    _derive_decision_repetition_evidence_delta(
        canonical,
        stage_ids=CORE_STAGE_IDS | set(specialists),
    )
    stage_pointers: dict[str, str] = {}
    stage_warnings: list[str] = []
    if not focused and compact_stage_status_ignored(value):
        stage_warnings.append("stage_status_ignored:full_stage_outputs_present")
    if compact_stages:
        # Protocol v2 slice 3: expand the host's compact status into the
        # canonical stage fields; nothing is derived (expand_compact_stage).
        compact_issues = _compact_stage_issues(value, specialists)
        if compact_issues:
            raise SemanticCandidateError(compact_issues)
        compact_rows = compact_stage_map(value)
        for row_index, row in enumerate(value.get(STAGE_STATUS_FIELD) or ()):
            row_id = _text(row.get("stage_id")) if isinstance(row, Mapping) else ""
            if row_id and row_id not in stage_pointers:
                stage_pointers[row_id] = f"/{STAGE_STATUS_FIELD}/{row_index}"
        stage_outputs = {}
        for stage_id in [row[0] for row in CORE_STAGE_GRAPH] + [
            item for item in specialists if item not in CORE_STAGE_IDS
        ]:
            stage_outputs[stage_id] = expand_compact_stage(compact_rows[stage_id])
            stage_warnings.extend(
                compact_row_warnings(compact_rows[stage_id], stage_id)
            )
    else:
        stage_outputs = (
            value.get("stage_outputs", {}) if focused
            else value.get("stage_outputs")
        )
    if not isinstance(stage_outputs, Mapping):
        raise SemanticCandidateError((
            SemanticIssue(
                "semantic_stage_outputs_object",
                "/stage_outputs",
            ),
        ))
    stage_specs = []
    stage_graph = (
        (
            ("portfolio", "observe", ()),
            ("host_work", "work", ("portfolio",)),
            ("decision", "decision", ("host_work",)),
        )
        if focused else CORE_STAGE_GRAPH
    )
    if focused:
        work = canonical["host_work"]
        if not isinstance(work, Mapping):
            raise SemanticCandidateError((
                SemanticIssue("host_work_required", "/host_work"),
            ))
        next_step = work.get("next_step")
        blockers = work.get("blockers")
        blockers = blockers if isinstance(blockers, list) else []
        work_status = "blocked" if work.get("status") == "blocked" else "completed"
        stage_outputs = {
            "portfolio": {
                "status": "completed",
                "tools_used": sorted({
                    str(row["call"].get("tool"))
                    for row in evidence_calls
                    if isinstance(row.get("call"), Mapping)
                    and row["call"].get("tool")
                }),
                "observations": ["Host-supplied account evidence."],
                "evidence_status": "unknown",
                "blockers": [],
                "confidence": None,
                "next_actions": [],
            },
            "host_work": {
                "status": work_status,
                "tools_used": sorted({
                    str(call.get("tool"))
                    for row in canonical.get("research", [])
                    if isinstance(row, Mapping)
                    for call in row.get("tool_calls") or ()
                    if isinstance(call, Mapping) and call.get("tool")
                }),
                "observations": [work.get("result")],
                "evidence_status": "unknown",
                "blockers": blockers,
                "confidence": None,
                "next_actions": [next_step] if next_step else [],
            },
            "decision": {
                "status": (
                    "blocked" if canonical["decision"].get("status") == "blocked"
                    else "completed"
                ),
                "tools_used": [],
                "observations": [canonical["decision"].get("rationale")],
                "evidence_status": "unknown",
                "blockers": blockers if work_status == "blocked" else [],
                "confidence": None,
                "next_actions": [next_step] if next_step else [],
            },
        }
    for stage_id, phase, dependencies in stage_graph:
        if stage_id == "evidence_arbitration":
            dependencies = _arbitration_dependencies(specialists)
        extra = (
            {
                "market_scout_report": scout_report,
                **(
                    {"carry_forward": {
                        "market_scout_report":
                        carry_forward["market_scout_report"],
                    }}
                    if "market_scout_report" in carry_forward
                    else {}
                ),
            }
            if stage_id == "market_scout" and not scout_absent
            else None
            if stage_id == "market_scout"
            else None
            if stage_id == "research_director" and agenda_absent
            else {
                "research_agenda": agenda,
                **(
                    {"carry_forward": {
                        "research_agenda":
                        carry_forward["research_agenda"],
                    }}
                    if "research_agenda" in carry_forward
                    else {}
                ),
            }
            if stage_id == "research_director"
            else {
                "decision_status": canonical["decision"].get("status"),
                "rationale": canonical["decision"].get("rationale"),
                **(
                    {
                        "repetition_review":
                        canonical["decision"]["repetition_review"],
                    }
                    if "repetition_review" in canonical["decision"]
                    else {}
                ),
                **(
                    {
                        "forecast_assessment":
                        canonical["decision"]["forecast_assessment"],
                    }
                    if "forecast_assessment" in canonical["decision"]
                    else {}
                ),
                **(
                    {
                        "change_conditions":
                        canonical["decision"]["change_conditions"],
                    }
                    if "change_conditions" in canonical["decision"]
                    else {}
                ),
                **(
                    {
                        "change_condition_reviews":
                        canonical["decision"]["change_condition_reviews"],
                    }
                    if "change_condition_reviews" in canonical["decision"]
                    else {}
                ),
            }
            if stage_id == "decision"
            else portfolio_stage_extra
            if stage_id == "portfolio" and portfolio_stage_extra
            else None
        )
        stage_specs.append((stage_id, phase, dependencies, extra))
        if stage_id == "memory_retrieval":
            stage_specs.extend(
                (
                    specialist,
                    "specialist",
                    SPECIALIST_DEPENDENCIES,
                    None,
                )
                for specialist in specialists
            )
    canonical["cognitive_stages"] = [
        _stage_row(
            stage_id,
            phase,
            dependencies,
            stage_outputs.get(stage_id),
            extra_output=extra,
            pointer_map=pointer_map,
            index=index,
            source_pointer=stage_pointers.get(stage_id),
        )
        for index, (stage_id, phase, dependencies, extra)
        in enumerate(stage_specs)
    ]
    for index, (stage_id, _phase, _dependencies, _extra) in enumerate(
        stage_specs
    ):
        output_pointer = f"/cognitive_stages/{index}/output"
        if stage_id == "market_scout":
            if not scout_absent:
                pointer_map[
                    f"{output_pointer}/market_scout_report"
                ] = "/market_scout_report"
        elif stage_id == "research_director" and not agenda_absent:
            pointer_map[
                f"{output_pointer}/research_agenda"
            ] = "/research_agenda"
        elif stage_id == "decision":
            pointer_map[
                f"{output_pointer}/decision_status"
            ] = "/decision/status"
            pointer_map[
                f"{output_pointer}/rationale"
            ] = "/decision/rationale"
            if "repetition_review" in canonical["decision"]:
                pointer_map[
                    f"{output_pointer}/repetition_review"
                ] = "/decision/repetition_review"
            if "forecast_assessment" in canonical["decision"]:
                pointer_map[
                    f"{output_pointer}/forecast_assessment"
                ] = "/decision/forecast_assessment"
            if "change_conditions" in canonical["decision"]:
                pointer_map[
                    f"{output_pointer}/change_conditions"
                ] = "/decision/change_conditions"
            if "change_condition_reviews" in canonical["decision"]:
                pointer_map[
                    f"{output_pointer}/change_condition_reviews"
                ] = "/decision/change_condition_reviews"
    if not focused:
        # Protocol v2 slice 5: an omitted learning stage is recorded as
        # no_change under the persisted sparse-v1 marker; nothing else.
        mark_sparse_learning_dispositions(canonical)
    canonical_bytes = (
        json.dumps(
            canonical,
            indent=CANONICAL_JSON_INDENT,
            ensure_ascii=CANONICAL_ENSURE_ASCII,
            sort_keys=False,
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")
    serialization_issues = validate_canonical_bytes(canonical_bytes, canonical)
    if serialization_issues:
        raise SemanticCandidateError(tuple(
            SemanticIssue(
                issue.split(":", 1)[0],
                "/",
                issue,
            )
            for issue in serialization_issues
        ))
    return BuiltSemanticCandidate(
        canonical=canonical,
        canonical_bytes=canonical_bytes,
        target_name=canonical_target_name(filename),
        pointer_map=pointer_map,
        builder_version=SEMANTIC_BUILDER_VERSION,
        snapshot_derivations=tuple(snapshot_derivations),
        snapshot_derivation_issues=tuple(snapshot_derivation_issues),
        dropped_evidence_calls=tuple(dropped_evidence_calls),
        schedule_context_fill=tuple(schedule_context_fill),
        admission_warnings=(
            *stage_warnings, *leniency_warnings,
            *restored_text_warnings, *opportunity_creation_warnings,
            *tool_manifest_warnings,
        ),
        admission_quarantine=(
            *leniency_actions, *restored_text_actions,
            *opportunity_creation_actions,
        ),
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build one canonical v4 candidate from semantic JSON.",
    )
    parser.add_argument("input")
    parser.add_argument("--output")
    args = parser.parse_args(
        sys.argv[1:] if argv is None else list(argv)
    )
    path = Path(args.input)
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, Mapping):
            raise SemanticCandidateError((
                SemanticIssue(
                    "semantic_root_object_required",
                    "/",
                ),
            ))
        built = build_semantic_candidate(
            value,
            filename=path.name,
        )
    except (
        OSError,
        json.JSONDecodeError,
        SemanticCandidateError,
    ) as error:
        print(f"semantic candidate refused: {error}", file=sys.stderr)
        return 1
    if args.output:
        Path(args.output).write_bytes(built.canonical_bytes)
    else:
        sys.stdout.buffer.write(built.canonical_bytes)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
