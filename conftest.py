"""Core runs without a profile. Tests that need one say so.

Most of the suite is synthetic: it builds its fixtures in a tmpdir and
never touches operator state. A minority reads the live journal, the
delivery ledger or the archive, and those only mean something when a
profile is attached.

Before the split both kinds passed in the same checkout, because the
checkout WAS the profile. Now that the code ships on its own, a test
that silently reads a missing journal would either fail for everyone who
clones the repo, or -- worse -- be "fixed" by pointing it at whatever
directory happened to be nearby.

So they are marked. Without a profile they skip and say why. With one
they run exactly as before. A skipped test is visible in the summary; a
test quietly reading the wrong tree is not.

    python3 -m pytest runtime/                      # synthetic only
    SOVEREIGN_PROFILE_DIR=~/my-data python3 -m pytest runtime/   # all
"""

import os

import pytest

from runtime.cutover_activation import EVERY_ELIGIBLE_ACTIVE, state_override
from runtime.held_quantities import PRIVATE_ROOT_ENV
from runtime.profile_paths import PROFILE_DIR_ENV, profile_root

# Modules whose tests read live operator state rather than building it.
PROFILE_DEPENDENT_MODULES = frozenset({
    "test_archive_integrity",
    "test_delivery_state",
    "test_high_water",
    "test_integrity",
    "test_measurement",
    "test_sandbox",
})

# Classes inside otherwise-synthetic modules that read a real cycle,
# rejected candidate or manifest from the operator's directories. Marked
# individually so the ~1200 synthetic tests around them keep running.
PROFILE_DEPENDENT_CLASSES = frozenset({
    "TheOptInPathIsActuallyExercisedTests",
    "ValidationFeedbackPreservesExecutorDataTests",
    "LearningDispositionValidationTests",
    "ExecutionStateIsDerivedTests",
    "FullCycleEnvelopeValidationTests",
    "KnownInstructionRecoveryTests",
    "ToolManifestValidationTests",
    # host_tools/js_helpers_test.mjs reads the profile's runs/SCHEDULE.json.
    "HostHelpersNodeTest",
})


