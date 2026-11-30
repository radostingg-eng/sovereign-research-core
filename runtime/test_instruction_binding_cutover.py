"""Lifecycle evidence bound to the cycle's own account reads (desk round 3).

L22: after INSTRUCTION_BINDING_CUTOVER_AT a submitted or executed follow-up
row must cite rows of the cycle's own account orders or trades read, and
those rows must be the named instruction's order or complete fill by
contract identity, side and quantity; otherwise the row alone is dropped
with a warning. The Mac also derives submitted or filled for the cards from
account rows that carry a conid, with no host row at all. L23: the card word
absent_from_listing maps to unknown. Before the cutover every rule is
unchanged.
"""
from copy import deepcopy
from itertools import permutations
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from .account_attestation import validate_attestation_shape
from .admission_policy import (
    admit_with_quarantine,
    normalize_opportunity_research_state_shape,
    quarantine_quality_errors,
)
from .audit_store import AuditJournal
from .decision_cards import (
    build_decision_cards, parse_instruction_answers, summarise,
)
from .instruction_account_match import (
    contract_identity,
    derived_lifecycle_records,
    fill_time,
    instruction_terms,
    order_matches,
)
from .run_host_cycle import main, validate_input
from .semantic_candidate import build_semantic_candidate
from .test_decision_cards import (
    QWK_SELL, accepted_read, answer_line, create_event, cycle_receipt,
    leg_create, saved_cards,
)
from . import test_semantic_candidate as fixtures

BINDING_PATCH = (
    "runtime.instruction_binding_cutover.INSTRUCTION_BINDING_CUTOVER_AT"
)
EVIDENCE_PATCH = (
    "runtime.instruction_evidence_cutover.INSTRUCTION_EVIDENCE_CUTOVER_AT"
)
# Before every fixture's as_of (2026-09-17T16:00:00Z), so the rules apply.
PAST = "2026-09-01T00:00:00Z"
FUTURE = "2099-01-01T00:00:00Z"
UNBOUND = "instruction_lifecycle_evidence_unbound"
UNMATCHED = "instruction_lifecycle_contract_unmatched"
COMBO_102 = "0;;;536354950@EUREX/1,938803586@EUREX/-1"
COMBO_104 = "0;;;559137094@EUREX/1,794056730@EUREX/-1"


def saved(instruction_id, contract, created):
    return {
        "id": instruction_id, "contract_id_ex": contract, "side": "BUY",
        "quantity": 1, "order_type": "LIMIT", "limit_price": -0.1,
        "tif": "DAY", "creation_time": created,
        "expiration": "2026-09-24T14:00:00Z", "symbol": "QWK",
    }


SAVED_102 = saved("102", COMBO_102, "2026-09-17T14:10:03Z")
SAVED_104 = saved("104", COMBO_104, "2026-09-17T14:08:08Z")
# The two QWK combo orders as dailyriskdigest4 read them, plus a conid.
ORDERS = [
    {"order_id": "9001", "symbol": "QWK", "side": "BUY",
     "order_type": "LIMIT", "status": "PENDING_NEW", "quantity": 1,
     "conid": COMBO_102},
    {"order_id": "9002", "symbol": "QWK", "side": "BUY",
     "order_type": "LIMIT", "status": "PENDING_NEW", "quantity": 1,
     "conid": COMBO_104},
]
FILLS_102 = [
    {"trade_id": "7001", "symbol": "QWK", "side": "BUY", "quantity": 1,
     "trade_time": "2026-09-17T15:30:00Z", "conid": 536354950},
    {"trade_id": "7002", "symbol": "QWK", "side": "SELL", "quantity": 1,
     "trade_time": "2026-09-17T15:30:00Z", "conid": 938803586},
]


def without(row, *keys):
    return {key: value for key, value in row.items() if key not in keys}


