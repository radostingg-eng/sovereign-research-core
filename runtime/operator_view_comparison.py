"""Operator views are disclosed hypotheses, never an independent veto."""
from __future__ import annotations

from pathlib import Path
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from .cutover_activation import revision_active

REVISION_ID = "operator_view_comparison"
OPERATOR_VIEW_COMPARISON_EFFECTIVE_AT = "2026-11-04T00:00:00Z"


def applies(observed: Any, profile_root: Path | str | None = None) -> bool:
    return revision_active(
        REVISION_ID, observed, OPERATOR_VIEW_COMPARISON_EFFECTIVE_AT,
        profile_root=profile_root)


def relation(thesis_ev: float, view_ev: float) -> str:
    """Compare the decisions implied by the two computed values."""
    def positive(value: float) -> bool:
        return Decimal(str(value)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP) > 0
    return ("agrees by the numbers" if positive(thesis_ev)
            == positive(view_ev) else "differs")
