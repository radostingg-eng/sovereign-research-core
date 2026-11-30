"""Load host inputs with verified, content-addressed large response bodies."""
from __future__ import annotations

from collections import OrderedDict
from copy import deepcopy
from dataclasses import dataclass
import json
import os
import re
import threading
import time as _time
from pathlib import Path
from typing import Any, Callable, Mapping

from .audit_store import (
    _FrozenDict,
    _FrozenList,
    _freeze,
    _is_racy,
    _read_stable,
    _stat_key,
)
from .schema_versions import CAPTURE_HOST_INPUT_VERSIONS
from .tool_artifacts import (
    MAX_ARTIFACT_BYTES,
    canonical_json_bytes,
    content_sha256,
    iter_tool_calls,
)

INPUT_ARTIFACT_SCHEMA_VERSION = 1
OUT_OF_LINE_RESULT_THRESHOLD_BYTES = 128 * 1024
_DIGEST = re.compile(r"^[0-9a-f]{64}$")


class InputArtifactError(ValueError):
    """A referenced evidence body is missing, mutable, or inconsistent."""


@dataclass(frozen=True)
class InputDocument:
    raw: dict[str, Any]
    hydrated: dict[str, Any]
    normalized: dict[str, Any]
    references: dict[tuple[str, int, int], dict[str, Any]]


def _reference(value: Any) -> Mapping[str, Any] | None:
    if not isinstance(value, Mapping) or set(value) != {"$artifact"}:
        return None
    reference = value.get("$artifact")
    return reference if isinstance(reference, Mapping) else None


def _reference_value(content: bytes) -> dict[str, Any]:
    return {
        "$artifact": {
            "schema_version": INPUT_ARTIFACT_SCHEMA_VERSION,
            "sha256": content_sha256(content),
            "byte_length": len(content),
            "media_type": "application/json",
        },
    }


def _artifact_path(root: Path, digest: str) -> Path:
    return root / "tool_artifacts" / "sha256" / digest[:2] / f"{digest}.json"


def _assert_no_symlink(root: Path, target: Path) -> None:
    current = root
    for part in target.relative_to(root).parts:
        current = current / part
        if current.is_symlink():
            raise InputArtifactError(
                f"input_artifact_symlink_forbidden:{current.name}"
            )


def _load_reference(
    value: Mapping[str, Any],
    *,
    profile_root: Path,
    reads: list[tuple[Path, os.stat_result, bytes]] | None = None,
) -> tuple[Any, dict[str, Any]]:
    if set(value) != {
        "schema_version",
        "sha256",
        "byte_length",
        "media_type",
    }:
        raise InputArtifactError("input_artifact_reference_fields")
    if value.get("schema_version") != INPUT_ARTIFACT_SCHEMA_VERSION:
        raise InputArtifactError("input_artifact_reference_schema")
    digest = value.get("sha256")
    if not isinstance(digest, str) or _DIGEST.fullmatch(digest) is None:
        raise InputArtifactError("input_artifact_reference_sha256")
    byte_length = value.get("byte_length")
    if (
        not isinstance(byte_length, int)
        or isinstance(byte_length, bool)
        or byte_length <= 0
        or byte_length > MAX_ARTIFACT_BYTES
    ):
        raise InputArtifactError("input_artifact_reference_byte_length")
    if value.get("media_type") != "application/json":
        raise InputArtifactError("input_artifact_reference_media_type")
    root = profile_root.resolve()
    target = _artifact_path(root, digest)
    _assert_no_symlink(root, target)
    if not target.is_file():
        raise InputArtifactError(
            f"input_artifact_missing:{digest}"
        )
    stat = target.stat()
    if stat.st_size > MAX_ARTIFACT_BYTES:
        raise InputArtifactError("input_artifact_file_too_large")
    if stat.st_size != byte_length:
        raise InputArtifactError("input_artifact_size_mismatch")
    content = target.read_bytes()
    if reads is not None:
        reads.append((target, stat, content))
    if content_sha256(content) != digest:
        raise InputArtifactError("input_artifact_hash_mismatch")
    try:
        parsed = json.loads(content)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise InputArtifactError(
            "input_artifact_not_json"
        ) from error
    if canonical_json_bytes(parsed) != content:
        raise InputArtifactError("input_artifact_not_canonical_json")
    if _reference(parsed) is not None:
        raise InputArtifactError("input_artifact_recursive_reference")
    return parsed, dict(value)


