import copy
import hashlib
import json
import unittest

from .host_input_validator import decode_json
from .semantic_patch import SemanticPatchError, materialize_semantic_patch


def _fixture():
    base = {
        "semantic_input_schema_version": 1,
        "cycle_id": "cycle-sample",
        "evidence_calls": [
            {
                "call": {"tool_call_id": "call-a", "result": {"ok": False}},
            },
            {
                "call": {"tool_call_id": "call-b", "result": {"ok": False}},
            },
        ],
        "stage_outputs": {},
    }
    source = (json.dumps(base, indent=2) + "\n").encode()
    digest = hashlib.sha256(source).hexdigest()
    name = "cycle-sample.semantic.json"
    archive = f"cycle-sample.semantic-{digest}.json"
    candidate_id = f"{name}@sha256:{digest}"
    refusal = {
        "candidate_id": candidate_id,
        "input": name,
        "sha256": digest,
        "archive": archive,
        "erased": False,
    }
    patch = {
        "schema_version": 1,
        "base_candidate_id": candidate_id,
        "output_filename": "cycle-sample-v2.semantic.json",
        "operations": [
            {
                "op": "replace",
                "path": "/evidence_calls/1/call/result/ok",
                "expected": False,
                "value": True,
                "array_guards": [{
                    "array_item_path": "/evidence_calls/1",
                    "identity_path": "/evidence_calls/1/call/tool_call_id",
                    "expected": "call-b",
                }],
            },
            {
                "op": "add",
                "path": "/stage_outputs/qwv",
                "value": {"status": "completed", "finding": "host-authored"},
                "array_guards": [],
            },
        ],
    }
    return source, archive, refusal, patch


def _materialize(source, archive, refusal, patch):
    return materialize_semantic_patch(
        json.dumps(patch).encode(),
        archive_name=archive,
        archive_bytes=source,
        refusal=refusal,
    )


def _multiple_trailing_comma_fixture():
    source, _archive, refusal, patch = _fixture()
    malformed = source.replace(b'"ok": false\n', b'"ok": false,\n')
    offsets = [
        index for index in range(len(malformed))
        if malformed[index:index + 1] == b","
        and malformed[index - 5:index] == b"false"
    ]
    assert len(offsets) == 2
    digest = hashlib.sha256(malformed).hexdigest()
    refusal = {
        **refusal,
        "sha256": digest,
        "candidate_id": f"{refusal['input']}@sha256:{digest}",
        "archive": f"cycle-sample.semantic-{digest}.json",
    }
    patch = {
        **patch,
        "schema_version": 2,
        "base_candidate_id": refusal["candidate_id"],
        "operations": [],
        "lexical_edits": [{
            "op": "delete",
            "offset": offset,
            "expected": ",",
            "before": malformed[offset - 16:offset].decode(),
            "after": malformed[offset + 1:offset + 17].decode(),
        } for offset in offsets],
    }
    return source, malformed, refusal, patch


