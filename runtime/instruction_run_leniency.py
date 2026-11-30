"""Admission leniency for verified instruction runs (effective-dated).

docs/INSTRUCTION_RUNS.md. Every candidate that staged a real IBKR
instruction in the week of 2026-10-27 (qwkroll3, qqyroll4) was refused for
paperwork, so the Mac never recorded the operator's instructions. For a
cycle whose effective ``as_of`` is strictly after
``INSTRUCTION_RUN_LENIENCY_EFFECTIVE_AT``, whose ``decision.status`` is
``recommended`` and whose ``order_instruction_activity`` has a create whose
instruction id a later get in the same candidate lists (a verified IBKR
create), these problems are admission warnings instead of refusals. The
offending section is quarantined or defaulted; no work is invented:

  * research_agenda selection and specialist binding: no selected
    candidate, a non-object agenda, or a selected specialist whose stage
    output is missing or unbound (the last one may now be deselected). The
    cycle then has no specialist stage and ``evidence_arbitration`` depends
    on ``memory_retrieval``, the shape a cycle without specialists has.
  * stage-plan problems from host-inserted extra stages (``cognitive_plan``,
    ``duplicate_cognitive_stage_id``, ``evidence_arbitration_dependencies_
    mismatch``, ``full_cycle_specialist_not_isolated|not_required``): when
    every core stage is present, one row per core stage is kept, every
    other non-specialist row is dropped and the core dependencies are
    rebuilt from the canonical ``CORE_STAGE_GRAPH``. A missing core stage
    still refuses: the Mac never marks a stage completed for the host.
  * market_scout_report problems the row-level best-effort pass cannot fix:
    the whole report is replaced by the empty default.
  * a ROLL decision whose ``instruction.limit_price`` is negative while its
    legs net a credit and the verified create request is the same credit
    combo (a BUY combo at the same negative limit): normalized to the
    absolute net credit.

Never relaxed: strict core (account evidence, market sessions,
schedule_context, decision.status), privacy (credential) refusals, journal
carry-forward, and missing core stage outputs. Flat account evidence rows
the builder cannot map still refuse; the Mac does not guess projections.

Pre-cutover cycles keep today's rules byte for byte: every pass re-admits
history that is not finalized yet, so the gate reads the cycle's own
``as_of``, never the wall clock. The module global is read at call time so
tests can patch it. No runtime imports besides ``timestamps``; the stage
graph is imported lazily because the builder imports this module.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import math
from typing import Any, Mapping

from .cutover_activation import revision_active
from .timestamps import effective_as_of, parse_iso_timestamp

INSTRUCTION_RUN_LENIENCY_EFFECTIVE_AT = "2026-10-29T00:00:00Z"
# Warning prefix for builder-side downgrades and the action label of every
# admission-side repair: ``instruction_run_leniency:<code>|<pointer>``.
LENIENCY_PREFIX = "instruction_run_leniency"
STAGE_PLAN_CODES = frozenset({
    "cognitive_plan",
    "duplicate_cognitive_stage_id",
    "evidence_arbitration_dependencies_mismatch",
    "full_cycle_specialist_not_isolated",
    "full_cycle_specialist_not_required",
})
LIMIT_PRICE_CODE = "recommended_instruction_limit_price_invalid"
LENIENT_ADMISSION_CODES = STAGE_PLAN_CODES | {LIMIT_PRICE_CODE}
SPECIALIST_DEPENDENCIES = ["memory_retrieval"]
# Mirrors run_host_cycle.ORDER_INSTRUCTION_ID_KEYS (not imported: cycle).
_INSTRUCTION_ID_KEYS = (
    "id", "instruction_id", "order_instruction_id", "order_id", "orderId",
)
_BUY_LEG_ACTIONS = frozenset({"BUY", "BUY_TO_CLOSE", "BUY_TO_OPEN"})
_SELL_LEG_ACTIONS = frozenset({"SELL", "SELL_TO_OPEN", "SELL_TO_CLOSE"})


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _after_cutover(observed: datetime | None) -> bool:
    cutover = parse_iso_timestamp(INSTRUCTION_RUN_LENIENCY_EFFECTIVE_AT)
    return (
        observed is not None and observed.tzinfo is not None
        and cutover is not None and cutover.tzinfo is not None
        and observed > cutover
        and revision_active("instruction_run_leniency", observed,
                            INSTRUCTION_RUN_LENIENCY_EFFECTIVE_AT)
    )


def _instruction_id(row: Any) -> str:
    if not isinstance(row, Mapping):
        return ""
    for key in _INSTRUCTION_ID_KEYS:
        value = row.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def _listed_instruction_ids(result: Any) -> set[str]:
    rows = result
    if isinstance(result, Mapping):
        rows = next((
            result[key] for key in ("instructions", "order_instructions")
            if isinstance(result.get(key), list)
        ), None)
    if not isinstance(rows, list):
        return set()
    return {_instruction_id(row) for row in rows} - {""}


def _operation(row: Any) -> str:
    return _text(row.get("operation")).lower() if isinstance(row, Mapping) else ""


def verified_instruction_creates(data: Any) -> dict[str, Mapping[str, Any]]:
    """Create rows (by instruction id) that a later get in the same
    candidate lists. Only these count as a verified IBKR create."""
    activity = data.get("order_instruction_activity") if isinstance(data, Mapping) else None
    if not isinstance(activity, list):
        return {}
    verified: dict[str, Mapping[str, Any]] = {}
    for index, row in enumerate(activity):
        if _operation(row) != "create":
            continue
        created = _text(str(row.get("instruction_id") or "")) or _instruction_id(
            row.get("result")
        )
        if created and created not in verified and any(
            _operation(later) == "get"
            and created in _listed_instruction_ids(later.get("result"))
            for later in activity[index + 1:]
        ):
            verified[created] = row
    return verified


def instruction_run_leniency_applies(data: Any) -> bool:
    """True for a post-cutover recommended cycle with a verified create.

    A missing or unparseable as_of stays on the pre-cutover side.
    """
    if not isinstance(data, Mapping):
        return False
    value = effective_as_of(data)
    if not _after_cutover(parse_iso_timestamp(value) if isinstance(value, str) else None):
        return False
    decision = data.get("decision")
    if not isinstance(decision, Mapping):
        return False
    if str(decision.get("status", "")).strip().lower() != "recommended":
        return False
    return bool(verified_instruction_creates(data))


def leniency_warning(code: str, pointer: str) -> str:
    return f"{LENIENCY_PREFIX}:{code}|{pointer}"


def leniency_action(description: str) -> str:
    return f"{LENIENCY_PREFIX}:{description}"


# ---------------------------------------------------------------------------
# Stage plan: drop host-inserted stages, rebuild the core dependencies
# ---------------------------------------------------------------------------

def _is_specialist_row(row: Mapping[str, Any]) -> bool:
    return (
        row.get("required") is True
        and row.get("depends_on") == SPECIALIST_DEPENDENCIES
    )


def rebuilt_stage_plan(rows: Any) -> tuple[list[Any], list[str]] | None:
    """The canonical plan for ``rows`` and the labels of the dropped rows.

    ``None`` when the plan cannot be rebuilt without inventing a stage:
    a core stage is missing, or a row is not an object with a stage_id
    (those stay refusals of their own).
    """
    from .semantic_candidate import CORE_STAGE_GRAPH

    if not isinstance(rows, list) or not all(
        isinstance(row, Mapping) and _text(row.get("stage_id")) for row in rows
    ):
        return None
    core_ids = {stage_id for stage_id, _phase, _deps in CORE_STAGE_GRAPH}
    kept_core: dict[str, int] = {}
    for stage_id, phase, _deps in CORE_STAGE_GRAPH:
        matches = [
            index for index, row in enumerate(rows)
            if _text(row.get("stage_id")) == stage_id
        ]
        if not matches:
            return None
        kept_core[stage_id] = next(
            (index for index in matches if rows[index].get("phase") == phase),
            matches[0],
        )
    specialists: list[int] = []
    seen: set[str] = set()
    dropped: list[str] = []
    kept = set(kept_core.values())
    for index, row in enumerate(rows):
        if index in kept:
            continue
        stage_id = _text(row.get("stage_id"))
        if stage_id not in core_ids and stage_id not in seen and _is_specialist_row(row):
            specialists.append(index)
            seen.add(stage_id)
            continue
        dropped.append(f"cognitive_stages[{index}]({stage_id})")
    plan: list[Any] = []
    for stage_id, _phase, dependencies in CORE_STAGE_GRAPH:
        row = deepcopy(dict(rows[kept_core[stage_id]]))
        if stage_id == "evidence_arbitration":
            dependencies = tuple(
                _text(rows[index].get("stage_id")) for index in specialists
            ) or tuple(SPECIALIST_DEPENDENCIES)
        row["depends_on"] = list(dependencies)
        plan.append(row)
        if stage_id == "memory_retrieval":
            plan.extend(deepcopy(dict(rows[index])) for index in specialists)
    return plan, dropped


def rebuild_stage_plan(data: Any) -> str | None:
    """Replace ``data["cognitive_stages"]`` with its rebuilt plan.

    Returns the action label, or ``None`` when the leniency does not apply
    or the plan cannot be rebuilt. A plan that is already canonical (a
    later plan code of the same pass, or a replay against already-cleaned
    data) is left as it is and labelled ``core_stage_graph``.
    """
    if not isinstance(data, dict) or not instruction_run_leniency_applies(data):
        return None
    rebuilt = rebuilt_stage_plan(data.get("cognitive_stages"))
    if rebuilt is None:
        return None
    plan, dropped = rebuilt
    if plan != data.get("cognitive_stages"):
        data["cognitive_stages"] = plan
    return leniency_action("+".join([*dropped, "core_stage_graph"]))


# ---------------------------------------------------------------------------
# ROLL limit price: negative credit combo -> absolute net credit
# ---------------------------------------------------------------------------

def _leg_side(leg: Mapping[str, Any]) -> str:
    side = _text(leg.get("side")).upper()
    if side in {"BUY", "SELL"}:
        return side
    action = _text(leg.get("action")).upper()
    if action in _BUY_LEG_ACTIONS:
        return "BUY"
    if action in _SELL_LEG_ACTIONS:
        return "SELL"
    return ""


def _legs_net_credit(legs: Any) -> float | None:
    """Sell minus buy over the leg limit prices; ``None`` when unreadable."""
    if not isinstance(legs, list) or len(legs) < 2:
        return None
    totals = {"BUY": 0.0, "SELL": 0.0}
    counts = {"BUY": 0, "SELL": 0}
    for leg in legs:
        if not isinstance(leg, Mapping):
            return None
        side = _leg_side(leg)
        price = _number(leg.get("limit_price"))
        quantity = _number(leg.get("quantity", 1))
        if not side or price is None or price < 0 or not quantity or quantity <= 0:
            return None
        totals[side] += price * quantity
        counts[side] += 1
    if not counts["BUY"] or not counts["SELL"]:
        return None
    return totals["SELL"] - totals["BUY"]


def _is_combo(contract_id_ex: Any) -> bool:
    text = _text(contract_id_ex)
    return "," in text or text.startswith("0;;;")


def roll_credit_limit_price(data: Any) -> float | None:
    """The positive net credit a negative ROLL limit stands for, or ``None``.

    Needs all of: action ROLL, a limit order with a negative limit_price,
    legs that net a credit, and the verified create of
    ``decision.ibkr_instruction_id`` requesting a BUY combo at the same
    negative limit (IBKR's sign for a credit). Gate not checked here.
    """
    decision = data.get("decision") if isinstance(data, Mapping) else None
    instruction = decision.get("instruction") if isinstance(decision, Mapping) else None
    if not isinstance(instruction, Mapping):
        return None
    if _text(instruction.get("action")).upper() != "ROLL":
        return None
    if "limit" not in _text(instruction.get("order_type")).lower():
        return None
    limit = _number(instruction.get("limit_price"))
    if limit is None or limit >= 0:
        return None
    credit = _legs_net_credit(instruction.get("legs"))
    if credit is None or credit <= 0:
        return None
    create = verified_instruction_creates(data).get(
        _text(str(decision.get("ibkr_instruction_id") or ""))
    )
    request = create.get("request") if isinstance(create, Mapping) else None
    if not isinstance(request, Mapping):
        return None
    requested = _number(request.get("limit_price"))
    if (
        not _is_combo(request.get("contract_id_ex"))
        or _text(request.get("side")).upper() != "BUY"
        or requested is None
        or not math.isclose(requested, limit, rel_tol=0.0, abs_tol=1e-9)
    ):
        return None
    return abs(limit)


def normalize_roll_credit_limit_price(data: Any) -> str | None:
    """Set ``decision.instruction.limit_price`` to the absolute net credit.

    Gated and idempotent like ``rebuild_stage_plan``.
    """
    if not isinstance(data, Mapping) or not instruction_run_leniency_applies(data):
        return None
    credit = roll_credit_limit_price(data)
    instruction = data["decision"]["instruction"] if credit is not None else None
    if not isinstance(instruction, dict):
        return None
    instruction["limit_price"] = credit
    return leniency_action(f"decision.instruction.limit_price={credit!r}")


# ---------------------------------------------------------------------------
# Admission classification
# ---------------------------------------------------------------------------

def lenient_admission_error(error: str, data: Mapping[str, Any] | None) -> bool:
    """True when ``error`` is a strict code this leniency downgrades for
    ``data`` and the repair above can actually be made."""
    base = error.split(":", 1)[0]
    if base not in LENIENT_ADMISSION_CODES or not isinstance(data, Mapping):
        return False
    if not instruction_run_leniency_applies(data):
        return False
    if base == LIMIT_PRICE_CODE:
        return roll_credit_limit_price(data) is not None
    return rebuilt_stage_plan(data.get("cognitive_stages")) is not None


__all__ = [
    "INSTRUCTION_RUN_LENIENCY_EFFECTIVE_AT",
    "LENIENCY_PREFIX",
    "LENIENT_ADMISSION_CODES",
    "instruction_run_leniency_applies",
    "lenient_admission_error",
    "leniency_action",
    "leniency_warning",
    "normalize_roll_credit_limit_price",
    "rebuild_stage_plan",
    "rebuilt_stage_plan",
    "roll_credit_limit_price",
    "verified_instruction_creates",
]
