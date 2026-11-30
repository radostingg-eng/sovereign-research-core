"""Verify lifecycle position-presence claims against the Mac's private book.

The host publishes neither the raw IBKR response nor the book's quantities.
The SHA-256 commits to the response it read; without that private response
the Mac checks presence, not the hash's preimage.
"""
from __future__ import annotations

from pathlib import Path
import re
import sqlite3
from typing import Any, Mapping

from .instruction_account_match import contract_identity
from .timestamps import effective_as_of, parse_iso_timestamp

FIELDS = frozenset({"contract_id", "presence", "observed_at", "raw_sha256"})
POSITION_TOOLS = frozenset({
    "get_account_positions", "get_account_summary_and_positions",
})
SHA256 = re.compile(r"[a-f0-9]{64}\Z")


def _position_tool(value: Any) -> bool:
    return isinstance(value, str) and any(
        value.strip().lower().replace(" ", "_").endswith(name)
        for name in POSITION_TOOLS)


def _book_presence(contract_id: str, observed_at: Any,
                   root: Path | None = None) -> bool | None:
    import importlib.util

    try:
        installed = importlib.util.find_spec("ops.book_reconcile") is not None
    except ModuleNotFoundError:
        installed = False
    if not installed:  # shared core: no private book reader, presence unknown
        return None
    from ops import book_reconcile as br
    from .held_quantities import private_root

    tables = br.load_tables((root or private_root()) / "book.sqlite")
    if tables is None:
        return None
    snapshots = br.snapshots_by_date(tables.get("position_snapshots") or ())
    dates = [day for day in snapshots if br.close_of(day) <= observed_at]
    if not dates:
        return None
    day = max(dates)
    if observed_at - br.close_of(day) > br.MAX_LAG:
        return None
    snapshot = snapshots[day]
    accounts = {account for account, _conid in snapshot}
    if len(accounts) != 1:
        return None
    lag = br.lag_between(snapshot, br.flex_events(tables), day, observed_at,
                         accounts)
    states = [
        any(conid == contract_id and abs(quantity) > br.EPS
            for (_account, conid), (_contract, quantity) in state.items())
        for state in lag.states
    ]
    return states[0] if states and len(set(states)) == 1 else None


def position_projection_errors(data: Any, *, root: Path | None = None) -> list[str]:
    """Only position reads used as lifecycle evidence need this projection."""
    if not isinstance(data, Mapping):
        return []
    rows = data.get("instruction_lifecycle_updates")
    if not isinstance(rows, list):
        return []
    as_of = parse_iso_timestamp(effective_as_of(data))
    errors = []
    for index, row in enumerate(rows):
        evidence = row.get("evidence") if isinstance(row, Mapping) else None
        if not isinstance(evidence, list):
            continue
        for evidence_index, item in enumerate(evidence):
            if not isinstance(item, Mapping):
                continue
            call = item.get("call")
            if not any(_position_tool(action) for action in (
                    item.get("tool"), item.get("action"),
                    call.get("action") if isinstance(call, Mapping) else None)):
                continue
            label = f"lifecycle_position_projection:{index}:{evidence_index}"
            projection = item.get("result")
            if not isinstance(projection, Mapping) or set(projection) != FIELDS:
                errors.append(f"{label}:invalid_shape")
                continue
            identity = contract_identity(projection["contract_id"])
            observed = parse_iso_timestamp(projection["observed_at"])
            if (identity is None or identity[0] != "single"
                    or projection["presence"] not in ("present", "absent")
                    or observed is None or observed.tzinfo is None
                    or as_of is None or as_of.tzinfo is None
                    or observed > as_of
                    or not isinstance(projection["raw_sha256"], str)
                    or SHA256.fullmatch(projection["raw_sha256"]) is None):
                errors.append(f"{label}:invalid_fields")
                continue
            try:
                present = _book_presence(identity[1], observed, root)
            except (OSError, ValueError, sqlite3.Error):
                present = None
            if present is None:
                errors.append(f"{label}:book_unavailable")
            elif present != (projection["presence"] == "present"):
                errors.append(f"{label}:book_disagrees")
    return errors
