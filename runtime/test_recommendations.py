"""Three cycles in thirty minutes, one trade, nothing resolved."""

import unittest

from .recommendations import open_recommendations, summarise


def receipt(cycle_id, *, status="recommended", supersedes=(), at="2026-09-16T10:00:00Z"):
    return {"record_type": "cycle_receipt",
            "payload": {"cycle_id": cycle_id, "decision_status": status,
                        "completed_at": at, "supersedes": list(supersedes)}}


def lifecycle(recommendation_id, to_state, *, from_state="recommended"):
    return {"record_type": "lifecycle_event",
            "caused_by": [f"cycle-receipt:{recommendation_id}"],
            "payload": {"recommendation_id": recommendation_id,
                        "event_id": f"event:{recommendation_id}:{to_state}",
                        "from_state": from_state,
                        "to_state": to_state}}


class AccumulationIsVisibleTests(unittest.TestCase):
    """The host reads FEEDBACK.json at the start of every run, and it said
    nothing about what the host had already proposed. So each cycle proposed
    the same trade again, at a new price, with no mention of the others."""

    def test_every_unresolved_recommendation_is_open(self):
        rows = open_recommendations([receipt("a"), receipt("b"), receipt("c")])
        self.assertEqual([r["cycle_id"] for r in rows], ["a", "b", "c"])

    def test_a_wait_is_not_a_recommendation(self):
        self.assertEqual(open_recommendations([receipt("a", status="wait")]), [])

    def test_superseding_closes_the_earlier_one(self):
        rows = open_recommendations([receipt("a"),
                                     receipt("b", supersedes=["a"])])
        self.assertEqual([r["cycle_id"] for r in rows], ["b"])

    def test_superseding_several_at_once(self):
        rows = open_recommendations([receipt("a"), receipt("b"),
                                     receipt("c", supersedes=["a", "b"])])
        self.assertEqual([r["cycle_id"] for r in rows], ["c"])


class ResolutionClosesTheObligationTests(unittest.TestCase):

    def test_execution_closes_it(self):
        self.assertEqual(
            open_recommendations([
                receipt("a"),
                lifecycle("a", "instruction_created"),
                lifecycle("a", "executed", from_state="instruction_created"),
            ]), [])

    def test_an_illegal_direct_execution_does_not_close_it(self):
        rows = open_recommendations([
            receipt("a"), lifecycle("a", "executed")])
        self.assertEqual([row["cycle_id"] for row in rows], ["a"])

    def test_rejection_closes_it(self):
        """Declining to trade is a real answer, not an unresolved one."""
        self.assertEqual(
            open_recommendations([receipt("a"), lifecycle("a", "rejected")]), [])

    def test_expiry_closes_it(self):
        self.assertEqual(
            open_recommendations([receipt("a"), lifecycle("a", "expired")]), [])

    def test_unknown_does_NOT_close_it(self):
        """An engagement nobody could establish is still an obligation.

        Treating unknown as resolved would quietly discharge exactly the
        cases that most need a human to look at them.
        """
        rows = open_recommendations([receipt("a"), lifecycle("a", "unknown")])
        self.assertEqual([r["cycle_id"] for r in rows], ["a"])

    def test_instruction_created_does_not_close_it_either(self):
        """The order exists but has not filled. Still outstanding."""
        rows = open_recommendations(
            [receipt("a"), lifecycle("a", "instruction_created")])
        self.assertEqual([r["cycle_id"] for r in rows], ["a"])

    def test_reconciliation_closes_operator_decision(self):
        reconciliation = {
            "record_type": "instruction_reconciliation",
            "payload": {
                "recommendation_id": "a",
                "status": "deleted_saved_only",
            },
        }
        self.assertEqual(
            open_recommendations([receipt("a"), reconciliation]),
            [],
        )


class TheSummaryTellsTheHostWhatToDoTests(unittest.TestCase):

    def test_it_names_the_supersedes_field(self):
        summary = summarise([receipt("a")])
        self.assertIn("supersedes", summary["what_this_means"])

    def test_it_does_not_forbid_a_repriced_recommendation(self):
        """A repriced recommendation an hour later may be entirely correct.

        Suppressing duplicates would hide a real change of mind; the host
        must account for the earlier one, not be prevented from replacing it.
        """
        summary = summarise([receipt("a")])
        self.assertIn("Reaffirming", summary["what_this_means"])

    def test_an_empty_board_says_so(self):
        summary = summarise([receipt("a", status="wait")])
        self.assertEqual(summary["count"], 0)
        self.assertIn("No open recommendations", summary["what_this_means"])


def staged_receipt(cycle_id, instruction_id="ibkr-1"):
    return {"record_type": "cycle_receipt",
            "payload": {"cycle_id": cycle_id, "decision_status": "recommended",
                        "completed_at": "2026-09-16T10:00:00Z",
                        "instruction_staged": True,
                        "ibkr_instruction_id": instruction_id,
                        "supersedes": []}}


