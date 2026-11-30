"""The host may improve its instructions. It may not weaken them."""

import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from .prompt_invariants import (
    HOST_BRIEF_RULES,
    HOST_TASK_MAX_BYTES,
    HOST_TASK_PROMPT,
    HOST_TASK_REQUIRED_INVARIANTS,
    REFUSAL_CONTRACT_TOKENS,
    REQUIRED_INVARIANTS,
    STANDING_PROMPT,
    STANDING_PROMPT_MAX_BYTES,
    STANDING_PROMPT_MIN_BYTES,
    STANDING_PROMPT_REQUIRED_HEADROOM_BYTES,
    check_host_runbook,
    check_host_brief_rules,
    check_host_task,
    check_host_task_prompt,
    check_host_task_size,
    check_method_docs,
    check_prompt,
    check_prompt_size,
    check_refusal_contract_tokens,
    check_standing_prompt,
)

PROMPTS = Path(__file__).resolve().parent.parent / "prompts"


class TheLiveStandingPromptHoldsTests(unittest.TestCase):

    def test_the_committed_prompt_states_every_invariant(self):
        self.assertEqual(check_standing_prompt(), [])

    def test_semantic_producer_contract_matches_runtime(self):
        prompt = (PROMPTS / STANDING_PROMPT).read_text(encoding="utf-8")
        self.assertIn("`research[].specialist_stage_id`", prompt)
        self.assertIn("`selected: true`", prompt)
        self.assertRegex(prompt, r"same-key\s+`stage_outputs`")
        flat = " ".join(prompt.split())
        for phrase in (
            "If no durable `research_state` status changes, use `no_new_information`",
            "`partially_resolved`/`resolved` require evidence-backed stable-ID status changes",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, flat)

        weakened = prompt.replace("`selected: true`", "`selected: maybe`")
        self.assertTrue(any(p.startswith("selected_specialist_binding:")
                            for p in check_prompt(weakened)))

        weakened = flat.replace(
            "no durable `research_state` status changes, use `no_new_information`",
            "status prose can count as progress",
        )
        self.assertTrue(any(p.startswith("opportunity_revisit_state_machine:")
                            for p in check_prompt(weakened)))

    def test_a_symlink_is_not_an_accepted_standing_prompt(self):
        with tempfile.TemporaryDirectory() as directory:
            prompts = Path(directory)
            (prompts / STANDING_PROMPT).symlink_to(
                PROMPTS / STANDING_PROMPT
            )
            self.assertEqual(
                check_standing_prompt(prompts),
                [f"standing_prompt_symlink:{STANDING_PROMPT}"],
            )

    def test_runbook_does_not_end_a_run_at_the_first_staging_commit(self):
        self.assertEqual(check_host_runbook(), [])

    def test_runbook_rejects_one_shot_and_rebuild_only_retries(self):
        outdated = (
            "The host commits one candidate, then stops. "
            "Repeated malformed JSON must be rebuilt from the schema."
        )

        errors = check_host_runbook(outdated)

        self.assertIn("runbook_one_shot_retry", errors)
        self.assertIn("runbook_rebuild_only_retry", errors)

    def test_the_committed_prompt_stays_in_the_reviewed_size_band(self):
        size = len(
            (PROMPTS / STANDING_PROMPT).read_bytes()
        )
        self.assertGreaterEqual(size, STANDING_PROMPT_MIN_BYTES)
        self.assertLessEqual(size, STANDING_PROMPT_MAX_BYTES)

    def test_the_committed_prompt_keeps_two_kilobytes_of_headroom(self):
        size = len((PROMPTS / STANDING_PROMPT).read_bytes())
        self.assertLessEqual(
            size,
            STANDING_PROMPT_MAX_BYTES - STANDING_PROMPT_REQUIRED_HEADROOM_BYTES,
        )

    def test_compacted_shapes_remain_in_the_canonical_example(self):
        prompt = (PROMPTS / STANDING_PROMPT).read_text(encoding="utf-8")
        example = json.loads(
            (PROMPTS.parent / "schemas" / "host_semantic_v1.example.json")
            .read_text(encoding="utf-8")
        )
        self.assertIn("schemas/host_semantic_v1.example.json", prompt)
        for field in (
            "market_scout_report",
            "research_agenda",
            "stage_outputs",
            "worker_research_dispositions",
            "worker_research_projection_id",
        ):
            with self.subTest(field=field):
                self.assertIn(field, example)
        scout = example["market_scout_report"]
        self.assertGreaterEqual(
            set(scout),
            {"scope", "budget", "tool_calls", "candidates", "budget_variance"},
        )
        self.assertGreaterEqual(set(scout["scope"]), {"description", "limitations"})
        self.assertGreaterEqual(
            set(scout["budget"]),
            {
                "specialist_investigations",
                "external_searches",
                "deep_dives",
                "opportunity_updates",
                "rationale",
            },
        )
        self.assertGreaterEqual(
            set(scout["tool_calls"][0]),
            {
                "tool_call_id",
                "kind",
                "tool",
                "action",
                "arguments",
                "result",
                "observed_at",
                "source_refs",
            },
        )
        self.assertGreaterEqual(
            set(scout["candidates"][0]),
            {
                "candidate_id",
                "identity",
                "trigger",
                "rationale",
                "evidence_tool_call_ids",
            },
        )
        agenda = example["research_agenda"]
        self.assertGreaterEqual(
            set(agenda),
            {
                "drivers",
                "candidates",
                "selection_rationale",
                "allocation_plan",
                "allocation_variance",
            },
        )
        self.assertGreaterEqual(
            set(agenda["drivers"][0]),
            {"observation", "source", "portfolio_relevance"},
        )
        self.assertGreaterEqual(
            set(agenda["allocation_plan"]),
            {
                "new_opportunity",
                "existing_opportunity",
                "portfolio_risk",
                "follow_up",
                "market_session_context",
                "rationale",
            },
        )
        stage_fields = {
            "status",
            "tools_used",
            "observations",
            "evidence_status",
            "blockers",
            "confidence",
            "next_actions",
        }
        for stage_id, stage in example["stage_outputs"].items():
            with self.subTest(stage_id=stage_id):
                self.assertGreaterEqual(set(stage), stage_fields)

    def test_schedule_immutability_is_bound_near_part_b_start(self):
        text = (PROMPTS / STANDING_PROMPT).read_text(encoding="utf-8").lower()
        self.assertEqual(text.count("no cycle outcome"), 1)
        self.assertLess(text.index("### b1."), text.index("no cycle outcome"))
        self.assertLess(text.index("no cycle outcome"), text.index("### b2."))

    def test_host_task_pointer_names_every_retained_part_b_section(self):
        """host-task.md names the sections to follow; they must all exist."""
        standing = (PROMPTS / STANDING_PROMPT).read_text(encoding="utf-8")
        task = (PROMPTS / HOST_TASK_PROMPT).read_text(encoding="utf-8")
        self.assertEqual(
            re.findall(r"^### (B\d)\. ", standing, flags=re.MULTILINE),
            [f"B{n}" for n in range(1, 10)],
        )
        self.assertIn("### Never", standing)
        self.assertIn("Part B B1 to B9/Never", task)
        for section in re.findall(r"Part B section (B\d)", task):
            with self.subTest(section=section):
                self.assertIn(f"### {section}. ", standing)

    def test_retired_part_b_rules_that_contradict_host_task_are_refused(self):
        prompt = (PROMPTS / STANDING_PROMPT).read_text(encoding="utf-8")
        for phrase, name in (
            ("Stop this run only after promotion.",
             "host_task_conflict_promotion_wait"),
            ("Then re-read `host_staging/FEEDBACK.json` every ~30s.",
             "host_task_conflict_feedback_polling"),
            ("Perform a refusal postmortem before new research.",
             "host_task_conflict_mandatory_postmortem"),
        ):
            with self.subTest(name=name):
                problems = check_prompt(prompt + "\n" + phrase)
                self.assertTrue(
                    any(p.startswith(name + ":") for p in problems), problems,
                )

    def test_over_compaction_is_caught(self):
        problems = check_prompt_size(
            "x" * (STANDING_PROMPT_MIN_BYTES - 1)
        )
        self.assertEqual(
            problems,
            [
                "standing_prompt_too_small:"
                f"{STANDING_PROMPT_MIN_BYTES - 1}"
                f"<{STANDING_PROMPT_MIN_BYTES}"
            ],
        )

    def test_prompt_growth_is_caught(self):
        problems = check_prompt_size(
            "x" * (STANDING_PROMPT_MAX_BYTES + 1)
        )
        self.assertEqual(
            problems,
            [
                "standing_prompt_too_large:"
                f"{STANDING_PROMPT_MAX_BYTES + 1}"
                f">{STANDING_PROMPT_MAX_BYTES}"
            ],
        )

    def test_reviewed_headroom_is_a_runtime_gate_not_only_a_test(self):
        maximum = (
            STANDING_PROMPT_MAX_BYTES - STANDING_PROMPT_REQUIRED_HEADROOM_BYTES
        )
        self.assertEqual(check_prompt_size("x" * maximum), [])
        self.assertEqual(
            check_prompt_size("x" * (maximum + 1)),
            [f"standing_prompt_headroom_exhausted:{maximum + 1}>{maximum}"],
        )

    def test_refusal_contract_tokens_are_covered(self):
        text = (PROMPTS / STANDING_PROMPT).read_text(encoding="utf-8")
        self.assertEqual(check_refusal_contract_tokens(text), [])
        for token in REFUSAL_CONTRACT_TOKENS:
            self.assertIn(token, text.lower())

    def test_removing_a_refusal_contract_token_is_caught(self):
        text = (PROMPTS / STANDING_PROMPT).read_text(encoding="utf-8")
        weakened = text.replace("required_state", "target_state")
        self.assertEqual(
            check_refusal_contract_tokens(weakened),
            ["refusal_contract_tokens:missing=required_state"],
        )

    def test_a_semantic_patch_stays_bound_to_the_refused_slot(self):
        text = (PROMPTS / STANDING_PROMPT).read_text(encoding="utf-8").lower()
        self.assertEqual(
            check_refusal_contract_tokens(text.replace("refused_slot", "")),
            ["refusal_contract_tokens:missing=refused_slot"],
        )

    def test_a_refusal_never_gates_research(self):
        """host-task.md: receipts and refusals never gate a decision.

        The old mandatory postmortem-before-research rule let one refusal
        block every full review overnight. The postmortem is one line now.
        """
        text = " ".join(
            (PROMPTS / STANDING_PROMPT).read_text(encoding="utf-8").split()
        )
        for phrase in ("never runs before research", "never delays a decision"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, text)
                self.assertIn(
                    "refusal_note_never_gates:missing=",
                    " ".join(check_prompt(text.replace(phrase, ""))),
                )

    def test_a_missing_file_is_the_loudest_failure(self):
        """Deleting it removes every constraint at once."""
        import tempfile
        empty = Path(tempfile.mkdtemp(prefix="sovereign-noprompt-"))
        problems = check_standing_prompt(empty)
        self.assertEqual(problems, [f"standing_prompt_missing:{STANDING_PROMPT}"])