def follow_up(instruction_id="102", *, to_state="submitted",
              from_state="instruction_created", result=None, tool=None,
              event_id=None):
    executed = to_state in {"executed", "filled"}
    if result is None:
        result = ([without(row, "trade_id") for row in FILLS_102] if executed
                  else without(ORDERS[0], "order_id"))
    return {
        "recommendation_id": "cycle-earlier",
        "event_id": event_id or f"lc-{instruction_id}-{to_state}",
        "from_state": from_state,
        "to_state": to_state,
        "evidence_ids": [],
        "evidence": [{
            "tool": tool or ("get account trades" if executed
                             else "get account orders"),
            "result": result,
        }],
        "metadata": {"ibkr_instruction_id": instruction_id},
    }


def follow_up_cycle(*rows, saved_rows=(), cycle_id="cycle-follow-up",
                    orders=ORDERS, trades=FILLS_102):
    """A review whose saved list no longer lists the transmitted combos and
    whose own account reads carry a conid on every row."""
    value = fixtures.semantic_candidate()
    value["cycle_id"] = cycle_id
    value["order_instructions"] = deepcopy(list(saved_rows))
    value["snapshot"]["order_instructions"] = deepcopy(list(saved_rows))
    for row in value["evidence_calls"]:
        if row["producer"] == "account_orders":
            row["call"]["result"] = {"orders": deepcopy(orders)}
        elif row["producer"] == "account_trades":
            row["call"]["result"] = {"trades": deepcopy(trades)}
        elif row["producer"] == "saved_instructions":
            row["call"]["result"] = {
                "order_instructions": deepcopy(list(saved_rows))}
    value["snapshot"]["open_orders"] = deepcopy(orders)
    value["snapshot"]["trades"] = deepcopy(trades)
    value["instruction_lifecycle_updates"] = [deepcopy(row) for row in rows]
    return build_semantic_candidate(
        value, filename=f"{cycle_id}.semantic.json").canonical


EARLIER_READ = accepted_read(
    "cycle-earlier", [SAVED_104, SAVED_102], as_of="2026-09-17T15:00:00Z")


def admit(candidate, records=EARLIER_READ):
    return admit_with_quarantine(
        candidate, candidate,
        validate=lambda data: validate_input(
            data, f"{candidate['cycle_id']}.json", records=list(records)))


def kept(admitted):
    return [(row["event_id"], row["from_state"], row["to_state"])
            for row in admitted.data["instruction_lifecycle_updates"]]


class ContractMatchTests(unittest.TestCase):

    def test_identity_ignores_exchange_and_leg_order(self):
        self.assertEqual(
            contract_identity(COMBO_102),
            contract_identity("0;;;938803586/-1,536354950@SMART/1"))
        self.assertEqual(contract_identity(923535199),
                         contract_identity("923535199@SMART"))
        for bad in ("QWK", "", None, True, "0;;;536354950/1", "0;;;x/1,y/-1"):
            self.assertIsNone(contract_identity(bad), bad)

    def test_the_attestation_keeps_a_combo_identity_as_conid(self):
        result = {"attestation_schema_version": 1, "orders": deepcopy(ORDERS)}
        self.assertEqual(
            validate_attestation_shape("account_orders", result), [])
        trades = {"attestation_schema_version": 1,
                  "trades": deepcopy(FILLS_102)}
        self.assertEqual(
            validate_attestation_shape("account_trades", trades), [])

    def test_two_same_symbol_combos_are_told_apart(self):
        terms = instruction_terms(SAVED_102)
        self.assertTrue(order_matches(ORDERS[0], terms))
        self.assertFalse(order_matches(ORDERS[1], terms))
        self.assertFalse(order_matches(without(ORDERS[0], "conid"), terms))
        self.assertFalse(order_matches({**ORDERS[0], "quantity": 2}, terms))

    def test_a_combo_fills_only_when_every_leg_fills_on_its_side(self):
        terms = instruction_terms(SAVED_102)
        self.assertEqual(fill_time(FILLS_102, terms).isoformat(),
                         "2026-09-17T15:30:00+00:00")
        tagged = [{**row, "conid": COMBO_102} for row in FILLS_102]
        self.assertIsNotNone(fill_time(tagged, terms))
        swapped = [{**FILLS_102[0], "side": "SELL"},
                   {**FILLS_102[1], "side": "BUY"}]
        for trades in (
            FILLS_102[:1],                                   # one leg
            swapped,                                         # wrong sides
            [{**row, "quantity": 0.5} for row in FILLS_102],  # partial
            [without(row, "conid") for row in FILLS_102],    # symbol only
            [{**row, "trade_time": "2026-09-17T14:00:00Z"}   # before creation
             for row in FILLS_102],
            [{**row, "trade_time": "2026-09-26T10:00:00Z"}   # after its life
             for row in FILLS_102],
        ):
            self.assertIsNone(fill_time(trades, terms), trades)


