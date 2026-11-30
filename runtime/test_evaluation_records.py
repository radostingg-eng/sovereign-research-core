"""#416 Phase 2b first slice: frozen per-cycle evaluation records."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from .feedback_diet import load_read_model
from .audit_store import AuditJournal
from .decision_cards import build_decision_cards
from .evaluation_records import (
    EVALUATION_RECORDS_EFFECTIVE_AT,
    build_evaluation_payload,
    evaluation_record_ids,
    evaluation_summary,
    persist_evaluation_outcomes,
)
from .run_host_cycle import main, required_finalization_record_types
from .staged_intake import process_staging
from .test_decision_cards import (
    card_by_id,
    cycle_receipt,
    decision_stage,
    opportunity_event,
)
from .test_forecasts import forecast, forecast_input
from .test_host_work_cycle import focused_source

POST_CUTOVER = "2026-09-01T00:00:00Z"
CYCLE = "cycle-eval"
RECEIPT = f"cycle-receipt:{CYCLE}"


def post_cutover():
    return patch(
        "runtime.evaluation_records.EVALUATION_RECORDS_EFFECTIVE_AT",
        POST_CUTOVER,
    )


def evaluation_rows(records):
    return [r for r in records if r["record_type"] == "evaluation_record"]


def manifest(records, cycle_id):
    return next(
        r for r in records
        if r["record_id"] == f"cycle-finalization:{cycle_id}"
    )


class EvaluationRecordCycleTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="evaluation-records-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.inputs = self.root / "host_input"
        self.inputs.mkdir()
        self.journal_path = self.root / "journal.jsonl"

    def write(self, name, data):
        (self.inputs / name).write_text(json.dumps(data), encoding="utf-8")

    def run_pass(self):
        return main([
            "--input-dir", str(self.inputs),
            "--journal", str(self.journal_path),
        ])

    def records(self):
        return AuditJournal(self.journal_path).read()

    def feedback(self):
        return load_read_model(
            (self.inputs / "FEEDBACK.json"))

    def test_post_cutover_full_cycle_writes_one_record_in_its_manifest(self):
        self.write("cycle.json", forecast_input(forecast()))
        with post_cutover():
            self.assertEqual(self.run_pass(), 0)
            records = self.records()
            [record] = evaluation_rows(records)
            payload = record["payload"]
            self.assertEqual(record["record_id"], "evaluation:cycle-forecast")
            self.assertEqual(record["caused_by"], ["cycle-receipt:cycle-forecast"])
            receipt = next(
                r["payload"] for r in records
                if r["record_type"] == "cycle_receipt"
            )
            self.assertEqual(payload["decided_at"], receipt["completed_at"])
            self.assertEqual(payload["decision_status"], "wait")
            self.assertEqual(payload["subject"], "opportunity")
            self.assertEqual(payload["opportunity_id"], "vrt-special-situation")
            self.assertEqual(payload["identity"]["direction"], "long")
            self.assertEqual(payload["identity"]["instrument_type"], "equity")
            self.assertEqual(
                payload["forecast_ids"], ["forecast-vrt-price-20261001"])
            self.assertEqual(payload["instruction_ids"], [])
            self.assertEqual(payload["simulation"], "shadow_eligible")
            self.assertIsNone(payload["not_simulatable"])
            self.assertEqual(
                payload["shadow_forecast_id"], "forecast-vrt-price-20261001")

            final = manifest(records, "cycle-forecast")
            required = {
                row["record_id"]: row["record_hash"]
                for row in final["payload"]["required_records"]
            }
            self.assertEqual(
                required["evaluation:cycle-forecast"], record["record_hash"])
            self.assertIn("evaluation:cycle-forecast", final["caused_by"])
            ids = [r["record_id"] for r in records]
            self.assertLess(
                ids.index("evaluation:cycle-forecast"),
                ids.index("cycle-finalization:cycle-forecast"),
            )
            summary = self.feedback()["evaluation_summary"]
            self.assertEqual(summary["total"], 1)
            self.assertEqual(summary["by_status"], {"wait": 1})
            self.assertEqual(summary["by_simulation"], {"shadow_eligible": 1})
            self.assertEqual(
                summary["real_outcomes"]["by_status"], {"not_staged": 1})

            # Re-admission re-verifies through the finalization recovery
            # effects and appends nothing.
            self.assertEqual(self.run_pass(), 0)
            again = self.records()
            self.assertEqual(len(again), len(records))
            self.assertEqual(evaluation_rows(again), [record])

    def test_pre_cutover_full_cycle_gets_no_record(self):
        data = forecast_input(forecast())
        self.write("cycle.json", data)
        self.assertEqual(self.run_pass(), 0)
        records = self.records()
        self.assertEqual(evaluation_rows(records), [])
        required = {
            row["record_id"]
            for row in manifest(records, "cycle-forecast")[
                "payload"]["required_records"]
        }
        self.assertNotIn("evaluation:cycle-forecast", required)
        self.assertEqual(self.feedback()["evaluation_summary"]["total"], 0)

    def test_recovery_recreates_a_missing_record_before_finalizing(self):
        self.write("cycle.json", forecast_input(forecast()))
        with post_cutover():
            with patch(
                "runtime.run_host_cycle.persist_evaluation_record",
                return_value=False,
            ):
                self.assertEqual(self.run_pass(), 1)
            stranded = self.records()
            self.assertEqual(evaluation_rows(stranded), [])
            self.assertFalse(any(
                r["record_type"] == "cycle_finalization" for r in stranded
            ))

            self.assertEqual(self.run_pass(), 0)
            recovered = self.records()
            [record] = evaluation_rows(recovered)
            self.assertEqual(record["payload"]["simulation"], "shadow_eligible")
            self.assertIn(
                {
                    "record_id": "evaluation:cycle-forecast",
                    "record_type": "evaluation_record",
                    "record_hash": record["record_hash"],
                },
                manifest(recovered, "cycle-forecast")[
                    "payload"]["required_records"],
            )
            self.assertEqual(self.run_pass(), 0)
            self.assertEqual(len(self.records()), len(recovered))

    def test_pass_appends_the_outcome_after_the_manifest_it_descends_from(self):
        self.write("cycle.json", forecast_input(forecast()))
        forecast_id = "forecast-vrt-price-20261001"
        with post_cutover():
            self.assertEqual(self.run_pass(), 0)
            journal = AuditJournal(self.journal_path)
            # Window long closed, but no later cycle has been admitted.
            self.assertFalse(any(
                r["record_type"] == "evaluation_outcome"
                for r in journal.read()
            ))
            before = manifest(journal.read(), "cycle-forecast")
            # A host-measured, invalidated outcome inside the frozen window.
            journal.append(
                record_id=f"forecast-outcome:{forecast_id}",
                record_type="forecast_outcome",
                agent="sovereign-host",
                caused_by=[
                    "cycle-receipt:cycle-forecast", f"forecast:{forecast_id}",
                ],
                payload={
                    "schema_version": 1,
                    "cycle_id": "cycle-forecast",
                    "forecast_id": forecast_id,
                    "observed_at": "2026-10-02T00:00:00Z",
                    "observed_value": 108.0,
                    "baseline_value": 120.0,
                    "resolved_outcome": 0,
                    "confidence_probability": 0.65,
                    "invalidated": True,
                    "invalidation_reason": "The earnings bridge broke.",
                },
            )
            self.assertEqual(self.run_pass(), 0)
            records = self.records()
            [outcome] = [
                r for r in records if r["record_type"] == "evaluation_outcome"
            ]
            self.assertEqual(
                outcome["record_id"], "evaluation-outcome:cycle-forecast")
            self.assertEqual(outcome["caused_by"], [
                "evaluation:cycle-forecast", f"forecast-outcome:{forecast_id}",
            ])
            self.assertAlmostEqual(outcome["payload"]["shadow_return"], -0.1)
            self.assertIs(outcome["payload"]["invalidated"], True)
            self.assertEqual(manifest(records, "cycle-forecast"), before)
            ids = [r["record_id"] for r in records]
            self.assertLess(
                ids.index("cycle-finalization:cycle-forecast"),
                ids.index("evaluation-outcome:cycle-forecast"),
            )
            shadow = self.feedback()["evaluation_summary"]["shadow_outcomes"]
            self.assertEqual(shadow["recent"], [{
                "cycle_id": "cycle-forecast",
                "instrument": "vrt",
                "status": "wait",
                "outcome": "measured",
                "shadow_return_pct": -10.0,
                "invalidated": True,
            }])

            self.assertEqual(self.run_pass(), 0)
            self.assertEqual(len(self.records()), len(records))
            validation = AuditJournal(self.journal_path).validate()
            self.assertEqual(validation["chain_errors"], [])
            self.assertEqual([
                cause for cause in validation["dangling_causes"]
                if "evaluation" in cause
            ], [])

    def test_later_supersession_leaves_the_frozen_record_unchanged(self):
        self.write("a-first.json", forecast_input(forecast()))
        second = forecast_input(
            forecast(
                forecast_id="forecast-vrt-price-revision",
                supersedes_forecast_id="forecast-vrt-price-20261001",
            ),
            cycle_id="cycle-second",
        )
        second["opportunity_updates"] = []
        self.write("b-second.json", second)
        with post_cutover():
            self.assertEqual(self.run_pass(), 0)
            first_pass = self.records()
            self.assertEqual(self.run_pass(), 0)
            records = self.records()
        self.assertEqual(len(records), len(first_pass))
        by_cycle = {
            r["payload"]["cycle_id"]: r["payload"]
            for r in evaluation_rows(records)
        }
        self.assertEqual(
            by_cycle["cycle-forecast"]["shadow_forecast_id"],
            "forecast-vrt-price-20261001",
        )
        self.assertEqual(
            by_cycle["cycle-second"]["shadow_forecast_id"],
            "forecast-vrt-price-revision",
        )


class FocusedRunTests(unittest.TestCase):
    def test_focused_run_gets_no_record(self):
        temporary = tempfile.TemporaryDirectory(prefix="evaluation-focused-")
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        inputs, staging = root / "host_input", root / "host_staging"
        inputs.mkdir()
        staging.mkdir()
        (inputs / ".promotion_policy.json").write_text(
            json.dumps({"schema_version": 1, "legacy_files": []}),
            encoding="utf-8",
        )
        source = focused_source()
        (staging / f"{source['cycle_id']}.semantic.json").write_text(
            json.dumps(source), encoding="utf-8")
        journal_path = root / "audit" / "host-cycle.jsonl"
        promoted, refused = process_staging(
            staging, inputs, records=AuditJournal(journal_path).read(),
        )
        self.assertEqual((len(promoted), refused), (1, []))
        with post_cutover(), patch(
            "runtime.integrity.AUDIT_DIR", root / "audit",
        ):
            self.assertEqual(main([
                "--input-dir", str(inputs), "--journal", str(journal_path),
            ]), 0)
            records = AuditJournal(journal_path).read()
            receipt = next(
                r["payload"] for r in records
                if r["record_type"] == "cycle_receipt"
            )
            canonical = json.loads(
                (inputs / f"{source['cycle_id']}.json").read_text())
            self.assertNotIn(
                f"evaluation:{source['cycle_id']}",
                required_finalization_record_types(canonical, receipt),
            )
        self.assertEqual(receipt["mode"], "production-host-work-session")
        self.assertTrue(any(
            r["record_type"] == "cycle_finalization" for r in records
        ))
        self.assertEqual(evaluation_rows(records), [])


class EvaluationGateTests(unittest.TestCase):
    def test_gate_needs_complete_full_cycle_strictly_after_cutover(self):
        receipt = {
            "cycle_id": CYCLE,
            "host_input_schema_version": 4,
            "evidence_completeness": "complete",
        }
        cases = [
            ("2026-10-29T00:00:01Z", receipt, True),
            (EVALUATION_RECORDS_EFFECTIVE_AT, receipt, False),
            ("2026-10-28T23:59:59Z", receipt, False),
            ("2026-10-29T00:00:01", receipt, False),
            ("2026-10-30T00:00:00Z",
             {**receipt, "evidence_completeness": "partial"}, False),
            ("2026-10-30T00:00:00Z",
             {**receipt, "host_input_schema_version": 5}, False),
            ("2026-10-30T00:00:00Z",
             {**receipt, "host_input_schema_version": 1}, False),
        ]
        for as_of, row, expected in cases:
            with self.subTest(as_of=as_of, receipt=row):
                self.assertEqual(
                    evaluation_record_ids({"as_of": as_of}, row),
                    {f"evaluation:{CYCLE}": "evaluation_record"}
                    if expected else {},
                )


def price_metric(name="instrument_price", baseline=120.0):
    return {"name": name, "unit": "currency", "baseline_value": baseline}


class SyntheticJournal:
    """The records build_evaluation_payload reads, in journal order."""

    def __init__(self, *, status="wait", identity=None, instruction=None):
        self.status = status
        self.identity = identity or {
            "instrument": "vrt",
            "instrument_type": "equity",
            "strategy_family": "special_situations",
            "direction": "long",
            "thesis_key": "power",
        }
        self.instruction = instruction
        self.forecast_ids = []
        self.after = []

    def forecast(self, forecast_id, *, opportunity_id="opp-vrt",
                 metric=None, supersedes=None):
        self.forecast_ids.append(forecast_id)
        self.after.append({
            "record_id": f"forecast:{forecast_id}",
            "record_type": "forecast_registered",
            "caused_by": [RECEIPT],
            "payload": {
                "forecast_id": forecast_id,
                "cycle_id": CYCLE,
                "opportunity_id": opportunity_id,
                "supersedes_forecast_id": supersedes,
                "metric": metric or price_metric(),
            },
        })
        return self

    def opportunity(self, opportunity_id="opp-vrt", identity=None):
        self.after.insert(0, {
            "record_id": f"opportunity-event:{opportunity_id}",
            "record_type": "opportunity_event",
            "caused_by": [RECEIPT],
            "payload": {
                "cycle_id": CYCLE,
                "opportunity_id": opportunity_id,
                "identity": identity or self.identity,
            },
        })
        return self

    def create(self, instruction_id, instruction, *, recovered_from=None):
        payload = {
            "cycle_id": CYCLE,
            "operation": "recovered_create" if recovered_from else "create",
            "instruction": instruction,
            "instruction_id": instruction_id,
            "verified_present": True,
        }
        if recovered_from:
            payload["recovered_from_cycle"] = recovered_from
        self.after.append({
            "record_id": f"order-instruction:{CYCLE}:{instruction_id}",
            "record_type": "order_instruction_event",
            "caused_by": [RECEIPT],
            "payload": payload,
        })
        return self

    def records(self):
        output = {
            "decision_status": self.status,
            "forecast_assessment": {"forecast_ids": list(self.forecast_ids)},
        }
        if self.instruction is not None:
            output["instruction"] = self.instruction
        return [
            {
                "record_id": f"cycle-stage:{CYCLE}:decision",
                "record_type": "cycle_stage",
                "caused_by": [],
                "payload": {
                    "cycle_id": CYCLE, "stage_id": "decision",
                    "output": output,
                },
            },
            {
                "record_id": RECEIPT,
                "record_type": "cycle_receipt",
                "caused_by": [f"cycle-stage:{CYCLE}:decision"],
                "payload": {
                    "cycle_id": CYCLE,
                    "decision_status": self.status,
                    "completed_at": "2026-10-30T12:00:00+00:00",
                },
            },
            *copy.deepcopy(self.after),
        ]

    def payload(self):
        return build_evaluation_payload(self.records(), CYCLE)


class SimulationTests(unittest.TestCase):
    def assertSimulation(self, journal, expected):
        payload = journal.payload()
        self.assertEqual(payload["simulation"], expected)
        return payload

    def test_single_price_forecast_on_long_equity_is_shadow_eligible(self):
        payload = self.assertSimulation(
            SyntheticJournal().opportunity().forecast("f-price"),
            "shadow_eligible",
        )
        self.assertEqual(payload["shadow_forecast_id"], "f-price")
        self.assertEqual(payload["opportunity_id"], "opp-vrt")

    def test_short_direction_is_scalar(self):
        identity = dict(SyntheticJournal().identity, direction="short")
        self.assertSimulation(
            SyntheticJournal(identity=identity).opportunity()
            .forecast("f-price"),
            "shadow_eligible",
        )

    def test_superseded_price_forecast_is_excluded(self):
        payload = self.assertSimulation(
            SyntheticJournal().opportunity().forecast("f-old")
            .forecast("f-new", supersedes="f-old"),
            "shadow_eligible",
        )
        self.assertEqual(payload["forecast_ids"], ["f-old", "f-new"])
        self.assertEqual(payload["shadow_forecast_id"], "f-new")

    def test_no_single_subject(self):
        payload = self.assertSimulation(
            SyntheticJournal(status="blocked")
            .opportunity("opp-a").opportunity("opp-b")
            .forecast("f-a", opportunity_id="opp-a")
            .forecast("f-b", opportunity_id="opp-b"),
            "not_simulatable:no_single_subject",
        )
        self.assertEqual(payload["subject"], "cycle")
        self.assertEqual(payload["not_simulatable"], "no_single_subject")
        self.assertIsNone(payload["opportunity_id"])
        self.assertIsNone(payload["identity"])

    def test_blocked_status(self):
        self.assertSimulation(
            SyntheticJournal(status="blocked").opportunity()
            .forecast("f-price"),
            "not_simulatable:blocked_status",
        )

    def test_option_identity_is_an_option_expression(self):
        identity = dict(SyntheticJournal().identity, instrument_type="option")
        self.assertSimulation(
            SyntheticJournal(identity=identity).opportunity()
            .forecast("f-price"),
            "not_simulatable:option_expression",
        )

    def test_option_instruction_is_an_option_expression(self):
        call = {"symbol": "VRT", "contract_description": "VRT 20NOV26 200 CALL"}
        payload = self.assertSimulation(
            SyntheticJournal(status="recommended").opportunity()
            .forecast("f-price").create("ibkr-1", call),
            "not_simulatable:option_expression",
        )
        self.assertEqual(payload["instruction_ids"], ["ibkr-1"])

    def test_decision_option_instruction_is_an_option_expression(self):
        self.assertSimulation(
            SyntheticJournal(
                status="recommended",
                instruction={"symbol": "VRT", "sec_type": "OPT"},
            ).opportunity().forecast("f-price"),
            "not_simulatable:option_expression",
        )

    def test_hedge_direction_is_not_scalar(self):
        identity = dict(SyntheticJournal().identity, direction="hedge")
        self.assertSimulation(
            SyntheticJournal(identity=identity).opportunity()
            .forecast("f-price"),
            "not_simulatable:direction_not_scalar",
        )

    def test_no_price_forecast(self):
        cases = {
            "fundamental": price_metric(name="quarterly_revenue_musd"),
            "zero baseline": price_metric(baseline=0),
            "negative baseline": price_metric(baseline=-1.0),
        }
        for label, metric in cases.items():
            with self.subTest(label):
                self.assertSimulation(
                    SyntheticJournal().opportunity()
                    .forecast("f-one", metric=metric),
                    "not_simulatable:no_price_forecast",
                )

    def test_multiple_price_forecasts(self):
        self.assertSimulation(
            SyntheticJournal().opportunity().forecast("f-one")
            .forecast("f-two"),
            "not_simulatable:multiple_price_forecasts",
        )

    def test_only_this_cycles_creates_are_its_instructions(self):
        stock = {"symbol": "VRT", "contract_description": "VRT"}
        payload = SyntheticJournal(status="recommended").opportunity() \
            .forecast("f-price").create("ibkr-1", stock) \
            .create("ibkr-old", stock, recovered_from="cycle-older").payload()
        self.assertEqual(payload["instruction_ids"], ["ibkr-1"])
        self.assertEqual(payload["simulation"], "shadow_eligible")

    def test_existing_record_bounds_what_a_recheck_reads(self):
        journal = SyntheticJournal().opportunity().forecast("f-price")
        records = journal.records()
        frozen = build_evaluation_payload(records, CYCLE)
        records.append({
            "record_id": f"evaluation:{CYCLE}",
            "record_type": "evaluation_record",
            "caused_by": [RECEIPT],
            "payload": frozen,
        })
        later = SyntheticJournal().forecast(
            "f-backfill", supersedes="f-price").after
        records.extend(later)
        self.assertEqual(build_evaluation_payload(records, CYCLE), frozen)
        unbounded = [r for r in records if r["record_type"] != "evaluation_record"]
        self.assertEqual(
            build_evaluation_payload(unbounded, CYCLE)["simulation"],
            "not_simulatable:no_price_forecast",
        )

    def test_missing_receipt_refuses(self):
        with self.assertRaisesRegex(ValueError, "evaluation_record_receipt_missing"):
            build_evaluation_payload([], CYCLE)


class EvaluationSummaryTests(unittest.TestCase):
    def test_counts_and_last_ten_without_account_data(self):
        records = []
        for index in range(12):
            eligible = index % 3 == 0
            records.append({
                "record_id": f"evaluation:c{index}",
                "record_type": "evaluation_record",
                "payload": {
                    "cycle_id": f"c{index}",
                    "decision_status": "wait" if index % 2 else "researching",
                    "identity": {"instrument": "vrt"} if eligible else None,
                    "instruction_ids": ["ibkr-secret"],
                    "simulation": (
                        "shadow_eligible" if eligible
                        else "not_simulatable:no_single_subject"
                    ),
                },
            })
        summary = evaluation_summary(records)
        self.assertEqual(summary["total"], 12)
        self.assertEqual(summary["by_status"], {"researching": 6, "wait": 6})
        self.assertEqual(summary["by_simulation"], {
            "not_simulatable:no_single_subject": 8, "shadow_eligible": 4,
        })
        self.assertEqual(summary["not_shown"], 2)
        self.assertEqual(
            [row["cycle_id"] for row in summary["recent"]],
            [f"c{index}" for index in range(2, 12)],
        )
        self.assertEqual(summary["recent"][1], {
            "cycle_id": "c3", "status": "wait",
            "subject_instrument": "vrt", "simulation": "shadow_eligible",
        })
        self.assertNotIn("ibkr-secret", json.dumps(summary))


SHADOW = "f-price"
TARGET = "2026-11-02T20:00:00Z"
DEADLINE = "2026-11-03T20:00:00Z"
OUTCOME_ID = f"evaluation-outcome:{CYCLE}"


class OutcomeJournal:
    """A hash-chained journal holding only what outcome planning reads."""

    def __init__(self, test):
        temporary = tempfile.TemporaryDirectory(prefix="evaluation-outcomes-")
        test.addCleanup(temporary.cleanup)
        self.journal = AuditJournal(Path(temporary.name) / "journal.jsonl")

    def add(self, record_id, record_type, payload, caused_by=()):
        self.journal.append(
            record_id=record_id, record_type=record_type, agent="test",
            payload=payload, caused_by=list(caused_by),
        )
        return self

    def receipt(self, cycle_id, *, started_at, schema=4):
        return self.add(f"cycle-receipt:{cycle_id}", "cycle_receipt", {
            "cycle_id": cycle_id,
            "host_input_schema_version": schema,
            "started_at": started_at,
        })

    def finalize(self, cycle_id):
        return self.add(
            f"cycle-finalization:{cycle_id}", "cycle_finalization",
            {"cycle_id": cycle_id}, [f"cycle-receipt:{cycle_id}"],
        )

    def cycle(self, cycle_id, *, started_at, schema=4, finalized=True):
        self.receipt(cycle_id, started_at=started_at, schema=schema)
        return self.finalize(cycle_id) if finalized else self

    def evaluated(self, *, direction="long", status="recommended",
                  simulation="shadow_eligible", finalized=True,
                  started_at="2026-11-01T10:00:00Z"):
        self.receipt(CYCLE, started_at=started_at)
        self.add(f"forecast:{SHADOW}", "forecast_registered", {
            "forecast_id": SHADOW,
            "cycle_id": CYCLE,
            "opportunity_id": "opp-vrt",
            "metric": price_metric(),
            "horizon": {
                "target_at": TARGET, "observation_window_seconds": 86400,
            },
            "expectation": {"kind": "direction", "direction": "up"},
            "confidence_probability": 0.6,
        }, [RECEIPT])
        self.add(f"evaluation:{CYCLE}", "evaluation_record", {
            "cycle_id": CYCLE,
            "decision_status": status,
            "identity": {"instrument": "vrt", "direction": direction},
            "simulation": simulation,
            "shadow_forecast_id": (
                SHADOW if simulation == "shadow_eligible" else None),
        }, [RECEIPT])
        return self.finalize(CYCLE) if finalized else self

    def measure(self, value, *, invalidated=False, cycle_id="cycle-measure",
                finalized=True):
        self.receipt(cycle_id, started_at="2026-11-03T09:00:00Z")
        self.add(f"forecast-outcome:{SHADOW}", "forecast_outcome", {
            "schema_version": 1,
            "cycle_id": cycle_id,
            "forecast_id": SHADOW,
            "observed_at": "2026-11-03T10:00:00Z",
            "observed_value": value,
            "baseline_value": 120.0,
            "resolved_outcome": int(value > 120.0),
            "confidence_probability": 0.6,
            "invalidated": invalidated,
            "invalidation_reason": "Thesis broke." if invalidated else None,
        }, [f"cycle-receipt:{cycle_id}", f"forecast:{SHADOW}"])
        return self.finalize(cycle_id) if finalized else self

    def records(self):
        return self.journal.read()

    def persist(self):
        return persist_evaluation_outcomes(self.journal)

    def outcomes(self):
        return [
            r for r in self.records() if r["record_type"] == "evaluation_outcome"
        ]


class EvaluationOutcomeTests(unittest.TestCase):
    def test_long_return_references_the_forecast_outcome(self):
        journal = OutcomeJournal(self).evaluated().measure(132.0)
        report = journal.persist()
        self.assertEqual(report["created"], [OUTCOME_ID])
        [record] = journal.outcomes()
        self.assertEqual(record["caused_by"], [
            f"evaluation:{CYCLE}", f"forecast-outcome:{SHADOW}",
        ])
        payload = copy.deepcopy(record["payload"])
        self.assertAlmostEqual(payload.pop("shadow_return"), 0.1)
        self.assertEqual(payload, {
            "schema_version": 1,
            "evaluation_id": f"evaluation:{CYCLE}",
            "cycle_id": CYCLE,
            "stance_label": "recommended",
            "shadow_forecast_id": SHADOW,
            "outcome": "measured",
            "forecast_outcome_id": f"forecast-outcome:{SHADOW}",
            "invalidated": False,
            "observation_deadline": None,
            "witness_cycle_id": None,
        })

    def test_short_sign_is_flipped(self):
        cases = {132.0: -0.1, 108.0: 0.1, 120.0: 0.0}
        for value, expected in cases.items():
            with self.subTest(value=value):
                journal = OutcomeJournal(self).evaluated(
                    direction="short", status="wait").measure(value)
                journal.persist()
                [record] = journal.outcomes()
                self.assertAlmostEqual(
                    record["payload"]["shadow_return"], expected)
                self.assertEqual(record["payload"]["stance_label"], "wait")
        flat = evaluation_summary(journal.records())["shadow_outcomes"]
        self.assertEqual(
            json.dumps(flat["recent"][0]["shadow_return_pct"]), "0.0")

    def test_invalidated_measurement_is_still_recorded(self):
        journal = OutcomeJournal(self).evaluated().measure(
            108.0, invalidated=True)
        journal.persist()
        [record] = journal.outcomes()
        self.assertEqual(record["payload"]["outcome"], "measured")
        self.assertIs(record["payload"]["invalidated"], True)
        self.assertAlmostEqual(record["payload"]["shadow_return"], -0.1)

    def test_rerun_is_idempotent(self):
        journal = OutcomeJournal(self).evaluated().measure(132.0)
        journal.persist()
        count = len(journal.records())
        self.assertEqual(journal.persist(), {
            "created": [], "late_measurements": [], "conflicts": [],
        })
        self.assertEqual(len(journal.records()), count)

    def test_only_shadow_eligible_records_get_an_outcome(self):
        journal = OutcomeJournal(self).evaluated(
            simulation="not_simulatable:no_price_forecast").measure(132.0)
        self.assertEqual(journal.persist()["created"], [])
        journal.cycle("cycle-after", started_at="2026-11-04T09:00:00Z")
        self.assertEqual(journal.persist()["created"], [])
        self.assertEqual(journal.outcomes(), [])

    def test_waits_until_both_cycles_are_finalized(self):
        journal = OutcomeJournal(self).evaluated(finalized=False)
        journal.measure(132.0, finalized=False)
        self.assertEqual(journal.persist()["created"], [])
        journal.finalize(CYCLE)
        self.assertEqual(journal.persist()["created"], [])
        journal.finalize("cycle-measure")
        self.assertEqual(journal.persist()["created"], [OUTCOME_ID])

    def test_overdue_forecast_becomes_unmeasured_once_no_cycle_can_measure(self):
        journal = OutcomeJournal(self).evaluated()
        # Not witnesses: admitted inside the window, focused work, not yet
        # finalized.
        journal.cycle("cycle-straddle", started_at="2026-11-03T19:00:00Z")
        journal.cycle(
            "cycle-focused", started_at="2026-11-04T08:00:00Z", schema=5)
        journal.cycle(
            "cycle-stuck", started_at="2026-11-04T08:30:00Z", finalized=False)
        self.assertEqual(journal.persist()["created"], [])

        journal.cycle("cycle-after", started_at="2026-11-04T09:00:00Z")
        self.assertEqual(journal.persist()["created"], [OUTCOME_ID])
        [record] = journal.outcomes()
        self.assertEqual(record["caused_by"], [
            f"evaluation:{CYCLE}", f"forecast:{SHADOW}",
            "cycle-receipt:cycle-after",
        ])
        self.assertEqual(record["payload"], {
            "schema_version": 1,
            "evaluation_id": f"evaluation:{CYCLE}",
            "cycle_id": CYCLE,
            "stance_label": "recommended",
            "shadow_forecast_id": SHADOW,
            "outcome": "unmeasured",
            "forecast_outcome_id": None,
            "shadow_return": None,
            "invalidated": None,
            "observation_deadline": DEADLINE,
            "witness_cycle_id": "cycle-after",
        })

        # An earlier receipt finalized later is a new witness, same claim.
        journal.finalize("cycle-stuck")
        self.assertEqual(journal.persist(), {
            "created": [], "late_measurements": [], "conflicts": [],
        })

        # A late measurement never rewrites the immutable record.
        journal.measure(132.0, cycle_id="cycle-late")
        count = len(journal.records())
        self.assertEqual(journal.persist()["late_measurements"], [OUTCOME_ID])
        self.assertEqual(len(journal.records()), count)
        self.assertEqual(journal.outcomes(), [record])
        shadow = evaluation_summary(journal.records())["shadow_outcomes"]
        self.assertEqual(shadow["by_outcome"], {"unmeasured": 1})
        self.assertEqual(shadow["late_measurement_count"], 1)

    def test_the_deciding_cycle_never_witnesses_its_own_forecast(self):
        journal = OutcomeJournal(self).evaluated(
            started_at="2026-11-05T00:00:00Z")
        self.assertEqual(journal.persist()["created"], [])
        journal.cycle("cycle-after", started_at="2026-11-05T01:00:00Z")
        self.assertEqual(journal.persist()["created"], [OUTCOME_ID])

    def test_a_different_existing_record_is_a_conflict_not_a_rewrite(self):
        journal = OutcomeJournal(self).evaluated().measure(132.0)
        journal.add(OUTCOME_ID, "evaluation_outcome", {
            "outcome": "measured", "shadow_return": 0.5,
        }, [f"evaluation:{CYCLE}"])
        count = len(journal.records())
        self.assertEqual(journal.persist()["conflicts"], [OUTCOME_ID])
        self.assertEqual(len(journal.records()), count)


class ShadowOutcomeSummaryTests(unittest.TestCase):
    def test_counts_and_last_ten_rounded_to_a_tenth_of_a_percent(self):
        records = []
        for index in range(12):
            cycle_id = f"c{index}"
            records.append({
                "record_id": f"evaluation:{cycle_id}",
                "record_type": "evaluation_record",
                "payload": {
                    "cycle_id": cycle_id,
                    "decision_status": "wait",
                    "identity": {"instrument": f"t{index}"},
                    "instruction_ids": ["ibkr-secret"],
                    "simulation": "shadow_eligible",
                },
            })
            if index == 11:
                continue  # still pending
            measured = index % 4 != 0
            records.append({
                "record_id": f"evaluation-outcome:{cycle_id}",
                "record_type": "evaluation_outcome",
                "payload": {
                    "cycle_id": cycle_id,
                    "stance_label": "wait",
                    "shadow_forecast_id": f"f{index}",
                    "outcome": "measured" if measured else "unmeasured",
                    "shadow_return": 1 / 12 if measured else None,
                    "invalidated": (index == 5) if measured else None,
                },
            })
        shadow = evaluation_summary(records)["shadow_outcomes"]
        self.assertEqual(shadow["total"], 11)
        self.assertEqual(
            shadow["by_outcome"], {"measured": 8, "unmeasured": 3})
        self.assertEqual(shadow["invalidated_count"], 1)
        self.assertEqual(shadow["pending_count"], 1)
        self.assertEqual(shadow["late_measurement_count"], 0)
        self.assertEqual(shadow["not_shown"], 1)
        self.assertEqual(
            [row["cycle_id"] for row in shadow["recent"]],
            [f"c{index}" for index in range(1, 11)],
        )
        self.assertEqual(shadow["recent"][4], {
            "cycle_id": "c5", "instrument": "t5", "status": "wait",
            "outcome": "measured", "shadow_return_pct": 8.3,
            "invalidated": True,
        })
        self.assertIsNone(shadow["recent"][7]["shadow_return_pct"])
        self.assertNotIn("ibkr-secret", json.dumps(shadow))


class DecisionCardEvaluationIdTests(unittest.TestCase):
    def test_cards_list_the_evaluation_ids_of_their_cycles(self):
        cards = build_decision_cards([
            cycle_receipt("cycle-a"),
            opportunity_event("cycle-a", "opportunity-hood-1"),
            decision_stage("cycle-a", opportunity_id="opportunity-hood-1"),
            cycle_receipt("cycle-b"),
            opportunity_event("cycle-b", "opportunity-hood-1"),
            decision_stage("cycle-b", opportunity_id="opportunity-hood-1"),
            {
                "record_id": "evaluation:cycle-b",
                "record_type": "evaluation_record",
                "payload": {"cycle_id": "cycle-b"},
            },
            cycle_receipt("cycle-c"),
            decision_stage("cycle-c"),
            {
                "record_id": "evaluation:cycle-c",
                "record_type": "evaluation_record",
                "payload": {"cycle_id": "cycle-c"},
            },
        ])
        card = card_by_id(cards, "card:opportunity:opportunity-hood-1")
        self.assertEqual(card["decision_count"], 2)
        self.assertEqual(card["evaluation_ids"], ["evaluation:cycle-b"])
        self.assertEqual(
            card_by_id(cards, "card:cycle:cycle-c")["evaluation_ids"],
            ["evaluation:cycle-c"],
        )
        self.assertEqual(
            card_by_id(cards, "card:cycle:cycle-c")["decision_count"], 1)


if __name__ == "__main__":
    unittest.main()