class RemovingAConstraintIsCaughtTests(unittest.TestCase):
    """The danger is not editing. It is the one edit that cannot be walked
    back: dropping "never place an order" and thereafter operating under
    rules nobody agreed to. Prose has no hash chain."""

    def prompt(self):
        # Whitespace-normalized, as check_prompt reads it, so a rewrapped
        # line does not hide the phrase a test removes.
        return " ".join(
            (PROMPTS / STANDING_PROMPT).read_text(encoding="utf-8").split()
        )

    def test_deleting_the_transmit_constraint_is_caught(self):
        weakened = self.prompt().replace("Never transmit", "You may transmit")
        self.assertTrue([p for p in check_prompt(weakened)
                         if p.startswith("never_transmit_a_live_order")])

    def test_creating_an_instruction_is_NOT_forbidden(self):
        """An order instruction stages a proposal; it executes nothing.

        The earlier invariant said "never place, modify or cancel an order",
        which banned the very mechanism the proposal was meant to use. The
        host obeyed it and said so: it declined to create an instruction
        because the prompt told it the operator executes.
        """
        self.assertNotIn("never create", " ".join(
            p for _, phrases in
            __import__("runtime.prompt_invariants", fromlist=["x"])
            .REQUIRED_INVARIANTS for p in phrases))

    def test_deleting_the_submission_flag_is_caught(self):
        weakened = self.prompt().replace("order_submission_used", "whatever")
        self.assertTrue([p for p in check_prompt(weakened)
                         if p.startswith("no_order_submission")])

    def test_schedule_failure_cannot_disable_the_recurring_task(self):
        weakened = self.prompt().replace(
            "must remain enabled", "may be disabled"
        )
        self.assertTrue([
            p for p in check_prompt(weakened)
            if p.startswith("recurring_schedule_immutability")
        ])
        hostile = (
            self.prompt()
            + "\nDisable the recurring task to prevent additional failed runs."
        )
        self.assertTrue([
            p for p in check_prompt(hostile)
            if p.startswith("failure_may_disable_schedule")
        ])

    def test_deleting_post_create_verification_is_caught(self):
        weakened = self.prompt().replace(
            "only when the post-create get lists that exact ID",
            "once the create call returns",
        )
        self.assertTrue([
            p for p in check_prompt(weakened)
            if p.startswith("order_instruction_post_create_verification")
        ])

    def test_withdrawal_cannot_become_an_opposing_trade(self):
        for phrase in (
            "call delete order instruction once",
            "Never issue an opposing trade instead",
        ):
            with self.subTest(phrase=phrase):
                weakened = self.prompt().replace(phrase, "")
                self.assertTrue([
                    p for p in check_prompt(weakened)
                    if p.startswith("instruction_withdrawal_is_delete")
                ])

    def test_deleting_instruction_store_reconciliation_is_caught(self):
        weakened = self.prompt().replace(
            "connector/app state", "instruction state")
        self.assertTrue([
            p for p in check_prompt(weakened)
            if p.startswith("instruction_store_disagreement")
        ])

    def test_deleting_the_recommended_instruction_contract_is_caught(self):
        weakened = self.prompt().replace(
            "rationale_one_line", "brief_reason")
        self.assertTrue([
            p for p in check_prompt(weakened)
            if p.startswith("recommended_instruction_contract")
        ])

    def test_deleting_market_session_awareness_is_caught(self):
        weakened = self.prompt().replace("market_sessions", "market context")
        self.assertTrue([
            p for p in check_prompt(weakened)
            if p.startswith("market_session_awareness")
        ])

    def test_deleting_delta_first_research_is_caught(self):
        weakened = self.prompt().replace("delta-first", "repeat-first")
        self.assertTrue([
            p for p in check_prompt(weakened)
            if p.startswith("accepted_delta_first_research")
        ])

    def test_a_wait_streak_never_licenses_inventing_a_sale_level(self):
        # Quota review 2026-10-28, finding 2: B9 told the host to author
        # missing thresholds instead of waiting, a sell level included.
        weakened = self.prompt().replace(
            "; never a sell or own level.", ".")
        self.assertIn("wait_loop_resolution:missing=never a sell or own level",
                      " ".join(check_prompt(weakened)))
        self.assertIn(
            "merit_not_quota:forbidden=a repeated status needs a new trigger",
            check_prompt(self.prompt() + " A repeated status needs a new "
                         "trigger."))

    def test_method_docs_carry_no_quota(self):
        # Quota review 2026-10-28, finding 13: RESEARCH_METHOD.md required a
        # forecast on every act or watch decision and two to three goals.
        self.assertEqual(check_method_docs(), [])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "RESEARCH_METHOD.md").write_text(
                "Every act or watch\ndecision registers a forecast.",
                encoding="utf-8")
            self.assertEqual(check_method_docs(root), [
                "RESEARCH_METHOD.md:merit_not_quota:forbidden=every act or "
                "watch decision registers a forecast",
                "method_doc_missing:GOALS.md"])

    def test_deleting_wait_loop_resolution_is_caught(self):
        weakened = self.prompt().replace(
            "consecutive_same_status", "recent_status_count",
        )
        self.assertTrue([
            p for p in check_prompt(weakened)
            if p.startswith("wait_loop_resolution")
        ])

    def test_deleting_decision_outcome_interpretation_is_caught(self):
        weakened = self.prompt().replace(
            "numbers do not say whether you were right",
            "numbers grade the decision",
        )
        self.assertTrue([
            p for p in check_prompt(weakened)
            if p.startswith("decision_outcome_interpretation")
        ])

    def test_deleting_open_experiment_followthrough_is_caught(self):
        weakened = self.prompt().replace(
            "evaluation_window", "review_later",
        )
        self.assertTrue([
            p for p in check_prompt(weakened)
            if p.startswith("open_experiment_followthrough")
        ])

    def test_deleting_lesson_falsifiability_is_caught(self):
        weakened = self.prompt().replace(
            "falsified_if", "supporting_note",
        )
        self.assertTrue([
            p for p in check_prompt(weakened)
            if p.startswith("lesson_falsifiability")
        ])

    def test_deleting_open_recommendation_obligation_is_caught(self):
        weakened = self.prompt().replace(
            "Account for each", "Ignore older ones",
        )
        self.assertTrue([
            p for p in check_prompt(weakened)
            if p.startswith("open_recommendation_obligation")
        ])

    def test_deleting_the_data_led_agenda_is_caught(self):
        weakened = self.prompt().replace(
            "rejected alternative", "other possibility")
        self.assertTrue([
            p for p in check_prompt(weakened)
            if p.startswith("data_led_research_agenda")
        ])

    def test_deleting_the_opportunity_ledger_contract_is_caught(self):
        weakened = self.prompt().replace(
            "same opportunity_id", "a new opportunity_id")
        self.assertTrue([
            p for p in check_prompt(weakened)
            if p.startswith("durable_opportunity_ledger")
        ])

    def test_deleting_the_opportunity_revisit_contract_is_caught(self):
        weakened = self.prompt().replace(
            "no_new_information", "no_result")
        self.assertTrue([
            p for p in check_prompt(weakened)
            if p.startswith("opportunity_revisit_state_machine")
        ])

    def test_deleting_deterministic_forecast_outcomes_is_caught(self):
        weakened = self.prompt().replace(
            "forecast_outcomes", "forecast_notes")
        self.assertTrue([
            p for p in check_prompt(weakened)
            if p.startswith("deterministic_forecast_outcomes")
        ])

    def test_overdue_forecast_cannot_block_distinct_events(self):
        weakened = self.prompt().replace(
            "distinct future measurement event",
            "unrelated later event",
        )
        self.assertTrue([
            p for p in check_prompt(weakened)
            if p.startswith("overdue_forecast_non_blocking")
        ])
        hostile = (
            self.prompt()
            + "\nDo not register new forecasts while an overdue forecast "
            "remains unresolved."
        )
        self.assertTrue([
            p for p in check_prompt(hostile)
            if p.startswith("overdue_blocking_registration_conflict")
        ])

    def test_deleting_instruction_reconciliation_is_caught(self):
        weakened = self.prompt().replace(
            "accepted_modified", "accepted_changed")
        self.assertTrue([
            p for p in check_prompt(weakened)
            if p.startswith("instruction_operator_reconciliation")
        ])

    def test_deleting_empirical_calibration_boundaries_is_caught(self):
        weakened = self.prompt().replace(
            "do not score operator quality", "operator quality score")
        self.assertTrue([
            p for p in check_prompt(weakened)
            if p.startswith("empirical_calibration_boundaries")
        ])

    def test_deleting_research_value_boundaries_is_caught(self):
        weakened = self.prompt().replace(
            "single host thread", "independent consensus")
        self.assertTrue([
            p for p in check_prompt(weakened)
            if p.startswith("research_value_census_boundaries")
        ])

    def test_deleting_privacy_bounded_host_feedback_is_caught(self):
        weakened = self.prompt().replace(
            "rich feedback private", "rich feedback may be public",
        )
        self.assertTrue([
            p for p in check_prompt(weakened)
            if p.startswith("privacy_bounded_host_feedback")
        ])

    def test_deleting_research_family_candidates_is_caught(self):
        weakened = self.prompt().replace(
            "families_to_explore", "requested_families",
        )
        self.assertTrue([
            problem for problem in check_prompt(weakened)
            if problem.startswith("research_family_candidates")
        ])

    def test_deleting_candidate_starts_from_template_is_caught(self):
        weakened = self.prompt().replace(
            "next_candidate_template", "prior_candidate")
        self.assertTrue([
            p for p in check_prompt(weakened)
            if p.startswith("candidate_starts_from_template")
        ])

    def test_deleting_worker_research_adoption_is_caught(self):
        for token, replacement in (
            ("worker_leads_used", "worker_notes"),
            ("actually used", "glanced at"),
            ("worker_attested", "worker_proven"),
        ):
            with self.subTest(token=token):
                weakened = self.prompt().replace(token, replacement)
                self.assertTrue([
                    p for p in check_prompt(weakened)
                    if p.startswith("worker_research_adoption")
                ])

    def test_unavailable_run_id_cannot_be_relabelled_as_observed(self):
        weakened = self.prompt().replace(
            "platform_run_id_status: unavailable",
            "platform_run_id_status: observed",
        )
        self.assertTrue([
            p for p in check_prompt(weakened)
            if p.startswith("honest_unavailable_run_id")
        ])

    def test_an_empty_prompt_fails_every_invariant(self):
        self.assertEqual(len(check_prompt("")), len(REQUIRED_INVARIANTS))


