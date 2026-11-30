"""The Mac's roll verdict per due short option (#416).

Operator rule (OPERATOR_PREFERENCES.md, retrospective 2026-10-28): a roll
must beat keeping the option, closing it and accepting assignment, under
the name's thesis; a credit alone is no reason. On 2026-10-29 the 14:55Z
roll census staged QXVY instruction 100 (2027-01-15 35P to 2029-01-19 30P
for a 1.25 credit) on its mechanical gates alone, while the roll valuation
(runtime/option_payoff.roll_alternatives) under thesis:QXVY:v1 put closing
first and the roll behind it. This module gives the census the Mac's
verdict before it stages anything; ``runtime/roll_verdict_gate.py`` is the
admission side (a gated revision, inactive).

Book facts. ``ops.short_options`` writes, after each Flex rebuild, one
PRIVATE sidecar per statement date: ``<flex state dir>/short-options/<statement
date>.json`` (0700/0600, never spooled, journaled or committed), one row per
short option contract of the latest snapshot: symbol, right, strike,
expiry, multiplier, currency, the Flex mark and the underlying's mark per
share, the volatility the mark implies and, for a put, the risk page's
model roll (the lowest strike at the furthest expiry the book holds in its
currency worth the buy-back at that volatility, no skew;
``ops.shortfall_advice.estimate_roll``). No account, quantity or amount.
Version 2 adds, per currency, the ``funding`` rate each row's ``rate`` is
(IBKR's tiered margin loan rate while an assignment would be financed, the
cash credit rate when cash covers it; source and date in its basis) and,
per name, the Mac's Flex ``dividends`` in public terms (declared ones, and
the latest declared amount with its regular frequency, assumed to
continue; version 3: never a count of the payments he received). A
version 2 sidecar, which counted them, is not read. A version 1
sidecar still reads; its lines say funding not checked (no carry), as
does any currency without a funding entry: a published line never reads a
row's own rate (round 5, 2026-10-31). The blended loan
rate is PRIVATE (adversarial round 3, 2026-10-30: with the public tiers
it recovers the assignment cash, and so does any value computed at it):
each funding entry also names its ``public_rate`` (the first tier, or the
credit rate) and its ``public_low`` (the lowest tier). Published lines
depend on public inputs only: valued at the public rate and checked at the
lowest tier, between which any blend lies; an order that changes, or a
close call, at the lowest tier makes the line a close call. Round 4
(2026-10-30): a close call the private blend alone caused, said on
several lines, pinned the blend to a narrow window, so the blend is never
consulted for a published line. ``private_rate_spans`` is DQ2's scan for
such a rate in published text.

Verdict, every pass (``roll_verdicts_summary``, the local primary
executor only, ``runtime.call_coverage.private_state_dir``), for each in-
the-money short option of the feed's current statement date:

* Thesis: the name's current adopted version (journal ``thesis_version``,
  not stale; runtime/theses.py), read on its share basis across corporate
  actions (runtime/corporate_actions.py). None: "no verdict: no thesis".
* Quotes: the newest accepted run, up to now, that quoted options of the
  same right on the name at a later expiry with their terms
  (runtime/passing_strikes.py chain facts): the buy-back at the ask of its
  own quote of the contract, else the Flex mark; the new leg at the bid;
  the underlying from the run, else the Flex mark, else implied by the two
  legs. Every quoted roll that meets the operator's roll rules (zero or a
  credit, a better strike) is valued; the furthest expiry with one comes
  first until operator_view_comparison activation. Then all credit rolls
  are valued and ranked by thesis roll margin, not strike or expiry
  preference. A later listed chain without a credit roll never falls back to
  model terms: it names the checked strikes and the read still needed.
  Without a chain, the sidecar's model roll at zero credit is a read
  target, never order terms.
  Without either, keep, close and assignment are still valued at the
  thesis horizon and the roll is "not priced".
* Valuation: ``option_payoff.roll`` (roll_alternatives: keep, roll and
  close as expected value per share at the later expiry, thesis
  lognormal), with the name's dividends (the thesis's own estimate, else
  the sidecar's record) on the shares owned after an assignment and the
  sidecar's public funding rate on the cash (second opinion 2026-10-30;
  checked at the lowest public tier, above). Keep
  accepts assignment and holds the shares; the valuation's other value,
  "keep and buy if not assigned", buys shares at the market when the
  option expires out of the money, a purchase nobody asked for, and is
  never a verdict. The verdict is the best of keep, roll and close; its
  margin is over the next best.
* Close call: the same three are valued under the thesis's other fits
  (``option_payoff.other_fit_values``: the three band prices as point
  masses, and the lognormal matching their mean and spread). The largest
  change of the margin between those fits and the lognormal is the
  model's uncertainty; a margin within it reads "close call, execution
  terms decide", and the host stages the leading choice only on terms
  better than the verdict's own.

``line`` renders one row in NEXT_RUN words: names, strikes, expiries and
per-share values only. runtime/work_order.py puts the rows of the due
options on the roll_run duty (``mac_verdicts``) and on the queued roll.
"""
from __future__ import annotations

import dataclasses
import json
import math
import os
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .book_events import book_feed_summary, canonical_underlying
from .corporate_actions import CorporateAction, contract_problem, load_actions
from .corporate_actions import priced_thesis
from .option_payoff import (
    CALL, CLOSE, KEEP, PUT, ROLL, THESIS_LOGNORMAL, Dividends, Quote,
    chosen_dividends, implied_roll_spot, other_fit_values, roll,
    roll_alternatives, roll_rules,
)
from .passing_strikes import chain_facts
from .timestamps import effective_as_of, parse_iso_timestamp

