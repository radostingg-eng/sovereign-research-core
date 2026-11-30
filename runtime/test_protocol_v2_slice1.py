"""Protocol v2 slice 1: the worker disposition ceremony is retired.

docs/PROTOCOL_V2.md. After WORKER_CEREMONY_RETIRED_EFFECTIVE_AT the three
worker sections are optional and an optional worker_leads_used list records
the leads a host actually used; pre-cutover cycles keep today's rules.
"""
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from .accepted_inputs import finalized_cycle_ids
from .admission_policy import admit_with_quarantine
from .audit_store import AuditJournal
from .engine import canonical_json, make_record
from .next_candidate_template import build_next_candidate_template
from .run_host_cycle import required_finalization_record_types, run_one
from .staged_intake import process_staging
from .test_worker_research_dispositions import cycle_data, worker_record
from . import test_semantic_candidate as fixtures
from .worker_projection import _projection_id, _projection_payload
from .worker_research_dispositions import (
    PROTOCOL_V2_SLICE1_TEMPLATE_ENV,
    WORKER_CEREMONY_RETIRED_EFFECTIVE_AT,
    compute_worker_lead_test_status,
    persist_worker_leads_used,
    validate_worker_leads_used,
    validate_worker_research_dispositions,
    worker_ceremony_retired,
    worker_ceremony_template_retired,
    worker_leads_used_record_ids,
    worker_research_adoption_summary,
    worker_research_finalized_verdicts,
)

CUTOVER_PATCH = (
    "runtime.worker_research_dispositions.WORKER_CEREMONY_RETIRED_EFFECTIVE_AT"
)
AFTER = "2026-10-29T01:00:00Z"
BEFORE = "2026-10-28T23:00:00Z"
WORKER_KEYS = (
    "worker_research_projection_id",
    "worker_lead_test",
    "worker_research_dispositions",
    "worker_research_dispositions_not_shown",
    "worker_research_dispositions_legend",
)


def projection_item(record_id: str, *, question: str = "What source can verify this?") -> dict:
    return {
        "record_id": record_id,
        "worker_id": "azure-a",
        "lead_priority": "primary",
        "status": "completed",
        "observed_at": "2026-09-17T14:00:00Z",
        "target": {"question_id": "q-target", "question": "What changed?"},
        "result": {
            "summary": f"Lead {record_id}.",
            "suggested_next_question": question,
        },
    }


def projection_record(items, *, created_at: str, prev_hash=None) -> dict:
    payload = _projection_payload({
        "items": items,
        "adoption_required_record_ids": [row["record_id"] for row in items],
    })
    return make_record(
        _projection_id(payload),
        "worker_research_projection",
        "runtime-host-cycle",
        payload,
        (),
        prev_hash,
        created_at=created_at,
    )


def dated(value: dict, as_of: str) -> dict:
    value = dict(value)
    value["as_of"] = as_of
    return value


class CutoverGateTests(unittest.TestCase):
    def test_gate_is_strictly_after_the_effective_as_of(self):
        self.assertEqual(WORKER_CEREMONY_RETIRED_EFFECTIVE_AT, "2026-10-29T00:00:00Z")
        for as_of, expected in (
            (AFTER, True),
            (WORKER_CEREMONY_RETIRED_EFFECTIVE_AT, False),
            (BEFORE, False),
            ("2026-10-29T01:00:00", False),
            ("not-a-time", False),
            (None, False),
        ):
            with self.subTest(as_of=as_of):
                self.assertIs(worker_ceremony_retired({"as_of": as_of}), expected)
        self.assertTrue(worker_ceremony_retired({
            "as_of": BEFORE, "snapshot": {"as_of": AFTER},
        }))

    def test_template_switch_needs_operator_switch_and_cutover(self):
        after = datetime(2026, 10, 29, 1, tzinfo=timezone.utc)
        before = datetime(2026, 10, 28, 23, tzinfo=timezone.utc)
        for env, now, expected in (
            ({}, after, False),
            ({PROTOCOL_V2_SLICE1_TEMPLATE_ENV: "0"}, after, False),
            ({PROTOCOL_V2_SLICE1_TEMPLATE_ENV: "1"}, before, False),
            ({PROTOCOL_V2_SLICE1_TEMPLATE_ENV: "1"}, after, True),
            ({PROTOCOL_V2_SLICE1_TEMPLATE_ENV: " On "}, after, True),
        ):
            with self.subTest(env=env, now=now):
                self.assertIs(
                    worker_ceremony_template_retired(now, environ=env),
                    expected,
                )

    def test_retired_lead_test_is_never_due(self):
        status = compute_worker_lead_test_status(
            [], projected=[{"record_id": "lead", "status": "completed",
                            "lead_priority": "primary"}],
            retired=True,
        )
        self.assertEqual(status["status"], "retired")
        self.assertFalse(status["due"])
        self.assertEqual(status["primary_record_ids"], [])


class OptionalWorkerSectionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="pv2-slice1-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        value = worker_record("lead-one", observed_at="2026-10-28T22:00:00Z",
                              expires_at="2026-10-30T00:00:00Z")
        path = self.root / "research_inbox" / value["worker_id"] / "lead-one.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(value), encoding="utf-8")

    def validate(self, data, **kwargs):
        data["schedule_context"]["source_observed_at"] = data["as_of"]
        return validate_worker_research_dispositions(
            data.get("worker_research_dispositions"),
            data=data,
            profile_root=self.root,
            **kwargs,
        )

    def test_absent_sections_warn_only_before_the_cutover(self):
        self.assertEqual(
            self.validate(dated(cycle_data(), BEFORE)),
            ["worker_research_dispositions_required"],
        )
        self.assertEqual(self.validate(dated(cycle_data(), AFTER)), [])
        self.assertEqual(self.validate(dated(cycle_data([]), AFTER)), [])
        projection_journal = [projection_record(
            [projection_item("lead-one")], created_at="2026-10-28T22:30:00Z",
        )]
        self.assertEqual(
            self.validate(dated(cycle_data(), BEFORE), records=projection_journal,
                          require_projection=True),
            ["worker_research_projection_id_required"],
        )
        self.assertEqual(
            self.validate(dated(cycle_data(), AFTER), records=projection_journal,
                          require_projection=True),
            [],
        )

    def test_present_sections_are_still_validated_after_the_cutover(self):
        row = {
            "worker_record_id": "lead-one",
            "disposition": "used_as_lead",
            "evidence": [],
            "rationale": "Used.",
            "revisit_condition": None,
        }
        for as_of in (BEFORE, AFTER):
            with self.subTest(as_of=as_of):
                self.assertIn(
                    "worker_research_disposition_invalid:0:evidence_required",
                    self.validate(dated(cycle_data([row]), as_of)),
                )
                self.assertIn(
                    "worker_research_disposition_missing:lead-one",
                    self.validate(dated(cycle_data([{}]), as_of)),
                )


