from contextlib import chdir
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
import os
from unittest.mock import patch

import pytest
# Operator tooling (ops/) is not part of the shared core; these tests run where it is installed.
cli = pytest.importorskip("ops.cutover_activation")
from runtime import cutover_activation as ca
from runtime.operator_view_comparison import applies as operator_comparison_applies
from runtime.account_data_cutover import account_data_cutover_applies
from runtime.admission_repair_cutover import admission_repair_applies
from runtime.belief_updates import belief_updates_apply
from runtime.buy_to_open_cutover import buy_to_open_cutover_applies
from runtime.call_coverage import call_coverage_cutover_applies
from runtime.evaluation_records import evaluation_records_apply
from runtime.instruction_binding_cutover import instruction_binding_applies
from runtime.instruction_fill_allocation_cutover import fill_allocation_applies
from runtime.instruction_delete_evidence_cutover import (
    instruction_delete_evidence_applies,
)
from runtime.instruction_evidence_cutover import instruction_evidence_cutover_applies
from runtime import instruction_run_leniency
from runtime.lessons import outcome_lessons_apply
from runtime.manifest_best_effort_cutover import manifest_best_effort_applies
from runtime.memory_packets import memory_citations_apply
from runtime.miss_scoring_cutover import miss_scoring_applies
from runtime.put_cash_coverage_cutover import put_cash_coverage_cutover_applies
from runtime.quarantine_target_cutover import quarantine_targets_apply
from runtime.reopen_link_cutover import reopen_links_apply, reopen_links_published
from runtime.self_set_goals import self_set_goals_apply
from runtime.thesis_required_sale import thesis_required_sale_applies
from runtime.thesis_record_refusal import thesis_record_refusal_applies
from runtime.thesis_premises import applies as premise_observations_apply
from runtime.thesis_text_cutover import company_figures_apply
from runtime.held_quantity_cutover import held_quantity_text_applies
from runtime.roll_verdict_gate import roll_verdict_applies
from runtime.candidate_agenda_cutover import candidate_agenda_delta_applies
from runtime.forecast_sources import source_invalid_applies
from runtime.timestamps import parse_iso_timestamp


ROOT = Path(__file__).resolve().parents[1]
RECEIPT = {"host_input_schema_version": 4, "evidence_completeness": "complete"}
# Each registered revision's own gate, as admission and the writers call it.
GATES = {
    "operator_view_comparison": operator_comparison_applies,
    "thesis_premise_observations": lambda t: premise_observations_apply(
        {"as_of": t}),
    "outcome_lessons": lambda t: outcome_lessons_apply({"as_of": t}),
    "evaluation_records": lambda t: evaluation_records_apply({"as_of": t}, RECEIPT),
    "instruction_run_leniency": lambda t: instruction_run_leniency._after_cutover(
        parse_iso_timestamp(t)),
    "miss_scoring": miss_scoring_applies,
    "reopen_links": lambda t: reopen_links_apply({"as_of": t}),
    "instruction_evidence": lambda t: instruction_evidence_cutover_applies({"as_of": t}),
    "thesis_required_sale": lambda t: thesis_required_sale_applies({"as_of": t}),
    "manifest_best_effort": lambda t: manifest_best_effort_applies({"as_of": t}),
    "instruction_binding": lambda t: instruction_binding_applies({"as_of": t}),
    "instruction_fill_allocation": lambda t: fill_allocation_applies({"as_of": t}),
    "memory_citations": lambda t: memory_citations_apply({"as_of": t}),
    "belief_updates": lambda t: belief_updates_apply({"as_of": t}),
    "admission_repair": lambda t: admission_repair_applies({"as_of": t}),
    "candidate_agenda_delta": lambda t: candidate_agenda_delta_applies({"as_of": t}),
    "self_set_goals": self_set_goals_apply,
    "quarantine_targets": lambda t: quarantine_targets_apply({"as_of": t}),
    "held_quantity_text": lambda t: held_quantity_text_applies({"as_of": t}),
    "thesis_company_figures": lambda t: company_figures_apply({"as_of": t}),
    "roll_against_mac_verdict": lambda t: roll_verdict_applies({"as_of": t}),
    "instruction_delete_evidence": lambda t: instruction_delete_evidence_applies(
        {"as_of": t}),
    "forecast_source_invalid": lambda t: source_invalid_applies({"as_of": t}),
    "put_cash_coverage": lambda t: put_cash_coverage_cutover_applies({"as_of": t}),
    "call_coverage": lambda t: call_coverage_cutover_applies({"as_of": t}),
    "buy_to_open": lambda t: buy_to_open_cutover_applies({"as_of": t}),
    "account_data": lambda t: account_data_cutover_applies({"as_of": t}),
    "thesis_record_refusal": lambda t: thesis_record_refusal_applies(
        {"as_of": t}),
}


def at(rev_id: str, seconds: int) -> datetime:
    return ca._instant(ca.revision(rev_id).eligible_at()) + timedelta(seconds=seconds)


def iso(rev_id: str, seconds: int) -> str:
    return ca.iso(at(rev_id, seconds))


def seed() -> dict:
    return {"schema_version": 1, "record_version": 1, "revisions": {
        rev.id: {"eligible_at": rev.eligible_at(), "events": []}
        for rev in ca.REVISIONS}}


def discrimination(rev_id: str, *, seconds: int = 50,
                   result: str = ca.PASSED,
                   reverses: str = ca.PASSED) -> dict:
    return {"event": ca.DISCRIMINATION, "at": iso(rev_id, seconds),
            "evidence_ids": ["cycle-z"], "result": result,
            "rollback_reverses": reverses,
            "detail": "would_refuse cycle-z; rollback reverses 1 of 1"}


