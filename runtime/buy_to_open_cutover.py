"""Admission backstop for the never-buy-to-open rule (effective-dated).

OPERATOR_PREFERENCES.md "Selling style" and prompts/host-task.md PREMIUM
ENGINE: sell only, never buy an option to open; buying back happens only
inside a roll combo (or to close a position the operator asks to close).
For a cycle whose effective ``as_of`` is strictly after
``BUY_TO_OPEN_CUTOVER_AT``:

  * Every verified IBKR create of the cycle (``order_instruction_activity``:
    a create whose id a later get in the same candidate lists) is checked,
    not only ``decision.ibkr_instruction_id``, and every leg of a combo
    (``0;;;<conid>/<ratio>,...``: a leg is bought when the request side is
    BUY and its ratio positive, or SELL and its ratio negative).
  * A bought contract is an option, shares or unknown from every source the
    cycle holds for it (runtime/put_cash_coverage_cutover.py: the host's
    terms for that conid or create, and the cycle's own option-chain, quote,
    position and saved-listing rows). Any source naming a put or call makes
    it an option; shares on every source that speaks clear it.
  * A bought option (or unknown contract) is closing only when the book
    evidence shows a short of that exact contract: a position row with that
    conid and side ``short`` (or a negative position) in this cycle's own
    portfolio read (``snapshot.positions``, the portfolio evidence row); when
    this read does not list the conid, the latest earlier accepted portfolio
    read journaled by the cycle's as_of that does. The host's labels
    (``BUY_TO_CLOSE``, a ROLL's closing leg) never suffice on their own (desk
    validation round 6, S2): a close the book does not show is not a close.
  * Otherwise admission warns, per bought contract,
    ``buy_to_open_forbidden:<opening|close_unverified|instrument_unknown>:
    <conid>:<instruction id>`` (``close_unverified`` when the host called it
    a close, ``instrument_unknown`` when no source says option or shares).
    QUALITY, nothing dropped, the cycle is never refused: the instruction
    already exists in IBKR, and a refusal would orphan it with no record of
    why it must not be transmitted.
  * Read side: the decision card holding the epoch that cycle created shows
    ``transmit_flag`` ``TRANSMIT_FLAG`` on that instruction's state and on
    the card (FEEDBACK decision_cards, NEXT_RUN open_cards, the private
    digest), and FEEDBACK guidance asks the host to delete it in its next run.

Pre-cutover cycles keep today's rules byte for byte (no code, no card field,
no shadow warning): every pass re-admits history that is not finalized yet,
so the gate reads the cycle's own ``as_of``, never the wall clock, and a
journal record appended after ``as_of`` never changes the outcome. The
module global is read at call time so tests can patch it.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Iterator, Mapping, Sequence

from .cutover_activation import revision_active
from .decision_rules import parse_leg
from .instruction_run_leniency import _is_combo, verified_instruction_creates
from .put_cash_coverage_cutover import (
    _EVIDENCE_SECTIONS, NOT_OPTION, TRANSMIT_FLAG_KEY, _aware, _bounded,
    _conid, _cycle_as_of, _evidence_kinds, _host_terms, _kind, _mappings,
    _terms, _terms_conid, _text,
)

BUY_TO_OPEN_CUTOVER_AT = "2026-10-31T00:00:00Z"
BUY_TO_OPEN_CODE = "buy_to_open_forbidden"
OPENING = "opening"
CLOSE_UNVERIFIED = "close_unverified"
INSTRUMENT_UNKNOWN = "instrument_unknown"
TRANSMIT_FLAG = (
    "buy not shown to close a short in the book: never buy an option to "
    "open, do not transmit; withdraw it"
)
FLAG_BY_CODE = {BUY_TO_OPEN_CODE: TRANSMIT_FLAG}
SHORT = "short"
LONG = "long"
OPTION = "OPTION"
_SIZE_KEYS = ("position", "quantity", "qty", "contracts")


def buy_to_open_cutover_applies(data: Any) -> bool:
    """True when this cycle's effective as_of is strictly after the cutover.

    A missing, unparseable or naive as_of stays on the pre-cutover side.
    """
    observed = _cycle_as_of(data)
    cutover = _aware(BUY_TO_OPEN_CUTOVER_AT)
    return (observed is not None and cutover is not None and observed > cutover
            and revision_active("buy_to_open", observed, BUY_TO_OPEN_CUTOVER_AT))


def _bought_conids(request: Mapping[str, Any]) -> list[str]:
    """Conids this create buys: the contract of a single BUY, or each combo
    leg bought (``""`` for a leg or contract whose conid does not parse)."""
    side = _text(request.get("side")).upper()
    contract = _text(str(request.get("contract_id_ex") or ""))
    if not _is_combo(contract):
        return [_terms_conid(request)] if side == "BUY" else []
    bought = []
    for leg in contract.removeprefix("0;;;").split(","):
        conid_part, _slash, ratio_part = leg.strip().partition("/")
        try:
            ratio = int(ratio_part.strip())
        except ValueError:
            ratio = 0
        if (side == "BUY" and ratio > 0) or (side == "SELL" and ratio < 0):
            bought.append(_conid(conid_part))
    return bought


def _option_conids(data: Mapping[str, Any]) -> set[str]:
    """Conids the cycle's own IBKR reads call an option (an option asset
    class, or a right or expiry in the description), beside the put or call
    ``_evidence_kinds`` reads."""
    found = set()
    for section in (*_EVIDENCE_SECTIONS, "snapshot"):
        for row in _mappings(data.get(section)):
            conid = _terms_conid(row)
            if conid and parse_leg(_terms(row))["option"] is True:
                found.add(conid)
    return found


def _kinds(
    conid: str, host: Sequence[Mapping[str, Any]],
    evidence: Mapping[str, set[str]], options: set[str],
) -> set[str]:
    kinds = set(evidence.get(conid, ())) if conid else set()
    for terms in host:
        kinds.add(_kind(terms) or "")
        if parse_leg(terms)["option"] is True:
            kinds.add(OPTION)
    if conid in options:
        kinds.add(OPTION)
    kinds.discard("")
    return kinds


def _row_side(row: Mapping[str, Any]) -> str | None:
    side = _text(row.get("side")).lower()
    if side in (SHORT, LONG):
        return side
    for key in _SIZE_KEYS:
        value = row.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return SHORT if value < 0 else LONG if value > 0 else None
    return None


def _position_rows(value: Any) -> Iterator[Mapping[str, Any]]:
    """Rows of every ``positions`` list under ``value``."""
    for row in _mappings(value):
        positions = row.get("positions")
        if isinstance(positions, list):
            yield from (item for item in positions if isinstance(item, Mapping))


def _read_sides(snapshot: Any, evidence: Any = ()) -> dict[str, str]:
    """conid -> short or long from one portfolio read. A read listing the
    same conid both ways says long: it cannot prove a short."""
    sides: dict[str, str] = {}
    rows = list(_position_rows({"snapshot": snapshot}))
    for row in evidence or ():
        if (isinstance(row, Mapping)
                and _text(row.get("producer")) == "portfolio"):
            rows.extend(_position_rows(row))
    for row in rows:
        conid = _terms_conid(row)
        side = _row_side(row)
        if conid and side and sides.get(conid) != LONG:
            sides[conid] = side
    return sides


def _prior_sides(
    records: Sequence[Mapping[str, Any]],
) -> list[dict[str, str]]:
    """Earlier accepted portfolio reads (a portfolio cycle_stage journaled
    before its cycle's receipt), newest first."""
    receipts: dict[str, int] = {}
    for position, record in enumerate(records):
        payload = record.get("payload")
        if (record.get("record_type") == "cycle_receipt"
                and isinstance(payload, Mapping)):
            cycle_id = _text(payload.get("cycle_id"))
            if cycle_id:
                receipts.setdefault(cycle_id, position)
    reads = []
    for position, record in enumerate(records):
        payload = record.get("payload")
        if (record.get("record_type") != "cycle_stage"
                or not isinstance(payload, Mapping)
                or _text(payload.get("stage_id")) != "portfolio"
                or position >= receipts.get(
                    _text(payload.get("cycle_id")), -1)):
            continue
        output = payload.get("output")
        if isinstance(output, Mapping):
            reads.append((receipts[_text(payload.get("cycle_id"))],
                          _read_sides(output.get("snapshot"))))
    return [sides for _position, sides in sorted(
        reads, key=lambda item: item[0], reverse=True)]


def _host_says_close(terms: Mapping[str, Any]) -> bool:
    action = _text(terms.get("action")).upper()
    return parse_leg(terms)["role"] == "close" or action == "BTC"


def opening_buys(
    data: Any, records: Sequence[Mapping[str, Any]] = (),
) -> list[tuple[str, str, str]]:
    """``(instruction id, conid, detail)`` for every option (or unknown
    contract) a verified create of this cycle buys without a short of that
    contract in the book evidence (module docstring), in activity order."""
    if not isinstance(data, Mapping):
        return []
    activity = data.get("order_instruction_activity")
    verified = verified_instruction_creates(data)
    if not isinstance(activity, list) or not verified:
        return []
    decision = data.get("decision")
    decision = decision if isinstance(decision, Mapping) else {}
    evidence: dict[str, set[str]] | None = None
    options: set[str] = set()
    own: dict[str, str] = {}
    prior: list[dict[str, str]] | None = None
    found: list[tuple[str, str, str]] = []
    for row in activity:
        instruction_id = next(
            (key for key, create in verified.items() if create is row), None)
        request = row.get("request") if isinstance(row, Mapping) else None
        if instruction_id is None or not isinstance(request, Mapping):
            continue
        for conid in _bought_conids(request):
            if evidence is None:
                evidence = _evidence_kinds(data)
                options = _option_conids(data)
                own = _read_sides(data.get("snapshot"),
                                  data.get("evidence_calls"))
            host = _host_terms(decision, instruction_id, conid)
            kinds = _kinds(conid, host, evidence, options)
            if kinds == {NOT_OPTION}:
                continue
            side = own.get(conid) if conid else None
            if side is None and conid:
                if prior is None:
                    prior = _prior_sides(
                        _bounded(records, _cycle_as_of(data)))
                side = next((read[conid] for read in prior if conid in read),
                            None)
            if side == SHORT:
                continue
            detail = (
                CLOSE_UNVERIFIED if any(map(_host_says_close, host))
                else OPENING if kinds - {NOT_OPTION}
                else INSTRUMENT_UNKNOWN
            )
            found.append((instruction_id, conid or "unknown", detail))
    return found


def buy_to_open_errors(
    data: Any, records: Sequence[Mapping[str, Any]] = (),
) -> list[str]:
    """One ``buy_to_open_forbidden`` warning per option bought without a
    short of that contract in the book, for a post-cutover cycle; else
    ``[]``."""
    if not buy_to_open_cutover_applies(data):
        return []
    return [
        f"{BUY_TO_OPEN_CODE}:{detail}:{conid}:{instruction_id}"
        for instruction_id, conid, detail in opening_buys(data, records)
    ]


def flagged_instructions(receipt: Any) -> dict[str, str]:
    """IBKR id -> ``transmit_flag`` text, from a cycle receipt's admission
    warnings."""
    warnings = (receipt.get("admission_warnings")
                if isinstance(receipt, Mapping) else None)
    flagged: dict[str, str] = {}
    for warning in warnings or ():
        parts = str(warning).split(":", 3)
        if len(parts) == 4 and parts[0] == BUY_TO_OPEN_CODE and parts[3]:
            flagged[parts[3].strip()] = TRANSMIT_FLAG
    return flagged


__all__ = [
    "BUY_TO_OPEN_CODE",
    "BUY_TO_OPEN_CUTOVER_AT",
    "FLAG_BY_CODE",
    "TRANSMIT_FLAG",
    "TRANSMIT_FLAG_KEY",
    "buy_to_open_cutover_applies",
    "buy_to_open_errors",
    "flagged_instructions",
    "opening_buys",
]
