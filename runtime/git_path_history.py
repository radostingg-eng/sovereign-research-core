"""Answer many single-path ``git log -1`` questions from one history read.

The schedule watchdog asks git two questions per host input: the newest
commit touching the file (``git log -1 -- <path>``) and the commit that added
its staged source (``git log -1 --diff-filter=A -- <path>``). One subprocess
per question was about 280 subprocesses and 10 s per pass.

GitPathHistory reads the whole history once (every commit, its parents and its
first-parent raw diff under the watched directories) and replays git's own
walk for each path:

* With one pathspec and no ``--follow``, ``git log`` simplifies history: a
  commit whose path entry equals its first parent's is skipped and only that
  parent is followed; a merge that equals a later parent instead follows only
  that parent; anything else is shown. Until a commit is shown the walk is a
  single chain, so ``-1`` never depends on commit-date ordering.
* ``--diff-filter=A`` keeps walking past shown commits whose diff has no
  addition. Merges never show a diff (no ``-m``), so a merge that differs from
  every parent would fork the walk into a date-ordered queue. That case, a
  root commit that has the path (its diff depends on ``log.showRoot``) and any
  path or configuration this replay does not model fall back to running the
  original command for that path, so every answer is byte-for-byte what the
  subprocess would have printed.
"""
from __future__ import annotations

import io
import os
import subprocess
from bisect import bisect_left
from pathlib import Path
from typing import Iterable, Mapping

LOG_FORMAT = "%H%x00%ae%x00%cI%x00%s"
_DUMP_FORMAT = "%H%x00%P%x00%ct%x00%ae%x00%cI%x00%s"
_HEX = frozenset(b"0123456789abcdef")
# Pathspec characters git treats as wildcards or escapes.
_PATHSPEC_SPECIAL = frozenset("*?[\\")
# Environment that changes how git matches pathspecs.
_PATHSPEC_ENV = ("GIT_ICASE_PATHSPECS", "GIT_GLOB_PATHSPECS")


class _Unsupported(Exception):
    """The replay cannot vouch for an answer; ask git directly."""


def log_command(relative_path: str, *, added: bool) -> list[str]:
    """The single-path command whose output GitPathHistory reproduces."""
    command = ["git", "log", "-1"]
    if added:
        command.append("--diff-filter=A")
    return [*command, f"--format={LOG_FORMAT}", "--", relative_path]


def run_log_command(
    root: Path,
    relative_path: str,
    *,
    added: bool,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        log_command(relative_path, added=added),
        cwd=root,
        text=True,
        capture_output=True,
    )


def _text_mode(data: bytes) -> str:
    """Decode exactly as ``subprocess.run(..., text=True)`` decodes stdout."""
    wrapper = io.TextIOWrapper(io.BytesIO())
    text = data.decode(wrapper.encoding, wrapper.errors)
    return text.replace("\r\n", "\n").replace("\r", "\n")


class _Commit:
    __slots__ = ("parents", "header")

    def __init__(self, parents: tuple[bytes, ...], header: bytes) -> None:
        self.parents = parents
        self.header = header


def _is_oid(value: bytes) -> bool:
    return len(value) in (40, 64) and _HEX.issuperset(value)


def _supported_path(relative_path: str) -> bool:
    return (
        bool(relative_path)
        and relative_path.isascii()
        and relative_path.isprintable()
        and not relative_path.startswith((":", "/"))
        and not relative_path.endswith("/")
        and not _PATHSPEC_SPECIAL.intersection(relative_path)
        and "//" not in relative_path
        and all(
            part not in ("", ".", "..")
            for part in relative_path.split("/")
        )
    )


