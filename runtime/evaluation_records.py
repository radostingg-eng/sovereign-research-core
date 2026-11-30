"""Immutable per-cycle evaluation records (#416 Phase 2b).

One ``evaluation_record`` per finalized full cycle after the cutover: the raw
decision status, the opportunity it links to (decision-card linking, never a
new heuristic), the forecasts it cited, the instructions it created and a
conservative ``simulation`` label. Nothing here grades a decision.

Later facts never rewrite it. The second slice appends one
``evaluation_outcome`` per shadow_eligible record once its price forecast is
measured (or can no longer be), after every cycle of the pass is finalized.
"""
from __future__ import annotations

import math
from collections import Counter
from datetime import timezone
from typing import Any, Mapping, Sequence

from .audit_store import AuditJournal
from .decision_cards import (
    _CREATE_OPERATIONS,
    _decision_stage_outputs,
    _linked_opportunity,
)
from .forecast_outcomes import (
    HOST_MEASURED_STRATUM,
    calibration_forecast_outcomes,
    outcome_stratum,
)
from .forecasts import _aware_timestamp, forecast_observation_deadline
from .instruction_reconciliation import _normalize_terms
from .opportunity_ledger import IDENTITY_FIELDS
from .real_outcomes import real_outcome_summary
from .schema_versions import (
    STRUCTURED_FULL_CYCLE_VERSIONS,
    SUPPORTED_FULL_CYCLE_VERSIONS,
)
from .cutover_activation import revision_active
from .timestamps import effective_as_of, parse_iso_timestamp

# Writing a record is a new finalization side effect, and every pass
# re-admits not-yet-finalized history, so it is gated on the cycle's
# effective as_of with the same shape as
# admission_policy.RESEARCH_STATE_ROW_QUARANTINE_EFFECTIVE_AT. Cycles at or
# before the cutover never get a record and their manifests stay unchanged.
EVALUATION_RECORDS_EFFECTIVE_AT = "2026-10-29T00:00:00Z"
EVALUATION_RECORD_SCHEMA_VERSION = 1
EVALUATION_RECORD_TYPE = "evaluation_record"
EVALUATION_RECORD_AGENT = "sovereign-host"
PRICE_METRIC_NAME = "instrument_price"
SCALAR_DIRECTIONS = frozenset({"long", "short"})
SHADOW_ELIGIBLE = "shadow_eligible"
NOT_SIMULATABLE_PREFIX = "not_simulatable:"
NOT_SIMULATABLE_REASONS = (
    "no_single_subject",
    "blocked_status",
    "option_expression",
    "direction_not_scalar",
    "no_price_forecast",
    "multiple_price_forecasts",
)
MAX_EVALUATION_FEEDBACK_ITEMS = 10
EVALUATION_OUTCOME_SCHEMA_VERSION = 1
EVALUATION_OUTCOME_TYPE = "evaluation_outcome"
EVALUATION_OUTCOME_AGENT = "runtime-evaluation-outcomes"
OUTCOME_MEASURED = "measured"
OUTCOME_UNMEASURED = "unmeasured"
_DIRECTION_SIGN = {"long": 1.0, "short": -1.0}
_OPTION_TYPES = frozenset({"opt", "fop"})
_OPTION_TOKENS = frozenset({"PUT", "CALL", "OPTION", "OPTIONS"})
_OPTION_TYPE_FIELDS = (
    "sec_type", "secType", "asset_class", "assetClass", "instrument_type",
)


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def evaluation_record_id(cycle_id: str) -> str:
    return f"evaluation:{cycle_id}"


def evaluation_records_apply(
    data: Mapping[str, Any],
    receipt: Mapping[str, Any],
) -> bool:
    """True for a complete full cycle whose as_of is after the cutover.

    Focused host work (schema 5), legacy replays and partial-evidence cycles
    carry no decision subject worth freezing, so they get no record.
    """
    if receipt.get("host_input_schema_version") not in (
        SUPPORTED_FULL_CYCLE_VERSIONS
    ):
        return False
    if receipt.get("evidence_completeness") == "partial":
        return False
    observed = parse_iso_timestamp(effective_as_of(data))
    effective = parse_iso_timestamp(EVALUATION_RECORDS_EFFECTIVE_AT)
    return (
        observed is not None and observed.tzinfo is not None
        and effective is not None and effective.tzinfo is not None
        and observed > effective
        and revision_active(
            "evaluation_records", observed, EVALUATION_RECORDS_EFFECTIVE_AT)
    )


