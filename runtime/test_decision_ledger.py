"""Decision ledger (runtime/decision_ledger.py, R9): the operator's verdict
on every staged instruction and decision not to sell, the acceptance rate,
and the compact FEEDBACK and NEXT_RUN views. Synthetic journals only."""

import json
import shutil
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

from .decision_cards import (
    build_decision_cards, cards_for_ledger, parse_dispositions,
    parse_instruction_answers,
)
from .decision_ledger import (
    MARK_STATUS_FILE, StagingSources, acceptance, ledger_rows,
    monthly_mark_status, next_run_block, persist_decision_freeze, summarise,
)
from .test_decision_cards import (
    QWK_SELL, accepted_read, answer_line, create_event, cycle_receipt,
    decision_stage, leg_create,
)
from .test_option_payoff import (
    CHAIN_READ, OPTION_QUOTE, SELL_CALL, STOCK_QUOTE, evidence, snapshot,
)

NOW = datetime(2026, 10, 28, 22, 0, tzinfo=timezone.utc)
QKVQ_CALL = {
    "id": "100", "side": "SELL", "contract_id": 923534447,
    "contract_id_ex": "923534447@SMART", "limit_price": 32.7, "quantity": 1,
    "order_type": "LIMIT", "tif": "DAY", "symbol": "QKVQ",
    "creation_time": "2026-10-28T14:04:57.775Z",
    "expiration": "2026-11-04T14:04:57.775Z", "is_new": True,
}
QKVQ_INSTRUCTION = {
    "action": "SELL_TO_OPEN", "symbol": "QKVQ",
    "contract_description": "QKVQ Jan 19 2029 100 Call",
    "contract_id_ex": "923534447@SMART", "quantity": 1,
    "limit_price": 32.7,
}


def staged_sale(cycle_id="c-hood", row=QKVQ_CALL, *, at="2026-10-28T14:10:00Z",
                instruction=QKVQ_INSTRUCTION):
    """An accepted run that recommended and staged a sale, its decision and
    the saved-instructions read that lists it."""
    return [
        decision_stage(cycle_id, rationale="Covered call on held shares.",
                       instruction=instruction, instruction_staged=True,
                       ibkr_instruction_id=row["id"]),
        cycle_receipt(cycle_id, status="recommended", at=at),
        leg_create(cycle_id, row, at=at),
        *accepted_read(cycle_id, [row], as_of=at),
    ]


def lifecycle_row(cycle_id, instruction_id, to_state, *, evidence,
                  creation_time=None, created_at="2026-10-28T17:00:00Z"):
    metadata = {"ibkr_instruction_id": instruction_id}
    if creation_time:
        metadata["creation_time"] = creation_time
    return {
        "record_type": "lifecycle_event", "created_at": created_at,
        "caused_by": [f"cycle-receipt:{cycle_id}"],
        "payload": {"recommendation_id": cycle_id,
                    "event_id": f"lc:{cycle_id}:{instruction_id}",
                    "from_state": "unknown", "to_state": to_state,
                    "metadata": metadata, "evidence": evidence},
    }


def rows_for(records, *answer_lines, dispositions=(), sources=None):
    parsed, _ = parse_dispositions("\n".join(dispositions))
    cards, cycles = cards_for_ledger(records, dispositions=parsed)
    answers, _ = parse_instruction_answers("\n".join(answer_lines))
    return ledger_rows(cards, records, card_cycles=cycles,
                       instruction_answers=answers, sources=sources)


def by_ids(rows):
    return {tuple(row["instruction_ids"]): row for row in rows}


