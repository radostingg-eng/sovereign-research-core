"""Self-set goals, graded by the Mac (#416 brain review, plan item 8).

Only one goal ever existed, a goal about proving that goals work, and the
host graded it itself. For a cycle whose effective ``as_of`` is strictly
after ``SELF_SET_GOALS_EFFECTIVE_AT``:

  * up to ``MAX_OPEN_GOALS`` goals may be open at once and one cycle may
    create several; a create past the cap is dropped
    (``goal_creation_invalid:<i>:open_goal_cap``);
  * a create's ``success_metric`` must be a key of ``METRICS``: a quantity
    this module computes from the journal. Its ``direction`` and
    ``metric_type`` must equal the metric's, and it adds ``counter_metric``
    (one of that metric's ``counters``), a finite ``counter_limit``, a
    ``falsified_if`` sentence and a deadline 7 to 28 days after
    ``created_at``. Any other create is dropped with a QUALITY warning, so
    the host cannot invent a goal the Mac cannot grade;
  * a goal is immutable. The host sends no progress or close row for it
    (``goal_progress_invalid:<i>:mac_graded_goal``, same for close). A new
    create may name ``supersedes``, an open goal it replaces: the old goal
    is recorded ``superseded`` and is still graded at its own deadline, so
    superseding cannot hide a miss.

``persist_goal_grades`` runs every executor pass, never in admission. At or
after a Mac-graded goal's deadline it appends one ``goal_event`` closing the
goal from the journal as it stood at the deadline: records appended after
the goal's own creation record and at or before the deadline. The terminal
status is ``governance.goal_terminal_status`` on the immutable targets,
``missed`` when no value is measurable, and ``missed`` when the
counter-metric is breached; never ``invalidated`` (N10,
runtime/miss_scoring_cutover.py). An existing grade is never rewritten.

``mac_grading_summary`` is FEEDBACK ``goals.mac_grading`` (the menu: the
allowlisted metrics except ``OFF_MENU``, merit first, with each metric's
trailing values; progress of every open or superseded goal; recent grades)
and carries the NEXT_RUN duty ``goal_setting``: an invitation, ``optional``
whatever the open count, never due (quota review 2026-10-28, finding 11:
"keep 2 to 3" made goals a quota). Both appear only once the generation
time is past the cutover.

Pre-cutover cycles keep today's rules byte for byte: every pass re-admits
history that is not finalized yet, so the gate reads the cycle's own
``as_of``, never the wall clock. The module global is read at call time so
tests can patch it.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta
from functools import cached_property
from typing import Any, Mapping, Sequence

from .cutover_activation import revision_active
from .timestamps import parse_iso_timestamp

SELF_SET_GOALS_EFFECTIVE_AT = "2026-10-31T00:00:00Z"
MAX_OPEN_GOALS = 3
MIN_HORIZON = timedelta(days=7)
MAX_HORIZON = timedelta(days=28)
MAX_FALSIFIED_IF_CHARS = 500
GRADER_AGENT = "runtime-goal-grader"
GRADE_BASIS = "mac_measurement"
SUPERSEDED = "superseded"
GOAL_SETTING_DUTY = "goal_setting"
TRAILING_WINDOWS = (("last_7_days", 7), ("last_28_days", 28))
_NAME_TYPES = frozenset({"equity", "etf"})

HIGHER = "higher_is_better"
LOWER = "lower_is_better"

# The allowlist. A metric with ``counters`` may be a goal's success_metric;
# every metric may be named as a counter_metric of a goal whose metric
# lists it. Windows are journal append times: (goal creation record, end].
# Merit first: this order is the FEEDBACK menu's.
METRICS: dict[str, dict[str, Any]] = {
    "forecast_brier_skill": {
        "direction": HIGHER, "metric_type": "mixed",
        "counters": ("forecast_outcomes_invalidated",),
        "means": ("1 - Brier / frozen-base-rate Brier over the outcomes "
                  "journaled in the window; null below 10 outcomes."),
    },
    "forecasts_resolved": {
        "direction": HIGHER, "metric_type": "controllable",
        "counters": ("forecast_outcomes_invalidated", "forecast_brier_skill"),
        "means": ("Calibratable forecast outcomes journaled in the window."),
    },
    "new_names_opened": {
        "direction": HIGHER, "metric_type": "controllable",
        "counters": ("names_left_new",),
        "means": ("Distinct equity or ETF underlyings whose first "
                  "opportunity_event falls in the window and that no IBKR "
                  "statement record (book_event, book_hints) names."),
    },
    "instructions_staged": {
        "direction": HIGHER, "metric_type": "controllable",
        "counters": ("instructions_deleted", "rule_checks_flagged"),
        "means": ("Verified IBKR creates (order_instruction_event create) "
                  "in the window with no flagged rule_check."),
    },
    "names_left_new": {
        "direction": LOWER, "metric_type": "controllable", "counters": (),
        "means": ("Of the names new_names_opened counts, those whose latest "
                  "opportunity state is still new."),
    },
    "instructions_deleted": {
        "direction": LOWER, "metric_type": "controllable", "counters": (),
        "means": ("Of the instructions staged in the window, those later "
                  "deleted or rejected (journal evidence) in the window."),
    },
    "rule_checks_flagged": {
        "direction": LOWER, "metric_type": "controllable", "counters": (),
        "means": "rule_check records with result flagged in the window.",
    },
    "forecast_outcomes_invalidated": {
        "direction": LOWER, "metric_type": "controllable", "counters": (),
        "means": "forecast_outcome records marked invalidated in the window.",
    },
}


# Volume metrics (quota review 2026-10-28, finding 11): never offered in
# the FEEDBACK menu, so the host is not invited to commit to output. A goal
# that names one is still admitted and graded: removing them from METRICS
# changes admission and needs its own dated cutover.
OFF_MENU = frozenset({"new_names_opened", "instructions_staged"})


def menu_metric_ids() -> list[str]:
    """METRICS ids offered in FEEDBACK, in METRICS order: every success
    metric not in OFF_MENU, and the counters those name."""
    offered = [metric_id for metric_id, spec in METRICS.items()
               if spec["counters"] and metric_id not in OFF_MENU]
    counters = {counter for metric_id in offered
                for counter in METRICS[metric_id]["counters"]}
    return [metric_id for metric_id in METRICS
            if metric_id in offered or metric_id in counters]


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _aware(value: Any) -> datetime | None:
    parsed = parse_iso_timestamp(value)
    if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed


def _finite(value: Any) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(float(value)))


def _iso(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def _after_cutover(observed: datetime | None) -> bool:
    cutover = _aware(SELF_SET_GOALS_EFFECTIVE_AT)
    return (observed is not None and cutover is not None and observed > cutover
            and revision_active("self_set_goals", observed,
                                SELF_SET_GOALS_EFFECTIVE_AT))


def self_set_goals_apply(cycle_as_of: Any) -> bool:
    """True when the cycle's as_of is strictly after the cutover. A
    missing, unparseable or naive as_of stays on the pre-cutover side."""
    return _after_cutover(_aware(cycle_as_of))


def self_set_goals_published(now: datetime) -> bool:
    """True when FEEDBACK and NEXT_RUN may show goals.mac_grading."""
    return _after_cutover(now if now.tzinfo is not None else None)


def is_mac_graded(goal: Any) -> bool:
    """A goal created after the cutover on an allowlisted metric. Only
    post-cutover admission lets such a goal in, so this needs no marker."""
    goal = _mapping(goal)
    metric = METRICS.get(_text(goal.get("success_metric")))
    return bool(metric and metric["counters"]) and self_set_goals_apply(
        goal.get("created_at"))


def relax_mixed_metric(goal: Any, problems: Sequence[str]) -> list[str]:
    """The legacy controllable-only check, waived for a Mac-graded goal
    whose allowlisted metric is mixed and that says so."""
    goal = _mapping(goal)
    metric = METRICS.get(_text(goal.get("success_metric")))
    if (metric and metric["counters"] and metric["metric_type"] == "mixed"
            and goal.get("metric_type") == "mixed"
            and self_set_goals_apply(goal.get("created_at"))):
        return [p for p in problems if p != "metric_type_not_controllable"]
    return list(problems)


# ---------------------------------------------------------------------------
# Admission (cycle as_of after the cutover)
# ---------------------------------------------------------------------------

def _shape_problems(goal: Mapping[str, Any]) -> list[str]:
    problems = []
    metric_id = _text(goal.get("success_metric"))
    metric = METRICS.get(metric_id)
    if metric is None or not metric["counters"]:
        problems.append("metric_not_allowlisted")
    else:
        if goal.get("direction") != metric["direction"]:
            problems.append("direction_not_metric_direction")
        if goal.get("metric_type") != metric["metric_type"]:
            problems.append("metric_type_not_metric_type")
        if _text(goal.get("counter_metric")) not in metric["counters"]:
            problems.append("counter_metric_not_allowed")
    if not _finite(goal.get("counter_limit")):
        problems.append("counter_limit_not_numeric")
    falsified = _text(goal.get("falsified_if"))
    if not falsified:
        problems.append("falsified_if_missing")
    elif len(falsified) > MAX_FALSIFIED_IF_CHARS:
        problems.append("falsified_if_too_long")
    created, deadline = _aware(goal.get("created_at")), _aware(
        goal.get("deadline"))
    if created is not None and deadline is not None and not (
            MIN_HORIZON <= deadline - created <= MAX_HORIZON):
        problems.append("deadline_horizon_out_of_range")
    if "supersedes" in goal and not _text(goal.get("supersedes")):
        problems.append("supersedes_invalid")
    return problems


def validate_self_set_creates(
    create_rows: Sequence[tuple[int, Mapping[str, Any]]],
    *,
    cycle_as_of: str,
    allowed_causes: Sequence[str],
    latest_goals: Mapping[str, Mapping[str, Any]],
) -> list[str]:
    """``goal_creation_invalid:<index>:<problem>`` codes for the creates of
    a post-cutover cycle, in index order: a create without problems counts
    toward the cap and the duplicate checks of the creates after it."""
    from .governance import validate_goal_creation

    now = _aware(cycle_as_of)
    open_goals = {
        goal_id: _mapping(payload.get("goal"))
        for goal_id, payload in latest_goals.items()
        if payload.get("status") == "open" and (
            now is None
            or (deadline := _aware(_mapping(payload.get("goal")).get(
                "deadline"))) is None or deadline > now)
    }
    accepted: list[Mapping[str, Any]] = []
    superseded: set[str] = set()
    errors = []
    for index, row in create_rows:
        goal = _mapping(row.get("goal"))
        problems = relax_mixed_metric(goal, validate_goal_creation(
            row, cycle_as_of=cycle_as_of, allowed_causes=allowed_causes))
        problems += _shape_problems(goal)
        goal_id = _text(goal.get("goal_id"))
        if goal_id and (goal_id in latest_goals or goal_id in {
                _text(g.get("goal_id")) for g in accepted}):
            problems.append("goal_id_conflict")
        target = _text(goal.get("supersedes"))
        if target and target not in open_goals:
            problems.append("supersedes_not_open")
        elif target and not is_mac_graded(open_goals[target]):
            problems.append("supersedes_not_mac_graded")
        elif target and target in superseded:
            problems.append("supersedes_duplicate")
        remaining = [
            existing for existing_id, existing in open_goals.items()
            if existing_id not in superseded and existing_id != target
        ] + accepted
        statement = _text(goal.get("statement")).casefold()
        metric = _text(goal.get("success_metric")).casefold()
        for existing in remaining:
            if statement and statement == _text(
                    existing.get("statement")).casefold():
                problems.append("duplicate_open_statement")
            if metric and metric == _text(
                    existing.get("success_metric")).casefold():
                problems.append("duplicate_open_metric")
        if len(remaining) >= MAX_OPEN_GOALS:
            problems.append("open_goal_cap")
        if problems:
            errors.extend(
                f"goal_creation_invalid:{index}:{problem}"
                for problem in sorted(set(problems)))
            continue
        accepted.append(goal)
        if target:
            superseded.add(target)
    return errors


def mac_graded_update_problems(creation: Any) -> list[str]:
    """A host progress or close row for a Mac-graded goal is dropped."""
    return (["mac_graded_goal"]
            if is_mac_graded(_mapping(creation).get("goal")) else [])


# ---------------------------------------------------------------------------
# Persistence of supersession (post-cutover cycles)
# ---------------------------------------------------------------------------

def persist_supersessions(
    data: Mapping[str, Any],
    journal: Any,
    receipt: Mapping[str, Any],
    *,
    cycle_as_of: Any,
) -> None:
    """Record ``superseded`` for each open goal an admitted create names.
    Skips an existing record, so a re-persist never mismatches."""
    if not self_set_goals_apply(cycle_as_of):
        return
    from .governance import created_goal_states, latest_goal_states

    cycle_id = str(receipt["cycle_id"])
    for row in data.get("goal_observations") or ():
        if not isinstance(row, Mapping) or row.get("mode") != "create":
            continue
        goal = _mapping(row.get("goal"))
        old_id, new_id = _text(goal.get("supersedes")), _text(
            goal.get("goal_id"))
        if not old_id or not new_id:
            continue
        record_id = f"goal:{old_id}:superseded:{cycle_id}"
        records = journal.read()
        if any(r.get("record_id") == record_id for r in records):
            continue
        state = latest_goal_states(records).get(old_id)
        creation = created_goal_states(records).get(old_id)
        if (not state or state.get("status") != "open" or not creation
                or not is_mac_graded(creation.get("goal"))):
            continue
        journal.append(
            record_id=record_id,
            record_type="goal_event",
            agent="sovereign-host",
            caused_by=(f"cycle-receipt:{cycle_id}", f"goal:{new_id}"),
            payload={
                "goal_id": old_id,
                "event": SUPERSEDED,
                "status": SUPERSEDED,
                "superseded_by": new_id,
                "goal": dict(_mapping(creation.get("goal"))),
                "opened_at": creation.get("opened_at"),
                "observed_at": cycle_as_of,
                "created_cycle_id": creation.get("source_cycle_id"),
                "source_cycle_id": cycle_id,
            },
        )


# ---------------------------------------------------------------------------
# Measurement
# ---------------------------------------------------------------------------

class _View:
    """The journal as it stood at ``end`` (append time), with lazily built
    indexes shared by every metric measured against that cutoff."""

    def __init__(self, records: Sequence[Mapping[str, Any]], end: datetime):
        self.end = end
        self.records = []
        self.times: list[datetime] = []
        for record in records:
            if not isinstance(record, Mapping):
                continue
            at = _aware(record.get("created_at"))
            if at is not None and at <= end:
                self.records.append(record)
                self.times.append(at)

    def of_type(self, record_type: str):
        for record, at in zip(self.records, self.times):
            if record.get("record_type") == record_type:
                yield _mapping(record.get("payload")), at

    @cached_property
    def names(self) -> tuple[dict[str, datetime], dict[str, str]]:
        """First ledger time and latest state of each name no IBKR
        statement record (book_event, book_hints) in the view names."""
        from .book_events import canonical_underlying
        held: set[str] = set()
        for kind in ("book_event", "book_hints"):
            for payload, _at in self.of_type(kind):
                rows = [payload, *(
                    row for key in ("premium_hints", "risk_flags")
                    for row in payload.get(key) or () if isinstance(row, Mapping))]
                for row in rows:
                    name = canonical_underlying(row.get("underlying"))
                    if name is not None:
                        held.add(name)
        first: dict[str, datetime] = {}
        state: dict[str, str] = {}
        for payload, at in self.of_type("opportunity_event"):
            identity = _mapping(payload.get("identity"))
            if _text(identity.get("instrument_type")).lower() not in _NAME_TYPES:
                continue
            name = canonical_underlying(identity.get("instrument"))
            if name is None:
                continue
            first.setdefault(name, at)
            if _text(payload.get("to_state")):
                state[name] = _text(payload.get("to_state")).lower()
        first = {name: at for name, at in first.items() if name not in held}
        return first, state

    @cached_property
    def creates(self) -> list[tuple[str, str, datetime]]:
        rows, seen = [], set()
        for payload, at in self.of_type("order_instruction_event"):
            key = (_text(payload.get("cycle_id")),
                   _text(str(payload.get("instruction_id") or "")))
            if (payload.get("operation") == "create"
                    and payload.get("verified_present") is True
                    and key[1] and key not in seen):
                seen.add(key)
                rows.append((*key, at))
        return rows

    @cached_property
    def flagged(self) -> list[tuple[str, str, datetime]]:
        from .decision_rules import RESULT_FLAGGED
        return [
            (_text(payload.get("cycle_id")),
             _text(str(payload.get("instruction_id") or "")), at)
            for payload, at in self.of_type("rule_check")
            if payload.get("result") == RESULT_FLAGGED
        ]

    @cached_property
    def removed(self) -> list[tuple[str, datetime]]:
        from .decision_cards import staged_instructions
        rows = [
            (str(row["instruction_id"]), row["deleted_at"])
            for row in staged_instructions(self.records)
            if row.get("deleted_at") is not None
        ]
        for payload, at in self.of_type("lifecycle_event"):
            instruction = _text(str(_mapping(payload.get("metadata")).get(
                "ibkr_instruction_id") or ""))
            if instruction and payload.get("to_state") in {
                    "deleted", "rejected"}:
                rows.append((instruction, at))
        return rows

    @cached_property
    def forecasts(self) -> list[tuple[Any, datetime]]:
        from .forecast_outcomes import calibration_forecast_outcome_records
        from .forecast_skill import scored_forecasts
        times: dict[str, datetime] = {}
        for record in calibration_forecast_outcome_records(self.records):
            at = _aware(record.get("created_at"))
            forecast_id = _text(_mapping(record.get("payload")).get(
                "forecast_id"))
            if at is not None and forecast_id:
                times.setdefault(forecast_id, at)
        return [
            (row, times[row.forecast_id])
            for row in scored_forecasts(self.records)
            if row.forecast_id in times
        ]


def _inside(at: datetime | None, start: datetime, end: datetime) -> bool:
    return at is not None and start < at <= end


def _metric_value(
    view: _View, metric_id: str, start: datetime, end: datetime,
) -> float | int | None:
    if metric_id in {"new_names_opened", "names_left_new"}:
        first, state = view.names
        opened = [n for n, at in first.items() if _inside(at, start, end)]
        if metric_id == "new_names_opened":
            return len(opened)
        return sum(1 for name in opened if state.get(name) == "new")
    if metric_id in {"instructions_staged", "instructions_deleted"}:
        staged = [row for row in view.creates if _inside(row[2], start, end)]
        if metric_id == "instructions_staged":
            flagged = {row[:2] for row in view.flagged
                       if _inside(row[2], start, end)}
            return sum(1 for row in staged if row[:2] not in flagged)
        ids = {row[1] for row in staged}
        return len({instruction for instruction, at in view.removed
                    if instruction in ids and _inside(at, start, end)})
    if metric_id == "rule_checks_flagged":
        return sum(1 for row in view.flagged if _inside(row[2], start, end))
    if metric_id == "forecast_outcomes_invalidated":
        return sum(
            1 for payload, at in view.of_type("forecast_outcome")
            if payload.get("invalidated") is True and _inside(at, start, end))
    if metric_id in {"forecasts_resolved", "forecast_brier_skill"}:
        rows = [row for row, at in view.forecasts if _inside(at, start, end)]
        if metric_id == "forecasts_resolved":
            return len(rows)
        from .forecast_skill import SKILL_MIN_FORECASTS
        if len(rows) < SKILL_MIN_FORECASTS:
            return None
        brier = sum((r.probability - r.outcome) ** 2 for r in rows) / len(rows)
        reference = sum(
            (r.base_rate - r.outcome) ** 2 for r in rows) / len(rows)
        return None if reference <= 0 else round(1 - brier / reference, 6)
    return None


def _breached(metric_id: str, value: Any, limit: Any) -> bool:
    if not _finite(value) or not _finite(limit):
        return False
    if METRICS[metric_id]["direction"] == LOWER:
        return float(value) > float(limit)
    return float(value) < float(limit)


def _creation_times(
    records: Sequence[Mapping[str, Any]],
) -> dict[str, datetime]:
    """Append time of each goal's creation record (``goal:<goal_id>``)."""
    times = {}
    for record in records:
        payload = _mapping(record.get("payload"))
        if (record.get("record_type") == "goal_event"
                and payload.get("event") == "created"):
            at = _aware(record.get("created_at"))
            goal_id = _text(payload.get("goal_id"))
            if at is not None and goal_id:
                times.setdefault(goal_id, at)
    return times


