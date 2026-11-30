"""runtime/admission_repair_cutover.py: repair instead of drop (#416).

Every test pins which side of ADMISSION_REPAIR_EFFECTIVE_AT the cycle sits
on: after it the row is repaired, before it today's drop is unchanged, and
a repaired cycle that is persisted again (a recorded quarantine action
replayed, a backfill pass on the raw input, a journal repair appended
later) never raises a payload mismatch.
"""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from . import admission_repair_cutover as cutover
from .admission_policy import (
    admit_with_quarantine,
    normalize_opportunity_research_state_shape,
    quarantine_quality_errors,
)
from .audit_store import AuditJournal
from .forecasts import persist_forecast_registrations
from .opportunity_ledger import (
    backfill_opportunity_events,
    persist_opportunity_updates,
    validate_opportunity_updates,
)
from .run_host_cycle import run_one
from .semantic_candidate import _restore_stable_research_state_text
from .test_forecasts import forecast, forecast_input
from .test_opportunity_ledger import event, identity, input_with, research_state

AFTER = "2026-10-31T01:00:00Z"
BEFORE = "2026-10-30T23:00:00Z"
EARLY_CUTOVER = "2026-09-01T00:00:00Z"


def post_cutover():
    return patch.object(
        cutover, "ADMISSION_REPAIR_EFFECTIVE_AT", EARLY_CUTOVER,
    )


def actions(rows):
    return [row["action"] for row in rows]


def whyless_state():
    """qvvplan1's shape: a new idea's question rows are {id, question,
    status}, as the template shows existing ledger rows."""
    state = research_state()
    state["missing_information"][0].pop("why_it_matters")
    return state


WHY_ERRORS = [
    "opportunity_research_state_invalid:0:missing_information:0:fields",
    "opportunity_research_state_invalid:0:missing_information:0:"
    "why_it_matters",
]
WHY_REPAIRED = (
    "repaired:opportunity_updates[0].research_state.missing_information[0]."
    "why_it_matters=question"
)


