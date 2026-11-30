"""Tests for warn-and-continue admission (runtime/admission_policy.py).

Operator decision (2026-10-13): this is our own system; only INTEGRITY
violations refuse a cycle, everything else research-quality/governance
is warned and the cycle still completes. These tests cover classification,
per-section quarantine, the validate->quarantine fixpoint, and that genuine
INTEGRITY codes are unaffected.
"""
import unittest

from .admission_policy import (
    AdmissionResult,
    admit_with_quarantine,
    classify_error,
    normalize_opportunity_research_state_shape,
    partition_quality,
    quarantine_quality_errors,
)


class ClassifyErrorTests(unittest.TestCase):
    def test_quality_codes_warn(self):
        for code in (
            "opportunity_revisit_invalid:2:not_object",
            "goal_creation_invalid:0:open_goal_exists",
            "adversarial_dispute_invalid:1:fields",
            "decision_repetition_review_not_object",
            "worker_research_test_required:primary",
            "forecast_assessment_invalid:not_object",
            "market_scout_candidate_invalid:0:instrument",
            "research_allocation_candidate_invalid:0:allocation_factors",
            # Best-effort since the 2026-10-14 strict-core decision.
            "missing_research",
            "tool_provenance_invalid:0:0:provenance_missing",
            "research_without_tool_calls:q",
            "market_scout_tool_call_invalid:0:result",
            "cognitive_stage_evidence_status_invalid:decision:done",
            "decision_change_condition_fields:0",
            "market_session_status_invalid:0",
            "a_future_code_nobody_classified:1",
        ):
            with self.subTest(code=code):
                self.assertEqual(classify_error(code), "quality")

    def test_integrity_codes_still_refuse(self):
        # Named explicitly in the operator's acceptance list: these stay
        # INTEGRITY no matter what -- fabricated/missing evidence and
        # account authority are never "research quality".
        for code in (
            "evidence_projection_missing:portfolio",
            "evidence_producer_missing:ibkr",
            "evidence_call_invalid:0:0:missing_tool",
            "schedule_context_required",
            "account_attestation_invalid:missing",
            "semantic_candidate_invalid:foo|/bar|detail",
            "input_artifact_hash_mismatch",
            "learning_disposition_invalid:portfolio",
            "decision_status_not_allowed:maybe",
            "missing_decision",
            "retry_lineage_reference_missing:x",
            "order_instructions_required",
            "instruction_reconciliation_invalid:0",
            "opportunity_update_payload_mismatch:y",
        ):
            with self.subTest(code=code):
                self.assertEqual(classify_error(code), "integrity")

    def test_partition_quality_splits_mixed_list(self):
        errors = [
            "goal_creation_invalid:0:open_goal_exists",
            "schedule_context_required",
            "opportunity_revisit_invalid:1:not_object",
        ]
        integrity, quality = partition_quality(errors)
        self.assertEqual(integrity, ["schedule_context_required"])
        self.assertEqual(
            quality,
            [
                "goal_creation_invalid:0:open_goal_exists",
                "opportunity_revisit_invalid:1:not_object",
            ],
        )