def normalize_input_for_identity(
    data: Mapping[str, Any],
) -> dict[str, Any]:
    """Replace large captured connector bodies with deterministic references."""
    normalized = deepcopy(dict(data))
    if normalized.get("host_input_schema_version") not in CAPTURE_HOST_INPUT_VERSIONS:
        return normalized
    for descriptor in iter_tool_calls(normalized):
        call = descriptor["call"]
        provenance = call.get("provenance")
        if (
            not isinstance(provenance, Mapping)
            or provenance.get("result_origin") != "connector_response"
        ):
            continue
        result = call.get("result")
        if _reference(result) is not None:
            continue
        try:
            content = canonical_json_bytes(result)
        except (TypeError, ValueError):
            continue
        if len(content) > OUT_OF_LINE_RESULT_THRESHOLD_BYTES:
            call["result"] = _reference_value(content)
    return normalized


def _hydrate(
    hydrated: dict[str, Any],
    *,
    version: Any,
    profile_root: Path | str,
    reads: list[tuple[Path, os.stat_result, bytes]] | None = None,
) -> dict[tuple[str, int, int], dict[str, Any]]:
    """Replace artifact references in place and refuse large inline bodies."""
    references: dict[tuple[str, int, int], dict[str, Any]] = {}
    for descriptor in iter_tool_calls(hydrated):
        call = descriptor["call"]
        result = call.get("result")
        reference = _reference(result)
        if reference is not None:
            if version not in CAPTURE_HOST_INPUT_VERSIONS:
                raise InputArtifactError(
                    "input_artifact_requires_schema_v4"
                )
            parsed, metadata = _load_reference(
                reference,
                profile_root=Path(profile_root),
                reads=reads,
            )
            call["result"] = parsed
            references[(
                descriptor["scope"],
                descriptor["research_index"],
                descriptor["call_index"],
            )] = metadata
            continue
        if version not in CAPTURE_HOST_INPUT_VERSIONS:
            continue
        provenance = call.get("provenance")
        if (
            not isinstance(provenance, Mapping)
            or provenance.get("result_origin") != "connector_response"
        ):
            continue
        try:
            size = len(canonical_json_bytes(result))
        except (TypeError, ValueError):
            continue
        if size > OUT_OF_LINE_RESULT_THRESHOLD_BYTES:
            raise InputArtifactError(
                "large_tool_result_requires_artifact_ref"
            )
    return references


def _document_from_value(
    value: Mapping[str, Any],
    *,
    profile_root: Path | str,
    reads: list[tuple[Path, os.stat_result, bytes]] | None = None,
) -> InputDocument:
    raw = deepcopy(dict(value))
    hydrated = deepcopy(raw)
    references = _hydrate(
        hydrated,
        version=raw.get("host_input_schema_version"),
        profile_root=profile_root,
        reads=reads,
    )
    normalized = normalize_input_for_identity(hydrated)
    return InputDocument(
        raw=raw,
        hydrated=hydrated,
        normalized=normalized,
        references=references,
    )


def input_document_from_value(
    value: Mapping[str, Any],
    *,
    profile_root: Path | str,
) -> InputDocument:
    return _document_from_value(value, profile_root=profile_root)


