"""What the host reads each run: NEXT_RUN without what no run acts on.

DQ10 (#416): host_input/NEXT_RUN.json was about 31 KB, written with
two-space indentation, and its 32 KB cap trimmed do_not_revisit and the
memory packets. The order ``work_order.write_next_run`` builds is written
twice, as FEEDBACK is since R8 (runtime/feedback_diet.py):

- ``host_input/.read_model/NEXT_RUN.json``: the whole order, for the Mac
  (``feedback_diet.load_read_model`` reads it when its generated_at matches
  NEXT_RUN.json's). Git-ignored and never published.
- ``host_input/NEXT_RUN.json``: the host's file, ``host_file(order)``,
  written one top-level section per line with compact JSON inside
  (``feedback_diet.dumps``). It leaves out the Mac's analytics
  (``HOST_OMITTED``) and says static text once, in FEEDBACK
  ``next_run_guide`` (``guide``), instead of in every NEXT_RUN.

The budget (#416, 2026-10-29): the host's file stays under ``MAX_BYTES``
(24,000). On 2026-10-29 the whole order's host view was about 28.9 KB
before the memory packets, and the old cap halved scan_candidates,
do_not_revisit, due_forecasts, open_cards and candidates to fit: the host
lost due forecasts and open cards it had to act on. Now:

- Static text goes to FEEDBACK ``next_run_guide`` and the host's file
  points to it by id: the ``work_order.DUE_DETAIL`` of roll_run,
  session_prep, daily_risk_digest, new_name_slot and thesis_refresh, the
  calibration duty's label and question, a due thesis_review's steps
  (``theses.review_label``) and a due chain_read's quoting steps
  (``work_order.CHAIN_READ_STEPS``), the candidate
  ranking ``note`` and ``theses.note`` (each keeps a short form with its
  safety words: price no premium row, no new premium without a current
  thesis, never a put on a new name before its thesis, stage only what
  mac_verdicts says is best, from regular-session quotes as quote_policy
  allows, a draft is never rejected for being unreadable and prose
  rejects nothing, never stage from a chain read). Other dynamic labels
  (thesis_recheck, a due instrument_review) stay whole. A done duty leaves
  out its due_at, mac_verdicts and (but for roll_run, which a queued roll
  points to) its label. The roll_run verdict lines say the words every
  whole line shares once (``mac_verdicts_all``); still over the cap with
  every sheddable section shed, they go to their short form from the last
  (least risk) up and are then cut from the last, each named in
  ``omissions`` (round 4: never a whole name cut silently), but only when
  that reaches the cap: a file that goes over it anyway keeps every verdict
  whole (#909). The guide's note, theses and calibration
  entries say only what the short forms, prompts/host-task.md and other
  FEEDBACK sections (theses.what_this_means,
  forecast_calibration.what_this_means) do not (FEEDBACK was at 95% of its
  cap on 2026-10-29); the whole texts stay in the read model.
- Repeated keys and labels are compacted (``guide()["reading"]`` says
  how): a thesis version shows its stale reason only when stale, a
  thesis_needed row its why and exposure only when they say more than "no
  thesis" and none, a version or thesis_needed row its results words only
  when known, a draft row its draft_id only when its path does not name
  it, the roll verdicts say once what every line shares (the fit and
  horizon, dividends and funding, the model roll and close call words), a
  candidate reason equal to an earlier one's points to it, a last
  decision rationale that starts the session prep text says so, a card's
  or instruction's passing_strikes line equal to its
  thesis version's says so, a scan candidate's default next step and an
  inactive cutover revision's words are left to FEEDBACK, an open
  instruction leaves out the Mac's last_evidence_cycle_id, a duty
  candidate points to its duties row and an opportunity candidate to the
  note's ordering.
- Optional information and the memory packets (the only filler) are added
  last and only up to ``TARGET_BYTES`` (22,500), so the file keeps real
  headroom under the cap as the day's duties grow.
- Over the cap, sections are left out whole in ``SHED_ORDER`` (the filler
  first, then the Mac's history and display; FEEDBACK and the read model
  keep each one), then any that fits again once the rest are out is put
  back (2026-10-30: all five went though two were enough), each named in
  ``omissions`` as ``"<section>: shed to fit <cap>-byte cap"``, or, for a
  section the host's FEEDBACK carries (``FEEDBACK_HOME``, every one but
  the filler), ``"<section>: in FEEDBACK [<where>]"``: ``omission_sections``
  counts that as moved, not shed, only while FEEDBACK has the section (ops/decision_quality
  DQ10 gives it the host's FEEDBACK). A section the host acts on (``NEVER_SHED``: duties
  with their detail and roll verdicts, open_instructions, open_cards,
  due_forecasts, theses, fired_triggers, decision_ledger, continuation and
  the rest) is never shed or trimmed: when the file is still over the cap
  it is written whole with an ``"over <cap>-byte cap after shedding"``
  omission. ops/decision_quality DQ10 and the brain report read
  ``omission_sections`` and name any shed section, any actionable section
  an older file dropped and an over-cap file.

``do_not_revisit``: one line per parked trigger, ``"<id> (parked on
<words>, until <date>)"``, the form the US session already used (quota
review 2026-10-28, finding 16: what it is parked on, never the id alone).
The full rows with their conditions are in the read model; FEEDBACK
opportunity_ledger research_state.review_triggers has the conditions, and a
trigger that fires comes back whole in ``fired_triggers``.
``adopted_rules``: rule_id, statement and any flagged cycles needing a
justification line; version, action and approved_at are in FEEDBACK
rules.approved. ``idea_funnel`` and ``memory_citations_7d`` (the Mac's
7-day counts) and ``delayed_quote_blocks_today`` (the operator's count) are
in the read model only.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Any, Mapping, Sequence

from .execution_preferences import LEG_READ_POINTER, QUOTE_RULE
from .feedback_diet import dumps

# DQ10 (#416): the host's file stays under MAX_BYTES (24,000 bytes, under
# the 24 KB of ops/decision_quality NEXT_RUN_MAX_BYTES); what only fills
# headroom stops at TARGET_BYTES. work_order.MAX_BYTES is this one.
MAX_BYTES = 24_000
TARGET_BYTES = 22_000

# Section -> why the host's file leaves it out.
HOST_OMITTED: dict[str, str] = {
    "idea_funnel": "the Mac's 7-day idea counts",
    "memory_citations_7d": "the Mac's 7-day memory citation counts",
    "delayed_quote_blocks_today": (
        "the operator's read-side count of today's US-session runs that "
        "staged nothing on delayed quotes"),
}
# Shed only while the host's file is over the cap, whole and in this order:
# the filler and optional information first, then the Mac's history and
# display. FEEDBACK or the read model keeps each one.
FILLER: tuple[str, ...] = (
    "memory_packets", "ownership_tags", "event_probabilities",
)
SHED_ORDER: tuple[str, ...] = (
    *FILLER,
    # The Mac's reconciliation and fill diagnostics: never a lifecycle row.
    "book_reconcile", "fill_observations",
    # Standing nightly lessons (#963); FEEDBACK lessons.standing has them.
    "standing_lessons",
    # Revisions by id; FEEDBACK cutover_activation has the words.
    "cutover_activation",
    # New-name research; the new_name_slot duty keeps its suggestions.
    "scan_status", "scan_candidates",
)
# Where the host's FEEDBACK carries a section the file leaves out over the
# cap (DQ10, 2026-10-30): its omission line says so, and DQ10 counts it as
# moved, not shed, only while FEEDBACK has it. Every section in SHED_ORDER
# outside the filler has a home, so none is cut without one.
FEEDBACK_HOME: dict[str, str] = {
    "book_reconcile": "book_reconcile",
    "fill_observations": "fill_observations",
    "standing_lessons": "lessons.standing",
    "cutover_activation": "cutover_activation",
    "scan_status": "scan_candidates.scan",
    "scan_candidates": "scan_candidates",
}
# What a run acts on, or a safety word it reads: never shed or trimmed.
NEVER_SHED: tuple[str, ...] = (
    "generated_at", "feedback_generated_at", "as_of_last_finalized_cycle",
    "pending_staged_candidates", "duties", "due_forecasts",
    "unresolvable_forecasts",
    "fired_triggers", "parked_count", "do_not_revisit", "continuation",
    "session_prep", "roll_queue", "candidates", "open_cards",
    "open_instructions", "book_feed", "book_stale", "book_events",
    "put_stress_review",
    "settled_by_broker",
    "premium_hints", "risk_flags", "theses", "book_hints_definition",
    "rules_due", "quote_policy", "note", "budget", "omissions",
    "adopted_rules", "decision_ledger", "repair",
)
SHED_LINE = "{key}: shed to fit {cap}-byte cap"
# Short on purpose: NEXT_RUN sits at its cap, and a longer line than the
# shed one it replaces can push a roll verdict out (host_file).
MOVED_LINE = "{key}: in FEEDBACK{home}"
_MOVED = ": in FEEDBACK"
OVER_CAP = "over {cap}-byte cap after shedding"
OVER_CAP_LINE = (
    OVER_CAP + ": every section the host acts on kept whole (largest: "
    "{largest})")
ADOPTED_RULE_KEEP = ("rule_id", "statement")
RULE_STATEMENT_REF = "FEEDBACK rules.approved, same rule_id"
# A duty candidate's reason that only repeats its duties label, past this
# length, points to the duties row instead.
DUTY_REASON_MAX_CHARS = 80
DUTY_REASON_POINTER = "Due now: duty {id}; its duties label says what it asks."

# FEEDBACK next_run_guide: static text NEXT_RUN points to by id.
GUIDE_SECTION = "next_run_guide"
GUIDE_DUTIES = "duties"
_GUIDE = f"FEEDBACK {GUIDE_SECTION}"


def _duty_ref(duty_id: str) -> str:
    return f"as {_GUIDE}.{GUIDE_DUTIES}.{duty_id} says"


_LEGACY_STRESS_POINTER = (
    ": at your own regular-session start, even cached upcoming, "
    f"live BUY-to-close review {_duty_ref('stress_close')}; "
    "no chat approval, never transmit or BUY_TO_OPEN; no stock sale")
_LEGACY_ROLL_HEAD = (
    f": census {_duty_ref('roll_run')}; stage the best choice by numbers, "
    "roll or close, not an echo of his preference")

# What replaces work_order.DUE_DETAIL[id] at the end of a duty label.
DETAIL_POINTERS: dict[str, str] = {
    "stress_close": (
        ": regular open, cached upcoming; "
        "FEEDBACK next_run_guide.duties.stress_close; "
        "no chat approval; never transmit/BUY_TO_OPEN; no stock sale"),
    "roll_run": (
        f": {_duty_ref('roll_run')}; stage the best choice by numbers, roll or close; not an echo"
        + LEG_READ_POINTER + ", from regular-session bid/ask as "
        "quote_policy allows " + QUOTE_RULE),
    "session_prep": f": {_duty_ref('session_prep')}",
    "daily_risk_digest": f": {_duty_ref('daily_risk_digest')}",
    "new_name_slot": f". Lead lines and panels {_duty_ref('new_name_slot')}",
    "thesis_refresh": (
        ". Off-hours first, before the new-name slot, leads, open "
        "opportunities and a carried next_step; a results update and the "
        f"rest {_duty_ref('thesis_refresh')}; never a sell price or strike"),
}
CALIBRATION_SHORT = (
    "Calibration, optional: register only with a stated reason to deviate "
    f"from the base rate, {_duty_ref('calibration_forecasts')}")
NOTE_FULL = (
    "US session: the due roll run, the next queued roll, the due chain "
    "read, then premium rows (facts while new premium is paused: price "
    "none). Other hours: due session prep > due thesis_refresh > due "
    "duty > due forecast > outcome review > fired "
    "trigger > open opportunity > exploration. A suggestion, not merit: "
    f"say why if you pick differently. The rest: {_GUIDE}.note; how this "
    f"file reads: {_GUIDE}.reading.")
NOTE_SHORT = (
    "New premium paused: price none. "
    f"Work order: {_GUIDE}.note; how this file reads: {_GUIDE}.reading.")
OPPORTUNITY_ORDER_SHORT = "next in the note's open-opportunity order."
# The Mac's own bookkeeping on an open instruction (FEEDBACK
# decision_cards instruction_states keeps it).
OPEN_INSTRUCTION_HISTORY = ("last_evidence_cycle_id",)
THESES_NOTE_FULL = (
    f"{_GUIDE}.theses says how to read these rows and their deadline "
    "facts; the row order only fits the budget. A name with no current "
    "thesis gets no new premium; where no strike passes, do not sell there; "
    "without a chain read, read the chain first. No chat approvals: stage "
    "justified actions, never transmit; IBKR actions are his verdicts. "
    "Hold/nothing is information, repeated only after a version or action "
    "change. Never request a risk-page read acknowledgment.")
THESES_NOTE_SHORT = (
    f"No current thesis: no new premium. {_GUIDE}.theses.")
PASSING_SAME = "as in theses.versions"
# 2026-10-30 15:57Z: the host's file was 24,957 bytes after shedding, over
# its cap: these say once what repeated or static text said many times.
# A candidate whose reason repeats the one before it.
SAME_REASON = "as {id}"
_SAME_REASON = re.compile(r"as [\w.:-]+")
# A due thesis_review's label (theses.review_label) keeps its draft, path
# and safety words; its steps are in the guide.
REVIEW_SHORT = (
    "review thesis draft {draft_id} for {symbol}: open {where}; check it, "
    "then adopt or reject it " + _duty_ref("thesis_review")
    + " (verdict rejected or adopted; other words are "
    "thesis_draft_review_row_ignored and do not reject; unreadable: "
    "draft_unreadable, never a rejection; prose alone rejects nothing); "
    "one name per run, never a sell price or strike")
# A due chain_read's quoting steps (work_order.CHAIN_READ_STEPS).
CHAIN_READ_SHORT = (
    ", then quote the stock and the listed strike nearest each of calls "
    "and puts " + _duty_ref("chain_read")
    + " (each IBKR call with its exact response); never stage from it")
# A done duty shows its id, status, done_by and result; the read model
# keeps its label, due_at and a done roll run's mac_verdicts (a queued roll
# candidate quotes its own verdict). A done roll_run keeps its label: the
# queued roll candidate points to it for where the queue's lines go.
DONE_LEFT_OUT = ("label", "due_at", "mac_verdicts")
DONE_LABEL_KEPT = ("roll_run",)
# roll_run mac_verdicts: words every line repeats are said once.
VERDICTS_ALL = "mac_verdicts_all"
_VERDICT_BASES = (("; dividends: ", "; funding "), ("; funding ", "; quotes: "))
# A whole verdict line past what fits is said in its short form
# (host_file); the words its short form cuts start at the first of these.
_VERDICT_DETAIL = ("; dividends: ", "; funding ", "; quotes: ")
SHORT_FORM = "; short form)"
VERDICTS_SHORT_LINE = ("mac_verdicts: {count} due options in short form "
                       "({names}): verdict, values and roll terms only")
_SHORT_NOTE = re.compile(r"mac_verdicts: \d+ due options in short form ")
_CUT_NOTE = re.compile(
    r"mac_verdicts: (\d+) due options cut to fit \((.*)\); "
    r"(?:stage none of them this run|verify their reads before staging)$")
VERDICTS_CUT_LINE = ("mac_verdicts: {count} due options cut to fit "
                     "({names}); verify their reads before staging")
# The longest omission line (work_order._set_omissions clips at the same
# length); a cut note is split into lines of this length, never clipped.
OMISSION_CHARS = 240
MODEL_ROLL_SHORT = "model roll"
CLOSE_CALL_SHORT = "close call"
# "(<version id>, <fit> to <horizon>: " in a verdict line.
_VERDICT_FIT = re.compile(r"\((thesis:[^,()]+), ([a-z ]+ to \d{4}-\d{2}-\d{2}): ")
# continuation.last_decision_rationale that is the start of the session
# prep text (the prep run's own rationale).
PREP_SAME = "the start of session_prep.text"
# FEEDBACK next_run_guide.note, .theses and the calibration duty: only what
# the NEXT_RUN short forms, prompts/host-task.md (WORK ORDER, PREMIUM
# ENGINE, THESES) and FEEDBACK (theses.what_this_means,
# forecast_calibration.what_this_means) do not already say. The whole
# texts (work_order.CANDIDATE_NOTE, theses.NEXT_RUN_NOTE,
# calibration_forecasts.DUTY_LABEL) stay in the read model.
GUIDE_NOTE = (
    "US regular session (09:30-16:00 New York): only the note's work, in "
    "its order; the due roll run includes any early_assignment_risk puts, "
    "at any expiry; the chain read is read only; one premium row per "
    "premium_hints name not yet priced or decided in today's US-session "
    "runs, calls_only under a risk flag (a veto check only) or "
    "book_feed.put_cash_coverage not covered. Off-hours, a due "
    "thesis_refresh is the run's underlying, after only a due session "
    "prep; an outcome review "
    "is one lesson added to a full review; open opportunities rank by "
    "lifecycle state, then fewer attempts. The ranking is from durable "
    "state alone: say why in decision.rationale (host_work.focus in a "
    "focused run).")
GUIDE_THESES = (
    "Fields: FEEDBACK theses.what_this_means; what a run does with them: "
    "host-task THESES. last_results or next_results unknown: check a "
    "results date before relying on the thesis. latest_verdict is the "
    "operator's latest verdict on the name: a sale like one he rejected "
    "needs a version written after it that treats his words in "
    "operator_views. passing_strikes: where no strike passes, do not sell "
    "there; with no chain read, read the chain first (duties chain_read "
    "asks for it in the US session). operator_view_comparison: both pass "
    "until active; then EVs, agree/differs, no view veto. "
    "thesis_needed facts: refresh_due_by, "
    "the 5th US trading day after the last results with no version since "
    "(DQ11); overdue_days, trading days past it; results_in_trading_days. "
    "Reason the order from them: the row order only fits the size budget "
    "(overdue first, oldest first, never cut; then refresh due; then "
    "results within 10 trading days; then the rest). "
    "thesis_needed_not_shown counts the held names needing one left out. "
    "duties.thesis_refresh names the first name and its path, sources and "
    "prior_rejection.")
# 2026-10-30 (cycle-20261030T020157Z-qzjoutcome2): IBKR named positions
# only by contract_description, buildAccountEvidence needs a symbol, and
# the held names were left out of the attention projection. The helper
# cannot carry the derivation: prompts/host-task.md, which embeds it, is at
# its 25,000-byte cap. Its call site points here (15:52Z the roll census
# still sent no row: the brief said "referenced" and nothing more). IBKR's
# position rows carry contract_description, asset_class, position,
# market_value and contract_id, never a symbol, side or weight.
GUIDE_POSITIONS = (
    "buildAccountEvidence portfolio.positions, the attention rows: one per "
    "held position this run names (its research, decision, opportunity "
    "updates or leads; a roll census names each due option and the shares "
    "under it), at most 25, from this run's IBKR positions read; [] only "
    "when it names none, never for want of a field. From each IBKR row: "
    "symbol = the underlying ticker contract_description starts with, upper "
    "case, without a .OLD suffix: the words before an exchange (@AMEX), a "
    "venue word (IBIS) or the option's expiry, strike and right (XYZ from "
    "\"XYZ Jan15'27 50 PUT @AMEX\", \"XYZ @IBIS\" or \"XYZ IBIS Dec18'26 52 "
    "PUT @EUREX\"; never the strike or expiry); asset_class as IBKR gives "
    "it; side long when position is above 0, else short; weight_pct = "
    "|market_value| as a percent of net liquidation; conid = contract_id. No "
    "other key (never quantity, price or value).")
GUIDE_CALIBRATION = (
    "Optional: register as FEEDBACK forecast_calibration.what_this_means "
    "and forecast_calibration.templates say (IBKR last or SEC XBRL, target "
    "5 to 30 days out, "
    "one per subject), only with a stated reason to deviate from the base "
    "rate; each thesis states the base rate and that reason.")
NO_THESIS = "no thesis"
# A thesis_needed row's results words left out when unknown (the deadline
# facts took their bytes, 2026-10-30); theses.UNKNOWN_RESULTS.
RESULTS_WORDS = ("last_results", "next_results")
UNKNOWN_RESULTS = "unknown"

# What a parked trigger waits for, from its condition (parked_on).
_PARKED_ON_EVENT = re.compile(
    r"\b(?:results?|earnings|reports?|10-[KQ]|filings?|files|publish\w*"
    r"|release[sd]?|disclos\w*|guidance|announce\w*|dividends?|meeting"
    r"|sessions?)\b", re.IGNORECASE)
_PARKED_ON_QUOTE = re.compile(
    r"\b(?:quotes?|chains?|bid|ask|spreads?|snapshots?|greeks|iv"
    r"|open[- ]interest|market data|liquidity|displayed size|frozen)\b",
    re.IGNORECASE)


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, list) else []


@lru_cache(maxsize=1)
def _static() -> dict[str, Any]:
    """The static texts the host's file points to (imported late: the
    builders import this module)."""
    from .calibration_forecasts import DUTY_LABEL as CALIBRATION_LABEL
    from .calibration_forecasts import SUGGESTION_QUESTION
    from .scan_candidates import next_step as scan_next_step
    from .theses import NEXT_RUN_NOTE, PRIOR_NEXT_RUN_NOTE
    from .theses import review_label
    from .work_order import (
        CANDIDATE_NOTE, CHAIN_READ_STEPS, DUE_DETAIL, OPPORTUNITY_ORDER)

    return {
        "detail": {key: DUE_DETAIL[key] for key in (*DETAIL_POINTERS, "risk_followthrough")},
        "chain_steps": CHAIN_READ_STEPS,
        "review_steps": review_label(
            "<draft_id>", "<symbol>", "the draft's path"),
        "calibration_label": CALIBRATION_LABEL,
        "question": SUGGESTION_QUESTION,
        "scan_next_step": scan_next_step({"status": "none"}),
        "theses_notes": (NEXT_RUN_NOTE, PRIOR_NEXT_RUN_NOTE),
        "note": CANDIDATE_NOTE,
        "opportunity_order": OPPORTUNITY_ORDER,
    }


def guide() -> dict[str, Any]:
    """FEEDBACK ``next_run_guide``: the static text the host's NEXT_RUN
    says once here, by id (``duties.<duty id>``, ``note``, ``theses``), and
    how to read the compacted file (``reading``)."""
    static = _static()

    def detail(text: str) -> str:
        return text.lstrip(":. ").strip()

    return {
        "rule": (
            "NEXT_RUN says this static text once, here: a label or note "
            f"that points to {_GUIDE}.<id> asks exactly what that entry says "
            "(runtime/next_run_diet.py)."),
        "reading": (
            "Keys NEXT_RUN leaves out mean their usual value. A "
            "do_not_revisit marker (event), (quote), (event, quote) or "
            "(evidence) means parked on that kind of trigger; until keeps "
            "its date. An adopted_rules statement pointing to FEEDBACK "
            "rules.approved is that same rule_id's complete statement. A "
            "theses.versions row shows a reason only when stale is true. A "
            f"theses.thesis_needed row's why is \"{NO_THESIS}\" and its "
            "exposure none unless shown; a versions or thesis_needed row's "
            f"last_results and next_results are {UNKNOWN_RESULTS} unless "
            "shown. A done duty leaves out its due_at, mac_verdicts (a "
            "queued roll candidate quotes its own) and, but for roll_run, "
            "its label. roll_run "
            f"{VERDICTS_ALL} holds words every mac_verdicts line shares "
            f"(\"{MODEL_ROLL_SHORT}\" or \"{CLOSE_CALL_SHORT}\" in a line is "
            "the one it describes). A theses.drafts row without draft_id: "
            "the file name its path ends with, less the json extension. A "
            f"candidate reason \"{SAME_REASON.format(id='<id>')}\" is that "
            "candidate's reason word for word. continuation's "
            f"last_decision_rationale \"{PREP_SAME}\" is that text's "
            "start. A passing_strikes "
            f"\"<version_id>: {PASSING_SAME}\" is that version's "
            "passing_strikes line. A FEEDBACK scan_candidates row without "
            f"next_step: {static['scan_next_step']}. A calibration "
            "suggestion without a "
            f"question asks {_GUIDE}.duties.calibration_forecasts' question "
            "for its "
            "subject and target_at. cutover_activation names revisions not "
            "in force by id; FEEDBACK cutover_activation has the words. "
            "open_instructions rows leave out the Mac's last_evidence_cycle_id "
            "(FEEDBACK decision_cards keeps it). stress_close recommendation.options "
            "\"as duty.options\" is that same duty's complete options list, "
            "in the same order; a different recommendation list stays inline. "
            "An opportunity candidate "
            "\"next in the note's open-opportunity order\" is next in the "
            "Mac's fixed state and attempt ordering, not a judgment of "
            "closeness to resolution. A "
            f"section NEXT_RUN leaves out over its {MAX_BYTES}-byte cap is "
            "named in its omissions as \"<section>: in FEEDBACK [<where>]\": "
            "look there. A section a run "
            "acts on is never left out or trimmed, but for roll_run's "
            f"mac_verdicts over the cap: a line ending \"{SHORT_FORM}\" has "
            "no fit, dividends, funding or quotes words, and an option cut "
            "to fit is named in omissions (\"verify their reads before "
            "staging\")."),
        # What the short NEXT_RUN note and theses.note leave out, and
        # neither prompts/host-task.md nor FEEDBACK says elsewhere.
        "note": NOTE_FULL + " " + GUIDE_NOTE,
        "theses": THESES_NOTE_FULL + " " + GUIDE_THESES,
        "positions": GUIDE_POSITIONS,
        GUIDE_DUTIES: {
            "risk_followthrough": detail(static["detail"]["risk_followthrough"]),
            "stress_close": detail(static["detail"]["stress_close"]),
            "roll_run": detail(static["detail"]["roll_run"]),
            "session_prep": detail(static["detail"]["session_prep"]),
            "daily_risk_digest": detail(static["detail"]["daily_risk_digest"]),
            "new_name_slot": detail(static["detail"]["new_name_slot"]),
            "thesis_refresh": detail(static["detail"]["thesis_refresh"]),
            "thesis_review": static["review_steps"],
            "chain_read": detail(static["chain_steps"]),
            "calibration_forecasts": (
                GUIDE_CALIBRATION + " Each suggestion asks: "
                + static["question"].format(
                    subject="<subject>",
                    day="<target_at's New York date>")),
        },
    }


def parked_on(row: Mapping[str, Any]) -> str:
    """``quote``, ``event``, ``event, quote`` or ``evidence``: what a parked
    row's condition waits for. ``quote`` is a live quote or chain read
    (quote availability, chain quality); ``event`` a dated or scheduled
    event (a trigger date, results, a filing, a session)."""
    condition = _text(row.get("condition"))
    words = [word for word, hit in (
        ("event", row.get("trigger_date") is not None
         or _PARKED_ON_EVENT.search(condition) is not None),
        ("quote", _PARKED_ON_QUOTE.search(condition) is not None)) if hit]
    return ", ".join(words) or "evidence"


def parked_id_line(row: Mapping[str, Any]) -> Any:
    """A do_not_revisit line: ``<id> (<words>)``, with ``, until
    <date>`` when the trigger has a date."""
    identifier = row.get("id")
    if not identifier:
        return identifier
    until = _text(row.get("trigger_date"))[:10]
    return (f"{identifier} ({parked_on(row)}"
            + (f", until {until}" if until else "") + ")")


def _adopted_rule(rule: Any) -> Any:
    if not isinstance(rule, Mapping):
        return rule
    kept = {key: rule[key] for key in ADOPTED_RULE_KEEP if key in rule}
    if len(_text(kept.get("statement"))) > DUTY_REASON_MAX_CHARS:
        kept["statement"] = RULE_STATEMENT_REF
    flagged = rule.get("flagged_cycles_needing_justification")
    if flagged:
        kept["flagged_cycles_needing_justification"] = flagged
    return kept


def _candidates(candidates: Any, duties: Any) -> Any:
    """A duty candidate whose reason is only ``Due now: <label>.`` (the
    short label its duties row starts with), past
    ``DUTY_REASON_MAX_CHARS``, points to that row; a reason word for word
    as an earlier candidate's is ``as <its id>``."""
    if not isinstance(candidates, list):
        return candidates
    labels = {
        duty.get("id"): duty.get("label") for duty in duties or ()
        if isinstance(duty, Mapping) and isinstance(duty.get("label"), str)}
    order_tail = _static()["opportunity_order"]
    rows = []
    # A reason word for word as an earlier candidate's points to it.
    first: dict[str, Any] = {}
    for row in candidates:
        original = _text(row.get("reason")) if isinstance(
            row, Mapping) else ""
        if (isinstance(row, Mapping) and row.get("kind") == "opportunity"
                and _text(row.get("reason")).endswith(order_tail)):
            reason = _text(row.get("reason"))
            row = {**row, "reason": reason[:-len(order_tail)]
                   + OPPORTUNITY_ORDER_SHORT}
        if isinstance(row, Mapping) and row.get("kind") == "duty":
            reason, label = _text(row.get("reason")), labels.get(row.get("id"))
            said = reason.removeprefix("Due now: ").removesuffix(".")
            if (len(reason) > DUTY_REASON_MAX_CHARS and label and said
                    and reason == f"Due now: {said}."
                    and label.startswith(said)):
                row = {**row, "reason": DUTY_REASON_POINTER.format(
                    id=row.get("id"))}
        if (isinstance(row, Mapping) and original
                and not _SAME_REASON.fullmatch(original)):
            if original in first:
                row = {**row, "reason": SAME_REASON.format(
                    id=first[original])}
            elif _text(row.get("id")):
                first[original] = row["id"]
        rows.append(row)
    return rows


