"""Raw IBKR position and account-summary shapes in committed files (#416
privacy incident 2026-10-30).

diagnostics/replay-20260926-ib2.json sat in the tree for a month with a raw
IBKR positions response (every row's market value, unrealized P&L and
position) because nothing looked at files outside the published host
files. This module finds the shapes, never their values:

* a position row: an object with a contract description
  (``contract_description``, ``contractDesc``) and a non-zero
  ``market_value``/``marketValue``, ``unrealized_pnl``/``unrealizedPnl``,
  ``avg_cost``/``avgCost``/``avgPrice`` or ``position``;
* an account-summary field: ``netliquidation``, ``excessliquidity``,
  ``buyingpower``, ``availablefunds``, ``equitywithloanvalue``,
  ``grosspositionvalue``, ``totalcashvalue``, margin requirements and the
  like (any case, underscores ignored) holding a non-zero number, directly
  or as its ``amount``/``value``.

Keys are compared case-insensitively without underscores. A zero, or a
value without a nonzero digit, is a placeholder. Only data files are read
(``DATA_SUFFIXES``): code and tests hold synthetic shapes on purpose.

Test fixtures that need the shape with non-zero figures (admission binds
a snapshot to its evidence call by equal values, so zeros would change
what the fixture tests) carry synthetic figures and say so in a
``SYNTHETIC_ACCOUNT_FIGURES.json`` next to them: each file's sha256, so a
file changed after the declaration counts as undeclared again. Only
declarations under ``runtime/fixtures/`` count.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterable, Mapping

DATA_SUFFIXES = (".json", ".jsonl", ".txt", ".md", ".csv", ".log", ".tsv")
SYNTHETIC_DECLARATION = "SYNTHETIC_ACCOUNT_FIGURES.json"
SYNTHETIC_SCOPE = "runtime/fixtures/"
_DESCRIPTION = frozenset({"contractdescription", "contractdesc"})
_POSITION_VALUES = frozenset({
    "marketvalue", "mktvalue", "unrealizedpnl", "realizedpnl", "avgcost",
    "averagecost", "avgprice", "position", "positionvalue",
})
_SUMMARY = frozenset({
    "netliquidation", "netliquidationvalue", "excessliquidity",
    "fullexcessliquidity", "lookaheadexcessliquidity", "buyingpower",
    "availablefunds", "fullavailablefunds", "equitywithloanvalue",
    "grosspositionvalue", "totalcashvalue", "settledcash", "accruedcash",
    "maintmarginreq", "fullmaintmarginreq", "initmarginreq",
    "fullinitmarginreq",
})
# IBKR's per-segment variants of a summary tag (``netliquidation-s``
# securities, ``-c`` commodities).
_SEGMENT = re.compile(r"[-_][sc]$", re.I)
# The parser's keys are the only source: the prefilter and the text
# detectors below are built from them, never written by hand (#416 round 5:
# a hand-written prefilter missed accrued_cash and hyphenated spellings the
# parser reads).
KNOWN_KEYS = _DESCRIPTION | _POSITION_VALUES | _SUMMARY
# Every shape needs one of these (a row its description, a field its tag).
_ANCHORS = tuple(sorted(_DESCRIPTION | _SUMMARY, key=len, reverse=True))


def _spelled(keys: Iterable[str]) -> str:
    """A key as text may spell it: any case, an underscore or a hyphen
    between any two letters, not inside a longer word."""
    return r"(?<![a-z0-9])(?:" + "|".join(
        r"[_\-]?".join(re.escape(char) for char in key)
        for key in sorted(keys, key=len, reverse=True)) + ")"


# A key and a non-zero figure in text that is not JSON.
_TEXT_ROW = re.compile(
    _spelled(_DESCRIPTION) + r"\W[^\n]{0,400}?" + _spelled(_POSITION_VALUES)
    + r"\W{1,4}-?\d*[1-9]", re.I)
_TEXT_SUMMARY = re.compile(
    _spelled(_SUMMARY) + r"(?:[-_][sc])?\W{1,30}?(?:amount\W{1,4})?"
    r"-?\d*[1-9]", re.I)


def may_hold_shapes(text: str) -> bool:
    """The cheap first look, derived from the parser's keys: a shape's
    anchor key survives as a substring once case, underscores and hyphens
    are folded away. A JSON escape (``\\u``) could hide one, so a text with
    one is always parsed."""
    if "\\u" in text:
        return True
    folded = text.lower().replace("_", "").replace("-", "")
    return any(key in folded for key in _ANCHORS)


def _key(value: Any) -> str:
    return str(value).replace("_", "").replace("-", "").lower()


def _summary_key(value: Any) -> bool:
    return _key(value) in _SUMMARY or _key(
        _SEGMENT.sub("", str(value))) in _SUMMARY


def _figure(value: Any) -> bool:
    """A non-zero number, as a number, a numeric string or its
    ``amount``/``value``."""
    if isinstance(value, Mapping):
        return any(_figure(value.get(name)) for name in ("amount", "value"))
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        text = value.replace(",", "").strip()
        return bool(re.fullmatch(r"[-+]?\d*\.?\d+(?:e[-+]?\d+)?", text, re.I)
                    and re.search(r"[1-9]", text.split("e")[0].split("E")[0]))
    return False


def shape_pointers(document: Any) -> list[str]:
    """JSON pointer of every raw position row and account-summary field."""
    found: list[str] = []

    def walk(node: Any, pointer: str) -> None:
        if isinstance(node, Mapping):
            keys = {_key(name): value for name, value in node.items()}
            if _DESCRIPTION & set(keys) and any(
                    _figure(keys[name]) for name in _POSITION_VALUES
                    if name in keys):
                found.append(pointer or "/")
            for name, value in node.items():
                if _summary_key(name) and _figure(value):
                    found.append(f"{pointer}/{name}")
                    continue
                walk(value, f"{pointer}/{name}")
        elif isinstance(node, list):
            for index, value in enumerate(node):
                walk(value, f"{pointer}/{index}")

    walk(document, "")
    return found


def text_shapes(name: str, text: str) -> list[str]:
    """Locations (``/line/<n>`` for text, JSON pointers for JSON, ``<line>``
    + pointer for JSON lines) of the raw shapes in one file's text."""
    if not may_hold_shapes(text):
        return []
    if name.endswith(".json"):
        try:
            return shape_pointers(json.loads(text))
        except ValueError:
            pass
    if name.endswith(".jsonl"):
        out = []
        for number, line in enumerate(text.splitlines(), 1):
            if not may_hold_shapes(line):
                continue
            try:
                out += [f"/line/{number}{pointer.rstrip('/')}"
                        for pointer in shape_pointers(json.loads(line))]
            except ValueError:
                out += _text_lines([line], number)
        return out
    return _text_lines(text.split("\n"), 1)