def lifecycle(rev_id: str, *, activate_at: int = 60,
              rollback_at: int | None = None, mode: str = ca.RESTORE_PRIOR,
              canary_result: str = ca.PASSED) -> list[dict]:
    events = [
        {"event": ca.CANARY, "at": iso(rev_id, 50), "evidence_id": "cycle-a",
         "evidence_as_of": iso(rev_id, 10), "result": canary_result,
         "detail": "no new refusal"},
        {"event": ca.ROLLBACK_EXERCISE, "at": iso(rev_id, 50),
         "evidence_id": "cycle-a", "result": ca.PASSED, "detail": "equal"},
        discrimination(rev_id),
        {"event": ca.ACTIVATE, "at": iso(rev_id, activate_at),
         "effective_from": iso(rev_id, activate_at), "canary": "cycle-a",
         "rollback_exercise": "cycle-a"},
    ]
    if rollback_at is not None:
        events.append({"event": ca.ROLLBACK, "at": iso(rev_id, rollback_at),
                       "effective_from": iso(rev_id, rollback_at), "mode": mode,
                       "reason": "canary regression"})
    return events


def record_with(rev_id: str, events: list[dict]) -> dict:
    data = seed()
    data["revisions"][rev_id]["events"] = events
    return data


def discriminated(event: dict) -> bool:
    return event["event"] == ca.DISCRIMINATION and (
        event["result"], event["rollback_reverses"]) == (ca.PASSED, ca.PASSED)


class SeedRecordTests(unittest.TestCase):
    def test_committed_record_is_valid_and_activates_only_after_canary(self):
        data = json.loads((ROOT / ca.RECORD_PATH).read_text(encoding="utf-8"))
        problems, state = ca.validate_record(data)
        self.assertEqual(problems, [])
        self.assertEqual(set(data["revisions"]), set(ca.REVISIONS_BY_ID))
        # After every committed activation, so each one reads as active.
        later = max([datetime(2026, 11, 15, tzinfo=timezone.utc)] + [
            datetime.fromisoformat(e["effective_from"].replace("Z", "+00:00"))
            + timedelta(seconds=1)
            for value in data["revisions"].values()
            for e in value["events"] if e["event"] == ca.ACTIVATE])
        grandfathered = set()
        for rev in ca.REVISIONS:
            with self.subTest(rev.id):
                events = data["revisions"][rev.id]["events"]
                activated = any(e["event"] == ca.ACTIVATE for e in events)
                if rev.kind == ca.PROTECTED or activated:
                    expected = "active"
                else:
                    expected = "eligible_not_active"
                self.assertEqual(ca.revision_status(rev.id, later, state), expected)
                if rev.kind == ca.PROTECTED or not activated:
                    continue
                for index, event in enumerate(events):
                    if event["event"] != ca.ACTIVATE:
                        continue
                    passed = {e["event"] for e in events[:index]
                              if e.get("result") == "passed"}
                    self.assertTrue({"canary", "rollback_exercise"} <= passed)
                    # A discrimination that changed the outcome and was
                    # reversed by a rollback comes before the activation;
                    # only the two activations recorded before that rule
                    # carry theirs afterwards (backfill).
                    if (rev.id, event["at"]) in ca.ACTIVATED_BEFORE_DISCRIMINATION:
                        grandfathered.add((rev.id, event["at"]))
                        self.assertTrue(any(map(discriminated, events[index:])))
                    else:
                        self.assertTrue(any(map(discriminated, events[:index])))
                self.assertTrue(ca.discrimination_in_force(events))
        self.assertEqual(grandfathered, set(ca.ACTIVATED_BEFORE_DISCRIMINATION))
        self.assertFalse(ca.RECORD_PATH.as_posix().startswith("host_staging/"))


class GateTests(unittest.TestCase):
    def test_every_gate_needs_activation_except_protected(self):
        for rev_id, gate in GATES.items():
            rev = ca.revision(rev_id)
            with self.subTest(rev_id):
                with ca.state_override(ca.EMPTY_STATE):
                    self.assertFalse(gate(iso(rev_id, 0)))
                    self.assertEqual(gate(iso(rev_id, 120)), rev.kind == ca.PROTECTED)
                _, state = ca.validate_record(record_with(
                    rev_id, [] if rev.kind == ca.PROTECTED else lifecycle(rev_id)))
                with ca.state_override(state):
                    self.assertEqual(gate(iso(rev_id, 60)), rev.kind == ca.PROTECTED)
                    self.assertTrue(gate(iso(rev_id, 61)))
        self.assertEqual(set(GATES), set(ca.REVISIONS_BY_ID))

    def test_rollback_restores_the_prior_rule_for_later_cycles_only(self):
        _, state = ca.validate_record(record_with(
            "miss_scoring", lifecycle("miss_scoring", rollback_at=100)))
        with ca.state_override(state):
            self.assertFalse(miss_scoring_applies(iso("miss_scoring", 30)))
            self.assertTrue(miss_scoring_applies(iso("miss_scoring", 100)))
            self.assertFalse(miss_scoring_applies(iso("miss_scoring", 101)))

    def test_reactivation_after_rollback_opens_a_new_interval(self):
        events = lifecycle("reopen_links", rollback_at=100)
        events.append({"event": ca.ACTIVATE, "at": iso("reopen_links", 200),
                       "effective_from": iso("reopen_links", 200),
                       "canary": "cycle-a", "rollback_exercise": "cycle-a"})
        problems, state = ca.validate_record(record_with("reopen_links", events))
        self.assertEqual(problems, [])
        with ca.state_override(state):
            self.assertFalse(reopen_links_published(at("reopen_links", 150)))
            self.assertTrue(reopen_links_published(at("reopen_links", 201)))


