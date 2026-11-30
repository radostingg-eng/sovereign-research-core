"""Covered-call check: held shares against short and live calls (#416, L38).

The operator sells calls only covered (OPERATOR_PREFERENCES.md "Selling
style"; prompts/host-task.md "covered calls only within uncovered held
shares"). Desk validation round 6 (L38) found the coverage assumed, never
checked. This module checks it on the Mac without publishing a quantity.

Private input (``ops/call_coverage.py``): per statement date, a sidecar
``<flex state dir>/call-capacity/<date>.json`` (0600, never journaled, never
in git) with, per canonical underlying symbol, ``free_shares`` (long shares
less short calls x multiplier in that Flex snapshot) or a ``problem`` word,
and ``option_rights`` (conid -> C or P for every option in the snapshot).

Live reservations (journal, read-only): every instruction of an open
decision card not in an end state (NEXT_RUN ``open_instructions``: saved
drafts, transmitted orders, unknown and absent_from_listing epochs, never a
card replaced by a combo), unless its saved expiration has passed, plus a
``filled`` epoch created after the statement date (the statement cannot
hold its fill yet). Each reserves its net call contracts on its symbol:
SELL call legs less the BUY call legs of the same instruction that close a
position (a held option of the snapshot, or terms saying BUY_TO_CLOSE), so
a roll combo nets to zero and any other BUY frees nothing
(``0;;;<conid>/<ratio>,...``: a BUY combo buys positive ratios and sells
negative ones, a SELL combo flips both), x quantity x |ratio|. A leg's right comes from the journal's own terms for its conid
(decision stage instructions and legs, order_instruction_event terms) and
the sidecar's ``option_rights``. A leg no source reads is not guessed: the
reservation becomes a range (every such leg a put, every one a call). A
live instruction that may sell a call but names no single symbol makes
every ``covered`` word ``unknown``.

Verdict per symbol, at STANDARD_LOT_SHARES shares per contract:
``free_shares - 100 x contracts``: ``covered`` when it holds at the top of
the range, ``short`` when it fails at the bottom, else ``unknown``.

* NEXT_RUN (``book_feed`` summary key ``call_coverage``, written by the
  primary executor; ``runtime/work_order.py`` publishes it as each
  premium_hints row's ``call_coverage``): ``covered`` when at least one more
  standard contract fits, ``short`` when none does, ``unknown`` when the
  check cannot tell (a problem word, an unreadable leg, no sidecar, a feed
  that is not ``ok``, stale or not current; any other writer than the Mac
  primary). Symbols and words only. NEXT_RUN also reserves what no card
  holds yet (``pending_reservations``, evolution review 2026-10-28 rank 4):
  drafts created by refused or still pending candidates and working SELL
  orders the cards do not account for, so a second call on the same shares
  is not ``covered`` before the first one's publication lands. Admission
  does not read them (stricter here, never looser).
* Admission (``call_coverage_warnings``, from ``run_host_cycle.run_one``,
  cycles whose effective ``as_of`` is strictly after
  CALL_COVERAGE_CUTOVER_AT): every verified create of the cycle (a later
  get lists its id; single contract or combo; not a valid B8 recreate) is
  netted per symbol across the cycle like a live instruction (a single SELL
  the host's terms call a close is not opening). Where a symbol's net call
  contracts are positive, coverage after the cycle is the sidecar of the
  statement the cycle's NEXT_RUN was bound to (rebuilt from the journal at
  its ``as_of``, as for put cash coverage) less the live reservations
  journaled by ``as_of`` less those contracts. Each create selling a call
  there warns ``call_not_covered:short:<SYM>:<id>`` when that is negative,
  or ``call_coverage_unknown:<reason>:<SYM or ->:<id>`` when the check
  cannot tell. A single SELL whose right no source reads is left to
  ``put_cash_coverage_right_unknown``. The warning is QUALITY (it is added
  to the receipt's admission warnings, never refuses and drops nothing:
  the instruction already exists in IBKR). Through
  ``put_cash_coverage_cutover.FLAG_BY_CODE`` the decision card and the
  instruction's state then carry ``transmit_flag`` (SHORT_FLAG or
  UNKNOWN_FLAG). Rolls and closes net to zero or less and are never
  flagged. Earlier cycles are unchanged.

Only the local primary executor writing its canonical journal reads the
sidecar (``private_state_dir``); any other writer has no private book, so
its admission says ``unknown`` (``no_private_book``) and its NEXT_RUN words
read ``unknown``. The module global is read at call time so tests can
patch it.
"""
from __future__ import annotations

