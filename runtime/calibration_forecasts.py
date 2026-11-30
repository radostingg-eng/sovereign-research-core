"""Fast calibration forecasts (#416, brain review item 9).

LEAP outcomes take years to resolve, so calibration has to come from short
questions the Mac can score within weeks. Everything here is read-side:
nothing is persisted, admission is unchanged and every forecast uses the
existing registration shape.

Resolver-compatible question types (``question_type``), the only ones the
duty asks for and counts:

* ``ibkr_last``: metric ``instrument_price`` (unit currency) with source
  tool ``Interactive Brokers (IBKR)`` and field ``last`` or ``last.price``.
  The host captures the IBKR quote once the target time passes (NEXT_RUN
  due_forecasts lists it) and the Mac resolves it from that frozen capture,
  checking the quote's own timestamp (runtime/forecast_outcomes.py). There
  is no Mac-side daily-close feed (docs/EVALUATION_RECORDS.md: no Stooq or
  Yahoo), so the question is the IBKR last at or after the target time.
  Stocks, ETFs and indexes such as VIX with an IBKR quote qualify.
* ``sec_xbrl``: a frozen ``resolution`` contract the Mac resolver scores
  from SEC companyconcept (runtime/forecast_resolver.py): a us-gaap USD
  entity-wide figure for a quarter or year. EPS (USD per share) and "beat
  consensus" are not resolvable: no resolver reads a consensus.

A forecast is fast when its target is at most 30 days after registration.

FEEDBACK ``forecast_calibration`` (``calibration_summary``):

* ``today``: the US trading day (New York date) and the distinct subjects
  with a fast resolver-compatible forecast registered on it. A subject is
  the forecast's IBKR symbol, else its opportunity's underlying; only one
  forecast per subject per day counts. A duplicate never counts: a forecast
  whose target is within 3 US trading days of a forecast on the same
  subject and metric that was open when it was registered (registered
  earlier, no outcome yet, not superseded). ``duplicates`` names each with
  the open forecast it repeats. Last night's runs re-registered qqzx-flip
  directional forecasts (QKVQ and QZJ lower, p 0.53 to 0.55) a trading day
  apart; they add no calibration information.
* ``subjects``: open opportunities (new to actionable) with a plain symbol,
  the opportunity_id a registration needs, best state and newest first,
  without today's subjects; ``sec_xbrl`` (cik, concept) when an earlier
  frozen contract on the subject names them; ``open_forecast`` when an open
  instrument_price forecast on the subject targets within 3 trading days
  of the suggestion target (an IBKR last suggestion would duplicate it).
* ``base_rates``: per template stratum, the base rate a forecast registered
  now would freeze (runtime/forecast_skill.current_base_rates; 0.5 below 10
  prior outcomes), the reference the Mac scores it against; ``measured``
  is false below 10, where 0.5 is the fallback constant, not a rate. A
  NEXT_RUN suggestion then says NO_MEASURED_BASE_RATE instead of 0.5.
* ``markets`` and ``market_feed``: the newest fresh Mac event-probability
  research_inbox record (worker ``mac-event-probabilities``), absent until
  that feed publishes one: per subject, the mapped market closing soonest
  within 30 days (id, YES probability, snapshot time, close date).
* ``counters``: last 7 and 28 days, registered (all and fast
  resolver-compatible, by registered_at), resolved (calibratable outcomes
  journaled in the window, like goal metric forecasts_resolved), Brier,
  skill vs the frozen base rate and skill vs the market (null below 10).
* ``market_baselines``: a forecast whose benchmark is
  ``event_market_probability`` (unit ratio, source field yes or no, the
  market id as stable_ref) carries the market price frozen at registration.
  It is ``verified`` when a market snapshot (the event-probability records
  still in research_inbox, plus the feed's Mac-local history.jsonl when
  present) at most 48 hours before registration has that price,
  ``mismatch`` when snapshots of the market exist but none has it,
  ``unverifiable`` when none covers it, ``invalid`` when malformed.
  Skill vs market uses verified and unverifiable baselines only.
* ``defer_to_market``: brain/rules/rule-defer-to-market.json. Its condition
  holds when skill vs market is below zero over at least 20 resolved
  forecasts; it is in force only once the operator approves the rule.

NEXT_RUN duty ``calibration_forecasts`` (``attach_calibration_duty``): an
invitation, never a quota (operator 2026-10-28: "it should suggest when it
can suggest, not out of thin air"). On a US trading day its status is
``optional``: never ``due_now``, never ``done``, no daily number to reach;
``registered_today`` is context. It carries at most 3 suggestions from
``subjects`` (names NEXT_RUN puts in front of the
host first, never a subject with ``open_forecast``): the question in one
line, which asks for the base rate and a reason to deviate from it,
opportunity_id, a target time 10:00 New York (US and Xetra both trading) on
the first US trading day at least 7 days out, the direction base rate, and
the subject's market and SEC hint when present. ``not_counted`` lists
today's duplicates.
"""

from __future__ import annotations

from .profile_paths import local_state_dir

