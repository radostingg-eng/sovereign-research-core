"""Staged-instruction evidence fixes (desk validation round 2).

After INSTRUCTION_EVIDENCE_CUTOVER_AT a zero-cost ROLL (L7), a follow-up
row in the decision card's own state words (L12) and a Part B B8 expiry
recreate in a review that is not recommended (L13) no longer refuse the
cycle that staged the instruction. Before the cutover each still refuses
exactly as before. L18: naming the priced symbol in decision.instruction
does not hide a delayed-quote block from the work order.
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
from .run_host_cycle import (
    partition_validation_errors,
    run_one,
    validate_input,
)
from .staged_intake import process_staging
from .test_decision_cards import accepted_read
from .test_instruction_expiry import expiry_input
from .semantic_candidate import build_semantic_candidate
from .test_instruction_run_leniency import (
    CYCLE_ID,
    SAVED,
    instruction_run,
)
from .work_order import staged_candidate_summary

CUTOVER_PATCH = (
    "runtime.instruction_evidence_cutover.INSTRUCTION_EVIDENCE_CUTOVER_AT"
)
# Before every fixture's as_of (2026-09-17), so the fixes apply.
PAST = "2026-09-01T00:00:00Z"
LIFECYCLE_CODE = "instruction_lifecycle_update_invalid"


def zero_roll():
    """instruction_run with rollCheck's zero net: legs at the same price, an
    IBKR combo request and listing at 0, decision limit 0."""
    value = instruction_run(limit_price=0)
    value["decision"]["instruction"]["legs"][1]["limit_price"] = 8.55
    saved = {**SAVED, "limit_price": 0}
    value["order_instructions"] = [deepcopy(saved)]
    value["snapshot"]["order_instructions"] = [deepcopy(saved)]
    for row in value["evidence_calls"]:
        if row["producer"] == "saved_instructions":
            row["call"]["result"] = {"order_instructions": [deepcopy(saved)]}
    for row in value["order_instruction_activity"]:
        if row["operation"] == "create":
            row["request"]["limit_price"] = 0
        else:
            row["result"] = {"instructions": [deepcopy(saved)]}
    return value


def with_follow_up(value, *, without=(), **changes):
    """One INSTRUCTION FOLLOW-UP row: the operator says he deleted 900, an
    instruction this run's saved-instructions read no longer lists."""
    row = {
        "recommendation_id": "cycle-earlier-roll",
        "event_id": "lc-900-deleted",
        "from_state": "staged",
        "to_state": "deleted",
        "evidence_ids": ["900"],
        "evidence": [{"tool": "operator confirmation",
                      "result": "I deleted it"}],
        "metadata": {"ibkr_instruction_id": "900"},
    }
    row.update(changes)
    for key in without:
        del row[key]
    value["instruction_lifecycle_updates"] = [row]
    return value