def measure_goal(
    records: Sequence[Mapping[str, Any]],
    goal: Mapping[str, Any],
    *,
    start: datetime,
    end: datetime,
    views: dict[datetime, _View] | None = None,
) -> dict[str, Any]:
    """Metric, counter-metric and Mac baseline of one Mac-graded goal over
    (start, end]. The baseline is the same metric over the equally long
    window that ends where this one starts."""
    views = {} if views is None else views
    deadline = _aware(goal.get("deadline"))
    created = _aware(goal.get("created_at"))
    span = (deadline - created) if deadline and created else end - start
    metric_id = _text(goal.get("success_metric"))
    counter_id = _text(goal.get("counter_metric"))

    def view_at(cutoff: datetime) -> _View:
        if cutoff not in views:
            views[cutoff] = _View(records, cutoff)
        return views[cutoff]

    value = _metric_value(view_at(end), metric_id, start, end)
    counter = (_metric_value(view_at(end), counter_id, start, end)
               if counter_id in METRICS else None)
    baseline = _metric_value(view_at(start), metric_id, start - span, start)
    return {
        "metric": metric_id,
        "value": value,
        "counter_metric": counter_id,
        "counter_value": counter,
        "counter_limit": goal.get("counter_limit"),
        "counter_breached": (counter_id in METRICS and _breached(
            counter_id, counter, goal.get("counter_limit"))),
        "mac_baseline": baseline,
        "window": {"start": _iso(start), "end": _iso(end)},
    }


