import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from . import audit_store, input_artifacts
from .accepted_inputs import canonical_input_sha256, input_fingerprint
from .audit_store import AuditJournal
from .host_input_validator import validate_path
from .integrity import check_input_artifact_orphans
from .input_artifacts import (
    InputArtifactError,
    OUT_OF_LINE_RESULT_THRESHOLD_BYTES,
    input_document_from_value,
    load_input_data,
    load_input_document,
)
from .run_host_cycle import run_one
from .test_run_host_cycle import v4_post_effective_full_cycle
from .tool_artifacts import canonical_json_bytes, content_sha256


def reference(content):
    encoded = canonical_json_bytes(content)
    return {
        "$artifact": {
            "schema_version": 1,
            "sha256": content_sha256(encoded),
            "byte_length": len(encoded),
            "media_type": "application/json",
        },
    }


class _ArtifactFixture:
    def store(self, content):
        encoded = canonical_json_bytes(content)
        digest = content_sha256(encoded)
        path = (
            self.root
            / "tool_artifacts"
            / "sha256"
            / digest[:2]
            / f"{digest}.json"
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(encoded)
        return path, reference(content)

    def data(self, result, *, version=4):
        return {
            "host_input_schema_version": version,
            "cycle_id": "cycle-large-reference",
            "research": [{
                "specialist_stage_id": "specialist",
                "tool_calls": [{
                    "tool_call_id": "large-call",
                    "kind": "connector_lookup",
                    "tool": "Test Connector",
                    "call": {"action": "lookup", "arguments": {}},
                    "result": result,
                    "provenance": {
                        "result_origin": "connector_response",
                        "observed_at": "2026-09-18T19:00:00Z",
                        "source_refs": [],
                        "capture": {
                            "schema_version": 1,
                            "representation": "canonical_response",
                            "redactions": [],
                        },
                        "web_sources": [],
                    },
                }],
            }],
            "cognitive_stages": [],
        }


class InputArtifactReferenceTests(_ArtifactFixture, unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="input-artifacts-"))
        self.input_dir = self.root / "host_input"
        self.input_dir.mkdir()

    def test_reference_hydrates_but_identity_stays_reference_only(self):
        body = {"body": "x" * OUT_OF_LINE_RESULT_THRESHOLD_BYTES}
        _path, ref = self.store(body)
        raw = self.data(ref)

        document = input_document_from_value(
            raw,
            profile_root=self.root,
        )

        hydrated_result = document.hydrated["research"][0][
            "tool_calls"
        ][0]["result"]
        normalized_result = document.normalized["research"][0][
            "tool_calls"
        ][0]["result"]
        self.assertEqual(hydrated_result, body)
        self.assertEqual(normalized_result, ref)
        self.assertEqual(
            input_fingerprint(document.hydrated),
            input_fingerprint(document.normalized),
        )

    def test_small_reference_uses_the_same_identity_as_inline_content(self):
        body = {"body": "small connector response"}
        _path, ref = self.store(body)
        document = input_document_from_value(
            self.data(ref),
            profile_root=self.root,
        )

        self.assertEqual(document.normalized, self.data(body))
        self.assertEqual(
            input_fingerprint(document.hydrated),
            input_fingerprint(self.data(body)),
        )

    def test_large_inline_result_is_refused_before_receipt(self):
        body = {"body": "x" * OUT_OF_LINE_RESULT_THRESHOLD_BYTES}

        with self.assertRaisesRegex(
            InputArtifactError,
            "large_tool_result_requires_artifact_ref",
        ):
            input_document_from_value(
                self.data(body),
                profile_root=self.root,
            )

    def test_reference_requires_v4(self):
        body = {"body": "x" * OUT_OF_LINE_RESULT_THRESHOLD_BYTES}
        _path, ref = self.store(body)

        with self.assertRaisesRegex(
            InputArtifactError,
            "input_artifact_requires_schema_v4",
        ):
            input_document_from_value(
                self.data(ref, version=3),
                profile_root=self.root,
            )

    def test_missing_hash_size_and_noncanonical_files_fail(self):
        body = {"body": "x" * OUT_OF_LINE_RESULT_THRESHOLD_BYTES}
        path, ref = self.store(body)
        raw = self.data(ref)

        path.unlink()
        with self.assertRaisesRegex(
            InputArtifactError,
            "input_artifact_missing",
        ):
            input_document_from_value(raw, profile_root=self.root)

        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(canonical_json_bytes({"different": True}))
        with self.assertRaisesRegex(
            InputArtifactError,
            "input_artifact_size_mismatch|input_artifact_hash_mismatch",
        ):
            input_document_from_value(raw, profile_root=self.root)

        encoded = json.dumps(body, indent=2).encode("utf-8")
        ref["$artifact"]["sha256"] = content_sha256(encoded)
        ref["$artifact"]["byte_length"] = len(encoded)
        noncanonical = (
            self.root
            / "tool_artifacts"
            / "sha256"
            / ref["$artifact"]["sha256"][:2]
            / f"{ref['$artifact']['sha256']}.json"
        )
        noncanonical.parent.mkdir(parents=True, exist_ok=True)
        noncanonical.write_bytes(encoded)
        with self.assertRaisesRegex(
            InputArtifactError,
            "input_artifact_not_canonical_json",
        ):
            input_document_from_value(raw, profile_root=self.root)

    def test_symlink_and_recursive_reference_fail(self):
        body = {"body": "x" * OUT_OF_LINE_RESULT_THRESHOLD_BYTES}
        path, ref = self.store(body)
        actual = path.with_suffix(".actual")
        path.replace(actual)
        path.symlink_to(actual)
        with self.assertRaisesRegex(
            InputArtifactError,
            "input_artifact_symlink_forbidden",
        ):
            input_document_from_value(
                self.data(ref),
                profile_root=self.root,
            )

        recursive = reference({"value": 1})
        recursive_body = {"$artifact": recursive["$artifact"]}
        recursive_path, recursive_ref = self.store(recursive_body)
        self.assertTrue(recursive_path.exists())
        with self.assertRaisesRegex(
            InputArtifactError,
            "input_artifact_recursive_reference",
        ):
            input_document_from_value(
                self.data(recursive_ref),
                profile_root=self.root,
            )

    def test_staged_validation_fails_loudly_when_artifact_is_missing(self):
        body = {"body": "x" * OUT_OF_LINE_RESULT_THRESHOLD_BYTES}
        ref = reference(body)
        path = self.root / "host_staging" / "cycle.json"
        path.parent.mkdir()
        path.write_text(json.dumps(self.data(ref)), encoding="utf-8")

        refusal = validate_path(
            path,
            records=[],
            canonical_input_dir=self.input_dir,
        )

        self.assertIn("input_artifact_missing", refusal["reason"])

    def test_shared_loader_does_not_silently_skip_tampering(self):
        body = {"body": "x" * OUT_OF_LINE_RESULT_THRESHOLD_BYTES}
        path, ref = self.store(body)
        input_path = self.input_dir / "cycle.json"
        input_path.write_text(json.dumps(self.data(ref)), encoding="utf-8")
        path.write_bytes(b"{}\n")

        with self.assertRaises(InputArtifactError):
            load_input_data(input_path)

    def test_orphan_artifact_is_reported_and_rejected_archive_preserves_it(self):
        body = {"body": "x" * OUT_OF_LINE_RESULT_THRESHOLD_BYTES}
        path, ref = self.store(body)

        failures = check_input_artifact_orphans([], self.root)
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0].defect, "orphan")

        rejected = self.root / "host_staging" / "rejected"
        rejected.mkdir(parents=True)
        (rejected / "candidate.json").write_text(
            json.dumps(self.data(ref)),
            encoding="utf-8",
        )
        self.assertTrue(path.is_file())
        self.assertEqual(
            check_input_artifact_orphans([], self.root),
            [],
        )

    def test_host_input_readers_use_shared_artifact_loader(self):
        root = Path(__file__).resolve().parent
        modules = (
            "forecasts.py",
            "forecast_outcomes.py",
            "instruction_reconciliation.py",
            "opportunity_ledger.py",
            "research_value.py",
            "strategy_coverage.py",
        )
        for name in modules:
            with self.subTest(module=name):
                text = (root / name).read_text(encoding="utf-8")
                self.assertIn("load_input_data", text)
                self.assertNotIn(
                    "json.loads(path.read_text",
                    text,
                )

    def test_reference_cycle_keeps_large_body_out_of_journal(self):
        data = v4_post_effective_full_cycle(
            cycle_id="cycle-large-journal",
        )
        body = {"body": "x" * OUT_OF_LINE_RESULT_THRESHOLD_BYTES}
        _path, ref = self.store(body)
        data["research"][0]["tool_calls"][0]["result"] = ref
        input_path = self.input_dir / "cycle.json"
        input_path.write_text(json.dumps(data), encoding="utf-8")
        journal = AuditJournal(self.root / "audit" / "journal.jsonl")
        journal.append(
            record_id="profile-genesis",
            record_type="profile_genesis",
            agent="test",
            payload={"schema_version": 1},
        )

        run_one(input_path, journal)

        journal_bytes = journal.path.read_bytes()
        self.assertNotIn(b"x" * 1000, journal_bytes)
        self.assertTrue(any(
            row.get("record_type") == "cycle_finalization"
            for row in journal.read()
        ))

    def test_existing_input_corpus_fingerprints_are_unchanged(self):
        root = Path(__file__).resolve().parent.parent
        paths = sorted((root / "host_input").glob("*.json"))
        if not paths:
            self.skipTest("profile input corpus unavailable")
        checked = 0
        inline_checked = 0
        malformed = 0
        for path in paths:
            if path.name == "FEEDBACK.json":
                continue
            with self.subTest(path=path.name):
                try:
                    raw = json.loads(path.read_text(encoding="utf-8"))
                except json.JSONDecodeError:
                    malformed += 1
                    continue
                document = input_document_from_value(
                    raw,
                    profile_root=root,
                )
                self.assertEqual(
                    input_fingerprint(document.hydrated),
                    input_fingerprint(document.normalized),
                    msg=path.name,
                )
                if not document.references:
                    self.assertEqual(
                        input_fingerprint(raw),
                        input_fingerprint(document.hydrated),
                        msg=path.name,
                    )
                    inline_checked += 1
                checked += 1
        self.assertGreater(checked, 0)
        self.assertGreater(inline_checked, 0)
        self.assertGreaterEqual(malformed, 1)


