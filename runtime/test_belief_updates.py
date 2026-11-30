"""What changed my mind (runtime/belief_updates.py)."""

import json
import pathlib
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from .admission_policy import admit_with_quarantine
from .audit_store import AuditJournal
from .belief_updates import (
    RECORD_TYPE,
    derive_changes,
    persist_belief_updates,
    summarise,
)
from .run_host_cycle import main, validate_input
from .test_run_host_cycle import full_cycle_input

CUTOVER = "runtime.belief_updates.BELIEF_UPDATES_EFFECTIVE_AT"
PAST = "2026-09-01T00:00:00Z"
PRIOR = "cycle-20260915T120000Z-qqqqprior"
LATE = "cycle-20260916T170000Z-qqqqlate"
NOW = "cycle-20260916T140000Z-qqqqnow"


def record(record_id, record_type, payload, created_at, cycle_id=None):
    return {"record_id": record_id, "record_type": record_type,
            "created_at": created_at, "payload": payload,
            "caused_by": [f"cycle-receipt:{cycle_id}"] if cycle_id else []}


def decision(cycle_id, status, created_at, *, rationale="r",
             mode="production-host-full-cycle", findings=(), **extra):
    return [
        record(f"cycle-stage:{cycle_id}:decision", "cycle_stage", {
            "cycle_id": cycle_id, "stage_id": "decision",
            "output": {"decision_status": status, "rationale": rationale,
                       "findings": [{"id": f} for f in findings]}},
            created_at, cycle_id),
        record(f"cycle-receipt:{cycle_id}", "cycle_receipt", {
            "cycle_id": cycle_id, "decision_status": status, "mode": mode,
            "completed_at": created_at, **extra}, created_at),
    ]


def journal():
    return [
        *decision(PRIOR, "wait", "2026-09-15T12:30:00+00:00",
                  rationale="Wait for the QQQQ filing.",
                  findings=["qqqq-old"],
                  decision_change_conditions=[{"id": "cond-filing"}]),
        record("adversarial-dispute:d-old", "adversarial_dispute",
               {"cycle_id": PRIOR}, "2026-09-15T12:31:00+00:00", PRIOR),
        record("opportunity-event:qqqq-1", "opportunity_event", {
            "cycle_id": PRIOR, "opportunity_id": "opportunity-qqqq",
            "from_state": None, "to_state": "watch", "thesis": "QQQQ FCF",
            "identity": {"instrument": "qqqq"}},
            "2026-09-15T12:32:00+00:00", PRIOR),
        *decision(LATE, "recommended", "2026-09-16T17:30:00+00:00",
                  findings=["qqqq-late"]),
    ]


def row(**over):
    value = {
        "subject": "QQQQ", "kind": "changed",
        "prior_card_id": f"card:cycle:{PRIOR}",
        "new_view": "researching: the filing narrowed the FCF gap",
        "evidence_ids": ["finding:x", "finding:qqqq-old"],
        "change_back": "the 10-Q shows FCF below the guide",
    }
    value.update(over)
    return value


def cycle(rows, **over):
    return full_cycle_input(cycle_id=NOW, belief_updates=rows, **over)


def belief_errors(errors):
    return sorted(e for e in errors if e.startswith("belief_update"))


