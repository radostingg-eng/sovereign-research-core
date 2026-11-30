import contextlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import fcntl
import io
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import pytest
# Operator tooling (ops/) is not part of the shared core; these tests run where it is installed.
gate = pytest.importorskip("ops.run_event_hostcycle")
from .test_fixture_copy import copy_fixture_tree


ROOT = Path(__file__).resolve().parents[1]
CONTROLLER = ROOT / "ops/run_event_hostcycle.py"


def git(repo, *args):
    return subprocess.run(
        ["/usr/bin/git", "-C", str(repo), *args],
        check=True, capture_output=True, timeout=15,
    ).stdout


class ExternalRunner:
    def __init__(self):
        self.calls = []
        self.actions = []
        self.action = lambda _command: 0

    def __call__(self, command, *, timeout, env, capture):
        self.calls.append((command, timeout, env, capture))
        if command[0] == "/bin/bash":
            self.actions.append(command)
            return subprocess.CompletedProcess(command, self.action(command), b"", b"")
        if command[0] != "/usr/bin/git":
            raise AssertionError(command)
        if any(value in command for value in (
            "fetch", "pull", "push", "ls-remote", "gh",
        )):
            raise AssertionError("network command in detector")
        return subprocess.run(
            command, timeout=timeout, env=env, capture_output=capture,
        )


class EventGateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.fixture_root = ROOT / f".event-template-{os.getpid()}"
        cls.fixture_root.mkdir()
        try:
            cls._seed_fixture(cls.fixture_root)
        except BaseException:
            shutil.rmtree(cls.fixture_root)
            raise

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.fixture_root)
        super().tearDownClass()

    @classmethod
    def _seed_fixture(cls, root):
        remote = root / "remote.git"
        writer = root / "writer"
        subprocess.run(
            ["/usr/bin/git", "init", "--quiet", "--bare",
             "--initial-branch=main", str(remote)], check=True,
            capture_output=True, timeout=15,
        )
        subprocess.run(
            ["/usr/bin/git", "clone", "--quiet", str(remote), str(writer)],
            check=True, capture_output=True, timeout=15,
        )
        git(writer, "config", "user.name", "fixture")
        git(writer, "config", "user.email", "fixture@example.com")
        for path, content in {
            "ops/run_hostcycle.sh": "#!/bin/bash\nexit 0\n",
            "runs/SCHEDULE.json": '{"enabled":true}',
            "host_input/input.json": '{"canonical":1}',
            "host_input/FEEDBACK.json": '{"feedback":1}',
            "runtime/driver.py": "VALUE = 1\n",
            "prompts/seed.md": "fixture\n",
            "schemas/input.json": "{}",
            "README.md": "fixture",
        }.items():
            cls.write(writer, path, content)
        (writer / "ops/run_hostcycle.sh").chmod(0o700)
        git(writer, "add", ".")
        git(writer, "commit", "--quiet", "-m", "seed")
        git(writer, "push", "--quiet", "origin", "main")
        for name in ("intake", "primary"):
            subprocess.run(
                ["/usr/bin/git", "clone", "--quiet", str(remote), str(root / name)],
                check=True, capture_output=True, timeout=15,
            )
            git(root / name, "config", "user.name", "fixture")
            git(root / name, "config", "user.email", "fixture@example.com")

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix=".event-test-", dir=ROOT)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.remote = self.root / "remote.git"
        self.writer = self.root / "writer"
        copy_fixture_tree(self.fixture_root, self.root)
        for name in ("writer", "intake", "primary"):
            config = self.root / name / ".git/config"
            config.write_text(
                config.read_text().replace(str(self.fixture_root), str(self.root))
            )
        self.config = gate.Config(
            self.root / "primary", self.root / "intake",
            self.root / "primary/ops/run_hostcycle.sh",
            Path(sys.executable).resolve(), self.root / "state",
        )
        self.runner = ExternalRunner()
        self.now = 10000.0

    def test_seed_clones_have_private_remotes_and_objects(self):
        self.assertEqual(
            git(self.writer, "remote", "get-url", "origin").decode().strip(),
            str(self.remote),
        )
        self.write(self.writer, "uncommitted.txt", "per-test")
        self.assertFalse((self.fixture_root / "writer/uncommitted.txt").exists())

    @staticmethod
    def write(repo, path, content):
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)

    def publish(self, path, content):
        self.write(self.writer, path, content)
        git(self.writer, "add", path)
        git(self.writer, "commit", "--quiet", "-m", path)
        git(self.writer, "push", "--quiet", "origin", "main")
        # Fixture-only local transport. Detection itself never fetches.
        git(self.config.intake, "fetch", "--quiet", "origin",
            "+refs/heads/main:refs/remotes/origin/main")
        return git(self.writer, "rev-parse", "HEAD").decode().strip()

    def run_gate(self, offset=0):
        self.now += offset
        with contextlib.redirect_stdout(io.StringIO()):
            return gate.run_once(
                self.config, runner=self.runner, clock=lambda: self.now,
            )

    def state(self):
        return gate.read_state(self.config)

    def save(self, state):
        gate.write_state(self.config, state)

    def seed_success(self):
        self.assertEqual(self.run_gate(), 0)
        self.assertEqual(len(self.runner.actions), 1)
        self.runner.calls.clear()
        self.runner.actions.clear()

    def test_unchanged_cached_ref_is_idle_without_tree_scan_or_legacy_run(self):
        self.seed_success()
        self.assertEqual(self.run_gate(30), 0)
        self.assertEqual(self.runner.actions, [])
        self.assertEqual(self.state()["status"], "idle")
        self.assertEqual(len(self.runner.calls), 3)
        for command, timeout, env, capture in self.runner.calls:
            self.assertNotIn("ls-tree", command)
            self.assertIn("protocol.allow=never", command)
            self.assertEqual(timeout, 15)
            self.assertEqual(env["GIT_NO_LAZY_FETCH"], "1")
            self.assertTrue(capture)
        self.assertEqual(
            {path.name for path in self.config.state_dir.iterdir()},
            {"state.json", "controller.lock"},
        )
        self.assertEqual((self.config.state_dir / "state.json").stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.config.state_dir.stat().st_mode & 0o777, 0o700)
        self.assertEqual(git(self.config.primary, "status", "--porcelain"), b"")

    def test_docs_feedback_audit_and_schedule_events_do_not_trigger(self):
        self.seed_success()
        successful = self.state()["successful_fingerprint"]
        for path, content in {
            "README.md": "new docs",
            "docs/note.md": "note",
            "host_input/FEEDBACK.json": '{"feedback":2}',
            "audit/event.jsonl": "{}\n",
            "runs/SCHEDULE_EVENTS.jsonl": "{}\n",
            "STATE.json": '{"schema_version":14,"derived_status":"updated"}',
            "DELIVERY_STATE.json": '{"schema_version":1,"derived_status":"updated"}',
        }.items():
            self.publish(path, content)
            self.assertEqual(self.run_gate(30), 0)
            self.assertEqual(self.runner.actions, [], path)
            self.assertEqual(self.state()["successful_fingerprint"], successful)
        self.assertEqual(self.state()["observed_ref"], git(self.writer, "rev-parse", "HEAD").decode().strip())

    def test_host_staging_arrival_triggers_executor(self):
        self.seed_success()
        self.publish("host_staging/new.semantic.json", '{"cycle_id":"cycle-20261005T135700Z-test"}')
        before = len(self.runner.actions)
        self.assertEqual(self.run_gate(30), 0)
        self.assertEqual(len(self.runner.actions), before + 1)
        self.assertIn("relevant_work", self.state()["last_reason"])

    def test_canonical_promotion_policy_and_execution_inputs_are_relevant(self):
        self.seed_success()
        for path in (
            "host_input/input.json", "host_input/INTAKE_PROMOTIONS.json",
            "host_input/.promoted/input.json.sha256",
            "host_input/POLICY.json", "research_inbox/worker/result.json",
            "runtime/driver.py", "prompts/seed.md", "schemas/input.json",
            "runs/SCHEDULE.json", "ops/git_sync.py", "ops/check_schedule_pin.py",
            "ops/profile_lock.py", "ops/run_schedule_watchdog.py",
            "ops/run_hostcycle.sh",
        ):
            self.publish(path, "new content\n")
            before = len(self.runner.actions)
            self.assertEqual(self.run_gate(30), 0)
            self.assertEqual(len(self.runner.actions), before + 1, path)

    def test_relevant_arrival_followed_by_docs_commit_is_not_missed(self):
        self.seed_success()
        self.publish("host_input/new.json", '{"canonical":2}')
        newest = self.publish("README.md", "later docs")
        self.assertEqual(self.run_gate(30), 0)
        self.assertEqual(len(self.runner.actions), 1)
        state = self.state()
        self.assertEqual(state["observed_ref"], newest)
        self.assertEqual(state["successful_fingerprint"], state["observed_fingerprint"])

    def test_execution_config_and_policy_then_docs_commit_still_wake(self):
        self.seed_success()
        for path, content in {
            "PARAMETERS.json": '{"schema_version":2,"parameters":{"seed":1}}',
            "SOURCE_MANIFEST.json": '{"policy":{"live_order_submission":false}}',
            "core.lock": "a" * 40 + "\n",
            "RUNBOOK_HOST_CYCLE.md": "Canonical admission policy revision.\n",
        }.items():
            with self.subTest(path=path):
                before = len(self.runner.actions)
                previous = self.state()["successful_fingerprint"]
                self.publish(path, content)
                newest = self.publish("README.md", "docs after " + path)
                self.assertEqual(self.run_gate(30), 0)
                self.assertEqual(len(self.runner.actions), before + 1)
                state = self.state()
                self.assertEqual(state["observed_ref"], newest)
                self.assertNotEqual(state["successful_fingerprint"], previous)
                self.assertIn("relevant_work", state["last_reason"])
                # Changing an existing config must work as well as adding it.
                self.publish(path, content + "\n")
                self.publish("docs/note.md", "later note for " + path)
                self.assertEqual(self.run_gate(30), 0)
                self.assertEqual(len(self.runner.actions), before + 2)

    def test_relevant_deletion_changes_fingerprint(self):
        self.seed_success()
        git(self.writer, "rm", "host_input/input.json")
        git(self.writer, "commit", "--quiet", "-m", "remove canonical input")
        git(self.writer, "push", "--quiet", "origin", "main")
        git(self.config.intake, "fetch", "--quiet", "origin")
        self.assertEqual(self.run_gate(30), 0)
        self.assertEqual(len(self.runner.actions), 1)

    def test_dirty_journal_and_ahead_commits_trigger_publication(self):
        self.seed_success()
        self.write(self.config.primary, "audit/pending.jsonl", '{"receipt":1}\n')
        self.assertEqual(self.run_gate(30), 0)
        self.assertEqual(len(self.runner.actions), 1)
        self.assertIn("pending_publication", self.state()["last_reason"])
        git(self.config.primary, "add", "audit/pending.jsonl")
        git(self.config.primary, "commit", "--quiet", "-m", "unpublished receipt")
        self.assertEqual(self.run_gate(30), 0)
        self.assertEqual(len(self.runner.actions), 2)
        self.assertIn("pending_publication", self.state()["last_reason"])

    def test_unexpected_dirty_primary_is_degraded_and_not_autocommitted(self):
        self.seed_success()
        self.write(self.config.primary, "README.md", "operator work")
        self.assertEqual(self.run_gate(30), 1)
        self.assertEqual(self.runner.actions, [])
        self.assertIn("primary_unexpected_dirty", self.state()["publication_error"])
        self.assertEqual((self.config.primary / "README.md").read_text(), "operator work")
        self.assertEqual(self.run_gate(570), 1)
        self.assertEqual(len(self.runner.actions), 1)
        self.assertIn("housekeeping", self.state()["last_reason"])

    def test_periodic_housekeeping_preserves_watchdog_feedback_without_inputs(self):
        self.seed_success()
        self.assertEqual(self.run_gate(599), 0)
        self.assertEqual(self.runner.actions, [])
        self.assertEqual(self.run_gate(1), 0)
        self.assertEqual(len(self.runner.actions), 1)
        self.assertEqual(self.state()["last_reason"], "housekeeping")

    def test_exact_legacy_argv_env_and_bound_not_a_replacement_driver(self):
        with patch.dict(os.environ, {"SOVEREIGN_PROFILE_LOCK_HELD": "1"}):
            self.assertEqual(self.run_gate(), 0)
        command, timeout, env, capture = next(
            call for call in self.runner.calls if call[0][0] == "/bin/bash"
        )
        self.assertEqual(command, ["/bin/bash", str(self.config.runner), str(self.config.primary)])
        self.assertEqual(timeout, 1500)
        self.assertFalse(capture)
        self.assertEqual(env["HOSTCYCLE_MAX_JITTER_SECONDS"], "0")
        self.assertEqual(env["PYTHON_BIN"], str(self.config.python))
        self.assertEqual(env["GIT_SYNC_PYTHON_BIN"], str(self.config.python))
        self.assertNotIn("SOVEREIGN_PROFILE_LOCK_HELD", env)
        self.assertNotIn("PYTHONPATH", env)

    def test_failure_cursor_and_backoff_survive_docs_commits_and_restart(self):
        self.seed_success()
        successful = self.state()["successful_fingerprint"]
        self.publish("host_input/new.json", "{}")
        self.runner.action = lambda _command: 7
        self.assertEqual(self.run_gate(30), 1)
        state = self.state()
        pending = state["pending_fingerprint"]
        self.assertEqual(state["successful_fingerprint"], successful)
        self.assertIsNotNone(pending)
        self.assertEqual(state["retry_at"], self.now + 60)
        self.assertEqual(state["last_returncode"], 7)
        self.assertIn("exit=7", state["last_error"])
        self.publish("README.md", "unrelated change")
        self.runner = ExternalRunner()
        self.runner.action = lambda _command: 9
        self.assertEqual(self.run_gate(30), 1)
        self.assertEqual(self.runner.actions, [])
        self.assertEqual(self.state()["retry_at"], state["retry_at"])
        self.assertEqual(self.state()["pending_fingerprint"], pending)
        self.assertEqual(self.run_gate(30), 1)
        self.assertEqual(self.state()["retry_at"], self.now + 120)
        self.assertEqual(self.state()["successful_fingerprint"], successful)
        for delay, next_delay in ((120, 240), (240, 480), (480, 600), (600, 600)):
            self.assertEqual(self.run_gate(delay), 1)
            self.assertEqual(self.state()["retry_at"], self.now + next_delay)
        self.runner.action = lambda _command: 0
        self.assertEqual(self.run_gate(600), 0)
        self.assertEqual(self.state()["successful_fingerprint"], pending)
        self.assertIsNone(self.state()["pending_fingerprint"])
        self.assertEqual(self.state()["failures"], 0)

    def test_launch_failure_is_explicit_and_keeps_pending_work(self):
        def fail(_command):
            raise OSError("fixture launch error")
        self.runner.action = fail
        self.assertEqual(self.run_gate(), 1)
        self.assertIsNone(self.state()["successful_fingerprint"])
        self.assertIsNotNone(self.state()["pending_fingerprint"])
        self.assertIn("fixture launch error", self.state()["last_error"])

    def test_burst_coalescing_is_at_most_one_action_per_thirty_seconds(self):
        self.seed_success()
        self.publish("host_input/new.json", '{"version":1}')
        self.assertEqual(self.run_gate(1), 0)
        self.assertEqual(self.state()["status"], "throttled")
        self.publish("host_input/new.json", '{"version":2}')
        self.assertEqual(self.run_gate(28), 0)
        self.assertEqual(self.runner.actions, [])
        self.assertEqual(self.run_gate(1), 0)
        self.assertEqual(len(self.runner.actions), 1)

    def test_midrun_arrival_remains_eligible_even_if_primary_synced_it(self):
        self.seed_success()
        self.publish("host_input/new.json", '{"version":1}')
        scopes = []

        def midrun(_command):
            state = self.state()
            self.assertEqual(state["status"], "running")
            scopes.append(state["last_action_scope"])
            self.publish("host_input/new.json", '{"version":2}')
            git(self.config.primary, "pull", "--quiet", "--ff-only", "origin", "main")
            return 0
        self.runner.action = midrun
        self.assertEqual(self.run_gate(30), 0)
        self.assertEqual(self.state()["successful_fingerprint"], scopes[0])
        self.runner.action = lambda _command: 0
        self.assertEqual(self.run_gate(30), 0)
        self.assertEqual(len(self.runner.actions), 2)
        self.assertNotEqual(self.state()["successful_fingerprint"], scopes[0])

    def test_own_feedback_publication_does_not_loop(self):
        def publish_own_output(_command):
            self.publish("host_input/FEEDBACK.json", '{"feedback":"own output"}')
            self.publish("audit/receipt.jsonl", '{"receipt":1}\n')
            self.publish("STATE.json", '{"schema_version":14,"derived_status":"own output"}')
            self.publish("DELIVERY_STATE.json", '{"schema_version":1,"derived_status":"own output"}')
            git(self.config.primary, "pull", "--quiet", "--ff-only", "origin", "main")
            return 0
        self.runner.action = publish_own_output
        self.assertEqual(self.run_gate(), 0)
        self.runner.action = lambda _command: 0
        self.assertEqual(self.run_gate(30), 0)
        self.assertEqual(len(self.runner.actions), 1)

    def test_own_next_run_publication_does_not_loop(self):
        def publish_own_output(_command):
            self.publish("host_input/NEXT_RUN.json", '{"work_order":"own output"}')
            git(self.config.primary, "pull", "--quiet", "--ff-only", "origin", "main")
            return 0
        self.runner.action = publish_own_output
        self.assertEqual(self.run_gate(), 0)
        self.runner.action = lambda _command: 0
        self.assertEqual(self.run_gate(30), 0)
        self.assertEqual(len(self.runner.actions), 1)

    def test_own_brain_report_publication_does_not_loop(self):
        def publish_own_output(_command):
            self.publish("reports/brain/2026-10-27.md", "# Brain report\n")
            git(self.config.primary, "pull", "--quiet", "--ff-only", "origin", "main")
            return 0
        self.runner.action = publish_own_output
        self.assertEqual(self.run_gate(), 0)
        self.runner.action = lambda _command: 0
        self.assertEqual(self.run_gate(30), 0)
        self.assertEqual(len(self.runner.actions), 1)

    def test_dirty_brain_report_is_publishable_but_other_reports_are_not(self):
        self.seed_success()
        self.write(self.config.primary, "reports/brain/2026-10-27.md", "# left\n")
        self.assertEqual(self.run_gate(30), 0)
        self.assertEqual(len(self.runner.actions), 1)
        self.assertNotIn("primary_unexpected_dirty",
                         str(self.state().get("publication_error")))
        self.assertFalse(gate._publishable(b"reports/brain/notes.md"))
        self.assertFalse(gate._publishable(b"reports/other/2026-10-27.md"))

    def test_dirty_next_run_left_by_a_failed_pass_is_publishable(self):
        # 2026-10-27: an integrity failure left a regenerated NEXT_RUN.json
        # uncommitted and the gate refused every later pass as unexpected.
        self.seed_success()
        self.write(self.config.primary, "host_input/NEXT_RUN.json", '{"left":1}')
        self.assertEqual(self.run_gate(30), 0)
        self.assertEqual(len(self.runner.actions), 1)
        self.assertNotIn("primary_unexpected_dirty",
                         str(self.state().get("publication_error")))

    def test_busy_lock_does_not_probe_run_or_change_state(self):
        self.seed_success()
        previous = (self.config.state_dir / "state.json").read_bytes()
        with (self.config.state_dir / "controller.lock").open("r+") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(self.run_gate(30), 0)
        self.assertEqual(self.runner.calls, [])
        self.assertEqual((self.config.state_dir / "state.json").read_bytes(), previous)

    def test_invalid_ref_degrades_but_periodic_shell_can_fresh_sync(self):
        self.seed_success()
        successful = self.state()["successful_fingerprint"]
        git(self.config.intake, "update-ref", "-d", gate.SOURCE_REF)
        self.assertEqual(self.run_gate(30), 1)
        self.assertEqual(self.runner.actions, [])
        self.assertIn("rev-parse", self.state()["detector_error"])
        self.assertEqual(self.run_gate(570), 1)
        self.assertEqual(len(self.runner.actions), 1)
        self.assertIsNone(self.state()["last_action_scope"])
        self.assertEqual(self.state()["successful_fingerprint"], successful)
        self.assertEqual(self.state()["status"], "degraded")
        self.assertEqual(self.run_gate(30), 1)
        self.assertEqual(len(self.runner.actions), 1)

    def test_initial_missing_ref_does_not_process_empty_scope(self):
        git(self.config.intake, "update-ref", "-d", gate.SOURCE_REF)
        self.assertEqual(self.run_gate(), 1)
        state = self.state()
        self.assertIsNone(state["observed_ref"])
        self.assertIsNone(state["successful_fingerprint"])
        self.assertEqual(state["last_returncode"], 0)
        self.assertIsNotNone(state["detector_error"])
        self.assertEqual(len(self.runner.actions), 1)

    def test_valid_commit_with_missing_required_tree_is_degraded(self):
        git(self.writer, "rm", "runs/SCHEDULE.json")
        git(self.writer, "commit", "--quiet", "-m", "broken tree")
        git(self.writer, "push", "--quiet", "origin", "main")
        git(self.config.intake, "fetch", "--quiet", "origin")
        self.assertEqual(self.run_gate(), 1)
        self.assertIn("cached_source_scope_incomplete", self.state()["detector_error"])
        self.assertIsNone(self.state()["successful_fingerprint"])

    def test_state_corruption_and_invalid_config_fail_closed_without_overwrite(self):
        self.seed_success()
        path = self.config.state_dir / "state.json"
        path.write_text("{")
        with self.assertRaisesRegex(gate.GateError, "state_json_invalid"):
            self.run_gate(30)
        self.assertEqual(path.read_text(), "{")
        self.assertEqual(self.runner.calls, [])
        for config in (
            replace(self.config, state_dir=self.config.primary / "state"),
            replace(self.config, intake=self.config.primary),
            replace(self.config, runner=self.config.primary / "different.sh"),
            replace(self.config, python=Path("/usr/bin/true")),
        ):
            with self.assertRaises(gate.GateError):
                gate.run_once(config, runner=self.runner)

    def test_state_validation_rejects_invalid_types_and_config_identity(self):
        self.seed_success()
        valid = self.state()
        for key, value in (
            ("failures", True), ("retry_at", float("inf")),
            ("observed_ref", "not a ref"), ("observed_fingerprint", None),
            ("configuration", {}), ("status", "unknown"),
            ("last_returncode", "0"), ("extra", 1),
            ("status", []), ("pending_fingerprint", "c" * 64),
            ("successful_fingerprint", "d" * 64),
        ):
            state = {**valid, key: value}
            path = self.config.state_dir / "state.json"
            path.write_text(json.dumps(state))
            with self.assertRaises(gate.GateError, msg=key):
                self.run_gate()
        self.save(valid)
        self.assertEqual(self.runner.actions, [])

    def test_corrupt_ref_is_visible_without_false_cursor_advancement(self):
        self.seed_success()
        successful = self.state()["successful_fingerprint"]
        ref_path = self.config.intake / ".git/refs/remotes/origin/main"
        ref_path.write_text("not-a-git-object\n")
        self.assertEqual(self.run_gate(30), 1)
        self.assertEqual(self.runner.actions, [])
        self.assertIsNotNone(self.state()["detector_error"])
        self.assertEqual(self.state()["successful_fingerprint"], successful)

    def test_packed_ref_detection_uses_current_tree(self):
        self.seed_success()
        git(self.config.intake, "pack-refs", "--all", "--prune")
        self.assertEqual(self.run_gate(30), 0)
        self.assertEqual(self.runner.actions, [])
        self.publish("host_input/packed.json", "{}")
        git(self.config.intake, "pack-refs", "--all", "--prune")
        self.assertEqual(self.run_gate(30), 0)
        self.assertEqual(len(self.runner.actions), 1)

    def test_inherited_git_routing_cannot_redirect_detection(self):
        self.seed_success()
        with patch.dict(os.environ, {
            "GIT_DIR": str(self.remote), "GIT_WORK_TREE": str(self.writer),
            "GIT_CONFIG_PARAMETERS": "'protocol.allow'='always'",
        }):
            self.assertEqual(self.run_gate(30), 0)
        self.assertEqual(self.runner.actions, [])
        for _command, _timeout, env, _capture in self.runner.calls:
            self.assertNotIn("GIT_DIR", env)
            self.assertNotIn("GIT_WORK_TREE", env)
            self.assertNotIn("GIT_CONFIG_PARAMETERS", env)

    def test_probe_timeout_is_degraded_and_maintenance_still_runs(self):
        external = self.runner

        def timeout_probe(command, **kwargs):
            if "rev-parse" in command:
                raise subprocess.TimeoutExpired(command, 15)
            return external(command, **kwargs)
        with contextlib.redirect_stdout(io.StringIO()):
            code = gate.run_once(
                self.config, runner=timeout_probe, clock=lambda: self.now,
            )
        self.assertEqual(code, 1)
        self.assertIsNone(self.state()["successful_fingerprint"])
        self.assertIn("TimeoutExpired", self.state()["detector_error"])
        self.assertEqual(len(external.actions), 1)

    def test_timed_out_legacy_action_records_failure_and_preserves_scope(self):
        self.runner.action = lambda _command: 124
        self.assertEqual(self.run_gate(), 1)
        self.assertEqual(self.state()["last_returncode"], 124)
        self.assertIn("exit=124", self.state()["last_error"])
        self.assertIsNone(self.state()["successful_fingerprint"])
        self.assertIsNotNone(self.state()["pending_fingerprint"])
        self.assertEqual(self.state()["retry_at"], self.now + 60)

    def test_restart_after_interrupted_action_retains_pending_and_backs_off(self):
        self.seed_success()
        self.publish("host_input/new.json", "{}")
        state = self.state()
        ref, scope = gate.observe(self.config, state, self.runner)
        state.update(
            status="running", observed_ref=ref, observed_fingerprint=scope,
            pending_fingerprint=scope, last_action_scope=scope,
        )
        self.save(state)
        self.runner.calls.clear()
        self.assertEqual(self.run_gate(30), 1)
        self.assertEqual(self.runner.actions, [])
        self.assertEqual(self.state()["pending_fingerprint"], scope)
        self.assertIn("interrupted", self.state()["last_error"])
        self.assertEqual(self.run_gate(60), 0)
        self.assertEqual(self.state()["successful_fingerprint"], scope)

    def installed_controller(self, content):
        outside = tempfile.TemporaryDirectory(prefix="sovereign-controller-test-")
        self.addCleanup(outside.cleanup)
        directory = Path(outside.name).resolve() / "lib"
        directory.mkdir(mode=0o700)
        installed = directory / "run_event_hostcycle.py"
        installed.write_text(content)
        installed.chmod(0o600)
        return installed

    def run_with_controller(self, installed, offset=0):
        self.now += offset
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = gate.run_once(
                self.config, runner=self.runner, clock=lambda: self.now,
                controller=installed, controller_argv=self.cli()[2:],
            )
        return code, output.getvalue()

    def commit_primary_controller(self, content):
        self.publish(gate.CONTROLLER_SOURCE, content)
        git(self.config.primary, "pull", "--quiet", "--ff-only", "origin", "main")

    @staticmethod
    def controller_source(marker):
        return CONTROLLER.read_text() + f"# {marker}\n"

    def test_successful_pass_replaces_stale_installed_controller(self):
        new = self.controller_source("revision 2")
        self.commit_primary_controller(new)
        installed = self.installed_controller("VERSION = 1\n")
        code, output = self.run_with_controller(installed)
        self.assertEqual(code, 0)
        self.assertEqual(installed.read_text(), new)
        self.assertEqual(installed.stat().st_mode & 0o777, 0o600)
        self.assertEqual([path.name for path in installed.parent.iterdir()], [installed.name])
        self.assertIn('"result": "updated"', output)
        code, output = self.run_with_controller(installed, gate.HOUSEKEEPING_SECONDS)
        self.assertEqual(code, 0)
        self.assertEqual(len(self.runner.actions), 2)
        self.assertNotIn("controller_sync", output)

    def test_busy_tick_never_syncs_and_failed_pass_still_adopts(self):
        new = self.controller_source("revision 2")
        self.commit_primary_controller(new)
        installed = self.installed_controller("VERSION = 1\n")
        self.config.state_dir.mkdir(mode=0o700)
        with (self.config.state_dir / "controller.lock").open("w") as held:
            fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            code, output = self.run_with_controller(installed)
        self.assertEqual(code, 0)
        self.assertIn('"busy"', output)
        self.assertNotIn("controller_sync", output)
        self.assertEqual(installed.read_text(), "VERSION = 1\n")
        # A copy whose every action fails must still be able to adopt a fix.
        self.runner.action = lambda _command: 3
        code, output = self.run_with_controller(installed)
        self.assertEqual(code, 1)
        self.assertEqual(self.state()["last_returncode"], 3)
        self.assertIn('"result": "updated"', output)
        self.assertEqual(installed.read_text(), new)

    def test_probe_refuses_noop_truncated_or_incompatible_controller(self):
        source = CONTROLLER.read_text()
        required = 'parser.add_argument("--python-bin", type=Path, required=True)'
        self.assertIn(required, source)
        candidates = {
            "compiles but does nothing": "VERSION = 2\n",
            "truncated before main": source[:source.index("def main(")],
            "new required argument": source.replace(
                required, required + '\n    parser.add_argument("--new-flag", required=True)',
            ),
            "syntax error": "VERSION = (\n",
        }
        installed = self.installed_controller("VERSION = 1\n")
        for name, content in candidates.items():
            with self.subTest(name):
                self.commit_primary_controller(content)
                event = gate.sync_installed_controller(
                    installed, self.config.primary, self.cli()[2:],
                )
                self.assertIn(event["result"], {
                    "refused_source_failed_probe", "refused_source_invalid",
                })
                self.assertEqual(installed.read_text(), "VERSION = 1\n")
                self.assertEqual(
                    [path.name for path in installed.parent.iterdir()], [installed.name],
                )
        valid = self.controller_source("revision 3")
        self.commit_primary_controller(valid)
        # The committed blob is the source, not a working tree a racing
        # checkout may have left empty mid-write.
        (self.config.primary / gate.CONTROLLER_SOURCE).write_text("")
        event = gate.sync_installed_controller(
            installed, self.config.primary, self.cli()[2:],
        )
        self.assertEqual(event["result"], "updated")
        self.assertEqual(installed.read_text(), valid)

    def test_checkout_or_shared_controller_copy_is_never_rewritten(self):
        self.commit_primary_controller(self.controller_source("revision 2"))
        in_checkout = self.root / "copy/run_event_hostcycle.py"
        in_checkout.parent.mkdir(mode=0o700)
        in_checkout.write_text("VERSION = 1\n")
        shared = self.installed_controller("VERSION = 1\n")
        shared.parent.chmod(0o755)
        primary_copy = self.config.primary / gate.CONTROLLER_SOURCE
        for target, result in (
            (in_checkout, "skipped_not_installed_copy"),
            (shared, "refused_not_private"),
            (primary_copy, "skipped_not_installed_copy"),
        ):
            self.assertEqual(
                gate.sync_installed_controller(
                    target, self.config.primary, self.cli()[2:],
                )["result"], result,
            )
        self.assertEqual(in_checkout.read_text(), "VERSION = 1\n")
        self.assertEqual(shared.read_text(), "VERSION = 1\n")

    def test_copy_failing_before_any_action_adopts_fix_from_main(self):
        new = self.controller_source("revision 2")
        self.commit_primary_controller(new)
        installed = self.installed_controller(self.controller_source("revision 1"))
        self.config.state_dir.mkdir(mode=0o700)
        state = self.config.state_dir / "state.json"
        state.write_text("{")
        state.chmod(0o600)
        result = subprocess.run(
            self.cli(installed), cwd=installed.parent,
            capture_output=True, timeout=30,
            env={**os.environ, "PYTHONPATH": ""},
        )
        self.assertEqual(result.returncode, 1, result.stderr.decode())
        self.assertIn(b"state_json_invalid", result.stderr)
        self.assertIn(b'"result": "updated"', result.stdout)
        self.assertEqual(installed.read_text(), new)
        self.assertEqual(state.read_text(), "{")
        self.assertEqual(self.runner.actions, [])

    def test_standalone_copy_runs_from_outside_both_clones(self):
        stable = self.root / "stable/controller.py"
        stable.parent.mkdir(mode=0o700)
        shutil.copyfile(CONTROLLER, stable)
        result = subprocess.run(
            self.cli(stable), cwd=stable.parent,
            capture_output=True, timeout=15,
            env={**os.environ, "PYTHONPATH": ""},
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertIn(b"legacy_action_start", result.stdout)
        self.assertEqual(self.state()["status"], "succeeded")

    def cli(self, controller=CONTROLLER):
        return [
            str(self.config.python), str(controller),
            "--primary-repo", str(self.config.primary),
            "--primary-runner", str(self.config.runner),
            "--intake-repo", str(self.config.intake),
            "--state-dir", str(self.config.state_dir),
            "--python-bin", str(self.config.python),
        ]

    def test_owner_death_cleans_action_group_and_keeps_lock_until_cleanup(self):
        action = self.root / "action.py"
        child_pid = self.root / "grandchild.pid"
        parent_pid = self.root / "action.pid"
        child_code = (
            "import os,signal,time; from pathlib import Path; "
            "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
            f"Path({str(child_pid)!r}).write_text(str(os.getpid())); time.sleep(60)"
        )
        action.write_text(
            "import os,signal,subprocess,sys,time\n"
            "from pathlib import Path\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            f"code = {child_code!r}\n"
            "subprocess.Popen([sys.executable, '-c', code])\n"
            f"Path({str(parent_pid)!r}).write_text(str(os.getpid()))\n"
            "time.sleep(60)\n"
        )
        self.config.runner.write_text(
            f'#!/bin/bash\nexec "{self.config.python}" "{action}"\n',
        )
        git(self.config.primary, "add", "ops/run_hostcycle.sh")
        git(self.config.primary, "commit", "--quiet", "-m", "fixture action")
        owner = subprocess.Popen(self.cli(), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        pids = []
        try:
            wait_for(lambda: parent_pid.exists() and child_pid.exists())
            pids = [int(parent_pid.read_text()), int(child_pid.read_text())]
            state = self.state()
            self.assertEqual(state["status"], "running")
            busy = subprocess.run(self.cli(), capture_output=True, timeout=20)
            self.assertEqual(busy.returncode, 0)
            self.assertIn(b'"status":"busy"', busy.stdout)
            self.assertEqual(self.state(), state)
            owner.kill()
            owner.wait(timeout=20)
            with (self.config.state_dir / "controller.lock").open("r+") as handle:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            _, stderr = owner.communicate(timeout=20)
            self.assertIn(b"event_child_owner_died", stderr)
            wait_for(lambda: all(not alive(pid) for pid in pids))
            self.assertEqual(self.run_gate(), 1)
            self.assertIn("interrupted", self.state()["last_error"])
            self.assertIsNone(self.state()["successful_fingerprint"])
        finally:
            if owner.poll() is None:
                owner.kill()
            owner.communicate(timeout=20)
            for pid in pids:
                kill_owned(pid)


def wait_for(condition, timeout=20):
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() >= deadline:
            raise AssertionError("fixture process did not reach expected state")
        time.sleep(0.02)


def alive(pid):
    result = subprocess.run(
        ["/bin/ps", "-o", "stat=", "-p", str(pid)],
        capture_output=True, timeout=20, text=True,
    )
    return bool(result.stdout.strip()) and not result.stdout.strip().startswith("Z")


def kill_owned(pid):
    if alive(pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


class SupervisorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix=".event-process-test-", dir=ROOT)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.lock = (self.root / "lock").open("w+")
        self.addCleanup(self.lock.close)
        fcntl.flock(self.lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def spawn_tree(self, exit_parent=False):
        parent = self.root / "parent.pid"
        child = self.root / "child.pid"
        child_code = (
            "import os,signal,time; from pathlib import Path; "
            "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
            f"Path({str(child)!r}).write_text(str(os.getpid())); time.sleep(60)"
        )
        code = (
            "import os,signal,subprocess,sys,time\n"
            "from pathlib import Path\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            f"child_code = {child_code!r}\n"
            "subprocess.Popen([sys.executable, '-c', child_code])\n"
            f"Path({str(parent)!r}).write_text(str(os.getpid()))\n"
            f"while not Path({str(child)!r}).exists(): time.sleep(0.01)\n"
            + ("" if exit_parent else "time.sleep(60)\n")
        )
        return [str(Path(sys.executable).resolve()), "-c", code], parent, child

    def test_timeout_kills_term_ignoring_action_and_grandchild(self):
        command, parent, child = self.spawn_tree()
        pids = []
        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                running = pool.submit(
                    gate.Runner(self.lock.fileno()), command,
                    timeout=15, env=dict(os.environ), capture=True,
                )
                wait_for(lambda: parent.exists() and child.exists())
                pids = [int(parent.read_text()), int(child.read_text())]
                result = running.result(timeout=20)
            self.assertEqual(result.returncode, 124, result.stderr)
            self.assertIn(b"event_child_timeout", result.stderr)
            wait_for(lambda: all(not alive(pid) for pid in pids))
        finally:
            if not pids:
                pids = [int(path.read_text())
                        for path in (parent, child) if path.exists()]
            for pid in pids:
                kill_owned(pid)

    def test_normal_parent_exit_still_cleans_leftover_child(self):
        command, parent, child = self.spawn_tree(exit_parent=True)
        result = gate.Runner(self.lock.fileno())(
            command, timeout=20, env=dict(os.environ), capture=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        pids = [int(parent.read_text()), int(child.read_text())]
        try:
            wait_for(lambda: all(not alive(pid) for pid in pids))
        finally:
            for pid in pids:
                kill_owned(pid)

    def test_command_failure_preserves_separate_stdout_stderr_and_exit(self):
        result = gate.Runner(self.lock.fileno())(
            [sys.executable, "-c", "import sys; print('out'); print('err', file=sys.stderr); sys.exit(7)"],
            timeout=20, env=dict(os.environ), capture=True,
        )
        self.assertEqual(result.returncode, 7)
        self.assertEqual(result.stdout, b"out\n")
        self.assertEqual(result.stderr, b"err\n")


if __name__ == "__main__":
    unittest.main()
