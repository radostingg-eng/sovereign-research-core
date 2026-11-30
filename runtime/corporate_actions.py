"""Corporate actions that change what an option delivers (#416).

A stock distribution, split or spin-off before an option's expiry changes
its deliverable (the OCC adjusts the contract: QYKX's January 2027 Class C
distribution makes a QYKX contract deliver 100 Class A plus 100 Class C
shares, or a split-style adjustment, per the OCC memo), and it changes what
"one share" means in a thesis whose horizon falls after it. Neither may be
guessed: the payoff cards, passing strikes, the roll valuation, the risk
page and the decision replay price such a contract only on a recorded
deliverable, and read a thesis's prices on its stated share basis.

Records: ``corporate_actions.json`` at the profile root (the checkout), a
public file the host, a panel or the operator supplies (public facts only,
never a holding), ``{"schema_version": 1, "actions": [...]}``, each::

    {"action_id": "QYKX-2027-01-stock_distribution", "symbol": "QYKX",
     "kind": "stock_distribution" | "split" | "reverse_split" | "spinoff"
             | "special_dividend" | "merger" | "other",
     "description": "<what a holder receives>",
     "ratio": {"receive": 1, "per": 1, "of": "<the security received>"},
     "post_per_pre": 2,           # optional: one pre-action share is worth
                                  # this many post-action shares of the
                                  # symbol, as the source states it
     "ex_date": "YYYY-MM-DD" | null,
     "expected_by": "YYYY-MM-DD", # the end of the expected window when no
                                  # ex-date is known yet
     "announced": "YYYY-MM-DD", "source": "<URL>", "observed_at": "...",
     "deliverable": null | {"per_contract": "<the OCC memo's words>",
                            "pre_action_shares": 100, "strike": "unchanged",
                            "source": "<OCC memo URL>", "observed_at": "..."}}

A malformed record is dropped and named (``read_actions``), never
repaired. An action takes effect on its ex-date; without one, from the
first day of the ``expected_by`` month (an expiry in that month may fall
after it).

Contracts (``contract_problem``). An action affects a contract when it
takes effect after the pricing date and on or before the contract's expiry.
Without a recorded deliverable the contract gets no strike verdict: the
line says "deliverable adjustment not recorded: <action>". A recorded
deliverable that keeps the aggregate strike and delivers what the
contract's multiplier of pre-action shares was worth (100 Class A plus 100
Class C for 100 shares, or 200 split shares at half the strike) is priced
in pre-action shares, which is how every price here is read; any other
deliverable is named as not modelled, again with no verdict.

Theses (``thesis_basis``). A thesis's scenario prices are per one share as
listed on its ``share_basis.as_of`` (runtime/theses.py); without one, a
thesis written before an action was announced is read as pre-action, one
written after its effective date as post-action, and one written in
between, whose horizon or pricing date the action reaches, gets no verdict:
"thesis share basis not stated: <action>". Prices on the other side of an
action from the pricing date are converted with the record's
``post_per_pre``; without it, no verdict.
"""
from __future__ import annotations

from .profile_paths import profile_root

import json
import math
import re
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

FILE = "corporate_actions.json"
SCHEMA_VERSION = 1
KINDS = ("stock_distribution", "split", "reverse_split", "spinoff",
         "special_dividend", "merger", "other")
UNCHANGED = "unchanged"
NOT_RECORDED = "deliverable adjustment not recorded"
NOT_MODELLED = "deliverable recorded but not modelled"
BASIS_NOT_STATED = "thesis share basis not stated"
BASIS_NOT_CONVERTIBLE = "thesis share basis not convertible"
_SYMBOL = re.compile(r"^[A-Z][A-Z0-9.]{0,9}$")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{2,79}$")
TEXT_CHARS = 300


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _day(value: Any) -> date | None:
    try:
        return date.fromisoformat(_text(value)[:10])
    except ValueError:
        return None


def _positive(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) and number > 0 else None


@dataclass(frozen=True)
class Deliverable:
    """What one adjusted contract delivers, from the OCC memo."""

    per_contract: str
    pre_action_shares: float
    strike: str
    source: str
    observed_at: date

    def neutral(self, multiplier: float) -> bool:
        """Delivers what ``multiplier`` pre-action shares were worth for
        the same aggregate strike."""
        return (self.strike == UNCHANGED
                and abs(self.pre_action_shares - multiplier) < 1e-9)


