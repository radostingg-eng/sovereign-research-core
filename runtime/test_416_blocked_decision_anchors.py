"""Regression coverage for #416: a cycle blocked before its decision stage
ran must not leave any persisted finding anchored to the never-persisted
"cycle-stage:<cycle>:decision" record. qxyzq4playbook1 (2026-10-26) blocked
on portfolio_fit, so the decision stage handler never ran and no
cycle_stage record for it was ever appended. Opportunity events and worker
research dispositions anchored their "finding:" evidence to that record
anyway; cycle_finalization's descendant-cause check then raised
cycle_finalization_dangling_cause and run -m runtime.integrity failed. The
forecast_assessment record cited the same missing stage; a replay of that
cycle without the hand-appended repair record still refused on it.
"""
import json
import tempfile
import unittest
from pathlib import Path

from .audit_store import AuditJournal
from .cycle_finalization import _verify_descendant_causes
from .forecasts import persist_forecast_assessment
from .integrity import check_causal_integrity
from .opportunity_ledger import persist_opportunity_updates
from .test_opportunity_ledger import event, identity
from .test_worker_research_dispositions import worker_record
from .worker_research_dispositions import persist_worker_research_dispositions

CYCLE_ID = "cycle-20261026t035857z-qxyzq4playbook1"


class BlockedBeforeDecisionAnchorTests(unittest.TestCase):
    """Replays the qxyzq4playbook1 shape: a receipt and a portfolio stage
    exist, but "cycle-stage:<cycle>:decision" was never persisted."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(
            prefix="blocked-decision-anchor-"
        )
        self.root = Path(self.temp.name)
        self.journal = AuditJournal(self.root / "journal.jsonl")
        self.receipt_id = f"cycle-receipt:{CYCLE_ID}"
        portfolio_stage_id = f"cycle-stage:{CYCLE_ID}:portfolio"
        self.journal.append(
            record_id=portfolio_stage_id,
            record_type="cycle_stage",
            agent="sovereign-host",
            payload={
                "cycle_id": CYCLE_ID,
                "stage_id": "portfolio",
                "status": "completed",
            },
        )
        self.receipt = {
            "cycle_id": CYCLE_ID,
            "host_input_schema_version": 4,
            "status": "blocked",
            "decision_status": "blocked",
            "evidence_completeness": "partial",
        }
        self.journal.append(
            record_id=self.receipt_id,
            record_type="cycle_receipt",
            agent="sovereign-host",
            caused_by=(portfolio_stage_id,),
            payload=self.receipt,
        )

    def tearDown(self):
        self.temp.cleanup()

    def _assert_no_dangling_causes(self):
        records = self.journal.read()
        # The exact check that raised cycle_finalization_dangling_cause
        # during the incident must now pass.
        _verify_descendant_causes(records, self.receipt_id)
        failures = check_causal_integrity(records)
        dangling = [f for f in failures if f.defect == "dangling"]
        self.assertEqual(dangling, [])

    def test_opportunity_event_anchors_finding_to_receipt_not_decision(self):
        data = {
            "host_input_schema_version": 4,
            "cycle_id": CYCLE_ID,
            "cognitive_stages": [
                {"stage_id": "portfolio"},
                {"stage_id": "portfolio_fit"},
                {"stage_id": "decision"},
            ],
            "findings": [{
                "id": "qxyz-margin-miss",
                "claim": "Gross margin missed guidance.",
            }],
            "opportunity_updates": [event(
                event_id="qxyz-margin-watch",
                opportunity_id="qxyz-margin",
                identity=identity(instrument="QXYZ", thesis_key="margin-miss"),
                evidence=["finding:qxyz-margin-miss"],
            )],
        }

        added = persist_opportunity_updates(data, self.journal, self.receipt)
        self.assertEqual(added, 1)

        records = self.journal.read()
        event_record = next(
            row for row in records
            if row.get("record_type") == "opportunity_event"
        )
        decision_stage_ref = f"cycle-stage:{CYCLE_ID}:decision"
        self.assertNotIn(decision_stage_ref, event_record["caused_by"])
        self.assertIn(self.receipt_id, event_record["caused_by"])
        self.assertEqual(
            event_record["payload"]["evidence_record_ids"],
            [self.receipt_id],
        )

        self._assert_no_dangling_causes()

    def test_worker_disposition_anchors_finding_to_receipt_not_decision(self):
        worker_id = "qxyz-margin-lead"
        record_id = f"worker:{worker_id}"
        record = worker_record(
            record_id, observed_at="2026-10-26T03:00:00Z",
            expires_at="2026-10-27T03:00:00Z",
        )
        inbox_path = (
            self.root / "research_inbox" / record["worker_id"]
            / f"{record_id.replace(':', '-')}.json"
        )
        inbox_path.parent.mkdir(parents=True, exist_ok=True)
        inbox_path.write_text(json.dumps(record), encoding="utf-8")

        data = {
            "host_input_schema_version": 4,
            "cycle_id": CYCLE_ID,
            "schedule_context": {
                "source_observed_at": "2026-10-26T03:58:57Z",
            },
            "cognitive_stages": [
                {"stage_id": "portfolio"},
                {"stage_id": "portfolio_fit"},
                {"stage_id": "decision"},
            ],
            "findings": [{
                "id": "qxyz-margin-miss",
                "claim": "Gross margin missed guidance.",
            }],
            "worker_research_dispositions": [{
                "worker_record_id": record_id,
                "disposition": "rejected",
                "evidence": ["finding:qxyz-margin-miss"],
                "rationale": "The lead restated a known, already-priced risk.",
                "revisit_condition": None,
            }],
        }

        written = persist_worker_research_dispositions(
            data, self.journal, self.receipt, profile_root=self.root,
        )
        self.assertEqual(written, 1)

        records = self.journal.read()
        disposition_record = next(
            row for row in records
            if row.get("record_type") == "worker_research_disposition"
        )
        decision_stage_ref = f"cycle-stage:{CYCLE_ID}:decision"
        self.assertNotIn(decision_stage_ref, disposition_record["caused_by"])
        self.assertIn(self.receipt_id, disposition_record["caused_by"])

        self._assert_no_dangling_causes()

    def _forecast_assessment_input(self):
        # The blocked QXYZ input still carried a required assessment naming
        # a forecast whose registration was skipped for lack of a decision.
        return {
            "host_input_schema_version": 4,
            "cycle_id": CYCLE_ID,
            "decision": {
                "status": "blocked",
                "forecast_assessment": {
                    "status": "required",
                    "material_premise": "Q4 revenue lands inside guidance.",
                    "rationale": "The post-event review rests on it.",
                    "forecast_ids": ["forecast-qxyz-q4-revenue-20261026-r1"],
                },
            },
        }

    def test_forecast_assessment_omits_decision_stage_never_persisted(self):
        data = self._forecast_assessment_input()

        self.assertEqual(
            persist_forecast_assessment(data, self.journal, self.receipt), 1,
        )

        record = next(
            row for row in self.journal.read()
            if row.get("record_type") == "forecast_assessment"
        )
        self.assertEqual(record["caused_by"], [self.receipt_id])
        self._assert_no_dangling_causes()
        # Re-admission recomputes the same causes, so it stays idempotent.
        self.assertEqual(
            persist_forecast_assessment(data, self.journal, self.receipt), 0,
        )

    def test_forecast_assessment_keeps_decision_stage_when_persisted(self):
        decision_stage_id = f"cycle-stage:{CYCLE_ID}:decision"
        self.journal.append(
            record_id=decision_stage_id,
            record_type="cycle_stage",
            agent="sovereign-repair",
            payload={
                "cycle_id": CYCLE_ID,
                "stage_id": "decision",
                "status": "blocked",
            },
        )

        persist_forecast_assessment(
            self._forecast_assessment_input(), self.journal, self.receipt,
        )

        record = next(
            row for row in self.journal.read()
            if row.get("record_type") == "forecast_assessment"
        )
        self.assertEqual(
            record["caused_by"], [self.receipt_id, decision_stage_id],
        )


if __name__ == "__main__":
    unittest.main()