class WorkerLeadsUsedTests(unittest.TestCase):
    def setUp(self):
        self.early = projection_record(
            [projection_item("lead-early")], created_at="2026-10-28T20:00:00Z",
        )
        self.current = projection_record(
            [projection_item("lead-early"), projection_item("lead-current")],
            created_at="2026-10-29T00:30:00Z",
        )
        self.late = projection_record(
            [projection_item("lead-late")], created_at="2026-10-29T02:00:00Z",
        )
        self.records = [self.early, self.current, self.late]

    def data(self, leads, *, as_of=AFTER):
        value = dated(cycle_data(), as_of)
        value["worker_leads_used"] = leads
        return value

    def test_ids_must_be_published_by_the_cycle_as_of(self):
        self.assertEqual(validate_worker_leads_used(
            ["lead-early", "lead-current"],
            data=self.data(None), records=self.records,
        ), [])
        self.assertEqual(validate_worker_leads_used(
            ["lead-late", "lead current", 7, "lead-early", "lead-early"],
            data=self.data(None), records=self.records,
        ), [
            "worker_leads_used_invalid:0:unpublished",
            "worker_leads_used_invalid:1:id",
            "worker_leads_used_invalid:2:id",
            "worker_leads_used_invalid:4:duplicate",
        ])
        self.assertEqual(validate_worker_leads_used(
            {"lead-early": True}, data=self.data(None), records=self.records,
        ), ["worker_leads_used_must_be_a_list"])

    def test_pre_cutover_cycles_ignore_the_field(self):
        data = self.data(["lead-late", 7], as_of=BEFORE)
        self.assertEqual(validate_worker_leads_used(
            data["worker_leads_used"], data=data, records=self.records,
        ), [])
        self.assertEqual(worker_leads_used_record_ids(data), {})
        temporary = tempfile.TemporaryDirectory(prefix="pv2-slice1-pre-")
        self.addCleanup(temporary.cleanup)
        journal = AuditJournal(Path(temporary.name) / "journal.jsonl")
        self.assertEqual(persist_worker_leads_used(data, journal, {"cycle_id": "c"}), 0)
        self.assertEqual(journal.read(), [])

    def test_worker_ids_stay_out_of_evidence_fields(self):
        data = self.data(["lead-current"])
        data["findings"] = [{"id": "f1", "evidence_refs": ["lead-early"]}]
        self.assertEqual(validate_worker_leads_used(
            data["worker_leads_used"], data=data, records=self.records,
        ), ["worker_research_record_authority_forbidden:/findings/0/evidence_refs/0"])

    def test_admission_drops_bad_rows_one_by_one_and_never_refuses(self):
        data = self.data(["lead-late", "lead-current", "lead-current", "x y"])

        def validate(candidate):
            return validate_worker_leads_used(
                candidate.get("worker_leads_used"),
                data=candidate, records=self.records,
            )

        result = admit_with_quarantine(data, data, validate=validate)
        self.assertFalse(result.refused)
        self.assertEqual(result.data["worker_leads_used"], ["lead-current"])
        self.assertEqual(
            sorted(row["action"] for row in result.quarantine_actions),
            ["dropped:worker_leads_used[0]", "dropped:worker_leads_used[2]",
             "dropped:worker_leads_used[3]"],
        )
        result = admit_with_quarantine(
            self.data("lead-current"), self.data("lead-current"), validate=validate,
        )
        self.assertFalse(result.refused)
        self.assertNotIn("worker_leads_used", result.data)


