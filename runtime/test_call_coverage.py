"""Covered-call check (#416, desk validation round 6, L38).

The Mac's private call capacity (ops.call_coverage, a sidecar that is never
journaled) less the short calls and still-live call instructions decides
whether a call is covered. NEXT_RUN premium rows carry the word only; after
CALL_COVERAGE_CUTOVER_AT a verified create that sells a call to open on a
name the shares do not cover, or cannot be checked, is warned and its card
says do not transmit. Rolls net to zero and are never flagged; before the
cutover nothing changes. Synthetic data only.
"""
from copy import deepcopy
from datetime import date, datetime, timezone
import io
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import pytest
# Operator tooling (ops/) is not part of the shared core; these tests run where it is installed.
occ = pytest.importorskip("ops.call_coverage")
from . import call_coverage as cc
from .decision_cards import build_decision_cards
from .host_feedback import explain
from .test_book_hints import option, stock
from . import test_put_cash_coverage_cutover as put_tests
from .test_put_cash_coverage_cutover import (
    JOURNALED, PUT_CONTRACT, PUT_ID, STATEMENT, SAVED_PUT, book, canonical,
    new_option,
)
from .work_order import build_work_order

CUTOVER_PATCH = "runtime.call_coverage.CALL_COVERAGE_CUTOVER_AT"
PAST = "2026-09-01T00:00:00Z"
FIXTURE_NOW = datetime(2026, 9, 17, 16, tzinfo=timezone.utc)
SHORT = "call_not_covered:short"
OLD_CALL = "555"
SECOND_ID = "602"
SECOND_CONTRACT = "444@SMART"


def capacity(free=None, *, problem=None, rights=None, day=STATEMENT):
    rows = {}
    if problem:
        rows["QWK"] = {"problem": problem}
    elif free is not None:
        rows["QWK"] = {"free_shares": float(free)}
    return cc.capacity_payload(day, rows, rights or {})


def call_sale(quantity=1):
    value = new_option(right="Call", phrase=False)
    for row in value["order_instruction_activity"]:
        if row["operation"] == "create":
            row["request"]["quantity"] = quantity
    value["decision"]["instruction"]["quantity"] = quantity
    return value


def call_roll(*, old_right=True):
    """One BUY combo: buy to close the held call, sell to open a later one,
    same quantity."""
    value = new_option(right="Call", phrase=False, action="ROLL", side="BUY")
    combo = f"0;;;{OLD_CALL}@SMART/1,{PUT_CONTRACT}/-1"
    for row in value["order_instruction_activity"]:
        if row["operation"] == "create":
            row["request"]["contract_id_ex"] = combo
    instruction = value["decision"]["instruction"]
    instruction.update(contract_id_ex=combo, contract_description=(
        "Buy to close QWK Dec18'27 40 Call; sell to open QWK Dec18'28 45 "
        "Call"), legs=[
            {"action": "BUY_TO_CLOSE", "side": "BUY",
             "contract_id_ex": f"{OLD_CALL}@SMART", "quantity": 1,
             **({"right": "C"} if old_right else {})},
            {"action": "SELL_TO_OPEN", "side": "SELL",
             "contract_id_ex": PUT_CONTRACT, "quantity": 1, "right": "C"},
        ])
    return value


def second_call(value):
    """The same fixture cycle selling another call, instruction 602."""
    value = deepcopy(value)
    saved = {**SAVED_PUT, "id": SECOND_ID, "contract_id_ex": SECOND_CONTRACT}
    create, get = value["order_instruction_activity"]
    create["request"]["contract_id_ex"] = SECOND_CONTRACT
    create.update(result={"id": SECOND_ID}, instruction_id=SECOND_ID)
    get["result"] = {"instructions": [deepcopy(saved)]}
    value["order_instructions"] = [deepcopy(saved)]
    value["snapshot"]["order_instructions"] = [deepcopy(saved)]
    value["decision"]["ibkr_instruction_id"] = SECOND_ID
    value["decision"]["instruction"].update(
        contract_id_ex=SECOND_CONTRACT,
        contract_description="QWK Dec18'28 45 Call")
    return value