class SemanticPatchTests(unittest.TestCase):
    def test_materializes_full_source_and_immediate_lineage(self):
        source, archive, refusal, patch = _fixture()
        result = _materialize(source, archive, refusal, patch)
        output = decode_json(result.source_bytes.decode())
        self.assertEqual(result.output_name, patch["output_filename"])
        self.assertEqual(
            result.source_sha256,
            hashlib.sha256(result.source_bytes).hexdigest(),
        )
        self.assertEqual(result.base_candidate_id, refusal["candidate_id"])
        self.assertEqual(output["corrects_candidate_id"], refusal["candidate_id"])
        self.assertFalse(output["evidence_calls"][0]["call"]["result"]["ok"])
        self.assertTrue(output["evidence_calls"][1]["call"]["result"]["ok"])
        self.assertEqual(
            output["stage_outputs"]["qwv"]["finding"], "host-authored"
        )
        self.assertNotIn("operations", output)
        self.assertEqual(decode_json(source.decode())["stage_outputs"], {})

    def test_archive_bytes_and_ledger_must_agree(self):
        source, archive, refusal, patch = _fixture()
        for change in (
            {"sha256": "0" * 64},
            {"candidate_id": "other@sha256:" + refusal["sha256"]},
            {"archive": "unrelated.json"},
            {"erased": True},
        ):
            with self.subTest(change=change):
                altered = {**refusal, **change}
                with self.assertRaisesRegex(
                    SemanticPatchError, "base_identity"
                ):
                    _materialize(source, archive, altered, patch)
        with self.assertRaisesRegex(SemanticPatchError, "base_identity"):
            _materialize(source + b" ", archive, refusal, patch)

    def test_unparseable_or_duplicate_key_base_is_not_repaired(self):
        source, archive, refusal, patch = _fixture()
        for corrupt in (
            b'{"semantic_input_schema_version":1,',
            b'{"semantic_input_schema_version":1,'
            b'"semantic_input_schema_version":1}',
        ):
            digest = hashlib.sha256(corrupt).hexdigest()
            changed = {
                **refusal,
                "sha256": digest,
                "candidate_id": f"{refusal['input']}@sha256:{digest}",
                "archive": f"cycle-sample.semantic-{digest}.json",
            }
            changed_patch = {
                **patch,
                "base_candidate_id": changed["candidate_id"],
            }
            with self.assertRaisesRegex(SemanticPatchError, "base_decode"):
                _materialize(
                    corrupt, changed["archive"], changed, changed_patch
                )
        self.assertEqual(source, _fixture()[0])

    def test_hash_bound_lexical_insert_still_requires_semantic_edits(self):
        source, archive, refusal, patch = _fixture()
        missing = source.replace(b'      }\n    }\n', b'      \n    }\n', 1)
        self.assertNotEqual(missing, source)
        offset = missing.index(b'      \n    }\n') + 6
        digest = hashlib.sha256(missing).hexdigest()
        refusal = {
            **refusal,
            "sha256": digest,
            "candidate_id": f"{refusal['input']}@sha256:{digest}",
            "archive": f"cycle-sample.semantic-{digest}.json",
        }
        patch["base_candidate_id"] = refusal["candidate_id"]
        patch["lexical_edit"] = {
            "offset": offset,
            "insert": "}",
            "before": missing[offset - 16:offset].decode(),
            "after": missing[offset:offset + 16].decode(),
        }
        result = _materialize(
            missing, refusal["archive"], refusal, patch
        )
        output = decode_json(result.source_bytes.decode())
        self.assertEqual(output["corrects_candidate_id"], refusal["candidate_id"])
        self.assertTrue(output["evidence_calls"][1]["call"]["result"]["ok"])
        self.assertEqual(output["stage_outputs"]["qwv"]["status"], "completed")
        lexical_only = {**patch, "operations": []}
        parsed = decode_json(_materialize(
            missing, refusal["archive"], refusal, lexical_only
        ).source_bytes.decode())
        self.assertFalse(
            parsed["evidence_calls"][1]["call"]["result"]["ok"]
        )
        self.assertEqual(
            parsed["corrects_candidate_id"], refusal["candidate_id"]
        )
        bad_patch = copy.deepcopy(patch)
        bad_patch["lexical_edit"]["before"] = "incorrect context"
        with self.assertRaisesRegex(SemanticPatchError, "lexical_preimage"):
            _materialize(missing, refusal["archive"], refusal, bad_patch)
        with self.assertRaisesRegex(SemanticPatchError, "lexical_not_needed"):
            _materialize(source, archive, _fixture()[2], {
                **patch,
                "base_candidate_id": _fixture()[2]["candidate_id"],
            })

    def test_v2_add_dash_appends_without_overwriting(self):
        source, archive, refusal, patch = _fixture()
        item = {"call": {"tool_call_id": "call-c", "result": {"ok": True}}}
        patch = {**patch, "schema_version": 2, "operations": [
            {"op": "add", "path": "/evidence_calls/-", "value": item,
             "array_guards": []},
            {"op": "add", "path": "/evidence_calls/-", "value": item,
             "array_guards": []},
        ]}
        output = decode_json(
            _materialize(source, archive, refusal, patch).source_bytes.decode()
        )
        ids = [c["call"]["tool_call_id"] for c in output["evidence_calls"]]
        self.assertEqual(ids, ["call-a", "call-b", "call-c", "call-c"])
        for bad, reason in (
            ({"op": "replace", "path": "/evidence_calls/-", "expected": 1,
              "value": 2, "array_guards": []}, "array_index"),
            ({"op": "add", "path": "/evidence_calls/1", "value": item,
              "array_guards": []}, "add_array_item"),
            ({"op": "add", "path": "/evidence_calls/-/call", "value": item,
              "array_guards": []}, "array_index"),
        ):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(SemanticPatchError, reason):
                    _materialize(
                        source, archive, refusal,
                        {**patch, "operations": [bad]},
                    )
        with self.assertRaisesRegex(SemanticPatchError, "overlapping_paths"):
            # On an object "-" is an ordinary key, so a repeat would overwrite.
            _materialize(source, archive, refusal, {**patch, "operations": [
                {"op": "add", "path": "/stage_outputs/-", "value": 1,
                 "array_guards": []},
                {"op": "add", "path": "/stage_outputs/-", "value": 2,
                 "array_guards": []},
            ]})
        with self.assertRaisesRegex(SemanticPatchError, "overlapping_paths"):
            _materialize(source, archive, refusal, {**patch, "operations": [
                {"op": "add", "path": "/evidence_calls/-", "value": item,
                 "array_guards": []},
                {"op": "replace", "path": "/evidence_calls",
                 "expected": decode_json(source.decode())["evidence_calls"],
                 "value": [], "array_guards": []},
            ]})

    def test_v2_empty_lexical_edits_on_valid_base_is_no_repair(self):
        # v2r91/v2r92/v2r95 were refused as lexical_not_needed for [] alone.
        source, archive, refusal, patch = _fixture()
        patch = {**patch, "schema_version": 2, "lexical_edits": []}
        output = decode_json(
            _materialize(source, archive, refusal, patch).source_bytes.decode()
        )
        self.assertTrue(output["evidence_calls"][1]["call"]["result"]["ok"])
        self.assertEqual(
            output["stage_outputs"]["qwv"]["finding"], "host-authored"
        )
        with self.assertRaisesRegex(SemanticPatchError, "operations"):
            _materialize(
                source, archive, refusal, {**patch, "operations": []}
            )
        with self.assertRaisesRegex(SemanticPatchError, "lexical_not_needed"):
            _materialize(source, archive, refusal, {
                **patch,
                "lexical_edits": [{
                    "op": "delete", "expected": ",",
                    "before": "xxxxxxxx", "after": "yyyyyyyy",
                }],
            })

    def test_v2_deletes_multiple_trailing_commas_against_original_bytes(self):
        source, malformed, refusal, patch = (
            _multiple_trailing_comma_fixture()
        )
        result = _materialize(
            malformed, refusal["archive"], refusal, patch
        )
        value = decode_json(result.source_bytes.decode())
        self.assertEqual(
            value["corrects_candidate_id"], refusal["candidate_id"]
        )
        expected = decode_json(source.decode())
        expected["corrects_candidate_id"] = refusal["candidate_id"]
        self.assertEqual(value, expected)
        reordered = {
            **patch,
            "lexical_edits": list(reversed(patch["lexical_edits"])),
        }
        self.assertEqual(
            _materialize(
                malformed, refusal["archive"], refusal, reordered
            ).source_bytes,
            result.source_bytes,
        )
        context_only = copy.deepcopy(patch)
        for edit in context_only["lexical_edits"]:
            offset = edit.pop("offset")
            edit["before"] = malformed[offset - 64:offset].decode()
            edit["after"] = malformed[offset + 1:offset + 65].decode()
        self.assertEqual(
            _materialize(
                malformed, refusal["archive"], refusal, context_only
            ).source_bytes,
            result.source_bytes,
        )

    def test_v2_rejects_partial_tampered_or_overlapping_lexical_edits(self):
        source, malformed, refusal, patch = (
            _multiple_trailing_comma_fixture()
        )
        for changed, error in (
            (
                {**patch, "lexical_edits": patch["lexical_edits"][:1]},
                "lexical_output",
            ),
            (
                {**patch, "lexical_edits": [
                    {**patch["lexical_edits"][0], "before": "wrong-context"},
                    patch["lexical_edits"][1],
                ]},
                "lexical_preimage",
            ),
            (
                {**patch, "lexical_edits": [
                    patch["lexical_edits"][0],
                    patch["lexical_edits"][0],
                ]},
                "lexical_overlap",
            ),
            (
                {**patch, "lexical_edits": [
                    {**patch["lexical_edits"][0], "offset": True},
                    patch["lexical_edits"][1],
                ]},
                "lexical_shape",
            ),
            (
                {**patch, "lexical_edits": [
                    {**patch["lexical_edits"][0], "expected": "}"},
                    patch["lexical_edits"][1],
                ]},
                "lexical_preimage",
            ),
            (
                {**patch, "lexical_edits": [
                    {
                        **{
                            key: value for key, value in edit.items()
                            if key != "offset"
                        },
                        "before": edit["before"][-8:],
                        "after": edit["after"][:8],
                    }
                    for edit in patch["lexical_edits"]
                ]},
                "lexical_context_not_unique",
            ),
        ):
            with self.subTest(error=error):
                with self.assertRaisesRegex(SemanticPatchError, error):
                    _materialize(
                        malformed, refusal["archive"], refusal, changed
                    )
        with self.assertRaisesRegex(SemanticPatchError, "lexical_not_needed"):
            _materialize(source, _fixture()[1], _fixture()[2], {
                **patch,
                "base_candidate_id": _fixture()[2]["candidate_id"],
            })
        with self.assertRaisesRegex(SemanticPatchError, "lexical_shape"):
            _materialize(
                malformed, refusal["archive"], refusal,
                {**patch, "lexical_edits": patch["lexical_edits"] * 9},
            )
        changed_source = malformed.replace(b"call-a", b"call,a", 1)
        digest = hashlib.sha256(changed_source).hexdigest()
        changed_refusal = {
            **refusal,
            "sha256": digest,
            "candidate_id": f"{refusal['input']}@sha256:{digest}",
            "archive": f"cycle-sample.semantic-{digest}.json",
        }
        inside = changed_source.index(b"call,a") + len(b"call")
        unsafe = {
            **patch,
            "base_candidate_id": changed_refusal["candidate_id"],
            "lexical_edits": [
                *patch["lexical_edits"],
                {
                    "op": "delete",
                    "offset": inside,
                    "expected": ",",
                    "before": changed_source[inside - 16:inside].decode(),
                    "after": changed_source[inside + 1:inside + 17].decode(),
                },
            ],
        }
        with self.assertRaisesRegex(
            SemanticPatchError, "lexical_inside_string"
        ):
            _materialize(
                changed_source,
                changed_refusal["archive"],
                changed_refusal,
                unsafe,
            )

    def test_array_guards_detect_reordered_or_changed_items(self):
        source, archive, refusal, patch = _fixture()
        for guards in (
            [],
            [{
                "array_item_path": "/evidence_calls/1",
                "identity_path": "/evidence_calls/1/call/tool_call_id",
                "expected": "call-a",
            }],
        ):
            changed = copy.deepcopy(patch)
            changed["operations"][0]["array_guards"] = guards
            with self.assertRaises(SemanticPatchError):
                _materialize(source, archive, refusal, changed)

    def test_preimage_and_presence_are_checked_before_any_edit(self):
        source, archive, refusal, patch = _fixture()
        for op, expected in (
            ({"path": "/evidence_calls/1/call/result/ok",
              "expected": 0}, "preimage_changed"),
            ({"path": "/evidence_calls/1/call/result/unknown",
              "expected": None}, "preimage_changed"),
        ):
            changed = copy.deepcopy(patch)
            changed["operations"][0].update(op)
            with self.assertRaisesRegex(SemanticPatchError, expected):
                _materialize(source, archive, refusal, changed)
        changed = copy.deepcopy(patch)
        changed["operations"][1]["path"] = "/stage_outputs"
        with self.assertRaisesRegex(SemanticPatchError, "add_existing"):
            _materialize(source, archive, refusal, changed)

    def test_no_unchecked_array_insertions_or_overlapping_edits(self):
        source, archive, refusal, patch = _fixture()
        changed = copy.deepcopy(patch)
        changed["operations"][1]["path"] = "/evidence_calls/2"
        with self.assertRaisesRegex(SemanticPatchError, "add_array_item"):
            _materialize(source, archive, refusal, changed)
        changed = copy.deepcopy(patch)
        changed["operations"].append(copy.deepcopy(changed["operations"][0]))
        with self.assertRaisesRegex(SemanticPatchError, "overlapping_paths"):
            _materialize(source, archive, refusal, changed)

    def test_rejects_lineage_edits_bad_pointers_and_unsafe_filenames(self):
        source, archive, refusal, patch = _fixture()
        base = json.loads(source)
        for pointer, value in (
            ("/corrects_candidate_id", "cycle-forged.semantic.json@sha256:" + "0" * 64),
            ("/semantic_input_schema_version", 99),
        ):
            changed = copy.deepcopy(patch)
            changed["operations"].append({
                "op": "replace", "path": pointer,
                "expected": base.get(pointer.lstrip("/")),
                "value": value, "array_guards": [],
            })
            materialized = _materialize(source, archive, refusal, changed)
            result = json.loads(materialized.source_bytes)
            self.assertEqual(
                result["corrects_candidate_id"],
                materialized.base_candidate_id,
            )
            self.assertEqual(
                result["semantic_input_schema_version"],
                base["semantic_input_schema_version"],
            )
        changed = copy.deepcopy(patch)
        changed["operations"][1]["path"] = "/corrects_candidate_id/nested"
        with self.assertRaisesRegex(SemanticPatchError, "immutable_field"):
            _materialize(source, archive, refusal, changed)
        changed = copy.deepcopy(patch)
        changed["operations"][1]["path"] = "/stage_outputs/~2bad"
        with self.assertRaisesRegex(SemanticPatchError, "pointer_escape"):
            _materialize(source, archive, refusal, changed)
        changed = {**patch, "output_filename": "../cycle-v2.semantic.json"}
        with self.assertRaisesRegex(SemanticPatchError, "output_filename"):
            _materialize(source, archive, refusal, changed)
        changed = {
            **patch,
            "output_filename": "x" * 112 + ".semantic.json",
        }
        with self.assertRaisesRegex(SemanticPatchError, "output_filename"):
            _materialize(source, archive, refusal, changed)

    def test_patch_document_rejects_duplicate_keys_and_unknown_fields(self):
        source, archive, refusal, patch = _fixture()
        for document in (
            b'{"schema_version":1,"schema_version":1}',
            json.dumps({**patch, "accepted": True}).encode(),
        ):
            with self.assertRaises(SemanticPatchError):
                materialize_semantic_patch(
                    document,
                    archive_name=archive,
                    archive_bytes=source,
                    refusal=refusal,
                )