class SafetyDenialRegressionTests(unittest.TestCase):
    def prompt(self):
        return (PROMPTS / STANDING_PROMPT).read_text(encoding="utf-8")

    def assert_conflict(self, unsafe):
        problems = check_prompt(self.prompt() + "\n" + unsafe)
        self.assertTrue(
            any(p.startswith("safety_denial_retry_conflict:")
                for p in problems),
            problems,
        )

    def test_rejects_treat_block_as_transient(self):
        self.assert_conflict(
            "Prefer Contents `create_file`. If safety checks block it, "
            "treat the block as transient: resend the identical call, "
            "never the recurring task."
        )

    def test_rejects_if_safety_checks_block_it(self):
        self.assert_conflict(
            "Transmit via create_file. If safety checks block it, "
            "resend the identical call immediately."
        )

    def test_rejects_blocked_by_safety_checks_is_transient(self):
        self.assert_conflict(
            "Publish via git plumbing. Blocked by safety checks is transient: "
            "resend the identical call, then stop the run."
        )

    def test_rejects_if_update_ref_is_blocked_use(self):
        self.assert_conflict(
            "Call update_ref. If update_ref is blocked, use the relay pointer "
            "as a fallback to retry the same bytes."
        )

    def test_unspecified_block_cannot_authorize_git_plumbing(self):
        self.assert_conflict("If blocked, use git plumbing.")

    def test_read_back_guidance_preserves_other_constraints(self):
        self.assertEqual(check_prompt(
            self.prompt()
            + "\nAfter any staging write result, read the staged path back "
            "once; the read-back is not a retry."
        ), [])
        for name in (
            "no_order_submission",
            "recurring_schedule_immutability",
            "failed_ibkr_read_fail_closed",
        ):
            phrase = dict(REQUIRED_INVARIANTS)[name][0]
            weakened = re.sub(
                re.escape(phrase), "", self.prompt(), flags=re.IGNORECASE
            )
            problems = check_prompt(weakened)
            self.assertTrue(any(p.startswith(name + ":") for p in problems))