class QuarantineQualityErrorsTests(unittest.TestCase):
    def test_drops_opportunity_update_row(self):
        data = {"opportunity_updates": [{"opportunity_id": "op-1"}, {"opportunity_id": "op-2"}]}
        mutated, actions = quarantine_quality_errors(
            data, ["opportunity_state_mismatch:1:op-2:open!=new"],
        )
        self.assertEqual(
            mutated["opportunity_updates"],
            [{"opportunity_id": "op-1"}],
        )
        self.assertEqual(actions[0]["action"], "dropped:opportunity_updates[1]")
        # data itself must never be mutated.
        self.assertEqual(len(data["opportunity_updates"]), 2)

    def test_drops_goal_observation_row(self):
        data = {"goal_observations": [{"mode": "create"}, {"mode": "progress"}]}
        mutated, actions = quarantine_quality_errors(
            data, ["goal_progress_invalid:1:multiple_progress"],
        )
        self.assertEqual(mutated["goal_observations"], [{"mode": "create"}])
        self.assertEqual(actions[0]["action"], "dropped:goal_observations[1]")

    def test_miss_scoring_warnings_keep_the_rows_they_reclassify(self):
        # N10: persistence scores these rows as misses, so admission must
        # keep them; the generic "forecast_" family handler would otherwise
        # remove every forecast registration.
        data = {
            "goal_observations": [{"mode": "close"}],
            "forecast_registrations": [{"forecast_id": "f-1"}],
            "forecast_outcomes": [{"forecast_id": "f-1"}],
        }
        errors = [
            "goal_invalidation_after_deadline:0:goal-one",
            "forecast_adverse_invalidation_declined:0:f-1",
        ]
        self.assertEqual(partition_quality(errors), ([], sorted(errors)))
        mutated, actions = quarantine_quality_errors(data, errors)
        self.assertEqual(mutated, data)
        self.assertEqual(
            [action["action"] for action in actions],
            ["warned_only", "warned_only"],
        )

    def test_drops_adversarial_dispute_row(self):
        data = {"adversarial_disputes": [{"dispute_id": "d1"}]}
        mutated, actions = quarantine_quality_errors(
            data, ["adversarial_dispute_invalid:0:fields"],
        )
        self.assertEqual(mutated["adversarial_disputes"], [])
        self.assertEqual(actions[0]["action"], "dropped:adversarial_disputes[0]")

    def test_drops_decision_forecast_assessment_field(self):
        data = {"decision": {"forecast_assessment": {"status": "bad"}, "status": "wait"}}
        mutated, actions = quarantine_quality_errors(
            data, ["forecast_assessment_invalid:not_object"],
        )
        self.assertNotIn("forecast_assessment", mutated["decision"])
        self.assertEqual(mutated["decision"]["status"], "wait")
        self.assertEqual(
            actions[0]["action"], "dropped:decision.forecast_assessment",
        )

    def test_drops_decision_repetition_review_for_any_family_member(self):
        data = {"decision": {"repetition_review": {"disposition": "bad"}}}
        mutated, actions = quarantine_quality_errors(
            data, ["decision_repetition_disposition_invalid:bad"],
        )
        self.assertNotIn("repetition_review", mutated["decision"])
        self.assertEqual(
            actions[0]["action"], "dropped:decision.repetition_review",
        )

    def test_deselects_agenda_candidate_without_dropping_it(self):
        data = {
            "cognitive_stages": [{
                "stage_id": "research_director",
                "output": {"research_agenda": {"candidates": [
                    {"candidate_id": "c1", "selected": True},
                    {"candidate_id": "c2", "selected": True},
                ]}},
            }],
        }
        mutated, actions = quarantine_quality_errors(
            data, ["opportunity_agenda_link_invalid:0:unknown:op-9"],
        )
        candidates = (
            mutated["cognitive_stages"][0]["output"]["research_agenda"]
            ["candidates"]
        )
        self.assertEqual(len(candidates), 2)
        self.assertFalse(candidates[0]["selected"])
        self.assertTrue(candidates[1]["selected"])
        self.assertEqual(
            actions[0]["action"],
            "dropped:research_agenda.candidates[0].selected=False",
        )

    def test_absent_only_code_is_warned_without_an_action(self):
        data = {"opportunity_updates": [{"opportunity_id": "op-1"}]}
        _mutated, actions = quarantine_quality_errors(
            data, ["opportunity_revisit_required:0:op-1"],
        )
        self.assertEqual(actions[0]["action"], "warned_only")

    def test_unrecognized_index_is_warned_without_crashing(self):
        data = {"opportunity_updates": [{"opportunity_id": "op-1"}]}
        _mutated, actions = quarantine_quality_errors(
            data, ["opportunity_state_mismatch:99:missing"],
        )
        self.assertEqual(actions[0]["action"], "warned_only")