class LedgerVerdictTests(unittest.TestCase):

    def test_a_rejected_sale_carries_his_words_time_and_the_contract(self):
        records = [
            *staged_sale(),
            *accepted_read("c-later", [], as_of="2026-10-28T16:00:00Z"),
        ]
        line = answer_line("100", words="It will go much higher than 100",
                           at="2026-10-28T15:22:20Z")
        row = by_ids(rows_for(records, line))[("100",)]
        self.assertEqual(
            {key: row[key] for key in (
                "symbol", "kind", "contract", "verdict", "by", "words",
                "verdict_at", "staging_cycle_id", "thesis")},
            {"symbol": "QKVQ", "kind": "sale",
             "contract": "QKVQ Jan 19 2029 100 Call", "verdict": "rejected",
             "by": "operator_answer",
             "words": "It will go much higher than 100",
             "verdict_at": "2026-10-28T15:22:20Z",
             "staging_cycle_id": "c-hood", "thesis": "none"})
        # Without his answer the instruction is only gone from the list.
        self.assertIsNone(by_ids(rows_for(records))[("100",)]["verdict"])

    def test_the_thesis_cited_comes_from_the_staging_decision(self):
        sources = StagingSources(accepted_inputs=[{
            "cycle_id": "c-hood", "decision": {
                "status": "recommended", "ibkr_instruction_id": "100",
                "thesis_version_id": "thesis:QKVQ:v2",
                "instruction": QKVQ_INSTRUCTION}}])
        row = rows_for(staged_sale(), sources=sources)[0]
        self.assertEqual(row["thesis"], "thesis:QKVQ:v2")

    def test_an_answer_speaks_only_for_the_newest_epoch_before_it(self):
        """IBKR reused id 101: the answer about the QZXX call never lands on
        the older QWK instruction with the same id."""
        qzxx = {**QKVQ_CALL, "id": "101", "symbol": "QZXX",
                "contract_id_ex": "924126043@SMART",
                "creation_time": "2026-10-28T15:06:10.607Z"}
        records = [
            *staged_sale("c-qwk", QWK_SELL, at="2026-10-26T15:00:00Z",
                         instruction={"action": "SELL_TO_OPEN",
                                      "symbol": "QWK"}),
            *accepted_read("c-gone", [], as_of="2026-10-27T17:00:00Z"),
            *staged_sale("c-qzxx", qzxx, at="2026-10-28T15:10:00Z",
                         instruction={"action": "SELL_TO_OPEN",
                                      "symbol": "QZXX"}),
            *accepted_read("c-gone2", [], as_of="2026-10-28T16:00:00Z"),
        ]
        rows = rows_for(records, answer_line(
            "101", words="garbage", at="2026-10-28T15:50:31Z"))
        verdicts = {row["symbol"]: row["verdict"] for row in rows}
        self.assertEqual(verdicts, {"QZXX": "rejected", "QWK": None})

    def test_his_confirmation_recorded_by_the_host_is_his_verdict(self):
        records = [
            *staged_sale(),
            lifecycle_row("c-next", "100", "deleted", evidence=[
                {"tool": "operator confirmation",
                 "result": {"answer": "deleted", "words": "I deleted it"}}],
                creation_time=QKVQ_CALL["creation_time"]),
        ]
        row = rows_for(records)[0]
        self.assertEqual((row["verdict"], row["by"], row["words"]),
                         ("deleted", "operator_confirmation", "I deleted it"))

    def test_a_fill_is_dated_by_its_trade_time_and_counts_as_accepted(self):
        records = [
            *staged_sale(),
            lifecycle_row("c-next", "100", "executed", evidence=[
                {"tool": "get account trades", "result": [
                    {"conid": "923534447", "side": "SELL",
                     "trade_time": "2026-10-28T14:30:05Z"}]}],
                created_at="2026-10-28T18:00:00Z"),
        ]
        row = rows_for(records)[0]
        self.assertEqual((row["verdict"], row["by"], row["verdict_at"]),
                         ("filled", "broker", "2026-10-28T14:30:05Z"))
        self.assertEqual(acceptance([row], now=NOW)["accepted"], 1)

    def test_a_host_delete_is_a_withdrawal_with_that_runs_reason(self):
        records = [
            *staged_sale(),
            decision_stage("c-withdraw", rationale="Withdraw: no thesis for "
                           "QKVQ and the operator expects much higher."),
            cycle_receipt("c-withdraw", at="2026-10-28T19:00:00Z"),
            {"record_type": "order_instruction_event",
             "created_at": "2026-10-28T19:00:00Z",
             "payload": {"cycle_id": "c-withdraw", "operation": "delete",
                         "verified_absent": True, "instruction_id": "100",
                         "at": "2026-10-28T18:55:00Z"}},
        ]
        row = rows_for(records)[0]
        self.assertEqual((row["verdict"], row["by"]),
                         ("withdrawn_by_host", "host"))
        self.assertEqual(row["host_withdrawal"], {
            "at": "2026-10-28T18:55:00Z", "cycle_id": "c-withdraw",
            "reason": "Withdraw: no thesis for QKVQ and the operator "
                      "expects much higher."})
        counts = acceptance([row], now=NOW)
        self.assertEqual((counts["withdrawn_by_host"], counts["decided"],
                          counts["rate_pct"]), (1, 0, None))
        # His own word still wins and the withdrawal stays on the row.
        answered = rows_for(records, answer_line(
            "100", words="No.", at="2026-10-28T18:00:00Z"))[0]
        self.assertEqual((answered["verdict"], answered["words"]),
                         ("rejected", "No."))
        self.assertEqual(answered["host_withdrawal"]["cycle_id"],
                         "c-withdraw")

    def test_a_named_underlying_without_a_staging_is_a_do_not_sell_row(self):
        records = [
            decision_stage("c-wait", rationale="Nothing passes: QKVQ 2029 "
                           "calls give up the upside he expects.",
                           instruction={"symbol": "QKVQ"}),
            cycle_receipt("c-wait", status="wait", at="2026-10-28T19:30:00Z"),
            decision_stage("c-research", rationale="Reading the filing."),
            cycle_receipt("c-research", status="researching",
                          at="2026-10-28T20:00:00Z"),
        ]
        rows = rows_for(records)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row["kind"], row["symbol"], row["contract"],
                          row["verdict"], row["staged_at"]),
                         ("do_not_sell", "QKVQ", "QKVQ: no sale", None,
                          "2026-10-28T19:30:00Z"))
        self.assertTrue(row["decision_words"].startswith("Nothing passes"))
        agreed = rows_for(records, dispositions=[json.dumps({
            "card_id": "card:cycle:c-wait", "disposition": "accepted",
            "note": "Right, keep them.", "at": "2026-10-28T21:00:00Z"})])[0]
        self.assertEqual((agreed["verdict"], agreed["by"], agreed["words"]),
                         ("accepted", "operator_disposition",
                          "Right, keep them."))
        counts = acceptance([row, agreed], now=NOW)
        self.assertEqual((counts["pending"], counts["decided"],
                          counts["information"]), (0, 0, 2))

    def test_ibkr_actions_override_chat_and_host_withdrawals_remain_separate(self):
        words = answer_line("100", words="No, too cheap", at="2026-10-28T15:00:00Z")
        pending = rows_for(staged_sale(), words)[0]
        self.assertIsNone(pending["ibkr_verdict"])
        self.assertEqual(acceptance([pending], now=NOW)["pending"], 1)
        gone = rows_for(staged_sale() + accepted_read(
            "c-gone", [], as_of="2026-10-28T16:00:00Z"), words)[0]
        self.assertEqual((gone["ibkr_verdict"], gone["ibkr_by"]),
                         ("rejected", "lifecycle"))
        sent = rows_for(staged_sale() + [
            lifecycle_row("c-sent", "100", "submitted",
                          evidence=[{"tool": "get account orders", "result": {}}],
                          creation_time=QKVQ_CALL["creation_time"])], words)[0]
        self.assertEqual(sent["ibkr_verdict"], "transmitted")
        self.assertEqual(acceptance([sent], now=NOW)["accepted"], 1)
        self.assertEqual(sent["volunteered_words"], "No, too cheap")
        withdrawn = rows_for(staged_sale() + [{
            "record_type": "order_instruction_event",
            "created_at": "2026-10-28T16:00:00Z",
            "payload": {"operation": "delete", "instruction_id": "100",
                        "cycle_id": "c-host", "verified_absent": True,
                        "at": "2026-10-28T16:00:00Z"}}])[0]
        self.assertEqual(withdrawn["ibkr_verdict"], "withdrawn_by_host")

    def test_staged_card_and_ledger_show_the_dated_view_and_declared_difference(self):
        records = staged_sale()
        records[0]["payload"]["output"].update(
            thesis_version_id="thesis:QKVQ:v1",
            rationale="This recommendation: differs: thesis EV 3.20 favors the sale.")
        records.insert(0, {"record_type": "thesis_version",
                           "created_at": "2026-10-27T12:00:00Z",
                           "payload": {"version_id": "thesis:QKVQ:v1",
                                       "symbol": "QKVQ", "operator_views": [{
                                           "words": "I expect upside to persist",
                                           "at": "2026-10-27",
                                           "how_treated": "challenged"}]}})
        row = rows_for(records)[0]
        card = build_decision_cards(records)[0]
        for line in (row["view_comparison"], card["view_comparison"]):
            self.assertIn('"I expect upside to persist", 2026-10-27', line)
            self.assertIn("This recommendation: differs: thesis EV 3.20", line)


