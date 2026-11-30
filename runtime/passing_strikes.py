"""Passing strikes: what a current thesis would sell, derived each time (#416).

Gate DQ4 (PHASE_REDEFINITION_PROPOSAL, 2026-10-28): every do-not-sell card
names the lowest strike at the longest expiry that would pass under the
thesis, derived and never stored. A thesis holds beliefs (scenario odds and
prices at a horizon), never a sell price; this module turns the current
version plus the newest chain read into guidance with its conviction (the
thesis expected value per share), recomputed on every pass, so a new chain
read or a new version changes it at once. It decides nothing, stages
nothing and changes no admission.

Per name with a current recorded version (journal ``thesis_version``;
runtime/theses.py):

* Chain read. The accepted inputs (host candidates with a causal receipt,
  ``strategy_coverage.load_accepted_inputs``), newest ``as_of`` first, up to
  ``now``. The name's longest listed expiry is the latest expiry after
  ``now`` that any accepted run listed (``get_option_parameters``) or read
  (``get_option_data``) for it; its chain read is the newest accepted run
  that quoted options at that expiry with their terms. The underlying is the
  conid whose option chain names the symbol (trading class or contract
  description), else the run's stock position or the read its tool call
  names after the symbol. Premium: the quote's bid/ask midpoint, else its
  last price (``option_payoff.Quote.price``), the price the payoff cards
  and ops/decision_replay.py use. Only strikes the run quoted count: no
  premium is modelled.
* Thesis value per share: the premium less the expected payout beyond the
  strike under the lognormal fitted to the thesis bands at the read's
  expiry (``option_payoff.thesis_price``, the model a roll's thesis basis
  uses). The band prices are conditional means, so there is mass above the
  bull and below the bear price: a far call or put is never free. A thesis
  the fit cannot read derives nothing ("thesis not fittable"); the line
  reports the fit's band error.
* Calls: the lowest call strike whose thesis value per share is positive.
  Before the gated operator_view_comparison revision, it must also be
  positive under the operator's quantified view. After activation both
  values and their agreement or difference are disclosed, but his view
  alone cannot veto or rank a strike. Hard staging limits remain separate.
* Puts: the highest put strike passing the same test: the expected payout
  below the strike weighs the thesis's lower tail, so a put passes only
  where owning the shares at the strike is worth the premium under the
  thesis.
* His latest dated view: the newest of his instruction answers, card
  dispositions and OPERATOR_PREFERENCES.md dated views that names the name
  (runtime/operator_views.py). It is translated into numbers only where the
  version already states how it was treated (an ``operator_views`` row that
  carries his words of that day with a ``how_treated``) and his words name
  one direction and level ("much higher than 100" is above 100): the
  thesis lognormal at expiry is conditioned on his side of the level.
  Otherwise the numbers are the thesis alone and the line says the view
  is unquantified and why. A qualifier such as "much" is not quantified.

One line per name, for NEXT_RUN and FEEDBACK ``theses`` rows and the
decision ledger's staged and do-not-sell cards::

    calls pass from 800 at 2029-01-19 (thesis EV +3.20); puts pass up to
    420 (thesis EV +1.10); chain read 2026-10-28; band fit error 0.2%

or ``no call passes on the chain read 2026-10-28 (...)``, or ``no chain
read since <date>`` (the first accepted input searched) when no accepted
run quoted the longest listed expiry, or ``not derived at <expiry>:
deliverable adjustment not recorded: <action>`` when a corporate action
(runtime/corporate_actions.py, the profile's corporate_actions.json)
reaches that expiry without a recorded deliverable, or the version leaves
its share basis unstated. A chain read older than the name's
latest results says so; a stale version derives nothing. Option quotes
whose IBKR top-status is not REALTIME (DELAYED, FROZEN) still value the
line, labelled ``option quotes delayed (not for staging)``. A chain that
lists nothing past a strike although the run asked get_option_data past it
names that strike (``highest listed strike 800``, ``lowest listed strike
320``). Only tool calls admission kept are read: a read recorded as host
summaries is dropped there and leaves no prices.

The read DQ4 needs (``read_needed``). When a current version has no
accepted chain read since it was written, or the read since leaves a side
unsettled, the block names the read the Mac wants, computed from the
name's fitted thesis lognormal at the longest listed expiry and never
fixed per name: call strikes from the lower of its median and the read's
stock price up to its ``1 - TAIL`` quantile, put strikes from its ``TAIL``
quantile up to the higher of the two, each band split in ``GRID_STEPS``
(the host quotes the listed strike nearest each point), and a
``get_option_data`` span covering both. The bull and bear prices are band
means, so the sign change can lie beyond them. A side is settled when its quotes bracket
that change within a grid step and a half or with no listed strike
between, when its passing edge sits at the band's near end, or when
nothing passes even at the band's far end (or the last strike the chain
lists there, when the read asked that far, by an explicit bound): then
nothing passes within the thesis's own range. With a read at that expiry,
each target is the listed strike nearest it, each strike once, and a
target beyond the chain's highest or lowest listed strike is read at that
strike, which ``clamped`` says. work_order turns it into the US-session
``chain_read`` duty.

    PYTHONPATH=. python3.12 -m runtime.passing_strikes [--root .]
        [--symbol QZXX] [--now <ISO>] [--json]

prints the lines read-only from a checkout.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence

from . import option_payoff as payoff
from . import operator_view_comparison as comparison
from .corporate_actions import CorporateAction, check, load_actions
from .timestamps import effective_as_of, parse_iso_timestamp

FIELD = "passing_strikes"
NEED = "read_needed"
# philosophy-mechanic: how finely the Mac splits each thesis band into
# strikes to quote; a reading density, never a level a sale is judged by.
GRID_STEPS = 4
# philosophy-mechanic: how far into each tail of a name's fitted thesis
# lognormal the asked read reaches (its quantiles at these odds); where to
# look for the sign change, never a level a sale is judged by.
TAIL = 0.05
CALL, PUT = payoff.CALL, payoff.PUT
ABOVE, BELOW = "above", "below"
CENT = Decimal("0.01")
_PARAMETERS = "get_option_parameters"
_OPTION_DATA = "get_option_data"
_CONID = re.compile(r"^\s*([1-9]\d*)(?:@[^@\s/,;]*)?\s*$")
_DAY = re.compile(r"^\d{8}$")
_VIEW_LEVEL = re.compile(
    r"\b(higher|above|more|over|lower|below|less|under)\b(?:\s+than)?"
    r"\s+\$?(\d+(?:\.\d+)?)", re.I)
_UP_WORDS = ("higher", "above", "more", "over")


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _text(value: Any) -> str:
    if isinstance(value, bool) or value is None:
        return ""
    if isinstance(value, (int, float)):
        return str(value)
    return value.strip() if isinstance(value, str) else ""


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _aware(value: Any) -> datetime | None:
    parsed = (value if isinstance(value, datetime)
              else parse_iso_timestamp(_text(value)))
    if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _cents(value: float) -> float:
    return float(Decimal(repr(value)).quantize(CENT, rounding=ROUND_HALF_UP))


def _signed(value: float) -> str:
    return f"{_cents(value):+.2f}"


def _strike(value: float) -> str:
    return f"{value:g}"


def _conid(value: Any) -> str:
    match = _CONID.match(_text(value))
    return match.group(1) if match else ""


def _day(value: Any) -> date | None:
    text = _text(value)
    if not _DAY.match(text):
        return None
    try:
        return datetime.strptime(text, "%Y%m%d").date()
    except ValueError:
        return None


def _walk(value: Any) -> Iterator[Mapping[str, Any]]:
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, Mapping):
            yield item
            stack.extend(reversed(list(item.values())))
        elif isinstance(item, list):
            stack.extend(reversed(item))


def _call(row: Mapping[str, Any]) -> tuple[str, Mapping[str, Any]]:
    call = _map(row.get("call"))
    action = _text(row.get("action") or call.get("action")).lower()
    arguments = row.get("arguments")
    if not isinstance(arguments, Mapping):
        arguments = call.get("arguments")
    return action, _map(arguments)


def _result(row: Mapping[str, Any]) -> Mapping[str, Any]:
    result = row.get("result")
    if isinstance(result, Mapping) and isinstance(result.get("text"), str):
        result = result["text"]
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except ValueError:
            return {}
    return _map(result)


def _expiration(text: str) -> tuple[str, date | None, str]:
    """``(underlying conid, expiry, trading class)`` of an IBKR expiration
    id such as ``272093@SMART/OPT/SMART/20290119/QZXX/1``."""
    parts = text.split("/")
    underlying = _conid(parts[0].split("@", 1)[0]) if parts else ""
    for index, part in enumerate(parts[1:], start=1):
        day = _day(part)
        if day is not None:
            trading = parts[index + 1] if index + 1 < len(parts) else ""
            return underlying, day, trading.strip().upper()
    return underlying, None, ""


# ---------------------------------------------------------------------------
# Chain reads
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Option:
    right: str
    strike: float
    premium: float
    # The quote's IBKR top-status (REALTIME, DELAYED, ...), when it says.
    status: str | None = None


@dataclass(frozen=True)
class Read:
    """One accepted run's chain read of one name at one expiry."""

    cycle_id: str
    as_of: datetime
    expiry: date
    spot: float | None
    options: tuple[Option, ...]
    # Strikes the chain listed at the expiry, and the strike span the run
    # asked get_option_data for (``None``: no bound).
    listed: tuple[float, ...] = ()
    asked: tuple[float | None, float | None] = (None, None)

    def day(self) -> str:
        return self.as_of.date().isoformat()

    def right(self, right: str) -> list[Option]:
        return sorted((o for o in self.options if o.right == right),
                      key=lambda o: o.strike)


