"""NEXT_RUN.json (#416): the pure builder's section logic, the size cap, and
that ``run_host_cycle`` writes a real file alongside FEEDBACK."""

import json
import pathlib
import re
import tempfile
import unittest
from datetime import datetime, timezone

from .book_events import RISK_FLAG_TYPES
from .run_host_cycle import main
from .test_run_host_cycle import full_cycle_input
from .decision_cards import MAX_ANSWER_WORDS_CHARS
from .feedback_diet import load_read_model
from .next_run_diet import (
    DETAIL_POINTERS, host_bytes, host_file, host_view, omission_sections,
)
from .work_order import (
    BOOK_STALE_SECTIONS,
    DUE_DETAIL,
    NEW_NAME_SLOT_LABEL,
    HINTS_OUTDATED_NOTE,
    MAX_BOOK_EVENTS,
    MAX_BYTES,
    MAX_OPEN_INSTRUCTIONS,
    MAX_ROLL_QUEUE,
    RUN_BUDGET,
    build_work_order,
    last_completed_us_session,
    duty_outputs,
    parse_roll_dispositions,
    staged_candidate_summary,
    write_next_run,
)


def finding(statement, finding_id="f1"):
    return {"id": finding_id, "statement": statement}


def duty(order, duty_id):
    return next(d for d in order["duties"] if d["id"] == duty_id)


def with_coverage(book, status="covered", day="2026-10-26"):
    """``book`` with a current statement feed and the Mac's put cash
    coverage word for it (ops.put_cash_coverage)."""
    return {**book,
            "book_feed": {"status": "ok", "statement_date": day,
                          "reason": None},
            "put_cash_coverage": {"status": status, "statement_date": day}}


def staged(cycle_id, *, admission="accepted", focused=False, rationale=None,
           next_step=None, instruction=None, created=None, listing=None,
           agenda=None, opportunity_updates=None):
    """A staged_today row from a minimal candidate; ``created`` adds an
    IBKR create and a later get listing it (``listing`` adds fields)."""
    activity = []
    if created:
        activity = [
            {"operation": "create", "instruction_id": created,
             "result": {"id": created}},
            {"operation": "get", "result": {"instructions": [{
                "id": created, "symbol": (instruction or {}).get("symbol"),
                **(listing or {})}]}},
        ]
    data = {
        "cycle_id": cycle_id,
        "host_work": ({"focus": "x", "next_step": next_step}
                      if focused else None),
        "decision": {"status": "wait", "rationale": rationale,
                     "instruction": instruction},
        "order_instruction_activity": activity,
    }
    if agenda is not None:
        data["research_agenda"] = {"candidates": agenda}
    if opportunity_updates is not None:
        data["opportunity_updates"] = opportunity_updates
    return staged_candidate_summary(data, admission)


class DutyTests(unittest.TestCase):
    def test_duties_order(self):
        order = build_work_order(now=datetime(2026, 10, 26, 14, 30, tzinfo=timezone.utc))
        self.assertEqual(
            [d["id"] for d in order["duties"]],
            ["roll_run", "session_prep", "daily_risk_digest", "weekly_review",
             "capital_allocation", "new_name_slot"],
        )

    def test_a_duty_label_says_what_it_asks(self):
        # R8 (#416): host-task.md says "NEXT_RUN labels say the rest", so
        # labels carry what host-task used to (DUE_DETAIL) and where the
        # Mac's parsers read each line. roll_run and session_prep carry it
        # all day on a US trading day (a queued-roll run sees roll_run done;
        # a run may read a NEXT_RUN made before the window opened); the
        # others only while due_now.
        cases = {
            "session_prep": datetime(2026, 10, 26, 12, 30, tzinfo=timezone.utc),
            "roll_run": datetime(2026, 10, 26, 14, 30, tzinfo=timezone.utc),
            "daily_risk_digest": datetime(
                2026, 10, 26, 21, 0, tzinfo=timezone.utc),
        }
        for duty_id, now in cases.items():
            with self.subTest(duty=duty_id):
                order = build_work_order(now=now)
                row = duty(order, duty_id)
                self.assertEqual(row["status"], "due_now")
                self.assertTrue(row["label"].endswith(DUE_DETAIL[duty_id]))
                for other in order["duties"]:
                    trading_day = other["id"] in ("roll_run", "session_prep")
                    self.assertEqual(
                        other["label"].endswith(DUE_DETAIL.get(
                            other["id"], "\0")),
                        trading_day or other["status"] == "due_now",
                        other["id"])
        # Not a US trading day (Saturday): the short labels.
        weekend = build_work_order(
            now=datetime(2026, 10, 31, 14, 30, tzinfo=timezone.utc))
        self.assertEqual(
            duty(weekend, "roll_run")["label"],
            "Expiring in-the-money short options roll (whole book)")
        self.assertIn("proposals go in the chat reply",
                      duty(weekend, "weekly_review")["label"])
        for duty_id, parts in {
            "roll_run": (
                "final 21 calendar days", "ex-dividend date with extrinsic "
                "value below the dividend", "early_assignment_risk",
                "never queued or rolled",
                "days to expiry, then depth in the money, then size",
                "goes in decision.rationale", "rationale_one_line",
                "Never call the book covered while any item is queued or "
                "unknown"),
            "session_prep": ("\"Session prep:\"", "600 characters",
                             "in decision.rationale",
                             "host_work.next_step in a focused run"),
            "daily_risk_digest": (
                "in chat, numbers allowed", "in-the-money short put",
                "-10% and -20%", "ex-dividend", "10 trading days",
                "tomorrow's roll queue", "one status line without numbers"),
            "new_name_slot": (
                "in decision.rationale (host_work.focus",
                "\"lead <lead_record_id> <SYM>: used|deferred|rejected "
                "<reason>\"", "panel_record_id", "panel_ruling"),
        }.items():
            for part in parts:
                self.assertIn(part, DUE_DETAIL[duty_id])
        # The roll shapes shown are the ones the Mac parses.
        from .roll_expiry import NEARER_PHRASE
        self.assertIn(f"\"{NEARER_PHRASE}: <reason>\"",
                      DUE_DETAIL["roll_run"])
        self.assertEqual(
            parse_roll_dispositions("QQY short puts: queued"),
            [{"underlying": "QQY", "options": "puts",
              "disposition": "queued"}])
        # Merit, never a quota: no label or detail sets a count (DQ10).
        from ops.decision_quality import COUNT_WORDS, PER_RUN_CAP
        order = build_work_order(now=cases["roll_run"])
        for text in [row["label"] for row in order["duties"]] + [
                NEW_NAME_SLOT_LABEL, *DUE_DETAIL.values()]:
            with self.subTest(text=text[:40]):
                self.assertIsNone(COUNT_WORDS.search(PER_RUN_CAP.sub("", text)))
        # Candidate reasons keep the short label.
        self.assertEqual(
            order["candidates"][0]["reason"],
            "Due now: Expiring in-the-money short options roll (whole book).")

    def test_roll_run_due_now_inside_ny_window(self):
        # 10:30 America/New_York on a Monday in late October is UTC-4.
        now = datetime(2026, 10, 26, 14, 30, tzinfo=timezone.utc)
        order = build_work_order(now=now)
        roll = order["duties"][0]
        self.assertEqual(roll["id"], "roll_run")
        self.assertEqual(roll["status"], "due_now")

    def test_roll_run_still_due_after_eleven_until_a_run_does_it(self):
        # 11:05 America/New_York: a late-starting slot is still the roll run.
        now = datetime(2026, 10, 26, 15, 5, tzinfo=timezone.utc)
        roll = build_work_order(now=now)["duties"][0]
        self.assertEqual(roll["status"], "due_now")
        census = staged("cycle-20261026T150157Z-roll1",
                        rationale="QZJ short puts: queued")
        done = build_work_order(now=now, staged_today=[census])["duties"][0]
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["done_by"], "cycle-20261026T150157Z-roll1")
        earlier = build_work_order(now=now, staged_today=[staged(
            "cycle-20261026T135744Z-premarket1",
            rationale="QZJ short puts: queued")])["duties"][0]
        self.assertEqual(earlier["status"], "due_now")

    def test_roll_run_done_only_by_a_run_that_did_the_census(self):
        # Round 2 L10: NEXT_RUN said "upcoming" 27 s before the 10:00:38
        # New York run started; an accepted premium run in the window used
        # to close the day's roll duty with no census.
        now = datetime(2026, 10, 28, 14, 30, tzinfo=timezone.utc)  # 10:30 NY
        premium = staged(
            "cycle-20261028T140030Z-premiumx",
            rationale="QKVQ longest call staged.",
            instruction={"symbol": "QKVQ", "action": "SELL_TO_OPEN"},
            created="105", listing={"contract_id_ex": "923535199@SMART"})
        order = build_work_order(
            now=now, recent_cycle_ids=["cycle-20261028T140030Z-premiumx"],
            staged_today=[premium])
        self.assertEqual(duty(order, "roll_run")["status"], "due_now")
        self.assertEqual(order["candidates"][0]["id"], "roll_run")
        focused = staged("cycle-20261028T141000Z-dossier", focused=True,
                         rationale="QZJ short puts: queued")
        self.assertEqual(duty(build_work_order(
            now=now, staged_today=[focused]), "roll_run")["status"],
            "due_now")
        census_runs = {
            "agenda": staged(
                "cycle-20261028T141500Z-census", admission="refused",
                agenda=[{"candidate_id": "agenda-roll-census-20261028",
                         "instrument": "BOOK", "selected": True}]),
            "lines": staged("cycle-20261028T141500Z-census",
                            admission="refused",
                            rationale="Census.\nQZJ short puts: queued"),
            "roll_create": staged(
                "cycle-20261028T141500Z-census", admission="pending",
                instruction={"symbol": "QWK", "action": "ROLL"},
                created="106"),
            "combo_create": staged(
                "cycle-20261028T141500Z-census", admission="refused",
                instruction={"symbol": "QWK"}, created="106",
                listing={"contract_id_ex": "0;;;1@EUREX/1,2@EUREX/-1"}),
        }
        for name, census in census_runs.items():
            with self.subTest(name):
                roll = duty(build_work_order(
                    now=now, staged_today=[premium, census]), "roll_run")
                self.assertEqual(roll["status"], "done")
                self.assertEqual(roll["done_by"],
                                 "cycle-20261028T141500Z-census")
        accepted = build_work_order(now=now, recent_decisions=[{
            "cycle_id": "cycle-20261028T141500Z-census", "focused": False,
            "decided_at": "2026-10-28T14:20:00Z",
            "rationale": "x" * 200 + "\nQZJ short puts: no-valid-roll"}])
        self.assertEqual(duty(accepted, "roll_run")["status"], "done")

    def test_roll_run_upcoming_after_window_rolls_to_next_trading_day(self):
        # 15:05 America/New_York: past the 10:00-14:59 window.
        now = datetime(2026, 10, 26, 19, 5, tzinfo=timezone.utc)
        order = build_work_order(now=now)
        roll = order["duties"][0]
        self.assertEqual(roll["status"], "upcoming")
        self.assertTrue(roll["due_at"].startswith("2026-10-27"))

    def test_roll_run_skips_weekend(self):
        # Saturday America/New_York, well outside any weekday window.
        now = datetime(2026, 10, 31, 12, 0, tzinfo=timezone.utc)
        order = build_work_order(now=now)
        roll = order["duties"][0]
        self.assertEqual(roll["status"], "upcoming")
        # Next Monday, not Sunday.
        self.assertTrue(roll["due_at"].startswith("2026-11-02"))

    def test_daily_risk_digest_due_now_after_16_00_ny(self):
        now = datetime(2026, 10, 26, 21, 0, tzinfo=timezone.utc)  # 17:00 NY
        order = build_work_order(now=now)
        self.assertEqual(duty(order, "daily_risk_digest")["status"], "due_now")

    def test_weekly_review_due_now_on_sunday_prague(self):
        # #916: Sunday, since every IBKR read failed on Saturday 2026-11-14.
        now = datetime(2026, 11, 1, 8, 0, tzinfo=timezone.utc)  # 09:00 CET
        order = build_work_order(now=now)
        self.assertEqual(duty(order, "weekly_review")["status"], "due_now")
        saturday = build_work_order(
            now=datetime(2026, 10, 31, 12, 0, tzinfo=timezone.utc))
        self.assertEqual(duty(saturday, "weekly_review")["status"], "upcoming")

    def test_weekly_review_upcoming_on_a_weekday(self):
        now = datetime(2026, 10, 26, 8, 0, tzinfo=timezone.utc)  # Monday
        order = build_work_order(now=now)
        weekly = duty(order, "weekly_review")
        self.assertEqual(weekly["status"], "upcoming")
        self.assertTrue(weekly["due_at"].startswith("2026-11-01"))

    def test_capital_allocation_due_on_sunday_from_09_00_prague(self):
        before = build_work_order(
            now=datetime(2026, 11, 1, 7, 30, tzinfo=timezone.utc))  # 08:30
        row = duty(before, "capital_allocation")
        self.assertEqual(row["status"], "upcoming")
        self.assertTrue(row["due_at"].startswith("2026-11-01T09:00"))
        due = build_work_order(
            now=datetime(2026, 11, 1, 8, 0, tzinfo=timezone.utc))
        row = duty(due, "capital_allocation")
        self.assertEqual(row["status"], "due_now")
        self.assertTrue(row["label"].endswith(DUE_DETAIL["capital_allocation"]))
        for words in ("whole book against its best alternative use",
                      "hold, add, trim, replace or hedge",
                      "Czech tax and holding period",
                      "Numbers stay in the private chat or reports"):
            self.assertIn(words, row["label"])
        monday = build_work_order(
            now=datetime(2026, 11, 2, 9, 0, tzinfo=timezone.utc))
        self.assertTrue(duty(monday, "capital_allocation")[
            "due_at"].startswith("2026-11-08T09:00"))

    # Late October 2026 New York is EDT (UTC-4) until November 1.
    def test_session_prep_due_now_before_the_us_open_and_ranked_first(self):
        now = datetime(2026, 10, 27, 12, 30, tzinfo=timezone.utc)  # 08:30 NY
        order = build_work_order(now=now)
        prep = duty(order, "session_prep")
        self.assertEqual(prep["status"], "due_now")
        self.assertEqual(prep["due_at"], "2026-10-27T08:00:00-04:00")
        # The candidate keeps the short label; the duty adds DUE_DETAIL.
        self.assertEqual(order["candidates"][0],
                         {"kind": "duty", "id": "session_prep",
                          "reason": "Due now: Prepare today's US session."})

    def test_session_prep_upcoming_outside_its_window(self):
        early = duty(build_work_order(
            now=datetime(2026, 10, 27, 11, 59, tzinfo=timezone.utc)),  # 07:59 NY
            "session_prep")
        self.assertEqual(early["status"], "upcoming")
        self.assertEqual(early["due_at"], "2026-10-27T08:00:00-04:00")
        for minute in (29, 30):
            prep = duty(build_work_order(
                now=datetime(2026, 10, 27, 13, minute, tzinfo=timezone.utc)),
                "session_prep")
            expected = "due_now" if minute == 29 else "upcoming"
            self.assertEqual(prep["status"], expected, minute)
        self.assertEqual(prep["due_at"], "2026-10-28T08:00:00-04:00")

    def test_session_prep_skips_weekend(self):
        # Saturday 08:30 New York; Monday is after the switch to EST.
        prep = duty(build_work_order(
            now=datetime(2026, 10, 31, 12, 30, tzinfo=timezone.utc)),
            "session_prep")
        self.assertEqual(prep["status"], "upcoming")
        self.assertEqual(prep["due_at"], "2026-11-02T08:00:00-05:00")

    def test_session_prep_done_only_by_a_cycle_started_in_its_window(self):
        now = datetime(2026, 10, 27, 13, 10, tzinfo=timezone.utc)  # 09:10 NY
        prep = "Session prep: QKVQ covered call, earnings date; QWJJ puts."
        before = build_work_order(now=now, staged_today=[staged(
            "cycle-20261027T115700Z-preopen1", rationale=prep)])  # 07:57 NY
        self.assertEqual(duty(before, "session_prep")["status"], "due_now")
        # Round 2 L10/L16: an accepted run in the window that wrote no prep
        # no longer closes the duty.
        unrelated = staged("cycle-20261027T123000Z-insider", focused=True,
                           next_step="Read the QWJJ Form 4 next.")
        still = build_work_order(
            now=now, recent_cycle_ids=["cycle-20261027T123000Z-insider"],
            staged_today=[unrelated])
        self.assertEqual(duty(still, "session_prep")["status"], "due_now")
        after = build_work_order(now=now, staged_today=[
            staged("cycle-20261027T115700Z-preopen1", rationale=prep),
            unrelated,
            staged("cycle-20261027T125700Z-preopen2", focused=True,
                   admission="refused", next_step=prep),  # 08:57 NY
        ])
        prep_duty = duty(after, "session_prep")
        self.assertEqual(prep_duty["status"], "done")
        self.assertEqual(prep_duty["done_by"], "cycle-20261027T125700Z-preopen2")
        self.assertNotIn("session_prep", json.dumps(after["candidates"]))


