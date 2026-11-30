"""Admission strips the operator's held quantities and account values from
host text (gated revision held_quantity_text, #416 privacy incident
2026-10-29; account values added the same night).

Host research rows written by the cycle-20260925T181622Z-syn02 candidates
carried the operator's own share count of a held name ("... against the
existing <n>-share position?") and every later candidate copied it from
FEEDBACK. The Mac now redacts what it publishes (runtime/held_quantities.py);
this revision stops the host's own text from entering the journal.

For a cycle whose effective ``as_of`` is strictly after
``HELD_QUANTITY_TEXT_EFFECTIVE_AT`` AND while operator/cutover_activation.json
lists the revision active (docs/CUTOVER_ACTIVATION.md), validate_input adds
the QUALITY code ``held_quantity_text:<JSON pointer>`` for every host-written
string that holds a held quantity or an account value (the matcher of
runtime/held_quantities.py: the private book's quantities and money figures
when the executor can read it, held and account wording always), and the
quarantine handler replaces the figure with ``[held quantity]`` or
``[account value]`` in place (action ``repaired:held_quantity:<pointer>``).
Nothing is refused and nothing else changes. Evidence and account containers
(snapshots, evidence calls, tool results, instruction rows) are not host
prose and are skipped: the account-data backstop covers them.

A fallback executor without the private book applies the held-phrasing rule
only, so a bare number equal to a holding is stripped on the Mac alone.
Before activation, and after a rollback, admission is unchanged byte for
byte. No runtime imports at module load besides ``timestamps``,
``cutover_activation`` and ``held_quantities``.
"""
from __future__ import annotations

from typing import Any, Mapping

from .cutover_activation import revision_active
from .held_quantities import (
    Held, PLACEHOLDER, held_pointers, load_held, redact_text,
)
from .timestamps import effective_as_of, parse_iso_timestamp

HELD_QUANTITY_TEXT_EFFECTIVE_AT = "2026-10-31T00:00:00Z"
REVISION_ID = "held_quantity_text"
CODE = "held_quantity_text"
# Not host prose: evidence, account containers and instruction rows.
SKIP_KEYS = frozenset({
    "snapshot", "ex_ante_snapshot", "evidence_calls", "tool_calls", "result",
    "results", "response", "raw", "order_instructions",
    "order_instruction_activity", "instruction_lifecycle_updates",
    "instruction_reconciliations", "instruction", "tool_manifest_report",
    "account_summary", "account_balances", "portfolio_mechanics",
})
_SYMBOL_KEYS = ("symbol", "underlying", "instrument", "ticker")


def held_quantity_text_applies(data: Any) -> bool:
    """True when this cycle's effective as_of is strictly after the cutover
    and the revision is active then. A missing, unparseable or naive as_of
    stays on the pre-cutover side."""
    value = effective_as_of(data) if isinstance(data, Mapping) else None
    observed = parse_iso_timestamp(value) if isinstance(value, str) else None
    cutover = parse_iso_timestamp(HELD_QUANTITY_TEXT_EFFECTIVE_AT)
    return (
        observed is not None and observed.tzinfo is not None
        and cutover is not None and observed > cutover
        and revision_active(REVISION_ID, observed,
                            HELD_QUANTITY_TEXT_EFFECTIVE_AT)
    )


def _prose(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _prose(child) for key, child in value.items()
                if key not in SKIP_KEYS}
    if isinstance(value, list):
        return [_prose(child) for child in value]
    return value


def held_quantity_errors(data: Mapping[str, Any],
                         held: Held | None = None) -> list[str]:
    """QUALITY codes for host text holding a held quantity, when the
    revision applies to this cycle. Never raises."""
    if not isinstance(data, Mapping) or not held_quantity_text_applies(data):
        return []
    try:
        pointers = held_pointers(_prose(data), load_held() if held is None
                                 else held)
    except Exception:  # noqa: BLE001 - a privacy filter never sinks admission
        return []
    return sorted(f"{CODE}:{pointer}" for pointer in pointers)


def quarantine(data: dict[str, Any], parts: list[str]) -> str | None:
    """Replace the held quantity in the string the code points at; None
    when that string no longer holds one (replay drops nothing)."""
    pointer = ":".join(parts[1:])
    tokens = pointer.split("/")[1:]
    if not tokens or tokens[0] in SKIP_KEYS:
        return None
    node: Any = data
    symbols: tuple[str, ...] = ()
    for token in tokens[:-1]:
        if isinstance(node, Mapping):
            names = tuple(str(node.get(key)) for key in _SYMBOL_KEYS
                          if isinstance(node.get(key), str))
            symbols = names or symbols
            node = node.get(token)
        elif isinstance(node, list) and token.isdigit() and int(token) < len(node):
            node = node[int(token)]
        else:
            return None
    last = tokens[-1]
    if isinstance(node, Mapping):
        names = tuple(str(node.get(key)) for key in _SYMBOL_KEYS
                      if isinstance(node.get(key), str))
        symbols = names or symbols
        current = node.get(last)
    elif isinstance(node, list) and last.isdigit() and int(last) < len(node):
        current = node[int(last)]
    else:
        return None
    if not isinstance(current, str):
        return None
    text, replaced = redact_text(current, load_held(), symbols)
    if not replaced:
        return None
    if isinstance(node, list):
        node[int(last)] = text
    else:
        node[last] = text
    return f"repaired:held_quantity:{pointer}"


__all__ = [
    "CODE", "HELD_QUANTITY_TEXT_EFFECTIVE_AT", "PLACEHOLDER", "REVISION_ID",
    "SKIP_KEYS", "held_quantity_errors", "held_quantity_text_applies",
    "quarantine",
]
