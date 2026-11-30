"""Actions event executor (#416): the github_event origin of a deployment
without a Mac (docs/NO_MAC_DEPLOYMENT.md).

Lease and decision rules, the live pass, the brain-report duty and the
workflows' deployment switch. Every git test uses local bare remotes under
the temp directory; nothing touches the network.
"""
from __future__ import annotations

from datetime import timedelta
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from contextlib import redirect_stdout
from unittest import mock

import pytest

yaml = pytest.importorskip("yaml")
# Operator tooling (ops/) is not part of the shared core; these tests run where it is installed.
fl = pytest.importorskip("ops.fallback_lease")
rfe = pytest.importorskip("ops.run_fallback_executor")
_ops_fallback_lease = pytest.importorskip("ops.fallback_lease")
PendingItem = _ops_fallback_lease.PendingItem
decide = _ops_fallback_lease.decide
mac_gate = _ops_fallback_lease.mac_gate
parse_lease = _ops_fallback_lease.parse_lease
render_lease = _ops_fallback_lease.render_lease

from . import integrity

from .test_fallback_executor import (
    ACTIONS,
    AZURE,
    NOW,
    STALE,
    ProfileRepo,
    _lease,
    commit_as,
    fake_pipeline,
    git,
)

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
SWITCH = {"EXECUTOR_PRIMARY": "github_event"}


class EventLeaseTests(unittest.TestCase):
    def test_event_lease_round_trips_blocks_fallbacks_and_the_mac_yields(self):
        lease = _lease(holder="github_event")
        self.assertEqual(parse_lease(render_lease(lease)), lease)
        code, message = mac_gate(lease, NOW)
        self.assertEqual(code, fl.YIELD_EXIT)
        self.assertTrue(message.startswith("yield:github_event:epoch=1"))
        for holder in ("github_fallback", "azure_fallback"):
            with self.subTest(holder=holder):
                with self.assertRaisesRegex(
                        fl.LeaseError, "lease_active:github_event:1"):
                    _lease(previous=lease, holder=holder,
                           now=NOW + timedelta(minutes=10))
        # And it never writes under a fallback's live lease either.
        with self.assertRaisesRegex(fl.LeaseError,
                                    "lease_active:azure_fallback:1"):
            _lease(previous=_lease(holder="azure_fallback"),
                   holder="github_event", now=NOW + timedelta(minutes=10))


class EventDecideTests(unittest.TestCase):
    def _decide(self, *, heartbeat_minutes=None, pending=(), lease=None,
                daily=False, event_primary=True):
        heartbeat = (
            None if heartbeat_minutes is None
            else NOW - timedelta(minutes=heartbeat_minutes)
        )
        return decide(
            now=NOW, lease=lease, mac_heartbeat_at=heartbeat,
            pending=None if pending is None else list(pending),
            stale_after=STALE, event_primary=event_primary, daily=daily,
        )

    def _item(self, minutes):
        return PendingItem("host_staging/c.json", "staged",
                           NOW - timedelta(minutes=minutes))

    def test_fresh_staged_work_is_taken_over_without_the_stale_bar(self):
        decision = self._decide(pending=[self._item(1)])
        self.assertEqual((decision.action, decision.reason),
                         ("takeover", "event_primary_with_pending_work"))
        # The same facts never move a fallback.
        self.assertEqual(
            self._decide(pending=[self._item(1)], event_primary=False).reason,
            "pending_work_not_stale",
        )

    def test_a_live_mac_or_any_live_lease_still_stops_it(self):
        self.assertEqual(
            self._decide(heartbeat_minutes=30, pending=None).reason,
            "mac_alive",
        )
        for holder in ("azure_fallback", "github_fallback", "github_event"):
            with self.subTest(holder=holder):
                decision = self._decide(pending=[self._item(1)],
                                        lease=_lease(holder=holder))
                self.assertEqual(decision.reason, f"lease_held_by_{holder}")
        # Expired or released, the lease is no obstacle.
        expired = _lease(holder="azure_fallback",
                         now=NOW - timedelta(minutes=31))
        self.assertTrue(self._decide(pending=[self._item(1)],
                                     lease=expired).takeover)

    def test_nothing_staged_is_a_skip_unless_it_is_the_daily_duty(self):
        self.assertEqual(self._decide(pending=[]).reason, "no_pending_work")
        daily = self._decide(pending=[], daily=True)
        self.assertEqual((daily.action, daily.reason),
                         ("takeover", "event_primary_daily_duties"))
        self.assertEqual(
            self._decide(heartbeat_minutes=30, pending=None,
                         daily=True).reason,
            "mac_alive",
        )
        with self.assertRaisesRegex(ValueError, "daily_requires_event_primary"):
            self._decide(pending=[], daily=True, event_primary=False)


