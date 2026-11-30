"""Versioned theses: the record, its writer path and staleness (#416).

Retrospective 2026-10-28 (section C, E3 and E5): every covered call staged
on 10-27 and 10-28 was rejected by the operator as having no case. theses/
held two files from 2026-09-16 and nothing wrote theses. A thesis is a dated
belief about the business and the share price at an option horizon. It is
never a sell price or a strike: strikes are derived each time from the
current version and the live chain, so no level is ever stored.

Record. One journal ``thesis_version`` per admitted version, record id
``thesis-version:<SYM>:v<n>``, appended once and never rewritten::

    {"schema_version": 1, "symbol": "QZXX", "version": 2,
     "version_id": "thesis:QZXX:v2", "written_at": <the cycle's as_of>,
     "cycle_id": ..., "horizon": "2029-01-19",
     "scenarios": {"bear" | "base" | "bull": {"p": 0.25, "price": 420.0,
                   "drivers": [{"claim", "source", "observed_at"}]}},
     "market_contrast_note": text (market odds are recomputed live and
                             never stored),
     "kill_signals" | "upgrade_signals": [{"signal", "by"}],
     "operator_views": [{"words" (verbatim), "at", "how_treated"}],
     "challenger": {"by", "points": [..], "unresolved": [..]},
     "dividend": {"ex_dates": [{"date", "per_share"}] |
                  "per_share_per_year" | "yield_per_year", "currency",
                  "share_class", "period", "observed_at", "source"}
                 (``DIVIDEND_NOTE``: required for a dividend payer, a
                 dated, sourced estimate for the held share class, never a
                 guess; the roll valuation's dividend),
     "share_basis": {"as_of": "YYYY-MM-DD", "note"} (``SHARE_BASIS_NOTE``:
                    the scenario prices are per one share as listed that
                    day; runtime/corporate_actions.py reads them across a
                    split or distribution, and gives no verdict on a name
                    whose action the thesis leaves ambiguous),
     "provenance": {"kind": "host" | "panel" | "bootstrap_agent",
                    "cycle_id", "draft_ids": [..], "adopted_draft_id",
                    "rechecks" (only when it re-adopts a draft the
                    superseded version adopted: that version's id)},
     "supersedes": "thesis:QZXX:v1" | null}

The Mac assigns ``version`` (monotonic per symbol, in journal order),
``written_at``, ``cycle_id`` and ``supersedes``.

Writer path. The host writes one optional top-level ``thesis_update`` in its
candidate, the shape above without the Mac's fields. Before gated
``thesis_record_refusal`` activation, QUALITY codes
``thesis_update_invalid:<reason>`` drop the whole section (bad symbol,
horizon, scenarios, probabilities not summing to 1 within ``P_TOLERANCE``,
prices out of order, a scenario without a sourced driver, or a run that
also creates an IBKR instruction: pricing runs cite a version and never
edit one), ``thesis_update_part_dropped:<pointer>:<reason>`` drops one
part (a driver without a claim, source or past observed_at, a malformed
signal or operator view, a dividend estimate without a source, past
observed_at or positive amount, private book text, a sell price or strike, a
supersedes that is not the current version) and
``thesis_update_draft_dropped:<index>:<reason>:<id>`` one cited draft id
the journal does not back.

Drafts. A panel or a long-session bootstrap agent writes a research_inbox
record (``request.role`` ``thesis_draft``, ``result`` the thesis content
plus ``symbol``; ``ops/thesis_draft.py`` builds one). The Mac journals each
valid draft once as ``thesis_draft`` (``thesis-draft:<record id>``) on its
FEEDBACK pass and lists unadopted drafts in NEXT_RUN and FEEDBACK
``theses``; each NEXT_RUN row and the ``thesis_review`` duty label carry
the body's repository path, ``research_inbox/<worker_id>/<record id>.json``
(``draft_path``), since the host's connector cannot list the folder. The host adopts a draft by citing its id in
``thesis_update.provenance.draft_ids``; a ``thesis_update`` without
``scenarios`` then takes the draft's content, overlaid by any field the host
writes. A cited id must be a draft or an analyst panel record the journal
held at the cycle's ``as_of``, so a later pass re-admitting the cycle finds
the same answer. The host rejects a draft with a reason in the optional
``thesis_draft_review`` section (runtime/thesis_draft_review.py): a
rejected draft is no longer listed, so the ``thesis_review`` duty moves to
the next one. An adoption whose run recorded no source check is a warning
(``thesis_adoption_unchecked``) and is listed in FEEDBACK
``theses.unchecked_adoptions``; NEXT_RUN then carries the off-hours duty
``thesis_recheck`` (``recheck_duty``) naming the version and its cited
sources. All authors' current versions are checked against their adopting
canonical inputs. An unchecked top-exposure name leads ``thesis_refresh``;
other rechecks wait behind it. Confirmation records a superseding version
with actual reads, even when its beliefs are unchanged.

No defensible thesis: top-level ``thesis_decision`` records
``symbol``, ``verdict: no_thesis_yet``, ``reason`` and a future
timezone-aware ``revisit_at``. It defers the duty, never adopts a belief,
until that time or different results, a new draft or a different version.
Each new thesis_version also records the run's ``source_check``.

Coverage and results (DQ11, DQ13). ``refresh_queue`` first lists unchecked
adoptions on the Mac's top-exposure coverage input, in that input's order.
Then, in ``thesis_needed`` order, the held names overdue (that deadline passed with no version
since), then a results event on or after REFRESH_SINCE with no version
since (an open draft before one without), then a name on the Mac's
coverage list that still has no current thesis (symbols only, never a
figure or a rank), then older refresh-due names, then results in the
next PRE_RESULTS_TRADING_DAYS trading days and no current thesis.
``refresh_duty`` makes the first the NEXT_RUN duty ``thesis_refresh``,
with that name's draft path, public source refs and prior rejection when
it has them, so one off-hours run can adopt or write the thesis. The
duty goes before the new-name slot, a draft on another name, leads and
open opportunities (runtime/work_order.py). A version stale only because
of results is refreshed by a results update: a thesis_update superseding
it that restates its content with the results cited and its scenarios
revisited (admission takes it as any version).

Staleness, by event. A version is stale when the name's latest results date
is after ``written_at``, when a price observed after ``written_at`` is
outside the bear to bull band, when the date of one of its own kill or
upgrade signals has come, or when the horizon has passed. Results dates,
each with a source word: the results calendar's journal records
(runtime/results_calendar.py: ``sec_8k``, ``sec_10q``, ``sec_10k``,
``ir_calendar``, ``host_reported``), the Mac SEC resolver's 8-K item 2.02 and
periodic filing dates, and dated results or earnings review triggers of
the name's ideas (``idea_trigger``). A date without a time counts from
21:00 UTC, after the US close. A results event is the first public
release of a fiscal period: a 10-Q or 10-K that follows its own period's
8-K item 2.02 (matched by the period of report, else an 8-K within 45
days before it) is not a new one. Where a source gives the time (EDGAR's
acceptance time), a date-only row of the same day gives way to it, and an
idea trigger gives way to any other results date on or after
``TRIGGER_COVER_DAYS`` before it (a review date set around results is not
a second report). Prices come from IBKR last prices the forecast ledger
recorded (instrument_price baselines and outcomes). NEXT_RUN and FEEDBACK
show per symbol the current version id, written_at, stale and the reason,
``last_results`` and ``next_results`` (``"YYYY-MM-DD <source>"`` or
``unknown``; the next date prefers ir_calendar, then host_reported, then
idea_trigger), and NEXT_RUN lists held names that need a thesis with the
same two fields and their deadline facts (``refresh_due_by``,
``overdue_days``, ``results_in_trading_days``; ``thesis_needed``). A
NEXT_RUN row whose name has an operator verdict carries
``latest_verdict``: the latest one in a line, its date, verdict, the
rejected contract family when known and his words
(runtime/operator_views.py). Each version row carries ``passing_strikes``
(runtime/passing_strikes.py): the lowest call and highest put strike of
the newest accepted chain read at the longest listed expiry whose thesis
value is positive, derived on every pass and never stored (FEEDBACK the
line and its numbers, NEXT_RUN the line).

Rendering. Each pass renders every symbol's latest version to
``theses/<SYM>.md`` (overwriting the rendered file; the journal keeps every
version). Pre-existing files without a recorded version are left alone and
listed as legacy until a version replaces them. A legacy note removed
because it held account data leaves ``placeholder_text`` at its path: not
legacy, and overwritten like any file when a version is adopted.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from .book_events import canonical_underlying
from .profile_paths import code_root, profile_root
from .thesis_text_cutover import company_figures_apply
from .timestamps import effective_as_of, parse_iso_timestamp

THESES_DIR = profile_root() / "theses"

FIELD = "thesis_update"
RECORD_TYPE = "thesis_version"
RECORD_PREFIX = "thesis-version"
VERSION_PREFIX = "thesis"
DRAFT_RECORD_TYPE = "thesis_draft"
DRAFT_RECORD_PREFIX = "thesis-draft"
DRAFT_ROLE = "thesis_draft"
DECISION_FIELD = "thesis_decision"
DECISION_RECORD_TYPE = "thesis_decision"
DRAFT_CONTRACT_VERSION = 1
PANEL_ROLE = "analyst_panel"
AGENT = "sovereign-host"
DRAFT_AGENT = "runtime-host-cycle"
SCHEMA_VERSION = 1
SCENARIOS = ("bear", "base", "bull")
PROVENANCE_KINDS = ("host", "panel", "bootstrap_agent")
DRAFT_KINDS = ("panel", "bootstrap_agent")
CONTENT_FIELDS = (
    "horizon", "scenarios", "market_contrast_note", "kill_signals",
    "upgrade_signals", "operator_views", "challenger", "dividend",
    "share_basis",
)
MAX_EX_DATES = 8
# Why a panel draft carries no dividend (ops/astra_analysts.py
# verified_dividend): on the draft record and its journal payload, so the
# host and the operator see the reason rather than a silent null.
DIVIDEND_DROPPED = "dividend_dropped"
DROPPED_CHARS = 400
# The payoff calculator (runtime/option_payoff.py) reads rounded odds the
# same way: 0.33 x 3 still sums to 1.
P_TOLERANCE = 0.01
MAX_DRIVERS = 6
MAX_SIGNALS = 6
MAX_VIEWS = 8
MAX_POINTS = 8
MAX_DRAFT_IDS = 4
TEXT_CHARS = 400
NOTE_CHARS = 1200
MAX_NEXT_RUN_VERSIONS = 20
MAX_THESIS_NEEDED = 15
# Deadline facts on each thesis_needed row, and the order that only decides
# which rows fit the size budget (PHILOSOPHY.md: the host reasons its own
# order from the facts). Mechanics with a cited source, pinned to it by
# runtime/test_theses.py:
# - REFRESH_TRADING_DAYS: DQ11 "results drive the thesis" (ops/
#   decision_quality.py REFRESH_TRADING_DAYS): a held name's results are
#   followed by a version within 5 US trading days (refresh_due_by), the
#   analyst panels' results-behind window too (ops/thesis_targets.py
#   NEAR_BEHIND_TRADING_DAYS).
# - SOON_TRADING_DAYS: the analyst panels' results-ahead window, which
#   drafts a thesis before results (ops/thesis_targets.py
#   NEAR_AHEAD_TRADING_DAYS).
# - REFRESH_SINCE: DQ11's first day (ops/decision_quality.py DQ_START). A
#   refresh due by this day or later whose day passed with no version
#   since is overdue: listed first and never cut. One due before it
#   predates thesis-first. While both are still open, a results event on
#   or after this day leads an older refresh-due name: the host writes one
#   thesis a run, and the gate counts only the later events.
# - COVERAGE_BY: DQ13's first date (the top exposures). A name on the
#   coverage list (symbols the Mac ranked, passed in, never a figure)
#   with no current thesis is listed after those events and before an
#   older refresh-due name. The list itself is not published.
REFRESH_TRADING_DAYS = 5
SOON_TRADING_DAYS = 10
REFRESH_SINCE = date(2026, 10, 29)
OVERDUE_KEY = "overdue_days"
# Duty thesis_refresh (``refresh_queue``): the off-hours runs go first to a
# held name overdue or refresh due after results, or one whose next results
# fall in the next PRE_RESULTS_TRADING_DAYS US trading days with no current
# thesis.
PRE_RESULTS_TRADING_DAYS = 2
REFRESH_DUTY_ID = "thesis_refresh"
# DQ13's first date. A coverage gap has no results clock of its own.
COVERAGE_BY = "2026-11-07"
# Public refs on one duty (a URL or an SEC accession), not the claim text.
MAX_DUTY_SOURCES = 4
MAX_REJECTION_CHARS = 160
_ACCESSION = re.compile(r"\b\d{10}-\d{2}-\d{6}\b")
_SOURCE_URL = re.compile(r"https?://[^\s;,<>\"')\]]+")
# The names after the duty's own, in its ``then`` (thesis_needed lists
# them all with their results words).
MAX_REFRESH_THEN = 9
# NEXT_RUN theses: how many held names needing a thesis the cap left out.
NOT_SHOWN_KEY = "thesis_needed_not_shown"
MAX_LISTED_DRAFTS = 6
# First line of the public placeholder left where a legacy note was removed
# (docs/PRIVACY_LEGACY_ARTIFACTS.md).
PLACEHOLDER_MARKER = "<!-- thesis-placeholder: legacy note removed -->"
# A date without a time counts from after the US close.
DATE_ONLY_HOUR_UTC = 21
# philosophy-mechanic: an idea trigger dated within this many days after
# another source's results date is that report's review, not a new one; a
# calendar window over dates, not a judgment about the report.
TRIGGER_COVER_DAYS = 3
CONCENTRATION_FLAG = "concentration"
# runtime/results_calendar.UNKNOWN: no results date from any source.
UNKNOWN_RESULTS = "unknown"

CODE_PREFIX = "thesis_update"
INVALID_CODE = "thesis_update_invalid"
PART_CODE = "thesis_update_part_dropped"
DRAFT_CODE = "thesis_update_draft_dropped"
# Reasons only the journal can decide; admission's handler gets the data
# alone, so it checks only that the named part is still there.
_JOURNAL_REASONS = frozenset({"kind_unbacked", "supersedes_mismatch"})
_DRAFT_REASONS = frozenset({"draft_unknown", "draft_symbol"})

_SIGNAL_FIELDS = ("signal", "by")
_VIEW_FIELDS = ("words", "at", "how_treated")
_LIST_LIMITS = {
    "kill_signals": MAX_SIGNALS,
    "upgrade_signals": MAX_SIGNALS,
    "operator_views": MAX_VIEWS,
}
# A belief never carries the action it would justify.
_ACTION_KEYS = frozenset({
    "strike", "strikes", "sellprice", "sellat", "selllevel", "limit",
    "limitprice", "callstrike", "putstrike", "targetstrike",
    "calledawayprice", "sellstrike",
})
_PLAIN_KEY = re.compile(r"[A-Za-z_ -]{1,40}")
_SAFE_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:-]{0,159}")
# Book detail never belongs in a thesis (prompts/host-task.md PRIVATE
# BOOK); runtime/privacy_boundary.scan_text adds the NAV, cash and P&L
# shapes the public report scrubs. Bare words, so a company's own cash
# balance or unrealized losses match too: the gated revision
# thesis_company_figures replaces this filter (``private_text``).
_PRIVATE_TEXT = re.compile(
    r"\b(?:cost basis|average cost|avg cost|tax[- ]lots?|unreali[sz]ed|"
    r"realized (?:gain|loss)|p&l|pnl|net liquidation|buying power|"
    r"cash balance|account value|margin cushion)\b"
    r"|\b\d[\d,.]*\s*(?:contracts|lots)\b"
    r"|\b(?:our|my|his|the operator's|operator's)\s+(?:\d[\d,.]*\s+)?"
    r"(?:position|positions|shares|stake|holding|holdings|book|account|"
    r"lots?)\b"
    r"|ibkr://(?:account|portfolio)",
    re.IGNORECASE)
_RESULTS_WORDS = re.compile(
    r"\b(?:earnings|results|10-q|10-k|20-f|quarterly report|annual report)\b",
    re.IGNORECASE)
_MONTHS = {
    name: index
    for index, names in enumerate((
        ("jan", "january"), ("feb", "february"), ("mar", "march"),
        ("apr", "april"), ("may",), ("jun", "june"), ("jul", "july"),
        ("aug", "august"), ("sep", "sept", "september"),
        ("oct", "october"), ("nov", "november"), ("dec", "december"),
    ), start=1)
    for name in names
}
_ISO_DAY = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_MONTH_DAY_YEAR = re.compile(
    r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b")
_DAY_MONTH_YEAR = re.compile(r"\b(\d{1,2})\s+([A-Za-z]{3,9})\.?,?\s+(\d{4})\b")
# Capitalized only: "may 20%" in prose is not a date.
_MONTH_DAY = re.compile(r"\b([A-Z][a-z]{2,8})\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b")
INSTRUMENT_PRICE_METRIC = "instrument_price"


# --------------------------------------------------------------- helpers

def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _text(value: Any) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _clip(value: Any, limit: int) -> str:
    text = _text(value)
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _aware(value: Any) -> datetime | None:
    parsed = parse_iso_timestamp(value) if isinstance(value, str) else None
    if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _day(value: Any) -> date | None:
    """A ``YYYY-MM-DD`` date or the date of an ISO timestamp."""
    text = _text(value)
    if not text:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        try:
            return date.fromisoformat(text)
        except ValueError:
            return None
    parsed = _aware(text)
    return parsed.date() if parsed is not None else None


def _after_close(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, DATE_ONLY_HOUR_UTC,
                    tzinfo=timezone.utc)


def _payload(record: Mapping[str, Any]) -> Mapping[str, Any]:
    return _map(record.get("payload"))


def symbol(value: Any) -> str | None:
    """A plain ticker (``QZXX``, ``QJZ B``), or None."""
    from .belief_updates import symbol as plain_symbol

    return plain_symbol(value)


def slug(name: str) -> str:
    """The symbol as it appears in ids and file names (``QJZ.B``)."""
    return name.replace(" ", ".")


def version_id(name: str, number: int) -> str:
    return f"{VERSION_PREFIX}:{slug(name)}:v{number}"


def version_record_id(name: str, number: int) -> str:
    return f"{RECORD_PREFIX}:{slug(name)}:v{number}"


def private_text(text: Any, *, company_figures: bool = False) -> bool:
    """True when ``text`` looks like the operator's own book. With
    ``company_figures`` (gated revision thesis_company_figures,
    runtime/thesis_text_cutover.py) the unified account scanner decides
    instead of the bare book words: a company's own figures pass."""
    value = text if isinstance(text, str) else ""
    if not value:
        return False
    if company_figures:
        from .privacy_boundary import account_marks

        return bool(account_marks(value))
    from .privacy_boundary import scan_text

    return _PRIVATE_TEXT.search(value) is not None or bool(scan_text(value))