class ValidationTests(unittest.TestCase):
    def validate(self, rows, records=None, **over):
        return belief_errors(validate_input(
            cycle(rows, **over), "x.json",
            records=journal() if records is None else records))

    def test_pre_cutover_rows_are_not_read(self):
        bad = [row(prior_card_id="card:cycle:nope", kind="maybe"), 7]
        self.assertEqual(self.validate(bad), [])
        data = cycle(bad)
        result = admit_with_quarantine(
            data, data, validate=lambda d: validate_input(
                d, "x.json", records=journal()))
        self.assertEqual(result.data["belief_updates"], bad)
        self.assertFalse(any(a["code"].startswith("belief_update")
                             for a in result.quarantine_actions))

    def test_prior_ids_resolve_by_card_decision_and_idea(self):
        with patch(CUTOVER, PAST):
            for prior in (f"card:cycle:{PRIOR}",
                          f"cycle-stage:{PRIOR}:decision",
                          f"cycle-receipt:{PRIOR}",
                          "opportunity-event:qqqq-1"):
                self.assertEqual(self.validate([row(prior_card_id=prior)]),
                                 [], prior)

    def test_evidence_resolves_own_refs_and_earlier_journal_ids(self):
        dispute = {"dispute_id": "d-now"}
        evidence = ["finding:x", "stage:decision", "condition:cond-filing",
                    "adversarial-dispute:d-now", "adversarial-dispute:d-old",
                    "finding:qqqq-old", f"cycle-receipt:{PRIOR}"]
        with patch(CUTOVER, PAST):
            self.assertEqual(self.validate(
                [row(evidence_ids=evidence)],
                adversarial_disputes=[dispute]), [])

    def test_unknown_and_later_ids_are_warned(self):
        with patch(CUTOVER, PAST):
            errors = self.validate([
                row(prior_card_id=f"card:cycle:{LATE}",
                    evidence_ids=["finding:qqqq-late", "finding:x",
                                  "condition:made-up", 3]),
                row(prior_card_id=f"cycle-receipt:{NOW}"),
            ])
        self.assertEqual(errors, [
            "belief_update_evidence_unknown:0:0:finding:qqqq-late",
            "belief_update_evidence_unknown:0:2:condition:made-up",
            "belief_update_evidence_unknown:0:3:",
            f"belief_update_prior_unknown:0:card:cycle:{LATE}",
            f"belief_update_prior_unknown:1:cycle-receipt:{NOW}",
        ])

    def test_malformed_rows(self):
        with patch(CUTOVER, PAST):
            self.assertEqual(self.validate("x"), ["belief_updates_not_list"])
            errors = self.validate([
                "x", row(kind="maybe"), row(change_back=""),
                row(kind="held", held_because=None),
                row(new_probability=1.5, evidence_ids="finding:x"),
            ])
        self.assertEqual(errors, [
            "belief_update_invalid:0:not_object",
            "belief_update_invalid:1:kind",
            "belief_update_invalid:2:change_back",
            "belief_update_invalid:3:held_because",
            "belief_update_invalid:4:evidence_ids",
            "belief_update_invalid:4:new_probability",
        ])


class AdmissionTests(unittest.TestCase):
    def admit(self, data):
        return admit_with_quarantine(
            data, data, validate=lambda d: validate_input(
                d, "x.json", records=journal()))

    def test_admission_drops_only_what_does_not_resolve(self):
        rows = [
            row(prior_card_id="card:cycle:nope",
                evidence_ids=["finding:nope", "finding:x"]),
            row(kind="maybe"),
            row(kind="held", held_because="the dispute was answered",
                new_probability=2),
        ]
        with patch(CUTOVER, PAST):
            result = self.admit(cycle(rows))
            self.assertFalse(result.refused and any(
                e.startswith("belief") for e in result.integrity_errors))
            kept = result.data["belief_updates"]
            self.assertEqual(len(kept), 2)
            self.assertIsNone(kept[0]["prior_card_id"])
            self.assertEqual(kept[0]["evidence_ids"], ["finding:x"])
            self.assertNotIn("new_probability", kept[1])
            self.assertEqual(result.persisted_data["belief_updates"], kept)
            actions = {a["error"]: a["action"]
                       for a in result.quarantine_actions
                       if a["code"].startswith("belief_update")}
            self.assertEqual(
                actions["belief_update_prior_unknown:0:card:cycle:nope"],
                "dropped:belief_updates[0].prior_card_id")
            self.assertEqual(
                actions["belief_update_invalid:1:kind"],
                "dropped:belief_updates[1]")
            # Re-admitting the cleaned data finds nothing more to drop.
            again = self.admit(result.data)
            self.assertEqual(again.data["belief_updates"], kept)
            self.assertFalse(any(a["code"].startswith("belief_update")
                                 for a in again.quarantine_actions))

    def test_a_later_journal_gives_the_same_answer(self):
        rows = [row(prior_card_id=f"card:cycle:{LATE}")]
        with patch(CUTOVER, PAST):
            early = validate_input(cycle(rows), "x.json",
                                   records=journal()[:-2])
            later = validate_input(cycle(rows), "x.json", records=journal())
        self.assertEqual(belief_errors(early), belief_errors(later))


