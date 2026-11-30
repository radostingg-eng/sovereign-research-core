import hashlib
import json

from runtime.host_publication import is_promoted_input, marker_path


def _write_policy(root):
    (root / ".promotion_policy.json").write_text(
        json.dumps({"schema_version": 1, "legacy_files": []}),
        encoding="utf-8",
    )


def test_tagged_marker_is_accepted(tmp_path):
    _write_policy(tmp_path)
    candidate = tmp_path / "cycle-test.json"
    payload = b'{"cycle_id":"cycle-test"}\n'
    candidate.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()

    marker = marker_path(tmp_path, candidate.name)
    marker.parent.mkdir()
    marker.write_text(
        f"{candidate.name}@sha256:{digest}\n",
        encoding="utf-8",
    )

    assert is_promoted_input(candidate) is True


def test_legacy_bare_marker_remains_accepted(tmp_path):
    _write_policy(tmp_path)
    candidate = tmp_path / "legacy.json"
    payload = b"legacy\n"
    candidate.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()

    marker = marker_path(tmp_path, candidate.name)
    marker.parent.mkdir()
    marker.write_text(digest + "\n", encoding="utf-8")

    assert is_promoted_input(candidate) is True


def test_wrong_marker_is_rejected(tmp_path):
    _write_policy(tmp_path)
    candidate = tmp_path / "cycle-test.json"
    candidate.write_text("x\n", encoding="utf-8")

    marker = marker_path(tmp_path, candidate.name)
    marker.parent.mkdir()
    marker.write_text(
        f"{candidate.name}@sha256:{'0' * 64}\n",
        encoding="utf-8",
    )

    assert is_promoted_input(candidate) is False