class AdmissionBindingTests(unittest.TestCase):

    def test_a_bound_order_of_the_named_combo_is_kept(self):
        with patch(BINDING_PATCH, PAST):
            admitted = admit(follow_up_cycle(follow_up()))
        self.assertFalse(admitted.refused, admitted.integrity_errors)
        self.assertEqual(admitted.quality_warnings, [])
        self.assertEqual(kept(admitted), [
            ("lc-102-submitted", "instruction_created", "submitted")])

    def test_the_symbol_level_row_dailyriskdigest4_wrote_is_dropped(self):
        result = {"instruction_id": "102", "symbol": "QWK", "side": "BUY",
                  "quantity": 1, "order_type": "LIMIT",
                  "status": "PENDING_NEW",
                  "observed_at": "2026-09-17T16:00:00Z"}
        candidate = follow_up_cycle(follow_up(result=result))
        with patch(BINDING_PATCH, PAST):
            admitted = admit(candidate)
        self.assertFalse(admitted.refused, admitted.integrity_errors)
        self.assertEqual(kept(admitted), [])
        self.assertIn(
            (f"{UNBOUND}:0:account_orders",
             "dropped:instruction_lifecycle_updates[0]"),
            [(row["error"], row["action"])
             for row in admitted.quarantine_actions])
        # Before the cutover the same row is admitted exactly as written.
        with patch(BINDING_PATCH, FUTURE):
            before = admit(candidate)
        self.assertFalse(before.refused, before.integrity_errors)
        self.assertEqual(before.quarantine_actions, [])
        self.assertEqual(before.data["instruction_lifecycle_updates"],
                         candidate["instruction_lifecycle_updates"])

    def test_free_text_or_a_row_not_in_the_read_is_unbound(self):
        for result in (
            "QWK combo transmitted",
            {**without(ORDERS[0], "order_id"), "status": "FILLED"},
            without(ORDERS[0], "order_id", "conid"),
        ):
            with self.subTest(result=result), patch(BINDING_PATCH, PAST):
                errors = validate_input(
                    follow_up_cycle(follow_up(result=result)), "x.json",
                    records=EARLIER_READ)
                self.assertIn(f"{UNBOUND}:0:account_orders", errors)

    def test_another_combo_of_the_same_symbol_does_not_match(self):
        # Exactly the 102/104 confusion: 104's order cited for 102.
        row = follow_up(result=without(ORDERS[1], "order_id"))
        with patch(BINDING_PATCH, PAST):
            admitted = admit(follow_up_cycle(row))
        self.assertEqual(kept(admitted), [])
        self.assertIn(f"{UNMATCHED}:0:102", admitted.quality_warnings)

    def test_an_id_no_accepted_read_listed_does_not_match(self):
        with patch(BINDING_PATCH, PAST):
            errors = validate_input(
                follow_up_cycle(follow_up()), "x.json", records=[])
            later_read = accepted_read(
                "cycle-later", [SAVED_102], as_of="2026-09-18T15:00:00Z")
            later = validate_input(
                follow_up_cycle(follow_up()), "x.json", records=later_read)
        self.assertIn(f"{UNMATCHED}:0:102:unlisted", errors)
        self.assertIn(f"{UNMATCHED}:0:102:unlisted", later)

    def test_a_complete_combo_fill_is_kept_a_partial_one_dropped(self):
        filled = follow_up(to_state="executed", from_state="submitted")
        partial = follow_up(
            to_state="executed", from_state="submitted", event_id="lc-partial",
            result=[without(FILLS_102[0], "trade_id")])
        with patch(BINDING_PATCH, PAST):
            admitted = admit(follow_up_cycle(filled, partial))
        self.assertFalse(admitted.refused, admitted.integrity_errors)
        self.assertEqual(kept(admitted), [
            ("lc-102-executed", "submitted", "executed")])
        self.assertEqual(admitted.quality_warnings, [f"{UNMATCHED}:1:102"])

    def test_without_an_account_read_the_evidence_checks_still_refuse(self):
        row = follow_up(tool="get order instructions")
        with patch(BINDING_PATCH, PAST):
            admitted = admit(follow_up_cycle(row))
        self.assertTrue(admitted.refused)
        self.assertIn("instruction_submission_requires_account_orders:0",
                      admitted.integrity_errors)

    def test_one_pass_decides_and_the_replay_rebuilds_the_rows(self):
        # A no-change row, a card-word row bound to 104's order (dropped
        # in the same pass that maps its words) and a good row for 104.
        rows = [
            follow_up(from_state="staged", to_state="staged",
                      event_id="lc-no-change"),
            follow_up(from_state="staged", to_state="transmitted",
                      event_id="lc-card-words"),
            follow_up("104", event_id="lc-104",
                      result=without(ORDERS[1], "order_id")),
        ]
        rows[1]["metadata"]["ibkr_instruction_id"] = "104"
        candidate = follow_up_cycle(*rows)
        with patch(BINDING_PATCH, PAST), patch(EVIDENCE_PATCH, PAST):
            admitted = admit(candidate)
            errors = [row["error"] for row in admitted.quarantine_actions]
            replayed, _ = quarantine_quality_errors(
                normalize_opportunity_research_state_shape(candidate), errors)
            again = admit(candidate, records=[
                *EARLIER_READ,
                *accepted_read("cycle-later", [],
                               as_of="2026-09-17T15:30:00Z")])
        self.assertFalse(admitted.refused, admitted.integrity_errors)
        self.assertEqual(kept(admitted), [
            ("lc-104", "instruction_created", "submitted")])
        self.assertIn(f"{UNMATCHED}:1:104", errors)
        self.assertEqual(replayed["instruction_lifecycle_updates"],
                         admitted.data["instruction_lifecycle_updates"])
        self.assertEqual(again.data, admitted.data)


