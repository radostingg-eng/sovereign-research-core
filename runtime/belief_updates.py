"""What changed my mind: belief updates, linked and measured (#416, item 4).

Brain review item 4 (2026-10-27): 5 adversarial disputes and 4 observed
change conditions changed 0 decisions, and no record said when a view on a
name moved, from what, or on which evidence. This module makes belief
changes explicit, linked and measurable.

Host rows (``belief_updates``, an optional top-level candidate list; the
existing decision.change_conditions, change_condition_reviews and
repetition_review rows have closed shapes bound to the latest decision of
any subject, so they cannot carry a per-subject prior). From
``BELIEF_UPDATES_EFFECTIVE_AT`` (the cycle's own effective ``as_of``,
strictly after; never the wall clock) a run whose decision on a subject
differs from that subject's prior card (decision status, idea state, a
probability or target) adds one row::

    {"subject": "QKVQ", "kind": "changed",
     "prior_card_id": "card:cycle:cycle-...",
     "new_view": "recommended: ...",
     "evidence_ids": ["finding:...", "condition:...", "forecast-outcome:...",
                      "adversarial-dispute:..."],
     "change_back": "what would change it back",
     "prior_probability": 0.3, "new_probability": 0.2}

A run that kept its decision although new evidence arrived adds ``kind``
``held`` with ``held_because`` instead of ``new_view`` and ``change_back``.
The probabilities are optional (stance words are fine).

Validation (``belief_update_errors``; QUALITY only, never refusing).
``prior_card_id`` resolves when it names a decision card the journal could
build at the cycle's ``as_of`` (``card:...``, FEEDBACK decision_cards) or a
decision or idea record (``cycle-stage:<cycle>:decision``,
``cycle-receipt:<cycle>``, ``opportunity-event:...``, the NEXT_RUN
memory_packets keys) created at or before ``as_of``. An evidence id
resolves when it is this cycle's own ``finding:``/``stage:`` ref, a
``condition:<id>`` of this cycle's decision.change_conditions or
change_condition_reviews, the record id of one of this cycle's adversarial
disputes, forecasts, forecast outcomes or opportunity events, or a journal
record id (or a ``finding:``/``condition:`` of an earlier accepted cycle)
created at or before ``as_of`` that is not this cycle's own. The cutoff is
the cycle's own ``as_of``, so a later pass re-admitting the cycle finds the
same answer. Admission (`runtime/admission_policy.py`, one prefix handler)
then drops an unknown prior id (the row stays, unlinked), an unknown
evidence id or a malformed row, and warns.

Records. ``persist_belief_updates`` appends one ``belief_update`` record per
admitted row, ``belief-update:<cycle_id>:<n>``, caused by the cycle receipt
and the prior decision's record, with the prior the Mac read by id (card,
cycle, status, one-line thesis) next to the host's new view, evidence and
change-back condition. A record already in the journal is skipped, never
compared, so re-persisting cannot raise a payload mismatch. Pre-cutover
cycles are untouched: nothing is validated, dropped or written.

Read side (``derive_changes``). Whatever the host wrote, the Mac derives
belief changes from the journal: consecutive accepted decisions on the same
subject with different statuses (blocked runs did not decide and are
skipped) and idea state changes (an opportunity event moving between
screened, researching, watch, actionable, rejected and invalidated). A
decision's subjects are its structured names (the decision instruction,
the selected research agenda candidate, created instructions, registered
forecasts) and the known ticker its cycle id is labelled with
(``cycle-...-qkvqpremium1`` is QKVQ); a focused run with none is read
for known tickers in its host_work question. A derived change is explained when a ``changed`` row of the
same cycle names the subject or links its prior; otherwise it is flagged
unexplained. A change that undoes the same subject's previous change
within 7 days is a reversal. ``summarise`` is
the FEEDBACK ``belief_updates`` counter (7 days); ``ops/brain_report.py``
prints the day's updates and the week's reversals.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Mapping, Sequence

from .book_events import canonical_underlying
from .cutover_activation import revision_active
from .timestamps import effective_as_of, parse_iso_timestamp

FIELD = "belief_updates"
RECORD_TYPE = "belief_update"
RECORD_PREFIX = "belief-update"
BELIEF_UPDATES_EFFECTIVE_AT = "2026-10-31T00:00:00Z"
SCHEMA_VERSION = 1
KINDS = ("changed", "held")
MAX_ROWS = 8
MAX_EVIDENCE = 8
TEXT_CHARS = 300
THESIS_CHARS = 160
MAX_ID_CHARS = 200
WINDOW_DAYS = 7
# R8 (#416): the row shape prompts/host-task.md used to carry; the host
# reads it here, beside the changes it explains.
ROW_SHAPE = (
    "A row explains a change: {subject, kind \"changed\", prior_card_id "
    "(the prior card_id, or its cycle-stage:<cycle>:decision or "
    "opportunity-event: id, copied exactly), new_view, evidence_ids (the "
    "finding:, condition:, forecast-outcome: or adversarial-dispute: ids "
    "that changed it), change_back (what would change it back), optional "
    "prior_probability and new_probability}; when new evidence arrived and "
    "the view held: {subject, kind \"held\", prior_card_id, evidence_ids, "
    "held_because}."
)
MAX_LISTED = 3

NOT_LIST_CODE = "belief_updates_not_list"
INVALID_CODE = "belief_update_invalid"
PRIOR_UNKNOWN_CODE = "belief_update_prior_unknown"
EVIDENCE_UNKNOWN_CODE = "belief_update_evidence_unknown"
CODE_PREFIX = "belief_update"
DROPPED_ID_CODES = frozenset({PRIOR_UNKNOWN_CODE, EVIDENCE_UNKNOWN_CODE})

# Problems that drop the whole row; any other problem drops one field.
ROW_PROBLEMS = frozenset({
    "not_object", "over_limit", "kind", "subject", "new_view",
    "change_back", "held_because",
})
PROBABILITY_FIELDS = ("prior_probability", "new_probability")
TEXT_FIELDS = ("new_view", "change_back", "held_because")
NATURAL_MODES = frozenset({
    "production-host-full-cycle", "production-host-work-session",
    "production",
})
# Idea states that are a view on the idea (``new`` is only its creation).
IDEA_VIEW_STATES = frozenset({
    "screened", "researching", "watch", "actionable", "rejected",
    "invalidated",
})
NO_VIEW_STATUSES = frozenset({"", "blocked"})
# Words written where an instrument goes that are never a ticker.
NOT_TICKERS = frozenset({
    "ALL", "BOOK", "BONDS", "CASH", "EQUITY", "ETF", "FX", "HEDGE", "IBKR",
    "INDEX", "LEAP", "LEAPS", "MACRO", "MARKET", "MULTI", "NONE", "OPTION",
    "OTHER", "PORTFOLIO", "RATES", "RISK", "ROLL", "ROLLS", "STOCK",
    "STOCKS", "TREE", "USD", "EUR",
})

_CYCLE_START = re.compile(r"(\d{8})T(\d{6})Z?", re.IGNORECASE)
_SYMBOL = re.compile(r"[A-Z][A-Z0-9]{0,5}(?: [A-Z])?")
_SLUG = re.compile(r"^.*?\d{8}T\d{6}Z?-", re.IGNORECASE)


# --------------------------------------------------------------- helpers

def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _id_text(value: Any) -> str:
    return value[:MAX_ID_CHARS] if isinstance(value, str) else ""


def _payload(record: Mapping[str, Any]) -> Mapping[str, Any]:
    return _map(record.get("payload"))


def _clip(value: Any, limit: int) -> str | None:
    text = " ".join(_text(value).split())
    if not text:
        return None
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


def _aware(value: Any) -> datetime | None:
    parsed = parse_iso_timestamp(value) if isinstance(value, str) else None
    if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def cycle_start(cycle_id: Any) -> datetime | None:
    match = _CYCLE_START.search(str(cycle_id or ""))
    if not match:
        return None
    try:
        return datetime.strptime(
            match.group(1) + match.group(2), "%Y%m%d%H%M%S",
        ).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def symbol(value: Any) -> str | None:
    """A plain ticker (``QKVQ``, ``QJZ B``), or None."""
    name = canonical_underlying(value)
    if not name or not _SYMBOL.fullmatch(name) or name in NOT_TICKERS:
        return None
    return name


def _mentions(text: Any, name: str) -> bool:
    """The upper-case ticker as a whole word (3+ characters, so prose such
    as ``A`` or ``ON`` is never read as a ticker)."""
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


def _own(record: Mapping[str, Any], cycle_id: str) -> bool:
    if not cycle_id:
        return False
    if _record_cycle(record) == cycle_id:
        return True
    return cycle_id in _text(record.get("record_id")).split(":")


def _decision_cycle(record_id: str) -> str | None:
    """The cycle of ``cycle-stage:<cycle>:decision`` or
    ``cycle-receipt:<cycle>``."""
    if record_id.startswith("cycle-receipt:"):
        return record_id[len("cycle-receipt:"):] or None
    if record_id.startswith("cycle-stage:") and record_id.endswith(
            ":decision"):
        return record_id[len("cycle-stage:"):-len(":decision")] or None
    return None


# ---------------------------------------------------------------- cutover

def _after_cutover(value: Any) -> bool:
    observed = _aware(value)
    cutover = _aware(BELIEF_UPDATES_EFFECTIVE_AT)
    return (observed is not None and cutover is not None and observed > cutover
            and revision_active("belief_updates", observed,
                                BELIEF_UPDATES_EFFECTIVE_AT))


def belief_updates_apply(data: Any) -> bool:
    """True when this cycle's effective as_of is strictly after the cutover;
    a missing or unparseable as_of stays on the pre-cutover side."""
    return isinstance(data, Mapping) and _after_cutover(effective_as_of(data))


# ------------------------------------------------------------- resolution

def own_refs(data: Mapping[str, Any]) -> set[str]:
    """Evidence ids this cycle itself creates."""
    from .decision_repetition import _current_evidence_refs

    refs = set(_current_evidence_refs(data))
    decision = _map(data.get("decision"))
    for row in _list(decision.get("change_conditions")):
        if _text(_map(row).get("id")):
            refs.add(f"condition:{_text(_map(row).get('id'))}")
    for row in _list(decision.get("change_condition_reviews")):
        if _text(_map(row).get("condition_id")):
            refs.add(f"condition:{_text(_map(row).get('condition_id'))}")
    for key, field, prefix in (
            ("adversarial_disputes", "dispute_id", "adversarial-dispute"),
            ("forecast_registrations", "forecast_id", "forecast"),
            ("forecast_outcomes", "forecast_id", "forecast-outcome"),
            ("opportunity_updates", "event_id", "opportunity-event")):
        for row in _list(data.get(key)):
            value = _text(_map(row).get(field))
            if value:
                refs.add(f"{prefix}:{value}")
    return refs


class _Known:
    """What the journal held at the cutover, other than the cycle's own."""

    def __init__(self, records: Iterable[Any], cutoff: datetime | None,
                 cycle_id: str):
        self.cycle_id = cycle_id
        self.records: list[Mapping[str, Any]] = []
        self.by_id: dict[str, Mapping[str, Any]] = {}
        self.refs: set[str] = set()
        self._cards: tuple[dict, dict] | None = None
        if cutoff is None:
            return
        for record in records:
            if not isinstance(record, Mapping):
                continue
            created = _aware(record.get("created_at"))
            if created is None or created > cutoff or _own(record, cycle_id):
                continue
            self.records.append(record)
            record_id = _text(record.get("record_id"))
            if not record_id:
                continue
            self.by_id.setdefault(record_id, record)
            self.refs.add(record_id)
            payload = _payload(record)
            if record_id.endswith(":decision"):
                for row in _list(_map(payload.get("output")).get("findings")):
                    if _text(_map(row).get("id")):
                        self.refs.add(f"finding:{_text(_map(row).get('id'))}")
            if record.get("record_type") == "cycle_receipt":
                for row in _list(payload.get("decision_change_conditions")):
                    if _text(_map(row).get("id")):
                        self.refs.add(
                            f"condition:{_text(_map(row).get('id'))}")

    def cards(self) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
        if self._cards is None:
            from .decision_cards import decision_cards_by_cycle

            try:
                self._cards = (decision_cards_by_cycle(self.records)
                               if self.records else ({}, {}))
            except Exception:  # noqa: BLE001 - a card id then stays unknown
                self._cards = ({}, {})
        return self._cards

    def _decision(self, cycle_id: str) -> dict[str, Any] | None:
        receipt = self.by_id.get(f"cycle-receipt:{cycle_id}")
        stage = self.by_id.get(f"cycle-stage:{cycle_id}:decision")
        if receipt is None and stage is None:
            return None
        output = _map(_payload(stage or {}).get("output"))
        status = (_text(_payload(receipt or {}).get("decision_status"))
                  or _text(output.get("decision_status")))
        return {
            "card_id": self.cards()[1].get(cycle_id),
            "cycle_id": cycle_id,
            "status": status.lower() or None,
            "thesis": _clip(output.get("rationale"), THESIS_CHARS),
            "record_id": (f"cycle-receipt:{cycle_id}" if receipt is not None
                          else f"cycle-stage:{cycle_id}:decision"),
        }

    def prior(self, ident: str) -> dict[str, Any] | None:
        """The prior view ``ident`` names, read from the journal."""
        if self.cycle_id and self.cycle_id in ident.split(":"):
            return None
        if ident.startswith("card:"):
            card = self.cards()[0].get(ident)
            if not card or not _text(card.get("latest_cycle_id")):
                return None
            latest = _text(card.get("latest_cycle_id"))
            return {
                "card_id": ident,
                "cycle_id": latest,
                "status": _text(card.get("status")).lower() or None,
                "thesis": _clip(card.get("rationale"), THESIS_CHARS),
                "record_id": (f"cycle-receipt:{latest}"
                              if f"cycle-receipt:{latest}" in self.by_id
                              else None),
            }
        if ident not in self.by_id:
            return None
        decision_cycle = _decision_cycle(ident)
        if decision_cycle:
            return self._decision(decision_cycle)
        record = self.by_id[ident]
        if record.get("record_type") == "opportunity_event":
            payload = _payload(record)
            cycle_id = _record_cycle(record)
            return {
                "card_id": self.cards()[1].get(cycle_id),
                "cycle_id": cycle_id or None,
                "status": _text(payload.get("to_state")).lower() or None,
                "thesis": _clip(payload.get("thesis")
                                or payload.get("rationale"), THESIS_CHARS),
                "record_id": ident,
                "opportunity_id": _text(payload.get("opportunity_id")) or None,
            }
        return None


