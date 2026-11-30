"""Sanitized IBKR book facts: spool hand-off and journal ingestion (#416).

docs/FLEX_DAILY.md, first slice. ``ops.flex_daily`` reads the operator's
daily Flex statement on the Mac and writes what happened to the book as
small JSON files under ``~/.local/state/sovereign-flex/spool/`` (0700/0600):

* ``book_event``: assignment, exercise, expiry_worthless or corporate_action
  on one canonical underlying symbol for one statement date;
* ``book_feed``: the outcome of one fetch, ``ok`` or ``unavailable`` with a
  word-only reason;
* ``book_hints`` (slice 2a): for one statement date, ``premium_hints`` and
  ``risk_flags``, each row a hint type word and a canonical underlying
  symbol, at most 5 rows per type (``ops.book_hints`` derives them
  privately), and the ``definition`` they were derived under
  (``current_hints_definition``; records from before it have none);
* ``fill_observation`` (slice 2b): what the Flex executions say about one
  staged instruction epoch (``ops.flex_fills`` matches them privately):
  ``instruction_id``, ``instruction_epoch`` (IBKR's creation_time, see
  ``instruction_epoch``), a diagnostic ``state``, ``statement_date`` and an
  opaque ``observation_id``. A fill candidate is never a fill: without
  submitted-order lineage nothing here changes an instruction's lifecycle.
* ``book_reconcile``: the outcome of comparing one Flex position snapshot
  with the fresh IBKR reads of the accepted cycles paired with it
  (``ops.book_reconcile``, docs/FLEX_DAILY.md "Reconciliation with fresh
  IBKR"): a status word for one statement date, nothing else.
* ``book_put_cash_coverage``: whether the cash and T-bills of one statement
  date cover the assignment cash of every short put
  (``ops.put_cash_coverage``, docs/FLEX_DAILY.md "Put cash coverage"): a
  status word for one statement date, nothing else.

Nothing else crosses: no account, Flex option symbol, strike, expiry,
quantity, count, price, execution id, conid or description. Every file is
validated again here, field by field, before it reaches the journal.

The executor stays the only journal writer. ``ingest_spool`` appends one
compact record per file with an idempotent record id (``book-event:<id>``,
``book-feed:<id>``, ``book-hints:<id>``, ``book-reconcile:<id>`` and
``book-put-cash-coverage:<id>`` with one id per statement date, hints
with one per statement date and definition, ``fill-observation:<id>``),
then moves the file to
``spool/acked/``. A crash between the append and the move replays as a
no-op append. Files that fail validation go to ``spool/rejected/``, as does
a second, different file for an id already recorded (a hints file for a
recorded statement date and definition, a reconciliation or put cash
coverage status for a recorded statement date, a re-derived observation
with other fields: the first one stands); nothing is
ever deleted or skipped by age. Without a spool directory (GitHub runner,
tests) it does nothing.

``book_feed_summary`` turns the journal records into the NEXT_RUN rows;
``fill_observation_states`` collapses the observations of each instruction
epoch for decision cards and NEXT_RUN; ``statement_is_current`` tells
NEXT_RUN whether a statement date is still the newest a daily fetch can
have stored.
"""
from __future__ import annotations

from .profile_paths import code_root, local_state_dir

import hashlib
import json
import os
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

from .timestamps import parse_iso_timestamp
from .us_trading_calendar import trading_days_after

SPOOL_SCHEMA = "sovereign.flex_spool.v1"
STATE_DIR_ENV = "SOVEREIGN_FLEX_STATE_DIR"
AGENT = "runtime-book-events"
SOURCE = "ibkr_flex"
EVENT_KIND = "book_event"
FEED_KIND = "book_feed"
HINTS_KIND = "book_hints"
FILL_KIND = "fill_observation"
RECONCILE_KIND = "book_reconcile"
COVERAGE_KIND = "book_put_cash_coverage"
KINDS = (EVENT_KIND, FEED_KIND, HINTS_KIND, FILL_KIND, RECONCILE_KIND,
         COVERAGE_KIND)
# Assignment and exercise events the broker statement settles (#416,
# 2026-10-30: the host spent four overnight runs trying to tie a QZJ stock
# purchase to a put from the trade feed, whose option rows carry no
# contract identity, while the Flex statement already named the event).
# Each stays settled in NEXT_RUN and on the name's opportunity ledger items
# for SETTLED_LOOKBACK_DAYS before the feed's statement date: name, event
# word and date only, never a contract, quantity, strike or price.
SETTLED_TYPES = ("assignment", "exercise")
SETTLED_LOOKBACK_DAYS = 30
SETTLED_PHRASE = "settled from the broker statement"
# Per statement date: every paired read agrees with the Flex snapshot; or
# agrees once Flex activity between the snapshot and the read is applied;
# or shows a difference that activity does not explain; or no accepted
# cycle read IBKR inside the date's pairing window.
RECONCILE_STATUSES = ("reconciled", "reconciled_with_lag",
                      "unexplained_differences", "no_pairable_cycle")
