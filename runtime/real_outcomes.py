"""Real outcome status words for staged instructions (#416 Phase 2b).

Fourth slice, read-side only: every summary recomputes one status word per
staged instruction epoch, and per evaluation record from the epochs its
cycle created, from journal evidence alone. Nothing is persisted, admission
is unchanged and there is no effective date. Definitions are in
docs/EVALUATION_RECORDS.md, "Fourth slice as built".

Epoch identity and the evidence joined to an epoch are decision_cards' own
(an instruction id plus IBKR's exact creation_time). The words differ from
the card's instruction_lifecycle_state where the card has no word: a host
``rejected``, an unknown fate once a saved instruction leaves the saved
list, the Flex candidates, and what a book event did to the option.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from datetime import date, datetime
from typing import Any, Mapping, NamedTuple, Sequence

from .book_events import (
    EVENT_KIND,
    canonical_underlying,
    fill_observation_states,
    instruction_epoch,
    validate_payload,
)
from .decision_cards import (
    _CREATE_OPERATIONS,
    EpochKey,
    _aware,
    _evidence_cycle,
    _evidence_outcome,
    _instruction_evidence,
    _row_creation_time,
    _row_instruction_id,
    _saved_evidence_claimer,
)
from .instruction_reconciliation import _instruction_id, _side
from .lifecycle import event_from_mapping
from .us_trading_calendar import NEW_YORK

NOT_STAGED = "not_staged"
MIXED = "mixed"
# Host lifecycle words, least to most informative. The highest one among an
# epoch's evidence wins, whatever the journal order.
HOST_PRECEDENCE = (
    "staged", "unknown", "deleted", "transmitted",
    "instruction_expired", "rejected", "executed",
)
# Flex diagnostics (docs/FLEX_DAILY.md slice 2b) may refine only these host
# words. Every other host word is terminal or host-confirmed and stands.
FLEX_REFINES = frozenset({"staged", "unknown", "transmitted"})
FLEX_WORDS = ("partial_candidate", "fill_candidate")
# What a later book event did to the option an executed instruction opened.
AFTERMATH_WORDS = {
    "assignment": "assigned", "exercise": "exercised",
    "expiry_worthless": "expired",
}
REAL_STATUSES = (
    NOT_STAGED, *HOST_PRECEDENCE[:4], *FLEX_WORDS, *HOST_PRECEDENCE[4:],
    "expired", "assigned", "exercised",
)
MAX_REAL_OUTCOME_ITEMS = 10

# lifecycle.STATES to host words. ``modified`` and ``closed`` change
# neither category (closed may follow submitted or executed) and the
# recommendation states say nothing about an instruction.
_LIFECYCLE_WORDS = {
    "instruction_created": "staged", "approved": "staged",
    "submitted": "transmitted", "executed": "executed",
    "deleted": "deleted", "expired": "instruction_expired",
    "rejected": "rejected", "unknown": "unknown",
}
# decision_cards instruction states to host words (creates, deletes and
# reconciliation). Reconciliation's filled and partial both mean the host's
# own trades read found trades for the instruction.
_CARD_WORDS = {
    "staged": "staged", "transmitted": "transmitted", "filled": "executed",
    "partial": "executed", "deleted": "deleted",
    "expired": "instruction_expired", "unknown": "unknown",
}
_COMBO_PREFIX = "0;;;"
_COMBO_PART = re.compile(r"([1-9]\d*)(?:@[^@\s/,]+)?/(-?[1-9]\d*)")
_CONID = re.compile(r"([1-9]\d*)(?:@[^@\s/,]+)?")
# IBKR option descriptions: "XYZ Jan16'27 50 Put @SMART".
_DESCRIPTION_ROOT = re.compile(r"^(?P<root>.+?)\s+[A-Za-z]{3}\d{1,2}'\d{2}\b")
_OPTION_ASSETS = frozenset({"OPT", "FOP"})


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _rank(word: str) -> int:
    return HOST_PRECEDENCE.index(word)


def _new_york_date(instant: datetime) -> date:
    return instant.astimezone(NEW_YORK).date()


class _Read(NamedTuple):
    position: int
    at: datetime
    quantities: dict[str, float | None]
    options: dict[str, tuple[bool | None, str | None]]
    untracked: tuple[str | None, ...]


class _Context(NamedTuple):
    records: list[Mapping[str, Any]]
    reads: list[dict[str, Any]]
    evidence: Mapping[str, Any]
    saved_rows: list[dict[str, Any]]
    fills: Mapping[tuple[str, str], Mapping[str, str]]
    position_reads: list[_Read]
    events: dict[str, list[dict[str, Any]]]
    superseded: set[str]
    rejections: list[tuple[int, Mapping[str, Any]]]


def _host_word(
    record: Mapping[str, Any], superseded: set[str],
) -> tuple[str | None, datetime | None]:
    payload = _mapping(record.get("payload"))
    if record.get("record_type") == "lifecycle_event":
        try:
            event = event_from_mapping(payload)
        except (ValueError, TypeError):
            return None, None
        at = (payload.get("at") or event.metadata.get("at")
              or event.metadata.get("observed_at"))
        return _LIFECYCLE_WORDS.get(event.to_state), _aware(at)
    state, at, _extra = _evidence_outcome(record, superseded)
    return (_CARD_WORDS.get(state) if state else None,
            at if isinstance(at, datetime) else _aware(at))


def _quantity(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _conid(row: Mapping[str, Any]) -> str | None:
    for field in ("contract_id", "conid", "contractId", "contract_id_ex"):
        raw = row.get(field)
        if isinstance(raw, bool) or raw is None:
            continue
        found = _CONID.fullmatch(str(raw).strip())
        if found is not None:
            return found.group(1)
    return None


def _position_underlying(row: Mapping[str, Any],
                         option: bool | None) -> str | None:
    symbol = canonical_underlying(_text(row.get("symbol")))
    if symbol is not None:
        return symbol
    description = _text(row.get("contract_description"))
    if option is False:
        return canonical_underlying(description.split(" @")[0])
    found = _DESCRIPTION_ROOT.match(description)
    return canonical_underlying(found.group("root")) if found else None


def _position_reads(records: Sequence[Mapping[str, Any]]) -> list[_Read]:
    """Positions of each accepted cycle's portfolio stage (the same reads
    decision_cards accepts for saved instructions), in receipt order."""
    receipts: dict[str, int] = {}
    for position, record in enumerate(records):
        if record.get("record_type") == "cycle_receipt":
            cycle_id = _text(_mapping(record.get("payload")).get("cycle_id"))
            if cycle_id and cycle_id not in receipts:
                receipts[cycle_id] = position
    stages: dict[str, Mapping[str, Any]] = {}
    for position, record in enumerate(records):
        payload = _mapping(record.get("payload"))
        cycle_id = _text(payload.get("cycle_id"))
        if (record.get("record_type") == "cycle_stage"
                and _text(payload.get("stage_id")) == "portfolio"
                and position < receipts.get(cycle_id, -1)):
            stages[cycle_id] = record
    reads: list[_Read] = []
    for cycle_id, position in sorted(receipts.items(),
                                     key=lambda item: item[1]):
        record = stages.get(cycle_id)
        if record is None:
            continue
        payload = _mapping(record.get("payload"))
        snapshot = _mapping(_mapping(payload.get("output")).get("snapshot"))
        rows = snapshot.get("positions")
        at = (_aware(snapshot.get("as_of"))
              or _aware(payload.get("completed_at"))
              or _aware(record.get("created_at")))
        if not isinstance(rows, list) or at is None:
            continue
        quantities: dict[str, float | None] = {}
        options: dict[str, tuple[bool | None, str | None]] = {}
        untracked: list[str | None] = []
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            asset = _text(row.get("asset_class") or row.get("sec_type")
                          or row.get("secType")).upper()
            option = (True if asset in _OPTION_ASSETS
                      else False if asset else None)
            underlying = _position_underlying(row, option)
            conid = _conid(row)
            if conid is None:
                if option is not False:
                    untracked.append(underlying)
                continue
            quantity = _quantity(row.get("position"))
            quantities[conid] = (
                None if conid in quantities or quantity is None
                else quantity)
            options[conid] = (option, underlying)
        reads.append(_Read(position, at, quantities, options,
                           tuple(untracked)))
    return reads


def _book_events(
    records: Sequence[Mapping[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    events: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        payload = record.get("payload")
        if record.get("record_type") != EVENT_KIND:
            continue
        try:
            validate_payload(EVENT_KIND, payload)
            day = date.fromisoformat(payload["statement_date"])
        except (ValueError, KeyError, TypeError):
            continue
        events.setdefault(payload["underlying"], []).append({
            "event_id": payload["event_id"], "type": payload["event_type"],
            "day": day,
        })
    return events


def _context(records: Sequence[Mapping[str, Any]]) -> _Context:
    records = [record for record in records if isinstance(record, Mapping)]
    reads, evidence, saved_rows = _instruction_evidence(records)
    superseded = {
        _text(_mapping(record.get("payload")).get(
            "supersedes_reconciliation_id"))
        for record in records
        if record.get("record_type") == "instruction_reconciliation"
    } - {""}
    rejections = [
        (position, record) for position, record in enumerate(records)
        if record.get("record_type") == "lifecycle_event"
        and _text(_mapping(record.get("payload")).get("to_state"))
        == "rejected"
    ]
    return _Context(
        records, reads, evidence, saved_rows,
        fill_observation_states(records), _position_reads(records),
        _book_events(records), superseded, rejections,
    )


def _legs(terms: Mapping[str, Any]) -> list[tuple[str, int]]:
    """``(conid, +1 bought or -1 sold)`` per leg from the instruction's own
    terms; empty when the side or a leg does not parse."""
    side = _side(terms.get("side") or terms.get("action"))
    sign = {"BUY": 1, "SELL": -1}.get(side or "")
    if sign is None:
        return []
    raw = _text(terms.get("contract_id_ex") or terms.get("contractIdEx"))
    if raw.startswith(_COMBO_PREFIX):
        legs = []
        for part in raw[len(_COMBO_PREFIX):].split(","):
            found = _COMBO_PART.fullmatch(part.strip())
            if found is None:
                return []
            legs.append((found.group(1),
                         sign if int(found.group(2)) > 0 else -sign))
        if len(legs) < 2 or len({conid for conid, _ in legs}) != len(legs):
            return []
        return legs
    conid = _conid(terms)
    return [(conid, sign)] if conid else []


def _terms_underlying(terms: Mapping[str, Any]) -> str | None:
    for field in ("symbol", "ticker", "underlying", "instrument"):
        symbol = canonical_underlying(_text(terms.get(field)))
        if symbol is not None:
            return symbol
    return None


def _decreased(before: _Read, after: _Read,
               underlying: str) -> set[str] | None:
    """Option conids on the underlying (or of unknown underlying) whose
    holding shrank between the two reads; None when that cannot be told."""
    if any(symbol in (underlying, None)
           for read in (before, after) for symbol in read.untracked):
        return None
    shrunk: set[str] = set()
    for conid, (option, symbol) in before.options.items():
        if option is False or symbol not in (underlying, None):
            continue
        held = before.quantities.get(conid)
        now = after.quantities.get(conid, 0.0)
        if held is None or now is None:
            return None
        if abs(now) < abs(held):
            shrunk.add(conid)
    return shrunk


def _aftermath(ctx: _Context, terms: Mapping[str, Any],
               since: datetime | None) -> str | None:
    """assigned, exercised or expired, only when one book event on the
    instruction's underlying is the only thing that can explain a drop in
    the option the instruction opened (see the docs for every condition)."""
    underlying = _terms_underlying(terms)
    legs = _legs(terms)
    if underlying is None or not legs or since is None:
        return None
    events = ctx.events.get(underlying, ())
    matched: set[tuple[str, str]] = set()
    for event in events:
        word = AFTERMATH_WORDS.get(event["type"])
        day = event["day"]
        if word is None or day < _new_york_date(since):
            continue
        before = next((
            read for read in reversed(ctx.position_reads)
            if read.at >= since and _new_york_date(read.at) <= day), None)
        after = next((
            read for read in ctx.position_reads
            if _new_york_date(read.at) > day), None)
        if before is None or after is None:
            continue
        start, end = _new_york_date(before.at), _new_york_date(after.at)
        if any(other is not event and start <= other["day"] < end
               for other in events):
            continue
        shrunk = _decreased(before, after, underlying)
        hits = [(conid, sign) for conid, sign in legs
                if shrunk and conid in shrunk]
        if len(hits) != 1 or shrunk != {hits[0][0]}:
            continue
        conid, sign = hits[0]
        held = before.quantities[conid] or 0.0
        if (held * sign <= 0
                or (word == "assigned" and held > 0)
                or (word == "exercised" and held < 0)):
            continue
        matched.add((event["event_id"], word))
    return next(iter(matched))[1] if len(matched) == 1 else None


def _absent(reads: Sequence[Mapping[str, Any]], instruction_id: str,
            created: datetime | None, start: int) -> bool:
    """Whether the latest conclusive accepted read after ``start`` no longer
    lists the epoch (decision_cards' rule for saved rows)."""
    if created is None:
        return False
    absent = False
    for read in reads:
        if read["position"] <= start:
            continue
        listed = False
        inconclusive = False
        for row in read["rows"]:
            if _row_instruction_id(row) != instruction_id:
                continue
            row_created = _aware(_row_creation_time(row))
            if row_created is None:
                inconclusive = True
            elif row_created == created:
                listed = True
        if listed:
            absent = False
        elif not inconclusive:
            absent = True
    return absent


def _epoch_status(
    ctx: _Context, *, instruction_id: str, created: datetime | None,
    positions: Sequence[int], terms: Mapping[str, Any], absent: bool,
    since: datetime | None,
) -> str:
    """One epoch: the highest host word, then a Flex candidate over a
    non-terminal host word, or what a book event did after an execution."""
    host = "staged"
    executed_at: datetime | None = None
    for position in positions:
        word, at = _host_word(ctx.records[position], ctx.superseded)
        if word is None:
            continue
        if _rank(word) > _rank(host):
            host = word
        if word == "executed" and at is not None and (
                executed_at is None or at < executed_at):
            executed_at = at
    if host == "staged" and absent:
        host = "unknown"
    if host == "executed":
        return _aftermath(ctx, terms, executed_at or since) or host
    epoch = instruction_epoch(created) if created is not None else None
    observed = ctx.fills.get((instruction_id, epoch)) if epoch else None
    flex = observed["state"] if observed else None
    if host in FLEX_REFINES and flex in FLEX_WORDS:
        return flex
    return host


def _epoch_terms(ctx: _Context, key: EpochKey,
                 creates: Sequence[Mapping[str, Any]]) -> Mapping[str, Any]:
    """IBKR's latest accepted read of the exact epoch, else the create."""
    created = ctx.evidence["epochs"][key]["creation_time"]
    row: Mapping[str, Any] | None = None
    if created is not None:
        for read in ctx.reads:
            for candidate in read["rows"]:
                if (_row_instruction_id(candidate) == key[0]
                        and _aware(_row_creation_time(candidate)) == created):
                    row = candidate
    if row is not None:
        return row
    payload = _mapping(ctx.records[creates[-1]["position"]].get("payload"))
    return _mapping(payload.get("instruction"))


def _decision_epoch_status(ctx: _Context, key: EpochKey) -> str:
    epoch = ctx.evidence["epochs"][key]
    creates = [create for create in ctx.evidence["creates_by_id"].get(
        key[0], ()) if create["epoch"] == key]
    created = epoch["creation_time"]
    first_create = _mapping(ctx.records[creates[0]["position"]])
    return _epoch_status(
        ctx, instruction_id=key[0], created=created,
        positions=epoch["evidence"], terms=_epoch_terms(ctx, key, creates),
        absent=_absent(ctx.reads, key[0], created, creates[0]["position"]),
        since=created or _aware(
            _mapping(first_create.get("payload")).get("at")),
    )


def _saved_row_positions(ctx: _Context, entry: Mapping[str, Any],
                         claim: Any) -> list[int]:
    """The evidence decision_cards gave the unlinked row, plus host
    ``rejected`` events the same claim rule gives it (cards have no word for
    rejected, so they never claim one)."""
    positions = [item["position"] for item in entry["evidence"]]
    instruction_id = entry["instruction_id"]
    creating_cycles = {
        cycle for create in ctx.evidence["creates_by_id"].get(
            instruction_id, ()) for cycle in create["cycles"]
    }
    for position, record in ctx.rejections:
        payload = _mapping(record.get("payload"))
        if (claim is None or _instruction_id(payload) != instruction_id
                or _evidence_cycle(payload) in creating_cycles):
            continue
        word, at = _host_word(record, set())
        if word == "rejected" and claim(
                instruction_id, position, at) == entry["identity"]:
            positions.append(position)
    return sorted(positions)


def _saved_row_status(ctx: _Context, entry: Mapping[str, Any],
                      claim: Any) -> str:
    created = entry["identity"][1]
    return _epoch_status(
        ctx, instruction_id=entry["instruction_id"], created=created,
        positions=_saved_row_positions(ctx, entry, claim),
        terms=entry["row"], absent=entry["absent_read"] is not None,
        since=created,
    )


def _ordered_epochs(ctx: _Context) -> list[EpochKey]:
    return [
        key for key in ctx.evidence["epochs"]
        if any(create["epoch"] == key for create in
               ctx.evidence["creates_by_id"].get(key[0], ()))
    ]


def instruction_real_statuses(
    records: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Every staged instruction epoch: each verified create's epoch
    (``source: create``) and each saved instruction no create explains
    (``source: saved_read``), with its ``real_status``. Status words and
    identities only."""
    ctx = _context(records)
    rows = [{
        "instruction_id": key[0],
        "instruction_epoch": instruction_epoch(
            ctx.evidence["epochs"][key]["creation_time"]),
        "source": "create",
        "real_status": _decision_epoch_status(ctx, key),
    } for key in _ordered_epochs(ctx)]
    claim = _saved_evidence_claimer(
        ctx.saved_rows, ctx.reads, ctx.evidence["creates_by_id"])
    rows.extend({
        "instruction_id": entry["instruction_id"],
        "instruction_epoch": instruction_epoch(entry["identity"][1]),
        "source": "saved_read",
        "real_status": _saved_row_status(ctx, entry, claim),
    } for entry in ctx.saved_rows if entry["linked_epoch"] is None)
    return rows


def _record_epoch(ctx: _Context, cycle_id: str,
                  instruction_id: str) -> EpochKey | None:
    """The epoch of the cycle's own verified create of the id (the create
    the evaluation record attributed to the cycle), latest first."""
    for create in reversed(ctx.evidence["creates_by_id"].get(
            instruction_id, ())):
        payload = _mapping(ctx.records[create["position"]].get("payload"))
        if (payload.get("operation") in _CREATE_OPERATIONS
                and _text(payload.get("recovered_from_cycle")
                          or payload.get("cycle_id")) == cycle_id):
            return create["epoch"]
    return None


def record_status(statuses: Sequence[str]) -> str:
    """The record's word: ``not_staged`` without instructions, the shared
    word when every instruction has the same one, else ``mixed``."""
    if not statuses:
        return NOT_STAGED
    return statuses[0] if len(set(statuses)) == 1 else MIXED


def evaluation_real_statuses(
    records: Sequence[Mapping[str, Any]],
    evaluations: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """``evaluation_id`` -> ``real_status`` and ``instructions`` (one
    ``instruction_id`` and ``real_status`` per instruction id on the
    record, in record order)."""
    if evaluations is None:
        evaluations = [
            record["payload"] for record in records
            if isinstance(record, Mapping)
            and record.get("record_type") == "evaluation_record"
            and isinstance(record.get("payload"), Mapping)
        ]
    ctx = (_context(records)
           if any(row.get("instruction_ids") for row in evaluations)
           else None)
    cache: dict[EpochKey, str] = {}
    result: dict[str, dict[str, Any]] = {}
    for row in evaluations:
        cycle_id = _text(row.get("cycle_id"))
        instructions = []
        for instruction_id in row.get("instruction_ids") or ():
            instruction_id = _text(instruction_id)
            key = (_record_epoch(ctx, cycle_id, instruction_id)
                   if ctx is not None and instruction_id else None)
            if key is not None and key not in cache:
                cache[key] = _decision_epoch_status(ctx, key)
            instructions.append({
                "instruction_id": instruction_id or None,
                "real_status": cache[key] if key is not None else NOT_STAGED,
            })
        result[f"evaluation:{cycle_id}"] = {
            "real_status": record_status(
                [item["real_status"] for item in instructions]),
            "instructions": instructions,
        }
    return result


def real_outcome_summary(
    records: Sequence[Mapping[str, Any]],
    evaluations: Sequence[Mapping[str, Any]],
    *,
    limit: int = MAX_REAL_OUTCOME_ITEMS,
) -> dict[str, Any]:
    """FEEDBACK ``evaluation_summary.real_outcomes``: status words and
    counts only. No prices, quantities, P&L or account data."""
    statuses = evaluation_real_statuses(records, evaluations)
    staged = [row for row in evaluations if row.get("instruction_ids")]
    by_status: Counter = Counter()
    by_instruction: Counter = Counter()
    for row in evaluations:
        status = statuses[f"evaluation:{_text(row.get('cycle_id'))}"]
        by_status[status["real_status"]] += 1
        by_instruction.update(
            item["real_status"] for item in status["instructions"])

    def item(row: Mapping[str, Any]) -> dict[str, Any]:
        status = statuses[f"evaluation:{_text(row.get('cycle_id'))}"]
        return {
            "cycle_id": row.get("cycle_id"),
            "instrument": (
                _mapping(row.get("identity")).get("instrument") or None),
            "decision_status": row.get("decision_status"),
            "real_status": status["real_status"],
            "instruction_statuses": [
                entry["real_status"] for entry in status["instructions"]],
        }

    recent = [item(row) for row in staged[-limit:]] if limit > 0 else []
    return {
        "total": len(evaluations),
        "with_instructions": len(staged),
        "by_status": dict(sorted(by_status.items())),
        "by_instruction_status": dict(sorted(by_instruction.items())),
        "recent": recent,
        "not_shown": len(staged) - len(recent),
        "what_this_means": (
            "One read-side status word per evaluation record from the "
            "instructions its cycle staged; not_staged means it staged "
            "none. Host words, least to most informative: staged, unknown "
            "(left the saved list or inconclusive), deleted, transmitted, "
            "instruction_expired, rejected, executed (the host's own trades "
            "read). partial_candidate and fill_candidate are Flex "
            "diagnostics shown only over staged, unknown or transmitted; "
            "assigned, exercised and expired are a later book event on the "
            "option an executed instruction opened, claimed only when "
            "unambiguous. mixed: the instructions differ "
            "(instruction_statuses lists them). Realized P&L stays private."
        ),
    }
