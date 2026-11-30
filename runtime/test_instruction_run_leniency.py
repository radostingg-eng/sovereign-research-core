"""Admission leniency for verified instruction runs (docs/INSTRUCTION_RUNS.md).

After INSTRUCTION_RUN_LENIENCY_EFFECTIVE_AT a recommended cycle whose create
a later get in the same candidate lists is not refused for agenda
selection, host-inserted stages, Market Scout or the sign of a ROLL credit:
those become admission warnings. Before the cutover, without a verified
create, with a missing core stage or with a privacy problem it still
refuses. These tests run the real staging (and execution) path.
"""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from .admission_policy import admit_with_quarantine, classify_error
from .audit_store import AuditJournal
from .instruction_run_leniency import (
    INSTRUCTION_RUN_LENIENCY_EFFECTIVE_AT,
    instruction_run_leniency_applies,
    roll_credit_limit_price,
)
from .run_host_cycle import run_one, validate_input
from .semantic_candidate import CORE_STAGE_GRAPH, build_semantic_candidate
from .staged_intake import process_staging
from . import test_semantic_candidate as fixtures

CUTOVER_PATCH = (
    "runtime.instruction_run_leniency.INSTRUCTION_RUN_LENIENCY_EFFECTIVE_AT"
)
# Before every fixture's as_of (2026-09-17), so the leniency applies.
PAST = "2026-09-01T00:00:00Z"
CYCLE_ID = "cycle-instruction-run"
COMBO = "0;;;111@EUREX/1,222@EUREX/-1"
SAVED = {
    "id": "501", "contract_id_ex": COMBO, "side": "BUY", "quantity": 1,
    "order_type": "LIMIT", "limit_price": -0.5, "tif": "DAY", "symbol": "QWK",
}
LENIENCY = "instruction_run_leniency:"


def instruction_run(*, limit_price=0.5, verified=True):
    """The fixture full cycle as a roll run that staged one IBKR combo."""
    value = fixtures.semantic_candidate()
    value["cycle_id"] = CYCLE_ID
    value["order_instructions"] = [deepcopy(SAVED)]
    value["snapshot"]["order_instructions"] = [deepcopy(SAVED)]
    for row in value["evidence_calls"]:
        if row["producer"] == "saved_instructions":
            row["call"]["result"] = {"order_instructions": [deepcopy(SAVED)]}
    create = {
        "operation": "create",
        "tool": "Interactive Brokers (IBKR)",
        "action": "create_order_instruction",
        "request": {
            "contract_id_ex": COMBO, "side": "BUY", "quantity": 1,
            "order_type": "LIMIT", "limit_price": -0.5,
            "time_in_force": "DAY",
        },
        "result": {"id": "501"},
        "instruction_id": "501",
    }
    get = {
        "operation": "get",
        "tool": "Interactive Brokers (IBKR)",
        "action": "get_order_instructions",
        "request": {},
        "result": {"instructions": [deepcopy(SAVED)]},
    }
    # Unverified: the only get ran before the create, so nothing read the
    # created instruction back.
    value["order_instruction_activity"] = (
        [create, get] if verified else [get, create]
    )
    value["decision"].update({
        "status": "recommended",
        "rationale": "Roll the short put down and out for a credit.",
        "instruction_staged": True,
        "ibkr_instruction_id": "501",
        "instruction": {
            "action": "ROLL",
            "symbol": "QWK",
            "side": "BUY",
            "contract_id_ex": COMBO,
            "contract_description": (
                "Buy to close QWK Dec 48 PUT; sell to open QWK Jun 47 PUT"
            ),
            "quantity": 1,
            "order_type": "LIMIT",
            "limit_price": limit_price,
            "time_in_force": "DAY",
            "rationale_one_line": "Improve the strike for a 0.50 credit.",
            "review_condition": "Refresh both leg quotes before transmitting.",
            "rollback_condition": "Withdraw if the roll becomes a debit.",
            "legs": [
                {"action": "BUY_TO_CLOSE", "side": "BUY",
                 "contract_id_ex": "111@EUREX", "quantity": 1,
                 "limit_price": 8.55},
                {"action": "SELL_TO_OPEN", "side": "SELL",
                 "contract_id_ex": "222@EUREX", "quantity": 1,
                 "limit_price": 9.05},
            ],
        },
    })
    return value


