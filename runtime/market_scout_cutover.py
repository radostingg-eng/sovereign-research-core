"""Protocol v2 slice 4: market_scout_report becomes optional.

docs/PROTOCOL_V2.md. For a full cycle whose effective ``as_of`` is strictly
after ``MARKET_SCOUT_OPTIONAL_EFFECTIVE_AT``:

  * ``market_scout_report`` may be omitted (absent, ``null`` or the
    template's ``{}``): no refusal, no warning and no report anywhere. The
    ``market_scout`` stage itself stays a required core stage built from the
    host's own stage output (or compact ``stage_status`` row); its output just
    carries no ``market_scout_report`` key. So the cycle has no scout tool
    calls, tool artifacts or provenance rows, no scout candidates for the
    registry and no scout budget. Nothing is derived in the report's place.
  * a report that is present is validated and persisted exactly as today.
  * ``unchanged_from_prior: ["market_scout_report"]`` still carries the last
    finalized report, which is then present and checked as before.

Pre-cutover cycles keep today's rules exactly: every pass re-admits history
that is not finalized yet, so the gate reads the cycle's own ``as_of``, never
the wall clock. The module global is read at call time so a parity run can
patch it (``ops/protocol_v2_parity.py --slice 4``).

No runtime imports besides ``timestamps`` and ``operator_switches``, so the
builder, Market Scout, the research allocation and the FEEDBACK writers can
all use it without an import cycle.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

from .operator_switches import switch_on
from .timestamps import effective_as_of, parse_iso_timestamp

MARKET_SCOUT_OPTIONAL_EFFECTIVE_AT = "2026-11-01T00:00:00Z"
# The FEEDBACK template keeps asking for the report until the operator turns
# this on after one canary run, and even then only after the cutover.
PROTOCOL_V2_SLICE4_TEMPLATE_ENV = "SOVEREIGN_PROTOCOL_V2_SLICE4_TEMPLATE"
MARKET_SCOUT_REPORT_FIELD = "market_scout_report"
MARKET_SCOUT_STAGE = "market_scout"


def _after_cutover(observed: datetime | None) -> bool:
    cutover = parse_iso_timestamp(MARKET_SCOUT_OPTIONAL_EFFECTIVE_AT)
    return (
        observed is not None and observed.tzinfo is not None
        and cutover is not None and cutover.tzinfo is not None
        and observed > cutover
    )


def market_scout_optional(data: Any) -> bool:
    """True when this cycle's effective as_of is strictly after the cutover.

    A missing or unparseable as_of stays on the pre-cutover side.
    """
    value = effective_as_of(data) if isinstance(data, Mapping) else None
    return _after_cutover(
        parse_iso_timestamp(value) if isinstance(value, str) else None
    )


def market_scout_template_retired(
    now: datetime,
    *,
    environ: Mapping[str, str] | None = None,
    profile_root: Path | str | None = None,
) -> bool:
    """True when FEEDBACK should stop asking for market_scout_report.

    Needs both the operator switch and a time after the admission cutover,
    so the template never asks a host to omit what admission still wants.
    """
    return switch_on(
        PROTOCOL_V2_SLICE4_TEMPLATE_ENV, environ=environ, profile_root=profile_root,
    ) and _after_cutover(now)


def market_scout_report_absent(source: Any) -> bool:
    """A semantic source that may omit the report and does.

    The template's empty placeholder counts as absent. A carry-forward
    declaration keeps the report present (the builder restores it).
    """
    if not isinstance(source, Mapping) or not market_scout_optional(source):
        return False
    if source.get(MARKET_SCOUT_REPORT_FIELD) not in (None, {}):
        return False
    declared = source.get("unchanged_from_prior")
    return not (
        isinstance(declared, list) and MARKET_SCOUT_REPORT_FIELD in declared
    )


def market_scout_report_omitted(data: Any) -> bool:
    """A canonical post-cutover cycle whose market_scout stage output has no
    report (the key is absent or null). Pre-cutover cycles never qualify:
    there a missing report is still reported as today."""
    if not isinstance(data, Mapping) or not market_scout_optional(data):
        return False
    stages = data.get("cognitive_stages")
    stage = next((
        row for row in (stages if isinstance(stages, list) else ())
        if isinstance(row, Mapping)
        and row.get("stage_id") == MARKET_SCOUT_STAGE
    ), None)
    output = stage.get("output") if isinstance(stage, Mapping) else None
    return (
        isinstance(output, Mapping)
        and output.get(MARKET_SCOUT_REPORT_FIELD) is None
    )