class Fixture(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="call-coverage-")
        self.addCleanup(temporary.cleanup)
        self.state = Path(temporary.name) / "state"

    def checked(self, value, payload, records=None):
        """The warnings with ``payload`` as the only sidecar (a fresh state
        dir each call: a sidecar is written once per date)."""
        self.checks = getattr(self, "checks", 0) + 1
        state = self.state / str(self.checks)
        if payload is not None:
            cc.write_capacity(state, payload)
        with patch(CUTOVER_PATCH, PAST):
            return cc.call_coverage_warnings(
                value, book("covered") if records is None else records,
                state_dir=state)


class AdmissionTests(Fixture):
    def test_a_covered_call_passes(self):
        self.assertEqual(self.checked(call_sale(), capacity(100)), [])
        self.assertEqual(self.checked(canonical(call_sale()), capacity(100)),
                         [])

    def test_an_uncovered_call_is_flagged_short(self):
        self.assertEqual(self.checked(call_sale(2), capacity(150)),
                         [f"{SHORT}:QWK:{PUT_ID}"])

    def test_a_name_the_book_does_not_hold_is_short(self):
        payload = cc.capacity_payload(STATEMENT, {"XYZ": {
            "free_shares": 500.0}}, {})
        self.assertEqual(self.checked(call_sale(), payload),
                         [f"{SHORT}:QWK:{PUT_ID}"])

    def test_two_calls_in_one_cycle_are_netted_together(self):
        value = call_sale()
        value["order_instruction_activity"].insert(1, {
            **deepcopy(value["order_instruction_activity"][0]),
            "result": {"id": SECOND_ID}, "instruction_id": SECOND_ID,
        })
        value["order_instruction_activity"][1]["request"][
            "contract_id_ex"] = PUT_CONTRACT
        value["order_instruction_activity"][-1]["result"][
            "instructions"].append({**SAVED_PUT, "id": SECOND_ID})
        self.assertEqual(self.checked(value, capacity(150)), [
            f"{SHORT}:QWK:{PUT_ID}", f"{SHORT}:QWK:{SECOND_ID}"])
        self.assertEqual(self.checked(value, capacity(200)), [])

    def test_a_roll_is_never_flagged(self):
        rights = {OLD_CALL: "C"}
        for name, value in (("legs name both rights", call_roll()), (
                "the book knows the held call", call_roll(old_right=False))):
            with self.subTest(name):
                self.assertEqual(self.checked(value, capacity(
                    0, rights=rights)), [])

    def test_a_bought_call_that_closes_nothing_offsets_nothing(self):
        value = call_roll()
        legs = value["decision"]["instruction"]["legs"]
        legs[0]["action"] = "BUY_TO_OPEN"
        self.assertEqual(self.checked(value, capacity(0)),
                         [f"{SHORT}:QWK:{PUT_ID}"])

    def test_a_roll_leg_no_source_reads_is_unknown_not_netted(self):
        self.assertEqual(
            self.checked(call_roll(old_right=False), capacity(0)),
            [f"call_coverage_unknown:right_unknown:QWK:{PUT_ID}"])

    def test_closes_puts_and_shares_are_not_call_sales(self):
        cases = {
            "put": new_option(right="Put"),
            "buy to close": new_option(right="Call", action="BUY_TO_CLOSE",
                                       side="BUY"),
            "sell to close": new_option(right="Call",
                                        action="SELL_TO_CLOSE"),
        }
        for name, value in cases.items():
            with self.subTest(name):
                self.assertEqual(self.checked(value, capacity(0)), [])

    def test_unknown_book_is_flagged_unknown(self):
        cases = (
            ("no_private_book", None, None),
            ("no_capacity", None, ()),
            ("no_current_statement", capacity(100), [
                {**row, "payload": {**row["payload"],
                                    "statement_date": "2026-09-10"}}
                for row in book("covered")]),
            ("multi_account", capacity(problem="multi_account"), None),
        )
        for reason, payload, records in cases:
            with self.subTest(reason):
                if reason == "no_private_book":
                    with patch(CUTOVER_PATCH, PAST):
                        found = cc.call_coverage_warnings(
                            call_sale(), book("covered"), state_dir=None)
                elif reason == "no_capacity":
                    found = self.checked(call_sale(), None)
                else:
                    found = self.checked(call_sale(), payload, records)
                self.assertEqual(found, [
                    f"call_coverage_unknown:{reason}:QWK:{PUT_ID}"])

    def test_the_sidecar_bound_is_the_statement_known_by_as_of(self):
        late = [{**row, "created_at": "2026-09-17T20:00:00+00:00"}
                for row in book("covered")]
        self.assertEqual(self.checked(call_sale(), capacity(100), late), [
            f"call_coverage_unknown:no_current_statement:QWK:{PUT_ID}"])

    def test_before_the_cutover_nothing_is_checked(self):
        cc.write_capacity(self.state, capacity(0))
        self.assertEqual(cc.call_coverage_warnings(
            call_sale(), book("covered"), state_dir=self.state), [])
        with patch(CUTOVER_PATCH, PAST):
            self.assertEqual(cc.call_coverage_warnings(
                call_sale(), book("covered"), state_dir=self.state),
                [f"{SHORT}:QWK:{PUT_ID}"])
        self.assertEqual(cc.call_coverage_warnings(
            call_sale(), book("covered"), state_dir=None), [])

    def test_guidance_names_the_flag_and_the_fix(self):
        entry = explain(f"{SHORT}:QWK:{PUT_ID}")
        self.assertEqual(entry["code"], "call_not_covered")
        self.assertIn(cc.SHORT_FLAG, entry["means"])
        self.assertIn("delete that instruction", entry["fix"])
        entry = explain(f"call_coverage_unknown:no_capacity:QWK:{PUT_ID}")
        self.assertIn(cc.UNKNOWN_FLAG, entry["means"])


