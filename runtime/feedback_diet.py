"""What the host reads each run: FEEDBACK without what no run acts on.

R8 (#416, retrospective 2026-10-28 item 8): host_input/FEEDBACK.json had
grown to about 500 KB, mostly Mac read models, history and repeated
examples. The host reads it through a connector at the start of every run
and then works for 15 to 20 minutes; a run should read tens of KB.

So the payload write_feedback builds is written twice:

- ``host_input/.read_model/FEEDBACK.json``: the full read model, as before,
  for the Mac (NEXT_RUN in runtime/run_host_cycle.py, and
  ops/maturity_status.py, ops/azure_worker.py, ops/astra_analysts.py,
  ops/analyst_schedule.py, ops/publish_analyst_panels.py, ops/leaps_scan.py,
  ops/event_probabilities.py, ops/protocol_v2_parity.py). It is git-ignored
  and never published, and sits in a subdirectory so no
  ``host_input/*.json`` scan mistakes it for a host input.
  ``load_read_model`` reads it when it belongs to the same pass as
  FEEDBACK.json (same generated_at), else FEEDBACK.json itself.
- ``host_input/FEEDBACK.json``: the host's file, from ``host_feedback``. It
  leaves out the Mac's own analytics and histories (``HOST_OMITTED``; diet
  lists them and, for those a run may look for, ``instead`` says where),
  trims bookkeeping inside the sections the host does read (``TRIMS``;
  diet.trimmed says what a missing key means) and is written one top-level
  section per line with compact JSON inside, so each section is still one
  diff line. retry_contract, refused (with its what_to_fix guidance),
  admission warnings, next_candidate_template (preflight included),
  next_work_template, theses, decision_ledger, next_run_guide,
  execution_blockers, instruction_reconciliation, forecast_outcomes and
  every section host-task.md or the standing prompt names are kept.
  Repeated values use local ``{"$ref":"#/shared/<id>"}`` references to
  literal entries in ``shared``. The host expands them with
  ``host_tools/shared_input.js`` before use; ``load_read_model`` expands
  them on fallback. The retry contract, refusal and admission guidance,
  next_run_guide, schedule_contract and JS preflight stay inline.
  Item warnings, refusal fixes and do-not-transmit text also stay inline,
  including when a whole instruction or candidate repeats.

The fitter works toward ``FEEDBACK_HOST_FIT_BYTES``: sections are shed in
``SHED_ORDER`` (the bulky ones, the largest first; ``NEVER_SHED``,
which holds the small learning sections, never) and listed in ``diet.shed`` with a ``diet.notice``. Protected content
is kept even when it cannot fit. DQ10 checks the serialized file against
``FEEDBACK_HOST_TARGET_BYTES`` and ``FEEDBACK_HOST_CAP_BYTES``; this writer
does not delete essential work to force those checks green.
opportunity_ledger sheds only its items: its identity_index (#734) is never
trimmed or shed, and theses and decision_ledger are never touched.

Adjacent refusal entries with identical guidance share one inline means/fix
and list every affected detail. The Python and JS expanders restore the
original per-error rows, including overrides and duplicate details.

``FEEDBACK_HOST_TARGET_BYTES`` (160,000, 80% of the cap) is the headroom
target: on 2026-10-29 22:27Z the host's file was 189,858 bytes, 95% of the
cap, so one new section or a busy day would have shed. It leaves out the
Mac's agenda history, candidate registry, output review, last market
sessions, delivery proofs, learning-disposition record and last memory
distillation; keeps forecast_calibration's templates without the Mac's
counters and subject pool; and trims a decision card's defaults (and, past
the latest ``PLAIN_CARDS_SHOWN``, the cards with nothing to do), a
forecast's own thesis, nulls and, until it is due, its source, a
research_tree node's source link, quarantine rows (grouped per code, with
counts and samples when diagnostics exceed 6 KB), long warning details and,
while no rule is proposed, what proposed rules carry. next_run_guide keeps the note and thesis guidance NEXT_RUN points to.
The 2026-10-29 22:38Z inputs
(runtime/fixtures/feedback_diet) fit in 153,258 bytes: a pinned test, so a
data commit never fails a gate; ops/decision_quality DQ10 watches the live
file against the same target. 2026-10-30 (DQ10): the live file was 176,421
bytes, over the old 170,000 target; the trims above that are new (see
``diet.trimmed``), and the repeats inside the file (a decision_ledger
passing_strikes line, a recent_reasoning rationale) point to the other copy.

2026-10-31 (DQ10 follow-up): the first live file after the 160,000 target
was 159,779 bytes. It now also leaves out what a legend says about
nothing this run has (decision_cards' instruction cards, open instructions
and follow-up rows while none exists, ``_cards_means``; thesis_scores,
instruction_expiry, empty theses lists, the retired worker ceremony,
``_idle_legends``), the scope and reasons of the host's own last scouting
pass (``_market_scout``), a failed worker record, a derived resolution_rule
and a version's own id; it keeps a warning code's fix when admission
diagnostics compact (it was dropped), and carries book_reconcile and
fill_observations for NEXT_RUN to point to.

Pointers go both ways. A section NEXT_RUN leaves out over its cap and this
file carries (``next_run_diet.FEEDBACK_HOME``: scan_candidates and
cutover_activation) is in ``NEVER_SHED``, and its omission line says it is
in FEEDBACK. scan_candidates is NEXT_RUN's short rows (``_scan_candidates``),
so the new_name_slot duty's "FEEDBACK scan_candidates first" finds the same
names whichever file has them.

Where the read model is absent (a fresh clone, the Azure or GitHub fallback
executor before its own pass, or the minutes after a cloud pass replaced
FEEDBACK.json on the Mac), ``load_read_model`` returns the host's file
(``is_host_view``). run_host_cycle writes the read model before it builds
NEXT_RUN, so its NEXT_RUN is the same either way. The ops readers that may
load the host's file get what they read (opportunity identities,
identity_index, identity_fingerprint, research_state, worker adoption ids,
research_inbox items, decision_cards states, theses, decision_ledger), or
refuse openly: ops/astra_analysts.select_analyst_targets selects nothing,
as for a truncated ledger, and ops/maturity_status says its FEEDBACK is the
host's file.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

FEEDBACK_HOST_CAP_BYTES = 200_000
# Headroom target: 80% of the cap (pinned test, ops/decision_quality DQ10).
FEEDBACK_HOST_TARGET_BYTES = 160_000
# Leave room for a refused candidate's correction targets without raising the cap.
FEEDBACK_HOST_FIT_BYTES = 154_000
READ_MODEL_DIRNAME = ".read_model"
SEMANTIC_EXAMPLE_POINTER = "schemas/host_semantic_v1.example.json"

# Section -> why the host's file leaves it out. The Mac still computes each
# one into the read model.
HOST_OMITTED: dict[str, str] = {
    "expected_input_shape": (
        f"start from next_candidate_template and {SEMANTIC_EXAMPLE_POINTER}; "
        "a semantic candidate never carries cognitive_stages"
    ),
    "tool_provenance": "the Mac's index of the last cycle's tool calls",
    "tool_probation": "tool probation history",
    "research_value_census": "the Mac's census of past research rows",
    "forecast_assessment": "history of past forecast assessments",
    "goal_attribution": "history of closed goals",
    "reliability": "the Mac's operational metrics",
    "evaluation_summary": "the Mac's evaluation records",
    "refusal_patterns": "what to fix is in refused and retry_contract",
    "strategy_coverage": "the Mac's coverage counts (NEXT_RUN uses them)",
    "source_coverage": "the Mac's coverage counts",
    "mutation_proposals": "history of mutation proposals",
    "empirical_calibration": "the Mac's calibration analytics",
    # memory_packets is NEXT_RUN's filler: there only with room under its cap.
    "active_memory": "NEXT_RUN memory_packets, when it has room, replace it",
    "research_memory": "NEXT_RUN memory_packets, when it has room, replace it",
    "refusal_recurrence": "host_staging/FEEDBACK.json keeps the counts",
    # 2026-10-29 (#416): the host's file was 189,858 bytes, 95% of its cap.
    # scan_candidates went that day, with a pointer to NEXT_RUN, which sheds
    # it over its own cap: it is in this file again, in NEXT_RUN's short
    # form (DQ10, 2026-10-30; TRIMS scan_candidates).
    "research_agenda": (
        "next_candidate_template.research_agenda_requirements says what to "
        "send"),
    "candidate_registry": "the Mac's registry of scouted candidate identities",
    "output_review": "the Mac's daily review of its outputs, for the operator",
    "market_sessions": "each run reads its own (buildMarketSessions)",
    "delivery_probes": "the Mac's delivery proofs",
    "learning_dispositions": (
        "next_candidate_template.learning_stage_dispositions says what to "
        "send"),
    # 2026-10-30 (#416, DQ10): the host sends none (host-task.md CANDIDATE),
    # and the record is the last one the Mac admitted, in September.
    "memory_distillation": "the Mac's record of its last memory distillation",
}

# The omitted sections whose reason says where a run finds what it needs
# (diet.instead); the rest are the Mac's own and are named only.
OMITTED_INSTEAD: tuple[str, ...] = (
    "expected_input_shape", "refusal_patterns", "active_memory",
    "research_memory", "refusal_recurrence",
    "research_agenda", "market_sessions", "learning_dispositions",
)

# The last transition's rationale is history; the thesis and the open
# research rows are what a run works from.
OPPORTUNITY_ITEM_KEEP = (
    "opportunity_id", "state", "identity", "thesis",
    "research_state", "observed_at",
    # A name the broker statement settled an assignment or exercise for
    # (runtime/opportunity_ledger.with_broker_settled).
    "broker_settled",
    # ops/azure_worker.select_target picks its question by it, also when it
    # loads this file because the read model is not on its checkout.
    "identity_fingerprint",
)
# Card bookkeeping no decision reads; what_this_means explains the rest.
DECISION_CARD_DROP = (
    "schema_version", "first_observed_at", "first_decided_at", "decided_at",
    "decision_count", "reaffirmation_count", "evaluation_ids",
    "creator_cycle_ids",
)
TREE_LATEST_CHARS = 160
# Only the record id Part B B3 tool_probations bind to: never send
# tool_manifest_report, the Mac carries the last finalized inventory.
TOOL_INVENTORY_KEEP = ("source_record_id", "connector_count", "action_count")
FORECAST_ITEM_KEEP = (
    # NEXT_RUN due_forecasts names what to measure; these say what was
    # forecast, for the duplicate check and an invalidation reason. The
    # forecast's own thesis is its history (read model).
    "forecast_id", "opportunity_id", "supersedes_forecast_id",
    "measurement_status", "target_at", "observation_window_seconds",
    "metric", "expectation", "confidence_probability",
    "invalidation_condition",
    # Part B B4: forecasts the Mac measures (measured_by mac_resolver) get
    # no forecast_outcomes, and a forecast's registration status.
    "measured_by", "registration_status",
)
# What to measure; the baseline is the Mac's (it scores the outcome).
FORECAST_METRIC_DROP = (
    "baseline_value", "baseline_observed_at", "baseline_age_seconds",
)
FORECAST_DEFAULTS = {"registration_status": "active"}
FORECAST_CLOSED = ("measured", "unresolvable", "superseded")
# A forecast the host is not to measure (not yet due, or measured) keeps
# what a duplicate check and an outcome review read and loses its frozen
# source and invalidation condition; an open one is whole from its target
# time on, and NEXT_RUN due_forecasts names its source.
FORECAST_SOURCE_KEEP = ("instrument_ref",)
# A row says what became of one worker record: its id (which names the
# worker) and the disposition; the exact question adoptions only when it
# has any. The run that dispositioned it is the Mac's bookkeeping.
WORKER_ADOPTION_ROW_KEEP = (
    "worker_record_id", "disposition",
    "question_adoptions", "question_adoptions_not_shown",
)
EXECUTION_BLOCKER_ROW_KEEP = ("input",)
RESEARCH_AGENDA_DROP = ("recent", "older_index")
RESEARCH_INBOX_DROP = (
    "worker_health", "worker_health_not_shown", "worker_alerts",
    "worker_alerts_not_shown", "worker_incidents",
)
# A worker record as the host uses it (Part B B9): who, when, how to find
# the whole record (full_record_path), its summary, the question and
# evidence it suggests (copied verbatim into a missing_information row) and
# the leads it carries. The panel debate, hypotheses, counterevidence and
# deployment bookkeeping stay in the record and the read model.
INBOX_ITEM_KEEP = (
    "record_id", "worker_id", "lead_priority", "status", "observed_at",
    "expires_at", "full_record_path", "error",
)
INBOX_TARGET_KEEP = (
    "opportunity_id", "instrument", "question_id", "question",
    "related_opportunity_ids",
)
INBOX_RESULT_KEEP = (
    "role", "summary", "suggested_next_question", "evidence_needed",
)
# A discovery lead: what to disposition it on (runtime/idea_funnel reads
# instrument_or_theme).
INBOX_LEAD_KEEP = (
    "instrument_or_theme", "strategy_family", "mechanism_or_thesis",
    "why_now", "cheap_test",
)
# An analyst panel: the event, the leaning and what acceptance needs.
INBOX_PANEL_KEEP = ("event", "leaning", "acceptance")
# Last cycle's admission warnings, one row per code (the guidance is the
# same for every detail of a code); quarantine rows name what was dropped,
# grouped per code: {"code", "actions"}.
QUARANTINE_ACTIONS = "actions"
# A warning detail names the row it is about (a research row's question can
# run to hundreds of characters); its start is enough to find it.
WARNING_DETAIL_CHARS = 100
ADMISSION_DIAGNOSTIC_TARGET_BYTES = 6_000
RESEARCH_DELIVERY_DROP = ("affected",)
# Approved rules as a run applies them; predicate, scope, version and
# approved_at are the Mac's check (read model, NEXT_RUN adopted_rules).
RULE_KEEP = ("rule_id", "statement", "action", "checked_by")
# The node's own history (first_seen, touches) stays in the read model.
TREE_NODE_DROP = ("first_seen", "touches", "depth", "root")
# Which run and finding last touched a node: the Mac's link (read model).
TREE_NODE_SOURCE_DROP = ("cycle_id", "finding_id")
# A closed research row (resolved, retired) is carried forward by the
# builder when the host omits it (semantic_candidate
# _derive_research_state_overlay), so the host reads only the open ones.
OPEN_RESEARCH_STATUSES = ("open", "active")
# A prior change condition as a review needs it (Part B B4): its id, what it
# says and how to observe it; the prior cycle's evidence refs stay behind.
CHANGE_CONDITION_KEEP = ("id", "condition", "observation_rule")
# The Mac's own link bookkeeping on a card, and the delete history of its
# instructions (done; FEEDBACK decision_cards.what_this_means explains it).
CARD_WARNING_KEY = "warnings"
INSTRUCTION_STATE_DROP = ("destructive_actions",)
# What a card says by leaving it out (diet.trimmed): a chain nobody has
# moved, cycle ids equal to its subject, a next_trigger that is its first
# change condition.
CARD_DEFAULT_CHAIN = {"opinion": "unknown", "broker": "none",
                      "accounting": "not_applicable"}
CARD_SUBJECT_CYCLE_KEYS = ("first_cycle_id", "latest_cycle_id")
# The value nearly every card has: left out, and DIET_TRIMMED says so.
CARD_DEFAULTS = {
    "card_kind": "decision", "instruction_lifecycle_state": "unknown",
    "is_open": True, "needs_action": False,
}
# A decision card with no instruction and nothing to do is that cycle's
# decision, history by the next run: the latest few show, the rest are
# counted in not_shown. A card that needs action or carries an instruction
# always shows, and the Mac ranks those first.
PLAIN_CARDS_SHOWN = 3
# forecast_calibration: the Mac's own counters and its pool of subjects
# (NEXT_RUN duty calibration_forecasts names the suggestions).
FORECAST_CALIBRATION_DROP = ("counters", "subjects")
# A closed goal: what it was and how it ended; the rubric and the Mac's
# analysis are in the read model.
GOAL_CLOSED_KEEP = (
    "goal_id", "statement", "success_metric", "status", "terminal_status",
    "scored_terminal_status", "closed_at",
)

# The newest of the inputs the Mac excluded for want of a valid receipt
# (the older ones are September and early October files no run asks about).
INPUT_EXCLUDED_SHOWN = 5

# A decision_ledger verdict's passing_strikes that repeats its thesis
# version's line says so, as NEXT_RUN does (runtime/next_run_diet.py).
PASSING_SAME = "as in theses.versions"

# Shed only when the trimmed file is over the cap, in SHED_ORDER: the
# opportunity items first (identity_index and counts stay,
# OPPORTUNITY_LEDGER_SHED_KEEP, #734), then the other bulky sections
# (SHED_LAST). Never shed: NEVER_SHED.
# The retry contract comes before the guide and histories, inside the first
# 1024 bytes even when the guide is large. The host's file then starts with
# what a run reads first, so a connector read
# cut short (2026-10-30, cycle-20261030T010150Z-qqyfix1: "FEEDBACK.json
# lacks ... next_run_guide") still has it: read_this_first, then the guide
# and the rules NEXT_RUN points to (at 94% and 89% of the bytes before), then
# the refusal and retry sections and the templates; the rest keeps its
# order, diet last.
HOST_ORDER: tuple[str, ...] = (
    "generated_at", "last_execution_at", "generated_by", "retry_contract", "repair",
    "read_this_first",
    "next_run_guide", "rules",
    "projection_errors", "refused", "older_refusals_not_shown",
    "incomplete_executions", "schedule_contract",
    "host_work", "next_work_template", "next_candidate_template",
)

# #919: the bulky sections go, the largest first; the small learning
# sections (decision_outcomes, forecast_outcomes, instruction_reconciliation,
# about 3.5 KB together) never do. 2026-11-15 the file was over its cap
# with all seven shed, so shedding those bought nothing and the host never
# saw how its decisions and forecasts turned out.
SHED_FIRST: tuple[str, ...] = ("opportunity_ledger",)
SHED_LAST: tuple[str, ...] = (
    "research_tree", "worker_research_adoption", "execution_blockers",
)
SHED_ORDER: tuple[str, ...] = (*SHED_FIRST, *SHED_LAST)
LEARNING_SECTIONS: tuple[str, ...] = (
    "decision_outcomes", "forecast_outcomes", "instruction_reconciliation",
)
NEVER_SHED: tuple[str, ...] = (
    *LEARNING_SECTIONS,
    "retry_contract", "repair", "refused", "admission", "schedule_contract",
    "next_candidate_template", "next_work_template", "host_work",
    "decision_cards", "theses", "decision_ledger", "read_this_first",
    "generated_at", "diet",
    # What NEXT_RUN points to by id (runtime/next_run_diet.guide) or leaves
    # out over its cap (next_run_diet.FEEDBACK_HOME).
    "next_run_guide", "scan_candidates", "cutover_activation",
    "book_reconcile", "fill_observations", "lessons",
)
OPPORTUNITY_LEDGER_SHED_KEEP = (
    "total", "counts_by_state", "not_shown", "identity_index",
    "what_this_means",
)
DIET_RULE = (
    "The host's FEEDBACK (runtime/feedback_diet.py): the Mac's own analytics "
    "and histories are left out (omitted; instead says where a run finds "
    "what it needs of them) and bookkeeping inside sections is trimmed "
    "(trimmed says what a missing key means); the Mac still computes all of "
    "it. retry_contract, refused and the templates are complete. "
    'A {"$ref":"#/shared/<id>"} is the exact value at shared.<id>; '
    "deep-copy it before use or filling a template, never send the reference."
    " guidance_format details_v1: the inline means/fix applies to every "
    "details entry; expandFeedback restores per-error rows."
)
DIET_TRIMMED = (
    "A decision card without chain has opinion unknown, broker none and "
    "accounting not_applicable; without first_cycle_id or latest_cycle_id "
    "it is its subject; without next_trigger its first change condition; "
    "without card_kind it is a decision, without instruction_lifecycle_state "
    "unknown, is_open true, needs_action false. Of the cards with no "
    "instruction and no action only the latest 3 show (not_shown counts the "
    "rest). A forecast_ledger item leaves out its thesis, a null "
    "supersedes_forecast_id, null expectation members, registration_status "
    "active and a resolution_rule its kind and direction give (range: "
    "inside_inclusive_range; down: strictly_below_baseline_ties_false; else "
    "strictly_above_baseline_ties_false); one not yet due (target_at after "
    "generated_at) or measured also leaves out its metric source but for "
    "instrument_ref and its invalidation_condition (an open one is whole "
    "from its target time). A worker_research_adoption row has its record "
    "id and disposition; a decision_outcomes row leaves out the changes it "
    "has none of and clips its rationale to 80 characters; a theses version's "
    "passing_strikes is its own, without version_id; recent_input_selection "
    "shows the newest 5 excluded inputs "
    "(inputs_excluded_not_shown counts the rest); research_inbox shows "
    "completed worker records (a failed one is in not_shown). A "
    "decision_ledger verdict's passing_strikes \"<version_id>: as in "
    "theses.versions\" is that version's theses passing_strikes.line; a "
    "recent_reasoning cycle without rationale has it in its card "
    "(card:cycle:<cycle_id>); an opportunity_ledger item leaves out the last "
    "cycle that touched it (observed_at is when); market_scout leaves out "
    "the scope, budget rationale and candidate reasons the host wrote in its "
    "own last pass. A what_this_means leaves out what describes nothing "
    "this run has: what instruction cards, open instructions and follow-up "
    "rows mean (decision_cards, while there is none, no instruction is open "
    "and flex_fills is empty), thesis_scores and instruction_expiry with "
    "none, an empty theses list, fields this file omits, the retired worker "
    "disposition ceremony. admission.quarantined lists the actions per "
    "code; a warning detail over 100 characters is cut to its start; large "
    "admission diagnostics keep per-code counts, samples and the fix; "
    "diagnostics_summary names the full journal receipt. A research_tree "
    "node leaves out the run and finding that last touched it. "
    "rules.what_this_means says what proposed rules carry only while one is "
    "proposed."
)


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _rows(value: Any, keep: tuple[str, ...]) -> Any:
    if not isinstance(value, list):
        return value
    return [
        {key: row[key] for key in keep if key in row}
        if isinstance(row, Mapping) else row
        for row in value
    ]


def _without(value: Any, *keys: str) -> Any:
    if not isinstance(value, Mapping):
        return value
    return {key: item for key, item in value.items() if key not in keys}


def _with_rows(value: Any, field: str, keep: tuple[str, ...]) -> Any:
    if not isinstance(value, Mapping) or field not in value:
        return value
    return {**value, field: _rows(value[field], keep)}


def _first_condition(card: Mapping[str, Any]) -> Any:
    conditions = card.get("change_conditions")
    first = conditions[0] if isinstance(conditions, list) and conditions \
        else None
    return first.get("condition") if isinstance(first, Mapping) else None


def _is_first_condition(trigger: Any, condition: Any) -> bool:
    """A next_trigger is the first change condition, or its start when the
    Mac clipped it."""
    return (isinstance(trigger, str) and isinstance(condition, str)
            and condition.startswith(trigger))


def _is_plain_card(card: Any) -> bool:
    return (isinstance(card, Mapping)
            and card.get("card_kind", CARD_DEFAULTS["card_kind"])
            == CARD_DEFAULTS["card_kind"]
            and not card.get("needs_action")
            and card.get("instruction_lifecycle_state",
                         CARD_DEFAULTS["instruction_lifecycle_state"])
            == CARD_DEFAULTS["instruction_lifecycle_state"]
            and not card.get("instruction_ids")
            and not card.get("instruction_states"))


def _says_nothing(card: Mapping[str, Any], key: str, item: Any) -> bool:
    """Unset fields and an operator disposition nobody gave say nothing;
    nor do the defaults DIET_TRIMMED names."""
    if item is None or item == [] or key == CARD_WARNING_KEY:
        return True
    if key == "operator_disposition":
        return (isinstance(item, Mapping)
                and item.get("disposition") == "unknown"
                and item.get("source") == "none")
    if key == "chain":
        return item == CARD_DEFAULT_CHAIN
    if key in CARD_SUBJECT_CYCLE_KEYS:
        return item == card.get("subject")
    if key == "next_trigger":
        return _is_first_condition(item, _first_condition(card))
    return key in CARD_DEFAULTS and item == CARD_DEFAULTS[key]


def _card(card: Any) -> Any:
    if not isinstance(card, Mapping):
        return card
    kept = {}
    for key, item in _without(card, *DECISION_CARD_DROP).items():
        if _says_nothing(card, key, item):
            continue
        if key == "change_conditions":
            item = _rows(item, CHANGE_CONDITION_KEEP)
        elif key == "instruction_states" and isinstance(item, list):
            item = [_without(row, *INSTRUCTION_STATE_DROP) for row in item]
        kept[key] = item
    return kept


def _decision_cards(value: Any) -> Any:
    if not isinstance(value, Mapping) or not isinstance(
            value.get("cards"), list):
        return value
    cards, plain, dropped = [], 0, 0
    for card in map(_card, value["cards"]):
        if _is_plain_card(card):
            plain += 1
            if plain > PLAIN_CARDS_SHOWN:
                dropped += 1
                continue
        cards.append(card)
    out = {**value, "cards": cards}
    if dropped:
        out["not_shown"] = int(value.get("not_shown") or 0) + dropped
    out["what_this_means"] = _cards_means(out)
    return out


def _cards_means(value: Mapping[str, Any]) -> Any:
    """While no card has an instruction or needs action, no instruction is
    open and no flex_fills row exists, what an instruction card, an open
    instruction and a follow-up row mean says nothing to this run: the
    legend keeps its head, what staging asks (a roll's instruction, a
    flagged card) and, with flex_fills, what they are. A legend other than
    the Mac's current one stays as it is."""
    from .decision_cards import (
        CARDS_MEANS, CARDS_MEANS_FLEX, CARDS_MEANS_HEAD, STAGING_ROWS)

    if value.get("what_this_means") != CARDS_MEANS:
        return value.get("what_this_means")
    if (value.get("open_instructions") or value.get("needs_action_count")
            or not all(_is_plain_card(card) for card in value["cards"])):
        return CARDS_MEANS
    return (CARDS_MEANS_HEAD
            + (CARDS_MEANS_FLEX if value.get("flex_fills") else "")
            + STAGING_ROWS)