class EventAssessTests(unittest.TestCase):
    def setUp(self):
        # The seed is a Mac commit 10 hours before NOW.
        self.repo = ProfileRepo(self)

    def test_only_staged_candidates_count_and_no_journal_is_read(self):
        (self.repo.work / "host_input" / "refused.json").write_text("{}\n")
        commit_as(self.repo.work, "profile-owner",
                  NOW - timedelta(hours=3), "an input that never ran")
        git(self.repo.work, "push", "-q", "origin", "main")
        with mock.patch.object(fl, "unexecuted_inputs",
                               side_effect=AssertionError("journal read")):
            idle = fl.assess(self.repo.work, now=NOW, stale_after=STALE,
                             event_primary=True)
            self.assertEqual(idle.reason, "no_pending_work")
            self.repo.stage_candidate(NOW - timedelta(minutes=1))
            git(self.repo.work, "pull", "-q", "origin", "main")
            decision = fl.assess(self.repo.work, now=NOW, stale_after=STALE,
                                 event_primary=True)
        self.assertEqual(decision.reason, "event_primary_with_pending_work")
        self.assertEqual(
            [item["path"] for item in decision.detail["pending"]],
            ["host_staging/cycle-a.json"],
        )

    def test_its_own_commits_are_never_a_mac_heartbeat(self):
        (self.repo.work / "audit" / "event.jsonl").write_text("{}\n")
        commit_as(self.repo.work, fl.EVENT_COMMITTER,
                  NOW - timedelta(minutes=5), "audit: event")
        _sha, when = fl.mac_heartbeat(self.repo.work)
        self.assertEqual(when, NOW - timedelta(hours=10))

    def test_cli_assess_event_primary_and_daily(self):
        self.repo.stage_candidate(NOW - timedelta(minutes=1))
        git(self.repo.work, "pull", "-q", "origin", "main")
        output = self.repo.root / "github_output"
        with redirect_stdout(io.StringIO()) as out:
            code = fl.main([
                "assess", "--repo", str(self.repo.work), "--event-primary",
                "--github-output", str(output),
            ])
        self.assertEqual(code, 0)
        self.assertIn("decision=takeover\n", output.read_text())
        self.assertIn("event_primary_with_pending_work", out.getvalue())
        with redirect_stdout(io.StringIO()), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            code = fl.main(["assess", "--repo", str(self.repo.work),
                            "--daily"])
        self.assertEqual(code, 1)
        self.assertIn("daily_requires_event_primary", err.getvalue())