def _known(data: Mapping[str, Any], records: Iterable[Any]) -> _Known:
    return _Known(records, _aware(effective_as_of(data)),
                  _text(data.get("cycle_id")))


# ------------------------------------------------------------- validation

def _probability_ok(value: Any) -> bool:
    return (value is None or (
        isinstance(value, (int, float)) and not isinstance(value, bool)
        and 0 <= value <= 1))


def row_problems(row: Any, index: int) -> list[str]:
    """Shape problems of one host row; ROW_PROBLEMS drop it, the others
    drop only the named field."""
    if not isinstance(row, Mapping):
        return ["not_object"]
    if index >= MAX_ROWS:
        return ["over_limit"]
    problems = []
    kind = _text(row.get("kind"))
    if kind not in KINDS:
        problems.append("kind")
    if not _text(row.get("subject")):
        problems.append("subject")
    if kind == "changed":
        problems += [field for field in ("new_view", "change_back")
                     if not _text(row.get(field))]
    if kind == "held" and not _text(row.get("held_because")):
        problems.append("held_because")
    if "prior_card_id" in row and row["prior_card_id"] is not None and (
            not isinstance(row["prior_card_id"], str)):
        problems.append("prior_card_id")
    ids = row.get("evidence_ids")
    if "evidence_ids" in row and (
            not isinstance(ids, list) or len(ids) > MAX_EVIDENCE):
        problems.append("evidence_ids")
    problems += [field for field in PROBABILITY_FIELDS
                 if not _probability_ok(row.get(field))]
    return problems


