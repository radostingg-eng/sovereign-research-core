"""Self-set goals graded by the Mac (runtime/self_set_goals.py)."""

import json
import pathlib
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from .audit_store import AuditJournal
from .run_host_cycle import main, validate_input
from .self_set_goals import (
    GRADER_AGENT,
    mac_grading_summary,
    persist_goal_grades,
    persist_supersessions,
    planned_goal_grades,
    with_mac_grading,
)
from .test_run_host_cycle import full_cycle_input, goal_creation
from .work_order import build_work_order

CUTOVER = "runtime.self_set_goals.SELF_SET_GOALS_EFFECTIVE_AT"
PAST = "2026-09-01T00:00:00Z"
T0 = datetime(2026, 11, 2, 12, tzinfo=timezone.utc)


def iso(value):
    return value.isoformat().replace("+00:00", "Z")


def mac_goal(**over):
    """A create row for an allowlisted goal of full_cycle_input's cycle."""
    goal = {
        "goal_id": "goal-names",
        "statement": "Open new names into the funnel.",
        "success_metric": "new_names_opened",
        "direction": "higher_is_better",
        "metric_type": "controllable",
        "baseline": 0,
        "partial_target": 1,
        "success_target": 2,
        "counter_metric": "names_left_new",
        "counter_limit": 1,
        "falsified_if": "Fewer than 2 new names reach the ledger by the deadline.",
        "deadline": "2026-09-23T14:00:00Z",
    }
    goal.update(over)
    return goal_creation(**goal)


def creation_record(goal, at, cycle_id="cycle-goal"):
    return {
        "record_id": f"goal:{goal['goal_id']}",
        "record_type": "goal_event",
        "created_at": iso(at),
        "payload": {
            "goal_id": goal["goal_id"], "event": "created", "status": "open",
            "opened_at": goal["created_at"], "source_cycle_id": cycle_id,
            "goal": goal,
        },
    }


def opportunity(name, at, state="screened"):
    return {
        "record_id": f"opportunity-event:{name}-{iso(at)}",
        "record_type": "opportunity_event",
        "created_at": iso(at),
        "payload": {
            "identity": {"instrument": name.lower(),
                         "instrument_type": "equity"},
            "from_state": None, "to_state": state,
        },
    }


def grading_goal(**over):
    goal = mac_goal(created_at=iso(T0), deadline=iso(T0 + timedelta(days=7)),
                    caused_by=["finding:x"])["goal"]
    goal.update(over)
    return goal


class FakeJournal:
    def __init__(self, records):
        self.records = list(records)

    def read(self):
        return list(self.records)

    def append_idempotent(self, *, record_id, record_type, agent, caused_by,
                          payload):
        record = {"record_id": record_id, "record_type": record_type,
                  "agent": agent, "caused_by": list(caused_by),
                  "payload": payload, "created_at": iso(T0 + timedelta(days=30))}
        self.records.append(record)
        return record, True


def goal_errors(errors):
    return sorted(e for e in errors if e.startswith("goal_"))


