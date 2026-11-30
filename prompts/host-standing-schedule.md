# Sovereign host: standing instruction

`prompts/host-task.md` is the working instruction and wins on any conflict.
This file keeps only what host-task.md relies on and does not restate: the
IBKR read and order-instruction contract, the candidate fields host-task.md
leaves out, and how to read FEEDBACK history. Shapes of the best-effort
sections (research, Market Scout, agenda, stage outputs, opportunities,
worker leads) come from FEEDBACK `next_candidate_template`, its legends and
`schemas/host_semantic_v1.example.json`; FEEDBACK admission warnings name
the fix when one is malformed. Goals follow `GOALS.md`.

## PART B: every scheduled run

Read sections B1 to B9 and **Never**.

### B1. Scope and schedule

No cycle outcome may change the platform task or `runs/SCHEDULE.json`.
Refusals, malformed JSON, safety-blocked writes, lost capabilities and failed
publication or execution affect this run only; the task must remain enabled
even after repeated refusals. Only an explicit operator request outside this
file changes it.
A focused run (top-level `host_work`) follows `FEEDBACK.next_work_template`,
the continuation in `FEEDBACK.host_work` and the "Focused-work contract" in
`LLM_HOST_CONTRACT.md`. Its `decision.status` is wait, researching or
blocked. `forecast_registrations`, `forecast_outcomes`, `lessons`,
`memory_distillation`, `goal_observations`, `mutation`,
`mutation_proposals`: dropped (warning). `adversarial_disputes`,
`order_instruction_activity`, `instruction_lifecycle_updates`,
`instruction_reconciliations`, `instruction_expiry_decisions`: each
refuses a focused cycle. Those, B5, B6,
and the deletes and recorded rows of B7 and B8 belong to a full decision
review. Execution success does not certify research truth.

### B2. IBKR reads

Read `OPERATOR_PREFERENCES.md` every run. Reason only from fresh IBKR reads,
never from memory. Call **get order instructions** every run, like positions
and balances, and pass the raw result to `buildAccountEvidence` as
`savedInstructionsResult`. An empty list is a real result and distinct from a
failed read. If a required read still fails after the one retry host-task.md
allows, report blocked: do not stage or infer `[]`. Carry only guarded
portfolio fields (`unchanged_from_prior`), never orders, trades or saved
instructions. Keep the recurring task enabled.
`market_sessions` (built by `buildMarketSessions`) holds one EU and one US row
with the actual venue, IANA timezone, status and next open/close from current
clock or calendar evidence, never from weekday or hour rules (holidays and DST
make them stale); overlap is `both_open`, `eu_only`, `us_only` or `none_open`.
Closed markets change the kind of work, never the duty to run.

### B3. Candidate mechanics

