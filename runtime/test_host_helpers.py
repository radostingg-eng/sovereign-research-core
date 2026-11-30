"""Runs host_tools/js_helpers_test.mjs, the Node check for the STRICT-CORE
HELPERS the host pastes into its JavaScript code runtime (#416).

Opt-in: needs ``node`` on PATH and ``RUN_NODE_HELPER_TESTS=1`` so the normal
suite never depends on Node.
"""
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from runtime import research_agenda_cutover
from runtime.semantic_candidate import (
    HOST_PREFLIGHT_PATTERNS,
    SemanticCandidateError,
    _canonical_call,
    build_semantic_candidate,
    host_preflight,
)

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "host_tools" / "js_helpers_test.mjs"
HELPERS = ROOT / "host_tools" / "host_helpers.js"
CONTRACTS = ROOT / "runtime" / "fixtures" / "host_preflight" / "contracts.json"
EXAMPLE = ROOT / "schemas" / "host_semantic_v1.example.json"
FILENAME = "host_staging/cycle-20261028T105542Z-preflight.semantic.json"
# build_semantic_candidate fills these itself (schema version default,
# cycle_id from the filename, an empty snapshot); preflight still asks for
# them: the template carries the version, the write path needs the cycle id
# and the helpers strip snapshot fields only from an object.
BUILDER_FILLED = {"semantic_input_schema_version", "cycle_id", "snapshot"}


def _missing(candidate: dict) -> set[str]:
    try:
        build_semantic_candidate(candidate, filename=FILENAME)
    except SemanticCandidateError as error:
        return {
            issue.detail for issue in error.issues
            if issue.code == "semantic_top_level_missing"
        }
    return set()


def _at(as_of: str) -> dict:
    example = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    example["as_of"] = as_of
    if isinstance(example.get("snapshot"), dict):
        example["snapshot"].pop("as_of", None)
    return example


