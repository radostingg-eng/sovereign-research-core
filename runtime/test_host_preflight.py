"""Synthetic parity tests for host_tools/preflight.py.

host_tools/preflight.py is a standalone, stdlib-only file the host execs in
its own sandbox before committing a candidate: it re-implements the
self-contained slice of the real intake validators that is decidable from
the candidate JSON plus FEEDBACK.json alone.

These tests use ONLY synthetic fixtures built from the checked-in schema
example (schemas/host_semantic_v1.example.json) and the existing
semantic_candidate() test helper -- never real production data. They cover:
one baseline candidate preflight must accept, one broken variant per major
check family, and -- the parity property that matters most -- proof that
preflight does not flag any of the four mechanical derivations
build_semantic_candidate performs, nor the stale specialist_stage_id repair,
since a host that trusts preflight and then hits the real builder must see
the same verdict.
"""
from __future__ import annotations

import copy
import importlib.util
import json
import sys
import unittest
import tempfile
from pathlib import Path

from .run_host_cycle import validate_input
from .schedule_ledger import validate_schedule_context
from .semantic_candidate import (
    SemanticCandidateError,
    build_semantic_candidate,
    probe_semantic_candidate,
)
from .test_semantic_candidate import (
    attention_attested_semantic_candidate,
    attested_semantic_candidate,
    semantic_candidate,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
PREFLIGHT_PATH = REPO_ROOT / "host_tools" / "preflight.py"

_spec = importlib.util.spec_from_file_location(
    "host_tools_preflight_under_test", PREFLIGHT_PATH,
)
preflight_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(preflight_module)
preflight = preflight_module.preflight


def _valid_candidate() -> dict:
    """A synthetic candidate preflight accepts cleanly.

    Built from the existing semantic_candidate() test fixture (already
    exercised against the real builder/validator elsewhere), with an
    explicit empty web_sources on each evidence_calls entry -- an optional
    field the documented schema example omits but preflight's ported
    tool_provenance check expects present as a list, matching what a real
    accepted candidate's evidence_calls always carry in practice.
    """
    candidate = copy.deepcopy(semantic_candidate())
    for wrapper in candidate.get("evidence_calls", []):
        wrapper["call"].setdefault("web_sources", [])
    return candidate


def _base_code(raw):
    """Collapse a fully-qualified refusal code to its comparable base
    (mirrors host_tools.preflight._base_code plus the
    ``semantic_candidate_invalid:`` wrapper)."""
    if raw.startswith("semantic_candidate_invalid:"):
        raw = raw[len("semantic_candidate_invalid:"):].split("|", 1)[0]
    if "web_sources_url_refs_mismatch" in raw:
        return "web_sources_url_refs_mismatch"
    if raw.startswith("research_allocation_candidate_invalid:") and (
        "portfolio_risk_ref_unresolved" in raw
    ):
        return "portfolio_risk_ref_unresolved"
    return raw.split(":", 1)[0]


def _runtime_refusal_base_codes(candidate):
    """Re-run the real intake pipeline (probe -> build -> validate_input)
    against an empty audit journal and return (base_codes, structural_only).
    structural_only=True means probe/build failed before any downstream
    validator ran, matching the real staged_intake short-circuit."""
    filename = f"{candidate.get('cycle_id') or 'cycle-unknown'}.semantic.json"
    probe_issues = probe_semantic_candidate(
        candidate, filename=filename, records=(),
    )
    if probe_issues:
        return {_base_code(issue.code) for issue in probe_issues}, True
    try:
        built = build_semantic_candidate(
            candidate, filename=filename, records=(),
        )
    except SemanticCandidateError as error:
        return {_base_code(issue.code) for issue in error.issues}, True
    errors = validate_input(
        built.canonical,
        built.target_name,
        records=(),
        input_dir=None,
        require_full_schema=True,
    )
    return {_base_code(code) for code in errors}, False


class PreflightBaselineTests(unittest.TestCase):
    def test_valid_candidate_passes(self):
        result = preflight(json.dumps(_valid_candidate()))
        self.assertEqual(result, {"ok": True, "problems": []})

    def test_invalid_json_is_reported(self):
        result = preflight("{not valid json")
        self.assertFalse(result["ok"])
        self.assertEqual(result["problems"][0]["code"], "invalid_json")

    def test_non_object_top_level_is_reported(self):
        result = preflight(json.dumps([1, 2, 3]))
        self.assertFalse(result["ok"])
        self.assertEqual(result["problems"][0]["code"], "invalid_json")


class PreflightBrokenVariantTests(unittest.TestCase):
    def test_market_sessions_observed_at_mismatch_is_reported(self):
        candidate = _valid_candidate()
        candidate["market_sessions"]["observed_at"] = (
            "2020-01-01T00:00:00Z"
        )
        result = preflight(json.dumps(candidate))
        codes = {p["code"] for p in result["problems"]}
        self.assertIn("market_sessions_observed_at_mismatch", codes)

    def test_duplicate_tool_call_id_with_conflicting_content_is_reported(
        self,
    ):
        candidate = _valid_candidate()
        first = candidate["research"][0]["tool_calls"][0]
        duplicate = copy.deepcopy(first)
        duplicate["tool_call_id"] = first["tool_call_id"]
        duplicate["result"] = {"different": "content"}
        candidate["research"][0]["tool_calls"].append(duplicate)
        result = preflight(json.dumps(candidate))
        codes = {p["code"] for p in result["problems"]}
        self.assertIn("semantic_tool_call_id_conflict", codes)

    def test_evidence_call_with_no_tool_is_reported(self):
        candidate = _valid_candidate()
        candidate["evidence_calls"][0]["call"]["tool"] = None
        result = preflight(json.dumps(candidate))
        self.assertFalse(result["ok"])
        codes = {p["code"].split(":")[0] for p in result["problems"]}
        self.assertIn("evidence_call_invalid", codes)


class PreflightMirrorsBuilderDerivationsTests(unittest.TestCase):
    """Preflight must never flag what build_semantic_candidate silently
    repairs -- otherwise a host that fixes every preflight problem would
    "fix" a field the builder was always going to derive correctly."""

    def test_missing_url_source_ref_is_not_flagged(self):
        """The builder adds a url source_ref for every web_sources row
        missing one; preflight's one-directional url_refs-subset-of-urls
        check already tolerates this (a web_sources row with no matching
        source_ref is never itself an error)."""
        candidate = _valid_candidate()
        call = candidate["research"][0]["tool_calls"][0]
        call["web_sources"] = [{
            "url": "https://example.com/article",
            "title": "Example article",
            "published_at": "2026-09-17T00:00:00Z",
            "retrieved_at": "2026-09-17T16:01:00Z",
        }]
        # Deliberately do NOT add a matching url source_ref: this is the
        # exact shape build_semantic_candidate repairs.
        result = preflight(json.dumps(candidate))
        codes = {p["code"] for p in result["problems"]}
        self.assertNotIn("web_sources_url_refs_mismatch", codes)

    def test_bare_date_published_at_is_not_flagged(self):
        """A bare YYYY-MM-DD published_at is anchored at midnight UTC by
        the builder; preflight's own _normalized_published_at_ok already
        accepts the bare-date shorthand directly."""
        candidate = _valid_candidate()
        call = candidate["research"][0]["tool_calls"][0]
        call["source_refs"].append({
            "kind": "url", "value": "https://example.com/article",
        })
        call["web_sources"] = [{
            "url": "https://example.com/article",
            "title": "Example article",
            "published_at": "2026-09-17",
            "retrieved_at": "2026-09-17T16:01:00Z",
        }]
        result = preflight(json.dumps(candidate))
        codes = {p["code"] for p in result["problems"]}
        self.assertNotIn("web_source_0_published_at", codes)

    def test_decision_repetition_bare_id_prefix_is_not_flagged(self):
        """A bare id matching a current finding (missing the finding:
        prefix) has its prefix restored by the builder; preflight's own
        bare_ids fallback already tolerates it directly."""
        candidate = _valid_candidate()
        candidate["findings"] = [
            {"id": "finding-alpha", "statement": "Fresh evidence for X."},
        ]
        candidate["decision"]["repetition_review"] = {
            "prior_cycle_id": "cycle-prior",
            "disposition": "new_evidence",
            "evidence_delta": ["finding-alpha"],
            "unresolved_question_ids": [],
            "rationale": "Reviewed against a fresh finding.",
        }
        result = preflight(json.dumps(candidate))
        codes = {p["code"] for p in result["problems"]}
        self.assertNotIn("decision_repetition_evidence_ref_invalid:0", codes)

    def test_decision_repetition_prose_with_current_findings_is_not_flagged(
        self,
    ):
        """Prose that cannot be mapped to one specific finding is replaced
        by the builder with every current finding:<id> ref, as long as at
        least one current finding exists; preflight's own guard already
        tolerates this exact shape."""
        candidate = _valid_candidate()
        candidate["findings"] = [
            {"id": "finding-alpha", "statement": "Fresh evidence for X."},
        ]
        candidate["decision"]["repetition_review"] = {
            "prior_cycle_id": "cycle-prior",
            "disposition": "new_evidence",
            "evidence_delta": [
                "Fresh IBKR reads show updated option pricing.",
            ],
            "unresolved_question_ids": [],
            "rationale": "Reviewed with fresh evidence.",
        }
        result = preflight(json.dumps(candidate))
        codes = {p["code"] for p in result["problems"]}
        self.assertNotIn("decision_repetition_evidence_ref_invalid:0", codes)

    def test_decision_repetition_prose_with_no_findings_still_flagged(self):
        """Negative/guard: with no current findings at all, the claim has
        nothing honest to cite, so this must still be an error -- proving
        the tolerance above is narrow, not a blanket skip."""
        candidate = _valid_candidate()
        candidate["findings"] = []
        candidate["decision"]["repetition_review"] = {
            "prior_cycle_id": "cycle-prior",
            "disposition": "new_evidence",
            "evidence_delta": ["Some prose with no matching finding."],
            "unresolved_question_ids": [],
            "rationale": "Reviewed but nothing new to cite.",
        }
        result = preflight(json.dumps(candidate))
        codes = {p["code"] for p in result["problems"]}
        self.assertIn("decision_repetition_evidence_ref_invalid:0", codes)

    def test_position_symbol_from_contract_description_is_not_flagged(self):
        """A held STK position with no symbol/contract_id_ex/conid string
        identifier but a contract_description equal to the ticker is
        resolved by the builder's symbol derivation; preflight's own
        _portfolio_risk_references already grants the same equivalence
        directly. Synthetic ticker only, not a real portfolio holding."""
        candidate = _valid_candidate()
        candidate["snapshot"]["positions"] = [{
            "contract_id": 504546674,
            "contract_description": "ZTST",
            "asset_class": "STK",
            "position": 1800,
        }]
        candidate["research_agenda"]["candidates"][1]["portfolio_risk_ref"] = (
            "position:ZTST"
        )
        result = preflight(json.dumps(candidate))
        codes = {p["code"] for p in result["problems"]}
        self.assertFalse(
            any(c.endswith("portfolio_risk_ref_unresolved") for c in codes)
        )

    def test_position_symbol_not_held_is_still_flagged(self):
        """Negative/guard: a portfolio_risk_ref naming a symbol the account
        genuinely does not hold cannot be resolved by any derivation, so it
        stays an error. Synthetic ticker only."""
        candidate = _valid_candidate()
        candidate["snapshot"]["positions"] = [{
            "contract_id": 504546674,
            "contract_description": "ZTST",
            "asset_class": "STK",
            "position": 1800,
        }]
        candidate["research_agenda"]["candidates"][1]["portfolio_risk_ref"] = (
            "position:QQZZ"
        )
        result = preflight(json.dumps(candidate))
        codes = {p["code"] for p in result["problems"]}
        self.assertTrue(
            any(c.endswith("portfolio_risk_ref_unresolved") for c in codes)
        )

    def test_stale_specialist_stage_output_key_is_repaired_not_flagged(self):
        """The widened stale-specialist repair: the agenda candidate was
        renamed, the research row's specialist_stage_id is a THIRD,
        dangling id, and stage_outputs itself was never renamed. Since
        exactly one stage_outputs key is not a core stage id, preflight's
        own copy of the repair renames it before probing, exactly like
        build_semantic_candidate, so semantic_selected_specialist_mismatch
        never fires."""
        candidate = _valid_candidate()
        for c in candidate["research_agenda"]["candidates"]:
            if c["selected"] is True:
                c["candidate_id"] = "macro_specialist_v2r111"
        candidate["research"][0]["specialist_stage_id"] = (
            "macro_specialist_v2r107"
        )
        # Negative pre-check: the fixture really is stale before repair.
        self.assertNotIn(
            "macro_specialist_v2r111", candidate["stage_outputs"],
        )
        result = preflight(json.dumps(candidate))
        codes = {p["code"] for p in result["problems"]}
        self.assertNotIn("semantic_selected_specialist_mismatch", codes)

    def test_two_non_core_stage_output_keys_still_flagged(self):
        """Negative/guard: genuinely ambiguous (two non-core stage_outputs
        keys) so the widened repair declines and the mismatch still
        fires."""
        candidate = _valid_candidate()
        candidate["stage_outputs"]["macro_specialist_other"] = copy.deepcopy(
            candidate["stage_outputs"]["macro_specialist"]
        )
        for c in candidate["research_agenda"]["candidates"]:
            if c["selected"] is True:
                c["candidate_id"] = "macro_specialist_v2r111"
        candidate["research"][0]["specialist_stage_id"] = (
            "macro_specialist_v2r107"
        )
        result = preflight(json.dumps(candidate))
        codes = {p["code"] for p in result["problems"]}
        self.assertIn("semantic_selected_specialist_mismatch", codes)


class PreflightIsStdlibOnlyAndSmall(unittest.TestCase):
    def test_under_60kib(self):
        # #416 added value-free account-attestation shape validation
        # (forbidden-key scan, portfolio/account_orders/account_trades
        # shapes, snapshot-conflict checks) -- the standalone stdlib-only
        # mirror this file requires grew past the prior 60KiB ceiling.
        # Repinned the same way prompt_invariants.py's STANDING_PROMPT_
        # MAX_BYTES was repinned for this same issue (81b852bf): a real
        # size increase from committed functionality, not slack. Raised to
        # 70KiB when preflight gained the builder's absent-target
        # derivation; without it preflight reported fields the runtime
        # supplies, sending the host to fix non-errors. Raised to 72KiB for
        # protocol v2 slice 2: without its mirror of the optional-agenda
        # cutover, preflight refuses every post-cutover candidate that
        # omits research_agenda. Raised to 74KiB for protocol v2 slice 3:
        # without its mirror of compact stage status, preflight refuses
        # every post-cutover candidate that sends stage_status.
        # Host-only checks now name missing learning rows and core-stage
        # collisions before the write, without changing admission.
        size = PREFLIGHT_PATH.stat().st_size
        # Existing completed-stage dependency admission is now mirrored
        # before publication; the standalone helper remains stdlib-only.
        self.assertLess(size, 80 * 1024, msg=f"{size} bytes")

    def test_imports_nothing_outside_stdlib(self):
        import ast

        tree = ast.parse(PREFLIGHT_PATH.read_text(encoding="utf-8"))
        stdlib_roots = set(sys.stdlib_module_names) | {"__future__"}
        offenders = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".", 1)[0]
                    if root not in stdlib_roots:
                        offenders.append(root)
            elif isinstance(node, ast.ImportFrom):
                if node.level and node.module is None:
                    continue
                root = (node.module or "").split(".", 1)[0]
                if root and root not in stdlib_roots:
                    offenders.append(root)
        self.assertEqual(offenders, [])

    def test_cli_entry_point_runs(self):
        import os
        import shutil
        import subprocess
        import tempfile

        with tempfile.TemporaryDirectory(prefix=".preflight-cli-") as tmp:
            tmpdir = Path(tmp)
            helper = tmpdir / "preflight.py"
            candidate_copy = tmpdir / "cycle.semantic.json"
            shutil.copy2(PREFLIGHT_PATH, helper)
            candidate_copy.write_text(
                json.dumps(_valid_candidate()), encoding="utf-8",
            )
            completed = subprocess.run(
                [sys.executable, "-I", str(helper), str(candidate_copy)],
                cwd=tmpdir,
                env={"PATH": os.environ.get("PATH", "")},
                capture_output=True,
                text=True,
                timeout=30,
                check=True,
            )
            payload = json.loads(completed.stdout)
            self.assertTrue(payload["ok"], msg=json.dumps(payload["problems"], indent=1))
            namespace = {"__name__": "preflight_embedded"}
            exec(compile(helper.read_text(encoding="utf-8"), "preflight.py", "exec"), namespace)
            embedded = namespace["preflight"](
                candidate_copy.read_text(encoding="utf-8"),
            )
        self.assertEqual(embedded, payload)

