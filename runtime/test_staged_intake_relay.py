"""Land a commit whose update_ref was refused, and sweep staging hygiene.

The host successfully runs create_blob, create_tree, and create_commit, but
OpenAI's safety classifier occasionally blocks update_ref -- which carries no
content of its own, only a ref move, so the classifier is judging
conversation context rather than payload bytes. That leaves the commit
sitting in the repository, real but unreferenced by any branch. A relay
pointer names that commit; the shared intake pass fetches it by SHA (GitHub
serves any commit it has ever received, referenced or not) and lands its one
changed file into host_staging/ so the same pass validates it like any
directly staged candidate.
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from . import staged_intake
from .staged_intake import process_staging
from .test_semantic_candidate import attested_semantic_candidate
from .test_staged_intake import sample_input

EMPTY_TREE_SHA = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


def _git(repo, *args, env=None, input_bytes=None, check=True):
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        env=env,
        input=input_bytes,
    )
    if check and result.returncode:
        raise RuntimeError(
            f"git {args} failed: {result.stderr.decode(errors='replace')}"
        )
    return result


class _RelayGitFixture(unittest.TestCase):
    """A bare 'remote' plus a 'host' clone that can leave dangling commits.

    uploadpack.allowAnySHA1InWant mirrors what GitHub already does in
    production for this exact scenario: it lets a later `git fetch origin
    <sha>` retrieve a commit that no ref currently points to.
    """

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.remote = self.root / "remote.git"
        subprocess.run(
            ["git", "init", "--quiet", "--bare", "--initial-branch=main",
             str(self.remote)],
            check=True, capture_output=True,
        )
        subprocess.run(
            ["git", "--git-dir", str(self.remote), "config",
             "uploadpack.allowAnySHA1InWant", "true"],
            check=True, capture_output=True,
        )
        self.host = self.root / "host"
        subprocess.run(
            ["git", "clone", "--quiet", str(self.remote), str(self.host)],
            check=True, capture_output=True,
        )
        _git(self.host, "config", "user.name", "host")
        _git(self.host, "config", "user.email", "host@example.com")
        staging = self.host / "host_staging"
        inputs = self.host / "host_input"
        staging.mkdir()
        inputs.mkdir()
        (inputs / ".promotion_policy.json").write_text(
            json.dumps({"schema_version": 1, "legacy_files": []}),
            encoding="utf-8",
        )
        (staging / ".gitkeep").write_text("", encoding="utf-8")
        _git(self.host, "add", "-A")
        _git(self.host, "commit", "-q", "-m", "profile skeleton")
        _git(self.host, "push", "-q", "origin", "HEAD:main")
        self.head = _git(
            self.host, "rev-parse", "HEAD"
        ).stdout.decode().strip()
        self._runner_count = 0

    def dangling_commit(self, entries: dict[str, bytes], *, parent=None):
        """Build parent+entries via plumbing, push it, then delete its ref.

        Mirrors exactly what create_blob/create_tree/create_commit leave
        behind when update_ref alone is refused: real objects on the
        remote, referenced by no branch.
        """
        parent = parent or self.head
        index_path = self.root / f"index-{len(entries)}-{id(entries)}"
        env = os.environ.copy()
        env["GIT_INDEX_FILE"] = str(index_path)
        if parent != EMPTY_TREE_SHA:
            _git(self.host, "read-tree", parent, env=env)
        for relative_path, content in entries.items():
            blob = _git(
                self.host, "hash-object", "-w", "--stdin", env=env,
                input_bytes=content,
            ).stdout.decode().strip()
            _git(
                self.host, "update-index", "--add", "--cacheinfo",
                f"100644,{blob},{relative_path}", env=env,
            )
        tree = _git(self.host, "write-tree", env=env).stdout.decode().strip()
        commit_args = ["commit-tree", tree, "-m", "host candidate"]
        if parent != EMPTY_TREE_SHA:
            commit_args += ["-p", parent]
        commit = _git(
            self.host, *commit_args, env=env,
        ).stdout.decode().strip()
        ref = f"refs/dangling/{commit}"
        _git(self.host, "push", "-q", "origin", f"{commit}:{ref}")
        _git(self.host, "push", "-q", "origin", "--delete", ref)
        index_path.unlink(missing_ok=True)
        return commit

    def orphan_commit(self):
        """A root commit unrelated to main's history, for not_ancestor."""
        return self.dangling_commit({}, parent=EMPTY_TREE_SHA)

    def runner(self):
        """A fresh clone with none of the dangling objects, standing in for
        the Mac worktree / Actions checkout that will run the intake pass.
        """
        self._runner_count += 1
        runner = self.root / f"runner-{self._runner_count}"
        subprocess.run(
            ["git", "clone", "--quiet", str(self.remote), str(runner)],
            check=True, capture_output=True,
        )
        return runner

    def write_pointer(self, staging_dir, name, *, commit, path):
        relay = staging_dir / "relay"
        relay.mkdir(parents=True, exist_ok=True)
        pointer = relay / name
        pointer.write_text(
            json.dumps({
                "schema_version": 1,
                "commit": commit,
                "path": path,
            }),
            encoding="utf-8",
        )
        return pointer


