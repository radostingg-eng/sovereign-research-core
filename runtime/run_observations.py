"""What one executor pass observes about itself and the host run it executes.

Two additive cycle-receipt fields (#416, maturity P0-4 and N8):

``runtime_identity``
    The effective runtime identity of the checkout this executor pass runs
    from, computed exactly as ``ops/check_schedule_pin`` computes it, beside
    the identity ``runs/SCHEDULE.json`` enables, and whether they match.

``host_run_metrics``
    What the Mac can see of the host run that produced the input: the bytes
    of the candidate the host staged, the tool calls that candidate records,
    and the span from the host's own ``schedule_context`` timestamps to the
    commit that staged it. Effort the Mac has no trace of is listed under
    ``unavailable`` with a reason, never estimated, so an absent measurement
    cannot be read as zero.

Both are observations, not gates. Nothing here raises into the cycle, and no
admission or receipt-validation step reads either field.
"""
from __future__ import annotations

import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping
from .run_phase_timing import phase_measurements

RUNTIME_IDENTITY_SCHEMA_VERSION = 1
HOST_RUN_METRICS_SCHEMA_VERSION = 1
IDENTITY_FIELDS = (
    "effective_core_commit",
    "effective_prompt_sha256",
    "effective_host_input_schema_version",
)
# The host reads its work order, feedback, repository files and web pages
# inside ChatGPT, and keeps working after the staging commit (the chat reply).
# None of that reaches the repository the Mac reads.
ALWAYS_UNAVAILABLE = {
    "read_bytes": "host_reads_not_observable",
    "model_calls": "not_reported_by_host_platform",
    "post_staging_duration": "no_repository_trace",
}
_OBSERVATION_ERRORS = (
    OSError, ValueError, TypeError, KeyError, UnicodeError,
    subprocess.SubprocessError,
)


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["git", *args], cwd=root, capture_output=True)