# Per statement date: the cash and T-bills the book identifies are at least
# the assignment cash of every short put (strike x multiplier x contracts in
# base currency), or below it, or the book cannot tell (no cash report for
# the snapshot date, a missing FX rate or strike).
COVERAGE_STATUSES = ("covered", "short", "unknown")
COVERAGE_UNKNOWN = "unknown"
# Spooled matcher states in lattice order: the observations of one
# instruction epoch collapse to the highest, so a later observation never
# lowers what an earlier one showed and a conflict (mismatch, ambiguous)
# outranks any candidate. no_match is the bottom and is never spooled.
FILL_STATES = ("partial_candidate", "fill_candidate", "mismatch", "ambiguous")
MAX_FILL_OBSERVATIONS = 10
# NEXT_RUN keeps an observation only while its evidence is at most this many
# US trading days older than the newest statement: the host follows it up
# with an account trades read, which cannot reach weeks back.
FILL_OBSERVATION_MAX_AGE_TRADING_DAYS = 5
EVENT_TYPES = ("assignment", "exercise", "expiry_worthless", "corporate_action")
FEED_STATUSES = ("ok", "unavailable")
# Hint type words, in NEXT_RUN order (docs/FLEX_DAILY.md, slice 2a).
PREMIUM_HINT_TYPES = ("assigned_stock_plan_due", "covered_call_capacity")
RISK_FLAG_TYPES = ("early_assignment_risk", "short_put_deep_itm",
                   "concentration", "short_put_over_cap")
MAX_HINTS_PER_TYPE = 5
# What the hint types mean as ops/book_hints.derive_book_hints computes
# them. Bump it whenever that meaning changes (a type added, a test
# changed), never for a refactor: hints of a statement date then get a new
# record id, and the Mac re-derives them (ops.book_hints
# respool_if_outdated). The params_version of ops/book_hints_params.json
# joins it (current_hints_definition).
HINTS_DEFINITION = "2026-10-28.early-assignment"
HINTS_PARAMS_PATH = code_root() / "ops" / "book_hints_params.json"
HINTS_CURRENT = "current"
HINTS_OUTDATED = "outdated"
REASONS = frozenset({
    "ibkr_lock", "statement_not_available", "statement_generating",
    "statement_not_updated", "throttled", "flex_error", "network_error",
    "parse_failure", "credentials_missing", "storage_failure", "no_feed_yet",
})
_EVENT_KEYS = frozenset({
    "event_id", "statement_date", "event_type", "underlying", "source"})
_FEED_KEYS = frozenset({
    "status_id", "status", "statement_date", "reason", "checked_at", "source"})
_HINTS_KEYS = frozenset({
    "hints_id", "statement_date", "premium_hints", "risk_flags", "source"})
_HINT_ROW_KEYS = frozenset({"type", "underlying"})
_DEFINITION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+_-]{0,79}$")
_FILL_KEYS = frozenset({
    "observation_id", "instruction_id", "instruction_epoch", "state",
    "statement_date", "source"})
_RECONCILE_KEYS = frozenset({
    "reconcile_id", "statement_date", "status", "source"})
_COVERAGE_KEYS = frozenset({
    "coverage_id", "statement_date", "status", "source"})
_ID_FIELD = {EVENT_KIND: "event_id", FEED_KIND: "status_id",
             HINTS_KIND: "hints_id", FILL_KIND: "observation_id",
             RECONCILE_KIND: "reconcile_id", COVERAGE_KIND: "coverage_id"}
_ID = re.compile(r"^[0-9a-f]{24}$")
# IBKR saved-instruction ids as the executor journals them ("101").
_INSTRUCTION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
_EPOCH = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CHECKED_AT = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_UNDERLYING = re.compile(r"^[A-Z0-9](?:[A-Z0-9.\- ]{0,10}[A-Z0-9])?$")
# Option-symbol fragments (241220P00150000) and long numbers never pass.
_NUMBERISH = re.compile(r"\d{5,}|\d+[CP]\d+")
# #932: host snapshots wrote QJZ.B while theses recorded QJZ B, so the held
# name never matched its thesis and every run refreshed it again.
_SHARE_CLASS = re.compile(r"^([A-Z]{1,5})[.\-/]([A-Z])$")