class HandlerRepairTests(unittest.TestCase):
    def new_idea(self, as_of, **overrides):
        row = event(research_state=research_state(), **overrides)
        row.pop("thesis")
        return {"as_of": as_of, "opportunity_updates": [row]}

    def test_new_idea_without_thesis_takes_its_rationale(self):
        error = "opportunity_update_field_required:0:thesis"
        for from_state in (None, "new"):
            with self.subTest(from_state=from_state):
                data = self.new_idea(AFTER, from_state=from_state)
                repaired, rows = quarantine_quality_errors(data, [error])
                row = repaired["opportunity_updates"][0]
                self.assertEqual(row["thesis"], row["rationale"])
                self.assertEqual(actions(rows), [
                    "repaired:opportunity_updates[0].thesis=rationale",
                ])
                # A recorded action replayed on the repaired row is a no-op.
                again, rows = quarantine_quality_errors(repaired, [error])
                self.assertEqual(again, repaired)
                self.assertEqual(actions(rows), ["warned_only"])

    def test_thesis_is_not_invented_before_the_cutover_or_mid_life(self):
        error = "opportunity_update_field_required:0:thesis"
        for as_of, from_state in ((BEFORE, None), (AFTER, "watch")):
            with self.subTest(as_of=as_of, from_state=from_state):
                data = self.new_idea(as_of, from_state=from_state)
                dropped, rows = quarantine_quality_errors(data, [error])
                self.assertEqual(dropped["opportunity_updates"], [])
                self.assertEqual(actions(rows), [
                    "dropped:opportunity_updates[0]",
                ])
        missing_rationale = self.new_idea(AFTER, rationale="")
        dropped, _ = quarantine_quality_errors(missing_rationale, [error])
        self.assertEqual(dropped["opportunity_updates"], [])

    def test_new_idea_question_without_why_it_matters_takes_its_question(
            self):
        for from_state in (None, "new"):
            with self.subTest(from_state=from_state):
                state = whyless_state()
                state["missing_information"][0]["note"] = "host extra key"
                data = {"as_of": AFTER, "opportunity_updates": [event(
                    from_state=from_state, research_state=state)]}
                repaired, rows = quarantine_quality_errors(data, WHY_ERRORS)
                [item] = repaired["opportunity_updates"][0]["research_state"][
                    "missing_information"]
                self.assertEqual(item, {
                    **research_state()["missing_information"][0],
                    "why_it_matters": item["question"],
                })
                self.assertEqual(actions(rows), [WHY_REPAIRED, "warned_only"])
                # A recorded action replayed on the repaired row is a no-op.
                again, rows = quarantine_quality_errors(repaired, WHY_ERRORS)
                self.assertEqual(again, repaired)
                self.assertEqual(actions(rows), ["warned_only", "warned_only"])

    def test_why_it_matters_is_not_invented_before_the_cutover_or_mid_life(
            self):
        no_question = whyless_state()
        no_question["missing_information"][0]["question"] = ""
        cases = {
            "before": (BEFORE, None, whyless_state()),
            "mid-life": (AFTER, "watch", whyless_state()),
            "no question": (AFTER, None, no_question),
        }
        for label, (as_of, from_state, state) in cases.items():
            with self.subTest(label):
                data = {"as_of": as_of, "opportunity_updates": [event(
                    from_state=from_state, research_state=state)]}
                dropped, rows = quarantine_quality_errors(data, WHY_ERRORS)
                self.assertEqual(dropped["opportunity_updates"][0][
                    "research_state"]["missing_information"], [])
                self.assertTrue(all(
                    action.startswith("dropped:") for action in actions(rows)))

    def test_the_idea_survives_admission_and_a_missing_status_still_drops(
            self):
        def admit(as_of, state):
            data = input_with(event(research_state=state), as_of=as_of)
            return admit_with_quarantine(
                data, data, validate=lambda value: validate_opportunity_updates(
                    value["opportunity_updates"], data=value, records=[]))

        with post_cutover():
            kept = admit(AFTER, whyless_state())
        self.assertFalse(kept.refused, kept.integrity_errors)
        [row] = kept.data["opportunity_updates"]
        self.assertEqual(
            row["research_state"]["missing_information"][0]["why_it_matters"],
            row["research_state"]["missing_information"][0]["question"])
        self.assertIn(WHY_REPAIRED, actions(kept.quarantine_actions))
        self.assertEqual(validate_opportunity_updates(
            kept.data["opportunity_updates"], data=kept.data, records=[]), [])

        dropped = admit(BEFORE, whyless_state())
        self.assertEqual(dropped.data["opportunity_updates"], [])
        no_status = whyless_state()
        no_status["missing_information"][0].pop("status")
        with post_cutover():
            dropped = admit(AFTER, no_status)
        self.assertEqual(dropped.data["opportunity_updates"], [])

    def stale(self, as_of, **overrides):
        row = event(
            event_id="vrt-research", from_state="researching",
            to_state="researching", revisit={"result": "partially_resolved"},
        )
        row.update(overrides)
        return {"as_of": as_of, "opportunity_updates": [row]}

    def test_stale_from_state_takes_the_ledger_state(self):
        error = (
            "opportunity_state_mismatch:0:vrt-special-situation:"
            "watch!=researching"
        )
        repaired, rows = quarantine_quality_errors(self.stale(AFTER), [error])
        row = repaired["opportunity_updates"][0]
        self.assertEqual((row["from_state"], row["to_state"]), (
            "watch", "researching",
        ))
        self.assertEqual(actions(rows), [
            "repaired:opportunity_updates[0].from_state=watch",
        ])
        again, rows = quarantine_quality_errors(repaired, [error])
        self.assertEqual(again, repaired)
        self.assertEqual(actions(rows), ["warned_only"])

    def test_stale_from_state_still_drops_when_not_repairable(self):
        error = (
            "opportunity_state_mismatch:0:vrt-special-situation:"
            "rejected!=researching"
        )
        cases = {
            "before": (self.stale(BEFORE), error.replace("rejected", "watch")),
            "illegal move": (self.stale(AFTER), error),
            "other id": (
                self.stale(AFTER, opportunity_id="vrt-other"),
                error.replace("rejected", "watch"),
            ),
        }
        for label, (data, code) in cases.items():
            with self.subTest(label):
                dropped, rows = quarantine_quality_errors(data, [code])
                self.assertEqual(dropped["opportunity_updates"], [])
                self.assertEqual(actions(rows), [
                    "dropped:opportunity_updates[0]",
                ])

    def forecast_with_ledger_keys(self, as_of, **extra):
        row = forecast()
        row["metric"]["baseline_age_seconds"] = 24
        row["expectation"]["resolution_rule"] = "strictly_above_baseline_ties_false"
        row["metric"].update(extra)
        return {"as_of": as_of, "forecast_registrations": [row]}

    def test_ledger_derived_forecast_keys_are_removed(self):
        errors = [
            "forecast_expectation_invalid:0:fields",
            "forecast_metric_invalid:0:metric:fields",
        ]
        repaired, rows = quarantine_quality_errors(
            self.forecast_with_ledger_keys(AFTER), errors,
        )
        self.assertEqual(repaired["forecast_registrations"], [forecast()])
        self.assertEqual(actions(rows), [
            "repaired:forecast_registrations[0].expectation-resolution_rule",
            "repaired:forecast_registrations[0].metric-baseline_age_seconds",
        ])
        again, rows = quarantine_quality_errors(repaired, errors)
        self.assertEqual(again, repaired)
        self.assertEqual(actions(rows), ["warned_only", "warned_only"])

    def test_other_forecast_shape_errors_still_drop_the_section(self):
        for data in (
            self.forecast_with_ledger_keys(BEFORE),
            self.forecast_with_ledger_keys(AFTER, note="not a ledger key"),
        ):
            dropped, rows = quarantine_quality_errors(
                data, ["forecast_metric_invalid:0:metric:fields"],
            )
            self.assertNotIn("forecast_registrations", dropped)
            self.assertEqual(actions(rows), ["dropped:forecast_registrations"])

    def test_revisit_result_words_used_as_statuses_are_mapped(self):
        state = research_state(question_status="partially_resolved")
        state["review_triggers"][0]["status"] = "resolved"
        for as_of, expected in (
            (AFTER, ("open", "retired")),
            ("2026-10-27T12:00:00Z", ("partially_resolved", "resolved")),
        ):
            with self.subTest(as_of=as_of):
                view = normalize_opportunity_research_state_shape({
                    "as_of": as_of,
                    "opportunity_updates": [event(
                        research_state=copy.deepcopy(state),
                    )],
                })
                mapped = view["opportunity_updates"][0]["research_state"]
                self.assertEqual((
                    mapped["missing_information"][0]["status"],
                    mapped["review_triggers"][0]["status"],
                ), expected)


