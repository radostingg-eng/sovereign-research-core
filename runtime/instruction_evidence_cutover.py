"""Admission fixes for staged-instruction evidence (effective-dated).

Desk validation round 2 (2026-10-27) found three cases where a host that
follows the written rules exactly staged a real IBKR instruction and the Mac
then refused the whole cycle, losing the evidence of that instruction. For a
cycle whose effective ``as_of`` is strictly after
``INSTRUCTION_EVIDENCE_CUTOVER_AT``:

  * L7, zero-cost roll: a ``ROLL`` decision instruction may carry
    ``limit_price`` 0 (OPERATOR_PREFERENCES "net credit or at zero", ROLL
    FORMAT, rollCheck) when it is one BUY and one SELL leg that do not net
    a debit and the verified create of ``decision.ibkr_instruction_id`` is
    a BUY combo at limit 0 (the shape ``roll_credit_limit_price`` checks
    for a credit). Any other limit instruction still needs a positive
    limit, and a negative ROLL limit keeps its own rules.
  * L12, follow-up vocabulary: an ``instruction_lifecycle_updates`` row whose
    lifecycle words are invalid (``instruction_lifecycle_update_invalid``)
    never refuses the cycle by itself. A ``from_state`` or ``to_state`` in
    the decision card's own vocabulary is mapped to the lifecycle word
    (staged -> instruction_created, transmitted -> submitted, filled ->
    executed) and an absent ``from_state`` becomes ``unknown``; the row is
    kept only when the mapped transition is legal, and the strict
    ``to_state`` evidence checks then run on it, so a real submission or
    execution is recorded or refused, never silently dropped. A row with
    nothing to map, or still illegal, is dropped. A no-change row (its ``from_state`` and
    ``to_state`` name the same state once card words are mapped, such as
    staged to staged for an instruction that is still saved) is dropped
    whatever its evidence. Evidence keyed by the strict-core producer that
    read it (``{"account_orders": {...}, "account_trades": {...}}``,
    qxvypremium2) becomes the list of ``{tool, result}`` rows B8 asks for.
    Each is an admission warning with one quarantine action per error,
    decided in one pass (so the recovery replay, which applies each
    recorded error once, rebuilds the same rows). For every other row the
    evidence checks on ``to_state`` (orders, trades, delete or operator
    confirmation, fresh connector state) still refuse.
    From ``instruction_binding_cutover`` (2026-10-31, L23) the card word
    ``absent_from_listing`` maps to ``unknown`` as well (``card_state_words``);
    a cycle between the two cutovers keeps dropping it.
  * L13, expiry recreate: a create bound to a valid ``recreate`` row of
    ``instruction_expiry_decisions`` (Part B B8) is not
    ``instruction_created_without_recommendation`` in a cycle whose decision
    is not ``recommended``, when the create request has the original's
    contract, side, quantity and order type (instruction_expiry also binds
    the original to an earlier accepted read only under strict rules).

Pre-cutover cycles keep today's rules byte for byte: every pass re-admits
history that is not finalized yet, so the gate reads the cycle's own
``as_of``, never the wall clock. The module global is read at call time so
tests can patch it. Module-load imports are ``timestamps``, ``lifecycle``
and ``instruction_run_leniency`` (none imports back); the expiry validator
is imported lazily.
"""
from __future__ import annotations

from datetime import datetime
import math
from typing import Any, Mapping, Sequence

from .instruction_run_leniency import (
    _is_combo,
    _leg_side,
    _legs_net_credit,
    _number,
    verified_instruction_creates,
)
from .instruction_binding_cutover import (
    LISTING_STATE_WORDS,
    instruction_binding_applies,
)
from .lifecycle import validate_event_mapping
from .cutover_activation import revision_active
from .timestamps import effective_as_of, parse_iso_timestamp

INSTRUCTION_EVIDENCE_CUTOVER_AT = "2026-10-30T00:00:00Z"
LIFECYCLE_UPDATE_INVALID_CODE = "instruction_lifecycle_update_invalid"
LIFECYCLE_EVIDENCE_REQUIRED_CODE = "instruction_lifecycle_evidence_required"
# Producer (or plain) keys of a mapping-shaped evidence object to the tool
# name validate_input's to_state checks read.
EVIDENCE_KEY_TOOLS = {
    "account_orders": "get account orders",
    "account_trades": "get account trades",
    "saved_instructions": "get order instructions",
    "operator_confirmation": "operator confirmation",
}
# run_host_cycle.validate_input's per-row lifecycle codes; each names the
# row index right after the code.
LIFECYCLE_ROW_CODES = frozenset({
    LIFECYCLE_UPDATE_INVALID_CODE,
    LIFECYCLE_EVIDENCE_REQUIRED_CODE,
    "instruction_lifecycle_evidence_invalid",
    "instruction_submission_requires_account_orders",
    "instruction_execution_requires_account_trades",
    "instruction_deletion_requires_explicit_evidence",
    "instruction_deletion_conflicts_with_fresh_connector_state",
})
# Decision-card instruction words (decision_cards._evidence_outcome) to the
# lifecycle state they stand for, in from_state or to_state.
CARD_STATE_WORDS = {
    "staged": "instruction_created",
    "transmitted": "submitted",
    "filled": "executed",
}


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _after_cutover(observed: datetime | None) -> bool:
    cutover = parse_iso_timestamp(INSTRUCTION_EVIDENCE_CUTOVER_AT)
    return (
        observed is not None and observed.tzinfo is not None
        and cutover is not None and cutover.tzinfo is not None
        and observed > cutover
        and revision_active("instruction_evidence", observed,
                            INSTRUCTION_EVIDENCE_CUTOVER_AT)
    )


