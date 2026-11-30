"""Value-free account attestation: shape validation and snapshot targets.

Issue #416: the hourly ChatGPT host is the only party with IBKR access, and
it refused to publish because the evidence contract required raw IBKR
account responses -- holdings $ values, NLV, cash, P&L -- to be committed to
GitHub. Encryption is impractical (ciphertext must be transcribed by the
model). This module accepts an explicit, honestly-labeled, value-free
attestation instead: the host still reads live IBKR and still reports
exactly what it saw, but reports only non-monetary shape (position weights
as a percentage of NAV, counts, order/trade identity) rather than the
dollar figures themselves.

Raw ``connector_response`` capture (runtime/semantic_candidate.py's existing
path) remains fully supported for historical replay and for hosts that still
send it; nothing here changes how that path is validated. A cycle may use
one or the other per producer, never both (see ``mixed_origin`` below).
"""
from __future__ import annotations

from typing import Any, Mapping

from .timestamps import parse_iso_timestamp

ATTESTATION_RESULT_ORIGIN = "host_attestation"
ATTESTED_PRODUCERS = frozenset({
    "portfolio", "account_orders", "account_trades",
})
ATTESTATION_SCHEMA_VERSION = 1
# Portfolio-only "attention" scope. Publishing the full holdings list trips
# the ChatGPT publication safety block, so a v2 portfolio attestation keeps
# position_count as the account total but lists only the held positions this
# cycle's research, decision, opportunity updates, or worker leads reference.
PORTFOLIO_ATTENTION_SCHEMA_VERSION = 2
ATTENTION_POSITIONS_SCOPE = "attention"
ATTENTION_POSITIONS_MAX = 25

# Case-insensitive substring match, anywhere in any key name, recursively.
# This is the actual guard #416 exists for: a dollar figure hiding one key
# deeper than the shapes below would defeat the whole point of attesting.
FORBIDDEN_KEY_SUBSTRINGS = (
    "price", "avg", "average", "cost", "pnl", "market_value", "marketvalue",
    "net_liquidation", "nlv", "equity", "margin", "buying_power",
    "cash_value", "total_cash", "commission", "fee", "realized",
    "unrealized", "account", "balance", "value",
)

_PORTFOLIO_FIELDS = frozenset({
    "attestation_schema_version", "position_count", "cash_pct", "positions",
})
_PORTFOLIO_ATTENTION_FIELDS = _PORTFOLIO_FIELDS | {"positions_scope"}
_POSITION_REQUIRED = frozenset({"symbol", "asset_class", "side", "weight_pct"})
_POSITION_OPTIONAL = frozenset({"conid"})
# Explicitly forbidden even though they are not caught by the substring scan
# above -- a position's size belongs to the raw connector_response form only.
_POSITION_FORBIDDEN = frozenset({"quantity", "position", "contracts"})
_ORDER_WRAPPER_FIELDS = frozenset({"attestation_schema_version", "orders"})
_ORDER_REQUIRED = frozenset({
    "order_id", "symbol", "side", "order_type", "status", "quantity",
})
_ORDER_OPTIONAL = frozenset({"conid"})
_TRADE_WRAPPER_FIELDS = frozenset({"attestation_schema_version", "trades"})
_TRADE_REQUIRED = frozenset({
    "trade_id", "symbol", "side", "quantity", "trade_time",
})
_TRADE_OPTIONAL = frozenset({"conid"})

# The snapshot targets a <producer> attestation derives. Deliberately absent:
# /snapshot/net_liquidation_value and /snapshot/cash are never derived from
# an attestation (that is the entire point of #416).
ATTESTED_SNAPSHOT_TARGETS: dict[str, tuple[str, ...]] = {
    "portfolio": (
        "/snapshot/positions",
        "/snapshot/cash_pct",
        "/snapshot/position_count",
    ),
    "account_orders": ("/snapshot/open_orders",),
    "account_trades": ("/snapshot/trades",),
}
# The exact attestation result key each snapshot target above copies,
# unchanged -- an attestation's own "positions"/"orders"/"trades" rows ARE
# the canonical snapshot shape, so there is no key-renaming step here the
# way raw connector_response derivation sometimes needs.
_ATTESTED_TARGET_SOURCE_KEY: dict[str, str] = {
    "/snapshot/positions": "positions",
    "/snapshot/cash_pct": "cash_pct",
    "/snapshot/position_count": "position_count",
    "/snapshot/open_orders": "orders",
    "/snapshot/trades": "trades",
}
# A raw-value snapshot field an attested portfolio must never carry -- even
# a host-supplied one with no evidence binding at all, since nothing else
# requires or checks it once /snapshot/net_liquidation_value and
# /snapshot/cash stop being required targets for this cycle.
ATTESTED_PORTFOLIO_FORBIDDEN_SNAPSHOT_FIELDS = (
    "net_liquidation_value", "cash",
)