class AdmissionTests(unittest.TestCase):
    def validate(self, rows, records=()):
        return goal_errors(validate_input(
            full_cycle_input(goal_observations=rows), "v2.json",
            records=list(records)))

    def test_allowlisted_goal_is_admitted_after_the_cutover(self):
        with patch(CUTOVER, PAST):
            self.assertEqual(self.validate([mac_goal()]), [])
            self.assertEqual(self.validate([mac_goal(
                goal_id="goal-skill", success_metric="forecast_brier_skill",
                metric_type="mixed", baseline=-0.2, partial_target=-0.1,
                success_target=0, counter_metric="forecast_outcomes_invalidated",
                counter_limit=0)]), [])

    def test_unlisted_metric_and_bad_shape_are_dropped(self):
        with patch(CUTOVER, PAST):
            legacy = self.validate([goal_creation()])
            shaped = self.validate([mac_goal(
                counter_metric="rule_checks_flagged",
                deadline="2026-10-16T14:00:00Z",
                falsified_if=" ")])
            direction = self.validate([mac_goal(
                direction="lower_is_better", baseline=3, partial_target=2,
                success_target=1)])
        self.assertIn("goal_creation_invalid:0:metric_not_allowlisted", legacy)
        self.assertIn("goal_creation_invalid:0:falsified_if_missing", legacy)
        self.assertEqual(shaped, [
            "goal_creation_invalid:0:counter_metric_not_allowed",
            "goal_creation_invalid:0:deadline_horizon_out_of_range",
            "goal_creation_invalid:0:falsified_if_missing",
        ])
        self.assertEqual(
            direction, ["goal_creation_invalid:0:direction_not_metric_direction"])

    def test_pre_cutover_rules_are_unchanged(self):
        # as_of 2026-09-16 is before the real cutover: one create at a time,
        # legacy metrics allowed, no allowlist codes.
        legacy = goal_creation()
        open_goal = creation_record(
            {**legacy["goal"], "goal_id": "goal-old"}, T0)
        self.assertEqual(self.validate([legacy]), [])
        self.assertEqual(
            self.validate([legacy, mac_goal()]),
            ["goal_creation_invalid:multiple_creates"])
        self.assertEqual(
            self.validate([mac_goal()], [open_goal]),
            ["goal_creation_invalid:0:open_goal_exists"])

    def test_three_goals_may_be_open_and_one_cycle_may_create_two(self):
        open_goals = [
            creation_record(grading_goal(
                goal_id=f"goal-open-{index}", statement=f"Open {index}.",
                created_at="2026-09-10T00:00:00Z",
                deadline="2026-09-20T00:00:00Z",
                success_metric=metric), T0)
            for index, metric in enumerate(
                ("instructions_staged", "forecasts_resolved"))
        ]
        rows = [mac_goal(), mac_goal(
            goal_id="goal-skill", statement="Beat the base rate.",
            success_metric="forecast_brier_skill", metric_type="mixed",
            baseline=-0.2, partial_target=-0.1, success_target=0,
            counter_metric="forecast_outcomes_invalidated", counter_limit=0)]
        with patch(CUTOVER, PAST):
            two_open = self.validate(rows, open_goals)
            none_open = self.validate(rows)
            replaced = self.validate(
                [mac_goal(), {**rows[1], "goal": {
                    **rows[1]["goal"], "supersedes": "goal-open-0"}}],
                open_goals)
            missing = self.validate(
                [mac_goal(supersedes="goal-unknown")], open_goals)
            legacy = self.validate([mac_goal(supersedes="goal-legacy")], [
                creation_record({
                    **goal_creation()["goal"], "goal_id": "goal-legacy",
                    "created_at": "2026-08-20T00:00:00Z",
                    "deadline": "2026-09-30T00:00:00Z"}, T0)])
        self.assertEqual(two_open, ["goal_creation_invalid:1:open_goal_cap"])
        self.assertEqual(none_open, [])
        self.assertEqual(replaced, [])
        self.assertEqual(
            missing, ["goal_creation_invalid:0:supersedes_not_open"])
        self.assertEqual(
            legacy, ["goal_creation_invalid:0:supersedes_not_mac_graded"])

    def test_host_cannot_progress_close_or_rewrite_a_mac_goal(self):
        goal = mac_goal(created_at="2026-09-10T00:00:00Z",
                        deadline="2026-09-17T00:00:00Z")["goal"]
        records = [creation_record(goal, T0)]
        progress = {
            "mode": "progress", "goal_id": "goal-names",
            "observed_at": "2026-09-16T14:00:00Z", "observed_value": 2,
            "assessment": "Two names.", "caused_by": ["macro_specialist"],
            "evidence": [{"evidence_id": "macro_specialist",
                          "source": "s", "finding": "f"}],
        }
        with patch(CUTOVER, PAST):
            progress_errors = self.validate([progress], records)
            rewrite = self.validate([mac_goal()], records)
        self.assertEqual(
            progress_errors, ["goal_progress_invalid:0:mac_graded_goal"])
        self.assertIn("goal_creation_invalid:0:goal_id_conflict", rewrite)