def _research_tree(value: Any) -> Any:
    if not isinstance(value, Mapping) or not isinstance(
            value.get("nodes"), list):
        return value
    nodes = []
    for node in value["nodes"]:
        latest = node.get("latest") if isinstance(node, Mapping) else None
        if isinstance(latest, str) and len(latest) > TREE_LATEST_CHARS:
            node = {**node, "latest": latest[:TREE_LATEST_CHARS - 3] + "..."}
        nodes.append(_without(node, *TREE_NODE_DROP, *TREE_NODE_SOURCE_DROP))
    return {**value, "nodes": nodes}


def _open_research_state(state: Any) -> Any:
    if not isinstance(state, Mapping):
        return state
    return {
        key: [row for row in rows if not isinstance(row, Mapping)
              or row.get("status") in OPEN_RESEARCH_STATUSES]
        if key in ("missing_information", "uncertainties", "review_triggers")
        and isinstance(rows, list) else rows
        for key, rows in state.items()}


def _opportunity_ledger(value: Any) -> Any:
    # identity_index (#734) is never trimmed: the discovery worker needs
    # every identity, past the items cap.
    value = _with_rows(value, "items", OPPORTUNITY_ITEM_KEEP)
    if not isinstance(value, Mapping) or not isinstance(
            value.get("items"), list):
        return value
    return {**value, "items": [
        {**item, "research_state": _open_research_state(
            item["research_state"])}
        if isinstance(item, Mapping) and "research_state" in item else item
        for item in value["items"]]}


