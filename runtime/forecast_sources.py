"""Forecasts whose frozen source cannot resolve them (2026-10-30).

Three registered forecasts sat in NEXT_RUN due_forecasts run after run
because the hourly host refused, correctly, to measure them from anything
but their frozen ``metric.source``:

  * forecast-qqy-q3-operating-margin-20261026-r1: the frozen source is
    FixtureQqy's Q3 2025 release; the forecast is about Q3 2026
    (``period_mismatch``).
  * forecast-gnrc-q3-binding-terms-20261026-r1: the exact frozen investor
    relations URL failed on the read and one identical retry
    (``url_unretrievable``).
  * forecast-tln-specific-rbp-terms-20261025-r1: ``web://search/...`` is a
    search pseudo-reference, not a retrievable document
    (``pseudo_reference``).

UNRESOLVABLE is not a hit and not a miss. The forecast stays in the ledger
(``forecasts.forecast_ledger_summary``: measurement_status unresolvable
with its ``unresolvable_reason``), leaves due_forecasts, is listed once on
NEXT_RUN's ``unresolvable_forecasts`` line and is left out of the matured
calibration denominator (``forecast_outcomes.forecast_outcome_summary``),
where ``source_invalid`` lists it. It never enters a Brier score or a base
rate: those read outcomes only.

Mac side, read only (``source_issue``): the Mac decides two of the three
codes from the registration alone, for a document source (any tool but a
connector, ``CONNECTOR_TOOLS``; a sec_xbrl forecast is the Mac resolver's
and is never checked here):

  * ``pseudo_reference``: the frozen stable_ref is not an http(s) URL with
    a host, or is a web search page;
  * ``period_mismatch``: the source names a reporting period (Q3 2025, 9M
    2025, H1 2026, FY2025, January-September 2026, third quarter 2025) that
    ends before the period the horizon label (else the thesis) names.

``url_unretrievable`` needs a read the Mac cannot make, so only the host
declares it. Nothing is written for a Mac-side classification: it is
recomputed from the registration each time.

Host side (``forecast_outcomes`` row, gated): ``{"forecast_id",
"source_invalid": <reason>, "tool_call_id": <this run's read of the frozen
stable_ref>, "evidence"}``. Before revision ``forecast_source_invalid``
(runtime/cutover_activation.py, gated, eligible after
``FORECAST_SOURCE_INVALID_EFFECTIVE_AT``) is active for the cycle such a row
is refused like any malformed outcome row (``forecast_outcome_invalid:
<i>:fields``, the section dropped with a warning). Once active it is
accepted only when its reason agrees with the evidence (adversarial round
5: a false declaration would remove the forecast's scoring exposure):

  * ``period_mismatch`` and ``pseudo_reference``: the Mac's own
    ``source_issue`` of the registration gives the same reason
    (``reason_unverified`` otherwise);
  * ``url_unretrievable``: the cited call is this run's read of the frozen
    URL (its request names it) whose recorded result is a read error
    (``read_error``; ``no_read_error`` otherwise), no call of this run read
    that URL successfully (``url_read_succeeded``), and the stable_ref is a
    URL (``reason_unverified`` for a pseudo-reference);
  * a reason the Mac cannot prove from the registration (only
    ``url_unretrievable``) is never accepted before target_at: the read and
    the cycle are at or after it (``before_target``).

The cited call must name the frozen stable_ref, the forecast must not be a
connector forecast and must have no outcome or declaration yet. It is
written as a ``forecast_source_invalid`` journal record (with the read
error), never as a ``forecast_outcome``, so no scorer can read it as one;
``declared`` counts a record only when it passes the same reason checks
against its registration.

Registration (``registration_source_errors``): for a cycle after
``SOURCE_WARNING_FROM`` a new registration with such a source gets
``forecast_source_unresolvable:<i>:<reason>``, a QUALITY warning that keeps
the forecast. Once the same revision is active the registration is refused:
the row is dropped (admission_policy), the cycle still runs. Module globals
are read at call time so tests can patch them.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence
from urllib.parse import urlsplit

from .cutover_activation import revision_active
from .timestamps import effective_as_of, parse_iso_timestamp
from .tool_artifacts import iter_tool_calls

FORECAST_SOURCE_INVALID_EFFECTIVE_AT = "2026-11-01T00:00:00Z"
# Registration warnings start here (now, 2026-10-30): every earlier cycle
# replays byte for byte.
SOURCE_WARNING_FROM = "2026-10-30T23:00:00Z"
REVISION_ID = "forecast_source_invalid"
PERIOD_MISMATCH = "period_mismatch"
URL_UNRETRIEVABLE = "url_unretrievable"
PSEUDO_REFERENCE = "pseudo_reference"
SOURCE_INVALID_REASONS = (PERIOD_MISMATCH, URL_UNRETRIEVABLE, PSEUDO_REFERENCE)
REGISTRATION_CODE = "forecast_source_unresolvable"
ROW_CODE = "forecast_source_invalid_row"
ROW_FIELDS = frozenset({"forecast_id", "source_invalid", "tool_call_id",
                        "evidence"})
RECORD_TYPE = "forecast_source_invalid"
# Structured connectors: their stable_ref is a contract id, never a URL.
CONNECTOR_TOOLS = frozenset({"Interactive Brokers (IBKR)"})
SEARCH_HOSTS = ("google.com", "bing.com", "duckduckgo.com",
                "search.yahoo.com", "search.brave.com")
# NEXT_RUN lists an unresolvable forecast until this long after its
# observation deadline; FEEDBACK forecast_ledger keeps it after that.
LISTED_AFTER_DEADLINE = timedelta(days=7)

# A read's recorded result names a failed read (the host's words or the
# tool's error text); a success phrase in the same result outweighs it.
_READ_ERROR = re.compile(
    r"\b(?:internal error|error|failed|failure|inaccessible|not accessible|"
    r"unreachable|timed out|timeout|could not (?:be )?(?:open|load|retriev|"
    r"read|access|fetch)\w*|unable to (?:open|load|retrieve|read|access|"
    r"fetch)|access denied|forbidden|not found|(?:HTTP|status)\s*[45]\d\d)"
    r"\b", re.I)
_READ_OK = re.compile(
    r"\b(?:(?:retrieved|read|opened|loaded|fetched) successfully|"
    r"successfully (?:retrieved|read|opened|loaded|fetched)|no errors?|"
    r"without (?:an )?error)\b", re.I)
MAX_READ_ERROR_CHARS = 280

_YEAR = r"'?(20\d{2})\b"
_ORDINALS = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3,
             "3rd": 3, "fourth": 4, "4th": 4}
_MONTHS = ("january", "february", "march", "april", "may", "june", "july",
           "august", "september", "october", "november", "december")
_ORDINAL = r"(first|second|third|fourth|1st|2nd|3rd|4th)"
_MONTH = "(" + "|".join(_MONTHS) + ")"
_SEP = r"[\s_/-]*"


def _quarter_end(year: int, quarter: int) -> date:
    month = 3 * quarter
    return (date(year + 1, 1, 1) if month == 12
            else date(year, month + 1, 1)) - timedelta(days=1)


def _month_end(year: int, month: int) -> date:
    return _quarter_end(year, 4) if month == 12 else (
        date(year, month + 1, 1) - timedelta(days=1))


# Most specific first: a match's text is blanked before the next pattern,
# so "FY2026 Q3" is a quarter, never also a fiscal year.
_PERIODS: tuple[tuple[re.Pattern[str], Any], ...] = (
    (re.compile(r"\bQ([1-4])" + _SEP + r"(?:FY\s*|fiscal\s+)?" + _YEAR, re.I),
     lambda m: _quarter_end(int(m[2]), int(m[1]))),
    (re.compile(r"\b(?:FY\s*)?(20\d{2})" + _SEP + r"Q([1-4])\b", re.I),
     lambda m: _quarter_end(int(m[1]), int(m[2]))),
    (re.compile(r"\b" + _ORDINAL + r"[\s_-]+quarter(?:[\s_-]+of)?"
                r"(?:[\s_-]+fiscal)?[\s_-]+(?:FY\s*)?" + _YEAR, re.I),
     lambda m: _quarter_end(int(m[2]), _ORDINALS[m[1].lower()])),
    (re.compile(r"\b(20\d{2})[\s_-]+" + _ORDINAL + r"[\s_-]+quarter\b", re.I),
     lambda m: _quarter_end(int(m[1]), _ORDINALS[m[2].lower()])),
    (re.compile(r"\b" + _MONTH + r"\s*(?:-|\u2013|to|through)\s*" + _MONTH
                + r"\s+" + _YEAR, re.I),
     lambda m: _month_end(int(m[3]), _MONTHS.index(m[2].lower()) + 1)),
    (re.compile(r"\b(?:9M|nine[\s-]+months?)(?:[\s-]+(?:of|ended))?"
                r"[\s-]*" + _YEAR, re.I),
     lambda m: date(int(m[1]), 9, 30)),
    (re.compile(r"\bH([12])" + _SEP + _YEAR, re.I),
     lambda m: _quarter_end(int(m[2]), 2 * int(m[1]))),
    (re.compile(r"\b(first|second)[\s-]+half(?:[\s-]+of)?[\s-]+" + _YEAR,
                re.I),
     lambda m: _quarter_end(int(m[2]), 2 if m[1].lower() == "first" else 4)),
    (re.compile(r"\b(?:FY|fiscal(?:\s+year)?|full[\s-]+year)[\s-]*" + _YEAR,
                re.I),
     lambda m: _quarter_end(int(m[1]), 4)),
)


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _aware(value: Any) -> datetime | None:
    parsed = parse_iso_timestamp(value) if isinstance(value, str) else None
    if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _after(data: Any, instant: str) -> datetime | None:
    observed = _aware(effective_as_of(data)) if isinstance(
        data, Mapping) else None
    eligible = _aware(instant)
    if observed is None or eligible is None or not observed > eligible:
        return None
    return observed


def source_invalid_applies(data: Any) -> bool:
    """True when this cycle's effective as_of is strictly after the
    eligibility and the revision is active then."""
    observed = _after(data, FORECAST_SOURCE_INVALID_EFFECTIVE_AT)
    return observed is not None and revision_active(
        REVISION_ID, observed, FORECAST_SOURCE_INVALID_EFFECTIVE_AT)


def period_end(text: Any) -> date | None:
    """The latest end of a reporting period ``text`` names, else None."""
    remaining = text if isinstance(text, str) else ""
    ends = []
    for pattern, end in _PERIODS:
        for match in pattern.finditer(remaining):
            try:
                ends.append(end(match))
            except ValueError:
                continue
        remaining = pattern.sub(lambda m: " " * len(m[0]), remaining)
    return max(ends) if ends else None


def normalized_ref(value: Any) -> str:
    """A stable_ref compared case-blind on scheme and host and without a
    trailing slash ("https://investor.generac.com/" is the host's
    "https://investor.generac.com")."""
    text = _text(value)
    parts = urlsplit(text)
    if parts.scheme and parts.netloc:
        text = (f"{parts.scheme.lower()}://{parts.netloc.lower()}"
                + text.split(parts.netloc, 1)[1])
    return text.rstrip("/")


def connector_source(payload: Mapping[str, Any]) -> bool:
    return _text(_map(_map(payload.get("metric")).get("source")).get(
        "tool")) in CONNECTOR_TOOLS


def source_issue(payload: Any) -> tuple[str, str] | None:
    """``(reason, detail)`` when the Mac can tell from a registration
    alone that its frozen document source cannot resolve it, else None
    (module docstring)."""
    if not isinstance(payload, Mapping):
        return None
    resolution = payload.get("resolution")
    if isinstance(resolution, Mapping) and resolution.get("kind"):
        return None
    source = _map(_map(payload.get("metric")).get("source"))
    if not source or connector_source(payload):
        return None
    ref = _text(source.get("stable_ref"))
    parts = urlsplit(ref)
    host = (parts.hostname or "").lower()
    if parts.scheme.lower() not in {"http", "https"} or not host:
        return PSEUDO_REFERENCE, f"stable_ref {ref[:120]} is not an http(s) URL"
    if any(host == name or host.endswith("." + name) for name in SEARCH_HOSTS) \
            and (parts.path in {"", "/"} or parts.path.startswith("/search")):
        return PSEUDO_REFERENCE, f"stable_ref {ref[:120]} is a search page"
    source_end = max(filter(None, (period_end(source.get("instrument_ref")),
                                   period_end(ref))), default=None)
    horizon = _map(payload.get("horizon"))
    target_end = period_end(horizon.get("label")) or period_end(
        payload.get("thesis"))
    if source_end is not None and target_end is not None \
            and source_end < target_end:
        return PERIOD_MISMATCH, (
            f"the source names a period ending {source_end.isoformat()}, "
            f"the target one ending {target_end.isoformat()}")
    return None


def registration_source_errors(registrations: Any, *, data: Any) -> list[str]:
    """``forecast_source_unresolvable:<index>:<reason>`` per new
    registration whose frozen source cannot resolve it (a cycle after
    SOURCE_WARNING_FROM). A QUALITY warning that keeps the row unless the
    revision is active (admission_policy drops it then)."""
    if not isinstance(registrations, list) or _after(
            data, SOURCE_WARNING_FROM) is None:
        return []
    errors = []
    for index, row in enumerate(registrations):
        issue = source_issue(row)
        if issue is not None:
            errors.append(f"{REGISTRATION_CODE}:{index}:{issue[0]}")
    return errors


def call_names_ref(provenance_row: Mapping[str, Any], stable_ref: Any) -> bool:
    """True when a resolved call's source_refs name ``stable_ref``."""
    wanted = normalized_ref(stable_ref)
    return bool(wanted) and any(
        normalized_ref(ref.get("value")) == wanted
        for ref in provenance_row.get("source_refs") or ()
        if isinstance(ref, Mapping))


