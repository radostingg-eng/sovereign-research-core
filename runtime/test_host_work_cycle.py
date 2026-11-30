"""Focused work uses the production intake, execution and finalization path."""
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from .accepted_inputs import finalized_cycle_ids
from . import engine
from .audit_store import AuditJournal
from .cycle_receipt import validate_audit_receipt_record
from .host_feedback import admission_feedback
from .host_work import latest_host_work
from .next_candidate_template import build_next_work_template
from .run_host_cycle import required_finalization_record_types, run_one
from .schedule_ledger import _gate_receipt_facts
from .semantic_candidate import build_semantic_candidate
from .staged_intake import process_staging
from .test_semantic_candidate import semantic_candidate
from .test_theses import update as thesis_update
from .test_fixture_clock import frozen_clock
from .tool_artifacts import verify_artifact_records


def focused_source(cycle_id="cycle-focused-one"):
    original = semantic_candidate()
    fields = {
        "semantic_input_schema_version", "as_of", "source", "order_submission_used",
        "snapshot", "market_sessions", "evidence_calls", "research", "findings",
    }
    source = {key: deepcopy(value) for key, value in original.items() if key in fields}
    source["cycle_id"] = cycle_id
    source["decision"] = {
        "status": "researching",
        "rationale": "The host needs to verify the next unresolved question.",
    }
    source["host_work"] = {
        "schema_version": 1,
        "work_id": "work-contract-economics",
        "focus": "investigate the remaining contract question",
        "question": "What does the primary disclosure establish?",
        "status": "in_progress",
        "result": "The host checked the disclosure; the remaining cost bridge is unknown.",
        "next_step": "Read the next primary filing and distinguish disclosed facts from estimates.",
        "resumes_cycle_id": None,
        "evidence": [f"finding:{source['findings'][0]['id']}"],
        "blockers": [],
    }
    return source


class FocusedHostWorkCycleTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="focused-work-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.inputs = self.root / "host_input"
        self.staging = self.root / "host_staging"
        self.inputs.mkdir()
        self.staging.mkdir()
        (self.inputs / ".promotion_policy.json").write_text(
            json.dumps({"schema_version": 1, "legacy_files": []}),
            encoding="utf-8",
        )
        self.journal = AuditJournal(self.root / "audit" / "host-cycle.jsonl")

    def stage(self, source):
        name = f"{source['cycle_id']}.semantic.json"
        (self.staging / name).write_text(
            json.dumps(source, indent=2) + "\n", encoding="utf-8",
        )
        return process_staging(
            self.staging, self.inputs, records=self.journal.read(),
        )

    def execute(self, name):
        with patch("runtime.integrity.AUDIT_DIR", self.root / "audit"):
            return run_one(
                self.inputs / name, self.journal, executor_origin="local_primary",
            )

    def cycle(self, source):
        promoted, refused = self.stage(source)
        self.assertEqual(refused, [], refused)
        self.assertEqual(len(promoted), 1)
        return self.execute(promoted[0])

    def test_focused_work_finalizes_without_claiming_full_cognitive_cycle(self):
        source = focused_source()

        receipt = self.cycle(source)

        self.assertEqual(receipt["mode"], "production-host-work-session")
        self.assertEqual(receipt["host_input_schema_version"], 5)
        self.assertEqual(receipt["status"], "completed")
        self.assertEqual(receipt["host_work"], source["host_work"])
        self.assertEqual(receipt["host_work"]["status"], "in_progress")
        self.assertEqual(
            [row["stage_id"] for row in receipt["stages"]],
            ["portfolio", "host_work", "decision"],
        )
        records = self.journal.read()
        self.assertIn(source["cycle_id"], finalized_cycle_ids(records))
        record = next(row for row in records if row["record_type"] == "cycle_receipt")
        self.assertEqual(validate_audit_receipt_record(record), [])
        self.assertEqual(verify_artifact_records(records, profile_root=self.root), [])
        self.assertFalse(any(
            row["record_type"] in {"learning_disposition", "worker_research_disposition"}
            for row in records
        ))
        # Operator decision 2026-10-24: completed focused work counts toward
        # the Gates; it is still reported as not a full cycle.
        facts = _gate_receipt_facts(records)[source["cycle_id"]]
        self.assertTrue(facts["complete"])
        self.assertFalse(facts["full_cycle"])
        canonical = json.loads((self.inputs / f"{source['cycle_id']}.json").read_text())
        required = required_finalization_record_types(canonical, receipt)
        self.assertEqual(list(required), [f"tool-provenance:{source['cycle_id']}"])

    def test_next_run_resumes_finalized_host_continuation(self):
        first = focused_source()
        self.cycle(first)
        previous = latest_host_work(self.journal.read())["latest"]
        self.assertEqual(previous["next_step"], first["host_work"]["next_step"])
        self.assertEqual(previous["canonical_input"], f"host_input/{first['cycle_id']}.json")

        second = focused_source("cycle-focused-two")
        second["host_work"].update({
            "resumes_cycle_id": first["cycle_id"],
            "focus": "challenge the earlier interpretation",
            "result": "The host tested the alternative interpretation and recorded the remaining gap.",
            "next_step": "Monitor the next disclosed trigger without repeating the same scan.",
        })
        receipt = self.cycle(second)

        self.assertEqual(receipt["host_work"], second["host_work"])
        latest = latest_host_work(self.journal.read())["latest"]
        self.assertEqual(latest["cycle_id"], second["cycle_id"])
        self.assertEqual(latest["resumes_cycle_id"], first["cycle_id"])
        self.assertEqual(latest["next_step"], second["host_work"]["next_step"])
        template = build_next_work_template(self.journal.read())
        self.assertNotIn("stage_outputs", template)
        self.assertNotIn("learning_stage_dispositions", template)
        self.assertLess(len(json.dumps(template)), 8_000)

    def test_optional_review_warnings_do_not_prevent_focused_finalization_or_resume(self):
        source = focused_source()
        evidence = source["host_work"]["evidence"]
        source["decision"]["change_conditions"] = [{
            "id": "synthetic-condition",
            "condition": "A later filing resolves the open disclosure question.",
            "observation_rule": "Read the filing and compare the disclosed fact.",
            "evidence": evidence,
        }]
        source["decision"]["change_condition_reviews"] = [{
            "condition_id": "synthetic-condition",
            "status": "met",
            "evidence": evidence,
            "rationale": "The host supplied an unsupported review status.",
        }]

        with patch("runtime.run_host_cycle.validate_decision_change_conditions", return_value=[]):
            promoted, refused = self.stage(source)
            self.assertEqual(refused, [])
            with self.assertRaisesRegex(ValueError, "invalid_decision_change_condition_review_status"):
                self.execute(promoted[0])
        stages = [row for row in self.journal.read() if row["record_type"] == "cycle_stage"]

        receipt = self.execute(promoted[0])

        self.assertEqual(receipt["status"], "completed")
        self.assertNotIn("decision_change_condition_reviews", receipt)
        self.assertIn("decision_change_condition_review_status:0",
                      receipt["admission_warnings"])
        self.assertEqual(
            [row for row in self.journal.read() if row["record_type"] == "cycle_stage"], stages)
        self.assertIn(source["cycle_id"], finalized_cycle_ids(self.journal.read()))
        original = json.loads((self.inputs / f"{source['cycle_id']}.json").read_text())
        self.assertEqual(original["decision"]["change_condition_reviews"][0]["status"], "met")
        second = focused_source("cycle-focused-after-warning")
        second["host_work"]["resumes_cycle_id"] = source["cycle_id"]
        resumed = self.cycle(second)
        self.assertEqual(resumed["host_work"]["resumes_cycle_id"], source["cycle_id"])

    def test_invalid_reviews_without_new_conditions_are_warned_before_execution(self):
        source = focused_source()
        source["decision"]["change_condition_reviews"] = [{
            "condition_id": "synthetic-condition",
            "status": "warning",
            "evidence": source["host_work"]["evidence"],
            "rationale": "An optional review used an unsupported status.",
        }]

        receipt = self.cycle(source)

        self.assertIn("decision_change_condition_review_status:0", receipt["admission_warnings"])
        self.assertNotIn("decision_change_condition_reviews", receipt)
        self.assertIn(source["cycle_id"], finalized_cycle_ids(self.journal.read()))

    def test_valid_review_without_new_conditions_keeps_its_original_verdict(self):
        first = focused_source()
        first["decision"]["change_conditions"] = [{
            "id": "synthetic-condition",
            "condition": "A later filing resolves the open disclosure question.",
            "observation_rule": "Read the filing and compare the disclosed fact.",
            "evidence": first["host_work"]["evidence"],
        }]
        self.cycle(first)
        second = focused_source("cycle-focused-valid-review")
        review = {
            "condition_id": "synthetic-condition",
            "status": "not_observed",
            "evidence": second["host_work"]["evidence"],
            "rationale": "The later disclosure did not resolve the question.",
        }
        second["decision"]["change_condition_reviews"] = [review]

        receipt = self.cycle(second)

        self.assertEqual(receipt["decision_change_condition_reviews"], [review])
        self.assertIn(second["cycle_id"], finalized_cycle_ids(self.journal.read()))

    def thesis_source(self, outcome, cycle_id="cycle-focused-thesis"):
        template = build_next_work_template(self.journal.read())
        # Authoring metadata is read, not serialized into the candidate.
        guide = template.pop("thesis_run")
        template.pop("instructions")
        original = focused_source(cycle_id)
        source = {key: deepcopy(original[key]) for key in template if key in original}
        self.assertIn(outcome, guide["outcome"])
        source["host_work"].update(status="completed", next_step=None)
        source["decision"]["status"] = "wait"
        source["research"][0].pop("specialist_stage_id", None)
        source["research"][0]["question"] = "What do the QZXX primary sources establish?"
        return source

    def test_thesis_template_persists_a_checked_version_without_full_review(self):
        source = self.thesis_source("thesis_update")
        source["thesis_update"] = thesis_update(provenance={"kind": "host", "draft_ids": []})

        receipt = self.cycle(source)

        versions = [row for row in self.journal.read() if row["record_type"] == "thesis_version"]
        self.assertEqual(len(versions), 1)
        self.assertEqual(versions[0]["payload"]["scenarios"], source["thesis_update"]["scenarios"])
        self.assertTrue(versions[0]["payload"]["source_check"]["recorded"])
        self.assertEqual(receipt["required_stages"], ["portfolio", "host_work", "decision"])
        self.assertFalse(receipt["research_delivery"]["content_changed"])

    def test_thesis_template_can_record_no_thesis_without_fabricating_a_version(self):
        source = self.thesis_source("thesis_decision")
        source["thesis_decision"] = {
            "symbol": "QZXX", "verdict": "no_thesis_yet",
            "reason": "Primary disclosures leave the cost bridge unresolved.",
            "revisit_at": "2026-09-20T15:00:00Z",
        }

        receipt = self.cycle(source)

        outcomes = [row for row in self.journal.read() if row["record_type"] == "thesis_decision"]
        self.assertEqual(len(outcomes), 1)
        self.assertEqual(outcomes[0]["payload"]["reason"], source["thesis_decision"]["reason"])
        self.assertFalse(any(row["record_type"] == "thesis_version" for row in self.journal.read()))
        self.assertEqual(receipt["host_work"]["status"], "completed")

    def test_thesis_template_records_a_real_draft_rejection_and_checked_host_version(self):
        draft_id = "synthetic-qzxx-draft"
        with frozen_clock(datetime(2026, 9, 15, 15, tzinfo=timezone.utc), engine):
            self.journal.append(
                record_id=f"thesis-draft:{draft_id}", record_type="thesis_draft",
                agent="test", payload={
                    "draft_id": draft_id, "symbol": "QZXX",
                    "worker_id": "synthetic-panel", "provenance": "panel",
                    "observed_at": "2026-09-15T15:00:00Z",
                })
        source = self.thesis_source("thesis_update")
        source["thesis_update"] = thesis_update(provenance={"kind": "host", "draft_ids": []})
        source["thesis_draft_review"] = [{
            "draft_id": draft_id, "verdict": "rejected",
            "reason": "The draft does not explain the disclosed cost bridge.",
        }]

        self.cycle(source)

        reviews = [row for row in self.journal.read() if row["record_type"] == "thesis_draft_review"]
        self.assertEqual(len(reviews), 1)
        self.assertEqual(reviews[0]["payload"]["verdict"], "rejected")
        self.assertTrue(reviews[0]["payload"]["source_check"]["recorded"])
        versions = [row for row in self.journal.read() if row["record_type"] == "thesis_version"]
        self.assertEqual(versions[0]["payload"]["provenance"]["draft_ids"], [])

    def test_public_archive_reuse_is_a_current_summary_not_a_replayed_connector_response(self):
        source = self.thesis_source("thesis_update")
        source["thesis_update"] = thesis_update(provenance={"kind": "host", "draft_ids": []})
        call = source["research"][0]["tool_calls"][0]
        call["kind"] = "external_search"
        call["tool"] = "github.get_file_contents"
        call["call"] = {"action": "read_archived_public_source",
                        "arguments": {"path": "host_input/cycle-synthetic-prior.json"}}
        call["result"] = "The host re-read the dated public filing; the disclosed driver is unchanged."
        call["provenance"] = {
            "capture": {"capture_origin": "host_summary"},
            "observed_at": "2026-09-16T14:59:00Z",
            "source_refs": [{"kind": "url", "value": "https://example.com/10-q"}],
            "web_sources": [{
                "url": "https://example.com/10-q", "title": "Synthetic dated filing",
                "published_at": "2026-09-10T12:00:00Z", "retrieved_at": "2026-09-16T14:59:00Z",
            }],
        }
        source["run_timing"] = {"schema_version": 1, "spans": [{
            "phase": "read", "started_at": "2026-09-16T14:58:00Z",
            "completed_at": "2026-09-16T14:59:00Z", "outcome": "completed",
        }]}

        receipt = self.cycle(source)

        self.assertEqual(receipt["host_run_metrics"]["phase_timing"]["seconds"]["read"], 60)
        canonical = json.loads((self.inputs / f"{source['cycle_id']}.json").read_text())
        kept = canonical["research"][0]["tool_calls"][0]
        self.assertEqual(kept["provenance"]["capture"]["capture_origin"], "host_summary")
        self.assertEqual(kept["result"], call["result"])
        versions = [row for row in self.journal.read() if row["record_type"] == "thesis_version"]
        self.assertTrue(versions[0]["payload"]["source_check"]["recorded"])
        self.assertFalse(receipt["research_delivery"]["content_changed"])

    def test_quarantine_is_degraded_delivery_not_a_completed_investigation(self):
        source = focused_source()
        source["research"][0]["tool_calls"].append({
            "tool_call_id": "malformed-extra-call",
            "tool": "web.search",
        })

        receipt = self.cycle(source)

        self.assertEqual(receipt["status"], "completed")
        self.assertEqual(receipt["research_delivery"]["status"], "degraded")
        self.assertTrue(receipt["research_delivery"]["content_changed"])
        self.assertEqual(receipt["host_work"]["result"], source["host_work"]["result"])
        section = admission_feedback(self.journal.read())
        self.assertEqual(section["research_delivery"]["status"], "degraded")
        self.assertEqual(section["continuation"]["latest"]["next_step"],
                         source["host_work"]["next_step"])

    def test_dangling_evidence_ref_is_dropped_after_cutover_not_refused(self):
        # #416 cycle-20261026T215827Z-syn12: one host_work
        # evidence ref named a finding id the candidate did not carry.
        source = focused_source()
        valid = source["host_work"]["evidence"][0]
        source["host_work"]["evidence"] = [
            "stage:portfolio", "finding:not-in-this-cycle", valid,
        ]

        promoted, refused = self.stage(source)
        self.assertEqual(promoted, [])
        self.assertTrue(any(
            "host_work_evidence_invalid:1" in row["reason"] for row in refused
        ), refused)

        source = deepcopy(source)
        source["cycle_id"] = "cycle-focused-after-cutover"
        with patch(
            "runtime.admission_policy.HOST_WORK_DANGLING_EVIDENCE_EFFECTIVE_AT",
            "2026-09-01T00:00:00Z",
        ):
            receipt = self.cycle(source)

        cleaned = ["stage:portfolio", valid]
        self.assertEqual(receipt["status"], "completed")
        self.assertEqual(receipt["host_work"]["evidence"], cleaned)
        self.assertIn("host_work_evidence_invalid:1", receipt["admission_warnings"])
        self.assertIn(
            "dropped:host_work.evidence[1]",
            [row["action"] for row in receipt["admission_quarantine"]],
        )
        self.assertEqual(receipt["research_delivery"]["status"], "degraded")
        canonical = json.loads(
            (self.inputs / f"{source['cycle_id']}.json").read_text()
        )
        self.assertEqual(canonical["host_work"]["evidence"], cleaned)
        latest = latest_host_work(self.journal.read())["latest"]
        self.assertEqual(latest["evidence"], cleaned)

    def test_monitoring_without_new_research_does_not_fabricate_research_pass(self):
        source = focused_source()
        source["research"] = []
        source["host_work"].update({
            "focus": "monitor current account evidence",
            "result": "The host reviewed the current account observation.",
            "evidence": ["stage:portfolio"],
        })
        source["decision"]["status"] = "wait"

        receipt = self.cycle(source)

        self.assertEqual(receipt["status"], "completed")
        self.assertNotIn("research", receipt["required_stages"])
        self.assertFalse(any("missing_research" in warning
                             for warning in receipt.get("admission_warnings", [])))

    def test_blocked_work_is_not_reported_as_completed(self):
        source = focused_source()
        source["host_work"].update({
            "status": "blocked",
            "result": "The host could not obtain the required disclosure.",
            "blockers": ["The required disclosure was unavailable."],
        })
        source["decision"]["status"] = "blocked"

        receipt = self.cycle(source)

        self.assertEqual(receipt["status"], "blocked")
        self.assertEqual(receipt["host_work"]["status"], "blocked")
        # The receipt stays honestly "blocked"; parking a stuck item is a
        # completed focused run for Gate counting (operator 2026-10-25).
        self.assertTrue(_gate_receipt_facts(self.journal.read())[source["cycle_id"]]["complete"])

    def test_focus_cannot_bypass_recommendation_review_or_account_evidence(self):
        for mutation, expected in (
            (lambda source: source["decision"].update(status="recommended"),
             "host_work_decision_requires_full_cycle"),
            (lambda source: source.update(evidence_calls=[
                row for row in source["evidence_calls"]
                if row["producer"] != "account_orders"
            ]), "evidence_producer_missing:account_orders"),
        ):
            with self.subTest(expected=expected):
                source = focused_source()
                mutation(source)
                promoted, refused = self.stage(source)
                self.assertEqual(promoted, [])
                self.assertTrue(any(expected in row["reason"] for row in refused), refused)
                self.assertFalse(any(row["record_type"] == "cycle_receipt"
                                     for row in self.journal.read()))

    def test_legacy_full_cycle_build_is_unchanged(self):
        canonical = build_semantic_candidate(
            semantic_candidate(), filename="cycle-legacy.semantic.json",
        ).canonical
        self.assertEqual(canonical["host_input_schema_version"], 4)
        self.assertNotIn("host_work", canonical)
        self.assertIn("adversarial", [row["stage_id"] for row in canonical["cognitive_stages"]])

    def test_legacy_bookkeeping_does_not_require_or_fabricate_full_review(self):
        source = focused_source()
        source["learning_stage_dispositions"] = [{
            "stage_id": "learning_audit",
            "disposition": "no_change",
            "rationale": "No artifact was promoted.",
            "evidence": ["stage:learning_audit"],
        }]
        source["worker_research_dispositions"] = [{
            "worker_record_id": "worker-cme-lead",
            "disposition": "used_as_lead",
            "rationale": "The host investigated this lead.",
            "evidence": ["stage:host_work"],
            "revisit_condition": None,
        }]

        receipt = self.cycle(source)

        self.assertEqual(receipt["status"], "completed")
        self.assertEqual(receipt["host_work"], source["host_work"])
        self.assertIn("focused_learning_metadata_not_processed", receipt["admission_warnings"])
        self.assertIn("focused_worker_metadata_not_processed", receipt["admission_warnings"])
        self.assertFalse(receipt["research_delivery"]["content_changed"])
        self.assertEqual(receipt["required_stages"], ["portfolio", "host_work", "decision"])
        self.assertFalse(any(
            row["record_type"] in {"learning_disposition", "worker_research_disposition"}
            for row in self.journal.read()
        ))
        canonical = json.loads((self.inputs / f"{source['cycle_id']}.json").read_text())
        self.assertEqual(
            canonical["worker_research_dispositions"],
            source["worker_research_dispositions"],
        )

    def test_actual_learning_artifact_still_requires_full_review(self):
        source = focused_source()
        source["learning_stage_dispositions"] = [{
            "stage_id": "learning_audit",
            "disposition": "artifact",
            "rationale": "Promote a learning artifact.",
            "evidence": ["stage:host_work"],
            "artifact_refs": ["lesson:not-actually-reviewed"],
        }]

        promoted, refused = self.stage(source)

        self.assertEqual(promoted, [])
        self.assertTrue(any(
            "host_work_full_review_required:learning_stage_dispositions" in row["reason"]
            for row in refused
        ), refused)

    def test_unprocessed_worker_metadata_cannot_carry_credentials(self):
        source = focused_source()
        source["worker_research_dispositions"] = [{
            "worker_record_id": "worker-example",
            "api_key": "example-regression-secret",
        }]

        promoted, refused = self.stage(source)

        self.assertEqual(promoted, [])
        self.assertTrue(any("host_work_credential_forbidden" in row["reason"]
                            for row in refused), refused)

    def test_missing_empty_snapshot_is_derived_from_observed_account_evidence(self):
        source = semantic_candidate()
        del source["snapshot"]

        built = build_semantic_candidate(source, filename="cycle-derived-container.semantic.json")

        self.assertEqual(built.canonical["snapshot"]["positions"], [])
        portfolio = next(row for row in source["evidence_calls"] if row["producer"] == "portfolio")
        self.assertEqual(
            built.canonical["snapshot"]["net_liquidation_value"],
            portfolio["call"]["result"]["net_liquidation_value"],
        )

    def test_host_progress_alias_preserves_actual_words(self):
        source = focused_source()
        progress = source["host_work"].pop("result")
        source["host_work"]["last_completed_step"] = progress

        receipt = self.cycle(source)

        self.assertEqual(receipt["status"], "completed")
        self.assertEqual(receipt["host_work"]["result"], progress)
        self.assertEqual(receipt["host_work"]["last_completed_step"], progress)

    def test_bad_work_metadata_is_refused_before_any_receipt(self):
        for field, value, expected in (
            ("status", {}, "host_work_status_invalid"),
            ("access_token", "example-secret-for-regression-only",
             "host_work_credential_forbidden"),
        ):
            with self.subTest(field=field):
                source = focused_source()
                source["host_work"][field] = value
                promoted, refused = self.stage(source)
                self.assertEqual(promoted, [])
                self.assertTrue(any(expected in row["reason"] for row in refused), refused)
        self.assertFalse(any(record["record_type"] == "cycle_receipt"
                             for record in self.journal.read()))

    def test_unambiguous_host_work_schema_version_is_normalized(self):
        # Real refusal qzjaccount9 (2026-10-23): schema_version omitted.
        for index, (mutate, expected) in enumerate((
            (lambda work: work.pop("schema_version"), 1),
            (lambda work: work.update(schema_version="1"), 1),
        )):
            with self.subTest(case=index):
                source = focused_source(cycle_id=f"cycle-work-version-{index}")
                mutate(source["host_work"])

                receipt = self.cycle(source)

                self.assertEqual(receipt["status"], "completed")
                self.assertEqual(
                    receipt["host_work"]["schema_version"], expected,
                )

    def test_wrong_host_work_schema_version_still_refuses(self):
        for index, value in enumerate((2, "2", None)):
            with self.subTest(value=value):
                source = focused_source(cycle_id=f"cycle-work-bad-{index}")
                source["host_work"]["schema_version"] = value
                promoted, refused = self.stage(source)
                self.assertEqual(promoted, [])
                self.assertTrue(any(
                    "host_work_schema_version_invalid" in row["reason"]
                    for row in refused
                ), refused)


class ParkedFocusedWorkGateTests(unittest.TestCase):
    """A focused run that parks its item as blocked still counts."""

    def test_blocked_focused_receipt_counts_but_blocked_full_cycle_does_not(self):
        from .schedule_ledger import _gate_receipt_facts

        def receipt(cycle_id, mode):
            return {"record_type": "cycle_receipt", "record_id": f"cycle-receipt:{cycle_id}",
                    "payload": {"cycle_id": cycle_id, "status": "blocked", "mode": mode}}

        records = [
            receipt("cycle-a", "production-host-work-session"),
            receipt("cycle-b", "production-host-full-cycle"),
        ]
        facts = _gate_receipt_facts(records)

        self.assertNotIn("receipt_status:blocked", facts["cycle-a"]["reasons"])
        self.assertIn("receipt_status:blocked", facts["cycle-b"]["reasons"])
