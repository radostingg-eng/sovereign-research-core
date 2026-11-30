"""Admission backstop for the put cash-coverage rule (effective-dated).

prompts/host-task.md PREMIUM ENGINE: while NEXT_RUN
``book_feed.put_cash_coverage`` (the Mac's check that the cash and T-bills of
the operator's statement cover the assignment cash of every short put) is
``short`` or ``unknown``, the host stages no new short put, and every new
short put says ``cash coverage: covered per Mac check``. For a cycle whose
effective ``as_of`` is strictly after ``PUT_CASH_COVERAGE_CUTOVER_AT``:

  * Every verified single-contract SELL create of the cycle is checked
    (``order_instruction_activity``: a create whose id a later get in the
    same candidate lists, whose request is one contract, side ``SELL``),
    not only ``decision.ibkr_instruction_id``; a create a valid B8
    ``recreate`` expiry decision binds re-stages an existing instruction and
    is not. Its right comes from every source the cycle holds for that
    contract: the host's terms (``decision.instruction`` when its id or
    contract is this create's, or a decision leg on the same contract:
    ``right``, the contract description, an explicit asset class or a
    shares/stock word) and the cycle's own IBKR evidence for the conid
    (option-chain ``put_contract_id``/``call_contract_id`` rows, position,
    quote or saved-listing rows carrying the conid and a description, right
    or asset class). Any source naming a put makes it a put; a call or a
    non-option on every source that speaks clears it; a bare symbol (the
    saved listing has no right) speaks for neither. A create the host's
    terms call a close (``SELL_TO_CLOSE``, ``STC``) is not a new short put;
    any other action word (``SELL``, ``SELL_OPEN``, ``WRITE``) is opening.
  * It is clean only when the NEXT_RUN it consumed said ``covered`` and
    ``decision.instruction.rationale_one_line`` contains the phrase (case and
    spacing aside). Otherwise admission warns, per create,
    ``put_cash_coverage_violation:<word>:<phrase_present|phrase_missing>:
    <instruction id>`` for a put and ``put_cash_coverage_right_unknown:``
    with the same detail for a SELL whose right no source reads (QUALITY,
    nothing dropped, the cycle is never refused: the instruction already
    exists in IBKR, and a refusal would orphan it with no record of why it
    must not be transmitted).
  * Read side: the decision card holding the epoch that cycle created shows
    ``transmit_flag`` on that instruction's state and on the card (FEEDBACK
    decision_cards, NEXT_RUN open_cards, the private digest):
    ``TRANSMIT_FLAG`` for a put, ``RIGHT_UNKNOWN_FLAG`` for an unreadable
    right. FEEDBACK guidance tells the host to delete it in its next run
    unless coverage became ``covered`` (or, for an unreadable right, unless
    it is not a put, which it then says).

The consumed NEXT_RUN: the host input names no NEXT_RUN version, so the cycle
is bound the way worker leads bind to the projection they used
(``worker_research_dispositions._published_projection_items``): to what the
Mac had journaled no later than the cycle's own ``as_of``. The word is
``work_order.put_cash_coverage_word`` over the ``book_feed`` and
``book_put_cash_coverage`` records whose ``created_at`` is at or before
``as_of``, evaluated at ``as_of``: the latest NEXT_RUN generated at or before
``as_of`` from the same journal. It is the primary writer's word (a fallback
writer has no private book and always says ``unknown``), so it never reads
``covered`` unless the Mac's own check of a current statement did.

Pre-cutover cycles keep today's rules byte for byte (no code, no card field):
every pass re-admits history that is not finalized yet, so the gate reads the
cycle's own ``as_of``, never the wall clock, and a journal record appended
after ``as_of`` never changes the outcome. The warning changes no input data,
so re-persisting a post-cutover cycle cannot raise a ``*_payload_mismatch``.
The module global is read at call time so tests can patch it.
"""
from __future__ import annotations

from datetime import datetime
import re
from typing import Any, Iterator, Mapping, Sequence

from .book_events import (
    COVERAGE_KIND, COVERAGE_UNKNOWN, FEED_KIND, book_feed_summary,
)
from .call_coverage import CALL_FLAG_BY_CODE
from .decision_rules import (
    _ASSET_FIELDS, _NON_OPTION_ASSETS, instruction_legs, parse_leg,
)
from .instruction_run_leniency import _is_combo, verified_instruction_creates
from .cutover_activation import revision_active
from .timestamps import effective_as_of, parse_iso_timestamp

