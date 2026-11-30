"""Admission backstop for the never-buy-to-open rule (desk validation round
6, L37 and S2).

After BUY_TO_OPEN_CUTOVER_AT every verified create (and every combo leg) of
a cycle that buys an option without a short of that exact contract in the
book evidence is kept with a buy_to_open_forbidden warning, and its decision
card says do not transmit and asks for the withdrawal. A roll's buy-to-close
leg passes only when a portfolio read shows the short: the label alone never
does. Before the cutover nothing changes. Synthetic data only.
"""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from .admission_policy import (
    admit_with_quarantine,
    normalize_opportunity_research_state_shape,
    quarantine_quality_errors,
)
from .audit_store import AuditJournal
from .buy_to_open_cutover import TRANSMIT_FLAG, buy_to_open_errors
from .decision_cards import build_decision_cards
from .engine import canonical_json, make_record
from .host_feedback import explain
from .run_host_cycle import main, validate_input
from .semantic_candidate import build_semantic_candidate
from .staged_intake import process_staging
from .test_instruction_run_leniency import CYCLE_ID, instruction_run
from .test_put_cash_coverage_cutover import PUT_ID, book, new_option

CUTOVER_PATCH = "runtime.buy_to_open_cutover.BUY_TO_OPEN_CUTOVER_AT"
# Before every fixture's as_of (2026-09-17T16:00Z).
PAST = "2026-09-01T00:00:00Z"
CODE = "buy_to_open_forbidden"
ROLL_ID = "501"


def opening_call(**changes):
    """new_option() turned into a BUY of the same call."""
    options = {"right": "Call", "action": "BUY_TO_OPEN", "side": "BUY"}
    return new_option(**{**options, **changes})


def with_book(value, *rows):
    """The cycle's portfolio read as a v2 attention attestation listing
    ``rows`` (symbol, side, conid)."""
    for field in ("net_liquidation_value", "cash", "positions", "cash_pct",
                  "position_count"):
        value["snapshot"].pop(field, None)
    call = next(row for row in value["evidence_calls"]
                if row["producer"] == "portfolio")["call"]
    call.update({
        "capture_origin": "host_attestation",
        "result": {
            "attestation_schema_version": 2,
            "positions_scope": "attention",
            "position_count": 40,
            "cash_pct": 4.0,
            "positions": [
                {"symbol": "QWK", "asset_class": "OPT", "side": side,
                 "weight_pct": 0.5, "conid": conid}
                for side, conid in rows
            ],
        },
    })
    return value


def canonical(value):
    return build_semantic_candidate(
        value, filename=f"{value['cycle_id']}.semantic.json").canonical


def admit(value, records=()):
    data = canonical(value)
    return data, admit_with_quarantine(
        data, data, validate=lambda candidate: validate_input(
            candidate, f"{value['cycle_id']}.json", records=records))


def warnings(value, records=()):
    with patch(CUTOVER_PATCH, PAST):
        _data, result = admit(value, records)
    assert not result.refused, result.integrity_errors
    return [code for code in result.quality_warnings if code.startswith(CODE)]


def accepted_read(*rows, at="2026-09-17T12:00:00+00:00", receipt=True):
    """An earlier accepted cycle's journaled portfolio read."""
    stage = {
        "record_type": "cycle_stage", "created_at": at,
        "payload": {"cycle_id": "cycle-earlier", "stage_id": "portfolio",
                    "output": {"snapshot": {"positions": [
                        {"symbol": "QWK", "asset_class": "OPT", "side": side,
                         "weight_pct": 0.5, "conid": conid}
                        for side, conid in rows]}}},
    }
    done = {"record_type": "cycle_receipt", "created_at": at,
            "payload": {"cycle_id": "cycle-earlier"}}
    return [stage, done] if receipt else [stage]