class NestedEvidenceDuplicateNormalization(unittest.TestCase):
    def test_exact_nested_evidence_duplicates_are_ignored(self):
        value = _valid_candidate()
        value["evidence_calls"].append({
            "producer": "market_scout",
            "call": json.loads(json.dumps(
                value["market_scout_report"]["tool_calls"][0]
            )),
        })
        value["evidence_calls"].append({
            "producer": "research",
            "call": json.loads(json.dumps(
                value["research"][0]["tool_calls"][0]
            )),
        })
        result = preflight_module.preflight(
            json.dumps(value),
            None,
        )
        self.assertTrue(result["ok"], msg=json.dumps(result["problems"]))

    def test_conflicting_nested_reuse_is_still_reported(self):
        value = _valid_candidate()
        conflict = json.loads(json.dumps(
            value["research"][0]["tool_calls"][0]
        ))
        conflict["result"] = {"different": True}
        value["evidence_calls"].append({
            "producer": "research",
            "call": conflict,
        })
        result = preflight_module.preflight(
            json.dumps(value),
            None,
        )
        codes = {problem["code"] for problem in result["problems"]}
        self.assertIn("semantic_evidence_target_missing", codes)
        self.assertIn("semantic_tool_call_id_conflict", codes)


class SemanticFieldShapeParityRegression(unittest.TestCase):
    def setUp(self):
        self.candidate = semantic_candidate()
        self.feedback_text = None

    def _preflight(self, candidate):
        return preflight_module.preflight(
            json.dumps(candidate),
            self.feedback_text,
        )

    def _assert_parity(self, candidate, expected_codes, expected_where, base_code, expected_fix=None):
        result = self._preflight(candidate)
        self.assertTrue(result["problems"])  # best-effort since #511: reported, not blocking
        actual_codes = {problem["code"] for problem in result["problems"]}
        self.assertEqual(actual_codes, expected_codes, msg=json.dumps(result["problems"], indent=1))
        actual_wheres = {problem["where"] for problem in result["problems"]}
        self.assertEqual(actual_wheres, {expected_where}, msg=json.dumps(result["problems"], indent=1))
        if expected_fix is not None:
            self.assertEqual({problem["fix"] for problem in result["problems"]}, {expected_fix}, msg=json.dumps(result["problems"], indent=1))

        real_bases, structural_only = _runtime_refusal_base_codes(candidate)
        self.assertFalse(structural_only)
        self.assertIn(base_code, real_bases)

    def test_valid_semantic_fixture_still_passes(self):
        result = self._preflight(self.candidate)
        self.assertTrue(result["ok"], msg=json.dumps(result["problems"]))

    def test_host_summary_result_must_stay_prose(self):
        candidate = json.loads(json.dumps(self.candidate))
        candidate["market_scout_report"]["tool_calls"][0]["result"] = {
            "headline": "Fresh trigger found.",
        }
        self._assert_parity(
            candidate,
            {
                "market_scout_tool_provenance_invalid:0:"
                "host_summary_result_not_nonempty_string",
            },
            "/market_scout_report/tool_calls/0",
            "market_scout_tool_provenance_invalid",
            "For host_summary results, call.result must be a plain non-empty prose string.",
        )

    def test_market_scout_scope_must_be_an_object(self):
        candidate = json.loads(json.dumps(self.candidate))
        candidate["market_scout_report"]["scope"] = "scan the market"
        self._assert_parity(
            candidate,
            {"market_scout_report_invalid:scope:not_object"},
            "/market_scout_report/scope",
            "market_scout_report_invalid",
        )

    def test_research_agenda_drivers_must_be_objects(self):
        candidate = json.loads(json.dumps(self.candidate))
        candidate["research_agenda"]["drivers"] = [
            "rates changed.",
        ]
        self._assert_parity(
            candidate,
            {"research_agenda_invalid:driver:0:object"},
            "/research_agenda/drivers/0",
            "research_agenda_invalid",
        )

    def test_forecast_assessment_must_keep_exact_keys_and_safe_ids(self):
        candidate = json.loads(json.dumps(self.candidate))
        candidate["decision"]["forecast_assessment"] = {
            "status": "required",
            "material_premise": "Decision material premise exists.",
            "rationale": "No decision-material premise is required here.",
            "forecast_ids": ["bad id"],
            "unexpected": True,
        }
        self._assert_parity(
            candidate,
            {
                "forecast_assessment_invalid:fields",
                "forecast_assessment_invalid:forecast_ids",
                "forecast_assessment_invalid:forecast_ids_mismatch",
            },
            "/decision/forecast_assessment",
            "forecast_assessment_invalid",
        )

    def test_result_origin_normalization_controls_host_summary_guidance_across_scout_research_and_evidence(self):
        cases = [
            (
                "market_scout",
                lambda candidate: candidate["market_scout_report"]["tool_calls"][0],
                "direct_connector_response",
                "web_response",
                {"headline": "Fresh trigger found."},
                {
                    "market_scout_tool_provenance_invalid:0:"
                    "host_summary_result_not_nonempty_string",
                },
                "/market_scout_report/tool_calls/0",
                "market_scout_tool_provenance_invalid",
            ),
            (
                "research",
                lambda candidate: candidate["research"][0]["tool_calls"][0],
                "direct_connector_response",
                "host_summary",
                {"headline": "Fresh trigger found."},
                {
                    "tool_provenance_invalid:0:0:"
                    "host_summary_result_not_nonempty_string",
                },
                "/research/0/tool_calls/0",
                "tool_provenance_invalid",
            ),
            (
                "evidence",
                lambda candidate: candidate["evidence_calls"][0]["call"],
                "host_summary",
                None,
                {"headline": "Fresh trigger found."},
                {
                    "evidence_call_invalid:0:provenance:"
                    "host_summary_result_not_nonempty_string",
                },
                "/evidence_calls/0",
                "evidence_call_invalid",
            ),
        ]
        for _, select_call, capture_origin, result_origin, result, codes, where, base_code in cases:
            with self.subTest(where=where):
                candidate = json.loads(json.dumps(self.candidate))
                call = select_call(candidate)
                call["capture_origin"] = capture_origin
                if result_origin is None:
                    call.pop("result_origin", None)
                else:
                    call["result_origin"] = result_origin
                call["result"] = result
                result = self._preflight(candidate)
                actual_codes = {problem["code"] for problem in result["problems"]}
                if base_code is None:
                    self.assertTrue(result["ok"], msg=json.dumps(result["problems"]))
                    self.assertEqual(actual_codes, set(), msg=json.dumps(result["problems"], indent=1))
                else:
                    self.assertTrue(result["problems"])  # best-effort since #511
                    if where == "/evidence_calls/0":
                        self.assertTrue(
                            codes <= actual_codes,
                            msg=json.dumps(result["problems"], indent=1),
                        )
                    else:
                        self.assertEqual(
                            actual_codes,
                            codes,
                            msg=json.dumps(result["problems"], indent=1),
                        )
                    actual_wheres = {problem["where"] for problem in result["problems"]}
                    if where == "/evidence_calls/0":
                        self.assertIn(where, actual_wheres, msg=json.dumps(result["problems"], indent=1))
                    else:
                        self.assertEqual(
                            actual_wheres,
                            {where},
                            msg=json.dumps(result["problems"], indent=1),
                        )
                    actual_fixes = {problem["fix"] for problem in result["problems"]}
                    if where == "/evidence_calls/0":
                        self.assertIn(
                            "For host_summary results, call.result must be a plain non-empty prose string.",
                            actual_fixes,
                            msg=json.dumps(result["problems"], indent=1),
                        )
                    else:
                        self.assertEqual(
                            actual_fixes,
                            {"For host_summary results, call.result must be a plain non-empty prose string."},
                            msg=json.dumps(result["problems"], indent=1),
                        )
                    real_bases, structural_only = _runtime_refusal_base_codes(candidate)
                    self.assertFalse(structural_only)
                    self.assertIn(base_code, real_bases)

    def test_structured_direct_connector_result_stays_valid(self):
        candidate = json.loads(json.dumps(self.candidate))
        call = candidate["research"][0]["tool_calls"][0]
        call["capture_origin"] = "direct_connector_response"
        call["result_origin"] = "connector_response"
        call["result"] = {"headline": "Fresh trigger found."}
        result = self._preflight(candidate)
        self.assertTrue(result["ok"], msg=json.dumps(result["problems"]))

    def test_structured_host_transcribed_result_stays_valid(self):
        candidate = json.loads(json.dumps(self.candidate))
        call = candidate["research"][0]["tool_calls"][0]
        call["capture_origin"] = "host_transcribed_response"
        call["result_origin"] = "connector_response"
        call["result"] = {"headline": "Fresh trigger found."}
        result = self._preflight(candidate)
        self.assertTrue(result["ok"], msg=json.dumps(result["problems"]))