def grade(goal: Mapping[str, Any], measured: Mapping[str, Any]) -> dict[str, Any]:
    """met, partially_met or missed from the immutable targets; missed when
    nothing is measurable or the counter-metric is breached."""
    from .governance import goal_terminal_status
    metric_status = goal_terminal_status(goal, measured.get("value")) or "missed"
    return {
        "terminal_status": (
            "missed" if measured.get("counter_breached") else metric_status),
        "metric_terminal_status": metric_status,
    }


# ---------------------------------------------------------------------------
# Executor pass: close Mac-graded goals at their deadline
# ---------------------------------------------------------------------------

def grade_record_id(goal_id: str) -> str:
    return f"goal:{goal_id}:closed:mac-grade"


def planned_goal_grades(
    records: Sequence[Mapping[str, Any]], *, now: datetime,
) -> list[tuple[str, list[str], dict[str, Any]]]:
    from .governance import created_goal_states, latest_goal_states
    created = created_goal_states(records)
    latest = latest_goal_states(records)
    starts = _creation_times(records)
    views: dict[datetime, _View] = {}
    planned = []
    for goal_id, creation in created.items():
        goal = _mapping(creation.get("goal"))
        state = latest.get(goal_id) or {}
        deadline = _aware(goal.get("deadline"))
        start = starts.get(goal_id)
        if (not is_mac_graded(goal) or deadline is None or start is None
                or deadline > now
                or state.get("status") not in {"open", SUPERSEDED}):
            continue
        measured = measure_goal(
            records, goal, start=start, end=deadline, views=views)
        grades = grade(goal, measured)
        counter_text = (
            f"; counter {measured['counter_metric']} "
            f"{measured['counter_value']} vs limit {measured['counter_limit']}"
            f"{' (breached)' if measured['counter_breached'] else ''}")
        payload = {
            "goal_id": goal_id,
            "event": "closed",
            "status": "closed",
            **grades,
            "closure_basis": GRADE_BASIS,
            "graded_by": "runtime/self_set_goals.py",
            "goal": dict(goal),
            "opened_at": creation.get("opened_at"),
            "closed_at": goal.get("deadline"),
            "created_cycle_id": creation.get("source_cycle_id"),
            "source_cycle_id": None,
            "observed_value": measured["value"],
            **{key: measured[key] for key in (
                "counter_metric", "counter_value", "counter_limit",
                "counter_breached", "mac_baseline", "window")},
            **({"superseded_by": state.get("superseded_by")}
               if state.get("status") == SUPERSEDED else {}),
            "evidence": [{
                "evidence_id": grade_record_id(goal_id),
                "source": f"runtime/self_set_goals.py:{measured['metric']}",
                "finding": (
                    f"{measured['metric']} {measured['value']} vs target "
                    f"{goal.get('success_target')} at the deadline"
                    + counter_text),
            }],
            "progress_count": 0,
        }
        planned.append((grade_record_id(goal_id), [f"goal:{goal_id}"], payload))
    return planned


