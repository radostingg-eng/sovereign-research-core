"""Public report boundary checks shared by private-writer tests."""
import hashlib
import re
from pathlib import Path

import pytest

from runtime.privacy_boundary import public_report_flagged

_PUBLIC_DIRECTORIES = frozenset({"brain", "research", "research/checkpoints"})
_PUBLIC_FILE = re.compile(
    r"(?:brain/\d{4}-\d{2}-\d{2}|"
    r"research/checkpoints/cycle-\d{8}T\d{6}Z-[A-Za-z0-9._-]+)\.md"
)


def public_report_snapshot(repo: Path) -> dict[str, str]:
    """Names and hashes only; never expose a report's private contents on failure."""
    root = repo / "reports"
    if not root.exists():
        return {}
    if root.is_symlink() or not root.is_dir():
        raise AssertionError("invalid public report root")
    snapshot = {".": "directory"}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            raise AssertionError("public report symlink")
        if path.is_dir():
            if relative not in _PUBLIC_DIRECTORIES:
                raise AssertionError("unexpected public report producer")
            snapshot[relative] = "directory"
            continue
        if not path.is_file() or _PUBLIC_FILE.fullmatch(relative) is None:
            raise AssertionError("unexpected public report producer")
        blob = path.read_bytes()
        try:
            text = blob.decode("utf-8")
        except UnicodeDecodeError:
            raise AssertionError("unreadable public report") from None
        if public_report_flagged(relative, text):
            raise AssertionError("public report privacy findings")
        snapshot[relative] = hashlib.sha256(blob).hexdigest()
    return snapshot


def assert_public_reports_unchanged(before: dict[str, str], repo: Path) -> None:
    if public_report_snapshot(repo) != before:
        raise AssertionError("private producer changed public report tree")


def test_sanitized_public_brain_and_research_producers_are_allowed(tmp_path):
    brain = tmp_path / "reports/brain/2026-11-01.md"
    research = tmp_path / "reports/research/checkpoints/cycle-20261102T000000Z-synthetic.md"
    for path in (brain, research):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("Public issuer research.\nSource: https://example.com/results\n")
    before = public_report_snapshot(tmp_path)
    assert set(before) == {
        ".", "brain", "brain/2026-11-01.md", "research", "research/checkpoints",
        "research/checkpoints/cycle-20261102T000000Z-synthetic.md",
    }
    assert_public_reports_unchanged(before, tmp_path)


@pytest.mark.parametrize("relative", [
    "brain/2026-11-01.md",
    "research/checkpoints/cycle-20261102T000000Z-synthetic.md",
])
def test_private_content_is_rejected_inside_each_public_namespace(tmp_path, relative):
    path = tmp_path / "reports" / relative
    path.parent.mkdir(parents=True)
    path.write_text("NLV: 12345\n")
    with pytest.raises(AssertionError, match="privacy findings"):
        public_report_snapshot(tmp_path)


def test_private_producer_cannot_add_or_rewrite_even_sanitized_public_files(tmp_path):
    path = tmp_path / "reports/brain/2026-11-01.md"
    path.parent.mkdir(parents=True)
    path.write_text("Public status unchanged.\n")
    before = public_report_snapshot(tmp_path)
    path.write_text("Different public status.\n")
    with pytest.raises(AssertionError, match="private producer changed"):
        assert_public_reports_unchanged(before, tmp_path)
    path.write_text("Public status unchanged.\n")
    extra = tmp_path / "reports/research/checkpoints/cycle-20261102T000000Z-synthetic.md"
    extra.parent.mkdir(parents=True)
    extra.write_text("Public source check.\n")
    with pytest.raises(AssertionError, match="private producer changed"):
        assert_public_reports_unchanged(before, tmp_path)


def test_unknown_report_producer_is_not_blanket_allowed(tmp_path):
    path = tmp_path / "reports/research/private-digest.md"
    path.parent.mkdir(parents=True)
    path.write_text("Public-looking text in an unauthorized report path.\n")
    with pytest.raises(AssertionError, match="unexpected public report producer"):
        public_report_snapshot(tmp_path)