class AStagedInstructionIsADifferentObligationTests(unittest.TestCase):
    """A staged instruction exists in IBKR. The operator can see it, and it
    can still be transmitted days later on a thesis that has since broken.

    A bare recommendation exists only in a JSON file. The host can DELETE the
    staged ones, so it has to be able to tell them apart."""

    def test_a_staged_instruction_is_flagged(self):
        rows = open_recommendations([staged_receipt("a")])
        self.assertTrue(rows[0]["staged_in_ibkr"])
        self.assertEqual(rows[0]["ibkr_instruction_id"], "ibkr-1")

    def test_a_bare_recommendation_is_not(self):
        rows = open_recommendations([receipt("a")])
        self.assertFalse(rows[0]["staged_in_ibkr"])

    def test_a_verified_create_event_marks_the_recommendation_staged(self):
        event = {
            "record_type": "order_instruction_event",
            "payload": {
                "cycle_id": "a",
                "operation": "create",
                "verified_present": True,
                "instruction_id": "ibkr-2",
                "instruction": {"action": "BUY", "symbol": "XYZ"},
            },
        }
        rows = open_recommendations([receipt("a"), event])
        self.assertTrue(rows[0]["staged_in_ibkr"])
        self.assertEqual(rows[0]["ibkr_instruction_id"], "ibkr-2")

    def test_the_guidance_tells_the_host_to_delete_stale_ones(self):
        text = summarise([staged_receipt("a")])["what_this_means"]
        self.assertIn("DELETE", text)
        self.assertIn("staged_in_ibkr", text)

    def test_superseding_a_staged_one_still_closes_it(self):
        rows = open_recommendations([staged_receipt("a"),
                                     receipt("b", supersedes=["a"])])
        self.assertEqual([r["cycle_id"] for r in rows], ["b"])


def create_event(cycle_id, instruction_id):
    return {
        "record_type": "order_instruction_event",
        "payload": {
            "cycle_id": cycle_id,
            "operation": "create",
            "verified_present": True,
            "instruction_id": instruction_id,
            "instruction": {"action": "BUY_TO_CLOSE", "symbol": "QKVQ"},
        },
    }


class TwoLegRollTracksBothInstructionIdsTests(unittest.TestCase):
    """A roll stages TWO distinct instructions (BUY to close, SELL to
    open) under ONE recommendation/cycle_id. The singular
    ibkr_instruction_id keeps its existing "most recent" meaning (a
    correction/retry replacing one id), but a second leg's id must not
    vanish from the board entirely: ibkr_instruction_ids accumulates
    every distinct id this recommendation has actually staged.
    """

    def test_both_legs_ids_are_tracked(self):
        rows = open_recommendations([
            receipt("roll"),
            create_event("roll", "4001"),
            create_event("roll", "4002"),
        ])
        self.assertEqual(rows[0]["ibkr_instruction_ids"], ["4001", "4002"])
        # Unchanged "most recent" semantics for the singular field.
        self.assertEqual(rows[0]["ibkr_instruction_id"], "4002")

    def test_a_single_instruction_still_reports_one_id(self):
        rows = open_recommendations([
            receipt("single"), create_event("single", "ibkr-9"),
        ])
        self.assertEqual(rows[0]["ibkr_instruction_ids"], ["ibkr-9"])

    def test_a_repeated_create_of_the_same_id_is_not_duplicated(self):
        rows = open_recommendations([
            receipt("retry"),
            create_event("retry", "ibkr-5"),
            create_event("retry", "ibkr-5"),
        ])
        self.assertEqual(rows[0]["ibkr_instruction_ids"], ["ibkr-5"])


class InstructionStateFromCardsTests(unittest.TestCase):
    """Desk validation round 3, L21: FEEDBACK open_recommendations called
    QKVQ 105 a transmittable saved instruction while its card, in the same
    file, said absent_from_listing."""

    def records(self, *reads):
        from .test_decision_cards import accepted_read, cycle_receipt
        row = {"id": "105", "side": "SELL", "quantity": 1, "symbol": "QKVQ",
               "contract_id_ex": "923535199@SMART", "limit_price": 22.45,
               "order_type": "LIMIT", "tif": "DAY",
               "creation_time": "2026-10-27T19:06:54.879Z",
               "expiration": "2026-11-03T19:06:54.879Z"}
        create = {"record_type": "order_instruction_event", "payload": {
            "cycle_id": "hood", "operation": "create",
            "verified_present": True, "instruction_id": "105",
            "instruction": {"contract_id_ex": "923535199@SMART",
                            "side": "SELL", "quantity": 1},
            "result": {"id": "105",
                       "creation_time": "2026-10-27T19:06:54.879Z"}}}
        return [
            {"record_type": "cycle_stage", "payload": {
                "cycle_id": "hood", "stage_id": "portfolio", "output": {
                    "snapshot": {"as_of": "2026-10-27T19:14:00Z",
                                 "order_instructions": [row]}}}},
            cycle_receipt("hood", status="recommended",
                          at="2026-10-27T19:14:00Z"),
            create,
            *[record for cycle_id, as_of in reads
              for record in accepted_read(cycle_id, [], as_of=as_of)],
        ]

    def test_a_staged_instruction_is_staged_in_ibkr(self):
        [row] = summarise(self.records())["open"]
        self.assertEqual(row["instruction_state"], "staged")
        self.assertTrue(row["staged_in_ibkr"])
        self.assertIn("only staged ones are staged_in_ibkr",
                      summarise(self.records())["what_this_means"])

    def test_a_gone_instruction_is_not_transmittable(self):
        [row] = summarise(self.records(
            ("digest", "2026-10-27T20:56:28Z")))["open"]
        self.assertEqual(row["instruction_state"], "absent_from_listing")
        self.assertFalse(row["staged_in_ibkr"])
        self.assertEqual(row["ibkr_instruction_ids"], ["105"])