import json
import math
import os
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .book_events import canonical_underlying
from .forecast_outcomes import (
    HOST_MEASURED_STRATUM,
    SEC_XBRL_RESOLVER_STRATUM,
    calibration_forecast_outcome_records,
)
from .forecast_skill import (
    BASE_RATE_MIN_PRIOR_RESOLVED,
    FALLBACK_BASE_RATE,
    SKILL_MIN_FORECASTS,
    ScoredForecast,
    current_base_rates,
    scored_forecasts,
)
from .forecasts import _ordered_records, forecast_resolution
from .timestamps import parse_iso_timestamp
from .us_trading_calendar import NEW_YORK, is_trading_day

DUTY_ID = "calibration_forecasts"
DUTY_OPTIONAL = "optional"
MAX_HORIZON_DAYS = 30
SUGGESTION_HORIZON_DAYS = 7
MAX_SUGGESTIONS = 3
MAX_SUBJECTS = 12
DUPLICATE_TRADING_DAYS = 3
MAX_DUPLICATES_SHOWN = 6
TARGET_TIME_NEW_YORK = time(10, 0)
OBSERVATION_WINDOW_SECONDS = 86_400
IBKR_TOOL = "Interactive Brokers (IBKR)"
# The duty's label and each suggestion's question (NEXT_RUN; the host's
# file points to FEEDBACK next_run_guide for both, runtime/next_run_diet.py).
# A suggestion's base_rate below BASE_RATE_MIN_PRIOR_RESOLVED prior
# outcomes: FALLBACK_BASE_RATE is a constant, never published as a rate.
NO_MEASURED_BASE_RATE = "no measured base rate"
DUTY_LABEL = (
    "Calibration, optional: register a fast forecast the Mac can score only "
    "where you hold a stated reason to deviate from the base rate, else skip "
    "it (IBKR last or SEC XBRL, target 5 to 30 days out, one per subject; "
    "FEEDBACK forecast_calibration.templates). One within "
    f"{DUPLICATE_TRADING_DAYS} trading days of an open forecast on the same "
    "subject and metric does not count. Each thesis states the base rate and "
    "your reason to deviate from it")
SUGGESTION_QUESTION = (
    "{subject} IBKR last at or after 10:00 New York on {day} above (up) or "
    "below (down) your live last now; thesis: base_rate and your reason to "
    "deviate from it")
IBKR_LAST_FIELDS = frozenset({"last", "last.price"})
PRICE_METRIC = "instrument_price"
IBKR_LAST = "ibkr_last"
SEC_XBRL = "sec_xbrl"
MARKET_BENCHMARK = "event_market_probability"
MARKET_SIDES = frozenset({"yes", "no"})
MARKET_TOLERANCE = 1e-6
MARKET_MAX_AGE = timedelta(hours=48)
MARKET_STATUSES = ("verified", "unverifiable", "mismatch", "invalid")
MARKET_USABLE = frozenset({"verified", "unverifiable"})
EVENT_FEED_WORKER = "mac-event-probabilities"
EVENT_FEED_ORIGIN = "mac_event_probabilities"
EVENT_HISTORY_ENV = "SOVEREIGN_EVENT_PROBABILITIES_HISTORY"
DEFAULT_EVENT_HISTORY = (
    Path.home() / ".local" / "state" / "sovereign-event-probabilities"
    / "history.jsonl")
DEFER_RULE_ID = "rule-defer-to-market"
DEFER_MIN_RESOLVED = 20
TRAILING_WINDOWS = (("last_7_days", 7), ("last_28_days", 28))
OPEN_STATES = {"actionable": 5, "researching": 4, "watch": 3,
               "screened": 2, "new": 1}
