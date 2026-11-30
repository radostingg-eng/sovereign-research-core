# Running a host cycle

The host has IBKR access and can write to this repository but cannot execute
anything: its shell has no network. An executor with the repository can run
the runtime but has no IBKR. Neither closes the loop alone.

So the host commits what it observed and decided, and an executor runs the
cycle against that committed input and persists a real receipt.

## Focused host work

Use `host_input/FEEDBACK.json.next_work_template` for one host-chosen job.
The source remains semantic schema 1; the presence of `host_work` selects
canonical schema 5. The runtime records exactly `portfolio`, `host_work`
and `decision`, not the full cognitive pipeline. All account-evidence,
credential, schedule, provenance and file/journal checks still apply.

The host supplies a stable `work_id`, free-form `focus` and `question`,
actual `result`, evidence references, blockers and exact `next_step`.
Work status is `in_progress`, `completed` or `blocked`; this is separate
from whether the executor successfully stored that run. When resuming,
retain the work ID and cite the finalized `resumes_cycle_id`. Read the
bounded continuation in `FEEDBACK.host_work`, not the large raw journal.

The host can change focus with a reason instead of repeating a stalled
scan or listing every unrelated question as a rejected alternative.
There is no fixed rotation and no Mac-authored research. Use full review
for recommendations, experiments or learning-artifact promotion. Focused
decisions are only `wait`, `researching` or `blocked`.

`admission.research_delivery` describes content changed by quarantine.
`retained` is not a judgment that the research is true or complete.
`admission.quarantine_notes` (only when present) lists
`quarantine_target_not_found:<code>`: admission warned on a row it could
not find, so that row was kept as sent; fix it at the source.
The existing Gates still certify full-cycle receipts; focused work has
an explicit `focused_work_not_full_cycle` exclusion instead of silently
being counted as every cognitive stage having run. No threshold is changed.

## The host stages

`host_staging/<unique>.semantic.json`, using
`schemas/host_semantic_v1.example.json`. The host supplies real observations,
evidence, reasoning, stage outputs, and decisions. The deterministic builder
creates the canonical stage graph, call/provenance envelopes, evidence
projections, duplicated decision fields, and pretty JSON. It never invents
missing analysis. The host never writes canonical `host_input/` cycle files
directly.

An option-price or other research observation belongs in
`research[].tool_calls`, not a top-level evidence wrapper without a portfolio
or market-session projection. If the same `tool_call_id` names differing
results in two places, reconcile both against the real captured call. Do not
drop either result or relabel a research observation to pass validation.
Structural refusals leave full canonical validation pending. The feedback
publisher verifies the SHA-256 of any refused archive before offering it for
repair. Intake rechecks the archive for a correction. The host copies the
exact SHA-qualified candidate ID but needs no hashing tool of its own.
An in-memory draft is not staged: the host must make the normal GitHub
create_file call, report `not_called` when no call occurred, and quote only an
observed refusal. Correctable structural refusals use the same-run
retry_contract and immutable archive; they are not safety denials.

An explicit safety denial stops candidate publication for this run. Do not
retry the denied call, encode the same content differently, or use another API,
relay, endpoint, identity or surface to bypass the block. Report the exact
denied operation and error. Missing required authorized evidence stays blocked;
never infer empty observations. Do not assume a later run grants permission.
Both schedules remain enabled and unchanged.

Git-object or relay recovery is allowed only for a confirmed transport failure
without a safety denial. Use the current base_tree and verify the full tree;
non-fast-forward recovery starts from the latest main ref. Unknown errors do
not grant permission. This boundary also applies to canonical promotion.

- `source: "ibkr"`, an authoritative `as_of`, and `order_submission_used: false`
  stated explicitly. An absent key is refused: silence is not a denial.
- `snapshot`, `performance`, `open_orders`
- `research`, each entry carrying the actual `tool_calls` it made
- `findings` and a `decision`
- `host_input_schema_version: 4` and exactly one learning disposition for
  `learning_audit`, `meta_research`, and `self_improvement`
- a completed `market_scout` stage between `portfolio` and
  `research_director`
