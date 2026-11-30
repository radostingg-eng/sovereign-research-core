"""Scan candidates: new names kept as research until a thesis decides (#416).

Plan item 38, reframed by the 2026-10-28 redesign. The weekly LEAPs scan
(ops/leaps_scan.py), the workers' discovery leads and the scan-finalist
analyst panels used to hand a name straight to put pricing in the new-name
slot, and each name was gone once its research_inbox record expired. Here a
new name is research first: it is retained, shown with why it surfaced
(the scan's public metrics in words and numbers), its thesis status and the
next step, and no put is considered before an adopted thesis
(runtime/theses.py). Nothing here gates admission.

Sources, read from the full research_inbox records:

* ``leaps_scan``: completed ``mac-leaps-scan`` records (origin
  ``mac_scan``), one row per ``scan.names`` entry, keyed by the scan id so
  a weekday refresh of the same scan adds only the names it moved up.
  Public metrics only: quality score and its facts (SEC XBRL frames),
  normalized free cash flow per share and its yield at spot, the longest
  listed put expiry and its at-the-money implied volatility. Never the
  scan's put strike, premium or yield: a put comes after the thesis.
* ``discovery_lead``: completed discovery records of any other worker, one
  row per lead whose ``instrument_or_theme`` names a ticker
  (runtime/idea_funnel.lead_symbol), with the lead's mechanism and why-now
  words.
* ``panel_finalist``: completed, adjudicated scan-finalist analyst panels
  (ops/analyst_schedule.py): the final leaning and the thesis draft the
  panel wrote, if any.

Retention. Each FEEDBACK pass journals every source row once
(``scan_candidate``, ``scan-candidate:<scan id or record id>:<SYM>``) and
every scan publication once (``leaps_scan_run``,
``leaps-scan-run:<scan id>``), with payloads built from the record alone, so
two writers write the same record. research_inbox records are pruned once
expired; the journal keeps the names. A name stays in the view while it
surfaced, or its thesis draft or version moved, in the last
``RETAIN_DAYS``; a held name leaves it (NEXT_RUN theses.thesis_needed covers
held names), and so does a name the host rejected (a ``lead <id> <SYM>:
rejected`` line) after it last surfaced.

Thesis status: ``adopted`` (a current version, not stale), ``stale`` (its
current version is stale, with the reason), ``draft`` (a journaled thesis
draft no version adopted, runtime/theses.open_drafts) or ``none``.

Scan status: the newest ``leaps_scan_run``. With none, or none in
``SCAN_OVERDUE_DAYS``, the words say "LEAPs scan has not run since <date>"
(the last run, else ``SCAN_INSTALLED_ON``) and when it is next scheduled.

FEEDBACK ``scan_candidates`` holds up to ``MAX_FEEDBACK_ROWS`` rows with
metrics; the host's file keeps the ``MAX_NEXT_RUN_ROWS`` best as short rows
(runtime/feedback_diet.py), and NEXT_RUN ``scan_status`` and
``scan_candidates`` are the same rows and words: over the budget the host's
NEXT_RUN leaves them out and says they are in FEEDBACK
(runtime/next_run_diet.py FEEDBACK_HOME). The brain report lists the week's
new names (ops/brain_report.py).
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Iterable, Mapping, Sequence
from zoneinfo import ZoneInfo

from .book_events import canonical_underlying
from .idea_funnel import (
    ANALYST_PANEL_ROLE, DISCOVERY_ROLE, SCAN_FINALIST_RULE, cycle_start,
    held_symbols, lead_lines, lead_symbol, panel_ruling,
)
from .timestamps import parse_iso_timestamp

RECORD_TYPE = "scan_candidate"
RECORD_PREFIX = "scan-candidate"
RUN_RECORD_TYPE = "leaps_scan_run"
RUN_RECORD_PREFIX = "leaps-scan-run"
AGENT = "runtime-host-cycle"
SCHEMA_VERSION = 1
LEAPS_SCAN_WORKER = "mac-leaps-scan"  # ops/leaps_scan.py WORKER_ID
SCAN_ORIGIN = "mac_scan"
SOURCES = ("leaps_scan", "panel_finalist", "discovery_lead")
STATUSES = ("none", "draft", "adopted", "stale")
# v4-mechanic: deployment facts, not judgments. The weekly job
# (ops/com.sovereign.leaps-scan.plist) was loaded on this day and runs on
# Saturdays at 10:30 Prague; a day of grace before it reads as not run.
SCAN_INSTALLED_ON = "2026-10-28"
SCAN_WEEKDAY = 5
SCAN_LOCAL_TIME = time(10, 30)
SCAN_OVERDUE_DAYS = 8
# The scan's own republish cooldown (ops/leaps_scan_params.json).
RETAIN_DAYS = 28
MAX_FEEDBACK_ROWS = 10
MAX_NEXT_RUN_ROWS = 5
WHY_CHARS = 480
BRIEF_CHARS = 160
REASON_CHARS = 200
PRAGUE = ZoneInfo("Europe/Prague")
HINTS_KIND = "book_hints"
HELD_LOOKBACK = timedelta(days=7)


def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple)) else []


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _clip(value: Any, limit: int) -> str:
    text = " ".join(_text(value).split())
    return text if len(text) <= limit else text[:limit - 3].rstrip() + "..."


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _instant(value: Any) -> datetime | None:
    parsed = parse_iso_timestamp(value) if isinstance(value, str) else None
    if parsed is not None and parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc) if parsed is not None else None


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _pct(value: Any, *, signed: bool = False) -> str | None:
    number = _number(value)
    if number is None:
        return None
    return f"{number * 100:+.1f}%" if signed else f"{number * 100:.1f}%"


def _money(value: Any) -> str | None:
    number = _number(value)
    return f"${number:,.2f}" if number is not None else None


def _join(parts: Iterable[str | None]) -> str:
    return ", ".join(part for part in parts if part)


# ---------------------------------------------------------------- sources

def _scan_metrics(row: Mapping[str, Any], ranked: Any) -> dict[str, Any]:
    quality = _map(row.get("quality"))
    glad = _map(row.get("glad_to_own"))
    spot = _map(_map(row.get("market")).get("spot"))
    options = _map(row.get("options"))
    rank = _map(row.get("iv_rank"))
    metrics = {
        "rank": row.get("rank"),
        "ranked": ranked,
        "score": row.get("score"),
        "quality_score": quality.get("score"),
        "fcf_positive_years": quality.get("fcf_positive_years"),
        "fcf_margin": quality.get("median_fcf_margin"),
        "revenue_cagr": quality.get("revenue_cagr"),
        "worst_revenue_year": quality.get("worst_revenue_yoy"),
        "net_debt_to_ocf": quality.get("net_debt_to_ocf"),
        "interest_coverage": quality.get("interest_coverage"),
        "share_growth": quality.get("share_growth"),
        "fcf_per_share": glad.get("fcf_per_share"),
        "fcf_yield_at_spot": glad.get("fcf_yield_at_spot"),
        "spot": spot.get("value") if spot.get("status") == "ok" else None,
        "spot_as_of": (_text(spot.get("as_of"))[:10] or None)
        if spot.get("status") == "ok" else None,
        "longest_put_expiry": options.get("longest_expiry"),
        "atm_iv": _map(options.get("atm_iv")).get("iv"),
        "iv_rank": rank.get("value") if rank.get("status") == "ok" else None,
        "option_richness": row.get("option_richness"),
        "sec_period_end": quality.get("latest_period_end"),
        "sec_accession": quality.get("latest_accn"),
    }
    return {key: value for key, value in metrics.items() if value is not None}


def _scan_words(row: Mapping[str, Any], metrics: Mapping[str, Any],
                day: str) -> tuple[str, str]:
    """The full ``why`` and the NEXT_RUN ``brief`` of one scan name."""
    head = (f"Weekly LEAPs scan {day}: rank {metrics.get('rank', '?')} of "
            f"{metrics.get('ranked', '?')}"
            + (f", score {metrics['score']:.2f}"
               if _number(metrics.get("score")) is not None else ""))
    leverage = _number(metrics.get("net_debt_to_ocf"))
    cover = _number(metrics.get("interest_coverage"))
    if row.get("kind") == "etf":
        quality = "Broad ETF: no company quality gate"
    else:
        quality = "Quality " + (
            f"{metrics['quality_score']:.2f}"
            if _number(metrics.get("quality_score")) is not None else "n/a"
        ) + ": " + (_join([
            (f"free cash flow positive {metrics['fcf_positive_years']} years"
             if metrics.get("fcf_positive_years") is not None else None),
            (f"FCF margin {_pct(metrics.get('fcf_margin'))}"
             if _pct(metrics.get("fcf_margin")) else None),
            (f"revenue {_pct(metrics.get('revenue_cagr'), signed=True)} a "
             "year" if _pct(metrics.get("revenue_cagr")) else None),
            (f"worst year {_pct(metrics.get('worst_revenue_year'), signed=True)}"
             if _pct(metrics.get("worst_revenue_year")) else None),
            (f"net debt {leverage:.2f}x operating cash flow"
             if leverage is not None else None),
            f"interest cover {cover:.0f}x" if cover is not None else None,
            (f"diluted shares {_pct(metrics.get('share_growth'), signed=True)}"
             if _pct(metrics.get("share_growth")) else None),
        ]) or "facts unavailable")
    value = None
    if _money(metrics.get("fcf_per_share")):
        value = (f"Normalized FCF {_money(metrics['fcf_per_share'])} a share"
                 + (f", a {_pct(metrics.get('fcf_yield_at_spot'))} FCF yield"
                    f" at {_money(metrics.get('spot'))}"
                    + (f" ({metrics['spot_as_of']})"
                       if metrics.get("spot_as_of") else "")
                    if _pct(metrics.get("fcf_yield_at_spot"))
                    and _money(metrics.get("spot")) else ""))
    elif _money(metrics.get("spot")):
        value = f"Spot {_money(metrics['spot'])}"
    iv = _pct(metrics.get("atm_iv"))
    options = (_join([
        (f"longest put expiry {metrics['longest_put_expiry']}"
         if metrics.get("longest_put_expiry") else None),
        f"at-the-money IV {iv}" if iv else None,
        (f"IV rank {metrics['iv_rank']:.2f}"
         if _number(metrics.get("iv_rank")) is not None else None),
    ]) or "no option data")
    source = (f"SEC XBRL year to {metrics['sec_period_end']}"
              if metrics.get("sec_period_end") else "SEC XBRL")
    why = ". ".join(part for part in (
        head, quality, value, options[:1].upper() + options[1:],
        f"Source: {source}, indicative quotes") if part) + "."
    brief = _join([
        f"scan {day} #{metrics.get('rank', '?')}/{metrics.get('ranked', '?')}",
        (f"quality {metrics['quality_score']:.2f}"
         if _number(metrics.get("quality_score")) is not None else None),
        (f"FCF margin {_pct(metrics.get('fcf_margin'))}"
         if _pct(metrics.get("fcf_margin")) else None),
        (f"revenue {_pct(metrics.get('revenue_cagr'), signed=True)}/yr"
         if _pct(metrics.get("revenue_cagr")) else None),
        f"net debt {leverage:.1f}x OCF" if leverage is not None else None,
        (f"FCF yield {_pct(metrics.get('fcf_yield_at_spot'))}"
         if _pct(metrics.get("fcf_yield_at_spot")) else None),
        f"IV {iv}" if iv else None,
    ])
    return _clip(why, WHY_CHARS), _clip(brief, BRIEF_CHARS)


def _row_id(key: str, name: str) -> str:
    return f"{RECORD_PREFIX}:{key}:{name.replace(' ', '.')}"


def _leaps_rows(record: Mapping[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    scan = _map(record.get("scan"))
    scan_id = _text(scan.get("scan_id"))
    surfaced = _instant(scan.get("generated_at")) or _instant(
        record.get("observed_at"))
    if (record.get("status") != "completed" or scan.get("origin")
            != SCAN_ORIGIN or not scan_id or surfaced is None):
        return []
    ranked = _map(scan.get("counts")).get("ranked")
    rows = []
    for raw in _list(scan.get("names")):
        row = _map(raw)
        name = canonical_underlying(row.get("symbol"))
        if not name:
            continue
        metrics = _scan_metrics(row, ranked)
        why, brief = _scan_words(row, metrics, surfaced.date().isoformat())
        rows.append((_row_id(scan_id, name), {
            "schema_version": SCHEMA_VERSION,
            "symbol": name,
            "source": "leaps_scan",
            "key": scan_id,
            "surfaced_at": _iso(surfaced),
            "name": _clip(row.get("name"), 80) or None,
            "sector": _clip(row.get("sector"), 60) or None,
            "why": why,
            "brief": brief,
            "metrics": metrics,
        }))
    return rows


def _discovery_rows(
    record: Mapping[str, Any],
) -> list[tuple[str, dict[str, Any]]]:
    record_id = _text(record.get("record_id"))
    surfaced = _instant(record.get("observed_at"))
    result = _map(record.get("result"))
    role = _map(record.get("request")).get("role") or result.get("role")
    if (record.get("status") != "completed" or role != DISCOVERY_ROLE
            or not record_id or surfaced is None
            or _text(record.get("worker_id")) == LEAPS_SCAN_WORKER):
        return []
    leads = _list(result.get("leads")) or _list(
        _map(result.get("role_output")).get("leads"))
    worker = _clip(record.get("worker_id"), 40) or "worker"
    day = surfaced.date().isoformat()
    rows = []
    for raw in leads:
        lead = _map(raw)
        name = lead_symbol(lead.get("instrument_or_theme"))
        if not name:
            continue
        mechanism = _clip(lead.get("mechanism_or_thesis"), 220)
        why_now = _clip(lead.get("why_now"), 160)
        rows.append((_row_id(record_id, name), {
            "schema_version": SCHEMA_VERSION,
            "symbol": name,
            "source": "discovery_lead",
            "key": record_id,
            "surfaced_at": _iso(surfaced),
            "name": _clip(lead.get("instrument_or_theme"), 80) or None,
            "sector": None,
            "why": _clip(
                f"{worker} discovery lead {day}: {mechanism}"
                + (f" Why now: {why_now}" if why_now else ""), WHY_CHARS),
            "brief": _clip(f"{worker} lead {day}: {mechanism}", BRIEF_CHARS),
            "metrics": {},
        }))
    return rows


def _panel_rows(record: Mapping[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    record_id = _text(record.get("record_id"))
    surfaced = _instant(record.get("observed_at"))
    result = _map(record.get("result"))
    name = canonical_underlying(_text(_map(record.get("target")).get(
        "instrument")).upper())
    if (record.get("status") != "completed"
            or _map(record.get("request")).get("role") != ANALYST_PANEL_ROLE
            or _map(record.get("selection")).get("rule") != SCAN_FINALIST_RULE
            or _map(result.get("acceptance")).get("adjudicated") is not True
            or not record_id or not name or surfaced is None):
        return []
    ruling = panel_ruling(result) or "none"
    pointer = _map(result.get("thesis_draft"))
    draft = (_text(pointer.get("record_id"))
             if pointer.get("status") == "written" else "")
    day = surfaced.date().isoformat()
    words = (f"Analyst panel {record_id} {day}: final leaning {ruling}"
             + (f"; thesis draft {draft}" if draft else
                "; no thesis draft" if pointer else ""))
    return [(_row_id(record_id, name), {
        "schema_version": SCHEMA_VERSION,
        "symbol": name,
        "source": "panel_finalist",
        "key": record_id,
        "surfaced_at": _iso(surfaced),
        "name": None,
        "sector": None,
        "why": _clip(words + ".", WHY_CHARS),
        "brief": _clip(f"panel {day}: leaning {ruling}", BRIEF_CHARS),
        "metrics": {},
        "panel": {"record_id": record_id, "ruling": ruling,
                  **({"draft_id": draft} if draft else {}),
                  "lead_record_id": _text(_map(record.get("selection")).get(
                      "scan_lead_record_id")) or None},
    })]


def _run_row(record: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:
    if _text(record.get("worker_id")) != LEAPS_SCAN_WORKER:
        return None
    scan = _map(record.get("scan"))
    scan_id = _text(scan.get("scan_id")) or _text(
        _map(record.get("request")).get("scan_id"))
    ran = _instant(scan.get("generated_at")) or _instant(
        record.get("observed_at"))
    status = record.get("status")
    if (not scan_id or ran is None or scan.get("origin") != SCAN_ORIGIN
            or status not in ("completed", "no_work")):
        return None
    error = _map(record.get("error"))
    return f"{RUN_RECORD_PREFIX}:{scan_id}", {
        "schema_version": SCHEMA_VERSION,
        "scan_id": scan_id,
        "ran_at": _iso(ran),
        "status": status,
        "ranked": _map(scan.get("counts")).get("ranked"),
        "reason": (_clip(error.get("message") or error.get("code"),
                         REASON_CHARS) or None) if status == "no_work"
        else None,
    }


def extract(
    inbox_records: Iterable[Any], *, now: datetime | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Candidate and scan-run payloads by journal record id, from full
    research_inbox records; a record observed after ``now`` waits."""
    candidates: dict[str, dict[str, Any]] = {}
    runs: dict[str, dict[str, Any]] = {}
    for raw in inbox_records:
        record = _map(raw)
        observed = _instant(record.get("observed_at"))
        if observed is None or (now is not None and observed > now):
            continue
        for record_id, payload in [*_leaps_rows(record),
                                   *_discovery_rows(record),
                                   *_panel_rows(record)]:
            candidates.setdefault(record_id, payload)
        run = _run_row(record)
        if run is not None:
            runs.setdefault(*run)
    return candidates, runs