PUT_CASH_COVERAGE_CUTOVER_AT = "2026-10-31T00:00:00Z"
PUT_CASH_COVERAGE_VIOLATION_CODE = "put_cash_coverage_violation"
PUT_CASH_COVERAGE_RIGHT_UNKNOWN_CODE = "put_cash_coverage_right_unknown"
COVERED_PHRASE = "cash coverage: covered per Mac check"
COVERED = "covered"
TRANSMIT_FLAG_KEY = "transmit_flag"
TRANSMIT_FLAG = "staged against the cash-coverage rule: do not transmit"
RIGHT_UNKNOWN_FLAG = (
    "put or call unreadable, staged without a covered cash-coverage check: "
    "do not transmit until checked"
)
FLAG_BY_CODE = {
    PUT_CASH_COVERAGE_VIOLATION_CODE: TRANSMIT_FLAG,
    PUT_CASH_COVERAGE_RIGHT_UNKNOWN_CODE: RIGHT_UNKNOWN_FLAG,
    # Covered calls (runtime/call_coverage.py): same card and digest path.
    **CALL_FLAG_BY_CODE,
}
PUT = "PUT"
CALL = "CALL"
NOT_OPTION = "NOT_OPTION"
RIGHT_UNKNOWN = "RIGHT_UNKNOWN"
_CODE_BY_KIND = {
    PUT: PUT_CASH_COVERAGE_VIOLATION_CODE,
    RIGHT_UNKNOWN: PUT_CASH_COVERAGE_RIGHT_UNKNOWN_CODE,
}
# Sections holding the cycle's own IBKR reads (chain, quotes, positions,
# the saved listing); host prose sections are not walked.
_EVIDENCE_SECTIONS = (
    "research", "evidence_calls", "market_scout_report",
    "order_instruction_activity", "order_instructions",
)
_CONID_KEYS = ("contract_id_ex", "contract_id", "conid", "conId", "con_id")
_SHARES_WORD = re.compile(r"\b(SHARES?|STOCKS?|COMMON|ETFS?)\b")
_CLOSE_ACTIONS = frozenset({"STC"})


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _aware(value: Any) -> datetime | None:
    parsed = parse_iso_timestamp(value) if isinstance(value, str) else None
    if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed


def _cycle_as_of(data: Any) -> datetime | None:
    return _aware(effective_as_of(data)) if isinstance(data, Mapping) else None


def put_cash_coverage_cutover_applies(data: Any) -> bool:
    """True when this cycle's effective as_of is strictly after the cutover.

    A missing, unparseable or naive as_of stays on the pre-cutover side.
    """
    observed = _cycle_as_of(data)
    cutover = _aware(PUT_CASH_COVERAGE_CUTOVER_AT)
    return (observed is not None and cutover is not None and observed > cutover
            and revision_active("put_cash_coverage", observed,
                                PUT_CASH_COVERAGE_CUTOVER_AT))


def _conid(value: Any) -> str:
    """The IBKR conid of ``123@SMART``, ``123`` or 123; ``""`` for a combo
    or anything else."""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return ""
    head = str(value).strip().split("@", 1)[0].strip()
    return head if head.isdigit() else ""


def _terms(value: Mapping[str, Any]) -> dict[str, Any]:
    terms = dict(value)
    if not _text(terms.get("contract_description")) and _text(
            terms.get("instrument")):
        terms["contract_description"] = terms["instrument"]
    return terms


def _terms_conid(terms: Mapping[str, Any]) -> str:
    return next(filter(None, (_conid(terms.get(key)) for key in _CONID_KEYS)),
                "")


def _kind(terms: Mapping[str, Any]) -> str | None:
    """PUT, CALL or NOT_OPTION when these terms say so, else ``None``. A
    bare symbol ("XYZ", the saved listing's only word) says neither."""
    leg = parse_leg(terms)
    if leg["right"] in (PUT, CALL):
        return leg["right"]
    if leg["right_ambiguous"]:
        return None
    asset = next((_text(terms.get(field)).upper() for field in _ASSET_FIELDS
                  if _text(terms.get(field))), "")
    if asset in _NON_OPTION_ASSETS:
        return NOT_OPTION
    description = _text(terms.get("contract_description")
                        or terms.get("description"))
    if leg["option"] is not True and _SHARES_WORD.search(description.upper()):
        return NOT_OPTION
    return None