- when `runs/SCHEDULE.json` is enabled, a `schedule_context` that binds the
  platform task and run ids, contract-aligned expected UTC slot, actual start,
  newest source observation, trigger, and intervention. Timing deviations are
  classified by the watchdog; they do not make investment evidence invalid.

Market Scout commits a host-authored discovery scope and research budget,
then records concrete evidenced tool calls and zero or more candidates. Each
candidate uses the same immutable five-field identity as the opportunity
ledger. The runtime derives budget usage from selected specialist work, scout
tool-call kinds, and distinct opportunity updates. Overruns are allowed only
with an exact `budget_variance` disclosure. Candidate order is not a ranking.
For cycles after 2026-11-01T00:00Z the report is optional (protocol v2 slice
4, `docs/PROTOCOL_V2.md`): a cycle that did not scout omits it, keeps its
completed `market_scout` stage, and has no scout budget, calls or candidates.
Because the cycle is committed after cognition finishes, runtime validation
proves consistency between the declared budget and committed work, not the
wall-clock moment when the host chose the budget.

Research Director then allocates the specialist ceiling across four primary
accounting purposes: new opportunity, existing opportunity, portfolio risk,
and follow-up. Category usage is derived from explicit candidate links with
precedence follow-up, portfolio risk, existing opportunity, then new
opportunity. The host supplies qualitative novelty, portfolio-impact,
missing-information, and expected-information-gain reasons; the runtime never
turns them into scores or rankings. The allocation records the exact current
market-session overlap. Closed markets may justify broader discovery or more
parallel directions, but no clock or session state mechanically chooses the
mix. Portfolio-risk references resolve to current snapshot/account/position
facts. Follow-up references resolve to current instructions, known
opportunities, or prior accepted agenda candidates; invented references are
refused. Newly staged follow-ups must also have an `as_of` later than the
durable record they reference.
New staged candidates require this stage; historical schema-v2/v3 inputs
remain replay-compatible.

Forecast registration is optional. When current evidence supports a
falsifiable numeric view, `forecast_registrations` freezes the linked
opportunity, measurement source and field, baseline, future target, direction
or inclusive range, confidence probability, contextual benchmark, optional
unexecuted price context, risk assumptions, invalidation condition and
current-cycle evidence. Registration time, decision link, decision snapshot
hash and opportunity discovery time are derived from durable runtime records.
The append-only journal makes the forecast immutable. Revisions use a new ID
and `supersedes_forecast_id`; they never rewrite the earlier forecast. A
benchmark does not change the resolution rule, and invalidation does not
remove the forecast from later calibration.

Matured forecasts are measured through `forecast_outcomes`. The host supplies
only the forecast ID, a current-cycle connector tool-call reference, optional
invalidation reason and evidence. The runtime extracts the numeric value from
the frozen source field, requires the observation to fall inside the frozen
window, and computes the binary result. Outcomes are terminal and keyed by
forecast ID. Invalidation remains measured. A missed observation window
becomes overdue and remains in the matured denominator. It does not block a
distinct future measurement event. Superseding an overdue forecast neither
resolves nor retires it; exact event duplicates remain forbidden.

Instruction reconciliation is append-only and separate from the coarse
lifecycle state. `instruction_reconciliations` carries an explicit operator
quote plus current account-order and trade tool-call references. The runtime
recovers the durable proposal, uses conid-safe derivative matching, derives
`accepted_unchanged` versus `accepted_modified`, and preserves submitted and
executed as separate states. Saved-instruction deletion never proves live
order deletion. Connector/app disagreement is stored as unknown, and later
evidence supersedes rather than rewrites the earlier reconciliation. A
proposal recovered after the original create is labeled
`recovery_restatement`, not misrepresented as original create evidence.

Research-value feedback is a bounded descriptive census: specialist runs,
repeated questions, tool/source use, result-hash novelty, decision-status
changes, empirical calibration availability, implementation evidence and open
uncertainty counts. It does not rank tools, sources, strategies or investment
quality. Material adversarial disagreements may be persisted as immutable
`adversarial_dispute` records retaining both positions, disputed claims,
evidence, governance resolution and whether the final decision changed.
Current adversarial stages are roles in one host thread, not independently
sampled agents.