def persist_scan_candidates(
    inbox_records: Iterable[Any], journal: Any, *, now: datetime,
) -> int:
    """Journal each candidate row and scan run once. A record already
    journaled is skipped, never compared."""
    candidates, runs = extract(inbox_records, now=now)
    if not candidates and not runs:
        return 0
    existing = {_text(_map(record).get("record_id"))
                for record in journal.read()}
    added = 0
    for record_type, rows in ((RUN_RECORD_TYPE, runs),
                              (RECORD_TYPE, candidates)):
        for record_id, payload in sorted(rows.items()):
            if record_id in existing:
                continue
            journal.append_idempotent(record_id=record_id,
                                      record_type=record_type, agent=AGENT,
                                      payload=payload)
            existing.add(record_id)
            added += 1
    return added


# ---------------------------------------------------------------- the view

def _journaled(records: Sequence[Any], record_type: str) -> dict[str, Any]:
    return {
        _text(record.get("record_id")): dict(_map(record.get("payload")))
        for record in map(_map, records)
        if record.get("record_type") == record_type
        and _text(record.get("record_id"))}


def next_scheduled_scan(now: datetime) -> datetime:
    """The next Saturday 10:30 Prague after ``now``."""
    local = now.astimezone(PRAGUE)
    day = local.date()
    while True:
        at = datetime.combine(day, SCAN_LOCAL_TIME, tzinfo=PRAGUE)
        if day.weekday() == SCAN_WEEKDAY and at > local:
            return at
        day += timedelta(days=1)