def _parse(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def runtime_identity(profile_root: Path) -> dict[str, Any]:
    """Actual effective identity of ``profile_root`` against its enabled pin."""
    from .schedule_ledger import (
        _configuration_identity,
        _configuration_problems,
        load_schedule_contract,
    )

    root = Path(profile_root)
    problems: list[str] = []
    actual: dict[str, Any] | None
    try:
        observed = _configuration_identity(root)
        actual = {field: observed.get(field) for field in IDENTITY_FIELDS}
    except _OBSERVATION_ERRORS:
        actual = None
        problems.append("runtime_identity_unreadable")
    contract: Mapping[str, Any] | None
    try:
        contract = load_schedule_contract(root)
    except _OBSERVATION_ERRORS:
        contract = None
        problems.append("schedule_contract_unreadable")
    else:
        if contract is None:
            problems.append("schedule_contract_missing")
        elif contract.get("enabled") is not True:
            problems.append("schedule_contract_disabled")
    if actual is not None and contract is not None:
        problems.extend(_configuration_problems(contract, actual))
    try:
        head = _git(root, "rev-parse", "--verify", "-q", "HEAD")
        checkout_commit = (
            head.stdout.decode("ascii").strip() or None
            if head.returncode == 0 else None
        )
    except _OBSERVATION_ERRORS:
        checkout_commit = None
    return {
        "schema_version": RUNTIME_IDENTITY_SCHEMA_VERSION,
        "checkout_commit": checkout_commit,
        "actual": actual,
        "enabled": (
            {field: contract.get(field) for field in IDENTITY_FIELDS}
            if contract is not None else None
        ),
        "matches": not problems,
        "problems": problems,
    }


def _rows(value: Any) -> list[Mapping[str, Any]]:
    if not isinstance(value, list):
        return []
    return [row for row in value if isinstance(row, Mapping)]


def recorded_tool_calls(document: Mapping[str, Any]) -> dict[str, int]:
    """Tool-call rows a semantic candidate or canonical input records.

    Reads both shapes: the semantic candidate keeps ``market_scout_report`` at
    the top level, the canonical input nests it in the market_scout stage.
    """
    scout = document.get("market_scout_report")
    if not isinstance(scout, Mapping):
        scout = {}
        for stage in _rows(document.get("cognitive_stages")):
            output = stage.get("output")
            report = (
                output.get("market_scout_report")
                if stage.get("stage_id") == "market_scout"
                and isinstance(output, Mapping) else None
            )
            if isinstance(report, Mapping):
                scout = report
                break
    counts = {
        "evidence": len(_rows(document.get("evidence_calls"))),
        "market_scout": len(_rows(scout.get("tool_calls"))),
        "research": sum(
            len(_rows(row.get("tool_calls")))
            for row in _rows(document.get("research"))
        ),
    }
    counts["total"] = sum(counts.values())
    return counts


def _is_patch(value: Mapping[str, Any]) -> bool:
    return "operations" in value and "base_candidate_id" in value


def _staged_candidate(
    root: Path, input_path: Path,
) -> tuple[dict[str, Any], bytes] | None:
    """The host's commit that added host_staging/<stem>.semantic.json."""
    from .schedule_ledger import _git_staging_metadata

    staged = f"host_staging/{input_path.stem}.semantic.json"
    meta = _git_staging_metadata(root, input_path)
    if not meta or not meta.get("commit_sha"):
        return None
    blob = _git(root, "cat-file", "blob", f"{meta['commit_sha']}:{staged}")
    if blob.returncode != 0:
        return None
    return {
        "path": staged,
        "commit_sha": meta["commit_sha"],
        "committed_at": meta.get("committed_at"),
    }, blob.stdout


def _seconds(start: datetime | None, end: datetime | None) -> float | None:
    if start is None or end is None:
        return None
    return round((end - start).total_seconds(), 3)


def host_run_metrics(
    profile_root: Path,
    input_path: Path,
    document: Mapping[str, Any],
) -> dict[str, Any]:
    """Measured effort of the host run behind ``input_path``.

    ``document`` is the input as loaded, before admission quarantine, used
    only when the staged candidate itself cannot be read back from git.
    """
    root = Path(profile_root)
    unavailable = dict(ALWAYS_UNAVAILABLE)
    staged: dict[str, Any] | None = None
    candidate_bytes: int | None = None
    counted: Mapping[str, Any] = document
    counted_from = "host_input"
    try:
        found = _staged_candidate(root, input_path)
    except _OBSERVATION_ERRORS:
        found = None
    if found is not None:
        staged, blob = found
        candidate_bytes = len(blob)
        try:
            parsed = json.loads(blob.decode("utf-8"))
        except (UnicodeError, ValueError):
            parsed = None
        # A patch-shaped staged file records operations, not the run's
        # calls or schedule context; those come from the expanded input.
        if isinstance(parsed, Mapping) and not _is_patch(parsed):
            counted = parsed
            counted_from = "staged_candidate"
    else:
        unavailable["candidate_bytes"] = "no_staging_commit"
    context = counted.get("schedule_context")
    context = context if isinstance(context, Mapping) else {}
    started_raw = context.get("started_at")
    observed_raw = context.get("source_observed_at")
    committed = _parse((staged or {}).get("committed_at"))
    spans = {
        "started_to_staged_seconds": (started_raw, "host_started_at_missing"),
        "observed_to_staged_seconds": (
            observed_raw, "host_source_observed_at_missing"),
    }
    measured: dict[str, float | None] = {}
    for name, (raw, missing) in spans.items():
        measured[name] = _seconds(_parse(raw), committed)
        if measured[name] is None:
            unavailable[name] = (
                "no_staging_commit" if committed is None else missing
            )
    return {
        "schema_version": HOST_RUN_METRICS_SCHEMA_VERSION,
        "staged": staged,
        "candidate_bytes": candidate_bytes,
        "counted_from": counted_from,
        "tool_calls": recorded_tool_calls(counted),
        "host_started_at": started_raw if isinstance(started_raw, str) else None,
        "host_source_observed_at": (
            observed_raw if isinstance(observed_raw, str) else None
        ),
        "phase_timing": phase_measurements(
            counted, staged_at=(staged or {}).get("committed_at")),
        **measured,
        "unavailable": unavailable,
    }