class StagingTests(unittest.TestCase):
    """process_staging (probe, best-effort build, admission) and run_one."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="instruction-evidence-")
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
        self.journal = AuditJournal(self.root / "audit" / "host-cycle.jsonl")

    def stage(self, value):
        name = f"{value['cycle_id']}.semantic.json"
        (self.staging / name).write_text(
            json.dumps(value, indent=2) + "\n", encoding="utf-8",
        )
        return process_staging(
            self.staging, self.inputs, records=self.journal.read(),
        )

    def accepted(self, value):
        promoted, refused = self.stage(value)
        self.assertEqual(refused, [], refused and refused[0]["reason"])
        canonical = json.loads(
            (self.inputs / promoted[0]).read_text(encoding="utf-8"),
        )
        return promoted[0], canonical, canonical.get("staging_admission") or {}

    def refused(self, value, *fragments):
        promoted, refused = self.stage(value)
        self.assertEqual(promoted, [])
        self.assertEqual(len(refused), 1)
        for fragment in fragments:
            self.assertIn(fragment, refused[0]["reason"])
        return refused[0]["reason"]

    def execute(self, name):
        with patch("runtime.integrity.AUDIT_DIR", self.root / "audit"):
            return run_one(
                self.inputs / name, self.journal,
                executor_origin="local_primary",
            )

    # -- L7: a zero-cost roll ---------------------------------------------------

    def test_a_zero_cost_roll_is_admitted_after_the_cutover(self):
        with patch(CUTOVER_PATCH, PAST):
            name, canonical, admission = self.accepted(zero_roll())
            receipt = self.execute(name)
        self.assertEqual(canonical["decision"]["instruction"]["limit_price"], 0)
        self.assertNotIn(
            "recommended_instruction_limit_price_invalid",
            admission.get("quality_warnings") or (),
        )
        self.assertEqual(receipt["status"], "completed")
        creates = [
            record["payload"] for record in self.journal.read()
            if record["record_type"] == "order_instruction_event"
            and record["payload"]["operation"] == "create"
        ]
        self.assertEqual(
            [(row["instruction_id"], row["verified_present"])
             for row in creates], [("501", True)])

    def test_a_zero_cost_roll_still_refuses_before_the_cutover(self):
        self.refused(zero_roll(), "recommended_instruction_limit_price_invalid")

    def test_a_zero_limit_that_is_not_a_roll_still_refuses(self):
        value = zero_roll()
        value["decision"]["instruction"]["action"] = "SELL_TO_OPEN"
        with patch(CUTOVER_PATCH, PAST):
            self.refused(value, "recommended_instruction_limit_price_invalid")

    def test_a_zero_roll_needs_the_combo_evidence_of_a_roll(self):
        def single_leg_sell(value):
            # Review repro: one SELL leg labelled ROLL at limit 0.
            instruction = value["decision"]["instruction"]
            instruction["legs"] = instruction["legs"][1:]
            for row in value["order_instruction_activity"]:
                if row["operation"] == "create":
                    row["request"].update(
                        {"contract_id_ex": "222@EUREX", "side": "SELL"})

        def debit_request(value):
            # Review repro: the IBKR combo request is a +1.00 debit while
            # the decision says 0.
            for row in value["order_instruction_activity"]:
                if row["operation"] == "create":
                    row["request"]["limit_price"] = 1.0

        def debit_legs(value):
            value["decision"]["instruction"]["legs"][1]["limit_price"] = 7.55

        def no_verified_create(value):
            value["order_instruction_activity"].reverse()

        for change in (single_leg_sell, debit_request, debit_legs,
                       no_verified_create):
            with self.subTest(change.__name__):
                value = zero_roll()
                change(value)
                with patch(CUTOVER_PATCH, PAST):
                    self.refused(
                        value, "recommended_instruction_limit_price_invalid")

    # -- L12: follow-up rows in the card's words -------------------------------

    def follow_up_after_the_cutover(self, value):
        with patch(CUTOVER_PATCH, PAST):
            name, canonical, admission = self.accepted(value)
            self.execute(name)
        self.assertTrue(any(
            warning.startswith(f"{LIFECYCLE_CODE}:0:")
            for warning in admission["quality_warnings"]),
            admission["quality_warnings"])
        persisted = [
            (record["payload"]["from_state"], record["payload"]["to_state"])
            for record in self.journal.read()
            if record["record_type"] == "lifecycle_event"
            and record["payload"]["recommendation_id"] == "cycle-earlier-roll"
        ]
        return canonical.get("instruction_lifecycle_updates"), persisted

    def test_a_staged_from_state_is_mapped_and_persisted(self):
        rows, persisted = self.follow_up_after_the_cutover(
            with_follow_up(instruction_run()))
        self.assertEqual(rows[0]["from_state"], "instruction_created")
        self.assertEqual(persisted, [("instruction_created", "deleted")])

    def test_a_missing_from_state_becomes_unknown(self):
        rows, persisted = self.follow_up_after_the_cutover(
            with_follow_up(instruction_run(), without=("from_state",)))
        self.assertEqual(rows[0]["from_state"], "unknown")
        self.assertEqual(persisted, [("unknown", "deleted")])

    def test_a_mapped_row_that_is_still_illegal_is_dropped(self):
        # transmitted maps to submitted, and submitted -> deleted is illegal.
        rows, persisted = self.follow_up_after_the_cutover(
            with_follow_up(instruction_run(), from_state="transmitted"))
        self.assertEqual(rows, [])
        self.assertEqual(persisted, [])

    def test_an_otherwise_invalid_row_is_dropped_not_refused(self):
        value = with_follow_up(instruction_run(), from_state="bogus")
        with patch(CUTOVER_PATCH, PAST):
            _name, canonical, admission = self.accepted(value)
        self.assertEqual(canonical.get("instruction_lifecycle_updates"), [])
        self.assertIn(
            (f"{LIFECYCLE_CODE}:0:invalid_state:bogus",
             "dropped:instruction_lifecycle_updates[0]"),
            [(row["error"], row["action"]) for row in admission["quarantine"]],
        )

    def test_a_to_state_card_word_is_mapped_not_dropped(self):
        # Review: staged -> filled with trade evidence and staged ->
        # transmitted with order evidence are a real execution and a real
        # submission.
        for word, mapped, evidence in (
            ("filled", "executed", [{"tool": "get account trades",
                                     "result": {"trades": [{"side": "BUY"}]}}]),
            ("transmitted", "submitted", [{"tool": "get account orders",
                                           "result": {"orders": [{"side": "BUY"}]}}]),
        ):
            with self.subTest(word):
                self.setUp()
                rows, persisted = self.follow_up_after_the_cutover(
                    with_follow_up(instruction_run(), to_state=word,
                                   evidence=evidence))
                self.assertEqual(
                    (rows[0]["from_state"], rows[0]["to_state"]),
                    ("instruction_created", mapped))
                self.assertEqual(persisted, [("instruction_created", mapped)])

    def test_a_mapped_transition_still_needs_its_evidence(self):
        value = with_follow_up(instruction_run(), to_state="filled")
        with patch(CUTOVER_PATCH, PAST):
            self.refused(value, "instruction_execution_requires_account_trades:0")

    def test_each_lifecycle_error_has_one_action_the_replay_rebuilds(self):
        # run_host_cycle's recovery replays every recorded quarantine error
        # once (quarantine_quality_errors), so the admitted rows must be
        # what one pass over the original rows produces.
        value = instruction_run()
        value["instruction_lifecycle_updates"] = [
            {**with_follow_up(instruction_run(), to_state="staged",
                              without=("evidence",))[
                "instruction_lifecycle_updates"][0],
             "event_id": "lc-no-change"},
            {**with_follow_up(instruction_run(), to_state="transmitted",
                              evidence=[{"tool": "get account orders",
                                         "result": {"orders": []}}])[
                "instruction_lifecycle_updates"][0],
             "event_id": "lc-submitted"},
            {**with_follow_up(instruction_run(), from_state="bogus")[
                "instruction_lifecycle_updates"][0],
             "event_id": "lc-bogus"},
        ]
        canonical = build_semantic_candidate(
            value, filename=f"{CYCLE_ID}.semantic.json").canonical
        with patch(CUTOVER_PATCH, PAST):
            admitted = admit_with_quarantine(
                canonical, canonical,
                validate=lambda data: validate_input(
                    data, f"{CYCLE_ID}.json", records=[]))
            errors = [row["error"] for row in admitted.quarantine_actions
                      if "lifecycle" in row["error"]]
            replayed, _actions = quarantine_quality_errors(
                normalize_opportunity_research_state_shape(canonical), errors)
        self.assertFalse(admitted.refused, admitted.integrity_errors)
        self.assertEqual(len(errors), len(set(errors)), errors)
        self.assertEqual(
            [(row["event_id"], row["from_state"], row["to_state"])
             for row in admitted.data["instruction_lifecycle_updates"]],
            [("lc-submitted", "instruction_created", "submitted")])
        self.assertEqual(
            replayed["instruction_lifecycle_updates"],
            admitted.data["instruction_lifecycle_updates"])

    def test_card_words_still_refuse_before_the_cutover(self):
        self.refused(
            with_follow_up(instruction_run()),
            f"{LIFECYCLE_CODE}:0:invalid_state:staged",
        )

    def test_a_no_change_row_is_dropped_whatever_its_evidence(self):
        # A still-saved instruction followed up as staged to staged, with
        # no evidence: it records nothing.
        value = with_follow_up(
            instruction_run(), to_state="staged", without=("evidence",))
        self.refused(value, "instruction_lifecycle_evidence_required:0")
        rows, persisted = self.follow_up_after_the_cutover(value)
        self.assertEqual(rows, [])
        self.assertEqual(persisted, [])

    def test_producer_keyed_evidence_is_listed(self):
        # qxvypremium2 (2026-10-27): the operator had transmitted the combo;
        # the row cited the account reads keyed by their producers.
        orders = {"orders": [{"order_id": 1, "side": "BUY",
                              "order_status": "NEW"}]}
        value = with_follow_up(
            instruction_run(), to_state="submitted", evidence={
                "account_orders": orders,
                "account_trades": {"trades": []},
            })
        self.refused(value, "instruction_lifecycle_evidence_required:0")
        rows, persisted = self.follow_up_after_the_cutover(value)
        self.assertEqual(rows[0]["evidence"], [
            {"tool": "get account orders", "result": orders},
            {"tool": "get account trades", "result": {"trades": []}},
        ])
        self.assertEqual(persisted, [("instruction_created", "submitted")])

    def test_evidence_of_another_shape_still_refuses(self):
        value = with_follow_up(
            instruction_run(), to_state="submitted",
            evidence={"my_notes": "looked transmitted"})
        with patch(CUTOVER_PATCH, PAST):
            self.refused(value, "instruction_lifecycle_evidence_required:0")

    def test_evidence_checks_on_to_state_still_refuse(self):
        value = with_follow_up(instruction_run(), evidence=[
            {"tool": "get account orders", "result": {"orders": []}}])
        with patch(CUTOVER_PATCH, PAST):
            self.refused(value, "instruction_deletion_requires_explicit_evidence")


class ExpiryRecreateTests(unittest.TestCase):
    """L13: Part B B8 recreate (delete, create, get) in a wait review."""

    ORIGINAL = {"contract_id_ex": "858329375@SMART", "side": "SELL",
                "quantity": 6, "order_type": "LIMIT"}
    REQUEST = {**ORIGINAL, "limit_price": 5.65, "time_in_force": "DAY"}

    def recreate(self, *, final_get_committed=False, request=None,
                 delete=None, expiration="2026-09-18T16:00:00Z"):
        data = expiry_input(decision="recreate")
        original = {**self.ORIGINAL, "id": "101", "symbol": "QYKX",
                    "limit_price": 5.65, "tif": "DAY",
                    "expiration": expiration}
        replacement = {**original, "id": "202",
                       "expiration": "2026-10-01T16:00:00Z"}
        listing = [deepcopy(replacement)] if final_get_committed else [
            deepcopy(original)]
        data["order_instructions"] = deepcopy(listing)
        data["snapshot"]["order_instructions"] = deepcopy(listing)
        for wrapper in data["evidence_calls"]:
            if wrapper["producer"] == "saved_instructions":
                wrapper["call"]["result"] = {
                    "order_instructions": deepcopy(listing)}
        data["order_instruction_activity"] = [{
            "operation": "delete", "tool": "IBKR delete order instruction",
            "request": {"id": "101"}, "result": {}, "instruction_id": "101",
            **(delete or {}),
        }, {
            "operation": "create", "tool": "IBKR create order instruction",
            "request": deepcopy(self.REQUEST if request is None else request),
            "result": {"instruction_id": "202"}, "instruction_id": "202",
        }, {
            "operation": "get", "tool": "IBKR get order instructions",
            "result": {"order_instructions": [replacement]},
        }]
        row = data["instruction_expiry_decisions"][0]
        row.update({"activity_indexes": [0, 1, 2],
                    "replacement_instruction_id": "202",
                    "observed_expiration": expiration})
        return data, original

    def errors(self, data, records=(), *, after=False):
        if after:
            with patch(CUTOVER_PATCH, PAST):
                return validate_input(
                    data, "cycle-instruction-expiry.json", records=records)
        return validate_input(
            data, "cycle-instruction-expiry.json", records=records)

    def prior_read(self, original, *, as_of="2026-09-17T15:00:00Z",
                   rows=None):
        return accepted_read(
            "cycle-prior", [original] if rows is None else rows, as_of=as_of)

    def test_a_valid_recreate_is_admitted_in_a_wait_review(self):
        data, _original = self.recreate()
        self.assertEqual(data["decision"]["status"], "wait")
        self.assertEqual(self.errors(data),
                         ["instruction_created_without_recommendation:wait"])
        self.assertEqual(self.errors(data, after=True), [])

    def test_a_create_outside_a_valid_recreate_still_refuses(self):
        data, _original = self.recreate()
        data["instruction_expiry_decisions"][0]["decision"] = "let_expire"
        self.assertIn(
            "instruction_created_without_recommendation:wait",
            self.errors(data, after=True))
        data, _original = self.recreate()
        data["instruction_expiry_decisions"][0][
            "replacement_instruction_id"] = "999"
        self.assertIn(
            "instruction_created_without_recommendation:wait",
            self.errors(data, after=True))

    def test_a_recreate_with_other_terms_is_a_new_instruction(self):
        # Review repro: "recreating" QYKX SELL 6 as QQKV BUY 100.
        for request in (
            {"contract_id_ex": "76792991@SMART", "symbol": "QQKV",
             "side": "BUY", "quantity": 100, "order_type": "LIMIT"},
            {**self.REQUEST, "side": "BUY"},
            {**self.REQUEST, "quantity": 7},
            {**self.REQUEST, "order_type": "MARKET"},
            {"symbol": "QYKX"},
        ):
            with self.subTest(request=request):
                data, _original = self.recreate(request=request)
                self.assertIn(
                    "instruction_created_without_recommendation:wait",
                    self.errors(data, after=True))

    def test_the_final_get_binds_to_the_latest_prior_accepted_read(self):
        data, original = self.recreate(final_get_committed=True)
        prior = self.prior_read(original)
        before = self.errors(data, prior)
        self.assertIn(
            "instruction_expiry_decision_invalid:0:current_instruction", before)
        self.assertIn("instruction_created_without_recommendation:wait", before)
        self.assertEqual(self.errors(data, prior, after=True), [])
        # Without an accepted read of that exact instruction it stays refused.
        self.assertIn(
            "instruction_expiry_decision_invalid:0:current_instruction",
            self.errors(data, after=True))

    def test_the_prior_read_binding_is_strict(self):
        current = "instruction_expiry_decision_invalid:0:current_instruction"
        data, original = self.recreate(final_get_committed=True)
        expired, expired_original = self.recreate(
            final_get_committed=True, expiration="2026-08-20T16:00:00Z")
        cases = {
            # Review repro: a month-old read of an instruction that expired
            # four weeks before this cycle.
            "stale_read_of_an_expired_instruction": (expired, self.prior_read(
                expired_original, as_of="2026-08-15T15:00:00Z")),
            "read_older_than_the_expiry_window": (data, self.prior_read(
                original, as_of="2026-09-15T12:00:00Z")),
            "a_newer_read_no_longer_lists_it": (data, [
                *self.prior_read(original, as_of="2026-09-17T10:00:00Z"),
                *accepted_read("cycle-newer", [], as_of="2026-09-17T15:00:00Z"),
            ]),
            # Review repro: the delete removed id 999 and returned an error.
            "delete_of_another_id_with_an_error": (self.recreate(
                final_get_committed=True,
                delete={"request": {"id": "999"}, "instruction_id": "999",
                        "result": {"error": "not found"}})[0],
                self.prior_read(original)),
            "delete_with_an_error_result": (self.recreate(
                final_get_committed=True,
                delete={"result": {"error": "rejected"}})[0],
                self.prior_read(original)),
        }
        for name, (case, records) in cases.items():
            with self.subTest(name):
                errors = self.errors(case, records, after=True)
                self.assertIn(current, errors)
                self.assertIn(
                    "instruction_created_without_recommendation:wait", errors)

    def test_a_no_change_row_does_not_trip_the_partial_cycle_guard(self):
        data, _original = self.recreate()
        data["instruction_expiry_decisions"] = []
        data["order_instruction_activity"] = []
        data["instruction_lifecycle_updates"] = [{
            "recommendation_id": "cycle-earlier", "event_id": "lc-101",
            "from_state": "instruction_created",
            "to_state": "instruction_created", "evidence_ids": ["101"],
            "evidence": [], "metadata": {"ibkr_instruction_id": "101"},
        }]
        partial = ["evidence_call_invalid:0:provenance:capture_missing"]
        guard = "partial_cycle_instruction_lifecycle_forbidden:0"
        self.assertIn(guard, partition_validation_errors(data, partial)[0])
        with patch(CUTOVER_PATCH, PAST):
            self.assertNotIn(
                guard, partition_validation_errors(data, partial)[0])
            data["instruction_lifecycle_updates"][0]["to_state"] = "submitted"
            self.assertIn(
                guard, partition_validation_errors(data, partial)[0])


class DelayedQuoteBlockTests(unittest.TestCase):
    """L18: PREMIUM ENGINE names the priced underlying in
    decision.instruction; that alone is not a staging."""

    def test_a_named_symbol_without_a_create_is_still_a_block(self):
        value = {
            "cycle_id": "cycle-20261027T175808Z-qzxxpremium1",
            "decision": {
                "status": "wait",
                "rationale": "Only DELAYED option quotes were available.",
                "instruction": {"symbol": "QZXX"},
            },
            "order_instruction_activity": [],
        }
        summary = staged_candidate_summary(value, "accepted")
        self.assertTrue(summary["delayed_option_quotes"])
        self.assertIn("QZXX", summary["subjects"])
        value["decision"]["ibkr_instruction_id"] = "105"
        self.assertFalse(
            staged_candidate_summary(value, "accepted")["delayed_option_quotes"])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
