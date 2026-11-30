"""Option payoff calculator for premium and roll cards (#416).

Retrospective 2026-10-28 (E2): the operator rejected every covered call
staged on 10-27 and 10-28. Their cards showed "% above spot" and "yield to
strike", which hide the decision he is actually making: the price he sells
his shares at, how fast that price compounds, the odds the stock finishes
above it, the delta he sells and the upside he gives up. This module puts
that math on every SELL_TO_OPEN and ROLL card. It computes; it never
decides, and it changes no admission.

Pure: standard library only (``math``, ``statistics.NormalDist``), no I/O.
All amounts are per share in the option's currency.

Covered call (a SELL_TO_OPEN call on held shares):
  called-away price (strike plus premium) and its compounded annual rate
  against today's price, breakeven (today's price minus premium), market
  odds of finishing above the strike and above the called-away price, the
  delta sold, and, given thesis scenarios, the thesis odds above the
  called-away price, the expected value per share (premium minus the
  expected payout above the strike, under the thesis lognormal) and the
  upside given up in the bull case (bull band price minus called-away
  price, never below zero).
Cash-secured put (a SELL_TO_OPEN put):
  effective purchase price (strike minus premium), assignment cash per
  contract (strike times the multiplier), the compounded annual yield of
  the premium on the cash reserved (the strike), market odds of assignment
  (finishing below the strike) and of finishing below the effective price,
  the delta sold, and, given thesis scenarios, the expected loss below the
  strike, the expected value per share and the bear-case loss against the
  effective price.
Roll (a ROLL combo: buy to close one leg, sell to open another):
  net credit, the price the shares are sold at (calls: new strike plus net
  credit) or bought at (puts: new strike minus net credit) against the old
  strike, days added, the market odds of assignment before and after, the
  cap (calls) or purchase obligation (puts) the roll extends, and the roll
  weighed against keeping the old option (which accepts assignment) and
  closing it (``roll_alternatives``, #416 R7).
Close (a single-leg BUY_TO_CLOSE, the Mac's "close is best" verdict):
  the price it buys back at, the market odds of assignment it ends, the
  delta bought and, under the thesis, keep and close per share at the
  thesis horizon (``close_out``).

Assumptions, stated once here and in each result's ``basis``:
  * Market odds are risk-neutral odds from the option's implied volatility
    under a lognormal (Black-Scholes) model at expiry: a European
    approximation. Listed US equity options are American; early exercise
    (mostly a deep in-the-money call before an ex-dividend date) can end
    the trade before expiry, which these odds ignore.
  * Volatility: the chain's implied volatility when the read has a valid
    one, else the volatility the premium itself implies
    (runtime/derivative_risk.py).
  * Drift: when the chain gives the option's delta, the odds use the drift
    that delta implies (the broker's own rate and carry), so no rate is
    assumed. Otherwise ``rate`` (default 0, which understates call odds
    and overstates put odds slightly on long expiries).
  * No dividends unless ``dividend_yield`` is supplied; a roll counts
    them only from a sourced, dated record (``Dividends``: the thesis's
    estimate, else a declared record the caller holds; ROLL_ASSUMPTIONS).
  * Expiry is the US close (16:00 New York) of the expiry date; years are
    calendar days over 365.
  * The thesis model: a version's bear, base and bull prices are the
    conditional means of three bands of a distribution at its horizon,
    with the band odds; there is mass above the bull price and below the
    bear price. Every option payout under a thesis (thesis value per
    share, thesis odds, a roll's thesis basis) integrates over the
    lognormal fitted to the bands (``fit_lognormal``: the thesis mean, the
    spread solved from the bull to bear ratio; ``band_error`` the largest
    relative miss of a fitted band mean), never over the three prices as
    point masses, which make far out-of-the-money options look free. The
    lognormal is placed in time from the thesis's writing (its
    volatility) and moved from today's price along the thesis's own drift
    when the expiry is not the horizon (``thesis_price``). A thesis the
    fit cannot read (``fit_lognormal`` returns ``None``: a band without
    odds, or prices that do not rise from bear to bull) gives no thesis
    value ("thesis not fittable"); no other band error is refused, and
    each result reports it. An operator view read as a level conditions
    the price at the option's expiry (``Thesis.given``). Premium is not
    discounted or reinvested.
  * A roll places the same lognormal at both expiries, so the old and
    the new expiry see different prices (ROLL_ASSUMPTIONS).

Thesis scenarios (runtime/theses.payoff_thesis builds them from a
``thesis_version``): ``{"bear": {"p": .., "price": ..}, "base": {...},
"bull": {...}, "version": "...", "written_at": "...", "horizon":
"YYYY-MM-DD", "given": {"direction": "above" | "below", "level": ..}}``
(``given`` optional). ``None`` means "no thesis"; probabilities must sum
to 1 (within 0.01) and prices be positive, else the result says "thesis
unusable" and computes no thesis value. A missing horizon is read as the
option's (a roll's new) expiry.

``payoff_from_evidence`` reads a staged instruction's terms
(runtime/decision_rules.py) and the chain from the run's own IBKR reads
(price snapshots with ``option-midpoint-iv`` and ``option-greeks``, the
underlying's quote, option parameters and option data), so a decision card
can show the result without any new host field; a roll also reads the
optional evidence a run may keep in its instruction (``underlying_quote``,
leg quotes, ``priced_alternatives``) and, with no underlying quote at all,
the spot both legs' prices imply.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from datetime import date, datetime, time, timedelta, timezone
import json
import math
import re
from statistics import NormalDist
from typing import Any, Iterator, Mapping, Sequence
from zoneinfo import ZoneInfo

from .corporate_actions import (
    CorporateAction, contract_problem, load_actions, priced_thesis,
)
from .decision_rules import instruction_legs, parse_leg
from .derivative_risk import derive_derivative_analytics

CALL = "CALL"
PUT = "PUT"
ABOVE = "above"
BELOW = "below"
NO_THESIS = "no thesis"
NOT_FITTABLE = "thesis not fittable"
SCENARIOS = ("bear", "base", "bull")
# Input validation only: rounded scenario odds (0.33 x 3) still sum to 1.
PROBABILITY_TOLERANCE = 0.01
DEFAULT_MULTIPLIER = 100
CENT = Decimal("0.01")
_NEW_YORK = ZoneInfo("America/New_York")
_CLOSE = time(16, 0)
_SECONDS_PER_YEAR = 365 * 86400
_NORMAL = NormalDist()
_SNAPSHOT = "get_price_snapshot"
_OPTION_PARAMETERS = "get_option_parameters"
_OPTION_DATA = "get_option_data"
_CONID = re.compile(r"^\s*([1-9]\d*)(?:@[^@\s/,;]*)?\s*$")
_COMBO_LEG = re.compile(r"([1-9]\d*)(?:@[^@\s/,;]*)?/(-?[1-9]\d*)")


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _positive(value: Any) -> float | None:
    number = _number(value)
    return number if number is not None and number > 0 else None


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _price(value: float | None) -> float | None:
    """Cents, half up on the decimal the value prints as (132.725 is
    132.73, as a person would round it)."""
    if value is None:
        return None
    return float(Decimal(repr(value)).quantize(CENT, rounding=ROUND_HALF_UP))


def _money(value: float) -> str:
    return f"{_price(value):.2f}"


def _pct(value: float | None) -> float | None:
    return None if value is None else round(100.0 * value, 1)


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("as_of_must_be_timezone_aware")
    return value.astimezone(timezone.utc)


def years_to_expiry(expiry: date, as_of: datetime) -> float:
    """Calendar years from ``as_of`` to the US close of ``expiry``."""
    close = datetime.combine(expiry, _CLOSE, _NEW_YORK)
    return (close - _aware(as_of)).total_seconds() / _SECONDS_PER_YEAR


def _days(expiry: date, as_of: datetime) -> int:
    return (expiry - _aware(as_of).astimezone(_NEW_YORK).date()).days


def annual_rate(end: float, start: float, years: float) -> float | None:
    """Compounded annual rate that takes ``start`` to ``end``."""
    if start <= 0 or end <= 0 or years <= 0:
        return None
    return (end / start) ** (1.0 / years) - 1.0


# ---------------------------------------------------------------------------
# The market's distribution at expiry
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Market:
    """Risk-neutral lognormal distribution at one expiry, anchored at one
    option's strike: ``d1`` is that option's Black-Scholes d1."""

    strike: float
    years: float
    vol: float | None
    iv_source: str | None
    d1: float | None
    delta: float | None
    delta_source: str | None
    drift: str | None

    def above(self, level: float) -> float | None:
        """Market odds the underlying finishes above ``level``."""
        if self.vol is None or self.d1 is None or level <= 0:
            return None
        spread = self.vol * math.sqrt(self.years)
        return _NORMAL.cdf(
            self.d1 - spread + math.log(self.strike / level) / spread)

    def below(self, level: float) -> float | None:
        odds = self.above(level)
        return None if odds is None else 1.0 - odds

    def basis(self) -> str:
        if self.vol is None:
            return "no implied volatility: odds unknown"
        return (f"risk-neutral lognormal at expiry (European), IV "
                f"{100 * self.vol:.1f}% ({self.iv_source}), drift from "
                f"{self.drift}")


def _premium_vol(right: str, spot: float, strike: float, years: float,
                 premium: float, rate: float,
                 dividend_yield: float) -> float | None:
    try:
        derived = derive_derivative_analytics(
            {"underlying": spot, "strike": strike, "time_years": years,
             "right": right[0], "implied_vol": None, "bid": premium,
             "ask": premium},
            model="blackscholes", rate=rate, dividend_yield=dividend_yield)
    except (ValueError, ZeroDivisionError, OverflowError):
        return None
    vol = _positive(derived.get("implied_vol"))
    # The solver's bounds mean "no volatility explains this premium".
    return vol if vol is not None and 1e-6 < vol < 9.99 else None


def market(*, right: str, spot: float, strike: float, years: float,
           premium: float | None = None, implied_vol: float | None = None,
           chain_delta: float | None = None, rate: float = 0.0,
           dividend_yield: float = 0.0) -> Market:
    """The distribution one option's chain read (or premium) implies."""
    vol = _positive(implied_vol)
    iv_source = "chain" if vol is not None else None
    if vol is None and premium is not None and premium > 0:
        vol = _premium_vol(right, spot, strike, years, premium, rate,
                           dividend_yield)
        iv_source = "premium" if vol is not None else None
    if vol is None:
        return Market(strike, years, None, None, None, None, None, None)
    carry = math.exp(dividend_yield * years)
    delta = _number(chain_delta)
    scaled = abs(delta) * carry if delta is not None else None
    if scaled is not None and 0.0 < scaled < 1.0:
        d1 = _NORMAL.inv_cdf(scaled)
        if right == PUT:
            d1 = -d1
        signed = abs(delta) if right == CALL else -abs(delta)
        return Market(strike, years, vol, iv_source, d1, signed, "chain",
                      "chain delta")
    spread = vol * math.sqrt(years)
    d1 = (math.log(spot / strike)
          + (rate - dividend_yield + 0.5 * vol * vol) * years) / spread
    discount = math.exp(-dividend_yield * years)
    model_delta = (discount * _NORMAL.cdf(d1) if right == CALL
                   else -discount * _NORMAL.cdf(-d1))
    return Market(strike, years, vol, iv_source, d1, model_delta, "model",
                  f"rate {100 * rate:.1f}%")