class AdmissionTests(unittest.TestCase):
    def test_an_opening_buy_is_warned_and_kept(self):
        with patch(CUTOVER_PATCH, PAST):
            data, result = admit(opening_call())
        self.assertFalse(result.refused, result.integrity_errors)
        expected = f"{CODE}:opening:333:{PUT_ID}"
        self.assertEqual(
            [code for code in result.quality_warnings
             if code.startswith(CODE)], [expected])
        self.assertIn(
            {"error": expected, "code": CODE, "action": "warned_only"},
            result.quarantine_actions)
        self.assertEqual(
            result.data, normalize_opportunity_research_state_shape(data))

    def test_a_roll_buying_back_a_book_short_is_not_flagged(self):
        self.assertEqual(warnings(with_book(instruction_run(),
                                            ("short", 111))), [])
        # The same short shown only by an earlier accepted read.
        self.assertEqual(warnings(instruction_run(), accepted_read(
            ("short", 111))), [])
        # A SELL combo buys its negative-ratio leg, whatever its label says.
        value = with_book(instruction_run(), ("short", 111))
        value["order_instruction_activity"][0]["request"]["side"] = "SELL"
        self.assertEqual(warnings(value),
                         [f"{CODE}:instrument_unknown:222:{ROLL_ID}"])

    def test_a_close_label_without_a_book_short_is_flagged(self):
        # S2: the label alone, a long, another contract's short, or a read
        # the Mac had not journaled by the cycle's as_of proves nothing.
        cases = {
            "no read": (instruction_run(), ()),
            "long": (with_book(instruction_run(), ("long", 111)), ()),
            "other contract": (with_book(instruction_run(), ("short", 999)),
                               ()),
            "read after as_of": (instruction_run(), accepted_read(
                ("short", 111), at="2026-09-17T16:00:01+00:00")),
            "read never accepted": (instruction_run(), accepted_read(
                ("short", 111), receipt=False)),
        }
        for name, (value, records) in cases.items():
            with self.subTest(name):
                self.assertEqual(warnings(value, records),
                                 [f"{CODE}:close_unverified:111:{ROLL_ID}"])
        closing = opening_call(action="BUY_TO_CLOSE", right="Put")
        self.assertEqual(warnings(deepcopy(closing)),
                         [f"{CODE}:close_unverified:333:{PUT_ID}"])
        self.assertEqual(warnings(with_book(closing, ("short", 333))), [])

    def test_this_runs_read_outranks_an_earlier_one(self):
        self.assertEqual(
            warnings(with_book(instruction_run(), ("long", 111)),
                     accepted_read(("short", 111))),
            [f"{CODE}:close_unverified:111:{ROLL_ID}"])

    def test_shares_and_sells_are_not_checked(self):
        shares = opening_call(action="BUY")
        shares["decision"]["instruction"]["contract_description"] = (
            "QWK shares")
        self.assertEqual(warnings(shares), [])
        self.assertEqual(warnings(new_option()), [])

    def test_a_buy_no_source_names_is_flagged_unknown(self):
        value = opening_call(action="BUY")
        value["decision"]["instruction"]["contract_description"] = "QWK"
        self.assertEqual(warnings(value),
                         [f"{CODE}:instrument_unknown:333:{PUT_ID}"])

    def test_an_unverified_create_is_not_checked(self):
        value = opening_call()
        value["order_instruction_activity"].reverse()
        with patch(CUTOVER_PATCH, PAST):
            self.assertEqual(buy_to_open_errors(canonical(value)), [])

    def test_before_the_cutover_nothing_changes(self):
        for value in (opening_call(), instruction_run()):
            with self.subTest(value["decision"]["instruction"]["action"]):
                _data, result = admit(deepcopy(value))
                self.assertEqual([code for code in result.quality_warnings
                                  if code.startswith(CODE)], [])
                with patch("runtime.run_host_cycle.buy_to_open_errors",
                           lambda *_args, **_kwargs: []):
                    _data, without = admit(deepcopy(value))
                self.assertEqual(result.quality_warnings,
                                 without.quality_warnings)
                self.assertEqual(result.quarantine_actions,
                                 without.quarantine_actions)
                self.assertEqual(result.data, without.data)

    def test_the_recorded_warning_replays_as_a_no_op(self):
        with patch(CUTOVER_PATCH, PAST):
            data, result = admit(opening_call())
        replayed, actions = quarantine_quality_errors(
            normalize_opportunity_research_state_shape(data),
            [row["error"] for row in result.quarantine_actions])
        self.assertEqual(replayed, result.data)
        self.assertEqual({row["action"] for row in actions
                          if row["code"] == CODE}, {"warned_only"})

    def test_guidance_asks_for_the_withdrawal(self):
        entry = explain(f"{CODE}:opening:333:{PUT_ID}")
        self.assertEqual(entry["code"], CODE)
        self.assertEqual(entry["detail"], f"opening:333:{PUT_ID}")
        self.assertIn(TRANSMIT_FLAG, entry["means"])
        self.assertIn("delete that instruction", entry["fix"])
        self.assertIn("do not transmit", TRANSMIT_FLAG)
        self.assertIn("withdraw it", TRANSMIT_FLAG)