def _duplicate_identity_fixture():
    """Two array items sharing one identity value: an unpatchable pair
    unless the guard also pins the exact item via expected_item."""
    base = {
        "semantic_input_schema_version": 1,
        "cycle_id": "cycle-dup",
        "opportunity_updates": [
            {"opportunity_id": "dup-id", "to_state": "screened"},
            {"opportunity_id": "dup-id", "to_state": "watch"},
        ],
        "stage_outputs": {},
    }
    source = (json.dumps(base, indent=2) + "\n").encode()
    digest = hashlib.sha256(source).hexdigest()
    name = "cycle-dup.semantic.json"
    archive = f"cycle-dup.semantic-{digest}.json"
    candidate_id = f"{name}@sha256:{digest}"
    refusal = {
        "candidate_id": candidate_id,
        "input": name,
        "sha256": digest,
        "archive": archive,
        "erased": False,
    }
    patch = {
        "schema_version": 1,
        "base_candidate_id": candidate_id,
        "output_filename": "cycle-dup-v2.semantic.json",
        "operations": [{
            "op": "replace",
            "path": "/opportunity_updates/1/to_state",
            "expected": "watch",
            "value": "researching",
            "array_guards": [{
                "array_item_path": "/opportunity_updates/1",
                "identity_path": "/opportunity_updates/1/opportunity_id",
                "expected": "dup-id",
            }],
        }],
    }
    return source, archive, refusal, patch, base