@dataclass
class _Run:
    """What one accepted run's chain reads say, by underlying conid."""

    cycle_id: str
    as_of: datetime
    terms: dict[str, tuple[str, float, date, str]]
    listed: dict[str, set[date]]
    names: dict[str, set[str]]
    reads: payoff.ChainReads | None = None
    asked: dict[tuple[str, date], list[tuple[float | None, float | None]]] \
        = field(default_factory=dict)

    def underlying(self, symbol: str) -> str | None:
        """The conid whose options name ``symbol``, else the run's stock
        position or named read among the option underlyings."""
        known = {term[3] for term in self.terms.values()} | set(self.listed)
        named = {conid for conid in known
                 if symbol in self.names.get(conid, set())}
        if len(named) == 1:
            return next(iter(named))
        if named or self.reads is None:
            return None
        token = symbol.lower()
        for signal in (
            self.reads.stock_conids.get(symbol, set()),
            {conid for conid, ids in self.reads.call_ids.items()
             if any(token in re.split(r"[^a-z0-9.]+", ident)
                    for ident in ids)},
        ):
            found = signal & known
            if len(found) == 1:
                return next(iter(found))
        return None

    def expiries(self, underlying: str) -> set[date]:
        listed = set(self.listed.get(underlying, set()))
        listed.update(term[2] for term in self.terms.values()
                      if term[3] == underlying)
        return listed

    def read(self, underlying: str, expiry: date) -> Read | None:
        """The quoted options on ``underlying`` at ``expiry``, or ``None``."""
        reads = self.reads
        if reads is None:
            return None
        options = []
        for conid, (right, strike, day, owner) in self.terms.items():
            quote = reads.quotes.get(conid)
            price = quote.price() if quote is not None else None
            if owner == underlying and day == expiry and price and price > 0:
                options.append(Option(right, strike, price, quote.status))
        if not options:
            return None
        stock = reads.quotes.get(underlying)
        spot = stock.price() if stock is not None and not stock.option \
            else None
        listed = tuple(sorted({strike for _right, strike, day, owner
                               in self.terms.values()
                               if owner == underlying and day == expiry}))
        spans = self.asked.get((underlying, expiry), [])
        lows, highs = [lo for lo, _hi in spans], [hi for _lo, hi in spans]
        asked = (None if not lows or None in lows else min(lows),
                 None if not highs or None in highs else max(highs))
        return Read(self.cycle_id, self.as_of, expiry, spot, tuple(options),
                    listed, asked)