# Single tests that read one operator's live state (brain/rules, operator/,
# the journal, accepted archives, the live FEEDBACK) rather than building it.
PROFILE_DEPENDENT_TESTS = frozenset({
    "test_admission_repair_cutover::RepersistAfterCutoverTests::test_every_main_pass_over_a_repaired_cycle_stays_clean",
    "test_calibration_forecasts::DeferRuleTests::test_condition_binds_only_after_the_operator_approves",
    "test_checkpoint07_contract_smoke::Checkpoint07ContractSmokeTests::test_manual1_retry7_rejected_archive_is_exact_and_still_refused",
    "test_checkpoint07_contract_smoke::Checkpoint07ContractSmokeTests::test_v2fresh_retry7_adoption_is_not_misidentified_as_manual1_retry7",
    "test_checkpoint07_contract_smoke::Checkpoint07ContractSmokeTests::test_v2r115_rejected_archive_is_exact_and_still_refused",
    "test_checkpoint07_contract_smoke::Checkpoint07ContractSmokeTests::test_v2r115_retry1_adoption_is_bound_to_exact_rejected_source",
    "test_decision_rules::BuyBackPredicateTests::test_a_put_bought_back_on_its_own_is_flagged",
    "test_decision_rules::BuyBackPredicateTests::test_rolls_sales_opening_buys_and_calls_pass",
    "test_decision_rules::BuyBackPredicateTests::test_the_proposed_buy_back_rule_is_shadowed_from_the_start",
    "test_decision_rules::CallRollPredicateTests::test_a_short_call_rolled_up_for_a_debit_is_flagged",
    "test_decision_rules::CallRollPredicateTests::test_other_instructions_pass",
    "test_decision_rules::CallRollPredicateTests::test_the_combo_limit_decides_when_leg_prices_are_missing",
    "test_decision_rules::DispositionParsingTests::test_last_line_wins_and_a_pinned_version_must_match",
    "test_decision_rules::PlanningTests::test_only_finalized_cycles_decided_after_approval_are_checked",
    "test_decision_rules::PlanningTests::test_two_leg_creates_resolve_terms_by_contract_identity",
    "test_decision_rules::ProfileTests::test_a_changed_rule_without_a_version_bump_is_a_conflict_not_a_rewrite",
    "test_decision_rules::ProfileTests::test_a_rejected_rule_writes_no_new_shadow",
    "test_decision_rules::ProfileTests::test_a_rejection_withdraws_the_rule_from_feedback",
    "test_decision_rules::ProfileTests::test_approval_hands_later_decisions_over_to_rule_check",
    "test_decision_rules::ProfileTests::test_approved_checks_are_appended_once_and_summarised",
    "test_decision_rules::ProfileTests::test_decisions_before_the_start_are_never_shadowed",
    "test_decision_rules::ProfileTests::test_feedback_counts_cap_recent_hits_and_bind_nothing",
    "test_decision_rules::ProfileTests::test_nothing_happens_without_an_approval",
    "test_decision_rules::ProfileTests::test_proposed_rules_are_shadowed_once_and_never_rewritten",
    "test_decision_rules::ProfileTests::test_proposed_rules_show_their_replay_verdict_or_pending",
    "test_decision_rules::ProfileTests::test_rule_lines_name_the_deciding_cycle_and_symbol_of_approved_rules",
    "test_decision_rules::RollOutPredicateTests::test_a_put_rolled_out_at_the_same_or_a_higher_strike_is_flagged",
    "test_decision_rules::RollOutPredicateTests::test_calls_mirror_and_other_instructions_pass_or_are_not_evaluable",
    "test_decision_rules::RuleFileTests::test_an_invalid_file_is_skipped_with_a_warning",
    "test_decision_rules::RuleFileTests::test_book_specific_text_is_refused",
    "test_decision_rules::RuleFileTests::test_committed_proposals_are_valid_generic_and_unapproved",
    "test_decision_rules::RuleFileTests::test_defer_to_market_is_host_applied_from_mac_calibration",
    "test_decision_rules::RuleFileTests::test_unknown_keys_bad_action_and_filename_mismatch_are_refused",
    "test_decision_rules::RunnerTests::test_a_proposed_rule_is_shadowed_after_finalization_and_binds_nothing",
    "test_decision_rules::RunnerTests::test_an_approved_rule_flags_the_staged_put_after_finalization",
    "test_decision_rules::RunnerTests::test_without_approval_the_pass_writes_no_rule_records",
    "test_decision_rules::ShadowPlanningTests::test_only_proposed_instruction_term_rules_from_the_start_are_shadowed",
    "test_decision_rules::ShadowPlanningTests::test_would_fire_would_pass_and_not_evaluable_for_both_evaluators",
    "test_decision_rules::TenorPredicateTests::test_a_combo_is_judged_by_its_new_leg",
    "test_decision_rules::TenorPredicateTests::test_decision_date_is_the_utc_calendar_date",
    "test_decision_rules::TenorPredicateTests::test_explicit_fields_iso_compact_and_occ_forms",
    "test_decision_rules::TenorPredicateTests::test_ibkr_description_expiry_is_counted_from_the_decision_date",
    "test_decision_rules::TenorPredicateTests::test_missing_or_ambiguous_terms_are_not_evaluable",
    "test_decision_rules::TenorPredicateTests::test_private_book_predicates_are_never_evaluated_here",
    "test_decision_rules::TenorPredicateTests::test_rules_apply_only_to_new_short_puts",
    "test_decision_rules::TenorPredicateTests::test_the_instruction_good_till_expiration_is_not_a_contract_expiry",
    "test_instruction_binding_cutover::RepersistAfterCutoverTests::test_every_main_pass_stays_clean",
    "test_opportunity_ref_alias::OpportunityRefAliasTests::test_already_prefixed_follow_up_ref_is_left_unchanged",
    "test_opportunity_ref_alias::OpportunityRefAliasTests::test_bare_qzxxmacro3_follow_up_refs_are_prefixed_and_validate",
    "test_opportunity_ref_alias::OpportunityRefAliasTests::test_unknown_bare_follow_up_ref_stays_invalid",
    "test_prompt_invariants::HostBriefRuleSurvivalTests::test_every_checklist_rule_survives_in_the_brief_or_its_named_target",
    "test_prompt_invariants::HostBriefRuleSurvivalTests::test_losing_each_rule_is_caught_even_when_its_pointer_survives",
    "test_prompt_invariants::HostTaskSafetyLinesTests::test_the_committed_host_task_states_every_invariant",
    "test_protocol_v2_slice4::CutoverGateTests::test_committed_switch_is_off",
    "test_protocol_v2_slice4::PromptTests::test_both_prompts_state_the_optional_report",
    "test_protocol_v2_slice5::CutoverGateTests::test_committed_switch_is_off",
    "test_protocol_v2_slice5::PromptTests::test_host_task_states_the_sparse_rule",
    "test_run_host_cycle::FullCycleEnvelopeRunsEveryCommittedStageTests::test_refusal_before_gate_window_is_final",
})

