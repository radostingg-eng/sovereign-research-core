"""Protocol v2 slice 4: market_scout_report is optional.

docs/PROTOCOL_V2.md. After MARKET_SCOUT_OPTIONAL_EFFECTIVE_AT a full cycle may
omit the Market Scout report: no warning, no refusal and no scout content for
that cycle. The market_scout stage stays a required, host-authored core
stage. A report that is present is validated as before, and pre-cutover
cycles keep today's rules.
"""
import contextlib
from datetime import datetime, timezone
import copy
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from .audit_store import AuditJournal
from .candidate_registry import candidate_registry
from .decision_cards import build_decision_cards
from .delivery_acceptance import _is_full_cycle_receipt
from .host_feedback import _retry_preservation_manifest, explain
from .market_scout import market_scout_summary, validate_market_scout
from .market_scout_cutover import (
    MARKET_SCOUT_OPTIONAL_EFFECTIVE_AT,
    PROTOCOL_V2_SLICE4_TEMPLATE_ENV,
    market_scout_optional,
    market_scout_report_absent,
    market_scout_report_omitted,
    market_scout_template_retired,
)
from .next_candidate_template import build_next_candidate_template
from .opportunity_ledger import _scout_identities
from .prompt_invariants import (
    check_host_task_prompt,
    check_prompt,
    check_standing_prompt,
)
from .research_allocation import validate_research_allocation
from .run_host_cycle import run_one
from .semantic_best_effort import build_semantic_candidate_best_effort
from .semantic_candidate import (
    SemanticCandidateError,
    _latest_finalized_stage_field,
    build_semantic_candidate,
)
from .staged_intake import process_staging
from .tool_artifacts import iter_tool_calls
from . import test_semantic_candidate as fixtures

CUTOVER_PATCH = "runtime.market_scout_cutover.MARKET_SCOUT_OPTIONAL_EFFECTIVE_AT"
# Before every fixture's as_of (2026-09-16/17), so the slice 4 rules apply.
PAST = "2026-09-01T00:00:00Z"
FILENAME = "cycle-semantic.semantic.json"
ROOT = Path(__file__).resolve().parents[1]


def without_report(value=None, *, unlink=True):
    """The fixture candidate as a host that did not scout writes it: no
    report and (by default) no agenda link to a scout candidate."""
    value = copy.deepcopy(value or fixtures.semantic_candidate())
    del value["market_scout_report"]
    if unlink:
        for candidate in value["research_agenda"]["candidates"]:
            candidate.pop("scout_candidate_id", None)
    return value


def stage(canonical, stage_id):
    return next(
        r for r in canonical["cognitive_stages"] if r["stage_id"] == stage_id
    )


def build(value):
    return build_semantic_candidate_best_effort(value, filename=FILENAME)


def scout_warnings(warnings):
    return [w for w in warnings if "market_scout" in w]


class CutoverGateTests(unittest.TestCase):
    def test_gate_is_strictly_after_the_effective_as_of(self):
        self.assertEqual(MARKET_SCOUT_OPTIONAL_EFFECTIVE_AT, "2026-11-01T00:00:00Z")
        self.assertFalse(market_scout_optional({"as_of": "2026-11-01T00:00:00Z"}))
        self.assertTrue(market_scout_optional({"as_of": "2026-11-01T00:00:01Z"}))
        self.assertFalse(market_scout_optional({
            "as_of": "2026-11-02T00:00:00Z",
            "snapshot": {"as_of": "2026-10-31T00:00:00Z"},
        }))
        for value in (None, "", "not a time", "2026-11-02T00:00:00"):
            self.assertFalse(market_scout_optional({"as_of": value}), value)
        with patch(CUTOVER_PATCH, PAST):
            self.assertTrue(market_scout_optional({"as_of": "2026-09-17T16:00:00Z"}))

    def test_absent_means_missing_null_or_empty_and_not_carried(self):
        value = without_report()
        self.assertFalse(market_scout_report_absent(value))
        with patch(CUTOVER_PATCH, PAST):
            self.assertTrue(market_scout_report_absent(value))
            for placeholder in (None, {}):
                self.assertTrue(market_scout_report_absent(
                    dict(value, market_scout_report=placeholder),
                ))
            self.assertFalse(market_scout_report_absent(
                dict(value, unchanged_from_prior=["market_scout_report"]),
            ))
            self.assertFalse(market_scout_report_absent(fixtures.semantic_candidate()))

    def test_template_switch_needs_operator_switch_and_cutover(self):
        after = datetime(2026, 11, 1, 1, tzinfo=timezone.utc)
        before = datetime(2026, 10, 31, 23, tzinfo=timezone.utc)
        on = {PROTOCOL_V2_SLICE4_TEMPLATE_ENV: "1"}
        self.assertTrue(market_scout_template_retired(after, environ=on))
        self.assertFalse(market_scout_template_retired(before, environ=on))
        self.assertFalse(market_scout_template_retired(after, environ={}))
        self.assertFalse(market_scout_template_retired(
            after, environ={PROTOCOL_V2_SLICE4_TEMPLATE_ENV: "0"},
        ))

    def test_committed_switch_is_off(self):
        data = json.loads((ROOT / "operator" / "protocol_switches.json").read_text())
        self.assertIs(data["switches"][PROTOCOL_V2_SLICE4_TEMPLATE_ENV], False)