def scan_status(
    runs: Iterable[Mapping[str, Any]], candidates: Iterable[Mapping[str, Any]],
    *, now: datetime,
) -> dict[str, Any]:
    """Whether the weekly scan ran recently, in words."""
    dated = sorted(
        ((when, _map(row)) for row in runs
         for when in [_instant(_map(row).get("ran_at"))]
         if when is not None and when <= now),
        key=lambda pair: (pair[0], _text(pair[1].get("scan_id"))))
    upcoming = next_scheduled_scan(now)
    schedule = (f"next scheduled {upcoming.strftime('%A %Y-%m-%d %H:%M')} "
                "Prague")
    if not dated and now.date() < date.fromisoformat(SCAN_INSTALLED_ON):
        return {
            "status": "not_installed", "since": None, "last_scan_id": None,
            "words": (f"LEAPs scan not installed yet (installed "
                      f"{SCAN_INSTALLED_ON})."),
        }
    if not dated:
        return {
            "status": "not_run_since", "since": SCAN_INSTALLED_ON,
            "last_scan_id": None,
            "words": (f"LEAPs scan has not run since {SCAN_INSTALLED_ON} "
                      f"(installed that day; no scan record yet); "
                      f"{schedule}."),
        }
    ran, last = dated[-1]
    scan_id = _text(last.get("scan_id"))
    day = ran.date().isoformat()
    if now - ran > timedelta(days=SCAN_OVERDUE_DAYS):
        return {
            "status": "not_run_since", "since": day, "last_scan_id": scan_id,
            "words": (f"LEAPs scan has not run since {day} (last scan "
                      f"{scan_id}; weekly, Saturdays); {schedule}."),
        }
    if last.get("status") == "no_work":
        return {
            "status": "no_work", "since": day, "last_scan_id": scan_id,
            "words": (f"LEAPs scan ran {day} ({scan_id}) and ranked no name: "
                      f"{_text(last.get('reason')) or 'reason not recorded'}"
                      "."),
        }
    names = sorted({_text(_map(row).get("symbol")) for row in candidates
                    if _map(row).get("source") == "leaps_scan"
                    and _map(row).get("key") == scan_id} - {""})
    return {
        "status": "ran", "since": day, "last_scan_id": scan_id,
        "words": (f"LEAPs scan ran {day} ({scan_id}): {len(names)} "
                  f"name{'' if len(names) == 1 else 's'} published of "
                  f"{last.get('ranked', '?')} ranked."),
    }


