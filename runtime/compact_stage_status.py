"""Protocol v2 slice 3: compact stage status instead of full stage_outputs.

docs/PROTOCOL_V2.md. For a full cycle whose effective ``as_of`` is strictly
after ``COMPACT_STAGE_STATUS_EFFECTIVE_AT`` the host may send, instead of
``stage_outputs``, a top-level ``stage_status`` list with one row per
required stage::

    {"stage_id", "status", "summary", "evidence", "blockers", "confidence"}

``status`` is completed | blocked | skipped (``skipped_with_reason`` is read as
skipped), ``summary`` one host-authored line of at most 300 characters,
``evidence`` 1-8 current-cycle ``stage:<id>``/``finding:<id>`` refs,
``blockers`` a list (may be empty) and ``confidence`` a number in [0, 1] or
null. The builder expands each row into the canonical stage output without
inventing anything (``expand_compact_stage``): the summary is the stage's
single observation line, fields the shape never carries (``tools_used``,
``evidence_status``, ``next_actions``) and optional fields the host omitted
become explicit markers listed in ``not_provided``, and the output carries
``stage_output_shape: "compact-v1"``. Validators accept those markers only for
compact-v1 outputs of post-cutover cycles.

The required stage set does not change and nothing is derived: a missing core
row refuses, a status outside the vocabulary refuses, and a stage is completed
only when the host wrote ``completed`` for it (the partial-status repair of
full stage_outputs does not apply). Full ``stage_outputs`` stay accepted and
win when both are sent. Pre-cutover cycles keep today's rules exactly; the
gate reads the cycle's own ``as_of`` (never the wall clock), and the module
global is read at call time so ``ops/protocol_v2_parity.py --slice 3`` can
patch it.

No runtime imports besides ``timestamps``, so the builder, the executor's
validators and the consumers can all use it without an import cycle.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Collection, Iterable, Mapping

from .operator_switches import switch_on
from .timestamps import effective_as_of, parse_iso_timestamp

COMPACT_STAGE_STATUS_EFFECTIVE_AT = "2026-10-31T00:00:00Z"
# The FEEDBACK template keeps asking for stage_outputs until the operator
# turns this on after one canary run, and even then only after the cutover.
PROTOCOL_V2_SLICE3_TEMPLATE_ENV = "SOVEREIGN_PROTOCOL_V2_SLICE3_TEMPLATE"

STAGE_STATUS_FIELD = "stage_status"
COMPACT_STAGE_SHAPE = "compact-v1"
STAGE_OUTPUT_SHAPE_KEY = "stage_output_shape"
NOT_PROVIDED = "not_provided"
NOT_PROVIDED_KEY = "not_provided"
COMPACT_STAGE_STATUSES = frozenset({"completed", "blocked", "skipped"})
COMPACT_STATUS_ALIASES = {"skipped_with_reason": "skipped"}
COMPACT_ROW_FIELDS = (
    "stage_id", "status", "summary", "evidence", "blockers", "confidence",
)
MAX_SUMMARY_CHARS = 300
MAX_EVIDENCE_REFS = 8
EVIDENCE_REF_PREFIXES = ("stage:", "finding:")
# Canonical stage-output fields the compact shape never carries.
NEVER_PROVIDED = ("evidence_status", "next_actions", "tools_used")
# Optional compact field -> the canonical output field it fills.
OPTIONAL_FIELD_TARGETS = {
    "summary": "observations",
    "evidence": "evidence",
    "blockers": "blockers",
    "confidence": "confidence",
}
NOT_PROVIDED_FIELDS = frozenset(NEVER_PROVIDED) | frozenset(
    OPTIONAL_FIELD_TARGETS.values()
)


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _after_cutover(observed: datetime | None) -> bool:
    cutover = parse_iso_timestamp(COMPACT_STAGE_STATUS_EFFECTIVE_AT)
    return (
        observed is not None and observed.tzinfo is not None
        and cutover is not None and cutover.tzinfo is not None
        and observed > cutover
    )


def compact_stage_status_allowed(data: Any) -> bool:
    """True when this cycle's effective as_of is strictly after the cutover.

    A missing or unparseable as_of stays on the pre-cutover side.
    """
    value = effective_as_of(data) if isinstance(data, Mapping) else None
    return _after_cutover(
        parse_iso_timestamp(value) if isinstance(value, str) else None
    )


def compact_stage_template_enabled(
    now: datetime,
    *,
    environ: Mapping[str, str] | None = None,
    profile_root: Path | str | None = None,
) -> bool:
    """True when FEEDBACK should ask for stage_status instead of
    stage_outputs: the operator switch and a time after the cutover, so the
    template never asks for a shape admission does not accept yet."""
    return switch_on(
        PROTOCOL_V2_SLICE3_TEMPLATE_ENV, environ=environ, profile_root=profile_root,
    ) and _after_cutover(now)


def uses_compact_stage_status(source: Any) -> bool:
    """A post-cutover full-cycle source that sent stage_status and no
    stage_outputs (full stage_outputs win when both are present)."""
    return (
        isinstance(source, Mapping)
        and STAGE_STATUS_FIELD in source
        and source.get("stage_outputs") is None
        and compact_stage_status_allowed(source)
    )


def compact_stage_status_ignored(source: Any) -> bool:
    """Both shapes were sent after the cutover; stage_outputs is used."""
    return (
        isinstance(source, Mapping)
        and STAGE_STATUS_FIELD in source
        and source.get("stage_outputs") is not None
        and compact_stage_status_allowed(source)
    )


def compact_stage_map(source: Any) -> dict[str, Mapping[str, Any]]:
    """``stage_id -> row`` for a compact source (first row per id wins; the
    validator refuses duplicates)."""
    if not uses_compact_stage_status(source):
        return {}
    rows = source.get(STAGE_STATUS_FIELD)
    out: dict[str, Mapping[str, Any]] = {}
    for row in rows if isinstance(rows, list) else ():
        if isinstance(row, Mapping):
            stage_id = _text(row.get("stage_id"))
            if stage_id and stage_id not in out:
                out[stage_id] = row
    return out


def host_stage_outputs(source: Any) -> Any:
    """The host-authored per-stage objects, keyed by stage id, whichever
    shape the source used (research binding reads the keys)."""
    if uses_compact_stage_status(source):
        return compact_stage_map(source)
    return source.get("stage_outputs") if isinstance(source, Mapping) else None


def compact_status(value: Any) -> str | None:
    """The status a compact row declares, or None when it is not one of
    completed | blocked | skipped (never repaired: only the host can say a
    stage completed)."""
    if not isinstance(value, str):
        return None
    status = COMPACT_STATUS_ALIASES.get(value, value)
    return status if status in COMPACT_STAGE_STATUSES else None


def _summary_problem(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        return "not_text"
    if "\n" in value or "\r" in value:
        return "multi_line"
    if len(value.strip()) > MAX_SUMMARY_CHARS:
        return "too_long"
    return ""


def one_line_summary(value: str) -> str:
    """The host's summary on one line, cut to MAX_SUMMARY_CHARS (best-effort
    repair: keeps the host's words, adds none)."""
    text = " ".join(value.split())
    if len(text) <= MAX_SUMMARY_CHARS:
        return text
    return text[:MAX_SUMMARY_CHARS - 3].rstrip() + "..."


