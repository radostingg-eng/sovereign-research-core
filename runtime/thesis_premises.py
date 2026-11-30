"""Frozen business tests and primary-filing outcomes, separate from prices.

Only adopted kill/upgrade signals enter this ledger. A kill test is confirmed
when its trigger did not occur; an upgrade test is confirmed when it did.
These are conditional decision tests, not probability forecasts. Calibration
reports their outcomes, never an invented probability or Brier score.

The host reads a filing and supplies the observation. The Mac compares the
frozen metric, reporting period, units and threshold. Ambiguity is retained
as unresolvable, never repaired using a successor thesis.
"""
from __future__ import annotations

import json
import math
import operator
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Sequence
from urllib.parse import urlsplit

from .timestamps import effective_as_of, parse_iso_timestamp

FIELD = "thesis_premise_observations"
RECORD_TYPE = "thesis_premise_score"
REVISION_ID = "thesis_premise_observations"
PREMISE_OBSERVATIONS_EFFECTIVE_AT = "2026-11-06T00:00:00Z"
CODE = "thesis_premise_observation_invalid"
AGENT = "runtime-thesis-premises"
STATUSES = ("confirmed", "contradicted", "unresolvable")
_OPS = {"<": operator.lt, "<=": operator.le, ">": operator.gt,
        ">=": operator.ge, "==": operator.eq}
_WORDS = {"below": "<", "under": "<", "above": ">", "over": ">",
          "at least": ">=", "at most": "<="}
_PERIOD = re.compile(
    r"\b(?:FY20\d{2}Q[1-4]|Q[1-4]\s+FY(?:20)?\d{2}|20\d{2}-\d{2}-\d{2})\b",
    re.I)
_TEST = re.compile(
    r"(?P<metric>.+?)\s+(?P<op><=|>=|==|<|>|below|under|above|over|"
    r"at least|at most)\s+(?P<currency>[$€])?(?P<value>-?\d+(?:\.\d+)?)\s*"
    r"(?P<unit>%\s*(?:cc|reported)?|percentage points|"
    r"(?:USD|EUR)(?: billion| million)?|units|B|M|bn)\s*",
    re.I)
_BOOLEAN = re.compile(r"(?P<metric>.+?)\s+==\s+(?P<value>true|false)"
                      r"\s+boolean", re.I)
_PRICE = re.compile(r"\b(?:share price|stock price|strike|target price)\b", re.I)
_ROW_FIELDS = frozenset({
    "premise_id", "metric", "period", "unit", "value", "source",
    "source_kind", "published_at", "observed_at", "tool_call_id",
    "evidence", "unresolvable_reason",
})
UNRESOLVABLE_REASONS = frozenset({
    "not_disclosed", "basis_not_comparable", "filing_unavailable",
})
WRITE_NOTE = (
    "Signals are existing decision tests, not a forecast quota. For a "
    "resolvable signal use '<period>: <metric> <comparison> <number> "
    "<unit>' (e.g. FY2027Q2: Azure growth < 44 % cc), with by unchanged. "
    "One test per signal; name the basis in metric/unit. Kill means avoid "
    "that trigger; upgrade means that condition was reached, not a promised "
    "upgrade. After results read the primary filing and record "
    "thesis_premise_observations using the frozen id, metric, period and "
    "unit. A boolean test uses '<period>: <metric> == true boolean'. "
    "Do not rewrite old tests or make forecasts to fill a sample."
)


def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _text(value: Any) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _aware(value: Any) -> datetime | None:
    parsed = parse_iso_timestamp(value) if isinstance(value, str) else None
    return parsed.astimezone(timezone.utc) if parsed is not None \
        and parsed.tzinfo is not None else None


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _period(value: str) -> str:
    value = value.upper()
    match = re.fullmatch(r"Q([1-4])\s+FY((?:20)?\d{2})", value)
    if match:
        year = match[2] if len(match[2]) == 4 else "20" + match[2]
        return f"FY{year}Q{match[1]}"
    return value


def _unit(value: Any) -> str:
    return _text(value).casefold()


