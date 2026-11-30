"""New-name slot facts and the 7-day idea funnel for NEXT_RUN (#416).

Brain review item 2 (2026-10-27): since 2026-09-21 first-time discovery was
2.7% of runs, 86% of agenda candidates were four names, and the discovery
worker's leads were mostly never dispositioned. ``runtime/work_order.py``
turns these facts into the ``new_name_slot`` duty and the ``idea_funnel``
block; this module only flattens and counts. Nothing here gates admission.

A run *priced a new name* when it is accepted, one of its subjects (the
work_order ``staged_candidate_summary`` subjects: instruction symbol,
verified create, selected agenda instrument, an opportunity row that worked
the idea) is named by an IBKR quote or option-chain read in the same
research row (arguments, result, or the row's question and finding), the
name is not held (snapshot positions of accepted runs in the last 7 days,
plus the book hints) and no earlier accepted run in the 30 days before had
it as a subject or named it in a research question or its host_work focus
(the 2026-10-08 CME run never made CME a subject). A lead is suggested on
the same test.

A run's facts come from its canonical accepted input and, when present,
the semantic source the host wrote (host_staging/accepted_sources/, the
same cycle id): the canonical input keeps the research agenda only inside
``cognitive_stages`` and loses a new idea's agenda row and opportunity
update whenever admission drops them (round 4 L31: 23 of the last 25
accepted inputs had no subject), while the semantic source keeps what the
host wrote. The journal's cycle_stage records mirror the canonical stages
and its tool_provenance records carry no call arguments, so neither names
the priced symbol on its own.

An IBKR quote or chain read is a tool call whose tool or action names IBKR
or Interactive Brokers in any spelling (``Interactive Brokers (IBKR)``,
``ibkr.get_option_data``, ``mcp__Interactive_Brokers__IBKR___get_price_
snapshot``) and whose tool or action names a quote, chain, snapshot,
market data or option data read, case-insensitive.

A host disposition of a worker lead is a ``worker_research_disposition`` or
``worker_leads_used`` journal record naming its record id, or a line
``lead <record_id> [<SYM>]: used|deferred|rejected <reason>`` in an accepted
run's ``decision.rationale`` or ``host_work`` focus or next step.

A suggestion is *paneled* (brain review item 12) when a published, unexpired
analyst panel record (``ops/analyst_schedule.py`` rule
``analyst_schedule_scan_finalist``, adjudicated) is on its ticker: the
suggestion then carries ``panel_record_id`` and ``panel_ruling`` (the final
leaning). The panel's ``selection.scan_lead_record_id`` names the scan lead
it came from. Panels are read from the research_inbox records themselves,
not FEEDBACK's byte-bounded item list, which shows only the newest leads.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Mapping, Sequence

from .book_events import canonical_underlying
from .timestamps import parse_iso_timestamp

NEW_NAME_LOOKBACK = timedelta(days=30)
HELD_LOOKBACK = timedelta(days=7)
FUNNEL_WINDOW_DAYS = 7
MAX_SUGGESTIONS = 3
DISCOVERY_ROLE = "discovery"
ANALYST_PANEL_ROLE = "analyst_panel"
SCAN_FINALIST_RULE = "analyst_schedule_scan_finalist"
LEAD_DISPOSITIONS = ("used", "deferred", "rejected")

_CYCLE_START = re.compile(r"^cycle-(\d{8}T\d{6})Z-")
# No word boundaries: underscores in MCP names defeat ``\b`` (round 4 L31).
_IBKR_TOOL = re.compile(r"ibkr|interactive[\W_]*brokers", re.IGNORECASE)
_QUOTE_READ = re.compile(
    r"quote|chain|snapshot|market[\W_]*data|option[\W_]*data", re.IGNORECASE)
_LEAD_LINE = re.compile(
    r"\blead[ \t]+(?P<record>[A-Za-z0-9][A-Za-z0-9._:-]{0,159})"
    r"(?:[ \t]+(?P<symbol>[A-Za-z0-9][A-Za-z0-9.\-]{0,11}))?[ \t]*:[ \t]*"
    r"(?P<disposition>used|deferred|rejected)\b",
    re.IGNORECASE,
)
# Discovery leads write "CME Group common equity (CME)",
# "Progressive common equity; normalized instrument: pgr" or a ticker, then
# a dash or colon, then the name ("CME <em dash> CME Group", the 2026-10-21
# records); a theme such as "five-year TIPS", "us-tips-vs-nominal-
# treasuries" or "normalized instrument: us-tips" has no ticker and is never
# suggested as one.
_NORMALIZED = re.compile(
    r"normali[sz]ed instrument:\s*([A-Za-z0-9][A-Za-z0-9._\-]*)",
    re.IGNORECASE,
)
# A normalized slug that reads as a ticker: "cme", "exor.as", "qjz-b".
_TICKER_SLUG = re.compile(
    r"[A-Za-z][A-Za-z0-9]{0,5}(?:\.[A-Za-z]{1,3}|-[A-Za-z])?")
_LEADING_TICKER = re.compile(
    r"\s*([A-Z][A-Z0-9]{0,5}(?:[.\-][A-Z0-9]{1,3})?)"
    r"(?:\s*[\u2014\u2013:]|\s+-{1,2}\s)")
_PARENTHESIS = re.compile(r"\(([^()]*)\)")
_TICKER_WORD = re.compile(
    r"(?<![A-Za-z0-9])[A-Z][A-Z0-9]{0,5}(?:[.\-][A-Z0-9]{1,3})?"
    r"(?![A-Za-z0-9])")
_TICKER = re.compile(r"[A-Z][A-Z0-9]{0,5}(?:[.\-][A-Z0-9]{1,3})?")
# Upper-case words a lead puts in parentheses that are not tickers.
_NOT_TICKERS = frozenset({
    "ADR", "ADRS", "AND", "CEO", "EPS", "ESG", "ETF", "ETFS", "ETN", "EU",
    "FCF", "IPO", "LEAP", "LEAPS", "NASDAQ", "NYSE", "OTC", "REIT", "TIPS",
    "UK", "US", "USA", "VS",
})
_STATE_RANK = {"new": 1, "screened": 2, "researching": 3, "actionable": 4}


def _as_list(value: Any) -> list[Any]:
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return list(value)
    return []


def _as_mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def cycle_start(cycle_id: Any) -> datetime | None:
    match = _CYCLE_START.match(str(cycle_id or ""))
    if match is None:
        return None
    return datetime.strptime(match.group(1), "%Y%m%dT%H%M%S").replace(
        tzinfo=timezone.utc)


def _instant(value: Any) -> datetime | None:
    parsed = parse_iso_timestamp(value) if isinstance(value, str) else None
    if parsed is not None and parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _names(text: str, symbol: str) -> bool:
    return re.search(
        rf"(?<![A-Za-z0-9]){re.escape(symbol)}(?![A-Za-z0-9])", text,
    ) is not None


# ---------------------------------------------------------------------------
# Facts: plain rows from accepted inputs, the journal and FEEDBACK
# ---------------------------------------------------------------------------

def lead_symbol(text: Any) -> str | None:
    """The ticker a lead's ``instrument_or_theme`` names, else None."""
    def ticker(word: str) -> str | None:
        if word in _NOT_TICKERS or not _TICKER.fullmatch(word):
            return None
        return canonical_underlying(word)

    value = _text(text)
    match = _NORMALIZED.search(value)
    slug = match.group(1).rstrip(".-") if match is not None else ""
    if _TICKER_SLUG.fullmatch(slug):
        return canonical_underlying(slug)
    match = _LEADING_TICKER.match(value)
    if match is not None and ticker(match.group(1)):
        return ticker(match.group(1))
    for group in _PARENTHESIS.findall(value):
        symbol = ticker(re.split(r"[\s,;]+", group.strip(), maxsplit=1)[0])
        if symbol:
            return symbol
    return ticker(value)