def selected_id(value):
    return next(
        row["candidate_id"] for row in value["research_agenda"]["candidates"]
        if row.get("selected") is True
    )


def without_selection(value):
    for row in value["research_agenda"]["candidates"]:
        row["selected"] = False
    return value


def selecting_a_core_stage(value):
    """qwkroll3: the agenda selected the decision stage as its specialist,
    so the builder inserted a second decision stage."""
    old = selected_id(value)
    for row in value["research_agenda"]["candidates"]:
        if row["candidate_id"] == old:
            row["candidate_id"] = "decision"
    for row in value["research"]:
        row["specialist_stage_id"] = "decision"
    return value


def leniency_warnings(warnings):
    return sorted(w for w in warnings if w.startswith(LENIENCY))


def leniency_actions(rows):
    return [
        (row["code"], row["action"]) for row in rows
        if LENIENCY in row["action"]
    ]


class GateTests(unittest.TestCase):
    def test_gate_is_strictly_after_the_cycles_own_as_of(self):
        self.assertEqual(
            INSTRUCTION_RUN_LENIENCY_EFFECTIVE_AT, "2026-10-29T00:00:00Z",
        )
        value = instruction_run()
        for as_of, expected in (
            ("2026-10-29T00:00:00Z", False),
            ("2026-10-29T00:00:01Z", True),
            ("2026-10-29T00:00:01", False),
            ("not a time", False),
        ):
            with self.subTest(as_of=as_of):
                self.assertIs(instruction_run_leniency_applies(
                    dict(value, as_of=as_of),
                ), expected)
        self.assertFalse(instruction_run_leniency_applies(value))
        with patch(CUTOVER_PATCH, PAST):
            self.assertTrue(instruction_run_leniency_applies(value))

    def test_needs_a_recommendation_and_a_create_a_later_get_lists(self):
        with patch(CUTOVER_PATCH, PAST):
            self.assertFalse(instruction_run_leniency_applies(
                instruction_run(verified=False),
            ))
            waiting = instruction_run()
            waiting["decision"]["status"] = "wait"
            self.assertFalse(instruction_run_leniency_applies(waiting))
            other = instruction_run()
            other["order_instruction_activity"][1]["result"] = {
                "instructions": [dict(SAVED, id="999")],
            }
            self.assertFalse(instruction_run_leniency_applies(other))
            # qqyroll4: the create result is null, its row names the id.
            null_result = instruction_run()
            null_result["order_instruction_activity"][0]["result"] = None
            self.assertTrue(instruction_run_leniency_applies(null_result))


