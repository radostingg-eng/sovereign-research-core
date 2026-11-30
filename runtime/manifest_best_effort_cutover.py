"""tool_manifest_report is best-effort (gated revision manifest_best_effort).

Incident 2026-10-28 (cycle-20261028T140116Z-syn16): the run staged an
IBKR instruction, then its candidate was refused because its
``tool_manifest_report`` listed 70 action names of a new connector (Alpaca
Paper Trading) by name only. The semantic builder expands string action
names from the last accepted inventory and refused the whole cycle with
``semantic_tool_manifest_action_unknown`` for each name it did not know.
FEEDBACK tells the host tool calls are best-effort and host-task tells it to
omit the report, so a stray report must not cost a cycle.

For a cycle whose effective ``as_of`` is strictly after
``MANIFEST_BEST_EFFORT_EFFECTIVE_AT`` AND while operator/cutover_activation.json
lists the revision active (docs/CUTOVER_ACTIVATION.md), the semantic builder
never refuses a cycle for its manifest. An unknown action name, a report
that is not an object, a non-list ``connectors``, a report that fails
``validate_tool_manifest_report`` after expansion, or an invalid inventory to
carry when the report is omitted, drops the host's report with the quality
warning ``tool_manifest_dropped:<reason>``. The Mac then carries the last
accepted (finalized, valid) inventory forward, marked stale, exactly as it
does when the host omits the report; with none to carry the cycle has no
report. Reasons: ``action_unknown:<count of unknown names>``,
``not_an_object``, ``connectors_not_list``, ``invalid:<first validation
code without its tool_manifest_ prefix>`` and
``carry_forward_source_invalid``.

Before activation, and after a rollback, today's rules hold byte for byte:
the unknown action still refuses and the other cases keep their current
fallback or refusal. Every pass re-admits history that is not finalized yet,
so the gate reads the cycle's own ``as_of``, never the wall clock. The module
global is read at call time so tests can patch it. No runtime imports
besides ``timestamps`` and ``cutover_activation``.
"""
from __future__ import annotations

from typing import Any, Mapping

from .cutover_activation import revision_active
from .timestamps import effective_as_of, parse_iso_timestamp

MANIFEST_BEST_EFFORT_EFFECTIVE_AT = "2026-10-30T00:00:00Z"
TOOL_MANIFEST_DROPPED = "tool_manifest_dropped"
ACTION_UNKNOWN = "action_unknown"
NOT_AN_OBJECT = "not_an_object"
CONNECTORS_NOT_LIST = "connectors_not_list"
INVALID = "invalid"
CARRY_FORWARD_SOURCE_INVALID = "carry_forward_source_invalid"
_VALIDATION_PREFIX = "tool_manifest_"


def manifest_best_effort_applies(data: Any) -> bool:
    """True when this cycle's effective as_of is strictly after the cutover
    and the revision is active then.

    A missing, unparseable or naive as_of stays on the pre-cutover side.
    """
    value = effective_as_of(data) if isinstance(data, Mapping) else None
    observed = parse_iso_timestamp(value) if isinstance(value, str) else None
    cutover = parse_iso_timestamp(MANIFEST_BEST_EFFORT_EFFECTIVE_AT)
    return (
        observed is not None and observed.tzinfo is not None
        and cutover is not None and cutover.tzinfo is not None
        and observed > cutover
        and revision_active("manifest_best_effort", observed,
                            MANIFEST_BEST_EFFORT_EFFECTIVE_AT)
    )


def manifest_dropped_warning(reason: str) -> str:
    return f"{TOOL_MANIFEST_DROPPED}:{reason}"


def invalid_reason(errors: list[str]) -> str:
    """``invalid:<first validation code>``, without its detail or prefix."""
    code = str(errors[0]).split(":", 1)[0] if errors else "unknown"
    return f"{INVALID}:{code.removeprefix(_VALIDATION_PREFIX)}"