# ---------------------------------------------------------------------------
# Thesis scenarios
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Dividends:
    """A sourced, dated dividend record per share, in the option's
    currency: dated payments ``(ex_date, amount)``, else a yearly amount
    per share or a yearly yield on the price, spread evenly (#416 row 97).
    ``source`` cites where it comes from (a thesis version, a draft, a Flex
    record)."""

    source: str
    as_of: str
    payments: tuple[tuple[date, float], ...] = ()
    per_year: float | None = None
    currency: str = ""
    yield_per_year: float | None = None

    def between(self, start: date, end: date,
                spot: float | None = None) -> float:
        """Per-share dividends with an ex-date in ``(start, end]`` (a yield
        is taken on ``spot``; without one it counts nothing)."""
        if end <= start:
            return 0.0
        if self.payments:
            return sum(amount for day, amount in self.payments
                       if start < day <= end)
        yearly = self.per_year
        if yearly is None and self.yield_per_year is not None and spot:
            yearly = self.yield_per_year * spot
        return (yearly or 0.0) * (end - start).days / 365.0

    def dated(self, start: date, end: date) -> list[tuple[date, float]]:
        return [(day, amount) for day, amount in self.payments
                if start < day <= end]

    def label(self) -> str:
        return f"{self.source}, {self.as_of}" if self.as_of else self.source


def read_dividends(value: Any, source: str) -> Dividends | None:
    """A thesis's ``dividend`` (``ex_dates`` ``[{date, per_share}]``,
    ``per_share_per_year`` or ``yield_per_year``, ``currency``,
    ``observed_at``, ``source``) as a record cited as ``source``; ``None``
    when it gives no positive amount or no date it was observed."""
    if not isinstance(value, Mapping):
        return None
    observed = _day(value.get("observed_at"))
    payments = []
    rows = value.get("ex_dates")
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, Mapping):
            continue
        day, amount = _day(row.get("date")), _positive(row.get("per_share"))
        if day is not None and amount is not None:
            payments.append((day, amount))
    per_year = _positive(value.get("per_share_per_year"))
    rate = _positive(value.get("yield_per_year"))
    rate = rate if rate is not None and rate < 1 else None
    if observed is None or (not payments and per_year is None
                            and rate is None):
        return None
    return Dividends(source, observed.isoformat(), tuple(sorted(payments)),
                     per_year, _text(value.get("currency")).upper(), rate)


@dataclass(frozen=True)
class Thesis:
    version: str
    written_at: str
    scenarios: tuple[tuple[str, float, float], ...]
    horizon: date | None = None
    dividend: Dividends | None = None
    # An operator view read as a level: ("above" | "below", level), the
    # price at the option's expiry conditioned on it (``thesis_price``).
    given: tuple[str, float] | None = None

    def label(self) -> str:
        return f"thesis {self.version}" if self.version else "thesis"

    def price(self, name: str) -> float | None:
        return next((price for scenario, _p, price in self.scenarios
                     if scenario == name), None)

    def summary(self) -> dict[str, str]:
        return {"version": self.version, "written_at": self.written_at}


def read_thesis(value: Any) -> tuple[Thesis | None, str]:
    """``(thesis, label)``: label is "no thesis", "thesis unusable: ..." or
    "thesis <version>"."""
    if value is None:
        return None, NO_THESIS
    if not isinstance(value, Mapping):
        return None, "thesis unusable: not a mapping"
    scenarios = []
    for name in SCENARIOS:
        row = value.get(name)
        if not isinstance(row, Mapping):
            return None, f"thesis unusable: no {name} scenario"
        p, price = _number(row.get("p")), _positive(row.get("price"))
        if p is None or not 0.0 <= p <= 1.0:
            return None, f"thesis unusable: {name} p"
        if price is None:
            return None, f"thesis unusable: {name} price"
        scenarios.append((name, p, price))
    total = sum(p for _name, p, _price in scenarios)
    if abs(total - 1.0) > PROBABILITY_TOLERANCE + 1e-9:
        return None, f"thesis unusable: p sums to {_money(total)}"
    version = _text(value.get("version"))
    given = value.get("given")
    condition = None
    if isinstance(given, Mapping):
        direction = _text(given.get("direction")).lower()
        level = _positive(given.get("level"))
        if direction not in (ABOVE, BELOW) or level is None:
            return None, "thesis unusable: given"
        condition = (direction, level)
    thesis = Thesis(version, _text(value.get("written_at")),
                    tuple(scenarios), _day(value.get("horizon")),
                    read_dividends(value.get("dividend"),
                                   f"thesis {version}".strip()), condition)
    return thesis, thesis.label()


