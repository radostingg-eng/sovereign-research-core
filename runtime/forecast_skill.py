"""Frozen stratum base rates, Brier skill and event clusters.

Phase 2b slice 3, read-side only: everything here is recomputed from the
journal for each summary and nothing is persisted. Definitions and the
leakage argument are in docs/EVALUATION_RECORDS.md, "Third slice as built".
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, datetime
from typing import Any, Mapping, NamedTuple, Sequence

from .book_events import canonical_underlying
from .forecast_outcomes import (
    calibration_forecast_outcome_records,
    outcome_stratum,
)
from .forecasts import _aware_timestamp
from .integrity import order_chain
from .us_trading_calendar import (
    CALENDAR_ID,
    session_date,
    trading_days_after,
)

BASE_RATE_MIN_PRIOR_RESOLVED = 10
FALLBACK_BASE_RATE = 0.5
SKILL_MIN_FORECASTS = 10
CLUSTER_WINDOW_TRADING_DAYS = 3
_OPTION_TYPES = frozenset({"opt", "fop"})
_OCC_SYMBOL = re.compile(r"^(?P<root>[A-Z0-9.\- ]{1,6}?) ?\d{6}[CP]\d{8}$")


class ScoredForecast(NamedTuple):
    forecast_id: str
    stratum: tuple[str, str, str]
    probability: float
    outcome: int
    base_rate: float
    prior_resolved: int
    invalidated: bool
    underlying: str
    underlying_canonical: bool
    session: date | None
    position: int


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _binary(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value) if value in (0, 1) else None


def _probability(value: Any) -> float | None:
    # Same acceptance as effectiveness.calibration_ledger.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if 0 <= number <= 1 else None


def _journal_order(
    records: Sequence[Mapping[str, Any]],
) -> tuple[list[Mapping[str, Any]], dict[str, int]]:
    ordered, failures = order_chain(records)
    rows = ordered if not failures else list(records)
    positions: dict[str, int] = {}
    for index, record in enumerate(rows):
        record_id = _text(record.get("record_id"))
        if record_id and record_id not in positions:
            positions[record_id] = index
    return rows, positions


def _stratum(
    outcome: Mapping[str, Any],
    forecast: Mapping[str, Any],
) -> tuple[str, str, str]:
    return (
        outcome_stratum(outcome),
        _text(_mapping(forecast.get("expectation")).get("kind")) or "unknown",
        _text(_mapping(forecast.get("metric")).get("unit")) or "unknown",
    )


def _registration_anchor(
    forecast: Mapping[str, Any],
    forecast_record_id: str,
    rows: Sequence[Mapping[str, Any]],
    positions: Mapping[str, int],
) -> int:
    """Journal position of the forecast's cycle receipt (else of its own
    registration record). Only outcomes strictly before it are prior."""
    cycle_id = (
        _text(forecast.get("cycle_id"))
        or _text(_mapping(forecast.get("decision")).get("cycle_id"))
    )
    candidates = []
    receipt = positions.get(f"cycle-receipt:{cycle_id}") if cycle_id else None
    if receipt is not None and rows[receipt].get("record_type") == (
        "cycle_receipt"
    ):
        candidates.append(receipt)
    own = positions.get(forecast_record_id)
    if own is not None:
        candidates.append(own)
    return min(candidates) if candidates else 0


def _prior_outcomes(
    pool: Sequence[tuple[int, datetime | None, int]],
    *,
    anchor: int,
    registered: datetime | None,
) -> tuple[int, int]:
    """(count, hits) of pool outcomes journaled before the anchor AND
    observed at or before the forecast's persisted registration time. An
    unknown time on either side never counts, so a late-admitted cycle cannot
    learn from outcomes measured after its forecast was made."""
    prior = hits = 0
    if registered is None:
        return prior, hits
    for position, observed, value in pool:
        if position >= anchor:
            break
        if observed is not None and observed <= registered:
            prior += 1
            hits += value
    return prior, hits


def _is_option(instrument_type: str) -> bool:
    return instrument_type in _OPTION_TYPES or "option" in instrument_type


def _underlying(
    forecast: Mapping[str, Any],
    by_record: Mapping[str, Mapping[str, Any]],
    by_opportunity: Mapping[str, Mapping[str, Any]],
) -> tuple[str, bool]:
    """Cluster key: the canonical underlying symbol of the forecast's
    opportunity identity, else the exact instrument text, else the
    opportunity, else the forecast itself."""
    opportunity_id = _text(forecast.get("opportunity_id"))
    linked = _text(_mapping(forecast.get("opportunity")).get("record_id"))
    event = by_record.get(linked) or by_opportunity.get(opportunity_id) or {}
    identity = _mapping(_mapping(event).get("identity"))
    instrument = " ".join(_text(identity.get("instrument")).split())
    symbol = canonical_underlying(instrument)
    if symbol is None and _is_option(
        _text(identity.get("instrument_type")).casefold()
    ):
        match = _OCC_SYMBOL.fullmatch(instrument.upper())
        if match is not None:
            symbol = canonical_underlying(match.group("root"))
    if symbol is not None:
        return f"underlying:{symbol}", True
    if instrument:
        return f"instrument:{instrument.casefold()}", False
    if opportunity_id:
        return f"opportunity:{opportunity_id}", False
    return f"forecast:{_text(forecast.get('forecast_id'))}", False


def _session(forecast: Mapping[str, Any]) -> date | None:
    horizon = _mapping(forecast.get("horizon"))
    target = _aware_timestamp(horizon.get("target_at"))
    if target is None:
        return None
    try:
        return session_date(target)
    except (OverflowError, ValueError):
        return None


def scored_forecasts(
    records: Sequence[Mapping[str, Any]],
) -> list[ScoredForecast]:
    """One row per calibratable outcome with a valid probability, in journal
    order, each with the base rate frozen at its registration."""
    rows, positions = _journal_order(records)
    forecasts: dict[str, tuple[Mapping[str, Any], str]] = {}
    by_record: dict[str, Mapping[str, Any]] = {}
    by_opportunity: dict[str, Mapping[str, Any]] = {}
    for record in rows:
        payload = record.get("payload")
        if not isinstance(payload, Mapping):
            continue
        if record.get("record_type") == "forecast_registered":
            forecast_id = _text(payload.get("forecast_id"))
            if forecast_id:
                forecasts[forecast_id] = (
                    payload, _text(record.get("record_id")))
        elif record.get("record_type") == "opportunity_event":
            by_record.setdefault(_text(record.get("record_id")), payload)
            by_opportunity.setdefault(
                _text(payload.get("opportunity_id")), payload)

    resolved = []
    pools: dict[
        tuple[str, str, str], list[tuple[int, datetime | None, int]]
    ] = defaultdict(list)
    for record in calibration_forecast_outcome_records(records):
        outcome = record["payload"]
        position = positions.get(_text(record.get("record_id")))
        known = forecasts.get(_text(outcome.get("forecast_id")))
        value = _binary(outcome.get("resolved_outcome"))
        if position is None or known is None or value is None:
            continue
        key = _stratum(outcome, known[0])
        # observed_at is when the measurement was taken (the host's connector
        # call or the Mac's SEC fetch), the earliest moment the outcome was
        # known; event_at is when the market printed, not when it was known.
        pools[key].append((
            position, _aware_timestamp(outcome.get("observed_at")), value))
        resolved.append((record, known, key, position, value))
    for pool in pools.values():
        pool.sort(key=lambda entry: entry[0])

    scored = []
    for record, (forecast, forecast_record_id), key, position, value in (
        resolved
    ):
        outcome = record["payload"]
        probability = _probability(outcome.get("confidence_probability"))
        if probability is None:
            continue
        prior, hits = _prior_outcomes(
            pools[key],
            anchor=_registration_anchor(
                forecast, forecast_record_id, rows, positions),
            registered=_aware_timestamp(forecast.get("registered_at")),
        )
        base_rate = (
            hits / prior
            if prior >= BASE_RATE_MIN_PRIOR_RESOLVED
            else FALLBACK_BASE_RATE
        )
        underlying, canonical = _underlying(
            forecast, by_record, by_opportunity)
        scored.append(ScoredForecast(
            forecast_id=_text(outcome.get("forecast_id")),
            stratum=key,
            probability=probability,
            outcome=value,
            base_rate=base_rate,
            prior_resolved=prior,
            invalidated=outcome.get("invalidated") is True,
            underlying=underlying,
            underlying_canonical=canonical,
            session=_session(forecast),
            position=position,
        ))
    return scored


def current_base_rates(
    records: Sequence[Mapping[str, Any]],
    *,
    now: datetime,
) -> dict[tuple[str, str, str], tuple[float, int]]:
    """Per stratum, ``(base_rate, prior_resolved)`` a forecast registered at
    ``now`` would freeze if nothing else is journaled before its receipt:
    the resolved-true share of the stratum's calibratable outcomes observed
    by ``now``, ``FALLBACK_BASE_RATE`` below the minimum. A stratum with no
    outcome is absent."""
    rows, positions = _journal_order(records)
    forecasts: dict[str, Mapping[str, Any]] = {}
    for record in rows:
        payload = record.get("payload")
        if (record.get("record_type") == "forecast_registered"
                and isinstance(payload, Mapping)
                and _text(payload.get("forecast_id"))):
            forecasts[_text(payload.get("forecast_id"))] = payload
    counts: dict[tuple[str, str, str], list[int]] = defaultdict(
        lambda: [0, 0])
    for record in calibration_forecast_outcome_records(records):
        outcome = record["payload"]
        known = forecasts.get(_text(outcome.get("forecast_id")))
        value = _binary(outcome.get("resolved_outcome"))
        observed = _aware_timestamp(outcome.get("observed_at"))
        if (positions.get(_text(record.get("record_id"))) is None
                or known is None or value is None
                or observed is None or observed > now):
            continue
        tally = counts[_stratum(outcome, known)]
        tally[0] += 1
        tally[1] += value
    return {
        key: (
            hits / prior if prior >= BASE_RATE_MIN_PRIOR_RESOLVED
            else FALLBACK_BASE_RATE,
            prior,
        )
        for key, (prior, hits) in counts.items()
    }


def frozen_base_rates(
    records: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    return {
        row.forecast_id: {
            "base_rate": row.base_rate,
            "prior_resolved": row.prior_resolved,
        }
        for row in scored_forecasts(records)
    }


def _by_stratum(
    rows: Sequence[ScoredForecast],
) -> list[tuple[tuple[str, str, str], list[ScoredForecast]]]:
    groups: dict[tuple[str, str, str], list[ScoredForecast]] = defaultdict(
        list)
    for row in rows:
        groups[row.stratum].append(row)
    return sorted(groups.items())


def _stratum_fields(key: tuple[str, str, str]) -> dict[str, str]:
    return {"stratum": key[0], "expectation_kind": key[1], "unit": key[2]}


def _brier(rows: Sequence[ScoredForecast]) -> float:
    return sum((row.probability - row.outcome) ** 2 for row in rows) / len(
        rows)


def skill_vs_frozen_base_rate(
    rows: Sequence[ScoredForecast],
) -> dict[str, Any]:
    strata = []
    for key, members in _by_stratum(rows):
        n = len(members)
        brier = _brier(members)
        reference = sum(
            (row.base_rate - row.outcome) ** 2 for row in members) / n
        if n < SKILL_MIN_FORECASTS:
            reason = "n_below_minimum"
        elif reference <= 0:
            reason = "reference_brier_zero"
        else:
            reason = None
        strata.append({
            **_stratum_fields(key),
            "n": n,
            "brier": brier,
            "frozen_base_rate_brier": reference,
            "brier_skill": 1 - brier / reference if reason is None else None,
            "reason": reason,
            "fallback_base_rate_n": sum(
                row.prior_resolved < BASE_RATE_MIN_PRIOR_RESOLVED
                for row in members
            ),
            "invalidated_included": sum(row.invalidated for row in members),
        })
    return {
        "base_rate_min_prior_resolved": BASE_RATE_MIN_PRIOR_RESOLVED,
        "fallback_base_rate": FALLBACK_BASE_RATE,
        "min_forecasts": SKILL_MIN_FORECASTS,
        "strata": strata,
        "what_this_means": (
            "brier_skill = 1 - brier / frozen_base_rate_brier per (source, "
            "kind, unit), invalidated outcomes included. Base rate: "
            "resolved-true share of same-stratum outcomes journaled before "
            "the forecast's cycle receipt and observed by its registration "
            "time, 0.5 below the minimum."
        ),
    }


def _clusters(rows: Sequence[ScoredForecast]) -> list[list[ScoredForecast]]:
    dated: dict[str, list[ScoredForecast]] = defaultdict(list)
    clusters: list[list[ScoredForecast]] = []
    for row in rows:
        if row.session is None:
            clusters.append([row])
        else:
            dated[row.underlying].append(row)
    for underlying in sorted(dated):
        members = sorted(
            dated[underlying],
            key=lambda row: (row.session, row.position, row.forecast_id),
        )
        current = [members[0]]
        for row in members[1:]:
            gap = trading_days_after(
                current[-1].session, row.session,
                cap=CLUSTER_WINDOW_TRADING_DAYS,
            )
            if gap <= CLUSTER_WINDOW_TRADING_DAYS:
                current.append(row)
            else:
                clusters.append(current)
                current = [row]
        clusters.append(current)
    return clusters


def _cluster_weighted(
    clusters: Sequence[Sequence[ScoredForecast]],
    value: Any,
) -> float:
    return sum(
        sum(value(row) for row in cluster) / len(cluster)
        for cluster in clusters
    ) / len(clusters)


def clustered_calibration(
    rows: Sequence[ScoredForecast],
) -> dict[str, Any]:
    strata = []
    for key, members in _by_stratum(rows):
        clusters = _clusters(members)
        strata.append({
            **_stratum_fields(key),
            "n": len(members),
            "effective_n": len(clusters),
            "largest_cluster": max(len(cluster) for cluster in clusters),
            "resolved_true_rate": sum(
                row.outcome for row in members) / len(members),
            "cluster_weighted_resolved_true_rate": _cluster_weighted(
                clusters, lambda row: row.outcome),
            "brier": _brier(members),
            "cluster_weighted_brier": _cluster_weighted(
                clusters,
                lambda row: (row.probability - row.outcome) ** 2,
            ),
            "underlying_fallback_n": sum(
                not row.underlying_canonical for row in members),
            "undated_n": sum(row.session is None for row in members),
        })
    return {
        "window_trading_days": CLUSTER_WINDOW_TRADING_DAYS,
        "calendar": CALENDAR_ID,
        "strata": strata,
        "what_this_means": (
            "One event = same underlying, target dates within "
            "window_trading_days NYSE trading days (single linkage). "
            "effective_n counts events; cluster-weighted values weigh each "
            "event 1."
        ),
    }
