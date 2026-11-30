"""Thesis scoring at results: where the price landed against the bands (#416, R9).

Retained market context only. Business outcomes and DQ20 are scored by
runtime/thesis_premises.py, never by the wording of a successor thesis.

Retrospective 2026-10-28 (section C "Scored", section E item 9): a thesis's
bear, base and bull scenarios are forecasts. At each results date, record
where the share price landed against those bands and which named drivers
moved, so theses are graded by what followed rather than by volume.

Trigger. A results date (runtime/theses.py ``results_calendar`` over the
results calendar's records, runtime/results_calendar.py, the SEC resolver
and dated idea triggers; first releases only, ``effective_results``) that
has come, for a symbol whose thesis version (runtime/theses.py
``thesis_version``) was written before it. The version scored is the
latest one written before that date.

Record. One journal ``thesis_score`` per (version, results date), record id
``thesis-score:<SYM>:v<n>:<results stamp>``, appended once and never
rewritten::

    {"schema_version": 1, "symbol": "QZXX", "version_id": "thesis:QZXX:v1",
     "written_at": ..., "horizon": "2029-01-19",
     "results": {"at": ..., "date": "2026-10-28", "source": "sec_8k"},
     "price": {"value": 512.4, "observed_at": ...} | null,
     "bands": {"bear": .., "base": .., "bull": ..},
     "landed": "below_bear" | "bear_to_base" | "base_to_bull" |
               "above_bull" | "unknown",
     "vs_base_pct": -3.1 | null,
     "drivers": [{"scenario", "claim", "source", "observed_at", "moved"}],
     "successor_version_id": "thesis:QZXX:v2" | null,
     "scored_at": ...}

Price: the first IBKR last price the journal recorded after the results
date (the forecast ledger's instrument prices, runtime/theses.py
``price_observations``, the same prices the staleness check reads), within
``SCORE_WINDOW_DAYS``. The bands are prices at the thesis horizon, so this
says where the market stands against them after results, not whether the
horizon forecast came true.

Drivers ("as far as data allows"): the Mac cannot read a business driver.
It reads what the next version of the thesis did with each one: a driver
whose claim the first version written after the results keeps word for
word is ``unchanged``, one it dropped or reworded is ``restated``, and with
no such version yet ``not_reviewed``.

When. A score is written once both a post-results price and a successor
version exist, or ``SCORE_WINDOW_DAYS`` after the results with whatever
exists then (price ``null`` and ``landed`` ``unknown``, drivers
``not_reviewed``). Until then FEEDBACK lists it as pending with what it
waits for.

Cadence. Once per executor pass on the Mac, after the results calendar
(``run_host_cycle``), never in admission, history replay or a FEEDBACK-only
refresh; by default only for the local primary executor writing its
canonical journal. ``SOVEREIGN_THESIS_SCORES=0`` disables it, ``1``
forces it. No network. Never fatal.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Sequence

from .timestamps import parse_iso_timestamp

RECORD_TYPE = "thesis_score"
RECORD_PREFIX = "thesis-score"
AGENT = "runtime-thesis-scores"
SCHEMA_VERSION = 1
ENABLE_ENV = "SOVEREIGN_THESIS_SCORES"
# philosophy-mechanic: how long a score waits for a post-results price and
# the next thesis version before it is written with what exists; a
# calendar window, not a judgment about the results.
SCORE_WINDOW_DAYS = 7
MAX_RECENT = 5
MAX_PENDING = 10
CLAIM_CHARS = 200
SCENARIOS = ("bear", "base", "bull")
BELOW_BEAR = "below_bear"
BEAR_TO_BASE = "bear_to_base"
BASE_TO_BULL = "base_to_bull"
ABOVE_BULL = "above_bull"
UNKNOWN = "unknown"
UNCHANGED = "unchanged"
RESTATED = "restated"
NOT_REVIEWED = "not_reviewed"
_LANDED_WORDS = {
    BELOW_BEAR: "below the bear case",
    BEAR_TO_BASE: "between bear and base",
    BASE_TO_BULL: "between base and bull",
    ABOVE_BULL: "above the bull case",
    UNKNOWN: "no price observed",
}
_DISABLED = frozenset({"0", "false", "off", "no", "disabled"})
_ENABLED = frozenset({"1", "true", "on", "yes", "enabled"})

WHAT_THIS_MEANS = (
    "After each results date, where the share price landed against the "
    "thesis version written before it (bear, base and bull are prices at "
    "the horizon, so this is price context, not a horizon outcome), "
    "and what the next version did with each named driver: unchanged (kept "
    "word for word), restated (dropped or reworded) or not_reviewed (no "
    "version written since the results). These are price-context and "
    "word-change records, not business outcomes or DQ20 evidence. Frozen "
    "business tests and their filing outcomes are in thesis_premises. "
    "Pending scores wait up to "
    f"{SCORE_WINDOW_DAYS} days for a post-results price and a new version."
)


def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _text(value: Any) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _aware(value: Any) -> datetime | None:
    parsed = parse_iso_timestamp(value) if isinstance(value, str) else None
    if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _clip(value: Any, limit: int) -> str:
    text = _text(value)
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


def _claim_key(value: Any) -> str:
    return _text(value).casefold()


def record_id(name: str, number: int, results_at: datetime) -> str:
    from .theses import slug

    return (f"{RECORD_PREFIX}:{slug(name)}:v{number}:"
            f"{results_at.astimezone(timezone.utc):%Y%m%dT%H%M%SZ}")


def landed(price: float | None, bands: Mapping[str, Any]) -> str:
    bear, base, bull = (_number(bands.get(name)) for name in SCENARIOS)
    if price is None or None in (bear, base, bull):
        return UNKNOWN
    if price < bear:
        return BELOW_BEAR
    if price < base:
        return BEAR_TO_BASE
    if price <= bull:
        return BASE_TO_BULL
    return ABOVE_BULL


def _drivers(payload: Mapping[str, Any]) -> list[dict[str, str]]:
    rows = []
    scenarios = _map(payload.get("scenarios"))
    for name in SCENARIOS:
        for driver in _list(_map(scenarios.get(name)).get("drivers")):
            driver = _map(driver)
            claim = _text(driver.get("claim"))
            if claim:
                rows.append({"scenario": name, "claim": claim,
                             "source": _text(driver.get("source")),
                             "observed_at": _text(driver.get("observed_at"))})
    return rows


def driver_moves(scored: Mapping[str, Any],
                 successor: Mapping[str, Any] | None) -> list[dict[str, str]]:
    """Each driver of ``scored`` with what ``successor`` did with it."""
    kept = ({(row["scenario"], _claim_key(row["claim"]))
             for row in _drivers(successor)} if successor else set())
    return [{
        "scenario": row["scenario"],
        "claim": _clip(row["claim"], CLAIM_CHARS),
        "source": _clip(row["source"], CLAIM_CHARS),
        "observed_at": row["observed_at"],
        "moved": (NOT_REVIEWED if successor is None else UNCHANGED
                  if (row["scenario"], _claim_key(row["claim"])) in kept
                  else RESTATED),
    } for row in _drivers(scored)]


def _versions(records: Sequence[Any]) -> dict[str, list[Mapping[str, Any]]]:
    from .theses import version_records

    found: dict[str, list[Mapping[str, Any]]] = {}
    for record in version_records(records):
        payload = _map(record.get("payload"))
        name = _text(payload.get("symbol"))
        number = payload.get("version")
        if (name and isinstance(number, int) and not isinstance(number, bool)
                and _aware(payload.get("written_at")) is not None):
            found.setdefault(name, []).append(payload)
    for rows in found.values():
        rows.sort(key=lambda row: (_aware(row["written_at"]), row["version"]))
    return found


def _existing(records: Sequence[Any]) -> list[Mapping[str, Any]]:
    return [record for record in records if isinstance(record, Mapping)
            and record.get("record_type") == RECORD_TYPE]


def evaluate(records: Sequence[Any], *, now: datetime) -> dict[str, Any]:
    """``{"due": [(record_id, payload)], "pending": [rows]}`` at ``now``:
    the scores to write and the ones still waiting. Pure."""
    from .theses import effective_results, price_observations, results_calendar

    now = now.astimezone(timezone.utc)
    versions = _versions(records)
    if not versions:
        return {"due": [], "pending": []}
    written = {_text(record.get("record_id")) for record in _existing(records)}
    calendar = results_calendar(records)
    prices = price_observations(records)
    due: list[tuple[str, dict[str, Any]]] = []
    pending: list[dict[str, Any]] = []
    for name, rows in sorted(versions.items()):
        for result in effective_results(calendar.get(name, ()), now):
            before = [row for row in rows
                      if _aware(row["written_at"]) < result.at]
            if not before:
                continue
            version = before[-1]
            identity = record_id(name, version["version"], result.at)
            if identity in written:
                continue
            deadline = result.at + timedelta(days=SCORE_WINDOW_DAYS)
            seen = [(when, value) for when, value in prices.get(name, ())
                    if result.at < when <= min(now, deadline)]
            price = min(seen) if seen else None
            successor = next((row for row in rows
                              if result.at < _aware(row["written_at"]) <= now),
                             None)
            waiting = [label for label, missing in (
                ("a post-results price", price is None),
                ("a thesis version written after the results",
                 successor is None)) if missing]
            if waiting and now < deadline:
                pending.append({
                    "symbol": name, "version_id": version.get("version_id"),
                    "results": f"{result.at.date().isoformat()} "
                               f"{result.source}",
                    "waiting_for": waiting,
                    "write_by": _iso(deadline)})
                continue
            scenarios = _map(version.get("scenarios"))
            bands = {key: _number(_map(scenarios.get(key)).get("price"))
                     for key in SCENARIOS}
            value = price[1] if price else None
            base = bands.get("base")
            due.append((identity, {
                "schema_version": SCHEMA_VERSION,
                "symbol": name,
                "version_id": version.get("version_id"),
                "written_at": version.get("written_at"),
                "horizon": version.get("horizon"),
                "results": {"at": _iso(result.at),
                            "date": result.at.date().isoformat(),
                            "source": result.source},
                "price": ({"value": value, "observed_at": _iso(price[0])}
                          if price else None),
                "bands": bands,
                "landed": landed(value, bands),
                "vs_base_pct": (round(100 * (value / base - 1), 1)
                                if value is not None and base else None),
                "drivers": driver_moves(version, successor),
                "successor_version_id": (successor.get("version_id")
                                         if successor else None),
                "scored_at": _iso(now),
            }))
    return {"due": due, "pending": pending[:MAX_PENDING]}


def run_scores(journal: Any, *, now: datetime | None = None) -> list[str]:
    """Append every due score once; returns the record ids written."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    from .thesis_premises import run_unresolvable

    written = run_unresolvable(journal, now=now)
    for identity, payload in evaluate(journal.read(), now=now)["due"]:
        journal.append_idempotent(record_id=identity, record_type=RECORD_TYPE,
                                  agent=AGENT, payload=payload)
        written.append(identity)
    return written