def _load_input_document_uncached(
    source: Path,
    profile_root: Path | str | None,
) -> InputDocument:
    value = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(value, Mapping):
        raise ValueError(f"host_input_not_an_object:{source.name}")
    root = (
        Path(profile_root)
        if profile_root is not None
        else source.resolve().parent.parent
    )
    return input_document_from_value(value, profile_root=root)


# ---------------------------------------------------------------------------
# parsed-input cache
#
# An executor pass loaded its ~206 host inputs about 1,800 times (every
# backfill re-reads every input) and each load parsed the file, deep-copied
# it three times and re-verified its artifacts: about 11 s of the executor,
# 8 s of FEEDBACK and 4 s of the watchdog. load_input_document now keeps one
# verified document per file for the life of the process. Rules that keep it
# exact:
#
# * An entry is reused only while the input file and every artifact file it
#   hydrated keep their (device, inode, size, mtime_ns, ctime_ns), the
#   artifact paths still pass the symlink check, and the profile root still
#   resolves to the same directory. Within 2 s of a file's last write its
#   bytes are compared as well, as the audit journal cache does.
# * Any error, racing write or unexpected shape skips the cache and runs the
#   original uncached load, so failures are exactly what they were.
# * Without artifact references the hydrated and normalized forms equal the
#   raw input (any body large enough to normalize is refused instead), so one
#   parse serves all three; with references the original builder runs.
# * Documents are read-only dict/list subclasses, shared by every caller;
#   copy.deepcopy() returns plain, mutable copies.
# ---------------------------------------------------------------------------

_READ_ONLY_INPUT = (
    "host input documents are shared read-only snapshots; "
    "copy.deepcopy() the value before changing it"
)
# Far above one profile's inputs; bounds a long test process's temp files.
_INPUT_CACHE_LIMIT = 4096


class _ReadOnlyInputDict(_FrozenDict):
    __slots__ = ()
    _read_only_message = _READ_ONLY_INPUT


class _ReadOnlyInputList(_FrozenList):
    __slots__ = ()
    _read_only_message = _READ_ONLY_INPUT


def _freeze_input(value: Any) -> Any:
    return _freeze(value, _ReadOnlyInputDict, _ReadOnlyInputList)


class _FileStamp:
    """A file's identity, plus its bytes while a same-tick rewrite could
    keep every stat field."""

    __slots__ = ("path", "key", "data")

    def __init__(self, path: str, key: tuple[int, int, int, int, int],
                 data: bytes, verified_at_ns: int) -> None:
        self.path = path
        self.key = key
        self.data: bytes | None = (
            data if _is_racy(key, verified_at_ns) else None
        )

    def is_current(self) -> bool:
        checked_at = _time.time_ns()
        try:
            if _stat_key(os.stat(self.path)) != self.key:
                return False
            if self.data is not None:
                read = _read_stable(self.path)
                if read is None or read[0] != self.key or read[1] != self.data:
                    return False
        except OSError:
            return False
        if self.data is not None and not _is_racy(self.key, checked_at):
            self.data = None
        return True


class _CachedInput:
    __slots__ = ("stamps", "artifacts", "document", "identity_sha256")

    def __init__(self, stamps: list[_FileStamp], artifacts: list[Path],
                 document: InputDocument) -> None:
        self.stamps = stamps
        self.artifacts = artifacts
        self.document = document
        self.identity_sha256: str | None = None


