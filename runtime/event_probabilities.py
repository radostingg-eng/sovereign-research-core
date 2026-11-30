"""Event-probability feed: research_inbox contract and NEXT_RUN pointer (#416).

Brain review item 7 ("event-probability feed, signal only"). The Mac job
``ops/event_probabilities.py`` turns public event-market prices and the
committed event-to-name map (``ops/event_probability_map.json``) into one
research_inbox record (worker ``mac-event-probabilities``, origin
``mac_event_probabilities``, role ``event_probabilities``). This module is
the runtime side of that record:

- ``event_probabilities_digest``: the bounded FEEDBACK research_inbox view
  (``runtime/worker_role_contracts.role_result_digest`` calls it): at
  most ``MAX_DIGEST_MARKETS`` markets, one per theme first, and the
  NEXT_RUN names the record flagged; full rows stay in the record file.
- ``attach_next_run_pointer``: NEXT_RUN ``event_probabilities``, the newest
  fresh record's path and, for each NEXT_RUN name (candidates, roll_queue,
  new_name_slot suggestions, premium_hints, risk_flags, open cards) a mapped
  market covers, the themes covering it. It is added only when the whole order still fits
  the NEXT_RUN byte budget; it never trims another section, so without it
  the host reads the research_inbox file itself.

Information only: a market probability is a risk input next to the
option-implied odds and the prior a host forecast must beat. Nothing here
stages, gates, admits, refuses or trades anything, and the record carries
no account data.
"""
from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from .book_events import canonical_underlying
from .timestamps import parse_iso_timestamp

EVENT_PROBABILITIES_ORIGIN = "mac_event_probabilities"
EVENT_PROBABILITIES_ROLE = "event_probabilities"
EVENT_PROBABILITIES_WORKER_ID = "mac-event-probabilities"
EVENT_PROBABILITIES_CONTRACT_VERSIONS = frozenset({1})
NEXT_RUN_KEY = "event_probabilities"
MAX_DIGEST_MARKETS = 8
MAX_DIGEST_FLAGS = 20
MAX_POINTER_NAMES = 20
PROBABILITY_BASES = frozenset({
    "yes_bid_ask_mid", "daily_settlement", "last_trade",
})
SOURCE_STATUSES = frozenset({"ok", "unavailable", "error", "excluded"})
_TEXT_LIMIT = 300
_PREMIUM_OR_ROLL_ID = re.compile(r"^(?:premium|roll)-(.+)$")


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, list) else []


def _text(value: Any, limit: int = _TEXT_LIMIT) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


def _probability(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) and 0 <= number <= 1 else None


def _count(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) and value >= 0 else None


def _names(value: Any) -> list[str]:
    names = []
    for raw in _list(value):
        symbol = canonical_underlying(raw)
        if symbol and symbol not in names:
            names.append(symbol)
    return names


def _market_row(value: Any) -> dict[str, Any] | None:
    """A full record row reduced to the digest fields, or None."""
    row = _mapping(value)
    market_id = _text(row.get("market_id"), 160)
    probability = row.get("implied_probability")
    if (
        not market_id
        or (probability is not None and _probability(probability) is None)
        or row.get("probability_basis") not in PROBABILITY_BASES
        or not isinstance(row.get("names"), list)
    ):
        return None
    return {
        "market_id": market_id,
        "theme": _text(row.get("theme"), 60),
        "question": _text(row.get("question"), 200),
        "implied_probability": _probability(probability),
        "probability_basis": row["probability_basis"],
        "open_interest": _count(row.get("open_interest")),
        "close_time": _text(row.get("close_time"), 40) or None,
    }


