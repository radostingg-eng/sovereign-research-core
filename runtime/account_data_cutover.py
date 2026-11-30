"""Admission backstop for the no-account-data boundary (effective-dated).

prompts/host-task.md PRIVATE BOOK: detail about the operator's
own account must not appear anywhere in the candidate, except the
instruction the run stages or replaces (``decision.instruction`` with its
legs, ``order_instruction_activity``), the saved-instructions read
(``order_instructions``, ``snapshot.order_instructions`` and the
``saved_instructions`` evidence row) and the value-free strict-core account
evidence the STRICT-CORE HELPERS build (runtime/account_attestation.py).
Lifecycle evidence is not an instruction term: a positions read there must
carry only a contract-presence projection (runtime/lifecycle_position_projection.py).
The host commits its candidate straight to the repository, so admission cannot
stop the publication; it can refuse, so the host learns, and staging erases
the refused bytes instead of archiving them in the tracked tree a second
time (the same treatment as an unredacted credential).

For a cycle whose effective ``as_of`` is strictly after
``ACCOUNT_DATA_CUTOVER_AT`` every structured field outside those exceptions
is checked, and each hit refuses the cycle with
``private_account_data_published:<kind>:<JSON pointer>`` (at most
``MAX_REPORTED`` pointers, then ``private_account_data_published:truncated:
<more>``):

  * ``account_id``: an account identifier key (``account_id``, ``acctId``,
    ``account_number``, ...) holding a value with a nonzero digit, anywhere;
  * ``account_value``: an IBKR account-summary field (``net_liquidation``,
    ``buying_power``, ``available_funds``, ``excess_liquidity``,
    ``cash_balance``, ``unrealized_pnl``, ...) holding a nonzero value,
    anywhere; and, inside an account container, a key the attestation
    contract forbids (``FORBIDDEN_KEY_SUBSTRINGS``: price, cost, value,
    balance, account, margin, ...) or the raw ``cash`` and
    ``net_liquidation_value`` fields (``ATTESTED_PORTFOLIO_FORBIDDEN_
    SNAPSHOT_FIELDS``) holding a nonzero value;
  * ``position_quantity``: inside an account container, a nonzero
    ``quantity``/``position``/``qty``/``contracts`` of a position row (an
    item of a ``positions`` or ``*_positions`` list).

Account containers are structured reads of the operator's account: the top
level ``snapshot``, the result of an evidence row whose producer is
``portfolio``, ``account_orders`` or ``account_trades``, the result of any
tool call whose action is an IBKR account read (``get_account_positions``,
``get_account_balances``, ``get_account_summary``, ``get_portfolio``, or
any IBKR tool or action naming positions, the account, the portfolio or
balances)
and a ``portfolio_*_snapshot``, ``portfolio_mechanics``, ``account_summary``
or ``account_balances`` object. Order and trade quantities, ``cash_pct``,
``position_count`` and ``weight_pct`` are what the helpers publish and are
never flagged. A zero, an empty string or a value without a nonzero digit is
not data. Prose (rationale, findings, notes) is out of scope: no field name
says that a sentence describes the operator's account.

Pre-cutover cycles keep today's rules byte for byte: every pass re-admits
history that is not finalized yet (including the legacy files that still
carry these fields, docs/PRIVACY_LEGACY_ARTIFACTS.md), so the gate reads the
cycle's own ``as_of``, never the wall clock. The module global is read at
call time so tests can patch it.
"""
from __future__ import annotations

from datetime import datetime
import math
from typing import Any, Iterator, Mapping

from .account_attestation import (
    ATTESTED_PORTFOLIO_FORBIDDEN_SNAPSHOT_FIELDS, FORBIDDEN_KEY_SUBSTRINGS,
)
from .cutover_activation import revision_active
from .timestamps import effective_as_of, parse_iso_timestamp

ACCOUNT_DATA_CUTOVER_AT = "2026-10-31T00:00:00Z"
PRIVATE_ACCOUNT_DATA_CODE = "private_account_data_published"
ACCOUNT_ID = "account_id"
ACCOUNT_VALUE = "account_value"
POSITION_QUANTITY = "position_quantity"
TRUNCATED = "truncated"
MAX_REPORTED = 10