class HostPreflightContractTest(unittest.TestCase):
    """FEEDBACK next_candidate_template.preflight is admission's own rule
    set for the run, so the host's pre-write check (preflight() in the
    STRICT-CORE HELPERS) and runtime/semantic_candidate.py cannot drift."""

    def test_canonical_call_regenerates_omitted_helper_capture_padding(self):
        for origin in ("host_attestation", "host_summary", "direct_connector_response"):
            with self.subTest(origin=origin):
                compact = {
                    "tool_call_id": "synthetic-read",
                    "kind": "external_search" if origin == "host_summary" else "connector_lookup",
                    "tool": "synthetic", "call": {"action": "read", "arguments": {}},
                    "result": "Synthetic summary" if origin == "host_summary" else {"source": "synthetic"},
                    "provenance": {
                        "capture": {"capture_origin": origin},
                        "observed_at": "2026-10-30T22:13:46Z",
                        "source_refs": [{"kind": "uri", "value": "synthetic://read"}],
                        "web_sources": [],
                    },
                }
                padded = json.loads(json.dumps(compact))
                padded["provenance"]["result_origin"] = (
                    "connector_response" if origin == "direct_connector_response" else origin
                )
                padded["provenance"]["capture"].update(
                    redactions=[], representation="canonical_response",
                    request_redactions=[], schema_version=1,
                )
                def canonical(value):
                    return _canonical_call(value, pointer="/source",
                                           pointer_map={}, canonical_pointer="/canonical")
                self.assertEqual(canonical(compact), canonical(padded))

    def test_top_level_is_what_admission_refuses_as_missing(self):
        for as_of in ("2026-10-29T13:04:12+00:00", "2026-10-30T01:00:00+00:00",
                      "2026-11-04T00:00:00+00:00"):
            contract = host_preflight(as_of)
            for key in set(contract["top_level"]) - BUILDER_FILLED:
                candidate = _at(as_of)
                candidate.pop(key, None)
                self.assertEqual(_missing(candidate), {key}, (as_of, key))
                if key in contract["full_review_only"]:
                    candidate["host_work"] = {
                        "focus": "x", "evidence": ["stage:portfolio"]}
                    self.assertNotIn(key, _missing(candidate), (as_of, key))
            for key in ("market_scout_report", "research_agenda",
                        "learning_stage_dispositions"):
                if key not in contract["top_level"]:
                    candidate = _at(as_of)
                    candidate.pop(key, None)
                    self.assertEqual(_missing(candidate), set(), (as_of, key))

    def test_the_agenda_leaves_with_admissions_cutover_not_a_date_here(self):
        as_of = "2026-10-29T13:04:12+00:00"
        self.assertIn("research_agenda", host_preflight(as_of)["top_level"])
        with patch.object(
            research_agenda_cutover, "RESEARCH_AGENDA_OPTIONAL_EFFECTIVE_AT",
            "2026-10-29T00:00:00Z",
        ):
            contract = host_preflight(as_of)
            candidate = _at(as_of)
            del candidate["research_agenda"]
            self.assertEqual(_missing(candidate), set())
        self.assertNotIn("research_agenda", contract["top_level"])
        self.assertNotIn("research_agenda", contract["full_review_only"])

    def test_the_js_fixture_is_the_contract(self):
        for key, contract in json.loads(CONTRACTS.read_text()).items():
            as_of, _, mode = key.partition(" ")
            self.assertEqual(
                contract,
                host_preflight(as_of, compact_stage_status=bool(mode)), key)

    def test_the_as_of_pattern_is_the_helpers_time_check(self):
        helper_z = re.search(r",Z=/(.*?)/,\n", HELPERS.read_text()).group(1)
        self.assertEqual(HOST_PREFLIGHT_PATTERNS["as_of"], helper_z)

    def test_the_refresh_publishes_the_contract_for_its_time(self):
        """run_host_cycle writes FEEDBACK with the contract derived for the
        time it runs: research_agenda is required before admission's
        2026-10-30 cutover and not after it."""
        from runtime import run_host_cycle

        def template(root: Path, now: datetime) -> dict:
            class Frozen(datetime):
                @classmethod
                def now(cls, tz=None):
                    return now if tz is None else now.astimezone(tz)

            with patch.object(run_host_cycle, "datetime", Frozen), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(run_host_cycle.main([
                    "--input-dir", str(root / "host_input"),
                    "--journal", str(root / "audit" / "host-cycle.jsonl"),
                    "--refresh-feedback-only",
                ]), 0)
            feedback = json.loads(
                (root / "host_input" / "FEEDBACK.json").read_text())
            return feedback["next_candidate_template"]

        with tempfile.TemporaryDirectory(prefix="host-preflight-") as name:
            root = Path(name)
            (root / "host_input").mkdir()
            (root / "audit").mkdir()
            before_at = datetime(2026, 10, 29, 13, tzinfo=timezone.utc)
            after_at = datetime(2026, 10, 30, 1, tzinfo=timezone.utc)
            before = template(root, before_at)
            after = template(root, after_at)
        self.assertEqual(
            before["preflight"], host_preflight(before_at.isoformat()))
        self.assertIn("research_agenda", before["preflight"]["top_level"])
        self.assertEqual(
            after["preflight"], host_preflight(after_at.isoformat()))
        self.assertNotIn("research_agenda", after["preflight"]["top_level"])
        self.assertIn("preflight(candidate,FEEDBACK)", before["instructions"])


@unittest.skipUnless(
    shutil.which("node") and os.environ.get("RUN_NODE_HELPER_TESTS") == "1",
    "set RUN_NODE_HELPER_TESTS=1 with node on PATH",
)
class HostHelpersNodeTest(unittest.TestCase):
    def test_helpers_rebuild_accepted_sources_and_reject_bad_input(self):
        run = subprocess.run(
            [shutil.which("node"), str(SCRIPT)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("ALL PASS", run.stdout)
        self.assertNotIn("FAIL ", run.stdout)


if __name__ == "__main__":
    unittest.main()