def default_state_dir() -> Path:
    configured = os.environ.get(STATE_DIR_ENV, "").strip()
    return Path(configured) if configured else local_state_dir(
        Path.home() / ".local/state/sovereign-flex")


def canonical_underlying(value: Any) -> str | None:
    """The plain underlying symbol (``XYZ``, ``QJZ B``; ``QJZ.B``, ``QJZ-B``
    and ``QJZ/B`` are ``QJZ B``), or None when the value could carry
    contract detail."""
    if not isinstance(value, str):
        return None
    text = " ".join(value.upper().split())
    if text.endswith(".OLD"):
        text = text[:-4]
    text = _SHARE_CLASS.sub(r"\1 \2", text)
    if (not _UNDERLYING.match(text) or _NUMBERISH.search(text)
            or len(text.split(" ")) > 2):
        return None
    return text


def _digest(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:24]


def event_id(statement_date: str, event_type: str, underlying: str) -> str:
    """Opaque and stable: only published, account-free fields go in."""
    return _digest("book-event", "v1", statement_date, event_type, underlying)


def status_id(status: str, statement_date: str | None, reason: str | None,
              checked_at: str) -> str:
    return _digest("book-feed", "v1", status, statement_date or "",
                   reason or "", checked_at)


def hints_id(statement_date: str, definition: str | None = None) -> str:
    """One id per statement date and definition: a replay is a no-op
    append, a new definition a new record. Without a definition, the v1 id
    of the records from before definitions."""
    if definition is None:
        return _digest("book-hints", "v1", statement_date)
    return _digest("book-hints", "v2", statement_date, definition)


def current_hints_definition(params_path: Path = HINTS_PARAMS_PATH) -> str:
    """HINTS_DEFINITION plus the params_version of the thresholds file."""
    try:
        version = json.loads(Path(params_path).read_text(
            encoding="utf-8"))["params_version"]
    except (OSError, ValueError, KeyError, TypeError):
        version = None
    if isinstance(version, str) and version:
        return f"{HINTS_DEFINITION}+{version}"
    return HINTS_DEFINITION


def reconcile_id(statement_date: str) -> str:
    """One id per statement date: the first status recorded stands."""
    return _digest("book-reconcile", "v1", statement_date)


def coverage_id(statement_date: str) -> str:
    """One id per statement date: the first status recorded stands."""
    return _digest("book-put-cash-coverage", "v1", statement_date)


def instruction_epoch(value: Any) -> str | None:
    """The published name of an instruction epoch: IBKR's creation_time of
    the saved instruction in UTC with microseconds
    (``2026-10-26T14:27:47.763000Z``). IBKR reuses instruction ids, so the
    id alone is no identity; decision_cards keys epochs by the same exact
    time. None for a missing or zone-less time."""
    parsed = value if isinstance(value, datetime) else parse_iso_timestamp(
        value)
    if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def safe_instruction_id(value: Any) -> str | None:
    """The instruction id when it is a plain id string, else None."""
    if isinstance(value, str) and _INSTRUCTION_ID.fullmatch(value):
        return value
    return None


def fill_payload(observation_id: str, instruction_id: str, epoch: str,
                 state: str, statement_date: str) -> dict[str, Any]:
    payload = {
        "observation_id": observation_id, "instruction_id": instruction_id,
        "instruction_epoch": epoch, "state": state,
        "statement_date": statement_date, "source": SOURCE,
    }
    validate_payload(FILL_KIND, payload)
    return payload


def _validate_fill(payload: Mapping[str, Any]) -> None:
    """Strings of a known shape only; the observation id is opaque (keyed
    on the Mac over private fields), so only its form is checked here."""
    if set(payload) != _FILL_KEYS:
        raise ValueError("fill_keys")
    ident, instruction, epoch, state, day = (
        payload["observation_id"], payload["instruction_id"],
        payload["instruction_epoch"], payload["state"],
        payload["statement_date"])
    if not isinstance(ident, str) or not _ID.fullmatch(ident):
        raise ValueError("fill_observation_id")
    if not isinstance(instruction, str) or safe_instruction_id(
            instruction) is None:
        raise ValueError("fill_instruction_id")
    if (not isinstance(epoch, str) or not _EPOCH.fullmatch(epoch)
            or instruction_epoch(epoch) != epoch):
        raise ValueError("fill_instruction_epoch")
    if not isinstance(state, str) or state not in FILL_STATES:
        raise ValueError("fill_state")
    if not isinstance(day, str) or not _DATE.fullmatch(day):
        raise ValueError("fill_statement_date")
    try:
        date.fromisoformat(day)
    except ValueError:
        raise ValueError("fill_statement_date") from None