class GradingTests(unittest.TestCase):
    def records(self, goal, *extra):
        return [
            opportunity("ZZZ", T0 + timedelta(seconds=30)),  # creating cycle
            creation_record(goal, T0 + timedelta(minutes=1)),
            opportunity("AAA", T0 + timedelta(days=1)),
            opportunity("BBB", T0 + timedelta(days=2), state="new"),
            opportunity("CCC", T0 + timedelta(days=8)),  # after the deadline
            *extra,
        ]

    def grade(self, goal, *extra, now=None):
        with patch(CUTOVER, PAST):
            return planned_goal_grades(
                self.records(goal, *extra),
                now=now or T0 + timedelta(days=7, hours=1))

    def test_nothing_is_graded_before_the_deadline(self):
        self.assertEqual(
            self.grade(grading_goal(), now=T0 + timedelta(days=6)), [])

    def test_met_at_the_deadline_from_the_journal_as_it_stood(self):
        [(record_id, caused_by, payload)] = self.grade(grading_goal())
        self.assertEqual(record_id, "goal:goal-names:closed:mac-grade")
        self.assertEqual(caused_by, ["goal:goal-names"])
        self.assertEqual(payload["terminal_status"], "met")
        self.assertEqual(payload["closure_basis"], "mac_measurement")
        self.assertEqual(payload["observed_value"], 2)
        self.assertEqual(payload["counter_value"], 1)
        self.assertFalse(payload["counter_breached"])
        self.assertEqual(payload["mac_baseline"], 1)  # ZZZ, before the goal

    def test_held_names_are_not_new(self):
        hints = {
            "record_id": "book-hints:x", "record_type": "book_hints",
            "created_at": iso(T0 + timedelta(days=3)),
            "payload": {"premium_hints": [
                {"type": "covered_call_capacity", "underlying": "AAA"}]},
        }
        [(_, _, payload)] = self.grade(grading_goal(), hints)
        self.assertEqual(payload["observed_value"], 1)
        self.assertEqual(payload["terminal_status"], "partially_met")

    def test_counter_breach_and_short_counts_are_misses(self):
        [(_, _, breached)] = self.grade(grading_goal(counter_limit=0))
        [(_, _, short)] = self.grade(grading_goal(success_target=3,
                                                  partial_target=2.5))
        [(_, _, staged)] = self.grade(grading_goal(
            success_metric="instructions_staged", success_target=3,
            partial_target=2, counter_metric="instructions_deleted"))
        self.assertEqual(
            (breached["terminal_status"], breached["metric_terminal_status"],
             breached["counter_breached"]), ("missed", "met", True))
        self.assertEqual(short["terminal_status"], "missed")
        self.assertEqual(staged["observed_value"], 0)
        self.assertEqual(staged["terminal_status"], "missed")

    def test_unmeasurable_metric_is_missed_never_invalidated(self):
        [(_, _, payload)] = self.grade(grading_goal(
            success_metric="forecast_brier_skill", metric_type="mixed",
            baseline=-0.2, partial_target=-0.1, success_target=0,
            counter_metric="forecast_outcomes_invalidated", counter_limit=0))
        self.assertIsNone(payload["observed_value"])
        self.assertEqual(payload["terminal_status"], "missed")

    def test_superseded_goal_is_still_graded(self):
        superseded = {
            "record_id": "goal:goal-names:superseded:cycle-2",
            "record_type": "goal_event",
            "created_at": iso(T0 + timedelta(days=3)),
            "payload": {"goal_id": "goal-names", "event": "superseded",
                        "status": "superseded", "superseded_by": "goal-new",
                        "goal": grading_goal()},
        }
        [(_, _, payload)] = self.grade(grading_goal(), superseded)
        self.assertEqual(payload["terminal_status"], "met")
        self.assertEqual(payload["superseded_by"], "goal-new")

    def test_persist_appends_once_and_never_rewrites(self):
        now = T0 + timedelta(days=7, hours=1)
        journal = FakeJournal(self.records(grading_goal()))
        with patch(CUTOVER, PAST):
            first = persist_goal_grades(journal, now=now)
            again = persist_goal_grades(journal, now=now)
            journal.records[-1] = {**journal.records[-1], "payload": {
                **journal.records[-1]["payload"], "terminal_status": "missed"}}
            tampered = persist_goal_grades(journal, now=now)
        self.assertEqual(first["created"], ["goal:goal-names:closed:mac-grade"])
        self.assertEqual(journal.records[-1]["agent"], GRADER_AGENT)
        self.assertEqual(again, {"created": [], "conflicts": []})
        # A closed goal is never graded again, whatever its record says.
        self.assertEqual(tampered, {"created": [], "conflicts": []})
        self.assertEqual(journal.records[-1]["payload"]["terminal_status"],
                         "missed")


