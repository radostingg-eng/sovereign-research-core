# Agent-Authored Goals v3

Goals are generated from the current system state, not copied from a static checklist.

The append-only audit journal is the live authority for goals created by host
cycles. Files under `goals/` are historical seed/import records and grading
history; they do not override a journal-backed open goal.

## Goal contract

Each cycle may produce a small set of goals chosen by the agent. Each goal contains:

```json
{
  "goal_id": "string",
  "created_at": "timestamp",
  "category": "agent-invented category",
  "statement": "what the agent intends to improve",
  "deadline": "timestamp",
  "success_metric": "measurable quantity",
  "success_target": "agent-selected target",
  "partial_target": "agent-selected partial-success boundary",
  "evaluation_rubric": "brief grading method",
  "metric_type": "controllable|observable|mixed",
  "baseline": "known starting point or unknown",
  "direction": "higher_is_better|lower_is_better",
  "caused_by": ["record ids"]
}
```

## Goal quality

Goals must be grounded in the current portfolio and research state. The agent should reject goals that depend on impossible prerequisites, presume future market outcomes, or merely restate activity without a learning objective.

At least one goal should address financial or portfolio quality when the current state provides a measurable way to do so, but the system must not manufacture a numeric target solely to satisfy a quota.

Separate:

- **Controllable:** research completed, experiments evaluated, theses refreshed, evidence gaps closed, recommendations compared with alternatives.
- **Observable:** P&L, drawdown, exposure, realized volatility and market outcomes.
- **Mixed:** decisions whose outcome depends on both agent behavior and market response.

## Grading

At or after the deadline, a measured closure supplies fresh evidence and a
finite observed value. The runtime compares that value with the immutable
`partial_target` and `success_target`, using the declared direction, to compute
`met`, `partially_met`, or `missed`. Equality with the success boundary is
`met`; equality with the partial boundary is `partially_met`.

An `invalidated` closure is allowed before or after the deadline only when
current evidence shows that the premise became ungradable or irrelevant.
Poor progress is a measured result, not invalidation.

Every closure includes causal analysis of what worked, what failed, the
decisive cause, a counterfactual, and the next process change. The journal
stores lifecycle `status: closed` separately from the runtime-computed
`terminal_status`.

Ungraded expired goals are an integrity signal. They should reduce confidence in the system's self-assessment and trigger process repair rather than being silently discarded.

## Progress events

After creation, a later cycle may append one progress event for the open goal.
The host supplies the existing `goal_id`, cycle observation time, finite numeric
value, assessment, and current-cycle evidence. It cannot replace the goal
snapshot or claim a terminal status.

The runtime copies the immutable creation snapshot into the event and computes
the previous value, delta, and direction-aware distance remaining to the
target. Values may improve, remain flat, regress, or pass the target. Every
progress event remains `open`; only terminal grading may close a goal.

Expired open goals may still receive progress. This prevents a missed deadline
from making the journal unwriteable before the terminal grading slice exists,
while still exposing the goal as expired in feedback.

## Goal evolution

A goal generator can itself be evaluated. Track whether goals lead to useful experiments, better portfolio decisions, cleaner theses or measurable process improvements. Retire goal patterns that repeatedly create busywork or incentives to game metrics.

## Quality attribution

`FEEDBACK.json.goal_attribution` derives a census from the latest valid closed
state of each journal-backed goal. It keeps `met`, `partially_met`, `missed`,
and `invalidated` separate and groups those outcomes by:

- the immutable goal pattern: category, metric type, and direction;
- cause IDs recorded when the goal was created;
- evidence sources cited when the goal was closed.

Each cause or source counts at most once per goal. Missing creation provenance
reduces the reported coverage rather than being reconstructed from a copied
close snapshot. Malformed terminal states are reported as excluded.