def freeze(content: Mapping[str, Any], version_id: str,
           written_at: str) -> list[dict[str, Any]]:
    """Derive only from the immutable adoption content, never a new view."""
    rows = []
    for kind in ("kill", "upgrade"):
        for index, signal in enumerate(content.get(f"{kind}_signals") or ()):
            signal = _map(signal)
            original = _text(signal.get("signal"))
            context = _PERIOD.search(original)
            # Compound OR kills are separately falsifiable survival tests.
            # Compound upgrades stay ambiguous: an OR is not two promises.
            parts = re.split(r",?\s+or\s+", original, flags=re.I) \
                if kind == "kill" else [original]
            for part_index, part in enumerate(parts):
                clean = re.sub(r"\([^()]*\)", "", part).strip()
                periods = list(_PERIOD.finditer(clean))
                period = _period(periods[0][0] if periods else
                                 context[0] if context else "")
                if periods:
                    clean = _PERIOD.sub("", clean).strip(" :")
                    clean = re.sub(r"\s+at\s*$", "", clean, flags=re.I)
                clean = re.sub(r"^(?:results|10-Q|10-K):\s*", "", clean,
                               flags=re.I)
                clean = re.sub(r"^(?:a|an)\s+", "", clean, flags=re.I)
                match = _TEST.fullmatch(clean)
                boolean = _BOOLEAN.fullmatch(clean)
                unit = _unit(match["unit"]) if match else "boolean"
                if match and match["currency"]:
                    magnitude = {"b": "billion", "bn": "billion",
                                 "m": "million"}.get(unit)
                    unit = ("USD" if match["currency"] == "$" else "EUR") \
                        + " " + (magnitude or "")
                reason = None
                by = _text(signal.get("by"))
                deadline = _aware(by + "T21:00:00Z")
                written = _aware(written_at)
                if deadline is None or written is None or deadline <= written:
                    reason = "not_a_future_dated_premise_at_adoption"
                elif by >= _text(content.get("horizon")):
                    reason = "horizon_test_not_near_term"
                elif not period or len(periods) > 1:
                    reason = "reporting_period_not_unambiguous"
                elif (match is None and boolean is None) or _PRICE.search(clean) \
                        or (match and match["currency"] and unit.endswith(" ")) \
                        or (match and not match["currency"] and unit in ("b", "m", "bn")):
                    reason = "business_metric_threshold_or_basis_not_unambiguous"
                row = {
                    "premise_id": f"{version_id}:{kind}:{index}:{part_index}",
                    "version_id": version_id, "signal_kind": kind,
                    "signal": original, "test_text": part, "by": by,
                    "frozen_at": written_at, "period": period,
                }
                if reason:
                    row["unresolvable_reason"] = reason
                else:
                    parsed = match or boolean
                    row.update(
                        metric=parsed["metric"].strip(),
                        comparison=(_WORDS.get(match["op"].lower(), match["op"])
                                    if match else "=="),
                        threshold=(float(match["value"]) if match else
                                   boolean["value"].lower() == "true"),
                        unit=_unit(unit),
                        expected_trigger=(kind == "upgrade"))
                rows.append(row)
    return rows


def premises(records: Sequence[Any]) -> list[dict[str, Any]]:
    from .theses import version_records

    rows = []
    for record in version_records(records):
        version = _map(record.get("payload"))
        # Older versions are reconstructed from their original journal
        # signals, not backfilled with today's thresholds or beliefs.
        frozen = version.get("premises")
        if not isinstance(frozen, list):
            frozen = freeze(version, _text(version.get("version_id")),
                            _text(version.get("written_at")))
        for row in frozen:
            rows.append({**row, "symbol": version.get("symbol")})
    return rows


def due_at(premise: Mapping[str, Any], records: Sequence[Any], *,
           calendar: Mapping[str, Any] | None = None,
           exact_event_only: bool = False) -> datetime | None:
    from .theses import effective_results, results_calendar

    deadline = _aware(_text(premise.get("by")) + "T21:00:00Z")
    written = _aware(premise.get("frozen_at"))
    if deadline is None or written is None or deadline <= written \
            or premise.get("unresolvable_reason") == "horizon_test_not_near_term":
        return None
    # A dated signal's reporting event can precede its review deadline.
    # Match a stated period end exactly; otherwise only that deadline's
    # results week, never an unrelated earlier quarter.
    if calendar is None:
        calendar = results_calendar(records)
    results = effective_results(calendar.get(premise.get("symbol"), ()),
                                datetime.max.replace(tzinfo=timezone.utc))
    matching = [
        result.at for result in results if written < result.at
        and (not exact_event_only or result.exact)
        and (result.period == premise.get("period")
             or ((not result.period or not re.fullmatch(
                     r"20\d{2}-\d{2}-\d{2}", _text(premise.get("period"))))
                 and abs(deadline - result.at) <= timedelta(days=7)))]
    return min(matching, default=deadline)