def _run(data: Mapping[str, Any]) -> _Run | None:
    """One accepted input's chain-read facts; ``None`` without an option
    chain or listing read, or without a readable ``as_of``."""
    as_of = _aware(effective_as_of(data))
    if as_of is None:
        return None
    run = _Run(_text(data.get("cycle_id")), as_of, {}, {}, {})
    for row in _walk(data):
        action, arguments = _call(row)
        if not action or "result" not in row:
            continue
        if action.endswith(_PARAMETERS):
            underlying = _conid(arguments.get("underlying_contract_id"))
            if not underlying:
                continue
            for item in _list(_result(row).get("expirations")):
                item = _map(item)
                day = _day(item.get("date"))
                if day is None:
                    _owner, day, _class = _expiration(_text(item.get("id")))
                if day is not None:
                    run.listed.setdefault(underlying, set()).add(day)
                trading = _text(item.get("trading_class")).upper()
                if trading:
                    run.names.setdefault(underlying, set()).add(trading)
        elif action.endswith(_OPTION_DATA):
            underlying, expiry, trading = _expiration(
                _text(arguments.get("expiration_id")))
            if not underlying or expiry is None:
                continue
            if trading:
                run.names.setdefault(underlying, set()).add(trading)
            low = _number(arguments.get("min_strike"))
            high = _number(arguments.get("max_strike"))
            run.asked.setdefault((underlying, expiry), []).append(
                (low, high))
            for contract in _list(_result(row).get("contracts")):
                contract = _map(contract)
                strike = _number(contract.get("strike"))
                if strike is None or strike <= 0:
                    continue
                for key, right in (("call", CALL), ("put", PUT)):
                    conid = _conid(contract.get(f"{key}_contract_id"))
                    words = _text(contract.get(f"{key}_description")).split()
                    if words:
                        run.names.setdefault(underlying, set()).add(
                            words[0].upper())
                    if conid:
                        run.terms[conid] = (right, strike, expiry, underlying)
    if not run.terms and not run.listed:
        return None
    if run.terms:
        run.reads = payoff.chain_reads(data)
    return run


def chain_facts(data: Mapping[str, Any]) -> _Run | None:
    """One accepted input's chain-read facts (terms by conid, quotes,
    listings) for other readers (runtime/roll_verdicts.py)."""
    return _run(data)


@dataclass(frozen=True)
class Found:
    """The chain read behind a name's line: ``read`` is ``None`` when no
    accepted run quoted the longest listed expiry (``expiry``, ``None``
    when nothing was listed or read); ``last`` is the newest read of the
    name at any expiry, ``since`` the first accepted input searched."""

    read: Read | None
    expiry: date | None
    last: Read | None
    since: date | None


def latest_chain_reads(
    accepted_inputs: Iterable[Any], names: Iterable[str], *, now: datetime,
) -> dict[str, Found]:
    """Per name, its longest listed expiry and the newest accepted run that
    quoted it (module docstring)."""
    runs: list[_Run] = []
    since: date | None = None
    seen: set[str] = set()
    for data in accepted_inputs:
        if not isinstance(data, Mapping):
            continue
        as_of = _aware(effective_as_of(data))
        if as_of is None or as_of > now:
            continue
        since = min(since, as_of.date()) if since else as_of.date()
        run = _run(data)
        key = run.cycle_id if run is not None else ""
        if run is not None and (not key or key not in seen):
            seen.add(key)
            runs.append(run)
    runs.sort(key=lambda run: run.as_of, reverse=True)
    found: dict[str, Found] = {}
    for name in dict.fromkeys(names):
        owners = [(run, run.underlying(name)) for run in runs]
        owners = [(run, conid) for run, conid in owners if conid]
        expiries = {day for run, conid in owners
                    for day in run.expiries(conid) if day > now.date()}
        expiry = max(expiries, default=None)
        read = last = None
        for run, conid in owners:
            if last is None:
                last = next((item for day in sorted(
                    run.expiries(conid), reverse=True)
                    if day > now.date()
                    for item in [run.read(conid, day)] if item), None)
            if expiry is not None and read is None:
                read = run.read(conid, expiry)
            if read is not None and last is not None:
                break
        found[name] = Found(read, expiry, last, since)
    return found