def evaluation_record_ids(
    data: Mapping[str, Any],
    receipt: Mapping[str, Any],
) -> dict[str, str]:
    """The finalization requirement this cycle adds, if any."""
    cycle_id = _text(receipt.get("cycle_id"))
    if not cycle_id or not evaluation_records_apply(data, receipt):
        return {}
    return {evaluation_record_id(cycle_id): EVALUATION_RECORD_TYPE}


def _cycle_view(
    records: Sequence[Mapping[str, Any]],
    cycle_id: str,
) -> tuple[list[Mapping[str, Any]], int]:
    """The journal as this cycle's record sees it, and the receipt offset.

    Everything up to the receipt, plus later records the receipt caused
    directly (this cycle's own side effects). An existing evaluation record
    bounds the view, so re-verifying on a later pass never sees a later
    cycle's supersession or recovered create and cannot change the payload.
    """
    record_id = evaluation_record_id(cycle_id)
    bound = next(
        (
            index for index, record in enumerate(records)
            if record.get("record_id") == record_id
        ),
        len(records),
    )
    prefix = [
        record for record in records[:bound] if isinstance(record, Mapping)
    ]
    receipt_id = f"cycle-receipt:{cycle_id}"
    receipt_index = next(
        (
            index for index, record in enumerate(prefix)
            if record.get("record_id") == receipt_id
            and record.get("record_type") == "cycle_receipt"
        ),
        None,
    )
    if receipt_index is None:
        raise ValueError(f"evaluation_record_receipt_missing:{cycle_id}")
    view = list(prefix[:receipt_index + 1])
    view.extend(
        record for record in prefix[receipt_index + 1:]
        if receipt_id in (record.get("caused_by") or ())
    )
    return view, receipt_index


def _instruction_is_option(instruction: Mapping[str, Any]) -> bool:
    for field in _OPTION_TYPE_FIELDS:
        kind = _text(instruction.get(field)).casefold()
        if kind in _OPTION_TYPES or "option" in kind:
            return True
    descriptions = _normalize_terms(instruction)["instrument_refs"][
        "descriptions"]
    return any(
        token in _OPTION_TOKENS
        for description in descriptions
        for token in description.upper().split()
    )


def _identity(payload: Mapping[str, Any]) -> dict[str, Any]:
    identity = _mapping(payload.get("identity"))
    return {field: identity.get(field) for field in sorted(IDENTITY_FIELDS)}


def _positive_baseline(metric: Mapping[str, Any]) -> bool:
    value = metric.get("baseline_value")
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
        and float(value) > 0
    )


def _price_forecast_ids(
    forecast_ids: Sequence[str],
    forecasts: Mapping[str, Mapping[str, Any]],
    superseded: set[str],
    opportunity_id: str,
) -> list[str]:
    selected = []
    for forecast_id in forecast_ids:
        payload = forecasts.get(forecast_id)
        if payload is None or forecast_id in superseded:
            continue
        metric = _mapping(payload.get("metric"))
        if (
            _text(metric.get("name")).casefold() == PRICE_METRIC_NAME
            and _positive_baseline(metric)
            and _text(payload.get("opportunity_id")) == opportunity_id
        ):
            selected.append(forecast_id)
    return selected


def _simulation_reason(
    *,
    status: str,
    identity: Mapping[str, Any] | None,
    option_instruction: bool,
    price_forecast_ids: Sequence[str],
) -> str | None:
    if identity is None:
        return "no_single_subject"
    if status == "blocked":
        return "blocked_status"
    instrument_type = _text(identity.get("instrument_type")).casefold()
    if (
        option_instruction
        or instrument_type in _OPTION_TYPES
        or "option" in instrument_type
    ):
        return "option_expression"
    if _text(identity.get("direction")).casefold() not in SCALAR_DIRECTIONS:
        return "direction_not_scalar"
    if not price_forecast_ids:
        return "no_price_forecast"
    if len(price_forecast_ids) > 1:
        return "multiple_price_forecasts"
    return None