def _arguments(call: Mapping[str, Any]) -> Mapping[str, Any]:
    """A call's request arguments, canonical (call.arguments) or semantic."""
    return _map(_map(call.get("call")).get("arguments")) or _map(
        call.get("arguments"))


def _requests(call: Mapping[str, Any], wanted: str) -> bool:
    """True when the call's request names the URL (a read of it, not a
    search result that merely lists it)."""
    return any(isinstance(value, str) and normalized_ref(value) == wanted
               for value in _arguments(call).values())


def _captured(call: Mapping[str, Any], wanted: str) -> bool:
    """True when the call captured an excerpt of the URL's content."""
    sources = [*(_map(call.get("provenance")).get("web_sources") or ()),
               *(call.get("web_sources") or ())]
    return any(isinstance(row, Mapping) and normalized_ref(row.get("url"))
               == wanted and _text(row.get("excerpt")) for row in sources)


def read_error(call: Mapping[str, Any]) -> str | None:
    """The read error a call's recorded result carries: a connector error
    object or HTTP error status, or text that says the read failed (and
    not that it succeeded). None when the result shows no failure."""
    result = call.get("result")
    if isinstance(result, Mapping):
        error = result.get("error") or result.get("error_message")
        if error:
            return str(error)[:MAX_READ_ERROR_CHARS]
        status = result.get("status_code", result.get("status"))
        if type(status) is int and status >= 400:
            return f"HTTP {status}"
        return None
    text = _text(result)
    if text and _READ_ERROR.search(text) and not _READ_OK.search(text):
        return text[:MAX_READ_ERROR_CHARS]
    return None


