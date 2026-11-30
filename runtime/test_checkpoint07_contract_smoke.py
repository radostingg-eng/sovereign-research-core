"""Checkpoint 07 contract smoke for current-main regressions and exact artifacts.

This test deliberately distinguishes the original rejected manual1-retry7
archive from the separate v2fresh-retry7 accepted retry. It checks raw digests
and refusal-ledger identity without decoding or printing rejected payloads.
These are bounded contract/adoption checks, not a claim of historical replay
or scheduled production acceptance.
"""
import hashlib
import json
import unittest
from pathlib import Path

from .test_market_sessions import MarketSessionValidationTests
from .test_opportunity_ledger import OpportunityValidationTests
from .test_semantic_candidate import SemanticCandidateBuilderTests
from .test_semantic_patch import SemanticPatchTests
from .test_tool_provenance import ToolProvenanceTests


ROOT = Path(__file__).resolve().parents[1]
MANUAL1_RETRY7 = (
    "cycle-20260926T082200Z-syn05.semantic-"
    "ad60da8b2187d4a8dbfee3b91f584fdda4529f97b1fecc899b7dcdb41527dc44.json"
)
MANUAL1_RETRY7_SHA256 = (
    "ad60da8b2187d4a8dbfee3b91f584fdda4529f97b1fecc899b7dcdb41527dc44"
)
V2R115 = (
    "cycle-20260926T085726Z-syn06.semantic-"
    "31fd76c4c7a14e3e91b12a81b082eedb23d659baf9406697051a671e42ceb700.json"
)
V2R115_SHA256 = (
    "31fd76c4c7a14e3e91b12a81b082eedb23d659baf9406697051a671e42ceb700"
)

# These accepted retry outputs are intentionally distinct identities. The
# v2fresh retry7 output repairs retry4, not the original manual1 retry7 archive.
ACCEPTED_RETRIES = (
    {
        "canonical_name": "cycle-20260925T181622Z-syn04.json",
        "canonical_sha256": "d22662d4338b2a6d8cb25738ac4843649b74488a724d50aa5a0ceb1a79987615",
        "source_name": (
            "cycle-20260925T181622Z-syn04.semantic-"
            "073b7a87f51706c0c596df9c91a894eafd6100215eeca70ef76d7d1bd6ebcd30.json"
        ),
        "source_sha256": "073b7a87f51706c0c596df9c91a894eafd6100215eeca70ef76d7d1bd6ebcd30",
        "corrects_candidate_id": (
            "cycle-20260925T181622Z-syn03.semantic.json@sha256:"
            "a277e2bbb30aa87241bbee8cd548ef2db2b295079c2eff33a53232a3bfd7d686"
        ),
    },
    {
        "canonical_name": "cycle-20260926T085726Z-syn07.json",
        "canonical_sha256": "e7437bf1a3b490eb07022f8e580dd2f5cb713b51d2d420b972286dd5b9aafaba",
        "source_name": (
            "cycle-20260926T085726Z-syn07.semantic-"
            "74ea5faeb35f60de1f8da3770b9cf7454fd2ab58a725496fcb4fb38679827e42.json"
        ),
        "source_sha256": "74ea5faeb35f60de1f8da3770b9cf7454fd2ab58a725496fcb4fb38679827e42",
        "corrects_candidate_id": (
            "cycle-20260926T085726Z-syn06.semantic.json@sha256:"
            "31fd76c4c7a14e3e91b12a81b082eedb23d659baf9406697051a671e42ceb700"
        ),
    },
)


