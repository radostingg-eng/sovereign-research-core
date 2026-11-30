"""The operator's held quantities in host-authored text (#416 privacy
incident 2026-10-29).

Host research rows carried the operator's own share count of a held name
("... against the existing <n>-share position?") from 2026-09-25 into every
FEEDBACK. Nothing caught it: the account-data backstop reads fields, not
prose, and the published-text scan covered theses and research_inbox only.

This module finds a held quantity in text, never prints or stores one, and
replaces it with ``PLACEHOLDER``:

* a number adjacent to share(s), contract(s) or lot(s) (``<n> shares``,
  ``a <n>-share position``, ``<n> QKVQ shares``, ``shares: <n>``; never
  a strike before put or call) that equals, or is within rounding of, a quantity the
  private book holds or held for a held symbol the text (or its record)
  names; when it names none, a number of at least 10 that equals any
  holding exactly;
* the same number shape with any value when the text says it is held or
  the operator's (``our``, ``my``, ``his``, ``the operator's``, ``held``,
  ``existing``, ``we hold``, ``long``/``short``, ``in the account``),
  so a quantity the book never recorded is caught too.

An operator account value (follow-up, same day) is a money figure in text
that is

* tied to an account term (NLV, net liquidation, excess liquidity, buying
  power, available funds, maintenance or initial margin, margin
  requirement, account value or equity, equity with loan, settled cash);
* tied to a value term (cash, cash balance, market value, position value,
  worth, valued at, cost basis, average cost, P&L, realized or unrealized,
  gain, loss, premium received or paid) in a clause that says it is held
  or the operator's, reads IBKR, or carries a held quantity;
* in a portfolio-note line (``Unrealized P&L: -$900``);
* or, with at least six significant digits and not a price (after at,
  price, close, strike, target, average, per; before per share), equal at
  the text's own
  precision to a money figure of the private book (position values, cost
  bases, unrealized P&L, cash balances, lot costs and P&L, option episode
  premiums and P&L, realized flows, income);

and is replaced with ``VALUE_PLACEHOLDER``. A price per share, a strike and
a company's own figures stay.

A company's own figures stay: ``10 million shares`` repurchased, a
warrant for ``1,693,745 shares`` (not held, no holder words), diluted share
counts, a company's cash balance or market value. The quantities come from the private book
(``<private root>/book.sqlite``: position snapshots and stock lots of every
date), opened read-only; ``SOVEREIGN_PRIVATE_ROOT`` points elsewhere (tests
point it at nothing). Without a readable book only the held-phrasing rule
applies (fallback executors).

Callers: every Mac writer of a published, host-readable file
(``redact_document``: host_input/FEEDBACK.json, host_staging/FEEDBACK.json,
host_input/NEXT_RUN.json; ``redact_text``: rendered theses, the public
brain report), DQ2 (``held_pointers``) and the gated admission revision
held_quantity_text (runtime/held_quantity_cutover.py). Read models stay
local and keep the raw text.
"""
from __future__ import annotations

from .profile_paths import local_state_dir

from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import lru_cache
import math
import os
from pathlib import Path
import re
import sqlite3
from typing import Any, Iterable, Mapping

PLACEHOLDER = "[held quantity]"
VALUE_PLACEHOLDER = "[account value]"
QUANTITY = "held_quantity"
VALUE = "account_value"
PRIVATE_ROOT_ENV = "SOVEREIGN_PRIVATE_ROOT"
DEFAULT_PRIVATE_ROOT = Path.home() / ".local" / "share" / "sovereign-private"
BOOK_NAME = "book.sqlite"
# FEEDBACK key recording when the Mac first published redacted text
# (DQ2 scans host files written after it).
MARKER_KEY = "held_quantity_redaction"

_TICKER = r"(?-i:[A-Z][A-Z0-9]{0,5}(?:\.[A-Z])?)"
_NUMBER = (r"(?<![\w.,$\u20ac\u00a3#/])(?P<num>\d{1,3}(?:,\d{3})+|\d+)"
           r"(?:\.(?P<dec>\d+))?(?P<k>\s?[kK](?![A-Za-z]))?")
_GAP_WORDS = (r"(?:held|existing|owned|long|short|common|stock|underlying|"
              r"option|options|call|put|" + _TICKER + r")")
# "2029 share price" is a price, never a share count (#960).
_UNIT = r"(?P<unit>shares?(?!\s+prices?\b)|contracts?|lots?)\b"
_AFTER = re.compile(
    _NUMBER + r"(?P<gap>(?:[\s-]+" + _GAP_WORDS + r"){0,2})[\s-]*" + _UNIT,
    re.I)
_BEFORE = re.compile(
    r"\b(?P<unit>shares?|contracts?)(?:\s+(?:held|owned|of\s+" + _TICKER
    + r"))?\s*[:=]\s*[~\u2248]?\s*" + _NUMBER, re.I)
_HOLDER = re.compile(
    r"\b(?:our|my|his|your|(?:the\s+)?(?:operator|account)['\u2019]s|held|"
    r"holds?|holding|own(?:s|ed)?|existing|long(?!-)|short(?!-)|"
    r"we\s+(?:hold|own|are)|"
    r"in\s+(?:the|our|my|his)\s+(?:account|portfolio|book))\b", re.I)