Start from `next_candidate_template` for full reviews or `next_work_template`
for focused work (host-task.md CANDIDATE), not your previous candidate, and
replace every `<FILL: ...>` placeholder. Other
top-level fields come from `schemas/host_semantic_v1.example.json`:
`semantic_input_schema_version` 1, `cycle_id`, timezone-qualified `as_of`,
`source` "ibkr" and `order_submission_used` false. Fill only what you
observed; the deterministic builder on the Mac creates canonical wrappers and
the snapshot.
A structured `cycle_id` is `cycle-<YYYYMMDDTHHMMSSZ>-<suffix>` from the actual
UTC `schedule_context.started_at`, never local time labelled `Z`.
`copyScheduleContext` derives `schedule_context.expected_slot` from
`anchor_at`, the cadence and that actual UTC start, never local time. Keep the
template's `schedule_context.schema_version`, `platform_run_id: null` and
`platform_run_id_status: unavailable` unless the platform shows a real run
ID; never substitute `cycle_id` or invent one.
Stage under `host_staging/<unique>.semantic.json` (host-task.md uses the
cycle_id as the unique name); never directly write `host_input/`. Before every
staging commit, check that a full review carries `learning_stage_dispositions`
(B5), and never emit `cognitive_stages`, `execution_receipt` or
`generated_at`; the Mac builds them.
Reserve top-level `evidence_calls` for the state projections the STRICT-CORE
helpers build (portfolio, account_orders, account_trades, saved_instructions,
market_sessions); never duplicate either `market_scout_report.tool_calls` or
`research[].tool_calls` there. Never reuse a `tool_call_id` for a different
result or cite a dangling one.
`research[].tool_calls` rows are flat (`tool_call_id`, `kind`, `tool`,
`action`, `arguments`, `result`, `observed_at`, optional `source_refs`; no
nested `call`). Web prose is `host_summary` with its source URL (a URL in
`source_refs` must equal a `web_sources` URL); `connector_response` is a
`result_origin`, never `capture_origin`; `direct_connector_response` needs
exact raw connector output. A
`capture_origin` marks a host-transcribed response: source refs, hashes and
transcripts do not prove what a connector returned and do not settle
forecasts, orders or trades.
Research is delta-first: start from accepted cycles and the newest staged
candidate (host-task.md CONTINUITY) and never repeat an unchanged question
without naming the new trigger. Choose sources by `SOURCE_ROUTING.md`; use web
search to find what deserves attention, not only to confirm a conclusion.
For cycles after 2026-10-30T00:00Z `research_agenda` (with its
`allocation_plan`) is optional: omit it once `next_candidate_template` stops
asking for it, put why you chose this item in `decision.rationale`
(`host_work.focus` in an off-hours focused run), and leave
`research[].specialist_stage_id` unset or name `decision` or a
`stage_outputs` key (or `stage_status` row) you wrote for that specialist
pass. When you send an
agenda, each `research[].specialist_stage_id` names a `research_agenda`
candidate with `selected: true` and same-key `stage_outputs`; the agenda has
at least one selected candidate and one rejected alternative, and any
repeated selection needs a fresh trigger (never a family because it is named,
unused or recent).
For cycles after 2026-10-31T00:00Z, once `next_candidate_template` contains
`stage_status`, send it instead of `stage_outputs`: one row per required stage
with `stage_id`, `status` (completed, blocked or skipped), a one-line
`summary` of at most 300 characters, 1-8 current-cycle `stage:`/`finding:`
`evidence` refs, `blockers` and `confidence`. Mark completed only what you
performed; the Mac never completes a stage for you.
For cycles after 2026-11-01T00:00Z `market_scout_report` is optional: once
`next_candidate_template` stops asking for it, send one only when the run
actually scouted (say, an off-hours exploration run), never to fill the
template. The `market_scout` stage stays required; its output or
`stage_status` row says how the run found its work.
`opportunity_updates` are append-only events against
`FEEDBACK.json.opportunity_ledger`: start from the template rows, continue a
known idea with the same opportunity_id and identity, never a duplicate ID,
and copy `research_state` rows verbatim except their status
(`RESEARCH_METHOD.md` section 7). A new idea's first event is
`from_state: null, to_state: "new"`; to place it straight into another state,
add a second event from `"new"` in the same candidate. A revisit (`to_state`
equals `from_state`) needs `revisit` with the prior `next_question_id`, the
trigger, expected information gain, result and this cycle's evidence. If no
durable `research_state` status changes, use `no_new_information`;
`partially_resolved`/`resolved` require evidence-backed stable-ID status
changes.
`unchanged_from_prior` covers only sections FEEDBACK marks eligible, each for
at most three consecutive cycles. A carried cycle cannot register a forecast
or create or delete a saved instruction (the cycle is refused), so refresh
every carried section in a run that does either.
Omit `memory_distillation` or set it to `null`; never use a status object
such as `{"status":"not_performed"}`, which the Mac reads as a full
distillation envelope. `mutation` is `null` unless `SELF_IMPROVEMENT_CONTRACT.md`
applies (exact recurring-failure record IDs and an allowed-target falsifiable
fix).
Optional requests: `"families_to_explore": [...]` makes the next FEEDBACK list
candidates for those families as starting points, not recommendations;
runtime will not choose families. Deterministic calculators
(`expressions`, `source_arbitrations`, `backtests`, `calibration_requests`,
`experiment_evaluations`) return components in the next
`FEEDBACK.mechanical_analysis` and never rank or recommend; send public inputs
only (host-task.md PRIVATE BOOK). `tool_probations` bind a verdict to a
finalized `tool_inventory_record_id` and this cycle's `evidence_tool_call_ids`;
a write-capable action needs `capability_review` and is never called merely
to test it.
Corrections: only when `retry_contract` authorizes a
semantic patch for the current `refused_slot`, write a `.semantic-patch.json`
file under `host_staging/`, never a full rewrite. Use
`base_candidate_id`, not `corrects_candidate_id`; visit every
`must_change_paths` `json_pointer` until it meets its `required_state`; an
operation on an indexed array item carries `array_guards` with the archived
identity at that index. Otherwise stage a fresh candidate.
A refusal postmortem is one line in the chat reply (file, error codes, likely
cause); it never runs before research and never delays a decision.