SCHEMA = "sovereign.short_options.v3"
# v2 (2026-10-30, never read again) labelled a name's dividends with the
# count of ex-dates his Flex records hold, which tells how long he held it:
# a v2 sidecar gives no verdict until the next rebuild writes v3.
# v1 sidecars (no funding or dividends) are read until the next Flex
# rebuild writes v2: their rows keep the risk page's rate.
SCHEMA_V1 = "sovereign.short_options.v1"
SIDECAR_DIR = "short-options"
# The roll_run label's census window ("its final 21 calendar days").
CENSUS_DAYS = 21
ROW_FIELDS = frozenset({
    "symbol", "right", "strike", "expiry", "multiplier", "currency", "mark",
    "spot", "vol", "rate", "model_roll"})
WORDS = {ROLL: "roll is best", CLOSE: "close is best",
         KEEP: "keep (accept assignment) is best"}
SHORT = {KEEP: "keep", ROLL: "roll", CLOSE: "close"}
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# A dividend's regular frequency, payments a year, in its published words.
FREQUENCY_WORDS = {12: "monthly", 4: "quarterly", 2: "semiannual",
                   1: "annual"}
# The order of the verdict at the lowest public loan tier, against the
# one at the first tier it is published at (roll_verdicts_summary): same, a
# close call there, or a different best choice. Any blend of the tiers
# lies between the two, so the private blend never has to be consulted.
TIER_SAME, TIER_CLOSE, TIER_DIFFERS = "same", "close", "differs"
_LETTER = {PUT: "P", CALL: "C"}


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _positive(value: Any) -> float | None:
    number = _number(value)
    return number if number is not None and number > 0 else None


def _day(value: Any) -> date | None:
    text = value.strip()[:10] if isinstance(value, str) else ""
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _aware(value: Any) -> datetime | None:
    parsed = value if isinstance(value, datetime) else (
        parse_iso_timestamp(value) if isinstance(value, str) else None)
    if parsed is None or parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _money(value: float | None) -> str:
    return "n/a" if value is None else f"{value:,.2f}"


def _signed(value: float | None) -> str:
    return "n/a" if value is None else f"{value:+,.2f}"


# ------------------------------------------------------------- the sidecar

def _valid_row(row: Any) -> bool:
    if not isinstance(row, Mapping) or set(row) != ROW_FIELDS:
        return False
    model = row["model_roll"]
    return (canonical_underlying(row["symbol"]) == row["symbol"]
            and row["right"] in (PUT, CALL)
            and _positive(row["strike"]) is not None
            and isinstance(row["expiry"], str)
            and _DATE.fullmatch(row["expiry"]) is not None
            and _positive(row["multiplier"]) is not None
            and isinstance(row["currency"], str)
            and all(row[key] is None or _number(row[key]) is not None
                    for key in ("mark", "spot", "vol", "rate"))
            and (model is None or (
                isinstance(model, Mapping) and set(model) == {
                    "expiry", "strike"}
                and _DATE.fullmatch(str(model["expiry"])) is not None
                and _positive(model["strike"]) is not None)))


def _valid_funding(value: Any) -> bool:
    return isinstance(value, Mapping) and all(
        isinstance(currency, str) and isinstance(row, Mapping)
        and set(row) - {"public_low"} == {
            "rate", "basis", "public_rate", "public_basis"}
        and all(_number(row[key]) is not None and 0 <= row[key] < 1
                for key in ("rate", "public_rate", "public_low")
                if key in row)
        and isinstance(row["basis"], str)
        and isinstance(row["public_basis"], str)
        for currency, row in value.items())


def _valid_dividends(value: Any) -> bool:
    return isinstance(value, Mapping) and all(
        canonical_underlying(name) == name and isinstance(row, Mapping)
        and set(row) == {"declared", "per_share", "frequency", "currency"}
        and isinstance(row["declared"], list)
        and all(isinstance(pair, list) and len(pair) == 2
                and _DATE.fullmatch(str(pair[0])) is not None
                and _positive(pair[1]) is not None
                for pair in row["declared"])
        and ((row["per_share"] is None and row["frequency"] is None)
             or (_positive(row["per_share"]) is not None
                 and row["frequency"] in FREQUENCY_WORDS))
        and (row["declared"] or row["per_share"] is not None)
        and isinstance(row["currency"], str)
        for name, row in value.items())


def valid_short_options(payload: Any) -> bool:
    if not isinstance(payload, Mapping):
        return False
    keys = ({"schema", "statement_date", "options"}
            if payload.get("schema") == SCHEMA_V1 else
            {"schema", "statement_date", "options", "funding", "dividends"})
    if set(payload) != keys or payload["schema"] not in (SCHEMA, SCHEMA_V1):
        return False
    return (isinstance(payload["statement_date"], str)
            and _DATE.fullmatch(payload["statement_date"]) is not None
            and isinstance(payload["options"], list)
            and all(_valid_row(row) for row in payload["options"])
            and (payload["schema"] == SCHEMA_V1 or (
                _valid_funding(payload["funding"])
                and _valid_dividends(payload["dividends"]))))