def placeholder_text(name: str) -> str:
    """The public stand-in for a legacy note removed because it held
    account data. It keeps the path, so ``render_theses`` overwrites it
    when a version is adopted, and it is not a legacy file."""
    symbol_name = slug(name)
    return (
        f"{PLACEHOLDER_MARKER}\n"
        f"# Thesis: {symbol_name} (no recorded version)\n\n"
        "The legacy note at this path was removed because it contained "
        "account data. Git history of this private repository still "
        "holds it; history was not rewritten.\n\n"
        "The current thesis is rendered from the journal: when a "
        f"`thesis_version` for {symbol_name} is adopted, the Mac writes it "
        "to this file and the placeholder is gone. NEXT_RUN and FEEDBACK "
        "`theses` show whether one is needed.\n")


def placeholder_file(path: Path) -> bool:
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            return handle.read(len(PLACEHOLDER_MARKER)) == PLACEHOLDER_MARKER
    except OSError:
        return False


def _action_pointers(value: Any, prefix: str = "") -> list[str]:
    found = []
    if isinstance(value, Mapping):
        for key, child in value.items():
            if not isinstance(key, str):
                continue
            pointer = f"{prefix}/{key}"
            normalized = re.sub(r"[^a-z]", "", key.lower())
            if normalized in _ACTION_KEYS and _PLAIN_KEY.fullmatch(key):
                found.append(pointer)
            else:
                found.extend(_action_pointers(child, pointer))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            found.extend(_action_pointers(child, f"{prefix}/{index}"))
    return found


def _creates_instruction(data: Mapping[str, Any]) -> bool:
    return any(
        isinstance(row, Mapping)
        and _text(row.get("operation")).lower() == "create"
        for row in _list(data.get("order_instruction_activity")))


# ------------------------------------------------------- journal reading

def _created(record: Mapping[str, Any]) -> datetime | None:
    return _aware(record.get("created_at"))


def _record_cycle(record: Mapping[str, Any]) -> str:
    cycle_id = _text(_payload(record).get("cycle_id"))
    if cycle_id:
        return cycle_id
    for ref in _list(record.get("caused_by")):
        if isinstance(ref, str) and ref.startswith("cycle-receipt:"):
            return ref.split(":", 1)[1]
    return ""


def version_records(
    records: Iterable[Any], name: str | None = None,
) -> list[Mapping[str, Any]]:
    """Every thesis_version record (of ``name``), in journal order."""
    return [
        record for record in records
        if isinstance(record, Mapping)
        and record.get("record_type") == RECORD_TYPE
        and (name is None or _payload(record).get("symbol") == name)
    ]


def current_versions(records: Iterable[Any]) -> dict[str, Mapping[str, Any]]:
    """The latest version payload per symbol."""
    latest: dict[str, Mapping[str, Any]] = {}
    for record in version_records(records):
        payload = _payload(record)
        name = _text(payload.get("symbol"))
        number = payload.get("version")
        if not name or not isinstance(number, int):
            continue
        prior = latest.get(name)
        if prior is None or number > prior.get("version", 0):
            latest[name] = payload
    return latest


class _Known:
    """What the journal held at the cycle's as_of, other than its own."""

    def __init__(self, records: Iterable[Any], cutoff: datetime | None,
                 cycle_id: str):
        self.drafts: dict[str, Mapping[str, Any]] = {}
        self.panels: set[str] = set()
        self.latest: dict[str, str] = {}
        if cutoff is None:
            return
        numbers: dict[str, int] = {}
        for record in records:
            if not isinstance(record, Mapping):
                continue
            created = _created(record)
            if created is None or created > cutoff:
                continue
            kind = record.get("record_type")
            payload = _payload(record)
            if kind == DRAFT_RECORD_TYPE:
                draft_id = _text(payload.get("draft_id"))
                if draft_id:
                    self.drafts.setdefault(draft_id, payload)
            elif kind == "worker_research_projection":
                for item in _list(payload.get("items")):
                    item = _map(item)
                    if _text(_map(item.get("result")).get("role")) == (
                            PANEL_ROLE) and _text(item.get("record_id")):
                        self.panels.add(_text(item.get("record_id")))
            elif kind == RECORD_TYPE and _record_cycle(record) != cycle_id:
                name = _text(payload.get("symbol"))
                number = payload.get("version")
                if name and isinstance(number, int) and number > numbers.get(
                        name, 0):
                    numbers[name] = number
                    self.latest[name] = _text(payload.get("version_id"))

    def resolves(self, ident: str) -> bool:
        return ident in self.drafts or ident in self.panels


def _known(data: Mapping[str, Any], records: Iterable[Any]) -> _Known:
    return _Known(records, _aware(effective_as_of(data)),
                  _text(data.get("cycle_id")))


# --------------------------------------------------------------- content

def _driver_problem(driver: Any, written: date | None,
                    company_figures: bool = False) -> str | None:
    if not isinstance(driver, Mapping):
        return "not_object"
    claim = _text(driver.get("claim"))
    source = _text(driver.get("source") or driver.get("source_url_or_ref"))
    if not claim:
        return "claim"
    if len(source) < 3:
        return "source"
    observed = _day(driver.get("observed_at"))
    if observed is None:
        return "observed_at"
    if written is not None and observed > written:
        return "observed_at_future"
    if private_text(claim, company_figures=company_figures) or private_text(
            source, company_figures=company_figures):
        return "private_text"
    return None


def _driver(driver: Mapping[str, Any]) -> dict[str, str]:
    return {
        "claim": _clip(driver.get("claim"), TEXT_CHARS),
        "source": _clip(driver.get("source")
                        or driver.get("source_url_or_ref"), TEXT_CHARS),
        "observed_at": _day(driver.get("observed_at")).isoformat(),
    }


def _row_problem(name: str, row: Any, written: date | None,
                 company_figures: bool = False) -> str | None:
    if not isinstance(row, Mapping):
        return "not_object"
    if name == "operator_views":
        if not _text(row.get("words")):
            return "words"
        at = _day(row.get("at"))
        if at is None:
            return "at"
        if written is not None and at > written:
            return "at_future"
        if not _text(row.get("how_treated")):
            return "how_treated"
        texts = (row.get("words"), row.get("how_treated"))
    else:
        if not _text(row.get("signal")):
            return "signal"
        if _day(row.get("by")) is None:
            return "by"
        texts = (row.get("signal"),)
    if any(private_text(text, company_figures=company_figures)
           for text in texts):
        return "private_text"
    return None


def _row(name: str, row: Mapping[str, Any]) -> dict[str, str]:
    if name == "operator_views":
        return {
            # Verbatim: only whitespace is normalized.
            "words": _clip(row.get("words"), TEXT_CHARS),
            "at": _day(row.get("at")).isoformat(),
            "how_treated": _clip(row.get("how_treated"), TEXT_CHARS),
        }
    return {"signal": _clip(row.get("signal"), TEXT_CHARS),
            "by": _day(row.get("by")).isoformat()}


def _texts(value: Any) -> list[str] | None:
    if not isinstance(value, list):
        return None
    texts = [_text(item) for item in value]
    if not all(texts):
        return None
    return [_clip(text, TEXT_CHARS) for text in texts[:MAX_POINTS]]


def _challenger(value: Any, company_figures: bool = False
                ) -> tuple[dict[str, Any] | None, str | None]:
    if not isinstance(value, Mapping):
        return None, "not_object"
    by = _text(value.get("by"))
    points = _texts(value.get("points", []))
    unresolved = _texts(value.get("unresolved", []))
    if not by or points is None or unresolved is None:
        return None, "challenger"
    if any(private_text(text, company_figures=company_figures)
           for text in [by, *points, *unresolved]):
        return None, "private_text"
    return {"by": _clip(by, TEXT_CHARS), "points": points,
            "unresolved": unresolved}, None


