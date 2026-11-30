"""Whether a staged option limit sits on a price tick IBKR can accept.

Run cycle-20261028T140116Z-syn16 staged a QKVQ covered call at
limit_price 32.725; IBKR rejects or adjusts an off-tick limit at transmit
time, so the operator had to fix it by hand. US equity options tick 0.01
below 3.00 and 0.05 from 3.00 for Penny Program classes (0.05 and 0.10 for
others); Eurex equity options and option combos tick 0.01.
prompts/host-task.md has the host round toward mid to a valid tick and take
a roll's net from rollCheck (0.01).

Only what no regime allows is flagged: an option or combo limit that is not
a whole cent, or a US single option limit at or above 3.00 that is not a
multiple of 0.05 (US: a ``contract_id_ex`` routed SMART or to a US options
exchange). Shares and unreadable contracts are not checked. Staged intake
warns ``limit_off_tick`` (nothing dropped, never a refusal) and the decision
card says ``limit_tick`` "limit not on a valid tick: round before
transmitting".
"""
from __future__ import annotations

import math
from typing import Any, Mapping

from .decision_rules import instruction_legs, parse_leg

OFF_TICK_CODE = "limit_off_tick"
CARD_NOTE = "limit not on a valid tick: round before transmitting"
US_NICKEL_FROM = 3.0
_US_ROUTES = frozenset({
    "SMART", "CBOE", "CBOE2", "AMEX", "ISE", "PHLX", "BOX", "MIAX", "PEARL",
    "NASDAQOM", "BATS", "EDGX", "PSE",
})
# Float noise from the host's arithmetic (1.0999999999999996) is on tick.
_TOLERANCE = 1e-6


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _off(price: float, ticks_per_unit: int) -> bool:
    units = price * ticks_per_unit
    return abs(units - round(units)) > _TOLERANCE


def limit_off_tick(decision: Any) -> bool | None:
    """``None`` when ``decision.instruction`` has no finite limit_price on an
    option or combo; else whether that limit is certainly off tick."""
    instruction = (decision.get("instruction")
                   if isinstance(decision, Mapping) else None)
    if not isinstance(instruction, Mapping):
        return None
    limit = instruction.get("limit_price")
    if (isinstance(limit, bool) or not isinstance(limit, (int, float))
            or not math.isfinite(limit)):
        return None
    contract = _text(instruction.get("contract_id_ex"))
    combo = (_text(instruction.get("action")).upper() == "ROLL"
             or contract.startswith("0;;;")
             or len(instruction_legs(instruction)) > 1)
    if not combo and parse_leg(instruction)["option"] is not True:
        return None
    price = abs(float(limit))
    if _off(price, 100):
        return True
    route = contract.rpartition("@")[2].upper() if "@" in contract else ""
    return (not combo and route in _US_ROUTES and price >= US_NICKEL_FROM
            and _off(price, 20))


def off_tick_warnings(data: Any) -> tuple[str, ...]:
    """``(OFF_TICK_CODE,)`` when the cycle's decision limit is off tick."""
    decision = data.get("decision") if isinstance(data, Mapping) else None
    return (OFF_TICK_CODE,) if limit_off_tick(decision) else ()


__all__ = [
    "CARD_NOTE",
    "OFF_TICK_CODE",
    "US_NICKEL_FROM",
    "limit_off_tick",
    "off_tick_warnings",
]
