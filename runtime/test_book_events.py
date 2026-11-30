"""runtime.book_events: atomic spool files, idempotent journal ingestion,
the executor-pass guard and the NEXT_RUN summary. Synthetic data only."""

import json
import os
import stat
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from runtime import book_events as be
from runtime.audit_store import AuditJournal
from runtime.run_host_cycle import main

CHECKED = datetime(2026, 10, 27, 5, 30, tzinfo=timezone.utc)


@contextmanager
def chdir(path: Path):
    previous = os.getcwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(previous)


class SpoolCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.state = self.base / "state"
        self.spool = self.state / "spool"
        self.journal = AuditJournal(self.base / "journal.jsonl")

    def tearDown(self):
        self.tmp.cleanup()

    def write_event(self, event_type="assignment", underlying="XYZ",
                    day="2026-10-26"):
        return be.write_spool_file(self.state, be.EVENT_KIND, be.event_payload(
            day, event_type, underlying))

    def write_feed(self, status="ok", day="2026-10-26", reason=None,
                   checked=CHECKED):
        return be.write_spool_file(self.state, be.FEED_KIND, be.feed_payload(
            status, day, reason, checked))

    def names(self, directory=""):
        folder = self.spool / directory if directory else self.spool
        return sorted(p.name for p in folder.glob("*.json"))


class SpoolTests(SpoolCase):
    def test_spool_files_are_private_and_temp_files_are_invisible(self):
        path = self.write_event()
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.spool.stat().st_mode), 0o700)
        (self.spool / ".book-event-x.json.partial").write_text("{")
        (self.spool / ".hidden.json").write_text("{")
        self.assertEqual(be.pending_spool_files(self.spool), [path])

    def test_a_crash_before_the_rename_leaves_no_spool_file(self):
        with mock.patch.object(be.os, "replace",
                               side_effect=OSError("synthetic crash")):
            with self.assertRaises(OSError):
                self.write_event()
        self.assertEqual(list(self.spool.iterdir()), [])

    def test_event_id_is_stable_and_account_free(self):
        first = be.event_payload("2026-10-26", "assignment", "XYZ")
        second = be.event_payload("2026-10-26", "assignment", "XYZ")
        self.assertEqual(first["event_id"], second["event_id"])
        self.assertNotEqual(first["event_id"], be.event_payload(
            "2026-10-27", "assignment", "XYZ")["event_id"])

    def test_contract_detail_never_validates(self):
        for symbol in ("XYZ   261120P00050000", "XYZ 50 P", "", "1234567",
                       "xyz\n", "A" * 13):
            with self.subTest(symbol=symbol):
                with self.assertRaises(ValueError):
                    be.event_payload("2026-10-26", "assignment", symbol)


class IngestTests(SpoolCase):
    def test_ingest_appends_once_and_acks(self):
        self.write_event()
        self.write_feed()
        report = be.ingest_spool(self.journal, state_dir=self.state)
        self.assertEqual((report["appended"], report["deferred"]), (2, 0))
        self.assertEqual(self.names(), [])
        self.assertEqual(len(self.names("acked")), 2)
        records = self.journal.read()
        self.assertEqual(sorted(r["record_type"] for r in records),
                         ["book_event", "book_feed"])
        event = next(r for r in records if r["record_type"] == "book_event")
        self.assertEqual(event["record_id"],
                         "book-event:" + event["payload"]["event_id"])
        self.assertEqual(set(event["payload"]), {
            "event_id", "statement_date", "event_type", "underlying", "source"})

    def test_crash_between_append_and_ack_replays_without_duplicates(self):
        self.write_event()
        self.write_event("expiry_worthless", "ABC")
        real_move = be._move
        calls = []

        def crash_once(path, directory):
            calls.append(path.name)
            if len(calls) == 1:
                raise OSError("synthetic crash after append")
            return real_move(path, directory)

        with mock.patch.object(be, "_move", side_effect=crash_once):
            first = be.ingest_spool(self.journal, state_dir=self.state)
        self.assertEqual((first["appended"], first["deferred"]), (0, 2))
        self.assertEqual(len(self.journal.read()), 1)
        self.assertEqual(len(self.names()), 2)
        second = be.ingest_spool(self.journal, state_dir=self.state)
        self.assertEqual((second["replayed"], second["appended"]), (1, 1))
        records = self.journal.read()
        self.assertEqual(len(records), 2)
        self.assertEqual(len({r["record_id"] for r in records}), 2)
        self.assertEqual(self.names(), [])
        self.assertEqual(len(self.names("acked")), 2)

    def test_tampered_file_is_rejected_not_journaled_or_deleted(self):
        path = self.write_event()
        document = json.loads(path.read_text())
        document["payload"]["account"] = "U0000001"
        path.write_text(json.dumps(document))
        report = be.ingest_spool(self.journal, state_dir=self.state)
        self.assertEqual(report["rejected"], 1)
        self.assertEqual(self.journal.read(), [])
        self.assertEqual(self.names("rejected"), [path.name])

    def test_old_unacked_files_are_still_ingested(self):
        path = self.write_event()
        os.utime(path, (0, 0))
        report = be.ingest_spool(self.journal, state_dir=self.state)
        self.assertEqual(report["appended"], 1)

    def test_journal_failure_keeps_every_file(self):
        self.write_event()
        self.write_feed()
        with mock.patch.object(self.journal, "append_idempotent",
                               side_effect=ValueError("scoped_journal_invalid:x")):
            report = be.ingest_spool(self.journal, state_dir=self.state)
        self.assertEqual(report["deferred"], 2)
        self.assertEqual(len(self.names()), 2)

    def test_no_private_dirs_is_a_no_op(self):
        report = be.ingest_spool(self.journal, state_dir=self.base / "missing")
        self.assertEqual(report["spool"], "absent")
        self.assertFalse(self.journal.path.exists())


