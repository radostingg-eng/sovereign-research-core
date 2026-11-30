"""Protocol v2 slice 2: research_agenda and allocation_plan are optional.

docs/PROTOCOL_V2.md. After RESEARCH_AGENDA_OPTIONAL_EFFECTIVE_AT a full
cycle may omit the agenda and its allocation plan, research rows need no
specialist binding, and FEEDBACK accounting derives from what the cycle
worked on. Present sections are validated as before and pre-cutover cycles
keep today's rules.
"""
from datetime import datetime, timezone
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from .admission_policy import admit_with_quarantine
from .audit_store import AuditJournal
from .engine import canonical_json, make_record
from .market_scout import derived_market_scout_usage, market_scout_summary
from .next_candidate_template import build_next_candidate_template
from .opportunity_ledger import opportunity_ledger_summary
from .research_agenda_cutover import (
    PROTOCOL_V2_SLICE2_TEMPLATE_ENV,
    research_agenda_absent,
    research_agenda_optional,
    research_agenda_template_retired,
)
from .research_allocation import validate_research_allocation
from .run_host_cycle import run_one, validate_full_cycle_stages
from .semantic_candidate import CORE_STAGE_IDS
from .staged_intake import process_staging
from .strategy_coverage import research_agenda_summary
from . import test_semantic_candidate as fixtures
from .test_run_host_cycle import full_cycle_input

CUTOVER_PATCH = (
    "runtime.research_agenda_cutover.RESEARCH_AGENDA_OPTIONAL_EFFECTIVE_AT"
)
# Before every fixture's as_of (2026-09-16/17), so the slice 2 rules apply.
PAST = "2026-09-01T00:00:00Z"
AGENDA_WARNINGS = (
    "research_agenda_", "research_allocation_", "research_binding_",
    "research_direction_", "opportunity_agenda_", "market_scout_agenda_",
)


def agenda_warnings(receipt):
    return [
        warning for warning in receipt.get("admission_warnings") or ()
        if warning.startswith(AGENDA_WARNINGS)
    ]


def director(data):
    return next(
        row for row in data["cognitive_stages"]
        if row["stage_id"] == "research_director"
    )


def without_agenda(data):
    data = copy.deepcopy(data)
    del director(data)["output"]["research_agenda"]
    return data


class CutoverGateTests(unittest.TestCase):
    def test_gate_is_strictly_after_the_effective_as_of(self):
        self.assertFalse(research_agenda_optional({"as_of": "2026-10-30T00:00:00Z"}))
        self.assertTrue(research_agenda_optional({"as_of": "2026-10-30T00:00:01Z"}))
        self.assertFalse(research_agenda_optional({"as_of": "2026-10-29T23:00:00Z"}))
        # snapshot.as_of is authoritative, like every other as_of gate.
        self.assertFalse(research_agenda_optional({
            "as_of": "2026-11-01T00:00:00Z",
            "snapshot": {"as_of": "2026-10-29T00:00:00Z"},
        }))
        for value in (None, "", "not a time", "2026-11-01T00:00:00"):
            self.assertFalse(research_agenda_optional({"as_of": value}), value)
        with patch(CUTOVER_PATCH, PAST):
            self.assertTrue(research_agenda_optional({"as_of": "2026-09-16T14:00:00Z"}))

    def test_absent_means_missing_null_or_empty_and_not_carried(self):
        base = {"as_of": "2026-09-16T14:00:00Z"}
        self.assertFalse(research_agenda_absent(base))
        with patch(CUTOVER_PATCH, PAST):
            for agenda in (None, {}):
                self.assertTrue(research_agenda_absent(
                    dict(base, research_agenda=agenda),
                ))
            self.assertTrue(research_agenda_absent(base))
            self.assertFalse(research_agenda_absent(
                dict(base, research_agenda={"candidates": []}),
            ))
            self.assertFalse(research_agenda_absent(
                dict(base, unchanged_from_prior=["research_agenda"]),
            ))

    def test_template_switch_needs_operator_switch_and_cutover(self):
        after = datetime(2026, 10, 30, 1, tzinfo=timezone.utc)
        before = datetime(2026, 10, 29, 23, tzinfo=timezone.utc)
        on = {PROTOCOL_V2_SLICE2_TEMPLATE_ENV: "1"}
        self.assertTrue(research_agenda_template_retired(after, environ=on))
        self.assertFalse(research_agenda_template_retired(before, environ=on))
        self.assertFalse(research_agenda_template_retired(after, environ={}))
        self.assertFalse(research_agenda_template_retired(
            after, environ={PROTOCOL_V2_SLICE2_TEMPLATE_ENV: "0"},
        ))