def _day(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(_text(value)[:10])
    except ValueError:
        return None


def _instant(value: Any) -> datetime | None:
    text = _text(value)
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _thesis_field(thesis: Thesis | None, label: str) -> Any:
    return thesis.summary() if thesis is not None else label


def thesis_value(right: str, strike: float, premium: float, thesis: Any,
                 *, expiry: date, as_of: datetime,
                 spot: float | None = None) -> float | None:
    """The thesis expected value per share of selling one option at
    ``premium``: the premium minus the expected payout beyond the strike
    (above it for a call, below it for a put) under the thesis lognormal
    at ``expiry`` (``thesis_price``), the ``thesis_ev_per_share`` of
    ``covered_call`` and ``cash_secured_put``; ``None`` without a usable,
    fittable thesis. ``spot`` is needed only when ``expiry`` is not the
    thesis horizon."""
    parsed, _label = read_thesis(thesis)
    if parsed is None:
        return None
    price, _problem = thesis_price(parsed, expiry=expiry, as_of=as_of,
                                   spot=spot)
    if price is None:
        return None
    return premium - price.payout(right, strike)


# ---------------------------------------------------------------------------
# Calculators
# ---------------------------------------------------------------------------

def _odds_text(value: float | None) -> str:
    return "unknown" if value is None else f"{100 * value:.0f}%"


def _delta_text(value: float | None) -> str:
    return "unknown" if value is None else f"{_money(abs(value))}"


def _rate_text(value: float | None, suffix: str) -> str:
    return "" if value is None else f" ({100 * value:.1f}% {suffix})"


def _signed(value: float) -> str:
    return f"{_price(value):+.2f}"


def covered_call(*, spot: float, strike: float, premium: float,
                 expiry: date, as_of: datetime,
                 implied_vol: float | None = None,
                 chain_delta: float | None = None, rate: float = 0.0,
                 dividend_yield: float = 0.0,
                 thesis: Any = None) -> dict[str, Any]:
    """A call sold against held shares (module docstring)."""
    years = years_to_expiry(expiry, as_of)
    if years <= 0:
        raise ValueError("option_expired")
    dist = market(right=CALL, spot=spot, strike=strike, years=years,
                  premium=premium, implied_vol=implied_vol,
                  chain_delta=chain_delta, rate=rate,
                  dividend_yield=dividend_yield)
    called_away = strike + premium
    annual = annual_rate(called_away, spot, years)
    odds_strike = dist.above(strike)
    odds_called = dist.above(called_away)
    parsed, label = read_thesis(thesis)
    result: dict[str, Any] = {
        "kind": "covered_call",
        "expiry": expiry.isoformat(),
        "days": _days(expiry, as_of),
        "spot": _price(spot),
        "strike": _price(strike),
        "premium": _price(premium),
        "called_away_price": _price(called_away),
        "called_away_annual_pct": _pct(annual),
        "breakeven": _price(spot - premium),
        "iv_pct": _pct(dist.vol),
        "delta_sold": _price(abs(dist.delta)) if dist.delta is not None
        else None,
        "delta_source": dist.delta_source,
        "market_odds_above_strike_pct": _pct(odds_strike),
        "market_odds_above_called_away_pct": _pct(odds_called),
        "iv_source": dist.iv_source,
        "basis": dist.basis(),
        "thesis": _thesis_field(parsed, label),
    }
    thesis_text = label
    price, problem = (thesis_price(parsed, expiry=expiry, as_of=as_of,
                                   spot=spot)
                      if parsed is not None else (None, None))
    if problem is not None:
        result["thesis_problem"] = problem
        thesis_text = f"{label}: {problem}, no thesis value"
    if price is not None:
        ev = premium - price.payout(CALL, strike)
        odds = price.above(called_away)
        bull = parsed.price("bull")
        given_up = max(bull - called_away, 0.0) if bull is not None else None
        result.update({
            "thesis_odds_above_called_away_pct": _pct(odds),
            "thesis_ev_per_share": _price(ev),
            "bull_case_upside_given_up": _price(given_up),
            "thesis_band_fit_error_pct": _pct(price.fit.band_error),
        })
        thesis_text = (f"{label}: EV {_signed(ev)} a share, odds above "
                       f"{100 * odds:.0f}%, bull case gives up "
                       f"{_money(given_up)} ({price.words()})")
    result["sentence"] = (
        f"Sells shares at {_money(called_away)}"
        f"{_rate_text(annual, 'a year')}; market odds of finishing above: "
        f"{_odds_text(odds_called)}; delta sold "
        f"{_delta_text(dist.delta)}; {thesis_text}.")
    return result


def cash_secured_put(*, spot: float, strike: float, premium: float,
                     expiry: date, as_of: datetime,
                     implied_vol: float | None = None,
                     chain_delta: float | None = None, rate: float = 0.0,
                     dividend_yield: float = 0.0, thesis: Any = None,
                     multiplier: float = DEFAULT_MULTIPLIER,
                     ) -> dict[str, Any]:
    """A put sold against cash reserved for assignment (module docstring)."""
    years = years_to_expiry(expiry, as_of)
    if years <= 0:
        raise ValueError("option_expired")
    dist = market(right=PUT, spot=spot, strike=strike, years=years,
                  premium=premium, implied_vol=implied_vol,
                  chain_delta=chain_delta, rate=rate,
                  dividend_yield=dividend_yield)
    effective = strike - premium
    annual = annual_rate(strike + premium, strike, years)
    odds_assigned = dist.below(strike)
    parsed, label = read_thesis(thesis)
    result: dict[str, Any] = {
        "kind": "cash_secured_put",
        "expiry": expiry.isoformat(),
        "days": _days(expiry, as_of),
        "spot": _price(spot),
        "strike": _price(strike),
        "premium": _price(premium),
        "effective_purchase_price": _price(effective),
        "assignment_cash_per_contract": _price(strike * multiplier),
        "annual_yield_on_cash_pct": _pct(annual),
        "iv_pct": _pct(dist.vol),
        "delta_sold": _price(abs(dist.delta)) if dist.delta is not None
        else None,
        "delta_source": dist.delta_source,
        "market_odds_assigned_pct": _pct(odds_assigned),
        "market_odds_below_effective_price_pct": _pct(
            dist.below(effective) if effective > 0 else 0.0),
        "iv_source": dist.iv_source,
        "basis": dist.basis(),
        "thesis": _thesis_field(parsed, label),
    }
    thesis_text = label
    price, problem = (thesis_price(parsed, expiry=expiry, as_of=as_of,
                                   spot=spot)
                      if parsed is not None else (None, None))
    if problem is not None:
        result["thesis_problem"] = problem
        thesis_text = f"{label}: {problem}, no thesis value"
    if price is not None:
        loss = price.payout(PUT, strike)
        bear = parsed.price("bear")
        bear_loss = max(effective - bear, 0.0) if bear is not None else None
        result.update({
            "thesis_odds_assigned_pct": _pct(price.below(strike)),
            "thesis_expected_loss_below_strike": _price(loss),
            "thesis_ev_per_share": _price(premium - loss),
            "bear_case_loss_per_share": _price(bear_loss),
            "thesis_band_fit_error_pct": _pct(price.fit.band_error),
        })
        thesis_text = (f"{label}: EV {_signed(premium - loss)} a share, "
                       f"expected loss below strike {_money(loss)} "
                       f"({price.words()})")
    result["sentence"] = (
        f"Buys shares at {_money(effective)} if assigned"
        f"{_rate_text(annual, 'a year on the cash reserved')}; market odds "
        f"of assignment: {_odds_text(odds_assigned)}; delta sold "
        f"{_delta_text(dist.delta)}; {thesis_text}.")
    return result


# ---------------------------------------------------------------------------
# Roll against its alternatives (#416 R7)
# ---------------------------------------------------------------------------

KEEP = "keep"
ROLL = "roll"
CLOSE = "close"
ASSIGN = "assign"
ALTERNATIVES = (KEEP, ROLL, CLOSE, ASSIGN)
# "assign" owns the shares from the old expiry either way: bought at the
# strike when assigned and at the market otherwise. Accepting assignment
# is keeping (the holder decides, the writer only waits), so the market
# purchase is an extra trade nobody asked for (second opinion 2026-10-30):
# shown, never a choice (``_best_other``).
ALTERNATIVE_WORDS = {KEEP: "keep", ROLL: "roll", CLOSE: "close",
                     ASSIGN: "keep and buy if not assigned"}
THESIS_LOGNORMAL = "thesis_lognormal"
MARKET_BASIS = "market"
ROLL_ASSUMPTIONS = (
    "values are expected value per share at the later expiry (the common "
    "horizon), shares owned then valued at that basis's price",
    "keep: the old option to its expiry, assigned when in the money, the "
    "shares held to the horizon",
    "roll: the net credit now and the new option to the new expiry",
    "close: the buy-back paid now",
    "keep and buy if not assigned: the shares owned from the old expiry, "
    "bought at the strike when assigned (in the money) and at the market "
    "price otherwise; shown for reference, never recommended: accepting "
    "assignment is keeping, and the market purchase is an extra trade; an "
    "early assignment (listed options are American, so the holder may "
    "exercise before expiry) buys at the strike sooner",
    "no carry on cash unless a rate is supplied",
    "dividends only from a sourced, dated record (the thesis's dividend "
    "estimate, else a declared record the caller supplies): owned shares "
    "receive those with an ex-date after the old expiry, as cash at the "
    "horizon; the market's forward is the price less the dividends to each "
    "expiry (its drift minus the yield); the thesis's prices are share "
    "prices at its horizon, so its forward already is its drift minus the "
    "yield; without a record no dividend is counted",
    "thesis lognormal: a lognormal fitted to the bands' odds and "
    "conditional means, moved in time from today's price at the thesis's "
    "own drift to its mean at the horizon (one volatility for all dates); "
    "a thesis it cannot fit has no thesis value (no point masses)",
    "market: risk-neutral lognormal at each expiry from that leg's "
    "implied volatility (European), the price carried between expiries by "
    "the forward ratio",
)


def roll_rules(right: str, close_strike: float, open_strike: float,
               credit: float | None, *, as_of: datetime | None = None,
               comparison: bool | None = None) -> str | None:
    """Credit is mandatory. The strike preference is mandatory only before
    operator_view_comparison activation. ``None`` means feasible, not best."""
    if credit is None:
        return "no net credit known"
    if credit < 0:
        return f"debit {_money(-credit)}"
    if comparison is None:
        from .operator_view_comparison import applies
        comparison = applies(as_of)
    worse = (open_strike < close_strike if right == CALL
             else open_strike > close_strike)
    if worse and not comparison:
        return (f"strike {_money(open_strike)} worse than "
                f"{_money(close_strike)}")
    return None


@dataclass(frozen=True)
class LognormalFit:
    """The lognormal behind a thesis's three bands: its mean and log
    standard deviation at the horizon, and the largest relative gap
    between a fitted band conditional mean and the thesis's price."""

    mean: float
    log_sd: float
    band_error: float


def fit_lognormal(thesis: Thesis) -> LognormalFit | None:
    """The lognormal whose mass in each band is the band's odds and whose
    band conditional means best match the thesis's prices: the mean is the
    thesis mean, the spread is solved from the bull to bear ratio. ``None``
    when a band has no odds or the prices do not rise from bear to bull."""
    rows = thesis.scenarios
    total = sum(p for _name, p, _price in rows)
    if len(rows) != 3 or total <= 0:
        return None
    (_n1, p1, c1), (_n2, p2, c2), (_n3, p3, c3) = (
        (name, p / total, price) for name, p, price in rows)
    if min(p1, p2, p3) <= 0 or not c1 < c2 < c3:
        return None
    z1 = _NORMAL.inv_cdf(p1)
    z2 = _NORMAL.inv_cdf(min(p1 + p2, 1.0 - 1e-12))
    mean = p1 * c1 + p2 * c2 + p3 * c3

    def bands(spread: float) -> tuple[float, float, float]:
        low, high = _NORMAL.cdf(z1 - spread), _NORMAL.cdf(z2 - spread)
        return (mean * low / p1, mean * (high - low) / p2,
                mean * (1.0 - high) / p3)

    def ratio(spread: float) -> float:
        bear, _base, bull = bands(spread)
        return bull / bear if bear > 0 else math.inf

    target = c3 / c1
    low, high = 0.0, 10.0
    if ratio(high) < target:
        return None
    for _ in range(200):
        middle = (low + high) / 2.0
        if ratio(middle) < target:
            low = middle
        else:
            high = middle
    spread = (low + high) / 2.0
    fitted = bands(spread)
    error = max(abs(value / price - 1.0)
                for value, price in zip(fitted, (c1, c2, c3)))
    return LognormalFit(mean, spread, error)


@dataclass(frozen=True)
class _Lognormal:
    """A lognormal price at one date: its mean and log standard deviation
    (zero is a sure price)."""

    mean: float
    log_sd: float

    def below(self, level: float) -> float:
        if self.log_sd <= 0:
            return 1.0 if self.mean < level else 0.0
        d2 = ((math.log(self.mean / level) - 0.5 * self.log_sd ** 2)
              / self.log_sd)
        return _NORMAL.cdf(-d2)

    def part_below(self, level: float) -> float:
        """E[S; S < level]."""
        if self.log_sd <= 0:
            return self.mean if self.mean < level else 0.0
        d1 = ((math.log(self.mean / level) + 0.5 * self.log_sd ** 2)
              / self.log_sd)
        return self.mean * _NORMAL.cdf(-d1)

    def quantile(self, odds: float) -> float:
        """The price below which the distribution puts ``odds``."""
        median = self.mean * math.exp(-0.5 * self.log_sd ** 2)
        return median * math.exp(self.log_sd * _NORMAL.inv_cdf(odds))


@dataclass(frozen=True)
class ThesisPrice:
    """The thesis's price at one expiry: the lognormal fitted to its bands
    (``fit_lognormal``), placed in time as the roll valuation places it
    (ROLL_ASSUMPTIONS, thesis lognormal), and, when the thesis carries an
    operator view's level (``Thesis.given``), conditioned on the price
    being above (``floor``) or below (``cap``) it. Option payouts are
    integrals over it, never sums over the three band prices: the bands
    are conditional means, so there is mass beyond the bull and bear
    prices."""

    dist: _Lognormal
    fit: LognormalFit
    floor: float = 0.0
    cap: float = math.inf

    def _below(self, level: float) -> float:
        if level <= 0:
            return 0.0
        return 1.0 if math.isinf(level) else self.dist.below(level)

    def _part(self, level: float) -> float:
        if level <= 0:
            return 0.0
        return (self.dist.mean if math.isinf(level)
                else self.dist.part_below(level))

    def mass(self) -> float:
        return self._below(self.cap) - self._below(self.floor)

    def payout(self, right: str, strike: float) -> float:
        """E[max(S - strike, 0)] (call) or E[max(strike - S, 0)] (put)."""
        low, high = self.floor, self.cap
        if right == CALL:
            start = max(low, strike)
            if start >= high:
                return 0.0
            value = ((self._part(high) - self._part(start))
                     - strike * (self._below(high) - self._below(start)))
        else:
            end = min(high, strike)
            if end <= low:
                return 0.0
            value = (strike * (self._below(end) - self._below(low))
                     - (self._part(end) - self._part(low)))
        return max(value, 0.0) / self.mass()

    def above(self, level: float) -> float:
        start = max(self.floor, level)
        if start >= self.cap:
            return 0.0
        return (self._below(self.cap) - self._below(start)) / self.mass()

    def below(self, level: float) -> float:
        return 1.0 - self.above(level)

    def words(self) -> str:
        return (f"thesis lognormal, band fit error "
                f"{100 * self.fit.band_error:.1f}%")


def thesis_price(thesis: Thesis, *, expiry: date, as_of: datetime,
                 spot: float | None = None
                 ) -> tuple[ThesisPrice | None, str | None]:
    """``(price, None)`` or ``(None, problem)``: the thesis lognormal at
    ``expiry`` seen from ``as_of``. Its log spread grows with the time to
    ``expiry`` at the volatility the fit implies from the thesis's writing
    to its horizon; its mean is the thesis mean at the horizon, moved from
    ``spot`` along the thesis's own drift to any other expiry (so ``spot``
    is needed only then). No point masses: an unfittable thesis has no
    value (``NOT_FITTABLE``)."""
    fit = fit_lognormal(thesis)
    if fit is None:
        return None, NOT_FITTABLE
    years = years_to_expiry(expiry, as_of)
    if years <= 0:
        return None, "option expired"
    horizon = thesis.horizon or expiry
    thesis_years = years_to_expiry(horizon, as_of)
    if thesis_years <= 0:
        return None, f"thesis horizon {horizon.isoformat()} has passed"
    if horizon == expiry:
        mean = fit.mean
    elif spot is not None and spot > 0:
        mean = spot * (fit.mean / spot) ** (years / thesis_years)
    else:
        return None, (f"no stock price to move the thesis from "
                      f"{horizon.isoformat()} to {expiry.isoformat()}")
    written = _instant(thesis.written_at)
    close = datetime.combine(horizon, _CLOSE, _NEW_YORK)
    anchor = written if written is not None and written < close else as_of
    vol = fit.log_sd / math.sqrt(years_to_expiry(horizon, anchor))
    price = ThesisPrice(_Lognormal(mean, vol * math.sqrt(years)), fit)
    if thesis.given is not None:
        direction, level = thesis.given
        price = (ThesisPrice(price.dist, fit, floor=level)
                 if direction == ABOVE
                 else ThesisPrice(price.dist, fit, cap=level))
        # philosophy-mechanic: below this the conditioned distribution is
        # numerically empty; a guard on division, not a judgment.
        if price.mass() <= 1e-9:
            return None, (f"the thesis lognormal puts no weight {direction} "
                          f"{_money(level)}")
    return price, None


def _lognormal_values(right: str, old: _Lognormal, new: _Lognormal, *,
                      close_strike: float, open_strike: float,
                      credit: float, buyback: float | None,
                      carry_now: float, carry_old: float,
                      dividends_after: float) -> dict[str, float | None]:
    growth = new.mean / old.mean
    below = old.below(close_strike)
    part_below = old.part_below(close_strike)
    part_above = old.mean - part_below
    new_below = new.below(open_strike)
    new_part_below = new.part_below(open_strike)
    if right == PUT:
        keep = (growth * part_below + dividends_after * below
                - close_strike * carry_old * below)
        assign = (new.mean + dividends_after
                  - carry_old * (close_strike * below + part_above))
        payout_new = open_strike * new_below - new_part_below
        payout_old = close_strike * below - part_below
        odds_old, odds_new = below, new_below
    else:
        above = 1.0 - below
        keep = -(growth * part_above + dividends_after * above
                 - close_strike * carry_old * above)
        assign = -(new.mean + dividends_after
                   - carry_old * (close_strike * above + part_below))
        payout_new = (new.mean - new_part_below) - open_strike * (
            1.0 - new_below)
        payout_old = part_above - close_strike * above
        odds_old, odds_new = above, 1.0 - new_below
    return {KEEP: keep, ROLL: credit * carry_now - payout_new,
            CLOSE: None if buyback is None else -buyback * carry_now,
            ASSIGN: assign,
            "odds_old": odds_old, "odds_new": odds_new,
            "payout_old": payout_old, "payout_new": payout_new}


def _best_other(values: Mapping[str, float | None]) -> str:
    """The best valued alternative to rolling among keep and close (keep
    includes accepting assignment); on a tie keep (the least action)."""
    order = [name for name in (KEEP, CLOSE) if values[name] is not None]
    return max(order, key=lambda name: (_price(values[name]),
                                        -order.index(name)))


def _basis_block(values: Mapping[str, float | None], **extra: Any
                 ) -> dict[str, Any]:
    other = _best_other(values)
    margin = _price(values[ROLL]) - _price(values[other])
    return {
        **{name: _price(values[name]) for name in ALTERNATIVES},
        "best": ROLL if margin > 0 else other,
        "best_other": other,
        "roll_margin": _price(margin),
        "assignment_odds_before_pct": _pct(values["odds_old"]),
        "assignment_odds_after_pct": _pct(values["odds_new"]),
        "expected_loss_before": _price(values["payout_old"]),
        "expected_loss_after": _price(values["payout_new"]),
        "expected_loss_change": _price(values["payout_new"]
                                       - values["payout_old"]),
        **extra,
    }


def _market_lognormal(dist: Market | None) -> _Lognormal | None:
    if dist is None or dist.vol is None or dist.d1 is None:
        return None
    spread = dist.vol * math.sqrt(max(dist.years, 0.0))
    return _Lognormal(dist.strike * math.exp(dist.d1 * spread
                                             - 0.5 * spread * spread),
                      spread)


def _values_text(block: Mapping[str, Any]) -> str:
    return ", ".join(
        f"{ALTERNATIVE_WORDS[name]} "
        + ("unknown" if block[name] is None else _signed(block[name]))
        for name in ALTERNATIVES)


DIVIDEND_NOT_MODELLED = "dividend not modelled"


def _local_day(as_of: datetime) -> date:
    return _aware(as_of).astimezone(_NEW_YORK).date()


def chosen_dividends(thesis: Any, dividends: Dividends | None
                     ) -> Dividends | None:
    """The record a roll uses: the thesis's own dividend estimate first,
    else ``dividends`` (a declared record the caller holds)."""
    parsed, _label = read_thesis(thesis)
    if parsed is not None and parsed.dividend is not None:
        return parsed.dividend
    return dividends


def leg_dividend_yield(record: Dividends | None, spot: float,
                       as_of: datetime, expiry: date) -> float:
    """The continuous yield that takes the forward to ``expiry`` down by
    the record's dividends to it (``S e^(-q t) = S - D``); 0 without
    one."""
    years = years_to_expiry(expiry, as_of)
    if record is None or years <= 0 or spot <= 0:
        return 0.0
    paid = record.between(_local_day(as_of), expiry, spot)
    if paid <= 0:
        return 0.0
    return -math.log(max(1.0 - paid / spot, 1e-9)) / years


def _european(right: str, spot: float, strike: float, years: float,
              vol: float, rate: float) -> float:
    if years <= 0 or vol <= 0 or spot <= 0:
        return max((spot - strike) if right == CALL else (strike - spot),
                   0.0)
    spread = vol * math.sqrt(years)
    d1 = (math.log(spot / strike) + rate * years + 0.5 * spread * spread
          ) / spread
    d2 = d1 - spread
    discount = math.exp(-rate * years)
    if right == CALL:
        return spot * _NORMAL.cdf(d1) - strike * discount * _NORMAL.cdf(d2)
    return strike * discount * _NORMAL.cdf(-d2) - spot * _NORMAL.cdf(-d1)


def early_exercise(record: Dividends, legs: Sequence[tuple[
        str, float, date, Market | None]], *, spot: float,
        as_of: datetime, rate: float) -> list[str]:
    """Short calls a holder may exercise just before an ex-date: when the
    dividend beats what the call keeps after it, the European put on the
    ex-dividend forward plus the interest on the strike to expiry (``D >
    P + K(1 - e^(-r t))``), with the call in the money at that forward.
    ``legs``: (word, strike, expiry, Market). The values above assume
    European exercise, so each such date is named, never priced."""
    today = _local_day(as_of)
    if not record.payments:
        return ["early exercise before ex-dates not assessed: the dividend "
                "record names no ex-dates"]
    found = []
    for word, strike, expiry, dist in legs:
        for day, amount in record.dated(today, expiry):
            if dist is None or dist.vol is None:
                found.append(f"{word} call: early exercise before "
                             f"{day.isoformat()} not assessed (no implied "
                             "volatility)")
                continue
            years_to = max((day - today).days / 365.0, 0.0)
            forward = spot * math.exp(rate * years_to) - record.between(
                today, day - timedelta(days=1), spot)
            left = years_to_expiry(expiry, datetime.combine(
                day, _CLOSE, _NEW_YORK))
            keeps = (_european(PUT, forward - amount, strike, left,
                               dist.vol, rate)
                     + strike * (1.0 - math.exp(-rate * left)))
            if forward > strike and amount > keeps:
                found.append(
                    f"{word} call: early exercise likely just before "
                    f"{day.isoformat()} (dividend {_money(amount)} above "
                    f"the {_money(keeps)} the call keeps after it); not in "
                    "these values (European model)")
    return found


def roll_alternatives(
    *, right: str, spot: float, as_of: datetime, net_credit: float,
    buyback: float | None, close_strike: float, close_expiry: date,
    open_strike: float, open_expiry: date, old: Market | None = None,
    new: Market | None = None, rate: float = 0.0, thesis: Any = None,
    dividends: Dividends | None = None, dividend_flag: str | None = None,
    comparison: bool | None = None,
) -> dict[str, Any]:
    """A roll against keeping the old option, closing it and accepting
    assignment, under the thesis (its lognormal fit and its bands) and the
    market (each leg's ``Market``), as expected value per share at the
    later expiry (ROLL_ASSUMPTIONS). A roll is recommended only when it
    beats the best of the three others under the thesis (the lognormal
    fit when the bands give one, else the bands); with no thesis nothing is
    recommended and only the operator's roll rules and the market speak.

    Dividends (#416 row 97): the thesis's own estimate, else ``dividends``
    (a declared record the caller holds; build ``old`` and ``new`` with
    ``leg_dividend_yield`` so the market's forward carries it). Without
    either, none is counted, and ``dividend_flag`` (the caller's reason,
    e.g. the name paid one in the last year) shows "dividend not
    modelled"."""
    right = right.upper()
    horizon_years = years_to_expiry(open_expiry, as_of)
    old_years = max(years_to_expiry(close_expiry, as_of), 0.0)
    if horizon_years <= 0:
        raise ValueError("option_expired")
    days_added = (open_expiry - close_expiry).days
    record = chosen_dividends(thesis, dividends)
    terms = {
        "close_strike": close_strike, "open_strike": open_strike,
        "credit": net_credit, "buyback": buyback,
        "carry_now": math.exp(rate * horizon_years),
        "carry_old": math.exp(rate * (horizon_years - old_years)),
        "dividends_after": (record.between(close_expiry, open_expiry,
                                           spot)
                            if record is not None else 0.0),
    }
    fails = roll_rules(right, close_strike, open_strike, net_credit,
                       as_of=as_of, comparison=comparison)
    out: dict[str, Any] = {
        "horizon": open_expiry.isoformat(),
        "days_added": days_added,
        "rules": {"met": fails is None, "fails": fails},
        "bases": {},
        "decided_by": None,
        "recommendation": None,
        "roll_margin_per_share": None,
        "assumptions": list(ROLL_ASSUMPTIONS),
        "notes": [],
        "dividend": _dividend_block(record, dividend_flag, as_of,
                                    close_expiry, open_expiry, spot),
    }
    if record is not None and right == CALL:
        out["dividend"]["early_exercise"] = early_exercise(
            record, [("old", close_strike, close_expiry, old),
                     ("new", open_strike, open_expiry, new)],
            spot=spot, as_of=as_of, rate=rate)
    if buyback is None:
        out["notes"].append("no buy-back price: close not valued")
    market_old = _market_lognormal(old) if old_years > 0 else _Lognormal(
        spot, 0.0)
    market_new = _market_lognormal(new)
    if market_old is not None and market_new is not None:
        out["bases"][MARKET_BASIS] = _basis_block(_lognormal_values(
            right, market_old, market_new, **terms))
    parsed, label = read_thesis(thesis)
    out["thesis"] = label
    if parsed is not None:
        horizon = parsed.horizon
        if horizon is None:
            horizon = open_expiry
            out["notes"].append(
                f"the thesis names no horizon: its prices are read at "
                f"{open_expiry.isoformat()}")
        thesis_years = years_to_expiry(horizon, as_of)
        if thesis_years <= 0:
            out["notes"].append(
                f"thesis horizon {horizon.isoformat()} has passed: no "
                "thesis value")
        else:
            def along(price: float, years: float) -> float:
                return spot * (price / spot) ** (years / thesis_years)

            fit = fit_lognormal(parsed)
            if fit is None:
                out["notes"].append(f"{NOT_FITTABLE}: no thesis value")
            elif parsed.given is not None:
                out["notes"].append(
                    "a view level conditions the thesis at one expiry and a "
                    "roll spans two: no thesis value")
            else:
                written = _instant(parsed.written_at)
                anchor = written if written is not None and written < (
                    datetime.combine(horizon, _CLOSE, _NEW_YORK)) else as_of
                vol = fit.log_sd / math.sqrt(years_to_expiry(horizon, anchor))
                out["bases"][THESIS_LOGNORMAL] = _basis_block(
                    _lognormal_values(
                        right,
                        _Lognormal(along(fit.mean, old_years),
                                   vol * math.sqrt(old_years)),
                        _Lognormal(along(fit.mean, horizon_years),
                                   vol * math.sqrt(horizon_years)),
                        **terms),
                    vol_pct=_pct(vol), mean_at_thesis_horizon=_price(
                        fit.mean),
                    band_fit_error_pct=_pct(fit.band_error))
            if horizon != open_expiry and parsed.horizon is not None:
                out["notes"].append(
                    f"thesis horizon {horizon.isoformat()}: its prices are "
                    f"moved to {close_expiry.isoformat()} and "
                    f"{open_expiry.isoformat()} along its own drift")
            if THESIS_LOGNORMAL in out["bases"]:
                block = out["bases"][THESIS_LOGNORMAL]
                out["decided_by"] = THESIS_LOGNORMAL
                out["recommendation"] = block["best"]
                out["roll_margin_per_share"] = block["roll_margin"]
    out["line"] = _alternatives_line(out, right, close_strike, open_strike,
                                     net_credit)
    return out


# Two other readings of a thesis's three scenarios, for a verdict's
# model-uncertainty band (second opinion 2026-10-30: a three-point fit
# flipped QJK 45P to keep and a lower-spread moment fit flipped QXVY to
# roll): point masses at the band prices, and the lognormal with the
# scenarios' own mean and variance. Placed in time as the thesis lognormal
# is (ROLL_ASSUMPTIONS).
OTHER_FITS = ("three-point", "moment")


def other_fit_values(
    *, right: str, spot: float, as_of: datetime, net_credit: float,
    buyback: float | None, close_strike: float, close_expiry: date,
    open_strike: float, open_expiry: date, rate: float = 0.0,
    thesis: Any = None, dividends: Dividends | None = None,
) -> dict[str, dict[str, float | None]]:
    """``{fit: {keep, roll, close}}`` per share at the later expiry under
    each of OTHER_FITS (``roll_alternatives``' terms), empty without a
    usable thesis with a horizon after today."""
    right = right.upper()
    parsed, _label = read_thesis(thesis)
    if parsed is None:
        return {}
    horizon = parsed.horizon or open_expiry
    thesis_years = years_to_expiry(horizon, as_of)
    horizon_years = years_to_expiry(open_expiry, as_of)
    old_years = max(years_to_expiry(close_expiry, as_of), 0.0)
    if thesis_years <= 0 or horizon_years <= 0:
        return {}
    record = chosen_dividends(thesis, dividends)
    terms = {
        "close_strike": close_strike, "open_strike": open_strike,
        "credit": net_credit, "buyback": buyback,
        "carry_now": math.exp(rate * horizon_years),
        "carry_old": math.exp(rate * (horizon_years - old_years)),
        "dividends_after": (record.between(close_expiry, open_expiry, spot)
                            if record is not None else 0.0),
    }

    def along(price: float, years: float) -> float:
        return spot * (price / spot) ** (years / thesis_years)

    keys = (KEEP, ROLL, CLOSE)
    out: dict[str, dict[str, float | None]] = {}
    total = sum(p for _name, p, _price in parsed.scenarios)
    if total <= 0:
        return {}
    points = {key: 0.0 for key in keys}
    for _name, p, price in parsed.scenarios:
        values = _lognormal_values(
            right, _Lognormal(along(price, old_years), 0.0),
            _Lognormal(along(price, horizon_years), 0.0), **terms)
        for key in keys:
            if values[key] is None:
                points[key] = None
            elif points[key] is not None:
                points[key] += p / total * values[key]
    out["three-point"] = points
    mean = sum(p * price for _n, p, price in parsed.scenarios) / total
    variance = sum(p * price ** 2 for _n, p, price
                   in parsed.scenarios) / total - mean ** 2
    if mean > 0 and variance > 0:
        written = _instant(parsed.written_at)
        anchor = written if written is not None and written < (
            datetime.combine(horizon, _CLOSE, _NEW_YORK)) else as_of
        vol = (math.sqrt(math.log(1.0 + variance / mean ** 2))
               / math.sqrt(years_to_expiry(horizon, anchor)))
        values = _lognormal_values(
            right, _Lognormal(along(mean, old_years),
                              vol * math.sqrt(old_years)),
            _Lognormal(along(mean, horizon_years),
                       vol * math.sqrt(horizon_years)), **terms)
        out["moment"] = {key: values[key] for key in keys}
    return out


def _dividend_block(record: Dividends | None, flag: str | None,
                    as_of: datetime, close_expiry: date, open_expiry: date,
                    spot: float) -> dict[str, Any]:
    if record is None:
        return {"modelled": False,
                **({"note": DIVIDEND_NOT_MODELLED, "why": flag}
                   if flag else {})}
    today = _local_day(as_of)
    return {
        "modelled": True, "source": record.source, "as_of": record.as_of,
        "currency": record.currency or None,
        "to_old_expiry": _price(record.between(today, close_expiry, spot)),
        "old_to_new_expiry": _price(record.between(close_expiry,
                                                   open_expiry, spot)),
        "basis": ("dated ex-dates" if record.payments
                  else "yearly amount spread evenly" if record.per_year
                  else "yearly yield on today's price, spread evenly"),
    }


def _dividend_text(block: Mapping[str, Any], horizon: str) -> str | None:
    if not block.get("modelled"):
        return (f"{DIVIDEND_NOT_MODELLED} ({block['why']})"
                if block.get("note") else None)
    text = (f"dividends {_money(block['to_old_expiry'])} a share to the old "
            f"expiry and {_money(block['old_to_new_expiry'])} from it to "
            f"{horizon} ({block['source']}, {block['as_of']})")
    early = block.get("early_exercise") or []
    return text + ("; " + "; ".join(early) if early else "")


def _alternatives_line(out: Mapping[str, Any], right: str,
                       close_strike: float, open_strike: float,
                       credit: float) -> str:
    """The card's one line: the four values under the deciding thesis
    basis and the market, the days added and the change in expected loss
    below (puts) or payout above (calls) the strike."""
    bases = out["bases"]
    market = bases.get(MARKET_BASIS)
    loss_word = ("expected loss below the strike" if right == PUT
                 else "expected payout above the strike")
    head = f"Per share to {out['horizon']}"
    parts = []
    deciding = out.get("decided_by")
    if deciding is not None:
        block = bases[deciding]
        parts.append(f"{head}, thesis lognormal: {_values_text(block)}")
        best = block["best"]
        margin = block["roll_margin"]
        if best == ROLL:
            verdict = (f"roll beats {ALTERNATIVE_WORDS[block['best_other']]}"
                       f" by {_money(margin)}")
        else:
            verdict = (f"{ALTERNATIVE_WORDS[best]} is best, roll "
                       f"{_money(-margin)} behind")
        parts.append(verdict)
        parts.append(f"{loss_word} {_money(block['expected_loss_before'])}"
                     f" to {_money(block['expected_loss_after'])}")
    else:
        thesis = out.get("thesis") or NO_THESIS
        if thesis != NO_THESIS and not thesis.startswith("thesis unusable"):
            thesis += (f" not valued ({NOT_FITTABLE})"
                       if any(note.startswith(NOT_FITTABLE)
                              for note in out["notes"]) else " not valued")
        rules = out["rules"]
        parts.append(f"{head}: {thesis}; rules "
                     + ("met" if rules["met"] else f"fail ({rules['fails']})")
                     + f" (credit {_money(credit)}, strike "
                       f"{_money(close_strike)} to {_money(open_strike)})")
    if market is not None:
        parts.append(f"market: {_values_text(market)}, odds of assignment "
                     f"{_odds_text_pct(market['assignment_odds_before_pct'])}"
                     f" to "
                     f"{_odds_text_pct(market['assignment_odds_after_pct'])}")
    else:
        parts.append("market: no implied volatility")
    parts.append(f"{out['days_added']} days added")
    dividend = _dividend_text(out.get("dividend") or {}, out["horizon"])
    if dividend:
        parts.append(dividend)
    return "; ".join(parts) + "."


def _odds_text_pct(value: float | None) -> str:
    return "unknown" if value is None else f"{value:.0f}%"


def implied_spot(right: str, legs: Sequence[tuple[float, float, float]],
                 rate: float = 0.0, dividend_yield: float = 0.0
                 ) -> tuple[float, float] | None:
    """``(spot, volatility)`` that price two options of one right, each
    ``(strike, years, price)``, at one Black-Scholes volatility: the
    underlying price the legs' own quotes imply when the run read no quote
    of it. ``None`` when the legs do not determine one."""
    legs = sorted(legs, key=lambda leg: leg[1])
    if len(legs) != 2 or any(years <= 0 or price <= 0 or strike <= 0
                             for strike, years, price in legs):
        return None
    (strike_a, years_a, price_a), (strike_b, years_b, price_b) = legs
    if years_a == years_b and strike_a == strike_b:
        return None

    def value(spot: float, strike: float, years: float, vol: float
              ) -> float:
        spread = vol * math.sqrt(years)
        d1 = (math.log(spot / strike) + (rate - dividend_yield) * years
              + 0.5 * spread * spread) / spread
        d2 = d1 - spread
        hold = math.exp(-dividend_yield * years)
        discount = math.exp(-rate * years)
        if right == CALL:
            return (spot * hold * _NORMAL.cdf(d1)
                    - strike * discount * _NORMAL.cdf(d2))
        return (strike * discount * _NORMAL.cdf(-d2)
                - spot * hold * _NORMAL.cdf(-d1))

    def spot_for(vol: float) -> float | None:
        rising = right == CALL
        low, high = 1e-6, strike_a + price_a
        for _ in range(60):
            if (value(high, strike_a, years_a, vol) > price_a) == rising:
                break
            high *= 2.0
        else:
            return None
        if (value(low, strike_a, years_a, vol) > price_a) == rising:
            return None
        for _ in range(200):
            middle = (low + high) / 2.0
            above = value(middle, strike_a, years_a, vol) > price_a
            if above == rising:
                high = middle
            else:
                low = middle
        return (low + high) / 2.0

    def gap(vol: float) -> float | None:
        spot = spot_for(vol)
        return None if spot is None else (
            value(spot, strike_b, years_b, vol) - price_b)

    low, high = 0.01, 5.0
    gap_low, gap_high = gap(low), gap(high)
    if gap_low is None or gap_high is None or gap_low * gap_high > 0:
        return None
    for _ in range(100):
        middle = (low + high) / 2.0
        gap_middle = gap(middle)
        if gap_middle is None:
            return None
        if gap_middle * gap_low > 0:
            low, gap_low = middle, gap_middle
        else:
            high = middle
    vol = (low + high) / 2.0
    spot = spot_for(vol)
    return None if spot is None else (spot, vol)


def implied_roll_spot(
    right: str, close: tuple[float, date, float],
    opening: tuple[float, date, float], *, as_of: datetime,
    rate: float = 0.0, record: Dividends | None = None,
) -> tuple[float, float, str] | None:
    """``(spot, volatility, how)``: ``implied_spot`` on a roll's two legs,
    each ``(strike, expiry, price)``; with a dividend record, solved again
    at the yield its dividends to the new expiry imply (one volatility and
    one yield for both legs)."""
    legs = [(strike, years_to_expiry(expiry, as_of), price)
            for strike, expiry, price in (close, opening)]
    found = implied_spot(right, legs, rate=rate)
    if found is None:
        return None
    dividend = leg_dividend_yield(record, found[0], as_of, opening[1])
    if dividend > 0:
        again = implied_spot(right, legs, rate=rate,
                             dividend_yield=dividend)
        if again is not None:
            return (again[0], again[1],
                    f"one volatility {100 * again[1]:.0f}% for both, "
                    f"dividend yield {100 * dividend:.1f}% from "
                    f"{record.label()}")
    return (found[0], found[1],
            f"one volatility {100 * found[1]:.0f}% for both, "
            + ("zero rate" if rate == 0 else f"rate {100 * rate:.1f}%")
            + ", no dividends")


def roll(*, right: str, spot: float, as_of: datetime, net_credit: float,
         close_strike: float, close_expiry: date, open_strike: float,
         open_expiry: date, close_price: float | None = None,
         open_premium: float | None = None,
         close_iv: float | None = None, close_delta: float | None = None,
         open_iv: float | None = None, open_delta: float | None = None,
         rate: float = 0.0, thesis: Any = None,
         spot_basis: str | None = None, dividends: Dividends | None = None,
         dividend_flag: str | None = None,
         comparison: bool | None = None) -> dict[str, Any]:
    """A combo that buys back one short option and sells another of the same
    right (module docstring), with the roll weighed against keeping,
    closing and accepting assignment (``roll_alternatives``).
    ``net_credit`` is per share; negative is a debit. ``spot_basis`` says
    where a spot that is not an underlying quote came from (e.g. implied
    by the legs' prices); the result then carries it as ``implied_spot``
    and leaves ``spot`` empty. ``dividends``, ``dividend_flag``: as
    ``roll_alternatives``; each leg's market carries the chosen record's
    dividends to its expiry."""
    right = right.upper()
    if right not in (CALL, PUT):
        raise ValueError("right_must_be_CALL_or_PUT")
    open_years = years_to_expiry(open_expiry, as_of)
    if open_years <= 0:
        raise ValueError("option_expired")
    close_years = years_to_expiry(close_expiry, as_of)
    record = chosen_dividends(thesis, dividends)
    common = {"spot": spot, "rate": rate, "right": right}
    new = market(strike=open_strike, years=open_years, premium=open_premium,
                 implied_vol=open_iv, chain_delta=open_delta,
                 dividend_yield=leg_dividend_yield(record, spot, as_of,
                                                   open_expiry), **common)
    old = market(strike=close_strike, years=close_years,
                 premium=close_price, implied_vol=close_iv,
                 chain_delta=close_delta,
                 dividend_yield=leg_dividend_yield(record, spot, as_of,
                                                   close_expiry),
                 **common) if close_years > 0 else None
    if right == CALL:
        new_price = open_strike + net_credit
        old_odds = old.above(close_strike) if old else None
        new_odds = new.above(open_strike)
        annual = annual_rate(new_price, spot, open_years)
        extends = f"cap to {open_expiry.isoformat()} at {_money(new_price)}"
        verb, rate_suffix = "sells", "a year"
    else:
        new_price = open_strike - net_credit
        old_odds = old.below(close_strike) if old else None
        new_odds = new.below(open_strike)
        annual = None
        extends = (f"obligation to buy at {_money(new_price)} to "
                   f"{open_expiry.isoformat()}")
        verb, rate_suffix = "buys", ""
    days_added = (open_expiry - close_expiry).days
    change = (None if old_odds is None or new_odds is None
              else new_odds - old_odds)
    parsed, label = read_thesis(thesis)
    alternatives = roll_alternatives(
        right=right, spot=spot, as_of=as_of, net_credit=net_credit,
        buyback=close_price, close_strike=close_strike,
        close_expiry=close_expiry, open_strike=open_strike,
        open_expiry=open_expiry, old=old, new=new, rate=rate,
        thesis=thesis, dividends=dividends, dividend_flag=dividend_flag,
        comparison=comparison)
    result: dict[str, Any] = {
        "kind": "roll_call" if right == CALL else "roll_put",
        **({"spot": _price(spot)} if spot_basis is None else {
            "spot": None, "implied_spot": _price(spot),
            "spot_basis": spot_basis}),
        "net_credit": _price(net_credit),
        "buyback_price": _price(close_price),
        "open_premium": _price(open_premium),
        "old_strike": _price(close_strike),
        "old_expiry": close_expiry.isoformat(),
        "new_strike": _price(open_strike),
        "new_expiry": open_expiry.isoformat(),
        "days_added": days_added,
        ("new_called_away_price" if right == CALL
         else "new_purchase_price"): _price(new_price),
        **({"new_called_away_annual_pct": _pct(annual)}
           if right == CALL else {}),
        "market_odds_assigned_before_pct": _pct(old_odds),
        "market_odds_assigned_after_pct": _pct(new_odds),
        "odds_change_points": _pct(change),
        "delta_sold": _price(abs(new.delta)) if new.delta is not None
        else None,
        "extends": extends,
        "iv_source": new.iv_source,
        "close_iv_source": old.iv_source if old is not None else None,
        "basis": new.basis(),
        "thesis": _thesis_field(parsed, label),
        "alternatives": alternatives,
        "recommendation": alternatives["recommendation"],
    }
    deciding = alternatives["decided_by"]
    if deciding is not None:
        block = alternatives["bases"][deciding]
        result["thesis_ev_per_share"] = _price(block[ROLL] - block[KEEP])
        result["thesis_roll_margin_per_share"] = block["roll_margin"]
        if right == CALL:
            bull = parsed.price("bull")
            given_up = max(bull - new_price, 0.0) if bull is not None else None
            result["bull_case_upside_given_up"] = _price(given_up)
    flow = (f"{_money(net_credit)} credit" if net_credit >= 0
            else f"{_money(-net_credit)} debit")
    spot_text = ("" if spot_basis is None
                 else f"; spot {_money(spot)} {spot_basis}")
    result["sentence"] = (
        f"Roll for {flow}: {verb} shares at {_money(new_price)} by "
        f"{open_expiry.isoformat()} instead of {_money(close_strike)} by "
        f"{close_expiry.isoformat()} ({days_added} days added"
        f"{'' if annual is None else f', {100 * annual:.1f}% {rate_suffix}'}"
        f"); market odds of assignment {_odds_text(old_odds)} to "
        f"{_odds_text(new_odds)}; delta sold {_delta_text(new.delta)}"
        f"{spot_text}. {alternatives['line']}")
    return result


CLOSE_KINDS = {CALL: "close_call", PUT: "close_put"}
# Keep accepts assignment; "keep and buy if not assigned" is never a
# choice (ALTERNATIVE_WORDS), as in the Mac's verdict.
_CLOSE_CHOICES = (KEEP, CLOSE)


def close_out(*, right: str, spot: float, as_of: datetime, strike: float,
                  expiry: date, price: float, implied_vol: float | None = None,
                  chain_delta: float | None = None, rate: float = 0.0,
                  thesis: Any = None) -> dict[str, Any]:
    """A BUY_TO_CLOSE of one short option at ``price`` a share, weighed
    against keeping it (accepting assignment) under the thesis, per share
    at the thesis horizon: ``roll_alternatives`` with no roll, as the Mac's
    roll verdict values an option it has no roll for
    (runtime/roll_verdicts.py). Without a thesis, or with a horizon not
    after the expiry, nothing is weighed. Computes, never decides."""
    right = right.upper()
    if right not in (CALL, PUT):
            raise ValueError("right_must_be_CALL_or_PUT")
    years = years_to_expiry(expiry, as_of)
    if years <= 0:
            raise ValueError("option_expired")
    old = market(right=right, spot=spot, strike=strike, years=years,
                     premium=price, implied_vol=implied_vol,
                     chain_delta=chain_delta, rate=rate)
    odds = old.below(strike) if right == PUT else old.above(strike)
    parsed, label = read_thesis(thesis)
    result: dict[str, Any] = {
            "kind": CLOSE_KINDS[right], "spot": _price(spot),
            "buy_price": _price(price), "old_strike": _price(strike),
            "old_expiry": expiry.isoformat(),
            "market_odds_assigned_pct": _pct(odds),
            "delta_bought": (_price(abs(old.delta)) if old.delta is not None
                             else None),
            "iv_source": old.iv_source, "basis": old.basis(),
            "thesis": _thesis_field(parsed, label),
            "horizon": None, "values": None, "recommendation": None,
            "close_margin_per_share": None,
    }
    head = (f"Close: buys back the {_money(strike)} {right} of "
                f"{expiry.isoformat()} at {_money(price)} a share; market odds "
                f"of assignment {_odds_text(odds)}; delta bought "
                f"{_delta_text(old.delta)}.")
    horizon = parsed.horizon if parsed is not None else None
    why = (label if parsed is None
               else "the thesis names no horizon" if horizon is None
               else f"thesis horizon {horizon.isoformat()} is not after the "
                    "expiry" if horizon <= expiry else None)
    block: Mapping[str, Any] = {}
    if why is None:
            alternatives = roll_alternatives(
                right=right, spot=spot, as_of=as_of, net_credit=0.0,
                buyback=price, close_strike=strike, close_expiry=expiry,
                open_strike=strike, open_expiry=horizon, old=old, rate=rate,
                thesis=thesis)
            block = alternatives["bases"].get(alternatives["decided_by"]) or {}
            why = None if block else "; ".join(
                alternatives["notes"]) or NOT_FITTABLE
    if not block:
            result["sentence"] = (f"{head} Keep and close not weighed: "
                                  f"{why}.")
            return result
    values = {name: block.get(name) for name in _CLOSE_CHOICES}
    order = [name for name in _CLOSE_CHOICES if values[name] is not None]
    best = max(order, key=lambda name: (values[name], -order.index(name)))
    other = max((name for name in order if name != CLOSE),
                    key=lambda name: (values[name], -order.index(name)))
    margin = _price(values[CLOSE] - values[other])
    result.update({"horizon": horizon.isoformat(), "values": values,
                       "recommendation": best,
                       "close_margin_per_share": margin})
    verdict = (f"close beats {ALTERNATIVE_WORDS[other]} by {_money(margin)}"
                   if best == CLOSE else
                   f"{ALTERNATIVE_WORDS[best]} is best, close "
                   f"{_money(-margin)} behind")
    shown = ", ".join(f"{ALTERNATIVE_WORDS[name]} {_signed(values[name])}"
                          for name in order)
    under = f" under {parsed.version}" if parsed.version else ""
    result["sentence"] = (
            f"{head} Per share to {horizon.isoformat()}{under}, thesis "
            f"lognormal: {shown}; {verdict}.")
    return result


# ---------------------------------------------------------------------------
# Reading the chain from a run's own IBKR reads
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Quote:
    """One IBKR price snapshot: per-share prices, IV as a fraction."""

    bid: float | None = None
    ask: float | None = None
    last: float | None = None
    implied_vol: float | None = None
    delta: float | None = None
    option: bool = False
    # IBKR's top-status word (REALTIME, DELAYED, FROZEN, ...), upper case.
    status: str | None = None

    def price(self) -> float | None:
        if (self.bid is not None and self.ask is not None
                and 0 < self.bid <= self.ask):
            return (self.bid + self.ask) / 2.0
        return self.last


def _mappings(value: Any) -> Iterator[Mapping[str, Any]]:
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, Mapping):
            yield item
            stack.extend(reversed(list(item.values())))
        elif isinstance(item, list):
            stack.extend(reversed(item))