class DueForecastTests(unittest.TestCase):
    NOW = datetime(2026, 10, 26, 12, 0, tzinfo=timezone.utc)

    def test_measured_forecast_excluded(self):
        order = build_work_order(
            now=self.NOW,
            forecast_items=[{
                "forecast_id": "f1", "measurement_status": "measured",
                "target_at": "2026-10-26T13:00:00Z",
            }],
        )
        self.assertEqual(order["due_forecasts"], [])

    def test_overdue_forecast_included(self):
        order = build_work_order(
            now=self.NOW,
            forecast_items=[{
                "forecast_id": "f1", "measurement_status": "overdue",
                "target_at": "2026-10-20T13:00:00Z",
                "observation_deadline": "2026-10-27T13:00:00Z",
                "opportunity_id": "opp1",
                "metric": {"name": "m", "source": {"tool": "t", "field": "f"}},
            }],
        )
        self.assertEqual(len(order["due_forecasts"]), 1)
        self.assertEqual(order["due_forecasts"][0]["forecast_id"], "f1")

    def test_open_forecast_outside_24h_window_excluded(self):
        order = build_work_order(
            now=self.NOW,
            forecast_items=[{
                "forecast_id": "f-far", "measurement_status": "open",
                "target_at": "2026-11-26T13:00:00Z",
            }],
        )
        self.assertEqual(order["due_forecasts"], [])

    def test_open_forecast_within_24h_included_and_sorted_most_urgent_first(self):
        order = build_work_order(
            now=self.NOW,
            forecast_items=[
                {
                    "forecast_id": "f-later", "measurement_status": "open",
                    "target_at": "2026-10-27T10:00:00Z",
                },
                {
                    "forecast_id": "f-sooner", "measurement_status": "open",
                    "target_at": "2026-10-26T13:00:00Z",
                },
            ],
        )
        ids = [row["forecast_id"] for row in order["due_forecasts"]]
        self.assertEqual(ids, ["f-sooner", "f-later"])

    def test_candidate_says_wait_before_target_and_measure_after(self):
        now = datetime(2026, 10, 25, 15, 5, tzinfo=timezone.utc)  # Sunday: no due duty

        def reason(target_at):
            order = build_work_order(now=now, forecast_items=[{
                "forecast_id": "f1", "measurement_status": "open",
                "target_at": target_at,
            }])
            rows = [c for c in order["candidates"] if c["kind"] == "forecast"]
            self.assertEqual(len(rows), 1)
            return rows[0]["reason"]

        ahead = reason("2026-10-26T13:00:00Z")
        self.assertIn("measure it only after that", ahead)
        self.assertNotIn("measure it now", ahead)
        self.assertIn("measure it now", reason("2026-10-25T13:00:00Z"))


class TriggerTests(unittest.TestCase):
    NOW = datetime(2026, 10, 26, 12, 0, tzinfo=timezone.utc)

    def test_opportunity_trigger_with_past_date_is_fired(self):
        order = build_work_order(
            now=self.NOW,
            opportunity_items=[{
                "opportunity_id": "opp1", "state": "watch",
                "research_state": {
                    "review_triggers": [{
                        "id": "t1", "status": "active",
                        "condition": "revisit after 2026-10-01",
                    }],
                },
            }],
        )
        self.assertEqual(len(order["fired_triggers"]), 1)
        self.assertEqual(order["fired_triggers"][0]["id"], "t1")
        self.assertEqual(order["do_not_revisit"], [])
        self.assertEqual(order["do_not_revisit"], [])

    def test_tree_node_with_future_date_is_parked_not_fired(self):
        order = build_work_order(
            now=self.NOW,
            tree_nodes=[{
                "path": "strategy/garp", "status": "parked",
                "last_touched": "2026-09-01T00:00:00Z",
                "latest": "verdict=wait; trigger=revisit by 2026-12-01",
            }],
        )
        self.assertEqual(order["fired_triggers"], [])
        self.assertEqual(len(order["do_not_revisit"]), 1)
        self.assertEqual(order["do_not_revisit"][0]["path"], "strategy/garp")
        self.assertFalse(order["do_not_revisit"][0]["fired"])
        self.assertEqual(order["parked_count"], 1)

    def test_retired_review_trigger_is_ignored(self):
        order = build_work_order(
            now=self.NOW,
            opportunity_items=[{
                "opportunity_id": "opp1", "state": "watch",
                "research_state": {
                    "review_triggers": [{
                        "id": "t1", "status": "retired",
                        "condition": "revisit after 2026-10-01",
                    }],
                },
            }],
        )
        self.assertEqual(order["fired_triggers"], [])
        self.assertEqual(order["do_not_revisit"], [])

    def test_blocked_tree_node_without_parseable_date_is_parked_not_fired(self):
        order = build_work_order(
            now=self.NOW,
            tree_nodes=[{
                "path": "market/crypto", "status": "blocked",
                "last_touched": "2026-09-01T00:00:00Z",
                "latest": "verdict=wait; trigger=revisit after earnings",
            }],
        )
        self.assertEqual(order["fired_triggers"], [])
        self.assertEqual(len(order["do_not_revisit"]), 1)
        self.assertIsNone(order["do_not_revisit"][0]["trigger_date"])

    def test_opportunity_rows_carry_the_reopen_link_after_its_cutover(self):
        # runtime/reopen_link_cutover.py: the id a rework of the item copies.
        items = [{
            "opportunity_id": "opp1", "state": "watch",
            "last_record_id": "opportunity-event:opp1-parked",
            "research_state": {"review_triggers": [
                {"id": "t1", "status": "active",
                 "condition": "revisit after 2026-10-01"},
                {"id": "t2", "status": "active",
                 "condition": "revisit after 2026-12-01"},
            ]},
        }]
        tree = [{"path": "strategy/garp", "status": "parked",
                 "latest": "verdict=wait; trigger=revisit by 2026-12-01"}]
        before = build_work_order(
            now=self.NOW, opportunity_items=items, tree_nodes=tree)
        self.assertNotIn("reopens_event_id", before["fired_triggers"][0])
        after = build_work_order(
            now=datetime(2026, 10, 30, 1, 0, tzinfo=timezone.utc),
            opportunity_items=items, tree_nodes=tree)
        self.assertEqual(after["fired_triggers"][0]["reopens_event_id"],
                         "opportunity-event:opp1-parked")
        # Parked rows stay lean; the FEEDBACK template legend has their id.
        for row in after["do_not_revisit"]:
            self.assertNotIn("reopens_event_id", row)

    def test_fired_trigger_names_the_playbook_that_armed_it(self):
        # N12: the QQY Q3 shape; the event run consumes the playbook.
        items = [{
            "opportunity_id": "opportunity-qqy-q3", "state": "new",
            "research_state": {"review_triggers": [
                {"id": "qqy-q3-release-20261029", "status": "active",
                 "condition": "Interim report published on October 29, "
                              "2026."},
                {"id": "qqy-later", "status": "active",
                 "condition": "revisit after 2026-12-01"},
            ]},
            "review_trigger_armed_by": {
                "qqy-q3-release-20261029":
                    "cycle-20261026T080015Z-qqyq3playbook1",
                "qqy-later": "cycle-20261026T080015Z-qqyq3playbook1",
            },
        }]
        # A month-name date fires at 21:00 UTC that day.
        order = build_work_order(
            now=datetime(2026, 10, 29, 21, 30, tzinfo=timezone.utc),
            opportunity_items=items)
        fired = order["fired_triggers"]
        self.assertEqual([row["id"] for row in fired],
                         ["qqy-q3-release-20261029"])
        self.assertEqual(fired[0]["playbook_cycle_id"],
                         "cycle-20261026T080015Z-qqyq3playbook1")
        for row in order["do_not_revisit"]:
            self.assertNotIn("playbook_cycle_id", row)
        trigger = next(row for row in order["candidates"]
                       if row["kind"] == "trigger")
        self.assertIn("cycle-20261026T080015Z-qqyq3playbook1",
                      trigger["reason"])


class ContinuationTests(unittest.TestCase):
    def test_populated_continuation(self):
        order = build_work_order(
            now=datetime(2026, 10, 26, 12, 0, tzinfo=timezone.utc),
            host_work_latest={
                "available": True,
                "latest": {"focus": "L3 opp=x", "next_step": "do y"},
            },
            last_decision={"status": "wait", "rationale": "reason"},
        )
        self.assertEqual(order["continuation"], {
            "focus": "L3 opp=x", "next_step": "do y",
            "last_decision_status": "wait",
            "last_decision_rationale": "reason",
        })

    def test_missing_continuation_data_defaults_to_none(self):
        order = build_work_order(
            now=datetime(2026, 10, 26, 12, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(order["continuation"], {
            "focus": None, "next_step": None,
            "last_decision_status": None, "last_decision_rationale": None,
        })


class CandidateTests(unittest.TestCase):
    NOW = datetime(2026, 10, 26, 14, 30, tzinfo=timezone.utc)  # roll due_now

    def test_duty_done_once_a_candidate_in_its_window_carries_its_line(self):
        # 2026-10-26 20:52Z is after 16:00 New York (20:00Z, EDT): the first
        # run in the window whose candidate carries the digest line did it.
        now = datetime(2026, 10, 27, 2, 16, tzinfo=timezone.utc)
        before = build_work_order(now=now)
        digest = next(d for d in before["duties"] if d["id"] == "daily_risk_digest")
        self.assertEqual(digest["status"], "due_now")
        ids = ["cycle-20261026T195347Z-syn10",
               "cycle-20261026T205249Z-syn11",
               "cycle-20261027T005925Z-qkvqpreearn1"]
        # Adversarial round 4: an accepted run in the window is no proof.
        after = build_work_order(now=now, recent_cycle_ids=ids)
        self.assertEqual(duty(after, "daily_risk_digest")["status"], "due_now")
        lines = {
            # A mention is not the line.
            ids[0]: "The daily risk digest is not due yet.",
            ids[1]: "Daily risk digest: done; cash short of the assigned "
                    "total, roll queue unchanged.",
            ids[2]: "Daily risk digest: done, unchanged since the last run.",
        }
        decisions = [{"cycle_id": cid, "focused": False, "rationale": text,
                      "duty_outputs": duty_outputs(
                          {"decision": {"rationale": text}})}
                     for cid, text in lines.items()]
        after = build_work_order(now=now, recent_cycle_ids=ids,
                                 recent_decisions=decisions)
        digest = duty(after, "daily_risk_digest")
        self.assertEqual(digest["status"], "done")
        self.assertEqual(digest["done_by"], "cycle-20261026T205249Z-syn11")
        self.assertNotIn("daily_risk_digest", json.dumps(after.get("candidates")))
        # Today's accepted staged candidate closes it too, from
        # host_work.result.
        result = {"cycle_id": ids[1], "host_work": {
            "result": "Daily risk digest: done in the chat reply."}}
        staged = build_work_order(now=now, staged_today=[
            staged_candidate_summary(result, "accepted")])
        self.assertEqual(duty(staged, "daily_risk_digest")["done_by"], ids[1])

    def test_only_an_accepted_line_reporting_the_digest_done_closes_it(self):
        """Adversarial round 5: "not done" and future-work lines, a
        host_work.next_step and refused candidates closed the duty."""
        now = datetime(2026, 10, 27, 2, 16, tzinfo=timezone.utc)
        cycle = "cycle-20261026T205249Z-syn11"
        not_done = [
            {"decision": {"rationale": "Daily risk digest: not done; the "
                                       "account read failed."}},
            {"decision": {"rationale": "Daily risk digest: pending."}},
            {"decision": {"rationale": "Daily risk digest: done next run."}},
            {"decision": {"rationale": "Daily risk digest: done later."}},
            {"host_work": {"next_step": "Daily risk digest: done after the "
                                        "close."}},
            {"host_work": {"next_step": "Daily risk digest: done."}},
        ]
        for data in not_done:
            with self.subTest(data=data):
                self.assertEqual(duty_outputs(data), [])
                order = build_work_order(now=now, staged_today=[
                    staged_candidate_summary({"cycle_id": cycle, **data},
                                             "accepted")])
                self.assertEqual(duty(order, "daily_risk_digest")["status"],
                                 "due_now")
        done = {"cycle_id": cycle, "decision": {
            "rationale": "Daily risk digest: done; nothing new to flag."}}
        refused = build_work_order(now=now, staged_today=[
            staged_candidate_summary(done, admission)
            for admission in ("refused", "pending")])
        self.assertEqual(duty(refused, "daily_risk_digest")["status"],
                         "due_now")
        accepted = build_work_order(now=now, staged_today=[
            staged_candidate_summary(done, "accepted")])
        self.assertEqual(duty(accepted, "daily_risk_digest")["done_by"], cycle)

    def test_weekly_review_done_only_by_a_candidate_with_its_line(self):
        now = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)  # Sun Prague
        ids = ["cycle-20261101T090000Z-review1",
               "cycle-20261101T100000Z-review2"]
        texts = ["Weekly review: not done yet.",
                 "Weekly review: done; two instruction changes proposed."]
        decisions = [{"cycle_id": cid, "rationale": text,
                      "duty_outputs": duty_outputs(
                          {"decision": {"rationale": text}})}
                     for cid, text in zip(ids, texts)]
        order = build_work_order(now=now, recent_cycle_ids=ids,
                                 recent_decisions=decisions[:1])
        weekly = duty(order, "weekly_review")
        self.assertEqual(weekly["status"], "due_now")
        self.assertTrue(weekly["label"].endswith(DUE_DETAIL["weekly_review"]))
        self.assertIn("\"Weekly review: done\"", weekly["label"])
        order = build_work_order(now=now, recent_cycle_ids=ids,
                                 recent_decisions=decisions)
        self.assertEqual(duty(order, "weekly_review")["done_by"], ids[1])

    def test_capital_allocation_done_only_by_a_candidate_with_its_line(self):
        now = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)  # Sun Prague
        ids = ["cycle-20261101T090000Z-alloc1",
               "cycle-20261101T100000Z-alloc2"]
        texts = ["Capital allocation: done later, reads failed.",
                 "Capital allocation: done; trim and hedge proposed."]
        decisions = [{"cycle_id": cid, "rationale": text,
                      "duty_outputs": duty_outputs(
                          {"decision": {"rationale": text}})}
                     for cid, text in zip(ids, texts)]
        order = build_work_order(now=now, recent_cycle_ids=ids,
                                 recent_decisions=decisions[:1])
        self.assertEqual(duty(order, "capital_allocation")["status"], "due_now")
        order = build_work_order(now=now, recent_cycle_ids=ids,
                                 recent_decisions=decisions)
        self.assertEqual(duty(order, "capital_allocation")["done_by"], ids[1])

    def test_cycle_before_the_window_does_not_complete_a_duty(self):
        now = datetime(2026, 10, 26, 21, 0, tzinfo=timezone.utc)
        order = build_work_order(now=now, recent_cycle_ids=[
            "cycle-20261026T195347Z-syn10", "not-a-cycle-id",
        ])
        digest = next(d for d in order["duties"] if d["id"] == "daily_risk_digest")
        self.assertEqual(digest["status"], "due_now")

    def test_due_duty_promoted_first(self):
        order = build_work_order(now=self.NOW)
        self.assertEqual(order["candidates"][0]["kind"], "duty")
        self.assertEqual(order["candidates"][0]["id"], "roll_run")

    def test_fired_trigger_promoted_when_no_due_duty_or_forecast(self):
        now = datetime(2026, 10, 25, 15, 5, tzinfo=timezone.utc)  # Sunday: no due duty
        order = build_work_order(
            now=now,
            opportunity_items=[{
                "opportunity_id": "opp1", "state": "watch",
                "research_state": {
                    "review_triggers": [{
                        "id": "t1", "status": "active",
                        "condition": "revisit after 2026-10-01",
                    }],
                },
            }],
        )
        kinds = [row["kind"] for row in order["candidates"]]
        self.assertIn("trigger", kinds)

    def test_parked_not_fired_items_never_appear_in_candidates(self):
        now = datetime(2026, 10, 25, 15, 5, tzinfo=timezone.utc)  # Sunday: no due duty
        order = build_work_order(
            now=now,
            tree_nodes=[{
                "path": "strategy/garp", "status": "parked",
                "last_touched": "2026-09-01T00:00:00Z",
                "latest": "verdict=wait; trigger=revisit by 2099-12-01",
            }],
        )
        self.assertEqual(order["fired_triggers"], [])
        for candidate in order["candidates"]:
            self.assertNotEqual(candidate.get("id"), "strategy/garp")

    def test_opportunity_candidate_skips_watch_and_stuck_questions(self):
        now = datetime(2026, 10, 25, 15, 5, tzinfo=timezone.utc)

        def opp(oid, state, attempts):
            return {
                "opportunity_id": oid, "state": state,
                "research_state": {
                    "missing_information": [{"id": f"q-{oid}", "status": "open"}],
                    "next_question_id": f"q-{oid}",
                },
                "next_question_metrics": {
                    "selected_count": attempts, "revisit_attempts": 0,
                },
            }

        order = build_work_order(now=now, opportunity_items=[
            opp("parked", "watch", 0),
            opp("stuck", "researching", 11),
            opp("busy", "researching", 3),
            opp("fresh", "researching", 1),
        ])
        picked = [
            row for row in order["candidates"] if row["kind"] == "opportunity"
        ]
        self.assertEqual([row["id"] for row in picked], ["fresh"])
        # Round 6 L41: the reason names the fixed ordering it came from and
        # claims no judgment of how close the question is to resolution.
        self.assertEqual(
            picked[0]["reason"],
            "Open missing_information item q-fresh has 1 prior attempt(s); "
            "next in the Mac's fixed state and attempt ordering of open "
            "opportunities (lifecycle state, then fewer attempts, then id), "
            "not a judgment of closeness to resolution.")

    def test_never_touched_family_wins_exploration_slot(self):
        now = datetime(2026, 10, 25, 15, 5, tzinfo=timezone.utc)
        order = build_work_order(
            now=now,
            families_used={"garp": 5},
            known_families=["garp", "deep_value_fcf"],
        )
        exploration = [
            row for row in order["candidates"]
            if row["kind"] == "exploration_family"
        ]
        self.assertEqual(len(exploration), 1)
        self.assertEqual(exploration[0]["id"], "deep_value_fcf")