class StageValidationTests(unittest.TestCase):
    def test_absent_agenda_warns_only_before_the_cutover(self):
        data = without_agenda(full_cycle_input())
        self.assertIn(
            "research_agenda_invalid:missing", validate_full_cycle_stages(data),
        )
        with patch(CUTOVER_PATCH, PAST):
            errors = validate_full_cycle_stages(data)
        self.assertFalse([e for e in errors if e.startswith(AGENDA_WARNINGS)], errors)

    def test_binding_is_relaxed_only_after_the_cutover(self):
        data = full_cycle_input(research=[
            {"question": "Unbound?", "finding": "f"},
            {"question": "To the decision?", "finding": "f",
             "specialist_stage_id": "decision"},
            {"question": "Selected?", "finding": "f",
             "specialist_stage_id": "macro_specialist"},
            {"question": "Unknown?", "finding": "f",
             "specialist_stage_id": "ghost_specialist"},
        ])
        before = [
            e for e in validate_full_cycle_stages(data)
            if e.startswith("research_binding_invalid")
        ]
        self.assertEqual(before, [
            "research_binding_invalid:0:missing",
            "research_binding_invalid:1:not_selected:decision",
            "research_binding_invalid:3:not_selected:ghost_specialist",
        ])
        for value in (data, without_agenda(data)):
            with patch(CUTOVER_PATCH, PAST):
                after = [
                    e for e in validate_full_cycle_stages(value)
                    if e.startswith(AGENDA_WARNINGS)
                ]
            self.assertEqual(after, [
                "research_binding_invalid:3:not_selected:ghost_specialist",
            ])

    def test_a_present_agenda_is_still_validated_after_the_cutover(self):
        data = full_cycle_input()
        candidates = director(data)["output"]["research_agenda"]["candidates"]
        del candidates[1]["rejection_reason"]
        with patch(CUTOVER_PATCH, PAST):
            errors = validate_full_cycle_stages(data)
        self.assertIn("research_agenda_invalid:candidate:1:rejection_reason", errors)

    def test_unusable_binding_is_removed_not_the_row_after_the_cutover(self):
        def validate(candidate):
            return [
                e for e in validate_full_cycle_stages(candidate)
                if e.startswith("research_binding_invalid")
            ]

        data = without_agenda(full_cycle_input(research=[
            {"question": "Only row?", "finding": "f",
             "specialist_stage_id": "ghost_specialist"},
        ]))
        with patch(CUTOVER_PATCH, PAST):
            result = admit_with_quarantine(data, data, validate=validate)
        self.assertFalse(result.refused)
        self.assertEqual(result.data["research"], [
            {"question": "Only row?", "finding": "f"},
        ])
        self.assertEqual(
            [row["action"] for row in result.quarantine_actions],
            ["dropped:research[0].specialist_stage_id"],
        )
        # Pre-cutover: the last research row is never dropped, and the
        # binding is left alone exactly as before.
        result = admit_with_quarantine(data, data, validate=validate)
        self.assertEqual(result.data["research"], data["research"])
        self.assertEqual(result.quarantine_actions, [])