class ExecutorHookTests(SpoolCase):
    def test_test_or_fallback_journals_never_consume_the_spool(self):
        self.write_event()
        inputs = self.base / "host_input"
        inputs.mkdir()
        with mock.patch.dict(os.environ, {be.STATE_DIR_ENV: str(self.state)}):
            code = main(["--input-dir", str(inputs), "--journal",
                         str(self.base / "j.jsonl"),
                         "--executor-origin", "local_primary"])
        self.assertEqual(code, 0)
        self.assertEqual(len(self.names()), 1)
        self.assertFalse((self.base / "j.jsonl").exists())

    def test_local_primary_pass_ingests_into_the_canonical_journal(self):
        self.write_event()
        profile = self.base / "profile"
        (profile / "host_input").mkdir(parents=True)
        with chdir(profile), mock.patch.dict(
                os.environ, {be.STATE_DIR_ENV: str(self.state),
                             "SOVEREIGN_PROFILE_DIR": str(profile)}):
            code = main(["--input-dir", "host_input",
                         "--executor-origin", "local_primary"])
        self.assertEqual(code, 0)
        self.assertEqual(self.names(), [])
        journal = AuditJournal(profile / "audit" / "host-cycle.jsonl",
                               audit_dir=profile / "audit")
        self.assertEqual([r["record_type"] for r in journal.read()],
                         ["book_event"])

    def test_without_private_dirs_the_pass_changes_nothing(self):
        profile = self.base / "profile"
        (profile / "host_input").mkdir(parents=True)
        with chdir(profile), mock.patch.dict(
                os.environ, {be.STATE_DIR_ENV: str(self.base / "absent"),
                             "SOVEREIGN_PROFILE_DIR": str(profile)}):
            main(["--input-dir", "host_input",
                  "--executor-origin", "local_primary"])
        self.assertFalse((self.base / "absent").exists())
        self.assertFalse((profile / "audit" / "host-cycle.jsonl").exists())


class SummaryTests(SpoolCase):
    def test_summary_uses_the_latest_feed_and_its_statement_date(self):
        self.write_event("assignment", "XYZ", "2026-10-23")
        self.write_event("expiry_worthless", "ABC")
        self.write_event("assignment", "XYZ")
        self.write_feed("ok", "2026-10-23", checked=datetime(
            2026, 10, 24, 5, 30, tzinfo=timezone.utc))
        self.write_feed("ok", "2026-10-26")
        self.write_feed("unavailable", "2026-10-26", "ibkr_lock",
                        checked=datetime(2026, 10, 25, 5, 30, tzinfo=timezone.utc))
        be.ingest_spool(self.journal, state_dir=self.state)
        summary = be.book_feed_summary(self.journal.read())
        self.assertEqual(summary["book_feed"], {
            "status": "ok", "statement_date": "2026-10-26", "reason": None})
        self.assertEqual(summary["book_events"], [
            {"type": "assignment", "underlying": "XYZ"},
            {"type": "expiry_worthless", "underlying": "ABC"}])

    def test_no_records_means_no_feed_yet(self):
        self.assertEqual(be.book_feed_summary([])["book_feed"], {
            "status": "unavailable", "statement_date": None,
            "reason": "no_feed_yet"})


if __name__ == "__main__":
    unittest.main()
