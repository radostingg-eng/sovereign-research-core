"""#416 Phase 2b fourth slice: read-side real outcome status words.
Synthetic journals only: every id, conid, price and date is invented."""
import json
import unittest

from runtime import book_events as be
from runtime.evaluation_records import evaluation_summary
from runtime.real_outcomes import (
    REAL_STATUSES,
    evaluation_real_statuses,
    instruction_real_statuses,
    real_outcome_summary,
)
from runtime.test_decision_cards import (
    accepted_read, create_event, delete_event, lifecycle, reconciliation,
)

CREATED = "2026-11-02T15:00:00.000Z"
EPOCH = "2026-11-02T15:00:00.000000Z"
PUT = {"asset_class": "OPT", "contract_id": 5001, "position": -1,
       "contract_description": "XYZ Nov20'26 50 Put @SMART"}
STOCK = {"asset_class": "STK", "contract_id": 7001, "position": 300,
         "contract_description": "XYZ"}


def single(instruction_id="101", *, side="SELL", conid="5001",
           created=CREATED, symbol="XYZ"):
    return {"id": instruction_id, "side": side,
            "contract_id_ex": f"{conid}@SMART", "symbol": symbol,
            "quantity": 1, "limit_price": 1.55, "order_type": "LMT",
            "tif": "GTC", "creation_time": created}


def combo(instruction_id="103", *, created=CREATED):
    """A roll: buy-to-close 5000, sell-to-open 5001, BUY for a credit."""
    return {**single(instruction_id, side="BUY", created=created),
            "contract_id_ex": "0;;;5000@SMART/1,5001@SMART/-1",
            "limit_price": -1.1}


def read(cycle_id, rows, *, as_of, positions=None):
    snapshot = {"as_of": as_of, "order_instructions": list(rows)}
    if positions is not None:
        snapshot["positions"] = list(positions)
    return accepted_read(cycle_id, list(rows), as_of=as_of,
                         snapshot=snapshot)


def staged_cycle(cycle_id, *rows, as_of="2026-11-02T15:05:00Z",
                 positions=None, status="recommended"):
    """A cycle that read, created and verified ``rows``, then its frozen
    evaluation record."""
    return [
        *read(cycle_id, rows, as_of=as_of, positions=positions),
        *(create_event(cycle_id, row["id"], instruction=dict(row), at=as_of)
          for row in rows),
        evaluation(cycle_id, [row["id"] for row in rows], status=status),
    ]


def evaluation(cycle_id, instruction_ids, *, status="recommended"):
    return {
        "record_type": "evaluation_record",
        "record_id": f"evaluation:{cycle_id}",
        "payload": {
            "cycle_id": cycle_id, "decision_status": status,
            "subject": "opportunity",
            "identity": {"instrument": "XYZ", "instrument_type": "option"},
            "instruction_ids": list(instruction_ids),
            "simulation": "not_simulatable:option_expression",
        },
    }


def flex(state, instruction_id="101", *, epoch=EPOCH, tag="a"):
    observation = (tag * 24)[:24]
    return {"record_type": "fill_observation",
            "payload": be.fill_payload(observation, instruction_id, epoch,
                                       state, "2026-11-03")}


def book(event_type, day="2026-11-20", underlying="XYZ"):
    return {"record_type": "book_event",
            "payload": be.event_payload(day, event_type, underlying)}


def submitted(cycle_id="c1", instruction_id="101",
              at="2026-11-03T15:00:00Z"):
    return lifecycle(cycle_id, "submitted", from_state="instruction_created",
                     instruction_id=instruction_id, at=at)


def executed(cycle_id="c1", instruction_id="101",
             at="2026-11-03T15:30:00Z"):
    return lifecycle(cycle_id, "executed", from_state="submitted",
                     instruction_id=instruction_id, at=at)


