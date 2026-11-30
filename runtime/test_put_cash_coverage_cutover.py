"""Admission backstop for the put cash-coverage rule.

After PUT_CASH_COVERAGE_CUTOVER_AT a cycle that creates a new short put
without a covered NEXT_RUN word and the covered phrase is kept with a
put_cash_coverage_violation warning; its decision card says do not transmit.
Every verified single-contract SELL create is checked, not only the
decision's; one whose put or call no source reads is kept with
put_cash_coverage_right_unknown and flagged too. Rolls, calls, shares and
closing trades are never checked; before the cutover nothing changes.
Synthetic data only.
"""
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from . import book_events as be
from .admission_policy import (
    admit_with_quarantine,
    normalize_opportunity_research_state_shape,
    quarantine_quality_errors,
)
from .audit_store import AuditJournal
from .decision_cards import build_decision_cards, open_cards_for_work_order
from .engine import canonical_json, make_record
from .host_feedback import explain
from .put_cash_coverage_cutover import (
    RIGHT_UNKNOWN_FLAG,
    TRANSMIT_FLAG,
    put_cash_coverage_errors,
)
from .run_host_cycle import _admit_host_input, main, validate_input
from .semantic_candidate import build_semantic_candidate
from .staged_intake import process_staging
from .test_instruction_run_leniency import CYCLE_ID, instruction_run
from .work_order import build_work_order, put_cash_coverage_word

CUTOVER_PATCH = (
    "runtime.put_cash_coverage_cutover.PUT_CASH_COVERAGE_CUTOVER_AT"
)
# Before the fixture's as_of (2026-09-17T16:00Z, Thursday noon in New York).
PAST = "2026-09-01T00:00:00Z"
# Wednesday: the newest statement a daily fetch can have stored by then.
STATEMENT = "2026-09-16"
JOURNALED = "2026-09-17T07:00:00+00:00"
CODE = "put_cash_coverage_violation"
PUT_ID = "601"
PUT_CONTRACT = "333@SMART"
SAVED_PUT = {
    "id": PUT_ID, "contract_id_ex": PUT_CONTRACT, "side": "SELL",
    "quantity": 1, "order_type": "LIMIT", "limit_price": 2.1, "tif": "DAY",
    "symbol": "QWK",
}
PHRASE = "cash coverage: covered per Mac check"
UNKNOWN = "put_cash_coverage_right_unknown"
SECOND_ID = "602"
SECOND_CONTRACT = "444@SMART"


def new_option(*, right="Put", phrase=True, action="SELL_TO_OPEN",
               side="SELL"):
    """instruction_run turned into one new option: create, then a get that
    lists it, and the recommended decision.instruction."""
    value = instruction_run()
    saved = {**SAVED_PUT, "side": side}
    value["order_instructions"] = [deepcopy(saved)]
    value["snapshot"]["order_instructions"] = [deepcopy(saved)]
    for row in value["evidence_calls"]:
        if row["producer"] == "saved_instructions":
            row["call"]["result"] = {"order_instructions": [deepcopy(saved)]}
    create, get = value["order_instruction_activity"]
    create.update({
        "request": {
            "contract_id_ex": PUT_CONTRACT, "side": side, "quantity": 1,
            "order_type": "LIMIT", "limit_price": 2.1,
            "time_in_force": "DAY",
        },
        "result": {"id": PUT_ID},
        "instruction_id": PUT_ID,
    })
    get["result"] = {"instructions": [deepcopy(saved)]}
    line = "Sell one long-dated option at a strike I would own."
    value["decision"].update({
        "rationale": "Sell one long-dated QWK option for premium.",
        "ibkr_instruction_id": PUT_ID,
        "instruction": {
            "action": action,
            "symbol": "QWK",
            "contract_id_ex": PUT_CONTRACT,
            "contract_description": f"QWK Dec18'28 40 {right}",
            "quantity": 1,
            "order_type": "LIMIT",
            "limit_price": 2.1,
            "time_in_force": "DAY",
            "rationale_one_line": f"{line} {PHRASE}." if phrase else line,
            "review_condition": "Refresh the quote before transmitting.",
            "rollback_condition": "Withdraw if the premium halves.",
        },
    })
    return value