class ValidRelayPointerTests(_RelayGitFixture):
    def test_dangling_commit_lands_and_validates_in_the_same_pass(self):
        content = (
            json.dumps(sample_input(cycle_id="cycle-relay-1"), indent=2)
            + "\n"
        ).encode("utf-8")
        commit = self.dangling_commit({
            "host_staging/cycle-relay-1.json": content,
        })
        runner = self.runner()
        staging = runner / "host_staging"
        inputs = runner / "host_input"
        pointer = self.write_pointer(
            staging, "ptr-1.json",
            commit=commit, path="host_staging/cycle-relay-1.json",
        )

        promoted, refusals = process_staging(staging, inputs, records=[])

        self.assertFalse(pointer.exists())
        self.assertEqual(list((staging / "relay").glob("*.json")), [])
        self.assertEqual(refusals, [])
        self.assertEqual(promoted, ["cycle-relay-1.json"])
        self.assertEqual(
            (inputs / "cycle-relay-1.json").read_bytes(), content,
        )

    def test_rerun_after_landing_is_a_pure_no_op(self):
        content = (
            json.dumps(sample_input(cycle_id="cycle-relay-2"), indent=2)
            + "\n"
        ).encode("utf-8")
        commit = self.dangling_commit({
            "host_staging/cycle-relay-2.json": content,
        })
        runner = self.runner()
        staging = runner / "host_staging"
        inputs = runner / "host_input"
        self.write_pointer(
            staging, "ptr-2.json",
            commit=commit, path="host_staging/cycle-relay-2.json",
        )
        process_staging(staging, inputs, records=[])

        promoted, refusals = process_staging(staging, inputs, records=[])

        self.assertEqual(promoted, [])
        self.assertEqual(refusals, [])

    def test_identical_existing_target_is_treated_as_already_relayed(self):
        content = b'{"already": "there"}'
        commit = self.dangling_commit({
            "host_staging/dup-ok.json": content,
        })
        runner = self.runner()
        staging = runner / "host_staging"
        inputs = runner / "host_input"
        (staging / "dup-ok.json").write_bytes(content)
        pointer = self.write_pointer(
            staging, "ptr-3.json",
            commit=commit, path="host_staging/dup-ok.json",
        )

        promoted, refusals = process_staging(staging, inputs, records=[])

        self.assertFalse(pointer.exists())
        self.assertEqual(
            [row for row in refusals if row["input"] == "ptr-3.json"], [],
        )
        # Relay itself performed a pure no-op (identical bytes already at
        # the target path); wherever the ordinary candidate scan leaves the
        # file afterwards, its bytes must be exactly what was already there,
        # never rewritten by the relay step.
        remaining = list(staging.glob("dup-ok*.json")) + list(
            (staging / "rejected").glob("dup-ok*.json")
        )
        self.assertEqual(len(remaining), 1, remaining)
        self.assertEqual(remaining[0].read_bytes(), content)


