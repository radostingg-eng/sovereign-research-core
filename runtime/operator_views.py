"""The operator's verdicts and dated views, per name (#416, DQ14).

Plan item 39 and gate DQ14 (PHASE_REDEFINITION_PROPOSAL, 2026-10-28): his
verdict reasons must reach the next thesis on that name, and a sale he
rejected must not come back without a newer thesis. This module is the one
reader of his words for both. Read only; it never writes.

Sources (files of the public repository):

* ``operator/instruction_answers.jsonl``: his answer and words about an IBKR
  instruction id (runtime/decision_cards.py ``parse_instruction_answers``).
* ``operator/dispositions.jsonl``: his disposition of a card; his words are
  the quoted parts of the note, else the whole note.
* ``OPERATOR_PREFERENCES.md``: the "dated views" bullets, each
  ``<SYM>, <YYYY-MM-DD>: <words>``.

Binding. An answer binds to the newest epoch of its instruction id that
IBKR created at or before the answer (IBKR reuses ids;
``decision_cards.staged_instructions``). A saved-instruction card's
disposition binds to the epoch its id names, a thesis recommendation
card's (``card:recommendation:<SYM>:<version id>``) to its name, any other
card's to the newest of its cycles' decisions that started at or before the
disposition. The
symbol is the epoch's or the decision's. The contract family (right, strike
and expiry of the one opening sell leg) comes from the decision instruction
that names the epoch's conid: an accepted run's decision stage in the
journal, else an archived candidate (``host_staging/accepted_sources``,
``rejected`` or pending) that started near the creation
(``instruction_chain`` creator window). A verdict that binds to no name
still belongs to every name its words name; one without a readable contract
joins no family.

Public words. ``public_words`` keeps the text when it passes the filter,
else the sentence and comma pieces that pass, with ``[...]`` for each run
left out, so what remains is verbatim. Panel packets use the analysts'
strict filter (ops/astra_analysts.is_view_text); thesis drafts and NEXT_RUN
the thesis record's (runtime/theses.private_text).
"""
from __future__ import annotations

from datetime import date, datetime, timezone
import json
from pathlib import Path
import re
from typing import Any, Callable, Iterable, Mapping, Sequence

from .theses import MAX_VIEWS, private_text, slug, symbol
from .timestamps import parse_iso_timestamp

ANSWERS_PATH = Path("operator") / "instruction_answers.jsonl"
DISPOSITIONS_PATH = Path("operator") / "dispositions.jsonl"
PREFERENCES_PATH = Path("OPERATOR_PREFERENCES.md")
STAGING_DIR = Path("host_staging")
ANSWERS, DISPOSITIONS, PREFERENCES = (
    "instruction_answers", "dispositions", "preferences")
REJECTED = "rejected"
OMITTED = "[...]"
LINE_WORDS = 90
SAVED_CARD_PREFIX = "card:saved-instruction:"
CYCLE_CARD_PREFIX = "card:cycle:"
# ops/operator_digest.py RECOMMENDATION_CARD: his reaction to a name's
# thesis recommendation, card:recommendation:<SYM>:<version id>.
RECOMMENDATION_CARD_PREFIX = "card:recommendation:"
# philosophy-mechanic: which earlier sale a new one repeats. "Similar" is a
# matching window for a warning, never a level a sale is judged by: a strike
# within this fraction of the rejected one, an expiry within this fraction
# of the new sale's tenor (at least the floor in days).
STRIKE_SIMILAR = 0.10
EXPIRY_SIMILAR = 0.25
EXPIRY_SIMILAR_MIN_DAYS = 7
CALL, PUT = "CALL", "PUT"

_PIECE_END = re.compile(r"(?<=[,;.!?])\s+")
_QUOTED = re.compile(r"\"([^\"]+)\"|\u201c([^\u201d]+)\u201d")
_DATED_VIEW = re.compile(
    r"(?<![A-Za-z0-9])([A-Z][A-Z0-9.]{0,9}),\s+(\d{4}-\d{2}-\d{2}):\s*")