class AllocationTests(unittest.TestCase):
    def agenda_without_plan(self):
        data = fixtures.v4_post_effective_full_cycle(cycle_id="cycle-alloc")
        agenda = director(data)["output"]["research_agenda"]
        agenda.pop("allocation_plan", None)
        agenda.pop("allocation_variance", None)
        for candidate in agenda["candidates"]:
            candidate.pop("allocation_factors", None)
        return data

    def test_plan_is_optional_only_after_the_cutover(self):
        data = self.agenda_without_plan()
        before = validate_research_allocation(data, required=True)
        self.assertIn("research_allocation_required", before)
        self.assertTrue([e for e in before if ":allocation_factors" in e], before)
        with patch(CUTOVER_PATCH, PAST):
            self.assertEqual(
                validate_research_allocation(data, required=True), [],
            )
            self.assertEqual(
                validate_research_allocation(
                    without_agenda(data), required=True,
                ),
                [],
            )

    def test_a_present_plan_is_still_validated_after_the_cutover(self):
        data = self.agenda_without_plan()
        director(data)["output"]["research_agenda"]["allocation_plan"] = {
            "new_opportunity": -1,
        }
        with patch(CUTOVER_PATCH, PAST):
            errors = validate_research_allocation(data, required=True)
        self.assertIn("research_allocation_plan_invalid:fields", errors)
        self.assertIn("research_allocation_plan_invalid:new_opportunity", errors)
        self.assertTrue([e for e in errors if ":allocation_factors" in e], errors)


