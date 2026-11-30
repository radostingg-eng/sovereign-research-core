"""Strict-core admission: only a small core may refuse a cycle.

Operator decisions:

  * 2026-10-13: only INTEGRITY violations may refuse a cycle; research
    quality and governance bookkeeping are warned on a cycle that still
    completes.
  * 2026-10-14: "Stop validating free-form LLM text if not needed." The
    default is inverted: every `validate_input` code is QUALITY (warned, its
    offending optional row/field quarantined) unless it belongs to the
    STRICT CORE below.

STRICT CORE (INTEGRITY, refuses):

  0. Privacy: any unredacted credential (``*credential*`` problems); after
     ``ACCOUNT_DATA_CUTOVER_AT``, ``private_account_data_published`` (a
     private account field outside host-task.md PRIVATE BOOK exceptions,
     runtime/account_data_cutover.py).
  1. Account evidence for portfolio / account_orders / account_trades /
     saved_instructions: attestation shape and forbidden keys
     (``account_attestation_*``), mixed origin, required producers present,
     their projections/bindings to ``/snapshot/*`` and ``/order_instructions``
     (``evidence_call_invalid`` on such a row, ``evidence_producer_missing``
     / ``evidence_projection_missing`` for them), snapshot authority
     (``missing_snapshot``, ``source_must_be_ibkr``, ``as_of`` checks,
     ``portfolio_carry_forward_*``).
  2. ``schedule_context_*`` / ``schedule_contract_*``.
  3. A decision object with a valid status.
  4. File/journal integrity: ``input_*``, ``retry_lineage_*``, cycle id /
     duplicate codes, ``*_payload_mismatch`` against the journal, schema
     version codes, the builder-generated stage graph, every order /
     instruction mutation-safety code (never relax anything that could
     cause or misreport a broker action), self-improvement ``mutation_*``,
     ``partial_cycle_*`` guards, tool manifest/inventory (IBKR action
     availability) and ``learning_disposition_*`` (required for
     finalization).

Everything else -- research rows and their tool calls/provenance, findings,
Market Scout, research agenda/allocation/binding (optional for cycles after
research_agenda_cutover.RESEARCH_AGENDA_OPTIONAL_EFFECTIVE_AT), stage output labels,
opportunity updates, memory distillation, decision change conditions /
repetition review / forecast assessment, forecasts, lessons, worker research
dispositions and worker_leads_used, adversarial disputes, goals, market
sessions (and their evidence rows), cited memory ids
(`runtime/memory_packets.py`) -- is BEST-EFFORT: warned, never refusing.

This module is the single source of truth for that split:

  * ``classify_error`` / ``partition_quality`` decide INTEGRITY vs QUALITY
    for one `validate_input`/`validate_*` error code (``data`` resolves the
    evidence row an ``evidence_call_invalid`` code points at).
  * ``quarantine_quality_errors`` drops/defaults the specific optional
    row/field a QUALITY error points at (never a section finalization
    requires), so the cycle can still execute and persist cleanly.
  * ``admit_with_quarantine`` repeats validate -> quarantine to a fixpoint
    (staging and execution both use this; see `runtime/staged_intake.py` and
    `runtime/run_host_cycle.py::run_one`).

QUALITY codes with nothing to drop (``*_required``, ``*_unaddressed``) are
warned as-is; a QUALITY code that cannot be quarantined never loops or
refuses. The builder-side twin of this split lives in
`runtime/semantic_best_effort.py`.

Verified instruction runs (`runtime/instruction_run_leniency.py`): for a
cycle after ``INSTRUCTION_RUN_LENIENCY_EFFECTIVE_AT`` whose decision is
recommended and whose create a later get lists, the stage-plan codes from
host-inserted stages are QUALITY when every core stage is present (the plan
is rebuilt from ``CORE_STAGE_GRAPH``), and so is a negative ROLL limit whose
legs and create request are the same credit combo (normalized to the
absolute net credit). Everything else in the strict core above still
refuses.

Miss scoring (`runtime/miss_scoring_cutover.py`, N10): for a cycle after
``MISS_SCORING_EFFECTIVE_AT``, ``goal_invalidation_after_deadline`` and
``forecast_adverse_invalidation_declined`` are QUALITY warnings that drop
nothing: the row is kept and persistence scores it as a miss.

Put cash coverage (`runtime/put_cash_coverage_cutover.py`): for a cycle
after ``PUT_CASH_COVERAGE_CUTOVER_AT``, ``put_cash_coverage_violation`` (a
new short put) and ``put_cash_coverage_right_unknown`` (a new SELL whose put
or call no source reads) are QUALITY warnings that drop nothing: the
instruction already exists in IBKR, so its card is flagged instead of the
cycle refused.

Never buy to open (`runtime/buy_to_open_cutover.py`): for a cycle after
``BUY_TO_OPEN_CUTOVER_AT``, ``buy_to_open_forbidden`` (an option a verified
create or combo leg buys without a short of that contract in the book
evidence) is a QUALITY warning that drops nothing, for the same reason: its
card says do not transmit and asks for the withdrawal.

Call coverage (`runtime/call_coverage.py`): for a cycle after
``CALL_COVERAGE_CUTOVER_AT`` the executor adds ``call_not_covered`` and
``call_coverage_unknown`` to the receipt's admission warnings after this
admission (they never pass through it, so they can never refuse); their
flag codes join ``FLAG_BY_CODE`` and the quarantine handler below.

Staged-instruction evidence (`runtime/instruction_evidence_cutover.py`):
for a cycle after ``INSTRUCTION_EVIDENCE_CUTOVER_AT``,
``instruction_lifecycle_update_invalid`` is QUALITY: a card-word or absent
``from_state`` is mapped to its lifecycle word and any other invalid row is
dropped, with a warning; producer-keyed evidence is listed; a no-change
row (same state on both sides) is dropped whatever its other lifecycle
codes. The evidence checks on ``to_state`` stay strict for every other
row.

Lifecycle evidence binding (`runtime/instruction_binding_cutover.py`): for a
cycle after ``INSTRUCTION_BINDING_CUTOVER_AT`` a submitted or executed row
whose account evidence is not rows of the cycle's own account read
(``instruction_lifecycle_evidence_unbound``) or not the order or fills of the
named instruction by contract, side and quantity
(``instruction_lifecycle_contract_unmatched``) is dropped with a warning,
and ``absent_from_listing`` maps to ``unknown`` in the card-word table.

Belief updates (`runtime/belief_updates.py`): for a cycle after
``BELIEF_UPDATES_EFFECTIVE_AT`` every ``belief_update*`` code is QUALITY and
one prefix handler drops what it names: a malformed row, an unknown prior
id (the row stays, unlinked) or an unknown evidence id.

Versioned theses (`runtime/theses.py`): every ``thesis_update*`` code is
QUALITY and one prefix handler drops what it names: the whole optional
``thesis_update`` section, one of its parts, or one cited draft id. It
adds no refusal.

Thesis-required sale (`runtime/thesis_required_sale.py`, gated revision
``thesis_required_sale``): ``sale_without_current_thesis`` (a new sale
whose ``decision.thesis_version_id`` cites no current thesis version
recorded before the run) is INTEGRITY only for a cycle whose ``as_of`` is
after ``THESIS_REQUIRED_SALE_EFFECTIVE_AT`` while the revision is active in
operator/cutover_activation.json; otherwise it is a QUALITY warning that
drops nothing.

Roll against the Mac's verdict (`runtime/roll_verdict_gate.py`, gated
revision ``roll_against_mac_verdict``): ``roll_against_mac_verdict`` (a
staged ROLL whose valuation under the current thesis puts keep, close or
assignment first, or that has no thesis or no valuation) is INTEGRITY only
for a cycle whose ``as_of`` is after ``ROLL_VERDICT_EFFECTIVE_AT`` while
the revision is active in operator/cutover_activation.json; otherwise it is
a QUALITY warning that drops nothing.

Unresolvable forecast sources (`runtime/forecast_sources.py`, gated
revision ``forecast_source_invalid``): ``forecast_source_unresolvable`` (a
new registration whose frozen source is a pseudo-reference or names an
earlier period than its target) is a QUALITY warning that keeps the row;
while the revision is active for the cycle the registration is dropped, the
cycle still runs. ``forecast_source_invalid_row`` drops one host
source_invalid outcome row.

Admission repairs (`runtime/admission_repair_cutover.py`): for a cycle after
``ADMISSION_REPAIR_EFFECTIVE_AT`` a new idea's missing thesis or
missing-information ``why_it_matters``, a stale ``from_state`` the ledger
state can replace, ledger-derived forecast keys and revisit words used as
research-row statuses are repaired (action ``repaired:...``) instead of
dropping the row or the forecasts. A repair replayed on a row it already
fixed is a no-op, never a drop.

Id-keyed quarantine targets (`runtime/quarantine_target_cutover.py`): for a
cycle after ``QUARANTINE_TARGET_EFFECTIVE_AT`` a code that names its row by
id or JSON pointer instead of index (worker disposition unexpected or
duplicate, worker authority citations, multiple goal progress or close rows,
section-level opportunity_updates codes) drops that row with
``_quarantine_list_field_by`` and friends. FEEDBACK lists
``quarantine_target_not_found:<code>`` for a receipt row whose locating
handler dropped nothing, on every cycle (read side only).
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from .instruction_run_leniency import (
    STAGE_PLAN_CODES as _INSTRUCTION_RUN_STAGE_PLAN_CODES,
    LIMIT_PRICE_CODE as _INSTRUCTION_RUN_LIMIT_PRICE_CODE,
    lenient_admission_error,
    normalize_roll_credit_limit_price,
    rebuild_stage_plan,
)
from .instruction_binding_cutover import (
    BINDING_CODES as _LIFECYCLE_BINDING_CODES,
    lenient_binding_error,
)
from .instruction_fill_allocation_cutover import (
    ALLOCATION_CODE as _FILL_ALLOCATION_CODE,
    fill_allocation_applies,
)
from .instruction_evidence_cutover import (
    LIFECYCLE_EVIDENCE_REQUIRED_CODE as _LIFECYCLE_EVIDENCE_REQUIRED_CODE,
    LIFECYCLE_ROW_CODES as _LIFECYCLE_ROW_CODES,
    LIFECYCLE_UPDATE_INVALID_CODE as _LIFECYCLE_UPDATE_INVALID_CODE,
    lenient_lifecycle_error,
    repair_lifecycle_evidence,
    repair_lifecycle_update,
)
from .admission_repair_cutover import (
    DROP as _REPAIR_DROP,
    REPAIRED as _REPAIRED,
    admission_repair_applies,
    repair_forecast_derived_keys,
    repair_missing_why_it_matters,
    repair_opportunity_from_state,
    repair_opportunity_thesis,
    research_status_synonyms,
)
from .reopen_link_cutover import drop_reopen_link
from .memory_packets import (
    CHANGE_MISSING_CODE as _MEMORY_CHANGE_MISSING_CODE,
    IDS_INVALID_CODE as _MEMORY_IDS_INVALID_CODE,
    UNKNOWN_ID_CODE as _MEMORY_UNKNOWN_ID_CODE,
    drop_invalid_citations,
    drop_unknown_citation,
    warn_only,
)
from .belief_updates import CODE_PREFIX as _BELIEF_UPDATE_PREFIX
from .belief_updates import quarantine as _quarantine_belief_update
from .theses import CODE_PREFIX as _THESIS_UPDATE_PREFIX
from .theses import quarantine as _quarantine_thesis_update
from .thesis_premises import quarantine as _quarantine_premise_observation
from .held_quantity_cutover import quarantine as _quarantine_held_quantity
from .held_quantities import redact_diagnostics
from .research_agenda_cutover import research_agenda_optional
from .put_cash_coverage_cutover import (
    FLAG_BY_CODE as _PUT_CASH_COVERAGE_FLAG_CODES,
    keep_flagged_instruction,
)
from .quarantine_target_cutover import (
    TARGET_NOT_FOUND_NOTE,
    quarantine_targets_apply,
)
from .thesis_required_sale import (
    CODE as _SALE_WITHOUT_THESIS_CODE,
    thesis_required_sale_applies,
)
from .thesis_record_refusal import (
    CODES as _THESIS_RECORD_CODES,
    thesis_record_refusal_applies,
)
from .roll_verdict_gate import (
    CODE as _ROLL_AGAINST_VERDICT_CODE,
    roll_verdict_applies,
)
from .forecast_sources import (
    REGISTRATION_CODE as _UNRESOLVABLE_SOURCE_CODE,
    ROW_CODE as _SOURCE_INVALID_ROW_CODE,
    source_invalid_applies,
)

# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------

ACCOUNT_EVIDENCE_PRODUCERS: frozenset[str] = frozenset({
    "portfolio",
    "account_orders",
    "account_trades",
    "saved_instructions",
})

# Exact code bases that stay INTEGRITY (grep of every validate_input path).
STRICT_BASES: frozenset[str] = frozenset({
    # 0. privacy (account_data_cutover; emitted only after its cutover)
    "private_account_data_published",
    # 1. account/snapshot authority
    "missing_snapshot",
    "source_must_be_ibkr",
    "missing_as_of",
    "unparseable_as_of",
    "as_of_without_timezone",
    "as_of_in_future",
    "order_submission_declaration_required",
    "live_order_submission_forbidden",
    "evidence_calls_must_be_a_list",
    "evidence_calls_too_many",
    "evidence_coverage_schema_version_invalid",
    # 3. decision object + valid status
    "missing_decision",
    "decision_status_not_allowed",
    "decision_stage_disagrees_with_decision",
    "experiment_contract_required",
    "experiment_field_required",
    # 4. schema versions
    "host_input_schema_version_required",
    "invalid_host_input_schema_version",
    "unsupported_host_input_schema_version",
    "staged_host_input_schema_version_required",
    # 4. builder-generated stage graph (structurally unexecutable otherwise)
    "cognitive_stages_must_be_nonempty_list",
    "cognitive_stage_not_an_object",
    "cognitive_stage_missing",
    "cognitive_stage_output_not_object",
    "cognitive_stage_tools_not_list",
    "cognitive_stage_dependencies_not_list",
    "cognitive_stage_status_invalid",
    "cognitive_stage_completed_after_noncompleted_dependency",
    "full_cycle_stage_missing",
    "full_cycle_stage_not_required",
    "full_cycle_specialist_not_required",
    "full_cycle_specialist_not_isolated",
    "evidence_arbitration_dependencies_mismatch",
    "cognitive_plan",
})
STRICT_PREFIXES: tuple[str, ...] = (
    "account_attestation_",
    "portfolio_carry_forward_",
    "contradictory_",
    "snapshot_",
    "schedule_context",
    "schedule_contract",
    "input_",
    "host_input_",
    "host_work_",
    "retry_lineage",
    "cycle_id",
    "duplicate_",
    "malformed_json",
    "order_",
    "instruction_",
    "recommended_instruction_",
    "known_instruction_recovery",
    "partial_cycle_",
    "mutation_",
    "learning_disposition",
    "learning_artifact",
    "tool_manifest_",
    "tool_inventory_",
    "latest_tool_inventory_",
    "semantic_",
)
# A journal record already holds a different payload for the same id.
STRICT_SUFFIXES: tuple[str, ...] = ("_payload_mismatch",)
# Contextual: strict only when the code concerns account evidence.
_EVIDENCE_CONTEXT_BASES = frozenset({
    "evidence_call_invalid",
    "evidence_producer_missing",
    "evidence_projection_missing",
    "tool_call_id_conflict",
})
# Lookalike keys are a rename the host can fix; the offending key is dropped
# only when its normalized name cannot collide with a strict section.
_LOOKALIKE_BASES = frozenset({
    "tool_manifest_lookalike_key_unsupported",
    "tool_manifest_lookalike_contract_preview",
    "forecast_outcome_lookalike_key_unsupported",
})


def error_base(error: str) -> str:
    """The code family before the first ``:`` detail separator."""
    return error.split(":", 1)[0]


def _evidence_row(data: Mapping[str, Any] | None, index: int | None) -> Any:
    calls = data.get("evidence_calls") if isinstance(data, Mapping) else None
    if isinstance(calls, list) and index is not None and 0 <= index < len(calls):
        return calls[index]
    return None


def _account_evidence_row(row: Any) -> bool:
    if not isinstance(row, Mapping):
        return False
    if str(row.get("producer", "")).strip() in ACCOUNT_EVIDENCE_PRODUCERS:
        return True
    projection = row.get("projection")
    bindings = (
        projection.get("bindings") if isinstance(projection, Mapping) else None
    )
    return any(
        isinstance(binding, Mapping)
        and str(binding.get("target_path", "")).startswith(
            ("/snapshot", "/order_instructions")
        )
        for binding in bindings or ()
    )


def _account_call_ids(data: Mapping[str, Any] | None) -> set[str]:
    ids: set[str] = set()
    calls = data.get("evidence_calls") if isinstance(data, Mapping) else None
    for row in calls or ():
        if _account_evidence_row(row):
            call = row.get("call")
            if isinstance(call, Mapping):
                ids.add(str(call.get("tool_call_id", "")).strip())
    return ids


def _strict_evidence_error(
    error: str, data: Mapping[str, Any] | None,
) -> bool:
    base = error_base(error)
    parts = error.split(":")
    if base in {"evidence_producer_missing", "evidence_projection_missing"}:
        # Every required producer except market_sessions is account
        # evidence; an unrecognized producer name stays strict too.
        producer = parts[1] if len(parts) > 1 else ""
        return producer != "market_sessions"
    if base == "evidence_call_invalid":
        if data is None:
            return True
        index = _as_int(parts[1] if len(parts) > 1 else None)
        row = _evidence_row(data, index)
        if row is None and index is None:
            return True
        return _account_evidence_row(row)
    if base == "tool_call_id_conflict":
        if data is None:
            return True
        call_id = ":".join(parts[1:])
        return call_id in _account_call_ids(data)
    return True


def is_strict_error(
    error: str, data: Mapping[str, Any] | None = None,
) -> bool:
    """True when ``error`` belongs to the strict core (refuses)."""
    base = error_base(error)
    if "credential" in error:
        # Privacy: an unredacted credential anywhere (research, scout or
        # evidence call, web-source URL or excerpt) refuses so staging
        # erases the candidate instead of promoting the secret.
        return True
    if base == _FILL_ALLOCATION_CODE:
        return False
    if base == _SALE_WITHOUT_THESIS_CODE:
        # runtime/thesis_required_sale.py: a new sale without a current,
        # pre-registered thesis refuses only while its gated revision is
        # active for this cycle; otherwise it is a warning that drops
        # nothing (and with no data, e.g. post-receipt, never refuses).
        return thesis_required_sale_applies(data)
    if base == _ROLL_AGAINST_VERDICT_CODE:
        # runtime/roll_verdict_gate.py: a staged roll the Mac's valuation
        # puts behind keep, close or assignment refuses only while its
        # gated revision is active for this cycle; a warning otherwise.
        return roll_verdict_applies(data)
    if base in _THESIS_RECORD_CODES and thesis_record_refusal_applies(data):
        # runtime/thesis_record_refusal.py: a thesis write or review that
        # did not record refuses only while that revision is active.
        return True
    if base == "host_work_evidence_invalid" and _host_work_evidence_droppable(data):
        return False
    if lenient_admission_error(error, data):
        # A verified instruction run after its cutover: the stage plan is
        # rebuilt or the ROLL credit sign normalized, never refused.
        return False
    if lenient_lifecycle_error(error, data):
        # instruction_evidence_cutover (L12): a follow-up row in the card's
        # vocabulary is mapped, a no-change or other invalid row dropped,
        # never refused.
        return False
    if lenient_binding_error(error, data):
        # instruction_binding_cutover (L22): a submitted or executed row
        # whose account evidence is not this cycle's own read of the
        # instruction's contract is dropped, never refused.
        return False
    if base in _EVIDENCE_CONTEXT_BASES:
        return _strict_evidence_error(error, data)
    if base in STRICT_BASES:
        return True
    if base in _LOOKALIKE_BASES:
        return False
    if base.endswith(STRICT_SUFFIXES):
        return True
    return base.startswith(STRICT_PREFIXES)


def classify_error(
    error: str, data: Mapping[str, Any] | None = None,
) -> str:
    """``"quality"`` (warn) or ``"integrity"`` (refuse) for one error code.

    Unknown future codes default to QUALITY unless their base matches a
    strict-core prefix: a new research-bookkeeping check can never silently
    start refusing cycles.
    """
    return "integrity" if is_strict_error(error, data) else "quality"


def integrity_only(errors: Sequence[str]) -> list[str]:
    """Post-receipt persisters re-validate their section; quality findings
    were already decided (warned/quarantined) at admission, so only an
    INTEGRITY error may stop persistence."""
    return [error for error in errors if classify_error(error) == "integrity"]


def partition_quality(
    errors: Sequence[str],
    data: Mapping[str, Any] | None = None,
) -> tuple[list[str], list[str]]:
    """Split ``errors`` into (integrity, quality), each sorted and deduped."""
    integrity = sorted({e for e in errors if is_strict_error(e, data)})
    quality = sorted({e for e in errors if not is_strict_error(e, data)})
    return integrity, quality


def partition_with_quality(
    data: Mapping[str, Any],
    errors: Sequence[str],
) -> tuple[list[str], list[str], list[str]]:
    """Three-way split: (integrity, quality, evidence_advisories).

    Reuses the existing advisory/partial-cycle-guard logic in
    ``run_host_cycle.partition_validation_errors`` so the pre-existing
    "partial evidence" path is completely unchanged; only its "blocking"
    bucket is further split into integrity vs quality here.
    """
    # Deferred import: run_host_cycle imports this module, so importing it
    # back at module load time would be circular.
    from .run_host_cycle import partition_validation_errors

    blocking, advisory = partition_validation_errors(data, errors)
    integrity, quality = partition_quality(blocking, data)
    return integrity, quality, list(advisory)


# ---------------------------------------------------------------------------
# Quarantine: drop the optional row/field a QUALITY error points at
# ---------------------------------------------------------------------------

def _as_int(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class _Dropped:
    """Tombstone for a quarantined list row.

    Rows are marked during one quarantine pass and swept afterwards, so
    several errors that index into the same list (e.g. opportunity_updates
    0, 1 and 3) all hit the rows they named instead of rows shifted by an
    earlier deletion. The tombstone keeps the row it replaced so an id-keyed
    handler still finds a row another code already dropped in this pass.
    """

    __slots__ = ("row",)

    def __init__(self, row: Any = None) -> None:
        self.row = row


def _drop_list_item(container: Any, index: int | None) -> bool:
    if (
        not isinstance(container, list)
        or index is None
        or not (0 <= index < len(container))
    ):
        return False
    if not isinstance(container[index], _Dropped):
        container[index] = _Dropped(container[index])
    return True


def _live_count(container: list) -> int:
    return sum(1 for row in container if not isinstance(row, _Dropped))


def _sweep_dropped(value: Any) -> Any:
    if isinstance(value, dict):
        for key, item in value.items():
            value[key] = _sweep_dropped(item)
        return value
    if isinstance(value, list):
        return [
            _sweep_dropped(item) for item in value
            if not isinstance(item, _Dropped)
        ]
    return value


def _stage(data: Mapping[str, Any], stage_id: str) -> dict[str, Any] | None:
    for row in data.get("cognitive_stages") or ():
        if isinstance(row, dict) and row.get("stage_id") == stage_id:
            return row
    return None


def _research_agenda(data: Mapping[str, Any]) -> dict[str, Any] | None:
    stage = _stage(data, "research_director")
    if not isinstance(stage, dict):
        return None
    output = stage.get("output")
    if not isinstance(output, dict):
        return None
    agenda = output.get("research_agenda")
    return agenda if isinstance(agenda, dict) else None


def _research_agenda_candidates(data: Mapping[str, Any]) -> list | None:
    agenda = _research_agenda(data)
    if agenda is None:
        return None
    candidates = agenda.get("candidates")
    return candidates if isinstance(candidates, list) else None


def _market_scout_report(data: Mapping[str, Any]) -> dict[str, Any] | None:
    stage = _stage(data, "market_scout")
    if not isinstance(stage, dict):
        return None
    output = stage.get("output")
    if not isinstance(output, dict):
        return None
    report = output.get("market_scout_report")
    return report if isinstance(report, dict) else None


def _locates_row(handler):
    """Mark a handler whose None means "the row this code names was not
    found" (never "kept on purpose"), so the read side can say so."""
    handler.locates_row = True
    return handler


