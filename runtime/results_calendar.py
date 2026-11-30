"""Results calendar for held names, so a thesis goes stale on results (#416).

A thesis version is stale once the name reports after its ``written_at``
(runtime/theses.py), and new premium on a name stays paused until a thesis
newer than the name's latest results exists (prompts/host-task.md). Until
this module the only results dates were dated idea triggers and the SEC
forecast resolver, so most held names had none and the rule went quiet.
Here the Mac keeps, per held name, the dates the company reported and the
next scheduled one, from public sources only, each with a source word:

* ``sec_8k``: the newest 8-K with item 2.02 (results of operations), and
  ``sec_10q`` / ``sec_10k``: the newest original 10-Q or 10-K, from the SEC
  submissions index, timed by EDGAR's acceptance time. Only for names the
  SEC ticker list maps to a CIK and the sources file does not mark
  ``"sec": false`` (non-US listings: QKJ on Xetra is FixtureQkj, QKJ on the
  SEC list is Autoliv). Foreign private issuers (20-F, 6-K) have no such
  filings and read ``unknown`` unless another source covers them.
* ``ir_calendar``: the company's own financial calendar page, for names
  whose page the sources file lists. A date counts only when the smallest
  page element around it holds exactly that one date and a results label
  (results, quarterly statement, interim report, Q3 release,
  Quartalsmitteilung, ...) and no non-results word (roadshow, general
  meeting, dividend, ...). ``confirmed_events`` in the public sources
  file also carries primary-source announcements verified by a builder.
  These dated facts survive an automated-client failure. An ``at`` is
  supplied only when the announcement gives a results or presentation time.
* ``host_reported``: a date the host's accepted research read on the
  company's own site: a tool call whose URL is on the name's
  ``ir_domains`` and whose path is a calendar, event or earnings page, in
  a sentence that names results and exactly one full date.

A results event is the first public release of a fiscal period
(``first_releases``): a 10-Q or 10-K that follows an 8-K item 2.02 of its
own period is not a new one. The period comes from EDGAR's period of report
(``reportDate``, stored as ``period`` on the periodic entry): the release
was accepted after the period ended and at or before the filing. Without a
period, an 8-K item 2.02 at most ``SAME_PERIOD_DAYS`` before the filing is
taken as its release. A 10-Q or 10-K with no such release still counts.
A scheduled date that passes without having been moved counts as the
name's results date under its source word (runtime/theses.py). A date
without a time counts from 21:00 UTC, after the US close, like dated idea
triggers. Never an estimate: a name without such a date reads ``unknown``.

Record. One journal ``results_calendar`` record per name each time what the
Mac sees for it changes, record id ``results-calendar:<SYM>:<stamp>``::

    {"schema_version": 1, "symbol": "QZXX", "observed_at": "...Z",
     "reported": [{"source": "sec_8k", "date": "2026-10-28",
                   "at": "2026-10-28T20:04:44Z", "ref": "<accession>"},
                  {"source": "sec_10q", "date": "2026-10-28", "at": "...",
                   "ref": "<accession>", "period": "2026-09-30"}],
     "scheduled": [{"source": "ir_calendar", "date": "2026-11-05",
                    "ref": "<url>"}]}

``reported`` holds the newest date per source, ``at`` only when the source
gives the time. Public facts only: symbols already public in the accepted
inputs and NEXT_RUN, dates, accession numbers and public URLs.

Cadence. Once per executor pass on the Mac, after the accepted inputs load
(``run_host_cycle``), never in admission, history replay or a FEEDBACK-only
refresh; by default only for the local primary executor writing its
canonical journal. SEC fetches require ``SOVEREIGN_SEC_USER_AGENT`` (a
declared contact; none is in the code); IR pages, accepted host reads and
confirmed primary announcements still run without it.
``SOVEREIGN_RESULTS_CALENDAR=0`` disables it. Fetches are cached in
``~/.local/state/sovereign-results-calendar`` (or
``SOVEREIGN_RESULTS_CALENDAR_STATE``): the SEC ticker list for a week, each
name's submissions for ``SEC_MAX_AGE``, an IR page for ``IR_MAX_AGE``, a
failed fetch retried after ``RETRY_AFTER_FAILURE``, at most
``MAX_SEC_FETCHES`` SEC and ``MAX_IR_FETCHES`` page fetches a pass. A
network or parse failure never fails the pass: the name keeps what the
journal already holds, or reads ``unknown``.

    python -m runtime.results_calendar [--journal audit/host-cycle.jsonl]
        [--input-dir host_input] [--fetch]

The CLI prints each name's last and next results as runtime/theses.py reads
them from the journal; ``--fetch`` adds a preview of one pass, writing
nothing.
"""
from __future__ import annotations

from .profile_paths import local_state_dir, profile_root

import argparse
import json
import os
import re
import time
import unicodedata
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, NamedTuple, Sequence
from urllib.parse import urlparse

from .forecast_resolver import (
    EARNINGS_RELEASE_ITEM,
    FETCH_TIMEOUT_SECONDS,
    SEC_SUBMISSIONS_URL,
    USER_AGENT_ENV,
    ResolverSourceError,
    fetch_sec_document,
    parse_submissions,
)
from .tool_artifacts import MAX_ARTIFACT_BYTES

RECORD_TYPE = "results_calendar"
RECORD_PREFIX = "results-calendar"
AGENT = "runtime-results-calendar"
SCHEMA_VERSION = 1
ENABLE_ENV = "SOVEREIGN_RESULTS_CALENDAR"
STATE_ENV = "SOVEREIGN_RESULTS_CALENDAR_STATE"
DEFAULT_STATE_DIR = Path.home() / ".local/state/sovereign-results-calendar"
CACHE_FILE = "cache.json"
CACHE_VERSION = 1
# The names followed are the profile's own watch list, so the file lives in
# the profile, not in shared code. Without it no calendar is read.
SOURCES_NAME = "results_calendar_sources.json"
SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
PAGE_USER_AGENT = (
    "SovereignResearch results-calendar (reads public investor-relations "
    "calendars)")