TEMPLATE_STRATA = (
    (IBKR_LAST, "direction", (HOST_MEASURED_STRATUM, "direction", "currency")),
    (IBKR_LAST, "range", (HOST_MEASURED_STRATUM, "range", "currency")),
    (SEC_XBRL, "direction", (SEC_XBRL_RESOLVER_STRATUM, "direction", "currency")),
    (SEC_XBRL, "range", (SEC_XBRL_RESOLVER_STRATUM, "range", "currency")),
)
TEMPLATES = {
    IBKR_LAST: (
        "metric {name instrument_price, unit currency, baseline_value your "
        "live IBKR last now, baseline_observed_at its capture time, source "
        "{tool 'Interactive Brokers (IBKR)', field last.price, instrument_ref "
        "the symbol, stable_ref the IBKR contract}}; horizon {target_at the "
        "suggestion's (10:00 New York on a US trading day 5 to 30 days out), "
        "observation_window_seconds 86400}; expectation direction up or down "
        "(strictly above or below baseline_value) or range {lower_bound, "
        "upper_bound} (inclusive). Stocks, ETFs and indexes such as VIX with "
        "an IBKR quote. Measure it from NEXT_RUN due_forecasts."),
    SEC_XBRL: (
        "SEC FORECASTS resolution on a US filer: a us-gaap USD entity-wide "
        "figure (revenue, net income, operating cash flow) for the quarter "
        "whose 10-Q is due within 30 days, baseline_fact the same quarter a "
        "year earlier, registered before the results are public (8-K item "
        "2.02). Never EPS (USD per share) or beat consensus: no resolver "
        "checks them. resolution {kind sec_xbrl, cik (10 digits), taxonomy "
        "us-gaap, concept, unit USD, currency USD, divisor (1 | 1000 | "
        "1000000 | 1000000000; metric value = SEC value / divisor), period "
        "{start, end} (the exact YYYY-MM-DD dates of the forecast quarter or "
        "year), forms [10-Q] or [10-K] (never /A), baseline_fact {accn, "
        "start, end, value}}, each copied from SEC companyconcept facts; "
        "metric.unit currency, metric.baseline_value = baseline_fact.value / "
        "divisor and range bounds in that scale. The Mac scores it from the "
        "original filing: never submit forecast_outcomes for it."),
    # R8 (#416): the row prompts/host-task.md FORECASTS used to list; every
    # forecast, calibration or not, follows it.
    "registration": (
        "forecast_registrations rows have exactly these keys, plus "
        "resolution for an SEC figure (other or missing keys drop the "
        "forecast): forecast_id, opportunity_id (an existing ledger "
        "opportunity, or one this candidate creates with an opportunity_updates "
        "row from_state null, to_state new, thesis, rationale, revisit null "
        "and research_state with an open question, uncertainty, active "
        "trigger and next_question_id), supersedes_forecast_id (null), "
        "thesis, metric {name, unit (currency | percent | ratio | count | "
        "basis_points), baseline_value, baseline_observed_at, source {tool, "
        "field, instrument_ref, stable_ref}}, horizon {label, target_at (a "
        "time a later run can observe with the same tool and field), "
        "observation_window_seconds (at least 86400)}, expectation {kind "
        "(direction | range), direction (up | down | null), lower_bound, "
        "upper_bound}, confidence_probability, benchmark (null unless "
        "market_benchmark applies), entry_context (null), risk_assumptions, "
        "portfolio_context, invalidation_condition, evidence (finding:<id> "
        "or stage:<id>). An own-price forecast is ibkr_last. Never copy "
        "baseline_age_seconds or resolution_rule from forecast_ledger. "
        "decision.forecast_assessment is {\"status\":\"required\", "
        "\"material_premise\":..., \"rationale\":..., \"forecast_ids\":[...]} "
        "or, with no view worth scoring, {\"status\":\"not_required\", "
        "\"material_premise\":null, \"rationale\":\"<why no view>\", "
        "\"forecast_ids\":[]}."),
    "market_benchmark": (
        "Only when your question is a suggestion market's own event (same "
        "instrument, level and date): cite its id in thesis and set "
        "benchmark {name event_market_probability, unit ratio, baseline_value "
        "its p (1 - p for the NO side), baseline_observed_at its at, source "
        "{tool event_probabilities, field yes|no, instrument_ref its "
        "question, stable_ref its id}}; else benchmark null."),
    "not_resolvable": (
        "Macro prints (CPI, payrolls, Fed decisions), EPS against consensus, "
        "guidance and any figure only a web page reports: the Mac cannot "
        "score them, so they never count toward the duty."),
}
WHAT_THIS_MEANS = (
    "Short forecasts the Mac can score, so calibration is measured within "
    "weeks, not when LEAPs expire. NEXT_RUN duty calibration_forecasts is "
    "optional, never due and never counted against a number: register a "
    "fast (target at most 30 days out) resolver-compatible forecast "
    "(templates: ibkr_last or sec_xbrl) only when you hold a stated reason "
    "to deviate from the base rate; a tilt without one is noise, so skip "
    "it. today counts one per subject per day. base_rates is what each would be scored against; markets is the "
    "Mac event-probability feed per subject. A forecast within 3 trading "
    "days of an open forecast on the same subject and metric is a duplicate "
    "and never counts (today.duplicates). counters and defer_to_market "
    "are computed by the Mac from the journal: never report your own.")


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _aware(value: Any) -> datetime | None:
    parsed = parse_iso_timestamp(value)
    if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _probability(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) and 0 <= number <= 1 else None


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, 6)


# ---------------------------------------------------------------------------
# Question types and subjects
# ---------------------------------------------------------------------------

def question_type(payload: Mapping[str, Any]) -> str | None:
    """``ibkr_last`` or ``sec_xbrl`` when the Mac can score the registered
    forecast, else None."""
    if forecast_resolution(payload) is not None:
        return SEC_XBRL
    metric = _mapping(payload.get("metric"))
    source = _mapping(metric.get("source"))
    if (
        _text(metric.get("name")) == PRICE_METRIC
        and _text(metric.get("unit")) == "currency"
        and _text(source.get("tool")) == IBKR_TOOL
        and _text(source.get("field")) in IBKR_LAST_FIELDS
    ):
        return IBKR_LAST
    return None


def is_fast(payload: Mapping[str, Any]) -> bool:
    """Target after registration and at most ``MAX_HORIZON_DAYS`` later."""
    registered = _aware(payload.get("registered_at"))
    target = _aware(_mapping(payload.get("horizon")).get("target_at"))
    return (
        registered is not None and target is not None
        and registered < target <= registered + timedelta(
            days=MAX_HORIZON_DAYS)
    )


def _latest_opportunities(
    records: Sequence[Mapping[str, Any]],
) -> dict[str, Mapping[str, Any]]:
    latest: dict[str, Mapping[str, Any]] = {}
    for record in _ordered_records(records, "opportunity_event"):
        opportunity_id = _text(record["payload"].get("opportunity_id"))
        if opportunity_id:
            latest[opportunity_id] = record["payload"]
    return latest


def _opportunity_symbol(payload: Mapping[str, Any] | None) -> str | None:
    identity = _mapping(_mapping(payload).get("identity"))
    return canonical_underlying(identity.get("instrument"))