def build_evaluation_payload(
    records: Sequence[Mapping[str, Any]],
    cycle_id: str,
) -> dict[str, Any]:
    """Derive one cycle's frozen evaluation payload from the journal."""
    view, receipt_index = _cycle_view(records, cycle_id)
    receipt = _mapping(view[receipt_index].get("payload"))
    decision = _decision_stage_outputs(view).get(cycle_id, {})
    opportunities: dict[str, Mapping[str, Any]] = {}
    for offset, record in enumerate(view):
        payload = _mapping(record.get("payload"))
        if (
            record.get("record_type") == "opportunity_event"
            and (
                offset < receipt_index
                or _text(payload.get("cycle_id")) == cycle_id
            )
        ):
            opportunities[_text(payload.get("opportunity_id"))] = payload
    forecasts: dict[str, Mapping[str, Any]] = {}
    superseded: set[str] = set()
    for record in view:
        if record.get("record_type") != "forecast_registered":
            continue
        payload = _mapping(record.get("payload"))
        forecast_id = _text(payload.get("forecast_id"))
        if forecast_id:
            forecasts[forecast_id] = payload
        supersedes = _text(payload.get("supersedes_forecast_id"))
        if supersedes:
            superseded.add(supersedes)
    instructions: list[Mapping[str, Any]] = []
    instruction_ids: list[str] = []
    for record in view:
        payload = _mapping(record.get("payload"))
        if (
            record.get("record_type") == "order_instruction_event"
            and payload.get("operation") in _CREATE_OPERATIONS
            and payload.get("verified_present") is True
            and _text(
                payload.get("recovered_from_cycle")
                or payload.get("cycle_id")
            ) == cycle_id
        ):
            instructions.append(_mapping(payload.get("instruction")))
            instruction_id = _text(payload.get("instruction_id"))
            if instruction_id and instruction_id not in instruction_ids:
                instruction_ids.append(instruction_id)

    opportunity_id, _warnings = _linked_opportunity(
        cycle_id,
        decision,
        receipt,
        opportunities,
        instructions,
        {
            forecast_id: _text(payload.get("opportunity_id"))
            for forecast_id, payload in forecasts.items()
        },
    )
    identity = (
        _identity(opportunities[opportunity_id])
        if opportunity_id else None
    )
    assessment = _mapping(decision.get("forecast_assessment"))
    forecast_ids = list(dict.fromkeys(
        _text(item) for item in assessment.get("forecast_ids") or ()
        if _text(item)
    ))
    terms = list(instructions)
    if isinstance(decision.get("instruction"), Mapping):
        terms.append(decision["instruction"])
    price_ids = (
        _price_forecast_ids(
            forecast_ids, forecasts, superseded, opportunity_id,
        )
        if opportunity_id else []
    )
    status = _text(receipt.get("decision_status"))
    reason = _simulation_reason(
        status=status,
        identity=identity,
        option_instruction=any(_instruction_is_option(row) for row in terms),
        price_forecast_ids=price_ids,
    )
    return {
        "schema_version": EVALUATION_RECORD_SCHEMA_VERSION,
        "evaluation_id": evaluation_record_id(cycle_id),
        "cycle_id": cycle_id,
        "decided_at": receipt.get("completed_at"),
        "decision_status": status or None,
        "subject": "opportunity" if opportunity_id else "cycle",
        "opportunity_id": opportunity_id,
        "identity": identity,
        "forecast_ids": forecast_ids,
        "instruction_ids": instruction_ids,
        "simulation": (
            SHADOW_ELIGIBLE if reason is None
            else NOT_SIMULATABLE_PREFIX + reason
        ),
        "not_simulatable": reason,
        "shadow_forecast_id": price_ids[0] if reason is None else None,
    }


def persist_evaluation_record(
    data: Mapping[str, Any],
    journal: AuditJournal,
    receipt: Mapping[str, Any],
) -> bool:
    """Append, or verify unchanged, this cycle's evaluation record."""
    if not evaluation_records_apply(data, receipt):
        return False
    cycle_id = _text(receipt.get("cycle_id"))
    payload = build_evaluation_payload(journal.read(), cycle_id)
    _record, created = journal.append_idempotent(
        record_id=evaluation_record_id(cycle_id),
        record_type=EVALUATION_RECORD_TYPE,
        agent=EVALUATION_RECORD_AGENT,
        caused_by=[f"cycle-receipt:{cycle_id}"],
        payload=payload,
    )
    return created


