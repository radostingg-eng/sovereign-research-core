"""runtime.run_observations: executor identity and host-run effort.

The repositories below are throwaway git repos; every cycle, time and call is
invented."""
import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest

from .run_observations import host_run_metrics, runtime_identity
from .semantic_candidate import SEMANTIC_INPUT_SCHEMA_VERSION
from .run_phase_timing import phase_measurements


def git(root: Path, *args: str, date: str | None = None) -> str:
    env = dict(os.environ)
    if date:
        env.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
    return subprocess.run(["git", *args], cwd=root, env=env, check=True,
                          capture_output=True, text=True).stdout.strip()


def commit(root: Path, files: dict[str, str], message: str,
           date: str | None = None) -> str:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    git(root, "add", *files)
    git(root, "commit", "-q", "-m", message, date=date)
    return git(root, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q", "--initial-branch=main")
    git(tmp_path, "config", "user.name", "test")
    git(tmp_path, "config", "user.email", "test@example.com")
    core = commit(tmp_path, {
        "runtime/engine.py": "x = 1\n",
        "prompts/host-standing-schedule.md": "standing prompt\n",
    }, "core")
    return tmp_path, core


def contract(core: str, prompt_sha: str) -> str:
    return json.dumps({
        "schema_version": 1, "enabled": True, "task_id": "t",
        "task_name": "t", "timezone": "Europe/Prague",
        "cadence_minutes": 60, "anchor_at": "2026-10-01T00:57:00+00:00",
        "grace_minutes": 30, "source_max_age_minutes": 30,
        "accounting_window_hours": 48, "min_workflow_version": 2,
        "effective_core_commit": core,
        "effective_host_input_schema_version": SEMANTIC_INPUT_SCHEMA_VERSION,
        "effective_prompt_sha256": prompt_sha,
    })


@pytest.mark.parametrize("pinned_elsewhere", [False, True])
def test_identity_records_actual_beside_enabled(repo, pinned_elsewhere):
    root, core = repo
    prompt_sha = hashlib.sha256(b"standing prompt\n").hexdigest()
    pin = "f" * 40 if pinned_elsewhere else core
    # A SCHEDULE.json commit does not move the effective core commit.
    head = commit(root, {"runs/SCHEDULE.json": contract(pin, prompt_sha)},
                  "pin")

    identity = runtime_identity(root)

    assert identity["checkout_commit"] == head
    assert identity["actual"]["effective_core_commit"] == core
    assert identity["actual"]["effective_prompt_sha256"] == prompt_sha
    assert identity["enabled"]["effective_core_commit"] == pin
    if pinned_elsewhere:
        assert identity["matches"] is False
        assert identity["problems"] == [
            "schedule_configuration_mismatch:effective_core_commit"]
    else:
        assert identity["matches"] is True
        assert identity["problems"] == []


def test_identity_with_unreadable_contract_is_recorded_not_raised(repo):
    root, core = repo
    (root / "runs").mkdir()
    (root / "runs" / "SCHEDULE.json").write_text("{not json", encoding="utf-8")

    identity = runtime_identity(root)

    assert identity["actual"]["effective_core_commit"] == core
    assert identity["enabled"] is None
    assert identity["matches"] is False
    assert identity["problems"] == ["schedule_contract_unreadable"]


def call(n: int) -> dict:
    return {"tool_call_id": f"c{n}", "action": "web.search"}


def test_metrics_measure_the_staged_candidate(repo):
    root, _ = repo
    candidate = {
        "cycle_id": "cycle-20261027T095800Z-x1",
        "schedule_context": {"started_at": "2026-10-27T09:58:00+00:00",
                             "source_observed_at": "2026-10-27T10:10:00Z"},
        "evidence_calls": [call(1), call(2)],
        "market_scout_report": {"tool_calls": [call(3)]},
        "research": [{"tool_calls": [call(4), call(5)]}, {"tool_calls": []}],
    }
    text = json.dumps(candidate, indent=1)
    staged = "host_staging/cycle-20261027T095800Z-x1.semantic.json"
    sha = commit(root, {staged: text}, "Stage x1",
                 date="2026-10-27T10:20:00+00:00")
    # Intake later rewrites the input and moves the staged file away; the
    # metrics read the host's own commit, not the current tree.
    git(root, "rm", "-q", staged)
    commit(root, {"host_input/cycle-20261027T095800Z-x1.json": "{}"},
           "host intake")

    metrics = host_run_metrics(
        root, root / "host_input" / "cycle-20261027T095800Z-x1.json",
        {"research": [{"tool_calls": [call(9)]}]})

    assert metrics["staged"] == {"path": staged, "commit_sha": sha,
                                 "committed_at": "2026-10-27T10:20:00Z"}
    assert metrics["candidate_bytes"] == len(text.encode("utf-8"))
    assert metrics["counted_from"] == "staged_candidate"
    assert metrics["tool_calls"] == {"evidence": 2, "market_scout": 1,
                                     "research": 2, "total": 5}
    assert metrics["started_to_staged_seconds"] == 22 * 60
    assert metrics["observed_to_staged_seconds"] == 10 * 60
    assert metrics["unavailable"] == {
        "read_bytes": "host_reads_not_observable",
        "model_calls": "not_reported_by_host_platform",
        "post_staging_duration": "no_repository_trace",
    }


def test_metrics_without_a_staging_commit_name_what_is_missing(repo):
    root, _ = repo
    document = {
        "schedule_context": {"started_at": "2026-10-27T09:58:00+00:00"},
        "evidence_calls": [{"producer": "portfolio", "call": call(1)}],
        "cognitive_stages": [{"stage_id": "market_scout", "output": {
            "market_scout_report": {"tool_calls": [call(2), call(3)]}}}],
        "research": [{"tool_calls": [call(4)]}],
    }

    metrics = host_run_metrics(root, root / "host_input" / "cycle-y.json",
                               document)

    assert metrics["staged"] is None
    assert metrics["candidate_bytes"] is None
    assert metrics["counted_from"] == "host_input"
    assert metrics["tool_calls"] == {"evidence": 1, "market_scout": 2,
                                     "research": 1, "total": 4}
    assert metrics["host_started_at"] == "2026-10-27T09:58:00+00:00"
    assert metrics["started_to_staged_seconds"] is None
    assert metrics["unavailable"]["candidate_bytes"] == "no_staging_commit"
    assert metrics["unavailable"]["started_to_staged_seconds"] == \
        "no_staging_commit"
    assert metrics["unavailable"]["read_bytes"] == "host_reads_not_observable"


def test_phase_timing_closes_only_publication_with_the_staging_commit():
    document = {"run_timing": {"schema_version": 1, "spans": [
        {"phase": "read", "started_at": "2026-10-31T01:00:00Z",
         "completed_at": "2026-10-31T01:02:00Z"},
        {"phase": "reason", "started_at": "2026-10-31T01:03:00Z",
         "completed_at": "2026-10-31T01:08:00Z"},
        {"phase": "publication", "started_at": "2026-10-31T01:09:00Z",
         "completed_at": None, "outcome": "open"},
    ]}}

    timing = phase_measurements(document, staged_at="2026-10-31T01:10:00Z")

    assert timing["seconds"] == {"read": 120, "reason": 300, "publication": 60,
                                 "assemble": None, "repair": None}
    assert timing["first_read_at"] == "2026-10-31T01:00:00+00:00"
    assert timing["unattributed_seconds"] == 120
    assert timing["status"] == "partial"


def test_missing_or_overlapping_phase_clocks_do_not_turn_into_zero_effort():
    assert phase_measurements({})["seconds"]["read"] is None
    spans = [
        {"phase": "read", "started_at": "2026-10-31T01:00:00Z",
         "completed_at": "2026-10-31T01:05:00Z"},
        {"phase": "reason", "started_at": "2026-10-31T01:04:00Z",
         "completed_at": "2026-10-31T01:06:00Z"},
    ]
    timing = phase_measurements({"run_timing": {"schema_version": 1, "spans": spans}})
    assert timing["status"] == "unavailable"
    assert timing["problems"] == ["overlapping_phases"]
    assert all(value is None for value in timing["seconds"].values())