class _InputCache:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: OrderedDict[tuple[str, str], _CachedInput] = OrderedDict()
        # id(document.hydrated) -> entry, for memoized content identities.
        # Every registered object is kept alive by its entry, so an id
        # cannot be reused while it is registered.
        self._by_hydrated: dict[int, _CachedInput] = {}

    def get(self, key: tuple[str, str]) -> _CachedInput | None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None:
                self._entries.move_to_end(key)
            return entry

    def forget(self, key: tuple[str, str]) -> None:
        with self._lock:
            entry = self._entries.pop(key, None)
            if entry is not None:
                self._unregister(entry)

    def remember(self, key: tuple[str, str], entry: _CachedInput) -> None:
        with self._lock:
            previous = self._entries.pop(key, None)
            if previous is not None:
                self._unregister(previous)
            self._entries[key] = entry
            self._by_hydrated[id(entry.document.hydrated)] = entry
            while len(self._entries) > _INPUT_CACHE_LIMIT:
                _key, evicted = self._entries.popitem(last=False)
                self._unregister(evicted)

    def for_hydrated(self, value: Any) -> _CachedInput | None:
        with self._lock:
            entry = self._by_hydrated.get(id(value))
        if entry is None or entry.document.hydrated is not value:
            return None
        return entry

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._by_hydrated.clear()

    def _unregister(self, entry: _CachedInput) -> None:
        hydrated_id = id(entry.document.hydrated)
        if self._by_hydrated.get(hydrated_id) is entry:
            del self._by_hydrated[hydrated_id]


_INPUT_CACHE = _InputCache()


def _has_artifact_reference(value: Mapping[str, Any]) -> bool:
    return any(
        _reference(descriptor["call"].get("result")) is not None
        for descriptor in iter_tool_calls(value)
    )


def _entry_is_current(entry: _CachedInput, resolved_root: Path) -> bool:
    try:
        for target in entry.artifacts:
            _assert_no_symlink(resolved_root, target)
    except (OSError, ValueError):
        return False
    return all(stamp.is_current() for stamp in entry.stamps)


def _load_entry(
    source: Path,
    root: Path | str,
) -> _CachedInput | None:
    """Build a verified entry, or None to fall back to the uncached load."""
    started = _time.time_ns()
    read = _read_stable(source)
    if read is None:
        return None
    key, data = read
    value = json.loads(data.decode("utf-8"))
    if not isinstance(value, dict):
        return None
    stamps = [_FileStamp(os.path.abspath(source), key, data, started)]
    if not _has_artifact_reference(value):
        # Validation only: with no reference nothing is replaced in place.
        references = _hydrate(
            value,
            version=value.get("host_input_schema_version"),
            profile_root=root,
        )
        frozen = _freeze_input(value)
        document = InputDocument(
            raw=frozen,
            hydrated=frozen,
            normalized=frozen,
            references=_freeze_input(references),
        )
        return _CachedInput(stamps, [], document)
    reads: list[tuple[Path, os.stat_result, bytes]] = []
    built = _document_from_value(value, profile_root=root, reads=reads)
    artifacts = []
    for target, stat, content in reads:
        artifact_key = _stat_key(stat)
        if (
            _stat_key(os.stat(target)) != artifact_key
            or len(content) != stat.st_size
        ):
            return None
        stamps.append(_FileStamp(str(target), artifact_key, content, started))
        artifacts.append(target)
    document = InputDocument(
        raw=_freeze_input(built.raw),
        hydrated=_freeze_input(built.hydrated),
        normalized=_freeze_input(built.normalized),
        references=_freeze_input(built.references),
    )
    return _CachedInput(stamps, artifacts, document)


def _cached_input_document(
    source: Path,
    profile_root: Path | str | None,
) -> InputDocument | None:
    root = (
        Path(profile_root)
        if profile_root is not None
        else source.resolve().parent.parent
    )
    resolved_root = Path(root).resolve()
    key = (os.path.abspath(source), str(resolved_root))
    entry = _INPUT_CACHE.get(key)
    if entry is not None:
        if _entry_is_current(entry, resolved_root):
            return entry.document
        _INPUT_CACHE.forget(key)
    entry = _load_entry(source, root)
    if entry is None:
        return None
    _INPUT_CACHE.remember(key, entry)
    return entry.document