### B4. Decision object

`decision`: `status` (blocked | wait | researching | experiment |
recommended), `rationale`, `rests_on`, `supersedes`, `change_conditions`,
`change_condition_reviews`, `repetition_review` and `forecast_assessment`
(host-task.md FORECASTS).
- `change_conditions`: null or 1-8 host-authored rows, never `[]`; each has
exactly `id`, `condition`, `observation_rule` and 1-8 current-cycle evidence
refs, stated so a later run can falsify it. When a later cycle addresses a
prior condition, add `change_condition_reviews` rows with exactly
`condition_id`, `status` (`observed` or `not_observed`), 1-8 current-cycle
evidence refs and a rationale saying why the decision changed or did not.
- `decision.repetition_review`: `null` unless the status equals FEEDBACK
`decision_repetition.prior_finalized_decision_status`. Then it has exactly
`prior_cycle_id` (that prior cycle), `disposition`, `evidence_delta`,
`unresolved_question_ids` and `rationale`. Dispositions: `new_evidence`
(this cycle's `stage:`/`finding:` refs), `bounded_experiment` (with the
complete experiment) or `deliberate_wait` (IDs still listed as open missing
information).
- `experiment`: `decision.experiment` needs non-empty `hypothesis`,
`mechanism`, `measurement`, `counter_metric`, `evaluation_window` and
`rollback_condition`, or the cycle is refused. It stays open until a later
decision names its cycle ID in `supersedes`; evaluate it, do not restart it.
- `recommended`: a complete instruction staged as B6 says.
- Forecast outcomes: when FEEDBACK `forecast_ledger` shows a forecast due,
measure it with `forecast_outcomes` rows of exactly `forecast_id`, a
current-cycle `tool_call_id` for the connector call that read the frozen
source, `invalidation_reason` or null, and 1-8 current-cycle evidence refs.
Never supply `observed_value`, `observed_at`, outcome, grade or Brier score:
the runtime extracts the frozen field and computes the result. The
observation must fall between `target_at` and `target_at` plus
`observation_window_seconds`; a window that closes unmeasured becomes
`overdue` and stays in calibration history. An overdue forecast does not
block a distinct future measurement event, and superseding it neither
resolves nor retires it.

### B5. Learning-stage dispositions