Historical canonical schema-v2, v3, and v4 cycles remain replay-compatible.
New scheduled candidates use semantic schema 1; intake emits canonical v4.
The exact semantic source and builder version are archived under
`host_staging/accepted_sources/`.

## Schedule accounting

`runs/SCHEDULE.json` is the versioned contract for one enabled host task. Its
UTC anchor and cadence define expected slots. Its task id, pinned core commit,
prompt hash, semantic schema, workflow version, grace period, source-age
limit, and incident window make the effective configuration auditable.
Create it from `schemas/schedule_contract_v1.example.json` only after the host
platform returns the real task id, cadence, timezone, and first expected slot.
Do not invent those values to start a soak early.

The `account-schedule` job in
`.github/workflows/host-cycle-executor.yml` is the only writer of
`runs/SCHEDULE_EVENTS.jsonl`. It runs even when the executor job fails and
derives outcomes from committed candidates, the rejection ledger, receipts,
finalization manifests, and Git publication metadata. It classifies missing,
refused, incomplete, stale-source, manually-assisted, late, unverified, and
autonomous-success slots. Timing classification never changes whether
investment evidence is admissible.

The fallback executor independently checks watchdog heartbeat age. An incident
closes only after autonomous recovery, expiry from the configured accounting
window, or an explicit operator acknowledgement:

```bash
python3 -m runtime.schedule_ledger \
  --profile-root . \
  --ack-slot 2026-09-19T10:00:00Z \
  --ack-reason "Operator verified the platform outage and preserved evidence." \
  --ack-actor operator
```

Each schema-v4 Market Scout or `research[].tool_calls[]` row carries:

```json
{
  "tool_call_id": "ibkr-price-one",
  "kind": "connector_lookup",
  "tool": "Interactive Brokers (IBKR)",
  "call": {
    "action": "get_price_snapshot",
    "arguments": {"contract_id": 123}
  },
  "result": {"last": 100.0},
  "provenance": {
    "result_origin": "connector_response",
    "observed_at": "2026-09-18T19:00:00Z",
    "source_refs": [
      {"kind": "response_id", "value": "connector-response-123"}
    ],
    "capture": {
      "schema_version": 1,
      "representation": "canonical_response",
      "redactions": []
    },
    "web_sources": []
  }
}
```

Connector responses are JSON values, never Python-repr strings. Host-authored
prose uses `host_summary` with `host_summary_no_response`. URL evidence records
title, nullable publication time, and retrieval time without credential-bearing
URLs. Redaction uses RFC 6901 JSON Pointers and the exact
`__SOVEREIGN_REDACTED__` marker. Credentials, account identifiers, and contact
PII may be declared; investment evidence such as instrument, price, quantity,
orders, executions, valuation, forecasts, and exposure may not be hidden.

After successful execution, inspect `tool_provenance` in the Mac's read model
(`host_input/.read_model/FEEDBACK.json`) or the `tool-provenance:<cycle_id>`
journal record. Each row contains a canonical
SHA-256, normalized request hash, action, observation time, interpretation
reference, and private `profile://` artifact reference. Canonical connector
response bodies live content-addressed under `tool_artifacts/`; feedback never
contains bodies, request arguments, private filesystem paths, or URL queries.
The hash detects later edits to committed bytes; it does not prove connector
authenticity or detect undeclared omission. If receipt persistence succeeds but
artifact/index persistence is interrupted, a fingerprint-matched rerun repairs
the missing provenance exactly once.

Each v3/v4 `learning_stage_dispositions` row declares `artifact` or
`no_change`, a rationale of at most 600 characters, and 1-8 current-cycle
evidence refs using `stage:<stage_id>` or `finding:<finding_id>`. Artifact
rows also cite 1-8 same-cycle durable refs using the closed grammar documented
in the standing prompt. No-change rows omit `artifact_refs`. The executor
persists lessons, memory distillation, goal events, and the receipt first, then
reconciles artifact lineage before appending deterministic
`learning-disposition:<cycle_id>:<stage_id>` records.
For cycles after 2026-11-03T00:00Z (protocol v2 slice 5, `docs/PROTOCOL_V2.md`)
a full review sends rows only for stages that carry an artifact; the builder
marks the input `learning_dispositions_shape: "sparse-v1"` and each omitted
stage still gets its record, with the exact implied `no_change` payload that
finalization binds. A declared artifact without a row citing it is refused.

