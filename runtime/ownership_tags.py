"""Ownership tags: research_inbox contract and NEXT_RUN lines (#416).

Brain review item 13 ("insider, 13F and directors' dealings tags"). The Mac
job ``ops/ownership_signals.py`` reads public SEC and BaFin data once a week
and publishes one research_inbox record (worker ``mac-ownership-tags``,
deployment origin ``mac_ownership``, role ``ownership_tags``; the top-level
``origin`` stays ``worker_attested``). Its ``result.tags`` lists the names
with an opportunistic insider buying cluster, a best-idea 13F holding of a
tracked manager, or a cluster of PDMR purchases in BaFin's directors'
dealings, each with one plain ``line``.

This module is the runtime side of that record:

- ``latest_tag_list``: the newest valid tag list that is not future-dated;
  None when the newest one has expired (a stale list never speaks).
- ``tag_index``: the tags by symbol key, which the LEAPs scan reads for its
  small ranking boost and the line it appends to a lead.
- ``attach_next_run_tags``: NEXT_RUN ``ownership_tags``, the line for each
  name NEXT_RUN puts in front of the host (candidates, roll queue,
  new_name_slot suggestions, premium hints, risk flags, open cards) that
  carries a tag. Added only when the whole order still fits the byte budget;
  it never trims another section.

Tags boost attention, never decide: nothing here stages, gates, admits,
refuses or trades, and the record carries no account data (public filings,
counts and dates only).
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from .timestamps import parse_iso_timestamp

WORKER_ID = "mac-ownership-tags"
ORIGIN = "mac_ownership"
ROLE = "ownership_tags"
CONTRACT_VERSION = 1
NEXT_RUN_KEY = "ownership_tags"
TAG_KINDS = ("insider_cluster", "best_idea_13f", "directors_dealings")
MAX_NEXT_RUN_NAMES = 12
LINE_LIMIT = 240
NOTE = ("Public ownership signals (SEC Form 4 and 13F, BaFin directors' "
        "dealings): a reason to look, never a reason to trade. 13F is about "
        "45 days stale.")


def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def symbol_key(value: Any) -> str:
    """One spelling per symbol: QJZ.B, QJZ B and QJZ-B are the same name."""
    return re.sub(r"[\s.\-/]+", ".", str(value or "").strip().upper())


def validate_tag_list(result: Any) -> list[str]:
    """Shape errors of a published tag list (empty when valid)."""
    if not isinstance(result, Mapping):
        return ["ownership_tags_not_object"]
    errors = []
    if result.get("contract_version") != CONTRACT_VERSION:
        errors.append("ownership_tags_contract_version")
    if not isinstance(result.get("as_of"), str):
        errors.append("ownership_tags_as_of")
    if not isinstance(result.get("sources"), Mapping):
        errors.append("ownership_tags_sources")
    tags = result.get("tags")
    if not isinstance(tags, list):
        return [*errors, "ownership_tags_tags"]
    for index, row in enumerate(tags):
        row = _map(row)
        kinds = row.get("kinds")
        line = row.get("line")
        if (not symbol_key(row.get("symbol"))
                or not isinstance(kinds, list) or not kinds
                or any(kind not in TAG_KINDS for kind in kinds)
                or not isinstance(line, str) or not line.strip()
                or len(line) > LINE_LIMIT):
            errors.append(f"ownership_tags_row:{index}")
    return errors


def tag_records(profile_root: Path | str) -> list[tuple[dict[str, Any], str]]:
    """Valid published tag-list records and their paths relative to the
    profile root, newest observation first."""
    from .research_inbox import load_inbox_record

    root = Path(profile_root)
    folder = root / "research_inbox" / WORKER_ID
    rows = []
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else ():
        try:
            record = load_inbox_record(path)
        except (OSError, ValueError):
            continue
        if (record.get("worker_id") != WORKER_ID
                or record.get("status") != "completed"
                or _map(record.get("request")).get("role") != ROLE
                or validate_tag_list(record.get("result"))):
            continue
        rows.append((record, path.relative_to(root).as_posix()))
    rows.sort(key=lambda pair: str(pair[0].get("observed_at", "")),
              reverse=True)
    return rows


def latest_tag_list(
    profile_root: Path | str, *, now: datetime | None = None,
) -> dict[str, Any] | None:
    """The newest tag list observed at or before ``now`` with its record id
    and path; None when there is none, it has expired, or the folder cannot
    be read (an advisory input never stops anything)."""
    moment = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    try:
        records = tag_records(profile_root)
    except OSError:
        return None
    for record, path in records:
        observed = parse_iso_timestamp(record.get("observed_at"))
        expires = parse_iso_timestamp(record.get("expires_at"))
        if observed is None or expires is None:
            continue
        if observed.astimezone(timezone.utc) > moment:
            continue
        if expires.astimezone(timezone.utc) <= moment:
            return None
        return {**dict(record["result"]), "record_id": record["record_id"],
                "path": path}
    return None


def tag_index(tag_list: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Tag rows by symbol key (first row of a symbol wins)."""
    found: dict[str, dict[str, Any]] = {}
    for row in map(_map, _list(_map(tag_list).get("tags"))):
        key = symbol_key(row.get("symbol"))
        if key and key not in found:
            found[key] = dict(row)
    return found


def next_run_section(
    order: Mapping[str, Any], tag_list: Mapping[str, Any],
) -> dict[str, Any]:
    from .event_probabilities import next_run_names

    index = tag_index(tag_list)
    lines = {}
    for name in next_run_names(order):
        row = index.get(symbol_key(name))
        if row:
            lines[name] = str(row["line"])[:LINE_LIMIT]
    shown = dict(list(lines.items())[:MAX_NEXT_RUN_NAMES])
    return {
        "record": tag_list.get("path"),
        "as_of": tag_list.get("as_of"),
        "names": shown,
        "names_not_shown": len(lines) - len(shown),
        "note": NOTE,
    }


def attach_next_run_tags(
    order: dict[str, Any],
    profile_root: Path | str,
    *,
    now: datetime | None = None,
    max_bytes: int,
) -> bool:
    """Add NEXT_RUN ``ownership_tags`` when a fresh tag list tags at least
    one NEXT_RUN name and the order with it still fits ``max_bytes``.
    Never raises."""
    try:
        tag_list = latest_tag_list(profile_root, now=now)
        if tag_list is None:
            return False
        section = next_run_section(order, tag_list)
        if not section["names"]:
            return False
        candidate = {**order, NEXT_RUN_KEY: section}
        # The host's NEXT_RUN file (runtime/next_run_diet.py).
        from .next_run_diet import host_bytes
        size = host_bytes(candidate)
        if size > max_bytes:
            return False
        order[NEXT_RUN_KEY] = section
        return True
    except Exception:  # noqa: BLE001 - an advisory section never sinks NEXT_RUN
        return False