def thesis_writes(records: Sequence[Any]) -> list[dict[str, Any]]:
    """Every recorded thesis version as ``{cycle_id, started_at, symbol}``
    (the new-name slot's done test: an accepted run wrote or adopted a
    thesis), oldest first."""
    from .theses import version_records

    rows = []
    for record in version_records(records):
        payload = _map(_map(record).get("payload"))
        cycle_id = _text(payload.get("cycle_id"))
        started = cycle_start(cycle_id)
        name = canonical_underlying(payload.get("symbol"))
        if started is not None and name:
            rows.append({"cycle_id": cycle_id, "started_at": started,
                         "symbol": name})
    return sorted(rows, key=lambda row: (row["started_at"], row["cycle_id"]))


def _thesis(name: str, versions: Mapping[str, Mapping[str, Any]],
            drafts: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    version = versions.get(name)
    draft = drafts.get(name)
    if version is not None:
        row: dict[str, Any] = {
            "status": "stale" if version.get("stale") else "adopted",
            "version_id": version.get("version_id"),
            "at": version.get("written_at"),
        }
        if version.get("stale"):
            row["reason"] = _clip(version.get("reason"), REASON_CHARS)
        if draft is not None:
            row["draft_id"] = draft.get("draft_id")
        return row
    if draft is not None:
        return {"status": "draft", "draft_id": draft.get("draft_id"),
                "at": draft.get("observed_at")}
    return {"status": "none"}


def next_step(thesis: Mapping[str, Any]) -> str:
    status = thesis.get("status")
    if status == "draft":
        return (f"adopt or reject draft {thesis.get('draft_id')} "
                "(thesis_update.provenance.draft_ids), off-hours")
    if status == "stale":
        return (f"refresh {thesis.get('version_id')}"
                + (f" from draft {thesis['draft_id']}"
                   if thesis.get("draft_id") else "")
                + f" ({_clip(thesis.get('reason'), 80)}); no put meanwhile")
    if status == "adopted":
        return (f"{thesis.get('version_id')} adopted: a put only where its "
                "payoff line is positive, and only with put cash coverage")
    return ("write a thesis (thesis_update, off-hours) or reject the name "
            "with a reason; no put before an adopted thesis")


def view_inputs(
    records: Sequence[Any], *, inbox_records: Iterable[Any] = (),
    now: datetime,
) -> dict[str, Any]:
    """Retained candidates merged per symbol (journal rows plus inbox rows
    not yet journaled), each with its thesis status and next step, newest
    surfacing first; and the scan status."""
    from .theses import open_drafts, version_rows

    records = list(records)
    fresh, fresh_runs = extract(inbox_records, now=now)
    payloads = {**fresh, **_journaled(records, RECORD_TYPE)}
    runs = {**fresh_runs, **_journaled(records, RUN_RECORD_TYPE)}
    versions = {_text(row.get("symbol")): row
                for row in version_rows(records, now=now)}
    drafts: dict[str, Mapping[str, Any]] = {}
    for row in open_drafts(records):
        drafts.setdefault(_text(_map(row).get("symbol")), row)
    by_name: dict[str, list[tuple[datetime, Mapping[str, Any]]]] = {}
    for payload in payloads.values():
        name = canonical_underlying(payload.get("symbol"))
        at = _instant(payload.get("surfaced_at"))
        if name and at is not None and at <= now:
            by_name.setdefault(name, []).append((at, payload))
    since = now - timedelta(days=RETAIN_DAYS)
    rows = []
    for name, found in by_name.items():
        found.sort(key=lambda pair: (pair[0], _text(pair[1].get("key"))))
        surfacing = [pair for pair in found
                     if pair[1].get("source") != "panel_finalist"] or found
        primary = next(
            (pair[1] for source in ("leaps_scan", "discovery_lead",
                                    "panel_finalist")
             for pair in reversed(found) if pair[1].get("source") == source),
            found[-1][1])
        panels = [pair[1] for pair in found
                  if pair[1].get("source") == "panel_finalist"]
        thesis = _thesis(name, versions, drafts)
        moved = _instant(thesis.get("at"))
        last = surfacing[-1][0]
        if last < since and (moved is None or moved < since):
            continue
        row = {
            "symbol": name,
            "name": next((pair[1].get("name") for pair in reversed(found)
                          if pair[1].get("name")), None),
            "sector": next((pair[1].get("sector") for pair in reversed(found)
                            if pair[1].get("sector")), None),
            "sources": [source for source in SOURCES
                        if any(pair[1].get("source") == source
                               for pair in found)],
            "first_surfaced": _iso(surfacing[0][0]),
            "last_surfaced": _iso(last),
            "surfaced_by": primary.get("key"),
            "why": primary.get("why"),
            "brief": primary.get("brief"),
            "metrics": dict(_map(primary.get("metrics"))),
            "thesis": {key: value for key, value in thesis.items()
                       if key != "at"},
            "next_step": next_step(thesis),
        }
        if panels:
            row["panel"] = dict(_map(panels[-1].get("panel")))
        rows.append(row)
    rank = {source: index for index, source in enumerate(SOURCES)}
    rows.sort(key=lambda row: (
        -date.fromisoformat(row["last_surfaced"][:10]).toordinal(),
        min(rank[source] for source in row["sources"]),
        row["metrics"].get("rank") if isinstance(
            row["metrics"].get("rank"), int) else 10**6,
        row["symbol"]))
    return {"candidates": rows,
            "scan": scan_status(runs.values(), payloads.values(), now=now)}


def _rejected_after(row: Mapping[str, Any],
                    dispositions: Sequence[Mapping[str, Any]]) -> bool:
    """The host's newest line on the name rejected it after it last
    surfaced."""
    surfaced = _instant(row.get("last_surfaced"))
    lines = sorted(
        ((started, _text(line.get("disposition")))
         for line in map(_map, dispositions)
         if canonical_underlying(line.get("symbol")) == row.get("symbol")
         for started in [cycle_start(line.get("cycle_id"))]
         if started is not None),
        key=lambda pair: pair[0])
    return bool(lines) and lines[-1][1] == "rejected" and (
        surfaced is None or lines[-1][0] > surfaced)


def visible(
    inputs: Mapping[str, Any], *, held: Iterable[Any] = (),
    dispositions: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    """Candidates neither held nor rejected by the host since they last
    surfaced."""
    held_names = {name for name in map(canonical_underlying, held) if name}
    return [dict(row) for row in _list(inputs.get("candidates"))
            if _map(row).get("symbol") not in held_names
            and not _rejected_after(_map(row), dispositions)]


def dispositions_from_runs(runs: Iterable[Any]) -> list[dict[str, Any]]:
    """``lead <id> <SYM>: <word>`` lines with the run that wrote them, from
    work-order run facts or accepted inputs."""
    rows = []
    for raw in runs:
        run = _map(raw)
        lines = (_list(run.get("lead_lines")) if "lead_lines" in run
                 else lead_lines(run))
        for line in map(_map, lines):
            if line.get("symbol"):
                rows.append({"symbol": line.get("symbol"),
                             "disposition": line.get("disposition"),
                             "cycle_id": run.get("cycle_id")})
    return rows


def recent_held(
    records: Sequence[Any], accepted_inputs: Iterable[Any], *, now: datetime,
) -> set[str]:
    """Names seen held in the last 7 days: snapshot positions of accepted
    inputs (runtime/idea_funnel.held_symbols) and book_hints underlyings."""
    runs = [{"cycle_id": _map(data).get("cycle_id"), "positions": [
        _map(row).get("symbol") for row in _list(_map(_map(data).get(
            "snapshot")).get("positions"))]} for data in accepted_inputs]
    extra = []
    for record in map(_map, records):
        created = _instant(record.get("created_at"))
        if (record.get("record_type") == HINTS_KIND and created is not None
                and now - HELD_LOOKBACK <= created <= now):
            payload = _map(record.get("payload"))
            extra.extend(_map(row).get("underlying") for row in [
                *_list(payload.get("premium_hints")),
                *_list(payload.get("risk_flags"))])
    return held_symbols(runs, now, extra=extra)


WHAT_THIS_MEANS = (
    "New names from the weekly LEAPs scan, worker discovery leads and "
    "scan-finalist analyst panels, kept as research (journal scan_candidate) "
    "until a thesis decides them, newest first. why is public data only "
    "(SEC XBRL facts, indicative quotes); thesis.status is none, draft, "
    "adopted or stale (runtime/theses.py); next_step says what comes next. "
    "A new name gets a thesis before any put is considered: write "
    "thesis_update off-hours or adopt a panel draft. Held names are not "
    "here (theses.thesis_needed); a name the host rejected leaves the list "
    "until a scan surfaces it again. scan says when the weekly scan last "
    "ran.")


def summarise(
    records: Sequence[Any], *, now: datetime, inbox_records: Iterable[Any] = (),
    held: Iterable[Any] = (), dispositions: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """FEEDBACK ``scan_candidates``."""
    inputs = view_inputs(records, inbox_records=inbox_records, now=now)
    rows = visible(inputs, held=held, dispositions=dispositions)
    shown = rows[:MAX_FEEDBACK_ROWS]
    return {
        "scan": inputs["scan"],
        "count": len(rows),
        "by_thesis_status": {
            status: sum(1 for row in rows
                        if row["thesis"]["status"] == status)
            for status in STATUSES},
        "candidates": shown,
        "not_shown": len(rows) - len(shown),
        "what_this_means": WHAT_THIS_MEANS,
    }


def thesis_word(thesis: Mapping[str, Any]) -> str:
    status = _text(thesis.get("status")) or "none"
    ident = thesis.get("version_id") or thesis.get("draft_id")
    return f"{status} {ident}" if ident and status != "none" else status


def next_run_rows(
    inputs: Mapping[str, Any], *, held: Iterable[Any] = (),
    dispositions: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    """NEXT_RUN ``scan_candidates``: short rows, best current first."""
    return [{
        "symbol": row["symbol"],
        "why": row.get("brief") or _clip(row.get("why"), BRIEF_CHARS),
        "thesis": thesis_word(row["thesis"]),
        "next_step": row["next_step"],
    } for row in visible(inputs, held=held,
                         dispositions=dispositions)[:MAX_NEXT_RUN_ROWS]]


def thesis_by_symbol(inputs: Mapping[str, Any]) -> dict[str, str]:
    """``thesis_word`` per retained candidate that has a draft or a
    version (``none`` is the default and says nothing)."""
    words = {_map(row).get("symbol"): thesis_word(_map(_map(row).get(
        "thesis"))) for row in _list(inputs.get("candidates"))}
    return {name: word for name, word in words.items() if word != "none"}