SEC_8K = "sec_8k"
SEC_10Q = "sec_10q"
SEC_10K = "sec_10k"
IR_CALENDAR = "ir_calendar"
HOST_REPORTED = "host_reported"
IDEA_TRIGGER = "idea_trigger"
UNKNOWN = "unknown"
PERIODIC_SOURCES = {"10-Q": SEC_10Q, "10-K": SEC_10K}
# Every periodic report word, the SEC forecast resolver's 20-F and 40-F too.
PERIODIC_WORDS = frozenset({SEC_10Q, SEC_10K, "sec_20f", "sec_40f"})
# Tie-break and next-date preference, best first.
SOURCE_RANK = (SEC_8K, SEC_10Q, SEC_10K, IR_CALENDAR, HOST_REPORTED,
               IDEA_TRIGGER)

TICKERS_MAX_AGE = timedelta(days=7)
SEC_MAX_AGE = timedelta(hours=3)
IR_MAX_AGE = timedelta(hours=24)
RETRY_AFTER_FAILURE = timedelta(minutes=30)
# philosophy-mechanic: pairs a periodic filing with the release of its own
# quarter when EDGAR gives no period of report; a calendar window over
# filing dates (a quarter is about 90 days), not a judgment about results.
SAME_PERIOD_DAYS = 45
MAX_SEC_FETCHES = 25
MAX_IR_FETCHES = 3
SEC_MIN_INTERVAL_SECONDS = 0.15
# A results label further from its date than one page element of this
# size is not paired with it.
MAX_EVENT_CHARS = 300
DATE_ONLY_HOUR_UTC = 21
_DISABLED = frozenset({"0", "false", "off", "no", "disabled"})
_ENABLED = frozenset({"1", "true", "on", "yes", "enabled"})

Fetch = Callable[[str], bytes]


class ResultsDate(NamedTuple):
    """One results date as runtime/theses.py reads it."""

    at: datetime
    source: str
    exact: bool = False
    # A periodic filing's period of report (YYYY-MM-DD); "" when unknown.
    period: str = ""


# ------------------------------------------------------------------ helpers

def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _text(value: Any) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _aware(value: Any) -> datetime | None:
    from .timestamps import parse_iso_timestamp

    parsed = parse_iso_timestamp(value) if isinstance(value, str) else None
    if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat(
    ).replace("+00:00", "Z")


def _day(value: Any) -> date | None:
    text = _text(value)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        try:
            return date.fromisoformat(text)
        except ValueError:
            return None
    return None


def after_close(day: date) -> datetime:
    """When a date without a time counts from: after the US close."""
    return datetime(day.year, day.month, day.day, DATE_ONLY_HOUR_UTC,
                    tzinfo=timezone.utc)


def _symbol(value: Any) -> str | None:
    from .theses import symbol

    return symbol(value)


def _slug(name: str) -> str:
    from .theses import slug

    return slug(name)


def rank(source: str) -> int:
    return (SOURCE_RANK.index(source) if source in SOURCE_RANK
            else len(SOURCE_RANK))


def word(row: ResultsDate | None) -> str:
    """``"YYYY-MM-DD source"``, or ``unknown``."""
    if row is None:
        return UNKNOWN
    return f"{row.at.date().isoformat()} {row.source}"


# ---------------------------------------------------------------- sources

def sources_path() -> Path:
    return profile_root() / SOURCES_NAME