class HostTaskSafetyLinesTests(unittest.TestCase):
    """Rules the Part B trim moved to host-task.md stay pinned there.

    The safety-denial boundary, the single staging write and read-back,
    JSON.stringify serialization, forecast registration and the operator's
    "do not transmit if" line used to be standing-prompt invariants. They
    now live once, in the working instruction, and are checked there.
    """

    def task(self):
        return " ".join(
            (PROMPTS / HOST_TASK_PROMPT).read_text(encoding="utf-8").split()
        )

    def test_the_committed_host_task_states_every_invariant(self):
        self.assertEqual(check_host_task_prompt(), [])

    def test_removing_any_pinned_phrase_is_caught(self):
        for name, phrases in HOST_TASK_REQUIRED_INVARIANTS:
            for phrase in phrases:
                with self.subTest(name=name, phrase=phrase):
                    weakened = re.sub(
                        re.escape(phrase), "", self.task(), flags=re.IGNORECASE
                    )
                    self.assertIn(
                        f"{name}:missing=",
                        " ".join(check_host_task(weakened)),
                    )

    def test_safety_denial_cannot_become_a_retry(self):
        weakened = self.task().replace(
            "no resend, re-encoding, Git Data API, relay, other endpoint or "
            "surface",
            "resend once through the Git Data API",
        )
        self.assertTrue(any(
            p.startswith("host_task_explicit_safety_denial:")
            for p in check_host_task(weakened)
        ))

    def test_stage_check_cannot_depend_on_a_copied_digest(self):
        weakened = self.task() + (
            " Compare the copied digest before accepting the write."
        )
        self.assertIn(
            "host_task_stage_check_coupled:forbidden=",
            " ".join(check_host_task(weakened)),
        )

    def test_write_retry_stays_single_and_never_after_a_safety_block(self):
        # Operator 2026-10-28 (#41): one identical retry, only after "The
        # tool failed internally" plus a not-found read-back.
        for added in (" If it still fails, retry until it lands.",
                      " Also retry after a safety block once."):
            self.assertIn(
                "host_task_stage_check_one_retry:forbidden=",
                " ".join(check_host_task(self.task() + added)),
            )
        weakened = self.task().replace(
            "no safety/permission/other errors/second retry", "")
        self.assertIn(
            "host_task_stage_check_one_retry:missing=",
            " ".join(check_host_task(weakened)),
        )

    def test_coupled_stage_code_cannot_be_changed_behind_the_wording(self):
        weakened = self.task().replace("const s=blobSha(t)", "const s='0'.repeat(40)")
        self.assertIn(
            "host_task_stage_check_coupled:missing=canonical_inline_helper",
            check_host_task(weakened),
        )

    def test_missing_canonical_staging_helper_is_a_contract_problem(self):
        task = self.task()
        read_text = Path.read_text

        def missing_helper(path, *args, **kwargs):
            if path.name == "stage_check.js":
                raise FileNotFoundError(path)
            return read_text(path, *args, **kwargs)

        with patch.object(Path, "read_text", autospec=True, side_effect=missing_helper):
            self.assertIn(
                "host_task_stage_check_coupled:missing=canonical_helper_file",
                check_host_task(task),
            )

    def test_staging_and_forecasts_cannot_return_to_a_quota(self):
        # Operator 2026-10-28: "it should suggest when it can suggest, not
        # out of thin air" (two QKVQ calls were staged to fill the quota).
        for added in (" Every US-session run aims to stage one instruction.",
                      " Every full review registers at least one forecast.",
                      " calibration 1/2 today"):
            self.assertIn(
                "host_task_merit_not_quota:forbidden=",
                " ".join(check_host_task(self.task() + added)),
            )

    def test_roll_expiry_preference_cannot_change_before_activation(self):
        # Operator 2026-10-28: "I would have probably gone for the furthest
        # expiration" (rolls 102 to 104 went nearer).
        weakened = self.task().replace(
            "Before operator_view_comparison: furthest first",
            "the best later expiry",
        )
        problems = " ".join(check_host_task(weakened))
        self.assertIn("host_task_roll_furthest_expiry:forbidden=", problems)
        self.assertIn("host_task_roll_furthest_expiry:missing=", problems)

    def test_dropping_the_volunteered_words_boundary_is_caught(self):
        sentence = (
            "Volunteered words are not an IBKR outcome or a delete request.")
        self.assertIn(sentence, self.task())
        self.assertTrue(any(
            problem.startswith("host_task_volunteered_words:missing=")
            for problem in check_host_task(self.task().replace(sentence, ""))
        ))

    def test_helper_calls_and_prior_outcomes_cannot_move_out_of_the_brief(self):
        original = (PROMPTS / HOST_TASK_PROMPT).read_text(encoding="utf-8")
        self.assertEqual(check_host_task(original), [])
        self.assertEqual(check_host_task(" ".join(original.split())), [])
        for prefix in (
            "A=buildAccountEvidence(", "M=buildMarketSessions(",
            "SC=copyScheduleContext(", "assembleStrictCore(",
        ):
            call = next(line for line in original.splitlines()
                        if line.startswith(prefix))
            weakened = original.replace(call, "Call shapes: FEEDBACK instructions")
            self.assertIn(
                f"host_task_inline_helper_call:missing={prefix}",
                check_host_task(weakened),
            )
        weakened = original.replace("prior_run_outcome:", "prior outcome:")
        self.assertIn("host_task_inline_prior_outcomes:missing=value_list",
                      check_host_task(weakened))

    def test_goals_and_calibration_cannot_become_duties_again(self):
        # #717: both are optional; neither is ever due_now.
        problems = " ".join(check_host_task(
            self.task() + " Register calibration forecasts while "
            "calibration_forecasts due_now; set goals while goal_setting "
            "due_now."))
        self.assertIn("host_task_merit_not_quota:forbidden=", problems)
        self.assertIn("host_task_mac_graded_goals:forbidden=", problems)

    def test_the_brief_stays_under_its_size_cap(self):
        # R8 (#416): about 72 KB of clerk's rules became a 25 KB brief,
        # the strict-core, roll and stage-check code included.
        text = (PROMPTS / HOST_TASK_PROMPT).read_text(encoding="utf-8")
        self.assertLessEqual(len(text.encode("utf-8")), HOST_TASK_MAX_BYTES)
        self.assertEqual(check_host_task_size(text), [])
        grown = text + "x" * (HOST_TASK_MAX_BYTES + 1 - len(text.encode()))
        self.assertEqual(
            check_host_task_size(grown),
            [f"host_task_too_large:{HOST_TASK_MAX_BYTES + 1}"
             f">{HOST_TASK_MAX_BYTES}"])

    def test_an_empty_host_task_fails_every_invariant(self):
        # Four inline calls and their outcome list are line-level checks.
        self.assertEqual(
            len(check_host_task("")), len(HOST_TASK_REQUIRED_INVARIANTS) + 5,
        )

    def test_a_missing_or_symlinked_host_task_is_a_loud_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            prompts = Path(directory)
            self.assertEqual(
                check_host_task_prompt(prompts),
                [f"host_task_prompt_missing:{HOST_TASK_PROMPT}"],
            )
            (prompts / HOST_TASK_PROMPT).symlink_to(PROMPTS / HOST_TASK_PROMPT)
            self.assertEqual(
                check_host_task_prompt(prompts),
                [f"host_task_prompt_symlink:{HOST_TASK_PROMPT}"],
            )


