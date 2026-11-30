"""Build a pre-filled skeleton for the host's *next* semantic candidate.

The host is a weaker model that tends to copy its previous candidate file
forward and edit it in place. That candidate carries a stale ``cycle_id``,
stale ``schedule_context`` timestamps, resolved-but-still-listed opportunity
slots, and stale evidence references -- the single largest source of
refusals (``schedule_context_task_id``, ``opportunity_research_state_invalid``,
``worker_research_disposition_missing``, ``decision_repetition_prior_cycle_
mismatch``, and friends).

This module builds a fresh skeleton instead, using ONLY values the runtime
already knows from the journal: the schedule contract's ``task_id``, the
worker records the host is currently required to dispose of, the ledger's
current state for every open opportunity, the last *finalized* (not merely
accepted) prior cycle id, the venues used by the most recent accepted
``market_sessions`` payload, and the current carry-forward eligibility for
``market_scout_report``/``research_agenda``. Every field the runtime cannot
know -- because it requires the host's own reasoning about markets, risk, or
evidence -- is filled with a ``"<FILL: ...>"`` placeholder that names the
exact instruction and, where useful, the allowed values.

Nothing here is committed as an input. It is advisory feedback only: the
host is instructed to copy this object, replace every placeholder, and NOT
carry over field values from its own previous (possibly stale) candidate for
any field this template already covers.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Sequence

from .compact_stage_status import (
    COMPACT_STAGE_STATUS_EFFECTIVE_AT,
    MAX_EVIDENCE_REFS,
    MAX_SUMMARY_CHARS,
    STAGE_STATUS_FIELD,
)
from .decision_repetition import latest_prior_finalized_decision_selection
from .feedback_diet import OPEN_RESEARCH_STATUSES
from .learning_dispositions_cutover import (
    LEARNING_DISPOSITIONS_SPARSE_EFFECTIVE_AT,
)
from .market_scout_cutover import MARKET_SCOUT_OPTIONAL_EFFECTIVE_AT
from .opportunity_ledger import (
    REVISIT_RESULTS,
    TERMINAL_STATES,
    TRANSITIONS,
    _current_state,
)
from .research_agenda_cutover import RESEARCH_AGENDA_OPTIONAL_EFFECTIVE_AT
from .research_allocation import _committed_question_pairs, _open_question_pairs
from .schedule_ledger import INTERVENTIONS, TRIGGERS, load_schedule_contract
from .semantic_candidate import (
    CORE_STAGE_GRAPH,
    CARRY_FORWARD_LIMITS,
    CARRY_FORWARD_STAGE_IDS,
    PORTFOLIO_BALANCES_FIELD,
    PORTFOLIO_POSITIONS_FIELD,
    SEMANTIC_INPUT_SCHEMA_VERSION,
    _latest_finalized_portfolio_field_snapshot,
    _latest_finalized_stage_field,
)
from .worker_research_dispositions import WORKER_RESEARCH_DISPOSITIONS

# Target upper bound on the serialized template. Approximate, not exact: the
# per-section limits below keep the actual payload well under this.
TARGET_MAX_SERIALIZED_BYTES = 15_000

MAX_OPPORTUNITY_REVISIT_ROWS = 3
MAX_RESEARCH_STATE_ROWS = 4
MAX_WORKER_DISPOSITION_ROWS = 12
MAX_QUESTION_HINTS = 12
MAX_REOPEN_LINK_HINTS = 12
LEARNING_STAGE_IDS = ("learning_audit", "meta_research", "self_improvement")


def _fill(instruction: str) -> str:
    return f"<FILL: {instruction}>"


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _stage_status_sections() -> dict[str, Any]:
    """Protocol v2 slice 3: one compact row per required core stage."""
    fill = _fill("stage_status_legend")
    return {
        STAGE_STATUS_FIELD: [
            {
                "stage_id": stage_id,
                "status": fill,
                "summary": fill,
                "evidence": [fill],
                "blockers": [],
                "confidence": fill,
            }
            for stage_id, _phase, _dependencies in CORE_STAGE_GRAPH
        ],
        "stage_status_legend": {
            "status": (
                "completed | blocked | skipped. completed only for a stage "
                "you actually performed this run; a stage whose dependency "
                "is blocked is blocked or skipped."
            ),
            "summary": (
                f"one line, at most {MAX_SUMMARY_CHARS} characters: what the "
                "stage found or why it did not run."
            ),
            "evidence": (
                f"1-{MAX_EVIDENCE_REFS} stage:<id> or finding:<id> refs from "
                "THIS cycle."
            ),
            "blockers": "[] unless blocked or skipped; then what stopped it.",
            "confidence": "a number from 0 to 1, or null.",
            "specialists": (
                "add one row (same fields) per specialist stage that a "
                "research[].specialist_stage_id names."
            ),
        },
    }


def _expected_slot_rule() -> str:
    return (
        "derive from UTC started_at, anchor_at, cadence_minutes and "
        "grace_minutes, never a prior expected_slot. Before anchor, use "
        "anchor only within grace. Otherwise preceding = anchor + "
        "floor((started_at-anchor)/cadence)*cadence; following = "
        "preceding+cadence. Use following if following-started_at <= "
        "grace, else preceding."
    )


def _schedule_context_template(
    profile_root: Path | str | None,
) -> dict[str, Any] | None:
    if profile_root is None:
        return None
    try:
        contract = load_schedule_contract(profile_root)
    except (OSError, ValueError):
        return None
    if not contract or contract.get("enabled") is not True:
        return None
    return {
        "schema_version": 2,
        "task_id": contract["task_id"],
        "platform_run_id": None,
        "platform_run_id_status": "unavailable",
        "expected_slot": _fill(_expected_slot_rule()),
        "started_at": _fill(
            "this cycle's actual UTC start timestamp, ISO 8601 with "
            "offset"
        ),
        "source_observed_at": _fill(
            "UTC timestamp your primary source (e.g. the IBKR snapshot) "
            "was observed at, ISO 8601 with offset"
        ),
        "trigger": _fill(f"one of {sorted(TRIGGERS)}"),
        "intervention": _fill(f"one of {sorted(INTERVENTIONS)}"),
    }


def _worker_disposition_rows(
    research_inbox: Mapping[str, Any] | None,
) -> tuple[str | None, list[dict[str, Any]], int]:
    if not isinstance(research_inbox, Mapping):
        return None, [], 0
    projection_id = research_inbox.get("projection_id")
    required_ids = [
        _text(value)
        for value in research_inbox.get("adoption_required_record_ids") or ()
        if _text(value)
    ]
    truncated = max(0, len(required_ids) - MAX_WORKER_DISPOSITION_ROWS)
    rows = [
        {
            "worker_record_id": worker_record_id,
            "disposition": _fill("legend"),
            "evidence": [_fill("legend")],
            "rationale": _fill("reason"),
            "revisit_condition": _fill("legend"),
        }
        for worker_record_id in required_ids[:MAX_WORKER_DISPOSITION_ROWS]
    ]
    return (
        _text(projection_id) or None,
        rows,
        truncated,
    )


def _worker_research_dispositions_legend() -> dict[str, Any]:
    return {
        "disposition": (
            "one of " + str(sorted(WORKER_RESEARCH_DISPOSITIONS))
        ),
        "evidence": (
            "THIS-cycle stage:<id>/finding:<id> refs; non-empty for "
            "used_as_lead or a tested, rejected lead; [] otherwise"
        ),
        "revisit_condition": (
            "Deferred only: condition <=600 chars; null otherwise"
        ),
        "specialist_stage_binding": (
            "Selected candidate_id must match exactly one "
            "research[].specialist_stage_id and its stage_outputs key. "
            "Never invent research or select an unresearched candidate."
        ),
        "note": (
            "One row per adoption_required_record_ids id; missing rows "
            "are refused. When worker_lead_test.due, use a primary_record_id "
            "(if given) as lead or an evidence-backed rejection."
        ),
    }


def _stable_state_rows(
    rows: Any,
    *,
    text_field: str,
    limit: int,
    keep_id: str = "",
) -> tuple[list[dict[str, Any]], int]:
    if not isinstance(rows, list):
        return [], 0
    usable = [row for row in rows if isinstance(row, Mapping)]
    # A closed row (resolved, retired) is carried forward by the builder
    # when the host omits it (semantic_candidate
    # _derive_research_state_overlay), so the template lists the open ones;
    # all of them only while none is open (a retired trigger may need
    # reactivating), and the committed next question whatever its status.
    open_rows = [
        row for row in usable
        if row.get("status") in OPEN_RESEARCH_STATUSES
        or (keep_id and row.get("id") == keep_id)
    ]
    if any(row.get("status") in OPEN_RESEARCH_STATUSES
           for row in open_rows):
        usable = open_rows
    truncated = max(0, len(usable) - limit)
    return [
        {
            "id": row.get("id"),
            text_field: row.get(text_field),
            "status": row.get("status"),
        }
        for row in usable[:limit]
    ], truncated


def _active_review_trigger_ids(review_triggers: Any) -> list[str]:
    if not isinstance(review_triggers, list):
        return []
    return [
        _text(row.get("id"))
        for row in review_triggers
        if isinstance(row, Mapping)
        and _text(row.get("status")).lower() == "active"
        and _text(row.get("id"))
    ]


def _opportunity_revisit_rows(
    records: Sequence[Mapping[str, Any]],
    *,
    reopen_links: bool = False,
) -> tuple[list[dict[str, Any]], int]:
    current, _identities = _current_state(records)
    open_opportunities = [
        payload for payload in current.values()
        if _text(payload.get("to_state")) not in TERMINAL_STATES
    ]
    open_opportunities.sort(
        key=lambda payload: (
            _text(payload.get("observed_at")),
            _text(payload.get("opportunity_id")),
        ),
    )
    truncated = max(0, len(open_opportunities) - MAX_OPPORTUNITY_REVISIT_ROWS)
    rows = []
    for payload in open_opportunities[:MAX_OPPORTUNITY_REVISIT_ROWS]:
        opportunity_id = payload.get("opportunity_id")
        from_state = payload.get("to_state")
        research_state = payload.get("research_state")
        research_state = (
            research_state if isinstance(research_state, Mapping) else {}
        )
        next_question_id = _text(research_state.get("next_question_id"))
        missing, missing_truncated = _stable_state_rows(
            research_state.get("missing_information"),
            text_field="question",
            limit=MAX_RESEARCH_STATE_ROWS,
            keep_id=next_question_id,
        )
        uncertainties, uncertainties_truncated = _stable_state_rows(
            research_state.get("uncertainties"),
            text_field="description",
            limit=MAX_RESEARCH_STATE_ROWS,
        )
        triggers, triggers_truncated = _stable_state_rows(
            research_state.get("review_triggers"),
            text_field="condition",
            limit=MAX_RESEARCH_STATE_ROWS,
        )
        active_trigger_ids = _active_review_trigger_ids(
            research_state.get("review_triggers")
        )
        allowed_next_states = sorted(
            TRANSITIONS.get(_text(from_state), set())
        )
        rows.append({
            "opportunity_id": opportunity_id,
            "identity": payload.get("identity"),
            "from_state": from_state,
            "to_state": _fill(
                f"{from_state!r} for revisit, else {allowed_next_states}"
            ),
            "rationale": _fill("why this update is made this cycle"),
            "evidence": [_fill("stage:<id>/finding:<id> from THIS cycle")],
            "research_state": {
                "missing_information": (
                    missing
                    + ([{
                        "_truncated_rows_not_shown": missing_truncated,
                    }] if missing_truncated else [])
                ),
                "uncertainties": (
                    uncertainties
                    + ([{
                        "_truncated_rows_not_shown": uncertainties_truncated,
                    }] if uncertainties_truncated else [])
                ),
                "review_triggers": (
                    triggers
                    + ([{
                        "_truncated_rows_not_shown": triggers_truncated,
                    }] if triggers_truncated else [])
                ),
                "next_question_id": next_question_id or None,
            },
            "revisit": {
                "trigger_id": (
                    _fill(f"one active id from {active_trigger_ids}")
                    if active_trigger_ids
                    else _fill(
                        "no active review_triggers; add/reactivate one "
                        "this cycle before revisiting"
                    )
                ),
                "target_missing_information_id": (
                    next_question_id
                    or _fill(
                        "no committed next_question_id; only set if "
                        "retargeting with a retarget_reason"
                    )
                ),
                "expected_information_gain": _fill(
                    "what evidence would resolve the target question"
                ),
                "result": _fill(f"one of {sorted(REVISIT_RESULTS)}"),
                "result_summary": _fill("<=600 chars: what this found"),
                "evidence": [
                    _fill("stage:<id>/finding:<id> from THIS cycle"),
                ],
                "legacy_state_initialization": False,
                "retarget_reason": None,
            },
            **({"reopens_event_id": None} if reopen_links else {}),
        })
    return rows, truncated


def _reopen_link_hints(
    records: Sequence[Mapping[str, Any]],
) -> dict[str, str]:
    """opportunity id -> its latest event record id, newest first: the
    reopens_event_id a linked reconsideration of it uses."""
    current, _identities = _current_state(records)
    latest = sorted(
        current.values(),
        key=lambda payload: (
            _text(payload.get("observed_at")),
            _text(payload.get("opportunity_id")),
        ),
        reverse=True,
    )
    hints: dict[str, str] = {}
    for payload in latest:
        opportunity_id = _text(payload.get("opportunity_id"))
        record_id = _text(payload.get("record_id"))
        if opportunity_id and record_id:
            hints[opportunity_id] = record_id
        if len(hints) >= MAX_REOPEN_LINK_HINTS:
            break
    return hints


def _opportunity_updates_legend(
    records: Sequence[Mapping[str, Any]] = (),
    *,
    reopen_links: bool = False,
) -> dict[str, Any]:
    links: dict[str, Any] = {}
    if reopen_links:
        links = {
            "reopens_event_id": (
                "null for a routine update. When this update reworks an "
                "opportunity because one of its review triggers fired, or "
                "reconsiders a parked or rejected one, set it to that "
                "opportunity's id in reopens_event_ids, the same "
                "reopens_event_id NEXT_RUN shows on its fired_triggers "
                "row. An id that is not an earlier event of "
                "that opportunity is dropped with a warning; a rejected or "
                "invalidated opportunity reopens to new only with its id."
            ),
            "reopens_event_ids": _reopen_link_hints(records),
        }
    return {
        "rows": (
            "Send a row only for work done this run; an unchanged copy "
            "is dropped."
        ),
        "research_state": (
            "Copy ledger id/question/description/condition verbatim; "
            "only status may change to resolved/retired. New "
            "missing_information rows: {id,question,why_it_matters,status}."
        ),
        "revisit": (
            "Required when to_state equals from_state, else may be null."
        ),
        "to_state": "from_state for a revisit, else an allowed transition.",
        **links,
    }


def _question_hint_pairs(
    pairs: set[tuple[str, str]],
) -> tuple[list[dict[str, str]], int]:
    ordered = sorted(pairs)
    truncated = max(0, len(ordered) - MAX_QUESTION_HINTS)
    return [
        {"opportunity_id": opportunity_id, "question_id": question_id}
        for opportunity_id, question_id in ordered[:MAX_QUESTION_HINTS]
    ], truncated


def _decision_repetition_hint(
    records: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    selection = latest_prior_finalized_decision_selection(
        records,
        current_cycle_id="",
    )
    committed, committed_truncated = _question_hint_pairs(
        _committed_question_pairs(records)
    )
    open_pairs, open_truncated = _question_hint_pairs(
        _open_question_pairs(records)
    )
    return {
        "prior_finalized_cycle_id": selection["latest_cycle_id"],
        "prior_finalized_decision_status": (
            selection["latest_decision_status"]
        ),
        "note": (
            "Last FINALIZED cycle (not last accepted/attempted). If "
            "decision.status == prior_finalized_decision_status, "
            "decision.repetition_review is required with prior_cycle_id "
            "== prior_finalized_cycle_id exactly, else "
            "decision_repetition_prior_cycle_mismatch. committed_questions "
            "= (opportunity_id, question_id) already promised as "
            "next_question_id; open_questions = every open question. A "
            "deliberate_wait review lists unresolved ids from "
            "open_questions."
        ),
        "committed_questions": committed,
        "committed_questions_not_shown": committed_truncated,
        "open_questions": open_pairs,
        "open_questions_not_shown": open_truncated,
    }


def _requirements_carry_committed(hint: Mapping[str, Any]) -> dict[str, Any]:
    """The hint when research_agenda_requirements lists every pair: the
    committed ones are marked ``committed: true`` there, and the open ones
    are named by question id (their opportunities are in the same rows)."""
    return {
        **{key: value for key, value in hint.items()
           if key not in ("committed_questions", "open_questions", "note")},
        "open_questions": [
            row["question_id"] for row in hint.get("open_questions") or ()
            if isinstance(row, Mapping) and row.get("question_id")],
        "note": hint["note"].replace(
            "committed_questions = (opportunity_id, question_id) already "
            "promised as next_question_id; open_questions = every open "
            "question.",
            "research_agenda_requirements rows with committed true are "
            "(opportunity_id, question_id) pairs already promised as "
            "next_question_id; open_questions = every open question's id."),
    }


CARRY_FORWARD_REFUSED_IF = (
    "run registers a forecast or creates/deletes an instruction"
)


def _carry_forward_eligibility(
    records: Sequence[Mapping[str, Any]],
    *,
    skip: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    hints: dict[str, Any] = {}
    for field, limit in CARRY_FORWARD_LIMITS.items():
        if field not in CARRY_FORWARD_STAGE_IDS or field in skip:
            continue
        prior = _latest_finalized_stage_field(records, field=field)
        if prior is None:
            hints[field] = {
                "eligible": False,
                "reason": "no prior finalized value exists to carry",
            }
            continue
        _value, source_cycle_id, count = prior
        next_count = count + 1
        hints[field] = {
            "eligible": next_count <= limit,
            "source_cycle_id": source_cycle_id,
            "prior_carry_count": count,
            "would_become_count": next_count,
            "limit": limit,
        }

    limit = CARRY_FORWARD_LIMITS[PORTFOLIO_POSITIONS_FIELD]
    prior = _latest_finalized_portfolio_field_snapshot(
        records, field=PORTFOLIO_POSITIONS_FIELD)
    if prior is None:
        hints[PORTFOLIO_POSITIONS_FIELD] = {
            "eligible": False,
            "reason": "no prior finalized accepted portfolio snapshot exists",
        }
    else:
        snapshot, source_cycle_id, count = prior
        next_count = count + 1
        hints[PORTFOLIO_POSITIONS_FIELD] = {
            "eligible_by_prior": next_count <= limit,
            "source_cycle_id": source_cycle_id,
            "prior_observed_at": snapshot.get("observed_at"),
            "prior_carry_count": count,
            "would_become_count": next_count,
            "limit": limit,
            "runtime_guards": (
                "positions: no trade at/after prior_observed_at and prior age "
                "must be <=24h while any market is open, <=72h while all "
                "markets are closed"
            ),
        }
    # The value-free attestation publishes no balances, so a prior with
    # net_liquidation_value/cash is a legacy raw read: never offer it.
    hints[PORTFOLIO_BALANCES_FIELD] = {
        "eligible": False,
        "reason": "value-free evidence has no balances; never send them",
    }

    # R8 (#416): no tool_manifest_report row. The builder
    # (semantic_candidate._tool_manifest) carries the last finalized
    # inventory forward whenever the field is omitted, past its carry limit
    # too, so an "ineligible" row only invited an 87 KB manifest.

    # semantic_candidate._carry_forward_guard_issues: any carried section
    # refuses a forecast or an instruction create/delete, so eligibility is
    # conditional on the run's own work.
    for hint in hints.values():
        if hint.get("eligible") or hint.get("eligible_by_prior"):
            hint["refused_if"] = CARRY_FORWARD_REFUSED_IF
    hints["_note"] = (
        "List a field in unchanged_from_prior only if eligible, "
        "genuinely unchanged this cycle and its refused_if does not apply "
        "(that refuses the cycle); portfolio runtime_guards are hard checks."
    )
    return hints


def _market_sessions_template(
    records: Sequence[Mapping[str, Any]],
) -> dict[str, Any] | None:
    from .market_sessions import latest_market_sessions

    latest = latest_market_sessions(records)
    markets = latest.get("markets") if isinstance(latest, Mapping) else None
    if not isinstance(markets, list) or not markets:
        return None
    template_markets = []
    for market in markets:
        if not isinstance(market, Mapping):
            continue
        template_markets.append({
            "region": market.get("region"),
            "venue": market.get("venue"),
            "timezone": market.get("timezone"),
            "status": _fill(
                "one of open|closed|pre_market|post_market|holiday|"
                "auction|unknown, from a fresh calendar check this cycle"
            ),
            "is_open": _fill("boolean matching status above"),
            "next_open": _fill("ISO 8601 timestamp, strictly future"),
            "next_close": _fill("ISO 8601 timestamp, strictly future"),
            "evidence": [_fill(
                "{tool, result} from a calendar/clock check made THIS "
                "cycle; local_time is derived by the builder, omit it"
            )],
        })
    return {
        "observed_at": _fill(
            "UTC timestamp this cycle's session evidence was observed at"
        ),
        "markets": template_markets,
        "overlap": _fill(
            "one of both_open|eu_only|us_only|none_open, consistent with "
            "is_open above"
        ),
        "_note": (
            "region/venue/timezone are carried from the last accepted "
            "market_sessions payload; local_time is a pure function of "
            "observed_at and timezone and is filled in by the builder, "
            "never supply it yourself."
        ),
    }


def build_next_candidate_template(
    records: Sequence[Mapping[str, Any]],
    *,
    research_inbox: Mapping[str, Any] | None = None,
    profile_root: Path | str | None = None,
    worker_lead_test: Mapping[str, Any] | None = None,
    worker_ceremony_retired: bool = False,
    research_agenda_retired: bool = False,
    compact_stage_status: bool = False,
    market_scout_retired: bool = False,
    learning_dispositions_sparse: bool = False,
    candidate_agenda_delta: bool = False,
    reopen_links: bool = False,
    preflight: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return a deterministic, journal-derived skeleton for the next candidate.

    Deterministic given ``records``/``research_inbox``/``profile_root``: no
    wall-clock reads. Every value the runtime cannot derive mechanically is a
    ``"<FILL: ...>"`` placeholder string naming the exact instruction.

    ``worker_ceremony_retired`` (protocol v2 slice 1; the caller decides it
    from the operator switch and the cutover) drops the worker disposition
    sections and their placeholders and asks only for an optional
    ``worker_leads_used`` list.

    ``research_agenda_retired`` (protocol v2 slice 2, same kind of switch)
    stops asking for ``research_agenda``/``allocation_plan``: no agenda
    requirements, no agenda carry-forward hint, no agenda or specialist
    selection instructions. Why-this-item goes in ``decision.rationale``.

    ``compact_stage_status`` (protocol v2 slice 3, same kind of switch) asks
    for one ``stage_status`` row per required stage instead of full
    ``stage_outputs``.

    ``market_scout_retired`` (protocol v2 slice 4, same kind of switch) stops
    asking for ``market_scout_report``: no Market Scout shape instruction and
    no report carry-forward hint; a report is sent only when the run actually
    scouted. The ``market_scout`` stage itself stays.

    ``learning_dispositions_sparse`` (protocol v2 slice 5, same kind of
    switch) stops asking for no_change rows: ``learning_stage_dispositions``
    is an empty list plus a legend for the row a stage that carries an
    artifact still needs; the Mac records every omitted stage as no_change.

    ``reopen_links`` (runtime/reopen_link_cutover.py; the caller decides it
    from the cutover) adds ``reopens_event_id: null`` to every opportunity
    row and a legend with each opportunity's latest event id, the link a
    reconsideration on a fired trigger or of a parked item sets.

    ``preflight`` (runtime/semantic_candidate.host_preflight, derived by the
    caller for the time it writes FEEDBACK) is published as is: admission's
    structural rules that the host's preflight(candidate,FEEDBACK) checks
    before the staging write.

    ``candidate_agenda_delta`` is published only while its dated revision
    is active. A present agenda covers the host's actual considerations,
    not a repeated disposition of every question retained in the ledger.
    """
    projection_id, worker_rows, worker_truncated = _worker_disposition_rows(
        research_inbox
    )
    worker_lead_test_payload = (
        dict(worker_lead_test)
        if isinstance(worker_lead_test, Mapping)
        else {
            "due": False,
            "primary_record_ids": [],
            "last_tested_cycle_id": None,
        }
    )
    opportunity_rows, opportunity_truncated = _opportunity_revisit_rows(
        records, reopen_links=reopen_links,
    )
    repetition_hint = _decision_repetition_hint(records)
    required_pairs = sorted({
        (
            _text(row.get("opportunity_id")),
            _text(row.get("question_id")),
        )
        for row in (
            list(repetition_hint.get("committed_questions") or ())
            + list(repetition_hint.get("open_questions") or ())
        )
        if isinstance(row, Mapping)
        and _text(row.get("opportunity_id"))
        and _text(row.get("question_id"))
    })
    research_direction_instruction = (
        "Use every exact pair in research_agenda_requirements as "
        "research_agenda.candidates opportunity_id and "
        "target_missing_information_id, selected or rejected with a reason."
        if required_pairs
        else
        "research_agenda_requirements is empty; do not invent durable "
        "questions to satisfy this template."
    )
    stage_term = (
        "a stage_status row" if compact_stage_status else "stage_outputs"
    )
    agenda_instruction = (
        "Every committed question pair must be represented in the agenda; "
        "every open question must be considered until candidate_agenda_delta "
        "is active. Select only when its candidate_id has matching "
        f"specialist research and {stage_term}. For untouched but required "
        "rows, use brief distinct factual trigger, selection_reason and "
        "rejection_reason; an allocation_plan also requires four nonempty "
        "allocation_factors per row. Do not copy the finding into each. "
        "For duty work outside an agenda question, select "
        "candidate_id agenda-roll-census-<YYYYMMDD> (or "
        "agenda-<duty>-<YYYYMMDD>), instrument BOOK, strategy_family "
        "volatility_options, opportunity_id and "
        "target_missing_information_id null, with a one-line selection_reason. "
    )
    committed_pairs = {
        (_text(row.get("opportunity_id")), _text(row.get("question_id")))
        for row in repetition_hint.get("committed_questions") or ()
        if isinstance(row, Mapping)
    }
    agenda_sections: dict[str, Any] = {
        "research_agenda_requirements": [
            {
                "opportunity_id": opportunity_id,
                "target_missing_information_id": question_id,
                **({"committed": True}
                   if (opportunity_id, question_id) in committed_pairs
                   else {}),
            }
            for opportunity_id, question_id in required_pairs
        ],
    }
    if candidate_agenda_delta:
        agenda_sections = {}
        agenda_instruction = (
            "A present research_agenda lists only work and alternatives "
            "you actually considered THIS run. Untouched question pairs "
            "stay in the Mac's ledger; do not copy them as rejected rows. "
            "Keep drivers, selection_rationale, selected specialist "
            "bindings and an honestly considered rejected alternative; "
            "give each a distinct one-line reason, not the finding again. "
            "Omit allocation_plan/allocation_factors unless actually used; "
            "omit unused null references. "
        )
        research_direction_instruction = (
            "Use exact opportunity_id/target_missing_information_id pairs "
            "for questions you did consider, never invent a question id."
        )
    if research_agenda_retired:
        agenda_sections = {}
        agenda_instruction = ""
        research_direction_instruction = (
            "Omit research_agenda and allocation_plan (optional for cycles "
            f"after {RESEARCH_AGENDA_OPTIONAL_EFFECTIVE_AT}); say why you "
            "chose this item in decision.rationale. research[] rows may omit "
            "specialist_stage_id, or bind it to decision or to "
            + (
                "a stage_status row" if compact_stage_status
                else "a stage_outputs key"
            )
            + " you wrote for that specialist pass."
        )
    if agenda_sections.get("research_agenda_requirements"):
        # The requirements already list every committed pair, marked: the
        # hint need not list them again (DQ10, host FEEDBACK size).
        repetition_hint = _requirements_carry_committed(repetition_hint)
    stage_sections: dict[str, Any] = {}
    # runtime/memory_packets.py: the memory_retrieval stage cites the
    # NEXT_RUN memory_packets ids it used and says what memory changed
    # (prompts/host-task.md MEMORY).
    memory_instruction = (
        "memory_retrieval: memory_ids (the NEXT_RUN memory_packets ids you "
        "used, [] if none) and memory_changed (\"memory changed: <what it "
        "changed in this decision>\" or \"memory changed nothing because "
        "<reason>\"). ")
    stage_instruction = memory_instruction
    if compact_stage_status:
        stage_sections = _stage_status_sections()
        stage_instruction = (
            "Write stage_status (one row per stage listed, plus one per "
            "specialist your research binds to) and omit stage_outputs "
            f"(compact stage status, cycles after "
            f"{COMPACT_STAGE_STATUS_EFFECTIVE_AT}); never mark a stage "
            "completed that you did not perform. The memory_retrieval "
            "summary carries its memory ids and memory changed line. "
            + memory_instruction
        )
    worker_sections: dict[str, Any] = {
        "worker_research_projection_id": projection_id,
        "worker_lead_test": {
            "due": bool(worker_lead_test_payload.get("due")),
            "primary_record_ids": list(
                worker_lead_test_payload.get("primary_record_ids") or ()
            ),
            "last_tested_cycle_id": (
                worker_lead_test_payload.get("last_tested_cycle_id")
            ),
            "contract": (
                "If due is true, test one projected lead with current-cycle "
                "stage:/finding: evidence. If primary_record_ids is non-empty, "
                "the tested row must use one of those primary ids. If due is "
                "false, deferring all rows is allowed for one cycle."
            ),
        },
        "worker_research_dispositions": worker_rows,
        "worker_research_dispositions_not_shown": worker_truncated,
        "worker_research_dispositions_legend": (
            _worker_research_dispositions_legend()
        ),
    }
    worker_instruction = (
        "retain current ledger/schedule/worker values, not older copies. "
    )
    if research_agenda_retired:
        # The agenda-selection binding rule lives in the worker legend.
        worker_sections["worker_research_dispositions_legend"].pop(
            "specialist_stage_binding", None,
        )
    if worker_ceremony_retired:
        worker_sections = {}
        worker_instruction = (
            "retain current ledger/schedule values, not older copies. "
            "List research_inbox record_ids you actually used in this run's "
            "research as top-level worker_leads_used; omit it when you used "
            "none. Never write worker_research_dispositions, worker_lead_test "
            "or worker_research_projection_id. "
            # Kept from the retired worker legend; not worker-specific.
            # Slice 2 replaces it with research_direction_instruction.
            + (
                ""
                if research_agenda_retired
                else _worker_research_dispositions_legend()[
                    "specialist_stage_binding"
                ] + " "
            )
        )
    scout_instruction = (
        "Market Scout must "
        "always be an object with exactly scope, budget, tool_calls, candidates, "
        "budget_variance; zero candidates still requires scan evidence. "
    )
    if market_scout_retired:
        scout_instruction = (
            "Omit market_scout_report (optional for cycles after "
            f"{MARKET_SCOUT_OPTIONAL_EFFECTIVE_AT}); send one only when this "
            "run actually scouted for new ideas, such as an off-hours "
            "exploration run, never to fill the template. The market_scout "
            "stage stays: say in its "
            + ("stage_status row" if compact_stage_status else "stage output")
            + " how this run found its work. "
        )
    learning_instruction = ""
    learning_sections: dict[str, Any] = {
        "learning_stage_dispositions": [
            {
                "stage_id": stage_id,
                "disposition": _fill(
                    "one of no_change|... per LLM_HOST_CONTRACT.md"
                ),
                "rationale": _fill(
                    "why this disposition for this learning stage"
                ),
                "evidence": [_fill("stage:<id> or finding:<id> ref")],
            }
            for stage_id in LEARNING_STAGE_IDS
        ],
    }
    if learning_dispositions_sparse:
        learning_instruction = (
            "learning_stage_dispositions rows are only needed when they "
            "carry an artifact (cycles after "
            f"{LEARNING_DISPOSITIONS_SPARSE_EFFECTIVE_AT}): add one row per "
            "learning stage that produced an artifact this run, shaped as "
            "learning_stage_dispositions_legend says, and omit no_change "
            "rows; the Mac records every omitted stage as no_change. Every "
            "declared lesson, goal event, memory distillation or mutation "
            "needs a row citing it. "
        )
        learning_sections = {
            "learning_stage_dispositions": [],
            "learning_stage_dispositions_legend": {
                "stage_id": "learning_audit, meta_research or "
                            "self_improvement; at most one row each",
                "disposition": "artifact",
                "rationale": "what durable change this stage made, at most "
                             "600 characters",
                "evidence": "1-8 stage:<id> or finding:<id> refs from this "
                            "cycle",
                "artifact_refs": "1-8 refs declared in this candidate: "
                                 "lesson:<id>, goal:<id>, goal:<id>:progress, "
                                 "goal:<id>:closed, memory-distillation:<id> "
                                 "or mutation:<id> (self_improvement only)",
            },
        }
    template: dict[str, Any] = {
        "instructions": (
            "Start your NEXT candidate here. Fill every <FILL: ...>; "
            + worker_instruction
            + "Supply omitted sections yourself. "
            + agenda_instruction
            + stage_instruction
            + "decision.change_conditions and decision.change_condition_reviews "
            "use stage:<id>/finding:<id> evidence from THIS cycle. "
            "Never send tool_manifest_report: the Mac carries the last "
            "finalized inventory forward. "
            + scout_instruction
            + "Web: any kind/value URL source_refs must have an identical web_sources "
            "URL; omit source_refs to derive them. Leave snapshot positions/cash/"
            "net_liquidation_value/open_orders/trades/order_instructions absent "
            "(runtime derives them from evidence results and declared "
            "bindings); never add portfolio_positions/"
            "portfolio_balances; or declare eligible unchanged_from_prior "
            "within all runtime guards. Publish portfolio/orders/trades via "
            "host_attestation. "
            "Every research row needs both a non-empty question and finding. "
            + learning_instruction
            + research_direction_instruction
            + "Optional observed run timing: follow "
            "next_work_template.thesis_run.timing; helpers stamp phases."
            " Do not republish whole NEXT_RUN/FEEDBACK file responses as "
            "research. Reuse retained public findings; record only truthful "
            "bounded evidence when needed, never trim or re-encode protected "
            "content to bypass a refusal. Canonical result-string line "
            "limits are in preflight.canonical_result_lines."
        ),
        "semantic_input_schema_version": SEMANTIC_INPUT_SCHEMA_VERSION,
        "cycle_id": _fill(
            "cycle-<UTC start YYYYMMDDTHHMMSSZ>-<short unique suffix>; "
            "unique, never reused from a refused or corrected attempt"
        ),
        "corrects_candidate_id": None,
        # Exactly this literal; a description here refuses the cycle
        # (qwkroll5, 2026-10-27: source_must_be_ibkr).
        "source": "ibkr",
        "unchanged_from_prior": [],
        "unchanged_from_prior_eligibility": _carry_forward_eligibility(
            records,
            skip=frozenset(
                field for field, retired in (
                    ("research_agenda", research_agenda_retired),
                    ("market_scout_report", market_scout_retired),
                ) if retired
            ),
        ),
        **worker_sections,
        "schedule_context": _schedule_context_template(profile_root),
        "opportunity_updates": opportunity_rows,
        "opportunity_updates_not_shown": opportunity_truncated,
        "opportunity_updates_legend": _opportunity_updates_legend(
            records, reopen_links=reopen_links,
        ),
        "decision_repetition": repetition_hint,
        "candidate_size_guidance": (
            "30KB target; never truncate real tool results. Give distinct "
            "conclusions in research.finding, findings[].statement, stage "
            "observations and decision.rationale; cite stage:/finding: ids "
            "instead of repeating paragraphs. market_sessions.markets[] "
            "uses evidence_tool_call_ids, not a second evidence result; "
            "web_sources URLs need no duplicate source_refs (Mac derives "
            "them). Send only actual opportunity_updates; no template hints "
            "or cognitive_stages. JSON.stringify once; UTF-8/base64/hash "
            "locally, no tool/chunk loops. One create_file; retain STAGE "
            "CHECK and #762 retry rules."
        ),
        **agenda_sections,
        "market_sessions": _market_sessions_template(records),
        **stage_sections,
        **learning_sections,
    }
    if preflight is not None:
        template["preflight"] = dict(preflight)
        template["instructions"] += (
            " preflight is what preflight(candidate,FEEDBACK) checks before "
            "the write; it is not part of the candidate."
        )
    return template


