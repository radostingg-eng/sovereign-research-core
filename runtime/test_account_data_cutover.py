"""Admission backstop for the no-account-data boundary (desk validation
round 6, L39).

After ACCOUNT_DATA_CUTOVER_AT a candidate whose structured fields carry an
account identifier, an account value or a position quantity outside the
host-task.md section 6 exceptions is refused and its staged bytes erased.
The staged instruction, its activity, the saved-instructions listing, the
follow-up rows and the value-free attestation stay allowed. Before the
cutover nothing changes. Synthetic data only.
"""
from copy import deepcopy
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from .account_data_cutover import (
    MAX_REPORTED, private_account_data_errors, private_account_data_paths,
)
from .admission_policy import admit_with_quarantine
from .host_feedback import explain
from .next_candidate_template import (
    build_next_candidate_template, build_next_work_template,
)
from .run_host_cycle import validate_input
from .schema_invariants import canonical_schema_status
from .semantic_candidate import SEMANTIC_EXAMPLE_PATH, build_semantic_candidate
from .staged_intake import process_staging
from .test_buy_to_open_cutover import canonical, with_book
from .test_instruction_run_leniency import instruction_run

CUTOVER_PATCH = "runtime.account_data_cutover.ACCOUNT_DATA_CUTOVER_AT"
PAST = "2026-09-01T00:00:00Z"
CODE = "private_account_data_published"
ROOT = Path(__file__).resolve().parent.parent
# Keys that say what a row is; filling them would hide an account read.
_IDENTITY_KEYS = frozenset({"producer", "action", "tool"})
_JSON_BLOCK = re.compile(r"```(?:json)?\n(.*?)```", re.S)


def clean():
    """A roll run with a value-free portfolio read: the instruction, its
    legs, the create, the get and the saved listing all carry prices."""
    return with_book(instruction_run(), ("short", 111))


def leaks():
    """name -> (mutation of clean(), code detail on the published bytes,
    code detail on the canonical input or None when the builder drops the
    field)."""
    def snapshot_value(value):
        value["snapshot"]["buying_power"] = 52000.5

    def account_id(value):
        value["research"][0]["tool_calls"][0]["arguments"] = {
            "acctId": "U7654321"}

    def own_positions(value):
        # The fixture's research call is an IBKR positions read.
        value["research"][0]["tool_calls"][0]["result"] = {
            "positions": [{"symbol": "QWK", "position": -3}]}

    def stage_snapshot(value):
        value["stage_outputs"]["portfolio"]["portfolio_positions_snapshot"] = {
            "positions": [{"symbol": "QWK", "quantity": 200,
                           "unrealized_pnl": 0}]}

    quantity = "position_quantity:/research/0/tool_calls/0/result/positions/0/"
    return {
        "snapshot buying power": (
            snapshot_value, "account_value:/snapshot/buying_power",
            "account_value:/snapshot/buying_power"),
        "account id in research": (
            account_id, "account_id:/research/0/tool_calls/0/arguments/acctId",
            "account_id:/research/0/tool_calls/0/call/arguments/acctId"),
        "own position quantity": (
            own_positions, f"{quantity}position", f"{quantity}position"),
        "portfolio stage snapshot": (
            stage_snapshot,
            "position_quantity:/stage_outputs/portfolio/"
            "portfolio_positions_snapshot/positions/0/quantity", None),
    }


def admit(value):
    data = canonical(value)
    return admit_with_quarantine(
        data, data, validate=lambda candidate: validate_input(
            candidate, f"{value['cycle_id']}.json", records=()))