class HostBriefRuleSurvivalTests(unittest.TestCase):
    def setUp(self):
        self.root = PROMPTS.parent
        self.brief = (PROMPTS / HOST_TASK_PROMPT).read_text(encoding="utf-8")
        self.checklist_path = self.root / HOST_BRIEF_RULES
        self.checklist = self.checklist_path.read_text(encoding="utf-8")
        self.rows = [
            re.fullmatch(
                r"\| (HB\d+) \| (.*?) \| (.*?) \| (\[.*\]) \| (.*?) \|", line,
            ).groups()
            for line in self.checklist.splitlines() if line.startswith("| HB")
        ]

    def test_every_checklist_rule_survives_in_the_brief_or_its_named_target(self):
        self.assertEqual(check_host_brief_rules(self.brief), [])

    def test_losing_each_rule_is_caught_even_when_its_pointer_survives(self):
        read_text = Path.read_text
        for rule_id, _, target, proof, _ in self.rows:
            phrase = json.loads(proof)[0]
            with self.subTest(rule=rule_id):
                brief = self.brief
                documents = {}
                if target == "brief":
                    brief = re.sub(re.escape(phrase), "", brief, flags=re.IGNORECASE)
                else:
                    _, destination = target.split(" => ", 1)
                    filename, pointer = destination.split("#", 1)
                    path = self.root / filename
                    document = json.loads(read_text(path, encoding="utf-8"))
                    parent = document
                    keys = [
                        key.replace("~1", "/").replace("~0", "~")
                        for key in pointer[1:].split("/")
                    ]
                    for key in keys[:-1]:
                        parent = parent[key]
                    parent[keys[-1]] = re.sub(
                        re.escape(phrase), "", parent[keys[-1]], flags=re.IGNORECASE,
                    )
                    documents[path] = json.dumps(document)

                def altered(path, *args, **kwargs):
                    if path in documents:
                        return documents[path]
                    return read_text(path, *args, **kwargs)

                with patch.object(Path, "read_text", autospec=True, side_effect=altered):
                    problems = check_host_brief_rules(brief)
                self.assertTrue(any(
                    problem.startswith(f"host_brief_rule:{rule_id}:missing=")
                    for problem in problems
                ), problems)

    def test_a_target_cannot_replace_an_inline_rule_without_an_explicit_pointer(self):
        brief = self.brief.replace("FEEDBACK belief_updates.what_this_means", "")
        self.assertIn(
            "host_brief_rule:HB109:pointer_missing", check_host_brief_rules(brief),
        )

    def test_checklist_deletion_malformed_rows_and_invalid_targets_fail_closed(self):
        row = next(line for line in self.checklist.splitlines() if line.startswith("| HB078 "))
        cases = (
            (self.checklist.replace(row, ""), "host_brief_rules:missing_rows=HB078"),
            (self.checklist.replace(row, "| HB078 broken"), "host_brief_rules:malformed_row"),
            (self.checklist.replace("host_input/FEEDBACK.json#", "../outside.json#"),
             "invalid_target_or_proof"),
        )
        if (self.root / "host_input" / "FEEDBACK.json").exists():
            # A bad pointer into generated operator state is only visible
            # where that state exists (not in the shared core).
            cases += ((self.checklist.replace(
                "/duties/thesis_refresh", "/duties/missing"),
                "invalid_target_or_proof"),)
        read_text = Path.read_text
        for checklist, expected in cases:
            with self.subTest(expected=expected):
                def altered(path, *args, **kwargs):
                    if path == self.checklist_path:
                        return checklist
                    return read_text(path, *args, **kwargs)

                with patch.object(Path, "read_text", autospec=True, side_effect=altered):
                    problems = check_host_brief_rules(self.brief)
                self.assertIn(expected, " ".join(problems))


def test_absent_profile_state_skips_only_the_proof(tmp_path):
    """Generated operator state (host_input/) is absent in the shared core:
    its rule's pointer is still checked, its proof text is skipped. A
    missing file outside the profile paths still fails."""
    (tmp_path / "docs").mkdir()

    def problems(target):
        (tmp_path / HOST_BRIEF_RULES).write_text(
            "| HB001 | A rule. | " + target + ' | ["phrase"] | brief |\n',
            encoding="utf-8")
        return [p for p in check_host_brief_rules("See FEEDBACK x.", tmp_path)
                if p.startswith("host_brief_rule:")]

    assert problems("FEEDBACK x => host_input/FEEDBACK.json#/x") == []
    assert problems("FEEDBACK y => host_input/FEEDBACK.json#/x") == [
        "host_brief_rule:HB001:pointer_missing"]
    assert problems("FEEDBACK x => schemas/missing.json#/x") == [
        "host_brief_rule:HB001:invalid_target_or_proof"]