def _confidence_ok(value: Any) -> bool:
    return value is None or (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and 0.0 <= float(value) <= 1.0
    )


def compact_row_issues(
    rows: Any,
    *,
    required_stage_ids: Iterable[str],
    current_refs: Collection[str],
) -> list[tuple[str, str, str]]:
    """``(code, pointer, detail)`` for every defect of a compact stage list.

    Only rows of required stages are checked, like full stage_outputs (an
    extra row for a stage nobody selected or bound is ignored).
    """
    pointer = f"/{STAGE_STATUS_FIELD}"
    if not isinstance(rows, list):
        return [("semantic_stage_status_list", pointer, "")]
    issues: list[tuple[str, str, str]] = []
    required = list(dict.fromkeys(required_stage_ids))
    seen: dict[str, int] = {}
    for index, row in enumerate(rows):
        row_pointer = f"{pointer}/{index}"
        if not isinstance(row, Mapping):
            issues.append(("semantic_stage_status_object", row_pointer, ""))
            continue
        stage_id = _text(row.get("stage_id"))
        if not stage_id:
            issues.append((
                "semantic_stage_status_stage_id", f"{row_pointer}/stage_id", "",
            ))
            continue
        if stage_id in seen:
            issues.append((
                "semantic_stage_status_duplicate",
                f"{row_pointer}/stage_id",
                stage_id,
            ))
            continue
        seen[stage_id] = index
        if stage_id not in required:
            continue
        if compact_status(row.get("status")) is None:
            issues.append((
                "semantic_stage_status_invalid",
                f"{row_pointer}/status",
                f"{stage_id}:{row.get('status')!r}"[:120],
            ))
        if "summary" in row:
            problem = _summary_problem(row["summary"])
            if problem:
                issues.append((
                    "semantic_stage_status_summary_invalid",
                    f"{row_pointer}/summary",
                    problem,
                ))
        if "evidence" in row:
            issues.extend(_evidence_issues(
                row["evidence"], f"{row_pointer}/evidence", current_refs,
            ))
        if "blockers" in row:
            blockers = row["blockers"]
            if not isinstance(blockers, list):
                issues.append((
                    "semantic_stage_status_blockers_invalid",
                    f"{row_pointer}/blockers",
                    "not_list",
                ))
            else:
                issues.extend(
                    (
                        "semantic_stage_status_blockers_invalid",
                        f"{row_pointer}/blockers/{item_index}",
                        "not_text",
                    )
                    for item_index, item in enumerate(blockers)
                    if not _text(item)
                )
        if "confidence" in row and not _confidence_ok(row["confidence"]):
            issues.append((
                "semantic_stage_status_confidence_invalid",
                f"{row_pointer}/confidence",
                "",
            ))
    issues.extend(
        ("semantic_stage_status_missing", pointer, stage_id)
        for stage_id in required
        if stage_id not in seen
    )
    return issues