def _dividend(value: Any, written: date | None,
              company_figures: bool = False
              ) -> tuple[dict[str, Any] | None, str | None]:
    """The dated, sourced dividend estimate (#416 row 97, ``DIVIDEND_NOTE``):
    dated ex-dates with their per-share amounts, else a yearly amount per
    share or a yearly yield on the price, with the date it was observed and
    its source; the roll valuation (runtime/option_payoff.py) reads it
    before any other dividend record."""
    if not isinstance(value, Mapping):
        return None, "not_object"
    source = _text(value.get("source"))
    observed = _day(value.get("observed_at"))
    if len(source) < 3:
        return None, "source"
    if observed is None:
        return None, "observed_at"
    if written is not None and observed > written:
        return None, "observed_at_future"
    if private_text(source, company_figures=company_figures):
        return None, "private_text"
    per_year = value.get("per_share_per_year")
    if per_year is not None and not (
            (_number(per_year) or 0.0) > 0):
        return None, "per_share_per_year"
    rate = value.get("yield_per_year")
    if rate is not None and not 0 < (_number(rate) or 0.0) < 1:
        return None, "yield_per_year"
    rows = value.get("ex_dates", [])
    if not isinstance(rows, list) or len(rows) > MAX_EX_DATES:
        return None, "ex_dates"
    ex_dates = []
    for row in rows:
        day = _day(_map(row).get("date"))
        amount = _number(_map(row).get("per_share"))
        if day is None or amount is None or amount <= 0:
            return None, "ex_dates"
        ex_dates.append({"date": day.isoformat(), "per_share": amount})
    if per_year is None and rate is None and not ex_dates:
        return None, "amount"
    currency = _text(value.get("currency")).upper()
    if currency and re.fullmatch(r"[A-Z]{3}", currency) is None:
        return None, "currency"
    labels = {key: _clip(_text(value.get(key)), TEXT_CHARS)
              for key in ("share_class", "period") if _text(value.get(key))}
    if any(private_text(text, company_figures=company_figures)
           for text in labels.values()):
        return None, "private_text"
    return {
        **({"per_share_per_year": _number(per_year)}
           if per_year is not None else {}),
        **({"yield_per_year": _number(rate)} if rate is not None else {}),
        **({"ex_dates": sorted(ex_dates, key=lambda row: row["date"])}
           if ex_dates else {}),
        **({"currency": currency} if currency else {}),
        **labels,
        "observed_at": observed.isoformat(),
        "source": _clip(source, TEXT_CHARS),
    }, None


def dropped_note(value: Any, company_figures: bool = False) -> str | None:
    """A draft's ``dividend_dropped`` reason (why the panel's dividend was
    not kept), clipped; None when absent or private."""
    text = _text(value)
    if not text or private_text(text, company_figures=company_figures):
        return None
    return _clip(text, DROPPED_CHARS)


def _share_basis(value: Any, company_figures: bool = False
                 ) -> tuple[dict[str, Any] | None, str | None]:
    """Which share the scenario prices are per (``SHARE_BASIS_NOTE``): one
    share as listed on ``as_of``, with a note naming it."""
    if not isinstance(value, Mapping):
        return None, "not_object"
    day = _day(value.get("as_of"))
    if day is None:
        return None, "as_of"
    note = _text(value.get("note"))
    if private_text(note, company_figures=company_figures):
        return None, "private_text"
    return {"as_of": day.isoformat(),
            **({"note": _clip(note, TEXT_CHARS)} if note else {})}, None


def clean_content(
    content: Mapping[str, Any], written: date | None, *,
    company_figures: bool = False,
) -> tuple[dict[str, Any], list[tuple[str, str]]]:
    """``content`` without its bad parts, and ``(pointer, reason)`` for
    each part left out. Section-level checks are ``section_problem``.
    ``company_figures``: the private-text filter of the gated revision
    thesis_company_figures (``company_figures_apply`` of the cycle or
    draft instant, runtime/thesis_text_cutover.py)."""
    parts = [(pointer, "action_field")
             for pointer in _action_pointers(content)]
    cleaned: dict[str, Any] = {}
    if "horizon" in content:
        cleaned["horizon"] = content["horizon"]
    scenarios = content.get("scenarios")
    if isinstance(scenarios, Mapping):
        kept_scenarios: dict[str, Any] = {}
        for name in SCENARIOS:
            row = scenarios.get(name)
            if not isinstance(row, Mapping):
                continue
            drivers = row.get("drivers")
            kept: list[dict[str, str]] = []
            if isinstance(drivers, list):
                for index, driver in enumerate(drivers):
                    reason = _driver_problem(driver, written,
                                             company_figures)
                    if reason is None and len(kept) >= MAX_DRIVERS:
                        reason = "over_limit"
                    if reason is not None:
                        parts.append(
                            (f"/scenarios/{name}/drivers/{index}", reason))
                        continue
                    kept.append(_driver(driver))
            kept_scenarios[name] = {
                "p": row.get("p"), "price": row.get("price"),
                "drivers": kept,
            }
        cleaned["scenarios"] = kept_scenarios
    elif "scenarios" in content:
        cleaned["scenarios"] = scenarios
    if "market_contrast_note" in content:
        note = content.get("market_contrast_note")
        if note is None:
            pass
        elif not _text(note):
            parts.append(("/market_contrast_note", "not_text"))
        elif private_text(note, company_figures=company_figures):
            parts.append(("/market_contrast_note", "private_text"))
        else:
            cleaned["market_contrast_note"] = _clip(note, NOTE_CHARS)
    for name, limit in _LIST_LIMITS.items():
        if name not in content or content.get(name) is None:
            continue
        rows = content.get(name)
        if not isinstance(rows, list):
            parts.append((f"/{name}", "not_list"))
            continue
        kept_rows: list[dict[str, str]] = []
        for index, row in enumerate(rows):
            reason = _row_problem(name, row, written, company_figures)
            if reason is None and len(kept_rows) >= limit:
                reason = "over_limit"
            if reason is not None:
                parts.append((f"/{name}/{index}", reason))
                continue
            kept_rows.append(_row(name, row))
        cleaned[name] = kept_rows
    if content.get("challenger") is not None:
        challenger, reason = _challenger(content.get("challenger"),
                                         company_figures)
        if reason is not None:
            parts.append(("/challenger", reason))
        else:
            cleaned["challenger"] = challenger
    if content.get("dividend") is not None:
        dividend, reason = _dividend(content.get("dividend"), written,
                                     company_figures)
        if reason is not None:
            parts.append(("/dividend", reason))
        else:
            cleaned["dividend"] = dividend
    if content.get("share_basis") is not None:
        basis, reason = _share_basis(content.get("share_basis"),
                                     company_figures)
        if reason is not None:
            parts.append(("/share_basis", reason))
        else:
            cleaned["share_basis"] = basis
    return cleaned, parts


def section_problem(
    content: Mapping[str, Any], written: date | None,
) -> str | None:
    """Why the whole thesis is unusable, or None."""
    horizon = _day(content.get("horizon"))
    if horizon is None:
        return "horizon"
    if written is not None and horizon <= written:
        return "horizon_past"
    scenarios = content.get("scenarios")
    if not isinstance(scenarios, Mapping) or any(
            not isinstance(scenarios.get(name), Mapping)
            for name in SCENARIOS):
        return "scenarios"
    total = 0.0
    prices = []
    for name in SCENARIOS:
        row = scenarios[name]
        p = _number(row.get("p"))
        if p is None or not 0.0 <= p <= 1.0:
            return f"p_{name}"
        price = _number(row.get("price"))
        if price is None or price <= 0:
            return f"price_{name}"
        total += p
        prices.append(price)
    if abs(total - 1.0) > P_TOLERANCE + 1e-9:
        return "p_sum"
    if not prices[0] <= prices[1] <= prices[2] or prices[0] >= prices[2]:
        return "price_order"
    for name in SCENARIOS:
        if not _list(scenarios[name].get("drivers")):
            return f"{name}_no_sourced_driver"
    return None


# ------------------------------------------------------------ the update

def _provenance(
    update: Mapping[str, Any], name: str | None, known: _Known | None,
) -> tuple[str, list[str], list[tuple[str, str]], list[tuple[int, str, str]]]:
    """The provenance kind and draft ids that stand, the parts left out,
    and ``(index, reason, id)`` for each draft id the journal does not back
    (``known`` None: the journal is not consulted)."""
    if "provenance" not in update or update.get("provenance") is None:
        return "host", [], [], []
    provenance = update.get("provenance")
    if not isinstance(provenance, Mapping):
        return "host", [], [("/provenance", "not_object")], []
    parts: list[tuple[str, str]] = []
    unbacked: list[tuple[int, str, str]] = []
    kind = provenance.get("kind", "host")
    if kind not in PROVENANCE_KINDS:
        parts.append(("/provenance/kind", "kind"))
        kind = "host"
    ids: list[str] = []
    raw = provenance.get("draft_ids", [])
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        parts.append(("/provenance/draft_ids", "not_list"))
        raw = []
    for index, value in enumerate(raw):
        ident = value if isinstance(value, str) else ""
        if not ident or _SAFE_ID.fullmatch(ident) is None:
            parts.append((f"/provenance/draft_ids/{index}", "draft_id"))
            continue
        if known is not None and not known.resolves(ident):
            unbacked.append((index, "draft_unknown", ident))
            continue
        if known is not None and ident in known.drafts and _text(
                known.drafts[ident].get("symbol")) != name:
            unbacked.append((index, "draft_symbol", ident))
            continue
        if ident in ids:
            parts.append((f"/provenance/draft_ids/{index}", "duplicate"))
        elif len(ids) >= MAX_DRAFT_IDS:
            parts.append((f"/provenance/draft_ids/{index}", "over_limit"))
        else:
            ids.append(ident)
    if kind in DRAFT_KINDS and not ids and known is not None:
        parts.append(("/provenance/kind", "kind_unbacked"))
        kind = "host"
    return kind, ids, parts, unbacked


@dataclass
class Analysis:
    section: str | None = None
    parts: list[tuple[str, str]] = field(default_factory=list)
    unbacked: list[tuple[int, str, str]] = field(default_factory=list)
    effective: dict[str, Any] = field(default_factory=dict)
    name: str | None = None
    kind: str = "host"
    draft_ids: list[str] = field(default_factory=list)
    adopted: str | None = None


def _host_parts(
    update: Mapping[str, Any], written: date | None,
    company_figures: bool = False,
) -> tuple[dict[str, Any], list[tuple[str, str]]]:
    """The host's own content without its bad parts, and every part of
    the update left out without consulting the journal."""
    host_content = {key: update[key] for key in CONTENT_FIELDS
                    if key in update}
    cleaned, parts = clean_content(host_content, written,
                                   company_figures=company_figures)
    parts.extend((pointer, "action_field")
                 for pointer in _action_pointers(
                     {key: value for key, value in update.items()
                      if key not in CONTENT_FIELDS}))
    return cleaned, parts


def analyse(
    data: Mapping[str, Any], records: Sequence[Any] | None,
) -> Analysis:
    """Everything admission and persistence decide about one cycle's
    ``thesis_update``, from the data and the journal at its as_of
    (``records`` None: the journal is not consulted)."""
    update = data.get(FIELD)
    if not isinstance(update, Mapping):
        return Analysis(section="not_object")
    written = _aware(effective_as_of(data))
    written_day = written.date() if written is not None else None
    if _creates_instruction(data):
        return Analysis(section="same_run_as_instruction")
    name = symbol(update.get("symbol"))
    if name is None:
        return Analysis(section="symbol")
    known = _known(data, records) if records is not None else None
    figures = company_figures_apply(data)
    cleaned, parts = _host_parts(update, written_day, figures)
    kind, draft_ids, provenance_parts, unbacked = _provenance(
        update, name, known)
    parts.extend(provenance_parts)
    supersedes = update.get("supersedes")
    if supersedes is not None and known is not None and supersedes != (
            known.latest.get(name)):
        parts.append(("/supersedes", "supersedes_mismatch"))
    effective = dict(cleaned)
    adopted = None
    if "scenarios" not in update and known is not None:
        adopted = next((ident for ident in draft_ids
                        if ident in known.drafts), None)
        if adopted is not None:
            draft = _map(known.drafts[adopted].get("content"))
            merged = {**{key: draft[key] for key in CONTENT_FIELDS
                         if key in draft}, **cleaned}
            # The draft was cleaned against its own date; this cycle's
            # as_of decides again (its own parts are not the host's).
            effective, _draft_parts = clean_content(
                merged, written_day, company_figures=figures)
    return Analysis(
        section=section_problem(effective, written_day), parts=parts,
        unbacked=unbacked, effective=effective, name=name, kind=kind,
        draft_ids=draft_ids, adopted=adopted)


def thesis_update_errors(
    data: Mapping[str, Any], records: Sequence[Any] | None,
) -> list[str]:
    """QUALITY codes for ``thesis_update`` (validate_input calls this).
    Never INTEGRITY, never raises: a malformed section is dropped."""
    if not isinstance(data, Mapping) or data.get(FIELD) is None:
        return []
    try:
        analysis = analyse(data, records)
    except Exception:  # noqa: BLE001 - best-effort sections never sink admission
        return []
    if analysis.section is not None:
        return [f"{INVALID_CODE}:{analysis.section}"]
    return sorted({
        *(f"{PART_CODE}:{pointer}:{reason}"
          for pointer, reason in analysis.parts),
        *(f"{DRAFT_CODE}:{index}:{reason}:{ident}"
          for index, reason, ident in analysis.unbacked),
    })


def _resolve(root: Any, pointer: str) -> tuple[Any, str | int] | None:
    """The container and key the JSON pointer names inside ``root``."""
    tokens = pointer.split("/")[1:]
    if not tokens:
        return None
    node = root
    for token in tokens[:-1]:
        if isinstance(node, Mapping):
            node = node.get(token)
        elif isinstance(node, list) and token.isdigit() and int(
                token) < len(node):
            node = node[int(token)]
        else:
            return None
    last = tokens[-1]
    if isinstance(node, Mapping):
        return (node, last) if last in node else None
    if isinstance(node, list) and last.isdigit() and int(last) < len(node):
        return node, int(last)
    return None


def _still_there(data: Mapping[str, Any], update: Mapping[str, Any],
                 pointer: str, reason: str) -> bool:
    """Whether the update still has the problem a part code names."""
    if reason == "supersedes_mismatch":
        return pointer == "/supersedes" and update.get(
            "supersedes") is not None
    if reason == "kind_unbacked":
        return pointer == "/provenance/kind" and _map(
            update.get("provenance")).get("kind") in DRAFT_KINDS
    written = _aware(effective_as_of(data))
    _cleaned, parts = _host_parts(
        update, written.date() if written is not None else None,
        company_figures_apply(data))
    parts += _provenance(update, symbol(update.get("symbol")), None)[2]
    return (pointer, reason) in parts