def _inbox_item(item: Any) -> Any:
    if not isinstance(item, Mapping):
        return item
    kept = {key: item[key] for key in INBOX_ITEM_KEEP
            if key in item and not (key == "error" and item[key] is None)}
    target = item.get("target")
    if isinstance(target, Mapping):
        kept["target"] = {key: target[key] for key in INBOX_TARGET_KEEP
                          if key in target}
    result = item.get("result")
    if isinstance(result, Mapping):
        digest = {key: result[key] for key in INBOX_RESULT_KEEP
                  if key in result}
        role_output = result.get("role_output")
        if isinstance(role_output, Mapping):
            output: dict[str, Any] = {}
            if isinstance(role_output.get("leads"), list):
                output["leads"] = _rows(role_output["leads"], INBOX_LEAD_KEEP)
            output.update({key: role_output[key] for key in INBOX_PANEL_KEEP
                           if key in role_output})
            digest["role_output"] = output
        kept["result"] = digest
    return kept


def _forecast_item(item: Any, generated_at: Any) -> Any:
    if not isinstance(item, Mapping):
        return item
    item = {key: row for key, row in item.items()
            if not (key == "supersedes_forecast_id" and row is None)
            and not (key in FORECAST_DEFAULTS
                     and row == FORECAST_DEFAULTS[key])}
    expectation = item.get("expectation")
    if isinstance(expectation, Mapping):
        from .forecasts import _resolution_rule

        # The registry derives the rule from the kind and direction.
        derived = _resolution_rule(expectation)
        item["expectation"] = {
            key: row for key, row in expectation.items()
            if row is not None
            and not (key == "resolution_rule" and row == derived)}
    if isinstance(item.get("metric"), Mapping):
        item["metric"] = _without(item["metric"], *FORECAST_METRIC_DROP)
        if not _is_due(item, generated_at):
            source = item["metric"].get("source")
            if isinstance(source, Mapping):
                item["metric"] = {**item["metric"], "source": {
                    key: source[key] for key in FORECAST_SOURCE_KEEP
                    if key in source}}
            item.pop("invalidation_condition", None)
    return item