def belief_update_errors(
    data: Mapping[str, Any], records: Sequence[Any] | None,
) -> list[str]:
    """QUALITY codes for a post-cutover cycle's belief_updates
    (validate_input calls this; never INTEGRITY)."""
    if records is None or FIELD not in data or not belief_updates_apply(data):
        return []
    rows = data.get(FIELD)
    if not isinstance(rows, list):
        return [NOT_LIST_CODE]
    try:
        return _row_errors(data, rows, records)
    except Exception:  # noqa: BLE001 - best-effort rows never sink admission
        return []


def _row_errors(
    data: Mapping[str, Any], rows: list[Any], records: Sequence[Any],
) -> list[str]:
    errors: list[str] = []
    known: _Known | None = None
    own = own_refs(data)
    for index, row in enumerate(rows):
        problems = row_problems(row, index)
        errors += [f"{INVALID_CODE}:{index}:{p}" for p in problems]
        if ROW_PROBLEMS.intersection(problems):
            continue
        if known is None:
            known = _known(data, records)
        prior = row.get("prior_card_id")
        if isinstance(prior, str) and prior and known.prior(
                _id_text(prior)) is None:
            errors.append(f"{PRIOR_UNKNOWN_CODE}:{index}:{_id_text(prior)}")
        if "evidence_ids" in problems:
            continue
        for ref_index, ref in enumerate(_list(row.get("evidence_ids"))):
            text = _id_text(ref)
            if not text or (text not in own and text not in known.refs):
                errors.append(
                    f"{EVIDENCE_UNKNOWN_CODE}:{index}:{ref_index}:{text}")
    return errors


