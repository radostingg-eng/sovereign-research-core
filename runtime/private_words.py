"""Whether words a host or operator wrote are fit to publish.

Moved from the operator's ``ops/answer.py`` so the shared runtime can
validate decision-card answers and run notes without the operator's Mac
tooling. Without a private book only the wording rules apply.
"""

from __future__ import annotations

import re
from pathlib import Path


# An ownership or position statement, numbers or not (adversarial round 3:
# "I own <name> shares." was published): what he owns or holds, is long or
# short of, or his position, in the first person; or a position tied to a
# ticker ("shares of QZXX", "long QZXX", "short QJK puts", "position in
# QZXX"). The card a line is written on names its ticker, so a first-person
# statement is tied to one even without it.
_OWNERSHIP = re.compile(
    r"\b(?:I|we)(?:\s+(?:still|also|already|now|currently|do|did|really))?"
    r"\s+(?:own|owns|owned|hold|holds|held)\b"
    r"|\b(?:I|we)(?:['\u2019](?:m|re)|\s+am|\s+are|\s+was|\s+were)\s+"
    r"(?:(?:still|also|already|now|currently)\s+)?(?:long|short|holding)\b"
    r"|\b(?:I|we)(?:['\u2019]ve|\s+have|\s+had)\s+(?:(?:still|also|already)\s+)?"
    r"(?:owned|held|been\s+(?:long|short|holding))\b"
    r"|\b(?:my|our)\s+(?:own\s+)?(?:[\w.]+\s+)?(?:position|positions|"
    r"shares|stake|holding|holdings|lots?|stock|stocks|puts|calls|options|"
    r"contracts)\b",
    re.IGNORECASE)
_TICKER = r"([A-Z][A-Z0-9]{0,5}(?:\.[A-Z])?)"
_TICKER_POSITION = re.compile(
    r"\b(?i:shares\s+of|long|short|position\s+in|stake\s+in)\s+" + _TICKER
    + r"(?![\w.])|(?<![\w.])" + _TICKER
    + r"\s+(?i:position|positions|stake|holding|holdings)\b")
# Capitals that are no ticker.
_NOT_TICKERS = frozenset({
    "I", "A", "OK", "ITM", "OTM", "ATM", "DTE", "IV", "EV", "AI", "CEO",
    "CFO", "USD", "EUR", "CZK", "GBP", "CHF", "ETF", "LEAPS", "PUT", "PUTS",
    "CALL", "CALLS", "IBKR", "US", "EU", "FX", "PE", "EPS", "FOMC", "CPI",
    "GDP", "Q1", "Q2", "Q3", "Q4", "NO", "NOT", "THE"})
OWNERSHIP_PROBLEM = ("an ownership or position statement (what you own, "
                     "hold, are long or short of, or your position)")


def ownership_statement(words: str) -> bool:
    """Whether ``words`` say what the operator owns or holds, is long or
    short of, or name a position in a ticker (``_OWNERSHIP``)."""
    if _OWNERSHIP.search(words):
        return True
    return any(ticker not in _NOT_TICKERS
               for match in _TICKER_POSITION.finditer(words)
               for ticker in match.groups() if ticker)




def private_words(words: str, private: Path | None = None) -> str | None:
    """What makes ``words`` unfit to publish, else None: the scanners of
    DQ2 and the Mac's redaction, and an ownership or position statement
    (never the matched text)."""
    from .held_quantities import NONE, load_held, private_spans
    from .privacy_boundary import account_marks, scan_text
    from .theses import private_text

    held = load_held(private) if private is not None else NONE
    if private_spans(words, held):
        return "a held quantity or an account value"
    if ownership_statement(words):
        return OWNERSHIP_PROBLEM
    marks = sorted({category for _verdict, category in account_marks(words)}
                   | {hit.category for hit in scan_text(words)})
    if marks:
        return "account data (" + ", ".join(marks) + ")"
    if private_text(words):
        return "account wording (what you hold, contracts or lots, P&L)"
    return None