def with_second_sell(value, *, contract=SECOND_CONTRACT):
    """A second verified single-contract SELL create beside the decision's
    (its id listed by the same later get and the saved listing)."""
    saved = {**SAVED_PUT, "id": SECOND_ID, "contract_id_ex": contract}
    activity = value["order_instruction_activity"]
    create = deepcopy(activity[0])
    create.update({
        "request": {**create["request"], "contract_id_ex": contract},
        "result": {"id": SECOND_ID},
        "instruction_id": SECOND_ID,
    })
    activity.insert(1, create)
    activity[-1]["result"]["instructions"].append(deepcopy(saved))
    value["order_instructions"].append(deepcopy(saved))
    value["snapshot"]["order_instructions"].append(deepcopy(saved))
    for row in value["evidence_calls"]:
        if row["producer"] == "saved_instructions":
            row["call"]["result"]["order_instructions"].append(deepcopy(saved))
    return value


def with_chain(value, *, puts=(), calls=()):
    """The cycle's own option-chain read (IBKR get_option_data shape)
    listing these contracts."""
    value["research"][0]["tool_calls"][0]["result"] = {"contracts": [
        *({"strike": "40", "put_contract_id_ex": contract,
           "put_description": "QWK DEC 18 '28 40 Put"} for contract in puts),
        *({"strike": "40", "call_contract_id_ex": contract,
           "call_description": "QWK DEC 18 '28 40 Call"}
          for contract in calls),
    ]}
    return value


def book(status, *, created_at=JOURNALED, day=STATEMENT):
    """The Mac's journaled feed and coverage records for one statement."""
    checked = datetime(2026, 9, 17, 7, 0, tzinfo=timezone.utc)
    feed = be.feed_payload("ok", day, None, checked)
    coverage = be.coverage_payload(day, status)
    return [
        {"record_id": f"book-feed:{feed['status_id']}",
         "record_type": be.FEED_KIND, "created_at": created_at,
         "payload": feed},
        {"record_id": f"book-put-cash-coverage:{coverage['coverage_id']}",
         "record_type": be.COVERAGE_KIND, "created_at": created_at,
         "payload": coverage},
    ]


def canonical(value):
    return build_semantic_candidate(
        value, filename=f"{CYCLE_ID}.semantic.json").canonical


def admit(value, records):
    data = canonical(value)
    return data, admit_with_quarantine(
        data, data, validate=lambda candidate: validate_input(
            candidate, f"{CYCLE_ID}.json", records=records))


def violations(result):
    return [code for code in result.quality_warnings if code.startswith(CODE)]