class Checkpoint07ContractSmokeTests(unittest.TestCase):
    def test_duplicate_json_keys_remain_blocking(self):
        SemanticPatchTests().test_unparseable_or_duplicate_key_base_is_not_repaired()

    def test_indexed_array_guards_remain_blocking(self):
        SemanticPatchTests().test_array_guards_detect_reordered_or_changed_items()

    def test_opportunity_identity_remains_bound(self):
        OpportunityValidationTests().test_exact_identity_cannot_hide_behind_another_id()

    def test_evidence_provenance_remains_strict(self):
        ToolProvenanceTests().test_host_summary_requires_prose_and_stable_locator()

    def test_unsupported_market_shape_remains_refused(self):
        MarketSessionValidationTests().test_both_regions_and_source_evidence_are_required()

    def test_unfinalized_carry_forward_remains_refused(self):
        SemanticCandidateBuilderTests().test_carry_from_unfinalized_cycle_is_refused()

    def test_forbidden_carry_forward_remains_refused(self):
        SemanticCandidateBuilderTests().test_forbidden_carry_field_is_refused()

    def test_manual1_retry7_rejected_archive_is_exact_and_still_refused(self):
        self._assert_rejected_archive(MANUAL1_RETRY7, MANUAL1_RETRY7_SHA256)

    def test_v2r115_rejected_archive_is_exact_and_still_refused(self):
        self._assert_rejected_archive(V2R115, V2R115_SHA256)

    def _assert_rejected_archive(self, filename, expected_sha256):
        rejected_dir = ROOT / "host_staging" / "rejected"
        archive = rejected_dir / filename
        self.assertTrue(archive.is_file(), filename)
        self.assertEqual(
            hashlib.sha256(archive.read_bytes()).hexdigest(),
            expected_sha256,
            filename,
        )

        ledger = rejected_dir / "REJECTIONS.jsonl"
        self.assertTrue(ledger.is_file(), ledger)
        rows = [
            json.loads(line)
            for line in ledger.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        matching = [
            row for row in rows
            if row.get("archive") == filename
            and row.get("sha256") == expected_sha256
        ]
        self.assertTrue(matching, f"missing refusal-ledger binding: {filename}")
        self.assertTrue(
            any(row.get("candidate_id") and row.get("erased") is not True
                for row in matching),
            f"archive is not retained as a usable refusal record: {filename}",
        )

    def test_v2fresh_retry7_adoption_is_not_misidentified_as_manual1_retry7(self):
        self._assert_accepted_retry(ACCEPTED_RETRIES[0])
        self.assertNotEqual(
            ACCEPTED_RETRIES[0]["corrects_candidate_id"],
            f"cycle-20260926T082200Z-syn05.semantic.json@sha256:{MANUAL1_RETRY7_SHA256}",
        )

    def test_v2r115_retry1_adoption_is_bound_to_exact_rejected_source(self):
        self._assert_accepted_retry(ACCEPTED_RETRIES[1])
        self.assertEqual(
            ACCEPTED_RETRIES[1]["corrects_candidate_id"],
            f"cycle-20260926T085726Z-syn06.semantic.json@sha256:{V2R115_SHA256}",
        )

    def _assert_accepted_retry(self, row):
        canonical = ROOT / "host_input" / row["canonical_name"]
        marker = ROOT / "host_input" / ".promoted" / f'{row["canonical_name"]}.sha256'
        source = ROOT / "host_staging" / "accepted_sources" / row["source_name"]
        metadata = source.with_suffix(source.suffix + ".build.json")

        self.assertTrue(canonical.is_file(), canonical.name)
        self.assertTrue(marker.is_file(), marker.name)
        self.assertTrue(source.is_file(), source.name)
        self.assertTrue(metadata.is_file(), metadata.name)

        # Only byte digests and builder metadata are inspected, never payload
        # contents or brokerage results.
        self.assertEqual(
            hashlib.sha256(canonical.read_bytes()).hexdigest(),
            row["canonical_sha256"],
        )
        self.assertEqual(
            marker.read_text(encoding="utf-8").strip(),
            row["canonical_sha256"],
        )
        self.assertEqual(
            hashlib.sha256(source.read_bytes()).hexdigest(),
            row["source_sha256"],
        )
        build = json.loads(metadata.read_text(encoding="utf-8"))
        self.assertEqual(build.get("source_sha256"), row["source_sha256"])
        self.assertEqual(build.get("canonical_sha256"), row["canonical_sha256"])
        self.assertEqual(build.get("canonical_filename"), row["canonical_name"])
        self.assertEqual(build.get("corrects_candidate_id"), row["corrects_candidate_id"])


if __name__ == "__main__":
    unittest.main()
