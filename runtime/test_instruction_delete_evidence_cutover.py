"""A host delete proved by its own call and read-back.

Incident 2026-10-29 (cycle-20261029T165518Z-syn20, synthetic terms):
the run listed saved instruction 100, deleted it (the connector's
``delete_order_instruction`` returned ``{}``) and listed the saved
instructions again without it; its lifecycle row cited both calls under
the connector's own names and was refused with
``instruction_deletion_requires_explicit_evidence``.
"""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from .decision_cards import (
    build_decision_cards, recorded_host_deletions, summarise,
)
from .feedback_diet import load_read_model
from .host_feedback import (
    REFUSAL_GUIDANCE, mark_recorded_deletions, parse_reason, write_feedback,
)
from .instruction_chain import CandidateArchives
from .recommendations import summarise as open_recommendations
from .run_host_cycle import validate_input
from .test_decision_cards import accepted_read, create_event
from .test_run_host_cycle import sample_input

CUTOVER_PATCH = ("runtime.instruction_delete_evidence_cutover."
                 "INSTRUCTION_DELETE_EVIDENCE_EFFECTIVE_AT")
PAST = "2026-01-01T00:00:00Z"
CREATOR = "cycle-20261029T145500Z-census1"
DELETER = "cycle-20261029T165518Z-census2"
READER = "cycle-20261029T190657Z-chain3"
SAVED = {"id": "100", "symbol": "XYZ", "side": "BUY", "quantity": 5,
         "contract_id_ex": "0;;;7000011@SMART/1,7000012@SMART/-1",
         "order_type": "LIMIT", "limit_price": -1.25, "tif": "DAY",
         "creation_time": "2026-10-29T14:57:41.544Z",
         "expiration": "2026-10-29T20:00:00.000Z"}
CODE = "instruction_deletion_requires_explicit_evidence:0"


def get(*rows):
    return {"operation": "get", "tool": "get_order_instructions",
            "request": {}, "result": {"instructions": list(rows)}}


def delete(instruction_id="100"):
    return {"operation": "delete", "tool":
            "mcp__Interactive_Brokers__IBKR___delete_order_instruction",
            "request": {"id": instruction_id}, "result": {}}


def census2(*, after=(), deleted="100", evidence=None):
    """The refused run's shape: a read listing 100, the delete, a read
    ``after`` it, and a row to deleted citing the connector names."""
    return sample_input(
        order_instructions=list(after),
        order_instruction_activity=[get(SAVED), delete(deleted),
                                    get(*after)],
        instruction_lifecycle_updates=[{
            "recommendation_id": CREATOR,
            "event_id": "census2-delete-100",
            "from_state": "instruction_created",
            "to_state": "deleted",
            "evidence_ids": ["100"],
            "evidence": evidence if evidence is not None else [
                {"tool": "delete_order_instruction", "result": {}},
                {"tool": "get_order_instructions",
                 "result": {"instructions": list(after)}}],
            "metadata": {"ibkr_instruction_id": "100"},
        }])


class DeletionEvidenceGateTests(unittest.TestCase):

    def test_the_connector_names_are_refused_before_the_revision(self):
        self.assertIn(CODE, validate_input(census2(), "census2.json"))

    def test_the_connector_names_count_once_the_revision_is_active(self):
        with patch(CUTOVER_PATCH, PAST):
            self.assertEqual(validate_input(census2(), "census2.json"), [])

    def test_the_runs_own_delete_and_read_back_are_the_proof(self):
        # No delete words in the row at all: the activity proves it.
        value = census2(evidence=[{"tool": "get account orders",
                                   "result": {"orders": []}}])
        self.assertIn(CODE, validate_input(value, "census2.json"))
        with patch(CUTOVER_PATCH, PAST):
            self.assertEqual(validate_input(value, "census2.json"), [])

    def test_no_proof_without_a_read_back_of_that_id(self):
        evidence = [{"tool": "get account orders", "result": {}}]
        still_listed = census2(evidence=evidence)
        still_listed["order_instruction_activity"][-1] = get(SAVED)
        other_id = census2(deleted="101", evidence=evidence)
        no_read = census2(evidence=evidence)
        no_read["order_instruction_activity"].pop()
        with patch(CUTOVER_PATCH, PAST):
            for value in (still_listed, other_id, no_read):
                with self.subTest(value=value["order_instruction_activity"]):
                    self.assertIn(CODE, validate_input(value, "c.json"))

    def test_a_listing_that_still_shows_the_id_still_conflicts(self):
        with patch(CUTOVER_PATCH, PAST):
            self.assertIn(
                "instruction_deletion_conflicts_with_fresh_connector_state:"
                "0:100",
                validate_input(census2(after=[SAVED]), "census2.json"))