def instruction_evidence_cutover_applies(data: Any) -> bool:
    """True when this cycle's effective as_of is strictly after the cutover.

    A missing or unparseable as_of stays on the pre-cutover side.
    """
    value = effective_as_of(data) if isinstance(data, Mapping) else None
    return _after_cutover(
        parse_iso_timestamp(value) if isinstance(value, str) else None
    )


def zero_limit_allowed(instruction: Any, data: Any) -> bool:
    """L7: a post-cutover ROLL may be staged at a net limit of zero.

    Mirrors ``roll_credit_limit_price``: one BUY and one SELL leg that do
    not net a debit when their prices are readable, and the verified
    create of ``decision.ibkr_instruction_id`` is a BUY combo whose request
    limit is 0. A self-declared ROLL without that evidence stays refused.
    """
    if (
        not isinstance(instruction, Mapping)
        or _text(instruction.get("action")).upper() != "ROLL"
        or not isinstance(data, Mapping)
        or not instruction_evidence_cutover_applies(data)
    ):
        return False
    legs = instruction.get("legs")
    if not isinstance(legs, list) or len(legs) != 2 or not all(
        isinstance(leg, Mapping) for leg in legs
    ):
        return False
    if sorted(_leg_side(leg) for leg in legs) != ["BUY", "SELL"]:
        return False
    credit = _legs_net_credit(legs)
    if credit is not None and credit < 0:
        return False
    decision = data.get("decision")
    instruction_id = _text(str(
        decision.get("ibkr_instruction_id") or "")) if isinstance(
            decision, Mapping) else ""
    create = verified_instruction_creates(data).get(instruction_id)
    request = create.get("request") if isinstance(create, Mapping) else None
    if not isinstance(request, Mapping):
        return False
    requested = _number(request.get("limit_price"))
    return (
        _is_combo(request.get("contract_id_ex"))
        and _text(request.get("side")).upper() == "BUY"
        and requested is not None
        and math.isclose(requested, 0.0, rel_tol=0.0, abs_tol=1e-9)
    )


def card_state_words(data: Any = None) -> Mapping[str, str]:
    """CARD_STATE_WORDS, plus absent_from_listing -> unknown for a cycle
    after instruction_binding_cutover (L23); ``data`` is the cycle."""
    if data is not None and instruction_binding_applies(data):
        return {**CARD_STATE_WORDS, **LISTING_STATE_WORDS}
    return CARD_STATE_WORDS


def lifecycle_word(value: Any, data: Any = None) -> str:
    """The lifecycle word a from_state or to_state stands for."""
    text = _text(value).lower()
    return card_state_words(data).get(text, text)


def _lifecycle_row(data: Any, parts: Sequence[str]) -> Any:
    rows = data.get("instruction_lifecycle_updates") if isinstance(data, Mapping) else None
    try:
        index = int(parts[1])
    except (IndexError, TypeError, ValueError):
        return None
    if not isinstance(rows, list) or not 0 <= index < len(rows):
        return None
    return rows[index]


def no_change_lifecycle_row(row: Any, data: Any = None) -> bool:
    """A row whose from_state and to_state are the same state once card
    words are mapped: it records nothing, so it is never worth a refusal.
    ``data`` (the cycle) selects the card-word table."""
    if not isinstance(row, Mapping):
        return False
    before = lifecycle_word(row.get("from_state"), data)
    return bool(before) and before == lifecycle_word(row.get("to_state"), data)


def listed_evidence(evidence: Any) -> list[dict[str, Any]] | None:
    """A non-empty mapping whose every key names a known producer, as the
    ``[{"tool", "result"}]`` list; ``None`` for any other shape."""
    if not isinstance(evidence, Mapping) or not evidence:
        return None
    tools = [EVIDENCE_KEY_TOOLS.get(_text(key).lower()) for key in evidence]
    if not all(tools):
        return None
    return [
        {"tool": tool, "result": value}
        for tool, value in zip(tools, evidence.values())
    ]