class AdmissionTests(unittest.TestCase):
    def test_only_instruction_terms_are_exempt(self):
        value = clean()
        value["instruction_lifecycle_updates"] = [{
            "evidence": [{"tool": "get account orders",
                          "result": [{"symbol": "QWK", "quantity": 1}]}]}]
        self.assertEqual(private_account_data_paths(value), [])
        value["instruction_lifecycle_updates"][0]["evidence"][0][
            "result"][0]["price"] = 8.5
        self.assertEqual(private_account_data_paths(value), [
            ("account_value",
             "/instruction_lifecycle_updates/0/evidence/0/result/0/price")])
        with patch(CUTOVER_PATCH, PAST):
            result = admit(clean())
            self.assertFalse(result.refused, result.integrity_errors)
            self.assertEqual(private_account_data_errors(
                canonical(clean())), [])

    def test_raw_positions_in_lifecycle_evidence_refuse_after_eligibility(self):
        value = clean()
        value["instruction_lifecycle_updates"] = [{
            "evidence": [{"tool": "get_account_positions", "result": {
                "positions": [{"conid": 111, "position": -2}]}}]}]
        self.assertEqual(private_account_data_errors(value), [])
        with patch(CUTOVER_PATCH, PAST):
            errors = private_account_data_errors(value)
        self.assertIn(
            f"{CODE}:position_quantity:/instruction_lifecycle_updates/0/"
            "evidence/0/result/positions/0/position", errors)
        self.assertIn("lifecycle_position_projection:0:0:invalid_shape",
                      errors)
        value["instruction_lifecycle_updates"][0]["evidence"][0][
            "result"] = [{"conid": 111, "quantity": 2}]
        with patch(CUTOVER_PATCH, PAST):
            self.assertIn(
                f"{CODE}:position_quantity:/instruction_lifecycle_updates/0/"
                "evidence/0/result/0/quantity",
                private_account_data_errors(value))

    def test_instruction_rows_exempt_terms_not_nested_account_reads(self):
        value = clean()
        value["decision"]["instruction"]["positions"] = [
            {"conid": 111, "quantity": 2}]
        value["order_instruction_activity"][0]["evidence"] = {
            "action": "get_account_positions",
            "result": [{"conid": 111, "position": 2}],
        }
        with patch(CUTOVER_PATCH, PAST):
            errors = private_account_data_errors(value)
        self.assertIn(
            f"{CODE}:position_quantity:/decision/instruction/positions/0/"
            "quantity", errors)
        self.assertIn(
            f"{CODE}:position_quantity:/order_instruction_activity/0/"
            "evidence/result/0/position", errors)

    def test_projection_is_checked_against_private_book_without_publishing_it(self):
        value = clean()
        observed = value["as_of"]
        row = {"contract_id": "111", "presence": "present",
               "observed_at": observed, "raw_sha256": "a" * 64}
        value["instruction_lifecycle_updates"] = [{
            "evidence": [{"tool": "get_account_positions", "result": row}]}]
        tables = {"position_snapshots": [{
            "report_date": "20260916", "account": "synthetic",
            "conid": "111", "position": 2, "asset_category": "OPT",
        }], "executions": [], "option_events": [], "corporate_actions": []}
        with patch(CUTOVER_PATCH, PAST), patch(
                "ops.book_reconcile.load_tables", return_value=tables):
            self.assertEqual(private_account_data_errors(value), [])
            row["presence"] = "absent"
            self.assertIn("lifecycle_position_projection:0:0:book_disagrees",
                          private_account_data_errors(value))
            row["raw_sha256"] = "not-a-hash"
            self.assertIn("lifecycle_position_projection:0:0:invalid_fields",
                          private_account_data_errors(value))
        row["raw_sha256"] = "a" * 64
        row["presence"] = "present"
        with patch(CUTOVER_PATCH, PAST), patch(
                "ops.book_reconcile.load_tables", return_value=None):
            self.assertIn("lifecycle_position_projection:0:0:book_unavailable",
                          private_account_data_errors(value))

    def test_each_private_field_refuses_after_the_cutover(self):
        for name, (mutate, published, admitted) in leaks().items():
            with self.subTest(name):
                value = clean()
                mutate(value)
                with patch(CUTOVER_PATCH, PAST):
                    self.assertEqual(private_account_data_errors(value),
                                     [f"{CODE}:{published}"])
                    if admitted is None:
                        continue
                    result = admit(value)
                self.assertTrue(result.refused)
                self.assertIn(f"{CODE}:{admitted}", result.integrity_errors)

    def test_the_raw_portfolio_read_refuses_after_the_cutover(self):
        # The legacy shape: raw net liquidation, cash and quantities.
        value = instruction_run()
        call = value["evidence_calls"][0]["call"]
        call["result"]["positions"] = [{"conid": 111, "position": -1}]
        value["snapshot"]["positions"] = [{"conid": 111, "position": -1}]
        with patch(CUTOVER_PATCH, PAST):
            errors = private_account_data_errors(value)
        self.assertEqual(errors, [
            f"{CODE}:account_value:/evidence_calls/0/call/result/cash",
            f"{CODE}:account_value:/evidence_calls/0/call/result/"
            "net_liquidation_value",
            f"{CODE}:account_value:/snapshot/cash",
            f"{CODE}:account_value:/snapshot/net_liquidation_value",
            f"{CODE}:position_quantity:/evidence_calls/0/call/result/"
            "positions/0/position",
            f"{CODE}:position_quantity:/snapshot/positions/0/position",
        ])

    def test_zero_wordless_and_public_values_are_not_account_data(self):
        self.assertEqual(private_account_data_paths({
            "snapshot": {"cash": 0, "net_liquidation_value": "n/a",
                         "positions": [{"symbol": "X", "quantity": 0}]},
            "decision": {"account_id": ""},
            # A company's cash in public research is not the operator's.
            "research": [{"tool_calls": [{"result": {
                "cash": 1200, "positions": [{"quantity": 5}]}}]}],
        }), [])

    def test_the_reported_pointers_are_bounded(self):
        value = clean()
        value["snapshot"].update({
            f"value_{index}": index + 1 for index in range(MAX_REPORTED + 3)})
        with patch(CUTOVER_PATCH, PAST):
            errors = private_account_data_errors(value)
        self.assertEqual(len(errors), MAX_REPORTED + 1)
        self.assertEqual(errors[-1], f"{CODE}:truncated:3")

    def test_before_the_cutover_nothing_changes(self):
        for name, (mutate, _published, _admitted) in leaks().items():
            with self.subTest(name):
                value = clean()
                mutate(value)
                result = admit(deepcopy(value))
                self.assertFalse(any(code.startswith(CODE) for code in (
                    *result.integrity_errors, *result.quality_warnings)))
                with patch(
                    "runtime.run_host_cycle.private_account_data_errors",
                    lambda _data: [],
                ):
                    without = admit(deepcopy(value))
                self.assertEqual(result.refused, without.refused)
                self.assertEqual(result.integrity_errors,
                                 without.integrity_errors)
                self.assertEqual(result.quality_warnings,
                                 without.quality_warnings)
                self.assertEqual(result.data, without.data)

    def test_guidance_names_the_exceptions(self):
        entry = explain(f"{CODE}:account_value:/snapshot/buying_power")
        self.assertEqual(entry["code"], CODE)
        self.assertEqual(entry["detail"], "account_value:/snapshot/buying_power")
        self.assertIn("buildAccountEvidence", entry["fix"])
        self.assertIn("erased", entry["means"])


class StagingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="account-data-")
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.inputs = root / "host_input"
        self.staging = root / "host_staging"
        self.inputs.mkdir()
        self.staging.mkdir()
        (self.inputs / ".promotion_policy.json").write_text(
            json.dumps({"schema_version": 1, "legacy_files": []}),
            encoding="utf-8",
        )

    def stage(self, value):
        path = self.staging / f"{value['cycle_id']}.semantic.json"
        path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
        return path, process_staging(self.staging, self.inputs, records=[])

    def test_a_leak_is_refused_and_erased_not_archived(self):
        # A top-level field the builder would never carry into the canonical
        # input is still read: the host published these bytes.
        value = clean()
        value["private_notes"] = {"account_id": "U9876543"}
        with patch(CUTOVER_PATCH, PAST):
            path, (promoted, refused) = self.stage(value)
        self.assertEqual(promoted, [])
        [refusal] = refused
        self.assertIn(f"{CODE}:account_id:/private_notes/account_id",
                      refusal["reason"])
        self.assertTrue(refusal["erased"])
        self.assertIsNone(refusal["archive"])
        self.assertFalse(path.exists())
        rejected = self.staging / "rejected"
        archived = [entry for entry in rejected.rglob("*.json")
                    if entry.is_file()] if rejected.is_dir() else []
        self.assertFalse(any("U9876543" in entry.read_text(encoding="utf-8")
                             for entry in archived))
        ledger = [json.loads(line) for line in next(
            rejected.glob("*.jsonl")).read_text().splitlines() if line]
        self.assertEqual(ledger[-1]["erasure_reason"],
                         "private_account_data")

    def test_a_clean_candidate_is_promoted_after_the_cutover(self):
        with patch(CUTOVER_PATCH, PAST):
            _path, (promoted, refused) = self.stage(clean())
        self.assertEqual(refused, [], refused and refused[0]["reason"])
        self.assertEqual(len(promoted), 1)

    def test_before_the_cutover_the_leak_is_not_refused_for_it(self):
        value = clean()
        value["private_notes"] = {"account_id": "U9876543"}
        _path, (_promoted, refused) = self.stage(value)
        self.assertFalse(any(CODE in row["reason"] for row in refused))


