"""Validate consequential evidence producers and exact cycle projections."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from .account_attestation import (
    ATTESTED_PRODUCERS as ACCOUNT_ATTESTATION_PRODUCERS,
    ATTESTED_PORTFOLIO_FORBIDDEN_SNAPSHOT_FIELDS,
    ATTESTED_SNAPSHOT_TARGETS,
    attested_snapshot_value,
    validate_attestation_shape,
)
from .tool_artifacts import (
    REDACTION_SENTINEL,
    canonical_json_bytes,
    json_pointer_value,
)
from .tool_provenance import validate_tool_call_provenance
from .timestamps import effective_as_of, parse_iso_timestamp

EVIDENCE_COVERAGE_SCHEMA_VERSION = 1
EVIDENCE_COVERAGE_REQUIRED_FROM = datetime(
    2026, 9, 19, 4, 0, tzinfo=timezone.utc,
)
# Field names mirror runtime/semantic_candidate.py's
# PORTFOLIO_POSITIONS_FIELD/PORTFOLIO_BALANCES_FIELD -- duplicated as
# plain strings rather than imported, to keep evidence_coverage.py's only
# dependency on cycle-data shape, not on the builder module.
_PORTFOLIO_POSITIONS_FIELD = "portfolio_positions"
_PORTFOLIO_BALANCES_FIELD = "portfolio_balances"
_PORTFOLIO_FIELD_TARGETS = {
    _PORTFOLIO_POSITIONS_FIELD: frozenset({"/snapshot/positions"}),
    _PORTFOLIO_BALANCES_FIELD: frozenset({
        "/snapshot/net_liquidation_value", "/snapshot/cash",
    }),
}
# Rows a carried-forward /carry_forward/fields/<field> record must carry
# (source_cycle_id + count for auditability, observed_at + reason for the
# guards re-verifiable from this cycle's own data alone).
_PORTFOLIO_CARRY_FORWARD_REQUIRED_KEYS = frozenset({
    "source_cycle_id", "count", "observed_at", "reason",
})
# Same multi-key trade-timestamp lookup semantic_candidate.py uses when it
# first checks this guard at build time; duplicated rather than imported
# to keep evidence_coverage.py's only dependency on tool call shape, not
# on the builder module.
_TRADE_TIMESTAMP_KEYS = (
    "trade_time", "execution_time", "executed_at", "fill_time",
    "time", "timestamp", "trans_time",
)
EVIDENCE_PRODUCERS = frozenset({
    "portfolio",
    "saved_instructions",
    "account_orders",
    "account_trades",
    "market_sessions",
})
PROJECTION_FIELDS = frozenset({"extractor", "bindings"})
BINDING_FIELDS = frozenset({"source_path", "target_path"})
MAX_EVIDENCE_CALLS = 20
MAX_BINDINGS = 20


def evidence_coverage_required(data: Mapping[str, Any]) -> bool:
    if data.get("evidence_coverage_schema_version") is not None:
        return True
    observed = parse_iso_timestamp(effective_as_of(data))
    return (
        observed is not None
        and observed >= EVIDENCE_COVERAGE_REQUIRED_FROM
    )


def _contains_redaction(value: Any) -> bool:
    if value == REDACTION_SENTINEL:
        return True
    if isinstance(value, Mapping):
        return any(_contains_redaction(child) for child in value.values())
    if isinstance(value, list):
        return any(_contains_redaction(child) for child in value)
    return False


def _same_value(left: Any, right: Any) -> bool:
    try:
        return canonical_json_bytes(left) == canonical_json_bytes(right)
    except (TypeError, ValueError):
        return False


def _present_order_instruction_paths(
    data: Mapping[str, Any],
) -> list[str]:
    paths = []
    if "order_instructions" in data:
        paths.append("/order_instructions")
    snapshot = data.get("snapshot")
    if isinstance(snapshot, Mapping):
        if "order_instructions" in snapshot:
            paths.append("/snapshot/order_instructions")
        if "saved_order_instructions" in snapshot:
            paths.append("/snapshot/saved_order_instructions")
    return paths


def _required_producers(data: Mapping[str, Any]) -> set[str]:
    required = {"portfolio", "saved_instructions", "market_sessions"}
    snapshot = data.get("snapshot")
    snapshot = snapshot if isinstance(snapshot, Mapping) else {}
    if "open_orders" in snapshot:
        required.add("account_orders")
    if "trades" in snapshot:
        required.add("account_trades")
    for row in data.get("instruction_reconciliations") or ():
        if not isinstance(row, Mapping):
            continue
        if str(row.get("account_orders_tool_call_id", "")).strip():
            required.add("account_orders")
        if str(row.get("account_trades_tool_call_id", "")).strip():
            required.add("account_trades")
    for row in data.get("instruction_lifecycle_updates") or ():
        if not isinstance(row, Mapping):
            continue
        to_state = str(row.get("to_state", "")).strip().lower()
        if to_state in {"approved", "submitted", "executed"}:
            required.add("account_orders")
        if to_state == "executed":
            required.add("account_trades")
    return required


def _required_targets(data: Mapping[str, Any]) -> dict[str, set[str]]:
    targets = {
        "portfolio": {
            "/snapshot/net_liquidation_value",
            "/snapshot/cash",
            "/snapshot/positions",
        },
        "saved_instructions": set(
            _present_order_instruction_paths(data)
        ),
        "account_orders": {"/snapshot/open_orders"},
        "account_trades": {"/snapshot/trades"},
        "market_sessions": set(),
    }
    return targets


def _market_session_call_ids(data: Mapping[str, Any]) -> set[str]:
    ids = set()
    sessions = data.get("market_sessions")
    markets = (
        sessions.get("markets")
        if isinstance(sessions, Mapping)
        else None
    )
    for market in markets or ():
        if not isinstance(market, Mapping):
            continue
        for value in market.get("evidence_tool_call_ids") or ():
            if isinstance(value, str) and value.strip():
                ids.add(value.strip())
    return ids


def _market_sessions_all_closed(data: Mapping[str, Any]) -> bool:
    sessions = data.get("market_sessions")
    markets = [
        market
        for market in (
            sessions.get("markets") if isinstance(sessions, Mapping) else None
        ) or ()
        if isinstance(market, Mapping)
    ]
    return bool(markets) and all(
        market.get("is_open") is False for market in markets
    )


def _parse_aware(value: Any) -> datetime | None:
    parsed = parse_iso_timestamp(value)
    if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed


def _portfolio_carry_forward_record(
    data: Mapping[str, Any],
    *,
    field: str,
) -> Mapping[str, Any] | None:
    """The ``carry_forward.fields.<field>`` record, if this cycle has
    one. Narrow, explicit lookup -- never used to widen any OTHER
    producer's or field's requirement."""
    carry_forward = data.get("carry_forward")
    if not isinstance(carry_forward, Mapping):
        return None
    fields = carry_forward.get("fields")
    if not isinstance(fields, Mapping):
        return None
    record = fields.get(field)
    return record if isinstance(record, Mapping) else None


def _portfolio_carry_forward_issues(record: Mapping[str, Any]) -> list[str]:
    """Structural integrity of the carry-forward record itself, so the
    exemption below is auditable rather than a blank check."""
    missing = sorted(_PORTFOLIO_CARRY_FORWARD_REQUIRED_KEYS - set(record))
    if missing:
        return [f"portfolio_carry_forward_record_incomplete:{k}" for k in missing]
    issues = []
    source_cycle_id = record.get("source_cycle_id")
    if not isinstance(source_cycle_id, str) or not source_cycle_id.strip():
        issues.append("portfolio_carry_forward_source_cycle_id_invalid")
    if parse_iso_timestamp(record.get("observed_at")) is None:
        issues.append("portfolio_carry_forward_observed_at_invalid")
    count = record.get("count")
    if not isinstance(count, int) or isinstance(count, bool) or count < 1:
        issues.append("portfolio_carry_forward_count_invalid")
    reason = record.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        issues.append("portfolio_carry_forward_reason_invalid")
    return issues


def _portfolio_carry_forward_reverify(
    data: Mapping[str, Any],
    record: Mapping[str, Any],
    *,
    field: str,
) -> list[str]:
    """Defense-in-depth re-check, from THIS cycle's own data alone, of the
    carry-forward guards evidence_coverage can verify without a journal
    lookup: for balances, every market must be closed (the same hard
    rule the builder enforces before it will even attempt a balances
    carry); for both fields, the prior observation's age against this
    cycle's own market status (72h closed / 24h open for positions, 72h
    for balances); and no trade at/after the prior observation. The one
    guard this CANNOT re-derive from data alone is whether a genuinely
    finalized/accepted prior cycle actually produced this snapshot --
    that is a journal-only check the builder already made; that trust
    boundary already covers market_scout_report/research_agenda
    carry-forward the same way, so it is not widened here.
    """
    issues = []
    all_closed = _market_sessions_all_closed(data)
    if field == _PORTFOLIO_BALANCES_FIELD and not all_closed:
        issues.append("portfolio_carry_forward_balances_market_open")

    prior_observed = _parse_aware(record.get("observed_at"))
    cycle_as_of = _parse_aware(effective_as_of(data))
    if prior_observed is not None and cycle_as_of is not None:
        if field == _PORTFOLIO_POSITIONS_FIELD:
            max_age_hours = 72 if all_closed else 24
        else:
            max_age_hours = 72
        age_seconds = (cycle_as_of - prior_observed).total_seconds()
        if age_seconds < 0 or age_seconds > max_age_hours * 3600:
            issues.append("portfolio_carry_forward_prior_too_old")

    if prior_observed is None:
        return issues
    snapshot = data.get("snapshot")
    trades = snapshot.get("trades") if isinstance(snapshot, Mapping) else None
    if trades is None:
        issues.append("portfolio_carry_forward_trades_unverifiable")
        return issues
    trade_rows = (
        trades if isinstance(trades, list) else ([trades] if trades else [])
    )
    for row in trade_rows:
        if not isinstance(row, Mapping):
            continue
        observed_at = None
        for key in _TRADE_TIMESTAMP_KEYS:
            candidate = row.get(key)
            if isinstance(candidate, str) and candidate.strip():
                observed_at = candidate.strip()
                break
        trade_time = (
            parse_iso_timestamp(observed_at)
            if observed_at is not None
            else None
        )
        if observed_at is None or trade_time is None:
            issues.append("portfolio_carry_forward_trades_unverifiable")
            break
        if trade_time >= prior_observed:
            issues.append("portfolio_carry_forward_trades_since_prior")
            break
    return issues


def _attested_snapshot_errors(
    producer: str, data: Mapping[str, Any], result: Any,
) -> list[str]:
    """Equivalent of the exact-projection-match check above, for a producer
    whose evidence this cycle is a host_attestation (#416) rather than a
    raw connector_response: the snapshot must equal the attestation's own
    value exactly, and an attested portfolio must never ALSO carry the raw
    net_liquidation_value/cash fields the attestation deliberately omits.
    """
    errors: list[str] = []
    if producer == "portfolio":
        for field in ATTESTED_PORTFOLIO_FORBIDDEN_SNAPSHOT_FIELDS:
            try:
                json_pointer_value(data, f"/snapshot/{field}")
            except (KeyError, ValueError):
                continue
            errors.append(
                f"account_attestation_invalid:portfolio:"
                f"raw_value_present:{field}"
            )
    for target_path in ATTESTED_SNAPSHOT_TARGETS[producer]:
        attested_value = attested_snapshot_value(target_path, result)
        try:
            actual = json_pointer_value(data, target_path)
        except (KeyError, ValueError):
            errors.append(
                f"evidence_projection_missing:{producer}:{target_path}"
            )
            continue
        if not _same_value(actual, attested_value):
            errors.append(
                f"account_attestation_invalid:{producer}:snapshot_conflict"
            )
    return errors


def validate_evidence_coverage(
    data: Mapping[str, Any],
    *,
    validation_now: datetime | None = None,
) -> list[str]:
    required = evidence_coverage_required(data)
    version = data.get("evidence_coverage_schema_version")
    calls = data.get("evidence_calls")
    if not required and calls is None:
        return []
    errors: list[str] = []
    if version != EVIDENCE_COVERAGE_SCHEMA_VERSION:
        errors.append("evidence_coverage_schema_version_invalid")
    if not isinstance(calls, list):
        return sorted(set(
            errors + ["evidence_calls_must_be_a_list"]
        ))
    if len(calls) > MAX_EVIDENCE_CALLS:
        errors.append("evidence_calls_too_many")

    captured: dict[str, set[str]] = {}
    targets: dict[str, set[str]] = {}
    market_ids = _market_session_call_ids(data)
    # host_attestation bookkeeping (#416): the attestation result captured
    # per producer (last one wins -- a genuine duplicate-with-different-
    # value conflict is visible as a snapshot_conflict/mismatch below), and
    # which producers ALSO carry a raw connector_response row this cycle
    # (refused as ambiguous; see account_attestation_invalid:*:mixed_origin
    # below). The builder in semantic_candidate.py already refuses this
    # combination before a candidate is ever canonical, but this validator
    # also runs standalone against already-canonical schema-v4 data that
    # never passed through that builder.
    attested_results: dict[str, Any] = {}
    raw_origin_producers: set[str] = set()
    for index, wrapper in enumerate(calls):
        prefix = f"evidence_call_invalid:{index}"
        if not isinstance(wrapper, Mapping):
            errors.append(f"{prefix}:not_object")
            continue
        if set(wrapper) != {"producer", "projection", "call"}:
            errors.append(f"{prefix}:fields")
        producer = str(wrapper.get("producer", "")).strip()
        if producer not in EVIDENCE_PRODUCERS:
            errors.append(f"{prefix}:producer")
        call = wrapper.get("call")
        if not isinstance(call, Mapping):
            errors.append(f"{prefix}:call")
            continue
        tool = call.get("tool")
        if not isinstance(tool, str) or not tool.strip():
            errors.append(f"{prefix}:tool")
        call_id = call.get("tool_call_id")
        if not isinstance(call_id, str) or not call_id.strip():
            errors.append(f"{prefix}:tool_call_id")
            call_id = ""
        else:
            call_id = call_id.strip()
            captured.setdefault(producer, set()).add(call_id)
        errors.extend(
            f"{prefix}:provenance:{problem}"
            for problem in validate_tool_call_provenance(
                call,
                cycle_as_of=effective_as_of(data),
                schema_version=4,
                validation_now=validation_now,
            )
        )
        provenance = call.get("provenance")
        origin = (
            provenance.get("result_origin")
            if isinstance(provenance, Mapping)
            else None
        )
        projection = wrapper.get("projection")
        if origin == "host_summary":
            if projection is not None:
                errors.append(f"{prefix}:host_summary_projection")
            continue
        if origin == "host_attestation":
            if projection is not None:
                errors.append(f"{prefix}:host_attestation_projection")
            if producer in ACCOUNT_ATTESTATION_PRODUCERS:
                attested_results[producer] = call.get("result")
                errors.extend(
                    f"account_attestation_invalid:{producer}:{reason}"
                    for reason in validate_attestation_shape(
                        producer, call.get("result"),
                    )
                )
            continue
        if producer in ACCOUNT_ATTESTATION_PRODUCERS:
            raw_origin_producers.add(producer)
        if not isinstance(projection, Mapping):
            errors.append(f"{prefix}:projection")
            continue
        if set(projection) != PROJECTION_FIELDS:
            errors.append(f"{prefix}:projection_fields")
        if projection.get("extractor") != "json_pointer_v1":
            errors.append(f"{prefix}:extractor")
        bindings = projection.get("bindings")
        if not isinstance(bindings, list) or not bindings:
            errors.append(f"{prefix}:bindings")
            continue
        if len(bindings) > MAX_BINDINGS:
            errors.append(f"{prefix}:bindings_too_many")
        for binding_index, binding in enumerate(bindings):
            binding_prefix = f"{prefix}:binding:{binding_index}"
            if not isinstance(binding, Mapping):
                errors.append(f"{binding_prefix}:not_object")
                continue
            if set(binding) != BINDING_FIELDS:
                errors.append(f"{binding_prefix}:fields")
            source_path = binding.get("source_path")
            target_path = binding.get("target_path")
            if not isinstance(source_path, str):
                errors.append(f"{binding_prefix}:source_path")
                continue
            if not isinstance(target_path, str):
                errors.append(f"{binding_prefix}:target_path")
                continue
            try:
                source = json_pointer_value(
                    call.get("result"),
                    source_path,
                )
                target = json_pointer_value(data, target_path)
            except (KeyError, ValueError):
                errors.append(f"{binding_prefix}:unresolved")
                continue
            if _contains_redaction(source) or _contains_redaction(target):
                errors.append(f"{binding_prefix}:redacted")
            elif not _same_value(source, target):
                errors.append(f"{binding_prefix}:mismatch")
            targets.setdefault(producer, set()).add(target_path)

    errors.extend(
        f"account_attestation_invalid:{producer}:mixed_origin"
        for producer in sorted(set(attested_results) & raw_origin_producers)
    )

    if required:
        required_producers = _required_producers(data)
        positions_carried = _portfolio_carry_forward_record(
            data, field=_PORTFOLIO_POSITIONS_FIELD,
        )
        balances_carried = _portfolio_carry_forward_record(
            data, field=_PORTFOLIO_BALANCES_FIELD,
        )
        exempt_targets: set[str] = set()
        if positions_carried is not None:
            exempt_targets |= _PORTFOLIO_FIELD_TARGETS[_PORTFOLIO_POSITIONS_FIELD]
        if balances_carried is not None:
            exempt_targets |= _PORTFOLIO_FIELD_TARGETS[_PORTFOLIO_BALANCES_FIELD]
        portfolio_all_targets = (
            _PORTFOLIO_FIELD_TARGETS[_PORTFOLIO_POSITIONS_FIELD]
            | _PORTFOLIO_FIELD_TARGETS[_PORTFOLIO_BALANCES_FIELD]
        )
        portfolio_producer_exempt = (
            "portfolio" not in captured
            and portfolio_all_targets <= exempt_targets
        )
        for producer in sorted(required_producers - set(captured)):
            if producer == "portfolio" and portfolio_producer_exempt:
                continue
            errors.append(f"evidence_producer_missing:{producer}")
        required_targets = _required_targets(data)
        for producer in sorted(required_producers):
            if producer == "market_sessions":
                if not market_ids:
                    errors.append(
                        "market_session_evidence_tool_call_ids_required"
                    )
                elif not market_ids.issubset(captured.get(producer, set())):
                    errors.append(
                        "market_session_evidence_tool_call_id_unresolved"
                    )
                continue
            if producer in attested_results:
                # The attested-or-raw disagreement was already reported
                # above as mixed_origin; either way, the generic projection
                # -based required-targets check below does not apply to an
                # attested row (it never carries a projection at all).
                if producer not in raw_origin_producers:
                    errors.extend(_attested_snapshot_errors(
                        producer, data, attested_results[producer],
                    ))
                continue
            missing = (
                required_targets.get(producer, set())
                - targets.get(producer, set())
            )
            if producer == "portfolio":
                errors.extend(
                    f"evidence_projection_missing:{producer}:{path}"
                    for path in sorted(missing - exempt_targets)
                )
                positions_targets = _PORTFOLIO_FIELD_TARGETS[
                    _PORTFOLIO_POSITIONS_FIELD
                ]
                if positions_carried is not None and (missing & positions_targets):
                    errors.extend(
                        _portfolio_carry_forward_issues(positions_carried)
                    )
                    errors.extend(
                        _portfolio_carry_forward_reverify(
                            data, positions_carried,
                            field=_PORTFOLIO_POSITIONS_FIELD,
                        )
                    )
                balances_targets = _PORTFOLIO_FIELD_TARGETS[
                    _PORTFOLIO_BALANCES_FIELD
                ]
                if balances_carried is not None and (missing & balances_targets):
                    errors.extend(
                        _portfolio_carry_forward_issues(balances_carried)
                    )
                    errors.extend(
                        _portfolio_carry_forward_reverify(
                            data, balances_carried,
                            field=_PORTFOLIO_BALANCES_FIELD,
                        )
                    )
                continue
            errors.extend(
                f"evidence_projection_missing:{producer}:{path}"
                for path in sorted(missing)
            )
        order_paths = _present_order_instruction_paths(data)
        if order_paths:
            values = []
            for path in order_paths:
                try:
                    values.append(json_pointer_value(data, path))
                except (KeyError, ValueError):
                    pass
            if values and any(
                not _same_value(values[0], value)
                for value in values[1:]
            ):
                errors.append("order_instruction_projection_conflict")
    return sorted(set(errors))


def evidence_coverage_summary(
    data: Mapping[str, Any],
) -> dict[str, Any]:
    required = sorted(_required_producers(data))
    captured: dict[str, list[str]] = {}
    for wrapper in data.get("evidence_calls") or ():
        if not isinstance(wrapper, Mapping):
            continue
        producer = str(wrapper.get("producer", "")).strip()
        call = wrapper.get("call")
        call_id = (
            str(call.get("tool_call_id", "")).strip()
            if isinstance(call, Mapping)
            else ""
        )
        if producer in EVIDENCE_PRODUCERS and call_id:
            captured.setdefault(producer, []).append(call_id)
    captured_producers = sorted(captured)
    return {
        "schema_version": EVIDENCE_COVERAGE_SCHEMA_VERSION,
        "required_producers": required,
        "captured_producers": captured_producers,
        "missing_producers": sorted(
            set(required) - set(captured_producers)
        ),
        "producer_call_ids": {
            producer: sorted(set(call_ids))
            for producer, call_ids in sorted(captured.items())
        },
    }