def _quarantine_list_field(top_level_key: str):
    def _handler(data: Mapping[str, Any], parts: list[str]) -> str | None:
        index = _as_int(parts[1] if len(parts) > 1 else None)
        if _drop_list_item(data.get(top_level_key), index):
            return f"{top_level_key}[{index}]"
        return None
    return _locates_row(_handler)


def _row_id(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _quarantine_list_field_by(
    top_level_key: str,
    id_field: str,
    *,
    tag: str | None = None,
    mode: str | None = None,
):
    """runtime/quarantine_target_cutover.py: drop every row of
    ``top_level_key`` whose ``id_field`` equals the id the code carries:
    ``<code>:<id>``, or ``<code>:<tag>:<id>`` when ``tag`` is set (any other
    detail is left to the index handler). ``mode`` keeps only rows of that
    ``mode``. A row another code already dropped in this pass still counts
    as found."""
    def _handler(data: Mapping[str, Any], parts: list[str]) -> str | None:
        if tag is None:
            wanted = ":".join(parts[1:])
        elif len(parts) > 2 and parts[1] == tag:
            wanted = ":".join(parts[2:])
        else:
            return None
        rows = data.get(top_level_key)
        if not wanted or not isinstance(rows, list):
            return None
        dropped = []
        for index, row in enumerate(rows):
            original = row.row if isinstance(row, _Dropped) else row
            if (
                isinstance(original, Mapping)
                and _row_id(original.get(id_field)) == wanted
                and (mode is None or original.get("mode") == mode)
                and _drop_list_item(rows, index)
            ):
                dropped.append(f"{top_level_key}[{index}]")
        return "+".join(dropped) or None
    return _locates_row(_handler)


def _first_found(*handlers: QuarantineHandler) -> QuarantineHandler:
    """The first handler that locates something wins."""
    def _handler(data: Mapping[str, Any], parts: list[str]) -> str | None:
        for handler in handlers:
            pointer = handler(data, parts)
            if pointer:
                return pointer
        return None
    return _locates_row(_handler)


def _after_target_cutover(
    after: QuarantineHandler, before: QuarantineHandler,
) -> QuarantineHandler:
    """runtime/quarantine_target_cutover.py: ``after`` for a cycle past the
    cutover, ``before`` (today's handler, unchanged) otherwise."""
    def _handler(data: Mapping[str, Any], parts: list[str]) -> str | None:
        if quarantine_targets_apply(data):
            return after(data, parts)
        return before(data, parts)
    if getattr(after, "locates_row", False) and getattr(
            before, "locates_row", False):
        _locates_row(_handler)
    return _handler


# Best-effort top-level list sections whose rows' evidence lists may lose a
# worker record id cited as authority. Never the decision, account evidence,
# instructions, host work, research tool calls or stage outputs.
_WORKER_AUTHORITY_DROP_SECTIONS = frozenset({
    "adversarial_disputes",
    "belief_updates",
    "findings",
    "forecast_registrations",
    "goal_observations",
    "lessons",
    "opportunity_updates",
    "worker_research_dispositions",
})


@_locates_row
def _quarantine_worker_authority_ref(
    data: Mapping[str, Any], parts: list[str],
) -> str | None:
    """worker_research_record_authority_forbidden:<json pointer>: drop the
    cited worker record id when the pointer is
    ``/<section>/<row>/<evidence key>/<item>`` in a best-effort section."""
    from .worker_research_dispositions import _EVIDENCE_KEYS

    tokens = ":".join(parts[1:]).split("/")
    if len(tokens) != 5 or tokens[0] != "":
        return None
    _, section, row_token, key, item_token = tokens
    rows = data.get(section)
    row_index = _as_int(row_token)
    item_index = _as_int(item_token)
    if (
        section not in _WORKER_AUTHORITY_DROP_SECTIONS
        or key not in _EVIDENCE_KEYS
        or not isinstance(rows, list)
        or row_index is None
        or not 0 <= row_index < len(rows)
    ):
        return None
    row = rows[row_index]
    row = row.row if isinstance(row, _Dropped) else row
    refs = row.get(key) if isinstance(row, Mapping) else None
    if (
        not isinstance(refs, list)
        or item_index is None
        or not 0 <= item_index < len(refs)
    ):
        return None
    ref = refs[item_index]
    if not isinstance(ref, (str, _Dropped)) or not _drop_list_item(
            refs, item_index):
        return None
    return f"{section}[{row_index}].{key}[{item_index}]"


@_locates_row
def _not_located(_data: Mapping[str, Any], _parts: list[str]) -> str | None:
    # A code whose row no handler located before the target cutover.
    return None


def _quarantine_decision_field(field_name: str):
    def _handler(data: Mapping[str, Any], parts: list[str]) -> str | None:
        decision = data.get("decision")
        if isinstance(decision, dict) and field_name in decision:
            del decision[field_name]
            return f"decision.{field_name}"
        return None
    return _handler


def _quarantine_decision_change_condition(
    data: Mapping[str, Any], _parts: list[str],
) -> str | None:
    # decision_change_conditions has a 1-8 row count floor (MAX_ROWS,
    # decision_change_conditions.py), so dropping just the offending row can
    # leave an empty list and trip the (INTEGRITY) count check -- worse than
    # the warning it was meant to clear. Drop the whole optional section
    # instead; change_condition_reviews references conditions by id and
    # would otherwise orphan into a new quality warning, so it goes with it.
    decision = data.get("decision")
    if not isinstance(decision, dict):
        return None
    dropped = []
    if "change_conditions" in decision:
        del decision["change_conditions"]
        dropped.append("decision.change_conditions")
    if "change_condition_reviews" in decision:
        del decision["change_condition_reviews"]
        dropped.append("decision.change_condition_reviews")
    return "+".join(dropped) or None


def _quarantine_decision_change_condition_review(
    data: Mapping[str, Any], parts: list[str],
) -> str | None:
    # decision_change_condition_review_unknown_condition: the review names a
    # condition_id this cycle's change_conditions list doesn't have. Same
    # count-floor reasoning as above applies to change_condition_reviews
    # (MAX_ROWS, no floor here but dropping piecemeal still risks orphaning
    # cross references) -- drop the whole reviews section.
    decision = data.get("decision")
    if isinstance(decision, dict) and "change_condition_reviews" in decision:
        del decision["change_condition_reviews"]
        return "decision.change_condition_reviews"
    return None


def _quarantine_research_agenda_candidate_by_index(
    data: Mapping[str, Any], parts: list[str],
) -> str | None:
    index = _as_int(parts[1] if len(parts) > 1 else None)
    if _drop_list_item(_research_agenda_candidates(data), index):
        return f"research_agenda.candidates[{index}]"
    return None


def _quarantine_agenda_link_deselect(
    data: Mapping[str, Any], parts: list[str],
) -> str | None:
    # opportunity_agenda_link_invalid / market_scout_agenda_link_invalid:
    # {index}:... points at a *selected* research_agenda candidate. Dropping
    # it would shift indices other validators key on; deselecting it is the
    # safe quarantine action that still fixes the point of the error (this
    # candidate stops being treated as linked/selected).
    index = _as_int(parts[1] if len(parts) > 1 else None)
    candidates = _research_agenda_candidates(data)
    if (
        isinstance(candidates, list)
        and index is not None
        and 0 <= index < len(candidates)
        and isinstance(candidates[index], dict)
        and candidates[index].get("selected") is True
    ):
        candidates[index]["selected"] = False
        return f"research_agenda.candidates[{index}].selected=False"
    return None


def _quarantine_research_agenda_field(field_name: str):
    def _handler(data: Mapping[str, Any], parts: list[str]) -> str | None:
        agenda = _research_agenda(data)
        if isinstance(agenda, dict) and field_name in agenda:
            del agenda[field_name]
            return f"research_agenda.{field_name}"
        return None
    return _handler


def _quarantine_research_binding(
    data: Mapping[str, Any], parts: list[str],
) -> str | None:
    # validate_input's missing_research check is unconditional: an empty
    # research list refuses regardless of schema or full-cycle mode. Never
    # drop the last remaining entry -- that would swap a QUALITY warning for
    # an unresolvable INTEGRITY refusal. Warned as-is once only one is left.
    index = _as_int(parts[1] if len(parts) > 1 else None)
    research = data.get("research")
    if research_agenda_optional(data):
        # Protocol v2 slice 2: binding is optional after the cutover, so an
        # unusable specialist_stage_id is removed and the research kept.
        row = (
            research[index]
            if isinstance(research, list) and index is not None
            and 0 <= index < len(research) else None
        )
        if isinstance(row, dict) and "specialist_stage_id" in row:
            del row["specialist_stage_id"]
            return f"research[{index}].specialist_stage_id"
        return None
    if not isinstance(research, list) or _live_count(research) <= 1:
        return None
    if _drop_list_item(research, index):
        return f"research[{index}]"
    return None


def _quarantine_market_scout_candidate(
    data: Mapping[str, Any], parts: list[str],
) -> str | None:
    index = _as_int(parts[1] if len(parts) > 1 else None)
    report = _market_scout_report(data)
    if isinstance(report, dict) and _drop_list_item(
        report.get("candidates"), index,
    ):
        return f"market_scout_report.candidates[{index}]"
    return None


def _quarantine_market_scout_tool_call(
    data: Mapping[str, Any], parts: list[str],
) -> str | None:
    index = _as_int(parts[1] if len(parts) > 1 else None)
    report = _market_scout_report(data)
    if isinstance(report, dict) and _drop_list_item(
        report.get("tool_calls"), index,
    ):
        return f"market_scout_report.tool_calls[{index}]"
    return None


def _quarantine_evidence_row(
    data: Mapping[str, Any], parts: list[str],
) -> str | None:
    """Drop a best-effort (non-account) evidence row and unlink its call id
    from market_sessions. Account evidence rows are strict and never reach
    quarantine; this re-checks so a mis-classification can never drop one."""
    index = _as_int(parts[1] if len(parts) > 1 else None)
    row = _evidence_row(data, index)
    if row is None or isinstance(row, _Dropped) or _account_evidence_row(row):
        return None
    call = row.get("call") if isinstance(row, Mapping) else None
    call_id = call.get("tool_call_id") if isinstance(call, Mapping) else None
    if not _drop_list_item(data.get("evidence_calls"), index):
        return None
    sessions = data.get("market_sessions")
    markets = sessions.get("markets") if isinstance(sessions, dict) else None
    for market in markets or ():
        ids = market.get("evidence_tool_call_ids") if isinstance(market, dict) else None
        if isinstance(ids, list) and call_id in ids:
            market["evidence_tool_call_ids"] = [v for v in ids if v != call_id]
    producer = (
        str(row.get("producer", "")).strip() if isinstance(row, Mapping) else ""
    )
    return f"evidence_calls[{index}]({producer or 'unknown'})"


def _live_research(data: Mapping[str, Any]) -> list | None:
    research = data.get("research")
    return research if isinstance(research, list) else None


def _drop_research_call(
    data: Mapping[str, Any], research_index: int | None, call_index: int | None,
) -> str | None:
    research = _live_research(data)
    if research is None or research_index is None:
        return None
    if not 0 <= research_index < len(research):
        return None
    row = research[research_index]
    if not isinstance(row, Mapping):
        return None
    if _drop_list_item(row.get("tool_calls"), call_index):
        return f"research[{research_index}].tool_calls[{call_index}]"
    return None


def _quarantine_research_tool_provenance(
    data: Mapping[str, Any], parts: list[str],
) -> str | None:
    # tool_provenance_invalid:<research_index>:<call_index>:<problem>. The
    # call is dropped, never kept warned-only: persist_tool_provenance would
    # otherwise fail on its malformed provenance after the receipt.
    return _drop_research_call(
        data,
        _as_int(parts[1] if len(parts) > 1 else None),
        _as_int(parts[2] if len(parts) > 2 else None),
    )


def _quarantine_research_call_by_label(
    data: Mapping[str, Any], parts: list[str],
) -> str | None:
    # tool_call_*:<label>:<call_index> where label is the row's question (or
    # its index when it has none) and may itself contain ':'.
    if len(parts) < 3:
        return None
    label = ":".join(parts[1:-1])
    call_index = _as_int(parts[-1])
    for index, row in enumerate(_live_research(data) or ()):
        if isinstance(row, Mapping) and str(row.get("question", index)) == label:
            return _drop_research_call(data, index, call_index)
    return None


def _quarantine_research_row(
    data: Mapping[str, Any], parts: list[str],
) -> str | None:
    # Never the last live row: an empty research list has nothing left to
    # report, and a single malformed row is harmless to keep (warned).
    index = _as_int(parts[1] if len(parts) > 1 else None)
    research = _live_research(data)
    if research is None or _live_count(research) <= 1:
        return None
    if _drop_list_item(research, index):
        return f"research[{index}]"
    return None


def _quarantine_tool_call_id_conflict(
    data: Mapping[str, Any], parts: list[str],
) -> str | None:
    # tool_call_id_conflict:<id> on non-account calls only (account ids stay
    # strict): drop every research/scout copy and non-account evidence row
    # carrying the reused id -- which copy is genuine cannot be told.
    call_id = ":".join(parts[1:])
    dropped = []
    for r_index, row in enumerate(_live_research(data) or ()):
        calls = row.get("tool_calls") if isinstance(row, Mapping) else None
        for c_index, call in enumerate(calls or ()):
            if (
                isinstance(call, Mapping)
                and str(call.get("tool_call_id", "")).strip() == call_id
                and _drop_list_item(calls, c_index)
            ):
                dropped.append(f"research[{r_index}].tool_calls[{c_index}]")
    report = _market_scout_report(data)
    calls = report.get("tool_calls") if isinstance(report, dict) else None
    for c_index, call in enumerate(calls or ()):
        if (
            isinstance(call, Mapping)
            and str(call.get("tool_call_id", "")).strip() == call_id
            and _drop_list_item(calls, c_index)
        ):
            dropped.append(f"market_scout_report.tool_calls[{c_index}]")
    for e_index, row in enumerate(data.get("evidence_calls") or ()):
        call = row.get("call") if isinstance(row, Mapping) else None
        if (
            isinstance(call, Mapping)
            and str(call.get("tool_call_id", "")).strip() == call_id
        ):
            pointer = _quarantine_evidence_row(data, ["", str(e_index)])
            if pointer:
                dropped.append(pointer)
    return "+".join(dropped) or None


_STAGE_OUTPUT_DEFAULTS: dict[str, Callable[[], Any]] = {
    "observations": list,
    "blockers": list,
    "next_actions": list,
    "evidence_status": lambda: "unknown",
    "confidence": lambda: None,
}


def _stage_output(data: Mapping[str, Any], stage_id: str) -> dict | None:
    stage = _stage(data, stage_id)
    output = stage.get("output") if isinstance(stage, dict) else None
    return output if isinstance(output, dict) else None


def _quarantine_stage_output_missing(
    data: Mapping[str, Any], parts: list[str],
) -> str | None:
    # cognitive_stage_output_missing:<stage_id>:<field|field>
    if len(parts) < 3:
        return None
    output = _stage_output(data, parts[1])
    if output is None:
        return None
    filled = []
    for name in parts[2].split("|"):
        factory = _STAGE_OUTPUT_DEFAULTS.get(name)
        if factory is not None and name not in output:
            output[name] = factory()
            filled.append(name)
    if not filled:
        return None
    return f"defaulted:{parts[1]}.output." + "+".join(filled)


def _quarantine_stage_output_not_list(
    data: Mapping[str, Any], parts: list[str],
) -> str | None:
    # cognitive_stage_output_not_list:<field>:<stage_id>
    if len(parts) < 3:
        return None
    output = _stage_output(data, parts[2])
    if output is None or parts[1] not in _STAGE_OUTPUT_DEFAULTS:
        return None
    output[parts[1]] = []
    return f"defaulted:{parts[2]}.output.{parts[1]}=[]"


def _quarantine_stage_output_field(name: str, default: Any):
    def _handler(data: Mapping[str, Any], parts: list[str]) -> str | None:
        output = _stage_output(data, parts[1]) if len(parts) > 1 else None
        if output is None:
            return None
        output[name] = deepcopy(default)
        return f"defaulted:{parts[1]}.output.{name}={default!r}"
    return _handler


def _quarantine_top_level_field(field_name: str | None = None):
    """Remove a whole optional top-level section (or the key the code names
    in ``parts[1]`` when ``field_name`` is None)."""
    def _handler(data: Mapping[str, Any], parts: list[str]) -> str | None:
        key = field_name or (parts[1] if len(parts) > 1 else "")
        if isinstance(data, dict) and key and key in data:
            del data[key]
            return key
        return None
    return _handler


def _quarantine_lesson(data: Mapping[str, Any], parts: list[str]) -> str | None:
    index = _as_int(parts[-1]) if len(parts) > 1 else None
    if index is not None and _drop_list_item(data.get("lessons"), index):
        return f"lessons[{index}]"
    return _quarantine_top_level_field("lessons")(data, parts)


def _strings(value: Any) -> set[str]:
    if isinstance(value, str):
        return {value}
    if isinstance(value, Mapping):
        value = list(value.values())
    if isinstance(value, (list, tuple)):
        return set().union(*(_strings(item) for item in value))
    return set()


def _quarantine_outcome_lesson(
    data: Mapping[str, Any], parts: list[str],
) -> str | None:
    """lesson_{cause,preventable,reviews}_invalid:{index} (#416 Phase 5).

    Drops that one lesson, so the outcome it meant to review stays due and
    is asked for again. A learning disposition citing ``lesson:<id>`` is
    strict, and dropping the cited lesson would turn this warning into a
    dangling-artifact refusal, so in that case only the outcome-review
    fields are stripped and it persists as an ordinary lesson.
    """
    from .lessons import OUTCOME_LESSON_FIELDS

    index = _as_int(parts[-1]) if len(parts) > 1 else None
    lessons = data.get("lessons")
    if (
        index is None or not isinstance(lessons, list)
        or not (0 <= index < len(lessons))
    ):
        return None
    row = lessons[index]
    if isinstance(row, _Dropped):
        return f"lessons[{index}]"
    if not isinstance(row, dict):
        return None
    lesson_id = str(row.get("lesson_id") or "").strip()
    if lesson_id and f"lesson:{lesson_id}" in _strings(
        data.get("learning_stage_dispositions")
    ):
        for name in OUTCOME_LESSON_FIELDS:
            row.pop(name, None)
        return f"lessons[{index}].outcome_review_fields"
    _drop_list_item(lessons, index)
    return f"lessons[{index}]"


def _quarantine_memory_distillation(
    data: Mapping[str, Any], parts: list[str],
) -> str | None:
    # A learning disposition citing memory-distillation:<id> is strict
    # (finalization); dropping the cited distillation would turn this
    # warning into an unresolved-artifact refusal. Warn only in that case.
    distillation = data.get("memory_distillation")
    if not isinstance(data, dict) or "memory_distillation" not in data:
        return None
    distillation_id = (
        str(distillation.get("distillation_id", "")).strip()
        if isinstance(distillation, Mapping) else ""
    )
    if distillation_id and f"memory-distillation:{distillation_id}" in repr(
        data.get("learning_stage_dispositions")
    ):
        return None
    del data["memory_distillation"]
    return "memory_distillation"


_OPPORTUNITY_UPDATE_HANDLER = _quarantine_list_field("opportunity_updates")

# ---------------------------------------------------------------------------
# research_state: quarantine one row instead of the whole opportunity update
# ---------------------------------------------------------------------------

# Row-level research_state quarantine and its shape normalization are a
# behavior change to admitted data, not just a classification change: every
# pass re-admits every historical, not-yet-finalized input to verify its
# already-persisted records still match (idempotency), so this cannot
# apply to a cycle whose effective as_of predates the change without
# recomputing a different payload for already-committed history and
# tripping *_payload_mismatch across the whole backlog (#416 regression
# found in production-history replay). Same cutover-gate shape as
# ``opportunity_ledger.RESEARCH_STATE_EFFECTIVE_AT``.
RESEARCH_STATE_ROW_QUARANTINE_EFFECTIVE_AT = "2026-10-26T00:00:00Z"

_RESEARCH_STATE_SECTIONS = (
    "missing_information", "uncertainties", "review_triggers",
)


def _opportunity_text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _effective_after(data: Mapping[str, Any], cutover: str) -> bool:
    """True only when the cycle's effective as_of parses, is tz-aware and is
    strictly after ``cutover``; a missing/unparseable as_of stays on the
    pre-cutover side."""
    from .timestamps import effective_as_of, parse_iso_timestamp

    observed = parse_iso_timestamp(effective_as_of(data))
    effective = parse_iso_timestamp(cutover)
    return (
        observed is not None and observed.tzinfo is not None
        and effective is not None and effective.tzinfo is not None
        and observed > effective
    )


def _row_level_research_state_quarantine_applies(
    data: Mapping[str, Any],
) -> bool:
    return _effective_after(data, RESEARCH_STATE_ROW_QUARANTINE_EFFECTIVE_AT)


def _quarantine_opportunity_research_state(
    data: Mapping[str, Any], parts: list[str],
) -> str | None:
    """opportunity_research_state_invalid:{index}:{section}:{row}:{reason}
    drops just that one missing_information/uncertainties/review_triggers
    row so the rest of the opportunity update -- and its other research
    rows -- survive, instead of the whole update (#416). A row-level
    reason always carries an integer row index in that position; every
    other shape this code reports (the research_state object itself
    missing/malformed, a section over MAX_RESEARCH_STATE_ITEMS, or a
    cross-row consistency problem -- no_open_item/no_active_item/removed/
    changed/reopened) cannot be fixed by dropping one row and falls back
    to the previous whole-update drop. Dropping the row the stale
    next_question_id pointed at is repaired by retargeting it to another
    still-open missing-information row rather than leaving it dangling
    into a new, unfixable error next pass. Gated to cycles effective
    after RESEARCH_STATE_ROW_QUARANTINE_EFFECTIVE_AT; a pre-cutover cycle
    gets the previous whole-update drop unchanged.
    """
    if not _row_level_research_state_quarantine_applies(data):
        return _OPPORTUNITY_UPDATE_HANDLER(data, parts)
    index = _as_int(parts[1] if len(parts) > 1 else None)
    rows = data.get("opportunity_updates")
    if not isinstance(rows, list) or index is None or not (
        0 <= index < len(rows)
    ):
        return None
    row = rows[index]
    if not isinstance(row, dict):
        return None
    research_state = row.get("research_state")
    detail = parts[2] if len(parts) > 2 else None
    if detail in _RESEARCH_STATE_SECTIONS and isinstance(research_state, dict):
        row_index = _as_int(parts[3] if len(parts) > 3 else None)
        if row_index is not None and _drop_list_item(
            research_state.get(detail), row_index,
        ):
            _retarget_next_question_id(research_state)
            return (
                f"opportunity_updates[{index}].research_state."
                f"{detail}[{row_index}]"
            )
    elif detail == "next_question_id" and isinstance(research_state, dict):
        if _retarget_next_question_id(research_state):
            return (
                f"opportunity_updates[{index}].research_state."
                f"next_question_id={research_state.get('next_question_id')}"
            )
    return _OPPORTUNITY_UPDATE_HANDLER(data, parts)


def _retarget_next_question_id(research_state: dict[str, Any]) -> bool:
    """Point next_question_id at a remaining open missing-information row
    when the one it named is gone or no longer open. Leaves it untouched
    when it already names an open row, and clears it to None (same as any
    other opportunity with nothing left to ask) when none remain -- the
    unresolvable no_open_item/next_question_id errors that follow are then
    the correct, honest refusal path for the whole-update fallback."""
    missing = research_state.get("missing_information")
    if not isinstance(missing, list):
        return False
    open_ids = [
        _opportunity_text(item.get("id"))
        for item in missing
        if isinstance(item, Mapping)
        and _opportunity_text(item.get("status")).lower() == "open"
        and _opportunity_text(item.get("id"))
    ]
    current = research_state.get("next_question_id")
    if current in open_ids:
        return False
    research_state["next_question_id"] = open_ids[0] if open_ids else None
    return True


# ---------------------------------------------------------------------------
# research_state: fix unambiguous shape errors before validation ever runs
# ---------------------------------------------------------------------------

_RESEARCH_STATE_SECTION_TEXT_FIELDS: dict[str, tuple[str, ...]] = {
    "missing_information": ("question", "why_it_matters"),
    "uncertainties": ("description",),
    "review_triggers": ("condition",),
}
# Known synonyms the host sometimes supplies instead of the canonical
# value. Each mapping is unambiguous (one clear canonical meaning) --
# nothing is guessed when a word could plausibly mean either status.
_RESEARCH_ITEM_STATUS_SYNONYMS: dict[str, str] = {
    "answered": "resolved",
    "closed": "resolved",
    "unresolved": "open",
}
_REVIEW_TRIGGER_STATUS_SYNONYMS: dict[str, str] = {
    "inactive": "retired",
    "triggered": "active",
}


def _normalize_research_state_row(
    row: Any, *, text_fields: tuple[str, ...], synonyms: Mapping[str, str],
) -> None:
    if not isinstance(row, dict):
        return
    expected = {"id", *text_fields, "status"}
    # An extra key alongside every required one cannot change what the row
    # means, only trip the exact-fields check; drop it. A row MISSING a
    # required field is left alone -- that content cannot be invented, and
    # the row-level quarantine above is what handles it.
    if expected.issubset(row):
        for key in list(row):
            if key not in expected:
                del row[key]
    status = row.get("status")
    if isinstance(status, str):
        canonical = synonyms.get(status.strip().lower())
        if canonical is not None:
            row["status"] = canonical


def normalize_opportunity_research_state_shape(
    data: Mapping[str, Any],
) -> dict[str, Any]:
    """Fix unambiguous research_state row shape errors before validation.

    Strips an extra/unexpected key from a missing_information/
    uncertainties/review_triggers row that already carries every required
    field, and maps known status synonyms (``answered`` -> ``resolved``,
    etc.) to their canonical value. Never invents a missing field -- an
    absent ``why_it_matters`` is left for the quarantine handler, which
    drops the row (or, on a new idea after
    ``admission_repair_cutover.ADMISSION_REPAIR_EFFECTIVE_AT``, fills it
    from the row's question with a recorded ``repaired:`` action).
    Gated to cycles effective after
    ``RESEARCH_STATE_ROW_QUARANTINE_EFFECTIVE_AT``: a pre-cutover cycle's
    data is returned unchanged in value (still a deep copy, never the
    input object) so re-admitting historical input recomputes the exact
    payload it always has. Returns a new dict; ``data`` is never mutated.
    """
    mutated = deepcopy(dict(data))
    if not _row_level_research_state_quarantine_applies(mutated):
        return mutated
    rows = mutated.get("opportunity_updates")
    if not isinstance(rows, list):
        return mutated
    repair_applies = admission_repair_applies(mutated)
    for row in rows:
        if not isinstance(row, dict):
            continue
        research_state = row.get("research_state")
        if not isinstance(research_state, dict):
            continue
        for section, text_fields in _RESEARCH_STATE_SECTION_TEXT_FIELDS.items():
            section_rows = research_state.get(section)
            if not isinstance(section_rows, list):
                continue
            synonyms = (
                _REVIEW_TRIGGER_STATUS_SYNONYMS if section == "review_triggers"
                else _RESEARCH_ITEM_STATUS_SYNONYMS
            )
            if repair_applies:
                # runtime/admission_repair_cutover.py: a revisit result
                # word used as a row status.
                synonyms = {**synonyms, **research_status_synonyms(section)}
            for item in section_rows:
                _normalize_research_state_row(
                    item, text_fields=text_fields, synonyms=synonyms,
                )
    return mutated


# ---------------------------------------------------------------------------
# host_work.evidence: drop a dangling ref instead of refusing the run
# ---------------------------------------------------------------------------

# host_work_* codes are strict core (STRICT_PREFIXES), so before this cutover
# one dangling ``finding:<id>`` in host_work.evidence refused the whole
# focused run (#416: cycle-20261026T215827Z-syn12 cited a finding
# id its candidate did not carry). After it, only host_work_evidence_invalid
# becomes QUALITY, and only while at least one evidence ref still resolves
# once every invalid one is dropped; with none left the run still refuses.
# Same cutover-gate shape and rationale as
# RESEARCH_STATE_ROW_QUARANTINE_EFFECTIVE_AT: every pass re-admits historical
# not-yet-finalized inputs, so a pre-cutover cycle must keep refusing exactly
# as it always has.
HOST_WORK_DANGLING_EVIDENCE_EFFECTIVE_AT = "2026-10-28T00:00:00Z"


def _host_work_evidence_droppable(data: Mapping[str, Any] | None) -> bool:
    if data is None or not _effective_after(
        data, HOST_WORK_DANGLING_EVIDENCE_EFFECTIVE_AT,
    ):
        return False
    from .host_work import evidence_ref_validity

    return any(evidence_ref_validity(data))


def _quarantine_host_work_evidence(
    data: Mapping[str, Any], parts: list[str],
) -> str | None:
    """host_work_evidence_invalid:{index} drops that one evidence ref.

    Re-checks the gate, that the named ref is actually invalid and that a
    valid ref survives, so replaying a recorded action against already
    cleaned data (run_one's finalization recovery) drops nothing.
    """
    if not _host_work_evidence_droppable(data):
        return None
    from .host_work import evidence_ref_validity

    index = _as_int(parts[1] if len(parts) > 1 else None)
    host_work = data.get("host_work")
    evidence = host_work.get("evidence") if isinstance(host_work, dict) else None
    validity = evidence_ref_validity(data)
    if (
        index is None
        or not (0 <= index < len(validity))
        or validity[index]
        or not isinstance(evidence, list)
    ):
        return None
    if _drop_list_item(evidence, index):
        return f"host_work.evidence[{index}]"
    return None


QuarantineHandler = Callable[[Mapping[str, Any], list[str]], "str | None"]


def _repair_or(repair, fallback: QuarantineHandler) -> QuarantineHandler:
    """runtime/admission_repair_cutover.py: after its cutover, repair the
    row the error names (action ``repaired:...``) instead of dropping it.
    A row the repair already fixed (a recorded action replayed on the
    repaired canonical) is left alone, never dropped. Before the cutover,
    and when there is nothing to repair from, ``fallback`` runs unchanged.
    """
    def _handler(data: Mapping[str, Any], parts: list[str]) -> str | None:
        if admission_repair_applies(data):
            outcome, label = repair(data, parts)
            if outcome == _REPAIRED:
                return label
            if outcome != _REPAIR_DROP:
                return None
        return fallback(data, parts)
    return _handler


_FORECAST_SECTION_HANDLER = _quarantine_top_level_field("forecast_registrations")

QUARANTINE_HANDLERS: dict[str, QuarantineHandler] = {
    "opportunity_revisit_invalid": _OPPORTUNITY_UPDATE_HANDLER,
    "opportunity_revisit_repeated_no_information": _OPPORTUNITY_UPDATE_HANDLER,
    "opportunity_revisit_evidence_invalid": _OPPORTUNITY_UPDATE_HANDLER,
    "opportunity_state_mismatch": _repair_or(
        repair_opportunity_from_state, _OPPORTUNITY_UPDATE_HANDLER,
    ),
    "opportunity_transition_invalid": _OPPORTUNITY_UPDATE_HANDLER,
    "opportunity_evidence_invalid": _OPPORTUNITY_UPDATE_HANDLER,
    "opportunity_research_state_invalid": _repair_or(
        repair_missing_why_it_matters, _quarantine_opportunity_research_state,
    ),
    "opportunity_update_field_required": _repair_or(
        repair_opportunity_thesis, _OPPORTUNITY_UPDATE_HANDLER,
    ),
    "opportunity_identity_changed": _OPPORTUNITY_UPDATE_HANDLER,
    "opportunity_event_id_reused": _OPPORTUNITY_UPDATE_HANDLER,
    "opportunity_event_id_duplicate": _OPPORTUNITY_UPDATE_HANDLER,
    "opportunity_initial_state_invalid": _OPPORTUNITY_UPDATE_HANDLER,
    "opportunity_duplicate_identity": _OPPORTUNITY_UPDATE_HANDLER,
    "opportunity_reopen_invalid": _OPPORTUNITY_UPDATE_HANDLER,
    # runtime/reopen_link_cutover.py: an unmatched link loses only itself.
    "opportunity_reopen_link_unknown": drop_reopen_link,
    # runtime/memory_packets.py: an unknown cited memory id loses only
    # itself; a missing "memory changed" statement is warned on only.
    _MEMORY_UNKNOWN_ID_CODE: lambda data, parts: drop_unknown_citation(
        data, parts, _drop_list_item),
    _MEMORY_IDS_INVALID_CODE: drop_invalid_citations,
    _MEMORY_CHANGE_MISSING_CODE: warn_only,
    "opportunity_agenda_link_invalid": _quarantine_agenda_link_deselect,
    "market_scout_agenda_link_invalid": _quarantine_agenda_link_deselect,
    "adversarial_dispute_invalid": _quarantine_list_field("adversarial_disputes"),
    "adversarial_dispute_duplicate_id": _quarantine_list_field("adversarial_disputes"),
    "adversarial_dispute_opportunity_invalid": _quarantine_list_field("adversarial_disputes"),
    "adversarial_dispute_claims_invalid": _quarantine_list_field("adversarial_disputes"),
    "adversarial_dispute_evidence_invalid": _quarantine_list_field("adversarial_disputes"),
    "goal_creation_invalid": _quarantine_list_field("goal_observations"),
    # runtime/quarantine_target_cutover.py: multiple_progress / multiple_closes
    # / multiple_updates carry a goal_id, not an index.
    "goal_progress_invalid": _after_target_cutover(
        _first_found(
            _quarantine_list_field_by(
                "goal_observations", "goal_id",
                tag="multiple_progress", mode="progress",
            ),
            _quarantine_list_field("goal_observations"),
        ),
        _quarantine_list_field("goal_observations"),
    ),
    "goal_close_invalid": _after_target_cutover(
        _first_found(
            _quarantine_list_field_by(
                "goal_observations", "goal_id",
                tag="multiple_closes", mode="close",
            ),
            _quarantine_list_field_by(
                "goal_observations", "goal_id",
                tag="multiple_updates", mode="close",
            ),
            _quarantine_list_field("goal_observations"),
        ),
        _quarantine_list_field("goal_observations"),
    ),
    "goal_mode_invalid": _quarantine_list_field("goal_observations"),
    "worker_research_disposition_invalid": _quarantine_list_field("worker_research_dispositions"),
    # runtime/quarantine_target_cutover.py: these carry a worker_record_id
    # (unexpected, duplicate) or a JSON pointer (authority), not an index.
    "worker_research_disposition_unexpected": _after_target_cutover(
        _quarantine_list_field_by(
            "worker_research_dispositions", "worker_record_id",
        ),
        _quarantine_list_field("worker_research_dispositions"),
    ),
    "worker_research_disposition_duplicate": _after_target_cutover(
        _quarantine_list_field_by(
            "worker_research_dispositions", "worker_record_id",
        ),
        _not_located,
    ),
    "worker_research_record_authority_forbidden": _after_target_cutover(
        _quarantine_worker_authority_ref,
        _quarantine_list_field("worker_research_dispositions"),
    ),
    # Protocol v2 slice 1: one unusable worker_leads_used id is dropped on
    # its own; a non-list value is dropped whole. Neither ever refuses.
    "worker_leads_used_invalid": _quarantine_list_field("worker_leads_used"),
    "worker_leads_used_must_be_a_list": _quarantine_top_level_field("worker_leads_used"),
    "forecast_assessment_invalid": _quarantine_decision_field("forecast_assessment"),
    "decision_change_condition_evidence_invalid": _quarantine_decision_change_condition,
    "decision_change_condition_review_unknown_condition": _quarantine_decision_change_condition_review,
    "research_allocation_candidate_invalid": _quarantine_research_agenda_candidate_by_index,
    "research_allocation_variance_invalid": _quarantine_research_agenda_field("allocation_variance"),
    # research_allocation_plan_invalid intentionally has no handler:
    # allocation_plan is REQUIRED whenever require_full_schema is set
    # (validate_research_allocation's own "required" branch), so dropping a
    # malformed plan just swaps it for research_allocation_required (an
    # INTEGRITY code) instead of clearing anything -- warned as-is instead.
    "research_binding_invalid": _quarantine_research_binding,
    # research_agenda_invalid intentionally has no handler: its pointers sit
    # inside the REQUIRED research_director stage output (drivers/candidates
    # shared by binding, allocation, and both agenda-link validators).
    # Removing a candidate there risks orphaning those cross-references
    # into new cascading errors for no safety gain -- warned as-is instead.
    "market_scout_candidate_invalid": _quarantine_market_scout_candidate,
    "market_scout_candidate_evidence_invalid": _quarantine_market_scout_candidate,
    "market_scout_candidate_rediscovery_invalid": _quarantine_market_scout_candidate,
    "market_scout_tool_provenance_invalid": _quarantine_market_scout_tool_call,
}
for _decision_repetition_base in (
    "decision_repetition_review_field_required",
    "decision_repetition_review_not_object",
    "decision_repetition_review_unexpected",
    "decision_repetition_review_fields",
    "decision_repetition_prior_cycle_mismatch",
    "decision_repetition_disposition_invalid",
    "decision_repetition_evidence_delta_not_list",
    "decision_repetition_evidence_delta_required",
    "decision_repetition_evidence_ref_invalid",
    "decision_repetition_unresolved_question_ids_not_list",
    "decision_repetition_unresolved_question_ids_required",
    "decision_repetition_unresolved_question_id_unknown",
    "decision_repetition_rationale_required",
):
    QUARANTINE_HANDLERS[_decision_repetition_base] = (
        _quarantine_decision_field("repetition_review")
    )
# decision_repetition_finalized_receipt_missing / latest_receipt_unusable /
# latest_status_missing / latest_status_invalid describe PRIOR journal
# state, not anything in this cycle's input -- nothing to drop, warned only.


def _sync_decision_stage_field(field_name: str):
    """Make the decision stage carry exactly the top-level decision's copy
    (or none, when the decision has none, e.g. after it was quarantined)."""
    def _handler(data: Mapping[str, Any], parts: list[str]) -> str | None:
        decision = data.get("decision")
        stage = _stage(data, "decision")
        output = stage.get("output") if isinstance(stage, dict) else None
        if not isinstance(decision, dict) or not isinstance(output, dict):
            return None
        if field_name in decision:
            output[field_name] = deepcopy(decision[field_name])
        else:
            output.pop(field_name, None)
        return f"synced:decision_stage.output.{field_name}"
    return _handler


QUARANTINE_HANDLERS["decision_stage_repetition_review_mismatch"] = (
    _sync_decision_stage_field("repetition_review")
)
QUARANTINE_HANDLERS["decision_stage_forecast_assessment_mismatch"] = (
    _sync_decision_stage_field("forecast_assessment")
)


# Only reached for non-account rows (market_sessions, invalid producers):
# account evidence_call_invalid codes stay INTEGRITY and refuse first.
QUARANTINE_HANDLERS["evidence_call_invalid"] = _quarantine_evidence_row
# runtime/held_quantity_cutover.py: replace the held quantity in place.
QUARANTINE_HANDLERS["held_quantity_text"] = _quarantine_held_quantity
QUARANTINE_HANDLERS["host_work_evidence_invalid"] = _quarantine_host_work_evidence
QUARANTINE_HANDLERS["tool_provenance_invalid"] = _quarantine_research_tool_provenance
QUARANTINE_HANDLERS["tool_call_id_conflict"] = _quarantine_tool_call_id_conflict
QUARANTINE_HANDLERS["tool_call_not_an_object"] = _quarantine_research_call_by_label
QUARANTINE_HANDLERS["tool_call_without_tool"] = _quarantine_research_call_by_label
QUARANTINE_HANDLERS["tool_call_without_result"] = _quarantine_research_call_by_label
QUARANTINE_HANDLERS["research_entry_not_an_object"] = _quarantine_research_row
QUARANTINE_HANDLERS["market_scout_tool_call_invalid"] = _quarantine_market_scout_tool_call
QUARANTINE_HANDLERS["cognitive_stage_output_missing"] = _quarantine_stage_output_missing
QUARANTINE_HANDLERS["cognitive_stage_output_not_list"] = _quarantine_stage_output_not_list
QUARANTINE_HANDLERS["cognitive_stage_evidence_status_invalid"] = (
    _quarantine_stage_output_field("evidence_status", "unknown")
)
QUARANTINE_HANDLERS["cognitive_stage_confidence_invalid"] = (
    _quarantine_stage_output_field("confidence", None)
)
QUARANTINE_HANDLERS["mechanical_input_invalid"] = _quarantine_top_level_field()
QUARANTINE_HANDLERS["tool_manifest_lookalike_key_unsupported"] = (
    _quarantine_top_level_field()
)
QUARANTINE_HANDLERS["forecast_outcome_lookalike_key_unsupported"] = (
    _quarantine_top_level_field()
)
# #416 Phase 2a: only the forecast row whose sec_xbrl resolution contract is
# invalid is dropped (never its siblings), and a host forecast_outcomes row
# for a resolver-owned forecast is dropped alone so the host's other
# measurements still persist. The receipt's admission_quarantine keeps the
# dropped host row's code as the dispute note; it is never scored.
QUARANTINE_HANDLERS["forecast_resolution_invalid"] = _quarantine_list_field(
    "forecast_registrations"
)
QUARANTINE_HANDLERS["forecast_outcome_resolver_owned"] = (
    _quarantine_list_field("forecast_outcomes")
)
# runtime/admission_repair_cutover.py: ledger-derived keys a host copied
# from FEEDBACK are removed after the cutover; anything else still drops
# the section exactly like the "forecast_" family handler.
QUARANTINE_HANDLERS["forecast_metric_invalid"] = _repair_or(
    repair_forecast_derived_keys, _FORECAST_SECTION_HANDLER,
)
QUARANTINE_HANDLERS["forecast_expectation_invalid"] = _repair_or(
    repair_forecast_derived_keys, _FORECAST_SECTION_HANDLER,
)
QUARANTINE_HANDLERS["lesson_cause_invalid"] = _quarantine_outcome_lesson
QUARANTINE_HANDLERS["lesson_preventable_invalid"] = _quarantine_outcome_lesson
QUARANTINE_HANDLERS["lesson_reviews_invalid"] = _quarantine_outcome_lesson
QUARANTINE_HANDLERS["tool_manifest_lookalike_contract_preview"] = (
    _quarantine_top_level_field()
)


def _keep_row_scored_as_miss(
    _data: Mapping[str, Any], _parts: list[str],
) -> str | None:
    # N10 (runtime/miss_scoring_cutover.py): the row stays and persistence
    # scores it as a miss, so there is nothing to drop. Mapped exactly so
    # the "forecast_" family handler never removes the registrations.
    return None


QUARANTINE_HANDLERS["goal_invalidation_after_deadline"] = (
    _keep_row_scored_as_miss
)
QUARANTINE_HANDLERS["forecast_adverse_invalidation_declined"] = (
    _keep_row_scored_as_miss
)
_UNRESOLVABLE_REGISTRATION = _quarantine_list_field("forecast_registrations")


def _refuse_unresolvable_source(
    data: Mapping[str, Any], parts: list[str],
) -> str | None:
    # runtime/forecast_sources.py: kept with the warning until revision
    # forecast_source_invalid is active for the cycle, then refused (the
    # registration only). Mapped exactly so the "forecast_" family handler
    # never removes every registration.
    if not source_invalid_applies(data):
        return None
    return _UNRESOLVABLE_REGISTRATION(data, parts)


QUARANTINE_HANDLERS[_UNRESOLVABLE_SOURCE_CODE] = _refuse_unresolvable_source
QUARANTINE_HANDLERS[_SOURCE_INVALID_ROW_CODE] = _quarantine_list_field(
    "forecast_outcomes")
for _put_cash_coverage_base in sorted(_PUT_CASH_COVERAGE_FLAG_CODES):
    QUARANTINE_HANDLERS[_put_cash_coverage_base] = keep_flagged_instruction


def _quarantine_instruction_run_stage_plan(
    data: Mapping[str, Any], _parts: list[str],
) -> str | None:
    # instruction_run_leniency: drop host-inserted stages and rebuild the
    # core dependencies from CORE_STAGE_GRAPH. Gated and idempotent: the
    # first plan code of a pass rebuilds, later ones find it canonical.
    return rebuild_stage_plan(data)


def _quarantine_instruction_run_limit_price(
    data: Mapping[str, Any], _parts: list[str],
) -> str | None:
    return normalize_roll_credit_limit_price(data)


def _quarantine_lifecycle_update(
    data: Mapping[str, Any], parts: list[str],
) -> str | None:
    # instruction_evidence_cutover (L12): map a card-word or absent
    # from_state once and list producer-keyed evidence; a no-change row, or
    # one still invalid on the next pass, is dropped. Every other lifecycle
    # code reaches here only for a no-change row.
    repair = {
        _LIFECYCLE_UPDATE_INVALID_CODE: repair_lifecycle_update,
        _LIFECYCLE_EVIDENCE_REQUIRED_CODE: repair_lifecycle_evidence,
    }.get(parts[0])
    repaired = repair(data, parts) if repair is not None else None
    if repaired is not None:
        return repaired
    index = _as_int(parts[1] if len(parts) > 1 else None)
    if _drop_list_item(data.get("instruction_lifecycle_updates"), index):
        return f"instruction_lifecycle_updates[{index}]"
    return None


for _lifecycle_base in sorted(_LIFECYCLE_ROW_CODES):
    QUARANTINE_HANDLERS[_lifecycle_base] = _quarantine_lifecycle_update


def _drop_unbound_lifecycle_update(
    data: Mapping[str, Any], parts: list[str],
) -> str | None:
    # instruction_binding_cutover (L22): the unproven row alone is dropped.
    index = _as_int(parts[1] if len(parts) > 1 else None)
    if _drop_list_item(data.get("instruction_lifecycle_updates"), index):
        return f"instruction_lifecycle_updates[{index}]"
    return None


for _binding_base in sorted(_LIFECYCLE_BINDING_CODES):
    QUARANTINE_HANDLERS[_binding_base] = _drop_unbound_lifecycle_update

QUARANTINE_HANDLERS[_FILL_ALLOCATION_CODE] = (
    lambda data, parts: _drop_unbound_lifecycle_update(data, parts)
    if fill_allocation_applies(data) else None
)

for _stage_plan_base in sorted(_INSTRUCTION_RUN_STAGE_PLAN_CODES):
    QUARANTINE_HANDLERS[_stage_plan_base] = _quarantine_instruction_run_stage_plan
QUARANTINE_HANDLERS[_INSTRUCTION_RUN_LIMIT_PRICE_CODE] = (
    _quarantine_instruction_run_limit_price
)
# runtime/quarantine_target_cutover.py: section-level codes the
# "opportunity_update" prefix routes to the per-row handler, which has no
# index to read; after the cutover the section goes whole.
for _opportunity_section_base in (
    "opportunity_updates_must_be_a_list",
    "opportunity_updates_require_schema_v3",
):
    QUARANTINE_HANDLERS[_opportunity_section_base] = _after_target_cutover(
        _locates_row(_quarantine_top_level_field("opportunity_updates")),
        _OPPORTUNITY_UPDATE_HANDLER,
    )

# Family handlers, consulted when no exact base matches. Order matters: the
# first matching prefix wins. Sections whose persister re-validates and
# raises (forecasts, forecast outcomes, tool probations) are removed whole
# so post-receipt persistence cannot fail on what admission only warned.
PREFIX_QUARANTINE_HANDLERS: tuple[tuple[str, QuarantineHandler], ...] = (
    ("thesis_premise_observation", lambda data, parts:
     _quarantine_premise_observation(data, parts, _drop_list_item)),
    ("decision_change_condition", _quarantine_decision_change_condition),
    ("opportunity_update", _OPPORTUNITY_UPDATE_HANDLER),
    ("forecast_assessment", _quarantine_decision_field("forecast_assessment")),
    ("forecast_outcome", _quarantine_top_level_field("forecast_outcomes")),
    ("forecast_resolution_rule", _quarantine_top_level_field("forecast_outcomes")),
    ("forecast_", _quarantine_top_level_field("forecast_registrations")),
    ("tool_probation", _quarantine_top_level_field("tool_probations")),
    ("lesson", _quarantine_lesson),
    ("memory_", _quarantine_memory_distillation),
    ("market_scout_tool_call", _quarantine_market_scout_tool_call),
    (_BELIEF_UPDATE_PREFIX, lambda data, parts: _quarantine_belief_update(
        data, parts, _drop_list_item)),
    (_THESIS_UPDATE_PREFIX, lambda data, parts: _quarantine_thesis_update(
        data, parts, _drop_list_item)),
)


def _handler_for(base: str) -> QuarantineHandler | None:
    handler = QUARANTINE_HANDLERS.get(base)
    if handler is not None:
        return handler
    for prefix, candidate in PREFIX_QUARANTINE_HANDLERS:
        if base.startswith(prefix):
            return candidate
    return None


def quarantine_target_not_found_notes(
    rows: Sequence[Mapping[str, Any]],
) -> list[str]:
    """Read side (runtime/quarantine_target_cutover.py): one
    ``quarantine_target_not_found:<code>`` per receipt quarantine row whose
    handler locates a row by index or id but dropped nothing. Codes kept on
    purpose (warn-only, scored as a miss, flagged) never appear."""
    notes = set()
    for row in rows:
        if not isinstance(row, Mapping) or row.get("action") != "warned_only":
            continue
        code = str(row.get("code") or error_base(str(row.get("error") or "")))
        handler = _handler_for(code) if code else None
        if getattr(handler, "locates_row", False):
            notes.add(f"{TARGET_NOT_FOUND_NOTE}:{code}")
    return sorted(notes)


def quarantine_quality_errors(
    data: Mapping[str, Any],
    quality_errors: Sequence[str],
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Drop whatever optional row/field each QUALITY error points at.

    Returns a NEW dict (``data`` is never mutated) plus one action record per
    error: ``{"error", "code", "action"}`` where ``action`` is either
    ``"dropped:<pointer>"`` (something was removed/deselected) or
    ``"warned_only"`` (the error is reported but nothing was unsafe to keep,
    or there was nothing left to drop -- e.g. "something is absent" codes).
    """
    mutated = deepcopy(dict(data))
    actions: list[dict[str, str]] = []
    for error in sorted(set(quality_errors)):
        base = error_base(error)
        handler = _handler_for(base)
        pointer = None
        if handler is not None:
            try:
                pointer = handler(mutated, error.split(":"))
            except Exception:
                pointer = None
        actions.append({
            "error": error,
            "code": base,
            "action": (
                pointer if pointer and pointer.startswith("repaired:")
                else f"dropped:{pointer}" if pointer
                else "warned_only"
            ),
        })
    return _sweep_dropped(mutated), actions


# ---------------------------------------------------------------------------
# Fixpoint admission
# ---------------------------------------------------------------------------

def _opportunity_update_retained_summary(
    original: Mapping[str, Any], final: Mapping[str, Any],
) -> dict[str, dict[str, int]]:
    """Intended-vs-retained row counts for the best-effort sections whose
    quarantine this module drops row-by-row rather than whole (#416): the
    host should be able to see, from FEEDBACK alone, that a quarantine
    pass kept 1 of 1 opportunity updates rather than silently losing it.

    Gated the same as the row-level quarantine itself: adding a brand new
    receipt field for a pre-cutover cycle is just as much a payload change
    as the row-drop behavior is when that cycle is re-admitted for the
    idempotency check (#416 regression) -- an empty summary here keeps the
    receipt byte-identical to what historical input already persisted.
    """
    if not _row_level_research_state_quarantine_applies(original):
        return {}
    summary: dict[str, dict[str, int]] = {}
    original_rows = original.get("opportunity_updates")
    if isinstance(original_rows, list) and original_rows:
        final_rows = final.get("opportunity_updates")
        summary["opportunity_updates"] = {
            "intended": len(original_rows),
            "retained": len(final_rows) if isinstance(final_rows, list) else 0,
        }
    return summary


@dataclass
class AdmissionResult:
    """Outcome of ``admit_with_quarantine`` for one host input."""

    data: dict[str, Any]
    persisted_data: dict[str, Any]
    integrity_errors: list[str]
    quality_warnings: list[str]
    evidence_advisories: list[str]
    quarantine_actions: list[dict[str, str]] = field(default_factory=list)
    iterations: int = 0
    retained: dict[str, dict[str, int]] = field(default_factory=dict)

    @property
    def refused(self) -> bool:
        return bool(self.integrity_errors)


def admit_with_quarantine(
    data: Mapping[str, Any],
    persisted_data: Mapping[str, Any],
    *,
    validate: Callable[[Mapping[str, Any]], list[str]],
    max_iterations: int = 10,
) -> AdmissionResult:
    """Validate -> quarantine QUALITY rows -> re-validate, to a fixpoint.

    ``validate`` is a closure over everything `validate_input` (plus any
    extra lineage/retry checks the caller adds) needs except the data value
    itself; only ``data`` changes between iterations.

    ``persisted_data`` is mutated in lockstep with ``data`` using the exact
    same quarantine actions (index-for-index): the hydrated and normalized
    forms of a host input share the same array shapes for every field this
    module touches (only large v4 tool-call result bodies differ, and those
    are never what gets dropped here), so replaying the same drops on both
    keeps them structurally aligned.

    Refuses (``result.refused``) only if an INTEGRITY error remains after
    quarantining everything quarantinable, exactly like the pre-existing
    "refuse on any blocking error" behaviour -- just with QUALITY errors
    removed from the blocking set first.
    """
    current = normalize_opportunity_research_state_shape(data)
    current_persisted = normalize_opportunity_research_state_shape(
        persisted_data,
    )
    actions: list[dict[str, str]] = []
    all_quality: set[str] = set()
    integrity: list[str] = []
    quality: list[str] = []
    advisory: list[str] = []
    iteration = 0
    for iteration in range(1, max_iterations + 1):
        errors = validate(current)
        integrity, quality, advisory = partition_with_quality(current, errors)
        all_quality.update(quality)
        if integrity or not quality:
            break
        current, round_actions = quarantine_quality_errors(current, quality)
        current_persisted, _ = quarantine_quality_errors(
            current_persisted, quality,
        )
        actions.extend(round_actions)
        if not any(a["action"] != "warned_only" for a in round_actions):
            # Nothing left to drop; further iterations would repeat the same
            # errors forever. Stop and report the remainder as warnings.
            break
    # Privacy (#416, 2026-10-30): a diagnostic echoes host text and stored
    # state, and every sink hashes or publishes it (receipts, the canonical
    # file, refusals, FEEDBACK), so admission hands out redacted strings.
    # Quarantine above read the raw codes.
    integrity = redact_diagnostics(integrity)
    advisory = redact_diagnostics(advisory)
    actions = redact_diagnostics(actions)
    return AdmissionResult(
        data=current,
        persisted_data=current_persisted,
        integrity_errors=integrity,
        # Every QUALITY code seen across the whole fixpoint, not just the
        # last pass: a code that quarantine successfully cleared would
        # otherwise vanish from the report the moment it stopped
        # reproducing, and the host would never learn it happened.
        quality_warnings=sorted(set(redact_diagnostics(sorted(all_quality)))),
        evidence_advisories=advisory,
        quarantine_actions=actions,
        iterations=iteration,
        retained=_opportunity_update_retained_summary(data, current),
    )