class AccountAttestationPreflightTests(unittest.TestCase):
    """#416: preflight parity for the value-free host_attestation form --
    accepts the valid attested candidate and reports the same new
    account_attestation_invalid family for the invalid ones."""

    def setUp(self):
        self.feedback_text = None

    def _preflight(self, candidate):
        return preflight_module.preflight(
            json.dumps(candidate), self.feedback_text,
        )

    def test_a_valid_attested_candidate_is_accepted(self):
        result = self._preflight(attested_semantic_candidate())
        self.assertTrue(result["ok"], msg=json.dumps(result["problems"]))

    def test_a_forbidden_key_is_refused(self):
        candidate = attested_semantic_candidate()
        for row in candidate["evidence_calls"]:
            if row["producer"] == "portfolio":
                row["call"]["result"]["net_liquidation_value"] = 1000.0
        result = self._preflight(candidate)
        self.assertFalse(result["ok"])
        self.assertTrue(any(
            problem["code"].startswith(
                "account_attestation_invalid:portfolio:"
            )
            for problem in result["problems"]
        ))

    def test_a_position_count_mismatch_is_refused(self):
        candidate = attested_semantic_candidate()
        for row in candidate["evidence_calls"]:
            if row["producer"] == "portfolio":
                row["call"]["result"]["position_count"] = 7
        result = self._preflight(candidate)
        self.assertFalse(result["ok"])
        self.assertTrue(any(
            "position_count_mismatch" in problem["code"]
            for problem in result["problems"]
        ))

    def test_a_v2_attention_subset_is_accepted(self):
        result = self._preflight(attention_attested_semantic_candidate())
        self.assertTrue(result["ok"], msg=json.dumps(result["problems"]))

    def test_v2_attention_violations_are_refused(self):
        for kwargs, reason in (
            ({"position_count": 2}, "positions_exceed_position_count"),
            ({"rows": 26}, "attention_positions_over_max"),
        ):
            result = self._preflight(
                attention_attested_semantic_candidate(**kwargs),
            )
            with self.subTest(reason=reason):
                self.assertFalse(result["ok"])
                self.assertIn(
                    f"account_attestation_invalid:portfolio:{reason}",
                    [problem["code"] for problem in result["problems"]],
                )

    def test_a_conflicting_snapshot_is_refused(self):
        candidate = attested_semantic_candidate()
        candidate["snapshot"]["cash_pct"] = 12.0
        result = self._preflight(candidate)
        self.assertFalse(result["ok"])
        self.assertTrue(any(
            "account_attestation_invalid:portfolio:snapshot_conflict"
            == problem["code"]
            for problem in result["problems"]
        ))

    def test_absent_derivable_snapshot_and_result_origin_form_are_accepted(
        self,
    ):
        # Real hosts mark attestation via provenance.result_origin and leave
        # every derivable snapshot field absent; the builder supplies them,
        # so preflight must not report them missing.
        candidate = attested_semantic_candidate()
        for row in candidate["evidence_calls"]:
            call = row["call"]
            if call.get("capture_origin") == "host_attestation":
                del call["capture_origin"]
                call["result_origin"] = "host_attestation"
        for field in ("positions", "cash_pct", "position_count",
                      "open_orders", "trades", "order_instructions"):
            candidate["snapshot"].pop(field, None)
        result = self._preflight(candidate)
        self.assertTrue(result["ok"], msg=json.dumps(result["problems"]))

    def test_unresolvable_declared_binding_does_not_crash(self):
        candidate = semantic_candidate()
        row = candidate["evidence_calls"][0]
        row["projection"] = {
            "extractor": "json_pointer_v1",
            "bindings": [{"source_path": "/missing_key",
                          "target_path": "/snapshot/unsourced_field"}],
        }
        result = self._preflight(candidate)
        self.assertFalse(result["ok"])
        self.assertTrue(any(
            ":binding:0:unresolved" in problem["code"]
            for problem in result["problems"]
        ))

    def test_conflicting_snapshot_still_refused_after_derivation(self):
        candidate = attested_semantic_candidate()
        candidate["snapshot"].pop("positions")
        candidate["snapshot"]["cash_pct"] = 12.0
        result = self._preflight(candidate)
        self.assertIn(
            "account_attestation_invalid:portfolio:snapshot_conflict",
            {problem["code"] for problem in result["problems"]},
        )