import json
import math
import os
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .book_events import (
    FEED_KIND, book_feed_summary, canonical_underlying, default_state_dir,
    instruction_epoch,
)
from .cutover_activation import revision_active
from .timestamps import effective_as_of, parse_iso_timestamp

CALL_COVERAGE_CUTOVER_AT = "2026-10-31T00:00:00Z"
CALL_NOT_COVERED_CODE = "call_not_covered"
CALL_COVERAGE_UNKNOWN_CODE = "call_coverage_unknown"
SHORT_FLAG = "sells a call the held shares do not cover: do not transmit"
UNKNOWN_FLAG = (
    "sells a call whose share coverage the Mac could not check: do not "
    "transmit until checked"
)
CALL_FLAG_BY_CODE = {
    CALL_NOT_COVERED_CODE: SHORT_FLAG,
    CALL_COVERAGE_UNKNOWN_CODE: UNKNOWN_FLAG,
}
COVERED, SHORT, UNKNOWN = "covered", "short", "unknown"
CALL_COVERAGE_WORDS = (COVERED, SHORT, UNKNOWN)
STANDARD_LOT_SHARES = 100
MULTI_ACCOUNT = "multi_account"
NONSTANDARD_MULTIPLIER = "nonstandard_multiplier"
AMBIGUOUS_IDENTITY = "ambiguous_identity"
PROBLEMS = (MULTI_ACCOUNT, NONSTANDARD_MULTIPLIER, AMBIGUOUS_IDENTITY)
# Why admission could not judge a symbol (the warning's second field).
NO_PRIVATE_BOOK = "no_private_book"
NO_CURRENT_STATEMENT = "no_current_statement"
NO_CAPACITY = "no_capacity"
RIGHT_UNKNOWN = "right_unknown"
SYMBOL_UNKNOWN = "symbol_unknown"
CONTRACT_UNREADABLE = "contract_unreadable"
CAPACITY_SCHEMA = "sovereign.call_capacity.v1"
CAPACITY_DIR = "call-capacity"
# A rights-map marker: a BUY on this conid closes a position (a held
# option of the snapshot, or terms that say BUY_TO_CLOSE). Only such a BUY
# offsets a SELL; any other BUY frees no shares.
CLOSES = "CLOSES"
LIVE_EXCLUDED_STATES = frozenset({"filled", "deleted", "expired",
                                  "rejected", "order_ended_unfilled"})
_EPS = 1e-6
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_LEG = re.compile(r"([1-9]\d*)(?:@[^@\s/,;]+)?/(-?[1-9]\d*)")
_SAVED_CARD = re.compile(r"^card:saved-instruction:([^:]+):")
_SYMBOL_KEYS = ("symbol", "underlying", "ticker", "underlying_symbol")
_ROW_ID_KEYS = ("id", "instruction_id", "order_instruction_id")


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _aware(value: Any) -> datetime | None:
    parsed = (value if isinstance(value, datetime)
              else parse_iso_timestamp(value) if isinstance(value, str)
              else None)
    if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def call_coverage_cutover_applies(data: Any) -> bool:
    """True when this cycle's effective as_of is strictly after the cutover;
    a missing, unparseable or naive as_of stays on the pre-cutover side."""
    observed = _aware(effective_as_of(data)) if isinstance(
        data, Mapping) else None
    cutover = _aware(CALL_COVERAGE_CUTOVER_AT)
    return (observed is not None and cutover is not None and observed > cutover
            and revision_active("call_coverage", observed,
                                CALL_COVERAGE_CUTOVER_AT))


# ---------------------------------------------------------------------------
# The private sidecar
# ---------------------------------------------------------------------------

def capacity_payload(
    statement_date: str, underlyings: Mapping[str, Mapping[str, Any]],
    option_rights: Mapping[str, str],
) -> dict[str, Any]:
    payload = {
        "schema": CAPACITY_SCHEMA, "statement_date": statement_date,
        "underlyings": {symbol: dict(row) for symbol, row in sorted(
            underlyings.items())},
        "option_rights": dict(sorted(option_rights.items())),
    }
    if not valid_capacity(payload):
        raise ValueError("call_capacity_invalid")
    return payload


def valid_capacity(payload: Any) -> bool:
    if not isinstance(payload, Mapping) or set(payload) != {
            "schema", "statement_date", "underlyings", "option_rights"}:
        return False
    day = payload["statement_date"]
    if payload["schema"] != CAPACITY_SCHEMA or not isinstance(
            day, str) or not _DATE.fullmatch(day):
        return False
    rows, rights = payload["underlyings"], payload["option_rights"]
    if not isinstance(rows, Mapping) or not isinstance(rights, Mapping):
        return False
    for symbol, row in rows.items():
        if canonical_underlying(symbol) != symbol or not isinstance(
                row, Mapping):
            return False
        if set(row) == {"problem"}:
            if row["problem"] not in PROBLEMS:
                return False
        elif set(row) != {"free_shares"} or _number(
                row["free_shares"]) is None:
            return False
    return all(isinstance(conid, str) and conid.isdigit()
               and right in ("C", "P") for conid, right in rights.items())