class AdmissionTests(unittest.TestCase):
    def test_a_new_short_put_without_covered_is_warned_not_refused(self):
        with patch(CUTOVER_PATCH, PAST):
            data, result = admit(new_option(), book("short"))
        self.assertFalse(result.refused, result.integrity_errors)
        expected = f"{CODE}:short:phrase_present:{PUT_ID}"
        self.assertEqual(violations(result), [expected])
        self.assertIn(
            {"error": expected, "code": CODE, "action": "warned_only"},
            result.quarantine_actions)
        # Nothing is dropped: the instruction and its evidence stay.
        self.assertEqual(
            result.data, normalize_opportunity_research_state_shape(data))

    def test_covered_with_the_phrase_is_clean(self):
        with patch(CUTOVER_PATCH, PAST):
            _data, result = admit(new_option(), book("covered"))
        self.assertFalse(result.refused, result.integrity_errors)
        self.assertEqual(violations(result), [])

    def test_each_missing_condition_is_named(self):
        cases = (
            ("covered", False, "covered:phrase_missing"),
            ("unknown", True, "unknown:phrase_present"),
            ("short", False, "short:phrase_missing"),
        )
        for status, phrase, detail in cases:
            with self.subTest(status=status, phrase=phrase), \
                    patch(CUTOVER_PATCH, PAST):
                _data, result = admit(new_option(phrase=phrase), book(status))
                self.assertEqual(violations(result),
                                 [f"{CODE}:{detail}:{PUT_ID}"])

    def test_the_phrase_check_ignores_case_and_spacing(self):
        value = new_option(phrase=False)
        value["decision"]["instruction"]["rationale_one_line"] += (
            " Cash  coverage: COVERED per mac check")
        with patch(CUTOVER_PATCH, PAST):
            _data, result = admit(value, book("covered"))
        self.assertEqual(violations(result), [])

    def test_bound_to_what_was_journaled_by_the_cycles_as_of(self):
        # A covered record the Mac journaled after the host's as_of was not
        # in any NEXT_RUN the host could read: the bound word is unknown,
        # and appending it later never changes a re-admission.
        late = book("covered", created_at="2026-09-17T16:00:01+00:00")
        no_feed = [{"record_type": "cycle_receipt", "created_at": JOURNALED,
                    "payload": {}}]
        with patch(CUTOVER_PATCH, PAST):
            first = put_cash_coverage_errors(canonical(new_option()), late)
            self.assertEqual(first, [f"{CODE}:unknown:phrase_present:{PUT_ID}"])
            self.assertEqual(
                put_cash_coverage_errors(canonical(new_option()), no_feed),
                first)
            on_time = book("short") + late
            self.assertEqual(
                put_cash_coverage_errors(canonical(new_option()), on_time),
                [f"{CODE}:short:phrase_present:{PUT_ID}"])

    def test_a_statement_no_longer_current_reads_unknown(self):
        with patch(CUTOVER_PATCH, PAST):
            _data, result = admit(new_option(), book("covered",
                                                     day="2026-09-15"))
        self.assertEqual(violations(result),
                         [f"{CODE}:unknown:phrase_present:{PUT_ID}"])

    def test_rolls_calls_and_closing_trades_are_never_checked(self):
        cases = {
            "roll combo": instruction_run(),
            "covered call": new_option(right="Call", phrase=False),
            "buy to close": new_option(action="BUY_TO_CLOSE", side="BUY",
                                       phrase=False),
            "sell to close": new_option(action="SELL_TO_CLOSE", phrase=False),
        }
        for name, value in cases.items():
            with self.subTest(name), patch(CUTOVER_PATCH, PAST):
                _data, result = admit(value, book("short"))
                self.assertFalse(result.refused, result.integrity_errors)
                self.assertEqual(violations(result), [])

    def test_an_unverified_create_is_not_a_new_short_put(self):
        value = new_option()
        value["order_instruction_activity"].reverse()
        with patch(CUTOVER_PATCH, PAST):
            self.assertEqual(
                put_cash_coverage_errors(canonical(value), book("short")), [])

    def test_before_the_cutover_nothing_changes(self):
        for status in ("short", "covered"):
            with self.subTest(status=status):
                _data, result = admit(new_option(phrase=False), book(status))
                self.assertEqual(violations(result), [])
                with patch(
                    "runtime.run_host_cycle.put_cash_coverage_errors",
                    lambda *_args, **_kwargs: [],
                ):
                    _data, without = admit(new_option(phrase=False),
                                           book(status))
                self.assertEqual(result.quality_warnings,
                                 without.quality_warnings)
                self.assertEqual(result.quarantine_actions,
                                 without.quarantine_actions)
                self.assertEqual(result.data, without.data)

    def test_the_recorded_warning_replays_as_a_no_op(self):
        # run_host_cycle's recovery replays the receipt's quarantine errors.
        with patch(CUTOVER_PATCH, PAST):
            data, result = admit(new_option(), book("short"))
        replayed, actions = quarantine_quality_errors(
            normalize_opportunity_research_state_shape(data),
            [row["error"] for row in result.quarantine_actions])
        self.assertEqual(replayed, result.data)
        self.assertEqual({row["action"] for row in actions
                          if row["code"] == CODE}, {"warned_only"})

    def test_guidance_tells_the_host_to_delete_unless_covered(self):
        entry = explain(f"{CODE}:short:phrase_present:{PUT_ID}")
        self.assertEqual(entry["code"], CODE)
        self.assertEqual(entry["detail"], f"short:phrase_present:{PUT_ID}")
        self.assertIn(TRANSMIT_FLAG, entry["means"])
        self.assertIn("delete that instruction", entry["fix"])
        self.assertIn('unless NEXT_RUN book_feed.put_cash_coverage is now '
                      '"covered"', entry["fix"])


