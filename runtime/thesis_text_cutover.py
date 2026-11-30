"""Thesis text filter on the unified account scanner (gated revision
thesis_company_figures, #416 row 137).

The thesis record's private-text filter (runtime/theses.py ``private_text``)
drops a part whose words look like the operator's book. Today it matches
bare book words (``_PRIVATE_TEXT``: cash balance, unrealized, average cost,
cost basis, P&L, ...) and the public report's figure patterns, so a driver
citing a company's own cash balance, its unrealized losses on derivative
positions or its cost basis in securities is dropped as if it were the
operator's account.

For a cycle whose effective ``as_of`` is strictly after
``THESIS_COMPANY_FIGURES_EFFECTIVE_AT`` AND while
operator/cutover_activation.json lists the revision active
(docs/CUTOVER_ACTIVATION.md), the filter is the unified account scanner of
the published-text check (runtime/privacy_boundary.py ``account_marks``,
the scan DQ2 runs since #754), applied strictly (no text of a thesis counts
as a sourced quote): a company's own figures pass; an account id or
ibkr:// account link, an NLV figure, a weight_pct or cash_pct token, a
holding tied to the operator or the account, a first-person holding, a
holder's count or cost and the label-and-figure line of a portfolio note
are still refused. The same instant decides a thesis draft: its
``observed_at`` when the Mac journals it, the writer's clock when a draft
is built. Every thesis text the filter reads follows it: drivers (claim and
source), signals, operator views, the challenger, notes, the dividend's
source and labels, and a draft review's reason.

Before activation, and after a rollback, today's filter holds byte for
byte. ``dry_run`` replays every accepted and refused ``thesis_update`` in
the journal, every thesis draft in research_inbox and every claim and
driver of the analyst panels there (the texts a panel draft carries as
drivers) through both filters and names, per symbol and part pointer or
claim id, what would now be kept, what stays dropped and anything newly
dropped; never the words. No runtime imports
besides ``timestamps`` and ``cutover_activation`` at module load.
"""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from .cutover_activation import revision_active
from .timestamps import effective_as_of, parse_iso_timestamp

THESIS_COMPANY_FIGURES_EFFECTIVE_AT = "2026-10-31T00:00:00Z"
REVISION_ID = "thesis_company_figures"
PRIVATE_TEXT = "private_text"
NOW_KEPT = "now_kept"
STILL_DROPPED = "still_dropped"
NEWLY_DROPPED = "newly_dropped"
FULL_REVIEW_MODE = "production-host-full-cycle"
PANEL_ROLE = "analyst_panel"
VERDICTS = (NOW_KEPT, STILL_DROPPED, NEWLY_DROPPED)


def _observed(value: Any) -> datetime | None:
    if isinstance(value, Mapping):
        value = effective_as_of(value)
    observed = value if isinstance(value, datetime) else (
        parse_iso_timestamp(value) if isinstance(value, str) else None)
    if not isinstance(observed, datetime) or observed.tzinfo is None:
        return None
    return observed


def company_figures_apply(value: Any) -> bool:
    """True when the instant (a cycle's data, read for its effective
    as_of, or a timestamp) is strictly after the cutover and the revision
    is active then. A missing, unparseable or naive instant stays on the
    pre-cutover side."""
    observed = _observed(value)
    cutover = parse_iso_timestamp(THESIS_COMPANY_FIGURES_EFFECTIVE_AT)
    return (
        observed is not None and cutover is not None
        and observed > cutover
        and revision_active(REVISION_ID, observed,
                            THESIS_COMPANY_FIGURES_EFFECTIVE_AT)
    )


# ------------------------------------------------------------------ dry run

def _payload(record: Mapping[str, Any]) -> Mapping[str, Any]:
    payload = record.get("payload")
    return payload if isinstance(payload, Mapping) else {}


