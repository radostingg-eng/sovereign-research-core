"""His verdicts reach the next thesis; a rejected sale needs a newer one (#416).

Gate DQ14 and plan item 39: the operator's verdicts and reasons
(operator/instruction_answers.jsonl, operator/dispositions.jsonl and the
dated views of OPERATOR_PREFERENCES.md) reach the panel and bootstrap
thesis packets and the drafts' operator_views with a treatment each;
staging warns resale_without_newer_thesis (never refuses) on a new sale
that repeats a contract family he rejected unless it cites a thesis version
written after his rejection; NEXT_RUN theses rows carry his latest verdict.
Synthetic, QKVQ-like records only.
"""
from contextlib import redirect_stdout
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pytest
# Operator tooling (ops/) is not part of the shared core; these tests run where it is installed.
thesis_draft = pytest.importorskip("ops.thesis_draft")
from . import cutover_activation as ca
from .audit_store import AuditJournal
from .decision_cards import build_decision_cards
from .engine import canonical_json, make_record
from .host_feedback import explain
from .operator_views import (
    OMITTED,
    latest_verdict_lines,
    load_verdicts,
    public_words,
    views_for,
)
from .rejected_resale import (
    CARD_KEY,
    CODE,
    card_note,
    resale_warnings,
)
from .run_host_cycle import main
from .staged_intake import process_staging
from .test_put_cash_coverage_cutover import PUT_CONTRACT, PUT_ID, new_option
from .theses import next_run_block, work_order_inputs

AGENT = "agent on the operator's behalf"
QKVQ_160 = "7160@SMART"
QKVQ_100 = "7100@SMART"
REASON_100 = (
    "I'd reject hood beacuse I think it will go much higher than 100, and "
    "selling a call for 100 might mean I need to loose my stocks for "
    "horribly low price")
REASON_160 = "I rejected one options contract for sell call for QKVQ"
ANSWERS = [
    {"instruction_id": "705", "answer": "rejected", "words": REASON_160,
     "at": "2026-09-16T09:35:00Z", "recorded_by": AGENT},
    {"instruction_id": "700", "answer": "rejected", "words": REASON_100,
     "at": "2026-09-16T15:22:20Z", "recorded_by": AGENT},
]
AS_OF = "2026-09-17T16:00:00Z"


def sale(description, contract, *, symbol="QKVQ"):
    return {"action": "SELL_TO_OPEN", "symbol": symbol,
            "contract_description": description, "contract_id_ex": contract,
            "quantity": 1, "order_type": "LIMIT", "limit_price": 20.0,
            "time_in_force": "DAY"}


def listed(instruction_id, created, contract, symbol="QKVQ"):
    return {"id": instruction_id, "creation_time": created, "symbol": symbol,
            "contract_id_ex": contract, "side": "SELL", "quantity": 1,
            "order_type": "LIMIT", "limit_price": 20.0, "tif": "DAY"}


def accepted_cycle(cycle_id, at, rows, instruction=None):
    """An accepted cycle's portfolio read (IBKR's saved list), its decision
    stage and its receipt, as the journal holds them."""
    records = [{
        "record_id": f"cycle-stage:{cycle_id}:portfolio",
        "record_type": "cycle_stage", "created_at": at,
        "payload": {"cycle_id": cycle_id, "stage_id": "portfolio",
                    "output": {"snapshot": {"as_of": at,
                                            "order_instructions": rows}}}}]
    if instruction is not None:
        records.append({
            "record_id": f"cycle-stage:{cycle_id}:decision",
            "record_type": "cycle_stage", "created_at": at,
            "payload": {"cycle_id": cycle_id, "stage_id": "decision",
                        "output": {"status": "recommended",
                                   "instruction": instruction}}})
    records.append({
        "record_id": f"cycle-receipt:{cycle_id}",
        "record_type": "cycle_receipt", "created_at": at,
        "payload": {"cycle_id": cycle_id, "status": "completed",
                    "completed_at": at}})
    return records


