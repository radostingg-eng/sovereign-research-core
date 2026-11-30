"""Lifecycle evidence bound to this cycle's own account reads (effective-dated).

Desk validation round 3 (2026-10-27) found that a follow-up row recording an
instruction as submitted or executed was admitted when any evidence tool name
contained "get account orders" or "get account trades": the result was free
text (dailyriskdigest4 recorded QWK combos 102 and 104 from two identical
symbol-level rows, L22), and the card word absent_from_listing in a lifecycle
row was dropped after #638's cutover instead of mapped (L23). For a cycle
whose effective ``as_of`` is strictly after ``INSTRUCTION_BINDING_CUTOVER_AT``:

  * L22, binding: in an ``instruction_lifecycle_updates`` row whose
    ``to_state`` (card words mapped) is approved or submitted, every
    ``get account orders`` evidence result must be a row of this cycle's own
    account_orders read (one row, a list of rows, or ``{"orders": [...]}``):
    each result row names ``conid``, ``side`` and ``quantity`` and every key
    it has equals that read row's value (order_id may be left out, and
    should be). For executed the same holds for ``get account trades`` and
    the account_trades read, with ``trade_time`` named too. Otherwise the
    row is dropped with ``instruction_lifecycle_evidence_unbound``.
  * L22, identity: the bound read rows must be the order or fills of the
    instruction ``metadata.ibkr_instruction_id`` names, by contract
    identity, side and quantity (``instruction_account_match``), using the
    terms of that id in this cycle's saved-instructions read, its verified
    creates, or an accepted read observed at or before this cycle's as_of.
    Otherwise the row is dropped with
    ``instruction_lifecycle_contract_unmatched`` (a symbol never matches).
  * L23: ``absent_from_listing`` in ``from_state`` or ``to_state`` maps to
    ``unknown`` (absence alone is unknown) in #638's card-word table.

Both L22 codes are admission warnings that drop only the row, decided in
the first pass from the card-word-mapped view of the row (the recovery
replay applies each recorded error once to the original rows). The checks
are monotone in the journal (more accepted reads only add terms), so a row
admitted once stays admitted when a later pass re-admits the cycle, and
lifecycle persistence skips an event id already journaled: re-persisting
never raises a payload mismatch. Without a cited account read the
existing ``to_state`` evidence checks still refuse.

Pre-cutover cycles keep today's rules byte for byte: every pass re-admits
history that is not finalized yet, so the gate reads the cycle's own
``as_of``, never the wall clock. The module global is read at call time so
tests can patch it. Module-load imports are ``timestamps`` and
``instruction_account_match``; ``instruction_evidence_cutover`` (which
imports this module) is imported lazily.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Mapping, Sequence

from .instruction_account_match import (
    Terms,
    accepted_account_reads,
    fill_time,
    instruction_terms,
    listed_terms,
    order_matches,
)
from .cutover_activation import revision_active
from .timestamps import effective_as_of, parse_iso_timestamp

INSTRUCTION_BINDING_CUTOVER_AT = "2026-10-31T00:00:00Z"
EVIDENCE_UNBOUND_CODE = "instruction_lifecycle_evidence_unbound"
CONTRACT_UNMATCHED_CODE = "instruction_lifecycle_contract_unmatched"
BINDING_CODES = frozenset({EVIDENCE_UNBOUND_CODE, CONTRACT_UNMATCHED_CODE})
# L23: listing words a decision card shows that are lifecycle states too.
LISTING_STATE_WORDS = {"absent_from_listing": "unknown"}
# to_state -> (evidence tool, account producer, rows key, keys a result
# row must name).
_BOUND_STATES = {
    "approved": ("get account orders", "account_orders", "orders",
                 ("conid", "side", "quantity")),
    "submitted": ("get account orders", "account_orders", "orders",
                  ("conid", "side", "quantity")),
    "executed": ("get account trades", "account_trades", "trades",
                 ("conid", "side", "quantity", "trade_time")),
}


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _after_cutover(observed: datetime | None) -> bool:
    cutover = parse_iso_timestamp(INSTRUCTION_BINDING_CUTOVER_AT)
    return (
        observed is not None and observed.tzinfo is not None
        and cutover is not None and cutover.tzinfo is not None
        and observed > cutover
        and revision_active("instruction_binding", observed,
                            INSTRUCTION_BINDING_CUTOVER_AT)
    )


def _as_of(data: Any) -> datetime | None:
    value = effective_as_of(data) if isinstance(data, Mapping) else None
    return parse_iso_timestamp(value) if isinstance(value, str) else None


def instruction_binding_applies(data: Any) -> bool:
    """True when this cycle's effective as_of is strictly after the cutover.

    A missing or unparseable as_of stays on the pre-cutover side.
    """
    return _after_cutover(_as_of(data))


def _account_rows(data: Mapping[str, Any], producer: str,
                  key: str) -> list[Mapping[str, Any]]:
    """This cycle's own account read rows: the result of its single
    ``producer`` evidence call (attested or raw), else none."""
    calls = [
        row.get("call") for row in data.get("evidence_calls") or ()
        if isinstance(row, Mapping) and _text(row.get("producer")) == producer
    ]
    if len(calls) != 1 or not isinstance(calls[0], Mapping):
        return []
    result = calls[0].get("result")
    rows = result.get(key) if isinstance(result, Mapping) else None
    return ([row for row in rows if isinstance(row, Mapping)]
            if isinstance(rows, list) else [])


def _result_rows(result: Any, key: str) -> list[Any] | None:
    if isinstance(result, list):
        return result
    if isinstance(result, Mapping):
        listed = result.get(key)
        if set(result) <= {key, "attestation_schema_version"} and isinstance(
                listed, list):
            return listed
        return [result]
    return None


def _bind(results: Sequence[Any], read: Sequence[Mapping[str, Any]],
          key: str, required: Sequence[str]) -> list[Mapping[str, Any]] | None:
    """The read rows the cited results are; ``None`` if any result is not
    exactly one unused read row on every key it names."""
    used: set[int] = set()
    bound: list[Mapping[str, Any]] = []
    for result in results:
        rows = _result_rows(result, key)
        if not rows:
            return None
        for row in rows:
            if not isinstance(row, Mapping) or any(
                    field not in row for field in required):
                return None
            match = next((
                index for index, candidate in enumerate(read)
                if index not in used and all(
                    field in candidate and candidate[field] == value
                    for field, value in row.items())
            ), None)
            if match is None:
                return None
            used.add(match)
            bound.append(read[match])
    return bound


def _instruction_catalogue(
    data: Mapping[str, Any], instructions: Any,
    records: Sequence[Mapping[str, Any]] | None,
) -> dict[str, list[Terms]]:
    """Terms by instruction id from this cycle's saved-instructions read,
    its verified creates and every accepted read observed at or before its
    as_of. Monotone in ``records``."""
    from .instruction_run_leniency import verified_instruction_creates

    catalogue: dict[str, list[Terms]] = {}

    def add(terms: Terms | None) -> None:
        if terms is not None:
            catalogue.setdefault(terms.instruction_id, []).append(terms)

    for terms in listed_terms(instructions):
        add(terms)
    for instruction_id, create in verified_instruction_creates(data).items():
        add(instruction_terms(create.get("request"), instruction_id))
    as_of = _as_of(data)
    for read in accepted_account_reads(records or ()):
        if read["at"] is None or as_of is None or read["at"] > as_of:
            continue
        for terms in listed_terms(read["saved"]):
            add(terms)
    return catalogue


def lifecycle_binding_errors(
    data: Mapping[str, Any], *, instructions: Any = None,
    records: Sequence[Mapping[str, Any]] | None = None,
) -> list[str]:
    """``validate_input``'s L22 codes for a post-cutover cycle (else none)."""
    if not instruction_binding_applies(data):
        return []
    rows = data.get("instruction_lifecycle_updates")
    if not isinstance(rows, list):
        return []
    from .instruction_evidence_cutover import (
        lifecycle_word,
        listed_evidence,
        no_change_lifecycle_row,
    )

    errors: list[str] = []
    catalogue: dict[str, list[Terms]] | None = None
    for index, row in enumerate(rows):
        if not isinstance(row, Mapping) or no_change_lifecycle_row(row, data):
            continue
        to_state = lifecycle_word(row.get("to_state"), data)
        if to_state not in _BOUND_STATES:
            continue
        tool, producer, key, required = _BOUND_STATES[to_state]
        evidence = row.get("evidence")
        items = evidence if isinstance(evidence, list) else listed_evidence(
            evidence)
        results = [
            item["result"] for item in items or ()
            if isinstance(item, Mapping) and "result" in item
            and tool in _text(str(item.get("tool", ""))).lower()
        ]
        if not results:
            # instruction_submission_requires_account_orders /
            # instruction_execution_requires_account_trades still refuse.
            continue
        bound = _bind(results, _account_rows(data, producer, key), key,
                      required)
        if bound is None:
            errors.append(f"{EVIDENCE_UNBOUND_CODE}:{index}:{producer}")
            continue
        metadata = row.get("metadata")
        instruction_id = _text(str(
            metadata.get("ibkr_instruction_id") or "")) if isinstance(
                metadata, Mapping) else ""
        if not instruction_id:
            errors.append(
                f"{CONTRACT_UNMATCHED_CODE}:{index}:no_ibkr_instruction_id")
            continue
        if catalogue is None:
            catalogue = _instruction_catalogue(data, instructions, records)
        candidates = catalogue.get(instruction_id, [])
        if not candidates:
            errors.append(
                f"{CONTRACT_UNMATCHED_CODE}:{index}:{instruction_id}:unlisted")
            continue
        if to_state == "executed":
            matched = any(fill_time(bound, terms) is not None
                          for terms in candidates)
        else:
            matched = any(order_matches(order, terms)
                          for order in bound for terms in candidates)
        if not matched:
            errors.append(f"{CONTRACT_UNMATCHED_CODE}:{index}:{instruction_id}")
    return errors


def lenient_binding_error(error: str, data: Any) -> bool:
    """The L22 codes are warnings (the row is dropped), only after the
    cutover; before it they are never emitted."""
    return (error.split(":", 1)[0] in BINDING_CODES
            and instruction_binding_applies(data))


__all__ = [
    "BINDING_CODES",
    "CONTRACT_UNMATCHED_CODE",
    "EVIDENCE_UNBOUND_CODE",
    "INSTRUCTION_BINDING_CUTOVER_AT",
    "LISTING_STATE_WORDS",
    "instruction_binding_applies",
    "lenient_binding_error",
    "lifecycle_binding_errors",
]