class ForecastAssessmentValidatorEdges(unittest.TestCase):
    def _compare_runtime_and_standalone(self, value, *, data=None, required=False):
        from runtime.forecasts import validate_forecast_assessment

        runtime_codes = validate_forecast_assessment(
            value,
            data=data or {},
            required=required,
        )
        standalone_codes = [
            code
            for code, _ in preflight_module._validate_forecast_assessment(
                value,
                pointer="/decision/forecast_assessment",
                data=data or {},
                required=required,
            )
        ]
        return runtime_codes, standalone_codes

    def test_forecast_assessment_parity_table_matches_runtime(self):
        cases = [
            (
                "wrong key only",
                {
                    "status": "required",
                    "material_premise": "Decision material premise exists.",
                    "rationale": "Need decision-material forecast coverage.",
                    "forecast_ids": ["forecast-registered-1"],
                    "unexpected": True,
                },
                {"forecast_registrations": [{"forecast_id": "forecast-registered-1"}]},
                False,
                {"forecast_assessment_invalid:fields"},
            ),
            (
                "unsafe id only",
                {
                    "status": "required",
                    "material_premise": "Decision material premise exists.",
                    "rationale": "Need decision-material forecast coverage.",
                    "forecast_ids": ["bad id"],
                },
                {"forecast_registrations": [{"forecast_id": "bad id"}]},
                False,
                {"forecast_assessment_invalid:forecast_ids"},
            ),
            (
                "unregistered id",
                {
                    "status": "required",
                    "material_premise": "Decision material premise exists.",
                    "rationale": "Need decision-material forecast coverage.",
                    "forecast_ids": ["forecast-missing"],
                },
                {"forecast_registrations": [{"forecast_id": "forecast-registered-1"}]},
                False,
                {"forecast_assessment_invalid:forecast_ids_mismatch"},
            ),
            (
                "none omission",
                None,
                {"forecast_registrations": [{"forecast_id": "forecast-registered-1"}]},
                False,
                set(),
            ),
            (
                "invalid type",
                "not a dict",
                {"forecast_registrations": [{"forecast_id": "forecast-registered-1"}]},
                False,
                {"forecast_assessment_invalid:not_object"},
            ),
            (
                "valid required subset",
                {
                    "status": "required",
                    "material_premise": "Decision material premise exists.",
                    "rationale": "Need decision-material forecast coverage.",
                    "forecast_ids": ["forecast-registered-1"],
                },
                {
                    "forecast_registrations": [
                        {"forecast_id": "forecast-registered-1"},
                        {"forecast_id": "forecast-registered-2"},
                    ]
                },
                False,
                set(),
            ),
            (
                "required omission",
                None,
                {"forecast_registrations": [{"forecast_id": "forecast-registered-1"}]},
                True,
                {"forecast_assessment_required"},
            ),
            (
                "valid not_required dict",
                {
                    "status": "not_required",
                    "material_premise": None,
                    "rationale": "No decision-material forecasts needed.",
                    "forecast_ids": [],
                },
                {"forecast_registrations": [{"forecast_id": "forecast-registered-1"}]},
                False,
                set(),
            ),
            (
                "duplicate ids",
                {
                    "status": "required",
                    "material_premise": "Decision material premise exists.",
                    "rationale": "Need decision-material forecast coverage.",
                    "forecast_ids": [
                        "forecast-registered-1",
                        "forecast-registered-1",
                    ],
                },
                {"forecast_registrations": [{"forecast_id": "forecast-registered-1"}]},
                False,
                {
                    "forecast_assessment_invalid:forecast_ids",
                    "forecast_assessment_invalid:forecast_ids_required",
                },
            ),
            (
                "scalar registrations normalize safely",
                {
                    "status": "required",
                    "material_premise": "Decision material premise exists.",
                    "rationale": "Need decision-material forecast coverage.",
                    "forecast_ids": ["forecast-registered-1"],
                },
                {"forecast_registrations": True},
                False,
                {"forecast_assessment_invalid:forecast_ids_mismatch"},
            ),
        ]
        for label, value, data, required, expected in cases:
            with self.subTest(label=label):
                runtime_codes, standalone_codes = self._compare_runtime_and_standalone(
                    value,
                    data=data,
                    required=required,
                )
                self.assertEqual(runtime_codes, standalone_codes, msg=label)
                self.assertEqual(set(runtime_codes), expected, msg=label)