class _Journal:
    """Appends with a fixed clock (the freeze's created_at)."""

    def __init__(self, records, now):
        self.records, self.now = list(records), now

    def read(self):
        return list(self.records)

    def append_idempotent(self, *, record_id, record_type, agent,
                          caused_by=(), payload):
        self.records.append({"record_id": record_id,
                             "record_type": record_type, "agent": agent,
                             "created_at": self.now, "caused_by": caused_by,
                             "payload": payload})


QWJJ_CALL = {**QKVQ_CALL, "symbol": "QWJJ", "contract_id": 923539139,
             "contract_id_ex": "923539139@SMART", "limit_price": 33.07,
             "creation_time": "2026-11-02T15:04:00Z"}


class FrozenAtStagingTests(unittest.TestCase):
    """DQ17: the staging run's recommendation, payoff and cited thesis are
    journaled once at admission; his verdict is compared with that."""

    def staging(self, cycle_id="c-qwjj", as_of="2026-11-02T15:00:00Z"):
        records = staged_sale(cycle_id, QWJJ_CALL, at="2026-11-02T15:10:00Z",
                              instruction=SELL_CALL)
        # The decision's own chain reads, as the card computes its payoff.
        records[0]["payload"]["output"]["evidence"] = evidence(
            snapshot(923539139, OPTION_QUOTE), snapshot(270639, STOCK_QUOTE),
            CHAIN_READ)
        data = {"cycle_id": cycle_id, "as_of": as_of, "decision": {
            "status": "recommended", "rationale": "Covered call on held shares.",
            "instruction": SELL_CALL, "ibkr_instruction_id": "100",
            "thesis_version_id": "thesis:QWJJ:v2"}}
        return records, data

    def test_a_staging_run_is_frozen_once_and_his_verdict_compared(self):
        records, data = self.staging()
        journal = _Journal(records, "2026-11-02T15:11:00Z")
        receipt = {"cycle_id": "c-qwjj", "completed_at": "2026-11-02T15:10:00Z"}
        self.assertEqual(persist_decision_freeze(data, journal, receipt), 1)
        self.assertEqual(persist_decision_freeze(data, journal, receipt), 0)
        freeze = journal.records[-1]
        self.assertEqual(freeze["record_id"], "decision-freeze:c-qwjj")
        payload = freeze["payload"]
        self.assertEqual(
            {key: payload[key] for key in (
                "kind", "symbol", "instruction_ids", "staged_at",
                "recommendation", "thesis", "contract")},
            {"kind": "sale", "symbol": "QWJJ", "instruction_ids": ["100"],
             "staged_at": "2026-11-02T15:04:00Z",
             "recommendation": "Covered call on held shares.",
             "thesis": "thesis:QWJJ:v2",
             "contract": "QWJJ Jan 19 2029 $100 Call"})
        self.assertTrue(payload["payoff"].startswith("Sells shares at 133.07"))
        self.assertEqual(payload["payoff_numbers"]["called_away_price"],
                         133.07)
        rejected = answer_line("100", words="Much higher than 133",
                               at="2026-11-02T16:00:00Z")
        row = rows_for(journal.records, rejected)[0]
        self.assertEqual(row["frozen"]["at"], "2026-11-02T15:11:00Z")
        self.assertEqual(row["frozen"]["payoff"], payload["payoff"])
        self.assertEqual(row["frozen"]["economics"], payload["economics"])
        self.assertEqual(row["vs_frozen"], "disagreed")
        section = summarise([row], now=NOW.replace(month=11, day=3))
        self.assertEqual(section["last_verdicts"], [])
        # The actual deletion, not the words, makes the IBKR verdict.
        gone = accepted_read("c-gone", [], as_of="2026-11-02T16:10:00Z")
        row = rows_for(journal.records + gone, rejected)[0]
        section = summarise([row], now=NOW.replace(month=11, day=3))
        self.assertEqual(section["last_verdicts"][0]["vs_frozen"], "disagreed")
        self.assertTrue(section["frozen"]["line"].startswith(
            "1 of 1 decision rows staged since 2026-10-29 02:00Z frozen"))
        # An answer older than the freeze proves nothing.
        early = answer_line("100", words="No", at="2026-11-02T15:10:30Z")
        self.assertEqual(rows_for(journal.records, early)[0]["vs_frozen"],
                         "frozen_after_verdict")

    def thesis_record(self, symbol, number, created, scenarios, horizon):
        return {"record_type": "thesis_version", "created_at": created,
                "payload": {"symbol": symbol, "version": number,
                            "version_id": f"thesis:{symbol}:v{number}",
                            "written_at": created, "horizon": horizon,
                            "scenarios": {name: scenarios[name] for name in (
                                "bear", "base", "bull")}}}

    def freeze(self, records, data, cycle_id):
        journal = _Journal(records, "2026-11-02T15:41:00Z")
        receipt = {"cycle_id": cycle_id,
                   "completed_at": "2026-11-02T15:40:00Z"}
        self.assertEqual(persist_decision_freeze(data, journal, receipt), 1)
        payload = journal.records[-1]["payload"]
        [card] = [card for card in build_decision_cards(records)
                  if card["card_id"] == f"card:cycle:{cycle_id}"]
        # The payoff line the card shows, frozen with its thesis.
        self.assertEqual(payload["schema_version"], 3)
        self.assertEqual(payload["payoff"], card["payoff"]["sentence"])
        self.assertEqual(payload["payoff_thesis"],
                         card["payoff"]["thesis"]["version"])
        self.assertEqual(set(payload["economics"]["alternatives"]),
                         {"roll", "close", "accept_assignment", "do_nothing"})
        self.assertNotIn("quantity", payload["economics"])
        return journal, payload, card["payoff"]

    def test_a_sale_freezes_its_payoff_under_the_thesis_the_card_used(self):
        records, data = self.staging()
        records[0]["payload"]["output"]["rationale"] = "Covered call."
        thesis = {"bear": {"p": 0.25, "price": 60.0},
                  "base": {"p": 0.45, "price": 120.0},
                  "bull": {"p": 0.30, "price": 200.0}}
        records[:0] = [
            self.thesis_record("QWJJ", 1, "2026-11-02T12:00:00Z", thesis,
                               "2029-01-19"),
            # Written after the run completed: never the frozen one.
            self.thesis_record("QWJJ", 2, "2026-11-02T16:00:00Z", thesis,
                               "2029-01-19")]
        for record in records:
            if record["record_type"] == "cycle_receipt":
                record["payload"]["completed_at"] = "2026-11-02T15:40:00Z"
        journal, payload, payoff = self.freeze(records, data, "c-qwjj")
        self.assertEqual(payload["payoff_thesis"], "thesis:QWJJ:v1")
        self.assertEqual(payload["thesis_value_per_share"],
                         payoff["thesis_ev_per_share"])
        self.assertLess(payload["thesis_value_per_share"], 0)
        self.assertIsNone(payload["alternatives"])
        self.assertIs(payload["payoff_backs"], False)
        self.assertEqual(payload["odds_source"], "chain read")
        rejected = answer_line("100", words="Too cheap",
                               at="2026-11-02T16:30:00Z")
        row = rows_for(journal.records, rejected)[0]
        self.assertEqual(row["frozen"]["thesis_value_per_share"],
                         payload["thesis_value_per_share"])
        # He declined the staged sale the frozen thesis value did not back.
        self.assertEqual((row["vs_frozen"], row["vs_frozen_payoff"]),
                         ("disagreed", "agreed"))
        section = summarise([row], now=NOW.replace(month=11, day=3))
        self.assertEqual(section["last_verdicts"], [])
        gone = accepted_read("c-gone", [], as_of="2026-11-02T16:40:00Z")
        row = rows_for(journal.records + gone, rejected)[0]
        section = summarise([row], now=NOW.replace(month=11, day=3))
        self.assertEqual(section["last_verdicts"][0]["vs_frozen_payoff"], "agreed")
        self.assertTrue(section["frozen"]["line"].endswith(
            "against its payoff under the thesis: 1 agreed, 0 disagreed"))

    def option_staging(self, cycle_id, instruction):
        """A put roll or close of a synthetic name whose run kept each
        quote in its instruction, under a recorded thesis."""
        from .test_option_payoff import lognormal_thesis

        records = [
            self.thesis_record(
                "XYZ", 1, "2026-11-02T09:00:00Z",
                lognormal_thesis(40.0, 0.7, date(2028, 6, 16)),
                "2028-06-16"),
            decision_stage(cycle_id, rationale="XYZ short puts: staged",
                           instruction=instruction, instruction_staged=True,
                           ibkr_instruction_id="104"),
            cycle_receipt(cycle_id, status="recommended",
                          at="2026-11-02T15:40:00Z"),
            create_event(cycle_id, "104", instruction=instruction,
                         at="2026-11-02T15:33:20Z"),
        ]
        data = {"cycle_id": cycle_id, "as_of": "2026-11-02T15:30:00Z",
                "decision": {"status": "recommended",
                             "rationale": "XYZ short puts: staged",
                             "instruction": instruction,
                             "ibkr_instruction_id": "104",
                             "thesis_version_id": "thesis:XYZ:v1"}}
        return records, data

    def test_a_roll_and_a_close_freeze_the_values_their_payoff_weighs(self):
        legs = [
            {"action": "BUY_TO_CLOSE", "contract_id_ex": "801@SMART",
             "contract_description": "XYZ Dec18'26 50 PUT",
             "limit_price": 10.1, "bid": 9.9, "ask": 10.1,
             "implied_vol": 0.3},
            {"action": "SELL_TO_OPEN", "contract_id_ex": "802@SMART",
             "contract_description": "XYZ Jun16'28 48 PUT",
             "limit_price": 10.4, "bid": 10.4, "ask": 10.8,
             "implied_vol": 0.3}]
        spot = {"bid": 39.95, "ask": 40.05, "quote_type": "LIVE"}
        roll = {"action": "ROLL", "symbol": "XYZ", "limit_price": 0.3,
                "contract_description": "XYZ roll: BUY TO CLOSE 2026-12-18 "
                                        "50 PUT / SELL TO OPEN 2028-06-16 "
                                        "48 PUT",
                "contract_id_ex": "0;;;801@SMART/1,802@SMART/-1",
                "underlying_quote": spot, "legs": legs}
        records, data = self.option_staging("c-roll", roll)
        journal, payload, payoff = self.freeze(records, data, "c-roll")
        block = payoff["alternatives"]["bases"]["thesis_lognormal"]
        self.assertEqual(payload["alternatives"], {
            "basis": "thesis_lognormal", "horizon": "2028-06-16",
            **{name: block[name] for name in (
                "keep", "roll", "close", "assign")},
            "best": "close", "margin": block["roll_margin"]})
        self.assertEqual(payload["thesis_value_per_share"],
                         payoff["thesis_ev_per_share"])
        self.assertIs(payload["payoff_backs"], False)
        # Its odds rest on volatilities the run typed into the legs.
        self.assertEqual(payload["odds_source"], "instruction quote")

        def accepted(cycle_id):
            return [json.dumps({
                "card_id": f"card:cycle:{cycle_id}",
                "disposition": "accepted", "note": "Send it.",
                "at": "2026-11-02T16:30:00Z"})]

        row = rows_for(journal.records, dispositions=accepted("c-roll"))[0]
        # He took the roll the frozen payoff put behind closing.
        self.assertEqual((row["vs_frozen"], row["vs_frozen_payoff"]),
                         ("agreed", "disagreed"))

        close = {"action": "BUY_TO_CLOSE", "symbol": "XYZ", "quantity": 1,
                 "contract_description": "XYZ 2026-12-18 50 PUT",
                 "contract_id_ex": "801@SMART", "order_type": "LIMIT",
                 "limit_price": 10.1, "bid": 9.9, "ask": 10.1,
                 "implied_vol": 0.3, "underlying_quote": spot}
        records, data = self.option_staging("c-close", close)
        journal, payload, payoff = self.freeze(records, data, "c-close")
        self.assertEqual(payload["alternatives"], {
            "basis": "thesis_lognormal", "horizon": "2028-06-16",
            **payoff["values"], "best": "close",
            "margin": payoff["close_margin_per_share"]})
        self.assertIsNone(payload["thesis_value_per_share"])
        self.assertIs(payload["payoff_backs"], True)
        row = rows_for(journal.records, dispositions=accepted("c-close"))[0]
        self.assertEqual((row["vs_frozen"], row["vs_frozen_payoff"]),
                         ("agreed", "agreed"))

    def test_nothing_before_the_start_is_frozen_and_a_no_sale_is(self):
        records, data = self.staging(as_of="2026-10-28T15:00:00Z")
        journal = _Journal(records, "2026-11-02T15:11:00Z")
        self.assertEqual(persist_decision_freeze(
            data, journal, {"cycle_id": "c-qwjj"}), 0)
        self.assertIsNone(rows_for(journal.records)[0]["frozen"])
        wait = [decision_stage("c-wait", rationale="Nothing passes.",
                               instruction={"symbol": "QKVQ"}),
                cycle_receipt("c-wait", status="wait",
                              at="2026-11-02T19:30:00Z")]
        journal = _Journal(wait, "2026-11-02T19:31:00Z")
        self.assertEqual(persist_decision_freeze(
            {"cycle_id": "c-wait", "as_of": "2026-11-02T19:20:00Z",
             "decision": {"status": "wait", "rationale": "Nothing passes.",
                          "instruction": {"symbol": "QKVQ"}}},
            journal, {"cycle_id": "c-wait"}), 1)
        self.assertEqual(journal.records[-1]["payload"]["kind"],
                         "do_not_sell")
        agreed = rows_for(journal.records, dispositions=[json.dumps({
            "card_id": "card:cycle:c-wait", "disposition": "accepted",
            "note": "Right.", "at": "2026-11-02T21:00:00Z"})])[0]
        self.assertEqual((agreed["frozen"]["recommendation"],
                          agreed["vs_frozen"]), ("Nothing passes.", "agreed"))