def _text_lines(lines: Iterable[str], first: int) -> list[str]:
    return [f"/line/{number}" for number, line in enumerate(lines, first)
            if _TEXT_ROW.search(line) or _TEXT_SUMMARY.search(line)]


__all__ = ["DATA_SUFFIXES", "KNOWN_KEYS", "may_hold_shapes", "shape_pointers",
           "text_shapes"]


def declared_synthetic(root: Path) -> dict[str, str]:
    """Repo-relative path -> declared sha256 for every file a
    ``SYNTHETIC_ACCOUNT_FIGURES.json`` under ``runtime/fixtures/`` declares
    (paths relative to the declaration). Anything outside that scope is
    ignored."""
    root = Path(root).resolve()
    base = root / SYNTHETIC_SCOPE
    declared: dict[str, str] = {}
    for declaration in sorted(base.rglob(SYNTHETIC_DECLARATION)) \
            if base.is_dir() else ():
        try:
            files = json.loads(declaration.read_text(
                encoding="utf-8")).get("files")
        except (OSError, ValueError, AttributeError):
            continue
        for name, digest in (files.items()
                             if isinstance(files, Mapping) else ()):
            try:
                relative = (declaration.parent / str(name)).resolve(
                ).relative_to(root).as_posix()
            except ValueError:
                continue
            if relative.startswith(SYNTHETIC_SCOPE) and isinstance(
                    digest, str):
                declared[relative] = digest
    return declared


def _number(value: Any) -> tuple[float, int] | None:
    """(value, significant digits as written) of a non-zero figure."""
    if isinstance(value, Mapping):
        for name in ("amount", "value"):
            found = _number(value.get(name))
            if found:
                return found
        return None
    if not _figure(value):
        return None
    text = (repr(float(value)) if isinstance(value, (int, float))
            else str(value).replace(",", "").strip())
    if isinstance(value, int):
        text = str(abs(value))
    whole, _, decimals = text.lstrip("+-").partition(".")
    if "e" in (whole + decimals).lower():
        return None
    digits = (whole + decimals).lstrip("0") if decimals and not (
        isinstance(value, float) and decimals == "0") else whole.strip("0")
    return float(text), len(digits) or 1


def shape_figures(document: Any) -> list[tuple[str, float, int]]:
    """(pointer, figure, significant digits) of every non-zero figure in a
    raw shape: for the local cross-check against the private book, never
    printed."""
    found: list[tuple[str, float, int]] = []

    def walk(node: Any, pointer: str) -> None:
        if isinstance(node, Mapping):
            keys = {_key(name) for name in node}
            row = bool(_DESCRIPTION & keys)
            for name, value in node.items():
                key = _key(name)
                if (row and key in _POSITION_VALUES) or _summary_key(name):
                    number = _number(value)
                    if number:
                        found.append((f"{pointer}/{name}", *number))
                        continue
                walk(value, f"{pointer}/{name}")
        elif isinstance(node, list):
            for index, value in enumerate(node):
                walk(value, f"{pointer}/{index}")

    walk(document, "")
    return found