def _mappings(value: Any) -> Iterator[Mapping[str, Any]]:
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, Mapping):
            yield item
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)


def _evidence_kinds(data: Mapping[str, Any]) -> dict[str, set[str]]:
    """conid -> what the cycle's own IBKR reads say about that contract."""
    kinds: dict[str, set[str]] = {}

    def note(conid: str, kind: str | None) -> None:
        if conid and kind:
            kinds.setdefault(conid, set()).add(kind)

    for section in _EVIDENCE_SECTIONS:
        for row in _mappings(data.get(section)):
            for prefix, kind in (("put", PUT), ("call", CALL)):
                note(_conid(row.get(f"{prefix}_contract_id"))
                     or _conid(row.get(f"{prefix}_contract_id_ex")), kind)
            conid = _terms_conid(row)
            if conid:
                note(conid, _kind(_terms(row)))
    return kinds


def _host_terms(
    decision: Mapping[str, Any], instruction_id: str, conid: str,
) -> list[dict[str, Any]]:
    """The host's terms for one create: ``decision.instruction`` when it is
    a single leg and names this create's id (and no other contract) or this
    contract, and any decision leg on this contract."""
    instruction = decision.get("instruction")
    if not isinstance(instruction, Mapping):
        return []
    found = []
    terms = _terms(instruction)
    own = _terms_conid(terms)
    named = _text(str(decision.get("ibkr_instruction_id") or ""))
    same_contract = bool(own) and own == conid
    by_id = named == instruction_id and (not own or not conid)
    if len(instruction_legs(terms)) == 1 and (same_contract or by_id):
        found.append(terms)
    for leg in instruction.get("legs") or ():
        if (isinstance(leg, Mapping) and conid
                and _terms_conid(leg) == conid):
            found.append(_terms(leg))
    return found


def _closing(terms: Mapping[str, Any]) -> bool:
    """The host's terms call this SELL a close (``SELL_TO_CLOSE``, ``STC``);
    terms whose side is BUY do not describe a SELL create."""
    action = _text(terms.get("action")).upper()
    action = action.replace("-", "_").replace(" ", "_")
    leg = parse_leg(terms)
    return (leg["role"] == "close" or action in _CLOSE_ACTIONS) and (
        leg["side"] != "BUY")


def _bounded(
    records: Sequence[Mapping[str, Any]], as_of: datetime | None,
) -> list[Mapping[str, Any]]:
    bounded = []
    for record in records:
        if not isinstance(record, Mapping) or as_of is None:
            continue
        created = _aware(record.get("created_at"))
        if created is not None and created <= as_of:
            bounded.append(record)
    return bounded


def new_short_sell_creates(
    data: Any, records: Sequence[Mapping[str, Any]] = (),
) -> list[tuple[str, str]]:
    """``(instruction id, PUT | RIGHT_UNKNOWN)`` for every verified
    single-contract SELL create this cycle opened (module docstring), in
    activity order. Calls, non-options, closes and recreates are omitted."""
    if not isinstance(data, Mapping):
        return []
    activity = data.get("order_instruction_activity")
    verified = verified_instruction_creates(data)
    if not isinstance(activity, list) or not verified:
        return []
    decision = data.get("decision")
    decision = decision if isinstance(decision, Mapping) else {}
    recreated: set[int] | None = None
    evidence: dict[str, set[str]] | None = None
    found: list[tuple[str, str]] = []
    for index, row in enumerate(activity):
        instruction_id = next(
            (key for key, create in verified.items() if create is row), None)
        request = row.get("request") if isinstance(row, Mapping) else None
        if (instruction_id is None or not isinstance(request, Mapping)
                or _is_combo(request.get("contract_id_ex"))
                or _text(request.get("side")).upper() != "SELL"):
            continue
        conid = _terms_conid(request)
        host = _host_terms(decision, instruction_id, conid)
        if any(_closing(terms) for terms in host):
            continue
        if recreated is None:
            from .instruction_evidence_cutover import recreate_create_indexes

            recreated = recreate_create_indexes(
                data, _bounded(records, _cycle_as_of(data)))
        if index in recreated:
            continue
        if evidence is None:
            evidence = _evidence_kinds(data)
        kinds = set(evidence.get(conid, ())) if conid else set()
        kinds.update(kind for kind in map(_kind, host) if kind)
        if PUT in kinds:
            found.append((instruction_id, PUT))
        elif not kinds:
            found.append((instruction_id, RIGHT_UNKNOWN))
    return found