def pending_review(outcome_id):
    return {"id": outcome_id, "outcome": "forecast_miss",
            "subject": "opportunity-x",
            "forecast": "last price in 1..2 by 2026-10-30, p=0.7",
            "happened": "last price observed 3: resolved false"}


class OutcomeReviewTests(unittest.TestCase):
    """docs/LEARNING_LOOP.md revised first slice: one adverse outcome a day
    (two on Saturday, Prague) after OUTCOME_LESSONS_EFFECTIVE_AT."""

    MONDAY = datetime(2026, 11, 2, 8, 0, tzinfo=timezone.utc)
    SATURDAY = datetime(2026, 10, 31, 8, 0, tzinfo=timezone.utc)
    PENDING = {"pending": [pending_review("forecast-outcome:f2"),
                           pending_review("forecast-outcome:f3"),
                           pending_review("card:b")]}

    def reviews(self, now, block):
        order = build_work_order(now=now, outcome_reviews=block)
        return [row for row in order["candidates"]
                if row["kind"] == "outcome_review"]

    def test_one_per_weekday_with_the_full_entry_shape(self):
        rows = self.reviews(self.MONDAY, self.PENDING)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["id"], "forecast-outcome:f2")
        self.assertEqual(set(row), {
            "kind", "id", "outcome", "subject", "forecast", "happened",
            "request", "reason",
        })
        self.assertIn("in 1..2", row["forecast"])
        self.assertIn("resolved false", row["happened"])
        self.assertIn('"reviews": "forecast-outcome:f2"', row["request"])
        self.assertIn("thesis_wrong", row["request"])
        self.assertIn("preventable", row["request"])

    def test_two_on_saturday(self):
        rows = self.reviews(self.SATURDAY, self.PENDING)
        self.assertEqual([row["id"] for row in rows],
                         ["forecast-outcome:f2", "forecast-outcome:f3"])

    def test_reviews_accepted_today_use_up_the_budget(self):
        done = {"reviews": "forecast-outcome:f1",
                "at": "2026-11-02T07:30:00Z"}
        block = dict(self.PENDING, recent_reviews=[done])
        self.assertEqual(self.reviews(self.MONDAY, block), [])
        done = dict(done, at="2026-10-31T07:30:00Z")
        block = dict(self.PENDING, recent_reviews=[done])
        self.assertEqual(len(self.reviews(self.SATURDAY, block)), 1)
        # Yesterday's review leaves today's budget untouched.
        self.assertEqual(len(self.reviews(self.MONDAY, block)), 1)

    def test_a_reviewed_outcome_is_never_selected(self):
        block = dict(self.PENDING, recent_reviews=[{
            "reviews": "forecast-outcome:f2", "at": "2026-10-30T09:00:00Z"}])
        rows = self.reviews(self.MONDAY, block)
        self.assertEqual([row["id"] for row in rows], ["forecast-outcome:f3"])

    def test_nothing_is_asked_before_the_cutover(self):
        before = datetime(2026, 10, 28, 12, 0, tzinfo=timezone.utc)
        self.assertEqual(self.reviews(before, self.PENDING), [])

    def test_write_next_run_reads_the_feedback_lessons_block(self):
        from .work_order import write_next_run

        inputs = pathlib.Path(tempfile.mkdtemp(prefix="work-order-")) / "in"
        inputs.mkdir()
        path = write_next_run(
            inputs, now=self.MONDAY,
            feedback={"lessons": {"outcome_reviews": self.PENDING}},
        )
        order = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(
            [row["id"] for row in order["candidates"]
             if row["kind"] == "outcome_review"],
            ["forecast-outcome:f2"],
        )


class SizeCapTests(unittest.TestCase):
    def test_oversized_order_is_trimmed_under_the_byte_budget(self):
        now = datetime(2026, 10, 26, 12, 0, tzinfo=timezone.utc)
        huge_pending = [
            {
                "name": f"cycle-{i:04d}-" + ("x" * 40) + ".semantic.json",
                "cycle_id": f"cycle-{i:04d}",
            }
            for i in range(500)
        ]
        huge_forecasts = [
            {
                "forecast_id": f"f-{i:04d}", "measurement_status": "overdue",
                "target_at": "2026-10-20T00:00:00Z",
                "opportunity_id": f"opp-{i:04d}" * 5,
                "metric": {
                    "name": "metric " * 20,
                    "source": {"tool": "tool", "field": "field " * 20},
                },
            }
            for i in range(500)
        ]
        huge_tree = [
            {
                "path": f"strategy/node-{i:04d}", "status": "parked",
                "last_touched": "2026-01-01T00:00:00Z",
                "latest": ("x" * 600) + f" trigger=revisit by 2099-01-{1 + i % 28:02d}",
            }
            for i in range(500)
        ]
        order = build_work_order(
            now=now,
            pending_staged_candidates=huge_pending,
            forecast_items=huge_forecasts,
            tree_nodes=huge_tree,
        )
        serialized = json.dumps(order).encode("utf-8")
        self.assertLessEqual(len(serialized), MAX_BYTES)

    def test_untrimmable_overflow_stops_and_says_so(self):
        """Round 5 S1 (r5/fit_budget_hang.py): a roll queue alone over the
        budget made the old fit loop forever, so NEXT_RUN was never
        written. The host's file now ends after one pass over SHED_ORDER,
        keeps what the host acts on whole and says it is over the cap."""
        import threading

        order = {
            "roll_queue": [{"underlying": "X" * 100}] * 400,
            "candidates": [1, 2], "scan_candidates": [{"symbol": "S"}],
            "omissions": [],
        }
        result = {}
        worker = threading.Thread(
            target=lambda: result.update(host=host_file(order)), daemon=True)
        worker.start()
        worker.join(timeout=5)
        self.assertFalse(worker.is_alive(), "host_file did not terminate")
        host = result["host"]
        self.assertEqual(host["candidates"], [1, 2])
        self.assertEqual(len(host["roll_queue"]), 400)
        self.assertNotIn("scan_candidates", host)
        # FEEDBACK carries scan_candidates, so the cut is a move there.
        cut = omission_sections(host["omissions"], {"scan_candidates": {}})
        self.assertEqual((cut["shed"], cut["moved"], cut["dropped"]),
                         ([], ["scan_candidates"], []))
        cut = omission_sections(host["omissions"], {})
        self.assertEqual((cut["shed"], cut["moved"], cut["dropped"]),
                         (["scan_candidates"], [], []))
        self.assertIn("largest: roll_queue", cut["over_cap"])


