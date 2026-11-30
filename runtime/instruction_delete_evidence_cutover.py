"""A host delete proved by its own call and read-back (gated revision).

Incident 2026-10-29 (cycle-20261029T165518Z-syn20): the run listed
QXVY instruction 100, deleted it (``delete_order_instruction`` returned
``{}``, as the IBKR connector does) and listed the saved instructions again
without it. Its lifecycle row to ``deleted`` cited that call and that read,
but under the connector's own names (``delete_order_instruction``,
``get_order_instructions``), and validate_input's explicit-evidence check
(``instruction_deletion_requires_explicit_evidence``) only matches the words
``delete order instruction`` or ``operator confirmation`` in an evidence
item's ``tool``. The cycle was refused although the deletion was proved.

For a cycle whose effective ``as_of`` is strictly after
``INSTRUCTION_DELETE_EVIDENCE_EFFECTIVE_AT`` AND while
operator/cutover_activation.json lists the revision active
(docs/CUTOVER_ACTIVATION.md), a ``deleted`` row's evidence is explicit when

  * an evidence item's tool names the delete or an operator confirmation in
    any spelling (underscores, hyphens and a connector prefix such as
    ``mcp__Interactive_Brokers__IBKR___`` read as words, the way
    tool_inventory.normalize_action_name reads action names); or
  * the cycle's own ``order_instruction_activity`` deletes that instruction
    id and a later get in it lists the saved instructions without the id:
    the call plus the read-back is the proof, whatever the delete returned.

The fresh-connector-state check still refuses a row whose instruction this
cycle's listing still shows. Before activation, and after a rollback,
today's rule holds byte for byte. The module global is read at call time so
tests can patch it. Module-load imports are ``timestamps`` and
``cutover_activation`` only.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping

from .cutover_activation import revision_active
from .timestamps import effective_as_of, parse_iso_timestamp

INSTRUCTION_DELETE_EVIDENCE_EFFECTIVE_AT = "2026-11-01T00:00:00Z"
REVISION_ID = "instruction_delete_evidence"
DELETE_WORDS = "delete order instruction"
OPERATOR_WORDS = "operator confirmation"
_ID_FIELDS = ("id", "instruction_id", "order_instruction_id")


def _aware(value: Any) -> datetime | None:
    parsed = parse_iso_timestamp(value) if isinstance(value, str) else None
    if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def instruction_delete_evidence_applies(data: Any) -> bool:
    """True when this cycle's effective as_of is strictly after the
    eligibility and the revision is active then."""
    value = effective_as_of(data) if isinstance(data, Mapping) else None
    observed = _aware(value)
    eligible = _aware(INSTRUCTION_DELETE_EVIDENCE_EFFECTIVE_AT)
    return (
        observed is not None and eligible is not None and observed > eligible
        and revision_active(REVISION_ID, observed,
                            INSTRUCTION_DELETE_EVIDENCE_EFFECTIVE_AT)
    )


def tool_words(value: Any) -> str:
    """A tool name as words: lower case, ``_`` and ``-`` as spaces."""
    text = re.sub(r"[_\-]+", " ", str(value or "").lower())
    return " ".join(text.split())


def _id(value: Any) -> str:
    return str(value).strip() if isinstance(value, (str, int)) and not \
        isinstance(value, bool) else ""


def _listing(result: Any) -> list[Any] | None:
    if isinstance(result, list):
        return result
    if isinstance(result, Mapping):
        for field in ("instructions", "order_instructions"):
            if isinstance(result.get(field), list):
                return result[field]
    return None


def own_delete_read_back(data: Mapping[str, Any], instruction_id: str) -> bool:
    """The cycle's activity deletes ``instruction_id`` and a later get in it
    lists the saved instructions without that id."""
    activity = data.get("order_instruction_activity")
    if not instruction_id or not isinstance(activity, list):
        return False
    deleted_at = None
    for index, row in enumerate(activity):
        if not isinstance(row, Mapping):
            continue
        operation = str(row.get("operation") or "").lower()
        request = row.get("request") if isinstance(
            row.get("request"), Mapping) else {}
        if operation == "delete" and instruction_id in (
                _id(row.get("instruction_id")),
                *(_id(request.get(field)) for field in _ID_FIELDS)):
            deleted_at = index
        elif operation == "get" and deleted_at is not None:
            rows = _listing(row.get("result"))
            if rows is not None and not any(
                    isinstance(item, Mapping) and instruction_id in (
                        _id(item.get(field)) for field in _ID_FIELDS)
                    for item in rows):
                return True
    return False


def explicit_deletion_evidence(tools: Iterable[Any], data: Mapping[str, Any],
                               instruction_id: str) -> bool:
    """The revision's explicit evidence for a ``deleted`` row (module
    docstring): a tool named in any spelling, or the cycle's own delete and
    read-back of that instruction."""
    words = [tool_words(tool) for tool in tools]
    return any(DELETE_WORDS in word or OPERATOR_WORDS in word
               for word in words) or own_delete_read_back(
                   data, instruction_id)


__all__ = [
    "INSTRUCTION_DELETE_EVIDENCE_EFFECTIVE_AT", "REVISION_ID",
    "explicit_deletion_evidence", "instruction_delete_evidence_applies",
    "own_delete_read_back", "tool_words",
]