def _verdicts(duty: Mapping[str, Any]) -> Mapping[str, Any]:
    """roll_run ``mac_verdicts`` with the dividends and funding words
    every line repeats, and the model roll's basis, said once in
    ``mac_verdicts_all``; a single line or differing words stay whole."""
    lines = duty.get("mac_verdicts")
    if not isinstance(lines, list) or len(lines) < 2 or not all(
            isinstance(line, str) for line in lines):
        return duty
    from .roll_verdicts import CLOSE_CALL, MODEL_ROLL

    said: list[str] = []
    # Whole lines only: a short-form line (roll_verdicts.short_line) has
    # neither the fit words nor the basis.
    fits = [_VERDICT_FIT.search(line) for line in lines]
    found = [fit for fit in fits if fit]
    if len(found) > 1 and len({fit.group(2) for fit in found}) == 1:
        lines = [line.replace(fit.group(0), f"({fit.group(1)}: ", 1)
                 if fit else line for line, fit in zip(lines, fits)]
        said.append(found[0].group(2))
    # The dividends words and the funding words, each said once when every
    # whole line has the same.
    for start, end in _VERDICT_BASES:
        bases = []
        for line in lines:
            i = line.find(start)
            j = line.find(end, i + 1) if i >= 0 else -1
            bases.append(line[i:j] if j > i else None)
        named = [basis for basis in bases if basis]
        if len(named) > 1 and all(basis == named[0] for basis in named):
            lines = [line.replace(named[0], "", 1) for line in lines]
            said.append(named[0].removeprefix("; "))
    for whole, short in ((MODEL_ROLL, MODEL_ROLL_SHORT),
                         (CLOSE_CALL, CLOSE_CALL_SHORT)):
        if sum(whole in line for line in lines) > 1:
            lines = [line.replace(whole, short) for line in lines]
            said.append(short + ": " + whole.removeprefix(
                short).lstrip(", ").removeprefix("(").rstrip(")"))
    if not said:
        return duty
    # A view diet again (idempotent) keeps what an earlier pass said once.
    earlier = _text(duty.get(VERDICTS_ALL)).removeprefix("every line: ")
    said = [*(earlier.split("; ") if earlier else []), *said]
    out: dict[str, Any] = {}
    for key, value in duty.items():
        if key == VERDICTS_ALL:
            continue
        out[key] = lines if key == "mac_verdicts" else value
        if key == "mac_verdicts":
            out[VERDICTS_ALL] = "every line: " + "; ".join(
                dict.fromkeys(said))
    return out