_INSTRUCTION_ROOTS = (
    "/decision/instruction", "/order_instruction_activity",
    "/order_instructions", "/snapshot/order_instructions",
    "/evidence_calls",
)
_ACCOUNT_PRODUCERS = frozenset({
    "portfolio", "account_orders", "account_trades",
})
_ACCOUNT_READ_ACTIONS = frozenset({
    "get_account_positions", "get_account_balances", "get_account_summary",
    "get_account_summary_and_positions", "get_portfolio",
    "portfolio_snapshot", "get_account_orders", "get_account_trades",
})
_POSITION_READ_ACTIONS = frozenset({
    "get_account_positions", "get_account_summary_and_positions",
})
_ACCOUNT_READ_WORDS = ("position", "account", "portfolio", "balance")
_ACCOUNT_CONTAINER_KEYS = frozenset({
    "portfolio_mechanics", "account_summary", "account_balances",
})
# Normalized (lowercase, letters and digits only) key names.
_ACCOUNT_ID_KEYS = frozenset({
    "accountid", "acctid", "accountnumber", "accountno", "accountcode",
    "ibkraccount", "ibkraccountid",
})
_ACCOUNT_VALUE_KEYS = frozenset({
    "netliquidation", "netliquidationvalue", "nlv", "buyingpower",
    "availablefunds", "excessliquidity", "cashbalance", "totalcashvalue",
    "totalcashbalance", "settledcash", "accruedcash", "equitywithloanvalue",
    "grosspositionvalue", "maintmarginreq", "maintenancemargin",
    "maintenancemarginreq", "initmarginreq", "initialmargin",
    "initialmarginreq", "fullinitmarginreq", "fullmaintmarginreq",
    "lookaheadexcessliquidity", "lookaheadavailablefunds", "unrealizedpnl",
    "realizedpnl", "dailypnl",
})
_POSITION_SIZE_KEYS = frozenset({"quantity", "position", "qty", "contracts"})


def _aware(value: Any) -> datetime | None:
    parsed = parse_iso_timestamp(value) if isinstance(value, str) else None
    if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed


def account_data_cutover_applies(data: Any) -> bool:
    """True when this cycle's effective as_of is strictly after the cutover.

    A missing, unparseable or naive as_of stays on the pre-cutover side.
    """
    observed = (_aware(effective_as_of(data))
                if isinstance(data, Mapping) else None)
    cutover = _aware(ACCOUNT_DATA_CUTOVER_AT)
    return (observed is not None and cutover is not None and observed > cutover
            and revision_active("account_data", observed,
                                ACCOUNT_DATA_CUTOVER_AT))


def _normalized(key: str) -> str:
    return "".join(char for char in key.lower() if char.isalnum())


def _carries(value: Any) -> bool:
    """A nonzero number, a string with a nonzero digit, or a container
    holding one."""
    if value is None or isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return math.isfinite(value) and value != 0
    if isinstance(value, str):
        return any(char in "123456789" for char in value)
    if isinstance(value, Mapping):
        return any(_carries(item) for item in value.values())
    if isinstance(value, list):
        return any(_carries(item) for item in value)
    return False


def _token(key: Any) -> str:
    return str(key).replace("~", "~0").replace("/", "~1")


def _account_read(row: Mapping[str, Any]) -> bool:
    """An evidence row of an account producer, or a tool call whose action
    (or MCP tool name) is an IBKR account read."""
    if str(row.get("producer", "")).strip() in _ACCOUNT_PRODUCERS:
        return True
    call = row.get("call")
    actions = [row.get("action"), row.get("tool")]
    if isinstance(call, Mapping):
        actions.append(call.get("action"))
    texts = [str(action or "").strip().lower().replace(" ", "_")
             for action in actions]
    if any(text in _ACCOUNT_READ_ACTIONS or any(
            text.endswith(f"__{name}") for name in _ACCOUNT_READ_ACTIONS)
            for text in texts):
        return True
    # Any other IBKR read of positions, the account, the portfolio or its
    # balances ("ibkr.positions").
    joined = " ".join(texts)
    return "ibkr" in joined and any(
        word in joined for word in _ACCOUNT_READ_WORDS)


