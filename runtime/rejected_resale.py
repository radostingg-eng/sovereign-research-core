"""A rejected sale is not proposed again without a newer thesis (#416, DQ14).

Gate DQ14 ("rejected stays rejected", PHASE_REDEFINITION_PROPOSAL
2026-10-28): after the operator rejected QKVQ calls at 160 (instruction 105)
and at 100 (instruction 100), the next card on QKVQ must not offer the same
kind of sale unless a newer thesis version stands behind it.

Staged intake warns ``resale_without_newer_thesis:<SYM>:<instruction id or
->:<YYYY-MM-DD>`` (QUALITY: nothing dropped, never a refusal) when the
cycle's decision is a new sale (``thesis_required_sale.new_sale``) whose
contract repeats a family the operator rejected at or before the cycle's
``as_of`` (runtime/operator_views.py: same name and right, a similar or
lower call strike or a similar or higher put strike, the same or a similar
expiry) and ``decision.thesis_version_id`` names no version of that name
written after the latest such rejection. The detail names that rejection.
The decision card says ``resale_check``. Admission is unchanged: the check
runs only at staging, beside the roll-expiry and option-tick warnings.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from .timestamps import effective_as_of, parse_iso_timestamp

CODE = "resale_without_newer_thesis"
UNAVAILABLE_CODE = "resale_check_unavailable"
CARD_KEY = "resale_check"
CARD_PREFIX = "repeats a sale the operator rejected"


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _aware(value: Any) -> datetime | None:
    parsed = parse_iso_timestamp(value) if isinstance(value, str) else None
    if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def cited_written_at(
    decision: Mapping[str, Any], records: Sequence[Any], name: str,
    as_of: datetime,
) -> datetime | None:
    """``written_at`` of the version ``decision.thesis_version_id`` cites,
    when it is a version of ``name`` the journal held by ``as_of``."""
    from .theses import version_records

    cited = _text(decision.get("thesis_version_id"))
    if not cited:
        return None
    for record in version_records(records, name):
        payload = record.get("payload") or {}
        created = _aware(record.get("created_at"))
        written = _aware(payload.get("written_at"))
        if (_text(payload.get("version_id")) == cited and written is not None
                and (created is None or created <= as_of)):
            return written
    return None


def resale_problem(
    data: Mapping[str, Any], records: Sequence[Any],
    verdicts: Sequence[Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    """The latest rejection the cycle's new sale repeats without a newer
    cited thesis, or None."""
    from .operator_views import contract_family, rejections, same_family
    from .thesis_required_sale import new_sale

    decision = data.get("decision") if isinstance(data, Mapping) else None
    if not new_sale(decision):
        return None
    as_of = _aware(effective_as_of(data))
    family = contract_family(decision["instruction"])
    if as_of is None or family is None:
        return None
    name = family["symbol"]
    repeated = [row for row in rejections(verdicts, name, until=as_of)
                if same_family(row["contract"], family, as_of=as_of)]
    if not repeated:
        return None
    written = cited_written_at(decision, records, name, as_of)
    stale = [row for row in repeated if written is None or written <= row["at"]]
    return max(stale, key=lambda row: row["at"]) if stale else None


def resale_warnings(
    data: Any, records: Sequence[Any], *, profile_root: Path | str,
    staging_dir: Path | str | None = None,
) -> list[str]:
    """``[CODE:<SYM>:<instruction id or ->:<date>]`` or ``[]``. Reads the
    operator files under ``profile_root`` only for a new sale."""
    from .operator_views import load_verdicts
    from .theses import slug
    from .thesis_required_sale import new_sale

    if not isinstance(data, Mapping) or not new_sale(data.get("decision")):
        return []
    try:
        verdicts = load_verdicts(profile_root, records, staging_dir=staging_dir)
        row = resale_problem(data, records, verdicts)
    except Exception as error:  # noqa: BLE001 - a warning never refuses
        return [f"{UNAVAILABLE_CODE}:{type(error).__name__}"]
    if row is None:
        return []
    return [f"{CODE}:{slug(row['symbol'])}:{row.get('instruction_id') or '-'}:"
            f"{row['date']}"]


def card_note(receipt: Any) -> str | None:
    """The decision card's ``resale_check`` words from a cycle receipt's
    admission warnings."""
    warnings = (receipt.get("admission_warnings")
                if isinstance(receipt, Mapping) else None)
    for warning in warnings or ():
        parts = str(warning).split(":")
        if parts[0] != CODE or len(parts) < 4:
            continue
        which = f" (instruction {parts[2]})" if parts[2] not in ("", "-") else ""
        return (f"{CARD_PREFIX} on {parts[3]}{which} and cites no thesis "
                "version written after that rejection")
    return None


__all__ = [
    "CARD_KEY",
    "CODE",
    "UNAVAILABLE_CODE",
    "card_note",
    "cited_written_at",
    "resale_problem",
    "resale_warnings",
]