def _review_label(duty: Mapping[str, Any]) -> str | None:
    """A thesis_review label that is ``theses.review_label``'s, short."""
    from .theses import review_label

    draft_id, symbol = _text(duty.get("draft_id")), _text(duty.get("symbol"))
    head = f"review thesis draft {draft_id} for {symbol}: open "
    label = duty["label"]
    if not (draft_id and symbol and label.startswith(head)):
        return None
    where = label[len(head):].split("; if it cannot be opened", 1)[0]
    if label != review_label(draft_id, symbol, where):
        return None
    return REVIEW_SHORT.format(draft_id=draft_id, symbol=symbol, where=where)


def _duty(duty: Any) -> Any:
    if isinstance(duty, Mapping) and duty.get("id") == "risk_followthrough":
        return {"id": duty["id"], "status": duty.get("status"),
                "label": "See FEEDBACK next_run_guide"}
    if not isinstance(duty, Mapping) or not isinstance(
            duty.get("label"), str):
        return duty
    if duty.get("id") == "stress_close":
        from .stress_close import OPTIONS_REF

        plan = duty.get("recommendation")
        if (isinstance(plan, Mapping) and isinstance(duty.get("options"), list)
                and plan.get("options") == duty["options"]):
            duty = {**duty, "recommendation": {**plan, "options": OPTIONS_REF}}
    if duty.get("status") == "done":
        duty = {key: value for key, value in duty.items()
                if key not in DONE_LEFT_OUT
                or (key == "label" and duty.get("id") in DONE_LABEL_KEPT)}
        if "label" not in duty:
            return duty
    static = _static()
    duty_id, label = duty.get("id"), duty["label"]
    if duty_id == "stress_close":
        label = label.replace("Re-price the Mac's stressed-exposure put closes",
                              "Stress-close pricing", 1)
        if label.endswith(_LEGACY_STRESS_POINTER):
            label = label[:-len(_LEGACY_STRESS_POINTER)] + DETAIL_POINTERS[duty_id]
        if label != duty["label"]:
            duty = {**duty, "label": label}
    elif duty_id == "roll_run":
        label = label.replace("Expiring in-the-money short options roll (whole book)",
                              "Book roll census", 1)
        label = label.replace(_LEGACY_ROLL_HEAD,
                              f": {_duty_ref('roll_run')}; stage the best choice by numbers, roll or close; not an echo", 1)
        if label != duty["label"]:
            duty = {**duty, "label": label}
    detail = static["detail"].get(duty_id)
    if detail and label.endswith(detail):
        return _verdicts({**duty, "label": label[:-len(detail)]
                          + DETAIL_POINTERS[duty_id]})
    if duty_id == "thesis_review" and (short := _review_label(duty)):
        return {**duty, "label": short}
    if duty_id == "chain_read" and static["chain_steps"] in label:
        return {**duty, "label": label.replace(
            static["chain_steps"], CHAIN_READ_SHORT, 1)}
    if duty_id == "calibration_forecasts":
        out = dict(duty)
        if label == static["calibration_label"]:
            out["label"] = CALIBRATION_SHORT
        if isinstance(duty.get("suggestions"), list):
            out["suggestions"] = [_suggestion(row, static["question"])
                                  for row in duty["suggestions"]]
        return out
    return _verdicts(duty) if duty_id == "roll_run" else duty