class EvidenceProjectionDefaultsParity(unittest.TestCase):
    def setUp(self):
        self.candidate = _valid_candidate()
        self.feedback_text = None
        self.filename = f"{self.candidate['cycle_id']}.semantic.json"
        self.orders_index = next(
            index for index, wrapper in enumerate(self.candidate["evidence_calls"])
            if wrapper["producer"] == "account_orders"
        )

    def test_null_projection_derives_the_same_bindings_as_omitted_projection(self):
        expected = {
            "account_orders": ("/orders", "/snapshot/open_orders"),
            "account_trades": ("/trades", "/snapshot/trades"),
        }
        for wrapper in self.candidate["evidence_calls"]:
            if wrapper["producer"] in expected:
                wrapper["projection"] = None
        built = build_semantic_candidate(
            self.candidate, filename=self.filename, records=(),
        ).canonical
        for wrapper in built["evidence_calls"]:
            if wrapper["producer"] in expected:
                source_path, target_path = expected[wrapper["producer"]]
                self.assertEqual(wrapper["projection"], {
                    "extractor": "json_pointer_v1",
                    "bindings": [{
                        "source_path": source_path,
                        "target_path": target_path,
                    }],
                })
        result = preflight_module.preflight(
            json.dumps(self.candidate), self.feedback_text,
        )
        self.assertTrue(result["ok"], msg=json.dumps(result["problems"]))

    def test_null_projection_does_not_accept_an_unmatched_connector_result(self):
        wrapper = self.candidate["evidence_calls"][self.orders_index]
        wrapper["projection"] = None
        call = wrapper.get("call", wrapper)
        call["result"] = {"orders": [{"unmatched": True}]}
        result = preflight_module.preflight(
            json.dumps(self.candidate), self.feedback_text,
        )
        codes = {problem["code"] for problem in result["problems"]}
        required = {
            f"evidence_call_invalid:{self.orders_index}:projection",
            "evidence_projection_missing:account_orders:/snapshot/open_orders",
        }
        self.assertFalse(result["ok"])
        self.assertTrue(required <= codes, msg=sorted(codes))
        built = build_semantic_candidate(
            self.candidate, filename=self.filename, records=(),
        )
        actual = validate_input(
            built.canonical, built.target_name, records=(),
            input_dir=None, require_full_schema=True,
        )
        self.assertTrue(required <= set(actual), msg=actual)

    def test_empty_explicit_projection_remains_invalid(self):
        self.candidate["evidence_calls"][self.orders_index]["projection"] = {}
        result = preflight_module.preflight(
            json.dumps(self.candidate), self.feedback_text,
        )
        required = {
            f"evidence_call_invalid:{self.orders_index}:projection_fields",
            f"evidence_call_invalid:{self.orders_index}:bindings",
        }
        codes = {problem["code"] for problem in result["problems"]}
        self.assertFalse(result["ok"])
        self.assertTrue(required <= codes, msg=sorted(codes))
        built = build_semantic_candidate(
            self.candidate, filename=self.filename, records=(),
        )
        actual = validate_input(
            built.canonical, built.target_name, records=(),
            input_dir=None, require_full_schema=True,
        )
        self.assertTrue(required <= set(actual), msg=actual)


class MixedSemanticCanonicalShapeRejected(unittest.TestCase):
    """A candidate that mixes the semantic delta shape with the canonical
    output shape (missing semantic_input_schema_version/market_scout_report/
    research_agenda/stage_outputs while carrying canonical-only fields like
    host_input_schema_version) must fail preflight with an actionable
    top-level-shape error, not slip through to the deep checks. The real
    validator refuses such a candidate with
    ``semantic_input_schema_version_required``."""

    @staticmethod
    def _mixed_shape():
        value = _valid_candidate()
        for key in (
            "semantic_input_schema_version", "market_scout_report",
            "research_agenda", "stage_outputs",
        ):
            value.pop(key, None)
        value.update({
            "host_input_schema_version": 2,
            "execution_receipt": {"status": "synthetic"},
            "cognitive_stages": [],
            "generated_at": value["as_of"],
            "tool_manifest_report": None,
        })
        return value

    def test_reports_missing_semantic_and_forbidden_canonical_keys(self):
        result = preflight_module.preflight(json.dumps(self._mixed_shape()))
        self.assertFalse(result["ok"])
        by_code = {}
        for problem in result["problems"]:
            by_code.setdefault(problem["code"], set()).add(problem["where"])

        self.assertEqual(
            by_code.get("semantic_input_schema_version_required"),
            {"/semantic_input_schema_version"},
        )
        self.assertEqual(
            by_code.get("semantic_top_level_missing"),
            {"/market_scout_report", "/research_agenda", "/stage_outputs"},
        )
        forbidden = by_code.get("semantic_top_level_canonical_forbidden", set())
        for key in ("execution_receipt", "cognitive_stages", "generated_at"):
            self.assertIn(f"/{key}", forbidden)
        for problem in result["problems"]:
            if problem["code"] == "semantic_top_level_canonical_forbidden":
                self.assertIn(
                    "semantic candidate must not contain canonical fields",
                    problem["fix"],
                )

    def test_shape_check_short_circuits_before_deep_checks(self):
        """Mixed-shape candidates should surface only the shape problems,
        not a wall of downstream noise from checks that assume the semantic
        shape (they'd otherwise misfire on the canonical-shaped payload)."""
        result = preflight_module.preflight(json.dumps(self._mixed_shape()))
        codes = {problem["code"] for problem in result["problems"]}
        self.assertTrue(codes.issubset({
            "semantic_input_schema_version_required",
            "semantic_top_level_missing",
            "semantic_top_level_canonical_forbidden",
        }))

    def test_required_keys_mirror_semantic_candidate_contract(self):
        from runtime.semantic_candidate import REQUIRED_TOP_LEVEL
        self.assertEqual(
            preflight_module.REQUIRED_SEMANTIC,
            REQUIRED_TOP_LEVEL | {"semantic_input_schema_version"},
        )
        from runtime.semantic_candidate import (
            CANONICAL_ONLY_TOP_LEVEL,
            CARRY_FORWARD_LIMITS,
        )
        self.assertEqual(preflight_module.CANONICAL_ONLY, CANONICAL_ONLY_TOP_LEVEL)
        self.assertEqual(
            preflight_module.CARRYABLE_TOP_LEVEL, set(CARRY_FORWARD_LIMITS),
        )
        from runtime.research_agenda_cutover import (
            RESEARCH_AGENDA_OPTIONAL_EFFECTIVE_AT,
        )
        self.assertEqual(
            preflight_module.RESEARCH_AGENDA_OPTIONAL_EFFECTIVE_AT,
            RESEARCH_AGENDA_OPTIONAL_EFFECTIVE_AT,
        )
        from runtime.compact_stage_status import (
            COMPACT_STAGE_STATUS_EFFECTIVE_AT,
        )
        self.assertEqual(
            preflight_module.COMPACT_STAGE_STATUS_EFFECTIVE_AT,
            COMPACT_STAGE_STATUS_EFFECTIVE_AT,
        )
        from runtime.market_scout_cutover import (
            MARKET_SCOUT_OPTIONAL_EFFECTIVE_AT,
        )
        self.assertEqual(
            preflight_module.MARKET_SCOUT_OPTIONAL_EFFECTIVE_AT,
            MARKET_SCOUT_OPTIONAL_EFFECTIVE_AT,
        )
        from runtime.learning_dispositions_cutover import (
            LEARNING_DISPOSITIONS_SPARSE_EFFECTIVE_AT,
        )
        self.assertEqual(
            preflight_module.LEARNING_DISPOSITIONS_SPARSE_EFFECTIVE_AT,
            LEARNING_DISPOSITIONS_SPARSE_EFFECTIVE_AT,
        )

    def test_mixed_shape_with_version_key_is_refused(self):
        value = self._mixed_shape()
        value["semantic_input_schema_version"] = 1
        result = preflight_module.preflight(json.dumps(value))
        self.assertFalse(result["ok"])
        codes = {(p["code"], p["where"]) for p in result["problems"]}
        self.assertIn(("semantic_top_level_missing", "/stage_outputs"), codes)
        self.assertIn(
            ("semantic_top_level_canonical_forbidden", "/cognitive_stages"),
            codes,
        )
        self.assertNotIn(
            ("semantic_top_level_canonical_forbidden", "/tool_manifest_report"),
            codes,
        )

    def test_carried_sections_are_not_reported_missing(self):
        value = self._mixed_shape()
        value["semantic_input_schema_version"] = 1
        value["unchanged_from_prior"] = ["market_scout_report", "research_agenda"]
        result = preflight_module.preflight(json.dumps(value))
        wheres = {p["where"] for p in result["problems"]}
        self.assertNotIn("/market_scout_report", wheres)
        self.assertNotIn("/research_agenda", wheres)