class GitPathHistory:
    """One parsed history, queried per path."""

    def __init__(
        self,
        root: Path,
        head: bytes | None,
        commits: Mapping[bytes, _Commit],
        changes: Mapping[bytes, dict[bytes, tuple[bytes, bytes] | None]],
        nested: set[bytes],
        wanted: frozenset[bytes] = frozenset(),
    ) -> None:
        self.root = root
        # Only preloaded paths have their changes recorded; any other path
        # would read as never committed, so it must take the subprocess.
        self._wanted = wanted
        self._head = head
        self._commits = commits
        # path -> {commit: entry after that commit's first-parent diff}, where
        # an entry is (mode, object id) or None for a deletion.
        self._changes = changes
        self._nested = nested
        self._entry_memo: dict[tuple[bytes, bytes], tuple[bytes, bytes] | None] = {}
        # HEAD's first-parent chain, so a walk can jump straight to the next
        # commit on it that touches the path: every commit in between equals
        # its first parent there, and the walk would only step through it.
        self._chain: list[bytes] = []
        current = head
        while current is not None:
            self._chain.append(current)
            parents = commits[current].parents
            current = parents[0] if parents else None
        self._chain_index = {sha: index for index, sha in enumerate(self._chain)}
        self._chain_changes: dict[bytes, list[int]] = {}

    @classmethod
    def load(
        cls,
        root: Path | str,
        relative_paths: Iterable[str],
    ) -> "GitPathHistory | None":
        """Read history once, or None when only the subprocess can answer."""
        root = Path(root)
        if any(os.environ.get(name) for name in _PATHSPEC_ENV):
            return None
        wanted = sorted({
            path for path in relative_paths if _supported_path(path)
        })
        if not wanted:
            return None
        try:
            config = subprocess.run(
                [
                    "git", "config", "--get-regexp",
                    r"^log\.(follow|showsignature)$",
                ],
                cwd=root,
                capture_output=True,
            )
            # Exit 1 means neither key is set; anything else changes or may
            # change what the single-path command prints.
            if config.returncode != 1 or config.stdout:
                return None
            directories = sorted({path.rpartition("/")[0] or "." for path in wanted})
            dump = subprocess.run(
                [
                    "git", "log", "-z", "--full-history", "--sparse",
                    "--no-renames", "--no-abbrev", "--raw", "--root",
                    "--diff-merges=first-parent", "--relative",
                    f"--format={_DUMP_FORMAT}", "HEAD", "--", *directories,
                ],
                cwd=root,
                capture_output=True,
            )
            if dump.returncode != 0:
                return None
            return cls._parse(root, dump.stdout, {
                path.encode("ascii") for path in wanted
            })
        except (OSError, ValueError, _Unsupported):
            return None

    @classmethod
    def _parse(
        cls,
        root: Path,
        data: bytes,
        wanted: set[bytes],
    ) -> "GitPathHistory":
        fields = data.split(b"\0")
        if fields and fields[-1] == b"":
            fields.pop()
        commits: dict[bytes, _Commit] = {}
        changes: dict[bytes, dict[bytes, tuple[bytes, bytes] | None]] = {}
        nested: set[bytes] = set()
        prefixes = {path + b"/": path for path in wanted}
        head: bytes | None = None
        index = 0
        total = len(fields)
        while index < total:
            if index + 6 > total:
                raise _Unsupported("truncated_header")
            sha, parents, date, email, committed, subject = fields[index:index + 6]
            index += 6
            if not _is_oid(sha) or sha in commits or not date.isdigit():
                raise _Unsupported("bad_header")
            parent_ids = tuple(parents.split(b" ")) if parents else ()
            if not all(_is_oid(parent) for parent in parent_ids):
                raise _Unsupported("bad_parents")
            commits[sha] = _Commit(
                parent_ids,
                b"\0".join((sha, email, committed, subject)),
            )
            if head is None:
                head = sha
            if index < total and fields[index].startswith(b"\n:"):
                fields[index] = fields[index][1:]
            while index < total and fields[index].startswith(b":"):
                if index + 1 >= total:
                    raise _Unsupported("truncated_raw")
                meta = fields[index][1:].split(b" ")
                path = fields[index + 1]
                index += 2
                if len(meta) != 5 or len(meta[4]) != 1:
                    raise _Unsupported("bad_raw")
                _old_mode, new_mode, _old_id, new_id, status = meta
                if path in wanted:
                    if status == b"D":
                        entry = None
                    elif status in b"AMT":
                        entry = (new_mode, new_id)
                    else:
                        raise _Unsupported("bad_status")
                    changes.setdefault(path, {})[sha] = entry
                    continue
                cut = path.find(b"/")
                while cut != -1:
                    owner = prefixes.get(path[:cut + 1])
                    if owner is not None:
                        nested.add(owner)
                    cut = path.find(b"/", cut + 1)
        for commit in commits.values():
            if any(parent not in commits for parent in commit.parents):
                raise _Unsupported("missing_parent")
        return cls(root, head, commits, changes, nested, frozenset(wanted))

    def _chain_positions(self, path: bytes) -> list[int]:
        """Positions on HEAD's first-parent chain whose diff touches path."""
        positions = self._chain_changes.get(path)
        if positions is None:
            positions = sorted(
                self._chain_index[sha]
                for sha in self._changes.get(path, ())
                if sha in self._chain_index
            )
            self._chain_changes[path] = positions
        return positions

    def _next_chain_change(self, path: bytes, position: int) -> int | None:
        """The first position at or below ``position`` that touches path."""
        positions = self._chain_positions(path)
        following = bisect_left(positions, position)
        return positions[following] if following < len(positions) else None

    def _entry(self, sha: bytes, path: bytes) -> tuple[bytes, bytes] | None:
        """The path's (mode, id) in a commit's tree, or None if absent.

        A commit's entry is its first parent's, unless its first-parent diff
        changed the path; a root commit starts from nothing.
        """
        changes = self._changes.get(path, {})
        trail = []
        current: bytes | None = sha
        entry: tuple[bytes, bytes] | None = None
        while current is not None:
            memo_key = (current, path)
            if memo_key in self._entry_memo:
                entry = self._entry_memo[memo_key]
                break
            trail.append(memo_key)
            if current in changes:
                entry = changes[current]
                break
            position = self._chain_index.get(current)
            if position is not None:
                change = self._next_chain_change(path, position)
                if change is not None:
                    entry = changes[self._chain[change]]
                break
            parents = self._commits[current].parents
            current = parents[0] if parents else None
        for memo_key in trail:
            self._entry_memo[memo_key] = entry
        return entry

    def _walk(self, path: bytes, *, added: bool) -> bytes | None:
        """The commit ``git log -1 [--diff-filter=A] -- path`` shows."""
        if path in self._nested:
            raise _Unsupported("path_has_children")
        changes = self._changes.get(path, {})
        current = self._head
        while current is not None:
            position = self._chain_index.get(current)
            if position is not None and current not in changes:
                # Every chain commit before the next change equals its first
                # parent at path, so the walk would step straight through.
                change = self._next_chain_change(path, position)
                current = self._chain[
                    change if change is not None else len(self._chain) - 1
                ]
            parents = self._commits[current].parents
            if not parents:
                if self._entry(current, path) is None:
                    return None
                if added:
                    # A root commit's diff depends on log.showRoot.
                    raise _Unsupported("root_addition")
                return current
            if current not in changes:
                current = parents[0]
                continue
            if len(parents) == 1:
                if not added:
                    return current
                if (
                    changes[current] is not None
                    and self._entry(parents[0], path) is None
                ):
                    return current
                current = parents[0]
                continue
            entry = changes[current]
            diverted = next(
                (
                    parent for parent in parents[1:]
                    if self._entry(parent, path) == entry
                ),
                None,
            )
            if diverted is not None:
                current = diverted
                continue
            if not added:
                return current
            raise _Unsupported("merge_forks_walk")
        return None

    def log_stdout(self, relative_path: str, *, added: bool) -> str | None:
        """What the single-path command prints, or None to run it instead."""
        if not _supported_path(relative_path):
            return None
        path = relative_path.encode("ascii")
        if path not in self._wanted:
            return None
        try:
            sha = self._walk(path, added=added)
            if sha is None:
                return ""
            return _text_mode(self._commits[sha].header + b"\n")
        except (_Unsupported, ValueError):
            return None

    def log_result(
        self,
        relative_path: str,
        *,
        added: bool,
    ) -> tuple[int, str]:
        """(returncode, stdout) of the single-path command."""
        stdout = self.log_stdout(relative_path, added=added)
        if stdout is not None:
            return 0, stdout
        result = run_log_command(self.root, relative_path, added=added)
        return result.returncode, result.stdout
