"""Lessons the host has drawn, so a conclusion outlives the cycle that made it.

decision_outcomes tells the host what followed each decision, and the prompt
asks it to record what it concludes. There was nowhere to put one. evolution.py
has derived lessons since it was written and the journal holds zero of them:
the fourth piece of infrastructure today found designed and never wired, after
ACTIVE_BRAIN.md, theses/ and effectiveness.py.

Without this, a conclusion drawn in one cycle dies with it, and the next run
re-derives it or does not. That is the same cold-start problem as memory and
theses, one level up: memory is what I concluded, theses are what I believe,
lessons are what I have learned about deciding.

A lesson is a cognitive act, so the host writes it. This persists it, keeps it
bounded, and surfaces it. It does not generate lessons, rank them, or decide
when one has been learned.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from .cutover_activation import revision_active
from .timestamps import effective_as_of, parse_iso_timestamp

# ACTIVE_BRAIN.md's admission rule: only what can materially affect current or
# recurring decisions. A lesson list that grows without limit becomes the raw
# archive that file explicitly refuses to be, and the host pays to read it
# every cycle.
MAX_SURFACED = 12

REQUIRED_FIELDS = ("lesson", "evidence")

# docs/LEARNING_LOOP.md revised first slice (#416 Phase 5): an outcome review
# is an ordinary lesson with three optional fields. Every pass re-admits
# historical inputs, so the fields are validated and persisted only for
# cycles strictly after this cutover; before it they are ignored exactly as
# any unknown lesson key always was (same gate shape as
# forecasts.FORECAST_RESOLUTION_EFFECTIVE_AT).
OUTCOME_LESSONS_EFFECTIVE_AT = "2026-10-29T00:00:00Z"
OUTCOME_LESSON_FIELDS = ("cause", "preventable", "reviews")
CAUSES = (
    "thesis_wrong",
    "timing",
    "event_gap",
    "assignment_drift",
    "roll_economics",
    "sizing_concentration",
    "data_or_quote_error",
    "execution_fill",
    "external_shock",
    "unknown",
)
PREVENTABLE = ("yes", "no", "unknown")
# Forecast outcome record ids, evaluation record/outcome ids, decision cards.
REVIEWABLE_PREFIXES = (
    "forecast-outcome:", "evaluation:", "evaluation-outcome:", "card:",
)
MAX_REVIEWS_CHARS = 240
# Enough for the Saturday budget of two plus one spare; the work order picks.
MAX_PENDING_OUTCOME_REVIEWS = 3
MAX_RECENT_REVIEWS = 5
MAX_OUTCOME_TEXT_CHARS = 200
# Card lifecycle states that count as an adverse signal: every staged leg
# deleted, or the recommendation itself deleted or rejected. Expiry alone is
# not adverse (an untransmitted DAY draft expires by design).
ADVERSE_INSTRUCTION_STATES = frozenset({"deleted"})
ADVERSE_RECOMMENDATION_STATES = frozenset({"deleted", "rejected"})


def outcome_lessons_apply(data: Mapping[str, Any]) -> bool:
    """True only when the cycle's effective as_of is tz-aware and strictly
    after OUTCOME_LESSONS_EFFECTIVE_AT."""
    observed = parse_iso_timestamp(effective_as_of(data))
    effective = parse_iso_timestamp(OUTCOME_LESSONS_EFFECTIVE_AT)
    return (
        observed is not None and observed.tzinfo is not None
        and effective is not None and observed > effective
        and revision_active(
            "outcome_lessons", observed, OUTCOME_LESSONS_EFFECTIVE_AT)
    )


def _valid_reviews(value: Any) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= MAX_REVIEWS_CHARS
        and not any(char.isspace() for char in value)
        and value.startswith(REVIEWABLE_PREFIXES)
        and not value.endswith(":")
    )


def _outcome_field_problems(row: Mapping[str, Any]) -> list[str]:
    problems = []
    reviewing = "reviews" in row
    if reviewing and not _valid_reviews(row.get("reviews")):
        problems.append("lesson_reviews_invalid")
    # A review must classify what it reviews; otherwise the outcome would
    # count as reviewed with nothing learned about its cause.
    if ("cause" in row or reviewing) and row.get("cause") not in CAUSES:
        problems.append("lesson_cause_invalid")
    if (
        ("preventable" in row or reviewing)
        and row.get("preventable") not in PREVENTABLE
    ):
        problems.append("lesson_preventable_invalid")
    return problems


def validate_lesson(row: Any, *, outcome_fields: bool = False) -> list[str]:
    """Why one proposed lesson cannot be recorded."""
    if not isinstance(row, Mapping):
        return ["lesson_not_an_object"]
    problems = []
    for field in REQUIRED_FIELDS:
        if not str(row.get(field, "") or "").strip():
            problems.append(f"lesson_missing_{field}")
    # A lesson nothing could ever contradict is a slogan. Requiring the
    # condition that would overturn it is the same discipline theses get, and
    # for the same reason: an unfalsifiable belief accumulates forever and
    # quietly shapes every later decision.
    if not str(row.get("falsified_if", "") or "").strip():
        problems.append("lesson_missing_falsified_if")
    if outcome_fields:
        problems.extend(_outcome_field_problems(row))
    return problems


def validate_lessons(data: Mapping[str, Any]) -> list[str]:
    """Check any lessons attached to a cycle. Absent is fine; empty is fine."""
    lessons = data.get("lessons")
    if lessons is None:
        return []
    if not isinstance(lessons, Sequence) or isinstance(lessons, str):
        return ["lessons_must_be_a_list"]
    outcome_fields = outcome_lessons_apply(data)
    problems = []
    for index, row in enumerate(lessons):
        problems.extend(
            f"{p}:{index}"
            for p in validate_lesson(row, outcome_fields=outcome_fields)
        )
    return problems


def outcome_review_fields(
    row: Mapping[str, Any], data: Mapping[str, Any],
) -> dict[str, Any]:
    """The cause/preventable/reviews keys a persisted lesson payload gains.

    Empty before the cutover, so a historical lesson payload stays
    byte-identical, and empty when any of them is invalid (admission has
    already quarantined such a row; this never persists a partial review).
    """
    if not outcome_lessons_apply(data) or _outcome_field_problems(row):
        return {}
    return {
        field: row[field] for field in OUTCOME_LESSON_FIELDS if field in row
    }


def _current_lessons(
    records: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Every lesson in the journal, newest last, superseded ones dropped."""
    lessons: dict[str, dict[str, Any]] = {}
    superseded: set[str] = set()
    for record in records:
        if record.get("record_type") != "lesson":
            continue
        payload = record.get("payload")
        if not isinstance(payload, Mapping):
            continue
        lesson_id = str(payload.get("lesson_id", "")) or str(record.get("record_id", ""))
        lessons[lesson_id] = {
            "lesson_id": lesson_id,
            "lesson": payload.get("lesson"),
            "evidence": payload.get("evidence"),
            "falsified_if": payload.get("falsified_if"),
            "at": payload.get("at") or record.get("at"),
            "status": payload.get("status", "held"),
            # Only outcome-review lessons carry these; older rows keep
            # their exact shape.
            **{
                field: payload[field]
                for field in OUTCOME_LESSON_FIELDS if field in payload
            },
        }
        for earlier in payload.get("supersedes") or ():
            superseded.add(str(earlier))
    return [row for lesson_id, row in lessons.items()
            if lesson_id not in superseded]


