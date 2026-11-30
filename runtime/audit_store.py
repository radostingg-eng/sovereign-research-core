"""Durable append-only audit journal built on the runtime hash-chain format.

The journal is deliberately file-backed so a host can persist it in GitHub,
object storage, or another append-only medium. This module never submits orders.
"""
from __future__ import annotations

import json
import os
import time as _time
from contextlib import contextmanager
from copy import deepcopy as _deepcopy
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence

try:
    import fcntl
except ImportError:  # pragma: no cover - platform without POSIX advisory locks
    fcntl = None  # type: ignore[assignment]

from .cycle_receipt import validate_receipt
from .engine import canonical_json, hash_record, make_record, verify_chain, dangling_causes


@contextmanager
def _exclusive_journal_lock(path: Path) -> Iterator[None]:
    """Serialize the read-tip / check-duplicate / append sequence.

    Appending was read-then-write with nothing in between: two writers both
    read the same last record, both computed the same prev_hash, and both
    appended. The chain forks, and because the journal is append-only the
    fork cannot be repaired by retrying. Verified before fixing -- two
    AuditJournal instances over one file produced duplicate prev_hash
    values.

    The lock is BLOCKING, unlike a scheduling guard where skipping a tick
    is correct backpressure. Here the second writer's record must still be
    written; it just has to be written after the first and chained onto it.

    Fails CLOSED when POSIX advisory locks are unavailable. Appending
    without serialization risks a fork that cannot be undone, so refusing
    to write is the safer failure. A read-only consumer is unaffected;
    only append takes the lock.
    """
    if fcntl is None:  # pragma: no cover - exercised only off POSIX
        raise RuntimeError(
            "journal_locking_unavailable: appending without an exclusive lock "
            "can fork an append-only hash chain irreversibly"
        )
    lock_path = path.with_name(path.name + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(lock_path, "a+")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


def _duplicate_record_ids(records: Sequence[Mapping[str, Any]]) -> list[str]:
    counts: dict[str, int] = {}
    for record in records:
        record_id = str(record.get("record_id"))
        counts[record_id] = counts.get(record_id, 0) + 1
    return [record_id for record_id, count in sorted(counts.items()) if count > 1]


# ---------------------------------------------------------------------------
# read cache
#
# A host-cycle pass calls read() about 1,450 times, and every call used to
# re-read, re-parse and re-hash the whole journal: 712 s of a 762 s pass.
# AuditJournal now keeps the last verified read and reuses it while every
# shard file is provably unchanged. Rules that keep it exact:
#
# * Any change to the shard set or to a shard's (device, inode, size,
#   mtime_ns, ctime_ns) discards the cache, and the next read runs the full
#   parse plus hash, chain and duplicate checks, exactly as before.
# * File timestamps can be coarser than the clock that writes them, so a
#   same-size rewrite in the same tick can keep every stat field. While a
#   shard's newest timestamp is within _RACY_WINDOW_NS of when it was last
#   verified, each read also compares the file bytes with the cached bytes
#   (a memcmp, not a parse), the way git treats "racily clean" index entries.
# * This journal's own appends extend the cache only after checking the new
#   record exactly as a full read would check it; anything unusual discards
#   the cache instead.
# * Records come back as read-only dict/list subclasses inside a fresh list,
#   so a caller can neither corrupt the cache nor see another caller's edits.
#   copy.deepcopy() returns plain, mutable dicts and lists.
# ---------------------------------------------------------------------------

# Wider than the coarsest timestamp granularity in use (FAT: 2 s, HFS+: 1 s).
_RACY_WINDOW_NS = 2_000_000_000

_READ_ONLY_RECORD = (
    "audit journal records are shared read-only snapshots; "
    "copy.deepcopy() the record before changing it"
)


def _refuse_mutation(self: Any, *args: Any, **kwargs: Any) -> Any:
    raise TypeError(self._read_only_message)


class _FrozenDict(dict):
    __slots__ = ()
    _read_only_message = _READ_ONLY_RECORD
    __setitem__ = __delitem__ = __ior__ = _refuse_mutation  # type: ignore[assignment]
    clear = pop = popitem = setdefault = update = _refuse_mutation  # type: ignore[assignment]

    def __copy__(self) -> dict[Any, Any]:
        return dict(self)

    def __deepcopy__(self, memo: dict[int, Any]) -> dict[Any, Any]:
        return {_deepcopy(key, memo): _deepcopy(value, memo) for key, value in self.items()}

    def __reduce__(self) -> Any:
        return (dict, (dict(self),))


class _FrozenList(list):
    __slots__ = ()
    _read_only_message = _READ_ONLY_RECORD
    __setitem__ = __delitem__ = __iadd__ = __imul__ = _refuse_mutation  # type: ignore[assignment]
    append = extend = insert = pop = remove = clear = sort = reverse = _refuse_mutation  # type: ignore[assignment]

    def __copy__(self) -> list[Any]:
        return list(self)

    def __deepcopy__(self, memo: dict[int, Any]) -> list[Any]:
        return [_deepcopy(value, memo) for value in self]

    def __reduce__(self) -> Any:
        return (list, (list(self),))


def _freeze(
    value: Any,
    dict_type: type[_FrozenDict] = _FrozenDict,
    list_type: type[_FrozenList] = _FrozenList,
) -> Any:
    """Freeze a freshly parsed JSON value. Reuses (and so consumes) its dicts."""
    kind = type(value)
    if kind is dict:
        for key, item in value.items():
            if type(item) is dict or type(item) is list:
                value[key] = _freeze(item, dict_type, list_type)
        return dict_type(value)
    if kind is list:
        return list_type([
            _freeze(item, dict_type, list_type)
            if type(item) is dict or type(item) is list
            else item
            for item in value
        ])
    return value


def _stat_key(st: os.stat_result) -> tuple[int, int, int, int, int]:
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _is_racy(key: tuple[int, int, int, int, int], verified_at_ns: int) -> bool:
    return max(key[3], key[4]) + _RACY_WINDOW_NS > verified_at_ns


class _Shard:
    __slots__ = ("path", "key", "data", "racy")

    def __init__(self, path: str, key: tuple[int, int, int, int, int],
                 data: bytearray, racy: bool) -> None:
        self.path = path
        self.key = key
        self.data = data
        self.racy = racy


class _Snapshot:
    __slots__ = ("shards", "records", "ids", "hashes")

    def __init__(self, shards: list[_Shard], records: list[Any],
                 ids: set[str], hashes: set[str]) -> None:
        self.shards = shards
        self.records = records
        self.ids = ids
        self.hashes = hashes


def _read_stable(path: str | Path) -> tuple[tuple[int, int, int, int, int], bytes] | None:
    with open(path, "rb") as handle:
        before = os.fstat(handle.fileno())
        data = handle.read()
        after = os.fstat(handle.fileno())
    key = _stat_key(after)
    if _stat_key(before) != key or len(data) != after.st_size:
        return None
    return key, data


def _parse_local_text(text: str) -> list[dict[str, Any]]:
    rows = []
    for line in text.splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def _validate_scoped(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from .integrity import check_record_validity, order_chain

    errors = [
        f"{failure.ident}:{failure.detail}"
        for failure in check_record_validity(records)
    ]
    ordered, failures = order_chain(records)
    errors.extend(
        f"{failure.ident}:{failure.detail}"
        for failure in failures
    )
    errors.extend(
        f"duplicate_record_id:{record_id}"
        for record_id in _duplicate_record_ids(records)
    )
    if errors:
        raise ValueError("scoped_journal_invalid:" + "; ".join(errors))
    return ordered


def _record_id_keys(record: Mapping[str, Any]) -> tuple[str, str]:
    # Both spellings the full checks use: integrity._rid for
    # check_record_validity and str() for _duplicate_record_ids.
    return (
        str(record.get("record_id") or "<no record_id>"),
        str(record.get("record_id")),
    )


class AuditJournal:
    def __init__(self, path: str | Path, audit_dir: str | Path | None = None):
        self.path = Path(path)
        self.audit_dir = Path(audit_dir) if audit_dir is not None else None
        self._snapshot: _Snapshot | None = None

    def _read_local(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        return _parse_local_text(self.path.read_text(encoding="utf-8"))

    def _read_scoped(self) -> list[dict[str, Any]]:
        from .integrity import load_journal_records

        assert self.audit_dir is not None
        return _validate_scoped(load_journal_records(self.audit_dir))

    def _shard_paths(self) -> list[str]:
        if self.audit_dir is not None:
            from .integrity import journal_shard_paths

            return [str(path) for path in journal_shard_paths(self.audit_dir)]
        return [str(self.path)]

    def _racy_bytes_match(self, shard: _Shard) -> bool:
        read = _read_stable(shard.path)
        return read is not None and read[0] == shard.key and read[1] == shard.data

    def _snapshot_is_current(self, snapshot: _Snapshot) -> bool:
        checked_at = _time.time_ns()
        if self._shard_paths() != [shard.path for shard in snapshot.shards]:
            return False
        for shard in snapshot.shards:
            try:
                if _stat_key(os.stat(shard.path)) != shard.key:
                    return False
            except OSError:
                return False
        for shard in snapshot.shards:
            if shard.racy:
                if not self._racy_bytes_match(shard):
                    return False
                shard.racy = _is_racy(shard.key, checked_at)
        return True

    def _snapshot_from_disk(self) -> _Snapshot | None:
        """A verified snapshot, or None to fall back to the uncached read."""
        started = _time.time_ns()
        paths = self._shard_paths()
        if self.audit_dir is None and not os.path.exists(paths[0]):
            return None
        shards: list[_Shard] = []
        parsed: list[dict[str, Any]] = []
        for path in paths:
            read = _read_stable(path)
            if read is None:
                return None
            key, data = read
            text = data.decode("utf-8")
            if self.audit_dir is not None:
                from .integrity import parse_journal_text

                parsed.extend(parse_journal_text(Path(path), text))
            else:
                parsed.extend(_parse_local_text(text))
            shards.append(_Shard(path, key, bytearray(data), _is_racy(key, started)))
        if self._shard_paths() != paths:
            return None
        for shard in shards:
            if _stat_key(os.stat(shard.path)) != shard.key:
                return None
        records = _validate_scoped(parsed) if self.audit_dir is not None else parsed
        ids: set[str] = set()
        hashes: set[str] = set()
        for record in records:
            ids.update(_record_id_keys(record))
            stored = record.get("record_hash")
            if isinstance(stored, str):
                hashes.add(stored)
        return _Snapshot(shards, [_freeze(record) for record in records], ids, hashes)

    def _load_snapshot(self) -> _Snapshot | None:
        try:
            return self._snapshot_from_disk()
        except Exception:
            # The uncached read reproduces the original error exactly.
            return None

    def _lock_target(self) -> Path:
        return self.audit_dir if self.audit_dir is not None else self.path

    def read(self) -> list[dict[str, Any]]:
        snapshot = self._snapshot
        if snapshot is None or not self._snapshot_is_current(snapshot):
            self._snapshot = None
            snapshot = self._load_snapshot()
            if snapshot is None:
                if self.audit_dir is not None:
                    return self._read_scoped()
                return self._read_local()
            self._snapshot = snapshot
        return list(snapshot.records)

    def _extends_scoped_chain(self, snapshot: _Snapshot,
                              record: Mapping[str, Any]) -> bool:
        """Whether a full re-read would accept record as the new chain tip.

        Mirrors _validate_scoped for one record appended after a verified
        snapshot: its content hash, unique id, unique hash, and a link to the
        current tip (or root status on an empty journal).
        """
        stored = record.get("record_hash")
        if not isinstance(stored, str) or stored != hash_record(record):
            return False
        record_id = record.get("record_id")
        if not isinstance(record_id, str) or not record_id:
            return False
        if snapshot.ids.intersection(_record_id_keys(record)):
            return False
        if stored in snapshot.hashes:
            return False
        if snapshot.records:
            tip_hash = snapshot.records[-1].get("record_hash")
            return isinstance(tip_hash, str) and record.get("prev_hash") == tip_hash
        return record.get("prev_hash") is None

    def _note_own_append(self, line: str, before: os.stat_result,
                         after: os.stat_result) -> None:
        snapshot, self._snapshot = self._snapshot, None
        if snapshot is None:
            return
        shard = next(
            (
                item for item in snapshot.shards
                if item.key[:2] == (before.st_dev, before.st_ino)
            ),
            None,
        )
        encoded = line.encode("utf-8")
        body = line[:-1]
        if (
            shard is None
            or shard.key != _stat_key(before)
            or (shard.data and not shard.data.endswith(b"\n"))
            or (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino)
            or after.st_size != before.st_size + len(encoded)
            or body.splitlines() != [body]
            or not body.strip()
        ):
            return
        record = json.loads(body)
        if self.audit_dir is not None and not self._extends_scoped_chain(
            snapshot, record
        ):
            return
        shard.data += encoded
        shard.key = _stat_key(after)
        shard.racy = True
        snapshot.ids.update(_record_id_keys(record))
        stored = record.get("record_hash")
        if isinstance(stored, str):
            snapshot.hashes.add(stored)
        snapshot.records.append(_freeze(record))
        self._snapshot = snapshot

    def _write_line(self, record: Mapping[str, Any]) -> None:
        line = canonical_json(record) + "\n"
        # One JSON object per line gives atomic append semantics for the
        # journal boundary; callers should use filesystem/object-store
        # durability as needed.
        with self.path.open("a", encoding="utf-8") as handle:
            before = os.fstat(handle.fileno())
            handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())
            after = os.fstat(handle.fileno())
        self._note_own_append(line, before, after)

    def append(self, *, record_id: str, record_type: str, agent: str,
               payload: dict[str, Any], caused_by: Sequence[str] = ()) -> dict[str, Any]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Everything from reading the tip to writing the new line happens
        # under one exclusive lock. Splitting them is what let two writers
        # pick the same parent and fork the chain.
        with _exclusive_journal_lock(self._lock_target()):
            records = self.read()
            if any(r.get("record_id") == record_id for r in records):
                raise ValueError(f"duplicate_record_id:{record_id}")
            prior = records[-1]["record_hash"] if records else None
            record = make_record(record_id, record_type, agent, payload, caused_by, prior)
            self._write_line(record)
        return record

    def append_guarded(
        self, *, record_id: str, record_type: str, agent: str,
        payload: dict[str, Any], caused_by: Sequence[str] = (),
        allowed: Callable[[Sequence[Mapping[str, Any]]], bool],
    ) -> dict[str, Any] | None:
        """Check a history-dependent allocation atomically with its append.

        An existing id is a recovery no-op. The predicate may enrich payload
        from the verified records, but never writes another journal record.
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with _exclusive_journal_lock(self._lock_target()):
            records = self.read()
            if any(record.get("record_id") == record_id for record in records):
                return None
            if not allowed(records):
                return None
            prior = records[-1]["record_hash"] if records else None
            record = make_record(record_id, record_type, agent, payload, caused_by, prior)
            self._write_line(record)
            return record

    def append_idempotent(
        self,
        *,
        record_id: str,
        record_type: str,
        agent: str,
        payload: dict[str, Any],
        caused_by: Sequence[str] = (),
    ) -> tuple[dict[str, Any], bool]:
        """Append once, or verify an existing record has the exact meaning."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        expected_causes = list(caused_by)
        with _exclusive_journal_lock(self._lock_target()):
            records = self.read()
            existing = next(
                (
                    record for record in records
                    if record.get("record_id") == record_id
                ),
                None,
            )
            if existing is not None:
                if (
                    existing.get("record_type") != record_type
                    or existing.get("agent") != agent
                    or existing.get("caused_by") != expected_causes
                    or existing.get("payload") != payload
                ):
                    raise ValueError(
                        f"idempotent_record_mismatch:{record_id}"
                    )
                # A private mutable copy, as before the read cache existed.
                return _deepcopy(existing), False
            prior = records[-1]["record_hash"] if records else None
            record = make_record(
                record_id,
                record_type,
                agent,
                payload,
                expected_causes,
                prior,
            )
            self._write_line(record)
            return record, True

    def append_cycle_receipt(self, receipt: dict[str, Any], *,
                             agent: str = "sovereign-host",
                             caused_by: Sequence[str] = ()) -> dict[str, Any]:
        """Validate and append one host execution receipt to the causal chain."""
        errors = validate_receipt(receipt)
        # validate_receipt deliberately exempts a receipt with no declared
        # plan, because every receipt already in the journal predates the
        # field and the predecessor is validated before each cycle. That
        # exemption is for READING old records. Accepting a NEW one is a
        # different act, and a fresh receipt can declare its plan, so the
        # write path enforces what read-validation cannot.
        from .cycle_receipt import REQUIRED_STAGE_MODES
        if (str(receipt.get("mode", "")) in REQUIRED_STAGE_MODES
                and receipt.get("required_stages") is None):
            errors.append(
                f"required_stages_not_declared:{receipt.get('mode')}")
        if errors:
            raise ValueError("invalid_cycle_receipt:" + ",".join(errors))
        cycle_id = str(receipt["cycle_id"])
        return self.append(
            record_id=f"cycle-receipt:{cycle_id}",
            record_type="cycle_receipt",
            agent=agent,
            payload=dict(receipt),
            caused_by=caused_by,
        )

    def validate(self) -> dict[str, Any]:
        records = self.read()
        chain_errors = verify_chain(records)

        # Explicit append-only supersession is the repository's recovery
        # mechanism for a historical record whose stored hash or parent link
        # is already known to be damaged. The original record stays in the
        # journal. Only the exact defect named by a VALID, reachable
        # supersession is retired. New or unacknowledged damage still blocks.
        from .integrity import superseded_defects

        retired = superseded_defects(records)
        filtered_chain_errors: list[str] = []
        chain_defect_map = {
            "record_hash mismatch": "content_mismatch",
            "prev_hash mismatch": "bad_prev_hash",
        }
        for error in chain_errors:
            if ": " in error:
                record_id, detail = error.rsplit(": ", 1)
            else:
                record_id, detail = error, ""
            defect = chain_defect_map.get(detail)
            if defect and (str(record_id), defect) in retired:
                continue
            filtered_chain_errors.append(error)

        dangling = dangling_causes(records)
        return {
            "records": len(records),
            "chain_errors": filtered_chain_errors,
            "dangling_causes": dangling,
            "valid": not filtered_chain_errors and not dangling,
        }

    def export(self) -> list[dict[str, Any]]:
        return self.read()