def quarantine(
    data: dict[str, Any], parts: list[str],
    drop: Callable[[Any, int | None], bool],
) -> str | None:
    """Admission's handler for every ``thesis_update*`` code: the whole
    section, one part, or one draft id. It reads the data alone and
    re-checks that the named part still holds the problem (or, for a draft
    id, the same id), so replaying a code against cleaned data drops
    nothing."""
    update = data.get(FIELD)
    if update is None or not parts:
        return None
    code = parts[0]
    if code == INVALID_CODE:
        del data[FIELD]
        return FIELD
    if not isinstance(update, dict):
        return None
    if code == DRAFT_CODE:
        if len(parts) < 4 or not parts[1].isdigit():
            return None
        index, ident = int(parts[1]), ":".join(parts[3:])
        ids = _map(update.get("provenance")).get("draft_ids")
        if (parts[2] not in _DRAFT_REASONS or not isinstance(ids, list)
                or index >= len(ids) or ids[index] != ident):
            return None
        if not drop(ids, index):
            return None
        return f"{FIELD}.provenance.draft_ids.{index}"
    if code != PART_CODE:
        return None
    pointer, _, reason = ":".join(parts[1:]).rpartition(":")
    try:
        if not _still_there(data, update, pointer, reason):
            return None
    except Exception:  # noqa: BLE001 - nothing is dropped on a crash
        return None
    target = _resolve(update, pointer)
    if target is None:
        return None
    container, key = target
    if isinstance(container, list):
        if not drop(container, key):
            return None
    elif isinstance(container, dict):
        del container[key]
    else:
        return None
    return f"{FIELD}{pointer.replace('/', '.')}"


# ------------------------------------------------------------ persistence

def _version_payload(
    data: Mapping[str, Any], analysis: Analysis, *, cycle_id: str,
    number: int, supersedes: str | None, rechecks: str | None = None,
) -> dict[str, Any]:
    from .thesis_draft_review import cited_sources, source_check
    from .thesis_premises import freeze

    effective = analysis.effective
    name = analysis.name or ""
    scenarios = {
        scenario: {
            "p": float(effective["scenarios"][scenario]["p"]),
            "price": float(effective["scenarios"][scenario]["price"]),
            "drivers": list(effective["scenarios"][scenario]["drivers"]),
        }
        for scenario in SCENARIOS
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "symbol": name,
        "version": number,
        "version_id": version_id(name, number),
        "written_at": _iso(_aware(effective_as_of(data))),
        "premises": freeze(effective, version_id(name, number),
                           _iso(_aware(effective_as_of(data)))),
        "cycle_id": cycle_id,
        "source_check": source_check(data, name, cited_sources(effective)),
        "horizon": _day(effective.get("horizon")).isoformat(),
        "scenarios": scenarios,
        "market_contrast_note": effective.get("market_contrast_note"),
        "kill_signals": list(effective.get("kill_signals") or []),
        "upgrade_signals": list(effective.get("upgrade_signals") or []),
        "operator_views": list(effective.get("operator_views") or []),
        "challenger": effective.get("challenger"),
        **({"dividend": effective["dividend"]}
           if effective.get("dividend") else {}),
        **({"share_basis": effective["share_basis"]}
           if effective.get("share_basis") else {}),
        "provenance": {
            "kind": analysis.kind,
            "cycle_id": cycle_id,
            "draft_ids": list(analysis.draft_ids),
            "adopted_draft_id": analysis.adopted,
            **({"rechecks": rechecks} if rechecks else {}),
        },
        "supersedes": supersedes,
    }


def persist_thesis_update(
    data: Mapping[str, Any], journal: Any, receipt: Mapping[str, Any],
) -> int:
    """Append the cycle's admitted version (at most one). A cycle already
    recorded is skipped, never compared or rewritten."""
    if not isinstance(data, Mapping) or not isinstance(
            data.get(FIELD), Mapping):
        return 0
    cycle_id = _text(receipt.get("cycle_id")) or _text(data.get("cycle_id"))
    if not cycle_id:
        return 0
    records = journal.read()
    if any(_payload(record).get("cycle_id") == cycle_id
           for record in version_records(records)):
        return 0
    analysis = analyse(data, records)
    if analysis.section is not None or analysis.name is None:
        return 0
    prior = version_records(records, analysis.name)
    numbers = [_payload(record).get("version") for record in prior]
    numbers = [number for number in numbers if isinstance(number, int)]
    number = max(numbers, default=0) + 1
    latest = max(prior, key=lambda record: _payload(record).get("version")
                 if isinstance(_payload(record).get("version"), int) else 0,
                 default=None)
    supersedes = _text(_payload(latest).get("version_id")) if latest else None
    # Re-adopting a draft the superseded version adopted is a re-check of
    # that version (recheck_duty); the provenance says which.
    prior_drafts = {_text(ident) for ident in _list(_map(
        _payload(latest).get("provenance")).get("draft_ids"))} if latest \
        else set()
    rechecks = supersedes if prior_drafts & set(analysis.draft_ids) else None
    payload = _version_payload(data, analysis, cycle_id=cycle_id,
                               number=number, supersedes=supersedes or None,
                               rechecks=rechecks or None)
    ids = {_text(record.get("record_id")) for record in records
           if isinstance(record, Mapping)}
    causes = [ref for ref in (
        f"cycle-receipt:{cycle_id}",
        _text(latest.get("record_id")) if latest else "",
        *(f"{DRAFT_RECORD_PREFIX}:{ident}" for ident in analysis.draft_ids),
    ) if ref and ref in ids]
    journal.append_idempotent(
        record_id=version_record_id(analysis.name, number),
        record_type=RECORD_TYPE, agent=AGENT, caused_by=causes,
        payload=payload)
    return 1


def thesis_decision_problem(data: Mapping[str, Any]) -> str | None:
    decision = _map(data.get(DECISION_FIELD))
    reason = _text(decision.get("reason"))
    at = _aware(effective_as_of(data))
    revisit = _aware(decision.get("revisit_at"))
    if not symbol(decision.get("symbol")):
        return "symbol"
    if decision.get("verdict") != "no_thesis_yet":
        return "verdict"
    if not reason or private_text(reason):
        return "reason"
    if at is None or revisit is None or revisit <= at:
        return "revisit_at"
    if _creates_instruction(data):
        return "same_run_as_instruction"
    if data.get(FIELD) is not None:
        return "conflicting_thesis_update"
    return None


def thesis_decision_errors(data: Mapping[str, Any]) -> list[str]:
    """Optional decision warnings, never a new admission refusal."""
    if data.get(DECISION_FIELD) is None:
        return []
    problem = thesis_decision_problem(data)
    return [f"thesis_decision_invalid:{problem}"] if problem else []


def persist_thesis_decision(
    data: Mapping[str, Any], journal: Any, receipt: Mapping[str, Any],
) -> int:
    """Record an explicit no-thesis decision, never turn prose into a belief.

    It defers work until the host's revisit_at or new results, a new draft
    or a different version. It is not a thesis and never satisfies DQ13.
    Malformed, private or same-pricing-run decisions clear nothing.
    """
    if data.get(DECISION_FIELD) is None or thesis_decision_problem(data):
        return 0
    decision = _map(data.get(DECISION_FIELD))
    name = symbol(decision.get("symbol"))
    reason = _text(decision.get("reason"))
    at = _aware(effective_as_of(data))
    revisit = _aware(decision.get("revisit_at"))
    cycle_id = _text(receipt.get("cycle_id")) or _text(data.get("cycle_id"))
    if not cycle_id:
        return 0
    records = journal.read()
    rid = f"thesis-decision:{cycle_id}:{name}"
    if any(_map(row).get("record_id") == rid for row in records):
        return 0
    version = _map(current_versions(records).get(name))
    ids = {_map(row).get("record_id") for row in records}
    journal.append_idempotent(
        record_id=rid, record_type=DECISION_RECORD_TYPE, agent=AGENT,
        caused_by=[ref for ref in [f"cycle-receipt:{cycle_id}"] if ref in ids],
        payload={
            "schema_version": SCHEMA_VERSION, "symbol": name,
            "verdict": "no_thesis_yet", "reason": reason[:TEXT_CHARS],
            "cycle_id": cycle_id, "decided_at": _iso(at),
            "revisit_at": _iso(revisit),
            "last_results": _results_word(
                results_view(records, now=at), name, "last_results"),
            "version_id": version.get("version_id"),
            "draft_ids": [_text(_payload(row).get("draft_id"))
                          for row in records if _map(row).get(
                              "record_type") == DRAFT_RECORD_TYPE
                          and _payload(row).get("symbol") == name],
        })
    return 1


def thesis_decisions(records: Sequence[Any]) -> list[Mapping[str, Any]]:
    latest: dict[str, Mapping[str, Any]] = {}
    for row in records:
        if _map(row).get("record_type") == DECISION_RECORD_TYPE:
            payload = _payload(row)
            name = symbol(payload.get("symbol"))
            if name:
                latest[name] = payload
    return list(latest.values())


# ----------------------------------------------------------------- drafts

def draft_problem(record: Mapping[str, Any]) -> tuple[
        str | None, dict[str, Any] | None]:
    """Why a research_inbox record is not a usable thesis draft, or its
    journal payload."""
    request = _map(record.get("request"))
    if request.get("role") != DRAFT_ROLE:
        return "not_a_draft", None
    if record.get("status") != "completed":
        return "status", None
    draft_id = _text(record.get("record_id"))
    if _SAFE_ID.fullmatch(draft_id or "") is None:
        return "record_id", None
    result = _map(record.get("result"))
    name = symbol(result.get("symbol"))
    if name is None:
        return "symbol", None
    observed = _aware(record.get("observed_at"))
    if observed is None:
        return "observed_at", None
    kind = request.get("provenance", "bootstrap_agent")
    if kind not in DRAFT_KINDS:
        return "provenance", None
    content = {key: result[key] for key in CONTENT_FIELDS if key in result}
    figures = company_figures_apply(observed)
    cleaned, parts = clean_content(content, observed.date(),
                                   company_figures=figures)
    problem = section_problem(cleaned, observed.date())
    if problem is not None:
        return problem, None
    return None, {
        "schema_version": SCHEMA_VERSION,
        "draft_id": draft_id,
        "worker_id": _text(record.get("worker_id")),
        "observed_at": _iso(observed),
        "expires_at": _text(record.get("expires_at")) or None,
        "provenance": kind,
        "symbol": name,
        "content": cleaned,
        "parts_dropped": sorted(f"{pointer}:{reason}"
                                for pointer, reason in parts),
        **({DIVIDEND_DROPPED: note} if (note := dropped_note(
            result.get(DIVIDEND_DROPPED), figures)) else {}),
    }


def load_thesis_drafts(profile_root: Path | str) -> tuple[
        list[dict[str, Any]], list[dict[str, str]]]:
    """Valid draft payloads and ``{path, problem}`` for invalid drafts in
    ``research_inbox/*/*.json``."""
    from .research_inbox import load_inbox_record

    root = Path(profile_root) / "research_inbox"
    valid: list[dict[str, Any]] = []
    invalid: list[dict[str, str]] = []
    for path in sorted(root.glob("*/*.json")) if root.is_dir() else ():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if _map(_map(raw).get("request")).get("role") != DRAFT_ROLE:
            continue
        relative = str(path.relative_to(Path(profile_root)))
        try:
            record = load_inbox_record(path)
        except (OSError, ValueError) as error:
            invalid.append({"path": relative,
                            "problem": str(error).split(":", 1)[0]})
            continue
        problem, payload = draft_problem(record)
        if problem is not None or payload is None:
            invalid.append({"path": relative, "problem": problem or "draft"})
            continue
        valid.append(payload)
    return valid, invalid


def persist_thesis_drafts(profile_root: Path | str, journal: Any) -> int:
    """Journal each valid draft once (``thesis-draft:<record id>``). A
    draft already journaled is skipped, never compared."""
    drafts, _invalid = load_thesis_drafts(profile_root)
    if not drafts:
        return 0
    existing = {_text(record.get("record_id")) for record in journal.read()
                if isinstance(record, Mapping)}
    added = 0
    for payload in drafts:
        record_id = f"{DRAFT_RECORD_PREFIX}:{payload['draft_id']}"
        if record_id in existing:
            continue
        journal.append_idempotent(record_id=record_id,
                                  record_type=DRAFT_RECORD_TYPE,
                                  agent=DRAFT_AGENT, payload=payload)
        existing.add(record_id)
        added += 1
    return added


_PATH_PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}")


def draft_path(payload: Mapping[str, Any],
               profile_root: Path | str | None = None) -> str | None:
    """The repository path of a journaled draft's body,
    ``research_inbox/<worker_id>/<draft_id>.json`` from the record; with
    ``profile_root``, where the file actually is when the folder differs.
    None without a safe id."""
    draft_id = _text(payload.get("draft_id"))
    worker = _text(payload.get("worker_id"))
    if _SAFE_ID.fullmatch(draft_id) is None:
        return None
    derived = (f"research_inbox/{worker}/{draft_id}.json"
               if _PATH_PART.fullmatch(worker) and ".." not in worker
               else None)
    if profile_root is not None:
        root = Path(profile_root)
        if derived and (root / derived).is_file():
            return derived
        found = sorted((root / "research_inbox").glob(f"*/{draft_id}.json"))
        if found:
            return found[0].relative_to(root).as_posix()
    return derived