@dataclass(frozen=True)
class CorporateAction:
    action_id: str
    symbol: str
    kind: str
    description: str
    ratio: Mapping[str, Any]
    post_per_pre: float | None
    ex_date: date | None
    expected_by: date | None
    announced: date | None
    source: str
    observed_at: date
    deliverable: Deliverable | None

    @property
    def effective(self) -> date:
        if self.ex_date is not None:
            return self.ex_date
        assert self.expected_by is not None
        return self.expected_by.replace(day=1)

    def label(self) -> str:
        when = (f"ex-date {self.ex_date.isoformat()}" if self.ex_date
                else f"expected by {self.expected_by.isoformat()}"
                if self.expected_by else "undated")
        return f"{self.action_id} ({self.description}; {when})"


def _deliverable(value: Any) -> tuple[Deliverable | None, str | None]:
    if value is None:
        return None, None
    if not isinstance(value, Mapping):
        return None, "deliverable"
    words, source = _text(value.get("per_contract")), _text(
        value.get("source"))
    shares = _positive(value.get("pre_action_shares"))
    observed = _day(value.get("observed_at"))
    strike = _text(value.get("strike")).casefold()
    if not words or shares is None or not source or observed is None or (
            not strike):
        return None, "deliverable"
    return Deliverable(words[:TEXT_CHARS], shares, strike, source[:TEXT_CHARS],
                       observed), None


def _action(value: Any) -> tuple[CorporateAction | None, str | None]:
    if not isinstance(value, Mapping):
        return None, "not_object"
    action_id, symbol = _text(value.get("action_id")), _text(
        value.get("symbol")).upper()
    kind, description = _text(value.get("kind")), _text(
        value.get("description"))
    if _ID.fullmatch(action_id) is None:
        return None, "action_id"
    if _SYMBOL.fullmatch(symbol) is None:
        return None, "symbol"
    if kind not in KINDS:
        return None, "kind"
    if not description:
        return None, "description"
    ex_date, expected = _day(value.get("ex_date")), _day(
        value.get("expected_by"))
    if ex_date is None and expected is None:
        return None, "ex_date"
    source, observed = _text(value.get("source")), _day(
        value.get("observed_at"))
    if not source or observed is None:
        return None, "source"
    post = value.get("post_per_pre")
    if post is not None and _positive(post) is None:
        return None, "post_per_pre"
    ratio = value.get("ratio")
    deliverable, problem = _deliverable(value.get("deliverable"))
    if problem is not None:
        return None, problem
    return CorporateAction(
        action_id, symbol, kind, description[:TEXT_CHARS],
        dict(ratio) if isinstance(ratio, Mapping) else {},
        _positive(post), ex_date, expected, _day(value.get("announced")),
        source[:TEXT_CHARS], observed, deliverable), None


def read_actions(value: Any) -> tuple[list[CorporateAction], list[str]]:
    """The valid actions of a ``corporate_actions.json`` document and
    ``<index>:<reason>`` for each one dropped."""
    rows = value.get("actions") if isinstance(value, Mapping) else None
    actions, dropped = [], []
    for index, row in enumerate(rows if isinstance(rows, list) else ()):
        action, problem = _action(row)
        if action is None:
            dropped.append(f"{index}:{problem}")
        else:
            actions.append(action)
    return actions, dropped


@lru_cache(maxsize=8)
def _cached(path: str, _stamp: int) -> tuple[CorporateAction, ...]:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ()
    return tuple(read_actions(value)[0])


def load_actions(root: Path | str | None = None
                 ) -> tuple[CorporateAction, ...]:
    """The actions in ``<root>/corporate_actions.json`` (the profile when
    ``root`` is None); none without the file."""
    path = Path(root if root is not None else profile_root()) / FILE
    try:
        stamp = path.stat().st_mtime_ns
    except OSError:
        return ()
    return _cached(str(path), stamp)


def for_symbol(actions: Iterable[CorporateAction], symbol: Any
               ) -> list[CorporateAction]:
    name = _text(symbol).upper()
    return sorted((a for a in actions if a.symbol == name),
                  key=lambda a: a.effective)


def contract_problem(actions: Iterable[CorporateAction], symbol: Any,
                     expiry: date | None, as_of: date,
                     multiplier: float = 100.0) -> str | None:
    """Why a ``symbol`` contract expiring on ``expiry`` cannot be priced on
    ``as_of``: an action takes effect after ``as_of`` and on or before the
    expiry, and its deliverable is not recorded or not modelled."""
    if expiry is None:
        return None
    for action in for_symbol(actions, symbol):
        if not as_of < action.effective <= expiry:
            continue
        if action.deliverable is None:
            return f"{NOT_RECORDED}: {action.label()}"
        if not action.deliverable.neutral(multiplier):
            return (f"{NOT_MODELLED} ({action.deliverable.per_contract}): "
                    f"{action.label()}")
    return None