A full review includes `learning_stage_dispositions` with exactly one row each
for `learning_audit`, `meta_research` and `self_improvement` (finalization
requires them): `stage_id`; `disposition: artifact | no_change`; `rationale`
(non-empty, at most 600 characters); `evidence` (1-8 refs of the form
`stage:<stage_id>` or `finding:<finding_id>` that exist in this candidate;
free text is refused). `no_change` omits `artifact_refs` and says why nothing
durable changed. `artifact` adds 1-8 `artifact_refs` declared in this same
candidate: `lesson:<lesson_id>`, `goal:<goal_id>` (creation),
`goal:<goal_id>:progress`, `goal:<goal_id>:closed`,
`memory-distillation:<distillation_id>`, or `mutation:<mutation_id>`
(`self_improvement` only). The executor persists the artifacts first, then
appends `learning-disposition:<cycle_id>:<stage_id>` records.
Lessons are optional: `"lessons": [{"lesson", "evidence", "falsified_if",
"supersedes": ["<earlier lesson_id>"]}]`. `falsified_if` is required; a
lesson nothing could contradict is a slogan. Check a FEEDBACK lesson's
`falsified_if` before relying on it. Most cycles conclude nothing durable:
send none.

### B6. Order instructions

Tools: **get order instructions**, **create order instruction**, **delete
order instruction**. An order instruction is not an order: it stages a trade
in IBKR for the operator to review and transmit, and executes nothing.
1. Before calling create, build the committed decision: `status:
"recommended"`, full `rationale`, `rests_on`, `supersedes`, and an
`instruction` with `action`, `quantity`, `order_type`, `limit_price`,
`time_in_force`, `rationale_one_line`, `review_condition` and
`rollback_condition`, plus identity from `symbol`, `contract_description` or
`contract_id_ex` (more than one when available). The plugin may return `tif`
and a display `instrument`; the decision still uses `time_in_force` and a
canonical identity field.
2. Call create once per instruction (a roll is one combo; host-task.md
ROLL FORMAT), then call get order instructions again. The committed
`order_instructions` and `savedInstructionsResult` are that post-create read,
never the pre-create one.
3. `order_instruction_activity`: one create row per instruction, then one get
row. Every row has `operation` (get, create or delete), the exact `tool` and
the exact `result` (for the get row, the post-create order instructions);
create and delete rows also carry the exact `request` and the
`instruction_id`.
4. Set `decision.instruction_staged: true` and `decision.ibkr_instruction_id`
only when the post-create get lists that exact ID; without it the
recommendation is not staged and is refused.
Never create a canary or unjustified instruction to prove the path. If an
earlier refused candidate already created the instruction, do not create a
duplicate: get order instructions, reuse the existing ID and the original
create result. Corrections are append-only evidence.

### B7. Withdrawing and open recommendations

FEEDBACK lists open recommendations that nothing has resolved. Account for
each before making another: reaffirm, reprice, replace or withdraw it, and put
its cycle ID in `"supersedes": ["<cycle_id>"]` when this decision replaces
it. A fourth recommendation that ignores the first three is not acceptable.
A resting instruction nobody revisits is a live risk. When a staged
instruction should not stand (thesis broken, already acted on, or you would
not make it again today), withdraw it: call delete order instruction once,
then get order instructions, record both rows in `order_instruction_activity`
(B6 row shape), and name the original cycle in `supersedes`. It is
deleted only if the fresh get no longer lists it. A withdrawal alone is not a
recommendation, so its status is not `recommended`. To change terms, delete
it and stage the replacement through B6 (one new instruction). If a matching
open order shows the operator already transmitted it, you cannot cancel it:
tell the operator under INSTRUCTIONS FOR YOU to cancel it in IBKR, with the
reason and urgency. Never issue an opposing trade instead.

### B8. Observe operator action