# Tests that drive operator tooling under ops/ which the shared core does not
# ship (the Mac private book, Flex, analysts, parity and canary tools). They
# run in a checkout that has the file and skip, visibly, everywhere else.
OPERATOR_TOOLING_TESTS: dict[str, str] = {
    "test_account_data_cutover::AdmissionTests::test_projection_is_checked_against_private_book_without_publishing_it": "ops/book_reconcile.py",
    "test_azure_always_on::AzureAlwaysOnScriptTests::test_apply_refuses_an_approval_that_does_not_match": "ops/azure_always_on.sh",
    "test_azure_always_on::AzureAlwaysOnScriptTests::test_apply_without_the_approval_file_refuses_with_exit_1": "ops/azure_always_on.sh",
    "test_azure_always_on::AzureAlwaysOnScriptTests::test_approved_apply_names_the_subscription_on_every_call": "ops/azure_always_on.sh",
    "test_azure_always_on::AzureAlwaysOnScriptTests::test_dry_run_is_the_default_prints_commands_and_creates_nothing": "ops/azure_always_on.sh",
    "test_azure_worker::AzureWorkerTests::test_static_discovery_plist_marks_primary": "ops/com.sovereign.azureworker.azure.a.discovery.plist",
    "test_buy_to_open_cutover::ReadSideTests::test_the_card_and_digest_say_do_not_transmit": "ops/operator_digest.py",
    "test_coordinator_notes::test_the_cli_adds_a_note_and_drops_expired_ones": "ops/coordinator_note.py",
    "test_feedback_diet::ReaderTests::test_the_other_readers_get_the_same_or_refuse": "ops/astra_analysts.py",
    "test_forecast_resolver::ResolverExecutionBoundaryTests::test_history_replay_disables_the_resolver_in_both_subprocesses": "ops/history_replay_check.py",
    "test_instruction_chain::FlexFillAllocationTests::test_a_leg_deleted_with_read_back_takes_no_lone_fill": "ops/flex_fills.py",
    "test_instruction_chain::FlexFillAllocationTests::test_the_10_28_statement_fills_only_102_103_and_104": "ops/flex_fills.py",
    "test_memory_packets::BrainReportMemoryTests::test_the_daily_report_prints_the_weekly_memory_counters": "ops/brain_report.py",
    "test_protocol_v2_slice3::ParityConversionTests::test_conversion_copies_status_and_never_completes_a_stage": "ops/protocol_v.py",
    "test_protocol_v2_slice4::ParityStripTests::test_strip_removes_only_the_report_and_its_carry_declaration": "ops/protocol_v.py",
    "test_protocol_v2_slice5::CanaryTests::test_canary_fails_on_warning_missing_marker_or_unbound_record": "ops/protocol_canary.py",
    "test_protocol_v2_slice5::CanaryTests::test_canary_passes_with_marker_and_verified_finalization": "ops/protocol_canary.py",
    "test_protocol_v2_slice5::CanaryTests::test_no_change_rows_a_host_still_sends_are_informational": "ops/protocol_canary.py",
    "test_protocol_v2_slice5::CanaryTests::test_template_shape_detector": "ops/protocol_canary.py",
    "test_protocol_v2_slice5::ParityStripTests::test_strip_removes_only_no_change_rows": "ops/protocol_v.py",
    "test_put_cash_coverage_cutover::ReadSideTests::test_an_unreadable_right_carries_its_own_flag": "ops/operator_digest.py",
    "test_put_cash_coverage_cutover::ReadSideTests::test_only_the_flagged_epoch_and_its_card_carry_the_flag": "ops/operator_digest.py",
    "test_put_cash_coverage_cutover::ReadSideTests::test_the_digest_says_do_not_transmit": "ops/operator_digest.py",
    "test_raw_account_shapes::test_the_exempt_records_only_shrink": "ops/raw_shape_exempt_records.json",
    "test_thesis_premises::test_activation_tool_runs_discrimination_on_production_intake": "ops/cutover_activation.py",
    "test_work_order::DutyTests::test_a_duty_label_says_what_it_asks": "ops/decision_quality.py",
}


