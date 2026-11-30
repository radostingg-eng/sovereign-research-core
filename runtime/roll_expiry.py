"""Which expiry a roll's new leg took, as the host stated it.

OPERATOR_PREFERENCES.md "Roll expiry" (operator 2026-10-28, on rolls 102 to
104: "I would have probably gone for the furthest expiration"): a roll's new
leg defaults to the furthest listed expiry that meets the roll rules, and
prompts/host-task.md EXPIRING ITM ROLLS step 2 has the decision say
"furthest listed expiry" or "nearer than furthest: <reason>". The choice is
the host's; the Mac only reads which one it stated.

Staged intake warns ``roll_expiry_choice_unstated`` (nothing dropped, never a
refusal) on a ROLL whose ``rationale_one_line`` and ``decision.rationale``
say neither, and the decision card shows ``expiry_choice``.
"""
from __future__ import annotations

import re
from typing import Any, Mapping

FURTHEST_PHRASE = "furthest listed expiry"
NEARER_PHRASE = "nearer than furthest"
UNSTATED_CODE = "roll_expiry_choice_unstated"
FURTHEST = "furthest listed"
NOT_STATED = "not stated"
MAX_REASON_CHARS = 80
_REASON_END = re.compile(r";|\.(?:\s|$)")


def _text(value: Any) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def expiry_choice(decision: Any) -> str | None:
    """``None`` unless ``decision.instruction`` is a ROLL; else
    ``"furthest listed"``, ``"nearer than furthest (<reason>)"`` or
    ``"not stated"``, from ``rationale_one_line`` first, then
    ``decision.rationale``."""
    if not isinstance(decision, Mapping):
        return None
    instruction = decision.get("instruction")
    if (not isinstance(instruction, Mapping)
            or _text(instruction.get("action")).upper() != "ROLL"):
        return None
    for text in (_text(instruction.get("rationale_one_line")),
                 _text(decision.get("rationale"))):
        lower = text.lower()
        at = lower.find(NEARER_PHRASE)
        if at >= 0:
            rest = text[at + len(NEARER_PHRASE):].lstrip(" :,-")
            reason = _REASON_END.split(rest, maxsplit=1)[0].strip()
            reason = reason[:MAX_REASON_CHARS].rstrip()
            return (f"{NEARER_PHRASE} ({reason})" if reason
                    else NEARER_PHRASE)
        if FURTHEST_PHRASE in lower:
            return FURTHEST
    return NOT_STATED


def unstated_warnings(data: Any) -> tuple[str, ...]:
    """``(UNSTATED_CODE,)`` for a ROLL decision that names no expiry choice."""
    decision = data.get("decision") if isinstance(data, Mapping) else None
    return (UNSTATED_CODE,) if expiry_choice(decision) == NOT_STATED else ()


__all__ = [
    "FURTHEST",
    "FURTHEST_PHRASE",
    "NEARER_PHRASE",
    "NOT_STATED",
    "UNSTATED_CODE",
    "expiry_choice",
    "unstated_warnings",
]