def lenient_lifecycle_error(error: str, data: Any) -> bool:
    """L12: after the cutover a lifecycle vocabulary error is a warning, so
    is producer-keyed evidence, and so is any per-row lifecycle code of a
    no-change row."""
    parts = error.split(":")
    if parts[0] not in LIFECYCLE_ROW_CODES:
        return False
    if not instruction_evidence_cutover_applies(data):
        return False
    row = _lifecycle_row(data, parts)
    return (
        parts[0] == LIFECYCLE_UPDATE_INVALID_CODE
        or no_change_lifecycle_row(row, data)
        or (
            parts[0] == LIFECYCLE_EVIDENCE_REQUIRED_CODE
            and isinstance(row, Mapping)
            and listed_evidence(row.get("evidence")) is not None
        )
    )


def repair_lifecycle_evidence(data: Any, parts: Sequence[str]) -> str | None:
    """Replace producer-keyed evidence of the named row with its list form
    (in place); ``None`` when the row is a no-change row or the evidence
    has another shape (the caller drops the row)."""
    if not isinstance(data, Mapping) or not instruction_evidence_cutover_applies(data):
        return None
    row = _lifecycle_row(data, parts)
    if not isinstance(row, dict) or no_change_lifecycle_row(row, data):
        return None
    listed = listed_evidence(row.get("evidence"))
    if listed is None:
        return None
    row["evidence"] = listed
    return (
        f"instruction_lifecycle_updates[{parts[1]}].evidence="
        + "+".join(item["tool"].replace(" ", "_") for item in listed)
    )


def repair_lifecycle_update(data: Any, parts: Sequence[str]) -> str | None:
    """Map the states of the row an
    ``instruction_lifecycle_update_invalid:<index>:...`` error names.

    Card words in ``from_state`` and ``to_state`` and an absent
    ``from_state`` are mapped; the mapped row is written back (in place)
    and the repair label returned only when ``validate_event_mapping``
    accepts it. ``None`` means drop the row: a no-change row, nothing to
    map, or a mapped transition that is still illegal. The decision is
    final in this pass, so the error has exactly one action.
    """
    if not isinstance(data, Mapping) or not instruction_evidence_cutover_applies(data):
        return None
    row = _lifecycle_row(data, parts)
    if not isinstance(row, dict) or no_change_lifecycle_row(row, data):
        return None
    words = card_state_words(data)
    mapped: dict[str, str] = {}
    before = row.get("from_state")
    if before is None or (isinstance(before, str) and not before.strip()):
        mapped["from_state"] = "unknown"
    elif isinstance(before, str) and _text(before).lower() in words:
        mapped["from_state"] = words[_text(before).lower()]
    after = row.get("to_state")
    if isinstance(after, str) and _text(after).lower() in words:
        mapped["to_state"] = words[_text(after).lower()]
    if not mapped or validate_event_mapping({**row, **mapped}):
        return None
    row.update(mapped)
    return f"instruction_lifecycle_updates[{parts[1]}]." + "+".join(
        f"{field}={value}" for field, value in sorted(mapped.items()))


def recreate_create_indexes(
    data: Any, records: Sequence[Mapping[str, Any]],
) -> set[int]:
    """L13: ``order_instruction_activity`` indexes of creates that a valid
    post-cutover ``recreate`` expiry decision binds (delete, create, get)."""
    if not isinstance(data, Mapping) or not instruction_evidence_cutover_applies(data):
        return set()
    rows = data.get("instruction_expiry_decisions")
    if not isinstance(rows, list) or not rows:
        return set()
    from .instruction_expiry import (
        expiry_decision_original,
        same_order_terms,
        validate_instruction_expiry_decisions,
    )

    activity = data.get("order_instruction_activity")
    activity = activity if isinstance(activity, list) else []
    indexes: set[int] = set()
    for row in rows:
        if not isinstance(row, Mapping) or row.get("decision") != "recreate":
            continue
        if validate_instruction_expiry_decisions([row], data=data, records=records):
            continue
        original = expiry_decision_original(row, data=data, records=records)
        for value in row.get("activity_indexes") or ():
            if (
                isinstance(value, int) and not isinstance(value, bool)
                and 0 <= value < len(activity)
                and isinstance(activity[value], Mapping)
                and _text(activity[value].get("operation")).lower() == "create"
                and same_order_terms(original, activity[value].get("request"))
            ):
                indexes.add(value)
    return indexes


__all__ = [
    "CARD_STATE_WORDS",
    "EVIDENCE_KEY_TOOLS",
    "INSTRUCTION_EVIDENCE_CUTOVER_AT",
    "LIFECYCLE_EVIDENCE_REQUIRED_CODE",
    "LIFECYCLE_ROW_CODES",
    "LIFECYCLE_UPDATE_INVALID_CODE",
    "card_state_words",
    "instruction_evidence_cutover_applies",
    "lenient_lifecycle_error",
    "lifecycle_word",
    "listed_evidence",
    "no_change_lifecycle_row",
    "recreate_create_indexes",
    "repair_lifecycle_evidence",
    "repair_lifecycle_update",
    "zero_limit_allowed",
]
