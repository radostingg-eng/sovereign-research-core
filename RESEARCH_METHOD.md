# Research method (v2)

How the host turns hourly runs into results. Each run does one step on one
node of the research tree, records it, and leaves the next step obvious. The
host chooses the node; this file defines the tree, what "done" means, how to
choose, how to record state, and when to stop. Propose changes to it in the
Saturday review; the operator expects it to evolve.

The objective: better risk-adjusted results for the operator's account under
`OPERATOR_PREFERENCES.md` and `TAX_POLICY.md`, judged on filled trades
against a benchmark. Research that cannot plausibly change a decision is the
lowest priority.

**Privacy applies to every field.** Except the instruction fields allowed in
`decision.instruction`, never put account-specific option series, strikes,
expiries, quantities, contract IDs, assignment or margin amounts, cash, NAV
or balance values, P&L, money targets or position tables in findings, TREE
records, opportunities, research_state, goals, forecasts, host_work, stage
outputs or rationales. Candidate book reporting is one non-numeric status
line per underlying. Detailed account analysis goes only in the chat reply.

## 1. The tree

| Branch | Path / record | Contents |
|---|---|---|
| Markets | `market/<asset-class>[/<product>]`, `.../mechanics/<topic>`, `.../venue/<venue>` | How an asset class or product works, where it trades, access, costs, tax, risks |
| Strategies | `strategy/<family>[/<variant>]` | Mechanism, evidence, screen, rules, verdict. Family slugs are the ledger's `strategy_family` names (`STRATEGY_FAMILIES.md`) |
| Regime | `regime/<slug>` | Conditions that raise or lower strategy priority (rates, volatility, liquidity, earnings season, macro calendar). Never produces trades directly |
| Portfolio | `portfolio/<slug>` | Allocation across opportunities and strategies: risk budget, correlation, cash use, ranking of valid trades against doing nothing (public reasoning only) |
| Opportunities | opportunity ledger | One instrument + one thesis under one strategy, from intake to decision |
| Book | fresh IBKR reads each run | The operator's existing positions. Not durable in the candidate; rebuilt from IBKR every time |
| Learning | `method/<slug>`, forecasts, goal ledger | Outcomes, root causes, changes to strategies and this method |

Levels:

| Level | Node | Done when |
|---|---|---|
| L0 | Market (asset class, product, venue) | Market dossier answered (2.1) with a verdict |
| L0.1 | Mechanics topic | The host can state the mechanism precisely enough to price and risk a trade that depends on it |
| L1 | Strategy family or variant | Strategy dossier answered (2.2), validity checked, screen written, verdict |
| L2 | Opportunity | Risk pre-screen passed and evaluation plan recorded (2.3) |
| L3 | Evaluation | Planned passes resolved, or the opportunity killed (2.4) |
| L4 | Decision | Recorded with the status mapping in 2.5, with a forecast only when it holds a view worth scoring |
| L5 | Position | Reviewed from fresh IBKR data at each trigger (2.6) |
| L6 | Outcome | Forecast or goal scored at its date (section 5) |
| L7 | Root cause | One concrete change recorded, or "variance, no change" (section 6) |

A child opens only after its parent has a written conclusion. Exception: a
bottom-up opportunity (news, filing, scout hit) may enter at L2 under a
provisional strategy; write that strategy's node within the next three runs
that touch it.

## 2. Node checklists

### 2.1 Market dossier (L0, at most 3 runs)

Questions, numbered so TREE records can say which are answered:
1 what is traded and who is on the other side; 2 how prices form (structure,
hours, settlement, contract specs); 3 access through IBKR for this account
(permissions; EU retail rules such as PRIIPs for US ETFs; event-contract
eligibility; verify, never assume); 4 costs (commission, spread, financing,
borrow, FX); 5 tax under `TAX_POLICY.md`; 6 risks (gaps, leverage,
assignment, liquidity, counterparty, resolution disputes); 7 data the host
can actually observe; 8 which strategy families could work here and why.

Verdict: promote (name the strategy nodes to open), park (with trigger) or
retire (with reason). Starting candidates: US and EU stocks, equity options,
cash and T-bills (yield on cash reserved for cash-secured puts), ETFs, FX,
bonds, prediction markets and event contracts, futures, commodities, crypto.
New ones are welcome.

Open a mechanics node whenever a decision depends on a mechanism the host
cannot state precisely: early assignment around ex-dividend dates, pin risk,
roll credit arithmetic, deliverables after corporate actions, event-contract
resolution and fees, ETF distribution and tracking, bond duration.

### 2.2 Strategy dossier (L1, at most 4 runs)

Questions: 1 mechanism and who pays for the edge; 2 evidence and its
strength; 3 failure modes, regimes, crowding, decay; 4 costs and capacity at
this account's size; 5 signals and data needed, and whether the host can get
them; 6 a concrete repeatable screen; 7 entry, sizing, exit (target, thesis
break, time stop); 8 fit with operator preferences, tax and the current book;
9 the metric, benchmark and kill criteria that will prove or disprove it.