def _evidence_issues(
    refs: Any, pointer: str, current_refs: Collection[str],
) -> list[tuple[str, str, str]]:
    if not isinstance(refs, list):
        return [("semantic_stage_status_evidence_invalid", pointer, "not_list")]
    if not refs:
        return [("semantic_stage_status_evidence_invalid", pointer, "empty")]
    issues = []
    seen: set[str] = set()
    for index, ref in enumerate(refs):
        if not isinstance(ref, str) or ref not in current_refs:
            issues.append((
                "semantic_stage_status_evidence_ref_invalid",
                f"{pointer}/{index}",
                str(ref)[:120],
            ))
        elif ref in seen:
            issues.append((
                "semantic_stage_status_evidence_ref_invalid",
                f"{pointer}/{index}",
                "duplicate",
            ))
        else:
            seen.add(ref)
    if not issues and len(refs) > MAX_EVIDENCE_REFS:
        issues.append(
            ("semantic_stage_status_evidence_invalid", pointer, "too_many")
        )
    return issues


def compact_row_warnings(row: Mapping[str, Any], stage_id: str) -> list[str]:
    """Admission warnings for a validated required row: optional fields the
    host left out (they become not_provided markers) and keys outside the
    compact-v1 shape (not carried)."""
    warnings = []
    omitted = [field for field in OPTIONAL_FIELD_TARGETS if field not in row]
    if omitted:
        warnings.append(
            f"stage_status_not_provided:{stage_id}:" + "|".join(omitted)
        )
    extra = sorted(str(key) for key in row if key not in COMPACT_ROW_FIELDS)
    if extra:
        warnings.append(
            f"stage_status_fields_ignored:{stage_id}:" + "|".join(extra)
        )
    return warnings