class MarketRegionBindingParity(unittest.TestCase):
    def setUp(self):
        self.candidate = semantic_candidate()
        self.filename = f"{self.candidate['cycle_id']}.semantic.json"
        self.markets = self.candidate["market_sessions"]["markets"]
        self.market_calls = [
            (index, wrapper)
            for index, wrapper in enumerate(self.candidate["evidence_calls"])
            if wrapper["producer"] == "market_sessions"
        ]
        for wrapper in self.candidate["evidence_calls"]:
            wrapper["call"].setdefault("web_sources", [])
        for market, (_, wrapper) in zip(self.markets, self.market_calls):
            market["evidence_tool_call_ids"] = [wrapper["call"]["tool_call_id"]]
            wrapper.pop("market_region")
            wrapper["call"]["arguments"].pop("region")

    def _preflight(self):
        return preflight_module.preflight(json.dumps(self.candidate))

    def _build(self):
        return build_semantic_candidate(
            self.candidate, filename=self.filename, records=[],
        )

    def _assert_builder_target_missing(self):
        with self.assertRaises(SemanticCandidateError) as raised:
            self._build()
        self.assertIn(
            "semantic_evidence_target_missing",
            {issue.code for issue in raised.exception.issues},
        )
        result = self._preflight()
        self.assertTrue(result["problems"])  # best-effort since #511: reported, not blocking
        self.assertIn(
            "semantic_evidence_target_missing",
            {problem["code"] for problem in result["problems"]},
        )

    def test_unique_ids_bind_direct_connector_projections_without_regions(self):
        result = self._preflight()
        self.assertTrue(result["ok"], msg=result["problems"])
        built = self._build()
        self.assertEqual(
            [
                wrapper["projection"]["bindings"]
                for wrapper in built.canonical["evidence_calls"]
                if wrapper["producer"] == "market_sessions"
            ],
            [
                [{"source_path": "/is_open",
                  "target_path": "/market_sessions/markets/0/is_open"}],
                [{"source_path": "/is_open",
                  "target_path": "/market_sessions/markets/1/is_open"}],
            ],
        )
        self.assertEqual(validate_input(
            built.canonical, built.target_name, records=[],
            input_dir=None, require_full_schema=True,
        ), [])

    def test_duplicate_id_across_regions_remains_unresolved(self):
        self.markets[1]["evidence_tool_call_ids"].append(
            self.markets[0]["evidence_tool_call_ids"][0]
        )
        self._assert_builder_target_missing()

    def test_missing_wrong_or_nonlist_ids_remain_unresolved(self):
        for ids in ([], ["unrelated"], "semantic-market-0", None):
            with self.subTest(ids=ids):
                self.markets[0]["evidence_tool_call_ids"] = ids
                self._assert_builder_target_missing()

    def test_explicit_region_takes_priority_over_ambiguous_id(self):
        self.markets[1]["evidence_tool_call_ids"].append(
            self.markets[0]["evidence_tool_call_ids"][0]
        )
        self.market_calls[0][1]["market_region"] = "EU"
        self.market_calls[1][1]["market_region"] = "US"
        result = self._preflight()
        self.assertTrue(result["ok"], msg=result["problems"])
        built = self._build()
        index = self.market_calls[0][0]
        self.assertEqual(
            built.canonical["evidence_calls"][index]["projection"]["bindings"][0][
                "target_path"
            ],
            "/market_sessions/markets/0/is_open",
        )

    def test_arguments_region_does_not_resolve_an_ambiguous_id(self):
        self.markets[1]["evidence_tool_call_ids"].append(
            self.markets[0]["evidence_tool_call_ids"][0]
        )
        self.market_calls[0][1]["call"]["arguments"]["region"] = "EU"
        self.market_calls[1][1]["market_region"] = "US"
        self._assert_builder_target_missing()

    def test_arguments_region_does_not_substitute_for_missing_binding(self):
        self.markets[0]["evidence_tool_call_ids"] = []
        self.market_calls[0][1]["call"]["arguments"]["region"] = "EU"
        self.market_calls[1][1]["market_region"] = "US"
        self._assert_builder_target_missing()

    def test_resolved_id_does_not_admit_a_mismatched_connector_result(self):
        index, wrapper = self.market_calls[0]
        wrapper["call"]["result"] = {"is_open": "not a boolean"}
        result = self._preflight()
        code = f"evidence_call_invalid:{index}:projection"
        self.assertTrue(result["problems"])  # best-effort since #511: reported, not blocking
        self.assertIn(code, {problem["code"] for problem in result["problems"]})
        built = self._build()
        errors = validate_input(
            built.canonical, built.target_name, records=[],
            input_dir=None, require_full_schema=True,
        )
        self.assertIn(code, errors)


class WebSourcesNullNormalization(unittest.TestCase):
    """Regression tests for issue #416: preflight must accept absent/null
    web_sources and normalize to [] like the real builder does."""

    def setUp(self):
        self.candidate = semantic_candidate()
        self.filename = f"{self.candidate['cycle_id']}.semantic.json"

    def _preflight(self):
        return preflight_module.preflight(json.dumps(self.candidate))

    def _build(self):
        return build_semantic_candidate(
            self.candidate, filename=self.filename, records=[],
        )

    def _validate_canonical(self, built):
        errors = validate_input(
            built.canonical, built.target_name, records=[],
            input_dir=None, require_full_schema=True,
        )
        return errors

    def test_omitted_web_sources_on_connector_call_passes_preflight(self):
        """Absent web_sources should normalize to [] not error as not_list."""
        evidence = self.candidate["evidence_calls"][0]
        evidence["call"].pop("web_sources", None)
        result = self._preflight()
        self.assertTrue(result["ok"], msg=result["problems"])
        built = self._build()
        self.assertEqual(
            built.canonical["evidence_calls"][0]["call"]["provenance"]["web_sources"],
            [],
        )
        errors = self._validate_canonical(built)
        self.assertEqual(errors, [])

    def test_null_web_sources_on_connector_call_passes_preflight(self):
        """Null web_sources should normalize to [] not error as not_list."""
        evidence = self.candidate["evidence_calls"][0]
        evidence["call"]["web_sources"] = None
        result = self._preflight()
        self.assertTrue(result["ok"], msg=result["problems"])
        built = self._build()
        self.assertEqual(
            built.canonical["evidence_calls"][0]["call"]["provenance"]["web_sources"],
            [],
        )
        errors = self._validate_canonical(built)
        self.assertEqual(errors, [])

    def test_wrong_type_web_sources_string_still_fails_preflight(self):
        """Wrong type (string) should still be rejected."""
        evidence = self.candidate["evidence_calls"][0]
        evidence["call"]["web_sources"] = "not a list"
        result = self._preflight()
        self.assertTrue(result["problems"])  # best-effort since #511: reported, not blocking
        codes = {problem["code"] for problem in result["problems"]}
        self.assertTrue(
            any("web_sources_not_list" in code for code in codes),
            msg=f"Expected web_sources_not_list in {codes}",
        )
        with self.assertRaises(SemanticCandidateError) as raised:
            self._build()
        self.assertIn(
            "semantic_web_sources_list",
            {issue.code for issue in raised.exception.issues},
        )

    def test_wrong_type_web_sources_dict_still_fails_preflight(self):
        """Wrong type (dict) should still be rejected."""
        evidence = self.candidate["evidence_calls"][0]
        evidence["call"]["web_sources"] = {"url": "http://example.com"}
        result = self._preflight()
        self.assertTrue(result["problems"])  # best-effort since #511: reported, not blocking
        codes = {problem["code"] for problem in result["problems"]}
        self.assertTrue(
            any("web_sources_not_list" in code for code in codes),
            msg=f"Expected web_sources_not_list in {codes}",
        )
        with self.assertRaises(SemanticCandidateError) as raised:
            self._build()
        self.assertIn(
            "semantic_web_sources_list",
            {issue.code for issue in raised.exception.issues},
        )

    def test_wrong_type_web_sources_bool_still_fails_preflight(self):
        """Wrong type (bool) should still be rejected."""
        evidence = self.candidate["evidence_calls"][0]
        evidence["call"]["web_sources"] = True
        result = self._preflight()
        self.assertTrue(result["problems"])  # best-effort since #511: reported, not blocking
        codes = {problem["code"] for problem in result["problems"]}
        self.assertTrue(
            any("web_sources_not_list" in code for code in codes),
            msg=f"Expected web_sources_not_list in {codes}",
        )
        with self.assertRaises(SemanticCandidateError) as raised:
            self._build()
        self.assertIn(
            "semantic_web_sources_list",
            {issue.code for issue in raised.exception.issues},
        )

    def test_missing_url_source_ref_without_web_sources_still_fails(self):
        """Missing URL in source_refs when web_sources omitted should still fail."""
        evidence = self.candidate["evidence_calls"][0]
        evidence["call"].pop("web_sources", None)
        evidence["call"]["source_refs"] = [
            {"kind": "url", "value": "http://example.com"}
        ]
        result = self._preflight()
        self.assertTrue(result["problems"])  # best-effort since #511: reported, not blocking
        codes = {problem["code"] for problem in result["problems"]}
        self.assertTrue(
            any("web_sources_url_refs_mismatch" in code for code in codes),
            msg=f"Expected web_sources_url_refs_mismatch in {codes}",
        )
        self.assertTrue(
            any(
                "Make source_refs (url/link) match web_sources." == problem["fix"]
                for problem in result["problems"]
            ),
            msg=json.dumps(result["problems"], indent=1),
        )
        built = self._build()
        errors = self._validate_canonical(built)
        self.assertTrue(
            any("web_sources_url_refs_mismatch" in error for error in errors),
            msg=f"Expected web_sources_url_refs_mismatch in {errors}",
        )

    def test_invalid_published_at_is_rejected_with_web_source_guidance(self):
        """Malformed published_at should still fail with web-source guidance."""
        evidence = self.candidate["market_scout_report"]["tool_calls"][0]
        evidence["web_sources"][0]["published_at"] = "not-a-date"
        result = self._preflight()
        self.assertTrue(result["problems"])  # best-effort since #511: reported, not blocking
        codes = {problem["code"] for problem in result["problems"]}
        self.assertTrue(
            any("web_source_0_published_at" in code for code in codes),
            msg=f"Expected web_source_0_published_at in {codes}",
        )
        self.assertTrue(
            any(
                problem["fix"] == "Fix web_sources (published_at<=retrieved_at, url in source_refs)."
                for problem in result["problems"]
            ),
            msg=json.dumps(result["problems"], indent=1),
        )

    def test_empty_web_sources_with_source_refs_url_mismatch_fails(self):
        """Empty web_sources with source_refs still produces mismatch error."""
        evidence = self.candidate["evidence_calls"][0]
        evidence["call"]["web_sources"] = []
        evidence["call"]["source_refs"] = [
            {"kind": "url", "value": "http://example.com"}
        ]
        result = self._preflight()
        self.assertTrue(result["problems"])  # best-effort since #511: reported, not blocking
        codes = {problem["code"] for problem in result["problems"]}
        self.assertTrue(
            any("web_sources_url_refs_mismatch" in code for code in codes),
            msg=f"Expected web_sources_url_refs_mismatch in {codes}",
        )


