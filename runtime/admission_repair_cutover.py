"""Admission repairs instead of drops (effective-dated).

The 2026-10-27 evidence audit (brain review section 4.3) found that
best-effort admission quarantined content from every admitted input, and
that 60% of the host's opportunity updates and 5 of 14 forecasts never
reached the journal. Replaying every accepted semantic source of the last
30 days through today's admission (every earlier cutover forced on) left
these drops of reasonable content, each fixable from the host's own input.
For a cycle whose effective ``as_of`` is strictly after
``ADMISSION_REPAIR_EFFECTIVE_AT`` they are repaired, with a warning and a
``repaired:`` quarantine action, instead of dropping the row:

  * ``opportunity_update_field_required:<i>:thesis`` on an idea's first
    events (``from_state`` null or ``new``, qzxxpremium1, uwreview1): the
    thesis defaults to the row's own rationale. An existing opportunity
    already gets the ledger's thesis from the builder.
  * ``opportunity_research_state_invalid:<i>:missing_information:<j>:``
    ``fields`` or ``why_it_matters`` on an idea's first events, for a row
    with a question and no ``why_it_matters`` (qvvplan1 sent
    ``{id, question, status}``, so each row, then the idea, then its
    forecast was dropped): ``why_it_matters`` defaults to the row's own
    question, and an extra key beside the four row keys is removed.
  * ``opportunity_state_mismatch:<i>:<id>:<ledger>!=<host>`` (a stale
    ``from_state``, qkvq-final3): ``from_state`` becomes the ledger state
    the error names when the host's ``to_state`` is a legal move from it
    (or the same state with a revisit). The host's ``to_state`` is kept.
  * ``forecast_metric_invalid:<i>:metric|benchmark:fields`` and
    ``forecast_expectation_invalid:<i>:fields`` whose only extra keys are
    the ones the forecast ledger derives and FEEDBACK shows
    (``baseline_age_seconds``, ``resolution_rule``, qzxxpremium1): those
    keys are removed. Persistence recomputes them.
  * research_state statuses a revisit result word leaked into
    (``partially_resolved`` on a missing-information or uncertainty row,
    dailyriskdigest4) become ``open``; ``resolved`` or ``closed`` on a
    review trigger (tlnferc1) becomes ``retired``.
  * an existing research_state row whose stable text the host paraphrased
    (``question``, ``description``, ``condition``; qkvqq3metricmap1,
    tlnferc1) keeps the ledger's text; its status and every other row are
    the host's. The builder does this (it has the journal) and reports
    ``opportunity_research_state_restored:<i>:<section>:<id>:<field>``.
  * a forecast in a cycle whose decision stage never ran (decision blocked
    upstream, qxyzq4playbook1): ``persist_forecast_registrations``
    registers it against the portfolio stage's ex-ante snapshot instead of
    skipping it silently while its forecast_assessment cites it.

Every repair is a pure function of the cycle's own input (or, for the
stable text, of ledger text that cannot change), and is idempotent: a
repair replayed on a row it already repaired changes nothing and never
falls back to dropping the row. That keeps the receipt-replay recovery in
``run_host_cycle.main`` and every backfill pass, which re-run persistence
on accepted inputs each pass, from computing a different payload for a
cycle already persisted and freezing on a ``*_payload_mismatch``. The
blocked-decision forecast anchor is chosen from the receipt (immutable),
never from which journal records happen to exist, for the same reason.

Pre-cutover cycles keep today's rules byte for byte: every pass re-admits
history that is not finalized yet, so the gate reads the cycle's own
``as_of``, never the wall clock. The module global is read at call time so
tests can patch it. Module-load imports are ``timestamps`` only.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Mapping, Sequence

from .cutover_activation import revision_active
from .timestamps import effective_as_of, parse_iso_timestamp

ADMISSION_REPAIR_EFFECTIVE_AT = "2026-10-31T00:00:00Z"
REPAIRED = "repaired"
UNCHANGED = "unchanged"
DROP = "drop"
RESTORED_TEXT_CODE = "opportunity_research_state_restored"
# Mirrors forecasts._validate_numeric_observation / _validate_expectation.
FORECAST_OBJECT_FIELDS = {
    "metric": frozenset({
        "name", "unit", "baseline_value", "baseline_observed_at", "source",
    }),
    "benchmark": frozenset({
        "name", "unit", "baseline_value", "baseline_observed_at", "source",
    }),
    "expectation": frozenset({
        "kind", "direction", "lower_bound", "upper_bound",
    }),
}
# Keys forecasts._payload adds to the persisted record (and FEEDBACK's
# forecast_ledger shows), never part of a registration.
FORECAST_DERIVED_KEYS = {
    "metric": ("baseline_age_seconds",),
    "benchmark": ("baseline_age_seconds",),
    "expectation": ("resolution_rule",),
}
ITEM_STATUS_SYNONYMS = {"partially_resolved": "open"}
MISSING_INFORMATION_KEYS = frozenset({
    "id", "question", "why_it_matters", "status",
})
TRIGGER_STATUS_SYNONYMS = {"resolved": "retired", "closed": "retired"}
PORTFOLIO_ANCHOR = "portfolio_stage"


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _after_cutover(observed: datetime | None) -> bool:
    cutover = parse_iso_timestamp(ADMISSION_REPAIR_EFFECTIVE_AT)
    return (
        observed is not None and observed.tzinfo is not None
        and cutover is not None and cutover.tzinfo is not None
        and observed > cutover
        and revision_active("admission_repair", observed,
                            ADMISSION_REPAIR_EFFECTIVE_AT)
    )


def admission_repair_applies(data: Any) -> bool:
    """True when this cycle's effective as_of is strictly after the cutover.

    A missing or unparseable as_of stays on the pre-cutover side.
    """
    value = effective_as_of(data) if isinstance(data, Mapping) else None
    return _after_cutover(
        parse_iso_timestamp(value) if isinstance(value, str) else None
    )


def _index(parts: Sequence[str], position: int = 1) -> int | None:
    try:
        return int(parts[position])
    except (IndexError, TypeError, ValueError):
        return None


def _row(data: Mapping[str, Any], key: str, index: int | None) -> Any:
    rows = data.get(key)
    if not isinstance(rows, list) or index is None or not 0 <= index < len(rows):
        return None
    return rows[index]


def repair_opportunity_thesis(
    data: Mapping[str, Any], parts: Sequence[str],
) -> tuple[str, str | None]:
    """``opportunity_update_field_required:<i>:thesis`` on an idea's first
    events: the thesis defaults to the row's own rationale."""
    if len(parts) < 3 or parts[2] != "thesis":
        return DROP, None
    index = _index(parts)
    row = _row(data, "opportunity_updates", index)
    if not isinstance(row, dict):
        return DROP, None
    if _text(row.get("thesis")):
        return UNCHANGED, None
    thesis = _thesis_default(row)
    if thesis is None:
        return DROP, None
    row["thesis"] = thesis
    return REPAIRED, f"repaired:opportunity_updates[{index}].thesis=rationale"


