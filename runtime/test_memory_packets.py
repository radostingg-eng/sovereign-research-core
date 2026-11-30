"""runtime/memory_packets.py: per-name memory packets in NEXT_RUN, the cited
memory id check and its counters. Synthetic data only: every cycle, symbol,
account, quantity and amount is invented."""

import json
import tempfile
import unittest
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from . import memory_packets as mp
from .admission_policy import (
    admit_with_quarantine, classify_error, quarantine_quality_errors,
)

AAA_CYCLE = "cycle-20261020T150000Z-aaa1"
BBB_CYCLE = "cycle-20261022T150000Z-bbb1"
AAA_DECISION = f"cycle-stage:{AAA_CYCLE}:decision"
BBB_DECISION = f"cycle-stage:{BBB_CYCLE}:decision"
NEW_CYCLE = "cycle-20261101T120000Z-mem1"
PRIVATE = ("2,245", "512,000", "U1234567", "quantity", "limit_price",
           "weight_pct", "cash_pct", "2.45", "0.0533", "3 contracts")


def rec(record_id, record_type, payload, created_at, cycle_id=None):
    return {"record_id": record_id, "record_type": record_type,
            "created_at": created_at, "payload": payload,
            "caused_by": [f"cycle-receipt:{cycle_id}"] if cycle_id else []}


def decision(cycle_id, created_at, **output):
    return rec(f"cycle-stage:{cycle_id}:decision", "cycle_stage", {
        "cycle_id": cycle_id, "stage_id": "decision",
        "output": {"decision_status": "wait", "rationale": "", **output},
    }, created_at)