class RobustnessTests(unittest.TestCase):
    def test_no_arguments_never_raises(self):
        order = build_work_order()
        self.assertIn("candidates", order)
        self.assertEqual(order["omissions"], [])

    def test_garbage_typed_arguments_never_raise(self):
        order = build_work_order(
            now=datetime(2026, 10, 26, 12, 0, tzinfo=timezone.utc),
            pending_staged_candidates="not a list",
            forecast_items=None,
            opportunity_items=123,
            tree_nodes={"not": "a list"},
            families_used="also not a mapping",
            known_families=None,
            host_work_latest="nope",
            last_decision=["nope"],
        )
        self.assertEqual(order["due_forecasts"], [])
        self.assertEqual(order["fired_triggers"], [])
        self.assertEqual(order["do_not_revisit"], [])
        self.assertEqual(
            order["continuation"],
            {
                "focus": None, "next_step": None,
                "last_decision_status": None,
                "last_decision_rationale": None,
            },
        )

    def test_budget_is_copied_not_invented(self):
        order = build_work_order()
        self.assertEqual(order["budget"], dict(RUN_BUDGET))
        self.assertEqual(order["budget"]["research_tool_calls"], 20)
        self.assertEqual(order["budget"]["underlyings_per_run"], 1)

    def test_a_raising_attachment_or_projection_still_writes_next_run(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as temporary:
            inputs = pathlib.Path(temporary) / "host_input"
            inputs.mkdir()
            with patch(
                "runtime.memory_packets.attach_memory_packets",
                side_effect=KeyError("QXYZ"),
            ), patch(
                "runtime.work_order.roll_queue_decisions",
                side_effect=TypeError("'int' object is not iterable"),
            ):
                path = write_next_run(
                    inputs, feedback={}, now=FRESH_NOW,
                    projection_errors=[
                        {"section": "decision_cards", "error": "TypeError"}],
                )
            order = json.loads(path.read_text(encoding="utf-8"))
        self.assertIn("memory_packets: KeyError", order["omissions"])
        self.assertIn("roll_queue_decisions: TypeError", order["omissions"])
        self.assertIn(
            "decision_cards: unavailable this pass (TypeError); unknown, "
            "not empty",
            order["omissions"],
        )
        # The exception text can quote host input; only its type is shown.
        self.assertFalse(any("QXYZ" in row for row in order["omissions"]))


# 17:31 New York on Tuesday 2026-10-27, after the close: the 2026-10-26
# statement is one session behind.
FRESH_NOW = datetime(2026, 10, 27, 21, 31, tzinfo=timezone.utc)


def book(day="2026-10-26", status="ok", reason=None):
    return {
        "book_feed": {"status": status, "statement_date": day,
                      "reason": reason, "checked_at": "2026-10-27T05:30:00Z"},
        "book_events": [{"type": "assignment", "underlying": "XYZ"}],
        "premium_hints": [
            {"type": "covered_call_capacity", "underlying": "ABC"}],
        "risk_flags": [{"type": "short_put_over_cap", "underlying": "ABC"}],
        "fill_observations": [
            {"instruction_id": "instr-1",
             "instruction_epoch": "2026-10-23T14:00:00.000000Z",
             "symbol": "XYZ", "card_id": "card:cycle:c1",
             "state": "fill_candidate", "statement_date": day}],
    }


class BookDiagnosticsTests(unittest.TestCase):
    """DQ10 follow-up (2026-10-31): book_reconcile and fill_observations had
    no home when NEXT_RUN left them out over its cap; FEEDBACK carries them
    as NEXT_RUN builds them."""

    def test_feedback_carries_what_next_run_builds(self):
        from .work_order import book_diagnostics

        feed = {**book(), "book_reconcile": {
            "status": "unexplained_differences",
            "statement_date": "2026-10-26", "detail": "dropped"}}
        order = build_work_order(now=FRESH_NOW, book_feed=feed)
        diagnostics = book_diagnostics(feed)
        self.assertEqual(diagnostics["fill_observations"],
                         order["fill_observations"])
        self.assertEqual(diagnostics["book_reconcile"],
                         order["book_reconcile"])
        self.assertEqual(diagnostics["book_reconcile"], {
            "status": "unexplained_differences",
            "statement_date": "2026-10-26"})
        self.assertEqual(len(diagnostics["fill_observations"]), 1)
        # No feed: nothing, as NEXT_RUN says it.
        self.assertEqual(book_diagnostics(None),
                         {"book_reconcile": None, "fill_observations": []})
        self.assertEqual(book_diagnostics({"book_reconcile": "garbage"}),
                         {"book_reconcile": None, "fill_observations": []})


class BookFeedTests(unittest.TestCase):
    def test_stress_review_is_word_only_and_survives_the_host_diet(self):
        from runtime.next_run_diet import host_file

        for coverage, word in (
            ("short", "put exposure under stress: review due"),
            ("covered", "put exposure under stress: cash covered"),
            ("unknown", "put exposure under stress: inputs unavailable; review due"),
        ):
            with self.subTest(coverage=coverage):
                feed = book("2026-10-26")
                feed["put_cash_coverage"] = {
                    "status": coverage, "statement_date": "2026-10-26",
                    "strike_cash": 123456.0, "account": "private-account",
                }
                order = build_work_order(now=FRESH_NOW, book_feed=feed)
                self.assertEqual(order["put_stress_review"], word)
                self.assertEqual(host_file(order)["put_stress_review"], word)
                self.assertIsNone(re.search(r"\d", word))
                self.assertNotIn("private-account", json.dumps(order))

    def test_stale_stress_inputs_never_get_a_cash_covered_word(self):
        feed = book("2026-10-23")
        feed["put_cash_coverage"] = {
            "status": "covered", "statement_date": "2026-10-23"}
        order = build_work_order(now=FRESH_NOW, book_feed=feed)
        self.assertEqual(
            order["put_stress_review"],
            "put exposure under stress: inputs unavailable; review due")

    def test_capital_allocation_includes_stressed_assignment_review(self):
        """#916: put stress is one input of the weekly allocation review,
        no longer the whole weekly review."""
        from runtime.next_run_diet import host_file

        now = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
        order = build_work_order(now=now)
        duty = next(d for d in order["duties"] if d["id"] == "capital_allocation")
        self.assertEqual(duty["status"], "due_now")
        self.assertIn("stressed short-put assignment", duty["label"])
        weekly = next(d for d in order["duties"] if d["id"] == "weekly_review")
        self.assertNotIn("stressed short-put", weekly["label"])
        self.assertIn("recommendations against what happened", weekly["label"])
        host = host_file(order)
        host_duty = next(d for d in host["duties"] if d["id"] == "capital_allocation")
        self.assertIn("stressed short-put assignment", host_duty["label"])
        self.assertEqual(host["put_stress_review"], order["put_stress_review"])

    def test_book_events_are_words_and_symbols_only_and_capped(self):
        symbols = [f"S{chr(65 + i)}" for i in range(12)]
        order = build_work_order(now=FRESH_NOW, book_feed={
            "book_feed": {"status": "ok", "statement_date": "2026-10-26",
                          "reason": None, "checked_at": "2026-10-27T05:30:00Z"},
            "book_events": [
                {"type": "assignment", "underlying": symbol, "strike": 50}
                for symbol in symbols
            ] + [
                {"type": "assignment", "underlying": "XYZ   261120P00050000"},
                {"type": "fill", "underlying": "XYZ"},
            ],
        })
        self.assertEqual(order["book_feed"], {
            "status": "ok", "statement_date": "2026-10-26", "reason": None,
            "put_cash_coverage": "unknown"})
        self.assertEqual(len(order["book_events"]), MAX_BOOK_EVENTS)
        self.assertEqual(
            {tuple(sorted(row)) for row in order["book_events"]},
            {("type", "underlying")},
        )
        published = json.dumps(
            [order["book_feed"], order["book_events"]]
        ).replace("2026-10-26", "")
        self.assertIsNone(re.search(r"\d", published))
        self.assertTrue(any(
            text.startswith("book_events:") for text in order["omissions"]
        ))

    def test_unknown_status_or_reason_degrades_to_unavailable(self):
        order = build_work_order(book_feed={
            "book_feed": {"status": "great", "statement_date": "26/10/2026",
                          "reason": "account U0000001 locked"},
        })
        self.assertEqual(order["book_feed"], {
            "status": "unavailable", "statement_date": None,
            "reason": "no_feed_yet", "put_cash_coverage": "unknown",
        })
        self.assertEqual(order["book_events"], [])


class BookStalenessTests(unittest.TestCase):
    """docs/ALWAYS_ON_AZURE.md section 7: never fabricate freshness."""

    def feed(self, now, day="2026-10-26", origin=None, **kwargs):
        order = build_work_order(now=now, book_feed=book(day, **kwargs),
                                 executor_origin=origin)
        return order["book_feed"], order

    def test_a_current_statement_is_unchanged_on_the_primary(self):
        for now in (
            FRESH_NOW,
            # Wednesday 11:00 New York: Tuesday is the last closed session.
            datetime(2026, 10, 28, 15, 0, tzinfo=timezone.utc),
        ):
            for origin in (None, "local_primary", "manual"):
                with self.subTest(now=now, origin=origin):
                    feed, order = self.feed(now, origin=origin)
                    self.assertEqual(feed, {"status": "ok",
                                            "statement_date": "2026-10-26",
                                            "reason": None,
                                            "put_cash_coverage": "unknown"})
                    self.assertIsNone(order["book_stale"])

    def test_two_trading_days_behind_the_last_close_is_stale(self):
        cases = (
            # Wednesday 16:30 New York: Tuesday and Wednesday are missing.
            ("2026-10-26", datetime(2026, 10, 28, 20, 30, tzinfo=timezone.utc),
             True),
            # Friday statement, Monday before and after the close: fresh.
            ("2026-10-23", datetime(2026, 10, 26, 14, 0, tzinfo=timezone.utc),
             False),
            ("2026-10-23", datetime(2026, 10, 26, 20, 30, tzinfo=timezone.utc),
             False),
            # Tuesday after the close: Monday and Tuesday are missing.
            ("2026-10-23", datetime(2026, 10, 27, 20, 30, tzinfo=timezone.utc),
             True),
            # Thanksgiving (2026-11-26) is no session: Friday after the
            # close is one behind a Wednesday statement, Monday two.
            ("2026-11-25", datetime(2026, 11, 27, 21, 30, tzinfo=timezone.utc),
             False),
            ("2026-11-25", datetime(2026, 11, 30, 21, 30, tzinfo=timezone.utc),
             True),
        )
        for day, now, stale in cases:
            with self.subTest(day=day, now=now):
                feed, _order = self.feed(now, day=day, origin="local_primary")
                expected = (
                    {"status": "unavailable", "statement_date": day,
                     "reason": "stale", "put_cash_coverage": "unknown"}
                    if stale
                    else {"status": "ok", "statement_date": day,
                          "reason": None, "put_cash_coverage": "unknown"})
                self.assertEqual(feed, expected)

    def test_an_old_unavailable_feed_is_reported_as_stale(self):
        feed, _order = self.feed(
            datetime(2026, 10, 29, 20, 30, tzinfo=timezone.utc),
            status="unavailable", reason="ibkr_lock",
        )
        self.assertEqual(feed["reason"], "stale")

    def test_a_fallback_writer_never_vouches_for_the_book(self):
        for origin in ("github_fallback", "azure_fallback", "github_event"):
            with self.subTest(origin=origin):
                feed, order = self.feed(FRESH_NOW, origin=origin)
                self.assertEqual(feed, {"status": "unavailable",
                                        "statement_date": "2026-10-26",
                                        "reason": "stale",
                                        "put_cash_coverage": "unknown"})
                self.assertEqual(order["book_stale"]["as_of"], "2026-10-26")
        # Nothing to be stale about: the feed never ran.
        order = build_work_order(now=FRESH_NOW, book_feed={},
                                 executor_origin="azure_fallback")
        self.assertEqual(order["book_feed"]["reason"], "no_feed_yet")
        self.assertIsNone(order["book_stale"])

    def test_stale_symbols_are_kept_and_marked_never_refreshed(self):
        # Thursday 10:30 New York, in the US session, three sessions after
        # Monday's statement.
        now = datetime(2026, 10, 29, 14, 30, tzinfo=timezone.utc)
        fresh = build_work_order(now=FRESH_NOW, book_feed=book())
        stale = build_work_order(now=now, book_feed=book())
        for key in ("book_events", "premium_hints", "risk_flags",
                    "fill_observations"):
            self.assertEqual(stale[key], fresh[key], key)
        self.assertEqual(stale["book_stale"]["as_of"], "2026-10-26")
        self.assertEqual(stale["book_stale"]["sections"],
                         list(BOOK_STALE_SECTIONS))
        premium = [row for row in stale["candidates"]
                   if row["kind"] == "premium"]
        self.assertEqual([row["id"] for row in premium], ["premium-ABC"])
        self.assertIn("Book as of 2026-10-26 (stale)", premium[0]["reason"])
        # Words and dates only (docs/FLEX_DAILY.md): no counts or amounts.
        published = json.dumps(
            [stale["book_feed"], stale["book_stale"]]
        ).replace("2026-10-26", "")
        self.assertIsNone(re.search(r"\d", published))

    def test_last_completed_session_skips_weekends_and_holidays(self):
        self.assertEqual(
            str(last_completed_us_session(
                datetime(2026, 11, 30, 14, 0, tzinfo=timezone.utc))),
            "2026-11-27")
        self.assertEqual(
            str(last_completed_us_session(
                datetime(2026, 11, 27, 4, 0, tzinfo=timezone.utc))),
            "2026-11-25")


class WriteNextRunIntegrationTests(unittest.TestCase):
    def test_run_host_cycle_writes_next_run_alongside_feedback(self):
        directory = pathlib.Path(tempfile.mkdtemp(prefix="work-order-"))
        inputs = directory / "host_input"
        inputs.mkdir()
        journal_path = directory / "journal.jsonl"

        data = full_cycle_input(
            cycle_id="cycle-work-order-1",
            as_of="2026-09-16T14:00:00Z",
            findings=[finding(
                "TREE venue/prediction-markets [exploring] touched once",
            )],
        )
        (inputs / "a-accepted.json").write_text(
            json.dumps(data), encoding="utf-8")

        self.assertEqual(
            main(["--input-dir", str(inputs), "--journal", str(journal_path)]),
            0,
        )

        next_run_path = inputs / "NEXT_RUN.json"
        self.assertTrue(next_run_path.exists())
        order = json.loads(next_run_path.read_text(encoding="utf-8"))
        for key in (
            "generated_at", "feedback_generated_at",
            "as_of_last_finalized_cycle", "pending_staged_candidates",
            "duties", "due_forecasts", "fired_triggers", "parked_count",
            "do_not_revisit", "continuation", "candidates", "open_cards",
            "book_feed", "book_stale", "book_events", "premium_hints",
            "risk_flags", "note", "budget", "omissions",
        ):
            self.assertIn(key, order)
        self.assertEqual(order["book_feed"], {
            "status": "unavailable", "statement_date": None,
            "reason": "no_feed_yet", "put_cash_coverage": "unknown",
        })
        self.assertLessEqual(
            len(next_run_path.read_text(encoding="utf-8").encode("utf-8")),
            MAX_BYTES,
        )

        feedback = json.loads(
            (inputs / "FEEDBACK.json").read_text(encoding="utf-8"))
        self.assertEqual(
            order["feedback_generated_at"], feedback["generated_at"],
        )
        # A research-only WAIT is an open card in FEEDBACK's drill-down but
        # not an action item, so NEXT_RUN's open_cards stays empty.
        self.assertEqual(feedback["decision_cards"]["count"], 1)
        card = feedback["decision_cards"]["cards"][0]
        self.assertEqual(card["card_id"], "card:cycle:cycle-work-order-1")
        # Both are the defaults diet.trimmed names, so the keys are left out.
        self.assertNotIn("is_open", card)
        self.assertNotIn("needs_action", card)
        self.assertEqual(order["open_cards"], [])

    def test_refresh_by_a_fallback_origin_publishes_the_book_as_stale(self):
        from unittest import mock

        from . import book_events as be
        from .audit_store import AuditJournal

        directory = pathlib.Path(tempfile.mkdtemp(prefix="work-order-"))
        inputs = directory / "host_input"
        inputs.mkdir()
        journal_path = directory / "journal.jsonl"
        now = datetime.now(timezone.utc)
        # The newest closed session: current on any clock.
        day = str(last_completed_us_session(now))
        be.write_spool_file(directory / "state", be.FEED_KIND,
                            be.feed_payload("ok", day, None, now))
        be.ingest_spool(AuditJournal(journal_path),
                        state_dir=directory / "state")

        def refresh(*origin):
            self.assertEqual(main([
                "--input-dir", str(inputs), "--journal", str(journal_path),
                "--refresh-feedback-only", *origin,
            ]), 0)
            return json.loads(
                (inputs / "NEXT_RUN.json").read_text(encoding="utf-8"))

        self.assertEqual(refresh()["book_feed"], {
            "status": "ok", "statement_date": day, "reason": None,
            "put_cash_coverage": "unknown"})
        for origin, environ in (
            ("github_fallback", {"GITHUB_ACTIONS": "true",
                                 "CONTAINER_APP_JOB_EXECUTION_NAME": ""}),
            ("azure_fallback", {"GITHUB_ACTIONS": "",
                                "CONTAINER_APP_JOB_EXECUTION_NAME": "job-1"}),
            ("github_event", {"GITHUB_ACTIONS": "true",
                              "CONTAINER_APP_JOB_EXECUTION_NAME": ""}),
        ):
            with self.subTest(origin=origin), \
                    mock.patch.dict("os.environ", environ):
                order = refresh("--executor-origin", origin)
                self.assertEqual(order["book_feed"], {
                    "status": "unavailable", "statement_date": day,
                    "reason": "stale", "put_cash_coverage": "unknown"})
                self.assertEqual(order["book_stale"]["as_of"], day)

    def test_a_filled_instruction_closes_the_card_and_drops_from_open_cards(
        self,
    ):
        directory = pathlib.Path(tempfile.mkdtemp(prefix="work-order-"))
        inputs = directory / "host_input"
        inputs.mkdir()
        journal_path = directory / "journal.jsonl"

        data = full_cycle_input(
            cycle_id="cycle-work-order-closed",
            as_of="2026-09-16T14:00:00Z",
        )
        (inputs / "a-accepted.json").write_text(
            json.dumps(data), encoding="utf-8")
        self.assertEqual(
            main(["--input-dir", str(inputs), "--journal", str(journal_path)]),
            0,
        )
        from .audit_store import AuditJournal
        journal = AuditJournal(journal_path)
        journal.append(
            record_id="order-instruction:cycle-work-order-closed:0:create",
            record_type="order_instruction_event",
            agent="sovereign-host",
            caused_by=(
                "cycle-receipt:cycle-work-order-closed",
            ),
            payload={
                "cycle_id": "cycle-work-order-closed",
                "operation": "create",
                "verified_present": True,
                "instruction_id": "ibkr-closed-1",
                "instruction": {"action": "SELL"},
            },
        )
        journal.append(
            record_id="instruction-reconciliation:closed-1",
            record_type="instruction_reconciliation",
            agent="sovereign-host",
            caused_by=(
                "cycle-receipt:cycle-work-order-closed",
            ),
            payload={
                "recommendation_id": "cycle-work-order-closed",
                "instruction_id": "ibkr-closed-1",
                "status": "accepted_unchanged",
                "execution_state": "executed",
                "submission_state": "submitted",
                "saved_instruction_deleted": False,
                "actual_submitted_order": {"normalized": {"quantity": 2}},
                "matching_trades": [{"quantity": 2,
                                     "trade_time": "2026-09-16T14:00:00Z"}],
            },
        )
        self.assertEqual(
            main(["--input-dir", str(inputs), "--journal", str(journal_path),
                 "--refresh-feedback-only"]),
            0,
        )
        feedback = json.loads(
            (inputs / "FEEDBACK.json").read_text(encoding="utf-8"))
        card = feedback["decision_cards"]["cards"][0]
        self.assertEqual(card["instruction_lifecycle_state"], "filled")
        self.assertFalse(card["is_open"])
        order = json.loads(
            (inputs / "NEXT_RUN.json").read_text(encoding="utf-8"))
        self.assertEqual(order["open_cards"], [])


def roll_decision(cycle_id, decided_at, rationale, *, focused=False):
    return {"cycle_id": cycle_id, "decided_at": decided_at,
            "rationale": rationale, "focused": focused}


class RollQueueTests(unittest.TestCase):
    # Tuesday 2026-10-27, 11:30 America/New_York.
    NOW = datetime(2026, 10, 27, 15, 30, tzinfo=timezone.utc)

    def test_dispositions_parse_in_any_case(self):
        rows = parse_roll_dispositions(
            "Census done: 4 due.\nQZJ short calls: queued\n"
            "qwk Short Puts: STAGED; QXYZ short options: No-Valid-Roll. "
            "QJZ B short calls: blocked (no live quotes)\n"
            "Also F short calls: unknown, QZXX short call: queued")
        self.assertEqual(
            [(r["underlying"], r["options"], r["disposition"]) for r in rows],
            [("QZJ", "calls", "queued"), ("QWK", "puts", "staged"),
             ("QXYZ", "options", "no-valid-roll"),
             ("QJZ B", "calls", "blocked"), ("F", "calls", "unknown"),
             ("QZXX", "calls", "queued")])

    def test_non_tickers_numbers_and_other_words_never_cross(self):
        rows = parse_roll_dispositions(
            "QWK 5 short puts: queued\n241220P00150000 short puts: queued\n"
            "XYZ short calls: queued at 1.25 credit for 3 contracts\n"
            "QZJ short calls: rolled\nshort calls: queued\n"
            "TOOLONGTICKERNAME short calls: queued")
        self.assertEqual(rows, [
            {"underlying": "XYZ", "options": "calls", "disposition": "queued"}])

    def test_at_most_twenty_rows_and_a_later_line_updates_a_kept_row(self):
        lines = [f"Q{chr(65 + n)} short calls: queued" for n in range(25)]
        rows = parse_roll_dispositions(
            "\n".join([*lines, "QA short calls: staged"]))
        self.assertEqual(len(rows), MAX_ROLL_QUEUE)
        self.assertEqual(rows[0], {"underlying": "QA", "options": "calls",
                                   "disposition": "staged"})
        self.assertEqual(rows[-1]["underlying"], "QT")

    def test_newest_full_review_today_with_its_full_rationale(self):
        newest = "x" * 200 + "\nQZJ short calls: staged\nQWK short puts: queued"
        order = build_work_order(now=self.NOW, recent_decisions=[
            roll_decision("cycle-a", "2026-10-26T19:00:00Z",
                          "OLD short calls: queued"),
            roll_decision("cycle-b", "2026-10-27T14:20:00Z",
                          "QZJ short calls: queued\nQJK short puts: queued"),
            roll_decision("cycle-c", "2026-10-27T15:10:00+00:00", newest),
            roll_decision("cycle-d", "2026-10-27T15:20:00Z",
                          "ZZZ short calls: queued", focused=True),
        ])
        self.assertGreater(newest.index("QZJ"), 160)
        self.assertEqual(order["roll_queue"], [
            {"underlying": "QZJ", "options": "calls", "disposition": "staged",
             "source_cycle_id": "cycle-c"},
            {"underlying": "QWK", "options": "puts", "disposition": "queued",
             "source_cycle_id": "cycle-c"},
        ])

    def test_empty_without_a_full_review_on_the_new_york_date(self):
        # 03:00Z is still 2026-10-26 in New York: yesterday's queue.
        yesterday = roll_decision("cycle-a", "2026-10-27T03:00:00Z",
                                  "QZJ short calls: queued")
        focused = roll_decision("cycle-b", "2026-10-27T15:00:00Z",
                                "QZJ short calls: queued", focused=True)
        order = build_work_order(
            now=datetime(2026, 10, 27, 14, 0, tzinfo=timezone.utc),
            recent_decisions=[yesterday])
        self.assertEqual(order["roll_queue"], [])
        order = build_work_order(now=self.NOW,
                                 recent_decisions=[yesterday, focused])
        self.assertEqual(order["roll_queue"], [])

    def test_write_next_run_reads_the_accepted_inputs_not_feedback(self):
        inputs = pathlib.Path(tempfile.mkdtemp(prefix="work-order-")) / "in"
        inputs.mkdir()
        rationale = "y" * 170 + "\nQZJ short calls: queued"
        path = write_next_run(
            inputs, now=self.NOW,
            feedback={"recent_reasoning": {"cycles": [{
                "cycle_id": "cycle-full", "decision": "wait",
                "rationale": rationale[:160]}]}},
            accepted_inputs=[
                {"cycle_id": "cycle-full", "host_work": None,
                 "snapshot": {"as_of": "2026-10-27T15:00:00Z"},
                 "decision": {"status": "wait", "rationale": rationale}},
                {"cycle_id": "cycle-focused", "host_work": {"focus": "x"},
                 "as_of": "2026-10-27T15:20:00Z",
                 "decision": {"rationale": "QWK short puts: queued"}},
            ])
        order = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(order["roll_queue"], [
            {"underlying": "QZJ", "options": "calls", "disposition": "queued",
             "source_cycle_id": "cycle-full"}])

    def test_run_host_cycle_passes_the_accepted_inputs(self):
        from unittest import mock

        from . import work_order

        directory = pathlib.Path(tempfile.mkdtemp(prefix="work-order-"))
        inputs = directory / "host_input"
        inputs.mkdir()
        data = full_cycle_input(cycle_id="cycle-roll-queue",
                                as_of="2026-09-16T14:00:00Z")
        data["decision"]["rationale"] = (
            "z" * 170 + "\nQZJ short calls: queued")
        (inputs / "a-accepted.json").write_text(
            json.dumps(data), encoding="utf-8")
        seen = []
        real = work_order._build_roll_queue

        def spy(decisions, now_utc):
            seen.extend(decisions)
            return real(decisions, now_utc)

        with mock.patch.object(work_order, "_build_roll_queue", spy):
            self.assertEqual(main([
                "--input-dir", str(inputs),
                "--journal", str(directory / "journal.jsonl"),
            ]), 0)
        self.assertEqual(seen, [{
            "cycle_id": "cycle-roll-queue",
            "decided_at": "2026-09-16T14:00:00Z",
            "focused": False, "rationale": data["decision"]["rationale"],
            "duty_outputs": []}])
        order = json.loads(
            (inputs / "NEXT_RUN.json").read_text(encoding="utf-8"))
        self.assertEqual(order["roll_queue"], [])

    def test_run_host_cycle_passes_the_journal_to_the_idea_funnel(self):
        from unittest import mock

        from . import work_order

        directory = pathlib.Path(tempfile.mkdtemp(prefix="work-order-"))
        inputs = directory / "host_input"
        inputs.mkdir()
        (inputs / "a-accepted.json").write_text(json.dumps(full_cycle_input(
            cycle_id="cycle-funnel", as_of="2026-09-16T14:00:00Z")),
            encoding="utf-8")
        panel = finalist_panel("azure-a-analysts-20990101T000000Z", "FTNT",
                               observed="2099-01-01T00:00:00Z",
                               expires="2099-01-05T00:00:00Z")
        inbox = directory / "research_inbox" / "azure-a-analysts"
        inbox.mkdir(parents=True)
        (inbox / f"{panel['record_id']}.json").write_text(
            json.dumps(panel), encoding="utf-8")
        seen = []
        real = work_order.discovery_facts

        def spy(feedback, records, accepted_inputs, **kwargs):
            seen.append((records, accepted_inputs, kwargs))
            return real(feedback, records, accepted_inputs, **kwargs)

        with mock.patch.object(work_order, "discovery_facts", spy):
            self.assertEqual(main([
                "--input-dir", str(inputs),
                "--journal", str(directory / "journal.jsonl"),
            ]), 0)
        records, history, kwargs = seen[0]
        self.assertIn("cycle_receipt",
                      {record.get("record_type") for record in records})
        self.assertEqual([row["cycle_id"] for row in history],
                         ["cycle-funnel"])
        # The research_inbox records reach the slot, not only FEEDBACK's
        # byte-bounded item list.
        self.assertEqual(
            [row["record_id"] for row in kwargs["inbox_records"]],
            [panel["record_id"]])
        # The Mac's counts are in the read model (runtime/next_run_diet.py).
        order = load_read_model(inputs / "NEXT_RUN.json")
        self.assertEqual(order["idea_funnel"]["window_days"], 7)
        host = json.loads(
            (inputs / "NEXT_RUN.json").read_text(encoding="utf-8"))
        self.assertNotIn("idea_funnel", host)


def roll_candidate(cycle_id, rationale, *, created=None, confirmed=True,
                   symbol=None, focused=False):
    """A staged candidate; ``created`` adds an IBKR create row and, when
    ``confirmed``, a later get listing that id."""
    activity = []
    if created:
        activity.append({"operation": "create", "result": {"id": created},
                         "instruction_id": created})
        listed = [{"id": created, "symbol": symbol}] if confirmed else []
        activity.append({"operation": "get", "result": {
            "instructions": [*listed, {"id": "99", "symbol": "OLD"}]}})
    return {
        "cycle_id": cycle_id,
        "host_work": {"focus": "x"} if focused else None,
        "order_instruction_activity": activity,
        "decision": {"status": "recommended", "rationale": rationale,
                     "instruction": {"symbol": symbol} if symbol else None},
    }


class StagedTodayTests(unittest.TestCase):
    """Roll state survives a refused run; US-session candidates are the roll
    run, one queued roll and premium names (funnel evaluation 2026-10-27)."""

    # Tuesday 2026-10-27 11:30 New York (EDT).
    NOW = datetime(2026, 10, 27, 15, 30, tzinfo=timezone.utc)
    QUEUE = "QWK short puts: staged\nQQY short puts: queued\nQJK short puts: queued"
    # Put cash coverage "covered"; risk-only names are still never offered
    # (quota review 2026-10-28, finding 4).
    BOOK = with_coverage({"premium_hints": [
        {"type": "covered_call_capacity", "underlying": "QZXX"},
        {"type": "covered_call_capacity", "underlying": "QKVQ"}],
        "risk_flags": [{"type": "short_put_deep_itm", "underlying": "QJK"},
                       {"type": "concentration", "underlying": "QWK"}]})

    def write(self, files):
        root = pathlib.Path(tempfile.mkdtemp(prefix="work-order-"))
        inputs = root / "host_input"
        inputs.mkdir()
        for folder, data in files:
            directory = root / "host_staging" / folder
            directory.mkdir(parents=True, exist_ok=True)
            (directory / f"{data['cycle_id']}.semantic-x.json").write_text(
                json.dumps(data), encoding="utf-8")
        path = write_next_run(inputs, feedback={}, now=self.NOW,
                              book_feed=self.BOOK)
        self.path = path
        return json.loads(path.read_text(encoding="utf-8"))

    def test_refused_candidate_with_a_verified_create_does_the_roll_run(self):
        order = self.write([("rejected", roll_candidate(
            "cycle-20261027T140038Z-qwkroll3", self.QUEUE, created="102",
            symbol="QWK"))])
        self.assertEqual(duty(order, "roll_run")["status"], "done")
        self.assertEqual(duty(order, "roll_run")["done_by"],
                         "cycle-20261027T140038Z-qwkroll3")
        self.assertEqual(order["roll_queue"], [
            {"underlying": "QWK", "options": "puts", "disposition": "staged",
             "source_cycle_id": "cycle-20261027T140038Z-qwkroll3"},
            {"underlying": "QQY", "options": "puts", "disposition": "queued",
             "source_cycle_id": "cycle-20261027T140038Z-qwkroll3"},
            {"underlying": "QJK", "options": "puts", "disposition": "queued",
             "source_cycle_id": "cycle-20261027T140038Z-qwkroll3"}])
        self.assertEqual(
            [(row["kind"], row["id"]) for row in order["candidates"]],
            [("queued_roll", "roll-QQY"), ("premium", "premium-QZXX"),
             ("premium", "premium-QKVQ")])
        # R8 (#416): the queued-roll run sees roll_run done, so both say
        # where the queue's lines go.
        self.assertIn("decision.rationale", order["candidates"][0]["reason"])
        # The host's file points to FEEDBACK next_run_guide for the detail
        # (runtime/next_run_diet.py); the read model keeps it.
        self.assertTrue(duty(order, "roll_run")["label"].endswith(
            DETAIL_POINTERS["roll_run"]))
        whole = load_read_model(self.path)
        self.assertTrue(duty(whole, "roll_run")["label"].endswith(
            DUE_DETAIL["roll_run"]))

    def test_early_assignment_puts_go_to_the_roll_run_not_premium(self):
        book = with_coverage({
            "premium_hints": [
                {"type": "covered_call_capacity", "underlying": "QXVY"}],
            "risk_flags": [
                {"type": "early_assignment_risk", "underlying": "QZJ"},
                {"type": "early_assignment_risk", "underlying": "QXVY"},
                {"type": "short_put_deep_itm", "underlying": "QJK"}]})
        order = build_work_order(now=self.NOW, book_feed=book)
        self.assertEqual(order["risk_flags"], book["risk_flags"])
        roll, *premium = order["candidates"]
        self.assertEqual(roll["id"], "roll_run")
        self.assertTrue(roll["reason"].endswith(
            "The census includes, at any expiry, the short puts at "
            "early-assignment risk (early_assignment_risk): QZJ, QXVY."))
        # QZJ's only flag is roll work and QJK's a veto: neither is a
        # premium row. QXVY keeps its call capacity row, calls only.
        self.assertEqual([row["id"] for row in premium], ["premium-QXVY"])
        self.assertIn("veto check: risk_flags early_assignment_risk; calls "
                      "only, no new short put on a flagged risk;",
                      premium[0]["reason"])
        self.assertIs(premium[0]["calls_only"], True)
        stale = build_work_order(now=self.NOW, book_feed={
            **book, "book_feed": {"status": "ok",
                                  "statement_date": "2026-10-22",
                                  "reason": None}})
        self.assertTrue(stale["candidates"][0]["reason"].endswith(
            "QZJ, QXVY. Book as of 2026-10-22 (stale): reread IBKR first."))
        self.assertEqual(order["book_hints_definition"], None)
        # L49: hints of an older definition say so on the roll run and
        # each premium row, so no missing early_assignment_risk row reads
        # as none.
        outdated = build_work_order(now=self.NOW, book_feed={
            **book, "hints_definition": "outdated"})
        self.assertEqual(outdated["book_hints_definition"], "outdated")
        self.assertEqual(
            [row["reason"].endswith(HINTS_OUTDATED_NOTE)
             for row in outdated["candidates"]], [True, True])
        current = build_work_order(now=self.NOW, book_feed={
            **book, "hints_definition": "current"})
        self.assertEqual(current["book_hints_definition"], "current")
        self.assertEqual(current["candidates"], order["candidates"])
        plain = build_work_order(now=self.NOW, book_feed=self.BOOK)
        self.assertEqual(
            plain["candidates"][0]["reason"],
            "Due now: Expiring in-the-money short options roll (whole book).")

    def test_a_create_no_later_get_lists_does_not_do_the_roll_run(self):
        order = self.write([
            ("rejected", roll_candidate(
                "cycle-20261027T140038Z-qwkroll3",
                "Staged the QWK roll; the get did not list it.",
                created="102", confirmed=False, symbol="QWK")),
            ("accepted_sources", roll_candidate(
                "cycle-20261027T125744Z-preopen", "", created="98",
                symbol="QWJJ")),
        ])
        self.assertEqual(duty(order, "roll_run")["status"], "due_now")
        self.assertEqual(order["candidates"][0]["id"], "roll_run")

    def test_a_refused_run_with_roll_lines_keeps_the_queue_and_did_the_run(self):
        order = self.write([("rejected", roll_candidate(
            "cycle-20261027T140038Z-qwkroll3", self.QUEUE, created="102",
            confirmed=False, symbol="QWK"))])
        self.assertEqual(duty(order, "roll_run")["done_by"],
                         "cycle-20261027T140038Z-qwkroll3")
        self.assertEqual(order["roll_queue"][0]["source_cycle_id"],
                         "cycle-20261027T140038Z-qwkroll3")

    def test_one_queued_roll_a_session_then_only_unevaluated_premium(self):
        order = self.write([
            ("rejected", roll_candidate(
                "cycle-20261027T140038Z-qwkroll3", self.QUEUE, created="102",
                symbol="QWK")),
            ("rejected", roll_candidate(
                "cycle-20261027T145220Z-qqyroll4",
                "QQY short puts: staged\nQJK short puts: queued",
                created="103", symbol="QQY")),
            ("accepted_sources", roll_candidate(
                "cycle-20261027T150100Z-qzxx1", "priced and rejected",
                symbol="QZXX")),
        ])
        self.assertEqual(order["roll_queue"][0]["source_cycle_id"],
                         "cycle-20261027T145220Z-qqyroll4")
        # The roll run and the one queued roll are done: only premium
        # rows; the new-name slot is never due in the US session.
        self.assertEqual([row["id"] for row in order["candidates"]],
                         ["premium-QKVQ"])
        self.assertEqual({row["kind"] for row in order["candidates"]},
                         {"premium"})
        self.assertEqual(
            (duty(order, "new_name_slot")["status"],
             duty(order, "new_name_slot")["session"]),
            ("upcoming", "after_close"))

    def test_us_session_drops_continuation_opportunity_and_exploration(self):
        common = {
            "families_used": {"garp": 5},
            "known_families": ["garp", "deep_value_fcf"],
            "host_work_latest": {"latest": {"focus": "dossier"}},
            "book_feed": self.BOOK,
        }
        session = build_work_order(now=self.NOW, **common)
        self.assertEqual(
            [row["id"] for row in session["candidates"]],
            ["roll_run", "premium-QZXX", "premium-QKVQ"])
        # 17:30 New York: today's ranking, with the after-close new-name
        # slot among the due duties.
        after = build_work_order(
            now=datetime(2026, 10, 27, 21, 30, tzinfo=timezone.utc), **common)
        self.assertEqual(
            [(row["kind"], row["id"]) for row in after["candidates"]],
            [("duty", "daily_risk_digest"), ("duty", "new_name_slot"),
             ("exploration_family", "deep_value_fcf")])

    def test_many_premium_names_keep_next_run_under_the_budget(self):
        book = {
            "premium_hints": [
                {"type": kind, "underlying": f"Q{kind[0].upper()}{n}"[:5]}
                for kind in ("assigned_stock_plan_due", "covered_call_capacity")
                for n in "ABCDE"],
            "risk_flags": [
                {"type": kind, "underlying": f"R{index}{n}"}
                for index, kind in enumerate(RISK_FLAG_TYPES)
                for n in "ABCDE"]}
        order = build_work_order(
            now=self.NOW, book_feed=book,
            open_cards=[{"card_id": "c" * 300, "subject": "s" * 300}] * 20)
        self.assertLessEqual(
            host_bytes(order),
            MAX_BYTES)
        self.assertTrue(order["candidates"])
        self.assertEqual({row["kind"] for row in order["candidates"]},
                         {"duty", "premium"})


class DeskRound2Tests(unittest.TestCase):
    """Desk validation round 2 (2026-10-27): L9, L14, L15, L16."""

    # Tuesday 2026-10-27 15:30 New York (EDT).
    NOW = datetime(2026, 10, 27, 19, 30, tzinfo=timezone.utc)
    QKVQ = "opportunity-qkvq-covered-premium"

    def premium_run(self, opportunity_updates):
        return staged(
            "cycle-20261027T190124Z-qkvqpremium1",
            instruction={"symbol": "QKVQ", "action": "SELL_TO_OPEN"},
            created="105",
            agenda=[{"candidate_id": "agenda-qkvq", "instrument": "QKVQ",
                     "opportunity_id": self.QKVQ, "selected": True},
                    {"candidate_id": "agenda-gnrc", "instrument": "GNRC",
                     "selected": False}],
            opportunity_updates=opportunity_updates)

    def session_ids(self, *runs, book=None):
        order = build_work_order(
            now=self.NOW, staged_today=list(runs),
            book_feed=book or with_coverage({
                "premium_hints": [
                    {"type": "covered_call_capacity", "underlying": "GNRC"},
                    {"type": "covered_call_capacity", "underlying": "QWJJ"},
                    {"type": "covered_call_capacity", "underlying": "TLN"}],
                "risk_flags": [
                    {"type": "short_put_deep_itm", "underlying": "TLN"}]}))
        return [row["id"] for row in order["candidates"]
                if row["kind"] == "premium"]

    def test_copied_template_rows_do_not_mark_names_evaluated(self):
        # L9: qkvqpremium1 copied the template's GNRC and TLN revisit rows;
        # both dropped out of the premium rows without being priced.
        copied = [
            {"opportunity_id": "opportunity-gnrc", "from_state": "watch",
             "to_state": "watch", "identity": {"instrument": "gnrc"},
             "revisit": {"result": "no_new_information"}},
            {"opportunity_id": "opportunity-tln", "from_state": "watch",
             "to_state": "watch", "identity": {"instrument": "tln"}},
            # A template placeholder left in to_state is no state change.
            {"opportunity_id": "opportunity-tln", "from_state": "watch",
             "to_state": "<fill: 'watch' for revisit, else [...]>",
             "identity": {"instrument": "tln"}},
            {"opportunity_id": self.QKVQ, "from_state": "researching",
             "to_state": "researching", "identity": {"instrument": "qkvq"},
             "revisit": {"result": "no_new_information"}},
        ]
        run = self.premium_run(copied)
        self.assertEqual(run["subjects"], ["QKVQ"])
        self.assertEqual(self.session_ids(run),
                         ["premium-GNRC", "premium-QWJJ", "premium-TLN"])

    def test_rows_that_worked_the_name_still_mark_it_evaluated(self):
        worked = [
            {"opportunity_id": "opportunity-gnrc", "from_state": "watch",
             "to_state": "researching", "identity": {"instrument": "gnrc"}},
            {"opportunity_id": "opportunity-tln", "from_state": "watch",
             "to_state": "watch", "identity": {"instrument": "tln"},
             "revisit": {"result": "partially_resolved"}},
            {"opportunity_id": "opportunity-qwjj-new", "from_state": None,
             "to_state": "new", "identity": {"instrument": "QWJJ"}},
        ]
        run = self.premium_run(worked)
        self.assertEqual(run["subjects"], ["QKVQ", "GNRC", "TLN", "QWJJ"])
        self.assertEqual(self.session_ids(run), [])

    def test_an_ibkr_quote_read_marks_a_waited_name_evaluated(self):
        # Quota review 2026-10-28, finding 18: only decision.instruction
        # named the priced underlying of a wait. Its quote read does now.
        data = {
            "cycle_id": "cycle-20261027T190124Z-gnrcwait1",
            "decision": {"status": "wait", "rationale": "Nothing passes."},
            "research": [{
                "question": "GNRC longest calls: does any strike pass?",
                "finding": "Bid 4.10, ask 4.60 at the longest expiry.",
                "tool_calls": [{
                    "tool": "Interactive Brokers (IBKR)",
                    "action": "get_option_data",
                    "arguments": {"contract_id": 1}}]}],
        }
        run = staged_candidate_summary(data, "accepted")
        self.assertEqual(run["subjects"], [])
        self.assertIn("GNRC", run["priced"])
        self.assertEqual(self.session_ids(run),
                         ["premium-QWJJ", "premium-TLN"])
        # A read that is not an IBKR quote or chain read prices nothing.
        data["research"][0]["tool_calls"][0]["tool"] = "Web search"
        self.assertEqual(
            self.session_ids(staged_candidate_summary(data, "accepted")),
            ["premium-GNRC", "premium-QWJJ", "premium-TLN"])

    def test_over_cap_names_are_never_offered_for_a_new_short_put(self):
        # L14: risk_flags short_put_over_cap used to become a premium row
        # whose only premium was another short put.
        book = {
            "premium_hints": [
                {"type": "covered_call_capacity", "underlying": "QVZZ"}],
            "risk_flags": [
                {"type": "short_put_over_cap", "underlying": "TLN"},
                {"type": "short_put_over_cap", "underlying": "QVZZ"},
                {"type": "concentration", "underlying": "QJQV"}]}
        order = build_work_order(now=self.NOW, book_feed=with_coverage(book))
        self.assertEqual(order["risk_flags"], book["risk_flags"])
        rows = {row["id"]: row for row in order["candidates"]
                if row["kind"] == "premium"}
        self.assertEqual(sorted(rows), ["premium-QVZZ"])
        self.assertTrue(rows["premium-QVZZ"]["calls_only"])
        self.assertIn("veto check: risk_flags short_put_over_cap; calls "
                      "only, no new short put (rule-short-put-notional-cap)",
                      rows["premium-QVZZ"]["reason"])

    def test_without_put_cash_coverage_only_call_capable_rows(self):
        # The owner, 2026-10-28: while put_cash_coverage is not "covered" a
        # US-session premium row must be able to stage a covered call; a
        # name with risk_flags only could take nothing but a new short put.
        book = {
            "premium_hints": [
                {"type": "covered_call_capacity", "underlying": "QKVQ"},
                {"type": "assigned_stock_plan_due", "underlying": "QVV"}],
            "risk_flags": [
                {"type": "short_put_deep_itm", "underlying": "QZJ"},
                {"type": "concentration", "underlying": "QJQV"},
                {"type": "short_put_deep_itm", "underlying": "QVV"}]}
        for name, feed in (("unknown", book),
                           ("short", with_coverage(book, "short"))):
            with self.subTest(name):
                order = build_work_order(now=self.NOW, book_feed=feed)
                self.assertEqual(order["book_feed"]["put_cash_coverage"], name)
                rows = [row for row in order["candidates"]
                        if row["kind"] == "premium"]
                self.assertEqual([row["id"] for row in rows],
                                 ["premium-QKVQ", "premium-QVV"])
                for row in rows:
                    self.assertIs(row["calls_only"], True)
                    self.assertIn(f"put cash coverage {name};", row["reason"])
                self.assertIn(f"calls only, put cash coverage {name};",
                              rows[0]["reason"])
        # Covered: still no row for a risk-only name, whose only premium
        # would be a new short put on a name already hurting (quota review
        # 2026-10-28, finding 4: QJK, QQY, QQQQ would have appeared). QVV's
        # flag is a veto check on its call row.
        order = build_work_order(now=self.NOW, book_feed=with_coverage(book))
        rows = {row["id"]: row for row in order["candidates"]
                if row["kind"] == "premium"}
        self.assertEqual(list(rows), ["premium-QKVQ", "premium-QVV"])
        self.assertNotIn("calls_only", rows["premium-QKVQ"])
        self.assertIn("(shares free for calls: possible, never advisable)",
                      rows["premium-QKVQ"]["reason"])
        self.assertIs(rows["premium-QVV"]["calls_only"], True)
        self.assertIn("veto check: risk_flags short_put_deep_itm;",
                      rows["premium-QVV"]["reason"])

    def test_a_recorded_decision_clears_the_assigned_stock_hint(self):
        # Quota review 2026-10-28, finding 15: assigned_stock_plan_due stayed
        # a premium row until a call was sold, even after a reasoned hold.
        book = with_coverage({"premium_hints": [
            {"type": "assigned_stock_plan_due", "underlying": "QVV"},
            {"type": "assigned_stock_plan_due", "underlying": "QZJ"}]})
        hold = roll_candidate("cycle-20261026T150000Z-qvvhold", "Hold QVV.")
        hold["decision"] = {"status": "wait", "rationale": "Hold QVV: below "
                            "the assignment price a call locks the loss.",
                            "instruction": {"symbol": "QVV"}}
        old = roll_candidate("cycle-20261019T150000Z-qzjold", "Hold QZJ.")
        old["decision"]["instruction"] = {"symbol": "QZJ"}
        root = pathlib.Path(tempfile.mkdtemp(prefix="assigned-plan-"))
        (root / "host_input").mkdir()
        order = json.loads(write_next_run(
            root / "host_input", feedback={}, now=self.NOW, book_feed=book,
            history_inputs=[hold, old]).read_text(encoding="utf-8"))
        hints = {row["underlying"]: row for row in order["premium_hints"]}
        self.assertEqual(hints["QVV"]["plan_recorded_by"],
                         "cycle-20261026T150000Z-qvvhold")
        # A decision older than the hint's life does not count.
        self.assertNotIn("plan_recorded_by", hints["QZJ"])
        self.assertEqual([row["id"] for row in order["candidates"]
                          if row["kind"] == "premium"], ["premium-QZJ"])

    RULES = {
        "approved": [{"rule_id": "rule-assignment-plan-deadline"},
                     {"rule_id": "rule-quarterly-underwater-review"}],
        "rule_lines": {
            "rule-assignment-plan-deadline": [
                {"cycle_id": "cycle-20261026T010000Z-plan", "underlying": "QVV"},
                {"cycle_id": "cycle-20261016T010000Z-old", "underlying": "XYZ"},
            ],
            "rule-quarterly-underwater-review": [
                {"cycle_id": "cycle-20260930T230000Z-q3", "underlying": "NONE"},
            ],
        },
    }
    PLAN_HINTS = {"premium_hints": [
        {"type": "assigned_stock_plan_due", "underlying": "QVV"},
        {"type": "assigned_stock_plan_due", "underlying": "XYZ"},
        {"type": "covered_call_capacity", "underlying": "QVV"}]}

    def test_assignment_plan_rule_lists_flagged_names_until_a_plan_line(self):
        # L15: assigned_stock_plan_due reached the host only as a premium
        # row; nothing connected it to the approved rule.
        night = datetime(2026, 10, 28, 1, 0, tzinfo=timezone.utc)
        order = build_work_order(now=night, book_feed=self.PLAN_HINTS,
                                 rules=self.RULES)
        self.assertEqual(order["rules_due"], [
            {"rule_id": "rule-assignment-plan-deadline", "underlying": "QVV",
             "status": "done", "done_by": "cycle-20261026T010000Z-plan"},
            {"rule_id": "rule-assignment-plan-deadline", "underlying": "XYZ",
             "status": "due"}])
        unapproved = build_work_order(
            now=night, book_feed=self.PLAN_HINTS,
            rules={"approved": [], "rule_lines": self.RULES["rule_lines"]})
        self.assertEqual(unapproved["rules_due"], [])
        self.assertNotIn("quarterly_underwater_review",
                         [d["id"] for d in unapproved["duties"]])

    def test_quarterly_underwater_review_is_a_duty_until_this_quarters_line(self):
        night = datetime(2026, 10, 28, 1, 0, tzinfo=timezone.utc)
        order = build_work_order(now=night, rules=self.RULES)
        quarterly = duty(order, "quarterly_underwater_review")
        self.assertEqual(quarterly["status"], "due_now")
        self.assertEqual(quarterly["due_at"], "2026-10-01T00:00:00-04:00")
        self.assertIn({"kind": "duty", "id": "quarterly_underwater_review",
                       "reason": f"Due now: {quarterly['label']}."},
                      order["candidates"])
        rules = json.loads(json.dumps(self.RULES))
        rules["rule_lines"]["rule-quarterly-underwater-review"].insert(0, {
            "cycle_id": "cycle-20261027T230000Z-q4", "underlying": "QZJ"})
        done = duty(build_work_order(now=night, rules=rules),
                    "quarterly_underwater_review")
        self.assertEqual((done["status"], done["done_by"]),
                         ("done", "cycle-20261027T230000Z-q4"))
        # 2027-01-01 is a NYSE holiday and Jan 2-3 a weekend.
        new_year = duty(build_work_order(
            now=datetime(2027, 1, 1, 15, 0, tzinfo=timezone.utc),
            rules=rules), "quarterly_underwater_review")
        self.assertEqual((new_year["status"], new_year["due_at"]),
                         ("upcoming", "2027-01-04T00:00:00-05:00"))

    def test_write_next_run_reads_the_feedback_rules_section(self):
        inputs = pathlib.Path(tempfile.mkdtemp(prefix="work-order-")) / "in"
        inputs.mkdir()
        night = datetime(2026, 10, 28, 1, 0, tzinfo=timezone.utc)
        order = json.loads(write_next_run(
            inputs, feedback={"rules": self.RULES}, now=night,
            book_feed=self.PLAN_HINTS).read_text(encoding="utf-8"))
        self.assertEqual([row["status"] for row in order["rules_due"]],
                         ["done", "due"])
        self.assertEqual(duty(order, "quarterly_underwater_review")["status"],
                         "due_now")

    PREP = ("Session prep: QKVQ covered call, earnings Oct 29, check the "
            "longest two expiries; QWJJ call capacity, strikes near the "
            "high; TLN puts only within the risk digest's cushion. ")

    def test_full_review_session_prep_reaches_later_us_session_runs(self):
        # L16: the prep in a full review's rationale reached US-session runs
        # only as FEEDBACK's 160-character cut.
        rationale = ("Pre-open full review. " + "x" * 300 + "\n\n"
                     + self.PREP * 6 + "\n\nUnrelated closing remarks.")
        prep_run = staged("cycle-20261027T125700Z-prep", rationale=rationale)
        later = staged("cycle-20261027T143000Z-qzxx1", rationale="QZXX priced.")
        order = build_work_order(
            now=self.NOW, staged_today=[prep_run, later],
            last_decision={"cycle_id": later["cycle_id"], "status": "wait",
                           "rationale": rationale[:160]})
        text = order["session_prep"]["text"]
        self.assertEqual(order["session_prep"]["source_cycle_id"],
                         "cycle-20261027T125700Z-prep")
        self.assertTrue(text.startswith("Session prep: QKVQ covered call"))
        self.assertEqual(len(text), 600)
        self.assertNotIn("Unrelated", text)
        self.assertNotIn("Session prep", order["continuation"][
            "last_decision_rationale"])
        # A focused prep's next_step, and nothing on another day.
        focused = staged("cycle-20261027T125700Z-prep", focused=True,
                         next_step=self.PREP)
        self.assertEqual(build_work_order(
            now=self.NOW, staged_today=[focused])["session_prep"]["text"],
            self.PREP.strip())
        self.assertIsNone(build_work_order(
            now=datetime(2026, 10, 28, 19, 30, tzinfo=timezone.utc),
            staged_today=[focused])["session_prep"])

    def test_session_prep_survives_a_full_next_run_under_the_budget(self):
        book = {
            "premium_hints": [
                {"type": kind, "underlying": f"Q{kind[0].upper()}{n}"[:5]}
                for kind in ("assigned_stock_plan_due", "covered_call_capacity")
                for n in "ABCDE"],
            "risk_flags": [
                {"type": kind, "underlying": f"R{index}{n}"}
                for index, kind in enumerate(RISK_FLAG_TYPES)
                for n in "ABCDE"]}
        rules = {"approved": [{"rule_id": "rule-assignment-plan-deadline"},
                              {"rule_id": "rule-quarterly-underwater-review"}]}
        prep = staged("cycle-20261027T125700Z-prep",
                      rationale=self.PREP * 10)
        queue = "\n".join(f"Q{chr(65 + n)} short calls: queued"
                          for n in range(25))
        census = staged("cycle-20261027T141500Z-census", rationale=queue)
        order = build_work_order(
            now=self.NOW, book_feed=book, rules=rules,
            staged_today=[prep, census],
            open_cards=[{"card_id": "c" * 300, "subject": "s" * 300}] * 20,
            tree_nodes=[{"path": f"market/{'n' * 80}{index}",
                         "status": "parked", "latest": "t" * 200}
                        for index in range(30)])
        # Over the cap the host's file sheds no section the host acts on:
        # every card, the whole prep and every rule row stay, and it says
        # so (runtime/next_run_diet.host_file).
        host = host_file(order)
        self.assertEqual(len(host["session_prep"]["text"]), 600)
        self.assertEqual(len(host["rules_due"]), 5)
        self.assertEqual(len(host["open_cards"]), 20)
        cut = omission_sections(host["omissions"])
        self.assertEqual(cut["dropped"], [])
        self.assertTrue(cut["over_cap"])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()


class WorkOrderQualityTests(unittest.TestCase):
    NOW = datetime(2026, 11, 3, 12, 0, tzinfo=timezone.utc)

    def test_oversized_open_cards_are_kept_whole_and_said(self):
        """2026-10-29: the old cap halved open_cards (and due_forecasts) to
        fit. A card that needs action is never cut: the file says it is
        over the cap instead (ops/decision_quality DQ10 and the brain
        report repeat it)."""
        order = build_work_order(now=self.NOW, open_cards=[
            {"card_id": "card:" + str(index), "subject": "\u6f22" * 10_000,
             "status": "wait", "next_trigger": "x" * 10_000}
            for index in range(20)
        ])
        self.assertEqual(len(order["open_cards"]), 20)
        host = host_file(order)
        self.assertEqual(host["open_cards"], order["open_cards"])
        cut = omission_sections(host["omissions"])
        self.assertEqual(cut["dropped"], [])
        self.assertIn("largest: open_cards", cut["over_cap"])

    def test_open_instructions_reach_next_run_without_terms(self):
        """Desk validation round 3, L20: transmitted QWK 102 was not on
        NEXT_RUN at all (open_cards keeps only needs-action cards)."""
        row = {"instruction_id": "102", "symbol": "QWK",
               "state": "transmitted", "card_id": "card:saved:102",
               "first_seen_at": "2026-10-27T17:19:57Z",
               "last_evidence_cycle_id": "cycle-x", "quantity": 1,
               "limit_price": -0.5}
        directory = pathlib.Path(tempfile.mkdtemp(prefix="work-order-"))
        inputs = directory / "host_input"
        inputs.mkdir()
        path = write_next_run(inputs, now=self.NOW, feedback={
            "decision_cards": {"cards": [], "open_instructions": [
                row, {**row, "instruction_id": "100",
                      "state": "absent_from_listing", "replaced_by": "102"}]}})
        order = load_read_model(path)
        self.assertEqual(order["open_cards"], [])
        self.assertEqual(order["open_instructions"], [
            {key: value for key, value in row.items()
             if key not in ("quantity", "limit_price")},
            {"instruction_id": "100", "symbol": "QWK",
             "state": "absent_from_listing", "card_id": "card:saved:102",
             "first_seen_at": "2026-10-27T17:19:57Z",
             "last_evidence_cycle_id": "cycle-x", "replaced_by": "102"}])
        # The host's file leaves out the Mac's last_evidence_cycle_id.
        host = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(host["open_instructions"], [
            {key: value for key, value in row.items()
             if key != "last_evidence_cycle_id"}
            for row in order["open_instructions"]])

    def test_volunteered_words_and_comparison_reach_next_run_within_the_budget(self):
        """Volunteered words and the non-action notice reach the host.
        Every open instruction remains available with the longest words."""
        words = "w" * MAX_ANSWER_WORDS_CHARS
        answer = {"answer": "rejected", "words": words,
                  "at": "2026-10-28T09:35:00+00:00"}

        def row(index):
            return {"instruction_id": str(100 + index), "symbol": "QKVQ",
                    "state": "absent_from_listing",
                    "card_id": f"card:opportunity:opportunity-{index}",
                    "first_seen_at": "2026-10-27T19:06:54.879Z",
                    "last_evidence_cycle_id": "cycle-x",
                    "lifecycle_state": "unknown",
                    "recommendation_id": "cycle-y",
                    "record": "Volunteered words are not an IBKR outcome.",
                    "volunteered_words": answer,
                    "view_comparison": "Your stated view: none recorded | "
                                       "This recommendation: not assessed"}

        def size(order):
            return host_bytes(order)

        # One answered row among a full list of unanswered ones (an answer
        # is recorded by the next full review): every row stays.
        unanswered = (
            "No row unless this run's orders or trades show its contract "
            "(from unknown); else reconcile from broker reads.")
        rows = [row(0), *({**{key: value for key, value in row(index).items()
                              if key != "volunteered_words"},
                           "record": unanswered}
                          for index in range(1, MAX_OPEN_INSTRUCTIONS))]
        order = build_work_order(now=self.NOW, open_instructions=rows)
        self.assertEqual(order["open_instructions"], rows)
        self.assertLessEqual(size(order), MAX_BYTES)
        # Every row answered at once: every row stays in the host's file,
        # over the cap if need be, and it says so.
        rows = [row(index) for index in range(MAX_OPEN_INSTRUCTIONS)]
        order = build_work_order(now=self.NOW, open_instructions=rows)
        self.assertEqual(order["open_instructions"], rows)
        host = host_file(order)
        self.assertEqual(len(host["open_instructions"]), len(rows))
        cut = omission_sections(host["omissions"])
        self.assertEqual(cut["dropped"], [])
        self.assertEqual(bool(cut["over_cap"]),
                         len(json.dumps(host)) > MAX_BYTES)

    def test_oversized_scalar_context_is_kept_and_said(self):
        order = build_work_order(
            now=self.NOW, feedback_generated_at="x" * 50_000,
            last_decision={"status": "wait", "rationale": "\u6f22" * 50_000})
        host = host_file(order)
        self.assertEqual(host["continuation"], order["continuation"])
        self.assertEqual(len(host["feedback_generated_at"]), 50_000)
        self.assertTrue(omission_sections(host["omissions"])["over_cap"])

    def test_expired_observation_window_is_not_due_work(self):
        order = build_work_order(now=self.NOW, forecast_items=[{
            "forecast_id": "old", "measurement_status": "overdue",
            "target_at": "2026-09-18T13:45:00Z",
            "observation_deadline": "2026-09-18T14:15:00Z",
        }])
        self.assertEqual(order["due_forecasts"], [])

    def test_month_name_trigger_date_fires_after_us_close(self):
        tree = [{"path": "market/x", "status": "parked",
                 "latest": "trigger=FixtureQxyz reports on November 2, 2026."}]
        order = build_work_order(now=self.NOW, tree_nodes=tree)
        self.assertEqual(len(order["fired_triggers"]), 1)
        early = build_work_order(
            now=datetime(2026, 11, 2, 15, 0, tzinfo=timezone.utc),
            tree_nodes=tree,
        )
        self.assertEqual(early["fired_triggers"], [])
        self.assertEqual(early["parked_count"], 1)

    def test_stale_focused_work_is_not_offered_as_next_step(self):
        order = build_work_order(
            now=self.NOW,
            host_work_latest={"latest": {
                "cycle_id": "cycle-20261025T025353Z-qzj",
                "focus": "old", "next_step": "Move to a fresh full review",
            }},
            last_decision={"cycle_id": "cycle-20261026T080015Z-qqy",
                           "status": "wait", "rationale": "r"},
        )
        self.assertIsNone(order["continuation"]["next_step"])
        self.assertEqual(
            order["continuation"]["stale_focused_work_cycle"],
            "cycle-20261025T025353Z-qzj",
        )


class QuotePolicyTests(unittest.TestCase):
    """NEXT_RUN quote_policy is resolved from each run's own option reads, and
    delayed_quote_blocks_today counts today's US-session full runs that
    staged nothing while citing delayed option quotes."""

    # Tuesday 2026-10-27 15:30 New York (EDT).
    NOW = datetime(2026, 10, 27, 19, 30, tzinfo=timezone.utc)
    DELAYED = "QWJJ: all sampled option quotes were DELAYED; nothing staged."

    def write(self, preferences=None, staged=()):
        root = pathlib.Path(tempfile.mkdtemp(prefix="quote-policy-"))
        inputs = root / "host_input"
        inputs.mkdir()
        if preferences is not None:
            (root / "operator").mkdir()
            (root / "operator" / "execution_preferences.json").write_text(
                json.dumps(preferences), encoding="utf-8")
        for folder, data in staged:
            directory = root / "host_staging" / folder
            directory.mkdir(parents=True, exist_ok=True)
            (directory / f"{data['cycle_id']}.semantic-x.json").write_text(
                json.dumps(data), encoding="utf-8")
        path = write_next_run(inputs, feedback={}, now=self.NOW)
        self.path = path
        return json.loads(path.read_text(encoding="utf-8"))

    def test_automatic_with_no_setting_or_a_legacy_false_setting(self):
        for preferences in (None, {
                "schema_version": 1,
                "allow_delayed_option_quotes_for_staging": False}):
            with self.subTest(preferences=preferences):
                order = self.write(preferences)
                self.assertEqual(order["quote_policy"], "auto_from_reads")
                self.assertFalse(any(
                    "quote_policy" in item
                    for item in order.get("omissions", [])))

    def test_legacy_true_cannot_pin_next_run_to_delayed(self):
        order = self.write({"schema_version": 1,
                            "allow_delayed_option_quotes_for_staging": True})
        self.assertEqual(order["quote_policy"], "auto_from_reads")

    def test_obsolete_invalid_file_cannot_override_run_reads(self):
        order = self.write({"schema_version": 1,
                            "allow_delayed_option_quotes_for_staging": "yes"})
        self.assertEqual(order["quote_policy"], "auto_from_reads")
        self.assertFalse(any("quote_policy" in row for row in order["omissions"]))

    def test_delayed_quote_blocks_count_only_unstaged_us_session_full_runs(self):
        order = self.write(staged=[
            ("accepted_sources", roll_candidate(
                "cycle-20261027T170047Z-qzjqwjj1", self.DELAYED)),
            ("rejected", roll_candidate(
                "cycle-20261027T180000Z-qkvq1",
                "QKVQ delayed option quotes, no limit staged.")),
            # Staged an instruction anyway (a verified create): not blocked.
            ("accepted_sources", roll_candidate(
                "cycle-20261027T181500Z-qzxx1", self.DELAYED,
                created="106", symbol="QZXX")),
            # Before the 09:30 New York open.
            ("accepted_sources", roll_candidate(
                "cycle-20261027T125744Z-preopen", self.DELAYED)),
            # Focused run.
            ("accepted_sources", roll_candidate(
                "cycle-20261027T183000Z-dossier", self.DELAYED,
                focused=True)),
            ("accepted_sources", roll_candidate(
                "cycle-20261027T184500Z-qvyw1",
                "QVYW option quotes were REALTIME, not delayed; premium "
                "too cheap.")),
        ])
        # The operator's count: the read model only (next_run_diet
        # HOST_OMITTED).
        self.assertNotIn("delayed_quote_blocks_today", order)
        whole = load_read_model(self.path)
        self.assertEqual(whole["delayed_quote_blocks_today"], {
            "count": 2,
            "cycle_ids": ["cycle-20261027T170047Z-qzjqwjj1",
                          "cycle-20261027T180000Z-qkvq1"]})


def new_name_run(cycle_id, symbol=None, *, ibkr=True, positions=(),
                 rationale=None, created=None):
    """An accepted input that creates an idea on ``symbol`` and, with
    ``ibkr``, reads its option chain from IBKR in the same research row."""
    tool = ({"kind": "connector_lookup", "tool": "Interactive Brokers (IBKR)",
             "call": {"action": "get_option_data", "arguments": {
                 "expiration_id": f"1@SMART/OPT/SMART/20290119/{symbol}/0"}},
             "result": {"contracts": []}}
            if ibkr else
            {"kind": "external_search", "tool": "Web search",
             "call": {"action": "search", "arguments": {"query": symbol}}})
    data = roll_candidate(cycle_id, rationale, created=created,
                          symbol=symbol if created else None)
    data["snapshot"] = {"positions": [
        {"symbol": name, "asset_class": "STK", "side": "long"}
        for name in positions]}
    if symbol:
        data["opportunity_updates"] = [{
            "opportunity_id": f"opportunity-{symbol.lower()}",
            "from_state": None, "to_state": "new",
            "identity": {"instrument": symbol}}]
        data["research"] = [{
            "question": f"Would the operator be glad to own {symbol} at a "
                        "LEAPs put strike?",
            "finding": "Priced the two longest expiries.",
            "tool_calls": [tool]}]
    return data


def thesis_record(cycle_id, symbol, *, kind="host", version=1):
    """The journal thesis_version the Mac records from an accepted run's
    thesis_update (runtime/theses.py), reduced to what NEXT_RUN reads."""
    return {
        "record_id": f"thesis-version:{symbol}:v{version}",
        "record_type": "thesis_version",
        "payload": {
            "symbol": symbol, "version": version,
            "version_id": f"thesis:{symbol}:v{version}",
            "written_at": "2026-10-28T08:30:00Z", "cycle_id": cycle_id,
            "horizon": "2029-01-19",
            "scenarios": {"bear": {"p": 0.25, "price": 40.0},
                          "base": {"p": 0.5, "price": 70.0},
                          "bull": {"p": 0.25, "price": 110.0}},
            "provenance": {"kind": kind, "cycle_id": cycle_id,
                           "draft_ids": []},
        },
    }


def finalist_panel(record_id, symbol, *, observed, expires,
                   lead="mac-leaps-scan-20261024T083000Z-1",
                   rule="analyst_schedule_scan_finalist"):
    """A published, adjudicated analyst panel on a LEAPs-scan finalist
    (ops/analyst_schedule.py), reduced to what the slot reads."""
    return {
        "schema_version": 1, "record_id": record_id,
        "worker_id": "azure-a-analysts", "origin": "worker_attested",
        "status": "completed", "observed_at": observed, "expires_at": expires,
        "deployment": {"deployment": "gpt-6-astra-analysts"},
        "selection": {"rule": rule, "scan_lead_record_id": lead},
        "target": {"question_id": f"analyst-panel:scan-finalist:{lead}:"
                                  f"{symbol}", "instrument": symbol},
        "request": {"role": "analyst_panel"},
        "result": {
            "acceptance": {"adjudicated": True},
            "challenger": {"adjudication": {"leaning": "bull"}},
            "rebuttal": {"status": "completed",
                         "ruling": {"adjudication": {"leaning": "bear"}}},
        },
    }


def discovery_inbox(*records):
    """FEEDBACK research_inbox with completed discovery records, each
    ``(record_id, observed_at, [instrument_or_theme, ...])``."""
    return {"items": [
        {"record_id": record_id, "worker_id": "azure-a-discovery",
         "status": "completed", "observed_at": observed_at,
         "result": {"role": "discovery", "role_output": {"leads": [
             {"instrument_or_theme": text} for text in leads]}}}
        for record_id, observed_at, leads in records]}


class NewNameSlotTests(unittest.TestCase):
    """Brain review item 2, reframed by the 2026-10-28 redesign (plan item
    38): protected research on a new name each European morning and after
    each US close (never in the US session), done only by an accepted run
    whose thesis on a name not held was recorded, never by pricing one."""

    # Wednesday 2026-10-28 11:30 Europe/Prague (CET), 06:30 New York (EDT).
    EU_NOW = datetime(2026, 10, 28, 10, 30, tzinfo=timezone.utc)
    HELD = new_name_run("cycle-20261027T205537Z-digest",
                        positions=("QZXX", "QKVQ"))

    def order(self, runs, now=None, **kwargs):
        root = pathlib.Path(tempfile.mkdtemp(prefix="new-name-slot-"))
        inputs = root / "host_input"
        inputs.mkdir()
        path = write_next_run(inputs, now=now or self.EU_NOW,
                              history_inputs=[self.HELD, *runs], **kwargs)
        # The whole order, idea_funnel included (the read model).
        return load_read_model(path)

    def test_european_morning_slot_is_due_and_offered_first_off_hours(self):
        order = self.order([], feedback={})
        slot = duty(order, "new_name_slot")
        self.assertEqual(slot["label"],
                         NEW_NAME_SLOT_LABEL + DUE_DETAIL["new_name_slot"])
        self.assertEqual(
            (slot["status"], slot["session"], slot["due_at"]),
            ("due_now", "eu_morning", "2026-10-28T09:00:00+01:00"))
        self.assertEqual(order["candidates"][0]["id"], "new_name_slot")

    def test_done_only_by_a_thesis_recorded_on_a_non_held_name(self):
        # 09:30 Prague: in the European window; 08:30 Prague: before it.
        run = "cycle-20261028T083000Z-cme1"
        cases = {
            "thesis written on a new name": (
                [], [thesis_record(run, "CME")], True),
            "draft adopted on a new name": (
                [], [thesis_record(run, "CME", kind="panel")], True),
            "new name priced from IBKR, no thesis": (
                [new_name_run(run, "CME")], [], False),
            "thesis on a held name": (
                [], [thesis_record("cycle-20261028T083000Z-qzxx1", "QZXX")],
                False),
            "before the window": (
                [], [thesis_record("cycle-20261028T073000Z-cme1", "CME")],
                False),
        }
        for name, (runs, records, done) in cases.items():
            with self.subTest(name):
                slot = duty(self.order(runs, feedback={}, records=records),
                            "new_name_slot")
                self.assertEqual(slot["status"], "done" if done else "due_now")
                if done:
                    self.assertEqual(slot["done_by"], run)
                    self.assertNotIn("suggestions", slot)
                else:
                    self.assertIn("write or adopt a thesis", slot["label"])

    def test_never_in_the_us_session_and_due_after_the_close(self):
        # The owner, 2026-10-28: in the US session instructions come first,
        # no exceptions, so the second window opens at the close.
        book = {"premium_hints": [
            {"type": "covered_call_capacity", "underlying": "QZXX"}]}
        roll = roll_candidate("cycle-20261028T141000Z-roll",
                              "QQY short puts: no-valid-roll")
        for hour in (14, 15, 17, 19):  # 10:00 to 15:59 New York (EDT)
            with self.subTest(hour=hour):
                order = build_work_order(
                    now=datetime(2026, 10, 28, hour, 30, tzinfo=timezone.utc),
                    book_feed=book, staged_today=[
                        staged_candidate_summary(roll, "accepted")])
                slot = duty(order, "new_name_slot")
                self.assertEqual(
                    (slot["status"], slot["session"], slot["due_at"]),
                    ("upcoming", "after_close", "2026-10-28T16:00:00-04:00"))
                self.assertNotIn("after", slot)
                self.assertEqual([row["id"] for row in order["candidates"]],
                                 ["premium-QZXX"])
        # 16:30 New York: due beside the daily risk digest, until 18:00.
        order = build_work_order(
            now=datetime(2026, 10, 28, 20, 30, tzinfo=timezone.utc))
        slot = duty(order, "new_name_slot")
        self.assertEqual((slot["status"], slot["session"]),
                         ("due_now", "after_close"))
        self.assertEqual([row["id"] for row in order["candidates"]][:2],
                         ["daily_risk_digest", "new_name_slot"])
        order = build_work_order(
            now=datetime(2026, 10, 28, 22, 30, tzinfo=timezone.utc))
        self.assertEqual(
            (duty(order, "new_name_slot")["status"],
             duty(order, "new_name_slot")["session"]),
            ("upcoming", "eu_morning"))

    def test_only_the_window_s_own_non_roll_runs_count_toward_a_miss(self):
        # Review of 2026-10-28: skipped_after named the roll run and the
        # queued roll the slot had to wait for. Only accepted runs started
        # in the slot's own window count, and never a roll or queued-roll
        # run (roll lines or a roll create).
        now = datetime(2026, 10, 28, 21, 50, tzinfo=timezone.utc)  # 17:50 NY
        session = [  # 11:57 and 14:57 New York, in the US session
            new_name_run("cycle-20261028T155700Z-qzxx1", "QZXX"),
            new_name_run("cycle-20261028T185700Z-qkvq1", "QKVQ")]
        rolls = [  # in the window, but roll runs
            roll_candidate("cycle-20261028T200500Z-roll",
                           "QQY short puts: queued"),
            roll_candidate("cycle-20261028T203000Z-qqy",
                           "QQY short puts: staged", created="104",
                           symbol="QQY")]
        plain = [new_name_run("cycle-20261028T205700Z-digest"),
                 new_name_run("cycle-20261028T213000Z-qkvq2", "QKVQ")]
        held = new_name_run("cycle-20261027T205537Z-digest",
                            positions=("QZXX", "QKVQ"))

        def slot(history, staged=()):
            root = pathlib.Path(tempfile.mkdtemp(prefix="slot-miss-"))
            (root / "host_input").mkdir()
            accepted = root / "host_staging" / "accepted_sources"
            accepted.mkdir(parents=True)
            for data in staged:
                (accepted / f"{data['cycle_id']}.semantic-x.json").write_text(
                    json.dumps(data), encoding="utf-8")
            order = load_read_model(write_next_run(
                root / "host_input", feedback={}, now=now,
                history_inputs=[held, *history]))
            return duty(order, "new_name_slot"), order["idea_funnel"]

        found, _ = slot([*session, *rolls, plain[0]])
        self.assertEqual(found["status"], "due_now")
        # Today's accepted staged candidates are read the same way.
        found, _ = slot([*session, plain[0]], staged=rolls)
        self.assertEqual(found["status"], "due_now")
        found, funnel = slot([*session, *rolls, *plain])
        # A skipped slot is not a failure (quota review finding 20) and the
        # funnel does not count it (finding 14).
        self.assertEqual((found["status"], found["skipped_after"]),
                         ("skipped", [row["cycle_id"] for row in plain]))
        self.assertNotIn("new_name_slots_missed", funnel)

    def test_next_window_when_none_is_open_and_weekends_skip(self):
        # Saturday 2026-10-31 10:00 Prague: Monday's European morning next.
        order = build_work_order(
            now=datetime(2026, 10, 31, 9, 0, tzinfo=timezone.utc))
        slot = duty(order, "new_name_slot")
        self.assertEqual((slot["status"], slot["due_at"]),
                         ("upcoming", "2026-11-02T09:00:00+01:00"))
        # Wednesday 13:00 Prague: the after-close window is next.
        order = build_work_order(
            now=datetime(2026, 10, 28, 12, 0, tzinfo=timezone.utc))
        self.assertEqual(
            (duty(order, "new_name_slot")["session"],
             duty(order, "new_name_slot")["due_at"]),
            ("after_close", "2026-10-28T16:00:00-04:00"))

    def test_suggestions_are_undispositioned_new_lead_tickers(self):
        inbox = discovery_inbox(
            ("azure-a-discovery-20261028T074500Z", "2026-10-28T07:45:00Z", [
                "CME Group common equity (CME)",
                "FixtureQzxx (QZXX)",  # held
                "Five-year U.S. TIPS versus nominal Treasuries",  # no ticker
            ]),
            ("azure-a-discovery-20261028T044500Z", "2026-10-28T04:45:00Z", [
                "Progressive common equity; normalized instrument: pgr",
                "Franco-Nevada (FNV)",  # researched 5 days ago
                "Republic Services common equity (RSG)",  # line-rejected
            ]),
            ("azure-a-discovery-20261028T014500Z", "2026-10-28T01:45:00Z", [
                "Waste Connections (WCN)"]),  # dispositioned record
            ("azure-a-discovery-20261027T224500Z", "2026-10-27T22:45:00Z", [
                "Copart (CPRT)", "VeriSign (VRSN)"]),
        )
        runs = [
            new_name_run("cycle-20261023T120000Z-fnv", "FNV"),
            new_name_run(
                "cycle-20261028T060000Z-scan", rationale=(
                    "lead azure-a-discovery-20261028T044500Z RSG: rejected, "
                    "landfill pricing already in the multiple")),
        ]
        order = self.order(runs, feedback={
            "research_inbox": inbox,
            "worker_research_adoption": {"recent": [{
                "worker_record_id": "azure-a-discovery-20261028T014500Z",
                "disposition": "deferred"}]}})
        self.assertEqual(duty(order, "new_name_slot")["suggestions"], [
            {"symbol": "CME",
             "lead_record_id": "azure-a-discovery-20261028T074500Z"},
            {"symbol": "PGR",
             "lead_record_id": "azure-a-discovery-20261028T044500Z"},
            {"symbol": "CPRT",
             "lead_record_id": "azure-a-discovery-20261027T224500Z"},
        ])

    def test_a_paneled_suggestion_cites_its_panel_and_ruling(self):
        lead = "mac-leaps-scan-20261024T083000Z-1"
        inbox = discovery_inbox((lead, "2026-10-28T06:50:00Z", [
            "Fortinet, Inc. (FTNT) common, Information Technology",
            "LAM RESEARCH CORP (LRCX) common, Information Technology",
            "FixtureQkxk, Inc. (QKXK) common, Information Technology"]))
        panels = [
            finalist_panel("azure-a-analysts-20261026T092500Z", "FTNT",
                           observed="2026-10-26T09:25:00Z",
                           expires="2026-10-31T08:30:00Z"),
            # Expired, and a panel picked by the event rule: no annotation.
            finalist_panel("azure-a-analysts-20261020T092500Z", "LRCX",
                           observed="2026-10-20T09:25:00Z",
                           expires="2026-10-23T09:25:00Z"),
            finalist_panel("azure-a-analysts-20261027T092500Z", "QKXK",
                           observed="2026-10-27T09:25:00Z",
                           expires="2026-10-30T09:25:00Z",
                           rule="analyst_schedule_soonest_event"),
        ]
        order = self.order([], feedback={"research_inbox": inbox},
                           inbox_records=panels)
        self.assertEqual(duty(order, "new_name_slot")["suggestions"], [
            {"symbol": "FTNT", "lead_record_id": lead,
             "panel_record_id": "azure-a-analysts-20261026T092500Z",
             "panel_ruling": "bear"},
            {"symbol": "LRCX", "lead_record_id": lead},
            {"symbol": "QKXK", "lead_record_id": lead},
        ])

    def test_slot_fits_the_budget_with_every_parked_row(self):
        # 2026-10-30 replay: the untrimmed order was 20.4 KB, and the 16 KB
        # cap cut do_not_revisit to 5 of its 20 rows. 17:00 New York: the
        # after-close slot is due.
        opportunities = [{
            "opportunity_id": f"opportunity-name-{i:02d}-q3-results-202610",
            "state": "watch", "research_state": {"review_triggers": [{
                "id": f"name-{i:02d}-q3-results-20261106", "status": "active",
                "condition": ("The issuer publishes Q3 2026 results and its "
                              "10-Q on or after November 6, 2026; inspect "
                              "guidance, cash conversion and dilution."),
            }]}} for i in range(20)]
        forecasts = [{
            "forecast_id": f"forecast-name-{i:02d}-q3-margin-20261026-r1",
            "measurement_status": "overdue",
            "target_at": "2026-10-29T20:00:00Z",
            "opportunity_id": f"opportunity-name-{i:02d}-q3-results-202610",
            "metric": {"name": "q3_operating_return_on_sales_pct", "source": {
                "tool": "Web search", "field": "operating_return_on_sales_pct",
                "stable_ref": "https://investor.example.com/q3-2026-results"}},
        } for i in range(12)]
        common = dict(
            opportunity_items=opportunities, forecast_items=forecasts,
            open_cards=[{"card_id": f"card-{i}", "card_kind": "instruction",
                         "subject": "x" * 40, "status": "open",
                         "next_trigger": "y" * 60} for i in range(8)],
            book_feed=StagedTodayTests.BOOK,
            host_work_latest={"latest": {"focus": "f" * 300,
                                         "next_step": "n" * 600}},
            discovery={"leads": [
                {"record_id": f"azure-a-discovery-2026103{i}T074500Z",
                 "observed_at": "2026-10-30T07:45:00Z", "symbol": symbol}
                for i, symbol in enumerate(("CME", "PGR", "FNV"))]},
        )
        order = build_work_order(
            now=datetime(2026, 10, 30, 21, 0, tzinfo=timezone.utc), **common)
        size = host_bytes(order)
        self.assertLessEqual(size, MAX_BYTES)
        self.assertEqual(len(order["do_not_revisit"]), 20)
        self.assertEqual(order["omissions"], [])
        self.assertEqual(len(duty(order, "new_name_slot")["suggestions"]), 3)
        # DQ10 (#416): the host's file lists each parked id with what it is
        # parked on and its date, in every session; the order (the Mac's
        # read model) keeps each condition. The room goes to memory packets.
        host = host_view(order)
        self.assertEqual(host["do_not_revisit"], [
            f"{row['id']} (event, until 2026-11-06)"
            for row in order["do_not_revisit"]])
        self.assertTrue(all(row["condition"]
                            for row in order["do_not_revisit"]))
        whole = len((json.dumps(order, indent=2) + "\n").encode("utf-8"))
        self.assertLess(size, whole - 4 * 1024)
        session = build_work_order(
            now=datetime(2026, 10, 30, 15, 0, tzinfo=timezone.utc), **common)
        self.assertEqual(session["parked_count"], 20)
        self.assertEqual(host_view(session)["do_not_revisit"],
                         host["do_not_revisit"])


class ThesisRefreshFirstTests(unittest.TestCase):
    """DQ11 (2026-10-30): nine held names were refresh due after results
    and the off-hours runs went to the new-name slot, a panel draft on a
    name without recent results and research leads. Now a thesis_refresh
    duty goes first off-hours; the US session's live work keeps its
    place. Synthetic names, results words only."""

    # Friday 2026-10-30: 10:10 Prague (EU new-name window), 08:30 New
    # York (session prep), 10:30 New York (US session, roll window).
    EU_MORNING = datetime(2026, 10, 30, 9, 10, tzinfo=timezone.utc)
    PREP = datetime(2026, 10, 30, 12, 30, tzinfo=timezone.utc)
    SESSION = datetime(2026, 10, 30, 14, 30, tzinfo=timezone.utc)
    HELD = ["AAA", "BBB", "RRR", "CUR"]

    def order(self, now, results=None, drafts=()):
        from .passing_strikes import NEED
        theses = {
            "versions": [{"symbol": "CUR", "version_id": "thesis:CUR:v1",
                          "stale": False, "reason": None}],
            "results": results if results is not None else {
                "RRR": {"last_results": "2026-10-27 sec_8k"},
                "BBB": {"next_results": "2026-11-02 ir_calendar"},
                "AAA": {"last_results": "2026-07-30 sec_8k"}},
            "drafts": list(drafts),
            "passing": {"CUR": {"line": "x", NEED: {
                "why": "no chain read since the thesis", "expiry":
                "2029-01-19", "span": [60.0, 150.0], "calls": [120.0],
                "puts": [80.0]}}},
        }
        return build_work_order(now=now, theses=theses, discovery={"runs": [
            {"cycle_id": "cycle-20261029T200000Z-held1",
             "positions": self.HELD}]})

    def test_off_hours_the_refresh_goes_ahead_of_the_new_name_slot(self):
        order = self.order(self.EU_MORNING, drafts=[
            {"draft_id": "thesis-draft-aaa-1", "symbol": "AAA"}])
        refresh = duty(order, "thesis_refresh")
        self.assertEqual(
            (refresh["status"], refresh["symbol"], refresh["by"],
             refresh["then"]),
            ("due_now", "RRR", "2026-11-03", ["BBB"]))
        self.assertEqual(duty(order, "new_name_slot")["status"], "due_now")
        self.assertEqual(
            [row["id"] for row in order["candidates"]][:2],
            ["thesis_refresh", "new_name_slot"])
        self.assertEqual(
            order["candidates"][0]["reason"],
            "Refresh RRR first: results 2026-10-27 sec_8k came, no thesis; "
            "by 2026-11-03.")
        # A draft on a name with no recent results waits for the refresh.
        self.assertEqual(
            {key: duty(order, "thesis_review")[key]
             for key in ("symbol", "status", "after")},
            {"symbol": "AAA", "status": "deferred",
             "after": "thesis_refresh"})
        # The host's file: the same first line, the label points to the
        # guide and the file stays under its cap.
        host = host_file(order)
        self.assertEqual(host["candidates"][0], order["candidates"][0])
        self.assertTrue(duty(host, "thesis_refresh")["label"].endswith(
            DETAIL_POINTERS["thesis_refresh"]))
        self.assertLess(len(json.dumps(host).encode("utf-8")), MAX_BYTES)
        # A draft on another queued name cannot steal the first refresh.
        draft = self.order(self.EU_MORNING, drafts=[
            {"draft_id": "thesis-draft-bbb-1", "symbol": "BBB"}])
        self.assertEqual(duty(draft, "thesis_review")["status"], "deferred")
        # Before the session the prep keeps its slot, then the refresh.
        prep = self.order(self.PREP)
        self.assertEqual([row["id"] for row in prep["candidates"]][:2],
                         ["session_prep", "thesis_refresh"])

    def test_in_the_us_session_the_roll_run_and_chain_read_keep_priority(self):
        order = self.order(self.SESSION, drafts=[
            {"draft_id": "thesis-draft-aaa-1", "symbol": "AAA"}])
        self.assertEqual([row["id"] for row in order["candidates"]][:2],
                         ["roll_run", "chain_read"])
        self.assertNotIn("thesis_refresh",
                         [row["id"] for row in order["candidates"]])
        refresh = duty(order, "thesis_refresh")
        self.assertEqual((refresh["status"], refresh["symbol"]),
                         ("upcoming", "RRR"))
        self.assertEqual(duty(order, "thesis_review")["status"], "due_now")

    def test_without_a_refresh_due_name_the_new_name_slot_runs_first(self):
        order = self.order(self.EU_MORNING, results={
            "RRR": {"last_results": "2026-10-20 sec_8k"},
            "BBB": {"next_results": "2026-11-04 ir_calendar"}}, drafts=[
            {"draft_id": "thesis-draft-aaa-1", "symbol": "AAA"}])
        self.assertNotIn("thesis_refresh", [d["id"] for d in order["duties"]])
        self.assertEqual([row["id"] for row in order["candidates"]][:2],
                         ["new_name_slot", "thesis_review"])
        self.assertEqual(duty(order, "thesis_review")["status"], "due_now")

    def test_recheck_of_rejected_draft_waits_and_requires_host_version(self):
        order = build_work_order(
            now=self.EU_MORNING,
            discovery={"runs": [{"cycle_id": "cycle-20261029T200000Z-held1",
                                 "positions": ["AAA", "RRR"]}]},
            theses={
                "versions": [{"symbol": "AAA", "version_id": "thesis:AAA:v1",
                              "stale": False}],
                "results": {"RRR": {"last_results": "2026-10-29 sec_8k"}},
                "drafts": [], "rejected_drafts": ["rejected-draft"],
                "unchecked": [{
                    "symbol": "AAA", "version_id": "thesis:AAA:v1",
                    "draft_id": "rejected-draft", "sources": [],
                }],
            })
        recheck = duty(order, "thesis_recheck")
        self.assertEqual((recheck["status"], recheck["after"]),
                         ("deferred", "thesis_refresh"))
        self.assertIn("write a corrected host thesis_update", recheck["label"])
        self.assertIn("draft_ids []", recheck["label"])
        self.assertNotIn("this duty's draft_id in provenance", recheck["label"])
        self.assertEqual(order["candidates"][0]["id"], "thesis_refresh")


class ParkedOnTests(unittest.TestCase):
    def test_otm_sidecar_names_receive_refresh_work_without_snapshot_hints(self):
        order = build_work_order(
            now=datetime(2026, 11, 5, 22, tzinfo=timezone.utc),
            book_feed={"roll_verdicts": {
                "statement_date": "2026-10-30", "rows": [],
                "option_symbols": ["RRR"]}},
            theses={"versions": [], "drafts": [], "results": {
                "RRR": {"last_results": "2026-11-05 ir_calendar"}}})
        refresh = duty(host_file(order), "thesis_refresh")
        self.assertEqual((refresh["symbol"], refresh["by"], refresh["status"]),
                         ("RRR", "2026-11-12", "due_now"))
        self.assertEqual(order["theses"]["thesis_needed"][0]["symbol"], "RRR")

    def test_results_context_stays_beside_staged_actions_in_the_host_file(self):
        now = datetime(2026, 11, 2, 16, tzinfo=timezone.utc)
        order = build_work_order(
            now=now,
            theses={"versions": [], "drafts": [], "results": {
                "XYZ": {"next_results": "2026-11-03 ir_calendar"},
                "ZZZ": {"last_results": "2026-07-30 sec_8k"}}},
            open_instructions=[
                {"instruction_id": "synthetic-close", "symbol": "XYZ",
                 "state": "staged"},
                {"instruction_id": "unrelated", "symbol": "ZZZ",
                 "state": "staged"}],
            open_cards=[{"card_id": "synthetic-card", "subject": "XYZ roll",
                         "card_kind": "roll", "status": "staged"}],
            recent_decisions=[{
                "cycle_id": "cycle-20261102T150000Z-roll",
                "decided_at": "2026-11-02T15:00:00Z", "focused": False,
                "rationale": "XYZ short puts: queued"}])
        host = host_file(order)
        for row in (host["open_instructions"][0], host["open_cards"][0],
                    host["roll_queue"][0], duty(host, "roll_run")):
            note = row["results_events"]["XYZ"]
            self.assertIn("results on 2026-11-03", note)
            self.assertIn("pre-results IV and gap risk", note)
            self.assertIn("after results before pricing", note)
        self.assertNotIn("results_events", host["open_instructions"][1])
        post = build_work_order(
            now=datetime(2026, 11, 4, 16, tzinfo=timezone.utc),
            theses={"versions": [], "results": {
                "XYZ": {"last_results": "2026-11-03 ir_calendar",
                        "next_results": "2027-02-03 ir_calendar"}}},
            open_instructions=[{"symbol": "XYZ", "state": "staged"}])
        self.assertIn("results on 2026-11-03",
                      post["open_instructions"][0]["results_events"]["XYZ"])
        self.assertIn("post-results chain before pricing",
                      post["open_instructions"][0]["results_events"]["XYZ"])

    def test_us_session_ids_say_what_they_are_parked_on(self):
        # Quota review 2026-10-28, finding 16: in US hours do_not_revisit
        # was ids only, so "only quote-availability parking yields to a
        # live chain read" could not be honoured.
        conditions = {
            "qkvq-chain": ("A synchronized QKVQ option chain returns current "
                           "bid/ask, size and open interest."),
            "qjk-release": ("FixtureQjk Coors publishes Q3 2026 results on "
                            "November 5, 2026."),
            "qjk-chain-after": ("A regular US session after the release "
                                "provides synchronized QJK option quotes."),
            "qzj-reconciled": ("A later IBKR positions read reconciles the "
                               "QZJ trade."),
        }
        items = [{"opportunity_id": f"opportunity-{key}", "state": "watch",
                  "research_state": {"review_triggers": [{
                      "id": key, "status": "active", "condition": text}]}}
                 for key, text in conditions.items()]
        session = build_work_order(
            now=datetime(2026, 10, 28, 15, 0, tzinfo=timezone.utc),
            opportunity_items=items)
        self.assertEqual(sorted(host_view(session)["do_not_revisit"]), sorted([
            "qkvq-chain (quote)",
            "qjk-chain-after (event, quote)",
            "qjk-release (event, until 2026-11-05)",
            "qzj-reconciled (evidence)"]))


class IdeaFunnelTests(unittest.TestCase):
    """NEXT_RUN idea_funnel: symbol-free 7-day counts that reconcile with
    the journal and the accepted inputs."""

    NOW = datetime(2026, 10, 30, 15, 0, tzinfo=timezone.utc)

    def test_counts_reconcile_with_the_fixture(self):
        def projection(*items):
            return {"record_type": "worker_research_projection", "payload": {
                "items": [{"record_id": record_id, "worker_id": worker,
                           "observed_at": at, "result": {"role": role}}
                          for record_id, worker, at, role in items]}}

        def event(cycle_id, before, after):
            return {"record_type": "opportunity_event", "payload": {
                "cycle_id": cycle_id, "from_state": before,
                "to_state": after}}

        records = [
            projection(
                ("disc-1", "azure-a-discovery", "2026-10-29T07:45:00Z",
                 "discovery"),
                ("disc-2", "azure-a-discovery", "2026-10-28T07:45:00Z",
                 "discovery"),
                # A deep-research record is not a discovery lead.
                ("deep-1", "azure-a-deep", "2026-10-29T07:45:00Z",
                 "deep_research")),
            projection(
                ("disc-1", "azure-a-discovery", "2026-10-29T07:45:00Z",
                 "discovery"),
                ("disc-3", "azure-b", "2026-10-27T07:45:00Z", "discovery"),
                # Outside the 7 days.
                ("disc-old", "azure-a-discovery", "2026-10-20T07:45:00Z",
                 "discovery")),
            {"record_type": "worker_research_disposition",
             "payload": {"worker_record_id": "disc-1"}},
            {"record_type": "worker_leads_used",
             "payload": {"leads": [{"worker_record_id": "disc-old"}]}},
            event("cycle-20261029T090000Z-a", None, "new"),
            event("cycle-20261029T100000Z-b", "new", "researching"),
            event("cycle-20261029T110000Z-c", "researching", "watch"),
            event("cycle-20261029T120000Z-d", "watch", "researching"),
            event("cycle-20261029T130000Z-e", "researching", "researching"),
            event("cycle-20261020T090000Z-f", None, "new"),
            event("cycle-20261029T140000Z-g", "researching", "rejected"),
            event("cycle-20261029T141000Z-h", "new", "invalidated"),
        ]
        runs = [
            new_name_run("cycle-20261027T205537Z-digest",
                         positions=("QZXX",)),
            new_name_run("cycle-20261029T083000Z-cme1", "CME"),
            new_name_run("cycle-20261029T150000Z-cme2", "CME",
                         created="201"),
            new_name_run("cycle-20261029T160000Z-pgr1", "PGR", rationale=(
                "lead disc-2 PGR: used, glad to own at the 2029 put strike")),
            new_name_run("cycle-20261029T170000Z-qzxx1", "QZXX",
                         created="202"),
            new_name_run("cycle-20261029T180000Z-rsg1", "RSG", ibkr=False),
        ]
        root = pathlib.Path(tempfile.mkdtemp(prefix="idea-funnel-"))
        (root / "host_input").mkdir()
        order = load_read_model(write_next_run(
            root / "host_input", feedback={}, now=self.NOW, records=records,
            history_inputs=runs))
        # Decisions first; no staged-instruction or skipped-slot count
        # (quota review 2026-10-28, finding 14).
        funnel = order["idea_funnel"]
        self.assertEqual(funnel, {
            "window_days": 7,
            "ideas_advanced": 2,       # new->researching, watch->researching
            "ideas_parked": 1,         # researching->watch
            "ideas_rejected": 2,       # ->rejected, ->invalidated
            "leads_received": 3,       # disc-1, disc-2, disc-3
            "leads_dispositioned": 2,  # disc-1 record, disc-2 line
            "new_names_priced": 2,     # CME once, PGR; RSG had no IBKR read
            "ideas_created": 1,
        })
        self.assertEqual(list(funnel)[1:4],
                         ["ideas_advanced", "ideas_parked", "ideas_rejected"])
        self.assertNotRegex(json.dumps(order["idea_funnel"]),
                            r"CME|PGR|RSG|disc-")

    def test_lead_tickers_are_read_only_from_explicit_markers(self):
        from .idea_funnel import lead_symbol
        cases = {
            "CME Group common equity (CME)": "CME",
            "Progressive common equity; normalized instrument: pgr": "PGR",
            "S&P 500 equal-weight versus cap-weighted (RSP versus SPY)": "RSP",
            "Treasury TIPS; normalized instrument: us_tips_5y": None,
            "Five-year U.S. Treasury inflation-protected securities": None,
            "Gold royalty basket (ETF)": None,
            "FNV": "FNV",
        }
        for text, symbol in cases.items():
            with self.subTest(text):
                self.assertEqual(lead_symbol(text), symbol)
