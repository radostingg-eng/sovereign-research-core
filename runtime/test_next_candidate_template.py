"""Tests for the mechanically pre-filled 'next candidate' skeleton.

The template exists so a weak host LLM stops copying stale values (task_id,
expected_slot, opportunity from_state, worker record ids, prior finalized
cycle id) forward from its own previous candidate. Each test below proves
one covered mechanical field is both present and, once its placeholders are
filled in, accepted by the real validator that would otherwise refuse it.

A single end-to-end ``build_semantic_candidate`` round trip is not attempted:
most of a semantic candidate (``source``, ``as_of``, ``snapshot``,
``findings``, ``decision``, ``research``, ``market_scout_report``,
``stage_outputs``) is intentionally left out of the template because it
requires the host's own market/risk reasoning, not journal-derived
mechanics. Synthesizing realistic content for all of those fields just to
exercise one validator per test would make the tests couple to (and
therefore start failing on unrelated changes to) code this module doesn't
touch. Instead each covered code is exercised against the exact validator
function that raises it, with a minimal ``data``/``records`` fixture built
only from documented, journal-derived shapes (matching the patterns already
used by ``test_decision_repetition.py`` and
``test_worker_research_dispositions.py``).
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from .decision_repetition import validate_decision_repetition_review
from .next_candidate_template import (
    _stable_state_rows,
    build_next_candidate_template,
    build_next_work_template,
)
from .opportunity_ledger import validate_opportunity_updates
from .schedule_ledger import validate_schedule_context
from .worker_projection import persist_worker_projection, worker_projection_id
from .worker_research_dispositions import validate_worker_research_dispositions
from .audit_store import AuditJournal


def _opportunity_event(
    *,
    record_id: str,
    cycle_id: str,
    opportunity_id: str,
    to_state: str,
    observed_at: str,
    missing_id: str = "q1",
    missing_status: str = "open",
    trigger_id: str = "t1",
    trigger_status: str = "active",
) -> dict:
    return {
        "record_id": record_id,
        "record_type": "opportunity_event",
        "payload": {
            "schema_version": 2,
            "cycle_id": cycle_id,
            "event_id": f"{record_id}-event",
            "opportunity_id": opportunity_id,
            "identity": {
                "instrument": "QXYZ",
                "instrument_type": "equity",
                "strategy_family": "factor_macro",
                "direction": "long",
                "thesis_key": "qxyz-long-thesis",
            },
            "identity_fingerprint": f"fingerprint-{opportunity_id}",
            "to_state": to_state,
            "research_state": {
                "missing_information": [{
                    "id": missing_id,
                    "question": "What would confirm the thesis?",
                    "why_it_matters": "It changes the decision.",
                    "status": missing_status,
                }],
                "uncertainties": [{
                    "id": "u1",
                    "description": "Demand durability is unclear.",
                    "status": "open",
                }],
                "review_triggers": [{
                    "id": trigger_id,
                    "condition": "Guidance is cut next earnings call.",
                    "status": trigger_status,
                }],
                "next_question_id": missing_id if missing_status == "open"
                else None,
            },
            "observed_at": observed_at,
        },
    }


def _finalized_cycle_records(
    cycle_id: str,
    *,
    status: str = "wait",
    completed_at: str = "2026-09-21T01:00:00Z",
) -> list[dict]:
    return [
        {
            "record_id": f"cycle-receipt:{cycle_id}",
            "record_type": "cycle_receipt",
            "payload": {
                "cycle_id": cycle_id,
                "decision_status": status,
                "completed_at": completed_at,
            },
        },
        {
            "record_id": f"cycle-finalization:{cycle_id}",
            "record_type": "cycle_finalization",
            "caused_by": [f"cycle-receipt:{cycle_id}"],
            "payload": {
                "schema_version": 1,
                "cycle_id": cycle_id,
                "input": {"canonical_sha256": "a" * 64},
                "receipt": {"record_id": f"cycle-receipt:{cycle_id}"},
            },
        },
    ]


class NextCandidateTemplateTests(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.profile_root = Path(self._tmp.name)
        (self.profile_root / "runs").mkdir(parents=True)
        (self.profile_root / "runs" / "SCHEDULE.json").write_text(
            json.dumps({
                "schema_version": 1,
                "enabled": True,
                "task_id": "Sovereign Research IBKR hourly v2",
                "task_name": "Sovereign Research IBKR hourly v2",
                "timezone": "Europe/Prague",
                "cadence_minutes": 60,
                "anchor_at": "2026-09-20T12:57:00+00:00",
                "grace_minutes": 15,
                "source_max_age_minutes": 30,
                "accounting_window_hours": 48,
                "min_workflow_version": 2,
                "effective_core_commit": "a" * 40,
                "effective_host_input_schema_version": 1,
                "effective_prompt_sha256": "b" * 64,
            }),
            encoding="utf-8",
        )

    # -- schedule_context -------------------------------------------------

    def test_schedule_context_has_exact_task_id_from_schedule_json(self):
        template = build_next_candidate_template(
            [], research_inbox=None, profile_root=self.profile_root,
        )
        context = template["schedule_context"]
        self.assertEqual(
            context["task_id"], "Sovereign Research IBKR hourly v2",
        )
        self.assertTrue(context["expected_slot"].startswith("<FILL:"))
        self.assertIn("started_at", context["expected_slot"])

    def test_filled_schedule_context_passes_task_id_and_slot_checks(self):
        template = build_next_candidate_template(
            [], research_inbox=None, profile_root=self.profile_root,
        )
        context = dict(template["schedule_context"])
        # Fill placeholders the way the instructions ask the host to: pick
        # an actual started_at, derive expected_slot per the anchor/cadence/
        # grace rule the template states, in whole cadence-minute steps
        # from anchor (13:57Z is anchor + 1 cadence).
        context.update({
            "started_at": "2026-09-20T13:57:00Z",
            "source_observed_at": "2026-09-20T13:57:00Z",
            "expected_slot": "2026-09-20T13:57:00Z",
            "trigger": "scheduled",
            "intervention": "none",
        })
        contract = json.loads(
            (self.profile_root / "runs" / "SCHEDULE.json").read_text()
        )
        errors = validate_schedule_context(
            context,
            contract=contract,
            candidate_as_of="2026-09-20T13:57:00Z",
            candidate_cycle_id="cycle-20260920T135700Z-test",
            candidate_committed_at="2026-09-20T13:57:30Z",
        )
        self.assertNotIn("schedule_context_task_id", errors)
        self.assertEqual(errors, [])

    # -- opportunity revisit rows ------------------------------------------

    def test_opportunity_row_carries_from_state_and_stable_text(self):
        records = [
            _opportunity_event(
                record_id="opportunity-event:1",
                cycle_id="cycle-a",
                opportunity_id="opportunity-one",
                to_state="watch",
                observed_at="2026-09-21T10:00:00Z",
            ),
        ]
        template = build_next_candidate_template(
            records, research_inbox=None, profile_root=None,
        )
        rows = template["opportunity_updates"]
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["opportunity_id"], "opportunity-one")
        self.assertEqual(row["from_state"], "watch")
        missing = row["research_state"]["missing_information"]
        self.assertEqual(missing[0]["id"], "q1")
        self.assertEqual(
            missing[0]["question"], "What would confirm the thesis?",
        )
        self.assertEqual(missing[0]["status"], "open")
        self.assertEqual(row["research_state"]["next_question_id"], "q1")
        self.assertEqual(row["revisit"]["target_missing_information_id"], "q1")
        self.assertIn("t1", row["revisit"]["trigger_id"])

    def test_reopen_links_name_each_opportunity_latest_event(self):
        records = [
            _opportunity_event(
                record_id="opportunity-event:1", cycle_id="cycle-a",
                opportunity_id="opportunity-one", to_state="watch",
                observed_at="2026-09-21T10:00:00Z",
            ),
            _opportunity_event(
                record_id="opportunity-event:2", cycle_id="cycle-b",
                opportunity_id="opportunity-one", to_state="watch",
                observed_at="2026-09-22T10:00:00Z",
            ),
            _opportunity_event(
                record_id="opportunity-event:3", cycle_id="cycle-b",
                opportunity_id="opportunity-two", to_state="rejected",
                observed_at="2026-09-22T11:00:00Z",
            ),
        ]
        before = build_next_candidate_template(records)
        self.assertNotIn("reopens_event_id", before["opportunity_updates"][0])
        self.assertNotIn(
            "reopens_event_ids", before["opportunity_updates_legend"],
        )
        after = build_next_candidate_template(records, reopen_links=True)
        self.assertIsNone(after["opportunity_updates"][0]["reopens_event_id"])
        legend = after["opportunity_updates_legend"]
        self.assertEqual(legend["reopens_event_ids"], {
            "opportunity-two": "opportunity-event:3",
            "opportunity-one": "opportunity-event:2",
        })
        self.assertIn("NEXT_RUN", legend["reopens_event_id"])

    def test_legend_names_every_key_a_new_question_row_needs(self):
        # qvvplan1 (2026-10-27) copied the {id, question, status} shape the
        # template shows for ledger rows into a new idea and lost it.
        from .admission_policy import _RESEARCH_STATE_SECTION_TEXT_FIELDS

        legend = build_next_candidate_template([])["opportunity_updates_legend"]
        for key in ("id", *_RESEARCH_STATE_SECTION_TEXT_FIELDS[
                "missing_information"], "status"):
            self.assertIn(key, legend["research_state"])

    def test_filled_revisit_row_passes_state_mismatch_and_stable_text_checks(
        self,
    ):
        records = [
            _opportunity_event(
                record_id="opportunity-event:1",
                cycle_id="cycle-a",
                opportunity_id="opportunity-one",
                to_state="watch",
                observed_at="2026-09-21T10:00:00Z",
            ),
        ]
        template = build_next_candidate_template(
            records, research_inbox=None, profile_root=None,
        )
        row = dict(template["opportunity_updates"][0])
        row.update({
            "event_id": "opportunity-one-revisit-1",
            "to_state": row["from_state"],  # unchanged: a pure revisit
            "thesis": "QXYZ services growth supports re-rating.",
            "rationale": "Revisited the open question with new evidence.",
            "evidence": ["stage:research"],
        })
        row["research_state"] = dict(row["research_state"])
        row["research_state"].pop("_note", None)
        row["revisit"] = {
            "trigger_id": "t1",
            "target_missing_information_id": "q1",
            "expected_information_gain": "Confirms or rejects the thesis.",
            "result": "no_new_information",
            "result_summary": "No new evidence changed the picture.",
            "evidence": ["stage:research"],
            "legacy_state_initialization": False,
            "retarget_reason": None,
        }
        data = {
            "cycle_id": "cycle-b",
            "cognitive_stages": [{"stage_id": "research"}],
            "findings": [],
        }
        errors = validate_opportunity_updates(
            [row],
            data=data,
            records=records,
        )
        self.assertNotIn(
            next(
                (e for e in errors if e.startswith("opportunity_state_mismatch")),
                None,
            ),
            errors,
        )
        changed_codes = [
            e for e in errors
            if "opportunity_research_state_invalid" in e and ":changed:" in e
        ]
        self.assertEqual(changed_codes, [])

    # -- worker research dispositions ---------------------------------------

    def test_worker_dispositions_cover_every_required_record_id(self):
        journal_path = self.profile_root / "audit.jsonl"
        journal = AuditJournal(journal_path)
        summary = {
            "items": [{
                "record_id": "worker-rec-1",
                "worker_id": "worker-1",
                "status": "completed",
                "observed_at": "2026-09-21T09:00:00Z",
                "target": {"question_id": "q1", "question": "Q?"},
                "result": {"summary": "A bounded lead."},
            }],
            "adoption_required_record_ids": ["worker-rec-1"],
        }
        summary["projection_id"] = worker_projection_id(summary)
        persist_worker_projection(summary, journal)
        records = journal.read()

        template = build_next_candidate_template(
            records, research_inbox=summary, profile_root=None,
        )
        self.assertEqual(
            template["worker_research_projection_id"],
            summary["projection_id"],
        )
        rows = template["worker_research_dispositions"]
        self.assertEqual(
            [row["worker_record_id"] for row in rows], ["worker-rec-1"],
        )

        filled = dict(rows[0])
        filled.update({
            "disposition": "rejected",
            "evidence": [],
            "rationale": "Not independently confirmed.",
            "revisit_condition": None,
        })
        errors = validate_worker_research_dispositions(
            [filled],
            data={"cycle_id": "cycle-b", "schedule_context": {}},
            profile_root=None,
            records=records,
            projection_id=summary["projection_id"],
        )
        self.assertNotIn(
            "worker_research_disposition_missing:worker-rec-1", errors,
        )

    def test_worker_template_emits_one_row_per_projected_id_up_to_twelve(self):
        for count in (10, 12):
            with self.subTest(count=count):
                summary = {
                    "projection_id": "worker-research-projection:v2:" + "0" * 64,
                    "items": [],
                    "adoption_required_record_ids": [
                        f"worker-rec-{index:02d}"
                        for index in range(count)
                    ],
                }
                template = build_next_candidate_template(
                    [],
                    research_inbox=summary,
                    profile_root=None,
                )

                self.assertEqual(
                    len(template["worker_research_dispositions"]),
                    count,
                )
                self.assertEqual(
                    template["worker_research_dispositions_not_shown"],
                    0,
                )

    def test_template_surfaces_portfolio_carry_forward_guards(self):
        template = build_next_candidate_template(
            [], research_inbox=None, profile_root=self.profile_root,
        )
        eligibility = template["unchanged_from_prior_eligibility"]
        self.assertIn("portfolio_positions", eligibility)
        self.assertIn("portfolio_balances", eligibility)
        self.assertFalse(eligibility["portfolio_positions"]["eligible"])
        self.assertFalse(eligibility["portfolio_balances"]["eligible"])

    def test_memory_changed_wording_rides_in_both_stage_shapes(self):
        # R8 (#416): host-task.md MEMORY says "worded as the template says".
        for compact in (False, True):
            with self.subTest(compact_stage_status=compact):
                instructions = build_next_candidate_template(
                    [], research_inbox=None, profile_root=self.profile_root,
                    compact_stage_status=compact)["instructions"]
                for part in ("memory_ids", "memory changed: <what",
                             "memory changed nothing because <reason>"):
                    self.assertIn(part, instructions)

    def test_duty_run_agenda_candidate_is_explained_while_required(self):
        # R8 (#416): the roll run's census candidate, moved from host-task.
        required = build_next_candidate_template(
            [], research_inbox=None,
            profile_root=self.profile_root)["instructions"]
        self.assertIn("agenda-roll-census-<YYYYMMDD>", required)
        self.assertIn("four nonempty allocation_factors per row", required)
        self.assertIn("until candidate_agenda_delta is active", required)
        retired = build_next_candidate_template(
            [], research_inbox=None, profile_root=self.profile_root,
            research_agenda_retired=True)["instructions"]
        self.assertNotIn("agenda-roll-census", retired)

    def test_candidate_and_work_guidance_link_evidence_without_repeating_it(self):
        template = build_next_candidate_template(
            [], profile_root=self.profile_root,
        )
        guidance = template["candidate_size_guidance"]
        self.assertIn("never truncate real tool results", guidance)
        self.assertIn("evidence_tool_call_ids, not a second evidence result", guidance)
        self.assertIn("Mac derives", guidance)
        self.assertIn("cite stage:/finding: ids", guidance)
        work = build_next_work_template([], profile_root=self.profile_root)
        self.assertIn("do not repeat paragraphs", work["instructions"])
        self.assertIn("evidence_tool_call_ids", work["instructions"])

    def test_template_omits_manual_tool_manifest_and_explains_carry_forward(self):
        template = build_next_candidate_template(
            [], research_inbox=None, profile_root=self.profile_root,
        )
        self.assertNotIn("tool_manifest_report", template)
        instructions = template["instructions"]
        # R8 (#416): never invite the manifest; the Mac carries it.
        self.assertIn(
            "Never send tool_manifest_report: the Mac carries the last "
            "finalized inventory forward",
            instructions,
        )
        self.assertNotIn("enumerate", instructions)
        self.assertIn(
            "Market Scout must always be an object with exactly",
            instructions,
        )
        self.assertIn(
            "any kind/value URL source_refs must have an identical web_sources URL",
            instructions,
        )
        self.assertIn(
            "Leave snapshot positions/cash/net_liquidation_value/open_orders/"
            "trades/order_instructions absent",
            instructions,
        )
        self.assertIn(
            "never add portfolio_positions/portfolio_balances",
            instructions,
        )
        self.assertIn(
            "Every research row needs both a non-empty question and finding",
            instructions,
        )
        self.assertNotIn("Supply projected positions", instructions)

    def test_eligible_carry_names_the_runs_that_refuse_it(self):
        """Desk validation round 2, L11: an eligible section carried in a run
        that registers a forecast or creates or deletes an instruction is
        refused, so the row says so."""
        from .semantic_candidate import (
            SemanticCandidateError,
            build_semantic_candidate,
        )
        from .test_semantic_candidate import (
            finalized_carry_records,
            semantic_candidate,
        )

        records = finalized_carry_records(semantic_candidate())
        eligibility = build_next_candidate_template(
            records, research_inbox=None, profile_root=self.profile_root,
        )["unchanged_from_prior_eligibility"]
        row = eligibility["market_scout_report"]
        self.assertTrue(row["eligible"])
        self.assertEqual(
            row["refused_if"],
            "run registers a forecast or creates/deletes an instruction",
        )
        self.assertIn("refused_if", eligibility["_note"])
        self.assertNotIn("refused_if", eligibility["portfolio_positions"])
        semantic = semantic_candidate()
        del semantic["market_scout_report"]
        semantic["unchanged_from_prior"] = ["market_scout_report"]
        semantic["forecast_registrations"] = [{"forecast_id": "f-1"}]
        with self.assertRaises(SemanticCandidateError) as context:
            build_semantic_candidate(
                semantic, filename="cycle-carried.semantic.json",
                records=records,
            )
        self.assertEqual(
            context.exception.issues[0].code,
            "carry_forward_forecast_forbidden",
        )

    def test_eligibility_never_offers_the_tool_manifest(self):
        """R8 (#416): an exhausted manifest row ("eligible": false) invited
        the host to enumerate an 87 KB manifest; the builder carries the
        last finalized inventory by omission at any count."""
        from .test_semantic_candidate import finalized_tool_inventory_records

        for records in ([], finalized_tool_inventory_records(
                {"connectors": []}, count=82)):
            eligibility = build_next_candidate_template(
                records, research_inbox=None, profile_root=self.profile_root,
            )["unchanged_from_prior_eligibility"]
            self.assertNotIn("tool_manifest_report", eligibility)

    def test_market_session_template_is_object_and_builder_owned_local_time(self):
        latest = {
            "schema_version": 1,
            "observed_at": "2026-09-28T19:00:00Z",
            "markets": [{
                "region": "US",
                "venue": "NYSE",
                "timezone": "America/New_York",
                "local_time": "2026-09-28T15:00:00-04:00",
                "status": "closed",
                "is_open": False,
                "next_open": "2026-09-29T09:30:00-04:00",
                "next_close": "2026-09-29T16:00:00-04:00",
                "evidence": [{"tool": "clock", "result": {"is_open": False}}],
            }],
            "overlap": "none_open",
        }
        records = [{
            "record_id": "market-sessions-seed",
            "record_type": "market_sessions",
            "payload": latest,
        }]
        template = build_next_candidate_template(records, research_inbox=None, profile_root=None)
        sessions = template["market_sessions"]
        self.assertIsInstance(sessions, dict)
        self.assertIn("observed_at", sessions)
        self.assertIn("markets", sessions)
        self.assertIn("overlap", sessions)
        self.assertNotIn("local_time", sessions["markets"][0])

    def test_worker_template_binds_the_supplied_projection_snapshot(self):
        summary = {
            "projection_id": "worker-research-projection:v2:" + "1" * 64,
            "items": [],
            "adoption_required_record_ids": ["worker-rec-current"],
        }
        template = build_next_candidate_template([], research_inbox=summary, profile_root=None)
        self.assertEqual(
            template["worker_research_projection_id"],
            summary["projection_id"],
        )
        self.assertEqual(
            [row["worker_record_id"] for row in template["worker_research_dispositions"]],
            ["worker-rec-current"],
        )

    # -- decision repetition --------------------------------------------

    def test_prior_finalized_cycle_id_is_the_last_finalized_not_refused(self):
        records = (
            _finalized_cycle_records(
                "cycle-old-finalized", completed_at="2026-09-20T01:00:00Z",
            )
            + _finalized_cycle_records(
                "cycle-latest-finalized",
                completed_at="2026-09-21T01:00:00Z",
            )
        )
        template = build_next_candidate_template(
            records, research_inbox=None, profile_root=None,
        )
        hint = template["decision_repetition"]
        self.assertEqual(
            hint["prior_finalized_cycle_id"], "cycle-latest-finalized",
        )

    def test_filled_repetition_review_prior_cycle_id_matches_validator(self):
        records = (
            _finalized_cycle_records(
                "cycle-old-finalized", completed_at="2026-09-20T01:00:00Z",
            )
            + _finalized_cycle_records(
                "cycle-latest-finalized",
                completed_at="2026-09-21T01:00:00Z",
                status="wait",
            )
        )
        template = build_next_candidate_template(
            records, research_inbox=None, profile_root=None,
        )
        prior_cycle_id = template["decision_repetition"][
            "prior_finalized_cycle_id"
        ]

        def review_errors(cycle_id: str) -> list[str]:
            data = {
                "cycle_id": "cycle-current",
                "decision": {
                    "status": "wait",
                    "repetition_review": {
                        "prior_cycle_id": cycle_id,
                        "disposition": "deliberate_wait",
                        "evidence_delta": [],
                        "unresolved_question_ids": [],
                        "rationale": "Nothing material has changed yet.",
                    },
                },
            }
            return validate_decision_repetition_review(
                data, records=records, required=True,
            )

        mismatch_errors = review_errors("cycle-old-finalized")
        self.assertTrue(
            any(
                code.startswith("decision_repetition_prior_cycle_mismatch")
                for code in mismatch_errors
            ),
            mismatch_errors,
        )
        matching_errors = review_errors(prior_cycle_id)
        self.assertFalse(
            any(
                code.startswith("decision_repetition_prior_cycle_mismatch")
                for code in matching_errors
            ),
            matching_errors,
        )

    def test_template_instructions_require_agenda_coverage(self):
        template = build_next_candidate_template(
            [], research_inbox=None, profile_root=self.profile_root,
        )
        instructions = template["instructions"]
        self.assertIn(
            "Every committed question pair must be represented",
            instructions,
        )
        self.assertIn(
            "every open question must be considered",
            instructions,
        )
        self.assertIn(
            "candidate_id has matching specialist research and stage_outputs",
            instructions,
        )
        self.assertIn(
            "research_agenda_requirements",
            instructions,
        )

    def test_research_agenda_requirements_list_covers_all_committed_and_open_pairs(self):
        records = [
            _opportunity_event(
                record_id="opportunity-event:1",
                cycle_id="cycle-a",
                opportunity_id="opportunity-one",
                to_state="watch",
                observed_at="2026-09-21T10:00:00Z",
            ),
        ]
        template = build_next_candidate_template(
            records,
            research_inbox=None,
            profile_root=self.profile_root,
        )
        requirements = template["research_agenda_requirements"]
        pairs = {
            (
                row["opportunity_id"],
                row["target_missing_information_id"],
            )
            for row in requirements
        }
        self.assertIn(("opportunity-one", "q1"), pairs)
        self.assertEqual(
            len(pairs),
            len(requirements),
        )

    def test_committed_question_ids_surfaced_for_next_cycle(self):
        records = [
            _opportunity_event(
                record_id="opportunity-event:1",
                cycle_id="cycle-a",
                opportunity_id="opportunity-one",
                to_state="watch",
                observed_at="2026-09-21T10:00:00Z",
            ),
        ]
        template = build_next_candidate_template(
            records, research_inbox=None, profile_root=None,
        )
        # The requirements name each pair once and mark the committed ones;
        # the hint names the open questions by id (DQ10, FEEDBACK size).
        self.assertIn(
            {"opportunity_id": "opportunity-one",
             "target_missing_information_id": "q1", "committed": True},
            template["research_agenda_requirements"],
        )
        repetition = template["decision_repetition"]
        self.assertNotIn("committed_questions", repetition)
        self.assertEqual(repetition["open_questions"], ["q1"])
        self.assertIn("committed true", repetition["note"])
        # With no requirements the hint keeps the pairs.
        retired = build_next_candidate_template(
            records, research_inbox=None, profile_root=None,
            research_agenda_retired=True,
        )
        self.assertIn(
            {"opportunity_id": "opportunity-one", "question_id": "q1"},
            retired["decision_repetition"]["committed_questions"],
        )
        self.assertIn(
            {"opportunity_id": "opportunity-one", "question_id": "q1"},
            retired["decision_repetition"]["open_questions"],
        )

    # -- DQ10, host FEEDBACK size (2026-10-30) ---------------------------------

    def test_the_template_rows_list_the_open_research_state_rows(self):
        rows = [{"id": "a", "question": "qa", "status": "resolved"},
                {"id": "b", "question": "qb", "status": "open"},
                {"id": "c", "question": "qc", "status": "resolved"}]

        def ids(rows, **kwargs):
            shown, truncated = _stable_state_rows(
                rows, text_field="question", limit=4, **kwargs)
            return [row["id"] for row in shown], truncated

        # The builder carries a closed row forward when the host omits it.
        self.assertEqual(ids(rows), (["b"], 0))
        # The committed next question shows whatever its status.
        self.assertEqual(ids(rows, keep_id="a"), (["a", "b"], 0))
        # With none open all show: a retired trigger may need reactivating.
        closed = [{**row, "status": "retired"} for row in rows]
        self.assertEqual(ids(closed), (["a", "b", "c"], 0))
        # The limit counts the rows that show.
        many = [{"id": f"o{i}", "question": "q", "status": "open"}
                for i in range(6)]
        self.assertEqual(ids([*rows, *many]), (["b", "o0", "o1", "o2"], 3))

    def test_a_closed_row_stays_out_of_the_revisit_row_but_not_the_ledger(self):
        records = [_opportunity_event(
            record_id="opportunity-event:1", cycle_id="cycle-a",
            opportunity_id="opportunity-one", to_state="watch",
            observed_at="2026-09-21T10:00:00Z")]
        template = build_next_candidate_template(
            records, research_inbox=None, profile_root=None)
        state = template["opportunity_updates"][0]["research_state"]
        self.assertEqual(
            [row["id"] for row in state["missing_information"]], ["q1"])
        self.assertEqual(state["next_question_id"], "q1")

    def test_the_work_template_names_the_blocks_it_shares(self):
        records = [_opportunity_event(
            record_id="opportunity-event:1", cycle_id="cycle-a",
            opportunity_id="opportunity-one", to_state="watch",
            observed_at="2026-09-21T10:00:00Z")]
        template = build_next_work_template(
            records, profile_root=self.profile_root)
        # copyScheduleContext and buildMarketSessions read the candidate
        # template's; the work template says so instead of repeating them.
        self.assertEqual(template["schedule_context"],
                         "as next_candidate_template.schedule_context")
        self.assertEqual(template["market_sessions"],
                         "as next_candidate_template.market_sessions")
        full = build_next_candidate_template(
            records, research_inbox=None, profile_root=self.profile_root)
        self.assertIsInstance(full["schedule_context"], dict)
        self.assertIsNone(build_next_work_template(records)["schedule_context"])

    # -- determinism / size -------------------------------------------------

    def test_build_is_deterministic_across_calls(self):
        records = [
            _opportunity_event(
                record_id="opportunity-event:1",
                cycle_id="cycle-a",
                opportunity_id="opportunity-one",
                to_state="watch",
                observed_at="2026-09-21T10:00:00Z",
            ),
        ] + _finalized_cycle_records("cycle-old-finalized")
        research_inbox = {
            "projection_id": "worker-research-projection:v1:" + "0" * 64,
            "adoption_required_record_ids": ["worker-rec-1"],
        }
        first = build_next_candidate_template(
            records,
            research_inbox=research_inbox,
            profile_root=self.profile_root,
        )
        second = build_next_candidate_template(
            records,
            research_inbox=research_inbox,
            profile_root=self.profile_root,
        )
        self.assertEqual(
            json.dumps(first, sort_keys=True),
            json.dumps(second, sort_keys=True),
        )

    def test_full_template_declares_the_ibkr_source_literal(self):
        # qwkroll5 (2026-10-27) wrote a run description into source and was
        # refused with source_must_be_ibkr; the template now carries it.
        template = build_next_candidate_template([])
        self.assertEqual(template["source"], "ibkr")

    def test_delta_agenda_template_keeps_ledger_without_repeating_every_pair(self):
        records = [
            _opportunity_event(
                record_id=f"opportunity-event:{i}", cycle_id="cycle-a",
                opportunity_id=f"opportunity-{i}", to_state="watch",
                observed_at="2026-09-21T10:00:00Z",
            ) for i in range(20)
        ]
        old = build_next_candidate_template(records)
        compact = build_next_candidate_template(
            records, candidate_agenda_delta=True,
        )
        self.assertTrue(old["research_agenda_requirements"])
        self.assertNotIn("research_agenda_requirements", compact)
        self.assertEqual(old["opportunity_updates"], compact["opportunity_updates"])
        # Without requirements the hint keeps every pair.
        self.assertIn("committed_questions", compact["decision_repetition"])
        self.assertNotIn("committed_questions", old["decision_repetition"])
        self.assertNotIn("Every committed question pair", compact["instructions"])
        self.assertIn("only work and alternatives", compact["instructions"])
        self.assertIn("exact opportunity_id", compact["instructions"])
        retired = build_next_candidate_template(
            records, candidate_agenda_delta=True, research_agenda_retired=True,
        )
        self.assertIn("Omit research_agenda", retired["instructions"])
        self.assertNotIn("A present research_agenda", retired["instructions"])

    def test_template_stays_within_size_budget(self):
        records = [
            _opportunity_event(
                record_id=f"opportunity-event:{index}",
                cycle_id="cycle-a",
                opportunity_id=f"opportunity-{index}",
                to_state="watch",
                observed_at="2026-09-21T10:00:00Z",
            )
            for index in range(20)
        ] + _finalized_cycle_records("cycle-old-finalized")
        research_inbox = {
            "projection_id": "worker-research-projection:v1:" + "0" * 64,
            "adoption_required_record_ids": [
                f"worker-rec-{index}" for index in range(30)
            ],
        }
        template = build_next_candidate_template(
            records,
            research_inbox=research_inbox,
            profile_root=self.profile_root,
        )
        serialized = json.dumps(template)
        # R8 (#416): 15,500 (was 15,000) for the duty-run agenda candidate
        # moved here from host-task.md while the agenda is required; the
        # host's FEEDBACK as a whole shrank to about a third.
        self.assertLess(
            len(serialized.encode("utf-8")), 15_500, len(serialized),
        )


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