def event_payload(statement_date: str, event_type: str,
                  underlying: str) -> dict[str, Any]:
    payload = {
        "event_id": event_id(statement_date, event_type, underlying),
        "statement_date": statement_date, "event_type": event_type,
        "underlying": underlying, "source": SOURCE,
    }
    validate_payload(EVENT_KIND, payload)
    return payload


def feed_payload(status: str, statement_date: str | None, reason: str | None,
                 checked_at: datetime) -> dict[str, Any]:
    stamp = checked_at.strftime("%Y-%m-%dT%H:%M:%SZ")
    payload = {
        "status_id": status_id(status, statement_date, reason, stamp),
        "status": status, "statement_date": statement_date,
        "reason": reason, "checked_at": stamp, "source": SOURCE,
    }
    validate_payload(FEED_KIND, payload)
    return payload


def hints_payload(statement_date: str,
                  premium_hints: Sequence[Mapping[str, str]],
                  risk_flags: Sequence[Mapping[str, str]],
                  definition: str | None = None) -> dict[str, Any]:
    def rows(source: Sequence[Mapping[str, str]]) -> list[dict[str, str]]:
        return [{"type": row["type"], "underlying": row["underlying"]}
                for row in source]

    payload = {
        "hints_id": hints_id(statement_date, definition),
        "statement_date": statement_date,
        "premium_hints": rows(premium_hints), "risk_flags": rows(risk_flags),
        "source": SOURCE,
    }
    if definition is not None:
        payload["definition"] = definition
    validate_payload(HINTS_KIND, payload)
    return payload


def _validate_hint_rows(rows: Any, types: tuple[str, ...], name: str) -> None:
    if not isinstance(rows, list):
        raise ValueError(f"{name}_list")
    seen = set()
    for row in rows:
        if not isinstance(row, Mapping) or set(row) != _HINT_ROW_KEYS:
            raise ValueError(f"{name}_keys")
        if row["type"] not in types:
            raise ValueError(f"{name}_type")
        if canonical_underlying(row["underlying"]) != row["underlying"]:
            raise ValueError(f"{name}_underlying")
        if (row["type"], row["underlying"]) in seen:
            raise ValueError(f"{name}_duplicate")
        seen.add((row["type"], row["underlying"]))
    if any(sum(1 for kind, _ in seen if kind == wanted) > MAX_HINTS_PER_TYPE
           for wanted in types):
        raise ValueError(f"{name}_cap")


def _validate_hints(payload: Mapping[str, Any]) -> None:
    """``definition`` is optional: v1 records from before it stay valid."""
    if set(payload) - {"definition"} != _HINTS_KEYS:
        raise ValueError("hints_keys")
    day = payload["statement_date"]
    if not isinstance(day, str) or not _DATE.match(day):
        raise ValueError("hints_statement_date")
    definition = payload.get("definition")
    if "definition" in payload and (
            not isinstance(definition, str)
            or not _DEFINITION.fullmatch(definition)):
        raise ValueError("hints_definition")
    _validate_hint_rows(payload["premium_hints"], PREMIUM_HINT_TYPES,
                        "premium_hints")
    _validate_hint_rows(payload["risk_flags"], RISK_FLAG_TYPES, "risk_flags")
    if payload["hints_id"] != hints_id(day, definition):
        raise ValueError("hints_id")


def reconcile_payload(statement_date: str, status: str) -> dict[str, Any]:
    payload = {
        "reconcile_id": reconcile_id(statement_date),
        "statement_date": statement_date, "status": status, "source": SOURCE,
    }
    validate_payload(RECONCILE_KIND, payload)
    return payload


def _validate_reconcile(payload: Mapping[str, Any]) -> None:
    """A status word and a real date; the id is derived from the date."""
    if set(payload) != _RECONCILE_KEYS:
        raise ValueError("reconcile_keys")
    day, status = payload["statement_date"], payload["status"]
    if not isinstance(day, str) or not _DATE.fullmatch(day):
        raise ValueError("reconcile_statement_date")
    try:
        date.fromisoformat(day)
    except ValueError:
        raise ValueError("reconcile_statement_date") from None
    if not isinstance(status, str) or status not in RECONCILE_STATUSES:
        raise ValueError("reconcile_status")
    if payload["reconcile_id"] != reconcile_id(day):
        raise ValueError("reconcile_id")