def assignment_journal(*, instruction=None, before=(PUT, STOCK),
                       after=(STOCK,), events=None, evidence=None):
    """Staged and executed in c1; positions read in c2 before and c3 after
    the book events."""
    return [
        *staged_cycle("c1", instruction or single()),
        *(evidence if evidence is not None else [submitted(), executed()]),
        *read("c2", [], as_of="2026-11-19T15:00:00Z", positions=before),
        *(events if events is not None else [book("assignment")]),
        *read("c3", [], as_of="2026-11-23T15:00:00Z", positions=after),
    ]


def status(records, cycle_id="c1"):
    return evaluation_real_statuses(records)[f"evaluation:{cycle_id}"]


def word(records, cycle_id="c1"):
    return status(records, cycle_id)["real_status"]


class StatusFromEvidenceTests(unittest.TestCase):

    def test_record_without_instructions_is_not_staged(self):
        records = [*read("c1", [], as_of="2026-11-02T15:05:00Z"),
                   evaluation("c1", [], status="wait")]
        self.assertEqual(status(records),
                         {"real_status": "not_staged", "instructions": []})

    def test_id_without_this_cycles_create_is_not_staged(self):
        records = [*staged_cycle("c0", single()),
                   evaluation("c1", ["101"])]
        self.assertEqual(status(records)["instructions"], [
            {"instruction_id": "101", "real_status": "not_staged"}])

    def test_saved_with_nothing_else_known_is_staged(self):
        records = [*staged_cycle("c1", single()),
                   *read("c2", [single()], as_of="2026-11-03T15:00:00Z")]
        self.assertEqual(word(records), "staged")

    def test_gone_from_saved_list_without_evidence_is_unknown(self):
        records = [*staged_cycle("c1", single()),
                   *read("c2", [], as_of="2026-11-03T15:00:00Z")]
        self.assertEqual(word(records), "unknown")
        # A row without a creation_time for the id is inconclusive.
        records[-2]["payload"]["output"]["snapshot"]["order_instructions"] = [
            {"id": "101"}]
        self.assertEqual(word(records), "staged")

    def test_host_lifecycle_words(self):
        cases = {
            "transmitted": [submitted()],
            "executed": [submitted(), executed()],
            "deleted": [delete_event("c1", "101")],
            "rejected": [lifecycle("c1", "rejected",
                                   from_state="instruction_created",
                                   instruction_id="101")],
            "instruction_expired": [lifecycle(
                "c1", "expired", from_state="instruction_created",
                instruction_id="101")],
            "unknown": [lifecycle("c1", "unknown",
                                  from_state="instruction_created",
                                  instruction_id="101")],
        }
        for expected, evidence in cases.items():
            with self.subTest(expected):
                records = [*staged_cycle("c1", single()), *evidence]
                self.assertEqual(word(records), expected)

    def test_reconciliation_trades_read_is_executed(self):
        records = [*staged_cycle("c1", single()), reconciliation(
            "c1", execution_state="executed", instruction_id="101")]
        self.assertEqual(word(records), "executed")
        records[-1]["payload"]["disagreements"] = ["side"]
        self.assertEqual(word(records), "unknown")

    def test_flex_candidates_for_the_exact_epoch(self):
        for state, expected in (("fill_candidate", "fill_candidate"),
                                ("partial_candidate", "partial_candidate"),
                                ("mismatch", "staged"),
                                ("ambiguous", "staged")):
            with self.subTest(state):
                records = [*staged_cycle("c1", single()), flex(state)]
                self.assertEqual(word(records), expected)
        other_epoch = [*staged_cycle("c1", single()), flex(
            "fill_candidate", epoch="2026-11-01T15:00:00.000000Z")]
        self.assertEqual(word(other_epoch), "staged")

    def test_vocabulary_is_closed(self):
        records = [*staged_cycle("c1", single()), flex("fill_candidate")]
        self.assertIn(word(records), REAL_STATUSES)


