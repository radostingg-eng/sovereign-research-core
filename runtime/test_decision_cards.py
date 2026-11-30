"""Decision cards (#416 Phase 1): one episode per subject, not per cycle,
joined to forecast/instruction evidence and the operator disposition
channel (maturity requirements N4, N5)."""

import json
import unittest
from pathlib import Path
from unittest.mock import patch

from . import decision_cards

from .decision_cards import (
    MAX_ANSWER_WORDS_CHARS,
    build_decision_cards,
    latest_instruction_answers,
    load_dispositions,
    load_instruction_answers,
    open_cards_for_work_order,
    parse_dispositions,
    parse_instruction_answers,
    summarise,
    weekly_decision_card_metrics,
)


class QuoteTierCardTests(unittest.TestCase):
    @staticmethod
    def snapshot(conid, status):
        return {"call": {"action": "get_price_snapshot",
                         "arguments": {"contract_id": conid}},
                "result": {"top-status": {"status": status},
                           "option-midpoint-iv": {"isValid": True, "annualIv": .3}}}

    def card(self, status, instruction=None):
        instruction = instruction or {"action": "BUY_TO_CLOSE",
                                     "contract_id_ex": "101@SMART"}
        stage = decision_stage("cycle-quote", instruction=instruction)
        stage["payload"]["output"]["tool_calls"] = [
            self.snapshot("101", status),
            # An unrelated live option cannot clear the staged leg's delay.
            self.snapshot("999", "REALTIME"),
        ]
        return build_decision_cards([
            cycle_receipt("cycle-quote"), stage])[0]

    def test_card_uses_current_contract_read_not_instruction_claim(self):
        instruction = {"action": "BUY_TO_CLOSE", "contract_id_ex": "101@SMART",
                       "quote_type": "REALTIME"}
        delayed = self.card("DELAYED", instruction)
        self.assertEqual(delayed["quote_policy"]["policy"], "delayed_ok_with_check")
        self.assertIn("priced from DELAYED quotes: check the live bid/ask before transmitting",
                      delayed["rationale"])
        live = self.card("REALTIME", instruction)
        self.assertEqual(live["quote_policy"]["policy"], "live_only")
        self.assertIn("priced from REALTIME quotes", live["rationale"])

    def test_roll_needs_both_leg_statuses_and_frozen_never_becomes_live(self):
        instruction = {"action": "ROLL",
                       "contract_id_ex": "0;;;101@SMART/1,102@SMART/-1"}
        for status, expected in (("DELAYED", "delayed_ok_with_check"),
                                 ("FROZEN_DELAYED", "no_staging"),
                                 (None, "no_staging")):
            stage = decision_stage("cycle-quote", instruction=instruction)
            stage["payload"]["output"]["tool_calls"] = [
                self.snapshot("101", "REALTIME"), self.snapshot("102", status)]
            card = build_decision_cards([cycle_receipt("cycle-quote"), stage])[0]
            self.assertEqual(card["quote_policy"]["policy"], expected)
        # The live underlying is not a substitute for the unread opening leg.
        self.assertEqual(self.card("REALTIME", instruction)["quote_policy"]["tier"],
                         "UNKNOWN")

    def test_stock_snapshot_cannot_establish_an_option_tier(self):
        stage = decision_stage("cycle-stock", instruction={
            "action": "BUY_TO_CLOSE", "contract_id_ex": "101@SMART"})
        stage["payload"]["output"]["tool_calls"] = [{
            "call": {"action": "get_price_snapshot",
                     "arguments": {"contract_id": "101"}},
            "result": {"top-status": {"status": "REALTIME"},
                       "bid-ask": {"bid": 100, "ask": 101}}}]
        card = build_decision_cards([cycle_receipt("cycle-stock"), stage])[0]
        self.assertEqual(card["quote_policy"]["policy"], "no_staging")
        self.assertEqual(card["quote_policy"]["tier"], "UNKNOWN")

    def test_frozen_wait_card_does_not_reuse_prior_live_cycle(self):
        stages = []
        for cycle, status in (("cycle-live", "REALTIME"),
                              ("cycle-frozen", "FROZEN_DELAYED")):
            stage = decision_stage(cycle, opportunity_id="opportunity-xyz")
            stage["payload"]["output"]["tool_calls"] = [self.snapshot("101", status)]
            stages.extend([cycle_receipt(cycle), stage])
        card = build_decision_cards(stages)[0]
        self.assertEqual(card["quote_policy"]["policy"], "no_staging")
        self.assertEqual(card["quote_policy"]["tier"], "FROZEN")
        self.assertIn("not eligible for staging", card["rationale"])


def cycle_receipt(cycle_id, *, status="wait", at="2026-10-01T10:00:00Z",
                  change_conditions=None, opportunity_id=None):
    return {
        "record_type": "cycle_receipt",
        "payload": {
            "cycle_id": cycle_id,
            "decision_status": status,
            "completed_at": at,
            "decision_change_conditions": change_conditions or [],
            "opportunity_id": opportunity_id,
        },
    }


def decision_stage(cycle_id, *, rationale="r", instruction=None,
                   instruction_staged=False, ibkr_instruction_id=None,
                   forecast_ids=(), opportunity_id=None, identity=None):
    return {
        "record_type": "cycle_stage",
        "payload": {
            "cycle_id": cycle_id,
            "stage_id": "decision",
            "output": {
                "rationale": rationale,
                "instruction": instruction,
                "instruction_staged": instruction_staged,
                "ibkr_instruction_id": ibkr_instruction_id,
                "forecast_assessment": {"forecast_ids": list(forecast_ids)},
                "opportunity_id": opportunity_id,
                "identity": identity,
            },
        },
    }


def opportunity_event(cycle_id, opportunity_id, *, instrument="hood",
                      rationale="opp rationale"):
    return {
        "record_type": "opportunity_event",
        "payload": {
            "cycle_id": cycle_id,
            "opportunity_id": opportunity_id,
            "identity": {"instrument": instrument},
            "rationale": rationale,
        },
    }


def create_event(cycle_id, instruction_id, *, instruction=None,
                 at="2026-10-01T10:00:00Z"):
    return {
        "record_type": "order_instruction_event",
        "payload": {
            "cycle_id": cycle_id,
            "operation": "create",
            "verified_present": True,
            "instruction_id": instruction_id,
            "instruction": instruction or {"action": "SELL", "instrument": "hood"},
            "at": at,
        },
    }


def delete_event(cycle_id, instruction_id, *, at="2026-10-01T10:00:01Z"):
    return {
        "record_type": "order_instruction_event",
        "payload": {
            "cycle_id": cycle_id,
            "operation": "delete",
            "verified_absent": True,
            "instruction_id": instruction_id,
            "at": at,
        },
    }


def lifecycle(cycle_id, to_state, *, from_state="recommended",
              instruction_id="ibkr-1", at="2026-10-01T10:00:02Z"):
    return {
        "record_type": "lifecycle_event",
        "payload": {
            "recommendation_id": cycle_id,
            "event_id": f"event:{cycle_id}:{to_state}",
            "from_state": from_state,
            "to_state": to_state,
            "metadata": {"ibkr_instruction_id": instruction_id},
            "at": at,
        },
    }


def reconciliation(cycle_id, *, execution_state="not_observed",
                   submission_state="not_observed", status="unknown",
                   saved_instruction_deleted=False, instruction_id="ibkr-1",
                   at="2026-10-01T10:00:02Z"):
    return {
        "record_type": "instruction_reconciliation",
        "payload": {
            "recommendation_id": cycle_id,
            "status": status,
            "execution_state": execution_state,
            "submission_state": submission_state,
            "saved_instruction_deleted": saved_instruction_deleted,
            "instruction_id": instruction_id,
            "actual_submitted_order": {
                "normalized": {"observed_at": at, "quantity": 2}},
            "matching_trades": [{"trade_time": at, "quantity": 2}],
            "at": at,
        },
    }


def card_by_id(cards, card_id):
    return next(card for card in cards if card["card_id"] == card_id)


class CardIdentityTests(unittest.TestCase):

    def test_no_cycle_receipts_is_no_cards(self):
        self.assertEqual(build_decision_cards([]), [])

    def test_a_standalone_decision_gets_its_own_cycle_card(self):
        """No opportunity_event touched this cycle: a strategy-family
        dossier with no instrument-specific call, like the real QXX
        capital-return playbook cycle."""
        cards = build_decision_cards([
            cycle_receipt("cycle-a", status="researching"),
            decision_stage("cycle-a", rationale="dossier only"),
        ])
        self.assertEqual(len(cards), 1)
        card = cards[0]
        self.assertEqual(card["card_id"], "card:cycle:cycle-a")
        self.assertEqual(card["subject"], "cycle-a")
        self.assertEqual(card["status"], "researching")
        self.assertEqual(card["decision_count"], 1)
        self.assertEqual(card["reaffirmation_count"], 0)

    def test_an_opportunity_linked_decision_gets_an_opportunity_card(self):
        cards = build_decision_cards([
            cycle_receipt("cycle-a", opportunity_id="opportunity-hood-1"),
            opportunity_event("cycle-a", "opportunity-hood-1"),
        ])
        self.assertEqual(len(cards), 1)
        self.assertEqual(
            cards[0]["card_id"], "card:opportunity:opportunity-hood-1")
        self.assertEqual(cards[0]["subject"], "hood")

    def test_card_ids_are_deterministic_across_replays(self):
        records = [
            cycle_receipt("cycle-a", opportunity_id="opportunity-hood-1"),
            opportunity_event("cycle-a", "opportunity-hood-1"),
            cycle_receipt("cycle-b", opportunity_id="opportunity-hood-1"),
            opportunity_event("cycle-b", "opportunity-hood-1"),
        ]
        first = build_decision_cards(list(records))
        second = build_decision_cards(list(records))
        self.assertEqual(
            [card["card_id"] for card in first],
            [card["card_id"] for card in second],
        )
        self.assertEqual(first, second)


class ReaffirmationCollapseTests(unittest.TestCase):

    def test_repeated_wait_on_the_same_opportunity_is_one_card(self):
        cards = build_decision_cards([
            cycle_receipt("cycle-a", opportunity_id="opportunity-hood-1",
                          status="wait", at="2026-10-01T10:00:00Z"),
            opportunity_event("cycle-a", "opportunity-hood-1"),
            cycle_receipt("cycle-b", opportunity_id="opportunity-hood-1",
                          status="wait", at="2026-10-02T10:00:00Z"),
            opportunity_event("cycle-b", "opportunity-hood-1"),
            cycle_receipt("cycle-c", opportunity_id="opportunity-hood-1",
                          status="wait", at="2026-10-03T10:00:00Z"),
            opportunity_event("cycle-c", "opportunity-hood-1"),
        ])
        self.assertEqual(len(cards), 1)
        card = cards[0]
        self.assertEqual(card["decision_count"], 3)
        self.assertEqual(card["reaffirmation_count"], 2)
        self.assertEqual(card["first_cycle_id"], "cycle-a")
        self.assertEqual(card["latest_cycle_id"], "cycle-c")
        self.assertEqual(card["decided_at"], "2026-10-03T10:00:00Z")

    def test_a_changed_decision_updates_the_same_card_not_a_new_one(self):
        cards = build_decision_cards([
            cycle_receipt("cycle-a", status="wait",
                          opportunity_id="opportunity-hood-1"),
            opportunity_event("cycle-a", "opportunity-hood-1"),
            cycle_receipt("cycle-b", status="recommended",
                          opportunity_id="opportunity-hood-1"),
            opportunity_event("cycle-b", "opportunity-hood-1"),
        ])
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["status"], "recommended")
        self.assertEqual(cards[0]["decision_count"], 2)