class SummaryTests(unittest.TestCase):

    @staticmethod
    def row(verdict, at, **extra):
        return {"card_id": f"card:{verdict}:{at}", "symbol": "QKVQ",
                "contract": "QKVQ Jan 19 2029 100 Call",
                "instruction_ids": ["100"], "verdict": verdict,
                "verdict_at": at, "staged_at": at, "by": "operator_answer",
                "words": "words", "thesis": "none", "host_withdrawal": None,
                **extra}

    def test_acceptance_counts_the_window_and_keeps_withdrawals_apart(self):
        rows = [
            self.row("filled", "2026-10-28T08:00:00Z"),
            self.row("rejected", "2026-10-28T15:00:00Z"),
            self.row("rejected", "2026-10-27T15:00:00Z"),
            self.row("expired", "2026-10-20T15:00:00Z"),
            self.row("withdrawn_by_host", "2026-10-28T18:00:00Z"),
            self.row("rejected", "2026-09-01T15:00:00Z"),  # out of window
            self.row(None, None, staged_at="2026-10-28T16:00:00Z"),
            self.row(None, None, staged_at="2026-08-28T16:00:00Z"),
        ]
        counts = acceptance(rows, now=NOW)
        self.assertEqual(
            {key: counts[key] for key in (
                "accepted", "rejected", "expired", "withdrawn_by_host",
                "pending", "decided", "rate_pct")},
            {"accepted": 1, "rejected": 2, "expired": 1,
             "withdrawn_by_host": 1, "pending": 1, "decided": 4,
             "rate_pct": 25})
        self.assertTrue(counts["line"].startswith(
            "1 of 4 IBKR outcomes accepted (25%) in 30 days"))

    def test_feedback_shows_the_last_ten_and_next_run_one_line_each(self):
        rows = [self.row("rejected", f"2026-10-{day:02d}T10:00:00Z")
                for day in range(1, 13)]
        section = summarise(rows, now=NOW, monthly_mark="2026-10 written")
        self.assertEqual(len(section["last_verdicts"]), 10)
        self.assertEqual(section["last_verdicts"][0]["at"],
                         "2026-10-12T10:00:00Z")
        self.assertEqual(section["monthly_mark"], "2026-10 written")
        block = next_run_block(section)
        self.assertEqual(block["last_verdicts"][0],
                         '2026-10-12 QKVQ Jan 19 2029 100 Call: rejected, '
                         '"words"')
        self.assertTrue(block["acceptance_30d"].startswith("0 of 12"))
        # A section the Mac could not compute adds nothing to NEXT_RUN.
        self.assertIsNone(next_run_block({"available": False}))


    def test_next_run_carries_the_block_from_feedback(self):
        from .work_order import write_next_run

        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        inputs = root / "host_input"
        inputs.mkdir()
        section = summarise([self.row("rejected", "2026-10-28T15:50:31Z")],
                            now=NOW)
        order = json.loads(write_next_run(
            inputs, feedback={"decision_ledger": section}, now=NOW)
            .read_text(encoding="utf-8"))
        self.assertEqual(order["decision_ledger"], {
            "acceptance_30d": section["acceptance_30d"]["line"],
            "last_verdicts": ['2026-10-28 QKVQ Jan 19 2029 100 Call: '
                              'rejected, "words"']})
        bare = json.loads(write_next_run(inputs, feedback={}, now=NOW)
                          .read_text(encoding="utf-8"))
        self.assertNotIn("decision_ledger", bare)