def failed_read(call: Mapping[str, Any], url: Any) -> str | None:
    """The read error of a call that read ``url`` and failed, else None."""
    wanted = normalized_ref(url)
    if not wanted or not _requests(call, wanted) or _captured(call, wanted):
        return None
    return read_error(call)


def read_succeeded(data: Mapping[str, Any], url: Any) -> bool:
    """True when any call of this run read ``url`` without a read error,
    or captured its content."""
    wanted = normalized_ref(url)
    for descriptor in iter_tool_calls(data):
        call = descriptor["call"]
        if _captured(call, wanted) or (
                _requests(call, wanted) and read_error(call) is None):
            return True
    return False


def row_errors(
    row: Mapping[str, Any], *, index: int, forecast: Mapping[str, Any],
    resolved: tuple[Mapping[str, Any], Mapping[str, Any]] | None,
    data: Mapping[str, Any], cycle_as_of: datetime | None,
) -> list[str]:
    """The host-row checks of a source_invalid forecast_outcomes row (the
    caller checks the forecast id, duplicates, resolver ownership, prior
    outcomes and evidence). ``resolved`` is the cited call
    (tool_provenance.resolve_tool_call)."""
    code = f"{ROW_CODE}:{index}"
    errors = []
    if set(row) != ROW_FIELDS:
        errors.append(f"forecast_outcome_invalid:{index}:fields")
    reason = row.get("source_invalid")
    if reason not in SOURCE_INVALID_REASONS:
        errors.append(f"{code}:reason")
    if connector_source(forecast):
        errors.append(f"{code}:connector_source")
    if resolved is None:
        return [*errors, f"{code}:tool_call"]
    provenance_row, call = resolved
    stable_ref = _map(_map(forecast.get("metric")).get("source")).get(
        "stable_ref")
    if not call_names_ref(provenance_row, stable_ref):
        errors.append(f"{code}:stable_ref")
    mac = source_issue(forecast)
    mac_proven = mac is not None and mac[0] == reason
    if reason in {PERIOD_MISMATCH, PSEUDO_REFERENCE} and not mac_proven:
        errors.append(f"{code}:reason_unverified")
    if reason == URL_UNRETRIEVABLE:
        if mac is not None and mac[0] == PSEUDO_REFERENCE:
            errors.append(f"{code}:reason_unverified")
        if failed_read(call, stable_ref) is None:
            errors.append(f"{code}:no_read_error")
        if read_succeeded(data, stable_ref):
            errors.append(f"{code}:url_read_succeeded")
    attempted = _aware(provenance_row.get("observed_at"))
    target = _aware(_map(forecast.get("horizon")).get("target_at"))
    if attempted is None or (
            cycle_as_of is not None and attempted > cycle_as_of):
        errors.append(f"{code}:observed_at")
    elif not mac_proven and (
            target is None or cycle_as_of is None or attempted < target
            or cycle_as_of < target):
        errors.append(f"{code}:before_target")
    return errors


