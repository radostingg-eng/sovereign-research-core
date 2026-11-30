"""Warning-only accounting of the research evidenced by a host candidate."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

NAVIGATION = frozenset({"open", "click", "find", "navigate", "read", "fetch", "page", "pdf_page"})
PAGINATION = frozenset({"page", "p", "offset", "cursor"})
LOCAL_TOOLS = frozenset({"javascript", "python", "code runtime", "code interpreter"})
GUIDANCE = (
    "The Mac counts only calls evidenced in this candidate, a lower bound "
    "on the session, not proof of every tool use. Same-document page "
    "navigation is one research lookup, not one per page; different "
    "documents are different lookups, never grouped just by publisher. "
    "Local candidate builds and staging writes are not research. "
    "Optionally report research_call_count in lookup units; mismatches "
    "and over-budget evidence are warnings, never admission refusals."
)


def _rows(value: Any) -> list[Mapping[str, Any]]:
    return [row for row in value if isinstance(row, Mapping)] \
        if isinstance(value, (list, tuple)) else []


def budget_from_brief(path: Path) -> int | None:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    match = re.search(r"(?:At most\s+|<=\s*)(\d+)\s+research calls", text, re.IGNORECASE)
    return int(match[1]) if match else None


def _document(call: Mapping[str, Any]) -> str | None:
    provenance = call.get("provenance")
    provenance = provenance if isinstance(provenance, Mapping) else {}
    urls = {
        row.get("url") for row in (
            _rows(provenance.get("web_sources")) + _rows(call.get("web_sources"))
        )
        if isinstance(row.get("url"), str)
    }
    urls.update(
        row.get("value") for row in (
            _rows(provenance.get("source_refs")) + _rows(call.get("source_refs"))
        )
        if row.get("kind") in {"url", "link"}
        and isinstance(row.get("value"), str)
    )
    if len(urls) != 1:
        return None
    try:
        parsed = urlsplit(next(iter(urls)))
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None
    query = [(key, value) for key, value in parse_qsl(parsed.query, keep_blank_values=True)
             if key.casefold() not in PAGINATION]
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(query), ""))


def summarize(candidate: Mapping[str, Any], budget: int | None) -> dict[str, Any]:
    calls: list[Mapping[str, Any]] = []
    report = candidate.get("market_scout_report")
    if isinstance(report, Mapping):
        calls.extend(_rows(report.get("tool_calls")))
    for research in _rows(candidate.get("research")):
        calls.extend(_rows(research.get("tool_calls")))
    seen: set[str] = set()
    units: set[str] = set()
    raw = 0
    omitted_ids = 0
    for call in calls:
        if str(call.get("tool", "")).strip().casefold() in LOCAL_TOOLS:
            continue
        identity = call.get("tool_call_id")
        if not isinstance(identity, str) or not identity.strip():
            omitted_ids += 1
            continue
        if identity in seen:
            continue
        seen.add(identity)
        raw += 1
        envelope = call.get("call")
        action = envelope.get("action") if isinstance(envelope, Mapping) else call.get("action")
        document = _document(call) if str(action).casefold() in NAVIGATION else None
        units.add(f"document:{document}" if document else f"call:{identity}")
    warnings = []
    if omitted_ids:
        warnings.append("unidentified_calls_not_counted")
    reported = candidate.get("research_call_count")
    if reported is not None:
        if type(reported) is not int or reported < 0:
            warnings.append("reported_research_call_count_invalid")
        elif reported != len(units):
            warnings.append("reported_research_call_count_differs_from_evidence")
    if budget is not None and len(units) > budget:
        warnings.append("evidenced_research_budget_exceeded")
    return {
        "cycle_id": candidate.get("cycle_id"), "evidenced_tool_calls": raw,
        "evidenced_lookup_units": len(units), "budget": budget,
        "reported_lookup_units": reported if type(reported) is int else None,
        "warnings": warnings, "warning_only": True,
        "what_this_means": GUIDANCE,
    }