def _suggestion(row: Any, question: str) -> Any:
    """A calibration suggestion without its question when the question is
    the duty's own for its subject and target_at (New York date)."""
    if not isinstance(row, Mapping) or "question" not in row:
        return row
    from .calibration_forecasts import NEW_YORK
    from .timestamps import parse_iso_timestamp

    target = parse_iso_timestamp(row.get("target_at"))
    if target is None or target.tzinfo is None:
        return row
    asked = question.format(subject=row.get("subject"),
                            day=target.astimezone(NEW_YORK).date().isoformat())
    if row["question"] != asked:
        return row
    return {key: value for key, value in row.items() if key != "question"}


def _theses(block: Any) -> Any:
    if not isinstance(block, Mapping):
        return block
    out = dict(block)
    if out.get("note") in _static()["theses_notes"]:
        out["note"] = THESES_NOTE_SHORT
    if isinstance(block.get("versions"), list):
        out["versions"] = [
            {key: value for key, value in row.items()
             if not (key == "reason" and value is None
                     and row.get("stale") is False)
             and not (key in RESULTS_WORDS and value == UNKNOWN_RESULTS)}
            if isinstance(row, Mapping) else row
            for row in block["versions"]]
    if isinstance(block.get("drafts"), list):
        out["drafts"] = [
            {key: value for key, value in row.items() if key != "draft_id"}
            if isinstance(row, Mapping) and _text(row.get("draft_id"))
            and _text(row.get("path")).endswith(f"/{row['draft_id']}.json")
            else row
            for row in block["drafts"]]
    if isinstance(block.get("thesis_needed"), list):
        out["thesis_needed"] = [
            {key: value for key, value in row.items()
             if not (key == "why" and value == NO_THESIS)
             and not (key == "exposure" and value == [])
             and not (key in RESULTS_WORDS and value == UNKNOWN_RESULTS)}
            if isinstance(row, Mapping) else row
            for row in block["thesis_needed"]]
    return out