class AbsentFromListingWordTests(unittest.TestCase):
    """L23: the operator's answer about a gone instruction, written with
    the card's own word."""

    def answer(self):
        row = follow_up("105", from_state="absent_from_listing",
                        to_state="deleted", tool="operator confirmation",
                        result="I deleted it")
        return follow_up_cycle(row)

    def test_it_maps_to_unknown_after_the_cutover(self):
        with patch(BINDING_PATCH, PAST), patch(EVIDENCE_PATCH, PAST):
            admitted = admit(self.answer())
        self.assertFalse(admitted.refused, admitted.integrity_errors)
        self.assertEqual(kept(admitted), [("lc-105-deleted", "unknown",
                                           "deleted")])

    def test_earlier_rules_are_unchanged(self):
        with patch(BINDING_PATCH, FUTURE), patch(EVIDENCE_PATCH, PAST):
            dropped = admit(self.answer())
        self.assertFalse(dropped.refused, dropped.integrity_errors)
        self.assertEqual(kept(dropped), [])
        with patch(BINDING_PATCH, FUTURE), patch(EVIDENCE_PATCH, FUTURE):
            refused = admit(self.answer())
        self.assertIn(
            "instruction_lifecycle_update_invalid:0:"
            "invalid_state:absent_from_listing", refused.integrity_errors)

    def test_absent_to_unknown_records_nothing(self):
        row = follow_up("105", from_state="absent_from_listing",
                        to_state="unknown", tool="get account orders",
                        result={"orders": []})
        with patch(BINDING_PATCH, PAST), patch(EVIDENCE_PATCH, PAST):
            admitted = admit(follow_up_cycle(row))
        self.assertFalse(admitted.refused, admitted.integrity_errors)
        self.assertEqual(kept(admitted), [])


