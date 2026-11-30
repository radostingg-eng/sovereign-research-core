"""evolution.py has derived lessons since it was written. The journal held zero."""

import unittest

from .lessons import (
    MAX_SURFACED,
    recorded_lessons,
    summarise,
    validate_lesson,
    validate_lessons,
)


def lesson_record(lesson_id, *, supersedes=(), text="a lesson"):
    return {"record_type": "lesson", "at": "2026-09-16T10:00:00Z",
            "payload": {"lesson_id": lesson_id, "lesson": text,
                        "evidence": "e", "falsified_if": "f",
                        "supersedes": list(supersedes)}}


class ALessonNeedsAFalsifierTests(unittest.TestCase):
    """A lesson nothing could ever contradict is a slogan. It accumulates
    forever and quietly shapes every later decision, which is exactly what an
    unfalsifiable belief should not be allowed to do."""

    def complete(self, **over):
        row = {"lesson": "x", "evidence": "y", "falsified_if": "z"}
        row.update(over)
        return row

    def test_a_complete_lesson_is_accepted(self):
        self.assertEqual(validate_lesson(self.complete()), [])

    def test_a_lesson_without_a_falsifier_is_refused(self):
        self.assertIn("lesson_missing_falsified_if",
                      validate_lesson(self.complete(falsified_if="")))

    def test_a_lesson_without_evidence_is_refused(self):
        self.assertIn("lesson_missing_evidence",
                      validate_lesson(self.complete(evidence="")))

    def test_a_non_object_is_refused(self):
        self.assertEqual(validate_lesson("just a string"), ["lesson_not_an_object"])

    def test_absent_lessons_are_fine(self):
        """Most cycles conclude nothing durable, and that is not a failure."""
        self.assertEqual(validate_lessons({}), [])

    def test_an_empty_list_is_fine(self):
        self.assertEqual(validate_lessons({"lessons": []}), [])

    def test_a_non_list_is_refused(self):
        self.assertEqual(validate_lessons({"lessons": "x"}),
                         ["lessons_must_be_a_list"])

    def test_the_offending_index_is_named(self):
        problems = validate_lessons({"lessons": [self.complete(),
                                                 self.complete(evidence="")]})
        self.assertEqual(problems, ["lesson_missing_evidence:1"])


class LessonsOutliveTheirCycleTests(unittest.TestCase):

    def test_a_recorded_lesson_is_surfaced(self):
        rows = recorded_lessons([lesson_record("l1")])
        self.assertEqual(rows[0]["lesson_id"], "l1")

    def test_superseding_drops_the_earlier_one(self):
        rows = recorded_lessons([lesson_record("l1"),
                                 lesson_record("l2", supersedes=["l1"])])
        self.assertEqual([r["lesson_id"] for r in rows], ["l2"])

    def test_the_surfaced_list_stays_bounded(self):
        """ACTIVE_BRAIN.md refuses to become a raw archive, and the host pays
        to read this every cycle."""
        many = [lesson_record(f"l{i}") for i in range(MAX_SURFACED + 8)]
        self.assertEqual(len(recorded_lessons(many)), MAX_SURFACED)

    def test_non_lesson_records_are_ignored(self):
        self.assertEqual(recorded_lessons([{"record_type": "cycle_receipt",
                                            "payload": {}}]), [])

    def test_the_guidance_requires_a_falsifier(self):
        text = summarise([lesson_record("l1")])["what_this_means"]
        self.assertIn("falsified_if", text)
        self.assertIn("slogan", text)

    def test_an_empty_board_points_at_decision_outcomes(self):
        self.assertIn("decision_outcomes", summarise([])["what_this_means"])


PRE_CUTOVER = "2026-10-28T12:00:00Z"
POST_CUTOVER = "2026-10-30T12:00:00Z"


def review_row(**over):
    row = {"lesson": "Range forecasts ignored the event gap.",
           "evidence": ["stage:learning_audit"],
           "falsified_if": "The next three event forecasts land inside.",
           "reviews": "forecast-outcome:f1", "cause": "event_gap",
           "preventable": "yes"}
    row.update(over)
    return row