def _same_passing(rows: Any, theses: Any) -> Any:
    """A row's ``passing_strikes`` that repeats its thesis version's line
    says so instead."""
    if not isinstance(rows, list) or not isinstance(theses, Mapping):
        return rows
    lines = {row.get("version_id"): _text(row.get("passing_strikes"))
             for row in _list(theses.get("versions"))
             if isinstance(row, Mapping)}
    out = []
    for row in rows:
        value = row.get("passing_strikes") if isinstance(
            row, Mapping) else None
        if isinstance(value, str):
            version, sep, line = value.partition(": ")
            if sep and line and lines.get(version) == line:
                row = {**row, "passing_strikes": f"{version}: {PASSING_SAME}"}
        out.append(row)
    return out


def _continuation(value: Any, prep: Any) -> Any:
    """The last decision's rationale that only starts the session prep
    text (the prep run's own) says so."""
    text = _text(prep.get("text")) if isinstance(prep, Mapping) else ""
    if not isinstance(value, Mapping) or not text:
        return value
    said = _text(value.get("last_decision_rationale"))
    if len(said) <= len(PREP_SAME) or not text.startswith(said):
        return value
    return {**value, "last_decision_rationale": PREP_SAME}


def _scan_candidates(rows: Any) -> Any:
    if not isinstance(rows, list):
        return rows
    default = _static()["scan_next_step"]
    return [
        {key: value for key, value in row.items() if key != "next_step"}
        if isinstance(row, Mapping) and row.get("thesis") == "none"
        and row.get("next_step") == default else row
        for row in rows]