def applies(data: Mapping[str, Any]) -> bool:
    from .cutover_activation import revision_active

    now = _aware(effective_as_of(data))
    eligible = _aware(PREMISE_OBSERVATIONS_EFFECTIVE_AT)
    return bool(now and eligible and now >= eligible and revision_active(
        REVISION_ID, now, PREMISE_OBSERVATIONS_EFFECTIVE_AT))


def _scores(records: Sequence[Any]) -> list[Mapping[str, Any]]:
    return [_map(record.get("payload")) for record in records
            if isinstance(record, Mapping)
            and record.get("record_type") == RECORD_TYPE]


def _issuer_hosts(records: Sequence[Any], symbol: str) -> set[str]:
    from .results_calendar import load_sources

    source = _map(load_sources().get(symbol))
    hosts = set(source.get("ir_domains") or ())
    for ref in [source.get("ir_calendar_url"), *[
            _map(event).get("ref") for event in source.get("confirmed_events") or ()]]:
        host = urlsplit(_text(ref)).hostname
        if host:
            hosts.add(host)
    for record in records:
        payload = _map(_map(record).get("payload"))
        if _map(record).get("record_type") != "results_calendar" \
                or payload.get("symbol") != symbol:
            continue
        for entry in [*(payload.get("reported") or ()),
                      *(payload.get("scheduled") or ())]:
            entry = _map(entry)
            if entry.get("source") == "ir_calendar":
                host = urlsplit(_text(entry.get("ref"))).hostname
                if host:
                    hosts.add(host)
    return hosts


def _sec_accessions(records: Sequence[Any], symbol: str) -> set[str]:
    refs = set()
    for record in records:
        payload = _map(_map(record).get("payload"))
        if _map(record).get("record_type") == "results_calendar" \
                and payload.get("symbol") == symbol:
            for entry in payload.get("reported") or ():
                ref = _text(_map(entry).get("ref"))
                if re.fullmatch(r"\d{10}-\d{2}-\d{6}", ref):
                    refs.add(ref.replace("-", ""))
    return refs


def observation_problem(row: Any, premise: Mapping[str, Any],
                        data: Mapping[str, Any], records: Sequence[Any]
                        ) -> str | None:
    from .forecast_sources import _requests, normalized_ref, read_error
    from .results_calendar import _host_matches
    from .theses import private_text
    from .tool_artifacts import iter_tool_calls

    if not isinstance(row, Mapping) or set(row) - _ROW_FIELDS:
        return "fields"
    if premise.get("unresolvable_reason"):
        return "frozen_test_unresolvable"
    now = _aware(effective_as_of(data))
    target = due_at(premise, records)
    if not now or not target or now < target:
        return "before_event"
    if row.get("metric") != premise.get("metric") \
            or row.get("period") != premise.get("period") \
            or _unit(row.get("unit")) != premise.get("unit"):
        return "metric_period_or_basis_mismatch"
    reason = row.get("unresolvable_reason")
    if reason is not None:
        if reason not in UNRESOLVABLE_REASONS or row.get("value") is not None:
            return "unresolvable_reason_or_value"
    elif premise.get("unit") == "boolean" and not isinstance(row.get("value"), bool):
        return "boolean_value_required"
    elif premise.get("unit") != "boolean" and _number(row.get("value")) is None:
        return "finite_value_required"
    published, observed = (_aware(row.get(key)) for key in (
        "published_at", "observed_at"))
    if not published or not observed or published.date() < target.date() \
            or not published <= observed <= now:
        return "filing_timestamps"
    ref = _text(row.get("source"))
    url = urlsplit(ref)
    if url.scheme not in ("http", "https") or not url.hostname:
        return "primary_filing_source"
    if row.get("source_kind") == "sec_filing":
        if url.hostname not in ("sec.gov", "www.sec.gov") \
                or not url.path.startswith("/Archives/edgar/data/"):
            return "primary_filing_source"
        if not set(url.path.split("/")) & _sec_accessions(
                records, premise["symbol"]):
            return "filing_not_in_symbols_results"
    elif row.get("source_kind") == "issuer_filing":
        if not any(_host_matches(url.hostname, host) for host in _issuer_hosts(
                records, premise["symbol"])):
            return "issuer_not_in_results_calendar"
    else:
        return "primary_filing_source"
    evidence = _text(row.get("evidence"))
    if not evidence or private_text(evidence, company_figures=True):
        return "public_filing_excerpt_required"
    calls = [_map(wrapper.get("call")) for wrapper in iter_tool_calls(data)]
    call = next((call for call in calls if call.get("tool_call_id")
                 == row.get("tool_call_id")), None)
    if call is None or not _requests(call, normalized_ref(ref)):
        return "filing_read_unbound"
    call_at = _aware(call.get("observed_at") or _map(
        call.get("provenance")).get("observed_at"))
    if not call_at or not published <= call_at <= now or call_at != observed:
        return "filing_read_time"
    error = read_error(call)
    if reason == "filing_unavailable":
        if not error:
            return "filing_read_did_not_fail"
    elif error:
        return "filing_read_failed"
    if reason != "filing_unavailable":
        captured = json.dumps(call.get("result"), ensure_ascii=False)
        captured += json.dumps(call.get("provenance"), ensure_ascii=False)
        captured += json.dumps(call.get("web_sources"), ensure_ascii=False)
        if evidence not in captured:
            return "excerpt_not_in_filing_read"
        if reason is None and premise.get("unit") != "boolean":
            numbers = [float(value) for value in re.findall(
                r"(?<![\w.])-?\d+(?:\.\d+)?(?![\w.])", evidence)]
            if _number(row.get("value")) not in numbers:
                return "value_not_in_excerpt"
    return None


