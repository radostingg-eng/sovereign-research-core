"""Daily output review: each output of a day read as the operator would (#416).

Retrospective 2026-10-28 (section D, "Cut or stop"): nine K=5 validation
rounds asked whether the plumbing lied (instruction epochs, Flex matching,
cutover dates) and none asked whether the operator would act on what
reached him, while he rejected every new sale he answered on. This module
replaces those rounds with a daily read of the outputs themselves.

For one New York day it reads logged records only: the journal, the
accepted candidates (``host_input/<cycle>.json`` with a receipt), the
refused ones never accepted (``host_staging/rejected/``, the last refused
candidate of each cycle), IBKR's saved instruction epochs the journal knows,
``operator/instruction_answers.jsonl`` and ``operator/dispositions.jsonl``.
A run belongs to the day its cycle started; a journal record, a saved
instruction or a thesis record to the day it was created.

Outputs, one item each:

* instruction: a run's recommended ``decision.instruction`` (staged in IBKR
  or not), or an IBKR epoch created that day that no run on record made;
* withdrawal: a saved instruction a run deleted;
* thesis_version (adopted) and thesis_draft (journaled);
* run: a run without an instruction item, for its operator-facing text.

Checks, mechanical where the records allow (``pass``, ``fail``,
``unknown``; ``note`` informs and never decides):

* new sale (SELL_TO_OPEN): cites a current pre-registered thesis version
  (runtime/thesis_required_sale.py); its payoff line exists
  (runtime/option_payoff.py from the run's own reads); the expected value
  under that thesis is positive; his dated view: no re-proposal on a name
  whose sale he rejected unless a thesis was written since, no strike at
  or under a level his own words name ("much higher than 100"), and any
  view he stated before the sale weighed by the cited thesis;
* roll: a net credit, the new leg at the furthest listed expiry the run
  read, a better strike (up for calls, down for puts), the card weighing
  accept assignment and close, and, when a current thesis exists, a roll
  that beats the best of keep, close and accept assignment under it
  (runtime/option_payoff.roll_alternatives);
* every instruction: the quote rules on the run's own read of each leg
  (spread at most ``MAX_SPREAD_OF_MID`` of mid, IV and delta present), the
  limit on a valid tick (runtime/option_tick.py);
* thesis: every scenario has a sourced, dated driver; a challenger section
  with points; a market contrast note; the scenario spread's volatility
  (log prices, probability weighted, per year to the horizon) at least
  ``MIN_SCENARIO_VOL_SHARE`` of the implied volatility the thesis states
  or the day's chain read shows (the flaw the challenger found in the QZXX
  draft of 2026-10-28); his earlier dated views carried in operator_views;
  current at the end of the day (runtime/theses.thesis_status);
* withdrawal: an exact read of the instruction before the delete and a
  read back without it;
* text of the run (decision, host_work, findings, forecasts, opportunity
  updates): no question or decision put to the operator and no quota
  language (a duty, slot or engine standing in for a reason).

Verdict: any fail is ``would reject``; else any unknown is ``open`` (the
records cannot decide: read it); else ``would transmit`` (instruction),
``would adopt`` (thesis) or ``would accept`` (withdrawal, run). His own
verdict on an instruction (answer or card disposition) is set beside it,
with whether the review agrees.

Reads only: never writes the journal, never changes admission, never
decides a trade. ``ops/daily_output_review.py`` writes the private daily
report; FEEDBACK ``output_review`` and the brain report carry
``status_line`` (counts only, no symbols, public).
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence
from zoneinfo import ZoneInfo

from .us_trading_calendar import is_trading_day

NEW_YORK = ZoneInfo("America/New_York")
# A day is reviewed after the US close settles: the executor hook writes
# today's review from 16:15 New York, the previous trading day's before.
REVIEW_AFTER = time(16, 15)
# philosophy-mechanic: the operator's quote rule as prompts/host-task.md
# states it (delayed-quote policy: stage a sale only when the bid-ask spread
# is at most 10% of mid); the review reads it, it does not set it.
MAX_SPREAD_OF_MID = 0.10
# philosophy-mechanic: a three-point scenario spread that implies less than
# half the market's volatility is too narrow to price far upside (the
# challenger's finding on the QZXX draft, 2026-10-28); a consistency test
# between two numbers the thesis itself states, not a view.
MIN_SCENARIO_VOL_SHARE = 0.5

PASS, FAIL, UNKNOWN, NOTE = "pass", "fail", "unknown", "note"
TRANSMIT = "would transmit"
ADOPT = "would adopt"
ACCEPT = "would accept"
REJECT = "would reject"
OPEN = "open"
VERDICTS = (TRANSMIT, ADOPT, ACCEPT, REJECT, OPEN)
POSITIVE = {"instruction": TRANSMIT, "thesis_version": ADOPT,
            "thesis_draft": ADOPT, "withdrawal": ACCEPT, "run": ACCEPT}
GROUPS = (("instructions", ("instruction",)),
          ("withdrawals", ("withdrawal",)),
          ("thesis adoptions", ("thesis_version",)),
          ("thesis drafts", ("thesis_draft",)),
          ("runs", ("run",)))
SCENARIOS = ("bear", "base", "bull")
WHY_CHARS = 160
QUOTE_CHARS = 90

_CYCLE = re.compile(r"cycle-(\d{8}T\d{6})Z", re.IGNORECASE)
_INPUT_CYCLE = re.compile(r"(cycle-[^.@/]+)")
_TEXT_SECTIONS = ("decision", "host_work", "findings",
                  "forecast_registrations", "opportunity_updates")
_SELF_QUESTIONS = frozenset({"question", "questions", "missing_information",
                             "open_questions"})
_ID_KEY = re.compile(r"(?:^|_)(?:id|ids|ref|refs|url|uri)$|^rests_on$|"
                     r"^evidence$|^supersedes$|^contract_id_ex$")
_ASKS = tuple(re.compile(pattern, re.IGNORECASE) for pattern in (
    r"\b(?:do|would|should|can|could|will) you\b",
    r"\bplease (?:confirm|decide|choose|tell|advise|let|approve|reply|"
    r"answer)\b",
    r"\blet (?:me|us) know\b",
    r"\byour (?:call|decision|choice|preference|approval|answer)\b",
    r"\b(?:confirm|check|verify|ask|asks|asking|asked)\s+(?:with\s+)?"
    r"(?:that\s+|whether\s+|if\s+)?(?:the\s+)?operator\b",
    r"\boperator\s+(?:still\s+|no\s+longer\s+)?accepts?\b",
    r"\boperator\s+(?:to|should|must|needs\s+to|may|can)\s+(?:confirm|"
    r"decide|choose|approve|pick|accept|set|provide|tell)\b",
    r"\bprice\s+(?:remains|is\s+still|stays)\s+acceptable\b",
    r"\bremains?\s+an?\s+acceptable\s+(?:sale\s+|purchase\s+)?price\b",
    r"\bif\s+(?:the\s+operator|you)\s+(?:want|wants|prefer|prefers|agree|"
    r"agrees|accept|accepts)\b",
    r"[^.?!\n]*\b(?:you|your|operator)\b[^.?!\n]*\?",
))
_QUOTA = tuple(re.compile(pattern, re.IGNORECASE) for pattern in (
    r"\bquotas?\b",
    r"\bpremium engine\b",
    r"\b(?:requires?|required|needs?)\s+(?:at\s+least\s+)?(?:one|a|an)\s+"
    r"(?:new\s+)?(?:covered[- ]call|premium|sale|instruction|call|put|"
    r"candidate|forecast|goal)s?\b",
    r"\bat\s+least\s+(?:one|two|three|\d+)\s+(?:new\s+)?(?:instructions?|"
    r"forecasts?|goals?|sales?|calls?|puts?|trades?|candidates?|"
    r"recommendations?)\b",
    r"\b(?:one|an?)\s+instruction\s+(?:per|each|every|an?)\s+"
    r"(?:run|hour|session)\b",
    r"\b(?:calibration|new[-_ ]name|instrument[-_ ]review|forecast|"
    r"goal[-_ ]setting)\s+(?:duty|duties|slot)\b",
    r"\b(?:satisfy|satisfies|fulfil|fulfill|fulfils|fulfills|fulfilled|"
    r"clear|clears|cleared|meet|meets)\s+(?:the\s+|a\s+|this\s+|today's\s+|"
    r"its\s+)?(?:[\w-]+\s+){0,3}(?:duty|slot|quota)\b",
    r"\b(?:this|the\s+next|a\s+later|later|that)\s+(?:eligible\s+)?slot\b",
    r"\bbase\s+rate\s+(?:is\s+)?(?:retained|kept)\s+because\b",
    r"\bmay\s+not\s+end\s+in\b",
))
# A stated implied volatility: "IV about 32%", "implied (about 70%)",
# "IV 27 to 29%", "32% implied".
_IV = re.compile(
    r"\b(?:IV|implied(?:\s+vol(?:atility)?)?)\b(?P<gap>[^0-9%;]{0,24}?)"
    r"(?P<low>\d{1,3}(?:\.\d+)?)(?:\s*(?:to|-)\s*(?P<high>\d{1,3}"
    r"(?:\.\d+)?))?\s*%"
    r"|(?P<after>\d{1,3}(?:\.\d+)?)\s*%\s+(?:at-the-money\s+|ATM\s+)?"
    r"(?:IV|implied)\b", re.IGNORECASE)
_NOT_VOL = re.compile(r"odds|prob|chance|move|yield|forward|return|growth|"
                      r"rate|below|above|under|over", re.IGNORECASE)
# A price level in his own words: "much higher than 100".
_LEVEL = re.compile(r"\b(?:higher|above|over|more)\s+than\s+\$?"
                    r"(\d+(?:\.\d+)?)", re.IGNORECASE)
_VIEW = re.compile(
    r"\b(?:higher|lower|above|below|more|less)\s+than\b|\bgo(?:es|ing)?\s+"
    r"(?:much\s+|a\s+lot\s+)?(?:higher|lower|up|down)\b|\b(?:undervalued|"
    r"overvalued|cheap|expensive)\b", re.IGNORECASE)
_ASSIGNMENT = re.compile(r"\bassign(?:ed|ment)?\b", re.IGNORECASE)
_CLOSE_LEG = re.compile(r"\b(?:buy|bought|buying)[-_ ]to[-_ ]close\b",
                        re.IGNORECASE)
_CLOSE = re.compile(r"\bclos(?:e|ing)\b|\bbuy(?:ing)?\s+(?:it\s+|them\s+)?"
                    r"back\b", re.IGNORECASE)
_CONID = re.compile(r"^\s*([1-9]\d*)")
_COMBO_LEG = re.compile(r"([1-9]\d*)(?:@[^@\s/,;]*)?/(-?[1-9]\d*)")


# ----------------------------------------------------------------- helpers


def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _text(value: Any) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _clip(value: Any, limit: int = WHY_CHARS) -> str:
    text = _text(value)
    return text if len(text) <= limit else text[:limit - 3].rstrip() + "..."


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _aware(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _day_of(value: Any) -> date | None:
    text = _text(value)[:10]
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _second(value: Any) -> str:
    moment = _aware(value)
    return moment.strftime("%Y-%m-%dT%H:%M:%S") if moment else ""


def _when(value: Any) -> str:
    moment = _aware(value)
    return moment.strftime("%Y-%m-%dT%H:%MZ") if moment else "?"


def _ticker(value: Any) -> str | None:
    text = _text(value).upper()
    return text if re.fullmatch(r"[A-Z][A-Z0-9.]{0,9}", text) else None


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None


def _payload(record: Mapping[str, Any]) -> Mapping[str, Any]:
    return _map(record.get("payload"))


def cycle_start(cycle_id: Any) -> datetime | None:
    match = _CYCLE.search(str(cycle_id or ""))
    if not match:
        return None
    return datetime.strptime(match.group(1), "%Y%m%dT%H%M%S").replace(
        tzinfo=timezone.utc)


def review_day_for(now: datetime, tz: ZoneInfo = NEW_YORK) -> date:
    """Today after REVIEW_AFTER on a US trading day, else the trading day
    before: the latest day whose outputs are complete enough to read."""
    local = now.astimezone(tz)
    day = local.date()
    if is_trading_day(day) and local.time() >= REVIEW_AFTER:
        return day
    day -= timedelta(days=1)
    while not is_trading_day(day):
        day -= timedelta(days=1)
    return day


def day_bounds(day: date,
               tz: ZoneInfo = NEW_YORK) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time(0), tzinfo=tz)
    end = datetime.combine(day + timedelta(days=1), time(0), tzinfo=tz)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def _check(name: str, status: str, why: str) -> dict[str, str]:
    return {"name": name, "status": status, "why": why}


def verdict_for(kind: str, checks: Sequence[Mapping[str, Any]]) -> str:
    statuses = [check["status"] for check in checks]
    if FAIL in statuses:
        return REJECT
    if UNKNOWN in statuses:
        return OPEN
    return POSITIVE[kind]


def _item(kind: str, key: str, *, symbol: str | None, label: str,
          checks: list[dict[str, str]], **extra: Any) -> dict[str, Any]:
    verdict = verdict_for(kind, checks)
    reasons = [f"{check['name']}: {check['why']}" for check in checks
               if check["status"] == (FAIL if verdict == REJECT
                                      else UNKNOWN)]
    return {"kind": kind, "key": key, "symbol": symbol, "label": label,
            "checks": checks, "verdict": verdict, "why": reasons, **extra}


# --------------------------------------------------------------- tool reads


def _walk(value: Any) -> Iterator[Mapping[str, Any]]:
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, Mapping):
            yield item
            stack.extend(reversed(list(item.values())))
        elif isinstance(item, list):
            stack.extend(reversed(item))


def _call(row: Mapping[str, Any]) -> tuple[str, Mapping[str, Any]]:
    call = _map(row.get("call"))
    action = _text(row.get("action") or call.get("action")).lower()
    arguments = row.get("arguments")
    if not isinstance(arguments, Mapping):
        arguments = call.get("arguments")
    return action, _map(arguments)


def _result(row: Mapping[str, Any]) -> Any:
    result = row.get("result")
    if isinstance(result, Mapping) and isinstance(result.get("text"), str):
        result = result["text"]
    if isinstance(result, str):
        try:
            return json.loads(result)
        except ValueError:
            return None
    return result


def _conid(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return ""
    match = _CONID.match(str(value))
    return match.group(1) if match and not str(value).startswith(
        "0;;;") else ""


def listed_expiries(evidence: Any) -> dict[str, date]:
    """Underlying conid -> the furthest expiry an option-parameters read of
    the run listed for it."""
    out: dict[str, date] = {}
    for row in _walk(evidence):
        action, arguments = _call(row)
        if not action.endswith("get_option_parameters") or "result" not in row:
            continue
        underlying = _conid(arguments.get("underlying_contract_id"))
        result = _map(_result(row))
        days = []
        for expiry in _list(result.get("expirations")):
            text = _text(_map(expiry).get("date"))
            try:
                days.append(datetime.strptime(text, "%Y%m%d").date())
            except ValueError:
                continue
        if underlying and days:
            out[underlying] = max(days + ([out[underlying]]
                                          if underlying in out else []))
    return out


# ------------------------------------------------------------ the operator


def _symbol_of_terms(terms: Mapping[str, Any]) -> str | None:
    refs = _map(terms.get("instrument_refs"))
    for value in _list(refs.get("symbols")):
        name = _ticker(value)
        if name:
            return name
    words = _text(terms.get("contract_description")).split()
    return _ticker(terms.get("symbol")) or (_ticker(words[0]) if words
                                            else None)


def _combo(terms: Mapping[str, Any]) -> bool:
    refs = _map(terms.get("instrument_refs"))
    return any(str(c).startswith("0;;;") for c in _list(refs.get("conids"))
               ) or _text(terms.get("contract_id_ex")).startswith("0;;;")


class Operator:
    """His answers and dispositions, each bound to the instruction epoch
    and symbol it is about."""

    def __init__(self, profile_root: Path, staged: Sequence[Mapping[str, Any]],
                 cards: Sequence[Mapping[str, Any]]):
        from .decision_cards import (
            load_dispositions, load_instruction_answers)

        answers, _ = load_instruction_answers(
            profile_root / "operator" / "instruction_answers.jsonl")
        dispositions, _ = load_dispositions(
            profile_root / "operator" / "dispositions.jsonl")
        self.answers = list(answers)
        self.staged = list(staged)
        # Every known creation time per id (decision cards and staged
        # epochs), to tell which epoch an answer speaks for.
        self.creations: dict[str, list[datetime | None]] = {}
        for row in [*self.staged, *(
                _map(state) for card in cards
                for state in _list(card.get("instruction_states")))]:
            self.creations.setdefault(
                _text(str(row.get("instruction_id") or "")), []).append(
                    _aware(row.get("creation_time")))
        terms_of = {(str(row.get("instruction_id")),
                     _second(row.get("creation_time"))): _map(row.get("terms"))
                    for row in self.staged}
        self.card_of: dict[tuple[str, str], Mapping[str, Any]] = {}
        self.card_symbol: dict[str, str | None] = {}
        card_sale: dict[str, bool] = {}
        for card in cards:
            card_id = _text(card.get("card_id"))
            self.card_symbol[card_id] = _ticker(card.get("subject"))
            for state in _list(card.get("instruction_states")):
                state = _map(state)
                key = (_text(str(state.get("instruction_id") or "")),
                       _second(state.get("creation_time")))
                self.card_of[key] = card
                terms = terms_of.get(key, {})
                if _text(terms.get("side")).upper() == "SELL" and not _combo(
                        terms):
                    card_sale[card_id] = True
        # Every statement he made, with its symbol: answer lines bound to
        # the latest epoch of their id created before them, dispositions to
        # their card's subject.
        self.statements: list[dict[str, Any]] = []
        for row in answers:
            at = _aware(row.get("at"))
            epoch = self._epoch_before(_text(str(row.get("instruction_id")
                                                 or "")), at)
            if at is None or epoch is None:
                continue
            terms = _map(epoch.get("terms"))
            self.statements.append({
                "symbol": _symbol_of_terms(terms), "at": at,
                "verdict": row.get("answer"), "words": _text(row.get("words")),
                "sale": (_text(terms.get("side")).upper() == "SELL"
                         and not _combo(terms)),
                "source": f"instruction {row.get('instruction_id')} answer"})
        for row in dispositions:
            at = _aware(row.get("at"))
            card_id = _text(row.get("card_id"))
            if at is None:
                continue
            self.statements.append({
                "symbol": self.card_symbol.get(card_id) or _ticker(
                    card_id.split(":")[2] if card_id.count(":") >= 2
                    else None),
                "at": at, "verdict": row.get("disposition"),
                "words": _text(row.get("note")),
                "sale": card_sale.get(card_id, False),
                "source": f"card {card_id} disposition"})

    def _epoch_before(self, instruction_id: str,
                      at: datetime | None) -> Mapping[str, Any] | None:
        """The staged epoch a line about ``instruction_id`` written at
        ``at`` speaks for (runtime/decision_ledger.py ``speaks_for``)."""
        from .decision_ledger import speaks_for

        rows = [row for row in self.staged
                if str(row.get("instruction_id")) == instruction_id
                and _aware(row.get("creation_time")) is not None]
        creations = [_aware(row.get("creation_time")) for row in rows]
        return next((row for row in rows if speaks_for(
            at, _aware(row.get("creation_time")), creations)), None)

    def verdict_on(self, instruction_id: Any,
                   created: Any) -> dict[str, Any] | None:
        """His answer on this epoch (the last answer line that speaks for
        it, ``speaks_for``: IBKR reuses ids, so an older instruction never
        takes a newer one's answer), else its card's disposition."""
        from .decision_ledger import speaks_for

        if instruction_id is None:
            return None
        key = _text(str(instruction_id))
        created_at = _aware(created)
        creations = [*self.creations.get(key, ()), created_at]
        answer = None
        for row in self.answers:
            if _text(str(row.get("instruction_id"))) == key and speaks_for(
                    _aware(row.get("at")), created_at, creations):
                answer = row
        if answer is not None:
            return {"verdict": answer["answer"], "words": answer["words"],
                    "at": answer["at"], "source": "answer"}
        card = self.card_of.get((key, _second(created)))
        disposition = _map(_map(card).get("operator_disposition"))
        if disposition.get("disposition") not in (None, "unknown"):
            return {"verdict": disposition.get("disposition"),
                    "words": disposition.get("note"),
                    "at": disposition.get("at"), "source": "disposition"}
        return None

    def views(self, name: str | None, before: datetime | None
              ) -> list[Mapping[str, Any]]:
        """His statements on ``name`` before ``before`` that state a view
        of the price (direction words), oldest first."""
        return sorted((row for row in self.statements
                       if name and row["symbol"] == name
                       and before is not None and row["at"] < before
                       and _VIEW.search(row["words"])), key=_order)

    def rejections(self, name: str | None, before: datetime | None
                   ) -> list[Mapping[str, Any]]:
        return sorted((row for row in self.statements
                       if name and row["symbol"] == name and row["sale"]
                       and row["verdict"] == "rejected"
                       and before is not None and row["at"] < before),
                      key=_order)


def _order(row: Mapping[str, Any]) -> tuple[datetime, bool]:
    """Oldest first; at the same minute his verbatim answer last, so it is
    the one quoted."""
    return row["at"], row["source"].endswith("answer")


def agreement(verdict: str, operator: Mapping[str, Any] | None) -> str | None:
    said = _map(operator).get("verdict")
    if verdict == OPEN or said not in ("accepted", "rejected"):
        return None
    return "agrees" if (said == "rejected") == (verdict == REJECT) \
        else "disagrees"


# --------------------------------------------------------------- candidates


def day_candidates(records: Sequence[Mapping[str, Any]], profile_root: Path,
                   start: datetime, end: datetime) -> list[dict[str, Any]]:
    """Runs whose cycle started in ``[start, end)``: each accepted cycle's
    canonical input, and the last refused candidate of each cycle never
    accepted, in start order."""
    receipts = {
        _text(_payload(row).get("cycle_id")) for row in records
        if row.get("record_type") == "cycle_receipt"}
    runs: dict[str, dict[str, Any]] = {}
    for cycle_id in receipts:
        started = cycle_start(cycle_id)
        if started is None or not start <= started < end:
            continue
        data = _read_json(profile_root / "host_input" / f"{cycle_id}.json")
        runs[cycle_id] = {"cycle_id": cycle_id, "status": "accepted",
                          "start": started, "data": _map(data),
                          "found": isinstance(data, Mapping)}
    for row in records:
        if row.get("record_type") != "host_input_refusal":
            continue
        payload = _payload(row)
        candidate = _text(payload.get("candidate_id"))
        cycle_id = next((
            match.group(1) for text in (payload.get("input"), candidate)
            if (match := _INPUT_CYCLE.match(_text(text)))), None)
        started = cycle_start(cycle_id)
        if (cycle_id is None or started is None or cycle_id in receipts
                or not start <= started < end):
            continue
        name, _, digest = candidate.partition("@sha256:")
        data = None
        if name.endswith(".json") and re.fullmatch(r"[0-9a-f]{64}", digest):
            data = _read_json(profile_root / "host_staging" / "rejected"
                              / f"{name[:-5]}-{digest}.json")
        runs[cycle_id] = {"cycle_id": cycle_id, "status": "refused",
                          "start": started, "data": _map(data),
                          "found": isinstance(data, Mapping)}
    return sorted(runs.values(), key=lambda run: (run["start"],
                                                  run["cycle_id"]))


def operator_text(data: Mapping[str, Any]) -> list[tuple[str, str]]:
    """(pointer, text) for each sentence-bearing string the operator can
    read: the decision, host_work, findings, forecasts and opportunity
    updates."""
    found: list[tuple[str, str]] = []

    def visit(value: Any, pointer: str, key: str) -> None:
        if _ID_KEY.search(key):
            return
        if isinstance(value, Mapping):
            for child, item in value.items():
                visit(item, f"{pointer}/{child}", str(child))
        elif isinstance(value, list):
            for index, item in enumerate(value):
                visit(item, f"{pointer}/{index}", key)
        elif isinstance(value, str) and " " in value.strip():
            found.append((pointer, value))

    for section in _TEXT_SECTIONS:
        visit(data.get(section), f"/{section}", section)
    return found


def _phrases(texts: Sequence[tuple[str, str]],
             patterns: Sequence[re.Pattern[str]]) -> list[str]:
    hits: list[str] = []
    for _pointer, text in texts:
        for pattern in patterns:
            for match in pattern.finditer(text):
                phrase = _clip(match.group(0), QUOTE_CHARS)
                if phrase not in hits:
                    hits.append(phrase)
    return hits


def _addressed(pointer: str) -> bool:
    """False for a run's own research questions (host_work.question, an
    update's missing information): questions it asks itself, not him."""
    keys = [part for part in pointer.split("/") if part and
            not part.isdigit()]
    return not keys or keys[-1] not in _SELF_QUESTIONS


def text_checks(data: Mapping[str, Any]) -> list[dict[str, str]]:
    texts = operator_text(data)
    asks = _phrases([(pointer, text) for pointer, text in texts
                     if _addressed(pointer)], _ASKS)
    quota = _phrases(texts, _QUOTA)
    return [
        _check("asks you", FAIL if asks else PASS,
               "; ".join(f'"{phrase}"' for phrase in asks[:3])
               if asks else "no question or decision put to you"),
        _check("quota language", FAIL if quota else PASS,
               "; ".join(f'"{phrase}"' for phrase in quota[:3])
               if quota else "no duty, slot or engine standing in for a "
               "reason"),
    ]


# ------------------------------------------------------------- instructions


def _quote_checks(instruction: Mapping[str, Any], data: Mapping[str, Any],
                  conids: Sequence[tuple[str, str]]) -> list[dict[str, str]]:
    """Spread and Greeks on the run's own read of each leg (``conids`` is
    ``[(leg, conid)]``; Greeks on the opening leg)."""
    from .option_payoff import chain_reads

    if not conids or not data:
        return [_check("quote rules", UNKNOWN,
                       "no read of the contract in the run's record")]
    reads = chain_reads(data)
    problems, read = [], []
    for leg, conid in conids:
        quote = reads.quotes.get(conid)
        if quote is None:
            return [_check("quote rules", UNKNOWN,
                           f"the run never read the {leg} leg's quote")]
        if quote.bid is None or quote.ask is None or quote.bid > quote.ask:
            problems.append(f"{leg} leg has no two-sided quote")
        else:
            mid = (quote.bid + quote.ask) / 2.0
            share = (quote.ask - quote.bid) / mid if mid > 0 else math.inf
            read.append(f"{leg} spread {100 * share:.1f}% of mid")
            if share > MAX_SPREAD_OF_MID + 1e-9:
                problems.append(f"{leg} spread {100 * share:.1f}% of mid, "
                                f"over {100 * MAX_SPREAD_OF_MID:.0f}%")
        greeks_missing = quote.implied_vol is None or quote.delta is None
        if leg in ("sold", "opening") and greeks_missing:
            problems.append(f"{leg} leg read without "
                            + ("IV and delta" if quote.implied_vol is None
                               and quote.delta is None
                               else "IV" if quote.implied_vol is None
                               else "delta"))
    if problems:
        return [_check("quote rules", FAIL, "; ".join(problems))]
    return [_check("quote rules", PASS,
                   "; ".join(read) + "; IV and delta present")]


def _tick_check(instruction: Mapping[str, Any]) -> dict[str, str]:
    from .option_tick import limit_off_tick

    off = limit_off_tick({"instruction": instruction})
    if off is None:
        return _check("valid tick", UNKNOWN,
                      "not readable as an option or combo limit")
    limit = instruction.get("limit_price")
    return _check("valid tick", FAIL if off else PASS,
                  f"limit {limit} {'not ' if off else ''}on a valid tick")


def _thesis_for(records: Sequence[Mapping[str, Any]], cited: str,
                name: str | None) -> Mapping[str, Any] | None:
    from .theses import version_records

    for record in version_records(records):
        payload = _payload(record)
        if _text(payload.get("version_id")) == cited and payload.get(
                "symbol") == name:
            return payload
    return None


def _current_thesis(records: Sequence[Mapping[str, Any]], name: str | None,
                    at: datetime | None) -> Mapping[str, Any] | None:
    """The name's latest version recorded before ``at`` and not stale."""
    from .theses import (current_versions, price_observations,
                         results_calendar, thesis_status)

    if name is None or at is None:
        return None
    held = [row for row in records
            if (created := _aware(row.get("created_at"))) is not None
            and created <= at]
    payload = current_versions(held).get(name)
    if payload is None:
        return None
    status = thesis_status(payload, now=at,
                           results=results_calendar(held).get(name, ()),
                           prices=price_observations(held).get(name, ()))
    return None if status.get("stale") else payload


def _view_check(name: str | None, at: datetime | None, strike: float | None,
                right: str | None, thesis: Mapping[str, Any] | None,
                operator: Operator,
                records: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """A new sale against his dated statements on the name."""
    from .theses import version_records

    rejected = operator.rejections(name, at)
    if rejected:
        last = rejected[-1]
        newer = [payload for record in version_records(records)
                 if (payload := _payload(record)).get("symbol") == name
                 and (written := _aware(payload.get("written_at")))
                 is not None and last["at"] < written < (at or written)]
        if not newer:
            return _check(
                "your dated view", FAIL,
                f"re-proposes a {name} sale after you rejected one "
                f"({_when(last['at'])}, \"{_clip(last['words'], 70)}\") with "
                "no thesis written since")
    views = operator.views(name, at)
    if not views:
        return _check("your dated view", PASS,
                      f"no dated view of yours on {name} before it")
    treated = {_day_of(row.get("at")) for row in _list(_map(thesis).get(
        "operator_views")) if isinstance(row, Mapping)}
    for view in reversed(views):
        if any(day is not None and day >= view["at"].date()
               for day in treated):
            continue
        level = _LEVEL.search(view["words"])
        if (level and right == "CALL" and strike is not None
                and strike <= float(level.group(1))):
            return _check(
                "your dated view", FAIL,
                f"strike {strike:g} at or under the level in your "
                f"{view['at'].date().isoformat()} words: \""
                f"{_clip(view['words'], 70)}\"")
        return _check(
            "your dated view", FAIL,
            f"your {view['at'].date().isoformat()} view (\""
            f"{_clip(view['words'], 70)}\") is not weighed by a thesis")
    return _check("your dated view", PASS,
                  "every earlier view of yours is in the cited thesis")


def _legs(instruction: Mapping[str, Any]) -> tuple[
        Mapping[str, Any] | None, Mapping[str, Any] | None, dict[str, str]]:
    """(closing leg, opening leg, {"BUY"|"SELL": conid}) of a roll."""
    from .decision_rules import instruction_legs, parse_leg

    raw = instruction.get("legs")
    conids: dict[str, str] = {}
    if isinstance(raw, list) and raw:
        parsed = []
        for leg in raw:
            if not isinstance(leg, Mapping):
                continue
            terms = parse_leg(leg)
            parsed.append(terms)
            conid = _conid(leg.get("contract_id_ex") or leg.get("conid")
                           or leg.get("contract_id"))
            if conid and terms.get("side"):
                conids[terms["side"]] = conid
    else:
        parsed = instruction_legs(instruction)
    text = _text(instruction.get("contract_id_ex"))
    if text.startswith("0;;;"):
        for conid, ratio in _COMBO_LEG.findall(text[4:]):
            conids.setdefault("BUY" if int(ratio) > 0 else "SELL", conid)
    close = [leg for leg in parsed if leg.get("role") == "close" or (
        leg.get("role") is None and leg.get("side") == "BUY")]
    opening = [leg for leg in parsed if leg.get("role") == "open" or (
        leg.get("role") is None and leg.get("side") == "SELL")]
    return (close[0] if len(close) == 1 else None,
            opening[0] if len(opening) == 1 else None, conids)


def _roll_credit(instruction: Mapping[str, Any],
                 payoff: Mapping[str, Any] | None) -> tuple[float | None, str]:
    """(net credit a share, basis): the payoff's net, else the legs' own
    limits (sold minus bought), else a positive staged limit (host-task
    ROLL FORMAT: limit_price is +credit). A negative limit alone is
    IBKR's sign for a credit or a debit, so it stays unknown."""
    net = _number(_map(payoff).get("net_credit"))
    if net is not None:
        return net, "payoff from the run's reads"
    prices: dict[str, float] = {}
    for leg in _list(instruction.get("legs")):
        leg = _map(leg)
        action = _text(leg.get("action")).upper()
        price = _number(leg.get("limit_price"))
        if price is not None and ("SELL" in action or "BUY" in action):
            prices["SELL" if "SELL" in action else "BUY"] = price
    if len(prices) == 2:
        return prices["SELL"] - prices["BUY"], "legs' limits"
    limit = _number(instruction.get("limit_price"))
    if limit is not None and limit > 0:
        return limit, "staged limit"
    return None, "net credit not readable from the record"


def _roll_checks(instruction: Mapping[str, Any], data: Mapping[str, Any],
                 payoff: Mapping[str, Any] | None,
                 decision: Mapping[str, Any]) -> list[dict[str, str]]:
    from .option_payoff import chain_reads

    close, opening, conids = _legs(instruction)
    checks: list[dict[str, str]] = []
    credit, basis = _roll_credit(instruction, payoff)
    if credit is None:
        checks.append(_check("credit", UNKNOWN, basis))
    else:
        flow = "credit" if credit > 0 else "debit or zero"
        checks.append(_check("credit", PASS if credit > 0 else FAIL,
                             f"net {flow} {abs(credit):g} a share "
                             f"({basis})"))
    if close is None or opening is None:
        checks.append(_check("better strike", UNKNOWN,
                             "legs not readable"))
        checks.append(_check("furthest expiry", UNKNOWN,
                             "legs not readable"))
    else:
        old, new = _number(close.get("strike")), _number(opening.get("strike"))
        right = opening.get("right")
        if old is None or new is None or right not in ("CALL", "PUT"):
            checks.append(_check("better strike", UNKNOWN,
                                 "strikes not readable"))
        else:
            better = new > old if right == "CALL" else new < old
            checks.append(_check(
                "better strike", PASS if better else FAIL,
                f"{right.lower()} {old:g} to {new:g}"
                + ("" if better else (" (not up)" if right == "CALL"
                                      else " (not down)"))))
        expiry = opening.get("expiry")
        reads = chain_reads(data) if data else None
        listed = listed_expiries(data) if data else {}
        underlying = (reads.chain_underlying.get(conids.get("SELL", ""))
                      if reads else None)
        furthest = listed.get(underlying or "") or (
            next(iter(listed.values())) if len(listed) == 1 else None)
        if expiry is None or furthest is None:
            from .roll_expiry import expiry_choice
            checks.append(_check(
                "furthest expiry", UNKNOWN,
                "no listed expiries read for the underlying; the run says "
                + (expiry_choice(decision) or "nothing")))
        else:
            checks.append(_check(
                "furthest expiry", PASS if expiry >= furthest else FAIL,
                f"new leg {expiry.isoformat()}, furthest listed "
                f"{furthest.isoformat()}"))
    words = " ".join(text for _p, text in operator_text(
        {"decision": decision}))
    words = _CLOSE_LEG.sub(" ", words)
    missing = [name for name, pattern in (("accept assignment", _ASSIGNMENT),
                                          ("close", _CLOSE))
               if not pattern.search(words)]
    checks.append(_check(
        "weighs assignment and close", FAIL if missing else PASS,
        "does not weigh " + " or ".join(missing) if missing
        else "roll weighed against accept assignment and close"))
    return checks


def _instruction_item(run: Mapping[str, Any] | None,
                      instruction: Mapping[str, Any],
                      decision: Mapping[str, Any], *,
                      epoch: Mapping[str, Any] | None,
                      records: Sequence[Mapping[str, Any]],
                      operator: Operator) -> dict[str, Any]:
    from .decision_rules import parse_leg
    from .option_payoff import payoff_from_evidence
    from .theses import payoff_thesis
    from .thesis_required_sale import (
        CITE_FIELD, REASONS, new_sale, sale_symbol, thesis_problem)
    from .timestamps import effective_as_of

    data = _map((run or {}).get("data"))
    action = _text(instruction.get("action")).upper().replace(" ", "_")
    action = action.replace("-", "_")
    name = sale_symbol(instruction) if instruction else None
    name = name or _symbol_of_terms(_map((epoch or {}).get("terms")))
    created = (epoch or {}).get("creation_time")
    as_of = _aware(effective_as_of(data)) if data else None
    at = _aware(created) or as_of
    leg = parse_leg(instruction)
    sale = new_sale({**decision, "status": "recommended",
                     "instruction": instruction}) if instruction else False
    terms = _map((epoch or {}).get("terms"))
    # An IBKR epoch no run on record made: a single-contract SELL is read
    # as the new sale it most likely is (its card has no case either way).
    orphan_sale = (not instruction and epoch is not None
                   and _text(terms.get("side")).upper() == "SELL"
                   and not _combo(terms))
    payoff = None
    if run is not None and data and as_of is not None and action in (
            "SELL_TO_OPEN", "ROLL"):
        payoff = payoff_from_evidence(instruction, data, as_of=as_of)
    checks: list[dict[str, str]] = []
    thesis: Mapping[str, Any] | None = None
    if action == "ROLL":
        kind_word = "roll"
        checks += _roll_checks(instruction, data, payoff, decision)
        current = _current_thesis(records, name, at)
        if current is None:
            checks.append(_check("thesis value", NOTE,
                                 f"no current {name or 'name'} thesis"))
        elif run is not None and data and as_of is not None:
            valued = payoff_from_evidence(instruction, data, as_of=as_of,
                                          thesis=payoff_thesis(current))
            # A roll must beat the best of keep, close and accept
            # assignment under the thesis, not just be a credit.
            value = _number(_map(valued).get(
                "thesis_roll_margin_per_share"))
            checks.append(_check(
                "thesis value", UNKNOWN if value is None
                else PASS if value > 0 else FAIL,
                f"{current.get('version_id')}: "
                + ("not computable" if value is None
                   else f"{value:+.2f} a share over the best of keep, "
                        "close and accept assignment")))
        _close, _open, conids = _legs(instruction)
        legs = [(leg_name, conids[side]) for leg_name, side in (
            ("bought", "BUY"), ("sold", "SELL")) if side in conids]
        checks += _quote_checks(instruction, data, legs)
    elif sale or orphan_sale:
        kind_word = "new sale"
        if run is not None and data:
            problem = thesis_problem({**data, "decision": {
                **decision, "status": "recommended",
                "instruction": instruction}}, records)
            cited = _text(decision.get(CITE_FIELD))
            if problem is None:
                thesis = _thesis_for(records, cited, name)
                checks.append(_check("current thesis", PASS,
                                     f"cites {cited}"))
            else:
                checks.append(_check("current thesis", FAIL,
                                     REASONS.get(problem[0], problem[0])))
        else:
            checks.append(_check(
                "current thesis", FAIL,
                "no run on record made it, so no thesis was cited"))
        if payoff and not payoff.get("unavailable"):
            checks.append(_check("payoff line", PASS,
                                 _clip(payoff.get("sentence"), 200)))
        else:
            checks.append(_check(
                "payoff line", FAIL,
                _clip(_map(payoff).get("sentence"))
                or "no decision record to compute it from"))
        if thesis is not None and data and as_of is not None:
            valued = payoff_from_evidence(instruction, data, as_of=as_of,
                                          thesis=payoff_thesis(thesis))
            value = _number(_map(valued).get("thesis_ev_per_share"))
            checks.append(_check(
                "thesis value", UNKNOWN if value is None
                else PASS if value > 0 else FAIL,
                "not computable from the run's reads" if value is None
                else f"{value:+.2f} a share under {thesis.get('version_id')}"))
        else:
            checks.append(_check("thesis value", UNKNOWN,
                                 "no current thesis to value it"))
        checks.append(_view_check(name, at, _number(leg.get("strike")),
                                  leg.get("right"), thesis, operator,
                                  records))
        conid = _conid(instruction.get("contract_id_ex")
                       or instruction.get("contract_id"))
        if not conid and epoch is not None:
            conid = next((_conid(c) for c in _list(_map(_map(epoch.get(
                "terms")).get("instrument_refs")).get("conids"))
                if _conid(c)), "")
        checks += _quote_checks(instruction, data,
                                [("sold", conid)] if conid else [])
    else:
        kind_word = "instruction"
        conid = _conid(instruction.get("contract_id_ex"))
        if leg.get("option"):
            checks += _quote_checks(instruction, data,
                                    [("traded", conid)] if conid else [])
    tick_terms = instruction or {
        "limit_price": terms.get("limit_price"), "side": terms.get("side"),
        "contract_id_ex": next(iter(_list(_map(terms.get(
            "instrument_refs")).get("conids"))), "")}
    checks.append(_tick_check(tick_terms))
    if data:
        checks += text_checks(data)
    instruction_id = _text(str((epoch or {}).get("instruction_id")
                               or decision.get("ibkr_instruction_id")
                               or "")) or None
    description = _text(instruction.get("contract_description")) or (
        f"{name or '?'} {terms.get('side') or '?'} (contract as saved)")
    limit = instruction.get("limit_price", terms.get("limit_price"))
    label = (f"{instruction_id + ' ' if instruction_id else ''}"
             f"{description} limit {limit}")
    item = _item("instruction", f"instruction:{instruction_id or '-'}:"
                 f"{_second(created) or (run or {}).get('cycle_id')}",
                 symbol=name, label=label, checks=checks,
                 action=action or _text(terms.get("side")) or None,
                 kind_word=kind_word, instruction_id=instruction_id,
                 created=_second(created) or None,
                 staged=epoch is not None,
                 cycle_id=(run or {}).get("cycle_id"),
                 run_status=(run or {}).get("status"),
                 payoff=_map(payoff).get("sentence"),
                 iv_pct=_number(_map(payoff).get("iv_pct")))
    item["operator"] = operator.verdict_on(instruction_id, created)
    item["agreement"] = agreement(item["verdict"], item["operator"])
    return item


def instruction_items(runs: Sequence[Mapping[str, Any]],
                      staged: Sequence[Mapping[str, Any]],
                      records: Sequence[Mapping[str, Any]],
                      operator: Operator, start: datetime,
                      end: datetime) -> tuple[list[dict[str, Any]], set[str]]:
    """Instruction items, and the cycle ids that produced one."""
    from .instruction_chain import ACCEPTED, REFUSED, candidate_effects

    items: list[dict[str, Any]] = []
    covered: set[tuple[str, str]] = set()
    producers: set[str] = set()
    epochs = {(str(row.get("instruction_id")), _second(row.get(
        "creation_time"))): row for row in staged}
    for run in runs:
        data = run["data"]
        decision = _map(data.get("decision"))
        instruction = _map(decision.get("instruction"))
        if decision.get("status") != "recommended" or not instruction:
            continue
        effects = candidate_effects(
            data, status=ACCEPTED if run["status"] == "accepted" else REFUSED,
            source=run["status"])
        creates = list(effects.get("creates") or ())
        wanted = _text(str(decision.get("ibkr_instruction_id") or ""))
        create = next((c for c in creates if c.get("instruction_id")
                       == wanted), creates[0] if creates else None)
        epoch = None
        if create is not None:
            key = (str(create.get("instruction_id")),
                   _second(create.get("creation_time")))
            covered.add(key)
            epoch = epochs.get(key) or {
                "instruction_id": create.get("instruction_id"),
                "creation_time": create.get("creation_time"),
                "terms": {}}
            if not epoch.get("creation_time"):
                epoch = {**epoch, "creation_time": None}
        try:
            items.append(_instruction_item(run, instruction, decision,
                                           epoch=epoch, records=records,
                                           operator=operator))
        except Exception as error:  # noqa: BLE001 - one record never sinks it
            items.append(_failed("instruction", run["cycle_id"], error))
        producers.add(run["cycle_id"])
    for key, row in sorted(epochs.items(), key=lambda kv: kv[0][1]):
        created = _aware(row.get("creation_time"))
        if key in covered or created is None or not start <= created < end:
            continue
        try:
            items.append(_instruction_item(None, {}, {}, epoch=row,
                                           records=records,
                                           operator=operator))
        except Exception as error:  # noqa: BLE001
            items.append(_failed("instruction", key[0], error))
    items.sort(key=lambda item: item.get("created") or _second(
        cycle_start(item.get("cycle_id"))) or "")
    return items, producers


def _failed(kind: str, key: str, error: Exception) -> dict[str, Any]:
    return _item(kind, f"{kind}:{key}", symbol=None, label=str(key),
                 checks=[_check("review", UNKNOWN,
                                f"could not read the record "
                                f"({type(error).__name__})")])


# -------------------------------------------------------------- withdrawals


def withdrawal_items(runs: Sequence[Mapping[str, Any]]
                     ) -> list[dict[str, Any]]:
    from .instruction_chain import (
        ACCEPTED, REFUSED, candidate_effects, destructive_finding)

    items = []
    for run in runs:
        effects = candidate_effects(
            run["data"], status=ACCEPTED if run["status"] == "accepted"
            else REFUSED, source=run["status"])
        for delete in effects.get("deletes") or ():
            row = destructive_finding(effects, delete)
            exact = row["before"] == "exact"
            absent = row["read_back"] == "absent"
            checks = [
                _check("exact identity", PASS if exact else FAIL,
                       "read before the delete" if exact
                       else "deleted without an exact read of which "
                       "instruction it was"),
                _check("read back", PASS if absent else (
                    UNKNOWN if row["read_back"] in (None, "unknown")
                    else FAIL),
                    f"read back {row['read_back'] or 'missing'}"),
                _check("reason", NOTE, row["explanation"]),
            ]
            items.append(_item(
                "withdrawal", f"withdrawal:{row['instruction_id']}:"
                f"{row['creation_epoch'] or run['cycle_id']}",
                symbol=None, label=f"instruction {row['instruction_id']} "
                f"(created {row['creation_epoch'] or '?'})", checks=checks,
                cycle_id=run["cycle_id"], run_status=run["status"],
                instruction_id=row["instruction_id"]))
    return items


# ------------------------------------------------------------------ theses


def scenario_volatility(scenarios: Mapping[str, Any], written: datetime,
                        horizon: date) -> float | None:
    """Annual volatility the scenario spread implies: the probability
    weighted standard deviation of log prices over the square root of the
    years to the horizon's US close."""
    from .option_payoff import years_to_expiry

    rows = []
    for name in SCENARIOS:
        row = _map(scenarios.get(name))
        p, price = _number(row.get("p")), _number(row.get("price"))
        if p is None or price is None or p < 0 or price <= 0:
            return None
        rows.append((p, math.log(price)))
    total = sum(p for p, _ in rows)
    years = years_to_expiry(horizon, written)
    if total <= 0 or years <= 0:
        return None
    mean = sum(p * value for p, value in rows) / total
    variance = sum(p * (value - mean) ** 2 for p, value in rows) / total
    return math.sqrt(variance / years)


def stated_iv(texts: Iterable[Any]) -> float | None:
    """The first implied volatility the text states, as a fraction (the
    midpoint of a range)."""
    for text in texts:
        for match in _IV.finditer(_text(text)):
            if match.group("after"):
                low = high = float(match.group("after"))
            else:
                if _NOT_VOL.search(match.group("gap") or ""):
                    continue
                low = float(match.group("low"))
                high = float(match.group("high") or low)
            value = (low + high) / 200.0
            if 0.03 <= value <= 3.0:
                return value
    return None


def thesis_checks(content: Mapping[str, Any], *, name: str | None,
                  written: datetime | None,
                  records: Sequence[Mapping[str, Any]], operator: Operator,
                  chain_iv: Mapping[str, float],
                  day_end: datetime) -> list[dict[str, str]]:
    from .theses import price_observations, results_calendar, thesis_status

    checks: list[dict[str, str]] = []
    scenarios = _map(content.get("scenarios"))
    written_day = written.date() if written else None
    unsourced = []
    for scenario in SCENARIOS:
        drivers = [_map(d) for d in _list(_map(scenarios.get(scenario)).get(
            "drivers"))]
        good = [d for d in drivers
                if _text(d.get("claim"))
                and len(_text(d.get("source") or d.get("source_url_or_ref")))
                >= 3
                and (observed := _day_of(d.get("observed_at"))) is not None
                and (written_day is None or observed <= written_day)]
        if not drivers or len(good) < len(drivers):
            unsourced.append(f"{scenario} {len(good)} of {len(drivers)}")
    checks.append(_check(
        "drivers sourced", FAIL if unsourced else PASS,
        ("sourced and dated drivers: " + ", ".join(unsourced))
        if unsourced else "every scenario has sourced, dated drivers"))
    challenger = _map(content.get("challenger"))
    points = [p for p in _list(challenger.get("points")) if _text(p)]
    unresolved = [p for p in _list(challenger.get("unresolved")) if _text(p)]
    checks.append(_check(
        "challenger", PASS if _text(challenger.get("by")) and points else FAIL,
        f"{len(points)} points, {len(unresolved)} unresolved, by "
        f"\"{_clip(challenger.get('by'), 60)}\""
        if _text(challenger.get("by")) and points
        else "no challenger section with points"))
    note = _text(content.get("market_contrast_note"))
    checks.append(_check("market contrast", PASS if note else FAIL,
                         "stated" if note else "no market contrast note"))
    horizon = _day_of(content.get("horizon"))
    vol = (scenario_volatility(scenarios, written, horizon)
           if written is not None and horizon is not None else None)
    iv = stated_iv([note, *points, *unresolved])
    source = "stated in the thesis"
    if iv is None and name in chain_iv:
        iv, source = chain_iv[name] / 100.0, "the day's chain read"
    if vol is None:
        checks.append(_check("scenario volatility", UNKNOWN,
                             "scenarios or horizon not readable"))
    elif iv is None:
        checks.append(_check(
            "scenario volatility", UNKNOWN,
            f"spread implies {100 * vol:.0f}% a year; no implied volatility "
            "stated or read to compare"))
    else:
        narrow = vol < MIN_SCENARIO_VOL_SHARE * iv
        checks.append(_check(
            "scenario volatility", FAIL if narrow else PASS,
            f"spread implies {100 * vol:.0f}% a year against "
            f"{100 * iv:.0f}% implied ({source})"
            + ("; under half: too narrow to price far upside" if narrow
               else "")))
    views = operator.views(name, written)
    treated = {_day_of(_map(row).get("at")) for row in _list(
        content.get("operator_views"))}
    missing = [view for view in views
               if not any(day is not None and day >= view["at"].date()
                          for day in treated)]
    checks.append(_check(
        "your views carried", FAIL if missing else PASS,
        (f"your {missing[-1]['at'].date().isoformat()} view (\""
         f"{_clip(missing[-1]['words'], 60)}\") is missing")
        if missing else (f"{len(views)} dated view(s) of yours carried"
                         if views else "no dated view of yours on the name")))
    if written is not None and name:
        at = min(day_end, datetime.now(timezone.utc))
        held = [row for row in records
                if (created := _aware(row.get("created_at"))) is not None
                and created <= at]
        status = thesis_status(
            {**content, "written_at": written.isoformat()}, now=max(at,
                                                                    written),
            results=results_calendar(held).get(name, ()),
            prices=price_observations(held).get(name, ()))
        checks.append(_check(
            "current", FAIL if status.get("stale") else PASS,
            status.get("reason") or f"not stale at the day's end (last "
            f"results: {status.get('last_results')})"))
    return checks


def thesis_items(records: Sequence[Mapping[str, Any]], operator: Operator,
                 chain_iv: Mapping[str, float], start: datetime,
                 end: datetime) -> list[dict[str, Any]]:
    from .theses import DRAFT_RECORD_TYPE, RECORD_TYPE

    items = []
    for record in records:
        kind = record.get("record_type")
        created = _aware(record.get("created_at"))
        if kind not in (RECORD_TYPE, DRAFT_RECORD_TYPE) or created is None \
                or not start <= created < end:
            continue
        payload = _payload(record)
        try:
            if kind == RECORD_TYPE:
                content, written = payload, _aware(payload.get("written_at"))
                ident = _text(payload.get("version_id"))
                provenance = _text(_map(payload.get("provenance")).get(
                    "kind"))
            else:
                content = _map(payload.get("content"))
                written = _aware(payload.get("observed_at"))
                ident = _text(payload.get("draft_id"))
                provenance = _text(payload.get("provenance"))
            name = _ticker(payload.get("symbol"))
            checks = thesis_checks(content, name=name, written=written,
                                   records=records, operator=operator,
                                   chain_iv=chain_iv, day_end=end)
            items.append(_item(
                "thesis_version" if kind == RECORD_TYPE else "thesis_draft",
                f"{kind}:{ident}", symbol=name,
                label=f"{ident} ({provenance or '?'}), horizon "
                f"{_text(content.get('horizon')) or '?'}", checks=checks,
                record_id=record.get("record_id"), written=_when(written)))
        except Exception as error:  # noqa: BLE001
            items.append(_failed(kind, str(record.get("record_id")), error))
    return items


# --------------------------------------------------------------------- runs


def run_items(runs: Sequence[Mapping[str, Any]], producers: set[str]
              ) -> list[dict[str, Any]]:
    items = []
    for run in runs:
        if run["cycle_id"] in producers:
            continue
        data = run["data"]
        decision = _map(data.get("decision"))
        if not run["found"]:
            checks = [_check("record", UNKNOWN, "candidate not on record")]
        elif not decision:
            checks = [_check("record", UNKNOWN, "no decision recorded")]
        else:
            checks = text_checks(data)
        items.append(_item(
            "run", f"run:{run['cycle_id']}", symbol=None,
            label=f"{run['cycle_id']} ({run['status']}, decision "
            f"{decision.get('status') or 'none'})", checks=checks,
            cycle_id=run["cycle_id"], run_status=run["status"]))
    return items


# ------------------------------------------------------------------ the day


def review_day(records: Sequence[Mapping[str, Any]],
               profile_root: Path | str, day: date, *,
               tz: ZoneInfo = NEW_YORK) -> dict[str, Any]:
    """Every output of ``day`` with its checks and verdict (module
    docstring)."""
    from .decision_cards import (
        build_decision_cards, load_dispositions, staged_instructions)

    root = Path(profile_root)
    records = [row for row in records if isinstance(row, Mapping)]
    start, end = day_bounds(day, tz)
    dispositions, _ = load_dispositions(
        root / "operator" / "dispositions.jsonl")
    cards = build_decision_cards(records, dispositions=dispositions)
    staged = staged_instructions(records)
    operator = Operator(root, staged, cards)
    runs = day_candidates(records, root, start, end)
    instructions, producers = instruction_items(
        runs, staged, records, operator, start, end)
    chain_iv: dict[str, float] = {}
    for item in instructions:
        if item.get("symbol") and item.get("iv_pct") is not None:
            chain_iv[item["symbol"]] = item["iv_pct"]
    items = [*instructions, *withdrawal_items(runs),
             *thesis_items(records, operator, chain_iv, start, end),
             *run_items(runs, producers)]
    return {"day": day.isoformat(), "tz": tz.key, "items": items,
            "counts": counts(items)}


def counts(items: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    groups = {}
    for group, kinds in GROUPS:
        verdicts = Counter(item["verdict"] for item in items
                           if item["kind"] in kinds)
        groups[group] = {"total": sum(verdicts.values()),
                         **{word: verdicts[word] for word in VERDICTS
                            if verdicts[word]}}
    said = [item for item in items if item.get("operator")]
    return {
        "outputs": len(items),
        "verdicts": {word: sum(1 for item in items
                               if item["verdict"] == word)
                     for word in VERDICTS},
        "groups": groups,
        "your_verdicts": len(said),
        "agree": sum(1 for item in said if item.get("agreement") == "agrees"),
        "disagree": sum(1 for item in said
                        if item.get("agreement") == "disagrees"),
    }


def status_line(review: Mapping[str, Any]) -> str:
    """Counts only: no symbol, id or amount, so FEEDBACK and the public
    brain report can carry it."""
    tally = _map(review.get("counts"))
    parts = []
    for group, _kinds in GROUPS:
        row = _map(_map(tally.get("groups")).get(group))
        words = [f"{word} {row[word]}" for word in VERDICTS if row.get(word)]
        parts.append(f"{group} {row.get('total', 0)}"
                     + (f" ({', '.join(words)})" if words else ""))
    return (f"output review {review.get('day')}: {tally.get('outputs', 0)} "
            "outputs read as the operator would: " + "; ".join(parts)
            + f"; operator verdicts on them {tally.get('your_verdicts', 0)} "
            f"(review agrees {tally.get('agree', 0)}, disagrees "
            f"{tally.get('disagree', 0)})")


def feedback_section(records: Sequence[Mapping[str, Any]], *,
                     profile_root: Path | str,
                     now: datetime) -> dict[str, Any]:
    """FEEDBACK ``output_review``: the status line of the latest reviewed
    day (counts only)."""
    day = review_day_for(now)
    review = review_day(records, profile_root, day)
    return {
        "day": review["day"],
        "line": status_line(review),
        "counts": review["counts"],
        "what_this_means": (
            "Every output of that New York day (instructions, withdrawals, "
            "thesis adoptions and drafts, each run's text) read the way the "
            "operator would: would transmit, adopt or accept; would reject "
            "(a check failed: no current thesis, no payoff line, negative "
            "thesis value, his dated view ignored, quote or tick rules, a "
            "question or quota language put to him); open (the records "
            "cannot decide). The private report on the Mac names each item "
            "and why."),
    }


__all__ = [
    "ACCEPT", "ADOPT", "MAX_SPREAD_OF_MID", "MIN_SCENARIO_VOL_SHARE", "OPEN",
    "REJECT", "REVIEW_AFTER", "TRANSMIT", "VERDICTS", "counts",
    "day_bounds", "day_candidates", "feedback_section", "operator_text",
    "review_day", "review_day_for", "scenario_volatility", "stated_iv",
    "status_line", "text_checks", "verdict_for",
]