def build_next_work_template(
    records: Sequence[Mapping[str, Any]],
    *,
    profile_root: Path | str | None = None,
) -> dict[str, Any]:
    """A focused host-authored job, not a fabricated full cognitive cycle."""
    from .repair_work import REPAIR_GUIDE
    return {
        "repair": REPAIR_GUIDE,
        "instructions": (
            "The host chooses one useful job and supplies its actual result. "
            "Read FEEDBACK.host_work for the last finalized continuation. "
            "If that view is truncated, recover the exact text from its canonical_input. "
            "Resume it or change focus with a reason; no fixed hourly rotation "
            "or research ranking is chosen by the runtime. Do not claim that "
            "unperformed stages ran. Full-cycle review is still required for "
            "recommendations, experiments or learning-artifact promotion. "
            "Keep host_work.result, research.finding, findings[].statement "
            "and decision.rationale distinct; do not repeat paragraphs. "
            "Link market evidence with evidence_tool_call_ids, not duplicate "
            "market_sessions.markets[].evidence results. "
            "For a single-name thesis, follow thesis_run below; it is "
            "authoring guidance, not another candidate or a required duty. "
            "Fill all placeholders, use the strict account/session helpers, "
            "and stage one fresh .semantic.json. No orders or task edits."
        ),
        "thesis_run": {
            "timing": (
                "Load host_tools/run_timing.js. Wrap actual source reads in "
                "timedRunStep(candidate,'read',read). Bracket reasoning across "
                "code steps with beginRunPhase(candidate,'reason') and "
                "endRunPhase(candidate,'reason'). Use timedStrictCore for "
                "assembly/preflight, and timedRunStep(...,'repair',...) for "
                "actual corrections. Begin publication just before "
                "serialization. Helpers stamp the clock; never fill guessed "
                "times or count an unperformed phase. run_timing is optional "
                "telemetry, not an admission requirement."
            ),
            "source_reuse": (
                "Separate collection from conclusions. Read public research "
                "from the prior finalized continuation's canonical_input, "
                "using its original sources/dates and provenance. Reuse "
                "unchanged verified public documents; check for newer "
                "results or filings before trusting freshness. Republish "
                "only changed research/findings, not the old full candidate "
                "or source payloads. For an actual archived-source read, "
                "record a compact current host_summary call with the original "
                "public locator/date and the host's actual source-check "
                "summary, never a replayed direct_connector_response or a "
                "new observation time for the original document. Account, "
                "orders, trades and market-session evidence stays fresh."
            ),
            "outcome": (
                "Use this next_work_template, not the full-review template. "
                "Add one host-authored thesis_update in FEEDBACK.theses.write_shape "
                "(host_tools/thesis_outcome.js recordHostThesis), or one "
                "thesis_decision in FEEDBACK.theses.no_thesis_shape "
                "(recordNoThesis). Never both. A rejected draft alone is "
                "not a thesis outcome. If evidence is insufficient, record "
                "no_thesis_yet with a reason and future revisit_at; do not "
                "invent scenario numbers to finish."
            ),
            "sources": (
                "Check the sources that can change this name's belief. "
                "Record actual calls once in research[].tool_calls; findings "
                "cite those tool_call_ids. Use finding:<id> in host_work.evidence. "
                "No specialist_stage_id or specialist stage is needed. "
                "Sources, dates, bear/base/bull probabilities and prices must "
                "meet the existing thesis shape; a thesis holds no sell level."
            ),
            "draft_review": (
                "When reviewing a draft, add thesis_draft_review as a list: "
                "{draft_id: exact current draft ID, verdict: adopted or rejected, "
                "reason: one public line}. Adoption also cites that ID in "
                "thesis_update.provenance.draft_ids with kind host, panel or "
                "bootstrap_agent as FEEDBACK.theses.write_shape allows; "
                "recordHostThesis is for host-only authorship and clears draft IDs. "
                "A rejected draft must not be cited in the update. Record the "
                "source check, not just a verdict."
            ),
            "strict_core": (
                "Keep fresh account/session evidence and schedule_context, "
                "assembleStrictCore and preflight unchanged. Omit stage_outputs, "
                "stage_status, learning rows, scout, agenda and unrelated "
                "risk-digest work. Only portfolio, host_work and decision run. "
                "Do not copy this guide or other template instructions into "
                "the candidate."
            ),
            "completion": (
                "Set host_work.status completed only when this job is done; "
                "otherwise preserve the work_id, actual progress and exact "
                "next_step for the next finalized continuation. Decision "
                "stays wait, researching or blocked. Recommendations, "
                "experiments and learning artifacts still require full review. "
                "Check delivery after intake: staged or accepted alone does "
                "not prove the thesis version or no-thesis decision persisted."
            ),
        },
        "semantic_input_schema_version": SEMANTIC_INPUT_SCHEMA_VERSION,
        "cycle_id": _fill("unique cycle-YYYYMMDDTHHMMSSZ-suffix from actual UTC start"),
        "as_of": _fill("timezone-qualified timestamp of this run's observations"),
        "source": "ibkr",
        "order_submission_used": False,
        "snapshot": {},
        # The same two blocks as next_candidate_template's, which copyScheduleContext
        # and buildMarketSessions read for every run: named, not repeated
        # (DQ10, host FEEDBACK size).
        "schedule_context": (
            None if _schedule_context_template(profile_root) is None
            else "as next_candidate_template.schedule_context"),
        "evidence_calls": [],
        "market_sessions": "as next_candidate_template.market_sessions",
        "host_work": {
            "schema_version": 1,
            "work_id": _fill("stable work ID; retain it when continuing the same job"),
            "focus": _fill("host-chosen work, such as research, challenge, monitoring or review"),
            "question": _fill("the specific question this run addresses"),
            "status": _fill("in_progress, completed or blocked; this is WORK state"),
            "result": _fill("what the host actually learned, checked or could not establish"),
            "next_step": _fill("exact continuation; null if the work is finished"),
            "resumes_cycle_id": None,
            "evidence": [],
            "blockers": [],
        },
        "research": [],
        "findings": [],
        "decision": {
            "status": _fill("wait, researching or blocked; recommendations need full review"),
            "rationale": _fill("host reasoning, not a runtime-selected action"),
        },
    }
