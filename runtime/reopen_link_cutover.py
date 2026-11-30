"""Linked reconsideration (P1-5): ``reopens_event_id`` on a changed trigger.

docs/maturity/RECONCILIATION_20261026.md P1-5. Before this cutover the ledger
accepted ``reopens_event_id`` only on a rejected or invalidated -> new
reopen; on any other row it dropped the whole opportunity update. So a host
reworking a parked item because its trigger fired had no way to link the new
event to the earlier one. For a cycle whose effective ``as_of`` is strictly
after ``REOPEN_LINK_EFFECTIVE_AT``:

  * any opportunity update may carry ``reopens_event_id``. It names an
    earlier journal opportunity event by record id
    (``opportunity-event:<event_id>``, the id NEXT_RUN and the FEEDBACK
    template show) or by bare event id, and is persisted as the record id;
  * on an existing opportunity it must name one of that opportunity's own
    earlier events; a new opportunity may name any earlier event;
  * an id that does not match is a QUALITY warning
    (``opportunity_reopen_link_unknown``): admission drops only that field
    and the update and the cycle still go through;
  * rejected or invalidated -> new still requires the opportunity's latest
    event (``opportunity_reopen_invalid`` otherwise), now also by bare id.

NEXT_RUN ``fired_triggers`` rows and the FEEDBACK template legend
(``reopens_event_ids``, every opportunity) show the id only once the
generation time is past the same cutover, so the host is never asked for a
link that admission would still drop the whole update for. Parked
``do_not_revisit`` rows do not carry it: NEXT_RUN runs close to its byte
budget, and a parked item is reworked only once its trigger fires or new
evidence arrives.

Pre-cutover cycles keep today's rules byte for byte: every pass re-admits
history that is not finalized yet, so the gate reads the cycle's own
``as_of``, never the wall clock. The module global is read at call time so
tests can patch it. No runtime imports besides ``timestamps``.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Mapping, Sequence

from .cutover_activation import revision_active
from .timestamps import effective_as_of, parse_iso_timestamp

REOPEN_LINK_EFFECTIVE_AT = "2026-10-30T00:00:00Z"
REOPEN_LINK_FIELD = "reopens_event_id"
RECORD_PREFIX = "opportunity-event:"


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _after_cutover(observed: datetime | None) -> bool:
    cutover = parse_iso_timestamp(REOPEN_LINK_EFFECTIVE_AT)
    return (
        observed is not None and observed.tzinfo is not None
        and cutover is not None and cutover.tzinfo is not None
        and observed > cutover
        and revision_active("reopen_links", observed, REOPEN_LINK_EFFECTIVE_AT)
    )


def reopen_links_apply(data: Any) -> bool:
    """True when this cycle's effective as_of is strictly after the cutover.

    A missing or unparseable as_of stays on the pre-cutover side.
    """
    value = effective_as_of(data) if isinstance(data, Mapping) else None
    return _after_cutover(
        parse_iso_timestamp(value) if isinstance(value, str) else None
    )


def reopen_links_published(now: datetime) -> bool:
    """True when NEXT_RUN and the FEEDBACK template may show link ids."""
    return _after_cutover(now)


def canonical_reopen_link(value: Any) -> str | None:
    """The record id form of a host-written link, or None when blank.

    Event ids cannot contain ``:``, so the prefix is unambiguous.
    """
    text = _text(value)
    if not text:
        return None
    return text if text.startswith(RECORD_PREFIX) else RECORD_PREFIX + text


def earlier_opportunity_events(
    records: Sequence[Mapping[str, Any]],
    *,
    exclude_cycle_id: str,
) -> dict[str, str]:
    """record id -> opportunity id for the journal's opportunity events of
    every other cycle (the events a link may name)."""
    earlier: dict[str, str] = {}
    for record in records:
        payload = record.get("payload")
        record_id = _text(record.get("record_id"))
        if (
            record_id
            and record.get("record_type") == "opportunity_event"
            and isinstance(payload, Mapping)
            and _text(payload.get("cycle_id")) != exclude_cycle_id
        ):
            earlier[record_id] = _text(payload.get("opportunity_id"))
    return earlier


def drop_reopen_link(data: Mapping[str, Any], parts: list[str]) -> str | None:
    """Quarantine ``opportunity_reopen_link_unknown:<index>:...``: drop only
    that row's ``reopens_event_id`` so the update itself is kept."""
    rows = data.get("opportunity_updates")
    try:
        index = int(parts[1])
    except (IndexError, ValueError):
        return None
    if not isinstance(rows, list) or not 0 <= index < len(rows):
        return None
    row = rows[index]
    if not isinstance(row, dict) or REOPEN_LINK_FIELD not in row:
        return None
    del row[REOPEN_LINK_FIELD]
    return f"opportunity_updates[{index}].{REOPEN_LINK_FIELD}"