# ---------------------------------------------------------------------------
# His latest dated view
# ---------------------------------------------------------------------------

def view_level(words: str) -> tuple[str | None, float | None]:
    """``(direction, level)`` when his words name exactly one, e.g.
    "much higher than 100" is ``("above", 100.0)``; else ``(None, None)``."""
    found = {(ABOVE if word.lower() in _UP_WORDS else BELOW, float(level))
             for word, level in _VIEW_LEVEL.findall(words or "")}
    if len(found) != 1:
        return None, None
    return next(iter(found))


def given_view(thesis: Mapping[str, Any], direction: str, level: float
               ) -> dict[str, Any] | None:
    """The thesis given that the price at expiry is ``direction`` of
    ``level``: the thesis lognormal conditioned on it
    (``option_payoff.Thesis.given``, applied by ``thesis_price``);
    ``None`` without a usable thesis."""
    parsed, _label = payoff.read_thesis(thesis)
    if parsed is None:
        return None
    return {**thesis, "given": {"direction": direction, "level": level},
            "version": f"{parsed.version} given his view"}


@dataclass(frozen=True)
class View:
    """His latest dated view on a name and whether it is quantified."""

    date: str
    words: str
    thesis: dict[str, Any] | None
    reading: str
    why: str

    def summary(self) -> dict[str, Any]:
        return {"date": self.date, "words": self.words,
                "quantified": self.thesis is not None,
                **({"reading": self.reading} if self.reading else {}),
                **({"why": self.why} if self.why else {})}

    def note(self) -> str:
        if self.thesis is not None:
            return f"his {self.date} view read as {self.reading}"
        return f"his {self.date} view unquantified: {self.why}"


def latest_view(name: str, rows: Sequence[Mapping[str, Any]],
                version: Mapping[str, Any], thesis: Mapping[str, Any]
                ) -> View | None:
    """His newest view on ``name`` (``operator_views.load_verdicts`` rows),
    quantified only where ``version`` states how it was treated and his
    words name one level."""
    from .operator_views import applies, covers, public_words

    dated = [row for row in rows if isinstance(row, Mapping)
             and isinstance(row.get("at"), datetime) and applies(row, name)
             and public_words(row.get("words"))]
    if not dated:
        return None
    row = max(dated, key=lambda item: item["at"])
    words = public_words(row.get("words"))
    day = _text(row.get("date")) or row["at"].date().isoformat()
    treated = any(covers({"date": day, "words": words}, item)
                  for item in _list(version.get("operator_views")))
    if not treated:
        return View(day, words, None, "",
                    "not treated in the thesis")
    direction, level = view_level(words)
    if direction is None or level is None:
        return View(day, words, None, "", "his words name no level")
    shaped = given_view(thesis, direction, level)
    reading = f"{direction} {_strike(level)} at expiry"
    if shaped is None:
        return View(day, words, None, reading, "thesis unusable")
    return View(day, words, shaped, reading, "")


# ---------------------------------------------------------------------------
# The line
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Valued:
    option: Option
    thesis_ev: float
    view_ev: float | None

    def passes(self, *, disclose: bool = False) -> bool:
        return _cents(self.thesis_ev) > 0 and (
            disclose or self.view_ev is None or _cents(self.view_ev) > 0)

    def summary(self) -> dict[str, Any]:
        return {"strike": self.option.strike,
                "premium": _cents(self.option.premium),
                "thesis_ev_per_share": _cents(self.thesis_ev),
                **({"view_ev_per_share": _cents(self.view_ev)}
                   if self.view_ev is not None else {})}

    def ev_text(self, view: View | None, *, disclose: bool = False) -> str:
        text = f"thesis EV {_signed(self.thesis_ev)}"
        if self.view_ev is not None and view is not None:
            text += f", under his {view.date} view {_signed(self.view_ev)}"
            if disclose:
                text += f"; {comparison.relation(self.thesis_ev, self.view_ev)}"
        return text


def _valued(options: Sequence[Option], price: payoff.ThesisPrice,
            view_price: payoff.ThesisPrice | None) -> list[Valued]:
    """Each option's thesis value per share (premium less the expected
    payout under the thesis lognormal), and under his view's."""
    return [Valued(option, option.premium
                   - price.payout(option.right, option.strike),
                   None if view_price is None else option.premium
                   - view_price.payout(option.right, option.strike))
            for option in options]