def _cutover(view: Any) -> Any:
    """Revisions not in force by id and date; FEEDBACK has their words."""
    if not isinstance(view, Mapping) or not isinstance(
            view.get("eligible_not_active"), list):
        return view
    return {**view, "eligible_not_active": [
        line.split("): ", 1)[0] + ")" if isinstance(line, str)
        and "): " in line else line
        for line in view["eligible_not_active"]]}


def host_view(order: Mapping[str, Any]) -> dict[str, Any]:
    """The host's NEXT_RUN from the whole order, before any shed.
    Idempotent."""
    view: dict[str, Any] = {}
    theses = _theses(order.get("theses"))
    for key, value in order.items():
        if key in HOST_OMITTED:
            continue
        if key == "do_not_revisit" and isinstance(value, list):
            value = [parked_id_line(row) if isinstance(row, Mapping)
                     else row.replace(" (parked on ", " (")
                     if isinstance(row, str) else row
                     for row in value]
        elif key == "adopted_rules" and isinstance(value, list):
            value = [_adopted_rule(rule) for rule in value]
        elif key == "candidates":
            value = _candidates(value, order.get("duties"))
        elif key == "duties" and isinstance(value, list):
            value = [_duty(duty) for duty in value]
        elif key == "note" and value == _static()["note"]:
            value = NOTE_SHORT
        elif key == "theses":
            value = theses
        elif key in ("open_cards", "open_instructions"):
            value = _same_passing(value, theses)
            if key == "open_instructions" and isinstance(value, list):
                value = [
                    {name: item for name, item in row.items()
                     if name not in OPEN_INSTRUCTION_HISTORY}
                    if isinstance(row, Mapping) else row for row in value]
        elif key == "continuation":
            value = _continuation(value, order.get("session_prep"))
        elif key == "scan_candidates":
            value = _scan_candidates(value)
        elif key == "cutover_activation":
            value = _cutover(value)
        elif key == "repair" and isinstance(value, list):
            value = [
                {"symbol": row["symbol"], "cycle_id": row["cycle_id"],
                 "codes": row["codes"], "detail": f"FEEDBACK repair.{row['cycle_id']}"}
                if isinstance(row, Mapping) else row for row in value]
        view[key] = value
    return view