class _Clock(datetime):
    fixed = datetime(2026, 9, 16, 14, 30, tzinfo=timezone.utc)

    @classmethod
    def now(cls, tz=None):
        return cls.fixed


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="belief-"))
        self.addCleanup(shutil.rmtree, self.tmp)

    def test_records_link_the_prior_by_id_and_are_never_rewritten(self):
        self.enterContext(patch("runtime.engine.datetime", _Clock))
        journal_ = AuditJournal(self.tmp / "journal.jsonl")
        for item in journal()[:-2]:
            journal_.append(record_id=item["record_id"],
                            record_type=item["record_type"], agent="test",
                            caused_by=item["caused_by"],
                            payload=item["payload"])
        data = cycle([row(evidence_ids=["finding:x", "finding:nope"]),
                      row(kind="held", held_because="no new fact",
                          prior_card_id="opportunity-event:qqqq-1",
                          evidence_ids=["condition:cond-filing"])])
        journal_.append(record_id=f"cycle-receipt:{NOW}",
                        record_type="cycle_receipt", agent="test",
                        payload={"cycle_id": NOW})
        data["snapshot"]["as_of"] = _Clock.fixed.isoformat()
        receipt = {"cycle_id": NOW, "decision_status": "researching"}
        with patch(CUTOVER, PAST):
            self.assertEqual(persist_belief_updates(data, journal_, receipt),
                             2)
            data["belief_updates"][0]["new_view"] = "edited later"
            self.assertEqual(persist_belief_updates(data, journal_, receipt),
                             0)
        persisted = [r for r in journal_.read()
                     if r["record_type"] == RECORD_TYPE]
        self.assertEqual([r["record_id"] for r in persisted],
                         [f"belief-update:{NOW}:0", f"belief-update:{NOW}:1"])
        changed, held = (r["payload"] for r in persisted)
        self.assertEqual(changed["prior"], {
            "card_id": f"card:cycle:{PRIOR}", "cycle_id": PRIOR,
            "status": "wait", "thesis": "Wait for the QQQQ filing."})
        self.assertEqual(changed["evidence_ids"], ["finding:x"])
        self.assertEqual(changed["new_view"],
                         "researching: the filing narrowed the FCF gap")
        self.assertEqual(persisted[0]["caused_by"],
                         [f"cycle-receipt:{NOW}", f"cycle-receipt:{PRIOR}"])
        self.assertEqual(held["prior"]["status"], "watch")
        self.assertEqual(held["prior"]["opportunity_id"], "opportunity-qqqq")
        self.assertEqual(held["held_because"], "no new fact")
        self.assertIsNone(held["change_back"])
        self.assertTrue(journal_.validate()["valid"])

    def test_pre_cutover_cycle_writes_nothing(self):
        journal_ = AuditJournal(self.tmp / "journal.jsonl")
        self.assertEqual(persist_belief_updates(
            cycle([row()]), journal_, {"cycle_id": NOW}), 0)
        self.assertFalse(journal_.path.exists() and journal_.read())

    def test_executor_pass_persists_explains_and_reports(self):
        inputs = self.tmp / "host_input"
        inputs.mkdir()
        journal_path = self.tmp / "journal.jsonl"
        first = full_cycle_input(cycle_id="cycle-20260916T140000Z-qqqqa")
        argv = ["--input-dir", str(inputs), "--journal", str(journal_path)]
        (inputs / "a.json").write_text(json.dumps(first), encoding="utf-8")
        with patch(CUTOVER, PAST), patch("runtime.engine.datetime", _Clock):
            self.assertEqual(main(argv), 0)
            second = full_cycle_input(
                cycle_id="cycle-20260916T150000Z-qqqqb",
                as_of="2026-09-16T15:00:00Z",
                belief_updates=[row(
                    prior_card_id="card:cycle:cycle-20260916T140000Z-qqqqa",
                    evidence_ids=["finding:x", "finding:invented"])])
            second["market_sessions"]["observed_at"] = "2026-09-16T15:00:00Z"
            second["decision"]["status"] = "researching"
            stage = next(s for s in second["cognitive_stages"]
                         if s["stage_id"] == "decision")
            stage["output"]["decision_status"] = "researching"
            (inputs / "b.json").write_text(json.dumps(second),
                                           encoding="utf-8")
            _Clock.fixed = datetime(2026, 9, 16, 15, 30, tzinfo=timezone.utc)
            try:
                self.assertEqual(main(argv), 0)
                self.assertEqual(main(argv), 0)
            finally:
                _Clock.fixed = datetime(2026, 9, 16, 14, 30,
                                        tzinfo=timezone.utc)
        records = AuditJournal(journal_path).read()
        rows = [r for r in records if r["record_type"] == RECORD_TYPE]
        self.assertEqual([r["record_id"] for r in rows],
                         ["belief-update:cycle-20260916T150000Z-qqqqb:0"])
        payload = rows[0]["payload"]
        self.assertEqual(payload["prior"]["status"], "wait")
        self.assertEqual(payload["prior"]["cycle_id"],
                         "cycle-20260916T140000Z-qqqqa")
        self.assertEqual(payload["evidence_ids"], ["finding:x"])
        self.assertEqual(payload["decision_status"], "researching")
        receipt = next(r["payload"] for r in records
                       if r["record_id"]
                       == "cycle-receipt:cycle-20260916T150000Z-qqqqb")
        self.assertIn("belief_update_evidence_unknown:0:1:finding:invented",
                      receipt["admission_warnings"])
        changes = derive_changes(records)
        self.assertEqual([(c["subject"], c["prior_status"], c["status"],
                           c["explained_by"]) for c in changes], [
            ("QQQQ", "wait", "researching", [rows[0]["record_id"]])])
        feedback = json.loads((inputs / "FEEDBACK.json").read_text("utf-8"))
        self.assertIn("unexplained", feedback["belief_updates"])
        week = summarise(records, now=datetime(2026, 9, 17,
                                               tzinfo=timezone.utc))
        self.assertEqual((week["derived_changes"], week["explained"],
                          week["host_rows"]["changed"],
                          week["host_rows"]["prior_resolved"],
                          week["host_rows"]["ids_dropped"]), (1, 1, 1, 1, 1))


