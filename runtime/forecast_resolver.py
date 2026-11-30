"""Mac-side SEC XBRL forecast resolver (#416 Phase 2a).

Scores only forecasts registered with ``resolution.kind == "sec_xbrl"``: an
exact CIK, us-gaap concept, USD unit, divisor, duration period, original
form type and the prior-period baseline fact the host cited. Nothing is
inferred: no substitute feed, no fiscal-label-to-date mapping, no concept
guessing. Selection is deterministic over the SEC companyconcept response:
facts under ``units["USD"]`` with exactly the frozen start and end, an
original form from the contract (never ``/A``), the earliest ``filed`` date,
identical (accn, val) duplicates collapsed.

Terminal, unscored statuses (never a miss):

* ``ambiguous``: more than one distinct (accn, val) among the earliest-filed
  candidates.
* ``baseline_unverified``: the cited baseline fact is absent from the same
  response.
* ``filed_before_registration``: the selected fact was filed on or before
  the registration date.
* ``public_before_registration``: an 8-K with item 2.02 (results of
  operations) was accepted after the period end and at or before the
  registration time, per the SEC submissions index.
* ``source_not_found``: SEC answers HTTP 404 for the companyconcept URL.
* ``no_matching_fact``: still no matching fact 120 days after
  target_at + observation window (for example a 10-Q contract for a fiscal
  fourth quarter that only a 10-K reports).

No matching fact before that is pending (nothing recorded, retried next
pass). Any other network or HTTP failure, including a failed submissions
check, is a retryable source failure: the forecast is not scored and the
executor pass continues. A forecast is never scored without the submissions
check.

Each terminal outcome is one append-only ``forecast_outcome`` record (the
same record id the host path uses, so there is exactly one authoritative
outcome per forecast) citing the canonical raw responses, stored
content-addressed under ``tool_artifacts/sha256``. A late filing still
resolves; ``lateness_seconds`` records it because the forecast is about the
value, not the timing.

Each pass fetches at most ``MAX_FETCHES_PER_PASS`` companyconcept documents
and as many submissions documents. Retryable forecasts never leave the
eligible set, so the start of the window rotates with the pass hour: over
ceil(n / MAX_FETCHES_PER_PASS) consecutive hourly passes every eligible
concept is attempted, and a permanently failing one cannot starve the rest.

This runs once per executor pass from ``run_host_cycle.main`` and never
during admission, re-admission or history replay, which read the persisted
records and artifacts only. ``SOVEREIGN_FORECAST_RESOLVER=0`` disables it;
by default only the local primary executor runs it.

    python -m runtime.forecast_resolver [--journal audit/host-cycle.jsonl]
        [--fetch]

The CLI is read-only: it lists eligible forecasts and, with ``--fetch``,
previews what each would resolve to without writing anything.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import urllib.error
import urllib.request
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .audit_store import AuditJournal
from .forecast_outcomes import (
    RESOLVER_AGENT,
    RESOLVER_OUTCOME_SCHEMA_VERSION,
    RESOLVER_PROVENANCE,
    SEC_XBRL_RESOLVER_STRATUM,
    _resolve_outcome,
)
from .forecasts import (
    RESOLUTION_KIND_SEC_XBRL,
    RESOLVER_UNRESOLVABLE_STATUSES,
    _aware_timestamp,
    _forecast_records,
    _ordered_records,
    _text,
    forecast_observation_deadline,
    forecast_resolution,
    iso_date,
)
from .tool_artifacts import (
    MAX_ARTIFACT_BYTES,
    canonical_json_bytes,
    content_sha256,
    materialize_artifacts,
    profile_namespace,
    profile_root_for_journal,
)

RESOLVER_ENV = "SOVEREIGN_FORECAST_RESOLVER"
USER_AGENT_ENV = "SOVEREIGN_SEC_USER_AGENT"
DEFAULT_USER_AGENT = (
    "SovereignResearch research-bot contact via repository owner"
)
SEC_COMPANYCONCEPT_URL = (
    "https://data.sec.gov/api/xbrl/companyconcept/"
    "CIK{cik}/{taxonomy}/{concept}.json"
)
SEC_SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
MAX_FETCHES_PER_PASS = 5
FETCH_TIMEOUT_SECONDS = 15
MAX_CONFLICTING_FACTS = 4
NO_MATCHING_FACT_GRACE = timedelta(days=120)
ROTATION_SLOT_SECONDS = 3600
EARNINGS_RELEASE_ITEM = "2.02"
_SUBMISSION_COLUMNS = (
    "accessionNumber",
    "form",
    "items",
    "acceptanceDateTime",
    "filingDate",
)
_DISABLED_VALUES = frozenset({"0", "false", "off", "no", "disabled"})
_ENABLED_VALUES = frozenset({"1", "true", "on", "yes", "enabled"})
_IDENTITY_FIELDS = (
    "forecast_id",
    "provenance",
    "status",
    "selected_fact",
    "conflicting_facts",
    "baseline_fact_verified",
    "public_disclosure",
    "divisor",
    "observed_value",
    "resolved_outcome",
    "lateness_seconds",
)

Fetch = Callable[[str], bytes]


class ResolverSourceError(Exception):
    """Retryable: the source could not be read this pass. Never a miss."""


class ResolverSourceNotFound(ResolverSourceError):
    """SEC answered 404: the document the contract names does not exist."""


class ResolverConflict(ValueError):
    """A different authoritative outcome exists; nothing was written."""


def resolver_enabled(
    executor_origin: str | None,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Off under replay/tests (env ``0``) and for every runner except the
    local primary executor unless explicitly enabled."""
    value = _text((environ if environ is not None else os.environ).get(
        RESOLVER_ENV,
    )).casefold()
    if value in _DISABLED_VALUES:
        return False
    if value in _ENABLED_VALUES:
        return True
    return executor_origin == "local_primary"


