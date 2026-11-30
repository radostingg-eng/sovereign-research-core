"""The published nightly lesson book (#416, brain review item 10).

``ops/nightly_consolidation.py`` reflects over each night's journal facts
on the Mac and keeps a local lesson store. Every night it publishes the
store's open lessons as one research_inbox record (worker
``mac-nightly-consolidation``, deployment and target origin
``mac_consolidation``; ``origin`` stays ``worker_attested``, the only value
the inbox contract accepts). This module is the read side the runtime and
the brain report share: it validates that record and answers "which active
lessons concern this name" (``packet_lessons``, the ``nightly_lessons`` group
of ``runtime/memory_packets.py``).

The record's request role ``nightly_lessons`` has no role digest in
``runtime/worker_role_contracts.py``, so the research_inbox summary never
lists it as an item: it creates no adoption duty and no worker disposition.

Invariants checked here as well as at the writer, because a lesson shapes
later decisions: every lesson cites at least one journal record id; an
active lesson rests on at least two episodes from different nights; a
retired lesson names why, and a contradicted one names the contradicting
ids.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from .book_events import canonical_underlying
from .research_inbox import load_inbox_record
from .timestamps import parse_iso_timestamp

WORKER_ID = "mac-nightly-consolidation"
ORIGIN = "mac_consolidation"
ROLE = "nightly_lessons"
CONTRACT_VERSION = 1
KINDS = ("lesson", "playbook")
STATUSES = ("candidate", "active", "retired")
RETIRE_REASONS = (
    "contradicted", "unconfirmed_60d", "unused_60d", "superseded",
)
MIN_EPISODES_ACTIVE = 2
MAX_TEXT_CHARS = 240
MAX_SOURCES = 12
MAX_BOOK_LESSONS = 40
PACKET_TEXT_CHARS = 150
# A journal record id, optionally anchored to one item inside it
# (``cycle-receipt:<cycle>#condition:<id>``). The part before ``#`` is the
# journal record id a host can cite.
SOURCE_ID = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9._:@/-]{0,200}(?:#[A-Za-z0-9._:@/-]{1,120})?")
LESSON_ID = re.compile(r"nightly-(?:lesson|playbook)-\d{8}-[0-9a-f]{8}")
NIGHT = re.compile(r"\d{4}-\d{2}-\d{2}")


def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def journal_id(source_id: str) -> str:
    """The citable journal record id of a source id."""
    return source_id.split("#", 1)[0]


def lesson_errors(row: Any) -> list[str]:
    """Why one published lesson row breaks the contract."""
    if not isinstance(row, Mapping):
        return ["lesson_not_object"]
    errors = []
    lesson_id = _text(row.get("lesson_id"))
    if not LESSON_ID.fullmatch(lesson_id):
        errors.append("lesson_id")
    if row.get("kind") not in KINDS:
        errors.append("kind")
    status = row.get("status")
    if status not in STATUSES:
        errors.append("status")
    text = _text(row.get("text"))
    if not text or len(text) > MAX_TEXT_CHARS:
        errors.append("text")
    sources = _list(row.get("sources"))
    if (not sources or len(sources) > MAX_SOURCES or any(
            not isinstance(s, str) or not SOURCE_ID.fullmatch(s)
            for s in sources)):
        errors.append("sources")
    episodes = _list(row.get("episodes"))
    if not episodes or any(
            not isinstance(e, str) or not NIGHT.fullmatch(e)
            for e in episodes):
        errors.append("episodes")
    if status == "active" and len(set(map(str, episodes))) < MIN_EPISODES_ACTIVE:
        errors.append("active_needs_two_episodes")
    if status == "retired":
        reason = row.get("retired_reason")
        if reason not in RETIRE_REASONS:
            errors.append("retired_reason")
        if reason == "contradicted" and not _list(row.get("retired_by")):
            errors.append("contradicted_needs_ids")
    for name in _list(row.get("names")):
        if canonical_underlying(name) != name:
            errors.append("names")
            break
    return [f"{lesson_id or '?'}:{error}" for error in errors]


def validate_lesson_book(result: Any) -> list[str]:
    if not isinstance(result, Mapping):
        return ["lesson_book_not_object"]
    errors = []
    if result.get("contract_version") != CONTRACT_VERSION:
        errors.append("contract_version")
    if not NIGHT.fullmatch(_text(result.get("night"))):
        errors.append("night")
    lessons = result.get("lessons")
    if not isinstance(lessons, list) or len(lessons) > MAX_BOOK_LESSONS:
        errors.append("lessons")
        lessons = []
    seen = set()
    for row in lessons:
        errors.extend(lesson_errors(row))
        lesson_id = _text(_map(row).get("lesson_id"))
        if lesson_id in seen:
            errors.append(f"{lesson_id}:duplicate")
        seen.add(lesson_id)
    return errors


def lesson_book_records(profile_root: Path | str) -> list[dict[str, Any]]:
    """Valid published lesson-book records, newest observation first."""
    folder = Path(profile_root) / "research_inbox" / WORKER_ID
    rows = []
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else ():
        try:
            record = load_inbox_record(path)
        except (OSError, ValueError):
            continue
        request = _map(record.get("request"))
        if (record.get("worker_id") != WORKER_ID
                or record.get("status") != "completed"
                or request.get("role") != ROLE
                or validate_lesson_book(record.get("result"))):
            continue
        rows.append(record)
    rows.sort(key=lambda r: str(r.get("observed_at", "")), reverse=True)
    return rows


def load_lesson_book(
    profile_root: Path | str, *, now: datetime | None = None,
) -> dict[str, Any] | None:
    """The newest valid lesson book that is not stale or future-dated at
    ``now``, with its record id; None when there is none or the folder
    cannot be read (an advisory input never stops NEXT_RUN)."""
    moment = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    try:
        records = lesson_book_records(profile_root)
    except OSError:
        return None
    for record in records:
        observed = parse_iso_timestamp(record.get("observed_at"))
        expires = parse_iso_timestamp(record.get("expires_at"))
        if observed is None or expires is None:
            continue
        if observed.astimezone(timezone.utc) > moment:
            continue
        if expires.astimezone(timezone.utc) <= moment:
            return None
        return {**dict(record["result"]), "record_id": record["record_id"]}
    return None


def active_lessons(book: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    return [dict(row) for row in _list(_map(book).get("lessons"))
            if _map(row).get("status") == "active"]


def _clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 3].rstrip() + "..."


STANDING_LIMIT = 3


def standing_lessons(
    book: Mapping[str, Any] | None, *, limit: int = STANDING_LIMIT,
) -> list[dict[str, Any]]:
    """Active lessons that name no ticker, newest active first, at most
    ``limit``: packet_lessons reaches the host only through a named packet,
    so without this they reach no run. Each row cites the newest journal
    record its evidence rests on, the citation a host can check; text is
    clipped as in packets. An invalid or missing book gives []."""
    rows: list[dict[str, Any]] = []
    for row in sorted(active_lessons(book),
                      key=lambda r: (str(r.get("active_since") or ""),
                                     str(r.get("lesson_id"))),
                      reverse=True):
        sources = [s for s in _list(row.get("sources")) if isinstance(s, str)]
        if _list(row.get("names")) or not sources:
            continue
        rows.append({
            "lesson_id": _text(row.get("lesson_id")),
            "kind": row.get("kind"),
            "active_since": row.get("active_since"),
            "episodes": len(set(map(str, _list(row.get("episodes"))))),
            "text": _clip(_text(row.get("text")), PACKET_TEXT_CHARS),
            "cite": journal_id(sources[-1]),
        })
        if len(rows) >= limit:
            break
    return rows


def packet_lessons(
    book: Mapping[str, Any] | None, name: Any, *, limit: int = 2,
) -> dict[str, str]:
    """Active lessons that concern ``name``, for its memory packet.

    Keyed by the journal record id of the newest evidence the lesson rests
    on, so a host that relies on the lesson cites a record the citation
    check can find; the value names the lesson id and its episodes.
    """
    symbol = canonical_underlying(name)
    if not symbol:
        return {}
    group: dict[str, str] = {}
    for row in sorted(active_lessons(book),
                      key=lambda r: (str(r.get("active_since") or ""),
                                     str(r.get("lesson_id"))),
                      reverse=True):
        if symbol not in _list(row.get("names")):
            continue
        key = next((journal_id(s) for s in reversed(_list(row.get("sources")))
                    if journal_id(s) not in group), None)
        if key is None:
            continue
        group[key] = _clip(
            f"nightly {row.get('kind')} {row.get('lesson_id')}, active since "
            f"{row.get('active_since') or '?'}, "
            f"{len(set(_list(row.get('episodes'))))} episodes: "
            f"{row.get('text')}", PACKET_TEXT_CHARS)
        if len(group) >= limit:
            break
    return group


def lessons_by_status(
    book: Mapping[str, Any] | None,
) -> dict[str, list[Mapping[str, Any]]]:
    out: dict[str, list[Mapping[str, Any]]] = {s: [] for s in STATUSES}
    for row in _list(_map(book).get("lessons")):
        status = _map(row).get("status")
        if status in out:
            out[status].append(row)
    return out


def names_of(rows: Sequence[Mapping[str, Any]]) -> list[str]:
    return sorted({n for row in rows for n in _list(row.get("names"))
                   if isinstance(n, str)})