def journal():
    """Every memory type for AAA, plus private figures that must never
    reach a packet."""
    return [
        decision(
            AAA_CYCLE, "2026-10-20T15:10:00+00:00",
            decision_status="recommended",
            rationale=("Sold 3 contracts on AAA for $2,245 credit; NLV "
                       "512,000 USD in account U1234567. Premium is rich."),
            instruction={"symbol": "AAA", "action": "SELL_TO_OPEN",
                         "contract_description": "AAA January 15, 2027 50 Put",
                         "quantity": 7, "limit_price": 2.45},
            ex_ante_snapshot={"portfolio": {
                "cash_pct": 0.21,
                "positions": [{"symbol": "AAA", "weight_pct": 0.0533}]}},
            findings=[{"id": "aaa-earnings-date",
                       "statement": "AAA reports Q3 on November 5."}],
            change_conditions=[{"id": "aaa-q3-miss",
                                "condition": "AAA Q3 revenue misses guidance."}],
        ),
        decision(
            BBB_CYCLE, "2026-10-22T15:10:00+00:00",
            rationale="BBB stays on watch.",
            change_condition_reviews=[{
                "condition_id": "aaa-q3-miss", "status": "observed",
                "rationale": "The miss is now observed; the thesis is weaker.",
            }],
        ),
        rec("opportunity-event:aaa-new", "opportunity_event", {
            "cycle_id": AAA_CYCLE, "opportunity_id": "opportunity-aaa-premium-1",
            "from_state": "new", "to_state": "watch",
            "observed_at": "2026-10-20T15:00:00Z",
            "identity": {"instrument": "aaa"},
            "research_state": {"review_triggers": [
                {"id": "aaa-retired", "condition": "old", "status": "retired"},
                {"id": "aaa-q3", "condition": "Q3 results on 2026-11-05.",
                 "status": "active"}]},
        }, "2026-10-20T15:10:00+00:00", AAA_CYCLE),
        rec("forecast:aaa-range-v1", "forecast_registered", {
            "cycle_id": AAA_CYCLE, "forecast_id": "aaa-range-v1",
            "confidence_probability": 0.7,
            "horizon": {"target_at": "2026-11-06T20:00:00Z",
                        "label": "AAA close after Q3"},
            "metric": {"source": {"instrument_ref": "AAA"}},
        }, "2026-10-20T15:10:00+00:00", AAA_CYCLE),
        rec("forecast:aaa-old-v1", "forecast_registered", {
            "cycle_id": AAA_CYCLE, "forecast_id": "aaa-old-v1",
            "confidence_probability": 0.7,
            "horizon": {"target_at": "2026-10-21T20:00:00Z"},
            "metric": {"source": {"instrument_ref": "AAA"}},
        }, "2026-10-20T15:10:00+00:00", AAA_CYCLE),
        rec("forecast-outcome:aaa-old-v1", "forecast_outcome", {
            "cycle_id": BBB_CYCLE, "forecast_id": "aaa-old-v1",
            "resolved_outcome": 0, "observed_at": "2026-10-21T20:05:00Z",
        }, "2026-10-22T15:10:00+00:00", BBB_CYCLE),
        rec(f"order-instruction:{AAA_CYCLE}:0:create", "order_instruction_event", {
            "cycle_id": AAA_CYCLE, "instruction_id": "105",
            "operation": "create", "at": "2026-10-20T15:05:00Z",
            "verified_present": True,
            "instruction": {"symbol": "AAA", "action": "SELL_TO_OPEN",
                            "contract_description": "AAA January 15, 2027 50 Put",
                            "quantity": 7, "limit_price": 2.45},
        }, "2026-10-20T15:10:00+00:00", AAA_CYCLE),
        rec("lifecycle:aaa-105-submitted", "lifecycle_event", {
            "recommendation_id": AAA_CYCLE, "from_state": "instruction_created",
            "to_state": "submitted",
            "metadata": {"ibkr_instruction_id": "105"},
        }, "2026-10-21T15:10:00+00:00"),
        rec(f"rule-check:rule-x:v1:order-instruction:{AAA_CYCLE}:0:create",
            "rule_check", {
                "cycle_id": AAA_CYCLE, "instruction_id": "105",
                "rule_id": "rule-x", "result": "flagged",
                "decided_at": "2026-10-20T15:05:00Z",
            }, "2026-10-20T15:11:00+00:00"),
        rec("adversarial-dispute:aaa-1", "adversarial_dispute", {
            "cycle_id": AAA_CYCLE, "final_decision_changed": True,
            "adversarial_position": "AAA premium does not pay for the gap.",
            "emerging_position": "Stage a smaller AAA put only after Q3.",
        }, "2026-10-20T15:10:00+00:00", AAA_CYCLE),
        rec("research-memory:aaa-1", "research_memory", {
            "claim": "AAA assignment is acceptable at the right strike.",
            "status": "validated", "confidence": 0.9,
            "as_of": "2026-10-01T00:00:00Z",
        }, "2026-10-01T00:00:00+00:00"),
        rec("lesson:aaa-1", "lesson", {
            "lesson": "AAA puts sold before earnings were assigned twice.",
            "status": "held",
        }, "2026-10-23T00:00:00+00:00"),
        rec("cycle-receipt:" + BBB_CYCLE, "cycle_receipt",
            {"cycle_id": BBB_CYCLE}, "2026-10-22T15:10:00+00:00"),
    ]


FEEDBACK = {
    "decision_cards": {"cards": [{
        "card_id": "card:opportunity:opportunity-aaa-premium-1",
        "subject": "aaa", "status": "recommended", "needs_action": True,
        "latest_cycle_id": AAA_CYCLE,
        "next_trigger": "Recheck the AAA live chain.",
        "instruction_states": [{"quantity": 7, "limit_price": 2.45}],
    }]},
    "rules": {
        "approved": [{"rule_id": "rule-x"}, {"rule_id": "rule-plan"}],
        "rule_lines": {
            "rule-plan": [{"cycle_id": AAA_CYCLE, "underlying": "AAA"}],
            "rule-unapproved": [{"cycle_id": BBB_CYCLE, "underlying": "AAA"}],
        },
    },
}


NIGHTLY_LESSON = "nightly-lesson-20261022-0a1b2c3d"
LESSON_BOOK = {"contract_version": 1, "night": "2026-10-22", "lessons": [
    {"lesson_id": NIGHTLY_LESSON, "kind": "lesson", "status": "active",
     "text": "AAA disputes resolve only after the filing.",
     "names": ["AAA"], "episodes": ["2026-10-20", "2026-10-22"],
     "sources": ["adversarial-dispute:aaa-1", BBB_DECISION + "#change:AAA"],
     "active_since": "2026-10-22"},
    {"lesson_id": "nightly-lesson-20261022-0a1b2c3e", "kind": "lesson",
     "status": "candidate", "text": "AAA candidate only.", "names": ["AAA"],
     "episodes": ["2026-10-22"], "sources": ["lesson:aaa-1"]}]}


