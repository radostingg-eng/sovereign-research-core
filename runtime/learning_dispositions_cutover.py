"""Protocol v2 slice 5: learning dispositions only for rows with an artifact.

docs/PROTOCOL_V2.md. For a full cycle whose effective ``as_of`` is strictly
after ``LEARNING_DISPOSITIONS_SPARSE_EFFECTIVE_AT``:

  * ``learning_stage_dispositions`` needs a row only for a learning stage
    that carries an artifact. A stage without a row is recorded as
    ``no_change``; nothing else about it is derived.
  * the builder marks such a canonical input with the protocol marker
    ``learning_dispositions_shape: "sparse-v1"`` (only when a stage was
    omitted). Validation accepts omitted stages only with that marker, and
    then requires a row citing every artifact the candidate declares, so an
    omitted stage can never hide an artifact.
  * persistence still writes the three ``learning-disposition`` records that
    finalization requires. The record of an omitted stage is the exact
    ``implied_no_change_payload``: a fixed rationale that says no row was
    sent, no evidence (the host cited none, and a blocked learning stage has
    no stage record to cite), no artifact refs, the marker and the cycle's
    ``as_of``, so reconciliation verifies it from the journal alone (instead
    of the evidence checks a sent row gets) and replay stays exact.
  * a row that is sent is validated and persisted exactly as today.

Pre-cutover cycles keep today's rules exactly: every pass re-admits history
that is not finalized yet, so the gate reads the cycle's own ``as_of``, never
the wall clock, and a marker on a pre-cutover cycle is ignored. The module
global is read at call time so a parity run can patch it
(``ops/protocol_v2_parity.py --slice 5``).

No runtime imports besides ``timestamps`` and ``operator_switches``, so the
builder, validation, persistence and the FEEDBACK writers can all use it
without an import cycle.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

from .operator_switches import switch_on
from .timestamps import effective_as_of, parse_iso_timestamp

LEARNING_DISPOSITIONS_SPARSE_EFFECTIVE_AT = "2026-11-03T00:00:00Z"
# The FEEDBACK template keeps asking for all three rows until the operator
# turns this on after one canary run, and even then only after the cutover.
PROTOCOL_V2_SLICE5_TEMPLATE_ENV = "SOVEREIGN_PROTOCOL_V2_SLICE5_TEMPLATE"
LEARNING_DISPOSITIONS_FIELD = "learning_stage_dispositions"
LEARNING_DISPOSITIONS_SHAPE_KEY = "learning_dispositions_shape"
SPARSE_SHAPE = "sparse-v1"
LEARNING_STAGE_IDS = ("learning_audit", "meta_research", "self_improvement")
IMPLIED_NO_CHANGE_RATIONALE = (
    "Implied no_change: no row was sent for this learning stage "
    "(learning_dispositions_shape sparse-v1, protocol v2 slice 5)."
)


def _after_cutover(observed: datetime | None) -> bool:
    cutover = parse_iso_timestamp(LEARNING_DISPOSITIONS_SPARSE_EFFECTIVE_AT)
    return (
        observed is not None and observed.tzinfo is not None
        and cutover is not None and cutover.tzinfo is not None
        and observed > cutover
    )


def as_of_after_cutover(value: Any) -> bool:
    """A timestamp string strictly after the cutover."""
    return _after_cutover(
        parse_iso_timestamp(value) if isinstance(value, str) else None
    )


def sparse_learning_dispositions_allowed(data: Any) -> bool:
    """True when this cycle's effective as_of is strictly after the cutover.

    A missing or unparseable as_of stays on the pre-cutover side.
    """
    return isinstance(data, Mapping) and as_of_after_cutover(
        effective_as_of(data)
    )


def learning_dispositions_template_sparse(
    now: datetime,
    *,
    environ: Mapping[str, str] | None = None,
    profile_root: Path | str | None = None,
) -> bool:
    """True when FEEDBACK should ask only for rows that carry an artifact.

    Needs both the operator switch and a time after the admission cutover,
    so the template never asks a host to omit what admission still wants.
    """
    return switch_on(
        PROTOCOL_V2_SLICE5_TEMPLATE_ENV, environ=environ,
        profile_root=profile_root,
    ) and _after_cutover(now)


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def omitted_learning_stages(rows: Any) -> list[str]:
    """Learning stages with no row (in stage order). A non-list has none."""
    if rows is None:
        rows = []
    if not isinstance(rows, list):
        return []
    present = {
        _text(row.get("stage_id")) for row in rows if isinstance(row, Mapping)
    }
    return [stage for stage in LEARNING_STAGE_IDS if stage not in present]


def uses_sparse_learning_dispositions(data: Any) -> bool:
    """A canonical post-cutover input that carries the sparse-v1 marker."""
    return (
        isinstance(data, Mapping)
        and data.get(LEARNING_DISPOSITIONS_SHAPE_KEY) == SPARSE_SHAPE
        and sparse_learning_dispositions_allowed(data)
    )


def implied_learning_stages(data: Any) -> list[str]:
    """The stages the Mac records as no_change for this canonical input."""
    if not uses_sparse_learning_dispositions(data):
        return []
    return omitted_learning_stages(data.get(LEARNING_DISPOSITIONS_FIELD))


def mark_sparse_learning_dispositions(canonical: dict[str, Any]) -> None:
    """Builder step for a post-cutover full cycle: an absent or null list
    becomes ``[]`` and the marker is set exactly when a stage was omitted.
    Pre-cutover inputs are left untouched."""
    if not sparse_learning_dispositions_allowed(canonical):
        return
    if canonical.get(LEARNING_DISPOSITIONS_FIELD) is None:
        canonical[LEARNING_DISPOSITIONS_FIELD] = []
    rows = canonical[LEARNING_DISPOSITIONS_FIELD]
    if isinstance(rows, list) and omitted_learning_stages(rows):
        canonical[LEARNING_DISPOSITIONS_SHAPE_KEY] = SPARSE_SHAPE
    else:
        canonical.pop(LEARNING_DISPOSITIONS_SHAPE_KEY, None)


def implied_no_change_payload(
    stage_id: str,
    *,
    host_input_schema_version: Any,
    as_of: Any,
) -> dict[str, Any]:
    """The exact persisted payload of an omitted (implied no_change) stage."""
    return {
        "host_input_schema_version": host_input_schema_version,
        "stage_id": stage_id,
        "disposition": "no_change",
        "rationale": IMPLIED_NO_CHANGE_RATIONALE,
        "evidence": [],
        "artifact_refs": [],
        LEARNING_DISPOSITIONS_SHAPE_KEY: SPARSE_SHAPE,
        "as_of": as_of,
    }


def is_implied_payload(payload: Any) -> bool:
    return (
        isinstance(payload, Mapping)
        and LEARNING_DISPOSITIONS_SHAPE_KEY in payload
    )


def implied_payload_errors(stage_id: str, payload: Mapping[str, Any]) -> list[str]:
    """Verify one persisted implied record from the journal alone."""
    expected = implied_no_change_payload(
        stage_id,
        host_input_schema_version=payload.get("host_input_schema_version"),
        as_of=payload.get("as_of"),
    )
    if dict(payload) != expected:
        return [f"learning_disposition_implied_payload_mismatch:{stage_id}"]
    if not as_of_after_cutover(payload.get("as_of")):
        return [f"learning_disposition_implied_before_cutover:{stage_id}"]
    return []