def repair_missing_why_it_matters(
    data: Mapping[str, Any], parts: Sequence[str],
) -> tuple[str, str | None]:
    """``opportunity_research_state_invalid:<i>:missing_information:<j>:``
    ``fields|why_it_matters`` on an idea's first events: ``why_it_matters``
    defaults to the row's own question. A row this already repaired is
    left alone; any other problem (no question, a missing id or status)
    still drops the row the usual way."""
    if (len(parts) != 5 or parts[2] != "missing_information"
            or parts[4] not in ("fields", "why_it_matters")):
        return DROP, None
    index = _index(parts)
    row = _row(data, "opportunity_updates", index)
    research_state = (
        row.get("research_state") if isinstance(row, dict) else None
    )
    items = (research_state.get("missing_information")
             if isinstance(research_state, dict) else None)
    position = _index(parts, 3)
    item = (items[position] if isinstance(items, list) and position is not None
            and 0 <= position < len(items) else None)
    if not isinstance(item, dict) or not _new_idea(row):
        return DROP, None
    if _text(item.get("why_it_matters")):
        return (UNCHANGED, None) if _repaired_item(item) else (DROP, None)
    if not _fill_why_it_matters(item):
        return DROP, None
    return REPAIRED, (
        f"repaired:opportunity_updates[{index}].research_state."
        f"missing_information[{position}].why_it_matters=question"
    )