def _second_resolution_key(st):
    """A stat key from a filesystem that only stores whole seconds."""
    second = 1_000_000_000
    return (
        st.st_dev,
        st.st_ino,
        st.st_size,
        st.st_mtime_ns // second * second,
        0,
    )


class InputCacheTests(_ArtifactFixture, unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="input-cache-"))
        self.input_dir = self.root / "host_input"
        self.input_dir.mkdir()

    def write_input(self, value, name="cycle.json"):
        path = self.input_dir / name
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def assert_same_as_uncached(self, document, path):
        expected = input_document_from_value(
            json.loads(path.read_text(encoding="utf-8")),
            profile_root=self.root,
        )
        for field in ("raw", "hydrated", "normalized", "references"):
            self.assertEqual(
                getattr(document, field),
                getattr(expected, field),
                field,
            )
        self.assertEqual(
            canonical_input_sha256(document.hydrated),
            canonical_input_sha256(expected.hydrated),
        )

    def test_repeated_loads_share_one_read_only_document(self):
        path = self.write_input(self.data({"inline": True}))

        first = load_input_document(path)
        second = load_input_document(path)

        self.assertIs(first, second)
        self.assert_same_as_uncached(first, path)
        call = first.hydrated["research"][0]["tool_calls"][0]
        with self.assertRaisesRegex(TypeError, "read-only"):
            first.hydrated["cycle_id"] = "changed"
        with self.assertRaisesRegex(TypeError, "read-only"):
            call["result"].update(changed=True)
        with self.assertRaisesRegex(TypeError, "read-only"):
            first.hydrated["research"].append({})
        private = copy.deepcopy(first.hydrated)
        private["research"][0]["tool_calls"][0]["result"]["inline"] = False
        self.assertIs(type(private["research"]), list)
        self.assertEqual(
            load_input_data(path)["research"][0]["tool_calls"][0]["result"],
            {"inline": True},
        )

    def test_referenced_document_matches_the_uncached_builder(self):
        body = {"body": "x" * OUT_OF_LINE_RESULT_THRESHOLD_BYTES}
        _artifact, ref = self.store(body)
        path = self.write_input(self.data(ref))

        document = load_input_document(path)

        self.assertIs(load_input_document(path), document)
        self.assert_same_as_uncached(document, path)
        self.assertEqual(
            document.hydrated["research"][0]["tool_calls"][0]["result"],
            body,
        )

    def test_rewritten_input_is_reloaded(self):
        path = self.write_input(self.data({"version": 1}))
        first = load_input_data(path)
        first_identity = canonical_input_sha256(first)

        path.write_text(
            json.dumps(self.data({"version": 2, "longer": True})),
            encoding="utf-8",
        )

        second = load_input_data(path)
        self.assertEqual(
            second["research"][0]["tool_calls"][0]["result"]["version"],
            2,
        )
        self.assertNotEqual(canonical_input_sha256(second), first_identity)
        self.assertEqual(canonical_input_sha256(first), first_identity)

    def test_same_tick_same_size_rewrite_is_caught_by_byte_compare(self):
        path = self.write_input(self.data({"version": 1}))
        with mock.patch.object(
            audit_store, "_stat_key", _second_resolution_key,
        ), mock.patch.object(
            input_artifacts, "_stat_key", _second_resolution_key,
        ):
            stat = path.stat()
            load_input_data(path)
            path.write_text(
                json.dumps(self.data({"version": 2})),
                encoding="utf-8",
            )
            os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            self.assertEqual(
                _second_resolution_key(path.stat()),
                _second_resolution_key(stat),
            )

            reloaded = load_input_data(path)

        self.assertEqual(
            reloaded["research"][0]["tool_calls"][0]["result"]["version"],
            2,
        )

    def test_artifact_changes_after_caching_fail_like_before(self):
        body = {"body": "x" * OUT_OF_LINE_RESULT_THRESHOLD_BYTES}
        artifact, ref = self.store(body)
        path = self.write_input(self.data(ref))
        load_input_document(path)
        content = artifact.read_bytes()

        artifact.unlink()
        with self.assertRaisesRegex(InputArtifactError, "input_artifact_missing"):
            load_input_document(path)

        artifact.write_bytes(content[:-1] + b" ")
        with self.assertRaisesRegex(
            InputArtifactError, "input_artifact_hash_mismatch",
        ):
            load_input_document(path)

        actual = artifact.with_suffix(".actual")
        actual.write_bytes(content)
        artifact.unlink()
        artifact.symlink_to(actual)
        with self.assertRaisesRegex(
            InputArtifactError, "input_artifact_symlink_forbidden",
        ):
            load_input_document(path)

        artifact.unlink()
        artifact.write_bytes(content)
        self.assert_same_as_uncached(load_input_document(path), path)

    def test_errors_are_the_uncached_errors(self):
        not_object = self.input_dir / "list.json"
        not_object.write_text("[]", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "host_input_not_an_object"):
            load_input_data(not_object)

        broken = self.input_dir / "broken.json"
        broken.write_text('{"a": 1,\r\n "b": }', encoding="utf-8")
        with self.assertRaises(json.JSONDecodeError) as caught:
            load_input_data(broken)
        with self.assertRaises(json.JSONDecodeError) as expected:
            json.loads(broken.read_text(encoding="utf-8"))
        self.assertEqual(str(caught.exception), str(expected.exception))

        large = self.write_input(
            self.data({"body": "x" * OUT_OF_LINE_RESULT_THRESHOLD_BYTES}),
            name="large.json",
        )
        with self.assertRaisesRegex(
            InputArtifactError, "large_tool_result_requires_artifact_ref",
        ):
            load_input_data(large)

        with self.assertRaises(FileNotFoundError):
            load_input_data(self.input_dir / "missing.json")


if __name__ == "__main__":
    unittest.main()