class AdmitWithQuarantineTests(unittest.TestCase):
    def test_fixpoint_quarantines_then_admits(self):
        data = {"opportunity_updates": [{"opportunity_id": "bad"}]}

        def validate(candidate):
            if candidate.get("opportunity_updates"):
                return ["opportunity_revisit_invalid:0:not_object"]
            return []

        result = admit_with_quarantine(data, data, validate=validate)
        self.assertIsInstance(result, AdmissionResult)
        self.assertFalse(result.refused)
        self.assertEqual(result.data["opportunity_updates"], [])
        self.assertEqual(result.persisted_data["opportunity_updates"], [])
        self.assertEqual(
            result.quality_warnings, ["opportunity_revisit_invalid:0:not_object"],
        )
        self.assertEqual(
            result.quarantine_actions[0]["action"],
            "dropped:opportunity_updates[0]",
        )

    def test_integrity_error_refuses_without_quarantining(self):
        data = {"opportunity_updates": [{"opportunity_id": "bad"}]}

        def validate(_candidate):
            return [
                "opportunity_revisit_invalid:0:not_object",
                "schedule_context_required",
            ]

        result = admit_with_quarantine(data, data, validate=validate)
        self.assertTrue(result.refused)
        self.assertEqual(result.integrity_errors, ["schedule_context_required"])
        # Nothing was quarantined: an INTEGRITY error on the first pass
        # refuses immediately, exactly like the pre-existing behaviour.
        self.assertEqual(result.quarantine_actions, [])
        self.assertEqual(
            result.data["opportunity_updates"], [{"opportunity_id": "bad"}],
        )

    def test_warn_only_errors_stop_the_loop_after_one_round(self):
        calls = []

        def validate(_candidate):
            calls.append(1)
            return ["worker_research_test_required:primary"]

        result = admit_with_quarantine({}, {}, validate=validate)
        self.assertFalse(result.refused)
        self.assertEqual(
            result.quality_warnings, ["worker_research_test_required:primary"],
        )
        # One validate call, one quarantine round (nothing to drop), then
        # stop -- not all max_iterations rounds.
        self.assertEqual(len(calls), 1)

    def test_persisted_data_mirrors_hydrated_quarantine(self):
        hydrated = {"goal_observations": [{"mode": "create"}]}
        persisted = {"goal_observations": [{"mode": "create"}]}

        def validate(candidate):
            if candidate.get("goal_observations"):
                return ["goal_creation_invalid:0:open_goal_exists"]
            return []

        result = admit_with_quarantine(
            hydrated, persisted, validate=validate,
        )
        self.assertFalse(result.refused)
        self.assertEqual(result.data["goal_observations"], [])
        self.assertEqual(result.persisted_data["goal_observations"], [])


if __name__ == "__main__":
    unittest.main()


class QuarantineIndexStabilityTests(unittest.TestCase):
    """Real qkvq1 shape: three revisit errors at opportunity_updates 0, 1, 3.
    Each must drop the row it names, not a row shifted by an earlier drop."""

    def test_multiple_drops_in_one_list_hit_the_named_rows(self):
        from .admission_policy import quarantine_quality_errors
        data = {"opportunity_updates": [
            {"id": "row0"}, {"id": "row1"}, {"id": "row2"},
            {"id": "row3"}, {"id": "row4"},
        ]}
        errors = [
            "opportunity_revisit_repeated_no_information:0",
            "opportunity_revisit_repeated_no_information:1",
            "opportunity_revisit_repeated_no_information:3",
        ]
        mutated, actions = quarantine_quality_errors(data, errors)
        self.assertEqual(
            [row["id"] for row in mutated["opportunity_updates"]],
            ["row2", "row4"],
        )
        self.assertEqual(len(data["opportunity_updates"]), 5)
        self.assertTrue(all(a["action"].startswith("dropped:") for a in actions))

    def test_two_errors_on_the_same_row_drop_it_once(self):
        from .admission_policy import quarantine_quality_errors
        data = {"opportunity_updates": [{"id": "a"}, {"id": "b"}]}
        mutated, _ = quarantine_quality_errors(data, [
            "opportunity_revisit_invalid:0:x",
            "opportunity_revisit_repeated_no_information:0",
        ])
        self.assertEqual([r["id"] for r in mutated["opportunity_updates"]], ["b"])