class StagingSourcesTests(unittest.TestCase):

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)

    def test_a_refused_creator_gives_the_contract_words_of_a_saved_card(self):
        rejected = self.root / "host_staging" / "rejected"
        rejected.mkdir(parents=True)
        (rejected / "cycle-20261028T140116Z-roll1.semantic-ab.json"
         ).write_text(json.dumps({
             "cycle_id": "cycle-20261028T140116Z-roll1",
             "as_of": "2026-10-28T14:05:00Z",
             "decision": {"status": "recommended",
                          "ibkr_instruction_id": "100",
                          "thesis_version_id": "thesis:QKVQ:v1",
                          "instruction": QKVQ_INSTRUCTION}}))
        sources = StagingSources(self.root)
        found = sources.decision("cycle-20261028T140116Z-roll1", ["100"])
        self.assertEqual(found[1]["thesis_version_id"], "thesis:QKVQ:v1")
        self.assertIsNone(sources.decision("cycle-20261028T140116Z-roll1",
                                           ["105"]))
        card = {"card_id": "card:saved-instruction:QKVQ:x",
                "card_kind": "saved_instruction", "subject": "QKVQ",
                "instruction_ids": ["100"], "operator_disposition": {},
                "instruction_states": [{
                    "instruction_id": "100", "state": "absent_from_listing",
                    "creation_time": QKVQ_CALL["creation_time"],
                    "contract": "923534447@SMART", "side": "SELL",
                    "creator": "refused",
                    "creator_cycle_id": "cycle-20261028T140116Z-roll1"}]}
        row = ledger_rows([card], [], sources=sources)[0]
        self.assertEqual((row["contract"], row["thesis"], row["kind"]),
                         ("QKVQ Jan 19 2029 100 Call", "thesis:QKVQ:v1",
                          "sale"))

    def test_the_monthly_mark_status_is_words_only(self):
        self.assertEqual(monthly_mark_status(None),
                         "not available (no private book on this writer)")
        self.assertEqual(monthly_mark_status(self.root), "not run yet")
        (self.root / MARK_STATUS_FILE).write_text(json.dumps({
            "month": "2026-11", "status": "written",
            "statement_date": "2026-11-02"}))
        self.assertEqual(monthly_mark_status(self.root),
                         "2026-11 written (statement 2026-11-02); "
                         "economics legacy_or_unavailable")
        (self.root / MARK_STATUS_FILE).write_text(json.dumps({
            "month": "2026-11", "status": "12345.67"}))
        self.assertEqual(monthly_mark_status(self.root), "unreadable")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()