def pass_enabled(executor_origin: str | None, *, canonical_journal: bool,
                 environ: Mapping[str, str] | None = None) -> bool:
    """Off under replay and tests (env ``0``); on with env ``1``; else only
    for the local primary executor writing its canonical journal."""
    value = _text((environ if environ is not None else os.environ).get(
        ENABLE_ENV)).casefold()
    if value in _DISABLED:
        return False
    if value in _ENABLED:
        return True
    return executor_origin == "local_primary" and canonical_journal


def run_executor_pass(journal: Any, *, executor_origin: str | None,
                      canonical_journal: bool,
                      environ: Mapping[str, str] | None = None,
                      now: datetime | None = None) -> list[str] | None:
    """The executor's entry point: gated, never fatal."""
    if not pass_enabled(executor_origin, canonical_journal=canonical_journal,
                        environ=environ):
        return None
    try:
        written = run_scores(journal, now=now)
    except Exception as error:  # noqa: BLE001 - a score never sinks a pass
        print(f"thesis_scores: pass failed ({type(error).__name__}: {error})")
        return None
    if written:
        print(f"thesis_scores: {len(written)} score(s) written")
    return written


def score_line(payload: Mapping[str, Any]) -> str:
    """One line: version, results, where the price landed, driver moves."""
    results = _map(payload.get("results"))
    price = _map(payload.get("price"))
    bands = _map(payload.get("bands"))
    word = _text(payload.get("landed")) or UNKNOWN
    moves: dict[str, int] = {}
    for driver in _list(payload.get("drivers")):
        key = _text(_map(driver).get("moved")) or NOT_REVIEWED
        moves[key] = moves.get(key, 0) + 1
    landed_text = _LANDED_WORDS.get(word, word)
    if price.get("value") is not None:
        landed_text = f"price {price['value']:g} {landed_text}"
    band_text = ", ".join(
        f"{key} {bands[key]:g}" for key in SCENARIOS
        if _number(bands.get(key)) is not None)
    driver_text = ", ".join(
        f"{moves[key]} {key.replace('_', ' ')}"
        for key in (RESTATED, UNCHANGED, NOT_REVIEWED) if moves.get(key))
    return (f"{payload.get('symbol')} {payload.get('version_id')} after "
            f"{results.get('date')} {results.get('source')} results: "
            f"{landed_text}" + (f" ({band_text})" if band_text else "")
            + f"; drivers: {driver_text or 'none named'}"
            + f"; price context only, horizon {payload.get('horizon')} "
              "not scored here")


def summarise(records: Sequence[Any], *, now: datetime) -> dict[str, Any]:
    """FEEDBACK ``decision_ledger.thesis_scores``: the last scores, one
    line each with the record id, and the pending ones."""
    scores = _existing(records)[-MAX_RECENT:]
    recent = [{
        "record_id": record.get("record_id"),
        "symbol": _map(record.get("payload")).get("symbol"),
        "landed": _map(record.get("payload")).get("landed"),
        "line": score_line(_map(record.get("payload"))),
    } for record in reversed(scores)]
    return {
        "count": len(_existing(records)),
        "recent": recent,
        "pending": evaluate(records, now=now)["pending"],
        "what_this_means": WHAT_THIS_MEANS,
    }


__all__ = [
    "AGENT", "ENABLE_ENV", "RECORD_TYPE", "SCORE_WINDOW_DAYS",
    "driver_moves", "evaluate", "landed", "pass_enabled", "record_id",
    "run_executor_pass", "run_scores", "score_line", "summarise",
]
