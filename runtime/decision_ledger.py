"""Decision ledger: the operator's verdict on every decision card (#416, R9).

Retrospective 2026-10-28 (section B point 4, section E item 9): the system
was rewarded for volume (runs, findings, staged instructions). The reward
signal that matters is about decisions: did the operator transmit what was
staged, or reject it, and why. This module is that signal. It is a
projection of the journal, the decision cards (runtime/decision_cards.py)
and the operator's own channels (operator/instruction_answers.jsonl,
operator/dispositions.jsonl); it writes nothing and changes no admission.

Row. One per decision card that carried a staged IBKR instruction, and one
per decision card whose newest decision with a ``decision.instruction``
named a priced underlying there without staging it (prompts/host-task.md
PREMIUM ENGINE: "Nothing passes" is a decision): an explicit "do not sell".
A saved-instruction card's leg that a decision card already shows is not
counted twice. Each row carries the symbol, the contract words, the payoff
sentence at staging (the card's, else the creating run's own chain reads in
its archived candidate), the thesis version the staging decision cited in
``decision.thesis_version_id`` (or ``none``), the operator's verdict with
his reason words and time, and the host's own later withdrawal and its
reason.

Verdict, first match wins:

1. ``filled`` / ``transmitted``: broker evidence on a leg (a fill, a
   working or ended order). An order that ended unfilled was transmitted.
2. The operator's own word: his ``instruction_answers.jsonl`` line for the
   leg (the newest epoch of that id created at or before the answer: IBKR
   reuses ids), else a lifecycle row whose evidence is an ``operator
   confirmation``, else an explicit card disposition ``rejected`` (or
   ``accepted``). Words are his, verbatim, cut at ``MAX_WORDS_CHARS``.
3. ``withdrawn_by_host``: the host deleted the instruction itself (an
   accepted run's verified delete, a lifecycle ``deleted`` row without
   operator evidence, or a delete in an archived run, which
   instruction_chain reads as a destructive action). Its reason is the
   withdrawing run's decision rationale, or the delete's own explanation.
4. Any other end state the lifecycle recorded (``rejected``, ``deleted``,
   ``expired``) without operator words.
5. None: no verdict yet (``pending``). Gone from IBKR's saved list
   (``absent_from_listing``) is not a verdict.

A "do not sell" row takes only an explicit card disposition (``accepted``
means he agreed not to sell, ``rejected`` that he wanted the sale).

Frozen at staging (#416, DQ17). Everything above is a projection: a later
run that reaffirms a card changes the card's rationale and payoff. So when
the Mac admits a staging run (or a "do not sell" decision) it appends one
``decision_freeze`` journal record, ``decision-freeze:<cycle id>``, once and
never rewritten (``persist_decision_freeze``): the staging timestamp, the
recommendation words (the decision's rationale), the payoff sentence and
its numbers computed the way the card computes them (decision_cards.
staged_payoff: the name's latest thesis version the journal held when
the run completed), and the thesis version cited. Since schema 2
(2026-10-30) it also holds the payoff's judgement (``frozen_payoff``): the
version it was valued under, the thesis value per share, the keep,
roll, close and assignment values the payoff shows and whether that
judgement backs what was staged, and where its market odds' volatility
came from (``odds_source``, DQ4); version 1 records stay as written. The
record's journal ``created_at`` is when it was frozen.
Schema 3 retains both leg prices and terms, all four economic alternatives
and their unknowns in ``economics``. Account sizes stay out of the freeze.
Each row carries it as ``frozen`` (none for a staging run whose as_of is before
``FREEZE_EFFECTIVE_AT``: nothing is backfilled), and ``vs_frozen``
compares the operator's verdict with it: ``agreed`` or ``disagreed`` with
the frozen recommendation (a staged sale filled, transmitted or accepted;
a "do not sell" accepted), or ``frozen_after_verdict`` when the freeze is
not older than his answer, so it proves nothing. ``vs_frozen_payoff``
compares the same verdict with the frozen payoff's judgement. A host
withdrawal is not his verdict and is not compared.

Passing strikes (gate DQ4). A row on a name with a recorded thesis carries
``passing_strikes``: the version id and the line runtime/passing_strikes.py
derives this pass from that version and the newest accepted chain read at
the name's longest listed expiry (the lowest call and highest put strike
with a positive thesis value), so every staged and do-not-sell card names
what would pass now. Derived, never stored; ``build_ledger`` adds it on
request, the FEEDBACK pass from its own derivation.

Acceptance over ``WINDOW_DAYS`` counts verdicts dated in the window:
accepted (filled, transmitted or an explicit accept) over accepted plus
rejected, deleted and expired. Host withdrawals and deferrals are counted
apart and never enter the rate; rows without a verdict are counted as
pending. With a few decisions a week the rate is a direction, not a
statistic.

Lifecycle evidence joins a leg by instruction id inside the leg's epoch
window: from its creation time to the next creation time of the same id
(a row naming ``metadata.creation_time`` joins that epoch exactly).
"""
from __future__ import annotations

import json
import math
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .instruction_chain import cycle_start
from .timestamps import parse_iso_timestamp
from .operator_asks import informational

SCHEMA_VERSION = 1
SECTION = "decision_ledger"
WINDOW_DAYS = 30
MAX_LAST_VERDICTS = 10
MAX_WORDS_CHARS = 300
MAX_FEEDBACK_WORDS = 160
MAX_NEXT_RUN_WORDS = 90
MAX_REASON_CHARS = 200

FILLED = "filled"
TRANSMITTED = "transmitted"
REJECTED = "rejected"
DELETED = "deleted"
EXPIRED = "expired"
WITHDRAWN = "withdrawn_by_host"
ACCEPTED = "accepted"
DEFERRED = "deferred"
VERDICTS = (FILLED, TRANSMITTED, REJECTED, DELETED, EXPIRED, WITHDRAWN,
            ACCEPTED, DEFERRED)
ACCEPTED_VERDICTS = frozenset({FILLED, TRANSMITTED, ACCEPTED})
DECLINED_VERDICTS = (REJECTED, DELETED, EXPIRED)

KIND_SALE = "sale"
KIND_ROLL = "roll"
KIND_INSTRUCTION = "instruction"
KIND_NO_SALE = "do_not_sell"

BY_BROKER = "broker"
BY_ANSWER = "operator_answer"
BY_CONFIRMATION = "operator_confirmation"
BY_DISPOSITION = "operator_disposition"
BY_HOST = "host"
BY_LIFECYCLE = "lifecycle"

OPERATOR_TOOL = "operator confirmation"
NO_THESIS = "none"
_BROKER_FILLED = frozenset({"filled"})
_BROKER_SENT = frozenset({"transmitted", "partial", "order_ended_unfilled"})
_END_STATES = frozenset({REJECTED, DELETED, EXPIRED})
_LIFECYCLE_WORDS = {
    "rejected": REJECTED, "deleted": DELETED, "expired": EXPIRED,
    "submitted": TRANSMITTED, "executed": FILLED,
}
_CREATE_OPERATIONS = frozenset({"create", "recovered_create"})
_SALE_ACTIONS = frozenset({"SELL_TO_OPEN", "SELL"})

FREEZE_RECORD_TYPE = "decision_freeze"
# A frozen decision card counts as the freeze of the instruction it names
# when the Mac froze it at most this long before IBKR's creation (#914).
CARD_RECORD_TYPE = "decision_card"
CARD_LEAD = timedelta(hours=12)
FREEZE_RECORD_PREFIX = "decision-freeze"
FREEZE_AGENT = "sovereign-host"
# 3: public per-share economic inputs and every alternative, including
# unknowns. Earlier records are never backfilled or rewritten.
FREEZE_SCHEMA_VERSION = 3
ECONOMICS_EFFECTIVE_AT = datetime(2026, 11, 2, tzinfo=timezone.utc)
# Backfill nothing (operator, 2026-10-29): a staging run whose as_of is
# before this instant is never frozen.
FREEZE_EFFECTIVE_AT = datetime(2026, 10, 29, 2, 0, tzinfo=timezone.utc)
AGREED = "agreed"
DISAGREED = "disagreed"
FROZEN_LATE = "frozen_after_verdict"
_PAYOFF_WORDS = ("kind", "expiry", "new_expiry")

WHAT_THIS_MEANS = (
    "No chat approvals or reading acknowledgments. Stage a justified action "
    "as an instruction, never transmit it. His IBKR action is the verdict: "
    "transmitted or filled is accepted; deleted or absent_from_listing is "
    "rejected unless broker transmission evidence or a proven host withdrawal "
    "explains it; untouched stays open, including after its day. "
    "ibkr_verdict is this lifecycle projection, separate from volunteered "
    "words in verdict. Hold, nothing and do-not-sell are information, never "
    "open asks or missing verdicts; do not repeat unchanged information. "
    "Coverage and collateral actions need staged instructions, not memo "
    "approval requests. Never invent his reason from an IBKR action. "
    "One row per decision card that staged an IBKR instruction, or that "
    "named a priced underlying in decision.instruction without staging it "
    "(a decision not to sell). verdict: filled or transmitted (broker "
    "evidence) or volunteered words in the legacy answer channels, kept "
    "separately from ibkr_verdict. acceptance_30d counts IBKR outcomes "
    "only; host withdrawals and untouched instructions are counted apart. "
    "This is the reward signal about decisions, not volume: a sale he "
    "rejects counts against it, and so does staging one he would reject. "
    "thesis_scores: price context and driver wording after results, not "
    "business outcomes (thesis_premises) or horizon calibration. "
    "monthly_mark: status of the "
    "private monthly option-and-stock-path mark (ops/decision_mark.py), status "
    "words only. frozen: rows whose staging run's recommendation words, "
    "payoff and cited thesis were journaled once when the Mac admitted it "
    "(decision_freeze); vs_frozen on a verdict: agreed or disagreed with "
    "that frozen recommendation, or frozen_after_verdict (no proof); "
    "vs_frozen_payoff: agreed or disagreed with the frozen payoff's own "
    "judgement under the thesis the card used (a roll or close put first "
    "of keep, roll, close and accept assignment, a sale's thesis value "
    "above zero). "
    "passing_strikes: on a name with a recorded thesis, the strikes "
    "that pass under it on the newest accepted chain read, derived "
    "this pass (runtime/passing_strikes.py), never stored."
)