def _load(path: Path) -> Mapping[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return None
    return data if isinstance(data, Mapping) else None


def compare(content: Mapping[str, Any], written: Any) -> dict[str, list[str]]:
    """Part pointers of ``content`` (a thesis_update or a draft's content)
    by what the new filter changes: ``now_kept`` (dropped as private text
    today, kept), ``still_dropped`` (private text under both),
    ``newly_dropped`` (kept today, private text under the new filter)."""
    from .theses import CONTENT_FIELDS, _day, clean_content

    body = {key: content[key] for key in CONTENT_FIELDS if key in content}
    day = _day(written)
    _old_kept, old = clean_content(body, day, company_figures=False)
    _new_kept, new = clean_content(body, day, company_figures=True)
    old_private = {pointer for pointer, reason in old if reason == PRIVATE_TEXT}
    new_private = {pointer for pointer, reason in new if reason == PRIVATE_TEXT}
    return {
        NOW_KEPT: sorted(old_private - new_private),
        STILL_DROPPED: sorted(old_private & new_private),
        NEWLY_DROPPED: sorted(new_private - old_private),
    }


def _verdict(old: bool, new: bool) -> str | None:
    if old:
        return STILL_DROPPED if new else NOW_KEPT
    return NEWLY_DROPPED if new else None


def panel_texts(result: Mapping[str, Any]) -> list[tuple[str, str]]:
    """``(claim id, text)`` for every claim and driver of an analyst
    panel's sides, rebuttals and challenger base drivers."""
    out: list[tuple[str, str]] = []
    for prefix, block in (("", result), ("rebuttal/", result.get("rebuttal"))):
        for side in ("bull", "bear"):
            row = block.get(side) if isinstance(block, Mapping) else None
            if not isinstance(row, Mapping):
                continue
            for claim in row.get("claims") or ():
                if isinstance(claim, Mapping) and isinstance(claim.get("claim"), str):
                    out.append((f"{prefix}{claim.get('claim_id') or side}",
                                claim["claim"]))
            scenario = row.get("scenario")
            for index, driver in enumerate(
                    scenario.get("drivers") or () if isinstance(scenario, Mapping) else ()):
                if isinstance(driver, Mapping) and isinstance(driver.get("driver"), str):
                    out.append((f"{prefix}{side}-driver-{index}:"
                                f"{driver.get('claim_id') or '-'}", driver["driver"]))
    thesis = result.get("challenger")
    thesis = thesis.get("thesis") if isinstance(thesis, Mapping) else None
    for index, driver in enumerate(
            thesis.get("base_drivers") or () if isinstance(thesis, Mapping) else ()):
        if isinstance(driver, Mapping) and isinstance(driver.get("driver"), str):
            out.append((f"base-driver-{index}", driver["driver"]))
    return out


def _sources(profile: Path, records: Sequence[Mapping[str, Any]]
             ) -> list[tuple[str, str, Mapping[str, Any] | None]]:
    """``(kind, id, data)`` for every accepted full review and every
    refused candidate the journal names (data None: not on disk)."""
    out: list[tuple[str, str, Mapping[str, Any] | None]] = []
    for record in records:
        payload = _payload(record)
        kind = record.get("record_type")
        if kind == "cycle_receipt" and payload.get("mode") == FULL_REVIEW_MODE \
                and payload.get("status") == "completed":
            cycle_id = str(payload.get("cycle_id") or "")
            host = payload.get("host")
            name = Path(str(host.get("input") or "")).name if isinstance(
                host, Mapping) else ""
            path = profile / "host_input" / (name or f"{cycle_id}.json")
            out.append(("accepted", cycle_id, _load(path)))
        elif kind == "host_input_refusal":
            candidate = str(payload.get("candidate_id") or "")
            name, _, digest = candidate.partition("@sha256:")
            stem = Path(name).name.removesuffix(".json")
            path = profile / "host_staging" / "rejected" / f"{stem}-{digest}.json"
            data = _load(path) if stem and digest else None
            if data is not None and hashlib.sha256(
                    path.read_bytes()).hexdigest() != digest:
                data = None
            out.append(("refused", stem or candidate, data))
    return out


def dry_run(profile: Path | str, records: Sequence[Mapping[str, Any]]
            ) -> dict[str, Any]:
    """What the new filter changes in history: symbols, cycle or draft ids
    and part pointers only, never the text."""
    from .theses import CONTENT_FIELDS, DRAFT_ROLE, FIELD, private_text, symbol

    root = Path(profile)
    rows: list[dict[str, Any]] = []
    counts = {"accepted": 0, "refused": 0, "refused_archive_missing": 0,
              "with_thesis_update": 0, "drafts": 0, "panels": 0,
              "panel_texts": 0}
    for kind, ident, data in _sources(root, records):
        counts[kind] += 1
        if data is None:
            counts["refused_archive_missing"] += kind == "refused"
            continue
        update = data.get(FIELD)
        if not isinstance(update, Mapping):
            continue
        counts["with_thesis_update"] += 1
        rows.append({"kind": kind, "id": ident,
                     "symbol": symbol(update.get("symbol")),
                     **compare(update, effective_as_of(data))})
    inbox = root / "research_inbox"
    for path in sorted(inbox.glob("*/*.json")) if inbox.is_dir() else ():
        record = _load(path)
        request = record.get("request") if record else None
        result = record.get("result") if record else None
        if not isinstance(request, Mapping) or not isinstance(result, Mapping):
            continue
        if request.get("role") == PANEL_ROLE:
            counts["panels"] += 1
            panel: dict[str, Any] = {
                "kind": "panel", "id": str(record.get("record_id") or path.stem),
                "symbol": symbol(_target(record)), **{key: [] for key in VERDICTS}}
            for claim_id, text in panel_texts(result):
                counts["panel_texts"] += 1
                verdict = _verdict(private_text(text),
                                   private_text(text, company_figures=True))
                if verdict is not None:
                    panel[verdict].append(claim_id)
            rows.append(panel)
            continue
        if request.get("role") != DRAFT_ROLE:
            continue
        counts["drafts"] += 1
        rows.append({"kind": "draft", "id": str(record.get("record_id") or path.stem),
                     "symbol": symbol(result.get("symbol")),
                     **compare({key: result[key] for key in CONTENT_FIELDS
                                if key in result}, record.get("observed_at"))})
    changed = [row for row in rows if any(row[key] for key in VERDICTS)]
    theses = [row for row in rows if row["kind"] != "panel"]
    return {
        "revision": REVISION_ID,
        "eligible_at": THESIS_COMPANY_FIGURES_EFFECTIVE_AT,
        "scanned": counts,
        "drivers": {key: sum(1 for row in theses for pointer in row[key]
                             if "/drivers/" in pointer) for key in VERDICTS},
        "parts": {key: sum(len(row[key]) for row in theses) for key in VERDICTS},
        "panel_claims": {key: sum(len(row[key]) for row in rows
                                  if row["kind"] == "panel") for key in VERDICTS},
        "rows": changed,
    }


def _target(record: Mapping[str, Any]) -> Any:
    target = record.get("target")
    if isinstance(target, Mapping) and target.get("instrument"):
        return target.get("instrument")
    packet = _map_get(record.get("result"), "packet")
    return _map_get(_map_get(packet, "subject"), "ticker")


def _map_get(value: Any, key: str) -> Any:
    return value.get(key) if isinstance(value, Mapping) else None


__all__ = [
    "NEWLY_DROPPED", "NOW_KEPT", "REVISION_ID", "STILL_DROPPED",
    "THESIS_COMPANY_FIGURES_EFFECTIVE_AT", "company_figures_apply", "compare",
    "dry_run", "panel_texts",
]