def quarantine(
    data: dict[str, Any], parts: list[str],
    drop: Callable[[Any, int | None], bool],
) -> str | None:
    """Admission's handler for every ``belief_update*`` code. Re-checks the
    gate and that the row still holds what the code names, so replaying a
    code against cleaned data drops nothing."""
    if not belief_updates_apply(data):
        return None
    code = parts[0]
    rows = data.get(FIELD)
    if code == NOT_LIST_CODE:
        if FIELD in data and not isinstance(rows, list):
            del data[FIELD]
            return FIELD
        return None
    if not isinstance(rows, list) or len(parts) < 3:
        return None
    try:
        index = int(parts[1])
    except ValueError:
        return None
    if not 0 <= index < len(rows):
        return None
    row = rows[index]
    if code == INVALID_CODE:
        problem = parts[2]
        if problem not in row_problems(row, index):
            return None
        if problem in ROW_PROBLEMS:
            return f"{FIELD}[{index}]" if drop(rows, index) else None
        if problem == "evidence_ids" and isinstance(
                row.get("evidence_ids"), list):
            del row["evidence_ids"][MAX_EVIDENCE:]
        elif problem == "prior_card_id":
            row["prior_card_id"] = None
        else:
            del row[problem]
        return f"{FIELD}[{index}].{problem}"
    if not isinstance(row, Mapping):
        return None
    ident = ":".join(parts[3:] if code == EVIDENCE_UNKNOWN_CODE
                     else parts[2:])
    if code == PRIOR_UNKNOWN_CODE:
        if _id_text(row.get("prior_card_id")) != ident or not ident:
            return None
        row["prior_card_id"] = None
        return f"{FIELD}[{index}].prior_card_id"
    if code == EVIDENCE_UNKNOWN_CODE:
        ids = row.get("evidence_ids")
        try:
            ref_index = int(parts[2])
        except ValueError:
            return None
        if (not isinstance(ids, list) or not 0 <= ref_index < len(ids)
                or _id_text(ids[ref_index]) != ident):
            return None
        if drop(ids, ref_index):
            return f"{FIELD}[{index}].evidence_ids[{ref_index}]"
    return None