class OperatorAnswerRowTests(unittest.TestCase):
    """Explicit confirmations of IBKR events remain admissible. Ordinary
    volunteered words no longer produce lifecycle hints in NEXT_RUN."""

    CONFIRMATIONS = (
        ("rejected", "I rejected this saved instruction in IBKR."),
        ("deleted", "I deleted this saved instruction in IBKR."),
        ("expired", "I saw this saved instruction expire in IBKR."),
    )

    # The lifecycle row a verified create journals (run_host_cycle).
    CREATED = {
        "record_type": "lifecycle_event",
        "caused_by": ["cycle-receipt:c1"],
        "payload": {
            "recommendation_id": "c1",
            "event_id": "lifecycle:c1:instruction_created:101",
            "from_state": "recommended", "to_state": "instruction_created",
            "evidence_ids": [], "metadata": {"ibkr_instruction_id": "101"}},
    }

    def records(self, *extra):
        return [
            cycle_receipt("c1", status="recommended",
                          at="2026-10-26T15:00:00Z"),
            leg_create("c1", QWK_SELL, at="2026-10-26T14:28:00Z"),
            *extra,
            *accepted_read("c1", [QWK_SELL], as_of="2026-10-26T15:00:00Z"),
            *accepted_read("c2", [], as_of="2026-10-27T17:19:57Z"),
        ]

    def confirmation_row(self, answer, words, *, from_state="unknown"):
        """An explicit host input about an observed event, not a chat verdict
        converted into an instruction or a lifecycle state."""
        return {
            "recommendation_id": "c1",
            "event_id": f"lc-101-{answer}", "from_state": from_state,
            "to_state": answer, "evidence_ids": [],
            "metadata": {"ibkr_instruction_id": "101"},
            "evidence": [{"tool": "operator confirmation", "result": words}],
        }

    def test_explicit_confirmation_is_admitted_on_every_side_of_the_cutovers(self):
        for answer, words in self.CONFIRMATIONS:
            row = self.confirmation_row(answer, words)
            self.assertEqual(
                (row["from_state"], row["to_state"], row["metadata"],
                 row["evidence"]),
                ("unknown", answer, {"ibkr_instruction_id": "101"},
                 [{"tool": "operator confirmation", "result": words}]))
            for side, evidence_at, binding_at in (
                    ("before", FUTURE, FUTURE), ("between", PAST, FUTURE),
                    ("after", PAST, PAST)):
                with self.subTest(answer=answer, side=side), patch(
                        BINDING_PATCH, binding_at), patch(
                        EVIDENCE_PATCH, evidence_at):
                    admitted = admit(follow_up_cycle(row))
                    self.assertFalse(admitted.refused,
                                     admitted.integrity_errors)
                    self.assertEqual(admitted.data[
                        "instruction_lifecycle_updates"], [row])

    def test_explicit_confirmation_applies_to_the_recommendation_chain(self):
        """L46 still requires the actual chain's from_state. Retiring the
        display hint does not retire confirmation input or chain closure."""
        from .lifecycle import apply_from_state, event_from_mapping
        from .recommendations import summarise as open_recommendations

        records = self.records(self.CREATED)
        self.assertEqual(
            [row["cycle_id"] for row in open_recommendations(records)[
                "open"]], ["c1"])
        for answer, words in self.CONFIRMATIONS:
            row = self.confirmation_row(
                answer, words, from_state="instruction_created")
            self.assertEqual(
                (row["from_state"], row["to_state"]),
                ("instruction_created", answer))
            for side, evidence_at, binding_at in (
                    ("before", FUTURE, FUTURE), ("between", PAST, FUTURE),
                    ("after", PAST, PAST)):
                with self.subTest(answer=answer, side=side), patch(
                        BINDING_PATCH, binding_at), patch(
                        EVIDENCE_PATCH, evidence_at):
                    admitted = admit(follow_up_cycle(row))
                    self.assertFalse(admitted.refused,
                                     admitted.integrity_errors)
                    self.assertEqual(admitted.data[
                        "instruction_lifecycle_updates"], [row])
            recorded = {"record_type": "lifecycle_event",
                        "caused_by": ["cycle-receipt:c3"],
                        "payload": {**row,
                                    "event_id": f"lifecycle:{row['event_id']}"}}
            self.assertEqual(apply_from_state("recommended", [
                event_from_mapping(item["payload"])
                for item in (self.CREATED, recorded)]), answer)
            self.assertEqual(
                open_recommendations([*records, recorded])["open"], [])

    def test_volunteered_opinion_has_no_transition_hint_and_does_not_close_the_chain(self):
        from .recommendations import summarise as open_recommendations

        records = self.records(self.CREATED)
        words = "I expect more upside, so I disagree with this recommendation."
        answers, warnings = parse_instruction_answers(
            answer_line(answer="rejected", words=words))
        self.assertEqual(warnings, [])
        [row] = summarise(records, instruction_answers=answers)["open_instructions"]
        self.assertEqual(row["state"], "absent_from_listing")
        self.assertEqual(row["volunteered_words"]["words"], words)
        self.assertNotIn("operator_answer", row)
        self.assertNotRegex(row["record"], r"to_state \w+, from_state \w+")
        self.assertIn("not an IBKR outcome or a delete request", row["record"])
        self.assertEqual(
            [item["cycle_id"] for item in open_recommendations(records)["open"]],
            ["c1"])

    def test_operator_confirmation_cannot_replace_bound_order_or_trade_evidence(self):
        for state, code in (
                ("submitted", "instruction_submission_requires_account_orders"),
                ("executed", "instruction_execution_requires_account_trades")):
            row = self.confirmation_row(
                state, "I saw this instruction in IBKR.",
                from_state="instruction_created")
            candidate = follow_up_cycle(row)
            for side, evidence_at, binding_at in (
                    ("before", FUTURE, FUTURE), ("between", PAST, FUTURE),
                    ("after", PAST, PAST)):
                with self.subTest(state=state, side=side), patch(
                        BINDING_PATCH, binding_at), patch(EVIDENCE_PATCH, evidence_at):
                    self.assertIn(
                        f"{code}:0",
                        validate_input(candidate, f"{candidate['cycle_id']}.json",
                                       records=self.records(self.CREATED)))