def errors(data: Mapping[str, Any], records: Sequence[Any] | None) -> list[str]:
    if FIELD not in data:
        return []
    if not applies(data):
        return [f"{CODE}:inactive"]
    rows = data.get(FIELD)
    if not isinstance(rows, list):
        return [f"{CODE}:not_list"]
    records = records or ()
    known = {row["premise_id"]: row for row in premises(records)}
    done = {row.get("premise_id") for row in _scores(records)}
    found = set()
    problems = []
    for index, row in enumerate(rows):
        identity = _map(row).get("premise_id")
        if not isinstance(identity, str) or identity not in known:
            reason = "unknown_frozen_premise"
        elif identity in found:
            reason = "duplicate"
        elif identity in done:
            # A retry never rewrites a retained outcome, including a miss.
            reason = "already_scored"
        else:
            reason = observation_problem(row, known[identity], data, records)
        if isinstance(identity, str):
            found.add(identity)
        if reason:
            problems.append(f"{CODE}:{index}:{reason}")
    return problems


def quarantine(data: dict[str, Any], parts: list[str], drop: Any) -> str | None:
    if len(parts) > 1 and parts[1].isdigit():
        index = int(parts[1])
        if drop(data.get(FIELD), index):
            return f"{FIELD}.{index}"
    elif FIELD in data:
        del data[FIELD]
        return FIELD
    return None


def compare(premise: Mapping[str, Any], observation: Mapping[str, Any]
            ) -> tuple[str, str]:
    if reason := premise.get("unresolvable_reason") \
            or observation.get("unresolvable_reason"):
        return "unresolvable", str(reason)
    if observation.get("metric") != premise.get("metric") \
            or observation.get("period") != premise.get("period") \
            or _unit(observation.get("unit")) != premise.get("unit"):
        return "unresolvable", "metric_period_or_basis_mismatch"
    if premise.get("unit") == "boolean":
        value, threshold = (observation.get("value"), premise.get("threshold"))
        if not isinstance(value, bool) or not isinstance(threshold, bool):
            return "unresolvable", "boolean_value_required"
    else:
        value = _number(observation.get("value"))
        threshold = _number(premise.get("threshold"))
    comparator = _OPS.get(premise.get("comparison"))
    if value is None or threshold is None or comparator is None:
        return "unresolvable", "finite_comparable_value_required"
    trigger = comparator(value, threshold)
    status = "confirmed" if trigger == premise.get("expected_trigger") \
        else "contradicted"
    return status, ("kill trigger occurred" if trigger else
                    "kill trigger did not occur") if premise["signal_kind"] \
        == "kill" else ("upgrade condition reached" if trigger else
                       "upgrade condition not reached")


def _append(journal: Any, premise: Mapping[str, Any],
            observation: Mapping[str, Any], *, now: datetime,
            cycle_id: str | None = None) -> str:
    status, reason = compare(premise, observation)
    identity = "thesis-premise-score:" + premise["premise_id"]
    journal.append_idempotent(
        record_id=identity, record_type=RECORD_TYPE, agent=AGENT,
        payload={"schema_version": 1, "premise_id": premise["premise_id"],
                 "version_id": premise["version_id"], "symbol": premise["symbol"],
                 "premise": dict(premise), "observation": dict(observation),
                 "status": status, "reason": reason, "cycle_id": cycle_id,
                 "scored_at": now.isoformat()})
    return identity