def hood_journal():
    """105-like: a QKVQ 160 call an accepted run staged. 100-like: a QKVQ
    100 call a refused run staged (its terms only in the archive), first
    listed by a later accepted read."""
    return [
        *accepted_cycle(
            "cycle-20260915T150000Z-qkvq160", "2026-09-15T15:10:00Z",
            [listed("705", "2026-09-15T15:05:00Z", QKVQ_160)],
            sale("QKVQ January 19, 2029 160 Call", QKVQ_160)),
        *accepted_cycle(
            "cycle-20260916T160000Z-digest1", "2026-09-16T16:10:00Z",
            [listed("705", "2026-09-15T15:05:00Z", QKVQ_160),
             listed("700", "2026-09-16T14:05:00Z", QKVQ_100)]),
    ]


def thesis_version(written_at, *, views=()):
    scenarios = {
        name: {"p": p, "price": price, "drivers": [
            {"claim": f"{name} driver", "source": "10-Q filed 2026-08-01",
             "observed_at": "2026-09-10"}]}
        for name, p, price in (("bear", 0.2, 60.0), ("base", 0.5, 110.0),
                               ("bull", 0.3, 300.0))}
    return {
        "record_id": "thesis-version:QKVQ:v1", "record_type": "thesis_version",
        "created_at": written_at,
        "payload": {"schema_version": 1, "symbol": "QKVQ", "version": 1,
                    "version_id": "thesis:QKVQ:v1", "written_at": written_at,
                    "cycle_id": "cycle-thesis-hood", "horizon": "2029-01-19",
                    "scenarios": scenarios, "kill_signals": [],
                    "upgrade_signals": [], "operator_views": list(views),
                    "challenger": None, "supersedes": None,
                    "provenance": {"kind": "host"}}}


def candidate(description, contract=QKVQ_100, *, cite=None, symbol="QKVQ"):
    decision = {"status": "recommended",
                "instruction": sale(description, contract, symbol=symbol)}
    if cite:
        decision["thesis_version_id"] = cite
    return {"cycle_id": "cycle-20260917T155000Z-qkvqcall", "as_of": AS_OF,
            "decision": decision}