class RecordValidationTests(unittest.TestCase):
    def problems(self, rev_id: str, events: list[dict]) -> list[str]:
        return ca.validate_record(record_with(rev_id, events))[0]

    def test_activation_requires_a_passed_canary_and_rollback_exercise(self):
        events = lifecycle("admission_repair")
        self.assertEqual(self.problems("admission_repair", events), [])
        self.assertIn("activation_without_canary:admission_repair:2",
                      self.problems("admission_repair", events[1:]))
        self.assertIn("activation_without_rollback_exercise:admission_repair:2",
                      self.problems("admission_repair", [events[0], *events[2:]]))
        self.assertIn("activation_without_canary:admission_repair:3",
                      self.problems("admission_repair", lifecycle(
                          "admission_repair", canary_result=ca.FAILED)))

    def test_activation_requires_the_latest_discrimination_to_pass(self):
        canary, exercise, passed, activate = lifecycle("belief_updates")
        failed = discrimination("belief_updates", seconds=55, result=ca.FAILED)
        not_reversed = discrimination("belief_updates", reverses=ca.FAILED)
        for events in ([canary, exercise, activate],
                       [canary, exercise, not_reversed, activate],
                       [canary, exercise, passed, failed, activate]):
            with self.subTest(events=[e["event"] for e in events]):
                self.assertEqual(self.problems("belief_updates", events), [
                    f"activation_without_discrimination:belief_updates:"
                    f"{len(events) - 1}"])
        self.assertEqual(self.problems("belief_updates", [
            canary, exercise, failed | {"at": iso("belief_updates", 50)},
            passed, activate]), [])
        for broken in ({"evidence_ids": []}, {"evidence_ids": "cycle-z"},
                       {"evidence_ids": [""]}, {"rollback_reverses": "yes"},
                       {"detail": "x" * (ca.MAX_TEXT + 1)}):
            with self.subTest(broken=broken):
                self.assertIn("discrimination_invalid:belief_updates:2",
                              self.problems("belief_updates", [
                                  canary, exercise, passed | broken, activate]))

    def test_canary_must_be_after_eligibility_and_changes_never_backdated(self):
        early = lifecycle("instruction_evidence")
        early[0]["evidence_as_of"] = iso("instruction_evidence", 0)
        self.assertIn("canary_before_eligibility:instruction_evidence:0",
                      self.problems("instruction_evidence", early))
        backdated = lifecycle("instruction_evidence")
        backdated[3]["effective_from"] = iso("instruction_evidence", 55)
        self.assertIn("effective_from_invalid:instruction_evidence:3",
                      self.problems("instruction_evidence", backdated))

    def test_any_problem_turns_every_gated_revision_off(self):
        data = record_with("miss_scoring", lifecycle("miss_scoring"))
        data["revisions"]["reopen_links"]["events"] = lifecycle("reopen_links")[1:]
        problems, state = ca.validate_record(data)
        self.assertTrue(problems)
        self.assertFalse(ca.revision_active(
            "miss_scoring", at("miss_scoring", 120), state=state))
        self.assertTrue(ca.revision_active(
            "account_data", at("account_data", 1), state=state))

    def test_eligibility_must_match_the_code(self):
        data = seed()
        data["revisions"]["belief_updates"]["eligible_at"] = "2026-10-01T00:00:00Z"
        self.assertIn("eligible_at_mismatch:belief_updates",
                      ca.validate_record(data)[0])


class ProtectedInvariantTests(unittest.TestCase):
    def test_no_record_can_disable_a_protected_invariant(self):
        rollback_everything = seed()
        for rev in ca.REVISIONS:
            rollback_everything["revisions"][rev.id]["events"] = lifecycle(
                rev.id, rollback_at=100, mode=ca.WAIT)
        records = [
            rollback_everything,
            {"schema_version": 1, "record_version": 1,
             "revisions": {"put_cash_coverage": {"eligible_at": "x", "events": []}}},
            "not json at all",
            {},
        ]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "operator").mkdir()
            for record in records:
                text = record if isinstance(record, str) else json.dumps(record)
                (root / ca.RECORD_PATH).write_text(text, encoding="utf-8")
                with self.subTest(record=str(record)[:60]), ca.state_override(None):
                    probes = ca.protected_invariant_probes(root)
                    self.assertEqual(set(probes), set(ca.PROTECTED_INVARIANTS))
                    self.assertTrue(all(probes.values()), probes)
        problems = ca.validate_record(rollback_everything)[0]
        for rev in ca.REVISIONS:
            if rev.kind == ca.PROTECTED:
                self.assertIn(f"protected_not_controllable:{rev.id}:1", problems)

    def test_cli_refuses_to_activate_or_roll_back_a_protected_revision(self):
        now = at("call_coverage", 300)
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)
            (repo / "operator").mkdir()
            (repo / ca.RECORD_PATH).write_text(json.dumps(seed()))
            with self.assertRaisesRegex(cli.CliError, "never disable"):
                cli.rollback(repo, "call_coverage", "broken", now=now)
            with self.assertRaisesRegex(cli.CliError, "protected"):
                cli.activate(repo, "buy_to_open", "cycle-a", now=now)
            self.assertEqual(json.loads((repo / ca.RECORD_PATH).read_text()), seed())


class NextRunTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "operator").mkdir()

    def write(self, data: dict) -> None:
        (self.root / ca.RECORD_PATH).write_text(json.dumps(data), encoding="utf-8")

    def test_a_rollback_written_to_the_record_applies_to_the_next_read(self):
        self.write(record_with("quarantine_targets", lifecycle("quarantine_targets")))
        observed = at("quarantine_targets", 500)
        with ca.state_override(None):
            self.assertTrue(ca.revision_active(
                "quarantine_targets", observed, profile_root=self.root))
            self.write(record_with("quarantine_targets", lifecycle(
                "quarantine_targets", rollback_at=400, mode=ca.WAIT)))
            self.assertFalse(ca.revision_active(
                "quarantine_targets", observed, profile_root=self.root))
            view = ca.host_view(observed, self.root)
            ids = ca.host_view(observed, self.root, words=False)
        self.assertEqual(len(ids["wait"]), 1)
        self.assertTrue(ids["wait"][0].startswith(
            "quarantine_targets (after 2026-10-31): "))
        self.assertIn("WAIT: canary regression", view["wait"][0])
        self.assertIn("account_data (after 2026-10-31)", ids["active"])
        self.assertTrue(any(row.startswith("miss_scoring (after 2026-10-30): ")
                            for row in ids["eligible_not_active"]))
        self.assertEqual(view["rule"], ca.HOST_RULE)

    def test_missing_record_activates_nothing(self):
        with ca.state_override(None):
            self.assertFalse(ca.revision_active(
                "miss_scoring", at("miss_scoring", 5), profile_root=self.root))
            with chdir(self.root), patch.dict(
                    os.environ, {"SOVEREIGN_PROFILE_DIR": str(self.root)}):
                self.assertFalse(miss_scoring_applies(iso("miss_scoring", 5)))
                self.assertTrue(account_data_cutover_applies(
                    {"as_of": iso("account_data", 5)}))


class CliTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name) / "repo"
        self.profile = Path(temp.name) / "profile"
        (self.repo / "operator").mkdir(parents=True)
        (self.repo / ca.RECORD_PATH).write_text(json.dumps(seed()))
        for name in ("audit", "host_input"):
            (self.profile / name).mkdir(parents=True)
        self.now = at("memory_citations", 3600)
        # Synthetic receipts carry no hash chain; read them plainly.
        journal = patch.object(cli, "read_journal", cli.read_receipts)
        journal.start()
        self.addCleanup(journal.stop)

    def receipt(self, cycle_id: str, created_at: datetime, as_of: datetime) -> None:
        record = {"record_type": "cycle_receipt", "created_at": ca.iso(created_at),
                  "payload": {"cycle_id": cycle_id, "status": "completed",
                              "mode": cli.FULL_REVIEW_MODE,
                              "started_at": ca.iso(created_at),
                              "admission_warnings": []}}
        with (self.profile / cli.JOURNAL_PATH).open("a") as handle:
            handle.write(json.dumps(record) + "\n")
        (self.profile / "host_input" / f"{cycle_id}.json").write_text(
            json.dumps({"as_of": ca.iso(as_of)}))

    def fake_admit(self, refused_when_active: bool):
        def admit(_path, _records, _now):
            active = ca.revision_active(
                "memory_citations", at("memory_citations", 3000))
            return {"refused": active and refused_when_active,
                    "integrity_errors": ["x"] if active and refused_when_active else [],
                    "quality_warnings": ["memory_citation_unknown_id:1"] if active else [],
                    "receipt_warnings": [], "evidence_advisories": [],
                    "quarantine_actions": [], "data_sha256": "d"}
        return admit

    def test_canary_record_activate_rollback_and_status(self):
        self.receipt("cycle-c", at("memory_citations", 3100), at("memory_citations", 3000))
        with ca.state_override(None), patch.object(cli, "_admit", self.fake_admit(False)):
            result = cli.canary(self.profile, self.repo, "memory_citations", "cycle-c")
            self.assertEqual((result["canary"], result["rollback_exercise"]),
                             (ca.PASSED, ca.PASSED))
            self.assertEqual(result["warnings_added"], ["memory_citation_unknown_id:1"])
            cli.record_canary(self.repo, result, now=self.now)
            with self.assertRaisesRegex(cli.CliError,
                                        "activation_without_discrimination"):
                cli.activate(self.repo, "memory_citations", "cycle-c", now=self.now)
            found = cli.discriminate(self.profile, self.repo, "memory_citations",
                                     now=self.now)
            self.assertEqual((found["discrimination"], found["rollback_reverses"],
                              found["evidence_ids"]),
                             (ca.PASSED, ca.PASSED, ["cycle-c"]))
            cli.record_discrimination(self.repo, found, now=self.now)
            cli.activate(self.repo, "memory_citations", "cycle-c", now=self.now)
            later = self.now + timedelta(hours=1)
            report = cli.status(self.repo, self.profile, later)
            row = next(row for row in report["revisions"]
                       if row["revision"] == "memory_citations")
            self.assertEqual((row["status"], row["canary"], row["discrimination"],
                              row["discrimination_evidence"]),
                             ("active", "cycle-c", ca.PASSED, ["cycle-c"]))
            cli.rollback(self.repo, "memory_citations", "drops real ids",
                         now=later)
            self.receipt("cycle-d", later + timedelta(minutes=5),
                         later + timedelta(minutes=4))
            report = cli.status(self.repo, self.profile, later + timedelta(hours=1))
        self.assertEqual(report["rollback_checks"][0]["next_run"], "cycle-d")
        self.assertTrue(report["rollback_checks"][0]["effective"])
        self.assertEqual(report["falsifiers"], dict.fromkeys(cli.FALSIFIERS, 0))
        self.assertEqual(report["exit_code"], 0)

    def test_a_passing_canary_on_a_run_the_revision_ignores_cannot_activate(self):
        """The enforcement is a no-op: the canary passes, the revision
        changes nothing, so there is no discrimination to activate on."""
        self.receipt("cycle-c", at("memory_citations", 3100), at("memory_citations", 3000))

        def no_op(_path, _records, _now):
            return {"refused": False, "integrity_errors": [],
                    "quality_warnings": [], "receipt_warnings": [],
                    "evidence_advisories": [], "quarantine_actions": [],
                    "data_sha256": "d"}

        with ca.state_override(None), patch.object(cli, "_admit", no_op):
            result = cli.canary(self.profile, self.repo, "memory_citations", "cycle-c")
            self.assertEqual((result["canary"], result["rollback_exercise"]),
                             (ca.PASSED, ca.PASSED))
            cli.record_canary(self.repo, result, now=self.now)
            found = cli.discriminate(self.profile, self.repo, "memory_citations",
                                     now=self.now)
            self.assertEqual((found["discrimination"], found["evidence_ids"]),
                             (ca.FAILED, ["cycle-c"]))
            cli.record_discrimination(self.repo, found, now=self.now)
            with self.assertRaisesRegex(cli.CliError,
                                        "activation_without_discrimination"):
                cli.activate(self.repo, "memory_citations", "cycle-c", now=self.now)
            report = cli.status(self.repo, self.profile, self.now)
        row = next(row for row in report["revisions"]
                   if row["revision"] == "memory_citations")
        self.assertEqual((row["status"], row["discrimination"]),
                         ("eligible_not_active", ca.FAILED))

    def test_a_refusing_canary_cannot_activate(self):
        self.receipt("cycle-c", at("memory_citations", 3100), at("memory_citations", 3000))
        with ca.state_override(None), patch.object(cli, "_admit", self.fake_admit(True)):
            result = cli.canary(self.profile, self.repo, "memory_citations", "cycle-c")
            self.assertEqual(result["canary"], ca.FAILED)
            cli.record_canary(self.repo, result, now=self.now)
            with self.assertRaisesRegex(cli.CliError, "activation_without_canary"):
                cli.activate(self.repo, "memory_citations", "cycle-c", now=self.now)

    def test_a_run_after_rollback_still_under_the_rule_is_a_falsifier(self):
        data = record_with("miss_scoring", lifecycle("miss_scoring", rollback_at=100))
        (self.repo / ca.RECORD_PATH).write_text(json.dumps(data))
        self.receipt("cycle-e", at("miss_scoring", 160), at("miss_scoring", 90))
        with ca.state_override(None):
            report = cli.status(self.repo, self.profile, at("miss_scoring", 200))
        self.assertEqual(report["falsifiers"]["rollbacks_not_effective_next_run"], 1)
        self.assertEqual(report["exit_code"], 1)


    def test_an_activation_from_before_the_rule_is_a_falsifier_until_backfilled(self):
        committed = json.loads((ROOT / ca.RECORD_PATH).read_text(encoding="utf-8"))
        events = [event for event in
                  committed["revisions"]["thesis_required_sale"]["events"]
                  if event["event"] != ca.DISCRIMINATION]
        now = datetime(2026, 10, 30, 12, tzinfo=timezone.utc)

        def report(events):
            (self.repo / ca.RECORD_PATH).write_text(json.dumps(
                record_with("thesis_required_sale", events)))
            result = cli.status(self.repo, None, now)
            return (result["falsifiers"]["activations_without_discrimination"],
                    result["exit_code"], result)

        count, exit_code, result = report(events)
        self.assertEqual((count, exit_code), (1, 1))
        self.assertEqual(result["record_problems"], [])
        self.assertIn("activations_without_discrimination=1",
                      cli.render_status(result))
        backfill = {"event": ca.DISCRIMINATION, "at": "2026-10-30T10:00:00Z",
                    "evidence_ids": ["cycle-20261028T152713Z-qwjjpremium1"],
                    "result": ca.PASSED, "rollback_reverses": ca.PASSED,
                    "detail": "rollback reverses 1 of 1 changed"}
        self.assertEqual(report([*events, backfill])[:2], (0, 0))
        failed = {**backfill, "at": "2026-10-30T11:00:00Z",
                  "result": ca.FAILED}
        self.assertEqual(report([*events, backfill, failed])[:2], (1, 1))
        # The same activation at any other instant is a record problem.
        moved = [*events[:-1], {**events[-1], "at": "2026-10-30T07:42:00Z",
                                "effective_from": "2026-10-30T07:42:00Z"}]
        count, exit_code, result = report(moved)
        self.assertEqual((count, exit_code), (1, 1))
        self.assertEqual(result["record_problems"],
                         ["activation_without_discrimination:"
                          "thesis_required_sale:2"])