def expand_compact_stage(row: Mapping[str, Any]) -> dict[str, Any]:
    """The canonical stage fields for one validated compact row.

    Same keys as a full stage output, so the builder's stage row and every
    validator see the usual shape. Nothing is invented: the summary is the
    one observation line, and every field the host did not provide is an
    explicit empty value named in ``not_provided`` (``evidence_status`` is
    the literal marker ``"not_provided"``).
    """
    omitted = {
        OPTIONAL_FIELD_TARGETS[field]
        for field in OPTIONAL_FIELD_TARGETS
        if field not in row
    }
    return {
        "status": compact_status(row.get("status")),
        "tools_used": [],
        STAGE_OUTPUT_SHAPE_KEY: COMPACT_STAGE_SHAPE,
        "observations": [row["summary"].strip()] if "summary" in row else [],
        "evidence": list(row["evidence"]) if "evidence" in row else [],
        "evidence_status": NOT_PROVIDED,
        "blockers": list(row["blockers"]) if "blockers" in row else [],
        "confidence": row["confidence"] if "confidence" in row else None,
        "next_actions": [],
        NOT_PROVIDED_KEY: sorted(set(NEVER_PROVIDED) | omitted),
    }


def is_compact_stage_output(output: Any) -> bool:
    return (
        isinstance(output, Mapping)
        and output.get(STAGE_OUTPUT_SHAPE_KEY) == COMPACT_STAGE_SHAPE
    )


def compact_stage_output_accepted(data: Any, output: Any) -> bool:
    """The compact-v1 markers are valid only in a post-cutover cycle."""
    return is_compact_stage_output(output) and compact_stage_status_allowed(data)


def compact_stage_output_errors(
    data: Mapping[str, Any], stage: Mapping[str, Any],
) -> list[str]:
    """Canonical checks for a stage output that claims compact-v1.

    A pre-cutover cycle cannot carry the shape (its markers are then judged
    by the full-shape rules, which reject ``not_provided``).
    """
    output = stage.get("output")
    if not is_compact_stage_output(output):
        return []
    stage_id = _text(stage.get("stage_id"))
    if not compact_stage_status_allowed(data):
        return [f"cognitive_stage_compact_shape_before_cutover:{stage_id}"]
    errors = []

    def bad(field: str) -> None:
        errors.append(f"cognitive_stage_compact_output_invalid:{stage_id}:{field}")

    observations = output.get("observations")
    if not isinstance(observations, list) or len(observations) > 1 or any(
        _summary_problem(item) for item in observations
    ):
        bad("observations")
    evidence = output.get("evidence")
    if (
        not isinstance(evidence, list)
        or len(evidence) > MAX_EVIDENCE_REFS
        or not all(
            isinstance(ref, str) and ref.startswith(EVIDENCE_REF_PREFIXES)
            for ref in evidence
        )
    ):
        bad("evidence")
    marked = output.get(NOT_PROVIDED_KEY)
    if (
        not isinstance(marked, list)
        or not set(NEVER_PROVIDED) <= set(marked)
        or not set(marked) <= NOT_PROVIDED_FIELDS
    ):
        bad(NOT_PROVIDED_KEY)
    if output.get("evidence_status") != NOT_PROVIDED:
        bad("evidence_status")
    if output.get("next_actions") != []:
        bad("next_actions")
    if stage.get("tools_used") != []:
        bad("tools_used")
    if stage.get("status") not in COMPACT_STAGE_STATUSES:
        bad("status")
    return errors


def compact_stage_count(outputs: Iterable[Any]) -> int:
    """How many of these stage outputs carry only compact status."""
    return sum(1 for output in outputs if is_compact_stage_output(output))
