import errno
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from ops.azure_worker import (
    DEFAULT_MAX_OUTPUT_TOKENS,
    DEFAULT_REASONING_EFFORT,
    DISCOVERY_ROLE,
    MAX_PREVIOUS_WORK_ROWS,
    build_previous_work,
    build_request,
    call_azure,
    main as azure_worker_main,
    private_text_reasons,
    run_worker,
    select_target,
)
from runtime.audit_store import AuditJournal
from runtime.opportunity_ledger import (
    MAX_FEEDBACK_ITEMS,
    identity_fingerprint,
    opportunity_ledger_summary,
)
from runtime.privacy_boundary import worker_packet_violations
from runtime.scan_candidates import extract as extract_scan_candidates
from runtime.cycle_receipt import build_receipt
from runtime.research_inbox import (
    load_inbox_record,
    research_inbox_summary,
    safe_worker_telemetry,
)

ROOT = Path(__file__).resolve().parent.parent
PLIST = ROOT / "ops" / "com.sovereign.azureworker.plist"
DISCOVERY_PLIST = ROOT / "ops" / "com.sovereign.azureworker.azure.a.discovery.plist"
INSTALLER = ROOT / "ops" / "install_azure_workers.sh"
RUNNER = ROOT / "ops" / "run_azure_worker.sh"


def feedback(*, not_shown=0):
    return {
        "opportunity_ledger": {
            "not_shown": not_shown,
            "items": [{
                "opportunity_id": "opportunity-b",
                "identity_fingerprint": "fingerprint-b",
                "state": "researching",
                "research_state": {
                    "missing_information": [{
                        "id": "question-b",
                        "question": "Question B?",
                        "status": "open",
                        "why_it_matters": "It changes valuation.",
                    }],
                },
            }, {
                "opportunity_id": "opportunity-a",
                "identity_fingerprint": "fingerprint-a",
                "state": "new",
                "research_state": {
                    "missing_information": [{
                        "id": "question-a",
                        "question": "Question A?",
                        "status": "open",
                        "why_it_matters": "It changes the thesis.",
                    }],
                },
            }],
        },
    }


def discovery_worker_record(
    record_id: str,
    *,
    observed_at: str,
    lead_theme: str = "theme",
) -> dict:
    return {
        "schema_version": 1,
        "record_id": record_id,
        "worker_id": "azure-a-discovery",
        "origin": "worker_attested",
        "status": "completed",
        "observed_at": observed_at,
        "expires_at": "2026-09-21T00:00:00Z",
        "deployment": {"deployment": "gpt-test"},
        "selection": {"rule": "discovery_target_from_ledger_identities"},
        "request": {"sha256": "a" * 64},
        "target": {"question_id": record_id},
        "result": {
            "summary": f"Discovery summary for {lead_theme}.",
            "leads": [{
                "instrument_or_theme": lead_theme,
                "strategy_family": "family-a",
                "mechanism_or_thesis": f"Thesis for {lead_theme}.",
                "why_now": "Now.",
                "strongest_primary_evidence": "Evidence.",
                "strongest_counterevidence": "Counter.",
                "cheap_test": "Cheap test.",
                "novelty_vs_existing": "Novel.",
            }],
        },
    }


def deep_research_worker_record(
    record_id: str,
    *,
    observed_at: str,
    question_id: str = "question-a",
) -> dict:
    return {
        "schema_version": 1,
        "record_id": record_id,
        "worker_id": "azure-a-deep",
        "origin": "worker_attested",
        "status": "completed",
        "observed_at": observed_at,
        "expires_at": "2026-09-21T00:00:00Z",
        "deployment": {"deployment": "gpt-test"},
        "selection": {"rule": "bounded"},
        "request": {"sha256": "a" * 64},
        "target": {"question_id": question_id},
        "result": {"summary": f"Deep-research summary for {question_id}."},
    }


class AzureWorkerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="azure-worker-"))
        self.addCleanup(shutil.rmtree, self.root)
        self.feedback = self.root / "FEEDBACK.json"
        self.outbox = self.root / "outbox"

    def write_worker_record(self, record: dict) -> None:
        path = (
            self.root
            / "research_inbox"
            / record["worker_id"]
            / f"{record['record_id']}.json"
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record), encoding="utf-8")

    def write_finalized_worker_verdict(
        self,
        record_id: str,
        *,
        disposition: str = "rejected",
        revisit_condition: str | None = None,
    ) -> None:
        journal = AuditJournal(
            self.root / "audit" / "2026-09-20.jsonl"
        )
        cycle_id = f"cycle-{record_id}"
        journal.append(
            record_id=f"worker-research-disposition:{cycle_id}:{record_id}",
            record_type="worker_research_disposition",
            agent="sovereign-host",
            caused_by=(),
            payload={
                "schema_version": 1,
                "cycle_id": cycle_id,
                "worker_record_id": record_id,
                "worker_id": "azure-a-discovery",
                "disposition": disposition,
                "evidence": ["stage:research_director"],
                "rationale": "Exact archived verdict.",
                "revisit_condition": revisit_condition,
            },
        )
        journal.append(
            record_id=f"cycle-receipt:{cycle_id}",
            record_type="cycle_receipt",
            agent="sovereign-host",
            caused_by=(),
            payload=build_receipt(
                cycle_id=cycle_id,
                run_id=f"run-{cycle_id}",
                started_at="2026-09-20T12:00:00Z",
                completed_at="2026-09-20T12:01:00Z",
                mode="host_input_replay",
                snapshot_id=f"{cycle_id}:snapshot",
                stages=[{
                    "stage_id": "research_director",
                    "agent_id": "host",
                    "status": "completed",
                    "execution_order": 1,
                    "started_at": "2026-09-20T12:00:00Z",
                    "completed_at": "2026-09-20T12:01:00Z",
                    "tools_used": [],
                }],
                tools_used=[],
                status="completed",
                decision_status="wait",
                required_stages=["research_director"],
                self_improvement={
                    "status": "none",
                    "mutation_ids": [],
                    "gates": {},
                },
                host={"cognitive_execution_claim": "test"},
                host_input_schema_version=4,
            ),
        )
        journal.append(
            record_id=f"cycle-finalization:{cycle_id}",
            record_type="cycle_finalization",
            agent="sovereign-host",
            caused_by=(f"cycle-receipt:{cycle_id}",),
            payload={
                "schema_version": 1,
                "cycle_id": cycle_id,
                "input": {"canonical_sha256": "a" * 64},
                "receipt": {"record_id": f"cycle-receipt:{cycle_id}"},
            },
        )

    def installer_env(self, name, **overrides):
        root = self.root / name
        fake_bin = root / "bin"
        fake_bin.mkdir(parents=True)
        launchctl_log = root / "launchctl.log"
        launchctl = fake_bin / "launchctl"
        launchctl.write_text(
            '#!/bin/sh\nprintf "%s\\n" "$*" >> "$SOVEREIGN_TEST_LAUNCHCTL_LOG"\n',
            encoding="utf-8",
        )
        launchctl.chmod(0o755)
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("SOVEREIGN_AZURE_")
        }
        env.update({
            "HOME": str(root / "home"),
            "PATH": str(fake_bin) + os.pathsep + env.get("PATH", ""),
            "PYTHON_BIN": sys.executable,
            "SOVEREIGN_AZURE_CLI_BIN": "/usr/bin/true",
            "SOVEREIGN_EXECUTOR_REPO": str(root / "profile"),
            "SOVEREIGN_TEST_LAUNCHCTL_LOG": str(launchctl_log),
            "SOVEREIGN_AZURE_A_SUBSCRIPTION": "sub-a",
            "SOVEREIGN_AZURE_A_ENDPOINT": "https://a.example.test",
            "SOVEREIGN_AZURE_A_DEPLOYMENT": "model-a",
        })
        env.update(overrides)
        return env, root / "home" / "Library" / "LaunchAgents", launchctl_log

    def run_installer(self, env):
        return subprocess.run(
            [str(INSTALLER), str(ROOT)],
            check=False,
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
        )

    def test_b_independent_request_does_not_invent_peer_comparison(self):
        target = select_target(feedback())
        self.assertIsNotNone(target)

        request = build_request(target, role="independent_synthesis")

        self.assertIn("no peer worker output", request["instructions"].lower())
        self.assertIn(
            "agreements and disagreements",
            request["instructions"].lower(),
        )
        self.assertNotIn("peer_output", json.loads(request["input"]))
        self.assertIn(
            "empty",
            request["text"]["format"]["schema"]["properties"][
                "agreements"
            ]["description"],
        )

    def test_selection_is_stable_and_not_a_rank(self):
        selected = select_target(feedback())

        self.assertEqual(selected["question_id"], "question-a")
        self.assertEqual(selected["candidate_count"], 2)
        self.assertIn("lexicographically", selected["selection_rule"])

    def test_selection_rotates_distinct_worker_offsets(self):
        first = select_target(
            feedback(),
            target_offset=0,
            rotation_index=7,
        )
        second = select_target(
            feedback(),
            target_offset=1,
            rotation_index=7,
        )

        self.assertNotEqual(first["question_id"], second["question_id"])
        self.assertNotEqual(first["selection_index"], second["selection_index"])

    def test_previous_work_is_built_and_capped_newest_first(self):
        for index in range(10):
            self.write_worker_record(discovery_worker_record(
                f"lead-{index:02d}",
                observed_at=f"2026-09-20T{index:02d}:00:00Z",
                lead_theme=f"theme-{index:02d}",
            ))

        entries = build_previous_work(
            {},
            profile_root=self.root,
            worker_id="azure-a-discovery",
            role=DISCOVERY_ROLE,
        )

        self.assertEqual(len(entries), MAX_PREVIOUS_WORK_ROWS)
        self.assertEqual(entries[0]["worker_record_id"], "lead-09")
        self.assertEqual(entries[-1]["worker_record_id"], "lead-02")
        self.assertIn("theme-09", entries[0]["proposed"])

    def test_previous_work_joins_host_verdict_by_record_id(self):
        self.write_worker_record(discovery_worker_record(
            "lead-used",
            observed_at="2026-09-20T10:00:00Z",
        ))
        self.write_worker_record(discovery_worker_record(
            "lead-unverdicted",
            observed_at="2026-09-20T11:00:00Z",
        ))
        feedback_with_adoption = {
            "worker_research_adoption": {
                "recent": [{
                    "worker_record_id": "lead-used",
                    "disposition": "used_as_lead",
                    "rationale": "Passed the cheap test this cycle.",
                    "evidence": ["stage:research_director"],
                }],
            },
        }

        entries = build_previous_work(
            feedback_with_adoption,
            profile_root=self.root,
            worker_id="azure-a-discovery",
            role=DISCOVERY_ROLE,
        )
        by_id = {entry["worker_record_id"]: entry for entry in entries}

        self.assertEqual(
            by_id["lead-used"]["host_verdict"],
            {
                "disposition": "used_as_lead",
                "rationale": "Passed the cheap test this cycle.",
                "evidence_cited": True,
            },
        )
        self.assertEqual(
            by_id["lead-unverdicted"]["host_verdict"], "no_verdict",
        )

    def test_previous_work_uses_exact_finalized_verdict_lookup(self):
        for index in range(12):
            self.write_worker_record(discovery_worker_record(
                f"lead-{index:02d}",
                observed_at=f"2026-09-20T{index:02d}:00:00Z",
            ))
        self.write_finalized_worker_verdict(
            "lead-09",
            revisit_condition="Revisit after primary source update." * 10,
        )
        feedback_with_bounded_adoption = {
            "worker_research_adoption": {
                "recent": [{
                    "worker_record_id": "lead-00",
                    "disposition": "used_as_lead",
                    "rationale": "Wrong bounded row.",
                    "evidence": ["stage:research_director"],
                }],
            },
        }

        entries = build_previous_work(
            feedback_with_bounded_adoption,
            profile_root=self.root,
            worker_id="azure-a-discovery",
            role=DISCOVERY_ROLE,
        )
        verdict = {
            entry["worker_record_id"]: entry["host_verdict"]
            for entry in entries
        }["lead-09"]

        self.assertEqual(verdict["disposition"], "rejected")
        self.assertEqual(verdict["rationale"], "Exact archived verdict.")
        self.assertLessEqual(len(verdict["revisit_condition"]), 200)

    def test_previous_work_covers_deep_research_role(self):
        self.write_worker_record(deep_research_worker_record(
            "deep-one",
            observed_at="2026-09-20T10:00:00Z",
            question_id="question-a",
        ))

        entries = build_previous_work(
            {},
            profile_root=self.root,
            worker_id="azure-a-deep",
            role="deep_research",
        )

        self.assertEqual(len(entries), 1)
        self.assertIn("question-a", entries[0]["proposed"])

    def test_private_book_text_is_detected_but_public_research_is_not(self):
        private = {
            "What premium is available against the existing 2,350-share "
            "position?": {"position_size", "holding"},
            "Does the chain quote the held XYZ strikes and expiries?": {
                "holding",
            },
            "Should we roll the short 45 puts before earnings?": {
                "strike_held",
            },
            "Can 12 contracts be closed at mid?": {"position_size"},
            "Does net liquidation cover the margin requirement?": {"account"},
            "The answer changes the risk of adding to existing exposure.": {
                "holding",
            },
        }
        for text, reasons in private.items():
            self.assertEqual(set(private_text_reasons(text)), reasons, text)
        for text in (
            "Did the company repurchase 10 million shares in Q3?",
            "How many shares are held by insiders after the offering?",
            "Does guidance take into account tariffs and the market "
            "position in China?",
            "What is the implied value at the current share price?",
            "Will dilution to existing shareholders exceed 2%?",
        ):
            self.assertEqual(private_text_reasons(text), [], text)

    def test_select_target_skips_private_book_questions(self):
        value = feedback()
        question = value["opportunity_ledger"]["items"][0][
            "research_state"]["missing_information"][0]
        question["question"] = "What premium is available on the held XYZ shares?"

        target = select_target(value)

        self.assertEqual(target["candidate_count"], 1)
        self.assertEqual(target["question_id"], "question-a")

    def test_private_book_text_never_leaves_the_worker(self):
        with self.assertRaisesRegex(ValueError, "private_account_data"):
            build_request({
                "question": "Which expiry fits?",
                "why_it_matters": "It sizes the 9,999-share position.",
            })
        private = deep_research_worker_record(
            "deep-private", observed_at="2026-09-20T10:00:00Z",
        )
        private["result"]["summary"] = "Premium on the held XYZ shares is thin."
        self.write_worker_record(private)
        self.write_worker_record(deep_research_worker_record(
            "deep-public", observed_at="2026-09-20T11:00:00Z",
        ))

        entries = build_previous_work(
            {},
            profile_root=self.root,
            worker_id="azure-a-deep",
            role="deep_research",
        )

        self.assertEqual(
            [entry["worker_record_id"] for entry in entries], ["deep-public"],
        )
        with self.assertRaisesRegex(ValueError, "private_account_data"):
            build_request(
                {"question": "Q?", "previous_work": [
                    {"proposed": "held XYZ shares"},
                ]},
                role="deep_research",
            )

    def test_previous_work_is_empty_for_non_memory_roles(self):
        self.write_worker_record(discovery_worker_record(
            "lead-one",
            observed_at="2026-09-20T10:00:00Z",
        ))

        entries = build_previous_work(
            {},
            profile_root=self.root,
            worker_id="azure-a-discovery",
            role="primary_frame",
        )

        self.assertEqual(entries, [])

    def test_previous_work_never_carries_a_forbidden_key(self):
        self.write_worker_record(discovery_worker_record(
            "lead-one",
            observed_at="2026-09-20T10:00:00Z",
        ))
        feedback_with_adoption = {
            "worker_research_adoption": {
                "recent": [{
                    "worker_record_id": "lead-one",
                    "disposition": "rejected",
                    "rationale": "Tested and killed.",
                    "evidence": ["stage:research_director"],
                }],
            },
        }

        entries = build_previous_work(
            feedback_with_adoption,
            profile_root=self.root,
            worker_id="azure-a-discovery",
            role=DISCOVERY_ROLE,
        )
        target = {
            "question_id": "q",
            "question": "Question?",
            "why_it_matters": "Matters.",
            "existing_identities": [],
            "previous_work": entries,
        }

        request = build_request(target, role=DISCOVERY_ROLE)
        encoded = json.dumps(request).casefold()

        self.assertEqual(
            json.loads(request["input"])["previous_work"][0][
                "worker_record_id"
            ],
            entries[0]["worker_record_id"],
        )
        for forbidden in (
            "\"account\"",
            "\"account_id\"",
            "\"cash\"",
            "\"net_liquidation_value\"",
            "\"positions\"",
            "\"quantity\"",
        ):
            self.assertNotIn(forbidden, encoded)

    def test_reasoning_effort_propagates_and_defaults_to_low(self):
        target = select_target(feedback())

        default_request = build_request(target)
        high_request = build_request(target, reasoning_effort="high")

        self.assertEqual(
            default_request["reasoning"], {"effort": DEFAULT_REASONING_EFFORT},
        )
        self.assertEqual(default_request["reasoning"], {"effort": "low"})
        self.assertEqual(high_request["reasoning"], {"effort": "high"})
        with self.assertRaises(ValueError):
            build_request(target, reasoning_effort="urgent")

    def test_run_azure_worker_rejects_lead_priority_typo_before_python(self):
        fake_python = self.root / "python-should-not-run"
        fake_python.write_text(
            "#!/bin/sh\nexit 99\n",
            encoding="utf-8",
        )
        fake_python.chmod(0o755)
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("SOVEREIGN_AZURE_")
        }
        env.update({
            "PYTHON_BIN": str(fake_python),
            "SOVEREIGN_AZURE_LEAD_PRIORITY": "primray",
        })

        result = subprocess.run(
            [str(RUNNER), str(ROOT), "azure-a"],
            check=False,
            capture_output=True,
            text=True,
            env=env,
            timeout=10,
        )

        self.assertEqual(result.returncode, 64)
        self.assertIn("SOVEREIGN_AZURE_LEAD_PRIORITY", result.stderr)

    def test_fixed_question_rotation_is_retired_without_a_model_call(self):
        """Retrospective 2026-10-28: azure-a and azure-a-deep no longer spend
        on the fixed rotation; discovery and an explicit opt-in still run."""
        outbox = self.root / "rotation-outbox"

        def main_with(role, *extra, env=None):
            argv = [
                "--feedback", str(self.feedback), "--outbox-dir", str(outbox),
                "--worker-id", f"worker-{role}", "--endpoint", "https://e",
                "--deployment", "d", "--subscription", "s", "--role", role,
                *extra,
            ]
            environ = {
                key: value for key, value in os.environ.items()
                if key != "SOVEREIGN_AZURE_FIXED_ROTATION"
            }
            environ.update(env or {})
            with patch.dict(os.environ, environ, clear=True), \
                    patch("ops.azure_worker.run_worker",
                          return_value=outbox / "record.json") as worker, \
                    patch("builtins.print") as printed:
                self.assertEqual(azure_worker_main(argv), 0)
            return worker, printed

        for role in ("primary_frame", "deep_research"):
            worker, printed = main_with(role)
            worker.assert_not_called()
            self.assertEqual(
                json.loads(printed.call_args.args[0])["reason"],
                "fixed_rotation_retired",
            )
        self.assertFalse(outbox.exists())
        for role, extra, env in (
            (DISCOVERY_ROLE, (), None),
            ("deep_research", ("--fixed-rotation",), None),
            ("primary_frame", (), {"SOVEREIGN_AZURE_FIXED_ROTATION": "enabled"}),
        ):
            worker, _printed = main_with(role, *extra, env=env)
            worker.assert_called_once()
            self.assertEqual(worker.call_args.kwargs["role"], role)

    def test_run_worker_sends_previous_work_and_reasoning_effort(self):
        self.write_worker_record(discovery_worker_record(
            "lead-one",
            observed_at="2026-09-20T10:00:00Z",
        ))
        self.feedback.write_text(
            json.dumps({
                "opportunity_ledger": {"not_shown": 0, "items": []},
            }),
            encoding="utf-8",
        )
        captured = {}

        def caller(**kwargs):
            captured["request_body"] = kwargs["request_body"]
            return (
                {
                    "summary": "Discovery summary.",
                    "uncertainties": [],
                    "suggested_next_question": "What next?",
                    "leads": [{
                        "instrument_or_theme": "new-theme",
                        "strategy_family": "family-b",
                        "mechanism_or_thesis": "Thesis.",
                        "why_now": "Now.",
                        "strongest_primary_evidence": "Evidence.",
                        "strongest_counterevidence": "Counter.",
                        "cheap_test": "Cheap test.",
                        "novelty_vs_existing": "Novel.",
                    }],
                },
                {"id": "response-1", "model": "gpt-test", "usage": {}},
            )

        run_worker(
            feedback_path=self.feedback,
            outbox_dir=self.root / "research_inbox" / "azure-a-discovery",
            worker_id="azure-a-discovery",
            endpoint="https://example.openai.azure.com",
            deployment="gpt-test",
            subscription_id="sub-test",
            role=DISCOVERY_ROLE,
            reasoning_effort="high",
            profile_root=self.root,
            now=datetime(2026, 9, 20, 11, tzinfo=timezone.utc),
            caller=caller,
        )

        self.assertEqual(
            captured["request_body"]["reasoning"], {"effort": "high"},
        )
        sent_input = json.loads(captured["request_body"]["input"])
        self.assertEqual(len(sent_input["previous_work"]), 1)
        self.assertEqual(
            sent_input["previous_work"][0]["worker_record_id"],
            "lead-one",
        )

    def test_incomplete_bounded_projection_produces_no_target(self):
        self.assertIsNone(select_target(feedback(not_shown=1)))

    def test_truncated_ledger_is_visible_failure_not_healthy_no_work(self):
        self.feedback.write_text(
            json.dumps(feedback(not_shown=1)), encoding="utf-8"
        )

        def caller(**_kwargs):
            self.fail("Truncated ledger must not call the cloud model.")

        path = run_worker(
            feedback_path=self.feedback,
            outbox_dir=self.root / "research_inbox" / "azure-a",
            worker_id="azure-a",
            endpoint="https://example.openai.azure.com",
            deployment="gpt-test",
            subscription_id="sub-a",
            now=datetime(2026, 9, 21, 10, tzinfo=timezone.utc),
            caller=caller,
        )

        record = load_inbox_record(path)
        self.assertEqual(record["status"], "configuration_error")
        self.assertEqual(record["error"]["code"], "configuration_error")
        self.assertEqual(
            record["error"]["detail_code"], "opportunity_ledger_truncated"
        )
        summary = research_inbox_summary(
            self.root, now=datetime(2026, 9, 21, 11, tzinfo=timezone.utc)
        )
        self.assertEqual(summary["worker_alerts"][0]["condition"],
                         "configuration_error")
        self.assertEqual(summary["worker_alerts"][0]["error_code"],
                         "opportunity_ledger_truncated")

    def ledger_past_feedback_cap(self) -> dict:
        """A synthetic ledger one opportunity past the FEEDBACK item cap,
        as on 2026-10-28 when a thirteenth opportunity pushed the oldest
        one out of the bounded items."""
        journal = AuditJournal(self.root / "ledger" / "journal.jsonl")
        for number in range(MAX_FEEDBACK_ITEMS + 1):
            identity = {
                "instrument": f"syn{number:02}",
                "instrument_type": "equity",
                "strategy_family": "event_driven",
                "direction": "long",
                "thesis_key": f"synthetic-thesis-{number:02}",
            }
            journal.append(
                record_id=f"opportunity-event:syn{number:02}",
                record_type="opportunity_event",
                agent="sovereign-host",
                payload={
                    "event_id": f"syn{number:02}",
                    "cycle_id": f"cycle-syn{number:02}",
                    "opportunity_id": f"opportunity-syn{number:02}",
                    "identity_fingerprint": identity_fingerprint(identity),
                    "identity": identity,
                    "observed_at": f"2026-10-28T{number:02}:00:00Z",
                    "to_state": "new",
                    "rationale": "Synthetic lead.",
                    "evidence": [],
                },
            )
        return opportunity_ledger_summary(journal.read())

    def test_discovery_keeps_every_identity_past_the_feedback_cap(self):
        ledger = self.ledger_past_feedback_cap()
        self.assertEqual(ledger["not_shown"], 1)
        self.assertNotIn(
            "syn00",
            [item["identity"]["instrument"] for item in ledger["items"]],
        )
        self.feedback.write_text(
            json.dumps({"opportunity_ledger": ledger}), encoding="utf-8"
        )
        captured = {}

        def caller(**kwargs):
            captured["request_body"] = kwargs["request_body"]
            return (
                {
                    "summary": "Discovery summary.",
                    "uncertainties": [],
                    "suggested_next_question": "What next?",
                    "leads": [{
                        "instrument_or_theme": "SYNQ",
                        "strategy_family": "garp",
                        "mechanism_or_thesis": "Thesis.",
                        "why_now": "Now.",
                        "strongest_primary_evidence": "Evidence.",
                        "strongest_counterevidence": "Counter.",
                        "cheap_test": "Cheap test.",
                        "novelty_vs_existing": "Novel.",
                    }],
                    "falsification_conditions": [{
                        "claim": "Thesis.",
                        "condition": "Counter is verified.",
                        "evidence_needed": "Cheap test.",
                    }],
                },
                {"id": "response-1", "model": "gpt-test", "usage": {}},
            )

        path = run_worker(
            feedback_path=self.feedback,
            outbox_dir=self.root / "research_inbox" / "azure-a-discovery",
            worker_id="azure-a-discovery",
            endpoint="https://example.openai.azure.com",
            deployment="gpt-test",
            subscription_id="sub-test",
            role=DISCOVERY_ROLE,
            profile_root=self.root,
            now=datetime(2026, 10, 28, 23, 45, tzinfo=timezone.utc),
            caller=caller,
        )

        record = load_inbox_record(path)
        self.assertEqual(record["status"], "completed")
        candidates, _runs = extract_scan_candidates([record])
        self.assertEqual(
            [(row["symbol"], row["source"]) for row in candidates.values()],
            [("SYNQ", "discovery_lead")],
        )
        sent = json.loads(captured["request_body"]["input"])
        self.assertEqual(
            [row["instrument"] for row in sent["existing_identities"]],
            [f"syn{number:02}" for number in range(MAX_FEEDBACK_ITEMS + 1)],
        )

    def test_incomplete_identity_set_still_fails_visibly(self):
        complete = self.ledger_past_feedback_cap()
        old_shape = {
            key: value for key, value in complete.items()
            if key != "identity_index"
        }
        for case, role, ledger in (
            ("no_identity_index", DISCOVERY_ROLE, old_shape),
            ("index_short_of_total", DISCOVERY_ROLE,
             {**complete, "total": complete["total"] + 1}),
            ("items_role", "primary_frame", complete),
        ):
            with self.subTest(case):
                self.feedback.write_text(
                    json.dumps({"opportunity_ledger": ledger}),
                    encoding="utf-8",
                )

                def caller(**_kwargs):
                    self.fail("An incomplete ledger must not call the model.")

                record = load_inbox_record(run_worker(
                    feedback_path=self.feedback,
                    outbox_dir=self.outbox / case,
                    worker_id="azure-a-discovery",
                    endpoint="https://example.openai.azure.com",
                    deployment="gpt-test",
                    subscription_id="sub-test",
                    role=role,
                    profile_root=self.root,
                    now=datetime(2026, 10, 28, 23, 45, tzinfo=timezone.utc),
                    caller=caller,
                ))
                self.assertEqual(
                    record["error"]["detail_code"],
                    "opportunity_ledger_truncated",
                )
    def test_exception_fields_in_feedback_never_reach_the_worker(self):
        """docs/PRIVACY_BOUNDARY.md: attestation percentages, order counts
        and instruction terms are for the host and the executor only."""
        data = feedback()
        item = data["opportunity_ledger"]["items"][0]
        item["snapshot"] = {"cash_pct": 7.5, "positions": [
            {"symbol": "QRS", "weight_pct": 12.5}]}
        item["instruction"] = {"quantity": 1, "limit_price": 2.15}
        item["research_state"]["missing_information"][0]["cash_pct"] = 7.5
        request = build_request(select_target(data))
        self.assertEqual(
            worker_packet_violations(json.loads(request["input"])), [])
        target = select_target(feedback())
        for leak in ({"weight_pct": 12.5}, {"cash_pct": 7.5},
                     {"previous_work": [{"limit_price": 2.15}]}):
            with self.subTest(leak), self.assertRaisesRegex(
                    ValueError, "private_account_data"):
                build_request({**target, **leak})

    def test_request_contains_no_account_state(self):
        request = build_request(select_target(feedback()))
        encoded = json.dumps(request).casefold()

        for forbidden in (
            "net_liquidation_value",
            "\"cash\"",
            "\"positions\"",
            "\"quantity\"",
        ):
            self.assertNotIn(forbidden, encoded)
        self.assertEqual(
            request["max_output_tokens"],
            DEFAULT_MAX_OUTPUT_TOKENS,
        )
        self.assertEqual(request["reasoning"], {"effort": "low"})
        self.assertEqual(
            request["text"]["format"]["type"],
            "json_schema",
        )
        self.assertTrue(request["text"]["format"]["strict"])

    def test_completed_record_is_worker_attested(self):
        self.feedback.write_text(json.dumps(feedback()), encoding="utf-8")

        def caller(**_kwargs):
            return (
                {
                    "summary": "A bounded research frame.",
                    "hypotheses": [],
                    "evidence_needed": ["Fresh filings"],
                    "counterevidence": [],
                    "uncertainties": [],
                    "suggested_next_question": "What do filings show?",
                    "falsification_conditions": [{
                        "claim": "The frame is decision-relevant.",
                        "condition": "Primary evidence does not affect it.",
                        "evidence_needed": "Fresh filing evidence.",
                    }],
                },
                {
                    "id": "response-1",
                    "model": "gpt-test",
                    "usage": {"input_tokens": 10, "output_tokens": 20},
                },
            )

        path = run_worker(
            feedback_path=self.feedback,
            outbox_dir=self.outbox,
            worker_id="azure-a",
            endpoint="https://example.openai.azure.com",
            deployment="gpt-test",
            subscription_id="sub-test",
            now=datetime(2026, 9, 19, 22, tzinfo=timezone.utc),
            caller=caller,
        )
        value = load_inbox_record(path)

        self.assertEqual(value["status"], "completed")
        self.assertEqual(value["origin"], "worker_attested")
        self.assertEqual(value["target"]["question_id"], "question-a")
        self.assertTrue(value["quality"]["result_schema_complete"])
        self.assertEqual(value["quality"]["attempt_count"], 1)
        self.assertEqual(value["quality"]["completed_attempt_count"], 1)
        self.assertFalse(value["quality"]["truncated"])
        self.assertEqual(value["telemetry"]["usage"], {
            "input_tokens": 10,
            "output_tokens": 20,
            "total_tokens": None,
            "cached_input_tokens": None,
            "cache_write_input_tokens": None,
            "reasoning_output_tokens": None,
        })
        self.assertIsNone(
            value["telemetry"]["rate_limits"]["requests"]["remaining"]
        )

    def test_safe_metadata_is_allowlisted_and_normalized(self):
        secret = "Bearer secret-value"
        telemetry = safe_worker_telemetry(
            response_headers={
                "X-RateLimit-Limit-Requests": "10",
                "x-ratelimit-remaining-requests": "7",
                "x-ratelimit-reset-requests": "1m30.5s",
                "x-ratelimit-limit-tokens": "20000",
                "x-ratelimit-remaining-tokens": "12000",
                "x-ratelimit-reset-tokens": "500ms",
                "retry-after": "2",
                "Authorization": secret,
                "api-key": "secret-api-key",
                "x-ms-client-request-id": "tenant-sensitive",
            },
            response_usage={
                "input_tokens": "11",
                "output_tokens": 22,
                "total_tokens": 33.0,
                "input_tokens_details": {
                    "cached_tokens": 4,
                    "cache_write_tokens": 2,
                },
                "output_tokens_details": {
                    "reasoning_tokens": 6,
                },
                "prompt": "secret prompt",
                "api_key": "secret-api-key",
            },
        )

        self.assertEqual(telemetry["usage"], {
            "input_tokens": 11,
            "output_tokens": 22,
            "total_tokens": 33,
            "cached_input_tokens": 4,
            "cache_write_input_tokens": 2,
            "reasoning_output_tokens": 6,
        })
        self.assertEqual(telemetry["rate_limits"]["requests"], {
            "limit": 10,
            "remaining": 7,
            "reset_after_seconds": 90.5,
        })
        self.assertEqual(telemetry["rate_limits"]["tokens"], {
            "limit": 20000,
            "remaining": 12000,
            "reset_after_seconds": 0.5,
        })
        self.assertEqual(telemetry["retry_after_seconds"], 2.0)
        encoded = json.dumps(telemetry)
        self.assertNotIn(secret, encoded)
        self.assertNotIn("secret-api-key", encoded)
        self.assertNotIn("tenant-sensitive", encoded)
        self.assertNotIn("secret prompt", encoded)

    def test_azure_call_captures_only_safe_response_metadata(self):
        secret = "response-secret"
        result = {
            "summary": "Complete result.",
            "hypotheses": [],
            "evidence_needed": [],
            "counterevidence": [],
            "uncertainties": [],
            "suggested_next_question": "Next?",
            "falsification_conditions": [{
                "claim": "The result is decision-relevant.",
                "condition": "Primary evidence does not affect it.",
                "evidence_needed": "Fresh primary evidence.",
            }],
        }

        class Response:
            headers = {
                "x-ratelimit-remaining-requests": "6",
                "x-ratelimit-reset-requests": "45s",
                "Authorization": secret,
            }

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return json.dumps({
                    "id": "response-1",
                    "status": "completed",
                    "model": "gpt-test",
                    "usage": {
                        "input_tokens": 12,
                        "output_tokens": 8,
                        "total_tokens": 20,
                        "secret": secret,
                    },
                    "output": [{
                        "content": [{
                            "text": json.dumps(result),
                        }],
                    }],
                    "secret": secret,
                }).encode()

        with (
            patch(
                "ops.azure_worker._access_token",
                return_value="access-token",
            ),
            patch(
                "ops.azure_worker.urlopen",
                return_value=Response(),
            ),
        ):
            parsed, _raw, telemetry = call_azure(
                endpoint="https://example.openai.azure.com",
                deployment="gpt-test",
                subscription_id="sub-test",
                token_scope="scope",
                request_body=build_request(select_target(feedback())),
            )

        self.assertEqual(parsed, result)
        self.assertEqual(
            telemetry["rate_limits"]["requests"]["remaining"],
            6,
        )
        self.assertEqual(
            telemetry["rate_limits"]["requests"][
                "reset_after_seconds"
            ],
            45.0,
        )
        self.assertEqual(telemetry["usage"]["total_tokens"], 20)
        self.assertNotIn(secret, json.dumps(telemetry))

    def test_missing_and_malformed_metadata_remain_unknown(self):
        telemetry = safe_worker_telemetry(
            response_headers={
                "x-ratelimit-remaining-requests": "-1",
                "x-ratelimit-reset-requests": "tomorrow",
                "x-ratelimit-remaining-tokens": "NaN",
                "retry-after": "soon",
            },
            response_usage={
                "input_tokens": -1,
                "output_tokens": "many",
            },
        )

        self.assertEqual(telemetry, {
            "usage": {
                "input_tokens": None,
                "output_tokens": None,
                "total_tokens": None,
                "cached_input_tokens": None,
                "cache_write_input_tokens": None,
                "reasoning_output_tokens": None,
            },
            "rate_limits": {
                "requests": {
                    "limit": None,
                    "remaining": None,
                    "reset_after_seconds": None,
                },
                "tokens": {
                    "limit": None,
                    "remaining": None,
                    "reset_after_seconds": None,
                },
            },
            "retry_after_seconds": None,
        })

    def test_record_drops_unallowlisted_response_metadata(self):
        self.feedback.write_text(json.dumps(feedback()), encoding="utf-8")
        secret = "do-not-store-this-secret"

        def caller(**_kwargs):
            return {
                "summary": "Complete result.",
                "hypotheses": [],
                "evidence_needed": [],
                "counterevidence": [],
                "uncertainties": [],
                "suggested_next_question": "Next?",
                "falsification_conditions": [{
                    "claim": "The result is decision-relevant.",
                    "condition": "Primary evidence does not affect it.",
                    "evidence_needed": "Fresh primary evidence.",
                }],
            }, {
                "id": "response-1",
                "status": "completed",
                "model": "gpt-test",
                "usage": {
                    "input_tokens": 8,
                    "secret": secret,
                },
                "prompt": secret,
                "authorization": secret,
            }, {
                "usage": {
                    "input_tokens": 8,
                    "secret": secret,
                },
                "headers": {
                    "authorization": secret,
                },
            }

        path = run_worker(
            feedback_path=self.feedback,
            outbox_dir=self.outbox,
            worker_id="azure-b",
            endpoint="https://example.openai.azure.com",
            deployment="gpt-test",
            subscription_id="sub-test",
            now=datetime(2026, 9, 19, 22, tzinfo=timezone.utc),
            caller=caller,
        )

        encoded = path.read_text(encoding="utf-8")
        value = load_inbox_record(path)
        self.assertNotIn(secret, encoded)
        self.assertNotIn("authorization", encoded.casefold())
        self.assertNotIn("\"headers\"", encoded.casefold())
        self.assertEqual(
            value["telemetry"]["usage"]["input_tokens"],
            8,
        )

    def test_incomplete_response_retries_with_larger_ceiling(self):
        self.feedback.write_text(json.dumps(feedback()), encoding="utf-8")
        calls = []

        def caller(**kwargs):
            calls.append(kwargs["request_body"]["max_output_tokens"])
            if len(calls) == 1:
                return None, {
                    "id": "response-1",
                    "status": "incomplete",
                    "incomplete_details": {"reason": "max_output_tokens"},
                }
            return {
                "summary": "Complete result.",
                "hypotheses": ["A"],
                "evidence_needed": ["B"],
                "counterevidence": ["C"],
                "uncertainties": ["D"],
                "suggested_next_question": "E?",
                "falsification_conditions": [{
                    "claim": "A",
                    "condition": "C is verified.",
                    "evidence_needed": "B",
                }],
            }, {
                "id": "response-2",
                "status": "completed",
                "model": "gpt-test",
                "usage": {"output_tokens": 2000},
            }

        path = run_worker(
            feedback_path=self.feedback,
            outbox_dir=self.outbox,
            worker_id="azure-a",
            endpoint="https://example.openai.azure.com",
            deployment="gpt-test",
            subscription_id="sub-test",
            max_output_tokens=4000,
            now=datetime(2026, 9, 19, 22, tzinfo=timezone.utc),
            caller=caller,
        )
        value = load_inbox_record(path)

        self.assertEqual(calls, [4000, 8000])
        self.assertEqual(value["status"], "completed")
        self.assertEqual(value["quality"]["attempt_count"], 2)
        self.assertTrue(value["quality"]["retried"])
        self.assertTrue(value["quality"]["truncated"])
        self.assertEqual(value["request"]["max_output_tokens"], 8000)
        self.assertEqual(
            value["request"]["sha256"],
            value["request"]["attempts"][-1]["request_sha256"],
        )

    def test_malformed_output_is_not_recorded_as_completed(self):
        self.feedback.write_text(json.dumps(feedback()), encoding="utf-8")

        def caller(**_kwargs):
            return None, {
                "id": "response-1",
                "status": "completed",
                "model": "gpt-test",
            }

        path = run_worker(
            feedback_path=self.feedback,
            outbox_dir=self.outbox,
            worker_id="azure-a",
            endpoint="https://example.openai.azure.com",
            deployment="gpt-test",
            subscription_id="sub-test",
            now=datetime(2026, 9, 19, 22, tzinfo=timezone.utc),
            caller=caller,
        )
        value = load_inbox_record(path)

        self.assertEqual(value["status"], "model_error")
        self.assertEqual(
            value["error"]["detail_code"],
            "invalid_structured_output",
        )

    def test_os_errors_are_classified_without_leaking_local_paths(self):
        from ops.azure_worker import _safe_error_detail_code

        cases = (
            (FileNotFoundError(
                errno.ENOENT, "missing", "/Users/private/.azure/az"
            ), "io_not_found"),
            (PermissionError(
                errno.EACCES, "denied", "/Users/private/.azure/config"
            ), "io_permission_denied"),
            (NotADirectoryError(
                errno.ENOTDIR, "not a directory", "/Users/private/.azure"
            ), "io_not_directory"),
            (IsADirectoryError(
                errno.EISDIR, "is a directory", "/Users/private/.azure"
            ), "io_is_directory"),
            (OSError(errno.ENOSPC, "no space", "/private/cache"), "io_no_space"),
            (OSError(errno.EMFILE, "too many open files", "/private/cache"),
             "io_fd_exhausted"),
            (OSError(errno.ENFILE, "system fd table full", "/private/cache"),
             "io_fd_exhausted"),
            (TimeoutError(
                getattr(errno, "ETIMEDOUT", 110), "timed out", "/private/cache"
            ), "io_timed_out"),
            (TimeoutError("The read operation timed out"), "io_timed_out"),
            (BrokenPipeError(errno.EPIPE, "broken pipe", "/private/pipe"),
             "io_broken_pipe"),
            (OSError(errno.EIO, "generic I/O failure", "/private/cache"),
             "io_error"),
        )
        for error, expected in cases:
            with self.subTest(expected=expected):
                actual = _safe_error_detail_code(error)
                self.assertEqual(actual, expected)
                self.assertNotIn("/Users/private", actual)
                self.assertNotIn("/private", actual)

    def test_os_failure_records_sanitized_attempt_outcome(self):
        self.feedback.write_text(json.dumps(feedback()), encoding="utf-8")

        def caller(**_kwargs):
            raise FileNotFoundError(
                errno.ENOENT, "missing", "/Users/private/.azure/az"
            )

        path = run_worker(
            feedback_path=self.feedback,
            outbox_dir=self.outbox,
            worker_id="azure-a-deep",
            endpoint="https://example.openai.azure.com",
            deployment="gpt-test",
            subscription_id="sub-test",
            auth_mode="azure_cli_key",
            now=datetime(2026, 9, 19, 22, tzinfo=timezone.utc),
            caller=caller,
        )
        raw = path.read_text(encoding="utf-8")
        value = load_inbox_record(path)

        self.assertEqual(value["status"], "configuration_error")
        self.assertEqual(value["error"]["detail_code"], "io_not_found")
        self.assertEqual(
            value["request"]["attempts"][0]["outcome"],
            "io_not_found",
        )
        self.assertNotIn("/Users/private", raw)
        self.assertNotIn(".azure/az", raw)

    def test_model_read_timeout_is_a_model_timeout_not_configuration(self):
        # A socket read timeout (errno None) while the model was still
        # reasoning used to surface as configuration_error/io_error.
        self.feedback.write_text(json.dumps(feedback()), encoding="utf-8")
        timeouts = []

        def slow_urlopen(_request, *, timeout):
            timeouts.append(timeout)
            raise TimeoutError("The read operation timed out")

        with (
            patch("ops.azure_worker._api_key", return_value="key-test"),
            patch("ops.azure_worker.urlopen", side_effect=slow_urlopen),
        ):
            path = run_worker(
                feedback_path=self.feedback,
                outbox_dir=self.outbox,
                worker_id="azure-a-discovery",
                endpoint="https://example.openai.azure.com",
                deployment="gpt-test",
                subscription_id="sub-test",
                auth_mode="azure_cli_key",
                role=DISCOVERY_ROLE,
                reasoning_effort="high",
                now=datetime(2026, 10, 27, 20, 45, tzinfo=timezone.utc),
            )
        value = load_inbox_record(path)

        self.assertEqual(value["status"], "model_error")
        self.assertEqual(value["error"]["detail_code"], "io_timed_out")
        self.assertEqual(
            value["request"]["attempts"][0]["outcome"], "model_error"
        )
        # High-effort reasoning calls take about 90 s; the ceiling must
        # leave room for them instead of discarding the answer.
        self.assertEqual(len(timeouts), 1)
        self.assertGreater(timeouts[0], 90)

    def test_auth_failure_writes_marker_and_does_not_raise(self):
        self.feedback.write_text(json.dumps(feedback()), encoding="utf-8")

        def caller(**_kwargs):
            raise PermissionError("azure_token_failed:test")

        path = run_worker(
            feedback_path=self.feedback,
            outbox_dir=self.outbox,
            worker_id="azure-a",
            endpoint="https://example.openai.azure.com",
            deployment="gpt-test",
            subscription_id="sub-test",
            now=datetime(2026, 9, 19, 22, tzinfo=timezone.utc),
            caller=caller,
        )
        value = load_inbox_record(path)

        self.assertEqual(value["status"], "auth_error")
        self.assertEqual(value["origin"], "worker_attested")
        self.assertEqual(value["quality"]["attempt_count"], 1)
        self.assertNotIn("test", json.dumps(value["error"]))

    def test_worker_has_no_broker_runtime_dependency(self):
        text = (ROOT / "ops" / "azure_worker.py").read_text().casefold()

        self.assertNotIn("interactive brokers", text)
        self.assertNotIn("ibkr", text)
        self.assertNotIn("order_instruction", text)

    def test_plist_supports_independent_worker_configs(self):
        text = PLIST.read_text(encoding="utf-8")

        for placeholder in (
            "REPLACE_WITH_WORKER_ID",
            "REPLACE_WITH_AZURE_CLI",
            "REPLACE_WITH_SUBSCRIPTION",
            "REPLACE_WITH_ENDPOINT",
            "REPLACE_WITH_DEPLOYMENT",
            "REPLACE_WITH_MINUTE",
            "REPLACE_WITH_AUTH_MODE",
            "REPLACE_WITH_RESOURCE_GROUP",
            "REPLACE_WITH_ACCOUNT_NAME",
            "REPLACE_WITH_KEY_VAULT_NAME",
            "REPLACE_WITH_KEY_SECRET_NAME",
            "REPLACE_WITH_KEY_VAULT_SUBSCRIPTION",
            "REPLACE_WITH_LEAD_PRIORITY",
        ):
            self.assertIn(placeholder, text)
        installer = INSTALLER.read_text(encoding="utf-8")
        self.assertIn("SOVEREIGN_AZURE_A_MINUTE:-20", installer)
        self.assertIn(
            "SOVEREIGN_AZURE_A_GPT5_MINI_DEPLOYMENT",
            installer,
        )
        self.assertIn(
            "SOVEREIGN_AZURE_A_O4_MINI_DEPLOYMENT",
            installer,
        )
        self.assertIn("SOVEREIGN_AZURE_B_MINUTE:-40", installer)
        self.assertIn('"azure-a"', installer)
        self.assertIn('"azure-b"', installer)
        self.assertIn("publish_research_inbox.py", RUNNER.read_text())

    def test_static_discovery_plist_marks_primary(self):
        text = DISCOVERY_PLIST.read_text(encoding="utf-8")

        self.assertIn(
            "<key>SOVEREIGN_AZURE_LEAD_PRIORITY</key>\n"
            "    <string>primary</string>",
            text,
        )

    def test_optional_a_models_render_as_independent_workers(self):
        env, launch_agents, _launchctl_log = self.installer_env(
            "optional-a-models",
            SOVEREIGN_AZURE_A_AUTH_MODE="azure_cli_key",
            SOVEREIGN_AZURE_A_GPT5_MINI_DEPLOYMENT="gpt-5-mini",
            SOVEREIGN_AZURE_A_O4_MINI_DEPLOYMENT="o4-mini",
            SOVEREIGN_AZURE_A_DEEP_DEPLOYMENT="gpt-6-astra",
        )

        result = self.run_installer(env)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        gpt5 = (
            launch_agents
            / "com.sovereign.azureworker.azure.a.gpt5.mini.plist"
        ).read_text(encoding="utf-8")
        o4 = (
            launch_agents
            / "com.sovereign.azureworker.azure.a.o4.mini.plist"
        ).read_text(encoding="utf-8")
        deep = (
            launch_agents
            / "com.sovereign.azureworker.azure.a.deep.plist"
        ).read_text(encoding="utf-8")
        self.assertIn("<string>gpt-5-mini</string>", gpt5)
        self.assertIn("<string>evidence_map</string>", gpt5)
        self.assertIn("<string>1</string>", gpt5)
        self.assertIn("<string>o4-mini</string>", o4)
        self.assertIn("<string>adversarial_challenge</string>", o4)
        self.assertIn("<string>2</string>", o4)
        self.assertIn("<string>gpt-6-astra</string>", deep)
        self.assertIn("<string>deep_research</string>", deep)
        self.assertIn("<string>4</string>", deep)
        self.assertIn(
            "<key>SOVEREIGN_AZURE_LEAD_PRIORITY</key>\n"
            "    <string>primary</string>",
            deep,
        )

    def test_subs_a_installs_cleanly_without_subs_b(self):
        env, launch_agents, launchctl_log = self.installer_env(
            "no-subs-b",
            SOVEREIGN_AZURE_A_AUTH_MODE="azure_cli_key",
            SOVEREIGN_AZURE_A_GPT5_MINI_DEPLOYMENT="gpt-5-mini",
            SOVEREIGN_AZURE_A_O4_MINI_DEPLOYMENT="o4-mini",
            SOVEREIGN_AZURE_A_DEEP_DEPLOYMENT="gpt-6-astra",
        )

        result = self.run_installer(env)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for suffix in ("", ".gpt5.mini", ".o4.mini", ".deep"):
            path = (
                launch_agents
                / f"com.sovereign.azureworker.azure.a{suffix}.plist"
            )
            self.assertTrue(
                path.is_file(),
                f"expected subs A worker {path.name} to install",
            )
        self.assertFalse(
            (launch_agents / "com.sovereign.azureworker.azure.b.plist")
            .exists(),
            "subs B worker must not install when SOVEREIGN_AZURE_B_"
            "SUBSCRIPTION is absent",
        )
        log = launchctl_log.read_text(encoding="utf-8")
        self.assertNotIn("azure.b", log)

    def test_missing_auth_mode_fails_before_launchd_install(self):
        env, launch_agents, launchctl_log = self.installer_env("missing-a")

        result = self.run_installer(env)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SOVEREIGN_AZURE_A_AUTH_MODE", result.stderr)
        self.assertFalse(launch_agents.exists())
        self.assertFalse(launchctl_log.exists())

    def test_configured_b_requires_auth_mode_before_any_install(self):
        env, launch_agents, launchctl_log = self.installer_env(
            "missing-b",
            SOVEREIGN_AZURE_A_AUTH_MODE="entra",
            SOVEREIGN_AZURE_B_SUBSCRIPTION="sub-b",
            SOVEREIGN_AZURE_B_ENDPOINT="https://b.example.test",
            SOVEREIGN_AZURE_B_DEPLOYMENT="model-b",
        )

        result = self.run_installer(env)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SOVEREIGN_AZURE_B_AUTH_MODE", result.stderr)
        self.assertFalse(launch_agents.exists())
        self.assertFalse(launchctl_log.exists())

    def test_explicit_supported_auth_modes_render(self):
        for mode in ("entra", "azure_cli_key", "key_vault"):
            with self.subTest(mode=mode):
                env, launch_agents, launchctl_log = self.installer_env(
                    f"mode-{mode}",
                    SOVEREIGN_AZURE_A_AUTH_MODE=mode,
                    SOVEREIGN_AZURE_A_RESOURCE_GROUP="group-a",
                    SOVEREIGN_AZURE_A_ACCOUNT_NAME="account-a",
                    SOVEREIGN_AZURE_A_KEY_VAULT_NAME="vault-a",
                    SOVEREIGN_AZURE_A_KEY_SECRET_NAME="secret-a",
                )

                result = self.run_installer(env)

                self.assertEqual(
                    result.returncode,
                    0,
                    result.stdout + result.stderr,
                )
                plist = (
                    launch_agents
                    / "com.sovereign.azureworker.azure.a.plist"
                ).read_text(encoding="utf-8")
                self.assertIn(
                    "<key>SOVEREIGN_AZURE_AUTH_MODE</key>\n"
                    f"    <string>{mode}</string>",
                    plist,
                )
                self.assertIn("bootstrap", launchctl_log.read_text())

    def test_explicit_b_auth_mode_renders_independently(self):
        env, launch_agents, _launchctl_log = self.installer_env(
            "mode-b",
            SOVEREIGN_AZURE_A_AUTH_MODE="azure_cli_key",
            SOVEREIGN_AZURE_B_SUBSCRIPTION="sub-b",
            SOVEREIGN_AZURE_B_ENDPOINT="https://b.example.test",
            SOVEREIGN_AZURE_B_DEPLOYMENT="model-b",
            SOVEREIGN_AZURE_B_AUTH_MODE="key_vault",
        )

        result = self.run_installer(env)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        azure_a = (
            launch_agents / "com.sovereign.azureworker.azure.a.plist"
        ).read_text(encoding="utf-8")
        azure_b = (
            launch_agents / "com.sovereign.azureworker.azure.b.plist"
        ).read_text(encoding="utf-8")
        self.assertIn("<string>azure_cli_key</string>", azure_a)
        self.assertIn("<string>key_vault</string>", azure_b)


if __name__ == "__main__":
    unittest.main()