class EventOriginTests(unittest.TestCase):
    def resolve(self, environ, *, mode="live"):
        return rfe.resolve_origin("github_event", mode=mode, run_id="1/1",
                                  environ=environ)

    def test_actions_only_and_live_needs_the_deployment_switch(self):
        self.assertEqual(self.resolve(ACTIONS, mode="shadow"), "github_event")
        self.assertEqual(self.resolve({**ACTIONS, **SWITCH}), "github_event")
        for switch in ({}, {"EXECUTOR_PRIMARY": ""},
                       {"EXECUTOR_PRIMARY": "mac"}):
            with self.subTest(switch=switch):
                with self.assertRaisesRegex(
                        rfe.FallbackError,
                        "github_event_live_requires_executor_primary"):
                    self.resolve({**ACTIONS, **switch})
        for environ in ({}, SWITCH, AZURE, {**ACTIONS, **AZURE, **SWITCH}):
            with self.subTest(environ=environ):
                with self.assertRaisesRegex(
                        rfe.FallbackError,
                        "github_event_origin_requires_github_actions"):
                    self.resolve(environ, mode="shadow")

    def _main(self, environ, *argv):
        with mock.patch.dict(os.environ, environ, clear=True), \
                mock.patch.object(rfe, "live_pass") as live, \
                mock.patch.object(rfe, "shadow_pass") as shadow, \
                mock.patch.object(rfe, "_git") as git_call, \
                redirect_stdout(io.StringIO()), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            code = rfe.main(["--repo", ".", *argv])
        self.assertEqual(code, 1)
        live.assert_not_called()
        shadow.assert_not_called()
        git_call.assert_not_called()
        return err.getvalue()

    def test_main_refuses_before_git_without_the_switch_or_the_origin(self):
        self.assertIn(
            "github_event_live_requires_executor_primary_github_event",
            self._main(ACTIONS, "--mode", "live", "--origin", "github_event"),
        )
        self.assertIn(
            "daily_requires_github_event_origin",
            self._main(ACTIONS, "--mode", "shadow", "--daily",
                       "--origin", "github_fallback"),
        )


class EventLivePassTests(unittest.TestCase):
    def setUp(self):
        self.repo = ProfileRepo(self)
        self.runner = self.repo.clone("runner")
        patcher = mock.patch.dict(os.environ, {**ACTIONS, **SWITCH})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _live(self, pipeline, *, daily=False):
        timeline = rfe.Timeline()
        with mock.patch.object(rfe, "run_pipeline", pipeline), \
                mock.patch.object(
                    rfe, "assess",
                    lambda repo, **kw: fl.assess(repo, now=NOW, **kw)), \
                mock.patch.object(rfe, "run_module", return_value=0), \
                redirect_stdout(io.StringIO()):
            code = rfe.live_pass(
                self.runner, timeline, stale_after=STALE,
                lease_ttl=timedelta(minutes=35), grace=timedelta(0),
                run_id="88/1", forecast_resolver="off", flex_pull=False,
                origin="github_event", daily=daily, sleep=lambda seconds: None,
            )
        return code, timeline

    def _body(self, ref="main"):
        return subprocess.run(
            ["git", "--git-dir", str(self.repo.remote), "log", "-1",
             "--format=%B", ref],
            capture_output=True, text=True, check=True,
        ).stdout

    def test_a_fresh_candidate_is_published_as_the_event_primary(self):
        self.repo.stage_candidate(NOW - timedelta(minutes=1))
        pipeline = fake_pipeline()
        code, timeline = self._live(pipeline)

        self.assertEqual(code, 0, timeline.table())
        self.assertEqual(pipeline.calls[0]["origin"], "github_event")
        self.assertFalse(pipeline.calls[0]["brain_report"])
        lease = parse_lease(self.repo.show(fl.LEASE_PATH))
        self.assertEqual((lease.holder, lease.state, lease.run_id),
                         ("github_event", "released", "88/1"))
        self.assertEqual(lease.release_reason, "event pass published")
        log = self.repo.committers()
        self.assertTrue(log[0].startswith(
            "sovereign-event audit: event cycle result and host feedback"))
        self.assertTrue(log[1].startswith(
            "sovereign-event lease: github event acquires executor epoch 1"))
        self.assertIn("the primary of this deployment "
                      "(EXECUTOR_PRIMARY=github_event)", self._body())
        # Its publish is not a Mac heartbeat.
        _sha, when = fl.mac_heartbeat(self.runner, "origin/main")
        self.assertEqual(when, NOW - timedelta(hours=10))

    def test_a_live_mac_or_a_fallback_lease_means_nothing_is_written(self):
        self.repo.stage_candidate(NOW - timedelta(minutes=1))
        self.repo.mac_commit(NOW - timedelta(minutes=10))
        before = self.repo.tip()
        pipeline = fake_pipeline()
        self.assertEqual(self._live(pipeline)[0], 0)
        self.assertEqual((self.repo.tip(), pipeline.calls), (before, []))

        other = ProfileRepo(self)
        other.stage_candidate(NOW - timedelta(minutes=1))
        azure = _lease(holder="azure_fallback", ttl=timedelta(minutes=75))
        (other.work / fl.LEASE_PATH).write_text(render_lease(azure))
        commit_as(other.work, fl.FALLBACK_COMMITTER, NOW - timedelta(minutes=2),
                  "lease: azure fallback acquires executor epoch 1")
        git(other.work, "push", "-q", "origin", "main")
        self.repo, self.runner = other, other.clone("runner")
        before = other.tip()
        code, timeline = self._live(fake_pipeline())
        self.assertEqual(code, 0)
        self.assertEqual(other.tip(), before)
        self.assertIn("lease_held_by_azure_fallback",
                      [step.detail for step in timeline.steps][-1])

    def test_daily_duty_runs_with_nothing_staged_and_publishes_the_report(self):
        report = "reports/brain/2026-10-27.md"
        pipeline = fake_pipeline(write=("audit/host-cycle.jsonl", report))
        code, timeline = self._live(pipeline, daily=True)

        self.assertEqual(code, 0, timeline.table())
        self.assertEqual(timeline.steps[1].detail,
                         "takeover:event_primary_daily_duties")
        self.assertTrue(pipeline.calls[0]["brain_report"])
        self.assertIsNotNone(self.repo.show(report))
        self.assertEqual(parse_lease(self.repo.show(fl.LEASE_PATH)).state,
                         "released")

    def test_a_report_outside_the_daily_duty_is_never_published(self):
        self.repo.stage_candidate(NOW - timedelta(minutes=1))
        report = "reports/brain/2026-10-27.md"
        code, _timeline = self._live(fake_pipeline(write=(report,)))
        self.assertEqual(code, 1)
        self.assertIsNone(self.repo.show(report))
        lease = parse_lease(self.repo.show(fl.LEASE_PATH))
        self.assertEqual((lease.holder, lease.state),
                         ("github_event", "released"))
        self.assertTrue(self.repo.committers()[0].startswith(
            "sovereign-event lease: github event releases executor epoch 1"))


