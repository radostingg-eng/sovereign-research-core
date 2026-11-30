"""Preserve a malformed replay segment without adopting its conflicting claims."""
from __future__ import annotations

import copy
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from .engine import canonical_json, hash_record, make_record
from .high_water import mark_path, observed_state, read_mark

RECOVERY_TYPE = "profile_journal_recovery"
EVIDENCE_TYPE = "audit_recovery_evidence"


def _rows(raw: bytes) -> list[dict[str, Any]]:
    rows = [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
    if any(not isinstance(row, dict) for row in rows):
        raise ValueError("journal_recovery_record_not_object")
    return rows


def _active_rows(root: Path, exclude: Path | None = None) -> list[dict[str, Any]]:
    return [
        row
        for path in sorted((root / "audit").glob("*.jsonl"))
        if path != exclude
        for row in _rows(path.read_bytes())
    ]


def _archive_path(root: Path, value: Any) -> Path:
    if not isinstance(value, str):
        raise ValueError("journal_recovery_archive_path_invalid")
    path = root / value
    parent = root / "audit_archive" / "recoveries"
    if path.parent != parent or path.resolve().parent != parent.resolve():
        raise ValueError("journal_recovery_archive_path_invalid")
    return path


def recovery_errors(
    records: Sequence[Mapping[str, Any]], root: Path,
) -> list[tuple[str, str]]:
    """Recovery never excuses defects in the active chain or its raw evidence."""
    by_id = {str(row.get("record_id")): row for row in records}
    errors: list[tuple[str, str]] = []
    for receipt in records:
        if receipt.get("record_type") != RECOVERY_TYPE:
            continue
        rid = str(receipt.get("record_id"))
        try:
            payload = receipt["payload"]
            if not isinstance(payload, dict) or payload.get("schema_version") != 1:
                raise ValueError("journal_recovery_schema")
            archive = _archive_path(root, payload.get("archive_path"))
            raw = archive.read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            if digest != payload.get("archive_sha256"):
                raise ValueError("journal_recovery_archive_hash_mismatch")
            source = _rows(raw)
            mappings = payload.get("derived_records")
            if not isinstance(mappings, list) or len(mappings) != len(source):
                raise ValueError("journal_recovery_record_count")
            if payload.get("source_count") != len(source):
                raise ValueError("journal_recovery_source_count")
            before = payload.get("high_water_before")
            if not isinstance(before, dict) or not isinstance(before.get("records"), int):
                raise ValueError("journal_recovery_high_water_invalid")
            if payload.get("record_count_after") != payload.get("record_count_before", -1) + 1:
                raise ValueError("journal_recovery_accounting")
            if payload["record_count_after"] < before["records"]:
                raise ValueError("journal_recovery_high_water_retreat")
            if len(records) < payload["record_count_after"]:
                raise ValueError("journal_recovery_active_records_missing")
            original_hashes = {row.get("record_hash") for row in source}
            current_hashes = {row.get("record_hash") for row in records}
            if before.get("tip_hash") not in original_hashes | current_hashes:
                loss = by_id.get(str(payload.get("unpublished_attempt_loss")))
                if (
                    before.get("recovery_receipt_id") != rid
                    or before["records"] != payload["record_count_before"]
                    or loss is None
                    or loss.get("record_type") != "incident"
                    or loss.get("payload") != {
                        "status": "unpublished_recovery_projection_lost",
                        "observed_high_water": before,
                        "archive_path": payload["archive_path"],
                        "archive_sha256": digest,
                        "original_record_count": len(source),
                    }
                ):
                    raise ValueError("journal_recovery_prior_tip_unaccounted")
            derived_ids: set[str] = set()
            for number, (original, mapping) in enumerate(zip(source, mappings), 1):
                if not isinstance(mapping, dict) or mapping.get("source_line") != number:
                    raise ValueError("journal_recovery_source_line")
                identity = str(mapping.get("record_id"))
                if identity in derived_ids:
                    raise ValueError("journal_recovery_derived_id_duplicate")
                derived_ids.add(identity)
                derived = by_id.get(identity)
                if derived is None or derived.get("record_hash") != mapping.get("record_hash"):
                    raise ValueError(f"journal_recovery_derived_record_missing:{number}")
                if derived.get("record_hash") != hash_record(dict(derived)):
                    raise ValueError(f"journal_recovery_derived_hash_invalid:{number}")
                disposition = mapping.get("disposition")
                if disposition == "adopted_refusal":
                    if original.get("record_type") != "host_input_refusal":
                        raise ValueError("journal_recovery_adoption_type")
                    for field in ("record_id", "record_type", "agent", "created_at", "payload", "caused_by"):
                        if derived.get(field) != original.get(field):
                            raise ValueError(f"journal_recovery_adopted_content_changed:{number}")
                elif disposition in ("preserved_conflict", "archived_incident"):
                    if (
                        derived.get("record_type") != EVIDENCE_TYPE
                        or derived.get("agent") != "profile-journal-recovery"
                        or derived.get("caused_by") != []
                        or identity != f"audit-recovery-evidence:{digest}:{number}"
                        or derived.get("payload") != {
                            "archive_path": payload["archive_path"],
                            "archive_sha256": digest,
                            "source_line": number,
                            "disposition": disposition,
                            "original_record": original,
                        }
                    ):
                        raise ValueError(f"journal_recovery_evidence_changed:{number}")
                    if disposition == "preserved_conflict":
                        winner = by_id.get(str(original.get("record_id")))
                        if (
                            original.get("record_type") != "host_input_refusal"
                            or winner is None
                            or winner.get("record_hash") != mapping.get("retained_record_hash")
                            or winner.get("record_hash") == original.get("record_hash")
                        ):
                            raise ValueError(f"journal_recovery_conflict_unaccounted:{number}")
                    elif original.get("record_type") != "incident":
                        raise ValueError("journal_recovery_incident_type")
                else:
                    raise ValueError("journal_recovery_disposition")
        except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError) as error:
            errors.append((rid, str(error)))
    return errors


