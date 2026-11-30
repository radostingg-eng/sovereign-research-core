"""Per-name memory packets in NEXT_RUN, cited and checked (#416, item 6).

Brain review item 6 (2026-10-27): the memory_retrieval stage cited a prior
cycle in 5 of 125 runs, and 12 of 14 stage outputs were never fed back. The
journal remembers a great deal per name; nothing put it in front of the host
at the moment it decides on that name. This module does, and then checks the
host used it honestly.

Packets (``build_memory_packets``, ``attach_memory_packets``). For the names
in the run's work (NEXT_RUN candidates, fired triggers and due forecasts,
new_name_slot suggestions, the roll queue, rules_due, premium_hints and
risk_flags, in that order) the Mac reads the journal (read-only) and joins,
per name: its decisions (date, status, the decision card's status and next
trigger), the opportunity's state and next active trigger, open forecasts
and resolved outcomes with Brier, staged instructions and their lifecycle,
approved rule lines and flagged rule checks, change conditions and their
latest review, adversarial disputes, lessons and active memory claims,
active nightly lessons (runtime/nightly_lessons.py, keyed by the journal
record of their newest evidence), and the newest findings. Each group is an object keyed by the journal record id
of the item (``finding:<id>`` for a finding of a persisted decision stage),
so the host cites by copying a key. Values are one line: dates, statuses,
instruction action and contract description (symbol, expiry, strike: public
on the decision cards) and host text with amounts, quantities and account
clauses scrubbed. Never a quantity, limit price, weight, cash or NLV
figure. At most ``MAX_PACKET_BYTES`` of compact JSON per name (least
important groups are cut first) and ``MAX_PACKET_NAMES`` names with any
history; a name with none gets no packet. Packets only fill NEXT_RUN's
headroom: they are added after every other section is final and a packet
that would push NEXT_RUN over its byte budget is left out and named in
``omissions``, so they never trim another section.

Citations (``memory_citation_errors``). From ``MEMORY_CITATIONS_EFFECTIVE_AT``
(the cycle's own effective ``as_of``, strictly after; never the wall clock),
admission reads the full review's memory_retrieval stage output:
``memory_ids`` (packet keys the host used) and the statement
``memory changed: <what>`` or ``memory changed nothing because <reason>``
(``memory_changed``, else the summary or observations). In a compact-v1
stage_status row the ids are read from the summary text. A cited id is
valid when a journal record with that id (or a decision stage that carries
that finding) was created at or before the cycle's ``as_of`` and is not one
of the cycle's own records, so a later pass re-admitting the same cycle
finds the same answer. An unknown id is a QUALITY warning
(``cited_memory_id_unknown``): admission drops it from ``memory_ids`` (in a
compact summary it is only warned on) and the cycle goes through; a
missing statement is a warning only (``cited_memory_change_missing``).
Pre-cutover cycles are untouched byte for byte.

Counters (``citation_counters``): over the full reviews whose cycle started
in the last 7 days, how many cite at least one valid id, how many distinct
ids were fabricated (cited but unknown, including those admission dropped),
and how many state "memory changed:" with a valid id. NEXT_RUN carries them
as ``memory_citations_7d``, with ``id_check`` saying whether admission
already drops unknown ids or only counts them before the cutover;
``ops/brain_report.py`` prints them daily.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Mapping, Sequence

from .book_events import canonical_underlying
from .compact_stage_status import is_compact_stage_output
from .cutover_activation import revision_active
from .timestamps import effective_as_of, parse_iso_timestamp

MEMORY_PACKETS_KEY = "memory_packets"
MEMORY_COUNTERS_KEY = "memory_citations_7d"
MAX_PACKET_NAMES = 5
MAX_PACKET_BYTES = 2048
TEXT_CHARS = 90
COUNTER_DAYS = 7
MEMORY_CITATIONS_EFFECTIVE_AT = "2026-10-31T00:00:00Z"
MEMORY_STAGE_ID = "memory_retrieval"
MEMORY_IDS_FIELD = "memory_ids"
MEMORY_CHANGED_FIELD = "memory_changed"
UNKNOWN_ID_CODE = "cited_memory_id_unknown"
IDS_INVALID_CODE = "cited_memory_ids_invalid"
CHANGE_MISSING_CODE = "cited_memory_change_missing"
SUMMARY_WHERE = "summary"
MAX_ID_CHARS = 200
# (group, cap), most important first; a packet over budget loses items from
# the last non-empty group first.
GROUPS = (
    ("decisions", 3), ("idea", 2), ("forecasts", 3), ("instructions", 3),
    ("rules", 2), ("conditions", 2), ("disputes", 2), ("lessons", 2),
    ("nightly_lessons", 2), ("findings", 3),
)

_INFORMATIVE_REVISIT = frozenset({"partially_resolved", "resolved"})
_CYCLE_START = re.compile(r"cycle-(\d{8}T\d{6})Z")
_ID_TOKEN = re.compile(
    r"(?<![A-Za-z0-9_-])(?:cycle-stage|cycle-receipt|forecast|forecast-outcome"
    r"|opportunity-event|adversarial-dispute|order-instruction|lifecycle"
    r"|rule-check|finding|lesson|memory|research-memory|goal)"
    r":[A-Za-z0-9][A-Za-z0-9._:@-]*")
_CHANGED = re.compile(r"\bmemory changed(?::| nothing because\b)", re.I)
_CHANGED_ACTION = re.compile(r"\bmemory changed:", re.I)
_ACCOUNT_CLAUSE = re.compile(
    r"[^.;\n]*\b(?:net liquidation|NLV|buying power|cash balance|available "
    r"funds|excess liquidity|maintenance margin|margin requirement|unrealized"
    r"|realized p&?l|p&l|pnl|cost basis|average cost|account value|account "
    r"id|portfolio weight|weight_pct|cash_pct|of the book|of the portfolio)"
    r"\b[^.;\n]*", re.I)
_QUANTITY = re.compile(
    r"\b\d[\d,]*(?:\.\d+)?\s*(?:x\s+)?(?:[A-Z][A-Z0-9.]{0,5}\s+)?"
    r"(?:shares?|contracts?|lots?)\b", re.I)
_AMOUNT = re.compile(
    r"[$\u20ac\u00a3]\s?\d[\d,.]*(?:\s?(?:k|m|bn|b|million|billion)\b)?"
    r"|\b\d[\d,.]*\s?(?:USD|EUR|GBP|CHF|CZK)\b", re.I)
_ACCOUNT_ID = re.compile(r"\b(?:U|DU|F)\d{5,9}\b")


# --------------------------------------------------------------- helpers

def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _payload(record: Mapping[str, Any]) -> Mapping[str, Any]:
    return _map(record.get("payload"))


def _day(value: Any) -> str:
    parsed = parse_iso_timestamp(value) if isinstance(value, str) else None
    if parsed is None or parsed.tzinfo is None:
        return "?"
    return parsed.astimezone(timezone.utc).date().isoformat()


def _cycle_start(cycle_id: Any) -> datetime | None:
    match = _CYCLE_START.search(str(cycle_id or ""))
    if not match:
        return None
    return datetime.strptime(match.group(1), "%Y%m%dT%H%M%S").replace(
        tzinfo=timezone.utc)


def _line(value: Any, limit: int = TEXT_CHARS) -> str:
    """One scrubbed line: never an amount, quantity or account clause."""
    text = " ".join(str(value or "").split())
    text = _ACCOUNT_CLAUSE.sub(" [account detail omitted]", text)
    text = _AMOUNT.sub("[amount]", text)
    text = _QUANTITY.sub("[qty]", text)
    text = _ACCOUNT_ID.sub("[account]", text)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


def _num(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "?"
    return f"{value:g}"


def symbol(value: Any) -> str | None:
    """A plain underlying symbol, or None for anything else."""
    name = canonical_underlying(value)
    if not name or not re.fullmatch(r"[A-Z][A-Z0-9]{0,5}(?: [A-Z])?", name):
        return None
    return name


def _id_names(text: Any, name: str) -> bool:
    """``opportunity-qkvq-covered-...`` names QKVQ (3+ character names)."""
    compact = name.lower().replace(" ", "")
    return len(compact) >= 3 and compact in re.split(
        r"[^a-z0-9]+", str(text or "").lower())


def _mentions(text: Any, name: str) -> bool:
    """The upper-case symbol as a whole word in host text (3+ characters,
    so a ticker like ``A`` or ``ON`` is never read out of prose)."""
    return len(name) >= 3 and re.search(
        rf"(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z0-9])",
        str(text or "")) is not None


def _record_cycle(record: Mapping[str, Any]) -> str:
    cycle_id = _text(_payload(record).get("cycle_id"))
    if cycle_id:
        return cycle_id
    for ref in _list(record.get("caused_by")):
        if isinstance(ref, str) and ref.startswith("cycle-receipt:"):
            return ref.split(":", 1)[1]
    return ""


# ---------------------------------------------------------- journal index

class _Journal:
    """The journal records a packet reads, bucketed once per NEXT_RUN."""

    def __init__(self, records: Sequence[Any]):
        by_type: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
        for record in records:
            if isinstance(record, Mapping) and _text(record.get("record_id")):
                by_type[_text(record.get("record_type"))].append(record)
        self.by_type = by_type
        self.decisions = [
            record for record in by_type.get("cycle_stage", ())
            if _text(record.get("record_id")).endswith(":decision")
            and isinstance(_payload(record).get("output"), Mapping)
        ]
        self.decision_ids = {_text(r.get("record_id")) for r in self.decisions}
        self.receipt_ids = {
            _text(r.get("record_id")) for r in by_type.get("cycle_receipt", ())}
        # cycle -> structured names: staged symbol, idea instrument,
        # forecast instrument.
        self.cycle_names: dict[str, set[str]] = defaultdict(set)
        for record in self.decisions:
            name = symbol(_map(_map(_payload(record).get("output")).get(
                "instruction")).get("symbol"))
            if name:
                self.cycle_names[_record_cycle(record)].add(name)
        self.opportunity_names: dict[str, str] = {}
        self.latest_event: dict[str, Mapping[str, Any]] = {}
        for record in by_type.get("opportunity_event", ()):
            payload = _payload(record)
            opportunity_id = _text(payload.get("opportunity_id"))
            name = symbol(_map(payload.get("identity")).get("instrument"))
            if opportunity_id:
                self.latest_event[opportunity_id] = record
                if name:
                    self.opportunity_names[opportunity_id] = name
            # A revisit row copied from the template unchanged is no sign
            # the cycle worked the idea (work_order round 2 L9).
            worked = (payload.get("from_state") != payload.get("to_state")
                      or _text(_map(payload.get("revisit")).get("result"))
                      in _INFORMATIVE_REVISIT)
            if name and worked:
                self.cycle_names[_record_cycle(record)].add(name)
        self.forecast_names: dict[str, str] = {}
        for record in by_type.get("forecast_registered", ()):
            payload = _payload(record)
            name = symbol(_map(_map(payload.get("metric")).get("source")).get(
                "instrument_ref")) or self.opportunity_names.get(
                    _text(payload.get("opportunity_id")))
            if name:
                self.forecast_names[_text(payload.get("forecast_id"))] = name
                self.cycle_names[_record_cycle(record)].add(name)
        # (cycle, instruction id) -> symbol, for lifecycle and rule checks.
        self.instruction_names: dict[tuple[str, str], str] = {}
        for record in by_type.get("order_instruction_event", ()):
            payload = _payload(record)
            name = symbol(_map(payload.get("instruction")).get("symbol"))
            if name:
                self.instruction_names[(
                    _record_cycle(record),
                    _text(str(payload.get("instruction_id") or "")))] = name

    def decision_ref(self, cycle_id: str) -> str | None:
        for ref in (f"cycle-stage:{cycle_id}:decision",
                    f"cycle-receipt:{cycle_id}"):
            if ref in self.decision_ids or ref in self.receipt_ids:
                return ref
        return None


# ---------------------------------------------------------------- groups

def _decisions(journal: _Journal, name: str,
               cards: Sequence[Any]) -> tuple[dict[str, str], list]:
    """Up to three decisions on the name, newest first: decisions that
    staged it, worked its idea or forecast it before ones whose rationale
    only mentions it, and the decision behind each of its cards."""
    structural = [r for r in reversed(journal.decisions)
                  if name in journal.cycle_names.get(_record_cycle(r), ())]
    seen = {id(r) for r in structural}
    mentioned = [r for r in reversed(journal.decisions)
                 if id(r) not in seen and _mentions(_text(_map(
                     _payload(r).get("output")).get("rationale"))[:600], name)]
    matched = [*structural, *mentioned]
    card_by_cycle: dict[str, Mapping[str, Any]] = {}
    for raw in cards:
        card = _map(raw)
        subject = _text(card.get("subject"))
        if (symbol(subject) == name or _id_names(card.get("card_id"), name)
                or _id_names(subject, name)):
            card_by_cycle.setdefault(_text(card.get("latest_cycle_id")), card)
    chosen = [r for r in matched if _record_cycle(r) in card_by_cycle][:3]
    picked = {id(r) for r in chosen}
    chosen += [r for r in matched if id(r) not in picked][:3 - len(chosen)]
    chosen.sort(key=lambda r: _text(r.get("created_at")), reverse=True)
    group: dict[str, str] = {}
    for record in chosen:
        output = _map(_payload(record).get("output"))
        card = card_by_cycle.get(_record_cycle(record))
        card_text = ""
        if card:
            card_text = (f" card {card.get('status') or card.get('card_kind')}"
                         + (", needs action" if card.get("needs_action") else "")
                         + (f", next: {_line(card.get('next_trigger'), 60)}"
                            if _text(card.get("next_trigger")) else ""))
        group[_text(record.get("record_id"))] = (
            f"{_day(record.get('created_at'))} "
            f"{output.get('decision_status') or '?'}{card_text}: "
            + _line(output.get("rationale"), 90))
    return group, matched


def _idea(journal: _Journal, name: str) -> dict[str, str]:
    rows = []
    for opportunity_id, record in journal.latest_event.items():
        if (journal.opportunity_names.get(opportunity_id) != name
                and not _id_names(opportunity_id, name)):
            continue
        payload = _payload(record)
        trigger = next((
            _map(row) for row in _list(_map(payload.get("research_state")).get(
                "review_triggers"))
            if _text(_map(row).get("status")) == "active"), {})
        text = (f"{_day(payload.get('observed_at') or record.get('created_at'))}"
                f" {payload.get('to_state') or '?'} {opportunity_id}")
        if trigger:
            text += (f"; trigger {_text(trigger.get('id'))}: "
                     + _line(trigger.get("condition"), 80))
        rows.append((_text(record.get("created_at")),
                     _text(record.get("record_id")), text))
    return {key: text for _at, key, text in sorted(rows, reverse=True)}


def _forecasts(journal: _Journal, name: str) -> dict[str, str]:
    outcomes = {
        _text(_payload(r).get("forecast_id")): r
        for r in journal.by_type.get("forecast_outcome", ())}
    open_rows, resolved = [], []
    for record in journal.by_type.get("forecast_registered", ()):
        payload = _payload(record)
        forecast_id = _text(payload.get("forecast_id"))
        if (journal.forecast_names.get(forecast_id) != name
                and not _id_names(forecast_id, name)):
            continue
        p = payload.get("confidence_probability")
        horizon = _map(payload.get("horizon"))
        outcome = outcomes.get(forecast_id)
        if outcome is None:
            open_rows.append((_text(horizon.get("target_at")),
                              _text(record.get("record_id")),
                              f"open, target {_day(horizon.get('target_at'))}"
                              f", p {_num(p)}: "
                              + _line(horizon.get("label"), 70)))
            continue
        result = _payload(outcome)
        observed = result.get("resolved_outcome")
        if result.get("invalidated"):
            score = "invalidated"
        elif observed in (0, 1) and isinstance(p, (int, float)):
            score = (f"outcome {observed}, p {_num(p)}, "
                     f"Brier {(float(p) - observed) ** 2:.3f}")
        else:
            score = f"outcome {_num(observed)}, p {_num(p)}"
        resolved.append((_text(outcome.get("created_at")),
                         _text(outcome.get("record_id")),
                         f"{_day(result.get('observed_at') or outcome.get('created_at'))}"
                         f" resolved {forecast_id}: {score}"))
    rows = sorted(open_rows) + sorted(resolved, reverse=True)
    return {key: text for _at, key, text in rows}


def _instructions(journal: _Journal, name: str) -> dict[str, str]:
    latest: dict[str, tuple[str, str, str]] = {}
    for record in journal.by_type.get("order_instruction_event", ()):
        payload = _payload(record)
        instruction = _map(payload.get("instruction"))
        if symbol(instruction.get("symbol")) != name:
            continue
        instruction_id = _text(str(payload.get("instruction_id") or ""))
        verified = (", verified present" if payload.get("verified_present")
                    else ", verified absent" if payload.get("verified_absent")
                    else "")
        latest[instruction_id] = (
            _text(record.get("created_at")), _text(record.get("record_id")),
            f"{_day(payload.get('at') or record.get('created_at'))} "
            f"{payload.get('operation') or '?'} instruction {instruction_id}: "
            f"{instruction.get('action') or '?'} "
            + _line(instruction.get("contract_description"), 60) + verified)
    for record in journal.by_type.get("lifecycle_event", ()):
        payload = _payload(record)
        instruction_id = _text(str(_map(payload.get("metadata")).get(
            "ibkr_instruction_id") or ""))
        named = journal.instruction_names.get(
            (_text(payload.get("recommendation_id")), instruction_id))
        if named is None:
            named = next((
                symbol(_map(_map(row).get("result")).get("symbol"))
                for row in _list(payload.get("evidence"))
                if symbol(_map(_map(row).get("result")).get("symbol"))), None)
        if named != name or not instruction_id:
            continue
        key = f"lifecycle {instruction_id}"
        latest[key] = (
            _text(record.get("created_at")), _text(record.get("record_id")),
            f"{_day(record.get('created_at'))} instruction {instruction_id} "
            f"{payload.get('from_state') or '?'} -> "
            f"{payload.get('to_state') or '?'}")
    rows = sorted(latest.values(), reverse=True)
    return {key: text for _at, key, text in rows}


def _rules(journal: _Journal, name: str,
           rules: Mapping[str, Any]) -> dict[str, str]:
    approved = {
        _text(_map(row).get("rule_id")) for row in _list(rules.get("approved"))}
    approved.discard("")
    group: dict[str, str] = {}
    for rule_id, lines in sorted(_map(rules.get("rule_lines")).items()):
        if rule_id not in approved:
            continue
        for line in _list(lines):
            line = _map(line)
            ref = journal.decision_ref(_text(line.get("cycle_id")))
            if ref and symbol(line.get("underlying")) == name:
                group[ref] = (group.get(ref, "") + "; " if ref in group
                              else "") + f"rule line {rule_id}"
    for record in reversed(journal.by_type.get("rule_check", ())):
        payload = _payload(record)
        if (_text(payload.get("rule_id")) not in approved
                or payload.get("result") != "flagged"):
            continue
        named = journal.instruction_names.get((
            _text(payload.get("cycle_id")),
            _text(str(payload.get("instruction_id") or ""))))
        if named == name:
            group[_text(record.get("record_id"))] = (
                f"{_day(payload.get('decided_at') or record.get('created_at'))}"
                f" {payload.get('rule_id')} flagged instruction "
                f"{payload.get('instruction_id')}")
    return group


def _conditions(journal: _Journal, matched: Sequence[Mapping[str, Any]],
                name: str) -> dict[str, str]:
    reviews: dict[str, tuple[Mapping[str, Any], Mapping[str, Any]]] = {}
    for record in journal.decisions:
        for row in _list(_map(_payload(record).get("output")).get(
                "change_condition_reviews")):
            condition_id = _text(_map(row).get("condition_id"))
            if condition_id:
                reviews[condition_id] = (record, _map(row))
    observed, rest = [], []
    seen: set[str] = set()
    for record in matched[:3]:
        for row in _list(_map(_payload(record).get("output")).get(
                "change_conditions")):
            row = _map(row)
            condition_id = _text(row.get("id"))
            if not condition_id or condition_id in seen or not (
                    _id_names(condition_id, name)
                    or _mentions(row.get("condition"), name)
                    or journal.cycle_names.get(_record_cycle(record)) == {name}):
                continue
            seen.add(condition_id)
            review = reviews.get(condition_id)
            if review is None:
                rest.append((_text(record.get("record_id")),
                             f"{condition_id} open since "
                             f"{_day(record.get('created_at'))}: "
                             + _line(row.get("condition"), 90)))
                continue
            source, verdict = review
            entry = (_text(source.get("record_id")),
                     f"{condition_id} {verdict.get('status') or '?'} "
                     f"{_day(source.get('created_at'))}: "
                     + _line(verdict.get("rationale")
                             or row.get("condition"), 90))
            (observed if verdict.get("status") == "observed"
             else rest).append(entry)
    group: dict[str, str] = {}
    for key, text in [*observed, *rest]:
        group[key] = f"{group[key]} | {text}" if key in group else text
    return group


def _disputes(journal: _Journal, name: str) -> dict[str, str]:
    group: dict[str, str] = {}
    for record in reversed(journal.by_type.get("adversarial_dispute", ())):
        payload = _payload(record)
        text = (f"{payload.get('adversarial_position') or ''} "
                f"{payload.get('emerging_position') or ''}")
        if not (_mentions(text, name)
                or _id_names(payload.get("dispute_id"), name)
                or journal.opportunity_names.get(
                    _text(payload.get("opportunity_id"))) == name):
            continue
        group[_text(record.get("record_id"))] = (
            f"{_day(record.get('created_at'))} decision "
            + ("changed" if payload.get("final_decision_changed")
               else "not changed")
            + ": " + _line(payload.get("emerging_position")))
    return group


def _lessons(journal: _Journal, name: str) -> dict[str, str]:
    rows = []
    for record in journal.by_type.get("lesson", ()):
        payload = _payload(record)
        if _mentions(payload.get("lesson"), name):
            rows.append((_text(record.get("created_at")),
                         _text(record.get("record_id")),
                         f"{_day(record.get('created_at'))} lesson "
                         f"{payload.get('status') or 'held'}: "
                         + _line(payload.get("lesson"))))
    for record_type in ("memory", "research_memory"):
        for record in journal.by_type.get(record_type, ()):
            payload = _payload(record)
            if _mentions(payload.get("claim"), name):
                rows.append((_text(record.get("created_at")),
                             _text(record.get("record_id")),
                             f"{_day(payload.get('as_of') or record.get('created_at'))}"
                             f" {record_type} {payload.get('status') or '?'}, "
                             f"confidence {_num(payload.get('confidence'))}: "
                             + _line(payload.get("claim"))))
    return {key: text for _at, key, text in sorted(rows, reverse=True)}


def _findings(journal: _Journal, name: str) -> dict[str, str]:
    group: dict[str, str] = {}
    for record in reversed(journal.decisions):
        for row in _list(_map(_payload(record).get("output")).get("findings")):
            row = _map(row)
            finding_id = _text(row.get("id"))
            key = f"finding:{finding_id}"
            if not finding_id or key in group:
                continue
            if _mentions(row.get("statement"), name) or _id_names(
                    finding_id, name):
                group[key] = (f"{_day(record.get('created_at'))}: "
                              + _line(row.get("statement")))
        if len(group) >= 3:
            break
    return group


# ---------------------------------------------------------------- packets

def _compact_size(value: Any) -> int:
    return len(json.dumps(value).encode("utf-8"))


def build_packet(
    name: str, sources: Sequence[str], journal: _Journal, *,
    cards: Sequence[Any] = (), rules: Mapping[str, Any] | None = None,
    lesson_book: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """One name's packet, or None when the journal has nothing on it."""
    from .nightly_lessons import packet_lessons
    decisions, matched = _decisions(journal, name, cards)
    groups = {
        "decisions": decisions,
        "idea": _idea(journal, name),
        "forecasts": _forecasts(journal, name),
        "instructions": _instructions(journal, name),
        "rules": _rules(journal, name, _map(rules)),
        "conditions": _conditions(journal, matched, name),
        "disputes": _disputes(journal, name),
        "lessons": _lessons(journal, name),
        "nightly_lessons": packet_lessons(lesson_book, name),
        "findings": _findings(journal, name),
    }
    packet: dict[str, Any] = {"name": name, "in": "; ".join(sources)}
    for group, cap in GROUPS:
        items = dict(list(groups[group].items())[:cap])
        if items:
            packet[group] = items
    if len(packet) == 2:
        return None
    for group, _cap in reversed(GROUPS):
        while group in packet and _compact_size(packet) > MAX_PACKET_BYTES:
            items = packet[group]
            items.pop(next(reversed(items)))
            if not items:
                del packet[group]
    return packet