def prior_event_record(state, *, cycle_id="cycle-prior"):
    return {
        "record_id": "opportunity-event:vrt-prior",
        "record_type": "opportunity_event",
        "payload": {
            "cycle_id": cycle_id,
            "event_id": "vrt-prior",
            "opportunity_id": "vrt-special-situation",
            "identity": identity(),
            "identity_fingerprint": "fingerprint",
            "from_state": "new",
            "to_state": "watch",
            "research_state": state,
        },
    }


class StableTextRestoreTests(unittest.TestCase):
    def test_paraphrased_stable_text_keeps_the_ledger_words(self):
        ledger = research_state()
        paraphrased = research_state(question_status="resolved")
        paraphrased["missing_information"][0]["question"] = (
            "How much cash-flow value does the event add?"
        )
        rows = [event(
            from_state="watch", to_state="watch",
            research_state=paraphrased,
        )]
        warnings, quarantine = _restore_stable_research_state_text(
            rows, [prior_event_record(ledger)], "cycle-now",
        )
        restored = rows[0]["research_state"]["missing_information"][0]
        self.assertEqual(
            restored["question"], ledger["missing_information"][0]["question"],
        )
        self.assertEqual(restored["status"], "resolved")
        self.assertEqual(warnings, [
            "opportunity_research_state_restored:0:missing_information:"
            "valuation-bridge:question",
        ])
        self.assertEqual(quarantine[0]["action"], (
            "repaired:opportunity_updates[0].research_state."
            "missing_information.valuation-bridge.question=ledger"
        ))
        # Running it again (a rebuild on a later pass) restores nothing new,
        # and replaying the recorded action has no handler: nothing drops.
        self.assertEqual(_restore_stable_research_state_text(
            rows, [prior_event_record(ledger)], "cycle-now",
        ), ([], []))
        data = {"as_of": AFTER, "opportunity_updates": rows}
        replayed, rows_out = quarantine_quality_errors(data, warnings)
        self.assertEqual(replayed, data)
        self.assertEqual(actions(rows_out), ["warned_only"])

    def test_builder_restores_only_after_the_cutover(self):
        from .semantic_best_effort import build_semantic_candidate_best_effort
        from .test_semantic_candidate import semantic_candidate

        ledger = research_state()
        semantic = semantic_candidate()
        changed = research_state()
        changed["missing_information"][0]["question"] = "Reworded question?"
        semantic["opportunity_updates"] = [event(
            from_state="watch", to_state="watch", research_state=changed,
            evidence=["stage:research_director"],
        )]
        records = [prior_event_record(ledger)]
        for patched, expected in (
            (False, "Reworded question?"),
            (True, ledger["missing_information"][0]["question"]),
        ):
            with self.subTest(post_cutover=patched):
                with patch.object(
                    cutover, "ADMISSION_REPAIR_EFFECTIVE_AT",
                    EARLY_CUTOVER if patched else "2099-01-01T00:00:00Z",
                ):
                    built = build_semantic_candidate_best_effort(
                        copy.deepcopy(semantic),
                        filename="cycle-semantic.semantic.json",
                        records=records,
                    )
                row = built.canonical["opportunity_updates"][0]
                self.assertEqual(
                    row["research_state"]["missing_information"][0]["question"],
                    expected,
                )