class EndToEndTests(unittest.TestCase):
    """Real staging -> run_one -> finalization."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="pv2-slice2-e2e-")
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

    def run_cycle(self, value):
        promoted, refused = self.stage(value)
        self.assertEqual(refused, [], refused and refused[0]["reason"])
        with patch("runtime.integrity.AUDIT_DIR", self.root / "audit"):
            receipt = run_one(
                self.inputs / promoted[0], self.journal,
                executor_origin="local_primary",
            )
        canonical = json.loads((self.inputs / promoted[0]).read_text())
        return receipt, canonical

    def source(self, cycle_id, *, bound=True):
        value = fixtures.semantic_candidate()
        value["cycle_id"] = cycle_id
        del value["research_agenda"]
        if not bound:
            for row in value["research"]:
                row.pop("specialist_stage_id", None)
            for key in [k for k in value["stage_outputs"] if k not in CORE_STAGE_IDS]:
                del value["stage_outputs"][key]
        return value

    def test_absent_agenda_is_refused_before_the_cutover(self):
        promoted, refused = self.stage(self.source("cycle-pv2s2-pre"))
        self.assertEqual(promoted, [])
        self.assertIn("semantic_top_level_missing|/research_agenda", refused[0]["reason"])

    def test_absent_agenda_after_the_cutover_keeps_the_bound_specialist(self):
        with patch(CUTOVER_PATCH, PAST):
            receipt, canonical = self.run_cycle(self.source("cycle-pv2s2-bound"))
        self.assertEqual(receipt["status"], "completed")
        self.assertEqual(agenda_warnings(receipt), [])
        stages = [row["stage_id"] for row in canonical["cognitive_stages"]]
        self.assertIn("macro_specialist", stages)
        self.assertNotIn("research_agenda", director(canonical)["output"])
        self.assertEqual(director(canonical)["status"], "completed")
        records = self.journal.read()
        stage_records = {
            r["payload"]["stage_id"]: r["payload"] for r in records
            if r["record_type"] == "cycle_stage"
        }
        self.assertNotIn("research_agenda", stage_records["research_director"]["output"])
        self.assertIn("macro_specialist", stage_records)
        self.assertTrue(any(
            r["record_type"] == "cycle_finalization" for r in records
        ))
        self.assertTrue(self.journal.validate()["valid"])

    def test_unbound_research_after_the_cutover_runs_without_a_specialist(self):
        with patch(CUTOVER_PATCH, PAST):
            receipt, canonical = self.run_cycle(
                self.source("cycle-pv2s2-unbound", bound=False),
            )
        self.assertEqual(receipt["status"], "completed")
        self.assertEqual(agenda_warnings(receipt), [])
        stages = {row["stage_id"]: row for row in canonical["cognitive_stages"]}
        self.assertEqual(set(stages), set(CORE_STAGE_IDS))
        self.assertEqual(
            stages["evidence_arbitration"]["depends_on"], ["memory_retrieval"],
        )
        self.assertNotIn("specialist_stage_id", canonical["research"][0])
        provenance = next(
            r for r in self.journal.read() if r["record_type"] == "tool_provenance"
        )
        research_calls = [
            call for call in provenance["payload"]["calls"]
            if call["scope"] == "research"
        ]
        self.assertTrue(research_calls)
        self.assertTrue(all(c["specialist_stage_id"] is None for c in research_calls))

    def test_present_agenda_after_the_cutover_matches_the_pre_cutover_build(self):
        value = fixtures.semantic_candidate()
        before, canonical_before = self.run_cycle(dict(value, cycle_id="cycle-pv2s2-a"))
        self.setUp()
        with patch(CUTOVER_PATCH, PAST):
            after, canonical_after = self.run_cycle(dict(value, cycle_id="cycle-pv2s2-a"))
        for key in ("status", "admission_warnings", "admission_quarantine"):
            self.assertEqual(before.get(key), after.get(key), key)
        self.assertEqual(canonical_before, canonical_after)


class AccountingViewTests(unittest.TestCase):
    def test_scout_usage_counts_research_questions_without_an_agenda(self):
        data = fixtures.v4_post_effective_full_cycle(cycle_id="cycle-usage")
        data["research"] = [
            {"question": "Is it  cheap?", "finding": "f"},
            {"question": "is it cheap?", "finding": "g"},
            {"question": "What changed?", "finding": "h"},
        ]
        bare = without_agenda(data)
        self.assertEqual(derived_market_scout_usage(bare)["specialist_investigations"], 0)
        with patch(CUTOVER_PATCH, PAST):
            self.assertEqual(
                derived_market_scout_usage(bare)["specialist_investigations"], 2,
            )
            self.assertEqual(
                derived_market_scout_usage(data)["specialist_investigations"],
                derived_market_scout_usage(
                    fixtures.v4_post_effective_full_cycle(cycle_id="x"),
                )["specialist_investigations"],
            )

    def test_feedback_summary_derives_selection_from_opportunity_identity(self):
        data = without_agenda(fixtures.v4_post_effective_full_cycle(
            cycle_id="cycle-derived",
        ))
        data["decision"]["rationale"] = "QYY event is nearest to a decision."
        data["research"] = [
            {"question": "Final report?", "finding": "f", "strategy_family": "event_driven"},
            {"question": "Rates?", "finding": "g", "strategy_family": "factor_macro"},
        ]
        data["opportunity_updates"] = [
            {"opportunity_id": "opp-new", "from_state": None, "to_state": "new",
             "identity": {"instrument": "ads", "strategy_family": "event_driven"}},
            {"opportunity_id": "opp-old", "from_state": "researching",
             "to_state": "researching",
             "identity": {"instrument": "vow", "strategy_family": "event_driven"},
             "revisit": {"target_missing_information_id": "q1"}},
        ]
        self.assertEqual(
            research_agenda_summary([data])["agenda_cycles_examined"], 0)
        with patch(CUTOVER_PATCH, PAST):
            summary = research_agenda_summary([data])
        self.assertEqual(summary["cycles_examined"], 1)
        self.assertEqual(summary["derived_cycles_examined"], 1)
        self.assertEqual(summary["selection_counts"], {
            "ads|event_driven": 1, "vow|event_driven": 1, "None|factor_macro": 1,
        })
        self.assertEqual(summary["allocation_selection_counts"]["new_opportunity"], 1)
        self.assertEqual(summary["allocation_selection_counts"]["existing_opportunity"], 1)
        row = summary["recent"][0]
        self.assertEqual(row["agenda"], "absent")
        self.assertEqual(row["selection_rationale"], "QYY event is nearest to a decision.")
        self.assertEqual(row["selected"][1]["target_missing_information_id"], "q1")
        self.assertEqual(row["rejected"], [])

    def test_ledger_counts_revisited_questions_of_a_cycle_without_an_agenda(self):
        records = []

        def add(record_id, record_type, payload):
            records.append(make_record(
                record_id, record_type, "runtime-host-cycle", payload, (),
                records[-1]["record_hash"] if records else None,
                created_at="2026-10-31T10:00:00Z",
            ))

        state = {
            "missing_information": [{"id": "q1", "status": "open", "question": "Q?"}],
            "uncertainties": [], "review_triggers": [], "next_question_id": "q1",
        }
        identity = {"instrument": "ads", "instrument_type": "equity",
                    "strategy_family": "event_driven", "direction": "long",
                    "thesis_key": "ads-q3"}
        add("opportunity-event:e1", "opportunity_event", {
            "opportunity_id": "opp-ads", "event_id": "e1", "cycle_id": "cycle-a",
            "from_state": None, "to_state": "researching", "identity": identity,
            "identity_fingerprint": "fp-ads",
            "research_state": state, "observed_at": "2026-10-31T09:00:00Z",
        })
        add("opportunity-event:e2", "opportunity_event", {
            "opportunity_id": "opp-ads", "event_id": "e2", "cycle_id": "cycle-b",
            "from_state": "researching", "to_state": "researching",
            "identity": identity, "identity_fingerprint": "fp-ads",
            "research_state": state, "observed_at": "2026-10-31T10:00:00Z",
            "revisit": {"trigger_id": "t1", "target_missing_information_id": "q1",
                        "expected_information_gain": "Final numbers.",
                        "result": "no_new_information"},
        })
        add("cycle-stage:cycle-b:research_director", "cycle_stage", {
            "agent_id": "research_director", "stage_id": "research_director",
            "cycle_id": "cycle-b", "completed_at": "2026-10-31T10:00:00Z",
            "output": {"observations": []},
        })
        item = next(
            row for row in opportunity_ledger_summary(records)["items"]
            if row["opportunity_id"] == "opp-ads"
        )
        metrics = item["next_question_metrics"]
        self.assertEqual(metrics["selected_count"], 1)
        self.assertEqual(metrics["revisit_attempts"], 1)
        self.assertEqual(metrics["last_disposition"], "selected")
        self.assertEqual(metrics["last_expected_information_gain"], "Final numbers.")
        self.assertEqual(metrics["deferred_count"], 0)


class TemplateSwitchTests(unittest.TestCase):
    def test_default_template_keeps_the_agenda(self):
        template = build_next_candidate_template([])
        self.assertIn("research_agenda_requirements", template)
        self.assertIn("represented in the agenda", template["instructions"])
        self.assertIn(
            "specialist_stage_binding",
            template["worker_research_dispositions_legend"],
        )

    def test_retired_template_drops_agenda_placeholders(self):
        template = build_next_candidate_template([], research_agenda_retired=True)
        self.assertNotIn("research_agenda_requirements", template)
        self.assertNotIn("research_agenda", template["unchanged_from_prior_eligibility"])
        self.assertNotIn("represented in the agenda", template["instructions"])
        self.assertIn("Omit research_agenda and allocation_plan", template["instructions"])
        self.assertIn("decision.rationale", template["instructions"])
        self.assertNotIn(
            "specialist_stage_binding",
            template["worker_research_dispositions_legend"],
        )
        both = build_next_candidate_template(
            [], research_agenda_retired=True, worker_ceremony_retired=True,
        )
        self.assertNotIn("Selected candidate_id must match", both["instructions"])
        self.assertIn("worker_leads_used", both["instructions"])


class PreflightMirrorTests(unittest.TestCase):
    def test_preflight_accepts_an_absent_agenda_only_after_the_cutover(self):
        from host_tools import preflight

        value = fixtures.semantic_candidate()
        del value["research_agenda"]

        def missing(candidate):
            result = preflight.preflight(json.dumps(candidate))
            return [
                p for p in result["problems"]
                if p["where"] == "/research_agenda"
            ]

        self.assertTrue(missing(value))
        value["as_of"] = "2026-10-30T00:00:01Z"
        self.assertEqual(missing(value), [])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