class PrecedenceTests(unittest.TestCase):

    def test_flex_never_overrides_host_executed_or_terminal(self):
        for evidence, expected in (
            ([submitted(), executed()], "executed"),
            ([delete_event("c1", "101")], "deleted"),
            ([lifecycle("c1", "rejected", from_state="instruction_created",
                        instruction_id="101")], "rejected"),
            ([lifecycle("c1", "expired", from_state="instruction_created",
                        instruction_id="101")], "instruction_expired"),
        ):
            with self.subTest(expected):
                for order in (evidence + [flex("fill_candidate")],
                              [flex("fill_candidate")] + evidence):
                    records = [*staged_cycle("c1", single()), *order]
                    self.assertEqual(word(records), expected)

    def test_transmitted_plus_fill_candidate_reads_fill_candidate(self):
        # Flex refines a transmission it is consistent with; without the
        # host's own trades read it is never executed.
        records = [*staged_cycle("c1", single()), submitted(),
                   flex("partial_candidate"), flex("fill_candidate", tag="b")]
        self.assertEqual(word(records), "fill_candidate")
        records.append(flex("mismatch", tag="c"))
        self.assertEqual(word(records), "transmitted")

    def test_gone_from_saved_list_then_flex_candidate(self):
        records = [*staged_cycle("c1", single()),
                   *read("c2", [], as_of="2026-11-03T15:00:00Z"),
                   flex("fill_candidate")]
        self.assertEqual(word(records), "fill_candidate")

    def test_host_precedence_ignores_journal_order(self):
        delete = delete_event("c1", "101")
        for evidence in ([delete, submitted()], [submitted(), delete]):
            records = [*staged_cycle("c1", single()), *evidence]
            self.assertEqual(word(records), "transmitted")
        expired = lifecycle("c1", "expired", from_state="submitted",
                            instruction_id="101")
        records = [*staged_cycle("c1", single()), submitted(), expired]
        self.assertEqual(word(records), "instruction_expired")


class MultipleInstructionTests(unittest.TestCase):

    def test_combo_is_one_instruction(self):
        records = [*staged_cycle("c1", combo()),
                   flex("fill_candidate", "103")]
        self.assertEqual(status(records), {
            "real_status": "fill_candidate",
            "instructions": [
                {"instruction_id": "103", "real_status": "fill_candidate"}]})

    def test_record_lists_each_instruction_and_summarizes(self):
        legs = (single("100", side="BUY", conid="5000"),
                single("101", created="2026-11-02T15:00:04.000Z"))
        records = [*staged_cycle("c1", *legs), submitted(instruction_id="100"),
                   executed(instruction_id="100")]
        self.assertEqual(status(records), {
            "real_status": "mixed",
            "instructions": [
                {"instruction_id": "100", "real_status": "executed"},
                {"instruction_id": "101", "real_status": "staged"}]})
        records += [lifecycle("c1", "submitted",
                              from_state="instruction_created",
                              instruction_id="101"),
                    lifecycle("c1", "executed", from_state="submitted",
                              instruction_id="101")]
        # The test lifecycle helper reuses one event id per cycle and state,
        # so give the second leg's events their own ids.
        records[-2]["payload"]["event_id"] = "event:c1:submitted:101"
        records[-1]["payload"]["event_id"] = "event:c1:executed:101"
        self.assertEqual(word(records), "executed")

    def test_reused_id_in_a_later_cycle_is_a_new_epoch(self):
        later = single(created="2026-11-05T15:00:00.000Z")
        records = [*staged_cycle("c1", single()), delete_event("c1", "101"),
                   *staged_cycle("c2", later, as_of="2026-11-05T15:05:00Z")]
        statuses = evaluation_real_statuses(records)
        self.assertEqual(statuses["evaluation:c1"]["real_status"], "deleted")
        self.assertEqual(statuses["evaluation:c2"]["real_status"], "staged")