class RepersistAfterCutoverTests(unittest.TestCase):
    """A non-staged input is admitted (and repaired) in memory, so its raw
    file keeps the unrepaired rows that every backfill pass re-reads."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="admission-repair-")
        self.root = Path(self.temp.name)
        self.journal = AuditJournal(self.root / "journal.jsonl")

    def tearDown(self):
        self.temp.cleanup()

    def execute(self, data, name):
        path = self.root / name
        path.write_text(json.dumps(data), encoding="utf-8")
        with patch(
            "runtime.run_host_cycle.load_journal_records", return_value=[],
        ):
            run_one(path, self.journal)
        return path

    def of_type(self, record_type):
        return [
            row for row in self.journal.read()
            if row.get("record_type") == record_type
        ]

    def receipt(self, cycle_id):
        return next(
            row["payload"] for row in self.of_type("cycle_receipt")
            if row["payload"]["cycle_id"] == cycle_id
        )

    def thesisless_forecast_input(self):
        row = forecast()
        row["metric"]["baseline_age_seconds"] = 0
        data = forecast_input(row)
        data["opportunity_updates"][0].pop("thesis")
        return data

    def test_before_the_cutover_the_idea_and_its_forecast_are_lost(self):
        self.execute(self.thesisless_forecast_input(), "before.json")
        self.assertEqual(self.of_type("opportunity_event"), [])
        self.assertEqual(self.of_type("forecast_registered"), [])

    def test_new_idea_and_forecast_persist_and_repersist_quietly(self):
        data = self.thesisless_forecast_input()
        with post_cutover():
            path = self.execute(data, "after.json")
            [created] = self.of_type("opportunity_event")
            self.assertEqual(
                created["payload"]["thesis"], created["payload"]["rationale"],
            )
            [registered] = self.of_type("forecast_registered")
            self.assertEqual(
                registered["payload"]["forecast_id"], forecast()["forecast_id"],
            )
            before = self.journal.read()
            receipt = self.receipt(data["cycle_id"])
            self.assertEqual(
                persist_opportunity_updates(data, self.journal, receipt), 0,
            )
            self.assertEqual(persist_forecast_registrations(
                data, self.journal, receipt, all_records=before,
            ), 0)
            self.assertEqual(backfill_opportunity_events([path], self.journal), 0)
            self.assertEqual(self.journal.read(), before)

    def whyless_forecast_input(self):
        data = forecast_input(forecast())
        data["opportunity_updates"][0]["research_state"] = whyless_state()
        return data

    def test_before_the_cutover_a_whyless_idea_and_its_forecast_are_lost(
            self):
        self.execute(self.whyless_forecast_input(), "before.json")
        self.assertEqual(self.of_type("opportunity_event"), [])
        self.assertEqual(self.of_type("forecast_registered"), [])

    def test_whyless_idea_and_forecast_persist_and_repersist_quietly(self):
        data = self.whyless_forecast_input()
        with post_cutover():
            path = self.execute(data, "after.json")
            [created] = self.of_type("opportunity_event")
            [item] = created["payload"]["research_state"][
                "missing_information"]
            self.assertEqual(item["why_it_matters"], item["question"])
            [registered] = self.of_type("forecast_registered")
            self.assertEqual(
                registered["payload"]["forecast_id"], forecast()["forecast_id"],
            )
            before = self.journal.read()
            receipt = self.receipt(data["cycle_id"])
            self.assertIn(WHY_REPAIRED, [
                row["action"] for row in receipt["admission_quarantine"]])
            # The raw file still lacks why_it_matters: re-persisting it, a
            # backfill of it and a replay of the recorded errors are no-ops.
            self.assertEqual(
                persist_opportunity_updates(data, self.journal, receipt), 0,
            )
            self.assertEqual(persist_forecast_registrations(
                data, self.journal, receipt, all_records=before,
            ), 0)
            self.assertEqual(backfill_opportunity_events([path], self.journal), 0)
            replayed, _ = quarantine_quality_errors(
                normalize_opportunity_research_state_shape(data),
                [row["error"] for row in receipt["admission_quarantine"]])
            self.assertEqual(
                persist_opportunity_updates(replayed, self.journal, receipt), 0,
            )
            self.assertEqual(self.journal.read(), before)

    def test_repaired_from_state_survives_a_backfill_of_the_raw_input(self):
        with post_cutover():
            self.execute(
                input_with(event(research_state=research_state())), "one.json",
            )
            stale = input_with(
                event(
                    event_id="vrt-research", from_state="watch",
                    to_state="researching", research_state=research_state(),
                ),
                cycle_id="cycle-second",
            )
            errors = validate_opportunity_updates(
                stale["opportunity_updates"], data=stale,
                records=self.journal.read(),
            )
            self.assertIn(
                "opportunity_state_mismatch:0:vrt-special-situation:new!=watch",
                errors,
            )
            self.execute(stale, "two.json")
            second = [
                row["payload"] for row in self.of_type("opportunity_event")
                if row["payload"]["cycle_id"] == "cycle-second"
            ]
            self.assertEqual(
                [(row["from_state"], row["to_state"]) for row in second],
                [("new", "researching")],
            )
            before = self.journal.read()
            # The raw row still says "watch"; recomputing it must not raise.
            self.assertEqual(persist_opportunity_updates(
                stale, self.journal, self.receipt("cycle-second"),
            ), 0)
            self.assertEqual(self.journal.read(), before)

    def test_every_main_pass_over_a_repaired_cycle_stays_clean(self):
        from .run_host_cycle import main

        data = self.thesisless_forecast_input()
        # A second row admission drops (an unseen idea that starts in
        # watch) leaves an event id missing, so every later pass's
        # backfill re-persists this cycle from the raw file.
        data["opportunity_updates"].append(event(
            event_id="vrt-orphan", opportunity_id="vrt-orphan-idea",
            identity=identity(thesis_key="orphan"), from_state="watch",
            to_state="watch", research_state=research_state(),
            evidence=["stage:research_director"],
        ))
        inputs = self.root / "inputs"
        inputs.mkdir()
        (inputs / "after.json").write_text(json.dumps(data), encoding="utf-8")
        args = ["--input-dir", str(inputs), "--journal", str(self.journal.path)]
        with post_cutover():
            self.assertEqual(main(args), 0)
            [created] = [
                row for row in self.of_type("opportunity_event")
                if row["record_id"] == "opportunity-event:vrt-new"
            ]
            [registered] = self.of_type("forecast_registered")
            self.assertEqual(
                created["payload"]["thesis"], created["payload"]["rationale"],
            )
            self.assertEqual(main(args), 0)
            self.assertEqual(main(args), 0)
        events = {
            row["record_id"]: row for row in self.of_type("opportunity_event")
        }
        self.assertEqual(events[created["record_id"]], created)
        self.assertEqual(self.of_type("forecast_registered"), [registered])
        self.assertEqual(self.of_type("host_input_refusal"), [])

    def test_mismatch_on_anything_else_still_raises(self):
        with post_cutover():
            path = self.execute(
                input_with(event(research_state=research_state())), "one.json",
            )
            changed = json.loads(path.read_text(encoding="utf-8"))
            changed["opportunity_updates"][0]["rationale"] = "Rewritten."
            with self.assertRaisesRegex(
                ValueError, "opportunity_event_payload_mismatch",
            ):
                persist_opportunity_updates(
                    changed, self.journal, self.receipt("cycle-opportunity"),
                )


BLOCKED_CYCLE = "cycle-20261102T035857Z-blockedplaybook1"


class BlockedDecisionForecastTests(unittest.TestCase):
    """qxyzq4playbook1's shape: the portfolio stage ran, the receipt lists
    the decision stage as blocked and no decision record exists."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="blocked-forecast-")
        self.journal = AuditJournal(Path(self.temp.name) / "journal.jsonl")
        self.journal.append(
            record_id=f"cycle-stage:{BLOCKED_CYCLE}:portfolio",
            record_type="cycle_stage",
            agent="sovereign-host",
            payload={
                "cycle_id": BLOCKED_CYCLE, "stage_id": "portfolio",
                "status": "completed",
                "output": {"ex_ante_snapshot_hash": "a" * 64},
            },
        )
        self.receipt = {
            "cycle_id": BLOCKED_CYCLE,
            "host_input_schema_version": 4,
            "status": "blocked",
            "decision_status": "blocked",
            "stages": [
                {"stage_id": "portfolio", "status": "completed"},
                {"stage_id": "portfolio_fit", "status": "blocked"},
                {"stage_id": "decision", "status": "blocked"},
            ],
        }
        self.journal.append(
            record_id=f"cycle-receipt:{BLOCKED_CYCLE}",
            record_type="cycle_receipt",
            agent="sovereign-host",
            payload=self.receipt,
        )

    def tearDown(self):
        self.temp.cleanup()

    def data(self, as_of):
        row = forecast(evidence=["finding:qxyz-revenue-guide"])
        row["metric"]["baseline_observed_at"] = "2026-10-26T03:00:00Z"
        row["horizon"]["target_at"] = "2026-11-20T21:00:00Z"
        row["entry_context"]["observed_at"] = "2026-10-26T03:00:00Z"
        data = {
            "host_input_schema_version": 4,
            "cycle_id": BLOCKED_CYCLE,
            "as_of": as_of,
            "decision": {"status": "blocked"},
            "cognitive_stages": [
                {"stage_id": "portfolio"},
                {"stage_id": "portfolio_fit"},
                {"stage_id": "decision"},
            ],
            "findings": [{"id": "qxyz-revenue-guide", "claim": "Guide."}],
            "opportunity_updates": [event(evidence=["finding:qxyz-revenue-guide"])],
            "forecast_registrations": [row],
        }
        persist_opportunity_updates(data, self.journal, self.receipt)
        return data

    def registered(self):
        return [
            row for row in self.journal.read()
            if row.get("record_type") == "forecast_registered"
        ]

    def test_before_the_cutover_the_forecast_is_skipped(self):
        data = self.data("2026-10-30T03:58:57Z")
        self.assertEqual(
            persist_forecast_registrations(data, self.journal, self.receipt), 0,
        )
        self.assertEqual(self.registered(), [])

    def test_after_the_cutover_it_registers_on_the_portfolio_snapshot(self):
        data = self.data("2026-11-02T03:58:57Z")
        self.assertEqual(
            persist_forecast_registrations(data, self.journal, self.receipt), 1,
        )
        [record] = self.registered()
        receipt_id = f"cycle-receipt:{BLOCKED_CYCLE}"
        portfolio_id = f"cycle-stage:{BLOCKED_CYCLE}:portfolio"
        self.assertEqual(record["payload"]["decision"], {
            "cycle_id": BLOCKED_CYCLE,
            "status": "blocked",
            "record_id": portfolio_id,
            "snapshot_hash": "a" * 64,
            "anchor": "portfolio_stage",
        })
        self.assertEqual(record["payload"]["evidence_record_ids"], [receipt_id])
        self.assertEqual(record["caused_by"][:2], [receipt_id, portfolio_id])

        # A decision-stage record appended later (the qxyzq4playbook1
        # journal repair) must not move the anchor: every backfill pass
        # re-runs this and a different payload would raise and freeze.
        self.journal.append(
            record_id=f"cycle-stage:{BLOCKED_CYCLE}:decision",
            record_type="cycle_stage",
            agent="sovereign-host",
            payload={
                "cycle_id": BLOCKED_CYCLE, "stage_id": "decision",
                "status": "blocked",
                "output": {"snapshot_hash": "b" * 64},
            },
        )
        before = self.journal.read()
        self.assertEqual(
            persist_forecast_registrations(data, self.journal, self.receipt), 0,
        )
        self.assertEqual(self.journal.read(), before)

    def test_a_completed_decision_keeps_the_decision_anchor(self):
        receipt = copy.deepcopy(self.receipt)
        receipt["stages"][-1]["status"] = "completed"
        self.assertIsNone(cutover.blocked_decision_anchor(
            {"as_of": AFTER}, receipt, self.journal.read(),
        ))


if __name__ == "__main__":
    unittest.main()
