"""N10 anti-gaming: a missed deadline is scored missed, never invalidated.

docs/maturity/RECONCILIATION_20261026.md N10 and CP31. The only closed goal
(goal-20260918-live-goal-lifecycle) was closed by the host with
``closure_basis: "invalidated"`` two weeks after its deadline passed, and the
Mac recorded ``terminal_status: "invalidated"`` because it took the host's
basis at face value. A target that was not reached by its deadline is a miss,
not an invalid goal. For a cycle whose effective ``as_of`` is strictly after
``MISS_SCORING_EFFECTIVE_AT``:

  * Goals (``governance.goal_close_terminal_status``): a close that declares
    ``invalidated`` at or after the goal's own deadline is recorded with
    ``terminal_status: "missed"``. The record keeps the host's declared basis
    and reason and adds ``invalidation_declined``; admission warns
    ``goal_invalidation_after_deadline`` and the cycle still runs. An
    invalidation observed strictly before the deadline is still honoured: a
    goal's own falsifier is the deadline passing short of target, so only a
    pre-deadline invalidation can rest on something else.
  * Forecasts (``forecast_outcomes``): a host-measured outcome whose
    Mac-resolved value is adverse (``resolved_outcome`` 0) is scored as a
    miss (``invalidated: false``) even when it carries
    ``invalidation_reason``. The outcome is captured at or after
    ``target_at``, so its invalidation is never observed before the target;
    the reason stays on the record next to ``invalidation_declined`` and
    admission warns ``forecast_adverse_invalidation_declined``. Invalidating
    a measured hit is unchanged: it hides no miss.

Pre-cutover cycles keep today's rules byte for byte: every pass re-admits
history that is not finalized yet, so the gate reads the cycle's own
``as_of``, never the wall clock. Historical records are never rewritten;
``governance.scored_goal_status`` gives a read-side view of them. The module
global is read at call time so tests can patch it.
"""
from __future__ import annotations

from typing import Any

from .cutover_activation import revision_active
from .timestamps import parse_iso_timestamp

MISS_SCORING_EFFECTIVE_AT = "2026-10-30T00:00:00Z"
GOAL_INVALIDATION_AFTER_DEADLINE = "invalidation_after_deadline"
FORECAST_ADVERSE_OUTCOME_IS_A_MISS = "adverse_outcome_is_a_miss"


def miss_scoring_applies(cycle_as_of: Any) -> bool:
    """True when the cycle's as_of is strictly after the cutover.

    A missing, unparseable or naive as_of stays on the pre-cutover side.
    """
    observed = parse_iso_timestamp(cycle_as_of)
    cutover = parse_iso_timestamp(MISS_SCORING_EFFECTIVE_AT)
    return (
        observed is not None and observed.tzinfo is not None
        and cutover is not None and cutover.tzinfo is not None
        and observed > cutover
        and revision_active("miss_scoring", observed, MISS_SCORING_EFFECTIVE_AT)
    )
