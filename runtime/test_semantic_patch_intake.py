import hashlib
import json
import re
import tempfile
import unittest
from pathlib import Path

from .host_input_validator import decode_json
from .staged_intake import (
    StagingIntakeInfrastructureError,
    process_staging,
)
from .test_semantic_candidate import attested_semantic_candidate


class SemanticPatchIntakeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.staging = self.root / "host_staging"
        self.inputs = self.root / "host_input"
        self.staging.mkdir()
        self.inputs.mkdir()
        (self.inputs / ".promotion_policy.json").write_text(
            json.dumps({"schema_version": 1, "legacy_files": []}),
            encoding="utf-8",
        )

    def _refused_base(self):
        value = attested_semantic_candidate()
        observations = value["stage_outputs"]["adversarial"].pop(
            "status"
        )
        path = self.staging / "cycle-semantic.semantic.json"
        path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
        promoted, refused = process_staging(
            self.staging, self.inputs, records=[]
        )
        self.assertEqual(promoted, [])
        self.assertEqual(len(refused), 1)
        return refused[0], observations

    def _patch(self, refusal, observations):
        patch = {
            "schema_version": 1,
            "base_candidate_id": refusal["candidate_id"],
            "output_filename": "cycle-semantic-fixed.semantic.json",
            "operations": [{
                "op": "add",
                "path": "/stage_outputs/adversarial/status",
                "value": observations,
                "array_guards": [],
            }],
        }
        path = self.staging / "cycle-semantic-fix.semantic-patch.json"
        path.write_text(json.dumps(patch, indent=2), encoding="utf-8")
        return path

    def _refused_base_with_slot(self, expected_slot):
        value = attested_semantic_candidate()
        value["cycle_id"] = "cycle-v120"
        value["schedule_context"] = {
            "schema_version": 1,
            "task_id": "Sovereign Research IBKR hourly v2",
            "platform_run_id": value["cycle_id"],
            "expected_slot": expected_slot,
            "started_at": expected_slot,
            "source_observed_at": expected_slot,
            "trigger": "scheduled",
            "intervention": "none",
        }
        value["stage_outputs"]["adversarial"].pop("status")
        path = self.staging / "cycle-v120.semantic.json"
        path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
        promoted, refused = process_staging(
            self.staging, self.inputs, records=[]
        )
        self.assertEqual(promoted, [])
        self.assertEqual(len(refused), 1)
        return refused[0]

    def test_erased_invalid_patch_scopes_to_base_slot_and_marks_not_retained(
        self,
    ):
        """v2r122-style bug: a patch refused before materialization (bytes
        erased) must scope repair to the base candidate's own slot and tell
        the host its failed patch bytes are gone but not required."""
        refusal = self._refused_base_with_slot("2026-09-26T16:57:00+00:00")
        patch = {
            "schema_version": 2,
            "base_candidate_id": refusal["candidate_id"],
            "output_filename": "not a safe filename",
            "operations": [],
        }
        path = self.staging / "cycle-v122.semantic-patch.json"
        path.write_text(json.dumps(patch), encoding="utf-8")

        promoted, refused = process_staging(
            self.staging, self.inputs, records=[]
        )

        self.assertEqual(promoted, [])
        self.assertTrue(refused[0]["erased"])
        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text()
        )
        contract = feedback["retry_contract"]
        self.assertEqual(
            contract["refused_slot"], "2026-09-26T16:57:00+00:00",
        )
        self.assertIn("Same-slot only", contract["instruction"])
        self.assertIn(
            "retry_contract.refused_slot (2026-09-26T16:57:00+00:00)",
            contract["instruction"],
        )
        self.assertFalse(contract["failed_patch_retained"])
        self.assertNotIn("failed_patch_path", contract)
        self.assertIn(
            "refused patch bytes are not retained", contract["instruction"],
        )
        self.assertIn(
            "author a new patch against refused_source",
            contract["instruction"],
        )

    def test_retry_contract_precedes_large_history_after_write_and_refresh(
        self,
    ):
        refusal, _observations = self._refused_base()
        path = self.staging / "FEEDBACK.json"
        first = path.read_text(encoding="utf-8")
        self.assertLess(first.index('\n  "retry_contract":'), 1024)
        self.assertLess(
            first.index('\n  "retry_contract":'),
            first.index('\n  "refused":'),
        )
        previous = json.loads(first)
        retry = previous.pop("retry_contract")
        previous["refusal_recurrence"] = {"large_history": "x" * 100000}
        previous["retry_contract"] = retry
        path.write_text(json.dumps(previous, indent=2), encoding="utf-8")

        process_staging(
            self.staging, self.inputs, records=[], refresh_feedback=True
        )

        refreshed_text = path.read_text(encoding="utf-8")
        self.assertLess(
            refreshed_text.index('\n  "retry_contract":'), 1024
        )
        self.assertLess(
            refreshed_text.index('\n  "retry_contract":'),
            refreshed_text.index('\n  "refusal_recurrence":'),
        )
        refreshed = json.loads(refreshed_text)
        self.assertEqual(
            refreshed["retry_contract"]["corrects_candidate_id"],
            refusal["candidate_id"],
        )
        # Refresh recomputes the bounded recurrence from the rejection
        # ledger instead of republishing whatever history it found.
        self.assertNotIn("large_history", refreshed["refusal_recurrence"])
        self.assertIn("counts_by_code", refreshed["refusal_recurrence"])
        self.assertLess(len(refreshed_text), 100000)
        self.assertIn("Read retry_contract", refreshed["read_this_first"])

    def test_string_web_source_is_dropped_with_a_warning_not_refused(self):
        # Best-effort since 2026-10-14: a malformed research web source is
        # dropped and named in the staging warnings; the cycle promotes.
        value = attested_semantic_candidate()
        value["research"][0]["tool_calls"][0]["web_sources"] = [
            "https://example.invalid/research"
        ]
        path = self.staging / "cycle-semantic.semantic.json"
        path.write_bytes((json.dumps(value, indent=2) + "\n").encode())

        promoted, refused = process_staging(
            self.staging, self.inputs, records=[]
        )

        self.assertEqual(refused, [])
        self.assertEqual(promoted, ["cycle-semantic.json"])
        canonical = json.loads(
            (self.inputs / "cycle-semantic.json").read_text()
        )
        call = canonical["research"][0]["tool_calls"][0]
        self.assertEqual(call["provenance"]["web_sources"], [])
        warning = (
            "semantic_best_effort_dropped:semantic_web_source_object|"
            "/research/0/tool_calls/0/web_sources/0"
        )
        self.assertIn(
            warning, canonical["staging_admission"]["quality_warnings"],
        )
        feedback = json.loads((self.staging / "FEEDBACK.json").read_text())
        self.assertIn(
            warning,
            feedback["staging_intake"]["promoted_with_warnings"][0][
                "quality_warnings"
            ],
        )

    def test_selected_specialist_without_output_requires_real_host_stage(
        self,
    ):
        value = attested_semantic_candidate()
        selected = next(
            row["candidate_id"]
            for row in value["research_agenda"]["candidates"]
            if row.get("selected") is True
        )
        value["stage_outputs"].pop(selected)
        source = (json.dumps(value, indent=2) + "\n").encode()
        (self.staging / "cycle-semantic.semantic.json").write_bytes(source)

        promoted, refused = process_staging(
            self.staging, self.inputs, records=[]
        )

        self.assertEqual(promoted, [])
        self.assertEqual(len(refused), 1)
        self.assertIn(
            f"semantic_stage_output_missing|/stage_outputs/{selected}|",
            refused[0]["reason"],
        )
        self.assertEqual(
            (self.staging / "rejected" / refused[0]["archive"]).read_bytes(),
            source,
        )
        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text()
        )
        self.assertEqual(
            feedback["retry_contract"]["targets"][0]["json_pointer"],
            f"/stage_outputs/{selected}",
        )
        fix = feedback["refused"][0]["what_to_fix"][0]["fix"]
        self.assertIn("observations", fix)
        self.assertIn("Do not invent", fix)

    def test_v2_patch_with_empty_lexical_edits_promotes(self):
        # Shape the host actually staged for v2r91/v2r92/v2r95 (#417).
        refusal, observations = self._refused_base()
        raw_patch = self._patch(refusal, observations)
        patch = json.loads(raw_patch.read_text(encoding="utf-8"))
        patch = {
            "schema_version": 2,
            "base_candidate_id": patch["base_candidate_id"],
            "output_filename": patch["output_filename"],
            "lexical_edits": [],
            "operations": patch["operations"],
        }
        raw_patch.write_text(json.dumps(patch, indent=2), encoding="utf-8")

        promoted, refused = process_staging(
            self.staging, self.inputs, records=[]
        )

        self.assertEqual(refused, [])
        self.assertEqual(promoted, ["cycle-semantic-fixed.json"])

    def test_retry_contract_leads_with_patch_not_full_rewrite(self):
        self._refused_base()
        contract = json.loads(
            (self.staging / "FEEDBACK.json").read_text()
        )["retry_contract"]
        self.assertIn("semantic_patch", contract)
        self.assertNotIn(
            "lexical_edits_if_malformed", contract["semantic_patch"]
        )
        self.assertTrue(contract["instruction"].startswith(
            "Preferred: stage only a small v2 semantic patch"
        ))
        self.assertIn("Omit lexical_edits unless", contract["instruction"])
        self.assertEqual(
            contract["semantic_patch"]["operations"],
            ["add", "replace", "remove"],
        )
        self.assertEqual(
            contract["semantic_patch"]["allowed_operation_kinds"],
            ["add", "replace", "remove"],
        )
        self.assertIn(
            "array of objects matching example_path",
            contract["semantic_patch"]["operations_shape"],
        )
        self.assertIn(
            "each object's op must be in allowed_operation_kinds",
            contract["semantic_patch"]["operations_shape"],
        )
        example = json.loads(
            (Path(__file__).resolve().parents[1]
             / "schemas/host_semantic_patch_v2.example.json").read_text()
        )
        self.assertNotIn("lexical_edits", example)

    def test_schema_header_correction_uses_full_source_and_preserves_lineage(self):
        value = attested_semantic_candidate()
        value["semantic_input_schema_version"] = 4
        value["schedule_context"] = {
            "schema_version": 1,
            "task_id": "Sovereign Research IBKR hourly v2",
            "platform_run_id": value["cycle_id"],
            "expected_slot": value["as_of"],
            "started_at": value["as_of"],
            "source_observed_at": value["as_of"],
            "trigger": "scheduled",
            "intervention": "none",
        }
        source = (json.dumps(value, indent=2) + "\n").encode()
        (self.staging / "cycle-semantic.semantic.json").write_bytes(source)

        promoted, refused = process_staging(
            self.staging, self.inputs, records=[]
        )

        self.assertEqual(promoted, [])
        self.assertEqual(len(refused), 1)
        self.assertIn("semantic_schema_version", refused[0]["reason"])
        archive = self.staging / "rejected" / refused[0]["archive"]
        self.assertEqual(archive.read_bytes(), source)
        feedback = json.loads((self.staging / "FEEDBACK.json").read_text())
        contract = feedback["retry_contract"]
        self.assertNotIn("semantic_patch", contract)
        self.assertFalse(contract["refused_source"]["semantic_patch_supported"])
        self.assertEqual(
            contract["refused_source"]["sha256"],
            hashlib.sha256(source).hexdigest(),
        )
        self.assertEqual(
            contract["corrects_candidate_id"], refused[0]["candidate_id"]
        )
        self.assertIn("/semantic_input_schema_version", contract["must_change_paths"])
        self.assertIn("complete semantic source", contract["instruction"])
        self.assertIn("schema version 1", contract["instruction"])
        self.assertNotIn("Preferred: stage only", contract["instruction"])
        self.assertIn("Same-slot only", contract["instruction"])

        corrected = decode_json(source.decode())
        corrected["semantic_input_schema_version"] = 1
        corrected["corrects_candidate_id"] = contract["corrects_candidate_id"]
        (self.staging / "cycle-semantic-fixed.semantic.json").write_text(
            json.dumps(corrected, indent=2) + "\n", encoding="utf-8"
        )
        promoted, refused = process_staging(
            self.staging, self.inputs, records=[]
        )
        self.assertEqual(refused, [])
        self.assertEqual(promoted, ["cycle-semantic-fixed.json"])
        self.assertEqual(archive.read_bytes(), source)
        accepted = [
            path for path in (self.staging / "accepted_sources").glob(
                "cycle-semantic-fixed.semantic-*.json"
            ) if not path.name.endswith(".build.json")
        ]
        self.assertEqual(len(accepted), 1)
        self.assertEqual(decode_json(accepted[0].read_text()), corrected)
        self.assertEqual(
            decode_json((self.inputs / promoted[0]).read_text())[
                "corrects_candidate_id"
            ],
            contract["corrects_candidate_id"],
        )

    def test_erased_schema_patch_does_not_recommend_another_impossible_patch(self):
        value = attested_semantic_candidate()
        value["semantic_input_schema_version"] = 4
        (self.staging / "cycle-semantic.semantic.json").write_text(
            json.dumps(value, indent=2) + "\n", encoding="utf-8"
        )
        _, refused = process_staging(self.staging, self.inputs, records=[])
        source_refusal = refused[0]
        patch_path = self._patch(source_refusal, [])
        patch = json.loads(patch_path.read_text())
        patch["operations"] = [{
            "op": "replace", "path": "/semantic_input_schema_version",
            "expected": 4, "value": 1, "array_guards": [],
        }]
        patch_path.write_text(json.dumps(patch), encoding="utf-8")

        promoted, refused = process_staging(self.staging, self.inputs, records=[])

        self.assertEqual(promoted, [])
        self.assertIn("base_schema", refused[0]["reason"])
        contract = json.loads(
            (self.staging / "FEEDBACK.json").read_text()
        )["retry_contract"]
        self.assertNotIn("semantic_patch", contract)
        self.assertFalse(contract["failed_patch_retained"])
        self.assertEqual(
            contract["corrects_candidate_id"], source_refusal["candidate_id"]
        )
        self.assertIn("complete semantic source", contract["instruction"])
        self.assertNotIn("author a new patch", contract["instruction"])

    def test_omitted_header_on_refused_source_also_requires_full_copy(self):
        value = attested_semantic_candidate()
        value.pop("semantic_input_schema_version")
        value["stage_outputs"]["adversarial"].pop("status")
        (self.staging / "cycle-semantic.semantic.json").write_text(
            json.dumps(value, indent=2) + "\n", encoding="utf-8"
        )

        promoted, refused = process_staging(self.staging, self.inputs, records=[])

        self.assertEqual(promoted, [])
        self.assertIn("semantic_stage_field_missing", refused[0]["reason"])
        contract = json.loads(
            (self.staging / "FEEDBACK.json").read_text()
        )["retry_contract"]
        self.assertNotIn("semantic_patch", contract)
        self.assertIn("complete semantic source", contract["instruction"])
        self.assertIn("schema version 1", contract["instruction"])

    def test_accepted_source_is_full_and_patch_provenance_is_separate(self):
        refusal, observations = self._refused_base()
        raw_patch = self._patch(refusal, observations)
        patch_sha = hashlib.sha256(raw_patch.read_bytes()).hexdigest()

        promoted, refused = process_staging(
            self.staging, self.inputs, records=[]
        )

        self.assertEqual(refused, [])
        self.assertEqual(promoted, ["cycle-semantic-fixed.json"])
        accepted = list(
            (self.staging / "accepted_sources").glob(
                "cycle-semantic-fixed.semantic-*.json"
            )
        )
        accepted = [
            path for path in accepted
            if not path.name.endswith(".build.json")
        ]
        self.assertEqual(len(accepted), 1)
        full = decode_json(accepted[0].read_text(encoding="utf-8"))
        self.assertEqual(full["corrects_candidate_id"], refusal["candidate_id"])
        self.assertEqual(
            full["stage_outputs"]["adversarial"]["status"],
            observations,
        )
        self.assertIn("evidence_calls", full)
        self.assertNotIn("operations", full)
        metadata = json.loads(
            accepted[0].with_suffix(".json.build.json").read_text()
        )
        proof = metadata["patch_provenance"]
        self.assertEqual(proof["sha256"], patch_sha)
        self.assertEqual(proof["base_candidate_id"], refusal["candidate_id"])
        archived = self.staging / proof["archive"]
        self.assertTrue(archived.is_file())
        self.assertFalse(raw_patch.exists())

    def test_downstream_refusal_archives_full_materialized_source(self):
        refusal, _observations = self._refused_base()
        raw_patch = self._patch(refusal, "not-a-list")
        patch_sha = hashlib.sha256(raw_patch.read_bytes()).hexdigest()

        promoted, refused = process_staging(
            self.staging, self.inputs, records=[]
        )

        self.assertEqual(promoted, [])
        self.assertEqual(len(refused), 1)
        self.assertEqual(
            refused[0]["input"], "cycle-semantic-fixed.semantic.json"
        )
        # The patched-in stage status is not a valid status (strict).
        self.assertIn(
            "cognitive_stage_status_invalid", refused[0]["reason"]
        )
        ledger = [
            json.loads(line) for line in (
                self.staging / "rejected" / "REJECTIONS.jsonl"
            ).read_text().splitlines()
        ]
        event = ledger[-1]
        full_archive = self.staging / "rejected" / event["archive"]
        self.assertEqual(
            event["candidate_id"],
            f"cycle-semantic-fixed.semantic.json@sha256:{event['sha256']}",
        )
        self.assertEqual(
            hashlib.sha256(full_archive.read_bytes()).hexdigest(),
            event["sha256"],
        )
        self.assertEqual(
            decode_json(full_archive.read_text())["corrects_candidate_id"],
            refusal["candidate_id"],
        )
        proof = event["patch_provenance"]
        self.assertEqual(proof["sha256"], patch_sha)
        self.assertEqual(
            hashlib.sha256(
                (self.staging / proof["archive"]).read_bytes()
            ).hexdigest(),
            patch_sha,
        )
        self.assertFalse(raw_patch.exists())

    def test_credential_in_patch_is_erased_without_temp_or_archive(self):
        refusal, _observations = self._refused_base()
        raw_patch = self._patch(
            refusal, {"api_key": "test-secret-not-a-real-key"}
        )

        promoted, refused = process_staging(
            self.staging, self.inputs, records=[]
        )

        self.assertEqual(promoted, [])
        self.assertEqual(len(refused), 1)
        self.assertTrue(refused[0]["erased"])
        self.assertFalse(raw_patch.exists())
        self.assertEqual(
            list(self.staging.glob(".semantic-patch-*")), []
        )
        self.assertEqual(
            list((self.staging / "rejected").glob("*patch*.json")), []
        )
        self.assertFalse(
            (self.inputs / "cycle-semantic-fixed.json").exists()
        )
        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text()
        )
        explanation = feedback["refused"][0]["what_to_fix"][0]
        self.assertEqual(explanation["code"], "semantic_patch_invalid")
        self.assertIn("pre-image", explanation["fix"])
        self.assertNotIn("runtime defect", explanation["means"])

    def test_correction_after_erased_patch_skips_absent_archive(self):
        refusal, observations = self._refused_base()
        patch = self._patch(refusal, observations)
        document = json.loads(patch.read_text(encoding="utf-8"))
        document["operations"][0]["path"] = (
            "/stage_outputs/missing/observations"
        )
        patch.write_text(json.dumps(document), encoding="utf-8")
        promoted, erased = process_staging(
            self.staging, self.inputs, records=[]
        )
        self.assertEqual(promoted, [])
        self.assertTrue(erased[0]["erased"])
        ledger = [
            json.loads(line)
            for line in (
                self.staging / "rejected" / "REJECTIONS.jsonl"
            ).read_text(encoding="utf-8").splitlines()
        ]
        self.assertIsNone(ledger[-1]["archive"])

        corrected = attested_semantic_candidate()
        corrected["corrects_candidate_id"] = erased[0]["candidate_id"]
        path = self.staging / "cycle-after-erased.semantic.json"
        path.write_text(json.dumps(corrected), encoding="utf-8")

        promoted, refused = process_staging(
            self.staging, self.inputs, records=[]
        )

        self.assertEqual(refused, [])
        self.assertEqual(promoted, ["cycle-after-erased.json"])
        self.assertTrue((self.inputs / promoted[0]).is_file())
        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text(encoding="utf-8")
        )
        self.assertEqual(feedback["staging_intake"]["infrastructure_failures"], [])

    def test_missing_real_archive_is_still_infrastructure_failure(self):
        refusal, _observations = self._refused_base()
        (self.staging / "rejected" / refusal["archive"]).unlink()
        corrected = attested_semantic_candidate()
        corrected["corrects_candidate_id"] = refusal["candidate_id"]
        path = self.staging / "cycle-after-lost-archive.semantic.json"
        path.write_text(json.dumps(corrected), encoding="utf-8")

        with self.assertRaises(StagingIntakeInfrastructureError):
            process_staging(self.staging, self.inputs, records=[])

        self.assertFalse(
            (self.inputs / "cycle-after-lost-archive.json").exists()
        )
        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text(encoding="utf-8")
        )
        self.assertEqual(
            feedback["staging_intake"]["infrastructure_failures"][0]["input"],
            path.name,
        )

    def test_malformed_base_needs_lexical_and_semantic_correction(self):
        value = attested_semantic_candidate()
        observations = value["stage_outputs"]["adversarial"].pop(
            "status"
        )
        raw = (json.dumps(value, indent=2) + "\n").encode()
        for offset in range(16, len(raw) - 16):
            if raw[offset:offset + 1] != b"}":
                continue
            try:
                decode_json((raw[:offset] + raw[offset + 1:]).decode())
            except json.JSONDecodeError:
                break
        else:
            self.fail("semantic fixture has no internal closing brace")
        malformed = raw[:offset] + raw[offset + 1:]
        (self.staging / "cycle-semantic.semantic.json").write_bytes(
            malformed
        )
        promoted, refused = process_staging(
            self.staging, self.inputs, records=[]
        )
        self.assertEqual(promoted, [])
        self.assertEqual(len(refused), 1)
        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text()
        )
        self.assertEqual(
            feedback["retry_contract"]["refused_source"]["candidate_id"],
            refused[0]["candidate_id"],
        )
        self.assertEqual(
            feedback["retry_contract"]["semantic_patch"]["schema_version"],
            2,
        )
        self.assertIn(
            "lexical_edits_if_malformed",
            feedback["retry_contract"]["semantic_patch"],
        )
        process_staging(
            self.staging, self.inputs, records=[], refresh_feedback=True
        )
        refreshed = json.loads(
            (self.staging / "FEEDBACK.json").read_text()
        )
        self.assertIn(
            "lexical_edits_if_malformed",
            refreshed["retry_contract"]["semantic_patch"],
        )
        self.assertEqual(
            feedback["retry_contract"]["semantic_patch"][
                "lexical_edits_if_malformed"
            ]["max_edits"],
            16,
        )
        patch = self._patch(refused[0], observations)
        document = json.loads(patch.read_text())
        document["lexical_edit"] = {
            "offset": offset,
            "insert": "}",
            "before": malformed[offset - 16:offset].decode(),
            "after": malformed[offset:offset + 16].decode(),
        }
        patch.write_text(json.dumps(document), encoding="utf-8")

        promoted, refused = process_staging(
            self.staging, self.inputs, records=[]
        )

        self.assertEqual(refused, [])
        self.assertEqual(promoted, ["cycle-semantic-fixed.json"])

    def test_six_trailing_commas_need_six_hash_bound_edits(self):
        source = (json.dumps(attested_semantic_candidate(), indent=2) + "\n").encode()
        start = source.index(b'"evidence_calls": [')
        end = source.index(b"\n  ],", start)
        positions = [
            start + match.start()
            for match in re.finditer(
                rb"\n      }(?=\n    }(?:,|$))", source[start:end]
            )
        ]
        self.assertEqual(len(positions), 6)
        malformed = source
        offsets = []
        for position in positions:
            offset = position + len(offsets)
            malformed = malformed[:offset] + b"," + malformed[offset:]
            offsets.append(offset)
        (self.staging / "cycle-semantic.semantic.json").write_bytes(
            malformed
        )
        promoted, refused = process_staging(
            self.staging, self.inputs, records=[]
        )
        self.assertEqual(promoted, [])
        self.assertEqual(len(refused), 1)
        self.assertEqual(
            hashlib.sha256(
                (self.staging / "rejected" / refused[0]["archive"]).read_bytes()
            ).hexdigest(),
            refused[0]["candidate_id"].rsplit(":", 1)[-1],
        )
        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text()
        )
        self.assertEqual(
            feedback["retry_contract"]["semantic_patch"]["schema_version"],
            2,
        )
        patch = {
            "schema_version": 2,
            "base_candidate_id": refused[0]["candidate_id"],
            "output_filename": "cycle-semantic-fixed.semantic.json",
            "lexical_edits": [{
                "op": "delete",
                "offset": offset,
                "expected": ",",
                "before": malformed[offset - 16:offset].decode(),
                "after": malformed[offset + 1:offset + 17].decode(),
            } for offset in offsets],
            "operations": [],
        }
        incomplete = {
            **patch,
            "lexical_edits": patch["lexical_edits"][:5],
        }
        (
            self.staging / "cycle-semantic-partial.semantic-patch.json"
        ).write_text(json.dumps(incomplete), encoding="utf-8")
        promoted, refused_partial = process_staging(
            self.staging, self.inputs, records=[]
        )
        self.assertEqual(promoted, [])
        self.assertTrue(refused_partial[0]["erased"])
        self.assertIn("lexical_output", refused_partial[0]["reason"])
        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text()
        )
        retry = feedback["retry_contract"]
        self.assertEqual(
            retry["refused_source"]["candidate_id"],
            patch["base_candidate_id"],
        )
        self.assertEqual(
            retry["failed_patch_input"],
            "cycle-semantic-partial.semantic-patch.json",
        )
        self.assertEqual(retry["semantic_patch"]["schema_version"], 2)
        process_staging(
            self.staging, self.inputs, records=[], refresh_feedback=True
        )
        refreshed = json.loads(
            (self.staging / "FEEDBACK.json").read_text()
        )["retry_contract"]
        self.assertEqual(
            refreshed["refused_source"]["candidate_id"],
            patch["base_candidate_id"],
        )
        self.assertEqual(
            refreshed["failed_patch_input"],
            "cycle-semantic-partial.semantic-patch.json",
        )
        (
            self.staging / "cycle-semantic-fixed.semantic-patch.json"
        ).write_text(json.dumps(patch), encoding="utf-8")

        promoted, refused_final = process_staging(
            self.staging, self.inputs, records=[]
        )

        self.assertEqual(refused_final, [])
        self.assertEqual(promoted, ["cycle-semantic-fixed.json"])
        accepted = list(
            (self.staging / "accepted_sources").glob(
                "cycle-semantic-fixed.semantic-*.json"
            )
        )
        accepted = [
            path for path in accepted
            if not path.name.endswith(".build.json")
        ]
        self.assertEqual(len(accepted), 1)
        full = decode_json(accepted[0].read_text())
        self.assertEqual(
            full["corrects_candidate_id"], patch["base_candidate_id"]
        )
        self.assertEqual(full["evidence_calls"],
                         decode_json(source.decode())["evidence_calls"])

    def test_invalid_patch_never_recovers_an_unverified_base(self):
        path = self.staging / "cycle-unknown.semantic-patch.json"
        path.write_text(json.dumps({
            "schema_version": 2,
            "base_candidate_id": (
                "cycle-missing.semantic.json@sha256:" + "0" * 64
            ),
            "output_filename": "cycle-retry.semantic.json",
            "operations": [],
        }), encoding="utf-8")

        promoted, refused = process_staging(
            self.staging, self.inputs, records=[]
        )

        self.assertEqual(promoted, [])
        self.assertTrue(refused[0]["erased"])
        feedback = json.loads(
            (self.staging / "FEEDBACK.json").read_text()
        )
        self.assertIsNone(feedback["retry_contract"])


if __name__ == "__main__":
    unittest.main()