def receipt(cycle_id, status, *, mode="production-host-full-cycle",
            **extra):
    return record(f"cycle-receipt:{cycle_id}", "cycle_receipt", {
        "cycle_id": cycle_id, "decision_status": status, "mode": mode,
        **extra}, (cycle_start_iso(cycle_id)))


def cycle_start_iso(cycle_id):
    stamp = cycle_id.split("-")[1]
    return datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(
        tzinfo=timezone.utc).isoformat()


def symbol_stage(cycle_id, symbol):
    return record(f"cycle-stage:{cycle_id}:decision", "cycle_stage", {
        "cycle_id": cycle_id, "stage_id": "decision",
        "output": {"instruction": {"symbol": symbol}}},
        cycle_start_iso(cycle_id), cycle_id)


def event(cycle_id, number, before, after, opportunity="opportunity-qkvq"):
    return record(f"opportunity-event:{cycle_id}:{number}",
                  "opportunity_event", {
                      "cycle_id": cycle_id, "opportunity_id": opportunity,
                      "from_state": before, "to_state": after,
                      "identity": {"instrument": "qkvq"}},
                  cycle_start_iso(cycle_id), cycle_id)


def host_row(cycle_id, index, **payload):
    return record(f"belief-update:{cycle_id}:{index}", RECORD_TYPE,
                  {"cycle_id": cycle_id, "kind": "changed", **payload},
                  cycle_start_iso(cycle_id), cycle_id)