class BookEventTests(unittest.TestCase):
    """assigned, exercised, expired: only when unambiguous."""

    journal = staticmethod(assignment_journal)

    def test_assignment_of_the_only_shrinking_option_is_assigned(self):
        self.assertEqual(word(self.journal()), "assigned")

    def test_expiry_and_exercise(self):
        self.assertEqual(word(self.journal(
            events=[book("expiry_worthless")])), "expired")
        call = {**PUT, "position": 1,
                "contract_description": "XYZ Nov20'26 50 Call @SMART"}
        long_call = self.journal(instruction=single(side="BUY"),
                                 before=(call,), after=(),
                                 events=[book("exercise")])
        self.assertEqual(word(long_call), "exercised")
        # A long option is never assigned, a short one never exercised.
        self.assertEqual(word(self.journal(
            instruction=single(side="BUY"), before=(call,), after=())),
            "executed")
        self.assertEqual(word(self.journal(events=[book("exercise")])),
                         "executed")

    def test_combo_sold_leg_assigned(self):
        records = self.journal(instruction=combo(), evidence=[
            submitted(instruction_id="103"), executed(instruction_id="103")])
        self.assertEqual(word(records), "assigned")

    def test_ambiguous_matches_are_not_claimed(self):
        other_put = {**PUT, "contract_id": 5009,
                     "contract_description": "XYZ Dec18'26 45 Put @SMART"}
        unparsed = {**other_put, "contract_description": "weird"}
        no_conid = {key: value for key, value in other_put.items()
                    if key != "contract_id"}
        other_name = {**other_put, "contract_description":
                      "ABC Nov20'26 45 Put @SMART"}
        cases = {
            "another option on the name shrinks": self.journal(
                before=(PUT, other_put, STOCK), after=(STOCK,)),
            "an option of unknown underlying shrinks": self.journal(
                before=(PUT, unparsed), after=()),
            "an untracked option row": self.journal(
                before=(PUT, no_conid), after=(no_conid,)),
            "a second event on the name in the window": self.journal(
                events=[book("assignment"),
                        book("corporate_action", day="2026-11-19")]),
            "the option did not shrink": self.journal(after=(PUT, STOCK)),
            "no read after the event yet": self.journal()[:-2],
            "event before the execution": self.journal(
                evidence=[submitted(), executed(at="2026-11-21T15:00:00Z")]),
            "never executed by the host": self.journal(
                evidence=[flex("fill_candidate")]),
            "other underlying": self.journal(
                events=[book("assignment", underlying="ABC")]),
        }
        for name, records in cases.items():
            with self.subTest(name):
                self.assertNotIn(word(records),
                                 {"assigned", "expired", "exercised"})
        # Another name shrinking in the same window does not matter.
        self.assertEqual(word(self.journal(
            before=(PUT, other_name), after=())), "assigned")

    def test_each_executed_instruction_on_the_contract_is_assigned(self):
        second = single("102", created="2026-11-02T15:00:04.000Z")
        records = self.journal()
        records[3:3] = [
            *staged_cycle("c4", second, as_of="2026-11-04T15:05:00Z"),
            lifecycle("c4", "submitted", from_state="instruction_created",
                      instruction_id="102", at="2026-11-04T16:00:00Z"),
            lifecycle("c4", "executed", from_state="submitted",
                      instruction_id="102", at="2026-11-04T16:30:00Z"),
        ]
        statuses = evaluation_real_statuses(records)
        self.assertEqual(statuses["evaluation:c1"]["real_status"], "assigned")
        self.assertEqual(statuses["evaluation:c4"]["real_status"], "assigned")


class StabilityTests(unittest.TestCase):

    def test_prefixes_progress_and_recompute_identically(self):
        records = assignment_journal()
        records[5:5] = [flex("fill_candidate")]
        seen = []
        for end in range(len(records) + 1):
            prefix = records[:end]
            if not any(r["record_type"] == "evaluation_record"
                       for r in prefix):
                continue
            first = evaluation_real_statuses(prefix)
            self.assertEqual(first, evaluation_real_statuses(
                json.loads(json.dumps(prefix))))
            current = first["evaluation:c1"]["real_status"]
            if not seen or seen[-1] != current:
                seen.append(current)
        self.assertEqual(seen, ["staged", "transmitted", "fill_candidate",
                                "executed", "assigned"])

    def test_unrelated_records_change_nothing(self):
        records = assignment_journal()
        expected = evaluation_real_statuses(records)
        noise = [
            *staged_cycle("c9", single("900", conid="9001", symbol="ABC"),
                          as_of="2026-11-24T15:05:00Z"),
            lifecycle("c9", "rejected", from_state="instruction_created",
                      instruction_id="900"),
            flex("fill_candidate", "900", tag="d"),
            book("assignment", day="2026-11-24", underlying="ABC"),
        ]
        statuses = evaluation_real_statuses(records + noise)
        self.assertEqual(statuses["evaluation:c1"],
                         expected["evaluation:c1"])
        self.assertEqual(statuses["evaluation:c9"]["real_status"], "rejected")


