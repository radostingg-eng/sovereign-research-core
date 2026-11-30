from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from runtime import git_path_history
from runtime.git_path_history import GitPathHistory, run_log_command


class _Repo:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.clock = 1_700_000_000
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "test@example.com")
        self.git("config", "user.name", "Test")

    def git(self, *args: str, check: bool = True) -> str:
        env = {
            **os.environ,
            "GIT_AUTHOR_DATE": f"{self.clock} +0000",
            "GIT_COMMITTER_DATE": f"{self.clock} +0000",
        }
        return subprocess.run(
            ["git", *args],
            cwd=self.root,
            env=env,
            check=check,
            capture_output=True,
            text=True,
        ).stdout

    def write(self, relative: str, text: str) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def remove(self, relative: str) -> None:
        (self.root / relative).unlink()

    def commit(self, message: str, *, seconds: int = 60) -> None:
        self.clock += seconds
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)

    def merge(self, branch: str, message: str, edits: dict[str, str]) -> None:
        self.clock += 60
        # Conflicts are expected; the edits resolve them.
        self.git("merge", "-q", "--no-ff", "--no-commit", branch, check=False)
        for relative, text in edits.items():
            self.write(relative, text)
        self.commit(message, seconds=0)


def _history(repo: _Repo) -> _Repo:
    """Linear changes, deletions, side branches, diverting and evil merges."""
    repo.write("host_input/root.json", "root\n")
    repo.write("base.txt", "base\n")
    repo.commit("root has an input")
    repo.write("host_input/a.json", "a1\n")
    repo.write("host_staging/a.semantic.json", "staged a\n")
    repo.write("host_input/c.json", "c1\n")
    repo.commit("add a and c")
    repo.git("checkout", "-q", "-b", "side")
    repo.write("host_input/side.json", "side\n")
    repo.commit("side adds an input")
    repo.write("host_input/a.json", "a2 from side\n")
    repo.write("host_input/c.json", "c from side\n")
    # Older than its parent: walks must not depend on commit dates.
    repo.commit("side edits a and c", seconds=-3600)
    repo.git("checkout", "-q", "main")
    repo.write("host_input/b.json", "b1\n")
    repo.write("host_input/c.json", "c from main\n")
    repo.commit("main adds b and edits c")
    repo.remove("host_input/b.json")
    repo.commit("main deletes b")
    # a.json comes only from side (a diverting merge); c.json is resolved to
    # content neither side had (the merge differs from every parent).
    repo.merge("side", "merge side", {"host_input/c.json": "c resolved\n"})
    repo.write("host_input/b.json", "b again\n")
    repo.write("host_staging/b.semantic.json", "staged b\n")
    repo.commit("re-add b")
    repo.git("checkout", "-q", "-b", "evil")
    repo.commit("empty side commit")
    repo.git("checkout", "-q", "main")
    repo.write("notes.txt", "unrelated\n")
    repo.commit("unrelated main commit")
    repo.merge(
        "evil",
        "evil merge adds an input",
        {"host_input/evil.json": "evil\n"},
    )
    repo.write("host_input/dir.json/inner", "nested\n")
    repo.commit("a directory named like an input")
    repo.write("host_input/a.json", "a3\n")
    repo.commit("main edits a")
    return repo


_PATHS = (
    "host_input/root.json",
    "host_input/a.json",
    "host_input/b.json",
    "host_input/c.json",
    "host_input/side.json",
    "host_input/evil.json",
    "host_input/dir.json",
    "host_input/never.json",
    "host_staging/a.semantic.json",
    "host_staging/b.semantic.json",
    "host_staging/never.semantic.json",
)


class GitPathHistoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="git-path-history-")
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)

    def _assert_matches_git(self, root: Path, paths=_PATHS) -> dict:
        history = GitPathHistory.load(root, paths)
        self.assertIsNotNone(history)
        answers = {}
        for path in paths:
            for added in (False, True):
                fast = history.log_stdout(path, added=added)
                real = run_log_command(root, path, added=added)
                self.assertEqual(real.returncode, 0)
                answers[(path, added)] = fast
                if fast is not None:
                    self.assertEqual(fast, real.stdout, (path, added))
                self.assertEqual(
                    history.log_result(path, added=added),
                    (real.returncode, real.stdout),
                    (path, added),
                )
        return answers

    def test_replay_matches_git_and_falls_back_where_it_cannot(self) -> None:
        repo = _history(_Repo(self.base))

        answers = self._assert_matches_git(repo.root)

        replayed = {key for key, value in answers.items() if value is not None}
        # Diverting merges, deletions, re-additions and side-branch additions
        # are replayed; the git walk answers them without a subprocess.
        for key in (
            ("host_input/a.json", False),
            ("host_input/a.json", True),
            ("host_input/b.json", True),
            ("host_input/c.json", False),
            ("host_input/side.json", True),
            ("host_input/evil.json", False),
            ("host_input/never.json", True),
            ("host_staging/b.semantic.json", True),
        ):
            self.assertIn(key, replayed)
        self.assertIn("re-add b", answers[("host_input/b.json", True)])
        self.assertIn("side adds", answers[("host_input/side.json", True)])
        self.assertIn("merge side", answers[("host_input/c.json", False)])
        # An addition in a root commit depends on log.showRoot, a merge that
        # differs from every parent forks the --diff-filter=A walk, and a
        # pathspec that is also a directory matches its children.
        for key in (
            ("host_input/root.json", True),
            ("host_input/c.json", True),
            ("host_input/evil.json", True),
            ("host_input/dir.json", False),
            ("host_input/dir.json", True),
        ):
            self.assertIsNone(answers[key], key)

    def test_profile_root_below_the_repository_top(self) -> None:
        repo = _Repo(self.base)
        repo.write("base.txt", "base\n")
        repo.commit("root")
        repo.write("profile/host_input/a.json", "a1\n")
        repo.write("host_input/a.json", "outside the profile\n")
        repo.commit("add")
        repo.write("profile/host_input/a.json", "a2\n")
        repo.commit("edit")
        repo.write("host_input/a.json", "outside again\n")
        repo.commit("outside edit")

        answers = self._assert_matches_git(
            repo.root / "profile",
            ("host_input/a.json",),
        )

        self.assertIn("edit", answers[("host_input/a.json", False)])
        self.assertIn("add", answers[("host_input/a.json", True)])

    def test_path_not_preloaded_falls_back_to_git(self) -> None:
        # A path that appears after load (e.g. a checkout racing the glob)
        # must never read as "never committed".
        repo = _Repo(self.base)
        repo.write("base.txt", "base\n")
        repo.commit("root")
        repo.write("host_input/a.json", "a\n")
        repo.write("host_input/late.json", "late\n")
        repo.commit("add both")
        history = GitPathHistory.load(repo.root, ("host_input/a.json",))
        self.assertIsNone(history.log_stdout("host_input/late.json", added=False))
        for added in (False, True):
            expected = run_log_command(repo.root, "host_input/late.json", added=added)
            self.assertEqual(
                history.log_result("host_input/late.json", added=added),
                (expected.returncode, expected.stdout),
            )
            self.assertIn("add both", expected.stdout)

    def test_two_subprocesses_answer_every_supported_path(self) -> None:
        repo = _history(_Repo(self.base))
        calls = []
        real_run = subprocess.run

        def counting_run(*args, **kwargs):
            calls.append(args[0])
            return real_run(*args, **kwargs)

        with mock.patch.object(git_path_history.subprocess, "run", counting_run):
            history = GitPathHistory.load(repo.root, _PATHS)
            for path in ("host_input/a.json", "host_input/b.json"):
                history.log_result(path, added=False)
                history.log_result(path, added=True)

        self.assertEqual([command[1] for command in calls], ["config", "log"])

    def test_configuration_that_changes_single_path_logs_is_not_replayed(
        self,
    ) -> None:
        repo = _history(_Repo(self.base))
        repo.git("config", "log.follow", "true")

        self.assertIsNone(GitPathHistory.load(repo.root, _PATHS))

    def test_unborn_or_missing_repository_falls_back(self) -> None:
        self.assertIsNone(GitPathHistory.load(self.base, _PATHS))
        _Repo(self.base)
        self.assertIsNone(GitPathHistory.load(self.base, _PATHS))


if __name__ == "__main__":
    unittest.main()