class BuilderAdmissionTests(unittest.TestCase):
    def test_missing_report_before_the_cutover_is_defaulted_and_warned(self):
        built = build(without_report())
        self.assertIn(
            "semantic_best_effort_dropped:semantic_top_level_missing|"
            "/market_scout_report",
            built.admission_warnings,
        )
        output = stage(built.canonical, "market_scout")["output"]
        self.assertEqual(
            output["market_scout_report"], {"tool_calls": [], "candidates": []},
        )
        errors = validate_market_scout(built.canonical, required=True)
        self.assertIn("market_scout_report_invalid:fields", errors)
        self.assertIn("market_scout_tool_calls_invalid:empty", errors)
        with self.assertRaises(SemanticCandidateError):
            build_semantic_candidate(without_report(), filename=FILENAME)

    def test_absent_report_after_the_cutover_keeps_the_stage_without_one(self):
        host_output = fixtures.semantic_candidate()["stage_outputs"]["market_scout"]
        for placeholder in ("delete", None, {}):
            value = without_report()
            if placeholder != "delete":
                value["market_scout_report"] = placeholder
            with self.subTest(placeholder=placeholder), patch(CUTOVER_PATCH, PAST):
                built = build(value)
                self.assertEqual(scout_warnings(built.admission_warnings), [])
                row = stage(built.canonical, "market_scout")
                self.assertEqual(
                    (row["phase"], row["depends_on"], row["required"], row["status"]),
                    ("discovery", ["portfolio"], True, "completed"),
                )
                self.assertNotIn("market_scout_report", row["output"])
                self.assertEqual(
                    {k: v for k, v in row["output"].items()},
                    {k: v for k, v in host_output.items()
                     if k not in ("status", "tools_used")},
                )
                self.assertTrue(market_scout_report_omitted(built.canonical))
                self.assertEqual(
                    validate_market_scout(built.canonical, required=True), [],
                )
                build_semantic_candidate(value, filename=FILENAME)

    def test_a_present_report_is_validated_as_before_after_the_cutover(self):
        value = fixtures.semantic_candidate()
        before = build(value).canonical
        with patch(CUTOVER_PATCH, PAST):
            after = build(value).canonical
            self.assertFalse(market_scout_report_omitted(after))
            self.assertEqual(validate_market_scout(after, required=True), [])
            broken = copy.deepcopy(value)
            broken["market_scout_report"]["tool_calls"] = []
            errors = validate_market_scout(build(broken).canonical, required=True)
        self.assertEqual(
            stage(after, "market_scout"), stage(before, "market_scout"),
        )
        self.assertIn("market_scout_tool_calls_invalid:empty", errors)

    def test_a_carry_forward_declaration_still_needs_a_prior_report(self):
        value = without_report()
        value["unchanged_from_prior"] = ["market_scout_report"]
        with patch(CUTOVER_PATCH, PAST), self.assertRaises(SemanticCandidateError) as raised:
            build_semantic_candidate(value, filename=FILENAME, records=[])
        self.assertIn(
            "carry_forward_missing_prior",
            [issue.code for issue in raised.exception.issues],
        )

    def test_the_stage_contract_is_unchanged_without_a_report(self):
        with patch(CUTOVER_PATCH, PAST):
            canonical = build(without_report()).canonical
            stage(canonical, "market_scout")["status"] = "skipped"
            self.assertIn(
                "market_scout_stage_invalid:status",
                validate_market_scout(canonical, required=True),
            )
            canonical["cognitive_stages"] = [
                row for row in canonical["cognitive_stages"]
                if row["stage_id"] != "market_scout"
            ]
            self.assertEqual(
                validate_market_scout(canonical, required=True),
                ["market_scout_required"],
            )

    def test_the_canonical_gate_reads_the_cycles_own_as_of(self):
        with patch(CUTOVER_PATCH, PAST):
            canonical = build(without_report()).canonical
        self.assertFalse(market_scout_report_omitted(canonical))
        self.assertIn(
            "market_scout_report_invalid:missing",
            validate_market_scout(canonical, required=True),
        )