def lead_lines(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    """``lead <record_id> [<SYM>]: <disposition>`` lines of one input."""
    host_work = _as_mapping(data.get("host_work"))
    rows = []
    for value in (
        _as_mapping(data.get("decision")).get("rationale"),
        host_work.get("focus"), host_work.get("next_step"),
    ):
        text = value if isinstance(value, str) else ""
        for match in _LEAD_LINE.finditer(text):
            rows.append({
                "record_id": match.group("record"),
                "symbol": canonical_underlying(match.group("symbol")),
                "disposition": match.group("disposition").lower(),
            })
    return rows


def is_ibkr_quote_read(call: Mapping[str, Any]) -> bool:
    """An IBKR quote, chain, snapshot or market-data read, whatever the
    host platform calls the tool (module docstring). The action sits in
    ``call.action`` (canonical input), ``action`` (semantic source), a
    ``call`` string (older inputs) or the tool name itself."""
    inner = call.get("call")
    names = " ".join(filter(None, [
        _text(call.get("tool")), _text(call.get("action")), _text(inner),
        _text(_as_mapping(inner).get("action")),
        _text(_as_mapping(call.get("result")).get("call")),
    ]))
    return (_IBKR_TOOL.search(names) is not None
            and _QUOTE_READ.search(names) is not None)


def _research_rows(sources: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [
        _as_mapping(row) for data in sources
        for row in _as_list(_as_mapping(data).get("research"))
        if isinstance(row, Mapping)]


def _quote_contexts(
    data: Mapping[str, Any], sources: Sequence[Mapping[str, Any]] = (),
) -> list[str]:
    """Per research row with an IBKR quote or chain read: its question,
    finding and the reads' arguments and results, as one string."""
    contexts = []
    for row in _research_rows([data, *sources]):
        reads = [
            # Not the tool name: "IBKR" is also a ticker.
            json.dumps({key: value for key, value in call.items()
                        if key != "tool"}, ensure_ascii=False, default=str)
            for call in map(_as_mapping, _as_list(row.get("tool_calls")))
            if is_ibkr_quote_read(call)
        ]
        if reads:
            contexts.append(" ".join(
                [_text(row.get("question")), _text(row.get("finding")),
                 *reads]))
    return contexts


def quoted_symbols(
    data: Mapping[str, Any], symbols: Iterable[Any],
    sources: Sequence[Mapping[str, Any]] = (),
) -> list[str]:
    """Those of ``symbols`` an IBKR quote or chain read in this input (or
    in ``sources``, the semantic source of the same run) names, in its
    arguments or result or its research row's question and finding."""
    wanted = [s for s in (canonical_underlying(v) for v in symbols) if s]
    found: list[str] = []
    for context in _quote_contexts(data, sources):
        found.extend(
            symbol for symbol in wanted
            if symbol not in found and _names(context, symbol))
    return found


def quoted_tickers(data: Mapping[str, Any]) -> list[str]:
    """Every ticker-shaped word an IBKR quote or chain read's research row
    names (``quoted_symbols`` without a list to match), in order. A caller
    intersects them with the names it cares about: the words also include
    prose such as "US"."""
    found: list[str] = []
    for context in _quote_contexts(data):
        for word in _TICKER_WORD.findall(context):
            symbol = canonical_underlying(word)
            if symbol and symbol not in found:
                found.append(symbol)
    return found


def run_facts(
    data: Mapping[str, Any], subjects: Sequence[Any],
    creates: Sequence[Mapping[str, Any]],
    sources: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """What the slot and the funnel need from one accepted input;
    ``sources`` (the semantic source the host wrote for the same cycle)
    add research rows, questions and lead lines, never positions or
    creates."""
    snapshot = _as_mapping(data.get("snapshot"))
    every = [data, *(_as_mapping(source) for source in sources)]
    questions: list[str] = []
    for text in [
            *(_text(row.get("question")) for row in _research_rows(every)),
            *(_text(_as_mapping(source.get("host_work")).get("focus"))
              for source in every)]:
        if text and text not in questions:
            questions.append(text)
    lines: list[dict[str, Any]] = []
    for source in every:
        lines.extend(line for line in lead_lines(source) if line not in lines)
    return {
        "cycle_id": data.get("cycle_id"),
        "subjects": [s for s in map(canonical_underlying, subjects) if s],
        "quoted": quoted_symbols(data, subjects, every[1:]),
        "research_text": " | ".join(questions),
        "positions": sorted({
            symbol for symbol in (
                canonical_underlying(_as_mapping(row).get("symbol"))
                for row in _as_list(snapshot.get("positions")))
            if symbol}),
        "creates": [
            symbol for symbol in (
                canonical_underlying(_as_mapping(hit).get("symbol"))
                for hit in creates)
            if symbol],
        "lead_lines": lines,
    }


def _is_discovery(item: Mapping[str, Any]) -> bool:
    role = _as_mapping(item.get("result")).get("role")
    if role is not None:
        return role == DISCOVERY_ROLE
    return DISCOVERY_ROLE in _text(item.get("worker_id"))


def inbox_leads(research_inbox: Mapping[str, Any]) -> dict[str, Any]:
    """FEEDBACK research_inbox: every completed record that carries leads
    (``result.role_output.leads``, any worker), one row per lead with its
    ticker or None, and the discovery records with their time."""
    leads = []
    discovery = []
    for raw in _as_list(_as_mapping(research_inbox).get("items")):
        item = _as_mapping(raw)
        record_id = _text(item.get("record_id"))
        if item.get("status") != "completed" or not record_id:
            continue
        if _is_discovery(item):
            discovery.append({"record_id": record_id,
                              "observed_at": item.get("observed_at")})
        role_output = _as_mapping(
            _as_mapping(item.get("result")).get("role_output"))
        for lead in map(_as_mapping, _as_list(role_output.get("leads"))):
            leads.append({
                "record_id": record_id,
                "observed_at": item.get("observed_at"),
                "symbol": lead_symbol(lead.get("instrument_or_theme")),
            })
    return {"leads": leads, "discovery_records": discovery}


def panel_ruling(result: Mapping[str, Any]) -> str | None:
    """Final leaning of a full analyst panel result: the ruling after the
    rebuttal round, else the challenger's."""
    rebuttal = _as_mapping(result.get("rebuttal"))
    ruling = (_as_mapping(rebuttal.get("ruling"))
              if rebuttal.get("status") == "completed" else {})
    leaning = (
        _text(_as_mapping(ruling.get("adjudication")).get("leaning"))
        or _text(_as_mapping(_as_mapping(result.get("challenger")).get(
            "adjudication")).get("leaning")))
    return leaning[:40] or None


def finalist_panels(
    records: Sequence[Any], now_utc: datetime,
) -> list[dict[str, Any]]:
    """Published scan-finalist panels (full research_inbox records) that are
    completed, adjudicated and not expired, newest first: ticker, panel
    record id, ruling and the scan lead record it was chosen from."""
    rows = []
    for raw in records:
        record = _as_mapping(raw)
        selection = _as_mapping(record.get("selection"))
        result = _as_mapping(record.get("result"))
        symbol = canonical_underlying(
            _as_mapping(record.get("target")).get("instrument"))
        record_id = _text(record.get("record_id"))
        observed = _instant(record.get("observed_at"))
        expires = _instant(record.get("expires_at"))
        if (record.get("status") != "completed"
                or _as_mapping(record.get("request")).get("role")
                != ANALYST_PANEL_ROLE
                or selection.get("rule") != SCAN_FINALIST_RULE
                or _as_mapping(result.get("acceptance")).get("adjudicated")
                is not True
                or not symbol or not record_id
                or observed is None or observed > now_utc
                or expires is None or expires <= now_utc):
            continue
        rows.append((observed, {
            "symbol": symbol,
            "panel_record_id": record_id,
            "panel_ruling": panel_ruling(result),
            "lead_record_id": _text(selection.get("scan_lead_record_id")),
            "observed_at": record.get("observed_at"),
        }))
    return [row for _at, row in sorted(
        rows, key=lambda pair: pair[0], reverse=True)]


def journal_facts(records: Sequence[Any]) -> dict[str, Any]:
    """Discovery lead records shown to the host, worker records it
    dispositioned, and opportunity state changes, from the journal."""
    discovery: dict[str, Any] = {}
    dispositioned: set[str] = set()
    events = []
    for raw in records:
        record = _as_mapping(raw)
        kind = record.get("record_type")
        payload = _as_mapping(record.get("payload"))
        if kind == "worker_research_projection":
            for item in map(_as_mapping, _as_list(payload.get("items"))):
                record_id = _text(item.get("record_id"))
                if record_id and _is_discovery(item):
                    discovery.setdefault(record_id, item.get("observed_at"))
        elif kind == "worker_research_disposition":
            dispositioned.add(_text(payload.get("worker_record_id")))
        elif kind == "worker_leads_used":
            dispositioned.update(
                _text(_as_mapping(lead).get("worker_record_id"))
                for lead in _as_list(payload.get("leads")))
        elif kind == "opportunity_event":
            at = cycle_start(payload.get("cycle_id")) or _instant(
                payload.get("observed_at") or record.get("created_at"))
            events.append({
                "at": at.isoformat() if at else None,
                "from_state": payload.get("from_state"),
                "to_state": payload.get("to_state"),
            })
    return {
        "discovery_records": [
            {"record_id": key, "observed_at": value}
            for key, value in sorted(discovery.items())],
        "dispositioned": sorted(dispositioned - {""}),
        "opportunity_events": events,
    }


# ---------------------------------------------------------------------------
# Pure derivations
# ---------------------------------------------------------------------------

def _dated_runs(runs: Sequence[Any]) -> list[tuple[datetime, dict[str, Any]]]:
    dated = []
    for raw in runs:
        row = _as_mapping(raw)
        start = cycle_start(row.get("cycle_id"))
        if start is not None:
            dated.append((start, row))
    return sorted(dated, key=lambda pair: (pair[0], str(pair[1]["cycle_id"])))


def held_symbols(
    runs: Sequence[Any], now_utc: datetime, extra: Iterable[Any] = (),
) -> set[str]:
    held = {s for s in map(canonical_underlying, extra) if s}
    for start, row in _dated_runs(runs):
        if now_utc - HELD_LOOKBACK <= start <= now_utc:
            held.update(s for s in map(canonical_underlying,
                                       _as_list(row.get("positions"))) if s)
    return held


def researched(
    dated: Sequence[tuple[datetime, Mapping[str, Any]]], symbol: str,
    *, since: datetime, before: datetime,
) -> bool:
    """An accepted run started in ``[since, before)`` had ``symbol`` as a
    subject or named it in a research question or host_work focus."""
    return any(
        since <= start < before and (
            symbol in _as_list(row.get("subjects"))
            or _names(_text(row.get("research_text")), symbol))
        for start, row in dated)


def new_name_pricings(
    runs: Sequence[Any], held: set[str], now_utc: datetime,
) -> list[dict[str, Any]]:
    """Accepted runs that priced a new name (module docstring), oldest
    first: cycle id, start and the first such symbol."""
    dated = _dated_runs(runs)
    found = []
    for start, row in dated:
        if start > now_utc:
            continue
        quoted = set(_as_list(row.get("quoted")))
        symbol = next((
            s for s in _as_list(row.get("subjects"))
            if s in quoted and s not in held and not researched(
                dated, s, since=start - NEW_NAME_LOOKBACK, before=start)),
            None)
        if symbol is not None:
            found.append({"cycle_id": row["cycle_id"], "started_at": start,
                          "symbol": symbol})
    return found


def line_dispositions(runs: Sequence[Any]) -> list[dict[str, Any]]:
    return [
        _as_mapping(line) for row in runs
        for line in _as_list(_as_mapping(row).get("lead_lines"))]


def slot_suggestions(
    leads: Sequence[Any], *, dispositioned: Iterable[str],
    lines: Sequence[Mapping[str, Any]], held: set[str],
    runs: Sequence[Any], now_utc: datetime,
    panels: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, str]]:
    """At most MAX_SUGGESTIONS undispositioned lead tickers, newest lead
    first, that are not held and not researched in NEW_NAME_LOOKBACK; a
    ticker with a finalist panel (``finalist_panels``, newest first) also
    carries that panel's record id and ruling."""
    whole = set(dispositioned) | {
        line["record_id"] for line in lines if not line.get("symbol")}
    named = {(line["record_id"], line.get("symbol")) for line in lines}
    dated = _dated_runs(runs)
    rows = sorted(
        (_as_mapping(row) for row in leads),
        key=lambda row: str(row.get("observed_at") or ""), reverse=True)
    picked: list[dict[str, str]] = []
    for row in rows:
        symbol, record_id = row.get("symbol"), _text(row.get("record_id"))
        if (not symbol or not record_id or symbol in held
                or record_id in whole or (record_id, symbol) in named
                or any(hit["symbol"] == symbol for hit in picked)
                or researched(dated, symbol, since=now_utc - NEW_NAME_LOOKBACK,
                              before=now_utc + timedelta(seconds=1))):
            continue
        picked.append({"symbol": symbol, "lead_record_id": record_id})
        if len(picked) >= MAX_SUGGESTIONS:
            break
    for row in picked:
        panel = next((_as_mapping(p) for p in panels
                      if _as_mapping(p).get("symbol") == row["symbol"]), None)
        if panel is not None:
            row["panel_record_id"] = panel["panel_record_id"]
            row["panel_ruling"] = panel.get("panel_ruling") or "none"
    return picked


def build_idea_funnel(
    now_utc: datetime, *, runs: Sequence[Any], held: set[str],
    discovery_records: Sequence[Any], dispositioned: Iterable[str],
    opportunity_events: Sequence[Any],
) -> dict[str, int]:
    """Symbol-free counts over the last FUNNEL_WINDOW_DAYS days, decisions
    first: ideas advanced, parked (to watch) and rejected (to rejected or
    invalidated), then leads and new names as context. No count of
    instructions staged or of skipped new-name slots (quota review
    2026-10-28, finding 14: volume is not merit)."""
    since = now_utc - timedelta(days=FUNNEL_WINDOW_DAYS)

    def recent(at: datetime | None) -> bool:
        return at is not None and since < at <= now_utc

    received = {
        _text(_as_mapping(row).get("record_id"))
        for row in discovery_records
        if recent(_instant(_as_mapping(row).get("observed_at")))} - {""}
    done = set(dispositioned) | {
        line["record_id"] for line in line_dispositions(runs)}
    created = advanced = parked = rejected = 0
    for raw in opportunity_events:
        event = _as_mapping(raw)
        if not recent(_instant(event.get("at"))):
            continue
        before, after = event.get("from_state"), event.get("to_state")
        if before is None and after in _STATE_RANK:
            created += 1
        elif (before is not None and after in _STATE_RANK
              and _STATE_RANK[after] > _STATE_RANK.get(before, 0)):
            advanced += 1
        elif before is not None and before != after and after == "watch":
            parked += 1
        elif before != after and after in ("rejected", "invalidated"):
            rejected += 1
    return {
        "window_days": FUNNEL_WINDOW_DAYS,
        "ideas_advanced": advanced,
        "ideas_parked": parked,
        "ideas_rejected": rejected,
        "leads_received": len(received),
        "leads_dispositioned": len(received & done),
        "new_names_priced": len({
            row["symbol"] for row in new_name_pricings(runs, held, now_utc)
            if recent(row["started_at"])}),
        "ideas_created": created,
    }
