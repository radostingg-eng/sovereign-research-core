# Host brief rule survival

Inventory taken from `prompts/host-task.md` at `ab0e73130`, before compaction:
24,885 UTF-8 bytes. Each row records one distinct obligation, limit, phrase,
helper or pointer. Related obligations have separate rows even when one
invariant enforces them together. This is an editor checklist, not host input.

`brief` means the working instruction. Other targets name a file and, for
JSON, a JSON Pointer. A relocated target is `brief pointer => file#JSON-Pointer`.
Proof is a JSON array of case-insensitive phrases, all required in that target.
Literal pipes use JSON's `\u007c` escape so the Markdown table stays readable.
Enforcement names a prompt invariant, a helper test, or guidance the host already
reads. The survival checker checks both the brief pointer and its destination.
Run `python3.12 -m pytest runtime/test_prompt_invariants.py -q` and
`node host_tools/js_helpers_test.mjs` after editing.

## Inventory

| ID | Rule | Target | Proof | Enforcement |
| --- | --- | --- | --- | --- |
| HB209 | The host never writes the Mac-built brain reports; account risk reviews stay in chat, never in the repository. | brief | ["Never write reports/brain/ (the Mac builds it)", "account risk reviews stay in chat, never in the repository"] | runtime/test_prompt_invariants.py survival check; ops/brain_report.py flagged_days rebuild; DQ2 reports/brain scan (#899) |
| HB208 | Repeated refusal guidance keeps its fix inline for all named details and expands to full per-error rows before use. | brief | ["guidance_format details_v1", "inline means/fix", "expandFeedback restores per-error rows"] | runtime/test_feedback_diet.py::HostFeedbackTests::test_adjacent_guidance_groups_round_trip_overrides_and_duplicate_details |
| HB207 | Public repair checkpoints use checked JSON in the existing report path, never Markdown or a fallback after a denied write. | brief | ["Public checkpoint: load host_tools/repair.js", "JSON.stringify(makeResearchCheckpoint(...)) via stageWrite", "never Markdown", "No checkpoint after any safety-denied write"] | runtime/test_repair_work.py::test_checkpoint_writer_checks_exact_json_and_the_repair_reader_reuses_it |
| HB206 | The full-candidate writer rejects the Mac's semantic-patch filename dispatch before any network callback, regardless of payload shape. | brief | ["name.endsWith('.semantic-patch.json')", "unsupported semantic patch destination; no write attempted"] | runtime/test_canonical_result_preflight.py |
| HB205 | Strict-core call production rejects a request descriptor used as an action; use the actual observed non-empty action string. | brief | ["typeof s.action=='string'&&s.action.trim()", "E(e+': observed action')"] | runtime/test_repair_preflight.py::test_account_call_producer_refuses_action_descriptors |
| HB203 | stageWrite loads host_tools/preflight.js and preflights its exact bytes with FEEDBACK before any IO, even if caller omitted the explicit check. | brief | ["load host_tools/preflight.js", "FEEDBACK sixth", "preflights exact bytes before IO", "preflightV2(JSON.parse(t),feedback,t)"] | runtime/test_repair_preflight.py |
| HB204 | Repair and same-name repeats follow the continuation and post only a delta unless the thesis or recommendation changed. | brief | ["Repair/repeat: NEXT_RUN.repair", "FEEDBACK next_work_template.repair", "delta only unless thesis/recommendation changed"] | runtime/test_repair_work.py |
| HB001 | Read Part B B1 to B9 and Never; safety outranks brief, which outranks Part B. | brief | ["Part B B1 to B9/Never", "Task safety > this file > Part B"] | host_task_follows_part_b |
| HB002 | Never submit or transmit a live order; order_submission_used remains false. | brief | ["Never submit or transmit a live IBKR order", "order_submission_used stays false"] | host_task_never_transmit |
| HB003 | Instructions execute nothing; no chat approval; delete under B7/B8. | brief | ["executes nothing", "no chat approval", "Delete per B7/B8"] | host_task_never_transmit |
| HB004 | Keep the task enabled; never disable, pause or delete it. | brief | ["Keep this task enabled", "never disable, pause or delete it"] | host_task_schedule_kept |
| HB005 | Never alter SCHEDULE or create, replace or duplicate the task. | brief | ["never change runs/SCHEDULE.json", "never create, replace or duplicate this task"] | host_task_schedule_kept |
| HB006 | An explicit OpenAI write block stops that write. | brief | ["OpenAI explicitly blocks a repository write", "stop that write"] | host_task_explicit_safety_denial |
| HB007 | Never bypass a blocked write by resend, encoding, API, relay, endpoint or surface. | brief | ["no resend, re-encoding, Git Data API, relay, other endpoint or surface"] | host_task_explicit_safety_denial |
| HB008 | Report the exact blocked action and result. | brief | ["Report the exact action and result"] | host_task_explicit_safety_denial |
| HB009 | Never fabricate; unseen data is unverified. | brief | ["Never fabricate data", "label anything you cannot see as unverified"] | host_task_no_fabrication |
| HB010 | Never read audit or receipts. | brief | ["Never read audit/ or receipts"] | host_task_receipts_never_gate_decisions |
| HB011 | Receipts and FEEDBACK refusals never block, delay or downgrade decisions. | brief | ["never block, delay or downgrade an investment decision for receipts or FEEDBACK refusals"] | host_task_receipts_never_gate_decisions |
| HB012 | Raw account responses and all listed private position/account fields stay out of candidates. | brief | ["raw account responses", "strikes, expiries, counts, IDs, prices, cost, P&L, market value, cash, balances, margin, NAV", "must not appear anywhere in the candidate"] | host_task_private_book; runtime/test_account_attestation.py::ForbiddenKeysAreCaughtAnywhereTests |
| HB013 | Only instruction terms, saved listings and exactly the fields the strict-core attestation helpers emit (D2; orders, trades and portfolio rows as runtime/account_attestation.py requires) are exempt; follow-up account evidence is limited to matching attested order/trade rows (conid, side, quantity, trade time for fills; no prices; IDs stay in the attestation) or the position-presence projection, never raw account reads (D2, #894). | brief | ["Exempt instruction terms, saved listing and exactly the fields the strict-core attestation helpers emit (D2)", "attestation_schema_version; orders order_id, symbol, conid, side, order_type, status, quantity; trades trade_id, symbol, conid, side, quantity, trade_time", "portfolio position_count, cash_pct, positions_scope, positions of symbol, conid, asset_class, side, weight_pct", "Follow-up account evidence: matching attested order/trade rows (matched by conid, side, quantity; trade_time for fills; no prices; IDs stay in the attestation)", "or buildPositionPresence({contractId,read:r}); never raw account reads"] | host_task_private_book; private_account_data_errors refuses account values in follow-up reads; lifecycle projection hashes only the raw read and drops quantities |
| HB014 | Unsaved operator orders are intentional; count/mention once, never seek review, confirmation or cancellation. | brief | ["no saved instruction is his own and intentional", "count/mention once", "never ask him to review, confirm or cancel it"] | host_task_own_orders_and_reconciled_events |
| HB015 | Full review has no host_work and includes stages, forecasts and lessons. | brief | ["Full (no host_work): stages/forecasts/lessons"] | host_task_full_review_stages; FEEDBACK next_candidate_template |
| HB016 | Focused runs exclude 09:30 to 16:00 NY, stop after three newsless runs and at six consecutive. | brief | ["Focused: not 09:30-16:00 NY", "drop after 3 newsless runs", "max 6 consecutive"] | FEEDBACK next_work_template; runtime/test_host_work.py |
| HB017 | Read NEXT_RUN and pending candidate/next_step before FEEDBACK, preferences, method and IBKR. | brief | ["READ: host_input/NEXT_RUN.json, pending candidate/next_step; host_input/FEEDBACK.json, OPERATOR_PREFERENCES.md, RESEARCH_METHOD.md, then IBKR"] | host_task_read_retry_once |
| HB018 | A failed read waits 30 seconds and retries that same read once, then B2. | brief | ["Failed read: wait 30s, retry that same read once, then B2"] | host_task_read_retry_once |
| HB019 | book_events assignments/exercises reconcile the event; never repeat it as unresolved. | brief | ["book_events reconciles assignments/exercises", "do not report them unresolved again"] | host_task_own_orders_and_reconciled_events |
| HB020 | New premium is paused; US-session runs remain watchers while paused. | brief | ["NEW PREMIUM PAUSED", "US watchers while paused"] | host_task_premium_paused_until_thesis |
| HB021 | A name reopens only with a post-results thesis, positive payoff and a challenger review of this sale; view treatment is activation-gated. | brief | ["reopen a name only with a post-results thesis, positive payoff and a specific-sale challenger"] | host_task_premium_paused_until_thesis |
| HB022 | Existing rolls continue during the premium pause. | brief | ["Rolls continue"] | host_task_premium_paused_until_thesis |
| HB023 | US-session roll run and instruction follow-up precede other duties. | brief | ["US: roll/follow-up first, others then/off-hours"] | host_task_us_session_instruction_first |
| HB024 | No valid roll permits a sale only on a reopened name; off-hours follows NEXT_RUN rank. | brief | ["No valid roll: sale only if pause lifted", "Off-hours: NEXT_RUN rank"] | host_task_us_session_instruction_first |
| HB025 | Session prep occurs at the first 08:00 to 09:29 NY start. | brief | ["first 08:00-09:29 NY start"] | host_task_session_prep_reaches_us_session |
| HB026 | Prep clears only on actual work and feeds US runs; prefix is checked separately in HB177. | brief | ["actual prep alone clears it", "US starts from NEXT_RUN session_prep"] | host_task_session_prep_reaches_us_session |
| HB027 | Off-hours, a due new_name_slot comes first (#927), then ranked thesis_refresh and its current NEXT_RUN label, then due thesis_review. | brief | ["Off-hours: new_name_slot while due_now, then ranked thesis_refresh then due thesis_review, per NEXT_RUN label and guide"] | host_task_thesis_update; runtime/theses.py::refresh_duty |
| HB028 | Write one thesis_update using FEEDBACK write_shape and the thesis outcome helper, or explicit no-thesis decision. | brief | ["One thesis_update: FEEDBACK theses.write_shape via host_tools/thesis_outcome.js; or thesis_decision: no_thesis_shape"] | host_task_thesis_update; host_tools/js_helpers_test.mjs thesis outcome checks |
| HB029 | Prose or draft rejection alone never closes the thesis gap. | FEEDBACK next_run_guide.duties => host_input/FEEDBACK.json#/next_run_guide/duties/thesis_refresh | ["A rejection alone leaves the coverage gap", "prose records neither outcome"] | FEEDBACK next_run_guide.duties.thesis_refresh |
| HB030 | A thesis never stores a sale price or strike. | FEEDBACK next_run_guide.duties => host_input/FEEDBACK.json#/next_run_guide/duties/thesis_refresh | ["Never a sell price or strike"] | host_task_thesis_update |
| HB031 | Pricing cites the current version, never edits the thesis in the pricing run, and new sales set decision.thesis_version_id. | brief | ["Sales: current theses version_id -> decision.thesis_version_id", "no same-run thesis edits"] | host_task_thesis_update |
| HB032 | new_name_slot is never due in the US session. | brief | ["new_name_slot never due in US session"] | host_task_us_session_instruction_first |
| HB033 | Instrument checks are ordered, at most two per watcher, from map section 7. | brief | ["<=2 ordered checks/watcher, docs/INSTRUMENT_MAP.md section 7"] | host_task_instrument_map_checks |
| HB034 | Each instrument check writes a decision.rationale line with class, availability, longest expiry and quote quality; stages nothing. | brief | ["decision.rationale: \"instrument check <class>: available\u007cnot available\u007cunverified, <longest expiry>, <quote quality>\"", "stage nothing"] | host_task_instrument_map_checks |
| HB035 | A due instrument_review follows its label and ends in the parsed class verdict and reason. | brief | ["instrument_review due_now: NEXT_RUN label", "instrument review <class>: adopt\u007cwatch\u007creject <reason>"] | host_task_instrument_reviews |
| HB036 | Goals and calibration are optional; use Mac goal metrics, never edit goals, Mac grades at deadline. | brief | ["GOALS/calibration optional", "goals.mac_grading.metrics", "Never edit goals", "Mac grades at deadline"] | host_task_mac_graded_goals |
| HB037 | Follow adopted rules and host-checked rules, including short_put_over_cap and calls_only. | brief | ["NEXT_RUN adopted_rules", "FEEDBACK rules checked_by host", "risk_flags short_put_over_cap/calls_only"] | host_task_host_checked_rules |
| HB038 | Address each due rules_due row and quarterly_underwater_review. | brief | ["each rules_due status due", "quarterly_underwater_review"] | host_task_host_checked_rules |
| HB039 | The first 10:00 to 15:00 NY roll start uses its own time despite cached upcoming duties. | brief | ["first 10:00-15:00 NY start", "own start not cached upcoming"] | host_task_roll_run_own_start |
| HB040 | Only an actual census clears the roll run; follow its label and central duty guide. | brief | ["actual census alone clears it", "NEXT_RUN label", "FEEDBACK next_run_guide.duties"] | host_task_roll_run_own_start; FEEDBACK next_run_guide.duties.roll_run |
| HB041 | Roll pricing uses buy ask/sell bid; furthest-first detail is checked in HB178. | brief | ["Ask buy/bid sell"] | host_task_roll_furthest_expiry |
| HB042 | Before comparison activation, nearer expiry requires no usable market/credit; expiry reason remains disclosed after activation. | brief | ["Before operator_view_comparison: furthest first, nearer only if unusable/no credit", "Say \"furthest listed expiry\" or \"nearer than furthest: <reason>\""] | host_task_roll_furthest_expiry |
| HB043 | Each due item weighs roll, assignment and close; state no current thesis when absent. | FEEDBACK next_run_guide.duties => host_input/FEEDBACK.json#/next_run_guide/duties/roll_run | ["Weigh roll, accept assignment and close", "with the thesis view or no current thesis"] | host_task_premium_paused_until_thesis |
| HB044 | Later session runs address one queued roll, redo full census, one line per name and no numbers. | brief | ["One queued roll later/session", "Full census again, one/name, no numbers"] | FEEDBACK next_run_guide.duties.roll_run |
| HB045 | rollCheck uses this run's saved listing, policy sixth and orders seventh; exceptions forbid staging. | brief | ["rollCheck: current saved listing, quote_policy sixth, current orders seventh; throw: no stage"] | host_task_roll_check_account_orders; roll: this run's account orders are required |
| HB046 | Keep rollCheck inline and fail closed on invalid observation time. | brief | ["function rollCheck(", "Number.isFinite(r)\u007c\u007cf('invalid observation time')"] | roll: quote times, debit and quantity guards remain fail-closed |
| HB047 | Roll action aliases normalize to BUY close, SELL open and LIMIT. | brief | ["BUY_TO_CLOSE:'BUY',SELL_TO_OPEN:'SELL',LIMIT:'LMT'", "actions must be BUY to close, SELL to open"] | roll: BUY_TO_CLOSE/SELL_TO_OPEN and LIMIT spellings are accepted |
| HB048 | Roll legs share symbol/right/quantity, C or P, and positive integer quantity. | brief | ["['symbol','right','quantity']", "['C','P'].includes(t.right)&&Number.isInteger(t.quantity)&&t.quantity>0"] | roll: quote times, debit and quantity guards remain fail-closed |
| HB049 | Roll legs need broker identities and a later expiry; strike improvement remains required until the gated comparison is eligible and active. | brief | ["broker contract identity required", "new expiry must be later", "strike not improved", "v===true&&r>Date.parse('2026-11-04T00:00:00Z')"] | roll: exact contract identity blocks both legs, including exchange aliases; host_task_operator_view_comparison |
| HB050 | Roll limits are finite and nonnegative; quotes obey live/delayed policy. | brief | ["limit orders only", "delayed_ok_with_check", "quote not live"] | roll: DELAYED quotes pass only under the delayed_ok_with_check policy |
| HB051 | Roll quotes are valid, not future, and no older than 15 minutes. | brief | ["invalid quote time", "r-e>9e5", "quote older than 15 minutes"] | roll: quote times, debit and quantity guards remain fail-closed |
| HB052 | Roll net cannot be a debit; zero net is allowed. | brief | ["d<0&&f('net debit')", "0===y?0:-y"] | roll: a zero net passes; roll: DELAYED quotes pass only under the delayed_ok_with_check policy |
| HB053 | Saved listing must be verified; exact leg/alias/combo duplicates block except replaced IDs. | brief | ["saved instructions must be a verified listing", "o.map(String).includes(String(e.id))", "an instruction for this contract already exists"] | roll: a saved combo blocks a roll on any of its legs; roll: legs being replaced are skipped, other duplicates still block |
| HB054 | Unresolved saved instruction identities fail closed, not substring-match strike digits. | brief | ["saved instruction contract identity unresolved", "i.includes(ci(t))\u007c\u007ci.includes(ci(e))"] | roll: unrelated contract ID containing strike digits is not duplicate |
| HB055 | Account orders require this run's verified read and object rows. | brief | ["account orders must be this run", "invalid account order"] | roll: this run's account orders are required |
| HB056 | Working/filled leg orders or unresolved same-name BUY orders block another roll. | brief | ["an order for this contract already filled", "an order for this contract is already working", "'SELL'!==U(e.side??'BUY')"] | roll: a working or filled order on the underlying blocks a second roll |
| HB057 | Ended orders, disjoint identities, other names and SELL orders do not falsely block. | brief | ["CANCELL?ED\u007cEXPIRED\u007cREJECTED\u007cREPLACED", "account order contract identity unresolved"] | roll: ended orders, other names and sells do not block; roll: a verified disjoint BUY on the same name never blocks another contract |
| HB058 | Roll checker returns rounded net, delayed flag and a BUY combo with opposite leg ratios and negative credit limit. | brief | ["+d.toFixed(2)", "priced_from_delayed", "contract_id_ex:'0;;;'+rw(t)+'/1,'+rw(e)+'/-1'", "side:'BUY'"] | roll: returns one combo request with the credit as a negative limit |
| HB059 | Stage rollCheck's one LIMIT DAY combo, never separate legs; ROLL field is checked in HB180. | brief | ["rollCheck combo LIMIT DAY, never separate legs"] | host_task_roll_format |
| HB060 | Combo net uses a 0.01 tick and maps to limit_price. | brief | ["0.01 combo tick, net_per_share = limit_price"] | host_task_option_tick |
| HB061 | List the close leg's own position with conid and side short. | brief | ["BUY_TO_CLOSE position row: its conid, side short"] | host_task_roll_close_leg_evidence |
| HB062 | Stage justified actions; no transmission, approval or read acknowledgments. | brief | ["Stage justified actions", "no transmit/approval/read acknowledgments"] | host_task_no_chat_approval |
| HB063 | Hold/nothing is information and repeats only with a new version/action. | brief | ["Hold/nothing: information, repeat only on new version/action"] | host_task_no_chat_approval |
| HB064 | Staged cards contrast a dated stated view with numerical agreement/disagreement. | brief | ["Your stated view: <quote,date> \u007c This recommendation: agrees by the numbers / differs: <reason + computed number>"] | host_task_no_chat_approval |
| HB065 | Keep the anti-echo line inline. | brief | ["No echoing preferences"] | host_task_no_chat_approval |
| HB066 | Thesis comes before pricing. | brief | ["post-results thesis", "Sales: current theses version_id", "no same-run thesis edits"] | host_task_thesis_update |
| HB067 | Flagged event probabilities accompany option odds and cite market_id; event contracts are signal only. | brief | ["NEXT_RUN event_probabilities.flagged beside option-implied odds", "cite market_id", "never trade event contracts"] | host_task_event_probabilities_signal_only |
| HB068 | Conviction uses the FEEDBACK decision card payoff line, not yield. | brief | ["Conviction: FEEDBACK decision_cards payoff line, not yield"] | FEEDBACK decision_cards.what_this_means |
| HB069 | Calls are judged freshly against recorded thesis, latest dated views and welcome assignment strike. | brief | ["Calls: fresh recorded thesis's view", "latest dated operator views", "welcome assignment strike"] | host_task_call_sell_level |
| HB070 | No recorded thesis means no call; yield/distance alone never justify it. | brief | ["no thesis, no call", "Yield/distance alone never justify"] | host_task_call_sell_level |
| HB071 | No fixed per-name levels and never ask the operator for one. | brief | ["no fixed per-name levels or asking him"] | host_task_call_sell_level |
| HB072 | A sale requires strike test, positive thesis value, usable market and no veto; doubt fails. | brief | ["Sale needs all", "strike test (puts: glad to own)", "positive thesis value", "usable market", "no rule/risk veto", "doubt fails"] | host_task_merit_not_quota |
| HB073 | Stage only passing sales; never stage just to show something. | brief | ["Only passing sales staged", "never stage to show something"] | host_task_merit_not_quota |
| HB074 | Nothing passing with priced numbers and named underlying is a complete run. | brief | ["\"nothing passes\" with priced numbers, underlying in decision.instruction.symbol, is complete"] | host_task_priced_underlying_named |
| HB075 | Free shares enable calls but do not recommend them. | brief | ["Free shares enable calls, never advise"] | host_task_merit_not_quota |
| HB076 | Never buy to open; live SELL limit lies between bid and mid. | brief | ["Never buy to open", "live SELL limit between bid/mid"] | host_task_sell_limit |
| HB077 | Short or unknown put cash coverage forbids new puts, not existing put rolls. | brief | ["book_feed.put_cash_coverage \"short\"/\"unknown\": no new short put", "existing put rolls allowed"] | host_task_put_cash_coverage |
| HB078 | New puts carry the exact Mac-covered phrase in both operator line and rationale_one_line. | brief | ["New put: \"cash coverage: covered per Mac check\" in INSTRUCTIONS FOR YOU and decision.instruction.rationale_one_line"] | host_task_put_cash_coverage_backstop |
| HB079 | New calls require call_coverage covered. | brief | ["New call: call_coverage \"covered\""] | host_task_call_coverage |
| HB080 | SELL name uses symbol, expiry, strike and Put or Call. | brief | ["SELL name \"<SYM> <expiry> <strike> Put\u007cCall\""] | FEEDBACK decision_cards.what_this_means |
| HB081 | Every SELL create is checked; flagged cards are withdrawn next run under B7. | brief | ["Every SELL create is checked", "withdraw flagged cards next run (B7), per FEEDBACK decision_cards.what_this_means"] | host_task_put_cash_coverage_backstop |
| HB082 | Czech three-year test is a stated tax consideration, not a gate. | brief | ["Czech 3-year test: state tax consideration, not gate"] | host_task_czech_three_year_test |
| HB083 | Keep quote policy inline; auto_from_reads selects REALTIME live_only pricing (#860). | brief | ["QUOTE POLICY: auto_from_reads", "REALTIME: live_only, live pricing"] | host_task_delayed_quote_policy |
| HB084 | A DELAYED leg selects delayed_ok_with_check; frozen/off-hours never stage. | brief | ["DELAYED leg: delayed_ok_with_check", "Never frozen and never off-hours"] | host_task_delayed_quote_policy |
| HB085 | Delayed single sells use ask less 25% spread; buys bid plus 25%. | brief | ["single sell ask-25% spread, buy bid+25% spread"] | QUOTE POLICY; roll: DELAYED quotes pass only under the delayed_ok_with_check policy |
| HB086 | Delayed spread is at most 10% of mid, otherwise no staging. | brief | ["spread at most 10% of mid (otherwise do not stage)"] | host_task_delayed_quote_policy |
| HB087 | rollCheck policy is argument six; combo cannot fill at debit. | brief | ["quote_policy as rollCheck's sixth argument", "combo can never fill at a debit"] | host_task_delayed_quote_policy |
| HB088 | Delayed quotes require the exact live bid/ask check warning. | brief | ["priced from DELAYED quotes: check the live bid/ask before transmitting"] | host_task_delayed_quote_policy |
| HB089 | Single limits round toward mid: Penny 0.01 below 3 and 0.05 from 3; other classes 0.05/0.10; Eurex 0.01. | brief | ["Tick toward mid: Penny 0.01/0.05 below/from 3; non-Penny 0.05/0.10; Eurex 0.01"] | host_task_option_tick |
| HB090 | Register forecasts only with a scorable view, else forecast_assessment not_required; merit check is HB181. | FEEDBACK forecast_calibration => host_input/FEEDBACK.json#/forecast_calibration/templates/registration | ["with no view worth scoring", "\"status\":\"not_required\""] | host_task_merit_not_quota |
| HB091 | Forecast registrations and both assessment shapes follow the named FEEDBACK template. | FEEDBACK forecast_calibration => host_input/FEEDBACK.json#/forecast_calibration/templates/registration | ["forecast_registrations rows have exactly these keys", "decision.forecast_assessment", "\"status\":\"required\"", "\"status\":\"not_required\""] | host_task_forecast_registration |
| HB092 | A baseless tilt is noise, including the former 50 to 55 percent example. | FEEDBACK forecast_calibration => host_input/FEEDBACK.json#/forecast_calibration/what_this_means | ["a tilt without one is noise, so skip it"] | host_task_merit_not_quota |
| HB093 | At most 20 research calls; stage when decided, by minute 20. | brief | ["<=20 research calls", "stage on decision, by minute 20"] | host_task_run_budget |
| HB094 | At most one new instruction/run; each decision is a card first (#914), then any IBKR instruction create or delete, then the candidate write. | brief | ["<=1 new instruction/run (B6)", "card first (FEEDBACK decision_card, read back)"] | host_task_instruction_staging |
| HB095 | Follow all NEXT_RUN open_instructions regardless of card display with this run's reads. | brief | ["FOLLOW-UP: NEXT_RUN open_instructions, shown or not", "Current reads"] | host_task_open_instructions_follow_up |
| HB096 | Paste lifecycle helper and call buildPositionPresence with current read; never raw response. | brief | ["paste host_tools/lifecycle_projection.js, buildPositionPresence({contractId,read:r}), never raw"] | lifecycle projection takes the matching read time, not a legacy cycle-start value |
| HB097 | Never emit order_ended_unfilled lifecycle rows. | brief | ["No order_ended_unfilled"] | host_task_open_instructions_follow_up |
| HB098 | Establish outcome cause from IBKR or say once gone, cause not visible in IBKR. | brief | ["IBKR cause, else once \"gone, cause not visible in IBKR\""] | host_task_guide_with_conviction |
| HB099 | Volunteered words are neither IBKR outcomes nor delete requests. | brief | ["Volunteered words are not an IBKR outcome or a delete request"] | host_task_volunteered_words |
| HB100 | Fresh full/focused candidates start from their named templates, never old candidates. | brief | ["CANDIDATE: FEEDBACK next_candidate_template.instructions/full, next_work_template/focused; fresh only"] | host_task_fresh_candidate |
| HB101 | Serialize JSON/code with JSON.stringify, never string concatenation. | brief | ["JSON.stringify, no JSON/code concatenation"] | host_task_json_serialization |
| HB102 | Never compute other hashes than blobSha and buildPositionPresence. | brief | ["hashes only blobSha/buildPositionPresence"] | host_task_json_serialization |
| HB103 | Omit memory_distillation; carry portfolio_positions only after a failed positions read and when eligible, never beside its attestation (#937); tool manifest prohibition is HB182. | brief | ["No memory_distillation.", "unchanged_from_prior portfolio_positions only if this run's positions read failed after its retry"] | FEEDBACK next_candidate_template.instructions |
| HB104 | Every full-review stage remains required and follows the B3/template mechanics; none may be deleted. | brief | ["All full stages required (B3)", "FEEDBACK next_candidate_template.instructions/full"] | host_task_full_review_stages |
| HB105 | Specialists never reuse core stage IDs; inline preflight enforces this. | brief | ["reserved core stage", "s.stages.includes(o.candidate_id"] | preflight: a selected specialist cannot reuse a reserved core stage ID |
| HB106 | Learning dispositions stay dense until the template permits artifact-only rows. | brief | ["learning_stage_dispositions: template; dense until artifact-only"] | host_task_sparse_learning_dispositions |
| HB107 | Memory citations use the packet IDs and template wording. | FEEDBACK next_candidate_template.instructions => host_input/FEEDBACK.json#/next_candidate_template/instructions | ["memory_retrieval: memory_ids (the NEXT_RUN memory_packets ids you used, [] if none)", "memory changed nothing because <reason>"] | host_task_memory_citations |
| HB108 | Every cited memory ID is checked against the journal; pre-October-31 counting-only clause is historical. | brief | ["memory_packets -> memory_ids; Mac checks every cited id against journal"] | host_task_memory_citations |
| HB109 | Belief rows follow FEEDBACK shape and journal IDs; missing changes are unexplained. | FEEDBACK belief_updates.what_this_means => host_input/FEEDBACK.json#/belief_updates/what_this_means | ["changes the Mac derived from the journal", "unexplained_recent", "ids_dropped: prior or evidence ids admission could not find", "A row explains a change"] | host_task_belief_updates |
| HB110 | Paste helpers each run; capture read completion, attach read:r, never restamp. | brief | ["HELPERS: paste each run", "r=await captureRead(()=>tool(...))", "calls/market evidence read:r, never restamp"] | read capture: stamps completion after NEXT_RUN, never invocation or cycle start |
| HB111 | Keep the full account helper call inline, TOTAL count and at most 25 held rows from guidance. | brief | ["A=buildAccountEvidence({cycleId,portfolio:{positionCount(TOTAL),cashPct,positions:[<=25 held rows as FEEDBACK next_run_guide.positions says]},orders,trades,savedInstructionsResult,calls})"] | host_task_attention_positions; host_task_inline_helper_call |
| HB112 | Keep market helper call inline with EU and US. | brief | ["M=buildMarketSessions({cycleId,markets:[EU,US]})"] | host_task_inline_helper_call |
| HB113 | Keep schedule helper call inline with current read time, scheduled/no intervention and prior outcome. | brief | ["SC=copyScheduleContext(FEEDBACK,{started_at,source_observed_at:r.observed_at,trigger:'scheduled',intervention:'none',prior_run_outcome})"] | host_task_inline_helper_call |
| HB114 | Keep assembleStrictCore call inline with A, M and SC. | brief | ["assembleStrictCore(candidate,{accountEvidence:A,marketSessions:M,scheduleContext:SC})"] | host_task_inline_helper_call |
| HB115 | Helper exceptions require fixing the value, never bypass; outputs remain unchanged. | brief | ["Helper exceptions: fix, never bypass; output unchanged"] | host_task_strict_core_helpers |
| HB116 | Prior outcomes stay inline: landed with SHA/listing proof, write_blocked, read_failed tool, code_error message, unknown. | brief | ["prior_run_outcome:landed (STAGE CHECK/listing proof),write_blocked,read_failed:<tool>,code_error:<msg>,unknown"] | host_task_inline_prior_outcomes |
| HB117 | Keep STRICT-CORE v1 and every helper implementation inline. | brief | ["// STRICT-CORE v1", "function buildAccountEvidence(", "function buildMarketSessions(", "function copyScheduleContext(", "function assembleStrictCore(", "function preflight("] | host-task embeds the same STRICT-CORE helpers as host_helpers.js |
| HB118 | Core timestamps require valid ISO offsets; numbers finite; enums normalize; cycle IDs use structured UTC identity. | brief | ["ISO time+offset", "Number.isFinite(e)", "toLowerCase()", "E('cycleId')"] | schedule: each bad timestamp names its exact field; timestamps: the Unix epoch is valid, not a missing time |
| HB119 | Core rows are arrays, allow only declared keys plus proven conid, and require all fields. | brief | ["': array'", "': bad key '", "': no '", "e.conid??delete r.conid"] | negative baseline builds; orders and trades keep their contract identity (conid) |
| HB120 | Core calls bind tool_call_id, tool/action/arguments, capture origin, read time and source refs/web sources. | brief | ["tool_call_id:e", "call:{action:s.action", "capture_origin", "observed_at:r", "source_refs", "web_sources"] | read capture: evidence keeps each read time and assembly derives honest cycle clocks |
| HB121 | captureRead stamps after successful completion and propagates failed reads without invented capture. | brief | ["const captureRead=async e=>({result:await e(),observed_at:(new Date).toISOString()})"] | read capture: a failed read propagates, with no fabricated capture |
| HB122 | Account evidence uses total nonnegative integer position count and at most 25 attention rows. | brief | ["positionCount: TOTAL, int", "positions: max 25", "attestation_schema_version:2,positions_scope:'attention'"] | runtime/test_account_attestation.py::PortfolioAttentionScopeTests |
| HB123 | Attention rows contain symbol, asset class, side and a weight from 0 to 100 percent of NLV (#946), optional conid, never private quantities/values. | brief | ["['symbol','asset_class','side','weight_pct']", "'long\u007cshort'", "weight_pct>100"] | runtime/test_account_attestation.py::ForbiddenKeysAreCaughtAnywhereTests |
| HB124 | Orders and trades retain their allowed IDs, side and quantity; trades require offset time; saved instructions retain raw listing. | brief | ["['order_id','symbol','side','order_type','status','quantity']", "['trade_id','symbol','side','quantity','trade_time']", "savedInstructionsResult: raw listing"] | orders and trades keep their contract identity (conid); saved instructions: a redacted count is refused before staging |
| HB125 | Account attestations bind each producer to its own captured read, not a shared cycle timestamp. | brief | ["s[e]?.read?.observed_at", "'host_attestation',ob(o)", "ob('savedInstructions')"] | read capture: legacy shared observedAt cannot replace missing per-read provenance |
| HB126 | Market sessions contain both EU and US, unique region, venue/timezone, boolean openness and consistent status. | brief | ["EU\u007cUS", "dup, venue/timezone, or isOpen vs status", "need EU and US"] | market sessions: nextOpen and nextClose errors name the field and region |
| HB127 | Market evidence is nonempty with tool/result, valid captured time, future next opens/closes. | brief | ["evidence tool/result", "must be future", "evidence: empty"] | market sessions: nextOpen and nextClose errors name the field and region |
| HB128 | Host market summaries require HTTP source URL; connector evidence requires raw object. | brief | ["sourceUrl", "raw connector object", "published_at:null,retrieved_at:u"] | host-task embeds the same STRICT-CORE helpers as host_helpers.js |
| HB129 | Market observed_at is newest read; evidence IDs bind regions and overlap derives EU/US state. | brief | ["observed_at:new Date(n).toISOString()", "evidence_tool_call_ids:c", "'both_open':'eu_only'", "'us_only':'none_open'"] | read capture: evidence keeps each read time and assembly derives honest cycle clocks |
| HB130 | Schedule copies the FEEDBACK template but derives expected_slot from actual start, anchor, cadence and grace. | brief | ["FEEDBACK.next_candidate_template.schedule_context: host_input/FEEDBACK.json", "o.anchor_at", "o.cadence_minutes", "o.grace_minutes", "differs from derived slot"] | schedule: anchor_at derives the 14:57Z slot without mutating FEEDBACK |
| HB131 | Schedule rejects unresolved placeholders, bad fields, starts beyond pre-anchor grace and explicitly wrong slots. | brief | ["before anchor_at beyond grace_minutes", "schedule_context needs", "integer>0", "expected_slot: differs from derived slot"] | schedule: every invalid contract field is named, not hidden by Invalid time value; schedule: grace boundary and pre-anchor start match the Mac rule |
| HB132 | Assembly replaces strict producer evidence, attaches market/schedule state, derives source time and as_of from reads. | brief | ["n.some(t=>t.producer==e.producer)", "source_observed_at:t.find", "e.as_of=(e.snapshot??={}).as_of=new Date(Math.max"] | read capture: evidence keeps each read time and assembly derives honest cycle clocks |
| HB133 | Assembly removes private snapshot fields and normalizes allowed decision statuses. | brief | ["['positions','cash','cash_pct','position_count','net_liquidation_value','open_orders','trades']", "'blocked\u007cwait\u007cresearching\u007cexperiment\u007crecommended'"] | negative: invalid decision status |
| HB134 | preflight requires FEEDBACK contract and validates top-level types/patterns and allowed producers. | brief | ["preflight: read host_input/FEEDBACK.json", "s.top_level", "s.patterns", "s.producers"] | preflight: needs FEEDBACK and its contract; preflight: each missing key, wrong type or value is named in one error |
| HB135 | preflight respects full/focused scope, carry-forward, compact stages and stage anchors. | brief | ["s.full_review_only", "e.unchanged_from_prior", "s.stage_anchors", "s.host_work_evidence"] | preflight: carried fields, retired agenda, compact stage_status and anchors as admission allows; preflight: a focused run skips the full-review keys and stage outputs |
| HB136 | preflight rejects unbacked selections and reserved specialist core IDs. | brief | ["reserved core stage", "selected&&e.candidate_id"] | preflight: a selected specialist cannot reuse a reserved core stage ID |
| HB137 | Dense learning rows are required only when FEEDBACK's contract requires them. | brief | ["if(s.top_level[d]&&Array.isArray(e[d]))", "['learning_audit','meta_research','self_improvement']"] | preflight: dense learning rows are required individually until FEEDBACK retires them |
| HB138 | Completed consumers require completed dependencies; gaps do not invent completed passes. | brief | ["s.stage_dependencies", "dependency '+s+' not completed"] | preflight: stage dependencies refuse skipped work, never fabricate completion |
| HB139 | Evidence needs tool_call_id, not call_id; raw projections need supported JSON pointer bindings. | brief | ["tool_call_id missing, not call_id", "json_pointer_v1", "source_path and target_path only"] | preflight: flattened call_id rows fail before publication; preflight: malformed projection bindings name the exact path before staging |
| HB140 | One coupled STAGE CHECK invocation owns separate write/read calls to the semantic staging path. | brief | ["stageWrite once: host_staging/<cycle_id>.semantic.json"] | host_task_single_staging_write; the brief embeds the canonical coupled staging helper |
| HB141 | preflight precedes hashing/write; repair exceptions before publication, never bypass. | brief | ["preflight(candidate,FEEDBACK), stageWrite once", "Helper exceptions: fix, never bypass; output unchanged"] | host_task_stage_check_coupled |
| HB142 | Serialize once, hash the exact string, print path/length/SHA and retain both IO results/exceptions. | brief | ["JSON.stringify, no JSON/code concatenation", "const s=blobSha(t)", "console.log({path:p,length:t.length,sha:s})", "try{return await f(...x)}catch(e)"] | stage write derives the digest from the exact bytes it sends |
| HB143 | Never rerun the caller after publication starts. | brief | ["No copied SHA/caller retry"] | host_task_single_staging_write |
| HB144 | Always attempt read-back after the write through its own exception-capturing callback. | brief | ["let x=await call(w,p,t),y=await call(r,p)", "read_result:y"] | stage write reads back after a blocked write but never resends |
| HB145 | Landed requires matching SHA in either result, not content, and reports commit. | brief | ["const ok=()=>shaSeen(x,s)\u007c\u007cshaSeen(y,s)", "status:ok()?'landed':'unverified'", "Print commit/attempts/length/sha"] | stage check: landed only when a result carries the blob SHA |
| HB146 | Missing SHA or unsurfaced output means unverified with exact attempts, never a caller write retry. | brief | ["unsurfaced=unverified", "attempts:a", "No copied SHA/caller retry"] | host_task_stage_check_coupled |
| HB147 | A read-back never permits resending a blocked write. | brief | ["no safety/permission/other errors/second retry", "['The tool failed internally','Script error: The tool failed internally'].includes(x?.error)"] | stage write reads back after a blocked write but never resends |
| HB148 | One helper retry requires the exact internal-error forms and a 404, never safety/permission/other errors. | brief | ["ONE RETRY: helper only", "['The tool failed internally','Script error: The tool failed internally'].includes(x?.error)&&y?.status===404", "no safety/permission/other errors/second retry"] | host_task_stage_check_one_retry |
| HB149 | Before retry pause thirty seconds and reread; a newly verified result forbids retry despite a false-negative 404. | brief | ["call(pause,30000)", "y=await call(r,p);a.push({read_result:y})", "if(y?.status===404&&!ok())"] | a read found after the wait forbids the internal-error retry |
| HB150 | Preserve the immutable string within one invocation instead of reconstructing or transcribing a digest across cells. | brief | ["const s=blobSha(t)", "call(w,p,t)", "No copied SHA/caller retry"] | stage write derives the digest from the exact bytes it sends |
| HB151 | Retry the identical path/text once through the same captured callback, never alter encoding/endpoint. | brief | ["x=await call(w,p,t);y=await call(r,p)", "try{return await f(...x)}catch(e)"] | internal failure retries identical bytes only after two not-found reads |
| HB152 | The single retry gets one read-back; never retry again or after safety/permission errors; retain both attempts. | brief | ["no safety/permission/other errors/second retry", "a.push({write_result:x,read_result:y})", "attempts:a"] | internal failure retries identical bytes only after two not-found reads |
| HB153 | Keep STAGE CHECK SHA helpers inline; blobSha hashes actual UTF-8 git blob bytes. | brief | ["// STAGE CHECK v1", "function blobSha(t)", "'blob '+m.length+'\\0'", "codePointAt(0)"] | stage check: blobSha is the git blob id of the UTF-8 bytes |
| HB154 | shaSeen only checks SHA inclusion and fails closed when result cannot serialize. | brief | ["function shaSeen(x,s){try{return JSON.stringify(x).includes(s)}catch{return false}}"] | stage check: landed only when a result carries the blob SHA |
| HB155 | Stop after staging checks. | brief | ["- Then stop"] | STAGE CHECK |
| HB156 | Reply identifies cycle and STAGE CHECK, always attempted KB, and elapsed minutes unless staged. | brief | ["cycle <id>: STAGE CHECK result", "attempted text.length/1000 KB always", "unless staged, elapsed minutes"] | host_task_chat_write_loss_report |
| HB157 | Reply work includes at most three new sourced findings, decision/next and forecast. | brief | ["Work: <=3 new sourced findings, decision/next, forecast"] | section 5 Reply |
| HB158 | Reply includes goals from FEEDBACK; pre-October-31 disabled clause is historical. | brief | ["goals: FEEDBACK goals"] | host_task_mac_graded_goals |
| HB159 | Read brain report after 16:00 NY for Headline/What I need from you; never put it in candidate. | brief | ["After 16:00 NY: reports/brain/<today's NY date>.md", "Headline/\"What I need from you\"", "never in candidate"] | host_task_brain_report |
| HB160 | Reply tables cover roll, risk and staging. | brief | ["Tables: roll/risk/staging"] | section 5 Reply |
| HB161 | Keep RUN NOTE inline: nonstaged run writes once, separately in try/catch before reply; no blocked text/retry. | brief | ["RUN NOTE, if not staged: separate try/catch before reply", "create_file host_staging/run_notes/<cycle_id>.json once, no blocked text/retry"] | FEEDBACK run_note |
| HB162 | Run note uses FEEDBACK guidance or four-string JSON fallback; failure leaves chat only. | brief | ["FEEDBACK run_note or JSON.stringify({cycle_id,started_at,outcome:\"other\",summary:\"Stopped\"})", "Fail: chat only"] | FEEDBACK run_note |
| HB163 | Reply ends INSTRUCTIONS FOR YOU and leads with recommendations and their numbers. | brief | ["End INSTRUCTIONS FOR YOU", "Lead recommendation/numbers"] | host_task_instructions_for_you; host_task_guide_with_conviction |
| HB164 | Conviction is thesis/market gap, never bare label; never delegate judgment, ask only facts only operator has. | brief | ["conviction = thesis/market gap, never bare label", "Never hand judgment back", "ask only facts only he has"] | host_task_guide_with_conviction |
| HB165 | Operator brief includes B6 terms, why/by when/do-not-transmit-if/id and exact combo limit/credit. | brief | ["B6 terms/why/by when/do not transmit if/IBKR id, combo limit/credit", "match staged instruction exactly"] | host_task_instructions_for_you |
| HB166 | Without an instruction end with No action and reason. | brief | ["Else \"No action: <reason>\""] | host_task_instructions_for_you |
| HB167 | Keep the standing prompt pointer reachable. | brief | ["prompts/host-standing-schedule.md (main)"] | host_task_follows_part_b |
| HB168 | Keep the NEXT_RUN and FEEDBACK read-file pointers inline. | brief | ["host_input/NEXT_RUN.json", "host_input/FEEDBACK.json"] | host_task_read_retry_once |
| HB169 | Keep preferences and research method read pointers. | brief | ["OPERATOR_PREFERENCES.md", "RESEARCH_METHOD.md"] | READ |
| HB170 | Keep instrument map and due-label pointers reachable. | brief | ["docs/INSTRUMENT_MAP.md section 7", "instrument_review due_now"] | host_task_instrument_map_checks; host_task_instrument_reviews |
| HB171 | Keep thesis shapes/helper and current-version pointers reachable. | brief | ["FEEDBACK theses.write_shape", "host_tools/thesis_outcome.js", "no_thesis_shape", "theses version_id"] | host_task_thesis_update |
| HB172 | Keep goal-metrics, host-rules and due-rule pointers reachable. | brief | ["goals.mac_grading.metrics", "FEEDBACK rules checked_by host", "rules_due"] | host_task_mac_graded_goals; host_task_host_checked_rules |
| HB173 | Keep payoff, withdrawal-card and forecast-template pointers reachable. | brief | ["FEEDBACK decision_cards", "FEEDBACK forecast_calibration"] | host_task_roll_format; host_task_forecast_registration |
| HB174 | Keep lifecycle helper and full/focused template/stage pointers reachable. | brief | ["host_tools/lifecycle_projection.js", "next_candidate_template", "next_work_template", "All full stages required (B3)"] | host_task_fresh_candidate; host_task_full_review_stages |
| HB175 | Keep memory/learning/belief template and row-shape pointers reachable. | brief | ["FEEDBACK next_candidate_template.instructions", "learning_stage_dispositions: template", "FEEDBACK belief_updates.what_this_means"] | host_task_memory_citations; host_task_belief_updates |
| HB176 | Keep attention-row guidance and run-note fallback pointers reachable. | brief | ["FEEDBACK next_run_guide.positions", "FEEDBACK run_note"] | host_task_attention_positions |
| HB177 | Prep paragraph starts Session prep: and uses the decision/focused next-step location. | FEEDBACK next_run_guide.duties => host_input/FEEDBACK.json#/next_run_guide/duties/session_prep | ["paragraph starting \"Session prep:\"", "in decision.rationale, or in host_work.next_step"] | host_task_session_prep_reaches_us_session |
| HB178 | Roll expiry stays furthest-first until comparison activation; unusable/no-credit alternatives explain earlier nearer choices. | brief | ["Before operator_view_comparison: furthest first, nearer only if unusable/no credit"] | host_task_roll_furthest_expiry |
| HB179 | Assignment comparisons include tax lots. | brief | ["weigh roll, assignment (tax lot), close"] | host_task_premium_paused_until_thesis |
| HB180 | Roll instruction field has action ROLL and exact combo description/legs. | FEEDBACK decision_cards.what_this_means => host_input/FEEDBACK.json#/decision_cards/what_this_means | ["decision.instruction: action \"ROLL\"", "legs [BUY_TO_CLOSE leg, SELL_TO_OPEN leg]", "decision.ibkr_instruction_id is the combo's id"] | host_task_roll_format |
| HB181 | Forecasts are optional and never quota-driven; a stated reason to deviate from base rate is necessary. | FEEDBACK forecast_calibration => host_input/FEEDBACK.json#/forecast_calibration/what_this_means | ["optional, never due and never counted against a number", "only when you hold a stated reason to deviate from the base rate"] | host_task_merit_not_quota |
| HB182 | Never send tool_manifest_report; Mac carries its last finalized inventory. | FEEDBACK next_candidate_template.instructions => host_input/FEEDBACK.json#/next_candidate_template/instructions | ["Never send tool_manifest_report: the Mac carries the last finalized inventory forward"] | host_task_full_review_stages |
| HB183 | Quote tier comes from this run's option top-status, not stock quotes, previous reads or profile settings. | brief | ["auto_from_reads, this run's option top-status, never stock/past reads or a profile setting"] | host_task_delayed_quote_policy; runtime/test_execution_preferences.py |
| HB184 | Unknown quote tier permits no staging. | brief | ["unknown: none"] | host_task_delayed_quote_policy; runtime/test_execution_preferences.py |
| HB185 | Cards state the option quote tier and resolved policy. | brief | ["State tier/policy in the card"] | host_task_delayed_quote_policy; runtime/test_decision_cards.py |
| HB186 | rollCheck defaults to auto_from_reads and any DELAYED leg resolves conservative delayed policy. | brief | ["n='auto_from_reads'", "'auto_from_reads'===n&&(n=c.some(t=>/^delayed$/i.test(String(t.quote_type)))?'delayed_ok_with_check':'live_only')"] | roll: automatic policy uses both current option legs, never a past tier |
| HB187 | rollCheck returns the resolved quote_policy with its priced result. | brief | ["return{net_per_share:y,quote_policy:n,priced_from_delayed"] | roll: automatic policy uses both current option legs, never a past tier |
| HB188 | DQ13 source-check fields follow the explicit FEEDBACK shape and current NEXT_RUN duty label. | brief | ["DQ13 reads: FEEDBACK theses.source_check_shape", "per NEXT_RUN label and guide"] | host_task_thesis_source_check; runtime/theses.py::SOURCE_CHECK_SHAPE; runtime/test_theses.py |
| HB189 | Before operator_view_comparison activates, both thesis and operator-conditioned view must pass. | brief | ["Until operator_view_comparison is active, thesis and his view must both pass"] | host_task_operator_view_comparison; runtime/test_operator_view_comparison.py |
| HB190 | After activation, disclose both values with agrees/differs and no view-only veto. | brief | ["then disclose both with agrees/differs, no view veto"] | host_task_operator_view_comparison; runtime/test_operator_view_comparison.py |
| HB191 | Activated roll ranking uses thesis economics, not expiry or strike preferences. | brief | ["After activation: thesis economics rank, not expiry/strike preferences"] | host_task_roll_furthest_expiry; runtime/test_roll_verdicts.py |
| HB192 | rollCheck argument eight is true only when NEXT_RUN says operator_view_comparison is active. | brief | ["Argument 8 true only when operator_view_comparison is active in NEXT_RUN"] | host_task_operator_view_comparison; host_tools/js_helpers_test.mjs |
| HB193 | rollCheck defaults that flag false and relaxes strike improvement only with strict true after November 4, 2026 UTC. | brief | ["s,v=false", "v===true&&r>Date.parse('2026-11-04T00:00:00Z')"] | host_tools/js_helpers_test.mjs gated strike checks |
| HB194 | Handle premises due for scoring using the frozen observation shape and guidance in FEEDBACK. | brief | ["Premises due for scoring", "FEEDBACK theses.premise_outcomes"] | host_task_thesis_premise_scoring; runtime/test_thesis_premises.py |
| HB195 | Business observations come from a primary filing, not prices or successor wording. | brief | ["primary filing"] | host_task_thesis_premise_scoring; runtime/test_thesis_premises.py |
| HB196 | Keep misses when recording business premise outcomes. | brief | ["keep misses"] | host_task_thesis_premise_scoring; runtime/test_thesis_premises.py |
| HB197 | Fixed empty Git-blob vector self-checks before any write. | brief | ["blobSha('')!='e69de29bb2d1d6434b8b29ae775ad8c2e48c5391'", "throw Error('self-check failed')"] | zero digest fails the helper self-check before any write |
| HB198 | An independent nonempty Git-blob vector also self-checks before writing. | brief | ["blobSha('hello\\n')!='ce013625030ba8dba906f756967f9e9ca394464a'"] | zero digest fails the helper self-check before any write |
| HB199 | Hash verification owns the exact text sent, with FEEDBACK but no expected-digest argument. | brief | ["async function stageWrite(p,t,w,r,pause,feedback)", "const s=blobSha(t)", "call(w,p,t)"] | stage write derives the digest from the exact bytes it sends |
| HB200 | Missing pause or a failed pause disables the helper retry. | brief | ["if(pause&&!ok()", "if(!z?.error)", "pause_result:z"] | host_tools/js_helpers_test.mjs coupled staging checks |
| HB201 | Keep the twenty-call cap inline and reach research-accounting instructions through the existing candidate pointer. | brief | ["<=20 research calls", "CANDIDATE: FEEDBACK next_candidate_template.instructions/full"] | runtime/test_research_call_accounting.py; runtime/test_host_feedback.py::test_call_accounting_and_trade_read_guidance_reach_the_host |
| HB202 | Expand FEEDBACK's exact shared-value references before use or filling templates; never publish reference objects as candidate fields. | brief | ["FEEDBACK=expandFeedback(FEEDBACK) before use", "host_tools/shared_input.js", "never send refs"] | host_tools/js_helpers_test.mjs; runtime/test_feedback_diet.py |

## Compaction disposition

The initial 176 rows were checked against the original brief before editing.
Six split rows make relocations explicit. Six later rows retain the quote-tier
rules and DQ13 guidance after rebasing onto #858, #860 and #861. Five more
preserve #869's gated operator-view comparison when rebasing onto train88
head `efdb891e508a99fb835f8c1f4be185fae49ceaae`.

Moved to sections already read by the host:
- `FEEDBACK next_run_guide.duties`: prep paragraph/prefix, thesis gap/outcome
  and no-sale-price rule, roll expiry/reason and three-choice comparison.
- `FEEDBACK forecast_calibration`: registration and assessment shapes,
  optional/merit-only forecasting and the baseless-tilt warning.
- `FEEDBACK next_candidate_template.instructions`: omitted tool manifest and
  memory citation/changed-nothing wording. Stage forms remain governed by B3
  and the same template; reserved core IDs still fail inline preflight.
- `FEEDBACK belief_updates.what_this_means`: row shape, journal ID binding
  and unexplained-change reporting.
- `FEEDBACK decision_cards.what_this_means`: the ROLL instruction field/legs.

Deleted text, not behavior:
- Memory's `after 2026-10-31`/`before that` transition: October 31, 2026 has
  passed; every cited ID is still checked, stated as ordinary behavior.
- Goals' `none (not enabled until 2026-10-31)`: its disabled period has passed;
  reply follows actual FEEDBACK goals and Mac deadline grading remains inline.
- The learning transition is shortened, not deleted: dense rows remain required
  until the template permits artifact-only rows. Its future cutover is unchanged.
- Historical operator/builder attribution labels and repeated sentences:
  authorship dates are not conditions; the underlying rules remain.
- The 50 to 55 percent example: FEEDBACK's existing rule says every baseless
  tilt is noise, preserving the example's meaning without a numerical example.

The compaction snapshot kept the four helper call lines, outcome list,
STRICT-CORE, rollCheck and SHA code inline. Code matched train88 byte-for-byte, including #869's default-false
activation flag and strictly-after-November-4 eligibility check.
Safety, READ, RUN NOTE, anti-echo, quote-policy
and cash-coverage rules remain inline. Compaction does not change admission.
#860 supersedes the original live_only default, not the delayed safety limits.
#861 keeps unchecked-adoption source checks in the ranked thesis duty and
requires canonical reads through its source_check_shape; the brief follows
that current NEXT_RUN label rather than only older static guidance.
#858 is report-side OPRA value measurement, not a new mandatory host duty.
Its implementation remains inherited from main without compaction edits.
#865's focused-thesis, public-source reuse and optional timing guide remains
reachable through the focused template's instructions. #866's results context
remains on NEXT_RUN roll, card, instruction and stress-close rows; the READ
contract and actual duty labels still govern it. No train88 implementation or
activation record is changed by compaction.

#871 adds the premise-scoring pointer, primary-filing read and retained
misses. Prep and roll guidance uses the existing central duty guide; the
decision-card pointer remains on follow-up and withdrawal instructions.
Removing those repeated pointers offsets the new words without removing
their destinations or obligations.

## Reliability follow-up #859

`stageWrite` replaces the cross-cell reconstruction mechanics in HB140 to
HB152. One invocation retains immutable text and owns separate captured
write/read callbacks. The original `blobSha` and `shaSeen` implementations
are unchanged. Fixed-vector checks precede publication; SHA-only verification,
exact internal-error forms, a thirty-second pause, a second not-found read,
one identical retry and safety/permission prohibitions remain enforced.
HB197 to HB200 record the new self-check and coupled-call obligations.

HB093's budget stays inline. Same-document page navigation counts once;
different documents and search invocations remain separate. Local builds
and writes are not research. These explanations and the callback call shape
live in `FEEDBACK.next_candidate_template.instructions`, reached by HB100
and HB201 and checked by the host-feedback tests. Evidenced counts are only
a lower bound; optional count reports and overruns are warnings, not refusals.

HB125 still binds a selected trades attestation to its own read time. The
helper tests and FEEDBACK guidance clarify that a later empty read does not
erase an earlier successful bounded read. HB010 now also has read-side
projection protection: forbidden audit locators become null, journal IDs
stay citations, and NEXT_RUN gets no new line. Admission is unchanged.
