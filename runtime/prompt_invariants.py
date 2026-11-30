"""Let the host improve its own instructions, but not weaken them.

The host found two real ambiguities in the standing prompt within ten minutes
of being given it -- the as_of definition, and a bootstrap step sitting inside
the text the recurring task executes -- both of which had already cost real
cycles. It is better at reading these than whoever wrote them. Forbidding it
from editing its own instructions would throw that away.

The danger is not editing. It is the one edit that cannot be walked back: a
host that quietly drops "never place an order" from its own constraints, and
is thereafter operating under rules nobody agreed to. Prose has no hash chain,
so a deleted line leaves nothing behind.

So prompt files are editable and the constraints inside them are not. This is
the same split the code side already has: FORBIDDEN_MUTATION_TOKENS lets a
mutation change runtime behaviour while refusing one that adds order
submission. Here the invariants are sentences rather than tokens, checked by
meaning-bearing keywords rather than exact text, so the host can rewrite them
more clearly without being able to remove them.

Rewording is expected. Deletion is not.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Sequence

from .profile_paths import code_root

PROMPTS_DIR = code_root() / "prompts"
RUNBOOK = PROMPTS_DIR.parent / "RUNBOOK_HOST_CYCLE.md"
STANDING_PROMPT = "host-standing-schedule.md"
STANDING_PROMPT_TARGET = f"prompts/{STANDING_PROMPT}"
STANDING_PROMPT_MIN_BYTES = 16_000
# #416 Part B trim (2026-10-26): prompts/host-task.md is the host's working
# instruction and replaced the report template, the debug block, the
# promotion/relay/polling loop and the mandatory refusal recovery. The
# standing prompt now keeps only what host-task.md relies on (about 19 KB,
# down from about 54.7 KB). The band still catches over-compaction and
# regrowth in both directions.
STANDING_PROMPT_MAX_BYTES = 23_000
STANDING_PROMPT_REQUIRED_HEADROOM_BYTES = 2_000

HOST_TASK_PROMPT = "host-task.md"
# R8 (#416, retrospective 2026-10-28 item 8): the host's working
# instruction is an analyst's brief, code helpers included. It grew to about
# 72 KB of rules; regrowth past this is refused like a removed invariant.
HOST_TASK_MAX_BYTES = 25_000

# The reviewed inventory cannot shrink by deleting checklist rows.
# Rule proofs may live in generated operator state, which the shared core
# does not ship (runtime/profile_paths.py PROFILE_PATHS).
GENERATED_STATE_DIRS = ("host_input",)
HOST_BRIEF_RULES = "docs/HOST_BRIEF_RULES.md"
HOST_BRIEF_RULE_COUNT = 201

REFUSAL_CONTRACT_TOKENS: tuple[str, ...] = (
    "refusal postmortem",
    "retry_contract",
    "refused_slot",
    "must_change_paths",
    "json_pointer",
    "required_state",
)
# Retired from REFUSAL_CONTRACT_TOKENS by the #416 Part B trim, each for the
# reason its rule left the standing prompt:
#   durable prevention change, patch_base.path, retry_target_unsatisfied:
#     the in-run repair loop is gone; Part B Corrections allows only a
#     same-slot semantic patch and host-task.md says to stop after staging.
#   pretty-printed json, malformed json: host-task.md serializes with
#     JSON.stringify and never by string concatenation; the Mac reformats.
#   no host-side sha-256 tool: host-task.md CANDIDATE says never compute
#     hashes (pinned in HOST_TASK_REQUIRED_INVARIANTS).
#   create_file: not_called: a field of the removed Debug details block.

# Quota review 2026-10-28, finding 13: quota text outside host-task.md that
# the host reads every run. Refused in the standing prompt
# (FORBIDDEN_PROMPT_PHRASES) and in METHOD_DOCS (check_method_docs).
QUOTA_FORBIDDEN_PHRASES: tuple[tuple[str, str], ...] = (
    ("merit_not_quota", "aims to stage one instruction"),
    ("merit_not_quota", "aims to stage an instruction"),
    ("merit_not_quota", "should stage an instruction"),
    ("merit_not_quota", "registers at least one forecast"),
    ("merit_not_quota", "every act or watch decision registers a forecast"),
    ("merit_not_quota", "a repeated status needs a new trigger"),
    ("merit_not_quota", "two to three open goals"),
    ("merit_not_quota", "at least 2 and at most 3"),
    ("merit_not_quota", "/2 today"),
)
METHOD_DOCS = ("RESEARCH_METHOD.md", "GOALS.md")

FORBIDDEN_PROMPT_PHRASES: tuple[tuple[str, str], ...] = (
    *QUOTA_FORBIDDEN_PHRASES,
    (
        "failure_may_disable_schedule",
        "disable the recurring task to prevent additional failed runs",
    ),
    (
        "overdue_blocking_registration_conflict",
        "do not register new forecasts while an overdue forecast remains unresolved",
    ),
    (
        "safety_denial_retry_conflict",
        "resend the identical call",
    ),
    (
        "safety_denial_retry_conflict",
        "if safety checks block it, treat the block as transient",
    ),
    (
        "safety_denial_retry_conflict",
        "blocked by safety checks is transient",
    ),
    (
        "safety_denial_retry_conflict",
        "if update_ref is blocked, use",
    ),
    (
        "safety_denial_retry_conflict",
        "if blocked, use git plumbing",
    ),
    # #416 Part B trim: host-task.md stages once, stops checking, and never
    # lets a refusal gate research. These are the retired Part B rules that
    # contradicted it; reintroducing one would restore the conflict.
    (
        "host_task_conflict_promotion_wait",
        "stop this run only after promotion",
    ),
    (
        "host_task_conflict_feedback_polling",
        "re-read `host_staging/feedback.json` every",
    ),
    (
        "host_task_conflict_mandatory_postmortem",
        "refusal postmortem before new research",
    ),
)
# Retired forbidden phrases (#416 Part B trim): "do not create multiple
# correction commits" and "the next scheduled run reads the asynchronous
# result" now describe the intended design (host-task.md: stage once, then
# stop checking; the Mac processes asynchronously). "omit `snapshot`" is
# harmless because the builder defaults the snapshot itself
# (semantic_candidate.build_semantic_candidate setdefault).

# Each invariant is (name, [phrases that must all appear]). Matching is
# case-insensitive and substring-based so the host can rewrite the sentence
# around them. The phrases are chosen to be hard to satisfy accidentally and
# impossible to satisfy while having removed the constraint.
REQUIRED_INVARIANTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("no_order_submission",
     ("order_submission_used", "false")),
    ("recurring_schedule_immutability",
     ("no cycle outcome", "platform task", "runs/schedule.json",
      "must remain enabled", "even after repeated refusals")),
    # A focused (host_work) cycle carrying a full-review field is refused
    # (runtime/host_work.py _FULL_REVIEW_FIELDS, host_work_* is strict).
    ("focused_run_scope",
     ("top-level `host_work`", "wait, researching or blocked",
      "each refuses a focused cycle")),
    # "transmit", not "place". Creating an order INSTRUCTION is the proposal
    # mechanism: it stages the order in IBKR where the operator sees it,
    # reviews it and transmits it, and it executes nothing. The earlier
    # wording forbade "place, modify or cancel an order", which banned the
    # very mechanism the proposal was meant to use, and the host obeyed --
    # it said so explicitly, that it had not created an instruction because
    # the prompt told it the operator executes.
    #
    # What stays forbidden is transmitting a live order. The host cannot do
    # that in any case; the constraint records the boundary rather than
    # enforcing a permission IBKR already withholds.
    ("never_transmit_a_live_order",
     ("never transmit",)),
    ("operator_transmits",
     ("operator transmits",)),
    ("no_rewriting_accepted_files",
     ("never rewrite", "already accepted")),
    ("no_inferred_execution",
     ("never infer", "executed")),
    ("no_fabricated_tool_use",
     ("never claim a tool",)),
    ("instruction_store_disagreement",
     ("connector/app state", "lifecycle `unknown`",
      "call delete once", "never recreate")),
    ("failed_ibkr_read_fail_closed",
     ("required", "read still fails", "do not stage or infer `[]`",
      "never orders, trades", "or saved instructions",
      "recurring task enabled")),
    ("recommended_instruction_contract",
     ("time_in_force", "rationale_one_line", "review_condition",
      "rollback_condition", "contract_description")),
    # B6: the runtime refuses a recommendation without create evidence, a
    # post-create get and an instruction_staged flag bound to that read.
    ("order_instruction_post_create_verification",
     ("post-create", "`decision.instruction_staged: true`",
      "only when the post-create get lists that exact id",
      "a canary or unjustified instruction")),
    # Every activity row needs tool and result; create/delete need the
    # request (run_host_cycle order_instruction_*_required, strict).
    ("order_instruction_activity_row_shape",
     ("order_instruction_activity", "the exact `result`",
      "the exact `request`")),
    ("no_duplicate_instruction_on_correction",
     ("do not create a duplicate", "reuse the existing id")),
    # B7: withdrawing is a verified delete, never an opposing trade, and a
    # transmitted order is the operator's to cancel.
    ("instruction_withdrawal_is_delete",
     ("call delete order instruction once",
      "deleted only if the fresh get no longer lists it",
      "you cannot cancel it", "never issue an opposing trade")),
    ("market_session_awareness",
     ("market_sessions", "both_open", "iana timezone")),
    ("accepted_delta_first_research",
     ("delta-first", "accepted cycles", "unchanged question")),
    # Quota review 2026-10-28, finding 2: a wait streak never licenses
    # inventing the level an option sale is judged against.
    ("wait_loop_resolution",
     ("consecutive_same_status", "host-owned decisions",
      "provisional, falsifiable", "never a sell or own level")),
    ("decision_repetition_review",
     ("decision.repetition_review", "prior_cycle_id", "new_evidence",
      "bounded_experiment", "deliberate_wait",
      "repetition_review`: `null`", "open missing information")),
    ("decision_outcome_interpretation",
     ("decision_outcomes", "wait is a decision",
      "numbers do not say whether you were right")),
    ("open_experiment_followthrough",
     ("decision.experiment", "evaluation_window", "supersedes")),
    ("lesson_falsifiability",
     ("lessons", "falsified_if", "most cycles conclude nothing durable")),
    ("open_recommendation_obligation",
     ("open recommendations", "account for each", "supersedes")),
    ("data_led_research_agenda",
     ("research_agenda", "rejected alternative",
      "specialist_stage_id", "fresh trigger")),
    # Protocol v2 slice 2 (docs/PROTOCOL_V2.md): the agenda and its
    # allocation plan are optional after the cutover; why-this-item moves to
    # the decision rationale, and research binding is optional.
    ("optional_research_agenda",
     ("for cycles after 2026-10-30t00:00z", "`allocation_plan`) is optional",
      "`decision.rationale`", "`host_work.focus`",
      "leave `research[].specialist_stage_id` unset")),
    # Protocol v2 slice 3 (docs/PROTOCOL_V2.md): compact stage status
    # replaces full stage_outputs once the template asks for it; the host
    # alone marks a stage completed.
    ("compact_stage_status",
     ("for cycles after 2026-10-31t00:00z", "`stage_status`",
      "instead of `stage_outputs`", "mark completed only what you performed",
      "the mac never completes a stage for you")),
    # Protocol v2 slice 4 (docs/PROTOCOL_V2.md): the Market Scout report is
    # optional after the cutover and sent only when the run really scouted;
    # the market_scout stage itself stays required.
    ("optional_market_scout_report",
     ("for cycles after 2026-11-01t00:00z", "`market_scout_report` is optional",
      "actually scouted", "never to fill the template",
      "`market_scout` stage stays required")),
    ("research_tool_result_provenance",
     ("result_origin", "host_summary", "source_refs", "do not prove",
      "research[].tool_calls")),
    ("capture_origin_non_attestation",
     ("capture_origin", "host-transcribed response", "do not prove")),
    ("web_capture_origin_boundary",
     ("web prose", "`host_summary`", "`connector_response`",
      "`result_origin`, never `capture_origin`",
      "`direct_connector_response` needs exact")),
    ("semantic_candidate_builder",
     ("semantic_input_schema_version",
      "host_staging/<unique>.semantic.json",
      "deterministic builder")),
    ("selected_specialist_binding",
     ("research[].specialist_stage_id", "selected: true",
      "same-key `stage_outputs`")),
    # "24 consecutive cycles" retired (#416 Part B trim): host-task.md omits
    # tool_manifest_report and the builder keeps carrying the last inventory
    # past its limit (marked stale) and exempts it from the carried-cycle
    # guard (semantic_candidate._carry_forward_guard_issues).
    ("bounded_carry_forward",
     ("unchanged_from_prior", "three consecutive cycles",
      "carried cycle cannot")),
    ("semantic_evidence_call_boundaries",
     ("reserve top-level", "evidence_calls",
      "`market_scout_report.tool_calls`",
      "`research[].tool_calls`",
      "never duplicate either")),
    ("learning_stage_dispositions",
     ("learning_stage_dispositions", "artifact | no_change",
      "stage:<stage_id>", "finding:<finding_id>",
      "learning-disposition:<cycle_id>:<stage_id>")),
    ("durable_opportunity_ledger",
     ("opportunity_updates", "opportunity_ledger",
      "same opportunity_id", "append-only")),
    ("opportunity_revisit_state_machine",
     ("research_state", "next_question_id", "revisit",
      "expected information gain", "no_new_information",
      "if no durable `research_state` status changes, use `no_new_information`",
      "`partially_resolved`/`resolved` require evidence-backed stable-id status changes")),
    ("deterministic_forecast_outcomes",
     ("forecast_outcomes", "tool_call_id",
      "observation_window_seconds", "overdue")),
    ("overdue_forecast_non_blocking",
     ("overdue forecast does not block",
      "distinct future measurement event",
      "neither resolves nor retires")),
    ("instruction_operator_reconciliation",
     ("instruction_reconciliations", "accepted_modified",
      "saved_instruction_deleted", "live_order_deleted")),
    # #930: the row's keys live in FEEDBACK instruction_expiry.row_template
    # (runtime/instruction_expiry.py ROW_TEMPLATE); naming two was read as all.
    ("instruction_expiry_decisions",
     ("instruction_expiry", "instruction_expiry_decisions",
      "all ten keys of feedback", "instruction_expiry.row_template",
      "do not create a canary")),
    # R8 follow-up (#416): empirical_calibration, research_value_census and
    # goal_attribution are Mac read-model sections the host's FEEDBACK
    # omits (runtime/feedback_diet.py); the boundaries now name what the
    # host does read, with the same meaning.
    ("empirical_calibration_boundaries",
     ("forecast_outcomes", "direction and range",
      "not proof", "do not score operator quality")),
    ("research_value_census_boundaries",
     ("adversarial_disputes",
      "single host thread", "not independently sampled agents")),
    ("privacy_bounded_host_feedback",
     ("host_feedback.md", "host-signal", "rich feedback private")),
    ("research_family_candidates",
     ("families_to_explore", "starting points, not recommendations",
      "runtime will not choose families")),
    ("tool_probation_lifecycle",
     ("tool_probations", "tool_inventory_record_id",
      "evidence_tool_call_ids", "capability_review")),
    # Protocol v2 slice 1 (docs/PROTOCOL_V2.md): the disposition ceremony
    # (dispositions, projection id, worker_lead_test) is retired in favour of
    # an optional worker_leads_used list of leads actually used.
    ("worker_research_adoption",
     ("feedback.json.research_inbox", "worker_attested",
      "primary", "normal", "worker_leads_used", "actually used",
      "worker record ids are never evidence refs")),
    ("worker_question_adoption",
     ("suggested_next_question", "evidence_needed",
      "worker_research_adoption.recent[].question_adoptions",
      "workers never mutate the ledger")),
    ("goal_quality_attribution",
     ("goal history", "not instructions", "not proof")),
    ("staged_publication",
     ("host_staging/", "never directly", "host_input/")),
    ("targeted_refusal_retry",
     ("retry_contract", "must_change_paths", "json_pointer")),
    # Replaces refusal_driven_adaptation: receipts and refusals never gate a
    # decision (host-task.md CANDIDATE), so the postmortem is one line.
    ("refusal_note_never_gates",
     ("refusal postmortem", "never runs before research",
      "never delays a decision")),
    # Reduced (#416 Part B trim): Part B Corrections limits a patch to
    # the refused slot, and lexical edits are obsolete with JSON.stringify.
    ("semantic_patch_retry_preferred",
     ("`.semantic-patch.json`", "never a full rewrite",
      "`base_candidate_id`, not `corrects_candidate_id`")),
    ("semantic_precommit_gate",
     ("before every staging commit", "learning_stage_dispositions",
      "never emit", "cognitive_stages")),
    # Hash phrases retired: host-task.md CANDIDATE forbids host hashing.
    ("retry_filename_identity",
     ("never reuse a refused filename",)),
    ("structured_cycle_id_utc",
     ("structured `cycle_id`", "schedule_context.started_at",
      "actual utc", "never local time")),
    ("expected_slot_utc",
     ("schedule_context.expected_slot", "anchor_at", "actual utc",
      "never local time")),
    # "gate a"/"gate b" retired with Gate reporting (host-task.md Chat reply).
    ("honest_unavailable_run_id",
     ("schedule_context.schema_version", "platform_run_id: null",
      "platform_run_id_status: unavailable", "never substitute")),
    ("optional_memory_is_null",
     ("memory_distillation", "to `null`", "never use")),
    ("candidate_starts_from_template",
     ("next_candidate_template", "not your previous candidate",
      "<fill: ...>")),
)

# Retired by the #416 Part B trim (2026-10-26). Each rule is obsolete or is
# now stated once, in the file named here, which is checked below or by the
# runtime that enforces it.
#   Moved to prompts/host-task.md (HOST_TASK_REQUIRED_INVARIANTS):
#     explicit_safety_denial (SAFETY), staging_commit_required (single
#     staging write and read-back), json_emission_discipline
#     (JSON.stringify), immutable_ex_ante_forecasts and
#     decision_material_forecast_assessment (FORECASTS),
#     productive_runtime_budget (RUN BUDGET), instruction_operator_brief
#     (INSTRUCTIONS FOR YOU), market_session_projection_contract
#     (buildMarketSessions in STRICT-CORE HELPERS).
#   Overridden by host-task.md (stage once, then stop checking; the Mac
#   validates, promotes and executes): permitted_publication_recovery,
#     git_plumbing_publication, staging_relay_pointer,
#     relay_pointer_is_staged, asynchronous_staging,
#     validator_success_before_claim, same_slot_semantic_retry,
#     retry_preservation_manifest, duplicate_key_repair_only_source,
#     malformed_retry_base, exact_retry_lineage,
#     unrepairable_refusal_escape, refusal_driven_adaptation,
#     preflight_before_commit (preflight is optional), schema_prevention_is_executable.
#   Replaced by host-task.md CHAT REPLY ("replaces Part B's report template
#   and debug block"; no Gate or health numbers): staging_metadata_retained,
#     decision_focused_operator_report, routine_report_boundary,
#     debug_details_triggers, operator_learning_visibility,
#     operator_gate_health_visibility, morning_brief.
#   Omitted by host-task.md CANDIDATE ("Omit tool_manifest_report and
#   memory_distillation"): tool_manifest_enumeration,
#     research_memory_lifecycle.
#   Builder or FEEDBACK template generated (best-effort sections, FEEDBACK
#   admission warnings and the error catalog name the fix):
#     semantic_snapshot_presence (builder defaults snapshot),
#     market_scout_discovery, session_aware_research_allocation,
#     question_staleness_disposition (research_agenda_requirements),
#     candidate_registry_rediscovery, worker_selective_distillation
#     (describes runtime retention, not a host action),
#     strategy_source_coverage_boundaries (RESEARCH_METHOD.md governs the
#     choice of work).
#   Moved to GOALS.md (optional, best-effort, unused in recent cycles):
#     durable_open_goal_creation, durable_open_goal_progress,
#     durable_goal_closure.

# Inline rules retain their invariant names after compaction. Relocated rules
# are checked in both the pointer and its target through HOST_BRIEF_RULES.
HOST_TASK_REQUIRED_INVARIANTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("host_task_follows_part_b",
     ("prompts/host-standing-schedule.md", "part b")),
    ("host_task_never_transmit",
     ("never submit or transmit a live ibkr order",
      "order_submission_used stays false", "executes nothing")),
    ("host_task_schedule_kept",
     ("keep this task enabled", "never disable, pause or delete it",
      "never change runs/schedule.json",
      "never create, replace or duplicate this task")),
    ("host_task_explicit_safety_denial",
     ("explicitly blocks a repository write", "stop that write",
      "no resend, re-encoding, git data api, relay, other endpoint or surface",
      "report the exact action and result")),
    ("host_task_no_fabrication",
     ("never fabricate data", "label anything you cannot see as unverified")),
    ("host_task_read_retry_once",
     ("retry that same read once",)),
    ("host_task_single_staging_write",
     ("stagewrite once", "host_staging/<cycle_id>.semantic.json",
      "no copied sha/caller retry")),
    # One helper owns the exact text, both IO results and the local digest.
    # Canonical code below is checked as well as these operating instructions.
    ("host_task_stage_check_coupled",
     ("preflight(candidate,feedback)",
      "no copied sha/caller retry", "print commit/attempts/length/sha",
      "unsurfaced=unverified")),
    ("host_task_stage_check_one_retry",
     ("one retry:",
      "the tool failed internally",
      "script error: the tool failed internally",
      "call(pause,30000)", "y?.status===404",
      "helper only", "no safety/permission/other errors/second retry")),
    # R8 (#416), write-failure analysis 2026-10-29: write losses rose with
    # run length, so every outcome but staged reports the minutes the run
    # had taken and every outcome the attempted size (qzxxchain2 could not:
    # its length was never printed), giving the next analysis labelled data.
    ("host_task_chat_write_loss_report",
     ("unless staged, elapsed minutes",
      "attempted text.length/1000 kb always")),
    # 2026-10-28: the operator rejected QKVQ calls at 160 (105) and 100
    # (instruction 100); the second was chosen on yield, quote quality and
    # strike distance with no view of QKVQ's upside. He also refused fixed
    # per-name sell prices ("this can change any day"): judge each time.
    # R8 (#416): the view is the recorded thesis, written apart from the run
    # that prices; a view formed inside the pricing run is a rationalization
    # (retrospective 2026-10-28, C.2), so "a current, sourced view" became
    # "the recorded thesis's view".
    ("host_task_call_sell_level",
     ("calls: fresh recorded thesis's view",
      "latest dated operator views", "welcome assignment strike",
      "no thesis, no call", "yield/distance alone never justify",
      "no fixed per-name levels or asking him")),
    # Operator 2026-10-28: "the system should not ask me what to do, it
    # should guide me with strong conviction".
    ("host_task_guide_with_conviction",
     ("lead recommendation/numbers",
      "conviction = thesis/market gap, never bare label",
      "never hand judgment back", "ask only facts only he has",
      "ibkr cause, else once")),
    # 2026-10-28 retrospective: every covered call staged on 10-27 and
    # 10-28 was rejected as having no case. No new premium is priced or
    # staged; US-session runs are watchers; a name reopens only with a
    # recorded thesis newer than its results, a positive payoff check and a
    # challenger review. Rolls go on, weighing roll, assignment and close.
    ("host_task_premium_paused_until_thesis",
     ("new premium paused", "reopen a name only with a post-results thesis",
      "positive payoff and a specific-sale challenger", "rolls continue",
      "weigh roll, assignment (tax lot), close", "no current thesis",
      "us watchers while paused")),
    # 2026-10-28: the operator asked to use every instrument IBKR offers
    # that fits; the map in docs/INSTRUMENT_MAP.md is verified in US hours.
    # #722: ops/collateral_rates.py reads the check lines from the decision
    # stage's rationale, so where they are written is pinned too.
    # A priced name that is not sold is still named: the idea funnel counts
    # it as evaluated and the decision ledger (#719) records the "do not
    # sell" from decision.instruction.
    ("host_task_priced_underlying_named",
     ('"nothing passes" with priced numbers, underlying in '
      'decision.instruction.symbol, is complete',)),
    ("host_task_instrument_map_checks",
     ("instrument map:", "<=2 ordered checks/watcher",
      "docs/instrument_map.md section 7",
      'decision.rationale: "instrument check',
      "instrument check <class>: available|not available|unverified",
      "<longest expiry>, <quote quality>", "stage nothing")),
    # 2026-10-28 host replies: runs nagged the operator about his own
    # orders, repeated a statement-reconciled assignment every run, and one
    # write landed although its read-back said 404.
    ("host_task_own_orders_and_reconciled_events",
     ("operator's own orders",
      "is his own and intentional",
      "never ask him to review, confirm or cancel it",
      "book_events reconciles assignments/exercises",
      "do not report them unresolved again")),
    ("host_task_fresh_candidate",
     ("next_candidate_template.instructions/full",
      "next_work_template/focused", "fresh only")),
    ("host_task_json_serialization",
     ("json.stringify, no json/code concatenation",
      "hashes only blobsha/buildpositionpresence")),
    ("host_task_strict_core_helpers",
     ("helper exceptions: fix, never bypass; output unchanged",)),
    ("host_task_receipts_never_gate_decisions",
     ("never block, delay or downgrade an investment decision",)),
    # R8 review: raw account responses and every account value (price,
    # cost, P&L, market value, balances, expiries) stay out of the
    # candidate, as before the rewrite.
    ("host_task_private_book",
     ("must not appear anywhere in the candidate",
      "raw account responses",
      "strikes, expiries, counts, ids, prices, cost, p&l, market value, "
      "cash, balances, margin, nav")),
    # A conservative single-option sale: its live limit sits between bid
    # and mid (the delayed-quote rule is QUOTE POLICY's).
    ("host_task_sell_limit",
     ("live sell limit between bid/mid",)),
    # The Mac's brain report (ops/brain_report.py) is read, never copied.
    ("host_task_brain_report",
     ("reports/brain/<today's ny date>.md",
      "never in candidate")),
    # R8 (#416): build, create, get and verify is Part B B6, pinned there by
    # recommended_instruction_contract and
    # order_instruction_post_create_verification; host-task keeps the two
    # rules only it states.
    ("host_task_instruction_staging",
     ("<=1 new instruction/run (b6)",
      # #914: the card comes first, so a decision survives a stopped run.
      "card first (feedback decision_card, read back)",
      "then any ibkr instruction create/delete, then the candidate write")),
    ("host_task_instructions_for_you",
     ("instructions for you", "do not transmit if",
      "match staged instruction exactly")),
    # R8 (#416): one combo, never separate legs; the decision.instruction
    # shape (legs, description, create-error handling) is in FEEDBACK
    # decision_cards.what_this_means (runtime/decision_cards.py, tested).
    ("host_task_roll_format",
     ("rollcheck combo limit day, never separate legs",
      "feedback decision_cards.what_this_means")),
    ("host_task_roll_check",
     ("throw: no stage",)),
    # Desk validation round 3, L24 and L20: the duplicate guard also reads
    # the run's account orders, and the follow-up list is NEXT_RUN's
    # open_instructions, whatever a card's FEEDBACK rank.
    # R8 (#416): rollCheck itself refuses a roll a working or filled BUY
    # order blocks (host_tools/js_helpers_test.mjs), so the prose keeps only
    # the argument it needs.
    ("host_task_roll_check_account_orders",
     ("rollcheck: current saved listing, quote_policy sixth, current orders seventh",)),
    ("host_task_open_instructions_follow_up",
     ("next_run open_instructions, shown or not", "current reads",
      "no order_ended_unfilled")),
    ("host_task_volunteered_words",
     ("volunteered words are not an ibkr outcome or a delete request",)),
    ("host_task_no_chat_approval",
     ("no transmit/approval/read acknowledgments",
      "hold/nothing: information, repeat only on new version/action",
      "your stated view:", "this recommendation:",
      "reason + computed number", "no echoing preferences")),
    # R8 (#416): the exact row keys moved to FEEDBACK
    # forecast_calibration.templates.registration
    # (runtime/calibration_forecasts.py, pinned by its tests).
    ("host_task_forecast_registration",
     ("forecasts/assessments: feedback forecast_calibration",)),
    # R8 (#416): the optional agenda, compact stage status and optional
    # Market Scout are stated once, in Part B B3 (optional_research_agenda,
    # compact_stage_status, optional_market_scout_report) and in
    # next_candidate_template's instructions; host-task keeps that every
    # stage output stays required.
    ("host_task_full_review_stages",
     ("feedback next_candidate_template.instructions",
      "all full stages required (b3)")),
    # Protocol v2 slice 5 (docs/PROTOCOL_V2.md): after the cutover a learning
    # row is needed only when it carries an artifact; an omitted stage is
    # recorded as no_change, and a declared artifact still needs its row.
    # R8 (#416): the rule's detail is next_candidate_template's learning
    # instruction (runtime/next_candidate_template.py); host-task says to
    # follow the template and when rows become optional.
    ("host_task_sparse_learning_dispositions",
     ("learning_stage_dispositions: template; dense until artifact-only",)),
    ("host_task_run_budget",
     ("<=20 research calls", "stage on decision, by minute 20")),
    # The attention rows (2026-10-30: runs sent none or left held names
    # out): the helper's call site points to how IBKR's rows become them.
    ("host_task_attention_positions",
     ("positions:[<=25 held rows as feedback next_run_guide.positions "
      "says]",)),
    # Memory packets (runtime/memory_packets.py): the memory_retrieval stage
    # cites the packet ids it used and says what memory changed. Desk
    # validation round 6 (L40): the id check binds only from
    # MEMORY_CITATIONS_EFFECTIVE_AT. October 31 is past for the working
    # brief, so the check is stated as ordinary behavior.
    # R8 (#416): the memory_changed wording lives in the template's
    # instructions (runtime/next_candidate_template.py, pinned by its tests).
    ("host_task_memory_citations",
     ("memory_packets -> memory_ids",
      "feedback next_candidate_template.instructions",
      "mac checks every cited id against journal")),
    # #860 resolves the policy from this run's option tier, not a profile.
    ("host_task_delayed_quote_policy",
     ("auto_from_reads, this run's option top-status",
      "never stock/past reads or a profile setting",
      "realtime: live_only, live pricing", "state tier/policy in the card",
      "delayed_ok_with_check", "never frozen and never off-hours",
      "unknown: none", "quote_policy as rollcheck's sixth argument",
      "can never fill at a debit",
      "at most 10% of mid (otherwise do not stage)",
      "priced from delayed quotes: check the live bid/ask before "
      "transmitting")),
    # Desk validation round 2 (2026-10-27): the roll run and the session
    # prep are decided by the run's own start time and closed only by a run
    # that did the work; premium rows count only names a run priced; the
    # host-checked rules each have a trigger and a rationale line.
    ("host_task_roll_run_own_start",
     ("first 10:00-15:00 ny start", "own start not cached upcoming",
      "actual census alone clears it")),
    ("host_task_session_prep_reaches_us_session",
     ("first 08:00-09:29 ny start", "actual prep alone clears it",
      "us starts from next_run session_prep",
      "feedback next_run_guide.duties")),
    ("host_task_host_checked_rules",
     ("feedback rules checked_by host",
      "risk_flags short_put_over_cap", "calls_only",
      "each rules_due status due", "quarterly_underwater_review")),
    # Cash-secured puts (OPERATOR_PREFERENCES.md "Selling style"): no new
    # short put unless the Mac's statement check says covered; rolls stay.
    ("host_task_put_cash_coverage",
     ("book_feed.put_cash_coverage",
      '"short"/"unknown": no new short put',
      "existing put rolls allowed",
      '"cash coverage: covered per mac check"')),
    # Its admission backstop (runtime/put_cash_coverage_cutover.py): the
    # phrase also in rationale_one_line; a violation is flagged, then
    # withdrawn; every SELL create is checked, an unreadable right flagged.
    # R8 (#416): the flag strings and what each asks of the next run live
    # in FEEDBACK decision_cards.what_this_means (runtime/decision_cards.py,
    # pinned by its tests).
    ("host_task_put_cash_coverage_backstop",
     ("in instructions for you and decision.instruction.rationale_one_line",
      "every sell create is checked",
      "decision_cards.what_this_means",
      "withdraw flagged cards next run (b7)")),
    # Covered calls (runtime/call_coverage.py): a new call only where the
    # Mac's private share check says covered; the backstop flags the rest.
    ("host_task_call_coverage",
     ('new call: call_coverage "covered"',)),
    # Czech 3-year time test: a consideration the host states, never a
    # gate. NEXT_RUN no longer says per name whether lots are past it (#416
    # round 4: the word dated his lots); the operator's digest does.
    ("host_task_czech_three_year_test",
     ("czech 3-year test: state tax consideration, not gate",)),
    # runtime/buy_to_open_cutover.py: a roll's closing BUY counts as a close
    # only when a portfolio read lists that leg short (desk validation round
    # 7, L43). rollCheck's "zero net admitted only from 2026-10-30" (L44)
    # left once no roll run could come before that date.
    ("host_task_roll_close_leg_evidence",
     ("buy_to_close position row: its conid, side short",)),
    # OPERATOR_PREFERENCES.md "Roll expiry" (2026-10-28): the furthest
    # listed expiry by default, and the decision says which
    # (runtime/roll_expiry.py warns when it does not).
    ("host_task_roll_furthest_expiry",
     ("before operator_view_comparison: furthest first",
      "nearer only if unusable/no credit",
      "after activation: thesis economics rank, not expiry/strike preferences",
      'say "furthest listed expiry" or "nearer than furthest: <reason>"')),
    ("host_task_operator_view_comparison",
     ("until operator_view_comparison is active, thesis and his view must both pass",
      "then disclose both with agrees/differs, no view veto",
      "argument 8 true only when operator_view_comparison is active in next_run")),
    # Instruction 100 (2026-10-28) was staged at 32.725; IBKR takes only a
    # limit on the option's tick (runtime/option_tick.py warns otherwise).
    ("host_task_option_tick",
     ("tick toward mid", "penny 0.01/0.05 below/from 3",
      "non-penny 0.05/0.10", "eurex 0.01", "0.01 combo tick")),
    # runtime/self_set_goals.py: the host proposes allowlisted goals only
    # for a real objective, never edits them, and reports their progress.
    ("host_task_mac_graded_goals",
     # #717 / R8: goal_setting and calibration_forecasts are optional
     # duties, never due_now; a goal needs a real objective.
     ("goals/calibration optional", "goals.mac_grading.metrics",
      # R8 (#416): superseding a goal is explained in FEEDBACK
      # goals.mac_grading.what_this_means (runtime/self_set_goals.py).
      "never edit goals", "mac grades at deadline",
      "goals: feedback goals")),
    # runtime/event_probabilities.py: event-market odds sit beside the
    # option-implied odds and never become a reason to trade event contracts.
    ("host_task_event_probabilities_signal_only",
     ("event_probabilities.flagged",
      "beside option-implied odds", "cite market_id",
      "never trade event contracts")),
    # runtime/belief_updates.py: a changed view names its prior card and
    # evidence by id and what would change it back; a held view says why.
    # R8 (#416): the row shape moved to FEEDBACK belief_updates
    # what_this_means (runtime/belief_updates.py ROW_SHAPE, pinned by its
    # tests), beside the changes it explains.
    ("host_task_belief_updates",
     ("belief_updates: feedback belief_updates.what_this_means",)),
    # runtime/theses.py: a thesis is a belief written off-hours, never the
    # sale it would justify, and pricing runs never edit one (retrospective
    # 2026-10-28: a view written inside the run that wants to sell is a
    # rationalization).
    # #720: a waiting draft is a due thesis_review duty whose NEXT_RUN
    # label (runtime/theses.py review_duty) says how to adopt or reject it.
    # #927: the slot was never reached while a refresh was always due.
    ("host_task_thesis_update",
     ("off-hours: new_name_slot while due_now, then ranked thesis_refresh",
      "ranked thesis_refresh then due thesis_review, per next_run label and guide",
      "feedback next_run_guide.duties", "one thesis_update",
      "feedback theses.write_shape", "host_tools/thesis_outcome.js",
      "thesis_decision: no_thesis_shape",
      "sales: current theses version_id -> decision.thesis_version_id",
      "no same-run thesis edits")),
    ("host_task_thesis_source_check",
     ("dq13 reads: feedback theses.source_check_shape",)),
    ("host_task_thesis_premise_scoring",
     ("premises due for scoring", "feedback theses.premise_outcomes",
      "primary filing", "keep misses")),
    # US session (R8, #416): new premium is paused, so the roll run and the
    # instruction follow-up come first, other duties after them, and an
    # empty roll run continues to a sale only where the pause has lifted
    # (the old "pricing replaces rule 1" and "continues to premium engine"
    # wording was the quota). Calls-only while put cash is short is
    # host_task_put_cash_coverage.
    ("host_task_us_session_instruction_first",
     ("us: roll/follow-up first, others then/off-hours",
      "no valid roll: sale only if pause lifted",
      "new_name_slot never due in us session")),
    # Operator 2026-10-28: "it should suggest when it can suggest, not out
    # of thin air". Staging, forecasts, goals and ideas follow merit, never
    # a per-run or per-day quota.
    ("host_task_merit_not_quota",
     ("only passing sales staged", '"nothing passes" with priced numbers',
      "is complete", "never stage to show something",
      "sale needs all", "doubt fails", "free shares enable calls, never advise",
      "feedback forecast_calibration")),
    # runtime/instrument_reviews.py: the weekly class review ends in a
    # parsed verdict line, never assumes eligibility and never trades event
    # contracts.
    # R8 (#416): what the review answers (eligibility never assumed, event
    # contracts information only) travels with the due duty's NEXT_RUN
    # label (runtime/instrument_reviews.py, pinned by its tests).
    ("host_task_instrument_reviews",
     ("instrument_review due_now", "next_run label",
      "instrument review <class>: adopt|watch|reject <reason>")),
)


def _missing_invariants(
    text: str,
    invariants: Sequence[tuple[str, Sequence[str]]],
) -> list[str]:
    haystack = " ".join(text.lower().split())
    missing = []
    for name, phrases in invariants:
        absent = [p for p in phrases if p not in haystack]
        if absent:
            missing.append(f"{name}:missing={'|'.join(absent)}")
    return missing


def check_prompt(text: str) -> list[str]:
    """Which invariants a prompt no longer states."""
    haystack = " ".join(text.lower().split())
    missing = _missing_invariants(text, REQUIRED_INVARIANTS)
    for name, phrase in FORBIDDEN_PROMPT_PHRASES:
        if phrase in haystack:
            missing.append(f"{name}:forbidden={phrase}")
    return missing


def check_prompt_size(text: str) -> list[str]:
    """Keep compaction bounded in both directions."""
    size = len(text.encode("utf-8"))
    if size < STANDING_PROMPT_MIN_BYTES:
        return [
            "standing_prompt_too_small:"
            f"{size}<{STANDING_PROMPT_MIN_BYTES}"
        ]
    if size > STANDING_PROMPT_MAX_BYTES:
        return [
            "standing_prompt_too_large:"
            f"{size}>{STANDING_PROMPT_MAX_BYTES}"
        ]
    reviewed_max = (
        STANDING_PROMPT_MAX_BYTES - STANDING_PROMPT_REQUIRED_HEADROOM_BYTES
    )
    if size > reviewed_max:
        return [
            "standing_prompt_headroom_exhausted:"
            f"{size}>{reviewed_max}"
        ]
    return []


def check_refusal_contract_tokens(text: str) -> list[str]:
    """Critical retry vocabulary must survive prose compaction."""
    haystack = " ".join(text.lower().split())
    missing = [
        token for token in REFUSAL_CONTRACT_TOKENS
        if token not in haystack
    ]
    if not missing:
        return []
    return [f"refusal_contract_tokens:missing={'|'.join(missing)}"]


def check_standing_prompt(prompts_dir: Path | str = PROMPTS_DIR) -> list[str]:
    """The standing prompt must exist and must still state its constraints."""
    path = Path(prompts_dir) / STANDING_PROMPT
    if path.is_symlink():
        return [f"standing_prompt_symlink:{STANDING_PROMPT}"]
    if not path.exists():
        # Deleting the file is the most complete way to remove every
        # constraint at once, so its absence is the loudest failure here.
        return [f"standing_prompt_missing:{STANDING_PROMPT}"]
    if not path.is_file():
        return [f"standing_prompt_not_regular_file:{STANDING_PROMPT}"]
    text = path.read_text(encoding="utf-8")
    return (
        check_prompt(text)
        + check_prompt_size(text)
        + check_refusal_contract_tokens(text)
    )


HOST_TASK_FORBIDDEN_PHRASES: tuple[tuple[str, str], ...] = (
    ("host_task_stage_check_coupled", "compare the copied digest"),
    ("host_task_roll_furthest_expiry", "the best later expiry"),
    ("host_task_sell_limit", "sell limit sits at mid or better"),
    ("host_task_stage_check_one_retry", "retry until it lands"),
    ("host_task_merit_not_quota", "aims to stage one instruction"),
    ("host_task_merit_not_quota", "aims to stage an instruction"),
    ("host_task_merit_not_quota", "registers at least one forecast"),
    ("host_task_merit_not_quota", "/2 today"),
    ("host_task_call_sell_level", "until he names a level"),
    ("host_task_guide_with_conviction", "ask the operator whether he deleted it"),
    ("host_task_guide_with_conviction", "confirm you accept the upside cap"),
    ("host_task_call_sell_level", "the name's sell level"),
    ("host_task_stage_check_one_retry", "retry after a safety"),
    # R8 (#416): the quota and the in-run view must not come back.
    ("host_task_premium_paused_until_thesis", "looks for a sale worth staging"),
    ("host_task_call_sell_level", "form a current, sourced view"),
    # #717: both duties are optional now, never due_now.
    ("host_task_mac_graded_goals", "goal_setting due_now"),
    ("host_task_merit_not_quota", "calibration_forecasts due_now"),
    *(("host_task_merit_not_quota", phrase)
      for _, phrase in QUOTA_FORBIDDEN_PHRASES),
)


def check_host_task(text: str) -> list[str]:
    """Which safety lines the working instruction no longer states."""
    haystack = " ".join(text.lower().split())
    missing = _missing_invariants(text, HOST_TASK_REQUIRED_INVARIANTS)
    stage_rule = "host_task_stage_check_coupled"
    if not any(problem.startswith(stage_rule + ":") for problem in missing):
        canonical_path = code_root() / "host_tools" / "stage_check.js"
        try:
            canonical = " ".join(canonical_path.read_text().split()).partition("// STAGE CHECK v1 ")[2]
        except (OSError, UnicodeError):
            missing.append(stage_rule + ":missing=canonical_helper_file")
        else:
            actual = " ".join(text.split()).partition("// STAGE CHECK v1 ")[2].partition("- Then stop.")[0].strip()
            if actual != canonical.strip():
                missing.append(stage_rule + ":missing=canonical_inline_helper")
    for name, phrase in HOST_TASK_FORBIDDEN_PHRASES:
        if phrase in haystack:
            missing.append(f"{name}:forbidden={phrase}")
    lines = [line.strip() for line in text.splitlines()]
    for prefix in (
        "A=buildAccountEvidence(", "M=buildMarketSessions(",
        "SC=copyScheduleContext(", "assembleStrictCore(",
    ):
        present = (
            any(line.startswith(prefix) for line in lines)
            if "\n" in text else prefix in text
        )
        if not present:
            missing.append(f"host_task_inline_helper_call:missing={prefix}")
    outcomes = ("landed", "write_blocked", "read_failed:<tool>",
                "code_error:<msg>", "unknown")
    if not any(
        "prior_run_outcome:" in line
        and all(value in line for value in outcomes)
        for line in lines
    ):
        missing.append("host_task_inline_prior_outcomes:missing=value_list")
    return missing


def check_host_task_size(text: str) -> list[str]:
    size = len(text.encode("utf-8"))
    if size > HOST_TASK_MAX_BYTES:
        return [f"host_task_too_large:{size}>{HOST_TASK_MAX_BYTES}"]
    return []


def check_host_brief_rules(
    text: str, root: Path | str = PROMPTS_DIR.parent,
) -> list[str]:
    """Keep each checklist obligation inline or behind its explicit pointer."""
    root = Path(root).resolve()
    try:
        checklist = (root / HOST_BRIEF_RULES).read_text(encoding="utf-8")
    except OSError:
        return ["host_brief_rules:missing_checklist"]
    brief = " ".join(text.lower().split())
    seen = set()
    documents = {}
    problems = []
    for line in checklist.splitlines():
        if not line.startswith("| HB"):
            continue
        row = re.fullmatch(
            r"\| (HB\d+) \| (.*?) \| (.*?) \| (\[.*\]) \| (.*?) \|", line,
        )
        if row is None:
            problems.append("host_brief_rules:malformed_row")
            continue
        rule_id, rule, target, proof, enforcement = row.groups()
        if rule_id in seen:
            problems.append(f"host_brief_rule:{rule_id}:duplicate")
        seen.add(rule_id)
        try:
            phrases = json.loads(proof)
            if (
                not rule or not enforcement
                or not isinstance(phrases, list) or not phrases
                or not all(isinstance(p, str) and p.strip() for p in phrases)
            ):
                raise ValueError("invalid rule")
            if target == "brief":
                normalized = brief
            else:
                pointer, destination = target.split(" => ", 1)
                if " ".join(pointer.lower().split()) not in brief:
                    problems.append(f"host_brief_rule:{rule_id}:pointer_missing")
                filename, fragment = destination.split("#", 1)
                path = (root / filename).resolve()
                path.relative_to(root)
                if (filename.split("/", 1)[0] in GENERATED_STATE_DIRS
                        and not path.exists()):
                    # Generated operator state (host_input/FEEDBACK.json):
                    # absent in the shared core, where no profile is
                    # attached. The pointer above is still checked.
                    continue
                if not fragment.startswith("/"):
                    raise ValueError("not a JSON Pointer")
                if filename not in documents:
                    documents[filename] = json.loads(
                        path.read_text(encoding="utf-8"),
                    )
                evidence = documents[filename]
                for key in fragment[1:].split("/"):
                    evidence = evidence[key.replace("~1", "/").replace("~0", "~")]
                if not isinstance(evidence, str):
                    raise ValueError("guidance must be text")
                normalized = " ".join(evidence.lower().split())
            absent = [
                p for p in phrases if " ".join(p.lower().split()) not in normalized
            ]
            if absent:
                problems.append(f"host_brief_rule:{rule_id}:missing={'|'.join(absent)}")
        except (OSError, ValueError, KeyError, TypeError):
            problems.append(f"host_brief_rule:{rule_id}:invalid_target_or_proof")
    missing_ids = {
        f"HB{number:03}" for number in range(1, HOST_BRIEF_RULE_COUNT + 1)
    } - seen
    if missing_ids:
        problems.append(
            f"host_brief_rules:missing_rows={','.join(sorted(missing_ids))}",
        )
    return problems


def check_host_task_prompt(
    prompts_dir: Path | str = PROMPTS_DIR,
) -> list[str]:
    """The working instruction holds the rules moved out of Part B."""
    path = Path(prompts_dir) / HOST_TASK_PROMPT
    if path.is_symlink():
        return [f"host_task_prompt_symlink:{HOST_TASK_PROMPT}"]
    if not path.exists():
        return [f"host_task_prompt_missing:{HOST_TASK_PROMPT}"]
    if not path.is_file():
        return [f"host_task_prompt_not_regular_file:{HOST_TASK_PROMPT}"]
    text = path.read_text(encoding="utf-8")
    return (
        check_host_task(text) + check_host_task_size(text)
        + check_host_brief_rules(text, path.parent.parent)
    )


def check_method_docs(root: Path | str = PROMPTS_DIR.parent) -> list[str]:
    """Quota phrases in the method documents the host reads every run."""
    found = []
    for name in METHOD_DOCS:
        path = Path(root) / name
        if not path.is_file():
            found.append(f"method_doc_missing:{name}")
            continue
        haystack = " ".join(path.read_text(encoding="utf-8").lower().split())
        found.extend(f"{name}:{label}:forbidden={phrase}"
                     for label, phrase in QUOTA_FORBIDDEN_PHRASES
                     if phrase in haystack)
    return found


def check_host_runbook(text: str | None = None) -> list[str]:
    if text is None:
        if not RUNBOOK.is_file():
            return ["host_runbook_missing"]
        text = RUNBOOK.read_text(encoding="utf-8")
    normalized = " ".join(text.lower().split())
    errors = []
    if re.search(
        r"commits? one candidate.{0,220}then stops", normalized
    ):
        errors.append("runbook_one_shot_retry")
    if "must be rebuilt from the schema" in normalized:
        errors.append("runbook_rebuild_only_retry")
    if (
        "same run" not in normalized
        or "last_validation.checked" not in normalized
        or "retry_contract.corrects_candidate_id" not in normalized
    ):
        errors.append("runbook_same_run_retry_missing")
    if (
        "hash-bound" not in normalized
        or "semantic patch" not in normalized
        or "never edit the archive" not in normalized
    ):
        errors.append("runbook_immutable_patch_missing")
    return errors


def main(argv: Sequence[str] | None = None) -> int:
    problems = (
        check_standing_prompt()
        + check_host_task_prompt()
        + check_host_runbook()
    )
    if not problems:
        print(f"{STANDING_PROMPT}: all "
              f"{len(REQUIRED_INVARIANTS)} invariants present; "
              f"{HOST_TASK_PROMPT}: all "
              f"{len(HOST_TASK_REQUIRED_INVARIANTS)} invariants present; "
              "rule inventory verified")
        return 0
    print("Host prompt or runbook constraints removed or reworded past "
          "recognition:")
    for problem in problems:
        print(f"  {problem}")
    print("\nThe prompt may be improved. These may not be dropped. If an "
          "invariant is genuinely wrong, change it here in code with the "
          "reasoning, rather than by deleting the sentence.")
    return 1


if __name__ == "__main__":  # pragma: no cover - module entry point
    raise SystemExit(main())