New receipts declare finalization schema version 1. A cycle is complete only
after `cycle-finalization:<cycle_id>` binds the canonical input hash, receipt
hash, required disposition and provenance records, and private artifact
identities. A fingerprint-matched retry with a receipt but no finalization
record resumes the post-receipt writes. Exact prior writes are reused;
different payloads fail closed. Feedback does not treat a new receipt as
accepted until its finalization record exists.

`FEEDBACK.json.tool_inventory` is intentionally a bounded digest. The full
connector/action manifest remains in its immutable `tool_inventory` journal
record. The digest identifies that record, reports whether later accepted
cycles make it stale, and includes `full_inventory_command` for retrieving the
exact action inputs and return contracts. A stale digest is discovery context,
not proof that an action remains callable.

Invalid candidates move to `host_staging/rejected/` and the correction appears
in `host_staging/FEEDBACK.json`. Valid candidates move to `host_input/` with a
content-hash promotion marker. The executor ignores any new canonical file
without a matching marker.

The host does not poll CI workflow status or call staging a success. It
commits a candidate under a unique new `host_staging/` filename, reports only
that it is staged, and fetches `main` until `last_validation.checked` names
its new filename or `retry_contract.corrects_candidate_id` matches the
exact `filename@sha256:<digest>`. If refused, use the SHA-verified repair
source and the targets, submit a distinct corrected candidate, and read
feedback again in the same run while platform time permits. Stop only after
promotion, a non-recoverable blocker, or productive time ends. If the host
run ends before feedback arrives, the next scheduled run consumes that
verdict before new research. A staging commit is not a receipt or
finalization.

A refused candidate triggers a host-authored postmortem before new research.
When unclear or ineffective guidance contributed, the correction commit also
updates the standing prompt or schema example with a durable prevention change.
Keep a rejected archive immutable: never edit the archive. Malformed JSON
can be copied to a new file and rewritten as complete, strict JSON, or
corrected with a hash-bound versioned semantic patch carrying exact syntax
pre-images. The validator materializes the full source and reruns every gate;
the patch alone is not accepted. Syntax feedback includes the parser location
and escaped context. Duplicate keys need an explicit host choice about the
conflicting values, not an automatic merge. Placeholder sentinels and
non-UTF-8 files are refused explicitly; credential-bearing inputs follow the
erasure contract rather than being archived.

A candidate refusal is a handled workflow outcome: the validator archives the
bytes, publishes feedback, and exits successfully. Never-accepted direct writes
to `host_input/` are preserved in hash-addressed quarantine and reported as
refusals, not blessed with replacement promotion markers. An input whose name
or cycle already has a receipt must never be moved this way: changed accepted
bytes remain a hard error. Validator crashes and publication failures still
fail the workflow.

## Audit segments and recovery

The production executor writes `audit/host-cycle.jsonl` and reads the whole
active profile chain. A newer filename is not a new cognitive history. Receipt
and refusal idempotency, predecessor selection, and the append tip must span all
active segments. Profile writers share a lock; corrupt or forked chains remain
fail-closed.

An explicit replay-segment recovery is available:

```bash
python3 -m ops.recover_profile_journal --profile . --segment audit/<segment>.jsonl
python3 -m ops.recover_profile_journal --profile . --segment audit/<segment>.jsonl --apply
```

Use it only on a confirmed malformed segment of refusal/incident records in an
isolated checkout. It refuses receipt-bearing segments. It preserves the exact
raw bytes under `audit_archive/recoveries/`, retains differing replay payloads
as recovery evidence, and adopts only unique refusal records. A hash-bound
recovery receipt accounts for every source row and the high-water transition.
The integrity gate verifies that evidence on every run. This does not create
cycle receipts, finalizations, or schedule-gate credit, and is not permission to
edit old accepted/rejected archives or lower the high-water mark.

## Local staged admission without Actions

