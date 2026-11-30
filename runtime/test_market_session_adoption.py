"""Real session admission and execution in an isolated synthetic profile."""
from copy import deepcopy
from datetime import datetime, timedelta
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from .accepted_inputs import finalized_cycle_ids
from .audit_store import AuditJournal
from .run_host_cycle import run_one
from .market_sessions import MAX_OBSERVATION_SKEW_SECONDS
from .semantic_candidate import (
    SemanticCandidateError,
    build_semantic_candidate,
)
from .staged_intake import process_staging
from . import test_semantic_candidate as fixtures


class MarketSessionAdoptionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="session-adoption-")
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
        self.journal = AuditJournal(self.root / "audit" / "host-cycle.jsonl")

    def source(self):
        value = fixtures.semantic_candidate()
        value["cycle_id"] = "cycle-session-adoption"
        observed = datetime.fromisoformat(
            value["market_sessions"]["observed_at"].replace("Z", "+00:00"),
        )
        markets = {
            row["region"]: row
            for row in value["market_sessions"]["markets"]
        }
        for wrapper in value["evidence_calls"]:
            if wrapper["producer"] != "market_sessions":
                continue
            market = markets[wrapper["market_region"]]
            wrapper["call"]["result"] = {
                "is_open": market["is_open"],
                "next_open": (observed + timedelta(days=1)).isoformat(),
                "next_close": (
                    observed
                    + timedelta(hours=8 if market["is_open"] else 32)
                ).isoformat(),
            }
            market["next_open"] = wrapper["call"]["result"]["next_open"]
            market["next_close"] = wrapper["call"]["result"]["next_close"]
        return value

    def admit(self, source):
        path = self.staging / "cycle-session-adoption.semantic.json"
        path.write_text(
            json.dumps(source, indent=2) + "\n",
            encoding="utf-8",
        )
        return process_staging(
            self.staging,
            self.inputs,
            records=self.journal.read(),
        )

    def test_regional_sources_preserve_identity_and_time_through_real_execution(self):
        source = self.source()
        original = deepcopy(source)
        expected = {
            row["market_region"]: deepcopy(row["call"])
            for row in source["evidence_calls"]
            if row["producer"] == "market_sessions"
        }
        promoted, refused = self.admit(source)
        self.assertEqual(refused, [])
        self.assertEqual(promoted, ["cycle-session-adoption.json"])
        self.assertEqual(source, original)
        path = self.inputs / promoted[0]
        canonical = json.loads(path.read_text())
        self.assertEqual(
            canonical["market_sessions"]["observed_at"],
            source["market_sessions"]["observed_at"],
        )
        for market in canonical["market_sessions"]["markets"]:
            raw = expected[market["region"]]
            for field in ("is_open", "next_open", "next_close"):
                self.assertEqual(market[field], raw["result"][field])
            call = next(
                row["call"]
                for row in canonical["evidence_calls"]
                if row["call"]["tool_call_id"] == raw["tool_call_id"]
            )
            self.assertEqual(call["provenance"]["observed_at"], raw["observed_at"])
            self.assertEqual(call["result"], raw["result"])
            self.assertEqual(call["tool"], raw["tool"])
            self.assertEqual(call["call"]["action"], raw["action"])
        with patch("runtime.integrity.AUDIT_DIR", self.root / "audit"):
            receipt = run_one(
                path,
                self.journal,
                executor_origin="local_primary",
            )
        self.assertEqual(receipt["status"], "completed")
        self.assertIn(
            source["cycle_id"],
            finalized_cycle_ids(self.journal.read()),
        )
        self.assertTrue(self.journal.validate()["valid"])

    def test_stale_regional_source_is_dropped_never_fed_to_the_cycle(self):
        # Market-session evidence is best-effort (2026-10-14): the stale
        # regional call is dropped with a warning instead of refusing the
        # cycle, and its stale clock never reaches the executed candidate.
        source = self.source()
        wrapper = next(
            row
            for row in source["evidence_calls"]
            if row["producer"] == "market_sessions"
        )
        index = source["evidence_calls"].index(wrapper)
        stale_id = wrapper["call"]["tool_call_id"]
        observed = datetime.fromisoformat(
            wrapper["call"]["observed_at"].replace("Z", "+00:00"),
        )
        wrapper["call"]["observed_at"] = (
            observed
            + timedelta(seconds=MAX_OBSERVATION_SKEW_SECONDS + 1)
        ).isoformat()
        original = deepcopy(source)
        promoted, refused = self.admit(source)
        self.assertEqual(refused, [])
        self.assertEqual(promoted, ["cycle-session-adoption.json"])
        self.assertEqual(source, original)
        path = self.inputs / promoted[0]
        canonical = json.loads(path.read_text())
        self.assertNotIn(
            stale_id,
            [row["call"]["tool_call_id"] for row in canonical["evidence_calls"]],
        )
        self.assertIn(
            "semantic_best_effort_dropped:"
            "semantic_market_session_evidence_time_mismatch|"
            f"/evidence_calls/{index}/call/observed_at",
            canonical["staging_admission"]["quality_warnings"],
        )
        with patch("runtime.integrity.AUDIT_DIR", self.root / "audit"):
            receipt = run_one(
                path,
                self.journal,
                executor_origin="local_primary",
            )
        self.assertEqual(receipt["status"], "completed")
        self.assertIn(
            source["cycle_id"],
            finalized_cycle_ids(self.journal.read()),
        )

    def test_existing_skew_boundary_is_accepted_and_one_second_beyond_is_refused(self):
        for offset, allowed in (
            (MAX_OBSERVATION_SKEW_SECONDS, True),
            (MAX_OBSERVATION_SKEW_SECONDS + 1, False),
        ):
            with self.subTest(offset=offset):
                source = self.source()
                wrapper = next(
                    row
                    for row in source["evidence_calls"]
                    if row["producer"] == "market_sessions"
                )
                observed = datetime.fromisoformat(
                    wrapper["call"]["observed_at"].replace("Z", "+00:00"),
                )
                wrapper["call"]["observed_at"] = (
                    observed + timedelta(seconds=offset)
                ).isoformat()
                if allowed:
                    result = build_semantic_candidate(
                        source,
                        filename="cycle-boundary.semantic.json",
                    )
                    self.assertEqual(
                        result.canonical["cycle_id"],
                        source["cycle_id"],
                    )
                else:
                    with self.assertRaises(SemanticCandidateError):
                        build_semantic_candidate(
                            source,
                            filename="cycle-boundary.semantic.json",
                        )


if __name__ == "__main__":
    unittest.main()