def _price_of(thesis: Mapping[str, Any] | None, read: Read
              ) -> tuple[payoff.ThesisPrice | None, str | None]:
    parsed, label = payoff.read_thesis(thesis)
    if parsed is None:
        return None, label
    return payoff.thesis_price(parsed, expiry=read.expiry, as_of=read.as_of,
                               spot=read.spot)


def _range(rows: Sequence[Valued], right: str) -> str:
    strikes = [row.option.strike for row in rows]
    word = "call" if right == CALL else "put"
    if len(strikes) == 1:
        return f"1 {word} strike {_strike(strikes[0])}"
    return (f"{len(strikes)} {word} strikes {_strike(min(strikes))} to "
            f"{_strike(max(strikes))}")


def _best(rows: Sequence[Valued], *, disclose: bool = False) -> Valued:
    return max(rows, key=lambda row: row.thesis_ev if disclose else min(
        row.thesis_ev, row.view_ev if row.view_ev is not None
        else row.thesis_ev))


# ---------------------------------------------------------------------------
# The read DQ4 needs
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Band:
    """The strikes one side's sign change lies within, from the thesis."""

    lo: float
    hi: float

    def step(self) -> float:
        return (self.hi - self.lo) / GRID_STEPS

    def points(self) -> list[float]:
        return list(dict.fromkeys(
            _cents(self.lo + index * self.step())
            for index in range(GRID_STEPS + 1)))


def bands(price: payoff.ThesisPrice, spot: float | None
          ) -> tuple[Band, Band]:
    """``(calls, puts)`` from the thesis lognormal at the expiry: calls
    from the lower of its median and ``spot`` up to its ``1 - TAIL``
    quantile, puts from its ``TAIL`` quantile up to the higher of the
    two. Each name's own fit sets the strikes; the bull and bear prices
    are band means with mass beyond them, so the sign change can lie
    past either."""
    dist = price.dist
    median = dist.quantile(0.5)
    low = min(median, spot) if spot else median
    high = max(median, spot) if spot else median
    top, bottom = dist.quantile(1.0 - TAIL), dist.quantile(TAIL)
    return Band(min(low, top), top), Band(bottom, max(high, bottom))


def _reaches(read: Read, right: str, band: Band,
             strikes: Sequence[float]) -> bool:
    """The side's quotes reach its band's far end (calls: the fitted high
    quantile, puts: the low one), or the last strike the chain lists there
    when the run asked that far."""
    half = band.step() / 2
    if right == CALL:
        asked = read.asked[1]
        return strikes[-1] >= band.hi - half or bool(
            read.listed and strikes[-1] >= read.listed[-1]
            and asked is not None and asked >= band.hi - half)
    asked = read.asked[0]
    return strikes[0] <= band.lo + half or bool(
        read.listed and strikes[0] <= read.listed[0]
        and asked is not None and asked <= band.lo + half)


def _unsettled(read: Read, rows: Sequence[Valued], right: str,
               band: Band, *, disclose: bool = False) -> str | None:
    """Why one side of ``read`` does not yet show where the thesis value
    changes sign (module docstring), or ``None``."""
    word = "call" if right == CALL else "put"
    if not rows:
        return f"no {word} read"
    half = band.step() / 2
    strikes = sorted(row.option.strike for row in rows)
    passing = [row.option.strike for row in rows if row.passes(disclose=disclose)]
    failing = [row.option.strike for row in rows
               if not row.passes(disclose=disclose)]
    if not passing:
        if _reaches(read, right, band, strikes):
            return None
        return (f"no {word} passes within the strikes read "
                f"({_strike(strikes[0])} to {_strike(strikes[-1])})")
    if right == CALL:
        edge = min(passing)
        near = edge <= band.lo + half
        other = max((s for s in failing if s < edge), default=None)
        listed_end = bool(read.listed) and edge <= read.listed[0] and (
            read.asked[0] is not None and read.asked[0] <= band.lo + half)
    else:
        edge = max(passing)
        near = edge >= band.hi - half
        other = min((s for s in failing if s > edge), default=None)
        listed_end = bool(read.listed) and edge >= read.listed[-1] and (
            read.asked[1] is not None and read.asked[1] >= band.hi - half)
    if near or (other is None and listed_end):
        return None
    if other is not None and (
            abs(edge - other) <= band.step() + half
            or not any(min(edge, other) < s < max(edge, other)
                       for s in read.listed)):
        return None
    return (f"the {word}s read ({_strike(strikes[0])} to "
            f"{_strike(strikes[-1])}) do not bracket where the thesis "
            "value turns positive")


def _listed_end(read: Read, right: str, band: Band) -> float | None:
    """The last strike the chain lists toward the side's far end (calls:
    the highest, puts: the lowest) when it stops short of the band's end
    by more than half a step although the run asked get_option_data that
    far (an explicit bound: a read without one proves nothing about the
    rest of the chain); ``None`` otherwise. Nothing beyond it can be read
    at this expiry."""
    if not read.listed:
        return None
    half = band.step() / 2
    if right == CALL:
        asked, end = read.asked[1], read.listed[-1]
        short = (end < band.hi - half and asked is not None
                 and asked >= band.hi - half)
    else:
        asked, end = read.asked[0], read.listed[0]
        short = (end > band.lo + half and asked is not None
                 and asked <= band.lo + half)
    return end if short else None


