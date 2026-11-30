"""Deterministic forecast measurement from frozen connector observations."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, NamedTuple, Sequence

from .accepted_inputs import input_fingerprint
from .input_artifacts import load_input_data
from .audit_store import AuditJournal
from .effectiveness import calibration_ledger
from .forecasts import (
    MAX_FORECAST_TEXT_CHARS,
    RESOLVER_UNRESOLVABLE_STATUSES,
    _aware_timestamp,
    _bounded,
    _decision_record,
    _forecast_records,
    _ordered_records,
    _text,
    forecast_ledger_summary,
    forecast_observation_deadline,
    forecast_resolution,
    resolver_owned,
)
from . import forecast_sources
from .miss_scoring_cutover import (
    FORECAST_ADVERSE_OUTCOME_IS_A_MISS,
    miss_scoring_applies,
)
from .schema_versions import STRUCTURED_FULL_CYCLE_VERSIONS
from .tool_provenance import (
    machine_witnessed,
    resolve_tool_call,
)
from .timestamps import effective_as_of, parse_iso_timestamp

MAX_FORECAST_OUTCOMES_PER_CYCLE = 8
RESOLVER_OUTCOME_SCHEMA_VERSION = 3
RESOLVER_PROVENANCE = "mac_resolver"
RESOLVER_AGENT = "runtime-forecast-resolver"
HOST_MEASURED_STRATUM = "host_measured"
SEC_XBRL_RESOLVER_STRATUM = "mac_resolver:sec_xbrl"
_MISSING = object()


class _OutcomeMeasurement(NamedTuple):
    value: Any
    event_at: datetime | None
    structured_quote: bool


def _finite_number(value: Any) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(float(value))
    except OverflowError:
        return False


def _current_evidence_anchors(
    data: Mapping[str, Any],
    records: Sequence[Mapping[str, Any]] = (),
) -> dict[str, str]:
    cycle_id = _text(data.get("cycle_id"))
    anchors = {
        f"stage:{stage_id}": f"cycle-stage:{cycle_id}:{stage_id}"
        for row in data.get("cognitive_stages") or ()
        if isinstance(row, Mapping)
        and (stage_id := _text(row.get("stage_id")))
    }
    # A blocked cycle can end before its decision stage ever runs, so
    # "cycle-stage:<cycle>:decision" is never persisted (#416). Fall back to
    # the cycle receipt, which is always persisted before this is computed
    # (see run_host_cycle.run_one), rather than anchoring to a record that
    # does not exist.
    decision_anchor = (
        f"cycle-stage:{cycle_id}:decision"
        if _decision_record(records, cycle_id) is not None
        else f"cycle-receipt:{cycle_id}"
    )
    anchors.update({
        f"finding:{finding_id}": decision_anchor
        for row in data.get("findings") or ()
        if isinstance(row, Mapping)
        and (finding_id := _text(row.get("id")))
    })
    return anchors


def _raw_tool_call(
    data: Mapping[str, Any],
    tool_call_id: str,
) -> tuple[Mapping[str, Any], Mapping[str, Any]] | None:
    return resolve_tool_call(data, tool_call_id)


def _extract_field(value: Any, path: str) -> Any:
    current = value
    for token in path.split("."):
        if isinstance(current, Mapping) and token in current:
            current = current[token]
        elif (
            isinstance(current, list)
            and token.isdigit()
            and int(token) < len(current)
        ):
            current = current[int(token)]
        else:
            raise KeyError(path)
    return current


def _quote_event_at(value: Any) -> datetime | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if not _finite_number(value):
            return None
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    parsed = parse_iso_timestamp(value)
    if (
        parsed is None
        or parsed.tzinfo is None
        or parsed.utcoffset() is None
    ):
        return None
    return parsed.astimezone(timezone.utc)


def _measure_outcome(
    result: Any,
    *,
    metric: Mapping[str, Any],
) -> _OutcomeMeasurement:
    source = metric.get("source")
    source = source if isinstance(source, Mapping) else {}
    field = _text(source.get("field"))
    structured_quote = (
        _text(metric.get("name")) == "instrument_price"
        and _text(source.get("tool")) == "Interactive Brokers (IBKR)"
        and field in {"last", "last.price"}
        and isinstance(result, Mapping)
        and isinstance(result.get("last"), Mapping)
    )
    if structured_quote:
        last = result["last"]
        return _OutcomeMeasurement(
            value=last.get("price", _MISSING),
            event_at=_quote_event_at(last.get("ts")),
            structured_quote=True,
        )
    try:
        value = _extract_field(result, field)
    except KeyError:
        value = _MISSING
    return _OutcomeMeasurement(
        value=value,
        event_at=None,
        structured_quote=False,
    )


def _format_utc_timestamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _resolve_outcome(
    forecast: Mapping[str, Any],
    observed_value: float,
) -> int:
    metric = forecast.get("metric")
    metric = metric if isinstance(metric, Mapping) else {}
    expectation = forecast.get("expectation")
    expectation = (
        expectation if isinstance(expectation, Mapping) else {}
    )
    rule = expectation.get("resolution_rule")
    baseline = float(metric["baseline_value"])
    if rule == "inside_inclusive_range":
        return int(
            float(expectation["lower_bound"])
            <= observed_value
            <= float(expectation["upper_bound"])
        )
    if rule == "strictly_below_baseline_ties_false":
        return int(observed_value < baseline)
    if rule == "strictly_above_baseline_ties_false":
        return int(observed_value > baseline)
    raise ValueError(f"forecast_resolution_rule_invalid:{rule}")


def _validate_evidence(
    value: Any,
    *,
    index: int,
    anchors: Mapping[str, str],
) -> list[str]:
    if (
        not isinstance(value, list)
        or not value
        or len(value) > 8
    ):
        return [f"forecast_outcome_evidence_invalid:{index}:count"]
    errors = []
    seen = set()
    for evidence_index, raw in enumerate(value):
        ref = _text(raw)
        if not (
            ref.startswith("stage:")
            or ref.startswith("finding:")
        ):
            errors.append(
                f"forecast_outcome_evidence_invalid:{index}:"
                f"invalid_ref:{evidence_index}"
            )
        elif ref in seen:
            errors.append(
                f"forecast_outcome_evidence_invalid:{index}:duplicate:{ref}"
            )
        elif ref not in anchors:
            errors.append(
                f"forecast_outcome_evidence_invalid:{index}:dangling:{ref}"
            )
        seen.add(ref)
    return errors


def _known_forecast_payloads(
    records: Sequence[Mapping[str, Any]],
) -> dict[str, Mapping[str, Any]]:
    return {
        _text(record["payload"].get("forecast_id")): record["payload"]
        for record in _forecast_records(records)
        if _text(record["payload"].get("forecast_id"))
    }


def _outcome_forecast_ids(
    records: Sequence[Mapping[str, Any]],
) -> set[str]:
    return {
        _text(record["payload"].get("forecast_id"))
        for record in _ordered_records(records, "forecast_outcome")
        if _text(record["payload"].get("forecast_id"))
    }


def validate_forecast_outcomes(
    outcomes: Any,
    *,
    data: Mapping[str, Any],
    records: Sequence[Mapping[str, Any]],
) -> list[str]:
    if outcomes is None:
        return []
    if data.get("host_input_schema_version") not in (
            STRUCTURED_FULL_CYCLE_VERSIONS):
        return ["forecast_outcomes_require_schema_v3"]
    if not isinstance(outcomes, list):
        return ["forecast_outcomes_must_be_a_list"]
    if len(outcomes) > MAX_FORECAST_OUTCOMES_PER_CYCLE:
        return ["forecast_outcomes_too_many"]
    forecasts = _known_forecast_payloads(records)
    measured = _outcome_forecast_ids(records) | set(
        forecast_sources.declared(records))
    anchors = _current_evidence_anchors(data, records)
    cycle_as_of = _aware_timestamp(effective_as_of(data))
    # runtime/forecast_sources.py: a source_invalid row, once its gated
    # revision is active for the cycle; before, it fails the fields check.
    source_rows = forecast_sources.source_invalid_applies(data)
    seen: set[str] = set()
    errors: list[str] = []
    expected = {
        "forecast_id",
        "tool_call_id",
        "invalidation_reason",
        "evidence",
    }
    for index, row in enumerate(outcomes):
        if not isinstance(row, Mapping):
            errors.append(f"forecast_outcome_invalid:{index}:object")
            continue
        source_row = source_rows and "source_invalid" in row
        if set(row) != expected and not source_row:
            errors.append(f"forecast_outcome_invalid:{index}:fields")
        forecast_id = _text(row.get("forecast_id"))
        if forecast_id not in forecasts:
            errors.append(
                f"forecast_outcome_unknown_forecast:{index}:{forecast_id}"
            )
            continue
        if forecast_id in seen:
            errors.append(
                f"forecast_outcome_duplicate_forecast:{index}:{forecast_id}"
            )
        seen.add(forecast_id)
        if resolver_owned(forecasts[forecast_id]):
            # A sec_xbrl forecast is scored only by the Mac resolver from the
            # frozen SEC contract. A host row is quarantined (kept in the
            # receipt's admission_quarantine as a dispute note), never scored,
            # and its invalidation_reason cannot erase a resolver outcome.
            errors.append(
                f"forecast_outcome_resolver_owned:{index}:{forecast_id}"
            )
            continue
        if forecast_id in measured:
            errors.append(
                f"forecast_outcome_already_measured:{index}:{forecast_id}"
            )
        tool_call_id = _text(row.get("tool_call_id"))
        resolved = _raw_tool_call(data, tool_call_id)
        if source_row:
            errors.extend(forecast_sources.row_errors(
                row, index=index, forecast=forecasts[forecast_id],
                resolved=resolved, data=data, cycle_as_of=cycle_as_of))
            errors.extend(_validate_evidence(
                row.get("evidence"), index=index, anchors=anchors))
            continue
        if resolved is None:
            errors.append(
                f"forecast_outcome_tool_call_invalid:{index}:unknown"
            )
            continue
        provenance_row, call = resolved
        forecast = forecasts[forecast_id]
        metric = forecast.get("metric")
        metric = metric if isinstance(metric, Mapping) else {}
        source = metric.get("source")
        source = source if isinstance(source, Mapping) else {}
        measurement = _measure_outcome(call.get("result"), metric=metric)
        if not machine_witnessed(provenance_row):
            errors.append(
                f"forecast_outcome_tool_call_invalid:{index}:capture_origin"
            )
        if _text(provenance_row.get("tool")) != _text(source.get("tool")):
            errors.append(
                f"forecast_outcome_tool_call_invalid:{index}:tool"
            )
        source_values = {
            _text(ref.get("value"))
            for ref in provenance_row.get("source_refs") or ()
            if isinstance(ref, Mapping)
        }
        if _text(source.get("stable_ref")) not in source_values:
            errors.append(
                f"forecast_outcome_tool_call_invalid:{index}:stable_ref"
            )
        capture_at = _aware_timestamp(
            provenance_row.get("observed_at")
        )
        horizon = forecast.get("horizon")
        horizon = horizon if isinstance(horizon, Mapping) else {}
        target = _aware_timestamp(horizon.get("target_at"))
        deadline = forecast_observation_deadline(forecast)
        if capture_at is None:
            errors.append(
                f"forecast_outcome_time_invalid:{index}:observed_at"
            )
        else:
            if target is not None and capture_at < target:
                errors.append(
                    f"forecast_outcome_time_invalid:{index}:before_target"
                )
            if deadline is not None and capture_at > deadline:
                errors.append(
                    f"forecast_outcome_time_invalid:{index}:after_window"
                )
            if cycle_as_of is not None and capture_at > cycle_as_of:
                errors.append(
                    f"forecast_outcome_time_invalid:{index}:after_cycle"
                )

        if measurement.value is _MISSING:
            errors.append(
                f"forecast_outcome_value_invalid:{index}:field"
            )
        else:
            if not _finite_number(measurement.value):
                errors.append(
                    f"forecast_outcome_value_invalid:{index}:number"
                )
        if measurement.structured_quote:
            if measurement.event_at is None:
                errors.append(
                    f"forecast_outcome_time_invalid:{index}:event_at"
                )
            else:
                if target is not None and measurement.event_at < target:
                    errors.append(
                        f"forecast_outcome_time_invalid:{index}:event_before_target"
                    )
                if deadline is not None and measurement.event_at > deadline:
                    errors.append(
                        f"forecast_outcome_time_invalid:{index}:event_after_window"
                    )
                if capture_at is not None and (
                    measurement.event_at > capture_at
                ):
                    errors.append(
                        f"forecast_outcome_time_invalid:{index}:event_after_capture"
                    )
                if cycle_as_of is not None and (
                    measurement.event_at > cycle_as_of
                ):
                    errors.append(
                        f"forecast_outcome_time_invalid:{index}:event_after_cycle"
                    )
        reason = row.get("invalidation_reason")
        if reason is not None and (
            not _text(reason)
            or len(_text(reason)) > MAX_FORECAST_TEXT_CHARS
        ):
            errors.append(
                f"forecast_outcome_invalid:{index}:invalidation_reason"
            )
        errors.extend(_validate_evidence(
            row.get("evidence"),
            index=index,
            anchors=anchors,
        ))
    return sorted(set(errors))


def _invalidation_declined(
    row: Mapping[str, Any],
    *,
    data: Mapping[str, Any],
    outcome: int,
) -> bool:
    """N10: a host-measured adverse outcome is a miss even when the host
    invalidates it (runtime/miss_scoring_cutover.py)."""
    return (
        row.get("invalidation_reason") is not None
        and outcome == 0
        and miss_scoring_applies(effective_as_of(data))
    )


def forecast_invalidation_warnings(
    outcomes: Any,
    *,
    data: Mapping[str, Any],
    records: Sequence[Mapping[str, Any]],
) -> list[str]:
    """Admission warnings for the rows ``_payload`` scores as a miss despite
    their invalidation_reason. Only meaningful when
    validate_forecast_outcomes found no error: any error removes the whole
    section, and then nothing is scored."""
    if not isinstance(outcomes, list) or not miss_scoring_applies(
            effective_as_of(data)):
        return []
    forecasts = _known_forecast_payloads(records)
    errors: list[str] = []
    for index, row in enumerate(outcomes):
        if not isinstance(row, Mapping):
            continue
        forecast_id = _text(row.get("forecast_id"))
        forecast = forecasts.get(forecast_id)
        if forecast is None or resolver_owned(forecast):
            continue
        resolved = _raw_tool_call(data, _text(row.get("tool_call_id")))
        if resolved is None:
            continue
        metric = forecast.get("metric")
        measurement = _measure_outcome(
            resolved[1].get("result"),
            metric=metric if isinstance(metric, Mapping) else {},
        )
        if not _finite_number(measurement.value):
            continue
        try:
            outcome = _resolve_outcome(forecast, float(measurement.value))
        except (KeyError, TypeError, ValueError):
            continue
        if _invalidation_declined(row, data=data, outcome=outcome):
            errors.append(
                f"forecast_adverse_invalidation_declined:{index}:{forecast_id}"
            )
    return errors


def _payload(
    row: Mapping[str, Any],
    *,
    data: Mapping[str, Any],
    forecast: Mapping[str, Any],
    records: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    tool_call_id = _text(row.get("tool_call_id"))
    resolved = _raw_tool_call(data, tool_call_id)
    if resolved is None:
        raise ValueError(f"forecast_outcome_tool_call_missing:{tool_call_id}")
    provenance_row, call = resolved
    metric = forecast["metric"]
    measurement = _measure_outcome(call.get("result"), metric=metric)
    if measurement.value is _MISSING:
        raise ValueError(
            f"forecast_outcome_value_missing:{tool_call_id}"
        )
    if measurement.structured_quote and measurement.event_at is None:
        raise ValueError(
            f"forecast_outcome_time_invalid:{tool_call_id}:event_at"
        )
    observed_value = float(measurement.value)
    outcome = _resolve_outcome(forecast, observed_value)
    declined = _invalidation_declined(row, data=data, outcome=outcome)
    anchors = _current_evidence_anchors(data, records)
    evidence = [_text(ref) for ref in row.get("evidence") or ()]
    payload = {
        "schema_version": 2 if measurement.structured_quote else 1,
        "cycle_id": _text(data.get("cycle_id")),
        "forecast_id": _text(row.get("forecast_id")),
        "observed_at": provenance_row.get("observed_at"),
        "observed_value": observed_value,
        "tool_call_id": tool_call_id,
        "result_sha256": provenance_row.get("result_sha256"),
        "source": dict(metric["source"]),
        "baseline_value": metric.get("baseline_value"),
        "expectation": dict(forecast["expectation"]),
        "confidence_probability": forecast.get(
            "confidence_probability"),
        "resolved_outcome": outcome,
        "delta_from_baseline": (
            observed_value - float(metric["baseline_value"])
        ),
        "invalidated": (
            row.get("invalidation_reason") is not None and not declined
        ),
        "invalidation_reason": row.get("invalidation_reason"),
        "evidence": evidence,
        "evidence_record_ids": list(dict.fromkeys(
            anchors[ref] for ref in evidence
        )),
    }
    if declined:
        payload["invalidation_declined"] = FORECAST_ADVERSE_OUTCOME_IS_A_MISS
    if measurement.structured_quote:
        payload["event_at"] = _format_utc_timestamp(measurement.event_at)
    return payload


def persist_forecast_outcomes(
    data: Mapping[str, Any],
    journal: AuditJournal,
    receipt: Mapping[str, Any],
    *,
    all_records: Sequence[Mapping[str, Any]] = (),
    recovered_from: Mapping[str, Any] | None = None,
) -> int:
    outcomes = data.get("forecast_outcomes")
    if not isinstance(outcomes, list) or not outcomes:
        return 0
    combined = {
        _text(record.get("record_id")): record
        for record in [*all_records, *journal.read()]
        if _text(record.get("record_id"))
    }
    records = list(combined.values())
    cycle_id = _text(receipt.get("cycle_id"))
    validation_records = [
        record for record in records
        if not (
            record.get("record_type") in {
                "forecast_outcome", forecast_sources.RECORD_TYPE}
            and isinstance(record.get("payload"), Mapping)
            and _text(record["payload"].get("cycle_id")) == cycle_id
        )
    ]
    errors = validate_forecast_outcomes(
        outcomes,
        data=data,
        records=validation_records,
    )
    if errors:
        raise ValueError(
            "forecast_outcome_reconciliation_failed:" + ",".join(errors)
        )
    forecasts = _known_forecast_payloads(records)
    existing = {
        _text(record.get("record_id")): record
        for record in records
        if record.get("record_type") in {
            "forecast_outcome", forecast_sources.RECORD_TYPE}
    }
    receipt_id = f"cycle-receipt:{cycle_id}"
    added = 0
    for row in outcomes:
        forecast_id = _text(row.get("forecast_id"))
        source_invalid = "source_invalid" in row
        record_id = (
            f"forecast-source-invalid:{forecast_id}" if source_invalid
            else f"forecast-outcome:{forecast_id}")
        if source_invalid:
            # Validated above, so the revision is active and the call
            # resolves. Never a forecast_outcome: no scorer reads it.
            anchors = _current_evidence_anchors(data, records)
            payload = forecast_sources.payload(
                row, cycle_id=cycle_id, forecast=forecasts[forecast_id],
                resolved=_raw_tool_call(data, _text(row.get("tool_call_id"))),
                evidence_record_ids=list(dict.fromkeys(
                    anchors[_text(ref)] for ref in row.get("evidence") or ())))
        else:
            payload = _payload(
                row,
                data=data,
                forecast=forecasts[forecast_id],
                records=records,
            )
        if recovered_from:
            payload["recovered_from"] = dict(recovered_from)
        caused_by = [
            receipt_id,
            *(
                [f"cycle-stage:{cycle_id}:decision"]
                if _decision_record(records, cycle_id) is not None
                else []
            ),
            f"forecast:{forecast_id}",
            f"tool-provenance:{cycle_id}",
            *payload["evidence_record_ids"],
        ]
        caused_by = list(dict.fromkeys(caused_by))
        prior = existing.get(record_id)
        if prior is not None:
            if (
                prior.get("payload") != payload
                or prior.get("caused_by") != caused_by
            ):
                raise ValueError(
                    f"forecast_outcome_payload_mismatch:{forecast_id}"
                )
            continue
        journal.append(
            record_id=record_id,
            record_type=(forecast_sources.RECORD_TYPE if source_invalid
                         else "forecast_outcome"),
            agent="sovereign-host",
            caused_by=caused_by,
            payload=payload,
        )
        added += 1
    return added


def backfill_forecast_outcomes(
    inputs: Sequence[Path],
    journal: AuditJournal,
    *,
    all_records: Sequence[Mapping[str, Any]] = (),
) -> int:
    candidates: dict[tuple[str, str], Mapping[str, Any]] = {}
    for path in inputs:
        try:
            import json
            data = load_input_data(path)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        if (
            not isinstance(data, Mapping)
            or not isinstance(data.get("forecast_outcomes"), list)
            or not data.get("forecast_outcomes")
        ):
            continue
        cycle_id = _text(data.get("cycle_id"))
        if cycle_id:
            candidates[(cycle_id, input_fingerprint(data))] = data
    combined = {
        _text(record.get("record_id")): record
        for record in [*all_records, *journal.read()]
        if _text(record.get("record_id"))
    }
    records = list(combined.values())
    added = 0
    for record in _ordered_records(records, "cycle_receipt"):
        payload = record["payload"]
        cycle_id = _text(payload.get("cycle_id"))
        snapshot_id = _text(payload.get("snapshot_id"))
        fingerprint = (
            snapshot_id.rsplit(":", 1)[-1] if ":" in snapshot_id else ""
        )
        data = candidates.get((cycle_id, fingerprint))
        if data is None:
            continue
        # Backfill replays receipts on every pass, so it must be idempotent:
        # a row for a forecast that already has an outcome (recorded by an
        # earlier receipt or by the stable_ref recovery) is skipped here,
        # never raised as forecast_outcome_already_measured.
        measured = _outcome_forecast_ids(records)
        pending = [
            row for row in data["forecast_outcomes"]
            if not (isinstance(row, Mapping)
                    and _text(row.get("forecast_id")) in measured)
        ]
        if not pending:
            continue
        if len(pending) != len(data["forecast_outcomes"]):
            data = {**data, "forecast_outcomes": pending}
        added += persist_forecast_outcomes(
            data,
            journal,
            payload,
            all_records=records,
        )
        combined.update({
            _text(row.get("record_id")): row
            for row in journal.read()
            if _text(row.get("record_id"))
        })
        records = list(combined.values())
    return added


STABLE_REF_DROP = "forecast_outcome_tool_call_invalid"
ACCEPTED_SOURCES = Path("host_staging") / "accepted_sources"


def _semantic_call(value: Any, tool_call_id: str) -> Mapping[str, Any] | None:
    """The semantic tool call with this id anywhere in an accepted source."""
    if isinstance(value, Mapping):
        if value.get("tool_call_id") == tool_call_id and (
                "result" in value or "provenance" in value):
            return value
        items = value.values()
    elif isinstance(value, list):
        items = value
    else:
        return None
    for item in items:
        found = _semantic_call(item, tool_call_id)
        if found is not None:
            return found
    return None


def _stable_ref_drops(receipt: Mapping[str, Any]) -> list[int]:
    """Outcome rows this accepted cycle's admission dropped only as
    ``forecast_outcome_tool_call_invalid:<row>:stable_ref``."""
    rows: dict[int, set[str]] = {}
    for entry in receipt.get("admission_quarantine") or ():
        parts = _text(entry.get("error") if isinstance(entry, Mapping)
                      else "").split(":")
        if len(parts) == 3 and parts[0].startswith("forecast_outcome_") \
                and parts[1].isdigit():
            rows.setdefault(int(parts[1]), set()).add(
                f"{parts[0]}:{parts[2]}")
    return sorted(index for index, codes in rows.items()
                  if codes == {f"{STABLE_REF_DROP}:stable_ref"})


def recover_stable_ref_outcomes(
    profile_root: Path,
    journal: AuditJournal,
    *,
    all_records: Sequence[Mapping[str, Any]] = (),
) -> list[str]:
    """Forecast outcomes admission dropped because the semantic builder
    lost the measuring call's declared stable reference (#416, 2026-10-30:
    qzj-price-direction-20261029-v1, measured by four accepted runs, each
    dropped as ``forecast_outcome_tool_call_invalid:0:stable_ref``).

    For each completed cycle, oldest receipt first, whose admission dropped
    an outcome row for that reason only: the row from its accepted
    semantic source, its call's declared stable_ref added to the accepted
    canonical call's source_refs as the fixed builder adds it
    (semantic_candidate.with_declared_stable_ref), then the unchanged
    validation and persistence of an outcome (``persist_forecast_outcomes``)
    for that cycle, with ``recovered_from`` naming the source. A forecast
    already measured, unknown or resolver-owned, a call that declares no
    stable reference, or any other validation error recovers nothing. The
    earliest valid measurement wins; later ones stay dropped. Returns the
    forecast ids recorded."""
    import json
    from copy import deepcopy

    from .semantic_candidate import (
        declared_stable_ref, with_declared_stable_ref,
    )
    from .tool_artifacts import iter_tool_calls

    combined = {
        _text(record.get("record_id")): record
        for record in [*all_records, *journal.read()]
        if _text(record.get("record_id"))
    }
    records = list(combined.values())
    forecasts = _known_forecast_payloads(records)
    measured = _outcome_forecast_ids(records)
    recovered: list[str] = []
    for record in _ordered_records(records, "cycle_receipt"):
        receipt = record["payload"]
        drops = _stable_ref_drops(receipt) if receipt.get(
            "status") == "completed" else []
        cycle_id = _text(receipt.get("cycle_id"))
        host = receipt.get("host") if isinstance(
            receipt.get("host"), Mapping) else {}
        if not drops or not cycle_id or not _text(host.get("input")):
            continue
        sources = sorted(
            path for path in (Path(profile_root) / ACCEPTED_SOURCES).glob(
                f"{cycle_id}.semantic-*.json")
            if not path.name.endswith(".build.json"))
        try:
            semantic = json.loads(sources[-1].read_text(encoding="utf-8"))
            data = load_input_data(Path(profile_root) / "host_input"
                                   / Path(_text(host["input"])).name)
        except (IndexError, OSError, UnicodeDecodeError, ValueError):
            continue
        rows = semantic.get("forecast_outcomes") if isinstance(
            semantic, Mapping) else None
        if not isinstance(data, Mapping) or not isinstance(rows, list):
            continue
        for index in drops:
            row = rows[index] if index < len(rows) else None
            forecast_id = _text(row.get("forecast_id")) if isinstance(
                row, Mapping) else ""
            if (forecast_id not in forecasts or forecast_id in measured
                    or resolver_owned(forecasts[forecast_id])):
                continue
            tool_call_id = _text(row.get("tool_call_id"))
            declared = declared_stable_ref(
                _semantic_call(semantic, tool_call_id))
            if not declared:
                continue
            patched = deepcopy(dict(data))
            for descriptor in iter_tool_calls(patched):
                call = descriptor["call"]
                provenance = call.get("provenance")
                if call.get("tool_call_id") == tool_call_id and isinstance(
                        provenance, dict) and isinstance(
                            provenance.get("source_refs"), list):
                    provenance["source_refs"] = with_declared_stable_ref(
                        provenance["source_refs"], declared)
            patched["forecast_outcomes"] = [dict(row)]
            if validate_forecast_outcomes(
                    patched["forecast_outcomes"], data=patched,
                    records=records):
                continue
            persist_forecast_outcomes(
                patched, journal, receipt, all_records=records,
                recovered_from={
                    "source": (ACCEPTED_SOURCES / sources[-1].name)
                    .as_posix(),
                    "dropped_as": f"{STABLE_REF_DROP}:{index}:stable_ref",
                    "stable_ref": declared,
                })
            measured.add(forecast_id)
            recovered.append(forecast_id)
            combined.update({
                _text(item.get("record_id")): item for item in journal.read()
                if _text(item.get("record_id"))})
            records = list(combined.values())
    return recovered


def outcome_stratum(row: Mapping[str, Any]) -> str:
    """Calibration stratum of one persisted outcome. Mac-resolved SEC facts
    are never pooled with host-measured connector observations."""
    return (
        SEC_XBRL_RESOLVER_STRATUM
        if row.get("provenance") == RESOLVER_PROVENANCE
        else HOST_MEASURED_STRATUM
    )


def _resolver_row_calibratable(
    record: Mapping[str, Any],
    forecast: Mapping[str, Any],
) -> bool:
    row = record["payload"]
    resolution = forecast_resolution(forecast)
    if resolution is None or record.get("agent") != RESOLVER_AGENT:
        return False
    schema_version = row.get("schema_version")
    if (
        type(schema_version) is not int
        or schema_version != RESOLVER_OUTCOME_SCHEMA_VERSION
        or row.get("status") != "resolved"
        or type(row.get("resolved_outcome")) is not int
        or row.get("resolved_outcome") not in (0, 1)
        or not _finite_number(row.get("observed_value"))
        # Never calibrate a value without the SEC submissions check that
        # the results were not public before registration.
        or not isinstance(row.get("submissions_artifact_sha256"), str)
        or row.get("public_disclosure") is not None
    ):
        return False
    fact = row.get("selected_fact")
    period = resolution.get("period")
    forms = resolution.get("forms")
    # The forecast is about the frozen period's value, not publication
    # timing: a late filing still calibrates (lateness_seconds records it),
    # but only when the selected fact is exactly the frozen contract.
    return (
        isinstance(fact, Mapping)
        and isinstance(period, Mapping)
        and isinstance(forms, list)
        and fact.get("start") == period.get("start")
        and fact.get("end") == period.get("end")
        and fact.get("form") in forms
    )


def calibration_forecast_outcomes(
    records: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    return [
        record["payload"]
        for record in calibration_forecast_outcome_records(records)
    ]


def calibration_forecast_outcome_records(
    records: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    """The journal records behind calibration_forecast_outcomes, in journal
    order, for callers that need each outcome's journal position."""
    # Calibration consumes only outcomes that are attributable to a
    # registered forecast and whose observation timestamp is inside that
    # forecast's frozen maturity window. Persistence normally passes through
    # validate_forecast_outcomes(), but the journal is an append-only source
    # and summaries must not turn a malformed/forged outcome record into
    # calibration evidence.
    forecasts = _known_forecast_payloads(records)
    calibration_outcomes = []
    for record in _ordered_records(records, "forecast_outcome"):
        row = record["payload"]
        forecast = forecasts.get(_text(row.get("forecast_id")))
        if forecast is None:
            continue
        if row.get("provenance") == RESOLVER_PROVENANCE:
            if _resolver_row_calibratable(record, forecast):
                calibration_outcomes.append(record)
            continue
        if resolver_owned(forecast):
            continue
        observed_at = _aware_timestamp(row.get("observed_at"))
        schema_version = row.get("schema_version")
        if schema_version is not None and (
            type(schema_version) is not int or schema_version not in (1, 2)
        ):
            continue
        horizon = forecast.get("horizon")
        horizon = horizon if isinstance(horizon, Mapping) else {}
        target = _aware_timestamp(horizon.get("target_at"))
        deadline = forecast_observation_deadline(forecast)
        if observed_at is None:
            continue
        if target is not None and observed_at < target:
            continue
        if deadline is not None and observed_at > deadline:
            continue
        if schema_version == 2:
            event_at = _aware_timestamp(row.get("event_at"))
            if event_at is None:
                continue
            if event_at > observed_at:
                continue
            if target is not None and event_at < target:
                continue
            if deadline is not None and event_at > deadline:
                continue
        calibration_outcomes.append(record)
    return calibration_outcomes