class SavedInstructionTests(unittest.TestCase):
    """Saved instructions no create explains, per instruction."""

    def test_saved_rows_get_the_same_words(self):
        rows = [single("100", side="BUY", conid="5000"), single("101"),
                single("102", created="2026-11-02T15:00:09.000Z")]
        records = [
            *read("c1", rows, as_of="2026-11-02T15:05:00Z"),
            *read("c2", rows[1:], as_of="2026-11-03T15:05:00Z"),
            flex("fill_candidate", "101"),
            lifecycle("c1", "rejected", from_state="instruction_created",
                      instruction_id="102", at="2026-11-03T16:00:00Z"),
        ]
        statuses = {row["instruction_id"]: row
                    for row in instruction_real_statuses(records)}
        self.assertEqual(
            {key: row["real_status"] for key, row in statuses.items()},
            {"100": "unknown", "101": "fill_candidate", "102": "rejected"})
        self.assertEqual({row["source"] for row in statuses.values()},
                         {"saved_read"})
        self.assertEqual(statuses["101"]["instruction_epoch"], EPOCH)

    def test_creates_are_listed_once(self):
        records = [*staged_cycle("c1", single()),
                   *read("c2", [single()], as_of="2026-11-03T15:00:00Z")]
        self.assertEqual(instruction_real_statuses(records), [{
            "instruction_id": "101", "instruction_epoch": EPOCH,
            "source": "create", "real_status": "staged"}])


class FeedbackTests(unittest.TestCase):

    def test_real_outcomes_are_compact_words(self):
        records, rows = [], []
        for index in range(12):
            cycle_id = f"c{index:02d}"
            rows.append(single(f"1{index:02d}",
                               created=f"2026-11-02T15:00:{index:02d}.000Z"))
            # Each cycle's read still lists every earlier instruction.
            records += [
                *read(cycle_id, rows, as_of=f"2026-11-02T16:{index:02d}:00Z"),
                create_event(cycle_id, rows[-1]["id"],
                             instruction=dict(rows[-1])),
                evaluation(cycle_id, [rows[-1]["id"]]),
            ]
        records += [evaluation("c99", [], status="wait"),
                    lifecycle("c00", "submitted",
                              from_state="instruction_created",
                              instruction_id="100")]
        summary = evaluation_summary(records)["real_outcomes"]
        self.assertEqual(summary["total"], 13)
        self.assertEqual(summary["with_instructions"], 12)
        self.assertEqual(summary["by_status"], {
            "not_staged": 1, "staged": 11, "transmitted": 1})
        self.assertEqual(summary["by_instruction_status"],
                         {"staged": 11, "transmitted": 1})
        self.assertEqual(len(summary["recent"]), 10)
        self.assertEqual(summary["not_shown"], 2)
        self.assertEqual(summary["recent"][-1], {
            "cycle_id": "c11", "instrument": "XYZ",
            "decision_status": "recommended", "real_status": "staged",
            "instruction_statuses": ["staged"]})
        for row in summary["recent"]:
            for value in row.values():
                if isinstance(value, list):
                    self.assertTrue(all(isinstance(v, str) for v in value))
                else:
                    self.assertIsInstance(value, str)
        text = json.dumps(summary)
        for private in ("1.55", "5001", "101", "SMART", "LMT"):
            self.assertNotIn(private, text)
        self.assertLess(len(text), 4096)

    def test_empty_journal(self):
        summary = real_outcome_summary([], [])
        self.assertEqual(
            {key: summary[key] for key in (
                "total", "with_instructions", "by_status", "recent")},
            {"total": 0, "with_instructions": 0, "by_status": {},
             "recent": []})


if __name__ == "__main__":
    unittest.main()