def work_names(
    order: Mapping[str, Any], journal: _Journal,
) -> list[tuple[str, list[str]]]:
    """The names in this run's work, most pressing first, with where each
    appears."""
    names: dict[str, list[str]] = {}

    def add(value: Any, source: str) -> None:
        name = symbol(value)
        if name:
            sources = names.setdefault(name, [])
            if source not in sources:
                sources.append(source)

    for row in _list(order.get("candidates")):
        row = _map(row)
        kind, row_id = _text(row.get("kind")), _text(row.get("id"))
        if kind == "premium" and row_id.startswith("premium-"):
            add(row_id[len("premium-"):], "candidate premium")
        elif kind == "queued_roll" and row_id.startswith("roll-"):
            add(row_id[len("roll-"):], "candidate queued_roll")
        elif kind == "opportunity":
            add(journal.opportunity_names.get(row_id), "candidate opportunity")
        elif kind == "forecast":
            add(journal.forecast_names.get(row_id), "candidate forecast")
    for row in _list(order.get("fired_triggers")):
        add(journal.opportunity_names.get(_text(_map(row).get(
            "opportunity_id"))), "fired_trigger")
    for row in _list(order.get("due_forecasts")):
        add(journal.forecast_names.get(_text(_map(row).get("forecast_id"))),
            "due_forecast")
    for duty in _list(order.get("duties")):
        if _text(_map(duty).get("id")) == "new_name_slot":
            for row in _list(_map(duty).get("suggestions")):
                add(_map(row).get("symbol"), "new_name_slot")
    queue = [_map(row) for row in _list(order.get("roll_queue"))]
    for row in queue:
        if row.get("disposition") in ("queued", "staged"):
            add(row.get("underlying"), f"roll_queue {row.get('disposition')}")
    for row in _list(order.get("rules_due")):
        if _map(row).get("status") == "due":
            add(_map(row).get("underlying"), "rules_due")
    for section in ("premium_hints", "risk_flags"):
        for row in _list(order.get(section)):
            add(_map(row).get("underlying"), f"{section} {_map(row).get('type')}")
    for row in queue:
        add(row.get("underlying"), f"roll_queue {row.get('disposition')}")
    return list(names.items())