class PipelineBrainReportTests(unittest.TestCase):
    def _modules(self, *, brain_report, integrity=0):
        calls = []

        def run_module(root, module, *args, timeout=None):
            calls.append((module, *args))
            return integrity if module == "runtime.integrity" else 0

        root = Path(tempfile.mkdtemp(prefix="pipeline-"))
        self.addCleanup(shutil.rmtree, root, True)
        with mock.patch.object(rfe, "_process_current", return_value=0), \
                mock.patch.object(rfe, "run_module", run_module), \
                redirect_stdout(io.StringIO()):
            result = rfe.run_pipeline(root, rfe.Timeline(), origin="github_event",
                                      brain_report=brain_report)
        return calls, result

    def test_the_report_runs_after_a_passing_integrity_and_only_when_asked(self):
        without, result = self._modules(brain_report=False)
        # The fallback pipeline, unchanged: no report step.
        self.assertEqual([call[0] for call in without], [
            "runtime.run_host_cycle", "ops.run_schedule_watchdog",
            "runtime.run_host_cycle", "runtime.integrity",
        ])
        self.assertIsNone(result.brain_report_code)
        with_report, result = self._modules(brain_report=True)
        self.assertEqual(with_report[:-1], without)
        self.assertEqual(with_report[-1],
                         ("ops.brain_report", "--repo", ".", "--publish"))
        self.assertEqual(result.brain_report_code, 0)
        failed, _result = self._modules(brain_report=True, integrity=1)
        self.assertEqual(failed[-1][0], "runtime.integrity")