def load_input_document(
    path: Path | str,
    *,
    profile_root: Path | str | None = None,
) -> InputDocument:
    """The verified document for a host input file.

    Shared and read-only: raw, hydrated, normalized and references refuse
    mutation. copy.deepcopy() them first to change anything.
    """
    source = Path(path)
    try:
        document = _cached_input_document(source, profile_root)
    except Exception:
        # The uncached load reproduces the original error exactly.
        document = None
    if document is not None:
        return document
    return _load_input_document_uncached(source, profile_root)


def load_input_data(
    path: Path | str,
    *,
    profile_root: Path | str | None = None,
) -> dict[str, Any]:
    """The hydrated host input; read-only like load_input_document."""
    return load_input_document(
        path,
        profile_root=profile_root,
    ).hydrated


def memoized_input_identity(
    value: Any,
    compute: Callable[[Any], str],
) -> str:
    """compute(value), remembered when value is a cached read-only input.

    A cached document cannot change, so its content identity cannot either.
    """
    entry = _INPUT_CACHE.for_hydrated(value)
    if entry is None:
        return compute(value)
    if entry.identity_sha256 is None:
        entry.identity_sha256 = compute(value)
    return entry.identity_sha256


def orphan_input_artifacts(
    *,
    profile_root: Path | str,
    referenced_digests: set[str],
) -> list[str]:
    root = Path(profile_root).resolve()
    store = root / "tool_artifacts" / "sha256"
    if not store.exists():
        return []
    orphans = []
    for path in store.glob("*/*.json"):
        digest = path.stem
        if _DIGEST.fullmatch(digest) and digest not in referenced_digests:
            orphans.append(str(path.relative_to(root)))
    return sorted(orphans)


def referenced_artifact_digests(
    data: Mapping[str, Any],
) -> set[str]:
    digests = set()
    for descriptor in iter_tool_calls(data):
        reference = _reference(descriptor["call"].get("result"))
        digest = (
            reference.get("sha256")
            if isinstance(reference, Mapping)
            else None
        )
        if isinstance(digest, str) and _DIGEST.fullmatch(digest):
            digests.add(digest)
    return digests


def profile_input_artifact_references(
    profile_root: Path | str,
) -> set[str]:
    from .work_order import NEXT_RUN_FILENAME
    root = Path(profile_root)
    referenced = set()
    patterns = (
        "host_input/*.json",
        "host_staging/*.json",
        "host_staging/accepted_sources/*.json",
        "host_staging/rejected/*.json",
    )
    for pattern in patterns:
        for path in root.glob(pattern):
            if path.name in ("FEEDBACK.json", NEXT_RUN_FILENAME):
                continue
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                continue
            if isinstance(value, Mapping):
                referenced.update(referenced_artifact_digests(value))
    return referenced


def journal_artifact_references(
    records: list[Mapping[str, Any]] | tuple[Mapping[str, Any], ...],
) -> set[str]:
    referenced = set()
    for record in records:
        if record.get("record_type") == "forecast_outcome":
            # Mac forecast resolver outcomes cite the raw SEC response they
            # were scored from (#416 Phase 2a).
            payload = record.get("payload")
            if (
                not isinstance(payload, Mapping)
                or payload.get("provenance") != "mac_resolver"
            ):
                continue
            for key in ("artifact_ref", "submissions_artifact_ref"):
                ref = payload.get(key)
                if not isinstance(ref, str):
                    continue
                digest = ref.rsplit("/", 1)[-1].removesuffix(".json")
                if _DIGEST.fullmatch(digest):
                    referenced.add(digest)
            continue
        if record.get("record_type") != "tool_provenance":
            continue
        payload = record.get("payload")
        calls = (
            payload.get("calls")
            if isinstance(payload, Mapping)
            else None
        )
        for row in calls or ():
            if not isinstance(row, Mapping):
                continue
            ref = row.get("artifact_ref")
            if not isinstance(ref, str):
                continue
            digest = ref.rsplit("/", 1)[-1].removesuffix(".json")
            if _DIGEST.fullmatch(digest):
                referenced.add(digest)
    return referenced