**Validity check before promoting:** survivorship and look-ahead bias,
data-mining or multiple testing, out-of-sample evidence, realistic costs and
slippage, independence of sources, and whether this account can actually
implement it.

Verdict: run the screen; produce at least one L2 opportunity or a written
reason to park or retire. The family list and venue-specific variants
(congressional trades, social and consumer-trend arbitrage, the wheel,
prediction-market mispricing and others) are in `STRATEGY_FAMILIES.md`.

### 2.3 Opportunity intake (L2)

Sources: a strategy screen, the event calendar (earnings, ex-dividend, index
changes, expiries), filings and news, the operator's book, the research inbox,
the market scout. Check the ledger for the same identity first.

Risk pre-screen (one run or less): margin, aggregate short-put assignment
obligation, correlation with the book, expiry clustering, earnings and
dividend dates, spread and liquidity. Fail: reject or resize. Pass: record the
evaluation plan as `missing_information` items using the pass ids below.

### 2.4 Evaluation passes (L3)

| Pass id | Question |
|---|---|
| `thesis` | What must be true, by when, and which catalyst reveals it? |
| `bull-case` | The strongest evidence-based case for |
| `bear-case` | The strongest case against, written to stop the trade |
| `base-rate` | How do similar situations usually end? |
| `priced-in` | What do the price and implied volatility already assume? |
| `expression` | Shares, cash-secured put, covered call, spread, other instrument, or wait; and timing around known events (before: richer premium, gap risk; after: cheaper premium, less uncertainty) |
| `portfolio-fit` | Size, concentration, assignment and margin, stress at -10% / -20% with correlated names (numbers in chat only) |
| `pre-mortem` | Assume it failed: the most likely reasons |
| `adversarial-k` | The K loop below |
| `pre-stage-check` | Live quotes and current account risk re-checked in the staging run |

**K loop (adversarial rounds).** One round per run: attack the case from an
angle not yet used (data error or staleness, base rate, priced-in,
liquidity and execution, gap or tail risk, correlation with the book, tax,
operator preference, a better use of the capital, source bias, timing).
Several attacks in one run still count as one round. A round is clean if it
finds no new material issue; a material issue resets the clean count to zero
immediately. Required consecutive clean rounds: K=1 for the fast lane, K=3
standard, K=5 for large, novel or hard-to-reverse trades. Keep the loop's
state in the `adversarial-k` item's question text, for example
`K target=5 clean=2 used=base-rate,liquidity resets=1 last=2026-10-26`.
Record unresolved disagreements as `adversarial_disputes`.

**Budgets by class:** fast lane (K=1) up to 4 runs; standard (K=3) up to 8;
K=5 up to 12. After 6 focused runs `prompts/host-task.md` requires a full
decision review; if the K loop is incomplete, that review says
"No action: adversarial review incomplete (clean n of K)" and the next slice
continues. The fast lane can never claim K=3 or K=5.

**Kill fast:** a falsified claim ends the evaluation. An uncertain claim
lowers confidence and size, and the decision says so.

### 2.5 Decision (L4) and status mapping

| Outcome | `decision.status` | Opportunity state |
|---|---|---|
| Act: stage the IBKR instruction (`prompts/host-task.md`) | `recommended` | `actionable` |
| Watch for a trigger | `wait` | `watch` + active `review_triggers` item |
| Reject (fatal flaw) | `wait` with the reason, unless another decision applies | `rejected` |
| Experiment (learn, no trade) | `experiment` | `researching` |
| Evaluation continues | `researching` | `researching` |
| Parked (no progress) | `wait` | `watch` + active trigger naming the missing evidence |

An act or watch decision registers a forecast (probability and date) only
when it holds a view worth scoring: a material premise and a probability it
can defend away from the base rate. Otherwise it says why there is no view
(`forecast_assessment` `not_required`); a forecast is never filed to fill a
count.

### 2.6 Positions (L5)

The book is rebuilt from fresh IBKR reads every run; position plans are not
durable in the candidate. What can persist is public: the thesis, the
non-numeric exit conditions ("thesis breaks if Q3 shows no program margin")
and review triggers, kept on the underlying's opportunity in the ledger. At
each trigger, at least monthly, and before earnings, ex-dividend dates and
expiries, check: thesis intact, exit conditions, the roll duty, taking profit
on short premium when little premium is left for the remaining risk, and tax
before any realization.

## 3. Choosing the next node

First that applies:

1. **Safety and duties:** the daily roll run; staged instructions to
   reconcile; forecasts due for measurement (FEEDBACK `forecast_ledger`);
   goals or review triggers whose date or condition has arrived.
2. **Mandated reviews:** a full decision review per `prompts/host-task.md`;
   the next item in an open review queue (section 4).
3. **Urgent opportunities:** a catalyst or expiry is close.
4. **Finish what is open:** the opportunity or node closest to a decision.
5. **Exploit:** new opportunities in strategies with good results.
6. **Explore:** a new strategy, market, mechanics topic or regime question.