def _snap(points: Sequence[float], read: Read | None) -> list[float]:
    """Each point as the strike the read's chain lists nearest to it, when
    the run asked get_option_data that far (explicit bounds), each strike
    once; points outside what it asked stay as they are."""
    if read is None or not read.listed:
        return list(points)
    low, high = read.asked
    out: list[float] = []
    for point in points:
        inside = (low is not None and high is not None
                  and low - 0.005 <= point <= high + 0.005)
        strike = (min(read.listed, key=lambda s: (abs(s - point), s))
                  if inside else point)
        if strike not in out:
            out.append(strike)
    return out


def _need(price: payoff.ThesisPrice | None, spot: float | None,
          expiry: date | None, why: Sequence[str],
          read: Read | None = None) -> dict[str, Any] | None:
    """The read DQ4 still needs (module docstring); with ``read`` (a read
    at that expiry) its strikes are the listed ones nearest the targets,
    each once."""
    if price is None or not why:
        return None
    calls, puts = bands(price, spot)
    need = {"why": "; ".join(why),
            "expiry": expiry.isoformat() if expiry else None,
            "span": [_cents(puts.lo), _cents(calls.hi)],
            "calls": _snap(calls.points(), read),
            "puts": _snap(puts.points(), read)}
    clamped = _clamped(calls.points(), puts.points(), read)
    if clamped:
        need["clamped"] = clamped
    return need


def _clamped(calls: Sequence[float], puts: Sequence[float],
             read: Read | None) -> str | None:
    """Which targets ``_snap`` moved to the end of what the read's chain
    lists (a call target above its highest strike, a put target below its
    lowest), said once, so the duty never asks for a strike the chain does
    not list (2026-10-30: QZXX 2029-01-19 calls asked at 854 to 1181, the
    chain listing nothing above 800)."""
    if read is None or not read.listed:
        return None
    low, high = read.asked

    def inside(point: float) -> bool:
        return (low is not None and high is not None
                and low - 0.005 <= point <= high + 0.005)

    top, bottom = read.listed[-1], read.listed[0]
    words = []
    if any(point > top + 0.005 and inside(point) for point in calls):
        words.append(f"call targets above {top:g} read at {top:g}, the "
                     "highest strike listed")
    if any(point < bottom - 0.005 and inside(point) for point in puts):
        words.append(f"put targets below {bottom:g} read at {bottom:g}, "
                     "the lowest strike listed")
    if not words:
        return None
    return (f"at {read.expiry.isoformat()} (chain read {read.day()}): "
            + "; ".join(words))