def journal():
    """Live shape: the creator's receipt was recovered after the delete
    run had started; the host then reported the epoch unknown."""
    lifecycle_unknown = {
        "record_type": "lifecycle_event",
        "created_at": "2026-10-29T19:18:15Z",
        "payload": {
            "recommendation_id": CREATOR, "event_id": "census-unknown-100",
            "from_state": "instruction_created", "to_state": "unknown",
            "metadata": {"ibkr_instruction_id": "100",
                         "creation_time": SAVED["creation_time"]},
            "at": "2026-10-29T19:18:15Z"}}
    return [
        *accepted_read(CREATOR, [SAVED], as_of="2026-10-29T14:58:30Z"),
        create_event(CREATOR, "100", instruction=dict(SAVED),
                     at="2026-10-29T17:57:17Z"),
        *accepted_read(READER, [], as_of="2026-10-29T19:17:15Z"),
        lifecycle_unknown,
    ]


class ArchivedDeletionCardTests(unittest.TestCase):
    """A refused run's proven delete is the host's deletion on the read
    side: nothing journaled, admission unchanged."""

    def archives(self, *activity):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        staging = Path(temp.name) / "host_staging"
        (staging / "rejected").mkdir(parents=True)
        (staging / "rejected" / f"{DELETER}.semantic-{'c' * 64}.json"
         ).write_text(json.dumps({"cycle_id": DELETER,
                                  "order_instruction_activity": list(
                                      activity)}))
        return CandidateArchives(staging)

    def state(self, archives):
        cards = build_decision_cards(journal(), provenance=archives)
        card = next(card for card in cards
                    if card["card_id"] == f"card:cycle:{CREATOR}")
        [row] = card["instruction_states"]
        open_ids = [item["instruction_id"] for item in summarise(
            journal(), provenance=archives)["open_instructions"]]
        return card, row, open_ids

    def test_a_refused_runs_delete_with_read_back_ends_the_epoch(self):
        card, row, open_ids = self.state(
            self.archives(get(SAVED), delete(), get()))
        self.assertEqual(row["state"], "deleted")
        self.assertFalse(card["is_open"])
        self.assertNotIn("100", open_ids)
        [action] = row["destructive_actions"]
        self.assertEqual((action["cycle_id"], action["candidate"]),
                         (DELETER, "refused"))

    def test_without_a_read_back_without_it_the_epoch_stays_open(self):
        for activity in ((get(SAVED), delete(), get(SAVED)),
                         (get(SAVED), delete()),
                         (get(), delete(), get())):
            with self.subTest(activity=activity):
                card, row, open_ids = self.state(self.archives(*activity))
                self.assertEqual(row["state"], "absent_from_listing")
                self.assertTrue(card["is_open"])
                self.assertIn("100", open_ids)


# 2026-10-30: cycle-20261029T235602Z-qzjqqy1 tried to "fix" rollcensus2's
# refusal by resubmitting a row to deleted for 100, without a delete of its
# own, citing the connector's names; refused again with the same code.
RESUBMITTER = "cycle-20261029T235602Z-qzjqqy1"
WHRVOW1 = {
    "cycle_id": RESUBMITTER, "as_of": "2026-10-30T00:07:55.313Z",
    "order_instructions": [], "order_instruction_activity": [],
    "instruction_lifecycle_updates": [{
        "event_id": "evt-100-deleted-verified",
        "recommendation_id": CREATOR,
        "from_state": "instruction_created", "to_state": "deleted",
        "evidence_ids": ["finding:instruction-delete-verified"],
        "evidence": [
            {"tool": "delete_order_instruction", "result": {}},
            {"tool": "get_order_instructions",
             "result": {"instructions": []}}],
        "metadata": {"ibkr_instruction_id": "100"}}],
}
DIGEST = "d" * 64


def refused_row(name=RESUBMITTER, *, code=CODE):
    """The FEEDBACK refused row the staged intake writes for it."""
    reason = (f"ValueError: invalid_host_input:{name}.semantic.json:"
              f"{code}")
    return {"input": f"{name}.semantic.json", "reason": reason,
            "candidate_id": f"{name}.semantic.json@sha256:{DIGEST}",
            "archive": f"{name}.semantic-{DIGEST}.json",
            "what_to_fix": parse_reason(reason)}