class AdmissionTests(unittest.TestCase):
    """process_staging: probe, best-effort build and validate admission."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="instruction-run-")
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
        (self.root / "audit").mkdir()
        self.journal = AuditJournal(self.root / "audit" / "host-cycle.jsonl")

    def stage(self, value):
        name = f"{value['cycle_id']}.semantic.json"
        (self.staging / name).write_text(
            json.dumps(value, indent=2) + "\n", encoding="utf-8",
        )
        return process_staging(
            self.staging, self.inputs, records=self.journal.read(),
        )

    def accepted(self, value):
        promoted, refused = self.stage(value)
        self.assertEqual(refused, [], refused and refused[0]["reason"])
        canonical = json.loads(
            (self.inputs / promoted[0]).read_text(encoding="utf-8"),
        )
        return canonical, canonical.get("staging_admission") or {}

    def refused(self, value, *fragments):
        promoted, refused = self.stage(value)
        self.assertEqual(promoted, [])
        self.assertEqual(len(refused), 1)
        for fragment in fragments:
            self.assertIn(fragment, refused[0]["reason"])
        return refused[0]["reason"]

    def execute(self, name):
        with patch("runtime.integrity.AUDIT_DIR", self.root / "audit"):
            return run_one(
                self.inputs / name, self.journal,
                executor_origin="local_primary",
            )

    def stage_plan(self, canonical):
        return [
            (row["stage_id"], row["depends_on"])
            for row in canonical["cognitive_stages"]
        ]

    def core_plan(self):
        return [
            (stage_id, list(dependencies) or [])
            if stage_id != "evidence_arbitration"
            else (stage_id, ["memory_retrieval"])
            for stage_id, _phase, dependencies in CORE_STAGE_GRAPH
        ]

    # -- the clean instruction run is unaffected ------------------------------

    def test_a_clean_instruction_run_builds_the_same_bytes_either_side(self):
        value = instruction_run()
        before = build_semantic_candidate(value, filename="x.semantic.json")
        with patch(CUTOVER_PATCH, PAST):
            after = build_semantic_candidate(value, filename="x.semantic.json")
        self.assertEqual(before.canonical_bytes, after.canonical_bytes)
        self.assertEqual(before.admission_warnings, after.admission_warnings)
        canonical, admission = self.accepted(value)
        self.assertEqual(leniency_warnings(
            admission.get("quality_warnings") or (),
        ), [])

    # -- research_agenda selection --------------------------------------------

    def test_no_selected_specialist_is_a_warning_after_the_cutover(self):
        with patch(CUTOVER_PATCH, PAST):
            canonical, admission = self.accepted(
                without_selection(instruction_run()),
            )
        self.assertEqual(leniency_warnings(admission["quality_warnings"]), [
            "instruction_run_leniency:semantic_selected_specialist_required|"
            "/research_agenda/candidates",
        ])
        self.assertEqual(leniency_actions(admission["quarantine"]), [(
            "semantic_selected_specialist_required",
            "dropped:instruction_run_leniency:no_specialist_stage",
        )])
        self.assertEqual(self.stage_plan(canonical), self.core_plan())
        self.assertIn("research_agenda_invalid:selected", admission["quality_warnings"])

    def test_no_selected_specialist_still_refuses_before_the_cutover(self):
        self.refused(
            without_selection(instruction_run()),
            "semantic_selected_specialist_required|/research_agenda/candidates",
        )

    def test_the_last_selected_specialist_without_output_is_deselected(self):
        value = instruction_run()
        del value["stage_outputs"][selected_id(value)]
        self.refused(deepcopy(value), "semantic_stage_output_missing")
        with patch(CUTOVER_PATCH, PAST):
            canonical, admission = self.accepted(value)
        self.assertEqual(leniency_warnings(admission["quality_warnings"]), [
            "instruction_run_leniency:semantic_selected_specialist_required|"
            "/research_agenda/candidates",
            "instruction_run_leniency:semantic_stage_output_missing|"
            "/stage_outputs/macro_specialist",
        ])
        self.assertIn((
            "semantic_stage_output_missing",
            "dropped:instruction_run_leniency:"
            "research_agenda.candidates[0].selected=False",
        ), leniency_actions(admission["quarantine"]))
        self.assertEqual(self.stage_plan(canonical), self.core_plan())

    # -- stage plan from a host-inserted stage --------------------------------

    def test_an_inserted_core_stage_is_dropped_and_the_graph_rebuilt(self):
        with patch(CUTOVER_PATCH, PAST):
            canonical, admission = self.accepted(
                selecting_a_core_stage(instruction_run()),
            )
        for code in (
            "cognitive_plan:cyclic_dependency",
            "cognitive_plan:duplicate_job:decision",
            "duplicate_cognitive_stage_id",
            "evidence_arbitration_dependencies_mismatch:"
            "expected=memory_retrieval:actual=decision",
        ):
            self.assertIn(code, admission["quality_warnings"])
        self.assertEqual(leniency_actions(admission["quarantine"]), [
            ("cognitive_plan", "dropped:instruction_run_leniency:"
             "cognitive_stages[4](decision)+core_stage_graph"),
            ("cognitive_plan",
             "dropped:instruction_run_leniency:core_stage_graph"),
            ("duplicate_cognitive_stage_id",
             "dropped:instruction_run_leniency:core_stage_graph"),
            ("evidence_arbitration_dependencies_mismatch",
             "dropped:instruction_run_leniency:core_stage_graph"),
        ])
        self.assertEqual(self.stage_plan(canonical), self.core_plan())
        decision = next(
            row for row in canonical["cognitive_stages"]
            if row["stage_id"] == "decision"
        )
        self.assertEqual(decision["phase"], "decision")
        self.assertEqual(decision["output"]["decision_status"], "recommended")
        receipt = self.execute(
            next(path.name for path in self.inputs.glob("cycle-*.json")),
        )
        self.assertEqual(receipt["status"], "completed")
        self.assertEqual(
            [stage["stage_id"] for stage in receipt["stages"]],
            [stage_id for stage_id, _deps in self.core_plan()],
        )
        self.assertIn(
            "cognitive_plan:cyclic_dependency", receipt["admission_warnings"],
        )

    def test_an_inserted_core_stage_still_refuses_before_the_cutover(self):
        self.refused(
            selecting_a_core_stage(instruction_run()),
            "cognitive_plan:cyclic_dependency",
            "duplicate_cognitive_stage_id",
        )

    def test_an_inserted_chained_stage_is_dropped_by_admission(self):
        """A canonical plan with a host-inserted stage chained into the core
        order: not isolated, not required, and a core stage depends on it."""
        canonical = build_semantic_candidate(
            instruction_run(), filename="x.semantic.json",
        ).canonical
        stages = canonical["cognitive_stages"]
        inserted = deepcopy(next(
            row for row in stages if row["stage_id"] == "counterfactual"
        ))
        inserted.update({
            "stage_id": "host_extra", "phase": "gate", "required": False,
            "depends_on": ["portfolio_fit"],
        })
        stages.insert(7, inserted)
        next(
            row for row in stages if row["stage_id"] == "counterfactual"
        )["depends_on"] = ["host_extra"]

        def validate(candidate):
            return validate_input(
                candidate, "cycle-instruction-run.json",
                records=[], input_dir=self.inputs, require_full_schema=True,
            )

        codes = (
            "full_cycle_specialist_not_isolated:host_extra:"
            "depends_on_must_be_memory_retrieval",
            "full_cycle_specialist_not_required:host_extra",
        )
        before = admit_with_quarantine(canonical, canonical, validate=validate)
        for code in codes:
            self.assertIn(code, before.integrity_errors)
        with patch(CUTOVER_PATCH, PAST):
            after = admit_with_quarantine(
                canonical, canonical, validate=validate,
            )
        self.assertEqual(after.integrity_errors, [])
        for code in codes:
            self.assertIn(code, after.quality_warnings)
        self.assertIn((
            "evidence_arbitration_dependencies_mismatch",
            "dropped:instruction_run_leniency:"
            "cognitive_stages[7](host_extra)+core_stage_graph",
        ), leniency_actions(after.quarantine_actions))
        self.assertEqual(
            [row["stage_id"] for row in after.data["cognitive_stages"]],
            [row["stage_id"] for row in stages if row["stage_id"] != "host_extra"],
        )
        self.assertEqual(
            next(
                row for row in after.data["cognitive_stages"]
                if row["stage_id"] == "counterfactual"
            )["depends_on"],
            ["portfolio_fit"],
        )

    def test_a_missing_core_stage_output_still_refuses(self):
        value = selecting_a_core_stage(instruction_run())
        del value["stage_outputs"]["governance_review"]
        with patch(CUTOVER_PATCH, PAST):
            self.refused(
                value,
                "semantic_stage_output_missing|/stage_outputs/governance_review",
            )
            canonical = build_semantic_candidate(
                selecting_a_core_stage(instruction_run()),
                filename="x.semantic.json",
            ).canonical
            canonical["cognitive_stages"] = [
                row for row in canonical["cognitive_stages"]
                if row["stage_id"] != "governance_review"
            ]
            self.assertEqual(
                classify_error("cognitive_plan:cyclic_dependency", canonical),
                "integrity",
            )

    # -- ROLL credit sign ------------------------------------------------------

    def test_a_negative_roll_credit_is_normalized_after_the_cutover(self):
        with patch(CUTOVER_PATCH, PAST):
            canonical, admission = self.accepted(
                instruction_run(limit_price=-0.5),
            )
        self.assertIn(
            "recommended_instruction_limit_price_invalid",
            admission["quality_warnings"],
        )
        self.assertEqual(leniency_actions(admission["quarantine"]), [(
            "recommended_instruction_limit_price_invalid",
            "dropped:instruction_run_leniency:"
            "decision.instruction.limit_price=0.5",
        )])
        self.assertEqual(canonical["decision"]["instruction"]["limit_price"], 0.5)
        # The IBKR copies keep IBKR's sign.
        self.assertEqual(canonical["order_instructions"][0]["limit_price"], -0.5)

    def test_a_negative_roll_credit_still_refuses_before_the_cutover(self):
        self.refused(
            instruction_run(limit_price=-0.5),
            "recommended_instruction_limit_price_invalid",
        )

    def test_a_negative_limit_is_not_normalized_when_the_legs_are_a_debit(self):
        value = instruction_run(limit_price=-0.5)
        value["decision"]["instruction"]["legs"][1]["limit_price"] = 8.0
        with patch(CUTOVER_PATCH, PAST):
            self.assertIsNone(roll_credit_limit_price(value))
            self.refused(value, "recommended_instruction_limit_price_invalid")

    # -- Market Scout ----------------------------------------------------------

    def test_an_unrepairable_scout_report_is_defaulted_after_the_cutover(self):
        value = instruction_run()
        calls = value["market_scout_report"]["tool_calls"]
        value["market_scout_report"]["tool_calls"] = {"scan": calls[0]}
        self.refused(deepcopy(value), "/market_scout_report/tool_calls/0")
        with patch(CUTOVER_PATCH, PAST):
            canonical, admission = self.accepted(value)
        self.assertEqual(leniency_warnings(admission["quality_warnings"]), [
            "instruction_run_leniency:semantic_tool_call_object|"
            "/market_scout_report/tool_calls/0",
        ])
        scout = next(
            row["output"] for row in canonical["cognitive_stages"]
            if row["stage_id"] == "market_scout"
        )
        self.assertEqual(
            scout["market_scout_report"], {"tool_calls": [], "candidates": []},
        )

    # -- still refused after the cutover ---------------------------------------

    def test_without_a_verified_create_nothing_is_downgraded(self):
        with patch(CUTOVER_PATCH, PAST):
            self.refused(
                without_selection(instruction_run(verified=False)),
                "semantic_selected_specialist_required",
            )
            self.refused(
                selecting_a_core_stage(instruction_run(verified=False)),
                "cognitive_plan:cyclic_dependency",
            )
            self.refused(
                instruction_run(limit_price=-0.5, verified=False),
                "recommended_instruction_limit_price_invalid",
            )

    def test_a_privacy_failure_still_refuses(self):
        value = without_selection(instruction_run())
        call = value["research"][0]["tool_calls"][0]
        call["arguments"] = {"api_key": "sk-abcdefghijklmnop"}
        call["capture_origin"] = "direct_connector_response"
        call["result"] = {"ok": True}
        with patch(CUTOVER_PATCH, PAST):
            self.refused(value, "credential")

    def test_flat_account_evidence_still_refuses(self):
        value = without_selection(instruction_run())
        row = next(
            row for row in value["evidence_calls"]
            if row["producer"] == "portfolio"
        )
        value["evidence_calls"][value["evidence_calls"].index(row)] = {
            **row["call"], "kind": "portfolio_attestation",
            "capture_origin": "host_attestation",
        }
        with patch(CUTOVER_PATCH, PAST):
            self.refused(value, "evidence_producer_missing:portfolio")


if __name__ == "__main__":
    unittest.main()