def host_bytes(order: Mapping[str, Any]) -> int:
    """The size of the host's view of this order before any shed (what
    the filler measures against ``TARGET_BYTES``)."""
    return len(dumps(host_view(order)).encode("utf-8"))


def _recomputed(line: Any, view: Mapping[str, Any]) -> bool:
    """A line ``host_file`` writes again: the over-cap line, and the shed
    or moved line of a section still in the view (one already left out
    stays named)."""
    text = _text(line)
    if text.startswith("over ") and "-byte cap after shedding" in text:
        return True
    key = text.split(":", 1)[0]
    if _MOVED in text and key in FEEDBACK_HOME:
        return key in view
    return (text.endswith("-byte cap") and ": shed to fit " in text
            and key in view)


def _cut_line(key: str, cap: int) -> str:
    if key in FEEDBACK_HOME:
        home = FEEDBACK_HOME[key]
        return MOVED_LINE.format(
            key=key, home="" if home == key else f" {home}")
    return SHED_LINE.format(key=key, cap=cap)


def _roll_run(duties: Any) -> Mapping[str, Any] | None:
    return next((duty for duty in _list(duties)
                 if isinstance(duty, Mapping) and duty.get("id") == "roll_run"),
                None)


def _verdict_lines(duty: Mapping[str, Any] | None) -> list[str] | None:
    lines = duty.get("mac_verdicts") if duty else None
    return list(lines) if isinstance(lines, list) and lines and all(
        isinstance(line, str) for line in lines) else None


def _first_words(lines: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(line.split(" ", 1)[0] for line in lines))


def option_heads(lines: Sequence[str]) -> list[str]:
    """The option each verdict line is about, "<SYM> <strike><P|C>
    <expiry>": a symbol alone says nothing when it has several due
    options."""
    return list(dict.fromkeys(line.split(": ", 1)[0] for line in lines))


def cut_notes(heads: Sequence[str]) -> list[str]:
    """The note for options cut from the verdict lines: each named, in as
    many lines as ``OMISSION_CHARS`` needs, so the read-before-staging warning
    is never clipped off a long list."""
    notes: list[str] = []
    chunk: list[str] = []
    for head in dict.fromkeys(heads):
        longer = [*chunk, head]
        if chunk and len(VERDICTS_CUT_LINE.format(
                count=len(longer), names=", ".join(longer))) > OMISSION_CHARS:
            notes.append(VERDICTS_CUT_LINE.format(
                count=len(chunk), names=", ".join(chunk)))
            chunk = []
        chunk.append(head)
    if chunk:
        notes.append(VERDICTS_CUT_LINE.format(
            count=len(chunk), names=", ".join(chunk)))
    return notes


