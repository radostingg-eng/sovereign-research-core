"""Account for every expected host schedule slot without making decisions."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .accepted_inputs import finalized_cycle_ids
from .audit_store import AuditJournal
from .cycle_receipt import validate_audit_receipt_record
from .engine import canonical_json
from .git_path_history import GitPathHistory, run_log_command
from .input_artifacts import load_input_data
from .json_fragments import extract_top_level_field
from .timestamps import parse_iso_timestamp

SCHEDULE_SCHEMA_VERSION = 1
SCHEDULE_CONTEXT_SCHEMA_VERSION = 2
SUPPORTED_SCHEDULE_CONTEXT_VERSIONS = frozenset({1, 2})
SCHEDULE_EVENT_SCHEMA_VERSION = 1
WATCHDOG_WORKFLOW_VERSION = 2
DEFAULT_MAX_SLOTS_PER_RUN = 48
GATE_A_WINDOW_SLOTS = 10
GATE_A_REQUIRED_COMPLETE = 7
GATE_B_WINDOW_SLOTS = 24
GATE_B_REQUIRED_COMPLETE = 18
TRIGGERS = frozenset({"scheduled", "manual", "recovery"})
INTERVENTIONS = frozenset({"none", "operator", "automation"})
SUCCESS_STATUSES = frozenset({
    "autonomous_success",
    # Legacy publication status written before run IDs became optional.
    "scheduled_unverified_run_id",
})
# Slot statuses that claim a served slot. The gate projection keeps them
# only for a promoted-complete receipt (see _gate_rows).
RECEIPT_CREDITED_STATUSES = SUCCESS_STATUSES | {
    "autonomous_late",
    "manual_success",
}
RECEIPT_NOT_COMPLETE_STATUS = "receipt_not_complete"
CYCLE_ID_TIMESTAMP_PATTERN = re.compile(
    r"^cycle-(?P<timestamp>\d{8}T\d{6}Z)-.+$"
)
CYCLE_ID_TIMESTAMP_FORMAT = "%Y%m%dT%H%M%SZ"
CYCLE_TIMESTAMP_CLOCK_SKEW = timedelta(minutes=5)

# philosophy-mechanic: This taxonomy validates declared change impact and
# activation mechanics. It does not decide whether a deployment should reset.
GATE_CHANGE_TAXONOMY = {
    "behavior_changing_deployment": {
        "activation_change": "must_advance",
        "reset_required": True,
    },
    "producer_restoration": {
        "activation_change": "must_advance",
        "reset_required": True,
    },
    "acceptance_only": {
        "activation_change": "must_remain_unchanged",
        "reset_required": False,
    },
}
# Presentation bound only. It never limits how many resets may be recorded.
RECENT_RESET_RECORD_LIMIT = 10
# prompts/host-task.md STRICT-CORE HELPERS (prior_run_outcome): words that say the previous run's
# file never reached the repository. ``landed`` says it did.
PRIOR_RUN_FAILURE_WORDS = frozenset({
    "write_blocked", "read_failed", "code_error",
})
PRIOR_RUN_DISAGREEMENTS_SHOWN = 5
PRIOR_RUN_CLAIM_MAX_CHARS = 80


def _parse(value: Any) -> datetime | None:
    parsed = parse_iso_timestamp(value)
    if parsed is None or parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def validate_schedule_contract(value: Any) -> list[str]:
    if not isinstance(value, Mapping):
        return ["schedule_contract_not_object"]
    errors = []
    if value.get("schema_version") != SCHEDULE_SCHEMA_VERSION:
        errors.append("schedule_contract_schema_version")
    if not isinstance(value.get("enabled"), bool):
        errors.append("schedule_contract_enabled")
    for field in ("task_id", "task_name", "timezone"):
        if not isinstance(value.get(field), str) or not value[field].strip():
            errors.append(f"schedule_contract_{field}")
    try:
        ZoneInfo(str(value.get("timezone", "")))
    except (ZoneInfoNotFoundError, ValueError):
        errors.append("schedule_contract_timezone")
    for field in (
        "cadence_minutes",
        "grace_minutes",
        "source_max_age_minutes",
        "accounting_window_hours",
        "min_workflow_version",
    ):
        number = value.get(field)
        if (
            not isinstance(number, int)
            or isinstance(number, bool)
            or number <= 0
        ):
            errors.append(f"schedule_contract_{field}")
    if _parse(value.get("anchor_at")) is None:
        errors.append("schedule_contract_anchor_at")
    if (
        "reliability_gate_activation_at" in value
        and _parse(value.get("reliability_gate_activation_at")) is None
    ):
        errors.append("schedule_contract_reliability_gate_activation_at")
    core_commit = value.get("effective_core_commit")
    if (
        not isinstance(core_commit, str)
        or len(core_commit) != 40
        or any(character not in "0123456789abcdef" for character in core_commit)
    ):
        errors.append("schedule_contract_effective_core_commit")
    prompt_hash = value.get("effective_prompt_sha256")
    if (
        not isinstance(prompt_hash, str)
        or len(prompt_hash) != 64
        or any(character not in "0123456789abcdef" for character in prompt_hash)
    ):
        errors.append("schedule_contract_effective_prompt_sha256")
    schema = value.get("effective_host_input_schema_version")
    if not isinstance(schema, int) or isinstance(schema, bool):
        errors.append("schedule_contract_effective_schema_version")
    return sorted(set(errors))


def load_schedule_contract(profile_root: Path | str) -> dict[str, Any] | None:
    path = Path(profile_root) / "runs" / "SCHEDULE.json"
    if not path.is_file():
        return None
    value = json.loads(path.read_text(encoding="utf-8"))
    errors = validate_schedule_contract(value)
    if errors:
        raise ValueError("schedule_contract_invalid:" + ",".join(errors))
    return dict(value)


def _slot_number(contract: Mapping[str, Any], slot: datetime) -> int | None:
    anchor = _parse(contract.get("anchor_at"))
    if anchor is None:
        return None
    cadence = int(contract["cadence_minutes"]) * 60
    delta = int((slot - anchor).total_seconds())
    if delta < 0 or delta % cadence:
        return None
    return delta // cadence


def _expected_slot_for_started_at(
    contract: Mapping[str, Any],
    started_at: datetime,
) -> datetime | None:
    anchor = _parse(contract.get("anchor_at"))
    if anchor is None:
        return None
    cadence = timedelta(minutes=int(contract["cadence_minutes"]))
    grace = timedelta(minutes=int(contract["grace_minutes"]))
    if started_at < anchor:
        return anchor if anchor - started_at <= grace else None
    slot_number = int(
        (started_at - anchor).total_seconds()
        // cadence.total_seconds()
    )
    preceding = anchor + slot_number * cadence
    following = preceding + cadence
    if following - started_at <= grace:
        return following
    return preceding


def _cycle_id_timestamp(value: Any) -> tuple[bool, datetime | None]:
    if not isinstance(value, str):
        return False, None
    match = CYCLE_ID_TIMESTAMP_PATTERN.fullmatch(value)
    if match is None:
        return False, None
    try:
        parsed = datetime.strptime(
            match.group("timestamp"),
            CYCLE_ID_TIMESTAMP_FORMAT,
        )
    except ValueError:
        return True, None
    return True, parsed.replace(tzinfo=timezone.utc)


def _contextless_rejection_context(
    event: Mapping[str, Any],
    *,
    contract: Mapping[str, Any] | None,
) -> tuple[str, dict[str, Any]] | None:
    if (
        contract is None
        or contract.get("enabled") is not True
    ):
        return None
    name = Path(str(event.get("input", ""))).name
    cycle_id = ""
    for suffix in (".semantic.json", ".json"):
        if name.endswith(suffix):
            cycle_id = name[:-len(suffix)]
            break
    matches, started_at = _cycle_id_timestamp(cycle_id)
    if not matches or started_at is None:
        return None
    expected_slot = _expected_slot_for_started_at(contract, started_at)
    if expected_slot is None:
        return None
    grace = timedelta(minutes=int(contract["grace_minutes"]))
    if abs(started_at - expected_slot) > grace:
        return None
    malformed = "malformed_json" in (event.get("codes") or ())
    return cycle_id, {
        "schema_version": SCHEDULE_CONTEXT_SCHEMA_VERSION,
        "task_id": contract["task_id"],
        "platform_run_id": None,
        "platform_run_id_status": "unavailable",
        "expected_slot": expected_slot.isoformat(),
        "started_at": started_at.isoformat(),
        "source_observed_at": None,
        "trigger": "unknown",
        "intervention": "unknown",
        "context_origin": (
            "inferred_malformed_rejection_filename"
            if malformed
            else "inferred_contextless_rejection_filename"
        ),
    }


def normalize_schedule_context(
    value: Any,
    *,
    contract: Mapping[str, Any] | None,
) -> Any:
    if not isinstance(value, Mapping):
        return value
    normalized = dict(value)
    if (
        contract is not None
        and contract.get("enabled") is True
        and normalized.get("task_id") == contract.get("task_name")
    ):
        normalized["task_id"] = contract.get("task_id")
    return normalized


def platform_run_id_errors(context: Mapping[str, Any]) -> list[str]:
    version = context.get("schema_version")
    run_id = context.get("platform_run_id")
    if type(version) is not int or version not in (
        SUPPORTED_SCHEDULE_CONTEXT_VERSIONS
    ):
        errors = ["schedule_context_schema_version"]
        if not isinstance(run_id, str) or not run_id.strip():
            errors.append("schedule_context_platform_run_id")
        return errors
    status = context.get("platform_run_id_status")
    if version == 1:
        errors = []
        if "platform_run_id_status" in context:
            errors.append("schedule_context_platform_run_id_status")
        if not isinstance(run_id, str) or not run_id.strip():
            errors.append("schedule_context_platform_run_id")
        return errors
    if not isinstance(status, str) or status not in {
        "observed", "unavailable",
    }:
        return ["schedule_context_platform_run_id_status"]
    if status == "unavailable":
        return (
            [] if run_id is None
            else ["schedule_context_platform_run_id"]
        )
    return (
        [] if isinstance(run_id, str) and run_id.strip()
        else ["schedule_context_platform_run_id"]
    )


def _rejection_accounting_slot(
    context: Mapping[str, Any],
    contract: Mapping[str, Any] | None,
    *,
    refused_at: Any = None,
) -> datetime | None:
    declared = _parse(context.get("expected_slot"))
    if contract is None or contract.get("enabled") is not True:
        return declared
    started_at = _parse(context.get("started_at"))
    refused = _parse(refused_at)
    grace = timedelta(minutes=int(contract["grace_minutes"]))
    if (
        refused is not None
        and (
            started_at is None
            or abs(refused - started_at) > grace
        )
    ):
        refused_slot = _expected_slot_for_started_at(contract, refused)
        if (
            refused_slot is not None
            and abs(refused - refused_slot) <= grace
        ):
            return refused_slot
    if started_at is None:
        return declared
    aligned = _expected_slot_for_started_at(contract, started_at)
    if aligned is None:
        return declared
    return aligned if abs(started_at - aligned) <= grace else declared


def validate_schedule_context(
    value: Any,
    *,
    contract: Mapping[str, Any] | None,
    candidate_as_of: Any = None,
    candidate_cycle_id: Any = None,
    candidate_committed_at: Any = None,
) -> list[str]:
    if contract is None or contract.get("enabled") is not True:
        return []
    anchor = _parse(contract.get("anchor_at"))
    observed = _parse(candidate_as_of)
    if value is None and (
        anchor is not None
        and observed is not None
        and observed < anchor
    ):
        return []
    if not isinstance(value, Mapping):
        return ["schedule_context_required"]
    value = normalize_schedule_context(value, contract=contract)
    errors = []
    errors.extend(platform_run_id_errors(value))
    if value.get("task_id") != contract.get("task_id"):
        errors.append("schedule_context_task_id")
    for field in ("expected_slot", "started_at", "source_observed_at"):
        if _parse(value.get(field)) is None:
            errors.append(f"schedule_context_{field}")
    expected = _parse(value.get("expected_slot"))
    started = _parse(value.get("started_at"))
    if expected is not None and _slot_number(contract, expected) is None:
        errors.append("schedule_context_expected_slot_alignment")
    elif expected is not None and started is not None:
        derived = _expected_slot_for_started_at(contract, started)
        if derived is None or expected != derived:
            errors.append("schedule_context_expected_slot_mismatch")
    cycle_id_matches, cycle_timestamp = _cycle_id_timestamp(
        candidate_cycle_id
    )
    if cycle_id_matches and cycle_timestamp is None:
        errors.append("schedule_context_cycle_timestamp")
    elif cycle_timestamp is not None:
        if (
            started is not None
            and cycle_timestamp + CYCLE_TIMESTAMP_CLOCK_SKEW < started
        ):
            errors.append("schedule_context_cycle_before_started_at")
        committed = _parse(candidate_committed_at)
        if (
            committed is not None
            and cycle_timestamp > committed + CYCLE_TIMESTAMP_CLOCK_SKEW
        ):
            errors.append("schedule_context_cycle_after_commit")
    if value.get("trigger") not in TRIGGERS:
        errors.append("schedule_context_trigger")
    if value.get("intervention") not in INTERVENTIONS:
        errors.append("schedule_context_intervention")
    return sorted(set(errors))


def expected_slots(
    contract: Mapping[str, Any],
    *,
    after: datetime | None,
    now: datetime,
    limit: int = DEFAULT_MAX_SLOTS_PER_RUN,
) -> tuple[list[datetime], bool]:
    anchor = _parse(contract["anchor_at"])
    assert anchor is not None
    cadence = timedelta(minutes=int(contract["cadence_minutes"]))
    grace = timedelta(minutes=int(contract["grace_minutes"]))
    latest = now.astimezone(timezone.utc) - grace
    cursor = anchor
    if after is not None and after >= anchor:
        cursor = after + cadence
    slots = []
    while cursor <= latest and len(slots) < limit:
        slots.append(cursor)
        cursor += cadence
    return slots, cursor <= latest


def _event_id(
    task_id: str,
    event_type: str,
    slot: str,
    detail: str = "",
) -> str:
    digest = hashlib.sha256(
        canonical_json([
            task_id,
            event_type,
            slot,
            detail,
        ]).encode("utf-8")
    ).hexdigest()[:20]
    return f"schedule:{event_type}:{digest}"


def _log_metadata(returncode: int, stdout: str) -> dict[str, Any] | None:
    if returncode != 0 or not stdout.strip():
        return None
    sha, email, committed_at, subject = stdout.strip().split("\0", 3)
    return {
        "commit_sha": sha,
        "committer_email": email,
        "committed_at": committed_at,
        "subject": subject,
    }


def _staged_source(root: Path, path: Path) -> str:
    staged = root / "host_staging" / f"{path.stem}.semantic.json"
    return str(staged.relative_to(root))


def _git_metadata(root: Path, path: Path) -> dict[str, Any] | None:
    result = run_log_command(root, str(path.relative_to(root)), added=False)
    return _log_metadata(result.returncode, result.stdout)


def _git_staging_metadata(root: Path, path: Path) -> dict[str, Any] | None:
    """The host's own commit that ADDED host_staging/<stem>.semantic.json.

    Gate timing must measure when the host published, not when the Mac's
    intake promoted it: on 2026-10-14 the Mac was offline 16:10-20:36Z and
    on-time host commits (17:09Z, 20:24Z) were scored autonomous_late.
    """
    result = run_log_command(root, _staged_source(root, path), added=True)
    return _log_metadata(result.returncode, result.stdout)


class _BatchedGitReaders:
    """_git_metadata and _git_staging_metadata from one history read.

    Same answers as the per-file subprocesses (GitPathHistory runs the
    original command for anything it cannot replay exactly), loaded on the
    first question so a pass that asks nothing runs no git.
    """

    def __init__(self, root: Path) -> None:
        self.root = root
        self._history: GitPathHistory | None = None
        self._loaded = False

    def _ask(self, root: Path, relative: str, *, added: bool) -> dict[str, Any] | None:
        if not self._loaded:
            self._loaded = True
            wanted = []
            for path in sorted((self.root / "host_input").glob("*.json")):
                wanted.append(str(path.relative_to(self.root)))
                wanted.append(_staged_source(self.root, path))
            self._history = GitPathHistory.load(self.root, wanted)
        if self._history is None or root != self.root:
            result = run_log_command(root, relative, added=added)
            return _log_metadata(result.returncode, result.stdout)
        return _log_metadata(*self._history.log_result(relative, added=added))

    def metadata(self, root: Path, path: Path) -> dict[str, Any] | None:
        return self._ask(root, str(path.relative_to(root)), added=False)

    def staging_metadata(self, root: Path, path: Path) -> dict[str, Any] | None:
        return self._ask(root, _staged_source(root, path), added=True)


def _configuration_identity(root: Path) -> dict[str, Any]:
    core_lock = root / "core.lock"
    if core_lock.is_file():
        core_commit = core_lock.read_text(encoding="utf-8").strip()
    else:
        result = subprocess.run(
            [
                "git",
                "rev-list",
                "-1",
                "HEAD",
                "--",
                "runtime",
                "prompts",
                "schemas",
                ":(exclude)runtime/test_*.py",
                ":(exclude)runtime/fixtures/**",
            ],
            cwd=root,
            text=True,
            capture_output=True,
        )
        core_commit = (
            result.stdout.strip()
            if result.returncode == 0
            else ""
        )
    # Hash the profile checkout being validated, not the Python source
    # checkout on PYTHONPATH. The Mac executor deliberately runs the shared
    # runtime code against its own dedicated clone; using __file__ here made
    # schedule-pin checks compare the executor's commit with the developer
    # tree's prompt.
    prompt = root / "prompts" / "host-standing-schedule.md"
    prompt_hash = (
        hashlib.sha256(prompt.read_bytes()).hexdigest()
        if prompt.is_file()
        else ""
    )
    from .semantic_candidate import SEMANTIC_INPUT_SCHEMA_VERSION

    return {
        "effective_core_commit": core_commit,
        "effective_prompt_sha256": prompt_hash,
        "effective_host_input_schema_version": (
            SEMANTIC_INPUT_SCHEMA_VERSION
        ),
    }


def _configuration_problems(
    contract: Mapping[str, Any],
    actual: Mapping[str, Any],
) -> list[str]:
    return [
        f"schedule_configuration_mismatch:{field}"
        for field in (
            "effective_core_commit",
            "effective_prompt_sha256",
            "effective_host_input_schema_version",
        )
        if contract.get(field) != actual.get(field)
    ]


def _candidate_rows(
    root: Path,
    *,
    metadata_reader: Callable[[Path, Path], Mapping[str, Any] | None],
    contract: Mapping[str, Any] | None = None,
    staging_reader: Callable[[Path, Path], Mapping[str, Any] | None]
    | None = None,
) -> list[dict[str, Any]]:
    staging_reader = staging_reader or _git_staging_metadata
    rows = []
    from .work_order import NEXT_RUN_FILENAME
    for path in sorted((root / "host_input").glob("*.json")):
        if path.name in ("FEEDBACK.json", NEXT_RUN_FILENAME) or path.name.startswith("."):
            continue
        try:
            data = load_input_data(path, profile_root=root)
        except (OSError, ValueError, json.JSONDecodeError):
            continue
        context = data.get("schedule_context")
        if not isinstance(context, Mapping):
            continue
        rows.append({
            "path": str(path.relative_to(root)),
            "cycle_id": str(data.get("cycle_id", "")),
            "context": dict(normalize_schedule_context(
                context,
                contract=contract,
            )),
            "metadata": _with_staged_commit(
                metadata_reader(root, path),
                staging_reader(root, path),
            ),
        })
    rejected_ledger = (
        root / "host_staging" / "rejected" / "REJECTIONS.jsonl"
    )
    if rejected_ledger.is_file():
        for line in rejected_ledger.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            event = json.loads(line)
            context = event.get("schedule_context")
            cycle_id = str(event.get("cycle_id", "")).strip()
            if not isinstance(context, Mapping):
                archived = _archived_rejection_context(
                    root,
                    event,
                )
                if archived is not None:
                    cycle_id, context = archived
            if not isinstance(context, Mapping):
                inferred = _contextless_rejection_context(
                    event,
                    contract=contract,
                )
                if inferred is not None:
                    cycle_id, context = inferred
            if isinstance(context, Mapping):
                normalized_context = dict(normalize_schedule_context(
                    context,
                    contract=contract,
                ))
                accounting_slot = _rejection_accounting_slot(
                    normalized_context,
                    contract,
                    refused_at=event.get("refused_at"),
                )
                rows.append({
                    "path": event.get("input"),
                    "cycle_id": cycle_id,
                    "context": normalized_context,
                    "accounting_slot": (
                        accounting_slot.isoformat()
                        if accounting_slot is not None
                        else None
                    ),
                    "rejection": dict(event),
                    "metadata": {},
                })
    return rows


def _with_staged_commit(
    promotion: Mapping[str, Any] | None,
    staged: Mapping[str, Any] | None,
) -> dict[str, Any]:
    metadata = dict(promotion or {})
    if isinstance(staged, Mapping) and staged.get("committed_at"):
        metadata["promotion_committed_at"] = metadata.get("committed_at")
        metadata["committed_at"] = staged["committed_at"]
        metadata["staged_commit_sha"] = staged.get("commit_sha")
    return metadata


def _archived_rejection_context(
    root: Path,
    event: Mapping[str, Any],
) -> tuple[str, Mapping[str, Any]] | None:
    archive = str(event.get("archive", "")).strip()
    if not archive or Path(archive).name != archive:
        return None
    path = root / "host_staging" / "rejected" / archive
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        cycle_id = extract_top_level_field(path, "cycle_id")
        context = extract_top_level_field(path, "schedule_context")
        if (
            not isinstance(cycle_id, str)
            or not cycle_id.strip()
            or not isinstance(context, Mapping)
        ):
            return None
        return cycle_id.strip(), context
    if not isinstance(value, Mapping):
        return None
    context = value.get("schedule_context")
    if not isinstance(context, Mapping):
        return None
    cycle_id = str(
        value.get("cycle_id")
        or event.get("cycle_id")
        or ""
    ).strip()
    if not cycle_id:
        return None
    return cycle_id, context


def _audit_by_cycle(records: Sequence[Mapping[str, Any]]) -> dict[str, set[str]]:
    by_cycle: dict[str, set[str]] = {}
    for record in records:
        payload = record.get("payload")
        if not isinstance(payload, Mapping):
            continue
        cycle_id = str(payload.get("cycle_id", "")).strip()
        if not cycle_id:
            continue
        by_cycle.setdefault(cycle_id, set()).add(
            str(record.get("record_type", ""))
        )
    return by_cycle


def _slot_status(
    slot: datetime,
    candidates: Sequence[Mapping[str, Any]],
    records_by_cycle: Mapping[str, set[str]],
    contract: Mapping[str, Any],
) -> tuple[str, dict[str, Any]]:
    slot_text = slot.isoformat()
    slot_candidates = [
        row for row in candidates
        if (
            _parse(row.get("accounting_slot"))
            or _parse(row["context"].get("expected_slot"))
        ) == slot
    ]
    if not slot_candidates:
        return "missing", {}
    matching = [
        row for row in slot_candidates
        if row["context"].get("task_id") == contract.get("task_id")
    ]
    if not matching:
        rejected = [
            row for row in slot_candidates if row.get("rejection")
        ]
        row = rejected[-1] if rejected else slot_candidates[-1]
        return "refused" if rejected else "invalid_schedule_context", {
            "slot": slot_text,
            "cycle_id": str(row.get("cycle_id", "")) or None,
            "candidate_path": row.get("path"),
            "commit": row.get("metadata"),
            "context": dict(row["context"]),
        }
    row = next(
        (
            candidate for candidate in reversed(matching)
            if not candidate.get("rejection")
        ),
        matching[-1],
    )
    for candidate in reversed(matching):
        if candidate.get("rejection"):
            continue
        cycle_id = str(candidate.get("cycle_id", ""))
        types = records_by_cycle.get(cycle_id, set())
        if {"cycle_receipt", "cycle_finalization"} <= types:
            row = candidate
            break
    context = row["context"]
    cycle_id = str(row.get("cycle_id", ""))
    types = records_by_cycle.get(cycle_id, set())
    metadata = row.get("metadata")
    committed_at = (
        metadata.get("committed_at")
        if isinstance(metadata, Mapping)
        else None
    )
    schedule_errors = validate_schedule_context(
        context,
        contract=contract,
        candidate_cycle_id=cycle_id,
        candidate_committed_at=committed_at,
    )
    if row.get("rejection"):
        status = "refused"
    elif schedule_errors:
        status = "invalid_schedule_context"
    elif "cycle_receipt" not in types:
        status = "promoted_no_receipt"
    elif "cycle_finalization" not in types:
        status = "incomplete"
    else:
        started = _parse(context.get("started_at"))
        source = _parse(context.get("source_observed_at"))
        grace = timedelta(minutes=int(contract["grace_minutes"]))
        source_max = timedelta(
            minutes=int(contract["source_max_age_minutes"])
        )
        if source is None or slot - source > source_max:
            status = "stale_source"
        elif (
            context.get("trigger") != "scheduled"
            or context.get("intervention") != "none"
        ):
            status = "manual_success"
        else:
            # platform_run_id is optional: ChatGPT exposes none, and the
            # operator accepts host-claimed scheduled runs bounded by the
            # slot's commit-timing window (2026-09-26 decision).
            committed = _parse(committed_at)
            if committed is None:
                status = "claimed_scheduled_unverified"
            elif (
                started is not None
                and max(started, committed) > slot + grace
            ):
                status = "autonomous_late"
            else:
                status = "autonomous_success"
    detail = {
        "slot": slot_text,
        "cycle_id": cycle_id or None,
        "candidate_path": row.get("path"),
        "commit": row.get("metadata"),
        "context": dict(context),
    }
    if schedule_errors:
        detail["schedule_errors"] = schedule_errors
    return status, detail


def _gate_receipt_facts(
    records: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    finalized = finalized_cycle_ids(records)
    facts: dict[str, dict[str, Any]] = {}
    for record in records:
        if record.get("record_type") != "cycle_receipt":
            continue
        payload = record.get("payload")
        if not isinstance(payload, Mapping):
            continue
        cycle_id = str(payload.get("cycle_id", "")).strip()
        if not cycle_id:
            continue
        reasons = []
        receipt_errors = validate_audit_receipt_record(record)
        reasons.extend(
            f"receipt_invalid:{error}"
            for error in receipt_errors
        )
        if cycle_id not in finalized:
            reasons.append("finalization_missing_or_invalid")
        if payload.get("evidence_completeness") == "partial":
            reasons.append("partial_receipt_excluded")
        # A focused run that parks its work item as blocked (the stopping
        # rule) completed its job; only full cycles must end "completed".
        parked_focused_work = (
            payload.get("mode") == "production-host-work-session"
            and payload.get("status") == "blocked"
        )
        if payload.get("status") != "completed" and not parked_focused_work:
            reasons.append(
                f"receipt_status:{payload.get('status')}"
            )
        # Operator decision 2026-10-24: a complete, finalized, on-time
        # focused-work cycle from fresh account evidence counts toward the
        # reliability Gates. full_cycle stays visible for reporting.
        facts[cycle_id] = {
            "full_cycle": payload.get("mode") != "production-host-work-session",
            "complete": not reasons,
            "reasons": reasons,
        }
    return facts


def _gate_result(
    rows: Sequence[Mapping[str, Any]],
    *,
    window_slots: int,
    required_complete: int,
    qualifying_field: str,
    require_accounted: bool,
) -> dict[str, Any]:
    window = list(rows[-window_slots:])
    slot_ids = [str(row["slot"]) for row in window]
    if len(window) < window_slots:
        return {
            "status": "pending",
            "window_slots": slot_ids,
            "mature_slot_count": len(window),
            "required_mature_slots": window_slots,
            "complete_count": sum(
                bool(row.get(qualifying_field)) for row in window
            ),
            "required_complete_count": required_complete,
            "reasons": [
                f"waiting_for_mature_slots:{len(window)}/{window_slots}"
            ],
        }
    unaccounted = [
        str(row["slot"])
        for row in window
        if not row.get("accounted")
    ]
    complete_count = sum(
        bool(row.get(qualifying_field)) for row in window
    )
    reasons = []
    if require_accounted and unaccounted:
        reasons.append(
            "unaccounted_slots:" + "|".join(unaccounted)
        )
    if complete_count < required_complete:
        reasons.append(
            "complete_receipt_threshold_not_met:"
            f"{complete_count}/{required_complete}"
        )
    if reasons:
        status = "blocked"
    else:
        status = "passed"
        reasons.append(
            "complete_receipt_threshold_met:"
            f"{complete_count}/{required_complete}"
        )
    return {
        "status": status,
        "window_slots": slot_ids,
        "mature_slot_count": len(window),
        "required_mature_slots": window_slots,
        "accounted_count": sum(
            bool(row.get("accounted")) for row in window
        ),
        "complete_count": complete_count,
        "required_complete_count": required_complete,
        "reasons": reasons,
    }


def _gate_rows(
    contract: Mapping[str, Any],
    event_records: Sequence[Mapping[str, Any]],
    records: Sequence[Mapping[str, Any]],
    *,
    activation: datetime,
    evaluated_through: datetime,
) -> list[dict[str, Any]]:
    task_id = str(contract.get("task_id", ""))
    receipt_facts = _gate_receipt_facts(records)
    events_by_slot: dict[str, dict[str, Any]] = {}
    for record in event_records:
        payload = record.get("payload")
        if (
            not isinstance(payload, Mapping)
            or str(payload.get("task_id", "")) != task_id
        ):
            continue
        slot_text = str(payload.get("slot", ""))
        if _parse(slot_text) is None:
            continue
        if record.get("record_type") == "schedule_publication":
            publication_status = payload.get(
                "status", "autonomous_success"
            )
            if publication_status not in SUCCESS_STATUSES:
                continue
            events_by_slot[slot_text] = {
                "source": "schedule_publication",
                "status": publication_status,
                "cycle_id": payload.get("cycle_id"),
                "scheduled_claim": (
                    publication_status == "autonomous_success"
                ),
                "schedule_errors": [],
            }
        elif (
            record.get("record_type") == "schedule_incident"
            and payload.get("state") == "opened"
            and events_by_slot.get(slot_text, {}).get("source")
            != "schedule_publication"
        ):
            context = payload.get("context")
            context = context if isinstance(context, Mapping) else {}
            events_by_slot[slot_text] = {
                "source": "schedule_incident",
                "status": str(payload.get("status", "")) or "unknown",
                "cycle_id": payload.get("cycle_id"),
                "scheduled_claim": (
                    context.get("trigger") == "scheduled"
                    and context.get("intervention") == "none"
                    and not payload.get("schedule_errors")
                ),
                "schedule_errors": list(
                    payload.get("schedule_errors") or ()
                ),
                "context": dict(context),
            }
    cadence = timedelta(minutes=int(contract["cadence_minutes"]))
    slots = []
    cursor = activation
    while cursor <= evaluated_through:
        slots.append(cursor)
        cursor += cadence

    rows = []
    for slot in slots:
        slot_text = slot.isoformat()
        detail = events_by_slot.get(slot_text)
        accounted = detail is not None
        detail = detail or {
            "status": "unaccounted",
            "cycle_id": None,
            "scheduled_claim": False,
            "schedule_errors": [],
        }
        status = str(detail["status"])
        cycle_id = str(detail.get("cycle_id", "") or "")
        context = detail.get("context")
        context = context if isinstance(context, Mapping) else {}
        receipt = receipt_facts.get(cycle_id)
        reasons = []
        if status == "missing":
            reasons.append("slot_missing")
        if not accounted:
            reasons.append("slot_unaccounted")
        if not cycle_id and status != "missing":
            reasons.append("cycle_id_missing")
        if receipt is None and cycle_id:
            reasons.append("complete_receipt_missing")
        elif receipt is not None:
            reasons.extend(receipt["reasons"])
        schedule_errors = detail.get("schedule_errors")
        if isinstance(schedule_errors, list):
            reasons.extend(
                f"schedule_context_invalid:{error}"
                for error in schedule_errors
            )
        if context and context.get("trigger") != "scheduled":
            reasons.append(
                f"trigger_not_scheduled:{context.get('trigger')}"
            )
        if context and context.get("intervention") != "none":
            reasons.append(
                f"intervention_present:{context.get('intervention')}"
            )
        promoted_complete = bool(
            receipt is not None and receipt["complete"]
        )
        scheduled_claim = detail.get("scheduled_claim") is True
        if promoted_complete and status != "autonomous_success":
            reasons.append(f"gate_a_publication_not_qualified:{status}")
        recorded_status = status
        # _slot_status credits these once a receipt and a finalization record
        # exist, without reading the receipt, so the immutable publication
        # can say success for a blocked, partial or invalid cycle. Project
        # the credit onto the receipt facts; the event keeps its label.
        if status in RECEIPT_CREDITED_STATUSES and not promoted_complete:
            status = RECEIPT_NOT_COMPLETE_STATUS
        row = {
            "slot": slot_text,
            "cycle_id": cycle_id or None,
            "status": status,
            "accounted": accounted,
            "promoted_complete": promoted_complete,
            "gate_a_qualifies": (
                promoted_complete and scheduled_claim
                and status == "autonomous_success"
            ),
            "reasons": sorted(set(reasons)),
        }
        if status != recorded_status:
            row["recorded_status"] = recorded_status
        rows.append(row)
    return rows


def _unavailable_gate_summary(reason: str) -> dict[str, Any]:
    return {
        "provenance": "host_claimed",
        "provenance_reason": (
            "Trigger and intervention are host-supplied. Gate A accepts a "
            "scheduled, intervention-free claim when the GitHub commit lands "
            "inside the slot grace window; no platform run ID is required."
        ),
        "activation_at": None,
        "evaluated_through": None,
        "reset_count": 0,
        "recent_resets": [],
        "audit_problems": [],
        "mature_slots": [],
        "mature_slots_not_shown": 0,
        "gate_a": {
            "status": "blocked",
            "window_slots": [],
            "mature_slot_count": 0,
            "required_mature_slots": GATE_A_WINDOW_SLOTS,
            "complete_count": 0,
            "required_complete_count": GATE_A_REQUIRED_COMPLETE,
            "reasons": [reason],
        },
        "gate_b": {
            "status": "blocked",
            "window_slots": [],
            "mature_slot_count": 0,
            "required_mature_slots": GATE_B_WINDOW_SLOTS,
            "accounted_count": 0,
            "complete_count": 0,
            "required_complete_count": GATE_B_REQUIRED_COMPLETE,
            "reasons": [reason],
        },
    }


def classify_gate_change(
    change_type: str,
    old_activation: datetime,
    new_activation: datetime,
) -> str:
    """Validate a declared change type against its activation effect."""
    if change_type not in GATE_CHANGE_TAXONOMY:
        raise ValueError("gate_change_type_invalid")
    activation_change = GATE_CHANGE_TAXONOMY[change_type][
        "activation_change"
    ]
    if activation_change == "must_advance":
        if new_activation <= old_activation:
            raise ValueError(
                f"{change_type}_must_advance_activation"
            )
    elif activation_change == "must_remain_unchanged" and (
        new_activation != old_activation
    ):
        raise ValueError("acceptance_only_must_preserve_activation")
    return change_type


def _gate_window_reset_id(
    task_id: str,
    *,
    old_activation_at: str,
    new_activation_at: str,
    triggering_reference: str,
) -> str:
    detail = hashlib.sha256(
        canonical_json({
            "old_activation_at": old_activation_at,
            "new_activation_at": new_activation_at,
            "triggering_reference": triggering_reference,
        }).encode("utf-8")
    ).hexdigest()
    return _event_id(
        task_id,
        "gate_window_reset",
        new_activation_at,
        detail,
    )


def _validate_gate_window_reset(
    record: Mapping[str, Any],
    contract: Mapping[str, Any],
) -> list[str]:
    payload = record.get("payload")
    if not isinstance(payload, Mapping):
        return ["payload_not_object"]
    errors = []
    if payload.get("schema_version") != SCHEDULE_EVENT_SCHEMA_VERSION:
        errors.append("schema_version")
    task_id = str(contract.get("task_id", ""))
    if payload.get("task_id") != task_id:
        errors.append("task_id")
    old_activation = _parse(payload.get("old_activation_at"))
    new_activation = _parse(payload.get("new_activation_at"))
    if old_activation is None:
        errors.append("old_activation_at")
    if new_activation is None:
        errors.append("new_activation_at")
    change_type = payload.get("change_type")
    if (
        old_activation is not None
        and new_activation is not None
        and isinstance(change_type, str)
    ):
        try:
            classify_gate_change(
                change_type,
                old_activation,
                new_activation,
            )
        except ValueError as error:
            errors.append(str(error))
    elif change_type not in GATE_CHANGE_TAXONOMY:
        errors.append("change_type")
    if change_type == "acceptance_only":
        errors.append("acceptance_only_is_not_a_reset")
    if old_activation is not None and _slot_number(
        contract, old_activation
    ) is None:
        errors.append("old_activation_at_not_aligned")
    if new_activation is not None and _slot_number(
        contract, new_activation
    ) is None:
        errors.append("new_activation_at_not_aligned")
    for field in ("reason", "triggering_reference", "actor"):
        if (
            not isinstance(payload.get(field), str)
            or not str(payload[field]).strip()
        ):
            errors.append(field)
    if payload.get("actor") != record.get("agent"):
        errors.append("actor_agent_mismatch")

    prior = payload.get("prior_window_summary")
    if not isinstance(prior, Mapping):
        errors.append("prior_window_summary")
    else:
        if "evaluated_through" in prior:
            evaluated_through = _parse(prior.get("evaluated_through"))
            if evaluated_through is None:
                errors.append("prior_evaluated_through")
            elif (
                old_activation is not None
                and new_activation is not None
                and not old_activation <= evaluated_through < new_activation
            ):
                errors.append("prior_evaluated_through_outside_window")
        for gate_name in ("gate_a", "gate_b"):
            gate = prior.get(gate_name)
            if not isinstance(gate, Mapping):
                errors.append(f"prior_{gate_name}")
                continue
            slot_count = gate.get("slot_count")
            complete_count = gate.get("complete_count")
            if (
                not isinstance(slot_count, int)
                or isinstance(slot_count, bool)
                or slot_count < 0
            ):
                errors.append(f"prior_{gate_name}_slot_count")
            if (
                not isinstance(complete_count, int)
                or isinstance(complete_count, bool)
                or complete_count < 0
            ):
                errors.append(f"prior_{gate_name}_complete_count")
            if (
                isinstance(slot_count, int)
                and not isinstance(slot_count, bool)
                and isinstance(complete_count, int)
                and not isinstance(complete_count, bool)
                and complete_count > slot_count
            ):
                errors.append(f"prior_{gate_name}_complete_exceeds_slots")

    if old_activation is not None and new_activation is not None:
        expected_id = _gate_window_reset_id(
            task_id,
            old_activation_at=old_activation.isoformat(),
            new_activation_at=new_activation.isoformat(),
            triggering_reference=str(
                payload.get("triggering_reference", "")
            ).strip(),
        )
        if record.get("record_id") != expected_id:
            errors.append("record_id")
    return sorted(set(errors))


def _extract_gate_window_resets(
    event_records: Sequence[Mapping[str, Any]],
    contract: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], int, list[str]]:
    resets: list[dict[str, Any]] = []
    audit_problems: list[str] = []
    reset_records: list[Mapping[str, Any]] = []
    task_id = str(contract.get("task_id", ""))
    for record in event_records:
        if record.get("record_type") != "gate_window_reset":
            continue
        payload = record.get("payload")
        if (
            isinstance(payload, Mapping)
            and payload.get("task_id") not in {None, "", task_id}
        ):
            continue
        reset_records.append(record)
        problems = _validate_gate_window_reset(record, contract)
        record_id = str(record.get("record_id", "unknown"))
        audit_problems.extend(
            f"gate_window_reset_invalid:{record_id}:{problem}"
            for problem in problems
        )
        if problems:
            continue
        payload = record["payload"]
        resets.append({
            "record_id": record_id,
            "created_at": record.get("created_at"),
            "old_activation_at": payload["old_activation_at"],
            "new_activation_at": payload["new_activation_at"],
            "change_type": payload["change_type"],
            "reason": payload["reason"],
            "triggering_reference": payload["triggering_reference"],
            "actor": payload["actor"],
            "prior_window_summary": payload["prior_window_summary"],
        })
    resets.sort(
        key=lambda reset: (
            _parse(reset.get("created_at"))
            or datetime.min.replace(tzinfo=timezone.utc)
        ),
        reverse=True,
    )
    return (
        resets[:RECENT_RESET_RECORD_LIMIT],
        len(reset_records),
        audit_problems,
    )


def _has_schedule_evidence_before_activation(
    event_records: Sequence[Mapping[str, Any]],
    task_id: str,
    activation: datetime,
) -> bool:
    for record in event_records:
        if record.get("record_type") not in {
            "schedule_incident",
            "schedule_publication",
        }:
            continue
        payload = record.get("payload")
        if (
            not isinstance(payload, Mapping)
            or str(payload.get("task_id", "")) != task_id
        ):
            continue
        slot = _parse(payload.get("slot"))
        if slot is not None and slot < activation:
            return True
    return False


def _ledger_outcome(row: Mapping[str, Any] | None) -> str | None:
    """accepted, refused, missing or incident for one gate row; None when
    the ledger has no outcome for the slot (before activation or
    unaccounted)."""
    if row is None or not row.get("accounted"):
        return None
    # A published file was accepted even when its receipt is not complete.
    status = str(row.get("recorded_status") or row.get("status", ""))
    if status in SUCCESS_STATUSES:
        return "accepted"
    if status in {"refused", "missing"}:
        return status
    return "incident"


def _claimed_landed(claim: Any) -> bool | None:
    word = claim.strip() if isinstance(claim, str) else ""
    if word == "landed":
        return True
    if word.split(":", 1)[0] in PRIOR_RUN_FAILURE_WORDS:
        return False
    return None


def _prior_run_claim(
    root: Path, cycle_id: str, receipt: Mapping[str, Any],
) -> Any:
    host = receipt.get("host")
    name = str(host.get("input") or "") if isinstance(host, Mapping) else ""
    name = name or f"{cycle_id}.json"
    if Path(name).name != name:
        return None
    try:
        data = load_input_data(root / "host_input" / name, profile_root=root)
    except (OSError, ValueError):
        return None
    context = data.get("schedule_context") if isinstance(data, Mapping) else None
    return (context.get("prior_run_outcome")
            if isinstance(context, Mapping) else None)


def _prior_run_reports(
    root: Path,
    contract: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
    records: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Read-side check of host-task.md prior_run_outcome (STRICT-CORE HELPERS). Each accepted
    cycle's schedule_context.prior_run_outcome is compared with the ledger
    outcome of the slot before its own: ``landed`` agrees with a slot that
    has a file (accepted, refused or incident), a failure word with a
    missing one. A claim outside that vocabulary, or a slot the ledger has
    no outcome for, is unknown. Nothing is persisted."""
    receipts: dict[str, Mapping[str, Any]] = {}
    for record in records:
        payload = record.get("payload")
        if (record.get("record_type") == "cycle_receipt"
                and isinstance(payload, Mapping)):
            cycle_id = str(payload.get("cycle_id", "")).strip()
            if cycle_id:
                receipts[cycle_id] = payload
    by_slot = {str(row["slot"]): row for row in rows}
    cadence = timedelta(minutes=int(contract["cadence_minutes"]))
    counts = {"agree": 0, "disagree": 0, "unknown": 0}
    landed_on_missing = 0
    disagreements: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        cycle_id = str(row.get("cycle_id") or "")
        receipt = receipts.get(cycle_id)
        slot = _parse(row.get("slot"))
        if receipt is None or slot is None or cycle_id in seen:
            continue
        seen.add(cycle_id)
        claim = _prior_run_claim(root, cycle_id, receipt)
        claimed = _claimed_landed(claim)
        ledger = _ledger_outcome(by_slot.get((slot - cadence).isoformat()))
        if claimed is None or ledger is None:
            counts["unknown"] += 1
        elif claimed == (ledger != "missing"):
            counts["agree"] += 1
        else:
            counts["disagree"] += 1
            landed_on_missing += int(claimed)
            disagreements.append({
                "cycle_id": cycle_id,
                "claimed": str(claim).strip()[:PRIOR_RUN_CLAIM_MAX_CHARS],
                "ledger": ledger,
            })
    return {
        "scope": "accepted_cycles_since_activation",
        **counts,
        "landed_on_missing_slot": landed_on_missing,
        "recent_disagreements": disagreements[-PRIOR_RUN_DISAGREEMENTS_SHOWN:],
        "disagreements_not_shown": max(
            0, len(disagreements) - PRIOR_RUN_DISAGREEMENTS_SHOWN),
        "rule": (
            "Claim vs the prior slot: landed needs a file there (accepted, "
            "refused, incident); a failure word needs none (missing). A "
            "404 read-back is not landed."
        ),
    }