def card_state(cards, instruction_id):
    for card in saved_cards(cards):
        for state in card["instruction_states"]:
            if state["instruction_id"] == instruction_id:
                return state["state"]
    return None


class ReadSideDerivationTests(unittest.TestCase):
    """Cards infer submitted or filled from the cycle's own account rows,
    with no host lifecycle row."""

    def later_read(self, orders=ORDERS, trades=(), saved_rows=()):
        return accepted_read(
            "cycle-later", list(saved_rows), as_of="2026-09-18T15:00:00Z",
            snapshot={"as_of": "2026-09-18T15:00:00Z",
                      "order_instructions": list(saved_rows),
                      "open_orders": list(orders), "trades": list(trades)})

    def test_a_working_order_of_a_gone_instruction_reads_transmitted(self):
        records = [*EARLIER_READ, *self.later_read(orders=ORDERS[:1])]
        cards = build_decision_cards(records)
        self.assertEqual(card_state(cards, "102"), "transmitted")
        self.assertEqual(card_state(cards, "104"), "absent_from_listing")

    def test_a_complete_fill_reads_filled(self):
        records = [*EARLIER_READ, *self.later_read(orders=(),
                                                   trades=FILLS_102)]
        self.assertEqual(card_state(build_decision_cards(records), "102"),
                         "filled")

    def test_nothing_is_inferred_without_proof(self):
        for later in (
            self.later_read(orders=[without(row, "conid") for row in ORDERS]),
            self.later_read(saved_rows=[SAVED_102, SAVED_104]),
        ):
            with self.subTest():
                records = [*EARLIER_READ, *later]
                self.assertEqual(derived_lifecycle_records(records), {})
                self.assertNotEqual(
                    card_state(build_decision_cards(records), "102"),
                    "transmitted")

    def test_twin_instructions_are_ambiguous(self):
        twin = {**SAVED_104, "contract_id_ex": COMBO_102}
        records = [
            *accepted_read("cycle-earlier", [twin, SAVED_102],
                           as_of="2026-09-17T15:00:00Z"),
            *self.later_read(orders=ORDERS[:1]),
        ]
        self.assertEqual(derived_lifecycle_records(records), {})

    def test_an_expired_twin_of_another_id_does_not_block(self):
        # 2026-10-27: instruction 112 (2026-10-09, long expired) had the
        # same QWK combo as 104; only 104 can own today's DAY order.
        old = {**SAVED_102, "id": "112",
               "creation_time": "2026-09-02T14:10:03Z",
               "expiration": "2026-09-09T14:10:03Z"}
        records = [
            *accepted_read("cycle-old", [old], as_of="2026-09-02T15:00:00Z"),
            *accepted_read("cycle-gap", [], as_of="2026-09-10T15:00:00Z"),
            *EARLIER_READ,
            *self.later_read(orders=ORDERS[:1]),
        ]
        cards = build_decision_cards(records)
        self.assertEqual(card_state(cards, "102"), "transmitted")
        stale = [*records[:4], *self.later_read(orders=ORDERS[:1])]
        self.assertEqual(derived_lifecycle_records(stale), {})

    def test_a_decision_epoch_reads_transmitted_too(self):
        create = create_event(
            "cycle-earlier", "102", instruction=deepcopy(SAVED_102),
            at="2026-09-17T14:10:04Z")
        records = [create, *EARLIER_READ, *self.later_read(orders=ORDERS[:1])]
        cards = build_decision_cards(records)
        states = [state for card in cards
                  for state in card.get("instruction_states") or ()
                  if state.get("instruction_id") == "102"]
        self.assertEqual([state["state"] for state in states], ["transmitted"])