# ------------------------------------------------------------ persistence

def _record_payload(
    row: Mapping[str, Any], index: int, *, cycle_id: str, as_of: Any,
    status: str | None, known: _Known, own: set[str],
) -> tuple[dict[str, Any], list[str]]:
    prior_id = _id_text(row.get("prior_card_id")) or None
    prior = known.prior(prior_id) if prior_id else None
    evidence = []
    for ref in _list(row.get("evidence_ids"))[:MAX_EVIDENCE]:
        text = _id_text(ref)
        if text and (text in own or text in known.refs) and (
                text not in evidence):
            evidence.append(text)
    kind = _text(row.get("kind"))
    payload = {
        "schema_version": SCHEMA_VERSION,
        "cycle_id": cycle_id,
        "as_of": as_of,
        "index": index,
        "kind": kind,
        "subject": _clip(row.get("subject"), 80),
        "decision_status": status,
        "prior_card_id": prior_id if prior else None,
        "prior": ({key: value for key, value in prior.items()
                   if key != "record_id"} if prior else None),
        "new_view": _clip(row.get("new_view"), TEXT_CHARS)
        if kind == "changed" else None,
        "evidence_ids": evidence,
        "change_back": _clip(row.get("change_back"), TEXT_CHARS)
        if kind == "changed" else None,
        "held_because": _clip(row.get("held_because"), TEXT_CHARS)
        if kind == "held" else None,
        **{field: row.get(field) if _probability_ok(row.get(field)) else None
           for field in PROBABILITY_FIELDS},
    }
    causes = [f"cycle-receipt:{cycle_id}"]
    if prior and prior.get("record_id") and prior["record_id"] not in causes:
        causes.append(prior["record_id"])
    return payload, causes


def persist_belief_updates(
    data: Mapping[str, Any], journal: Any, receipt: Mapping[str, Any],
) -> int:
    """Append one record per admitted row of a post-cutover cycle. Existing
    records are skipped, never compared."""
    if not belief_updates_apply(data):
        return 0
    rows = data.get(FIELD)
    if not isinstance(rows, list) or not rows:
        return 0
    cycle_id = _text(receipt.get("cycle_id")) or _text(data.get("cycle_id"))
    if not cycle_id:
        return 0
    records = journal.read()
    existing = {_text(record.get("record_id")) for record in records
                if isinstance(record, Mapping)}
    known = _Known(records, _aware(effective_as_of(data)), cycle_id)
    own = own_refs(data)
    status = _text(receipt.get("decision_status")).lower() or None
    added = 0
    for index, row in enumerate(rows):
        if ROW_PROBLEMS.intersection(row_problems(row, index)):
            continue
        record_id = f"{RECORD_PREFIX}:{cycle_id}:{index}"
        if record_id in existing:
            continue
        payload, causes = _record_payload(
            row, index, cycle_id=cycle_id, as_of=effective_as_of(data),
            status=status, known=known, own=own)
        journal.append_idempotent(
            record_id=record_id, record_type=RECORD_TYPE,
            agent="sovereign-host", caused_by=causes, payload=payload)
        added += 1
    return added