def open_drafts(records: Iterable[Any]) -> list[Mapping[str, Any]]:
    """Journaled drafts no version adopted, the host did not reject
    (runtime/thesis_draft_review.py) and none written after, newest
    first."""
    from .thesis_draft_review import rejected_draft_ids

    records = list(records)
    cited: set[str] = rejected_draft_ids(records)
    for record in version_records(records):
        cited.update(_text(ident) for ident in _list(
            _map(_payload(record).get("provenance")).get("draft_ids")))
    current = current_versions(records)
    rows = []
    for record in records:
        if not isinstance(record, Mapping) or record.get(
                "record_type") != DRAFT_RECORD_TYPE:
            continue
        payload = _payload(record)
        draft_id = _text(payload.get("draft_id"))
        name = _text(payload.get("symbol"))
        version = current.get(name)
        written = _aware(_map(version).get("written_at"))
        observed = _aware(payload.get("observed_at"))
        if not draft_id or draft_id in cited or (
                written is not None and observed is not None
                and observed <= written):
            continue
        rows.append(payload)
    rows.sort(key=lambda row: _text(row.get("observed_at")), reverse=True)
    return rows


# -------------------------------------------------------------- staleness

def _condition_dates(text: str, around: datetime | None) -> list[datetime]:
    """Dates in a free-text condition. A month and day without a year
    takes the year that puts it nearest ``around``."""
    found: list[datetime] = []

    def add(year: int, month: int | None, day_: int) -> None:
        if month is None:
            return
        try:
            found.append(_after_close(date(year, month, day_)))
        except ValueError:
            return

    for match in _ISO_DAY.finditer(text):
        add(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    with_year = set()
    for match in _MONTH_DAY_YEAR.finditer(text):
        with_year.add(match.span())
        add(int(match.group(3)), _MONTHS.get(match.group(1).lower()),
            int(match.group(2)))
    for match in _DAY_MONTH_YEAR.finditer(text):
        add(int(match.group(3)), _MONTHS.get(match.group(2).lower()),
            int(match.group(1)))
    if around is not None:
        for match in _MONTH_DAY.finditer(text):
            if any(start <= match.start() < end for start, end in with_year):
                continue
            month = _MONTHS.get(match.group(1).lower())
            if month is None:
                continue
            options = []
            for year in (around.year - 1, around.year, around.year + 1):
                try:
                    options.append(_after_close(
                        date(year, month, int(match.group(2)))))
                except ValueError:
                    continue
            if options:
                found.append(min(options, key=lambda when: abs(
                    (when - around).total_seconds())))
    return sorted(set(found))


def _forecast_instruments(records: Sequence[Any]) -> dict[str, tuple[
        str, Mapping[str, Any]]]:
    """forecast_id -> (symbol, metric) of every registered forecast."""
    found = {}
    for record in records:
        if not isinstance(record, Mapping) or record.get(
                "record_type") != "forecast_registered":
            continue
        payload = _payload(record)
        metric = _map(payload.get("metric"))
        name = symbol(_map(metric.get("source")).get("instrument_ref"))
        forecast_id = _text(payload.get("forecast_id"))
        if name and forecast_id:
            found[forecast_id] = (name, metric)
            found.setdefault(f"forecast-{forecast_id}", (name, metric))
    return found


def _idea_trigger_dates(records: Sequence[Any]) -> dict[str, set[datetime]]:
    """Dates in the results or earnings review triggers of each name's
    ideas."""
    found: dict[str, set[datetime]] = {}
    for record in records:
        if not isinstance(record, Mapping) or record.get(
                "record_type") != "opportunity_event":
            continue
        payload = _payload(record)
        name = symbol(_map(payload.get("identity")).get("instrument"))
        if name is None:
            continue
        around = _created(record) or _aware(payload.get("observed_at"))
        for trigger in _list(_map(payload.get("research_state")).get(
                "review_triggers")):
            condition = _text(_map(trigger).get("condition"))
            if _RESULTS_WORDS.search(condition):
                found.setdefault(name, set()).update(
                    _condition_dates(condition, around))
    return found


def results_calendar(records: Sequence[Any]) -> dict[str, list[Any]]:
    """Results dates per symbol as ``ResultsDate(at, source, exact)``
    (runtime/results_calendar.py): the results calendar's records, the SEC
    resolver's filing dates and dated idea triggers. Rows after ``now``
    are scheduled dates; ``effective_results`` picks the past ones."""
    from .results_calendar import IDEA_TRIGGER, ResultsDate, journal_dates

    calendar: dict[str, set[Any]] = {}
    for name, dates in _idea_trigger_dates(records).items():
        calendar.setdefault(name, set()).update(
            ResultsDate(when, IDEA_TRIGGER) for when in dates)
    instruments = _forecast_instruments(records)
    for record in records:
        if not isinstance(record, Mapping) or record.get(
                "record_type") != "forecast_outcome":
            continue
        payload = _payload(record)
        found = instruments.get(_text(payload.get("forecast_id")))
        if found is None:
            continue
        rows = calendar.setdefault(found[0], set())
        disclosure = _map(payload.get("public_disclosure"))
        accepted = _aware(disclosure.get("acceptanceDateTime"))
        filed = _day(disclosure.get("filingDate"))
        if accepted is not None:
            rows.add(ResultsDate(accepted, "sec_8k", True))
        elif filed is not None:
            rows.add(ResultsDate(_after_close(filed), "sec_8k"))
        fact = _map(payload.get("selected_fact"))
        filed = _day(fact.get("filed"))
        form = _text(fact.get("form")).upper()
        period = _day(fact.get("end"))
        if filed is not None and form in {"10-Q", "10-K", "20-F", "40-F"}:
            rows.add(ResultsDate(_after_close(filed),
                                 "sec_" + form.replace("-", "").lower(),
                                 False, period.isoformat() if period else ""))
    events, _upcoming = journal_dates(records)
    for name, rows in events.items():
        calendar.setdefault(name, set()).update(rows)
    return {name: sorted(rows) for name, rows in calendar.items()}


def upcoming_results(records: Sequence[Any]) -> dict[str, list[Any]]:
    """Scheduled results dates per symbol: the newest results calendar
    observation's and dated idea triggers."""
    from .results_calendar import IDEA_TRIGGER, ResultsDate, journal_dates

    _events, upcoming = journal_dates(records)
    found = {name: set(rows) for name, rows in upcoming.items()}
    for name, dates in _idea_trigger_dates(records).items():
        found.setdefault(name, set()).update(
            ResultsDate(when, IDEA_TRIGGER) for when in dates)
    return {name: sorted(rows) for name, rows in found.items()}


def effective_results(results: Sequence[Any], now: datetime) -> list[Any]:
    """The results dates that have come, oldest first: only the first
    public release of a fiscal period (a 10-Q or 10-K after its period's
    8-K item 2.02 is not a new one, results_calendar.first_releases), a
    date-only row gives way to a timed row of the same day, and an idea
    trigger to any other results date on or after ``TRIGGER_COVER_DAYS``
    before it."""
    from .results_calendar import (
        IDEA_TRIGGER, ResultsDate, first_releases, rank)

    past = first_releases(row for row in (ResultsDate(*item)
                                          for item in results)
                          if row.at <= now)
    timed = {row.at.date() for row in past if row.exact}
    past = [row for row in past if row.exact or row.at.date() not in timed]
    known = [row.at.date() for row in past if row.source != IDEA_TRIGGER]
    if known:
        cover = max(known) + timedelta(days=TRIGGER_COVER_DAYS)
        past = [row for row in past
                if row.source != IDEA_TRIGGER or row.at.date() > cover]
    return sorted(past, key=lambda row: (row.at, -rank(row.source)))


def next_result(upcoming: Sequence[Any], now: datetime,
                last: Any = None) -> Any:
    """The next scheduled results date after the last one, from the best
    source that has one (ir_calendar, host_reported, idea_trigger)."""
    from .results_calendar import ResultsDate, rank

    rows = [row for row in (ResultsDate(*item) for item in upcoming)
            if row.at > now
            and (last is None or row.at.date() > last.at.date())]
    if not rows:
        return None
    best = min(rank(row.source) for row in rows)
    return min(row for row in rows if rank(row.source) == best)


def results_view(records: Sequence[Any], *, now: datetime,
                 calendar: Mapping[str, Sequence[Any]] | None = None,
                 upcoming: Mapping[str, Sequence[Any]] | None = None,
                 ) -> dict[str, dict[str, str]]:
    """Per symbol ``{"last_results", "next_results"}`` words."""
    from .results_calendar import word

    calendar = results_calendar(records) if calendar is None else calendar
    upcoming = upcoming_results(records) if upcoming is None else upcoming
    view = {}
    for name in sorted(set(calendar) | set(upcoming)):
        past = effective_results(calendar.get(name, ()), now)
        last = past[-1] if past else None
        view[name] = {
            "last_results": word(last),
            "next_results": word(next_result(upcoming.get(name, ()), now,
                                             last)),
        }
    return view


def price_observations(records: Sequence[Any]) -> dict[str, list[
        tuple[datetime, float]]]:
    """IBKR last prices the forecast ledger recorded, per symbol."""
    found: dict[str, list[tuple[datetime, float]]] = {}
    instruments = _forecast_instruments(records)

    def add(name: str, at: Any, value: Any) -> None:
        when = _aware(at)
        price = _number(value)
        if when is not None and price is not None and price > 0:
            found.setdefault(name, []).append((when, price))

    for record in records:
        if not isinstance(record, Mapping):
            continue
        payload = _payload(record)
        kind = record.get("record_type")
        if kind == "forecast_registered":
            metric = _map(payload.get("metric"))
            name = symbol(_map(metric.get("source")).get("instrument_ref"))
            if name and metric.get("name") == INSTRUMENT_PRICE_METRIC:
                add(name, metric.get("baseline_observed_at"),
                    metric.get("baseline_value"))
        elif kind == "forecast_outcome":
            match = instruments.get(_text(payload.get("forecast_id")))
            if match and match[1].get("name") == INSTRUMENT_PRICE_METRIC:
                add(match[0], payload.get("observed_at"),
                    payload.get("observed_value"))
    return {name: sorted(rows) for name, rows in found.items()}


def thesis_status(
    payload: Mapping[str, Any], *, now: datetime,
    results: Sequence[Any] = (),
    prices: Sequence[tuple[datetime, float]] = (),
) -> dict[str, Any]:
    """``{stale, reason, last_results}`` for one version at ``now``;
    ``results`` are ``(at, source[, exact])`` rows."""
    from .results_calendar import word

    written = _aware(payload.get("written_at"))
    past = effective_results(results, now)
    status: dict[str, Any] = {
        "stale": False, "reason": None,
        "last_results": word(past[-1] if past else None),
    }
    if written is None:
        return {**status, "stale": True, "reason": "written_at unreadable"}
    after = [row for row in past if row.at > written]
    if after:
        latest = after[-1]
        return {**status, "stale": True, "reason": (
            f"results {latest.at.date().isoformat()} ({latest.source}) after "
            f"written {written.date().isoformat()}")}
    scenarios = _map(payload.get("scenarios"))
    bear = _number(_map(scenarios.get("bear")).get("price"))
    bull = _number(_map(scenarios.get("bull")).get("price"))
    seen = [(when, price) for when, price in prices if written < when <= now]
    if seen and bear is not None and bull is not None:
        when, price = max(seen)
        if price < bear or price > bull:
            return {**status, "stale": True, "reason": (
                f"price {price:g} on {when.date().isoformat()} outside the "
                f"bear to bull band {bear:g} to {bull:g}")}
    due = sorted(
        (_after_close(day), _text(_map(row).get("signal")))
        for key in ("kill_signals", "upgrade_signals")
        for row in _list(payload.get(key))
        for day in [_day(_map(row).get("by"))]
        if day is not None and written < _after_close(day) <= now)
    if due:
        when, signal = due[-1]
        return {**status, "stale": True, "reason": (
            f"signal dated {when.date().isoformat()} reached: "
            f"{_clip(signal, 80)}")}
    horizon = _day(payload.get("horizon"))
    if horizon is not None and now.date() >= horizon:
        return {**status, "stale": True,
                "reason": f"horizon {horizon.isoformat()} reached"}
    return status


def version_rows(
    records: Sequence[Any], *, now: datetime,
) -> list[dict[str, Any]]:
    """Per symbol: the current version, whether it is stale and the name's
    last and next results."""
    calendar = results_calendar(records)
    upcoming = upcoming_results(records)
    view = results_view(records, now=now, calendar=calendar,
                        upcoming=upcoming)
    prices = price_observations(records)
    rows = []
    for name, payload in sorted(current_versions(records).items()):
        status = thesis_status(payload, now=now,
                               results=calendar.get(name, ()),
                               prices=prices.get(name, ()))
        scenarios = _map(payload.get("scenarios"))
        rows.append({
            "symbol": name,
            "version_id": payload.get("version_id"),
            "written_at": payload.get("written_at"),
            "horizon": payload.get("horizon"),
            "band": [_map(scenarios.get("bear")).get("price"),
                     _map(scenarios.get("bull")).get("price")],
            "stale": status["stale"],
            "reason": status["reason"],
            "last_results": status["last_results"],
            "next_results": _map(view.get(name)).get(
                "next_results", UNKNOWN_RESULTS),
            "supersedes": payload.get("supersedes"),
            "provenance": _map(payload.get("provenance")).get("kind"),
        })
    return rows


def payoff_thesis(payload: Mapping[str, Any]) -> dict[str, Any]:
    """A version in the shape runtime/option_payoff.read_thesis reads."""
    scenarios = _map(payload.get("scenarios"))
    return {
        **{name: {"p": _map(scenarios.get(name)).get("p"),
                  "price": _map(scenarios.get(name)).get("price")}
           for name in SCENARIOS},
        "version": payload.get("version_id"),
        "written_at": payload.get("written_at"),
        "horizon": payload.get("horizon"),
        "dividend": payload.get("dividend"),
        "share_basis": payload.get("share_basis"),
    }


# -------------------------------------------------- NEXT_RUN and FEEDBACK

DIVIDEND_NOTE = (
    "dividend: required for a name that pays dividends, else omitted; a "
    "dated, sourced estimate, never a guess: declared or announced "
    "ex_dates, else a yearly per_share_per_year or yield_per_year. Without "
    "it a payer's rolls say 'dividend not modelled'."
)

SHARE_BASIS_NOTE = (
    "YYYY-MM-DD, the day whose listed share the prices are per; required "
    "when a split or distribution (corporate_actions.json) falls before the "
    "horizon, else no verdict on the name"
)

NEXT_RUN_NOTE = (
    "Pricing runs cite a current version_id (decision.thesis_version_id on "
    "a new sale) and never edit a thesis; a name "
    "with no thesis or a stale one gets no new premium. Off-hours, one name "
    "per run: write thesis_update (shape in FEEDBACK theses.write_shape), "
    "or adopt a draft by citing its id in thesis_update.provenance.draft_ids."
    " last_results and next_results: 'date source' or unknown (no results "
    "date known: check one before relying on a thesis). latest_verdict: the "
    "operator's latest verdict on the name; a sale like one he rejected "
    "needs a version written after it that treats his words in "
    "operator_views. passing_strikes: the lowest call and highest put "
    "strike of the newest accepted chain read at the longest listed expiry "
    "with a positive thesis value. His quantified view must also pass "
    "until operator_view_comparison is active; then disclose both and "
    "agree/differs without a view-only veto. Derived each pass, "
    "never a stored level; no strike quoted there passes means do not sell "
    "there, and a missing read means read the chain first (duties "
    "chain_read asks for it in the US session)."
)
# Recognize the exact prior static note in cached work orders. Custom
# additions must stay intact rather than being mistaken for repeated guidance.
PRIOR_NEXT_RUN_NOTE = NEXT_RUN_NOTE.replace(
    "with a positive thesis value. His quantified view must also pass "
    "until operator_view_comparison is active; then disclose both and "
    "agree/differs without a view-only veto. Derived each pass, ",
    "with a positive thesis value (and under his latest view when the "
    "version treats it), derived each pass from the version and that read, ",
    1,
)
WRITE_SHAPE = {
    "symbol": "<SYM>",
    "horizon": "<YYYY-MM-DD: the expiry the scenarios refer to>",
    "scenarios": {
        name: {"p": "<0..1, the three sum to 1>",
               "price": "<mean share price inside this band at the "
                        "horizon (the payoff fits a lognormal to the bands)>",
               "drivers": [{"claim": "<quantified driver>",
                            "source": "<primary SEC 10-Q/10-K/8-K exhibit "
                                      "or company IR results release URL; "
                                      "record the actual read in the adopting "
                                      "candidate, see source_check_shape>",
                            "observed_at": "<YYYY-MM-DD>"}]}
        for name in SCENARIOS
    },
    "market_contrast_note": "<where this view differs from the market and "
                            "why, or 'no edge'; market odds are recomputed "
                            "live, never stored>",
    "kill_signals": [{"signal": "<observable>", "by": "<YYYY-MM-DD>"}],
    "upgrade_signals": [{"signal": "<observable>", "by": "<YYYY-MM-DD>"}],
    "operator_views": [{"words": "<verbatim>", "at": "<YYYY-MM-DD>",
                        "how_treated": "<agree or not, and what it moves>"}],
    "challenger": {"by": "<who>", "points": ["<attack>"],
                   "unresolved": ["<open disagreement>"]},
    "dividend": {
        "ex_dates": [{"date": "<YYYY-MM-DD>", "per_share": "<amount>"}],
        "per_share_per_year": "<or>", "yield_per_year": "<or, 0..1>",
        "currency": "<ISO>", "share_class": "<the class held>",
        "period": "<what it covers>", "observed_at": "<YYYY-MM-DD>",
        "source": "<URL or filing>", "note": DIVIDEND_NOTE,
    },
    "share_basis": {"as_of": f"<{SHARE_BASIS_NOTE}>",
                    "note": "<which share, e.g. one Class A share before "
                            "the Class C distribution>"},
    "provenance": {"kind": "host | panel | bootstrap_agent",
                   "draft_ids": ["<research_inbox record id>"]},
    "supersedes": "<the current version_id, or null>",
}

SOURCE_CHECK_NOTE = (
    "DQ13 checks the adopting candidate, not a source_check flag: put actual "
    "reads in research[].tool_calls (tool_call_id, call, nonempty result), "
    "with the symbol in that row's question or finding. Open primary SEC "
    "10-Q/10-K or 8-K exhibits and company IR releases; record their URL in "
    "call or provenance.source_refs and source/date in scenario drivers. "
    "Open the matching public checklist in FEEDBACK research_inbox.items. "
    "Compare each driver, retaining contradictions and unknowns. "
    "FEEDBACK theses.source_check_shape has the exact fields."
)

SOURCE_CHECK_SHAPE = {
    "research": [{
        "question": "<SYM>: do the thesis drivers survive the primary filings?",
        "finding": "<confirm or contradict each driver, with document date "
                   "and section; a failed read is unknown, not confirmation>",
        "tool_calls": [{
            "tool_call_id": "<this run's actual tool call id>",
            "tool": "<actual research tool>",
            "call": {"action": "open", "arguments": {"url": "<primary URL>"}},
            "result": "<actual returned source content or nonempty structured "
                      "result, never an invented read>",
            "provenance": {"source_refs": ["<primary URL or SEC accession>"]},
        }],
    }],
    "note": (
        "These are candidate fields, not thesis_update fields. Alternatively "
        "evidence_calls[].call uses the same tool-call object and must reach "
        "a URL/accession cited in the version's scenario drivers, through "
        "call or provenance.source_refs. DQ13 currently detects an answered "
        "symbol-specific research call or a cited-source match; it does not "
        "verify primary-source quality or that every driver was checked. "
        "A source URL, prose verdict or stored source_check flag alone counts "
        "nothing. Preserve tool manifest and stage evidence as usual. "
        "Confirmation still writes a complete thesis_update with supersedes "
        "set to the current version_id: later reads cannot rewrite its "
        "immutable adopting candidate. Keep unchanged beliefs and challenger "
        "points; the new version records verification, not forced new beliefs."
    ),
}


def work_order_inputs(
    records: Sequence[Any], *, now: datetime,
    profile_root: Path | str | None = None,
    passing: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """What build_work_order needs for NEXT_RUN ``theses``; with
    ``profile_root``, the operator's verdicts (runtime/operator_views.py)
    for each row's ``latest_verdict``; ``passing`` the
    runtime/passing_strikes.py block (or line) per symbol (FEEDBACK's,
    this pass), whose ``read_needed`` the chain_read duty reads.
    Each draft carries the repository path of its body (``draft_path``):
    the host's connector cannot list research_inbox, so it opens the file
    by that path.     ``unchecked``: current versions from any author
    without a canonical source check (runtime/thesis_draft_review.py), each
    with the sources a re-check opens, for ``recheck_duty``."""
    from .thesis_draft_review import (
        input_loader, rejected_draft_ids, unchecked_rows,
    )
    from .thesis_premises import due

    inputs: dict[str, Any] = {
        "versions": version_rows(records, now=now),
        "results": results_view(records, now=now),
        "drafts": [{"draft_id": row.get("draft_id"),
                    "symbol": row.get("symbol"),
                    **({"path": path} if (path := draft_path(
                        row, profile_root)) else {}),
                    **({"sources": sources} if (sources := public_refs(
                        row.get("content"))) else {})}
                   for row in open_drafts(records)][:MAX_LISTED_DRAFTS],
        "result_refs": result_refs(records),
        "rejections": rejection_lines(records),
        "rejected_drafts": sorted(rejected_draft_ids(records)),
        "decisions": thesis_decisions(records),
        "premises_due_for_scoring": due(records, now=now),
        "unchecked": [
            {key: row[key] for key in (
                "version_id", "symbol", "draft_id", "sources", "draft_path")}
            for row in unchecked_rows(records, input_loader(profile_root))],
    }
    if profile_root is not None:
        from .operator_views import load_verdicts

        inputs["verdicts"] = load_verdicts(profile_root, records, until=now)
    if passing:
        inputs["passing"] = dict(passing)
    return inputs


def _results_word(results: Mapping[str, Any], name: str, key: str) -> str:
    value = _text(_map(results.get(name)).get(key))
    return value or UNKNOWN_RESULTS


def _results_day(value: Any) -> str | None:
    """The date of a ``"YYYY-MM-DD source"`` word."""
    text = _text(value)
    return text[:10] if _day(text[:10]) is not None else None


def _trading_day_after(day: date, count: int) -> date:
    from .us_trading_calendar import is_trading_day

    for _ in range(count):
        day += timedelta(days=1)
        while not is_trading_day(day):
            day += timedelta(days=1)
    return day


def _trading_days_from(start: date, end: date) -> int:
    """US trading days after ``start`` up to and including ``end``."""
    from .us_trading_calendar import is_trading_day

    count, day = 0, start
    while day < end:
        day += timedelta(days=1)
        count += is_trading_day(day)
    return count


def _urgency(
    row: Mapping[str, Any], version: Mapping[str, Any] | None,
    today: date | None,
) -> tuple[int, str]:
    """``(0, deadline)`` when the name's last results are at most
    REFRESH_TRADING_DAYS trading days old and no version was written after
    them (none, or a version stale because of them); ``(-1, deadline)``
    when that deadline, on or after REFRESH_SINCE, has passed (overdue);
    ``(1, results day)`` when its next results are at most
    SOON_TRADING_DAYS trading days away; ``(2, "")`` otherwise or without
    a clock. Results words only; the budget's serialization order, never a
    judgement of the name."""
    if today is None:
        return 2, ""
    last = _day(_results_day(row.get("last_results")))
    # thesis_status checks results first: a version stale for any other
    # reason was written after every past results date.
    newer = version is not None and not _text(version.get("reason")).startswith(
        ("results ", "written_at unreadable"))
    if last is not None and last <= today and not newer:
        deadline = _trading_day_after(last, REFRESH_TRADING_DAYS)
        if today <= deadline:
            return 0, deadline.isoformat()
        if deadline >= REFRESH_SINCE:
            return -1, deadline.isoformat()
    upcoming = _day(_results_day(row.get("next_results")))
    if (upcoming is not None and today <= upcoming
            <= _trading_day_after(today, SOON_TRADING_DAYS)):
        return 1, upcoming.isoformat()
    return 2, ""


def _deadline_facts(
    row: Mapping[str, Any], urgency: tuple[int, str], today: date | None,
) -> dict[str, Any]:
    """What a thesis_needed row publishes so the host reasons the order
    from facts: ``refresh_due_by`` (refresh due or overdue, ``_urgency``),
    ``overdue_days`` (US trading days past it) and
    ``results_in_trading_days`` (to the next results, 0 on the day)."""
    if today is None:
        return {}
    level, day = urgency
    facts: dict[str, Any] = {}
    if level <= 0:
        facts["refresh_due_by"] = day
    if level < 0:
        facts[OVERDUE_KEY] = _trading_days_from(_day(day), today)
    upcoming = _day(_results_day(row.get("next_results")))
    if upcoming is not None and today <= upcoming:
        facts["results_in_trading_days"] = _trading_days_from(today, upcoming)
    return facts


def _names_of(values: Any, key: str | None = None) -> list[str]:
    """Symbols from a list of strings or mappings, in order, once."""
    out: list[str] = []
    seen: set[str] = set()
    items = values if isinstance(values, Sequence) and not isinstance(
        values, (str, bytes)) else []
    for value in items:
        raw = value.get(key) if key and isinstance(value, Mapping) else value
        name = symbol(raw)
        if name and name not in seen:
            seen.add(name)
            out.append(name)
    return out


def _public_ref(value: str) -> bool:
    """A public URL or SEC accession. Not a path, not account text."""
    if value.startswith(("https://", "http://")):
        return "localhost" not in value and not private_text(value)
    return _ACCESSION.fullmatch(value) is not None


def public_refs(value: Any, limit: int = MAX_DUTY_SOURCES) -> list[str]:
    """URLs and accessions in ``value``, public only, capped."""
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    found: list[str] = []
    for match in [*_SOURCE_URL.findall(text), *_ACCESSION.findall(text)]:
        if match not in found and _public_ref(match):
            found.append(match)
        if len(found) == limit:
            break
    return found


def result_refs(records: Sequence[Any]) -> dict[str, list[str]]:
    """Public refs on each name's newest results-calendar observation."""
    from .results_calendar import latest_observations

    out: dict[str, list[str]] = {}
    for name, payload in latest_observations(records).items():
        refs: list[str] = []
        for key in ("reported", "scheduled"):
            for item in _list(_map(payload).get(key)):
                ref = _text(_map(item).get("ref"))
                if ref and ref not in refs and _public_ref(ref):
                    refs.append(ref)
                if len(refs) == MAX_DUTY_SOURCES:
                    break
        if refs:
            out[name] = refs
    return out


def rejection_lines(records: Sequence[Any]) -> dict[str, str]:
    """The latest rejection reason per symbol, clipped, or omitted when it
    looks like the operator's book."""
    latest: dict[str, tuple[datetime, str]] = {}
    for record in records:
        if not isinstance(record, Mapping) or record.get(
                "record_type") != "thesis_draft_review":
            continue
        payload = _payload(record)
        if _text(payload.get("verdict")) != "rejected":
            continue
        name = symbol(payload.get("symbol"))
        reason = _text(payload.get("reason"))
        if not name or not reason or private_text(reason):
            continue
        at = _aware(payload.get("reviewed_at")) or _created(record)
        if at is None:
            continue
        held = latest.get(name)
        if held is None or at >= held[0]:
            latest[name] = (at, reason[:MAX_REJECTION_CHARS])
    return {name: reason for name, (_at, reason) in latest.items()}


def duty_evidence(inputs: Mapping[str, Any] | None, name: str
                  ) -> dict[str, Any]:
    """What one run needs to finish ``name``: an open draft's path, public
    source refs, and the prior rejection if one was recorded. No figures
    added here; a private reason is left out."""
    block = _map(inputs)
    drafts = [row for row in map(_map, _list(block.get("drafts")))
              if symbol(row.get("symbol")) == name]
    draft = drafts[0] if drafts else {}
    sources: list[str] = []
    for ref in [*_list(_map(block.get("result_refs")).get(name)),
                *_list(draft.get("sources"))]:
        text = _text(ref)
        if text and text not in sources and _public_ref(text):
            sources.append(text)
        if len(sources) == MAX_DUTY_SOURCES:
            break
    out: dict[str, Any] = {}
    if sources:
        out["sources"] = sources
    path = _text(draft.get("path"))
    draft_id = _text(draft.get("draft_id"))
    if path:
        out["path"] = path
        if draft_id:
            out["draft_id"] = draft_id
    reason = _text(_map(block.get("rejections")).get(name))
    if reason and not private_text(reason):
        out["prior_rejection"] = reason[:MAX_REJECTION_CHARS]
    return out


def thesis_needed(
    held: Iterable[str], *, versions: Sequence[Mapping[str, Any]],
    premium_hints: Sequence[Any] = (), risk_flags: Sequence[Any] = (),
    results_by_name: Mapping[str, Mapping[str, Any]] | None = None,
    now: datetime | None = None,
    coverage: Sequence[str] = (),
    drafts: Sequence[Any] = (),
) -> list[dict[str, Any]]:
    """Every held name without a current thesis (``next_run_block`` shows
    MAX_THESIS_NEEDED and every overdue one), each with its last and next
    results words (``results_view``) and, at ``now``, its deadline facts
    (``_deadline_facts``), so the host reasons the order from facts. The
    order is a deterministic serialization for the size budget. An overdue
    refresh first, oldest deadline first, never cut. Then a results event
    on or after REFRESH_SINCE with no version since (an open draft before
    one without). Then a name on ``coverage`` (symbols only, passed in,
    never a figure or a published rank) that still has no current thesis.
    Then a concentration flag, then ``_urgency``, then how many
    premium_hints and risk_flags rows name it, the next results date and
    the symbol. Without the deadlines most next_results read unknown and
    the cut was alphabetical: on 2026-10-30 it left out two names that
    reported the day before."""
    return _needed(held, versions=versions, premium_hints=premium_hints,
                   risk_flags=risk_flags, results_by_name=results_by_name,
                   now=now, coverage=coverage,
                   draft_symbols=_names_of(drafts, "symbol"))[0]


def _needed(
    held: Iterable[str], *, versions: Sequence[Mapping[str, Any]],
    premium_hints: Sequence[Any], risk_flags: Sequence[Any],
    results_by_name: Mapping[str, Mapping[str, Any]] | None,
    now: datetime | None,
    coverage: Sequence[str] = (),
    draft_symbols: Sequence[str] = (),
) -> tuple[list[dict[str, Any]], dict[str, tuple[int, str]], date | None]:
    """``thesis_needed`` rows with each name's ``_urgency`` and the New
    York date it was judged on (None without a clock)."""
    from .us_trading_calendar import NEW_YORK

    today = None if now is None else (
        now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)
    ).astimezone(NEW_YORK).date()
    by_name = {_text(row.get("symbol")): row for row in versions
               if isinstance(row, Mapping)}
    types: dict[str, list[str]] = {}
    for row in [*premium_hints, *risk_flags]:
        row = _map(row)
        name = canonical_underlying(row.get("underlying"))
        if name:
            types.setdefault(name, []).append(_text(row.get("type")))
    results = results_by_name or {}
    names = {name for name in (canonical_underlying(value)
                               for value in held) if name} | set(types)
    rows = []
    urgency: dict[str, tuple[int, str]] = {}
    for name in names:
        version = by_name.get(name)
        if version is not None and not version.get("stale"):
            continue
        row = {
            "symbol": name,
            "why": ("no thesis" if version is None
                    else f"stale: {version.get('reason')}"),
            "exposure": sorted(set(types.get(name, []))),
            "last_results": _results_word(results, name, "last_results"),
            "next_results": _results_word(results, name, "next_results"),
        }
        urgency[name] = _urgency(row, version, today)
        row.update(_deadline_facts(row, urgency[name], today))
        rows.append(row)
    gaps = {name: index for index, name in enumerate(_names_of(coverage))}
    drafted = set(draft_symbols)

    def _window(name: str) -> bool:
        level, _deadline = urgency[name]
        last = _day(_results_day(rows_by[name].get("last_results")))
        return level <= 0 and last is not None and last >= REFRESH_SINCE

    rows_by = {row["symbol"]: row for row in rows}
    rows.sort(key=lambda row: (
        # An overdue refresh first, oldest deadline first.
        urgency[row["symbol"]][0] >= 0,
        urgency[row["symbol"]][1] if urgency[row["symbol"]][0] < 0 else "",
        # DQ11 window before an older refresh and before a coverage gap.
        not _window(row["symbol"]),
        row["symbol"] not in drafted if _window(row["symbol"]) else True,
        row["symbol"] not in gaps,
        gaps.get(row["symbol"], len(gaps)),
        CONCENTRATION_FLAG not in row["exposure"],
        *urgency[row["symbol"]],
        row["symbol"] not in drafted,
        -len(types.get(row["symbol"], [])),
        _results_day(row["next_results"]) or "9999-12-31",
        row["symbol"],
    ))
    return rows, urgency, today


def refresh_queue(
    inputs: Mapping[str, Any], *, held: Iterable[str],
    premium_hints: Sequence[Any] = (), risk_flags: Sequence[Any] = (),
    now: datetime | None = None,
    coverage: Sequence[str] = (),
) -> list[dict[str, str]]:
    """Unchecked top-exposure versions first, then due held-name thesis work
    in ``thesis_needed`` order at ``now``: an overdue refresh, a results event on or after
    REFRESH_SINCE with no version since, a coverage-list name with no
    current thesis (``by`` COVERAGE_BY, DQ13's first date), an older
    refresh due, or results in the next PRE_RESULTS_TRADING_DAYS trading
    days and no current thesis. Each row is ``symbol``, ``why`` (results
    words and the version, never a price) and ``by``. Empty without a
    clock."""
    versions = [_map(row) for row in _list(inputs.get("versions"))]
    drafts = _names_of(inputs.get("drafts"), "symbol")
    rows, urgency, today = _needed(
        held, versions=versions, premium_hints=premium_hints,
        risk_flags=risk_flags, results_by_name=_map(inputs.get("results")),
        now=now, coverage=coverage, draft_symbols=drafts)
    if today is None:
        return []
    soon = _trading_day_after(today, PRE_RESULTS_TRADING_DAYS).isoformat()
    ids = {_text(row.get("symbol")): _text(row.get("version_id"))
           for row in versions}
    gaps = set(_names_of(coverage))
    queue = []
    for row in rows:
        name = row["symbol"]
        level, day = urgency[name]
        version = ids.get(name)
        if level <= 0:
            why = f"results {row['last_results']} came, " + (
                f"{version} is older" if version else "no thesis") + (
                ", overdue" if level < 0 else "")
        elif level == 1 and day <= soon:
            why = f"results {row['next_results']} ahead, " + (
                f"{version} stale" if version else "no thesis")
        elif name in gaps:
            why, day = "no current thesis", COVERAGE_BY
        else:
            continue
        item = {"symbol": name, "why": why, "by": day}
        if deferred := deferred_decision(inputs, row, now):
            item.update(status="deferred", revisit_at=deferred["revisit_at"])
        queue.append(item)
    # The coverage input is already the top-exposure names, symbols only.
    # An unchecked adoption is a coverage gap even with a current version.
    unchecked = {_text(row.get("symbol")): row for row in
                 map(_map, _list(inputs.get("unchecked")))}
    first = []
    for name in _names_of(coverage):
        check = unchecked.get(name)
        if check is None:
            continue
        item = {
            "symbol": name,
            "version_id": _text(check.get("version_id")),
            "why": "adopted, sources unchecked",
            "by": COVERAGE_BY,
        }
        needed = next((row for row in rows if row["symbol"] == name),
                      {"symbol": name, "last_results": _results_word(
                          _map(inputs.get("results")), name, "last_results")})
        if deferred := deferred_decision(inputs, needed, now):
            item.update(status="deferred", revisit_at=deferred["revisit_at"])
        first.append(item)
    names = {row["symbol"] for row in first}
    queue = first + [row for row in queue if row["symbol"] not in names]
    return queue


def deferred_decision(
    inputs: Mapping[str, Any], row: Mapping[str, Any],
    now: datetime | None,
) -> Mapping[str, Any] | None:
    if now is not None and now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    name = _text(row.get("symbol"))
    version = next((_map(v).get("version_id") for v in _list(
        inputs.get("versions")) if _map(v).get("symbol") == name), None)
    for decision in reversed(_list(inputs.get("decisions"))):
        decision = _map(decision)
        at = _aware(decision.get("decided_at"))
        revisit = _aware(decision.get("revisit_at"))
        if (decision.get("symbol") != name or now is None
                or at is None or revisit is None or not at <= now < revisit
                or decision.get("verdict") != "no_thesis_yet"
                or decision.get("version_id") != version
                or decision.get("last_results") != row.get("last_results")):
            continue
        known = set(_list(decision.get("draft_ids")))
        if any(_map(d).get("symbol") == name
               and _map(d).get("draft_id") not in known
               for d in _list(inputs.get("drafts"))):
            continue
        return decision
    return None


def refresh_duty(queue: Sequence[Mapping[str, Any]],
                 inputs: Mapping[str, Any] | None = None,
                 ) -> dict[str, Any] | None:
    """Duty ``thesis_refresh``: the first ``refresh_queue`` name, why and
    by when, the next names in ``then``, and the evidence for that one
    run (open draft path, public source refs, prior rejection). Due
    off-hours (work_order makes it ``upcoming`` in the US session, whose
    live-market duties keep their place). No name, no duty. The label
    names the work; what it asks beyond that is work_order.DUE_DETAIL's."""
    rows = [_map(row) for row in queue if _text(_map(row).get("symbol"))
            and _map(row).get("status") != "deferred"]
    if not rows:
        return None
    first = rows[0]
    name = _text(first.get("symbol"))
    then = [_text(row.get("symbol")) for row in rows[1:]][:MAX_REFRESH_THEN]
    if first.get("version_id") and (check := recheck_duty(inputs, name=name)):
        return {
            **check, "id": REFRESH_DUTY_ID,
            "why": _text(first.get("why")), "by": _text(first.get("by")),
            **({"then": then} if then else {}),
            "label": (f"Check {name}'s thesis sources first by "
                      f"{_text(first.get('by'))}: {check['label']}"),
        }
    info = duty_evidence(inputs, name)
    label = (f"Refresh {name}'s thesis first: a thesis_update on "
             f"{name} by {_text(first.get('by'))}")
    if info.get("path"):
        label += f". Open {info['path']}"
        if info.get("draft_id"):
            label += f" and cite {info['draft_id']}"
        if info.get("prior_rejection"):
            label += (". prior_rejection is an earlier draft, not this one")
    elif info.get("prior_rejection"):
        label += (". Prior draft rejected; write a new thesis and do not "
                  "re-adopt it")
    else:
        label += ". No open draft: write the thesis_update"
    if info.get("sources"):
        label += ". Cite " + ", ".join(info["sources"][:2])
    label += (". Finish with thesis_update or thesis_decision "
              "(no_thesis_yet, reason, revisit_at). A draft rejection alone "
              "leaves the coverage gap; prose records neither outcome")
    label += ". " + SOURCE_CHECK_NOTE
    return {
        "id": REFRESH_DUTY_ID, "status": "due_now", "symbol": name,
        "why": _text(first.get("why")), "by": _text(first.get("by")),
        **({"then": then} if then else {}),
        **info,
        "label": label,
    }


def next_run_block(
    inputs: Mapping[str, Any], *, held: Iterable[str],
    premium_hints: Sequence[Any] = (), risk_flags: Sequence[Any] = (),
    now: datetime | None = None,
    coverage: Sequence[str] = (),
) -> dict[str, Any]:
    """NEXT_RUN ``theses``: compact rows, the names that need a thesis
    (every overdue refresh and at least the first MAX_THESIS_NEEDED in
    ``thesis_needed`` order at ``now``; ``thesis_needed_not_shown`` counts
    the rest, a count and never names)
    and drafts waiting for adoption. A version or thesis_needed row whose
    name has an operator verdict carries ``latest_verdict``, one short line
    (runtime/operator_views.latest_verdict_lines); a version row its
    ``passing_strikes`` line when ``inputs`` has one."""
    from .operator_views import latest_verdict_lines
    from .thesis_premises import due_lines

    versions = [_map(row) for row in _list(inputs.get("versions"))]
    rows = [
        {key: row.get(key) for key in (
            "symbol", "version_id", "written_at", "band", "stale",
            "reason", "last_results", "next_results")}
        for row in versions
    ][:MAX_NEXT_RUN_VERSIONS]
    needed = thesis_needed(
        held, versions=versions, premium_hints=premium_hints,
        risk_flags=risk_flags, results_by_name=_map(inputs.get("results")),
        now=now, coverage=coverage, drafts=_list(inputs.get("drafts")))
    for row in needed:
        if deferred := deferred_decision(inputs, row, now):
            row["deferred_until"] = deferred["revisit_at"]
    needed.sort(key=lambda row: (
        "deferred_until" in row and OVERDUE_KEY not in row))
    # An overdue refresh is never cut (they sort first).
    shown = max(MAX_THESIS_NEEDED,
                sum(OVERDUE_KEY in row for row in needed))
    not_shown = max(0, len(needed) - shown)
    needed = needed[:shown]
    lines = latest_verdict_lines(
        _list(inputs.get("verdicts")),
        [_text(row.get("symbol")) for row in [*rows, *needed]])
    for row in [*rows, *needed]:
        line = lines.get(_text(row.get("symbol")))
        if line:
            row["latest_verdict"] = line
    passing = _map(inputs.get("passing"))
    for row in rows:
        value = passing.get(_text(row.get("symbol")))
        line = _text(_map(value).get("line") if isinstance(value, Mapping)
                     else value)
        if line:
            row["passing_strikes"] = line
    return {
        "versions": rows,
        "thesis_needed": needed,
        **({NOT_SHOWN_KEY: not_shown} if not_shown else {}),
        "drafts": _list(inputs.get("drafts"))[:MAX_LISTED_DRAFTS],
        **({"premises_due_for_scoring": due_lines(inputs["premises_due_for_scoring"])}
           if inputs.get("premises_due_for_scoring") else {}),
        "note": NEXT_RUN_NOTE,
    }


REVIEW_DUTY_ID = "thesis_review"


def review_duty(block: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """A due duty while a published draft waits for adoption: the draft of
    the name that most needs a thesis (``thesis_needed`` order), else the
    newest draft, excluding deferred no-thesis names. No draft, no duty.
    The label names the body's path; a draft the host cannot open is
    ``draft_unreadable`` in its rationale, never a rejection, and only a
    ``thesis_draft_review`` row rejects (prose does not), so the duty stays
    due until then."""
    deferred = {_map(row).get("symbol") for row in _list(
        _map(block).get("thesis_needed")) if _map(row).get("deferred_until")}
    drafts = [_map(row) for row in _list(_map(block).get("drafts"))
              if _text(_map(row).get("draft_id"))
              and _map(row).get("symbol") not in deferred]
    if not drafts:
        return None
    order = [_text(_map(row).get("symbol"))
             for row in _list(_map(block).get("thesis_needed"))]
    rank = {name: index for index, name in enumerate(order)}
    draft = min(drafts, key=lambda row: rank.get(
        _text(row.get("symbol")), len(rank)))
    symbol, draft_id = _text(draft.get("symbol")), _text(
        draft.get("draft_id"))
    path = _text(draft.get("path"))
    where = path or f"its research_inbox record {draft_id}"
    return {
        "id": REVIEW_DUTY_ID, "status": "due_now",
        "symbol": symbol, "draft_id": draft_id,
        "label": review_label(draft_id, symbol, where),
    }


def review_label(draft_id: str, symbol: str, where: str) -> str:
    """The thesis_review duty's label (runtime/next_run_diet.py says its
    steps once in FEEDBACK next_run_guide and points to them)."""
    return (
        f"review thesis draft {draft_id} for {symbol}: open {where}; if "
        "it cannot be opened, write draft_unreadable in "
        "decision.rationale and do not reject (the duty stays due). "
        "Record each source or IBKR read used to check it as a tool "
        f"call in research[].tool_calls of a research row on {symbol}. "
        "Then adopt it with thesis_update (cite the draft id in "
        "provenance.draft_ids, keep its challenger points) or reject it "
        "in top-level thesis_draft_review "
        f'[{{"draft_id": "{draft_id}", "verdict": "rejected", '
        '"reason": "<why>"}]; a verdict other than rejected or adopted is '
        "thesis_draft_review_row_ignored and does not reject the draft; "
        "reject is recorded as rejected; prose alone rejects nothing. "
        "One name per run, never a sell price or strike")


RECHECK_DUTY_ID = "thesis_recheck"


def recheck_duty(inputs: Mapping[str, Any] | None, *, name: str | None = None
                 ) -> dict[str, Any] | None:
    """A due off-hours duty while any author's current version lacks a
    canonical source check (``work_order_inputs`` ``unchecked``, oldest
    first): open the version's cited sources, record each read, then
    confirm it with unchanged beliefs in a new version or correct it. Either
    replaces the current version, which clears it from FEEDBACK
    ``theses.unchecked_adoptions`` once the new run's check is recorded.
    No unchecked version, no duty."""
    rows = [_map(row) for row in _list(_map(inputs).get("unchecked"))
            if _text(_map(row).get("version_id"))
            and (name is None or _map(row).get("symbol") == name)]
    if not rows:
        return None
    row = rows[0]
    version, name = _text(row.get("version_id")), _text(row.get("symbol"))
    draft_id = _text(row.get("draft_id"))
    rejected = draft_id in _list(_map(inputs).get("rejected_drafts"))
    finish = (
        f"write a corrected host thesis_update (supersedes {version}, "
        "provenance.kind host, draft_ids []); its cited draft was rejected, "
        "never re-adopt it"
        if rejected else
        f"confirm or correct it with a complete host thesis_update "
        f"(supersedes {version}, provenance.kind host, draft_ids [])"
        if not draft_id else
        f"confirm it with thesis_update (supersedes {version}, this "
        "duty's draft_id in provenance.draft_ids) or write a corrected "
        "version")
    return {
        "id": RECHECK_DUTY_ID, "status": "due_now",
        "symbol": name, "version_id": version, "draft_id": draft_id,
        "sources": [_text(value) for value in _list(row.get("sources"))
                    if _text(value)],
        "label": (
            f"re-check {version}, adopted with no recorded source check "
            f"(off-hours): its claims are in theses/{slug(name)}.md; open "
            "this duty's sources, record each read as a tool call in "
            f"research[].tool_calls of a research row on {name}, then "
            f"{finish}. One name per run, never a sell price or strike. "
            + SOURCE_CHECK_NOTE),
    }


def summarise(
    records: Sequence[Any] = (), *, now: datetime | None = None,
    profile_root: Path | str | None = None,
    passing: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """FEEDBACK ``theses``; ``passing`` the runtime/passing_strikes.py
    block per symbol, each version row's ``passing_strikes``."""
    from .thesis_draft_review import (
        draft_verdicts, input_loader, unchecked_adoptions,
    )
    from .thesis_premises import summarise as premise_summary

    observed = now or datetime.now(timezone.utc)
    rows = version_rows(records, now=observed)
    for row in rows:
        block = _map(_map(passing).get(_text(row.get("symbol"))))
        if block.get("line"):
            row["passing_strikes"] = dict(block)
    recorded = {slug(_text(row.get("symbol"))) for row in rows}
    root = Path(profile_root) if profile_root is not None else (
        THESES_DIR.parent)
    directory = root / "theses"
    legacy = sorted(
        f"theses/{path.name}" for path in directory.glob("*.md")
        if path.stem not in recorded and path.name != "THESIS_TEMPLATE.md"
        and not placeholder_file(path)
    ) if directory.is_dir() else []
    _valid, invalid = load_thesis_drafts(root)
    return {
        "count": len(rows),
        "versions": rows,
        "drafts": [
            {key: row.get(key) for key in (
                "draft_id", "symbol", "worker_id", "provenance",
                "observed_at")}
            for row in open_drafts(records)
        ][:MAX_LISTED_DRAFTS],
        "invalid_drafts": invalid[:MAX_LISTED_DRAFTS],
        "draft_verdicts": draft_verdicts(records, input_loader(root)),
        "unchecked_adoptions": unchecked_adoptions(records,
                                                   input_loader(root)),
        "legacy_files": legacy,
        "write_shape": WRITE_SHAPE,
        "source_check_shape": SOURCE_CHECK_SHAPE,
        "premise_outcomes": premise_summary(records, now=observed),
        "no_thesis_shape": {
            "symbol": "<SYM>", "verdict": "no_thesis_yet",
            "reason": "<why no defensible sourced thesis yet, no book data>",
            "revisit_at": "<future ISO timestamp with offset>",
        },
        "decisions": thesis_decisions(records),
        "what_this_means": (
            "Recorded thesis versions projected here (theses/<SYM>.md "
            "shows the latest). Journal record IDs are citations only, not "
            "read paths; never open the audit directory for a version. "
            "Use this projected version history for comparisons. "
            "A version is stale when the name's results "
            "came after written_at, a price seen since is outside its bear to "
            "bull band, one of its dated kill or upgrade signals has come, or "
            "its horizon is reached. last_results and next_results are "
            "'YYYY-MM-DD source' (runtime/results_calendar.py: sec_8k, "
            "sec_10q, sec_10k, ir_calendar, host_reported, idea_trigger) or "
            "unknown when no source has a date. Beliefs only: never a sell "
            "price or strike. NEXT_RUN theses.thesis_needed lists held names "
            "without a current version. draft_verdicts: the latest host "
            "verdicts on drafts (adopted by a version citing it, or rejected "
            "in thesis_draft_review with a reason; a rejected draft is no "
            "longer offered), each with source_check: recorded when the "
            "adopting run recorded a tool call in research on the name or "
            "one reaching a cited source, else none. unchecked_adoptions: "
            "current versions adopted without a recorded source check. "
            "legacy_files are pre-record files "
            "that are not versions; a recorded version replaces each (a "
            "placeholder left where a legacy note was removed is not one). "
            "passing_strikes (runtime/passing_strikes.py) is derived on every "
            "pass from the version and the newest accepted chain read at the "
            "name's longest listed expiry: line, the lowest passing call and "
            "highest passing put (strike, premium, thesis value per share and "
            "the value under his latest view when the version treats it), "
            "the chain read used and his view; never stored as a level. "
            "read_needed: the chain read DQ4 still needs (why, expiry, the "
            "get_option_data span and the call and put strikes to quote, "
            "from the thesis), which NEXT_RUN duties chain_read asks for."
        ),
    }


# --------------------------------------------------------------- rendering

def _money(value: Any) -> str:
    number = _number(value)
    return f"{number:g}" if number is not None else "?"


def render(payload: Mapping[str, Any]) -> str:
    """The Markdown for one version: beliefs only, no book data."""
    scenarios = _map(payload.get("scenarios"))
    provenance = _map(payload.get("provenance"))
    lines = [
        f"# Thesis: {payload.get('symbol')} ({payload.get('version_id')})",
        "",
        "Rendered by the Mac from the journal record "
        f"`{version_record_id(_text(payload.get('symbol')), payload.get('version') or 0)}`."
        " The journal keeps every version; this file shows the latest. "
        "Beliefs about the business and the share price only: no sell "
        "price, strike or position data. Staleness is in NEXT_RUN and "
        "FEEDBACK `theses`.",
        "",
        f"- Written: {payload.get('written_at')} (cycle "
        f"{payload.get('cycle_id')})",
        f"- Horizon: {payload.get('horizon')}",
        f"- Supersedes: {payload.get('supersedes') or 'none'}",
        f"- Provenance: {provenance.get('kind')}"
        + (f"; drafts {', '.join(provenance.get('draft_ids') or [])}"
           if provenance.get("draft_ids") else ""),
        "",
        "## Scenarios at the horizon",
        "",
    ]
    for name in SCENARIOS:
        row = _map(scenarios.get(name))
        lines.append(f"### {name.capitalize()}: p {_money(row.get('p'))}, "
                     f"price {_money(row.get('price'))}")
        lines.append("")
        for driver in _list(row.get("drivers")):
            driver = _map(driver)
            lines.append(f"- {driver.get('claim')} (source: "
                         f"{driver.get('source')}; observed "
                         f"{driver.get('observed_at')})")
        lines.append("")
    lines += ["## Market contrast", "",
              _text(payload.get("market_contrast_note"))
              or "Not stated.", ""]
    dividend = _map(payload.get("dividend"))
    if dividend:
        dates = ", ".join(
            f"{_map(row).get('date')} {_map(row).get('per_share')}"
            for row in _list(dividend.get("ex_dates")))
        lines += ["## Dividend estimate", "",
                  f"- {dividend.get('per_share_per_year') or '-'} a share a "
                  f"year {dividend.get('currency') or ''}".rstrip()
                  + (f"; ex-dates {dates}" if dates else "")
                  + f" (source: {dividend.get('source')}; observed "
                  f"{dividend.get('observed_at')})", ""]
    basis = _map(payload.get("share_basis"))
    if basis:
        lines += ["## Share basis", "",
                  f"- Prices are per one share as listed on "
                  f"{basis.get('as_of')}"
                  + (f": {basis.get('note')}" if basis.get("note") else ""),
                  ""]
    for key, title in (("kill_signals", "Kill signals"),
                       ("upgrade_signals", "Upgrade signals")):
        lines += [f"## {title}", ""]
        rows = _list(payload.get(key))
        lines += [f"- {_map(row).get('signal')} (by {_map(row).get('by')})"
                  for row in rows] or ["- None stated."]
        lines.append("")
    lines += ["## Operator views", ""]
    views = _list(payload.get("operator_views"))
    lines += [f"- \"{_map(row).get('words')}\" ({_map(row).get('at')}): "
              f"{_map(row).get('how_treated')}" for row in views] or [
        "- None recorded."]
    lines += ["", "## Challenger", ""]
    challenger = _map(payload.get("challenger"))
    if challenger:
        lines.append(f"- By: {challenger.get('by')}")
        lines += [f"- Point: {point}" for point in _list(
            challenger.get("points"))]
        lines += [f"- Unresolved: {point}" for point in _list(
            challenger.get("unresolved"))]
    else:
        lines.append("- No challenger review recorded.")
    return "\n".join(lines).rstrip() + "\n"


def render_theses(
    records: Sequence[Any], theses_dir: Path | str,
) -> list[str]:
    """Write every symbol's latest version to ``theses/<SYM>.md`` when its
    content changed, over a legacy note or its placeholder too. A rendering
    the thesis privacy scan flags is not written."""
    from .privacy_boundary import scan_thesis_text

    directory = Path(theses_dir)
    written = []
    from .held_quantities import redact_published

    for name, payload in sorted(current_versions(records).items()):
        text, _replaced = redact_published(render(payload))
        if scan_thesis_text(text):
            print(f"thesis render skipped for {name}: private text")
            continue
        path = directory / f"{slug(name)}.md"
        try:
            if path.is_file() and path.read_text(encoding="utf-8") == text:
                continue
        except OSError:
            pass
        directory.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        written.append(str(path))
    return written