def persist(data: Mapping[str, Any], journal: Any,
            receipt: Mapping[str, Any]) -> int:
    records = journal.read()
    if FIELD not in data or errors(data, records):
        return 0
    known = {row["premise_id"]: row for row in premises(records)}
    now = _aware(effective_as_of(data))
    for row in data[FIELD]:
        _append(journal, known[row["premise_id"]], row, now=now,
                cycle_id=_text(receipt.get("cycle_id")))
    return len(data[FIELD])


def run_unresolvable(journal: Any, *, now: datetime) -> list[str]:
    """Only a timed results event may advance the original scoring deadline."""
    from .theses import results_calendar

    records = journal.read()
    calendar = results_calendar(records)
    done = {row.get("premise_id") for row in _scores(records)}
    return [_append(journal, row, {}, now=now) for row in premises(records)
            if row["premise_id"] not in done and row.get("unresolvable_reason")
            and (target := due_at(
                row, records, calendar=calendar, exact_event_only=True)) is not None
            and target <= now]


def due(records: Sequence[Any], *, now: datetime) -> list[dict[str, Any]]:
    from .theses import results_calendar

    calendar = results_calendar(records)
    done = {row.get("premise_id") for row in _scores(records)}
    rows = []
    for row in premises(records):
        target = due_at(row, records, calendar=calendar)
        if row["premise_id"] in done or target is None or target > now:
            continue
        rows.append({
            "premise_id": row["premise_id"], "symbol": row["symbol"],
            "version_id": row["version_id"],
            "results_date": target.date().isoformat(),
            "line": f"{row['symbol']} {row['version_id']}: premises due for "
                    f"scoring after {target.date().isoformat()}: "
                    f"{row['test_text']} (by {row['by']}); "
                    + (f"unresolvable: {row['unresolvable_reason']}"
                       if row.get("unresolvable_reason") else
                       "read the primary filing; preserve misses"),
            **{key: row[key] for key in ("metric", "period", "unit") if key in row},
        })
    return rows


def due_lines(rows: Sequence[Mapping[str, Any]]) -> list[str]:
    events = dict.fromkeys((row["symbol"], row["version_id"], row["results_date"])
                           for row in rows)
    return [
        f"{symbol} {version}: premises due for scoring after {day}; "
        "frozen tests in FEEDBACK theses.premise_outcomes.due; "
        "read the primary filing and keep misses"
        for symbol, version, day in events]


def calibration(records: Sequence[Any]) -> dict[str, Any]:
    scores = _scores(records)
    counts = {status: sum(row.get("status") == status for row in scores)
              for status in STATUSES}
    resolved = counts["confirmed"] + counts["contradicted"]
    return {
        **counts, "resolved": resolved,
        "confirmation_rate": counts["confirmed"] / resolved if resolved else None,
        "what_this_means": "Conditional business tests, not probability "
        "forecasts. Contradicted kills are thesis survival misses; absent "
        "upgrades mean the condition was not reached. Unresolvable tests "
        "stay visible outside the resolved denominator. No price outcomes "
        "or invented probabilities enter this calibration.",
    }


def audit(records: Sequence[Any], *, now: datetime) -> dict[str, Any]:
    """DQ20 checks frozen tests, recomputation and complete event groups."""
    from .theses import effective_results, results_calendar

    known = {row["premise_id"]: row for row in premises(records)}
    calendar = results_calendar(records)
    scores = {}
    invalid = []
    for score in _scores(records):
        identity = score.get("premise_id")
        frozen = known.get(identity) if isinstance(identity, str) else None
        expected = compare(frozen, _map(score.get("observation"))) \
            if frozen else None
        scored = _aware(score.get("scored_at"))
        target = due_at(frozen, records, calendar=calendar) if frozen else None
        if not frozen or score.get("premise") != frozen \
                or score.get("version_id") != frozen["version_id"] \
                or expected != (score.get("status"), score.get("reason")) \
                or not scored or not target or not target <= scored <= now \
                or identity in scores:
            invalid.append(str(identity or "unknown premise"))
        else:
            scores[identity] = score
    groups = {}
    for identity, frozen in known.items():
        target = due_at(frozen, records, calendar=calendar)
        if target is None or target > now:
            continue
        # A deadline alone is not evidence of an earnings event.
        if not any(result.at == target for result in effective_results(
                calendar.get(frozen["symbol"], ()), now)):
            continue
        key = (frozen["version_id"], target)
        groups.setdefault(key, []).append(identity)
    closed = [
        key for key, ids in groups.items()
        if all(identity in scores for identity in ids)]
    complete = [key for key in closed
                if any(scores[identity]["status"] != "unresolvable"
                       for identity in groups[key])]
    return {
        "scored_theses": len({key[0] for key in complete}),
        "complete_events": len(complete),
        "pending_events": len(groups) - len(closed),
        "unresolvable_events": len(closed) - len(complete),
        "invalid": invalid, **calibration(records),
    }