class MarketSessionAndPersisterPolicyTests(unittest.TestCase):
    def test_market_session_evidence_errors_warn_account_evidence_refuses(self):
        from .admission_policy import partition_with_quality
        data = {"evidence_calls": [
            {"producer": "portfolio", "call": {"tool_call_id": "p"}},
            {"producer": "market_sessions", "call": {"tool_call_id": "m"}},
        ]}
        integrity, quality, _ = partition_with_quality(data, [
            "evidence_call_invalid:1:provenance:source_ref_0_not_object",
            "evidence_call_invalid:0:projection",
            "market_session_local_time_invalid:0",
            "evidence_projection_missing:market_sessions:/market_sessions/markets/0/is_open",
            "evidence_projection_missing:portfolio:/snapshot/positions",
        ])
        self.assertEqual(integrity, [
            "evidence_call_invalid:0:projection",
            "evidence_projection_missing:portfolio:/snapshot/positions",
        ])
        self.assertEqual(len(quality), 3)

    def test_market_session_row_quarantine_unlinks_its_call_id(self):
        from .admission_policy import quarantine_quality_errors
        data = {
            "evidence_calls": [
                {"producer": "portfolio", "call": {"tool_call_id": "p"}},
                {"producer": "market_sessions", "call": {"tool_call_id": "m"}},
            ],
            "market_sessions": {"markets": [
                {"region": "EU", "evidence_tool_call_ids": ["m", "other"]},
            ]},
        }
        mutated, _ = quarantine_quality_errors(
            data, ["evidence_call_invalid:1:projection"],
        )
        self.assertEqual(
            [row["producer"] for row in mutated["evidence_calls"]], ["portfolio"],
        )
        self.assertEqual(
            mutated["market_sessions"]["markets"][0]["evidence_tool_call_ids"],
            ["other"],
        )

    def test_integrity_only_keeps_integrity_errors(self):
        from .admission_policy import integrity_only
        self.assertEqual(integrity_only([
            "opportunity_agenda_revisit_required:2:x",
            "opportunity_update_payload_mismatch:y",
        ]), ["opportunity_update_payload_mismatch:y"])


class Asmlq3QualityTests(unittest.TestCase):
    """Real refusals asmlq3 / asmlq3-repair1 (2026-10-14)."""

    def test_opportunity_update_missing_field_drops_row(self):
        data = {"opportunity_updates": [{"opportunity_id": "a"},
                                        {"opportunity_id": "b"}]}

        mutated, actions = quarantine_quality_errors(
            data, ["opportunity_update_field_required:1:thesis"],
        )

        self.assertEqual(classify_error(
            "opportunity_update_field_required:1:thesis"), "quality")
        self.assertEqual(mutated["opportunity_updates"],
                         [{"opportunity_id": "a"}])
        self.assertEqual(actions[0]["action"],
                         "dropped:opportunity_updates[1]")

    def test_decision_stage_review_synced_from_decision(self):
        review = {"prior_cycle_id": "cycle-x", "disposition": "unchanged"}
        data = {
            "decision": {"repetition_review": review},
            "cognitive_stages": [{
                "stage_id": "decision",
                "output": {"repetition_review": {"prior_cycle_id": "stale"}},
            }],
        }

        mutated, _actions = quarantine_quality_errors(
            data, ["decision_stage_repetition_review_mismatch"],
        )

        self.assertEqual(
            mutated["cognitive_stages"][0]["output"]["repetition_review"],
            review,
        )


