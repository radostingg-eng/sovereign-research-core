"""Weekly instrument-class review duty (runtime/instrument_reviews.py).
Synthetic accepted inputs only."""

import json
import pathlib
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from .instrument_reviews import (
    instrument_review_duty, load_rotation, parse_verdicts,
    verdicts_from_inputs,
)
from .work_order import write_next_run

# Wednesday 2026-10-28 03:00 Europe/Prague: this week's review is due from
# Wednesday 00:00 Prague (2026-10-27T23:00Z).
NOW = datetime(2026, 10, 28, 2, 0, tzinfo=timezone.utc)
DUE_AT = "2026-10-28T00:00:00+01:00"
ROTATION = load_rotation()
FIRST, SECOND, THIRD = (row["class_id"] for row in ROTATION[:3])


def run(cycle_id, *findings, question="Which instrument class next?"):
    return {"cycle_id": cycle_id, "research": [
        {"question": question, "finding": finding, "tool_calls": []}
        for finding in findings]}


def verdict(class_id, word="watch",
            reason="XSP chains are liquid; eligibility unknown for now"):
    return f"Summary first.\ninstrument review {class_id}: {word} {reason}"


class VerdictParsingTests(unittest.TestCase):
    def test_line_variants_parse_and_placeholders_never_count(self):
        self.assertEqual(parse_verdicts(
            "Instrument review `Index-Options`: Reject - cash-settled "
            "puts need index permissions"), [{
                "class_id": "index_options", "verdict": "reject",
                "reason": "cash-settled puts need index permissions"}])
        for text in (
            "instrument review index_options: adopt|watch|reject <reason>",
            "instrument review index_options: watch <reason>",
            "instrument review index_options: watch ok",
            "instrument review index_options: maybe, still reading",
            "instrument review index_options watch no colon here at all",
        ):
            with self.subTest(text=text):
                self.assertEqual(parse_verdicts(text), [])

    def test_research_rows_give_one_verdict_per_run_and_class(self):
        rows = verdicts_from_inputs([
            run("cycle-20261028T013000Z-a",
                verdict(FIRST, "adopt",
                        "SPY puts eligible per IBKR contract read"),
                verdict(FIRST, "reject", "second line on the same class")),
            run("cycle-20261028T013000Z-a", verdict(FIRST, "watch")),
            run("cycle-20261028T014000Z-b",
                verdict("not_a_class", "adopt", "unknown classes are ignored"),
                verdict(SECOND, "watch", "bills yield more than cash here")),
            {"cycle_id": "not-a-cycle", "research": [
                {"finding": verdict(THIRD)}]},
        ], [row["class_id"] for row in ROTATION])
        self.assertEqual(
            [(r["cycle_id"][-1], r["class_id"], r["verdict"], r["eligibility"])
             for r in rows],
            [("a", FIRST, "adopt", "stated"),
             ("b", SECOND, "watch", "not stated")])