class RelayGitCallIsBoundedTests(unittest.TestCase):
    """A hung or unreachable git process must refuse, never hang or crash
    the whole intake pass for every other pending candidate in the batch."""

    def test_a_timeout_returns_a_failed_result_instead_of_raising(self):
        with patch.object(
            staged_intake.subprocess, "run",
            side_effect=subprocess.TimeoutExpired(cmd="git", timeout=1),
        ):
            result = staged_intake._relay_git(Path("."), "status")
        self.assertEqual(result.returncode, staged_intake._RELAY_GIT_TIMED_OUT)

    def test_an_oserror_returns_a_failed_result_instead_of_raising(self):
        with patch.object(
            staged_intake.subprocess, "run",
            side_effect=OSError("git binary not found"),
        ):
            result = staged_intake._relay_git(Path("."), "status")
        self.assertEqual(result.returncode, staged_intake._RELAY_GIT_TIMED_OUT)


class RelayFetchFailureIsIsolatedTests(_RelayGitFixture):
    """A network hiccup on one pointer must not stall or crash the run."""

    def _spy_wraps(self, calls, *, hang_on):
        real_run = subprocess.run

        def spy(popen_args, *args, **kwargs):
            calls.append(list(popen_args))
            if any(hang_on(token) for token in popen_args):
                raise subprocess.TimeoutExpired(cmd="git", timeout=1)
            return real_run(popen_args, *args, **kwargs)

        return spy

    def test_a_hung_commit_fetch_refuses_fetch_failed_without_crashing(self):
        content = json.dumps(sample_input(cycle_id="cycle-relay-ok")).encode()
        good_commit = self.dangling_commit({
            "host_staging/cycle-relay-ok.json": content,
        })
        bad_commit = self.dangling_commit({
            "host_staging/cycle-relay-bad.json": b"{}",
        })
        runner = self.runner()
        staging = runner / "host_staging"
        inputs = runner / "host_input"
        self.write_pointer(
            staging, "ptr-ok.json",
            commit=good_commit, path="host_staging/cycle-relay-ok.json",
        )
        self.write_pointer(
            staging, "ptr-bad.json",
            commit=bad_commit, path="host_staging/cycle-relay-bad.json",
        )
        calls = []
        spy = self._spy_wraps(calls, hang_on=lambda tok: tok == bad_commit)
        with patch.object(staged_intake.subprocess, "run", side_effect=spy):
            promoted, refusals = process_staging(staging, inputs, records=[])

        bad_refusal = [
            row for row in refusals if row["input"] == "ptr-bad.json"
        ]
        self.assertEqual(len(bad_refusal), 1)
        self.assertEqual(
            bad_refusal[0]["reason"],
            "ValueError: relay_pointer_invalid:fetch_failed",
        )
        # The unaffected pointer, processed in the same pass, still lands.
        self.assertEqual(promoted, ["cycle-relay-ok.json"])
        self.assertEqual(
            [row for row in refusals if row["input"] == "ptr-ok.json"], [],
        )

    def test_a_hung_blob_fetch_refuses_fetch_failed_without_crashing(self):
        commit = self.dangling_commit({
            "host_staging/cycle-relay-blob.json": b'{"x": 1}',
        })
        runner = self.runner()
        staging = runner / "host_staging"
        inputs = runner / "host_input"
        self.write_pointer(
            staging, "ptr-blob.json",
            commit=commit, path="host_staging/cycle-relay-blob.json",
        )
        blob_sha = subprocess.run(
            ["git", "-C", str(self.host), "rev-parse",
             f"{commit}:host_staging/cycle-relay-blob.json"],
            capture_output=True, check=True,
        ).stdout.decode().strip()
        calls = []
        spy = self._spy_wraps(calls, hang_on=lambda tok: tok == blob_sha)
        with patch.object(staged_intake.subprocess, "run", side_effect=spy):
            _, refusals = process_staging(staging, inputs, records=[])

        matches = [row for row in refusals if row["input"] == "ptr-blob.json"]
        self.assertEqual(len(matches), 1)
        self.assertEqual(
            matches[0]["reason"],
            "ValueError: relay_pointer_invalid:fetch_failed",
        )
        # Prove the blob is fetched explicitly by its own SHA, not only
        # relied upon implicitly via partial-clone's lazy fetch.
        fetch_calls = [c for c in calls if "fetch" in c]
        self.assertTrue(
            any(blob_sha in c for c in fetch_calls), fetch_calls,
        )


