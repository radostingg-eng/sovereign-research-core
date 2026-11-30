"""A roll the Mac's valuation rejects is refused (#416), once activated.

Operator rule (OPERATOR_PREFERENCES.md, retrospective 2026-10-28): a roll
must beat keeping the option, closing it and accepting assignment under the
name's thesis. On 2026-10-29 the 14:55Z roll census staged QXVY
instruction 100 on its mechanical gates (credit, lower strike, furthest
expiry, spread) while the roll valuation put closing first. NEXT_RUN now
carries the Mac's verdict per due option (runtime/roll_verdicts.py) and the
roll_run label tells the host to stage a roll only where it says roll is
best; this module is the admission side.

Staged roll. A recommended decision whose ``decision.instruction`` is a
``ROLL`` with two parseable legs. It is valued from the cycle's own
evidence (``option_payoff.payoff_from_evidence``: its legs' prices, its
reads of the underlying, else the spot the legs imply) under the name's
thesis: the latest ``thesis_version`` of the symbol the journal held at the
cycle's ``as_of``, written before it and not stale then
(runtime/theses.py). The check reports
``roll_against_mac_verdict:<reason>:<SYM>`` when

  * ``close`` or ``keep``: the valuation puts that alternative first under
    the thesis (a roll must beat keeping, which accepts assignment, and
    closing; the valuation never recommends buying the shares when the
    option is not assigned);
  * ``no_thesis``: no current thesis to value it under;
  * ``not_valued``: the evidence prices no roll valuation (no leg price,
    an option past expiry, or a corporate action's unrecorded deliverable).

Gate. Revision ``roll_against_mac_verdict`` (runtime/cutover_activation.py,
gated, eligible after ``ROLL_VERDICT_EFFECTIVE_AT``). When active for the
cycle the code is INTEGRITY (runtime/admission_policy.is_strict_error) and
the cycle is refused; before that, and after a rollback, it is a QUALITY
warning that drops nothing. ``python3.12 -m ops.cutover_activation dry-run
--revision roll_against_mac_verdict`` shows what it would refuse. The
module global is read at call time so tests can patch it.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from .cutover_activation import revision_active
from .timestamps import effective_as_of, parse_iso_timestamp

ROLL_VERDICT_EFFECTIVE_AT = "2026-11-01T00:00:00Z"
REVISION_ID = "roll_against_mac_verdict"
CODE = "roll_against_mac_verdict"
NO_THESIS = "no_thesis"
NOT_VALUED = "not_valued"


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _aware(value: Any) -> datetime | None:
    parsed = parse_iso_timestamp(value) if isinstance(value, str) else None
    if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def roll_verdict_applies(data: Any) -> bool:
    """True when this cycle's effective as_of is strictly after the
    eligibility and the revision is active then."""
    value = effective_as_of(data) if isinstance(data, Mapping) else None
    observed = _aware(value)
    eligible = _aware(ROLL_VERDICT_EFFECTIVE_AT)
    return (
        observed is not None and eligible is not None and observed > eligible
        and revision_active(REVISION_ID, observed, ROLL_VERDICT_EFFECTIVE_AT)
    )


def staged_roll(decision: Any) -> Mapping[str, Any] | None:
    """The instruction of a recommended decision that rolls, else None."""
    if not isinstance(decision, Mapping) or _text(
            decision.get("status")).lower() != "recommended":
        return None
    instruction = decision.get("instruction")
    if not isinstance(instruction, Mapping):
        return None
    action = _text(instruction.get("action")).upper().replace(" ", "_")
    return instruction if action == "ROLL" else None


def current_thesis(records: Sequence[Any], name: str, as_of: datetime,
                   cycle_id: str = "") -> Mapping[str, Any] | None:
    """The latest version of ``name`` the journal held at ``as_of``,
    written before it by another cycle and not stale then."""
    from .theses import (
        price_observations, results_calendar, thesis_status,
        version_records,
    )

    held = [record for record in records if isinstance(record, Mapping)
            and (created := _aware(record.get("created_at"))) is not None
            and created <= as_of]
    own = [payload for record in version_records(held)
           if (payload := _map(record.get("payload")))
           and payload.get("symbol") == name
           and _text(payload.get("cycle_id")) != cycle_id
           and (written := _aware(payload.get("written_at"))) is not None
           and written < as_of]
    if not own:
        return None
    latest = max(own, key=lambda payload: payload.get("version") or 0)
    status = thesis_status(
        latest, now=as_of, results=results_calendar(held).get(name, ()),
        prices=price_observations(held).get(name, ()))
    return None if status.get("stale") else latest


def roll_verdict_problem(
    data: Mapping[str, Any], records: Sequence[Any],
) -> tuple[str, str] | None:
    """``(reason, SYM)`` when the cycle's staged roll is not the best of
    keep (accepting assignment), roll and close under the thesis; None
    otherwise."""
    from .option_payoff import payoff_from_evidence
    from .theses import payoff_thesis, slug, symbol

    instruction = staged_roll(data.get("decision") if isinstance(
        data, Mapping) else None)
    if instruction is None:
        return None
    as_of = _aware(effective_as_of(data))
    name = symbol(instruction.get("symbol"))
    if as_of is None or name is None:
        return None
    version = current_thesis(records, name, as_of,
                             _text(data.get("cycle_id")))
    if version is None:
        return NO_THESIS, slug(name)
    payoff = payoff_from_evidence(instruction, data, as_of=as_of,
                                  thesis=payoff_thesis(version))
    if payoff is None:
        return None
    if "unavailable" in payoff:
        return NOT_VALUED, slug(name)
    best = _map(payoff.get("alternatives")).get("recommendation")
    if best is None:
        return NOT_VALUED, slug(name)
    return None if best == "roll" else (str(best), slug(name))


def roll_verdict_errors(
    data: Mapping[str, Any], records: Sequence[Any],
) -> list[str]:
    """``[CODE:<reason>:<SYM>]`` or ``[]``; whether it refuses is decided by
    admission_policy.is_strict_error through ``roll_verdict_applies``."""
    try:
        problem = roll_verdict_problem(data, records)
    except (ValueError, TypeError, KeyError, AttributeError,
            ZeroDivisionError, OverflowError):
        # The valuation cannot read this cycle: no verdict, and never a
        # crash in admission.
        return []
    return [f"{CODE}:{problem[0]}:{problem[1]}"] if problem else []


__all__ = [
    "CODE", "NOT_VALUED", "NO_THESIS", "REVISION_ID",
    "ROLL_VERDICT_EFFECTIVE_AT", "current_thesis", "roll_verdict_applies",
    "roll_verdict_errors", "roll_verdict_problem", "staged_roll",
]
