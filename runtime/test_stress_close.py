"""Synthetic stress-close duty: private figures never enter host work."""
import copy
import json
import re
import stat
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import pytest
# Operator tooling (ops/) is not part of the shared core; these tests run where it is installed.
_ops_stress_close = pytest.importorskip("ops.stress_close")
write_recommendations = _ops_stress_close.write_recommendations
from runtime import stress_close as sc
from runtime.next_run_diet import host_file
from runtime.work_order import DUE_DETAIL, build_work_order, staged_candidate_summary

ISSUED = datetime(2026, 11, 1, 12, tzinfo=timezone.utc)
NOW = datetime(2026, 11, 2, 15, 1, tzinfo=timezone.utc)
UNTIL = "2026-11-09T12:00:00+00:00"
TERMS = [
    {"symbol": "XYZ", "right": "PUT", "strike": 50.0, "expiry": "2028-01-21"},
    {"symbol": "ABC", "right": "PUT", "strike": 30.0, "expiry": "2027-06-18"},
]


def candidate(action="BUY_TO_CLOSE", *, get=True):
    activity = [{
        "operation": "create", "instruction_id": "draft-x",
        "result": {"id": "draft-x"},
        "request": {"contract_id_ex": "101@SMART", "side": "BUY",
                    "quantity": 2, "limit_price": 1.1, "order_type": "LIMIT"},
    }]
    if get:
        activity.append({"operation": "get", "result": {"instructions": [{
            "id": "draft-x", "symbol": "XYZ", "side": "BUY",
            "contract_id_ex": "101@SMART", "quantity": 2,
        }]}})
    return {
        "cycle_id": "cycle-20261102T150000Z-stressclose1",
        "as_of": "2026-11-02T15:00:00Z",
        "decision": {"rationale": "", "instruction": {
            "action": action, "symbol": "XYZ",
            "contract_description": "XYZ 2028-01-21 50 Put",
            "contract_id_ex": "101@SMART",
        }},
        "order_instruction_activity": activity,
    }


class StressCloseTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.queue = write_recommendations(
            self.root, TERMS, statement_date="2026-10-29",
            valid_until=UNTIL, now=ISSUED)
        self.next_run = self.root / "NEXT_RUN.json"

    def summary(self, *, now=NOW, inputs=(), local=True):
        return sc.summary(
            state_dir=self.root if local else None,
            next_run=self.next_run, recommendation_path=self.queue,
            accepted_inputs=inputs, now=now)

    def order(self, value=None, *, now=NOW, staged=()):
        return build_work_order(
            now=now, book_feed={"stress_close": value or self.summary(now=now)},
            staged_today=staged)

    def stress(self, order):
        return next(d for d in order["duties"] if d["id"] == "stress_close")

    def test_private_writer_and_public_duty_contain_terms_not_figures(self):
        self.assertEqual(stat.S_IMODE(self.queue.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.queue.parent.stat().st_mode), 0o700)
        order = self.order()
        duty = self.stress(order)
        self.assertEqual((duty["status"], duty["next_name"]), ("due_now", "XYZ"))
        self.assertEqual(duty["reason_class"], sc.REASON)
        self.assertEqual(duty["options"], TERMS)

        ids = [row["id"] for row in order["candidates"]]
        self.assertLess(ids.index("roll_run"), ids.index("stress_close"))
        self.assertEqual(order["book_feed"]["put_cash_coverage"], "unknown")
        host = host_file(order)
        self.assertEqual(self.stress(host)["options"], TERMS)
        text = json.dumps(self.stress(host))
        for forbidden in ("quantity", "notional", "account", "net_liquidation"):
            self.assertNotIn(forbidden, text)
        self.assertIn("no chat approval", self.stress(host)["label"])

    def test_close_duty_carries_results_without_changing_the_term_contract(self):
        order = build_work_order(
            now=NOW, book_feed={"stress_close": self.summary()},
            theses={"versions": [], "results": {
                "XYZ": {"next_results": "2026-11-03 ir_calendar"}}})
        duty = self.stress(host_file(order))
        self.assertEqual(duty["options"], TERMS)
        self.assertIn("results on 2026-11-03",
                      duty["results_events"]["XYZ"])
        self.assertTrue(sc.valid_plan({
            **duty["recommendation"], "options": duty["options"]}))

    def test_invalid_or_expired_recommendations_never_produce_a_duty(self):
        for mutate in (
            lambda p: p.update(account_value=987654.0),
            lambda p: p["options"][0].update(quantity=4),
            lambda p: p["options"][0].update(right="STK"),
            lambda p: p["options"][0].update(symbol=None),
            lambda p: p.update(reason_class="account balance 987654"),
            lambda p: p.update(generated_at="2026-11-03T15:00:00Z"),
            lambda p: p.update(valid_until="2026-11-02T15:00:00Z"),
        ):
            with self.subTest(mutate=mutate):
                payload = json.loads(self.queue.read_text())
                mutate(payload)
                self.queue.write_text(json.dumps(payload))
                self.assertIsNone(self.summary())
                write_recommendations(
                    self.root, TERMS, statement_date="2026-10-29",
                    valid_until=UNTIL, now=ISSUED)

    def test_a_verified_close_advances_but_a_rationale_or_opening_buy_does_not(self):
        result = self.summary(inputs=[candidate()])
        self.assertEqual(result["options"], [TERMS[1]])
        self.assertEqual(result["completed"], [TERMS[0]])
        data = candidate()
        for operation in data["order_instruction_activity"]:
            operation["operation"] = operation["operation"].upper()
        self.assertEqual(self.summary(inputs=[data])["options"], [TERMS[1]])
        for data in (candidate(get=False), candidate("BUY_TO_OPEN")):
            data["decision"]["rationale"] = "stress-close XYZ 2028-01-21 50 Put: staged"
            self.assertEqual(self.summary(inputs=[data])["options"], TERMS)
        data = candidate()
        data["order_instruction_activity"][-1]["result"]["instructions"][0]["contract_id_ex"] = "101"
        self.assertEqual(self.summary(inputs=[data])["options"], [TERMS[1]])
        data = candidate()
        data["order_instruction_activity"][-1]["result"]["instructions"][0]["contract_id_ex"] = "102@SMART"
        self.assertEqual(self.summary(inputs=[data])["options"], TERMS)

    def test_an_earlier_listing_cannot_prove_the_created_close_contract(self):
        data = candidate()
        earlier = copy.deepcopy(data["order_instruction_activity"][-1])
        data["order_instruction_activity"][-1]["result"]["instructions"][0]["contract_id_ex"] = "102@SMART"
        data["order_instruction_activity"].insert(0, earlier)
        self.assertEqual(self.summary(inputs=[data])["options"], TERMS)

    def test_live_stress_justification_satisfies_the_existing_close_rule(self):
        from runtime.decision_rules import _justified

        line = re.search(r'"(rule rule-short-put-no-outright-buy-back [^"]+)"',
                         DUE_DETAIL["stress_close"]).group(1)
        line = line.replace("<this cycle_id>", "cycle-x").replace("<SYM>", "XYZ")
        self.assertTrue(_justified(
            [("cycle-x", {"rationale": line})],
            "rule-short-put-no-outright-buy-back", "cycle-x"))

    def test_a_value_free_short_attention_row_proves_this_is_not_buying_to_open(self):
        from runtime.buy_to_open_cutover import opening_buys

        data = candidate()
        self.assertTrue(opening_buys(data))
        data["snapshot"] = {"positions": [{
            "symbol": "XYZ", "conid": "101", "asset_class": "OPT",
            "side": "short", "weight_pct": 1.0,
        }]}
        self.assertEqual(opening_buys(data), [])

    def test_refused_but_verified_draft_clears_and_is_not_restaged_after_deletion(self):
        staged = staged_candidate_summary(candidate(), "refused")
        order = self.order(staged=[staged])
        self.assertEqual(self.stress(order)["next_name"], "ABC")
        self.assertEqual(self.stress(order)["completed"], [TERMS[0]])
        self.next_run.write_text(json.dumps(host_file(order)))
        # The Mac is offline and the operator deleted that saved draft.
        cached = self.summary(local=False)
        self.assertEqual(cached["source"], "cached Mac")
        self.assertEqual(cached["options"], [TERMS[1]])
        self.assertEqual(self.stress(self.order(cached))["next_name"], "ABC")

    def test_keep_is_reviewed_for_today_but_deferred_quotes_do_not_clear(self):
        kept = candidate(get=False)
        kept["decision"]["rationale"] = "stress-close XYZ 2028-01-21 50 Put: keep live case changed"
        self.assertEqual(self.summary(inputs=[kept])["options"], [TERMS[1]])
        tomorrow = datetime(2026, 11, 3, 15, 1, tzinfo=timezone.utc)
        self.assertEqual(self.summary(now=tomorrow, inputs=[kept])["options"], TERMS)
        kept["decision"]["rationale"] = "stress-close XYZ 2028-01-21 50 Put: deferred no live quote"
        self.assertEqual(self.summary(inputs=[kept])["options"], [TERMS[1], TERMS[0]])

    def test_a_deferred_quote_does_not_starve_the_next_name(self):
        deferred = candidate(get=False)
        deferred["decision"]["rationale"] = "stress-close XYZ 2028-01-21 50 Put: deferred no live quote"
        staged = staged_candidate_summary(deferred, "refused")
        duty = self.stress(self.order(staged=[staged]))
        self.assertEqual(duty["next_name"], "ABC")
        self.assertEqual(duty["completed"], [])
        self.assertEqual(len(duty["options"]), 2)

    def test_actionable_terms_stay_within_the_host_budget_without_silent_cuts(self):
        from runtime.next_run_diet import MAX_BYTES, omission_sections

        fixture = Path(__file__).parent / "fixtures/next_run_diet/next_run_order_20261029.json"
        order = json.loads(fixture.read_text())
        rows = [{"symbol": f"SYM{chr(65+i)}", "right": "PUT",
                 "strike": float(50+i), "expiry": "2028-01-21"} for i in range(21)]
        write_recommendations(self.root, rows, statement_date="2026-10-29",
                              valid_until=UNTIL, now=ISSUED)
        order["duties"].append(self.stress(self.order()))
        host = host_file(order)
        self.assertLessEqual(len(json.dumps(host, separators=(",", ":")).encode()), MAX_BYTES)
        self.assertEqual(self.stress(host)["options"], rows)
        self.assertEqual(omission_sections(host["omissions"])["dropped"], [])

    def test_off_hours_keep_the_work_upcoming_without_staging_a_stock_sale(self):
        order = self.order(now=ISSUED)
        duty = self.stress(order)
        self.assertEqual(duty["status"], "upcoming")
        self.assertTrue(all(row["right"] == "PUT" for row in duty["options"]))
        self.assertFalse(any(row["id"] == "stress_close"
                             for row in self.order(now=ISSUED)["candidates"]))
        self.assertIn("cached upcoming", self.stress(host_file(order))["label"])
        self.assertIn("target venue is open", duty["label"])
        self.assertIn("recommendation.valid_until is current", duty["label"])
        self.assertIn("No stock funding sale", self.stress(self.order())["label"])

    def test_a_poisoned_fallback_or_summary_cannot_publish_extra_fields(self):
        order = self.order()
        self.stress(order)["recommendation"]["options"][0]["cash"] = 987654.0
        self.next_run.write_text(json.dumps(order))
        self.assertIsNone(self.summary(local=False))
        value = self.summary()
        value["private_equity"] = 987654.0
        self.assertIsNone(sc.duty(value, now=NOW, in_session=True))