def forecast_subject(
    payload: Mapping[str, Any],
    opportunities: Mapping[str, Mapping[str, Any]],
) -> str:
    """The forecast's IBKR symbol, else its opportunity's underlying, else
    the opportunity id."""
    source = _mapping(_mapping(payload.get("metric")).get("source"))
    symbol = canonical_underlying(source.get("instrument_ref"))
    if symbol and " " not in symbol:
        return symbol
    opportunity_id = _text(payload.get("opportunity_id"))
    return (_opportunity_symbol(opportunities.get(opportunity_id))
            or f"opportunity:{opportunity_id}")


def _registrations(
    records: Sequence[Mapping[str, Any]],
) -> list[tuple[Mapping[str, Any], datetime | None]]:
    return [
        (record["payload"], _aware(record["payload"].get("registered_at")))
        for record in _ordered_records(records, "forecast_registered")
    ]


def _target_day(payload: Mapping[str, Any]) -> date | None:
    target = _aware(_mapping(payload.get("horizon")).get("target_at"))
    return target.astimezone(NEW_YORK).date() if target is not None else None


def trading_days_apart(first: date, second: date) -> int:
    """US trading days after the earlier date up to the later one."""
    day, last = sorted((first, second))
    count = 0
    while day < last:
        day += timedelta(days=1)
        count += is_trading_day(day)
    return count


def _metric_key(payload: Mapping[str, Any]) -> str:
    """The SEC concept for a resolver contract, else the metric name."""
    resolution = forecast_resolution(payload)
    if resolution is not None:
        return "sec:" + _text(resolution.get("concept")).lower()
    return _text(_mapping(payload.get("metric")).get("name")).lower()


def _closed_at(
    records: Sequence[Mapping[str, Any]],
    registrations: Sequence[tuple[Mapping[str, Any], datetime | None]],
) -> dict[str, datetime]:
    """When each forecast stopped being open: its first outcome record, or
    the registration that superseded it."""
    closed: dict[str, datetime] = {}

    def close(forecast_id: str, at: datetime | None) -> None:
        if forecast_id and at is not None and (
                forecast_id not in closed or at < closed[forecast_id]):
            closed[forecast_id] = at

    for record in _ordered_records(records, "forecast_outcome"):
        close(_text(record["payload"].get("forecast_id")),
              _aware(record.get("created_at")))
    for payload, registered in registrations:
        close(_text(payload.get("supersedes_forecast_id")), registered)
    return closed


def _open_forecasts(
    registrations: Sequence[tuple[Mapping[str, Any], datetime | None]],
    opportunities: Mapping[str, Mapping[str, Any]],
    closed: Mapping[str, datetime],
    at: datetime,
    upto: int | None = None,
) -> list[tuple[str, str, str, date]]:
    """(forecast_id, subject, metric key, target day) of each forecast
    registered before ``at`` (among the first ``upto`` registrations) and
    still open at ``at``."""
    rows = []
    for payload, registered in registrations[:upto]:
        forecast_id = _text(payload.get("forecast_id"))
        target = _target_day(payload)
        shut = closed.get(forecast_id)
        if (not forecast_id or target is None or registered is None
                or registered > at or (shut is not None and shut <= at)):
            continue
        rows.append((forecast_id, forecast_subject(payload, opportunities),
                     _metric_key(payload), target))
    return rows


def duplicate_of(
    index: int,
    registrations: Sequence[tuple[Mapping[str, Any], datetime | None]],
    opportunities: Mapping[str, Mapping[str, Any]],
    closed: Mapping[str, datetime],
) -> str | None:
    """The open forecast registration ``index`` repeats: an earlier one on
    the same subject and metric, still open when it was registered, whose
    target is within ``DUPLICATE_TRADING_DAYS`` US trading days of its own."""
    payload, registered = registrations[index]
    target = _target_day(payload)
    if target is None or registered is None:
        return None
    own = _text(payload.get("forecast_id"))
    subject = forecast_subject(payload, opportunities)
    metric = _metric_key(payload)
    for forecast_id, other_subject, other_metric, other_target in (
            _open_forecasts(registrations, opportunities, closed, registered,
                            upto=index)):
        if (forecast_id != own and other_subject == subject
                and other_metric == metric
                and trading_days_apart(target, other_target)
                <= DUPLICATE_TRADING_DAYS):
            return forecast_id
    return None


def _today(
    registrations: Sequence[tuple[Mapping[str, Any], datetime | None]],
    opportunities: Mapping[str, Mapping[str, Any]],
    *,
    now: datetime,
    closed: Mapping[str, datetime] | None = None,
) -> dict[str, Any]:
    day = now.astimezone(NEW_YORK).date()
    subjects: list[str] = []
    forecast_ids: list[str] = []
    duplicates: list[dict[str, str]] = []
    for index, (payload, registered) in enumerate(registrations):
        if (
            registered is None or registered > now
            or registered.astimezone(NEW_YORK).date() != day
            or question_type(payload) is None or not is_fast(payload)
        ):
            continue
        forecast_id = _text(payload.get("forecast_id"))
        repeats = duplicate_of(index, registrations, opportunities,
                               closed or {})
        if repeats is not None:
            duplicates.append({"forecast_id": forecast_id,
                               "duplicates": repeats})
            continue
        forecast_ids.append(forecast_id)
        subject = forecast_subject(payload, opportunities)
        if subject not in subjects:
            subjects.append(subject)
    return {
        "date": day.isoformat(),
        "trading_day": is_trading_day(day),
        "registered": len(subjects),
        "subjects": subjects,
        "forecast_ids": forecast_ids,
        "duplicates": duplicates[-MAX_DUPLICATES_SHOWN:],
    }


