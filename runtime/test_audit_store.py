import copy
import tempfile
import json
import os
import unittest
import time
from pathlib import Path

from unittest import mock

from . import audit_store, integrity
from .engine import canonical_json, make_record, verify_chain
from .audit_store import AuditJournal
from .test_cycle_receipt import sample_receipt


class AuditJournalTests(unittest.TestCase):
    def test_append_chain_and_links(self):
        with tempfile.TemporaryDirectory() as d:
            journal = AuditJournal(Path(d) / "audit.jsonl")
            journal.append(record_id="r1", record_type="recommendation", agent="research", payload={"x": 1})
            journal.append(record_id="r2", record_type="decision", agent="decision", payload={"x": 2}, caused_by=("r1",))
            report = journal.validate()
            self.assertTrue(report["valid"])
            self.assertEqual(report["records"], 2)

    def test_duplicate_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            journal = AuditJournal(Path(d) / "audit.jsonl")
            journal.append(record_id="r1", record_type="x", agent="a", payload={})
            with self.assertRaises(ValueError):
                journal.append(record_id="r1", record_type="x", agent="a", payload={})

    def test_dangling_cause_is_detected(self):
        with tempfile.TemporaryDirectory() as d:
            journal = AuditJournal(Path(d) / "audit.jsonl")
            journal.append(record_id="r2", record_type="x", agent="a", payload={}, caused_by=("missing",))
            report = journal.validate()
            self.assertFalse(report["valid"])
            self.assertTrue(report["dangling_causes"])

    def test_cycle_receipt_is_validated_and_appended(self):
        with tempfile.TemporaryDirectory() as d:
            journal = AuditJournal(Path(d) / "audit.jsonl")
            receipt = sample_receipt()
            record = journal.append_cycle_receipt(receipt)
            self.assertEqual(record["record_type"], "cycle_receipt")
            self.assertEqual(record["record_id"], "cycle-receipt:cycle-20260916-0600")
            self.assertTrue(journal.validate()["valid"])

    def test_unacknowledged_hash_mismatch_still_blocks(self):
        with tempfile.TemporaryDirectory() as d:
            journal = AuditJournal(Path(d) / "audit.jsonl")
            first = journal.append(
                record_id="r1", record_type="note", agent="test", payload={"x": 1}
            )
            journal.append(
                record_id="r2", record_type="cycle_receipt", agent="test", payload={"x": 2}
            )
            records = copy.deepcopy(journal.read())
            records[-1]["payload"] = {"x": "tampered"}
            Path(d, "audit.jsonl").write_text(
                "\n".join(json.dumps(r, sort_keys=True, separators=(",", ":")) for r in records) + "\n",
                encoding="utf-8",
            )
            report = journal.validate()
            self.assertFalse(report["valid"])
            self.assertTrue(any("r2: record_hash mismatch" == e for e in report["chain_errors"]))

    def test_acknowledged_hash_mismatch_does_not_block(self):
        with tempfile.TemporaryDirectory() as d:
            journal = AuditJournal(Path(d) / "audit.jsonl")
            journal.append(
                record_id="r1", record_type="note", agent="test", payload={"x": 1}
            )
            journal.append(
                record_id="r2", record_type="cycle_receipt", agent="test", payload={"x": 2}
            )
            records = copy.deepcopy(journal.read())
            records[-1]["payload"] = {"x": "tampered"}
            Path(d, "audit.jsonl").write_text(
                "\n".join(json.dumps(r, sort_keys=True, separators=(",", ":")) for r in records) + "\n",
                encoding="utf-8",
            )
            target_hash = records[-1]["record_hash"]
            journal.append(
                record_id="sup-r2",
                record_type="supersession",
                agent="integrity-repair",
                payload={
                    "supersedes": "r2",
                    "defect": "content_mismatch",
                    "observed_hash": target_hash,
                    "reason": "Acknowledged historical hash damage is preserved as evidence and retired only through this append-only administrative record.",
                },
            )
            report = journal.validate()
            self.assertTrue(report["valid"], report)
            self.assertEqual(report["chain_errors"], [])

    def test_cycle_receipt_with_bad_hash_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            journal = AuditJournal(Path(d) / "audit.jsonl")
            receipt = sample_receipt()
            receipt["receipt_hash"] = "tampered"
            with self.assertRaises(ValueError):
                journal.append_cycle_receipt(receipt)
            self.assertEqual(journal.read(), [])


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(hasattr(os, "fork"), "requires POSIX fork")
class ConcurrentAppendTests(unittest.TestCase):
    """Two writers must not fork the chain.

    append was read-tip-then-write with nothing in between: both writers
    read the same last record, both computed the same prev_hash, and both
    appended. The journal is append-only, so the fork cannot be repaired
    by retrying.

    This forks REAL processes. An in-process test would pass against a
    completely broken lock, because a single thread never races itself --
    the same reason the engine's cron guard needed a real child process.
    Negative control run while building this: with the flock call removed,
    four writers produced 27 duplicate prev_hash values and 43 chain
    defects. With it, zero and zero.
    """

    WRITERS = 4
    PER_WRITER = 12

    def _run_writers(self, journal_path):
        children = []
        for writer in range(self.WRITERS):
            pid = os.fork()
            if pid == 0:
                try:
                    for n in range(self.PER_WRITER):
                        AuditJournal(journal_path).append(
                            record_id=f"w{writer}-{n}", record_type="finding",
                            agent="test", payload={"writer": writer, "n": n})
                except Exception:
                    os._exit(1)
                os._exit(0)
            children.append(pid)
        return sum(0 if os.waitpid(pid, 0)[1] == 0 else 1 for pid in children)

    def test_concurrent_writers_do_not_fork_the_chain(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "journal.jsonl"
            AuditJournal(path).append(record_id="root", record_type="finding",
                                      agent="test", payload={})
            failures = self._run_writers(path)
            self.assertEqual(failures, 0, "a writer process failed")

            records = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
            self.assertEqual(len(records), 1 + self.WRITERS * self.PER_WRITER,
                             "a record was lost or duplicated")

            parents = [r["prev_hash"] for r in records if r["prev_hash"]]
            self.assertEqual(len(parents), len(set(parents)),
                             "two records share a parent: the chain forked")
            self.assertEqual(verify_chain(records), [],
                             "chain does not verify after concurrent appends")

    def test_concurrent_writers_do_not_duplicate_record_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "journal.jsonl"
            AuditJournal(path).append(record_id="root", record_type="finding",
                                      agent="test", payload={})
            self._run_writers(path)
            records = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
            ids = [r["record_id"] for r in records]
            self.assertEqual(len(ids), len(set(ids)))

    def test_a_duplicate_id_is_still_refused_under_the_lock(self):
        # The duplicate check moved inside the critical section; make sure
        # it still refuses rather than being bypassed by the lock rewrite.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "journal.jsonl"
            journal = AuditJournal(path)
            journal.append(record_id="only-once", record_type="finding",
                           agent="test", payload={})
            with self.assertRaises(ValueError) as ctx:
                journal.append(record_id="only-once", record_type="finding",
                               agent="test", payload={})
            self.assertIn("duplicate_record_id", str(ctx.exception))

    def test_the_lock_file_does_not_pollute_the_journal_directory_scan(self):
        # The lock lives next to the journal; a .lock file must not be
        # mistaken for journal content by anything globbing *.jsonl.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "journal.jsonl"
            AuditJournal(path).append(record_id="r", record_type="finding",
                                      agent="test", payload={})
            self.assertEqual(sorted(p.name for p in Path(tmp).glob("*.jsonl")),
                             ["journal.jsonl"])


class ScopedAuditJournalTests(unittest.TestCase):
    def test_scoped_read_orders_chain_across_segments(self):
        with tempfile.TemporaryDirectory() as tmp:
            scope = Path(tmp) / "audit"
            scope.mkdir()

            root = AuditJournal(scope / "zzz-old.jsonl", audit_dir=scope)
            root_record = root.append(
                record_id="root",
                record_type="finding",
                agent="test",
                payload={"segment": "old"},
            )
            child = AuditJournal(scope / "aaa-new.jsonl", audit_dir=scope)
            child_record = child.append(
                record_id="child",
                record_type="finding",
                agent="test",
                payload={"segment": "new"},
            )
            tip = AuditJournal(scope / "host-cycle.jsonl", audit_dir=scope)
            tip_record = tip.append(
                record_id="grandchild",
                record_type="finding",
                agent="test",
                payload={"segment": "tip"},
            )

            self.assertEqual(
                tip_record["prev_hash"],
                child_record["record_hash"],
            )
            self.assertEqual(
                [record["record_id"] for record in tip.read()],
                [root_record["record_id"], child_record["record_id"], "grandchild"],
            )

    def test_scoped_append_refuses_duplicate_record_id_in_another_segment(self):
        with tempfile.TemporaryDirectory() as tmp:
            scope = Path(tmp) / "audit"
            scope.mkdir()

            AuditJournal(scope / "alpha.jsonl").append(
                record_id="dup",
                record_type="finding",
                agent="test",
                payload={"segment": "alpha"},
            )

            with self.assertRaisesRegex(ValueError, "duplicate_record_id:dup"):
                AuditJournal(scope / "beta.jsonl", audit_dir=scope).append(
                    record_id="dup",
                    record_type="finding",
                    agent="test",
                    payload={"segment": "beta"},
                )

    def test_scoped_append_idempotent_still_checks_payload_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            scope = Path(tmp) / "audit"
            scope.mkdir()

            AuditJournal(scope / "alpha.jsonl").append(
                record_id="same",
                record_type="finding",
                agent="test",
                payload={"value": 1},
            )

            with self.assertRaisesRegex(
                ValueError,
                "idempotent_record_mismatch:same",
            ):
                AuditJournal(scope / "beta.jsonl", audit_dir=scope).append_idempotent(
                    record_id="same",
                    record_type="finding",
                    agent="test",
                    payload={"value": 2},
                )

    def test_scoped_read_refuses_duplicate_record_ids_across_segments(self):
        with tempfile.TemporaryDirectory() as tmp:
            scope = Path(tmp) / "audit"
            scope.mkdir()

            AuditJournal(scope / "first.jsonl").append(
                record_id="dup",
                record_type="finding",
                agent="test",
                payload={"segment": "first"},
            )
            AuditJournal(scope / "second.jsonl").append(
                record_id="dup",
                record_type="finding",
                agent="test",
                payload={"segment": "second"},
            )

            with self.assertRaisesRegex(ValueError, "duplicate_record_id:dup"):
                AuditJournal(scope / "first.jsonl", audit_dir=scope).read()

    def test_scoped_read_refuses_tampered_record_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            scope = Path(tmp) / "audit"
            scope.mkdir()
            path = scope / "first.jsonl"
            journal = AuditJournal(path, audit_dir=scope)
            journal.append(
                record_id="root",
                record_type="finding",
                agent="test",
                payload={"value": 1},
            )
            record = json.loads(path.read_text(encoding="utf-8").strip())
            record["payload"]["value"] = 2
            path.write_text(json.dumps(record) + "\n", encoding="utf-8")

            with self.assertRaisesRegex(
                ValueError,
                "content does not hash to its stored record_hash",
            ):
                AuditJournal(scope / "second.jsonl", audit_dir=scope).append(
                    record_id="child",
                    record_type="finding",
                    agent="test",
                    payload={"value": 3},
                )

    def test_default_read_stays_single_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "journal.jsonl"
            sibling = Path(tmp) / "other.jsonl"
            AuditJournal(path).append(
                record_id="root",
                record_type="finding",
                agent="test",
                payload={"segment": "primary"},
            )
            sibling.write_text(
                json.dumps({
                    "record_id": "other",
                    "record_type": "finding",
                    "agent": "test",
                    "payload": {"segment": "sibling"},
                }) + "\n",
                encoding="utf-8",
            )

            self.assertEqual(
                [record["record_id"] for record in AuditJournal(path).read()],
                ["root"],
            )


class ReadCacheTests(unittest.TestCase):
    """read() parses and verifies the journal once, then reuses that result
    for as long as the shard files are provably unchanged (#416)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.scope = Path(tmp.name) / "audit"
        self.scope.mkdir()
        self.path = self.scope / "host-cycle.jsonl"
        self.journal = AuditJournal(self.path, audit_dir=self.scope)
        self.journal.append(
            record_id="r1", record_type="finding", agent="test",
            payload={"x": 1, "items": [{"k": "v"}]},
        )
        self.journal.append(
            record_id="r2", record_type="finding", agent="test",
            payload={"x": 2}, caused_by=("r1",),
        )

    def fresh_read(self):
        return AuditJournal(self.path, audit_dir=self.scope).read()

    def counted_full_checks(self):
        return mock.patch.object(
            integrity, "check_record_validity",
            wraps=integrity.check_record_validity,
        )

    def test_repeated_reads_verify_the_journal_once(self):
        self.journal.read()
        with self.counted_full_checks() as full:
            for _ in range(5):
                records = self.journal.read()
        full.assert_not_called()
        self.assertEqual(records, self.fresh_read())

    def test_append_through_the_api_extends_the_cache(self):
        self.journal.read()
        with self.counted_full_checks() as full:
            self.journal.append(
                record_id="r3", record_type="finding", agent="test",
                payload={"x": 3}, caused_by=("r2",),
            )
            _, created = self.journal.append_idempotent(
                record_id="r4", record_type="finding", agent="test",
                payload={"x": 4},
            )
            records = self.journal.read()
        full.assert_not_called()
        self.assertTrue(created)
        self.assertEqual([r["record_id"] for r in records], ["r1", "r2", "r3", "r4"])
        self.assertEqual(records, self.fresh_read())
        self.assertEqual(verify_chain(records), [])

    def test_append_by_another_process_invalidates_the_cache(self):
        self.journal.read()
        pid = os.fork()
        if pid == 0:
            try:
                AuditJournal(self.path, audit_dir=self.scope).append(
                    record_id="from-child", record_type="finding",
                    agent="child", payload={"x": 9},
                )
            except BaseException:
                os._exit(1)
            os._exit(0)
        self.assertEqual(os.waitpid(pid, 0)[1], 0)

        records = self.journal.read()

        self.assertEqual(records[-1]["record_id"], "from-child")
        self.assertEqual(records, self.fresh_read())

    def test_direct_file_append_is_seen_and_verified(self):
        tip = self.journal.read()[-1]
        record = make_record("direct", "finding", "other", {"x": 5},
                             (), tip["record_hash"])
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(canonical_json(record) + "\n")

        with self.counted_full_checks() as full:
            records = self.journal.read()

        full.assert_called_once()
        self.assertEqual([r["record_id"] for r in records], ["r1", "r2", "direct"])

    def test_new_shard_file_invalidates_the_cache(self):
        self.journal.read()
        AuditJournal(self.scope / "zz-other.jsonl", audit_dir=self.scope).append(
            record_id="other-shard", record_type="finding", agent="other",
            payload={},
        )
        self.assertEqual(self.journal.read()[-1]["record_id"], "other-shard")

    def test_truncation_and_rewrite_invalidate_the_cache(self):
        lines = self.path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(self.journal.read()), 2)

        self.path.write_text(lines[0] + "\n", encoding="utf-8")
        self.assertEqual([r["record_id"] for r in self.journal.read()], ["r1"])

        self.path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.assertEqual(len(self.journal.read()), 2)

        tampered = lines[1].replace('"x":2', '"x":7')
        self.assertEqual(len(tampered), len(lines[1]))
        self.path.write_text(lines[0] + "\n" + tampered + "\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "content does not hash"):
            self.journal.read()

    def test_same_size_rewrite_is_caught_when_stat_cannot_see_it(self):
        # A filesystem whose timestamps did not move between the two writes:
        # every stat field matches, so only the byte comparison can notice.
        frozen_ns = time.time_ns()

        def coarse_key(st):
            return (st.st_dev, st.st_ino, st.st_size, frozen_ns, frozen_ns)

        with mock.patch.object(audit_store, "_stat_key", coarse_key):
            journal = AuditJournal(self.path, audit_dir=self.scope)
            self.assertEqual(len(journal.read()), 2)
            text = self.path.read_text(encoding="utf-8")
            tampered = text.replace('"x":2', '"x":7')
            self.assertEqual(len(tampered), len(text))
            self.path.write_text(tampered, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "content does not hash"):
                journal.read()

    def test_mutating_a_returned_record_cannot_change_later_reads(self):
        expected = self.fresh_read()
        records = self.journal.read()

        with self.assertRaises(TypeError):
            records[0]["payload"]["x"] = 99
        with self.assertRaises(TypeError):
            records[0]["payload"]["items"][0]["k"] = "changed"
        with self.assertRaises(TypeError):
            records[1]["caused_by"].append("r9")
        with self.assertRaises(TypeError):
            records[0].update({"record_id": "renamed"})
        with self.assertRaises(TypeError):
            records[0]["payload"].pop("x")
        records.pop()
        records.append({"record_id": "injected"})

        private = copy.deepcopy(self.journal.read()[0])
        private["payload"]["items"][0]["k"] = "changed"
        top = dict(self.journal.read()[1])
        top["record_id"] = "renamed"
        existing, created = self.journal.append_idempotent(
            record_id="r1", record_type="finding", agent="test",
            payload={"x": 1, "items": [{"k": "v"}]},
        )
        existing["payload"]["x"] = 100

        self.assertFalse(created)
        self.assertEqual(self.journal.read(), expected)
        self.assertEqual(json.loads(json.dumps(self.journal.read())), expected)

    def test_a_record_a_full_read_would_reject_is_not_cached(self):
        # U+2028 is a str.splitlines() boundary that canonical_json leaves
        # unescaped, so a full read splits this line and fails to parse it.
        self.journal.read()
        self.journal.append(
            record_id="r3", record_type="finding", agent="test",
            payload={"text": "a\u2028b"},
        )
        with self.assertRaisesRegex(ValueError, "invalid JSON"):
            self.journal.read()

    def test_single_file_journal_is_cached_and_invalidated(self):
        path = self.scope.parent / "single.jsonl"
        journal = AuditJournal(path)
        journal.append(record_id="a", record_type="x", agent="t", payload={})
        self.assertEqual([r["record_id"] for r in journal.read()], ["a"])
        journal.append(record_id="b", record_type="x", agent="t", payload={})
        self.assertEqual([r["record_id"] for r in journal.read()], ["a", "b"])
        path.write_text("", encoding="utf-8")
        self.assertEqual(journal.read(), [])
        path.unlink()
        self.assertEqual(journal.read(), [])


@unittest.skipUnless(hasattr(os, "fork"), "requires POSIX fork")
class ScopedConcurrentAppendTests(unittest.TestCase):
    WRITERS = 2
    PER_WRITER = 16

    def _run_writers(self, scope: Path) -> int:
        start_r, start_w = os.pipe()
        children = []
        try:
            for writer, filename in enumerate(("alpha.jsonl", "beta.jsonl")):
                path = scope / filename
                pid = os.fork()
                if pid == 0:
                    try:
                        os.close(start_w)
                        os.read(start_r, 1)
                        journal = AuditJournal(path, audit_dir=scope)
                        for n in range(self.PER_WRITER):
                            journal.append(
                                record_id=f"{path.stem}-{writer}-{n}",
                                record_type="finding",
                                agent="test",
                                payload={"writer": writer, "n": n},
                            )
                            time.sleep(0.001)
                    except Exception:
                        os._exit(1)
                    os._exit(0)
                children.append(pid)
            os.close(start_r)
            os.write(start_w, b"xy")
        finally:
            try:
                os.close(start_w)
            except OSError:
                pass
            try:
                os.close(start_r)
            except OSError:
                pass
        return sum(0 if os.waitpid(pid, 0)[1] == 0 else 1 for pid in children)

    def test_scoped_writers_do_not_fork_across_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            scope = Path(tmp) / "audit"
            scope.mkdir()

            AuditJournal(scope / "seed.jsonl", audit_dir=scope).append(
                record_id="seed",
                record_type="finding",
                agent="test",
                payload={},
            )

            failures = self._run_writers(scope)
            self.assertEqual(failures, 0, "a scoped writer process failed")

            records = AuditJournal(scope / "seed.jsonl", audit_dir=scope).read()
            self.assertEqual(
                len(records),
                1 + self.WRITERS * self.PER_WRITER,
            )
            self.assertEqual(verify_chain(records), [])