def known_ids(records):
    ids = {row["record_id"] for row in records}
    for row in records:
        for finding in row["payload"].get("output", {}).get("findings", ()):
            ids.add(f"finding:{finding['id']}")
    return ids


class PacketTests(unittest.TestCase):
    def packet(self, records=None, order=None):
        records = journal() if records is None else records
        order = order or {"candidates": [{"kind": "premium",
                                          "id": "premium-AAA"}]}
        packets = mp.build_memory_packets(order, records, feedback=FEEDBACK,
                                          lesson_book=LESSON_BOOK)
        self.assertEqual(len(packets), 1)
        return packets[0]

    def test_packet_joins_every_memory_type_by_journal_record_id(self):
        records = journal()
        packet = self.packet(records)
        self.assertEqual(packet["name"], "AAA")
        self.assertEqual(packet["in"], "candidate premium")
        ids = known_ids(records)
        for group, _cap in mp.GROUPS:
            with self.subTest(group=group):
                self.assertIn(group, packet)
                self.assertLessEqual(set(packet[group]), ids)
        self.assertIn("recommended card recommended, needs action, next: "
                      "Recheck the AAA live chain.",
                      packet["decisions"][AAA_DECISION])
        self.assertIn("watch opportunity-aaa-premium-1; trigger aaa-q3: Q3",
                      packet["idea"]["opportunity-event:aaa-new"])
        self.assertIn("open, target 2026-11-06, p 0.7",
                      packet["forecasts"]["forecast:aaa-range-v1"])
        self.assertIn("outcome 0, p 0.7, Brier 0.490",
                      packet["forecasts"]["forecast-outcome:aaa-old-v1"])
        self.assertIn("SELL_TO_OPEN AAA January 15, 2027 50 Put, verified "
                      "present",
                      packet["instructions"][f"order-instruction:{AAA_CYCLE}:0:create"])
        self.assertIn("instruction_created -> submitted",
                      packet["instructions"]["lifecycle:aaa-105-submitted"])
        self.assertEqual(packet["rules"][AAA_DECISION],
                         "rule line rule-plan")
        self.assertNotIn("rule-unapproved", json.dumps(packet))
        self.assertIn("rule-x flagged instruction 105", json.dumps(packet))
        self.assertIn("aaa-q3-miss observed 2026-10-22",
                      packet["conditions"][BBB_DECISION])
        self.assertIn("decision changed",
                      packet["disputes"]["adversarial-dispute:aaa-1"])
        self.assertEqual(list(packet["lessons"]),
                         ["lesson:aaa-1", "research-memory:aaa-1"])
        self.assertIn("AAA reports Q3",
                      packet["findings"]["finding:aaa-earnings-date"])
        # Only active nightly lessons, keyed by their newest evidence.
        self.assertEqual(list(packet["nightly_lessons"]), [BBB_DECISION])
        self.assertIn(f"nightly lesson {NIGHTLY_LESSON}, active since "
                      "2026-10-22, 2 episodes",
                      packet["nightly_lessons"][BBB_DECISION])

    def test_packet_never_carries_account_quantities_or_amounts(self):
        text = json.dumps(self.packet())
        for figure in PRIVATE:
            self.assertNotIn(figure, text)
        self.assertIn("[amount]", text)
        self.assertIn("[account detail omitted]", text)

    def test_a_packet_stays_within_its_byte_budget_least_important_first(self):
        records = journal()
        long = "AAA " + "long reasoning " * 40
        for index in range(6):
            cycle = f"cycle-202610{10 + index}T150000Z-aaa{index}"
            records.append(decision(
                cycle, f"2026-10-{10 + index}T15:10:00+00:00",
                rationale=long,
                findings=[{"id": f"aaa-f{index}-{n}", "statement": long}
                          for n in range(3)],
                change_conditions=[{"id": f"aaa-c{index}", "condition": long}],
                instruction={"symbol": "AAA"}))
        packet = self.packet(records)
        self.assertLessEqual(mp._compact_size(packet), mp.MAX_PACKET_BYTES)
        self.assertEqual(len(packet["decisions"]), 3)
        self.assertNotIn("findings", packet)

    def test_names_come_from_the_work_most_pressing_first(self):
        records = [
            decision(f"cycle-20261020T15000{i}Z-x{i}",
                     "2026-10-20T15:10:00+00:00",
                     rationale=f"{name} is on watch.")
            for i, name in enumerate(
                ("AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "GGG", "HHH"))
        ]
        order = {
            "candidates": [{"kind": "premium", "id": "premium-AAA"},
                           {"kind": "queued_roll", "id": "roll-BBB"}],
            "duties": [{"id": "new_name_slot",
                        "suggestions": [{"symbol": "EEE"}, {"symbol": "ZZZ"}]}],
            "roll_queue": [{"underlying": "DDD", "disposition": "watch"},
                           {"underlying": "CCC", "disposition": "queued"}],
            "rules_due": [{"underlying": "HHH", "status": "due"},
                          {"underlying": "III", "status": "done"}],
            "premium_hints": [{"underlying": "FFF", "type": "covered_call_capacity"},
                              {"underlying": "AAA", "type": "covered_call_capacity"}],
            "risk_flags": [{"underlying": "GGG", "type": "concentration"}],
        }
        names = mp.work_names(order, mp._Journal(records))
        self.assertEqual([name for name, _ in names],
                         ["AAA", "BBB", "EEE", "ZZZ", "CCC", "HHH", "FFF",
                          "GGG", "DDD"])
        self.assertEqual(names[0][1], ["candidate premium",
                                       "premium_hints covered_call_capacity"])
        packets = mp.build_memory_packets(order, records)
        # ZZZ has no history: no packet; five names at most.
        self.assertEqual([p["name"] for p in packets],
                         ["AAA", "BBB", "EEE", "CCC", "HHH"])

    def test_packets_only_fill_the_headroom_and_never_trim_other_sections(self):
        records = journal() + [
            decision("cycle-20261021T150000Z-bbb0", "2026-10-21T15:10:00+00:00",
                     rationale="BBB " + "is still on watch " * 20)]
        order = {"candidates": [{"kind": "premium", "id": "premium-AAA"},
                                {"kind": "premium", "id": "premium-BBB"}],
                 "do_not_revisit": [{"id": "x" * 40}] * 20, "omissions": []}
        roomy = deepcopy(order)
        mp.attach_memory_packets(roomy, records, feedback=FEEDBACK,
                                 max_bytes=24 * 1024)
        self.assertEqual([p["name"] for p in roomy["memory_packets"]],
                         ["AAA", "BBB"])
        self.assertEqual(set(roomy["memory_citations_7d"]), {
            "full_reviews", "citing_valid", "fabricated_ids",
            "memory_changed", "id_check"})
        # The budget is the host's file (runtime/next_run_diet.py): the
        # counters are the Mac's and cost it nothing.
        from .next_run_diet import host_bytes
        with_aaa = {**order, "memory_packets": roomy["memory_packets"][:1]}
        tight = deepcopy(order)
        budget = host_bytes(with_aaa) + 150
        mp.attach_memory_packets(tight, records, feedback=FEEDBACK,
                                 max_bytes=budget)
        self.assertLessEqual(host_bytes(tight), budget)
        self.assertEqual(tight["do_not_revisit"], order["do_not_revisit"])
        self.assertEqual([p["name"] for p in tight["memory_packets"]], ["AAA"])
        self.assertIn("memory_packets: BBB omitted to fit", tight["omissions"][0])
        # No room even for an empty list: no key (2026-10-29: "[]" took
        # NEXT_RUN 13 bytes over its budget).
        full = deepcopy(order)
        budget = host_bytes(order) + 5
        mp.attach_memory_packets(full, records, feedback=FEEDBACK,
                                 max_bytes=budget)
        self.assertNotIn("memory_packets", full)
        self.assertLessEqual(host_bytes(full), budget)

    def test_write_next_run_adds_packets_after_every_other_section(self):
        from .work_order import MAX_BYTES, write_next_run

        with tempfile.TemporaryDirectory(prefix="memory-next-run-") as name:
            input_dir = Path(name) / "host_input"
            input_dir.mkdir()
            folder = Path(name) / "research_inbox" / "mac-nightly-consolidation"
            folder.mkdir(parents=True)
            (folder / "mac-nightly-consolidation-20261028T030000Z.json"
             ).write_text(json.dumps({
                "schema_version": 1, "status": "completed",
                "record_id": "mac-nightly-consolidation-20261028T030000Z",
                "worker_id": "mac-nightly-consolidation",
                "origin": "worker_attested",
                "observed_at": "2026-10-28T03:00:00Z",
                "expires_at": "2026-10-31T03:00:00Z",
                "deployment": {}, "selection": {}, "target": {},
                "request": {"role": "nightly_lessons"},
                "result": LESSON_BOOK}), encoding="utf-8")
            with patch.object(mp, "attach_memory_packets",
                              wraps=mp.attach_memory_packets) as attach:
                path = write_next_run(
                    input_dir, feedback=FEEDBACK, records=journal(),
                    now=datetime(2026, 10, 28, 15, 30, tzinfo=timezone.utc))
            size = path.stat().st_size
            host = json.loads(path.read_text(encoding="utf-8"))
            from .feedback_diet import load_read_model
            order = load_read_model(path)
        self.assertEqual(list(order)[-2:],
                         ["memory_citations_7d", "memory_packets"])
        # The counters are the Mac's: the host's file leaves them out.
        self.assertEqual(list(host)[-1], "memory_packets")
        self.assertNotIn("memory_citations_7d", host)
        self.assertLessEqual(size, MAX_BYTES)
        # The published nightly lesson book reaches the packets.
        self.assertEqual(attach.call_args.kwargs["lesson_book"]["record_id"],
                         "mac-nightly-consolidation-20261028T030000Z")

    def test_write_next_run_carries_name_less_lessons_once(self):
        """#963: an active lesson naming no ticker reaches no packet, so
        NEXT_RUN carries it as standing_lessons, before the packets; a
        named one stays in its packet only, and none means no section."""
        from .feedback_diet import load_read_model
        from .work_order import write_next_run

        standing = {"lesson_id": "nightly-lesson-20261022-0a1b2c3f",
                    "kind": "playbook", "status": "active", "names": [],
                    "text": "Preflight field text before staging.",
                    "episodes": ["2026-10-20", "2026-10-22"],
                    "sources": ["lesson:aaa-1", BBB_DECISION],
                    "active_since": "2026-10-22"}

        def order_for(lessons):
            with tempfile.TemporaryDirectory(prefix="standing-") as name:
                input_dir = Path(name) / "host_input"
                input_dir.mkdir()
                folder = (Path(name) / "research_inbox"
                          / "mac-nightly-consolidation")
                folder.mkdir(parents=True)
                (folder / "mac-nightly-consolidation-20261028T030000Z.json"
                 ).write_text(json.dumps({
                    "schema_version": 1, "status": "completed",
                    "record_id": "mac-nightly-consolidation-20261028T030000Z",
                    "worker_id": "mac-nightly-consolidation",
                    "origin": "worker_attested",
                    "observed_at": "2026-10-28T03:00:00Z",
                    "expires_at": "2026-10-31T03:00:00Z",
                    "deployment": {}, "selection": {}, "target": {},
                    "request": {"role": "nightly_lessons"},
                    "result": {**LESSON_BOOK, "lessons": lessons}}),
                    encoding="utf-8")
                path = write_next_run(
                    input_dir, feedback=FEEDBACK, records=journal(),
                    now=datetime(2026, 10, 28, 15, 30, tzinfo=timezone.utc))
                return (load_read_model(path),
                        json.loads(path.read_text(encoding="utf-8")))

        order, host = order_for([*LESSON_BOOK["lessons"], standing])
        self.assertEqual([row["lesson_id"] for row in order["standing_lessons"]],
                         ["nightly-lesson-20261022-0a1b2c3f"])
        self.assertEqual(order["standing_lessons"][0]["cite"], BBB_DECISION)
        self.assertEqual(host["standing_lessons"], order["standing_lessons"])
        self.assertLess(list(order).index("standing_lessons"),
                        list(order).index("memory_packets"))
        self.assertNotIn(NIGHTLY_LESSON, json.dumps(order["standing_lessons"]))
        order, _host = order_for(LESSON_BOOK["lessons"])
        self.assertNotIn("standing_lessons", order)


def memory_input(as_of, memory_output):
    return {
        "cycle_id": NEW_CYCLE,
        "snapshot": {"as_of": as_of, "source": "ibkr"},
        "memory_distillation": {"distillation_id": "keep-me"},
        "cognitive_stages": [
            {"stage_id": "portfolio", "output": {"observations": []}},
            {"stage_id": "memory_retrieval", "output": memory_output},
        ],
    }


def citation_journal():
    return journal() + [
        # The cycle's own receipt, and a record that appears only after
        # the cycle observed the account: neither is citable memory.
        rec(f"cycle-receipt:{NEW_CYCLE}", "cycle_receipt",
            {"cycle_id": NEW_CYCLE}, "2026-11-01T11:00:00+00:00"),
        rec("forecast:later", "forecast_registered", {"forecast_id": "later"},
            "2026-11-02T00:00:00+00:00"),
    ]


class CitationTests(unittest.TestCase):
    AS_OF = "2026-11-01T12:00:00Z"
    IDS = ["forecast:aaa-range-v1", "forecast:invented",
           f"cycle-receipt:{NEW_CYCLE}", "forecast:later",
           "finding:aaa-earnings-date"]

    def data(self, as_of=AS_OF, **output):
        values = {"observations": ["Read the AAA packet."],
                  "memory_ids": list(self.IDS),
                  "memory_changed": "memory changed: waited for Q3 instead "
                                    "of a new AAA put"}
        values.update(output)
        return memory_input(as_of, values)

    def admit(self, data, records):
        return admit_with_quarantine(
            data, deepcopy(data),
            validate=lambda value: mp.memory_citation_errors(value, records))

    def test_unknown_ids_are_quality_and_only_they_are_dropped(self):
        records = citation_journal()
        data = self.data()
        errors = mp.memory_citation_errors(data, records)
        self.assertEqual(errors, [
            "cited_memory_id_unknown:1:forecast:invented",
            f"cited_memory_id_unknown:2:cycle-receipt:{NEW_CYCLE}",
            "cited_memory_id_unknown:3:forecast:later",
        ])
        for error in errors:
            self.assertEqual(classify_error(error), "quality")
        result = self.admit(data, records)
        self.assertFalse(result.refused)
        kept = mp.memory_stage_output(result.data)
        self.assertEqual(kept["memory_ids"], [
            "forecast:aaa-range-v1", "finding:aaa-earnings-date"])
        self.assertEqual(mp.memory_stage_output(result.persisted_data),
                         kept)
        self.assertEqual(result.quality_warnings, sorted(errors))
        self.assertIn({"error": errors[0], "code": "cited_memory_id_unknown",
                       "action": "dropped:memory_retrieval.output.memory_ids[1]"},
                      result.quarantine_actions)
        self.assertEqual(result.data["memory_distillation"],
                         {"distillation_id": "keep-me"})

    def test_re_admission_on_a_later_journal_persists_the_same_payload(self):
        records = citation_journal()
        first = self.admit(self.data(), records)
        later = records + [
            rec("forecast:invented", "forecast_registered", {},
                "2026-11-03T00:00:00+00:00"),
            rec(f"cycle-stage:{NEW_CYCLE}:decision", "cycle_stage",
                {"cycle_id": NEW_CYCLE, "output": {}},
                "2026-11-01T12:30:00+00:00"),
        ]
        again = self.admit(self.data(), later)
        self.assertEqual(json.dumps(again.data, sort_keys=True),
                         json.dumps(first.data, sort_keys=True))
        self.assertEqual(again.quality_warnings, first.quality_warnings)
        replayed, _actions = quarantine_quality_errors(
            self.data(), first.quality_warnings)
        self.assertEqual(replayed, first.data)
        # Replaying the recorded drops against the cleaned data drops
        # nothing more.
        cleaned, actions = quarantine_quality_errors(
            first.data, first.quality_warnings)
        self.assertEqual(cleaned, first.data)
        self.assertTrue(all(a["action"] == "warned_only" for a in actions))

    def test_pre_cutover_cycles_are_untouched(self):
        records = citation_journal()
        for as_of in ("2026-10-30T23:59:59Z", "2026-10-31T00:00:00Z", None):
            with self.subTest(as_of=as_of):
                data = self.data(as_of=as_of, memory_changed=None)
                self.assertEqual(mp.memory_citation_errors(data, records), [])
                before = json.dumps(data, sort_keys=True)
                result = self.admit(data, records)
                self.assertEqual(json.dumps(result.data, sort_keys=True),
                                 before)
                self.assertEqual(result.quarantine_actions, [])
                cleaned, _ = quarantine_quality_errors(data, [
                    "cited_memory_id_unknown:1:forecast:invented"])
                self.assertEqual(json.dumps(cleaned, sort_keys=True), before)

    def test_missing_statement_and_bad_list_never_refuse(self):
        records = citation_journal()
        data = self.data(memory_ids="forecast:aaa-range-v1",
                         memory_changed="", observations=["Read memory."])
        result = self.admit(data, records)
        self.assertFalse(result.refused)
        self.assertEqual(result.quality_warnings, [
            "cited_memory_change_missing:memory_retrieval",
            "cited_memory_ids_invalid:memory_retrieval"])
        self.assertNotIn("memory_ids", mp.memory_stage_output(result.data))
        # The "memory_" prefix handler would delete memory_distillation.
        self.assertEqual(result.data["memory_distillation"],
                         {"distillation_id": "keep-me"})
        nothing = self.data(memory_ids=[], memory_changed=(
            "Memory changed nothing because no packet named AAA."))
        self.assertEqual(mp.memory_citation_errors(nothing, records), [])

    def test_a_compact_summary_is_read_and_only_warned_on(self):
        records = citation_journal()
        line = ("memory: forecast:aaa-range-v1, forecast:invented; memory "
                "changed: no new put before Q3.")
        output = {"stage_output_shape": "compact-v1", "observations": [line]}
        data = memory_input(self.AS_OF, output)
        errors = mp.memory_citation_errors(data, records)
        self.assertEqual(errors, [
            "cited_memory_id_unknown:summary:forecast:invented"])
        result = self.admit(data, records)
        self.assertEqual(mp.memory_stage_output(result.data)["observations"],
                         [line])
        self.assertEqual(result.quarantine_actions[0]["action"], "warned_only")

    def test_validate_input_and_run_one_drop_an_unknown_id(self):
        from .audit_store import AuditJournal
        from .run_host_cycle import _admit_host_input, run_one
        from .test_learning_dispositions import v3_input

        root = Path(tempfile.mkdtemp(prefix="memory-citations-"))
        journal_ = AuditJournal(root / "journal.jsonl")

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 9, 10, tzinfo=timezone.utc)

        with patch("runtime.engine.datetime", Clock):
            journal_.append(record_id="forecast:old-aaa",
                            record_type="finding", agent="test",
                            payload={"finding": "seed"})
        data = v3_input(cycle_id="cycle-memory-citations")
        stage = next(row for row in data["cognitive_stages"]
                     if row["stage_id"] == "memory_retrieval")
        stage["output"].update(
            memory_ids=["forecast:old-aaa", "forecast:invented",
                        "cycle-receipt:cycle-memory-citations"],
            memory_changed="memory changed nothing because AAA had no news")
        path = root / "memory.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        with patch.object(mp, "MEMORY_CITATIONS_EFFECTIVE_AT",
                          "2026-09-01T00:00:00Z"), patch(
                "runtime.run_host_cycle.load_journal_records", return_value=[]):
            run_one(path, journal_)
            persisted = {row["record_id"]: row["payload"]
                         for row in journal_.read()}
            output = persisted[
                "cycle-stage:cycle-memory-citations:memory_retrieval"]["output"]
            self.assertEqual(output["memory_ids"], ["forecast:old-aaa"])
            self.assertIn(
                "cited_memory_id_unknown:1:forecast:invented",
                persisted["cycle-receipt:cycle-memory-citations"][
                    "admission_warnings"])
            # A later pass re-admitting the same input against the grown
            # journal (its own records now exist) drops the same id.
            again = _admit_host_input(path, journal_, data, deepcopy(data))
            self.assertEqual(
                mp.memory_stage_output(again.data)["memory_ids"],
                output["memory_ids"])
            self.assertIn("cited_memory_id_unknown:2:cycle-receipt:"
                          "cycle-memory-citations", again.quality_warnings)
            count = len(journal_.read())
            run_one(path, journal_)  # never a *_payload_mismatch
            self.assertEqual(len(journal_.read()), count)