class WorkerLeadsUsedEndToEndTests(unittest.TestCase):
    """Real staging -> run_one -> finalization -> FEEDBACK summaries."""

    def setUp(self):
        self.projection = projection_record(
            [projection_item("azure-a-lead-1"), projection_item("azure-a-lead-2")],
            created_at="2026-09-17T15:00:00Z",
        )
        self.use_profile()

    def use_profile(self):
        temporary = tempfile.TemporaryDirectory(prefix="pv2-slice1-e2e-")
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
        path = self.root / "audit" / "host-cycle.jsonl"
        path.parent.mkdir()
        path.write_text(canonical_json(self.projection) + "\n", encoding="utf-8")
        self.journal = AuditJournal(path)

    def run_cycle(self, value):
        name = f"{value['cycle_id']}.semantic.json"
        (self.staging / name).write_text(
            json.dumps(value, indent=2) + "\n", encoding="utf-8",
        )
        promoted, refused = process_staging(
            self.staging, self.inputs, records=self.journal.read(),
        )
        self.assertEqual(refused, [], refused and refused[0]["reason"])
        with patch("runtime.integrity.AUDIT_DIR", self.root / "audit"):
            receipt = run_one(
                self.inputs / promoted[0], self.journal,
                executor_origin="local_primary",
            )
        canonical = json.loads((self.inputs / promoted[0]).read_text())
        return receipt, canonical

    def source(self, cycle_id):
        value = fixtures.semantic_candidate()
        value["cycle_id"] = cycle_id
        value["worker_leads_used"] = ["azure-a-lead-1", "azure-a-unknown"]
        return value

    def test_post_cutover_cycle_persists_compact_leads_record(self):
        with patch(CUTOVER_PATCH, "2026-09-01T00:00:00Z"):
            receipt, canonical = self.run_cycle(self.source("cycle-pv2-leads"))
        self.assertEqual(receipt["status"], "completed")
        records = self.journal.read()
        self.assertIn("cycle-pv2-leads", finalized_cycle_ids(records))
        self.assertTrue(self.journal.validate()["valid"])
        warnings = receipt["admission_warnings"]
        self.assertIn("worker_leads_used_invalid:1:unpublished", warnings)
        self.assertFalse([w for w in warnings if w.startswith((
            "worker_research_dispositions_required",
            "worker_research_projection_id_required",
        ))], warnings)
        self.assertEqual(canonical["worker_leads_used"], ["azure-a-lead-1"])
        record = next(r for r in records if r["record_type"] == "worker_leads_used")
        self.assertEqual(record["record_id"], "worker-leads-used:cycle-pv2-leads")
        self.assertEqual(record["caused_by"], [
            "cycle-receipt:cycle-pv2-leads", self.projection["record_id"],
        ])
        lead = record["payload"]["leads"][0]
        self.assertEqual(
            (lead["worker_record_id"], lead["worker_id"], lead["lead_priority"],
             lead["worker_research_projection_id"]),
            ("azure-a-lead-1", "azure-a", "primary", self.projection["record_id"]),
        )
        finalization = next(
            r for r in records if r["record_type"] == "cycle_finalization"
        )
        self.assertIn(
            "worker-leads-used:cycle-pv2-leads",
            {row["record_id"] for row in finalization["payload"]["required_records"]},
        )
        with patch(CUTOVER_PATCH, "2026-09-01T00:00:00Z"):
            self.assertEqual(
                required_finalization_record_types(canonical, receipt)[
                    "worker-leads-used:cycle-pv2-leads"
                ],
                "worker_leads_used",
            )
            self.assertEqual(persist_worker_leads_used(
                canonical, self.journal, receipt,
            ), 0)
        self.assertFalse([
            r for r in records if r["record_type"] == "worker_research_disposition"
        ])

        summary = worker_research_adoption_summary(records, ceremony_retired=True)
        self.assertEqual(summary["counts_by_source"], {
            "worker_research_dispositions": 0, "worker_leads_used": 1,
        })
        self.assertEqual(summary["disposition_ceremony"]["status"], "retired")
        self.assertEqual(summary["adopted_lead_count"], 1)
        row = summary["recent"][0]
        self.assertEqual(
            (row["source"], row["disposition"], row["adopted_lead"]["summary"]),
            ("worker_leads_used", "used_as_lead", "Lead azure-a-lead-1."),
        )
        self.assertEqual(
            worker_research_finalized_verdicts(records)["azure-a-lead-1"]["disposition"],
            "used_as_lead",
        )

    def test_pre_cutover_cycle_is_unchanged_by_the_new_field(self):
        without = self.source("cycle-pv2-pre")
        del without["worker_leads_used"]
        without_field, _ = self.run_cycle(without)
        without_types = [r["record_type"] for r in self.journal.read()]
        self.use_profile()
        with_field, canonical = self.run_cycle(self.source("cycle-pv2-pre"))
        for key in ("status", "admission_warnings", "admission_quarantine"):
            self.assertEqual(with_field[key], without_field[key], key)
        self.assertIn(
            "worker_research_projection_id_required", with_field["admission_warnings"],
        )
        self.assertEqual(
            canonical["worker_leads_used"], ["azure-a-lead-1", "azure-a-unknown"],
        )
        self.assertEqual(
            [r["record_type"] for r in self.journal.read()], without_types,
        )


class TemplateSwitchTests(unittest.TestCase):
    inbox = {
        "projection_id": "worker-research-projection:v2:" + "1" * 64,
        "items": [],
        "adoption_required_record_ids": ["worker-rec-current"],
    }

    def test_default_template_keeps_the_worker_ceremony(self):
        template = build_next_candidate_template([], research_inbox=self.inbox)
        for key in WORKER_KEYS:
            self.assertIn(key, template)
        self.assertNotIn("worker_leads_used", template["instructions"])

    def test_retired_template_drops_worker_sections_and_placeholders(self):
        template = build_next_candidate_template(
            [], research_inbox=self.inbox, worker_ceremony_retired=True,
        )
        for key in WORKER_KEYS:
            self.assertNotIn(key, template)
        self.assertNotIn("worker-rec-current", json.dumps(template))
        self.assertIn("worker_leads_used", template["instructions"])
        self.assertIn("specialist_stage_id", template["instructions"])
        self.assertNotIn("worker_leads_used", template)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