class FeedbackAndDutyTests(unittest.TestCase):
    def test_absent_before_the_cutover(self):
        goals = {"open_count": 0}
        before = datetime(2026, 10, 30, 23, 59, tzinfo=timezone.utc)
        self.assertIsNone(mac_grading_summary([], now=before))
        self.assertEqual(with_mac_grading(goals, [], now=before), goals)
        self.assertIn("mac_grading", with_mac_grading(goals, [], now=T0))

    def test_duty_is_an_invitation_and_progress_shows_counter(self):
        # Quota review 2026-10-28, finding 11: "keep 2 to 3" held
        # goal_setting due_now below two open goals.
        goal = grading_goal()
        records = [creation_record(goal, T0 + timedelta(minutes=1)),
                   opportunity("AAA", T0 + timedelta(days=1), state="new")]
        now = T0 + timedelta(days=2)
        with patch(CUTOVER, PAST):
            one = mac_grading_summary(records, now=now)
            two = mac_grading_summary(records + [creation_record(
                grading_goal(goal_id="goal-two"), T0)], now=now)
        self.assertEqual(one["duty"]["status"], "optional")
        self.assertNotRegex(one["duty"]["label"], r"keep \d")
        self.assertNotIn("min_open", one)
        self.assertEqual(one["duty"]["goals"], [
            "goal-names: new_names_opened 1/2 by 2026-11-09; "
            "names_left_new 1/1"])
        [row] = one["goals"]
        self.assertEqual((row["value"], row["counter_value"],
                          row["counter_limit"], row["projected_status"]),
                         (1, 1, 1, "partially_met"))
        self.assertEqual(two["duty"]["status"], "optional")

    def test_menu_leads_with_merit_and_offers_no_volume_metric(self):
        # Quota review 2026-10-28, finding 11: the menu led with
        # new_names_opened and instructions_staged.
        with patch(CUTOVER, PAST):
            menu = mac_grading_summary([], now=T0 + timedelta(days=1))[
                "metrics"]
        self.assertEqual(list(menu), [
            "forecast_brier_skill", "forecasts_resolved",
            "forecast_outcomes_invalidated"])

    def test_next_run_carries_the_duty_only_when_published(self):
        now = datetime(2026, 11, 3, 2, tzinfo=timezone.utc)  # 21:00 NY
        duty = {"id": "goal_setting", "label": "Set goals", "status": "due_now",
                "due_at": "2026-10-31T00:00:00+00:00", "goals": []}
        before = build_work_order(now=now)
        after = build_work_order(now=now, goals={"mac_grading": {"duty": duty}})
        after_ids = [d["id"] for d in after["duties"]]
        self.assertEqual(after_ids.count("goal_setting"), 1)
        self.assertEqual([i for i in after_ids if i != "goal_setting"],
                         [d["id"] for d in before["duties"]])
        self.assertIn("goal_setting", [c["id"] for c in after["candidates"]])
        self.assertEqual(build_work_order(now=now, goals={"open": []}), before)