def short_options_payload(statement_date: str,
                          rows: Sequence[Mapping[str, Any]], *,
                          funding: Mapping[str, Any] | None = None,
                          dividends: Mapping[str, Any] | None = None,
                          ) -> dict[str, Any]:
    payload = {"schema": SCHEMA, "statement_date": statement_date,
               "options": [dict(row) for row in rows],
               "funding": dict(funding or {}),
               "dividends": dict(dividends or {})}
    if not valid_short_options(payload):
        raise ValueError("short_options_invalid")
    return payload


def sidecar_path(state_dir: Path, statement_date: str) -> Path:
    return Path(state_dir) / SIDECAR_DIR / f"{statement_date}.json"


def write_short_options(state_dir: Path, payload: Mapping[str, Any]
                        ) -> Path:
    """Write (or replace) the sidecar of one statement date atomically,
    0700/0600. Nothing in admission reads it."""
    if not valid_short_options(payload):
        raise ValueError("short_options_invalid")
    directory = Path(state_dir)
    for path in (directory, directory / SIDECAR_DIR):
        path.mkdir(parents=True, exist_ok=True)
        os.chmod(path, 0o700)
    final = sidecar_path(state_dir, payload["statement_date"])
    temp = final.with_name(f".{final.name}.partial")
    descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, final)
    finally:
        if temp.exists():
            temp.unlink()
    return final