# -------------------------------------------------------------- read side

class _Journal:
    """The accepted decisions and idea events, bucketed once."""

    def __init__(self, records: Sequence[Any]):
        self.receipts: dict[str, Mapping[str, Any]] = {}
        self.receipt_order: dict[str, int] = {}
        self.stages: dict[tuple[str, str], Mapping[str, Any]] = {}
        self.events: list[Mapping[str, Any]] = []
        self.host_rows: list[Mapping[str, Any]] = []
        self.created: dict[str, set[str]] = {}
        self.forecasts: dict[str, set[str]] = {}
        self.universe: set[str] = set()
        for position, record in enumerate(records):
            if not isinstance(record, Mapping):
                continue
            kind = record.get("record_type")
            payload = _payload(record)
            if kind == "cycle_receipt":
                cycle_id = _text(payload.get("cycle_id"))
                if cycle_id and payload.get("mode") in NATURAL_MODES:
                    self.receipts[cycle_id] = payload
                    self.receipt_order[cycle_id] = position
            elif kind == "cycle_stage":
                stage_id = _text(payload.get("stage_id"))
                cycle_id = _text(payload.get("cycle_id"))
                output = _map(payload.get("output"))
                self.stages[(cycle_id, stage_id)] = output
                self._learn(_map(output.get("instruction")).get("symbol"))
                for row in _list(_map(output.get(
                        "research_agenda")).get("candidates")):
                    self._learn(_map(row).get("instrument"))
                for row in _list(_map(output.get("snapshot")).get(
                        "positions")):
                    self._learn(_map(row).get("symbol"))
            elif kind == "opportunity_event":
                self.events.append(record)
                self._learn(_map(payload.get("identity")).get("instrument"))
            elif kind == "order_instruction_event":
                name = self._learn(_map(payload.get("instruction")).get(
                    "symbol"))
                if name and payload.get("operation") in (
                        "create", "recovered_create"):
                    self.created.setdefault(_record_cycle(record), set()).add(
                        name)
            elif kind == "forecast_registered":
                name = self._learn(_map(_map(payload.get("metric")).get(
                    "source")).get("instrument_ref"))
                if name:
                    self.forecasts.setdefault(_record_cycle(record),
                                              set()).add(name)
            elif kind == "book_hints":
                for row in _list(payload.get("premium_hints")) + _list(
                        payload.get("risk_flags")):
                    self._learn(_map(row).get("underlying"))
            elif kind == RECORD_TYPE:
                self.host_rows.append(record)

    def _learn(self, value: Any) -> str | None:
        name = symbol(value)
        if name:
            self.universe.add(name)
        return name

    def started(self, cycle_id: str) -> datetime | None:
        receipt = self.receipts.get(cycle_id, {})
        return (cycle_start(cycle_id) or _aware(receipt.get("started_at"))
                or _aware(receipt.get("completed_at")))

    def structured_names(self, cycle_id: str) -> set[str]:
        names: set[str] = set()
        decision = self.stages.get((cycle_id, "decision"), {})
        name = symbol(_map(decision.get("instruction")).get("symbol"))
        if name:
            names.add(name)
        director = self.stages.get((cycle_id, "research_director"), {})
        for row in _list(_map(director.get("research_agenda")).get(
                "candidates")):
            row = _map(row)
            name = symbol(row.get("instrument"))
            if row.get("selected") is True and name:
                names.add(name)
        names |= self.created.get(cycle_id, set())
        names |= self.forecasts.get(cycle_id, set())
        return names

    def slug_names(self, cycle_id: str) -> set[str]:
        """The run's own label: ``cycle-<stamp>-qkvqpremium1`` is QKVQ
        (3+ character tickers the journal knows)."""
        slug = _SLUG.sub("", cycle_id).lower()
        return {name for name in self.universe if len(name) >= 3
                and slug.startswith(name.lower().replace(" ", ""))}

    def question_names(self, cycle_id: str) -> set[str]:
        """Known tickers a focused run's question names (a rationale names
        every ticker it compares, so it is not read)."""
        question = _map(self.receipts.get(cycle_id, {}).get(
            "host_work")).get("question")
        return {name for name in self.universe if _mentions(question, name)}

    def names(self, cycle_id: str) -> set[str]:
        return ((self.structured_names(cycle_id) | self.slug_names(cycle_id))
                or self.question_names(cycle_id))


def _norm(value: Any) -> str:
    return " ".join(_text(value).casefold().split())