def companyconcept_url(resolution: Mapping[str, Any]) -> str:
    return SEC_COMPANYCONCEPT_URL.format(
        cik=resolution["cik"],
        taxonomy=resolution["taxonomy"],
        concept=resolution["concept"],
    )


def submissions_url(resolution: Mapping[str, Any]) -> str:
    return SEC_SUBMISSIONS_URL.format(cik=resolution["cik"])


def fetch_sec_document(
    url: str,
    *,
    timeout: float = FETCH_TIMEOUT_SECONDS,
    user_agent: str | None = None,
) -> bytes:
    """GET one SEC JSON document. SEC requires a declared User-Agent. HTTP
    404 raises ResolverSourceNotFound; every other failure is a retryable
    ResolverSourceError."""
    agent = (
        user_agent
        or _text(os.environ.get(USER_AGENT_ENV))
        or DEFAULT_USER_AGENT
    )
    request = urllib.request.Request(
        url,
        headers={"User-Agent": agent, "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read(MAX_ARTIFACT_BYTES + 1)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            raise ResolverSourceNotFound("http_404") from None
        raise ResolverSourceError(f"http_{error.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise ResolverSourceError(
            f"network_{type(error).__name__}"
        ) from None
    if len(body) > MAX_ARTIFACT_BYTES:
        raise ResolverSourceError("response_too_large")
    return body


def _parse_json(body: bytes) -> tuple[Mapping[str, Any], bytes]:
    try:
        parsed = json.loads(body)
    except (UnicodeDecodeError, ValueError):
        raise ResolverSourceError("response_not_json") from None
    if not isinstance(parsed, Mapping):
        raise ResolverSourceError("response_shape")
    try:
        content = canonical_json_bytes(parsed)
    except (TypeError, ValueError):
        raise ResolverSourceError("response_not_canonical_json") from None
    if len(content) > MAX_ARTIFACT_BYTES:
        raise ResolverSourceError("response_too_large")
    return parsed, content


def parse_companyconcept(
    body: bytes,
    resolution: Mapping[str, Any],
) -> tuple[Mapping[str, Any], bytes]:
    """The parsed response and its canonical bytes, or a source error when
    the body is not the companyconcept document the contract names."""
    parsed, content = _parse_json(body)
    if not isinstance(parsed.get("units"), Mapping):
        raise ResolverSourceError("response_shape")
    cik = parsed.get("cik")
    if (
        type(cik) is not int
        or cik != int(resolution["cik"])
        or parsed.get("taxonomy") != resolution["taxonomy"]
        or parsed.get("tag") != resolution["concept"]
    ):
        raise ResolverSourceError("response_identity")
    return parsed, content


def parse_submissions(
    body: bytes,
    resolution: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], bytes]:
    """The ``filings.recent`` rows and canonical bytes of one SEC
    submissions document for the contract's CIK."""
    parsed, content = _parse_json(body)
    cik = parsed.get("cik")
    try:
        same_cik = (
            not isinstance(cik, bool)
            and int(str(cik)) == int(resolution["cik"])
        )
    except ValueError:
        same_cik = False
    if not same_cik:
        raise ResolverSourceError("submissions_identity")
    filings = parsed.get("filings")
    recent = filings.get("recent") if isinstance(filings, Mapping) else None
    if not isinstance(recent, Mapping):
        raise ResolverSourceError("submissions_shape")
    columns = [recent.get(name) for name in _SUBMISSION_COLUMNS]
    if (
        any(not isinstance(column, list) for column in columns)
        or len({len(column) for column in columns}) != 1
    ):
        raise ResolverSourceError("submissions_shape")
    rows = [
        dict(zip(_SUBMISSION_COLUMNS, values))
        for values in zip(*columns)
    ]
    return rows, content


def _finite(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _unit_facts(
    response: Mapping[str, Any],
    resolution: Mapping[str, Any],
) -> list[Mapping[str, Any]]:
    facts = response["units"].get(resolution["unit"])
    return [
        fact for fact in facts or ()
        if isinstance(fact, Mapping)
    ] if isinstance(facts, list) else []


def _fact_view(fact: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: fact.get(key)
        for key in (
            "accn", "filed", "form", "fy", "fp", "frame",
            "start", "end", "val",
        )
    }


def verify_baseline_fact(
    response: Mapping[str, Any],
    resolution: Mapping[str, Any],
) -> bool:
    baseline = resolution["baseline_fact"]
    return any(
        fact.get("accn") == baseline["accn"]
        and fact.get("start") == baseline["start"]
        and fact.get("end") == baseline["end"]
        and _finite(fact.get("val"))
        and fact.get("val") == baseline["value"]
        for fact in _unit_facts(response, resolution)
    )


def select_period_fact(
    response: Mapping[str, Any],
    resolution: Mapping[str, Any],
) -> tuple[str, dict[str, Any] | None, list[dict[str, Any]]]:
    """(status, selected fact, conflicting facts) for the frozen period."""
    period = resolution["period"]
    forms = set(resolution["forms"])
    candidates = []
    for fact in _unit_facts(response, resolution):
        form = fact.get("form")
        filed = iso_date(fact.get("filed"))
        if (
            not isinstance(form, str)
            or "/A" in form.upper()
            or form not in forms
            or fact.get("start") != period["start"]
            or fact.get("end") != period["end"]
            or not _finite(fact.get("val"))
            or not isinstance(fact.get("accn"), str)
            or filed is None
        ):
            continue
        candidates.append((filed, fact))
    if not candidates:
        return "pending", None, []
    earliest = min(filed for filed, _fact in candidates)
    distinct: dict[tuple[str, Any], Mapping[str, Any]] = {}
    for filed, fact in candidates:
        if filed == earliest:
            distinct.setdefault((fact["accn"], fact["val"]), fact)
    if len(distinct) > 1:
        conflicting = [
            _fact_view(distinct[key])
            for key in sorted(distinct, key=lambda key: (key[0], key[1]))
        ]
        return "ambiguous", None, conflicting[:MAX_CONFLICTING_FACTS]
    return "resolved", _fact_view(next(iter(distinct.values()))), []


def _registered_at(forecast: Mapping[str, Any]) -> datetime | None:
    registered = _aware_timestamp(forecast.get("registered_at"))
    return registered.astimezone(timezone.utc) if registered else None


def _filed_by_registration(
    forecast: Mapping[str, Any],
    fact: Mapping[str, Any],
) -> bool:
    """A date-only filing on the registration day may precede it, so the
    same day counts as already public."""
    registered = _registered_at(forecast)
    filed = iso_date(fact.get("filed"))
    return (
        registered is not None
        and filed is not None
        and filed <= registered.date()
    )


def submissions_cover(
    rows: Sequence[Mapping[str, Any]],
    period_end: date,
) -> bool:
    """``filings.recent`` lists the newest filings; it covers every filing
    after the period end only when its oldest filing is on or before it."""
    dates = [
        filed for row in rows
        if (filed := iso_date(row.get("filingDate"))) is not None
    ]
    return bool(dates) and min(dates) <= period_end


def public_results_disclosure(
    rows: Sequence[Mapping[str, Any]],
    *,
    period_end: date,
    registered: datetime,
) -> dict[str, Any] | None:
    """The earliest 8-K item 2.02 (results of operations) accepted after the
    period end and at or before the registration time, if any."""
    found = []
    for row in rows:
        form = _text(row.get("form")).upper()
        items = {item.strip() for item in _text(row.get("items")).split(",")}
        if not form.startswith("8-K") or EARNINGS_RELEASE_ITEM not in items:
            continue
        accepted = _aware_timestamp(row.get("acceptanceDateTime"))
        if accepted is not None:
            accepted = accepted.astimezone(timezone.utc)
            public = (
                accepted.date() > period_end and accepted <= registered
            )
            order = accepted
        else:
            filed = iso_date(row.get("filingDate"))
            if filed is None:
                continue
            public = period_end < filed <= registered.date()
            order = datetime.combine(filed, time(0), tzinfo=timezone.utc)
        if public:
            found.append((order, {
                key: row.get(key) for key in _SUBMISSION_COLUMNS
            }))
    if not found:
        return None
    return min(found, key=lambda pair: pair[0])[1]


def _format_utc(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _artifact(content: bytes, namespace: str) -> dict[str, Any]:
    digest = content_sha256(content)
    return {
        "content": content,
        "artifact_path": (
            Path("tool_artifacts") / "sha256" / digest[:2] / f"{digest}.json"
        ),
        "artifact_ref": (
            f"profile://{namespace}/tool-artifacts/sha256/"
            f"{digest[:2]}/{digest}.json"
        ),
        "sha256": digest,
        "byte_length": len(content),
    }


def build_outcome_payload(
    forecast: Mapping[str, Any],
    *,
    status: str,
    fact: Mapping[str, Any] | None,
    conflicting: Sequence[Mapping[str, Any]],
    baseline_verified: bool | None,
    url: str,
    fetched_at: datetime,
    artifact: Mapping[str, Any] | None,
    submissions: Mapping[str, Any] | None = None,
    public_disclosure: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """``artifact`` is None only for ``source_not_found``; ``submissions``
    (url + artifact) is present whenever the public-results check ran."""
    resolution = forecast_resolution(forecast)
    if resolution is None:
        raise ValueError("forecast_resolver_contract_missing")
    metric = forecast["metric"]
    divisor = resolution["divisor"]
    observed = (
        float(fact["val"]) / divisor
        if status == "resolved" and fact is not None
        else None
    )
    deadline = forecast_observation_deadline(forecast)
    filed = iso_date(fact.get("filed")) if fact is not None else None
    lateness = (
        max(0, int((
            datetime.combine(filed, time(0), tzinfo=timezone.utc) - deadline
        ).total_seconds()))
        if filed is not None and deadline is not None
        else None
    )
    fetched = _format_utc(fetched_at)
    submissions_artifact = (
        submissions["artifact"] if submissions is not None else None
    )
    return {
        "schema_version": RESOLVER_OUTCOME_SCHEMA_VERSION,
        "provenance": RESOLVER_PROVENANCE,
        "stratum": SEC_XBRL_RESOLVER_STRATUM,
        "resolution_kind": RESOLUTION_KIND_SEC_XBRL,
        "status": status,
        "cycle_id": None,
        "forecast_id": _text(forecast.get("forecast_id")),
        "observed_at": fetched,
        "fetched_at": fetched,
        "observed_value": observed,
        "divisor": divisor,
        "source_url": url,
        "artifact_ref": artifact["artifact_ref"] if artifact else None,
        "artifact_sha256": artifact["sha256"] if artifact else None,
        "artifact_byte_length": (
            artifact["byte_length"] if artifact else None
        ),
        "result_sha256": artifact["sha256"] if artifact else None,
        "submissions_url": (
            submissions["url"] if submissions is not None else None
        ),
        "submissions_artifact_ref": (
            submissions_artifact["artifact_ref"]
            if submissions_artifact else None
        ),
        "submissions_artifact_sha256": (
            submissions_artifact["sha256"] if submissions_artifact else None
        ),
        "submissions_artifact_byte_length": (
            submissions_artifact["byte_length"]
            if submissions_artifact else None
        ),
        "public_disclosure": (
            dict(public_disclosure) if public_disclosure is not None else None
        ),
        "selected_fact": dict(fact) if fact is not None else None,
        "conflicting_facts": [dict(row) for row in conflicting],
        "baseline_fact_verified": baseline_verified,
        "baseline_value": metric.get("baseline_value"),
        "expectation": dict(forecast["expectation"]),
        "confidence_probability": forecast.get("confidence_probability"),
        "resolved_outcome": (
            _resolve_outcome(forecast, observed)
            if observed is not None
            else None
        ),
        "delta_from_baseline": (
            observed - float(metric["baseline_value"])
            if observed is not None
            else None
        ),
        "invalidated": False,
        "invalidation_reason": None,
        "observation_deadline": (
            _format_utc(deadline) if deadline is not None else None
        ),
        # SEC ``filed`` is a date, so lateness is measured from 00:00Z of
        # the filing date: a lower bound that never overstates lateness.
        "lateness_seconds": lateness,
        "evidence": [],
        "evidence_record_ids": [],
    }


def outcome_identity(payload: Mapping[str, Any]) -> dict[str, Any]:
    """What a retry must reproduce; fetch time and artifact may differ."""
    return {field: payload.get(field) for field in _IDENTITY_FIELDS}


def _existing_outcome(
    records: Sequence[Mapping[str, Any]],
    record_id: str,
) -> Mapping[str, Any] | None:
    return next((
        record for record in records
        if record.get("record_id") == record_id
    ), None)


def persist_resolver_outcome(
    journal: AuditJournal,
    payload: Mapping[str, Any],
) -> bool:
    """Append the one authoritative outcome. An identical retry is a no-op
    (False); any different existing outcome raises ResolverConflict and the
    journal is left untouched."""
    forecast_id = _text(payload.get("forecast_id"))
    record_id = f"forecast-outcome:{forecast_id}"
    existing = _existing_outcome(journal.read(), record_id)
    if existing is None:
        try:
            journal.append(
                record_id=record_id,
                record_type="forecast_outcome",
                agent=RESOLVER_AGENT,
                caused_by=[f"forecast:{forecast_id}"],
                payload=dict(payload),
            )
            return True
        except ValueError as error:
            if not str(error).startswith("duplicate_record_id:"):
                raise
            existing = _existing_outcome(journal.read(), record_id)
            if existing is None:
                raise
    prior = existing.get("payload")
    if (
        existing.get("record_type") != "forecast_outcome"
        or existing.get("agent") != RESOLVER_AGENT
        or not isinstance(prior, Mapping)
        or outcome_identity(prior) != outcome_identity(payload)
    ):
        raise ResolverConflict(f"forecast_resolver_conflict:{forecast_id}")
    return False


def eligible_forecasts(
    records: Sequence[Mapping[str, Any]],
    *,
    now: datetime,
) -> list[Mapping[str, Any]]:
    """sec_xbrl forecasts past target_at without any authoritative outcome,
    oldest target first."""
    outcomes = {
        _text(record["payload"].get("forecast_id"))
        for record in _ordered_records(records, "forecast_outcome")
    }
    rows = []
    for record in _forecast_records(records):
        payload = record["payload"]
        forecast_id = _text(payload.get("forecast_id"))
        if (
            not forecast_id
            or forecast_id in outcomes
            or forecast_resolution(payload) is None
        ):
            continue
        horizon = payload.get("horizon")
        horizon = horizon if isinstance(horizon, Mapping) else {}
        target = _aware_timestamp(horizon.get("target_at"))
        if target is None or target > now:
            continue
        rows.append((target, forecast_id, payload))
    rows.sort(key=lambda row: (row[0], row[1]))
    return [payload for _target, _forecast_id, payload in rows]


def rotation_offset(now: datetime, group_count: int, budget: int) -> int:
    """Start of this pass's fetch window over the oldest-first concept list.
    Consecutive hourly slots advance by the budget, so they tile the list."""
    if group_count <= budget or budget <= 0:
        return 0
    slot = int(now.timestamp() // ROTATION_SLOT_SECONDS)
    return (slot * budget) % group_count


def _no_matching_fact_due(forecast: Mapping[str, Any], now: datetime) -> bool:
    deadline = forecast_observation_deadline(forecast)
    return deadline is not None and now > deadline + NO_MATCHING_FACT_GRACE


class _Pass:
    """Per-pass fetch cache with separate bounded budgets."""

    def __init__(self, fetcher: Fetch, now: datetime | None, budget: int):
        self.fetcher = fetcher
        self.now = now
        self.budget = budget
        self.concepts: dict[str, Any] = {}
        self.submissions: dict[str, Any] = {}
        self.concept_fetches = 0
        self.submission_fetches = 0

    def _get(self, cache, url, parse, counter):
        if url in cache:
            return cache[url]
        if getattr(self, counter) >= self.budget:
            return None
        setattr(self, counter, getattr(self, counter) + 1)
        fetched_at = self.now or datetime.now(timezone.utc)
        try:
            cache[url] = (*parse(self.fetcher(url)), fetched_at)
        except ResolverSourceError as error:
            cache[url] = error
        except Exception as error:  # noqa: BLE001 - fail open for the pass
            cache[url] = ResolverSourceError(
                f"fetch_failed_{type(error).__name__}"
            )
        return cache[url]

    def concept(self, url, resolution):
        return self._get(
            self.concepts, url,
            lambda body: parse_companyconcept(body, resolution),
            "concept_fetches",
        )

    def submission(self, url, resolution):
        return self._get(
            self.submissions, url,
            lambda body: parse_submissions(body, resolution),
            "submission_fetches",
        )


def _resolve_one(
    forecast: Mapping[str, Any],
    session: _Pass,
    *,
    pass_now: datetime,
) -> dict[str, Any]:
    """One forecast's decision for this pass: ``kind`` is ``terminal``,
    ``pending``, ``retry`` or ``deferred``."""
    resolution = forecast_resolution(forecast)
    url = companyconcept_url(resolution)
    response = session.concept(url, resolution)
    if response is None:
        return {"kind": "deferred", "url": url}
    if isinstance(response, ResolverSourceNotFound):
        return {
            "kind": "terminal",
            "status": "source_not_found",
            "url": url,
            "fetched_at": session.now or datetime.now(timezone.utc),
            "fact": None,
            "conflicting": [],
            "baseline_verified": None,
            "content": None,
        }
    if isinstance(response, ResolverSourceError):
        return {"kind": "retry", "url": url, "reason": str(response)}
    parsed, content, fetched_at = response
    decision = {
        "kind": "terminal",
        "url": url,
        "fetched_at": fetched_at,
        "content": content,
        "fact": None,
        "conflicting": [],
        "baseline_verified": verify_baseline_fact(parsed, resolution),
    }
    if not decision["baseline_verified"]:
        return {**decision, "status": "baseline_unverified"}
    status, fact, conflicting = select_period_fact(parsed, resolution)
    decision.update(fact=fact, conflicting=conflicting)
    if status == "pending":
        if _no_matching_fact_due(forecast, pass_now):
            return {**decision, "status": "no_matching_fact"}
        return {"kind": "pending", "url": url}
    if status != "resolved":
        return {**decision, "status": status}
    if _filed_by_registration(forecast, fact):
        return {**decision, "status": "filed_before_registration"}
    registered = _registered_at(forecast)
    if registered is None:
        return {"kind": "retry", "url": url, "reason": "registered_at_invalid"}
    sub_url = submissions_url(resolution)
    submissions = session.submission(sub_url, resolution)
    if submissions is None:
        return {"kind": "deferred", "url": sub_url}
    if isinstance(submissions, ResolverSourceError):
        return {
            "kind": "retry",
            "url": sub_url,
            "reason": f"submissions_{submissions}",
        }
    rows, sub_content, _sub_fetched_at = submissions
    period_end = iso_date(resolution["period"]["end"])
    if not submissions_cover(rows, period_end):
        # filings.recent no longer reaches back to the period end; never
        # score without the public-results check.
        return {
            "kind": "retry",
            "url": sub_url,
            "reason": "submissions_window_uncovered",
        }
    disclosure = public_results_disclosure(
        rows, period_end=period_end, registered=registered,
    )
    decision.update(
        submissions={"url": sub_url, "content": sub_content},
        public_disclosure=disclosure,
    )
    return {
        **decision,
        "status": (
            "public_before_registration" if disclosure else "resolved"
        ),
    }


def run_forecast_resolver(
    journal: AuditJournal,
    *,
    profile_root: Path | None = None,
    now: datetime | None = None,
    fetch: Fetch | None = None,
    max_fetches: int = MAX_FETCHES_PER_PASS,
    write: bool = True,
) -> dict[str, Any]:
    """Resolve eligible sec_xbrl forecasts once. ``write=False`` computes the
    same outcomes without storing an artifact or appending a record."""
    pass_now = now or datetime.now(timezone.utc)
    records = journal.read()
    eligible = eligible_forecasts(records, now=pass_now)
    report: dict[str, Any] = {
        "dry_run": not write,
        "eligible": [_text(row.get("forecast_id")) for row in eligible],
        "resolved": [],
        "unresolvable": [],
        "pending": [],
        "source_failures": [],
        "conflicts": [],
        "deferred_fetch_budget": [],
        "fetches": 0,
        "submission_fetches": 0,
        "written": 0,
    }
    if not eligible:
        return report
    root = (profile_root or profile_root_for_journal(journal.path)).resolve()
    namespace = profile_namespace(records)
    session = _Pass(fetch or fetch_sec_document, now, max_fetches)
    by_url: dict[str, list[Mapping[str, Any]]] = {}
    for forecast in eligible:
        by_url.setdefault(
            companyconcept_url(forecast_resolution(forecast)), [],
        ).append(forecast)
    urls = list(by_url)
    offset = rotation_offset(pass_now, len(urls), max_fetches)
    ordered = [
        forecast
        for url in urls[offset:] + urls[:offset]
        for forecast in by_url[url]
    ]
    for forecast in ordered:
        forecast_id = _text(forecast.get("forecast_id"))
        decision = _resolve_one(forecast, session, pass_now=pass_now)
        kind = decision["kind"]
        if kind == "deferred":
            report["deferred_fetch_budget"].append(forecast_id)
            continue
        if kind == "pending":
            report["pending"].append(forecast_id)
            continue
        if kind == "retry":
            report["source_failures"].append({
                "forecast_id": forecast_id,
                "url": decision["url"],
                "reason": decision["reason"],
            })
            continue
        status = decision["status"]
        artifact = (
            _artifact(decision["content"], namespace)
            if decision["content"] is not None
            else None
        )
        submissions = decision.get("submissions")
        if submissions is not None:
            submissions = {
                "url": submissions["url"],
                "artifact": _artifact(submissions["content"], namespace),
            }
        payload = build_outcome_payload(
            forecast,
            status=status,
            fact=decision["fact"],
            conflicting=decision["conflicting"],
            baseline_verified=decision["baseline_verified"],
            url=decision["url"],
            fetched_at=decision["fetched_at"],
            artifact=artifact,
            submissions=submissions,
            public_disclosure=decision.get("public_disclosure"),
        )
        summary = {
            "forecast_id": forecast_id,
            "status": status,
            "observed_value": payload["observed_value"],
            "resolved_outcome": payload["resolved_outcome"],
            "lateness_seconds": payload["lateness_seconds"],
        }
        bucket = (
            "unresolvable"
            if status in RESOLVER_UNRESOLVABLE_STATUSES
            else "resolved"
        )
        if not write:
            report[bucket].append(summary)
            continue
        specs = [
            spec for spec in (
                artifact,
                submissions["artifact"] if submissions else None,
            )
            if spec is not None
        ]
        created_paths = [
            root / spec["artifact_path"]
            for spec in specs
            if not (root / spec["artifact_path"]).exists()
        ]
        try:
            materialize_artifacts(
                {("forecast_resolver", index, 0): spec
                 for index, spec in enumerate(specs)},
                profile_root=root,
            )
            created = persist_resolver_outcome(journal, payload)
        except ResolverConflict as error:
            for path in created_paths:
                path.unlink(missing_ok=True)
            report["conflicts"].append({
                "forecast_id": forecast_id,
                "reason": str(error),
            })
            continue
        except BaseException:
            for path in created_paths:
                path.unlink(missing_ok=True)
            raise
        report["written"] += int(created)
        report[bucket].append({**summary, "written": created})
    report["fetches"] = session.concept_fetches
    report["submission_fetches"] = session.submission_fetches
    return report


def run_executor_pass(
    journal: AuditJournal,
    *,
    executor_origin: str | None,
    environ: Mapping[str, str] | None = None,
    profile_root: Path | None = None,
    fetch: Fetch | None = None,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """The executor's single entry point: gated, bounded, never fatal."""
    if not resolver_enabled(executor_origin, environ):
        return None
    try:
        report = run_forecast_resolver(
            journal,
            profile_root=profile_root,
            fetch=fetch,
            now=now,
        )
    except Exception as error:  # noqa: BLE001 - scoring fails closed only
        print(
            "forecast_resolver: pass failed, nothing scored "
            f"({type(error).__name__}: {error})"
        )
        return {"error": f"{type(error).__name__}: {error}"}
    if report["eligible"]:
        print(
            "forecast_resolver: "
            f"{len(report['eligible'])} eligible, "
            f"{report['fetches']}+{report['submission_fetches']} fetch(es), "
            f"{len(report['resolved'])} resolved, "
            f"{len(report['unresolvable'])} unresolvable, "
            f"{len(report['pending'])} pending, "
            f"{len(report['source_failures'])} source failure(s), "
            f"{len(report['deferred_fetch_budget'])} deferred"
        )
    for row in report["source_failures"]:
        print(
            f"forecast_resolver: {row['forecast_id']} not scored "
            f"({row['reason']}); retrying next pass"
        )
    for row in report["conflicts"]:
        print(
            f"forecast_resolver: CONFLICT {row['reason']}; refused to write"
        )
    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only preview of the Mac SEC XBRL forecast resolver.",
    )
    parser.add_argument("--journal", default="audit/host-cycle.jsonl")
    parser.add_argument(
        "--fetch",
        action="store_true",
        help="Fetch SEC data to preview outcomes. Nothing is written.",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    path = Path(args.journal)
    journal = AuditJournal(
        path,
        audit_dir=path.parent if path.parent.name == "audit" else None,
    )
    records = journal.read()
    forecasts = [
        record["payload"] for record in _forecast_records(records)
    ]
    now = datetime.now(timezone.utc)
    report: dict[str, Any] = {
        "generated_at": _format_utc(now),
        "registered_forecasts": len(forecasts),
        "sec_xbrl_forecasts": sum(
            forecast_resolution(row) is not None for row in forecasts
        ),
        "eligible": [
            _text(row.get("forecast_id"))
            for row in eligible_forecasts(records, now=now)
        ],
    }
    if args.fetch and report["eligible"]:
        report["preview"] = run_forecast_resolver(
            journal, now=now, write=False,
        )
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover - module entry point
    raise SystemExit(main())