class EveryCreateTests(unittest.TestCase):
    """L28 (desk validation round 4): the right is read from every source
    for every verified SELL create, and an unreadable one is not passed."""

    def warnings(self, value, status="short"):
        with patch(CUTOVER_PATCH, PAST):
            _data, result = admit(value, book(status))
        self.assertFalse(result.refused, result.integrity_errors)
        return sorted(code for code in result.quality_warnings
                      if code.startswith(("put_cash_coverage",)))

    def test_a_second_put_beside_a_covered_call_is_flagged(self):
        call = new_option(right="Call", phrase=False)
        self.assertEqual(
            self.warnings(with_chain(with_second_sell(call),
                                     puts=[SECOND_CONTRACT])),
            [f"{CODE}:short:phrase_missing:{SECOND_ID}"])
        self.assertEqual(self.warnings(with_second_sell(
            new_option(right="Call", phrase=False))),
            [f"{UNKNOWN}:short:phrase_missing:{SECOND_ID}"])
        self.assertEqual(self.warnings(with_chain(
            with_second_sell(new_option(right="Call", phrase=False)),
            calls=[SECOND_CONTRACT])), [])

    def test_a_put_named_by_symbol_and_conid_only(self):
        def bare():
            value = new_option()
            value["decision"]["instruction"]["contract_description"] = "QWK"
            return value

        self.assertEqual(self.warnings(bare()),
                         [f"{UNKNOWN}:short:phrase_present:{PUT_ID}"])
        self.assertEqual(
            self.warnings(with_chain(bare(), puts=[PUT_CONTRACT])),
            [f"{CODE}:short:phrase_present:{PUT_ID}"])
        self.assertEqual(
            self.warnings(with_chain(bare(), calls=[PUT_CONTRACT])), [])
        self.assertEqual(self.warnings(new_option(right="")),
                         [f"{UNKNOWN}:short:phrase_present:{PUT_ID}"])

    def test_a_put_on_any_source_wins(self):
        # The host calls it a call; the chain read says the conid is a put.
        self.assertEqual(
            self.warnings(with_chain(new_option(right="Call"),
                                     puts=[PUT_CONTRACT])),
            [f"{CODE}:short:phrase_present:{PUT_ID}"])

    def test_any_action_word_but_a_close_is_opening(self):
        for action in ("SELL_OPEN", "WRITE", "SELL", "Sell to open"):
            with self.subTest(action=action):
                self.assertEqual(self.warnings(new_option(action=action)),
                                 [f"{CODE}:short:phrase_present:{PUT_ID}"])
        for action in ("SELL_TO_CLOSE", "STC", "sell to close"):
            with self.subTest(action=action):
                self.assertEqual(self.warnings(new_option(action=action)), [])

    def test_shares_are_not_checked(self):
        named = new_option()
        named["decision"]["instruction"]["contract_description"] = (
            "QWK shares")
        classed = new_option()
        classed["decision"]["instruction"].update(
            {"contract_description": "QWK", "asset_class": "STK"})
        for value in (named, classed):
            self.assertEqual(self.warnings(value), [])

    def test_covered_with_the_phrase_clears_an_unreadable_right(self):
        value = with_second_sell(new_option())
        self.assertEqual(self.warnings(value, "covered"), [])
        self.assertEqual(self.warnings(with_second_sell(new_option()),
                                       "unknown"),
                         [f"{UNKNOWN}:unknown:phrase_present:{SECOND_ID}",
                          f"{CODE}:unknown:phrase_present:{PUT_ID}"])

    def test_a_b8_recreate_re_stages_and_is_not_checked(self):
        from .test_instruction_evidence_cutover import (
            CUTOVER_PATCH as EVIDENCE_PATCH, ExpiryRecreateTests,
        )

        data, _original = ExpiryRecreateTests().recreate()
        with patch(CUTOVER_PATCH, PAST), patch(EVIDENCE_PATCH, PAST):
            self.assertEqual(put_cash_coverage_errors(data, ()), [])
            data["instruction_expiry_decisions"][0]["decision"] = "let_expire"
            self.assertEqual(put_cash_coverage_errors(data, ()),
                             [f"{UNKNOWN}:unknown:phrase_missing:202"])

    def test_before_the_cutover_no_create_is_checked(self):
        for value in (with_second_sell(new_option(right="Call")),
                      new_option(action="SELL_OPEN")):
            with self.subTest(value=value["decision"]["instruction"]):
                _data, result = admit(value, book("short"))
                self.assertEqual(
                    [code for code in result.quality_warnings
                     if code.startswith("put_cash_coverage")], [])

    def test_the_unknown_warning_replays_as_a_no_op(self):
        with patch(CUTOVER_PATCH, PAST):
            data, result = admit(with_second_sell(new_option()),
                                 book("short"))
        replayed, actions = quarantine_quality_errors(
            normalize_opportunity_research_state_shape(data),
            [row["error"] for row in result.quarantine_actions])
        self.assertEqual(replayed, result.data)
        self.assertEqual({row["action"] for row in actions
                          if row["code"] in (CODE, UNKNOWN)},
                         {"warned_only"})

    def test_guidance_names_the_sources_and_the_flag(self):
        entry = explain(f"{UNKNOWN}:short:phrase_missing:{SECOND_ID}")
        self.assertEqual(entry["code"], UNKNOWN)
        self.assertIn(RIGHT_UNKNOWN_FLAG, entry["means"])
        self.assertIn("option-chain or quote", entry["means"])
        self.assertIn("contract_description", entry["fix"])