def harness():
    """The put backstop's staging-and-executor harness (its tests are not
    re-run here)."""
    end_to_end = put_tests.EndToEndTests()
    end_to_end.setUp()
    return end_to_end


class CardTests(unittest.TestCase):
    def test_a_flagged_call_carries_its_reason_on_card_and_digest(self):
        from .test_operator_digest import digest

        for code, flag in (("call_not_covered", cc.SHORT_FLAG),
                           ("call_coverage_unknown", cc.UNKNOWN_FLAG)):
            with self.subTest(code):
                records = put_tests.ReadSideTests().records(code=code)
                [card] = [card for card in build_decision_cards(records)
                          if card.get("transmit_flag")]
                self.assertEqual(card["transmit_flag"], flag)
                self.assertIn(f"Instruction 109: {flag} (FEEDBACK admission "
                              f"{code}).", digest(records=records).text)


class LiveReservationTests(Fixture):
    """Saved and working call instructions already reserve the shares."""

    def records_with_live_call(self):
        end_to_end = harness()
        self.addCleanup(end_to_end.doCleanups)
        with patch(CUTOVER_PATCH, "2099-01-01T00:00:00Z"):
            _name, journal = end_to_end.stage_and_run(call_sale(), "covered")
        # Journaled before the next cycle's as_of.
        return [{**record, "created_at": JOURNALED}
                for record in journal.read()]

    def test_a_live_call_instruction_reserves_its_shares(self):
        records = self.records_with_live_call()
        value = second_call(call_sale())
        self.assertEqual(self.checked(value, capacity(100), records),
                         [f"{SHORT}:QWK:{SECOND_ID}"])
        self.assertEqual(self.checked(value, capacity(200), records), [])
        reserved, unattributed = cc.live_reservations(
            records, at=FIXTURE_NOW, statement_date=STATEMENT,
            rights=cc.journal_rights(records))
        self.assertEqual((reserved, unattributed), ({"QWK": (1.0, 1.0)},
                                                    False))

    def test_next_run_words_count_live_calls_and_publish_no_quantity(self):
        records = self.records_with_live_call()
        for free, word in ((150, "short"), (200, "covered")):
            with self.subTest(free=free):
                state = self.state / str(free)
                cc.write_capacity(state, capacity(free))
                summary = cc.call_coverage_summary(
                    records, state_dir=state, now=FIXTURE_NOW)
                self.assertEqual(summary, {"statement_date": STATEMENT,
                                           "underlyings": {"QWK": word}})