class OutcomeReviewFieldsTests(unittest.TestCase):
    """#416 Phase 5: cause, preventable and reviews are accepted only after
    OUTCOME_LESSONS_EFFECTIVE_AT; before it they are ignored as always."""

    def test_before_the_cutover_the_fields_are_ignored(self):
        from .lessons import outcome_review_fields

        row = review_row(cause="bad_luck", reviews="whatever")
        data = {"as_of": PRE_CUTOVER, "lessons": [row]}
        self.assertEqual(validate_lessons(data), [])
        self.assertEqual(outcome_review_fields(row, data), {})

    def test_after_the_cutover_valid_fields_are_kept(self):
        from .lessons import outcome_review_fields

        row = review_row()
        data = {"as_of": POST_CUTOVER, "lessons": [row]}
        self.assertEqual(validate_lessons(data), [])
        self.assertEqual(outcome_review_fields(row, data), {
            "cause": "event_gap", "preventable": "yes",
            "reviews": "forecast-outcome:f1",
        })

    def test_after_the_cutover_each_invalid_value_is_named(self):
        data = {"as_of": POST_CUTOVER, "lessons": [
            review_row(),
            review_row(cause="bad_luck"),
            review_row(preventable="maybe"),
            review_row(reviews="the VST miss"),
            {"lesson": "x", "evidence": "y", "falsified_if": "z",
             "cause": "timing"},
        ]}
        self.assertEqual(validate_lessons(data), [
            "lesson_cause_invalid:1",
            "lesson_preventable_invalid:2",
            "lesson_reviews_invalid:3",
        ])

    def test_a_review_must_classify_cause_and_preventable(self):
        row = review_row()
        del row["cause"], row["preventable"]
        self.assertEqual(
            validate_lessons({"as_of": POST_CUTOVER, "lessons": [row]}),
            ["lesson_cause_invalid:0", "lesson_preventable_invalid:0"],
        )

    def admit(self, data):
        from .admission_policy import admit_with_quarantine

        return admit_with_quarantine(data, data, validate=validate_lessons)

    def test_an_invalid_cause_quarantines_only_its_row(self):
        data = {"as_of": POST_CUTOVER, "lessons": [
            review_row(lesson_id="kept"),
            review_row(lesson_id="bad", cause="bad_luck"),
        ]}
        result = self.admit(data)
        self.assertFalse(result.refused)
        self.assertEqual(
            [row["lesson_id"] for row in result.data["lessons"]], ["kept"])
        self.assertIn(
            {"error": "lesson_cause_invalid:1",
             "code": "lesson_cause_invalid", "action": "dropped:lessons[1]"},
            result.quarantine_actions,
        )

    def test_a_cited_lesson_loses_only_its_review_fields(self):
        """Dropping a lesson a learning disposition cites would turn the
        warning into a strict dangling-artifact refusal."""
        data = {
            "as_of": POST_CUTOVER,
            "lessons": [review_row(lesson_id="cited", cause="bad_luck")],
            "learning_stage_dispositions": [{
                "stage_id": "learning_audit", "disposition": "artifact",
                "artifact_refs": ["lesson:cited"],
            }],
        }
        result = self.admit(data)
        self.assertFalse(result.refused)
        kept = result.data["lessons"][0]
        self.assertEqual(kept["lesson_id"], "cited")
        for field in ("cause", "preventable", "reviews"):
            self.assertNotIn(field, kept)


def forecast_registered(forecast_id):
    return {"record_type": "forecast_registered",
            "record_id": f"forecast:{forecast_id}",
            "payload": {"forecast_id": forecast_id,
                        "opportunity_id": f"opportunity-{forecast_id}",
                        "thesis": f"Thesis {forecast_id}.",
                        "metric": {"name": "last price"},
                        "horizon": {"target_at": "2026-10-30T15:00:00Z"},
                        "expectation": {"kind": "range", "lower_bound": 1,
                                        "upper_bound": 2}}}


def forecast_outcome(forecast_id, resolved):
    return {"record_type": "forecast_outcome",
            "record_id": f"forecast-outcome:{forecast_id}",
            "payload": {"forecast_id": forecast_id, "observed_value": 3,
                        "observed_at": "2026-10-30T15:00:00Z",
                        "expectation": {"kind": "range", "lower_bound": 1,
                                        "upper_bound": 2},
                        "confidence_probability": 0.7,
                        "resolved_outcome": resolved}}


def card(card_id, *, is_open=False, instruction="unknown",
         recommendation=None, closed_at="2026-10-02T00:00:00Z"):
    return {"card_id": card_id, "subject": card_id, "status": "recommended",
            "rationale": "Sell the put.", "is_open": is_open,
            "instruction_lifecycle_state": instruction,
            "recommendation_state": recommendation, "closed_at": closed_at}