# Desk validation round 8, L47: synthetic contracts A, B, D.
LEG_A, LEG_B, LEG_D = "7000001", "7000002", "7000004"
SINGLE_A = saved("201", LEG_A, "2026-09-17T10:00:00Z")
COMBO_AB = saved("202", f"0;;;{LEG_A}/1,{LEG_B}/-1", "2026-09-17T11:00:00Z")
COMBO_AD = saved("203", f"0;;;{LEG_A}/1,{LEG_D}/-1", "2026-09-17T12:00:00Z")
LEG_FILLS = [
    {"symbol": "XYZ", "side": side, "quantity": 1, "conid": conid,
     "trade_time": "2026-09-18T10:00:00Z"}
    for conid, side in ((LEG_A, "BUY"), (LEG_B, "SELL"), (LEG_D, "SELL"))
]


def executed_ids(records):
    return sorted(
        row["payload"]["metadata"]["ibkr_instruction_id"]
        for rows in derived_lifecycle_records(records).values()
        for row in rows if row["payload"]["to_state"] == "executed")


class FillAllocationTests(unittest.TestCase):
    """Desk validation round 8, L47: each trade row goes to one epoch."""

    def records(self, rows, *, trades=LEG_FILLS, before=()):
        return [
            *before,
            *accepted_read("cycle-earlier", list(rows),
                           as_of="2026-09-17T15:00:00Z"),
            *accepted_read("cycle-later", [], as_of="2026-09-18T15:00:00Z",
                           snapshot={"as_of": "2026-09-18T15:00:00Z",
                                     "order_instructions": [],
                                     "open_orders": [],
                                     "trades": list(trades)}),
        ]

    def test_one_fill_is_never_claimed_by_two_epochs(self):
        # Every epoch needs the one BUY A row; whatever the creation order,
        # exactly one of them gets it.
        times = ("2026-09-17T10:00:00Z", "2026-09-17T11:00:00Z",
                 "2026-09-17T12:00:00Z")
        for order in permutations(times):
            rows = [{**row, "creation_time": at} for row, at in zip(
                (SINGLE_A, COMBO_AB, COMBO_AD), order)]
            with self.subTest(order=order):
                self.assertEqual(len(executed_ids(self.records(rows))), 1)

    def test_a_confirmed_combo_takes_its_legs_before_a_newer_leg(self):
        newer_leg = {**SINGLE_A, "creation_time": "2026-09-17T13:00:00Z"}
        rows = [newer_leg, COMBO_AB]
        self.assertEqual(executed_ids(self.records(rows)), ["201"])
        confirmed = {
            "record_type": "lifecycle_event",
            "payload": {
                "event_id": "lc-202-executed", "recommendation_id": "c",
                "from_state": "submitted", "to_state": "executed",
                "metadata": {"ibkr_instruction_id": "202"},
                "evidence": [{"tool": "get account orders", "result": {
                    "conid": COMBO_AB["contract_id_ex"], "side": "BUY",
                    "quantity": 1, "status": "FILLED"}}],
            },
        }
        self.assertEqual(
            executed_ids([*self.records(rows), confirmed]), ["202"])

    def test_an_expired_draft_fills_only_if_transmitted_in_time(self):
        draft = {**COMBO_AB, "tif": "GTC",
                 "creation_time": "2026-09-01T10:00:00Z",
                 "expiration": "2026-09-08T10:00:00Z"}
        listed = accepted_read("cycle-draft", [draft],
                               as_of="2026-09-01T11:00:00Z")
        self.assertEqual(executed_ids(self.records([], before=listed)), [])
        order = {"symbol": "XYZ", "side": "BUY", "quantity": 1,
                 "status": "NEW", "conid": draft["contract_id_ex"]}
        for as_of, filled in (("2026-09-05T10:00:00Z", ["202"]),
                              ("2026-09-09T10:00:00Z", [])):
            transmitted = accepted_read(
                "cycle-orders", [], as_of=as_of,
                snapshot={"as_of": as_of, "order_instructions": [],
                          "open_orders": [order], "trades": []})
            with self.subTest(order_read=as_of):
                self.assertEqual(executed_ids(self.records(
                    [], before=[*listed, *transmitted])), filled)


