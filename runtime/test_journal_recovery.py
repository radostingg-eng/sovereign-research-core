import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from .engine import canonical_json, make_record, verify_chain
from .high_water import check_high_water, read_mark
from .integrity import check_causal_integrity, load_journal_records, order_chain, run_all
from .journal_recovery import recover_segment, recovery_errors


class ProfileJournalRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        (self.root / "audit").mkdir()
        (self.root / "audit_archive").mkdir()
        self.old_archive = self.root / "audit_archive" / "historical.jsonl"
        self.old_archive.write_bytes(b"immutable historical evidence\n")
        self.genesis = self.root / "audit" / "genesis.jsonl"
        first = make_record("root", "finding", "test", {"source": "real fixture"})
        refusal = make_record(
            "refusal:one", "host_input_refusal", "runtime",
            {"input": "one.json", "reason": "original refusal"},
            (), first["record_hash"],
        )
        self.original = [first, refusal]
        self.genesis.write_text("".join(canonical_json(row) + "\n" for row in self.original))
        incident = make_record(
            "correction", "incident", "host",
            {"claim": "claims an archived parent"},
            ("archived-parent",), refusal["record_hash"],
        )
        replayed = make_record(
            "refusal:one", "host_input_refusal", "runtime",
            {"input": "one.json", "reason": "different replayed refusal"},
            (), incident["record_hash"],
        )
        unique = make_record(
            "refusal:two", "host_input_refusal", "runtime",
            {"input": "two.json", "reason": "new refusal"},
            (), replayed["record_hash"],
        )
        self.source = [incident, replayed, unique]
        self.segment = "audit/correction.jsonl"
        self.path = self.root / self.segment
        self.raw = "".join(canonical_json(row) + "\n" for row in self.source).encode()
        self.path.write_bytes(self.raw)
        self.mark = {
            "records": 5,
            "tip_hash": incident["record_hash"],
            "updated_at": incident["created_at"],
        }
        (self.root / "audit" / ".high_water.json").write_text(json.dumps(self.mark) + "\n")

    def records(self):
        return order_chain(load_journal_records(self.root / "audit"))[0]

    def test_dry_run_preserves_every_file(self):
        before = {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        report = recover_segment(self.root, self.segment)
        self.assertEqual(report["status"], "dry_run")
        self.assertEqual(report["dispositions"], {
            "adopted_refusal": 1, "preserved_conflict": 1, "archived_incident": 1,
        })
        after = {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(before, after)

    def test_recovery_preserves_raw_bytes_and_all_variants(self):
        genesis_bytes = self.genesis.read_bytes()
        report = recover_segment(self.root, self.segment, apply=True)
        self.assertFalse(self.path.exists())
        self.assertEqual((self.root / report["archive_path"]).read_bytes(), self.raw)
        self.assertEqual(self.genesis.read_bytes(), genesis_bytes)
        self.assertEqual(self.old_archive.read_bytes(), b"immutable historical evidence\n")
        records = self.records()
        self.assertEqual(len(records), 6)
        self.assertEqual(verify_chain(records), [])
        self.assertEqual(check_causal_integrity(records), [])
        self.assertEqual(recovery_errors(records, self.root), [])
        winner = next(row for row in records if row["record_id"] == "refusal:one")
        self.assertEqual(winner["payload"]["reason"], "original refusal")
        evidence = [
            row["payload"]["original_record"] for row in records
            if row["record_type"] == "audit_recovery_evidence"
        ]
        self.assertEqual(evidence, self.source[:2])
        adopted = next(row for row in records if row["record_id"] == "refusal:two")
        self.assertEqual(adopted["payload"], self.source[2]["payload"])
        self.assertEqual(adopted["created_at"], self.source[2]["created_at"])
        self.assertEqual(check_high_water(records, self.root / "audit"), [])
        self.assertGreaterEqual(read_mark(self.root / "audit")["records"], self.mark["records"])
        self.assertFalse(any(row["record_type"] == "cycle_receipt" for row in records))

    def test_completed_recovery_is_idempotent(self):
        first = recover_segment(self.root, self.segment, apply=True)
        before = {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        second = recover_segment(self.root, self.segment, apply=True)
        self.assertEqual(first["receipt_id"], second["receipt_id"])
        self.assertEqual(second["status"], "already_recovered")
        self.assertEqual(before, {
            p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()
        })

    def test_lost_unpublished_projection_is_rebuilt_from_immutable_source(self):
        first = recover_segment(self.root, self.segment, apply=True)
        mark = read_mark(self.root / "audit")
        (self.root / "audit" / "host-cycle.jsonl").unlink()
        rebuilt = recover_segment(self.root, self.segment, apply=True)
        self.assertEqual(rebuilt["receipt_id"], first["receipt_id"])
        self.assertEqual((self.root / rebuilt["archive_path"]).read_bytes(), self.raw)
        records = self.records()
        self.assertEqual(len(records), mark["records"] + 1)
        self.assertEqual(verify_chain(records), [])
        self.assertEqual(recovery_errors(records, self.root), [])
        self.assertEqual(check_high_water(records, self.root / "audit"), [])
        incident = next(row for row in records if row["record_type"] == "incident")
        self.assertEqual(incident["payload"]["observed_high_water"], mark)

    def test_lost_projection_cannot_hide_a_larger_unaccounted_tail(self):
        recover_segment(self.root, self.segment, apply=True)
        (self.root / "audit" / "host-cycle.jsonl").unlink()
        mark = read_mark(self.root / "audit")
        mark["records"] += 1
        (self.root / "audit" / ".high_water.json").write_text(json.dumps(mark) + "\n")
        with self.assertRaisesRegex(ValueError, "high_water_invalid"):
            recover_segment(self.root, self.segment, apply=True)

    def test_recovery_resumes_after_receipt_written_before_source_removed(self):
        report = recover_segment(self.root, self.segment, apply=True)
        self.path.write_bytes(self.raw)
        (self.root / "audit" / ".high_water.json").write_text(json.dumps(self.mark) + "\n")
        resumed = recover_segment(self.root, self.segment, apply=True)
        self.assertEqual(resumed["receipt_id"], report["receipt_id"])
        self.assertFalse(self.path.exists())
        self.assertEqual(check_high_water(self.records(), self.root / "audit"), [])

    def test_archive_collision_never_overwrites_evidence(self):
        digest = hashlib.sha256(self.raw).hexdigest()
        destination = self.root / "audit_archive" / "recoveries" / f"correction-{digest}.jsonl"
        destination.parent.mkdir()
        destination.write_bytes(b"existing different evidence")
        with self.assertRaisesRegex(ValueError, "archive_collision"):
            recover_segment(self.root, self.segment, apply=True)
        self.assertEqual(destination.read_bytes(), b"existing different evidence")
        self.assertEqual(self.path.read_bytes(), self.raw)
        self.assertFalse((self.root / "audit" / "host-cycle.jsonl").exists())

    def test_receipts_and_other_source_types_cannot_be_quarantined(self):
        self.source[-1]["record_type"] = "cycle_receipt"
        from .engine import hash_record
        self.source[-1]["record_hash"] = hash_record(self.source[-1])
        self.path.write_text("".join(canonical_json(row) + "\n" for row in self.source))
        with self.assertRaisesRegex(ValueError, "unsupported_source_type"):
            recover_segment(self.root, self.segment, apply=True)
        self.assertTrue(self.path.exists())

    def test_missing_raw_row_and_changed_raw_bytes_are_rejected(self):
        report = recover_segment(self.root, self.segment, apply=True)
        archive = self.root / report["archive_path"]
        archive.write_bytes(self.raw.splitlines(keepends=True)[0])
        self.assertTrue(any("archive_hash_mismatch" in reason for _, reason in recovery_errors(self.records(), self.root)))

    def test_active_evidence_variant_cannot_be_changed(self):
        recover_segment(self.root, self.segment, apply=True)
        records = self.records()
        wrapper = next(row for row in records if row["record_type"] == "audit_recovery_evidence")
        wrapper["payload"]["original_record"]["payload"]["claim"] = "invented"
        from .engine import hash_record
        wrapper["record_hash"] = hash_record(wrapper)
        errors = recovery_errors(records, self.root)
        self.assertTrue(errors)

    def test_integrity_production_entrypoint_checks_recovery_archive(self):
        report = recover_segment(self.root, self.segment, apply=True)
        (self.root / report["archive_path"]).write_bytes(b"changed\n")
        with patch("runtime.integrity.ROOT", self.root):
            failures = run_all(self.records())
        self.assertTrue(any(row.check == "recovery" and "archive_hash_mismatch" in row.detail for row in failures))

    def test_paths_outside_active_audit_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "segment_path_invalid"):
            recover_segment(self.root, "audit/../audit_archive/historical.jsonl", apply=True)
        self.assertEqual(self.old_archive.read_bytes(), b"immutable historical evidence\n")


if __name__ == "__main__":
    unittest.main()