def attested_snapshot_value(target_path: str, result: Mapping[str, Any]) -> Any:
    """The value one snapshot target copies from an attestation result."""
    return result.get(_ATTESTED_TARGET_SOURCE_KEY[target_path])


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _scan_forbidden_keys(value: Any, *, path: str) -> list[str]:
    hits: list[str] = []
    if isinstance(value, Mapping):
        for key, item in value.items():
            key_text = str(key)
            child_path = f"{path}/{key_text}"
            if any(
                token in key_text.lower()
                for token in FORBIDDEN_KEY_SUBSTRINGS
            ):
                hits.append(child_path)
            hits.extend(_scan_forbidden_keys(item, path=child_path))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            hits.extend(_scan_forbidden_keys(item, path=f"{path}/{index}"))
    return hits


def _field_issues(
    row: Any,
    *,
    required: frozenset,
    optional: frozenset,
    label: str,
) -> list[str]:
    if not isinstance(row, Mapping):
        return [f"{label}:not_object"]
    allowed = required | optional
    reasons = [
        f"{label}:unknown_field:{key}" for key in sorted(set(row) - allowed)
    ]
    reasons.extend(
        f"{label}:missing_field:{key}" for key in sorted(required - set(row))
    )
    return reasons


def _validate_identifier(row: Mapping[str, Any], *, label: str, field: str) -> list[str]:
    value = row.get(field)
    return (
        [] if isinstance(value, str) and value.strip()
        else [f"{label}:{field}_invalid"]
    )


def _validate_conid(row: Mapping[str, Any], *, label: str) -> list[str]:
    if "conid" not in row:
        return []
    conid = row.get("conid")
    if isinstance(conid, bool) or not isinstance(conid, (str, int)):
        return [f"{label}:conid_invalid"]
    if isinstance(conid, str) and not conid.strip():
        return [f"{label}:conid_invalid"]
    return []


def _validate_position(index: int, row: Any) -> list[str]:
    label = f"position:{index}"
    reasons = _field_issues(
        row, required=_POSITION_REQUIRED, optional=_POSITION_OPTIONAL,
        label=label,
    )
    if not isinstance(row, Mapping):
        return reasons
    reasons.extend(_validate_identifier(row, label=label, field="symbol"))
    reasons.extend(_validate_identifier(row, label=label, field="asset_class"))
    reasons.extend(_validate_conid(row, label=label))
    if row.get("side") not in ("long", "short"):
        reasons.append(f"{label}:side_invalid")
    weight_pct = row.get("weight_pct")
    # A percent of net liquidation (#946): over 100 is a raw market value,
    # an account figure, never a weight.
    if not _is_number(weight_pct) or not 0 <= weight_pct <= 100:
        reasons.append(f"{label}:weight_pct_invalid")
    reasons.extend(
        f"{label}:forbidden_key:{key}"
        for key in _POSITION_FORBIDDEN
        if key in row
    )
    return reasons


def _validate_order(index: int, row: Any) -> list[str]:
    label = f"order:{index}"
    reasons = _field_issues(
        row, required=_ORDER_REQUIRED, optional=_ORDER_OPTIONAL, label=label,
    )
    if not isinstance(row, Mapping):
        return reasons
    reasons.extend(_validate_identifier(row, label=label, field="order_id"))
    reasons.extend(_validate_identifier(row, label=label, field="symbol"))
    reasons.extend(_validate_identifier(row, label=label, field="order_type"))
    reasons.extend(_validate_identifier(row, label=label, field="status"))
    reasons.extend(_validate_conid(row, label=label))
    if row.get("side") not in ("BUY", "SELL"):
        reasons.append(f"{label}:side_invalid")
    if not _is_number(row.get("quantity")):
        reasons.append(f"{label}:quantity_invalid")
    return reasons