ROLL_ROW = {
    "id": "200", "side": "BUY", "contract_id_ex": "0;;;111@SMART/1,222@SMART/-1",
    "limit_price": -0.5, "quantity": 1, "order_type": "LIMIT", "tif": "DAY",
    "symbol": "QRS", "creation_time": "2026-11-23T15:00:00.000Z",
    "expiration": "2026-11-30T15:00:00.000Z", "is_new": True,
}


def card_record(frozen_at, **changes):
    """A frozen decision card (runtime/decision_card_file.freeze_cards)."""
    card = {
        "card_id": "cycle-20261123T145000Z-r.c1",
        "cycle_id": "cycle-20261123T145000Z-r",
        "written_at": "2026-11-23T14:55:00Z", "subject": "QRS",
        "action": "roll",
        "contract": {"right": "P", "strike": 50, "expiry": "2026-12-18"},
        "target": None,
        "instruction": {"action": "BUY", "quantity": 1, "order_type": "LMT",
                        "time_in_force": "DAY", "limit_price": -0.5,
                        "contract_id_ex": "0;;;111/1,222/-1"},
        "quote": {"at": "2026-11-23T14:54:00Z", "status": "LIVE",
                  "bid": 1.0, "ask": 1.2},
        "mac_verdict": "roll", "rationale": "Roll for a credit.",
        "deadline": "2026-11-23", **changes}
    return {"record_type": "decision_card",
            "record_id": f"decision-card:{card['card_id']}",
            "created_at": frozen_at,
            "payload": {"card": card, "sha256": "0" * 64,
                        "committed_at": frozen_at, "frozen_at": frozen_at}}