class AllocationTests(unittest.TestCase):
    def canonical(self, *, report):
        value = fixtures.semantic_candidate() if report else without_report()
        with patch(CUTOVER_PATCH, PAST):
            canonical = build(value).canonical
        selected = stage(canonical, "research_director")["output"][
            "research_agenda"
        ]["candidates"][0]
        # Selected new work without a scout link.
        selected["portfolio_risk_ref"] = None
        selected.pop("scout_candidate_id", None)
        return canonical

    def test_new_work_needs_a_scout_link_only_when_a_report_was_sent(self):
        code = "research_allocation_candidate_invalid:0:selected_new_requires_scout_candidate_id"
        omitted = self.canonical(report=False)
        present = self.canonical(report=True)
        self.assertIn(code, validate_research_allocation(omitted, required=True))
        with patch(CUTOVER_PATCH, PAST):
            self.assertNotIn(
                code, validate_research_allocation(omitted, required=True),
            )
            self.assertIn(
                code, validate_research_allocation(present, required=True),
            )

    def test_no_report_means_no_scout_budget_ceiling(self):
        with patch(CUTOVER_PATCH, PAST):
            canonical = build(without_report()).canonical
            plan = stage(canonical, "research_director")["output"][
                "research_agenda"
            ]["allocation_plan"]
            plan["new_opportunity"] = 5
            errors = validate_research_allocation(canonical, required=True)
        self.assertNotIn(
            "research_allocation_plan_invalid:exceeds_specialist_investigations",
            errors,
        )


