from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timezone
from itertools import permutations
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pytest
# Operator tooling (ops/) is not part of the shared core; these tests run where it is installed.
cli = pytest.importorskip("ops.cutover_activation")
from runtime import admission_policy
from runtime import cutover_activation as ca
from runtime import instruction_fill_allocation_cutover as allocation
from runtime.admission_policy import admit_with_quarantine
from runtime.audit_store import AuditJournal
from runtime.run_host_cycle import persist_instruction_lifecycle_updates, validate_input
from runtime.semantic_candidate import build_semantic_candidate
from runtime.test_decision_cards import accepted_read
from runtime.test_semantic_candidate import semantic_candidate

PAST = "2026-09-01T00:00:00Z"
PATCH = "runtime.instruction_fill_allocation_cutover.INSTRUCTION_FILL_ALLOCATION_EFFECTIVE_AT"
AS_OF = "2026-09-17T16:00:00Z"
FILL = {"trade_id": "synthetic-fill-a", "symbol": "SYNTH", "conid": 111,
        "side": "BUY", "quantity": 1, "trade_time": "2026-09-17T15:00:00Z"}


def saved_instruction(instruction_id="501", *, contract=111,
                      created="2026-09-17T14:00:00Z"):
    return {"id": instruction_id, "contract_id_ex": str(contract), "side": "BUY",
            "quantity": 1, "order_type": "LIMIT", "limit_price": 1,
            "tif": "DAY", "creation_time": created,
            "expiration": "2026-09-18T20:00:00Z", "symbol": "SYNTH"}


def lifecycle_row(instruction_id="501", *, trades=None, event_id=None):
    rows = deepcopy(trades if trades is not None else [FILL])
    return {
        "event_id": event_id or f"synthetic-executed-{instruction_id}",
        "recommendation_id": "synthetic-recommendation", "from_state": "unknown",
        "to_state": "executed", "evidence_ids": [],
        "evidence": [{"tool": "get account trades",
                      "result": [{k: v for k, v in row.items() if k != "trade_id"}
                                 for row in rows]}],
        "metadata": {"ibkr_instruction_id": instruction_id},
    }


def allocation_candidate(*rows, saved=None, trades=None):
    value = semantic_candidate()
    value["cycle_id"] = "cycle-synthetic-fill-allocation"
    value["instruction_lifecycle_updates"] = deepcopy(list(rows))
    saved = deepcopy(saved if saved is not None else [saved_instruction()])
    trades = deepcopy(trades if trades is not None else [FILL])
    value["order_instructions"] = saved
    value["snapshot"]["order_instructions"] = saved
    value["snapshot"]["trades"] = trades
    for evidence in value["evidence_calls"]:
        if evidence["producer"] == "account_trades":
            evidence["call"]["result"] = {"trades": trades}
        elif evidence["producer"] == "saved_instructions":
            evidence["call"]["result"] = {"order_instructions": saved}
    return value


def canonical(value):
    return build_semantic_candidate(
        value, filename=f"{value['cycle_id']}.semantic.json").canonical


def executed_history(*, trades=None, include_ids=True):
    trades = trades if trades is not None else [FILL]
    prior = accepted_read(
        "cycle-synthetic-prior", [], as_of=AS_OF,
        snapshot={"as_of": AS_OF, "order_instructions": [],
                  "open_orders": [], "trades": deepcopy(trades)})
    prior[-1]["record_id"] = "cycle-receipt:cycle-synthetic-prior"
    row = lifecycle_row(trades=trades, event_id="old-claim")
    if include_ids:
        row["evidence"][0]["result"] = deepcopy(trades)
    return [*prior, {
        "record_id": "lifecycle:old-claim", "record_type": "lifecycle_event",
        "caused_by": ["cycle-receipt:cycle-synthetic-prior"], "payload": row,
    }]


def admit(value, records=()):
    data = canonical(value)
    return admit_with_quarantine(
        data, data, validate=lambda candidate: validate_input(
            candidate, f"{candidate['cycle_id']}.json", records=list(records)))