def follow_up(recommendation_id, instruction_id, to_state, *,
              from_state="unknown", cycle_id="sessprep1"):
    """An INSTRUCTION FOLLOW-UP row as admission persists it."""
    return {"record_type": "lifecycle_event",
            "caused_by": [f"cycle-receipt:{cycle_id}"],
            "payload": {
                "recommendation_id": recommendation_id,
                "event_id": (f"lifecycle:instruction-{instruction_id}-"
                             f"{to_state}-{cycle_id}"),
                "from_state": from_state, "to_state": to_state,
                "evidence_ids": [],
                "metadata": {"ibkr_instruction_id": instruction_id},
                "evidence": [{"tool": "operator confirmation",
                              "result": "I rejected it"}]}}


def created(recommendation_id, instruction_id):
    """The lifecycle row a verified create writes (run_host_cycle)."""
    event_id = (f"lifecycle:{recommendation_id}:instruction_created:"
                f"{instruction_id}")
    return {"record_type": "lifecycle_event",
            "caused_by": [f"cycle-receipt:{recommendation_id}"],
            "payload": {
                "recommendation_id": recommendation_id,
                "event_id": event_id, "from_state": "recommended",
                "to_state": "instruction_created", "evidence_ids": [],
                "metadata": {"ibkr_instruction_id": instruction_id}}}


class EndedInstructionsResolveTheRecommendationTests(unittest.TestCase):
    """Desk validation round 8, L46: qkvqpremium1 (instruction 105) stayed
    open after the operator's rejection was journaled, because the row the
    Mac's own hint gave said from_state unknown and the chain was at
    instruction_created."""

    def test_the_live_105_sequence_is_resolved(self):
        records = [
            *InstructionStateFromCardsTests().records(
                ("digest", "2026-10-27T20:56:28Z")),
            created("hood", "105"),
        ]
        [row] = summarise(records)["open"]
        self.assertEqual(row["instruction_state"], "absent_from_listing")
        records.append(follow_up("hood", "105", "rejected"))
        summary = summarise(records)
        self.assertEqual((summary["count"], summary["open"]), (0, []))

    def test_a_resolving_row_by_id_needs_no_card_states(self):
        records = [receipt("hood"), create_event("hood", "105"),
                   created("hood", "105")]
        for to_state, still_open in (("unknown", True), ("rejected", False),
                                     ("deleted", False), ("expired", False)):
            with self.subTest(to_state):
                rows = open_recommendations(
                    [*records, follow_up("hood", "105", to_state)])
                self.assertEqual(bool(rows), still_open)

    def test_every_end_state_on_the_cards_resolves_it(self):
        for state, still_open in (
                ("filled", False), ("deleted", False), ("expired", False),
                ("rejected", False), ("order_ended_unfilled", False),
                ("transmitted", True), ("staged", True),
                ("absent_from_listing", True), ("unknown", True)):
            with self.subTest(state):
                rows = open_recommendations(
                    [staged_receipt("a", "105")], instruction_states={
                        "a": [{"instruction_id": "105", "state": state}]})
                self.assertEqual(bool(rows), still_open)

    def test_every_instruction_must_end(self):
        """A roll leg still live keeps the roll open; an id another
        recommendation reused never speaks for this one."""
        roll = [receipt("roll"), create_event("roll", "4001"),
                create_event("roll", "4002")]
        cases = {
            "one_leg": ([follow_up("roll", "4001", "rejected")], {}, True),
            "other_leg_live_on_the_card": (
                [follow_up("roll", "4001", "rejected")],
                {"roll": [{"instruction_id": "4002", "state": "staged"}]},
                True),
            "reused_id_elsewhere": (
                [follow_up("other", "4001", "rejected"),
                 follow_up("other", "4002", "rejected")], {}, True),
            "both_legs": (
                [follow_up("roll", "4001", "rejected")],
                {"roll": [{"instruction_id": "4002", "state": "deleted"}]},
                False),
        }
        for name, (extra, states, still_open) in cases.items():
            with self.subTest(name):
                rows = open_recommendations(
                    [*roll, *extra], instruction_states=states)
                self.assertEqual(bool(rows), still_open)