def assess(version: Mapping[str, Any], found: Found | None, *,
           stale_reason: str | None = None, view_rows: Sequence[Any] = (),
           last_results: datetime | None = None,
           actions: Sequence[CorporateAction] = (),
           now: datetime | None = None,
           profile_root: Path | str | None = None) -> dict[str, Any]:
    """One name's block: ``line`` plus the numbers behind it. A corporate
    action (runtime/corporate_actions.py) that reaches the read's expiry
    with no recorded deliverable, or leaves the thesis's share basis
    unstated, derives nothing and says why; a thesis priced across one is
    read in the read's shares."""
    version_id = _text(version.get("version_id"))
    written = _aware(version.get("written_at"))
    now = _aware(now) or datetime.now(timezone.utc)
    disclose = comparison.applies(now, profile_root)
    block: dict[str, Any] = {"version_id": version_id}
    if stale_reason is not None:
        block["line"] = (f"not derived: {version_id or 'the thesis'} is "
                         f"stale ({stale_reason})")
        return block
    from .theses import payoff_thesis

    thesis = payoff_thesis(version)
    if payoff.read_thesis(thesis)[0] is None:
        block["line"] = (f"not derived: {payoff.read_thesis(thesis)[1]}")
        return block
    read = found.read if found is not None else None
    if (read is not None and last_results is not None
            and read.as_of < last_results):
        block["line"] = (
            f"not derived: read before results "
            f"{last_results.date().isoformat()}; reread the post-results chain")
        block[NEED] = {
            "why": block["line"],
            "expiry": read.expiry.isoformat(),
        }
        return block
    if read is None:
        since = found.since if found is not None else None
        line = "no chain read" + (f" since {since.isoformat()}"
                                  if since else " in any accepted run")
        if found is not None and found.expiry is not None:
            line += f" at the longest listed expiry {found.expiry.isoformat()}"
        last = found.last if found is not None else None
        if last is not None:
            line += (f"; last read {last.day()} at "
                     f"{last.expiry.isoformat()}")
        spot = last.spot if last is not None else None
        expiry = found.expiry if found is not None else None
        parsed = payoff.read_thesis(thesis)[0]
        price, problem = None, None
        for day in dict.fromkeys(
                d for d in (expiry, parsed.horizon) if d is not None):
            price, problem = payoff.thesis_price(
                parsed, expiry=day, as_of=now, spot=spot)
            if price is not None:
                break
        if problem == payoff.NOT_FITTABLE:
            line += f"; {problem}"
        block["line"] = line
        need = _need(price, spot, expiry, [_since_thesis(written)])
        if need:
            block[NEED] = need
        return block
    name = _text(version.get("symbol"))
    thesis, problem = check(actions, name, [read.expiry],
                               read.as_of.date(), thesis)
    if problem is not None:
        block["line"] = (f"not derived at {read.expiry.isoformat()}: "
                         f"{problem}")
        return block
    price, problem = _price_of(thesis, read)
    if price is None:
        block["line"] = (f"not derived at {read.expiry.isoformat()}: "
                         f"{problem}; chain read {read.day()}")
        return block
    view = latest_view(name, view_rows, version, thesis) if name else None
    view_price = None
    if view is not None and view.thesis is not None:
        view_price, view_problem = _price_of(view.thesis, read)
        if view_price is None:
            view = View(view.date, view.words, None, view.reading,
                        view_problem or "not computable")
    calls = _valued(read.right(CALL), price, view_price)
    puts = _valued(read.right(PUT), price, view_price)
    expiry = read.expiry.isoformat()
    passing_calls = [row for row in calls if row.passes(disclose=disclose)]
    passing_puts = [row for row in puts if row.passes(disclose=disclose)]
    call = min(passing_calls, key=lambda row: row.option.strike,
               default=None)
    put = max(passing_puts, key=lambda row: row.option.strike, default=None)
    call_band, put_band = bands(price, read.spot)
    top = _listed_end(read, CALL, call_band)
    bottom = _listed_end(read, PUT, put_band)
    parts = []
    if call is not None:
        parts.append(f"calls pass from {_strike(call.option.strike)} at "
                     f"{expiry} ({call.ev_text(view, disclose=disclose)})")
    elif calls:
        best = _best(calls, disclose=disclose)
        parts.append(f"no call passes on the chain read {read.day()} "
                     f"({_range(calls, CALL)} at {expiry}; best "
                     f"{best.ev_text(view, disclose=disclose)} at "
                     f"{_strike(best.option.strike)})")
    else:
        parts.append(f"no call read at {expiry}")
    if top is not None:
        parts.append(f"highest listed strike {_strike(top)}")
    if put is not None:
        parts.append(f"puts pass up to {_strike(put.option.strike)} "
                     f"({put.ev_text(view, disclose=disclose)})")
    elif puts:
        best = _best(puts, disclose=disclose)
        parts.append(f"no put passes ({_range(puts, PUT)}; best "
                     f"{best.ev_text(view, disclose=disclose)} at "
                     f"{_strike(best.option.strike)})")
    else:
        parts.append("no put read")
    if bottom is not None:
        parts.append(f"lowest listed strike {_strike(bottom)}")
    if call is not None or not calls:
        parts.append(f"chain read {read.day()}")
    # Delayed or frozen quotes value the line, labelled; never a staging.
    statuses = sorted({row.option.status for row in [*calls, *puts]
                       if row.option.status
                       and row.option.status != "REALTIME"})
    if statuses:
        parts.append(f"option quotes {', '.join(statuses).lower()} (not "
                     "for staging)")
    horizon = _text(version.get("horizon"))
    if horizon and horizon != expiry:
        parts.append(f"thesis horizon {horizon}")
    parts.append(f"band fit error {100 * price.fit.band_error:.1f}%")
    if view is not None:
        parts.append(view.note())
    block.update({
        "line": "; ".join(parts),
        "chain_read": {"cycle_id": read.cycle_id,
                       "as_of": read.as_of.isoformat().replace("+00:00", "Z"),
                       "expiry": expiry,
                       "spot": _cents(read.spot) if read.spot else None,
                       "calls_read": len(calls), "puts_read": len(puts),
                       **({"quote_status": statuses} if statuses else {}),
                       **({"highest_listed_strike": top}
                          if top is not None else {}),
                       **({"lowest_listed_strike": bottom}
                          if bottom is not None else {})},
        "call": call.summary() if call is not None else None,
        "put": put.summary() if put is not None else None,
        "view": view.summary() if view is not None else None,
        # The curve across the call strikes read at that expiry, for the
        # private digest's thesis recommendations (ops/operator_digest.py).
        "calls": [{**row.summary(), "passes": row.passes(disclose=disclose),
                   **({"view_comparison": comparison.relation(
                       row.thesis_ev, row.view_ev)}
                      if disclose and row.view_ev is not None else {})}
                  for row in sorted(calls, key=lambda row: row.option.strike)],
    })
    if written is not None and read.as_of < written:
        why = [_since_thesis(written)]
    else:
        why = [reason for right, rows, band in (
            (CALL, calls, call_band), (PUT, puts, put_band))
            for reason in [_unsettled(read, rows, right, band,
                                      disclose=disclose)] if reason]
    need = _need(price, read.spot, read.expiry, why, read)
    if need:
        block[NEED] = need
    return block


def _since_thesis(written: datetime | None) -> str:
    return "no chain read since the thesis" + (
        f" ({written.date().isoformat()})" if written else "")


# ---------------------------------------------------------------------------
# Every name with a current version
# ---------------------------------------------------------------------------

def _accepted(profile_root: Path, records: Sequence[Any]) -> list[Any]:
    from .research_tree import load_all_accepted_inputs

    return load_all_accepted_inputs(profile_root / "host_input", records)