_ISSUER_SHARES_BEFORE = re.compile(
    r"\b(?:(?:weighted[-\s]+average(?:\s+(?:basic|diluted))?|"
    r"basic(?:\s+and\s+diluted)?|diluted)\s+shares(?:\s+outstanding)?|"
    r"shares\s+outstanding|outstanding(?:\s+common)?\s+shares)\s*[:=]?\s*$",
    re.I)
_ISSUER_SHARES_AFTER = re.compile(r"^\s+outstanding\b", re.I)
_LOANS_HELD = re.compile(
    r"\bloans?\s+held\s+for\s+(?:investment|sale)\b", re.I)
# An issuer's own balance sheet ("FixtureQjz held $352.3B in cash"): a
# held/holds whose subject is a proper noun other than a person or the
# account is the company's, never the operator's (#929).
_ISSUER_SUBJECT = re.compile(
    r"\b(?!(?:I|We|You|He|She|They|It|The|This|That|Operator|Account|IBKR)\b)"
    r"[A-Z][A-Za-z&'.-]*\s+$")
_ISSUER_HOLDS = re.compile(r"^(?:held|holds)$", re.I)
# A contract multiplier ("strike x $100 x contracts") is not an amount (#929).
_MULTIPLY_BEFORE = re.compile(r"[\u00d7*]\s*$")
_MULTIPLY_AFTER = re.compile(r"^\s*[\u00d7*]")
# The right side of a ratio ("a 1:2 share conversion") is never a size (#901).
_RATIO_SIDE_BEFORE = re.compile(r"\d:$")
# A day of the month right after its month ("as of October 31 share count")
# is a date, not a quantity that happens to equal a holding (#907).
_MONTH_BEFORE = re.compile(
    r"\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|"
    r"july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|"
    r"dec(?:ember)?)\.?\s+$", re.I)
# Money: a currency mark before or after, or a multiplier word.
_MONEY = re.compile(
    r"(?<![\w.,#/])(?P<sign>[-\u2212+]\s?)?"
    r"(?P<cur>[$\u20ac\u00a3]|(?:USD|EUR|GBP|CHF|CZK)\s?)?"
    r"(?P<num>\d{1,3}(?:,\d{3})+|\d+)(?:\.(?P<dec>\d+))?"
    r"(?:\s?(?P<mult>[kKmM](?![A-Za-z])|thousand|million|mn|bn|billion))?"
    r"(?:\s?(?P<code>USD|EUR|GBP|CHF|CZK)\b)?")
_ACCOUNT_TERMS = re.compile(
    r"\b(?:NLV|net\s+liquidation(?:\s+value)?|excess\s+liquidity|"
    r"buying\s+power|available\s+funds|maintenance\s+margin|initial\s+margin|"
    r"margin\s+requirements?|account\s+(?:value|equity|balance)|"
    r"equity\s+with\s+loan|gross\s+position\s+value|settled\s+cash)\b",
    re.I)
_VALUE_TERMS = re.compile(
    # An issuer's free, operating or discounted cash flow, a cash-flow
    # valuation and a market value per share are public (#960); "my cash
    # flow" is not.
    r"\b(?:(?<!free\s)(?<!operating\s)(?<!discounted\s)"
    r"cash(?![-\s]+flows?\s+(?:valuation|model|yield)\b)(?:\s+balance)?|"
    r"market\s+value(?!\s*(?:/\s*|per\s+)share)|position\s+value|worth|"
    r"valued\s+at|cost\s+basis|average\s+(?:share\s+)?cost|avg\s+cost|"
    r"p&l|pnl|unreali[sz]ed|reali[sz]ed|gains?|loss(?:es)?|"
    r"premiums?\s+(?:received|collected|paid))\b", re.I)
# "IBKR last" or an IBKR quote, bid or chain is a public price source (#960).
_ACCOUNT_READ = re.compile(
    r"\b(?:IBKR(?!\s+(?:last(?=\s*[,.;)]|\s+(?:price|trade|of|at|was)\b)"
    r"|quotes?|bid|ask|mid|chains?|prices?)\b)"
    r"|the\s+account)\b", re.I)
# A figure right after a quote word ("bid at or below $145", "the IBKR last
# of $322.44") is a price, never an account value without account terms.
_QUOTE_BEFORE = re.compile(
    r"\b(?:bid|ask|last|strike|(?:limit|quoted?)\s+price)\s+(?:price\s+)?"
    r"(?:(?:at\s+or\s+)?(?:below|above|under|over)\s+|of\s+|at\s+|near\s+)?$",
    re.I)
# A portfolio-note line: "Unrealized P&L: -$900", "- Cash balance: $12,000".
_VALUE_LABEL = re.compile(
    r"(?:^|\n)\s*(?:[-*]\s*)?(?:[\w'&]+\s+){0,3}?(?:cash(?:\s+balance)?|"
    r"market\s+value|position\s+value|cost\s+basis|average\s+(?:share\s+)?"
    r"cost|avg\s+cost|(?:(?:un)?reali[sz]ed\s+)?(?:share\s+)?"
    r"(?:p&l|pnl|gain|loss)|nlv|net\s+liquidation(?:\s+value)?|"
    r"buying\s+power|excess\s+liquidity|available\s+funds|"
    r"margin(?:\s+requirement)?|account\s+value)\s*:\s*"
    r"(?:approximately\s+|about\s+|approx\.?\s+|around\s+)?[~\u2248]?\s*$",
    re.I)