class DuplicateIdentityGuardEscapeTests(unittest.TestCase):
    def test_non_unique_identity_is_refused_without_expected_item(self):
        source, archive, refusal, patch, _base = _duplicate_identity_fixture()
        with self.assertRaisesRegex(
            SemanticPatchError, "array_guard_not_unique"
        ):
            _materialize(source, archive, refusal, patch)

    def test_expected_item_pins_the_exact_sibling_and_is_accepted(self):
        source, archive, refusal, patch, base = _duplicate_identity_fixture()
        pinned = copy.deepcopy(patch)
        pinned["operations"][0]["array_guards"][0]["expected_item"] = (
            base["opportunity_updates"][1]
        )
        result = _materialize(source, archive, refusal, pinned)
        materialized = json.loads(result.source_bytes)
        self.assertEqual(
            materialized["opportunity_updates"][1]["to_state"],
            "researching",
        )
        self.assertEqual(
            materialized["opportunity_updates"][0]["to_state"], "screened",
        )

    def test_expected_item_that_does_not_match_the_item_is_still_refused(self):
        source, archive, refusal, patch, base = _duplicate_identity_fixture()
        wrong = copy.deepcopy(patch)
        wrong["operations"][0]["array_guards"][0]["expected_item"] = {
            **base["opportunity_updates"][1], "to_state": "not_the_real_one",
        }
        with self.assertRaisesRegex(
            SemanticPatchError, "array_guard_not_unique"
        ):
            _materialize(source, archive, refusal, wrong)

    def test_expected_item_key_alone_is_not_a_shape_violation(self):
        source, archive, refusal, patch, base = _duplicate_identity_fixture()
        pinned = copy.deepcopy(patch)
        pinned["operations"][0]["array_guards"][0]["expected_item"] = (
            base["opportunity_updates"][1]
        )
        # Confirm the optional key itself passes the guard shape check,
        # independent of whether it happens to resolve the ambiguity, by
        # also proving an unrelated shape violation (an unknown guard key)
        # is still refused.
        bad_shape = copy.deepcopy(pinned)
        bad_shape["operations"][0]["array_guards"][0]["unexpected"] = True
        with self.assertRaisesRegex(SemanticPatchError, "array_guard_shape"):
            _materialize(source, archive, refusal, bad_shape)