def derive(
    records: Sequence[Any], *, now: datetime,
    accepted_inputs: Iterable[Any] | None = None,
    profile_root: Path | str | None = None,
) -> dict[str, dict[str, Any]]:
    """Per symbol with a recorded version, its block (``assess``).
    ``accepted_inputs`` default to the profile's (``host_input`` with a
    causal receipt); his views come from ``profile_root`` when given."""
    from .theses import (
        current_versions, effective_results, results_calendar,
        version_rows,
    )

    now = _aware(now) or datetime.now(timezone.utc)
    records = [record for record in records if isinstance(record, Mapping)]
    versions = current_versions(records)
    if not versions:
        return {}
    root = Path(profile_root) if profile_root is not None else None
    actions = load_actions(root) if root is not None else ()
    if accepted_inputs is None:
        accepted_inputs = _accepted(root, records) if root else ()
    found = latest_chain_reads(accepted_inputs, versions, now=now)
    view_rows: list[Any] = []
    if root is not None:
        from .operator_views import load_verdicts

        view_rows = load_verdicts(root, records, until=now)
    stale = {_text(row.get("symbol")): row.get("reason")
             for row in version_rows(records, now=now) if row.get("stale")}
    calendar = results_calendar(records)
    blocks = {}
    for name, version in sorted(versions.items()):
        past = effective_results(calendar.get(name, ()), now)
        blocks[name] = assess(
            version, found.get(name),
            stale_reason=(_text(stale[name]) or "stale") if name in stale
            else None,
            view_rows=view_rows,
            last_results=past[-1].at if past else None, actions=actions,
            now=now, profile_root=root)
    return blocks


def lines(blocks: Mapping[str, Any] | None) -> dict[str, str]:
    """``{symbol: line}`` from ``derive`` blocks or FEEDBACK theses
    version rows' ``passing_strikes``."""
    out = {}
    for name, block in _map(blocks).items():
        line = _text(_map(block).get("line"))
        if line:
            out[name] = line
    return out


def feedback_blocks(theses: Any) -> dict[str, dict[str, Any]]:
    """``{symbol: block}`` from FEEDBACK ``theses.versions``: the line and
    the read DQ4 needs, for NEXT_RUN."""
    out = {}
    for row in _list(_map(theses).get("versions")):
        row = _map(row)
        block = _map(row.get(FIELD))
        if _text(row.get("symbol")) and _text(block.get("line")):
            out[_text(row.get("symbol"))] = dict(block)
    return out


def card_line(blocks: Mapping[str, Any] | None, name: Any) -> str | None:
    """The line a staged or do-not-sell card on ``name`` shows: the
    version id, then its line."""
    block = _map(_map(blocks).get(_text(name).upper()))
    line = _text(block.get("line"))
    if not line:
        return None
    version_id = _text(block.get("version_id"))
    return f"{version_id}: {line}" if version_id else line


def annotate_ledger(rows: Iterable[Any], blocks: Mapping[str, Any] | None
                    ) -> list[Any]:
    """Every decision ledger row (a staged or a do-not-sell card,
    runtime/decision_ledger.py) on a name with a line gets ``FIELD``."""
    rows = list(rows)
    for row in rows:
        if isinstance(row, dict):
            line = card_line(blocks, row.get("symbol"))
            if line:
                row[FIELD] = line
    return rows


def annotate_cards(summary: Any, ledger: Iterable[Any],
                   blocks: Mapping[str, Any] | None, *,
                   max_bytes: int | None = None) -> None:
    """FEEDBACK ``decision_cards``: each shown card that is a staged or a
    do-not-sell card (it has a ledger row) on a name with a line, and the
    open instruction rows of those cards, get ``FIELD``. With
    ``max_bytes``, shown cards are dropped from the end until the section
    fits again (``decision_cards.MAX_FEEDBACK_BYTES``)."""
    if not isinstance(summary, dict):
        return
    by_card = {}
    for row in ledger:
        row = _map(row)
        line = row.get(FIELD) or card_line(blocks, row.get("symbol"))
        if _text(row.get("card_id")) and line:
            by_card[_text(row["card_id"])] = line
    if not by_card:
        return
    for key in ("cards", "open_instructions"):
        for row in _list(summary.get(key)):
            if isinstance(row, dict) and _text(row.get("card_id")) in by_card:
                row[FIELD] = by_card[_text(row["card_id"])]
    cards = _list(summary.get("cards"))
    while (max_bytes is not None and cards and len(json.dumps(
            summary, indent=2, default=str).encode("utf-8")) > max_bytes):
        cards.pop()
        summary["not_shown"] = int(summary.get("not_shown") or 0) + 1


# ---------------------------------------------------------------------------
# Command line (read-only)
# ---------------------------------------------------------------------------

def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--root", default=".")
    parser.add_argument("--symbol", action="append", default=[])
    parser.add_argument("--now", default=None)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    from .operator_views import journal_records

    root = Path(args.root).resolve()
    now = _aware(args.now) if args.now else datetime.now(timezone.utc)
    if now is None:
        parser.error("--now must be an ISO time with a zone")
    blocks = derive(journal_records(root), now=now, profile_root=root)
    wanted = {name.upper() for name in args.symbol}
    blocks = {name: block for name, block in blocks.items()
              if not wanted or name in wanted}
    if args.json:
        print(json.dumps(blocks, indent=2, default=str))
    else:
        for name, block in blocks.items():
            print(f"{name} {block.get('version_id')}: {block.get('line')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