class ScheduleContextIdentityParity(unittest.TestCase):
    """Regression tests for issue #416: preflight mirrors the runtime
    validator's (schedule_ledger.validate_schedule_context) present-but-
    wrong schedule_context checks for schema_version/task_id/platform_run_id
    (and status), while treating an ABSENT schema_version/task_id/status as
    acceptable -- the real builder
    (semantic_candidate._fill_schedule_context_mechanics) fills each of
    those from the active schedule contract, so only a PRESENT wrong value
    is ever a genuine refusal."""

    CONTRACT = {"enabled": True, **preflight_module.SCHEDULE_CONTRACT_FALLBACK}

    def setUp(self):
        self.context = {
            "schema_version": 2,
            "task_id": preflight_module.SCHEDULE_CONTRACT_FALLBACK["task_id"],
            "platform_run_id": None,
            "platform_run_id_status": "unavailable",
            "expected_slot": self.CONTRACT["anchor_at"],
            "started_at": self.CONTRACT["anchor_at"],
            "source_observed_at": self.CONTRACT["anchor_at"],
            "trigger": "scheduled",
            "intervention": "none",
        }

    def _preflight_codes(self, context, feedback_text=None):
        candidate = semantic_candidate()
        candidate["schedule_context"] = context
        result = preflight_module.preflight(
            json.dumps(candidate), feedback_text,
        )
        return {problem["code"] for problem in result["problems"]}

    def test_absent_schema_version_and_task_id_pass_preflight(self):
        context = dict(self.context)
        del context["schema_version"]
        del context["task_id"]

        codes = self._preflight_codes(context)

        self.assertNotIn("schedule_context_schema_version", codes)
        self.assertNotIn("schedule_context_task_id", codes)

    def test_wrong_task_id_fails_with_the_runtime_code(self):
        context = dict(self.context)
        context["task_id"] = "wrong-task-id"

        preflight_codes = self._preflight_codes(context)
        runtime_codes = validate_schedule_context(
            context, contract=self.CONTRACT,
        )

        self.assertIn("schedule_context_task_id", preflight_codes)
        self.assertIn("schedule_context_task_id", runtime_codes)

    def test_schema_version_1_with_null_run_id_fails_with_the_runtime_code(
        self,
    ):
        context = dict(self.context)
        context["schema_version"] = 1
        del context["platform_run_id_status"]

        preflight_codes = self._preflight_codes(context)
        runtime_codes = validate_schedule_context(
            context, contract=self.CONTRACT,
        )

        self.assertIn("schedule_context_platform_run_id", preflight_codes)
        self.assertIn("schedule_context_platform_run_id", runtime_codes)

    def test_feedback_schedule_contract_overrides_fallback(self):
        context = dict(self.context)
        context["task_id"] = "custom-task-id"
        feedback = {"schedule_contract": {
            "task_id": "custom-task-id",
            "anchor_at": self.CONTRACT["anchor_at"],
            "cadence_minutes": self.CONTRACT["cadence_minutes"],
            "grace_minutes": self.CONTRACT["grace_minutes"],
        }}

        codes = self._preflight_codes(context, json.dumps(feedback))

        self.assertNotIn("schedule_context_task_id", codes)

    def test_fallback_grace_minutes_matches_schedule_json(self):
        self.assertEqual(
            preflight_module.SCHEDULE_CONTRACT_FALLBACK["grace_minutes"], 30,
        )



class StrictCoreBlockingTests(unittest.TestCase):
    """#511: only strict-core problems may stop the host from staging."""

    def _accepted(self):
        return _valid_candidate(), None

    def test_focused_work_is_explicitly_unverified_not_legacy_refused(self):
        result = preflight_module.preflight(json.dumps({
            "semantic_input_schema_version": 1,
            "host_work": {"result": "The host made partial progress."},
        }))
        self.assertIsNone(result["ok"])
        self.assertIn("Mac validation", result["validation_required"])
        self.assertEqual(result["problems"], [])

    def test_snapshot_container_can_be_derived_instead_of_restated(self):
        candidate, feedback = self._accepted()
        del candidate["snapshot"]

        result = preflight_module.preflight(json.dumps(candidate), feedback)

        self.assertTrue(result["ok"], result["problems"])

    def test_best_effort_problem_is_reported_but_not_blocking(self):
        candidate, feedback = self._accepted()
        candidate["research_agenda"] = {"candidates": "not-a-list"}

        result = preflight_module.preflight(json.dumps(candidate), feedback)

        self.assertTrue(result["problems"])
        self.assertFalse(any(p["blocking"] for p in result["problems"]))
        self.assertTrue(result["ok"])

    def test_strict_problem_blocks(self):
        candidate, feedback = self._accepted()
        candidate["evidence_calls"] = [
            row for row in candidate["evidence_calls"]
            if row.get("producer") != "account_orders"
        ]

        result = preflight_module.preflight(json.dumps(candidate), feedback)

        self.assertFalse(result["ok"])
        self.assertTrue(any(
            p["blocking"] and p["code"] == "evidence_producer_missing:account_orders"
            for p in result["problems"]
        ))