def capacity_path(state_dir: Path, statement_date: str) -> Path:
    return Path(state_dir) / CAPACITY_DIR / f"{statement_date}.json"


def write_capacity(state_dir: Path, payload: Mapping[str, Any]) -> Path:
    """Write the sidecar once per statement date, atomically (0700/0600).
    An existing file for that date stands: re-admission must read what the
    first one saw."""
    if not valid_capacity(payload):
        raise ValueError("call_capacity_invalid")
    directory = Path(state_dir)
    for path in (directory, directory / CAPACITY_DIR):
        path.mkdir(parents=True, exist_ok=True)
        os.chmod(path, 0o700)
    final = capacity_path(state_dir, payload["statement_date"])
    if final.exists():
        return final
    temp = final.with_name(f".{final.name}.partial")
    descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, final)
    finally:
        if temp.exists():
            temp.unlink()
    return final


def load_capacity(
    state_dir: Path | None, statement_date: str | None,
) -> dict[str, Any] | None:
    """The sidecar of ``statement_date``, or None when absent or invalid."""
    if state_dir is None or not statement_date:
        return None
    try:
        payload = json.loads(capacity_path(
            state_dir, statement_date).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not valid_capacity(payload) or payload[
            "statement_date"] != statement_date:
        return None
    return payload


def private_state_dir(executor_origin: Any, *,
                      canonical_journal: bool) -> Path | None:
    """The Flex state dir for the local primary executor writing its
    canonical journal (the spool-ingestion gate); None for every other
    writer, which has no private book."""
    if not canonical_journal or executor_origin != "local_primary":
        return None
    return default_state_dir()


# ---------------------------------------------------------------------------
# Legs, rights and symbols
# ---------------------------------------------------------------------------

def _flip(side: str) -> str:
    return {"BUY": "SELL", "SELL": "BUY"}.get(side, "")


def contract_legs(
    contract: Any, side: Any, quantity: Any,
) -> list[tuple[str, str, float]] | None:
    """``(conid, BUY|SELL, contracts)`` per leg of a single contract or an
    IBKR combo; None when the contract, side or quantity does not read."""
    from .put_cash_coverage_cutover import _conid

    side = _text(side).upper()
    amount = _number(quantity)
    if side not in ("BUY", "SELL") or amount is None or amount <= 0:
        return None
    single = _conid(contract)
    if single:
        return [(single, side, amount)]
    raw = _text(contract) if not isinstance(contract, int) else ""
    if not raw.startswith("0;;;"):
        return None
    parts = [_LEG.fullmatch(part.strip()) for part in raw[4:].split(",")]
    if len(parts) < 2 or not all(parts):
        return None
    legs = []
    for part in parts:
        ratio = int(part.group(2))
        legs.append((part.group(1), side if ratio > 0 else _flip(side),
                     amount * abs(ratio)))
    return legs


def journal_rights(
    records: Iterable[Mapping[str, Any]],
) -> dict[str, set[str]]:
    """conid -> what the journal's own instruction terms say about it
    (decision stage instructions and legs, order_instruction_event terms)."""
    from .put_cash_coverage_cutover import (
        _kind, _mappings, _terms, _terms_conid,
    )

    kinds: dict[str, set[str]] = {}
    for record in records:
        if not isinstance(record, Mapping):
            continue
        payload = record.get("payload")
        payload = payload if isinstance(payload, Mapping) else {}
        kind = record.get("record_type")
        if kind == "cycle_stage" and payload.get("stage_id") == "decision":
            output = payload.get("output")
            roots = [output.get("instruction")] if isinstance(
                output, Mapping) else []
        elif kind == "order_instruction_event":
            roots = [payload.get("instruction"), payload.get("request")]
        else:
            continue
        for row in _mappings(roots):
            terms = _terms(row)
            conid = _terms_conid(terms)
            if not conid:
                continue
            found = _kind(terms)
            if found:
                kinds.setdefault(conid, set()).add(found)
            if _declares_close(terms):
                kinds.setdefault(conid, set()).add(CLOSES)
    return kinds


def _declares_close(terms: Mapping[str, Any]) -> bool:
    from .decision_rules import parse_leg

    leg = parse_leg(terms)
    return leg["role"] == "close" and leg["side"] == "BUY"


def _merge_rights(
    *sources: Mapping[str, Iterable[str]],
) -> dict[str, set[str]]:
    merged: dict[str, set[str]] = {}
    for source in sources:
        for conid, kinds in source.items():
            merged.setdefault(conid, set()).update(kinds)
    return merged


def _capacity_rights(capacity: Mapping[str, Any] | None) -> dict[str, set]:
    from .put_cash_coverage_cutover import CALL, PUT

    rights = capacity.get("option_rights") if capacity else None
    return {conid: {CALL if right == "C" else PUT, CLOSES}
            for conid, right in (rights or {}).items()}


def call_effect(
    legs: Sequence[tuple[str, str, float]],
    rights: Mapping[str, Iterable[str]],
) -> tuple[float, float]:
    """(net call contracts sold, net SELL contracts of unreadable right):
    SELL less closing BUY per class, so a roll nets to zero. A BUY that
    closes nothing (CLOSES) frees no shares and counts for nothing."""
    from .put_cash_coverage_cutover import CALL, PUT

    net_call = net_unknown = 0.0
    for conid, side, contracts in legs:
        kinds = set(rights.get(conid, ()))
        if side == "BUY" and CLOSES not in kinds:
            continue
        kinds.discard(CLOSES)
        sign = 1.0 if side == "SELL" else -1.0
        if CALL in kinds and PUT not in kinds:
            net_call += sign * contracts
        elif not kinds or (CALL in kinds and PUT in kinds):
            net_unknown += sign * contracts
    return net_call, net_unknown


def _symbol(values: Iterable[Any]) -> str | None:
    """The one canonical symbol these values name, else None."""
    found = set()
    for value in values:
        text = _text(value)
        symbol = canonical_underlying(text) or canonical_underlying(
            text.split(" ", 1)[0] if text else None)
        if symbol:
            found.add(symbol)
    return next(iter(found)) if len(found) == 1 else None


# ---------------------------------------------------------------------------
# Live reservations (journal)
# ---------------------------------------------------------------------------

def _statement_end(statement_date: str | None) -> date | None:
    try:
        return date.fromisoformat(statement_date) if statement_date else None
    except ValueError:
        return None


def _call_range(net_call: float, net_unknown: float) -> tuple[float, float]:
    """(fewest, most) net call contracts sold when every unreadable leg is
    a put, or every one a call."""
    return (net_call + min(net_unknown, 0.0),
            net_call + max(net_unknown, 0.0))


def _latest_creates(
    records: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Instruction id -> the request of its latest journaled create and the
    symbols that create's cycle names for it (an epoch without an IBKR
    creation_time has no staged terms)."""
    latest: dict[str, dict[str, Any]] = {}
    events = [record.get("payload") for record in records
              if isinstance(record, Mapping)
              and record.get("record_type") == "order_instruction_event"
              and isinstance(record.get("payload"), Mapping)]
    for payload in events:
        instruction_id = _text(str(payload.get("instruction_id") or ""))
        request = payload.get("request")
        if (instruction_id and isinstance(request, Mapping) and _text(
                payload.get("operation")).lower() in (
                    "create", "recovered_create")):
            latest[instruction_id] = {"request": request, "symbols": [],
                                      "cycle_id": payload.get("cycle_id")}
    for payload in events:
        entry = latest.get(_text(str(payload.get("instruction_id") or "")))
        if entry is not None and payload.get("cycle_id") == entry["cycle_id"]:
            for terms in (payload.get("instruction"), payload.get("request")):
                if isinstance(terms, Mapping):
                    entry["symbols"].append(terms.get("symbol"))
    return latest


def live_reservations(
    records: Sequence[Mapping[str, Any]], *, at: datetime,
    statement_date: str | None, rights: Mapping[str, Iterable[str]],
) -> tuple[dict[str, tuple[float, float]], bool]:
    """(per symbol, the fewest and the most call contracts its live
    instructions reserve; whether a live instruction that may sell a call
    names no single symbol) for the live instructions of ``records`` at
    ``at`` (module docstring). An instruction never frees shares before
    its fill reaches a statement, so each reserves at least zero."""
    from .decision_cards import build_decision_cards

    reserved, unattributed, _sells = _card_reservations(
        records, build_decision_cards(records), at=at,
        statement_date=statement_date, rights=rights)
    return reserved, unattributed


def _add(reserved: dict[str, tuple[float, float]], symbol: str,
         fewest: float, most: float) -> None:
    low, high = reserved.get(symbol, (0.0, 0.0))
    reserved[symbol] = (low + max(fewest, 0.0), high + most)


def _card_reservations(
    records: Sequence[Mapping[str, Any]],
    cards: Sequence[Mapping[str, Any]], *, at: datetime,
    statement_date: str | None, rights: Mapping[str, Iterable[str]],
) -> tuple[dict[str, tuple[float, float]], bool, dict[str, int]]:
    """live_reservations over already built cards, plus the transmitted
    instructions per symbol that may be working SELL orders (pending
    reservations subtract them from the observed working orders)."""
    from .decision_cards import staged_instructions

    staged = {}
    for row in staged_instructions(records):
        key = (row["instruction_id"], instruction_epoch(row["creation_time"]))
        staged[key] = row
    creates = _latest_creates(records)
    statement_day = _statement_end(statement_date)
    reserved: dict[str, tuple[float, float]] = {}
    unattributed = False
    transmitted_sells: dict[str, int] = {}
    for card in cards:
        if not card.get("is_open") or card.get("replaced_by"):
            continue
        saved_symbol = _SAVED_CARD.match(_text(card.get("card_id")))
        for row in card.get("instruction_states") or ():
            state = _text(row.get("state"))
            created = _aware(row.get("creation_time"))
            if state in LIVE_EXCLUDED_STATES and not (
                    state == "filled" and created is not None
                    and statement_day is not None
                    and created.date() > statement_day):
                continue
            instruction_id = _text(row.get("instruction_id"))
            entry = staged.get((instruction_id, instruction_epoch(created)))
            fallback = creates.get(instruction_id, {}) if (
                entry is None and created is None) else {}
            entry = entry or {}
            terms = entry.get("terms") or dict(fallback.get("request") or {})
            refs = terms.get("instrument_refs") or {
                "conids": [terms.get("contract_id_ex")],
                "symbols": fallback.get("symbols") or []}
            expiration = _aware(row.get("expiration")) or entry.get(
                "expiration")
            if state != "filled" and expiration is not None and (
                    expiration <= at):
                continue
            contract = row.get("contract") or next(
                (ref for ref in refs.get("conids") or ()
                 if contract_legs(ref, "BUY", 1)), None)
            legs = contract_legs(contract, row.get("side") or terms.get(
                "side"), row.get("quantity") or terms.get("quantity"))
            symbol = _symbol([*(refs.get("symbols") or ()), *(
                [saved_symbol.group(1)] if saved_symbol else [])])
            if (state == "transmitted" and symbol and _text(
                    row.get("side") or terms.get("side")).upper() == "SELL"):
                transmitted_sells[symbol] = transmitted_sells.get(
                    symbol, 0) + 1
            if legs is None:
                fewest, most = 0.0, math.inf
            else:
                fewest, most = _call_range(*call_effect(legs, rights))
            if most <= _EPS:
                continue
            if symbol is None:
                unattributed = True
                continue
            _add(reserved, symbol, fewest, most)
    return reserved, unattributed, transmitted_sells


def pending_reservations(
    records: Sequence[Mapping[str, Any]],
    cards: Sequence[Mapping[str, Any]], *, archives: Any, at: datetime,
    rights: Mapping[str, Iterable[str]],
    transmitted_sells: Mapping[str, int],
) -> tuple[dict[str, tuple[float, float]], bool, list[dict[str, Any]]]:
    """Call contracts reserved by what no card holds yet (evolution review
    2026-10-28, rank 4; read side only, admission never calls it):

    * creates of refused or pending candidates (``instruction_chain.
      unlisted_creates``): a failed or unlanded publication still saved
      the draft in IBKR. Left out once an accepted saved-instructions read
      after its creation no longer lists it and the latest accepted orders
      read since shows no working order on its symbol;
    * working SELL orders of the latest accepted account-orders read of
      the last day beyond the transmitted SELL instructions the cards hold
      on that symbol: IBKR's orders read names no contract, so each such
      order may sell a call (fewest 0, most its quantity).

    Returns (per symbol fewest and most, unattributed, the rows used)."""
    from .decision_cards import (
        _ENDED_ORDER_STATUSES, _accepted_order_reads,
        _accepted_saved_instruction_reads, _order_status,
    )
    from .instruction_chain import PENDING_LOOKBACK, epoch_of, unlisted_creates

    known = [
        epoch_of(row.get("instruction_id"), row.get("creation_time"),
                 row.get("contract"))
        for card in cards for row in card.get("instruction_states") or ()
    ]
    reads = _accepted_saved_instruction_reads(records)
    order_reads = _accepted_order_reads(records)
    reserved: dict[str, tuple[float, float]] = {}
    unattributed = False
    used: list[dict[str, Any]] = []
    effects = archives.since(at - PENDING_LOOKBACK) if archives else []
    for row in unlisted_creates(effects, known=known, at=at):
        created = _aware(row.get("creation_epoch"))
        if created is not None and row["instruction_id"]:
            later = [read for read in reads
                     if read["at"] is not None and read["at"] > created]
            orders = [read for read in order_reads if read["at"] > created]
            if later and not any(
                    _text(str(item.get("id") or item.get("instruction_id")
                              or "")) == row["instruction_id"]
                    for item in later[-1]["rows"]) and not (
                    orders and any(
                        _order_status(order) not in _ENDED_ORDER_STATUSES
                        and _text(order.get("symbol")).upper()
                        == _text(row.get("symbol")).upper()
                        for order in orders[-1]["orders"])):
                continue
        legs = contract_legs(row["contract"], row["side"], row["quantity"])
        fewest, most = ((0.0, math.inf) if legs is None
                        else _call_range(*call_effect(legs, rights)))
        if most <= _EPS:
            continue
        symbol = _symbol([row.get("symbol")])
        used.append({**row, "reserves": "call"})
        if symbol is None:
            unattributed = True
            continue
        _add(reserved, symbol, fewest, most)
    latest = order_reads[-1] if order_reads else None
    if latest is not None and timedelta(0) <= at - latest["at"] <= (
            timedelta(days=1)):
        working: dict[str, list[float]] = {}
        for order in latest["orders"]:
            symbol = _symbol([order.get("symbol")])
            if (symbol and _text(order.get("side")).upper() == "SELL"
                    and _order_status(order) not in _ENDED_ORDER_STATUSES):
                working.setdefault(symbol, []).append(
                    _number(order.get("quantity")) or math.inf)
        for symbol, quantities in working.items():
            # The largest orders stay reserved: which ones the cards'
            # transmitted instructions are is not known.
            excess = sorted(quantities)[transmitted_sells.get(symbol, 0):]
            if excess:
                _add(reserved, symbol, 0.0, sum(excess))
                used.append({"symbol": symbol, "working_orders": len(excess),
                             "cycle_id": latest["cycle_id"],
                             "reserves": "call_or_put"})
    return reserved, unattributed, used


def _bounded(
    records: Sequence[Mapping[str, Any]], as_of: datetime,
) -> list[Mapping[str, Any]]:
    bounded = []
    for record in records:
        if not isinstance(record, Mapping):
            continue
        created = _aware(record.get("created_at"))
        if created is not None and created <= as_of:
            bounded.append(record)
    return bounded


def _verdict(
    capacity: Mapping[str, Any], symbol: str, fewest: float, most: float,
    *, unattributed: bool = False,
) -> str:
    """``covered`` when the free shares cover even the most call contracts,
    ``short`` when they miss even the fewest, a problem word, else
    ``unknown``. A name the snapshot does not hold has no free shares."""
    row = capacity["underlyings"].get(symbol)
    if row is not None and row.get("problem"):
        return row["problem"]
    free = row["free_shares"] if row is not None else 0.0
    if free - STANDARD_LOT_SHARES * fewest < -_EPS:
        return SHORT
    if not unattributed and free - STANDARD_LOT_SHARES * most >= -_EPS:
        return COVERED
    return UNKNOWN


# ---------------------------------------------------------------------------
# NEXT_RUN (read side)
# ---------------------------------------------------------------------------

def call_coverage_summary(
    records: Sequence[Mapping[str, Any]], *, state_dir: Path | None,
    now: datetime, archives: Any = None,
) -> dict[str, Any] | None:
    """``{"statement_date", "underlyings": {SYMBOL: word}}`` for the book
    feed's statement date (``work_order`` publishes it only while that feed
    is ok, fresh and current), or None without the private sidecar. A word
    says whether one more standard call contract is covered. With
    ``archives`` (``instruction_chain.CandidateArchives``) the drafts of
    refused and pending candidates and unlinked working orders reserve too
    (``pending_reservations``), so a second call on the same shares is not
    covered before the first one's publication lands."""
    from .decision_cards import build_decision_cards

    if state_dir is None:
        return None
    statement = book_feed_summary(records)["book_feed"].get("statement_date")
    capacity = load_capacity(state_dir, statement)
    if capacity is None:
        return None
    rights = _merge_rights(journal_rights(records), _capacity_rights(capacity))
    cards = build_decision_cards(records)
    reserved, unattributed, sells = _card_reservations(
        records, cards, at=now, statement_date=statement, rights=rights)
    if archives is not None:
        extra, extra_unattributed, _used = pending_reservations(
            records, cards, archives=archives, at=now, rights=rights,
            transmitted_sells=sells)
        for symbol, (fewest, most) in extra.items():
            _add(reserved, symbol, fewest, most)
        unattributed = unattributed or extra_unattributed
    words: dict[str, str] = {}
    for symbol in sorted({*capacity["underlyings"], *reserved}):
        fewest, most = reserved.get(symbol, (0.0, 0.0))
        word = _verdict(capacity, symbol, fewest + 1, most + 1,
                        unattributed=unattributed)
        words[symbol] = word if word in CALL_COVERAGE_WORDS else UNKNOWN
    return {"statement_date": statement, "underlyings": words}