# A price per share, a strike or a target is public, never a book figure.
_PRICE_BEFORE = re.compile(
    r"\b(?:at|price[sd]?|priced|close[sd]?|trades?|traded|strike|target|"
    r"average|averages|EPS|per)\s*(?:about|around|near|of)?\s*$", re.I)
_PRICE_AFTER = re.compile(r"^\s*(?:per\s+share|a\s+share|/\s?sh)", re.I)
# A rate is never an amount: "USD 3.83%" (#901, IBKR's public cash rates).
_PERCENT_AFTER = re.compile(r"^\s?%")
# A tier threshold of a rate schedule ("3.83% above USD 10k"): public
# pricing when the clause states a rate and names no owner (#901).
_TIER_BEFORE = re.compile(
    r"\b(?:above|over|below|under|beyond|exceeding|up\s+to|first|"
    r"in\s+excess\s+of)\s*$", re.I)
_RATE = re.compile(r"\d\s?%")
_VALUE_WINDOW = 60
# Book-figure matching alone needs this much precision in the text.
_VALUE_MIN_DIGITS = 6
_TICKERS = re.compile(r"\b" + _TICKER + r"\b")
_CLAUSE_END = re.compile(r"[.;!?\n]\s")
_HOLDER_WINDOW = 48
# A text naming no held symbol: only an exact holding of at least this many
# counts (small counts and round numbers are everyday market figures).
_BARE_MIN = 10
# Keys whose string values are identifiers, digests or links, never prose.
_SKIP_KEY = re.compile(r"(?:^|_)(?:id|ids|sha256|hash|digest|url|path)$|"
                       r"^(?:record_id|cycle_id|candidate_id)$", re.I)


@dataclass(frozen=True)
class Held:
    """Quantities per symbol (absolute, current and historical) and the
    book's money figures. Never serialized or printed."""

    by_symbol: Mapping[str, frozenset[float]] = field(default_factory=dict)
    # The book's money figures (absolute): account values, never prices.
    money: frozenset[float] = frozenset()

    @property
    def symbols(self) -> frozenset[str]:
        return frozenset(self.by_symbol)

    def values_for(self, symbols: Iterable[str]) -> frozenset[float]:
        return frozenset().union(*(self.by_symbol.get(s, frozenset())
                                   for s in symbols))

    @property
    def everything(self) -> frozenset[float]:
        return self.values_for(self.by_symbol)


NONE = Held()


def private_root() -> Path:
    value = os.environ.get(PRIVATE_ROOT_ENV)
    return (Path(value).expanduser() if value
            else local_state_dir(DEFAULT_PRIVATE_ROOT))


def _symbol(value: Any) -> str:
    text = str(value or "").strip().upper()
    return text.split()[0] if text else ""


# Account money columns of the private book (never prices or strikes).
_MONEY_COLUMNS = {
    "position_snapshots": ("position_value", "cost_basis_money",
                           "fifo_pnl_unrealized"),
    "position_lots": ("position_value", "cost_basis_money",
                      "fifo_pnl_unrealized"),
    "cash_balances": ("ending_cash", "ending_settled_cash"),
    "stock_lots": ("cost", "realized_trade", "realized_base",
                   "unrealized_trade", "unrealized_base"),
    "option_episodes": ("premium_received", "premium_paid",
                        "premium_open_base", "close_value", "pnl_trade",
                        "pnl_base"),
    "realized_flows": ("amount", "amount_base"),
    "income_allocations": ("amount", "amount_base"),
}