def _explains(row: Mapping[str, Any], change: Mapping[str, Any]) -> bool:
    payload = _payload(row)
    if payload.get("kind") != "changed":
        return False
    subject = _text(payload.get("subject"))
    prior = _map(payload.get("prior"))
    name = _text(change.get("subject"))
    if subject and (_norm(subject) == _norm(name)
                    or symbol(subject) == name or _mentions(subject, name)
                    or (change.get("opportunity_id")
                        and _norm(subject) == _norm(
                            change["opportunity_id"]))):
        return True
    links = {change.get("prior_cycle_id"), change.get("prior_card_id"),
             change.get("prior_event_id")} - {None, ""}
    return bool(links.intersection({
        prior.get("cycle_id"), prior.get("card_id"),
        payload.get("prior_card_id")}))


def _within(first: Any, second: Any, days: int = WINDOW_DAYS) -> bool:
    start, end = _aware(first), _aware(second)
    return (start is not None and end is not None
            and timedelta(0) <= end - start <= timedelta(days=days))


def derive_changes(
    records: Sequence[Any],
    *,
    names_by_cycle: Mapping[str, Iterable[str]] | None = None,
) -> list[dict[str, Any]]:
    """Every belief change the journal shows, oldest first, each with the
    host rows that explain it and the change it reverses (if any).
    ``names_by_cycle`` adds decision subjects a caller knows from elsewhere
    (the brain report reads the accepted input files)."""
    journal = _Journal(records)
    try:
        from .decision_cards import decision_cards_by_cycle

        _cards, card_of = decision_cards_by_cycle(records)
    except Exception:  # noqa: BLE001 - card identity is an annotation only
        card_of = {}
    changes: list[dict[str, Any]] = []

    cycles = sorted(
        journal.receipts,
        key=lambda cid: (journal.started(cid) or datetime.max.replace(
            tzinfo=timezone.utc), journal.receipt_order[cid]))
    last: dict[str, tuple[str, str]] = {}
    for cycle_id in cycles:
        status = _text(journal.receipts[cycle_id].get(
            "decision_status")).lower()
        if status in NO_VIEW_STATUSES:
            continue
        names = journal.names(cycle_id)
        names |= {name for name in (symbol(value) for value in (
            names_by_cycle or {}).get(cycle_id, ())) if name}
        for name in sorted(names):
            previous = last.get(name)
            last[name] = (cycle_id, status)
            if previous is None or previous[1] == status:
                continue
            changes.append({
                "id": f"derived:{cycle_id}:{name}",
                "kind": "decision",
                "subject": name,
                "cycle_id": cycle_id,
                "status": status,
                "card_id": card_of.get(cycle_id),
                "prior_cycle_id": previous[0],
                "prior_status": previous[1],
                "prior_card_id": card_of.get(previous[0]),
                "at": _iso(journal.started(cycle_id)),
            })

    latest_event: dict[str, Mapping[str, Any]] = {}
    for record in journal.events:
        payload = _payload(record)
        opportunity_id = _text(payload.get("opportunity_id"))
        before = _text(payload.get("from_state")).lower()
        after = _text(payload.get("to_state")).lower()
        previous = latest_event.get(opportunity_id)
        if opportunity_id:
            latest_event[opportunity_id] = record
        if before not in IDEA_VIEW_STATES or not after or before == after:
            continue
        cycle_id = _record_cycle(record)
        name = symbol(_map(payload.get("identity")).get("instrument"))
        at = journal.started(cycle_id) or _aware(record.get("created_at"))
        changes.append({
            "id": _text(record.get("record_id")),
            "kind": "idea",
            "subject": name or opportunity_id,
            "opportunity_id": opportunity_id or None,
            "cycle_id": cycle_id or None,
            "status": after,
            "card_id": card_of.get(cycle_id),
            "prior_cycle_id": (_record_cycle(previous) or None)
            if previous else None,
            "prior_status": before,
            "prior_card_id": None,
            "prior_event_id": (_text(previous.get("record_id")) or None)
            if previous else None,
            "at": _iso(at),
        })

    rows_by_cycle: dict[str, list[Mapping[str, Any]]] = {}
    for row in journal.host_rows:
        rows_by_cycle.setdefault(_record_cycle(row), []).append(row)
    changes.sort(key=lambda row: (row["at"] or "", row["id"]))
    previous_change: dict[tuple[str, str], dict[str, Any]] = {}
    for change in changes:
        change["explained_by"] = [
            _text(row.get("record_id"))
            for row in rows_by_cycle.get(change["cycle_id"] or "", ())
            if _explains(row, change)]
        key = (change["kind"], change.get("opportunity_id")
               or change["subject"])
        before = previous_change.get(key)
        change["reversal_of"] = (
            before["id"] if before and before["status"]
            == change["prior_status"] and before["prior_status"]
            == change["status"] and _within(before["at"], change["at"])
            else None)
        previous_change[key] = change
    return changes