_BLOCK_START = re.compile(r"^\s*(?:[-*#]|\d+\.)")
_MONTH_NAMES = {
    name: index
    for index, names in enumerate((
        ("jan", "january"), ("feb", "february"), ("mar", "march"),
        ("apr", "april"), ("may",), ("jun", "june"), ("jul", "july"),
        ("aug", "august"), ("sep", "sept", "september"),
        ("oct", "october"), ("nov", "november"), ("dec", "december"),
    ), start=1)
    for name in names
}
_MONTH_DAY_YEAR = re.compile(
    r"\b(" + "|".join(sorted(_MONTH_NAMES, key=len, reverse=True))
    + r")\.?\s+(\d{1,2}),?\s+(\d{4})\b", re.IGNORECASE)

Allowed = Callable[[str], bool]


def _text(value: Any) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _aware(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed: datetime | None = value
    else:
        parsed = parse_iso_timestamp(value) if isinstance(value, str) else None
    if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _day(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def record_public(text: str) -> bool:
    """The thesis record's filter: no book detail."""
    return not private_text(text)


def public_words(text: Any, allowed: Allowed = record_public) -> str:
    """``text`` when it passes ``allowed``; else its pieces that pass, in
    order, with ``[...]`` for each run left out; "" when none passes."""
    words = _text(text)
    if not words:
        return ""
    if allowed(words):
        return words
    kept: list[str] = []
    for piece in _PIECE_END.split(words):
        if piece and allowed(piece):
            kept.append(piece)
        elif not kept or kept[-1] != OMITTED:
            kept.append(OMITTED)
    result = " ".join(kept)
    if not any(piece != OMITTED for piece in kept) or not allowed(result):
        return ""
    return result


def names(words: Any, name: str) -> bool:
    """True when ``words`` name the ticker as a word (any case from three
    characters, so "hood" names QKVQ)."""
    key = slug(name).upper()
    pattern = re.compile(
        r"(?<![A-Za-z0-9])" + re.escape(key) + r"(?![A-Za-z0-9])",
        re.IGNORECASE if len(key) >= 3 else 0)
    return bool(pattern.search(str(words or "")))


def _verdict(source: str, verdict: str | None, at: datetime, words: str, *,
             name: str | None = None, contract: Mapping[str, Any] | None = None,
             instruction_id: str | None = None, card_id: str | None = None,
             line: int = 0) -> dict[str, Any]:
    return {
        "source": source, "verdict": verdict, "at": at,
        "date": at.date().isoformat(), "words": words, "symbol": name,
        "contract": dict(contract) if contract else None,
        "instruction_id": instruction_id, "card_id": card_id, "line": line,
    }


# ------------------------------------------------------------- preferences

def _blocks(text: str) -> list[str]:
    """Markdown list items and paragraphs, continuation lines joined."""
    blocks: list[str] = []
    current: list[str] = []
    for line in text.splitlines():
        if not line.strip() or _BLOCK_START.match(line):
            if current:
                blocks.append(" ".join(current))
            current = [line.strip()] if line.strip() else []
        else:
            current.append(line.strip())
    if current:
        blocks.append(" ".join(current))
    return blocks


def preference_views(text: str) -> list[dict[str, Any]]:
    """The dated views of OPERATOR_PREFERENCES.md: in a bullet that says
    "dated views", each ``<SYM>, <YYYY-MM-DD>: <words>``."""
    rows: list[dict[str, Any]] = []
    for block in _blocks(text):
        at = block.lower().find("dated view")
        colon = block.find(":", at) if at >= 0 else -1
        if colon < 0:
            continue
        body = block[colon + 1:]
        found = list(_DATED_VIEW.finditer(body))
        for index, match in enumerate(found):
            end = found[index + 1].start() if index + 1 < len(found) else len(body)
            words = body[match.end():end].strip().rstrip(";").strip()
            name, day = symbol(match.group(1)), _day(match.group(2))
            if name and day and words:
                rows.append(_verdict(
                    PREFERENCES, None,
                    datetime(day.year, day.month, day.day, tzinfo=timezone.utc),
                    words, name=name))
    return rows


# ---------------------------------------------------------------- contracts

def _month_name_expiry(description: str) -> date | None:
    found = set()
    for month, day, year in _MONTH_DAY_YEAR.findall(description):
        try:
            found.add(date(int(year), _MONTH_NAMES[month.casefold()], int(day)))
        except ValueError:
            continue
    return next(iter(found)) if len(found) == 1 else None


def contract_family(instruction: Any) -> dict[str, Any] | None:
    """``{symbol, right, strike, expiry}`` of an instruction's one opening
    sell leg, or None when the symbol, right or strike is not readable (the
    expiry may be None)."""
    from .decision_rules import instruction_legs
    from .thesis_required_sale import sale_symbol

    if not isinstance(instruction, Mapping):
        return None
    name = sale_symbol(instruction)
    legs = [leg for leg in instruction_legs(instruction)
            if leg["side"] == "SELL" and leg["role"] != "close"
            and leg["option"] is not False]
    if name is None or len(legs) != 1:
        return None
    leg = legs[0]
    if leg["right"] not in (CALL, PUT) or leg["strike"] is None:
        return None
    expiry = leg["expiry"]
    if expiry is None and not leg["expiry_ambiguous"] and not isinstance(
            instruction.get("legs"), list):
        expiry = _month_name_expiry(_text(instruction.get("contract_description")))
    return {"symbol": name, "right": leg["right"], "strike": float(leg["strike"]),
            "expiry": expiry.isoformat() if expiry else None}


def same_family(rejected: Mapping[str, Any], new: Mapping[str, Any], *,
                as_of: datetime) -> bool:
    """True when ``new`` repeats the rejected contract family: same name and
    right, a similar or lower call strike (similar or higher put strike),
    and the same or a similar expiry (an unknown expiry cannot tell them
    apart)."""
    if (rejected.get("symbol") != new.get("symbol")
            or rejected.get("right") != new.get("right")):
        return False
    old, strike = float(rejected["strike"]), float(new["strike"])
    margin = STRIKE_SIMILAR * old
    if new["right"] == CALL and strike > old + margin:
        return False
    if new["right"] == PUT and strike < old - margin:
        return False
    old_expiry, new_expiry = _day(rejected.get("expiry")), _day(new.get("expiry"))
    if old_expiry is None or new_expiry is None:
        return True
    tenor = max(0, (new_expiry - as_of.date()).days)
    window = max(EXPIRY_SIMILAR_MIN_DAYS, EXPIRY_SIMILAR * tenor)
    return abs((new_expiry - old_expiry).days) <= window


def family_words(contract: Mapping[str, Any] | None) -> str:
    """``"100 call 2029-01-19"``, or "" without a contract."""
    if not contract:
        return ""
    words = f"{float(contract['strike']):g} {str(contract['right']).lower()}"
    return f"{words} {contract['expiry']}" if contract.get("expiry") else words


# ------------------------------------------------------------------ binding

def _conid(value: Any) -> str | None:
    from .instruction_chain import contract_identity

    identity = contract_identity(value)
    return identity if identity and not identity.startswith("0;;;") else None


def _instruction_conid(instruction: Mapping[str, Any]) -> str | None:
    for field in ("contract_id_ex", "contract_id", "conid"):
        found = _conid(instruction.get(field))
        if found:
            return found
    return None


def _decision_instructions(
    records: Sequence[Mapping[str, Any]],
) -> dict[str, Mapping[str, Any]]:
    """Each accepted cycle's decision instruction (its decision stage)."""
    found: dict[str, Mapping[str, Any]] = {}
    for record in records:
        payload = _map(record.get("payload"))
        if (record.get("record_type") == "cycle_stage"
                and _text(payload.get("stage_id")) == "decision"):
            instruction = _map(payload.get("output")).get("instruction")
            cycle_id = _text(payload.get("cycle_id"))
            if cycle_id and isinstance(instruction, Mapping):
                found[cycle_id] = instruction
    return found


class _Binder:
    """Binds answers and dispositions to a name and a contract family."""

    def __init__(self, records: Sequence[Any], staging_dir: Path | None) -> None:
        from .decision_cards import staged_instructions

        self.records = [row for row in records if isinstance(row, Mapping)]
        self.staging_dir = staging_dir
        self.epochs = staged_instructions(self.records)
        self.decisions = _decision_instructions(self.records)
        self._card_cycles: dict[str, list[str]] | None = None
        self._archived: dict[Path, Mapping[str, Any] | None] = {}

    def _epoch_symbol(self, epoch: Mapping[str, Any]) -> str | None:
        refs = _map(_map(epoch.get("terms")).get("instrument_refs"))
        return next((name for value in refs.get("symbols") or ()
                     if (name := symbol(str(value).upper()))), None)

    def _epoch_conids(self, epoch: Mapping[str, Any]) -> set[str]:
        refs = _map(_map(epoch.get("terms")).get("instrument_refs"))
        return {conid for value in refs.get("conids") or ()
                if (conid := _conid(value))}

    def _archive_instructions(
        self, created: datetime,
    ) -> Iterable[Mapping[str, Any]]:
        from .instruction_chain import (
            CREATOR_WINDOW_AFTER, CREATOR_WINDOW_BEFORE, cycle_start,
        )

        root = self.staging_dir
        if root is None or not root.is_dir():
            return
        folders = [root / "accepted_sources", root / "rejected", root]
        for folder in folders:
            if not folder.is_dir():
                continue
            for path in sorted(folder.glob("*.json")):
                start = cycle_start(path.name)
                if start is None or not (
                        created - CREATOR_WINDOW_BEFORE <= start
                        <= created + CREATOR_WINDOW_AFTER):
                    continue
                if path not in self._archived:
                    try:
                        data = json.loads(path.read_text(encoding="utf-8"))
                    except (OSError, UnicodeDecodeError, ValueError):
                        data = None
                    decision = _map(_map(data).get("decision"))
                    instruction = decision.get("instruction")
                    self._archived[path] = (
                        instruction if isinstance(instruction, Mapping) else None)
                if self._archived[path] is not None:
                    yield self._archived[path]

    def _epoch_family(self, epoch: Mapping[str, Any] | None) -> dict[str, Any] | None:
        if epoch is None:
            return None
        conids = self._epoch_conids(epoch)
        if not conids:
            return None
        created = epoch["creation_time"]
        candidates = [*self.decisions.values(), *self._archive_instructions(created)]
        for instruction in candidates:
            if _instruction_conid(instruction) in conids:
                family = contract_family(instruction)
                if family is not None:
                    return family
        return None

    def _newest_epoch(self, instruction_id: str, at: datetime,
                      name: str | None = None) -> Mapping[str, Any] | None:
        found = [epoch for epoch in self.epochs
                 if epoch["instruction_id"] == instruction_id
                 and epoch["creation_time"] <= at
                 and (name is None or self._epoch_symbol(epoch) == name)]
        return max(found, key=lambda epoch: epoch["creation_time"], default=None)

    def answer(self, row: Mapping[str, Any]) -> dict[str, Any] | None:
        at = _aware(row.get("at"))
        instruction_id = _text(row.get("instruction_id"))
        if at is None or not instruction_id:
            return None
        epoch = self._newest_epoch(instruction_id, at)
        family = self._epoch_family(epoch)
        name = (family or {}).get("symbol") or (
            self._epoch_symbol(epoch) if epoch else None)
        return _verdict(ANSWERS, _text(row.get("answer")), at,
                        _text(row.get("words")), name=name, contract=family,
                        instruction_id=instruction_id,
                        line=int(row.get("line_number") or 0))

    def _cycles_of(self, card_id: str) -> list[str]:
        if card_id.startswith(CYCLE_CARD_PREFIX):
            return [card_id[len(CYCLE_CARD_PREFIX):]]
        if self._card_cycles is None:
            from .decision_cards import decision_cards_by_cycle

            _cards, of_cycle = decision_cards_by_cycle(self.records)
            self._card_cycles = {}
            for cycle_id, owner in of_cycle.items():
                self._card_cycles.setdefault(owner, []).append(cycle_id)
        return self._card_cycles.get(card_id, [])

    def disposition(self, row: Mapping[str, Any]) -> dict[str, Any] | None:
        from .instruction_chain import cycle_start
        from .thesis_required_sale import sale_symbol

        at = _aware(row.get("at"))
        card_id = _text(row.get("card_id"))
        if at is None or not card_id:
            return None
        note = _text(row.get("note"))
        quoted = [first or second for first, second in _QUOTED.findall(note)]
        words = " ".join(_text(part) for part in quoted) if quoted else note
        name, family, instruction_id = None, None, None
        if card_id.startswith(SAVED_CARD_PREFIX):
            ticker, _sep, created = card_id[len(SAVED_CARD_PREFIX):].partition(":")
            name, moment = symbol(ticker), _aware(created)
            epoch = next((epoch for epoch in self.epochs
                          if epoch["creation_time"] == moment
                          and self._epoch_symbol(epoch) == name), None)
            if epoch is not None:
                instruction_id = epoch["instruction_id"]
                family = self._epoch_family(epoch)
        elif card_id.startswith(RECOMMENDATION_CARD_PREFIX):
            name = symbol(card_id[len(RECOMMENDATION_CARD_PREFIX):]
                          .partition(":")[0])
        else:
            for cycle_id in reversed(self._cycles_of(card_id)):
                start = cycle_start(cycle_id)
                instruction = self.decisions.get(cycle_id)
                if instruction is None or (start is not None and start > at):
                    continue
                family = contract_family(instruction)
                name = (family or {}).get("symbol") or sale_symbol(instruction)
                if name:
                    break
        return _verdict(DISPOSITIONS, _text(row.get("disposition")), at, words,
                        name=name, contract=family,
                        instruction_id=instruction_id, card_id=card_id,
                        line=int(row.get("line_number") or 0))


def journal_records(profile_root: Path | str) -> list[dict[str, Any]]:
    """Every readable journal record under ``audit/`` (a bad line is
    skipped, never raised)."""
    records: list[dict[str, Any]] = []
    for path in sorted((Path(profile_root) / "audit").glob("*.jsonl")):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        for line in lines:
            try:
                record = json.loads(line) if line.strip() else None
            except ValueError:
                continue
            if isinstance(record, dict):
                records.append(record)
    return records


def load_verdicts(
    profile_root: Path | str,
    records: Sequence[Any] | None = None,
    *,
    staging_dir: Path | str | None = None,
    until: datetime | None = None,
) -> list[dict[str, Any]]:
    """Every verdict and dated view (module docstring), oldest first;
    ``until`` keeps those at or before it. ``records`` default to the
    profile's journal, ``staging_dir`` to its ``host_staging``."""
    from .decision_cards import load_dispositions, load_instruction_answers

    root = Path(profile_root)
    answers, _ = load_instruction_answers(root / ANSWERS_PATH)
    dispositions, _ = load_dispositions(root / DISPOSITIONS_PATH)
    try:
        preferences = (root / PREFERENCES_PATH).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        preferences = ""
    rows = preference_views(preferences)
    if answers or dispositions:
        binder = _Binder(
            journal_records(root) if records is None else records,
            Path(staging_dir) if staging_dir is not None else root / STAGING_DIR)
        rows.extend(row for row in map(binder.answer, answers) if row)
        rows.extend(row for row in map(binder.disposition, dispositions) if row)
    if until is not None:
        rows = [row for row in rows if row["at"] <= until]
    return sorted(rows, key=lambda row: row["at"])


def applies(row: Mapping[str, Any], name: str) -> bool:
    """A verdict bound to ``name``, or one bound to no name whose words name
    it; a dated view of ``name``."""
    if row.get("symbol"):
        return row["symbol"] == name
    return names(row.get("words"), name)


# ------------------------------------------------------------------ outputs

def views_for(
    name: str, rows: Sequence[Mapping[str, Any]], *,
    allowed: Allowed = record_public, limit: int = MAX_VIEWS,
) -> list[dict[str, str]]:
    """The name's dated views and verdict reasons, newest first, in public
    words (``{date, words}`` plus ``verdict`` for an answer or a
    disposition); the same words on the same day once."""
    views: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for row in sorted(rows, key=lambda row: row["at"], reverse=True):
        if not applies(row, name):
            continue
        words = public_words(row.get("words"), allowed)
        key = (row["date"], words)
        if not words or key in seen:
            continue
        seen.add(key)
        views.append({"date": row["date"], "words": words,
                      **({"verdict": row["verdict"]} if row.get("verdict") else {})})
    return views[:limit]


def operator_view_rows(views: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    """``views`` as the thesis record's ``operator_views`` rows, each with an
    empty ``how_treated`` the drafter must fill."""
    return [{"words": view["words"], "at": view["date"], "how_treated": ""}
            for view in views]


def covers(view: Mapping[str, Any], row: Any) -> bool:
    """True when a draft's operator_views ``row`` carries ``view``: the
    same day, every kept piece of its words verbatim, and a non-empty
    ``how_treated``."""
    row = _map(row)
    if _day(row.get("at")) != _day(view.get("date")) or not _text(
            row.get("how_treated")):
        return False
    text = _text(row.get("words"))
    pieces = [_text(piece) for piece in str(view.get("words") or "").split(OMITTED)]
    return any(pieces) and all(piece in text for piece in pieces if piece)


def untreated(
    required: Sequence[Mapping[str, Any]], rows: Any,
) -> list[Mapping[str, Any]]:
    """The required views no draft row carries with a treatment."""
    rows = rows if isinstance(rows, list) else []
    return [view for view in required
            if not any(covers(view, row) for row in rows)]


def latest_verdict_lines(
    rows: Sequence[Mapping[str, Any]], names_: Iterable[str],
) -> dict[str, str]:
    """Per name, its latest verdict (an answer or a disposition) in one
    short line: ``"<date> <verdict>[ <strike> <right> <expiry>]: <words>"``."""
    lines: dict[str, str] = {}
    verdicts = sorted((row for row in rows if row.get("verdict")),
                      key=lambda row: (row["at"], row.get("contract") is not None))
    for name in dict.fromkeys(names_):
        row = next((row for row in reversed(verdicts) if applies(row, name)), None)
        if row is None:
            continue
        family = family_words(row.get("contract"))
        line = f"{row['date']} {row['verdict']}" + (f" {family}" if family else "")
        words = public_words(row.get("words"))
        if len(words) > LINE_WORDS:
            words = words[:LINE_WORDS - 3].rstrip() + "..."
        lines[name] = f"{line}: {words}" if words else line
    return lines


def rejections(
    rows: Sequence[Mapping[str, Any]], name: str, *, until: datetime,
) -> list[Mapping[str, Any]]:
    """The name's rejected sales with a readable contract family, as of
    ``until``: the last line per instruction id (answers) or card
    (dispositions) given by then must say rejected, since a later line
    corrects an earlier one (operator/README.md)."""
    latest: dict[tuple[str, str], Mapping[str, Any]] = {}
    for row in rows:
        key = row.get("instruction_id") if row.get("source") == ANSWERS else (
            row.get("card_id"))
        if row.get("source") in (ANSWERS, DISPOSITIONS) and key and (
                row["at"] <= until):
            held = latest.get((row["source"], key))
            if held is None or row.get("line", 0) >= held.get("line", 0):
                latest[(row["source"], key)] = row
    return [row for row in latest.values()
            if row.get("verdict") == REJECTED and row.get("contract")
            and row.get("symbol") == name]


__all__ = [
    "EXPIRY_SIMILAR",
    "OMITTED",
    "STRIKE_SIMILAR",
    "applies",
    "contract_family",
    "covers",
    "family_words",
    "journal_records",
    "latest_verdict_lines",
    "load_verdicts",
    "names",
    "operator_view_rows",
    "preference_views",
    "public_words",
    "record_public",
    "rejections",
    "same_family",
    "untreated",
    "views_for",
]