`com.sovereign.local-intake` polls current `main` every two minutes in its own
GitHub CLI credentialed clone. Its local HTTPS helper reads the user's existing
personal GitHub keyring via `GH_CONFIG_DIR`, without writing a token to disk;
the executor clone remains SSH.
Each attempt runs prompt, staging, canonical and schema gates on a
fresh detached tip. It publishes accepted sources or immutable refusals only
after those checks, and retries a genuine push race from a new tip. It does not
execute cycles or fabricate host evidence. `com.sovereign.hostcycle` remains the
independent ten-minute primary executor.

Install from a committed profile checkout after confirming no hosted validator
run is in flight. Disable the hosted validator before the first local publish
so both cannot write the same queue:

```bash
gh workflow disable 'Host Input Validator' -R <owner>/<profile-repo>
bash ops/install_local_intake.sh
launchctl kickstart -k gui/$(id -u)/com.sovereign.local-intake
cat ~/.local/state/sovereign-research-intake/health.json
tail -20 ~/Library/Logs/sovereign-research-intake.log
```

The installer refuses a shared executor clone, a missing GitHub CLI login, or
credentials that fail a non-interactive Git fetch in the GUI launchd context.
`health.json` records the last successful poll, publication tip, error and
consecutive failures; a new failure also issues a local notification. Identical
failures back off for five minutes, not a stream of new commits. A `no_pending`
poll must leave `main` unchanged. If the Mac is unavailable or local admission
is wedged, stop the local agent before re-enabling the hosted validator:

```bash
launchctl bootout gui/$(id -u)/com.sovereign.local-intake
gh workflow enable 'Host Input Validator' -R <owner>/<profile-repo>
gh workflow run 'Host Input Validator' -R <owner>/<profile-repo>
```

Disabling the hourly hosted fallback removes the only off-Mac executor and
off-Mac silence alarm. Install `com.sovereign.local-liveness` from a current
executor clone to retain a deduplicated local notification for stale receipts,
repeated refusals, or unreadable audit records:

```bash
bash ops/install_local_liveness.sh
launchctl kickstart -k gui/$(id -u)/com.sovereign.local-liveness
cat ~/.local/state/sovereign-research-intake/liveness.json
```

The local watchdog accounts for slots while the Mac is awake, but it, the
validator and the liveness alarm cannot run or notify while the Mac sleeps.
Do not claim equivalent availability without an independent always-on host.
Runtime Contract remains path-filtered CI for code changes; cycle admission
and execution do not wait for its result.

## The executor runs

The runtime requires Python 3.12 or newer. The installer records the selected
interpreter's absolute, upgrade-stable path in the launchd configuration so
the validator and executor do not silently parse host evidence differently.

```
python3 -m runtime.run_host_cycle --input-dir host_input
```

Deliberately not a GitHub Action. Actions minutes are limited, and a loop
that depends on them stops when the budget does. This runs anywhere the
repository is checked out, including under `launchd` or `cron` on a laptop,
at no cost.

Re-running is safe: an input whose cycle is already persisted is skipped, so
the same push cannot append a cycle twice.

The macOS primary executor must use a dedicated clone. Running launchd from a
developer checkout couples autonomous execution to the current branch and
working-tree state. A feature branch with no upstream, or one uncommitted
file, makes `git pull --rebase` fail and pauses the loop.

Install or refresh the dedicated executor:

```bash
bash ops/install_hostcycle.sh
launchctl kickstart -k gui/$(id -u)/com.sovereign.hostcycle
tail -f ~/Library/Logs/sovereign-research-hostcycle.log
```

The default clone is `~/.local/share/sovereign-research-executor`. Override it
with `SOVEREIGN_EXECUTOR_REPO=/absolute/path` when installing.

## Inspect operational reliability

Since R8 (#416) `host_input/FEEDBACK.json` is the host's trimmed file (about
170 KB, one section per line; `diet` names what it omits) and the Mac keeps
the full read model, unpublished, in `host_input/.read_model/FEEDBACK.json`
(`runtime/feedback_diet.py`). NEXT_RUN and the `ops/` readers use the read
model; a checkout without it (a fresh clone, or a cloud fallback before its
own pass writes one) reads the host's file, whose opportunity
`identity_index`, theses and decision ledger are complete. Since DQ10,
`host_input/NEXT_RUN.json` is the host view of the work order, under 24,000
bytes and one section per line, and the whole order is in
`host_input/.read_model/NEXT_RUN.json` (`runtime/next_run_diet.py`).

