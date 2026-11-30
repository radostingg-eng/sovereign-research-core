"""Read-only decision episodes with conservative identity and per-leg evidence."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .book_events import fill_observation_states, instruction_epoch
from .instruction_account_match import (
    DERIVED_EVENT_PREFIX,
    Terms,
    cited_matches,
    derived_lifecycle_records,
    instruction_terms,
)
from .instruction_reconciliation import (
    _instruction_id, _normalize_terms, _proposal_creation_time,
)
from .buy_to_open_cutover import (
    flagged_instructions as _buy_to_open_flagged,
)
from .lifecycle import event_from_mapping
from .opportunity_ledger import identity_fingerprint
from .option_payoff import chain_reads, payoff_from_evidence
from .execution_preferences import quote_policy_note
from .call_coverage import SHORT_FLAG as CALL_SHORT_FLAG
from .put_cash_coverage_cutover import (
    RIGHT_UNKNOWN_FLAG, TRANSMIT_FLAG, TRANSMIT_FLAG_KEY,
    flagged_instructions,
)
from .option_tick import CARD_NOTE as OFF_TICK_NOTE, limit_off_tick
from .roll_expiry import expiry_choice
from .rejected_resale import (
    CARD_KEY as RESALE_CARD_KEY, card_note as resale_card_note,
)
from .thesis_required_sale import (
    CARD_KEY as THESIS_CARD_KEY, card_note as thesis_card_note,
    sale_symbol,
)
from .theses import payoff_thesis, version_records
from .timestamps import parse_iso_timestamp

CARD_SCHEMA_VERSION = 2

MAX_CARDS_IN_FEEDBACK = 20
# R8 (#416): 2 KB more for FOLLOW_UP_ROWS, moved here from host-task.md.
MAX_FEEDBACK_BYTES = 34 * 1024
MAX_CARDS_IN_WORK_ORDER = 20
# R8 (#416): the follow-up rows and the roll-leg replacement prompts/
# host-task.md INSTRUCTION FOLLOW-UP used to spell out; the host reads them
# beside the card states they record.
FOLLOW_UP_STATES = (
    "Follow-up rows (instruction_lifecycle_updates, Part B B8), one per "
    "instruction per change the card does not show yet: a matching open "
    "order (its conid, side and quantity) moves instruction_created to "
    "submitted, metadata {ibkr_instruction_id}, evidence [{tool: 'get "
    "account orders', result: that orders row exactly as passed to "
    "buildAccountEvidence, without order_id}]; trades filling every leg on "
    "its side for the whole quantity (a partial fill is not yet executed) "
    "move it to executed (from submitted when recorded), evidence those "
    "trades rows without trade_id. fill_observations match on "
    "instruction_epoch with a trades read covering their statement_date; "
    "executed comes only from the run's own trades read. evidence is "
    "always a list of {tool, result}; states are instruction_created (a "
    "card's staged), approved, submitted, executed, modified, deleted, "
    "closed, expired, rejected and unknown, from_state the card's word in "
    "those terms; no account, order or execution ids, prices or cash; "
    "match on contract, side and quantity, never on symbol alone. Roll "
    "legs saved as separate instructions become one combo in the next roll "
    "run unless replaced_by is set or a leg was transmitted: re-price, "
    "rollCheck with the old leg ids as fifth argument, create the combo "
    "and get, only then delete each old leg once and get again (a failed "
    "delete is reported); activity rows for every call, the final get as "
    "the evidence listing, and for a leg whose card links an accepted "
    "recommendation a deleted row with its cycle in supersedes. "
)
# What a run staging an instruction reads whether or not one is open.
STAGING_ROWS = (
    # R8 (#416): a roll's instruction shape (host-task.md ROLL FORMAT points
    # here); runtime/decision_rules.instruction_legs and
    # option_payoff read the legs and the description.
    "A roll's decision.instruction: action \"ROLL\", symbol, "
    "contract_description \"<SYM> roll: BUY TO CLOSE <expiry> <strike> "
    "<right> / SELL TO OPEN <expiry> <strike> <right>\", quantity, "
    "order_type \"LIMIT\", limit_price, time_in_force \"DAY\", "
    "rationale_one_line, review_condition, rollback_condition, and legs "
    "[BUY_TO_CLOSE leg, SELL_TO_OPEN leg] each with action, "
    "contract_description, contract_id_ex, quantity and the leg "
    "limit_price used for the net; decision.ibkr_instruction_id is the "
    "combo's id. If the combo create errors or times out, get order "
    "instructions: listed, use it; not listed, stage nothing else (keep any "
    "old legs), quote the error and tell the operator the roll can be "
    "entered as one combo in TWS. "
    # R8 (#416): what a flagged SELL card asks of the next run.
    f"A card flagged \"{TRANSMIT_FLAG}\" (a new short put without \"cash "
    "coverage: covered per Mac check\" in its INSTRUCTIONS FOR YOU line and "
    f"rationale_one_line), \"{CALL_SHORT_FLAG}\" (the Mac flags an "
    f"uncovered call) or \"{RIGHT_UNKNOWN_FLAG}\" (put or call unreadable "
    "from contract_description \"<SYM> <expiry> <strike> Put|Call\") is "
    "withdrawn in your next run (B7) unless the reason is gone."
)
FOLLOW_UP_ROWS = FOLLOW_UP_STATES + STAGING_ROWS
# FEEDBACK decision_cards.what_this_means, in the parts runtime/feedback_diet
# gives the host while no instruction exists (DQ10, host FEEDBACK size): the
# head, what a flex_fills row means, and what staging asks; the rest says
# what an instruction card, an open instruction and a follow-up row are.
CARDS_MEANS_HEAD = (
    "Only explicitly linked subjects collapse reaffirmations. "
    "Ambiguous decisions remain cycle-scoped with warnings, so "
    "duplicate collapse is incomplete without durable identity. "
    "All instruction legs must finish before a card closes; "
    "partial or unknown evidence stays open. Approval is not "
    "transmission and saved-draft deletion is not idea rejection. "
    "Inferred dispositions are separate from operator acknowledgment. "
    "A decision card without change_conditions takes next_trigger "
    "from its decision stage's first next_actions line. "
)
CARDS_MEANS_LIFECYCLE = (
    "Saved-instruction cards are IBKR saved instructions seen in "
    "accepted reads with no accepted staging record. A staged or "
    "unknown instruction missing from every later accepted read is "
    "absent_from_listing (first_absent_at, first_absent_cycle_id): "
    "gone from IBKR's saved list, never deleted, transmitted or "
    "filled without their own evidence; a run's delete between an "
    "exact read of it and a read without it is deleted, refused "
    "run or not (destructive_actions names it); a "
    "saved-instruction card closes unverified once a read is past "
    "its expiration. A "
    "transmitted instruction is a working order, not a saved one; it "
    "becomes order_ended_unfilled (order_ended_at, "
    "order_ended_cycle_id, an end state, never a fill) once the "
    "latest accepted account-orders read shows no working order on "
    "its symbol, that cycle read trades, and no filled order, trade "
    "or Flex observation may be it; a later fill reopens it. "
    "next_trigger and instruction_next_step follow these states; "
    "replaced_by names the combo created after roll legs that are "
    "gone with exactly their contracts. Cards with an instruction "
    "not in an end state rank right after needs-action cards, and "
    "open_instructions lists every such instruction even when its "
    "card is not shown; a row with operator_answer is the "
    "operator's confirmation and its record gives the one row it "
    "becomes (a staged one: the B7 delete). "
)
CARDS_MEANS_FLEX = (
    "flex_fill "
    "(candidate, partial, mismatch, ambiguous) is what the "
    "operator's IBKR Flex executions suggest, from the Flex "
    "statement of flex_statement_date; it is a diagnostic "
    "and never changes instruction_lifecycle_state. flex_fills "
    "lists every instruction epoch with one from the last 5 "
    "statement days, its card shown or not, open or ended, with "
    "instruction_state, the card's word for that epoch; IBKR "
    "reuses ids, so match on instruction_epoch. "
)
CARDS_MEANS_PAYOFF = (
    "creator is the "
    "candidate that created the instruction (accepted, refused or "
    "pending; unresolved or ambiguous when no exact create shows "
    "it), never a nearby cycle; open_instructions recommendation_id "
    "is that creator, else the card_id. host_linked_cycle_ids are "
    "other cycles host rows named, unaccepted_reports what refused "
    "runs saw, destructive_actions each delete with its evidence. "
    "chain keeps the operator's opinion, the broker state and the "
    "accounting outcome apart. payoff (SELL_TO_OPEN and ROLL cards, "
    "and their open_instructions rows as one sentence) is arithmetic "
    "from that run's own chain reads: the price the shares are sold "
    "or bought at, its annual rate, risk-neutral market odds from "
    "IV, delta sold and, given the name's thesis version, its "
    "expected value; a roll also weighs keep (which accepts "
    "assignment), roll and close as value per share at the later "
    "expiry, under the thesis and the market, in one line (payoff "
    "alternatives.line), and recommends the roll only when it beats "
    "both (no thesis: only the roll rules and the market); a "
    "BUY_TO_CLOSE card weighs close against keep under the thesis "
    "the same way; it computes and never decides. thesis_check "
    "says a new "
    "sale was admitted without a current recorded thesis cited in "
    "decision.thesis_version_id (withdraw it under B7). "
    "resale_check says a new sale repeats a contract family the "
    "operator rejected and cites no thesis version written after "
    "that rejection. "
)
CARDS_MEANS = (
    CARDS_MEANS_HEAD + CARDS_MEANS_LIFECYCLE + CARDS_MEANS_FLEX
    + CARDS_MEANS_PAYOFF + FOLLOW_UP_STATES + STAGING_ROWS
)
MAX_RATIONALE_CHARS = 160
# Saved instructions of one symbol first read together and created this close
# to the earliest are legs of one staged trade (IBKR saves legs seconds apart).
ROLL_LEG_WINDOW = timedelta(seconds=120)

ALLOWED_DISPOSITIONS = frozenset({"accepted", "deferred", "rejected"})
# operator/instruction_answers.jsonl: what happened to an instruction (gone,
# or still saved and rejected).
INSTRUCTION_ANSWERS = frozenset({"rejected", "deleted", "expired"})
ANSWER_RECORDERS = frozenset({"operator", "agent on the operator's behalf"})
MAX_ANSWER_WORDS_CHARS = 300

# A lifecycle row to rejected (the operator's answer, or IBKR's) ends the
# instruction like deleted or expired.
_TERMINAL_INSTRUCTION_STATES = ("filled", "deleted", "expired", "rejected")
_NON_TERMINAL_INSTRUCTION_STATES = ("transmitted", "staged")
# Derived from IBKR listings only: an epoch that was evidenced as saved (an
# accepted read listed it, or a verified create) and that every later
# conclusive accepted read no longer lists. It replaces staged or unknown,
# never stronger evidence, and is never read as deleted, transmitted or
# filled (desk validation round 2, X1: QWK 100 and 101, deleted by a
# refused run, read as unknown forever).
ABSENT_FROM_LISTING = "absent_from_listing"
_LISTING_REPLACEABLE_STATES = frozenset({"staged", "unknown"})
# Desk validation round 3, L27: a transmitted order that the latest accepted
# account-orders read no longer shows working, with no fill evidence since
# (see _order_end). Derived from reads only: it ends the instruction's card
# but is never filled, and a later fill observation takes it back to
# transmitted.
ORDER_ENDED_UNFILLED = "order_ended_unfilled"
# States that end an instruction on a card (the tracked lifecycle end
# states plus the derived order end).
_CARD_TERMINAL_STATES = frozenset(
    _TERMINAL_INSTRUCTION_STATES + (ORDER_ENDED_UNFILLED,))
# IBKR order statuses (upper case, spaces as underscores) that say the
# order is over; any other status, or none, may still be working.
_ENDED_ORDER_STATUSES = frozenset({
    "CANCELLED", "CANCELED", "API_CANCELLED", "APICANCELLED", "EXPIRED",
    "REJECTED", "REPLACED", "FILLED",
})
_FILLED_ORDER_STATUSES = frozenset({
    "FILLED", "PARTIALLY_FILLED", "PARTIALLYFILLED", "PARTIAL_FILL",
})
_CLEAN_TICKER = re.compile(r"[A-Z][A-Z0-9]{0,5}(?:\.[A-Z0-9]{1,2})?")
# NEXT_RUN and FEEDBACK open_instructions: every instruction of an open card
# whose state is not an end state (desk validation round 3, L20).
MAX_OPEN_INSTRUCTIONS = 30
# Recommendation-level lifecycle outcomes that end an unstaged recommendation.
_RECOMMENDATION_RESOLUTIONS = frozenset({"expired", "deleted", "rejected"})
INSTRUCTION_LIFECYCLE_STATES = frozenset(
    _TERMINAL_INSTRUCTION_STATES + _NON_TERMINAL_INSTRUCTION_STATES
    + ("unknown", "partial", "mixed")
)
# docs/FLEX_DAILY.md slice 2b: the read-side word for an epoch's collapsed
# Flex fill observation. Diagnostic only: it never feeds
# instruction_lifecycle_state, which stays with the host's INSTRUCTION
# FOLLOW-UP rows and other lifecycle evidence.
FLEX_FILL_WORDS = {
    "fill_candidate": "candidate", "partial_candidate": "partial",
    "mismatch": "mismatch", "ambiguous": "ambiguous",
}


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _payload(record: Mapping[str, Any]) -> Mapping[str, Any]:
    payload = record.get("payload")
    return payload if isinstance(payload, Mapping) else {}


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _aware(value: Any) -> datetime | None:
    parsed = parse_iso_timestamp(value)
    if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _one_liner(value: Any) -> str | None:
    text = _text(value)
    if not text:
        return None
    return text[:MAX_RATIONALE_CHARS]


def _decision_stage_outputs(
    records: Sequence[Mapping[str, Any]],
) -> dict[str, Mapping[str, Any]]:
    """The full ``decision`` stage output per cycle (runtime.run_host_cycle
    persists this as a ``cycle_stage`` record; the ``cycle_receipt`` itself
    only carries the stage's metadata, not its content)."""
    outputs: dict[str, Mapping[str, Any]] = {}
    for record in records:
        if record.get("record_type") != "cycle_stage":
            continue
        payload = _payload(record)
        if _text(payload.get("stage_id")) != "decision":
            continue
        cycle_id = _text(payload.get("cycle_id"))
        output = payload.get("output")
        if cycle_id and isinstance(output, Mapping):
            outputs[cycle_id] = output
    return outputs


def _cycle_receipts(
    records: Sequence[Mapping[str, Any]],
) -> dict[str, Mapping[str, Any]]:
    receipts: dict[str, Mapping[str, Any]] = {}
    for record in records:
        if record.get("record_type") != "cycle_receipt":
            continue
        payload = _payload(record)
        cycle_id = _text(payload.get("cycle_id"))
        if cycle_id:
            receipts[cycle_id] = payload
    return receipts


def _opportunity_touches(
    records: Sequence[Mapping[str, Any]],
) -> tuple[list[tuple[str, str]], dict[str, Mapping[str, Any]]]:
    """``(cycle_id, opportunity_id)`` pairs in journal order, plus the latest
    ``opportunity_event`` payload seen per opportunity_id (for its identity
    and rationale)."""
    touches: list[tuple[str, str]] = []
    latest: dict[str, Mapping[str, Any]] = {}
    for record in records:
        if record.get("record_type") != "opportunity_event":
            continue
        payload = _payload(record)
        cycle_id = _text(payload.get("cycle_id"))
        opportunity_id = _text(payload.get("opportunity_id"))
        if not cycle_id or not opportunity_id:
            continue
        touches.append((cycle_id, opportunity_id))
        latest[opportunity_id] = payload
    return touches, latest


_CREATE_OPERATIONS = frozenset({"create", "recovered_create"})
# Same id spellings run_host_cycle.order_instruction_ids accepts.
_SAVED_ROW_ID_FIELDS = (
    "id", "instruction_id", "order_instruction_id", "order_id", "orderId",
)

# An instruction epoch is one IBKR instruction: IBKR reuses ids once a saved
# instruction is gone, so a bare id is not an identity. Keys are
# (instruction_id, ordinal of that id's epochs in journal order).
EpochKey = tuple[str, int]


def _evidence_cycle(payload: Mapping[str, Any]) -> str:
    return _text(
        payload.get("recommendation_id")
        or payload.get("recovered_from_cycle") or payload.get("cycle_id"))


def _row_instruction_id(row: Mapping[str, Any]) -> str:
    for field in _SAVED_ROW_ID_FIELDS:
        value = row.get(field)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def _row_creation_time(row: Mapping[str, Any]) -> str:
    return _text(row.get("creation_time")) or _text(row.get("created_at"))


def _terms_compatible(left: Mapping[str, Any],
                      right: Mapping[str, Any]) -> bool:
    """Contract, side and quantity must agree wherever both sides carry them."""
    left_conids = set(left["instrument_refs"]["conids"])
    right_conids = set(right["instrument_refs"]["conids"])
    if left_conids and right_conids and not left_conids & right_conids:
        return False
    if left["side"] and right["side"] and left["side"] != right["side"]:
        return False
    if (left["quantity"] is not None and right["quantity"] is not None
            and abs(left["quantity"]) != abs(right["quantity"])):
        return False
    return True


def _accepted_portfolio_snapshots(
    records: Sequence[Mapping[str, Any]],
) -> list[tuple[str, int, datetime | None, Mapping[str, Any]]]:
    """``(cycle_id, receipt position, observed at, snapshot)`` of each
    accepted cycle's portfolio stage, in the order of the cycle_receipts
    that accepted them."""
    receipt_positions: dict[str, int] = {}
    for position, record in enumerate(records):
        if record.get("record_type") == "cycle_receipt":
            cycle_id = _text(_payload(record).get("cycle_id"))
            if cycle_id and cycle_id not in receipt_positions:
                receipt_positions[cycle_id] = position
    stages: dict[str, Mapping[str, Any]] = {}
    for position, record in enumerate(records):
        payload = _payload(record)
        cycle_id = _text(payload.get("cycle_id"))
        if (record.get("record_type") == "cycle_stage"
                and _text(payload.get("stage_id")) == "portfolio"
                and position < receipt_positions.get(cycle_id, -1)):
            stages[cycle_id] = record
    snapshots = []
    for cycle_id, position in sorted(
            receipt_positions.items(), key=lambda item: item[1]):
        record = stages.get(cycle_id)
        if record is None:
            continue
        payload = _payload(record)
        snapshot = _mapping(_mapping(payload.get("output")).get("snapshot"))
        snapshots.append((cycle_id, position, (
            _aware(snapshot.get("as_of"))
            or _aware(payload.get("completed_at"))
            or _aware(record.get("created_at"))), snapshot))
    return snapshots


def _accepted_saved_instruction_reads(
    records: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Accepted cycles' IBKR saved-instruction reads, ordered by the journal
    position of the cycle_receipt that accepted them. A cycle with no
    portfolio stage, or whose snapshot has no order_instructions list, made
    no observation; it is not an empty read."""
    reads: list[dict[str, Any]] = []
    for cycle_id, position, at, snapshot in _accepted_portfolio_snapshots(
            records):
        rows = snapshot.get("order_instructions")
        if not isinstance(rows, list):
            continue
        reads.append({
            "cycle_id": cycle_id, "position": position, "at": at,
            "rows": [row for row in rows if isinstance(row, Mapping)],
        })
    return reads


def _accepted_order_reads(
    records: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Accepted cycles' IBKR account-orders reads (snapshot open_orders, the
    attested account_orders rows) with the same cycle's trades read
    (snapshot trades, None when that cycle has none), in receipt order."""
    reads: list[dict[str, Any]] = []
    for cycle_id, position, at, snapshot in _accepted_portfolio_snapshots(
            records):
        orders = snapshot.get("open_orders")
        if not isinstance(orders, list) or at is None:
            continue
        trades = snapshot.get("trades")
        reads.append({
            "cycle_id": cycle_id, "position": position, "at": at,
            "orders": [row for row in orders if isinstance(row, Mapping)],
            "trades": ([row for row in trades if isinstance(row, Mapping)]
                       if isinstance(trades, list) else None),
        })
    return reads


def _order_status(row: Mapping[str, Any]) -> str:
    return "_".join(_text(row.get("status")).upper().replace(
        "-", " ").split())


def _row_on_symbol(row: Mapping[str, Any], symbol: str) -> bool | None:
    """True when an account order or trade row is on ``symbol``, False when
    it names another ticker, None when its symbol cannot tell (missing, or
    free text without the ticker)."""
    raw = _text(row.get("symbol")).upper()
    if not raw:
        return None
    if raw == symbol:
        return True
    if _CLEAN_TICKER.fullmatch(raw):
        return False
    return True if symbol in re.findall(r"[A-Z0-9.]+", raw) else None


def _order_end(
    order_reads: Sequence[Mapping[str, Any]], symbol: str, *,
    after_position: int, since: datetime | None, flex_word: str | None,
) -> dict[str, Any] | None:
    """Desk validation round 3, L27: a transmitted order is over without a
    fill when the latest accepted account-orders read after its last
    evidence (and after ``since``, its transmission or else its creation)
    shows no order that may be it still working, that same cycle also read
    trades, and no read since shows a filled order or a trade that may be
    it, and Flex has no observation of the epoch. Symbol level on purpose:
    IBKR orders do not expose combo legs, so only the absence of every
    working order on the symbol proves this one is gone. Never filled."""
    symbol = _text(symbol).upper()
    if not symbol or flex_word:
        return None
    since_reads = [read for read in order_reads
                   if since is None or read["at"] >= since]
    later = [read for read in since_reads
             if read["position"] > after_position]
    if not later or later[-1]["trades"] is None:
        return None
    for read in since_reads:
        for row in read["orders"]:
            if (_order_status(row) in _FILLED_ORDER_STATUSES
                    and _row_on_symbol(row, symbol) is not False):
                return None
        for row in read["trades"] or ():
            if _row_on_symbol(row, symbol) is False:
                continue
            at = _aware(row.get("trade_time") or row.get("executed_at")
                        or row.get("time"))
            if at is None or since is None or at >= since:
                return None
    last = later[-1]
    if any(_order_status(row) not in _ENDED_ORDER_STATUSES
           and _row_on_symbol(row, symbol) is not False
           for row in last["orders"]):
        return None
    return {"order_ended_at": last["at"].isoformat(),
            "order_ended_cycle_id": last["cycle_id"]}


def _working_order_read(
    order_reads: Sequence[Mapping[str, Any]], symbol: str, *,
    after_position: int,
) -> Mapping[str, Any] | None:
    """The latest accepted orders read after ``after_position`` listing a
    working order on ``symbol`` (evidence the transmitted order may still
    be working)."""
    symbol = _text(symbol).upper()
    found = None
    for read in order_reads:
        if read["position"] > after_position and any(
                _order_status(row) not in _ENDED_ORDER_STATUSES
                and _row_on_symbol(row, symbol) is True
                for row in read["orders"]):
            found = read
    return found


def _create_creation_time(
    record: Mapping[str, Any], instruction_id: str,
    rows_by_cycle: Mapping[str, Sequence[Mapping[str, Any]]],
) -> str | None:
    """IBKR's creation_time for a verified create: from the proposal or its
    fresh read, else the create result, else the writing cycle's own accepted
    post-state read (the list that verified the create). Never the cycle's
    as_of, which is not an instruction identity."""
    payload = _payload(record)
    raw = _proposal_creation_time(
        {**record, "payload": {**payload, "at": None}}, instruction_id)
    if raw:
        return raw
    result = payload.get("result")
    if isinstance(result, list):
        result = {"order_instructions": result}
    if isinstance(result, Mapping):
        raw = _proposal_creation_time({"payload": {
            "instruction": result, "fresh_get": {"result": result},
        }}, instruction_id)
        if raw:
            return raw
    for row in rows_by_cycle.get(_text(payload.get("cycle_id")), ()):
        if _row_instruction_id(row) == instruction_id:
            return _row_creation_time(row) or None
    return None


def _recommendation_resolutions(
    records: Sequence[Mapping[str, Any]],
) -> dict[str, list[tuple[int, str, datetime | None]]]:
    """Valid lifecycle events that end a recommendation itself (no
    instruction id), keyed by their exact recommendation_id."""
    resolutions: dict[str, list[tuple[int, str, datetime | None]]] = {}
    for position, record in enumerate(records):
        payload = _payload(record)
        if (record.get("record_type") != "lifecycle_event"
                or _instruction_id(payload)):
            continue
        try:
            event = event_from_mapping(payload)
        except (ValueError, TypeError):
            continue
        if event.to_state not in _RECOMMENDATION_RESOLUTIONS:
            continue
        at = _aware(payload.get("at") or event.metadata.get("at")
                    or event.metadata.get("observed_at")
                    or record.get("created_at"))
        resolutions.setdefault(event.recommendation_id, []).append(
            (position, event.to_state, at))
    return resolutions


def _reconciled_fill(payload: Mapping[str, Any]) -> tuple[str, datetime | None]:
    """Reconciliation's 'executed' means trades exist, not necessarily a full fill."""
    submitted = _mapping(_mapping(payload.get("actual_submitted_order")).get("normalized"))
    proposal = _mapping(_mapping(payload.get("frozen_proposal")).get("normalized"))
    target = _normalize_terms(submitted or proposal).get("quantity")
    trades: dict[str, Mapping[str, Any]] = {}
    for row in payload.get("matching_trades") or ():
        if not isinstance(row, Mapping):
            continue
        identity = next((
            _text(row.get(field)) for field in
            ("trade_id", "execution_id", "exec_id", "execId", "id")
            if _text(row.get(field))
        ), json.dumps(row, sort_keys=True))
        normalized = _normalize_terms(row)
        if identity in trades and trades[identity] != normalized:
            return "partial", None
        trades[identity] = normalized
    quantities = [row.get("quantity") for row in trades.values()]
    complete = (
        target is not None and target > 0 and bool(quantities)
        and all(value is not None for value in quantities)
        and sum(abs(Decimal(str(value))) for value in quantities)
        == abs(Decimal(str(target)))
    )
    times = [_aware(row.get("observed_at")) for row in trades.values()]
    at = max(times) if times and all(times) else None
    return ("filled" if complete else "partial"), at


def _evidence_outcome(
    record: Mapping[str, Any], superseded: set[str],
) -> tuple[str | None, Any, dict[str, datetime]]:
    """(instruction state, event time, extra timestamped states) one record
    proves about its exact instruction, or a None state when it proves
    nothing."""
    payload = _payload(record)
    kind = record.get("record_type")
    state = None
    extra_events: dict[str, datetime] = {}
    at = (payload.get("at") or _mapping(payload.get("metadata")).get("at")
          or record.get("created_at"))
    if kind == "order_instruction_event":
        if (payload.get("operation") in _CREATE_OPERATIONS
                and payload.get("verified_present") is True):
            state = "staged"
            if payload.get("operation") == "recovered_create":
                at = _proposal_creation_time(
                    {**record, "payload": {**payload, "at": None}},
                    _instruction_id(payload),
                )
        elif (payload.get("operation") == "delete"
              and payload.get("verified_absent") is True):
            state = "deleted"
    elif kind == "lifecycle_event":
        try:
            event = event_from_mapping(payload)
        except (ValueError, TypeError):
            return None, None, {}
        state = {
            "instruction_created": "staged", "approved": "staged",
            "submitted": "transmitted", "executed": "filled",
            "deleted": "deleted", "expired": "expired",
            "rejected": "rejected", "unknown": "unknown",
        }.get(event.to_state)
        at = (payload.get("at") or event.metadata.get("at")
              or event.metadata.get("observed_at"))
        # Approval is engagement, not another staging or submission event.
        if event.to_state == "approved":
            at = None
    elif kind == "instruction_reconciliation":
        if _text(payload.get("reconciliation_id")) in superseded:
            return None, None, {}
        if payload.get("disagreements"):
            state = "unknown"
        elif payload.get("execution_state") == "executed":
            state, at = _reconciled_fill(payload)
        elif payload.get("submission_state") == "submitted":
            state = "transmitted"
        elif (payload.get("status") == "deleted_saved_only"
              or payload.get("saved_instruction_deleted") is True):
            state = "deleted"
        submitted_at = _aware(_mapping(
            _mapping(payload.get("actual_submitted_order")).get("normalized")
        ).get("observed_at"))
        if (not payload.get("disagreements")
                and payload.get("submission_state") == "submitted"
                and submitted_at is not None):
            extra_events["transmitted"] = submitted_at
        if state == "transmitted":
            at = submitted_at.isoformat() if submitted_at else None
    return state, at, extra_events


def _first_absent_read(
    reads: Sequence[Mapping[str, Any]], instruction_id: str,
    created: datetime | None, start: int,
) -> Mapping[str, Any] | None:
    """The accepted read after journal position ``start`` that began the
    epoch's current absence (the first conclusive read not listing its exact
    id and creation_time, with no later read listing it), else None. A read
    listing the id without a creation_time is inconclusive, the rule
    _saved_instruction_rows uses, and so is a read observed before the
    instruction was created (a cycle accepted out of order)."""
    if created is None:
        return None
    first = None
    for read in reads:
        if read["position"] <= start:
            continue
        listed = inconclusive = False
        for row in read["rows"]:
            if _row_instruction_id(row) != instruction_id:
                continue
            row_created = _aware(_row_creation_time(row))
            if row_created is None:
                inconclusive = True
            elif row_created == created:
                listed = True
        if listed:
            first = None
        elif (not inconclusive and first is None
              and not (read["at"] is not None and read["at"] < created)):
            first = read
    return first


def _listing_state(
    state: str, absent_read: Mapping[str, Any] | None,
) -> tuple[str, dict[str, Any]]:
    """``(state, extra instruction_states fields)``: staged or unknown
    becomes absent_from_listing with the first read that missed it."""
    if absent_read is None or state not in _LISTING_REPLACEABLE_STATES:
        return state, {}
    at = absent_read.get("at")
    return ABSENT_FROM_LISTING, {
        "first_absent_at": at.isoformat() if isinstance(at, datetime) else None,
        "first_absent_cycle_id": absent_read.get("cycle_id"),
    }


def _epoch_absent_read(
    reads: Sequence[Mapping[str, Any]], evidence: Mapping[str, Any],
    key: EpochKey,
) -> Mapping[str, Any] | None:
    """Absence of a verified-created epoch from the reads after its first
    create (None without a create or a creation_time)."""
    starts = [create["position"] for create in evidence["creates_by_id"].get(
        key[0], ()) if create["epoch"] == key]
    if not starts:
        return None
    return _first_absent_read(
        reads, key[0], evidence["epochs"][key]["creation_time"], min(starts))


def _new_track(instruction_id: str, state: str = "unknown") -> dict[str, Any]:
    return {"instruction_id": instruction_id, "state": state, "events": {},
            "history": [], "saved_instruction_deleted": False}


def _advance_track(
    track: dict[str, Any], position: int, state: str, at: Any,
    extra_events: Mapping[str, datetime],
) -> None:
    """Apply one state: filled beats transmitted, and staged or deleted never
    overwrite transmitted, filled, expired, rejected or deleted. Each state
    keeps its earliest timestamp."""
    if state == "deleted":
        track["saved_instruction_deleted"] = True
    prior = track["state"]
    if state not in {"staged", "deleted"} or prior not in {
        "transmitted", "filled", "expired", "rejected", "deleted",
    }:
        if not (prior == "filled" and state == "transmitted"):
            track["state"] = state
    track["history"].append((position, track["state"]))
    events = dict(extra_events)
    parsed = at if isinstance(at, datetime) else _aware(at)
    if parsed is not None and state != "unknown":
        events[state] = parsed
    for observed_state, observed_at in events.items():
        previous = track["events"].get(observed_state)
        if previous is None or observed_at < previous:
            track["events"][observed_state] = observed_at


def _instruction_epochs(
    records: Sequence[Mapping[str, Any]],
    rows_by_cycle: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    claim: Callable[[str, int, datetime | None],
                    tuple[str, datetime] | None] | None = None,
    derived: Mapping[int, Sequence[Mapping[str, Any]]] | None = None,
    saved_terms: Mapping[
        str, Sequence[tuple[tuple[str, datetime], Terms]]] | None = None,
) -> dict[str, Any]:
    """One journal-order pass: exact instruction IDs join lifecycle and
    reconciliation evidence, keyed by instruction epoch.

    A create joins the epoch with its exact (id, creation_time); a create
    without a derivable creation_time joins the id's latest epoch unless that
    epoch is terminal. A create with a creation_time may also adopt the
    latest non-terminal epoch that has none yet when both belong to the same
    cycle (a recovery of that cycle's own create). Evidence joins the epoch
    its cycle created or already reported on; otherwise ``claim`` may hand it
    to an unlinked saved-instruction row (returned under ``claims``), else it
    joins the id's latest epoch so far, else an implicit legacy epoch for
    evidence that precedes every create of the id.

    Desk validation round 9, L52: IBKR reuses ids, so a lifecycle row that
    names its epoch (``metadata.creation_time``) or whose cited account
    rows are one epoch's order or fill (``cited_matches``; unlinked saved
    rows by ``saved_terms``) joins that epoch, the newest such, even when
    the rule above picks another. When that epoch has already ended, the
    row is dropped with an ``instruction_evidence_for_ended_epoch`` warning
    instead of joining a later epoch of the id.

    ``derived`` (instruction_account_match.derived_lifecycle_records, by
    journal index) is the Mac's own reading of an accepted cycle's account
    orders and trades (and its archived runs' proven deletes), visited
    right after that index. It joins only the epoch with its exact id and
    creation_time (or the unlinked saved row ``claim`` hands it to, or the
    one ``saved_terms`` names with that exact identity), never a terminal
    one, and adds no cycle membership, evidence position or warning.
    """
    tracks: dict[EpochKey, dict[str, Any]] = {}
    warnings: dict[str, list[str]] = {}
    members: dict[str, list[EpochKey]] = {}
    epochs: dict[EpochKey, dict[str, Any]] = {}
    by_id: dict[str, list[EpochKey]] = {}
    creates_by_id: dict[str, list[dict[str, Any]]] = {}
    claims: list[dict[str, Any]] = []
    listed_rows: dict[tuple[str, datetime], Mapping[str, Any]] = {}
    for rows in rows_by_cycle.values():
        for row in rows:
            listed_id = _row_instruction_id(row)
            listed_at = _aware(_row_creation_time(row))
            if listed_id and listed_at is not None:
                listed_rows[(listed_id, listed_at)] = row

    def new_epoch(instruction_id: str) -> EpochKey:
        key = (instruction_id, len(by_id.get(instruction_id, ())))
        epochs[key] = {
            "instruction_id": instruction_id, "creation_time": None,
            "creation_time_raw": None, "cycles": set(), "evidence": [],
        }
        by_id.setdefault(instruction_id, []).append(key)
        return key

    def terminal(key: EpochKey) -> bool:
        return (tracks.get(key, {}).get("state")
                in _TERMINAL_INSTRUCTION_STATES)

    def epoch_for_create(instruction_id: str, cycles: set[str],
                         created: datetime | None) -> EpochKey:
        keys = by_id.get(instruction_id, [])
        if created is not None:
            for key in reversed(keys):
                if epochs[key]["creation_time"] == created:
                    return key
        if keys and not terminal(keys[-1]):
            latest = epochs[keys[-1]]
            if created is None or (
                    latest["creation_time"] is None
                    and cycles & latest["cycles"]):
                return keys[-1]
        return new_epoch(instruction_id)

    def usual_target(
        instruction_id: str, cycle_id: str, position: int,
        outcome: tuple[str | None, Any, dict[str, datetime]],
    ) -> tuple[str, Any]:
        keys = by_id.get(instruction_id, [])
        created_by_cycle = [
            create["epoch"] for create in creates_by_id.get(instruction_id, ())
            if cycle_id and cycle_id in create["cycles"]
        ]
        if created_by_cycle:
            return "epoch", created_by_cycle[-1]
        # A cycle whose earlier evidence already joined an epoch (including a
        # legacy one) keeps talking about that instruction, even after another
        # cycle verified-creates the reused id.
        recorded_by_cycle = [
            key for key in keys if cycle_id and cycle_id in epochs[key]["cycles"]
        ]
        if recorded_by_cycle:
            return "epoch", recorded_by_cycle[-1]
        state, at, _extra = outcome
        if claim is not None and state is not None:
            row = claim(instruction_id, position,
                        at if isinstance(at, datetime) else _aware(at))
            if row is not None:
                return "saved", row
        return ("epoch", keys[-1]) if keys else ("new", None)

    def epoch_terms(key: EpochKey) -> Terms | None:
        created = epochs[key]["creation_time"]
        row = listed_rows.get((key[0], created)) if created else None
        terms = instruction_terms(row) if row is not None else None
        for create in reversed(creates_by_id.get(key[0], ())):
            if terms is not None:
                break
            if create["epoch"] == key:
                terms = instruction_terms(create["instruction"], key[0])
        return terms._replace(created=created) if terms is not None else None

    def cited_target(instruction_id: str,
                     payload: Mapping[str, Any]) -> tuple[str, Any] | None:
        created = _aware(_mapping(payload.get("metadata")).get(
            "creation_time"))
        if created is None and cited_matches(payload, []) is None:
            return None
        candidates = [
            ("epoch", key, epochs[key]["creation_time"],
             epoch_terms(key)) for key in by_id.get(instruction_id, ())
        ] + [
            ("saved", identity, identity[1], terms)
            for identity, terms in (saved_terms or {}).get(
                instruction_id, ())
        ]
        chosen = [item for item in candidates
                  if created is not None and item[2] == created]
        if not chosen:
            usable = [item for item in candidates if item[3] is not None]
            chosen = [usable[index] for index in cited_matches(
                payload, [item[3] for item in usable]) or ()]
        if not chosen:
            return None
        kind, target, _created, _terms = max(chosen, key=lambda item: (
            item[2] is not None, item[2].timestamp() if item[2] else 0.0))
        return kind, target

    def ended(target: tuple[str, Any]) -> bool:
        kind, value = target
        if kind == "epoch":
            return terminal(value)
        return any(item["row"] == value
                   and item["state"] in _TERMINAL_INSTRUCTION_STATES
                   for item in claims)

    def epoch_for_evidence(
        instruction_id: str, cycle_id: str, position: int,
        outcome: tuple[str | None, Any, dict[str, datetime]],
        record: Mapping[str, Any],
    ) -> EpochKey | None:
        target = usual_target(instruction_id, cycle_id, position, outcome)
        if record.get("record_type") == "lifecycle_event":
            bound = cited_target(instruction_id, _payload(record))
            if bound is not None and bound != target:
                if ended(bound):
                    if cycle_id:
                        warnings.setdefault(cycle_id, []).append(
                            "instruction_evidence_for_ended_epoch:"
                            f"{instruction_id}")
                    return None
                target = bound
        kind, value = target
        if kind == "saved":
            state, at, extra_events = outcome
            if state is not None:
                claims.append({
                    "row": value, "position": position, "state": state,
                    "at": at, "extra_events": extra_events,
                })
            return None
        return value if kind == "epoch" else new_epoch(instruction_id)

    def add_member(cycle_id: str, key: EpochKey) -> None:
        if cycle_id:
            keys = members.setdefault(cycle_id, [])
            if key not in keys:
                keys.append(key)

    superseded = {
        superseded_id
        for record in records
        if record.get("record_type") == "instruction_reconciliation"
        and (superseded_id := _text(
            _payload(record).get("supersedes_reconciliation_id")))
    }

    def infer(position: int, record: Mapping[str, Any]) -> None:
        payload = _payload(record)
        instruction_id = _instruction_id(payload)
        state, at, extra_events = _evidence_outcome(record, superseded)
        created = _aware(_mapping(payload.get("metadata")).get("creation_time"))
        if not instruction_id or state is None or created is None:
            return
        for key in reversed(by_id.get(instruction_id, ())):
            if epochs[key]["creation_time"] == created:
                if not terminal(key):
                    _advance_track(
                        tracks.setdefault(key, _new_track(instruction_id)),
                        position, state, at, extra_events)
                return
        row = claim(instruction_id, position, _aware(at)) if claim else None
        if row is None and claim is not None and any(
                identity == (instruction_id, created)
                for identity, _terms in (saved_terms or {}).get(
                    instruction_id, ())):
            # It names the unlinked row's exact epoch (L52), as a journal
            # row with that creation_time joins it (cited_target).
            row = (instruction_id, created)
        if row is None or row[1] != created or any(
                item["row"] == row
                and item["state"] in _TERMINAL_INSTRUCTION_STATES
                for item in claims):
            return
        claims.append({"row": row, "position": position, "state": state,
                       "at": at, "extra_events": extra_events})

    for record_index, record in enumerate(records):
        for inferred in (derived or {}).get(record_index - 1, ()):
            infer(record_index - 1, inferred)
        payload = _payload(record)
        kind = record.get("record_type")
        instruction_id = _instruction_id(payload)
        cycle_id = _evidence_cycle(payload)
        outcome = _evidence_outcome(record, superseded)
        state, at, extra_events = outcome
        key: EpochKey | None = None
        if instruction_id and kind == "order_instruction_event":
            if (payload.get("operation") in _CREATE_OPERATIONS
                    and payload.get("verified_present") is True):
                raw = _create_creation_time(
                    record, instruction_id, rows_by_cycle)
                created = _aware(raw)
                writer = _text(payload.get("cycle_id"))
                cycles = {cycle_id, writer} - {""}
                key = epoch_for_create(instruction_id, cycles, created)
                epoch = epochs[key]
                if epoch["creation_time"] is None and created is not None:
                    epoch["creation_time"] = created
                    epoch["creation_time_raw"] = raw
                epoch["cycles"] |= cycles
                instruction = _mapping(payload.get("instruction"))
                creates_by_id.setdefault(instruction_id, []).append({
                    "epoch": key, "position": record_index,
                    "writer": writer, "cycles": cycles, "created": created,
                    "recovered_from": _text(
                        payload.get("recovered_from_cycle")),
                    "instruction": instruction,
                    "terms": _normalize_terms(instruction),
                    "symbol": _text(
                        instruction.get("symbol") or instruction.get("ticker")
                        or instruction.get("instrument")),
                })
                add_member(cycle_id, key)
            elif (payload.get("operation") == "delete"
                  and payload.get("verified_absent") is True):
                key = epoch_for_evidence(
                    instruction_id, cycle_id, record_index, outcome, record)
                if key is None:
                    continue
        elif instruction_id and kind in {
                "lifecycle_event", "instruction_reconciliation"}:
            key = epoch_for_evidence(
                instruction_id, cycle_id, record_index, outcome, record)
            if key is None:
                continue
            if cycle_id:
                epochs[key]["cycles"].add(cycle_id)
            add_member(cycle_id, key)
        if key is not None:
            # Journal positions of every record joined to the epoch, mapped
            # state or not (runtime.real_outcomes reads them).
            epochs[key]["evidence"].append(record_index)
        if state is None:
            continue
        if not instruction_id or key is None:
            if cycle_id:
                warnings.setdefault(cycle_id, []).append(
                    "instruction_evidence_missing_exact_id")
            continue
        _advance_track(
            tracks.setdefault(key, _new_track(instruction_id)),
            record_index, state, at, extra_events)
    for inferred in (derived or {}).get(len(records) - 1, ()):
        infer(len(records) - 1, inferred)
    return {
        "tracks": tracks, "warnings": warnings, "members": members,
        "epochs": epochs, "creates_by_id": creates_by_id, "claims": claims,
    }


def _aggregate_state(
    states: Sequence[str],
) -> tuple[str, bool]:
    if not states:
        return "unknown", False
    complete = all(state in _CARD_TERMINAL_STATES for state in states)
    if len(set(states)) == 1:
        return states[0], complete
    return ("mixed" if complete else "partial"), complete


def _flex_fill(
    fills: Mapping[tuple[str, str], Mapping[str, str]],
    instruction_id: str, created: datetime | None,
) -> str | None:
    epoch = instruction_epoch(created) if created is not None else None
    observed = fills.get((instruction_id, epoch)) if epoch else None
    return FLEX_FILL_WORDS.get(observed["state"]) if observed else None


def _date_flex_fills(
    cards: Sequence[Mapping[str, Any]],
    fills: Mapping[tuple[str, str], Mapping[str, str]],
) -> None:
    """Each instruction state with a flex_fill word gets the statement
    date of its Flex evidence (``flex_statement_date``)."""
    for card in cards:
        for row in card["instruction_states"]:
            if not row.get("flex_fill"):
                continue
            epoch = instruction_epoch(_mapping(row.get("_meta")).get(
                "created") or row.get("creation_time"))
            observed = fills.get((row["instruction_id"], epoch)) \
                if epoch else None
            if observed:
                row["flex_statement_date"] = observed["statement_date"]


def _card_flex_fill(words: Sequence[str | None]) -> str | None:
    """One word per card: a conflict on any leg wins, ``candidate`` needs
    every leg to be one, else ``partial`` once any leg has Flex evidence."""
    seen = [word for word in words if word]
    if not seen:
        return None
    for conflict in ("ambiguous", "mismatch"):
        if conflict in seen:
            return conflict
    if len(seen) == len(words) and set(seen) == {"candidate"}:
        return "candidate"
    return "partial"


def _exact_fingerprint(value: Any) -> str | None:
    try:
        return identity_fingerprint(value)
    except (ValueError, TypeError):
        return None


def _linked_opportunity(
    cycle_id: str, decision: Mapping[str, Any], receipt: Mapping[str, Any],
    opportunities: Mapping[str, Mapping[str, Any]],
    instructions: Sequence[Mapping[str, Any]],
    forecasts: Mapping[str, str],
) -> tuple[str | None, list[str]]:
    selectors: list[set[str]] = []
    for source in (decision, receipt):
        explicit_id = _text(source.get("opportunity_id"))
        if explicit_id:
            selectors.append({explicit_id} if explicit_id in opportunities else set())
        identity = source.get("identity") or source.get("opportunity_identity")
        if identity is not None:
            fingerprint = _exact_fingerprint(identity)
            selectors.append({
                opp_id for opp_id, payload in opportunities.items()
                if fingerprint and _exact_fingerprint(payload.get("identity")) == fingerprint
            })
    forecast_ids = _mapping(decision.get("forecast_assessment")).get("forecast_ids")
    if isinstance(forecast_ids, list):
        linked = {forecasts[item] for item in forecast_ids
                  if isinstance(item, str) and item in forecasts}
        if linked:
            selectors.append(linked if len(linked) == 1 else set())
    has_exact_link = bool(selectors)
    terms = list(instructions)
    if isinstance(decision.get("instruction"), Mapping):
        terms.append(decision["instruction"])
    for instruction in terms:
        instrument = _text(
            instruction.get("instrument") or instruction.get("symbol")
            or instruction.get("ticker")).casefold()
        if instrument:
            selectors.append({
                opp_id for opp_id, payload in opportunities.items()
                if _text(_mapping(payload.get("identity")).get("instrument"))
                .casefold() == instrument
                and (has_exact_link or payload.get("cycle_id") == cycle_id)
            })
    if selectors:
        candidates = set.intersection(*selectors)
        if len(candidates) == 1:
            return next(iter(candidates)), []
    return None, [f"subject_link_unresolved:{cycle_id}"]


def _subject_for_opportunity(payload: Mapping[str, Any],
                             opportunity_id: str) -> str:
    identity = payload.get("identity")
    identity = identity if isinstance(identity, Mapping) else {}
    return (
        _text(identity.get("instrument"))
        or _text(identity.get("thesis_key"))
        or opportunity_id
    )


# ---------------------------------------------------------------------------
# Operator disposition channel: operator/dispositions.jsonl
# ---------------------------------------------------------------------------

def parse_dispositions(text: str) -> tuple[list[dict[str, Any]], list[str]]:
    """Parse the append-only operator disposition log. Pure string-in,
    structure-out: a malformed line is skipped and named in ``warnings``
    rather than raising, so one bad line never loses every disposition after
    it."""
    rows: list[dict[str, Any]] = []
    warnings: list[str] = []
    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError as error:
            warnings.append(f"line {line_number}: invalid_json: {error}")
            continue
        if not isinstance(parsed, Mapping):
            warnings.append(f"line {line_number}: not_an_object")
            continue
        card_id = _text(parsed.get("card_id"))
        disposition = _text(parsed.get("disposition"))
        if not card_id:
            warnings.append(f"line {line_number}: missing_card_id")
            continue
        if disposition not in ALLOWED_DISPOSITIONS:
            warnings.append(
                f"line {line_number}: invalid_disposition:{disposition!r}"
            )
            continue
        at = _aware(parsed.get("at"))
        if at is None:
            warnings.append(f"line {line_number}: invalid_at")
            continue
        changed = parsed.get("changed_my_decision")
        if changed is not None and not isinstance(changed, bool):
            warnings.append(
                f"line {line_number}: invalid_changed_my_decision"
            )
            changed = None
        rows.append({
            "card_id": card_id,
            "disposition": disposition,
            "changed_my_decision": changed,
            "note": _text(parsed.get("note")) or None,
            "at": at.isoformat(),
            "line_number": line_number,
        })
    return rows, warnings


def load_dispositions(
    path: Path | str,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Impure wrapper: read ``operator/dispositions.jsonl`` from disk. A
    missing file is zero dispositions, not an error -- the channel starts
    empty."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return [], []
    except (OSError, UnicodeDecodeError) as error:
        return [], [f"{path}: {type(error).__name__}: {error}"]
    return parse_dispositions(text)


def _explicit_dispositions_by_card(
    dispositions: Sequence[Mapping[str, Any]],
) -> dict[str, Mapping[str, Any]]:
    """The latest explicit line per card_id. The log is append-only, so a
    later line is a correction/update, never a different fact about the
    past."""
    latest: dict[str, Mapping[str, Any]] = {}
    for row in dispositions:
        card_id = _text(row.get("card_id"))
        if (card_id and row.get("disposition") in ALLOWED_DISPOSITIONS
                and _aware(row.get("at")) is not None):
            latest[card_id] = row
    return latest


def _operator_disposition(
    card_id: str,
    explicit_by_card: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    explicit = explicit_by_card.get(card_id)
    if explicit is not None:
        return {
            "disposition": explicit["disposition"],
            "source": "operator_explicit",
            "changed_my_decision": explicit.get("changed_my_decision"),
            "note": explicit.get("note"),
            "at": explicit.get("at"),
        }
    return {
        "disposition": "unknown",
        "source": "none",
        "changed_my_decision": None,
        "note": None,
        "at": None,
    }


# ---------------------------------------------------------------------------
# Operator answers about instructions: operator/instruction_answers.jsonl
# ---------------------------------------------------------------------------

def parse_instruction_answers(
    text: str,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Parse the append-only operator answer log the way
    ``parse_dispositions`` parses dispositions: a malformed line is skipped
    and named in ``warnings``, never raised."""
    rows: list[dict[str, Any]] = []
    warnings: list[str] = []
    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError as error:
            warnings.append(f"line {line_number}: invalid_json: {error}")
            continue
        if not isinstance(parsed, Mapping):
            warnings.append(f"line {line_number}: not_an_object")
            continue
        raw_id = parsed.get("instruction_id")
        instruction_id = (
            str(raw_id) if isinstance(raw_id, int)
            and not isinstance(raw_id, bool) else _text(raw_id))
        answer = _text(parsed.get("answer"))
        words = _text(parsed.get("words"))
        recorded_by = _text(parsed.get("recorded_by"))
        at = _aware(parsed.get("at"))
        if not instruction_id:
            problem = "missing_instruction_id"
        elif answer not in INSTRUCTION_ANSWERS:
            problem = f"invalid_answer:{answer!r}"
        elif not words or len(words) > MAX_ANSWER_WORDS_CHARS:
            problem = "invalid_words"
        elif at is None:
            problem = "invalid_at"
        elif recorded_by not in ANSWER_RECORDERS:
            problem = f"invalid_recorded_by:{recorded_by!r}"
        else:
            rows.append({
                "instruction_id": instruction_id, "answer": answer,
                "words": words, "at": at.isoformat(),
                "recorded_by": recorded_by, "line_number": line_number,
            })
            continue
        warnings.append(f"line {line_number}: {problem}")
    return rows, warnings


def load_instruction_answers(
    path: Path | str,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Impure wrapper: read ``operator/instruction_answers.jsonl``. A
    missing file is zero answers, not an error."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return [], []
    except (OSError, UnicodeDecodeError) as error:
        return [], [f"{path}: {type(error).__name__}: {error}"]
    return parse_instruction_answers(text)


def latest_instruction_answers(
    answers: Sequence[Mapping[str, Any]],
) -> dict[str, Mapping[str, Any]]:
    """The last valid line per instruction id (a later line corrects an
    earlier one)."""
    latest: dict[str, Mapping[str, Any]] = {}
    for row in answers:
        instruction_id = _text(row.get("instruction_id"))
        if (instruction_id and row.get("answer") in INSTRUCTION_ANSWERS
                and _text(row.get("words"))
                and _aware(row.get("at")) is not None):
            latest[instruction_id] = row
    return latest


def operator_answer_for(
    answers_by_id: Mapping[str, Mapping[str, Any]],
    instruction_id: Any, created: Any,
) -> dict[str, str] | None:
    """``{"answer", "words", "at"}`` when the operator answered about this
    instruction id at or after the epoch's creation time (IBKR reuses ids,
    so an older answer never speaks for a later instruction), else None."""
    answer = answers_by_id.get(_text(str(instruction_id or "")))
    if answer is None:
        return None
    at = _aware(answer.get("at"))
    created_at = created if isinstance(created, datetime) else _aware(created)
    if at is None or (created_at is not None and at < created_at):
        return None
    return {"answer": answer["answer"], "words": answer["words"],
            "at": answer["at"]}


# ---------------------------------------------------------------------------
# Pure builder
# ---------------------------------------------------------------------------

def build_decision_cards(
    records: Sequence[Mapping[str, Any]],
    *,
    dispositions: Sequence[Mapping[str, Any]] = (),
    provenance: Any = None,
) -> list[dict[str, Any]]:
    """Build episodes; ambiguous subjects stay cycle-scoped with warnings.
    Saved IBKR instructions that no accepted create explains get their own
    ``saved_instruction`` cards. ``provenance`` (an
    ``instruction_chain.CandidateArchives``) adds each instruction's real
    creator, host links, unaccepted reports and deletes, and the card's
    ``chain`` (see ``_annotate_chain``)."""
    return _build_cards(records, dispositions=dispositions,
                        provenance=provenance)[0]


def cards_for_ledger(
    records: Sequence[Mapping[str, Any]],
    *,
    dispositions: Sequence[Mapping[str, Any]] = (),
    provenance: Any = None,
) -> tuple[list[dict[str, Any]], dict[str, list[str]]]:
    """Every card and each card's cycles in order, the inputs of
    runtime/decision_ledger.py."""
    cards, evidence, _saved = _build_cards(
        records, dispositions=dispositions, provenance=provenance)
    return cards, dict(evidence.get("card_cycles", {}))


def decision_cards_by_cycle(
    records: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    """Decision cards by ``card_id`` and the card of each accepted cycle
    (runtime/belief_updates.py links a belief to the prior card)."""
    records = [record for record in records if isinstance(record, Mapping)]
    cards, evidence, _saved = _build_cards(records)
    by_id = {card["card_id"]: card for card in cards
             if card.get("card_kind") == "decision"}
    of_cycle = {
        cycle_id: card_id
        for card_id, cycle_ids in evidence.get("card_cycles", {}).items()
        for cycle_id in cycle_ids
    }
    return by_id, of_cycle


# ---------------------------------------------------------------------------
# One instruction's state, end and evidence trail (desk validation round 3)
# ---------------------------------------------------------------------------

def _record_cycle(record: Mapping[str, Any]) -> str | None:
    """The accepted cycle that wrote a journal record (its cycle_receipt
    cause), else the cycle its payload names."""
    for ref in record.get("caused_by") or ():
        if isinstance(ref, str) and ref.startswith("cycle-receipt:"):
            return ref.split(":", 1)[1] or None
    payload = _payload(record)
    return _text(payload.get("cycle_id")) or _evidence_cycle(payload) or None


def _latest(*candidates: tuple[int, Any] | None) -> tuple[int, Any] | None:
    found = [item for item in candidates if item is not None]
    return max(found, key=lambda item: item[0]) if found else None


def _track_evidence(
    track: Mapping[str, Any], records: Sequence[Mapping[str, Any]],
) -> tuple[int, Any] | None:
    positions = [position for position, _state in track.get("history", ())]
    if not positions:
        return None
    position = max(positions)
    return position, _record_cycle(records[position])


def _listing_evidence(
    reads: Sequence[Mapping[str, Any]], instruction_id: str,
    created: datetime | None,
) -> tuple[tuple[int, Any] | None, str]:
    """The latest accepted saved-instructions read listing the exact epoch
    (position, cycle), and the symbol a listing gave it."""
    found, symbol = None, ""
    if created is None:
        return found, symbol
    for read in reads:
        for row in read["rows"]:
            if (_row_instruction_id(row) == instruction_id
                    and _aware(_row_creation_time(row)) == created):
                found = (read["position"], read["cycle_id"])
                symbol = _text(row.get("symbol")) or symbol
    return found, symbol


def _transmitted_state(
    state: str, extra: dict[str, Any], terminal_at: datetime | None, *,
    track: Mapping[str, Any], order_reads: Sequence[Mapping[str, Any]],
    symbol: str, created: datetime | None, flex_word: str | None,
    evidence_at: tuple[int, Any] | None,
) -> tuple[str, dict[str, Any], datetime | None, tuple[int, Any] | None]:
    """A transmitted epoch becomes ORDER_ENDED_UNFILLED once _order_end
    proves it; either way the orders read that last spoke about it joins
    its evidence trail."""
    if state != "transmitted":
        return state, extra, terminal_at, evidence_at
    after = evidence_at[0] if evidence_at else -1
    events = _mapping(track.get("events"))
    ended = _order_end(
        order_reads, symbol, after_position=after,
        since=events.get("transmitted") or created, flex_word=flex_word)
    if ended is not None:
        ended_read = next(read for read in reversed(order_reads)
                          if read["cycle_id"] == ended["order_ended_cycle_id"])
        return (ORDER_ENDED_UNFILLED, ended, ended_read["at"],
                _latest(evidence_at, (ended_read["position"],
                                      ended_read["cycle_id"])))
    working = _working_order_read(order_reads, symbol, after_position=after)
    return state, extra, terminal_at, _latest(
        evidence_at,
        (working["position"], working["cycle_id"]) if working else None)


def _epoch_symbol(evidence: Mapping[str, Any], key: EpochKey) -> str:
    return next((create["symbol"] for create in reversed(
        evidence["creates_by_id"].get(key[0], ()))
        if create["epoch"] == key and create["symbol"]), "")


def _epoch_view(
    key: EpochKey, *, records: Sequence[Mapping[str, Any]],
    reads: Sequence[Mapping[str, Any]], evidence: Mapping[str, Any],
    order_reads: Sequence[Mapping[str, Any]],
    fills: Mapping[tuple[str, str], Mapping[str, str]],
) -> dict[str, Any]:
    """A verified-created epoch's card state, its extra instruction_states
    fields, end time, Flex word and the hidden ``_meta`` (symbol, first
    seen, last evidence) open_instructions reads."""
    track = evidence["tracks"].get(key, {})
    tracked = track.get("state", "unknown")
    epoch = evidence["epochs"][key]
    absent = _epoch_absent_read(reads, evidence, key)
    state, extra = _listing_state(tracked, absent)
    terminal_at = _mapping(track.get("events")).get(tracked)
    word = _flex_fill(fills, key[0], epoch["creation_time"])
    listed, listed_symbol = _listing_evidence(
        reads, key[0], epoch["creation_time"])
    symbol = _epoch_symbol(evidence, key) or listed_symbol
    evidence_at = _latest(
        _track_evidence(track, records), listed,
        (absent["position"], absent["cycle_id"]) if absent else None)
    state, extra, terminal_at, evidence_at = _transmitted_state(
        state, extra, terminal_at, track=track, order_reads=order_reads,
        symbol=symbol, created=epoch["creation_time"], flex_word=word,
        evidence_at=evidence_at)
    legs = None
    for create in evidence["creates_by_id"].get(key[0], ()):
        if create["epoch"] == key:
            for ref in create["terms"]["instrument_refs"]["conids"]:
                legs = legs or _leg_conids(ref)
    return {
        "state": state, "extra": extra, "terminal_at": terminal_at,
        "flex_word": word, "evidence_at": evidence_at,
        "meta": {"symbol": symbol.upper() or None,
                 "first_seen_at": epoch["creation_time_raw"],
                 "last_evidence_cycle_id": (
                     evidence_at[1] if evidence_at else None),
                 "legs": legs, "created": epoch["creation_time"]},
    }


# ---------------------------------------------------------------------------
# Card text by instruction state (desk validation round 3, L19)
# ---------------------------------------------------------------------------

_STATE_PHRASES = {
    "staged": "saved in IBKR",
    "transmitted": "transmitted (a working order, no longer saved)",
    "filled": "filled",
    ORDER_ENDED_UNFILLED: "an order that ended without a fill",
    "deleted": "deleted",
    "expired": "expired",
    "rejected": "rejected",
    ABSENT_FROM_LISTING: "gone from IBKR's saved list",
    "unknown": "of unknown state",
}
_ROLL_LEGS_ACTION = (
    "if these are the legs of a roll, the roll run replaces them with one "
    "combo (create and verify it first, then delete the legs), otherwise "
    "reconcile each one; never transmit roll legs separately.")


def _instruction_next_step(
    legs: Sequence[Mapping[str, Any]], *, expiration: Any = None,
    roll_legs: bool = False, replaced_by: Mapping[str, Any] | None = None,
) -> str | None:
    """What to do next about a card's instructions, from their states."""
    if not legs:
        return None
    states = {leg["state"] for leg in legs}
    if replaced_by:
        combo = replaced_by["instruction_id"]
        follow = (f"follow up {combo}." if replaced_by["state"]
                  not in _CARD_TERMINAL_STATES else
                  "nothing is left of these legs; a new roll comes only "
                  "from the roll run's census.")
        return (f"Replaced by combo {combo} ({replaced_by['state']}), whose "
                "legs are exactly these contracts: nothing to stage, "
                f"transmit or recreate; {follow}")
    if states == {"staged"}:
        action = (_ROLL_LEGS_ACTION if roll_legs
                  else "transmit, delete, or let expire.")
        return (f"Reconcile before {expiration}: {action}" if expiration
                else f"Reconcile: {action}")
    if states == {"transmitted"}:
        return ("Transmitted: a working order, no longer a saved "
                "instruction. Follow up its fill or the end of the order (a "
                "DAY order ends with its session) from account orders and "
                "trades; never transmit or recreate it.")
    if states == {ORDER_ENDED_UNFILLED}:
        ended = max(legs, key=lambda leg: str(leg.get("order_ended_at")))
        return ("Order ended without a fill: no working order on its "
                f"symbol in the {ended.get('order_ended_cycle_id')} "
                f"account-orders read ({ended.get('order_ended_at')}) and no "
                "trade or Flex fill since; nothing to do unless a fill "
                "appears.")
    if states <= _CARD_TERMINAL_STATES:
        return f"Done ({', '.join(sorted(states))}): nothing to reconcile."
    if states == {ABSENT_FROM_LISTING}:
        since = min(str(leg.get("first_absent_at") or "?") for leg in legs)
        return (f"Gone from IBKR's saved list since {since}, which is not "
                "proof of a delete, transmission or fill: match an account "
                "order, trade or execution; if IBKR cannot tell, say once "
                "\"gone, cause not visible in IBKR\" and do not ask the "
                "operator; never recreate it.")
    if states == {"unknown"}:
        return ("State unknown: reconcile from this run's saved-instructions, "
                "account orders and trades reads.")
    legs_text = ", ".join(
        f"{leg['instruction_id']} {leg['state']}" for leg in legs)
    return (f"Legs differ ({legs_text}): follow up each leg not yet done "
            "from account orders and trades; never transmit roll legs "
            "separately.")


def _saved_rationale(states: Sequence[str], *, orphan: bool) -> str:
    if set(states) <= {"staged"}:
        return ("Verified staged in IBKR by a cycle without an accepted "
                "receipt; terms come from that create." if orphan else
                "Saved in IBKR without an accepted staging record; terms "
                "come from the saved-instructions read.")
    origin = ("Verified created in IBKR by a cycle without an accepted "
              "receipt (terms from that create)" if orphan else
              "First read in IBKR's saved list without an accepted staging "
              "record (terms from that read)")
    now = ", ".join(dict.fromkeys(
        _STATE_PHRASES.get(state, state) for state in states))
    return f"{origin}; now {now}."


def _instruction_evidence(
    records: Sequence[Mapping[str, Any]], *, provenance: Any = None,
) -> tuple[list[dict[str, Any]], dict[str, Any], list[dict[str, Any]]]:
    """(accepted saved-instruction reads, instruction epochs, saved rows no
    accepted create explains, with the exact-id evidence they claimed).
    ``provenance`` (``instruction_chain.CandidateArchives``) adds the
    archived runs' deletes the account-row derivation must respect, and
    each archived delete with an exact read before and a read back without
    the epoch as a derived lifecycle row to deleted
    (``_archived_deletion_records``), applied after the journal so a
    journal transmission, fill or end state keeps its precedence."""
    reads = _accepted_saved_instruction_reads(records)
    rows_by_cycle = {read["cycle_id"]: read["rows"] for read in reads}
    # L22: orders and fills the Mac matches by contract on its own; L47:
    # each fill once, never a deleted or expired epoch.
    derived = derived_lifecycle_records(
        records, deleted=_deleted_by_archives(provenance))
    archived = _archived_deletion_records(
        records, reads, rows_by_cycle, provenance)
    if archived:
        derived.setdefault(len(records) - 1, []).extend(archived)
    evidence = _instruction_epochs(records, rows_by_cycle, derived=derived)
    saved_rows = _saved_instruction_rows(reads, evidence["creates_by_id"])
    claim = _saved_evidence_claimer(
        saved_rows, reads, evidence["creates_by_id"])
    if claim is not None:
        # Same creates, so the same rows stay unlinked; exact-id evidence that
        # belongs to an unlinked saved row now goes to it, not to a fallback
        # decision epoch (and is counted once).
        saved_terms: dict[str, list[tuple[tuple[str, datetime], Terms]]] = {}
        for entry in saved_rows:
            terms = instruction_terms(entry["row"])
            if entry["linked_epoch"] is None and terms is not None:
                saved_terms.setdefault(entry["identity"][0], []).append((
                    entry["identity"],
                    terms._replace(created=entry["identity"][1])))
        evidence = _instruction_epochs(
            records, rows_by_cycle, claim=claim, derived=derived,
            saved_terms=saved_terms)
        claimed: dict[tuple[str, datetime], list[dict[str, Any]]] = {}
        for item in evidence["claims"]:
            claimed.setdefault(item["row"], []).append(item)
        for entry in saved_rows:
            entry["linked_epoch"] = _linked_create(
                evidence["creates_by_id"], entry["identity"], entry["terms"])
            entry["evidence"] = claimed.get(entry["identity"], [])
    # Each epoch an archived run's proven delete ended, with that run.
    evidence["archived_deletions"] = {
        (record["payload"]["metadata"]["ibkr_instruction_id"],
         _aware(record["payload"]["metadata"]["creation_time"])):
        record["payload"]["metadata"]["read_cycle_id"]
        for record in archived}
    return reads, evidence, saved_rows


def _deleted_at(track: Mapping[str, Any]) -> datetime | None:
    if track.get("state") != "deleted":
        return None
    return _mapping(track.get("events")).get("deleted")


def _track_times(track: Mapping[str, Any]) -> dict[str, datetime | None]:
    """``deleted_at``, ``transmitted_at`` (the earliest transmission or fill
    evidence) and ``filled_at`` (when the journal moved the epoch to
    filled) of one epoch's track."""
    events = _mapping(track.get("events"))
    shown = [events.get(state) for state in ("transmitted", "filled")
             if isinstance(events.get(state), datetime)]
    return {
        "deleted_at": _deleted_at(track),
        "transmitted_at": min(shown, default=None),
        "filled_at": (events.get("filled") if track.get("state") == "filled"
                      and isinstance(events.get("filled"), datetime)
                      else None),
    }


def staged_instructions(
    records: Sequence[Mapping[str, Any]], *, provenance: Any = None,
) -> list[dict[str, Any]]:
    """Every instruction epoch with an IBKR creation_time that the journal
    knows from a verified create or an accepted saved-instruction read, in
    creation order: ``instruction_id``, ``creation_time`` (aware UTC),
    ``terms`` (normalized; IBKR's latest accepted read of that exact
    epoch wins over the create's own request), ``expiration`` (the saved
    instruction's own expiry from that read, else None), ``deleted_at``
    (the earliest deletion evidence of an epoch whose lifecycle state is
    deleted, else None: a later transmission or fill outranks it; with
    ``provenance`` also the start of an archived run that deleted the epoch
    with read-back, ``_archive_deleted_at``, which nothing outranks),
    ``transmitted_at`` (the earliest evidence that its order was
    transmitted or filled, else None) and ``filled_at`` (when the journal
    moved it to filled, else None).

    ``provenance`` (``instruction_chain.CandidateArchives``) is the one
    the decision cards read, so both sides derive the same lifecycle.

    Read-only; ops.flex_fills matches these against Flex executions
    (docs/FLEX_DAILY.md, slice 2b). Epochs without a creation_time (a
    create without a derivable one, legacy evidence) cannot be told apart
    from a reused id and are left out.
    """
    records = [record for record in records if isinstance(record, Mapping)]
    reads, evidence, saved_rows = _instruction_evidence(
        records, provenance=provenance)
    archive_deleted_at = _archive_deleted_at(provenance)

    def entry(instruction_id: str, created: datetime,
              terms: Mapping[str, Any], row: Mapping[str, Any] | None,
              track: Mapping[str, Any]) -> dict[str, Any]:
        expiration = _aware(row.get("expiration")) if row else None
        times = _track_times(track)
        if archive_deleted_at is not None:
            archived = archive_deleted_at(
                instruction_id, created,
                _created_contract({"terms": terms}), expiration)
            if archived is not None:
                times["deleted_at"] = min(
                    (moment for moment in (times["deleted_at"], archived)
                     if moment is not None))
        return {"instruction_id": instruction_id, "creation_time": created,
                "terms": terms, "expiration": expiration, **times}

    latest_rows: dict[tuple[str, datetime], Mapping[str, Any]] = {}
    for read in reads:
        for row in read["rows"]:
            instruction_id = _row_instruction_id(row)
            created = _aware(_row_creation_time(row))
            if instruction_id and created is not None:
                latest_rows[(instruction_id, created)] = row
    staged: dict[tuple[str, datetime], dict[str, Any]] = {}
    for key, epoch in evidence["epochs"].items():
        created = epoch["creation_time"]
        if created is None:
            continue
        identity = (key[0], created)
        row = latest_rows.get(identity)
        creates = [create for create in evidence["creates_by_id"].get(
            key[0], ()) if create["epoch"] == key]
        if row is not None:
            terms = _normalize_terms(row)
        elif creates:
            terms = creates[-1]["terms"]
        else:
            continue
        staged[identity] = entry(key[0], created, terms, row,
                                 evidence["tracks"].get(key, {}))
    for saved in saved_rows:
        identity = saved["identity"]
        if saved["linked_epoch"] is not None or identity in staged:
            continue
        staged[identity] = entry(identity[0], identity[1], saved["terms"],
                                 saved["row"], _saved_row_track(saved))
    return [staged[identity] for identity in sorted(
        staged, key=lambda identity: (identity[1], identity[0]))]


# Retrospective 2026-10-28 E2: premium, roll and close cards carry the
# payoff arithmetic (runtime/option_payoff.py), never a decision.
_PAYOFF_ACTIONS = frozenset({"SELL_TO_OPEN", "ROLL", "BUY_TO_CLOSE"})


def instruction_quote_note(instruction: Any, evidence: Any) -> dict[str, str] | None:
    """Only the instruction's own leg snapshots establish its quote tier."""
    if not isinstance(instruction, Mapping) or _text(
            instruction.get("action")).upper() not in _PAYOFF_ACTIONS:
        return None
    contract = (instruction.get("contract_id_ex") or instruction.get("contract_id")
                or instruction.get("conid"))
    conids = _leg_conids(contract)
    if isinstance(instruction.get("legs"), list):
        legs = instruction["legs"]
        identities = [_leg_conids(leg.get("contract_id_ex") or
                      leg.get("contract_id") or leg.get("conid"))
                      if isinstance(leg, Mapping) else None for leg in legs]
        leg_conids = (frozenset().union(*identities)
                      if len(identities) == 2 and all(identities) else None)
        conids = (leg_conids if conids is None or conids == leg_conids
                  else None)
    if _text(instruction.get("action")).upper() == "ROLL" and (
            conids is None or len(conids) != 2):
        conids = None
    reads = chain_reads(evidence)
    return quote_policy_note(
        reads.quotes[conid].status if conid in reads.quotes and (
            reads.quotes[conid].option or conid in reads.chain_underlying) else None
        for conid in sorted(conids or {""}))


def _card_quote_note(cycle_ids: Sequence[str],
                     decision_outputs: Mapping[str, Mapping[str, Any]]
                     ) -> dict[str, str] | None:
    if not cycle_ids:
        return None
    output = decision_outputs.get(cycle_ids[-1]) or {}
    note = instruction_quote_note(output.get("instruction"), output)
    if note is not None:
        return note
    reads = chain_reads(output)
    statuses = [quote.status for conid, quote in reads.quotes.items()
                if quote.option or conid in reads.chain_underlying]
    return quote_policy_note(statuses) if statuses else None


def _card_payoff(
    cycle_ids: Sequence[str],
    decision_outputs: Mapping[str, Mapping[str, Any]],
    receipts: Mapping[str, Mapping[str, Any]],
    versions: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any] | None:
    """The payoff of the card's newest SELL_TO_OPEN, ROLL or BUY_TO_CLOSE
    decision, from that run's own chain reads (its decision output), as of
    its receipt, with the name's latest thesis version the journal held then
    (``versions``: thesis_version records), else "no thesis"; ``None`` when
    no decision of the card staged one with parseable option terms."""
    for cycle_id in reversed(cycle_ids):
        output = decision_outputs.get(cycle_id) or {}
        instruction = output.get("instruction")
        if not isinstance(instruction, Mapping) or _text(
                instruction.get("action")).upper() not in _PAYOFF_ACTIONS:
            continue
        as_of = _aware(_mapping(receipts.get(cycle_id)).get("completed_at"))
        if as_of is None:
            return None
        return staged_payoff(instruction, output, as_of=as_of,
                             versions=versions)
    return None


def staged_payoff(instruction: Any, evidence: Any, *, as_of: datetime,
                  versions: Sequence[Mapping[str, Any]] = (),
                  ) -> dict[str, Any] | None:
    """The payoff a card shows for one staged SELL_TO_OPEN, ROLL or
    BUY_TO_CLOSE: its chain read from ``evidence``, as of ``as_of``, under
    the name's latest thesis version created by then (``versions``); also
    what runtime/decision_ledger freezes at admission. ``None`` for any
    other instruction."""
    if not isinstance(instruction, Mapping) or _text(
            instruction.get("action")).upper() not in _PAYOFF_ACTIONS:
        return None
    thesis = _thesis_at(versions, instruction, as_of)
    result = payoff_from_evidence(
        instruction, evidence, as_of=as_of,
        thesis=thesis)
    from .operator_view_comparison import applies, relation
    if result is None or not applies(as_of) or not thesis:
        return result
    from .passing_strikes import given_view, view_level
    version = next((_mapping(record.get("payload")) for record in versions
                    if _mapping(record.get("payload")).get("version_id")
                    == thesis.get("version")), {})
    views = [view for view in version.get("operator_views") or ()
             if isinstance(view, Mapping) and view.get("how_treated")]
    view = max(views, key=lambda item: str(item.get("at") or ""), default=None)
    if view is None:
        return result
    direction, level = view_level(str(view.get("words") or ""))
    shaped = given_view(thesis, direction, level) if direction and level else None
    conditioned = payoff_from_evidence(
        instruction, evidence, as_of=as_of, thesis=shaped) if shaped else None
    value, under = result.get("thesis_ev_per_share"), _mapping(
        conditioned).get("thesis_ev_per_share")
    if value is not None and under is not None:
        stance = relation(value, under)
        result["operator_view_comparison"] = {
            "at": view.get("at"), "thesis_ev_per_share": value,
            "view_ev_per_share": under, "stance": stance}
        result["sentence"] += (f"; thesis EV {value:+.2f}, under his "
                               f"{view.get('at')} view {under:+.2f}; {stance}")
    else:
        result["operator_view_comparison"] = {
            "at": view.get("at"), "stance": "unquantified",
            "reason": "no comparable value under this dated view"}
        result["sentence"] += "; his view unquantified, no comparable value"
    return result


def _thesis_at(versions: Sequence[Mapping[str, Any]],
               instruction: Mapping[str, Any], as_of: datetime
               ) -> dict[str, Any] | None:
    """The instruction's name's latest thesis version created by
    ``as_of``, in the payoff calculator's shape; ``None`` when none."""
    name = sale_symbol(instruction)
    latest: Mapping[str, Any] | None = None
    for record in versions:
        payload = _mapping(record.get("payload"))
        created = _aware(record.get("created_at"))
        number = payload.get("version")
        if (payload.get("symbol") != name or created is None
                or created > as_of or not isinstance(number, int)):
            continue
        if latest is None or number > latest.get("version", 0):
            latest = payload
    return payoff_thesis(latest) if latest is not None else None


def _card_members(
    evidence: Mapping[str, Any], receipts: Mapping[str, Any],
) -> dict[str, list[EpochKey]]:
    """Epochs per cycle for decision cards. A create made for a cycle that
    never got a receipt (a recovery of a refused run's create) cannot reach
    a card through that cycle, so it joins the card of the accepted cycle
    that wrote it."""
    members = {cycle_id: list(keys)
               for cycle_id, keys in evidence["members"].items()}
    owned = {key for cycle_id, keys in members.items()
             if cycle_id in receipts for key in keys}
    for create in sorted(
            (create for rows in evidence["creates_by_id"].values()
             for create in rows),
            key=lambda create: create["position"]):
        key, writer = create["epoch"], create["writer"]
        if key not in owned and writer in receipts:
            members.setdefault(writer, []).append(key)
            owned.add(key)
    return members


def _card_transmit_flag(
    flagged_epochs: Mapping[EpochKey, str], card_epochs: Sequence[EpochKey],
) -> dict[str, str]:
    """The card's ``transmit_flag``: a confirmed put's text wins over an
    unreadable right's; none when no epoch of the card is flagged."""
    flags = {flagged_epochs[key] for key in card_epochs
             if key in flagged_epochs}
    if not flags:
        return {}
    return {TRANSMIT_FLAG_KEY: TRANSMIT_FLAG if TRANSMIT_FLAG in flags
            else min(flags)}


def _build_cards(
    records: Sequence[Mapping[str, Any]],
    *,
    dispositions: Sequence[Mapping[str, Any]] = (),
    instruction_answers: Sequence[Mapping[str, Any]] = (),
    provenance: Any = None,
) -> tuple[list[dict[str, Any]], dict[str, Any], list[dict[str, Any]]]:
    records = [record for record in records if isinstance(record, Mapping)]
    reads, evidence, saved_rows = _instruction_evidence(
        records, provenance=provenance)
    fills = fill_observation_states(records)
    receipts = _cycle_receipts(records)
    if not receipts:
        return [], evidence, saved_rows
    decision_outputs = _decision_stage_outputs(records)
    thesis_versions = version_records(records)
    _, opp_latest = _opportunity_touches(records)
    creates = _card_members(evidence, receipts)
    tracks = evidence["tracks"]
    epochs = evidence["epochs"]
    evidence_warnings = evidence["warnings"]
    order_reads = _accepted_order_reads(records)
    epoch_views = {
        key: _epoch_view(key, records=records, reads=reads,
                         evidence=evidence, order_reads=order_reads,
                         fills=fills)
        for key in epochs
    }
    explicit_by_card = _explicit_dispositions_by_card(dispositions)
    resolutions = _recommendation_resolutions(records)
    # The epoch a cycle created while admission warned
    # put_cash_coverage_violation (or _right_unknown) for its id, with its
    # flag text (put_cash_coverage_cutover), or buy_to_open_forbidden
    # (buy_to_open_cutover).
    flagged_epochs = {
        create["epoch"]: flag
        for cycle_id, receipt in receipts.items()
        for instruction_id, flag in {
            **flagged_instructions(receipt),
            **_buy_to_open_flagged(receipt)}.items()
        for create in evidence["creates_by_id"].get(instruction_id, ())
        if cycle_id in create["cycles"]
    }

    forecasts = {
        _text(_payload(record).get("forecast_id")):
        _text(_payload(record).get("opportunity_id"))
        for record in records if record.get("record_type") == "forecast_registered"
    }
    # #416 Phase 2b: cards aggregate cycles, so they list the frozen
    # per-cycle evaluation records rather than owning one.
    evaluation_ids = {
        _text(_payload(record).get("cycle_id")): _text(record.get("record_id"))
        for record in records
        if record.get("record_type") == "evaluation_record"
        and _text(record.get("record_id"))
    }
    instructions_by_cycle: dict[str, list[Mapping[str, Any]]] = {}
    for record in records:
        payload = _payload(record)
        if (record.get("record_type") == "order_instruction_event"
                and payload.get("operation") in _CREATE_OPERATIONS
                and payload.get("verified_present") is True):
            instructions_by_cycle.setdefault(_text(
                payload.get("recovered_from_cycle") or payload.get("cycle_id")),
                []).append(_mapping(payload.get("instruction")))
    receipt_offsets = {
        _text(_payload(record).get("cycle_id")): index
        for index, record in enumerate(records)
        if record.get("record_type") == "cycle_receipt"
    }
    card_touch_cycles: dict[str, list[str]] = {}
    card_order_index: dict[str, int] = {}
    card_opportunities: dict[str, str] = {}
    card_warnings: dict[str, list[str]] = {}
    active_by_opportunity: dict[str, str] = {}
    for index, (cycle_id, receipt) in enumerate(receipts.items()):
        available_opportunities = {
            _text(payload.get("opportunity_id")): payload
            for offset, record in enumerate(records)
            if record.get("record_type") == "opportunity_event"
            and (payload := _payload(record))
            and (offset < receipt_offsets[cycle_id]
                 or payload.get("cycle_id") == cycle_id)
        }
        opportunity_id, warnings = _linked_opportunity(
            cycle_id, decision_outputs.get(cycle_id, {}), receipt,
            available_opportunities, instructions_by_cycle.get(cycle_id, ()),
            forecasts,
        )
        card_id = f"card:cycle:{cycle_id}"
        if opportunity_id:
            card_id = active_by_opportunity.get(
                opportunity_id, f"card:opportunity:{opportunity_id}")
            prior_epochs = {
                key
                for prior_cycle in card_touch_cycles.get(card_id, ())
                for key in creates.get(prior_cycle, ())
            }
            states_before = [
                next((state for offset, state in reversed(
                    tracks.get(key, {}).get("history", ()))
                    if offset < receipt_offsets[cycle_id]), "unknown")
                for key in prior_epochs
            ]
            if (states_before
                    and all(state in _TERMINAL_INSTRUCTION_STATES
                            for state in states_before)
                    and set(creates.get(cycle_id, ())) - prior_epochs):
                card_id = f"card:opportunity:{opportunity_id}:episode:{cycle_id}"
            active_by_opportunity[opportunity_id] = card_id
            card_opportunities[card_id] = opportunity_id
        card_touch_cycles.setdefault(card_id, []).append(cycle_id)
        card_order_index[card_id] = index
        card_warnings.setdefault(card_id, []).extend(
            warnings + evidence_warnings.get(cycle_id, []))
    evidence["card_cycles"] = {
        card_id: list(cycle_ids)
        for card_id, cycle_ids in card_touch_cycles.items()
    }

    cards: list[dict[str, Any]] = []
    for card_id, cycle_ids in card_touch_cycles.items():
        latest_cycle_id = cycle_ids[-1]
        first_cycle_id = cycle_ids[0]
        latest_receipt = receipts.get(latest_cycle_id, {})
        first_receipt = receipts.get(first_cycle_id, {})
        latest_output = decision_outputs.get(latest_cycle_id, {})
        status = _text(latest_receipt.get("decision_status")) or None
        decided_at = latest_receipt.get("completed_at")
        change_conditions = latest_receipt.get("decision_change_conditions")
        change_conditions = (
            [dict(row) for row in change_conditions
             if isinstance(row, Mapping)]
            if isinstance(change_conditions, list) else []
        )
        next_trigger = (
            _one_liner(change_conditions[0].get("condition"))
            if change_conditions else None
        )
        if next_trigger is None:
            # N4: a decision without change conditions (never written, or
            # dropped whole by admission quarantine) still names the next
            # step its decision stage stated, like a saved-instruction card.
            actions = latest_output.get("next_actions")
            next_trigger = next((
                line for action in (
                    actions if isinstance(actions, list) else ())
                if (line := _one_liner(action))), None)
        rationale = _one_liner(latest_output.get("rationale"))
        # The newest roll decision's stated expiry (runtime/roll_expiry.py).
        roll_expiry = next((
            choice for cycle_id in reversed(cycle_ids)
            if (choice := expiry_choice(decision_outputs.get(cycle_id)))
        ), None)
        # The newest checkable decision limit (runtime/option_tick.py).
        off_tick = next((
            off for cycle_id in reversed(cycle_ids)
            if (off := limit_off_tick(decision_outputs.get(cycle_id)))
            is not None
        ), False)
        payoff = _card_payoff(cycle_ids, decision_outputs, receipts,
                              thesis_versions)
        quote_note = _card_quote_note(cycle_ids, decision_outputs)
        if quote_note and quote_note["message"] not in (rationale or ""):
            rationale = quote_note["message"] + (
                ". " + rationale if rationale else "")
        # A new sale admitted without a current recorded thesis, newest
        # first (runtime/thesis_required_sale.py, warning mode).
        thesis_check = next((
            note for cycle_id in reversed(cycle_ids)
            if (note := thesis_card_note(receipts.get(cycle_id)))
        ), None)
        # A new sale repeating one the operator rejected without a newer
        # cited thesis, newest first (runtime/rejected_resale.py).
        resale_check = next((
            note for cycle_id in reversed(cycle_ids)
            if (note := resale_card_note(receipts.get(cycle_id)))
        ), None)
        forecast_ids: list[str] = []
        for cycle_id in cycle_ids:
            assessment = decision_outputs.get(cycle_id, {}).get(
                "forecast_assessment")
            if not isinstance(assessment, Mapping):
                continue
            for forecast_id in assessment.get("forecast_ids") or ():
                text = _text(forecast_id)
                if text and text not in forecast_ids:
                    forecast_ids.append(text)

        card_epochs: list[EpochKey] = []
        for cycle_id in cycle_ids:
            for key in creates.get(cycle_id, ()):
                if key not in card_epochs:
                    card_epochs.append(key)
        instruction_ids = list(dict.fromkeys(key[0] for key in card_epochs))
        views = [epoch_views[key] for key in card_epochs]
        states = [view["state"] for view in views]
        flex_words = [view["flex_word"] for view in views]

        instruction_lifecycle_state, complete = _aggregate_state(states)
        operator_disposition = _operator_disposition(
            card_id, explicit_by_card,
        )

        if card_id in card_opportunities:
            opportunity_id = card_opportunities[card_id]
            opp_payload = opp_latest.get(opportunity_id, {})
            subject = _subject_for_opportunity(opp_payload, opportunity_id)
            if rationale is None:
                rationale = _one_liner(opp_payload.get("rationale"))
        else:
            subject = latest_cycle_id

        terminal_times = [view["terminal_at"] for view in views]
        closed_at = (
            max(terminal_times).isoformat()
            if complete and terminal_times and all(terminal_times) else None)

        # An unstaged recommendation ends only when its current
        # recommendation (the card's latest recommended cycle) gets an exact
        # recommendation-level expired/deleted/rejected event and no later
        # cycle follows it. Resolutions of older reaffirmed cycles do not
        # close the card; a later cycle supersedes the event and re-arms it.
        recommended_cycles = [
            cycle_id for cycle_id in cycle_ids
            if _text(receipts.get(cycle_id, {}).get("decision_status"))
            == "recommended"
        ]
        resolution = max(
            resolutions.get(recommended_cycles[-1], ())
            if recommended_cycles else (),
            key=lambda row: row[0], default=None)
        resolved = (
            not card_epochs and resolution is not None
            and resolution[0] > max(
                receipt_offsets[cycle_id] for cycle_id in cycle_ids))
        if resolved:
            closed_at = resolution[2].isoformat() if resolution[2] else None

        cards.append({
            "schema_version": CARD_SCHEMA_VERSION,
            "card_id": card_id,
            "card_kind": "decision",
            "subject": subject,
            "status": status,
            "first_cycle_id": first_cycle_id,
            "latest_cycle_id": latest_cycle_id,
            "first_decided_at": first_receipt.get("completed_at"),
            "first_observed_at": None,
            "decided_at": decided_at,
            "decision_count": len(cycle_ids),
            "reaffirmation_count": max(0, len(cycle_ids) - 1),
            "rationale": rationale,
            **({"quote_policy": quote_note} if quote_note else {}),
            **({"expiry_choice": roll_expiry} if roll_expiry else {}),
            **({"limit_tick": OFF_TICK_NOTE} if off_tick else {}),
            **({THESIS_CARD_KEY: thesis_check} if thesis_check else {}),
            **({RESALE_CARD_KEY: resale_check} if resale_check else {}),
            **({"payoff": payoff} if payoff else {}),
            "change_conditions": change_conditions,
            "next_trigger": next_trigger,
            "forecast_ids": forecast_ids,
            "evaluation_ids": [
                evaluation_ids[cycle_id] for cycle_id in cycle_ids
                if cycle_id in evaluation_ids
            ],
            "instruction_ids": instruction_ids,
            "instruction_states": [
                {"instruction_id": key[0], "state": view["state"],
                 **({"creation_time": epochs[key]["creation_time_raw"]}
                    if epochs[key]["creation_time_raw"] else {}),
                 **view["extra"],
                 **({"flex_fill": view["flex_word"]}
                    if view["flex_word"] else {}),
                 **({TRANSMIT_FLAG_KEY: flagged_epochs[key]}
                    if key in flagged_epochs else {}),
                 "_meta": view["meta"]}
                for key, view in zip(card_epochs, views)
            ],
            "instruction_lifecycle_state": instruction_lifecycle_state,
            "instruction_next_step": _instruction_next_step([
                {"instruction_id": key[0], "state": view["state"],
                 **view["extra"]}
                for key, view in zip(card_epochs, views)]),
            "flex_fill": _card_flex_fill(flex_words),
            "inferred_disposition": (
                "accepted_inferred" if instruction_lifecycle_state
                in {"transmitted", "filled"} else None),
            "operator_disposition": operator_disposition,
            "is_open": not complete and not resolved,
            # Something for the operator or host to do now: a staged or
            # partly done instruction, or a recommendation not yet staged.
            # Research-only cards stay open but are not action items.
            "needs_action": (
                bool(instruction_ids) and not complete
            ) or (not instruction_ids and status == "recommended"
                  and not resolved),
            "closed_at": closed_at,
            "recommendation_state": resolution[1] if resolved else None,
            "linked_card_id": None,
            "replaced_by": None,
            "warnings": sorted(set(card_warnings[card_id])),
            **_card_transmit_flag(flagged_epochs, card_epochs),
            "_order_index": card_order_index[card_id],
            "_epochs": card_epochs,
        })

    epoch_owner: dict[EpochKey, str] = {}
    for card in cards:
        for key in card.pop("_epochs"):
            epoch_owner.setdefault(key, card["card_id"])
    receipt_index = {cycle_id: index for index, cycle_id in enumerate(receipts)}
    saved_cards = _saved_instruction_cards(
        saved_rows, reads=reads, evidence=evidence, epoch_owner=epoch_owner,
        epoch_views=epoch_views, order_reads=order_reads, records=records,
        explicit_by_card=explicit_by_card, receipt_index=receipt_index,
        fills=fills,
    )
    cards.extend(saved_cards)
    cards.extend(_orphan_epoch_cards(
        evidence, epoch_owner=epoch_owner, epoch_views=epoch_views,
        saved_legs={entry["linked_epoch"] for entry in saved_rows},
        used_card_ids={card["card_id"] for card in saved_cards},
        explicit_by_card=explicit_by_card, receipt_index=receipt_index,
    ))
    _link_replaced_legs(cards)

    # Desk validation round 3, L20: a card with a live instruction ranks
    # right after the needs-action cards, so FEEDBACK's row and byte limits
    # never push it below research cycles.
    cards.sort(key=lambda card: (
        not card["needs_action"], not _live_instruction(card),
        not card["is_open"], -card["_order_index"],
    ))
    if provenance is not None:
        _annotate_chain(cards, records=records, evidence=evidence,
                        receipts=receipts, archives=provenance)
    _date_flex_fills(cards, fills)
    from .operator_asks import view_comparison

    versions = {_payload(r).get("version_id"): _payload(r)
                for r in records if r.get("record_type") == "thesis_version"}
    for card in cards:
        output = decision_outputs.get(card.get("latest_cycle_id"), {})
        version = versions.get(output.get("thesis_version_id"), {})
        if card.get("instruction_ids"):
            card["view_comparison"] = view_comparison(
                version, str(output.get("rationale") or ""))
    evidence["open_instructions"] = _open_instruction_rows(
        cards, latest_instruction_answers(instruction_answers))
    evidence["epoch_views"] = epoch_views
    evidence["epoch_cards"] = _epoch_cards(cards)
    archived = evidence.get("archived_deletions") or {}
    for card in cards:
        del card["_order_index"]
        for row in card["instruction_states"]:
            meta = row.pop("_meta", None) or {}
            deleted_by = archived.get(
                (row["instruction_id"], meta.get("created")))
            if row["state"] == "deleted" and deleted_by:
                row["deleted_by_cycle_id"] = deleted_by
                row["recorded"] = recorded_deletion_text(deleted_by)
    return cards, evidence, saved_rows


def recorded_deletion_text(cycle_id: str) -> str:
    """What the host reads about an instruction the Mac already recorded
    as deleted from an archived run's own delete and read-back
    (``_archived_deletion_records``)."""
    return (f"Already recorded as withdrawn by the host from {cycle_id}'s "
            "delete and read-back; do not resubmit a lifecycle row for it.")


def recorded_host_deletions(
    cards: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Every instruction epoch the cards read as deleted from an archived
    run's proven delete (``deleted_by_cycle_id``): ``instruction_id``,
    ``creation_time`` (aware UTC), ``deleted_by_cycle_id`` and
    ``next_epoch_at``, the creation of the id's next epoch the cards know
    (IBKR reuses ids), else None. Oldest first."""
    created_by_id: dict[str, set[datetime]] = {}
    recorded = []
    for card in cards:
        for row in card.get("instruction_states") or ():
            created = _aware(row.get("creation_time"))
            if created is None:
                continue
            created_by_id.setdefault(row["instruction_id"], set()).add(
                created)
            if row.get("deleted_by_cycle_id"):
                recorded.append((row["instruction_id"], created,
                                 row["deleted_by_cycle_id"]))
    return [{
        "instruction_id": instruction_id, "creation_time": created,
        "deleted_by_cycle_id": cycle_id,
        "next_epoch_at": min((moment for moment in created_by_id[
            instruction_id] if moment > created), default=None),
    } for instruction_id, created, cycle_id in sorted(set(recorded))]


# ---------------------------------------------------------------------------
# Saved-instruction cards: accepted IBKR reads no accepted create explains
# ---------------------------------------------------------------------------

def _linked_create(
    creates_by_id: Mapping[str, Sequence[Mapping[str, Any]]],
    identity: tuple[str, datetime], terms: Mapping[str, Any],
    *, read: Mapping[str, Any] | None = None,
) -> EpochKey | None:
    """The epoch of a verified create with the exact id and creation_time
    and compatible terms. With ``read``, only creates already journaled
    before it, or written by that same cycle's pass, count."""
    instruction_id, created = identity
    for create in reversed(creates_by_id.get(instruction_id, ())):
        if create["created"] != created:
            continue
        if read is not None and not (
                create["position"] < read["position"]
                or create["writer"] == read["cycle_id"]):
            continue
        if _terms_compatible(create["terms"], terms):
            return create["epoch"]
    return None


def _assign_saved_groups(
    first_seen: Sequence[dict[str, Any]], used_card_ids: set[str],
) -> None:
    """Fix card membership when rows are first read. Unlinked rows of the
    same symbol first listed by the same read join the group of the earliest
    one if created within ROLL_LEG_WINDOW of it (roll legs are saved seconds
    apart). Rows first read in different reads never merge."""
    by_symbol: dict[str, list[dict[str, Any]]] = {}
    for entry in first_seen:
        by_symbol.setdefault(
            entry["symbol"] or f"id:{entry['instruction_id']}", []
        ).append(entry)
    for members in by_symbol.values():
        anchor: dict[str, Any] | None = None
        for entry in sorted(members, key=lambda entry: (
                entry["identity"][1], entry["instruction_id"])):
            if (anchor is None or not entry["symbol"]
                    or entry["identity"][1] - anchor["identity"][1]
                    > ROLL_LEG_WINDOW):
                card_id = (f"card:saved-instruction:{entry['subject']}:"
                           f"{entry['creation_time']}")
                if card_id in used_card_ids:
                    card_id = f"{card_id}:{entry['instruction_id']}"
                used_card_ids.add(card_id)
                anchor = {**entry, "card_id": card_id}
            entry["card_id"] = anchor["card_id"]


def _saved_instruction_rows(
    reads: Sequence[Mapping[str, Any]],
    creates_by_id: Mapping[str, Sequence[Mapping[str, Any]]],
) -> list[dict[str, Any]]:
    """Replay accepted reads; keep each (id, creation_time) that was not
    explained by a verified create when first observed.

    A row without a creation_time cannot be placed in an epoch (IDs are
    reused), so it neither opens a card nor counts as presence or absence
    for any epoch of its id in that read.
    """
    rows: dict[tuple[str, datetime], dict[str, Any]] = {}
    decision_owned: set[tuple[str, datetime]] = set()
    used_card_ids: set[str] = set()
    for read in reads:
        present: dict[tuple[str, datetime], tuple[Mapping[str, Any], str]] = {}
        inconclusive: set[str] = set()
        for row in read["rows"]:
            instruction_id = _row_instruction_id(row)
            if not instruction_id:
                continue
            raw = _row_creation_time(row)
            created = _aware(raw)
            if created is None:
                inconclusive.add(instruction_id)
                continue
            present.setdefault((instruction_id, created), (row, raw))
        first_seen: list[dict[str, Any]] = []
        for identity, (row, raw) in present.items():
            if identity in decision_owned:
                continue
            terms = _normalize_terms(row)
            entry = rows.get(identity)
            if entry is None:
                if _linked_create(creates_by_id, identity, terms,
                                  read=read) is not None:
                    decision_owned.add(identity)
                    continue
                symbol = _text(row.get("symbol"))
                entry = rows[identity] = {
                    "identity": identity,
                    "instruction_id": identity[0],
                    "creation_time": raw,
                    "symbol": symbol,
                    "subject": symbol or identity[0],
                    "first_read": read,
                }
                first_seen.append(entry)
            entry.update({
                "last_read": read, "absent_read": None, "row": row,
                "terms": terms,
            })
        _assign_saved_groups(first_seen, used_card_ids)
        for identity, entry in rows.items():
            if (identity not in present and identity[0] not in inconclusive
                    and entry["absent_read"] is None):
                entry["absent_read"] = read
    for entry in rows.values():
        entry["linked_epoch"] = _linked_create(
            creates_by_id, entry["identity"], entry["terms"])
        entry["evidence"] = []
    return list(rows.values())


def _saved_evidence_claimer(
    saved_rows: Sequence[Mapping[str, Any]],
    reads: Sequence[Mapping[str, Any]],
    creates_by_id: Mapping[str, Sequence[Mapping[str, Any]]],
) -> Callable[[str, int, datetime | None], tuple[str, datetime] | None] | None:
    """Exact-id evidence belongs to an unlinked saved row only between the
    first accepted read that listed it and the start of the id's next epoch
    (a later verified create of the id, or a later first-read row with the
    same id and another creation_time), and only if its event time, when
    present, is not before the row's creation_time. IBKR reuses ids, so
    older evidence never reaches a newer row and later evidence never
    reaches an older one."""
    first_reads: dict[str, dict[datetime, int]] = {}
    for read in reads:
        for row in read["rows"]:
            instruction_id = _row_instruction_id(row)
            created = _aware(_row_creation_time(row))
            if instruction_id and created is not None:
                first_reads.setdefault(instruction_id, {}).setdefault(
                    created, read["position"])
    windows: dict[str, list[tuple[int, float, datetime, Any]]] = {}
    for entry in saved_rows:
        if entry["linked_epoch"] is not None:
            continue
        instruction_id, created = entry["identity"]
        start = entry["first_read"]["position"]
        later_epochs = [
            create["position"] for create in creates_by_id.get(instruction_id, ())
            if create["position"] > start
        ] + [
            position for other, position
            in first_reads.get(instruction_id, {}).items()
            if other != created and position > start
        ]
        windows.setdefault(instruction_id, []).append((
            start, min(later_epochs, default=float("inf")), created,
            entry["identity"]))
    if not windows:
        return None

    def claim(instruction_id: str, position: int,
              at: datetime | None) -> tuple[str, datetime] | None:
        for start, end, created, identity in windows.get(instruction_id, ()):
            if start < position < end and (at is None or at >= created):
                return identity
        return None

    return claim


def _saved_row_track(entry: Mapping[str, Any]) -> dict[str, Any]:
    """The unlinked row's own lifecycle from the evidence it claimed; it was
    staged when first read."""
    track = _new_track(entry["instruction_id"], "staged")
    for item in entry.get("evidence", ()):
        _advance_track(track, item["position"], item["state"], item["at"],
                       item["extra_events"])
    return track


def _row_absent_read(
    entry: Mapping[str, Any], reads: Sequence[Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    """An absent saved row's first absent read by _first_absent_read, which
    skips reads observed before the row's creation_time; None when only
    such reads missed it (the row then stays unknown)."""
    if entry["absent_read"] is None:
        return None
    return _first_absent_read(
        reads, entry["instruction_id"], entry["identity"][1],
        entry["first_read"]["position"])


def _saved_row_view(
    entry: Mapping[str, Any], *, latest_read_at: datetime | None,
    reads: Sequence[Mapping[str, Any]],
    tracks: Mapping[EpochKey, Mapping[str, Any]],
    epoch_owner: Mapping[EpochKey, str],
    epoch_views: Mapping[EpochKey, Mapping[str, Any]],
    order_reads: Sequence[Mapping[str, Any]],
    records: Sequence[Mapping[str, Any]],
    flex_word: str | None,
) -> dict[str, Any]:
    row = entry["row"]
    expiration_raw = _text(row.get("expiration")) or None
    expiration = _aware(expiration_raw)
    warnings: list[str] = []
    linked_card_id = None
    needs_action = False
    terminal_at = None
    key = entry["linked_epoch"]
    extra: dict[str, Any] = {}
    first_read = entry["first_read"]
    evidence_at = _latest(
        (entry["last_read"]["position"], entry["last_read"]["cycle_id"]),
        (entry["absent_read"]["position"], entry["absent_read"]["cycle_id"])
        if entry["absent_read"] else None)
    if key is not None:
        # The decision card owns this epoch's lifecycle from now on.
        view = epoch_views[key]
        tracked = tracks.get(key, {}).get("state", "unknown")
        terminal_at = _mapping(tracks.get(key, {}).get("events")).get(tracked)
        state, extra = _listing_state(tracked, _row_absent_read(entry, reads))
        if view["state"] == ORDER_ENDED_UNFILLED:
            state, extra = view["state"], dict(view["extra"])
            terminal_at = view["terminal_at"]
        evidence_at = _latest(evidence_at, view["evidence_at"])
        linked_card_id = epoch_owner.get(key)
        warnings.append("linked_to_decision_card")
        closed = state in _CARD_TERMINAL_STATES
    else:
        track = _saved_row_track(entry)
        evidence_state = track["state"] if entry["evidence"] else None
        evidence_at = _latest(evidence_at, _track_evidence(track, records))
        absent = entry["absent_read"] is not None
        past_expiry = (expiration is not None and latest_read_at is not None
                       and latest_read_at >= expiration)
        if evidence_state in _TERMINAL_INSTRUCTION_STATES:
            state = evidence_state
            terminal_at = track["events"].get(state)
            closed = True
        elif evidence_state == "transmitted":
            # The operator acted: nothing to stage. It stays open until a
            # fill, the order's proven end, or, once gone from the saved
            # list, until expiry passes.
            state, extra, terminal_at, evidence_at = _transmitted_state(
                "transmitted", {}, None, track=track,
                order_reads=order_reads, symbol=entry["symbol"],
                created=entry["identity"][1], flex_word=flex_word,
                evidence_at=evidence_at)
            closed = state == ORDER_ENDED_UNFILLED or (absent and past_expiry)
            if closed and state == "transmitted":
                warnings.append(
                    "saved_instruction_absent_after_expiration_unverified")
        elif not absent:
            state = "unknown" if evidence_state == "unknown" else "staged"
            needs_action = True
            closed = False
        else:
            # Disappearance is interval-censored between two reads: it may
            # have been transmitted, deleted or expired, so it is never
            # terminal.
            state, extra = _listing_state(
                "unknown", _row_absent_read(entry, reads))
            absent_at = entry["absent_read"]["at"]
            if (expiration is None or absent_at is None
                    or absent_at < expiration):
                warnings.append(
                    "saved_instruction_absent_requires_reconciliation")
            if past_expiry:
                warnings.append(
                    "saved_instruction_absent_after_expiration_unverified")
            # Before expiry it may still be live elsewhere; after it nothing
            # is left to transmit or delete, so the leg is dead (closed,
            # unknown).
            needs_action = not past_expiry
            closed = past_expiry
    contract = row.get("contract_id_ex") or row.get("contract_id")
    return {
        "state": {
            "instruction_id": entry["instruction_id"],
            "state": state,
            "creation_time": entry["creation_time"],
            "expiration": expiration_raw,
            "side": entry["terms"]["side"],
            "quantity": entry["terms"]["quantity"],
            "contract": str(contract) if contract is not None else None,
            "limit_price": entry["terms"]["limit_price"],
            **extra,
            **({"flex_fill": flex_word} if flex_word else {}),
            "_meta": {
                "symbol": entry["symbol"].upper() or None,
                "first_seen_at": (first_read["at"].isoformat()
                                  if first_read["at"] else None),
                "last_evidence_cycle_id": (
                    evidence_at[1] if evidence_at else None),
                "legs": _leg_conids(contract),
                "created": entry["identity"][1],
            },
        },
        "expiration": expiration,
        "needs_action": needs_action,
        "closed": closed,
        "linked_card_id": linked_card_id,
        "terminal_at": terminal_at,
        "warnings": warnings,
    }


def _saved_instruction_cards(
    saved_rows: Sequence[Mapping[str, Any]],
    *,
    reads: Sequence[Mapping[str, Any]],
    evidence: Mapping[str, Any],
    epoch_owner: Mapping[EpochKey, str],
    epoch_views: Mapping[EpochKey, Mapping[str, Any]],
    order_reads: Sequence[Mapping[str, Any]],
    records: Sequence[Mapping[str, Any]],
    explicit_by_card: Mapping[str, Mapping[str, Any]],
    receipt_index: Mapping[str, int],
    fills: Mapping[tuple[str, str], Mapping[str, str]] | None = None,
) -> list[dict[str, Any]]:
    """One card per first-observation group (see _assign_saved_groups); the
    card id is fixed when the group is first read, so appends never rename
    it. A card closes only when every leg is closed: a linked leg's epoch is
    terminal, an unlinked leg's own exact-id evidence is terminal or its
    order is proven over (ORDER_ENDED_UNFILLED), or an unlinked leg is gone
    and the latest read is past its expiration (state stays unknown or
    transmitted, closed_at stays None). Text follows the legs' states."""
    groups: dict[str, list[Mapping[str, Any]]] = {}
    for entry in saved_rows:
        groups.setdefault(entry["card_id"], []).append(entry)
    latest_read_at = reads[-1]["at"] if reads else None
    cards: list[dict[str, Any]] = []
    for card_id, entries in groups.items():
        entries = sorted(entries, key=lambda entry: (
            entry["identity"][1], entry["instruction_id"]))
        flex_words = [
            _flex_fill(fills or {}, entry["instruction_id"],
                       entry["identity"][1])
            for entry in entries
        ]
        views = [
            _saved_row_view(entry, latest_read_at=latest_read_at, reads=reads,
                            tracks=evidence["tracks"], epoch_owner=epoch_owner,
                            epoch_views=epoch_views, order_reads=order_reads,
                            records=records, flex_word=word)
            for entry, word in zip(entries, flex_words)
        ]
        states = [view["state"]["state"] for view in views]
        instruction_lifecycle_state, _ = _aggregate_state(states)
        is_open = not all(view["closed"] for view in views)
        first_read = min((entry["first_read"] for entry in entries),
                         key=lambda read: read["position"])
        latest_read = max((entry["last_read"] for entry in entries),
                          key=lambda read: read["position"])
        first_observed_at = (first_read["at"].isoformat()
                             if first_read["at"] else None)
        expiring = [view for view in views if view["expiration"] is not None]
        earliest = (min(expiring, key=lambda view: view["expiration"])
                    if expiring else None)
        # Operator preference 4: a multi-leg trade is one combo, never
        # separate legs transmitted together. Desk validation round 3, L19:
        # that and "transmit, delete, or let expire" hold only while staged.
        next_trigger = _instruction_next_step(
            [view["state"] for view in views],
            expiration=earliest["state"]["expiration"] if earliest else None,
            roll_legs=len(entries) > 1)
        terminal_times = [view["terminal_at"] for view in views]
        linked = [view["linked_card_id"] for view in views
                  if view["linked_card_id"]]
        cards.append({
            "schema_version": CARD_SCHEMA_VERSION,
            "card_id": card_id,
            "card_kind": "saved_instruction",
            "subject": entries[0]["subject"],
            "status": None,
            "first_cycle_id": first_read["cycle_id"],
            "latest_cycle_id": latest_read["cycle_id"],
            "first_decided_at": first_observed_at,
            "first_observed_at": first_observed_at,
            "decided_at": (latest_read["at"].isoformat()
                           if latest_read["at"] else None),
            "decision_count": 0,
            "reaffirmation_count": 0,
            "rationale": _saved_rationale(states, orphan=False),
            "change_conditions": [],
            "next_trigger": next_trigger,
            "forecast_ids": [],
            "evaluation_ids": [],
            "instruction_ids": list(dict.fromkeys(
                entry["instruction_id"] for entry in entries)),
            "instruction_states": [view["state"] for view in views],
            "instruction_lifecycle_state": instruction_lifecycle_state,
            "instruction_next_step": next_trigger,
            "flex_fill": _card_flex_fill(flex_words),
            "inferred_disposition": (
                "accepted_inferred" if instruction_lifecycle_state
                in {"transmitted", "filled"} else None),
            "operator_disposition": _operator_disposition(
                card_id, explicit_by_card),
            "is_open": is_open,
            "needs_action": any(view["needs_action"] for view in views),
            "closed_at": (
                max(terminal_times).isoformat()
                if not is_open and all(terminal_times) else None),
            "recommendation_state": None,
            "linked_card_id": linked[0] if linked else None,
            "replaced_by": None,
            "warnings": sorted({
                "instruction_without_accepted_create",
                *(warning for view in views for warning in view["warnings"]),
            }),
            "_order_index": receipt_index.get(latest_read["cycle_id"], -1),
        })
    return cards


def _orphan_epoch_cards(
    evidence: Mapping[str, Any], *,
    epoch_owner: Mapping[EpochKey, str],
    epoch_views: Mapping[EpochKey, Mapping[str, Any]],
    saved_legs: set[EpochKey | None],
    used_card_ids: set[str],
    explicit_by_card: Mapping[str, Mapping[str, Any]],
    receipt_index: Mapping[str, int],
) -> list[dict[str, Any]]:
    """A saved-instruction card for each verified-created epoch no other
    card shows: no cycle that made or wrote its creates has an accepted
    receipt, and no accepted read listed it. Its legs and lifecycle are the
    epoch's own evidence."""
    cards: list[dict[str, Any]] = []
    for key, epoch in evidence["epochs"].items():
        creates = [create for create in evidence["creates_by_id"].get(
            key[0], ()) if create["epoch"] == key]
        if (epoch["creation_time"] is None or not creates
                or key in epoch_owner or key in saved_legs):
            continue
        view = epoch_views[key]
        state, extra = view["state"], view["extra"]
        closed = state in _CARD_TERMINAL_STATES
        terminal_at = view["terminal_at"]
        subject = next((create["symbol"] for create in reversed(creates)
                        if create["symbol"]), key[0])
        raw = epoch["creation_time_raw"]
        card_id = f"card:saved-instruction:{subject}:{raw}"
        if card_id in used_card_ids:
            card_id = f"{card_id}:{key[0]}"
        used_card_ids.add(card_id)
        word = view["flex_word"]
        next_trigger = _instruction_next_step(
            [{"instruction_id": key[0], "state": state, **extra}])
        cards.append({
            "schema_version": CARD_SCHEMA_VERSION,
            "card_id": card_id,
            "card_kind": "saved_instruction",
            "subject": subject,
            "status": None,
            "first_cycle_id": creates[0]["writer"] or None,
            "latest_cycle_id": creates[-1]["writer"] or None,
            "first_decided_at": raw,
            "first_observed_at": raw,
            "decided_at": raw,
            "decision_count": 0,
            "reaffirmation_count": 0,
            "rationale": _saved_rationale([state], orphan=True),
            "change_conditions": [],
            "next_trigger": next_trigger,
            "forecast_ids": [],
            "evaluation_ids": [],
            "instruction_ids": [key[0]],
            "instruction_states": [{
                "instruction_id": key[0], "state": state,
                "creation_time": raw,
                **extra,
                **({"flex_fill": word} if word else {}),
                "_meta": view["meta"],
            }],
            "instruction_lifecycle_state": state,
            "instruction_next_step": next_trigger,
            "flex_fill": _card_flex_fill([word]),
            "inferred_disposition": (
                "accepted_inferred" if state in {"transmitted", "filled"}
                else None),
            "operator_disposition": _operator_disposition(
                card_id, explicit_by_card),
            "is_open": not closed,
            "needs_action": not closed,
            "closed_at": (terminal_at.isoformat()
                          if closed and terminal_at else None),
            "recommendation_state": None,
            "linked_card_id": None,
            "replaced_by": None,
            "warnings": ["instruction_without_accepted_cycle"],
            "_order_index": receipt_index.get(creates[-1]["writer"], -1),
        })
    return cards


# ---------------------------------------------------------------------------
# The exact chain: real creator, host links, unaccepted reports and deletes
# (evolution review 2026-10-28, rank 4; runtime/instruction_chain.py)
# ---------------------------------------------------------------------------

_FLEX_ACCOUNTING = {
    "candidate": "flex_fill_candidate", "partial": "flex_partial",
    "mismatch": "flex_mismatch", "ambiguous": "flex_ambiguous",
}
_BROKER_ACTIVE = frozenset({"transmitted", "filled", "partial", "mixed"})


def _recommendation_link(card: Mapping[str, Any],
                         row: Mapping[str, Any]) -> dict[str, Any]:
    """open_instructions ``recommendation_id``: the instruction's real
    creator once the chain is annotated, else its card_id (an exact epoch
    identity, never a nearby research cycle); unannotated cards keep their
    first cycle."""
    if "creator" not in row:
        return ({"recommendation_id": card["first_cycle_id"]}
                if card.get("first_cycle_id") else {})
    return {"recommendation_id": row.get("creator_cycle_id")
            or card["card_id"], "creator": row["creator"]}


def _created_contract(create: Mapping[str, Any]) -> str | None:
    from .instruction_chain import contract_identity

    identities = [contract_identity(ref) for ref in _mapping(_mapping(
        create["terms"]).get("instrument_refs")).get("conids") or ()]
    identities = [value for value in identities if value]
    combos = [value for value in identities if value.startswith("0;;;")]
    return (combos or identities or [None])[0]


def _archive_deletion(
    archives: Any,
) -> Callable[[str, datetime, Any, datetime | None],
              tuple[datetime, str] | None] | None:
    """``(instruction_id, creation_time, contract or None, saved
    expiration)`` -> ``(start, cycle_id)`` of the earliest archived run
    (accepted, refused or pending) that deleted this exact epoch with an
    exact read of it before and a read back that no longer lists it, else
    None (desk validation round 8, L47: legs 100 and 101, deleted by
    qwkroll3 and replaced by combo 102). A run that deleted the epoch it
    created gives its creation_time. None without archives."""
    if archives is None:
        return None
    from .instruction_chain import (
        CREATOR_WINDOW_BEFORE, PENDING_LOOKBACK, epoch_of, proven_delete,
        same_instruction,
    )

    def deletion(instruction_id: str, created: datetime, contract: Any,
                 expires: datetime | None) -> tuple[datetime, str] | None:
        epoch = epoch_of(instruction_id, created, contract)
        end = max(expires or created, created + PENDING_LOOKBACK)
        found = [
            (max(effects.get("started") or created, created),
             _text(effects.get("cycle_id")))
            for effects in archives.between(created - CREATOR_WINDOW_BEFORE,
                                            end)
            for delete in effects.get("deletes") or ()
            if proven_delete(delete)
            and same_instruction(delete["epoch"], epoch)]
        return min(found, default=None)

    return deletion


def _archive_deleted_at(
    archives: Any,
) -> Callable[[str, datetime, Any, datetime | None], datetime | None] | None:
    """The start of ``_archive_deletion``'s run, else None. None without
    archives."""
    deletion = _archive_deletion(archives)
    if deletion is None:
        return None

    def deleted_at(instruction_id: str, created: datetime, contract: Any,
                   expires: datetime | None) -> datetime | None:
        found = deletion(instruction_id, created, contract, expires)
        return found[0] if found is not None else None

    return deleted_at


ARCHIVED_DELETE = "archived_delete"


def _archived_deletion_records(
    records: Sequence[Mapping[str, Any]], reads: Sequence[Mapping[str, Any]],
    rows_by_cycle: Mapping[str, Sequence[Mapping[str, Any]]], archives: Any,
) -> list[dict[str, Any]]:
    """A derived lifecycle row to ``deleted`` for every epoch the Mac knows
    (an accepted saved-instruction read's exact id and creation_time, or a
    verified create's) that an archived run deleted with an exact read
    before and a read back without it (``_archive_deletion``). A refused
    run's tool activity is still what happened in IBKR: cycle-20261029T
    165518Z-rollcensus2 deleted QXVY instruction 100 and listed the saved
    instructions without it, and was refused on its row's evidence wording
    alone. The row names that run (``read_cycle_id``) and its start; it is
    never journaled and admission does not change. Empty without
    archives."""
    deletion = _archive_deletion(archives)
    if deletion is None:
        return []
    known: dict[tuple[str, datetime], tuple[Any, datetime | None]] = {}
    for record in records:
        payload = _payload(record)
        instruction_id = _instruction_id(payload)
        if (record.get("record_type") != "order_instruction_event"
                or payload.get("operation") not in _CREATE_OPERATIONS
                or payload.get("verified_present") is not True
                or not instruction_id):
            continue
        created = _aware(_create_creation_time(
            record, instruction_id, rows_by_cycle))
        if created is not None:
            known.setdefault((instruction_id, created), (_created_contract(
                {"terms": _normalize_terms(_mapping(
                    payload.get("instruction")))}), None))
    for read in reads:
        for row in read["rows"]:
            instruction_id = _row_instruction_id(row)
            created = _aware(_row_creation_time(row))
            if instruction_id and created is not None:
                known[(instruction_id, created)] = (
                    _created_contract({"terms": _normalize_terms(row)}),
                    _aware(row.get("expiration")))
    derived = []
    for (instruction_id, created), (contract, expires) in sorted(
            known.items()):
        found = deletion(instruction_id, created, contract, expires)
        if found is None:
            continue
        at, cycle_id = found
        derived.append({
            "record_type": "lifecycle_event",
            "derived": True,
            "payload": {
                "recommendation_id": cycle_id,
                "event_id": (f"{DERIVED_EVENT_PREFIX}:{instruction_id}:"
                             f"{created.isoformat()}:deleted:{cycle_id}"),
                "from_state": "unknown",
                "to_state": "deleted",
                "evidence_ids": [],
                "metadata": {
                    "ibkr_instruction_id": instruction_id,
                    "creation_time": created.isoformat(),
                    "at": at.isoformat(),
                    "derived_from": ARCHIVED_DELETE,
                    "read_cycle_id": cycle_id,
                },
            },
        })
    return derived


def _deleted_by_archives(archives: Any) -> Callable[[Any], bool] | None:
    """For derived_lifecycle_records: whether an archived run deleted this
    exact epoch (``_archive_deleted_at``). A deleted saved instruction was
    never transmitted, so it can own no order or fill. None without
    archives."""
    deleted_at = _archive_deleted_at(archives)
    if deleted_at is None:
        return None

    def deleted(terms: Any) -> bool:
        kind, value = terms.identity
        contract = value if kind == "single" else "0;;;" + ",".join(
            f"{conid}/{ratio}" for conid, ratio in value)
        return deleted_at(terms.instruction_id, terms.created, contract,
                          terms.expires) is not None

    return deleted


def _card_chain(card: Mapping[str, Any]) -> dict[str, str]:
    """The operator's opinion (explicit lines only), the broker state
    (orders, trades, listings) and the accounting outcome (Flex), kept
    apart: a transmitted order is not an opinion and an opinion is not a
    fill."""
    disposition = _mapping(card.get("operator_disposition"))
    opinion = (_text(disposition.get("disposition")) or "unknown"
               if disposition.get("source") == "operator_explicit"
               else "unknown")
    broker = (_text(card.get("instruction_lifecycle_state")) or "unknown"
              if card.get("instruction_states") else "none")
    accounting = _FLEX_ACCOUNTING.get(_text(card.get("flex_fill")))
    if accounting is None:
        accounting = ("awaiting_flex" if broker in _BROKER_ACTIVE
                      else "not_applicable" if broker == "none" else "none")
    return {"opinion": opinion, "broker": broker, "accounting": accounting}


def _annotate_chain(
    cards: Sequence[dict[str, Any]], *,
    records: Sequence[Mapping[str, Any]], evidence: Mapping[str, Any],
    receipts: Mapping[str, Any], archives: Any,
) -> None:
    """Per instruction state: ``creator`` (accepted, refused, pending,
    unresolved or ambiguous) and ``creator_cycle_id`` from the exact epoch
    (instruction_chain.resolve_creator: journal creates first, then the
    refused and pending archives), ``host_linked_cycle_ids`` (other cycles
    the host's lifecycle rows for this epoch named), ``unaccepted_reports``
    (follow-up rows of refused or pending runs, never the card's state) and
    ``destructive_actions`` (each delete with its before and after evidence
    and a sentence for the phone). Per card: ``creator_cycle_ids`` and
    ``chain``. Reports and deletes are read for epochs created within
    PENDING_LOOKBACK of the journal's last record."""
    from .instruction_chain import (
        ACCEPTED, CREATOR_WINDOW_BEFORE, PENDING, PENDING_LOOKBACK, REFUSED,
        destructive_finding, epoch_of, resolve_creator, same_instruction,
    )

    creates_by_id = evidence["creates_by_id"]
    epochs = evidence["epochs"]

    def written(record: Mapping[str, Any]) -> datetime | None:
        payload = _payload(record)
        return (_aware(record.get("created_at")) or _aware(payload.get("at"))
                or _aware(payload.get("completed_at")))

    latest = max((moment for moment in map(written, records)
                  if moment is not None), default=None)
    created_by_id: dict[str, set[datetime]] = {}
    for card in cards:
        for row in card["instruction_states"]:
            if row["_meta"].get("created") is not None:
                created_by_id.setdefault(row["instruction_id"], set()).add(
                    row["_meta"]["created"])
    for instruction_id, creates in creates_by_id.items():
        for create in creates:
            created = epochs[create["epoch"]]["creation_time"]
            if created is not None:
                created_by_id.setdefault(instruction_id, set()).add(created)
    host_rows: list[tuple[str, str, datetime]] = []
    for record in records:
        payload = _payload(record)
        at = written(record)
        if (record.get("record_type") == "lifecycle_event" and at
                and _instruction_id(payload)
                and _text(payload.get("recommendation_id"))):
            host_rows.append((_instruction_id(payload),
                              _text(payload["recommendation_id"]), at))
    for card in cards:
        creator_ids: list[str] = []
        for row in card["instruction_states"]:
            instruction_id = row["instruction_id"]
            created = row["_meta"].get("created")
            contract = row.get("contract")
            first = next((
                create for create in creates_by_id.get(instruction_id, ())
                if created is not None
                and epochs[create["epoch"]]["creation_time"] == created),
                None)
            accepted = []
            if first is not None:
                contract = contract or _created_contract(first)
                cycle_id = first["recovered_from"] or first["writer"]
                accepted.append({"cycle_id": cycle_id, "candidate": (
                    ACCEPTED if cycle_id in receipts else REFUSED)})
            epoch = epoch_of(instruction_id, created, contract)
            creator = resolve_creator(
                epoch, accepted=accepted, archived=(
                    archives.near([created])
                    if created is not None and not accepted else ()))
            row["creator"] = creator["status"]
            if creator.get("cycle_id"):
                row["creator_cycle_id"] = creator["cycle_id"]
                creator_ids.append(creator["cycle_id"])
            if created is None:
                continue
            until = min((moment for moment in created_by_id.get(
                instruction_id, ()) if moment > created), default=None)
            linked = sorted({
                cycle for row_id, cycle, at in host_rows
                if row_id == instruction_id and at >= created
                and (until is None or at < until)
                and cycle != creator.get("cycle_id")})
            if linked:
                row["host_linked_cycle_ids"] = linked
            if latest is None or created < latest - PENDING_LOOKBACK:
                continue
            reports: list[str] = []
            actions: list[dict[str, Any]] = []
            for effects in archives.between(
                    created - CREATOR_WINDOW_BEFORE,
                    until or latest + timedelta(days=1)):
                started = effects.get("started")
                inside = started is not None and started >= created
                if effects["status"] in (REFUSED, PENDING) and inside:
                    reports.extend(
                        f"{report['to_state']}:{effects['cycle_id']}"
                        for report in effects["lifecycle_reports"]
                        if report["instruction_id"] == instruction_id)
                for delete in effects["deletes"]:
                    if delete["instruction_id"] != instruction_id:
                        continue
                    if (delete["epoch"] is not None and same_instruction(
                            delete["epoch"], epoch)) or (
                            delete["epoch"] is None and inside):
                        finding = destructive_finding(effects, delete)
                        actions.append({key: finding[key] for key in (
                            "cycle_id", "candidate", "grounded", "reason",
                            "explanation")})
            if reports:
                row["unaccepted_reports"] = sorted(set(reports))
            if actions:
                row["destructive_actions"] = actions
        card["creator_cycle_ids"] = sorted(set(creator_ids))
        card["chain"] = _card_chain(card)


# ---------------------------------------------------------------------------
# Replaced roll legs, live-instruction rank and open_instructions (round 3)
# ---------------------------------------------------------------------------

_SINGLE_CONID = re.compile(r"([1-9]\d*)(?:@[^@\s/,;]+)?")
_COMBO_LEG = re.compile(r"([1-9]\d*)(?:@[^@\s/,;]+)?/-?[1-9]\d*")


def _leg_conids(contract: Any) -> frozenset[str] | None:
    """The contract ids a saved or created instruction trades: one for a
    single contract, every leg of an IBKR combo ("0;;;<id>/<ratio>,...")."""
    raw = _text(contract) if not isinstance(contract, int) else str(contract)
    single = _SINGLE_CONID.fullmatch(raw)
    if single:
        return frozenset({single.group(1)})
    if not raw.startswith("0;;;"):
        return None
    legs = [_COMBO_LEG.fullmatch(part.strip()) for part in raw[4:].split(",")]
    if len(legs) < 2 or not all(legs):
        return None
    return frozenset(leg.group(1) for leg in legs)


def _link_replaced_legs(cards: Sequence[dict[str, Any]]) -> None:
    """Desk validation round 3, L19: an open saved-instruction card whose
    single-contract legs are all gone from the saved list (or deleted) is
    replaced by a combo created after them whose legs are exactly those
    contracts (the roll run's legs-to-combo replacement). The card then
    says so, links the combo's card and stops asking for action; it never
    tells a roll run to create that combo again."""
    combos = [
        (card, row) for card in cards for row in card["instruction_states"]
        if len(row["_meta"].get("legs") or ()) >= 2
        and row["_meta"].get("created") is not None
    ]
    for card in cards:
        rows = card["instruction_states"]
        states = {row["state"] for row in rows}
        if (card["card_kind"] != "saved_instruction" or not card["is_open"]
                or len(rows) < 2 or ABSENT_FROM_LISTING not in states
                or not states <= {ABSENT_FROM_LISTING, "deleted"}
                or any(len(row["_meta"].get("legs") or ()) != 1
                       or row["_meta"].get("created") is None
                       for row in rows)):
            continue
        legs = frozenset().union(*(row["_meta"]["legs"] for row in rows))
        latest_leg = max(row["_meta"]["created"] for row in rows)
        found = [(combo_card, row) for combo_card, row in combos
                 if row["_meta"]["legs"] == legs
                 and row["_meta"]["created"] > latest_leg]
        if not found:
            continue
        combo_card, combo = min(
            found, key=lambda item: item[1]["_meta"]["created"])
        card["replaced_by"] = {
            "instruction_id": combo["instruction_id"],
            "card_id": combo_card["card_id"], "state": combo["state"]}
        card["linked_card_id"] = card["linked_card_id"] or combo_card[
            "card_id"]
        card["needs_action"] = False
        card["next_trigger"] = card["instruction_next_step"] = (
            _instruction_next_step(rows, replaced_by=card["replaced_by"]))


def _live_instruction(card: Mapping[str, Any]) -> bool:
    return bool(card["is_open"]) and any(
        row["state"] not in _CARD_TERMINAL_STATES
        for row in card["instruction_states"])


# What a host follow-up records for an open instruction, by card state:
# the lifecycle word for from_state and the one row a change needs, if any.
# Host run etfreview1 (2026-10-28) was refused whole for rows that moved
# transmitted cards "to submitted" and wrote rows for absent instructions.
_ROW_FOR_A_MATCHING_TRADE = (
    "Already submitted: no row. Only trades filling every leg: one row, "
    "submitted to executed.")
_ROW_FOR_A_MATCHING_READ = (
    "No row unless this run's orders or trades show its contract (from "
    "unknown); else reconcile from broker reads, never ask for a verdict.")
_OPEN_INSTRUCTION_RECORD = {
    "staged": ("instruction_created", (
        "Still saved: no row. An open order for its contract: one row, "
        "instruction_created to submitted.")),
    "transmitted": ("submitted", _ROW_FOR_A_MATCHING_TRADE),
    "partial": ("submitted", _ROW_FOR_A_MATCHING_TRADE),
    "unknown": ("unknown", _ROW_FOR_A_MATCHING_READ),
    ABSENT_FROM_LISTING: ("unknown", _ROW_FOR_A_MATCHING_READ),
}


def _reused_id_clause(instruction_id: str, creation_time: str) -> str:
    """Desk validation round 9, L52: IBKR reuses ids, so a row about an id
    the journal knows more than one epoch of names its epoch."""
    return (f" IBKR reused id {instruction_id}: add \"creation_time\": "
            f"{json.dumps(creation_time)} to that row's metadata.")


def _open_instruction_rows(
    cards: Sequence[Mapping[str, Any]],
    answers_by_id: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Every instruction of an open card not in an end state: id, symbol,
    state, card, first seen and the last cycle with evidence about it, plus
    the lifecycle word, recommendation id and what a follow-up records,
    and the card's one-sentence payoff on a premium or roll card. Symbols
    and states only, no raw terms or quantities. Newest first.

    A gone or unknown instruction (lifecycle word unknown, not replaced by
    a combo) that the operator answered about (instruction_answers.jsonl)
    carries ``volunteered_words``, never a transition or delete request. Only the
    newest such epoch of an id created before the answer does. When the
    cards know more than one epoch of an id, a record hint that gives a
    row asks for the epoch's metadata creation_time (L52)."""
    epochs_by_id: dict[str, set[datetime]] = {}
    for card in cards:
        for row in card["instruction_states"]:
            created = _mapping(row.get("_meta")).get("created")
            if isinstance(created, datetime):
                epochs_by_id.setdefault(row["instruction_id"], set()).add(
                    created)
    rows = []
    for card in cards:
        if not card["is_open"]:
            continue
        replaced = _mapping(card.get("replaced_by")).get("instruction_id")
        for row in card["instruction_states"]:
            if row["state"] in _CARD_TERMINAL_STATES:
                continue
            meta = row["_meta"]
            lifecycle_state, record = _OPEN_INSTRUCTION_RECORD.get(
                row["state"], (None, None))
            created = meta.get("created")
            creation_time = (_text(row.get("creation_time"))
                             or instruction_epoch(created)) if len(
                epochs_by_id.get(row["instruction_id"], ())) > 1 else None
            if replaced:
                record = f"No row: follow up instruction {replaced}."
            elif record and creation_time:
                record += _reused_id_clause(row["instruction_id"],
                                            creation_time)
            rows.append({
                "instruction_id": row["instruction_id"],
                "symbol": meta.get("symbol"),
                "state": row["state"],
                "card_id": card["card_id"],
                "first_seen_at": meta.get("first_seen_at"),
                "last_evidence_cycle_id": meta.get("last_evidence_cycle_id"),
                **({"replaced_by": replaced} if replaced else {}),
                **({"lifecycle_state": lifecycle_state}
                   if lifecycle_state else {}),
                **_recommendation_link(card, row),
                **({"record": record} if record else {}),
                **({"payoff": card["payoff"]["sentence"]}
                   if _mapping(card.get("payoff")).get("sentence") else {}),
                **({"view_comparison": card["view_comparison"]}
                   if card.get("view_comparison") else {}),
                **{key: row[key] for key in (
                    "flex_fill", "flex_statement_date") if row.get(key)},
                "_created": created,
                "_creation_time": creation_time,
            })
    rows.sort(key=lambda row: (str(row["first_seen_at"] or ""),
                               row["instruction_id"]), reverse=True)
    answered: set[str] = set()
    for row in rows:
        created = row.pop("_created")
        row.pop("_creation_time")
        saved = row["state"] == "staged"
        if ((row.get("lifecycle_state") != "unknown" and not saved)
                or "replaced_by" in row
                or row["instruction_id"] in answered):
            continue
        answer = operator_answer_for(
            answers_by_id or {}, row["instruction_id"], created)
        if answer is not None:
            answered.add(row["instruction_id"])
            row["volunteered_words"] = answer
            row["record"] = (
                "Volunteered words are not an IBKR outcome or a delete "
                "request. Reconcile from this run's broker reads; never "
                "infer a lifecycle transition from a chat verdict.")
    return rows


# ---------------------------------------------------------------------------
# FEEDBACK.json section
# ---------------------------------------------------------------------------

def _epoch_cards(
    cards: Sequence[Mapping[str, Any]],
) -> dict[tuple[str, str], dict[str, Any]]:
    """(instruction id, ``book_events.instruction_epoch``) -> the symbol
    and card that show that epoch and whether that card is open (an open
    card wins when several show it). NEXT_RUN fill_observations name their
    epoch with it and drop an epoch whose card has ended (desk validation
    round 9, L51)."""
    shown: dict[tuple[str, str], dict[str, Any]] = {}
    for card in cards:
        for row in card["instruction_states"]:
            meta = _mapping(row.get("_meta"))
            epoch = instruction_epoch(
                meta.get("created") or row.get("creation_time"))
            if not epoch:
                continue
            key = (row["instruction_id"], epoch)
            held = shown.get(key)
            if held is None or (card["is_open"] and not held["open"]):
                shown[key] = {"symbol": meta.get("symbol"),
                              "card_id": card["card_id"],
                              "open": bool(card["is_open"]),
                              "state": row.get("state")}
    return shown


def _flex_fill_rows(
    records: Sequence[Mapping[str, Any]],
    epoch_cards: Mapping[tuple[str, str], Mapping[str, Any]] | None,
) -> list[dict[str, Any]]:
    """FEEDBACK flex_fills: every instruction epoch with a recent Flex fill
    diagnostic (book_events.fill_observation_rows, ended cards too), its
    flex_fill word, statement date, symbol, card and the epoch's state on
    that card. Diagnostic only, like flex_fill on a card."""
    from .book_events import fill_observation_rows

    rows = []
    for row in fill_observation_rows(records, instruction_cards=epoch_cards,
                                     keep_ended=True):
        card = (epoch_cards or {}).get(
            (row["instruction_id"], row["instruction_epoch"])) or {}
        word = FLEX_FILL_WORDS.get(row["state"])
        if word is None:
            continue
        rows.append({
            "instruction_id": row["instruction_id"],
            "instruction_epoch": row["instruction_epoch"],
            **({"symbol": row["symbol"]} if row.get("symbol") else {}),
            "flex_fill": word, "statement_date": row["statement_date"],
            **({"instruction_state": card["state"]}
               if card.get("state") else {}),
            **({"card_id": row["card_id"]} if row.get("card_id") else {}),
        })
    return rows


def summarise(
    records: Sequence[Mapping[str, Any]],
    *,
    dispositions: Sequence[Mapping[str, Any]] = (),
    instruction_answers: Sequence[Mapping[str, Any]] = (),
    limit: int = MAX_CARDS_IN_FEEDBACK,
    provenance: Any = None,
) -> dict[str, Any]:
    """The compact ``decision_cards`` block the host reads every cycle:
    open cards first, bounded to ``limit`` rows, plus ``open_instructions``
    (every instruction not in an end state, never trimmed with the cards;
    NEXT_RUN carries the same list, with the operator's answers from
    ``instruction_answers``)."""
    return summarise_with_epoch_cards(
        records, dispositions=dispositions,
        instruction_answers=instruction_answers, limit=limit,
        provenance=provenance)[0]


def summarise_with_epoch_cards(
    records: Sequence[Mapping[str, Any]],
    *,
    dispositions: Sequence[Mapping[str, Any]] = (),
    instruction_answers: Sequence[Mapping[str, Any]] = (),
    limit: int = MAX_CARDS_IN_FEEDBACK,
    provenance: Any = None,
    ledger: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[tuple[str, str], dict[str, Any]]]:
    """``summarise`` and every card's epochs (``_epoch_cards``), the
    instruction_cards ``book_events.book_feed_summary`` takes. ``ledger``,
    when given, receives every card (``cards``) and each card's cycles
    (``card_cycles``) for runtime/decision_ledger.py, so one pass builds
    the cards once."""
    records = [record for record in records if isinstance(record, Mapping)]
    cards, evidence, _saved = _build_cards(
        records, dispositions=dispositions,
        instruction_answers=instruction_answers, provenance=provenance)
    if ledger is not None:
        ledger["cards"] = list(cards)
        ledger["card_cycles"] = dict(evidence.get("card_cycles", {}))
    shown = cards[:max(0, limit)]
    open_count = sum(1 for card in cards if card["is_open"])
    summary = {
        "count": len(cards),
        "open_count": open_count,
        "needs_action_count": sum(1 for card in cards if card["needs_action"]),
        "open_instructions": list(evidence.get(
            "open_instructions", ()))[:MAX_OPEN_INSTRUCTIONS],
        "flex_fills": _flex_fill_rows(records, evidence.get("epoch_cards")),
        "cards": shown,
        "not_shown": max(0, len(cards) - len(shown)),
        "what_this_means": (
            CARDS_MEANS
        ) if cards else (
            "No decision cards yet: no cycle_receipt records in the "
            "journal."
        ),
    }
    while (shown and len(json.dumps(summary, indent=2).encode("utf-8"))
           > MAX_FEEDBACK_BYTES):
        shown.pop()
        summary["not_shown"] = len(cards) - len(shown)
    return summary, dict(evidence.get("epoch_cards", {}))


def instruction_states_by_cycle(
    records: Sequence[Mapping[str, Any]], *, provenance: Any = None,
) -> dict[str, list[dict[str, str]]]:
    """``{cycle_id: [{"instruction_id", "state"}]}`` for the instructions
    each cycle verified-created, in the decision cards' own states (desk
    validation round 3, L21: FEEDBACK open_recommendations reads these).
    With ``provenance`` (the cards' ``CandidateArchives``) an epoch an
    archived run's proven delete ended is deleted here too, with
    ``recorded`` (``recorded_deletion_text``)."""
    records = [record for record in records if isinstance(record, Mapping)]
    _cards, evidence, _saved = _build_cards(records, provenance=provenance)
    views = evidence.get("epoch_views") or {}
    archived = evidence.get("archived_deletions") or {}
    by_cycle: dict[str, list[dict[str, str]]] = {}
    for creates in evidence["creates_by_id"].values():
        for create in creates:
            key = create["epoch"]
            state = _mapping(views.get(key)).get("state") or evidence[
                "tracks"].get(key, {}).get("state", "unknown")
            deleted_by = archived.get(
                (key[0], evidence["epochs"][key]["creation_time"]))
            for cycle_id in sorted(create["cycles"]):
                rows = by_cycle.setdefault(cycle_id, [])
                row = {"instruction_id": key[0], "state": state}
                if state == "deleted" and deleted_by:
                    row["recorded"] = recorded_deletion_text(deleted_by)
                if row not in rows:
                    rows.append(row)
    return by_cycle


def aggregate_instruction_state(states: Sequence[str]) -> str:
    """One word for several instruction states (the card rule)."""
    return _aggregate_state(list(states))[0]


def open_cards_for_work_order(
    cards: Sequence[Mapping[str, Any]],
    *,
    limit: int = MAX_CARDS_IN_WORK_ORDER,
) -> list[dict[str, Any]]:
    """Compact NEXT_RUN rows for cards that need action now (card_id, kind,
    subject, status, next trigger, and transmit_flag on a card staged
    against the put cash-coverage rule); research-only cards stay in
    FEEDBACK."""
    rows = [
        {
            "card_id": card.get("card_id"),
            "card_kind": card.get("card_kind"),
            "subject": card.get("subject"),
            "status": card.get("status"),
            "next_trigger": card.get("next_trigger"),
            **({"view_comparison": card["view_comparison"]}
               if card.get("view_comparison") else {}),
            **({TRANSMIT_FLAG_KEY: card[TRANSMIT_FLAG_KEY]}
               if card.get(TRANSMIT_FLAG_KEY) else {}),
        }
        for card in cards
        if card.get("needs_action")
    ]
    return rows[:limit]


# ---------------------------------------------------------------------------
# Weekly scorecard metrics
# ---------------------------------------------------------------------------

def weekly_decision_card_metrics(
    records: Sequence[Mapping[str, Any]],
    *,
    dispositions: Sequence[Mapping[str, Any]] = (),
    since: str | None = None,
) -> dict[str, Any]:
    """Count first timestamped evidence per instruction/state and card episode."""
    records = [record for record in records if isinstance(record, Mapping)]
    cards, evidence, saved_rows = _build_cards(
        records, dispositions=dispositions)
    start = _aware(since)
    if since is not None and start is None:
        raise ValueError("since_must_be_an_aware_timestamp")

    def _in_window(value: Any) -> bool:
        parsed = value if isinstance(value, datetime) else _aware(value)
        return parsed is not None and (start is None or parsed >= start)

    opened = sum(
        1 for card in cards if _in_window(card.get("first_decided_at"))
    )
    closed = sum(
        1 for card in cards
        if not card["is_open"] and _in_window(card.get("closed_at"))
    )
    funnel = {state: 0 for state in INSTRUCTION_LIFECYCLE_STATES}
    for track in evidence["tracks"].values():
        for state, at in track["events"].items():
            if _in_window(at):
                funnel[state] += 1
    # A saved instruction is staged when first read; once a verified create
    # links it, that epoch's own staged event already counts it. Evidence an
    # unlinked row claimed never reached a decision epoch, so it counts here.
    for entry in saved_rows:
        if entry["linked_epoch"] is not None:
            continue
        if _in_window(entry["first_read"]["at"]):
            funnel["staged"] += 1
        for state, at in _saved_row_track(entry)["events"].items():
            if state != "staged" and _in_window(at):
                funnel[state] += 1

    known_cards = {card["card_id"] for card in cards}
    windowed_dispositions = [
        row for card_id, row in _explicit_dispositions_by_card(dispositions).items()
        if card_id in known_cards and _in_window(row.get("at"))
        and isinstance(row.get("changed_my_decision"), bool)
    ]
    explicit_acknowledgments = len(windowed_dispositions)
    changed_my_decision_count = sum(
        1 for row in windowed_dispositions
        if row.get("changed_my_decision") is True
    )
    north_star_available = explicit_acknowledgments > 0

    return {
        "since": since,
        "cards_opened": opened,
        "cards_closed": closed,
        "instruction_funnel": funnel,
        "explicit_acknowledgments": explicit_acknowledgments,
        "changed_my_decision_count": (
            changed_my_decision_count if north_star_available else None
        ),
        "north_star_available": north_star_available,
        "what_this_means": (
            "Unavailable until a known card has an explicit true/false "
            "changed_my_decision acknowledgment in the window."
        ) if not north_star_available else (
            "Latest explicit acknowledgment per known episode only. "
            "Inferred dispositions never count. Instruction funnel counts "
            "unique timestamped instruction/state events, not card snapshots."
        ),
    }