class CardFreezeTests(unittest.TestCase):
    """#914: an instruction no admitted run froze is frozen by the trading
    card the Mac froze for exactly that contract and side before IBKR
    created it, with the card's own terms and every valuation unknown."""

    def row(self, *cards, row=ROLL_ROW):
        records = [*accepted_read("c-read", [row],
                                  as_of="2026-11-23T15:10:00Z"), *cards]
        return by_ids(rows_for(records))[(row["id"],)]

    def test_the_card_frozen_before_the_create_freezes_it(self):
        from .decision_card_file import RECORD_TYPE
        from .decision_ledger import CARD_RECORD_TYPE

        self.assertEqual(CARD_RECORD_TYPE, RECORD_TYPE)
        frozen = self.row(card_record("2026-11-23T14:58:00Z"))["frozen"]
        self.assertEqual(
            (frozen["source"], frozen["at"], frozen["recommendation"]),
            ("decision_card", "2026-11-23T14:58:00Z", "Roll for a credit."))
        economics = frozen["economics"]
        self.assertEqual(
            [(leg["conid"], leg["direction"], leg["price"])
             for leg in economics["legs"]],
            [("111", 1, None), ("222", -1, None)])
        self.assertEqual(economics["combo"],
                         {"action": "BUY", "limit_price": -0.5})
        self.assertEqual(
            {name: alt["status"]
             for name, alt in economics["alternatives"].items()},
            dict.fromkeys(("roll", "close", "accept_assignment",
                           "do_nothing"), "unknown"))

    def test_only_an_exact_earlier_trading_card_counts(self):
        cases = {
            "frozen after the create": card_record("2026-11-23T15:01:00Z"),
            "frozen over twelve hours before": card_record(
                "2026-11-23T02:59:00Z"),
            "another underlying": card_record("2026-11-23T14:58:00Z",
                                              subject="XYZ"),
            "another roll": card_record("2026-11-23T14:58:00Z", instruction={
                **card_record("x")["payload"]["card"]["instruction"],
                "contract_id_ex": "0;;;111/1,333/-1"}),
            "the other side": card_record("2026-11-23T14:58:00Z", instruction={
                **card_record("x")["payload"]["card"]["instruction"],
                "action": "SELL"}),
            "not a trading card": card_record("2026-11-23T14:58:00Z",
                                              action="keep"),
            "no instruction": card_record("2026-11-23T14:58:00Z",
                                          instruction=None),
        }
        for name, record in cases.items():
            with self.subTest(name):
                self.assertIsNone(self.row(record)["frozen"])

    def test_a_sale_card_keeps_its_terms_and_doing_nothing_is_zero(self):
        row = {**ROLL_ROW, "id": "201", "side": "SELL",
               "contract_id_ex": "444@SMART"}
        frozen = self.row(card_record("2026-11-23T14:58:00Z", action="sell",
                                      instruction={
            "action": "SELL", "quantity": 1, "order_type": "LMT",
            "time_in_force": "DAY", "limit_price": 2.5,
            "contract_id_ex": "444"}), row=row)["frozen"]
        leg, = frozen["economics"]["legs"]
        self.assertEqual((leg["conid"], leg["side"], leg["strike"],
                          leg["price"], leg["price_basis"]),
                         ("444", "SELL", 50.0, 2.5, "card_limit"))
        self.assertEqual(frozen["economics"]["alternatives"]["do_nothing"],
                         {"value_per_share": 0.0, "status": "computed"})