The FEEDBACK read model's `reliability` is derived from immutable hash-chain order. It
counts receipts and cycle-candidate refusal records, exposes accepted-candidate
streaks and bounded refusal-to-next-receipt journal windows, and states which
stronger metrics remain unavailable instead of inferring retry or human
intervention lineage.

The cognitive streak is separate. Only schema-v3 receipts are scoreable. A
completed v3 receipt qualifies when all three learning stages completed and
all three persisted disposition records reconcile to the receipt. Refusals and
nonqualifying v3 receipts reset that streak. Schema-v2 and unversioned receipts
neither increment nor reset it.

`reliability.gate_summary.prior_run_reports` reads each accepted cycle's
`schedule_context.prior_run_outcome` (host-task.md STRICT-CORE HELPERS) against
the schedule ledger outcome of the slot before it: `landed` agrees with a slot
that has a file (accepted, refused or incident), `write_blocked`,
`read_failed:*` or `code_error:*` with a missing one; any other word, or a slot
the ledger has no outcome for, is unknown. It shows agree/disagree/unknown
counts, `landed_on_missing_slot` (a landed claim for a slot with no file: a
404 read-back reported as landed) and the last five disagreements. It is
read-side only: nothing is persisted and admission does not change.

Schema-v3 cycles may also submit `opportunity_updates`. Each event carries a
stable normalized identity, a legal lifecycle transition, and current-cycle
evidence. Accepted events are stored as receipt-linked `opportunity_event`
records and projected into `FEEDBACK.json.opportunity_ledger`. Exact duplicate
identities under different IDs are dropped from the cycle with an admission
warning (best-effort, never a refusal); softer same-instrument thesis
collisions are shown to the host without automatic merging or ranking.

A reconsideration links the event it reworks with `reopens_event_id`
(`runtime/reopen_link_cutover.py`). Rejected or invalidated -> new needs the
opportunity's latest event id. For cycles after 2026-10-30T00:00:00Z any
update may carry it: it names an earlier event of the same opportunity (any
earlier event for a new opportunity), as `opportunity-event:<event_id>` or the
bare event id, and is stored as the record id. An unmatched id is dropped on
its own with the admission warning `opportunity_reopen_link_unknown`; the
update and the cycle go through. NEXT_RUN `fired_triggers` rows and the
FEEDBACK template legend (`reopens_event_ids`, every opportunity) show the id
once that date has passed; parked `do_not_revisit` rows do not, to keep
NEXT_RUN inside its byte budget.

A fired `fired_triggers` row from an opportunity also carries
`playbook_cycle_id` (N12): the cycle that armed that review trigger with its
current condition, which by the event-preparation rule in
`prompts/host-task.md` is the run that wrote the event playbook. The event
run reads that cycle's decision and forecasts and compares the event's
results against them. FEEDBACK `opportunity_ledger` items list the same
mapping for every active trigger as `review_trigger_armed_by`.

For cycles after 2026-10-31T00:00:00Z admission repairs instead of drops the
fixable shapes that cost the ledger most of its new ideas and forecasts
(`runtime/admission_repair_cutover.py`; each is a `repaired:` quarantine
action with the original code as the warning): a new idea's missing `thesis`
takes its `rationale`, and a new idea's `missing_information` row without
`why_it_matters` takes its `question` (qvvplan1); a stale `from_state` takes
the ledger state the `opportunity_state_mismatch` error names when
`to_state` is a legal move from it; `baseline_age_seconds` and
`resolution_rule` copied from the forecast ledger are removed;
`partially_resolved` on a research row reads as `open` and `resolved` or
`closed` on a trigger as `retired`; a reworded stable
research text keeps the ledger's words (`opportunity_research_state_restored`).
A forecast in a cycle whose receipt lists the decision stage as not completed
registers against the portfolio stage's ex-ante snapshot
(`decision.anchor: portfolio_stage`) instead of being skipped. Every repair
is idempotent and the anchor comes from the receipt, so later passes
(recorded-quarantine replay, backfills on the raw input, a decision-stage
record appended by a repair) recompute the same payload and never raise a
payload mismatch.