def reliability_gate_summary(
    profile_root: Path | str,
    *,
    records: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Derive Gate A and Gate B from durable schedule and receipt evidence."""
    root = Path(profile_root).resolve()
    try:
        contract = load_schedule_contract(root)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        return _unavailable_gate_summary(
            f"schedule_contract_invalid:{type(error).__name__}"
        )
    if contract is None or contract.get("enabled") is not True:
        return _unavailable_gate_summary("schedule_contract_unavailable")

    activation = _parse(contract.get("reliability_gate_activation_at"))
    if activation is None:
        return _unavailable_gate_summary(
            "reliability_gate_activation_at_missing"
        )
    if _slot_number(contract, activation) is None:
        return _unavailable_gate_summary(
            "reliability_gate_activation_at_not_aligned"
        )

    events_path = root / "runs" / "SCHEDULE_EVENTS.jsonl"
    events = AuditJournal(events_path)
    try:
        validation = events.validate()
        event_records = events.read()
    except (OSError, ValueError, json.JSONDecodeError) as error:
        return _unavailable_gate_summary(
            f"schedule_event_ledger_invalid:{type(error).__name__}"
        )
    if not validation["valid"]:
        return _unavailable_gate_summary("schedule_event_chain_invalid")
    task_id = str(contract.get("task_id", ""))
    resets, reset_count, audit_problems = _extract_gate_window_resets(
        event_records,
        contract,
    )
    matching_reset = any(
        _parse(reset.get("new_activation_at")) == activation
        for reset in resets
    )
    if (
        not matching_reset
        and _has_schedule_evidence_before_activation(
            event_records,
            task_id,
            activation,
        )
    ):
        audit_problems.append(
            "gate_activation_changed_without_matching_reset"
        )
    evaluated = [
        parsed
        for record in event_records
        if record.get("record_type") == "watchdog_heartbeat"
        and isinstance(record.get("payload"), Mapping)
        and str(record["payload"].get("task_id", "")) == task_id
        and (
            parsed := _parse(record["payload"].get("evaluated_through"))
        ) is not None
    ]
    if not evaluated:
        summary = _unavailable_gate_summary(
            "schedule_ledger_not_evaluated"
        )
        summary["activation_at"] = activation.isoformat()
        summary["gate_a"]["status"] = "pending"
        summary["gate_b"]["status"] = "pending"
        summary["reset_count"] = reset_count
        summary["recent_resets"] = resets
        summary["audit_problems"] = sorted(set(audit_problems))
        return summary
    evaluated_through = max(evaluated)

    rows = _gate_rows(
        contract,
        event_records,
        records,
        activation=activation,
        evaluated_through=evaluated_through,
    )

    gate_a = _gate_result(
        rows,
        window_slots=GATE_A_WINDOW_SLOTS,
        required_complete=GATE_A_REQUIRED_COMPLETE,
        qualifying_field="gate_a_qualifies",
        require_accounted=False,
    )
    gate_a["provenance"] = "host_claimed"
    gate_b = _gate_result(
        rows,
        window_slots=GATE_B_WINDOW_SLOTS,
        required_complete=GATE_B_REQUIRED_COMPLETE,
        qualifying_field="promoted_complete",
        require_accounted=True,
    )
    shown = rows[-GATE_B_WINDOW_SLOTS:]
    statuses: dict[str, int] = {}
    for row in rows:
        status = str(row["status"])
        statuses[status] = statuses.get(status, 0) + 1
    return {
        "provenance": "host_claimed",
        "provenance_reason": (
            "Trigger and intervention are host-supplied. Gate A accepts a "
            "scheduled, intervention-free claim when the GitHub commit lands "
            "inside the slot grace window; no platform run ID is required."
        ),
        "activation_at": activation.isoformat(),
        "evaluated_through": evaluated_through.isoformat(),
        "reset_count": reset_count,
        "recent_resets": resets,
        "audit_problems": sorted(set(audit_problems)),
        "mature_slots": shown,
        "mature_slots_not_shown": max(0, len(rows) - len(shown)),
        "slot_outcomes": {
            "scope": "since_activation",
            "expected": len(rows),
            "accounted": sum(bool(row["accounted"]) for row in rows),
            "opened": sum(
                bool(row["accounted"] and row["cycle_id"])
                for row in rows
            ),
            "promoted_complete": sum(
                bool(row["promoted_complete"]) for row in rows
            ),
            # Opened = promoted_complete + refused + opened_not_complete
            # unless a slot is double counted (refused yet promoted).
            "opened_not_complete": sum(
                bool(
                    row["accounted"] and row["cycle_id"]
                    and not row["promoted_complete"]
                    and row["status"] != "refused"
                )
                for row in rows
            ),
            "refused": statuses.get("refused", 0),
            "missing": statuses.get("missing", 0),
            "statuses": dict(sorted(statuses.items())),
        },
        "prior_run_reports": _prior_run_reports(
            root, contract, rows, records),
        "gate_a": gate_a,
        "gate_b": gate_b,
    }


def run_watchdog(
    profile_root: Path | str,
    *,
    now: datetime | None = None,
    metadata_reader: Callable[
        [Path, Path], Mapping[str, Any] | None
    ] = _git_metadata,
    staging_reader: Callable[
        [Path, Path], Mapping[str, Any] | None
    ] | None = None,
    max_slots: int = DEFAULT_MAX_SLOTS_PER_RUN,
    workflow_version: int | None = WATCHDOG_WORKFLOW_VERSION,
    configuration_reader: Callable[
        [Path], Mapping[str, Any]
    ] = _configuration_identity,
) -> dict[str, Any]:
    root = Path(profile_root).resolve()
    contract = load_schedule_contract(root)
    if contract is None or contract.get("enabled") is not True:
        return {"enabled": False, "healthy": True, "slots": []}
    if (
        workflow_version is None
        or workflow_version < int(contract["min_workflow_version"])
    ):
        raise ValueError(
            "schedule_watchdog_workflow_version_too_old:"
            f"{workflow_version}:"
            f"{contract['min_workflow_version']}"
        )
    configuration = dict(configuration_reader(root))
    configuration_problems = _configuration_problems(
        contract,
        configuration,
    )
    events_path = root / "runs" / "SCHEDULE_EVENTS.jsonl"
    journal = AuditJournal(events_path)
    validation = journal.validate()
    if not validation["valid"]:
        raise ValueError(f"schedule_event_chain_invalid:{validation}")
    prior = journal.read()
    last_evaluated = None
    for record in prior:
        payload = record.get("payload")
        if (
            record.get("record_type") == "watchdog_heartbeat"
            and isinstance(payload, Mapping)
        ):
            parsed = _parse(payload.get("evaluated_through"))
            if parsed is not None:
                last_evaluated = parsed
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    slots, backlog = expected_slots(
        contract,
        after=last_evaluated,
        now=current,
        limit=max_slots,
    )
    from .integrity import load_journal_records

    # Test readers fake promotion metadata; keep the real git lookup only
    # for the real git reader so injected timing stays authoritative.
    staging_reader = staging_reader or (
        _git_staging_metadata
        if metadata_reader is _git_metadata
        else (lambda _root, _path: None)
    )
    if (
        metadata_reader is _git_metadata
        or staging_reader is _git_staging_metadata
    ):
        batched = _BatchedGitReaders(root)
        if metadata_reader is _git_metadata:
            metadata_reader = batched.metadata
        if staging_reader is _git_staging_metadata:
            staging_reader = batched.staging_metadata
    candidates = _candidate_rows(
        root,
        metadata_reader=metadata_reader,
        contract=contract,
        staging_reader=staging_reader,
    )
    records = load_journal_records(root / "audit")
    by_cycle = _audit_by_cycle(records)
    prior_ids = {
        str(record.get("record_id", ""))
        for record in prior
    }
    terminal_slots = {
        str(record["payload"].get("slot"))
        for record in prior
        if record.get("record_type") == "schedule_incident"
        and isinstance(record.get("payload"), Mapping)
        and record["payload"].get("state") in {
            "recovered",
            "acknowledged",
            "expired_unresolved",
        }
    }
    open_slots = {
        parsed
        for record in prior
        if record.get("record_type") == "schedule_incident"
        and isinstance(record.get("payload"), Mapping)
        and record["payload"].get("state") == "opened"
        and str(record["payload"].get("slot")) not in terminal_slots
        and (parsed := _parse(record["payload"].get("slot"))) is not None
    }
    slots = sorted(set(slots) | open_slots)
    current_incidents = []
    results = []
    acknowledged_slots = {
        str(record["payload"].get("slot"))
        for record in prior
        if record.get("record_type") == "schedule_incident"
        and isinstance(record.get("payload"), Mapping)
        and record["payload"].get("state") == "acknowledged"
    }
    for slot in slots:
        status, detail = _slot_status(
            slot,
            candidates,
            by_cycle,
            contract,
        )
        results.append({"slot": slot.isoformat(), "status": status, **detail})
        incident_id = _event_id(
            str(contract["task_id"]),
            "incident_opened",
            slot.isoformat(),
            status,
        )
        recovered_prefix = _event_id(
            str(contract["task_id"]),
            "incident_recovered",
            slot.isoformat(),
        )
        if status in SUCCESS_STATUSES:
            commit = detail.get("commit")
            candidate_path = detail.get("candidate_path")
            commit_sha = (
                str(commit.get("commit_sha", ""))
                if isinstance(commit, Mapping)
                else ""
            )
            if commit_sha and candidate_path:
                candidate_file = root / str(candidate_path)
                content_digest = (
                    hashlib.sha256(candidate_file.read_bytes()).hexdigest()
                    if candidate_file.is_file()
                    else None
                )
                publication_id = _event_id(
                    str(contract["task_id"]),
                    "publication_observed",
                    slot.isoformat(),
                    commit_sha,
                )
                if publication_id not in prior_ids:
                    journal.append_idempotent(
                        record_id=publication_id,
                        record_type="schedule_publication",
                        agent="schedule-watchdog",
                        payload={
                            "schema_version": SCHEDULE_EVENT_SCHEMA_VERSION,
                            "task_id": contract["task_id"],
                            "slot": slot.isoformat(),
                            "cycle_id": detail.get("cycle_id"),
                            "commit_sha": commit_sha,
                            "path": candidate_path,
                            "content_sha256": content_digest,
                            "observed_at": current.isoformat(),
                        },
                    )
            opened = [
                record for record in prior
                if record.get("record_type") == "schedule_incident"
                and isinstance(record.get("payload"), Mapping)
                and record["payload"].get("slot") == slot.isoformat()
                and record["payload"].get("state") == "opened"
            ]
            if opened and recovered_prefix not in prior_ids:
                journal.append_idempotent(
                    record_id=recovered_prefix,
                    record_type="schedule_incident",
                    agent="schedule-watchdog",
                    payload={
                        "schema_version": SCHEDULE_EVENT_SCHEMA_VERSION,
                        "task_id": contract["task_id"],
                        "slot": slot.isoformat(),
                        "state": "recovered",
                        "status": status,
                        "observed_at": current.isoformat(),
                    },
                )
        else:
            window = timedelta(
                hours=int(contract["accounting_window_hours"])
            )
            expired = current - slot > window
            if not expired and slot.isoformat() not in acknowledged_slots:
                current_incidents.append({
                    "slot": slot.isoformat(),
                    "status": status,
                })
            if incident_id not in prior_ids:
                journal.append_idempotent(
                    record_id=incident_id,
                    record_type="schedule_incident",
                    agent="schedule-watchdog",
                    payload={
                        "schema_version": SCHEDULE_EVENT_SCHEMA_VERSION,
                        "task_id": contract["task_id"],
                        "slot": slot.isoformat(),
                        "state": "opened",
                        "status": status,
                        "observed_at": current.isoformat(),
                        **detail,
                    },
                )
            expiry_id = _event_id(
                str(contract["task_id"]),
                "incident_expired",
                slot.isoformat(),
            )
            if expired and expiry_id not in prior_ids:
                journal.append_idempotent(
                    record_id=expiry_id,
                    record_type="schedule_incident",
                    agent="schedule-watchdog",
                    payload={
                        "schema_version": SCHEDULE_EVENT_SCHEMA_VERSION,
                        "task_id": contract["task_id"],
                        "slot": slot.isoformat(),
                        "state": "expired_unresolved",
                        "status": status,
                        "observed_at": current.isoformat(),
                    },
                )
    if configuration_problems:
        config_id = _event_id(
            str(contract["task_id"]),
            "configuration_incident",
            current.isoformat(),
            ",".join(configuration_problems),
        )
        journal.append_idempotent(
            record_id=config_id,
            record_type="schedule_configuration_incident",
            agent="schedule-watchdog",
            payload={
                "schema_version": SCHEDULE_EVENT_SCHEMA_VERSION,
                "task_id": contract["task_id"],
                "observed_at": current.isoformat(),
                "problems": configuration_problems,
                "expected": {
                    key: contract.get(key)
                    for key in configuration
                },
                "actual": configuration,
            },
        )
    evaluated_through = max(
        (
            value for value in (
                last_evaluated,
                slots[-1] if slots else None,
            )
            if value is not None
        ),
        default=None,
    )
    journal.append_idempotent(
        record_id=_event_id(
            str(contract["task_id"]),
            "watchdog_heartbeat",
            current.isoformat(),
        ),
        record_type="watchdog_heartbeat",
        agent="schedule-watchdog",
        payload={
            "schema_version": SCHEDULE_EVENT_SCHEMA_VERSION,
            "task_id": contract["task_id"],
            "observed_at": current.isoformat(),
            "evaluated_through": (
                evaluated_through.isoformat()
                if evaluated_through is not None
                else None
            ),
            "backlog_remaining": backlog,
            "configuration_problems": configuration_problems,
        },
    )
    return {
        "enabled": True,
        "healthy": (
            not current_incidents
            and not backlog
            and not configuration_problems
        ),
        "slots": results,
        "current_incidents": current_incidents,
        "backlog_remaining": backlog,
        "configuration_problems": configuration_problems,
        "evaluated_through": (
            evaluated_through.isoformat()
            if evaluated_through is not None
            else None
        ),
    }


def acknowledge_incident(
    profile_root: Path | str,
    *,
    slot: str,
    reason: str,
    actor: str,
    observed_at: datetime | None = None,
) -> dict[str, Any]:
    root = Path(profile_root)
    contract = load_schedule_contract(root)
    if contract is None or contract.get("enabled") is not True:
        raise ValueError("schedule_contract_not_enabled")
    parsed_slot = _parse(slot)
    if parsed_slot is None or _slot_number(contract, parsed_slot) is None:
        raise ValueError("schedule_ack_slot_invalid")
    if len(reason.strip()) < 20:
        raise ValueError("schedule_ack_reason_too_short")
    if not actor.strip():
        raise ValueError("schedule_ack_actor_required")
    current = (observed_at or datetime.now(timezone.utc)).astimezone(
        timezone.utc
    )
    journal = AuditJournal(root / "runs" / "SCHEDULE_EVENTS.jsonl")
    record, _ = journal.append_idempotent(
        record_id=_event_id(
            str(contract["task_id"]),
            "incident_acknowledged",
            parsed_slot.isoformat(),
            hashlib.sha256(reason.strip().encode("utf-8")).hexdigest(),
        ),
        record_type="schedule_incident",
        agent=actor.strip(),
        payload={
            "schema_version": SCHEDULE_EVENT_SCHEMA_VERSION,
            "task_id": contract["task_id"],
            "slot": parsed_slot.isoformat(),
            "state": "acknowledged",
            "reason": reason.strip(),
            "observed_at": current.isoformat(),
        },
    )
    return record


def check_watchdog_heartbeat(
    profile_root: Path | str,
    *,
    now: datetime | None = None,
    # 4.0h default: the account-schedule cron runs every 2h, and a GitHub
    # Actions scheduled-dispatch delay of up to ~1h has been observed in
    # practice, so a 3.0h threshold left no margin (2h + 1h = 3h sat
    # exactly at the alarm boundary). 4.0h keeps a real margin above the
    # documented worst case instead of relying on strict '>' at the edge.
    max_age_hours: float = 4.0,
) -> list[str]:
    root = Path(profile_root)
    contract = load_schedule_contract(root)
    if contract is None or contract.get("enabled") is not True:
        return []
    journal = AuditJournal(root / "runs" / "SCHEDULE_EVENTS.jsonl")
    newest = None
    for record in journal.read():
        if record.get("record_type") != "watchdog_heartbeat":
            continue
        payload = record.get("payload")
        stamp = (
            _parse(payload.get("observed_at"))
            if isinstance(payload, Mapping)
            else None
        )
        if stamp is not None and (newest is None or stamp > newest):
            newest = stamp
    if newest is None:
        return ["schedule_watchdog_heartbeat_missing"]
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    age = (current - newest).total_seconds() / 3600
    if age > max_age_hours:
        return [f"schedule_watchdog_heartbeat_stale:{age:.1f}h"]
    return []


def derive_prior_gate_window_summary(
    profile_root: Path | str,
    *,
    old_activation_at: str,
    evaluated_through_at: str,
    records: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Derive the discarded gate window from its original activation."""
    root = Path(profile_root).resolve()
    contract = load_schedule_contract(root)
    if contract is None or contract.get("enabled") is not True:
        raise ValueError("schedule_contract_not_enabled")
    old_activation = _parse(old_activation_at)
    evaluated_through = _parse(evaluated_through_at)
    if old_activation is None or evaluated_through is None:
        raise ValueError("prior_gate_window_timestamp_invalid")
    if _slot_number(contract, old_activation) is None:
        raise ValueError("prior_gate_window_activation_not_aligned")
    if _slot_number(contract, evaluated_through) is None:
        raise ValueError("prior_gate_window_evaluation_not_aligned")
    if evaluated_through < old_activation:
        raise ValueError("prior_gate_window_evaluation_before_activation")

    events = AuditJournal(root / "runs" / "SCHEDULE_EVENTS.jsonl")
    validation = events.validate()
    if not validation["valid"]:
        raise ValueError("schedule_event_chain_invalid")
    rows = _gate_rows(
        contract,
        events.read(),
        records,
        activation=old_activation,
        evaluated_through=evaluated_through,
    )
    gate_a = _gate_result(
        rows,
        window_slots=GATE_A_WINDOW_SLOTS,
        required_complete=GATE_A_REQUIRED_COMPLETE,
        qualifying_field="gate_a_qualifies",
        require_accounted=False,
    )
    gate_b = _gate_result(
        rows,
        window_slots=GATE_B_WINDOW_SLOTS,
        required_complete=GATE_B_REQUIRED_COMPLETE,
        qualifying_field="promoted_complete",
        require_accounted=True,
    )
    return {
        "evaluated_through": evaluated_through.isoformat(),
        "gate_a": {
            "slot_count": gate_a["mature_slot_count"],
            "complete_count": gate_a["complete_count"],
        },
        "gate_b": {
            "slot_count": gate_b["mature_slot_count"],
            "complete_count": gate_b["complete_count"],
        },
    }


def record_gate_window_reset(
    profile_root: Path | str,
    *,
    change_type: str,
    old_activation_at: str,
    new_activation_at: str,
    reason: str,
    triggering_reference: str,
    prior_evaluated_through_at: str,
    records: Sequence[Mapping[str, Any]],
    actor: str,
) -> dict[str, Any]:
    """Append one validated behavior-changing gate-window reset."""
    root = Path(profile_root).resolve()
    contract = load_schedule_contract(root)
    if contract is None or contract.get("enabled") is not True:
        raise ValueError("schedule_contract_not_enabled")
    old_parsed = _parse(old_activation_at)
    new_parsed = _parse(new_activation_at)
    if old_parsed is None or new_parsed is None:
        raise ValueError("gate_reset_activation_timestamp_invalid")
    classify_gate_change(change_type, old_parsed, new_parsed)
    current_activation = _parse(
        contract.get("reliability_gate_activation_at")
    )
    if new_parsed != current_activation:
        raise ValueError("gate_reset_new_activation_not_current")
    normalized_reason = (
        reason.strip() if isinstance(reason, str) else ""
    )
    normalized_reference = (
        triggering_reference.strip()
        if isinstance(triggering_reference, str)
        else ""
    )
    normalized_actor = (
        actor.strip() if isinstance(actor, str) else ""
    )
    prior_window_summary = derive_prior_gate_window_summary(
        root,
        old_activation_at=old_parsed.isoformat(),
        evaluated_through_at=prior_evaluated_through_at,
        records=records,
    )
    payload = {
        "schema_version": SCHEDULE_EVENT_SCHEMA_VERSION,
        "task_id": contract["task_id"],
        "change_type": change_type,
        "old_activation_at": old_parsed.isoformat(),
        "new_activation_at": new_parsed.isoformat(),
        "reason": normalized_reason,
        "triggering_reference": normalized_reference,
        "prior_window_summary": prior_window_summary,
        "actor": normalized_actor,
    }
    record_id = _gate_window_reset_id(
        str(contract["task_id"]),
        old_activation_at=old_parsed.isoformat(),
        new_activation_at=new_parsed.isoformat(),
        triggering_reference=normalized_reference,
    )
    candidate = {
        "record_id": record_id,
        "record_type": "gate_window_reset",
        "agent": normalized_actor,
        "payload": payload,
    }
    problems = _validate_gate_window_reset(candidate, contract)
    if problems:
        raise ValueError(
            "gate_window_reset_invalid:" + ",".join(problems)
        )
    journal = AuditJournal(root / "runs" / "SCHEDULE_EVENTS.jsonl")
    record = journal.append(
        record_id=record_id,
        record_type="gate_window_reset",
        agent=normalized_actor,
        payload=payload,
    )
    return record


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile-root", default=".")
    parser.add_argument("--check-heartbeat-only", action="store_true")
    parser.add_argument("--workflow-version", type=int)
    parser.add_argument("--ack-slot")
    parser.add_argument("--ack-reason")
    parser.add_argument("--ack-actor")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(
        sys.argv[1:] if argv is None else list(argv)
    )
    if args.ack_slot:
        if not args.ack_reason or not args.ack_actor:
            parser.error("--ack-slot requires --ack-reason and --ack-actor")
        result = acknowledge_incident(
            args.profile_root,
            slot=args.ack_slot,
            reason=args.ack_reason,
            actor=args.ack_actor,
        )
        result = {"healthy": True, "record": result}
    elif args.check_heartbeat_only:
        problems = check_watchdog_heartbeat(args.profile_root)
        result = {"healthy": not problems, "problems": problems}
    else:
        result = run_watchdog(
            args.profile_root,
            workflow_version=args.workflow_version,
        )
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(json.dumps(result, sort_keys=True))
    return 0 if result.get("healthy") else 1


if __name__ == "__main__":
    raise SystemExit(main())