def evaluation_outcome_id(cycle_id: str) -> str:
    return f"evaluation-outcome:{cycle_id}"


def _finite(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def planned_evaluation_outcomes(
    records: Sequence[Mapping[str, Any]],
) -> list[tuple[str, list[str], dict[str, Any]]]:
    """``(record_id, caused_by, payload)`` the journal supports right now.

    Only shadow_eligible records of finalized cycles get one. ``measured``:
    the shadow forecast has a calibratable host-measured outcome from a
    finalized cycle, invalidated or not; the record references it and adds
    only the signed return. ``unmeasured``: the forecast has no outcome
    record and a later finalized full cycle was admitted (receipt
    ``started_at``) after the observation window closed without measuring
    it, so the host had its chance. The witness comes from the journal, not
    the wall clock, so a re-run computes the same claim. Anything else
    waits for a later pass.
    """
    finalized: set[str] = set()
    forecasts: dict[str, Mapping[str, Any]] = {}
    forecast_record_ids: dict[str, str] = {}
    outcome_record_ids: dict[str, str] = {}
    receipts: list[Mapping[str, Any]] = []
    evaluations: list[Mapping[str, Any]] = []
    for record in records:
        if not isinstance(record, Mapping):
            continue
        record_type = record.get("record_type")
        payload = _mapping(record.get("payload"))
        forecast_id = _text(payload.get("forecast_id"))
        if record_type == "cycle_finalization":
            finalized.add(_text(payload.get("cycle_id")))
        elif record_type == "cycle_receipt":
            receipts.append(payload)
        elif record_type == EVALUATION_RECORD_TYPE:
            evaluations.append(payload)
        elif record_type == "forecast_registered" and forecast_id:
            forecasts.setdefault(forecast_id, payload)
            forecast_record_ids.setdefault(
                forecast_id, _text(record.get("record_id")))
        elif record_type == "forecast_outcome" and forecast_id:
            outcome_record_ids.setdefault(
                forecast_id, _text(record.get("record_id")))
    host_measured: dict[str, Mapping[str, Any]] = {}
    for row in calibration_forecast_outcomes(records):
        if outcome_stratum(row) == HOST_MEASURED_STRATUM:
            host_measured.setdefault(_text(row.get("forecast_id")), row)

    planned = []
    for evaluation in evaluations:
        cycle_id = _text(evaluation.get("cycle_id"))
        forecast_id = _text(evaluation.get("shadow_forecast_id"))
        sign = _DIRECTION_SIGN.get(
            _text(_mapping(evaluation.get("identity")).get("direction"))
            .casefold()
        )
        forecast = forecasts.get(forecast_id)
        if (
            evaluation.get("simulation") != SHADOW_ELIGIBLE
            or not cycle_id
            or cycle_id not in finalized
            or sign is None
            or forecast is None
        ):
            continue
        evaluation_id = evaluation_record_id(cycle_id)
        payload: dict[str, Any] = {
            "schema_version": EVALUATION_OUTCOME_SCHEMA_VERSION,
            "evaluation_id": evaluation_id,
            "cycle_id": cycle_id,
            "stance_label": evaluation.get("decision_status"),
            "shadow_forecast_id": forecast_id,
        }
        outcome_record_id = outcome_record_ids.get(forecast_id)
        if outcome_record_id is not None:
            row = host_measured.get(forecast_id)
            metric = _mapping(forecast.get("metric"))
            if (
                row is None
                or _text(row.get("cycle_id")) not in finalized
                or not _finite(row.get("observed_value"))
                or not _positive_baseline(metric)
            ):
                continue
            baseline = float(metric["baseline_value"])
            change = (float(row["observed_value"]) - baseline) / baseline
            payload.update({
                "outcome": OUTCOME_MEASURED,
                "forecast_outcome_id": outcome_record_id,
                # + 0.0 keeps a flat short at 0.0 rather than -0.0.
                "shadow_return": sign * change + 0.0,
                "invalidated": row.get("invalidated") is True,
                "observation_deadline": None,
                "witness_cycle_id": None,
            })
            planned.append((
                evaluation_outcome_id(cycle_id),
                [evaluation_id, outcome_record_id],
                payload,
            ))
            continue
        deadline = forecast_observation_deadline(forecast)
        decided = next(
            (
                index for index, receipt in enumerate(receipts)
                if _text(receipt.get("cycle_id")) == cycle_id
            ),
            None,
        )
        if deadline is None or decided is None:
            continue
        witness = next(
            (
                receipt for receipt in receipts[decided + 1:]
                if receipt.get("host_input_schema_version")
                in STRUCTURED_FULL_CYCLE_VERSIONS
                and _text(receipt.get("cycle_id")) in finalized
                and (started := _aware_timestamp(receipt.get("started_at")))
                is not None
                and started > deadline
            ),
            None,
        )
        if witness is None:
            continue
        witness_cycle_id = _text(witness.get("cycle_id"))
        payload.update({
            "outcome": OUTCOME_UNMEASURED,
            "forecast_outcome_id": None,
            "shadow_return": None,
            "invalidated": None,
            "observation_deadline": deadline.astimezone(timezone.utc)
            .isoformat().replace("+00:00", "Z"),
            "witness_cycle_id": witness_cycle_id,
        })
        planned.append((
            evaluation_outcome_id(cycle_id),
            [
                evaluation_id,
                forecast_record_ids[forecast_id],
                f"cycle-receipt:{witness_cycle_id}",
            ],
            payload,
        ))
    return planned


def _same_unmeasured_claim(
    prior: Mapping[str, Any],
    payload: Mapping[str, Any],
) -> bool:
    """A cycle finalized later can become an earlier witness; the claim
    (window closed, nothing measured) is unchanged, so it is not a conflict.
    """
    def claim(row: Mapping[str, Any]) -> dict[str, Any]:
        return {
            key: value for key, value in row.items()
            if key != "witness_cycle_id"
        }

    prior_payload = _mapping(prior.get("payload"))
    return (
        prior.get("agent") == EVALUATION_OUTCOME_AGENT
        and prior_payload.get("outcome") == OUTCOME_UNMEASURED
        and payload.get("outcome") == OUTCOME_UNMEASURED
        and claim(prior_payload) == claim(payload)
    )


def persist_evaluation_outcomes(journal: AuditJournal) -> dict[str, list[str]]:
    """Append each newly supported evaluation outcome once.

    Run by the executor pass after every cycle is finalized and outcomes are
    backfilled. The record is caused by the evaluation record, never by a
    cycle receipt directly, and lands after the manifests it descends from,
    so it changes no finalization payload. An existing record is never
    rewritten: an ``unmeasured`` one whose forecast was measured later is
    reported as a late measurement, any other difference as a conflict.
    """
    records = journal.read()
    existing = {
        _text(record.get("record_id")): record
        for record in records
        if record.get("record_type") == EVALUATION_OUTCOME_TYPE
    }
    report: dict[str, list[str]] = {
        "created": [], "late_measurements": [], "conflicts": [],
    }
    for record_id, caused_by, payload in planned_evaluation_outcomes(records):
        prior = existing.get(record_id)
        if prior is None:
            try:
                _record, created = journal.append_idempotent(
                    record_id=record_id,
                    record_type=EVALUATION_OUTCOME_TYPE,
                    agent=EVALUATION_OUTCOME_AGENT,
                    caused_by=caused_by,
                    payload=payload,
                )
            except ValueError:
                report["conflicts"].append(record_id)
                continue
            if created:
                report["created"].append(record_id)
            continue
        if (
            prior.get("payload") == payload
            and prior.get("caused_by") == caused_by
            and prior.get("agent") == EVALUATION_OUTCOME_AGENT
        ) or _same_unmeasured_claim(prior, payload):
            continue
        if (
            _mapping(prior.get("payload")).get("outcome") == OUTCOME_UNMEASURED
            and payload["outcome"] == OUTCOME_MEASURED
        ):
            report["late_measurements"].append(record_id)
        else:
            report["conflicts"].append(record_id)
    return report


def _shadow_return_pct(value: Any) -> float | None:
    return round(100 * float(value), 1) + 0.0 if _finite(value) else None


def _shadow_outcome_summary(
    records: Sequence[Mapping[str, Any]],
    evaluations: Sequence[Mapping[str, Any]],
    *,
    limit: int,
) -> dict[str, Any]:
    outcomes = [
        record["payload"] for record in records
        if record.get("record_type") == EVALUATION_OUTCOME_TYPE
        and isinstance(record.get("payload"), Mapping)
    ]
    measured_forecasts = {
        _text(_mapping(record.get("payload")).get("forecast_id"))
        for record in records
        if record.get("record_type") == "forecast_outcome"
    }
    instruments = {
        _text(row.get("cycle_id")):
        _mapping(row.get("identity")).get("instrument") or None
        for row in evaluations
    }
    resolved_cycles = {_text(row.get("cycle_id")) for row in outcomes}
    by_outcome = Counter(
        _text(row.get("outcome")) or "unknown" for row in outcomes
    )
    recent = [
        {
            "cycle_id": row.get("cycle_id"),
            "instrument": instruments.get(_text(row.get("cycle_id"))),
            "status": row.get("stance_label"),
            "outcome": row.get("outcome"),
            "shadow_return_pct": _shadow_return_pct(row.get("shadow_return")),
            "invalidated": row.get("invalidated"),
        }
        for row in outcomes[-limit:]
    ] if limit > 0 else []
    return {
        "total": len(outcomes),
        "by_outcome": dict(sorted(by_outcome.items())),
        "invalidated_count": sum(
            1 for row in outcomes if row.get("invalidated") is True
        ),
        "pending_count": sum(
            1 for row in evaluations
            if row.get("simulation") == SHADOW_ELIGIBLE
            and _text(row.get("cycle_id")) not in resolved_cycles
        ),
        "late_measurement_count": sum(
            1 for row in outcomes
            if row.get("outcome") == OUTCOME_UNMEASURED
            and _text(row.get("shadow_forecast_id")) in measured_forecasts
        ),
        "recent": recent,
        "not_shown": len(outcomes) - len(recent),
        "what_this_means": (
            "One immutable outcome per shadow_eligible record. "
            "shadow_return_pct is the linked instrument_price forecast's "
            "(observed - baseline) / baseline in percent, sign flipped for a "
            "short: a description of the frozen price premise, not a fill, "
            "P&L or a grade. status is the raw decision status. Invalidated "
            "measurements are kept and flagged. unmeasured means the window "
            "closed with no measurement; it stays in the denominator. "
            "pending_count records still wait; late_measurement_count is "
            "unmeasured outcomes whose forecast was measured afterwards."
        ),
    }


def evaluation_summary(
    records: Sequence[Mapping[str, Any]],
    *,
    limit: int = MAX_EVALUATION_FEEDBACK_ITEMS,
) -> dict[str, Any]:
    """FEEDBACK ``evaluation_summary``: status words only, no account data."""
    rows = [
        record["payload"] for record in records
        if record.get("record_type") == EVALUATION_RECORD_TYPE
        and isinstance(record.get("payload"), Mapping)
    ]
    by_status = Counter(
        _text(row.get("decision_status")) or "unknown" for row in rows
    )
    by_simulation = Counter(
        _text(row.get("simulation")) or "unknown" for row in rows
    )
    recent = [
        {
            "cycle_id": row.get("cycle_id"),
            "status": row.get("decision_status"),
            "subject_instrument": (
                _mapping(row.get("identity")).get("instrument") or None
            ),
            "simulation": row.get("simulation"),
        }
        for row in rows[-limit:]
    ] if limit > 0 else []
    return {
        "total": len(rows),
        "by_status": dict(sorted(by_status.items())),
        "by_simulation": dict(sorted(by_simulation.items())),
        "recent": recent,
        "not_shown": len(rows) - len(recent),
        "shadow_outcomes": _shadow_outcome_summary(
            records, rows, limit=limit,
        ),
        # Fourth slice: read-side status words from instruction evidence.
        "real_outcomes": real_outcome_summary(records, rows, limit=limit),
        "effective_at": EVALUATION_RECORDS_EFFECTIVE_AT,
        "what_this_means": (
            "One frozen evaluation record per finalized full cycle after "
            "effective_at. shadow_eligible means exactly one linked "
            "instrument_price forecast can later price a shadow outcome; "
            "not_simulatable names why not. Nothing here grades a decision."
        ),
    }