def thesis_basis(actions: Iterable[CorporateAction], symbol: Any,
                 thesis: Mapping[str, Any] | None, as_of: date
                 ) -> tuple[float, str | None]:
    """``(factor, problem)``: the thesis's scenario prices times ``factor``
    are prices of one share as listed on ``as_of``; ``problem`` when that
    cannot be said (module docstring)."""
    if not isinstance(thesis, Mapping):
        return 1.0, None
    basis = thesis.get("share_basis")
    stated = _day(basis.get("as_of")) if isinstance(basis, Mapping) else None
    written = _day(thesis.get("written_at"))
    horizon = _day(thesis.get("horizon"))
    factor = 1.0
    reach = max(horizon or as_of, as_of)
    for action in for_symbol(actions, symbol):
        effective = action.effective
        if stated is not None:
            day = stated
        elif effective > reach:
            continue  # after the horizon and today: no price crosses it
        elif written is not None and written >= effective:
            day = written
        elif (written is not None and action.announced is not None
              and written < action.announced):
            day = written
        else:
            return 1.0, f"{BASIS_NOT_STATED}: {action.label()}"
        thesis_post, now_post = day >= effective, as_of >= effective
        if thesis_post == now_post:
            continue
        if action.post_per_pre is None:
            return 1.0, (f"{BASIS_NOT_CONVERTIBLE} (no post_per_pre "
                         f"recorded): {action.label()}")
        factor *= (action.post_per_pre if thesis_post
                   else 1.0 / action.post_per_pre)
    return factor, None


def scaled_thesis(thesis: Mapping[str, Any], factor: float
                  ) -> dict[str, Any]:
    """``thesis`` (runtime/theses.payoff_thesis shape) with its scenario
    prices and per-share dividend amounts times ``factor``."""
    out = dict(thesis)
    if factor == 1.0:
        return out
    for name in ("bear", "base", "bull"):
        row = thesis.get(name)
        if isinstance(row, Mapping) and _positive(row.get("price")):
            out[name] = {**row, "price": float(row["price"]) * factor}
    dividend = thesis.get("dividend")
    if isinstance(dividend, Mapping):
        scaled = dict(dividend)
        if _positive(dividend.get("per_share_per_year")):
            scaled["per_share_per_year"] = float(
                dividend["per_share_per_year"]) * factor
        rows = dividend.get("ex_dates")
        if isinstance(rows, list):
            scaled["ex_dates"] = [
                {**row, "per_share": float(row["per_share"]) * factor}
                if isinstance(row, Mapping) and _positive(row.get("per_share"))
                else row for row in rows]
        out["dividend"] = scaled
    return out


def scaled_version(payload: Mapping[str, Any], factor: float
                   ) -> dict[str, Any]:
    """A journal thesis version (runtime/theses.py) with its scenario
    prices and per-share dividend amounts times ``factor``."""
    out = dict(payload)
    if factor == 1.0:
        return out
    scenarios = payload.get("scenarios")
    if isinstance(scenarios, Mapping):
        out["scenarios"] = {
            name: ({**row, "price": float(row["price"]) * factor}
                   if isinstance(row, Mapping) and _positive(row.get("price"))
                   else row)
            for name, row in scenarios.items()}
    if isinstance(payload.get("dividend"), Mapping):
        out["dividend"] = scaled_thesis(
            {"dividend": payload["dividend"]}, factor)["dividend"]
    return out


def priced_thesis(actions: Iterable[CorporateAction], symbol: Any,
                  thesis: Any, as_of: date
                  ) -> tuple[Any, str | None]:
    """The thesis as priced on ``as_of`` (``thesis_basis``, then
    ``scaled_thesis``), or ``(None, problem)``."""
    if not isinstance(thesis, Mapping):
        return thesis, None
    factor, problem = thesis_basis(actions, symbol, thesis, as_of)
    if problem is not None:
        return None, problem
    return scaled_thesis(thesis, factor), None


def check(actions: Sequence[CorporateAction], symbol: Any,
          expiries: Iterable[date | None], as_of: date, thesis: Any = None,
          multiplier: float = 100.0) -> tuple[Any, str | None]:
    """``(thesis as priced, problem)`` for contracts on ``symbol`` expiring
    on ``expiries``: the first contract that cannot be priced, else the
    thesis basis (``priced_thesis``)."""
    for expiry in expiries:
        problem = contract_problem(actions, symbol, expiry, as_of, multiplier)
        if problem is not None:
            return None, problem
    return priced_thesis(actions, symbol, thesis, as_of)