def summarise(records: Sequence[Any], *, now: datetime) -> dict[str, Any]:
    scores = _scores(records)
    return {
        "count": len(scores), "due": due(records, now=now),
        "recent": [{
            "premise_id": row.get("premise_id"),
            "line": f"{row.get('symbol')} {row.get('version_id')} "
                    f"{row.get('status')}: {row.get('reason')}",
        } for row in scores[-5:][::-1]],
        "calibration": calibration(records), "guidance": WRITE_NOTE,
        "observation_shape": {
            "premise_id": "<frozen id>", "metric": "<frozen metric>",
            "period": "<frozen period>", "unit": "<frozen unit>",
            "value": "<observed number/boolean, or null if unresolvable>",
            "source": "<primary filing URL>",
            "source_kind": "sec_filing | issuer_filing",
            "published_at": "<filing publication timestamp>",
            "observed_at": "<this run's read timestamp>",
            "tool_call_id": "<this run's read id>",
            "evidence": "<public excerpt supporting value or missing metric>",
            "unresolvable_reason": "<optional: not_disclosed | "
            "basis_not_comparable | filing_unavailable>",
        },
        "eligible_at": PREMISE_OBSERVATIONS_EFFECTIVE_AT,
    }


def discrimination_cases(_profile, _records) -> list[dict[str, Any]]:
    """A valid synthetic filing read survives only with the revision on."""
    from .test_account_data_cutover import clean

    at = "2026-09-17T16:00:00Z"
    value = clean()
    version = {
        "symbol": "EXM", "version": 1, "version_id": "thesis:EXM:v1",
        "written_at": "2026-09-10T12:00:00Z", "horizon": "2029-01-19",
        "kill_signals": [{"signal": "2026-06-30: Cloud growth < 25 % cc",
                          "by": "2026-09-16"}],
    }
    ref = "https://www.sec.gov/Archives/edgar/data/999999/000099999926000001/example.htm"
    excerpt = "Cloud growth in constant currency was 20% for the quarter."
    observed = "2026-09-17T15:59:00Z"
    value["research"][0]["tool_calls"].append({
        "tool_call_id": "premise-filing-read", "kind": "external_search",
        "tool": "web.open", "action": "web.open",
        "arguments": {"url": ref}, "result": excerpt,
        "capture_origin": "host_summary", "observed_at": observed,
        "source_refs": [{"kind": "url", "value": ref}],
        "web_sources": [{"url": ref, "title": "Synthetic quarterly filing",
                         "published_at": "2026-09-16T21:00:00Z",
                         "retrieved_at": observed, "excerpt": excerpt}],
        "redactions": [], "request_redactions": [],
    })
    value[FIELD] = [{
        "premise_id": "thesis:EXM:v1:kill:0:0", "metric": "Cloud growth",
        "period": "2026-06-30", "unit": "% cc", "value": 20,
        "source": ref, "source_kind": "sec_filing",
        "published_at": "2026-09-16T21:00:00Z", "observed_at": observed,
        "tool_call_id": "premise-filing-read", "evidence": excerpt,
    }]
    records = [{
        "record_id": "thesis-version:EXM:v1", "record_type": "thesis_version",
        "payload": version, "created_at": version["written_at"],
    }, {
        "record_id": "results-calendar:EXM:1", "record_type": "results_calendar",
        "payload": {
            "symbol": "EXM", "reported": [{
                "source": "sec_8k", "date": "2026-09-16",
                "at": "2026-09-16T21:00:00Z", "period": "2026-06-30",
                "ref": "0000999999-26-000001"}]},
        "created_at": "2026-09-16T21:00:00Z",
    }]
    return [{"id": "synthetic:thesis-premise-observation", "at": at,
             "input": f"{value['cycle_id']}.semantic.json",
             "semantic": value, "records": records}]