def _validate_trade(index: int, row: Any) -> list[str]:
    label = f"trade:{index}"
    reasons = _field_issues(
        row, required=_TRADE_REQUIRED, optional=_TRADE_OPTIONAL, label=label,
    )
    if not isinstance(row, Mapping):
        return reasons
    reasons.extend(_validate_identifier(row, label=label, field="trade_id"))
    reasons.extend(_validate_identifier(row, label=label, field="symbol"))
    reasons.extend(_validate_conid(row, label=label))
    if row.get("side") not in ("BUY", "SELL"):
        reasons.append(f"{label}:side_invalid")
    if not _is_number(row.get("quantity")):
        reasons.append(f"{label}:quantity_invalid")
    trade_time = row.get("trade_time")
    parsed = (
        parse_iso_timestamp(trade_time)
        if isinstance(trade_time, str)
        else None
    )
    if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
        reasons.append(f"{label}:trade_time_invalid")
    return reasons


def _validate_schema_version(result: Mapping[str, Any]) -> list[str]:
    return (
        []
        if result.get("attestation_schema_version") == ATTESTATION_SCHEMA_VERSION
        else ["schema_version_invalid"]
    )


def _validate_portfolio(result: Any) -> list[str]:
    attention = (
        isinstance(result, Mapping)
        and result.get("attestation_schema_version")
        == PORTFOLIO_ATTENTION_SCHEMA_VERSION
    )
    reasons = _field_issues(
        result,
        required=(
            _PORTFOLIO_ATTENTION_FIELDS if attention else _PORTFOLIO_FIELDS
        ),
        optional=frozenset(),
        label="attestation",
    )
    if not isinstance(result, Mapping):
        return reasons
    if attention:
        if result.get("positions_scope") != ATTENTION_POSITIONS_SCOPE:
            reasons.append("positions_scope_invalid")
    else:
        reasons.extend(_validate_schema_version(result))
    position_count = result.get("position_count")
    if (
        not isinstance(position_count, int)
        or isinstance(position_count, bool)
        or position_count < 0
    ):
        reasons.append("position_count_invalid")
        position_count = None
    if not _is_number(result.get("cash_pct")):
        reasons.append("cash_pct_invalid")
    positions = result.get("positions")
    if not isinstance(positions, list):
        reasons.append("positions_not_list")
    else:
        if attention:
            if position_count is not None and len(positions) > position_count:
                reasons.append("positions_exceed_position_count")
            if len(positions) > ATTENTION_POSITIONS_MAX:
                reasons.append("attention_positions_over_max")
        elif position_count is not None and position_count != len(positions):
            reasons.append("position_count_mismatch")
        for index, row in enumerate(positions):
            reasons.extend(_validate_position(index, row))
    reasons.extend(
        f"forbidden_key:{path}"
        for path in _scan_forbidden_keys(result, path="")
    )
    return sorted(set(reasons))


def _validate_orders(result: Any) -> list[str]:
    reasons = _field_issues(
        result, required=_ORDER_WRAPPER_FIELDS, optional=frozenset(),
        label="attestation",
    )
    if not isinstance(result, Mapping):
        return reasons
    reasons.extend(_validate_schema_version(result))
    orders = result.get("orders")
    if not isinstance(orders, list):
        reasons.append("orders_not_list")
    else:
        for index, row in enumerate(orders):
            reasons.extend(_validate_order(index, row))
    reasons.extend(
        f"forbidden_key:{path}"
        for path in _scan_forbidden_keys(result, path="")
    )
    return sorted(set(reasons))


def _validate_trades(result: Any) -> list[str]:
    reasons = _field_issues(
        result, required=_TRADE_WRAPPER_FIELDS, optional=frozenset(),
        label="attestation",
    )
    if not isinstance(result, Mapping):
        return reasons
    reasons.extend(_validate_schema_version(result))
    trades = result.get("trades")
    if not isinstance(trades, list):
        reasons.append("trades_not_list")
    else:
        for index, row in enumerate(trades):
            reasons.extend(_validate_trade(index, row))
    reasons.extend(
        f"forbidden_key:{path}"
        for path in _scan_forbidden_keys(result, path="")
    )
    return sorted(set(reasons))


def validate_attestation_shape(producer: str, result: Any) -> list[str]:
    """Reason codes for one producer's attestation ``call.result``.

    Empty means the shape is valid. Codes never include the
    ``account_attestation_invalid:<producer>:`` prefix -- every caller adds
    that itself, matching how it already reports its own other refusals.
    """
    if producer == "portfolio":
        return _validate_portfolio(result)
    if producer == "account_orders":
        return _validate_orders(result)
    if producer == "account_trades":
        return _validate_trades(result)
    return ["unsupported_producer"]