def _workflow(name):
    document = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    # YAML 1.1 reads the bare key `on` as true.
    document["on"] = document.pop(True, document.get("on"))
    return document


SWEEP = "41 */4 * * *"
DAILY = "23 21 * * 1-5"


def gh_if(expression, *, event, primary="", mode=None, schedule=None,
          actor="profile-owner"):
    """Evaluate a job `if:` built from ==, !=, &&, || and parentheses.

    An unset repository variable is the empty string in GitHub's `vars`
    context; `inputs` is empty outside workflow_dispatch, and
    `github.event.schedule` is the cron line of a scheduled run.
    """
    context = {
        "vars": SimpleNamespace(EXECUTOR_PRIMARY=primary),
        "github": SimpleNamespace(
            event_name=event, actor=actor,
            event=SimpleNamespace(schedule=schedule),
        ),
        "inputs": SimpleNamespace(mode=mode),
    }
    allowed = re.sub(r"'[^']*'", "''", expression)
    if re.search(r"[^\w\s.'=!&|()\[\]-]", allowed):
        raise ValueError(f"unsupported expression: {expression}")
    python = expression.replace("||", " or ").replace("&&", " and ")
    return bool(eval(python, {"__builtins__": {}}, context))


class EventWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.event = _workflow("event-executor.yml")
        self.daily = _workflow("event-daily.yml")
        self.fallback = _workflow("fallback-executor.yml")

    def _job(self, document, name=None):
        if name is not None:
            return document["jobs"][name]
        (job,) = document["jobs"].values()
        return job

    def _step(self, job, name):
        return next(step for step in job["steps"]
                    if step.get("name") == name)

    def test_event_workflow_triggers_on_host_staging_pushes_to_main_only(self):
        self.assertEqual(set(self.event["on"]), {"push", "workflow_dispatch"})
        self.assertEqual(self.event["on"]["push"], {
            "branches": ["main"], "paths": ["host_staging/**"],
        })
        mode = self.event["on"]["workflow_dispatch"]["inputs"]["mode"]
        self.assertEqual((mode["options"], mode["default"]),
                         (["shadow", "live"], "shadow"))
        # The daily duties are only ever called; the one scheduled workflow
        # carries their cron line (runtime.integrity, single scheduler).
        self.assertEqual(set(self.daily["on"]), {"workflow_call"})
        self.assertEqual(
            [entry["cron"] for entry in self.fallback["on"]["schedule"]],
            [SWEEP, DAILY],
        )
        self.assertEqual(integrity.scheduled_workflows(ROOT),
                         ["fallback-executor.yml"])
        self.assertEqual(self._job(self.fallback, "event-daily")["uses"],
                         "./.github/workflows/event-daily.yml")

    def test_the_variable_gate_keeps_every_event_job_inert_when_unset(self):
        event = self._job(self.event)["if"]
        self.assertFalse(gh_if(event, event="push"))
        self.assertFalse(gh_if(event, event="push", primary="mac"))
        self.assertTrue(gh_if(event, event="push", primary="github_event"))
        self.assertFalse(gh_if(event, event="workflow_dispatch", mode="live"))
        # Shadow writes nothing, so it may run for timing.
        self.assertTrue(gh_if(event, event="workflow_dispatch", mode="shadow"))

        caller = self._job(self.fallback, "event-daily")["if"]
        called = self._job(self.daily)["if"]
        for condition in (caller, called):
            with self.subTest(condition=condition):
                self.assertFalse(gh_if(condition, event="schedule",
                                       schedule=DAILY))
                self.assertFalse(gh_if(condition, event="schedule",
                                       schedule=DAILY, primary="mac"))
                self.assertTrue(gh_if(condition, event="schedule",
                                      schedule=DAILY, primary="github_event"))
        self.assertFalse(gh_if(caller, event="schedule", schedule=SWEEP,
                               primary="github_event"))
        self.assertFalse(gh_if(caller, event="workflow_dispatch",
                               mode="live", primary="github_event"))

    def test_the_switch_stands_the_mac_era_workflows_down(self):
        sweep = self._job(self.fallback, "fallback")["if"]
        self.assertTrue(gh_if(sweep, event="schedule", schedule=SWEEP))
        self.assertFalse(gh_if(sweep, event="schedule", schedule=SWEEP,
                               primary="github_event"))
        # The daily slot never runs the sweep, switched on or not.
        self.assertFalse(gh_if(sweep, event="schedule", schedule=DAILY))
        self.assertTrue(gh_if(sweep, event="workflow_dispatch", mode="shadow",
                              primary="github_event"))
        validator = self._job(_workflow("host-input-validator.yml"))["if"]
        self.assertTrue(gh_if(validator, event="push"))
        self.assertFalse(gh_if(validator, event="push",
                               actor="github-actions[bot]"))
        self.assertFalse(gh_if(validator, event="push",
                               primary="github_event"))

    def test_one_executor_group_and_the_job_dies_before_its_lease(self):
        group = {"group": "host-cycle-executor", "cancel-in-progress": False}
        self.assertEqual(self.fallback["concurrency"], group)
        self.assertEqual(self._job(self.event)["concurrency"], group)
        # Nested under the caller's workflow-level group: the same group on
        # the called job would deadlock.
        self.assertNotIn("concurrency", self._job(self.daily))
        self.assertNotIn("concurrency", self.daily)
        for document in (self.event, self.daily):
            job = self._job(document)
            with self.subTest(workflow=document["name"]):
                run = next(step["run"] for step in job["steps"]
                           if "ops.run_fallback_executor" in step.get("run", ""))
                ttl = int(re.search(r"--lease-ttl-minutes (\d+)", run)[1])
                self.assertLess(job["timeout-minutes"] + 10, ttl)

    def test_passes_declare_the_origin_and_carry_the_switch(self):
        cases = (
            (self.event, "Event pass", "blob:none"),
            (self.daily, "Daily pass", None),
        )
        for document, name, blob_filter in cases:
            job = self._job(document)
            step = self._step(job, name)
            with self.subTest(workflow=document["name"]):
                self.assertIn("--origin github_event", step["run"])
                self.assertEqual(step["env"]["EXECUTOR_PRIMARY"],
                                 "${{ vars.EXECUTOR_PRIMARY }}")
                checkout = next(s for s in job["steps"]
                                if s.get("uses", "").startswith(
                                    "actions/checkout@"))
                self.assertEqual(checkout["with"].get("fetch-depth"), 0)
                # The brain report reads old NEXT_RUN blobs without lazy
                # fetches, so the daily job keeps every blob.
                self.assertEqual(checkout["with"].get("filter"), blob_filter)
        event_pass = self._step(self._job(self.event), "Event pass")
        self.assertEqual(event_pass["env"]["MODE"],
                         "${{ inputs.mode || 'live' }}")
        self.assertNotIn("--daily", event_pass["run"])
        daily_pass = self._step(self._job(self.daily), "Daily pass")
        self.assertIn("--mode live", daily_pass["run"])
        self.assertIn("--daily", daily_pass["run"])

    def test_flex_secrets_reach_only_the_daily_pass(self):
        self.assertNotIn("secrets.",
                         (WORKFLOWS / "event-executor.yml").read_text())
        self.assertEqual(
            set(self._job(self.fallback, "event-daily")["secrets"]),
            {"IBKR_FLEX_TOKEN", "IBKR_FLEX_QUERY_ID"},
        )
        job = self._job(self.daily)
        self.assertEqual(job["env"], {
            "FLEX_CONFIGURED": "${{ secrets.IBKR_FLEX_TOKEN != '' }}",
        })
        for step in job["steps"]:
            env = json.dumps(step.get("env", {}))
            if step.get("name") == "Daily pass":
                self.assertIn("secrets.IBKR_FLEX_TOKEN", env)
                self.assertIn("secrets.IBKR_FLEX_QUERY_ID", env)
            else:
                self.assertNotIn("secrets.", env + step.get("run", ""))


if __name__ == "__main__":
    unittest.main()