class RecordedDeletionFeedbackTests(unittest.TestCase):
    """A deletion the Mac recorded from a refused run's delete and
    read-back is never asked for again."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.profile = Path(temp.name) / "profile"
        self.input_dir = self.profile / "host_input"
        self.staging = self.profile / "host_staging"
        for folder in (self.input_dir, self.staging / "rejected"):
            folder.mkdir(parents=True)
        self.archive(DELETER, {"order_instruction_activity": [
            get(SAVED), delete(), get()]})
        self.archive(RESUBMITTER, WHRVOW1)
        self.archives = CandidateArchives(self.staging)
        self.cards = build_decision_cards(journal(),
                                          provenance=self.archives)

    def archive(self, cycle_id, value):
        (self.staging / "rejected" / f"{cycle_id}.semantic-{DIGEST}.json"
         ).write_text(json.dumps({"cycle_id": cycle_id, **value}))

    def recorded(self):
        return recorded_host_deletions(self.cards)

    def test_the_instruction_state_says_it_is_already_recorded(self):
        [row] = [row for card in self.cards
                 for row in card["instruction_states"]
                 if row["instruction_id"] == "100"]
        self.assertEqual((row["state"], row["deleted_by_cycle_id"]),
                         ("deleted", DELETER))
        self.assertEqual(row["recorded"], (
            f"Already recorded as withdrawn by the host from {DELETER}'s "
            "delete and read-back; do not resubmit a lifecycle row for "
            "it."))
        [recorded] = self.recorded()
        self.assertEqual((recorded["instruction_id"],
                          recorded["deleted_by_cycle_id"],
                          recorded["next_epoch_at"]), ("100", DELETER, None))

    def test_the_resubmitted_rows_refusal_says_so(self):
        [row] = mark_recorded_deletions([refused_row()], self.recorded(),
                                        input_dir=self.input_dir)
        [entry] = row["what_to_fix"]
        self.assertTrue(entry["fix"].startswith(
            f"Already recorded as withdrawn by the host from {DELETER}'s "
            "delete and read-back; do not resubmit a lifecycle row for "
            "it."))
        self.assertEqual(entry["recorded_deletion"], {
            "instruction_id": "100",
            "creation_time": "2026-10-29T14:57:41.544000Z",
            "deleted_by_cycle_id": DELETER})
        self.assertEqual(entry["means"], REFUSAL_GUIDANCE[
            "instruction_deletion_requires_explicit_evidence"]["means"])
        # Idempotent, and nothing recorded restores the general guidance.
        self.assertEqual(mark_recorded_deletions(
            [row], self.recorded(), input_dir=self.input_dir), [row])
        self.assertEqual(mark_recorded_deletions(
            [row], [], input_dir=self.input_dir), [refused_row()])

    def test_a_new_deletion_keeps_the_general_guidance(self):
        general = REFUSAL_GUIDANCE[
            "instruction_deletion_requires_explicit_evidence"]["fix"]
        other = json.loads(json.dumps(WHRVOW1))
        other["instruction_lifecycle_updates"][0]["metadata"][
            "ibkr_instruction_id"] = "105"
        self.archive(RESUBMITTER, other)
        reused = [{**self.recorded()[0],
                   "next_epoch_at": self.recorded()[0]["creation_time"]
                   .replace(hour=20)}]
        for recorded in (self.recorded(), reused):
            with self.subTest(recorded=recorded):
                if recorded is reused:
                    # Id 100 itself, but reused before this run started.
                    self.archive(RESUBMITTER, WHRVOW1)
                [row] = mark_recorded_deletions(
                    [refused_row()], recorded, input_dir=self.input_dir)
                [entry] = row["what_to_fix"]
                self.assertEqual(entry["fix"], general)
                self.assertNotIn("recorded_deletion", entry)

    def test_the_host_feedback_marks_the_merged_refusal_once(self):
        (self.staging / "FEEDBACK.json").write_text(json.dumps({
            "refused": [refused_row()],
            "retry_contract": {"refused_input": f"{RESUBMITTER}.semantic.json"},
        }))
        for refresh_only in (False, True):
            with self.subTest(refresh_only=refresh_only):
                value = load_read_model(write_feedback(
                    self.input_dir, accepted=[], refusals=[], skipped=[],
                    refresh_only=refresh_only,
                    recorded_deletions=self.recorded()))
                [row] = value["refused"]
                [entry] = row["what_to_fix"]
                self.assertEqual(entry["recorded_deletion"][
                    "deleted_by_cycle_id"], DELETER)

    def test_no_follow_up_and_no_open_recommendation_for_it(self):
        records = journal()
        receipt = next(record for record in records
                       if record["record_type"] == "cycle_receipt"
                       and record["payload"]["cycle_id"] == CREATOR)
        receipt["payload"]["decision_status"] = "recommended"
        # Without the archives the recommendation still looks open.
        [row] = open_recommendations(records)["open"]
        self.assertEqual((row["cycle_id"], row["instruction_state"]),
                         (CREATOR, "absent_from_listing"))
        self.assertEqual(open_recommendations(
            records, provenance=self.archives)["open"], [])
        self.assertNotIn("100", [
            row["instruction_id"] for row in summarise(
                records, provenance=self.archives)["open_instructions"]])


if __name__ == "__main__":
    unittest.main()