def coverage_payload(statement_date: str, status: str) -> dict[str, Any]:
    payload = {
        "coverage_id": coverage_id(statement_date),
        "statement_date": statement_date, "status": status, "source": SOURCE,
    }
    validate_payload(COVERAGE_KIND, payload)
    return payload


def _validate_coverage(payload: Mapping[str, Any]) -> None:
    """A status word and a real date; the id is derived from the date."""
    if set(payload) != _COVERAGE_KEYS:
        raise ValueError("coverage_keys")
    day, status = payload["statement_date"], payload["status"]
    if not isinstance(day, str) or not _DATE.fullmatch(day):
        raise ValueError("coverage_statement_date")
    try:
        date.fromisoformat(day)
    except ValueError:
        raise ValueError("coverage_statement_date") from None
    if not isinstance(status, str) or status not in COVERAGE_STATUSES:
        raise ValueError("coverage_status")
    if payload["coverage_id"] != coverage_id(day):
        raise ValueError("coverage_id")


def validate_payload(kind: str, payload: Any) -> None:
    """Raise ValueError unless the payload is exactly the sanitized shape."""
    if not isinstance(payload, Mapping):
        raise ValueError("payload_not_object")
    if payload.get("source") != SOURCE:
        raise ValueError("bad_source")
    if kind == EVENT_KIND:
        if set(payload) != _EVENT_KEYS:
            raise ValueError("event_keys")
        day, kind_name, symbol = (payload["statement_date"],
                                  payload["event_type"], payload["underlying"])
        if not isinstance(day, str) or not _DATE.match(day):
            raise ValueError("event_statement_date")
        if kind_name not in EVENT_TYPES:
            raise ValueError("event_type")
        if canonical_underlying(symbol) != symbol:
            raise ValueError("event_underlying")
        if payload["event_id"] != event_id(day, kind_name, symbol):
            raise ValueError("event_id")
        return
    if kind == HINTS_KIND:
        _validate_hints(payload)
        return
    if kind == FILL_KIND:
        _validate_fill(payload)
        return
    if kind == RECONCILE_KIND:
        _validate_reconcile(payload)
        return
    if kind == COVERAGE_KIND:
        _validate_coverage(payload)
        return
    if kind != FEED_KIND:
        raise ValueError("unknown_kind")
    if set(payload) != _FEED_KEYS:
        raise ValueError("feed_keys")
    status, day, reason, stamp = (payload["status"], payload["statement_date"],
                                  payload["reason"], payload["checked_at"])
    if status not in FEED_STATUSES:
        raise ValueError("feed_status")
    if day is not None and (not isinstance(day, str) or not _DATE.match(day)):
        raise ValueError("feed_statement_date")
    if (status == "ok") != (reason is None) or (
            reason is not None and reason not in REASONS):
        raise ValueError("feed_reason")
    if not isinstance(stamp, str) or not _CHECKED_AT.match(stamp):
        raise ValueError("feed_checked_at")
    if payload["status_id"] != status_id(status, day, reason, stamp):
        raise ValueError("feed_status_id")


def _record_id(kind: str, payload: Mapping[str, Any]) -> str:
    return f"{kind.replace('_', '-')}:{payload[_ID_FIELD[kind]]}"


