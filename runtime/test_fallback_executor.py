"""Phase 6A fallback (#416): lease, liveness, shadow and live passes, Flex.

Every git test uses local bare remotes under the temp directory; nothing
touches the network.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

import pytest
# Operator tooling (ops/) is not part of the shared core; these tests run where it is installed.
fl = pytest.importorskip("ops.fallback_lease")
flex = pytest.importorskip("ops.flex_encrypted_pull")
rfe = pytest.importorskip("ops.run_fallback_executor")
_ops_fallback_lease = pytest.importorskip("ops.fallback_lease")
Decision = _ops_fallback_lease.Decision
LeaseError = _ops_fallback_lease.LeaseError
PendingItem = _ops_fallback_lease.PendingItem
acquire = _ops_fallback_lease.acquire
decide = _ops_fallback_lease.decide
mac_gate = _ops_fallback_lease.mac_gate
parse_lease = _ops_fallback_lease.parse_lease
release = _ops_fallback_lease.release
render_lease = _ops_fallback_lease.render_lease

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 10, 27, 12, 0, tzinfo=timezone.utc)
STALE = timedelta(minutes=120)


def _lease(**overrides):
    values = dict(
        now=NOW, ttl=timedelta(minutes=30), run_id="1/1",
        reason="test", base_commit=None, holder="github_fallback",
    )
    values.update(overrides)
    previous = values.pop("previous", None)
    return acquire(previous, **values)


class LeaseTests(unittest.TestCase):
    def test_first_acquisition_is_epoch_one_and_round_trips(self):
        lease = _lease()
        self.assertEqual((lease.holder, lease.epoch, lease.state),
                         ("github_fallback", 1, "held"))
        self.assertEqual(lease.expires_at, NOW + timedelta(minutes=30))
        self.assertEqual(parse_lease(render_lease(lease)), lease)

    def test_active_lease_cannot_be_reacquired_until_it_expires(self):
        first = _lease()
        with self.assertRaisesRegex(LeaseError, "lease_active"):
            _lease(previous=first, now=NOW + timedelta(minutes=29))
        second = _lease(previous=first, now=NOW + timedelta(minutes=31))
        self.assertEqual(second.epoch, 2)

    def test_released_lease_can_be_reacquired_immediately(self):
        released = release(_lease(), now=NOW, reason="published")
        self.assertEqual(released.state, "released")
        self.assertEqual(_lease(previous=released).epoch, 2)
        with self.assertRaisesRegex(LeaseError, "lease_not_held"):
            release(released, now=NOW, reason="again")

    def test_parser_fails_closed_on_malformed_leases(self):
        good = json.loads(render_lease(_lease()))
        cases = {
            "lease_schema_invalid": {**good, "extra": 1},
            "lease_holder_invalid": {**good, "holder": "someone"},
            "lease_epoch_invalid": {**good, "epoch": 0},
            "lease_held_with_release_fields": {
                **good, "released_at": NOW.isoformat(),
            },
            "lease_expiry_not_after_acquisition": {
                **good, "expires_at": good["acquired_at"],
            },
        }
        for code, value in cases.items():
            with self.subTest(code=code):
                with self.assertRaisesRegex(LeaseError, code):
                    parse_lease(json.dumps(value))
        self.assertIsNone(parse_lease(None))

    def test_mac_gate_yields_to_any_active_non_primary_lease(self):
        self.assertEqual(mac_gate(None, NOW)[0], 0)
        for holder in ("github_fallback", "azure_fallback"):
            with self.subTest(holder=holder):
                lease = _lease(holder=holder)
                code, message = mac_gate(lease, NOW)
                self.assertEqual(code, fl.YIELD_EXIT)
                self.assertTrue(message.startswith(f"yield:{holder}:epoch=1"))
                # Resumes once the TTL has passed, without a release.
                self.assertEqual(
                    mac_gate(lease, NOW + timedelta(minutes=29))[0],
                    fl.YIELD_EXIT,
                )
                self.assertEqual(
                    mac_gate(lease, NOW + timedelta(minutes=30))[0], 0,
                )
                self.assertEqual(
                    mac_gate(release(lease, now=NOW, reason="done"), NOW)[0],
                    0,
                )
        # Its own primary lease never stops the Mac, even while held.
        primary = _lease(holder="local_primary")
        self.assertTrue(primary.active(NOW))
        self.assertEqual(mac_gate(primary, NOW)[0], 0)

    def test_azure_lease_round_trips_and_blocks_a_github_acquisition(self):
        azure = _lease(holder="azure_fallback")
        self.assertEqual(parse_lease(render_lease(azure)), azure)
        with self.assertRaisesRegex(LeaseError, "lease_active:azure_fallback:1"):
            _lease(previous=azure, now=NOW + timedelta(minutes=10))
        self.assertEqual(
            _lease(previous=azure, now=NOW + timedelta(minutes=31)).epoch, 2,
        )

    def test_cli_mac_gate_reads_the_checkout_lease(self):
        root = Path(tempfile.mkdtemp(prefix="mac-gate-", dir=ROOT))
        self.addCleanup(shutil.rmtree, root, True)
        (root / "runs").mkdir()
        lease = acquire(
            None, now=datetime.now(timezone.utc) - timedelta(minutes=1),
            ttl=timedelta(minutes=30), run_id="azure/job-1", reason="test",
            base_commit=None, holder="azure_fallback",
        )
        (root / fl.LEASE_PATH).write_text(render_lease(lease), encoding="utf-8")
        with redirect_stdout(io.StringIO()) as out:
            code = fl.main(["mac-gate", "--repo", str(root)])
        self.assertEqual(code, fl.YIELD_EXIT)
        self.assertIn("yield:azure_fallback:epoch=1", out.getvalue())


class DecideTests(unittest.TestCase):
    def _decide(self, *, heartbeat_minutes, pending, lease=None):
        heartbeat = (
            None if heartbeat_minutes is None
            else NOW - timedelta(minutes=heartbeat_minutes)
        )
        return decide(
            now=NOW, lease=lease, mac_heartbeat_at=heartbeat,
            pending=pending, stale_after=STALE,
        )

    def _item(self, minutes):
        arrived = None if minutes is None else NOW - timedelta(minutes=minutes)
        return PendingItem("host_staging/c.json", "staged", arrived)

    def test_recent_mac_commit_skips_without_reading_pending_work(self):
        decision = self._decide(heartbeat_minutes=119, pending=None)
        self.assertEqual((decision.action, decision.reason),
                         ("skip", "mac_alive"))

    def test_silent_mac_without_stale_work_is_not_a_takeover(self):
        self.assertEqual(
            self._decide(heartbeat_minutes=600, pending=[]).reason,
            "no_pending_work",
        )
        self.assertEqual(
            self._decide(heartbeat_minutes=600,
                         pending=[self._item(30)]).reason,
            "pending_work_not_stale",
        )

    def test_silent_mac_with_stale_work_takes_over(self):
        decision = self._decide(
            heartbeat_minutes=180, pending=[self._item(30), self._item(150)],
        )
        self.assertTrue(decision.takeover)
        self.assertEqual(decision.detail["pending"][1]["age_minutes"], 150.0)

    def test_unknown_ages_count_as_stale(self):
        decision = self._decide(heartbeat_minutes=None, pending=[self._item(None)])
        self.assertTrue(decision.takeover)

    def test_active_lease_blocks_even_a_dead_mac_takeover(self):
        decision = self._decide(
            heartbeat_minutes=600, pending=[self._item(600)], lease=_lease(),
        )
        self.assertEqual(decision.reason, "lease_held_by_github_fallback")

    def test_stale_heartbeat_requires_pending_work(self):
        with self.assertRaises(ValueError):
            self._decide(heartbeat_minutes=600, pending=None)


def git(repo, *args, env=None, check=True):
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True,
        check=check, env=env,
    )


def commit_as(repo, name, when, message="change", paths=(".",)):
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": "noreply@github.com",
        "GIT_COMMITTER_NAME": name, "GIT_COMMITTER_EMAIL": "noreply@github.com",
        "GIT_AUTHOR_DATE": when.isoformat(),
        "GIT_COMMITTER_DATE": when.isoformat(),
    }
    git(repo, "add", "-A", "--", *paths, env=env)
    git(repo, "commit", "-q", "-m", message, env=env)


class ProfileRepo:
    """A bare 'origin' plus clones, shaped like the profile repository."""

    def __init__(self, test: unittest.TestCase):
        self.root = Path(tempfile.mkdtemp(prefix="fallback-test-", dir=ROOT))
        test.addCleanup(shutil.rmtree, self.root, True)
        self.remote = self.root / "origin.git"
        subprocess.run(
            ["git", "init", "-q", "--bare", "--initial-branch=main",
             str(self.remote)], check=True,
        )
        self.work = self.clone("work")
        for directory in ("audit", "host_input", "host_staging", "runs"):
            (self.work / directory).mkdir()
            (self.work / directory / ".gitkeep").write_text("", encoding="utf-8")
        (self.work / "audit" / "host-cycle.jsonl").write_text(
            '{"record_id":"genesis"}\n', encoding="utf-8")
        commit_as(self.work, "sovereign-executor",
                  NOW - timedelta(hours=10), "seed")
        git(self.work, "push", "-q", "origin", "main")

    def clone(self, name):
        path = self.root / name
        subprocess.run(
            ["git", "clone", "-q", str(self.remote), str(path)],
            check=True, capture_output=True,
        )
        git(path, "config", "user.name", "test")
        git(path, "config", "user.email", "test@example.com")
        return path

    def tip(self):
        return subprocess.run(
            ["git", "--git-dir", str(self.remote), "rev-parse", "main"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()

    def show(self, path, ref="main"):
        result = subprocess.run(
            ["git", "--git-dir", str(self.remote), "show", f"{ref}:{path}"],
            capture_output=True, text=True,
        )
        return result.stdout if result.returncode == 0 else None

    def committers(self):
        return subprocess.run(
            ["git", "--git-dir", str(self.remote), "log", "--format=%cn %s",
             "main"],
            capture_output=True, text=True, check=True,
        ).stdout.splitlines()

    def stage_candidate(self, when, name="cycle-a.json", by="profile-owner"):
        git(self.work, "pull", "-q", "--rebase", "origin", "main")
        (self.work / "host_staging" / name).write_text("{}\n", encoding="utf-8")
        commit_as(self.work, by, when, f"stage {name}")
        git(self.work, "push", "-q", "origin", "main")

    def mac_commit(self, when, path="audit/host-cycle.jsonl"):
        clone = self.root / "mac"
        if not clone.exists():
            self.clone("mac")
        git(clone, "pull", "-q", "--rebase", "origin", "main")
        with (clone / path).open("a", encoding="utf-8") as handle:
            handle.write('{"record_id":"mac-%s"}\n' % when.timestamp())
        commit_as(clone, "sovereign-executor", when, "audit: mac")
        git(clone, "push", "-q", "origin", "main")


class GitLivenessTests(unittest.TestCase):
    def setUp(self):
        self.repo = ProfileRepo(self)

    def test_heartbeat_is_the_newest_mac_commit_not_host_or_fallback(self):
        commit_as_paths = self.repo.work / "host_staging" / "x.json"
        commit_as_paths.write_text("{}\n", encoding="utf-8")
        commit_as(self.repo.work, "sovereign-validator",
                  NOW - timedelta(hours=5), "intake")
        (self.repo.work / "host_staging" / "y.json").write_text("{}\n")
        commit_as(self.repo.work, "sovereign-fallback",
                  NOW - timedelta(hours=1), "fallback")
        (self.repo.work / "host_staging" / "z.json").write_text("{}\n")
        commit_as(self.repo.work, "profile-owner",
                  NOW - timedelta(minutes=5), "host")

        sha, when = fl.mac_heartbeat(self.repo.work)

        self.assertEqual(when, NOW - timedelta(hours=5))
        self.assertEqual(
            git(self.repo.work, "log", "-1", "--format=%cn", sha).stdout.strip(),
            "sovereign-validator",
        )

    def test_assess_takes_over_only_after_both_ages_pass_the_bar(self):
        self.repo.stage_candidate(NOW - timedelta(minutes=150))
        git(self.repo.work, "pull", "-q", "origin", "main")

        decision = fl.assess(self.repo.work, now=NOW, stale_after=STALE)
        self.assertTrue(decision.takeover, decision)
        self.assertEqual(decision.detail["pending"][0]["path"],
                         "host_staging/cycle-a.json")

        alive = fl.assess(self.repo.work, now=NOW,
                          stale_after=timedelta(hours=11))
        self.assertEqual(alive.reason, "mac_alive")

    def test_feedback_and_older_inputs_are_not_pending(self):
        (self.repo.work / "host_staging" / "FEEDBACK.json").write_text("{}\n")
        (self.repo.work / "host_input" / "old.json").write_text("{}\n")
        commit_as(self.repo.work, "profile-owner",
                  NOW - timedelta(hours=11), "old input before the mac")
        (self.repo.work / "audit" / "mac.jsonl").write_text("{}\n")
        commit_as(self.repo.work, "sovereign-executor",
                  NOW - timedelta(hours=9), "mac")
        self.assertEqual(fl.staged_candidates(self.repo.work), [])
        mac_sha, _ = fl.mac_heartbeat(self.repo.work)
        self.assertEqual(fl.inputs_changed_since(self.repo.work, mac_sha), [])
        (self.repo.work / "host_input" / "new.json").write_text("{}\n")
        (self.repo.work / "host_input" / "FEEDBACK.json").write_text("{}\n")
        commit_as(self.repo.work, "sovereign-fallback",
                  NOW - timedelta(hours=3), "new input")
        self.assertEqual(
            fl.inputs_changed_since(self.repo.work, mac_sha),
            ["host_input/new.json"],
        )

    def test_an_input_a_cloud_pass_already_ran_is_not_stale_work(self):
        # The Mac went quiet 10 hours ago; a fallback pass 5 hours ago
        # promoted an input, ran the executor and published NEXT_RUN, and
        # the executor left that input without a receipt (a refusal).
        (self.repo.work / "host_input" / "refused.json").write_text("{}\n")
        (self.repo.work / "host_input" / "NEXT_RUN.json").write_text("{}\n")
        commit_as(self.repo.work, "sovereign-fallback",
                  NOW - timedelta(hours=5), "audit: fallback cycle result")
        unexecuted = mock.patch.object(
            fl, "unexecuted_inputs", return_value=["host_input/refused.json"])

        with unexecuted:
            quiet = fl.assess(self.repo.work, now=NOW, stale_after=STALE)
        self.assertEqual(quiet.reason, "no_pending_work", quiet)
        self.assertEqual(quiet.detail["pending"], [])

        # A lease commit is not a pass, and new host work still takes over.
        (self.repo.work / "runs" / ".gitkeep").write_text("lease\n")
        commit_as(self.repo.work, "sovereign-fallback",
                  NOW - timedelta(hours=4), "lease: fallback acquires")
        git(self.repo.work, "push", "-q", "origin", "main")
        self.repo.stage_candidate(NOW - timedelta(minutes=150))
        with unexecuted:
            due = fl.assess(self.repo.work, now=NOW, stale_after=STALE)
        self.assertTrue(due.takeover, due)
        self.assertEqual([item["path"] for item in due.detail["pending"]],
                         ["host_staging/cycle-a.json"])

    def test_cas_push_lets_exactly_one_writer_win_from_the_same_parent(self):
        other = self.repo.clone("other")
        for clone in (self.repo.work, other):
            (clone / fl.LEASE_PATH).write_text(
                render_lease(_lease(run_id=clone.name)), encoding="utf-8",
            )
            git(clone, "add", fl.LEASE_PATH)
            git(clone, "commit", "-q", "-m", "lease")

        first = fl.cas_push(self.repo.work)
        second = fl.cas_push(other)

        self.assertEqual(first[:2], (True, False))
        self.assertEqual(second[:2], (False, True))
        self.assertEqual(
            parse_lease(self.repo.show(fl.LEASE_PATH)).run_id, "work",
        )

    def test_writer_conflicts_ignore_host_staging_commits(self):
        base = git(self.repo.work, "rev-parse", "HEAD").stdout.strip()
        self.repo.stage_candidate(NOW)
        self.assertEqual(fl.writer_conflicts(self.repo.work, base, "HEAD"), [])
        self.repo.mac_commit(NOW)
        git(self.repo.work, "fetch", "-q", "origin")
        self.assertEqual(
            len(fl.writer_conflicts(self.repo.work, base, "origin/main")), 1,
        )

    def test_cli_assess_writes_the_decision_for_the_workflow(self):
        output = self.repo.root / "github_output"
        with redirect_stdout(io.StringIO()):
            code = fl.main([
                "assess", "--repo", str(self.repo.work),
                "--github-output", str(output),
            ])
        self.assertEqual(code, 0)
        self.assertIn("decision=", output.read_text(encoding="utf-8"))


def fake_pipeline(write=("audit/host-cycle.jsonl",), side_effect=None):
    calls = []

    def pipeline(root, timeline, **kwargs):
        calls.append({"root": Path(root), **kwargs})
        with timeline.step("executor"):
            for path in write:
                target = Path(root) / path
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("a", encoding="utf-8") as handle:
                    handle.write('{"record_id":"fallback"}\n')
            if side_effect is not None:
                side_effect()
        return rfe.PassResult()

    pipeline.calls = calls
    return pipeline


class ShadowPassTests(unittest.TestCase):
    def setUp(self):
        self.repo = ProfileRepo(self)
        self.repo.stage_candidate(NOW - timedelta(hours=3))
        git(self.repo.work, "pull", "-q", "origin", "main")
        self.scratch = self.repo.root / "scratch"

    def _shadow(self, *, force=False, pipeline=None, origin="github_fallback"):
        pipeline = pipeline or fake_pipeline()
        timeline = rfe.Timeline()
        with mock.patch.object(rfe, "run_pipeline", pipeline), \
                mock.patch.object(rfe, "assess", wraps=lambda repo, **kw:
                                  fl.assess(repo, now=NOW, **kw)), \
                redirect_stdout(io.StringIO()) as out:
            code = rfe.shadow_pass(
                self.repo.work, timeline, stale_after=STALE, force=force,
                scratch_parent=self.scratch, forecast_resolver="off",
                flex_pull=False, lease_ttl=timedelta(minutes=30),
                run_id="shadow", origin=origin,
            )
        return code, timeline, out.getvalue(), pipeline

    def test_shadow_runs_on_a_scratch_copy_and_writes_nothing(self):
        before_remote = self.repo.tip()
        before_status = git(self.repo.work, "status", "--porcelain").stdout

        code, timeline, out, pipeline = self._shadow()

        self.assertEqual(code, 0)
        self.assertNotEqual(pipeline.calls[0]["root"], self.repo.work)
        self.assertEqual(self.repo.tip(), before_remote)
        self.assertEqual(
            git(self.repo.work, "status", "--porcelain").stdout, before_status,
        )
        self.assertFalse((self.repo.work / fl.LEASE_PATH).exists())
        self.assertEqual(list(self.scratch.iterdir()), [])
        names = [step.name for step in timeline.steps]
        self.assertEqual(
            names,
            ["assess", "scratch_worktree", "executor", "would_publish",
             "scratch_cleanup"],
        )
        self.assertIn("would acquire lease (not written)", out)
        self.assertIn('"audit": 1', timeline.steps[3].detail)

    def test_shadow_skips_when_the_mac_is_alive_unless_forced(self):
        self.repo.mac_commit(NOW - timedelta(minutes=10))
        git(self.repo.work, "pull", "-q", "origin", "main")
        code, timeline, _out, pipeline = self._shadow()
        self.assertEqual((code, pipeline.calls), (0, []))
        code, _timeline, _out, pipeline = self._shadow(force=True)
        self.assertEqual(len(pipeline.calls), 1)

    def test_shadow_reports_paths_live_mode_would_refuse(self):
        pipeline = fake_pipeline(write=("README.md",))
        _code, timeline, out, _pipeline = self._shadow(pipeline=pipeline)
        self.assertIn("live mode would refuse to publish", out)
        self.assertEqual(timeline.steps[3].status, "refused")

    def test_shadow_with_the_manual_origin_holds_no_lease(self):
        _code, _timeline, out, pipeline = self._shadow(origin="manual")
        self.assertIn("origin manual holds no lease", out)
        self.assertNotIn("would acquire lease", out)
        self.assertEqual(pipeline.calls[0]["origin"], "manual")


ACTIONS = {"GITHUB_ACTIONS": "true"}
AZURE = {"CONTAINER_APP_JOB_EXECUTION_NAME": "example-fallback-x1"}


class OriginTests(unittest.TestCase):
    def resolve(self, flag, environ, *, mode="live", run_id="1/1"):
        return rfe.resolve_origin(flag, mode=mode, run_id=run_id,
                                  environ=environ)

    def test_declared_origin_must_match_its_platform(self):
        self.assertEqual(self.resolve("github_fallback", ACTIONS),
                         "github_fallback")
        self.assertEqual(
            self.resolve("azure_fallback", AZURE,
                         run_id="azure/example-fallback-x1"),
            "azure_fallback",
        )
        refused = {
            "github_fallback_origin_requires_github_actions": [
                ("github_fallback", {}),
                ("github_fallback", AZURE),
                ("github_fallback", {**ACTIONS, **AZURE}),
            ],
            "azure_fallback_origin_on_github_actions": [
                ("azure_fallback", {**ACTIONS, **AZURE}),
            ],
            "azure_fallback_origin_requires_container_apps_job": [
                ("azure_fallback", {}),
                ("azure_fallback", {"CONTAINER_APP_JOB_EXECUTION_NAME": " "}),
            ],
        }
        for code, cases in refused.items():
            for flag, environ in cases:
                with self.subTest(flag=flag, environ=environ):
                    with self.assertRaisesRegex(rfe.FallbackError, code):
                        self.resolve(flag, environ, mode="shadow")

    def test_origin_is_never_inferred_from_the_platform(self):
        # On Actions or in Azure, no declaration means manual in shadow and
        # a refusal in live mode.
        for environ in ({}, ACTIONS, AZURE):
            with self.subTest(environ=environ):
                self.assertEqual(
                    self.resolve(None, environ, mode="shadow"), "manual")
                with self.assertRaisesRegex(
                        rfe.FallbackError,
                        "live_mode_requires_explicit_origin"):
                    self.resolve(None, environ)
        with self.assertRaisesRegex(rfe.FallbackError,
                                    "live_mode_requires_fallback_origin"):
            self.resolve("manual", ACTIONS)

    def test_allowlist_and_environment_declaration(self):
        for flag in ("local_primary", "azure", "GITHUB_FALLBACK", "fallback"):
            with self.subTest(flag=flag):
                with self.assertRaisesRegex(rfe.FallbackError,
                                            "origin_not_allowed"):
                    self.resolve(flag, ACTIONS, mode="shadow")
        self.assertEqual(
            self.resolve(None, {**ACTIONS, rfe.ORIGIN_ENV: "github_fallback"}),
            "github_fallback",
        )
        with self.assertRaisesRegex(rfe.FallbackError, "origin_conflict"):
            self.resolve("azure_fallback",
                         {**AZURE, rfe.ORIGIN_ENV: "github_fallback"})

    def test_live_azure_run_id_must_name_this_execution(self):
        with self.assertRaisesRegex(rfe.FallbackError,
                                    "azure_fallback_run_id_mismatch"):
            self.resolve("azure_fallback", AZURE, run_id="azure/other")
        # A shadow pass records the origin whatever the run id.
        self.assertEqual(
            self.resolve("azure_fallback", AZURE, mode="shadow",
                         run_id="manual"),
            "azure_fallback",
        )

    def test_main_refuses_live_outside_a_declared_platform_before_git(self):
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(rfe, "live_pass") as live, \
                mock.patch.object(rfe, "_git") as git_call, \
                redirect_stdout(io.StringIO()), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            code = rfe.main(["--mode", "live", "--origin", "azure_fallback",
                             "--repo", "."])
        self.assertEqual(code, 1)
        self.assertIn("azure_fallback_origin_requires_container_apps_job",
                      err.getvalue())
        live.assert_not_called()
        git_call.assert_not_called()


class LivePassTests(unittest.TestCase):
    def setUp(self):
        self.repo = ProfileRepo(self)
        self.repo.stage_candidate(NOW - timedelta(hours=3))
        self.runner = self.repo.clone("runner")
        patcher = mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true"})
        patcher.start()
        self.addCleanup(patcher.stop)
        for module in (fl, rfe):
            clock = mock.patch.object(module, "datetime", wraps=datetime)
            frozen = clock.start()
            frozen.now.return_value = NOW
            self.addCleanup(clock.stop)

    def _live(self, pipeline, *, assess=None, integrity=0,
              origin="github_fallback", run_id="77/1", sleep=lambda seconds: None):
        timeline = rfe.Timeline()
        real_assess = assess or (
            lambda repo, **kw: fl.assess(repo, now=NOW, **kw)
        )
        with mock.patch.object(rfe, "run_pipeline", pipeline), \
                mock.patch.object(rfe, "assess", real_assess), \
                mock.patch.object(rfe, "run_module", return_value=integrity), \
                redirect_stdout(io.StringIO()):
            code = rfe.live_pass(
                self.runner, timeline, stale_after=STALE,
                lease_ttl=timedelta(minutes=30), grace=timedelta(0),
                run_id=run_id, forecast_resolver="off", flex_pull=False,
                origin=origin, sleep=sleep,
            )
        return code, timeline

    def test_takeover_acquires_runs_and_publishes_with_the_release(self):
        code, timeline = self._live(fake_pipeline())

        self.assertEqual(code, 0)
        lease = parse_lease(self.repo.show(fl.LEASE_PATH))
        self.assertEqual((lease.epoch, lease.state, lease.run_id),
                         (1, "released", "77/1"))
        self.assertIn("fallback", self.repo.show("audit/host-cycle.jsonl"))
        log = self.repo.committers()
        self.assertTrue(log[0].startswith(
            "sovereign-fallback audit: fallback cycle result"))
        self.assertTrue(log[1].startswith(
            "sovereign-fallback lease: github fallback acquires executor epoch 1"))
        self.assertEqual(timeline.steps[-1].detail, "published")

    def test_mac_heartbeat_during_required_grace_prevents_cloud_acquisition(self):
        waits = []

        def mac_returns(seconds):
            waits.append(seconds)
            self.repo.mac_commit(NOW)

        pipeline = fake_pipeline()
        code, timeline = self._live(pipeline, sleep=mac_returns)

        self.assertEqual((code, pipeline.calls), (0, []))
        self.assertEqual(len(waits), 1)
        self.assertGreaterEqual(waits[0], 30)
        self.assertIsNone(self.repo.show(fl.LEASE_PATH))
        self.assertEqual(timeline.steps[-1].detail, "skip:mac_alive")

    def _successor_takes_over(self):
        cloud = self.repo.clone("successor")
        previous = fl.read_lease_at(cloud)
        fl.datetime.now.return_value = previous.expires_at
        rfe.datetime.now.return_value = previous.expires_at
        lease = acquire(
            previous, now=previous.expires_at, ttl=timedelta(minutes=30),
            run_id="successor/1", reason="expired predecessor",
            base_commit=self.repo.tip(), holder="azure_fallback",
        )
        (cloud / fl.LEASE_PATH).write_text(render_lease(lease))
        git(cloud, "add", fl.LEASE_PATH)
        rfe._commit(cloud, "lease: successor acquires")
        self.assertTrue(fl.cas_push(cloud)[0])

    def test_cloud_stale_epoch_aborts_before_push_and_does_not_release_new_owner(self):
        pipeline = fake_pipeline(
            write=("audit/fallback-only.jsonl",), side_effect=self._successor_takes_over,
        )
        with mock.patch.object(rfe, "cas_push", wraps=fl.cas_push) as push:
            code, timeline = self._live(pipeline)

        self.assertEqual(code, 1)
        self.assertEqual(push.call_count, 1, "only acquisition may attempt a push")
        self.assertIsNone(self.repo.show("audit/fallback-only.jsonl"))
        lease = parse_lease(self.repo.show(fl.LEASE_PATH))
        self.assertEqual((lease.epoch, lease.state, lease.run_id),
                         (2, "held", "successor/1"))
        self.assertIn("lease_epoch_stale", timeline.failure)

    def test_cloud_epoch_changes_after_fence_abort_retry_before_rebase(self):
        pushes = []

        def successor_wins(repo):
            pushes.append(repo)
            if len(pushes) == 2:
                self._successor_takes_over()
            return fl.cas_push(repo)

        with mock.patch.object(rfe, "cas_push", side_effect=successor_wins), \
                mock.patch.object(rfe, "_git", wraps=rfe._git) as git_call:
            code, timeline = self._live(fake_pipeline(write=("audit/fallback-only.jsonl",)))

        self.assertEqual(code, 1)
        self.assertEqual(len(pushes), 2, "no stale third push or cleanup release")
        self.assertFalse(any("rebase" in call.args[1:] for call in git_call.call_args_list))
        self.assertIsNone(self.repo.show("audit/fallback-only.jsonl"))
        lease = parse_lease(self.repo.show(fl.LEASE_PATH))
        self.assertEqual((lease.epoch, lease.state, lease.run_id),
                         (2, "held", "successor/1"))
        self.assertIn("lease_epoch_stale", timeline.failure)

    def test_lost_acquisition_race_writes_nothing(self):
        def racing_assess(repo, **kw):
            decision = fl.assess(repo, now=NOW, **kw)
            self.repo.mac_commit(NOW - timedelta(minutes=1))
            return decision

        pipeline = fake_pipeline()
        code, _timeline = self._live(pipeline, assess=racing_assess)

        self.assertEqual((code, pipeline.calls), (0, []))
        self.assertIsNone(self.repo.show(fl.LEASE_PATH))
        self.assertFalse(any(
            line.startswith("sovereign-fallback") for line in self.repo.committers()
        ))

    def test_mac_publish_between_cloud_recheck_and_lease_cas_wins(self):
        pipeline = fake_pipeline()

        def mac_wins(repo):
            self.repo.mac_commit(NOW)
            return fl.cas_push(repo)

        with mock.patch.object(rfe, "cas_push", side_effect=mac_wins):
            code, _timeline = self._live(pipeline)

        self.assertEqual((code, pipeline.calls), (0, []))
        self.assertIsNone(self.repo.show(fl.LEASE_PATH))
        self.assertTrue(self.repo.committers()[0].startswith("sovereign-executor"))

    def test_cloud_expired_lease_aborts_before_publication(self):
        def expires():
            fl.datetime.now.return_value = NOW + timedelta(minutes=30)
            rfe.datetime.now.return_value = NOW + timedelta(minutes=30)

        pipeline = fake_pipeline(
            write=("audit/fallback-only.jsonl",), side_effect=expires,
        )
        with mock.patch.object(rfe, "cas_push", wraps=fl.cas_push) as push:
            code, timeline = self._live(pipeline)

        self.assertEqual(code, 1)
        self.assertEqual(push.call_count, 2, "acquisition and cleanup release only")
        self.assertIn("lease_expired", timeline.failure)
        self.assertIsNone(self.repo.show("audit/fallback-only.jsonl"))
        self.assertEqual(parse_lease(self.repo.show(fl.LEASE_PATH)).state, "released")

    def test_mac_write_under_the_lease_abandons_the_fallback_work(self):
        pipeline = fake_pipeline(
            write=("audit/fallback-only.jsonl",),
            side_effect=lambda: self.repo.mac_commit(NOW),
        )
        code, timeline = self._live(pipeline)

        self.assertEqual(code, 1)
        self.assertIsNone(self.repo.show("audit/fallback-only.jsonl"))
        self.assertTrue(
            timeline.steps[-1].detail.startswith("abandoned_writer_conflict")
        )
        self.assertEqual(parse_lease(self.repo.show(fl.LEASE_PATH)).state,
                         "released")

    def test_host_staging_commit_during_the_pass_is_rebased_over(self):
        pipeline = fake_pipeline(
            side_effect=lambda: self.repo.stage_candidate(NOW, "cycle-b.json"),
        )
        code, _timeline = self._live(pipeline)

        self.assertEqual(code, 0)
        self.assertIsNotNone(self.repo.show("host_staging/cycle-b.json"))
        self.assertIn("fallback", self.repo.show("audit/host-cycle.jsonl"))
        self.assertEqual(parse_lease(self.repo.show(fl.LEASE_PATH)).state,
                         "released")

    def test_unexpected_paths_are_never_published(self):
        code, _timeline = self._live(fake_pipeline(write=("README.md",)))

        self.assertEqual(code, 1)
        self.assertIsNone(self.repo.show("README.md"))
        self.assertEqual(parse_lease(self.repo.show(fl.LEASE_PATH)).state,
                         "released")

    def _approve_azure_live(self, max_mode="live"):
        approval = {
            "scope": "azure_always_on_executor",
            "approved_by": "operator",
            "approved_at": "2026-10-28T09:00:00+01:00",
            "subscription_sha256": "0" * 64,
            "resource_group": "example-rg",
            "max_mode": max_mode,
            "monthly_cap_eur": 25,
        }
        git(self.repo.work, "pull", "-q", "--rebase", "origin", "main")
        path = self.repo.work / rfe.AZURE_APPROVAL_PATH
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(approval), encoding="utf-8")
        commit_as(self.repo.work, "profile-owner",
                  NOW - timedelta(hours=4), "operator approval")
        git(self.repo.work, "push", "-q", "origin", "main")

    def test_azure_live_without_a_live_approval_on_main_writes_nothing(self):
        for approval in (None, "shadow"):
            with self.subTest(approval=approval):
                if approval:
                    self._approve_azure_live(max_mode=approval)
                before = self.repo.tip()
                pipeline = fake_pipeline()
                with self.assertRaisesRegex(rfe.FallbackError,
                                            "azure_live_not_approved"):
                    self._live(pipeline, origin="azure_fallback",
                               run_id="azure/job-1")
                self.assertEqual(self.repo.tip(), before)
                self.assertEqual(pipeline.calls, [])
                self.assertIsNone(self.repo.show(fl.LEASE_PATH))

    def test_approved_azure_takeover_records_the_azure_holder_and_host(self):
        self._approve_azure_live()
        pipeline = fake_pipeline()
        code, timeline = self._live(pipeline, origin="azure_fallback",
                                    run_id="azure/job-1")

        self.assertEqual(code, 0, timeline.table())
        self.assertEqual(pipeline.calls[0]["origin"], "azure_fallback")
        lease = parse_lease(self.repo.show(fl.LEASE_PATH))
        self.assertEqual((lease.holder, lease.state, lease.run_id),
                         ("azure_fallback", "released", "azure/job-1"))
        log = self.repo.committers()
        self.assertTrue(log[1].startswith(
            "sovereign-fallback lease: azure fallback acquires executor "
            "epoch 1"))
        body = subprocess.run(
            ["git", "--git-dir", str(self.repo.remote), "log", "-1",
             "--format=%B", "main"],
            capture_output=True, text=True, check=True,
        ).stdout
        self.assertIn("Executed by the Azure Container Apps fallback", body)

    def test_integrity_failure_releases_without_publishing(self):
        def failing(root, timeline, **kwargs):
            fake_pipeline()(root, timeline, **kwargs)
            return rfe.PassResult(integrity_code=1)

        code, _timeline = self._live(failing)
        self.assertEqual(code, 1)
        self.assertNotIn("fallback", self.repo.show("audit/host-cycle.jsonl"))
        self.assertEqual(parse_lease(self.repo.show(fl.LEASE_PATH)).state,
                         "released")


class WorkflowContractTests(unittest.TestCase):
    def setUp(self):
        self.text = (
            ROOT / ".github" / "workflows" / "fallback-executor.yml"
        ).read_text(encoding="utf-8")

    def test_fallback_workflow_sweeps_every_two_hours_in_shadow_by_default(self):
        trigger = self.text.split("\nconcurrency:", 1)[0]
        active = [
            line for line in trigger.splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertIn("on:", active)
        self.assertIn("  workflow_dispatch:", active)
        self.assertIn("    - cron: '41 */4 * * *'", active)
        self.assertFalse(any(
            re.match(r"\s*(push|pull_request)\s*:", line)
            for line in active
        ))
        # A scheduled run has no inputs: it stays shadow unless the operator
        # sets the repository variable FALLBACK_SCHEDULED_MODE=live.
        self.assertNotIn("github.event.inputs.mode || 'live'", self.text)
        self.assertIn(
            "github.event.inputs.mode || vars.FALLBACK_SCHEDULED_MODE || 'shadow'",
            self.text,
        )
        self.assertRegex(
            trigger, r"options: \[shadow, live\]\n\s+default: shadow",
        )

    def test_job_timeout_stays_below_the_lease_ttl(self):
        timeout = int(re.search(r"timeout-minutes: (\d+)", self.text)[1])
        self.assertLess(timeout, rfe.DEFAULT_LEASE_TTL_MINUTES)
        self.assertIn("group: host-cycle-executor", self.text)

    def test_flex_secrets_are_only_exposed_when_requested(self):
        for name in ("IBKR_FLEX_TOKEN", "IBKR_FLEX_QUERY_ID"):
            self.assertIn(
                f"{name}: ${{{{ github.event.inputs.flex_pull == 'true' "
                f"&& secrets.{name} || '' }}}}",
                self.text,
            )


SUCCESS = (
    b"<FlexStatementResponse><Status>Success</Status>"
    b"<ReferenceCode>555</ReferenceCode></FlexStatementResponse>"
)
STATEMENT = (
    b"<FlexQueryResponse><FlexStatements count='1'>"
    b"<FlexStatement accountId='U7654321' fromDate='20261023' toDate='20261023'>"
    b"<OpenPositions><OpenPosition accountId='U7654321' assetCategory='STK' "
    b"symbol='QWK' position='800' markPrice='41.67'/></OpenPositions>"
    b"<CashReport><CashReportCurrency endingCash='7700.12'/></CashReport>"
    b"</FlexStatement></FlexStatements></FlexQueryResponse>"
)
RECIPIENT = "age1" + "q" * 58
ENV = {"IBKR_FLEX_TOKEN": "tok-secret-123", "IBKR_FLEX_QUERY_ID": "q-9"}


class FlexEncryptedPullTests(unittest.TestCase):
    def setUp(self):
        self.out = Path(tempfile.mkdtemp(prefix="flex-out-"))
        self.addCleanup(shutil.rmtree, self.out, True)

    def _fetch(self, url):
        return SUCCESS if "SendRequest" in url else STATEMENT

    def _encrypt(self, payload, recipient):
        self.assertEqual(recipient, RECIPIENT)
        return flex.AGE_HEADER + b"\n" + bytes(reversed(payload))

    def _pull(self, **kwargs):
        values = dict(env=ENV, recipient=RECIPIENT, fetch=self._fetch,
                      encrypt=self._encrypt, now=NOW)
        values.update(kwargs)
        with redirect_stdout(io.StringIO()) as out:
            status = flex.pull_encrypted(self.out, **values)
        return status, out.getvalue()

    def test_only_ciphertext_and_a_non_numeric_status_line_are_written(self):
        status, printed = self._pull()

        self.assertEqual(status["status"], "ok")
        files = sorted(path.name for path in self.out.iterdir())
        self.assertEqual(files, ["STATUS.jsonl", "flex-20261027T120000Z.xml.age"])
        ciphertext = (self.out / files[1]).read_bytes()
        self.assertTrue(ciphertext.startswith(flex.AGE_HEADER))
        self.assertNotIn(b"U7654321", ciphertext)
        line = (self.out / "STATUS.jsonl").read_text(encoding="utf-8")
        record = json.loads(line)
        self.assertEqual(record["sections_present"],
                         ["OpenPositions", "CashReport"])
        for text in (line, printed):
            for secret in ("U7654321", "800", "41.67", "7700", "20261023",
                           "tok-secret-123"):
                self.assertNotIn(secret, text)
        body = {k: v for k, v in record.items() if k not in ("at", "ciphertext")}
        self.assertFalse(re.search(r"\d", json.dumps(body)), body)

    def test_missing_configuration_is_reported_not_failed(self):
        status, _printed = self._pull(env={}, recipient=None)
        self.assertEqual(status["status"], "not_configured")
        self.assertEqual(list(self.out.iterdir()), [])

    def test_failures_redact_the_token_and_are_disclosed(self):
        def boom(url):
            raise OSError(f"connect failed for {url}")

        status, printed = self._pull(fetch=boom)
        self.assertEqual(status["status"], "failed")
        self.assertNotIn("tok-secret-123", printed)
        self.assertNotIn("tok-secret-123",
                         (self.out / "STATUS.jsonl").read_text(encoding="utf-8"))

    def test_output_without_an_age_header_is_never_written(self):
        status, _printed = self._pull(encrypt=lambda payload, recipient: payload)
        self.assertEqual(status["status"], "failed")
        self.assertFalse(any(self.out.glob("*.age")))

    def test_recipient_must_be_an_age_public_key(self):
        path = self.out / "recipient.txt"
        path.write_text("# mac key\n" + RECIPIENT + "\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"FLEX_AGE_RECIPIENT": ""}):
            self.assertEqual(flex.load_recipient(path), RECIPIENT)
            path.write_text("AGE-SECRET-KEY-1ABC\n", encoding="utf-8")
            with self.assertRaisesRegex(flex.FlexError, "recipient_invalid"):
                flex.load_recipient(path)


if __name__ == "__main__":
    unittest.main()