class NextRunTests(unittest.TestCase):
    def feed(self, *, call_coverage, statement=STATEMENT):
        return {
            "book_feed": {"status": "ok", "statement_date": statement,
                          "reason": None},
            "premium_hints": [
                {"type": "covered_call_capacity", "underlying": "QWK"},
                {"type": "covered_call_capacity", "underlying": "XYZ"},
            ],
            "call_coverage": call_coverage,
        }

    def test_premium_rows_carry_the_word_and_no_quantity(self):
        order = build_work_order(now=FIXTURE_NOW, book_feed=self.feed(
            call_coverage={"statement_date": STATEMENT, "underlyings": {
                "QWK": "covered", "XYZ": "short", "ABC": "covered"}}))
        self.assertEqual(order["premium_hints"], [
            {"type": "covered_call_capacity", "underlying": "QWK",
             "call_coverage": "covered"},
            {"type": "covered_call_capacity", "underlying": "XYZ",
             "call_coverage": "short"},
        ])
        self.assertNotIn("call_coverage", order["book_feed"])
        published = json.dumps([order["premium_hints"], order["book_feed"]])
        self.assertIsNone(re.search(r"\d", published.replace(STATEMENT, "")))

    def test_stale_missing_or_malformed_checks_read_unknown(self):
        cases = {
            "no check": None,
            "older statement": {"statement_date": "2026-09-15",
                                "underlyings": {"QWK": "covered"}},
            "a quantity": {"statement_date": STATEMENT,
                           "underlyings": {"QWK": 3}},
        }
        for name, check in cases.items():
            with self.subTest(name):
                order = build_work_order(now=FIXTURE_NOW, book_feed=self.feed(
                    call_coverage=check))
                self.assertEqual({row["call_coverage"]
                                  for row in order["premium_hints"]},
                                 {"unknown"})
        stale = build_work_order(
            now=datetime(2026, 9, 25, 16, tzinfo=timezone.utc),
            book_feed=self.feed(call_coverage={
                "statement_date": STATEMENT,
                "underlyings": {"QWK": "covered"}}))
        self.assertEqual({row["call_coverage"]
                          for row in stale["premium_hints"]}, {"unknown"})


