"""A present agenda describes this run, not every question in the ledger.

The ledger retains untouched questions. Only the all-question coverage
checks change; every supplied reference, selected specialist and evidence
binding keeps its existing validation. Activation requires a natural canary
and rollback exercise through ops.cutover_activation.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from .cutover_activation import revision_active
from .timestamps import effective_as_of

CANDIDATE_AGENDA_DELTA_EFFECTIVE_AT = "2026-10-31T00:00:00Z"


def candidate_agenda_delta_applies(
    data: Any, *, profile_root: Path | str | None = None,
) -> bool:
    return revision_active(
        "candidate_agenda_delta",
        effective_as_of(data) if isinstance(data, Mapping) else None,
        CANDIDATE_AGENDA_DELTA_EFFECTIVE_AT,
        profile_root=profile_root,
    )