def consumed_put_cash_coverage(
    data: Any, records: Sequence[Mapping[str, Any]],
) -> str:
    """``book_feed.put_cash_coverage`` of the latest NEXT_RUN generated at or
    before the cycle's as_of, rebuilt from the journal (module docstring)."""
    from .work_order import put_cash_coverage_word

    as_of = _cycle_as_of(data)
    if as_of is None:
        return COVERAGE_UNKNOWN
    bounded = []
    for record in records:
        if (not isinstance(record, Mapping)
                or record.get("record_type") not in (FEED_KIND, COVERAGE_KIND)):
            continue
        created = _aware(record.get("created_at"))
        if created is not None and created <= as_of:
            bounded.append(record)
    return put_cash_coverage_word(book_feed_summary(bounded), now=as_of)


def _has_covered_phrase(instruction: Any) -> bool:
    line = (_text(instruction.get("rationale_one_line"))
            if isinstance(instruction, Mapping) else "")
    return COVERED_PHRASE.casefold() in " ".join(line.split()).casefold()


def put_cash_coverage_errors(
    data: Any, records: Sequence[Mapping[str, Any]] = (),
) -> list[str]:
    """One ``put_cash_coverage_violation`` (a put) or
    ``put_cash_coverage_right_unknown`` (an unreadable right) warning per
    new short SELL create of a post-cutover cycle that lacks both
    conditions; else ``[]``."""
    if not put_cash_coverage_cutover_applies(data):
        return []
    creates = new_short_sell_creates(data, records)
    if not creates:
        return []
    word = consumed_put_cash_coverage(data, records)
    decision = data.get("decision")
    phrase = _has_covered_phrase(
        decision.get("instruction") if isinstance(decision, Mapping) else None)
    if word == COVERED and phrase:
        return []
    detail = f"{word}:{'phrase_present' if phrase else 'phrase_missing'}"
    return [
        f"{_CODE_BY_KIND[kind]}:{detail}:{instruction_id}"
        for instruction_id, kind in creates
    ]


def keep_flagged_instruction(
    _data: Mapping[str, Any], _parts: list[str],
) -> str | None:
    """Admission quarantine handler: the instruction already exists in IBKR,
    so nothing is dropped; the warning alone flags it."""
    return None


def flagged_instructions(receipt: Any) -> dict[str, str]:
    """IBKR id -> ``transmit_flag`` text, from a cycle receipt's admission
    warnings (a put's flag wins over an unreadable right's)."""
    warnings = (receipt.get("admission_warnings")
                if isinstance(receipt, Mapping) else None)
    flagged: dict[str, str] = {}
    for warning in warnings or ():
        parts = str(warning).split(":", 3)
        flag = FLAG_BY_CODE.get(parts[0]) if len(parts) == 4 else None
        instruction_id = parts[3].strip() if flag else ""
        if instruction_id and flagged.get(instruction_id) != TRANSMIT_FLAG:
            flagged[instruction_id] = flag
    return flagged


def flagged_instruction_ids(receipt: Any) -> frozenset[str]:
    """IBKR ids a cycle receipt's admission warnings flag."""
    return frozenset(flagged_instructions(receipt))


__all__ = [
    "COVERED_PHRASE",
    "FLAG_BY_CODE",
    "PUT_CASH_COVERAGE_CUTOVER_AT",
    "PUT_CASH_COVERAGE_RIGHT_UNKNOWN_CODE",
    "PUT_CASH_COVERAGE_VIOLATION_CODE",
    "RIGHT_UNKNOWN_FLAG",
    "TRANSMIT_FLAG",
    "TRANSMIT_FLAG_KEY",
    "consumed_put_cash_coverage",
    "flagged_instruction_ids",
    "flagged_instructions",
    "keep_flagged_instruction",
    "new_short_sell_creates",
    "put_cash_coverage_cutover_applies",
    "put_cash_coverage_errors",
]