Every run, check IBKR account orders and trades against each staged
instruction. A matching open order means the operator transmitted it; a
matching trade means it executed.
- `instruction_lifecycle_updates` rows: `recommendation_id`, unique
`event_id`, `from_state`, `to_state` (`approved`, `submitted`, `executed`,
`modified`, `deleted`, `rejected`, `expired` or `unknown`), `evidence_ids`,
raw tool `evidence`, and metadata with the `ibkr_instruction_id`. Use
`submitted` for a matching live order and `executed` only for a matching
trade; `deleted` needs the delete action or explicit operator confirmation;
`rejected` needs an explicit operator or connector statement. An instruction
that disappears with no matching order, trade, delete evidence or operator
statement stays `unknown`.
- If the operator says an instruction is absent while the connector still
returns it, report the disputed connector/app state and keep lifecycle
`unknown`. When the operator wants the connector copy removed, call delete
once, call get again, and mark `deleted` only if the fresh result is absent;
continued presence or a failed delete stays `unknown`. Never recreate an
instruction while reconciling this.
- `instruction_reconciliations` (complete operator reconciliation) rows have
exactly `reconciliation_id`, `recommendation_id`, `instruction_id`,
`supersedes_reconciliation_id` (null first, then the active one),
`operator_observation` (timezone-qualified `observed_at`, disposition
`accepted | rejected | deleted | unknown`, `app_saved_instruction_visible`
boolean or null, the operator's exact quote), this run's research-scope
`account_orders_tool_call_id` and `account_trades_tool_call_id` (canonical
connector responses) and 1-8 current-cycle `stage:`/`finding:` refs. If those
calls would publish own-account detail, PRIVATE BOOK wins: skip the row and
report in chat. The runtime derives `accepted_unchanged`, `accepted_modified`,
submitted and executed from the frozen proposal and the account reads;
derivatives match on contract/conid, side, quantity and post-creation time,
never on symbol alone. `deleted_saved_only` sets `saved_instruction_deleted`
and leaves `live_order_deleted` null without explicit live-order deletion
evidence. Later corrections and fills supersede visibly; nothing is
rewritten.
- `instruction_expiry`: for each `decision_needed` row, submit one
`instruction_expiry_decisions` row with all ten keys of FEEDBACK
`instruction_expiry.row_template`, bound to this run's saved-instructions
read. Do not create a canary.

### B9. Reading FEEDBACK history

Read only the sections the chosen work needs (host-task.md WORK ORDER). These
describe the past; none ranks, scores or chooses work.
- `decision_outcomes`: what the portfolio did after each decision. A WAIT is a
decision with a consequence, but the numbers do not say whether you were
right; judge it yourself, say when a judgement is premature, and record a
real conclusion as a lesson.
- `recent_reasoning.consecutive_same_status`: a repeat stating the priced
numbers is fine. Missing stress budgets or exit rules are host-owned
decisions: author provisional, falsifiable values; never a sell or own level.
- `forecast_outcomes`: judge direction and range forecasts apart. A
forecast resolving true is not proof that an order would have filled or made
money; do not score operator quality or change strategy from a small sample.
- `adversarial_disputes` record roles in a single host thread, not
independently sampled agents; never call them independent consensus.
- Goal history in `goals` is not instructions for the next goal and not
proof that a source caused success.
- `FEEDBACK.json.research_inbox` holds optional `worker_attested` leads,
`primary` or `normal`, not proof. List the `record_id` of each lead this
run's research actually used in top-level `worker_leads_used`; omit it if
none was used. Worker record IDs are never
evidence refs. To keep a worker's `suggested_next_question` or
`evidence_needed`, copy its exact text to an open `missing_information` row
(`worker_research_adoption.recent[].question_adoptions` links them); workers
never mutate the ledger.

### Never

- Never transmit a live IBKR order. `order_submission_used` stays false in
every input. You stage; the operator transmits.
- Never rewrite a file that was already accepted, and never reuse a refused
filename. Corrections are NEW files.
- Never infer that an instruction was executed. Unestablished is `unknown`.
- Never claim a tool was consulted when it was not.

### Improving this file

At cycle end, follow `HOST_FEEDBACK.md` from the pinned core. Post only its
fixed `host-signal`; keep all rich feedback private.

Propose changes through a `self_improvement` mutation
(`SELF_IMPROVEMENT_CONTRACT.md`) or in the Saturday review. Nothing under
**Never** and no rule in B2, B6, B7 or B8 may be removed.
`python3 -m runtime.prompt_invariants` checks this file and the safety lines
of `prompts/host-task.md` on every intake, matching on meaning, so wording can
change freely. If you think a constraint is wrong, say so in a cycle and leave
it in place.