class DerivationTests(unittest.TestCase):
    A = "cycle-20261020T100000Z-qkvqreview1"
    B = "cycle-20261021T100000Z-portfolio1"
    C = "cycle-20261022T100000Z-qkvqpremium1"
    D = "cycle-20261023T100000Z-qkvqcheck2"
    E = "cycle-20261024T100000Z-qwjjwork1"
    F = "cycle-20261025T100000Z-qkvqlater1"

    def records(self):
        return [
            symbol_stage(self.A, "QKVQ"),
            receipt(self.A, "wait"),
            receipt(self.B, "researching"),
            receipt(self.C, "recommended"),
            receipt(self.D, "blocked"),
            receipt(self.E, "researching", mode="production-host-work-session",
                    host_work={"question": "Is the QWJJ buy and QKVQ sale "
                                           "an insider signal?"}),
            receipt(self.F, "wait"),
            receipt("cycle-20261025T110000Z-qkvqreplay", "recommended",
                    mode="host_input_replay"),
            event(self.A, 0, None, "new"),
            event(self.A, 1, "new", "researching"),
            event(self.C, 2, "researching", "watch"),
            event(self.F, 3, "watch", "researching"),
            host_row(self.C, 0, subject="QKVQ covered calls"),
            host_row(self.F, 0, subject="FixtureQkvq",
                     prior={"cycle_id": self.E}),
        ]

    def test_status_changes_per_subject_with_explanations(self):
        changes = derive_changes(self.records())
        decisions = [(c["subject"], c["prior_cycle_id"], c["prior_status"],
                      c["cycle_id"], c["status"], c["explained_by"],
                      c["reversal_of"])
                     for c in changes if c["kind"] == "decision"]
        self.assertEqual(decisions, [
            # B names no ticker (no structure, label or question): skipped.
            ("QKVQ", self.A, "wait", self.C, "recommended",
             [f"belief-update:{self.C}:0"], None),
            # D was blocked: no view. E's question names QKVQ (QWJJ is no
            # ticker the journal knows).
            ("QKVQ", self.C, "recommended", self.E, "researching", [],
             None),
            # F links E as its prior: explained although "FixtureQkvq".
            ("QKVQ", self.E, "researching", self.F, "wait",
             [f"belief-update:{self.F}:0"], None),
        ])
        # A staged QKVQ and worked its idea: its card is the idea's card.
        self.assertEqual(changes[0]["prior_card_id"],
                         "card:opportunity:opportunity-qkvq")
        ideas = [(c["prior_status"], c["status"], c["prior_event_id"],
                  c["reversal_of"]) for c in changes if c["kind"] == "idea"]
        self.assertEqual(ideas, [
            ("researching", "watch", f"opportunity-event:{self.A}:1", None),
            ("watch", "researching", f"opportunity-event:{self.C}:2",
             f"opportunity-event:{self.C}:2"),
        ])

    def test_reversal_needs_the_undone_change_within_a_week(self):
        records = [
            symbol_stage(self.A, "QKVQ"), receipt(self.A, "wait"),
            receipt(self.C, "recommended"), receipt(self.F, "wait"),
            receipt("cycle-20261105T100000Z-qkvqnov1", "recommended"),
        ]
        changes = derive_changes(records)
        self.assertEqual([c["reversal_of"] for c in changes], [
            None, f"derived:{self.C}:QKVQ", None])

    def test_weekly_counter(self):
        week = summarise(self.records(), now=datetime(
            2026, 10, 26, tzinfo=timezone.utc))
        self.assertEqual(
            (week["derived_changes"], week["explained"], week["unexplained"],
             week["reversals"], week["host_rows"]["changed"]),
            # C's QKVQ row explains both its decision and idea change.
            (5, 3, 2, 1, 2))
        self.assertEqual(week["unexplained_recent"][0]["cycle_id"], self.F)
        later = summarise(self.records(), now=datetime(
            2026, 11, 26, tzinfo=timezone.utc))
        self.assertEqual(later["derived_changes"], 0)


class RowShapeTests(unittest.TestCase):
    """R8 (#416): host-task.md points to FEEDBACK belief_updates for the
    row, so its what_this_means carries both row kinds."""

    def test_feedback_names_both_row_kinds(self):
        text = summarise([], now=datetime(2026, 11, 1, tzinfo=timezone.utc))[
            "what_this_means"]
        for part in ('kind "changed"', "prior_card_id", "new_view",
                     "evidence_ids", "change_back", 'kind "held"',
                     "held_because"):
            with self.subTest(part=part):
                self.assertIn(part, text)


if __name__ == "__main__":
    unittest.main()