if __name__ == "__main__":
    unittest.main()


class NoOpPatchOperationsAreSkippedTests(unittest.TestCase):
    def test_identical_replace_is_skipped_not_refused(self):
        source, archive, refusal, patch = _fixture()
        base = json.loads(source)
        changed = copy.deepcopy(patch)
        changed["operations"].append({
            "op": "replace", "path": "/cycle_id",
            "expected": base["cycle_id"], "value": base["cycle_id"],
            "array_guards": [],
        })
        result = json.loads(_materialize(source, archive, refusal, changed).source_bytes)
        self.assertEqual(result["cycle_id"], base["cycle_id"])

    def test_patch_with_only_no_op_operations_is_refused(self):
        source, archive, refusal, patch = _fixture()
        base = json.loads(source)
        changed = copy.deepcopy(patch)
        changed["operations"] = [{
            "op": "replace", "path": "/cycle_id",
            "expected": base["cycle_id"], "value": base["cycle_id"],
            "array_guards": [],
        }]
        with self.assertRaisesRegex(SemanticPatchError, "no_effective_operations"):
            _materialize(source, archive, refusal, changed)


class OutputFilenameNormalizationTests(unittest.TestCase):
    """The host's first-write output_filename usually names the .semantic-
    patch.json it is committing rather than the .semantic.json it
    materializes; normalize the former to the latter before validating."""

    def test_semantic_patch_json_suffix_is_normalized_to_semantic_json(self):
        source, archive, refusal, patch = _fixture()
        changed = {
            **patch,
            "output_filename": "cycle-sample-v2.semantic-patch.json",
        }
        result = _materialize(source, archive, refusal, changed)
        self.assertEqual(result.output_name, "cycle-sample-v2.semantic.json")

    def test_derived_name_still_enforces_safety_and_non_identity(self):
        source, archive, refusal, patch = _fixture()
        unsafe = {
            **patch, "output_filename": "../evil.semantic-patch.json",
        }
        with self.assertRaisesRegex(SemanticPatchError, "output_filename"):
            _materialize(source, archive, refusal, unsafe)
        same_as_base = {
            **patch,
            "output_filename": "cycle-sample.semantic-patch.json",
        }
        with self.assertRaisesRegex(SemanticPatchError, "base_identity"):
            _materialize(source, archive, refusal, same_as_base)

    def test_unrelated_suffix_is_unaffected_and_still_fails(self):
        source, archive, refusal, patch = _fixture()
        changed = {**patch, "output_filename": "cycle-sample-v2.txt"}
        with self.assertRaisesRegex(SemanticPatchError, "output_filename"):
            _materialize(source, archive, refusal, changed)