def repair_opportunity_from_state(
    data: Mapping[str, Any], parts: Sequence[str],
) -> tuple[str, str | None]:
    """``opportunity_state_mismatch:<i>:<id>:<ledger>!=<host>``: take the
    ledger's state as ``from_state`` when the host's ``to_state`` is a
    legal move from it."""
    from .opportunity_ledger import TRANSITIONS

    index = _index(parts)
    row = _row(data, "opportunity_updates", index)
    if len(parts) < 4 or not isinstance(row, dict):
        return DROP, None
    if _text(row.get("opportunity_id")) != ":".join(parts[2:-1]):
        return DROP, None
    ledger_state = parts[-1].partition("!=")[0].strip().lower()
    if ledger_state not in TRANSITIONS:
        return DROP, None
    from_state = row.get("from_state")
    if from_state is not None and _text(from_state).lower() == ledger_state:
        return UNCHANGED, None
    to_state = _text(row.get("to_state")).lower()
    legal = to_state in TRANSITIONS[ledger_state] or (
        to_state == ledger_state and isinstance(row.get("revisit"), Mapping)
    )
    if not legal:
        return DROP, None
    row["from_state"] = ledger_state
    return (
        REPAIRED,
        f"repaired:opportunity_updates[{index}].from_state={ledger_state}",
    )


def repair_forecast_derived_keys(
    data: Mapping[str, Any], parts: Sequence[str],
) -> tuple[str, str | None]:
    """Remove ledger-derived keys from the forecast object a ``:fields``
    error names, when they are its only extra keys."""
    if parts[0] == "forecast_metric_invalid":
        name = parts[2] if len(parts) == 4 and parts[3] == "fields" else ""
    elif parts[0] == "forecast_expectation_invalid":
        name = "expectation" if len(parts) == 3 and parts[2] == "fields" else ""
    else:
        name = ""
    if name not in FORECAST_OBJECT_FIELDS:
        return DROP, None
    index = _index(parts)
    row = _row(data, "forecast_registrations", index)
    value = row.get(name) if isinstance(row, dict) else None
    if not isinstance(value, dict):
        return DROP, None
    if set(value) == FORECAST_OBJECT_FIELDS[name]:
        return UNCHANGED, None
    derived = _strip_derived(value, name)
    if not derived:
        return DROP, None
    return (
        REPAIRED,
        f"repaired:forecast_registrations[{index}].{name}-"
        + "+".join(derived),
    )


def research_status_synonyms(section: str) -> Mapping[str, str]:
    """Extra status synonyms for a research_state section after the
    cutover (the caller applies them only when the cutover applies)."""
    return (
        TRIGGER_STATUS_SYNONYMS if section == "review_triggers"
        else ITEM_STATUS_SYNONYMS
    )


def restored_text_warning(
    index: int, section: str, item_id: str, field: str,
) -> tuple[str, dict[str, str]]:
    """The builder's warning and ``repaired:`` action for one restored
    stable-text field. The code has no quarantine handler, so replaying
    the recorded action on the restored canonical changes nothing."""
    warning = f"{RESTORED_TEXT_CODE}:{index}:{section}:{item_id}:{field}"
    return warning, {
        "error": warning,
        "code": RESTORED_TEXT_CODE,
        "action": (
            f"repaired:opportunity_updates[{index}].research_state."
            f"{section}.{item_id}.{field}=ledger"
        ),
    }