def _position_read(row: Mapping[str, Any]) -> bool:
    call = row.get("call")
    actions = [row.get("action"), row.get("tool")]
    if isinstance(call, Mapping):
        actions.append(call.get("action"))
    return any(
        str(action or "").strip().lower().replace(" ", "_").endswith(name)
        for action in actions for name in _POSITION_READ_ACTIONS)


def _hits(
    value: Any, pointer: str, *, account: bool, position_row: bool = False,
    reads_account: bool = False,
) -> Iterator[tuple[str, str]]:
    if isinstance(value, list):
        for index, item in enumerate(value):
            yield from _hits(item, f"{pointer}/{index}", account=account,
                             position_row=position_row,
                             reads_account=reads_account)
        return
    if not isinstance(value, Mapping):
        return
    reads_account = reads_account or _account_read(value)
    reads_positions = _position_read(value)
    for key, child in value.items():
        text = str(key)
        lower = text.lower()
        normalized = _normalized(text)
        child_pointer = f"{pointer}/{_token(text)}"
        kind = None
        if normalized in _ACCOUNT_ID_KEYS:
            kind = ACCOUNT_ID
        elif normalized in _ACCOUNT_VALUE_KEYS:
            kind = ACCOUNT_VALUE
        elif account and (
                lower in ATTESTED_PORTFOLIO_FORBIDDEN_SNAPSHOT_FIELDS
                or any(token in lower for token in FORBIDDEN_KEY_SUBSTRINGS)):
            kind = ACCOUNT_ID if "account" in lower else ACCOUNT_VALUE
        elif account and position_row and lower in _POSITION_SIZE_KEYS:
            kind = POSITION_QUANTITY
        if kind is not None:
            if _carries(child):
                yield kind, child_pointer
            continue
        instruction_terms = (
            pointer.startswith(_INSTRUCTION_ROOTS)
            or child_pointer.startswith(_INSTRUCTION_ROOTS)
            or str(value.get("producer", "")) == "saved_instructions"
        )
        child_account = (
            account and child_pointer != "/snapshot/order_instructions"
        ) or (
            child_pointer == "/snapshot"
            or (reads_account and text == "result")
            or (instruction_terms and (
                lower == "positions" or lower.endswith("_positions")))
            or lower in _ACCOUNT_CONTAINER_KEYS
            or (lower.startswith("portfolio_") and lower.endswith("_snapshot"))
        )
        yield from _hits(
            child, child_pointer, account=child_account,
            position_row=child_account and isinstance(child, list) and (
                lower == "positions" or lower.endswith("_positions")
                or (lower == "result" and reads_positions)),
            # An account producer's call wrapper holds its result.
            reads_account=reads_account and text == "call",
        )


def private_account_data_paths(data: Any) -> list[tuple[str, str]]:
    """``(kind, JSON pointer)`` of every private account field in ``data``
    outside the documented exceptions, sorted (module docstring). Ignores
    the cutover: ops and tests may scan any document."""
    if not isinstance(data, Mapping):
        return []
    return sorted(set(_hits(data, "", account=False)))


def private_account_data_errors(data: Any) -> list[str]:
    """``private_account_data_published:<kind>:<pointer>`` per hit of a
    post-cutover cycle (INTEGRITY: refuses), else ``[]``."""
    if not account_data_cutover_applies(data):
        return []
    found = private_account_data_paths(data)
    errors = [
        f"{PRIVATE_ACCOUNT_DATA_CODE}:{kind}:{pointer}"
        for kind, pointer in found[:MAX_REPORTED]
    ]
    if len(found) > MAX_REPORTED:
        errors.append(f"{PRIVATE_ACCOUNT_DATA_CODE}:{TRUNCATED}:"
                      f"{len(found) - MAX_REPORTED}")
    from .lifecycle_position_projection import position_projection_errors
    errors.extend(position_projection_errors(data))
    return errors


__all__ = [
    "ACCOUNT_DATA_CUTOVER_AT",
    "PRIVATE_ACCOUNT_DATA_CODE",
    "account_data_cutover_applies",
    "private_account_data_errors",
    "private_account_data_paths",
]