def _one_per_theme_first(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    firsts, rest, themes = [], [], set()
    for row in rows:
        (rest if row["theme"] in themes else firsts).append(row)
        themes.add(row["theme"])
    return [*firsts, *rest]


def event_probabilities_digest(
    value: Any,
    *,
    contract_version: int,
) -> dict[str, Any] | None:
    """Bounded FEEDBACK view of one Mac event-probability record, or None
    when the result is malformed (the inbox then counts it incomplete)."""
    if (
        type(contract_version) is not int
        or contract_version not in EVENT_PROBABILITIES_CONTRACT_VERSIONS
        or not isinstance(value, Mapping)
        or not _text(value.get("summary"))
        or not isinstance(value.get("markets"), list)
        or not isinstance(value.get("flags"), list)
        or not isinstance(value.get("sources"), list)
    ):
        return None
    markets = [_market_row(row) for row in value["markets"]]
    if any(row is None for row in markets):
        return None
    shown = _one_per_theme_first(markets)[:MAX_DIGEST_MARKETS]
    flagged = _names([
        _mapping(flag).get("name") for flag in value["flags"]])
    sources = [
        {
            "source": _text(row.get("source"), 40),
            "status": row.get("status"),
            "reason": _text(row.get("reason"), 160) or None,
        }
        for row in map(_mapping, value["sources"])
        if row.get("status") in SOURCE_STATUSES
    ]
    return {
        "role": EVENT_PROBABILITIES_ROLE,
        "output_contract_version": contract_version,
        "summary": _text(value["summary"], 1200),
        "suggested_next_question": _text(
            value.get("suggested_next_question"), 600),
        "hypotheses": [],
        "evidence_needed": [],
        "counterevidence": [],
        "uncertainties": [
            _text(item, 600) for item in _list(value.get("uncertainties"))
            if _text(item)][:3],
        "role_output": {
            "markets": shown,
            "markets_not_shown": len(markets) - len(shown),
            "flagged_names": flagged[:MAX_DIGEST_FLAGS],
            "flagged_not_shown": max(0, len(flagged) - MAX_DIGEST_FLAGS),
            "sources": sources,
            "information_only": True,
        },
    }


# ---------------------------------------------------------------------------
# NEXT_RUN pointer
# ---------------------------------------------------------------------------

def next_run_names(order: Mapping[str, Any]) -> dict[str, list[str]]:
    """Names NEXT_RUN puts in front of the host, with the sections naming
    them: premium and roll candidates, roll_queue, new_name_slot
    suggestions, premium_hints, risk_flags and open decision cards."""
    found: dict[str, list[str]] = {}

    def add(symbol: Any, section: str) -> None:
        name = canonical_underlying(symbol)
        if name and section not in found.setdefault(name, []):
            found[name].append(section)

    for row in map(_mapping, _list(order.get("candidates"))):
        match = _PREMIUM_OR_ROLL_ID.match(_text(row.get("id"), 80))
        add(match.group(1) if match else None, "candidates")
        for key in ("underlying", "symbol"):
            add(row.get(key), "candidates")
    for row in map(_mapping, _list(order.get("roll_queue"))):
        add(row.get("underlying"), "roll_queue")
    for duty in map(_mapping, _list(order.get("duties"))):
        if duty.get("id") == "new_name_slot":
            for row in map(_mapping, _list(duty.get("suggestions"))):
                add(row.get("symbol"), "new_name_slot")
    for key in ("premium_hints", "risk_flags"):
        for row in map(_mapping, _list(order.get(key))):
            add(row.get("underlying"), key)
    for row in map(_mapping, _list(order.get("open_cards"))):
        add(row.get("subject"), "open_cards")
    return found


def latest_record(
    profile_root: Path | str,
    *,
    now: datetime | None = None,
) -> tuple[dict[str, Any], str] | None:
    """The newest valid, completed, unexpired Mac event-probability record
    and its path relative to the profile root, else None."""
    from .research_inbox import load_inbox_record

    root = Path(profile_root)
    directory = root / "research_inbox" / EVENT_PROBABILITIES_WORKER_ID
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    best: tuple[datetime, dict[str, Any], str] | None = None
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else ():
        try:
            record = load_inbox_record(path)
        except (OSError, ValueError):
            continue
        observed = parse_iso_timestamp(record.get("observed_at"))
        expires = parse_iso_timestamp(record.get("expires_at"))
        if (
            record.get("origin") != EVENT_PROBABILITIES_ORIGIN
            or record.get("status") != "completed"
            or observed is None or expires is None
            or observed.astimezone(timezone.utc) > current
            or expires.astimezone(timezone.utc) <= current
        ):
            continue
        if best is None or observed > best[0]:
            best = (observed, record, path.relative_to(root).as_posix())
    return (best[1], best[2]) if best else None


def next_run_pointer(
    order: Mapping[str, Any],
    record: Mapping[str, Any],
    path: str,
) -> dict[str, Any]:
    """Where the record is and, per NEXT_RUN name a mapped market covers,
    the themes covering it (the record has the markets and probabilities)."""
    markets = _list(_mapping(record.get("result")).get("markets"))
    themes: dict[str, set[str]] = {}
    for row in map(_mapping, markets):
        theme = _text(row.get("theme"), 60)
        for name in _names(row.get("names")):
            if theme:
                themes.setdefault(name, set()).add(theme)
    flagged = {
        name: sorted(themes[name])
        for name in sorted(next_run_names(order)) if themes.get(name)
    }
    shown = dict(list(flagged.items())[:MAX_POINTER_NAMES])
    return {
        "record": path,
        "observed_at": record.get("observed_at"),
        "expires_at": record.get("expires_at"),
        "markets": len(markets),
        "flagged": shown,
        "flagged_not_shown": len(flagged) - len(shown),
        "information_only": True,
    }


def attach_next_run_pointer(
    order: dict[str, Any],
    profile_root: Path | str,
    *,
    now: datetime | None = None,
    max_bytes: int,
) -> bool:
    """Add NEXT_RUN ``event_probabilities`` when a fresh record exists and
    the order with it still fits ``max_bytes``. Never raises."""
    try:
        found = latest_record(profile_root, now=now)
        if found is None:
            return False
        candidate = {**order, NEXT_RUN_KEY: next_run_pointer(order, *found)}
        # The host's NEXT_RUN file (runtime/next_run_diet.py).
        from .next_run_diet import host_bytes
        size = host_bytes(candidate)
        if size > max_bytes:
            return False
        order[NEXT_RUN_KEY] = candidate[NEXT_RUN_KEY]
        return True
    except Exception:  # noqa: BLE001 - an advisory pointer never sinks NEXT_RUN
        return False
