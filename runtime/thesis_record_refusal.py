"""Refuse a thesis write or review that did not record (#416, DQ11, DQ13).

A thesis_update that cannot be recorded, and a thesis_draft_review row
that is ignored, are QUALITY warnings: the run is accepted and the host
does not retry. On 2026-10-30 a review used verdict "reject", the row was
ignored, and the draft stayed due for another run. The same codes refuse
only while revision ``thesis_record_refusal`` is active for the cycle, so
the host retries that thesis instead of the slot being spent. Before the
date, before activation, and after a rollback, they stay warnings.
"""
from __future__ import annotations

from typing import Any, Mapping

from .cutover_activation import revision_active
from .timestamps import effective_as_of, parse_iso_timestamp

THESIS_RECORD_REFUSAL_EFFECTIVE_AT = "2026-11-02T00:00:00Z"
REVISION_ID = "thesis_record_refusal"
CODES = frozenset({
    "thesis_draft_review_row_ignored",
    "thesis_update_invalid",
})


def _aware(value: Any):
    parsed = parse_iso_timestamp(value) if isinstance(value, str) else None
    return parsed if parsed is not None and parsed.tzinfo is not None else None


def thesis_record_refusal_applies(data: Any) -> bool:
    """True when this cycle's as_of is after eligibility and the revision
    is active then. A missing or naive as_of stays on the warning side."""
    value = effective_as_of(data) if isinstance(data, Mapping) else None
    observed = _aware(value)
    eligible = _aware(THESIS_RECORD_REFUSAL_EFFECTIVE_AT)
    return (
        observed is not None and eligible is not None and observed > eligible
        and revision_active(REVISION_ID, observed,
                            THESIS_RECORD_REFUSAL_EFFECTIVE_AT)
    )