class PrivateCapacityTests(unittest.TestCase):
    def test_free_shares_problems_and_rights_from_the_snapshot(self):
        payload = occ.derive_call_capacity({"position_snapshots": [
            stock("AAA", 300), {**option("AAA", "C", -2), "conid": "71"},
            stock("BBB", 100), option("BBB", "C", -1, multiplier=150.0),
            stock("CCC", 200, account="A"), stock("CCC", 100, account="B"),
            stock("DDD", 50), {**option("EEE", "P", -1), "conid": "72"},
        ]})
        self.assertEqual(payload["statement_date"], "2026-10-26")
        self.assertEqual(payload["underlyings"], {
            "AAA": {"free_shares": 100.0},
            "BBB": {"problem": "nonstandard_multiplier"},
            "CCC": {"problem": "multi_account"},
            "DDD": {"free_shares": 50.0},
            "EEE": {"free_shares": 0.0},
        })
        self.assertEqual(payload["option_rights"], {"71": "C", "72": "P"})

    def test_the_sidecar_is_private_written_once_and_never_logged(self):
        payload = occ.derive_call_capacity({"position_snapshots": [
            stock("AAA", 300)]})

        class Book:
            tables = {"position_snapshots": [stock("AAA", 300)]}

        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            line = occ.write_after_rebuild((Book(),), date(2026, 10, 26),
                                           state)
            self.assertIsNone(re.search(r"AAA|300", line))
            path = cc.capacity_path(state, "2026-10-26")
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(os.stat(path.parent).st_mode),
                             0o700)
            self.assertEqual(cc.load_capacity(state, "2026-10-26"), payload)
            cc.write_capacity(state, cc.capacity_payload(
                "2026-10-26", {"AAA": {"free_shares": 0.0}}, {}))
            self.assertEqual(cc.load_capacity(state, "2026-10-26"), payload)
            self.assertEqual(
                occ.write_after_rebuild((Book(),), date(2026, 10, 27), state),
                "call capacity skipped: snapshot_not_current")
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(occ.main(["--root", "/nonexistent"]), 1)

    def test_only_the_primary_executor_reads_the_private_book(self):
        self.assertIsNone(cc.private_state_dir(
            "local_primary", canonical_journal=False))
        self.assertIsNone(cc.private_state_dir(
            "azure_fallback", canonical_journal=True))
        self.assertIsNotNone(cc.private_state_dir(
            "local_primary", canonical_journal=True))


class EndToEndTests(unittest.TestCase):
    """The executor flags the call on its receipt and card, and re-persists
    idempotently."""

    def setUp(self):
        self.run = harness()
        self.addCleanup(self.run.doCleanups)
        self.state = self.run.root / "flex-state"

    def test_an_uncovered_call_is_kept_flagged_and_safe_to_re_persist(self):
        cc.write_capacity(self.state, capacity(50))
        with patch(CUTOVER_PATCH, PAST), patch(
                "runtime.run_host_cycle.private_state_dir",
                lambda *_args, **_kwargs: self.state):
            _name, journal = self.run.stage_and_run(call_sale(), "covered")
            receipt = self.run.receipt(journal)
            self.assertEqual(receipt["status"], "completed")
            self.assertIn(f"{SHORT}:QWK:{PUT_ID}",
                          receipt["admission_warnings"])
            [card] = [card for card in build_decision_cards(journal.read())
                      if PUT_ID in card["instruction_ids"]]
            self.assertEqual(card["transmit_flag"], cc.SHORT_FLAG)
            feedback, next_run = self.run.outputs()
            self.assertIn("call_not_covered", [
                row["code"] for row in feedback["admission"][
                    "quality_warnings"]])
            self.assertIn(cc.SHORT_FLAG, [
                row.get("transmit_flag") for row in next_run["open_cards"]])
            before = [record["record_hash"] for record in journal.read()]
            self.assertEqual(self.run.run_pass(), 0)
            self.assertEqual([record["record_hash"] for record in
                              journal.read()][:len(before)], before)
            self.assertEqual(self.run.receipt(journal), receipt)

    def test_a_covered_call_has_no_flag(self):
        cc.write_capacity(self.state, capacity(100))
        with patch(CUTOVER_PATCH, PAST), patch(
                "runtime.run_host_cycle.private_state_dir",
                lambda *_args, **_kwargs: self.state):
            _name, journal = self.run.stage_and_run(call_sale(), "covered")
        for card in build_decision_cards(journal.read()):
            self.assertNotIn("transmit_flag", card)

    def test_before_the_cutover_the_receipt_is_unchanged(self):
        cc.write_capacity(self.state, capacity(0))
        with patch("runtime.run_host_cycle.private_state_dir",
                   lambda *_args, **_kwargs: self.state):
            _name, journal = self.run.stage_and_run(call_sale(), "covered")
        self.assertFalse(any(
            str(code).startswith(("call_not_covered", "call_coverage"))
            for code in self.run.receipt(journal).get("admission_warnings")
            or ()))


if __name__ == "__main__":
    unittest.main()
