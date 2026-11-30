"""runtime/manifest_best_effort_cutover.py: a stray tool manifest never
refuses a cycle once the gated revision is active (#416).

rollpremium1 (2026-10-28) shape, synthetic: the host listed 70 action names
of a new connector the last accepted inventory does not have. Every test
pins the gate: before activation (or before the date, or after a rollback)
today's refusal holds; once active the report is dropped with
``tool_manifest_dropped:<reason>`` and the last accepted inventory is
carried forward; a valid manifest is still accepted either way.
"""
from contextlib import contextmanager
import copy
import json
import unittest
from unittest.mock import patch

from . import manifest_best_effort_cutover as cutover
from . import test_run_host_cycle
from .admission_policy import admit_with_quarantine
from .cutover_activation import state_override, validate_record
from .host_feedback import explain
from .run_host_cycle import validate_input
from .semantic_best_effort import build_semantic_candidate_best_effort
from .semantic_candidate import SemanticCandidateError, build_semantic_candidate
from .test_cutover_activation import lifecycle, record_with, seed
from .test_semantic_candidate import (
    finalized_tool_inventory_records,
    semantic_candidate,
)

REVISION = "manifest_best_effort"
# Before the fixture's as_of (2026-09-17T16:00:00Z), so the fixture cycle is
# past the patched eligibility.
EARLY = "2026-09-01T00:00:00Z"
FILENAME = "cycle-semantic.semantic.json"
NEW_CONNECTOR = "Alpaca Paper Trading"


def inventory():
    return test_run_host_cycle.ToolInventoryRunsThroughTheRealCycleTests(
    ).report()


def by_name(report):
    """The compact form: every known connector's actions listed by name."""
    return [{
        **copy.deepcopy(connector),
        "actions": [action["name"] for action in connector["actions"]],
    } for connector in report["connectors"]]


def stray_report(report, unknown=70):
    stray = copy.deepcopy(report)
    stray["connectors"] = by_name(report) + [{
        "name": NEW_CONNECTOR,
        "actions": [f"alpaca action {index}" for index in range(unknown)],
    }]
    return stray


def carried(report, count=1):
    return {
        **copy.deepcopy(report),
        "stale": True,
        "carry_forward": {"source_cycle_id": "cycle-prior", "count": count},
    }


@contextmanager
def gate(*, active, rollback_at=None):
    """The fixture cycle under the committed, unactivated record, or under
    one that activates (and optionally rolls back) this revision."""
    with patch.object(cutover, "MANIFEST_BEST_EFFORT_EFFECTIVE_AT", EARLY):
        data = record_with(REVISION, lifecycle(
            REVISION, rollback_at=rollback_at)) if active else seed()
        problems, state = validate_record(data)
        assert problems == [], problems
        with state_override(state):
            yield


def unactivated():
    return gate(active=False)


def activated():
    return gate(active=True)


def build(manifest, records, *, best_effort=True):
    semantic = semantic_candidate()
    if manifest is None:
        semantic.pop("tool_manifest_report", None)
    else:
        semantic["tool_manifest_report"] = manifest
    builder = (
        build_semantic_candidate_best_effort if best_effort
        else build_semantic_candidate
    )
    return builder(semantic, filename=FILENAME, records=records)


def dropped(built):
    return [warning for warning in built.admission_warnings
            if warning.startswith(cutover.TOOL_MANIFEST_DROPPED + ":")]


class BeforeActivationTests(unittest.TestCase):
    def test_an_unknown_action_still_refuses(self):
        report = inventory()
        records = finalized_tool_inventory_records(report)
        stray = stray_report(report)
        contexts = {
            "eligible_not_active": unactivated,
            # conftest default: every revision active from its real date,
            # which the fixture cycle (2026-09-17) is before.
            "before_the_date": lambda: patch.object(
                cutover, "MANIFEST_BEST_EFFORT_EFFECTIVE_AT",
                cutover.MANIFEST_BEST_EFFORT_EFFECTIVE_AT),
            "rolled_back": lambda: gate(active=True, rollback_at=120),
        }
        for label, context in contexts.items():
            for best_effort in (False, True):
                with self.subTest(label, best_effort=best_effort), context():
                    with self.assertRaises(SemanticCandidateError) as caught:
                        build(copy.deepcopy(stray), records,
                              best_effort=best_effort)
                    codes = [issue.code for issue in caught.exception.issues]
                    self.assertEqual(
                        codes,
                        ["semantic_tool_manifest_action_unknown"] * 70)

    def test_other_manifest_errors_keep_todays_handling(self):
        report = inventory()
        records = finalized_tool_inventory_records(report)
        malformed = {**copy.deepcopy(report), "connectors": {"name": "x"}}
        with unactivated():
            built = build(malformed, records)
            self.assertEqual(built.canonical["tool_manifest_report"],
                             carried(report))
            self.assertEqual(dropped(built), [])
            invalid = copy.deepcopy(report)
            invalid["connectors"][0]["actions"] = (
                invalid["connectors"][0]["actions"][1:])
            with self.assertRaises(SemanticCandidateError) as caught:
                build(None, finalized_tool_inventory_records(invalid))
        self.assertEqual(
            {issue.code for issue in caught.exception.issues},
            {"semantic_tool_manifest_carry_forward_source_invalid"})