def _new_idea(row: Any) -> bool:
    """An idea's first events: ``from_state`` null or ``new``."""
    if not isinstance(row, Mapping):
        return False
    from_state = row.get("from_state")
    return from_state is None or _text(from_state).lower() == "new"


def _thesis_default(row: dict[str, Any]) -> str | None:
    if _text(row.get("thesis")) or not _new_idea(row):
        return None
    return _text(row.get("rationale")) or None


def _fill_why_it_matters(item: dict[str, Any]) -> bool:
    """Set a missing ``why_it_matters`` to the row's own question; with all
    four row keys then present, drop any other key (as
    ``admission_policy.normalize_opportunity_research_state_shape`` does
    for a row that had all four)."""
    question = _text(item.get("question"))
    if not question or _text(item.get("why_it_matters")):
        return False
    item["why_it_matters"] = question
    if MISSING_INFORMATION_KEYS.issubset(item):
        for key in set(item) - MISSING_INFORMATION_KEYS:
            del item[key]
    return True


def _repaired_item(item: Mapping[str, Any]) -> bool:
    """Exactly the four row keys with a usable ``why_it_matters``: what
    ``_fill_why_it_matters`` leaves, so a replayed action finds no work."""
    from .opportunity_ledger import MAX_TEXT_CHARS

    return (set(item) == MISSING_INFORMATION_KEYS
            and len(_text(item.get("why_it_matters"))) <= MAX_TEXT_CHARS)


def persistence_view(data: Mapping[str, Any]) -> Mapping[str, Any]:
    """The input-only repairs, applied again where persistence re-reads an
    accepted input (``persist_opportunity_updates`` on a backfill pass).

    A staged canonical already carries them, so this is a no-op there. A
    raw input admitted in memory (a non-staged canonical, a misplaced
    semantic source) does not, and recomputing an event from it would
    differ from what admission persisted. Before the cutover ``data`` is
    returned unchanged (the same object).
    """
    if not admission_repair_applies(data):
        return data
    from .admission_policy import normalize_opportunity_research_state_shape

    view = normalize_opportunity_research_state_shape(data)
    for row in view.get("opportunity_updates") or ():
        if isinstance(row, dict):
            thesis = _thesis_default(row)
            if thesis is not None:
                row["thesis"] = thesis
            research_state = row.get("research_state")
            items = (research_state.get("missing_information")
                     if _new_idea(row) and isinstance(research_state, dict)
                     else None)
            for item in items if isinstance(items, list) else ():
                if isinstance(item, dict):
                    _fill_why_it_matters(item)
    return view


def _strip_derived(value: Any, name: str) -> list[str]:
    if not isinstance(value, dict):
        return []
    derived = [key for key in FORECAST_DERIVED_KEYS[name] if key in value]
    if not derived or set(value) - set(derived) != FORECAST_OBJECT_FIELDS[name]:
        return []
    for key in derived:
        del value[key]
    return derived


def forecast_persistence_view(data: Mapping[str, Any]) -> Mapping[str, Any]:
    """``data`` with the ledger-derived forecast keys removed, for
    ``persist_forecast_registrations`` re-reading an input admission
    repaired in memory. Before the cutover, or with nothing to remove,
    ``data`` is returned unchanged (the same object)."""
    rows = data.get("forecast_registrations")
    if not admission_repair_applies(data) or not isinstance(rows, list):
        return data
    from copy import deepcopy

    view = dict(data)
    view["forecast_registrations"] = deepcopy(rows)
    changed = False
    for row in view["forecast_registrations"]:
        if isinstance(row, dict):
            for name in FORECAST_OBJECT_FIELDS:
                changed = bool(_strip_derived(row.get(name), name)) or changed
    return view if changed else data