def _sec_hints(
    registrations: Sequence[tuple[Mapping[str, Any], datetime | None]],
    opportunities: Mapping[str, Mapping[str, Any]],
) -> dict[str, dict[str, str]]:
    hints: dict[str, dict[str, str]] = {}
    for payload, _registered in registrations:
        resolution = forecast_resolution(payload)
        if resolution is None:
            continue
        hints[forecast_subject(payload, opportunities)] = {
            "cik": _text(resolution.get("cik")),
            "concept": _text(resolution.get("concept")),
        }
    return hints


def _subject_pool(
    opportunities: Mapping[str, Mapping[str, Any]],
    *,
    exclude: Iterable[str],
    sec: Mapping[str, Mapping[str, str]],
    open_forecasts: Sequence[tuple[str, str, str, date]] = (),
    target: date | None = None,
) -> list[dict[str, Any]]:
    excluded = set(exclude)
    best: dict[str, tuple[tuple[int, float], dict[str, Any]]] = {}
    for opportunity_id, payload in opportunities.items():
        state = _text(payload.get("to_state"))
        symbol = _opportunity_symbol(payload)
        if state not in OPEN_STATES or not symbol or symbol in excluded:
            continue
        observed = _aware(payload.get("observed_at"))
        key = (OPEN_STATES[state], observed.timestamp() if observed else 0.0)
        if symbol not in best or key > best[symbol][0]:
            best[symbol] = (key, {
                "subject": symbol, "opportunity_id": opportunity_id,
                "state": state,
            })
    ordered = sorted(
        best.values(), key=lambda item: (-item[0][0], -item[0][1],
                                         item[1]["subject"]))
    near: dict[str, dict[str, str]] = {}
    for forecast_id, subject, metric, day in open_forecasts:
        if (target is not None and metric == PRICE_METRIC
                and subject not in near
                and trading_days_apart(day, target) <= DUPLICATE_TRADING_DAYS):
            near[subject] = {"forecast_id": forecast_id,
                             "target_day": day.isoformat()}
    rows = []
    for _key, row in ordered[:MAX_SUBJECTS]:
        if row["subject"] in sec:
            row["sec_xbrl"] = dict(sec[row["subject"]])
        if row["subject"] in near:
            row["open_forecast"] = near[row["subject"]]
        rows.append(row)
    return rows


def _base_rate_rows(
    records: Sequence[Mapping[str, Any]], *, now: datetime,
) -> list[dict[str, Any]]:
    current = current_base_rates(records, now=now)
    return [
        {
            "template": template, "expectation_kind": kind,
            "stratum": stratum[0],
            "base_rate": _round(current.get(stratum, (FALLBACK_BASE_RATE, 0))[0]),
            "prior_resolved": current.get(stratum, (FALLBACK_BASE_RATE, 0))[1],
            "measured": current.get(stratum, (FALLBACK_BASE_RATE, 0))[1]
            >= BASE_RATE_MIN_PRIOR_RESOLVED,
        }
        for template, kind, stratum in TEMPLATE_STRATA
    ]


# ---------------------------------------------------------------------------
# Event-probability feed (market baseline)
# ---------------------------------------------------------------------------

def _event_records(profile_root: Path | str) -> list[tuple[str, Mapping[str, Any]]]:
    root = Path(profile_root)
    directory = root / "research_inbox" / EVENT_FEED_WORKER
    rows = []
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else ():
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        if (isinstance(record, Mapping)
                and record.get("origin") == EVENT_FEED_ORIGIN
                and record.get("status") == "completed"):
            rows.append((path.relative_to(root).as_posix(), record))
    return rows