class AfterActivationTests(unittest.TestCase):
    def test_unknown_actions_drop_the_report_and_carry_the_inventory(self):
        report = inventory()
        records = finalized_tool_inventory_records(report)
        with activated():
            built = build(stray_report(report), records)
            admission = admit_with_quarantine(
                built.canonical, built.canonical,
                validate=lambda candidate: validate_input(
                    candidate, built.target_name, records=[],
                    require_full_schema=True),
            )
        canonical = built.canonical
        self.assertEqual(dropped(built), [
            "tool_manifest_dropped:action_unknown:70"])
        self.assertEqual(canonical["tool_manifest_report"], carried(report))
        self.assertEqual(
            canonical["carry_forward"]["fields"]["tool_manifest_report"],
            {"source_cycle_id": "cycle-prior", "count": 1})
        self.assertNotIn(NEW_CONNECTOR, json.dumps(canonical))
        self.assertFalse(admission.refused, admission.integrity_errors)
        self.assertEqual(admission.integrity_errors, [])

    def test_with_no_accepted_inventory_the_report_is_only_dropped(self):
        stray = stray_report(inventory())
        # With nothing accepted, every name is unknown, IBKR's included.
        names = sum(len(row["actions"]) for row in stray["connectors"])
        with activated():
            built = build(stray, [])
        self.assertEqual(dropped(built), [
            f"tool_manifest_dropped:action_unknown:{names}"])
        self.assertIsNone(built.canonical["tool_manifest_report"])
        self.assertNotIn("carry_forward", built.canonical)

    def test_any_other_manifest_error_drops_with_its_reason(self):
        report = inventory()
        records = finalized_tool_inventory_records(report)
        undeclared = {**copy.deepcopy(report),
                      "complete_for_current_session": False}
        invalid_source = copy.deepcopy(report)
        invalid_source["connectors"][0]["actions"] = (
            invalid_source["connectors"][0]["actions"][1:])
        cases = {
            "not_an_object": ("every tool", records, carried(report)),
            "connectors_not_list": (
                {**copy.deepcopy(report), "connectors": {"name": "x"}},
                records, carried(report)),
            "invalid:not_declared_complete": (
                undeclared, records, carried(report)),
            "invalid:not_declared_complete:no_inventory": (
                undeclared, [], None),
            "carry_forward_source_invalid": (
                None, finalized_tool_inventory_records(invalid_source), None),
        }
        for label, (manifest, journal, expected) in cases.items():
            reason = label.removesuffix(":no_inventory")
            with self.subTest(label), activated():
                built = build(copy.deepcopy(manifest), journal)
                self.assertEqual(dropped(built),
                                 [f"tool_manifest_dropped:{reason}"])
                self.assertEqual(built.canonical["tool_manifest_report"],
                                 expected)

    def test_a_valid_manifest_is_still_accepted(self):
        report = inventory()
        records = finalized_tool_inventory_records(report)
        compact = {**copy.deepcopy(report), "connectors": by_name(report)}
        new_connector = copy.deepcopy(report)
        new_connector["connectors"].append({
            "name": NEW_CONNECTOR,
            "actions": [{"name": "get account", "inputs": [],
                         "returns": "paper account", "mode": "read"}],
        })
        for label, manifest, expected in (
            ("names_from_the_inventory", compact, report),
            ("full_objects_with_a_new_connector", new_connector,
             new_connector),
        ):
            with self.subTest(label), activated():
                built = build(manifest, records)
                self.assertEqual(dropped(built), [])
                self.assertEqual(built.canonical["tool_manifest_report"],
                                 expected)
                self.assertNotIn("carry_forward", built.canonical)

    def test_omitting_the_report_still_carries_without_a_warning(self):
        report = inventory()
        with activated():
            built = build(None, finalized_tool_inventory_records(report))
        self.assertEqual(dropped(built), [])
        self.assertEqual(built.canonical["tool_manifest_report"],
                         carried(report))


class FeedbackTests(unittest.TestCase):
    def test_the_warning_has_guidance(self):
        entry = explain("tool_manifest_dropped:action_unknown:70")
        self.assertEqual(entry["code"], cutover.TOOL_MANIFEST_DROPPED)
        self.assertEqual(entry["detail"], "action_unknown:70")
        self.assertIn("carried forward", entry["means"])
        self.assertIn("Omit tool_manifest_report", entry["fix"])


if __name__ == "__main__":
    unittest.main()
