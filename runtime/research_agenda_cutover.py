"""Protocol v2 slice 2: research_agenda and allocation_plan become optional.

docs/PROTOCOL_V2.md. For a cycle whose effective ``as_of`` is strictly after
``RESEARCH_AGENDA_OPTIONAL_EFFECTIVE_AT``:

  * ``research_agenda`` (with its ``allocation_plan``, ``allocation_variance``
    and per-candidate ``allocation_factors``) may be omitted: absent means no
    warning, no refusal and no agenda or allocation content in the
    ``research_director`` stage. The stage itself stays required; its output
    is the host's compact stage output without agenda references.
  * an agenda that is present keeps today's checks, except that a missing
    ``allocation_plan`` is no longer a finding (and per-candidate allocation
    factors are then optional);
  * ``research[].specialist_stage_id`` is optional. A row may bind to nothing,
    to the ``decision`` stage, to a selected agenda candidate, or (without an
    agenda) to a ``stage_outputs`` key the host authored for that pass, which
    then becomes the specialist stage.

Pre-cutover cycles keep today's rules exactly: every pass re-admits history
that is not finalized yet, so the gate reads the cycle's own ``as_of``, never
the wall clock. The module global is read at call time so a parity run can
patch it (``ops/protocol_v2_parity.py --slice 2``).

This module has no runtime imports besides ``timestamps`` so validators that
the allocation module itself imports (Market Scout, the opportunity ledger)
can use it without an import cycle.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Collection, Iterable, Mapping

from .operator_switches import switch_on
from .timestamps import effective_as_of, parse_iso_timestamp

RESEARCH_AGENDA_OPTIONAL_EFFECTIVE_AT = "2026-10-30T00:00:00Z"
# The FEEDBACK template keeps asking for the agenda until the operator turns
# this on after one canary run, and even then only after the cutover.
PROTOCOL_V2_SLICE2_TEMPLATE_ENV = "SOVEREIGN_PROTOCOL_V2_SLICE2_TEMPLATE"
# Stages a post-cutover research row may bind to besides a specialist.
RESEARCH_BINDING_ANCHOR_STAGES = frozenset({"decision", "host_work"})


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _after_cutover(observed: datetime | None) -> bool:
    cutover = parse_iso_timestamp(RESEARCH_AGENDA_OPTIONAL_EFFECTIVE_AT)
    return (
        observed is not None and observed.tzinfo is not None
        and cutover is not None and cutover.tzinfo is not None
        and observed > cutover
    )


def research_agenda_optional(data: Any) -> bool:
    """True when this cycle's effective as_of is strictly after the cutover.

    A missing or unparseable as_of stays on the pre-cutover side.
    """
    value = effective_as_of(data) if isinstance(data, Mapping) else None
    return _after_cutover(
        parse_iso_timestamp(value) if isinstance(value, str) else None
    )


def research_agenda_template_retired(
    now: datetime,
    *,
    environ: Mapping[str, str] | None = None,
    profile_root: Path | str | None = None,
) -> bool:
    """True when FEEDBACK should stop asking for research_agenda.

    Needs both the operator switch and a time after the admission cutover,
    so the template never asks a host to omit what admission still wants.
    """
    return switch_on(
        PROTOCOL_V2_SLICE2_TEMPLATE_ENV, environ=environ, profile_root=profile_root,
    ) and _after_cutover(now)


def research_agenda_absent(source: Mapping[str, Any]) -> bool:
    """A semantic source that may omit the agenda and does.

    ``unchanged_from_prior: ["research_agenda"]`` still carries the last
    finalized agenda, which is then present and validated as before.
    """
    if not research_agenda_optional(source):
        return False
    # The template's empty placeholder counts as absent, like slice 1's.
    if source.get("research_agenda") not in (None, {}):
        return False
    declared = source.get("unchanged_from_prior")
    return not (
        isinstance(declared, list) and "research_agenda" in declared
    )


def research_bound_specialists(
    research: Any,
    stage_outputs: Any,
    *,
    core_stage_ids: Collection[str],
) -> list[str]:
    """Specialist stages selected by research binding instead of an agenda.

    A non-core ``stage_outputs`` key becomes a specialist stage only when a
    research row binds to it and the host wrote an object for it, so the Mac
    never emits a stage the host did not author. First-binding order.
    """
    if not isinstance(research, list) or not isinstance(stage_outputs, Mapping):
        return []
    selected: list[str] = []
    for row in research:
        if not isinstance(row, Mapping):
            continue
        stage_id = _text(row.get("specialist_stage_id"))
        if (
            stage_id
            and stage_id not in core_stage_ids
            and stage_id not in selected
            and isinstance(stage_outputs.get(stage_id), Mapping)
        ):
            selected.append(stage_id)
    return selected


def distinct_research_questions(rows: Iterable[Any]) -> int:
    """Specialist investigations of a cycle without an agenda: the number of
    distinct research questions it actually asked (case and spacing folded).
    """
    questions = {
        " ".join(_text(row.get("question")).casefold().split())
        for row in rows
        if isinstance(row, Mapping)
    }
    questions.discard("")
    return len(questions)