class FillAllocationTests(unittest.TestCase):
    def setUp(self):
        patcher = patch(PATCH, PAST)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_identical_twins_warn_before_activation_and_both_drop_after(self):
        rows = [lifecycle_row("501"), lifecycle_row("502")]
        for order in permutations(rows):
            value = allocation_candidate(*order, saved=[
                saved_instruction("501"), saved_instruction("502")])
            with ca.state_override(ca.EMPTY_STATE):
                before = admit(value)
            after = admit(value)
            self.assertFalse(before.refused, before.integrity_errors)
            self.assertFalse(after.refused, after.integrity_errors)
            self.assertEqual(len(before.data["instruction_lifecycle_updates"]), 2)
            self.assertEqual(after.data["instruction_lifecycle_updates"], [])
            self.assertEqual(before.quality_warnings, after.quality_warnings)
            self.assertEqual([action["action"] for action in before.quarantine_actions],
                             ["warned_only", "warned_only"])
            self.assertTrue(all("ambiguous_epoch" in code
                                for code in after.quality_warnings))

    def test_a_single_claim_cannot_arbitrarily_choose_an_identical_twin(self):
        value = allocation_candidate(lifecycle_row(), saved=[
            saved_instruction("501"), saved_instruction("502")])
        self.assertEqual(admit(value).data["instruction_lifecycle_updates"], [])

    def test_a_unique_fill_is_kept_and_only_matching_rows_are_allocated(self):
        other = {**FILL, "trade_id": "synthetic-other", "conid": 333}
        value = canonical(allocation_candidate(
            lifecycle_row(trades=[FILL, other]), trades=[FILL, other]))
        errors, claims = allocation.fill_allocation_decisions(
            value, instructions=value["order_instructions"])
        self.assertEqual(errors, [])
        self.assertEqual(claims[0][1], frozenset({("trade", FILL["trade_id"])}))
        self.assertEqual(len(admit(allocation_candidate(lifecycle_row())).data[
            "instruction_lifecycle_updates"]), 1)

    def test_reused_id_resolves_only_the_epoch_created_before_the_fill(self):
        value = allocation_candidate(lifecycle_row(), saved=[
            saved_instruction(),
            saved_instruction(created="2026-09-17T15:30:00Z")])
        self.assertEqual(len(admit(value).data["instruction_lifecycle_updates"]), 1)
        value["order_instructions"][1]["creation_time"] = "2026-09-17T14:30:00Z"
        self.assertEqual(admit(value).data["instruction_lifecycle_updates"], [])

    def test_persisted_history_blocks_a_new_event_even_if_citation_omitted_ids(self):
        for include_ids in (True, False):
            history = executed_history(include_ids=include_ids)
            result = admit(allocation_candidate(lifecycle_row(event_id="new")), history)
            self.assertEqual(result.data["instruction_lifecycle_updates"], [])
            self.assertIn(f"{allocation.ALLOCATION_CODE}:0:already_allocated",
                          result.quality_warnings)

    def test_trade_identifier_numeric_and_text_spellings_share_one_allocation(self):
        numeric = {**FILL, "trade_id": 123}
        text = {**FILL, "trade_id": "123"}
        result = admit(allocation_candidate(lifecycle_row(trades=[text]), trades=[text]),
                       executed_history(trades=[numeric]))
        self.assertEqual(result.data["instruction_lifecycle_updates"], [])

    def test_execution_identifier_alias_in_history_reserves_the_trade(self):
        data = canonical(allocation_candidate(lifecycle_row()))
        data["evidence_calls"][3]["call"]["result"]["trades"][0]["execution_id"] = "exec-a"
        data["instruction_lifecycle_updates"][0]["evidence"][0]["result"][0][
            "execution_id"] = "exec-a"
        history = executed_history(trades=[{**FILL, "execution_id": "exec-a"}])
        history[-1]["payload"]["evidence"][0]["result"][0].pop("trade_id")
        self.assertIn(f"{allocation.ALLOCATION_CODE}:0:already_allocated",
                      allocation.fill_allocation_errors(
                          data, instructions=data["order_instructions"], records=history))

    def test_history_recovers_trade_alias_from_an_execution_only_citation(self):
        history = executed_history(trades=[{**FILL, "execution_id": "exec-a"}])
        history[-1]["payload"]["evidence"][0]["result"][0].pop("trade_id")
        result = admit(allocation_candidate(lifecycle_row()), history)
        self.assertEqual(result.data["instruction_lifecycle_updates"], [])

    def test_combo_leg_overlap_with_another_claim_is_not_allocated_to_either(self):
        sell = {**FILL, "trade_id": "synthetic-fill-b", "conid": 222, "side": "SELL"}
        value = allocation_candidate(
            lifecycle_row("501", trades=[FILL, sell]), lifecycle_row("502"),
            saved=[saved_instruction("501", contract="0;;;111/1,222/-1"),
                   saved_instruction("502")], trades=[FILL, sell])
        result = admit(value)
        self.assertEqual(result.data["instruction_lifecycle_updates"], [])
        self.assertTrue(all("ambiguous_claim" in code for code in result.quality_warnings))

    def test_previously_allocated_combo_leg_blocks_the_whole_combo(self):
        sell = {**FILL, "trade_id": "synthetic-fill-b", "conid": 222, "side": "SELL"}
        value = allocation_candidate(
            lifecycle_row(trades=[FILL, sell]),
            saved=[saved_instruction(contract="0;;;111/1,222/-1")], trades=[FILL, sell])
        self.assertEqual(admit(value, executed_history()).data[
            "instruction_lifecycle_updates"], [])

    def test_duplicate_events_for_one_epoch_keep_only_the_first_claim(self):
        result = admit(allocation_candidate(
            lifecycle_row(event_id="first"), lifecycle_row(event_id="second")))
        self.assertEqual([row["event_id"] for row in result.data[
            "instruction_lifecycle_updates"]], ["first"])

    def test_disjoint_fills_for_distinct_instructions_are_kept(self):
        other = {**FILL, "trade_id": "synthetic-fill-b", "conid": 222}
        value = allocation_candidate(
            lifecycle_row("501"), lifecycle_row("502", trades=[other]),
            saved=[saved_instruction(), saved_instruction("502", contract=222)],
            trades=[FILL, other])
        self.assertEqual(len(admit(value).data["instruction_lifecycle_updates"]), 2)

    def test_date_boundary_missing_activation_and_rollback_keep_warning_only(self):
        value = canonical(allocation_candidate(lifecycle_row()))
        eligibility = "2026-11-03T00:00:00Z"
        with patch(PATCH, eligibility):
            for at in ("2026-11-02T23:59:59Z", eligibility, None, "bad-time"):
                value["as_of"] = at
                value["snapshot"]["as_of"] = at
                self.assertFalse(allocation.fill_allocation_applies(value))
            value["as_of"] = value["snapshot"]["as_of"] = "2026-11-03T00:00:01Z"
            self.assertTrue(allocation.fill_allocation_applies(value))
            with ca.state_override(ca.EMPTY_STATE):
                self.assertFalse(allocation.fill_allocation_applies(value))