def load_sources(path: Path | str | None = None) -> dict[str, dict[str, Any]]:
    """``{SYM: {"sec": bool, "ir_calendar_url": str | None,
    "ir_domains": [..], "confirmed_events": [..]}}`` from the public
    sources file; confirmed events require an official HTTPS reference."""
    try:
        raw = json.loads(Path(path if path is not None else sources_path())
                         .read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    names: dict[str, dict[str, Any]] = {}
    for key, value in _map(_map(raw).get("names")).items():
        name = _symbol(key)
        value = _map(value)
        if name is None:
            continue
        url = _text(value.get("ir_calendar_url")) or None
        names[name] = {
            "sec": value.get("sec") is not False,
            "ir_calendar_url": url if url and url.startswith(
                "https://") else None,
            "ir_domains": sorted({
                _text(domain).lower().lstrip(".")
                for domain in _list(value.get("ir_domains"))
                if _text(domain)}),
        }
        confirmed = []
        for raw_event in _list(value.get("confirmed_events")):
            event = _map(raw_event)
            day = _day(event.get("date"))
            ref = _text(event.get("ref"))
            parsed = urlparse(ref)
            if (day is None or parsed.scheme != "https"
                    or not any(_host_matches(
                        (parsed.hostname or "").lower(), domain)
                        for domain in names[name]["ir_domains"])):
                continue
            row = {"source": IR_CALENDAR, "date": day.isoformat(), "ref": ref}
            at = _aware(event.get("at"))
            if "at" in event and (at is None or at.date() != day):
                continue
            if at is not None:
                row["at"] = _iso(at)
            confirmed.append(row)
        names[name]["confirmed_events"] = confirmed
    return names


def sec_ticker(name: str) -> str:
    """``QJZ B`` and ``QJZ.B`` are ``QJZ-B`` on the SEC ticker list."""
    return re.sub(r"[ .]", "-", name.upper())


def parse_tickers(body: bytes) -> dict[str, int]:
    """SEC ``company_tickers.json``: ticker -> CIK."""
    try:
        parsed = json.loads(body)
    except (UnicodeDecodeError, ValueError):
        raise ResolverSourceError("tickers_not_json") from None
    found: dict[str, int] = {}
    for row in _map(parsed).values():
        row = _map(row)
        ticker = _text(row.get("ticker")).upper()
        cik = row.get("cik_str")
        if ticker and isinstance(cik, int) and not isinstance(cik, bool):
            found.setdefault(ticker, cik)
    if not found:
        raise ResolverSourceError("tickers_shape")
    return found


# -------------------------------------------------------------------- SEC

def _sec_entry(row: Mapping[str, Any], source: str) -> dict[str, Any] | None:
    accepted = _aware(row.get("acceptanceDateTime"))
    filed = _day(row.get("filingDate"))
    if accepted is None and filed is None:
        return None
    entry: dict[str, Any] = {
        "source": source,
        "date": (accepted.date() if accepted else filed).isoformat(),
    }
    if accepted is not None:
        entry["at"] = _iso(accepted)
    accession = _text(row.get("accessionNumber"))
    if accession:
        entry["ref"] = accession
    return entry


def _entry_order(entry: Mapping[str, Any]) -> tuple[str, str]:
    return (_text(entry.get("at")) or f"{entry.get('date')}T99",
            _text(entry.get("ref")))


def _report_dates(body: bytes, count: int) -> list[str]:
    """``filings.recent.reportDate`` (the period of report: a 10-Q or
    10-K's period end), "" where it is missing or not a date."""
    try:
        column = json.loads(body)["filings"]["recent"]["reportDate"]
    except (KeyError, TypeError, ValueError):
        column = None
    if not isinstance(column, list) or len(column) != count:
        return [""] * count
    return [day.isoformat() if (day := _day(value)) else ""
            for value in column]


def sec_results(body: bytes, cik: int) -> list[dict[str, Any]]:
    """From one SEC submissions document: the newest 8-K with item 2.02
    and the newest original 10-Q or 10-K (amendments never count), the
    latter with its period of report when EDGAR gives one."""
    rows, _content = parse_submissions(body, {"cik": cik})
    newest: dict[str, dict[str, Any]] = {}
    for row, period in zip(rows, _report_dates(body, len(rows))):
        form = _text(row.get("form")).upper()
        items = {item.strip() for item in _text(row.get("items")).split(",")}
        if form == "8-K" and EARNINGS_RELEASE_ITEM in items:
            key, source = SEC_8K, SEC_8K
        elif form in PERIODIC_SOURCES:
            key, source = "periodic", PERIODIC_SOURCES[form]
        else:
            continue
        entry = _sec_entry(row, source)
        if entry is not None and key == "periodic" and period:
            entry["period"] = period
        if entry is not None and (
                key not in newest
                or _entry_order(entry) > _entry_order(newest[key])):
            newest[key] = entry
    return [newest[key] for key in (SEC_8K, "periodic") if key in newest]


# ------------------------------------------------------------ date finding

def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(char for char in decomposed
                   if not unicodedata.combining(char)).lower()


_MONTHS = {
    name: index
    for index, names in enumerate((
        ("jan", "january", "januar", "janvier", "jaenner", "janner"),
        ("feb", "february", "februar", "fevrier"),
        ("mar", "march", "marz", "maerz", "mrz", "mars"),
        ("apr", "april", "avril"),
        ("may", "mai"),
        ("jun", "june", "juni", "juin"),
        ("jul", "july", "juli", "juillet"),
        ("aug", "august", "aout"),
        ("sep", "sept", "september", "septembre"),
        ("oct", "october", "okt", "oktober", "octobre"),
        ("nov", "november", "novembre"),
        ("dec", "december", "dez", "dezember", "decembre"),
    ), start=1)
    for name in names
}
_WORD = r"[^\W\d_]{3,10}"
_DATE_PATTERNS = (
    ("ymd", re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")),
    ("dmy_dots", re.compile(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4})\b")),
    ("d_month_y", re.compile(
        rf"\b(\d{{1,2}})(?:st|nd|rd|th|er)?\.?\s+({_WORD})\.?,?\s+(\d{{4}})\b")),
    ("month_d_y", re.compile(
        rf"\b({_WORD})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b")),
)


def find_dates(text: str) -> list[tuple[int, int, date]]:
    """Every full date (with a year) in ``text`` as (start, end, date), in
    order. Numeric dates are read only as ISO or day.month.year; a slash
    date says nothing about its order and is skipped."""
    found: list[tuple[int, int, date]] = []
    taken: list[tuple[int, int]] = []
    for kind, pattern in _DATE_PATTERNS:
        for match in pattern.finditer(text):
            start, end = match.span()
            if any(start < right and left < end for left, right in taken):
                continue
            groups = match.groups()
            if kind == "ymd":
                year, month, day_ = (int(part) for part in groups)
            elif kind == "dmy_dots":
                day_, month, year = (int(part) for part in groups)
            elif kind == "d_month_y":
                day_, year = int(groups[0]), int(groups[2])
                month = _MONTHS.get(_fold(groups[1]))
            else:
                day_, year = int(groups[1]), int(groups[2])
                month = _MONTHS.get(_fold(groups[0]))
            if month is None:
                continue
            try:
                value = date(year, month, day_)
            except ValueError:
                continue
            taken.append((start, end))
            found.append((start, end, value))
    return sorted(found)


_RESULTS_LABEL = re.compile(
    r"\b(?:results|earnings"
    r"|quarterly\s+(?:statement|report|results|communication|update|"
    r"financial\s+report)"
    r"|interim\s+(?:report|statement|results|financial\s+report|"
    r"management\s+statement)"
    r"|half[- ]?year(?:ly)?\s+(?:report|results|financial\s+report|"
    r"statement)"
    r"|(?:annual|full[- ]year)\s+(?:report|results|financial\s+"
    r"(?:report|statements))"
    r"|(?:q[1-4]|h[12]|9m|fy|[1-4]q)\s*(?:\d{4}\s*)?(?:release|results|"
    r"report|statement|earnings|figures)"
    r"|quartalsmitteilung|quartalsbericht|zwischenmitteilung|"
    r"zwischenbericht|halbjahresfinanzbericht|halbjahresbericht|"
    r"geschaftsbericht|jahresabschluss|jahresergebnis|finanzbericht|"
    r"bilanzpressekonferenz|resultats|resultados|"
    r"chiffre\s+d.affaires|rapport\s+(?:annuel|semestriel|financier))\b")
_NOT_RESULTS = re.compile(
    r"\b(?:roadshows?|general\s+meeting|agm|hauptversammlung|"
    r"assemblee\s+generale|dividends?|ex-dividend|capital\s+markets?\s+day|"
    r"investor\s+day|webinar|teach-in|record\s+date|deadline|"
    r"quiet\s+period|silent\s+period)\b")


def results_label(text: str) -> bool:
    """A results label and no non-results word."""
    folded = _fold(text)
    return (_RESULTS_LABEL.search(folded) is not None
            and _NOT_RESULTS.search(folded) is None)


# ----------------------------------------------------------- IR calendars

_VOID = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
    "meta", "param", "source", "track", "wbr",
})
_SKIP = frozenset({"script", "style", "noscript", "template", "svg"})