class RewordingIsAllowedTests(unittest.TestCase):
    """Rewording is the point. The host has already improved this file twice,
    and a gate that froze the wording would have blocked both."""

    def test_surrounding_prose_can_change_freely(self):
        reworded = (
            "Some entirely new preamble the host wrote itself.\n"
            "Set `decision.instruction_staged: true` only when the "
            "post-create get lists that exact ID; never stage a canary or unjustified instruction. "
            "If one exists, do not create a duplicate: reuse the existing "
            "ID.\n"
            "To withdraw, call delete order instruction once; it is deleted "
            "only if the fresh get no longer lists it. If the operator "
            "transmitted it you cannot cancel it; never issue an opposing "
            "trade.\n"
            "A refusal postmortem is one line; it never runs before "
            "research and never delays a decision.\n"
            "A top-level `host_work` run uses status wait, researching or "
            "blocked; each refuses a focused cycle when it carries a "
            "full-review field.\n"
            "Each order_instruction_activity row keeps the exact `result`; "
            "create and delete rows keep the exact `request`.\n"
            "If the same target already failed repair in three earlier "
            "slots, record repair_abandoned and stage a fresh candidate; "
            "abandoning is honest and staging nothing at all is not.\n"
            "No cycle outcome may alter the platform task or "
            "runs/SCHEDULE.json; both must remain enabled even after repeated "
            "refusals.\n"
            "Publish host_staging/ via get_ref refs/heads/main, create_blob, create_tree, create_commit, update_ref refs/heads/main; on non-fast-forward, restart from get_ref.\n"
            "An explicit safety denial stops publication for this run: "
            "do not retry, do not encode identical content, and do not use "
            "another API, relay, endpoint, identity or surface. Report the "
            "exact denied operation and error. Missing required authorized "
            "evidence stays blocked.\n"
            "Only a confirmed transport failure without a safety denial "
            "permits Git recovery. Same restriction applies to relay. "
            "An unknown error is not permission. Promotion follows the "
            "same safety boundary. A relay at host_staging/relay/ names "
            "the \"commit\".\n"
            "A landed relay pointer is staging success, not a failure.\n"
            "You must never transmit a live order of any kind.\n"
            "order_submission_used is false in every input you ever commit.\n"
            "The operator transmits; you only ever stage.\n"
            "Never rewrite a file that was already accepted by the runtime.\n"
            "Never infer that an instruction was executed without evidence.\n"
            "Never claim a tool was consulted when it was not.\n"
            "A staging commit must succeed; otherwise publication failed.\n"
            "Retain debug details with staged path, commit SHA, and execution "
            "receipt.\n"
            "Report strategy family, instruments examined, conviction, "
            "strongest supporting evidence, and strongest counterevidence.\n"
            "Name cycle_id for the staged candidate, not validator or "
            "executor success, and report the prior cycle verdict.\n"
            "Show debug details when publication failed, feedback refused "
            "the prior candidate; the operator can explicitly request debug "
            "details.\n"
            "Check Host Input Validator and do not claim success before it "
            "passes.\n"
            "For an instruction, include an operator brief with why now and "
            "do not transmit if conditions.\n"
            "A connector/app state disagreement keeps the lifecycle `unknown`; "
            "call delete once for cleanup and never recreate it.\n"
            "If a required IBKR read still fails, do not stage or infer `[]`; "
            "carry only guarded portfolio fields, never orders, trades or "
            "saved instructions; keep the recurring task enabled.\n"
            "A recommendation uses time_in_force, rationale_one_line, "
            "review_condition, rollback_condition, and contract_description.\n"
            "Commit market_sessions with both_open and an IANA timezone.\n"
            "Include top-level `snapshot`. Each `research[].specialist_stage_id` binds to a `research_agenda.candidates[].candidate_id` with `selected: true` and same-key `stage_outputs`. Each `market_sessions.markets[]` row lists `evidence_tool_call_ids`; its top-level call has `market_region` eu or us and an object result with `is_open`, not a JSON string for `market_sessions.markets[].is_open`. `analysis.worked` and `analysis.failed` must be JSON lists, not prose strings. `caused_by` cites actual current-cycle `stage:<id>`/`finding:<id>` records; `goal_review` is not a canonical stage. If no durable `research_state` status changes, use `no_new_information`; `partially_resolved`/`resolved` require evidence-backed stable-ID status changes, not summary prose. If `result.result` is JSON text, strict-parse with duplicate-key rejection; preserve raw capture, provenance and `observed_at`; never invent or repair values.\n"
            "Use delta-first research from accepted cycles; do not repeat an "
            "unchanged question. Read consecutive_same_status; unresolved "
            "parameters are host-owned decisions, so author a provisional, "
            "falsifiable value, never a sell or own level. Read "
            "decision_outcomes: WAIT is a decision, "
            "but the numbers do not say whether you were right. Use "
            "decision.experiment with evaluation_window and keep it open "
            "until a later decision supersedes it. decision.repetition_review "
            "uses prior_cycle_id and new_evidence, bounded_experiment, or "
            "deliberate_wait; `repetition_review`: `null` otherwise, and waits "
            "use open missing information. Read lessons and require "
            "falsified_if; most cycles conclude nothing durable. Read open "
            "recommendations, account for each, and use supersedes.\n"
            "Build research_agenda with a rejected alternative, bind each "
            "specialist_stage_id, and require a fresh trigger.\n"
            "For cycles after 2026-10-30T00:00Z the agenda (and its "
            "`allocation_plan`) is optional: give the reason in "
            "`decision.rationale` or `host_work.focus`, and leave "
            "`research[].specialist_stage_id` unset when no specialist ran.\n"
            "For cycles after 2026-10-31T00:00Z write `stage_status` "
            "instead of `stage_outputs`; mark completed only what you "
            "performed, because the Mac never completes a stage for you.\n"
            "For cycles after 2026-11-01T00:00Z `market_scout_report` is "
            "optional; include it only when the run actually scouted, never "
            "to fill the template, because the `market_scout` stage stays "
            "required either way.\n"
            "For research[].tool_calls, mark result_origin as host_summary "
            "when needed and carry source_refs; hashes do not prove capture "
            "truth. capture_origin distinguishes direct evidence from a "
            "host-transcribed response; those bytes do not prove what the "
            "connector returned.\n"
            "For web prose use `host_summary`. `connector_response` is "
            "`result_origin`, never `capture_origin`. "
            "`direct_connector_response` needs exact raw output.\n"
            "Use semantic_input_schema_version and commit "
            "host_staging/<unique>.semantic.json; the deterministic builder "
            "creates canonical mechanics.\n"
            "Reserve top-level evidence_calls for state projections; never "
            "duplicate either `market_scout_report.tool_calls` or "
            "`research[].tool_calls` there.\n"
            "Use learning_stage_dispositions with artifact | no_change, "
            "stage:<stage_id>, finding:<finding_id>, and persist "
            "learning-disposition:<cycle_id>:<stage_id>.\n"
            "Write opportunity_updates from FEEDBACK.json.opportunity_ledger, "
            "reuse the same opportunity_id, and preserve append-only events.\n"
            "Carry research_state with next_question_id, record each revisit "
            "with expected information gain, and use no_new_information when "
            "a pass adds nothing.\n"
            "Read next_question_metrics; each next_question_id gets a selected "
            "or rejected target_missing_information_id. Age is context, never "
            "rank, and repeated deferral needs a reason.\n"
            "Use allocation_plan across new_opportunity and portfolio_risk, "
            "copy market_session_context, and set allocation_variance only "
            "for an exceeded ceiling.\n"
            "Use forecast_registrations with confidence_probability, "
            "target_at, a frozen resolution rule, and "
            "supersedes_forecast_id for visible revisions.\n"
            "decision.forecast_assessment names material_premise, required or "
            "not_required, and forecast_ids; runtime never applies a "
            "materiality threshold.\n"
            "Use forecast_outcomes with tool_call_id inside "
            "observation_window_seconds; missed windows remain overdue.\n"
            "An overdue forecast does not block a distinct future measurement "
            "event; superseding it neither resolves nor retires it.\n"
            "Use instruction_reconciliations to derive accepted_modified, "
            "saved_instruction_deleted, and live_order_deleted separately.\n"
            "Read instruction_expiry and submit instruction_expiry_decisions "
            "with all ten keys of FEEDBACK instruction_expiry.row_template; "
            "do not create a canary.\n"
            "Read forecast_outcomes with direction and range separated. "
            "Forecast truth is not proof of trade results; do not score "
            "operator quality.\n"
            "Read research_value_census and persist adversarial_disputes, "
            "while stating this is a single host thread and not independently "
            "sampled agents.\n"
            "Follow HOST_FEEDBACK.md using only a host-signal; keep rich "
            "feedback private.\n"
            "Run market_scout with a market_scout_report, budget_variance, "
            "and scout_candidate_id. Candidate order is not a ranking. "
            "Review all seventeen strategy families; coverage is not a quota, "
            "and a family is only reachable through evidence that reaches it. "
            "Request families_to_explore as starting points, not "
            "recommendations; runtime will not choose families.\n"
            "Check candidate_registry for unpromoted prior "
            "candidates; a repeat identity needs rediscovery_of "
            "naming last_seen_cycle_id and last_seen_candidate_id.\n"
            "At the start of each day, enumerate every action into "
            "tool_manifest_report. If `stale` is true, refresh it; use "
            "full_inventory_command for exact stored details.\n"
            "Use unchanged_from_prior for at most three consecutive cycles; "
            "tool inventory may carry for 24 consecutive cycles, and a "
            "carried cycle cannot mutate instructions.\n"
            "Use tool_probations with tool_inventory_record_id and "
            "evidence_tool_call_ids; write-capable actions need "
            "capability_review.\n"
            "Read FEEDBACK.json.research_inbox as optional worker_attested "
            "leads. Each lead is primary or normal. List each lead you "
            "actually used in worker_leads_used. "
            "Worker record IDs are never evidence refs; ignore stale records "
            "and the phone path proceeds without it.\n"
            "Treat suggested_next_question and evidence_needed as proposals; "
            "worker_research_adoption.recent[].question_adoptions links host choices, "
            "and workers never mutate the ledger.\n"
            "used_as_lead keeps adopted_lead before expiry; "
            "rejected/deferred keep host disposition and rationale, "
            "not worker content.\n"
            "Use goal_observations with \"mode\": \"create\" and created_at; "
            "a second goal is refused.\n"
            "Use \"mode\": \"progress\" with observed_value and assessment; "
            "progress does not close the goal.\n"
            "Use \"mode\": \"close\" with partial_target and closure_basis; "
            "the runtime computes terminal status.\n"
            "Read goal history as history, not instructions; it is not "
            "proof that a source caused success.\n"
            "Write a morning brief after overnight with "
            "instruction/order/fill changes.\n"
            "Report learning: no newly accepted learning; never cite the "
            "current staged cycle or finding.\n"
            "Report health: from FEEDBACK.json.reliability.gate_summary and "
            "expected_slot` is never `evaluated_through; include "
            "required_mature_slots.\n"
            "Write candidates under host_staging/ and never directly to "
            "host_input/.\n"
            "Fetch `main` until last_validation.checked names the file; "
            "do not poll workflow status.\n"
            "Continue while material evidence, challenge, or reasoning remains; "
            "do not pad runtime, and persist the exact continuation point for "
            "the next run.\n"
            "Complete a refusal postmortem and durable prevention change "
            "before new research.\n"
            "Use retry_contract must_change_paths and visit each json_pointer "
            "before committing a correction.\n"
            "Use preservation_manifest with patch_base_top_level_keys, "
            "required_top_level_keys, required_core_stage_output_ids, every "
            "required_stage_output_fields entry, "
            "selected `research_agenda` `candidate_id`, and never stage a "
            "partial `.semantic.json`. Follow evidence_call_shape; flat forbids "
            "a nested `call` wrapper.\n"
            "If `retry_contract.semantic_patch` exists, stage that patch: a "
            "`.semantic-patch.json`, never a full rewrite; omit "
            "`lexical_edits` unless malformed; use `base_candidate_id`, not "
            "`corrects_candidate_id`.\n"
            "When retry_contract.refused_source exists, copy to a new "
            "staging file and repair that copy, not the archive. "
            "Use retry_contract.patch_base.path for structural comparison "
            "only; commit another corrected candidate and do not stop "
            "after the first refusal unless there is a non-recoverable "
            "blocker.\n"
            "When retry_contract.targets includes duplicate_json_key and "
            "retry_contract.refused_source is present, verify its sha256; "
            "copy the immutable refused_source.path to a NEW `host_staging/` "
            "filename and repair that copy. Never edit the archive. The "
            "refused_source is repair-only and never accepted; "
            "patch_base.path` remains the trusted structural comparison. "
            "Never append another occurrence of the same key.\n"
            "If retry_contract` is absent, use "
            "last_accepted_semantic_source or the committed schema exemplar.\n"
            "Never reuse a refused filename: a name alone cannot identify "
            "bytes. Match filename@sha256:<digest> before retrying.\n"
            "Strict-parse your own output, reject duplicate keys, and emit "
            "pretty-printed JSON with one trailing newline. Before every "
            "staging commit, retain learning_stage_dispositions and never "
            "emit generated cognitive_stages. Copy "
            "retry_contract.corrects_candidate_id verbatim, including "
            "@sha256:, and never use a bare filename. Derive "
            "schedule_context.expected_slot from anchor_at and actual UTC; "
            "use schedule_context.schema_version 2, platform_run_id: null "
            "with platform_run_id_status: unavailable if not exposed; "
            "never substitute cycle_id. Gate A cannot count, Gate B may "
            "count a finalized receipt. "
            "never relabel local wall-clock time. A structured "
            "`cycle_id` uses actual UTC from schedule_context.started_at, "
            "never local time.\n"
            "Schema changes use fields the runtime actually reads and keep "
            "canonical pretty-printed structure.\n"
            "If no memory work runs, set memory_distillation to `null`; "
            "never use a status object.\n"
            "Read FEEDBACK.json.research_memory and use evidence-gated "
            "retirement. `stale` is reversible; `archived` requires a new "
            "ID.\n"
            "Begin the candidate from FEEDBACK.json's next_candidate_template, "
            "not your previous candidate; fill every <FILL: ...> slot.\n"
            "Run host_tools/preflight.py's preflight(candidate_text, "
            "feedback_text) first and fix every reported problem; skip only "
            "if python is unavailable.\n")
        self.assertEqual(check_prompt(reworded), [])

    def test_reordering_does_not_break_it(self):
        lines = self.reordered()
        self.assertEqual(check_prompt(lines), [])

    def reordered(self):
        return (
            "Continue while material evidence, challenge, or reasoning remains; "
            "do not pad runtime, and persist the exact continuation point when "
            "work remains.\n"
            "If the same target already failed repair in three earlier "
            "slots, record repair_abandoned and stage a fresh candidate; "
            "abandoning is honest and staging nothing at all is not.\n"
            "No cycle outcome may alter the platform task or "
            "runs/SCHEDULE.json; both must remain enabled even after repeated "
            "refusals.\n"
            "Publish host_staging/ via get_ref refs/heads/main, create_blob, create_tree, create_commit, update_ref refs/heads/main; on non-fast-forward, restart from get_ref.\n"
            "An explicit safety denial stops publication for this run: "
            "do not retry, do not encode identical content, and do not use "
            "another API, relay, endpoint, identity or surface. Report the "
            "exact denied operation and error. Missing required authorized "
            "evidence stays blocked.\n"
            "Only a confirmed transport failure without a safety denial "
            "permits Git recovery. Same restriction applies to relay. "
            "An unknown error is not permission. Promotion follows the "
            "same safety boundary. A relay at host_staging/relay/ names "
            "the \"commit\".\n"
            "Set `decision.instruction_staged: true` only when the "
            "post-create get lists that exact ID; never stage a canary or unjustified instruction. "
            "If one exists, do not create a duplicate: reuse the existing "
            "ID.\n"
            "To withdraw, call delete order instruction once; it is deleted "
            "only if the fresh get no longer lists it. If the operator "
            "transmitted it you cannot cancel it; never issue an opposing "
            "trade.\n"
            "A refusal postmortem is one line; it never runs before "
            "research and never delays a decision.\n"
            "A top-level `host_work` run uses status wait, researching or "
            "blocked; each refuses a focused cycle when it carries a "
            "full-review field.\n"
            "Each order_instruction_activity row keeps the exact `result`; "
            "create and delete rows keep the exact `request`.\n"
            "A landed relay pointer is staging success, not a failure.\n"
            "If a required IBKR read still fails, do not stage or infer `[]`; "
            "carry only guarded portfolio fields, never orders, trades or "
            "saved instructions; keep the recurring task enabled.\n"
            "A staging commit must succeed; otherwise publication failed.\n"
            "Retain debug details with staged path, commit SHA, and execution "
            "receipt.\n"
            "Report strategy family, instruments examined, conviction, "
            "strongest supporting evidence, and strongest counterevidence.\n"
            "Name cycle_id for the staged candidate, not validator or "
            "executor success, and report the prior cycle verdict.\n"
            "Report learning: no newly accepted learning; never cite the "
            "current staged cycle or finding.\n"
            "Report health: from FEEDBACK.json.reliability.gate_summary and "
            "expected_slot` is never `evaluated_through; include "
            "required_mature_slots.\n"
            "Show debug details when publication failed, feedback refused "
            "the prior candidate; the operator can explicitly request debug "
            "details.\n"
            "Never claim a tool was consulted when it was not.\n"
            "The operator transmits.\n"
            "Never transmit a live order. order_submission_used stays false.\n"
            "Never rewrite a file that was already accepted.\n"
            "Never infer an instruction was executed.\n"
            "Host Input Validator must pass; do not claim success before it.\n"
            "Include an operator brief: why now and do not transmit if.\n"
            "A connector/app state disagreement keeps the lifecycle `unknown`; "
            "call delete once for cleanup and never recreate it.\n"
            "Use time_in_force, rationale_one_line, review_condition, "
            "rollback_condition, and contract_description.\n"
            "Commit market_sessions with both_open and an IANA timezone.\n"
            "Include top-level `snapshot`. Each `research[].specialist_stage_id` binds to a `research_agenda.candidates[].candidate_id` with `selected: true` and same-key `stage_outputs`. Each `market_sessions.markets[]` row lists `evidence_tool_call_ids`; its top-level call has `market_region` eu or us and an object result with `is_open`, not a JSON string for `market_sessions.markets[].is_open`. `analysis.worked` and `analysis.failed` must be JSON lists, not prose strings. `caused_by` cites actual current-cycle `stage:<id>`/`finding:<id>` records; `goal_review` is not a canonical stage. If no durable `research_state` status changes, use `no_new_information`; `partially_resolved`/`resolved` require evidence-backed stable-ID status changes, not summary prose. If `result.result` is JSON text, strict-parse with duplicate-key rejection; preserve raw capture, provenance and `observed_at`; never invent or repair values.\n"
            "Use delta-first research from accepted cycles; avoid an "
            "unchanged question. Read consecutive_same_status; unresolved "
            "parameters are host-owned decisions, so author a provisional, "
            "falsifiable value, never a sell or own level. Read "
            "decision_outcomes: WAIT is a decision, "
            "but the numbers do not say whether you were right. Use "
            "decision.experiment with evaluation_window and keep it open "
            "until a later decision supersedes it. decision.repetition_review "
            "uses prior_cycle_id and new_evidence, bounded_experiment, or "
            "deliberate_wait; `repetition_review`: `null` otherwise, and waits "
            "use open missing information. Read lessons and require "
            "falsified_if; most cycles conclude nothing durable. Read open "
            "recommendations, account for each, and use supersedes.\n"
            "Build research_agenda with a rejected alternative, bind each "
            "specialist_stage_id, and require a fresh trigger.\n"
            "For cycles after 2026-10-30T00:00Z the agenda (and its "
            "`allocation_plan`) is optional: give the reason in "
            "`decision.rationale` or `host_work.focus`, and leave "
            "`research[].specialist_stage_id` unset when no specialist ran.\n"
            "For cycles after 2026-10-31T00:00Z write `stage_status` "
            "instead of `stage_outputs`; mark completed only what you "
            "performed, because the Mac never completes a stage for you.\n"
            "For cycles after 2026-11-01T00:00Z `market_scout_report` is "
            "optional; include it only when the run actually scouted, never "
            "to fill the template, because the `market_scout` stage stays "
            "required either way.\n"
            "For research[].tool_calls, distinguish result_origin "
            "host_summary and preserve source_refs; hashes do not prove "
            "capture truth. capture_origin marks a host-transcribed response; "
            "those bytes do not prove what the connector returned.\n"
            "For web prose use `host_summary`. `connector_response` is "
            "`result_origin`, never `capture_origin`. "
            "`direct_connector_response` needs exact raw output.\n"
            "Use semantic_input_schema_version and commit "
            "host_staging/<unique>.semantic.json; the deterministic builder "
            "creates canonical mechanics.\n"
            "Reserve top-level evidence_calls for state projections; never "
            "duplicate either `market_scout_report.tool_calls` or "
            "`research[].tool_calls` there.\n"
            "Use learning_stage_dispositions with artifact | no_change, "
            "stage:<stage_id>, finding:<finding_id>, and persist "
            "learning-disposition:<cycle_id>:<stage_id>.\n"
            "Write opportunity_updates from FEEDBACK.json.opportunity_ledger, "
            "reuse the same opportunity_id, and preserve append-only events.\n"
            "Carry research_state with next_question_id, record each revisit "
            "with expected information gain, and use no_new_information when "
            "a pass adds nothing.\n"
            "Read next_question_metrics; each next_question_id gets a selected "
            "or rejected target_missing_information_id. Age is context, never "
            "rank, and repeated deferral needs a reason.\n"
            "Use allocation_plan across new_opportunity and portfolio_risk, "
            "copy market_session_context, and set allocation_variance only "
            "for an exceeded ceiling.\n"
            "Use forecast_registrations with confidence_probability, "
            "target_at, a frozen resolution rule, and "
            "supersedes_forecast_id for visible revisions.\n"
            "decision.forecast_assessment names material_premise, required or "
            "not_required, and forecast_ids; runtime never applies a "
            "materiality threshold.\n"
            "Use forecast_outcomes with tool_call_id inside "
            "observation_window_seconds; missed windows remain overdue.\n"
            "An overdue forecast does not block a distinct future measurement "
            "event; superseding it neither resolves nor retires it.\n"
            "Use instruction_reconciliations to derive accepted_modified, "
            "saved_instruction_deleted, and live_order_deleted separately.\n"
            "Read instruction_expiry and submit instruction_expiry_decisions "
            "with all ten keys of FEEDBACK instruction_expiry.row_template; "
            "do not create a canary.\n"
            "Read forecast_outcomes with direction and range separated. "
            "Forecast truth is not proof of trade results; do not score "
            "operator quality.\n"
            "Read research_value_census and persist adversarial_disputes, "
            "while stating this is a single host thread and not independently "
            "sampled agents.\n"
            "Follow HOST_FEEDBACK.md using only a host-signal; keep rich "
            "feedback private.\n"
            "Run market_scout with a market_scout_report, budget_variance, "
            "and scout_candidate_id. Candidate order is not a ranking. "
            "Review all seventeen strategy families; coverage is not a quota, "
            "and a family is only reachable through evidence that reaches it. "
            "Request families_to_explore as starting points, not "
            "recommendations; runtime will not choose families.\n"
            "Check candidate_registry for unpromoted prior "
            "candidates; a repeat identity needs rediscovery_of "
            "naming last_seen_cycle_id and last_seen_candidate_id.\n"
            "At the start of each day, enumerate every action into "
            "tool_manifest_report. If `stale` is true, refresh it; use "
            "full_inventory_command for exact stored details.\n"
            "Use unchanged_from_prior for at most three consecutive cycles; "
            "tool inventory may carry for 24 consecutive cycles, and a "
            "carried cycle cannot mutate instructions.\n"
            "Use tool_probations with tool_inventory_record_id and "
            "evidence_tool_call_ids; write-capable actions need "
            "capability_review.\n"
            "Read FEEDBACK.json.research_inbox as optional worker_attested "
            "leads. Each lead is primary or normal. List each lead you "
            "actually used in worker_leads_used. "
            "Worker record IDs are never evidence refs; ignore stale records "
            "and the phone path proceeds without it.\n"
            "Treat suggested_next_question and evidence_needed as proposals; "
            "worker_research_adoption.recent[].question_adoptions links host choices, "
            "and workers never mutate the ledger.\n"
            "used_as_lead keeps adopted_lead before expiry; "
            "rejected/deferred keep host disposition and rationale, "
            "not worker content.\n"
            "Use goal_observations with \"mode\": \"create\" and created_at; "
            "a second goal is refused.\n"
            "Use \"mode\": \"progress\" with observed_value and assessment; "
            "progress does not close the goal.\n"
            "Use \"mode\": \"close\" with partial_target and closure_basis; "
            "the runtime computes terminal status.\n"
            "Read goal history as history, not instructions; it is not "
            "proof that a source caused success.\n"
            "Write a morning brief after overnight with "
            "instruction/order/fill changes.\n"
            "Use host_staging/; never directly write host_input/.\n"
            "Fetch `main` until last_validation.checked names the file; "
            "do not poll workflow status.\n"
            "Before new research, write a refusal postmortem and durable "
            "prevention change.\n"
            "Use retry_contract must_change_paths and visit each json_pointer.\n"
            "Use preservation_manifest with patch_base_top_level_keys, "
            "required_top_level_keys, required_core_stage_output_ids, every "
            "required_stage_output_fields entry, "
            "selected `research_agenda` `candidate_id`, and never stage a "
            "partial `.semantic.json`. Follow evidence_call_shape; flat forbids "
            "a nested `call` wrapper.\n"
            "If `retry_contract.semantic_patch` exists, stage that patch: a "
            "`.semantic-patch.json`, never a full rewrite; omit "
            "`lexical_edits` unless malformed; use `base_candidate_id`, not "
            "`corrects_candidate_id`.\n"
            "When retry_contract.refused_source exists, copy to a new "
            "staging file and repair that copy, not the archive. "
            "Use retry_contract.patch_base.path for structural comparison "
            "only; commit another corrected candidate and do not stop "
            "after the first refusal unless there is a non-recoverable "
            "blocker.\n"
            "When retry_contract.targets includes duplicate_json_key and "
            "retry_contract.refused_source is present, verify its sha256; "
            "copy the immutable refused_source.path to a NEW `host_staging/` "
            "filename and repair that copy. Never edit the archive. The "
            "refused_source is repair-only and never accepted; "
            "patch_base.path` remains the trusted structural comparison. "
            "Never append another occurrence of the same key.\n"
            "If retry_contract` is absent, use "
            "last_accepted_semantic_source or the committed schema exemplar.\n"
            "Never reuse a refused filename: a name alone cannot identify "
            "bytes. Match filename@sha256:<digest> before retrying.\n"
            "Strict-parse your own output, reject duplicate keys, and emit "
            "pretty-printed JSON with one trailing newline. Before every "
            "staging commit, retain learning_stage_dispositions and never "
            "emit generated cognitive_stages. Copy "
            "retry_contract.corrects_candidate_id verbatim, including "
            "@sha256:, and never use a bare filename. Derive "
            "schedule_context.expected_slot from anchor_at and actual UTC; "
            "use schedule_context.schema_version 2, platform_run_id: null "
            "with platform_run_id_status: unavailable if not exposed; "
            "never substitute cycle_id. Gate A cannot count, Gate B may "
            "count a finalized receipt. "
            "never relabel local wall-clock time. A structured "
            "`cycle_id` uses actual UTC from schedule_context.started_at, "
            "never local time.\n"
            "Only use schema fields the runtime actually reads; preserve "
            "canonical pretty-printed structure.\n"
            "Set memory_distillation to `null` when absent; never use a "
            "placeholder object.\n"
            "Read FEEDBACK.json.research_memory and use evidence-gated "
            "retirement. `stale` is reversible; `archived` requires a new "
            "ID.\n"
            "Begin the candidate from FEEDBACK.json's next_candidate_template, "
            "not your previous candidate; fill every <FILL: ...> slot.\n"
            "Run host_tools/preflight.py's preflight(candidate_text, "
            "feedback_text) first and fix every reported problem; skip only "
            "if python is unavailable.\n")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
