import json
import tempfile
import unittest
from pathlib import Path

from .audit_store import AuditJournal
from . import decision_card_file as dc
from .privacy_boundary import scan_document, violations
from .staged_intake import _process_decision_cards

CYCLE = "cycle-20261116T161643Z-qzjrollreview1"


def card(**changes):
    value = {
        "card_id": f"{CYCLE}.c1", "cycle_id": CYCLE,
        "written_at": "2026-11-16T16:20:00Z", "subject": "QZJ",
        "action": "delete_instruction",
        "contract": {"right": "P", "strike": 40, "expiry": "2027-01-15"},
        "target": {"instruction_id": "102",
                   "creation_time": "2026-11-11T16:00:09.447Z"},
        "instruction": None,
        "quote": {"at": "2026-11-16T16:15:00Z", "status": "REALTIME",
                  "bid": 11.2, "ask": 11.6},
        "mac_verdict": "roll queue verdict keep or accept assignment",
        "rationale": ("Keeping the put or accepting assignment ranks ahead "
                      "of buying it back, so the saved close is withdrawn."),
        "deadline": "2026-11-18",
    }
    value.update(changes)
    return value


# rollCheck's combo for a credit roll: BUY the combo at minus the credit.
ROLL = card(card_id=f"{CYCLE}.c2", action="roll", target=None, instruction={
    "action": "BUY", "quantity": 1, "order_type": "LMT",
    "time_in_force": "DAY", "limit_price": -0.35,
    "contract_id_ex": "0;;;776900613@SMART/1,776900999@EUREX/-1"})


def problems(value, name=None):
    return dc.card_problems((name or value["card_id"]) + ".json",
                            json.dumps(value).encode())


class CardValidationTests(unittest.TestCase):
    def test_a_delete_and_a_roll_card_are_valid(self):
        self.assertEqual(problems(card()), [])
        self.assertEqual(problems(ROLL), [])
        self.assertEqual(problems(card(subject="QJZ B")), [])

    def test_each_broken_rule_is_named(self):
        cases = {
            "name": (card(), "notes"),
            "keys": (dict(card(), extra="x"), None),
            "card_id": (card(card_id=f"{CYCLE}.c3"), f"{CYCLE}.c1"),
            "target_required": (card(target=None), None),
            "instruction_not_allowed": (dict(ROLL, action="keep"), None),
            "quote:status": (card(quote={"at": "2026-11-16T16:15:00Z",
                                         "status": "LIVE", "bid": 1,
                                         "ask": 2}), None),
            "deadline": (card(deadline="18 Nov"), None),
            "subject": (card(subject="QJZ.B"), None),
            "instruction:limit_price": (dict(ROLL, instruction={
                **ROLL["instruction"], "contract_id_ex": "776900613@SMART"}),
                None),
            "instruction:contract_id_ex": (dict(ROLL, instruction={
                **ROLL["instruction"], "contract_id_ex": "QZJ put"}), None),
            "privacy:credential": (card(rationale="ghp_" + "a" * 36), None),
        }
        for code, (value, name) in cases.items():
            self.assertIn(code, problems(value, name), code)

    def test_rationale_holds_words_only(self):
        """Spelled-out holdings passed every other scan (#914 review)."""
        self.assertIn("number_words:rationale",
                      problems(card(rationale="Held three hundred shares.")))
        self.assertIn("digits:rationale",
                      problems(card(rationale="Buy back at 14.5.")))
        self.assertIn("private_words:rationale",
                      problems(card(rationale="I hold QZJ shares.")))

    def test_feedback_shape_names_exactly_the_keys(self):
        self.assertEqual(tuple(dc.FEEDBACK_SECTION["shape"]), dc.KEYS)


class IntakeAndFreezeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cards = self.root / "host_staging" / dc.DIRECTORY
        self.cards.mkdir(parents=True)
        self.journal = AuditJournal(self.root / "audit" / "events.jsonl")

    def write(self, value, name=None):
        path = self.cards / f"{name or value['card_id']}.json"
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def test_intake_erases_an_invalid_card_and_keeps_a_valid_one(self):
        good = self.write(card())
        bad = self.write(card(card_id=f"{CYCLE}.c2",
                              rationale="Held three hundred shares."))
        refusals, history = _process_decision_cards(
            self.root / "host_staging",
            ledger_path=self.root / "REJECTIONS.jsonl", rejection_history=[])
        self.assertTrue(good.exists())
        self.assertFalse(bad.exists())
        self.assertEqual([row["input"] for row in refusals], [bad.name])
        self.assertTrue(refusals[0]["reason"].startswith(
            f"ValueError: {dc.CODE}:cards/{bad.name}:"))
        self.assertEqual(history[-1]["cycle_id"], CYCLE)

    def test_a_card_freezes_once_and_new_bytes_are_a_conflict(self):
        path = self.write(card())
        self.assertEqual(dc.freeze_cards(self.root, self.journal)["appended"], 1)
        self.assertEqual(dc.freeze_cards(self.root, self.journal)["appended"], 0)
        path.write_text(json.dumps(card(deadline="2026-11-19")),
                        encoding="utf-8")
        result = dc.freeze_cards(self.root, self.journal)
        self.assertEqual((result["appended"], result["conflicts"]),
                         (0, [card()["card_id"]]))
        records = [r for r in self.journal.read()
                   if r["record_type"] == dc.RECORD_TYPE]
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["payload"]["card"], card())
        self.assertEqual(records[0]["record_id"],
                         f"decision-card:{card()['card_id']}")

    def test_an_invalid_card_is_never_frozen(self):
        self.write(card(rationale="Held three hundred shares."))
        result = dc.freeze_cards(self.root, self.journal)
        self.assertEqual((result["appended"], result["invalid"]), (0, 1))

    def test_terms_pass_the_privacy_boundary_in_file_and_journal(self):
        self.write(ROLL)
        dc.freeze_cards(self.root, self.journal)
        record = next(r for r in self.journal.read()
                      if r["record_type"] == dc.RECORD_TYPE)
        self.assertEqual(violations(scan_document("decision_card", ROLL)), [])
        self.assertEqual(violations(scan_document(
            "journal:decision_card", record)), [])


if __name__ == "__main__":
    unittest.main()


class ExecutorPassTests(unittest.TestCase):
    def test_a_pass_without_any_candidate_freezes_the_card(self):
        """The case #914 exists for: the run wrote its card and stopped."""
        import os
        from contextlib import chdir
        from unittest import mock

        from . import book_events as be
        from .run_host_cycle import main

        with tempfile.TemporaryDirectory() as temp:
            profile = Path(temp) / "profile"
            (profile / "host_input").mkdir(parents=True)
            cards = profile / "host_staging" / dc.DIRECTORY
            cards.mkdir(parents=True)
            (cards / f"{card()['card_id']}.json").write_text(
                json.dumps(card()), encoding="utf-8")
            with chdir(profile), mock.patch.dict(
                    os.environ, {be.STATE_DIR_ENV: str(Path(temp) / "none"),
                                 "SOVEREIGN_PROFILE_DIR": str(profile)}):
                code = main(["--input-dir", "host_input",
                             "--executor-origin", "local_primary"])
            self.assertEqual(code, 0)
            journal = AuditJournal(profile / "audit" / "host-cycle.jsonl",
                                   audit_dir=profile / "audit")
            self.assertEqual(
                [r["record_id"] for r in journal.read()
                 if r["record_type"] == dc.RECORD_TYPE],
                [f"decision-card:{card()['card_id']}"])


class HostCardCheckParityTests(unittest.TestCase):
    """host_tools/card_check.js gives card_problems' codes before the write,
    except the wording checks only the Mac runs (#948)."""

    def test_the_host_check_matches_the_mac_on_every_rule(self):
        import subprocess

        root = Path(__file__).resolve().parents[1]
        cases = [card(), ROLL, card(subject="QJZ B"), dict(card(), extra="x"),
                 card(card_id=f"{CYCLE}.c3"), card(target=None),
                 dict(ROLL, action="keep"), card(deadline="18 Nov"),
                 card(subject="QJZ.B"), card(rationale="Held three hundred shares."),
                 card(rationale="Buy back at 14.5."), card(mac_verdict=""),
                 card(quote={"at": "2026-11-16T16:15:00Z", "status": "LIVE",
                             "bid": 1, "ask": 2}),
                 card(contract={"right": "X", "strike": 0, "expiry": "2027-02-30"}),
                 card(target={"instruction_id": "0102", "creation_time": "now"}),
                 dict(ROLL, instruction={**ROLL["instruction"],
                                         "contract_id_ex": "776900613@SMART"}),
                 dict(ROLL, instruction={**ROLL["instruction"], "order_type": "MKT"}),
                 dict(ROLL, instruction={**ROLL["instruction"], "quantity": 0,
                                         "time_in_force": "IOC"})]
        names = [f"{CYCLE}.c1.json" if value.get("card_id", "").endswith(".c3")
                 else None for value in cases]
        program = """
const fs=require('node:fs');
const cardCheck=new Function(fs.readFileSync('host_tools/card_check.js','utf8')+';return cardCheck')();
const rows=JSON.parse(fs.readFileSync(0,'utf8'));
console.log(JSON.stringify(rows.map(([c,n])=>cardCheck(c,n))));
"""
        run = subprocess.run(["node", "-e", program], cwd=root, check=True,
                             input=json.dumps([[c, n] for c, n in zip(cases, names)]),
                             capture_output=True, text=True)
        for value, name, host in zip(cases, names, json.loads(run.stdout)):
            mac = [code for code in problems(value, name and name[:-5])
                   if not code.startswith(("private_words", "privacy:"))]
            self.assertEqual(sorted(host), sorted(mac), value)