class WorkOrderWordTests(unittest.TestCase):
    def test_the_bound_word_is_the_one_next_run_publishes(self):
        def summary(status, day=STATEMENT, feed_status="ok"):
            return {"book_feed": {"status": feed_status, "statement_date": day,
                                  "reason": None if feed_status == "ok"
                                  else "statement_not_updated"},
                    "put_cash_coverage": {"status": status,
                                          "statement_date": day}}

        noon = datetime(2026, 9, 17, 16, 0, tzinfo=timezone.utc)
        cases = (
            (summary("covered"), noon, None),
            (summary("short"), noon, "local_primary"),
            (summary("covered"), noon, "github_fallback"),
            (summary("covered", day="2026-09-15"), noon, None),
            (summary("covered", feed_status="unavailable"), noon, None),
            (summary("covered"), datetime(2026, 9, 21, 16, 0,
                                          tzinfo=timezone.utc), None),
            ({}, noon, None),
        )
        for feed, now, origin in cases:
            with self.subTest(feed=feed, now=now, origin=origin):
                order = build_work_order(now=now, book_feed=feed,
                                         executor_origin=origin)
                self.assertEqual(
                    put_cash_coverage_word(feed, now=now,
                                           executor_origin=origin),
                    order["book_feed"]["put_cash_coverage"])


class ReadSideTests(unittest.TestCase):
    """Decision cards and the private digest, from journal records."""

    def records(self, *, flagged=True, code=CODE):
        from .test_decision_cards import cycle_receipt, leg_create
        from .test_operator_digest import journal, saved_row

        row = saved_row("109", "3010@SMART", symbol="ABC", side="SELL",
                        quantity=1, limit=2.0,
                        created="2026-10-26T19:00:00.000Z")
        receipt = cycle_receipt("c9", status="recommended",
                                at="2026-10-26T19:05:00Z")
        if flagged:
            receipt["payload"]["admission_warnings"] = [
                f"{code}:short:phrase_present:109"]
        return journal() + [leg_create("c9", row), receipt]

    def test_an_unreadable_right_carries_its_own_flag(self):
        from .test_operator_digest import digest

        records = self.records(code=UNKNOWN)
        [card] = [card for card in build_decision_cards(records)
                  if card.get("transmit_flag")]
        self.assertEqual(card["transmit_flag"], RIGHT_UNKNOWN_FLAG)
        self.assertEqual(
            [row.get("transmit_flag") for row in card["instruction_states"]
             if row["instruction_id"] == "109"], [RIGHT_UNKNOWN_FLAG])
        text = digest(records=records).text
        self.assertIn(f"Instruction 109: {RIGHT_UNKNOWN_FLAG} "
                      f"(FEEDBACK admission {UNKNOWN}).", text)
        self.assertNotIn(TRANSMIT_FLAG, text)
        # A put's flag wins when both codes name the id.
        both = self.records()
        both[-1]["payload"]["admission_warnings"].append(
            f"{UNKNOWN}:short:phrase_present:109")
        [card] = [card for card in build_decision_cards(both)
                  if card.get("transmit_flag")]
        self.assertEqual(card["transmit_flag"], TRANSMIT_FLAG)

    def test_only_the_flagged_epoch_and_its_card_carry_the_flag(self):
        cards = build_decision_cards(self.records())
        flagged = [card for card in cards if card.get("transmit_flag")]
        self.assertEqual([card["card_id"] for card in flagged],
                         ["card:cycle:c9"])
        self.assertEqual(flagged[0]["transmit_flag"], TRANSMIT_FLAG)
        self.assertEqual(
            [(row["instruction_id"], row.get("transmit_flag"))
             for card in cards for row in card["instruction_states"]
             if row.get("transmit_flag")],
            [("109", TRANSMIT_FLAG)])
        self.assertEqual(
            build_decision_cards(self.records(flagged=False)),
            [{key: value for key, value in card.items()
              if key != "transmit_flag"} | {"instruction_states": [
                  {key: value for key, value in row.items()
                   if key != "transmit_flag"}
                  for row in card["instruction_states"]]}
             for card in cards])

    def test_the_digest_says_do_not_transmit(self):
        from .test_operator_digest import digest

        note = f"Instruction 109: {TRANSMIT_FLAG}"
        self.assertIn(note, digest(records=self.records()).text)
        self.assertNotIn(TRANSMIT_FLAG,
                         digest(records=self.records(flagged=False)).text)