class ReadSideTests(unittest.TestCase):
    def records(self, *, flagged=True):
        from .test_decision_cards import cycle_receipt, leg_create
        from .test_operator_digest import journal, saved_row

        row = saved_row("109", "3010@SMART", symbol="ABC", side="BUY",
                        quantity=1, limit=2.0,
                        created="2026-10-26T19:00:00.000Z")
        receipt = cycle_receipt("c9", status="recommended",
                                at="2026-10-26T19:05:00Z")
        if flagged:
            receipt["payload"]["admission_warnings"] = [
                f"{CODE}:opening:3010:109"]
        return journal() + [leg_create("c9", row), receipt]

    def test_the_card_and_digest_say_do_not_transmit(self):
        from .test_operator_digest import digest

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
        self.assertIn(f"Instruction 109: {TRANSMIT_FLAG} "
                      f"(FEEDBACK admission {CODE}).",
                      digest(records=self.records()).text)
        self.assertNotIn(TRANSMIT_FLAG,
                         digest(records=self.records(flagged=False)).text)


class EndToEndTests(unittest.TestCase):
    """Staging, execution, FEEDBACK, NEXT_RUN and a re-persisting pass."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="buy-to-open-")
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
        prior, lines = None, []
        for row in book("covered"):
            record = make_record(
                row["record_id"], row["record_type"], "runtime-book-events",
                row["payload"], (), prior, created_at=row["created_at"])
            prior = record["record_hash"]
            lines.append(canonical_json(record))
        self.journal_path.write_text("\n".join(lines) + "\n",
                                     encoding="utf-8")

    def run_pass(self):
        with patch("runtime.integrity.AUDIT_DIR", self.root / "audit"):
            return main(["--input-dir", str(self.inputs),
                         "--journal", str(self.journal_path)])

    def test_an_opening_buy_is_kept_shown_and_safe_to_re_persist(self):
        journal = AuditJournal(self.journal_path)
        value = opening_call()
        with patch(CUTOVER_PATCH, PAST):
            (self.staging / f"{value['cycle_id']}.semantic.json").write_text(
                json.dumps(value, indent=2) + "\n", encoding="utf-8")
            _promoted, refused = process_staging(
                self.staging, self.inputs, records=journal.read())
            self.assertEqual(refused, [], refused and refused[0]["reason"])
            self.assertEqual(self.run_pass(), 0)
            warning = f"{CODE}:opening:333:{PUT_ID}"
            receipt = next(
                record["payload"] for record in journal.read()
                if record["record_type"] == "cycle_receipt"
                and record["payload"]["cycle_id"] == CYCLE_ID)
            self.assertEqual(receipt["status"], "completed")
            self.assertIn(warning, receipt["admission_warnings"])
            [card] = [card for card in build_decision_cards(journal.read())
                      if PUT_ID in card["instruction_ids"]]
            self.assertEqual(card["transmit_flag"], TRANSMIT_FLAG)

            feedback = json.loads(
                (self.inputs / "FEEDBACK.json").read_text(encoding="utf-8"))
            next_run = json.loads(
                (self.inputs / "NEXT_RUN.json").read_text(encoding="utf-8"))
            [guidance] = [row for row in feedback["admission"][
                "quality_warnings"] if row["code"] == CODE]
            self.assertIn("delete that instruction", guidance["fix"])
            self.assertIn(TRANSMIT_FLAG, [
                row.get("transmit_flag") for row in next_run["open_cards"]])

            before = [record["record_hash"] for record in journal.read()]
            self.assertEqual(self.run_pass(), 0)
            after = journal.read()
            self.assertEqual([record["record_hash"]
                              for record in after][:len(before)], before)
            self.assertEqual(
                [record for record in after
                 if record["record_type"] == "host_input_refusal"], [])


if __name__ == "__main__":
    unittest.main()