def repaired_event_matches(
    prior: Mapping[str, Any],
    payload: Mapping[str, Any],
    caused_by: Sequence[str],
    data: Mapping[str, Any],
) -> bool:
    """True when a persisted opportunity event is this row with the
    ledger ``from_state`` admission substituted for a stale one.

    The repair reads the ledger state at admission time, which a later
    pass cannot recompute (later cycles move the ledger on), so the
    persisted ``from_state`` stands when everything else is identical.
    Only after the cutover; anything else is still a payload mismatch.
    """
    from .opportunity_ledger import TRANSITIONS

    prior_payload = prior.get("payload")
    if (
        not admission_repair_applies(data)
        or not isinstance(prior_payload, Mapping)
        or list(prior.get("caused_by") or ()) != list(caused_by)
    ):
        return False
    prior_from = prior_payload.get("from_state")
    return (
        isinstance(prior_from, str)
        and prior_from in TRANSITIONS
        and dict(prior_payload) == {**payload, "from_state": prior_from}
    )


def _receipt_stage_status(receipt: Mapping[str, Any], stage_id: str) -> str:
    for stage in receipt.get("stages") or ():
        if isinstance(stage, Mapping) and _text(stage.get("stage_id")) == stage_id:
            return _text(stage.get("status")).lower()
    return ""


def blocked_decision_anchor(
    data: Mapping[str, Any],
    receipt: Mapping[str, Any],
    records: Sequence[Mapping[str, Any]],
) -> dict[str, Any] | None:
    """The forecast's ex-ante anchor when the decision stage never ran.

    Applies after the cutover to a receipt whose decision stage is listed
    and not completed (blocked upstream). The anchor is the portfolio
    stage record, whose ``ex_ante_snapshot_hash`` is the snapshot the
    decision would have hashed. Chosen from the receipt alone, so a
    decision-stage record appended later (a journal repair) never moves an
    already registered forecast to another anchor.
    """
    if not admission_repair_applies(data):
        return None
    decision_stage = _receipt_stage_status(receipt, "decision")
    if not decision_stage or decision_stage == "completed":
        return None
    cycle_id = _text(receipt.get("cycle_id"))
    record_id = f"cycle-stage:{cycle_id}:portfolio"
    record = next((
        row for row in records
        if row.get("record_id") == record_id
        and row.get("record_type") == "cycle_stage"
        and isinstance(row.get("payload"), Mapping)
    ), None)
    output = record["payload"].get("output") if record is not None else None
    snapshot_hash = (
        _text(output.get("ex_ante_snapshot_hash"))
        if isinstance(output, Mapping) else ""
    )
    if not snapshot_hash:
        return None
    decision = data.get("decision")
    status = (
        _text(decision.get("status")).lower()
        if isinstance(decision, Mapping) else ""
    )
    return {
        "cycle_id": cycle_id,
        "status": status or None,
        "record_id": record_id,
        "snapshot_hash": snapshot_hash,
        "anchor": PORTFOLIO_ANCHOR,
    }


__all__ = [
    "ADMISSION_REPAIR_EFFECTIVE_AT",
    "DROP",
    "FORECAST_DERIVED_KEYS",
    "FORECAST_OBJECT_FIELDS",
    "ITEM_STATUS_SYNONYMS",
    "MISSING_INFORMATION_KEYS",
    "PORTFOLIO_ANCHOR",
    "REPAIRED",
    "RESTORED_TEXT_CODE",
    "TRIGGER_STATUS_SYNONYMS",
    "UNCHANGED",
    "admission_repair_applies",
    "blocked_decision_anchor",
    "forecast_persistence_view",
    "persistence_view",
    "repair_forecast_derived_keys",
    "repair_missing_why_it_matters",
    "repair_opportunity_from_state",
    "repair_opportunity_thesis",
    "repaired_event_matches",
    "research_status_synonyms",
    "restored_text_warning",
]
