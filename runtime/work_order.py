"""Compact Mac-generated work order: ``host_input/NEXT_RUN.json`` (#416).

FEEDBACK carries the host's entire durable state and keeps growing; the host
still has to work out, every single run, which of its many sections is the
one that actually matters right now. This is the Mac deciding that first,
mechanically, from the same durable state FEEDBACK already summarised --
due duties, due forecasts, fired review triggers, parked items the host must
not revisit, and a short list of candidate next steps with one-line reasons.
FEEDBACK remains the drill-down; this is the summary read first.

``book_feed`` and ``book_events`` (docs/FLEX_DAILY.md) come from the journal
records ``runtime.book_events`` ingests from the Mac's daily Flex fetch:
the feed status and, for its statement date (with the earlier days a
caught-up statement covered), at most 10 rows of event type
and canonical underlying symbol. ``settled_by_broker`` keeps each
assignment and exercise of the 30 days up to that statement date as one
line, the name, the event word and its date "settled from the broker
statement" (``runtime.book_events.settled_events``), so a run resolves a
watch item reconciling it instead of re-reading the trade feed, whose
option rows carry no contract identity; the opportunity ledger's items on
that name carry the same line (``broker_settled``). ``premium_hints`` and ``risk_flags`` (same
statement date, at most 5 rows per hint type) are hint type words and
symbols the Mac derived from the private book. ``book_hints_definition``
is ``outdated`` while they come from an older definition of the hint types
than the code's (then the premium rows and the roll run say so),
``current`` otherwise, null without hints. ``fill_observations`` (at
most 10, newest statement first, evidence within 5 US trading days of the
newest statement) name staged instructions whose Flex
executions look like a fill (``fill_candidate``, ``partial_candidate``) or
conflict with it (``mismatch``, ``ambiguous``): instruction id, its epoch
(``instruction_epoch``, IBKR's creation_time: IBKR reuses ids), the
epoch's symbol and card_id when a card shows it (an epoch whose card has
ended is left out), state and the evidence ``statement_date`` only, a
diagnostic that never changes a lifecycle state. ``book_reconcile``
is the newest statement date's reconciliation of the private book against
the accepted cycles' fresh IBKR reads (``reconciled``,
``reconciled_with_lag``, ``unexplained_differences`` or
``no_pairable_cycle``, with that date), or null before the first one. Never
strikes, expiries, counts or amounts.

Private-book staleness (docs/ALWAYS_ON_AZURE.md, section 7): ``book_feed``
is ``unavailable`` with reason ``stale`` and the last ``statement_date``
when a cloud writer (``github_fallback``, ``azure_fallback``,
``github_event``: no private book, no Flex spool) writes the order, or when
that statement date is two or more US trading days behind the last completed
US session (16:00 New York), on any writer. ``book_stale`` then names the date and the sections that are
as of it (book_events, book_reconcile, fill_observations, premium_hints,
risk_flags, rules_due), which are kept, not refreshed, and each US-session
premium candidate says so; it is null while the book is current.

``roll_queue`` (prompts/host-task.md EXPIRING ITM ROLLS step 3) is the
durable roll queue: the ``<SYM> short calls: queued`` lines of the full
``decision.rationale`` of today's newest full candidate (New York date;
focused host_work runs never count) that carries such lines, accepted,
refused or still pending in host_staging/, else of today's newest accepted
full review; one row per underlying and option kind with its disposition
word and ``source_cycle_id``, at most 20. A refused roll run keeps its
state: ``roll_run`` is done only by a full candidate (accepted, refused or
pending) started in its window that did the census: the selected
``agenda-roll-census-<YYYYMMDD>`` agenda candidate, roll lines in its
``decision.rationale`` or a roll create (action ROLL or a combo) whose id a
later get in the same candidate lists. Any other run in the window, even an
accepted one, leaves it due. During the
US regular session ``candidates`` are only the due roll run, one queued
roll a session and one ``premium`` row per premium_hints name no
US-session candidate of today priced or decided: its
``decision.instruction.symbol``, a verified create, the selected agenda
instrument, an ``opportunity_updates`` row that creates the idea, changes
its state or resolves research, or an IBKR quote or chain read whose
research row names it (quota review 2026-10-28, finding 18). A revisit row
copied from the template (same state, ``no_new_information``) never
counts. A risk flag never creates a premium row (finding 4): on a premium
name it is a ``veto check`` and the row is ``calls_only``. An
``early_assignment_risk`` name is also roll-run work: the due roll run's
reason names it (EXPIRING ITM ROLLS reviews those puts at any expiry).
While ``book_feed.put_cash_coverage`` is not ``covered`` every row is
``calls_only``. An assigned_stock_plan_due hint whose name has a decision
on record in the last 7 days (an accepted run whose decision named it, a
reasoned hold included, or its rule-assignment-plan-deadline line) makes
no row, and its premium_hints row carries ``plan_recorded_by`` (finding
15).
The FEEDBACK rationale is cut at 160 characters, so this reads the accepted
inputs and staged candidates themselves. Empty when nothing parses.

``session_prep`` is today's (New York date) newest candidate started before
09:30 New York whose ``host_work.next_step`` or ``decision.rationale``
carries a ``Session prep:`` marker: ``source_cycle_id`` and the text from
the marker to the next blank line, at most 600 characters (the
``next_step`` cap); null otherwise. ``session_prep`` the duty is done only
by such a candidate started in its window. ``rules_due`` lists, while
rule-assignment-plan-deadline is approved, each premium_hints
``assigned_stock_plan_due`` name with status ``due`` or ``done`` (an
accepted decision in the last 7 days carries its
``rule rule-assignment-plan-deadline <cycle_id>: <SYM>`` line, FEEDBACK
``rules.rule_lines``). While rule-quarterly-underwater-review is approved,
duty ``quarterly_underwater_review`` is due from the first US trading day
of each calendar quarter until an accepted decision of that quarter
carries a ``rule rule-quarterly-underwater-review <cycle_id>:`` line.
Duty ``goal_setting`` is FEEDBACK ``goals.mac_grading.duty``
(runtime/self_set_goals.py, from its cutover): an invitation, ``optional``
whatever the open count, with one short progress line per open Mac-graded
goal. Duty ``chain_read`` (gate DQ4, ``chain_read_duty``) asks, in the US
regular session, for the chain read the most exposed thesis name still
needs (runtime/passing_strikes.py ``read_needed``): its expiry, the
get_option_data span and the call and put strikes to quote come from the
thesis; it clears once an accepted run's read settles the name.

``quote_policy`` is ``auto_from_reads``: the host resolves live pricing or
``delayed_ok_with_check`` from this run's option reads, never from a profile
setting or the previous run (runtime/execution_preferences.py).
``delayed_quote_blocks_today`` is a read-side signal
for the operator: the count and newest cycle ids (at most 10) of today's
US-session full candidates (accepted, refused or pending; New York date,
started 09:30-16:00) that staged no instruction and whose
``decision.rationale`` says option quotes were delayed. It is an upper bound
on runs blocked by delayed quotes alone: such a run may also have had other
reasons not to stage.

Each premium_hints row carries ``call_coverage`` (runtime/call_coverage.py).
No row says whether the name's lots are past the Czech 3-year time test:
published daily, that word told how long he had held each name and, by the
day it changed, when each lot was bought (#416 adversarial round 4). The
lot ages stay in the private digest (``ops.operator_digest``).

``book_feed.put_cash_coverage`` (prompts/host-task.md PREMIUM ENGINE) is
the Mac's check that the cash and T-bills of the operator's statement cover
the assignment cash of every short put (``ops.put_cash_coverage``):
``covered`` or ``short`` as recorded for book_feed's statement date, while
book_feed is ``ok``, ``book_stale`` is null and that statement is current
(no US trading day after it up to yesterday in New York); otherwise
``unknown``. A status word only, never an amount or ratio, kept apart from
``book_feed.status``.

Duty ``new_name_slot`` (brain review item 2, runtime/idea_funnel.py) is
protected research on a new name each US trading day, never in the US
session (live quotes there go to rolls and premium review first): the
European morning, 09:00 to 12:00 Europe/Prague, and after the US close,
16:00 to 18:00 New York. NEXT_RUN shows the current window, else the next
one. Its work is a thesis, never a put price (plan item 38 as reframed by
the 2026-10-28 redesign): only an accepted run started in the window whose
thesis_update the Mac recorded for a name that is not held (written, or a
draft adopted; runtime/theses.py, ``scan_candidates.thesis_writes``) makes
it ``done``; after two accepted runs started in that window that did not,
it is ``skipped``
(``skipped_after`` names them; a skipped slot is not a failure) and no
longer offered there (round 4 L31). A roll run or a
queued-roll run (one that did the roll census: roll lines or a roll
create) never counts toward the two. While due it carries at most
three ``suggestions`` (ticker and ``lead_record_id``; ``thesis``, a scan
candidate's thesis status and id, when it has a draft or a version) from
FEEDBACK research_inbox leads no host disposition covers, not held and not
researched in 30 days; fewer means the host screens for its own, and an
empty list carries ``suggestions_empty``: no leads, leads that name only
themes, or ticker leads all used up, and whether the LEAPs scan published
(round 4 L30): ``records``, ``no_work@<time>``, ``no_fresh_leads@<time>``
or ``no_record``. A ticker with a published, adjudicated scan-finalist analyst panel (brain
review item 12) also carries ``panel_record_id`` and ``panel_ruling``.
``idea_funnel`` counts, symbol-free, the last 7 days, decisions first:
ideas advanced, parked and rejected (opportunity events), then as context
discovery lead records received and dispositioned, new names priced and
ideas created. It counts no staged instruction and no skipped slot.

Duty ``thesis_refresh`` (runtime/theses.py ``refresh_duty``, gates DQ11
and DQ13) names the first held name, in ``theses.thesis_needed`` order:
overdue, then a results event on or after 2026-10-29 with no version
since (an open draft before one without), then a coverage-list name with
no current thesis, then an older refresh-due name, then results in the
next 2 trading days. ``symbol``, ``why``, ``by``, ``then``, and when
present ``path``, ``draft_id``, ``sources`` and ``prior_rejection``; no
such name, no duty. Off-hours it is ``due_now`` and the first candidate
after only the duties that need the US session or its eve
(``LIVE_MARKET_DUTIES``: roll_run, session_prep, chain_read), ahead of
the new-name slot and every other due duty; its candidate reason names
the symbol, why, by when, and the draft path when there is one. A
thesis_review or thesis_recheck on another name is ``deferred`` (``after``:
thesis_refresh). In the US regular session it is ``upcoming`` and the
session's candidates are unchanged. On 2026-10-30 the duty named a
pre-window name with no draft, and the runs went to a new-name slot.

``scan_status`` and ``scan_candidates`` (runtime/scan_candidates.py): when
the weekly LEAPs scan last ran in words ("LEAPs scan has not run since
<date>" when it has not run in 8 days or ever), and up to five retained new
names from scans, discovery leads and finalist panels, best current first,
each with a short why (public metrics), its thesis status (none, draft,
adopted or stale, with the id) and the next step. Held names and names the
host rejected since they surfaced are left out. Over the budget the host's
file sheds them (runtime/next_run_diet.py SHED_ORDER), after the Mac's
history and display.

Duty ``calibration_forecasts`` (brain review item 9) comes from FEEDBACK
``forecast_calibration`` (runtime/calibration_forecasts.py) and is appended
after the order is built: an invitation, ``optional`` on each US trading
day and never due or counted against a number, with at most three
suggestions, names this order already puts in front of the host first.

The budget (``MAX_BYTES``, 24,000 since DQ10) is measured on the host's
file, not on this order: ``write_next_run`` writes the whole order to the
Mac's read model (host_input/.read_model/NEXT_RUN.json) and its host file
(runtime/next_run_diet.py ``host_file``) to NEXT_RUN.json, one section per
line. This order is never trimmed. The host's file says static duty text
once, in FEEDBACK next_run_guide, sheds only the Mac's history and display
over the cap (next_run_diet SHED_ORDER) and never a section the host acts
on: on 2026-10-29 the old trim, which halved lists in a fixed order, cut
due_forecasts, open_cards and do_not_revisit. Before
DQ10 the file was indented and capped at 32 KB, and on 2026-10-29 that cap
still cut do_not_revisit in half and left room for one memory packet; the
16 KB cap of 2026-10-30 had cut it to 5 of 20 parked rows. The host view
lists each parked id with what it is parked on instead of its condition
(``parked_count`` is the count): ``"<id> (parked on <words>, until
<date>)"``, the words from ``parked_on``: ``quote`` (a live quote or chain
read can answer it, the only parking a US-session premium run may price
through, prompts/host-task.md PREMIUM ENGINE), ``event`` (a dated or
scheduled event), both, or ``evidence`` (anything else). Ids alone could
not be honoured (quota review 2026-10-28, finding 16); this order keeps
each condition.

``memory_packets`` (brain review item 6, runtime/memory_packets.py) are
per-name joins of what the journal remembers about the names in this work
(candidates, triggers, due forecasts, new-name suggestions, roll queue,
rules_due, premium_hints, risk_flags), each item keyed by its journal record
id, at most 2 KB and five names. ``memory_citations_7d`` counts the last 7
days of full reviews that cited a valid packet id, fabricated ids and
memory-changed actions; its ``id_check`` says whether admission drops
unknown ids yet or only counts them before the 2026-10-31 cutover. Both are added last and only into the headroom left
under ``TARGET_BYTES`` (22,500, next_run_diet): a packet that does not fit
is named in ``omissions``, never at the cost of another section.

``ownership_tags`` (brain review item 13, runtime/ownership_tags.py): when
the Mac's weekly tag list (research_inbox/mac-ownership-tags/) is fresh,
one line per NEXT_RUN name it tags, for example "insider cluster: 3
opportunistic buyers since 2026-10-02". Public filings only, information
for the host, never a duty. Added before the memory packets and only if the
order still fits ``TARGET_BYTES``; it never trims another section.

Duty ``instrument_review`` (brain review item 14,
runtime/instrument_reviews.py) is appended after the calibration duty: one
instrument class a week from the committed rotation, due from Wednesday
00:00 Europe/Prague, done only by an accepted run whose research row
carries ``instrument review <class>: adopt|watch|reject <reason>`` for it.

Two functions do the work:

``build_work_order`` is pure: given already-extracted plain sections (lists
and mappings, never raw journal records or files) and a clock, it returns the
JSON-serialisable work order. It never raises -- a malformed or missing
section is recorded in the returned ``omissions`` list instead. It never
trims: the host's file (runtime/next_run_diet.host_file) sheds only the
Mac's history and display over the cap.

``write_next_run`` is the thin, impure wrapper ``run_host_cycle`` calls
alongside ``write_feedback``: it reads the one thing not already in the
FEEDBACK payload (the host_staging/ directory listing for pending staged
candidates), extracts the rest from the already-computed ``feedback`` dict,
and writes the file.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

from .lessons import CAUSES, OUTCOME_LESSONS_EFFECTIVE_AT, PREVENTABLE
from .opportunity_ledger import OPPORTUNITY_STATES
from .book_events import (
    COVERAGE_STATUSES, COVERAGE_UNKNOWN, EVENT_TYPES, FILL_STATES,
    HINTS_CURRENT, HINTS_OUTDATED, MAX_FILL_OBSERVATIONS, MAX_HINTS_PER_TYPE,
    PREMIUM_HINT_TYPES, REASONS, RECONCILE_STATUSES, RISK_FLAG_TYPES,
    SETTLED_TYPES, canonical_underlying, instruction_epoch,
    safe_instruction_id, settled_note, statement_is_current,
)
from .call_coverage import CALL_COVERAGE_WORDS, UNKNOWN as CALL_UNKNOWN
from .execution_preferences import (
    AUTO_FROM_READS, LEG_READ_RULE, QUOTE_POLICIES, QUOTE_RULE,
)
from .execution_preferences import quote_policy as load_quote_policy
from .reopen_link_cutover import reopen_links_published
from .cutover_activation import revision_active
from .timestamps import effective_as_of, parse_iso_timestamp
from .theses import REFRESH_DUTY_ID
from .us_trading_calendar import is_trading_day, trading_days_after
from .cycle_receipt import CLOUD_EXECUTOR_ORIGINS
from .idea_funnel import (
    FUNNEL_WINDOW_DAYS, NEW_NAME_LOOKBACK, build_idea_funnel, finalist_panels,
    held_symbols, inbox_leads, journal_facts, line_dispositions,
    quoted_tickers, run_facts, slot_suggestions,
)
from .next_run_diet import MAX_BYTES, TARGET_BYTES, host_file  # noqa: F401
from .scan_candidates import (
    dispositions_from_runs, next_run_rows as next_run_scan_rows,
    thesis_by_symbol, thesis_writes, view_inputs as scan_view_inputs,
)

NEXT_RUN_FILENAME = "NEXT_RUN.json"
# DQ10 (#416): the host's file (runtime/next_run_diet.host_file, one
# section per line) stays under MAX_BYTES, 24,000 bytes, and its filler
# under TARGET_BYTES, 22,500; ops/maturity_status.py
# N1_MAX_WORK_ORDER_BYTES mirrors MAX_BYTES.

MAX_PENDING_CANDIDATES = 20
MAX_DUE_FORECASTS = 12
MAX_FIRED_TRIGGERS = 12
MAX_PARKED = 24
MAX_DO_NOT_REVISIT = 24
MAX_CANDIDATES = 3
MAX_OPEN_CARDS = 20
# Desk validation round 3, L20: every instruction not in an end state, from
# FEEDBACK decision_cards.open_instructions (symbols, states, the
# operator's answer about a gone one and, on a premium or roll card, its
# one-sentence payoff; never raw terms).
MAX_OPEN_INSTRUCTIONS = 30
OPEN_INSTRUCTION_FIELDS = (
    "instruction_id", "symbol", "state", "card_id", "first_seen_at",
    "last_evidence_cycle_id", "replaced_by", "lifecycle_state",
    "recommendation_id", "creator", "record", "operator_answer", "payoff",
    "passing_strikes", "volunteered_words", "view_comparison",
)
MAX_BOOK_EVENTS = 10
MAX_ROLL_QUEUE = 20
# The roll_run duty's verdict lines by risk (roll_verdicts.risk_order):
# this many whole, the next ones in short form (NEXT_RUN budget); any past
# those are cut and named in omissions, never silently (round 4).
MAX_MAC_VERDICTS = 6
MAX_MAC_VERDICTS_SHORT = 14
MAX_DELAYED_QUOTE_BLOCKS = 10
# PREMIUM ENGINE session prep: the host_work.next_step cap in host-task.md.
MAX_SESSION_PREP_CHARS = 600
_SESSION_PREP = re.compile(r"\bsession[ \t]+prep[ \t]*:", re.IGNORECASE)
# The line a candidate carries for a duty whose work is in the chat reply:
# only a run whose candidate carries it closes the duty (adversarial round
# 4: any accepted run in the window used to, with no proof of the work).
# Round 5: the line must report the work done ("done" right after the
# colon, not "done later", "done next run" and so on); "not done", a
# future-work line or a host_work.next_step never closes the duty.
_DONE = r"[ \t]*:[ \t]*done\b(?![ \t]*(?:later|next|tomorrow|soon|after|when|once|by|\?))"
DUTY_OUTPUT_MARKERS = {
    "daily_risk_digest": ("Daily risk digest: done", re.compile(
        r"\bdaily[ \t]+risk[ \t]+digest" + _DONE, re.IGNORECASE)),
    "weekly_review": ("Weekly review: done", re.compile(
        r"\bweekly[ \t]+review" + _DONE, re.IGNORECASE)),
    "capital_allocation": ("Capital allocation: done", re.compile(
        r"\bcapital[ \t]+allocation" + _DONE, re.IGNORECASE)),
}
_ROLL_CENSUS_AGENDA = re.compile(r"agenda-roll-census-\d{8}")
# runtime/coordinator_notes.py OUTPUT_PREFIX: a note's answer line (#940).
NOTE_OUTPUT_PREFIX = "note:"

# Operator-approved host-checked rules (brain/rules/, decision_rules.py)
# that NEXT_RUN turns into due work.
SHORT_PUT_CAP_RULE = "rule-short-put-notional-cap"
OVER_CAP_FLAG = "short_put_over_cap"
# A short put the roll run reviews at any expiry (EXPIRING ITM ROLLS).
EARLY_ASSIGNMENT_FLAG = "early_assignment_risk"
ASSIGNMENT_PLAN_RULE = "rule-assignment-plan-deadline"
ASSIGNED_PLAN_HINT = "assigned_stock_plan_due"
CAPACITY_HINT = "covered_call_capacity"
QUARTERLY_REVIEW_RULE = "rule-quarterly-underwater-review"
# assigned_stock_plan_due lives 5 US weekdays (ops/book_hints.py
# REVIEW_SESSIONS); a plan line inside that span covers the assignment.
ASSIGNMENT_PLAN_LOOKBACK = timedelta(days=7)

ROLL_QUEUE_OPTIONS = ("calls", "puts", "options")
ROLL_QUEUE_DISPOSITIONS = (
    "queued", "staged", "no-valid-roll", "blocked", "unknown", "watch",
    "keep", "accept-assignment",
)
# "<SYM> short calls: queued" (EXPIRING ITM ROLLS step 3). ``first`` only
# matters for a share-class ticker written as two tokens ("QJZ B").
_ROLL_LINE = re.compile(
    r"(?<![A-Za-z0-9.\-])"
    r"(?:(?P<first>[A-Za-z0-9][A-Za-z0-9.\-]{0,11})[ \t]+)?"
    r"(?P<last>[A-Za-z0-9][A-Za-z0-9.\-]{0,11})[ \t]+short[ \t]+"
    r"(?P<options>calls?|puts?|options?)[ \t]*:[ \t]*"
    r"(?P<disposition>queued|staged|no[ \t-]valid[ \t-]roll|blocked|unknown"
    r"|watch|keep|accept[ \t-]assignment)"
    r"(?![A-Za-z\-])",
    re.IGNORECASE,
)

# "all option quotes were DELAYED", "delayed option quotes", "the option
# feed is delayed" in one sentence; "not delayed" never counts.
_DELAYED_OPTION_QUOTES = re.compile(
    r"\boptions?\b[^.;\n]{0,60}(?<!\bnot )\bdelayed\b"
    r"|(?<!\bnot )\bdelayed\b[^.;\n]{0,30}\boptions?\b",
    re.IGNORECASE,
)

NY_TZ = ZoneInfo("America/New_York")
PRAGUE_TZ = ZoneInfo("Europe/Prague")

# RUN BUDGET, prompts/host-task.md (operator 2026-10-23; raised 2026-10-26):
# 20 research tool calls per run, one underlying per run, stage by about 20
# minutes in. Copied here, never re-derived or re-thresholded: this module
# must not invent a budget of its own.
RUN_BUDGET: dict[str, Any] = {
    "research_tool_calls": 20,
    "underlyings_per_run": 1,
    "stage_by_minutes": 20,
}

NON_TERMINAL_OPPORTUNITY_STATES = frozenset({
    "new", "screened", "researching", "watch", "actionable",
})
PARKED_TREE_STATUSES = frozenset({"parked", "blocked"})
# RESEARCH_METHOD.md stopping rules: six focused runs on one question means
# it is stuck and should be parked, not offered again.
STUCK_ATTEMPTS = 6
_STATE_RANK = {"actionable": 4, "researching": 3, "screened": 2, "new": 1}

# A loose ISO-8601 date (optionally with a time) anywhere in free text. Only
# a minority of review-trigger conditions are written this precisely ("on
# November 5, 2026" will not match), which is why ``trigger_date`` is
# best-effort and ``fired`` defaults to false when nothing parses.
_ISO_DATE_IN_TEXT = re.compile(
    r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?)?"
)

_STATEMENT_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# A decision card id (runtime/decision_cards.py), e.g.
# card:saved-instruction:XYZ:2026-10-28T14:04:57.775Z.
_CARD_ID = re.compile(r"card:[A-Za-z0-9][A-Za-z0-9:._+-]{0,199}")
NO_BOOK_FEED = {
    "status": "unavailable", "statement_date": None, "reason": "no_feed_yet",
}
# NEXT_RUN-only reason: the journal feed records never carry it.
BOOK_STALE_REASON = "stale"
BOOK_STALE_TRADING_DAYS = 2
BOOK_STALE_SECTIONS = (
    "book_events", "book_reconcile", "fill_observations", "premium_hints",
    "risk_flags", "rules_due",
)
US_SESSION_CLOSE = time(16, 0)
HINTS_OUTDATED_NOTE = (
    " premium_hints and risk_flags are from an older hint definition"
    " (book_hints_definition outdated; the Mac re-derives them): a name"
    " without an early_assignment_risk row may still have one, so check"
    " every in-the-money short put's extrinsic value from IBKR.")

NEW_NAME_SLOT_LABEL = (
    "New-name slot: write or adopt a thesis (thesis_update) for a "
    "non-held name, FEEDBACK scan_candidates first, then suggestions; "
    "never price a "
    "put on it before its thesis is adopted")
# R8 (#416): what a duty asks, moved from prompts/host-task.md ("NEXT_RUN
# labels say the rest"), and where the Mac's parsers read its lines
# (parse_roll_dispositions, session_prep_text, idea_funnel.lead_lines,
# roll_expiry). roll_run and session_prep carry it on every US trading day
# (TRADING_DAY_DETAIL): a queued-roll run sees roll_run done, and a run may
# read a NEXT_RUN generated before the window opened. Others carry it only
# while due_now. No count words (ops/decision_quality DQ10).
# The Mac's roll verdict (runtime/roll_verdicts.py), Mac text: admission
# does not refuse against it until the gated revision
# roll_against_mac_verdict is active (runtime/roll_verdict_gate.py). A
# close is a single-leg put buy, which the approved operator rule
# (brain/rules/) flags unless its decision says why closing is better: the
# Mac's verdict is that reason, on the staging run's own line, so the flag
# never asks a later run to justify or withdraw it.
NO_OUTRIGHT_BUY_BACK_RULE = "rule-short-put-no-outright-buy-back"
MAC_VERDICT_RULE = (
    "Operator 2026-11-01: REVIEW each due in-the-money short option; a "
    "roll is not mandatory. Judge roll, accept assignment and close by "
    "the numbers, stage the best actionable choice, never transmit. "
    "The deleted roll epoch requested in OPERATOR_PREFERENCES comes first "
    "Monday; deletion is not a permanent veto. mac_verdicts compares "
    "roll_alternatives "
    "under the adopted thesis with the name's dividends and the public "
    "margin loan tiers: keep, which accepts assignment, roll and close per "
    "share at the later expiry, the best one's margin over the next; whole "
    "lines first by risk, then short ones, and an option cut from the list "
    "(omissions) needs its own broker reads. Confirm the comparison "
    "with this run's quotes; model strikes are read targets, never orders. "
    "If roll is best, use an improved listed strike at zero or a credit, "
    "at the furthest usable listed expiry, nearer only with the stated "
    "reason until operator_view_comparison is active; then price all "
    "feasible later-expiry strikes and rank by thesis roll margin, not "
    "the strike or expiry preference. Zero or credit remains mandatory. "
    "If close is best, stage a BUY_TO_CLOSE LIMIT (never a "
    "ROLL) at no more than the ask, from regular-session bid/ask as "
    "quote_policy allows " + QUOTE_RULE + ": "
    "decision.instruction names \"<SYM> <expiry> <strike> Put|Call\" "
    "with its conid and underlying_quote {bid, ask} (the stock's live "
    "quote), its position row lists that conid with side short, and "
    "decision.rationale carries the line \"rule "
    f"{NO_OUTRIGHT_BUY_BACK_RULE} <this cycle_id>: <SYM> close is best "
    "per mac_verdicts\" (that rule's exception). If the numbers favour "
    "close or assignment over his wish to roll, the card says "
    "\"differs from his stated preference: <why>\" with the numerical "
    "reason. A close-call label states uncertainty, not a requirement "
    "to wait or to agree with him. Keep best or no valid roll or close: "
    "write keep, accept-assignment, no-valid-roll, blocked or unknown with "
    "the reason, never a share purchase. Cite the current thesis version "
    "in decision.thesis_version_id when present, else no current thesis; "
    "quote the Mac comparison when available and explain the numerical "
    "choice in "
    "decision.rationale. A model strike is a read target, never an order "
    "term: read needed names the buy-back and new-chain target. Use "
    "get_option_parameters for the furthest expiry, get_option_data for "
    "those strikes and get_price_snapshot (bid_ask, top_status, "
    "option_midpoint_iv) on their listed conids and the stock in this run. "
    "Stage the best choice confirmed by these verified quotes, never "
    "wait just for another Mac "
    "pass or a chat answer; his verdict is transmitting or deleting the "
    "saved draft. Admission remains unchanged. "
    "rollCheck receives this run's saved listing, option-derived quote_policy "
    "sixth and this run's account orders seventh. quote_time is the "
    "captured bid/ask read time, never the last-trade time. Check each "
    "DELAYED leg against QUOTE POLICY's spread limit. A no-valid-roll line "
    "explains whether no valid "
    "roll at a credit exists on the checked listed strikes, execution "
    "terms fail quote_policy, or the read/verdict is missing; never "
    "claim a missing read proves no credit. Weigh roll, accept assignment "
    "and close on that line, with the thesis view or no current thesis. "
    + LEG_READ_RULE + ". "
    "At most one new instruction per run; choose a contract for a name; every "
    "other due contract stays queued for later runs. A name with several "
    "due options has one line: "
    "staged or queued while any of them is still to roll or close (a "
    "later line for a name replaces its earlier one); say each other "
    "option's verdict in words. None due: write "
    "\"Roll census: no due short options\" in decision.rationale")
DUE_DETAIL = {
    "risk_followthrough": (
        ": Read host_tools/risk_followthrough.js; never transmit"),
    "stress_close": (
        ": at your own regular-session start, even a cached upcoming duty, "
        "while recommendation.valid_until is current and the target venue "
        "is open, alongside the roll census, re-price next_name's listed puts "
        "on regular-session option quotes as quote_policy allows "
        + QUOTE_RULE + " and current holdings/margin. The "
        "reason_class is a reference model, not today's broker margin. "
        "If the whole-book reduction case still holds, stage one single "
        "BUY_TO_CLOSE LIMIT, never a roll or BUY_TO_OPEN; paste "
        "host_tools/close_check.js, then call "
        "closeCheck(put,positionsRead,savedRead,ordersRead,now,true), using "
        "this run's captureRead holdings/saved list/orders/option bid/ask. "
        "REALTIME uses live pricing; DELAYED uses QUOTE POLICY's spread "
        "limit, conservative BUY price and live-check card line; frozen "
        "or unknown quotes leave the close pending. "
        "It must pass before staging; no chat approval. "
        "Keep the one-instruction/run limit. Set contract_description "
        "\"<SYM> <expiry> <strike> Put\" and its conid; set "
        "decision.instruction.action to BUY_TO_CLOSE. Normalized attention "
        "must include that conid/side short, never quantity. "
        "Follow the roll_run guide's leg-read rule "
        "(this closing conid's price and IV, retained in research tool_calls). "
        "In rationale write "
        "\"stress-close <SYM> <expiry> <strike> Put: keep|deferred <reason>\" "
        "if nothing is staged, or the rule justification "
        "\"rule rule-short-put-no-outright-buy-back <this cycle_id>: "
        "<SYM> close is best per stress_close after live stress review\". "
        "A later saved listing proves a staged close. Never restage one "
        "the operator deleted. Add matching risk-link <id> tags. "
        "No stock funding sale from this duty; "
        "A funding sale needs independent justification on this run's "
        "numbers. Account figures and quantities "
        "stay out of NEXT_RUN and the rationale"),
    "roll_run": (
        ": the census marks each short option due (in or near the money in "
        "its final 21 calendar days; a short call facing an ex-dividend date "
        "with extrinsic value below the dividend; or, at any expiry, an "
        "in-the-money short put with little extrinsic left on a risk_flags "
        "early_assignment_risk name, rolled only for a credit), watch (in "
        "or near the money but further out: "
        "in the daily risk digest, never queued or rolled), not-due or "
        "unknown (missing price or contract terms); rank due items by days "
        "to expiry, then depth in the money, then size. Each underlying's "
        "disposition line, without numbers, goes in decision.rationale as "
        "\"<SYM> short calls|puts|options: queued|staged|no-valid-roll|"
        "blocked|unknown|watch|keep|accept-assignment\"; a staged "
        "roll's rationale_one_line says \"furthest listed expiry\" or "
        "\"nearer than furthest: <reason>\". Never call the book covered "
        "while any item is queued or unknown. " + MAC_VERDICT_RULE),
    "session_prep": (
        ": the held US names worth pricing today, in a paragraph starting "
        "\"Session prep:\" (at most "
        f"{MAX_SESSION_PREP_CHARS} characters) in decision.rationale, or in "
        "host_work.next_step in a focused run"),
    "daily_risk_digest": (
        " in chat, numbers allowed there: cash against the total obligation "
        "if every in-the-money short put were assigned, by expiry month; "
        "margin cushion (excess liquidity) and the effect of a -10% and "
        "-20% market move, stating your method; expiries, earnings and "
        "short calls at ex-dividend early-assignment risk in the next 10 "
        "trading days; the three largest downside-risk contributors; "
        "changes since yesterday; tomorrow's roll queue. Once it is in the "
        "chat reply the candidate gets one status line without numbers, "
        "starting \"Daily risk digest: done\" in decision.rationale "
        "(host_work.result in a focused run); only an accepted run whose "
        "candidate carries it closes the duty, never a next_step or a line "
        "saying it is not done"),
    "weekly_review": (
        ". This week's recommendations against what happened: his IBKR "
        "verdicts, misses, decisions made late or lost, refused runs and "
        "why, theses the results contradicted. Then what should change, "
        "as concrete proposals with their evidence in the chat reply: a "
        "thesis, a rule, an instruction in the brief, a duty or a "
        "research method. Numbers stay in the operator's private chat or "
        "private reports, never in a candidate or NEXT_RUN. Once they are "
        "there the candidate gets one line without numbers, starting "
        "\"Weekly review: done\" in decision.rationale (host_work.result "
        "in a focused run); only an accepted run whose candidate carries "
        "it closes the duty, never a next_step or a line saying it is not "
        "done"),
    # SYSTEM.md's mission (#916): the whole book against its best
    # alternative use, weekly; option rolls and closes are one input.
    "capital_allocation": (
        ": the whole book against its best alternative use (SYSTEM.md). "
        "Weigh the largest positions and correlated groups (name, sector, "
        "country, currency), cash against assignment and margin capacity, "
        "stressed short-put assignment by expiry and currency, drawdown, "
        "and the Czech tax and holding period of any sale; "
        "put_stress_review is a cash-coverage reminder, not a margin "
        "estimate. For each large exposure and the biggest risk, decide "
        "hold, add, trim, replace or hedge against the best alternative, "
        "cash included, after tax, citing its thesis. Stage only what the "
        "rules allow now; else say what must change. Numbers stay in the "
        "private chat or reports. Then one line without numbers, "
        "\"Capital allocation: done\", in decision.rationale "
        "(host_work.result if focused); only an accepted run carrying it "
        "closes the duty"),
    "new_name_slot": (
        ". One line per suggestion you looked at \"lead <lead_record_id> "
        "<SYM>: used|deferred|rejected <reason>\" in decision.rationale "
        "(host_work.focus in a focused run); cite any panel_record_id and "
        "panel_ruling when you decide on the name"),
    # theses.refresh_duty (DQ11): results-driven thesis work goes first
    # off-hours; a version stale only because of results is updated, not
    # rewritten.
    REFRESH_DUTY_ID: (
        ". Off-hours it goes first, after only a due session prep: before "
        "the new-name slot, a thesis_review on another name, research "
        "leads, open opportunities and a carried next_step. The "
        "thesis_update cites the latest results as a dated, sourced "
        "driver. Open this duty's path when set and cite its draft_id: "
        "that draft is the one to adopt or reject. Cite its sources. "
        "prior_rejection, when set, is an earlier draft: do not re-adopt "
        "that earlier draft and do not repeat its mistake; it is not a "
        "reason to skip the open path. No path and a prior_rejection: "
        "write a new thesis and do not re-adopt the rejected draft. "
        "Finish with thesis_update or thesis_decision "
        "(no_thesis_yet, reason, future revisit_at). A rejection alone "
        "leaves the coverage gap; prose records neither outcome. A version stale only because of "
        "results needs a results update, not a rewrite: supersede it, "
        "restate its content (its theses file) with the results driver "
        "added, revisit each scenario's p and price and re-date any kill "
        "or upgrade signal whose date has come. then: the next names, in "
        "order. Never a sell price or strike"),
}


TRADING_DAY_DETAIL = frozenset({"roll_run", "session_prep"})
MAC_VERDICTS_NONE = (
    "no Mac comparison: the private short-option sidecar of the book's current "
    "statement date was not read (another executor, or a stale or missing "
    "feed); verified broker reads must establish the best choice by numbers")
MAC_VERDICTS_NO_DUE = "no due short option in the money in the Flex book"


def _build_roll_verdicts(
    summary: Mapping[str, Any], feed: Mapping[str, Any], now_utc: datetime,
    *, stale: bool, risk_flags: Sequence[Mapping[str, Any]],
    roll_queue: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """The Mac's verdict lines (runtime/roll_verdicts.py) of the options the
    census marks due, current or explicitly dated reference comparisons;
    ``none`` says why there are none. References never establish current
    broker positions or coverage. Names, strikes, expiries and per-share
    values only."""
    from .roll_verdicts import due_rows, risk_order

    block = _as_mapping(summary.get("roll_verdicts"))
    day = _current_statement(summary, feed, now_utc, stale=stale)
    reference = (day is None and block.get("rows")
                 and isinstance(block.get("statement_date"), str)
                 and block.get("statement_date") == feed.get("statement_date")
                 and _STATEMENT_DATE.fullmatch(block["statement_date"])
                 and block["statement_date"] <= now_utc.date().isoformat())
    if reference:
        day = block["statement_date"]
    if day is None or block.get("statement_date") != day:
        reason = MAC_VERDICTS_NONE
        if feed.get("status") != "ok":
            reason = (
                f"no Mac comparison: book feed {feed.get('reason') or 'unavailable'}; "
                "restore the Flex feed; verified broker reads must "
                "establish the best choice by numbers")
        return {"lines": [], "by_symbol": {}, "none": reason}
    early = [row.get("underlying") for row in risk_flags
             if row.get("type") == EARLY_ASSIGNMENT_FLAG]
    rows = [row for row in risk_order(due_rows(
        _as_list(block.get("rows")), early=early,
        queued=[row.get("underlying") for row in roll_queue
                if row.get("disposition") in ("queued", "staged")]),
        early=early) if _text(row.get("line"))]
    if reference:
        note = f"; reference statement {day}; confirm current broker reads"

        def referenced(line: str) -> str:
            if "; dividends:" in line:
                return line.replace("; dividends:", note + "; dividends:", 1)
            if line.endswith("; short form)"):
                return line[:-len("; short form)")] + note + "; short form)"
            return line + note

        rows = [{**row, "line": referenced(_text(row["line"])),
                 "short_line": referenced(
                     _text(row.get("short_line")) or _text(row["line"]))}
                for row in rows]
    by_symbol: dict[str, list[str]] = {}
    for row in rows:
        by_symbol.setdefault(_text(row.get("symbol")), []).append(
            _text(row["line"]))
    whole = rows[:MAX_MAC_VERDICTS]
    short = rows[MAX_MAC_VERDICTS:MAX_MAC_VERDICTS + MAX_MAC_VERDICTS_SHORT]
    cut = rows[MAX_MAC_VERDICTS + MAX_MAC_VERDICTS_SHORT:]
    lines = ([_text(row["line"]) for row in whole]
             + [_text(row.get("short_line")) or _text(row["line"])
                for row in short])

    def names(group: Sequence[Mapping[str, Any]]) -> str:
        return ", ".join(dict.fromkeys(_text(row.get("symbol"))
                                       for row in group))

    from .next_run_diet import VERDICTS_SHORT_LINE, cut_notes, option_heads

    notes = []
    if short:
        notes.append(VERDICTS_SHORT_LINE.format(count=len(short),
                                                names=names(short)))
    notes += cut_notes(option_heads([_text(row["line"]) for row in cut]))
    return {"lines": lines, "by_symbol": by_symbol,
            "none": MAC_VERDICTS_NO_DUE, "omissions": notes}


def _with_due_detail(
    duties: Sequence[Any], now_utc: datetime,
    roll_verdicts: Mapping[str, Any] | None = None,
) -> list[Any]:
    """Each duty's label with what it asks (DUE_DETAIL): roll_run and
    session_prep on any status on a US trading day, the others while
    due_now. The detailed roll_run duty carries ``mac_verdicts``
    (``_build_roll_verdicts``)."""
    trading_day = _is_us_trading_day(now_utc.astimezone(NY_TZ).date())

    def detailed(duty: Mapping[str, Any]) -> bool:
        if duty.get("id") in ("stress_close", "risk_followthrough"):
            return duty.get("status") in ("due_now", "upcoming")
        if duty.get("id") in TRADING_DAY_DETAIL:
            return trading_day
        return duty.get("status") == "due_now"

    def extra(duty: Mapping[str, Any]) -> dict[str, Any]:
        if duty.get("id") != "roll_run" or roll_verdicts is None:
            return {}
        return {"mac_verdicts": list(roll_verdicts.get("lines") or [])
                or [roll_verdicts.get("none") or MAC_VERDICTS_NONE]}

    return [
        {**duty, "label": duty["label"] + DUE_DETAIL[duty["id"]],
         **extra(duty)}
        if isinstance(duty, Mapping) and duty.get("id") in DUE_DETAIL
        and isinstance(duty.get("label"), str) and detailed(duty)
        else duty
        for duty in duties]
NEW_NAME_SLOT_WINDOWS = (
    ("eu_morning", PRAGUE_TZ, 9, 12),
    ("after_close", NY_TZ, 16, 18),
)
# Accepted runs a window may have before the slot is skipped (round 4 L31).
NEW_NAME_SLOT_MAX_RUNS = 2
LEAPS_SCAN_WORKER = "mac-leaps-scan"  # ops/leaps_scan.py WORKER_ID

CANDIDATE_NOTE = (
    "US regular session (09:30-16:00 New York): only, in this order, the "
    "due roll run (with any early_assignment_risk puts, at any expiry), "
    "the next queued roll, the due chain read (read only), then one "
    "premium row per premium_hints name not "
    "yet priced or decided in today's US-session runs (a risk flag is only "
    "a veto check and makes the row calls_only, as does "
    "book_feed.put_cash_coverage not covered); new premium is paused "
    "until a name has a recorded thesis (host-task PREMIUM ENGINE), so "
    "premium rows are facts, not work: price none of them. Other "
    "hours, ranked "
    "by priority: a due session prep, then a due thesis_refresh (a held "
    "name whose results came or are about to: before the new-name slot, "
    "a thesis_review on another name, research leads, open opportunities "
    "and a carried next_step), then due duty > due forecast > outcome "
    "review (one "
    "lesson, added to a full review) > fired trigger > open opportunity "
    "(by lifecycle state, then fewer attempts) > exploration. This is a "
    "suggestion from durable state alone, not a ranking of investment "
    "merit; the host may pick differently and should say why in "
    "decision.rationale (or in "
    "host_work.focus in an off-hours focused run)."
)

# An opportunity candidate's reason ends with it (the host's file shortens
# it, runtime/next_run_diet.py).
OPPORTUNITY_ORDER = (
    "next in the Mac's fixed state and attempt ordering of open "
    "opportunities (lifecycle state, then fewer attempts, then id), not a "
    "judgment of closeness to resolution.")

# docs/LEARNING_LOOP.md review corrections: at most one adverse outcome a
# day goes to the host, two on the Saturday review day (Europe/Prague, as the
# weekly_review duty). Reviews already accepted today use up the budget.
OUTCOME_REVIEWS_PER_DAY = 1
OUTCOME_REVIEWS_SATURDAY = 2


def _as_list(value: Any) -> list[Any]:
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return list(value)
    return []


def _as_mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _aware(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now


_MONTHS = {
    name: index
    for index, names in enumerate((
        ("jan", "january"), ("feb", "february"), ("mar", "march"),
        ("apr", "april"), ("may",), ("jun", "june"), ("jul", "july"),
        ("aug", "august"), ("sep", "sept", "september"),
        ("oct", "october"), ("nov", "november"), ("dec", "december"),
    ), start=1)
    for name in names
}
_MONTH_NAME_DATE = re.compile(
    r"\b(?:(?P<m1>[A-Za-z]{3,9})\.?\s+(?P<d1>\d{1,2}),?\s+(?P<y1>\d{4})"
    r"|(?P<d2>\d{1,2})\s+(?P<m2>[A-Za-z]{3,9})\.?,?\s+(?P<y2>\d{4}))\b"
)


def _parse_month_name_date(text: str) -> datetime | None:
    """First "November 2, 2026" / "2 November 2026" date in free text.

    Conditions are usually written in prose (2026-10-26: every parked
    trigger used month names, so none could ever fire). Without a time the
    trigger counts from 21:00 UTC that day, after the US close, so an
    after-close event is not treated as fired that morning.
    """
    for match in _MONTH_NAME_DATE.finditer(text):
        month = _MONTHS.get((match.group("m1") or match.group("m2")).lower())
        if month is None:
            continue
        try:
            return datetime(
                int(match.group("y1") or match.group("y2")), month,
                int(match.group("d1") or match.group("d2")), 21, 0,
                tzinfo=timezone.utc,
            )
        except ValueError:
            continue
    return None


def _parse_condition_date(text: str) -> datetime | None:
    """Best-effort first ISO or month-name date in free text, or ``None``."""
    match = _ISO_DATE_IN_TEXT.search(text)
    if match is None:
        return _parse_month_name_date(text)
    parsed = parse_iso_timestamp(match.group(0))
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


# ---------------------------------------------------------------------------
# Duties: roll run, session prep, daily risk digest, weekly review
# (RESEARCH_METHOD.md section 4 / prompts/host-task.md EXPIRING ITM ROLLS and
# PREMIUM ENGINE). No holiday calendar
# exists in this codebase by design (never hardcode a market-event table);
# a "trading day" here is Monday-Friday only. The host still confirms the
# session is actually open from live market data before acting (never from
# this file).
# ---------------------------------------------------------------------------

def _is_us_trading_day(day: date) -> bool:
    return day.weekday() < 5


def _duty_window(
    *,
    duty_id: str,
    label: str,
    now_utc: datetime,
    tz: ZoneInfo,
    day_filter,
    start_hour: int,
    end_hour: int | None,
    end_minute: int = 0,
) -> dict[str, Any]:
    """Next ``[start_hour, end_hour:end_minute)`` local window matching
    ``day_filter``.

    ``end_hour`` of ``None`` means "through local midnight" (an open-ended
    daily duty such as the risk digest).
    """
    now_local = now_utc.astimezone(tz)
    today = now_local.date()
    window_start = datetime.combine(today, time(start_hour, 0), tzinfo=tz)
    window_end = (
        datetime.combine(today, time(end_hour, end_minute), tzinfo=tz)
        if end_hour is not None
        else datetime.combine(today + timedelta(days=1), time(0, 0), tzinfo=tz)
    )
    if day_filter(today) and window_start <= now_local < window_end:
        return {
            "id": duty_id, "label": label,
            "due_at": window_start.isoformat(), "status": "due_now",
        }
    # Not currently in the window: today still qualifies only if its window
    # has not started yet; otherwise (already elapsed, or today is not a
    # qualifying day at all) step forward to the next qualifying day.
    candidate = today if day_filter(today) and now_local < window_start else today + timedelta(days=1)
    while not day_filter(candidate):
        candidate += timedelta(days=1)
    due_at = datetime.combine(candidate, time(start_hour, 0), tzinfo=tz)
    return {
        "id": duty_id, "label": label,
        "due_at": due_at.isoformat(), "status": "upcoming",
    }


_CYCLE_START = re.compile(r"^cycle-(\d{8}T\d{6})Z-")


def _cycle_starts(cycle_ids: Sequence[Any]) -> list[tuple[str, datetime]]:
    """UTC start encoded in each accepted cycle id (schedule_context start)."""
    starts = []
    for value in cycle_ids:
        match = _CYCLE_START.match(str(value or ""))
        if match:
            starts.append((str(value), datetime.strptime(
                match.group(1), "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc)))
    return starts


def _mark_done(
    duty: dict[str, Any], now_utc: datetime,
    starts: Sequence[tuple[str, datetime]],
) -> dict[str, Any]:
    """A due duty is done once a qualifying cycle started inside its window:
    a candidate that did that work (the roll census, the session prep, or
    for the daily risk digest and weekly review an accepted one whose line
    DUTY_OUTPUT_MARKERS names reports it done). Otherwise the duty stays
    due for the next run."""
    if duty.get("status") != "due_now":
        return duty
    window_start = parse_iso_timestamp(duty.get("due_at"))
    if window_start is None:
        return duty
    done = [cid for cid, start in starts if window_start <= start <= now_utc]
    if not done:
        return duty
    return {**duty, "status": "done", "done_by": sorted(done)[0]}


def _approved_rule_ids(rules: Any) -> set[str]:
    return {
        _text(_as_mapping(row).get("rule_id"))
        for row in _as_list(_as_mapping(rules).get("approved"))
    } - {""}


def _rule_lines(
    rules: Any, rule_id: str,
) -> list[tuple[str, datetime, str | None]]:
    """FEEDBACK ``rules.rule_lines`` for one rule: the accepted decision's
    cycle id, its start and the canonical symbol the line names (or None)."""
    lines = []
    for raw in _as_list(_as_mapping(
            _as_mapping(rules).get("rule_lines")).get(rule_id)):
        row = _as_mapping(raw)
        for cycle_id, start in _cycle_starts([row.get("cycle_id")]):
            lines.append((cycle_id, start,
                          canonical_underlying(row.get("underlying"))))
    return lines


def _quarter_start(day: date) -> date:
    """First US trading day of ``day``'s calendar quarter."""
    first = date(day.year, 3 * ((day.month - 1) // 3) + 1, 1)
    while not is_trading_day(first):
        first += timedelta(days=1)
    return first


def _quarterly_review_duty(
    now_utc: datetime, rules: Any,
) -> dict[str, Any] | None:
    """rule-quarterly-underwater-review as a duty while the rule is
    approved: due from the first US trading day of the calendar quarter
    (00:00 New York) until an accepted decision started in the quarter
    carries its rule line."""
    if QUARTERLY_REVIEW_RULE not in _approved_rule_ids(rules):
        return None
    today = now_utc.astimezone(NY_TZ).date()
    start_day = _quarter_start(today)
    duty = {
        "id": "quarterly_underwater_review",
        "label": (
            "Quarterly review of positions held over 90 days below cost "
            f"basis ({QUARTERLY_REVIEW_RULE})"),
        "due_at": datetime.combine(
            start_day, time(0, 0), tzinfo=NY_TZ).isoformat(),
        "status": "due_now" if today >= start_day else "upcoming",
    }
    return _mark_done(duty, now_utc, [
        (cycle_id, start)
        for cycle_id, start, _ in _rule_lines(rules, QUARTERLY_REVIEW_RULE)])


def _build_duties(
    now_utc: datetime, recent_cycle_ids: Sequence[Any] = (),
    staged_today: Sequence[Any] = (),
    recent_decisions: Sequence[Any] = (),
    rules: Any = None,
    notes: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    roll = _duty_window(
        duty_id="roll_run",
        label="Expiring in-the-money short options roll (whole book)",
        now_utc=now_utc, tz=NY_TZ, day_filter=_is_us_trading_day,
        # The first run starting 10:00-14:59 New York does the roll; a
        # one-hour window was missed whenever the only slot in it started late.
        start_hour=10, end_hour=15,
    )
    session_prep = _duty_window(
        duty_id="session_prep",
        # R8 (#416): what it asks is DUE_DETAIL, without the count words
        # "up to three" (ops/decision_quality DQ10).
        label="Prepare today's US session",
        now_utc=now_utc, tz=NY_TZ, day_filter=_is_us_trading_day,
        # PREMIUM ENGINE: the pre-open runs ready the first US-session runs
        # to price at once; naming no name is a complete prep. On
        # 2026-10-27 no pre-open run did it because nothing in NEXT_RUN
        # named the duty.
        start_hour=8, end_hour=9, end_minute=30,
    )
    risk_digest = _duty_window(
        duty_id="daily_risk_digest",
        label="Daily risk digest",
        now_utc=now_utc, tz=NY_TZ, day_filter=_is_us_trading_day,
        start_hour=16, end_hour=None,
    )
    weekly_review = _duty_window(
        duty_id="weekly_review",
        label=("Weekly review of what the system got right or wrong and "
               "what should change in its instructions; proposals go in "
               "the chat reply"),
        # Sunday (#916): on Saturday 2026-11-14 every IBKR read failed.
        now_utc=now_utc, tz=PRAGUE_TZ, day_filter=lambda d: d.weekday() == 6,
        start_hour=0, end_hour=None,
    )
    capital_allocation = _duty_window(
        duty_id="capital_allocation",
        label=("Weekly capital allocation: the whole book against its best "
               "alternative use"),
        now_utc=now_utc, tz=PRAGUE_TZ, day_filter=lambda d: d.weekday() == 6,
        start_hour=9, end_hour=None,
    )
    starts = _cycle_starts(recent_cycle_ids)
    staged = _staged_rows(staged_today)
    # Only a full candidate that did the census closes the roll run, even
    # when admission refused it (2026-10-27: QWK 102 and QQY 103 were
    # refused, so every later US run redid the census). Any other accepted
    # run in the window used to close it, so a premium run that read a
    # NEXT_RUN generated before 10:00 could lose the day's roll (round 2 L10).
    roll_starts = [
        (row["cycle_id"], row["started_at"])
        for row in staged if not row["focused"] and row["roll_census"]
    ] + _cycle_starts([
        _as_mapping(row).get("cycle_id") for row in _as_list(recent_decisions)
        if _as_mapping(row).get("focused") is False
        and parse_roll_dispositions(_as_mapping(row).get("rationale"))])
    prep_starts = [
        (row["cycle_id"], row["started_at"])
        for row in staged if row["session_prep"]]

    def output_starts(duty_id: str) -> list[tuple[str, datetime]]:
        """Accepted candidates (today's staged, recent inputs) whose
        DUTY_OUTPUT_MARKERS line reports the duty done; a refused run's
        line proves nothing was recorded (round 5)."""
        return [
            (row["cycle_id"], row["started_at"])
            for row in staged if row["admission"] == "accepted"
            and duty_id in row["duty_outputs"]
        ] + _cycle_starts([
            _as_mapping(row).get("cycle_id")
            for row in _as_list(recent_decisions)
            if duty_id in _as_list(_as_mapping(row).get("duty_outputs"))])

    duties = [
        _mark_done(roll, now_utc, roll_starts),
        _mark_done(session_prep, now_utc, prep_starts),
        *(_mark_done(duty, now_utc, output_starts(duty["id"]))
          for duty in (risk_digest, weekly_review, capital_allocation)),
    ]
    from .coordinator_notes import duty as note_duty

    for note in notes:
        row = note_duty(note, now_utc)
        if row is not None:
            duties.append(_mark_done(row, now_utc, output_starts(
                f"{NOTE_OUTPUT_PREFIX}{note['id']}")))
    quarterly = _quarterly_review_duty(now_utc, rules)
    return duties + ([quarterly] if quarterly else [])


# ---------------------------------------------------------------------------
# Due forecasts
# ---------------------------------------------------------------------------

def _build_due_forecasts(
    forecast_items: Sequence[Any], now_utc: datetime,
) -> list[dict[str, Any]]:
    """FEEDBACK forecast_ledger items the host measures now
    (forecasts.forecast_due: the Mac scores sec_xbrl forecasts itself, and
    a closed window can no longer be measured). The ledger always shows
    every due item, so none is cut by its item limit."""
    from .forecasts import forecast_due

    due: list[tuple[datetime, dict[str, Any]]] = []
    for raw in forecast_items:
        item = _as_mapping(raw)
        if not forecast_due(item, now_utc):
            continue
        target_at = parse_iso_timestamp(item.get("target_at"))
        if target_at.tzinfo is None:
            target_at = target_at.replace(tzinfo=timezone.utc)
        metric = _as_mapping(item.get("metric"))
        due.append((target_at, {
            "forecast_id": item.get("forecast_id"),
            "opportunity_id": item.get("opportunity_id"),
            "metric_name": metric.get("name"),
            "source": metric.get("source"),
            "target_at": item.get("target_at"),
            "observation_deadline": item.get("observation_deadline"),
        }))
    due.sort(key=lambda row: row[0])
    return [row for _, row in due[:MAX_DUE_FORECASTS]]


def _build_unresolvable_forecasts(
    forecast_items: Sequence[Any], now_utc: datetime,
) -> list[str]:
    """"<forecast_id> (<reason>)" for each ledger item whose frozen source
    cannot resolve it (runtime/forecast_sources.py): never due, never
    scored, said once here instead of in due_forecasts."""
    from .forecast_sources import unresolvable_line

    lines = (unresolvable_line(_as_mapping(raw), now_utc)
             for raw in forecast_items)
    return [line for line in lines if line][:MAX_DUE_FORECASTS]


# ---------------------------------------------------------------------------
# Review triggers (opportunity ledger, active) + parked/blocked TREE nodes
# ---------------------------------------------------------------------------

def _trigger_rows_from_opportunities(
    opportunity_items: Sequence[Any],
    reopen_links: bool = False,
) -> list[dict[str, Any]]:
    rows = []
    for raw in opportunity_items:
        item = _as_mapping(raw)
        opportunity_id = item.get("opportunity_id")
        # runtime/reopen_link_cutover.py: the id a host reworking this item
        # copies into reopens_event_id (the opportunity's latest event). Kept
        # on fired rows only, see _build_trigger_sections.
        link = (
            {"reopens_event_id": item["last_record_id"]}
            if reopen_links and _text(item.get("last_record_id")) else {}
        )
        research_state = _as_mapping(item.get("research_state"))
        armed_by = _as_mapping(item.get("review_trigger_armed_by"))
        for raw_trigger in _as_list(research_state.get("review_triggers")):
            trigger = _as_mapping(raw_trigger)
            if _text(trigger.get("status")) != "active":
                continue
            condition = _text(trigger.get("condition"))
            trigger_date = _parse_condition_date(condition)
            # N12: the run that parked the item on this trigger wrote its
            # event playbook (prompts/host-task.md); the event run consumes
            # it. Kept on fired rows only, like reopens_event_id.
            playbook = _text(armed_by.get(_text(trigger.get("id"))))
            rows.append({
                "source": "opportunity_review_trigger",
                "id": trigger.get("id") or opportunity_id,
                "opportunity_id": opportunity_id,
                **link,
                **({"playbook_cycle_id": playbook} if playbook else {}),
                "condition": condition,
                "trigger_date": (
                    trigger_date.isoformat() if trigger_date else None
                ),
                "fired": trigger_date is not None,
                "_sort_date": trigger_date,
            })
    return rows


def _trigger_rows_from_tree(tree_nodes: Sequence[Any]) -> list[dict[str, Any]]:
    rows = []
    for raw in tree_nodes:
        node = _as_mapping(raw)
        status = _text(node.get("status"))
        if status not in PARKED_TREE_STATUSES:
            continue
        latest = _text(node.get("latest"))
        # TREE records carry the revisit condition in a ``trigger=`` field
        # per RESEARCH_METHOD.md section 7; fall back to the whole text when
        # that convention was not followed.
        trigger_match = re.search(r"trigger=([^;]*)", latest)
        condition = trigger_match.group(1).strip() if trigger_match else latest
        trigger_date = _parse_condition_date(condition)
        rows.append({
            "source": "tree_node",
            "id": node.get("path"),
            "path": node.get("path"),
            "condition": condition,
            "trigger_date": (
                trigger_date.isoformat() if trigger_date else None
            ),
            "fired": trigger_date is not None,
            "_sort_date": trigger_date,
        })
    return rows


def _build_trigger_sections(
    opportunity_items: Sequence[Any],
    tree_nodes: Sequence[Any],
    now_utc: datetime,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    rows = (
        _trigger_rows_from_opportunities(
            opportunity_items, reopen_links_published(now_utc),
        )
        + _trigger_rows_from_tree(tree_nodes)
    )
    for row in rows:
        sort_date = row.pop("_sort_date")
        row["fired"] = bool(sort_date is not None and sort_date <= now_utc)
        if not row["fired"]:
            # NEXT_RUN runs close to MAX_BYTES; a parked item's link id is in
            # the FEEDBACK template legend (reopens_event_ids) instead, and
            # its playbook in FEEDBACK opportunity_ledger
            # review_trigger_armed_by.
            row.pop("reopens_event_id", None)
            row.pop("playbook_cycle_id", None)

    def _sort_key(row: Mapping[str, Any]) -> tuple[int, float, str]:
        parsed = parse_iso_timestamp(row.get("trigger_date"))
        # Fired items: most-overdue (oldest trigger_date) first. Un-fired
        # items without a parseable date sort last within their group.
        epoch = parsed.timestamp() if parsed is not None else float("inf")
        return (0 if row["fired"] else 1, epoch, str(row.get("id") or ""))

    fired = sorted(
        (row for row in rows if row["fired"]), key=_sort_key,
    )[:MAX_FIRED_TRIGGERS]
    parked = sorted(
        (row for row in rows if not row["fired"]), key=_sort_key,
    )[:MAX_PARKED]
    do_not_revisit = [dict(row) for row in parked][:MAX_DO_NOT_REVISIT]
    return fired, parked, do_not_revisit


# ---------------------------------------------------------------------------
# Continuation
# ---------------------------------------------------------------------------

def _build_continuation(
    host_work_latest: Mapping[str, Any],
    last_decision: Mapping[str, Any] | None,
) -> dict[str, Any]:
    latest = _as_mapping(
        _as_mapping(host_work_latest).get("latest")
    )
    decision = _as_mapping(last_decision)
    work_cycle = _text(latest.get("cycle_id"))
    decision_cycle = _text(decision.get("cycle_id"))
    if work_cycle and decision_cycle and work_cycle < decision_cycle:
        # The latest focused run is older than the latest cycle; its
        # next_step was already acted on (2026-10-26: it kept saying "move
        # to a full review" a day later).
        return {
            "focus": None,
            "next_step": None,
            "stale_focused_work_cycle": work_cycle,
            "last_cycle_id": decision_cycle,
            "last_decision_status": decision.get("status") or None,
            "last_decision_rationale": decision.get("rationale") or None,
        }
    return {
        "focus": latest.get("focus") or None,
        "next_step": latest.get("next_step") or None,
        "last_decision_status": decision.get("status") or None,
        "last_decision_rationale": decision.get("rationale") or None,
    }


# ---------------------------------------------------------------------------
# Roll queue (prompts/host-task.md EXPIRING ITM ROLLS step 3)
# ---------------------------------------------------------------------------

def _roll_underlying(first: str | None, last: str) -> str | None:
    """The ticker before "short": the last token, or "QJZ B" when the last
    token is a single upper-case class letter after an upper-case ticker.
    Canonical ticker shape with at least one letter (a contract count such
    as "5 short puts" never becomes a row)."""
    candidates = [last]
    if (first and len(last) == 1 and last.isupper() and first.isupper()):
        candidates.insert(0, f"{first} {last}")
    for text in candidates:
        symbol = canonical_underlying(text)
        if symbol and re.search(r"[A-Z]", symbol):
            return symbol
    return None


def parse_roll_dispositions(rationale: Any) -> list[dict[str, str]]:
    """``<SYM> short calls|puts|options: <disposition>`` rows from a
    decision rationale, case-insensitive, in order of first mention (a later
    line for the same underlying and kind updates its disposition), at most
    MAX_ROLL_QUEUE. Only the ticker and the two words cross."""
    if not isinstance(rationale, str):
        return []
    rows: dict[tuple[str, str], str] = {}
    for match in _ROLL_LINE.finditer(rationale):
        underlying = _roll_underlying(match.group("first"), match.group("last"))
        if underlying is None:
            continue
        options = match.group("options").lower()
        options = options if options.endswith("s") else options + "s"
        disposition = re.sub(
            r"[ \t-]+", "-", match.group("disposition").lower())
        key = (underlying, options)
        if key in rows or len(rows) < MAX_ROLL_QUEUE:
            rows[key] = disposition
    return [
        {"underlying": underlying, "options": options,
         "disposition": disposition}
        for (underlying, options), disposition in rows.items()
    ]


def _build_roll_queue(
    recent_decisions: Sequence[Any], now_utc: datetime,
) -> list[dict[str, str]]:
    """Dispositions of today's (New York trading date) newest accepted full
    review; focused runs and other days never count."""
    today = now_utc.astimezone(NY_TZ).date()
    if not is_trading_day(today):
        return []
    newest: tuple[datetime, str, Mapping[str, Any]] | None = None
    for row in _as_list(recent_decisions):
        row = _as_mapping(row)
        decided = parse_iso_timestamp(row.get("decided_at"))
        cycle_id = _text(row.get("cycle_id"))
        if row.get("focused") is not False or decided is None or not cycle_id:
            continue
        if decided.tzinfo is None:
            decided = decided.replace(tzinfo=timezone.utc)
        if decided.astimezone(NY_TZ).date() != today:
            continue
        if newest is None or (decided, cycle_id) > newest[:2]:
            newest = (decided, cycle_id, row)
    if newest is None:
        return []
    return [
        dict(row, source_cycle_id=newest[1])
        for row in parse_roll_dispositions(newest[2].get("rationale"))
    ]


def roll_queue_decisions(
    accepted_inputs: Sequence[Any],
) -> list[dict[str, Any]]:
    """The few fields of each accepted input the roll queue needs, with the
    FULL decision rationale (FEEDBACK keeps only 160 characters)."""
    rows = []
    for data in _as_list(accepted_inputs):
        if not isinstance(data, Mapping):
            continue
        decision = _as_mapping(data.get("decision"))
        rows.append({
            "cycle_id": data.get("cycle_id"),
            "decided_at": effective_as_of(data),
            "focused": data.get("host_work") is not None,
            "rationale": decision.get("rationale"),
            "duty_outputs": duty_outputs(data),
        })
    return rows


# ---------------------------------------------------------------------------
# Today's staged candidates, accepted, refused or pending (roll state and
# US-session premium names must survive a refused run)
# ---------------------------------------------------------------------------

STAGED_ADMISSIONS = ("accepted", "refused", "pending")


def _instruction_id(value: Any) -> str | None:
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value)
    return safe_instruction_id(value)


def verified_creates(activity: Any) -> list[dict[str, Any]]:
    """Creates in ``order_instruction_activity`` whose instruction id a
    LATER get in the same candidate lists: the IBKR create is real. Each
    row is the id and the symbol that get reported (or None)."""
    rows = [_as_mapping(row) for row in _as_list(activity)]
    found: list[dict[str, Any]] = []
    for index, row in enumerate(rows):
        if _text(row.get("operation")).lower() != "create":
            continue
        instruction_id = (
            _instruction_id(row.get("instruction_id"))
            or _instruction_id(_as_mapping(row.get("result")).get("id")))
        if instruction_id is None or any(
                hit["instruction_id"] == instruction_id for hit in found):
            continue
        for later in rows[index + 1:]:
            if _text(later.get("operation")).lower() != "get":
                continue
            listed = next((
                _as_mapping(item) for item in _as_list(
                    _as_mapping(later.get("result")).get("instructions"))
                if _instruction_id(_as_mapping(item).get("id"))
                == instruction_id), None)
            if listed is not None:
                found.append({
                    "instruction_id": instruction_id,
                    "symbol": canonical_underlying(listed.get("symbol")),
                    # IBKR lists a combo (a roll) as "0;;;<leg>,<leg>".
                    "combo": str(listed.get("contract_id_ex") or "")
                    .startswith("0;;;"),
                })
                break
    return found


# A revisit result that says the run learned something (Part B B3).
_INFORMATIVE_REVISIT = frozenset({"partially_resolved", "resolved"})


def _worked_opportunity_instruments(
    data: Mapping[str, Any], selected_opportunities: set[str],
) -> list[Any]:
    """identity.instrument of the opportunity_updates rows this run worked
    on: a new idea or a legal state change, a revisit whose result resolved
    research, or the selected agenda candidate's opportunity. A template
    row copied unchanged (Part B B3 "start from the template rows") is no
    evidence the name was priced or decided (round 2 L9)."""
    found = []
    for raw in _as_list(data.get("opportunity_updates")):
        row = _as_mapping(raw)
        to_state = row.get("to_state")
        if ((to_state in OPPORTUNITY_STATES
             and row.get("from_state") != to_state)
                or _text(_as_mapping(row.get("revisit")).get("result"))
                in _INFORMATIVE_REVISIT
                or _text(row.get("opportunity_id")) in selected_opportunities):
            found.append(_as_mapping(row.get("identity")).get("instrument"))
    return found


def _did_roll_census(
    data: Mapping[str, Any], creates: Sequence[Mapping[str, Any]],
) -> bool:
    """The candidate did the roll run's census: it selected the
    agenda-roll-census-<YYYYMMDD> candidate, wrote roll disposition lines
    or staged a roll that a later get lists (round 2 L10)."""
    decision = _as_mapping(data.get("decision"))
    if any(
        _as_mapping(row).get("selected") is True
        and _ROLL_CENSUS_AGENDA.fullmatch(
            _text(_as_mapping(row).get("candidate_id")))
        for row in _as_list(
            _as_mapping(data.get("research_agenda")).get("candidates"))
    ) or parse_roll_dispositions(decision.get("rationale")):
        return True
    roll = _text(_as_mapping(decision.get("instruction")).get("action"))
    return bool(creates) and (
        roll.upper() == "ROLL" or any(hit.get("combo") for hit in creates))


def session_prep_text(data: Mapping[str, Any]) -> str | None:
    """PREMIUM ENGINE session prep: from the "Session prep:" marker in
    host_work.next_step, else decision.rationale, to the next blank line,
    at most MAX_SESSION_PREP_CHARS. FEEDBACK keeps only 160 characters of
    a rationale and a focused next_step goes stale after the next cycle
    (round 2 L16), so NEXT_RUN carries this instead."""
    for value in (
        _as_mapping(data.get("host_work")).get("next_step"),
        _as_mapping(data.get("decision")).get("rationale"),
    ):
        match = _SESSION_PREP.search(value) if isinstance(value, str) else None
        if match is not None:
            text = re.split(r"\n[ \t]*\n", value[match.start():], maxsplit=1)[0]
            return text.strip()[:MAX_SESSION_PREP_CHARS]
    return None


def duty_outputs(data: Mapping[str, Any]) -> list[str]:
    """The DUTY_OUTPUT_MARKERS duties whose done line the candidate carries
    in decision.rationale or host_work.result (a next_step is future work,
    never proof)."""
    host_work = _as_mapping(data.get("host_work"))
    texts = [value for value in (
        _as_mapping(data.get("decision")).get("rationale"),
        host_work.get("result"))
        if isinstance(value, str)]
    from .coordinator_notes import answered

    return [duty_id for duty_id, (_line, pattern)
            in DUTY_OUTPUT_MARKERS.items()
            if any(pattern.search(text) for text in texts)] + answered(texts)


def staged_candidate_summary(
    data: Mapping[str, Any], admission: str,
) -> dict[str, Any]:
    """The few fields of one staged candidate the work order needs: full
    rationale (roll dispositions), verified creates, whether it did the
    roll census (roll run done) or wrote today's session prep, the
    underlyings it worked on (``subjects``), those its decision named
    (``decided``: the decision.instruction symbol, a verified create, an
    opportunity it worked), the ticker-shaped words of its IBKR quote and
    chain reads (``priced``, runtime/idea_funnel.quoted_tickers; premium
    names already evaluated today come from ``subjects`` and ``priced``)
    and whether it staged nothing while citing delayed option quotes."""
    decision = _as_mapping(data.get("decision"))
    creates = verified_creates(data.get("order_instruction_activity"))
    from .stress_close import candidate_outcomes

    stress_outcomes = candidate_outcomes(data)
    rationale = decision.get("rationale")
    selected = [
        _as_mapping(row)
        for row in _as_list(_as_mapping(data.get("research_agenda"))
                            .get("candidates"))
        if _as_mapping(row).get("selected") is True]
    worked = _worked_opportunity_instruments(data, {
        _text(row.get("opportunity_id")) for row in selected} - {""})
    decided = [
        _as_mapping(decision.get("instruction")).get("symbol"),
        *(row["symbol"] for row in creates),
        *worked,
    ]

    def unique(values: Sequence[Any]) -> list[str]:
        found: list[str] = []
        for value in values:
            symbol = canonical_underlying(value)
            if symbol and symbol not in found:
                found.append(symbol)
        return found

    names = unique([*decided[:1], *(row["symbol"] for row in creates),
                    *(row.get("instrument") for row in selected), *worked])
    return {
        "cycle_id": data.get("cycle_id"),
        "admission": admission,
        "focused": data.get("host_work") is not None,
        "rationale": rationale,
        "verified_creates": creates,
        **({"stress_close_outcomes": stress_outcomes} if stress_outcomes else {}),
        "roll_census": _did_roll_census(data, creates),
        "session_prep": session_prep_text(data),
        "duty_outputs": duty_outputs(data),
        "subjects": names,
        "decided": unique(decided),
        "priced": quoted_tickers(data),
        "delayed_option_quotes": (
            # Staged nothing; a named decision.instruction alone (PREMIUM
            # ENGINE) is not a staging.
            not creates
            and not str(decision.get("ibkr_instruction_id") or "").strip()
            and isinstance(rationale, str)
            and _DELAYED_OPTION_QUOTES.search(rationale) is not None),
    }


def _staged_rows(staged_today: Sequence[Any]) -> list[dict[str, Any]]:
    """Valid rows with their UTC start (from the cycle id), one per cycle
    id (accepted over refused over pending), oldest first."""
    best: dict[str, dict[str, Any]] = {}
    from .stress_close import valid_outcome
    for raw in _as_list(staged_today):
        row = _as_mapping(raw)
        starts = _cycle_starts([row.get("cycle_id")])
        admission = row.get("admission")
        if not starts or admission not in STAGED_ADMISSIONS:
            continue
        cycle_id, started_at = starts[0]
        clean = {
            "cycle_id": cycle_id, "started_at": started_at,
            "admission": admission, "focused": row.get("focused") is not False,
            "rationale": row.get("rationale"),
            "verified_creates": [
                _as_mapping(hit) for hit in _as_list(row.get("verified_creates"))
                if _instruction_id(_as_mapping(hit).get("instruction_id"))],
            **({"stress_close_outcomes": [
                dict(hit) for hit in _as_list(row.get("stress_close_outcomes"))
                if valid_outcome(hit)]} if row.get("stress_close_outcomes") else {}),
            "roll_census": row.get("roll_census") is True,
            "session_prep": (
                row["session_prep"][:MAX_SESSION_PREP_CHARS]
                if isinstance(row.get("session_prep"), str)
                and row["session_prep"].strip() else None),
            "duty_outputs": [
                duty_id for duty_id in _as_list(row.get("duty_outputs"))
                if duty_id in DUTY_OUTPUT_MARKERS
                or str(duty_id).startswith(NOTE_OUTPUT_PREFIX)],
            **{key: [
                symbol for symbol in (
                    canonical_underlying(value)
                    for value in _as_list(row.get(key)))
                if symbol] for key in ("subjects", "priced")},
            "delayed_option_quotes": row.get("delayed_option_quotes") is True,
        }
        kept = best.get(cycle_id)
        if kept is None or (STAGED_ADMISSIONS.index(admission)
                            < STAGED_ADMISSIONS.index(kept["admission"])):
            best[cycle_id] = clean
    return sorted(best.values(), key=lambda row: row["cycle_id"])


def _ny_today_rows(
    staged_today: Sequence[Any], now_utc: datetime,
) -> list[dict[str, Any]]:
    today = now_utc.astimezone(NY_TZ).date()
    return [
        row for row in _staged_rows(staged_today)
        if row["started_at"] <= now_utc
        and row["started_at"].astimezone(NY_TZ).date() == today
    ]


def _build_staged_roll_queue(
    staged_today: Sequence[Any], now_utc: datetime,
) -> list[dict[str, str]]:
    """Dispositions of today's newest full candidate that carries roll
    lines, accepted, refused or still pending (New York trading date)."""
    if not is_trading_day(now_utc.astimezone(NY_TZ).date()):
        return []
    for row in reversed(_ny_today_rows(staged_today, now_utc)):
        if row["focused"]:
            continue
        parsed = parse_roll_dispositions(row["rationale"])
        if parsed:
            return [dict(item, source_cycle_id=row["cycle_id"])
                    for item in parsed]
    return []


def in_us_session(now_utc: datetime) -> bool:
    """09:30-16:00 New York on a US trading day (PREMIUM ENGINE)."""
    local = now_utc.astimezone(NY_TZ)
    return (is_trading_day(local.date())
            and time(9, 30) <= local.time() < time(16, 0))


def _session_open(now_utc: datetime) -> datetime:
    """09:30 New York of this US session, else of the next one."""
    local = now_utc.astimezone(NY_TZ)
    day = local.date()
    if not (is_trading_day(day) and local.time() < time(16, 0)):
        day += timedelta(days=1)
        while not is_trading_day(day):
            day += timedelta(days=1)
    return datetime.combine(day, time(9, 30), tzinfo=NY_TZ)


CHAIN_READ_DUTY_ID = "chain_read"
# How a due chain read quotes (runtime/next_run_diet.py says it once in
# FEEDBACK next_run_guide and points to it).
CHAIN_READ_STEPS = (
    ", then get_price_snapshot (bid_ask, last, top_status, "
    "option_midpoint_iv, option_greeks) on the stock and on the "
    "listed strike nearest each of calls and puts, each strike once; "
    "record every IBKR call with capture_origin "
    "direct_connector_response and its exact response (host "
    "summaries are dropped at admission). Delayed quotes are "
    "labelled; never stage from it")
CONCENTRATION_FLAG = "concentration"
# Duties that need the US session or its eve (live quotes, the session's
# prep): they keep their slots ahead of a due thesis_refresh.
LIVE_MARKET_DUTIES = ("roll_run", "session_prep", CHAIN_READ_DUTY_ID)


def _strikes_text(values: Any) -> str:
    return ", ".join(f"{number:g}" for number in (
        _as_float(value) for value in _as_list(values)) if number is not None)


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


# IBKR's delayed option quotes run about 15 minutes behind: a read in the
# first minutes of the session shows the pre-open state (2026-10-30,
# cycle-20261030T133506Z-qzxxchain4 at 09:37 New York: close-only last,
# invalid IV, empty Greeks). While they are delayed, a US option read is
# due this long after the open.
DELAYED_OPTION_READ_AFTER_OPEN = timedelta(minutes=20)
_SNAPSHOT_ACTIONS = frozenset({"get_price_snapshot"})


def _snapshot_body(result: Any) -> Mapping[str, Any]:
    if isinstance(result, Mapping) and isinstance(result.get("text"), str):
        try:
            result = json.loads(result["text"])
        except ValueError:
            return {}
    return _as_mapping(result)


def option_quotes_delayed(accepted_inputs: Sequence[Any]) -> bool:
    """Whether IBKR's option quotes reach the host delayed: the newest
    accepted input that quoted an option (a get_price_snapshot of a
    contract its own get_option_data listed) reported no REALTIME
    top-status for any of them. False without such a read, and as soon as
    one option quote is REALTIME (an OPRA subscription, for instance)."""
    from .tool_artifacts import iter_tool_calls

    for data in reversed(_as_list(accepted_inputs)):
        if not isinstance(data, Mapping):
            continue
        calls = [_as_mapping(item.get("call"))
                 for item in iter_tool_calls(data)]
        options: set[str] = set()
        for call in calls:
            request = _as_mapping(call.get("call"))
            if request.get("action") != "get_option_data":
                continue
            for row in map(_as_mapping, _as_list(_snapshot_body(
                    call.get("result")).get("contracts"))):
                options.update(
                    str(row[key]) for key in ("call_contract_id",
                                              "put_contract_id")
                    if row.get(key) is not None)
        statuses = [
            _text(_as_mapping(_snapshot_body(call.get("result")).get(
                "top-status")).get("status")).upper()
            for call in calls
            if _as_mapping(call.get("call")).get("action") in _SNAPSHOT_ACTIONS
            and str(_as_mapping(_as_mapping(call.get("call")).get(
                "arguments")).get("contract_id")) in options]
        statuses = [status for status in statuses if status]
        if statuses:
            return "REALTIME" not in statuses
    return False


def chain_read_duty(
    theses: Mapping[str, Any] | None, *, held: Sequence[str] | set[str],
    premium_hints: Sequence[Any], risk_flags: Sequence[Any],
    now_utc: datetime, option_quotes_delayed: bool = False,
) -> dict[str, Any] | None:
    """The US-session ``chain_read`` duty (gate DQ4): one name with a
    current thesis and a short option or held stock (``held``, or a
    premium_hints or risk_flags row) whose passing-strikes block asks for
    a read (runtime/passing_strikes.py ``read_needed``: no chain read since
    the thesis, or the strikes read leave where the thesis value changes
    sign open). The label asks for the connector's exact responses: on
    2026-10-29 a read recorded as host summaries
    (cycle-20261029T190657Z-qzxxchain3) was dropped at admission
    (tool_provenance_invalid) and gave the Mac no prices. The largest
    exposure the hints show goes first: a
    concentration flag, then the number of hint and flag rows naming it,
    then the symbol. ``due_now`` in the US regular session, else
    ``upcoming`` at the next one; while ``option_quotes_delayed``, not
    before DELAYED_OPTION_READ_AFTER_OPEN after the open. The strikes are
    the Mac's, from the thesis bands, clamped to the strikes a read at that
    expiry lists (``clamped`` in the block says so); the label never counts
    anything (DQ10). The duty clears when an accepted run's read settles
    the name."""
    from .passing_strikes import NEED

    theses = _as_mapping(theses)
    current = {_text(row.get("symbol")) for row in map(
        _as_mapping, _as_list(theses.get("versions")))
        if not row.get("stale")}
    types: dict[str, list[str]] = {}
    for row in map(_as_mapping, [*premium_hints, *risk_flags]):
        name = canonical_underlying(row.get("underlying"))
        if name:
            types.setdefault(name, []).append(_text(row.get("type")))
    exposed = {canonical_underlying(name) for name in held} | set(types)
    passing = _as_mapping(theses.get("passing"))
    names = [name for name in passing
             if name in current and name in exposed
             and _as_mapping(_as_mapping(passing[name]).get(NEED))]
    if not names:
        return None
    name = min(names, key=lambda item: (
        CONCENTRATION_FLAG not in types.get(item, []),
        -len(types.get(item, [])), item))
    need = _as_mapping(_as_mapping(passing[name]).get(NEED))
    due_at = _session_open(now_utc) + (
        DELAYED_OPTION_READ_AFTER_OPEN if option_quotes_delayed
        else timedelta())
    due = in_us_session(now_utc) and now_utc >= due_at
    expiry = _text(need.get("expiry"))
    span = [value for value in map(_as_float, _as_list(need.get("span")))
            if value is not None]
    label = (f"Chain read for {name}, read only (DQ4): "
             f"{_text(need.get('why'))}")
    if due:
        label += (
            f". At {expiry or 'its longest listed expiry (get_option_parameters)'}"
            + (f", get_option_data from {span[0]:g} to {span[-1]:g}"
               if len(span) == 2 else ", get_option_data")
            + CHAIN_READ_STEPS)
        if _text(need.get("clamped")):
            label += f". Clamped: {_text(need['clamped'])}"
    elif in_us_session(now_utc):
        label += (f"; from {due_at.strftime('%H:%M')} New York: option "
                  "quotes are delayed, so an earlier read shows the "
                  "pre-open state")
    else:
        label += "; in the next US session"
    return {
        "id": CHAIN_READ_DUTY_ID, "label": label,
        "due_at": due_at.isoformat(),
        "status": "due_now" if due else "upcoming",
        "symbol": name, "expiry": expiry or None,
        "calls": _strikes_text(need.get("calls")),
        "puts": _strikes_text(need.get("puts")),
    }


def _build_delayed_quote_blocks(
    staged_today: Sequence[Any], now_utc: datetime,
) -> dict[str, Any]:
    """Today's US-session full candidates that staged nothing and cite
    delayed option quotes (an upper bound: see the module docstring)."""
    local_day = now_utc.astimezone(NY_TZ).date()
    cycle_ids: list[str] = []
    if is_trading_day(local_day):
        session_open = datetime.combine(local_day, time(9, 30), tzinfo=NY_TZ)
        session_close = session_open.replace(hour=16, minute=0)
        cycle_ids = [
            row["cycle_id"] for row in _ny_today_rows(staged_today, now_utc)
            if not row["focused"] and row["delayed_option_quotes"]
            and session_open <= row["started_at"] < session_close
        ]
    return {"count": len(cycle_ids),
            "cycle_ids": cycle_ids[-MAX_DELAYED_QUOTE_BLOCKS:]}


def _pending_queued_roll(
    duties: Sequence[Mapping[str, Any]],
    roll_queue: Sequence[Mapping[str, Any]],
    staged_today: Sequence[Any],
    now_utc: datetime,
) -> Mapping[str, Any] | None:
    """The one queued roll a session still offered: the roll run is not
    due, fewer than two of today's full runs since 10:00 New York wrote
    roll lines, and a queued row's underlying has no verified create."""
    roll = next((d for d in duties if d.get("id") == "roll_run"), {})
    if roll.get("status") == "due_now":
        return None
    today = _ny_today_rows(staged_today, now_utc)
    roll_start = datetime.combine(
        now_utc.astimezone(NY_TZ).date(), time(10, 0), tzinfo=NY_TZ)
    roll_runs = [
        row for row in today
        if row["started_at"] >= roll_start and not row["focused"]
        and parse_roll_dispositions(row["rationale"])
    ]
    if len(roll_runs) >= 2:
        return None
    staged_symbols = {
        hit.get("symbol") for row in today for hit in row["verified_creates"]
    }
    return next((
        row for row in roll_queue
        if row.get("disposition") == "queued"
        and row.get("underlying") not in staged_symbols), None)


def _slot_runs(
    start: datetime, end: datetime, starts: Sequence[tuple[str, datetime]],
) -> list[str]:
    return sorted(cid for cid, at in starts if start <= at <= end)


def _slot_starts(
    runs: Sequence[Mapping[str, Any]], staged_today: Sequence[Any],
) -> list[tuple[str, datetime]]:
    """Accepted runs that count toward a new_name_slot miss: every accepted
    run (history and today's accepted staged candidates) except a roll run
    or a queued-roll run, i.e. one that did the roll census."""
    staged = [row for row in _staged_rows(staged_today)
              if row["admission"] == "accepted"]
    rolls = {
        _text(row.get("cycle_id")) for row in runs if row.get("roll_run")
    } | {row["cycle_id"] for row in staged if row["roll_census"]}
    return sorted(
        (cycle_id, start) for cycle_id, start in set(_cycle_starts([
            *(row.get("cycle_id") for row in runs),
            *(row["cycle_id"] for row in staged)]))
        if cycle_id not in rolls)


def _new_name_slot(
    now_utc: datetime,
    *,
    theses_written: Sequence[Mapping[str, Any]],
    suggestions: Sequence[Mapping[str, str]],
    accepted_starts: Sequence[tuple[str, datetime]] = (),
    suggestions_empty: str | None = None,
) -> dict[str, Any]:
    """Duty new_name_slot: the current window (European morning or after
    the US close), else the next one; never in the US session. Only an
    accepted run in the window whose thesis on a name not held was recorded
    (``theses_written``: written or adopted) marks it done. Once
    NEW_NAME_SLOT_MAX_RUNS of ``accepted_starts`` (``_slot_starts``: roll
    and queued-roll runs excluded) started in the open window and none
    recorded such a thesis it is ``skipped`` (round 4 L31: it never stays
    due_now all window)."""
    starts = [(row["cycle_id"], row["started_at"]) for row in theses_written]
    slots = []
    for session, tz, start_hour, end_hour in NEW_NAME_SLOT_WINDOWS:
        duty = _duty_window(
            duty_id="new_name_slot", label=NEW_NAME_SLOT_LABEL,
            now_utc=now_utc, tz=tz, day_filter=is_trading_day,
            start_hour=start_hour, end_hour=end_hour,
        )
        duty = _mark_done({**duty, "session": session}, now_utc, starts)
        if duty["status"] == "due_now":
            ran = _slot_runs(parse_iso_timestamp(duty["due_at"]), now_utc,
                             accepted_starts)
            if len(ran) >= NEW_NAME_SLOT_MAX_RUNS:
                duty = {**duty, "status": "skipped",
                        "skipped_after": ran[:NEW_NAME_SLOT_MAX_RUNS]}
        slots.append(duty)
    # The windows never overlap: at most one is open (due_now, done or
    # skipped); otherwise the next one to open.
    slot = next((row for row in slots if row["status"] != "upcoming"),
                None) or min(slots, key=lambda row: parse_iso_timestamp(
                    row["due_at"]).astimezone(timezone.utc))
    if slot["status"] not in ("done", "skipped"):
        slot = {**slot, "suggestions": [dict(row) for row in suggestions]}
        if not suggestions and suggestions_empty:
            slot["suggestions_empty"] = suggestions_empty
    return slot


def _suggestions_empty(
    leads: Sequence[Any], leaps_scan: Mapping[str, Any] | None = None,
) -> str:
    """Why new_name_slot has no suggestions (round 4 L30): no completed
    lead in FEEDBACK research_inbox, leads that name only themes, or ticker
    leads all held, researched in 30 days or dispositioned; and whether
    the Mac's LEAPs scan (ops/leaps_scan.py) published any of them:
    ``records`` (its leads are in FEEDBACK), ``no_work@<observed_at>`` (its
    newest record ranked no name), ``no_fresh_leads@<observed_at>`` (its
    newest record is not among FEEDBACK's fresh leads, e.g. expired) or
    ``no_record`` (research_inbox/mac-leaps-scan/ has no record at all:
    the weekly scan has not published yet)."""
    rows = [_as_mapping(row) for row in leads]
    if not rows:
        reason = "no_leads"
    elif not any(row.get("symbol") for row in rows):
        reason = "no_ticker_leads"
    else:
        reason = "ticker_leads_held_researched_or_dispositioned"
    scanned = any(_text(row.get("record_id")).startswith(LEAPS_SCAN_WORKER)
                  for row in rows)
    scan = _as_mapping(leaps_scan)
    if scanned:
        state = "records"
    elif not scan:
        state = "no_record"
    else:
        word = "no_work" if scan.get("status") == "no_work" else (
            "no_fresh_leads")
        state = f"{word}@{_text(scan.get('observed_at')) or 'unknown'}"
    return f"{reason}; leaps_scan: {state}"


def _latest_leaps_scan(
    inbox_records: Sequence[Any], research_inbox: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Status and observation time of the newest LEAPs scan record among
    the full research_inbox records (FEEDBACK lists only fresh ones under a
    budget) and FEEDBACK research_inbox items, or None without one."""
    rows = [
        _as_mapping(row) for row in [
            *_as_list(inbox_records),
            *_as_list(_as_mapping(research_inbox).get("items")),
        ]
        if _text(_as_mapping(row).get("worker_id")) == LEAPS_SCAN_WORKER
        or _text(_as_mapping(row).get("record_id")).startswith(
            LEAPS_SCAN_WORKER)
    ]
    if not rows:
        return None
    newest = max(rows, key=lambda row: (
        _text(row.get("observed_at")), _text(row.get("record_id"))))
    return {"status": _text(newest.get("status")) or None,
            "observed_at": _text(newest.get("observed_at")) or None}


def _build_session_candidates(
    *,
    duties: Sequence[Mapping[str, Any]],
    roll_queue: Sequence[Mapping[str, Any]],
    premium_hints: Sequence[Mapping[str, Any]],
    risk_flags: Sequence[Mapping[str, Any]],
    staged_today: Sequence[Any],
    now_utc: datetime,
    put_cash_coverage: str = COVERAGE_UNKNOWN,
    plans: Mapping[str, str] | None = None,
    roll_verdicts: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """US regular session: the due roll run, the next queued roll (the roll
    run plus one queued roll a session), then one premium row per
    premium_hints name no US-session candidate of today priced or decided
    (``subjects``, or a ticker its IBKR quote or chain reads name:
    ``priced``). A risk flag never creates a premium row (quota review
    2026-10-28, finding 4: the only premium on a flagged name with no
    shares is a new short put on a name already hurting); on a premium
    name it is a veto check and makes the row ``calls_only``, as does
    ``put_cash_coverage`` not ``covered``. An assigned_stock_plan_due hint
    whose name has a recorded decision (``plans``,
    ``_assigned_stock_plans``) makes no row (finding 15). The due roll
    run's reason names the early_assignment_risk names, whose puts it
    reviews at any expiry. A due chain_read duty (``chain_read_duty``, a
    read DQ4 needs, never a sale) follows the queued roll. Continuation,
    opportunity, exploration and duty rows other than these never appear: US-session runs spend live
    quotes on pricing, and stage only a sale that passes (operator
    2026-10-28: "it should suggest when it can suggest, not out of thin
    air")."""
    candidates: list[dict[str, Any]] = []
    roll = next((d for d in duties if d.get("id") == "roll_run"), {})
    early = [row.get("underlying") for row in risk_flags
             if row.get("type") == EARLY_ASSIGNMENT_FLAG
             and row.get("underlying")]
    if roll.get("status") == "due_now":
        candidates.append({
            "kind": "duty", "id": "roll_run",
            "reason": f"Due now: {roll.get('label')}." + (
                " The census includes, at any expiry, the short puts at "
                f"early-assignment risk ({EARLY_ASSIGNMENT_FLAG}): "
                f"{', '.join(early)}." if early else ""),
        })
    stress = next((d for d in duties if d.get("id") == "stress_close"
                   and d.get("status") == "due_now"), None)
    if stress is not None:
        candidates.append({
            "kind": "duty", "id": "stress_close",
            "underlying": stress["next_name"],
            "reason": "Re-price the Mac's stress-close recommendation for "
                      f"{stress['next_name']} alongside the roll census; "
                      "stage a BUY to close only if the live case still "
                      "holds. No chat approval; see duties.stress_close.",
        })
    risk = next((d for d in duties if d.get("id") == "risk_followthrough"
                 and d.get("status") == "due_now"), None)
    if risk is not None:
        candidates.append({
            "kind": "duty", "id": "risk_followthrough",
            "reason": "See its duty.",
        })
    today = _ny_today_rows(staged_today, now_utc)
    queued = _pending_queued_roll(duties, roll_queue, staged_today, now_utc)
    chain = next((d for d in duties if d.get("id") == CHAIN_READ_DUTY_ID
                  and d.get("status") == "due_now"), None)
    if queued:
        candidates.append({
            "kind": "queued_roll", "id": f"roll-{queued['underlying']}",
            "reason": (
                f"Next queued roll: {queued['underlying']} short "
                f"{queued.get('options')} (roll_queue, "
                f"{queued.get('source_cycle_id')}); the one queued roll "
                "this session, before new premium. Every queue item's "
                "disposition line goes in decision.rationale, as the "
                "roll_run label shows. Mac verdict: " + ("; ".join(
                    _as_mapping(_as_mapping(roll_verdicts).get(
                        "by_symbol")).get(queued["underlying"]) or [])
                    or "none for this underlying: verify current quotes "
                    "and the best choice by numbers") + "."),
        })
    if chain is not None:
        # A read, never a sale: before the premium rows (DQ4).
        candidates.append({
            "kind": "duty", "id": CHAIN_READ_DUTY_ID,
            "reason": f"Due now: {chain.get('label')}.",
        })
    session_open = datetime.combine(
        now_utc.astimezone(NY_TZ).date(), time(9, 30), tzinfo=NY_TZ)
    evaluated = {
        symbol for row in today if row["started_at"] >= session_open
        for symbol in (*row["subjects"], *row["priced"])
    }
    planned = _as_mapping(plans)
    hint_types: dict[str, list[str]] = {}
    for row in premium_hints:
        symbol, kind = row.get("underlying"), row.get("type")
        if (symbol and symbol not in evaluated
                and not (kind == ASSIGNED_PLAN_HINT and symbol in planned)):
            hint_types.setdefault(symbol, []).append(f"premium_hints {kind}")
    flags: dict[str, list[str]] = {}
    for row in risk_flags:
        if row.get("underlying") in hint_types:
            flags.setdefault(row["underlying"], []).append(
                f"risk_flags {row.get('type')}")
    puts_blocked = put_cash_coverage != "covered"
    for symbol, types in hint_types.items():
        vetoes = flags.get(symbol, [])
        why = ([f"no new short put ({SHORT_PUT_CAP_RULE})"]
               if f"risk_flags {OVER_CAP_FLAG}" in vetoes else
               ["no new short put on a flagged risk"] if vetoes else [])
        if puts_blocked:
            why.append(f"put cash coverage {put_cash_coverage}")
        row = {
            "kind": "premium", "id": f"premium-{symbol}",
            "reason": (
                f"PREMIUM ENGINE: {', '.join(types)}"
                + (" (shares free for calls: possible, never advisable)"
                   if f"premium_hints {CAPACITY_HINT}" in types else "")
                + "; "
                + (f"veto check: {', '.join(vetoes)}; " if vetoes else "")
                + (f"calls only, {', '.join(why)}; " if why else "")
                + "not priced today."),
        }
        if why:
            row["calls_only"] = True
        candidates.append(row)
    return candidates


def _assigned_stock_plans(
    premium_hints: Sequence[Mapping[str, Any]], runs: Sequence[Any],
    rules: Any, now_utc: datetime,
) -> dict[str, str]:
    """Each premium_hints assigned_stock_plan_due name with a decision
    recorded in the last ASSIGNMENT_PLAN_LOOKBACK (the hint's own 5 US
    weekdays), to the newest such cycle id: an accepted run whose decision
    named it (``decided``: a reasoned hold or wait naming it in
    decision.instruction, a sale, an exit trigger on its idea) or a
    rule-assignment-plan-deadline line naming it. The hint itself clears
    only when a call is sold (ops/book_hints.py); NEXT_RUN stops offering
    it as premium work once any decision is on record (quota review
    2026-10-28, finding 15)."""
    names = {row.get("underlying") for row in premium_hints
             if row.get("type") == ASSIGNED_PLAN_HINT} - {None}
    found: dict[str, tuple[datetime, str]] = {}

    def note(symbol: Any, start: datetime, cycle_id: str) -> None:
        if (symbol in names
                and now_utc - ASSIGNMENT_PLAN_LOOKBACK <= start <= now_utc
                and (symbol not in found or (start, cycle_id) > found[symbol])):
            found[symbol] = (start, cycle_id)

    for row in map(_as_mapping, _as_list(runs)):
        for cycle_id, start in _cycle_starts([row.get("cycle_id")]):
            for symbol in _as_list(row.get("decided")):
                note(canonical_underlying(symbol), start, cycle_id)
    for cycle_id, start, symbol in _rule_lines(rules, ASSIGNMENT_PLAN_RULE):
        note(symbol, start, cycle_id)
    return {symbol: cycle_id for symbol, (_, cycle_id) in found.items()}


def _build_session_prep(
    staged_today: Sequence[Any], now_utc: datetime,
) -> dict[str, str] | None:
    """Today's newest candidate started before 09:30 New York that carries
    a session prep (any admission, focused or full)."""
    local = now_utc.astimezone(NY_TZ)
    if not is_trading_day(local.date()):
        return None
    session_open = datetime.combine(local.date(), time(9, 30), tzinfo=NY_TZ)
    for row in reversed(_ny_today_rows(staged_today, now_utc)):
        if row["started_at"] < session_open and row["session_prep"]:
            return {"source_cycle_id": row["cycle_id"],
                    "text": row["session_prep"]}
    return None


def _build_rules_due(
    rules: Any, premium_hints: Sequence[Mapping[str, Any]],
    now_utc: datetime,
) -> list[dict[str, Any]]:
    """While rule-assignment-plan-deadline is approved, one row per
    premium_hints assigned_stock_plan_due name: ``done`` with ``done_by``
    once an accepted decision of the last ASSIGNMENT_PLAN_LOOKBACK carries
    its rule line for that name, else ``due`` (round 2 L15)."""
    if ASSIGNMENT_PLAN_RULE not in _approved_rule_ids(rules):
        return []
    lines = _rule_lines(rules, ASSIGNMENT_PLAN_RULE)
    rows: list[dict[str, Any]] = []
    for hint in premium_hints:
        symbol = hint.get("underlying")
        if hint.get("type") != ASSIGNED_PLAN_HINT or not symbol:
            continue
        done = sorted(
            cycle_id for cycle_id, start, named in lines
            if named == symbol
            and now_utc - ASSIGNMENT_PLAN_LOOKBACK <= start <= now_utc)
        row: dict[str, Any] = {"rule_id": ASSIGNMENT_PLAN_RULE,
                               "underlying": symbol,
                               "status": "done" if done else "due"}
        if done:
            row["done_by"] = done[-1]
        if row not in rows:
            rows.append(row)
    return rows


# ---------------------------------------------------------------------------
# Outcome reviews (docs/LEARNING_LOOP.md revised first slice)
# ---------------------------------------------------------------------------

def _select_outcome_reviews(
    outcome_reviews: Mapping[str, Any], now_utc: datetime,
) -> list[dict[str, Any]]:
    """The adverse outcomes to ask the host to review now.

    FEEDBACK ``lessons.outcome_reviews`` (runtime/lessons.py) already lists
    unreviewed adverse outcomes in a stable order, forecast misses first.
    This only applies the cutover and the per-day budget. Nothing is asked
    before OUTCOME_LESSONS_EFFECTIVE_AT: until then the answer's cause and
    reviews would be ignored and the same outcome asked for forever.
    """
    cutover = parse_iso_timestamp(OUTCOME_LESSONS_EFFECTIVE_AT)
    if cutover is None or now_utc <= cutover or not revision_active(
            "outcome_lessons", now_utc, OUTCOME_LESSONS_EFFECTIVE_AT):
        return []
    today = now_utc.astimezone(PRAGUE_TZ).date()
    budget = (
        OUTCOME_REVIEWS_SATURDAY if today.weekday() == 5
        else OUTCOME_REVIEWS_PER_DAY
    )
    recent = [_as_mapping(row) for row in _as_list(
        outcome_reviews.get("recent_reviews"))]
    reviewed = {_text(row.get("reviews")) for row in recent}
    done_today = 0
    for row in recent:
        at = parse_iso_timestamp(row.get("at"))
        if at is None:
            continue
        if at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        if at.astimezone(PRAGUE_TZ).date() == today:
            done_today += 1
    selected = []
    for raw in _as_list(outcome_reviews.get("pending")):
        if len(selected) >= budget - done_today:
            break
        row = _as_mapping(raw)
        outcome_id = _text(row.get("id"))
        if not outcome_id or outcome_id in reviewed:
            continue
        selected.append({
            "kind": "outcome_review",
            "id": outcome_id,
            "outcome": row.get("outcome"),
            "subject": row.get("subject"),
            "forecast": row.get("forecast"),
            "happened": row.get("happened"),
            "request": (
                f'Write one lesson with "reviews": "{outcome_id}", "cause" '
                f"({' | '.join(CAUSES)}), \"preventable\" "
                f"({' | '.join(PREVENTABLE)}), falsified_if and evidence."
            ),
            "reason": "Oldest adverse outcome no lesson has reviewed yet.",
        })
    return selected


# ---------------------------------------------------------------------------
# Candidates
# ---------------------------------------------------------------------------

def _opportunity_progress_candidate(
    opportunity_items: Sequence[Any],
) -> dict[str, Any] | None:
    """The open opportunity question next in a fixed ordering.

    ``watch`` opportunities are parked on a trigger (RESEARCH_METHOD.md 2.5)
    and are left to the trigger sections. A question with STUCK_ATTEMPTS or
    more prior attempts is stuck, not close to an answer (2026-10-26: the
    VST valuation bridge had 11 and was ranked first); the stopping rules
    say park it, so it is not offered. Among the rest, later lifecycle
    states come first (actionable > researching > screened > new), then
    fewer prior attempts, then the opportunity id. This is mechanical
    ordering, not an estimate of how close a question is to resolution
    (desk validation round 6, L41), and the reason says so.
    """
    best: tuple[int, int, str] | None = None
    best_row: dict[str, Any] | None = None
    for raw in opportunity_items:
        item = _as_mapping(raw)
        state = _text(item.get("state"))
        if state not in NON_TERMINAL_OPPORTUNITY_STATES or state == "watch":
            continue
        research_state = _as_mapping(item.get("research_state"))
        open_ids = {
            _text(_as_mapping(row).get("id"))
            for row in _as_list(research_state.get("missing_information"))
            if _text(_as_mapping(row).get("status")) == "open"
        }
        open_ids.discard("")
        if not open_ids:
            continue
        question_id = _text(research_state.get("next_question_id"))
        if question_id not in open_ids:
            question_id = sorted(open_ids)[0]
        metrics = _as_mapping(item.get("next_question_metrics"))
        progress = (
            int(metrics.get("selected_count") or 0)
            + int(metrics.get("revisit_attempts") or 0)
        )
        if progress >= STUCK_ATTEMPTS:
            continue
        opportunity_id = _text(item.get("opportunity_id"))
        key = (_STATE_RANK.get(state, 0), -progress, opportunity_id)
        if best is None or key > best:
            best = key
            best_row = {
                "opportunity_id": opportunity_id,
                "missing_information_id": question_id,
                "progress": progress,
            }
    return best_row


def _exploration_candidate(
    families_used: Mapping[str, Any],
    known_families: Sequence[Any],
    tree_nodes: Sequence[Any],
) -> dict[str, Any] | None:
    """Never-touched family first, else the stalest open/exploring node,
    else the least-touched family -- see module docstring for why this
    stands in for a true last-touched-at per family (not tracked here)."""
    counts = {
        _text(name): int(count) if isinstance(count, int) else 0
        for name, count in _as_mapping(families_used).items()
    }
    families = sorted({_text(name) for name in known_families} - {""})
    never_touched = [name for name in families if counts.get(name, 0) == 0]
    if never_touched:
        return {"kind": "strategy_family", "family": never_touched[0]}

    oldest_node: tuple[float, str] | None = None
    for raw in tree_nodes:
        node = _as_mapping(raw)
        if _text(node.get("status")) not in {"open", "exploring"}:
            continue
        parsed = parse_iso_timestamp(node.get("last_touched"))
        stamp = parsed.timestamp() if parsed is not None else float("-inf")
        path = _text(node.get("path"))
        if oldest_node is None or stamp < oldest_node[0]:
            oldest_node = (stamp, path)
    if oldest_node is not None:
        return {"kind": "tree_node", "path": oldest_node[1]}

    if families:
        least_touched = min(families, key=lambda name: (counts.get(name, 0), name))
        return {"kind": "strategy_family", "family": least_touched}
    return None


def _off_hours_rank(duty: Mapping[str, Any]) -> int:
    """Where a due duty goes among the off-hours candidates: the duties
    that need the session or its eve first (they keep their slots), then
    results-driven thesis work (theses.refresh_duty), then the rest in
    duty order."""
    if duty.get("id") in LIVE_MARKET_DUTIES:
        return 0
    return 1 if duty.get("id") == REFRESH_DUTY_ID else 2


def _insert_duty(
    duties: Sequence[Any], duty: Mapping[str, Any],
) -> list[Any]:
    """``duty`` after the leading LIVE_MARKET_DUTIES of ``duties``."""
    rows = list(duties)
    at = next((index for index, row in enumerate(rows)
               if _as_mapping(row).get("id") not in LIVE_MARKET_DUTIES),
              len(rows))
    return [*rows[:at], dict(duty), *rows[at:]]


def _duty_candidate(duty: Mapping[str, Any]) -> dict[str, Any]:
    if duty.get("id") == REFRESH_DUTY_ID and duty.get("symbol"):
        reason = (f"Refresh {duty['symbol']} first: {duty.get('why')}; by "
                  f"{duty.get('by')}.")
        if _text(duty.get("path")):
            reason += f" Open {_text(duty.get('path'))}."
        return {"kind": "duty", "id": REFRESH_DUTY_ID, "reason": reason}
    return {"kind": "duty", "id": duty.get("id"),
            "reason": f"Due now: {duty.get('label')}."}


def _build_candidates(
    *,
    duties: Sequence[Mapping[str, Any]],
    due_forecasts: Sequence[Mapping[str, Any]],
    fired_triggers: Sequence[Mapping[str, Any]],
    opportunity_items: Sequence[Any],
    families_used: Mapping[str, Any],
    known_families: Sequence[Any],
    tree_nodes: Sequence[Any],
    outcome_reviews: Sequence[Mapping[str, Any]] = (),
    now_utc: datetime | None = None,
) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = [
        _duty_candidate(duty) for duty in sorted(
            (duty for duty in duties if duty.get("status") == "due_now"),
            key=_off_hours_rank)][:MAX_CANDIDATES]
    if len(candidates) < MAX_CANDIDATES and due_forecasts:
        top = due_forecasts[0]
        target_at = parse_iso_timestamp(top.get("target_at"))
        if target_at is not None and target_at.tzinfo is None:
            target_at = target_at.replace(tzinfo=timezone.utc)
        subject = (
            f"Forecast for {top.get('opportunity_id') or 'an opportunity'} "
            f"on {top.get('metric_name') or 'its metric'}"
        )
        if now_utc is not None and target_at is not None and target_at > now_utc:
            # Listed up to 24 hours ahead; measuring before the target
            # time would record a value the forecast was not about.
            reason = (
                f"{subject} reaches its target time at "
                f"{top.get('target_at')}; measure it only after that."
            )
        else:
            reason = (
                f"{subject} is past its target time "
                f"(target_at {top.get('target_at')}); measure it now."
            )
        candidates.append({
            "kind": "forecast", "id": top.get("forecast_id"), "reason": reason,
        })
    for review in outcome_reviews:
        if len(candidates) >= MAX_CANDIDATES:
            break
        candidates.append(dict(review))
    if len(candidates) < MAX_CANDIDATES and fired_triggers:
        top = fired_triggers[0]
        label = top.get("opportunity_id") or top.get("path") or top.get("id")
        playbook = top.get("playbook_cycle_id")
        candidates.append({
            "kind": "trigger", "id": top.get("id"),
            "reason": (
                f"Review trigger for {label} fired on "
                f"{top.get('trigger_date')}: {str(top.get('condition') or '')[:100]}"
                + (f" Consume playbook {playbook}." if playbook else "")
            ),
        })
    if len(candidates) < MAX_CANDIDATES:
        opportunity = _opportunity_progress_candidate(opportunity_items)
        if opportunity is not None:
            candidates.append({
                "kind": "opportunity",
                "id": opportunity["opportunity_id"],
                "reason": (
                    f"Open missing_information item "
                    f"{opportunity['missing_information_id']} has "
                    f"{opportunity['progress']} prior attempt(s); "
                    + OPPORTUNITY_ORDER),
            })
    if len(candidates) < MAX_CANDIDATES:
        exploration = _exploration_candidate(
            families_used, known_families, tree_nodes,
        )
        if exploration is not None:
            if exploration["kind"] == "strategy_family":
                candidates.append({
                    "kind": "exploration_family",
                    "id": exploration["family"],
                    "reason": (
                        f"strategy/{exploration['family']} has the fewest "
                        "(or zero) recorded touches in STRATEGY_FAMILIES.md "
                        "coverage."
                    ),
                })
            else:
                candidates.append({
                    "kind": "exploration_tree_node",
                    "id": exploration["path"],
                    "reason": (
                        f"TREE {exploration['path']} is open/exploring and "
                        "has gone the longest without a new touch."
                    ),
                })
    return candidates[:MAX_CANDIDATES]


# ---------------------------------------------------------------------------
# Book feed (docs/FLEX_DAILY.md): IBKR statement facts, words and symbols only
# ---------------------------------------------------------------------------

def last_completed_us_session(now_utc: datetime) -> date:
    """The newest US trading day whose regular session has closed."""
    local = now_utc.astimezone(NY_TZ)
    day = local.date()
    if is_trading_day(day) and local.time() >= US_SESSION_CLOSE:
        return day
    day -= timedelta(days=1)
    while not is_trading_day(day):
        day -= timedelta(days=1)
    return day


def book_is_stale(
    statement_date: str | None, now_utc: datetime, executor_origin: Any,
) -> bool:
    """A cloud writer cannot vouch for any statement; any writer can
    tell one BOOK_STALE_TRADING_DAYS sessions old."""
    if statement_date is None:
        return False
    if executor_origin in CLOUD_EXECUTOR_ORIGINS:
        return True
    behind = trading_days_after(
        date.fromisoformat(statement_date),
        last_completed_us_session(now_utc),
        cap=BOOK_STALE_TRADING_DAYS,
    )
    return behind >= BOOK_STALE_TRADING_DAYS


def _build_book_feed(
    summary: Mapping[str, Any], omissions: list[str],
    *, now_utc: datetime, executor_origin: Any = None,
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    feed = _as_mapping(summary.get("book_feed"))
    status = feed.get("status")
    day = feed.get("statement_date")
    reason = feed.get("reason")
    clean = {
        "status": status if status in ("ok", "unavailable") else "unavailable",
        "statement_date": (
            day if isinstance(day, str) and _STATEMENT_DATE.match(day) else None
        ),
        "reason": reason if reason in REASONS else None,
    }
    if clean["status"] == "unavailable" and clean["reason"] is None:
        clean = dict(NO_BOOK_FEED, statement_date=clean["statement_date"])
    if book_is_stale(clean["statement_date"], now_utc, executor_origin):
        clean = {"status": "unavailable",
                 "statement_date": clean["statement_date"],
                 "reason": BOOK_STALE_REASON}
    events = []
    for row in _as_list(summary.get("book_events")):
        row = _as_mapping(row)
        underlying = canonical_underlying(row.get("underlying"))
        if row.get("type") in EVENT_TYPES and underlying:
            events.append({"type": row["type"], "underlying": underlying})
    if len(events) > MAX_BOOK_EVENTS:
        omissions.append(
            "book_events: more events than shown; the private book has all"
        )
    return clean, events[:MAX_BOOK_EVENTS]


# What a run does with a settled event (runtime/book_events.py
# settled_events): the broker statement already names it.
SETTLED_NEXT_STEP = (
    "resolve a watch item or open question reconciling it with an "
    "opportunity update citing this line; do not re-read the trade feed "
    "for it")


def _build_settled(summary: Mapping[str, Any]) -> list[str]:
    """One line per assignment or exercise the Flex statements settled
    (``settled_by_broker``): the name, the event word and its date, never a
    contract, quantity, strike or price."""
    lines: list[str] = []
    for row in _as_list(summary.get("settled_events")):
        row = _as_mapping(row)
        underlying = canonical_underlying(row.get("underlying"))
        day = row.get("statement_date")
        if (row.get("event_type") in SETTLED_TYPES and underlying
                and isinstance(day, str) and _STATEMENT_DATE.match(day)):
            line = settled_note({"underlying": underlying, "statement_date": day,
                                 "event_type": row["event_type"]})
            lines.append(f"{line}; {SETTLED_NEXT_STEP}")
    return lines[:MAX_BOOK_EVENTS]


def _build_book_hints(
    summary: Mapping[str, Any],
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Hint type word and canonical symbol only; anything else is dropped."""
    def rows(name: str, types: tuple[str, ...]) -> list[dict[str, str]]:
        kept: list[dict[str, str]] = []
        for row in _as_list(summary.get(name)):
            row = _as_mapping(row)
            underlying = canonical_underlying(row.get("underlying"))
            clean = {"type": row.get("type"), "underlying": underlying}
            if (row.get("type") in types and underlying and clean not in kept
                    and sum(1 for k in kept if k["type"] == clean["type"])
                    < MAX_HINTS_PER_TYPE):
                kept.append(clean)
        return kept

    return (rows("premium_hints", PREMIUM_HINT_TYPES),
            rows("risk_flags", RISK_FLAG_TYPES))


def _build_hints_definition(summary: Mapping[str, Any]) -> str | None:
    """``current`` or ``outdated`` (runtime.book_events); null without
    hints for book_feed's statement date."""
    word = summary.get("hints_definition")
    return word if word in (HINTS_CURRENT, HINTS_OUTDATED) else None


def _build_fill_observations(
    summary: Mapping[str, Any],
) -> list[dict[str, str]]:
    """Instruction id and epoch, the epoch's symbol and card_id when known,
    state word and evidence statement date only, one row per epoch, at most
    MAX_FILL_OBSERVATIONS in the order given (newest statement first). A
    row without its epoch is dropped: IBKR reuses ids (desk validation
    round 9, L51)."""
    kept: list[dict[str, str]] = []
    for row in _as_list(summary.get("fill_observations")):
        row = _as_mapping(row)
        instruction_id = safe_instruction_id(row.get("instruction_id"))
        epoch = row.get("instruction_epoch")
        day = row.get("statement_date")
        symbol = canonical_underlying(row.get("symbol"))
        card_id = row.get("card_id")
        if (instruction_id and isinstance(epoch, str)
                and instruction_epoch(epoch) == epoch
                and row.get("state") in FILL_STATES
                and isinstance(day, str) and _STATEMENT_DATE.match(day)
                and all((k["instruction_id"], k["instruction_epoch"])
                        != (instruction_id, epoch) for k in kept)):
            kept.append({
                "instruction_id": instruction_id, "instruction_epoch": epoch,
                **({"symbol": symbol} if symbol else {}),
                **({"card_id": card_id} if isinstance(card_id, str)
                   and _CARD_ID.fullmatch(card_id) else {}),
                "state": row["state"], "statement_date": day})
    return kept[:MAX_FILL_OBSERVATIONS]


def _build_book_reconcile(
    summary: Mapping[str, Any],
) -> dict[str, str] | None:
    """A status word and its statement date, or None; anything else is
    dropped."""
    row = _as_mapping(summary.get("book_reconcile"))
    status, day = row.get("status"), row.get("statement_date")
    if (status in RECONCILE_STATUSES and isinstance(day, str)
            and _STATEMENT_DATE.match(day)):
        return {"status": status, "statement_date": day}
    return None


def book_diagnostics(summary: Mapping[str, Any] | None) -> dict[str, Any]:
    """``book_reconcile`` and ``fill_observations`` as NEXT_RUN and, for the
    host's FEEDBACK, ``write_feedback`` carry them, from the book feed's
    summary (None without a feed)."""
    summary = _as_mapping(summary)
    return {"book_reconcile": _build_book_reconcile(summary),
            "fill_observations": _build_fill_observations(summary)}


def _build_put_cash_coverage(
    summary: Mapping[str, Any], feed: Mapping[str, Any], now_utc: datetime,
    *, stale: bool,
) -> str:
    """The status word recorded for the feed's statement date while the feed
    is ``ok``, the book is not stale and that statement is current; else
    ``unknown``."""
    row = _as_mapping(summary.get("put_cash_coverage"))
    status, day = row.get("status"), row.get("statement_date")
    if (not stale and feed.get("status") == "ok"
            and status in COVERAGE_STATUSES
            and isinstance(day, str) and day == feed.get("statement_date")
            and statement_is_current(day, now_utc)):
        return status
    return COVERAGE_UNKNOWN


def _current_statement(
    summary: Mapping[str, Any], feed: Mapping[str, Any], now_utc: datetime,
    *, stale: bool,
) -> str | None:
    """The feed's statement date while the feed is ``ok``, the book is not
    stale and that statement is current; else None (the put word's rule)."""
    day = feed.get("statement_date")
    if (not stale and feed.get("status") == "ok" and isinstance(day, str)
            and _STATEMENT_DATE.match(day)
            and statement_is_current(day, now_utc)):
        return day
    return None


def _build_call_coverage(
    summary: Mapping[str, Any], feed: Mapping[str, Any], now_utc: datetime,
    *, stale: bool,
) -> dict[str, str]:
    """Symbol -> covered | short | unknown from the Mac's private call check
    (runtime/call_coverage.py) of the feed's current statement date; empty
    otherwise (every name then reads unknown). Words and symbols only."""
    row = _as_mapping(summary.get("call_coverage"))
    day = _current_statement(summary, feed, now_utc, stale=stale)
    if day is None or row.get("statement_date") != day:
        return {}
    words: dict[str, str] = {}
    for symbol, word in _as_mapping(row.get("underlyings")).items():
        if canonical_underlying(symbol) == symbol and (
                word in CALL_COVERAGE_WORDS):
            words[symbol] = word
    return words


def call_coverage_statement(
    book_feed: Mapping[str, Any] | None, *, now: datetime | None = None,
) -> str | None:
    """The statement date ``build_work_order`` would publish call coverage
    for from these ``book_feed_summary`` rows at ``now``, or None.
    Admission binds a cycle's call check to it (runtime/call_coverage.py)."""
    now_utc = _aware(now)
    summary = _as_mapping(book_feed)
    try:
        feed, _events = _build_book_feed(summary, [], now_utc=now_utc)
        return _current_statement(
            summary, feed, now_utc,
            stale=feed.get("reason") == BOOK_STALE_REASON)
    except Exception:  # noqa: BLE001 - build_work_order's section default
        return None


def put_cash_coverage_word(
    book_feed: Mapping[str, Any] | None, *, now: datetime | None = None,
    executor_origin: Any = None,
) -> str:
    """``book_feed.put_cash_coverage`` exactly as ``build_work_order`` writes
    it for these ``book_feed_summary`` rows at ``now`` (a section that fails
    there reads ``unknown`` here too). Admission binds a cycle to it
    (runtime/put_cash_coverage_cutover.py)."""
    now_utc = _aware(now)
    summary = _as_mapping(book_feed)
    try:
        feed, _events = _build_book_feed(
            summary, [], now_utc=now_utc, executor_origin=executor_origin)
    except Exception:  # noqa: BLE001 - build_work_order's section default
        feed = dict(NO_BOOK_FEED)
    try:
        return _build_put_cash_coverage(
            summary, feed, now_utc,
            stale=feed.get("reason") == BOOK_STALE_REASON)
    except Exception:  # noqa: BLE001 - build_work_order's section default
        return COVERAGE_UNKNOWN


# ---------------------------------------------------------------------------
# Omissions (the budget is the host's file: runtime/next_run_diet.py)
# ---------------------------------------------------------------------------

def _set_omissions(order: dict[str, Any], omissions: Sequence[Any]) -> None:
    """``omissions`` sorted, each line at most 240 characters. The order
    is never trimmed: the host's file sheds only what
    runtime/next_run_diet.SHED_ORDER names, over the cap."""
    order["omissions"] = sorted({str(text)[:240] for text in omissions})


# ---------------------------------------------------------------------------
# Pure builder
# ---------------------------------------------------------------------------

def _results_notes(theses: Mapping[str, Any] | None,
                   now: datetime) -> dict[str, str]:
    """Public event context, kept beside action rows even without a thesis."""
    from .theses import REFRESH_TRADING_DAYS, _trading_day_after

    notes = {}
    for name, raw in _as_mapping(_as_mapping(theses).get("results")).items():
        row = _as_mapping(raw)
        upcoming = _text(row.get("next_results"))[:10]
        past = _text(row.get("last_results"))[:10]
        try:
            day = date.fromisoformat(past)
        except ValueError:
            day = None
        if (day is not None and day <= now.date()
                <= _trading_day_after(day, REFRESH_TRADING_DAYS)):
            notes[name] = (
                f"results on {day}; reread the post-results chain before pricing")
            continue
        try:
            day = date.fromisoformat(upcoming)
        except ValueError:
            continue
        if now.date() <= day:
            notes[name] = (
                f"results on {day}; weigh pre-results IV and gap risk; "
                "reread the chain after results before pricing")
    return notes


def _action_results(row: Mapping[str, Any],
                    notes: Mapping[str, str]) -> dict[str, Any]:
    text = " ".join(_text(row.get(key)) for key in
                    ("symbol", "underlying", "subject"))
    found = {name: note for name, note in notes.items()
             if re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", text)}
    return {**row, **({"results_events": found} if found else {})}


def build_work_order(
    *,
    now: datetime | None = None,
    coordinator_notes: Sequence[Mapping[str, Any]] = (),
    feedback_generated_at: Any = None,
    as_of_last_finalized_cycle: Any = None,
    pending_staged_candidates: Sequence[Any] = (),
    forecast_items: Sequence[Any] = (),
    opportunity_items: Sequence[Any] = (),
    tree_nodes: Sequence[Any] = (),
    families_used: Mapping[str, Any] | None = None,
    known_families: Sequence[Any] = (),
    host_work_latest: Mapping[str, Any] | None = None,
    last_decision: Mapping[str, Any] | None = None,
    open_cards: Sequence[Any] = (),
    open_instructions: Sequence[Any] = (),
    recent_cycle_ids: Sequence[Any] = (),
    outcome_reviews: Mapping[str, Any] | None = None,
    book_feed: Mapping[str, Any] | None = None,
    recent_decisions: Sequence[Any] = (),
    staged_today: Sequence[Any] = (),
    quote_policy: Any = AUTO_FROM_READS,
    rules: Mapping[str, Any] | None = None,
    executor_origin: Any = None,
    discovery: Mapping[str, Any] | None = None,
    goals: Mapping[str, Any] | None = None,
    theses: Mapping[str, Any] | None = None,
    scan_candidates: Mapping[str, Any] | None = None,
    option_quotes_delayed: bool = False,
    coverage_order: Sequence[str] = (),
) -> dict[str, Any]:
    """Build the whole NEXT_RUN order (the host's file is
    runtime/next_run_diet.host_file of it). Never raises.

    Every argument is already-extracted plain data (lists of mappings, a
    clock); this function does no file or journal I/O so it stays trivially
    testable. Any section that cannot be computed from what was given is
    skipped and named in the returned ``omissions`` list instead of raising.
    ``rules`` is the FEEDBACK ``rules`` section (approved rules and their
    ``rule_lines``) that the host-checked rule duties read.
    ``executor_origin`` is the writer's; a fallback origin marks the private
    book stale. ``discovery`` is ``discovery_facts``: per accepted run
    facts, research_inbox leads, discovery lead records, dispositioned
    worker record ids and opportunity events.
    ``open_instructions`` is FEEDBACK decision_cards.open_instructions: every
    IBKR instruction not in an end state, whatever its card's rank, with
    ``volunteered_words`` (operator/instruction_answers.jsonl), never an
    instruction to infer an outcome or delete an order, and ``view_comparison``.
    ``goals`` is the FEEDBACK ``goals`` section: its
    ``mac_grading.duty`` (runtime/self_set_goals.py) is the goal_setting duty.
    ``theses`` is runtime/theses.work_order_inputs: the ``theses`` block
    (current versions with their stale flag and the passing_strikes line
    FEEDBACK derived this pass, held names that need a thesis, drafts to
    adopt); without it the block is left out.
    ``scan_candidates`` is runtime/scan_candidates.view_inputs: NEXT_RUN
    ``scan_status`` and ``scan_candidates`` (held names and names the host
    rejected left out); without it both are left out.
    """
    now_utc = _aware(now)
    omissions: list[str] = []

    def section(name: str, fn, default):
        try:
            return fn()
        except Exception as error:  # noqa: BLE001 - a bad section must not sink the order
            omissions.append(f"{name}: {type(error).__name__}: {error}")
            return default

    duties = section(
        "duties",
        lambda: _build_duties(now_utc, recent_cycle_ids, staged_today,
                              recent_decisions, rules,
                              notes=coordinator_notes), [])
    goal_duty = _as_mapping(_as_mapping(_as_mapping(goals).get(
        "mac_grading")).get("duty"))
    if goal_duty.get("id"):
        duties = [*duties, dict(goal_duty)]
    pending = section(
        "pending_staged_candidates",
        lambda: [
            {
                "name": _as_mapping(row).get("name"),
                "cycle_id": _as_mapping(row).get("cycle_id"),
            }
            for row in _as_list(pending_staged_candidates)
        ][:MAX_PENDING_CANDIDATES],
        [],
    )
    due_forecasts = section(
        "due_forecasts",
        lambda: _build_due_forecasts(_as_list(forecast_items), now_utc),
        [],
    )
    unresolvable_forecasts = section(
        "unresolvable_forecasts",
        lambda: _build_unresolvable_forecasts(
            _as_list(forecast_items), now_utc),
        [],
    )
    fired_triggers, parked, do_not_revisit = section(
        "fired_triggers/parked/do_not_revisit",
        lambda: _build_trigger_sections(
            _as_list(opportunity_items), _as_list(tree_nodes), now_utc,
        ),
        ([], [], []),
    )
    continuation = section(
        "continuation",
        lambda: _build_continuation(
            _as_mapping(host_work_latest), last_decision,
        ),
        {
            "focus": None, "next_step": None,
            "last_decision_status": None, "last_decision_rationale": None,
        },
    )
    selected_reviews = section(
        "outcome_reviews",
        lambda: _select_outcome_reviews(
            _as_mapping(outcome_reviews), now_utc,
        ),
        [],
    )
    roll_queue = section(
        "roll_queue",
        lambda: (_build_staged_roll_queue(staged_today, now_utc)
                 or _build_roll_queue(recent_decisions, now_utc)),
        [],
    )
    feed, book_events = section(
        "book_feed",
        lambda: _build_book_feed(
            _as_mapping(book_feed), omissions,
            now_utc=now_utc, executor_origin=executor_origin,
        ),
        (dict(NO_BOOK_FEED), []),
    )
    book_stale = (
        {"as_of": feed["statement_date"],
         "sections": list(BOOK_STALE_SECTIONS),
         "note": ("these sections are as of as_of, not today: reread "
                  "IBKR before acting on the book")}
        if feed.get("reason") == BOOK_STALE_REASON else None
    )
    premium_hints, risk_flags = section(
        "book_hints",
        lambda: _build_book_hints(_as_mapping(book_feed)),
        ([], []),
    )
    roll_verdicts = section(
        "roll_verdicts",
        lambda: _build_roll_verdicts(
            _as_mapping(book_feed), feed, now_utc,
            stale=book_stale is not None, risk_flags=risk_flags,
            roll_queue=roll_queue),
        {"lines": [], "by_symbol": {}, "none": MAC_VERDICTS_NONE},
    )
    omissions.extend(roll_verdicts.get("omissions") or [])
    facts = _as_mapping(discovery)
    runs = [_as_mapping(row) for row in _as_list(facts.get("runs"))]
    held = section(
        "held_names",
        lambda: held_symbols(runs, now_utc, extra=[
            *_as_list(_as_mapping(_as_mapping(book_feed).get(
                "roll_verdicts")).get("option_symbols")),
            *[_as_mapping(row).get("underlying")
              for row in [*premium_hints, *risk_flags, *book_events,
                          *roll_queue]]]),
        set(),
    )
    lines = section("lead_lines", lambda: line_dispositions(runs), [])
    theses_written = section(
        "new_name_theses", lambda: [
            row for row in map(_as_mapping, _as_list(
                facts.get("thesis_writes")))
            if row.get("symbol") not in held
            and isinstance(row.get("started_at"), datetime)], [])
    accepted_starts = section(
        "accepted_starts", lambda: _slot_starts(runs, staged_today), [])
    scan_words = (thesis_by_symbol(scan_candidates)
                  if scan_candidates is not None else {})
    slot = section(
        "new_name_slot",
        lambda: _new_name_slot(
            now_utc,
            theses_written=theses_written,
            suggestions=[
                {**row, **({"thesis": scan_words[row["symbol"]]}
                           if row["symbol"] in scan_words else {})}
                for row in slot_suggestions(
                    _as_list(facts.get("leads")),
                    dispositioned=[str(v) for v in _as_list(
                        facts.get("dispositioned"))],
                    lines=lines, held=held, runs=runs, now_utc=now_utc,
                    panels=_as_list(facts.get("panels")))],
            accepted_starts=accepted_starts,
            suggestions_empty=_suggestions_empty(
                _as_list(facts.get("leads")),
                _as_mapping(facts.get("leaps_scan"))),
        ),
        None,
    )
    if slot is not None:
        duties = [*duties, slot]
    funnel = section(
        "idea_funnel",
        lambda: build_idea_funnel(
            now_utc, runs=runs, held=held,
            discovery_records=_as_list(facts.get("discovery_records")),
            dispositioned=[str(v) for v in _as_list(
                facts.get("dispositioned"))],
            opportunity_events=_as_list(facts.get("opportunity_events")),
        ),
        None,
    )
    feed["put_cash_coverage"] = section(
        "put_cash_coverage",
        lambda: _build_put_cash_coverage(
            _as_mapping(book_feed), feed, now_utc,
            stale=book_stale is not None),
        COVERAGE_UNKNOWN,
    )
    call_coverage = section(
        "call_coverage",
        lambda: _build_call_coverage(
            _as_mapping(book_feed), feed, now_utc,
            stale=book_stale is not None),
        {},
    )
    plans = section(
        "assigned_stock_plans",
        lambda: _assigned_stock_plans(premium_hints, runs, rules, now_utc),
        {})
    from .stress_close import aware as stress_time, duty as stress_duty

    stress_plan = _as_mapping(_as_mapping(book_feed).get("stress_close"))
    issued = stress_time(_as_mapping(stress_plan.get("recommendation")).get("generated_at"))
    stress = section(
        "stress_close",
        lambda: stress_duty(
            stress_plan, now=now_utc, in_session=in_us_session(now_utc),
            outcomes=[
                outcome for row in _ny_today_rows(staged_today, now_utc)
                if issued is not None and row["started_at"] >= issued
                for outcome in _as_list(row.get("stress_close_outcomes"))
                if outcome["status"] != "keep" or row["admission"] == "accepted"],
        ), None)
    if stress is not None:
        duties = [*duties, stress]
    from .risk_followthrough import duty as risk_duty
    risk = section("risk_followthrough",
                   lambda: risk_duty(_as_mapping(book_feed).get("risk_followthrough"),
                                    in_session=in_us_session(now_utc)), None)
    if risk is not None:
        duties = [*duties, risk]
    thesis_block = None
    us_session = in_us_session(now_utc)
    if theses is not None:
        from .theses import (
            next_run_block, recheck_duty, refresh_duty, refresh_queue,
            review_duty,
        )

        coverage = [name for name in (_text(value) for value in coverage_order)
                    if name]
        thesis_block = section(
            "theses",
            lambda: next_run_block(
                _as_mapping(theses), held=held,
                premium_hints=premium_hints, risk_flags=risk_flags,
                now=now_utc, coverage=coverage),
            None,
        )
        # DQ11 and DQ13: a held name whose results are in the gate window,
        # or a coverage-list name with no current thesis, goes first
        # off-hours, after only the duties that need the session or its
        # eve; in the US session it waits (upcoming) behind them.
        refresh_names = section(
            "thesis_refresh",
            lambda: refresh_queue(
                _as_mapping(theses), held=held,
                premium_hints=premium_hints, risk_flags=risk_flags,
                now=now_utc, coverage=coverage),
            [])
        refresh = refresh_duty(refresh_names, _as_mapping(theses))
        if refresh is not None:
            if us_session:
                refresh = {**refresh, "status": "upcoming"}
            duties = _insert_duty(duties, refresh)
        # A published draft waiting for adoption is due work (off-hours
        # candidates list due duties first); no draft, no duty. While a
        # Another queued name also waits for the first refresh.
        thesis_duty = review_duty(thesis_block)
        if thesis_duty is not None:
            if (refresh is not None and refresh["status"] == "due_now"
                    and thesis_duty.get("symbol") != refresh["symbol"]):
                thesis_duty = {**thesis_duty, "status": "deferred",
                               "after": REFRESH_DUTY_ID}
            duties = [*duties, thesis_duty]
        # After it: a current version adopted from a draft with no recorded
        # source check is re-checked (runtime/thesis_draft_review.py).
        recheck = recheck_duty(_as_mapping(theses))
        if recheck is not None:
            deferred_until = next((
                row.get("deferred_until") for row in
                map(_as_mapping, _as_list(
                    _as_mapping(thesis_block).get("thesis_needed")))
                if row.get("symbol") == recheck["symbol"]), None)
            if deferred_until:
                recheck = {**recheck, "status": "deferred",
                           "revisit_at": deferred_until}
            elif (refresh is not None and refresh["status"] == "due_now"
                    and recheck.get("symbol") != refresh["symbol"]):
                recheck = {**recheck, "status": "deferred",
                           "after": REFRESH_DUTY_ID}
            duties = [*duties, recheck]
        # The chain read DQ4 needs for the most exposed thesis name
        # (runtime/passing_strikes.py read_needed); none needed, no duty.
        read_duty = section(
            "chain_read",
            lambda: chain_read_duty(
                theses, held=held, premium_hints=premium_hints,
                risk_flags=risk_flags, now_utc=now_utc,
                option_quotes_delayed=option_quotes_delayed),
            None)
        if read_duty is not None:
            duties = [*duties, read_duty]
    if us_session:
        candidates = section(
            "candidates",
            lambda: _build_session_candidates(
                duties=duties, roll_queue=roll_queue,
                premium_hints=premium_hints, risk_flags=risk_flags,
                staged_today=staged_today, now_utc=now_utc,
                put_cash_coverage=feed["put_cash_coverage"], plans=plans,
                roll_verdicts=roll_verdicts,
            ),
            [],
        )
    else:
        candidates = section(
            "candidates",
            lambda: _build_candidates(
                duties=duties,
                due_forecasts=due_forecasts,
                fired_triggers=fired_triggers,
                opportunity_items=_as_list(opportunity_items),
                families_used=_as_mapping(families_used),
                known_families=_as_list(known_families),
                tree_nodes=_as_list(tree_nodes),
                outcome_reviews=selected_reviews,
                now_utc=now_utc,
            ),
            [],
        )
    open_card_rows = section(
        "open_cards",
        lambda: [
            {
                "card_id": _as_mapping(row).get("card_id"),
                "card_kind": _as_mapping(row).get("card_kind"),
                "subject": _as_mapping(row).get("subject"),
                "status": _as_mapping(row).get("status"),
                "next_trigger": _as_mapping(row).get("next_trigger"),
                # A card staged against the put cash-coverage rule only.
                **({"transmit_flag": _as_mapping(row)["transmit_flag"]}
                   if _as_mapping(row).get("transmit_flag") else {}),
                # A staged or do-not-sell card on a name with a thesis
                # (runtime/passing_strikes.py).
                **({"passing_strikes": _as_mapping(row)["passing_strikes"]}
                   if _as_mapping(row).get("passing_strikes") else {}),
            }
            for row in _as_list(open_cards)
        ][:MAX_OPEN_CARDS],
        [],
    )
    open_instruction_rows = section(
        "open_instructions",
        lambda: [
            {key: _as_mapping(row)[key] for key in OPEN_INSTRUCTION_FIELDS
             if key in _as_mapping(row)}
            for row in _as_list(open_instructions)
        ][:MAX_OPEN_INSTRUCTIONS],
        [],
    )
    results_notes = section(
        "results_context", lambda: _results_notes(theses, now_utc), {})
    roll_queue = [_action_results(row, results_notes) for row in roll_queue]
    open_card_rows = [
        _action_results(row, results_notes) for row in open_card_rows]
    open_instruction_rows = [
        _action_results(row, results_notes) for row in open_instruction_rows]
    for row in duties:
        names = []
        if row.get("id") == "stress_close":
            names = [_as_mapping(term).get("symbol") for term in
                     _as_list(row.get("options"))]
        elif row.get("id") == "roll_run":
            names = [
                *roll_verdicts.get("by_symbol", {}),
                *[_as_mapping(term).get("underlying") for term in roll_queue],
                *[_as_mapping(flag).get("underlying") for flag in risk_flags
                  if _as_mapping(flag).get("type") == EARLY_ASSIGNMENT_FLAG],
            ]
        found = {name: results_notes[name] for name in names
                 if name in results_notes}
        if found:
            row["results_events"] = found
    for row in candidates:
        events = next((duty.get("results_events") for duty in duties
                       if duty.get("id") == row.get("id")), None)
        if events:
            row["results_events"] = events

    if book_stale is not None:
        for row in candidates:
            if row.get("kind") == "premium" or (
                    row.get("id") == "roll_run"
                    and EARLY_ASSIGNMENT_FLAG in row.get("reason", "")):
                row["reason"] += (
                    f" Book as of {book_stale['as_of']} (stale): reread "
                    "IBKR first.")
    hints_definition = section(
        "book_hints_definition",
        lambda: _build_hints_definition(_as_mapping(book_feed)),
        None,
    )
    if hints_definition == HINTS_OUTDATED:
        for row in candidates:
            if row.get("kind") == "premium" or row.get("id") == "roll_run":
                row["reason"] += HINTS_OUTDATED_NOTE
    fill_observations = section(
        "fill_observations",
        lambda: _build_fill_observations(_as_mapping(book_feed)),
        [],
    )
    book_reconcile = section(
        "book_reconcile",
        lambda: _build_book_reconcile(_as_mapping(book_feed)),
        None,
    )
    if quote_policy not in QUOTE_POLICIES:
        omissions.append(f"quote_policy: unknown {quote_policy!r}; auto_from_reads")
        quote_policy = AUTO_FROM_READS
    delayed_quote_blocks = section(
        "delayed_quote_blocks_today",
        lambda: _build_delayed_quote_blocks(staged_today, now_utc),
        {"count": 0, "cycle_ids": []},
    )
    session_prep = section(
        "session_prep",
        lambda: _build_session_prep(staged_today, now_utc),
        None,
    )
    rules_due = section(
        "rules_due",
        lambda: _build_rules_due(rules, premium_hints, now_utc),
        [],
    )

    scan_status = scan_rows = None
    if scan_candidates is not None:
        scan_status = section(
            "scan_status", lambda: _as_mapping(
                scan_candidates.get("scan")).get("words"), None)
        scan_rows = section(
            "scan_candidates", lambda: next_run_scan_rows(
                scan_candidates, held=held,
                dispositions=dispositions_from_runs(runs)), [])

    order: dict[str, Any] = {
        "generated_at": now_utc.isoformat(),
        "feedback_generated_at": feedback_generated_at,
        "as_of_last_finalized_cycle": as_of_last_finalized_cycle,
        "pending_staged_candidates": pending,
        # Candidates above keep the short labels.
        "duties": _with_due_detail(duties, now_utc, roll_verdicts),
        "due_forecasts": due_forecasts,
        "unresolvable_forecasts": unresolvable_forecasts,
        "fired_triggers": [
            {k: v for k, v in row.items() if k != "source"}
            for row in fired_triggers
        ],
        "parked_count": len(parked),
        # The whole rows; the host's file lists each id with what it is
        # parked on (runtime/next_run_diet.parked_id_line).
        "do_not_revisit": [
            {k: v for k, v in row.items() if k != "source"}
            for row in do_not_revisit
        ],
        "continuation": continuation,
        "session_prep": session_prep,
        "roll_queue": roll_queue,
        "candidates": candidates,
        "idea_funnel": funnel,
        "open_cards": open_card_rows,
        "open_instructions": open_instruction_rows,
        "book_feed": feed,
        "put_stress_review": (
            "put exposure under stress: review due"
            if feed["put_cash_coverage"] == "short" else
            "put exposure under stress: cash covered"
            if feed["put_cash_coverage"] == "covered" else
            "put exposure under stress: inputs unavailable; review due"
        ),
        "book_stale": book_stale,
        "book_reconcile": book_reconcile,
        "book_events": book_events,
        "settled_by_broker": section(
            "settled_by_broker",
            lambda: _build_settled(_as_mapping(book_feed)), []),
        "fill_observations": fill_observations,
        # The Mac's call check per premium name: can one more call be sold
        # covered (runtime/call_coverage.py)? Words only.
        "premium_hints": [
            {**row, "call_coverage": call_coverage.get(
                row["underlying"], CALL_UNKNOWN),
             # A decision on the assigned stock is on record, a reasoned
             # hold included (_assigned_stock_plans).
             **({"plan_recorded_by": plans[row["underlying"]]}
                if row.get("type") == ASSIGNED_PLAN_HINT
                and row["underlying"] in plans else {})}
            for row in premium_hints
        ],
        "risk_flags": risk_flags,
        # Versioned theses (runtime/theses.py): per name the current
        # version and whether it is stale, and held names that need one.
        **({"theses": thesis_block} if thesis_block is not None else {}),
        # New names kept as research until a thesis decides them
        # (runtime/scan_candidates.py).
        **({"scan_status": scan_status, "scan_candidates": scan_rows}
           if scan_candidates is not None else {}),
        "book_hints_definition": hints_definition,
        "rules_due": rules_due,
        "quote_policy": quote_policy,
        "delayed_quote_blocks_today": delayed_quote_blocks,
        "note": CANDIDATE_NOTE,
        "budget": dict(RUN_BUDGET),
    }
    _set_omissions(order, omissions)
    return order


# ---------------------------------------------------------------------------
# Impure wrapper: gathers from FEEDBACK + the host_staging directory, writes
# ---------------------------------------------------------------------------

def _scan_pending_staged(staging_dir: Path) -> list[dict[str, Any]]:
    """Top-level host_staging/*.json files not yet moved into a processed
    subdirectory (accepted_sources/, accepted_patches/, rejected/) by the
    intake pipeline. Sorted newest-looking filename first (the ``cycle-
    <timestamp>-...`` naming convention sorts lexicographically by time)."""
    if not staging_dir.is_dir():
        return []
    rows = []
    for path in sorted(staging_dir.glob("*.json"), reverse=True):
        if path.name == "FEEDBACK.json":
            continue
        cycle_id = None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            data = None
        if isinstance(data, Mapping):
            cycle_id = data.get("cycle_id")
        rows.append({"name": path.name, "cycle_id": cycle_id})
    return rows


_STAGED_DIRS = (("accepted_sources", "accepted"), ("rejected", "refused"))


def _scan_staged_today(
    staging_dir: Path, now: datetime | None,
) -> list[dict[str, Any]]:
    """Summaries of the candidates staged on today's New York date:
    pending (top-level host_staging/*.json), accepted
    (accepted_sources/) and refused (rejected/). Only the two UTC dates a
    New York date spans are read from the processed directories."""
    if not staging_dir.is_dir():
        return []
    today = _aware(now).astimezone(NY_TZ).date()
    patterns = [
        f"cycle-{day:%Y%m%d}T*.json" for day in (today, today + timedelta(days=1))
    ]
    paths: list[tuple[Path, str]] = [
        (path, "pending") for path in staging_dir.glob("*.json")
        if path.name != "FEEDBACK.json"
    ]
    for name, admission in _STAGED_DIRS:
        directory = staging_dir / name
        if directory.is_dir():
            paths.extend(
                (path, admission) for pattern in patterns
                for path in directory.glob(pattern)
                if not path.name.endswith(".build.json"))
    rows = []
    for path, admission in sorted(paths):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            continue
        if isinstance(data, Mapping):
            rows.append(staged_candidate_summary(data, admission))
    return rows


def accepted_host_sources(
    staging_dir: Path, now: datetime | None = None,
) -> dict[str, dict[str, Any]]:
    """The semantic sources the host wrote for accepted cycles
    (host_staging/accepted_sources/), by cycle id, for cycles started in
    the last NEW_NAME_LOOKBACK plus FUNNEL_WINDOW_DAYS days: the window in
    which a run's subjects can change the new-name slot or the funnel."""
    directory = Path(staging_dir) / "accepted_sources"
    if not directory.is_dir():
        return {}
    since = _aware(now) - NEW_NAME_LOOKBACK - timedelta(
        days=FUNNEL_WINDOW_DAYS)
    found: dict[str, dict[str, Any]] = {}
    for path in sorted(directory.glob("cycle-*.json")):
        starts = _cycle_starts([path.name])
        if (path.name.endswith(".build.json") or not starts
                or starts[0][1] < since):
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            continue
        if isinstance(data, Mapping) and _text(data.get("cycle_id")):
            found[_text(data["cycle_id"])] = dict(data)
    return found


def _stage_agenda_view(data: Mapping[str, Any]) -> Mapping[str, Any]:
    """A canonical input keeps its research agenda only in the
    research_director cognitive stage: lift it to the top level, where the
    semantic source and staged_candidate_summary read it."""
    if data.get("research_agenda") is not None:
        return data
    for stage in map(_as_mapping, _as_list(data.get("cognitive_stages"))):
        agenda = _as_mapping(stage.get("output")).get("research_agenda")
        if (stage.get("stage_id") or stage.get("agent_id")) == \
                "research_director" and isinstance(agenda, Mapping):
            return {**data, "research_agenda": agenda}
    return data


def discovery_facts(
    feedback: Mapping[str, Any],
    records: Sequence[Any] = (),
    accepted_inputs: Sequence[Any] = (),
    host_sources: Mapping[str, Any] | None = None,
    inbox_records: Sequence[Any] = (),
    now: datetime | None = None,
) -> dict[str, Any]:
    """Plain rows the new-name slot and the idea funnel read: per accepted
    input facts (runtime/idea_funnel.run_facts; subjects and research rows
    also from ``host_sources``, the accepted semantic source of the same
    cycle id, ``accepted_host_sources``), FEEDBACK research_inbox leads,
    discovery lead records (journal projections and the inbox),
    dispositioned worker record ids (journal, else FEEDBACK
    worker_research_adoption), opportunity events and the scan-finalist
    panels among ``inbox_records`` (full research_inbox records). A run
    that did the roll census (``roll_run``) never counts toward a skipped
    new_name_slot window."""
    sources = _as_mapping(host_sources)
    runs = []
    for data in _as_list(accepted_inputs):
        if isinstance(data, Mapping):
            summary = staged_candidate_summary(
                _stage_agenda_view(data), "accepted")
            source = _as_mapping(sources.get(_text(data.get("cycle_id"))))
            extra = (staged_candidate_summary(source, "accepted")
                     if source else {})

            def both(key: str) -> list[str]:
                return [*summary[key], *(symbol for symbol in extra.get(
                    key, ()) if symbol not in summary[key])]

            runs.append({**run_facts(
                data, both("subjects"), summary["verified_creates"],
                [source] if source else ()),
                # A roll or queued-roll run never counts toward a skipped
                # new_name_slot window (_slot_starts).
                "roll_run": summary["roll_census"] or bool(
                    extra.get("roll_census")),
                "decided": both("decided")})
    journal = journal_facts(_as_list(records))
    inbox = inbox_leads(_as_mapping(feedback.get("research_inbox")))
    dispositioned = set(journal["dispositioned"]) | {
        _text(_as_mapping(row).get("worker_record_id"))
        for row in _as_list(_as_mapping(
            feedback.get("worker_research_adoption")).get("recent"))}
    discovery_records: dict[str, Any] = {}
    for row in [*journal["discovery_records"], *inbox["discovery_records"]]:
        discovery_records.setdefault(row["record_id"], row)
    return {
        "runs": runs,
        "leads": inbox["leads"],
        "discovery_records": list(discovery_records.values()),
        "dispositioned": sorted(dispositioned - {""}),
        "opportunity_events": journal["opportunity_events"],
        "panels": finalist_panels(_as_list(inbox_records), _aware(now)),
        "leaps_scan": _latest_leaps_scan(
            inbox_records, _as_mapping(feedback.get("research_inbox"))),
        # The new-name slot's done test: a recorded thesis version.
        "thesis_writes": thesis_writes(_as_list(records)),
    }


def write_next_run(
    input_dir: Path | str,
    *,
    feedback: Mapping[str, Any],
    now: datetime | None = None,
    recent_cycle_ids: Sequence[Any] = (),
    book_feed: Mapping[str, Any] | None = None,
    accepted_inputs: Sequence[Any] = (),
    executor_origin: str | None = None,
    records: Sequence[Any] = (),
    history_inputs: Sequence[Any] = (),
    inbox_records: Sequence[Any] = (),
    projection_errors: Sequence[Any] = (),
    coverage_order: Sequence[str] = (),
) -> Path:
    """Write ``host_input/NEXT_RUN.json`` from the just-written FEEDBACK
    payload, alongside it. Mirrors ``write_feedback``'s call shape so
    ``run_host_cycle`` can call both from the same place every pass.
    ``accepted_inputs`` (the accepted input files, oldest first) supply the
    full decision rationales the roll queue is parsed from.
    ``executor_origin`` is the writer's (``--executor-origin``).
    ``records`` (the journal) and ``history_inputs`` (every accepted input,
    else ``accepted_inputs``) feed the new-name slot and the idea funnel;
    ``inbox_records`` (every research_inbox record) its finalist panels.
    ``projection_errors`` (run_host_cycle._projection) names FEEDBACK
    sections that could not be computed this pass; each becomes an
    omission. A duty or attachment step that raises is skipped and named in
    ``omissions`` with its exception type."""
    input_dir = Path(input_dir)
    feedback = feedback if isinstance(feedback, Mapping) else {}
    extra_omissions: list[str] = [
        f"{_text(row.get('section'))}: unavailable this pass "
        f"({_text(row.get('error'))}); unknown, not empty"
        for row in map(_as_mapping, _as_list(projection_errors))
    ]
    late_omissions: list[str] = []

    def step(name: str, fn, default=None, sink=late_omissions):
        try:
            return fn()
        except Exception as error:  # noqa: BLE001 - a bad step must not sink NEXT_RUN
            sink.append(f"{name}: {type(error).__name__}")
            return default
    staging_dir = input_dir.resolve().parent / "host_staging"
    try:
        pending = _scan_pending_staged(staging_dir)
    except OSError as error:
        extra_omissions.append(
            f"pending_staged_candidates: {type(error).__name__}: {error}"
        )
        pending = []
    try:
        staged_today = _scan_staged_today(staging_dir, now)
    except OSError as error:
        extra_omissions.append(f"staged_today: {type(error).__name__}: {error}")
        staged_today = []
    policy, _ = load_quote_policy(input_dir.resolve().parent)
    try:
        discovery = discovery_facts(
            feedback, records, history_inputs or accepted_inputs,
            host_sources=accepted_host_sources(staging_dir, now),
            inbox_records=inbox_records, now=now)
    except Exception as error:  # noqa: BLE001 - advisory section only
        extra_omissions.append(
            f"discovery_facts: {type(error).__name__}: {error}")
        discovery = None

    recent_reasoning = _as_mapping(feedback.get("recent_reasoning"))
    cycles = _as_list(recent_reasoning.get("cycles"))
    last_cycle = _as_mapping(cycles[-1]) if cycles else {}
    strategy_coverage = _as_mapping(feedback.get("strategy_coverage"))
    families_used = _as_mapping(strategy_coverage.get("families_used"))
    families_never_used = _as_mapping(strategy_coverage.get("families_never_used"))
    known_families = sorted(set(families_used) | set(families_never_used))
    decision_cards = _as_list(
        _as_mapping(feedback.get("decision_cards")).get("cards")
    )
    open_cards = [
        row for row in decision_cards
        if isinstance(row, Mapping) and row.get("needs_action")
    ]

    from .passing_strikes import feedback_blocks
    from .theses import work_order_inputs

    from .coordinator_notes import load as load_coordinator_notes

    order = build_work_order(
        now=now,
        coordinator_notes=load_coordinator_notes(Path(input_dir).parent),
        feedback_generated_at=feedback.get("generated_at"),
        as_of_last_finalized_cycle=last_cycle.get("as_of"),
        pending_staged_candidates=pending,
        forecast_items=_as_list(
            _as_mapping(feedback.get("forecast_ledger")).get("items")
        ),
        opportunity_items=_as_list(
            _as_mapping(feedback.get("opportunity_ledger")).get("items")
        ),
        tree_nodes=_as_list(
            _as_mapping(feedback.get("research_tree")).get("nodes")
        ),
        families_used=families_used,
        known_families=known_families,
        host_work_latest=_as_mapping(feedback.get("host_work")),
        recent_cycle_ids=[
            *recent_cycle_ids,
            *(_as_mapping(cycle).get("cycle_id") for cycle in cycles),
        ],
        open_cards=open_cards,
        open_instructions=_as_list(_as_mapping(
            feedback.get("decision_cards")).get("open_instructions")),
        outcome_reviews=_as_mapping(
            _as_mapping(feedback.get("lessons")).get("outcome_reviews")
        ),
        book_feed=book_feed,
        recent_decisions=step(
            "roll_queue_decisions",
            lambda: roll_queue_decisions(accepted_inputs), [],
            sink=extra_omissions),
        staged_today=staged_today,
        quote_policy=policy,
        option_quotes_delayed=step(
            "option_quotes_delayed",
            lambda: option_quotes_delayed(accepted_inputs), False,
            sink=extra_omissions),
        rules=_as_mapping(feedback.get("rules")),
        executor_origin=executor_origin,
        discovery=discovery,
        goals=_as_mapping(feedback.get("goals")),
        theses=step("theses", lambda: work_order_inputs(
            records, now=_aware(now), profile_root=input_dir.resolve().parent,
            passing=feedback_blocks(feedback.get("theses"))),
            None, sink=extra_omissions),
        coverage_order=coverage_order,
        scan_candidates=step("scan_candidates", lambda: scan_view_inputs(
            _as_list(records), inbox_records=_as_list(inbox_records),
            now=_aware(now)), None, sink=extra_omissions),
        last_decision=(
            {
                "cycle_id": last_cycle.get("cycle_id"),
                "status": last_cycle.get("decision"),
                "rationale": last_cycle.get("rationale"),
            }
            if last_cycle else None
        ),
    )
    # docs/CUTOVER_ACTIVATION.md: dated rule changes in force (ids only;
    # FEEDBACK cutover_activation has the words).
    from .cutover_activation import host_view as cutover_host_view
    order["cutover_activation"] = step(
        "cutover_activation", lambda: cutover_host_view(
            _aware(now), input_dir.resolve().parent, words=False),
        None, sink=extra_omissions)
    if extra_omissions:
        _set_omissions(order, [*order.get("omissions", []), *extra_omissions])
    # Operator-approved rule statements (#416 Phase 5, decision_rules.py).
    from .decision_rules import adopted_rules_for_work_order
    order["adopted_rules"] = step(
        "adopted_rules",
        lambda: adopted_rules_for_work_order(feedback.get("rules")), [])
    # The decision ledger (runtime/decision_ledger.py, R9): the acceptance
    # line and the last verdicts from FEEDBACK, one line each.
    from .decision_ledger import next_run_block as ledger_block
    ledger = step("decision_ledger",
                  lambda: ledger_block(feedback.get("decision_ledger")))
    if ledger:
        order["decision_ledger"] = ledger
    # Duty calibration_forecasts (runtime/calibration_forecasts.py).
    from .calibration_forecasts import attach_calibration_duty
    step("calibration_forecasts_duty", lambda: attach_calibration_duty(
        order, feedback.get("forecast_calibration"), now=now))
    # Duty instrument_review (runtime/instrument_reviews.py).
    from .instrument_reviews import attach_instrument_review_duty
    step("instrument_review_duty", lambda: attach_instrument_review_duty(
        order, history_inputs or accepted_inputs, now=now))
    # What only fills headroom stops at TARGET_BYTES (next_run_diet), so
    # the host's file keeps room under MAX_BYTES as the day's duties grow.
    # Mac event-probability feed: added only if it fits, never trims.
    from .event_probabilities import attach_next_run_pointer
    step("event_probabilities", lambda: attach_next_run_pointer(
        order, input_dir.resolve().parent, now=now, max_bytes=TARGET_BYTES))
    # Mac ownership tags (runtime/ownership_tags.py): one line per tagged
    # NEXT_RUN name, added only if it fits, never trims.
    from .ownership_tags import attach_next_run_tags
    step("ownership_tags", lambda: attach_next_run_tags(
        order, input_dir.resolve().parent, now=now, max_bytes=TARGET_BYTES))
    # Per-name memory packets (runtime/memory_packets.py) fill the headroom
    # last, so they never trim another section.
    from .memory_packets import attach_memory_packets
    from .nightly_lessons import load_lesson_book
    from .repair_work import attach_repairs, repair_plans
    step("repair", lambda: attach_repairs(order,
        list(feedback["repair"].values()) if isinstance(feedback.get("repair"), Mapping)
        else repair_plans(input_dir.resolve().parent, records=records, now=_aware(now))))
    lesson_book = step("lesson_book", lambda: load_lesson_book(
        input_dir.resolve().parent, now=_aware(now)))
    # Active nightly lessons naming no ticker reach no packet (#963).
    from .nightly_lessons import standing_lessons
    standing = step("standing_lessons", lambda: standing_lessons(lesson_book),
                    default=[])
    if standing:
        order["standing_lessons"] = standing
    step("memory_packets", lambda: attach_memory_packets(
        order, records, feedback=feedback, now=_aware(now),
        max_bytes=TARGET_BYTES, lesson_book=lesson_book))
    if late_omissions:
        _set_omissions(order, [*order.get("omissions", []), *late_omissions])
    # DQ10 (#416): the whole order is the Mac's read model; the host's file
    # is its host file (runtime/next_run_diet.py), one section per line.
    # Both name what the host's file shed over the cap.
    from .feedback_diet import dumps, read_model_path
    from .held_quantities import redact_published
    host = host_file(order)
    order["omissions"] = list(host.get("omissions") or [])
    # Privacy (#416): no held quantity in the host's file; the read model
    # keeps the raw order.
    host, _replaced = redact_published(host)
    path = input_dir / NEXT_RUN_FILENAME
    model_path = read_model_path(path)
    model_path.parent.mkdir(parents=True, exist_ok=True)
    model_path.write_text(json.dumps(order, indent=2) + "\n", encoding="utf-8")
    path.write_text(dumps(host), encoding="utf-8")
    return path