What changed its mind (`runtime/belief_updates.py`). For cycles after
2026-10-31T00:00:00Z a run whose decision on a name differs from that name's
prior card adds a `belief_updates` row: `subject`, `kind` `changed`,
`prior_card_id` (a FEEDBACK `decision_cards` card id, or a
`cycle-stage:<cycle>:decision`, `cycle-receipt:<cycle>` or
`opportunity-event:` id from NEXT_RUN memory packets), `new_view`,
`evidence_ids`, `change_back` and optional `prior_probability` /
`new_probability`; a run that held its decision despite new evidence sends
`kind` `held` with `held_because`. Ids resolve against the journal as it
stood at the cycle's own `as_of` (plus the cycle's own findings, stages,
conditions, disputes, forecasts and outcomes); an unknown id is dropped on its
own (`belief_update_prior_unknown`, `belief_update_evidence_unknown`), a
malformed row is dropped (`belief_update_invalid`), and the cycle goes
through. Each kept row is one `belief_update` record,
`belief-update:<cycle_id>:<n>`, carrying the prior status and one-line
thesis the Mac read by id; an existing record is skipped, never rewritten.
The Mac also derives belief changes from the journal (a decision status that
differs from the last accepted decision on the same name, blocked runs
skipped; an idea moving between screened, researching, watch, actionable,
rejected and invalidated) and flags those no row of the same run explains.
FEEDBACK `belief_updates` counts the last 7 days (derived, explained,
unexplained, reversals, host rows, dropped ids); the daily brain report lists
the day's changes with their ids and the week's reversals.