class EndToEndTests(unittest.TestCase):
    """Staging, execution, FEEDBACK, NEXT_RUN and a re-persisting pass."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="put-cash-coverage-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.inputs = self.root / "host_input"
        self.staging = self.root / "host_staging"
        self.inputs.mkdir()
        self.staging.mkdir()
        (self.inputs / ".promotion_policy.json").write_text(
            json.dumps({"schema_version": 1, "legacy_files": []}),
            encoding="utf-8",
        )
        (self.root / "audit").mkdir()
        self.journal_path = self.root / "audit" / "host-cycle.jsonl"

    def seed(self, records):
        """The Mac's book records, journaled before the host's as_of."""
        prior, lines = None, []
        for row in records:
            record = make_record(
                row["record_id"], row["record_type"], "runtime-book-events",
                row["payload"], (), prior, created_at=row["created_at"])
            prior = record["record_hash"]
            lines.append(canonical_json(record))
        self.journal_path.write_text("\n".join(lines) + "\n",
                                     encoding="utf-8")
        return AuditJournal(self.journal_path)

    def run_pass(self):
        with patch("runtime.integrity.AUDIT_DIR", self.root / "audit"):
            return main(["--input-dir", str(self.inputs),
                         "--journal", str(self.journal_path)])

    def stage_and_run(self, value, status):
        journal = self.seed(book(status))
        name = f"{value['cycle_id']}.semantic.json"
        (self.staging / name).write_text(
            json.dumps(value, indent=2) + "\n", encoding="utf-8")
        promoted, refused = process_staging(
            self.staging, self.inputs, records=journal.read())
        self.assertEqual(refused, [], refused and refused[0]["reason"])
        self.assertEqual(self.run_pass(), 0)
        return promoted[0], journal

    def outputs(self):
        def read(name):
            return json.loads((self.inputs / name).read_text(encoding="utf-8"))

        return read("FEEDBACK.json"), read("NEXT_RUN.json")

    def receipt(self, journal):
        return next(
            record["payload"] for record in journal.read()
            if record["record_type"] == "cycle_receipt"
            and record["payload"]["cycle_id"] == CYCLE_ID)

    def test_a_flagged_put_is_kept_shown_and_safe_to_re_persist(self):
        with patch(CUTOVER_PATCH, PAST):
            name, journal = self.stage_and_run(new_option(), "short")
            warning = f"{CODE}:short:phrase_present:{PUT_ID}"
            receipt = self.receipt(journal)
            self.assertEqual(receipt["status"], "completed")
            self.assertIn(warning, receipt["admission_warnings"])
            self.assertTrue(any(
                record["record_type"] == "order_instruction_event"
                and record["payload"].get("instruction_id") == PUT_ID
                for record in journal.read()))

            [card] = [card for card in build_decision_cards(journal.read())
                      if PUT_ID in card["instruction_ids"]]
            self.assertEqual(card["transmit_flag"], TRANSMIT_FLAG)
            self.assertEqual(
                [row.get("transmit_flag") for row in card["instruction_states"]
                 if row["instruction_id"] == PUT_ID], [TRANSMIT_FLAG])
            self.assertEqual(
                [row.get("transmit_flag")
                 for row in open_cards_for_work_order([card])],
                [TRANSMIT_FLAG])

            feedback, next_run = self.outputs()
            [guidance] = [row for row in feedback["admission"][
                "quality_warnings"] if row["code"] == CODE]
            self.assertIn("delete that instruction", guidance["fix"])
            self.assertIn(TRANSMIT_FLAG, [
                card.get("transmit_flag")
                for card in feedback["decision_cards"]["cards"]])
            self.assertIn(TRANSMIT_FLAG, [
                row.get("transmit_flag") for row in next_run["open_cards"]])

            # Re-persist: a later statement says covered (journaled after
            # the as_of), and the pass re-reads the same accepted input.
            journal.append(
                record_id="book-put-cash-coverage:later",
                record_type=be.COVERAGE_KIND, agent="runtime-book-events",
                payload=be.coverage_payload("2026-09-17", "covered"))
            before = [record["record_hash"] for record in journal.read()]
            self.assertEqual(self.run_pass(), 0)
            after = journal.read()
            self.assertEqual([record["record_hash"]
                              for record in after][:len(before)], before)
            self.assertEqual(
                [record for record in after
                 if record["record_type"] == "host_input_refusal"], [])
            self.assertEqual(self.receipt(journal), receipt)

            # The recovery path's third attempt re-admits the same data.
            path = self.inputs / name
            loaded = json.loads(path.read_text(encoding="utf-8"))
            admitted = _admit_host_input(path, journal, loaded, loaded)
            self.assertFalse(admitted.refused)
            self.assertIn(warning, admitted.quality_warnings)

    def test_a_second_unreadable_sell_is_flagged_and_safe_to_re_persist(self):
        value = with_second_sell(new_option(right="Call", phrase=False))
        with patch(CUTOVER_PATCH, PAST):
            _name, journal = self.stage_and_run(value, "short")
            warning = f"{UNKNOWN}:short:phrase_missing:{SECOND_ID}"
            receipt = self.receipt(journal)
            self.assertEqual(receipt["status"], "completed")
            self.assertEqual(
                [code for code in receipt["admission_warnings"]
                 if code.startswith("put_cash_coverage")], [warning])
            flags = {
                row["instruction_id"]: row.get("transmit_flag")
                for card in build_decision_cards(journal.read())
                for row in card["instruction_states"]
            }
            self.assertEqual(flags.get(SECOND_ID), RIGHT_UNKNOWN_FLAG)
            self.assertIsNone(flags.get(PUT_ID))
            feedback, next_run = self.outputs()
            self.assertIn(UNKNOWN, [
                row["code"] for row in feedback["admission"][
                    "quality_warnings"]])
            self.assertIn(RIGHT_UNKNOWN_FLAG, [
                row.get("transmit_flag") for row in next_run["open_cards"]])

            before = [record["record_hash"] for record in journal.read()]
            self.assertEqual(self.run_pass(), 0)
            after = journal.read()
            self.assertEqual([record["record_hash"]
                              for record in after][:len(before)], before)
            self.assertEqual(
                [record for record in after
                 if record["record_type"] == "host_input_refusal"], [])
            self.assertEqual(self.receipt(journal), receipt)

    def test_a_covered_put_with_the_phrase_has_no_flag(self):
        with patch(CUTOVER_PATCH, PAST):
            _name, journal = self.stage_and_run(new_option(), "covered")
            receipt = self.receipt(journal)
            self.assertFalse(any(
                str(code).startswith(CODE)
                for code in receipt.get("admission_warnings") or ()))
            for card in build_decision_cards(journal.read()):
                self.assertNotIn("transmit_flag", card)
                for row in card["instruction_states"]:
                    self.assertNotIn("transmit_flag", row)
            _feedback, next_run = self.outputs()
            for row in next_run["open_cards"]:
                self.assertNotIn("transmit_flag", row)


if __name__ == "__main__":
    unittest.main()