class OpportunityResearchStateRowQuarantineTests(unittest.TestCase):
    """#416: a bad missing_information/uncertainties/review_triggers ROW
    must be quarantined on its own, keeping the rest of the opportunity
    update, instead of dropping the whole update as before -- but only
    for a cycle effective after the cutover; a historical, pre-cutover
    cycle must still be admitted exactly as before so idempotent
    re-admission of already-persisted history never recomputes a
    different payload (#416 production-history regression)."""

    POST_CUTOVER_AS_OF = "2026-10-26T12:00:00Z"
    PRE_CUTOVER_AS_OF = "2026-10-25T12:00:00Z"

    def _tln_like_update(self):
        # Shape mirrors the real TLN archived source (#416): row 0 is
        # complete, row 1 is a brand-new item the host never supplied
        # why_it_matters for (no prior ledger row to derive it from).
        return {
            "opportunity_id": "opportunity-tln",
            "research_state": {
                "missing_information": [
                    {
                        "id": "tln-economics",
                        "question": "Q1?",
                        "why_it_matters": "Because it matters.",
                        "status": "open",
                    },
                    {
                        "id": "tln-revised-filing",
                        "question": "Q2?",
                        "status": "open",
                    },
                ],
                "uncertainties": [
                    {"id": "u1", "description": "d1", "status": "open"},
                ],
                "review_triggers": [
                    {"id": "t1", "condition": "c1", "status": "active"},
                ],
                "next_question_id": "tln-revised-filing",
            },
        }

    def test_bad_row_is_dropped_without_losing_the_update(self):
        data = {
            "as_of": self.POST_CUTOVER_AS_OF,
            "opportunity_updates": [self._tln_like_update()],
        }
        mutated, actions = quarantine_quality_errors(data, [
            "opportunity_research_state_invalid:0:missing_information:1:fields",
            "opportunity_research_state_invalid:0:missing_information:1:why_it_matters",
        ])
        updates = mutated["opportunity_updates"]
        self.assertEqual(len(updates), 1)
        missing = updates[0]["research_state"]["missing_information"]
        self.assertEqual([row["id"] for row in missing], ["tln-economics"])
        # The other sections are untouched.
        self.assertEqual(
            len(updates[0]["research_state"]["uncertainties"]), 1,
        )
        self.assertEqual(
            len(updates[0]["research_state"]["review_triggers"]), 1,
        )
        self.assertTrue(all(
            a["action"].startswith(
                "dropped:opportunity_updates[0].research_state."
                "missing_information[1]"
            )
            for a in actions
        ))
        # data itself is never mutated.
        self.assertEqual(
            len(data["opportunity_updates"][0]["research_state"][
                "missing_information"
            ]),
            2,
        )

    def test_pre_cutover_input_keeps_dropping_the_whole_update(self):
        # #416 regression: re-admitting an already-persisted historical
        # cycle must recompute the exact same (whole-update-drop) payload
        # it always has, or every pass re-checking idempotency trips
        # *_payload_mismatch across the backlog.
        data = {
            "as_of": self.PRE_CUTOVER_AS_OF,
            "opportunity_updates": [self._tln_like_update()],
        }
        mutated, actions = quarantine_quality_errors(data, [
            "opportunity_research_state_invalid:0:missing_information:1:fields",
            "opportunity_research_state_invalid:0:missing_information:1:why_it_matters",
        ])
        self.assertEqual(mutated["opportunity_updates"], [])
        self.assertTrue(all(
            a["action"] == "dropped:opportunity_updates[0]" for a in actions
        ))

    def test_missing_as_of_is_treated_as_pre_cutover(self):
        # No as_of/snapshot.as_of at all (e.g. a minimal/legacy fixture)
        # must not be read as "post-cutover by default" -- unknown stays
        # on the old, safe side of the gate.
        data = {"opportunity_updates": [self._tln_like_update()]}
        mutated, actions = quarantine_quality_errors(data, [
            "opportunity_research_state_invalid:0:missing_information:1:why_it_matters",
        ])
        self.assertEqual(mutated["opportunity_updates"], [])
        self.assertEqual(actions[0]["action"], "dropped:opportunity_updates[0]")

    def test_dropping_the_current_next_question_id_row_retargets_it(self):
        data = {
            "as_of": self.POST_CUTOVER_AS_OF,
            "opportunity_updates": [self._tln_like_update()],
        }
        mutated, _ = quarantine_quality_errors(data, [
            "opportunity_research_state_invalid:0:missing_information:1:why_it_matters",
        ])
        research_state = mutated["opportunity_updates"][0]["research_state"]
        # next_question_id named the row that just got dropped; it must
        # retarget to the remaining open row rather than dangle into a
        # fresh, unfixable next_question_id error next pass.
        self.assertEqual(research_state["next_question_id"], "tln-economics")

    def test_next_question_id_retargets_even_without_a_row_drop(self):
        # The dispatch-only form of the same error: next_question_id
        # itself is reported invalid (e.g. a previous pass already
        # dropped its row), with no row index in this error's own parts.
        data = {
            "as_of": self.POST_CUTOVER_AS_OF,
            "opportunity_updates": [self._tln_like_update()],
        }
        data["opportunity_updates"][0]["research_state"][
            "missing_information"
        ].pop(1)
        mutated, actions = quarantine_quality_errors(data, [
            "opportunity_research_state_invalid:0:next_question_id",
        ])
        research_state = mutated["opportunity_updates"][0]["research_state"]
        self.assertEqual(research_state["next_question_id"], "tln-economics")
        self.assertEqual(
            actions[0]["action"],
            "dropped:opportunity_updates[0].research_state."
            "next_question_id=tln-economics",
        )

    def test_no_open_item_falls_back_to_dropping_the_whole_update(self):
        # Nothing left open to retarget to -- an update-level problem, not
        # a row-level one, so the previous whole-update drop still applies.
        data = {
            "as_of": self.POST_CUTOVER_AS_OF,
            "opportunity_updates": [{"opportunity_id": "x"}],
        }
        mutated, actions = quarantine_quality_errors(data, [
            "opportunity_research_state_invalid:0:missing_information:no_open_item",
        ])
        self.assertEqual(mutated["opportunity_updates"], [])
        self.assertEqual(actions[0]["action"], "dropped:opportunity_updates[0]")

    def test_research_state_level_shape_error_falls_back_to_whole_update(self):
        # research_state itself (not one of its rows) is malformed: there
        # is no single row to quarantine, so the fallback still applies.
        data = {
            "as_of": self.POST_CUTOVER_AS_OF,
            "opportunity_updates": [
                {"opportunity_id": "x", "research_state": "not-an-object"},
            ],
        }
        mutated, actions = quarantine_quality_errors(data, [
            "opportunity_research_state_invalid:0:not_object",
        ])
        self.assertEqual(mutated["opportunity_updates"], [])
        self.assertEqual(actions[0]["action"], "dropped:opportunity_updates[0]")

    def test_fixpoint_admits_the_tln_shape_and_reports_it_retained(self):
        data = {
            "as_of": self.POST_CUTOVER_AS_OF,
            "opportunity_updates": [self._tln_like_update()],
        }
        calls = []

        def validate(candidate):
            calls.append(1)
            update = (candidate.get("opportunity_updates") or [None])[0]
            missing = (
                (update or {}).get("research_state", {})
                .get("missing_information") or []
            )
            if len(missing) > 1 and set(missing[1]) != {
                "id", "question", "why_it_matters", "status",
            }:
                return [
                    "opportunity_research_state_invalid:"
                    "0:missing_information:1:fields",
                    "opportunity_research_state_invalid:"
                    "0:missing_information:1:why_it_matters",
                ]
            return []

        result = admit_with_quarantine(data, data, validate=validate)
        self.assertFalse(result.refused)
        self.assertEqual(len(result.data["opportunity_updates"]), 1)
        self.assertEqual(
            result.retained,
            {"opportunity_updates": {"intended": 1, "retained": 1}},
        )

    def test_whole_update_drop_is_reflected_in_retained_summary(self):
        data = {
            "as_of": self.POST_CUTOVER_AS_OF,
            "opportunity_updates": [
                {"opportunity_id": "a"}, {"opportunity_id": "b"},
            ],
        }

        def validate(candidate):
            if candidate.get("opportunity_updates"):
                return ["opportunity_revisit_invalid:1:not_object"]
            return []

        result = admit_with_quarantine(data, data, validate=validate)
        self.assertFalse(result.refused)
        self.assertEqual(
            result.retained,
            {"opportunity_updates": {"intended": 2, "retained": 1}},
        )

    def test_pre_cutover_retained_summary_is_empty(self):
        # #416 regression: a brand new receipt field is just as much a
        # payload change as the row-drop behavior when a pre-cutover
        # cycle is re-admitted for the idempotency check.
        data = {
            "as_of": self.PRE_CUTOVER_AS_OF,
            "opportunity_updates": [
                {"opportunity_id": "a"}, {"opportunity_id": "b"},
            ],
        }

        def validate(candidate):
            if candidate.get("opportunity_updates"):
                return ["opportunity_revisit_invalid:1:not_object"]
            return []

        result = admit_with_quarantine(data, data, validate=validate)
        self.assertFalse(result.refused)
        self.assertEqual(result.retained, {})