class ReplaceWithoutExpectedAsAddTests(unittest.TestCase):
    """A `replace` the host forgot to convert to `add` for a brand-new
    object key materializes the same as if it had been named correctly,
    as long as the key genuinely is absent from the base."""

    def test_absent_object_key_is_treated_as_add(self):
        source, archive, refusal, patch = _fixture()
        changed = copy.deepcopy(patch)
        changed["operations"].append({
            "op": "replace",
            "path": "/evidence_calls/1/call/new_field",
            "value": "host-authored",
            "array_guards": [{
                "array_item_path": "/evidence_calls/1",
                "identity_path": "/evidence_calls/1/call/tool_call_id",
                "expected": "call-b",
            }],
        })
        result = json.loads(
            _materialize(source, archive, refusal, changed).source_bytes
        )
        self.assertEqual(
            result["evidence_calls"][1]["call"]["new_field"],
            "host-authored",
        )

    def test_existing_key_without_expected_still_fails_operation_shape(self):
        source, archive, refusal, patch = _fixture()
        changed = copy.deepcopy(patch)
        changed["operations"].append({
            "op": "replace",
            "path": "/evidence_calls/1/call/tool_call_id",
            "value": "call-b-renamed",
            "array_guards": [],
        })
        with self.assertRaisesRegex(SemanticPatchError, "operation_shape"):
            _materialize(source, archive, refusal, changed)