class HoodProfile(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="operator-views-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "operator").mkdir()
        self.write("operator/instruction_answers.jsonl",
                   "".join(json.dumps(row) + "\n" for row in ANSWERS))
        archive = self.root / "host_staging" / "rejected"
        archive.mkdir(parents=True)
        (archive / "cycle-20260916T140000Z-qkvq100.semantic-ab.json").write_text(
            json.dumps({"cycle_id": "cycle-20260916T140000Z-qkvq100",
                        "decision": {"instruction": sale(
                            "QKVQ JAN 19 '29 100 Call", QKVQ_100)}}),
            encoding="utf-8")
        self.records = hood_journal()

    def write(self, name, text):
        (self.root / name).write_text(text, encoding="utf-8")

    def warnings(self, value, records=()):
        return resale_warnings(value, [*self.records, *records],
                               profile_root=self.root)


class VerdictsTests(HoodProfile):
    def test_answers_bind_to_the_rejected_contracts_through_the_journal(self):
        rows = load_verdicts(self.root, self.records)
        self.assertEqual(
            [(row["instruction_id"], row["symbol"], row["contract"])
             for row in rows],
            [("705", "QKVQ", {"symbol": "QKVQ", "right": "CALL",
                              "strike": 160.0, "expiry": "2029-01-19"}),
             # The refused run's archived candidate names the 100 call.
             ("700", "QKVQ", {"symbol": "QKVQ", "right": "CALL",
                              "strike": 100.0, "expiry": "2029-01-19"})])

    def test_every_view_and_reason_reaches_the_packets_in_public_words(self):
        self.write("operator/dispositions.jsonl", json.dumps({
            "card_id": "card:saved-instruction:QKVQ:2026-09-15T15:05:00Z",
            "disposition": "rejected", "at": "2026-09-16T09:35:00Z",
            "note": f'Instruction 705. Operator, 2026-09-16: "{REASON_160}".',
        }) + "\n")
        self.write("OPERATOR_PREFERENCES.md",
                   "## Strikes\n\n- His dated views (inputs, not rules): "
                   "QKVQ, 2026-09-16: expects it to go much higher than 100;\n"
                   "  QZXX, 2026-09-14: no view yet.\n")
        rows = load_verdicts(self.root, self.records)
        from ops.astra_analysts import is_view_text

        # The panel packet: the strict filter turns "my stocks" into [...];
        # the disposition quoting the same words on the same day is one row.
        self.assertEqual(views_for("QKVQ", rows, allowed=is_view_text), [
            {"date": "2026-09-16", "verdict": "rejected", "words": (
                "I'd reject hood beacuse I think it will go much higher "
                f"than 100, {OMITTED}")},
            {"date": "2026-09-16", "verdict": "rejected", "words": REASON_160},
            {"date": "2026-09-16",
             "words": "expects it to go much higher than 100"},
        ])
        # The bootstrap packet (the thesis record's filter) keeps them whole.
        self.assertEqual(views_for("QKVQ", rows)[0]["words"], REASON_100)
        self.assertEqual(views_for("QZXX", rows), [
            {"date": "2026-09-14", "words": "no view yet."}])

    def test_public_words_mark_what_they_leave_out(self):
        self.assertEqual(
            public_words("Too low, we hold 500 shares, much higher later.",
                         allowed=lambda text: "500" not in text),
            f"Too low, {OMITTED} much higher later.")
        self.assertEqual(public_words("we hold 500 shares",
                                      allowed=lambda text: False), "")

    def test_next_run_rows_carry_the_latest_verdict_in_one_line(self):
        now = datetime(2026, 9, 17, 16, tzinfo=timezone.utc)
        block = next_run_block(
            work_order_inputs(self.records, now=now, profile_root=self.root),
            held=["QKVQ", "QZXX"])
        rows = {row["symbol"]: row for row in block["thesis_needed"]}
        line = rows["QKVQ"]["latest_verdict"]
        self.assertTrue(line.startswith(
            "2026-09-16 rejected 100 call 2029-01-19: I'd reject hood"), line)
        self.assertLess(len(line), 150)
        self.assertNotIn("latest_verdict", rows["QZXX"])
        # Only verdicts given by then.
        before = datetime(2026, 9, 16, 12, tzinfo=timezone.utc)
        self.assertEqual(latest_verdict_lines(
            load_verdicts(self.root, self.records, until=before), ["QKVQ"]),
            {"QKVQ": f"2026-09-16 rejected 160 call 2029-01-19: {REASON_160}"})

    def test_the_bootstrap_writer_requires_a_treatment_for_every_view(self):
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(thesis_draft.main(
                ["--views", "QKVQ", "--repo", str(self.root)]), 0)
        rows = json.loads(output.getvalue())
        self.assertEqual([(row["words"], row["at"], row["how_treated"])
                          for row in rows],
                         [(REASON_100, "2026-09-16", ""),
                          (REASON_160, "2026-09-16", "")])
        required = thesis_draft.required_views(self.root, "QKVQ")
        draft = thesis_version("2026-09-17T08:00:00Z")["payload"]
        content = {key: draft[key] for key in (
            "horizon", "scenarios", "kill_signals", "upgrade_signals")}
        now = datetime(2026, 9, 17, 9, tzinfo=timezone.utc)
        rows[0]["how_treated"] = "Agree: the bull band puts most odds above 100."
        record, problems = thesis_draft.build_draft_record(
            {"symbol": "QKVQ", **content, "operator_views": rows[:1]},
            worker_id="bootstrap-agent", provenance="bootstrap_agent",
            now=now, required_views=required)
        self.assertIsNone(record)
        self.assertEqual(problems, ["operator_view_untreated:2026-09-16:2"])
        rows[1]["how_treated"] = "No case was made for the 160 call."
        record, problems = thesis_draft.build_draft_record(
            {"symbol": "QKVQ", **content, "operator_views": rows},
            worker_id="bootstrap-agent", provenance="bootstrap_agent",
            now=now, required_views=required)
        self.assertEqual(problems, [])
        self.assertEqual(record["result"]["operator_views"][0]["words"],
                         REASON_100)


class ResaleTests(HoodProfile):
    def test_a_call_repeating_the_rejections_without_a_newer_thesis_is_warned(self):
        expected = [f"{CODE}:QKVQ:700:2026-09-16"]
        self.assertEqual(self.warnings(candidate("QKVQ JAN 19 '29 105 Call")),
                         expected)
        # A thesis written between the two rejections is not newer than the
        # latest one it repeats.
        between = thesis_version("2026-09-16T12:00:00Z")
        self.assertEqual(self.warnings(candidate(
            "QKVQ JAN 19 '29 105 Call", cite="thesis:QKVQ:v1"), [between]),
            expected)
        # A 150 call repeats only the 160 rejection, which that thesis is
        # newer than.
        self.assertEqual(self.warnings(candidate("QKVQ JAN 19 '29 150 Call")),
                         [f"{CODE}:QKVQ:705:2026-09-16"])
        self.assertEqual(self.warnings(candidate(
            "QKVQ JAN 19 '29 150 Call", cite="thesis:QKVQ:v1"), [between]), [])

    def test_a_newer_thesis_carrying_his_views_clears_it(self):
        newer = thesis_version("2026-09-16T20:00:00Z", views=[
            {"words": REASON_100, "at": "2026-09-16",
             "how_treated": "Agree: most odds sit above 100."},
            {"words": REASON_160, "at": "2026-09-16",
             "how_treated": "No case was made for the 160 call."}])
        self.assertEqual(self.warnings(candidate(
            "QKVQ JAN 19 '29 105 Call", cite="thesis:QKVQ:v1"), [newer]), [])
        # Cited by no one, the newer version does not count.
        self.assertEqual(self.warnings(candidate("QKVQ JAN 19 '29 105 Call"),
                                       [newer]),
                         [f"{CODE}:QKVQ:700:2026-09-16"])

    def test_another_family_is_not_warned(self):
        for description, symbol in (
                ("QKVQ JAN 19 '29 200 Call", "QKVQ"),   # above both strikes
                ("QKVQ JAN 19 '29 100 Put", "QKVQ"),    # another right
                ("QKVQ JAN 15 '27 100 Call", "QKVQ"),   # a far nearer expiry
                ("QWJJ JAN 19 '29 100 Call", "QWJJ")):  # another name
            with self.subTest(description):
                self.assertEqual(self.warnings(candidate(
                    description, symbol=symbol)), [])

    def test_a_rejection_after_the_run_or_a_roll_is_not_checked(self):
        value = candidate("QKVQ JAN 19 '29 105 Call")
        value["as_of"] = "2026-09-16T12:00:00Z"
        self.assertEqual(self.warnings(value),
                         [f"{CODE}:QKVQ:705:2026-09-16"])
        roll = candidate("QKVQ JAN 19 '29 105 Call")
        roll["decision"]["instruction"]["action"] = "ROLL"
        self.assertEqual(self.warnings(roll), [])

    def test_a_later_line_for_the_same_instruction_corrects_it(self):
        self.write("operator/instruction_answers.jsonl", "".join(
            json.dumps(row) + "\n" for row in [*ANSWERS, {
                **ANSWERS[1], "answer": "expired", "words": "It just expired",
                "at": "2026-09-17T09:00:00Z"}]))
        self.assertEqual(self.warnings(candidate("QKVQ JAN 19 '29 105 Call")),
                         [f"{CODE}:QKVQ:705:2026-09-16"])

    def test_the_card_and_the_guidance_say_it(self):
        receipt = {"admission_warnings": [f"{CODE}:QKVQ:700:2026-09-16"]}
        self.assertEqual(card_note(receipt), (
            "repeats a sale the operator rejected on 2026-09-16 (instruction "
            "700) and cites no thesis version written after that rejection"))
        self.assertIsNone(card_note({"admission_warnings": []}))
        entry = explain(f"{CODE}:QKVQ:700:2026-09-16")
        self.assertEqual((entry["code"], entry["detail"]),
                         (CODE, "QKVQ:700:2026-09-16"))
        self.assertIn("Warning only", entry["means"])


class StagingEndToEndTests(unittest.TestCase):
    """Staging warns, execution keeps the cycle and the card shows it."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="resale-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.inputs = self.root / "host_input"
        self.staging = self.root / "host_staging"
        for folder in (self.inputs, self.staging, self.root / "audit",
                       self.root / "operator"):
            folder.mkdir()
        (self.inputs / ".promotion_policy.json").write_text(
            json.dumps({"schema_version": 1, "legacy_files": []}),
            encoding="utf-8")
        # The operator rejected an earlier sale of the same QWK put.
        (self.root / "operator" / "instruction_answers.jsonl").write_text(
            json.dumps({"instruction_id": "590", "answer": "rejected",
                        "words": "Too cheap for that strike",
                        "at": "2026-09-12T10:00:00Z",
                        "recorded_by": AGENT}) + "\n", encoding="utf-8")
        # Staging reads the run that staged it (the journal records passed to
        # it); the executor's journal holds an QWK thesis written before
        # the rejection.
        self.earlier = accepted_cycle(
            "cycle-20260910T150000Z-qwkput0", "2026-09-10T15:10:00Z",
            [listed("590", "2026-09-10T15:05:00Z", PUT_CONTRACT, "QWK")],
            sale("QWK Dec18'28 40 Put", PUT_CONTRACT, symbol="QWK"))
        older = thesis_version("2026-09-11T08:00:00Z")
        older["payload"].update(symbol="QWK", version_id="thesis:QWK:v1")
        self.journal_path = self.root / "audit" / "host-cycle.jsonl"
        record = make_record(
            "thesis-version:QWK:v1", "thesis_version", "sovereign-host",
            older["payload"], (), None, created_at=older["created_at"])
        self.journal_path.write_text(canonical_json(record) + "\n",
                                     encoding="utf-8")
        self.journal = AuditJournal(self.journal_path)

    def test_staging_warns_and_the_card_says_resale_check(self):
        value = new_option()
        value["decision"]["thesis_version_id"] = "thesis:QWK:v1"
        (self.staging / f"{value['cycle_id']}.semantic.json").write_text(
            json.dumps(value, indent=2) + "\n", encoding="utf-8")
        with ca.state_override(ca.EMPTY_STATE):
            promoted, refused = process_staging(
                self.staging, self.inputs,
                records=[*self.earlier, *self.journal.read()])
            self.assertEqual(refused, [], refused and refused[0]["reason"])
            self.assertEqual(len(promoted), 1)
            with patch("runtime.integrity.AUDIT_DIR", self.root / "audit"):
                self.assertEqual(main([
                    "--input-dir", str(self.inputs),
                    "--journal", str(self.journal_path)]), 0)
        warning = f"{CODE}:QWK:590:2026-09-12"
        receipt = next(
            record["payload"] for record in self.journal.read()
            if record["record_type"] == "cycle_receipt"
            and record["payload"]["cycle_id"] == value["cycle_id"])
        self.assertEqual(receipt["status"], "completed")
        self.assertIn(warning, receipt["admission_warnings"])
        [card] = [card for card in build_decision_cards(self.journal.read())
                  if PUT_ID in card["instruction_ids"]]
        self.assertEqual(card[CARD_KEY], card_note(receipt))


if __name__ == "__main__":
    unittest.main()
