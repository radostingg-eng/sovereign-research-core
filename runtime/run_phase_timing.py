"""Optional host-declared phase measurements, never admission rules."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping

PHASES = ("read", "reason", "assemble", "repair", "publication")


def _time(value: Any) -> datetime | None:
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp.astimezone(timezone.utc) if stamp.tzinfo else None
    except (AttributeError, TypeError, ValueError):
        return None


def phase_measurements(document: Mapping[str, Any], *, staged_at: Any = None) -> dict[str, Any]:
    """Disjoint observed spans; absent phases are unavailable, not zero."""
    result = {"schema_version": 1, "status": "unavailable",
              "seconds": dict.fromkeys(PHASES), "first_read_at": None,
              "unattributed_seconds": None, "problems": []}
    timing = document.get("run_timing")
    if not isinstance(timing, Mapping):
        return result
    spans = timing.get("spans")
    if timing.get("schema_version") != 1 or not isinstance(spans, list):
        result["problems"] = ["timing_shape"]
        return result
    intervals = []
    staged = _time(staged_at)
    for span in spans:
        if not isinstance(span, Mapping) or span.get("phase") not in PHASES:
            result["problems"].append("phase_shape")
            continue
        phase = span["phase"]
        start, end = _time(span.get("started_at")), _time(span.get("completed_at"))
        if end is None and phase == "publication" and span.get("outcome") == "open":
            end = staged
        if start is None or end is None or end < start or (staged and end > staged):
            result["problems"].append("phase_clock")
            continue
        intervals.append((start, end, phase))
    intervals.sort()
    if any(left[1] > right[0] for left, right in zip(intervals, intervals[1:])):
        result["problems"].append("overlapping_phases")
        return result
    for start, end, phase in intervals:
        result["seconds"][phase] = round(
            (result["seconds"][phase] or 0) + (end-start).total_seconds(), 3)
        if phase == "read" and result["first_read_at"] is None:
            result["first_read_at"] = start.isoformat()
    if intervals:
        result["status"] = "partial" if result["problems"] or any(
            value is None for value in result["seconds"].values()) else "measured"
        if staged and staged >= intervals[-1][1]:
            result["unattributed_seconds"] = round(
                (staged-intervals[0][0]).total_seconds()
                - sum(value or 0 for value in result["seconds"].values()), 3)
    return result