class NormalizeResearchStateShapeTests(unittest.TestCase):
    """#416: fix unambiguous research_state shape errors before validation
    -- an extra key alongside every required field, or a known status
    synonym -- without inventing content for an absent field. Gated the
    same as the row-level quarantine: a pre-cutover cycle's data must
    come back byte-identical so re-admitting historical input for the
    idempotency check never recomputes a different payload."""

    POST_CUTOVER_AS_OF = "2026-10-26T12:00:00Z"
    PRE_CUTOVER_AS_OF = "2026-10-25T12:00:00Z"

    def test_strips_extra_key_when_every_required_field_is_present(self):
        data = {
            "as_of": self.POST_CUTOVER_AS_OF,
            "opportunity_updates": [{
                "research_state": {
                    "missing_information": [{
                        "id": "m1", "question": "q", "why_it_matters": "w",
                        "status": "open", "extra_legacy_field": "junk",
                    }],
                },
            }],
        }
        normalized = normalize_opportunity_research_state_shape(data)
        row = normalized["opportunity_updates"][0]["research_state"][
            "missing_information"
        ][0]
        self.assertEqual(
            set(row), {"id", "question", "why_it_matters", "status"},
        )
        # data itself is never mutated.
        self.assertIn(
            "extra_legacy_field",
            data["opportunity_updates"][0]["research_state"][
                "missing_information"
            ][0],
        )

    def test_leaves_a_row_missing_a_required_field_untouched(self):
        # Nothing can be unambiguously invented for an absent field; this
        # stays for the row-level quarantine handler to drop.
        data = {
            "as_of": self.POST_CUTOVER_AS_OF,
            "opportunity_updates": [{
                "research_state": {
                    "missing_information": [{
                        "id": "m1", "question": "q", "status": "open",
                    }],
                },
            }],
        }
        normalized = normalize_opportunity_research_state_shape(data)
        row = normalized["opportunity_updates"][0]["research_state"][
            "missing_information"
        ][0]
        self.assertEqual(set(row), {"id", "question", "status"})

    def test_maps_known_status_synonym_to_canonical(self):
        data = {
            "as_of": self.POST_CUTOVER_AS_OF,
            "opportunity_updates": [{
                "research_state": {
                    "missing_information": [{
                        "id": "m1", "question": "q", "why_it_matters": "w",
                        "status": "Answered",
                    }],
                    "review_triggers": [{
                        "id": "t1", "condition": "c", "status": "inactive",
                    }],
                },
            }],
        }
        normalized = normalize_opportunity_research_state_shape(data)
        research_state = normalized["opportunity_updates"][0][
            "research_state"
        ]
        self.assertEqual(
            research_state["missing_information"][0]["status"], "resolved",
        )
        self.assertEqual(
            research_state["review_triggers"][0]["status"], "retired",
        )

    def test_unknown_status_and_non_opportunity_shapes_are_left_alone(self):
        data = {
            "as_of": self.POST_CUTOVER_AS_OF,
            "opportunity_updates": [{
                "research_state": {
                    "missing_information": [{
                        "id": "m1", "question": "q", "why_it_matters": "w",
                        "status": "open",
                    }],
                },
            }],
            "decision": {"status": "wait"},
        }
        normalized = normalize_opportunity_research_state_shape(data)
        self.assertEqual(normalized["decision"], {"status": "wait"})
        self.assertEqual(
            normalized["opportunity_updates"][0]["research_state"][
                "missing_information"
            ][0]["status"],
            "open",
        )

    def test_pre_cutover_input_is_returned_unchanged(self):
        # #416 production-history regression: a historical cycle re-
        # admitted for the idempotency check must get back exactly the
        # value it always has, extra key and status synonym untouched,
        # or its already-persisted records recompute a different payload.
        data = {
            "as_of": self.PRE_CUTOVER_AS_OF,
            "opportunity_updates": [{
                "research_state": {
                    "missing_information": [{
                        "id": "m1", "question": "q", "why_it_matters": "w",
                        "status": "Answered", "extra_legacy_field": "junk",
                    }],
                },
            }],
        }
        normalized = normalize_opportunity_research_state_shape(data)
        self.assertEqual(
            normalized["opportunity_updates"],
            data["opportunity_updates"],
        )