def declaration_consistent(payload: Mapping[str, Any],
                           forecast: Mapping[str, Any] | None) -> bool:
    """A journaled declaration counts only when it passes the reason
    checks that can be made again from the record and its registration:
    the Mac's own reason, or a url_unretrievable read error recorded at or
    after target_at."""
    if not isinstance(forecast, Mapping) or connector_source(forecast):
        return False
    reason = payload.get("reason")
    mac = source_issue(forecast)
    if reason in {PERIOD_MISMATCH, PSEUDO_REFERENCE}:
        return mac is not None and mac[0] == reason
    attempted = _aware(payload.get("attempted_at"))
    target = _aware(_map(forecast.get("horizon")).get("target_at"))
    return (reason == URL_UNRETRIEVABLE
            and (mac is None or mac[0] != PSEUDO_REFERENCE)
            and bool(_text(payload.get("read_error")))
            and attempted is not None and target is not None
            and attempted >= target)


def declared(records: Sequence[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    """forecast_id -> the payload of its forecast_source_invalid record,
    for each record consistent with its registration in ``records``
    (``declaration_consistent``)."""
    from .forecasts import _forecast_records

    forecasts = {_text(record["payload"].get("forecast_id")): record["payload"]
                 for record in _forecast_records(records)}
    return {
        forecast_id: record["payload"]
        for record in records
        if record.get("record_type") == RECORD_TYPE
        and isinstance(record.get("payload"), Mapping)
        and (forecast_id := _text(record["payload"].get("forecast_id")))
        and declaration_consistent(record["payload"],
                                   forecasts.get(forecast_id))
    }


def payload(
    row: Mapping[str, Any], *, cycle_id: str, forecast: Mapping[str, Any],
    resolved: tuple[Mapping[str, Any], Mapping[str, Any]],
    evidence_record_ids: Sequence[str],
) -> dict[str, Any]:
    provenance_row, call = resolved
    source = dict(_map(_map(forecast.get("metric")).get("source")))
    return {
        "schema_version": 1,
        "cycle_id": cycle_id,
        "forecast_id": _text(row.get("forecast_id")),
        "reason": row.get("source_invalid"),
        "tool_call_id": _text(row.get("tool_call_id")),
        "attempted_at": provenance_row.get("observed_at"),
        "read_error": (failed_read(call, source.get("stable_ref"))
                       if row.get("source_invalid") == URL_UNRETRIEVABLE
                       else None),
        "source": source,
        "evidence": [_text(ref) for ref in row.get("evidence") or ()],
        "evidence_record_ids": list(evidence_record_ids),
    }


def unresolvable_line(item: Mapping[str, Any], now: datetime) -> str | None:
    """NEXT_RUN's words for a forecast_ledger item the source made
    unresolvable, until LISTED_AFTER_DEADLINE after its deadline."""
    reason = item.get("unresolvable_reason")
    if item.get("measurement_status") != "unresolvable" or (
            reason not in SOURCE_INVALID_REASONS):
        return None
    deadline = _aware(item.get("observation_deadline"))
    if deadline is not None and deadline + LISTED_AFTER_DEADLINE < now:
        return None
    return f"{_text(item.get('forecast_id'))} ({reason})"


# ------------------------------------------------- discrimination (synthetic)

def _calls(value: Any):
    if isinstance(value, Mapping):
        if _text(value.get("tool_call_id")):
            yield value
        for item in value.values():
            yield from _calls(item)
    elif isinstance(value, list):
        for item in value:
            yield from _calls(item)


def _refs(call: Mapping[str, Any]) -> list[Any]:
    return [*(call.get("source_refs") or ()),
            *(_map(call.get("provenance")).get("source_refs") or ())]


def discrimination_cases(profile: Path, records: Sequence[Mapping[str, Any]],
                         ) -> list[dict[str, Any]]:
    """ops.cutover_activation SYNTHETIC_CASES: the newest accepted semantic
    candidate whose research read a registered document forecast's frozen
    stable_ref at or after its target, and failed to unless the Mac proves
    the source unusable (cycle-20261030T201127Z-qthesis1's failed read
    of GNRC's), with one source_invalid forecast_outcomes row added for
    that forecast. Admitted at the candidate's own time and journal
    context: off, the row is a malformed outcome (the section dropped with
    warnings); on, it is accepted without them."""
    import json

    from .forecasts import _forecast_records

    forecasts = {_text(r["payload"].get("forecast_id")): r for r in
                 _forecast_records(records)}
    done = set(declared(records)) | {
        _text(_map(r.get("payload")).get("forecast_id")) for r in records
        if r.get("record_type") == "forecast_outcome"}
    started = {
        _text(_map(r.get("payload")).get("cycle_id")):
            _aware(_map(r.get("payload")).get("started_at"))
        for r in records if r.get("record_type") == "cycle_receipt"
        and _map(r.get("payload")).get("status") == "completed"}
    sources = sorted(
        (path for path in (profile / "host_staging" / "accepted_sources").glob(
            "*.semantic-*.json") if not path.name.endswith(".build.json")),
        key=lambda path: path.name, reverse=True)
    for path in sources:
        cycle_id = path.name.split(".semantic-", 1)[0]
        at = started.get(cycle_id)
        if at is None:
            continue
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(value, dict) or value.get("forecast_outcomes"):
            continue
        findings = [row for row in value.get("findings") or ()
                    if isinstance(row, Mapping) and _text(row.get("id"))]
        if not findings:
            continue
        # A forecast only the host can declare (url_unretrievable) first.
        for forecast_id, record in sorted(
                forecasts.items(),
                key=lambda item: source_issue(item[1]["payload"]) is not None):
            forecast = record["payload"]
            created = _aware(record.get("created_at"))
            target = _aware(_map(forecast.get("horizon")).get("target_at"))
            if forecast_id in done or connector_source(forecast) or (
                    created is None or created >= at) or target is None:
                continue
            ref = _map(_map(forecast.get("metric")).get("source")).get(
                "stable_ref")
            issue = source_issue(forecast)
            for call in _calls(value.get("research")):
                observed = _aware(call.get("observed_at") or _map(
                    call.get("provenance")).get("observed_at"))
                if observed is None or observed < target or not \
                        call_names_ref({"source_refs": _refs(call)}, ref):
                    continue
                # What admission accepts: the Mac's own reason, else a
                # failed read of the frozen URL.
                if issue is None and failed_read(call, ref) is None:
                    continue
                finding = next((row for row in findings if any(
                    normalized_ref(item) == normalized_ref(ref)
                    for item in row.get("source_refs") or ())), findings[0])
                semantic = {**value, "forecast_outcomes": [{
                    "forecast_id": forecast_id,
                    "source_invalid": issue[0] if issue else URL_UNRETRIEVABLE,
                    "tool_call_id": _text(call.get("tool_call_id")),
                    "evidence": [f"finding:{_text(finding.get('id'))}"],
                }]}
                return [{
                    "id": f"synthetic:forecast-source-invalid:{forecast_id}",
                    "at": at.isoformat().replace("+00:00", "Z"),
                    "input": f"{cycle_id}.semantic.json",
                    "semantic": semantic,
                }]
    return []


__all__ = [
    "CONNECTOR_TOOLS", "FORECAST_SOURCE_INVALID_EFFECTIVE_AT",
    "PERIOD_MISMATCH", "PSEUDO_REFERENCE", "RECORD_TYPE", "REGISTRATION_CODE",
    "REVISION_ID", "ROW_CODE", "ROW_FIELDS", "SOURCE_INVALID_REASONS",
    "SOURCE_WARNING_FROM", "URL_UNRETRIEVABLE", "call_names_ref",
    "connector_source", "declared", "discrimination_cases",
    "normalized_ref", "payload", "period_end", "registration_source_errors",
    "row_errors", "source_invalid_applies", "source_issue",
    "unresolvable_line",
]