# ---------------------------------------------------------------------------
# Admission backstop
# ---------------------------------------------------------------------------

def _listed_symbols(data: Mapping[str, Any], instruction_id: str) -> list:
    """Symbols the cycle's own saved listing gives this instruction id."""
    from .put_cash_coverage_cutover import _mappings

    values = []
    for row in _mappings(data.get("order_instruction_activity")):
        if any(_text(str(row.get(key) or "")) == instruction_id
               for key in _ROW_ID_KEYS):
            values.extend(row.get(key) for key in _SYMBOL_KEYS
                          if isinstance(row.get(key), str))
    return values


def _evidence_symbols(data: Mapping[str, Any], conids: set[str]) -> list:
    from .put_cash_coverage_cutover import (
        _EVIDENCE_SECTIONS, _conid, _mappings, _terms, _terms_conid,
    )

    values = []
    for section in _EVIDENCE_SECTIONS:
        for row in _mappings(data.get(section)):
            ids = {_terms_conid(_terms(row)), _conid(row.get(
                "call_contract_id")), _conid(row.get("put_contract_id"))}
            if ids & conids:
                values.extend(row.get(key) for key in _SYMBOL_KEYS
                              if isinstance(row.get(key), str))
    return values


def new_call_sales(
    data: Any, records: Sequence[Mapping[str, Any]] = (),
    rights: Mapping[str, Iterable[str]] | None = None,
) -> list[dict[str, Any]]:
    """Per verified create of the cycle (activity order): instruction id,
    symbol (or None), net call contracts sold and net SELL contracts of
    unreadable right (None: the contract does not read). Recreates and
    single SELLs the host calls a close are omitted."""
    from .instruction_run_leniency import verified_instruction_creates
    from .put_cash_coverage_cutover import (
        _closing, _cycle_as_of, _evidence_kinds, _host_terms, _kind,
        _terms, _terms_conid,
    )

    if not isinstance(data, Mapping):
        return []
    activity = data.get("order_instruction_activity")
    verified = verified_instruction_creates(data)
    if not isinstance(activity, list) or not verified:
        return []
    decision = data.get("decision")
    decision = decision if isinstance(decision, Mapping) else {}
    instruction = decision.get("instruction")
    instruction = instruction if isinstance(instruction, Mapping) else {}
    named = _text(str(decision.get("ibkr_instruction_id") or ""))
    evidence = _evidence_kinds(data)
    as_of = _cycle_as_of(data)
    from .instruction_evidence_cutover import recreate_create_indexes

    recreated = recreate_create_indexes(
        data, _bounded(records, as_of) if as_of else [])
    found = []
    for index, row in enumerate(activity):
        instruction_id = next(
            (key for key, create in verified.items() if create is row), None)
        request = row.get("request") if isinstance(row, Mapping) else None
        if instruction_id is None or not isinstance(request, Mapping):
            continue
        if index in recreated:
            continue
        contract = request.get("contract_id_ex")
        legs = contract_legs(contract, request.get("side"),
                             request.get("quantity"))
        conids = {conid for conid, _, _ in legs or ()}
        host: list[Mapping[str, Any]] = []
        for conid in conids:
            host.extend(_host_terms(decision, instruction_id, conid))
        if legs is not None and len(legs) == 1 and legs[0][1] == "SELL" and any(
                _closing(terms) for terms in host):
            continue
        own = _merge_rights(rights or {}, evidence)
        for terms in host:
            kind = _kind(terms)
            conid = _terms_conid(terms)
            if kind and conid:
                own.setdefault(conid, set()).add(kind)
            if conid and _declares_close(terms):
                own.setdefault(conid, set()).add(CLOSES)
        about_create = named == instruction_id or bool(
            conids & {_terms_conid(_terms(instruction))})
        named_terms = [*([instruction] if about_create else []), *host]
        explicit = [*(terms.get("symbol") for terms in named_terms),
                    *_listed_symbols(data, instruction_id),
                    *_evidence_symbols(data, conids)]
        symbol = _symbol(explicit) if any(map(_text, explicit)) else _symbol(
            terms.get("contract_description") for terms in named_terms)
        if legs is None:
            found.append({"instruction_id": instruction_id,
                          "symbol": symbol, "net_call": 0.0,
                          "net_unknown": None})
            continue
        net_call, net_unknown = call_effect(legs, own)
        if len(legs) == 1 and net_unknown > _EPS:
            # The put backstop flags a single SELL of unreadable right.
            net_unknown = 0.0
        found.append({"instruction_id": instruction_id, "symbol": symbol,
                      "net_call": net_call, "net_unknown": net_unknown})
    return found