def host_rows(records: Sequence[Any]) -> list[dict[str, Any]]:
    """The persisted host rows, oldest first, with their cycle start."""
    rows = []
    for record in records:
        if isinstance(record, Mapping) and record.get(
                "record_type") == RECORD_TYPE:
            payload = _payload(record)
            cycle_id = _text(payload.get("cycle_id")) or _record_cycle(record)
            rows.append({
                "record_id": _text(record.get("record_id")),
                **{key: payload.get(key) for key in (
                    "kind", "subject", "decision_status", "prior_card_id",
                    "prior", "new_view", "evidence_ids", "change_back",
                    "held_because", "prior_probability", "new_probability")},
                "cycle_id": cycle_id,
                "at": _iso(cycle_start(cycle_id)
                           or _aware(record.get("created_at"))),
            })
    return sorted(rows, key=lambda row: (row["at"] or "", row["record_id"]))


def dropped_ids(records: Sequence[Any]) -> list[tuple[str, str]]:
    """(cycle_id, warning) for every prior or evidence id admission
    dropped, from the receipts' admission warnings."""
    out = []
    for record in records:
        if not isinstance(record, Mapping) or record.get(
                "record_type") != "cycle_receipt":
            continue
        payload = _payload(record)
        for code in _list(payload.get("admission_warnings")):
            if str(code).split(":", 1)[0] in DROPPED_ID_CODES:
                out.append((_text(payload.get("cycle_id")), str(code)))
    return out


def _in(at: Any, start: datetime, end: datetime) -> bool:
    moment = _aware(at)
    return moment is not None and start <= moment < end


def _change_line(change: Mapping[str, Any]) -> dict[str, Any]:
    line = {
        "subject": change.get("subject"),
        "change": f"{change.get('prior_status')} -> {change.get('status')}",
        "cycle_id": change.get("cycle_id"),
    }
    if change.get("kind") == "idea":
        line["prior_event_id"] = change.get("prior_event_id")
    else:
        line["prior_card_id"] = change.get("prior_card_id")
    return line


def summarise(
    records: Sequence[Any], *, now: datetime, days: int = WINDOW_DAYS,
    changes: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """FEEDBACK ``belief_updates``: the last ``days`` (cycle start in
    [now - days, now))."""
    end = now.astimezone(timezone.utc)
    start = end - timedelta(days=days)
    changes = [c for c in (derive_changes(records) if changes is None
                           else changes) if _in(c.get("at"), start, end)]
    rows = [r for r in host_rows(records) if _in(r["at"], start, end)]
    dropped = [code for cycle_id, code in dropped_ids(records)
               if _in(_iso(cycle_start(cycle_id)), start, end)]
    unexplained = [c for c in changes if not c.get("explained_by")]
    reversals = [c for c in changes if c.get("reversal_of")]
    # No wall-clock field: an unchanged journal must give unchanged
    # FEEDBACK bytes (the refresh pass rewrites only on substance).
    return {
        "window_days": days,
        "effective_at": BELIEF_UPDATES_EFFECTIVE_AT,
        "host_rows": {
            "changed": sum(1 for r in rows if r["kind"] == "changed"),
            "held": sum(1 for r in rows if r["kind"] == "held"),
            "prior_resolved": sum(1 for r in rows if r["prior"]),
            "with_evidence": sum(1 for r in rows if r["evidence_ids"]),
            "ids_dropped": len(dropped),
        },
        "derived_changes": len(changes),
        "explained": len(changes) - len(unexplained),
        "unexplained": len(unexplained),
        "reversals": len(reversals),
        "unexplained_recent": [
            _change_line(c) for c in unexplained[::-1][:MAX_LISTED]],
        "reversals_recent": [
            {**_change_line(c), "reversal_of": c["reversal_of"]}
            for c in reversals[::-1][:MAX_LISTED]],
        "what_this_means": (
            "Belief changes the Mac derived from the journal: a decision "
            "status that differs from the last accepted decision on the "
            "same subject (blocked runs skipped) or an idea moving between "
            "screened, researching, watch, actionable, rejected and "
            "invalidated. explained counts those a belief_updates row of "
            "the same run names; unexplained_recent lists the newest "
            "without one. A reversal undoes the subject's previous change. "
            "host_rows counts the persisted rows (prior_resolved: linked "
            "to a prior card or decision id; ids_dropped: prior or "
            "evidence ids admission could not find). Runs before "
            f"{BELIEF_UPDATES_EFFECTIVE_AT} wrote no rows. "
            f"{ROW_SHAPE}"),
    }