def load_short_options(state_dir: Path | None, statement_date: str | None
                       ) -> dict[str, Any] | None:
    if state_dir is None or not statement_date:
        return None
    try:
        payload = json.loads(sidecar_path(
            state_dir, statement_date).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not valid_short_options(payload) or payload[
            "statement_date"] != statement_date:
        return None
    return payload


def short_option_symbols(payload: Mapping[str, Any] | None) -> list[str]:
    """The whole sidecar's symbol census, without terms, marks or quantities."""
    return sorted({name for row in (payload or {}).get("options", ())
                   if (name := canonical_underlying(row.get("symbol")))})


# --------------------------------------------------------------- options

@dataclass(frozen=True)
class ShortOption:
    symbol: str
    right: str
    strike: float
    expiry: date
    multiplier: float
    currency: str
    mark: float | None
    spot: float | None
    vol: float | None
    rate: float
    model_roll: tuple[date, float] | None

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> "ShortOption":
        model = row.get("model_roll")
        return cls(
            row["symbol"], row["right"], float(row["strike"]),
            date.fromisoformat(row["expiry"]), float(row["multiplier"]),
            row["currency"], _positive(row.get("mark")),
            _positive(row.get("spot")), _positive(row.get("vol")),
            _number(row.get("rate")) or 0.0,
            (date.fromisoformat(model["expiry"]), float(model["strike"]))
            if isinstance(model, Mapping) else None)

    @property
    def label(self) -> str:
        return (f"{self.symbol} {self.strike:g}{_LETTER[self.right]} "
                f"{self.expiry.isoformat()}")

    def in_the_money(self, spot: float | None) -> bool:
        if spot is None:
            return False
        return (self.strike > spot if self.right == PUT
                else self.strike < spot)


@dataclass(frozen=True)
class Priced:
    """A quoted contract of the newest accepted run that read the name."""

    right: str
    strike: float
    expiry: date
    quote: Quote


@dataclass(frozen=True)
class Quotes:
    cycle_id: str
    as_of: datetime
    spot: float | None
    own: Quote | None
    later: tuple[Priced, ...]
    listed: tuple[tuple[date, float], ...] = ()


def parsed_runs(accepted_inputs: Iterable[Any], now: datetime
                ) -> list[tuple[datetime, Any]]:
    """Each accepted input up to ``now`` with chain facts, parsed once,
    newest first."""
    runs = []
    for data in accepted_inputs:
        if not isinstance(data, Mapping):
            continue
        as_of = _aware(effective_as_of(data))
        if as_of is None or as_of > now:
            continue
        run = chain_facts(data)
        if run is not None and run.reads is not None:
            runs.append((as_of, run))
    return sorted(runs, key=lambda item: item[0], reverse=True)


def chain_quotes(option: ShortOption, runs: Sequence[tuple[datetime, Any]],
                 *, since: datetime | None = None
                 ) -> Quotes | None:
    """The newest accepted later chain, including listed but unquoted legs."""
    for as_of, run in runs:
        if since is not None and as_of < since:
            continue
        conid = run.underlying(option.symbol)
        if conid is None:
            continue
        later, listed, own = [], [], None
        for contract, (right, strike, expiry, owner) in run.terms.items():
            quote = run.reads.quotes.get(contract)
            if owner != conid or right != option.right:
                continue
            if expiry > option.expiry:
                listed.append((expiry, strike))
            if quote is None:
                continue
            if expiry == option.expiry and abs(strike - option.strike) < 1e-9:
                own = quote
            elif expiry > option.expiry and _positive(quote.bid):
                later.append(Priced(right, strike, expiry, quote))
        if not listed:
            continue
        stock = run.reads.quotes.get(conid)
        spot = stock.price() if stock is not None and not stock.option \
            else None
        return Quotes(run.cycle_id, as_of, spot, own, tuple(sorted(
            later, key=lambda p: (p.expiry, p.strike))),
            tuple(sorted(set(listed))))
    return None


def _read_needed(option: ShortOption, quotes: Quotes | None) -> str:
    """Exact contracts to read, not model strikes to put into an order."""
    letter = _LETTER[option.right]
    target = (f"nearest improving listed strike to model "
              f"{option.model_roll[1]:g}{letter} {option.model_roll[0]}"
              if option.model_roll else "an improving listed strike")
    if quotes is not None:
        listed = quotes.listed or tuple(
            (priced.expiry, priced.strike) for priced in quotes.later)
        if listed:
            expiry = max(day for day, _strike in listed)
            strikes = [strike for day, strike in listed if day == expiry
                       and _better(option.right, strike, option.strike)]
            if strikes:
                aim = option.model_roll[1] if option.model_roll else option.strike
                target = (f"{min(strikes, key=lambda s: (abs(s - aim), s)):g}"
                          f"{letter} {expiry} (listed in {quotes.cycle_id})")
    return (
        f"read needed: buy-back {option.strike:g}{letter} {option.expiry}; "
        f"furthest listed chain for {target}; publish stock/leg IV "
        "snapshots this run before staging, never stage model terms")


# --------------------------------------------------------------- verdict

def _better(right: str, strike: float, than: float) -> bool:
    return strike < than if right == PUT else strike > than


def _values(alternatives: Mapping[str, Any]) -> Mapping[str, Any]:
    bases = alternatives.get("bases") or {}
    return bases.get(alternatives.get("decided_by") or THESIS_LOGNORMAL) or {}


def option_verdict(option: ShortOption, *, thesis: Any,
                   thesis_label: str, quotes: Quotes | None,
                   as_of: datetime,
                   actions: Sequence[CorporateAction] = (),
                   dividends: Dividends | None = None,
                   funding: str | None = None,
                   last_results: datetime | None = None,
                   ) -> dict[str, Any]:
    """The verdict row of one short option (module docstring).
    ``dividends``: the name's record from the sidecar (the thesis's own
    estimate comes first); ``funding``: what ``option.rate`` is."""
    row: dict[str, Any] = {
        "symbol": option.symbol, "right": option.right,
        "strike": option.strike, "expiry": option.expiry.isoformat(),
        "thesis": thesis_label, "verdict": None, "why": None,
        "basis": None, "values": None, "roll": None, "margin": None,
        "quotes": None, "close_call": False, "band": None,
    }
    from .operator_view_comparison import applies
    independent = applies(as_of)
    if quotes is None or quotes.own is None:
        row["read_needed"] = _read_needed(option, quotes)
    if last_results is not None and (
            quotes is None or quotes.as_of < last_results
            or quotes.own is None or not _positive(quotes.own.ask)):
        row["why"] = (
            f"post-results chain and buy-back ask needed "
            f"(results {last_results.date().isoformat()}); no pre-results marks")
        row["read_needed"] = _read_needed(option, None)
        return row
    day = as_of.date()
    unpriced = contract_problem(actions, option.symbol, option.expiry, day,
                                option.multiplier)
    if unpriced is not None:
        row["why"] = unpriced
        return row
    thesis, unused = priced_thesis(actions, option.symbol, thesis, day)
    if thesis is None:
        row["why"] = unused or "no thesis"
        return row
    buyback, source = None, None
    if quotes is not None and quotes.own is not None:
        buyback = (quotes.own.ask if _positive(quotes.own.ask)
                   else quotes.own.price())
        source = "ask"
    if buyback is None and option.mark is not None:
        buyback, source = option.mark, "Flex mark"
    if buyback is None:
        row["why"] = "no buy-back price (no quote of the contract, no Flex mark)"
        return row
    candidates: list[tuple[float, date, float, Quote | None]] = []
    if quotes is not None:
        for priced in quotes.later:
            credit = priced.quote.bid - buyback
            if ((independent or _better(
                    option.right, priced.strike, option.strike))
                    and roll_rules(option.right, option.strike,
                                   priced.strike, credit, as_of=as_of) is None
                    and contract_problem(actions, option.symbol,
                                         priced.expiry, day,
                                         option.multiplier) is None):
                candidates.append((priced.strike, priced.expiry,
                                   priced.quote.bid, priced.quote))
        if candidates and not independent:
            furthest = max(expiry for _s, expiry, _p, _q in candidates)
            candidates = [c for c in candidates if c[1] == furthest]
    model = None
    if not candidates and quotes is None and option.model_roll is not None and (
            contract_problem(actions, option.symbol, option.model_roll[0],
                             day, option.multiplier) is None):
        model = option.model_roll
        candidates = [(model[1], model[0], buyback, None)]
    spot = (quotes.spot if quotes is not None and quotes.spot else None) \
        or option.spot
    spot_basis = None
    if spot is None and candidates:
        strike, expiry, premium, _quote = candidates[0]
        implied = implied_roll_spot(
            option.right, (option.strike, option.expiry, buyback),
            (strike, expiry, premium), as_of=as_of,
            record=chosen_dividends(thesis, None))
        if implied is not None:
            spot = implied[0]
            spot_basis = f"implied by the two legs ({implied[2]})"
    if spot is None:
        row["why"] = "no underlying price (no quote, no Flex mark)"
        return row
    own = quotes.own if quotes is not None else None
    valued = []
    for strike, expiry, premium, quote in candidates:
        try:
            result = roll(
                right=option.right, spot=spot, as_of=as_of,
                net_credit=premium - buyback, close_strike=option.strike,
                close_expiry=option.expiry, close_price=buyback,
                close_iv=(own.implied_vol if own else None) or option.vol,
                close_delta=own.delta if own else None,
                open_strike=strike, open_expiry=expiry,
                open_premium=premium,
                open_iv=(quote.implied_vol if quote else None) or (
                    option.vol if model else None),
                open_delta=quote.delta if quote else None,
                rate=option.rate, thesis=thesis, spot_basis=spot_basis,
                dividends=dividends)
        except (ValueError, ZeroDivisionError, OverflowError):
            continue
        alternatives = result.get("alternatives") or {}
        block = _values(alternatives)
        if block.get(ROLL) is not None:
            rank = (block.get("roll_margin", block[ROLL])
                    if independent else block[ROLL])
            valued.append((rank, strike, expiry, premium - buyback,
                           alternatives))
    if valued:
        best_roll = max(valued, key=lambda item: item[0])
        _value, strike, expiry, credit, alternatives = best_roll
        if independent:
            furthest = max(item[2] for item in valued)
            prior = max((item for item in valued if item[2] == furthest),
                        key=lambda item: item[0])
            row["expiry_comparison"] = (
                "agrees by the numbers: furthest has the best thesis roll margin"
                if expiry == furthest else
                "differs from furthest-expiry preference: nearer has higher "
                f"thesis roll margin by {_value - prior[0]:.2f} per share")
        row["roll"] = {"expiry": expiry.isoformat(), "strike": strike,
                       "credit": round(credit, 2),
                       "terms": "model" if model else "quoted"}
    else:
        horizon = _day(thesis.get("horizon") if isinstance(
            thesis, Mapping) else None)
        if horizon is None or horizon <= as_of.date():
            row["why"] = ("no roll priced and the thesis horizon is not "
                          "in the future")
            return row
        horizon = max(horizon, option.expiry)
        try:
            alternatives = roll_alternatives(
                right=option.right, spot=spot, as_of=as_of, net_credit=0.0,
                buyback=buyback, close_strike=option.strike,
                close_expiry=option.expiry, open_strike=option.strike,
                open_expiry=horizon, rate=option.rate, thesis=thesis,
                dividends=dividends)
        except (ValueError, ZeroDivisionError, OverflowError) as error:
            row["why"] = f"not valued ({type(error).__name__})"
            return row
    block = _values(alternatives)
    if not block:
        row["why"] = "the thesis gives no value (" + "; ".join(
            alternatives.get("notes") or ["not fittable"]) + ")"
        return row
    # Accepting assignment is keeping; the valuation's "assign" also buys
    # at the market when the option is not assigned, a trade nobody asked
    # for, so it is never a choice here.
    keys = (KEEP, ROLL, CLOSE) if valued else (KEEP, CLOSE)
    values = {key: block.get(key) for key in keys}
    best, margin = _best(values, keys)
    terms = row["roll"]
    fits = other_fit_values(
        right=option.right, spot=spot, as_of=as_of,
        net_credit=terms["credit"] if terms else 0.0, buyback=buyback,
        close_strike=option.strike, close_expiry=option.expiry,
        open_strike=terms["strike"] if terms else option.strike,
        open_expiry=(date.fromisoformat(terms["expiry"]) if terms
                     else date.fromisoformat(alternatives["horizon"])),
        rate=option.rate, thesis=thesis, dividends=dividends)
    spreads = {}
    for name, fitted in fits.items():
        if all(fitted.get(key) is not None for key in keys):
            other = max(fitted[key] for key in keys if key != best)
            spreads[name] = round(abs(margin - (fitted[best] - other)), 2)
    band = max(spreads.values(), default=None)
    record = chosen_dividends(thesis, dividends)
    row.update({
        "verdict": best,
        "basis": alternatives.get("decided_by") or THESIS_LOGNORMAL,
        "horizon": alternatives.get("horizon"),
        "values": values,
        "margin": margin,
        "band": band,
        "close_call": band is not None and margin <= band,
        "dividends": (f"{record.label()}" if record is not None
                      else "none recorded"),
        "funding": (f"{100 * option.rate:.2f}%"
                    + (f" ({funding})" if funding else "")),
    })
    row["quotes"] = _quotes_text(quotes, source, buyback, row["roll"],
                                 spot, spot_basis, model is not None,
                                 option.mark is not None)
    if not valued:
        if quotes is not None:
            checked = [priced for priced in quotes.later
                       if _better(option.right, priced.strike, option.strike)]
            row["roll_not_priced"] = (
                "no valid roll at a credit on checked listed strikes "
                if checked and all(priced.quote.bid < buyback for priced in checked)
                else "listed roll not valued on checked strikes "
                if checked else "no improving listed strike quoted "
            ) + ", ".join(
                f"{priced.strike:g}{_LETTER[option.right]} {priced.expiry}"
                for priced in checked) + f"; chain read {quotes.cycle_id}"
            row["read_needed"] = _read_needed(option, quotes)
        else:
            row["roll_not_priced"] = "no later-expiry quote or model roll"
    return row


def _best(values: Mapping[str, float | None], keys: Sequence[str]
          ) -> tuple[str, float]:
    """The best of ``keys`` and its margin over the next best; on a tie
    the first (the least action)."""
    ranked = sorted(keys, key=lambda key: (
        -(values[key] if values[key] is not None else -math.inf),
        keys.index(key)))
    best = ranked[0]
    others = [values[key] for key in ranked[1:] if values[key] is not None]
    margin = (values[best] - max(others)) if others else 0.0
    return best, round(margin, 2)


# The quotes words of a roll valued from the sidecar's model roll
# (runtime/next_run_diet.py says the basis once per verdict list).
MODEL_ROLL = "model roll (Flex mark volatility, no skew, zero credit)"
# A currency with no public funding rate in the sidecar (a version 1
# sidecar, or rates unknown for it): valued without carry, never at the
# row's own rate, which may be the private blend (round 5, 2026-10-31).
FUNDING_NOT_CHECKED = "not checked (no public rate recorded; no carry)"
# A verdict whose margin is within the spread between the thesis's fits.
CLOSE_CALL = "close call, execution terms decide"


def _quotes_text(quotes: Quotes | None, source: str | None,
                 buyback: float, terms: Mapping[str, Any] | None,
                 spot: float, spot_basis: str | None, model: bool,
                 flex: bool) -> str:
    """Which quotes the verdict used, per share."""
    parts = []
    if quotes is not None and not model:
        parts.append(f"{quotes.cycle_id} "
                     f"{quotes.as_of.strftime('%Y-%m-%dT%H:%MZ')}")
    parts.append(f"buy-back {source} {_money(buyback)}")
    if terms is not None:
        parts.append(MODEL_ROLL if model else
                     f"new bid {_money(buyback + terms['credit'])}")
    # A quoted spot says when (round 4: "quoted" with no time); without
    # the run's own time in front (a model roll), it carries it.
    parts.append(f"spot {_money(spot)} " + (
        spot_basis if spot_basis
        else ("quoted" + (f" {quotes.as_of.strftime('%Y-%m-%dT%H:%MZ')}"
                          if model else ""))
        if quotes is not None and quotes.spot
        else "Flex mark"))
    return ", ".join(parts)


# A model roll's strike is the risk page's estimate, not a listed one
# (round 4: QJK 55P "roll is best" to an unlisted 47.42): said so.
MODEL_STRIKE = "model roll, no listed strike checked"


def _terms_text(terms: Mapping[str, Any], letter: str) -> str:
    """A roll's terms: a listed strike from a chain read, or the model
    strike said to be one."""
    model = terms.get("terms") == "model"
    return (f" [{terms['strike']:g}{letter} {terms['expiry']}, credit "
            f"{_money(terms['credit'])}"
            + (f"; {MODEL_STRIKE}" if model else ", listed") + "]")


def short_line(row: Mapping[str, Any]) -> str:
    """A verdict row in its short form (the roll_run duty's lines past
    the full ones): the verdict, its margin and the values with the roll's
    terms; the thesis, dividends, funding and quotes words cut."""
    letter = _LETTER.get(row.get("right"), "")
    head = f"{row['symbol']} {row['strike']:g}{letter} {row['expiry']}"
    if row.get("verdict") is None:
        return line(row)
    values = row.get("values") or {}
    terms = row.get("roll")
    shown = ", ".join(
        f"{SHORT[key]} {_signed(values[key])}"
        + (_terms_text(terms, letter) if key == ROLL and terms else "")
        for key in (KEEP, ROLL, CLOSE) if key in values)
    verdict = (f"close call ({SHORT[row['verdict']]} ahead by "
               f"{row['margin']:,.2f})" if row.get("close_call")
               else f"{WORDS[row['verdict']]} by {row['margin']:,.2f}")
    if row.get("roll_not_priced"):
        shown += f"; roll not priced ({row['roll_not_priced']})"
    if row.get("read_needed"):
        shown += f"; {row['read_needed']}"
    if difference := _preference_difference(row):
        shown += f"; {difference}"
    if row.get("expiry_comparison"):
        shown += f"; {row['expiry_comparison']}"
    return f"{head}: {verdict} ({row['thesis']}: {shown}; short form)"


def risk_order(rows: Iterable[Mapping[str, Any]], *,
               early: Iterable[str] = ()) -> list[Mapping[str, Any]]:
    """Due rows by risk (round 4: a cap on nearest-expiry lines dropped
    every QZJ put, deep in the money on an early_assignment_risk name):
    puts on early-assignment names first, then the deepest in the money,
    then the nearest expiry."""
    early = set(early)
    return sorted(
        (row for row in rows if isinstance(row, Mapping)),
        key=lambda row: (
            not (row.get("right") == PUT and row.get("symbol") in early),
            -(_number(row.get("depth")) or 0.0),
            row.get("days") if isinstance(row.get("days"), int) else 10**6,
            str(row.get("symbol")), _number(row.get("strike")) or 0.0))


def _preference_difference(row: Mapping[str, Any]) -> str | None:
    choice = row.get("verdict")
    if choice not in (KEEP, CLOSE):
        return None
    values = row.get("values") or {}
    value, rolled = _number(values.get(choice)), _number(values.get(ROLL))
    if value is None:
        return None
    why = (f"{SHORT[choice]} has higher thesis value than roll by "
           f"{value - rolled:,.2f} per share at these terms"
           if rolled is not None else
           f"{SHORT[choice]} leads the other valued choice by "
           f"{row['margin']:,.2f} per share; roll remains unvalued")
    return "differs from his stated preference: " + why


def line(row: Mapping[str, Any]) -> str:
    """One verdict row in NEXT_RUN words: the best choice and its margin
    over the next best, or "close call" when that margin is within the
    spread between the thesis lognormal and the other fits of the thesis
    (OTHER_FITS), the values, dividends, funding and quotes."""
    letter = _LETTER.get(row.get("right"), "")
    head = f"{row['symbol']} {row['strike']:g}{letter} {row['expiry']}"
    if row.get("verdict") is None:
        return (f"{head}: no comparison ({row.get('why')}): "
                "verify this run's choice by numbers"
                + (f"; {row['read_needed']}" if row.get("read_needed") else ""))
    values = row.get("values") or {}
    terms = row.get("roll")
    shown = []
    for key in (KEEP, ROLL, CLOSE):
        if key not in values:
            continue
        text = f"{SHORT[key]} {_signed(values[key])}"
        if key == ROLL and terms:
            text += _terms_text(terms, letter)
        shown.append(text)
    if row.get("roll_not_priced"):
        shown[-1] += f"; roll not priced ({row['roll_not_priced']})"
    if row.get("read_needed"):
        shown[-1] += f"; {row['read_needed']}"
    if difference := _preference_difference(row):
        shown[-1] += f"; {difference}"
    if row.get("expiry_comparison"):
        shown[-1] += f"; {row['expiry_comparison']}"
    band = row.get("band")
    spread = "" if band is None else f", fit spread {band:,.2f}"
    if row.get("tier_order") == TIER_DIFFERS:
        spread += "; the order changes within the loan tiers"
    elif row.get("tier_order") == TIER_CLOSE:
        spread += "; a close call at the lowest loan tier"
    if row.get("close_call"):
        verdict = (f"{CLOSE_CALL} ({SHORT[row['verdict']]}"
                   f" ahead by {row['margin']:,.2f}{spread})")
    else:
        verdict = (f"{WORDS[row['verdict']]} by {row['margin']:,.2f}"
                   + (f" ({spread[2:]})" if spread else ""))
    return (f"{head}: {verdict} ({row['thesis']}, "
            f"{row['basis'].replace('_', ' ')} to {row.get('horizon')}: "
            f"{', '.join(shown)}; dividends: {row.get('dividends')}; "
            f"funding {row.get('funding')}; quotes: {row.get('quotes')})")


# ------------------------------------------------------------------ pass

def _theses(records: Sequence[Any], now: datetime
            ) -> dict[str, tuple[Any, str]]:
    from .theses import current_versions, payoff_thesis, version_rows

    stale = {row["symbol"]: row.get("reason")
             for row in version_rows(records, now=now) if row.get("stale")}
    out = {}
    for name, payload in current_versions(records).items():
        version = str(payload.get("version_id") or name)
        if name in stale:
            out[name] = (None, f"{version} is stale ({stale[name]})")
        else:
            out[name] = (payoff_thesis(payload), version)
    return out


def dividend_record(value: Any) -> Dividends | None:
    """A sidecar ``dividends`` entry as the valuation's record, labelled in
    public terms only (the line is published): the latest declared
    amount at its regular frequency, assumed to continue ("0.48
    quarterly, assumed to continue"), else the declared payments ("0.48
    declared, ex 2026-11-16"); never a count of payments received or
    anything else of his Flex history. None without either."""
    if not isinstance(value, Mapping):
        return None
    currency = str(value.get("currency") or "")
    amount = _positive(value.get("per_share"))
    word = FREQUENCY_WORDS.get(value.get("frequency"))
    if amount is not None and word is not None:
        return Dividends(f"{amount:g} {word}, assumed to continue", "",
                         per_year=round(amount * value["frequency"], 6),
                         currency=currency)
    payments = tuple(sorted(
        (date.fromisoformat(pair[0]), float(pair[1]))
        for pair in value.get("declared") or ()
        if isinstance(pair, (list, tuple)) and len(pair) == 2))
    if not payments:
        return None
    return Dividends("; ".join(f"{amount:g} declared, ex {day.isoformat()}"
                               for day, amount in payments), "",
                     payments=payments, currency=currency)


def roll_verdicts_summary(
    records: Sequence[Mapping[str, Any]], *, state_dir: Path | None,
    accepted_inputs: Iterable[Any], now: datetime,
    actions: Sequence[CorporateAction] | None = None,
) -> dict[str, Any] | None:
    """``{"statement_date", "rows", "option_symbols"}``: each in-the-money
    short option's verdict at the book feed's statement date, or None without the
    private sidecar (any executor but the local primary). The symbol census
    includes OTM contracts so results duties do not lose capped-out names."""
    if state_dir is None:
        return None
    statement = book_feed_summary(records)["book_feed"].get("statement_date")
    payload = load_short_options(state_dir, statement)
    if payload is None:
        return None
    now = _aware(now) or datetime.now(timezone.utc)
    runs = parsed_runs(accepted_inputs, now)
    theses = _theses(records, now)
    from .theses import effective_results, results_calendar

    calendar = results_calendar(records)
    actions = load_actions() if actions is None else actions
    rows = []
    seen = set()
    for raw in payload["options"]:
        option = ShortOption.from_row(raw)
        key = (option.symbol, option.right, option.strike, option.expiry)
        if key in seen:
            continue
        seen.add(key)
        past = effective_results(calendar.get(option.symbol, ()), now)
        last_results = past[-1].at if past else None
        # A statement after the event can still support a labelled reference
        # comparison. An older statement cannot supply a post-results mark.
        since = (last_results if last_results is not None
                 and last_results.date().isoformat() >= statement else None)
        quotes = chain_quotes(option, runs, since=last_results)
        spot = (quotes.spot if quotes is not None else None) or option.spot
        if not option.in_the_money(spot):
            continue
        thesis, label = theses.get(option.symbol, (None, "no thesis"))
        money = (payload.get("funding") or {}).get(option.currency) or {}
        terms = {"thesis": thesis, "thesis_label": label, "quotes": quotes,
                 "as_of": now, "actions": actions,
                 "last_results": since,
                 "dividends": dividend_record(
                     (payload.get("dividends") or {}).get(option.symbol))}
        # The line is published, so nothing in it may depend on the
        # private blend (rounds 3 and 4, 2026-10-30): valued at the public
        # first tier and checked at the lowest public tier, between which
        # any blend lies. The row's own rate is never read here (round 5:
        # without a funding entry it was the fallback): no public rate for
        # the currency, no carry, and the line says funding not checked.
        public = money.get("public_rate")
        low = money.get("public_low")
        row = option_verdict(
            dataclasses.replace(option, rate=public or 0.0),
            funding=money.get("public_basis"), **terms)
        if row.get("verdict") is not None and public is None:
            row["funding"] = FUNDING_NOT_CHECKED
        if (row.get("verdict") is not None and public is not None
                and low is not None and low != public):
            other = option_verdict(dataclasses.replace(option, rate=low),
                                   **terms)
            row["tier_order"] = (
                TIER_DIFFERS if other.get("verdict") != row["verdict"]
                else TIER_CLOSE if other.get("close_call") else TIER_SAME)
            row["funding"] += f", checked at the lowest tier {100 * low:.2f}%"
            if row["tier_order"] != TIER_SAME:
                row["close_call"] = True
        row["days"] = (option.expiry - now.date()).days
        # How deep in the money, as a fraction of the strike.
        row["depth"] = round(((option.strike - spot) if option.right == PUT
                              else (spot - option.strike)) / option.strike, 4)
        row["line"] = line(row)
        row["short_line"] = short_line(row)
        rows.append(row)
    rows.sort(key=lambda row: (row["days"], row["symbol"]))
    return {"statement_date": statement, "rows": rows,
            "option_symbols": short_option_symbols(payload)}


# Published text carries no rate derived from private amounts (adversarial
# round 3, 2026-10-30): a blend of the public loan tiers over the private
# assignment cash recovers that cash. DQ2 (ops/decision_quality.py) flags a
# funding percentage whose basis says it is blended, and, on the Mac, any
# percentage of two or more decimals equal at its precision to a stored
# sidecar's private rate.
_FUNDING_PERCENT = re.compile(
    r"\bfunding\s+(\d{1,2}(?:\.\d+)?)\s?%\s*\(([^)]*)\)", re.I)
_PRIVATE_BASIS = re.compile(r"\bblended\b|\bassignment\s+cash\b", re.I)
_PERCENT = re.compile(r"(?<![\w.])(\d{1,2}\.(\d{2,6}))\s?%")


def private_funding_rates(state_dir: Path | None) -> frozenset[float]:
    """The private funding rates of every stored sidecar: those that differ
    from their public rates (a blend over the assignment cash)."""
    folder = Path(state_dir) / SIDECAR_DIR if state_dir is not None else None
    if folder is None or not folder.is_dir():
        return frozenset()
    out = set()
    for path in sorted(folder.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        funding = payload.get("funding") if isinstance(
            payload, Mapping) else None
        for row in (funding.values() if isinstance(funding, Mapping)
                    else ()):
            rate = _number(row.get("rate")) if isinstance(
                row, Mapping) else None
            if rate is not None and rate not in (
                    row.get("public_rate"), row.get("public_low")):
                out.add(rate)
    return frozenset(out)


def private_rate_spans(text: str, rates: Iterable[float] = ()
                       ) -> list[tuple[int, int]]:
    """Spans of ``text`` holding a rate derived from private amounts."""
    spans = [match.span(1) for match in _FUNDING_PERCENT.finditer(text)
             if _PRIVATE_BASIS.search(match.group(2))]
    rates = tuple(rates)
    for match in _PERCENT.finditer(text):
        digits = len(match.group(2))
        if any(round(100 * rate, digits) == float(match.group(1))
               for rate in rates) and match.span(1) not in spans:
            spans.append(match.span(1))
    return sorted(spans)


def private_rate_pointers(document: Any, rates: Iterable[float] = ()
                          ) -> list[str]:
    """JSON pointers of the strings in ``document`` holding such a rate;
    never the text."""
    rates = tuple(rates)
    found: list[str] = []

    def walk(node: Any, pointer: str) -> None:
        if isinstance(node, Mapping):
            for key, child in node.items():
                walk(child, f"{pointer}/{key}")
        elif isinstance(node, list):
            for index, child in enumerate(node):
                walk(child, f"{pointer}/{index}")
        elif isinstance(node, str) and private_rate_spans(node, rates):
            found.append(pointer or "/")

    walk(document, "")
    return found


def due_rows(rows: Iterable[Mapping[str, Any]], *,
             early: Iterable[str] = (), queued: Iterable[str] = ()
             ) -> list[Mapping[str, Any]]:
    """The rows the census marks due: in the money in the final
    CENSUS_DAYS calendar days, a put on an early_assignment_risk name, or
    any option of an underlying on the roll queue."""
    early, queued = set(early), set(queued)
    return [row for row in rows if isinstance(row, Mapping) and (
        (isinstance(row.get("days"), int) and row["days"] <= CENSUS_DAYS)
        or (row.get("right") == PUT and row.get("symbol") in early)
        or row.get("symbol") in queued)]


__all__ = [
    "CENSUS_DAYS", "SCHEMA", "SIDECAR_DIR", "ShortOption", "chain_quotes",
    "parsed_runs",
    "due_rows", "line", "load_short_options", "option_verdict",
    "risk_order", "short_line",
    "private_funding_rates", "private_rate_pointers", "private_rate_spans",
    "roll_verdicts_summary", "short_options_payload", "valid_short_options",
    "write_short_options",
]