class CounterTests(unittest.TestCase):
    def stage(self, cycle_id, created_at, **output):
        return rec(f"cycle-stage:{cycle_id}:memory_retrieval", "cycle_stage",
                   {"cycle_id": cycle_id, "output": output}, created_at)

    def test_counters_measure_valid_citations_fabrications_and_changes(self):
        c1 = "cycle-20261026T100000Z-one"
        c2 = "cycle-20261026T110000Z-two"
        c3 = "cycle-20261026T120000Z-three"
        c4 = "cycle-20261026T130000Z-four"
        c5 = "cycle-20261015T100000Z-old"
        c6 = "cycle-20261026T140000Z-six"
        at = "2026-10-26T15:00:00+00:00"
        records = journal() + [
            self.stage(c1, at, memory_ids=["forecast:aaa-range-v1"],
                       memory_changed="memory changed: skipped the AAA put"),
            self.stage(c2, at, memory_ids=["forecast:nope"],
                       memory_changed="memory changed: invented"),
            self.stage(c3, at, memory_ids=[]),
            rec(f"cycle-receipt:{c3}", "cycle_receipt", {
                "cycle_id": c3, "admission_warnings": [
                    "cited_memory_id_unknown:0:forecast:ghost"]}, at),
            self.stage(c4, at, memory_ids=["finding:aaa-earnings-date"],
                       memory_changed="memory changed nothing because no news"),
            self.stage(c5, "2026-10-15T11:00:00+00:00",
                       memory_ids=["forecast:aaa-range-v1"],
                       memory_changed="memory changed: old"),
            self.stage(c6, at, memory_ids=[f"cycle-stage:{c6}:memory_retrieval"],
                       memory_changed="memory changed: self"),
        ]
        counters = mp.citation_counters(
            records, now=datetime(2026, 10, 28, tzinfo=timezone.utc))
        self.assertEqual(counters, {
            "window_days": 7, "full_reviews": 5, "citing_valid": 2,
            "fabricated_ids": 3, "memory_changed": 1,
            "changed": [{"cycle_id": c1,
                         "statement": "memory changed: skipped the AAA put"}],
        })


    def test_counters_say_whether_unknown_ids_are_dropped_yet(self):
        """Round 6 L40: before the cutover the id check only observes, and
        NEXT_RUN says so next to the counters instead of implying a drop."""
        def id_check(now):
            order = {"omissions": []}
            mp.attach_memory_packets(order, journal(), feedback=FEEDBACK,
                                     now=now, max_bytes=24 * 1024)
            return order["memory_citations_7d"]["id_check"]

        self.assertEqual(
            id_check(datetime(2026, 10, 28, 15, tzinfo=timezone.utc)),
            "observation only (counted, not dropped or warned); enforced "
            "for cycles after 2026-10-31T00:00:00Z")
        self.assertEqual(
            id_check(datetime(2026, 10, 31, tzinfo=timezone.utc)),
            id_check(datetime(2026, 10, 30, tzinfo=timezone.utc)))
        self.assertEqual(
            id_check(datetime(2026, 10, 31, 0, 1, tzinfo=timezone.utc)),
            "enforced")