class FillAllocationPersistenceTests(unittest.TestCase):
    def setUp(self):
        scratch = Path.cwd() / ".fill-allocation-work"
        scratch.mkdir(exist_ok=True)
        directory = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.journal = AuditJournal(self.root / "audit" / "host-cycle.jsonl")
        self.receipt = {"cycle_id": "cycle-synthetic-fill-allocation"}
        self.journal.append(
            record_id="cycle-receipt:cycle-synthetic-fill-allocation",
            record_type="cycle_receipt", agent="test", payload=self.receipt)
        patcher = patch(PATCH, PAST)
        patcher.start()
        self.addCleanup(patcher.stop)

    def persist(self, value):
        persist_instruction_lifecycle_updates(canonical(value), self.journal, self.receipt)

    def events(self):
        return [row for row in self.journal.read() if row["record_type"] == "lifecycle_event"]

    def test_persistence_is_idempotent_and_records_ids_omitted_by_host(self):
        value = allocation_candidate(lifecycle_row())
        self.persist(value)
        self.persist(value)
        [event] = self.events()
        self.assertEqual(event["payload"]["metadata"]["allocated_fill_ids"],
                         [{"kind": "trade", "id": FILL["trade_id"]}])

    def test_persistence_reserves_both_combo_legs_against_a_later_single_leg_claim(self):
        sell = {**FILL, "trade_id": "synthetic-fill-b", "conid": 222, "side": "SELL"}
        self.persist(allocation_candidate(
            lifecycle_row(trades=[FILL, sell]),
            saved=[saved_instruction(contract="0;;;111/1,222/-1")], trades=[FILL, sell]))
        [event] = self.events()
        self.assertEqual(len(event["payload"]["metadata"]["allocated_fill_ids"]), 2)
        with self.assertWarns(RuntimeWarning):
            self.persist(allocation_candidate(lifecycle_row("502", event_id="leg"),
                                             saved=[saved_instruction("502")]))
        self.assertEqual(len(self.events()), 1)

    def test_direct_persistence_bypass_drops_twins_and_later_claims_with_warning(self):
        value = allocation_candidate(lifecycle_row("501"), lifecycle_row("502"),
                                     saved=[saved_instruction(), saved_instruction("502")])
        with self.assertWarns(RuntimeWarning):
            self.persist(value)
        self.assertEqual(self.events(), [])
        self.persist(allocation_candidate(lifecycle_row()))
        with self.assertWarns(RuntimeWarning):
            self.persist(allocation_candidate(lifecycle_row(event_id="later")))
        self.assertEqual(len(self.events()), 1)

    def test_before_activation_direct_persistence_retains_both_claims(self):
        value = allocation_candidate(lifecycle_row("501"), lifecycle_row("502"),
                                     saved=[saved_instruction(), saved_instruction("502")])
        with ca.state_override(ca.EMPTY_STATE):
            self.persist(value)
        self.assertEqual(len(self.events()), 2)

    def test_two_journal_writers_cannot_allocate_the_same_fill(self):
        def writer(event_id):
            journal = AuditJournal(self.journal.path)
            data = canonical(allocation_candidate(lifecycle_row(event_id=event_id)))
            persist_instruction_lifecycle_updates(data, journal, self.receipt)

        with self.assertWarns(RuntimeWarning), ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(writer, ("writer-a", "writer-b")))
        self.assertEqual(len(self.events()), 1)

    def test_registered_discrimination_changes_both_cases_and_rollback_restores(self):
        self.arm_unrelated_recovery()
        (self.root / "operator").mkdir()
        (self.root / ca.RECORD_PATH).write_text(json.dumps({
            "schema_version": 1, "record_version": 1, "revisions": {}}))
        now = datetime(2026, 11, 1, 12, tzinfo=timezone.utc)
        profiles = []
        original = cli._admit_row

        def observe(row, profile, records):
            profiles.append(profile)
            return original(row, profile, records)

        with patch.object(cli, "_admit_row", side_effect=observe):
            result = cli.discriminate(
                self.root, self.root, allocation.REVISION_ID, now=now)
        self.assertEqual((result["discrimination"], result["rollback_reverses"]),
                         (ca.PASSED, ca.PASSED))
        self.assertEqual(len(result["cases"]), 2)
        self.assertTrue(all(row["discriminates"] for row in result["cases"]))
        self.assertTrue(all(row["off"]["warnings"] == row["on"]["warnings"]
                            for row in result["cases"]))
        self.assertEqual(len(set(profiles)), 2)
        self.assertTrue(all(profiles[start:start + 3] == [profiles[start]] * 3
                            for start in (0, 3)))
        self.assertTrue(all(profile != self.root and not profile.exists()
                            for profile in profiles))
        with patch("runtime.run_host_cycle.fill_allocation_errors", return_value=[]):
            broken = cli.discriminate(
                self.root, self.root, allocation.REVISION_ID, now=now)
        self.assertEqual(broken["discrimination"], ca.FAILED)
        with patch.dict(admission_policy.QUARANTINE_HANDLERS, {
                allocation.ALLOCATION_CODE: lambda data, parts: None}):
            warn_only = cli.discriminate(
                self.root, self.root, allocation.REVISION_ID, now=now)
        self.assertEqual(warn_only["discrimination"], ca.FAILED)

    def arm_unrelated_recovery(self):
        inputs = self.root / cli.HOST_INPUT_DIR
        inputs.mkdir()
        source = inputs / "cycle-synthetic-required.json"
        source.write_bytes(b"{}")
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        (inputs / ".promotion_policy.json").write_text(json.dumps({
            "required_recovery_sources": [{"file": source.name, "sha256": digest}],
        }))
        patcher = patch("runtime.delivery_acceptance.acceptance_status", return_value={
            "contracts": {"staged_order_instruction": {"known_recovery_source": {
                "instruction_id": "synthetic-pending-recovery",
                "source_file": source.name, "source_sha256": digest,
            }}},
        })
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_natural_case_keeps_its_recovery_guard_even_with_isolation_metadata(self):
        self.arm_unrelated_recovery()
        value = allocation_candidate(lifecycle_row())
        row = {
            "candidate": value["cycle_id"], "recorded": "refused",
            "at": datetime(2026, 9, 17, 16, 30, tzinfo=timezone.utc),
            "input": f"{value['cycle_id']}.semantic.json",
            "semantic": value, "canonical": None, "isolated_profile": True,
        }
        with patch.object(cli, "dry_run_candidates", return_value=[row]):
            result = cli.discriminate(
                self.root, self.root, allocation.REVISION_ID,
                now=datetime(2026, 11, 1, 12, tzinfo=timezone.utc),
                cases=[value["cycle_id"]])
        self.assertEqual(result["discrimination"], ca.FAILED)
        [case] = result["cases"]
        for admission in (case["off"], case["on"], case["rolled_back"]):
            self.assertTrue(admission["refused"])
            self.assertIn("known_instruction_recovery_required:synthetic-pending-recovery",
                          admission["codes"])

    def test_isolated_profile_requires_explicit_fixture_records(self):
        from ops.instruction_fill_discrimination import discrimination_cases

        cases = discrimination_cases(self.root, [])
        for field, value in (("records", None), ("isolated_profile", "true")):
            invalid = deepcopy(cases)
            invalid[0][field] = value
            with patch("ops.instruction_fill_discrimination.discrimination_cases",
                       return_value=invalid), self.assertRaisesRegex(
                           cli.CliError, "isolated_profile|explicit records"):
                cli.discriminate(
                    self.root, self.root, allocation.REVISION_ID,
                    now=datetime(2026, 11, 1, 12, tzinfo=timezone.utc))

    def test_probe_failure_cleans_its_profile_and_restores_working_directory(self):
        profiles = []
        cwd = Path.cwd()

        def fail(row, profile, records):
            profiles.append(profile)
            raise RuntimeError("synthetic probe failed")

        with patch.object(cli, "_admit_row", side_effect=fail), self.assertRaisesRegex(
                RuntimeError, "synthetic probe failed"):
            cli.discriminate(
                self.root, self.root, allocation.REVISION_ID,
                now=datetime(2026, 11, 1, 12, tzinfo=timezone.utc))
        self.assertEqual(Path.cwd(), cwd)
        self.assertTrue(profiles)
        self.assertTrue(all(profile != self.root and not profile.exists()
                            for profile in profiles))