def host_file(order: Mapping[str, Any], *,
              cap: int = TARGET_BYTES) -> dict[str, Any]:
    """The host's NEXT_RUN file: ``host_view(order)`` with sections left
    out in ``SHED_ORDER`` while it is over ``cap``, each named in
    ``omissions`` (a section FEEDBACK carries says where,
    ``FEEDBACK_HOME``); a section not in ``SHED_ORDER`` is never left out.
    A section left out that fits the cap after all the others are is put
    back, the last in ``SHED_ORDER`` first. Over the cap with every one out,
    the roll_run verdict lines are said in short form from the last (least
    risk) up, then cut from the last, and a section that fits the room that
    leaves is put back again. When no short form or cut reaches the cap,
    the verdict lines stay whole, the file is kept whole and says so.

    A pure function of its input and ``cap``: the input is never changed
    (the one duty the fitter touches is copied), the omissions are built
    again each call, and the verdict notes (short form, cut) come from the
    lines the file has, never from a note an earlier pass left in the
    input (a cut note stays only for names whose line is not in the input).
    Idempotent: ``host_file(host_file(order)) == host_file(order)``."""
    from .host_read_guard import hide_audit_locators

    full, _ = hide_audit_locators(host_view(order))
    roll = _roll_run(full.get("duties"))
    lines0 = _verdict_lines(roll)
    carried = [str(line) for line in _list(full.get("omissions"))
               if not _recomputed(line, full)]
    others = [line for line in carried
              if not _SHORT_NOTE.match(line) and not _CUT_NOTE.match(line)]
    # Verdict options an earlier pass or the work order cut: their lines are
    # not in the input, so their note is a fact about it; an option that has
    # a line in the input was not cut, and the note about it is stale.
    present = set(option_heads(lines0 or ()))
    live = list(dict.fromkeys(
        name for line in carried if (match := _CUT_NOTE.match(line))
        for name in match.group(2).split(", ")
        if name and name not in present))

    def verdict_notes(verdicts: Sequence[str] | None,
                      dropped: Sequence[str]) -> list[str]:
        if verdicts is None:
            return []
        short = [line for line in verdicts if line.endswith(SHORT_FORM)]
        return (
            ([VERDICTS_SHORT_LINE.format(
                count=len(short), names=", ".join(_first_words(short)))]
             if short else [])
            + cut_notes([*live, *option_heads(dropped)]))

    def build(cut: Sequence[str], verdicts: Sequence[str] | None,
              dropped: Sequence[str] = (),
              over: str | None = None) -> dict[str, Any]:
        view = {key: value for key, value in full.items() if key not in cut}
        if roll is not None and verdicts is not None:
            view["duties"] = [
                {**duty, "mac_verdicts": list(verdicts)} if duty is roll
                else duty for duty in full["duties"]]
        lines = [*others, *(_cut_line(key, cap) for key in cut),
                 *verdict_notes(verdicts, dropped),
                 *([over] if over else [])]
        if "omissions" in full or lines:
            view["omissions"] = sorted(
                {str(line)[:OMISSION_CHARS] for line in lines})
        return view

    def size(view: Mapping[str, Any]) -> int:
        return len(dumps(view).encode("utf-8"))

    def put_back(cut: list[str], verdicts: Sequence[str] | None,
                 dropped: Sequence[str]) -> list[str]:
        for key in reversed(list(cut)):
            rest = [name for name in cut if name != key]
            if size(build(rest, verdicts, dropped)) <= cap:
                cut = rest
        return cut

    verdicts = lines0
    dropped: list[str] = []
    cut: list[str] = []
    for key in SHED_ORDER:
        if size(build(cut, verdicts)) <= cap:
            break
        if key in full:
            cut.append(key)
    if size(build(cut, verdicts)) <= cap:
        cut = put_back(cut, verdicts, dropped)
    elif verdicts:
        verdicts = list(verdicts)
        for index in reversed(range(len(verdicts))):
            if size(build(cut, verdicts)) <= cap:
                break
            verdicts[index] = _short_verdict(verdicts[index])
        while size(build(cut, verdicts, dropped)) > cap and len(verdicts) > 1:
            dropped.insert(0, verdicts.pop())
        if size(build(cut, verdicts, dropped)) <= cap:
            # The last step may have saved more than it had to.
            cut = put_back(cut, verdicts, dropped)
        else:
            # Short forms and cuts cannot reach the cap: the file goes over
            # it anyway, so the host keeps every verdict whole, the numbers
            # the roll duty judges by (#909; 2026-11-14 ten of eleven due
            # options were cut from a file still over the cap).
            verdicts, dropped = lines0, []
    view = build(cut, verdicts, dropped)
    if size(view) > cap:
        largest = sorted(
            ((len(dumps({key: value})), key) for key, value in view.items()
             if key != "omissions"), reverse=True)[:3]
        view = build(cut, verdicts, dropped, OVER_CAP_LINE.format(
            cap=cap, largest=", ".join(key for _, key in largest)))
    return view


def _short_verdict(line: str) -> str:
    """A whole roll_run verdict line in its short form: the verdict, the
    values and the roll's terms, without the fit, dividends, funding and
    quotes words (roll_verdicts.short_line's shape)."""
    if line.endswith(SHORT_FORM):
        return line
    cuts = [i for i in (line.find(word) for word in _VERDICT_DETAIL)
            if i >= 0]
    if not cuts:
        return line
    fit = _VERDICT_FIT.search(line)
    if fit:
        line = line.replace(fit.group(0), f"({fit.group(1)}: ", 1)
        cuts = [i for i in (line.find(word) for word in _VERDICT_DETAIL)
                if i >= 0]
    return line[:min(cuts)] + SHORT_FORM


def omission_sections(omissions: Any,
                      feedback: Mapping[str, Any] | None = None
                      ) -> dict[str, Any]:
    """What a NEXT_RUN's omissions say was cut to fit its budget:
    ``shed`` (``SHED_ORDER`` sections, the Mac's history or display, in
    that order),
    ``moved`` (a ``FEEDBACK_HOME`` section the file left out and the host's
    FEEDBACK carries, in the ``feedback`` given when there is one),
    ``dropped`` (any other section: what the host acts on, as files
    before 2026-10-29 trimmed it) and ``over_cap`` (the line of a file
    written over the cap, kept whole, else None). A moved line whose
    section ``feedback`` lacks is a shed. Lines about the filler
    (``FILLER``: what did not fit or was shed) and about sections that
    could not be computed are not cuts."""
    shed: list[str] = []
    moved: list[str] = []
    dropped: list[str] = []
    over: str | None = None
    for line in _list(omissions):
        text = _text(line)
        if text.startswith("over ") and "-byte" in text:
            over = text
            continue
        if (" to fit " not in text and "truncated to fit" not in text
                and _MOVED not in text):
            continue
        key = text.split(":", 1)[0].strip() if ":" in text else "scalar text"
        if key in FILLER:
            continue
        if _MOVED in text and key in FEEDBACK_HOME and (
                feedback is None
                or FEEDBACK_HOME[key].split(".")[0] in feedback):
            if key not in moved:
                moved.append(key)
            continue
        bucket = shed if key in SHED_ORDER else dropped
        if key not in bucket:
            bucket.append(key)
    shed.sort(key=SHED_ORDER.index)
    moved.sort(key=SHED_ORDER.index)
    return {"shed": shed, "moved": moved, "dropped": dropped,
            "over_cap": over}
