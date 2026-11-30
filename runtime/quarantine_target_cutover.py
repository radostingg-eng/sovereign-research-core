"""Quarantine handlers that find their row by id (effective-dated).

Incident 2026-10-28 (etfreview3, PR #671): several QUALITY codes name the
row they object to by an id or a JSON pointer, but their quarantine handler
read the first detail segment as a list index, found nothing and dropped
nothing. The row then reached persistence, which either raised (a disposition
for a worker record outside the bound projection: KeyError, the cycle never
finalized) or wrote what admission had only warned on. For a cycle whose
effective ``as_of`` is strictly after ``QUARANTINE_TARGET_EFFECTIVE_AT``
admission drops the row the code names:

  * ``worker_research_disposition_unexpected:<worker_record_id>`` and
    ``worker_research_disposition_duplicate:<worker_record_id>``: every
    ``worker_research_dispositions`` row with that ``worker_record_id``
    (for a duplicate, which copy the host meant cannot be told, and two
    different payloads under one record id would fail persistence);
  * ``worker_research_record_authority_forbidden:<json pointer>``: the worker
    record id at ``/<section>/<row>/<evidence key>/<item>`` in a best-effort
    section (never the decision, account evidence, instructions, host work
    or stage outputs);
  * ``goal_progress_invalid:multiple_progress:<goal_id>``: every progress
    row for that goal; ``goal_close_invalid:multiple_closes:<goal_id>`` and
    ``goal_close_invalid:multiple_updates:<goal_id>``: every close row for
    that goal (a close is terminal, so none is applied and the goal stays
    open; a second close used to raise
    ``goal_close_persistence_state_invalid`` after the receipt);
  * ``opportunity_updates_must_be_a_list`` and
    ``opportunity_updates_require_schema_v3``: the whole
    ``opportunity_updates`` section (the per-row handler their prefix routes
    to has no index to read).

Index-keyed forms of the same codes (``goal_progress_invalid:<i>:...``)
keep their index handler. ``goal_creation_invalid:multiple_creates`` is not
produced after ``self_set_goals.SELF_SET_GOALS_EFFECTIVE_AT``, the same
instant, so it needs no id. ``worker_research_disposition_missing`` names a
row that does not exist and stays warned only.

Read side, every cycle: FEEDBACK ``admission.quarantine_notes`` lists
``quarantine_target_not_found:<code>`` for each receipt quarantine row whose
handler locates a row but found none (action ``warned_only``), so a handler
that cannot find its row is visible instead of silently passing. That note is
derived from the receipt and changes no admission outcome.

Pre-cutover cycles keep today's rules byte for byte: every pass re-admits
history that is not finalized yet, so the gate reads the cycle's own
``as_of``, never the wall clock. The module global is read at call time so
tests can patch it. Module-load imports are ``timestamps`` only.
"""
from __future__ import annotations

from typing import Any, Mapping

from .cutover_activation import revision_active
from .timestamps import effective_as_of, parse_iso_timestamp

QUARANTINE_TARGET_EFFECTIVE_AT = "2026-10-31T00:00:00Z"
TARGET_NOT_FOUND_NOTE = "quarantine_target_not_found"


def quarantine_targets_apply(data: Any) -> bool:
    """True when this cycle's effective as_of is strictly after the cutover.

    A missing, unparseable or naive as_of stays on the pre-cutover side.
    """
    value = effective_as_of(data) if isinstance(data, Mapping) else None
    observed = parse_iso_timestamp(value) if isinstance(value, str) else None
    cutover = parse_iso_timestamp(QUARANTINE_TARGET_EFFECTIVE_AT)
    return (
        observed is not None and observed.tzinfo is not None
        and cutover is not None and cutover.tzinfo is not None
        and observed > cutover
        and revision_active("quarantine_targets", observed,
                            QUARANTINE_TARGET_EFFECTIVE_AT)
    )