def bound_statement(
    records: Sequence[Mapping[str, Any]], as_of: datetime,
) -> str | None:
    """The statement date of the NEXT_RUN the Mac had generated by
    ``as_of`` while its feed was ok, fresh and current, else None."""
    from .work_order import call_coverage_statement

    feeds = [record for record in records
             if record.get("record_type") == FEED_KIND]
    return call_coverage_statement(book_feed_summary(feeds), now=as_of)


def call_coverage_warnings(
    data: Any, records: Sequence[Mapping[str, Any]] = (), *,
    state_dir: Path | None,
) -> list[str]:
    """One warning per create selling a call on a symbol whose coverage
    after the cycle is short or unknown, for a post-cutover cycle; else
    ``[]`` (module docstring)."""
    if not call_coverage_cutover_applies(data):
        return []
    from .put_cash_coverage_cutover import _cycle_as_of

    as_of = _cycle_as_of(data)
    bounded = _bounded(records, as_of)
    statement = capacity = None
    reason = None
    if state_dir is None:
        reason = NO_PRIVATE_BOOK
    else:
        statement = bound_statement(bounded, as_of)
        capacity = load_capacity(state_dir, statement)
        reason = (NO_CURRENT_STATEMENT if statement is None
                  else NO_CAPACITY if capacity is None else None)
    rights = _merge_rights(journal_rights(bounded), _capacity_rights(capacity))
    creates = new_call_sales(data, records, rights)
    per_symbol: dict[str | None, list[float]] = {}
    for create in creates:
        totals = per_symbol.setdefault(create["symbol"], [0.0, 0.0])
        totals[0] += create["net_call"]
        totals[1] += (create["net_unknown"]
                      if create["net_unknown"] is not None else math.inf)
    ranges = {symbol: _call_range(*totals)
              for symbol, totals in per_symbol.items()}
    selling = {symbol for symbol, (_, most) in ranges.items() if most > _EPS}
    if not selling:
        return []
    reserved: dict[str, tuple[float, float]] = {}
    unattributed = False
    if reason is None:
        reserved, unattributed = live_reservations(
            bounded, at=as_of, statement_date=statement, rights=rights)
    verdicts: dict[str | None, str] = {}
    for symbol in selling:
        fewest, most = ranges[symbol]
        if reason is None and symbol is None:
            word = SYMBOL_UNKNOWN
        elif reason is None:
            low, high = reserved.get(symbol, (0.0, 0.0))
            word = _verdict(capacity, symbol, low + max(fewest, 0.0),
                            high + most, unattributed=unattributed)
            if word == SHORT and fewest <= _EPS:
                word = UNKNOWN  # it may sell no call at all
            if word == UNKNOWN:
                word = (CONTRACT_UNREADABLE if per_symbol[symbol][1]
                        == math.inf else RIGHT_UNKNOWN)
        else:
            word = reason
        if word == SHORT:
            verdicts[symbol] = f"{CALL_NOT_COVERED_CODE}:{SHORT}"
        elif word != COVERED:
            verdicts[symbol] = f"{CALL_COVERAGE_UNKNOWN_CODE}:{word}"
    warnings = []
    for create in creates:
        symbol = create["symbol"]
        verdict = verdicts.get(symbol)
        sells = create["net_unknown"] is None or create[
            "net_call"] > _EPS or create["net_unknown"] > _EPS
        if verdict and sells and symbol in selling:
            warnings.append(
                f"{verdict}:{symbol or '-'}:{create['instruction_id']}")
    return sorted(set(warnings))


__all__ = [
    "CALL_COVERAGE_CUTOVER_AT",
    "CALL_COVERAGE_UNKNOWN_CODE",
    "CALL_COVERAGE_WORDS",
    "CALL_FLAG_BY_CODE",
    "CALL_NOT_COVERED_CODE",
    "SHORT_FLAG",
    "UNKNOWN_FLAG",
    "bound_statement",
    "call_coverage_cutover_applies",
    "call_coverage_summary",
    "call_coverage_warnings",
    "capacity_payload",
    "contract_legs",
    "live_reservations",
    "load_capacity",
    "pending_reservations",
    "new_call_sales",
    "private_state_dir",
    "write_capacity",
]