def _private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def _fsync_dir(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def write_spool_file(state_dir: Path, kind: str,
                     payload: Mapping[str, Any]) -> Path:
    """Write one spool file atomically: a hidden temp file, fsync, rename.
    A reader sees either nothing or the whole file."""
    validate_payload(kind, payload)
    spool = _private_dir(_private_dir(Path(state_dir)) / "spool")
    ident = payload[_ID_FIELD[kind]]
    name = f"{kind.replace('_', '-')}-{ident}.json"
    final = spool / name
    temp = spool / f".{name}.partial"
    document = {"schema": SPOOL_SCHEMA, "kind": kind, "payload": dict(payload)}
    descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(document, handle, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, final)
    finally:
        if temp.exists():
            temp.unlink()
    _fsync_dir(spool)
    return final


def read_spool_file(path: Path) -> tuple[str, dict[str, Any]]:
    document = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(document, Mapping) or set(document) != {
            "schema", "kind", "payload"}:
        raise ValueError("spool_document_keys")
    if document["schema"] != SPOOL_SCHEMA or document["kind"] not in KINDS:
        raise ValueError("spool_document_schema")
    validate_payload(document["kind"], document["payload"])
    return document["kind"], dict(document["payload"])


def _move(path: Path, directory: Path) -> None:
    _private_dir(directory)
    os.replace(path, directory / path.name)
    _fsync_dir(directory)
    _fsync_dir(path.parent)


def pending_spool_files(spool: Path) -> list[Path]:
    """Visible top-level *.json files; events before feed statuses."""
    files = [path for path in spool.iterdir()
             if path.is_file() and path.suffix == ".json"
             and not path.name.startswith(".")]
    return sorted(files, key=lambda p: (not p.name.startswith("book-event-"),
                                        p.name))


def _ingest_one(journal, path: Path, spool: Path) -> str:
    """appended | replayed | rejected. Raises when the journal refuses or
    the file cannot be moved; the file then stays for the next pass."""
    try:
        kind, payload = read_spool_file(path)
    except (ValueError, UnicodeDecodeError, KeyError):
        _move(path, spool / "rejected")
        return "rejected"
    try:
        _, created = journal.append_idempotent(
            record_id=_record_id(kind, payload), record_type=kind,
            agent=AGENT, payload=payload)
    except ValueError as error:
        if not str(error).startswith("idempotent_record_mismatch"):
            raise
        _move(path, spool / "rejected")
        return "rejected"
    # A crash before this move replays as a no-op append next pass.
    _move(path, spool / "acked")
    return "appended" if created else "replayed"


def ingest_spool(journal, *, state_dir: Path | None = None) -> dict[str, Any]:
    """Append each spool file to the journal once, then ack it."""
    spool = Path(state_dir or default_state_dir()) / "spool"
    report: dict[str, Any] = {
        "spool": "absent", "appended": 0, "replayed": 0, "rejected": 0,
        "deferred": 0}
    if not spool.is_dir():
        return report
    report["spool"] = "present"
    pending = pending_spool_files(spool)
    for index, path in enumerate(pending):
        try:
            report[_ingest_one(journal, path, spool)] += 1
        except Exception as error:  # noqa: BLE001 - never sink the executor pass
            # The journal refused (invalid chain, lock) or the disk did:
            # every remaining file waits for the next pass.
            report["deferred"] += len(pending) - index
            report["error"] = type(error).__name__
            break
    return report


def ingest_for_executor_pass(journal, *, canonical_journal: bool,
                             executor_origin: str | None) -> dict[str, Any]:
    """The run_host_cycle hook: only the local primary executor writing its
    canonical journal consumes the spool, so a test or a fallback run with
    its own journal can never ack the operator's real files."""
    if not canonical_journal or executor_origin != "local_primary":
        return {"spool": "not_consumed"}
    return ingest_spool(journal)


def _valid(kind: str, payload: Any) -> bool:
    try:
        validate_payload(kind, payload)
    except (ValueError, KeyError, TypeError):
        return False
    return True


def fill_observation_states(
    records: Sequence[Mapping[str, Any]],
) -> dict[tuple[str, str], dict[str, str]]:
    """``(instruction_id, instruction_epoch)`` -> the epoch's collapsed
    ``state`` (the highest in FILL_STATES order over its observations) and
    its newest ``statement_date``. Observations with other ids for the same
    epoch (a later execution, a new competing instruction) only ever raise
    the state; they never lower it."""
    epochs: dict[tuple[str, str], dict[str, str]] = {}
    for record in records:
        if not isinstance(record, Mapping) or record.get(
                "record_type") != FILL_KIND:
            continue
        payload = record.get("payload")
        if not _valid(FILL_KIND, payload):
            continue
        key = (payload["instruction_id"], payload["instruction_epoch"])
        current = epochs.get(key)
        if current is None:
            epochs[key] = {"state": payload["state"],
                           "statement_date": payload["statement_date"]}
            continue
        if (FILL_STATES.index(payload["state"])
                > FILL_STATES.index(current["state"])):
            current["state"] = payload["state"]
        current["statement_date"] = max(current["statement_date"],
                                        payload["statement_date"])
    return epochs


def fill_observation_rows(
    records: Sequence[Mapping[str, Any]],
    limit: int = MAX_FILL_OBSERVATIONS,
    *,
    instruction_cards: Mapping[tuple[str, str], Mapping[str, Any]]
    | None = None,
    keep_ended: bool = False,
) -> list[dict[str, str]]:
    """NEXT_RUN rows (instruction_id, instruction_epoch, state and the
    evidence statement_date): one per epoch, newest statement first, at
    most ``limit``, and only while that statement_date is within
    FILL_OBSERVATION_MAX_AGE_TRADING_DAYS US trading days of the newest
    book_feed statement date (of the newest observation without a feed).

    Desk validation round 9, L51: IBKR reuses ids, so a row names its
    epoch, and ``instruction_cards`` (decision_cards
    ``summarise_with_epoch_cards``: (id, epoch) -> symbol, card_id, open)
    adds the epoch's symbol and card_id and drops an epoch whose card has
    ended, unless ``keep_ended`` (FEEDBACK decision_cards flex_fills shows
    a recent fill on an ended card too)."""
    states = fill_observation_states(records)

    def as_date(value: Any) -> date | None:
        try:
            return date.fromisoformat(value)
        except (TypeError, ValueError):
            return None

    newest = max((
        day for record in records
        if isinstance(record, Mapping)
        and record.get("record_type") == FEED_KIND
        and _valid(FEED_KIND, record.get("payload"))
        and (day := as_date(record["payload"]["statement_date"]))
    ), default=None) or max(
        (as_date(observed["statement_date"]) for observed in states.values()),
        default=None)
    ordered = sorted(states.items(), key=lambda item: item[0][0])
    ordered.sort(key=lambda item: (item[1]["statement_date"], item[0][1]),
                 reverse=True)
    rows: list[dict[str, str]] = []
    for (instruction_id, epoch), observed in ordered:
        card = (instruction_cards or {}).get((instruction_id, epoch))
        if card is not None and not card.get("open") and not keep_ended:
            continue
        if trading_days_after(
                as_date(observed["statement_date"]), newest,
                cap=FILL_OBSERVATION_MAX_AGE_TRADING_DAYS,
        ) > FILL_OBSERVATION_MAX_AGE_TRADING_DAYS:
            continue
        symbol = canonical_underlying((card or {}).get("symbol"))
        card_id = (card or {}).get("card_id")
        rows.append({"instruction_id": instruction_id,
                     "instruction_epoch": epoch,
                     **({"symbol": symbol} if symbol else {}),
                     **({"card_id": card_id}
                        if isinstance(card_id, str) and card_id else {}),
                     "state": observed["state"],
                     "statement_date": observed["statement_date"]})
    return rows[:max(0, limit)]


def book_reconcile_status(
    records: Sequence[Mapping[str, Any]],
) -> dict[str, str] | None:
    """The newest statement date's reconciliation status (the first one
    recorded for that date), or None before any is recorded."""
    statuses: dict[str, str] = {}
    for record in records:
        if not isinstance(record, Mapping) or record.get(
                "record_type") != RECONCILE_KIND:
            continue
        payload = record.get("payload")
        if _valid(RECONCILE_KIND, payload):
            statuses.setdefault(payload["statement_date"], payload["status"])
    if not statuses:
        return None
    day = max(statuses)
    return {"status": statuses[day], "statement_date": day}


def put_cash_coverage_status(
    records: Sequence[Mapping[str, Any]], statement_date: str | None,
) -> dict[str, str] | None:
    """The put cash coverage status of ``statement_date`` (the first one
    recorded for it), or None when that date has none."""
    if not statement_date:
        return None
    for record in records:
        if not isinstance(record, Mapping) or record.get(
                "record_type") != COVERAGE_KIND:
            continue
        payload = record.get("payload")
        if (_valid(COVERAGE_KIND, payload)
                and payload["statement_date"] == statement_date):
            return {"status": payload["status"],
                    "statement_date": statement_date}
    return None


def outdated_hints_date(records: Sequence[Mapping[str, Any]],
                        definition: str | None = None) -> str | None:
    """The newest statement date with hints when none of its records carries
    ``definition`` (default: the current one), else None."""
    wanted = definition or current_hints_definition()
    dates: dict[str, bool] = {}
    for record in records:
        if not isinstance(record, Mapping) or record.get(
                "record_type") != HINTS_KIND:
            continue
        payload = record.get("payload")
        if _valid(HINTS_KIND, payload):
            day = payload["statement_date"]
            dates[day] = dates.get(day, False) or (
                payload.get("definition") == wanted)
    if not dates:
        return None
    day = max(dates)
    return None if dates[day] else day


_NEW_YORK = ZoneInfo("America/New_York")


def statement_is_current(statement_date: Any, now_utc: datetime) -> bool:
    """True while no US trading day lies after ``statement_date`` up to
    yesterday in New York: the statement is still the newest a daily Flex
    fetch can have stored (``ops.flex_daily`` fetches the previous US
    weekday's)."""
    try:
        day = date.fromisoformat(statement_date)
    except (TypeError, ValueError):
        return False
    yesterday = now_utc.astimezone(_NEW_YORK).date() - timedelta(days=1)
    return trading_days_after(day, yesterday, cap=1) == 0


def settled_note(row: Mapping[str, Any]) -> str:
    """``"<SYM> <event> <YYYY-MM-DD>: settled from the broker statement"``."""
    return (f"{row['underlying']} {row['event_type']} "
            f"{row['statement_date']}: {SETTLED_PHRASE}")


def _settled(events: Sequence[Mapping[str, Any]], day: str | None
             ) -> list[dict[str, str]]:
    """The assignment and exercise events of the SETTLED_LOOKBACK_DAYS up
    to ``day`` (the feed's statement date), newest first, one per name,
    event and date."""
    try:
        until = date.fromisoformat(day) if day else None
    except ValueError:
        until = None
    if until is None:
        return []
    since = (until - timedelta(days=SETTLED_LOOKBACK_DAYS)).isoformat()
    rows = {(p["statement_date"], p["event_type"], p["underlying"])
            for p in events if p["event_type"] in SETTLED_TYPES
            and since < p["statement_date"] <= until.isoformat()}
    return [{"underlying": symbol, "event_type": kind,
             "statement_date": statement}
            for statement, kind, symbol in sorted(
                rows, key=lambda row: (row[0], row[2], row[1]),
                reverse=True)]


def settled_events(records: Sequence[Mapping[str, Any]]
                   ) -> list[dict[str, str]]:
    """``book_feed_summary(records)["settled_events"]``."""
    return book_feed_summary(records)["settled_events"]


def book_feed_summary(
    records: Sequence[Mapping[str, Any]],
    *,
    instruction_cards: Mapping[tuple[str, str], Mapping[str, Any]]
    | None = None,
) -> dict[str, Any]:
    """Latest feed status, and every event after the statement date of the
    feed before it up to its own (a caught-up statement covers several
    days; normally that is its date alone), the assignment and exercise
    events of the SETTLED_LOOKBACK_DAYS up to its statement date
    (``settled_events``), the hints of its statement date
    (never hints of an older date: the newest record for it under the
    current definition, else its newest record, then marked
    ``hints_definition`` outdated), the newest fill observations (named by
    ``instruction_cards``, see ``fill_observation_rows``), the newest
    reconciliation status and the put cash coverage status of its
    statement date."""
    current = current_hints_definition()
    feeds: list[tuple[str, int, Mapping[str, Any]]] = []
    events: list[Mapping[str, Any]] = []
    hints: dict[str, Mapping[str, Any]] = {}
    for position, record in enumerate(records):
        if not isinstance(record, Mapping):
            continue
        kind = record.get("record_type")
        payload = record.get("payload")
        if kind == FEED_KIND and _valid(FEED_KIND, payload):
            feeds.append((payload["checked_at"], position, payload))
        elif kind == EVENT_KIND and _valid(EVENT_KIND, payload):
            events.append(payload)
        elif kind == HINTS_KIND and _valid(HINTS_KIND, payload):
            held = hints.get(payload["statement_date"])
            if (held is None or payload.get("definition") == current
                    or held.get("definition") != current):
                hints[payload["statement_date"]] = payload
    if not feeds:
        feed = {"status": "unavailable", "statement_date": None,
                "reason": "no_feed_yet"}
    else:
        latest = max(feeds, key=lambda row: (row[0], row[1]))[2]
        feed = {key: latest[key] for key in (
            "status", "statement_date", "reason")}
    day = feed["statement_date"]
    since = max((p["statement_date"] for _, _, p in feeds
                 if p["statement_date"] and day
                 and p["statement_date"] < day), default="")
    rows = sorted({(p["event_type"], p["underlying"]) for p in events
                   if day and since < p["statement_date"] <= day},
                  key=lambda row: (EVENT_TYPES.index(row[0]), row[1]))
    day_hints = (hints.get(day) if day else None) or {}
    return {"book_feed": feed,
            "settled_events": _settled(events, day),
            "book_events": [{"type": kind, "underlying": symbol}
                            for kind, symbol in rows],
            "premium_hints": list(day_hints.get("premium_hints", [])),
            "risk_flags": list(day_hints.get("risk_flags", [])),
            "hints_definition": None if not day_hints else (
                HINTS_CURRENT if day_hints.get("definition") == current
                else HINTS_OUTDATED),
            "fill_observations": fill_observation_rows(
                records, instruction_cards=instruction_cards),
            "book_reconcile": book_reconcile_status(records),
            "put_cash_coverage": put_cash_coverage_status(records, day)}