These groups are descriptive associations, not source rankings or proof of
causation. Cause IDs mix recurring stage names with per-cycle finding and
decision-evidence IDs. Closure sources omit evidence cited only during
progress. Goals are sequential rather than independent samples, so the agent
must consider sample count and coverage before drawing a lesson.

## Incremental runtime rollout

The runtime supports one open, controllable, machine-gradable goal, append-only
progress observations, evidence-backed terminal closure, and derived
closed-goal attribution. No attribution block can prescribe a strategy or
portfolio action. For cycles after 2026-10-31 the next section replaces the
one-goal limit and host grading.

## Mac-graded self-set goals (cycles after 2026-10-31T00:00:00Z)

`runtime/self_set_goals.py` (`SELF_SET_GOALS_EFFECTIVE_AT`, keyed on the
cycle's own `as_of`; earlier cycles keep the rules above byte for byte).
The host proposes goals; the Mac measures and grades them from the journal,
code the host cannot edit.

- **Open goals:** none required, at most 3. NEXT_RUN duty `goal_setting` is
  an invitation: `optional` whatever the open count, never due (operator
  2026-10-28: "it should suggest when it can suggest, not out of thin
  air"), and lists one progress line per open goal. Set a goal only when it
  would change what runs do. One cycle may create several goals; a create
  past the cap is dropped (`open_goal_cap`).
- **Allowlist:** `success_metric` must be a key of
  `self_set_goals.METRICS` that has counters: `forecast_brier_skill`
  (calibration, `metric_type: mixed`), `forecasts_resolved`,
  `new_names_opened` (discovery) and `instructions_staged` (book).
  `direction` and `metric_type` must equal the metric's. Any other create is
  dropped with `goal_creation_invalid:<i>:metric_not_allowlisted`. FEEDBACK
  `goals.mac_grading.metrics` is the menu, merit first, with `last_7_days`
  and `last_28_days` values: it never offers the volume metrics
  `new_names_opened` and `instructions_staged` (`OFF_MENU`), which stay
  admitted and graded for a goal that names one until a dated cutover
  removes them.
- **New fields:** `counter_metric` (one of that metric's counters:
  `names_left_new`, `instructions_deleted`, `rule_checks_flagged`,
  `forecast_outcomes_invalidated` or `forecast_brier_skill`),
  finite `counter_limit`, `falsified_if` (at most 500 characters), optional
  `supersedes`. The deadline is 7 to 28 days after `created_at`. Baseline,
  partial and success targets keep the strict directional order above.
- **Immutable:** no host progress or close row for a Mac-graded goal
  (`mac_graded_goal`, dropped). A create naming `supersedes` (an open goal)
  records `goal:<old>:superseded:<cycle_id>`; the old goal leaves the open
  count but is still graded at its own deadline.
- **Window:** journal records appended after the goal's own creation record
  (`goal:<goal_id>`) and at or before the end (now for progress, the
  deadline for grading). `mac_baseline` is the same metric over the equally
  long window before it.
- **Grading:** each executor pass, at or after the deadline, the Mac appends
  `goal:<goal_id>:closed:mac-grade` (`agent: runtime-goal-grader`,
  `closure_basis: mac_measurement`) with `observed_value`, counter value and
  limit, `counter_breached`, `metric_terminal_status` and `terminal_status`:
  met, partially_met or missed from the immutable targets; missed when no
  value is measurable or the counter is breached (above the limit for a
  lower_is_better counter, below it for a higher_is_better one). Never
  invalidated. An existing grade is never rewritten.
- **Progress:** FEEDBACK `goals.mac_grading.goals` (value, target, counter,
  `projected_status`, `mac_baseline`, deadline, `falsified_if`) and
  `recent_grades`. The host reports each open goal on its chat reply's
  goals line.

## Host wire format (`goal_observations`)

Moved here from the standing prompt's Part B (#416 trim); the runtime
(`validate_goal_observations`) enforces it and FEEDBACK admission warnings
name the fix. Goals are optional and best-effort. Read
`FEEDBACK.json.goals` before proposing: one open goal is allowed and a
second goal is refused (until the Mac-graded section above takes over for
cycles after 2026-10-31).

Every `goal_observations` entry is an object with exactly one supported
`mode`: `create`, `progress` or `close`. Omitted, blank, legacy `grade` and
invented modes are refused.

- **Create** (at most one row): `"mode": "create"` and a `goal` with
  `goal_id`, `created_at` exactly equal to this cycle's `as_of`, host-authored
  `category`, controllable `statement`, future timezone-qualified `deadline`,
  `success_metric`, finite `success_target`, `partial_target`,
  `evaluation_rubric`, `metric_type: "controllable"`, a known finite
  `baseline`, `direction: "higher_is_better" | "lower_is_better"` and
  current-cycle `caused_by`. Create a goal only when the agenda reveals a
  measurable gap worth closing. Numeric values are host judgments, not
  runtime thresholds. Do not create activity goals, duplicate an open goal,
  use `unknown` as a baseline, reuse a prior `goal_id`, or break the strict
  directional order of `baseline`, `partial_target` and `success_target`.
- **Progress** (at most one row per cycle): `"mode": "progress"`, the existing
  `goal_id`, `observed_at` exactly equal to this cycle's `as_of`, finite
  `observed_value`, an `assessment`, current-cycle `evidence` rows
  (`evidence_id`, `source`, `finding`) and `caused_by`. Never repeat or
  rewrite the goal snapshot or send status, grade, result, outcome, verdict,
  score or final fields. Reaching the target does not close the goal, and an
  expired goal stays open until terminal evidence resolves it.
- **Close** (at or after the deadline): `"mode": "close"`, the existing
  `goal_id`, cycle-matching `observed_at`, `closure_basis: "measurement"`,
  finite `observed_value`, current-cycle `evidence` and `caused_by`, and
  `analysis` with `causal_summary`, `worked`, `failed`, `counterfactual` and
  `next_change`. `analysis.worked` and `analysis.failed` are JSON lists, not
  prose strings. `caused_by` cites actual current-cycle `stage:<id>` or
  `finding:<id>` records; `goal_review` is not a canonical stage. Use
  `closure_basis: "invalidated"` only when the premise became ungradable or
  irrelevant: omit `observed_value`, add a non-empty `invalidation_reason`
  and keep the same evidence and causal analysis. Poor progress is not
  invalidation. The runtime computes met, partially_met or missed from the
  immutable targets; one cycle cannot both progress and close a goal, and
  closing creates no replacement.
- **Deadline misses are misses (N10).** A goal's own falsifier is its
  deadline passing short of target, so invalidation counts only when it is
  observed strictly before the deadline. For cycles after
  `2026-10-30T00:00:00Z` (`runtime/miss_scoring_cutover.py`) a close that
  declares `invalidated` at or after the deadline is still kept, but the
  runtime records `terminal_status: "missed"` with
  `invalidation_declined: "invalidation_after_deadline"` and warns
  `goal_invalidation_after_deadline`. Earlier records are never rewritten;
  FEEDBACK `goals.recent_closed[].scored_terminal_status` reads them the
  same way (the 2026-10-09 close of `goal-20260918-live-goal-lifecycle`
  reads as missed).
- **Re-grades are append-only records (N10).** A `goal_regrade` journal
  record (`runtime.governance.append_goal_regrade`) corrects the terminal
  status of a closed goal without rewriting its close: it names the closing
  record (`regrades_record_id`, also its cause), `from_status`, the new
  `terminal_status`, a reason and `regraded_at`. Goal summaries and
  attribution read the latest re-grade of the current close
  (`latest_goal_regrades`): `terminal_status` is the re-grade and
  `original_terminal_status` the recorded close.

A learning-stage disposition cites goal artifacts as `goal:<goal_id>`
(creation), `goal:<goal_id>:progress` or `goal:<goal_id>:closed`.