def persist_goal_grades(journal: Any, *, now: datetime) -> dict[str, list[str]]:
    """Append each due grade once. An existing grade with another meaning
    is a conflict in the report, never a rewrite; nothing raises."""
    report: dict[str, list[str]] = {"created": [], "conflicts": []}
    records = journal.read()
    existing = {_text(r.get("record_id")): r for r in records}
    for record_id, caused_by, payload in planned_goal_grades(records, now=now):
        prior = existing.get(record_id)
        if prior is not None:
            if (prior.get("payload") != payload
                    or prior.get("caused_by") != caused_by
                    or prior.get("agent") != GRADER_AGENT):
                report["conflicts"].append(record_id)
            continue
        try:
            _record, created = journal.append_idempotent(
                record_id=record_id, record_type="goal_event",
                agent=GRADER_AGENT, caused_by=caused_by, payload=payload)
        except ValueError:
            report["conflicts"].append(record_id)
            continue
        if created:
            report["created"].append(record_id)
    return report


# ---------------------------------------------------------------------------
# FEEDBACK goals.mac_grading and the NEXT_RUN goal_setting duty
# ---------------------------------------------------------------------------

def _short(value: Any) -> str:
    return "null" if value is None else (
        f"{value:g}" if isinstance(value, float) else str(value))