def _calibration_view(
    observations: Sequence[Mapping[str, Any]],
    *,
    source: str,
) -> dict[str, Any]:
    calibration = calibration_ledger(list(observations))
    return {
        "source": source,
        "n": calibration.n,
        "brier": calibration.brier,
        "log_loss": calibration.log_loss,
        "hit_rate": calibration.hit_rate,
        "reliability": list(calibration.reliability),
        "status": calibration.status,
    }


def forecast_outcome_summary(
    records: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    ledger = forecast_ledger_summary(records)
    outcomes = [
        record["payload"]
        for record in _ordered_records(records, "forecast_outcome")
    ]
    observations: dict[str, list[dict[str, Any]]] = {
        HOST_MEASURED_STRATUM: [],
        SEC_XBRL_RESOLVER_STRATUM: [],
    }
    for row in calibration_forecast_outcomes(records):
        observations[outcome_stratum(row)].append({
            "probability": row.get("confidence_probability"),
            "outcome": row.get("resolved_outcome"),
        })
    # Unresolvable resolver outcomes (ambiguous, unverifiable baseline) are
    # not hits or misses, but the forecast still matured unscored, so they
    # stay in the coverage denominator. A forecast whose frozen source
    # cannot resolve it (runtime/forecast_sources.py) never could: it is
    # left out and listed in forecast_ledger source_invalid.
    matured = (
        ledger["measured_count"]
        + ledger["overdue_count"]
        + ledger["unresolvable_count"]
        - ledger["source_invalid_count"]
    )
    return {
        "measured_count": ledger["measured_count"],
        "overdue_count": ledger["overdue_count"],
        "unresolvable_count": ledger["unresolvable_count"],
        "source_invalid_count": ledger["source_invalid_count"],
        "open_count": ledger["open_count"],
        "matured_count": matured,
        "measurement_coverage": (
            ledger["measured_count"] / matured if matured else None
        ),
        "invalidated_count": sum(
            1 for row in outcomes if row.get("invalidated") is True
        ),
        "outcome_counts": {
            "resolved_true": sum(
                1 for row in outcomes
                if row.get("resolved_outcome") == 1
            ),
            "resolved_false": sum(
                1 for row in outcomes
                if row.get("resolved_outcome") == 0
            ),
        },
        "calibration": _calibration_view(
            observations[HOST_MEASURED_STRATUM],
            source="persisted_forecast_outcomes",
        ),
        "resolver_calibration": {
            "stratum": SEC_XBRL_RESOLVER_STRATUM,
            **_calibration_view(
                observations[SEC_XBRL_RESOLVER_STRATUM],
                source="mac_resolver_forecast_outcomes",
            ),
        },
        "recent": [
            {
                "forecast_id": row.get("forecast_id"),
                "observed_at": row.get("observed_at"),
                **({"event_at": row["event_at"]} if "event_at" in row else {}),
                **(
                    {
                        "stratum": SEC_XBRL_RESOLVER_STRATUM,
                        "status": row.get("status"),
                    }
                    if outcome_stratum(row) == SEC_XBRL_RESOLVER_STRATUM
                    else {}
                ),
                "observed_value": row.get("observed_value"),
                "resolved_outcome": row.get("resolved_outcome"),
                "invalidated": row.get("invalidated"),
                "delta_from_baseline": row.get("delta_from_baseline"),
            }
            for row in reversed(outcomes[-12:])
        ],
        "what_this_means": (
            "Outcomes are extracted from current-cycle connector results "
            "using each forecast's frozen source field and observation "
            "window. Structured quote outcomes keep event time separate "
            "from capture time. Overdue forecasts remain in the matured "
            "denominator. calibration is the host-measured stratum; "
            "resolver_calibration is the separate Mac SEC XBRL stratum and "
            "is never pooled with it. Calibration status is descriptive and "
            "never changes strategy or prompts automatically."
        ),
    }