class TwoLegRollTests(unittest.TestCase):

    def test_both_legs_instruction_ids_join_the_same_card(self):
        cards = build_decision_cards([
            cycle_receipt("roll", status="recommended"),
            opportunity_event("roll", "opportunity-roll-1"),
            create_event("roll", "4001"),
            create_event("roll", "4002"),
        ])
        card = card_by_id(cards, "card:opportunity:opportunity-roll-1")
        self.assertEqual(card["instruction_ids"], ["4001", "4002"])

    def test_instruction_ids_accumulate_across_reaffirmed_cycles(self):
        cards = build_decision_cards([
            cycle_receipt("cycle-a", status="recommended"),
            opportunity_event("cycle-a", "opportunity-hood-1"),
            create_event("cycle-a", "ibkr-1"),
            cycle_receipt("cycle-b", status="wait",
                          opportunity_id="opportunity-hood-1"),
            opportunity_event("cycle-b", "opportunity-hood-1"),
        ])
        card = card_by_id(cards, "card:opportunity:opportunity-hood-1")
        self.assertEqual(card["instruction_ids"], ["ibkr-1"])

    def test_a_repeated_create_of_the_same_id_is_not_duplicated(self):
        cards = build_decision_cards([
            cycle_receipt("cycle-a"),
            opportunity_event("cycle-a", "opportunity-hood-1"),
            create_event("cycle-a", "ibkr-1"),
            create_event("cycle-a", "ibkr-1"),
        ])
        card = card_by_id(cards, "card:opportunity:opportunity-hood-1")
        self.assertEqual(card["instruction_ids"], ["ibkr-1"])


class RollExpiryChoiceTests(unittest.TestCase):
    """OPERATOR_PREFERENCES.md "Roll expiry": a roll card shows which expiry
    its newest roll decision said it took."""

    def card(self, *, rationale="r", rationale_one_line="", action="ROLL"):
        return build_decision_cards([
            cycle_receipt("roll", status="recommended"),
            decision_stage("roll", rationale=rationale, instruction={
                "action": action, "symbol": "QQY",
                "rationale_one_line": rationale_one_line}),
        ])[0]

    def test_a_roll_card_shows_the_stated_expiry_choice(self):
        for kwargs, expected in (
            ({"rationale_one_line": "Furthest listed expiry, 0.50 credit."},
             "furthest listed"),
            ({"rationale": "QWK short puts: staged\nNearer than furthest: "
                           "the 2028 leg had no bid; strike improved."},
             "nearer than furthest (the 2028 leg had no bid)"),
            ({"rationale_one_line": "Improve the strike for a credit."},
             "not stated"),
        ):
            with self.subTest(expected=expected):
                self.assertEqual(self.card(**kwargs)["expiry_choice"],
                                 expected)

    def test_a_card_without_a_roll_has_no_expiry_choice(self):
        card = self.card(action="SELL_TO_OPEN",
                         rationale_one_line="Furthest listed expiry.")
        self.assertNotIn("expiry_choice", card)


class LimitTickTests(unittest.TestCase):
    """Instruction 100 (2026-10-28) was staged at 32.725: its card tells the
    operator to round the limit before transmitting."""

    def test_only_a_limit_off_its_tick_is_flagged_on_the_card(self):
        for limit, flagged in ((32.725, True), (32.70, False)):
            with self.subTest(limit=limit):
                card = build_decision_cards([
                    cycle_receipt("call", status="recommended"),
                    decision_stage("call", instruction={
                        "action": "SELL_TO_OPEN", "symbol": "QKVQ",
                        "contract_description": "QKVQ JAN 19 '29 100 Call",
                        "contract_id_ex": "923534447@SMART",
                        "limit_price": limit}),
                ])[0]
                self.assertEqual(
                    card.get("limit_tick"),
                    "limit not on a valid tick: round before transmitting"
                    if flagged else None)


class InstructionLifecycleStateTests(unittest.TestCase):

    def test_no_instruction_evidence_is_unknown(self):
        cards = build_decision_cards([cycle_receipt("cycle-a")])
        self.assertEqual(
            cards[0]["instruction_lifecycle_state"], "unknown")
        self.assertTrue(cards[0]["is_open"])

    def test_a_verified_create_is_staged(self):
        cards = build_decision_cards([
            cycle_receipt("cycle-a"), create_event("cycle-a", "ibkr-1"),
        ])
        self.assertEqual(
            cards[0]["instruction_lifecycle_state"], "staged")
        self.assertTrue(cards[0]["is_open"])

    def test_a_verified_delete_is_deleted_and_closes_the_card(self):
        cards = build_decision_cards([
            cycle_receipt("cycle-a"),
            create_event("cycle-a", "ibkr-1"),
            delete_event("cycle-a", "ibkr-1"),
        ])
        self.assertEqual(
            cards[0]["instruction_lifecycle_state"], "deleted")
        self.assertFalse(cards[0]["is_open"])

    def test_lifecycle_executed_is_filled(self):
        cards = build_decision_cards([
            cycle_receipt("cycle-a"),
            create_event("cycle-a", "ibkr-1"),
            lifecycle("cycle-a", "instruction_created"),
            lifecycle("cycle-a", "executed", from_state="instruction_created"),
        ])
        self.assertEqual(cards[0]["instruction_lifecycle_state"], "filled")
        self.assertFalse(cards[0]["is_open"])

    def test_lifecycle_expired_closes_the_card(self):
        cards = build_decision_cards([
            cycle_receipt("cycle-a"), lifecycle("cycle-a", "expired"),
        ])
        self.assertEqual(cards[0]["instruction_lifecycle_state"], "expired")
        self.assertFalse(cards[0]["is_open"])

    def test_reconciliation_submitted_is_transmitted(self):
        cards = build_decision_cards([
            cycle_receipt("cycle-a"),
            create_event("cycle-a", "ibkr-1"),
            reconciliation("cycle-a", submission_state="submitted"),
        ])
        self.assertEqual(
            cards[0]["instruction_lifecycle_state"], "transmitted")

    def test_reconciliation_executed_is_filled(self):
        cards = build_decision_cards([
            cycle_receipt("cycle-a"),
            create_event("cycle-a", "ibkr-1"),
            reconciliation("cycle-a", execution_state="executed"),
        ])
        self.assertEqual(cards[0]["instruction_lifecycle_state"], "filled")


class ForecastLinkingTests(unittest.TestCase):

    def test_forecast_ids_attach_to_the_card(self):
        cards = build_decision_cards([
            cycle_receipt("cycle-a"),
            opportunity_event("cycle-a", "opportunity-hood-1"),
            decision_stage("cycle-a", forecast_ids=["forecast-hood-1"],
                           opportunity_id="opportunity-hood-1"),
        ])
        card = card_by_id(cards, "card:opportunity:opportunity-hood-1")
        self.assertEqual(card["forecast_ids"], ["forecast-hood-1"])

    def test_forecast_ids_accumulate_across_reaffirmed_cycles(self):
        cards = build_decision_cards([
            cycle_receipt("cycle-a"),
            opportunity_event("cycle-a", "opportunity-hood-1"),
            decision_stage("cycle-a", forecast_ids=["f1"],
                           opportunity_id="opportunity-hood-1"),
            cycle_receipt("cycle-b"),
            opportunity_event("cycle-b", "opportunity-hood-1"),
            decision_stage("cycle-b", forecast_ids=["f2"],
                           opportunity_id="opportunity-hood-1"),
        ])
        card = card_by_id(cards, "card:opportunity:opportunity-hood-1")
        self.assertEqual(card["forecast_ids"], ["f1", "f2"])


class ChangeConditionsTests(unittest.TestCase):

    def test_next_trigger_is_the_first_change_condition(self):
        cards = build_decision_cards([
            cycle_receipt("cycle-a", change_conditions=[
                {"id": "c1", "condition": "A fresh snapshot arrives.",
                 "observation_rule": "Reassess."},
            ]),
        ])
        self.assertEqual(
            cards[0]["next_trigger"], "A fresh snapshot arrives.")
        self.assertEqual(len(cards[0]["change_conditions"]), 1)

    def test_no_change_conditions_is_no_trigger(self):
        cards = build_decision_cards([cycle_receipt("cycle-a")])
        self.assertIsNone(cards[0]["next_trigger"])

    def test_without_change_conditions_the_decision_next_action_is_the_trigger(
            self):
        # N4, etfreview4: admission dropped the null change_conditions; the
        # decision stage still named its next step.
        stage = decision_stage("cycle-a")
        stage["payload"]["output"]["change_conditions"] = None
        stage["payload"]["output"]["next_actions"] = [
            "", "Refresh the longest two expiries during a regular US "
            "session and obtain explicit assignment eligibility."]
        cards = build_decision_cards([cycle_receipt("cycle-a"), stage])
        self.assertEqual(
            cards[0]["next_trigger"],
            "Refresh the longest two expiries during a regular US session "
            "and obtain explicit assignment eligibility.")
        self.assertEqual(cards[0]["change_conditions"], [])
        conditioned = build_decision_cards([cycle_receipt(
            "cycle-a", change_conditions=[
                {"id": "c1", "condition": "A fresh snapshot arrives.",
                 "observation_rule": "Reassess."}]), stage])
        self.assertEqual(
            conditioned[0]["next_trigger"], "A fresh snapshot arrives.")