def _call_parts(row: Mapping[str, Any]) -> tuple[str, Mapping[str, Any]]:
    call = row.get("call") if isinstance(row.get("call"), Mapping) else {}
    action = _text(row.get("action") or call.get("action")).lower()
    arguments = row.get("arguments")
    if not isinstance(arguments, Mapping):
        arguments = call.get("arguments")
    return action, arguments if isinstance(arguments, Mapping) else {}


def _result(row: Mapping[str, Any]) -> Any:
    result = row.get("result")
    if isinstance(result, Mapping) and isinstance(result.get("text"), str):
        result = result["text"]
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except ValueError:
            return None
    return result


def _conid(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return ""
    match = _CONID.match(str(value))
    return match.group(1) if match else ""


def _section(result: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    for key in (name, name.replace("-", "_")):
        value = result.get(key)
        if isinstance(value, Mapping):
            return value
    return {}


def parse_snapshot(result: Any) -> Quote | None:
    """A price snapshot's quote; ``None`` when it is not one."""
    if not isinstance(result, Mapping):
        return None
    quote = _section(result, "bid-ask")
    last = _section(result, "last")
    iv = _section(result, "option-midpoint-iv")
    greeks = _section(result, "option-greeks")
    option = bool(iv or greeks or "option-greeks" in result
                  or "option_greeks" in result)
    vol = _positive(iv.get("annualIv")) if iv.get("isValid") is not False \
        else None
    delta = _number(greeks.get("delta"))
    status = _text(_section(result, "top-status").get("status")).upper()
    return Quote(bid=_positive(quote.get("bid")),
                 ask=_positive(quote.get("ask")),
                 last=_positive(last.get("price")), implied_vol=vol,
                 delta=delta if delta is not None and delta != 0 else None,
                 option=option, status=status or None)


@dataclass
class ChainReads:
    """What one run's IBKR reads say: quotes by conid (the latest read of
    each wins), the underlying conid each option chain read names for an
    option conid, option-parameter underlyings, stock position conids by
    symbol and the tool call ids that read each conid."""

    quotes: dict[str, Quote]
    chain_underlying: dict[str, str]
    parameter_underlyings: set[str]
    stock_conids: dict[str, set[str]]
    call_ids: dict[str, set[str]]


def chain_reads(evidence: Any) -> ChainReads:
    reads = ChainReads({}, {}, set(), {}, {})
    for row in _mappings(evidence):
        positions = row.get("positions")
        if isinstance(positions, list):
            for position in positions:
                if not isinstance(position, Mapping):
                    continue
                asset = _text(position.get("asset_class")).upper()
                conid = _conid(position.get("conid")
                               or position.get("contract_id"))
                symbol = _text(position.get("symbol")).upper()
                if asset in ("STK", "STOCK") and conid and symbol:
                    reads.stock_conids.setdefault(symbol, set()).add(conid)
        action, arguments = _call_parts(row)
        if not action or "result" not in row:
            continue
        if action.endswith(_SNAPSHOT):
            conid = _conid(arguments.get("contract_id")
                           or arguments.get("conid"))
            quote = parse_snapshot(_result(row))
            if conid and quote is not None:
                reads.quotes[conid] = quote
                reads.call_ids.setdefault(conid, set()).add(
                    _text(row.get("tool_call_id")).lower())
        elif action.endswith(_OPTION_PARAMETERS):
            conid = _conid(arguments.get("underlying_contract_id"))
            if conid:
                reads.parameter_underlyings.add(conid)
        elif action.endswith(_OPTION_DATA):
            underlying = _conid(_text(arguments.get("expiration_id"))
                                .split("@", 1)[0])
            result = _result(row)
            contracts = (result.get("contracts")
                         if isinstance(result, Mapping) else None)
            if not underlying or not isinstance(contracts, list):
                continue
            for contract in contracts:
                if not isinstance(contract, Mapping):
                    continue
                for key in ("call_contract_id", "put_contract_id"):
                    conid = _conid(contract.get(key))
                    if conid:
                        reads.chain_underlying[conid] = underlying
    return reads


def _symbol_token(symbol: str, call_id: str) -> bool:
    return symbol.lower() in re.split(r"[^a-z0-9.]+", call_id)


def underlying_quote(reads: ChainReads, symbol: str,
                     option_conids: list[str]) -> Quote | None:
    """The underlying's quote: the stock conid the option chain read, the
    stock position, the only option-parameters underlying, or the tool call
    named after the symbol points at, in that order; ``None`` when no
    signal names exactly one quoted stock conid."""
    stocks = {conid for conid, quote in reads.quotes.items()
              if not quote.option and quote.price() is not None}
    symbol = symbol.upper()
    signals = [
        {reads.chain_underlying[conid] for conid in option_conids
         if conid in reads.chain_underlying},
        reads.stock_conids.get(symbol, set()),
        reads.parameter_underlyings
        if len(reads.parameter_underlyings) == 1 else set(),
        {conid for conid, ids in reads.call_ids.items()
         if symbol and any(_symbol_token(symbol, call_id)
                           for call_id in ids)},
    ]
    for signal in signals:
        found = signal & stocks
        if len(found) == 1:
            return reads.quotes[next(iter(found))]
    return None


# ---------------------------------------------------------------------------
# A staged instruction's payoff
# ---------------------------------------------------------------------------

def _unavailable(reason: str) -> dict[str, Any]:
    return {"unavailable": reason,
            "sentence": f"Payoff not computed: {reason}."}


def _combo_conids(contract_id_ex: Any) -> dict[str, str]:
    """``{"BUY": conid, "SELL": conid}`` of a two-leg combo
    ("0;;;<buy>/1,<sell>/-1")."""
    text = _text(contract_id_ex)
    if not text.startswith("0;;;"):
        return {}
    sides: dict[str, str] = {}
    for conid, ratio in _COMBO_LEG.findall(text[4:]):
        sides["BUY" if int(ratio) > 0 else "SELL"] = conid
    return sides


def _option_terms(leg: Mapping[str, Any]) -> bool:
    return (leg.get("right") in (CALL, PUT) and leg.get("strike")
            and leg.get("expiry") is not None)


# Best-effort roll evidence a run may keep in decision.instruction (#416
# R7): the underlying's quote (``underlying_quote``), each leg's quote
# (``bid``, ``ask``, ``implied_vol``, ``delta`` on the leg) and every other
# expiry or strike of the same right it priced for the roll
# (``priced_alternatives``). All optional; a malformed one is ignored.
UNDERLYING_QUOTE_FIELD = "underlying_quote"
PRICED_ALTERNATIVES_FIELD = "priced_alternatives"


def embedded_quote(value: Any) -> Quote | None:
    """The quote a mapping states with ``bid``, ``ask``, ``last``,
    ``implied_vol`` (a fraction) and ``delta``; ``None`` without a price."""
    if not isinstance(value, Mapping):
        return None
    delta = _number(value.get("delta"))
    quote = Quote(bid=_positive(value.get("bid")),
                  ask=_positive(value.get("ask")),
                  last=_positive(value.get("last")),
                  implied_vol=_positive(value.get("implied_vol")),
                  delta=delta if delta else None,
                  option=bool(value.get("right") or value.get("strike")))
    if quote.price() is None and quote.bid is None and quote.ask is None:
        return None
    return quote


@dataclass(frozen=True)
class PricedRoll:
    """Another expiry or strike of the roll's right the run priced."""

    right: str
    strike: float
    expiry: date
    quote: Quote
    contract_id_ex: str


def priced_alternatives(instruction: Mapping[str, Any]) -> list[PricedRoll]:
    """``decision.instruction.priced_alternatives`` rows that parse (right,
    strike, expiry and a bid or ask), in the order given."""
    rows = instruction.get(PRICED_ALTERNATIVES_FIELD)
    out = []
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, Mapping):
            continue
        leg = parse_leg(row)
        quote = embedded_quote(row)
        if not _option_terms(leg) or quote is None:
            continue
        out.append(PricedRoll(leg["right"], float(leg["strike"]),
                              leg["expiry"], quote,
                              _text(row.get("contract_id_ex"))))
    return out


def better_strike(right: str) -> Any:
    """Sort key: a higher call strike or a lower put strike is better for
    the seller (the operator's roll rules)."""
    return (lambda strike: strike) if right == CALL else (
        lambda strike: -strike)


def _roll_legs(instruction: Mapping[str, Any]
               ) -> list[tuple[dict[str, Any], str]] | None:
    """``[(close leg, conid), (open leg, conid)]`` or ``None``; a leg listed
    in ``legs`` carries the quote it states (``embedded_quote``) as
    ``quote``."""
    raw = instruction.get("legs")
    if isinstance(raw, list) and raw:
        parsed = [({**parse_leg(leg), "quote": embedded_quote(leg)},
                   _conid(leg.get("contract_id_ex")
                          or leg.get("contract_id") or leg.get("conid")))
                  for leg in raw if isinstance(leg, Mapping)]
    else:
        combo = _combo_conids(instruction.get("contract_id_ex"))
        parsed = [(leg, combo.get(leg.get("side") or "", ""))
                  for leg in instruction_legs(instruction)]
    close = [item for item in parsed
             if item[0].get("role") == "close" or (
                 item[0].get("role") is None and item[0].get("side") == "BUY")]
    opening = [item for item in parsed
               if item[0].get("role") == "open" or (
                   item[0].get("role") is None
                   and item[0].get("side") == "SELL")]
    if len(close) != 1 or len(opening) != 1:
        return None
    return [close[0], opening[0]]


def _roll_net(instruction: Mapping[str, Any], close_price: float | None,
              open_premium: float | None) -> float | None:
    """The staged net credit: decision.instruction.limit_price is +credit
    (host-task ROLL FORMAT); a negative one that the legs show as a credit
    is IBKR's sign for it (runtime/instruction_run_leniency.py)."""
    limit = _number(instruction.get("limit_price"))
    legs = (open_premium - close_price
            if open_premium is not None and close_price is not None else None)
    if limit is None:
        return legs
    if limit < 0 and legs is not None and legs > 0:
        return abs(limit)
    return limit


def payoff_for_instruction(
    instruction: Mapping[str, Any], reads: ChainReads, *, as_of: datetime,
    thesis: Any = None, rate: float = 0.0, dividend_yield: float = 0.0,
    actions: Sequence[CorporateAction] | None = None,
) -> dict[str, Any] | None:
    """The payoff of a SELL_TO_OPEN, ROLL or BUY_TO_CLOSE instruction from
    one run's reads; ``None`` for any other instruction or one whose option terms (right,
    strike, expiry) do not parse; an ``unavailable`` block when a needed
    price is missing, or when a corporate action (``actions``, default the
    checkout's corporate_actions.json; runtime/corporate_actions.py) reaches
    a leg's expiry with no recorded deliverable: no verdict then, never a
    silent wrong number. A thesis priced across an action is read in
    today's shares; one whose share basis the action leaves unstated is not
    used, and the result says why (``thesis_not_used``)."""
    action = _text(instruction.get("action")).upper().replace(" ", "_")
    symbol = _text(instruction.get("symbol"))
    actions = load_actions() if actions is None else actions
    day = _local_day(as_of)
    multiplier = _positive(instruction.get("multiplier")) or 100.0
    if action == "SELL_TO_OPEN":
        leg = parse_leg(instruction)
        if not _option_terms(leg):
            return None
        problem = contract_problem(actions, symbol, leg["expiry"], day,
                                      multiplier)
        if problem is not None:
            return _unavailable(problem)
        thesis, unused = priced_thesis(actions, symbol, thesis, day)
        conid = _conid(instruction.get("contract_id_ex")
                       or instruction.get("contract_id"))
        quote = reads.quotes.get(conid) if conid else None
        premium = _positive(instruction.get("limit_price")) or (
            quote.price() if quote else None)
        if premium is None:
            return _unavailable("no premium (limit or quote)")
        spot_quote = underlying_quote(reads, symbol, [conid] if conid else [])
        spot = spot_quote.price() if spot_quote else None
        if spot is None:
            return _unavailable(
                f"no {symbol or 'underlying'} quote in this run's reads")
        calculator = covered_call if leg["right"] == CALL else (
            cash_secured_put)
        return _not_used(_with_odds_source(calculator(
            spot=spot, strike=leg["strike"], premium=premium,
            expiry=leg["expiry"], as_of=as_of,
            implied_vol=quote.implied_vol if quote else None,
            chain_delta=quote.delta if quote else None, rate=rate,
            dividend_yield=dividend_yield, thesis=thesis),
            from_read=quote is not None), unused)
    if action == "BUY_TO_CLOSE":
        return _close_payoff(instruction, reads, symbol=symbol, as_of=as_of,
                             thesis=thesis, rate=rate, actions=actions,
                             day=day, multiplier=multiplier)
    if action != "ROLL":
        return None
    legs = _roll_legs(instruction)
    if legs is None:
        return None
    (close, close_id), (opening, open_id) = legs
    if not (_option_terms(close) and _option_terms(opening)
            and close["right"] == opening["right"]):
        return None
    for expiry in (close["expiry"], opening["expiry"]):
        problem = contract_problem(actions, symbol, expiry, day,
                                      multiplier)
        if problem is not None:
            return _unavailable(problem)
    thesis, unused = priced_thesis(actions, symbol, thesis, day)
    close_quote = (reads.quotes.get(close_id) if close_id else None) or (
        close.get("quote"))
    open_quote = (reads.quotes.get(open_id) if open_id else None) or (
        opening.get("quote"))
    close_price = _positive(close.get("limit_price")) or (
        close_quote.ask or close_quote.price() if close_quote else None)
    open_premium = _positive(opening.get("limit_price")) or (
        open_quote.bid or open_quote.price() if open_quote else None)
    net = _roll_net(instruction, close_price, open_premium)
    if net is None:
        return _unavailable("no net credit")
    right = opening["right"]
    spot_quote = underlying_quote(
        reads, symbol, [conid for conid in (close_id, open_id) if conid]
    ) or embedded_quote(instruction.get(UNDERLYING_QUOTE_FIELD))
    spot = spot_quote.price() if spot_quote else None
    spot_basis = None
    if spot is None and close_price is not None and open_premium is not None:
        implied = implied_roll_spot(
            right, (close["strike"], close["expiry"], close_price),
            (opening["strike"], opening["expiry"], open_premium),
            as_of=as_of, rate=rate,
            record=chosen_dividends(thesis, None))
        if implied is not None:
            spot = implied[0]
            spot_basis = (f"implied by the two legs' prices (no "
                          f"{symbol or 'underlying'} quote; {implied[2]})")
    if spot is None:
        return _unavailable(
            f"no {symbol or 'underlying'} quote in this run's reads")
    common = {"right": right, "spot": spot, "as_of": as_of,
              "close_strike": close["strike"],
              "close_expiry": close["expiry"], "close_price": close_price,
              "close_iv": close_quote.implied_vol if close_quote else None,
              "close_delta": close_quote.delta if close_quote else None,
              "rate": rate, "thesis": thesis}
    result = _with_roll_odds_source(
        roll(net_credit=net, open_strike=opening["strike"],
             open_expiry=opening["expiry"], open_premium=open_premium,
             open_iv=open_quote.implied_vol if open_quote else None,
             open_delta=open_quote.delta if open_quote else None,
             spot_basis=spot_basis, **common),
        sold_read=bool(open_id) and open_id in reads.quotes,
        bought_read=bool(close_id) and close_id in reads.quotes)
    others = []
    for other in priced_alternatives(instruction):
        if (other.right != right or other.expiry <= close["expiry"]
                or (other.expiry, other.strike) == (opening["expiry"],
                                                    opening["strike"])):
            continue
        premium = other.quote.bid or other.quote.price()
        credit = (premium - close_price if premium is not None
                  and close_price is not None else None)
        row = {"expiry": other.expiry.isoformat(),
               "strike": _price(other.strike), "credit": _price(credit),
               "fails_rules": roll_rules(right, close["strike"],
                                         other.strike, credit, as_of=as_of)}
        unpriced = contract_problem(actions, symbol, other.expiry, day,
                                       multiplier)
        if unpriced is not None:
            row["not_priced"] = unpriced
        elif credit is not None:
            try:
                valued = roll(net_credit=credit, open_strike=other.strike,
                              open_expiry=other.expiry, open_premium=premium,
                              open_iv=other.quote.implied_vol,
                              open_delta=other.quote.delta, **common)
            except (ValueError, ZeroDivisionError, OverflowError):
                valued = None
            if valued is not None:
                row["recommendation"] = valued["recommendation"]
                row["thesis_roll_margin_per_share"] = valued.get(
                    "thesis_roll_margin_per_share")
        others.append(row)
    if others:
        result["priced_alternatives"] = others
        clause = _priced_clause(right, result, others)
        result["alternatives"]["line"] += " " + clause
        result["sentence"] += " " + clause
    return _not_used(result, unused)


def _close_payoff(instruction: Mapping[str, Any], reads: ChainReads, *,
                  symbol: str, as_of: datetime, thesis: Any, rate: float,
                  actions: Sequence[CorporateAction], day: date,
                  multiplier: float) -> dict[str, Any] | None:
    """``close_out`` of a single-leg BUY_TO_CLOSE from one run's reads: the
    buy at its limit (else the contract's ask), the underlying from the
    reads or the instruction's ``underlying_quote``."""
    leg = parse_leg(instruction)
    if not _option_terms(leg):
        return None
    problem = contract_problem(actions, symbol, leg["expiry"], day,
                               multiplier)
    if problem is not None:
        return _unavailable(problem)
    thesis, unused = priced_thesis(actions, symbol, thesis, day)
    conid = _conid(instruction.get("contract_id_ex")
                   or instruction.get("contract_id"))
    quote = (reads.quotes.get(conid) if conid else None) or embedded_quote(
        instruction)
    price = _positive(instruction.get("limit_price")) or (
        quote.ask or quote.price() if quote else None)
    if price is None:
        return _unavailable("no buy price (limit or quote)")
    spot_quote = underlying_quote(
        reads, symbol, [conid] if conid else []) or embedded_quote(
            instruction.get(UNDERLYING_QUOTE_FIELD))
    spot = spot_quote.price() if spot_quote else None
    if spot is None:
        return _unavailable(
            f"no {symbol or 'underlying'} quote in this run's reads")
    return _not_used(_with_odds_source(close_out(
        right=leg["right"], spot=spot, as_of=as_of,
        strike=float(leg["strike"]), expiry=leg["expiry"], price=price,
        implied_vol=quote.implied_vol if quote else None,
        chain_delta=quote.delta if quote else None, rate=rate,
        thesis=thesis), from_read=bool(conid) and conid in reads.quotes),
        unused)


# Where the volatility behind a payoff's market odds came from
# (``odds_source``): the run's own recorded chain read of the contract (a
# roll: of both legs), a quote the host typed into the instruction, the
# premium's own implied volatility, or none.
ODDS_CHAIN_READ = "chain read"
ODDS_INSTRUCTION = "instruction quote"
ODDS_PREMIUM = "premium"
ODDS_NONE = "none"


def _leg_odds_source(iv_source: Any, from_read: bool) -> str:
    """A calculator's ``chain`` volatility is the chain read's only when
    the quote came from the run's reads."""
    return ((ODDS_CHAIN_READ if from_read else ODDS_INSTRUCTION)
            if iv_source == "chain" else ODDS_PREMIUM
            if iv_source == "premium" else ODDS_NONE)


def _with_odds_source(result: dict[str, Any], *, from_read: bool
                      ) -> dict[str, Any]:
    """``result`` with ``odds_source`` (``_leg_odds_source``)."""
    result["odds_source"] = _leg_odds_source(result.get("iv_source"),
                                             from_read)
    return result


def _with_roll_odds_source(result: dict[str, Any], *, sold_read: bool,
                           bought_read: bool) -> dict[str, Any]:
    """``result`` with each leg's source (``odds_legs``) and
    ``odds_source``: the chain read only when the run read both legs with
    their IV (adversarial round 3: the buy-back's own volatility prices
    the odds before and the assignment the roll ends), else the sold leg's
    fallback, then the bought leg's."""
    legs = {"sold": _leg_odds_source(result.get("iv_source"), sold_read),
            "bought": _leg_odds_source(result.get("close_iv_source"),
                                       bought_read)}
    result["odds_legs"] = legs
    result["odds_source"] = next(
        (source for source in legs.values() if source != ODDS_CHAIN_READ),
        ODDS_CHAIN_READ)
    return result


def _not_used(result: dict[str, Any], why: str | None) -> dict[str, Any]:
    """``result`` saying why the thesis was not used (a corporate action
    left its share basis unstated), when it was not."""
    if why is not None:
        result["thesis_not_used"] = why
        result["sentence"] = f"{result['sentence']} Thesis not used: {why}."
    return result


def _priced_clause(right: str, result: Mapping[str, Any],
                   others: Sequence[Mapping[str, Any]]) -> str:
    """One sentence on the other expiries the run priced: the furthest one
    that meets the operator's roll rules, and its margin over the best
    alternative under the thesis."""
    staged = {"expiry": result["new_expiry"], "strike": result["new_strike"],
              "credit": result["net_credit"],
              "fails_rules": result["alternatives"]["rules"]["fails"],
              "thesis_roll_margin_per_share": result.get(
                  "thesis_roll_margin_per_share")}
    rows = [staged, *[row for row in others if "not_priced" not in row]]
    unpriced = [row["not_priced"] for row in others if "not_priced" in row]
    tail = (f" {len(unpriced)} not priced: {unpriced[0]}." if unpriced
            else "")
    better = better_strike(right)
    qualifying = [row for row in rows if row["fails_rules"] is None]
    if not qualifying:
        return (f"Other expiries priced: {len(others)}; none meets the roll "
                "rules." + tail)
    pick = max(qualifying, key=lambda row: (row["expiry"],
                                            better(row["strike"]),
                                            row["credit"]))
    margin = pick.get("thesis_roll_margin_per_share")
    return (f"Other expiries priced: {len(others)}; furthest meeting the "
            f"rules: {pick['expiry']} {_money(pick['strike'])} at "
            f"{_money(pick['credit'])}"
            + ("" if pick is not staged else " (the staged one)")
            + ("" if margin is None else
               f", thesis margin over the best alternative "
               f"{_signed(margin)}")
            + "." + tail)


def payoff_from_evidence(
    instruction: Any, evidence: Any, *, as_of: datetime,
    thesis: Any = None,
    actions: Sequence[CorporateAction] | None = None,
) -> dict[str, Any] | None:
    """``payoff_for_instruction`` with the chain read from ``evidence`` (a
    decision stage output, or a whole candidate: any nesting of tool
    calls). An expired option or unusable numbers give an ``unavailable``
    block, never an exception."""
    if not isinstance(instruction, Mapping):
        return None
    try:
        return payoff_for_instruction(
            instruction, chain_reads(evidence), as_of=as_of, thesis=thesis,
            actions=actions)
    except (ValueError, ZeroDivisionError, OverflowError) as error:
        return _unavailable(str(error) or type(error).__name__)