def _profile_attached() -> bool:
    """A profile is attached when it is set and actually has a journal."""
    if not os.environ.get(PROFILE_DIR_ENV, "").strip():
        return False
    return (profile_root() / "audit").is_dir()


def _node(item) -> str:
    module = item.module.__name__.rsplit(".", 1)[-1]
    klass = item.cls.__name__ if item.cls else ""
    return "::".join(part for part in (module, klass, item.name) if part)


def pytest_collection_modifyitems(config, items):
    from runtime.profile_paths import code_root

    for item in items:
        needed = OPERATOR_TOOLING_TESTS.get(_node(item))
        if needed and not (code_root() / needed).exists():
            item.add_marker(pytest.mark.skip(
                reason=f"needs operator tooling {needed}, not in the shared core"))
    if _profile_attached():
        return
    skip = pytest.mark.skip(
        reason=(
            f"needs operator state; set {PROFILE_DIR_ENV} to a profile "
            f"containing audit/ to run it"
        )
    )
    for item in items:
        module = item.module.__name__.rsplit(".", 1)[-1]
        klass = item.cls.__name__ if item.cls else ""
        if (
            module in PROFILE_DEPENDENT_MODULES
            or klass in PROFILE_DEPENDENT_CLASSES
            or _node(item) in PROFILE_DEPENDENT_TESTS
        ):
            item.add_marker(skip)


# Effective-dated revisions: a unit test sees every revision active from its
# date (runtime/cutover_activation.py); test_cutover_activation turns it off.
@pytest.fixture(autouse=True)
def _every_eligible_revision_active():
    with state_override(EVERY_ELIGIBLE_ACTIVE):
        yield


@pytest.fixture(scope="session")
def _empty_private_root(tmp_path_factory):
    return tmp_path_factory.mktemp("no-private")


@pytest.fixture(autouse=True)
def _no_private_book(_empty_private_root, monkeypatch):
    """Tests never read the operator's private book (held quantities,
    runtime/held_quantities.py): the private root points at an empty
    directory unless a test sets its own."""
    monkeypatch.setenv(PRIVATE_ROOT_ENV, str(_empty_private_root))


@pytest.fixture(autouse=True)
def _no_ci_executor_environment(monkeypatch):
    """Tests run as the local primary executor wherever the suite runs.
    The executor-origin guard (run_host_cycle._validate_executor_origin)
    refuses local_primary under GitHub Actions or a Container Apps job, so
    the runner's own variables would fail every default-origin test. A test
    that needs one of those environments sets it itself."""
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("CONTAINER_APP_JOB_EXECUTION_NAME", raising=False)


@pytest.fixture(scope="session")
def _head_export_template():
    """Keep one read-only HEAD export; every candidate still gets its own tree."""
    import os
    import shutil
    from pathlib import Path

    from runtime.sandbox import export_head

    repo = Path(__file__).resolve().parent
    cache = repo / ".history_replay_work" / f"pytest-head-export-{os.getpid()}"
    cache.mkdir(parents=True)
    try:
        yield repo, cache, export_head
    finally:
        shutil.rmtree(cache)


@pytest.fixture
def cached_head_export(_head_export_template, monkeypatch):
    import subprocess
    from pathlib import Path

    from runtime import measurement, sandbox
    from runtime.test_fixture_copy import copy_fixture_tree

    repo, cache, export_head = _head_export_template

    def export(repo_root, destination):
        source = Path(repo_root).resolve()
        if source != repo:
            return export_head(repo_root, destination)

        head = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            check=True, capture_output=True, text=True,
        ).stdout.strip()
        template = cache / head
        if not template.exists():
            export_head(repo, template)

        copy_fixture_tree(template, Path(destination))

    monkeypatch.setattr(sandbox, "export_head", export)
    monkeypatch.setattr(measurement, "export_head", export)