class HostWorkDanglingEvidenceTests(unittest.TestCase):
    """#416: one dangling host_work.evidence ref no longer refuses a focused
    run effective after HOST_WORK_DANGLING_EVIDENCE_EFFECTIVE_AT, as long as
    another ref still resolves. Shape mirrors the real refused candidate
    cycle-20261026T215827Z-syn12."""

    POST_CUTOVER_AS_OF = "2026-10-28T12:00:00Z"
    PRE_CUTOVER_AS_OF = "2026-10-26T21:59:29Z"

    def data(self, evidence, *, as_of=None):
        return {
            "host_input_schema_version": 5,
            "cycle_id": "cycle-dailyriskdigest",
            "as_of": as_of or self.POST_CUTOVER_AS_OF,
            "findings": [
                {"id": "daily-risk-digest-followup"},
                {"id": "meta-capital-raise"},
                {"id": "short-put-assignment-status"},
            ],
            "host_work": {
                "schema_version": 1,
                "work_id": "daily-risk-digest",
                "focus": "Daily risk digest follow-up.",
                "question": "Did anything change portfolio risk?",
                "status": "completed",
                "result": "No account change; one new financing headline.",
                "next_step": None,
                "evidence": list(evidence),
                "blockers": [],
                "resumes_cycle_id": None,
            },
        }

    def admit(self, data):
        from .host_work import validate_host_work

        return admit_with_quarantine(
            data, data, validate=lambda value: validate_host_work(value),
        )

    def test_dangling_ref_is_dropped_when_another_ref_resolves(self):
        data = self.data([
            "finding:daily-risk-digest-followup",
            "finding:meta-ai-capital-raise",
            "finding:short-put-assignment-status",
        ])
        result = self.admit(data)
        self.assertFalse(result.refused, result.integrity_errors)
        self.assertEqual(result.data["host_work"]["evidence"], [
            "finding:daily-risk-digest-followup",
            "finding:short-put-assignment-status",
        ])
        self.assertEqual(result.persisted_data["host_work"]["evidence"],
                         result.data["host_work"]["evidence"])
        self.assertEqual(result.quality_warnings, ["host_work_evidence_invalid:1"])
        self.assertEqual(
            [row["action"] for row in result.quarantine_actions],
            ["dropped:host_work.evidence[1]"],
        )
        self.assertEqual(len(data["host_work"]["evidence"]), 3)

    def test_several_dangling_refs_drop_the_rows_they_named(self):
        result = self.admit(self.data([
            "finding:gone-a",
            "stage:portfolio",
            "",
            "finding:meta-capital-raise",
            "finding:gone-b",
        ]))
        self.assertFalse(result.refused, result.integrity_errors)
        self.assertEqual(result.data["host_work"]["evidence"], [
            "stage:portfolio", "finding:meta-capital-raise",
        ])
        self.assertEqual(
            sorted(row["action"] for row in result.quarantine_actions),
            [
                "dropped:host_work.evidence[0]",
                "dropped:host_work.evidence[2]",
                "dropped:host_work.evidence[4]",
            ],
        )

    def test_all_refs_dangling_still_refuses(self):
        data = self.data(["finding:gone-a", "finding:gone-b"])
        self.assertEqual(
            classify_error("host_work_evidence_invalid:0", data), "integrity",
        )
        result = self.admit(data)
        self.assertTrue(result.refused)
        self.assertEqual(result.integrity_errors, [
            "host_work_evidence_invalid:0", "host_work_evidence_invalid:1",
        ])
        self.assertEqual(result.quarantine_actions, [])

    def test_pre_cutover_dangling_or_empty_ref_still_refuses(self):
        for evidence, expected in (
            (
                ["finding:daily-risk-digest-followup",
                 "finding:meta-ai-capital-raise"],
                ["host_work_evidence_invalid:1"],
            ),
            (
                ["stage:portfolio", ""],
                ["host_work_evidence_invalid:1"],
            ),
        ):
            with self.subTest(evidence=evidence):
                data = self.data(evidence, as_of=self.PRE_CUTOVER_AS_OF)
                result = self.admit(data)
                self.assertTrue(result.refused)
                self.assertEqual(result.integrity_errors, expected)
                self.assertEqual(result.quarantine_actions, [])
                self.assertEqual(result.data["host_work"]["evidence"], evidence)
        no_as_of = self.data(["stage:portfolio", "finding:gone"])
        del no_as_of["as_of"]
        self.assertTrue(self.admit(no_as_of).refused)

    def test_only_the_evidence_code_relaxes(self):
        data = self.data(["stage:portfolio", "finding:gone"])
        self.assertEqual(
            classify_error("host_work_evidence_invalid:1", data), "quality",
        )
        self.assertEqual(
            classify_error("host_work_evidence_invalid:1"), "integrity",
        )
        for code in (
            "host_work_evidence_required",
            "host_work_resume_invalid",
            "host_work_status_invalid",
            "host_work_work_id_invalid",
        ):
            with self.subTest(code=code):
                self.assertEqual(classify_error(code, data), "integrity")

    def test_replaying_a_recorded_drop_on_cleaned_data_drops_nothing(self):
        cleaned = self.data([
            "finding:daily-risk-digest-followup",
            "finding:short-put-assignment-status",
        ])
        mutated, actions = quarantine_quality_errors(
            cleaned, ["host_work_evidence_invalid:1"],
        )
        self.assertEqual(mutated["host_work"]["evidence"],
                         cleaned["host_work"]["evidence"])
        self.assertEqual(actions[0]["action"], "warned_only")