def recorded_lessons(records: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Lessons in the journal, newest last, superseded ones dropped."""
    return _current_lessons(records)[-MAX_SURFACED:]


def _counts(
    rows: Sequence[Mapping[str, Any]], field: str, allowed: Sequence[str],
) -> dict[str, int]:
    return {
        value: count for value in allowed
        if (count := sum(1 for row in rows if row.get(field) == value))
    }


# ---------------------------------------------------------------------------
# Outcome reviews: which adverse outcomes still lack a lesson
# ---------------------------------------------------------------------------

def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _clip(text: str) -> str:
    text = " ".join(text.split())
    if len(text) <= MAX_OUTCOME_TEXT_CHARS:
        return text
    return text[:MAX_OUTCOME_TEXT_CHARS - 3].rstrip() + "..."


def _payload(record: Mapping[str, Any]) -> Mapping[str, Any]:
    payload = record.get("payload")
    return payload if isinstance(payload, Mapping) else {}


def reviewed_outcomes(
    records: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Every accepted outcome review, journal order: ``{"reviews", "at"}``.

    Superseding a review lesson does not un-review its outcome.
    """
    rows = []
    for record in records:
        if record.get("record_type") != "lesson":
            continue
        payload = _payload(record)
        reviews = payload.get("reviews")
        if not _valid_reviews(reviews):
            continue
        rows.append({
            "reviews": reviews,
            "at": payload.get("at") or record.get("created_at"),
        })
    return rows


def _expectation_text(
    expectation: Mapping[str, Any], baseline: Any,
) -> str:
    kind = _text(expectation.get("kind"))
    if kind == "range":
        return (
            f"in {expectation.get('lower_bound')}.."
            f"{expectation.get('upper_bound')}"
        )
    if kind == "direction":
        return f"{expectation.get('direction')} from {baseline}"
    return kind or "unstated expectation"


def _forecast_misses(
    records: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Forecast outcomes that resolved false, oldest (journal order) first."""
    registered: dict[str, Mapping[str, Any]] = {}
    for record in records:
        if record.get("record_type") == "forecast_registered":
            payload = _payload(record)
            forecast_id = _text(payload.get("forecast_id"))
            if forecast_id:
                registered[forecast_id] = payload
    rows = []
    for record in records:
        if record.get("record_type") != "forecast_outcome":
            continue
        outcome = _payload(record)
        resolved = outcome.get("resolved_outcome")
        if type(resolved) is not int or resolved != 0:
            continue
        forecast_id = _text(outcome.get("forecast_id"))
        outcome_id = (
            _text(record.get("record_id"))
            or f"forecast-outcome:{forecast_id}"
        )
        forecast = registered.get(forecast_id, {})
        metric = forecast.get("metric")
        metric = metric if isinstance(metric, Mapping) else {}
        horizon = forecast.get("horizon")
        horizon = horizon if isinstance(horizon, Mapping) else {}
        expectation = outcome.get("expectation") or forecast.get("expectation")
        expectation = expectation if isinstance(expectation, Mapping) else {}
        metric_name = _text(metric.get("name")) or "its metric"
        thesis = _text(forecast.get("thesis"))
        stated = (
            f"{metric_name} "
            f"{_expectation_text(expectation, outcome.get('baseline_value'))}"
            f" by {horizon.get('target_at') or 'its target'}, "
            f"p={outcome.get('confidence_probability')}"
        )
        happened = (
            f"{metric_name} observed {outcome.get('observed_value')} at "
            f"{outcome.get('event_at') or outcome.get('observed_at')}: "
            "resolved false"
        )
        if outcome.get("invalidated") is True:
            happened += (
                f"; marked invalidated "
                f"({_text(outcome.get('invalidation_reason')) or 'no reason'})"
            )
        rows.append({
            "id": outcome_id,
            "outcome": "forecast_miss",
            "subject": _text(forecast.get("opportunity_id")) or forecast_id,
            "forecast": _clip(f"{thesis} [{stated}]" if thesis else stated),
            "happened": _clip(happened),
        })
    return rows


def _card_signals(
    records: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Closed decision cards with an adverse lifecycle signal, oldest close
    first: every staged leg deleted, or the recommendation deleted or
    rejected. Status words only; no account numbers."""
    from .decision_cards import build_decision_cards

    rows = []
    for card in build_decision_cards(records):
        if card.get("is_open"):
            continue
        instruction_state = _text(card.get("instruction_lifecycle_state"))
        recommendation_state = _text(card.get("recommendation_state"))
        if instruction_state in ADVERSE_INSTRUCTION_STATES:
            happened = f"staged instruction(s) {instruction_state}"
        elif recommendation_state in ADVERSE_RECOMMENDATION_STATES:
            happened = f"recommendation {recommendation_state}"
        else:
            continue
        closed_at = _text(card.get("closed_at"))
        rows.append((
            closed_at or "~",  # unknown close time sorts last
            _text(card.get("card_id")),
            {
                "id": _text(card.get("card_id")),
                "outcome": "card_signal",
                "subject": _text(card.get("subject")),
                "forecast": _clip(
                    f"{card.get('status') or 'decision'}: "
                    f"{_text(card.get('rationale')) or 'no rationale recorded'}"
                ),
                "happened": _clip(
                    f"{happened}, closed {closed_at or 'at an unknown time'}"
                ),
            },
        ))
    rows.sort(key=lambda row: (row[0], row[1]))
    return [row for _, _, row in rows if row["id"]]


def outcome_review_queue(
    records: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Adverse resolved outcomes no accepted lesson ``reviews`` yet.

    Forecast misses first by journal order, then card signals by close
    time: deterministic, and an outcome leaves the list only once a lesson
    reviews it. The work order (runtime/work_order.py) applies the per-day
    budget.
    """
    reviewed = reviewed_outcomes(records)
    done = {row["reviews"] for row in reviewed}
    pending = [
        row for row in _forecast_misses(records) + _card_signals(records)
        if row["id"] not in done
    ]
    return {
        "pending_count": len(pending),
        "pending": pending[:MAX_PENDING_OUTCOME_REVIEWS],
        "recent_reviews": reviewed[-MAX_RECENT_REVIEWS:],
    }


def summarise(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The block the host reads before drawing the same conclusion again."""
    current = _current_lessons(records)
    rows = current[-MAX_SURFACED:]
    return {
        "count": len(rows),
        "lessons": rows,
        "cause_counts": _counts(current, "cause", CAUSES),
        "preventable_counts": _counts(current, "preventable", PREVENTABLE),
        "outcome_reviews": outcome_review_queue(records),
        "what_this_means": ((
            "What you have concluded about deciding, not about any one "
            "position. Check whether a lesson's falsified_if has come true "
            "before relying on it, and say so when one has. Record a new one "
            "by sending \"lessons\": [{\"lesson\": ..., \"evidence\": ..., "
            "\"falsified_if\": ...}] with your cycle; add \"supersedes\" when "
            "it replaces an earlier one. A lesson nothing could contradict is "
            "a slogan, which is why falsified_if is required."
        ) if rows else (
            "No lessons recorded yet. When decision_outcomes lets you "
            "conclude something about how you decide, record it rather than "
            "leaving it in the cycle, or the next run starts from nothing."
        )) + (
            " cause_counts and preventable_counts tally outcome reviews. "
            "outcome_reviews.pending lists adverse outcomes no lesson reviews "
            "yet; answer one only when NEXT_RUN.json lists it as an "
            "outcome_review candidate."
        ),
    }