def _instant(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo is not None else None


def _is_due(item: Mapping[str, Any], generated_at: Any) -> bool:
    """False for a forecast the host is not to measure: one already
    resolved, or an open one whose target time is still ahead. Anything
    else, a target time that cannot be read included, stays whole."""
    status = item.get("measurement_status")
    if status in FORECAST_CLOSED:
        return False
    if status != "open":
        return True
    target, now = _instant(item.get("target_at")), _instant(generated_at)
    return target is None or now is None or target <= now


def _forecast_ledger(value: Any, generated_at: Any = None) -> Any:
    value = _with_rows(value, "items", FORECAST_ITEM_KEEP)
    if not isinstance(value, Mapping) or not isinstance(
            value.get("items"), list):
        return value
    return {**value, "items": [
        _forecast_item(item, generated_at) for item in value["items"]]}


OUTCOME_RATIONALE_CHARS = 80


def _decision_outcomes(value: Any) -> Any:
    """A row leaves out the changes it has none of, and clips its rationale
    to what names the decision (its card and recent_reasoning have it)."""
    if not isinstance(value, Mapping) or not isinstance(
            value.get("decisions"), list):
        return value
    return {**value, "decisions": [
        {key: (row[:OUTCOME_RATIONALE_CHARS - 3] + "..."
               if key == "rationale" and isinstance(row, str)
               and len(row) > OUTCOME_RATIONALE_CHARS else row)
         for key, row in item.items()
         if row is not None and row != {} and row != []}
        if isinstance(item, Mapping) else item
        for item in value["decisions"]]}


def _own_passing_strikes(result: dict[str, Any]) -> None:
    """theses.versions rows: a passing_strikes block carries its own row's
    version_id, so the block does not say it again."""
    theses = result.get("theses")
    if not isinstance(theses, Mapping) or not isinstance(
            theses.get("versions"), list):
        return
    result["theses"] = {**theses, "versions": [
        {**row, "passing_strikes": _without(row["passing_strikes"],
                                            "version_id")}
        if isinstance(row, Mapping)
        and isinstance(row.get("passing_strikes"), Mapping)
        and row["passing_strikes"].get("version_id") == row.get("version_id")
        else row for row in theses["versions"]]}


def _recent_input_selection(value: Any) -> Any:
    excluded = value.get("inputs_excluded_without_valid_receipt") \
        if isinstance(value, Mapping) else None
    if not isinstance(excluded, list) or len(excluded) <= INPUT_EXCLUDED_SHOWN:
        return value
    return {**value,
            "inputs_excluded_without_valid_receipt":
                excluded[-INPUT_EXCLUDED_SHOWN:],
            "inputs_excluded_not_shown": len(excluded) - INPUT_EXCLUDED_SHOWN}


SCAN_MEANS = (
    "New names, not held, from the weekly LEAPs scan, worker discovery leads "
    "and scan-finalist panels, best current first (NEXT_RUN's new_name_slot "
    "duty points here): why is the short form, thesis is none or "
    "'<status> <id>' (draft, adopted, stale), next_step what comes next "
    "(a row without one: write a thesis or reject the name; no put before an "
    "adopted thesis). A new name gets a thesis before any put: write "
    "thesis_update off-hours or adopt a panel draft. A name the host "
    "rejected leaves the list until a scan surfaces it again. scan says "
    "when the weekly scan last ran."
)


def _scan_candidates(value: Any) -> Any:
    """The rows NEXT_RUN shows when it has room: symbol, the short why,
    the thesis word and, but for the default of a name with no thesis, its
    next step; the best ``MAX_NEXT_RUN_ROWS``, the rest in not_shown."""
    if not isinstance(value, Mapping) or not isinstance(
            value.get("candidates"), list):
        return value
    from .scan_candidates import (
        BRIEF_CHARS, MAX_NEXT_RUN_ROWS, _clip, next_step, thesis_word)

    default = next_step({"status": "none"})
    rows = []
    for row in value["candidates"]:
        if isinstance(row, Mapping) and isinstance(row.get("thesis"), Mapping):
            thesis = thesis_word(row["thesis"])
            row = {
                "symbol": row.get("symbol"),
                "why": row.get("brief") or _clip(row.get("why"), BRIEF_CHARS),
                "thesis": thesis,
                **({} if thesis == "none" and row.get("next_step") == default
                   else {"next_step": row.get("next_step")}),
            }
        rows.append(row)
    out = {**value, "candidates": rows[:MAX_NEXT_RUN_ROWS],
           "what_this_means": SCAN_MEANS}
    if len(rows) > MAX_NEXT_RUN_ROWS:
        out["not_shown"] = int(value.get("not_shown") or 0) + len(
            rows) - MAX_NEXT_RUN_ROWS
    return out


def _market_scout(value: Any) -> Any:
    """The host's own last discovery pass, as the Mac counted it: budget and
    usage numbers, how many candidates and which (id and instrument); the
    scope it wrote, its budget rationale and each candidate's reasons are
    its own words, in the candidate file it staged."""
    if not isinstance(value, Mapping):
        return value
    out = _without(value, "scope")
    if isinstance(out.get("budget"), Mapping):
        out["budget"] = _without(out["budget"], "rationale")
    if isinstance(out.get("candidates"), list):
        out["candidates"] = [
            {"candidate_id": row.get("candidate_id"),
             "instrument": _text(row.get("instrument")
                                 or _mapping(row.get("identity")).get(
                                     "instrument"))}
            if isinstance(row, Mapping) and (
                "identity" in row or "instrument" in row) else row
            for row in out["candidates"]]
    return out


def _host_work(value: Any) -> Any:
    """The last focused run's delivery says what it affected in the Mac's
    own terms, as admission's does not (RESEARCH_DELIVERY_DROP)."""
    latest = value.get("latest") if isinstance(value, Mapping) else None
    delivery = latest.get("research_delivery") \
        if isinstance(latest, Mapping) else None
    if not isinstance(delivery, Mapping):
        return value
    return {**value, "latest": {**latest, "research_delivery": _without(
        delivery, *RESEARCH_DELIVERY_DROP)}}


def _same_passing_lines(result: dict[str, Any]) -> None:
    """decision_ledger verdict rows: a passing_strikes ``<version_id>:
    <line>`` equal to theses.versions' line for that version is replaced
    by ``<version_id>: as in theses.versions``."""
    theses, ledger = result.get("theses"), result.get("decision_ledger")
    if not isinstance(theses, Mapping) or not isinstance(ledger, Mapping) \
            or not isinstance(ledger.get("last_verdicts"), list):
        return
    lines = {
        row.get("version_id"): row["passing_strikes"].get("line")
        for row in theses.get("versions") or ()
        if isinstance(row, Mapping)
        and isinstance(row.get("passing_strikes"), Mapping)}
    rows = []
    for row in ledger["last_verdicts"]:
        value = row.get("passing_strikes") if isinstance(row, Mapping) \
            else None
        if isinstance(value, str):
            version, sep, line = value.partition(": ")
            if sep and line and lines.get(version) == line:
                row = {**row, "passing_strikes": f"{version}: {PASSING_SAME}"}
        rows.append(row)
    result["decision_ledger"] = {**ledger, "last_verdicts": rows}


# Sentences of a legend that say nothing to this run (DQ10, host FEEDBACK
# size): about fields the host's file leaves out, a ceremony that is retired
# and lists that are empty. Each is cut only where it reads exactly so.
INBOX_LEGEND_CUTS = (
    " worker_health reports bounded measured status and explicitly "
    "supplied usage/rate-limit observations, not inferred capacity or a "
    "spending recommendation. worker_alerts surfaces explicit failure "
    "statuses and stale records per worker without hardcoded thresholds.",
)
INBOX_CEREMONY_CUT = " Only adoption_required_record_ids need a host disposition."
ADOPTION_MEANS = (
    "Optional worker leads and what became of them, as counts. A row is a "
    "worker record and its disposition; question_adoptions link exact "
    "worker-proposed questions to the brain-authored opportunity events "
    "that adopted them, without granting the worker authority to mutate the "
    "ledger; adopted_lead keeps bounded content of used leads after raw "
    "inbox expiry. Worker records are never connector or decision authority."
)
THESES_EMPTY_LIST_CUTS = {
    "unchecked_adoptions": (
        " unchecked_adoptions: current versions adopted without a recorded "
        "source check."),
    "legacy_files": (
        " legacy_files are pre-record files that are not versions; a "
        "recorded version replaces each (a placeholder left where a legacy "
        "note was removed is not one)."),
}


def _without_words(text: Any, *cuts: str) -> Any:
    if not isinstance(text, str):
        return text
    for cut in cuts:
        text = text.replace(cut, "")
    return text


def _idle_legends(result: dict[str, Any]) -> None:
    """What_this_means texts that describe nothing this run has: no thesis
    score, no expiring instruction, an empty theses list, a retired worker
    disposition ceremony and fields the host's file leaves out."""
    ledger = result.get("decision_ledger")
    scores = ledger.get("thesis_scores") if isinstance(ledger, Mapping) \
        else None
    if isinstance(scores, Mapping) and not (
            scores.get("count") or scores.get("recent")
            or scores.get("pending")):
        result["decision_ledger"] = {**ledger, "thesis_scores": _without(
            scores, "what_this_means")}
    expiry = result.get("instruction_expiry")
    if isinstance(expiry, Mapping) and not (
            expiry.get("due_count") or expiry.get("decision_needed_count")
            or expiry.get("active_decision_count") or expiry.get("items")):
        result["instruction_expiry"] = _without(expiry, "what_this_means")
    theses = result.get("theses")
    if isinstance(theses, Mapping) and isinstance(
            theses.get("what_this_means"), str):
        result["theses"] = {**theses, "what_this_means": _without_words(
            theses["what_this_means"], *(
                cut for name, cut in THESES_EMPTY_LIST_CUTS.items()
                if not theses.get(name)))}
    adoption = result.get("worker_research_adoption")
    retired = isinstance(adoption, Mapping) and _mapping(
        adoption.get("disposition_ceremony")).get("status") == "retired"
    inbox = result.get("research_inbox")
    if isinstance(inbox, Mapping) and isinstance(
            inbox.get("what_this_means"), str):
        result["research_inbox"] = {**inbox, "what_this_means":
            _without_words(inbox["what_this_means"], *INBOX_LEGEND_CUTS,
                           *([INBOX_CEREMONY_CUT] if retired else []))}
    if retired and isinstance(adoption.get("what_this_means"), str) \
            and adoption["what_this_means"].startswith(
                "These measure host handling of optional worker leads."):
        result["worker_research_adoption"] = {
            **adoption, "what_this_means": ADOPTION_MEANS}


def _same_rationale(result: dict[str, Any]) -> None:
    """recent_reasoning cycles: a rationale equal to its decision card's
    (``card:cycle:<cycle_id>``, shown in decision_cards) is left to the
    card."""
    reasoning, cards = result.get("recent_reasoning"), result.get(
        "decision_cards")
    if not isinstance(reasoning, Mapping) or not isinstance(
            reasoning.get("cycles"), list) or not isinstance(
            cards, Mapping) or not isinstance(cards.get("cards"), list):
        return
    said = {card.get("card_id"): card.get("rationale")
            for card in cards["cards"] if isinstance(card, Mapping)}
    result["recent_reasoning"] = {**reasoning, "cycles": [
        {key: item for key, item in row.items() if key != "rationale"}
        if isinstance(row, Mapping) and isinstance(row.get("rationale"), str)
        and said.get(f"card:cycle:{row.get('cycle_id')}") == row["rationale"]
        else row for row in reasoning["cycles"]]}


def _research_inbox(value: Any) -> Any:
    value = _without(value, *RESEARCH_INBOX_DROP)
    if not isinstance(value, Mapping) or not isinstance(
            value.get("items"), list):
        return value
    # A failed worker record (an authentication error, say) is no lead.
    items = [item for item in value["items"]
             if not isinstance(item, Mapping)
             or item.get("status") == "completed"]
    out = {**value, "items": [_inbox_item(item) for item in items]}
    if len(items) < len(value["items"]):
        out["not_shown"] = int(value.get("not_shown") or 0) + len(
            value["items"]) - len(items)
    return out


def _admission(value: Any) -> Any:
    # host_work already is the latest continuation.
    value = _without(value, "continuation")
    if not isinstance(value, Mapping):
        return value
    if "diagnostics_summary" in value:
        return value
    out = dict(value)
    warnings = value.get("quality_warnings")
    if isinstance(warnings, list):
        grouped: dict[Any, dict[str, Any]] = {}
        rows: list[Any] = []
        for row in warnings:
            if not isinstance(row, Mapping) or "code" not in row:
                rows.append(row)
                continue
            if "details" in row:
                rows.append(row)
                continue
            group = grouped.get(row["code"])
            if group is None:
                group = {"code": row["code"], "details": [],
                         **({"fix": row["fix"]} if "fix" in row else {})}
                grouped[row["code"]] = group
                rows.append(group)
            if row.get("detail") is not None:
                group["details"].append(row["detail"])
        out["quality_warnings"] = [
            {**row, "details": [_clip(detail) for detail in row["details"]]}
            if isinstance(row, Mapping) and isinstance(row.get("details"),
                                                       list) else row
            for row in rows]
    if isinstance(value.get("quarantined"), list):
        out["quarantined"] = _quarantined(value["quarantined"])
    if isinstance(value.get("research_delivery"), Mapping):
        out["research_delivery"] = _without(
            value["research_delivery"], *RESEARCH_DELIVERY_DROP)
    return _admission_diagnostics(out)


def _admission_diagnostics(value: dict[str, Any]) -> dict[str, Any]:
    fields = {"quality_warnings": "details", "quarantined": QUARANTINE_ACTIONS}
    original = {key: value[key] for key in fields if key in value}

    def size(part: Mapping[str, Any]) -> int:
        # The fix of a code is said once whatever the samples, so it is not
        # what the target bounds: the details and actions are.
        bare = {key: [{name: item for name, item in row.items()
                       if name != "fix"} if isinstance(row, Mapping) else row
                      for row in rows] if isinstance(rows, list) else rows
                for key, rows in part.items()}
        return len(json.dumps(
            bare, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

    if size(original) <= ADMISSION_DIAGNOSTIC_TARGET_BYTES:
        return value
    for limit in (3, 2, 1, 0):
        compact = {}
        for key, field in fields.items():
            rows = original.get(key)
            if not isinstance(rows, list):
                continue
            kept = []
            for row in rows:
                if not isinstance(row, Mapping) or "code" not in row:
                    kept.append(_clip(row))
                    continue
                details = row.get(field)
                details = details if isinstance(details, list) else []
                kept.append({
                    "code": row["code"], "count": len(details),
                    field: [_clip(item) for item in details[:limit]],
                    "not_shown": max(0, len(details) - limit),
                    # Once per code, whatever the samples: it says what to
                    # change, and the details only where.
                    **({"fix": row["fix"]} if "fix" in row else {}),
                })
            compact[key] = kept
        if size(compact) <= ADMISSION_DIAGNOSTIC_TARGET_BYTES:
            break
    return {
        **value, **compact,
        "diagnostics_summary": {
            "sample_limit_per_code": limit,
            "full_record": "cycle-receipt:" + str(value.get("cycle_id", "")),
        },
    }


def _clip(detail: Any) -> Any:
    if isinstance(detail, str) and len(detail) > WARNING_DETAIL_CHARS:
        return detail[:WARNING_DETAIL_CHARS - 3] + "..."
    return detail


def _rules(value: Any) -> Any:
    """While no rule is proposed, what_this_means leaves out what
    proposed.replay and proposed.shadow say."""
    from .decision_rules import RULES_PROPOSED_MEANS

    proposed = value.get("proposed") if isinstance(value, Mapping) else None
    means = value.get("what_this_means") if isinstance(value, Mapping) \
        else None
    if (isinstance(proposed, Mapping) and proposed.get("count") == 0
            and isinstance(means, str) and RULES_PROPOSED_MEANS in means):
        return {**value, "what_this_means": means.replace(
            RULES_PROPOSED_MEANS, "")}
    return value


def _quarantined(rows: list[Any]) -> list[Any]:
    """One row per code with the actions it took, in first-seen order."""
    grouped: dict[Any, dict[str, Any]] = {}
    out: list[Any] = []
    for row in rows:
        if not isinstance(row, Mapping) or "code" not in row:
            out.append(row)
            continue
        group = grouped.get(row["code"])
        if group is None:
            group = {"code": row["code"], QUARANTINE_ACTIONS: []}
            grouped[row["code"]] = group
            out.append(group)
        actions = (row[QUARANTINE_ACTIONS]
                   if isinstance(row.get(QUARANTINE_ACTIONS), list)
                   else [row["action"]] if "action" in row else [])
        group[QUARANTINE_ACTIONS].extend(actions)
    return out


def _shed_opportunity_ledger(value: Any) -> Any:
    """Over the cap: the items go, the identity index and counts stay."""
    if not isinstance(value, Mapping):
        return None
    kept = {key: value[key] for key in OPPORTUNITY_LEDGER_SHED_KEEP
            if key in value}
    if isinstance(value.get("total"), int):
        kept["not_shown"] = value["total"]
    kept["items"] = []
    return kept


SHEDS = {"opportunity_ledger": _shed_opportunity_ledger}

# Trims that read another top-level field of the payload.
PAYLOAD_TRIMS = {
    "forecast_ledger": lambda value, payload: _forecast_ledger(
        value, payload.get("generated_at")),
}


TRIMS = {
    "opportunity_ledger": _opportunity_ledger,
    "worker_research_adoption":
        lambda value: _with_rows(value, "recent", WORKER_ADOPTION_ROW_KEEP),
    "execution_blockers":
        lambda value: _with_rows(value, "recent", EXECUTION_BLOCKER_ROW_KEEP),
    "decision_cards": _decision_cards,
    "tool_inventory": lambda value: {
        **{key: value[key] for key in TOOL_INVENTORY_KEEP if key in value},
        "tool_manifest_report": "never send it: the Mac carries the last "
                                "finalized inventory forward",
    } if isinstance(value, Mapping) and value else value,
    "research_tree": _research_tree,
    "host_work": _host_work,
    "market_scout": _market_scout,
    "scan_candidates": _scan_candidates,
    "decision_outcomes": _decision_outcomes,
    "recent_input_selection": _recent_input_selection,
    "admission": _admission,
    "rules": lambda value: _rules(_with_rows(value, "approved", RULE_KEEP)),
    "goals": lambda value: _with_rows(value, "recent_closed",
                                      GOAL_CLOSED_KEEP),
    # Past repetition reviews; next_candidate_template.decision_repetition
    # carries what the next review needs.
    "decision_repetition": lambda value: _without(value, "recent_reviews"),
    "research_agenda": lambda value: _without(value, *RESEARCH_AGENDA_DROP),
    "research_inbox": _research_inbox,
    "forecast_calibration":
        lambda value: _without(value, *FORECAST_CALIBRATION_DROP),
    # The example is the committed schema file; name it, do not copy it.
    "semantic_expected_input_shape":
        lambda value: None if value is None else SEMANTIC_EXAMPLE_POINTER,
}


def dumps(payload: Mapping[str, Any]) -> str:
    """One top-level section per line, compact JSON inside."""
    if not payload:
        return "{}\n"
    return "{\n" + ",\n".join(
        json.dumps(str(key)) + ":"
        + json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        for key, value in payload.items()
    ) + "\n}\n"


def size_bytes(payload: Mapping[str, Any]) -> int:
    return len(dumps(payload).encode("utf-8"))


def host_feedback(
    payload: Mapping[str, Any],
    *,
    cap_bytes: int = FEEDBACK_HOST_FIT_BYTES,
) -> dict[str, Any]:
    """The host's FEEDBACK from the full read model.

    Idempotent: feeding it its own output returns the same payload."""
    from .host_read_guard import protect_host_reads
    from .host_payload_refs import compact, expand

    payload = expand(payload)

    previous = payload.get("diet")
    previous = previous if isinstance(previous, Mapping) else {}
    omitted = sorted({
        key for key in (*payload, *(previous.get("omitted") or ()))
        if key in HOST_OMITTED})
    result: dict[str, Any] = {}
    for key in (*[key for key in HOST_ORDER if key in payload],
                *[key for key in payload if key not in HOST_ORDER]):
        if key == "diet" or key in HOST_OMITTED:
            continue
        trim = TRIMS.get(key)
        if key in PAYLOAD_TRIMS:
            result[key] = PAYLOAD_TRIMS[key](payload[key], payload)
        else:
            result[key] = trim(payload[key]) if trim is not None \
                else payload[key]
    # A section shed in part stays in the payload in its shed form.
    shed = [str(key) for key in previous.get("shed") or ()
            if key not in payload or key in SHEDS]
    _same_passing_lines(result)
    _own_passing_strikes(result)
    _same_rationale(result)
    _idle_legends(result)
    result = protect_host_reads(result)
    result["diet"] = {
        "rule": DIET_RULE,
        "trimmed": DIET_TRIMMED,
        "omitted": omitted,
        "instead": {key: HOST_OMITTED[key] for key in omitted
                    if key in OMITTED_INSTEAD},
        "shed": shed,
        "cap_bytes": cap_bytes,
    }
    for key in SHED_ORDER:
        if size_bytes(compact(result)) <= cap_bytes:
            break
        if key in result and key not in shed:
            partial = SHEDS[key](result[key]) if key in SHEDS else None
            if partial is None:
                del result[key]
            else:
                result[key] = partial
            shed.append(key)
    if shed:
        # Visible to the host here, and to the Mac in the brain report and
        # ops/decision_quality DQ10 (shed_notice).
        result["diet"]["notice"] = shed_notice(shed, cap_bytes)
    return compact(result)


def shed_notice(shed: Any, cap_bytes: Any = FEEDBACK_HOST_CAP_BYTES) -> str:
    """``FEEDBACK shed: <sections> (over the <cap>-byte cap)``."""
    names = ", ".join(str(name) for name in shed or ())
    return f"FEEDBACK shed: {names} (over the {cap_bytes}-byte cap)"


def is_host_view(payload: Any) -> bool:
    """True for the host's file (it carries ``diet``), i.e. a reader that
    asked for the read model got FEEDBACK.json because the read model is
    not on this checkout or belongs to another pass."""
    return isinstance(payload, Mapping) and isinstance(
        payload.get("diet"), Mapping)


def read_model_path(feedback_path: Path | str) -> Path:
    """The read model beside a FEEDBACK.json (host_input/FEEDBACK.json ->
    host_input/.read_model/FEEDBACK.json)."""
    path = Path(feedback_path)
    return path.parent / READ_MODEL_DIRNAME / path.name


def load_read_model(feedback_path: Path | str) -> Any:
    """The Mac's full FEEDBACK read model for a FEEDBACK.json path.

    Reads FEEDBACK.json first (its errors propagate as before), then the
    read model if it was written in the same pass; otherwise FEEDBACK.json
    is the best available view."""
    from .host_payload_refs import expand

    feedback = json.loads(Path(feedback_path).read_text(encoding="utf-8"))
    if isinstance(feedback, Mapping):
        feedback = expand(feedback)
    try:
        model = json.loads(
            read_model_path(feedback_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return feedback
    if (
        isinstance(model, Mapping) and isinstance(feedback, Mapping)
        and model.get("generated_at") is not None
        and model.get("generated_at") == feedback.get("generated_at")
    ):
        return model
    return feedback