class SupersessionTests(unittest.TestCase):
    def test_supersession_is_recorded_once(self):
        directory = pathlib.Path(tempfile.mkdtemp(prefix="goal-supersede-"))
        journal = AuditJournal(directory / "journal.jsonl")
        old = grading_goal(goal_id="goal-old")
        journal.append(record_id="goal:goal-old", record_type="goal_event",
                       agent="sovereign-host", caused_by=(),
                       payload=creation_record(old, T0)["payload"])
        data = {"goal_observations": [mac_goal(goal_id="goal-new",
                                               supersedes="goal-old")]}
        receipt = {"cycle_id": "cycle-2"}
        with patch(CUTOVER, PAST):
            persist_supersessions(data, journal, receipt,
                                  cycle_as_of="2026-11-03T00:00:00Z")
            persist_supersessions(data, journal, receipt,
                                  cycle_as_of="2026-11-03T00:00:00Z")
        persist_supersessions(data, journal, {"cycle_id": "cycle-3"},
                              cycle_as_of="2026-10-01T00:00:00Z")
        rows = [r for r in journal.read()
                if r["record_id"].startswith("goal:goal-old:superseded")]
        self.assertEqual([r["record_id"] for r in rows],
                         ["goal:goal-old:superseded:cycle-2"])
        self.assertEqual(rows[0]["payload"]["status"], "superseded")
        self.assertEqual(rows[0]["payload"]["goal"], old)


class ExecutorPassTests(unittest.TestCase):
    def test_pass_admits_grades_and_publishes(self):
        directory = pathlib.Path(tempfile.mkdtemp(prefix="goal-mac-pass-"))
        inputs = directory / "host_input"
        inputs.mkdir()
        journal_path = directory / "journal.jsonl"
        cycle = full_cycle_input(
            cycle_id="cycle-goal-mac",
            goal_observations=[mac_goal(), goal_creation(goal_id="goal-free")],
        )
        (inputs / "cycle.json").write_text(json.dumps(cycle), encoding="utf-8")
        argv = ["--input-dir", str(inputs), "--journal", str(journal_path)]
        with patch(CUTOVER, PAST):
            self.assertEqual(main(argv), 0)
            first = AuditJournal(journal_path).read()
            self.assertEqual(main(argv), 0)
            second = AuditJournal(journal_path).read()
        ids = [r["record_id"] for r in first]
        self.assertIn("goal:goal-names", ids)
        self.assertNotIn("goal:goal-free", ids)
        receipt = next(r["payload"] for r in first
                       if r["record_type"] == "cycle_receipt")
        self.assertTrue(any(
            row["error"].startswith("goal_creation_invalid:1:")
            for row in receipt["admission_quarantine"]))
        grade_id = "goal:goal-names:closed:mac-grade"
        grade = next(r for r in first if r["record_id"] == grade_id)
        self.assertEqual(grade["payload"]["terminal_status"], "missed")
        self.assertEqual(
            [r["record_id"] for r in second].count(grade_id), 1)
        feedback = json.loads((inputs / "FEEDBACK.json").read_text("utf-8"))
        mac = feedback["goals"]["mac_grading"]
        self.assertEqual(mac["recent_grades"][0]["goal_id"], "goal-names")
        self.assertEqual(mac["duty"]["status"], "optional")
        next_run = json.loads((inputs / "NEXT_RUN.json").read_text("utf-8"))
        self.assertIn("goal_setting", [d["id"] for d in next_run["duties"]])


if __name__ == "__main__":
    unittest.main()