class OutcomeReviewQueueTests(unittest.TestCase):
    CARDS = [
        card("card:a", instruction="deleted",
             closed_at="2026-10-02T00:00:00Z"),
        card("card:b", recommendation="rejected",
             closed_at="2026-10-01T00:00:00Z"),
        card("card:open", is_open=True, instruction="deleted"),
        card("card:expired", instruction="expired"),
    ]
    RECORDS = [
        forecast_registered("f1"), forecast_registered("f2"),
        forecast_registered("f3"),
        forecast_outcome("f2", 0), forecast_outcome("f1", 1),
        forecast_outcome("f3", 0),
    ]

    def queue(self, records):
        from unittest.mock import patch

        from .lessons import outcome_review_queue

        with patch("runtime.decision_cards.build_decision_cards",
                   return_value=self.CARDS):
            return outcome_review_queue(records)

    def test_forecast_misses_oldest_first_then_card_signals(self):
        queue = self.queue(self.RECORDS)
        self.assertEqual(queue["pending_count"], 4)
        self.assertEqual([row["id"] for row in queue["pending"]], [
            "forecast-outcome:f2", "forecast-outcome:f3", "card:b",
        ])
        miss = queue["pending"][0]
        self.assertEqual(miss["outcome"], "forecast_miss")
        self.assertIn("Thesis f2.", miss["forecast"])
        self.assertIn("in 1..2", miss["forecast"])
        self.assertIn("observed 3", miss["happened"])

    def test_a_reviewed_outcome_is_no_longer_pending(self):
        review = {"record_type": "lesson", "record_id": "lesson:r1",
                  "payload": {"lesson_id": "r1", "lesson": "l",
                              "evidence": "e", "falsified_if": "f",
                              "reviews": "forecast-outcome:f2",
                              "cause": "timing", "preventable": "no",
                              "at": POST_CUTOVER}}
        queue = self.queue(self.RECORDS + [review])
        self.assertEqual([row["id"] for row in queue["pending"]], [
            "forecast-outcome:f3", "card:b", "card:a",
        ])
        self.assertEqual(queue["recent_reviews"], [
            {"reviews": "forecast-outcome:f2", "at": POST_CUTOVER}])

    def test_feedback_counts_causes_and_preventable(self):
        def row(lesson_id, cause, preventable):
            record = lesson_record(lesson_id)
            record["payload"].update(cause=cause, preventable=preventable)
            return record

        summary = summarise([
            row("l1", "timing", "yes"), row("l2", "timing", "no"),
            row("l3", "thesis_wrong", "unknown"), lesson_record("l4"),
        ])
        self.assertEqual(summary["cause_counts"],
                         {"thesis_wrong": 1, "timing": 2})
        self.assertEqual(summary["preventable_counts"],
                         {"yes": 1, "no": 1, "unknown": 1})
        self.assertEqual(summary["lessons"][0]["cause"], "timing")
        self.assertNotIn("cause", summary["lessons"][3])


class OutcomeReviewPersistenceTests(unittest.TestCase):
    """The executor persists valid review fields after the cutover, drops an
    invalid review lesson without refusing the cycle, and before the cutover
    writes exactly the legacy payload."""

    LEGACY_KEYS = {"lesson_id", "lesson", "evidence", "falsified_if",
                   "supersedes", "status", "at"}

    def run_cycle(self, cycle_id, cutover=None):
        import json
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from .audit_store import AuditJournal
        from .run_host_cycle import run_one
        from .test_learning_dispositions import v3_input

        root = Path(tempfile.mkdtemp(prefix="outcome-lessons-"))
        journal = AuditJournal(root / "journal.jsonl")
        path = root / f"{cycle_id}.json"
        path.write_text(json.dumps(v3_input(
            cycle_id=cycle_id,
            lessons=[review_row(lesson_id="good"),
                     review_row(lesson_id="bad", cause="bad_luck")],
        )), encoding="utf-8")
        patches = [patch("runtime.run_host_cycle.load_journal_records",
                         return_value=[])]
        if cutover:
            patches.append(patch(
                "runtime.lessons.OUTCOME_LESSONS_EFFECTIVE_AT", cutover))
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        receipt = run_one(path, journal)
        lessons = {
            row["payload"]["lesson_id"]: row["payload"]
            for row in journal.read() if row.get("record_type") == "lesson"
        }
        return receipt, lessons

    def test_after_the_cutover_review_fields_persist_and_bad_rows_drop(self):
        receipt, lessons = self.run_cycle(
            "cycle-outcome-review", cutover="2026-09-01T00:00:00Z")
        self.assertEqual(receipt["status"], "completed")
        self.assertIn("lesson_cause_invalid:1", receipt["admission_warnings"])
        self.assertEqual(set(lessons), {"good"})
        self.assertEqual(lessons["good"]["reviews"], "forecast-outcome:f1")
        self.assertEqual(lessons["good"]["cause"], "event_gap")
        self.assertEqual(lessons["good"]["preventable"], "yes")

    def test_before_the_cutover_the_payload_is_unchanged(self):
        receipt, lessons = self.run_cycle("cycle-outcome-review-pre")
        self.assertEqual(receipt["status"], "completed")
        self.assertEqual(set(lessons), {"good", "bad"})
        for payload in lessons.values():
            self.assertEqual(set(payload), self.LEGACY_KEYS)
