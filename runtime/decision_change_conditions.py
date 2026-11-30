"""Host-authored, falsifiable decision-change conditions."""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Mapping, Sequence


CONDITION_FIELDS = frozenset({
    "id",
    "condition",
    "observation_rule",
    "evidence",
})
REVIEW_FIELDS = frozenset({
    "condition_id",
    "status",
    "evidence",
    "rationale",
})
ALLOWED_REVIEW_STATUSES = frozenset({"observed", "not_observed"})
MAX_TEXT_CHARS = 600
MAX_ROWS = 8


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _refs(data: Mapping[str, Any]) -> set[str]:
    from .decision_repetition import _current_evidence_refs
    return _current_evidence_refs(data)


def _prior_conditions(
    records: Sequence[Mapping[str, Any]],
    *,
    current_cycle_id: str,
) -> tuple[Mapping[str, Any] | None, dict[str, Mapping[str, Any]]]:
    from .decision_repetition import latest_prior_finalized_decision

    prior = latest_prior_finalized_decision(
        records,
        current_cycle_id=current_cycle_id,
    )
    if not isinstance(prior, Mapping):
        return None, {}
    prior_cycle_id = _text(prior.get("cycle_id"))
    if not prior_cycle_id:
        return prior, {}
    # Cycle receipts are the durable boundary. The decision repetition
    # projection intentionally keeps only status/review fields, so P1-7
    # conditions must be read from the receipt that actually persisted them.
    for record in reversed(records):
        if not isinstance(record, Mapping):
            continue
        if record.get("record_type") != "cycle_receipt":
            continue
        payload = record.get("payload")
        if not isinstance(payload, Mapping):
            continue
        if _text(payload.get("cycle_id")) != prior_cycle_id:
            continue
        rows = payload.get("decision_change_conditions")
        if not isinstance(rows, list):
            return prior, {}
        by_id = {
            _text(row.get("id")): row
            for row in rows
            if isinstance(row, Mapping) and _text(row.get("id"))
        }
        return prior, by_id
    return prior, {}


def validate_decision_change_conditions(
    data: Mapping[str, Any],
    *,
    records: Sequence[Mapping[str, Any]] = (),
    required: bool = False,
) -> list[str]:
    """Validate host-authored conditions and later host review.

    The runtime checks shape, stable ids, and evidence references only. It
    never interprets a numeric threshold or selects a decision status.
    """
    decision = data.get("decision")
    if not isinstance(decision, Mapping):
        return ["decision_change_conditions_missing_decision"]

    errors: list[str] = []
    raw_conditions = decision.get("change_conditions")
    if raw_conditions is None:
        if required:
            errors.append("decision_change_conditions_required")
        raw_conditions = []
    elif not isinstance(raw_conditions, list):
        return ["decision_change_conditions_not_list"]
    elif not 1 <= len(raw_conditions) <= MAX_ROWS:
        return ["decision_change_conditions_count"]

    refs = _refs(data)
    seen: set[str] = set()
    for index, row in enumerate(raw_conditions):
        if not isinstance(row, Mapping):
            errors.append(f"decision_change_condition_not_object:{index}")
            continue
        if set(row) != CONDITION_FIELDS:
            errors.append(f"decision_change_condition_fields:{index}")
        condition_id = _text(row.get("id"))
        if not condition_id:
            errors.append(f"decision_change_condition_id_required:{index}")
        elif condition_id in seen:
            errors.append(f"decision_change_condition_duplicate_id:{condition_id}")
        else:
            seen.add(condition_id)
        for field in ("condition", "observation_rule"):
            value = _text(row.get(field))
            if not value:
                errors.append(
                    f"decision_change_condition_{field}_required:{index}"
                )
            elif len(value) > MAX_TEXT_CHARS:
                errors.append(
                    f"decision_change_condition_{field}_too_long:{index}"
                )
        evidence = row.get("evidence")
        if (
            not isinstance(evidence, list)
            or not 1 <= len(evidence) <= MAX_ROWS
        ):
            errors.append(f"decision_change_condition_evidence_invalid:{index}")
        else:
            for ref_index, ref in enumerate(evidence):
                if _text(ref) not in refs:
                    errors.append(
                        "decision_change_condition_evidence_invalid:"
                        f"{index}:{ref_index}"
                    )

    raw_reviews = decision.get("change_condition_reviews")
    if raw_reviews is None:
        return sorted(set(errors))
    if not isinstance(raw_reviews, list):
        errors.append("decision_change_condition_reviews_not_list")
        return sorted(set(errors))
    if len(raw_reviews) > MAX_ROWS:
        errors.append("decision_change_condition_reviews_count")

    prior, prior_conditions = _prior_conditions(
        records,
        current_cycle_id=_text(data.get("cycle_id")),
    )
    review_ids: set[str] = set()
    for index, row in enumerate(raw_reviews):
        if not isinstance(row, Mapping):
            errors.append(f"decision_change_condition_review_not_object:{index}")
            continue
        if set(row) != REVIEW_FIELDS:
            errors.append(f"decision_change_condition_review_fields:{index}")
        condition_id = _text(row.get("condition_id"))
        if not condition_id:
            errors.append(
                f"decision_change_condition_review_id_required:{index}"
            )
        elif condition_id in review_ids:
            errors.append(
                f"decision_change_condition_review_duplicate_id:{condition_id}"
            )
        else:
            review_ids.add(condition_id)

        status = _text(row.get("status")).lower()
        if status not in ALLOWED_REVIEW_STATUSES:
            errors.append(f"decision_change_condition_review_status:{index}")

        rationale = _text(row.get("rationale"))
        if not rationale:
            errors.append(
                f"decision_change_condition_review_rationale_required:{index}"
            )
        elif len(rationale) > MAX_TEXT_CHARS:
            errors.append(
                f"decision_change_condition_review_rationale_too_long:{index}"
            )

        evidence = row.get("evidence")
        if (
            not isinstance(evidence, list)
            or not 1 <= len(evidence) <= MAX_ROWS
        ):
            errors.append(
                f"decision_change_condition_review_evidence_invalid:{index}"
            )
        else:
            for ref_index, ref in enumerate(evidence):
                if _text(ref) not in refs:
                    errors.append(
                        "decision_change_condition_review_evidence_invalid:"
                        f"{index}:{ref_index}"
                    )

        if prior is None:
            errors.append(
                f"decision_change_condition_review_no_prior:{index}"
            )
        elif condition_id not in prior_conditions:
            errors.append(
                "decision_change_condition_review_unknown_condition:"
                f"{condition_id}"
            )

    return sorted(set(errors))


def decision_change_condition_feedback(
    records: Sequence[Mapping[str, Any]],
    *,
    current_cycle_id: str = "",
) -> dict[str, Any]:
    """Expose the latest durable host-authored conditions for the next cycle."""
    prior, conditions = _prior_conditions(
        records,
        current_cycle_id=current_cycle_id,
    )
    if not isinstance(prior, Mapping):
        return {"prior_cycle_id": None, "conditions": [], "advisories": []}
    return {
        "prior_cycle_id": prior.get("cycle_id"),
        "conditions": deepcopy(list(conditions.values())),
        "advisories": [],
    }