class RepersistAfterCutoverTests(unittest.TestCase):
    """Every main pass over a post-cutover cycle with a kept and a dropped
    follow-up row stays clean."""

    def test_every_main_pass_stays_clean(self):
        temporary = tempfile.TemporaryDirectory(prefix="instruction-binding-")
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        inputs = root / "inputs"
        inputs.mkdir()
        journal = AuditJournal(root / "journal.jsonl")
        earlier = follow_up_cycle(saved_rows=[SAVED_104, SAVED_102],
                                  cycle_id="cycle-earlier", orders=[],
                                  trades=[])
        dropped = follow_up(result={"symbol": "QWK", "side": "BUY"},
                            event_id="lc-symbol-only")
        later = follow_up_cycle(follow_up(), dropped, cycle_id="cycle-later")
        for value in (earlier, later):
            (inputs / f"{value['cycle_id']}.json").write_text(
                json.dumps(value), encoding="utf-8")
        args = ["--input-dir", str(inputs), "--journal", str(journal.path)]
        with patch(BINDING_PATCH, PAST):
            self.assertEqual(main(args), 0)
            first = journal.read()
            self.assertEqual(main(args), 0)
            self.assertEqual(main(args), 0)
        events = [row["record_id"] for row in first
                  if row["record_type"] == "lifecycle_event"]
        self.assertEqual(events, ["lifecycle:lc-102-submitted"])
        self.assertEqual(
            [row for row in journal.read()
             if row["record_type"] == "lifecycle_event"],
            [row for row in first if row["record_type"] == "lifecycle_event"])
        self.assertEqual(
            [row for row in journal.read()
             if row["record_type"] == "host_input_refusal"], [])
        self.assertEqual(
            card_state(build_decision_cards(journal.read()), "104"),
            "transmitted")


if __name__ == "__main__":
    unittest.main()