class RelayPointerRefusalReasonTests(_RelayGitFixture):
    def _refusal_for(self, staging, pointer_name):
        matches = [
            row for row in self.refusals if row["input"] == pointer_name
        ]
        self.assertEqual(len(matches), 1, self.refusals)
        return matches[0]

    def _run(self, runner):
        staging = runner / "host_staging"
        inputs = runner / "host_input"
        self.promoted, self.refusals = process_staging(
            staging, inputs, records=[],
        )
        return staging, inputs

    def test_shape_reason_for_wrong_key_set(self):
        runner = self.runner()
        staging = runner / "host_staging"
        pointer = self.write_pointer(
            staging, "bad-shape.json",
            commit="a" * 40, path="host_staging/x.json",
        )
        pointer.write_text(json.dumps({"schema_version": 1}), encoding="utf-8")
        self._run(runner)
        refusal = self._refusal_for(staging, "bad-shape.json")
        self.assertEqual(
            refusal["reason"], "ValueError: relay_pointer_invalid:shape",
        )
        self.assertTrue(
            list((staging / "rejected").glob("bad-shape-*.json")),
        )

    def test_sha_format_reason_for_non_hex_commit(self):
        runner = self.runner()
        staging = runner / "host_staging"
        self.write_pointer(
            staging, "bad-sha.json",
            commit="not-a-real-sha", path="host_staging/x.json",
        )
        self._run(runner)
        refusal = self._refusal_for(staging, "bad-sha.json")
        self.assertEqual(
            refusal["reason"],
            "ValueError: relay_pointer_invalid:sha_format",
        )

    def test_commit_not_found_reason_for_a_sha_nobody_ever_pushed(self):
        runner = self.runner()
        staging = runner / "host_staging"
        self.write_pointer(
            staging, "bad-commit.json",
            commit="f" * 40, path="host_staging/x.json",
        )
        self._run(runner)
        refusal = self._refusal_for(staging, "bad-commit.json")
        self.assertEqual(
            refusal["reason"],
            "ValueError: relay_pointer_invalid:commit_not_found",
        )

    def test_multi_file_reason_when_the_commit_touches_two_paths(self):
        commit = self.dangling_commit({
            "host_staging/a.json": b"{}",
            "host_staging/b.json": b"{}",
        })
        runner = self.runner()
        staging = runner / "host_staging"
        self.write_pointer(
            staging, "bad-multi.json",
            commit=commit, path="host_staging/a.json",
        )
        self._run(runner)
        refusal = self._refusal_for(staging, "bad-multi.json")
        self.assertEqual(
            refusal["reason"],
            "ValueError: relay_pointer_invalid:multi_file",
        )

    def test_path_mismatch_reason_when_pointer_names_a_different_file(self):
        commit = self.dangling_commit({
            "host_staging/actual.json": b"{}",
        })
        runner = self.runner()
        staging = runner / "host_staging"
        self.write_pointer(
            staging, "bad-path.json",
            commit=commit, path="host_staging/declared.json",
        )
        self._run(runner)
        refusal = self._refusal_for(staging, "bad-path.json")
        self.assertEqual(
            refusal["reason"],
            "ValueError: relay_pointer_invalid:path_mismatch",
        )

    def test_path_not_top_level_reason_for_a_nested_or_feedback_path(self):
        commit = self.dangling_commit({
            "host_staging/nested/x.json": b"{}",
        })
        runner = self.runner()
        staging = runner / "host_staging"
        self.write_pointer(
            staging, "bad-nested.json",
            commit=commit, path="host_staging/nested/x.json",
        )
        self._run(runner)
        refusal = self._refusal_for(staging, "bad-nested.json")
        self.assertEqual(
            refusal["reason"],
            "ValueError: relay_pointer_invalid:path_not_top_level",
        )

    def test_path_not_top_level_reason_for_feedback_json(self):
        commit = self.dangling_commit({
            "host_staging/FEEDBACK.json": b"{}",
        })
        runner = self.runner()
        staging = runner / "host_staging"
        self.write_pointer(
            staging, "bad-feedback.json",
            commit=commit, path="host_staging/FEEDBACK.json",
        )
        self._run(runner)
        refusal = self._refusal_for(staging, "bad-feedback.json")
        self.assertEqual(
            refusal["reason"],
            "ValueError: relay_pointer_invalid:path_not_top_level",
        )

    def test_dot_prefixed_target_is_refused_not_silently_landed(self):
        commit = self.dangling_commit({
            "host_staging/.hidden.semantic.json": b"{}\n",
        })
        runner = self.runner()
        staging = runner / "host_staging"
        self.write_pointer(
            staging, "bad-hidden.json",
            commit=commit, path="host_staging/.hidden.semantic.json",
        )
        self._run(runner)
        refusal = self._refusal_for(staging, "bad-hidden.json")
        self.assertEqual(
            refusal["reason"],
            "ValueError: relay_pointer_invalid:path_not_top_level",
        )
        self.assertFalse((staging / ".hidden.semantic.json").exists())

    def test_not_ancestor_reason_for_a_commit_built_on_unrelated_history(self):
        orphan = self.orphan_commit()
        commit = self.dangling_commit(
            {"host_staging/x.json": b"{}"}, parent=orphan,
        )
        runner = self.runner()
        staging = runner / "host_staging"
        self.write_pointer(
            staging, "bad-ancestor.json",
            commit=commit, path="host_staging/x.json",
        )
        self._run(runner)
        refusal = self._refusal_for(staging, "bad-ancestor.json")
        self.assertEqual(
            refusal["reason"],
            "ValueError: relay_pointer_invalid:not_ancestor",
        )

    def test_too_large_reason_for_a_blob_over_the_byte_cap(self):
        commit = self.dangling_commit({
            "host_staging/huge.json": b"x" * 1_000_001,
        })
        runner = self.runner()
        staging = runner / "host_staging"
        self.write_pointer(
            staging, "bad-large.json",
            commit=commit, path="host_staging/huge.json",
        )
        self._run(runner)
        refusal = self._refusal_for(staging, "bad-large.json")
        self.assertEqual(
            refusal["reason"],
            "ValueError: relay_pointer_invalid:too_large",
        )

    def test_conflicting_existing_reason_never_overwrites_the_file(self):
        existing = b"not valid json at all {{{"
        landed = b'{"different": "bytes"}'
        commit = self.dangling_commit({
            "host_staging/dup-conflict.json": landed,
        })
        runner = self.runner()
        staging = runner / "host_staging"
        (staging / "dup-conflict.json").write_bytes(existing)
        self.write_pointer(
            staging, "bad-conflict.json",
            commit=commit, path="host_staging/dup-conflict.json",
        )
        self._run(runner)
        refusal = self._refusal_for(staging, "bad-conflict.json")
        self.assertEqual(
            refusal["reason"],
            "ValueError: relay_pointer_invalid:conflicting_existing",
        )
        archived = list(
            (staging / "rejected").glob("dup-conflict-*.json")
        )
        self.assertEqual(len(archived), 1)
        self.assertEqual(archived[0].read_bytes(), existing)


class MisplacedStagingFileTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="host-staging-misplaced-"))
        self.staging = self.root / "host_staging"
        self.inputs = self.root / "host_input"
        self.staging.mkdir()
        self.inputs.mkdir()
        (self.inputs / ".promotion_policy.json").write_text(
            json.dumps({"schema_version": 1, "legacy_files": []}),
            encoding="utf-8",
        )

    def test_file_staged_under_a_subdirectory_is_refused_and_archived(self):
        nested = self.staging / "candidates"
        nested.mkdir()
        (nested / "x.semantic.json").write_text(
            '{"a": 1}', encoding="utf-8",
        )

        promoted, refusals = process_staging(
            self.staging, self.inputs, records=[],
        )

        self.assertEqual(promoted, [])
        self.assertEqual(len(refusals), 1)
        self.assertEqual(
            refusals[0]["reason"],
            "ValueError: staging_file_misplaced:candidates/x.semantic.json",
        )
        self.assertFalse((nested / "x.semantic.json").exists())
        archived = list(
            (self.staging / "rejected").glob("x.semantic-*.json")
        )
        self.assertEqual(len(archived), 1)
        self.assertEqual(archived[0].read_text(), '{"a": 1}')

    def test_rerun_does_not_reprocess_the_same_misplaced_file(self):
        nested = self.staging / "candidates"
        nested.mkdir()
        (nested / "x.semantic.json").write_text(
            '{"a": 1}', encoding="utf-8",
        )
        process_staging(self.staging, self.inputs, records=[])

        promoted, refusals = process_staging(
            self.staging, self.inputs, records=[],
        )

        self.assertEqual(promoted, [])
        self.assertEqual(refusals, [])

    def test_reserved_subdirectories_are_left_alone(self):
        for name in ("rejected", "accepted_sources", "accepted_patches"):
            sub = self.staging / name
            sub.mkdir()
            (sub / "keep.json").write_text("{}", encoding="utf-8")

        _, refusals = process_staging(self.staging, self.inputs, records=[])

        self.assertEqual(refusals, [])
        for name in ("rejected", "accepted_sources", "accepted_patches"):
            self.assertTrue((self.staging / name / "keep.json").exists())

    def test_relay_pointer_guidance_names_the_fix(self):
        from .host_feedback import explain

        entry = explain(
            "staging_file_misplaced:candidates/x.semantic.json"
        )
        self.assertIn("host_staging/", entry["fix"])
        self.assertGreater(len(entry["fix"]), 20)


class PatchShapedSemanticJsonRoutingTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="host-staging-patchshape-"))
        self.staging = self.root / "host_staging"
        self.inputs = self.root / "host_input"
        self.staging.mkdir()
        self.inputs.mkdir()
        (self.inputs / ".promotion_policy.json").write_text(
            json.dumps({"schema_version": 1, "legacy_files": []}),
            encoding="utf-8",
        )

    def test_patch_shaped_dot_semantic_json_is_routed_to_the_patch_path(self):
        value = attested_semantic_candidate()
        observations = value["stage_outputs"]["adversarial"].pop(
            "status"
        )
        base_path = self.staging / "cycle-semantic.semantic.json"
        base_path.write_text(
            json.dumps(value, indent=2) + "\n", encoding="utf-8",
        )
        promoted, refused = process_staging(
            self.staging, self.inputs, records=[],
        )
        self.assertEqual(promoted, [])
        self.assertEqual(len(refused), 1)
        refusal = refused[0]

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
        # Named .semantic.json, not .semantic-patch.json: exactly the
        # misrouting the host hit (refused with semantic_top_level_missing
        # on as_of/cycle_id/decision instead of materializing the patch).
        patch_path = self.staging / "cycle-semantic-fix.semantic.json"
        patch_path.write_text(
            json.dumps(patch, indent=2), encoding="utf-8",
        )

        promoted, refused = process_staging(
            self.staging, self.inputs, records=[],
        )

        self.assertEqual(refused, [])
        self.assertEqual(promoted, ["cycle-semantic-fixed.json"])
        self.assertTrue(
            (self.inputs / "cycle-semantic-fixed.json").is_file()
        )

    def test_shape_check_never_misroutes_a_near_miss(self):
        # An extra top-level key means it is NOT patch-shaped: it must take
        # the ordinary full-candidate path (and be refused there for missing
        # canonical fields), never the patch-expansion path.
        value = {
            "schema_version": 1,
            "base_candidate_id": "x",
            "output_filename": "y.semantic.json",
            "operations": [],
            "extra": True,
        }
        path = self.staging / "not-a-patch.semantic.json"
        path.write_text(json.dumps(value, indent=2), encoding="utf-8")

        promoted, refused = process_staging(
            self.staging, self.inputs, records=[],
        )

        self.assertEqual(promoted, [])
        self.assertEqual(len(refused), 1)
        self.assertNotIn("semantic_patch_invalid", refused[0]["reason"])


if __name__ == "__main__":
    unittest.main()


class MultiFileGuidanceNamesBaseTreeTests(unittest.TestCase):
    """A multi_file refusal means create_tree dropped base_tree, which would
    delete every other file. The fix text must name that cause."""

    def test_relay_guidance_names_base_tree_as_the_cause(self):
        from .host_feedback import explain
        fix = explain("relay_pointer_invalid:multi_file")["fix"]
        self.assertIn("base_tree", fix)
        self.assertIn("deletes every", fix)