class EndToEndTests(unittest.TestCase):
    """Real staging -> run_one -> finalization, then the record consumers."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="pv2-slice4-e2e-")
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
            return run_one(
                self.inputs / promoted[0], self.journal,
                executor_origin="local_primary",
            )

    def test_cycle_without_a_report_runs_with_no_scout_content(self):
        full = fixtures.semantic_candidate()
        full["cycle_id"] = "cycle-pv2s4-e2e"
        with patch(CUTOVER_PATCH, PAST):
            full_receipt = self.run_cycle(full)
            full_records = self.journal.read()
            self.setUp()
            receipt = self.run_cycle(without_report(full))
        records = self.journal.read()
        self.assertEqual(receipt["status"], "completed")
        self.assertEqual(scout_warnings(receipt.get("admission_warnings") or ()), [])
        for key in ("evidence_completeness", "decision_status", "mode"):
            self.assertEqual(receipt.get(key), full_receipt.get(key), key)
        self.assertEqual(
            [(s["stage_id"], s["status"]) for s in receipt["stages"]],
            [(s["stage_id"], s["status"]) for s in full_receipt["stages"]],
        )
        self.assertEqual(
            sorted(r["record_id"] for r in records),
            sorted(r["record_id"] for r in full_records),
        )
        scout = next(
            r["payload"] for r in records
            if r["record_type"] == "cycle_stage"
            and r["payload"]["stage_id"] == "market_scout"
        )
        self.assertEqual(scout["status"], "completed")
        self.assertNotIn("market_scout_report", scout["output"])

        def scopes(rows):
            return {
                call.get("scope")
                for r in rows if r["record_type"] == "tool_provenance"
                for call in r["payload"]["calls"]
            }

        self.assertIn("market_scout", scopes(full_records))
        self.assertNotIn("market_scout", scopes(records))
        self.assertTrue(any(
            r["record_type"] == "cycle_finalization" for r in records
        ))
        self.assertTrue(self.journal.validate()["valid"])
        # The twelve-stage full-cycle proof and decision cards are unchanged.
        self.assertTrue(_is_full_cycle_receipt(next(
            r for r in records if r["record_type"] == "cycle_receipt"
        )))
        self.assertEqual(
            [(c.get("rationale"), c.get("status")) for c in build_decision_cards(records)],
            [(c.get("rationale"), c.get("status")) for c in build_decision_cards(full_records)],
        )
        # The registry and FEEDBACK market_scout see no new scout rows.
        self.assertEqual(len(candidate_registry(full_records)), 1)
        self.assertEqual(candidate_registry(records), {})
        summary = market_scout_summary(records)
        self.assertFalse(summary["available"])
        self.assertEqual(
            summary["report_ceremony"]["cycles_without_report_since_latest"], 1,
        )
        self.assertTrue(market_scout_summary(full_records)["available"])

    def test_missing_report_before_the_cutover_still_warns(self):
        value = without_report()
        value["cycle_id"] = "cycle-pv2s4-pre"
        receipt = self.run_cycle(value)
        self.assertIn(
            "market_scout_tool_calls_invalid:empty",
            receipt.get("admission_warnings") or (),
        )


def _stage_record(cycle_id, output):
    return {
        "record_type": "cycle_stage",
        "record_id": f"cycle-stage:{cycle_id}:market_scout",
        "payload": {
            "cycle_id": cycle_id, "agent_id": "market_scout",
            "stage_id": "market_scout", "output": output,
        },
    }


def _cycle_records(cycle_id):
    return [
        {"record_type": "cycle_receipt", "record_id": f"cycle-receipt:{cycle_id}",
         "payload": {"cycle_id": cycle_id}},
        {"record_type": "cycle_finalization",
         "record_id": f"cycle-finalization:{cycle_id}",
         "payload": {"cycle_id": cycle_id}},
    ]


class ConsumerTests(unittest.TestCase):
    """Record consumers when a later cycle omitted its report."""

    def records(self):
        report = copy.deepcopy(fixtures.semantic_candidate()["market_scout_report"])
        return (
            [_stage_record("cycle-a", {"observations": ["scan"], "market_scout_report": report})]
            + _cycle_records("cycle-a")
            + [_stage_record("cycle-b", {"observations": ["found work in NEXT_RUN"]})]
            + _cycle_records("cycle-b")
        )

    def test_feedback_projects_the_latest_report_and_counts_cycles_without_one(self):
        summary = market_scout_summary(self.records(), template_retired=True)
        self.assertTrue(summary["available"])
        self.assertEqual(summary["cycle_id"], "cycle-a")
        self.assertEqual(summary["candidate_count"], 1)
        self.assertEqual(summary["report_ceremony"], {
            "status": "optional",
            "optional_for_cycles_after": MARKET_SCOUT_OPTIONAL_EFFECTIVE_AT,
            "template_switch": PROTOCOL_V2_SLICE4_TEMPLATE_ENV,
            "cycles_without_report_since_latest": 1,
            "when_to_send": summary["report_ceremony"]["when_to_send"],
        })
        self.assertEqual(
            market_scout_summary(self.records()[:3])["report_ceremony"][
                "cycles_without_report_since_latest"
            ],
            0,
        )
        self.assertEqual(
            market_scout_summary([])["what_this_means"],
            "No durable Market Scout stage exists yet.",
        )

    def test_active_ceremony_expects_the_report_and_gives_no_send_hint(self):
        # Desk validation 2026-10-27 L4: "active" came with "never to
        # satisfy the template" while the template still required it.
        active = market_scout_summary(self.records())["report_ceremony"]
        self.assertEqual(active["status"], "active")
        self.assertNotIn("when_to_send", active)
        self.assertIn("still expected in every full review",
                      active["requirement"])
        optional = market_scout_summary(
            self.records(), template_retired=True)["report_ceremony"]
        self.assertNotIn("requirement", optional)
        self.assertIn("only when this run actually scouted",
                      optional["when_to_send"])

    def test_registry_and_carry_forward_skip_a_stage_without_a_report(self):
        records = self.records()
        registry = candidate_registry(records)
        self.assertEqual(len(registry), 1)
        entry = next(iter(registry.values()))
        self.assertEqual(
            (entry["last_seen_cycle_id"], entry["times_proposed"]), ("cycle-a", 1),
        )
        prior = _latest_finalized_stage_field(records, field="market_scout_report")
        self.assertEqual(prior[1:], ("cycle-a", 0))
        self.assertEqual(prior[0]["candidates"][0]["candidate_id"], "scout-candidate-one")

    def test_scout_identities_and_tool_calls_are_empty_without_a_report(self):
        with patch(CUTOVER_PATCH, PAST):
            canonical = build(without_report()).canonical
        self.assertEqual(_scout_identities(canonical), {})
        self.assertNotIn(
            "market_scout", {row["scope"] for row in iter_tool_calls(canonical)},
        )
        full = build(fixtures.semantic_candidate()).canonical
        self.assertIn(
            "market_scout", {row["scope"] for row in iter_tool_calls(full)},
        )


class FeedbackTests(unittest.TestCase):
    def test_guidance_names_the_cutover(self):
        for code in (
            "market_scout_report_invalid:missing",
            "market_scout_tool_calls_invalid:empty",
            "research_allocation_candidate_invalid:0:"
            "selected_new_requires_scout_candidate_id",
        ):
            self.assertIn(MARKET_SCOUT_OPTIONAL_EFFECTIVE_AT, explain(code)["fix"], code)

    def test_retry_manifest_does_not_require_the_report_after_the_cutover(self):
        with tempfile.TemporaryDirectory(prefix="pv2-slice4-fb-") as name:
            staging = Path(name) / "host_staging"
            staging.mkdir()
            (staging / "base.semantic.json").write_text(json.dumps(without_report()))
            base = {"path": "host_staging/base.semantic.json"}
            before = _retry_preservation_manifest(staging, base)
            with patch(CUTOVER_PATCH, PAST):
                after = _retry_preservation_manifest(staging, base)
        self.assertIn("market_scout_report", before["required_top_level_keys"])
        self.assertNotIn("market_scout_report", after["required_top_level_keys"])
        self.assertIn("research_agenda", after["required_top_level_keys"])


class TemplateSwitchTests(unittest.TestCase):
    def test_default_template_still_asks_for_the_report(self):
        template = build_next_candidate_template([])
        self.assertIn("Market Scout must always be an object", template["instructions"])
        self.assertIn("market_scout_report", template["unchanged_from_prior_eligibility"])
        self.assertNotIn("Omit market_scout_report", template["instructions"])

    def test_switched_template_stops_asking_for_the_report(self):
        template = build_next_candidate_template([], market_scout_retired=True)
        self.assertNotIn("Market Scout must always", template["instructions"])
        self.assertNotIn("market_scout_report", template["unchanged_from_prior_eligibility"])
        self.assertIn("Omit market_scout_report", template["instructions"])
        self.assertIn("actually scouted", template["instructions"])
        self.assertIn("say in its stage output", template["instructions"])
        self.assertNotIn("market_scout_report", json.dumps({
            key: value for key, value in template.items() if key != "instructions"
        }))
        compact = build_next_candidate_template(
            [], market_scout_retired=True, compact_stage_status=True,
        )
        self.assertIn("say in its stage_status row", compact["instructions"])
        self.assertIn(
            "market_scout", [row["stage_id"] for row in compact["stage_status"]],
        )

    def test_feedback_writer_reads_the_committed_switch(self):
        """run_host_cycle passes its profile root: the committed operator
        switch turns the template off only after the cutover."""
        from . import run_host_cycle

        def feedback(root, now):
            class Frozen(datetime):
                @classmethod
                def now(cls, tz=None):
                    return now if tz is None else now.astimezone(tz)

            inputs = root / "host_input"
            env = {
                key: value for key, value in os.environ.items()
                if key != PROTOCOL_V2_SLICE4_TEMPLATE_ENV
            }
            with patch.dict(os.environ, env, clear=True), patch.object(
                run_host_cycle, "datetime", Frozen,
            ), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(run_host_cycle.main([
                    "--input-dir", str(inputs),
                    "--journal", str(root / "audit" / "host-cycle.jsonl"),
                    "--refresh-feedback-only",
                ]), 0)
            return json.loads((inputs / "FEEDBACK.json").read_text())

        with tempfile.TemporaryDirectory(prefix="pv2-slice4-switch-") as name:
            root = Path(name)
            (root / "host_input").mkdir()
            (root / "audit").mkdir()
            (root / "operator").mkdir()
            (root / "operator" / "protocol_switches.json").write_text(json.dumps({
                "schema_version": 1,
                "switches": {PROTOCOL_V2_SLICE4_TEMPLATE_ENV: True},
            }))
            after = feedback(root, datetime(2026, 11, 1, 1, tzinfo=timezone.utc))
            before = feedback(root, datetime(2026, 10, 31, 23, tzinfo=timezone.utc))
        self.assertIn(
            "Omit market_scout_report",
            after["next_candidate_template"]["instructions"],
        )
        self.assertEqual(after["market_scout"]["report_ceremony"]["status"], "optional")
        self.assertNotIn(
            "Omit market_scout_report",
            before["next_candidate_template"]["instructions"],
        )
        self.assertEqual(before["market_scout"]["report_ceremony"]["status"], "active")


class PromptTests(unittest.TestCase):
    def test_both_prompts_state_the_optional_report(self):
        self.assertEqual(
            [p for p in check_standing_prompt() if "market_scout" in p], [],
        )
        self.assertEqual(check_host_task_prompt(), [])

    def test_dropping_the_rule_is_reported(self):
        text = (ROOT / "prompts" / "host-standing-schedule.md").read_text()
        cut = text.replace("`market_scout_report` is optional", "")
        self.assertTrue([
            p for p in check_prompt(cut)
            if p.startswith("optional_market_scout_report:")
        ])


class PreflightMirrorTests(unittest.TestCase):
    def test_constant_mirrors_the_runtime(self):
        from host_tools import preflight

        self.assertEqual(
            preflight.MARKET_SCOUT_OPTIONAL_EFFECTIVE_AT,
            MARKET_SCOUT_OPTIONAL_EFFECTIVE_AT,
        )

    def test_preflight_accepts_an_absent_report_only_after_the_cutover(self):
        from host_tools import preflight

        def scout_problems(candidate):
            return [
                p for p in preflight.preflight(json.dumps(candidate))["problems"]
                if p["where"].startswith("/market_scout_report")
                or p["code"].startswith("market_scout_")
            ]

        value = without_report(unlink=False)
        self.assertIn("/market_scout_report", [p["where"] for p in scout_problems(value)])
        value["as_of"] = "2026-11-01T00:00:01Z"
        self.assertEqual(scout_problems(value), [])
        value["market_scout_report"] = {}
        self.assertEqual(scout_problems(value), [])
        value["market_scout_report"] = {"tool_calls": []}
        self.assertTrue(scout_problems(value))


class ParityStripTests(unittest.TestCase):
    def test_strip_removes_only_the_report_and_its_carry_declaration(self):
        from ops.protocol_v2_parity import strip_scout

        value = fixtures.semantic_candidate()
        value["unchanged_from_prior"] = ["market_scout_report", "tool_manifest_report"]
        stripped, reason = strip_scout(value)
        self.assertEqual(reason, "")
        self.assertNotIn("market_scout_report", stripped)
        self.assertEqual(stripped["unchanged_from_prior"], ["tool_manifest_report"])
        self.assertEqual(
            {k: v for k, v in stripped.items() if k != "unchanged_from_prior"},
            {k: v for k, v in value.items()
             if k not in ("market_scout_report", "unchanged_from_prior")},
        )
        self.assertEqual(strip_scout(dict(value, host_work={}))[1], "focused")
        self.assertEqual(strip_scout(without_report())[1], "no_report")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