class RecentRefusalPreflightRegression(unittest.TestCase):
    def _result(self, candidate):
        return preflight_module.preflight(json.dumps(candidate))

    def test_selected_specialist_core_id_is_caught_before_submission(self):
        for stage_id in ("research_director", "decision"):
            with self.subTest(stage_id=stage_id):
                candidate = semantic_candidate()
                selected = next(row for row in candidate["research_agenda"]["candidates"] if row["selected"])
                selected["candidate_id"] = stage_id
                candidate["research"][0]["specialist_stage_id"] = stage_id
                result = self._result(candidate)
                self.assertFalse(result["ok"])
                self.assertTrue(any(
                    row["code"] == f"cognitive_plan:duplicate_job:{stage_id}"
                    and row["where"].endswith("/candidate_id")
                    for row in result["problems"]
                ), result["problems"])
                real, structural = _runtime_refusal_base_codes(candidate)
                self.assertFalse(structural)
                self.assertIn("cognitive_plan", real)

    def test_each_dense_learning_row_is_required_and_named(self):
        for stage_id in ("learning_audit", "meta_research", "self_improvement"):
            candidate = semantic_candidate()
            candidate["learning_stage_dispositions"] = [
                row for row in candidate["learning_stage_dispositions"]
                if row["stage_id"] != stage_id
            ]
            result = self._result(candidate)
            self.assertFalse(result["ok"])
            self.assertTrue(any(
                row["code"] == f"semantic_learning_disposition_missing:{stage_id}"
                for row in result["problems"]
            ), result["problems"])
            real, structural = _runtime_refusal_base_codes(candidate)
            self.assertTrue(structural)
            self.assertIn("semantic_learning_disposition_missing", real)

    def test_empty_learning_rows_follow_the_existing_sparse_cutover(self):
        candidate = semantic_candidate()
        candidate["learning_stage_dispositions"] = []
        dense = self._result(candidate)
        self.assertFalse(dense["ok"])
        self.assertEqual(sum(row["code"].startswith("semantic_learning_disposition_missing:") for row in dense["problems"]), 3)
        candidate["as_of"] = "2026-11-04T01:00:00Z"
        candidate["snapshot"]["as_of"] = candidate["as_of"]
        sparse = self._result(candidate)
        self.assertFalse(any(row["code"].startswith("semantic_learning_disposition_missing:") for row in sparse["problems"]))
        self.assertFalse(any(issue.code == "semantic_learning_disposition_missing" for issue in probe_semantic_candidate(candidate, filename="cycle-semantic.semantic.json")))

    def test_no_change_cannot_claim_a_learning_artifact(self):
        candidate = semantic_candidate()
        candidate["learning_stage_dispositions"][0]["artifact_refs"] = ["lesson:synthetic"]
        result = self._result(candidate)
        self.assertFalse(result["ok"])
        self.assertTrue(any(row["code"] == "learning_disposition_artifact_invalid:0:forbidden_for_no_change" for row in result["problems"]))
        real, _ = _runtime_refusal_base_codes(candidate)
        self.assertIn("learning_disposition_artifact_invalid", real)

    def test_projection_pointer_aliases_are_reported_with_the_binding_path(self):
        candidate = semantic_candidate()
        saved = next(row for row in candidate["evidence_calls"] if row["producer"] == "saved_instructions")
        saved["projection"] = {"extractor": "json_pointer_v1", "bindings": [
            {"source_pointer": "/order_instructions", "target_pointer": "/order_instructions"},
        ]}
        result = self._result(candidate)
        self.assertFalse(result["ok"])
        self.assertTrue(any(
            row["code"].endswith(":binding:0:fields") and "/evidence_calls/" in row["where"]
            for row in result["problems"]
        ), result["problems"])
        real, structural = _runtime_refusal_base_codes(candidate)
        self.assertFalse(structural)
        self.assertIn("evidence_call_invalid", real)

    def test_flat_call_id_rows_name_the_required_nested_shape(self):
        candidate = attention_attested_semantic_candidate()
        candidate["evidence_calls"] = [{
            "producer": row["producer"], "call_id": "synthetic-read",
            "action": "read", "observed_at": candidate["as_of"], "result": {},
        } for row in candidate["evidence_calls"]]
        result = self._result(candidate)
        problems = [row for row in result["problems"]
                    if row["code"] == "semantic_tool_call_missing"]
        self.assertFalse(result["ok"])
        self.assertTrue(problems, result["problems"])
        self.assertIn("call_id is not tool_call_id", problems[0]["fix"])
        real, structural = _runtime_refusal_base_codes(candidate)
        self.assertTrue(structural)
        self.assertIn("semantic_tool_call_missing", real)

    def test_stale_schedule_slot_is_not_the_anchor(self):
        candidate = attention_attested_semantic_candidate()
        candidate["schedule_context"] = {
            "expected_slot": "2026-09-20T12:57:00Z",
            "started_at": "2026-11-01T07:54:00Z",
            "source_observed_at": "2026-11-01T07:55:00Z",
            "trigger": "scheduled", "intervention": "none",
        }
        result = self._result(candidate)
        self.assertFalse(result["ok"])
        mismatch = next(row for row in result["problems"]
                        if row["code"] == "schedule_context_expected_slot_mismatch")
        self.assertIn("not copied from anchor_at", mismatch["fix"])
        candidate["schedule_context"]["expected_slot"] = "2026-11-01T07:57:00Z"
        corrected = self._result(candidate)
        self.assertFalse(any(row["code"] == "schedule_context_expected_slot_mismatch"
                             for row in corrected["problems"]))

    def test_stage_dependency_check_matches_live_refusal_and_keeps_gaps_honest(self):
        candidate = attention_attested_semantic_candidate()
        candidate["stage_outputs"]["market_scout"]["status"] = "skipped"
        result = self._result(candidate)
        code = "cognitive_stage_completed_after_noncompleted_dependency:research_director:market_scout"
        self.assertFalse(result["ok"])
        self.assertTrue(any(row["code"] == code and row["blocking"]
                            for row in result["problems"]), result["problems"])
        real, structural = _runtime_refusal_base_codes(candidate)
        self.assertFalse(structural)
        self.assertIn("cognitive_stage_completed_after_noncompleted_dependency", real)
        candidate["stage_outputs"]["market_scout"].update(
            status="completed", evidence_status="partial",
            blockers=["Synthetic source gap"],
        )
        self.assertFalse(any(row["code"].startswith("cognitive_stage_completed")
                             for row in self._result(candidate)["problems"]))

    def test_compact_dependencies_and_unselected_outputs_follow_builder(self):
        candidate = attention_attested_semantic_candidate()
        candidate["as_of"] = candidate["snapshot"]["as_of"] = "2026-11-04T12:00:00Z"
        candidate["stage_status"] = [
            {"stage_id": stage, "status": row["status"], "summary": "Synthetic pass",
             "evidence": [], "blockers": [], "confidence": None}
            for stage, row in candidate.pop("stage_outputs").items()
        ]
        next(row for row in candidate["stage_status"]
             if row["stage_id"] == "market_scout")["status"] = "skipped"
        result = self._result(candidate)
        self.assertTrue(any(row["code"].endswith(":research_director:market_scout")
                            and row["blocking"] for row in result["problems"]))
        candidate = attention_attested_semantic_candidate()
        candidate["stage_outputs"]["not-selected"] = {"status": "blocked"}
        self.assertFalse(any(row["code"].startswith("cognitive_stage_completed")
                             for row in self._result(candidate)["problems"]))

    def test_dependency_contract_is_the_production_graph(self):
        from .semantic_candidate import CORE_STAGE_GRAPH, host_preflight

        expected = {stage: list(deps) for stage, _phase, deps in CORE_STAGE_GRAPH}
        self.assertEqual(preflight_module.CORE_STAGE_DEPENDENCIES, expected)
        candidate = attention_attested_semantic_candidate()
        candidate["stage_outputs"]["decision"]["status"] = "skipped"
        result = self._result(candidate)
        self.assertTrue(any(row["code"].endswith(":learning_audit:decision")
                            for row in result["problems"]))
        contract = host_preflight(candidate["as_of"])
        fallback = {**expected, "evidence_arbitration": ["memory_retrieval"]}
        self.assertEqual(contract["stage_dependencies"], fallback)

        selected = attention_attested_semantic_candidate()
        built = build_semantic_candidate(selected, filename="cycle-selected.semantic.json")
        actual = {row["stage_id"]: row["depends_on"] for row in built.canonical["cognitive_stages"]}
        specialists = [row["stage_id"] for row in built.canonical["cognitive_stages"]
                       if row["phase"] == "specialist"]
        self.assertTrue(specialists)
        self.assertEqual(actual["evidence_arbitration"], specialists)
        for stage in specialists:
            self.assertEqual(actual[stage], contract["specialist_dependencies"])
        for stage in expected.keys() - {"evidence_arbitration"}:
            self.assertEqual(actual[stage], contract["stage_dependencies"][stage], stage)

        no_specialist = attention_attested_semantic_candidate()
        no_specialist["as_of"] = no_specialist["snapshot"]["as_of"] = "2026-11-04T12:00:00Z"
        no_specialist.pop("research_agenda")
        no_specialist["research"][0]["specialist_stage_id"] = "decision"
        built = build_semantic_candidate(no_specialist, filename="cycle-no-specialist.semantic.json")
        actual = {row["stage_id"]: row["depends_on"] for row in built.canonical["cognitive_stages"]}
        self.assertEqual(actual, host_preflight(no_specialist["as_of"])["stage_dependencies"])


if __name__ == "__main__":
    unittest.main()