def recover_segment(root: Path, segment: str, *, apply: bool = False) -> dict[str, Any]:
    """One explicit recovery. No accepted input, old archive, or baseline is edited."""
    from .integrity import check_record_validity, order_chain

    root = root.resolve()
    source_path = root / segment
    if (
        source_path.parent != root / "audit"
        or source_path.resolve().parent != (root / "audit").resolve()
        or source_path.suffix != ".jsonl"
        or source_path.name == "host-cycle.jsonl"
    ):
        raise ValueError("journal_recovery_segment_path_invalid")
    current = _active_rows(root)
    completed = [
        row for row in current
        if row.get("record_type") == RECOVERY_TYPE
        and (row.get("payload") or {}).get("source_path") == segment
    ]
    if completed:
        if len(completed) != 1:
            raise ValueError("journal_recovery_duplicate_receipt")
        remaining = _active_rows(root, source_path)
        errors = recovery_errors(remaining, root)
        if errors:
            raise ValueError(f"journal_recovery_existing_invalid:{errors}")
        receipt = completed[0]
        ordered_remaining, failures = order_chain(remaining)
        if failures or check_record_validity(remaining):
            raise ValueError("journal_recovery_existing_chain_invalid")
        if source_path.exists():
            archive = _archive_path(root, receipt["payload"]["archive_path"])
            if source_path.read_bytes() != archive.read_bytes():
                raise ValueError("journal_recovery_remaining_source_changed")
            if apply:
                source_path.unlink()
        if apply:
            _advance_mark(root, ordered_remaining, receipt)
        return {"status": "already_recovered", "receipt_id": receipt["record_id"]}

    before = read_mark(root / "audit")
    unpublished_loss = False
    if source_path.exists():
        raw = source_path.read_bytes()
    else:
        rid = str((before or {}).get("recovery_receipt_id", ""))
        digest = rid.removeprefix("profile-journal-recovery:")
        if (
            not rid.startswith("profile-journal-recovery:")
            or len(digest) != 64
            or any(char not in "0123456789abcdef" for char in digest)
        ):
            raise ValueError("journal_recovery_source_missing")
        archived = root / "audit_archive" / "recoveries" / f"{source_path.stem}-{digest}.jsonl"
        raw = archived.read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("journal_recovery_archive_hash_mismatch")
        unpublished_loss = True
    source = _rows(raw)
    if not source:
        raise ValueError("journal_recovery_source_empty")
    digest = hashlib.sha256(raw).hexdigest()
    remaining = _active_rows(root, source_path)
    ordered, failures = order_chain(remaining)
    if failures or check_record_validity(remaining):
        raise ValueError("journal_recovery_retained_chain_invalid")
    by_id = {row["record_id"]: row for row in ordered}
    if len(by_id) != len(ordered) or not ordered:
        raise ValueError("journal_recovery_retained_chain_not_unique")
    previous = ordered[-1]["record_hash"]
    seen_source: set[str] = set()
    for original in source:
        if (
            original.get("record_id") in seen_source
            or original.get("record_hash") != hash_record(original)
            or original.get("prev_hash") != previous
        ):
            raise ValueError("journal_recovery_source_chain_invalid")
        seen_source.add(original["record_id"])
        previous = original["record_hash"]
        if original.get("record_type") not in ("host_input_refusal", "incident"):
            raise ValueError("journal_recovery_unsupported_source_type")
        if original.get("record_type") == "host_input_refusal" and original.get("caused_by") != []:
            raise ValueError("journal_recovery_refusal_causes_unsupported")
    original_count = len(remaining) + len(source)
    if (
        not isinstance(before, dict)
        or not isinstance(before.get("records"), int)
        or before.get("unreadable")
        or (
            unpublished_loss
            and (
                before.get("recovery_receipt_id") != f"profile-journal-recovery:{digest}"
                or before["records"] != original_count + 1
            )
        )
        or (
            not unpublished_loss
            and (
                before["records"] > len(current)
                or before.get("tip_hash") not in {row.get("record_hash") for row in current}
            )
        )
    ):
        raise ValueError("journal_recovery_high_water_invalid")
    destination = root / "audit" / "host-cycle.jsonl"
    if destination.exists():
        raise ValueError("journal_recovery_writer_segment_exists")
    archive = root / "audit_archive" / "recoveries" / f"{source_path.stem}-{digest}.jsonl"
    archive_relative = archive.relative_to(root).as_posix()
    previous = ordered[-1]["record_hash"]
    derived: list[dict[str, Any]] = []
    mappings: list[dict[str, Any]] = []
    for number, original in enumerate(source, 1):
        existing = by_id.get(original["record_id"])
        if original["record_type"] == "host_input_refusal" and existing is None:
            disposition = "adopted_refusal"
            record = copy.deepcopy(original)
            record["prev_hash"] = previous
            record["record_hash"] = hash_record(record)
        else:
            disposition = "preserved_conflict" if existing is not None else "archived_incident"
            if existing is not None and original["record_type"] != "host_input_refusal":
                raise ValueError("journal_recovery_incident_collision")
            record = make_record(
                f"audit-recovery-evidence:{digest}:{number}",
                EVIDENCE_TYPE,
                "profile-journal-recovery",
                {
                    "archive_path": archive_relative,
                    "archive_sha256": digest,
                    "source_line": number,
                    "disposition": disposition,
                    "original_record": original,
                },
                (),
                previous,
            )
        mapping = {
            "source_line": number,
            "record_id": record["record_id"],
            "record_hash": record["record_hash"],
            "disposition": disposition,
        }
        if existing is not None:
            mapping["retained_record_hash"] = existing["record_hash"]
        derived.append(record)
        mappings.append(mapping)
        previous = record["record_hash"]
    loss_id = None
    if unpublished_loss:
        loss = make_record(
            f"unpublished-recovery-loss:{digest}:{before['tip_hash']}",
            "incident",
            "profile-journal-recovery",
            {
                "status": "unpublished_recovery_projection_lost",
                "observed_high_water": before,
                "archive_path": archive_relative,
                "archive_sha256": digest,
                "original_record_count": len(source),
            },
            (derived[-1]["record_id"],),
            previous,
        )
        derived.append(loss)
        loss_id = loss["record_id"]
        previous = loss["record_hash"]
    count_before = original_count + int(unpublished_loss)
    receipt = make_record(
        f"profile-journal-recovery:{digest}",
        RECOVERY_TYPE,
        "profile-journal-recovery",
        {
            "schema_version": 1,
            "source_path": segment,
            "archive_path": archive_relative,
            "archive_sha256": digest,
            "source_count": len(source),
            "record_count_before": count_before,
            "record_count_after": count_before + 1,
            "high_water_before": before,
            "derived_records": mappings,
            "unpublished_attempt_loss": loss_id,
        },
        (derived[-1]["record_id"],),
        previous,
    )
    derived.append(receipt)
    after = ordered + derived
    if order_chain(after)[1] or check_record_validity(after):
        raise ValueError("journal_recovery_derived_chain_invalid")
    result = {
        "status": "recovered" if apply else "dry_run",
        "source_count": len(source),
        "record_count_after": len(after),
        "archive_path": archive_relative,
        "receipt_id": receipt["record_id"],
        "dispositions": {
            name: sum(item["disposition"] == name for item in mappings)
            for name in ("adopted_refusal", "preserved_conflict", "archived_incident")
        },
    }
    if not apply:
        return result
    archive.parent.mkdir(parents=True, exist_ok=True)
    if archive.exists():
        if archive.read_bytes() != raw:
            raise ValueError("journal_recovery_archive_collision")
    else:
        with archive.open("xb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
    encoded = "".join(canonical_json(row) + "\n" for row in derived)
    with destination.open("x", encoding="utf-8") as handle:
        handle.write(encoded)
        handle.flush()
        os.fsync(handle.fileno())
    backup = archive.parent / f"materialized-{receipt['record_hash']}.jsonl"
    with backup.open("x", encoding="utf-8") as handle:
        handle.write(encoded)
        handle.flush()
        os.fsync(handle.fileno())
    errors = recovery_errors(after, root)
    if errors:
        raise ValueError(f"journal_recovery_verification_failed:{errors}")
    if source_path.exists():
        source_path.unlink()
    _advance_mark(root, after, receipt)
    return result


def _advance_mark(
    root: Path, records: Sequence[Mapping[str, Any]], receipt: Mapping[str, Any],
) -> None:
    before = receipt["payload"]["high_water_before"]
    actual = read_mark(root / "audit")
    observed = observed_state(records)
    if actual != before:
        if (
            not isinstance(actual, dict)
            or actual.get("unreadable")
            or not isinstance(actual.get("records"), int)
            or actual["records"] > observed["records"]
            or actual.get("tip_hash") not in {row.get("record_hash") for row in records}
        ):
            raise ValueError("journal_recovery_high_water_changed")
        return
    if recovery_errors(records, root) or observed["records"] < before["records"]:
        raise ValueError("journal_recovery_high_water_transition_invalid")
    payload = {
        **observed,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "note": "Monotonic. Raw segment preserved and every row accounted for by a verified recovery receipt.",
        "recovery_receipt_id": receipt["record_id"],
    }
    mark_path(root / "audit").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