# ----------------------------------------------------------------- helpers

def _text(value: Any) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _payload(record: Mapping[str, Any]) -> Mapping[str, Any]:
    return _map(record.get("payload"))


def _aware(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    else:
        parsed = parse_iso_timestamp(value) if isinstance(value, str) else None
    if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _minute(value: Any) -> str:
    moment = _aware(value)
    return moment.strftime("%Y-%m-%d %H:%MZ") if moment else "?"


def clip(value: Any, limit: int) -> str:
    text = _text(value) if not isinstance(value, (Mapping, list)) else (
        _text(json.dumps(value, sort_keys=True)))
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


def _words(value: Any) -> str:
    """Operator words from an evidence result: a string, or an answer
    mapping with ``words``."""
    if isinstance(value, Mapping):
        return _text(value.get("words")) or _text(value.get("result"))
    return _text(value)


def _ticker(value: Any) -> str | None:
    text = _text(value).upper()
    return text if re.fullmatch(r"[A-Z][A-Z0-9]{0,5}(?:[ .][A-Z0-9]{1,2})?",
                                text) else None


def _instruction_symbol(instruction: Mapping[str, Any]) -> str | None:
    name = _ticker(instruction.get("symbol"))
    if name:
        return name
    words = _text(instruction.get("contract_description")).split()
    return _ticker(words[0]) if words else None


def _record_cycle(record: Mapping[str, Any]) -> str | None:
    for ref in record.get("caused_by") or ():
        if isinstance(ref, str) and ref.startswith("cycle-receipt:"):
            return ref.split(":", 1)[1] or None
    return _text(_payload(record).get("cycle_id")) or None


def _instruction_id(payload: Mapping[str, Any]) -> str:
    metadata = _map(payload.get("metadata"))
    for value in (metadata.get("ibkr_instruction_id"),
                  payload.get("instruction_id"),
                  payload.get("ibkr_instruction_id")):
        if isinstance(value, int) and not isinstance(value, bool):
            return str(value)
        if _text(value):
            return _text(value)
    return ""


def _contract_key(value: Any) -> frozenset[tuple[str, int]] | None:
    """A contract as (conid, signed ratio) pairs: a single conid is ratio 1,
    a rollCheck combo ``0;;;<conid>[@x]/<ratio>,...`` its legs; None when it
    is neither."""
    text = _text(value)
    if text.startswith("0;;;"):
        legs = re.findall(r"([1-9]\d*)(?:@[^/,]*)?/(-?[1-9]\d*)", text[4:])
        joined = ",".join(f"{conid}/{ratio}" for conid, ratio in legs)
        if not legs or re.sub(r"@[^/,]*", "", text[4:]) != joined:
            return None
        return frozenset((conid, int(ratio)) for conid, ratio in legs)
    match = re.fullmatch(r"([1-9]\d*)(?:@[^\s/,;]*)?", text)
    return frozenset({(match.group(1), 1)}) if match else None


def _underlying(value: Any) -> str:
    from .book_events import canonical_underlying

    return canonical_underlying(value) or ""


def _conids(contract: Any) -> frozenset[str]:
    from .instruction_chain import contract_conids

    return contract_conids(contract) or frozenset()


# ------------------------------------------------- staging sources (inputs)

class StagingSources:
    """The staging run's own candidate by cycle id: accepted inputs (given,
    or ``host_input/<cycle>.json``), then the archived candidates of
    ``instruction_chain.CandidateArchives`` (accepted sources, refused,
    pending). Read-only and cached."""

    def __init__(self, profile_root: Path | str | None = None, *,
                 accepted_inputs: Iterable[Any] = (),
                 archives: Any = None) -> None:
        self.input_dir = (Path(profile_root) / "host_input"
                          if profile_root is not None else None)
        staging = getattr(archives, "staging_dir", None)
        if staging is None and profile_root is not None:
            staging = Path(profile_root) / "host_staging"
        self.staging_dir = Path(staging) if staging is not None else None
        self._accepted = {
            _text(row.get("cycle_id")): row for row in accepted_inputs
            if isinstance(row, Mapping) and _text(row.get("cycle_id"))}
        self._cache: dict[str, list[Mapping[str, Any]]] = {}

    @staticmethod
    def _read(path: Path) -> Mapping[str, Any] | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            return None
        return data if isinstance(data, Mapping) else None

    def candidates(self, cycle_id: Any) -> list[Mapping[str, Any]]:
        """Every known candidate of the cycle, accepted first."""
        cycle_id = _text(cycle_id)
        if cycle_id in self._cache:
            return self._cache[cycle_id]
        found: list[Mapping[str, Any]] = []
        if cycle_id in self._accepted:
            found.append(self._accepted[cycle_id])
        # File names are built from the id: only a plain cycle id is read.
        if not re.fullmatch(r"cycle-[A-Za-z0-9._-]{1,120}", cycle_id):
            self._cache[cycle_id] = found
            return found
        if not found and self.input_dir is not None:
            data = self._read(self.input_dir / f"{cycle_id}.json")
            if data is not None:
                found.append(data)
        if self.staging_dir is not None:
            for folder in ("accepted_sources", "rejected", ""):
                directory = (self.staging_dir / folder if folder
                             else self.staging_dir)
                for path in sorted(directory.glob(f"{cycle_id}.*json")):
                    if path.name.endswith(".build.json"):
                        continue
                    data = self._read(path)
                    if data is not None and _text(
                            data.get("cycle_id")) in ("", cycle_id):
                        found.append(data)
        self._cache[cycle_id] = found
        return found

    def decision(self, cycle_id: Any, instruction_ids: Iterable[str] = (),
                 contracts: Iterable[Any] = ()) -> tuple[
                     Mapping[str, Any], Mapping[str, Any]] | None:
        """``(candidate, decision)`` of the cycle whose decision staged one
        of these instruction ids or contracts; the first candidate's when
        neither is known."""
        ids = {_text(str(value)) for value in instruction_ids} - {""}
        conids = frozenset().union(*(_conids(value) for value in contracts))
        candidates = self.candidates(cycle_id)
        for data in candidates:
            decision = _map(data.get("decision"))
            instruction = _map(decision.get("instruction"))
            staged = _text(str(decision.get("ibkr_instruction_id") or ""))
            if (staged and staged in ids) or (
                    conids and _conids(instruction.get("contract_id_ex"))
                    and _conids(instruction.get("contract_id_ex")) <= conids):
                return data, decision
        if candidates and not ids and not conids:
            return candidates[0], _map(candidates[0].get("decision"))
        return None


def cited_thesis(decision: Mapping[str, Any]) -> str:
    """``decision.thesis_version_id`` (runtime/thesis_required_sale.py
    CITE_FIELD), or ``none``."""
    from .thesis_required_sale import CITE_FIELD

    return _text(decision.get(CITE_FIELD)) or NO_THESIS


# ---------------------------------------------------------- journal index

class _Journal:
    """What the ledger reads from the journal, indexed once."""

    def __init__(self, records: Sequence[Mapping[str, Any]]) -> None:
        self.outputs: dict[str, Mapping[str, Any]] = {}
        self.versions: dict[str, Mapping[str, Any]] = {}
        self.receipts: dict[str, Mapping[str, Any]] = {}
        self.lifecycle: dict[str, list[tuple[datetime, Mapping[str, Any],
                                             str | None]]] = {}
        self.deletes: dict[str, list[tuple[datetime, str | None]]] = {}
        self.creates: dict[str, list[tuple[datetime, Mapping[str, Any]]]] = {}
        self.cycle_creates: dict[str, list[Mapping[str, Any]]] = {}
        self.freezes: dict[str, tuple[datetime | None, Mapping[str, Any],
                                      str]] = {}
        # Frozen decision cards (#914): (Mac freeze time, card, record id).
        self.cards: list[tuple[datetime, Mapping[str, Any], str]] = []
        self.theses: dict[str, list[tuple[datetime, str]]] = {}
        for record in records:
            if not isinstance(record, Mapping):
                continue
            kind = record.get("record_type")
            payload = _payload(record)
            if kind == "thesis_version":
                self.versions[_text(payload.get("version_id"))] = payload
                written = _aware(record.get("created_at"))
                if written is not None and _text(payload.get("version_id")):
                    self.theses.setdefault(_underlying(payload.get(
                        "symbol")), []).append(
                        (written, _text(payload.get("version_id"))))
            if kind == CARD_RECORD_TYPE:
                frozen_at = _aware(payload.get("frozen_at"))
                if frozen_at is not None and isinstance(
                        payload.get("card"), Mapping):
                    self.cards.append((frozen_at, payload["card"],
                                       _text(record.get("record_id"))))
            if kind == "cycle_stage" and _text(
                    payload.get("stage_id")) == "decision":
                cycle_id = _text(payload.get("cycle_id"))
                if cycle_id and isinstance(payload.get("output"), Mapping):
                    self.outputs[cycle_id] = payload["output"]
            elif kind == "cycle_receipt":
                cycle_id = _text(payload.get("cycle_id"))
                if cycle_id:
                    self.receipts[cycle_id] = payload
            elif kind == "lifecycle_event":
                instruction_id = _instruction_id(payload)
                at = (_aware(payload.get("at"))
                      or _aware(_map(payload.get("metadata")).get("at"))
                      or _aware(record.get("created_at")))
                if instruction_id and at is not None:
                    self.lifecycle.setdefault(instruction_id, []).append(
                        (at, payload, _record_cycle(record)))
            elif (kind == "order_instruction_event"
                  and payload.get("operation") in _CREATE_OPERATIONS
                  and payload.get("verified_present") is True):
                instruction_id = _instruction_id(payload)
                at = _aware(payload.get("at")) or _aware(
                    record.get("created_at"))
                if instruction_id and at is not None:
                    self.creates.setdefault(instruction_id, []).append(
                        (at, _map(payload.get("instruction"))))
                # A recovered create was a refused run's decision, never
                # the recovering run's: only a run's own create is frozen.
                cycle_id = (_text(payload.get("cycle_id"))
                            or _record_cycle(record))
                if (instruction_id and cycle_id
                        and payload.get("operation") == "create"):
                    self.cycle_creates.setdefault(cycle_id, []).append(
                        payload)
            elif kind == FREEZE_RECORD_TYPE:
                cycle_id = _text(payload.get("cycle_id"))
                if cycle_id and cycle_id not in self.freezes:
                    self.freezes[cycle_id] = (
                        _aware(record.get("created_at")), payload,
                        _text(record.get("record_id")))
            elif (kind == "order_instruction_event"
                  and payload.get("operation") == "delete"
                  and payload.get("verified_absent") is True):
                instruction_id = _instruction_id(payload)
                at = _aware(payload.get("at")) or _aware(
                    record.get("created_at"))
                if instruction_id and at is not None:
                    self.deletes.setdefault(instruction_id, []).append(
                        (at, _text(payload.get("cycle_id"))
                         or _record_cycle(record)))

    def create_terms(self, instruction_id: str, created: datetime | None,
                     starts: Sequence[datetime]) -> Mapping[str, Any]:
        """The verified create's own request for a leg (its epoch window,
        widened by the minutes a create is journaled before IBKR's
        creation time is read back)."""
        rows = self.creates.get(instruction_id, ())
        if created is None:
            return rows[-1][1] if rows else {}
        later = [moment for moment in starts if moment > created]
        found = [terms for at, terms in rows
                 if at >= created - timedelta(hours=1)
                 and (not later or at < later[0])]
        return found[0] if found else {}

    def frozen(self, cycles: Iterable[str | None],
               ids: Sequence[str] = ()) -> dict[str, Any] | None:
        """The freeze of the first of ``cycles`` that has one for these
        instruction ids (none: a "do not sell" freeze)."""
        for cycle_id in cycles:
            found = self.freezes.get(cycle_id or "")
            if found is None:
                continue
            at, payload, record_id = found
            frozen_ids = {_text(str(value)) for value in _list(
                payload.get("instruction_ids"))}
            if (set(ids) & frozen_ids) if ids else (
                    payload.get("kind") == KIND_NO_SALE):
                return {
                    "at": _iso(at), "record_id": record_id,
                    "schema_version": payload.get("schema_version"),
                    "staged_at": payload.get("staged_at"),
                    "recommendation": payload.get("recommendation"),
                    "payoff": payload.get("payoff"),
                    "thesis": payload.get("thesis") or NO_THESIS,
                    **{key: payload.get(key) for key in (
                        "payoff_thesis", "thesis_value_per_share",
                        "alternatives", "payoff_backs", "odds_source", "economics")},
                }
        return None

    def card_frozen(self, symbol: str | None,
                    legs: Sequence[Mapping[str, Any]],
                    created: datetime | None) -> dict[str, Any] | None:
        """The latest trading card for exactly this instruction that the Mac
        froze at or before IBKR's creation time and at most ``CARD_LEAD``
        earlier (#914): same underlying, the same contract (single conid or
        combo legs with their ratios) and the same side. Anything less
        exact, or a leg without contract or side, freezes nothing."""
        from .decision_card_file import TRADING_ACTIONS

        if created is None or not legs:
            return None
        wanted = {(_contract_key(leg.get("contract")
                                 or leg.get("contract_id_ex")),
                   _text(leg.get("side")).upper()) for leg in legs}
        if len(wanted) != 1:
            return None
        ((key, side),) = wanted
        name = _underlying(symbol)
        if key is None or not side or not name:
            return None
        best: tuple[datetime, Mapping[str, Any], str] | None = None
        for at, card, record_id in self.cards:
            instruction = _map(card.get("instruction"))
            if (card.get("action") not in TRADING_ACTIONS
                    or not created - CARD_LEAD <= at <= created
                    or _underlying(card.get("subject")) != name
                    or _contract_key(instruction.get("contract_id_ex")) != key
                    or _text(instruction.get("action")).upper() != side):
                continue
            if best is None or at > best[0]:
                best = (at, card, record_id)
        if best is None:
            return None
        at, card, record_id = best
        thesis = max((row for row in self.theses.get(name, ())
                      if row[0] <= at), default=(None, NO_THESIS))[1]
        return {
            "at": _iso(at), "record_id": record_id, "source": CARD_RECORD_TYPE,
            "schema_version": None, "staged_at": card.get("written_at"),
            "recommendation": clip(_text(card.get("rationale")),
                                   MAX_REASON_CHARS),
            "payoff": None, "thesis": thesis,
            "economics": card_economics(card),
        }

    def rationale(self, cycle_id: str | None) -> str:
        return clip(_map(self.outputs.get(cycle_id or "")).get("rationale"),
                    MAX_REASON_CHARS)

    def completed_at(self, cycle_id: str | None) -> datetime | None:
        return _aware(_map(self.receipts.get(cycle_id or "")).get(
            "completed_at"))


def _operator_evidence(payload: Mapping[str, Any]) -> str | None:
    """The operator's words when a lifecycle row's evidence is an operator
    confirmation."""
    for row in _list(payload.get("evidence")):
        row = _map(row)
        if _text(row.get("tool")).lower() == OPERATOR_TOOL:
            return _words(row.get("result")) or ""
    return None


def _trade_time(payload: Mapping[str, Any]) -> datetime | None:
    """The newest ``trade_time`` an executed row's account-trades evidence
    shows (when the fill happened, not when the host recorded it)."""
    times = []
    for row in _list(payload.get("evidence")):
        result = _map(row).get("result")
        for item in result if isinstance(result, list) else [result]:
            moment = _aware(_map(item).get("trade_time"))
            if moment is not None:
                times.append(moment)
    return max(times) if times else None


# ------------------------------------------------------------------- legs

def _leg_created(row: Mapping[str, Any]) -> datetime | None:
    return _aware(row.get("creation_time"))


def _windows(cards: Sequence[Mapping[str, Any]]) -> dict[str, list[datetime]]:
    starts: dict[str, set[datetime]] = {}
    for card in cards:
        for row in _list(card.get("instruction_states")):
            created = _leg_created(_map(row))
            if created is not None:
                starts.setdefault(_text(str(row.get("instruction_id"))),
                                  set()).add(created)
    return {key: sorted(value) for key, value in starts.items()}


def _in_window(at: datetime, payload: Mapping[str, Any] | None,
               created: datetime | None, starts: Sequence[datetime]) -> bool:
    exact = _aware(_map(_map(payload).get("metadata")).get("creation_time"))
    if exact is not None and created is not None:
        return exact == created
    if created is None:
        return not starts or at < starts[0]
    later = [moment for moment in starts if moment > created]
    return at >= created and (not later or at < later[0])


def speaks_for(at: datetime | None, created: datetime | None,
               creations: Iterable[datetime | None]) -> bool:
    """Whether an operator line about an instruction id written at ``at``
    speaks for that id's epoch created at ``created``, given every known
    creation time of the id (``creations``): it speaks for the newest epoch
    created at or before ``at`` (IBKR reuses ids, so an answer never speaks
    for an older or a later instruction with the same id). An epoch without
    a creation time counts as the oldest."""
    if at is None:
        return False
    floor = datetime.min.replace(tzinfo=timezone.utc)
    mine = created or floor
    return mine <= at and not any(
        mine < (other or floor) <= at for other in creations)


def answer_epoch(cards: Sequence[Mapping[str, Any]], instruction_id: Any,
                 at: datetime,
                 ) -> tuple[str, Mapping[str, Any]] | None:
    """``(card_id, leg)`` of the epoch an operator line about
    ``instruction_id`` written at ``at`` speaks for (``speaks_for``). The
    first card showing that epoch wins; None when no card shows one."""
    instruction_id = _text(str(instruction_id or ""))
    legs = [(_text(card.get("card_id")), _map(row)) for card in cards
            for row in _list(card.get("instruction_states"))
            if _text(str(_map(row).get("instruction_id"))) == instruction_id]
    creations = [_leg_created(row) for _, row in legs]
    return next(((card_id, row) for card_id, row in legs
                 if speaks_for(at, _leg_created(row), creations)), None)


def _answer_owners(cards: Sequence[Mapping[str, Any]],
                   answers: Mapping[str, Mapping[str, Any]],
                   ) -> dict[tuple[str, str], Mapping[str, Any]]:
    """(card_id, instruction id) -> the answer that speaks for that leg
    (``answer_epoch``)."""
    owners: dict[tuple[str, str], Mapping[str, Any]] = {}
    for instruction_id, answer in answers.items():
        at = _aware(answer.get("at"))
        if at is None:
            continue
        found = answer_epoch(cards, instruction_id, at)
        if found is not None:
            owners[(found[0], instruction_id)] = answer
    return owners


# ------------------------------------------------------------- the rows

def _staging(card: Mapping[str, Any], cycles: Sequence[str],
             journal: _Journal) -> tuple[str | None, Mapping[str, Any]]:
    """The newest cycle of a decision card whose decision staged one of the
    card's instructions (else, when no decision names an id, the newest that
    staged any), and that decision output. A saved-instruction card has no
    decision cycles of its own: its reads belong to other runs."""
    if card.get("card_kind") != "decision":
        return None, {}
    ids = {_text(str(value)) for value in _list(card.get("instruction_ids"))}
    fallback: tuple[str | None, Mapping[str, Any]] = (None, {})
    for cycle_id in reversed(cycles):
        output = _map(journal.outputs.get(cycle_id))
        instruction = output.get("instruction")
        if not isinstance(instruction, Mapping):
            continue
        staged = _text(str(output.get("ibkr_instruction_id") or ""))
        if staged and staged in ids:
            return cycle_id, output
        if (not staged and output.get("instruction_staged") is True
                and fallback[0] is None):
            fallback = (cycle_id, output)
    return fallback


def _no_sale(card: Mapping[str, Any], cycles: Sequence[str],
             journal: _Journal) -> tuple[str, Mapping[str, Any]] | None:
    """The card's newest decision that named an instruction, when it named
    a priced underlying in ``decision.instruction`` and staged nothing.
    Later research cycles that name nothing do not undo it."""
    for cycle_id in reversed(cycles):
        output = _map(journal.outputs.get(cycle_id))
        instruction = output.get("instruction")
        if not isinstance(instruction, Mapping):
            continue
        status = _text(output.get("decision_status")
                       or output.get("status")).lower()
        if (_instruction_symbol(instruction)
                and output.get("instruction_staged") is not True
                and status != "recommended"):
            return cycle_id, output
        return None
    return None


def _kind(action: str) -> str:
    if action == "ROLL":
        return KIND_ROLL
    if action in _SALE_ACTIONS:
        return KIND_SALE
    return KIND_INSTRUCTION


def _contract_words(instruction: Mapping[str, Any], symbol: str | None,
                    legs: Sequence[Mapping[str, Any]]) -> str:
    words = _text(instruction.get("contract_description"))
    if words:
        return clip(words, 120)
    parts = []
    for leg in legs:
        side = _text(leg.get("side"))
        contract = _text(leg.get("contract") or leg.get("contract_id_ex"))
        limit = leg.get("limit_price")
        parts.append(" ".join(filter(None, (
            side, f"conid {contract.split('@', 1)[0]}" if contract else "",
            f"limit {limit:g}" if isinstance(limit, (int, float))
            and not isinstance(limit, bool) else ""))))
    detail = "; ".join(part for part in parts if part)
    if not detail:
        detail = "instruction " + ", ".join(
            _text(str(leg.get("instruction_id"))) for leg in legs)
    return clip(f"{symbol or 'symbol unknown'} {detail}".strip(), 120)


def _payoff_from_archive(data: Mapping[str, Any],
                         decision: Mapping[str, Any]) -> Mapping[str, Any]:
    """The payoff (runtime/option_payoff.py) of a staging decision from its
    own candidate's chain reads, as of its as_of; empty when it has none."""
    from .option_payoff import payoff_from_evidence
    from .timestamps import effective_as_of

    instruction = decision.get("instruction")
    as_of = _aware(effective_as_of(data)) if isinstance(data, Mapping) else None
    if not isinstance(instruction, Mapping) or as_of is None or _text(
            instruction.get("action")).upper() not in ("SELL_TO_OPEN",
                                                       "ROLL"):
        return {}
    return _map(payoff_from_evidence(instruction, data, as_of=as_of))


def _verdict(card: Mapping[str, Any], legs: Sequence[Mapping[str, Any]], *,
             journal: _Journal, starts: Mapping[str, Sequence[datetime]],
             owners: Mapping[tuple[str, str], Mapping[str, Any]],
             actions_only: bool = False,
             ) -> dict[str, Any]:
    states = [_text(leg.get("state")) for leg in legs]
    operator: list[tuple[datetime, str, str, str]] = []
    lifecycle_end: list[tuple[datetime, str, str]] = []
    broker: list[tuple[datetime, str]] = []
    host: list[tuple[datetime, str | None, str]] = []
    for leg in legs:
        instruction_id = _text(str(leg.get("instruction_id")))
        created = _leg_created(leg)
        id_starts = starts.get(instruction_id, ())
        answer = owners.get((card["card_id"], instruction_id))
        if answer is not None and not actions_only:
            operator.append((_aware(answer["at"]), answer["answer"],
                             clip(answer.get("words"), MAX_WORDS_CHARS),
                             BY_ANSWER))
        for at, payload, cycle_id in journal.lifecycle.get(
                instruction_id, ()):
            if not _in_window(at, payload, created, id_starts):
                continue
            word = _LIFECYCLE_WORDS.get(_text(payload.get("to_state")).lower())
            if word is None:
                continue
            words = _operator_evidence(payload)
            if word in (FILLED, TRANSMITTED):
                broker.append((_trade_time(payload) or at
                               if word == FILLED else at, word))
            elif words is not None and not actions_only:
                operator.append((at, word, clip(words, MAX_WORDS_CHARS),
                                 BY_CONFIRMATION))
            elif word == DELETED and not actions_only:
                host.append((at, cycle_id, journal.rationale(cycle_id)
                             or clip(_list(payload.get("evidence")),
                                     MAX_REASON_CHARS)))
            else:
                lifecycle_end.append((at, word, clip(
                    _list(payload.get("evidence")), MAX_REASON_CHARS)))
        for at, cycle_id in journal.deletes.get(instruction_id, ()):
            if _in_window(at, None, created, id_starts):
                host.append((at, cycle_id, journal.rationale(cycle_id)))
        for action in _list(leg.get("destructive_actions")):
            action = _map(action)
            cycle_id = _text(action.get("cycle_id")) or None
            at = journal.completed_at(cycle_id) or cycle_start(cycle_id)
            if at is not None:
                host.append((at, cycle_id, clip(
                    action.get("explanation"), MAX_REASON_CHARS)
                    or journal.rationale(cycle_id)))
    host.sort(key=lambda item: item[0])
    withdrawal = ({"at": _iso(host[-1][0]), "cycle_id": host[-1][1],
                   "reason": host[-1][2] or None} if host else None)
    closed = _aware(card.get("closed_at"))

    def result(verdict: str | None, at: datetime | None, by: str | None,
               words: str | None = None) -> dict[str, Any]:
        return {"verdict": verdict, "verdict_at": _iso(at), "by": by,
                "words": words or None, "host_withdrawal": withdrawal}

    if any(state in _BROKER_FILLED for state in states):
        fills = [at for at, word in broker if word == FILLED]
        return result(FILLED, max(fills) if fills else closed, BY_BROKER)
    if any(state in _BROKER_SENT for state in states):
        sent = [at for at, word in broker if word == TRANSMITTED]
        return result(TRANSMITTED, max(sent) if sent else closed, BY_BROKER)
    operator = [item for item in operator if item[0] is not None]
    if operator and not actions_only:
        # His own line wins over the host's record of it.
        operator.sort(key=lambda item: (item[3] == BY_ANSWER, item[0]))
        at, word, words, by = operator[-1]
        return result(word, at, by, words)
    disposition = _map(card.get("operator_disposition"))
    if (not actions_only and disposition.get("source") == "operator_explicit"
            and disposition.get("disposition") in (REJECTED, ACCEPTED)):
        return result(_text(disposition["disposition"]),
                      _aware(disposition.get("at")), BY_DISPOSITION,
                      clip(disposition.get("note"), MAX_WORDS_CHARS))
    if host:
        return result(WITHDRAWN, host[-1][0], BY_HOST)
    if actions_only and states and all(
            state in {DELETED, REJECTED, "absent_from_listing"} for state in states):
        absent = [_aware(leg.get("first_absent_at")) for leg in legs]
        at = max([t for t in absent if t] + [t for t, _, _ in lifecycle_end],
                 default=closed)
        return result(REJECTED, at, BY_LIFECYCLE)
    if states and all(state in _END_STATES for state in states):
        ends = sorted(lifecycle_end)
        if ends:
            at, word, words = ends[-1]
            return result(word, at, BY_LIFECYCLE, words)
        return result(states[-1], closed, BY_LIFECYCLE)
    return result(None, None, None)


def ledger_rows(
    cards: Sequence[Mapping[str, Any]],
    records: Sequence[Mapping[str, Any]],
    *,
    card_cycles: Mapping[str, Sequence[str]] | None = None,
    instruction_answers: Sequence[Mapping[str, Any]] = (),
    sources: StagingSources | None = None,
) -> list[dict[str, Any]]:
    """Every ledger row, newest staging first (module docstring).
    ``cards`` are every decision card (runtime/decision_cards.py
    ``cards_for_ledger``), ``card_cycles`` each card's cycles in order."""
    from .decision_cards import latest_instruction_answers

    cards = [card for card in cards if isinstance(card, Mapping)
             and _text(card.get("card_id"))]
    journal = _Journal([record for record in records
                        if isinstance(record, Mapping)])
    starts = _windows(cards)
    owners = _answer_owners(cards, latest_instruction_answers(
        instruction_answers))
    card_cycles = card_cycles or {}
    shown: set[tuple[str, str]] = set()
    rows: list[dict[str, Any]] = []
    ordered = sorted(cards, key=lambda card: card.get("card_kind")
                     != "decision")
    for card in ordered:
        cycles = list(card_cycles.get(card["card_id"]) or [
            cycle for cycle in (card.get("first_cycle_id"),
                                card.get("latest_cycle_id")) if cycle])
        legs = []
        for row in _list(card.get("instruction_states")):
            row = _map(row)
            identity = (_text(str(row.get("instruction_id"))),
                        _text(row.get("creation_time")))
            if identity in shown and identity[1]:
                continue
            shown.add(identity)
            legs.append(row)
        if card.get("instruction_ids") and not legs:
            continue
        if legs:
            rows.append(_instruction_row(card, legs, cycles, journal=journal,
                                         starts=starts, owners=owners,
                                         sources=sources))
        elif card.get("card_kind") == "decision":
            found = _no_sale(card, cycles, journal)
            if found is not None:
                rows.append(_no_sale_row(card, *found, journal=journal,
                                         sources=sources))
    rows.sort(key=lambda row: (row["staged_at"] or "", row["card_id"]),
              reverse=True)
    return rows


def _instruction_row(card: Mapping[str, Any],
                     legs: Sequence[Mapping[str, Any]],
                     cycles: Sequence[str], *, journal: _Journal,
                     starts: Mapping[str, Sequence[datetime]],
                     owners: Mapping[tuple[str, str], Mapping[str, Any]],
                     sources: StagingSources | None) -> dict[str, Any]:
    ids = [_text(str(leg.get("instruction_id"))) for leg in legs]
    cycle_id, output = _staging(card, cycles, journal)
    instruction = _map(output.get("instruction"))
    decision: Mapping[str, Any] = {}
    numbers = _map(card.get("payoff"))
    creators = [_text(leg.get("creator_cycle_id")) for leg in legs
                if _text(leg.get("creator_cycle_id"))]
    if cycle_id is None and creators:
        cycle_id = creators[0]
    if sources is not None and cycle_id:
        found = sources.decision(cycle_id, ids, [
            leg.get("contract") for leg in legs if leg.get("contract")]
            + [instruction.get("contract_id_ex")])
        if found is not None:
            data, decision = found
            if not instruction:
                instruction = _map(decision.get("instruction"))
            if not _text(numbers.get("sentence")):
                numbers = _payoff_from_archive(data, decision)
    if not instruction:
        legs = [{**journal.create_terms(
            _text(str(leg.get("instruction_id"))), _leg_created(leg),
            starts.get(_text(str(leg.get("instruction_id"))), ())), **leg}
            for leg in legs]
    symbol = (_instruction_symbol(instruction)
              or _ticker(card.get("subject"))
              or next((_ticker(leg.get("symbol") or leg.get("ticker"))
                       for leg in legs
                       if _ticker(leg.get("symbol") or leg.get("ticker"))),
                      None))
    action = _text(instruction.get("action")).upper().replace(" ", "_")
    created = [moment for moment in map(_leg_created, legs) if moment]
    staged_at = (min(created) if created else journal.completed_at(cycle_id)
                 or _aware(card.get("first_decided_at"))
                 or _aware(card.get("decided_at")))
    verdict = _verdict(card, legs, journal=journal, starts=starts,
                       owners=owners)
    ibkr = _verdict(card, legs, journal=journal, starts=starts,
                    owners={}, actions_only=True)
    disposition = _map(card.get("operator_disposition"))
    spoken = [(_aware(answer.get("at")), _words(answer.get("words")))
              for iid in ids
              if (answer := owners.get((card["card_id"], iid)))
              and answer.get("words")]
    if disposition.get("source") == "operator_explicit" and disposition.get("note"):
        spoken.append((_aware(disposition.get("at")), _words(disposition["note"])))
    if verdict["by"] in (BY_ANSWER, BY_CONFIRMATION, BY_DISPOSITION) and verdict["words"]:
        spoken.append((_aware(verdict["verdict_at"]), _words(verdict["words"])))
    volunteered = max((item for item in spoken if item[0] is not None),
                      default=(None, None), key=lambda item: item[0])[1]
    kind = _kind(action)
    frozen = journal.frozen([cycle_id, *creators], ids) or journal.card_frozen(
        symbol, legs, min(created) if created else None)
    from .operator_asks import view_comparison

    frozen_thesis = ((frozen or {}).get("payoff_thesis")
                    or (frozen or {}).get("thesis") or cited_thesis(decision or output))
    version = journal.versions.get(frozen_thesis, {})
    return {
        "card_id": card["card_id"],
        "card_kind": card.get("card_kind"),
        "kind": kind,
        "symbol": symbol,
        "contract": _contract_words(instruction, symbol, legs),
        "action": action or None,
        "instruction_ids": ids,
        "instruction_epochs": {
            _text(str(leg.get("instruction_id"))): _iso(_leg_created(leg))
            for leg in legs if _leg_created(leg) is not None},
        "states": [_text(leg.get("state")) for leg in legs],
        "view_comparison": view_comparison(
            version, str((frozen or {}).get("recommendation")
                         or decision.get("rationale") or output.get("rationale") or "")),
        "staged_at": _iso(staged_at),
        "staging_cycle_id": cycle_id,
        "payoff": _text(numbers.get("sentence")) or None,
        # The payoff's own numbers at staging, for the private monthly mark.
        "payoff_kind": numbers.get("kind"),
        "spot": _number(numbers.get("spot")),
        "delta_sold": _number(numbers.get("delta_sold")),
        "thesis": cited_thesis(decision) if decision else (
            cited_thesis(output)),
        **({"thesis_check": card["thesis_check"]}
           if _text(card.get("thesis_check")) else {}),
        **verdict,
        "volunteered_words": volunteered,
        "ibkr_verdict": ibkr["verdict"],
        "ibkr_verdict_at": ibkr["verdict_at"],
        "ibkr_by": ibkr["by"],
        "ibkr_vs_frozen": vs_frozen(
            kind, frozen, ibkr["verdict"], ibkr["verdict_at"]),
        "ibkr_vs_frozen_payoff": vs_frozen_payoff(
            kind, frozen, ibkr["verdict"], ibkr["verdict_at"]),
        "frozen": frozen,
        "vs_frozen": vs_frozen(kind, frozen, verdict["verdict"],
                               verdict["verdict_at"]),
        "vs_frozen_payoff": vs_frozen_payoff(
            kind, frozen, verdict["verdict"], verdict["verdict_at"]),
        "disposition": (_text(disposition.get("disposition"))
                        if disposition.get("source") == "operator_explicit"
                        else None),
        "changed_my_decision": disposition.get("changed_my_decision")
        if disposition.get("source") == "operator_explicit" else None,
        "quantity": _quantity(instruction, legs),
        "limit_price": _limit(instruction, legs),
        "contract_ids": [_text(leg.get("contract")) for leg in legs
                         if _text(leg.get("contract"))]
        or ([_text(instruction.get("contract_id_ex"))]
            if _text(instruction.get("contract_id_ex")) else []),
    }


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _quantity(instruction: Mapping[str, Any],
              legs: Sequence[Mapping[str, Any]]) -> float | None:
    """Contracts (private: the operator digest and the monthly mark only)."""
    value = _number(instruction.get("quantity"))
    if value is None:
        value = next((_number(leg.get("quantity")) for leg in legs
                      if _number(leg.get("quantity")) is not None), None)
    return abs(value) if value is not None else None


def _limit(instruction: Mapping[str, Any],
           legs: Sequence[Mapping[str, Any]]) -> float | None:
    value = _number(instruction.get("limit_price"))
    if value is None:
        value = next((_number(leg.get("limit_price")) for leg in legs
                      if _number(leg.get("limit_price")) is not None), None)
    return value


def _no_sale_row(card: Mapping[str, Any], cycle_id: str,
                 output: Mapping[str, Any], *, journal: _Journal,
                 sources: StagingSources | None) -> dict[str, Any]:
    instruction = _map(output.get("instruction"))
    symbol = _instruction_symbol(instruction)
    decision: Mapping[str, Any] = {}
    if sources is not None:
        found = sources.decision(cycle_id)
        decision = found[1] if found is not None else {}
    disposition = _map(card.get("operator_disposition"))
    explicit = disposition.get("source") == "operator_explicit"
    verdict = (_text(disposition.get("disposition")) if explicit else None)
    frozen = journal.frozen([cycle_id])
    verdict_at = disposition.get("at") if verdict else None
    return {
        "card_id": card["card_id"],
        "card_kind": card.get("card_kind"),
        "kind": KIND_NO_SALE,
        "symbol": symbol,
        "contract": clip(_text(instruction.get("contract_description"))
                         or f"{symbol}: no sale", 120),
        "action": None,
        "instruction_ids": [],
        "states": [],
        "staged_at": _iso(journal.completed_at(cycle_id)
                          or _aware(card.get("decided_at"))),
        "staging_cycle_id": cycle_id,
        "payoff": None,
        "payoff_kind": None,
        "spot": None,
        "delta_sold": None,
        "thesis": cited_thesis(decision) if decision else cited_thesis(
            output),
        "decision_words": journal.rationale(cycle_id) or None,
        "verdict": verdict,
        "ibkr_verdict": None,
        "ibkr_verdict_at": None,
        "ibkr_by": None,
        "verdict_at": verdict_at,
        "by": BY_DISPOSITION if verdict else None,
        "words": (clip(disposition.get("note"), MAX_WORDS_CHARS) or None)
        if verdict else None,
        "host_withdrawal": None,
        "frozen": frozen,
        "vs_frozen": vs_frozen(KIND_NO_SALE, frozen, verdict, verdict_at),
        "vs_frozen_payoff": None,
        "disposition": verdict,
        "changed_my_decision": disposition.get("changed_my_decision")
        if explicit else None,
        "quantity": None,
        "limit_price": None,
        "contract_ids": [],
    }


# ------------------------------------------------------- frozen at staging

def vs_frozen(kind: str | None, frozen: Mapping[str, Any] | None,
              verdict: str | None, verdict_at: Any) -> str | None:
    """The operator's verdict against the frozen recommendation (module
    docstring); None without a freeze, without his verdict or its time, or
    for a host withdrawal."""
    if not frozen or not verdict:
        return None
    if kind == KIND_NO_SALE:
        agreed = {ACCEPTED: True, REJECTED: False}.get(verdict)
    else:
        agreed = (True if verdict in ACCEPTED_VERDICTS
                  else False if verdict in DECLINED_VERDICTS else None)
    if agreed is None:
        return None
    at, frozen_at = _aware(verdict_at), _aware(frozen.get("at"))
    if at is None or frozen_at is None:
        return None
    if frozen_at >= at:
        return FROZEN_LATE
    return AGREED if agreed else DISAGREED


def vs_frozen_payoff(kind: str | None, frozen: Mapping[str, Any] | None,
                     verdict: str | None, verdict_at: Any) -> str | None:
    """His verdict against the frozen payoff's own judgement under the
    thesis (``payoff_backs``): ``agreed`` when he accepted what it backed
    or declined what it did not, else ``disagreed``; ``frozen_after_verdict``
    and None as ``vs_frozen``, and None where the freeze holds no such
    judgement (no thesis value, a version 1 freeze, a "do not sell")."""
    backs = (frozen or {}).get("payoff_backs")
    if kind == KIND_NO_SALE or not isinstance(backs, bool):
        return None
    compared = vs_frozen(kind, frozen, verdict, verdict_at)
    if compared in (None, FROZEN_LATE):
        return compared
    return AGREED if (compared == AGREED) == backs else DISAGREED


def _create_time(payload: Mapping[str, Any]) -> datetime | None:
    """IBKR's creation time of a verified create, when the run read it."""
    for value in (_map(payload.get("result")).get("creation_time"),
                  _map(payload.get("instruction")).get("creation_time"),
                  _map(payload.get("request")).get("creation_time")):
        moment = _aware(value)
        if moment is not None:
            return moment
    return None


def _payoff_numbers(payoff: Mapping[str, Any]) -> dict[str, Any] | None:
    numbers = {key: value for key, value in payoff.items()
               if (key in _PAYOFF_WORDS and _text(value))
               or _number(value) is not None}
    return numbers or None


def freeze_payload(data: Mapping[str, Any], records: Sequence[Any], *,
                   cycle_id: str, completed_at: datetime | None = None,
                   ) -> dict[str, Any] | None:
    """What a ledger row of this staging run shows, frozen: None when the
    run staged nothing and decided no "do not sell" (no row)."""
    from .timestamps import effective_as_of

    decision = _map(data.get("decision"))
    if not isinstance(decision.get("instruction"), Mapping):
        return None
    journal = _Journal([record for record in records
                        if isinstance(record, Mapping)])
    output = _map(journal.outputs.get(cycle_id)) or decision
    instruction = (_map(output.get("instruction"))
                   or _map(decision.get("instruction")))
    if not instruction:
        return None
    as_of = _aware(effective_as_of(data))
    creates = journal.cycle_creates.get(cycle_id, [])
    ids = list(dict.fromkeys(_instruction_id(row) for row in creates))
    status = _text(output.get("decision_status") or output.get("status")
                   or decision.get("status")).lower()
    symbol = _instruction_symbol(instruction)
    action = _text(instruction.get("action")).upper().replace(" ", "_")
    if ids:
        kind = _kind(action)
    elif (symbol and output.get("instruction_staged") is not True
          and status != "recommended"):
        kind = KIND_NO_SALE
    else:
        return None
    payoff: Mapping[str, Any] = {}
    if ids:
        # The card's way first (runtime/decision_cards.staged_payoff: the
        # decision output's own reads as of the receipt, under the name's
        # latest thesis version the journal held then), then the whole
        # candidate as of its as_of, as the ledger falls back.
        from .decision_cards import staged_payoff
        from .theses import version_records

        versions = version_records(records)
        if completed_at is not None:
            payoff = _map(staged_payoff(output.get("instruction"), output,
                                        as_of=completed_at,
                                        versions=versions))
        if not _text(payoff.get("sentence")) and as_of is not None:
            payoff = _map(staged_payoff(instruction, data, as_of=as_of,
                                        versions=versions))
    created = [moment for moment in map(_create_time, creates) if moment]
    staged_at = min(created) if created else as_of
    legs = [{**_map(row.get("instruction")), "instruction_id": ident}
            for row, ident in zip(creates, map(_instruction_id, creates))]
    return {
        "schema_version": FREEZE_SCHEMA_VERSION,
        "cycle_id": cycle_id,
        "kind": kind,
        "symbol": symbol,
        "action": action or None,
        "contract": (clip(_text(instruction.get("contract_description"))
                          or f"{symbol}: no sale", 120)
                     if kind == KIND_NO_SALE
                     else _contract_words(instruction, symbol, legs)),
        "instruction_ids": ids,
        "decision_status": status or None,
        "staged_at": _iso(staged_at),
        "recommendation": clip(output.get("rationale")
                               or decision.get("rationale"),
                               MAX_WORDS_CHARS) or None,
        "payoff": _text(payoff.get("sentence")) or None,
        "payoff_numbers": _payoff_numbers(payoff),
        **frozen_payoff(payoff, action),
        "economics": frozen_economics(instruction, payoff, output or data),
        "thesis": cited_thesis(decision) if decision else cited_thesis(
            output),
    }


def frozen_economics(instruction: Mapping[str, Any],
                     payoff: Mapping[str, Any], evidence: Any = None) -> dict[str, Any]:
    """Public per-share staging inputs, never account sizes or cash totals.

    Unknown and inapplicable alternatives are retained, not reconstructed
    from a later thesis or chain. Expected values share the payoff horizon;
    they are not realised profit and cannot be subtracted from a monthly mark.
    """
    from .decision_rules import instruction_legs

    weighed = frozen_payoff(payoff, _text(instruction.get("action")))
    values = _map(weighed.get("alternatives"))
    action = _text(instruction.get("action")).upper()
    raw = _list(instruction.get("legs")) or [instruction]
    parsed = instruction_legs(instruction)
    combo = re.findall(r"([1-9]\d*)(?:@[^/,]*)?/(-?[1-9]\d*)",
                       _text(instruction.get("contract_id_ex")))
    legs = []
    for index, terms in enumerate(parsed):
        source = _map(raw[index]) if index < len(raw) else {}
        ref = _text(source.get("contract_id_ex") or source.get("contract_id"))
        conid = ref.split("@", 1)[0] if ref and not ref.startswith("0;;;") else None
        if conid is None and index < len(combo):
            conid = combo[index][0]
        role = terms.get("role")
        price = _number(terms.get("limit_price"))
        if price is None:
            price = _number(payoff.get(
                "buyback_price" if role == "close" and action == "ROLL"
                else "buy_price" if role == "close"
                else "open_premium" if action == "ROLL" else "premium"))
        legs.append({
            "conid": conid, "side": terms.get("side"), "role": role,
            "option": terms.get("option"),
            "right": terms.get("right"), "strike": terms.get("strike"),
            "expiry": terms["expiry"].isoformat() if terms.get("expiry") else None,
            "price": price, "price_basis": "staging_limit_or_quote" if price is not None else "unknown",
            "multiplier": _number(source.get("multiplier") or instruction.get("multiplier")),
            "ratio": next((abs(int(ratio)) for ident, ratio in combo if ident == conid), 1),
        })
    alternatives = {}
    for name, key in (("roll", "roll"), ("close", "close"),
                      ("accept_assignment", "assign"), ("do_nothing", "keep")):
        value = _number(values.get(key))
        applicable = name == "do_nothing" or any(l.get("role") == "close" for l in legs)
        alternatives[name] = {
            "value_per_share": value,
            "status": "computed" if value is not None else "unknown" if applicable else "not_applicable",
        }
    stock_only = bool(legs) and all(l.get("option") is False for l in legs)
    if action == "SELL_TO_OPEN" or stock_only:
        alternatives["do_nothing"] = {"value_per_share": 0.0, "status": "computed"}
    spot = _number(payoff.get("spot"))
    if stock_only and spot is None:
        from .option_payoff import chain_reads

        quote = chain_reads(evidence).quotes.get(legs[0].get("conid"))
        spot = quote.price() if quote is not None else None
    return {
        "basis": values.get("basis") or "unavailable",
        "horizon": values.get("horizon") or payoff.get("expiry"),
        "spot": spot,
        "legs": legs, "alternatives": alternatives,
        "valuation_bases": {
            str(basis): {str(key): _number(value) for key, value in _map(block).items()
                         if _number(value) is not None}
            for basis, block in _map(_map(payoff.get("alternatives")).get("bases")).items()},
        "cost_basis": "carry_commissions_fees_not_estimated",
    }


def card_economics(card: Mapping[str, Any]) -> dict[str, Any]:
    """A frozen card's own terms as staging economics (#914): its contract
    and limit price, the quote it saw, every alternative unknown (a card
    holds no valuation) except doing nothing on an opening sale. A combo's
    net price stays at combo level; its legs keep only conid and ratio."""
    instruction = _map(card.get("instruction"))
    contract = _map(card.get("contract"))
    quote = _map(card.get("quote"))
    key = _contract_key(instruction.get("contract_id_ex")) or frozenset()
    combo = _text(instruction.get("contract_id_ex")).startswith("0;;;")
    legs = [{
        "conid": conid, "side": None if combo else _text(
            instruction.get("action")).upper() or None,
        "ratio": abs(ratio), "direction": 1 if ratio > 0 else -1,
        "right": None if combo else contract.get("right"),
        "strike": None if combo else _number(contract.get("strike")),
        "expiry": None if combo else _text(contract.get("expiry")) or None,
        "price": None if combo else _number(instruction.get("limit_price")),
        "price_basis": "unknown" if combo or _number(
            instruction.get("limit_price")) is None else "card_limit",
    } for conid, ratio in sorted(key)]
    opening_sale = (card.get("action") == "sell"
                    and _text(instruction.get("action")).upper() == "SELL")
    alternatives = {
        name: {"value_per_share": None, "status": "unknown"}
        for name in ("roll", "close", "accept_assignment", "do_nothing")}
    if opening_sale:
        alternatives["do_nothing"] = {"value_per_share": 0.0,
                                      "status": "computed"}
    return {
        "basis": "decision_card",
        "horizon": None if combo else _text(contract.get("expiry")) or None,
        "spot": None, "legs": legs, "alternatives": alternatives,
        "combo": {"action": _text(instruction.get("action")).upper() or None,
                  "limit_price": _number(instruction.get("limit_price")),
                  } if combo else None,
        "quote": {key: quote.get(key) for key in ("at", "status", "bid", "ask")}
        if quote else None,
        "valuation_bases": {},
        "cost_basis": "carry_commissions_fees_not_estimated",
    }


def frozen_payoff(payoff: Mapping[str, Any], action: str
                  ) -> dict[str, Any]:
    """The payoff's judgement as the card shows it, frozen (schema 2): the
    thesis version it was valued under (``payoff_thesis``, else its "no
    thesis" words), the thesis value per share, the values per share the
    payoff shows under its deciding basis (a roll: keep, roll, close and
    assign; a close: its own) with the best of them, and
    ``payoff_backs``: whether that judgement puts what was staged first (a
    roll best for a ROLL, close best for a BUY_TO_CLOSE, a positive thesis
    value for a sale), None without a thesis value; ``odds_source``: the
    run's chain read or the fallback its market odds used."""
    shown = payoff.get("thesis")
    label = (_text(_map(shown).get("version")) if isinstance(shown, Mapping)
             else _text(shown)) or None
    value = _number(payoff.get("thesis_ev_per_share"))
    alternatives: dict[str, Any] | None = None
    weighed = _map(payoff.get("alternatives"))
    block = _map(_map(weighed.get("bases")).get(weighed.get("decided_by")))
    if block:
        alternatives = {
            "basis": weighed.get("decided_by"),
            "horizon": weighed.get("horizon"),
            **{name: _number(block.get(name))
               for name in ("keep", "roll", "close", "assign")},
            "best": block.get("best"),
            "margin": _number(block.get("roll_margin"))}
    elif isinstance(payoff.get("values"), Mapping):
        alternatives = {
            "basis": "thesis_lognormal", "horizon": payoff.get("horizon"),
            **{str(name): _number(value) for name, value in _map(
                payoff.get("values")).items()},
            "best": payoff.get("recommendation"),
            "margin": _number(payoff.get("close_margin_per_share"))}
    staged = {"ROLL": "roll", "BUY_TO_CLOSE": "close"}.get(action)
    if staged is not None:
        best = (alternatives or {}).get("best")
        backs = None if best is None else best == staged
    else:
        backs = None if value is None else value > 0
    return {"payoff_thesis": label, "thesis_value_per_share": value,
            "alternatives": alternatives, "payoff_backs": backs,
            "odds_source": _text(payoff.get("odds_source")) or None}


def persist_decision_freeze(data: Mapping[str, Any], journal: Any,
                            receipt: Mapping[str, Any]) -> int:
    """Append the cycle's ``decision_freeze`` once, after its instruction
    activity is journaled. Nothing for a cycle before
    ``FREEZE_EFFECTIVE_AT`` (no backfill) or one already frozen."""
    from .timestamps import effective_as_of

    if not isinstance(data, Mapping):
        return 0
    cycle_id = _text(receipt.get("cycle_id")) or _text(data.get("cycle_id"))
    as_of = _aware(effective_as_of(data))
    if not cycle_id or as_of is None or as_of < FREEZE_EFFECTIVE_AT:
        return 0
    record_id = f"{FREEZE_RECORD_PREFIX}:{cycle_id}"
    records = journal.read()
    existing = {_text(record.get("record_id")) for record in records
                if isinstance(record, Mapping)}
    if record_id in existing:
        return 0
    payload = freeze_payload(data, records, cycle_id=cycle_id,
                             completed_at=_aware(receipt.get("completed_at")))
    if payload is None:
        return 0
    receipt_id = f"cycle-receipt:{cycle_id}"
    journal.append_idempotent(
        record_id=record_id, record_type=FREEZE_RECORD_TYPE,
        agent=FREEZE_AGENT,
        caused_by=[receipt_id] if receipt_id in existing else [],
        payload=payload)
    return 1


def frozen_summary(rows: Sequence[Mapping[str, Any]],
                   since: datetime = FREEZE_EFFECTIVE_AT) -> dict[str, Any]:
    """Decision rows staged since ``since``: how many were frozen, and his
    verdicts against the frozen record."""
    due = [row for row in rows if row.get("card_kind") == "decision"
           and (at := _aware(row.get("staged_at"))) is not None
           and at >= since]
    counts = {key: sum(1 for row in due if row.get("vs_frozen") == key)
              for key in (AGREED, DISAGREED, FROZEN_LATE)}
    payoff = {key: sum(1 for row in due if row.get("vs_frozen_payoff") == key)
              for key in (AGREED, DISAGREED)}
    frozen = sum(1 for row in due if row.get("frozen"))
    return {
        "rows": len(due), "frozen": frozen, **counts,
        "payoff_agreed": payoff[AGREED], "payoff_disagreed": payoff[DISAGREED],
        "line": (f"{frozen} of {len(due)} decision rows staged since "
                 f"{_minute(since)} frozen at staging; his verdicts against "
                 f"the frozen record: {counts[AGREED]} agreed, "
                 f"{counts[DISAGREED]} disagreed, {counts[FROZEN_LATE]} "
                 "given before the freeze; against its payoff under the "
                 f"thesis: {payoff[AGREED]} agreed, {payoff[DISAGREED]} "
                 "disagreed"),
    }


# --------------------------------------------------------------- summary

def acceptance(rows: Sequence[Mapping[str, Any]], *, now: datetime,
               days: int = WINDOW_DAYS) -> dict[str, Any]:
    """Counts of verdicts dated in the window and the acceptance rate."""
    since = now - timedelta(days=days)
    counts = {key: 0 for key in (
        "accepted", REJECTED, DELETED, EXPIRED, WITHDRAWN, DEFERRED,
        "pending", "information")}
    for row in rows:
        if informational(row.get("kind")):
            staged = _aware(row.get("staged_at"))
            if staged is not None and since <= staged <= now:
                counts["information"] += 1
            continue
        verdict = row.get("ibkr_verdict", row.get("verdict"))
        if verdict is None:
            staged = _aware(row.get("staged_at"))
            if staged is not None and since <= staged <= now:
                counts["pending"] += 1
            continue
        at = _aware(row.get("ibkr_verdict_at", row.get("verdict_at")))
        if at is None or not since <= at <= now:
            continue
        key = "accepted" if verdict in ACCEPTED_VERDICTS else verdict
        if key in counts:
            counts[key] += 1
    decided = counts["accepted"] + sum(counts[key]
                                       for key in DECLINED_VERDICTS)
    rate = round(100 * counts["accepted"] / decided) if decided else None
    line = (f"{counts['accepted']} of {decided} IBKR outcomes accepted"
            + (f" ({rate}%)" if rate is not None else "")
            + f" in {days} days: filled, transmitted or accepted "
            f"{counts['accepted']}, rejected {counts[REJECTED]}, deleted "
            f"{counts[DELETED]}, expired {counts[EXPIRED]}; withdrawn by "
            f"host {counts[WITHDRAWN]}; deferred {counts[DEFERRED]}; "
            f"open {counts['pending']}; informational {counts['information']} "
            "(no verdict required)")
    return {**counts, "decided": decided, "rate_pct": rate, "line": line}


def ibkr_rows(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Lifecycle outcomes, keeping volunteered words as words, not approvals."""
    return [{**row, "verdict": row.get("ibkr_verdict"),
             "verdict_at": row.get("ibkr_verdict_at"),
             "by": row.get("ibkr_by"),
             "words": row.get("volunteered_words", row.get("words")),
             "vs_frozen": row.get("ibkr_vs_frozen"),
             "vs_frozen_payoff": row.get("ibkr_vs_frozen_payoff")}
            for row in rows]


def last_verdicts(rows: Sequence[Mapping[str, Any]],
                  limit: int = MAX_LAST_VERDICTS,
                  now: datetime | None = None) -> list[Mapping[str, Any]]:
    rows = [ibkr_rows([row])[0] if "ibkr_verdict" in row else row for row in rows]
    dated = [row for row in rows if row.get("verdict")
             and _aware(row.get("verdict_at")) is not None
             and (now is None or _aware(row["verdict_at"]) <= now)]
    dated.sort(key=lambda row: (_aware(row["verdict_at"]), row["card_id"]),
               reverse=True)
    return dated[:limit]


def _feedback_row(row: Mapping[str, Any]) -> dict[str, Any]:
    withdrawal = _map(row.get("host_withdrawal"))
    return {
        "at": _iso(_aware(row.get("verdict_at"))),
        "symbol": row.get("symbol"),
        "contract": row.get("contract"),
        "instruction_ids": list(row.get("instruction_ids") or ()),
        "verdict": row.get("verdict"),
        "by": row.get("by"),
        **({"words": clip(row["words"], MAX_FEEDBACK_WORDS)}
           if row.get("words") else {}),
        **({"host_reason": clip(withdrawal.get("reason"),
                                MAX_FEEDBACK_WORDS)}
           if withdrawal.get("reason") else {}),
        "thesis": row.get("thesis") or NO_THESIS,
        **({"vs_frozen": row["vs_frozen"]} if row.get("vs_frozen") else {}),
        **({"vs_frozen_payoff": row["vs_frozen_payoff"]}
           if row.get("vs_frozen_payoff") else {}),
        **({"passing_strikes": row["passing_strikes"]}
           if row.get("passing_strikes") else {}),
        "card_id": row.get("card_id"),
    }


def summarise(rows: Sequence[Mapping[str, Any]], *, now: datetime,
              thesis_scores: Mapping[str, Any] | None = None,
              monthly_mark: str | None = None) -> dict[str, Any]:
    """FEEDBACK ``decision_ledger``: the acceptance line with counts and
    the last verdicts, compactly."""
    now = _aware(now) or datetime.now(timezone.utc)
    return {
        "schema_version": SCHEMA_VERSION,
        "rows": len(rows),
        "acceptance_30d": acceptance(rows, now=now),
        "last_verdicts": [_feedback_row(row)
                          for row in last_verdicts(rows, now=now)],
        "frozen": frozen_summary([
            ibkr_rows([row])[0] if "ibkr_verdict" in row else row for row in rows]),
        "thesis_scores": dict(thesis_scores or {}),
        "monthly_mark": monthly_mark or "not run yet",
        "what_this_means": WHAT_THIS_MEANS,
    }


def compact_line(row: Mapping[str, Any], words_limit: int = MAX_NEXT_RUN_WORDS
                 ) -> str:
    """``"<date> <SYM> <contract>: <verdict>, \"<words>\""``."""
    at = _aware(row.get("at") or row.get("verdict_at"))
    contract = _text(row.get("contract"))
    symbol = _text(row.get("symbol"))
    subject = contract if symbol and contract.upper().startswith(
        symbol.upper()) else f"{symbol} {contract}".strip()
    words = _text(row.get("words") or row.get("host_reason"))
    return (f"{at.date().isoformat() if at else '?'} {subject}: "
            f"{_text(row.get('verdict')).replace('_', ' ')}"
            + (f', "{clip(words, words_limit)}"' if words else ""))


def next_run_block(section: Any) -> dict[str, Any] | None:
    """NEXT_RUN ``decision_ledger``: the acceptance line, the last verdicts
    one line each and the last thesis scores, from FEEDBACK's section."""
    section = _map(section)
    line = _text(_map(section.get("acceptance_30d")).get("line"))
    if not line:
        return None
    block: dict[str, Any] = {
        "acceptance_30d": line,
        "last_verdicts": [compact_line(_map(row)) for row in _list(
            section.get("last_verdicts"))[:MAX_LAST_VERDICTS]],
    }
    scores = [_text(_map(row).get("line")) for row in _list(
        _map(section.get("thesis_scores")).get("recent"))]
    if any(scores):
        block["thesis_scores"] = [line for line in scores if line][:3]
    return block


# ------------------------------------------------------------ convenience

class DecisionCardsUnavailable(RuntimeError):
    """The ledger reads the decision cards; when they could not be built
    this pass, the ledger is unknown too (FEEDBACK projection_errors)."""


# ops/decision_mark.py writes this sidecar in the Flex state directory
# (status words and dates only; the numbers stay in the private report).
MARK_STATUS_FILE = "decision_mark.json"
_MARK_STATUSES = frozenset({"written", "unchanged", "no_rows", "no_book",
                            "no_snapshot", "failed"})


def monthly_mark_status(state_dir: Path | str | None) -> str:
    """``"<YYYY-MM> <status> (statement <date>)"`` from the private monthly
    mark's sidecar, ``not run yet`` without one, ``not available`` for a
    writer without the private book."""
    if state_dir is None:
        return "not available (no private book on this writer)"
    try:
        data = json.loads((Path(state_dir) / MARK_STATUS_FILE).read_text(
            encoding="utf-8"))
    except FileNotFoundError:
        return "not run yet"
    except (OSError, UnicodeDecodeError, ValueError):
        return "unreadable"
    data = _map(data)
    month = _text(data.get("month"))
    status = _text(data.get("status"))
    statement = _text(data.get("statement_date"))
    if (not re.fullmatch(r"\d{4}-\d{2}", month)
            or status not in _MARK_STATUSES):
        return "unreadable"
    economics = data.get("economics")
    suffix = (f"; economics {economics}"
              if data.get("schema_version") == 2
              and data.get("method") == "option_stock_path"
              and economics in ("observed_with_unknowns", "unobservable")
              else "; economics legacy_or_unavailable")
    return f"{month} {status}" + (
        f" (statement {statement})"
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", statement) else "") + suffix


def build_ledger(
    records: Sequence[Mapping[str, Any]],
    *,
    profile_root: Path | str,
    provenance: Any = None,
    accepted_inputs: Iterable[Any] = (),
    until: datetime | None = None,
    passing_strikes: bool = False,
) -> list[dict[str, Any]]:
    """Every row from a profile checkout (journal records, operator/ and
    host_input/, host_staging/ through ``provenance``). ``until`` drops
    operator lines dated after it (a report as of a past day).
    ``passing_strikes`` adds each row's line (runtime/passing_strikes.py)
    as of ``until``, else now; it reads every accepted input."""
    from .decision_cards import (
        cards_for_ledger, load_dispositions, load_instruction_answers,
    )

    root = Path(profile_root)
    dispositions, _ = load_dispositions(root / "operator" / "dispositions.jsonl")
    answers, _ = load_instruction_answers(
        root / "operator" / "instruction_answers.jsonl")
    if until is not None:
        dispositions = [row for row in dispositions
                        if (_aware(row.get("at")) or until) <= until]
        answers = [row for row in answers
                   if (_aware(row.get("at")) or until) <= until]
    cards, card_cycles = cards_for_ledger(
        records, dispositions=dispositions, provenance=provenance)
    accepted_inputs = list(accepted_inputs)
    rows = ledger_rows(
        cards, records, card_cycles=card_cycles, instruction_answers=answers,
        sources=StagingSources(root, accepted_inputs=accepted_inputs,
                               archives=provenance))
    if passing_strikes:
        from .passing_strikes import annotate_ledger, derive

        rows = annotate_ledger(rows, derive(
            records, now=until or datetime.now(timezone.utc),
            accepted_inputs=accepted_inputs or None, profile_root=root))
    return rows


__all__ = [
    "ACCEPTED_VERDICTS", "DecisionCardsUnavailable", "FREEZE_EFFECTIVE_AT",
    "FREEZE_RECORD_TYPE", "MARK_STATUS_FILE", "SECTION", "StagingSources",
    "VERDICTS", "WINDOW_DAYS", "acceptance", "build_ledger", "cited_thesis",
    "compact_line", "freeze_payload", "frozen_summary", "last_verdicts",
    "ledger_rows", "monthly_mark_status", "next_run_block",
    "persist_decision_freeze", "summarise", "vs_frozen", "vs_frozen_payoff",
]