class BrainReportMemoryTests(unittest.TestCase):
    def test_the_daily_report_prints_the_weekly_memory_counters(self):
        from datetime import date
        from zoneinfo import ZoneInfo

        from ops import brain_report as br

        root = Path(tempfile.mkdtemp(prefix="brain-memory-"))
        (root / "audit").mkdir()
        cycle = "cycle-20261026T100000Z-one"
        rows = journal() + [rec(
            f"cycle-stage:{cycle}:memory_retrieval", "cycle_stage",
            {"cycle_id": cycle, "output": {
                "memory_ids": ["forecast:aaa-range-v1"],
                "memory_changed": "memory changed: kept cash; NLV 1,234,567 "
                                  "USD unchanged"}},
            "2026-10-26T15:00:00+00:00")]
        (root / "audit" / "j.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        report = br.Report(br.Sources(root), date(2026, 10, 27),
                           ZoneInfo("America/New_York"))
        text = br.render(report)
        self.assertIn("## Memory used (7 days)", text)
        self.assertIn("- Full reviews started in the 7 days to 2026-10-27: 1;"
                      " citing a valid memory packet id: 1 (100%); fabricated"
                      " ids: 0; memory changed the action: 1.", text)
        self.assertIn(f"- `{cycle}`: memory changed: kept cash", text)
        self.assertNotIn("1,234,567", text)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
