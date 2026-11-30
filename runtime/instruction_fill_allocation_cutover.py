"""Allocate broker fills once, including every leg of a combo (desk round 7).

Before activation, allocation problems only warn. Once the gated revision is
active, admission drops an unprovable or already allocated execution claim.
Indistinguishable epochs never acquire a fill by row order. Persistence checks
the same allocation under the journal's append lock and records the recovered
broker identifiers, even when the host's evidence omitted them.
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from .cutover_activation import revision_active
from .instruction_account_match import Terms, _fill_match, accepted_account_reads
from .instruction_binding_cutover import (
    _account_rows, _bind, _instruction_catalogue, _result_rows,
)
from .timestamps import effective_as_of, parse_iso_timestamp

REVISION_ID = "instruction_fill_allocation"
INSTRUCTION_FILL_ALLOCATION_EFFECTIVE_AT = "2026-11-03T00:00:00Z"
ALLOCATION_CODE = "instruction_lifecycle_fill_allocation"
FillId = tuple[str, str]


def fill_allocation_applies(data: Mapping[str, Any]) -> bool:
    return revision_active(
        REVISION_ID, effective_as_of(data),
        INSTRUCTION_FILL_ALLOCATION_EFFECTIVE_AT)


def _identifier(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return ""
    return str(value).strip()


def fill_ids(row: Mapping[str, Any]) -> set[FillId]:
    """Trade and execution identifiers are aliases, not separate fills."""
    return {
        ("trade" if field == "trade_id" else "execution", identifier)
        for field in ("trade_id", "execution_id", "exec_id", "execId")
        if (identifier := _identifier(row.get(field)))
    }


def _cited_trades(payload: Mapping[str, Any]) -> list[Any]:
    from .instruction_evidence_cutover import listed_evidence

    evidence = payload.get("evidence")
    items = evidence if isinstance(evidence, list) else listed_evidence(evidence)
    rows = []
    for item in items or ():
        if isinstance(item, Mapping) and "get account trades" in str(
                item.get("tool", "")).lower():
            rows.extend(_result_rows(item.get("result"), "trades") or ())
    return rows


def lifecycle_record_id(row: Mapping[str, Any]) -> str:
    event_id = str(row.get("event_id") or "").strip()
    return (event_id if event_id.startswith("lifecycle:")
            else f"lifecycle:{event_id}") if event_id else ""


def persisted_fill_ids(
    records: Sequence[Mapping[str, Any]],
) -> dict[FillId, set[str]]:
    """Executed history owns its cited fills, also when evidence omitted ids.

    Old rows recover identifiers only from their own accepted account read.
    Inconclusive old citations reserve every matching row, not an arbitrary
    first one. New persistence records the exact matched identifiers.
    """
    reads = {read["cycle_id"]: read["trades"]
             for read in accepted_account_reads(records)}
    cycles = {
        str(record.get("record_id")): str(record.get("payload", {}).get(
            "cycle_id") or "")
        for record in records if record.get("record_type") == "cycle_receipt"
    }
    allocated: dict[FillId, set[str]] = {}
    for record in records:
        payload = record.get("payload")
        if (record.get("record_type") != "lifecycle_event"
                or not isinstance(payload, Mapping)
                or payload.get("to_state") not in ("executed", "filled")):
            continue
        identifiers: set[FillId] = set()
        metadata = payload.get("metadata")
        if isinstance(metadata, Mapping):
            for item in metadata.get("allocated_fill_ids") or ():
                if isinstance(item, Mapping) and item.get("kind") in (
                        "trade", "execution") and _identifier(item.get("id")):
                    identifiers.add((item["kind"], _identifier(item["id"])))
        own_reads = [
            trade for cause in record.get("caused_by") or ()
            for trade in reads.get(cycles.get(str(cause), ""), ())
        ]
        for cited in _cited_trades(payload):
            if not isinstance(cited, Mapping):
                continue
            identifiers.update(fill_ids(cited))
            if cited:
                for trade in own_reads:
                    if all(key in trade and trade[key] == value
                           for key, value in cited.items()):
                        identifiers.update(fill_ids(trade))
        event_id = str(record.get("record_id"))
        for identifier in identifiers:
            allocated.setdefault(identifier, set()).add(event_id)
    return allocated


def fill_allocation_decisions(
    data: Mapping[str, Any], *, instructions: Any = None,
    records: Sequence[Mapping[str, Any]] = (),
) -> tuple[list[str], dict[int, tuple[Terms, frozenset[FillId]]]]:
    """Warning codes and provable execution allocations by original row index."""
    from .instruction_evidence_cutover import lifecycle_word, no_change_lifecycle_row

    rows = data.get("instruction_lifecycle_updates")
    if not isinstance(rows, list) or not rows:
        return [], {}
    active = fill_allocation_applies(data)
    catalogue = _instruction_catalogue(data, instructions, records)
    allocated = persisted_fill_ids(records)
    existing = {record.get("record_id") for record in records
                if record.get("record_type") == "lifecycle_event"}
    read = _account_rows(data, "account_trades", "trades")
    errors: dict[int, str] = {}
    claims: dict[int, tuple[Terms, frozenset[FillId]]] = {}
    for index, row in enumerate(rows):
        if (not isinstance(row, Mapping) or no_change_lifecycle_row(row, data)
                or lifecycle_word(row.get("to_state"), data) != "executed"
                or lifecycle_record_id(row) in existing):
            continue
        cited = _cited_trades(row)
        bound = _bind([cited], read, "trades",
                      ("conid", "side", "quantity", "trade_time"))
        if bound is None:
            if active:
                errors[index] = "unbound"
            continue
        metadata = row.get("metadata")
        metadata = metadata if isinstance(metadata, Mapping) else {}
        instruction_id = _identifier(metadata.get("ibkr_instruction_id"))
        epoch_text = metadata.get("creation_time") or metadata.get("instruction_epoch")
        epoch = parse_iso_timestamp(epoch_text) if isinstance(epoch_text, str) else None
        matches = {
            terms: match for terms in catalogue.get(instruction_id, ())
            if (not epoch_text or epoch == terms.created)
            and (match := _fill_match(bound, terms)) is not None
        }
        if not matches:
            if active:
                errors[index] = "unmatched_epoch"
            continue
        owners = {(terms.instruction_id, terms.created) for terms in matches}
        if len(owners) != 1 or any(terms.created is None for terms in matches):
            errors[index] = "ambiguous_epoch"
            continue
        terms, (_, used) = next(iter(matches.items()))
        identifiers = frozenset(
            identifier for position in used for identifier in fill_ids(bound[position]))
        if not identifiers or any(not fill_ids(bound[position]) for position in used):
            errors[index] = "missing_fill_id"
            continue
        if identifiers & allocated.keys():
            errors[index] = "already_allocated"
            continue
        twins = {
            (other.instruction_id, other.created)
            for candidates in catalogue.values() for other in candidates
            if (other.identity, other.side, other.quantity) == (
                terms.identity, terms.side, terms.quantity)
            and _fill_match(bound, other) is not None
        }
        if twins != owners:
            errors[index] = "ambiguous_epoch"
            continue
        claims[index] = (terms, identifiers)
    for index, (terms, identifiers) in claims.items():
        for other_index, (other, other_ids) in claims.items():
            if other_index >= index or not identifiers & other_ids:
                continue
            if (terms.instruction_id, terms.created) == (
                    other.instruction_id, other.created):
                errors[index] = "duplicate_claim"
            else:
                errors[index] = errors[other_index] = "ambiguous_claim"
    return ([f"{ALLOCATION_CODE}:{index}:{reason}"
             for index, reason in sorted(errors.items())],
            {index: claim for index, claim in claims.items() if index not in errors})


def fill_allocation_errors(
    data: Mapping[str, Any], *, instructions: Any = None,
    records: Sequence[Mapping[str, Any]] = (),
) -> list[str]:
    return fill_allocation_decisions(
        data, instructions=instructions, records=records)[0]


def allocation_metadata(terms: Terms, identifiers: frozenset[FillId]) -> dict[str, Any]:
    return {
        "creation_time": terms.created.isoformat() if terms.created else None,
        "allocated_fill_ids": [{"kind": kind, "id": identifier}
                              for kind, identifier in sorted(identifiers)],
    }