SALE_CASE = "synthetic:sale-without-thesis"


def discrimination_cases(_profile, _records):
    """The synthetic negative case DiscriminationTests registers for
    thesis_required_sale: a new covered call citing no thesis, with an
    empty journal."""
    from runtime.test_thesis_required_sale import covered_call

    value = covered_call()
    return [{"id": SALE_CASE, "at": "2026-09-17T16:30:00Z",
             "input": f"{value['cycle_id']}.semantic.json",
             "semantic": value, "records": []}]


class DiscriminationTests(unittest.TestCase):
    """A canary on a run without a sale cannot show that R1 refuses; the
    discrimination admits a sale without a thesis through the real staged
    intake, so R1 replaced by a no-op cannot be activated."""

    NOW = datetime(2026, 10, 30, 12, tzinfo=timezone.utc)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name) / "repo"
        self.profile = Path(temp.name) / "profile"
        (self.repo / "operator").mkdir(parents=True)
        (self.profile / "audit").mkdir(parents=True)
        (self.profile / "host_input").mkdir()
        (self.profile / "host_input" / ".promotion_policy.json").write_text(
            json.dumps({"schema_version": 1, "legacy_files": []}))
        record = seed()
        record["revisions"]["thesis_required_sale"]["events"] = [
            {"event": ca.CANARY, "at": "2026-10-30T06:00:00Z",
             "evidence_id": "cycle-a", "evidence_as_of": "2026-10-30T05:00:00Z",
             "result": ca.PASSED, "detail": "no new refusal"},
            {"event": ca.ROLLBACK_EXERCISE, "at": "2026-10-30T06:00:00Z",
             "evidence_id": "cycle-a", "result": ca.PASSED, "detail": "equal"}]
        (self.repo / ca.RECORD_PATH).write_text(json.dumps(record))
        for patcher in (patch.object(cli, "read_journal", cli.read_receipts),
                        patch.dict(cli.SYNTHETIC_CASES,
                                   {"thesis_required_sale": __name__})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def discriminate_then_activate(self) -> dict:
        result = cli.discriminate(self.profile, self.repo,
                                  "thesis_required_sale", now=self.NOW)
        cli.record_discrimination(self.repo, result, now=self.NOW)
        cli.activate(self.repo, "thesis_required_sale", "cycle-a", now=self.NOW)
        return result

    def status(self) -> dict:
        report = cli.status(self.repo, None, self.NOW + timedelta(hours=1))
        return next(row for row in report["revisions"]
                    if row["revision"] == "thesis_required_sale")

    def test_protected_account_data_discriminates_without_recording_activation(self):
        result = cli.discriminate(self.profile, self.repo, "account_data",
                                  now=self.NOW, hours=0)
        [case] = result["cases"]
        self.assertEqual((result["discrimination"], result["rollback_reverses"]),
                         (ca.PASSED, ca.PASSED))
        self.assertEqual(case["candidate"], "synthetic:lifecycle-raw-positions")
        self.assertEqual(case["change"], "would_refuse")
        self.assertFalse(case["off"]["refused"])
        self.assertTrue(case["on"]["refused"])
        self.assertEqual(case["off"], case["rolled_back"])
        self.assertTrue(any("position_quantity:/instruction_lifecycle_updates"
                            in error for error in case["refusals_added"]))
        with self.assertRaisesRegex(cli.CliError, "read-only"):
            cli.record_discrimination(self.repo, result, now=self.NOW)
        with patch("runtime.account_data_cutover.private_account_data_errors",
                   return_value=[]), patch(
                "runtime.staged_intake.private_account_data_errors",
                return_value=[]), patch(
                "runtime.run_host_cycle.private_account_data_errors",
                return_value=[]):
            without = cli.discriminate(self.profile, self.repo, "account_data",
                                       now=self.NOW, hours=0)
        self.assertEqual(without["discrimination"], ca.FAILED)

    def test_the_real_check_discriminates_and_activates(self):
        result = self.discriminate_then_activate()
        [case] = result["cases"]
        self.assertEqual((case["candidate"], case["replayed_from"],
                          case["change"], case["refusals_added"]),
                         (SALE_CASE, "synthetic", "would_refuse",
                          ["sale_without_current_thesis:no_thesis:QWK"]))
        self.assertIn("sale_without_current_thesis:no_thesis:QWK",
                      case["off"]["warnings"])
        self.assertEqual(case["rolled_back"], case["off"])
        self.assertIsNotNone(case["off"]["data_sha256"])
        self.assertEqual((result["discrimination"], result["rollback_reverses"],
                          result["evidence_ids"]),
                         (ca.PASSED, ca.PASSED, [SALE_CASE]))
        self.assertEqual((self.status()["status"], self.status()["discrimination"]),
                         ("active", ca.PASSED))
        # Nothing stays moved: the code date is back.
        from runtime import thesis_required_sale as trs
        self.assertEqual(trs.THESIS_REQUIRED_SALE_EFFECTIVE_AT,
                         "2026-10-30T00:00:00Z")

    def test_the_check_replaced_by_a_no_op_cannot_activate(self):
        with patch("runtime.run_host_cycle.sale_without_thesis_errors",
                   lambda *_args: []):
            with self.assertRaisesRegex(cli.CliError,
                                        "activation_without_discrimination"):
                self.discriminate_then_activate()
        events = json.loads((self.repo / ca.RECORD_PATH).read_text())[
            "revisions"]["thesis_required_sale"]["events"]
        self.assertEqual([e["event"] for e in events],
                         [ca.CANARY, ca.ROLLBACK_EXERCISE, ca.DISCRIMINATION])
        self.assertEqual((events[-1]["result"], events[-1]["evidence_ids"]),
                         (ca.FAILED, [SALE_CASE]))
        self.assertEqual((self.status()["status"], self.status()["discrimination"]),
                         ("eligible_not_active", ca.FAILED))

    def test_an_unrelated_window_warning_never_stands_in_for_a_synthetic_case(self):
        """Window mode: one other candidate in the window changes (a
        warning), the registered synthetic case does not (R1 replaced by a
        no-op). The discrimination fails and names the synthetic case."""
        cycle_id = "cycle-20261029T095000Z-memo1"
        started = "2026-10-29T10:00:00+00:00"
        with (self.profile / cli.JOURNAL_PATH).open("w") as handle:
            handle.write(json.dumps({
                "record_type": "cycle_receipt", "created_at": started,
                "payload": {"cycle_id": cycle_id, "status": "completed",
                            "mode": cli.FULL_REVIEW_MODE,
                            "started_at": started}}) + "\n")
        sources = self.profile / cli.ACCEPTED_SOURCES
        sources.mkdir(parents=True)
        (sources / f"{cycle_id}.semantic-{'a' * 64}.json").write_text(
            json.dumps({"as_of": "2026-10-29T09:50:00Z"}))
        real = cli._admit_row

        def admit(row, profile, records):
            """The synthetic case through the real intake; the window
            candidate warns whenever the revision is active for it."""
            if row["recorded"] == "synthetic":
                return real(row, profile, records)
            data = json.loads(Path(row["semantic"]).read_text())
            return {"refused": False, "codes": [], "data_sha256": "d",
                    "warnings": ["unrelated_warning:1"]
                    if thesis_required_sale_applies(data) else []}

        def discriminate():
            return cli.discriminate(self.profile, self.repo,
                                    "thesis_required_sale", now=self.NOW)

        with patch.object(cli, "_admit_row", admit):
            control = discriminate()
            with patch("runtime.run_host_cycle.sale_without_thesis_errors",
                       lambda *_args: []):
                result = discriminate()
                with self.assertRaisesRegex(
                        cli.CliError, "activation_without_discrimination"):
                    cli.record_discrimination(self.repo, result, now=self.NOW)
                    cli.activate(self.repo, "thesis_required_sale", "cycle-a",
                                 now=self.NOW)
        self.assertEqual((control["discrimination"], control["evidence_ids"]),
                         (ca.PASSED, [cycle_id, SALE_CASE]))
        changes = {row["candidate"]: row["change"] for row in result["cases"]}
        self.assertEqual(changes, {cycle_id: "warned", SALE_CASE: "unchanged"})
        self.assertEqual((result["discrimination"], result["evidence_ids"]),
                         (ca.FAILED, [SALE_CASE, cycle_id]))
        self.assertIn(f"unchanged {SALE_CASE}", result["detail"])
        self.assertEqual((self.status()["status"], self.status()["discrimination"]),
                         ("eligible_not_active", ca.FAILED))

    def test_the_dry_run_sees_the_call_coverage_run_one_adds(self):
        """call_coverage acts after admission (run_one), so a dry run of the
        admission alone would report it as changing nothing."""
        from runtime.book_events import STATE_DIR_ENV
        from runtime.test_call_coverage import call_sale
        from runtime.test_put_cash_coverage_cutover import PUT_ID, book

        cycle_id = "cycle-20260917T160000Z-call1"
        started = "2026-09-17T16:30:00+00:00"
        with (self.profile / cli.JOURNAL_PATH).open("w") as handle:
            for row in [*book("covered"), {
                    "record_type": "cycle_receipt", "created_at": started,
                    "payload": {"cycle_id": cycle_id, "status": "completed",
                                "mode": cli.FULL_REVIEW_MODE,
                                "started_at": started}}]:
                handle.write(json.dumps(row) + "\n")
        sources = self.profile / cli.ACCEPTED_SOURCES
        sources.mkdir(parents=True)
        (sources / f"{cycle_id}.semantic-{'a' * 64}.json").write_text(
            json.dumps({**call_sale(), "cycle_id": cycle_id}))
        with patch.dict("os.environ", {STATE_DIR_ENV: str(
                self.profile / "no-flex-state")}):
            result = cli.dry_run(
                self.profile, self.repo, ["call_coverage"],
                now=datetime(2026, 9, 18, 12, tzinfo=timezone.utc))
        [block] = result["revisions"]
        [row] = block["rows"]
        self.assertEqual((row["change"], row["warnings_added"]), (
            "warned", [f"call_coverage_unknown:no_capacity:QWK:{PUT_ID}"]))
        self.assertTrue(row["replay_matches_record"])

    def test_a_named_case_is_its_latest_admission_that_can_be_replayed(self):
        """rollcensus1 (2026-10-29): the cycle was accepted, then a later
        pass refused its canonical input and no archive was kept. --case
        must replay the accepted admission, not report the case unchanged."""
        cycle_id = "cycle-20261029T145500Z-roll1"
        started = "2026-10-29T15:08:32.018000+00:00"
        refused_at = "2026-10-29T15:08:32.151000+00:00"
        with (self.profile / cli.JOURNAL_PATH).open("w") as handle:
            for row in [
                    {"record_type": "cycle_receipt", "created_at": started,
                     "payload": {"cycle_id": cycle_id, "status": "completed",
                                 "mode": cli.FULL_REVIEW_MODE,
                                 "started_at": started}},
                    {"record_type": "host_input_refusal",
                     "created_at": refused_at,
                     "payload": {"at": refused_at, "input": f"{cycle_id}.json",
                                 "candidate_id": f"{cycle_id}.json@sha256:"
                                                 f"{'b' * 64}"}}]:
                handle.write(json.dumps(row) + "\n")
        sources = self.profile / cli.ACCEPTED_SOURCES
        sources.mkdir(parents=True)
        source = sources / f"{cycle_id}.semantic-{'a' * 64}.json"
        source.write_text(json.dumps({"as_of": "2026-10-29T15:07:27Z"}))

        def admit(row, _profile, _records):
            if row.get("semantic") is None:
                return None
            data = json.loads(Path(row["semantic"]).read_text())
            return {"refused": False, "codes": [], "data_sha256": "d",
                    "warnings": ["roll_warning:1"]
                    if thesis_required_sale_applies(data) else []}

        def discriminate():
            return cli.discriminate(self.profile, self.repo,
                                    "thesis_required_sale", now=self.NOW,
                                    cases=[cycle_id])

        with patch.object(cli, "_admit_row", admit):
            result = discriminate()
            [case] = result["cases"]
            self.assertEqual((case["recorded"], case["replayed_from"],
                              case["change"]),
                             ("accepted", "semantic", "warned"))
            self.assertEqual((result["discrimination"],
                              result["rollback_reverses"]),
                             (ca.PASSED, ca.PASSED))
            # Only the archive-less refusal left: named, never "unchanged".
            source.unlink()
            result = discriminate()
        [case] = result["cases"]
        self.assertEqual((case["recorded"], case["change"]),
                         ("refused", "not_replayed"))
        self.assertEqual(result["discrimination"], ca.FAILED)
        self.assertIn(f"not replayed {cycle_id}", result["detail"])
        self.assertNotIn(f"unchanged {cycle_id}", result["detail"])

    def test_named_cases_must_each_change_and_other_protected_has_no_case(self):
        with self.assertRaisesRegex(cli.CliError, "no accepted full review"):
            cli.discriminate(self.profile, self.repo, "thesis_required_sale",
                             now=self.NOW, cases=["cycle-missing"])
        result = cli.discriminate(self.profile, self.repo, "call_coverage",
                                  now=self.NOW)
        self.assertEqual(result["discrimination"], ca.FAILED)
        with self.assertRaisesRegex(cli.CliError, "read-only"):
            cli.record_discrimination(self.repo, result, now=self.NOW)


class DryRunTests(unittest.TestCase):
    """dry-run: the last 48 hours replayed as if each revision were active,
    so an activation on its date has evidence before its canary."""

    NOW = datetime(2026, 10, 29, 13, 0, tzinfo=timezone.utc)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name) / "repo"
        self.profile = Path(temp.name) / "profile"
        (self.repo / "operator").mkdir(parents=True)
        (self.repo / ca.RECORD_PATH).write_text(json.dumps(seed()))
        for name in ("audit", "host_input", cli.ACCEPTED_SOURCES, cli.REJECTED):
            (self.profile / name).mkdir(parents=True)
        journal = patch.object(cli, "read_journal", cli.read_receipts)
        journal.start()
        self.addCleanup(journal.stop)

    def journal(self, record: dict) -> None:
        with (self.profile / cli.JOURNAL_PATH).open("a") as handle:
            handle.write(json.dumps(record) + "\n")

    def accepted(self, cycle_id: str, started: str, kind: str) -> None:
        self.journal({"record_type": "cycle_receipt", "created_at": started,
                      "payload": {"cycle_id": cycle_id, "status": "completed",
                                  "mode": cli.FULL_REVIEW_MODE,
                                  "started_at": started}})
        (self.profile / cli.ACCEPTED_SOURCES
         / f"{cycle_id}.semantic-{'a' * 64}.json").write_text(json.dumps(
             {"as_of": started, "kind": kind}))

    def refused(self, cycle_id: str, at_: str, kind: str) -> None:
        name = f"{cycle_id}.semantic.json"
        self.journal({"record_type": "host_input_refusal", "created_at": at_,
                      "payload": {"at": at_, "input": name,
                                  "candidate_id": f"{name}@sha256:{'b' * 64}"}})
        (self.profile / cli.REJECTED / f"{cycle_id}.semantic-{'b' * 64}.json"
         ).write_text(json.dumps({"as_of": at_, "kind": kind}))

    @staticmethod
    def admit(row, _profile, _records):
        """Each revision's real gate on the candidate's own as_of."""
        data = json.loads(Path(row["semantic"]).read_text())
        codes = []
        if data["kind"] == "sale" and thesis_required_sale_applies(data):
            codes.append("sale_without_current_thesis:no_thesis:XYZ")
        if data["kind"] == "manifest" and not manifest_best_effort_applies(data):
            codes.append("semantic_tool_manifest_action_unknown")
        warnings = (["tool_manifest_dropped:action_unknown:70"]
                    if data["kind"] == "manifest" and not codes else [])
        return {"refused": bool(codes), "codes": codes, "warnings": warnings}

    def test_delete_evidence_accepts_a_delete_proved_by_its_read_back(self):
        """cycle-20261029T165518Z-syn20's shape through the real
        validate_input: refused today, accepted with the revision on."""
        from runtime.run_host_cycle import validate_input
        from runtime.test_instruction_delete_evidence_cutover import census2

        cycle_id = "cycle-20261029T115518Z-census2"
        name = f"{cycle_id}.semantic.json"
        self.journal({"record_type": "host_input_refusal",
                      "created_at": "2026-10-29T12:14:45+00:00",
                      "payload": {"at": "2026-10-29T12:14:45+00:00",
                                  "input": name,
                                  "candidate_id": f"{name}@sha256:{'b' * 64}"}})
        (self.profile / cli.REJECTED / f"{cycle_id}.semantic-{'b' * 64}.json"
         ).write_text(json.dumps({**census2(),
                                  "as_of": "2026-10-29T11:55:18Z"}))

        def admit(row, _profile, _records):
            codes = validate_input(json.loads(Path(row["semantic"]).read_text()),
                                   row["input"])
            return {"refused": bool(codes), "codes": codes, "warnings": []}

        with patch.object(cli, "_admit_row", admit):
            result = cli.dry_run(self.profile, self.repo,
                                 ["instruction_delete_evidence"], now=self.NOW)
        [block] = result["revisions"]
        [row] = block["rows"]
        self.assertEqual((row["candidate"], row["change"],
                          row["refusals_removed"]),
                         (cycle_id, "would_accept",
                          ["instruction_deletion_requires_explicit_evidence:0"]))
        self.assertTrue(row["replay_matches_record"])

    def test_each_revision_replayed_as_if_active_over_the_window(self):
        self.accepted("cycle-20261028T150000Z-sale1",
                      "2026-10-28T15:10:00+00:00", "sale")
        self.refused("cycle-20261028T140000Z-roll1",
                     "2026-10-28T14:20:00+00:00", "manifest")
        self.accepted("cycle-20261029T110000Z-research1",
                      "2026-10-29T11:10:00+00:00", "research")
        # Outside the 48 hours.
        self.accepted("cycle-20261026T150000Z-old1",
                      "2026-10-26T15:10:00+00:00", "sale")
        record = (self.repo / ca.RECORD_PATH).read_text()
        with patch.object(cli, "_admit_row", self.admit):
            result = cli.dry_run(self.profile, self.repo, cli.DRY_RUN_DEFAULT,
                                 now=self.NOW)
        self.assertEqual((result["candidates"], result["accepted"],
                          result["refused"]), (3, 2, 1))
        blocks = {block["revision"]: block for block in result["revisions"]}

        def changes(revision):
            return [(row["candidate"], row["change"])
                    for row in blocks[revision]["rows"]]
        self.assertEqual(changes("thesis_required_sale"), [
            ("cycle-20261028T140000Z-roll1", "unchanged"),
            ("cycle-20261028T150000Z-sale1", "would_refuse"),
            ("cycle-20261029T110000Z-research1", "unchanged")])
        self.assertEqual(changes("manifest_best_effort"), [
            ("cycle-20261028T140000Z-roll1", "would_accept"),
            ("cycle-20261028T150000Z-sale1", "unchanged"),
            ("cycle-20261029T110000Z-research1", "unchanged")])
        [roll] = [row for row in blocks["manifest_best_effort"]["rows"]
                  if row["change"] == "would_accept"]
        self.assertEqual(roll["refusals_removed"],
                         ["semantic_tool_manifest_action_unknown"])
        for block in blocks.values():
            self.assertEqual(block["replays_differ_from_record"], 0)
        text = cli.render_dry_run(result)
        self.assertIn("would_refuse    cycle-20261028T150000Z-sale1 (recorded "
                      "accepted): +refuse sale_without_current_thesis:"
                      "no_thesis:XYZ", text)
        # Nothing stays changed: the code dates, the gates and the record.
        from runtime import thesis_required_sale as trs
        self.assertEqual(trs.THESIS_REQUIRED_SALE_EFFECTIVE_AT,
                         "2026-10-30T00:00:00Z")
        with ca.state_override(ca.EMPTY_STATE):
            self.assertFalse(thesis_required_sale_applies(
                {"as_of": "2026-10-31T00:00:00Z"}))
        self.assertEqual((self.repo / ca.RECORD_PATH).read_text(), record)

    def test_a_protected_revision_is_replayed_before_its_date(self):
        self.accepted("cycle-20261028T150000Z-put1",
                      "2026-10-28T15:10:00+00:00", "put")

        def admit(row, _profile, _records):
            data = json.loads(Path(row["semantic"]).read_text())
            flagged = put_cash_coverage_cutover_applies(data)
            return {"refused": False, "codes": [], "warnings":
                    ["put_cash_coverage_violation:x"] if flagged else []}

        with patch.object(cli, "_admit_row", admit):
            result = cli.dry_run(self.profile, self.repo,
                                 ["put_cash_coverage"], now=self.NOW)
        [block] = result["revisions"]
        self.assertEqual([(row["change"], row["warnings_added"])
                          for row in block["rows"]],
                         [("warned", ["put_cash_coverage_violation:x"])])
        from runtime import put_cash_coverage_cutover as pcc
        self.assertEqual(pcc.PUT_CASH_COVERAGE_CUTOVER_AT,
                         "2026-10-31T00:00:00Z")

    def test_refusal_codes_lose_pointers_and_detail(self):
        name = "cycle-x.semantic.json"
        self.assertEqual(cli._codes(
            f"ValueError: invalid_host_input:{name}:semantic_candidate_invalid:"
            "semantic_tool_manifest_action_unknown|/tool_manifest_report|x,"
            "account_attestation_invalid:portfolio:attestation:not_object",
            name), ["semantic_tool_manifest_action_unknown",
                    "account_attestation_invalid:portfolio:attestation:"
                    "not_object"])


if __name__ == "__main__":
    unittest.main()