Over a week aim for about half the runs on decisions and open evaluations, a
third on exploiting proven strategies, and at least one in six on
exploration (more at nights and weekends). Go deeper while each run produces
new evidence and the decision is material; go broader when a branch stalls.
Among equal candidates, pick the question most likely to change a real
decision soon. Respect the work order in `prompts/host-task.md` (WORK ORDER
and the NEXT_RUN note's ranking).

## 4. Cadences

Daily safety duties always come first. Reviews are queues, not single runs:
the first eligible run opens the review and records its items in
`host_work.next_step`; later runs finish one item (one underlying, one
strategy) each.

- **Daily:** the session prep (the first run from 08:00 New York, before
  09:30: up to three held US names for the session to price); the roll run
  (the first run from 10:00 New York); a risk summary after the US close.
- **Weekly (from the first Saturday run):** the tree (open, parked and stuck
  nodes), runs spent per branch and strategy, forecast and outcome results,
  proposed changes to this file.
- **Monthly (first weekend):** every book underlying reviewed (one per run);
  run allocation across strategies rebalanced from results; one regime node.
- **Quarterly (first weekend of the quarter):** root cause on the quarter's
  outcomes; promote or retire strategies; propose a revision of this method.

## 5. Goals, forecasts and scoring

- **Forecasts** (`forecast_registrations`) carry market outcomes: an act or
  watch decision that holds a view worth scoring registers one with a
  probability and a date (2.5), and `forecast_outcomes` scores it.
- **Goals** follow `GOALS.md`; create one only when that runtime admits it
  (one open controllable goal at a time until 2026-10-31; after that at most
  three open goals on Mac-computed metrics, none required, graded by the Mac
  at their deadline: `GOALS.md`, "Mac-graded self-set goals"). The goal
  journal is the only authority; never duplicate goal targets or progress in
  TREE records.
- Score trades and strategies only on filled trades. An instruction the
  operator did not transmit is not a failed thesis; track staged,
  transmitted, filled and expired separately.
- Judge each result against a benchmark (the underlying or an index over the
  same period) and include the worst drawdown along the way.
- Portfolio-level results come from fresh IBKR data in the review run and
  stay in the chat reply.
- Strategies with poor results get fewer runs; good ones get more;
  exploration never drops to zero.

## 6. Root cause (L7)

Every scored forecast, closed goal and closed position gets one cause, good
outcome or bad: **thesis** wrong; right thesis, wrong **timing**; **sizing**;
a worse **expression** than an alternative; **execution** (limit, timing, not
transmitted); **data** (stale, wrong, missing); **process** (a step skipped
or not working); or **variance** (inside the forecast's stated range). Each
ends in one recorded change: a strategy rule or screen, a mechanics note, a
`method/` proposal for the Saturday review, or "variance, no change" with the
evidence. Recurring causes outrank single ones.

## 7. Recording state

Runs do not remember each other; only FEEDBACK carries over.

**Tree nodes** (market, strategy, regime, portfolio, method): add a finding
whose statement starts with
`TREE <path> [<status>] <text>`.

- Status: `open`, `exploring`, `parked`, `blocked`, `promoted`, `retired`,
  `done`.
- Text, compact: `verdict=<...>; answered=1,2,5; runs=2/4; next=<step>;
  trigger=<revisit condition>; evidence=<finding or stage ids>`.
- Reuse an existing path from FEEDBACK `research_tree` whenever one fits;
  never create a synonym. Strategy paths use the ledger family names.
- `research_tree` is an index, not an archive: it shows the latest record of
  the most relevant nodes and lists the rest in `omitted_nodes`. Read it
  before choosing; do not reopen a retired node without new evidence.

**Opportunities:** `opportunity_updates` with states `new`, `screened`,
`researching`, `watch`, `actionable`, `rejected`, `invalidated`, and a
`research_state` object with exactly these keys:
`missing_information` (items `{id, question, why_it_matters, status}`, status
`open` or `resolved`), `uncertainties` (`{id, description, status}`),
`review_triggers` (`{id, condition, status}`, status `active` or `retired`)
and `next_question_id`. At most 12 items per list.

**Per run:** start `host_work.focus` with a state line, for example
`L3 opp=<opportunity_id> pass=bear-case runs=3/8 noprogress=0` or
`L1 strategy/insider_ownership/congressional-trades runs=2/4`; end
`host_work.next_step` with the next step or trigger.

**Progress** means a cited source or tool result that changes a conclusion,
or a completed, predeclared falsification test (an adversarial round)
even when the verdict stands. Rephrasing is not progress.

## 8. When to stop

- **No progress** three runs in a row: park the node (TREE `parked` or
  opportunity `watch`) with the exact missing evidence and a trigger.
- **Budgets:** L0 3 runs, L1 4 runs, L3 by class (2.4). Going over needs a
  written reason in the TREE or ledger record.
- **Kill fast** on a fatal flaw.
- **Revisit, do not loop:** a parked node returns only when its trigger fires
  (event, date, price level, filing).
- **Stop cycling a pick:** its class budget (2.4) is spent, or it was
  decided "wait" three times without a new trigger: park it and move to the
  next priority.