@dataclass
class _Node:
    tag: str
    parent: "_Node | None"
    children: list[Any] = field(default_factory=list)
    _text: str | None = None

    def text(self) -> str:
        if self._text is None:
            self._text = " ".join(
                child if isinstance(child, str) else child.text()
                for child in self.children).strip()
        return self._text


class _Tree(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("#root", None)
        self.stack = [self.root]
        self.skipping: list[str] = []

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if self.skipping:
            if tag == self.skipping[-1]:
                self.skipping.append(tag)
            return
        if tag in _SKIP:
            self.skipping.append(tag)
            return
        node = _Node(tag, self.stack[-1])
        self.stack[-1].children.append(node)
        if tag not in _VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag: str, attrs: Any) -> None:
        if not self.skipping and tag not in _SKIP:
            self.stack[-1].children.append(_Node(tag, self.stack[-1]))

    def handle_endtag(self, tag: str) -> None:
        if self.skipping:
            if tag == self.skipping[-1]:
                self.skipping.pop()
            return
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data: str) -> None:
        if self.skipping:
            return
        text = " ".join(data.split())
        if text:
            self.stack[-1].children.append(text)


def _nodes(root: _Node) -> Iterable[_Node]:
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(child for child in node.children
                     if isinstance(child, _Node))


def calendar_events(body: bytes | str) -> list[tuple[date, str]]:
    """``(date, label)`` per results event on an HTML calendar page.

    An event is a largest page element that holds exactly one date (in
    any number of child elements, ``29`` and ``Oct 2026`` included) in at
    most ``MAX_EVENT_CHARS`` characters: its parent holds another date or
    more text. It is a results date when its whole text has a results
    label and no non-results word (``results_label``); a category word
    next to a "Start of Quiet Period" title is not one."""
    html = body.decode("utf-8", errors="replace") if isinstance(
        body, bytes) else body
    tree = _Tree()
    tree.feed(html)
    tree.close()
    single: dict[int, date | None] = {}

    def one_date(node: _Node | None) -> date | None:
        if node is None:
            return None
        if id(node) not in single:
            text = node.text()
            dates = ({value for _start, _end, value in find_dates(text)}
                     if len(text) <= MAX_EVENT_CHARS else set())
            single[id(node)] = next(iter(dates)) if len(dates) == 1 else None
        return single[id(node)]

    found: dict[date, str] = {}
    for node in _nodes(tree.root):
        when = one_date(node)
        if when is None or one_date(node.parent) is not None:
            continue
        if results_label(node.text()):
            found.setdefault(when, node.text()[:120])
    return sorted(found.items())