Versioned theses (`runtime/theses.py`). A thesis is a dated belief about the
business and the share price at an option horizon, never a sell price or a
strike. An off-hours thesis run writes one optional top-level
`thesis_update` for one name: `symbol`, `horizon` (the expiry the scenarios
refer to), `scenarios` `bear`/`base`/`bull` each with `p` (summing to 1),
`price` and `drivers` (`claim`, `source`, `observed_at`),
`market_contrast_note`, dated `kill_signals` and `upgrade_signals`
(`signal`, `by`), `operator_views` (`words` verbatim, `at`, `how_treated`),
`challenger` (`by`, `points`, `unresolved`), `dividend` (required for a
dividend payer, omitted otherwise: a dated, sourced estimate, never a guess,
`ex_dates` `{date, per_share}` or `per_share_per_year` or `yield_per_year`,
with `currency`, `share_class` (the class held), `period`, `observed_at` and
`source`; the roll valuation counts it
before any other record), `share_basis` (`as_of`, `note`: the day whose
listed share the prices are per; required when a split or distribution in
`corporate_actions.json` falls before the horizon, else no strike verdict
on the name), `provenance` (`kind` host,
panel or bootstrap_agent, `draft_ids`) and optional `supersedes`. Admission
never refuses for it: `thesis_update_invalid` drops the section (also for a
run that creates an IBKR instruction: pricing runs cite a version and never
edit one), `thesis_update_part_dropped` drops one part and
`thesis_update_draft_dropped` one cited draft id. Each admitted section is
one `thesis_version` record, `thesis-version:<SYM>:v<n>`; the Mac assigns
the version, `written_at` (the cycle's `as_of`) and `supersedes`, and renders
the latest version per name to `theses/<SYM>.md` on every pass (the journal
keeps every version). Drafts are research_inbox records with role
`thesis_draft` (`python3 -m ops.thesis_draft`); the Mac journals each valid
draft once (`thesis-draft:<record id>`) and the host adopts one by citing its
id (a `thesis_update` without `scenarios` then takes the draft's content).
A version is stale when the name's results date is after `written_at`, a price
the forecast ledger saw since is outside its bear to bull band, the date of
one of its own kill or upgrade signals has come, or its horizon is reached. NEXT_RUN and FEEDBACK `theses` show per name the current
version id, `written_at` and `stale` with the reason, and `last_results` and
`next_results` (`"YYYY-MM-DD <source>"` or `unknown`); NEXT_RUN
`theses.thesis_needed` lists held names without a current version with the
same two fields and deadline facts (`runtime/theses.py` `thesis_needed`):
`refresh_due_by` (the 5th US trading day after the last results when no
version was written after them, DQ11's window), `overdue_days` (trading days
past it) and `results_in_trading_days`. The host reasons its order from these
facts; the row order is only a fixed serialization for the size budget: an
overdue refresh first (oldest deadline first, never cut), then refresh due,
then results within 10 trading days (the analyst panels' window), then the
rest, with `thesis_needed_not_shown` counting the names left out.

Results calendar (`runtime/results_calendar.py`). Once per executor pass on
the Mac (local primary, canonical journal, `SOVEREIGN_SEC_USER_AGENT` set;
`SOVEREIGN_RESULTS_CALENDAR=0` disables it, `=1` forces it; never in a
FEEDBACK-only refresh or history replay) the Mac reads, for every held name
already public in the accepted inputs and NEXT_RUN: the newest 8-K item 2.02
(`sec_8k`) and original 10-Q or 10-K (`sec_10q`, `sec_10k`) from the SEC
submissions index, timed by EDGAR's acceptance time; the company's own
financial calendar page where `runtime/results_calendar_sources.json` lists
one a plain client can read (`ir_calendar`: FixtureQqy, FixtureQyy, Henkel on
2026-10-28; FixtureQwk-Benz, QXX and FixtureQkj refuse automated clients, Inditex
and FixtureQvv render with JavaScript); and dates the host's accepted research
read on the company's own calendar, event or earnings pages (the name's
`ir_domains` in the same file), one results sentence with one full date
each (`host_reported`). Names marked `"sec": false` there are never looked
up on EDGAR (QKJ on Xetra is FixtureQkj, on the SEC list it is Autoliv). Each
change is one journal `results_calendar` record,
`results-calendar:<SYM>:<stamp>`, with the newest date per source
(`reported`, a 10-Q or 10-K with its period of report as `period`) and the
next scheduled date per source (`scheduled`); a scheduled date that passes
without being moved counts as a results date under its source word. A
results event is the first public release of a fiscal period: a 10-Q or
10-K that follows its own period's 8-K item 2.02 (accepted after the period
of report ended, or, without a period, at most 45 days before the filing)
is not a new event, so a thesis written from the 8-K stays current when the
same quarter's 10-Q lands; one with no such 8-K still counts. Dated idea triggers still count (`idea_trigger`) and
give way to any other results date on or after 3 days before them. Fetches
are cached in `~/.local/state/sovereign-results-calendar`: tickers a week,
SEC submissions 3 hours, a page a day, a failure retried after 30 minutes,
at most 25 SEC and 3 page fetches a pass. A failure prints one line and
never fails the pass; a name nothing covers reads `unknown`, never an
estimate. To cover a new non-US name, add it to the sources file with
`"sec": false`, its IR domains and, if a plain client can read it, its
calendar page. `python3 -m runtime.results_calendar` prints what the theses
read per name; `--fetch` previews a pass without writing.

```bash
python3 -m runtime.reliability --journal audit/2026-09-16-genesis.jsonl
```

The CLI scope is the named journal only. Archived journals are not silently
combined with it.

## What it does not do

It decides nothing. Every judgement -- what to research, what it means, what
to do -- came from the host. The runner supplies handlers that return the
host's own observations and lets the gates rule on them.

It also refuses rather than improvising on the strict core. An input missing
`as_of`, naming a source other than IBKR, omitting the order declaration,
lacking a decision with a valid status, or failing account evidence,
schedule_context, credential or file/journal integrity checks is rejected
before anything is appended, because an append-only journal cannot take back
a half-written cycle. Everything else is best-effort (operator decision
2026-10-14): malformed research rows or tool calls, Market Scout, agenda,
stage output labels, opportunity updates, memory, goals and market-session
evidence are dropped or defaulted, reported as admission warnings in the
receipt and FEEDBACK, and the cycle still executes. See
`runtime/admission_policy.py` and `runtime/semantic_best_effort.py`.