class DispositionParsingTests(unittest.TestCase):

    def test_a_valid_line_parses(self):
        rows, warnings = parse_dispositions(
            '{"card_id": "card:cycle:a", "disposition": "accepted", '
            '"changed_my_decision": true, "note": "ok", "at": "2026-10-01T00:00:00Z"}\n'
        )
        self.assertEqual(warnings, [])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["card_id"], "card:cycle:a")
        self.assertEqual(rows[0]["disposition"], "accepted")
        self.assertTrue(rows[0]["changed_my_decision"])

    def test_malformed_json_is_skipped_with_a_warning(self):
        rows, warnings = parse_dispositions("not json at all\n")
        self.assertEqual(rows, [])
        self.assertEqual(len(warnings), 1)
        self.assertIn("invalid_json", warnings[0])

    def test_missing_card_id_is_skipped(self):
        rows, warnings = parse_dispositions(
            '{"disposition": "accepted"}\n')
        self.assertEqual(rows, [])
        self.assertIn("missing_card_id", warnings[0])

    def test_invalid_disposition_value_is_skipped(self):
        rows, warnings = parse_dispositions(
            '{"card_id": "card:cycle:a", "disposition": "maybe"}\n')
        self.assertEqual(rows, [])
        self.assertIn("invalid_disposition", warnings[0])

    def test_one_bad_line_does_not_drop_the_rest(self):
        rows, warnings = parse_dispositions(
            '{"card_id": "card:cycle:a", "disposition": "accepted", '
            '"at": "2026-10-01T00:00:00Z"}\n'
            'garbage\n'
            '{"card_id": "card:cycle:b", "disposition": "rejected", '
            '"at": "2026-10-01T00:00:00Z"}\n'
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual(len(warnings), 1)

    def test_blank_lines_are_ignored(self):
        rows, warnings = parse_dispositions(
            '\n  \n{"card_id": "card:cycle:a", "disposition": "deferred", '
            '"at": "2026-10-01T00:00:00Z"}\n\n'
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(warnings, [])

    def test_load_dispositions_missing_file_is_empty_not_an_error(self, ):
        rows, warnings = load_dispositions("/no/such/path/dispositions.jsonl")
        self.assertEqual(rows, [])
        self.assertEqual(warnings, [])


class OperatorDispositionPrecedenceTests(unittest.TestCase):

    def test_no_evidence_at_all_is_unknown(self):
        cards = build_decision_cards([cycle_receipt("cycle-a")])
        self.assertEqual(
            cards[0]["operator_disposition"]["disposition"], "unknown")
        self.assertEqual(
            cards[0]["operator_disposition"]["source"], "none")

    def test_a_deleted_draft_does_not_imply_idea_rejection(self):
        cards = build_decision_cards([
            cycle_receipt("cycle-a"),
            create_event("cycle-a", "ibkr-1"),
            delete_event("cycle-a", "ibkr-1"),
        ])
        disposition = cards[0]["operator_disposition"]
        self.assertEqual(disposition["disposition"], "unknown")
        self.assertIsNone(cards[0]["inferred_disposition"])

    def test_a_filled_instruction_infers_accepted(self):
        cards = build_decision_cards([
            cycle_receipt("cycle-a"),
            create_event("cycle-a", "ibkr-1"),
            reconciliation("cycle-a", execution_state="executed"),
        ])
        disposition = cards[0]["operator_disposition"]
        self.assertEqual(disposition["disposition"], "unknown")
        self.assertEqual(cards[0]["inferred_disposition"], "accepted_inferred")

    def test_an_explicit_line_overrides_the_inference(self):
        """Explicit operator judgment is strictly stronger evidence than
        anything the journal can infer on its own."""
        cards = build_decision_cards(
            [
                cycle_receipt("cycle-a"),
                create_event("cycle-a", "ibkr-1"),
                delete_event("cycle-a", "ibkr-1"),
            ],
            dispositions=[{
                "card_id": "card:cycle:cycle-a",
                "disposition": "accepted",
                "changed_my_decision": True,
                "at": "2026-10-01T00:00:00Z",
            }],
        )
        disposition = cards[0]["operator_disposition"]
        self.assertEqual(disposition["disposition"], "accepted")
        self.assertEqual(disposition["source"], "operator_explicit")
        self.assertTrue(disposition["changed_my_decision"])

    def test_a_later_explicit_line_supersedes_an_earlier_one(self):
        cards = build_decision_cards(
            [cycle_receipt("cycle-a")],
            dispositions=[
                {"card_id": "card:cycle:cycle-a", "disposition": "deferred",
                 "at": "2026-10-01T00:00:00Z"},
                {"card_id": "card:cycle:cycle-a", "disposition": "rejected",
                 "at": "2026-10-02T00:00:00Z"},
            ],
        )
        self.assertEqual(
            cards[0]["operator_disposition"]["disposition"], "rejected")


class FeedbackAndWorkOrderIntegrationTests(unittest.TestCase):

    def test_summarise_counts_and_bounds_cards(self):
        records = []
        for i in range(25):
            records.append(cycle_receipt(f"cycle-{i:02d}"))
        summary = summarise(records, limit=20)
        self.assertEqual(summary["count"], 25)
        self.assertEqual(len(summary["cards"]), 20)
        self.assertEqual(summary["not_shown"], 5)
        self.assertEqual(summary["open_count"], 25)

    def test_empty_journal_says_so(self):
        summary = summarise([])
        self.assertEqual(summary["count"], 0)
        self.assertIn("No decision cards yet", summary["what_this_means"])

    def test_open_cards_first_ordering(self):
        records = [
            cycle_receipt("cycle-a"),
            create_event("cycle-a", "ibkr-1"),
            delete_event("cycle-a", "ibkr-1"),  # closed
            cycle_receipt("cycle-b"),  # open (unknown)
        ]
        summary = summarise(records)
        statuses = [card["is_open"] for card in summary["cards"]]
        self.assertEqual(statuses, [True, False])

    def test_open_cards_for_work_order_is_bounded_and_shaped(self):
        cards = build_decision_cards([
            cycle_receipt("cycle-a", change_conditions=[
                {"id": "c1", "condition": "trigger text"},
            ]),
            opportunity_event("cycle-a", "opportunity-hood-1"),
            create_event("cycle-a", "ibkr-1"),
        ])
        rows = open_cards_for_work_order(cards, limit=20)
        self.assertEqual(len(rows), 1)
        self.assertEqual(
            set(rows[0]),
            {"card_id", "card_kind", "subject", "status", "next_trigger",
             "view_comparison"},
        )
        self.assertEqual(rows[0]["card_kind"], "decision")
        self.assertEqual(rows[0]["next_trigger"], "trigger text")

    def test_open_cards_for_work_order_excludes_closed_cards(self):
        cards = build_decision_cards([
            cycle_receipt("cycle-a"),
            create_event("cycle-a", "ibkr-1"),
            delete_event("cycle-a", "ibkr-1"),
        ])
        rows = open_cards_for_work_order(cards)
        self.assertEqual(rows, [])

    def test_open_cards_for_work_order_respects_the_limit(self):
        records = []
        for i in range(5):
            records.append(cycle_receipt(f"cycle-{i:02d}", status="recommended"))
        cards = build_decision_cards(records)
        rows = open_cards_for_work_order(cards, limit=2)
        self.assertEqual(len(rows), 2)


class NeedsActionTests(unittest.TestCase):

    def test_research_only_cards_are_open_but_not_action_items(self):
        cards = build_decision_cards([
            cycle_receipt("cycle-research", status="wait"),
            cycle_receipt("cycle-rec", status="recommended"),
            cycle_receipt("cycle-staged", status="recommended"),
            create_event("cycle-staged", "ibkr-9"),
        ])
        by_id = {card["card_id"]: card for card in cards}
        self.assertTrue(by_id["card:cycle:cycle-research"]["is_open"])
        self.assertFalse(by_id["card:cycle:cycle-research"]["needs_action"])
        self.assertTrue(by_id["card:cycle:cycle-rec"]["needs_action"])
        self.assertTrue(by_id["card:cycle:cycle-staged"]["needs_action"])
        self.assertEqual(
            [row["card_id"] for row in open_cards_for_work_order(cards)],
            ["card:cycle:cycle-staged", "card:cycle:cycle-rec"],
        )
        self.assertFalse(cards[-1]["needs_action"])

    def test_recommendation_level_resolution_ends_an_unstaged_card(self):
        for to_state in ("expired", "rejected"):
            with self.subTest(to_state=to_state):
                cards = build_decision_cards([
                    cycle_receipt("a", status="recommended"),
                    lifecycle("a", to_state, instruction_id=None,
                              at="2026-10-01T12:00:00Z"),
                ])
                card = card_by_id(cards, "card:cycle:a")
                self.assertFalse(card["needs_action"])
                self.assertFalse(card["is_open"])
                self.assertEqual(card["recommendation_state"], to_state)
                self.assertEqual(card["closed_at"], "2026-10-01T12:00:00+00:00")
                self.assertEqual(open_cards_for_work_order(cards), [])

    def test_reaffirmation_after_resolution_re_arms_the_card(self):
        records = [
            cycle_receipt("a", status="recommended", opportunity_id="opp"),
            opportunity_event("a", "opp"),
            lifecycle("a", "expired", instruction_id=None,
                      at="2026-10-01T12:00:00Z"),
            cycle_receipt("b", status="recommended", opportunity_id="opp",
                          at="2026-10-02T10:00:00Z"),
            opportunity_event("b", "opp"),
        ]
        [card] = build_decision_cards(records)
        self.assertEqual(card["decision_count"], 2)
        self.assertTrue(card["needs_action"])
        self.assertTrue(card["is_open"])
        self.assertIsNone(card["recommendation_state"])
        self.assertIsNone(card["closed_at"])

    def test_only_the_current_recommendation_resolution_ends_the_card(self):
        for expired, resolved in (("a", False), ("b", True)):
            with self.subTest(expired=expired):
                [card] = build_decision_cards([
                    cycle_receipt("a", status="recommended",
                                  opportunity_id="opp"),
                    opportunity_event("a", "opp"),
                    cycle_receipt("b", status="recommended",
                                  opportunity_id="opp",
                                  at="2026-10-02T10:00:00Z"),
                    opportunity_event("b", "opp"),
                    lifecycle(expired, "expired", instruction_id=None,
                              at="2026-10-02T12:00:00Z"),
                ])
                self.assertEqual(card["card_id"], "card:opportunity:opp")
                self.assertEqual(card["needs_action"], not resolved)
                self.assertEqual(card["is_open"], not resolved)
                self.assertEqual(card["recommendation_state"],
                                 "expired" if resolved else None)


class WeeklyMetricsTests(unittest.TestCase):

    def test_north_star_unavailable_with_no_explicit_acknowledgments(self):
        records = [cycle_receipt("cycle-a")]
        metrics = weekly_decision_card_metrics(records)
        self.assertFalse(metrics["north_star_available"])
        self.assertIsNone(metrics["changed_my_decision_count"])
        self.assertEqual(metrics["explicit_acknowledgments"], 0)

    def test_north_star_counts_only_explicit_changed_my_decision(self):
        records = [cycle_receipt("cycle-a")]
        dispositions = [
            {"card_id": "card:cycle:cycle-a", "disposition": "accepted",
             "changed_my_decision": True, "at": "2026-10-05T00:00:00Z"},
            {"card_id": "card:cycle:cycle-a", "disposition": "accepted",
             "changed_my_decision": False, "at": "2026-10-06T00:00:00Z"},
        ]
        metrics = weekly_decision_card_metrics(
            records, dispositions=dispositions)
        self.assertTrue(metrics["north_star_available"])
        self.assertEqual(metrics["changed_my_decision_count"], 0)
        self.assertEqual(metrics["explicit_acknowledgments"], 1)

    def test_cards_opened_and_closed_counts(self):
        records = [
            cycle_receipt("cycle-a", at="2026-10-01T00:00:00Z"),
            create_event("cycle-a", "ibkr-1"),
            delete_event("cycle-a", "ibkr-1"),
            cycle_receipt("cycle-b", at="2026-10-01T00:00:00Z"),
        ]
        metrics = weekly_decision_card_metrics(records)
        self.assertEqual(metrics["cards_opened"], 2)
        self.assertEqual(metrics["cards_closed"], 1)

    def test_instruction_funnel_counts_unique_transition_events(self):
        records = [
            cycle_receipt("cycle-a"), create_event("cycle-a", "ibkr-1"),
            cycle_receipt("cycle-b"), create_event("cycle-b", "ibkr-2"),
            delete_event("cycle-b", "ibkr-2"),
        ]
        metrics = weekly_decision_card_metrics(records)
        self.assertEqual(metrics["instruction_funnel"]["staged"], 2)
        self.assertEqual(metrics["instruction_funnel"]["deleted"], 1)

    def test_since_window_excludes_older_activity(self):
        records = [
            cycle_receipt("cycle-old", at="2026-09-01T00:00:00Z"),
            cycle_receipt("cycle-new", at="2026-10-20T00:00:00Z"),
        ]
        metrics = weekly_decision_card_metrics(
            records, since="2026-10-01T00:00:00Z")
        self.assertEqual(metrics["cards_opened"], 1)


class RobustnessTests(unittest.TestCase):

    def test_garbage_records_never_raise(self):
        cards = build_decision_cards([
            "not a record", {"record_type": "cycle_receipt"},
            {"record_type": "cycle_receipt", "payload": "not a mapping"},
            None,
        ])
        self.assertEqual(cards, [])

    def test_malformed_lifecycle_event_is_dropped_not_raised(self):
        cards = build_decision_cards([
            cycle_receipt("cycle-a"),
            {
                "record_type": "lifecycle_event",
                "payload": {
                    "recommendation_id": "cycle-a",
                    "to_state": "not_a_real_state",
                    "event_id": "bad",
                },
            },
        ])
        self.assertEqual(
            cards[0]["instruction_lifecycle_state"], "unknown")


class CorrectnessRegressionTests(unittest.TestCase):
    def test_approval_is_not_transmission_or_operator_success(self):
        records = [
            cycle_receipt("a"), create_event("a", "ibkr-1"),
            lifecycle("a", "instruction_created"),
            lifecycle("a", "approved", from_state="instruction_created"),
        ]
        card = build_decision_cards(records)[0]
        self.assertEqual(card["instruction_lifecycle_state"], "staged")
        self.assertEqual(card["operator_disposition"]["disposition"], "unknown")
        metrics = weekly_decision_card_metrics(records)
        self.assertEqual(metrics["instruction_funnel"]["transmitted"], 0)
        self.assertFalse(metrics["north_star_available"])

    def test_all_legs_must_finish_and_each_retains_its_own_state(self):
        for terminal in ("filled", "deleted"):
            with self.subTest(terminal=terminal):
                records = [
                    cycle_receipt("a"), create_event("a", "one"),
                    create_event("a", "two"),
                ]
                records.append(
                    reconciliation("a", instruction_id="one",
                                   execution_state="executed")
                    if terminal == "filled" else delete_event("a", "one"))
                card = build_decision_cards(records)[0]
                self.assertEqual(card["instruction_lifecycle_state"], "partial")
                self.assertEqual(
                    {row["instruction_id"]: row["state"]
                     for row in card["instruction_states"]},
                    {"one": terminal, "two": "staged"})
                self.assertTrue(card["is_open"])
                records.append(delete_event("a", "two"))
                card = build_decision_cards(records)[0]
                self.assertFalse(card["is_open"])
                self.assertEqual(
                    card["instruction_lifecycle_state"],
                    "mixed" if terminal == "filled" else "deleted")

    def test_cycle_level_fill_cannot_fill_both_legs(self):
        records = [
            cycle_receipt("a"), create_event("a", "one"),
            create_event("a", "two"),
            lifecycle("a", "executed", from_state="instruction_created",
                      instruction_id=None),
            reconciliation("a", execution_state="executed", instruction_id=None),
        ]
        card = build_decision_cards(records)[0]
        self.assertTrue(card["is_open"])
        self.assertEqual(card["instruction_lifecycle_state"], "staged")
        self.assertIn("instruction_evidence_missing_exact_id", card["warnings"])
        self.assertEqual(
            weekly_decision_card_metrics(records)["instruction_funnel"]["filled"],
            0)

    def test_saved_deletion_does_not_close_a_submitted_instruction(self):
        records = [
            cycle_receipt("a"), create_event("a", "one"),
            reconciliation("a", instruction_id="one",
                           submission_state="submitted",
                           saved_instruction_deleted=True),
            delete_event("a", "one"),
        ]
        card = build_decision_cards(records)[0]
        self.assertTrue(card["is_open"])
        self.assertEqual(card["instruction_lifecycle_state"], "transmitted")
        self.assertEqual(card["operator_disposition"]["source"], "none")

    def test_later_instruction_is_a_new_open_episode(self):
        records = [
            cycle_receipt("a", opportunity_id="opp"),
            opportunity_event("a", "opp"),
            create_event("a", "one"), delete_event("a", "one"),
            cycle_receipt("b", opportunity_id="opp",
                          at="2026-10-02T10:00:00Z"),
            opportunity_event("b", "opp"),
            create_event("b", "two", at="2026-10-02T10:00:00Z"),
        ]
        cards = build_decision_cards(records)
        self.assertEqual(len(cards), 2)
        self.assertEqual(cards[0]["instruction_ids"], ["two"])
        self.assertTrue(cards[0]["is_open"])
        self.assertFalse(cards[1]["is_open"])
        self.assertNotEqual(cards[0]["card_id"], cards[1]["card_id"])

    def test_only_consistent_instruction_subject_gets_the_decision(self):
        records = [
            cycle_receipt("a"), create_event("a", "one"),
            opportunity_event("a", "opp"),
            opportunity_event("a", "unrelated", instrument="other"),
        ]
        cards = build_decision_cards(records)
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["card_id"], "card:opportunity:opp")
        self.assertEqual(cards[0]["instruction_ids"], ["one"])

    def test_ambiguous_or_unlinked_touches_keep_one_cycle_card(self):
        cases = [
            [opportunity_event("a", "opp")],
            [create_event("a", "one"), opportunity_event("a", "opp"),
             opportunity_event("a", "other-episode")],
            [decision_stage("a", opportunity_id="opp"),
             create_event("a", "one", instruction={"instrument": "other"}),
             opportunity_event("a", "opp")],
        ]
        for evidence in cases:
            with self.subTest(evidence=evidence):
                cards = build_decision_cards([cycle_receipt("a"), *evidence])
                self.assertEqual(len(cards), 1)
                self.assertEqual(cards[0]["card_id"], "card:cycle:a")
                self.assertIn("subject_link_unresolved:a", cards[0]["warnings"])

    def test_full_identity_disambiguates_same_instrument(self):
        identity = {
            "instrument": "hood", "instrument_type": "equity",
            "strategy_family": "event", "direction": "long",
            "thesis_key": "first",
        }
        first = opportunity_event("a", "first")
        first["payload"]["identity"] = identity
        second = opportunity_event("a", "second")
        second["payload"]["identity"] = {**identity, "thesis_key": "second"}
        cards = build_decision_cards([
            cycle_receipt("a"), decision_stage("a", identity=identity),
            first, second,
        ])
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["card_id"], "card:opportunity:first")

    def test_forecast_link_selects_one_subject_without_ticker_guessing(self):
        cards = build_decision_cards([
            cycle_receipt("a"), opportunity_event("a", "opp"),
            opportunity_event("a", "other"),
            {"record_type": "forecast_registered",
             "payload": {"forecast_id": "f", "opportunity_id": "opp"}},
            decision_stage("a", forecast_ids=["f"]),
        ])
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["card_id"], "card:opportunity:opp")

    def test_old_ticker_identity_is_not_a_new_decision_subject_link(self):
        cards = build_decision_cards([
            cycle_receipt("a", opportunity_id="opp"),
            opportunity_event("a", "opp"), create_event("a", "one"),
            delete_event("a", "one"),
            cycle_receipt("b"), create_event("b", "two"),
        ])
        self.assertEqual(len(cards), 2)
        self.assertEqual(cards[0]["card_id"], "card:cycle:b")
        self.assertTrue(cards[0]["is_open"])

    def test_conflicting_forecast_subjects_do_not_select_one_trade(self):
        cards = build_decision_cards([
            cycle_receipt("a"), create_event("a", "one"),
            opportunity_event("a", "opp"),
            opportunity_event("a", "other", instrument="other"),
            *({"record_type": "forecast_registered",
               "payload": {"forecast_id": name, "opportunity_id": subject}}
              for name, subject in (("f1", "opp"), ("f2", "other"))),
            decision_stage("a", forecast_ids=["f1", "f2"]),
        ])
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["card_id"], "card:cycle:a")

    def test_reconciliation_counts_submission_and_fill_as_distinct_events(self):
        records = [
            cycle_receipt("a"), create_event("a", "one"),
            reconciliation("a", instruction_id="one", execution_state="executed",
                           submission_state="submitted"),
        ]
        metrics = weekly_decision_card_metrics(records)
        self.assertEqual(metrics["instruction_funnel"]["transmitted"], 1)
        self.assertEqual(metrics["instruction_funnel"]["filled"], 1)

    def test_observed_partial_execution_cannot_close_a_leg(self):
        row = reconciliation("a", instruction_id="one",
                             execution_state="executed",
                             submission_state="submitted")
        row["payload"]["matching_trades"] = [
            {"trade_time": "2026-10-25T00:00:00Z", "quantity": 1}]
        records = [cycle_receipt("a"), create_event("a", "one"), row]
        card = build_decision_cards(records)[0]
        self.assertTrue(card["is_open"])
        self.assertEqual(card["instruction_lifecycle_state"], "partial")
        self.assertEqual(
            weekly_decision_card_metrics(records)["instruction_funnel"]["filled"],
            0)

    def test_full_fill_uses_last_execution_time_not_first(self):
        row = reconciliation("a", instruction_id="one", execution_state="executed")
        row["payload"]["matching_trades"] = [
            {"trade_time": "2026-10-01T00:00:00Z", "quantity": 1},
            {"trade_time": "2026-10-25T00:00:00Z", "quantity": 1},
        ]
        records = [cycle_receipt("a"), create_event("a", "one"), row]
        metrics = weekly_decision_card_metrics(
            records, since="2026-10-24T00:00:00Z")
        self.assertEqual(metrics["cards_closed"], 1)
        self.assertEqual(metrics["instruction_funnel"]["filled"], 1)

    def test_duplicate_or_unquantified_trades_cannot_prove_full_fill(self):
        for trades in (
            [{"trade_time": "2026-10-25T00:00:00Z", "quantity": 1}] * 2,
            [{"trade_time": "2026-10-25T00:00:00Z"}],
            [{"trade_id": "same", "trade_time": at, "quantity": 1}
             for at in ("2026-10-24T00:00:00Z", "2026-10-25T00:00:00Z")],
        ):
            row = reconciliation("a", instruction_id="one", execution_state="executed")
            row["payload"]["matching_trades"] = trades
            card = build_decision_cards(
                [cycle_receipt("a"), create_event("a", "one"), row])[0]
            self.assertTrue(card["is_open"])

    def test_recovery_observation_does_not_retime_original_creation(self):
        event = create_event("recovery", "one", at="2026-10-25T00:00:00Z")
        event["payload"].update({
            "operation": "recovered_create", "recovered_from_cycle": "original",
            "instruction": {"instrument": "sample",
                            "creation_time": "2026-10-01T00:00:00Z"},
        })
        metrics = weekly_decision_card_metrics([
            cycle_receipt("original"), cycle_receipt("recovery"), event,
        ], since="2026-10-24T00:00:00Z")
        self.assertEqual(metrics["instruction_funnel"]["staged"], 0)

    def test_malformed_exact_lifecycle_reference_stays_unknown_not_closed(self):
        event = lifecycle("a", "not_a_state", instruction_id="one")
        cards = build_decision_cards([cycle_receipt("a"), event])
        self.assertEqual(cards[0]["instruction_lifecycle_state"], "unknown")
        self.assertTrue(cards[0]["is_open"])

    def test_reaffirmation_does_not_move_old_events_into_the_week(self):
        records = [
            cycle_receipt("a", opportunity_id="opp"),
            opportunity_event("a", "opp"), create_event("a", "one"),
            reconciliation("a", instruction_id="one", execution_state="executed"),
            cycle_receipt("b", opportunity_id="opp",
                          at="2026-10-26T00:00:00Z"),
            opportunity_event("b", "opp"),
        ]
        metrics = weekly_decision_card_metrics(
            records, since="2026-10-25T00:00:00Z")
        self.assertEqual(metrics["cards_closed"], 0)
        self.assertEqual(metrics["instruction_funnel"]["filled"], 0)

    def test_event_times_compare_utc_instants_and_duplicate_evidence_once(self):
        event = create_event("a", "one", at="2026-10-24T20:30:00-04:00")
        records = [
            cycle_receipt("a", at="2026-10-01T00:00:00Z"), event, event,
            delete_event("a", "one", at="2026-10-25T00:15:00+01:00"),
        ]
        metrics = weekly_decision_card_metrics(
            records, since="2026-10-25T00:00:00Z")
        self.assertEqual(metrics["instruction_funnel"]["staged"], 1)
        self.assertEqual(metrics["instruction_funnel"]["deleted"], 0)
        self.assertEqual(metrics["cards_closed"], 0)

    def test_unknown_or_non_boolean_acknowledgments_do_not_establish_north_star(self):
        for changed in (None, "yes", True):
            row = {
                "card_id": "card:cycle:unknown" if changed is True else "card:cycle:a",
                "disposition": "accepted", "changed_my_decision": changed,
                "at": "2026-10-25T00:00:00Z",
            }
            metrics = weekly_decision_card_metrics(
                [cycle_receipt("a")], dispositions=[row, row])
            self.assertFalse(metrics["north_star_available"])
            self.assertIsNone(metrics["changed_my_decision_count"])

    def test_acknowledgment_updates_count_one_episode(self):
        row = {
            "card_id": "card:cycle:a", "disposition": "accepted",
            "changed_my_decision": True, "at": "2026-10-25T00:00:00Z",
        }
        metrics = weekly_decision_card_metrics(
            [cycle_receipt("a")], dispositions=[row, row, row])
        self.assertEqual(metrics["explicit_acknowledgments"], 1)
        self.assertEqual(metrics["changed_my_decision_count"], 1)

    def test_dispositions_reject_missing_invalid_and_naive_times(self):
        for at in (None, "", "bad", "2026-10-25", "2026-10-25T00:00:00"):
            rows, warnings = parse_dispositions(json.dumps({
                "card_id": "card:cycle:a", "disposition": "accepted", "at": at,
            }))
            self.assertEqual(rows, [])
            self.assertIn("invalid_at", warnings[0])

    def test_read_permission_and_encoding_errors_remain_visible(self):
        for error in (PermissionError("denied"),
                      UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid")):
            with patch.object(Path, "read_text", side_effect=error):
                rows, warnings = load_dispositions("operator/dispositions.jsonl")
            self.assertEqual(rows, [])
            self.assertEqual(len(warnings), 1)
            self.assertIn(type(error).__name__, warnings[0])

    def test_feedback_byte_cap_includes_full_nested_card_and_non_ascii(self):
        records = [
            cycle_receipt("a", change_conditions=[
                {"condition": "\u6f22" * 50_000, "detail": "x" * 50_000}]),
            cycle_receipt("b"),
        ]
        summary = summarise(records)
        self.assertLessEqual(
            len(json.dumps(summary, indent=2).encode("utf-8")),
            getattr(decision_cards, "MAX_FEEDBACK_BYTES", 32 * 1024))
        self.assertEqual(summary["count"], 2)
        self.assertEqual(summary["not_shown"], 1)


QWK_SELL = {
    "id": "101", "side": "SELL", "contract_id": 938803586,
    "contract_id_ex": "938803586@EUREX", "limit_price": 7.85, "quantity": 1,
    "order_type": "LIMIT", "tif": "DAY", "symbol": "QWK",
    "creation_time": "2026-10-26T14:27:47.763Z",
    "expiration": "2026-11-02T14:27:47.763Z", "is_new": True,
}
QWK_BUY = {
    **QWK_SELL, "id": "100", "side": "BUY", "contract_id": 536354950,
    "contract_id_ex": "536354950@EUREX", "limit_price": 6.75,
    "creation_time": "2026-10-26T14:27:43.753Z",
    "expiration": "2026-11-02T14:27:43.753Z",
}
QWK_CARD = "card:saved-instruction:QWK:2026-10-26T14:27:43.753Z"


def accepted_read(cycle_id, rows, *, as_of, snapshot=None):
    """An accepted cycle: its portfolio stage (the IBKR saved-instruction
    read), then the cycle_receipt that accepted it."""
    snapshot = ({"as_of": as_of, "order_instructions": rows}
                if snapshot is None else snapshot)
    return [
        {"record_type": "cycle_stage",
         "payload": {"cycle_id": cycle_id, "stage_id": "portfolio",
                     "output": {"snapshot": snapshot}}},
        cycle_receipt(cycle_id, at=as_of),
    ]


def leg_create(cycle_id, row, *, at="2026-10-26T18:00:00Z", **changes):
    terms = {field: row[field] for field in (
        "symbol", "side", "quantity", "contract_id_ex", "creation_time")}
    return create_event(cycle_id, row["id"], instruction={**terms, **changes},
                        at=at)


def saved_cards(cards):
    return [card for card in cards if card["card_kind"] == "saved_instruction"]


class SavedInstructionCardTests(unittest.TestCase):

    def test_roll_legs_saved_seconds_apart_are_one_action_card(self):
        records = [
            *accepted_read("c1", [QWK_SELL, QWK_BUY],
                           as_of="2026-10-26T16:08:22.399Z"),
            *accepted_read("c2", [QWK_SELL, QWK_BUY],
                           as_of="2026-10-26T17:07:20Z"),
        ]
        cards = build_decision_cards(records)
        [card] = saved_cards(cards)
        self.assertEqual(card["card_id"], QWK_CARD)
        self.assertEqual(card["instruction_ids"], ["100", "101"])
        self.assertEqual(card["instruction_lifecycle_state"], "staged")
        self.assertTrue(card["is_open"])
        self.assertTrue(card["needs_action"])
        self.assertIsNone(card["status"])
        self.assertEqual(card["subject"], "QWK")
        self.assertEqual(
            (card["first_cycle_id"], card["latest_cycle_id"]), ("c1", "c2"))
        self.assertEqual(
            card["next_trigger"],
            "Reconcile before 2026-11-02T14:27:43.753Z: if these are the legs "
            "of a roll, the roll run replaces them with one combo (create and "
            "verify it first, then delete the legs), otherwise reconcile each "
            "one; never transmit roll legs separately.")
        self.assertIn("instruction_without_accepted_create", card["warnings"])
        # Needs-action cards lead, ahead of the open research-only cycles.
        self.assertEqual(cards[0]["card_id"], QWK_CARD)
        self.assertEqual(open_cards_for_work_order(cards), [
            {"card_id": QWK_CARD, "card_kind": "saved_instruction",
             "subject": "QWK", "status": None,
             "next_trigger": card["next_trigger"],
             "view_comparison": card["view_comparison"]}])
        metrics = weekly_decision_card_metrics(
            records, since="2026-10-26T16:00:00Z")
        self.assertEqual(metrics["instruction_funnel"]["staged"], 2)

    def test_distant_or_separately_first_read_legs_are_separate_cards(self):
        distant_buy = {**QWK_BUY, "creation_time": "2026-10-26T14:17:47.763Z"}
        cases = {
            "ten_minutes_apart": accepted_read(
                "c1", [QWK_SELL, distant_buy], as_of="2026-10-26T16:00:00Z"),
            "first_read_apart": [
                *accepted_read("c1", [QWK_SELL], as_of="2026-10-26T16:00:00Z"),
                *accepted_read("c2", [QWK_SELL, QWK_BUY],
                               as_of="2026-10-26T17:00:00Z"),
            ],
        }
        expected = {
            "ten_minutes_apart": [
                "card:saved-instruction:QWK:2026-10-26T14:17:47.763Z",
                "card:saved-instruction:QWK:2026-10-26T14:27:47.763Z"],
            "first_read_apart": [
                QWK_CARD,
                "card:saved-instruction:QWK:2026-10-26T14:27:47.763Z"],
        }
        for name, records in cases.items():
            with self.subTest(name):
                cards = saved_cards(build_decision_cards(records))
                self.assertEqual(
                    sorted(card["card_id"] for card in cards), expected[name])
                self.assertTrue(all(
                    len(card["instruction_ids"]) == 1 for card in cards))

    def test_absence_before_expiry_needs_action_until_expiry_then_closes(self):
        records = [
            *accepted_read("c1", [QWK_SELL], as_of="2026-10-26T16:00:00Z"),
            *accepted_read("c2", [], as_of="2026-10-27T10:00:00Z"),
        ]
        [card] = saved_cards(build_decision_cards(records))
        self.assertEqual(card["instruction_lifecycle_state"],
                         "absent_from_listing")
        [leg] = card["instruction_states"]
        self.assertEqual(
            (leg["first_absent_at"], leg["first_absent_cycle_id"]),
            ("2026-10-27T10:00:00+00:00", "c2"))
        self.assertTrue(card["is_open"])
        self.assertTrue(card["needs_action"])
        self.assertIn("saved_instruction_absent_requires_reconciliation",
                      card["warnings"])
        records += accepted_read("c3", [], as_of="2026-11-03T10:00:00Z")
        [card] = saved_cards(build_decision_cards(records))
        self.assertEqual(card["instruction_lifecycle_state"],
                         "absent_from_listing")
        self.assertEqual(
            card["instruction_states"][0]["first_absent_cycle_id"], "c2")
        self.assertFalse(card["is_open"])
        self.assertFalse(card["needs_action"])
        self.assertIsNone(card["closed_at"])
        self.assertIn("saved_instruction_absent_after_expiration_unverified",
                      card["warnings"])

    def test_first_absence_after_expiry_closes_unverified(self):
        [card] = saved_cards(build_decision_cards([
            *accepted_read("c1", [QWK_SELL], as_of="2026-10-26T16:00:00Z"),
            *accepted_read("c2", [], as_of="2026-11-03T10:00:00Z"),
        ]))
        self.assertEqual(card["instruction_lifecycle_state"],
                         "absent_from_listing")
        self.assertFalse(card["is_open"])
        self.assertFalse(card["needs_action"])
        self.assertIsNone(card["closed_at"])
        self.assertEqual(card["warnings"], [
            "instruction_without_accepted_create",
            "saved_instruction_absent_after_expiration_unverified"])

    def test_a_still_listed_leg_keeps_the_card_open(self):
        [card] = saved_cards(build_decision_cards([
            *accepted_read("c1", [QWK_SELL, QWK_BUY],
                           as_of="2026-10-26T16:00:00Z"),
            *accepted_read("c2", [QWK_SELL], as_of="2026-11-03T10:00:00Z"),
        ]))
        self.assertEqual(
            {row["instruction_id"]: row["state"]
             for row in card["instruction_states"]},
            {"100": "absent_from_listing", "101": "staged"})
        self.assertEqual(card["instruction_lifecycle_state"], "partial")
        self.assertTrue(card["is_open"])
        self.assertTrue(card["needs_action"])

    def test_later_verified_create_links_without_duplicate_action(self):
        records = [
            *accepted_read("c1", [QWK_SELL, QWK_BUY],
                           as_of="2026-10-26T16:00:00Z"),
            cycle_receipt("c2", status="recommended",
                          at="2026-10-26T18:00:00Z"),
            leg_create("c2", QWK_SELL), leg_create("c2", QWK_BUY),
            *accepted_read("c3", [QWK_SELL, QWK_BUY],
                           as_of="2026-10-26T19:00:00Z"),
        ]
        disposition = {"card_id": QWK_CARD, "disposition": "deferred",
                       "changed_my_decision": False,
                       "at": "2026-10-26T20:00:00Z"}
        cards = build_decision_cards(records, dispositions=[disposition])
        [saved] = saved_cards(cards)
        self.assertEqual(saved["card_id"], QWK_CARD)
        self.assertEqual(saved["linked_card_id"], "card:cycle:c2")
        self.assertFalse(saved["needs_action"])
        self.assertIn("linked_to_decision_card", saved["warnings"])
        self.assertEqual(
            saved["operator_disposition"]["source"], "operator_explicit")
        decision = card_by_id(cards, "card:cycle:c2")
        self.assertEqual(decision["instruction_ids"], ["101", "100"])
        self.assertEqual(
            [row["card_id"] for row in open_cards_for_work_order(cards)],
            ["card:cycle:c2"])
        metrics = weekly_decision_card_metrics(records)
        self.assertEqual(metrics["instruction_funnel"]["staged"], 2)

    def test_same_id_with_other_creation_time_or_terms_is_not_linked(self):
        for changes in ({"creation_time": "2026-10-26T14:30:00.000Z"},
                        {"side": "BUY"}):
            with self.subTest(changes=changes):
                [card] = saved_cards(build_decision_cards([
                    *accepted_read("c1", [QWK_SELL],
                                   as_of="2026-10-26T16:00:00Z"),
                    cycle_receipt("c2", at="2026-10-26T18:00:00Z"),
                    leg_create("c2", QWK_SELL, **changes),
                ]))
                self.assertIsNone(card["linked_card_id"])
                self.assertTrue(card["needs_action"])

    def test_saved_card_ids_survive_every_journal_prefix(self):
        records = [
            *accepted_read("c1", [QWK_SELL, QWK_BUY],
                           as_of="2026-10-26T16:00:00Z"),
            cycle_receipt("c2", at="2026-10-26T18:00:00Z"),
            leg_create("c2", QWK_SELL),
            *accepted_read("c3", [QWK_SELL], as_of="2026-10-26T19:00:00Z"),
            *accepted_read("c4", [], as_of="2026-10-27T19:00:00Z"),
        ]
        full = {card["card_id"] for card in saved_cards(
            build_decision_cards(records))}
        self.assertEqual(full, {QWK_CARD})
        seen: set[str] = set()
        for end in range(len(records) + 1):
            ids = {card["card_id"] for card in saved_cards(
                build_decision_cards(records[:end]))}
            self.assertLessEqual(seen, ids)
            self.assertLessEqual(ids, full)
            seen = ids

    def test_reads_without_an_instruction_list_are_not_observations(self):
        no_list = {"as_of": "2026-10-26T17:00:00Z"}
        records = [
            *accepted_read("c1", [QWK_SELL], as_of="2026-10-26T16:00:00Z"),
            *accepted_read("c2", None, as_of="2026-10-26T17:00:00Z",
                           snapshot=no_list),
            *accepted_read("c3", None, as_of="2026-10-26T18:00:00Z",
                           snapshot={**no_list, "order_instructions": "n/a"}),
            cycle_receipt("c4", at="2026-10-26T19:00:00Z"),
            *accepted_read("c5", [{"id": "101", "symbol": "QWK"}],
                           as_of="2026-10-26T20:00:00Z"),
        ]
        [card] = saved_cards(build_decision_cards(records))
        self.assertEqual(card["instruction_lifecycle_state"], "staged")
        self.assertTrue(card["needs_action"])
        self.assertEqual(card["latest_cycle_id"], "c1")


class AbsentFromListingTests(unittest.TestCase):
    """Desk validation round 2, X1: an instruction gone from every later
    accepted read is absent_from_listing with its first absent read, never
    deleted, transmitted or filled without that evidence."""

    def staged_by_c1(self):
        return [
            cycle_receipt("c1", status="recommended",
                          at="2026-10-26T15:00:00Z"),
            leg_create("c1", QWK_SELL, at="2026-10-26T14:28:00Z"),
            *accepted_read("c1", [QWK_SELL], as_of="2026-10-26T15:00:00Z"),
        ]

    def leg(self, records):
        card = card_by_id(build_decision_cards(records), "card:cycle:c1")
        [leg] = card["instruction_states"]
        return card, leg

    def test_a_verified_create_missing_from_later_reads(self):
        card, leg = self.leg(self.staged_by_c1())
        self.assertEqual(leg["state"], "staged")
        self.assertNotIn("first_absent_at", leg)
        records = [
            *self.staged_by_c1(),
            *accepted_read("c2", [QWK_BUY], as_of="2026-10-27T17:19:57Z"),
            *accepted_read("c3", [], as_of="2026-10-27T18:00:00Z"),
        ]
        card, leg = self.leg(records)
        self.assertEqual(card["instruction_lifecycle_state"],
                         "absent_from_listing")
        self.assertEqual(
            (leg["first_absent_at"], leg["first_absent_cycle_id"]),
            ("2026-10-27T17:19:57+00:00", "c2"))
        self.assertTrue(card["is_open"])
        self.assertTrue(card["needs_action"])
        self.assertIsNone(card["inferred_disposition"])

    def test_listed_again_is_staged_and_evidence_outranks_absence(self):
        relisted = [
            *self.staged_by_c1(),
            *accepted_read("c2", [], as_of="2026-10-27T10:00:00Z"),
            *accepted_read("c3", [QWK_SELL], as_of="2026-10-27T11:00:00Z"),
        ]
        self.assertEqual(self.leg(relisted)[1]["state"], "staged")
        deleted = [
            *self.staged_by_c1(), delete_event("c1", "101"),
            *accepted_read("c2", [], as_of="2026-10-27T10:00:00Z"),
        ]
        card, leg = self.leg(deleted)
        self.assertEqual(leg["state"], "deleted")
        self.assertNotIn("first_absent_at", leg)

    def test_reads_without_the_creation_time_or_before_it_are_not_absence(self):
        same_id_no_time = {key: value for key, value in QWK_SELL.items()
                           if key != "creation_time"}
        for name, rows, as_of in (
            ("no_creation_time", [same_id_no_time], "2026-10-27T10:00:00Z"),
            ("observed_before_creation", [], "2026-10-26T12:00:00Z"),
        ):
            with self.subTest(name):
                _card, leg = self.leg([
                    *self.staged_by_c1(),
                    *accepted_read("c2", rows, as_of=as_of),
                ])
                self.assertEqual(leg["state"], "staged")

    def test_a_saved_row_missed_only_by_a_read_before_its_creation(self):
        # Review repro: c1 lists QWK 101 (created 14:27) at 16:00, then an
        # out-of-order accepted cycle observed at 12:00 has an empty read.
        [card] = saved_cards(build_decision_cards([
            *accepted_read("c1", [QWK_SELL], as_of="2026-10-26T16:00:00Z"),
            *accepted_read("c0", [], as_of="2026-10-26T12:00:00Z"),
        ]))
        [leg] = card["instruction_states"]
        self.assertEqual(leg["state"], "unknown")
        self.assertNotIn("first_absent_at", leg)
        self.assertNotIn("first_absent_cycle_id", leg)

    def test_feedback_explains_the_state(self):
        summary = summarise([
            *accepted_read("c1", [QWK_SELL], as_of="2026-10-26T16:00:00Z"),
            *accepted_read("c2", [], as_of="2026-10-27T10:00:00Z"),
        ])
        self.assertIn("absent_from_listing", summary["what_this_means"])
        # R8 (#416): host-task.md INSTRUCTION FOLLOW-UP points here for
        # the rows it records and the roll-leg replacement.
        for part in ("'get account orders'", "without order_id",
                     "without trade_id", "Roll legs saved as separate"):
            self.assertIn(part, summary["what_this_means"])
        # R8 (#416): host-task.md points here for every flag a SELL card
        # can carry and what it asks of the next run.
        from .call_coverage import SHORT_FLAG
        from .put_cash_coverage_cutover import (
            RIGHT_UNKNOWN_FLAG, TRANSMIT_FLAG)
        for part in (TRANSMIT_FLAG, SHORT_FLAG, RIGHT_UNKNOWN_FLAG,
                     "cash coverage: covered per Mac check",
                     "withdrawn in your next run (B7)"):
            self.assertIn(part, summary["what_this_means"])
        # host-task.md ROLL FORMAT points here for the roll's shape; the
        # description shown is the one the Mac reads legs from.
        from .decision_rules import instruction_legs
        for part in ("legs [BUY_TO_CLOSE leg, SELL_TO_OPEN leg]",
                     "decision.ibkr_instruction_id is the combo's id",
                     "one combo in TWS",
                     "<SYM> roll: BUY TO CLOSE <expiry> <strike> <right> / "
                     "SELL TO OPEN <expiry> <strike> <right>"):
            self.assertIn(part, summary["what_this_means"])
        self.assertEqual(
            [(leg["side"], leg["role"]) for leg in instruction_legs({
                "contract_description": "QWK roll: BUY TO CLOSE 20261120 "
                "60 Put / SELL TO OPEN 20270618 56 Put"})],
            [("BUY", "close"), ("SELL", "open")])
        self.assertEqual(
            summary["cards"][0]["instruction_lifecycle_state"],
            "absent_from_listing")


class InstructionIdReuseTests(unittest.TestCase):

    def test_reused_id_after_deletion_is_a_new_open_epoch(self):
        september = [
            cycle_receipt("sept", status="recommended",
                          at="2026-09-17T00:10:00Z"),
            {"record_type": "order_instruction_event", "payload": {
                "cycle_id": "recovery", "operation": "recovered_create",
                "verified_present": True, "instruction_id": "102",
                "recovered_from_cycle": "sept",
                "instruction": {"symbol": "QZJ", "side": "BUY",
                                "creation_time": "2026-09-17T00:03:56.713Z"},
                "at": "2026-09-17T10:07:00Z"}},
            lifecycle("sept", "deleted", instruction_id="102",
                      at="2026-09-17T18:50:30Z"),
            reconciliation("sept", status="deleted_saved_only",
                           saved_instruction_deleted=True,
                           instruction_id="102", at="2026-09-18T05:54:52Z"),
        ]
        for instruction in (
                {"symbol": "QWK", "creation_time": "2026-10-27T09:59:00Z"},
                {"symbol": "QWK"}):
            with self.subTest(instruction=instruction):
                records = [
                    *september,
                    cycle_receipt("oct", status="recommended",
                                  at="2026-10-27T10:00:00Z"),
                    create_event("oct", "102", instruction=instruction,
                                 at="2026-10-27T10:00:00Z"),
                    lifecycle("oct", "instruction_created",
                              instruction_id="102", at="2026-10-27T10:00:00Z"),
                ]
                cards = build_decision_cards(records)
                old = card_by_id(cards, "card:cycle:sept")
                self.assertEqual(old["instruction_lifecycle_state"], "deleted")
                self.assertFalse(old["is_open"])
                self.assertEqual(old["instruction_states"], [{
                    "instruction_id": "102", "state": "deleted",
                    "creation_time": "2026-09-17T00:03:56.713Z"}])
                new = card_by_id(cards, "card:cycle:oct")
                self.assertEqual(new["instruction_ids"], ["102"])
                self.assertEqual(new["instruction_lifecycle_state"], "staged")
                self.assertTrue(new["is_open"])
                self.assertTrue(new["needs_action"])
                funnel = weekly_decision_card_metrics(
                    records)["instruction_funnel"]
                self.assertEqual((funnel["staged"], funnel["deleted"]), (2, 1))

    def test_legacy_epoch_evidence_stays_with_its_cycle_after_id_reuse(self):
        later_evidence = {
            "deleted": reconciliation(
                "sept", status="deleted_saved_only",
                saved_instruction_deleted=True, instruction_id="102",
                at="2026-10-26T11:00:00Z"),
            "filled": lifecycle(
                "sept", "executed", from_state="instruction_created",
                instruction_id="102", at="2026-10-26T11:00:00Z"),
        }
        for sept_state, evidence in later_evidence.items():
            with self.subTest(sept_state=sept_state):
                cards = build_decision_cards([
                    cycle_receipt("sept", status="recommended",
                                  at="2026-09-17T00:10:00Z"),
                    lifecycle("sept", "instruction_created",
                              instruction_id="102", at="2026-09-17T00:10:00Z"),
                    cycle_receipt("oct", status="recommended",
                                  at="2026-10-26T10:00:00Z"),
                    create_event("oct", "102", instruction={
                        "symbol": "QWK",
                        "creation_time": "2026-10-26T09:59:00Z"},
                        at="2026-10-26T10:00:00Z"),
                    evidence,
                ])
                new = card_by_id(cards, "card:cycle:oct")
                self.assertEqual(new["instruction_lifecycle_state"], "staged")
                self.assertTrue(new["is_open"])
                self.assertTrue(new["needs_action"])
                old = card_by_id(cards, "card:cycle:sept")
                self.assertEqual(
                    [row["state"] for row in old["instruction_states"]],
                    [sept_state])
                self.assertFalse(old["is_open"])


def recovered_create(writer, instruction_id, *, recovered_from, symbol,
                     creation_time, at="2026-09-17T10:07:00Z"):
    return {"record_type": "order_instruction_event", "payload": {
        "cycle_id": writer, "operation": "recovered_create",
        "verified_present": True, "instruction_id": instruction_id,
        "recovered_from_cycle": recovered_from,
        "instruction": {"symbol": symbol, "side": "BUY",
                        "creation_time": creation_time},
        "at": at}}


class StagedEpochCardLegTests(unittest.TestCase):
    """Every staged epoch decision_cards.staged_instructions reports is a leg
    of some card, so Flex fills and follow-ups always have a card to land on
    (desk validation L5)."""

    def assert_every_staged_epoch_has_a_leg(self, records):
        cards = build_decision_cards(records)
        legs = {
            (row["instruction_id"],
             decision_cards._aware(row.get("creation_time")))
            for card in cards for row in card["instruction_states"]
        }
        staged = decision_cards.staged_instructions(records)
        self.assertTrue(staged)
        for epoch in staged:
            self.assertIn(
                (epoch["instruction_id"], epoch["creation_time"]), legs)
        return cards

    def refused_run_recovery(self):
        # The refused run never got a receipt; a later accepted run recovered
        # its verified create, and the deletion evidence names the refused run.
        return [
            cycle_receipt("recovery", at="2026-09-17T10:15:36Z"),
            recovered_create("recovery", "102", recovered_from="refused",
                             symbol="QZJ",
                             creation_time="2026-09-17T00:03:56.713Z"),
            lifecycle("refused", "deleted", from_state="instruction_created",
                      instruction_id="102", at="2026-09-17T18:50:30Z"),
            reconciliation("refused", status="deleted_saved_only",
                           saved_instruction_deleted=True,
                           instruction_id="102", at="2026-09-18T05:54:52Z"),
        ]

    def test_recovered_create_of_refused_run_joins_the_recovery_card(self):
        cards = self.assert_every_staged_epoch_has_a_leg(
            self.refused_run_recovery())
        [card] = cards
        self.assertEqual(card["card_id"], "card:cycle:recovery")
        self.assertEqual(card["instruction_states"], [{
            "instruction_id": "102", "state": "deleted",
            "creation_time": "2026-09-17T00:03:56.713Z"}])
        self.assertFalse(card["is_open"])

    def test_recovered_create_of_accepted_run_stays_on_that_run_card(self):
        records = [cycle_receipt("refused", at="2026-09-17T00:10:00Z"),
                   *self.refused_run_recovery()]
        cards = self.assert_every_staged_epoch_has_a_leg(records)
        self.assertEqual(
            card_by_id(cards, "card:cycle:refused")["instruction_ids"],
            ["102"])
        self.assertEqual(
            card_by_id(cards, "card:cycle:recovery")["instruction_ids"], [])

    def test_create_without_any_accepted_cycle_gets_an_orphan_card(self):
        records = [
            cycle_receipt("unrelated", at="2026-10-26T09:00:00Z"),
            recovered_create("ghost", "7", recovered_from="refused",
                             symbol="QXX",
                             creation_time="2026-10-26T10:00:00Z"),
        ]
        cards = self.assert_every_staged_epoch_has_a_leg(records)
        orphan = card_by_id(
            cards, "card:saved-instruction:QXX:2026-10-26T10:00:00Z")
        self.assertEqual(orphan["card_kind"], "saved_instruction")
        self.assertEqual(orphan["instruction_lifecycle_state"], "staged")
        self.assertTrue(orphan["needs_action"])
        self.assertEqual(orphan["first_cycle_id"], "ghost")
        self.assertEqual(
            orphan["warnings"], ["instruction_without_accepted_cycle"])
        self.assertEqual(cards[0]["card_id"], orphan["card_id"])
        self.assertEqual(
            card_by_id(cards, "card:cycle:unrelated")["instruction_ids"], [])

    def test_saved_reads_and_linked_creates_keep_every_leg(self):
        for records in (
            accepted_read("c1", [QWK_SELL, QWK_BUY],
                          as_of="2026-10-26T16:08:22.399Z"),
            [*accepted_read("c1", [QWK_SELL, QWK_BUY],
                            as_of="2026-10-26T16:08:22.399Z"),
             cycle_receipt("c2", at="2026-10-26T18:00:00Z"),
             leg_create("c2", QWK_SELL), leg_create("c2", QWK_BUY)],
        ):
            with self.subTest(records=len(records)):
                self.assert_every_staged_epoch_has_a_leg(records)


class SavedInstructionLifecycleTests(unittest.TestCase):

    def legs(self, cards):
        [card] = [card for card in saved_cards(cards)
                  if card["card_id"] == QWK_CARD]
        return card, {row["instruction_id"]: row["state"]
                      for row in card["instruction_states"]}

    def test_verified_deletes_close_the_saved_card(self):
        records = [
            *accepted_read("c1", [QWK_SELL, QWK_BUY],
                           as_of="2026-10-26T16:00:00Z"),
            *accepted_read("d", [], as_of="2026-10-27T09:00:00Z"),
            delete_event("d", "100", at="2026-10-27T09:00:00Z"),
            delete_event("d", "101", at="2026-10-27T09:00:01Z"),
        ]
        cards = build_decision_cards(records)
        card, legs = self.legs(cards)
        self.assertEqual(legs, {"100": "deleted", "101": "deleted"})
        self.assertEqual(card["instruction_lifecycle_state"], "deleted")
        self.assertFalse(card["is_open"])
        self.assertFalse(card["needs_action"])
        self.assertEqual(card["closed_at"], "2026-10-27T09:00:01+00:00")
        funnel = weekly_decision_card_metrics(records)["instruction_funnel"]
        self.assertEqual((funnel["staged"], funnel["deleted"]), (2, 2))

    def test_lifecycle_updates_mark_transmitted_and_filled_legs(self):
        records = [
            *accepted_read("c1", [QWK_SELL, QWK_BUY],
                           as_of="2026-10-26T16:00:00Z"),
            *accepted_read("d", [], as_of="2026-10-27T10:00:00Z"),
            lifecycle("d", "submitted", from_state="instruction_created",
                      instruction_id="100", at="2026-10-27T10:05:00Z"),
            lifecycle("d", "executed", from_state="submitted",
                      instruction_id="101", at="2026-10-27T10:06:00Z"),
        ]
        cards = build_decision_cards(records)
        card, legs = self.legs(cards)
        self.assertEqual(legs, {"100": "transmitted", "101": "filled"})
        self.assertTrue(card["is_open"])
        self.assertFalse(card["needs_action"])
        self.assertEqual(card_by_id(cards, "card:cycle:d")["instruction_ids"],
                         [])
        funnel = weekly_decision_card_metrics(records)["instruction_funnel"]
        self.assertEqual((funnel["transmitted"], funnel["filled"]), (1, 1))
        records += accepted_read("e", [], as_of="2026-11-03T10:00:00Z")
        card, legs = self.legs(build_decision_cards(records))
        self.assertEqual(legs, {"100": "transmitted", "101": "filled"})
        self.assertFalse(card["is_open"])
        self.assertFalse(card["needs_action"])
        self.assertIsNone(card["closed_at"])

    def test_evidence_older_than_the_saved_row_never_applies(self):
        # Recorded before the row's first read (no event time to compare),
        # then a late record whose event time predates the row's creation.
        records = [
            cycle_receipt("sept", status="recommended",
                          at="2026-09-17T00:10:00Z"),
            lifecycle("sept", "deleted", from_state="instruction_created",
                      instruction_id="100", at=None),
            *accepted_read("c1", [QWK_SELL, QWK_BUY],
                           as_of="2026-10-26T16:00:00Z"),
            reconciliation("late", status="deleted_saved_only",
                           saved_instruction_deleted=True,
                           instruction_id="100", at="2026-09-18T05:54:52Z"),
        ]
        card, legs = self.legs(build_decision_cards(records))
        self.assertEqual(legs, {"100": "staged", "101": "staged"})
        self.assertTrue(card["is_open"])
        self.assertTrue(card["needs_action"])

    def test_evidence_after_id_reuse_applies_only_to_the_new_row(self):
        reused = {**QWK_BUY, "creation_time": "2026-10-28T09:00:00.000Z",
                  "expiration": "2026-11-04T09:00:00.000Z"}
        cards = build_decision_cards([
            *accepted_read("c1", [QWK_BUY], as_of="2026-10-26T16:00:00Z"),
            *accepted_read("c2", [], as_of="2026-10-27T10:00:00Z"),
            *accepted_read("c3", [reused], as_of="2026-10-28T10:00:00Z"),
            *accepted_read("d", [], as_of="2026-10-28T11:00:00Z"),
            delete_event("d", "100", at="2026-10-28T11:00:00Z"),
        ])
        old = card_by_id(cards, QWK_CARD)
        self.assertEqual(old["instruction_lifecycle_state"],
                         "absent_from_listing")
        self.assertEqual(
            old["instruction_states"][0]["first_absent_cycle_id"], "c2")
        self.assertTrue(old["is_open"])
        self.assertTrue(old["needs_action"])
        new = card_by_id(
            cards, "card:saved-instruction:QWK:2026-10-28T09:00:00.000Z")
        self.assertEqual(new["instruction_lifecycle_state"], "deleted")
        self.assertFalse(new["is_open"])
        self.assertFalse(new["needs_action"])


COMBO_102 = {
    "id": "102", "side": "BUY", "limit_price": -0.5, "quantity": 1,
    "contract_id_ex": "0;;;536354950@EUREX/1,938803586@EUREX/-1",
    "order_type": "LIMIT", "tif": "DAY", "symbol": "QWK",
    "creation_time": "2026-10-27T14:10:03.637Z",
    "expiration": "2026-11-03T14:10:03.637Z",
}
COMBO_CARD = "card:saved-instruction:QWK:2026-10-27T14:10:03.637Z"
WORKING_QWK = {"order_id": "9", "symbol": "QWK", "side": "BUY",
               "order_type": "LIMIT", "status": "NEW", "quantity": 1}
STALE_QWK = {**WORKING_QWK, "order_id": "8", "status": "REPLACED"}


def orders_read(cycle_id, rows, *, as_of, orders, trades=()):
    """An accepted read with the saved list, account orders and (unless
    ``trades`` is None) account trades of the same cycle."""
    snapshot = {"as_of": as_of, "order_instructions": rows,
                "open_orders": list(orders)}
    if trades is not None:
        snapshot["trades"] = list(trades)
    return accepted_read(cycle_id, rows, as_of=as_of, snapshot=snapshot)


def submitted(cycle_id, instruction_id, *, recommendation_id="c2"):
    row = lifecycle(recommendation_id, "submitted",
                    from_state="instruction_created",
                    instruction_id=instruction_id, at=None)
    row["payload"]["event_id"] = f"event:{cycle_id}:{instruction_id}"
    return {**row, "caused_by": [f"cycle-receipt:{cycle_id}"]}


class RoundThreeInstructionTests(unittest.TestCase):
    """Desk validation round 3 (2026-10-27, QWK 100/101 replaced by combo
    102, then transmitted as a DAY order): card text follows the state
    (L19), live instructions stay on what the host reads (L20) and a
    transmitted order that is gone without a fill ends (L27)."""

    def day(self, *extra):
        return [
            *accepted_read("c1", [QWK_SELL, QWK_BUY],
                           as_of="2026-10-26T16:08:22Z"),
            *accepted_read("c2", [COMBO_102], as_of="2026-10-27T17:19:57Z"),
            *orders_read("c3", [], as_of="2026-10-27T20:56:28Z",
                         orders=[WORKING_QWK, STALE_QWK]),
            submitted("c3", "102"),
            *orders_read("c4", [], as_of="2026-10-27T23:02:30Z",
                         orders=[WORKING_QWK, STALE_QWK]),
            *extra,
        ]

    def test_card_text_follows_the_instruction_state(self):
        cards = build_decision_cards(self.day())
        combo = card_by_id(cards, COMBO_CARD)
        self.assertEqual(combo["instruction_lifecycle_state"], "transmitted")
        self.assertNotIn("transmit, delete, or let expire",
                         combo["next_trigger"])
        self.assertTrue(combo["next_trigger"].startswith(
            "Transmitted: a working order"))
        self.assertEqual(combo["instruction_next_step"],
                         combo["next_trigger"])
        self.assertTrue(combo["rationale"].endswith(
            "now transmitted (a working order, no longer saved)."))
        legs = card_by_id(cards, QWK_CARD)
        self.assertEqual(legs["instruction_lifecycle_state"],
                         "absent_from_listing")
        self.assertEqual(legs["replaced_by"], {
            "instruction_id": "102", "card_id": COMBO_CARD,
            "state": "transmitted"})
        self.assertEqual(legs["linked_card_id"], COMBO_CARD)
        self.assertFalse(legs["needs_action"])
        self.assertTrue(legs["is_open"])
        self.assertNotIn("replaces them with one combo", legs["next_trigger"])
        self.assertTrue(legs["next_trigger"].startswith(
            "Replaced by combo 102 (transmitted)"))
        # Nothing invites the roll run to create 102 again.
        self.assertEqual(open_cards_for_work_order(cards), [])

    def test_gone_legs_without_their_combo_still_need_action(self):
        records = [
            *accepted_read("c1", [QWK_SELL, QWK_BUY],
                           as_of="2026-10-26T16:08:22Z"),
            *accepted_read("c2", [], as_of="2026-10-27T17:19:57Z"),
        ]
        legs = card_by_id(build_decision_cards(records), QWK_CARD)
        self.assertIsNone(legs["replaced_by"])
        self.assertTrue(legs["needs_action"])
        self.assertTrue(legs["next_trigger"].startswith(
            "Gone from IBKR's saved list since 2026-10-27T17:19:57+00:00"))

    def test_open_instructions_survive_feedback_trimming(self):
        research = [cycle_receipt(f"r{i}", at=f"2026-10-28T{i % 24:02d}:00:00Z")
                    for i in range(25)]
        summary = summarise(self.day(*research), limit=5)
        shown = [card["card_id"] for card in summary["cards"]]
        self.assertIn(COMBO_CARD, shown)
        self.assertIn(QWK_CARD, shown)
        self.assertEqual(
            [(row["instruction_id"], row["symbol"], row["state"],
              row.get("replaced_by"), row["last_evidence_cycle_id"])
             for row in summary["open_instructions"]],
            [("102", "QWK", "transmitted", None, "c4"),
             ("101", "QWK", "absent_from_listing", "102", "c2"),
             ("100", "QWK", "absent_from_listing", "102", "c2")])
        self.assertEqual(summary["open_instructions"][0]["first_seen_at"],
                         "2026-10-27T17:19:57+00:00")
        self.assertNotIn("quantity", json.dumps(summary["open_instructions"]))

    def test_open_instructions_say_what_a_follow_up_records(self):
        """Host run etfreview1 (2026-10-28) was refused whole for rows
        moving transmitted 102-104 "to submitted" and a row for absent 105."""
        summary = summarise(self.day())
        cards = {card["card_id"]: card for card in build_decision_cards(
            self.day())}
        rows = {row["instruction_id"]: row
                for row in summary["open_instructions"]}
        sent, gone = rows["102"], rows["101"]
        self.assertEqual(sent["lifecycle_state"], "submitted")
        self.assertTrue(sent["record"].startswith("Already submitted: no row."))
        self.assertEqual(sent["recommendation_id"],
                         cards[sent["card_id"]]["first_cycle_id"])
        self.assertEqual(gone["lifecycle_state"], "unknown")
        self.assertEqual(gone["record"], "No row: follow up instruction 102.")

    def test_a_transmitted_order_gone_without_a_fill_ends(self):
        ended = orders_read("c5", [], as_of="2026-10-28T21:30:00Z",
                            orders=[STALE_QWK,
                                    {**WORKING_QWK, "status": "CANCELLED"},
                                    {**WORKING_QWK, "symbol": "QQY"}])
        cards = build_decision_cards(self.day(*ended))
        combo = card_by_id(cards, COMBO_CARD)
        [leg] = combo["instruction_states"]
        self.assertEqual(leg["state"], "order_ended_unfilled")
        self.assertEqual(
            (leg["order_ended_at"], leg["order_ended_cycle_id"]),
            ("2026-10-28T21:30:00+00:00", "c5"))
        self.assertFalse(combo["is_open"])
        self.assertEqual(combo["closed_at"], "2026-10-28T21:30:00+00:00")
        self.assertTrue(combo["next_trigger"].startswith(
            "Order ended without a fill"))
        legs = card_by_id(cards, QWK_CARD)
        self.assertEqual(legs["replaced_by"]["state"], "order_ended_unfilled")
        self.assertTrue(legs["next_trigger"].endswith(
            "a new roll comes only from the roll run's census."))
        self.assertNotIn("102", [row["instruction_id"] for row in summarise(
            self.day(*ended))["open_instructions"]])

    def test_an_order_end_needs_absence_and_no_fill_evidence(self):
        cases = {
            "still_working": orders_read(
                "c5", [], as_of="2026-10-28T21:30:00Z", orders=[WORKING_QWK]),
            "no_trades_read": orders_read(
                "c5", [], as_of="2026-10-28T21:30:00Z", orders=[],
                trades=None),
            "trade_on_the_symbol": orders_read(
                "c5", [], as_of="2026-10-28T21:30:00Z", orders=[],
                trades=[{"trade_id": "t", "symbol": "QWK", "side": "BUY",
                         "quantity": 1,
                         "trade_time": "2026-10-28T09:00:00Z"}]),
            "filled_order": orders_read(
                "c5", [], as_of="2026-10-28T21:30:00Z",
                orders=[{**WORKING_QWK, "status": "FILLED"}]),
            "unresolved_working_row": orders_read(
                "c5", [], as_of="2026-10-28T21:30:00Z",
                orders=[{**WORKING_QWK, "symbol": "1"}]),
        }
        for name, extra in cases.items():
            with self.subTest(name):
                combo = card_by_id(build_decision_cards(self.day(*extra)),
                                   COMBO_CARD)
                self.assertEqual(combo["instruction_lifecycle_state"],
                                 "transmitted")
                self.assertTrue(combo["is_open"])
        # A trade before the instruction existed is not its fill.
        old_trade = orders_read(
            "c5", [], as_of="2026-10-28T21:30:00Z", orders=[],
            trades=[{"trade_id": "t", "symbol": "QWK", "side": "BUY",
                     "quantity": 1, "trade_time": "2026-10-12T07:00:00Z"}])
        self.assertEqual(card_by_id(build_decision_cards(
            self.day(*old_trade)), COMBO_CARD)["instruction_lifecycle_state"],
            "order_ended_unfilled")

    def test_a_decision_epoch_order_end_closes_its_card(self):
        records = [
            cycle_receipt("d1", status="recommended",
                          at="2026-10-27T19:10:00Z"),
            leg_create("d1", {**QWK_SELL, "creation_time":
                              "2026-10-27T19:06:54.879Z"},
                       at="2026-10-27T19:07:00Z"),
            *orders_read("d2", [], as_of="2026-10-27T20:00:00Z",
                         orders=[WORKING_QWK]),
            submitted("d2", "101", recommendation_id="d1"),
            *orders_read("d3", [], as_of="2026-10-28T21:00:00Z", orders=[]),
        ]
        card = card_by_id(build_decision_cards(records), "card:cycle:d1")
        self.assertEqual(card["instruction_lifecycle_state"],
                         "order_ended_unfilled")
        self.assertFalse(card["is_open"])
        self.assertTrue(card["instruction_next_step"].startswith(
            "Order ended without a fill"))



def answer_line(instruction_id="101", **changes):
    return json.dumps({
        "instruction_id": instruction_id, "answer": "rejected",
        "words": 'I rejected the "QWK" sell', "at": "2026-10-28T09:35:00Z",
        "recorded_by": "operator", **changes})


class InstructionAnswerParsingTests(unittest.TestCase):
    """operator/instruction_answers.jsonl: the operator's answer about a
    gone instruction, parsed best-effort like the disposition log."""

    def test_a_valid_line_parses(self):
        rows, warnings = parse_instruction_answers(answer_line() + "\n")
        self.assertEqual(warnings, [])
        self.assertEqual(rows, [{
            "instruction_id": "101", "answer": "rejected",
            "words": 'I rejected the "QWK" sell',
            "at": "2026-10-28T09:35:00+00:00", "recorded_by": "operator",
            "line_number": 1}])

    def test_malformed_lines_are_skipped_and_the_rest_kept(self):
        bad = {
            "not json": "invalid_json",
            "[1]": "not_an_object",
            answer_line(instruction_id=""): "missing_instruction_id",
            answer_line(answer="cancelled"): "invalid_answer:'cancelled'",
            answer_line(words=" "): "invalid_words",
            answer_line(words="x" * (MAX_ANSWER_WORDS_CHARS + 1)):
                "invalid_words",
            answer_line(at="2026-10-28T09:35:00"): "invalid_at",
            answer_line(recorded_by="host"): "invalid_recorded_by:'host'",
        }
        text = "\n".join([*bad, "", answer_line(instruction_id=105)])
        rows, warnings = parse_instruction_answers(text)
        self.assertEqual([row["instruction_id"] for row in rows], ["105"])
        self.assertEqual(rows[0]["line_number"], len(bad) + 2)
        self.assertEqual(len(warnings), len(bad))
        for (line, problem), warning in zip(bad.items(), warnings):
            with self.subTest(line=line[:40]):
                self.assertIn(problem, warning)

    def test_the_last_line_per_instruction_wins(self):
        rows, _ = parse_instruction_answers("\n".join([
            answer_line(answer="deleted"), answer_line("102"),
            answer_line(answer="expired", words="It expired."),
        ]))
        latest = latest_instruction_answers(rows)
        self.assertEqual(sorted(latest), ["101", "102"])
        self.assertEqual((latest["101"]["answer"], latest["101"]["words"]),
                         ("expired", "It expired."))

    def test_a_missing_file_is_empty(self):
        self.assertEqual(load_instruction_answers("/no/such/answers.jsonl"),
                         ([], []))


class OperatorAnswerOpenInstructionTests(unittest.TestCase):
    """Volunteered words reach open_instructions without a transition hint.
    An explicitly recorded IBKR confirmation can still close its card."""

    ANSWER = {"answer": "rejected", "words": 'I rejected the "QWK" sell',
              "at": "2026-10-28T09:35:00+00:00"}

    def gone(self, *extra):
        return [
            cycle_receipt("c1", status="recommended",
                          at="2026-10-26T15:00:00Z"),
            leg_create("c1", QWK_SELL, at="2026-10-26T14:28:00Z"),
            *accepted_read("c1", [QWK_SELL], as_of="2026-10-26T15:00:00Z"),
            *accepted_read("c2", [], as_of="2026-10-27T17:19:57Z"),
            *extra,
        ]

    def rows(self, records, *lines):
        answers, _ = parse_instruction_answers("\n".join(lines))
        return {row["instruction_id"]: row for row in summarise(
            records, instruction_answers=answers)["open_instructions"]}

    def test_volunteered_words_never_invent_a_lifecycle_transition(self):
        unanswered = self.rows(self.gone())["101"]
        row = self.rows(self.gone(), answer_line())["101"]
        self.assertEqual(
            {key: value for key, value in row.items()
             if key not in ("volunteered_words", "record")},
            {key: value for key, value in unanswered.items()
             if key != "record"})
        self.assertEqual((row["state"], row["lifecycle_state"],
                          row["recommendation_id"]),
                         ("absent_from_listing", "unknown", "c1"))
        self.assertEqual(row["volunteered_words"], self.ANSWER)
        self.assertIn("never infer a lifecycle transition", row["record"])
        self.assertNotIn("to_state", row["record"])

    def test_volunteered_rejection_does_not_request_a_broker_delete(self):
        """Desk validation round 9, L54: the operator rejected QKVQ 100
        while IBKR still listed it, and no row said so."""
        records = [
            cycle_receipt("c1", status="recommended",
                          at="2026-10-26T15:00:00Z"),
            leg_create("c1", QWK_SELL, at="2026-10-26T14:28:00Z"),
            *accepted_read("c1", [QWK_SELL], as_of="2026-10-26T15:00:00Z"),
            *accepted_read("c2", [QWK_SELL], as_of="2026-10-27T17:19:57Z"),
        ]
        unanswered = self.rows(records)["101"]
        self.assertEqual((unanswered["state"], unanswered["lifecycle_state"]),
                         ("staged", "instruction_created"))
        row = self.rows(records, answer_line())["101"]
        self.assertEqual(row["volunteered_words"], self.ANSWER)
        self.assertIn("not an IBKR outcome or a delete request", row["record"])
        self.assertNotIn("delete this saved draft", row["record"])
        # An answer from before the epoch's creation is about another one.
        self.assertEqual(
            self.rows(records, answer_line(at="2026-10-26T10:00:00Z"))["101"],
            unanswered)

    def test_an_answer_never_speaks_for_another_instruction(self):
        cases = {
            # IBKR reuses ids: an answer from before this epoch's creation.
            "older_than_the_epoch": (
                self.gone(), answer_line(at="2026-10-26T10:00:00Z"), "101"),
            "another_id": (self.gone(), answer_line("999"), "101"),
            # Roll legs replaced by their combo, and a transmitted order.
            "replaced_leg": (RoundThreeInstructionTests().day(),
                             answer_line(), "101"),
            "transmitted": (RoundThreeInstructionTests().day(),
                            answer_line("102"), "102"),
        }
        for name, (records, line, instruction_id) in cases.items():
            with self.subTest(name):
                self.assertEqual(self.rows(records, line)[instruction_id],
                                 self.rows(records)[instruction_id])

    def test_the_recorded_row_ends_the_instruction(self):
        """An explicit confirmation persisted by admission (no "at")
        closes the card; a rejected instruction is an end state."""
        recorded = {
            "record_type": "lifecycle_event",
            "caused_by": ["cycle-receipt:c3"],
            "payload": {
                "recommendation_id": "c1", "event_id": "lifecycle:lc-101",
                "from_state": "unknown", "to_state": "rejected",
                "evidence_ids": [], "metadata": {"ibkr_instruction_id": "101"},
                "evidence": [{"tool": "operator confirmation",
                              "result": 'I rejected the "QWK" sell'}]},
        }
        records = self.gone(
            *accepted_read("c3", [], as_of="2026-10-28T10:00:00Z"), recorded)
        card = card_by_id(build_decision_cards(records), "card:cycle:c1")
        self.assertEqual([row["state"] for row in card["instruction_states"]],
                         ["rejected"])
        self.assertFalse(card["is_open"])
        self.assertFalse(card["needs_action"])
        self.assertEqual(card["instruction_next_step"],
                         "Done (rejected): nothing to reconcile.")
        self.assertNotIn("101", self.rows(records, answer_line()))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