def page_dates(
    events: Sequence[tuple[date, str]], now: datetime, url: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(reported, scheduled): the newest results date that has come and
    the earliest still to come, as ``ir_calendar`` entries."""
    past = [day for day, _label in events if after_close(day) <= now]
    future = [day for day, _label in events if after_close(day) > now]
    reported = ([{"source": IR_CALENDAR, "date": max(past).isoformat(),
                  "ref": url}] if past else [])
    scheduled = ([{"source": IR_CALENDAR, "date": min(future).isoformat(),
                   "ref": url}] if future else [])
    return reported, scheduled


def fetch_page(url: str, *, timeout: float = FETCH_TIMEOUT_SECONDS) -> bytes:
    """GET one public calendar page; every failure is a ResolverSourceError
    (retried later, never fatal)."""
    request = urllib.request.Request(url, headers={
        "User-Agent": PAGE_USER_AGENT,
        "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.1",
    })
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read(MAX_ARTIFACT_BYTES + 1)
    except urllib.error.HTTPError as error:
        raise ResolverSourceError(f"http_{error.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise ResolverSourceError(
            f"network_{type(error).__name__}") from None
    if len(body) > MAX_ARTIFACT_BYTES:
        raise ResolverSourceError("response_too_large")
    return body


def default_fetch(url: str) -> bytes:
    host = urlparse(url).hostname or ""
    if host == "sec.gov" or host.endswith(".sec.gov"):
        return fetch_sec_document(url)
    return fetch_page(url)


# ------------------------------------------------------------ host reports

_CALENDAR_PATH = re.compile(
    r"calendar|kalender|event|termin|agenda|earnings", re.IGNORECASE)
_SENTENCE_END = re.compile(r"(?<=[.;!?])\s+(?=[A-Z])")


def _host_matches(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def _tool_urls(call: Mapping[str, Any]) -> list[str]:
    urls = [_text(_map(_map(call.get("call")).get("arguments")).get("url"))]
    provenance = _map(call.get("provenance"))
    urls += [_text(_map(ref).get("value"))
             for ref in _list(provenance.get("source_refs"))
             if _map(ref).get("kind") == "url"]
    urls += [_text(_map(row).get("url"))
             for row in _list(provenance.get("web_sources"))]
    return list(dict.fromkeys(url for url in urls if url.startswith(
        ("https://", "http://"))))


def sentence_dates(text: str) -> list[date]:
    """Dates of sentences that name results and exactly one full date."""
    found = []
    for sentence in _SENTENCE_END.split(text):
        dates = find_dates(sentence)
        if len(dates) == 1 and results_label(sentence):
            found.append(dates[0][2])
    return found


def host_reports(
    accepted_inputs: Iterable[Any],
    sources: Mapping[str, Mapping[str, Any]],
) -> dict[str, list[tuple[date, datetime, str]]]:
    """Per symbol, ``(results date, observed_at, url)`` from accepted
    research tool calls on the company's own calendar, event or earnings
    pages (module docstring)."""
    domains = [(domain, name) for name, row in sources.items()
               for domain in row.get("ir_domains", ())]
    found: dict[str, set[tuple[date, datetime, str]]] = {}
    for data in accepted_inputs:
        data = _map(data)
        fallback = _aware(data.get("as_of"))
        for row in _list(data.get("research")):
            for call in _list(_map(row).get("tool_calls")):
                call = _map(call)
                text = call.get("result")
                if not isinstance(text, str):
                    continue
                observed = _aware(_map(call.get("provenance")).get(
                    "observed_at")) or fallback
                if observed is None:
                    continue
                names: dict[str, str] = {}
                for url in _tool_urls(call):
                    parsed = urlparse(url)
                    host = (parsed.hostname or "").lower()
                    if not _CALENDAR_PATH.search(parsed.path):
                        continue
                    for domain, name in domains:
                        if _host_matches(host, domain):
                            names.setdefault(name, url)
                if len(names) != 1:
                    continue
                (name, url), = names.items()
                for when in sentence_dates(text):
                    found.setdefault(name, set()).add((when, observed, url))
    return {name: sorted(rows) for name, rows in found.items()}


def host_dates(
    rows: Sequence[tuple[date, datetime, str]], now: datetime,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(reported, scheduled) ``host_reported`` entries: the newest date that
    has come, and of the newest observation naming dates still to come,
    its earliest."""
    past = [(day, url) for day, _observed, url in rows
            if after_close(day) <= now]
    future = [(observed, day, url) for day, observed, url in rows
              if after_close(day) > now]
    reported = []
    if past:
        day, url = max(past)
        reported = [{"source": HOST_REPORTED, "date": day.isoformat(),
                     "ref": url}]
    scheduled = []
    if future:
        newest = max(observed for observed, _day_, _url in future)
        day, url = min((day, url) for observed, day, url in future
                       if observed == newest)
        scheduled = [{"source": HOST_REPORTED, "date": day.isoformat(),
                      "ref": url}]
    return reported, scheduled


# ----------------------------------------------------------- journal view

def _records(records: Iterable[Any]) -> list[Mapping[str, Any]]:
    return [record for record in records
            if isinstance(record, Mapping)
            and record.get("record_type") == RECORD_TYPE]


def latest_observations(records: Iterable[Any]) -> dict[str, Mapping[str, Any]]:
    """The newest ``results_calendar`` payload per symbol."""
    latest: dict[str, Mapping[str, Any]] = {}
    for record in _records(records):
        payload = _map(record.get("payload"))
        name = _text(payload.get("symbol"))
        if name:
            latest[name] = payload
    return latest


def _entry_row(entry: Mapping[str, Any]) -> ResultsDate | None:
    source = _text(entry.get("source"))
    period = _day(entry.get("period"))
    period_text = period.isoformat() if period else ""
    at = _aware(entry.get("at"))
    if at is not None and source:
        return ResultsDate(at, source, True, period_text)
    day = _day(entry.get("date"))
    if day is None or not source:
        return None
    return ResultsDate(after_close(day), source, False, period_text)


def first_releases(rows: Iterable[Any]) -> list[ResultsDate]:
    """The rows that are results events: a results event is the first
    public release of a fiscal period, so a periodic filing (10-Q, 10-K,
    20-F, 40-F) that follows an 8-K item 2.02 of its own period is not
    one. With a period of report, that release was accepted after the
    period ended and at or before the filing; without one, at most
    ``SAME_PERIOD_DAYS`` before it. A periodic filing with no such release
    still counts."""
    rows = [ResultsDate(*row) for row in rows]
    releases = [row.at for row in rows if row.source == SEC_8K]

    def follows_release(row: ResultsDate) -> bool:
        period = _day(row.period)
        return any(
            at <= row.at and (
                at.date() > period if period is not None
                else row.at - at <= timedelta(days=SAME_PERIOD_DAYS))
            for at in releases)

    return [row for row in rows
            if row.source not in PERIODIC_WORDS or not follows_release(row)]


def journal_dates(records: Iterable[Any]) -> tuple[
        dict[str, list[ResultsDate]], dict[str, list[ResultsDate]]]:
    """(events, upcoming) per symbol from the journal.

    Events: every reported entry ever recorded, and every scheduled date
    the newest observation before it still named (a date that was moved
    never counts). Upcoming: the scheduled entries of the newest
    observation."""
    by_name: dict[str, list[tuple[datetime | None, int, Mapping[str, Any]]]]
    by_name = {}
    for index, record in enumerate(_records(records)):
        payload = _map(record.get("payload"))
        name = _text(payload.get("symbol"))
        if name:
            by_name.setdefault(name, []).append(
                (_aware(payload.get("observed_at")), index, payload))
    events: dict[str, list[ResultsDate]] = {}
    upcoming: dict[str, list[ResultsDate]] = {}
    for name, rows in by_name.items():
        rows.sort(key=lambda row: (
            row[0] or datetime.min.replace(tzinfo=timezone.utc), row[1]))
        found: set[ResultsDate] = set()
        for _observed, _index, payload in rows:
            for entry in _list(payload.get("reported")):
                row = _entry_row(_map(entry))
                if row is not None:
                    found.add(row)
            for entry in _list(payload.get("scheduled")):
                row = _entry_row(_map(entry))
                if row is None:
                    continue
                before = [
                    other for observed, _i, other in rows
                    if observed is not None and observed < row.at]
                if before and any(
                        _day(_map(item).get("date")) == row.at.date()
                        for item in _list(before[-1].get("scheduled"))):
                    found.add(row)
        events[name] = sorted(found)
        latest = rows[-1][2]
        upcoming[name] = sorted(
            row for row in (_entry_row(_map(entry))
                            for entry in _list(latest.get("scheduled")))
            if row is not None)
    return events, upcoming


# ------------------------------------------------------------- the pass

def pass_enabled(
    executor_origin: str | None, *, canonical_journal: bool,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Off under replay and tests (env ``0``); on with env ``1``; else only
    for the local primary executor writing its canonical journal."""
    value = _text((environ if environ is not None else os.environ).get(
        ENABLE_ENV)).casefold()
    if value in _DISABLED:
        return False
    if value in _ENABLED:
        return True
    return executor_origin == "local_primary" and canonical_journal


def state_dir(environ: Mapping[str, str] | None = None) -> Path:
    configured = _text((environ if environ is not None else os.environ).get(
        STATE_ENV))
    return Path(configured) if configured else local_state_dir(DEFAULT_STATE_DIR)


def load_cache(directory: Path | None) -> dict[str, Any]:
    if directory is None:
        return {"version": CACHE_VERSION, "names": {}}
    try:
        cache = json.loads((directory / CACHE_FILE).read_text("utf-8"))
    except (OSError, ValueError):
        cache = {}
    if not isinstance(cache, dict) or cache.get("version") != CACHE_VERSION:
        cache = {"version": CACHE_VERSION}
    if not isinstance(cache.get("names"), dict):
        cache["names"] = {}
    return cache


def save_cache(directory: Path | None, cache: Mapping[str, Any]) -> None:
    """Atomic; a cache that cannot be written only costs a refetch."""
    if directory is None:
        return
    try:
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = directory / CACHE_FILE
        partial = path.with_name(path.name + ".partial")
        partial.write_text(json.dumps(cache, sort_keys=True), "utf-8")
        os.replace(partial, path)
    except OSError:
        pass


def held_names(
    records: Sequence[Any], accepted_inputs: Iterable[Any], now: datetime,
) -> list[str]:
    """Names already public: positions in accepted runs of the last
    HELD_LOOKBACK, the book hints and events of the journal (NEXT_RUN
    premium_hints, risk_flags and book_events) and the names with a
    thesis version."""
    from .book_events import book_feed_summary, canonical_underlying
    from .idea_funnel import HELD_LOOKBACK, cycle_start
    from .theses import current_versions

    names: set[str] = set(current_versions(records))
    for data in accepted_inputs:
        data = _map(data)
        start = cycle_start(data.get("cycle_id"))
        if start is None or not now - HELD_LOOKBACK <= start <= now:
            continue
        for row in _list(_map(data.get("snapshot")).get("positions")):
            name = canonical_underlying(_map(row).get("symbol"))
            if name:
                names.add(name)
    try:
        summary = book_feed_summary(records)
    except Exception:  # noqa: BLE001 - hints only widen the list
        summary = {}
    for key in ("premium_hints", "risk_flags", "book_events"):
        for row in _list(summary.get(key)):
            name = canonical_underlying(_map(row).get("underlying"))
            if name:
                names.add(name)
    return sorted(names)


def _due(entry: Mapping[str, Any], max_age: timedelta, now: datetime) -> bool:
    failed = _aware(entry.get("failed_at"))
    if failed is not None and now - failed < RETRY_AFTER_FAILURE:
        return False
    checked = _aware(entry.get("checked_at"))
    return checked is None or now - checked >= max_age


class _Fetcher:
    """Budgeted fetches; SEC requests are paced."""

    def __init__(self, fetch: Fetch, sleep: Callable[[float], None]):
        self.fetch = fetch
        self.sleep = sleep
        self.sec = 0
        self.pages = 0
        self._last_sec: float | None = None

    def sec_get(self, url: str) -> bytes:
        if self._last_sec is not None:
            wait = SEC_MIN_INTERVAL_SECONDS - (
                time.monotonic() - self._last_sec)
            if wait > 0:
                self.sleep(wait)
        self.sec += 1
        try:
            return self.fetch(url)
        finally:
            self._last_sec = time.monotonic()

    def page_get(self, url: str) -> bytes:
        self.pages += 1
        return self.fetch(url)


def _reason(error: Exception) -> str:
    """A source error's own word (http_503, network_URLError, ...), else
    the exception type."""
    if isinstance(error, ResolverSourceError) and str(error):
        return str(error)
    return type(error).__name__


def _failure(entry: dict[str, Any], reason: str, now: datetime) -> None:
    entry["failed_at"] = _iso(now)
    entry["reason"] = reason


def _success(entry: dict[str, Any], now: datetime, **data: Any) -> None:
    entry.update(data)
    entry["checked_at"] = _iso(now)
    entry.pop("failed_at", None)
    entry.pop("reason", None)


def _refresh_tickers(cache: dict[str, Any], session: _Fetcher,
                     now: datetime, report: dict[str, Any]) -> dict[str, int]:
    tickers = cache.setdefault("tickers", {})
    if _due(tickers, TICKERS_MAX_AGE, now) and (
            session.sec < MAX_SEC_FETCHES):
        try:
            mapping = parse_tickers(session.sec_get(SEC_TICKERS_URL))
        except Exception as error:  # noqa: BLE001 - names stay unknown
            _failure(tickers, _reason(error), now)
            report["failures"].append({"symbol": None,
                                       "reason": _reason(error)})
        else:
            _success(tickers, now, map=mapping)
    mapping = tickers.get("map")
    return {key: value for key, value in mapping.items()
            if isinstance(value, int)} if isinstance(mapping, dict) else {}


def _fetch_order(names: Sequence[str], entries: Mapping[str, Any],
                 kind: str, priority: set[str]) -> list[str]:
    """Names with a thesis version first, then the least recently read."""
    def key(name: str) -> tuple[int, str, str]:
        checked = _text(_map(_map(entries.get(name)).get(kind)).get(
            "checked_at"))
        return (0 if name in priority else 1, checked, name)
    return sorted(names, key=key)


def _newest_per_source(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    newest: dict[str, dict[str, Any]] = {}
    for row in rows:
        source = _text(row.get("source"))
        if source and (source not in newest or _entry_order(row)
                       > _entry_order(newest[source])):
            newest[source] = dict(row)
    return list(newest.values())


def _source_order(row: Mapping[str, Any]) -> tuple[int, str]:
    return (rank(_text(row.get("source"))), _text(row.get("date")))


def observation(
    entry: Mapping[str, Any] | None,
    host: Sequence[tuple[date, datetime, str]], now: datetime,
) -> dict[str, list[dict[str, Any]]]:
    """What the Mac sees for one name now: the newest results date per
    source, and the next scheduled date per source. A cached scheduled date
    that has come since its page was read is a results date of that
    source."""
    reported: list[Mapping[str, Any]] = []
    scheduled: list[dict[str, Any]] = []
    for part in ("sec", "page"):
        cached = _map(_map(entry).get(part))
        reported += [_map(row) for row in _list(cached.get("reported"))]
        for row in map(_map, _list(cached.get("scheduled"))):
            day = _day(row.get("date"))
            if day is None:
                continue
            if (_aware(row.get("at")) or after_close(day)) > now:
                scheduled.append(dict(row))
            else:
                reported.append(row)
    host_reported, host_scheduled = host_dates(host, now)
    return {
        "reported": sorted(_newest_per_source([*reported, *host_reported]),
                           key=_source_order),
        "scheduled": sorted([*scheduled, *host_scheduled],
                            key=_source_order),
    }


def _read_sec(name: str, entry: dict[str, Any], tickers: Mapping[str, int],
              session: _Fetcher, now: datetime,
              report: dict[str, Any]) -> None:
    cik = tickers.get(sec_ticker(name))
    if cik is None:
        return
    cached = entry.setdefault("sec", {})
    if cached.get("cik") != cik:
        cached.clear()
    if not _due(cached, SEC_MAX_AGE, now) or session.sec >= MAX_SEC_FETCHES:
        return
    url = SEC_SUBMISSIONS_URL.format(cik=f"{cik:010d}")
    try:
        reported = sec_results(session.sec_get(url), cik)
    except Exception as error:  # noqa: BLE001 - one name never sinks a pass
        _failure(cached, _reason(error), now)
        report["failures"].append({"symbol": name, "reason": _reason(error)})
        return
    _success(cached, now, cik=cik, reported=reported)


def _read_page(name: str, entry: dict[str, Any], url: str,
               session: _Fetcher, now: datetime,
               report: dict[str, Any]) -> None:
    cached = entry.setdefault("page", {})
    if cached.get("url") != url:
        cached.clear()
    if not _due(cached, IR_MAX_AGE, now) or session.pages >= MAX_IR_FETCHES:
        return
    try:
        events = calendar_events(session.page_get(url))
    except Exception as error:  # noqa: BLE001 - one name never sinks a pass
        _failure(cached, _reason(error), now)
        report["failures"].append({"symbol": name, "reason": _reason(error)})
        return
    if not events:
        _failure(cached, "no_results_dates", now)
        report["failures"].append({"symbol": name,
                                   "reason": "no_results_dates"})
        return
    reported, scheduled = page_dates(events, now, url)
    _success(cached, now, url=url, reported=reported, scheduled=scheduled)


def run_results_calendar(
    journal: Any,
    *,
    accepted_inputs: Sequence[Any] = (),
    now: datetime | None = None,
    fetch: Fetch | None = None,
    sleep: Callable[[float], None] = time.sleep,
    cache_dir: Path | None = None,
    sources: Mapping[str, Mapping[str, Any]] | None = None,
    option_symbols: Sequence[str] = (),
    write: bool = True,
) -> dict[str, Any]:
    """One pass: read what is due within the budget, then journal each name
    whose observation changed. ``write=False`` journals nothing and leaves
    the cache file alone."""
    from .theses import current_versions

    pass_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    sources = load_sources() if sources is None else sources
    records = journal.read()
    names = sorted(set(held_names(records, accepted_inputs, pass_now))
                   | {name for value in option_symbols
                      if (name := _symbol(value))})
    priority = set(current_versions(records))
    cache = load_cache(cache_dir)
    entries: dict[str, Any] = cache["names"]
    session = _Fetcher(fetch or default_fetch, sleep)
    report: dict[str, Any] = {
        "dry_run": not write, "names": len(names), "sec_fetches": 0,
        "page_fetches": 0, "failures": [], "written": [], "unknown": [],
        "observed": {},
    }
    sec_names = [name for name in names
                 if _map(sources.get(name)).get("sec", True)]
    tickers = (_refresh_tickers(cache, session, pass_now, report)
               if sec_names else {})
    for name in _fetch_order(sec_names, entries, "sec", priority):
        _read_sec(name, entries.setdefault(name, {}), tickers, session,
                  pass_now, report)
    page_names = [name for name in names
                  if _map(sources.get(name)).get("ir_calendar_url")]
    for name in _fetch_order(page_names, entries, "page", priority):
        _read_page(name, entries.setdefault(name, {}),
                   sources[name]["ir_calendar_url"], session, pass_now,
                   report)
    host = host_reports(accepted_inputs, sources)
    latest = latest_observations(records)
    for name in names:
        entry = dict(_map(entries.get(name)))
        page = dict(_map(entry.get("page")))
        page["scheduled"] = [
            *[row for row in _list(page.get("scheduled"))
              if not any(_map(row).get("date") == _map(event).get("date")
                         for event in _list(_map(sources.get(name)).get(
                             "confirmed_events")))],
            *_list(_map(sources.get(name)).get("confirmed_events")),
        ]
        entry["page"] = page
        seen = observation(entry, host.get(name, ()), pass_now)
        if not seen["reported"] and not seen["scheduled"]:
            if name not in latest:
                report["unknown"].append(name)
            continue
        previous = _map(latest.get(name))
        if (_list(previous.get("reported")) == seen["reported"]
                and _list(previous.get("scheduled")) == seen["scheduled"]):
            continue
        record_id = (f"{RECORD_PREFIX}:{_slug(name)}:"
                     f"{pass_now.strftime('%Y%m%dT%H%M%SZ')}")
        if write:
            journal.append_idempotent(
                record_id=record_id, record_type=RECORD_TYPE, agent=AGENT,
                payload={"schema_version": SCHEMA_VERSION, "symbol": name,
                         "observed_at": _iso(pass_now), **seen})
        report["written"].append(record_id)
        report["observed"][name] = seen
    report["sec_fetches"] = session.sec
    report["page_fetches"] = session.pages
    if write:
        save_cache(cache_dir, cache)
    return report


def run_executor_pass(
    journal: Any,
    *,
    executor_origin: str | None,
    canonical_journal: bool,
    accepted_inputs: Sequence[Any] = (),
    environ: Mapping[str, str] | None = None,
    fetch: Fetch | None = None,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """The executor's entry point: gated, bounded, never fatal."""
    env = environ if environ is not None else os.environ
    if not pass_enabled(executor_origin, canonical_journal=canonical_journal,
                        environ=env):
        return None
    try:
        from .book_events import book_feed_summary
        from .call_coverage import private_state_dir
        from .roll_verdicts import load_short_options, short_option_symbols

        statement = book_feed_summary(journal.read())["book_feed"].get(
            "statement_date")
        option_symbols = short_option_symbols(load_short_options(
            private_state_dir(
                executor_origin, canonical_journal=canonical_journal),
            statement))
        sources = None
        if fetch is None and not _text(env.get(USER_AGENT_ENV)):
            print(f"results_calendar: {USER_AGENT_ENV} missing; SEC disabled "
                  "(public IR and confirmed announcements still available)")
            sources = {name: {**row, "sec": False}
                       for name, row in load_sources().items()}
        report = run_results_calendar(
            journal, accepted_inputs=accepted_inputs, now=now, fetch=fetch,
            cache_dir=state_dir(env), sources=sources,
            option_symbols=option_symbols)
    except Exception as error:  # noqa: BLE001 - a calendar never sinks a pass
        print("results_calendar: pass failed, nothing written "
              f"({type(error).__name__}: {error})")
        return {"error": f"{type(error).__name__}: {error}"}
    print(f"results_calendar: {report['names']} name(s), "
          f"{report['sec_fetches']}+{report['page_fetches']} fetch(es), "
          f"{len(report['written'])} record(s), "
          f"{len(report['failures'])} source failure(s), "
          f"{len(report['unknown'])} unknown")
    for row in report["failures"][:5]:
        print(f"results_calendar: {row['symbol'] or 'tickers'} "
              f"{row['reason']}; retrying later")
    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Results dates per held name, as the theses read them.")
    parser.add_argument("--journal", default="audit/host-cycle.jsonl")
    parser.add_argument("--input-dir", default="host_input")
    parser.add_argument("--fetch", action="store_true",
                        help="Preview one pass with network; writes nothing.")
    args = parser.parse_args(list(argv) if argv is not None else None)
    from .audit_store import AuditJournal
    from .research_tree import load_all_accepted_inputs
    from .theses import results_view

    path = Path(args.journal)
    journal = AuditJournal(
        path, audit_dir=path.parent if path.parent.name == "audit" else None)
    records = journal.read()
    now = datetime.now(timezone.utc)
    report: dict[str, Any] = {"generated_at": _iso(now),
                              "names": results_view(records, now=now)}
    if args.fetch:
        report["preview"] = run_results_calendar(
            journal, now=now, write=False,
            accepted_inputs=load_all_accepted_inputs(args.input_dir, records),
            cache_dir=state_dir())
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover - module entry point
    raise SystemExit(main())