class DutyTests(unittest.TestCase):
    def duty(self, *inputs, now=NOW):
        return instrument_review_duty(list(inputs), now=now)

    def test_due_from_wednesday_prague_names_the_first_class(self):
        duty = self.duty()
        self.assertEqual(
            (duty["status"], duty["due_at"], duty["class"]),
            ("due_now", DUE_AT, FIRST))
        self.assertEqual(duty["verdict_line"],
                         f"instrument review {FIRST}: adopt|watch|reject "
                         "<reason>")
        self.assertEqual(duty["question"], ROTATION[0]["question"])
        # Sunday and Tuesday still belong to the same week's instance.
        for later in (NOW + timedelta(days=4), NOW + timedelta(days=6)):
            self.assertEqual(self.duty(now=later)["due_at"], DUE_AT)
        self.assertEqual(self.duty(now=NOW + timedelta(days=7))["due_at"],
                         "2026-11-04T00:00:00+01:00")

    def test_done_only_by_this_weeks_class_verdict_after_due_at(self):
        before = run("cycle-20261027T225000Z-tue", verdict(SECOND))
        cases = {
            "verdict in the window": (
                [run("cycle-20261028T013000Z-ok", verdict(FIRST))], True),
            "verdict before due_at": (
                [run("cycle-20261027T225900Z-early", verdict(FIRST))], False),
            "another class": (
                [before, run("cycle-20261028T013000Z-x", verdict(THIRD))],
                False),
            "placeholder line": (
                [run("cycle-20261028T013000Z-p",
                     f"instrument review {FIRST}: adopt|watch|reject "
                     "<reason>")], False),
            "started after now": (
                [run("cycle-20261028T030000Z-late", verdict(FIRST))], False),
        }
        for name, (inputs, done) in cases.items():
            with self.subTest(name):
                duty = self.duty(*inputs)
                self.assertEqual(duty["status"], "done" if done else "due_now")
        duty = self.duty(run("cycle-20261028T013000Z-ok", verdict(FIRST)),
                         run("cycle-20261028T014500Z-ok2", verdict(FIRST)))
        self.assertEqual(
            {k: duty[k] for k in ("status", "class", "done_by", "verdict")},
            {"status": "done", "class": FIRST,
             "done_by": "cycle-20261028T013000Z-ok", "verdict": "watch"})
        self.assertNotIn("question", duty)

    def test_due_label_names_the_exact_line(self):
        duty = self.duty()
        self.assertTrue(duty["label"].endswith(
            f": instrument review {FIRST}: adopt|watch|reject <reason>"))
        # Off-hours runs review structure; pricing waits for live quotes.
        for label in (duty["label"], self.duty(run(
                "cycle-20261028T013000Z-ok", verdict(FIRST)))["label"]):
            self.assertIn("off-hours structure only", label)
            self.assertIn("no premiums, spreads or yields from frozen quotes",
                          label)
            self.assertIn("pricing waits for a US-session run after its "
                          "own pricing", label)
            self.assertNotIn("IBKR create", label)
        self.assertNotIn("not_credited", duty)
        # R8 (#416): the answers host-task.md used to list travel with the
        # due duty, eligibility never assumed, event contracts never traded.
        self.assertIn("stated as unknown, never assumed", duty["label"])
        self.assertIn("event contracts are information only", duty["label"])

    def test_a_verdict_without_the_line_is_named_not_credited(self):
        # cycle-20261028T052741Z-syn14: accepted, verdict written as a
        # stage summary without the class id, so nothing credited it.
        etf3 = {
            **run("cycle-20261028T012741Z-etf3",
                  "SPY and IWM list January 2029 puts."),
            "stage_outputs": {"agenda-x": {
                "summary": "Broad-equity ETF instrument review: watch, not "
                           "adopt.\nnext line"}},
        }
        ignored = [
            run("cycle-20261027T225900Z-early",
                "ETF instrument review: reject, before due_at"),
            run("cycle-20261028T013500Z-placeholder",
                f"instrument review {FIRST}: adopt|watch|reject <reason>"),
            run("cycle-20261028T013600Z-deferred",
                "Deferred: the instrument_review duty takes priority later."),
            run("cycle-20261028T030000Z-late", "instrument review: watch"),
        ]
        duty = self.duty(etf3, *ignored)
        self.assertEqual(duty["status"], "due_now")
        self.assertEqual(duty["not_credited"], [{
            "cycle_id": "cycle-20261028T012741Z-etf3",
            "wrote": "instrument review: watch, not adopt."}])
        # A later run with the line credits the duty; nothing is listed.
        duty = self.duty(etf3, run("cycle-20261028T015700Z-etf4",
                                   verdict(FIRST)))
        self.assertEqual((duty["status"], duty["done_by"]),
                         ("done", "cycle-20261028T015700Z-etf4"))
        self.assertNotIn("not_credited", duty)

    def test_rotation_skips_classes_reviewed_in_the_last_8_weeks(self):
        recent = run("cycle-20260903T120000Z-r1", verdict(FIRST))
        stale = run("cycle-20260826T120000Z-r0", verdict(FIRST))
        self.assertEqual(self.duty(recent)["class"], SECOND)
        self.assertEqual(self.duty(stale)["class"], FIRST)
        # A verdict inside the week never moves the week's class.
        self.assertEqual(self.duty(
            recent, run("cycle-20261028T013000Z-s", verdict(SECOND)),
        )["status"], "done")
        # Every class reviewed: the least recently reviewed one comes back.
        start = datetime(2026, 9, 9, 12, tzinfo=timezone.utc)
        everything = [
            run(f"cycle-{(start + timedelta(days=4 * i)):%Y%m%dT%H%M%S}Z-"
                f"c{i}", verdict(row["class_id"]))
            for i, row in enumerate(reversed(ROTATION))]
        self.assertEqual(self.duty(*everything)["class"],
                         ROTATION[-1]["class_id"])

    def test_event_contracts_are_marked_information_only(self):
        start = datetime(2026, 9, 9, 12, tzinfo=timezone.utc)
        reviewed = [
            run(f"cycle-{(start + timedelta(days=i)):%Y%m%dT%H%M%S}Z-e{i}",
                verdict(row["class_id"]))
            for i, row in enumerate(ROTATION)
            if row["class_id"] != "event_contracts"]
        duty = self.duty(*reviewed)
        self.assertEqual((duty["class"], duty.get("information_only")),
                         ("event_contracts", True))


class NextRunTests(unittest.TestCase):
    def write(self, **kwargs):
        root = pathlib.Path(tempfile.mkdtemp(prefix="instrument-review-"))
        self.addCleanup(shutil.rmtree, root)
        inputs = root / "host_input"
        inputs.mkdir()
        return json.loads(write_next_run(
            inputs, feedback={}, now=NOW, **kwargs).read_text(
                encoding="utf-8"))

    def test_next_run_carries_the_duty_from_accepted_history(self):
        order = self.write(history_inputs=[
            run("cycle-20261028T013000Z-ok", verdict(FIRST, "reject",
                                                     "no UCITS LEAPs found"))])
        duty = next(d for d in order["duties"]
                    if d["id"] == "instrument_review")
        self.assertEqual((duty["status"], duty["verdict"], duty["done_by"]),
                         ("done", "reject", "cycle-20261028T013000Z-ok"))

    def test_a_broken_rotation_is_an_omission_not_a_failure(self):
        with mock.patch(f"{__package__}.instrument_reviews.ROTATION_PATH",
                        pathlib.Path("/nonexistent/rotation.json")):
            order = self.write()
        self.assertNotIn("instrument_review",
                         [d["id"] for d in order["duties"]])
        self.assertTrue(any(o.startswith("instrument_review: ")
                            for o in order["omissions"]))


if __name__ == "__main__":
    unittest.main()