def build_memory_packets(
    order: Mapping[str, Any], records: Sequence[Any], *,
    feedback: Mapping[str, Any] | None = None,
    lesson_book: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Packets for the first MAX_PACKET_NAMES work names with history."""
    feedback = _map(feedback)
    journal = _Journal(records)
    cards = _list(_map(feedback.get("decision_cards")).get("cards"))
    rules = _map(feedback.get("rules"))
    packets = []
    for name, sources in work_names(order, journal):
        packet = build_packet(name, sources, journal, cards=cards,
                              rules=rules, lesson_book=lesson_book)
        if packet is not None:
            packets.append(packet)
        if len(packets) >= MAX_PACKET_NAMES:
            break
    return packets


def attach_memory_packets(
    order: dict[str, Any], records: Sequence[Any], *,
    feedback: Mapping[str, Any] | None = None,
    now: datetime | None = None, max_bytes: int,
    lesson_book: Mapping[str, Any] | None = None,
) -> None:
    """Add the counters and the packets that fit in NEXT_RUN's headroom.

    Never trims another section: anything that would push the serialized
    order over ``max_bytes`` is left out and named in ``omissions``.
    """
    def size() -> int:
        # The host's NEXT_RUN file (runtime/next_run_diet.py).
        from .next_run_diet import host_bytes
        return host_bytes(order)

    now = now or datetime.now(timezone.utc)
    try:
        counters = citation_counters(records, now=now)
        packets = build_memory_packets(order, records, feedback=feedback,
                                       lesson_book=lesson_book)
    except Exception as error:  # noqa: BLE001 - advisory section only
        omissions = list(order.get("omissions") or [])
        omissions.append(
            f"memory_packets: {type(error).__name__}: {error}"[:240])
        order["omissions"] = sorted(set(omissions))
        if size() > max_bytes:
            order["omissions"] = omissions[:-1]
        return
    order[MEMORY_COUNTERS_KEY] = {
        **{key: counters[key] for key in (
            "full_reviews", "citing_valid", "fabricated_ids",
            "memory_changed")},
        "id_check": citation_check_state(now)}
    if size() > max_bytes:
        del order[MEMORY_COUNTERS_KEY]
    order[MEMORY_PACKETS_KEY] = []
    left_out = []
    for packet in packets:
        order[MEMORY_PACKETS_KEY].append(packet)
        if size() > max_bytes:
            order[MEMORY_PACKETS_KEY].pop()
            left_out.append(packet["name"])
    if not order[MEMORY_PACKETS_KEY] and size() > max_bytes:
        # 2026-10-29: an empty list that did not fit took NEXT_RUN to
        # 24,013 bytes, over its 24,000-byte budget.
        del order[MEMORY_PACKETS_KEY]
    if left_out:
        previous = list(order.get("omissions") or [])
        order["omissions"] = sorted(set(previous) | {(
            f"memory_packets: {', '.join(left_out)} omitted to fit "
            f"{max_bytes}-byte budget")[:240]})
        if size() > max_bytes:
            order["omissions"] = previous


# ------------------------------------------------------------- citations

def _after_cutover(value: Any) -> bool:
    observed = parse_iso_timestamp(value) if isinstance(value, str) else None
    cutover = parse_iso_timestamp(MEMORY_CITATIONS_EFFECTIVE_AT)
    return (observed is not None and observed.tzinfo is not None
            and cutover is not None and observed > cutover
            and revision_active("memory_citations", observed,
                                MEMORY_CITATIONS_EFFECTIVE_AT))


def citation_check_state(now: datetime) -> str:
    """Whether admission drops unknown cited ids yet, for the host and the
    operator next to the counters (round 6 L40). Read side only: admission
    still decides by each cycle's own as_of (``memory_citations_apply``)."""
    if _after_cutover(now.astimezone(timezone.utc).isoformat()):
        return "enforced"
    return ("observation only (counted, not dropped or warned); enforced "
            f"for cycles after {MEMORY_CITATIONS_EFFECTIVE_AT}")


def memory_citations_apply(data: Any) -> bool:
    """True when this cycle's effective as_of is strictly after the cutover;
    a missing or unparseable as_of stays on the pre-cutover side."""
    return isinstance(data, Mapping) and _after_cutover(effective_as_of(data))


def memory_stage_output(data: Mapping[str, Any]) -> dict[str, Any] | None:
    for row in _list(data.get("cognitive_stages")):
        if isinstance(row, Mapping) and row.get("stage_id") == MEMORY_STAGE_ID:
            output = row.get("output")
            return output if isinstance(output, dict) else None
    return None


def _id_text(value: Any) -> str:
    return value[:MAX_ID_CHARS] if isinstance(value, str) else ""


def _texts(output: Mapping[str, Any]) -> list[str]:
    return [text for text in (
        _text(output.get(MEMORY_CHANGED_FIELD)), _text(output.get("summary")),
        *(_text(item) for item in _list(output.get("observations"))),
    ) if text]


def text_ids(output: Mapping[str, Any]) -> list[str]:
    """Journal-id-shaped tokens in a compact-v1 summary."""
    found: list[str] = []
    for text in _list(output.get("observations")):
        for token in _ID_TOKEN.findall(str(text)):
            token = token.rstrip(".,;:)")
            if token not in found:
                found.append(token)
    return found


def cited_ids(output: Mapping[str, Any]) -> list[tuple[str, Any]]:
    """(where, id) for every id the memory_retrieval output cites."""
    cited: list[tuple[str, Any]] = []
    ids = output.get(MEMORY_IDS_FIELD)
    if isinstance(ids, list):
        cited.extend((str(index), value) for index, value in enumerate(ids))
    if is_compact_stage_output(output):
        cited.extend((SUMMARY_WHERE, token) for token in text_ids(output))
    return cited


def change_statement(output: Mapping[str, Any]) -> str | None:
    """The host's "memory changed: ..." / "memory changed nothing because
    ..." text, or None."""
    return next((text for text in _texts(output) if _CHANGED.search(text)),
                None)


def _existing_ids(
    records: Iterable[Any], wanted: set[str], *, cutoff: datetime,
    cycle_id: str,
) -> set[str]:
    """The wanted ids the journal had at ``cutoff``, other than this
    cycle's own records."""
    findings = {ref[len("finding:"):] for ref in wanted
                if ref.startswith("finding:")}
    found: set[str] = set()
    for record in records:
        if not isinstance(record, Mapping):
            continue
        created = parse_iso_timestamp(record.get("created_at"))
        if created is None or created.tzinfo is None or created > cutoff:
            continue
        record_id = _text(record.get("record_id"))
        if cycle_id and (cycle_id in record_id
                         or _record_cycle(record) == cycle_id):
            continue
        if record_id in wanted:
            found.add(record_id)
        if findings and record_id.endswith(":decision"):
            for row in _list(_map(_payload(record).get("output")).get(
                    "findings")):
                finding_id = _text(_map(row).get("id"))
                if finding_id in findings:
                    found.add(f"finding:{finding_id}")
    return found


def memory_citation_errors(
    data: Mapping[str, Any], records: Sequence[Any] | None,
) -> list[str]:
    """QUALITY codes for the memory_retrieval citations of a post-cutover
    full review (validate_input calls this; never INTEGRITY)."""
    if records is None or not memory_citations_apply(data):
        return []
    output = memory_stage_output(data)
    if output is None:
        return []
    errors: list[str] = []
    if MEMORY_IDS_FIELD in output and not isinstance(
            output[MEMORY_IDS_FIELD], list):
        errors.append(f"{IDS_INVALID_CODE}:{MEMORY_STAGE_ID}")
    cited = cited_ids(output)
    cutoff = parse_iso_timestamp(effective_as_of(data))
    known = _existing_ids(
        records, {_id_text(value) for _where, value in cited},
        cutoff=cutoff, cycle_id=_text(data.get("cycle_id")),
    ) if cited and cutoff is not None else set()
    for where, value in cited:
        if not isinstance(value, str) or value not in known:
            errors.append(f"{UNKNOWN_ID_CODE}:{where}:{_id_text(value)}")
    if change_statement(output) is None:
        errors.append(f"{CHANGE_MISSING_CODE}:{MEMORY_STAGE_ID}")
    return errors


def drop_unknown_citation(
    data: Mapping[str, Any], parts: list[str],
    drop: Callable[[Any, int | None], bool],
) -> str | None:
    """Quarantine ``cited_memory_id_unknown:<index>:<id>``: drop that one
    id from memory_ids. Re-checks the gate and that the index still holds
    that id, so replaying against cleaned data drops nothing; a compact
    summary id (``summary``) is warned on only."""
    if not memory_citations_apply(data) or len(parts) < 2:
        return None
    try:
        index = int(parts[1])
    except ValueError:
        return None
    output = memory_stage_output(data)
    ids = output.get(MEMORY_IDS_FIELD) if output else None
    if (not isinstance(ids, list) or not 0 <= index < len(ids)
            or _id_text(ids[index]) != ":".join(parts[2:])):
        return None
    if drop(ids, index):
        return f"{MEMORY_STAGE_ID}.output.{MEMORY_IDS_FIELD}[{index}]"
    return None


def drop_invalid_citations(
    data: Mapping[str, Any], parts: list[str],
) -> str | None:
    """Quarantine ``cited_memory_ids_invalid``: memory_ids not a list."""
    output = memory_stage_output(data) if memory_citations_apply(data) else None
    if output is None or isinstance(output.get(MEMORY_IDS_FIELD, []), list):
        return None
    del output[MEMORY_IDS_FIELD]
    return f"{MEMORY_STAGE_ID}.output.{MEMORY_IDS_FIELD}"


def warn_only(data: Mapping[str, Any], parts: list[str]) -> str | None:
    return None


# -------------------------------------------------------------- counters

def citation_counters(
    records: Sequence[Any], *, now: datetime, days: int = COUNTER_DAYS,
) -> dict[str, Any]:
    """The last ``days`` of full reviews (cycle start in [now - days,
    now)): how many cite a valid id, distinct fabricated ids and
    memory-changed actions."""
    end = now.astimezone(timezone.utc)
    start = end - timedelta(days=days)
    created: dict[str, datetime] = {}
    owner: dict[str, str] = {}
    warned: dict[str, set[str]] = defaultdict(set)
    stages = []
    for record in records:
        if not isinstance(record, Mapping):
            continue
        record_id = _text(record.get("record_id"))
        at = parse_iso_timestamp(record.get("created_at"))
        if not record_id or at is None or at.tzinfo is None:
            continue
        cycle_id = _record_cycle(record)
        refs = [record_id]
        if record_id.endswith(":decision"):
            refs += [f"finding:{_text(_map(row).get('id'))}" for row in _list(
                _map(_payload(record).get("output")).get("findings"))
                if _text(_map(row).get("id"))]
        for ref in refs:
            if ref not in created:
                created[ref], owner[ref] = at, cycle_id
        if record_id.endswith(f":{MEMORY_STAGE_ID}"):
            stages.append((record, at))
        if record.get("record_type") == "cycle_receipt":
            for code in _list(_payload(record).get("admission_warnings")):
                parts = str(code).split(":")
                if parts[0] == UNKNOWN_ID_CODE and len(parts) > 2:
                    warned[cycle_id].add(":".join(parts[2:]))
    reviews = citing = changed = 0
    fabricated: set[tuple[str, str]] = set()
    changed_rows: list[tuple[str, str]] = []
    for record, at in stages:
        cycle_id = _record_cycle(record)
        started = _cycle_start(cycle_id) or at
        if not start <= started < end:
            continue
        reviews += 1
        output = _map(_payload(record).get("output"))
        valid = set()
        for _where, value in cited_ids(output):
            ref = _id_text(value)
            if (ref in created and created[ref] <= at
                    and owner.get(ref) != cycle_id and cycle_id not in ref):
                valid.add(ref)
            else:
                fabricated.add((cycle_id, ref))
        fabricated.update((cycle_id, ref) for ref in warned.get(cycle_id, ()))
        if valid:
            citing += 1
            statement = change_statement(output)
            if statement and _CHANGED_ACTION.search(statement):
                changed += 1
                changed_rows.append((cycle_id, statement))
    return {
        "window_days": days,
        "full_reviews": reviews,
        "citing_valid": citing,
        "fabricated_ids": len(fabricated),
        "memory_changed": changed,
        "changed": [
            {"cycle_id": cycle_id, "statement": statement}
            for cycle_id, statement in sorted(changed_rows, reverse=True)[:5]
        ],
    }