def filled(value, key=None):
    """``value`` as a host would fill it in: every number nonzero and every
    string carrying a digit, so a 0 or "" placeholder cannot hide a raw
    account field."""
    if isinstance(value, dict):
        return {name: item if name in _IDENTITY_KEYS else filled(item, name)
                for name, item in value.items()}
    if isinstance(value, list):
        return [filled(item) for item in value]
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return 7
    return f"{value}7" if isinstance(value, str) else value


def doc_examples():
    """(name, JSON object) for every JSON block in the documents the host
    reads: the prompts, the top-level contracts and docs/."""
    paths = [*ROOT.glob("*.md"), *(ROOT / "prompts").glob("*.md"),
             *(ROOT / "docs").glob("*.md")]
    for path in sorted(paths):
        text = path.read_text(encoding="utf-8")
        for match in _JSON_BLOCK.finditer(text):
            try:
                value = json.loads(match.group(1))
            except json.JSONDecodeError:
                continue
            line = text[:match.start()].count("\n") + 1
            yield f"{path.relative_to(ROOT)}:{line}", value


class ShippedExampleTests(unittest.TestCase):
    """Every example the host is shown uses the value-free shape, so a host
    copying one can never trip private_account_data_published."""

    def assert_value_free(self, name, value):
        candidate = filled(value)
        if not isinstance(candidate, dict):
            candidate = {"example": candidate}
        candidate["as_of"] = "2026-11-01T00:00:00Z"
        if isinstance(candidate.get("snapshot"), dict):
            candidate["snapshot"].pop("as_of", None)
        with self.subTest(name), patch(CUTOVER_PATCH, PAST):
            self.assertEqual(private_account_data_errors(candidate), [])

    def test_a_zero_placeholder_raw_shape_is_still_caught(self):
        raw = {"snapshot": {"net_liquidation_value": 0.0, "cash": 0.0},
               "evidence_calls": [{"producer": "portfolio", "result": {
                   "positions": [{"symbol": "X", "position": 0}]}}]}
        self.assertEqual(private_account_data_errors(raw), [])
        with patch(CUTOVER_PATCH, PAST):
            errors = private_account_data_errors(
                {**filled(raw), "as_of": "2026-11-01T00:00:00Z"})
        self.assertEqual(len(errors), 3, errors)

    def test_the_schema_examples(self):
        for path in sorted((ROOT / "schemas").glob("*.json")):
            self.assert_value_free(
                str(path.relative_to(ROOT)),
                json.loads(path.read_text(encoding="utf-8")))

    def test_what_feedback_shows_and_builds(self):
        expected_input_shape, _status = canonical_schema_status()
        self.assert_value_free("expected_input_shape", expected_input_shape)
        semantic = json.loads(SEMANTIC_EXAMPLE_PATH.read_text(encoding="utf-8"))
        self.assert_value_free("semantic_expected_input_shape", semantic)
        self.assert_value_free("semantic example, built", build_semantic_candidate(
            semantic, filename="example.semantic.json").canonical)

    def test_the_templates(self):
        from .test_next_candidate_template import _finalized_cycle_records
        from .test_portfolio_carry_forward import (
            _balances_snapshot, _finalized_portfolio_records,
            _positions_snapshot,
        )

        # A legacy raw prior read must not turn into a balances carry offer.
        legacy = _finalized_portfolio_records(
            positions=_positions_snapshot(), balances=_balances_snapshot())
        for records in ([], _finalized_cycle_records("cycle-prior"), legacy):
            template = build_next_candidate_template(records)
            self.assert_value_free("next_candidate_template", template)
            self.assert_value_free("next_work_template",
                                   build_next_work_template(records))
            balances = template["unchanged_from_prior_eligibility"][
                "portfolio_balances"]
            self.assertFalse(balances.get("eligible"))
            self.assertNotIn("eligible_by_prior", balances)

    def test_the_documents_the_host_reads(self):
        examples = list(doc_examples())
        self.assertIn("EVIDENCE_CAPTURE_CONTRACT.md:8",
                      [name for name, _value in examples])
        for name, value in examples:
            self.assert_value_free(name, value)

    def test_guidance_never_asks_for_a_raw_portfolio_read(self):
        for code in ("missing_snapshot", "portfolio_carry_forward_invalid",
                     "evidence_projection_missing:portfolio:/snapshot/positions"):
            with self.subTest(code):
                fix = explain(code)["fix"]
                self.assertIn("buildAccountEvidence", fix)
                self.assertNotIn("connector result", fix)
                self.assertNotIn("Additionally declare portfolio_balances", fix)


if __name__ == "__main__":
    unittest.main()
