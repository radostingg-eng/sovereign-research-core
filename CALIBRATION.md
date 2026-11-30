# Outcome-Linked Calibration v1

Calibration measures whether the research system's predictions and process choices are useful. It does not optimize for prediction volume.

## Required dimensions

For each closed or otherwise measurable recommendation, record:
- original score and score bucket
- strategy id/version
- instrument / expression
- sector and region
- holding-period bucket
- source mix
- expected return and downside range
- realized result when observable
- counterfactual result
- maximum adverse excursion when available
- thesis validation state
- execution state

## Ex-ante registration contract

When current evidence supports a falsifiable numeric view, the host registers
it before outcomes are observable. The immutable record freezes:

- the durable opportunity and decision snapshot link
- the numeric metric, unit, baseline, exact observation source and field
- the future target timestamp
- either a strict up/down event (ties resolve false) or an inclusive range
- confidence probability
- optional benchmark and unexecuted entry context
- risk assumptions, portfolio context, invalidation condition and evidence

A benchmark is context for benchmark-relative analysis; it does not redefine
the forecast event. A revision is a new record with
`supersedes_forecast_id`. Invalidation is measured as a separate outcome
disposition and never removes the original forecast from calibration.

Each forecast freezes `observation_window_seconds`. At maturity the host
references a current connector tool call; the runtime extracts the frozen
field and computes the outcome. A forecast whose window closes without a
measurement is overdue and remains in the matured denominator. It does not
block a distinct future measurement event. Superseding an overdue forecast
neither resolves nor retires it; exact event duplicates remain forbidden.

### Mac-resolved SEC XBRL forecasts (#416 Phase 2a)

From cycles effective after 2026-10-28T00:00Z a forecast may carry an
optional `resolution` contract of kind `sec_xbrl`: exact CIK, us-gaap
concept, USD unit, divisor, duration period, original form (`10-Q` or
`10-K`, never `/A`) and the prior-period baseline fact the host cited.
Registration validates it without network access; an invalid contract drops
only that forecast. Before the cutover the key is an unknown field, as
before. `runtime/forecast_resolver.py` runs once per local primary executor
pass (never during admission or replay; `SOVEREIGN_FORECAST_RESOLVER=0`
disables it) and scores matured forecasts from SEC companyconcept: exact
start/end, earliest `filed` original form, identical (accn, val) collapsed.
Before scoring it checks the SEC submissions index: an 8-K item 2.02
accepted after the period end and at or before registration means the
results were already public. Terminal, unscored statuses (never a miss):
`ambiguous` (distinct earliest values), `baseline_unverified`,
`filed_before_registration` (filed on or before the registration date),
`public_before_registration`, `source_not_found` (HTTP 404) and
`no_matching_fact` (none 120 days after target_at plus the window). No fact
before that is pending; any other source failure, including the submissions
check, is retried and never scored. Each pass fetches at most five concepts
and rotates its start with the pass hour so failing forecasts cannot starve
the rest. A late filing still resolves with `lateness_seconds`. The raw
responses are stored under `tool_artifacts/sha256` and cited by the
outcome. The Mac owns these
outcomes: a host `forecast_outcomes` row for one is quarantined and cannot
invalidate it. Calibration reports the `mac_resolver:sec_xbrl` stratum
separately (`resolver_calibration`, and `resolver_stratum` in
`ops/maturity_status.py`) and never pools it with host-measured outcomes.

## Metrics

Track by bucket:
- hit rate / directional accuracy
- calibration of score to outcome
- median and distribution of realized return
- downside / drawdown
- excess versus best counterfactual
- turnover and capital usage
- false-positive rate
- avoided-loss rate for rejected ideas
- source contribution

## Empirical dataset feedback

`FEEDBACK.json.empirical_calibration` joins immutable forecasts to computed
forecast outcomes and, only when cycle identity matches exactly, instruction
reconciliations. It exposes:

- persisted probability calibration as the sole Brier/log-loss source
- per stratum (source, kind, unit), Brier skill against a base rate frozen
  from outcomes journaled before each forecast's registration receipt and
  observed by its registration time (`skill_vs_frozen_base_rate`), over the
  same persisted outcomes
- effective n (event clusters on one underlying within 3 NYSE trading days)
  next to raw n, with cluster-weighted true rate and Brier (`clustered`); see
  `docs/EVALUATION_RECORDS.md`, "Third slice as built"
- direction-only recommendation/acceptance/rejection forecast rates, excluding
  invalidated outcomes (`directional_decision_metrics`) and, so an invalidation
  cannot hide an adverse outcome, including them
  (`directional_including_invalidated`)
- range forecasts separately through probability calibration
- unit/kind/direction-stratified observed deltas
- accepted unchanged/modified, submitted, executed and no-fill counts
- unmatched forecasts, unmatched reconciliations, open, overdue, invalidated
  and disputed records

These are descriptive claims. A forecast resolving true does not prove a
trade would fill or make money. Rejected forecast true rate is not a trade
counterfactual. Operator quality is not scored. Small or absent denominators
remain `insufficient_data`, and no metric changes prompts, strategies or
weights automatically.

## Rules

1. Do not change weights from a single result or short sample.
2. Require out-of-sample or forward evidence for material parameter changes.
3. Separate selection skill from execution luck.
4. Compare results with the opportunity actually available at the decision time.
5. Preserve failed and rejected ideas; they are calibration data.
6. Do not count unrealized mark-to-market as a completed outcome unless the evaluation explicitly uses mark-to-market.
7. Measure the exact source and field frozen at registration; do not choose a
   more favorable source after the target date.
8. Preserve superseded and invalidated forecasts in the denominator or a
   separately reported disposition bucket. Never silently drop them.

## Promotion threshold

A strategy or scoring change requires repeatable advantage over its benchmark/counterfactual, stability across reasonable parameter changes, and acceptable portfolio risk. Exact thresholds are agent-selected and must be documented for each experiment.

## Current calibration state

The persistent state correctly starts with `insufficient` calibration until a meaningful outcome-linked sample exists. Seed priors are not treated as learned weights.