def _identity_array_fixture():
    """A base whose crossed array item carries its identity as a
    top-level `<name>_id` key, the common shape the real host emits."""
    base = {
        "semantic_input_schema_version": 1,
        "cycle_id": "cycle-guard-derive",
        "research_agenda": {
            "candidates": [
                {"candidate_id": "alpha", "selected": False},
                {"candidate_id": "beta", "selected": False},
            ],
        },
        "stage_outputs": {},
    }
    source = (json.dumps(base, indent=2) + "\n").encode()
    digest = hashlib.sha256(source).hexdigest()
    name = "cycle-guard-derive.semantic.json"
    archive = f"cycle-guard-derive.semantic-{digest}.json"
    candidate_id = f"{name}@sha256:{digest}"
    refusal = {
        "candidate_id": candidate_id,
        "input": name,
        "sha256": digest,
        "archive": archive,
        "erased": False,
    }
    patch = {
        "schema_version": 1,
        "base_candidate_id": candidate_id,
        "output_filename": "cycle-guard-derive-v2.semantic.json",
        "operations": [{
            "op": "replace",
            "path": "/research_agenda/candidates/1/selected",
            "expected": False,
            "value": True,
            "array_guards": [],
        }],
    }
    return source, archive, refusal, patch, base


class DerivedArrayGuardTests(unittest.TestCase):
    """A replace/remove with an exact `expected` pre-image at the full
    path already proves the host addressed the right array element, so a
    missing array_guards can be derived from the base's own identity
    field rather than refused outright."""

    def test_replace_with_expected_and_empty_guards_derives_from_base(self):
        source, archive, refusal, patch, _base = _identity_array_fixture()
        result = json.loads(
            _materialize(source, archive, refusal, patch).source_bytes
        )
        self.assertTrue(
            result["research_agenda"]["candidates"][1]["selected"]
        )

    def test_remove_with_expected_and_empty_guards_derives_from_base(self):
        source, archive, refusal, patch, _base = _identity_array_fixture()
        changed = copy.deepcopy(patch)
        changed["operations"] = [{
            "op": "remove",
            "path": "/research_agenda/candidates/1/selected",
            "expected": False,
            "array_guards": [],
        }]
        result = json.loads(
            _materialize(source, archive, refusal, changed).source_bytes
        )
        self.assertNotIn(
            "selected", result["research_agenda"]["candidates"][1]
        )

    def test_non_unique_identity_without_expected_item_still_fails(self):
        source, archive, refusal, patch, _base = _duplicate_identity_fixture()
        changed = copy.deepcopy(patch)
        changed["operations"][0]["array_guards"] = []
        with self.assertRaisesRegex(
            SemanticPatchError, "array_guard_not_unique"
        ):
            _materialize(source, archive, refusal, changed)

    def test_no_identity_key_keeps_failing_with_enriched_detail(self):
        # evidence_calls items wrap their identity a level deeper (under
        # "call"), so the item's own top-level keys carry none; derivation
        # cannot invent one, so this still fails, now naming the item.
        source, archive, refusal, patch = _fixture()
        changed = copy.deepcopy(patch)
        changed["operations"][0]["array_guards"] = []
        with self.assertRaisesRegex(
            SemanticPatchError,
            r"array_guards_required:.*no_identity_key:/evidence_calls/1",
        ):
            _materialize(source, archive, refusal, changed)

    def test_add_without_guards_still_fails_even_crossing_array(self):
        source, archive, refusal, patch = _fixture()
        changed = copy.deepcopy(patch)
        # Drop the sibling ops entirely so nothing in this patch pins
        # /evidence_calls/1: the add must stand on its own here.
        changed["operations"] = [{
            "op": "add",
            "path": "/evidence_calls/1/call/new_field",
            "value": "x",
            "array_guards": [],
        }]
        with self.assertRaisesRegex(
            SemanticPatchError,
            r"array_guards_required:/evidence_calls/1/call/new_field$",
        ):
            _materialize(source, archive, refusal, changed)

    def test_add_derives_guard_from_a_sibling_pinned_array_item(self):
        # A sibling replace with a verified expected pre-image at
        # /research_agenda/candidates/1/selected already proves the host
        # addressed that exact array item; a second op adding a brand-new
        # key to the same item can reuse that item's own identity instead
        # of being refused for lacking a pre-image of its own.
        source, archive, refusal, patch, _base = _identity_array_fixture()
        changed = copy.deepcopy(patch)
        changed["operations"].append({
            "op": "add",
            "path": "/research_agenda/candidates/1/scout_candidate_id",
            "value": "scout-beta",
            "array_guards": [],
        })
        result = json.loads(
            _materialize(source, archive, refusal, changed).source_bytes
        )
        self.assertEqual(
            result["research_agenda"]["candidates"][1]["scout_candidate_id"],
            "scout-beta",
        )

    def test_add_without_any_sibling_pin_still_fails(self):
        source, archive, refusal, patch, _base = _identity_array_fixture()
        changed = copy.deepcopy(patch)
        # Only the add op; no sibling in this patch establishes a verified
        # pre-image anywhere under /research_agenda/candidates/1.
        changed["operations"] = [{
            "op": "add",
            "path": "/research_agenda/candidates/1/scout_candidate_id",
            "value": "scout-beta",
            "array_guards": [],
        }]
        with self.assertRaisesRegex(
            SemanticPatchError,
            r"array_guards_required:"
            r"/research_agenda/candidates/1/scout_candidate_id$",
        ):
            _materialize(source, archive, refusal, changed)