@lru_cache(maxsize=4)
def _load(path: str, _mtime_ns: int, _size: int) -> Held:
    by_symbol: dict[str, set[float]] = {}
    money: set[float] = set()

    def add(symbol: Any, value: Any) -> None:
        name = _symbol(symbol)
        try:
            number = abs(float(value))
        except (TypeError, ValueError):
            return
        if name and number > 0 and math.isfinite(number):
            by_symbol.setdefault(name, set()).add(number)

    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error:
        return NONE
    try:
        tables = {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "position_snapshots" in tables:
            for symbol, underlying, category, position in connection.execute(
                    "SELECT symbol, underlying, asset_category, position "
                    "FROM position_snapshots"):
                if category == "STK":
                    add(symbol, position)
                add(underlying, position)
        if "stock_lots" in tables:
            for symbol, opened, remaining in connection.execute(
                    "SELECT symbol, qty_open, remaining FROM stock_lots"):
                add(symbol, opened)
                add(symbol, remaining)
        for table, wanted in _MONEY_COLUMNS.items():
            if table not in tables:
                continue
            present = {row[1] for row in connection.execute(
                f"PRAGMA table_info({table})")}
            columns = [name for name in wanted if name in present]
            if not columns:
                continue
            for row in connection.execute(
                    f"SELECT {', '.join(columns)} FROM {table}"):
                for value in row:
                    try:
                        number = round(abs(float(value)), 2)
                    except (TypeError, ValueError):
                        continue
                    if number >= 1 and math.isfinite(number):
                        money.add(number)
    except sqlite3.Error:
        return NONE
    finally:
        connection.close()
    return Held({name: frozenset(values) for name, values in by_symbol.items()},
                frozenset(money))


def load_held(root: Path | str | None = None) -> Held:
    """The private book's held quantities, read-only; ``NONE`` when the
    book is missing or unreadable."""
    path = (Path(root) if root is not None else private_root()) / BOOK_NAME
    try:
        stat = path.stat()
    except OSError:
        return NONE
    return _load(str(path.resolve()), stat.st_mtime_ns, stat.st_size)


# ------------------------------------------------------------------ text

def _value(match: re.Match[str]) -> float:
    number = float(match.group("num").replace(",", "")
                   + (f".{match.group('dec')}" if match.group("dec") else ""))
    return number * 1000 if match.group("k") else number


def _rounded(quantity: float) -> set[float]:
    """The ways text rounds a quantity: exact, to 2 or 3 significant
    figures, to the nearest 10 or 100 (from 100 up)."""
    out = {quantity, float(round(quantity))}
    if quantity >= 100:
        digits = int(math.floor(math.log10(quantity))) + 1
        for keep in (2, 3):
            out.add(float(round(quantity, keep - digits)))
        out.update({float(round(quantity, -1)), float(round(quantity, -2))})
    return out


def _matches(value: float, quantities: frozenset[float]) -> bool:
    return any(abs(value - rounded) < 1e-6
               for quantity in quantities for rounded in _rounded(quantity))


def _clause(text: str, start: int, end: int) -> tuple[int, int]:
    """The sentence or clause around ``[start, end)``."""
    left = max((m.end() for m in _CLAUSE_END.finditer(text, 0, start)),
               default=0)
    right = next((m.start() + 1 for m in _CLAUSE_END.finditer(text, end)),
                 len(text))
    return left, right


def _candidates(text: str) -> list[tuple[int, int, re.Match[str]]]:
    """(number start, number end, match) per quantity-shaped number."""
    out = []
    for pattern in (_AFTER, _BEFORE):
        for match in pattern.finditer(text):
            out.append((match.start("num"), match.end("num"), match))
    return sorted({(start, end): (start, end, match)
                   for start, end, match in out}.values(),
                  key=lambda row: row[0])


def held_spans(text: str, held: Held = NONE,
               symbols: Iterable[str] = ()) -> list[tuple[int, int]]:
    """``(start, end)`` of each held quantity's number in ``text``.
    ``symbols``: the symbols the surrounding record is about."""
    if not isinstance(text, str) or not text:
        return []
    named = {token for token in _TICKERS.findall(text)} | {
        _symbol(s) for s in symbols if _symbol(s)}
    held_named = named & held.symbols
    spans = []
    for start, end, match in _candidates(text):
        left, right = _clause(text, start, end)
        window = text[max(left, start - _HOLDER_WINDOW):min(
            right, match.end() + _HOLDER_WINDOW)]
        value = _value(match)
        if value == 0:
            continue    # no nonzero digit: a placeholder, not data
        if _RATIO_SIDE_BEFORE.search(text[max(0, start - 2):start]):
            continue
        issuer_metric = (
            _ISSUER_SHARES_BEFORE.search(text[max(left, start - _HOLDER_WINDOW):start])
            or _ISSUER_SHARES_AFTER.search(text[match.end():right])
        ) and not (_HOLDER.search(text[left:right]) or _ACCOUNT_READ.search(text[left:right]))
        date_day = (value == int(value) and 1 <= value <= 31
                    and _MONTH_BEFORE.search(text[max(0, start - 12):start]))
        known_quantity = (
            _matches(value, held.values_for(held_named)) if held_named
            else value >= _BARE_MIN and value in held.everything
        )
        if _HOLDER.search(window) or _ACCOUNT_READ.search(window) or (
                known_quantity and not issuer_metric and not date_day):
            spans.append((start, end))
    return spans


_MULTIPLIERS = {"k": 1e3, "thousand": 1e3, "m": 1e6, "mn": 1e6,
                "million": 1e6, "bn": 1e9, "billion": 1e9}


def _money(match: re.Match[str]) -> tuple[float, int]:
    """(absolute value, significant digits as written: an integer's
    trailing zeros are not significant, a decimal's are)."""
    whole = match.group("num").replace(",", "")
    digits = (whole + match.group("dec")).lstrip("0") if match.group("dec") \
        else whole.strip("0")
    number = float(match.group("num").replace(",", "")
                   + (f".{match.group('dec')}" if match.group("dec") else ""))
    multiplier = _MULTIPLIERS.get((match.group("mult") or "").lower(), 1.0)
    return number * multiplier, len(digits) or 1


def _same_at(value: float, figure: float, digits: int) -> bool:
    if value <= 0 or figure <= 0:
        return False
    scale = digits - int(math.floor(math.log10(figure))) - 1
    return abs(round(figure, scale) - value) <= 10 ** (-scale) / 2 + 1e-9


def book_money(value: float, digits: int, held: Held = NONE) -> bool:
    """A figure with at least ``_VALUE_MIN_DIGITS`` significant digits
    (``digits``, as written) equal at that precision to a money figure of
    the private book."""
    value = abs(value)
    return value >= 100 and digits >= _VALUE_MIN_DIGITS and any(
        _same_at(value, figure, digits) for figure in held.money)


def account_spans(text: str, held: Held = NONE,
                  quantities: Iterable[tuple[int, int]] = ()
                  ) -> list[tuple[int, int]]:
    """``(start, end)`` of each operator account value in ``text`` (the
    figure with its sign, currency and multiplier). ``quantities``: held
    quantity spans of the same text (a clause holding one is the
    account's)."""
    if not isinstance(text, str) or not text:
        return []
    quantities = list(quantities)
    spans = []
    for match in _MONEY.finditer(text):
        if not any(match.group(name) for name in ("cur", "mult", "code")) \
                and not _ACCOUNT_TERMS.search(
                    text[max(0, match.start() - 32):match.start()]):
            continue
        start, end = match.start(), match.end()
        if _PERCENT_AFTER.match(text[end:end + 2]):
            continue
        if (_MULTIPLY_BEFORE.search(text[max(0, start - 3):start])
                or _MULTIPLY_AFTER.match(text[end:end + 3])):
            continue
        value, digits = _money(match)
        if value == 0:
            continue    # no nonzero digit: a placeholder, not data
        left, right = _clause(text, start, end)
        window = text[max(left, start - _VALUE_WINDOW):min(
            right, end + _VALUE_WINDOW)]
        holder_context = text[left:right] if _LOANS_HELD.search(window) else window
        loan_labels = [(m.start(), m.end()) for m in _LOANS_HELD.finditer(holder_context)]
        named = bool(
            any(not any(a <= m.start() and m.end() <= b for a, b in loan_labels)
                and not (_ISSUER_HOLDS.match(m.group(0)) and _ISSUER_SUBJECT.search(
                    holder_context[max(0, m.start() - 40):m.start()]))
                for m in _HOLDER.finditer(holder_context))
            or any(left <= a < right for a, _b in quantities)
        )
        owned = named or bool(_ACCOUNT_READ.search(holder_context))
        tier = (not named
                and _TIER_BEFORE.search(text[max(0, start - 20):start])
                and _RATE.search(text[left:right]))
        price = bool(_PRICE_BEFORE.search(text[max(0, start - 24):start])
                     or _PRICE_AFTER.search(text[end:end + 16]))
        quote = bool(_QUOTE_BEFORE.search(text[max(0, start - 32):start]))
        if _ACCOUNT_TERMS.search(window) or _VALUE_LABEL.search(
                text[max(0, start - 64):start]) or (
                owned and not tier and not quote
                and _VALUE_TERMS.search(window)) or (
                not price and book_money(value, digits, held)):
            spans.append((start, end))
    return spans


def private_spans(text: str, held: Held = NONE, symbols: Iterable[str] = ()
                  ) -> list[tuple[int, int, str]]:
    """``(start, end, kind)`` of each held quantity (``QUANTITY``) and
    account value (``VALUE``) in ``text``, without overlaps."""
    quantities = held_spans(text, held, symbols)
    found = [(a, b, QUANTITY) for a, b in quantities] + [
        (a, b, VALUE) for a, b in account_spans(text, held, quantities)]
    out: list[tuple[int, int, str]] = []
    for start, end, kind in sorted(found):
        if out and start < out[-1][1]:
            continue
        out.append((start, end, kind))
    return out


def redact_text(text: str, held: Held = NONE,
                symbols: Iterable[str] = ()) -> tuple[str, int]:
    """``text`` with each held quantity replaced by ``PLACEHOLDER`` and each
    account value by ``VALUE_PLACEHOLDER``, and how many were replaced."""
    spans = private_spans(text, held, symbols)
    for start, end, kind in reversed(spans):
        text = text[:start] + (PLACEHOLDER if kind == QUANTITY
                               else VALUE_PLACEHOLDER) + text[end:]
    return text, len(spans)


def _context(value: Mapping[str, Any], inherited: tuple[str, ...]
             ) -> tuple[str, ...]:
    names = tuple(_symbol(value.get(key)) for key in (
        "symbol", "underlying", "instrument", "ticker")
        if isinstance(value.get(key), str) and _symbol(value.get(key)))
    return names or inherited


# Numeric fields that state a position's size (DQ2 --local, #416 rounds 4
# and 5): a key, lowercase without underscores or hyphens, that is or ends
# with one of these words.
_SIZE_WORDS = (
    "quantity", "qty", "position", "shares", "contracts", "size", "units",
    "lots", "holding", "held", "sharecount", "contractcount", "unitcount",
    "lotcount",
)
# Sizes that describe the market or the contract, never a holding.
_NOT_HOLDING_SIZES = frozenset({
    "bidsize", "asksize", "lastsize", "ticksize", "lotsize", "contractsize",
    "minsize", "displaysize", "marketsize", "tradesize", "volumesize",
})
# Containers whose ticker keys map straight to a size
# (``{"positions": {"QRS": 1234}}``).
_HOLDING_CONTAINERS = frozenset({
    "positions", "holdings", "holding", "portfolio", "book", "held",
})
# Containers where an order, trade or instruction states its own size (the
# host-task.md PRIVATE BOOK exceptions, operator decision D2): not a
# holding, unless the row is a positions read inside them.
_INSTRUCTION_KEYS = frozenset({
    "open_orders", "orders", "trades", "order_instructions", "instructions",
    "instruction", "legs", "order_instruction_activity",
    "instruction_lifecycle_updates", "saved_order_instructions",
})
_DESCRIPTION_KEYS = ("contract_description", "contractDesc")
# A number as text may write it: thousands separators, a sign, a fraction,
# an exponent.
_NUMBER_TEXT = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:e[-+]?\d+)?", re.I)