def _duty(
    rows: Sequence[Mapping[str, Any]],
    open_deadlines: Sequence[datetime],
    left_open: Sequence[datetime],
    now: datetime,
) -> dict[str, Any]:
    cutover = _aware(SELF_SET_GOALS_EFFECTIVE_AT)
    return {
        "id": GOAL_SETTING_DUTY,
        "label": (f"Goals, optional: {len(open_deadlines)} open, at most "
                  f"{MAX_OPEN_GOALS}; set one only when it would change what "
                  "runs do, never to fill a count (host-task.md GOALS)"),
        "due_at": max([cutover, *(t for t in left_open if t <= now)])
        .isoformat(),
        "status": "optional",
        "goals": [
            f"{row['goal_id']}: {row['metric']} {_short(row['value'])}/"
            f"{_short(row['target'])} by {str(row['deadline'])[:10]}; "
            f"{row['counter_metric']} {_short(row['counter_value'])}/"
            f"{_short(row['counter_limit'])}"
            for row in rows if row["status"] == "open"
        ][:MAX_OPEN_GOALS],
    }


def mac_grading_summary(
    records: Sequence[Mapping[str, Any]], *, now: datetime,
) -> dict[str, Any] | None:
    """FEEDBACK ``goals.mac_grading``; None before the cutover."""
    if not self_set_goals_published(now):
        return None
    from .governance import created_goal_states, latest_goal_states
    created = created_goal_states(records)
    latest = latest_goal_states(records)
    starts = _creation_times(records)
    views: dict[datetime, _View] = {}
    rows = []
    open_deadlines: list[datetime] = []
    left_open: list[datetime] = []
    grades = []
    for goal_id, state in latest.items():
        goal = _mapping(_mapping(created.get(goal_id)).get("goal"))
        deadline = _aware(goal.get("deadline"))
        status = state.get("status")
        if status == "open" and deadline is not None and deadline > now:
            open_deadlines.append(deadline)
        elif status == "open":
            left_open.append(deadline or now)
        else:
            left_open.append(_aware(state.get("closed_at")) or _aware(
                state.get("observed_at")) or deadline or now)
        if status == "closed" and state.get("closure_basis") == GRADE_BASIS:
            grades.append({key: state.get(key) for key in (
                "goal_id", "terminal_status", "metric_terminal_status",
                "observed_value", "counter_metric", "counter_value",
                "counter_limit", "counter_breached", "mac_baseline",
                "closed_at")})
        start = starts.get(goal_id)
        if (not is_mac_graded(goal) or start is None or deadline is None
                or status not in {"open", SUPERSEDED}):
            continue
        measured = measure_goal(
            records, goal, start=start, end=min(now, deadline), views=views)
        rows.append({
            "goal_id": goal_id,
            "status": status,
            **({"superseded_by": state.get("superseded_by")}
               if status == SUPERSEDED else {}),
            "statement": goal.get("statement"),
            "metric": measured["metric"],
            "value": measured["value"],
            "target": goal.get("success_target"),
            "partial_target": goal.get("partial_target"),
            "direction": goal.get("direction"),
            "projected_status": grade(goal, measured)["terminal_status"],
            **{key: measured[key] for key in (
                "counter_metric", "counter_value", "counter_limit",
                "counter_breached", "mac_baseline")},
            "deadline": goal.get("deadline"),
            "falsified_if": goal.get("falsified_if"),
        })
    view = views.get(now) or views.setdefault(now, _View(records, now))
    metrics = {
        metric_id: {
            "direction": spec["direction"],
            "metric_type": spec["metric_type"],
            "counters": list(spec["counters"]),
            "means": spec["means"],
            **{label: _metric_value(view, metric_id,
                                    now - timedelta(days=days), now)
               for label, days in TRAILING_WINDOWS},
        }
        for metric_id, spec in ((m, METRICS[m]) for m in menu_metric_ids())
    }
    return {
        "effective_at": SELF_SET_GOALS_EFFECTIVE_AT,
        "open_count": len(open_deadlines),
        "max_open": MAX_OPEN_GOALS,
        "horizon_days": [MIN_HORIZON.days, MAX_HORIZON.days],
        "duty": _duty(rows, open_deadlines, left_open, now),
        "metrics": metrics,
        "goals": rows,
        "recent_grades": grades[-5:],
        "what_this_means": (
            "Goals with a success_metric listed in metrics are graded by the "
            "Mac from the journal at their deadline, never by the host: "
            "met, partially_met or missed against the immutable targets, "
            "missed when nothing is measurable or the counter_metric breaks "
            "counter_limit (above it for a lower_is_better counter, below it "
            "for a higher_is_better one). value counts journal records "
            "appended after the goal's creation record; mac_baseline is the "
            "same metric over the equally long window before it. A goal is "
            "never edited; a create naming supersedes replaces an open goal, "
            "which is still graded at its own deadline. A create row "
            "(goal_observations, a full review): success_metric a key of "
            "metrics with its direction and metric_type, one of its counters "
            "as counter_metric with a counter_limit, a falsified_if "
            "sentence, a deadline within horizon_days and a baseline from its "
            "last_7_days or last_28_days; any other metric is dropped. Never "
            "send progress or close rows."
        ),
    }


def with_mac_grading(
    goals: Mapping[str, Any], records: Sequence[Mapping[str, Any]], *,
    now: datetime,
) -> dict[str, Any]:
    """FEEDBACK ``goals`` plus ``mac_grading`` once published. A failure
    is reported in the section instead of sinking FEEDBACK."""
    try:
        summary = mac_grading_summary(records, now=now)
    except Exception as error:  # noqa: BLE001 - a bad section must not sink FEEDBACK
        summary = {"error": f"{type(error).__name__}: {error}"[:240]}
    return dict(goals) if summary is None else {**goals, "mac_grading": summary}
