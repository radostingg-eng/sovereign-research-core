"""What the host has already recommended and nobody has resolved.

Three cycles in thirty minutes each recommended trimming the same position,
at three slightly different prices. Every one is still open. Nothing marked the
earlier ones superseded, because nothing knew they existed: the host reads
FEEDBACK.json at the start of each run and FEEDBACK.json said nothing about
what it had already proposed.

Left alone this produces twenty-four unresolved recommendations a day for one
trade, and an operator cannot tell which is current. Worse, it is the exact
shape of a system that looks busy while deciding nothing: each cycle is
individually reasonable and the sequence is noise.

The fix is not to suppress duplicates. A repriced recommendation an hour
later may be entirely correct, and silently dropping it would hide a real
change of mind. The fix is that the host must SEE its open recommendations
and say what it means to do about each: supersede it, reaffirm it, or
withdraw it. That is a judgement, so it belongs to the host; surfacing the
facts it needs to make it belongs here.

Nothing here decides anything. It reads the journal and reports.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from .decision_cards import (
    _CARD_TERMINAL_STATES, aggregate_instruction_state,
    instruction_states_by_cycle,
)
from .lifecycle import (
    RESOLVED_STATES, apply_from_state, event_from_mapping,
)



def _payload(record: Mapping[str, Any]) -> Mapping[str, Any]:
    payload = record.get("payload")
    return payload if isinstance(payload, Mapping) else {}


def _instruction_id(metadata: Mapping[str, Any]) -> str:
    return str(metadata.get("ibkr_instruction_id") or "").strip()


def _instructions_ended(
    instruction_ids: Sequence[Any],
    states: Sequence[Mapping[str, Any]],
    latest_events: Mapping[str, str],
) -> bool:
    """Every instruction a recommendation created has ended (L46): a card
    end state for each of its epochs, or a latest lifecycle event naming it
    that resolves it. A recommendation with no instruction never ends here."""
    states_by_id: dict[str, list[str]] = {}
    for item in states:
        states_by_id.setdefault(
            str(item.get("instruction_id") or "").strip(), []).append(
                str(item.get("state")))
    ids = {str(value).strip() for value in instruction_ids if value} | set(
        states_by_id)
    ids.discard("")
    return bool(ids) and all(
        latest_events.get(instruction_id) in RESOLVED_STATES
        or (bool(states_by_id.get(instruction_id)) and all(
            state in _CARD_TERMINAL_STATES
            for state in states_by_id[instruction_id]))
        for instruction_id in ids
    )


def open_recommendations(
    records: Sequence[Mapping[str, Any]],
    *,
    instruction_states: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    """Recommendations with no later record resolving or superseding them.

    Superseding is recognised by a later recommendation naming an earlier
    cycle_id in ``supersedes``. Without that the host cannot express "this
    replaces the one I made an hour ago", and every cycle accumulates.

    ``instruction_states`` (decision_cards.instruction_states_by_cycle) gives
    the decision cards' state of each instruction a cycle created. Desk
    validation round 3, L21: a recommendation with such states carries
    ``instruction_state`` and is ``staged_in_ibkr`` only while every one of
    them is staged (a transmitted, gone or ended instruction is not a saved
    one the operator can still transmit). One still open with an
    instruction already recorded as deleted by the host carries that
    state's ``recorded`` sentence under ``recorded``.

    Desk validation round 8, L46: a recommendation whose instructions have
    all ended is resolved, whatever its lifecycle chain says. Each of its
    instruction ids (staged ones and those ``instruction_states`` names)
    ends either in a card end state (filled, deleted, expired, rejected,
    order_ended_unfilled) or with its latest lifecycle event for this
    recommendation naming it in ``metadata.ibkr_instruction_id`` and
    resolving it, whatever that event's ``from_state``. The operator-answer
    row the decision cards hint gave once said ``from_state`` unknown, which
    the chain replay below never applies to a created instruction.
    """
    recommendations: dict[str, dict[str, Any]] = {}
    superseded: set[str] = set()
    lifecycle_events: dict[str, list[Any]] = {}
    instruction_events: dict[str, dict[str, str]] = {}
    reconciled: dict[str, str] = {}

    for record in records:
        payload = _payload(record)
        if record.get("record_type") == "cycle_receipt":
            if str(payload.get("decision_status")) != "recommended":
                continue
            cycle_id = str(payload.get("cycle_id", ""))
            if not cycle_id:
                continue
            # A staged instruction is a different obligation from a bare
            # recommendation: it exists in IBKR, the operator can see it, and
            # it can still be transmitted days later on a thesis that has
            # since broken. The host can DELETE those, so it needs to know
            # which ones are sitting there.
            staged = payload.get("instruction_staged")
            receipt_instruction_id = payload.get("ibkr_instruction_id")
            recommendations[cycle_id] = {
                "cycle_id": cycle_id,
                "at": payload.get("completed_at") or record.get("at"),
                "instruction": payload.get("instruction"),
                "staged_in_ibkr": bool(staged),
                "ibkr_instruction_id": receipt_instruction_id,
                # A two-leg roll stages TWO distinct instructions (BUY to
                # close, SELL to open) under one recommendation. The
                # singular ibkr_instruction_id above keeps its existing
                # "most recent" semantics (a correction/retry replacing one
                # id); this list instead ACCUMULATES every distinct id this
                # recommendation has actually staged, so a second leg is
                # never silently dropped from the board.
                "ibkr_instruction_ids": (
                    [receipt_instruction_id] if receipt_instruction_id
                    else []
                ),
            }
            for earlier in payload.get("supersedes") or ():
                superseded.add(str(earlier))
        elif record.get("record_type") == "order_instruction_event":
            recommendation_id = str(payload.get("cycle_id", ""))
            recommendation = recommendations.get(recommendation_id)
            if recommendation is None:
                continue
            operation = str(payload.get("operation", ""))
            if operation == "create" and payload.get("verified_present") is True:
                instruction_id = payload.get("instruction_id")
                recommendation["staged_in_ibkr"] = True
                recommendation["ibkr_instruction_id"] = instruction_id
                recommendation["instruction"] = payload.get("instruction")
                ids = recommendation["ibkr_instruction_ids"]
                if instruction_id and instruction_id not in ids:
                    ids.append(instruction_id)
            elif operation == "delete" and payload.get("verified_absent") is True:
                recommendation["staged_in_ibkr"] = False
        elif record.get("record_type") == "lifecycle_event":
            recommendation_id = str(payload.get("recommendation_id", ""))
            try:
                event = event_from_mapping(
                    payload, caused_by=tuple(record.get("caused_by") or ()))
            except ValueError:
                continue
            lifecycle_events.setdefault(recommendation_id, []).append(event)
            instruction_id = _instruction_id(event.metadata)
            if instruction_id:
                instruction_events.setdefault(
                    recommendation_id, {})[instruction_id] = event.to_state
        elif record.get("record_type") == "instruction_reconciliation":
            recommendation_id = str(payload.get("recommendation_id", ""))
            status = str(payload.get("status", ""))
            if recommendation_id and status:
                reconciled[recommendation_id] = status

    resolved: set[str] = set()
    for recommendation_id, events in lifecycle_events.items():
        if recommendation_id not in recommendations:
            continue
        try:
            final_state = apply_from_state("recommended", events)
        except ValueError:
            continue
        if final_state in RESOLVED_STATES:
            resolved.add(recommendation_id)
    resolved.update(
        recommendation_id
        for recommendation_id, status in reconciled.items()
        if status in {
            "accepted_unchanged",
            "accepted_modified",
            "rejected",
            "deleted_saved_only",
        }
    )
    resolved.update(
        cycle_id for cycle_id in recommendations
        if _instructions_ended(
            recommendations[cycle_id]["ibkr_instruction_ids"],
            (instruction_states or {}).get(cycle_id) or (),
            instruction_events.get(cycle_id) or {},
        )
    )

    rows = [row for cycle_id, row in recommendations.items()
            if cycle_id not in superseded and cycle_id not in resolved]
    for row in rows:
        items = (instruction_states or {}).get(row["cycle_id"]) or ()
        states = [str(item.get("state")) for item in items]
        if states:
            row["instruction_state"] = aggregate_instruction_state(states)
            row["staged_in_ibkr"] = set(states) == {"staged"}
        recorded = [f"{item.get('instruction_id')}: {item['recorded']}"
                    for item in items if item.get("recorded")]
        if recorded:
            row["recorded"] = recorded
    return rows


def summarise(
    records: Sequence[Mapping[str, Any]],
    *,
    instruction_states: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    provenance: Any = None,
) -> dict[str, Any]:
    """The block the host reads at the start of its next cycle. Without
    ``instruction_states`` the decision cards' states are derived here,
    with ``provenance`` (the cards' ``CandidateArchives``) so an
    instruction an archived run's proven delete ended reads deleted, as on
    its card."""
    if instruction_states is None:
        instruction_states = instruction_states_by_cycle(
            records, provenance=provenance)
    rows = open_recommendations(
        records, instruction_states=instruction_states)
    return {
        "count": len(rows),
        "open": rows,
        "what_this_means": (
            "These recommendations are still open: nothing records them as "
            "executed, rejected, expired or superseded, and not every "
            "instruction they created has ended. Before proposing "
            "another, say what happens to each one. Add \"supersedes\": "
            "[\"<cycle_id>\", ...] to your decision when a new recommendation "
            "replaces an earlier one. Reaffirming an unchanged recommendation "
            "is fine; producing a fourth without mentioning the first three "
            "is not, because an operator cannot then tell which is current. "
            "Any marked staged_in_ibkr exist as saved order instructions "
            "the operator can transmit: if one should no longer stand, "
            "DELETE the instruction rather than leaving it resting, and say "
            "you did. instruction_state is the decision card's state of the "
            "instructions a recommendation created (transmitted: a working "
            "order; absent_from_listing: gone from the saved list, "
            "unconfirmed; order_ended_unfilled: the order ended without a "
            "fill); only staged ones are staged_in_ibkr."
        ) if rows else (
            "No open recommendations. A new one starts a fresh obligation."
        ),
    }