def _folded(key: Any) -> str:
    return str(key).replace("_", "").replace("-", "").lower()


def _size_key(key: Any) -> bool:
    folded = _folded(key)
    return folded not in _NOT_HOLDING_SIZES and folded.endswith(_SIZE_WORDS)


def _size(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        text = re.sub(r"[,_'\s\u00a0\u202f]", "", value)
        if not _NUMBER_TEXT.fullmatch(text):
            return None
        try:
            number = float(text)
        except ValueError:
            return None
    else:
        return None
    return abs(number) if math.isfinite(number) else None


def numeric_held_pointers(document: Any, held: Held = NONE) -> list[str]:
    """JSON pointer of every numeric size of a held symbol whose absolute
    value, at least ``_BARE_MIN`` and rounded to a whole number if it has
    a fraction, is a current or historical quantity of that symbol in the
    private book, or the way text rounds one (``_rounded``). A size is a field whose key is size-like (quantity,
    qty, position, shares, contracts, size, units, lots, ...; market and
    contract sizes excepted) in a row that names the symbol (its symbol,
    underlying, ticker or contract description, an ancestor's, or a ticker
    key it sits under, a list included), or a number under a ticker key of
    a size-like or holdings container (``{"positions": {"QRS": n}}``). A
    number may be written as text, with separators, a fraction or an
    exponent. Order, trade and instruction rows state their own size (the
    PRIVATE BOOK exceptions) unless they sit in a positions read; a row
    with an order_id or trade_id is one in a bare list too, and a semantic
    patch operation's value and expected are read at its target path."""
    if not held.by_symbol:
        return []
    found: list[str] = []
    forms: dict[tuple[str, ...], frozenset[float]] = {}

    def hit(value: Any, symbols: tuple[str, ...]) -> bool:
        size = _size(value)
        if size is None or size < _BARE_MIN or not symbols:
            return False
        if symbols not in forms:
            forms[symbols] = frozenset(
                round(rounded, 6) for quantity in held.values_for(symbols)
                for rounded in _rounded(quantity))
        # A fraction does not hide the whole number it rounds to.
        return (round(size, 6) in forms[symbols]
                or float(round(size)) in forms[symbols])

    def ticker(key: Any) -> str:
        symbol = _symbol(key)
        return symbol if symbol in held.by_symbol else ""

    def walk(node: Any, pointer: str, path: tuple[str, ...],
             symbols: tuple[str, ...]) -> None:
        instruction = bool(set(path) & _INSTRUCTION_KEYS) and (
            "positions" not in path)
        container = path[-1] if path else ""
        holding_map = _size_key(container) or (
            _folded(container) in _HOLDING_CONTAINERS)
        if isinstance(node, Mapping):
            own = _context(node, ()) or tuple(
                _symbol(node[key]) for key in _DESCRIPTION_KEYS
                if isinstance(node.get(key), str) and _symbol(node[key]))
            symbols = own or symbols
            # A semantic patch operation's value and expected sit at its
            # target path; an order or trade row is one by its own id even
            # in a bare list (a repair's evidence, #953).
            target = tuple(part for part in node["path"].split("/")
                           if part and not part.isdigit()) if isinstance(
                node.get("op"), str) and isinstance(node.get("path"), str) \
                else None
            row = ("order_id" in node or "trade_id" in node) and (
                "positions" not in path)
            for key, child in node.items():
                if target is not None and key in ("value", "expected"):
                    walk(child, f"{pointer}/{key}", path + target, symbols)
                    continue
                symbol = ticker(key)
                if not (instruction or row) and (
                        (_size_key(key) and hit(child, symbols))
                        or (symbol and holding_map
                            and hit(child, (symbol,)))):
                    found.append(f"{pointer}/{key}")
                    continue
                walk(child, f"{pointer}/{key}", path + (str(key),),
                     (symbol,) if symbol and isinstance(
                         child, (Mapping, list)) else symbols)
        elif isinstance(node, list):
            for index, child in enumerate(node):
                if not instruction and not isinstance(child, (
                        Mapping, list)) and _size_key(container) and hit(
                            child, symbols):
                    found.append(f"{pointer}/{index}")
                    continue
                walk(child, f"{pointer}/{index}", path, symbols)

    walk(document, "", (), ())
    return found


# A held option contract named without a quantity ("the exact held <expiry>
# <strike> put", #950): an owner word in the clause of a strike-and-right
# phrase or an OCC symbol. "holding" and "owns" are left out: they mostly
# describe the stock beside a public option ("holding and rejecting a call").
# DQ2 and the host's preflight read it; the admission matcher does not.
_CONTRACT_OWNER = re.compile(
    r"\b(?:our|my|his|your|(?:the\s+)?(?:operator|account)['\u2019]s|held|"
    r"existing|we\s+(?:hold|own)|"
    r"in\s+(?:the|our|my|his)\s+(?:account|portfolio|book))\b", re.I)
_CONTRACT = re.compile(
    r"(?<![\w.])\$?\d+(?:\.\d+)?(?:[\s-]strike)?\s+(?:puts?|calls?)\b|"
    r"\b(?-i:[A-Z]{1,6})\s?\d{6}(?-i:[CP])\d{8}\b", re.I)


def contract_spans(text: str) -> list[tuple[int, int]]:
    """``(start, end)`` of each option contract ``text`` says is held."""
    if not isinstance(text, str) or not text:
        return []
    spans = []
    for match in _CONTRACT.finditer(text):
        left, right = _clause(text, match.start(), match.end())
        if _CONTRACT_OWNER.search(text[max(left, match.start() - _HOLDER_WINDOW):
                                       min(right, match.end() + _HOLDER_WINDOW)]):
            spans.append((match.start(), match.end()))
    return spans


def contract_pointers(document: Any) -> list[str]:
    """JSON pointer of every string value naming a held contract (the
    walk of ``private_pointers``)."""
    found: list[str] = []

    def walk(node: Any, pointer: str) -> None:
        if isinstance(node, Mapping):
            for key, child in node.items():
                if isinstance(child, str) and _SKIP_KEY.search(str(key)):
                    continue
                walk(child, f"{pointer}/{key}")
        elif isinstance(node, list):
            for index, child in enumerate(node):
                walk(child, f"{pointer}/{index}")
        elif isinstance(node, str) and contract_spans(node):
            found.append(pointer or "/")

    walk(document, "")
    return found


def held_pointers(document: Any, held: Held = NONE) -> list[str]:
    """JSON pointer of every string value holding a held quantity or an
    account value."""
    return [pointer for pointer, _kinds in private_pointers(document, held)]


def private_pointers(document: Any, held: Held = NONE
                     ) -> list[tuple[str, frozenset[str]]]:
    """``(JSON pointer, kinds)`` of every string value holding a held
    quantity or an account value."""
    found: list[tuple[str, frozenset[str]]] = []

    def walk(node: Any, pointer: str, symbols: tuple[str, ...]) -> None:
        if isinstance(node, Mapping):
            symbols = _context(node, symbols)
            for key, child in node.items():
                if isinstance(child, str) and _SKIP_KEY.search(str(key)):
                    continue
                walk(child, f"{pointer}/{key}", symbols)
        elif isinstance(node, list):
            for index, child in enumerate(node):
                walk(child, f"{pointer}/{index}", symbols)
        elif isinstance(node, str):
            kinds = frozenset(kind for _a, _b, kind in private_spans(
                node, held, symbols))
            if kinds:
                found.append((pointer or "/", kinds))

    walk(document, "", ())
    return found


def redact_document(document: Any, held: Held = NONE) -> tuple[Any, int]:
    """A copy of ``document`` with every string value redacted, and the
    count of quantities replaced. Keys and non-string values are kept."""
    count = 0

    def walk(node: Any, symbols: tuple[str, ...], key: str = "") -> Any:
        nonlocal count
        if isinstance(node, Mapping):
            symbols = _context(node, symbols)
            return {k: walk(v, symbols, str(k)) for k, v in node.items()}
        if isinstance(node, list):
            return [walk(v, symbols, key) for v in node]
        if isinstance(node, str) and not _SKIP_KEY.search(key):
            text, replaced = redact_text(node, held, symbols)
            count += replaced
            return text
        return node

    return walk(document, ()), count


def redact_published(document: Any, root: Path | str | None = None
                     ) -> tuple[Any, int]:
    """``redact_document`` with the private book of ``root`` (default
    ``private_root()``)."""
    from .host_payload_refs import compact, expand, has_encoding

    encoded = has_encoding(document)
    # Restore every logical occurrence before applying its privacy context.
    redacted, count = redact_document(
        expand(document) if encoded else document, load_held(root))
    return (compact(redacted) if encoded else redacted), count


def redact_diagnostics(value: Any) -> Any:
    """A Mac-written diagnostic (a warning, a quarantine row, a refusal
    reason or code, or a list or mapping of them) with every held quantity
    and account value replaced, as ``redact_published`` does for a published
    file. Diagnostics echo host text and stored state (an opportunity
    question, a supplied value), so every sink that hashes or publishes one
    calls this first: admission's result, the canonical file's
    ``staging_admission``, the rejection ledger and the journal's refusal
    records (incident 2026-10-30)."""
    redacted, _count = redact_published(value)
    return redacted


_FIGURE = (r"(?:[-\u2212+]\s?)?(?:[$\u20ac\u00a3]|(?:usd|eur|gbp|chf|czk)\s?)?"
           r"\d[\d,]*(?:\.\d+)?(?:\s?(?:k|m|thousand|million|mn|bn|billion))?"
           r"(?:\s?(?:usd|eur|gbp|chf|czk))?")


def redaction_equal(left: str, right: str) -> bool:
    """True when two texts are the same except where one carries a
    redaction placeholder and the other a figure: a stored copy and the
    host's copy of it from a redacted FEEDBACK. Case-sensitive: callers
    fold both first."""
    if left == right:
        return True
    marks = [PLACEHOLDER, VALUE_PLACEHOLDER]
    marks += [mark.casefold() for mark in marks]
    for text, other in ((left, right), (right, left)):
        if not any(mark in text for mark in marks):
            continue
        pattern = re.escape(text)
        for mark in marks:
            pattern = pattern.replace(re.escape(mark), f"(?:{_FIGURE}|"
                                      f"{re.escape(mark)})")
        if re.fullmatch(pattern, other, re.I):
            return True
    return False


# ----------------------------------------------------------- ratios

# A percentage or a ratio ("12.5%", "~30%", "1.23x").
_RATIO = re.compile(
    r"(?<![\w.])[~\u2248]?[+\-\u2212]?\d+(?:\.\d+)?\s?(?:%|x\b)")
# The account's own scope: alone enough.
_ACCOUNT_SCOPE = re.compile(
    r"\b(?:NAV|NLV|net\s+liquidation|gross\s+leverage|TWR|"
    r"of\s+(?:the|his|our|my|operator['\u2019]s)\s+(?:portfolio|account|"
    r"book))\b", re.I)
# A share of something, and whose: both needed.
_RATIO_METRIC = re.compile(
    r"\b(?:allocation|weight(?:ing)?|exposure|concentration|leverage|"
    r"share|returns?|drawdown|performance)\b", re.I)
_RATIO_OWNER = re.compile(
    r"\b(?:account|portfolio|book|IBKR|his|our|my|operator['\u2019]s|"
    r"long(?!-)|(?:stock|option)\s+positions?)\b", re.I)
# A rule, a cap or an example is not the account's figure.
_RATIO_RULE = re.compile(
    r"\b(?:cap|caps|capped|limit|limits|threshold|trigger|max(?:imum)?|"
    r"min(?:imum)?|at\s+most|at\s+least|above|below|exceed\w*|"
    r"more\s+than|less\s+than|up\s+to|no\s+more\s+than|target|e\.g\.|"
    r"for\s+example|such\s+as|if|when|flag|stress|scenarios?|shock|"
    r"hypothetical)\b|\b(?:min|max)_\w+", re.I)
# A public rate or price is not the account's: interest, benchmark, yield.
_RATIO_PUBLIC = re.compile(
    r"\b(?:interest|rates?|BM|benchmark|yields?|coupon|fees?|commissions?|"
    r"spread|borrow\w*|lend\w*|pay|earn)\b", re.I)


def _ratio_scoped(context: str) -> bool:
    return bool(_ACCOUNT_SCOPE.search(context) or (
        _RATIO_METRIC.search(context) and _RATIO_OWNER.search(context)))


def ratio_spans(text: str, context: str = "") -> list[tuple[int, int]]:
    """``(start, end)`` of each account-derived percentage or ratio in
    ``text``: tied, in its clause or ``context`` (a Markdown heading or
    lead-in), to the account's scope (NAV, net liquidation, gross
    leverage, TWR, "of the portfolio"), or to a share metric (allocation,
    weight, exposure, concentration, leverage, returns, drawdown) of the
    account, portfolio, book or his positions. A rule (cap, limit,
    threshold, above, if, for example, a stress scenario, a ``min_`` or
    ``max_`` parameter) or a public rate (interest, benchmark, yield, fee)
    is not one; a value without a nonzero digit is a placeholder."""
    if not isinstance(text, str) or not text:
        return []
    spans = []
    for match in _RATIO.finditer(text):
        if not re.search(r"[1-9]", match.group(0)):
            continue
        left, right = _clause(text, match.start(), match.end())
        clause = text[left:right]
        before = text[left:match.start()]
        if _RATIO_RULE.search(before) or _RATIO_PUBLIC.search(clause):
            continue
        if _ratio_scoped(clause) or _ratio_scoped(f"{context} {clause}"):
            spans.append((match.start(), match.end()))
    return spans


_HEADING = re.compile(r"^\s*#{1,6}\s+(.*)$")


def markdown_ratio_lines(text: str) -> list[int]:
    """1-based numbers of the Markdown lines holding an account-derived
    percentage or ratio; a list item or table row reads its section
    heading and lead-in line (the line before the list, ending in ``:``,
    or the table's header row) as context."""
    found = []
    heading, lead = "", ""
    for number, line in enumerate(text.split("\n"), 1):
        match = _HEADING.match(line)
        if match:
            heading, lead = match.group(1), ""
            continue
        stripped = line.strip()
        if not stripped:
            continue
        item = stripped.startswith(("-", "*", "|")) or re.match(
            r"\d+\.\s", stripped)
        if ratio_spans(line, f"{heading} {lead}" if item else heading):
            found.append(number)
        if not item:
            lead = stripped if stripped.endswith(":") else ""
        elif stripped.startswith("|") and not lead:
            lead = stripped
    return found


def stamp(previous: Any, count: int, now: datetime | None = None
          ) -> dict[str, Any]:
    """The FEEDBACK marker: when the Mac first published redacted text, when
    it first redacted its own diagnostics too (``diagnostics_since``, both
    kept from ``previous``), and how many figures this write replaced."""
    previous = previous if isinstance(previous, Mapping) else {}
    moment = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    stamp_now = moment.replace(microsecond=0).isoformat().replace(
        "+00:00", "Z")
    since = previous.get("since")
    diagnostics = previous.get("diagnostics_since")
    return {
        "since": since if isinstance(since, str) and since else stamp_now,
        "diagnostics_since": diagnostics if isinstance(diagnostics, str)
        and diagnostics else stamp_now,
        "replaced": count,
    }


__all__ = [
    "DEFAULT_PRIVATE_ROOT", "Held", "MARKER_KEY", "NONE", "PLACEHOLDER",
    "PRIVATE_ROOT_ENV", "QUANTITY", "VALUE", "VALUE_PLACEHOLDER",
    "account_spans", "book_money", "contract_pointers", "contract_spans",
    "held_pointers", "held_spans",
    "load_held", "markdown_ratio_lines", "numeric_held_pointers",
    "ratio_spans",
    "private_pointers", "private_root", "private_spans", "redact_document",
    "redact_diagnostics", "redact_published", "redact_text",
    "redaction_equal", "stamp",
]
