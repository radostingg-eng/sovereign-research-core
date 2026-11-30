"""A new premium sale needs a current, pre-registered thesis (#416, R1).

Retrospective 2026-10-28 (section E item 1, section F): the operator
rejected every covered call staged on 10-27 and 10-28 as having no case, and
prompts/host-task.md PREMIUM ENGINE now pauses new premium until a name has
a recorded thesis. A prompt rule can be ignored; this module makes the Mac
enforce the first part of the exit from that pause. The other two parts (a
positive payoff check under the thesis and under the operator's latest
dated view, and a challenger review of the specific sale) stay prompt-side.

New sale. A recommended decision whose ``decision.instruction`` sells to
open: action ``SELL_TO_OPEN``, or ``SELL`` of one option contract (a put or
call ``decision_rules.parse_leg`` reads, not a combo). Never a ROLL, a BUY
or BUY_TO_CLOSE, a SELL_TO_CLOSE, shares, a delete, an instruction
follow-up row or a B8 recreate: none of those is a recommended decision's
new sale.

Current thesis. ``decision.thesis_version_id`` (``CITE_FIELD``) names a
journal ``thesis_version`` (runtime/theses.py) that

  * the journal held at the cycle's ``as_of`` (record ``created_at`` at or
    before it), written by another cycle with ``written_at`` before that
    ``as_of`` (pre-registered: a version written in the same cycle never
    counts);
  * is a version of the instruction's symbol and its latest such version;
  * is not stale at the cycle's ``as_of`` (``theses.thesis_status`` over the
    results dates and prices journaled by then).

Otherwise the check reports ``sale_without_current_thesis:<reason>:<SYM>``,
reason one of ``REASONS``.

Gate. Revision ``thesis_required_sale`` (runtime/cutover_activation.py,
gated, eligible after ``THESIS_REQUIRED_SALE_EFFECTIVE_AT``). When it is
active for the cycle (its ``as_of`` after the date AND inside an activation
interval of operator/cutover_activation.json) the code is INTEGRITY
(runtime/admission_policy.is_strict_error) and the cycle is refused. The
host may already have created the IBKR instruction by then, so
REFUSAL_GUIDANCE (runtime/host_feedback.py) asks it to delete that saved
instruction (B7) in its next run. Before the date or the activation, and
after a rollback, the same check is a QUALITY warning that drops nothing,
so it can be read on live data, and the decision card says ``thesis_check``.

Only records journaled by the cycle's own ``as_of`` are read, so
re-admitting history that is not finalized yet decides each cycle the same
way on every pass. The module global is read at call time so tests can
patch it.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from .cutover_activation import revision_active
from .timestamps import effective_as_of, parse_iso_timestamp

THESIS_REQUIRED_SALE_EFFECTIVE_AT = "2026-10-30T00:00:00Z"
REVISION_ID = "thesis_required_sale"
CODE = "sale_without_current_thesis"
CITE_FIELD = "thesis_version_id"
CARD_KEY = "thesis_check"
SYMBOL_UNKNOWN = "symbol_unknown"
NO_THESIS = "no_thesis"
NOT_CITED = "not_cited"
NOT_RECORDED = "not_recorded"
OTHER_SYMBOL = "other_symbol"
SUPERSEDED = "superseded"
STALE = "stale"
# Reason -> the decision card's words.
REASONS = {
    SYMBOL_UNKNOWN: "the instruction names no symbol",
    NO_THESIS: "no thesis recorded for this name before the run",
    NOT_CITED: "decision.thesis_version_id missing",
    NOT_RECORDED: "cites a version not recorded before the run",
    OTHER_SYMBOL: "cites another name's thesis",
    SUPERSEDED: "cites a superseded version",
    STALE: "the thesis was stale at the run",
}
CARD_PREFIX = "new sale without a current recorded thesis"


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _aware(value: Any) -> datetime | None:
    parsed = parse_iso_timestamp(value) if isinstance(value, str) else None
    if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def thesis_required_sale_applies(data: Any) -> bool:
    """True when this cycle's effective as_of is strictly after the
    eligibility and the revision is active then. A missing, unparseable or
    naive as_of stays on the warning side."""
    value = effective_as_of(data) if isinstance(data, Mapping) else None
    observed = _aware(value)
    eligible = _aware(THESIS_REQUIRED_SALE_EFFECTIVE_AT)
    return (
        observed is not None and eligible is not None and observed > eligible
        and revision_active(REVISION_ID, observed,
                            THESIS_REQUIRED_SALE_EFFECTIVE_AT)
    )


def new_sale(decision: Any) -> bool:
    """True when a recommended ``decision.instruction`` sells an option to
    open."""
    from .decision_rules import instruction_legs, parse_leg

    if not isinstance(decision, Mapping) or _text(
            decision.get("status")).lower() != "recommended":
        return False
    instruction = decision.get("instruction")
    if not isinstance(instruction, Mapping):
        return False
    action = _text(instruction.get("action")).upper()
    action = action.replace("-", "_").replace(" ", "_")
    if action == "SELL_TO_OPEN":
        return True
    if action != "SELL" or len(instruction_legs(instruction)) > 1 or _text(
            instruction.get("contract_id_ex")).startswith("0;;;"):
        return False
    leg = parse_leg(instruction)
    return leg["option"] is True and leg["role"] != "close"


def sale_symbol(instruction: Mapping[str, Any]) -> str | None:
    """The plain ticker the sale is on: ``symbol``, else the first word of
    ``contract_description``."""
    from .theses import symbol

    name = symbol(instruction.get("symbol"))
    if name:
        return name
    words = _text(instruction.get("contract_description")).split()
    return symbol(words[0]) if words else None


def _number(payload: Mapping[str, Any]) -> int:
    number = payload.get("version")
    return number if isinstance(number, int) and not isinstance(
        number, bool) else 0


def thesis_problem(
    data: Mapping[str, Any], records: Sequence[Any],
) -> tuple[str, str] | None:
    """``(reason, SYM)`` when the cycle's decision is a new sale without a
    current pre-registered thesis; None when it is no new sale, its thesis
    is current, or the cycle has no readable as_of (refused for that)."""
    from .theses import (
        price_observations, results_calendar, slug, thesis_status,
        version_records,
    )

    decision = data.get("decision") if isinstance(data, Mapping) else None
    if not new_sale(decision):
        return None
    as_of = _aware(effective_as_of(data))
    if as_of is None:
        return None
    name = sale_symbol(decision["instruction"])
    if name is None:
        return SYMBOL_UNKNOWN, "-"
    cycle_id = _text(data.get("cycle_id"))
    held = [
        record for record in records
        if isinstance(record, Mapping)
        and (created := _aware(record.get("created_at"))) is not None
        and created <= as_of
    ]
    versions = [
        payload for record in version_records(held)
        if (payload := _map(record.get("payload")))
        and _text(payload.get("cycle_id")) != cycle_id
        and (written := _aware(payload.get("written_at"))) is not None
        and written < as_of
    ]
    own = [payload for payload in versions if payload.get("symbol") == name]
    cited = _text(decision.get(CITE_FIELD))
    match = next((payload for payload in versions
                  if _text(payload.get("version_id")) == cited), None)
    if match is None or match.get("symbol") != name:
        reason = (
            OTHER_SYMBOL if match is not None
            else NOT_CITED if not cited and own
            else NOT_RECORDED if own
            else NO_THESIS)
        return reason, slug(name)
    if any(_number(payload) > _number(match) for payload in own):
        return SUPERSEDED, slug(name)
    status = thesis_status(
        match, now=as_of, results=results_calendar(held).get(name, ()),
        prices=price_observations(held).get(name, ()))
    if status.get("stale"):
        return STALE, slug(name)
    return None


def sale_without_thesis_errors(
    data: Mapping[str, Any], records: Sequence[Any],
) -> list[str]:
    """``[CODE:<reason>:<SYM>]`` or ``[]``. Whether it refuses is decided
    by admission_policy.is_strict_error through
    ``thesis_required_sale_applies``."""
    problem = thesis_problem(data, records)
    return [f"{CODE}:{problem[0]}:{problem[1]}"] if problem else []


def card_note(receipt: Any) -> str | None:
    """The decision card's ``thesis_check`` words from a cycle receipt's
    admission warnings (a warning-mode cycle; an active refusal has no
    receipt)."""
    warnings = (receipt.get("admission_warnings")
                if isinstance(receipt, Mapping) else None)
    for warning in warnings or ():
        parts = str(warning).split(":")
        if parts[0] == CODE:
            words = REASONS.get(parts[1] if len(parts) > 1 else "")
            return f"{CARD_PREFIX}: {words}" if words else CARD_PREFIX
    return None


__all__ = [
    "CARD_KEY",
    "CITE_FIELD",
    "CODE",
    "REASONS",
    "REVISION_ID",
    "THESIS_REQUIRED_SALE_EFFECTIVE_AT",
    "card_note",
    "new_sale",
    "sale_symbol",
    "sale_without_thesis_errors",
    "thesis_problem",
    "thesis_required_sale_applies",
]