def _market_rows(record: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    markets = _mapping(record.get("result")).get("markets")
    return [row for row in markets if isinstance(row, Mapping)] if isinstance(
        markets, list) else []


def _latest_event_record(
    records: Sequence[tuple[str, Mapping[str, Any]]], *, now: datetime,
) -> tuple[str, Mapping[str, Any], datetime] | None:
    best = None
    for path, record in records:
        observed = _aware(record.get("observed_at"))
        expires = _aware(record.get("expires_at"))
        if (observed is None or expires is None or observed > now
                or expires <= now):
            continue
        if best is None or observed > best[2]:
            best = (path, record, observed)
    return best


def _subject_markets(
    latest: tuple[str, Mapping[str, Any], datetime] | None,
    subjects: Iterable[str],
    *,
    now: datetime,
) -> dict[str, dict[str, Any]]:
    """Per subject, the mapped market closing soonest within the horizon."""
    if latest is None:
        return {}
    wanted = set(subjects)
    _path, record, observed = latest
    found: dict[str, tuple[datetime, dict[str, Any]]] = {}
    for row in _market_rows(record):
        market_id = _text(row.get("market_id"))
        probability = _probability(row.get("implied_probability"))
        closes = _aware(row.get("close_time"))
        if (not market_id or probability is None or closes is None
                or not now < closes <= now + timedelta(days=MAX_HORIZON_DAYS)):
            continue
        names = row.get("names") if isinstance(row.get("names"), list) else []
        for raw in names:
            name = canonical_underlying(raw)
            if name not in wanted or (
                    name in found and found[name][0] <= closes):
                continue
            found[name] = (closes, {
                "id": market_id,
                "p": probability,
                "at": _iso(observed),
                "closes": closes.astimezone(NEW_YORK).date().isoformat(),
                "question": _text(row.get("question") or row.get("subject"))[:120],
            })
    return {name: found[name][1] for name in sorted(found)}


def market_snapshots(
    event_records: Sequence[tuple[str, Mapping[str, Any]]],
    history_path: Path | str | None = None,
) -> list[tuple[datetime, dict[str, float]]]:
    """``(fetched_at, {market_id: YES probability})`` from the
    event-probability records and the feed's history.jsonl, oldest first."""
    snapshots: list[tuple[datetime, dict[str, float]]] = []
    for _path, record in event_records:
        at = _aware(record.get("observed_at"))
        markets = {
            _text(row.get("market_id")): probability
            for row in _market_rows(record)
            if _text(row.get("market_id"))
            and (probability := _probability(row.get("implied_probability")))
            is not None
        }
        if at is not None and markets:
            snapshots.append((at, markets))
    if history_path is not None:
        try:
            lines = Path(history_path).read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            lines = []
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            row = _mapping(row)
            at = _aware(row.get("fetched_at"))
            markets = {
                _text(key): probability
                for key, value in _mapping(row.get("markets")).items()
                if (probability := _probability(value)) is not None
            }
            if at is not None and markets:
                snapshots.append((at, markets))
    return sorted(snapshots, key=lambda item: item[0])


def market_prior(
    payload: Mapping[str, Any],
    snapshots: Sequence[tuple[datetime, Mapping[str, float]]],
) -> tuple[str, float | None] | None:
    """``(status, probability)`` of a forecast's event-market benchmark, or
    None when it has none. The probability is for the forecast's own
    question (the NO side is 1 - YES) and is None unless usable."""
    benchmark = payload.get("benchmark")
    if (not isinstance(benchmark, Mapping)
            or benchmark.get("name") != MARKET_BENCHMARK):
        return None
    source = _mapping(benchmark.get("source"))
    side = _text(source.get("field"))
    market_id = _text(source.get("stable_ref"))
    value = _probability(benchmark.get("baseline_value"))
    registered = _aware(payload.get("registered_at"))
    if (benchmark.get("unit") != "ratio" or side not in MARKET_SIDES
            or not market_id or value is None or registered is None):
        return ("invalid", None)
    seen = False
    for at, markets in snapshots:
        if at > registered or registered - at > MARKET_MAX_AGE:
            continue
        yes = markets.get(market_id)
        if yes is None:
            continue
        seen = True
        if abs((yes if side == "yes" else 1 - yes) - value) <= MARKET_TOLERANCE:
            return ("verified", value)
    return ("mismatch", None) if seen else ("unverifiable", value)


# ---------------------------------------------------------------------------
# Counters
# ---------------------------------------------------------------------------

def _outcome_times(records: Sequence[Mapping[str, Any]]) -> dict[str, datetime]:
    times: dict[str, datetime] = {}
    for record in calibration_forecast_outcome_records(records):
        at = _aware(record.get("created_at"))
        forecast_id = _text(_mapping(record.get("payload")).get("forecast_id"))
        if at is not None and forecast_id:
            times.setdefault(forecast_id, at)
    return times


def _mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _scores(
    rows: Sequence[ScoredForecast],
    priors: Mapping[str, float],
) -> dict[str, Any]:
    brier = _mean([(row.probability - row.outcome) ** 2 for row in rows])
    reference = _mean([(row.base_rate - row.outcome) ** 2 for row in rows])
    skill = (
        1 - brier / reference
        if len(rows) >= SKILL_MIN_FORECASTS and reference else None)
    paired = [row for row in rows if row.forecast_id in priors]
    host = _mean([(row.probability - row.outcome) ** 2 for row in paired])
    market = _mean([(priors[row.forecast_id] - row.outcome) ** 2
                    for row in paired])
    return {
        "brier": _round(brier),
        "skill_vs_base_rate": _round(skill),
        "vs_market": {
            "n": len(paired),
            "brier_host": _round(host),
            "brier_market": _round(market),
            "skill": _round(
                1 - host / market
                if len(paired) >= SKILL_MIN_FORECASTS and market else None),
        },
    }


def _counters(
    registrations: Sequence[tuple[Mapping[str, Any], datetime | None]],
    scored: Sequence[ScoredForecast],
    times: Mapping[str, datetime],
    priors: Mapping[str, float],
    *,
    now: datetime,
) -> dict[str, Any]:
    counters = {}
    for label, days in TRAILING_WINDOWS:
        start = now - timedelta(days=days)
        registered = [payload for payload, at in registrations
                      if at is not None and start < at <= now]
        resolved = [row for row in scored
                    if (at := times.get(row.forecast_id)) is not None
                    and start < at <= now]
        counters[label] = {
            "registered": len(registered),
            "registered_fast": sum(
                1 for payload in registered
                if question_type(payload) is not None and is_fast(payload)),
            "resolved": len(resolved),
            **_scores(resolved, priors),
        }
    return counters


def _defer_to_market(
    scored: Sequence[ScoredForecast],
    times: Mapping[str, datetime],
    priors: Mapping[str, float],
    *,
    profile_root: Path | str,
    now: datetime,
) -> dict[str, Any]:
    from .decision_rules import approved_rules, load_rule_context

    rules, states, _warnings = load_rule_context(profile_root)
    if DEFER_RULE_ID not in rules:
        state = "absent"
    elif any(rule["rule_id"] == DEFER_RULE_ID
             for rule in approved_rules(rules, states, now=now)):
        state = "approved"
    else:
        state = _text(_mapping(states.get(DEFER_RULE_ID)).get("state")) or (
            "proposed")
        state = "proposed" if state == "approved" else state
    resolved = [row for row in scored
                if (at := times.get(row.forecast_id)) is not None and at <= now]
    market = _scores(resolved, priors)["vs_market"]
    condition = (
        market["n"] >= DEFER_MIN_RESOLVED
        and market["skill"] is not None and market["skill"] < 0)
    return {
        "rule_id": DEFER_RULE_ID,
        "rule_state": state,
        "min_resolved": DEFER_MIN_RESOLVED,
        "n": market["n"],
        "skill_vs_market": market["skill"],
        "condition_met": condition,
        "in_force": condition and state == "approved",
    }


# ---------------------------------------------------------------------------
# FEEDBACK section
# ---------------------------------------------------------------------------

def default_event_history() -> Path:
    override = os.environ.get(EVENT_HISTORY_ENV, "").strip()
    if override:
        return Path(override).expanduser()
    return local_state_dir(DEFAULT_EVENT_HISTORY.parent) / DEFAULT_EVENT_HISTORY.name


def calibration_summary(
    records: Sequence[Mapping[str, Any]],
    *,
    profile_root: Path | str,
    now: datetime,
    event_history: Path | str | None = None,
) -> dict[str, Any]:
    """FEEDBACK ``forecast_calibration``. A failure is reported in the
    section instead of sinking FEEDBACK."""
    try:
        return _summary(records, profile_root=profile_root,
                        now=now.astimezone(timezone.utc),
                        event_history=event_history)
    except Exception as error:  # noqa: BLE001 - a bad section must not sink FEEDBACK
        return {"error": f"{type(error).__name__}: {error}"[:240],
                "what_this_means": WHAT_THIS_MEANS}


def _summary(
    records: Sequence[Mapping[str, Any]],
    *,
    profile_root: Path | str,
    now: datetime,
    event_history: Path | str | None,
) -> dict[str, Any]:
    opportunities = _latest_opportunities(records)
    registrations = _registrations(records)
    closed = _closed_at(records, registrations)
    today = _today(registrations, opportunities, now=now, closed=closed)
    subjects = _subject_pool(
        opportunities, exclude=today["subjects"],
        sec=_sec_hints(registrations, opportunities),
        open_forecasts=_open_forecasts(
            registrations, opportunities, closed, now),
        target=datetime.fromisoformat(
            suggestion_target(now).replace("Z", "+00:00"))
        .astimezone(NEW_YORK).date())
    event_records = _event_records(profile_root)
    latest = _latest_event_record(event_records, now=now)
    snapshots = market_snapshots(event_records, event_history)
    statuses = dict.fromkeys(MARKET_STATUSES, 0)
    priors: dict[str, float] = {}
    for payload, _registered in registrations:
        found = market_prior(payload, snapshots)
        if found is None:
            continue
        statuses[found[0]] += 1
        if found[0] in MARKET_USABLE and found[1] is not None:
            priors[_text(payload.get("forecast_id"))] = found[1]
    scored = scored_forecasts(records)
    times = _outcome_times(records)
    return {
        "max_horizon_days": MAX_HORIZON_DAYS,
        "today": today,
        "subjects": subjects,
        "base_rates": _base_rate_rows(records, now=now),
        "base_rate_min_prior_resolved": BASE_RATE_MIN_PRIOR_RESOLVED,
        "market_feed": (
            {"record": latest[0], "observed_at": _iso(latest[2]),
             "markets": len(_market_rows(latest[1]))}
            if latest is not None else None),
        "markets": _subject_markets(
            latest, [row["subject"] for row in subjects], now=now),
        "counters": _counters(registrations, scored, times, priors, now=now),
        "market_baselines": statuses,
        "defer_to_market": _defer_to_market(
            scored, times, priors, profile_root=profile_root, now=now),
        "templates": dict(TEMPLATES),
        "what_this_means": WHAT_THIS_MEANS,
    }


# ---------------------------------------------------------------------------
# NEXT_RUN duty
# ---------------------------------------------------------------------------

def _next_trading_day(day: date) -> date:
    while not is_trading_day(day):
        day += timedelta(days=1)
    return day


def suggestion_target(now: datetime) -> str:
    """10:00 New York on the first US trading day at least
    ``SUGGESTION_HORIZON_DAYS`` after today (New York date), in UTC."""
    day = _next_trading_day(
        now.astimezone(NEW_YORK).date() + timedelta(days=SUGGESTION_HORIZON_DAYS))
    return _iso(datetime.combine(day, TARGET_TIME_NEW_YORK, tzinfo=NEW_YORK))


def next_run_names(order: Mapping[str, Any]) -> list[str]:
    """Names NEXT_RUN puts in front of the host, in section order."""
    names: list[str] = []
    rows = [
        *(_mapping(row).get("underlying") for key in (
            "premium_hints", "risk_flags", "roll_queue")
          for row in order.get(key) or ()),
        *(_mapping(row).get("subject") for row in order.get("open_cards") or ()),
        *(_mapping(row).get(key) for row in order.get("candidates") or ()
          for key in ("underlying", "symbol")),
    ]
    for raw in rows:
        name = canonical_underlying(raw)
        if name and name not in names:
            names.append(name)
    return names


def _base_rate(section: Mapping[str, Any], template: str) -> tuple[Any, Any]:
    """(the measured rate, or NO_MEASURED_BASE_RATE below
    BASE_RATE_MIN_PRIOR_RESOLVED prior outcomes, where the scoring
    reference is only FALLBACK_BASE_RATE; the prior outcome count)."""
    for row in section.get("base_rates") or ():
        row = _mapping(row)
        if (row.get("template") == template
                and row.get("expectation_kind") == "direction"):
            prior = row.get("prior_resolved")
            if (isinstance(prior, int) and not isinstance(prior, bool)
                    and prior >= BASE_RATE_MIN_PRIOR_RESOLVED):
                return row.get("base_rate"), prior
            return NO_MEASURED_BASE_RATE, prior if isinstance(prior, int) else 0
    return NO_MEASURED_BASE_RATE, 0


def calibration_duty(
    section: Mapping[str, Any],
    *,
    now: datetime,
    names: Sequence[str] = (),
) -> dict[str, Any] | None:
    """The NEXT_RUN duty from FEEDBACK ``forecast_calibration``; None when
    FEEDBACK has no such section. An invitation: ``optional`` on a US
    trading day whatever was registered, never ``due_now`` or ``done``."""
    if not isinstance(section.get("today"), Mapping):
        return None
    now = now.astimezone(timezone.utc)
    day = now.astimezone(NEW_YORK).date()
    today = _mapping(section.get("today"))
    same_day = today.get("date") == day.isoformat()
    registered = today.get("registered") if same_day else 0
    registered = registered if isinstance(registered, int) else 0
    label = DUTY_LABEL
    if not is_trading_day(day):
        return {
            "id": DUTY_ID, "label": label, "status": "upcoming",
            "due_at": datetime.combine(
                _next_trading_day(day), time(0), tzinfo=NEW_YORK).isoformat(),
        }
    duty: dict[str, Any] = {
        "id": DUTY_ID, "label": label,
        "due_at": datetime.combine(day, time(0), tzinfo=NEW_YORK).isoformat(),
        "status": DUTY_OPTIONAL,
        "registered_today": registered,
    }
    if _mapping(section.get("defer_to_market")).get("in_force") is True:
        duty["defer_to_market"] = (
            f"in force ({DEFER_RULE_ID}): use the market probability")
    duplicates = [dict(_mapping(row)) for row in
                  (today.get("duplicates") or () if same_day else ())]
    if duplicates:
        duty["not_counted"] = duplicates
    done = set(today.get("subjects") or ()) if same_day else set()
    pool = [_mapping(row) for row in section.get("subjects") or ()
            if _text(_mapping(row).get("subject"))
            and _mapping(row).get("subject") not in done
            and not _mapping(row).get("open_forecast")]
    rank = {name: index for index, name in enumerate(names)}
    pool.sort(key=lambda row: rank.get(row.get("subject"), len(rank)))
    markets = _mapping(section.get("markets"))
    target_at = suggestion_target(now)
    base_rate, base_n = _base_rate(section, IBKR_LAST)
    sec_rate, sec_n = _base_rate(section, SEC_XBRL)
    suggestions = []
    for row in pool[:MAX_SUGGESTIONS]:
        subject = row["subject"]
        local_target = datetime.fromisoformat(
            target_at.replace("Z", "+00:00")).astimezone(NEW_YORK)
        suggestion: dict[str, Any] = {
            "subject": subject,
            "question": SUGGESTION_QUESTION.format(
                subject=subject, day=local_target.date().isoformat()),
            "opportunity_id": row.get("opportunity_id"),
            "target_at": target_at,
            "base_rate": base_rate,
            "base_rate_n": base_n,
        }
        sec = _mapping(row.get("sec_xbrl"))
        if sec:
            suggestion["sec_xbrl"] = {**sec, "base_rate": sec_rate,
                                      "base_rate_n": sec_n}
        if isinstance(markets.get(subject), Mapping):
            suggestion["market"] = dict(markets[subject])
        suggestions.append(suggestion)
    duty["suggestions"] = suggestions
    return duty


def attach_calibration_duty(
    order: dict[str, Any],
    section: Any,
    *,
    now: datetime | None = None,
) -> bool:
    """Append duty ``calibration_forecasts`` to a built NEXT_RUN order.
    Never raises: a failure is named in ``omissions``."""
    try:
        duty = calibration_duty(
            _mapping(section),
            now=now or datetime.now(timezone.utc),
            names=next_run_names(order),
        )
    except Exception as error:  # noqa: BLE001 - a bad duty must not sink NEXT_RUN
        order["omissions"] = [
            *order.get("omissions", []),
            f"calibration_forecasts: {type(error).__name__}: {error}"[:240]]
        return False
    if duty is None:
        return False
    order["duties"] = [*order.get("duties", []), duty]
    return True
