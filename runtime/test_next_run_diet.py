"""DQ10 (#416): the host reads a compact NEXT_RUN.json under 24,000 bytes
that never sheds what a run acts on; the Mac keeps the whole order beside
it (runtime/next_run_diet.py)."""

import json
import os
import re
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import pytest
# Operator tooling (ops/) is not part of the shared core; these tests run where it is installed.
_ops_decision_quality = pytest.importorskip("ops.decision_quality")
COUNT_WORDS = _ops_decision_quality.COUNT_WORDS
PER_RUN_CAP = _ops_decision_quality.PER_RUN_CAP

from . import calibration_forecasts as cf
from . import instrument_reviews as ir
from .feedback_diet import HOST_OMITTED as HOST_OMITTED_FEEDBACK
from .feedback_diet import NEVER_SHED as FEEDBACK_NEVER_SHED
from .feedback_diet import dumps, load_read_model, read_model_path
from .next_run_diet import (
    DETAIL_POINTERS,
    DUTY_REASON_MAX_CHARS,
    FEEDBACK_HOME,
    FILLER,
    GUIDE_DUTIES,
    GUIDE_SECTION,
    HOST_OMITTED,
    MAX_BYTES,
    NEVER_SHED,
    OMISSION_CHARS,
    PASSING_SAME,
    SHED_ORDER,
    SHORT_FORM,
    TARGET_BYTES,
    _short_verdict,
    cut_notes,
    guide,
    host_bytes,
    host_file,
    host_view,
    omission_sections,
    option_heads,
)
from .scan_candidates import next_step as scan_next_step
from .theses import NEXT_RUN_NOTE
from .work_order import (
    CANDIDATE_NOTE,
    DUE_DETAIL,
    NEW_NAME_SLOT_LABEL,
    OPPORTUNITY_ORDER,
    build_work_order,
    write_next_run,
)
from .work_order import MAX_BYTES as WORK_ORDER_MAX_BYTES

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = (ROOT / "runtime" / "fixtures" / "next_run_diet"
           / "next_run_order_20261029.json")
LONG_LABEL = "review thesis draft d-1 for QWK: " + "open it and check. " * 20
GUIDE_REF = re.compile(r"FEEDBACK next_run_guide\.([\w.]+)")


def order(**extra):
    return {
        "generated_at": "2026-10-29T05:00:00+00:00",
        "duties": [{"id": "thesis_review", "status": "due_now",
                    "label": LONG_LABEL},
                   {"id": "roll_run", "status": "upcoming", "label": "Roll"}],
        "theses": {"versions": [{"symbol": "QZXX", "version_id": "v-1"}],
                   "drafts": [{"draft_id": "d-1", "path": "research_inbox/x"}],
                   "draft_verdicts": [{"draft_id": "d-0"}],
                   "unchecked_adoptions": [{"version_id": "v-0"}]},
        "parked_count": 3,
        "do_not_revisit": [
            {"id": "tap-q3", "opportunity_id": "o-tap", "fired": False,
             "condition": "FixtureQjk Coors publishes Q3 results.",
             "trigger_date": "2026-11-05T21:00:00+00:00"},
            {"id": "qkvq-chain", "opportunity_id": "o-hood", "fired": False,
             "condition": "A synchronized QKVQ option chain returns bid/ask.",
             "trigger_date": None},
            "ads-q3 (parked on event)"],
        "candidates": [
            {"kind": "duty", "id": "thesis_review",
             "reason": f"Due now: {LONG_LABEL}."},
            {"kind": "duty", "id": "roll_run", "reason": "Due now: Roll."}],
        "adopted_rules": [
            {"rule_id": "rule-a", "version": 1, "statement": "Do A.",
             "action": "require_justification",
             "approved_at": "2026-10-27T17:52:00Z",
             "flagged_cycles_needing_justification": []},
            {"rule_id": "rule-b", "version": 2, "statement": "Do B.",
             "action": "require_justification",
             "approved_at": "2026-10-27T17:52:00Z",
             "flagged_cycles_needing_justification": ["cycle-1"]}],
        "idea_funnel": {"window_days": 7},
        "memory_citations_7d": {"full_reviews": 3},
        "omissions": [],
        **extra,
    }


def guide_entry(path: str):
    value = guide()
    for part in path.strip(".").split("."):
        value = value[part]
    return value


def pinned():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def verdict_line(symbol, strike):
    from . import roll_verdicts as rv

    return rv.line({
        "symbol": symbol, "strike": strike, "right": "PUT",
        "expiry": "2027-01-15", "verdict": "keep",
        "values": {"keep": -3.5, "roll": -4.25, "close": -6.0},
        "roll": {"strike": strike - 8, "expiry": "2029-01-19",
                 "credit": 0.0, "terms": "model"},
        "margin": 0.75, "band": 0.5, "close_call": False,
        "thesis": f"thesis:{symbol}:v1", "basis": "thesis_lognormal",
        "horizon": "2029-01-19",
        "dividends": f"0.{strike:g} quarterly, assumed to continue",
        "funding": "5.38% (IBKR USD margin loan first tier "
                   "2026-10-28), checked at the lowest tier 4.88%",
        "quotes": f"buy-back Flex mark 9.5, {rv.MODEL_ROLL}, spot 30 "
                  "Flex mark"})


def roll_lines():
    return [verdict_line("AAA", 40), verdict_line("BBB", 45),
            verdict_line("CCC", 50), verdict_line("DDD", 55)]


def with_verdicts(lines, **extra):
    """The pinned order with these roll_run verdict lines."""
    whole = pinned()
    whole["duties"] = [
        {**duty, "mac_verdicts": list(lines)} if duty.get("id") == "roll_run"
        else duty for duty in whole["duties"]]
    return {**whole, **extra}


NUMBER = re.compile(r"-?\d+(?:\.\d+)?")


def tightest_fit(order):
    """The smallest cap host_file reaches without an over-cap note: the
    most the roll verdicts are ever shortened and cut (#909)."""
    lo, hi = 0, len(dumps(host_view(order)).encode("utf-8")) + 4_000
    while lo < hi:
        mid = (lo + hi) // 2
        if any(line.startswith("over ")
               for line in host_file(order, cap=mid).get("omissions", ())):
            lo = mid + 1
        else:
            hi = mid
    return lo


def assert_verdicts_kept(test, whole, host):
    """Every verdict line keeps its head and verdict words, and every
    figure of the whole line is in its host line or mac_verdicts_all."""
    lines, shared = host["mac_verdicts"], host.get("mac_verdicts_all", "")
    test.assertEqual(len(lines), len(whole["mac_verdicts"]))
    for line, full in zip(lines, whole["mac_verdicts"]):
        head = full.split(" (", 1)[0]
        if "close call: execution terms decide" in shared:
            head = head.replace(", execution terms decide", "")
        test.assertEqual(line.split(" (", 1)[0], head)
        test.assertLessEqual(set(NUMBER.findall(full)),
                             set(NUMBER.findall(line + shared)), full)


class HostViewTests(unittest.TestCase):

    def test_cached_thesis_guidance_is_a_pointer_without_cutting_live_rows(self):
        from .theses import PRIOR_NEXT_RUN_NOTE

        whole = pinned()
        self.assertEqual(whole["theses"]["note"], PRIOR_NEXT_RUN_NOTE)
        current = {**whole, "theses": {**whole["theses"], "note": NEXT_RUN_NOTE}}
        cached_view, current_view = host_view(whole), host_view(current)
        self.assertEqual(cached_view, current_view)
        self.assertIn("FEEDBACK next_run_guide.theses",
                      cached_view["theses"]["note"])
        self.assertLess(len(dumps(cached_view).encode()),
                        len(dumps(whole).encode()))
        self.assertIn("until active", guide()["theses"])
        self.assertIn("no view veto", guide()["theses"])

    def test_a_custom_thesis_note_is_never_compacted_as_static_guidance(self):
        from .theses import PRIOR_NEXT_RUN_NOTE

        for note in (NEXT_RUN_NOTE, PRIOR_NEXT_RUN_NOTE):
            custom = note + " Additional live trigger: verify the filing first."
            whole = {"theses": {"note": custom}, "omissions": []}
            self.assertEqual(host_file(whole)["theses"]["note"], custom)

    def test_the_host_view_keeps_what_a_run_acts_on(self):
        whole = order()
        host = host_view(whole)
        for key in HOST_OMITTED:
            self.assertNotIn(key, host)
        for key in ("duties", "theses", "parked_count", "omissions"):
            self.assertEqual(host[key], whole[key])
        self.assertEqual(host["do_not_revisit"], [
            "tap-q3 (event, until 2026-11-05)",
            "qkvq-chain (quote)",
            "ads-q3 (event)"])
        self.assertEqual(host["adopted_rules"], [
            {"rule_id": "rule-a", "statement": "Do A."},
            {"rule_id": "rule-b", "statement": "Do B.",
             "flagged_cycles_needing_justification": ["cycle-1"]}])
        # A long duty label is said once, in duties.
        self.assertEqual(host["candidates"], [
            {"kind": "duty", "id": "thesis_review",
             "reason": "Due now: duty thesis_review; its duties label says "
                       "what it asks."},
            {"kind": "duty", "id": "roll_run", "reason": "Due now: Roll."}])
        self.assertGreater(len(whole["candidates"][0]["reason"]),
                           DUTY_REASON_MAX_CHARS)
        self.assertEqual(host_view(host), host)
        self.assertLess(host_bytes(whole), len(json.dumps(whole, indent=2)))

    def test_static_text_is_said_once_in_the_feedback_guide(self):
        question = cf.SUGGESTION_QUESTION.format(subject="QJK",
                                                 day="2026-11-05")
        whole = order(
            duties=[
                {"id": "roll_run", "status": "due_now",
                 "label": "Expiring in-the-money short options roll (whole "
                          "book)" + DUE_DETAIL["roll_run"],
                 "mac_verdicts": ["no due short option"]},
                {"id": "session_prep", "status": "upcoming",
                 "label": "Prepare today's US session"
                          + DUE_DETAIL["session_prep"]},
                {"id": "daily_risk_digest", "status": "due_now",
                 "label": "Daily risk digest"
                          + DUE_DETAIL["daily_risk_digest"]},
                {"id": "new_name_slot", "status": "due_now",
                 "label": NEW_NAME_SLOT_LABEL + DUE_DETAIL["new_name_slot"]},
                {"id": "calibration_forecasts", "status": "optional",
                 "label": cf.DUTY_LABEL, "suggestions": [
                     {"subject": "QJK", "question": question,
                      "target_at": "2026-11-05T15:00:00Z"},
                     {"subject": "XYZ", "question": "XYZ above 10?",
                      "target_at": "2026-11-05T15:00:00Z"}]},
                {"id": "instrument_review", "status": "done",
                 "label": ir.DUTY_LABEL},
                {"id": "thesis_refresh", "status": "due_now",
                 "symbol": "AAA", "why": "results 2026-10-27 sec_8k came, "
                 "no thesis", "by": "2026-11-03",
                 "label": "Refresh AAA's thesis first: a thesis_update on "
                          "AAA by 2026-11-03"
                          + DUE_DETAIL["thesis_refresh"]},
                {"id": "stress_close", "status": "due_now",
                 "label": "Re-price the Mac's stressed-exposure put closes"
                          + DUE_DETAIL["stress_close"]},
                {"id": "risk_followthrough", "status": "due_now",
                 "label": "Follow through on linked book risk recommendations"
                          + DUE_DETAIL["risk_followthrough"]}],
            candidates=[], note=CANDIDATE_NOTE,
            theses={"versions": [], "note": NEXT_RUN_NOTE})
        host = host_view(whole)
        labels = {row["id"]: row.get("label") for row in host["duties"]}
        for duty_id, pointer in DETAIL_POINTERS.items():
            self.assertTrue(labels[duty_id].endswith(pointer), duty_id)
            self.assertIn(guide_entry(f"duties.{duty_id}"),
                          DUE_DETAIL[duty_id])
        self.assertEqual(labels["risk_followthrough"], "See FEEDBACK next_run_guide")
        # The safety words stay in the host's file.
        self.assertIn("as quote_policy allows (never frozen or off-hours; "
                      "DELAYED only under delayed_ok_with_check, with its "
                      "check line; resolve from this run's option reads",
                      labels["roll_run"])
        self.assertIn("never price a put on it before its thesis is "
                      "adopted", labels["new_name_slot"])
        self.assertIn("never a sell price or strike",
                      labels["thesis_refresh"])
        self.assertIn("before the new-name slot", labels["thesis_refresh"])
        self.assertIn("results update", guide_entry(
            "duties.thesis_refresh"))
        self.assertIn("stated reason to deviate from the base rate",
                      labels["calibration_forecasts"])
        self.assertIn("price none", host["note"])
        self.assertIn("no new premium", host["theses"]["note"])
        self.assertEqual(host["duties"][0]["mac_verdicts"],
                         ["no due short option"])
        # A question the duty asks for its subject and date is left to the
        # guide; any other stays.
        suggestions = host["duties"][4]["suggestions"]
        self.assertNotIn("question", suggestions[0])
        self.assertEqual(suggestions[1]["question"], "XYZ above 10?")
        self.assertIn(cf.SUGGESTION_QUESTION.format(
            subject="<subject>", day="<target_at's New York date>"),
            guide_entry("duties.calibration_forecasts"))
        # The guide says only what the short forms, host-task.md and other
        # FEEDBACK sections do not (2026-10-29: FEEDBACK at 95% of its cap).
        self.assertIn("early_assignment_risk puts", guide()["note"])
        self.assertIn("calls_only", guide()["note"])
        self.assertIn("due roll run, the next queued roll", guide()["note"])
        self.assertIn("operator_views", guide()["theses"])
        self.assertIn("theses.what_this_means", guide()["theses"])
        self.assertIn("Never request a risk-page read acknowledgment",
                      guide()["theses"])
        self.assertIn("thesis_needed_not_shown", guide()["theses"])
        self.assertIn("forecast_calibration.what_this_means",
                      guide_entry("duties.calibration_forecasts"))
        # A done duty says it is done and by whom; nothing it asked.
        self.assertEqual(host["duties"][5],
                         {"id": "instrument_review", "status": "done"})
        # Every pointer names an entry of the guide, spelled out: on
        # 2026-10-30 the host looked for a file called ".reading" (a field
        # of a list, research[].tool_calls, is not a pointer).
        for text in (dumps(host), json.dumps(guide())):
            self.assertIsNone(re.search(r"(?<![\w.\]])\.[a-z_]+\b", text))
        refs = GUIDE_REF.findall(dumps(host))
        self.assertGreaterEqual(len(refs), 8)
        for ref in refs:
            self.assertIsInstance(guide_entry(ref), str, ref)
        self.assertEqual(host_view(host), host)
        self.assertLess(host_bytes(whole) + 3_000,
                        len(dumps(whole).encode("utf-8")))

    def test_what_repeats_or_is_static_is_said_once(self):
        """2026-10-30 15:57Z: the host's NEXT_RUN was 24,957 bytes after
        shedding, over its cap. Repeated verdict words, the static steps of
        due labels, a done duty's label and verdicts, repeated candidate
        reasons, a draft id its path names and unknown results words are
        said once (synthetic rows, the builders' own text)."""
        from . import roll_verdicts as rv
        from .theses import review_label
        from .work_order import CHAIN_READ_STEPS

        def verdict(symbol, strike, best, close_call):
            return rv.line({
                "symbol": symbol, "strike": strike, "right": "PUT",
                "expiry": "2027-01-15", "verdict": best,
                "values": {"keep": -3.5, "roll": -2.25, "close": -4.0},
                "roll": {"strike": strike - 8, "expiry": "2029-01-19",
                         "credit": 0.0, "terms": "model"},
                "margin": 1.25, "band": 2.0, "close_call": close_call,
                "thesis": f"thesis:{symbol}:v1", "basis": "thesis_lognormal",
                "horizon": "2029-01-19", "dividends": "none recorded",
                "funding": "4.00% (the risk page's rate)",
                "quotes": f"buy-back Flex mark 9.5, {rv.MODEL_ROLL}, spot 30 "
                          "Flex mark"})

        lines = [verdict("AAA", 40, "roll", False),
                 verdict("BBB", 45, "close", True),
                 verdict("BBB", 50, "keep", True)]
        path = "research_inbox/azure-a-analysts/thesis-draft-ddd-1.json"
        roll_label = ("Expiring in-the-money short options roll (whole "
                      "book)" + DUE_DETAIL["roll_run"])
        chain_label = ("Chain read for CCC, read only (DQ4): no chain read "
                       "since the thesis. At 2029-01-19, get_option_data "
                       "from 5 to 50" + CHAIN_READ_STEPS)
        prep = "Session prep: CCC first; no new premium while paused."
        reason = "PREMIUM ENGINE: premium_hints covered_call_capacity."
        whole = order(
            duties=[
                {"id": "roll_run", "status": "due_now", "label": roll_label,
                 "mac_verdicts": lines},
                {"id": "thesis_review", "status": "due_now", "symbol": "DDD",
                 "draft_id": "thesis-draft-ddd-1",
                 "label": review_label("thesis-draft-ddd-1", "DDD", path)},
                {"id": "chain_read", "status": "due_now", "symbol": "CCC",
                 "label": chain_label},
                {"id": "weekly_review", "status": "done", "label": "Weekly",
                 "due_at": "2026-10-31T00:00:00+01:00", "done_by": "c-1"}],
            candidates=[{"kind": "premium", "id": f"premium-{name}",
                         "reason": reason} for name in ("AAA", "BBB", "CCC")],
            theses={"versions": [
                {"symbol": "AAA", "version_id": "thesis:AAA:v1",
                 "stale": False, "reason": None,
                 "last_results": "2026-10-27 sec_8k",
                 "next_results": "unknown"}],
                "drafts": [{"draft_id": "thesis-draft-ddd-1",
                            "symbol": "DDD", "path": path},
                           {"draft_id": "d-2", "symbol": "EEE",
                            "path": "research_inbox/x/other.json"}]},
            session_prep={"source_cycle_id": "c-2", "text": prep},
            continuation={"last_cycle_id": "c-2",
                          "last_decision_rationale": prep[:40]})
        host = host_view(whole)
        roll, review, chain, done = host["duties"]
        # Every verdict keeps its head and figures; the words all share
        # are said once.
        assert_verdicts_kept(self, whole["duties"][0], roll)
        self.assertEqual(roll["mac_verdicts_all"], (
            "every line: thesis lognormal to 2029-01-19; dividends: none "
            "recorded; funding 4.00% (the risk page's rate); model roll: "
            "Flex mark volatility, no skew, zero credit; close call: "
            "execution terms decide"))
        self.assertTrue(roll["mac_verdicts"][0].startswith(
            "AAA 40P 2027-01-15: roll is best by 1.25"))
        self.assertIn("close call (close ahead by 1.25",
                      roll["mac_verdicts"][1])
        self.assertLess(len(dumps(roll)), len(dumps(whole["duties"][0])))
        # A due label keeps its subject and safety words; its steps are in
        # the guide.
        for words in ("thesis-draft-ddd-1 for DDD", path, "draft_unreadable",
                      "prose alone rejects nothing",
                      "never a sell price or strike"):
            self.assertIn(words, review["label"])
        self.assertEqual(guide_entry("duties.thesis_review"), review_label(
            "<draft_id>", "<symbol>", "the draft's path"))
        for words in ("read only", "from 5 to 50", "exact response",
                      "never stage from it"):
            self.assertIn(words, chain["label"])
        self.assertIn("capture_origin direct_connector_response",
                      guide_entry("duties.chain_read"))
        for row in (review, chain):
            self.assertIn(GUIDE_REF.search(row["label"]).group(1),
                          ("duties.thesis_review", "duties.chain_read"))
        self.assertEqual(done, {"id": "weekly_review", "status": "done",
                                "done_by": "c-1"})
        # A done roll run keeps the label a queued roll points to.
        done_roll = host_view(order(duties=[{
            **whole["duties"][0], "status": "done", "done_by": "c-3"}]))
        self.assertEqual(set(done_roll["duties"][0]),
                         {"id", "status", "done_by", "label"})
        self.assertEqual([row["reason"] for row in host["candidates"]],
                         [reason, "as premium-AAA", "as premium-AAA"])
        self.assertEqual(host["theses"]["versions"][0], {
            "symbol": "AAA", "version_id": "thesis:AAA:v1", "stale": False,
            "last_results": "2026-10-27 sec_8k"})
        self.assertEqual(host["theses"]["drafts"], [
            {"symbol": "DDD", "path": path},
            whole["theses"]["drafts"][1]])
        self.assertEqual(host["continuation"]["last_decision_rationale"],
                         "the start of session_prep.text")
        reading = guide()["reading"]
        for words in ("mac_verdicts_all", "as <id>",
                      "the start of session_prep.text", "without draft_id",
                      "done duty"):
            self.assertIn(words, reading)
        self.assertEqual(host_view(host), host)

    def test_repeated_keys_are_compacted_without_losing_a_meaning(self):
        line = "no chain read since 2026-09-16"
        default_step = scan_next_step({"status": "none"})
        whole = order(
            theses={
                "versions": [
                    {"symbol": "AAA", "version_id": "thesis:AAA:v1",
                     "stale": False, "reason": None,
                     "passing_strikes": line},
                    {"symbol": "BBB", "version_id": "thesis:BBB:v2",
                     "stale": True, "reason": "results came after it",
                     "passing_strikes": "not derived"}],
                "thesis_needed": [
                    {"symbol": "CCC", "why": "no thesis", "exposure": [],
                     "last_results": "unknown", "next_results": "unknown"},
                    {"symbol": "BBB", "why": "stale: results came after it",
                     "exposure": ["concentration"],
                     "last_results": "unknown", "next_results": "unknown"}]},
            open_cards=[
                {"card_id": "c-1", "passing_strikes": f"thesis:AAA:v1: {line}"},
                {"card_id": "c-2", "passing_strikes": "thesis:BBB:v2: other"}],
            open_instructions=[
                {"instruction_id": "100", "symbol": "AAA",
                 "first_seen_at": "2026-10-29T14:57:41.544Z",
                 "last_evidence_cycle_id": "cycle-x",
                 "passing_strikes": f"thesis:AAA:v1: {line}"}],
            scan_candidates=[
                {"symbol": "NEW", "why": "lead", "thesis": "none",
                 "next_step": default_step},
                {"symbol": "OLD", "why": "lead",
                 "thesis": "adopted thesis:OLD:v1",
                 "next_step": "thesis:OLD:v1 adopted: a put only where its "
                              "payoff line is positive"}],
            cutover_activation={
                "active": ["a (after 2026-10-01)"],
                "eligible_not_active": ["b (after 2026-10-29): words"],
                "wait": ["c (after 2026-10-29): words; WAIT: why"]},
            candidates=[{"kind": "opportunity", "id": "o-1",
                         "reason": "Open item q-1 has 2 prior attempt(s); "
                                   + OPPORTUNITY_ORDER}])
        host = host_view(whole)
        self.assertEqual(host["theses"]["versions"], [
            {"symbol": "AAA", "version_id": "thesis:AAA:v1", "stale": False,
             "passing_strikes": line},
            whole["theses"]["versions"][1]])
        self.assertEqual(host["theses"]["thesis_needed"], [
            {"symbol": "CCC"},
            {key: value for key, value in
             whole["theses"]["thesis_needed"][1].items()
             if value != "unknown"}])
        self.assertIn("last_results and next_results are unknown unless "
                      "shown", guide()["reading"])
        self.assertEqual(
            [row["passing_strikes"] for row in host["open_cards"]],
            [f"thesis:AAA:v1: {PASSING_SAME}", "thesis:BBB:v2: other"])
        self.assertEqual(host["open_instructions"], [
            {"instruction_id": "100", "symbol": "AAA",
             "first_seen_at": "2026-10-29T14:57:41.544Z",
             "passing_strikes": f"thesis:AAA:v1: {PASSING_SAME}"}])
        self.assertNotIn("next_step", host["scan_candidates"][0])
        self.assertEqual(host["scan_candidates"][1],
                         whole["scan_candidates"][1])
        self.assertEqual(host["cutover_activation"], {
            "active": ["a (after 2026-10-01)"],
            "eligible_not_active": ["b (after 2026-10-29)"],
            "wait": ["c (after 2026-10-29): words; WAIT: why"]})
        self.assertEqual(host["candidates"][0]["reason"],
                         "Open item q-1 has 2 prior attempt(s); next in the "
                         "note's open-opportunity order.")
        # The guide says how each of these reads.
        reading = guide()["reading"]
        for words in ("reason only when stale", PASSING_SAME, default_step,
                      "last_evidence_cycle_id", "open-opportunity order",
                      "FEEDBACK cutover_activation has the words",
                      '"no thesis"'):
            self.assertIn(words, reading)
        self.assertEqual(host_view(host), host)


class ShedOrderTests(unittest.TestCase):

    def test_every_section_is_classified_once(self):
        groups = (set(HOST_OMITTED), set(SHED_ORDER), set(NEVER_SHED))
        self.assertEqual(sum(map(len, groups)), len(set().union(*groups)))
        self.assertEqual(SHED_ORDER[:len(FILLER)], FILLER)
        written = {*pinned(), *build_work_order(), "cutover_activation",
                   "adopted_rules", "decision_ledger", "ownership_tags",
                   "event_probabilities", "memory_packets",
                   "memory_citations_7d"}
        self.assertEqual(written - set().union(*groups), set())

    def test_history_goes_first_and_what_the_host_acts_on_never(self):
        whole = {**pinned(), "memory_packets": [{"name": "AAA",
                                                 "decisions": {"x": "y"}}]}
        view = host_view(whole)
        acted_on = {key: value for key, value in view.items()
                    if key in NEVER_SHED and key != "omissions"}
        # Just over the cap: the filler goes first, then nothing more.
        cap = len(dumps(view).encode("utf-8")) - 1
        host = host_file(whole, cap=cap)
        self.assertNotIn("memory_packets", host)
        self.assertEqual(host["omissions"],
                         [f"memory_packets: shed to fit {cap}-byte cap"])
        self.assertIn("book_reconcile", host)
        # Far over: every SHED_ORDER section in order, then kept whole.
        host = host_file(whole, cap=10_000)
        cut = omission_sections(host["omissions"])
        # The filler is no cut (DQ10 and the brain report skip it).
        self.assertIn("memory_packets: shed to fit 10000-byte cap",
                      host["omissions"])
        # What FEEDBACK carries is moved, the rest shed.
        self.assertEqual(
            sorted(cut["shed"] + cut["moved"], key=SHED_ORDER.index),
            [key for key in SHED_ORDER if key in view and key not in FILLER])
        self.assertEqual(cut["moved"], [key for key in SHED_ORDER
                                        if key in view and key in
                                        FEEDBACK_HOME])
        self.assertEqual(cut["dropped"], [])
        self.assertTrue(cut["over_cap"].startswith(
            "over 10000-byte cap after shedding"))
        self.assertIn("largest: ", cut["over_cap"])
        for key, value in acted_on.items():
            self.assertEqual(host[key], value, key)
        self.assertEqual(host_file(host, cap=10_000), host)
        # The read model records the same omissions; its host file is the
        # same file.
        self.assertEqual(host_file({**whole, "omissions": host["omissions"]},
                                   cap=10_000), host)

    def test_verdicts_go_short_then_are_cut_never_silently(self):
        # Round 4: a fixed cap of six lines dropped every QZJ put without a
        # word. Over the cap with every sheddable section shed, the roll
        # run's lines go to their short form from the last (least risk)
        # up, then are cut from the last, each named in omissions.
        lines = roll_lines()
        whole = pinned()
        whole["duties"] = [
            {**duty, "mac_verdicts": lines} if duty.get("id") == "roll_run"
            else duty for duty in whole["duties"]]
        bare = {key: value for key, value in host_view(whole).items()
                if key not in SHED_ORDER}
        # The lines naming the sections left out take most of the room.
        cap = len(dumps(bare).encode("utf-8")) + 150
        host = host_file(whole, cap=cap)
        roll = next(d for d in host["duties"] if d["id"] == "roll_run")
        self.assertLessEqual(len(dumps(host).encode("utf-8")), cap)
        self.assertEqual(len(roll["mac_verdicts"]), 4)
        self.assertFalse(roll["mac_verdicts"][0].endswith("; short form)"))
        self.assertEqual(roll["mac_verdicts"][-1],
                         "DDD 55P 2027-01-15: keep (accept assignment) is "
                         "best by 0.75 (fit spread 0.50) (thesis:DDD:v1: "
                         "keep -3.50, roll -4.25 [47P 2029-01-19, credit "
                         "0.00; model roll, no listed strike checked], "
                         "close -6.00; differs from his stated preference: "
                         "keep has higher thesis value than roll by 0.75 "
                         "per share at these terms; short form)")
        short = [line for line in host["omissions"]
                 if line.startswith("mac_verdicts: ")]
        self.assertEqual(len(short), 1)
        self.assertRegex(short[0], r"^mac_verdicts: \d due options in short "
                                   r"form \(.*DDD\): verdict, values and "
                                   r"roll terms only$")
        self.assertEqual(omission_sections(host["omissions"])["dropped"], [])
        # Tightest reachable cap: every line short, then all but the first
        # cut and named.
        cap = tightest_fit(whole)
        host = host_file(whole, cap=cap)
        roll = next(d for d in host["duties"] if d["id"] == "roll_run")
        self.assertLessEqual(len(dumps(host).encode("utf-8")), cap)
        self.assertEqual(len(roll["mac_verdicts"]), 1)
        self.assertTrue(roll["mac_verdicts"][0].startswith("AAA 40P "))
        self.assertIn("mac_verdicts: 3 due options cut to fit (BBB 45P "
                      "2027-01-15, CCC 50P 2027-01-15, DDD 55P 2027-01-15); "
                      "verify their reads before staging", host["omissions"])
        self.assertEqual(omission_sections(host["omissions"])["dropped"],
                         ["mac_verdicts"])
        self.assertEqual(host_file(host, cap=cap), host)
        # #909: far over, where no cut reaches the cap, the file goes over
        # it anyway, so every verdict stays whole and nothing is cut.
        host = host_file(whole, cap=cap - 1)
        roll = next(d for d in host["duties"] if d["id"] == "roll_run")
        self.assertEqual(roll["mac_verdicts"], next(
            d for d in host_view(whole)["duties"]
            if d["id"] == "roll_run")["mac_verdicts"])
        self.assertFalse([line for line in host["omissions"]
                          if line.startswith("mac_verdicts: ")])
        cut = omission_sections(host["omissions"])
        self.assertEqual(cut["dropped"], [])
        self.assertTrue(cut["over_cap"])
        self.assertEqual(host_file(host, cap=cap - 1), host)

    def test_a_section_left_out_that_fits_after_the_others_goes_back(self):
        """2026-10-30: the five SHED_ORDER sections went one after the
        other though two of them were enough; the small ones come back, and
        the sections left out say where FEEDBACK has them."""
        whole = pinned()
        view = host_view(whole)

        def size(*keys):
            return sum(len(dumps({key: view[key]}).encode("utf-8"))
                       for key in keys)

        cap = len(dumps(view).encode("utf-8")) - size(
            "scan_candidates", "cutover_activation") + 400
        host = host_file(whole, cap=cap)
        self.assertLessEqual(len(dumps(host).encode("utf-8")), cap)
        self.assertNotIn("scan_candidates", host)
        # Every small section that fits again is back.
        for key in ("book_reconcile", "fill_observations", "scan_status"):
            self.assertIn(key, host)
        left_out = [key for key in SHED_ORDER
                    if key in view and key not in host]
        self.assertIn("scan_candidates", left_out)
        self.assertLess(len(left_out), len(SHED_ORDER) - len(FILLER))
        self.assertEqual(host["omissions"], sorted(
            f"{key}: in FEEDBACK" + (
                "" if FEEDBACK_HOME[key] == key else f" {FEEDBACK_HOME[key]}")
            for key in left_out))
        self.assertEqual(host_file(host, cap=cap), host)
        feedback = {"scan_candidates": {}, "cutover_activation": {}}
        cut = omission_sections(host["omissions"], feedback)
        self.assertEqual((cut["shed"], cut["moved"]), ([], left_out))
        # A pointer to a section FEEDBACK lacks is a shed, not a move.
        cut = omission_sections(host["omissions"], {})
        self.assertEqual((cut["shed"], cut["moved"]), (left_out, []))
        # What carries a pointer is a section FEEDBACK never sheds.
        for key, home in FEEDBACK_HOME.items():
            self.assertIn(home.split(".")[0], FEEDBACK_NEVER_SHED, key)

    def test_every_pointer_to_feedback_resolves_in_the_hosts_feedback(self):
        """2026-10-30 (adversarial round 4): the new_name_slot label said
        scan_candidates first, NEXT_RUN left that section out over its cap
        and FEEDBACK said NEXT_RUN had it. Whatever the file leaves out,
        each "FEEDBACK <section>" it names is a section of the host's
        FEEDBACK, and each section FEEDBACK says NEXT_RUN has is there."""
        from .feedback_diet import host_feedback

        inputs = json.loads((ROOT / "runtime" / "fixtures" / "feedback_diet"
                             / "feedback_inputs_20261029.json").read_text(
                                 encoding="utf-8"))
        inputs[GUIDE_SECTION] = guide()
        # The sections the pass adds beside the fixture's (the book feed's).
        inputs.update(book_reconcile=None, fill_observations=[])
        # The run's lesson book feeds both NEXT_RUN and FEEDBACK (#963).
        inputs["lessons"] = {**inputs["lessons"], "standing": []}
        feedback = host_feedback(inputs)
        whole = pinned()
        view = host_view(whole)
        # Over the cap by the two sections that carry pointers.
        cap = len(dumps(view).encode("utf-8")) - 1500
        host = host_file(whole, cap=cap)
        left_out = [key for key in FEEDBACK_HOME if key not in host]
        self.assertTrue(left_out)
        text = dumps(host)
        pointers = {match for match in re.findall(
            r"FEEDBACK[ .`]+([a-z_]+(?:\.[a-z_]+)*)", text)
            if "_" in match or "." in match}
        pointers |= {FEEDBACK_HOME[key] for key in left_out}
        self.assertIn("scan_candidates", pointers)
        for pointer in sorted(pointers):
            value = feedback
            for part in pointer.split("."):
                self.assertIsInstance(value, dict, pointer)
                self.assertIn(part, value, pointer)
                value = value[part]
        # The other way: what FEEDBACK says NEXT_RUN has, NEXT_RUN may drop
        # only when it says so (memory_packets is the filler, said to be
        # there "when it has room").
        for name, reason in HOST_OMITTED_FEEDBACK.items():
            for word in re.findall(r"NEXT_RUN ([a-z]+_[a-z_]+)", reason):
                if word in ("memory_packets",):
                    self.assertIn("when it has room", reason, name)
                else:
                    self.assertIn(word, host, (name, word))

    def test_omissions_say_what_was_cut(self):
        # The live NEXT_RUN of 2026-10-29 20:45Z (the trim before this
        # file), and lines that are no cut.
        cut = omission_sections([
            "do_not_revisit: items omitted to fit 24000-byte budget",
            "due_forecasts: items omitted to fit 24000-byte budget",
            "memory_packets: QZJ, QVV omitted to fit 24000-byte budget",
            "open_cards: items omitted to fit 24000-byte budget",
            "scan_candidates: items omitted to fit 24000-byte budget",
            "theses: unavailable this pass (KeyError); unknown, not empty",
            "over 24000-byte budget after trimming: the sections that "
            "cannot be trimmed are kept whole"])
        self.assertEqual(cut["dropped"],
                         ["do_not_revisit", "due_forecasts", "open_cards"])
        self.assertEqual(cut["shed"], ["scan_candidates"])
        self.assertTrue(cut["over_cap"])
        self.assertEqual(omission_sections([]), {
            "shed": [], "moved": [], "dropped": [], "over_cap": None})


class FitPurityTests(unittest.TestCase):
    """Round 5: host_file shared the input's duty dicts, so fitting the
    verdicts changed the caller's order; it kept the notes an earlier pass
    left in the input; and it put a section back only before the fit."""

    def sweep(self):
        whole = with_verdicts(roll_lines())
        view = host_view(whole)
        bare = len(dumps({key: value for key, value in view.items()
                          if key not in SHED_ORDER}).encode("utf-8"))
        return whole, view, [bare - 100 + step for step in range(0, 1700, 10)]

    def test_the_input_is_never_changed(self):
        import copy

        whole, _view, caps = self.sweep()
        before = copy.deepcopy(whole)
        for cap in (*caps[::17], 10_000, MAX_BYTES):
            host_file(whole, cap=cap)
            self.assertEqual(whole, before, cap)
        # What the file returns is its own: changing it leaves the input.
        host = host_file(whole, cap=caps[10])
        roll = next(d for d in host["duties"] if d["id"] == "roll_run")
        roll["mac_verdicts"].append("changed")
        host["omissions"].append("changed")
        self.assertEqual(whole, before)

    def test_a_duty_the_view_shares_with_the_input_is_copied_before_it_is_fitted(
            self):
        """host_view hands a roll_run duty on as it is when it has a single
        verdict line; the fitter then changed the caller's dict."""
        import copy

        duty = {"id": "roll_run", "label": "Roll the book",
                "status": "due_now", "mac_verdicts": [verdict_line("AAA", 40)]}
        order = {"duties": [duty], "omissions": []}
        self.assertIs(host_view(order)["duties"][0], duty)
        before = copy.deepcopy(order)
        tight = tightest_fit(order)
        for cap in (100, tight, 2_500):
            host = host_file(order, cap=cap)
            self.assertEqual(order, before, cap)
            self.assertIs(order["duties"][0], duty)
            self.assertIsNot(host["duties"][0], duty)
        self.assertTrue(host_file(order, cap=tight)["duties"][0][
            "mac_verdicts"][-1].endswith("; short form)"))
        # And again on the unchanged input: the same file, with its notes.
        self.assertEqual(host_file(order, cap=tight), host_file(order, cap=tight))
        self.assertTrue([line for line in host_file(order, cap=tight)[
            "omissions"] if line.startswith("mac_verdicts: ")])

    def test_a_fit_does_not_leak_into_the_next_call(self):
        import copy

        whole, _view, caps = self.sweep()
        tight, loose = caps[12], MAX_BYTES
        fresh = host_file(copy.deepcopy(whole), cap=loose)
        host_file(whole, cap=tight)
        self.assertEqual(host_file(whole, cap=loose), fresh)
        roll = next(d for d in fresh["duties"] if d["id"] == "roll_run")
        whole_lines = next(d for d in host_view(whole)["duties"]
                           if d["id"] == "roll_run")["mac_verdicts"]
        self.assertEqual(roll["mac_verdicts"], whole_lines)
        self.assertFalse([line for line in fresh["omissions"]
                          if line.startswith("mac_verdicts")])
        # The same cap twice, and in the other order.
        first = host_file(whole, cap=tight)
        host_file(whole, cap=loose)
        self.assertEqual(host_file(whole, cap=tight), first)

    def test_notes_come_from_the_lines_the_file_has(self):
        stale_short = ("mac_verdicts: 3 due options in short form (AAA, BBB, "
                       "CCC): verdict, values and roll terms only")
        stale_cut = ("mac_verdicts: 2 due options cut to fit (AAA 40P "
                     "2027-01-15, ZZZ 60P 2027-01-15); stage none of them "
                     "this run")
        whole = with_verdicts(roll_lines(), omissions=[
            stale_short, stale_cut, "book_events: kept"])
        # Note correctness does not depend on the archived book fitting the cap.
        whole = {key: whole[key] for key in ("duties", "omissions")}
        host = host_file(whole, cap=MAX_BYTES)
        # The four lines are whole: no short note. AAA 40P has a line, so
        # it was not cut; ZZZ 60P has none, and its cut stays.
        self.assertEqual(host["omissions"], [
            "book_events: kept",
            "mac_verdicts: 1 due options cut to fit (ZZZ 60P 2027-01-15); "
            "verify their reads before staging"])
        # A line in short form the input did not note is noted.
        lines = roll_lines()
        lines[3] = _short_verdict(lines[3])
        host = host_file(with_verdicts(lines, omissions=[]), cap=MAX_BYTES)
        notes = [line for line in host["omissions"]
                 if line.startswith("mac_verdicts")]
        self.assertEqual(notes, [
            "mac_verdicts: 1 due options in short form (DDD): verdict, "
            "values and roll terms only"])
        # Only a cut note and no verdict lines to speak of: nothing is said.
        bare = with_verdicts(roll_lines(), omissions=[stale_cut])
        bare["duties"] = [{key: value for key, value in duty.items()
                           if key != "mac_verdicts"}
                          for duty in bare["duties"]]
        host = host_file(bare, cap=MAX_BYTES)
        self.assertEqual([line for line in host["omissions"]
                          if line.startswith("mac_verdicts")], [])

    def test_a_refit_of_its_own_output_is_the_same_file(self):
        whole, _view, caps = self.sweep()
        for cap in caps[::7]:
            with self.subTest(cap=cap):
                host = host_file(whole, cap=cap)
                self.assertEqual(host_file(host, cap=cap), host)
        # Cut lines and their one note survive a second pass; the cut
        # options add to the note a work order wrote, not beside it.
        cap = tightest_fit(whole)
        host = host_file(whole, cap=cap)
        cuts = [line for line in host["omissions"]
                if "cut to fit" in line and line.startswith("mac_verdicts")]
        self.assertEqual(len(cuts), 1)
        again = host_file({**host, "omissions": [*host["omissions"]]}, cap=cap)
        self.assertEqual(again, host)
        fed = with_verdicts(roll_lines()[:2], omissions=[
            "mac_verdicts: 1 due options cut to fit (ZZZ 60P 2027-01-15); "
            "stage none of them this run"])
        view = host_view(fed)
        tight = len(dumps({key: value for key, value in view.items()
                           if key not in SHED_ORDER}).encode("utf-8")) - 150
        host = host_file(fed, cap=tight)
        cuts = [line for line in host["omissions"]
                if line.startswith("mac_verdicts") and "cut to fit" in line]
        self.assertEqual(len(cuts), 1)
        self.assertRegex(cuts[0], r"cut to fit \(ZZZ 60P 2027-01-15, BBB 45P ")
        self.assertIn("mac_verdicts: 2 due options cut to fit", cuts[0])
        self.assertEqual(host_file(host, cap=tight), host)

    def test_a_section_comes_back_when_the_fit_saved_more_than_it_had_to(self):
        whole, view, caps = self.sweep()
        sections = [key for key in SHED_ORDER
                    if key in view and key not in FILLER]
        back = []
        for cap in caps:
            host = host_file(whole, cap=cap)
            roll = next(d for d in host["duties"] if d["id"] == "roll_run")
            fitted = (len(roll["mac_verdicts"]) < 4 or any(
                line.endswith("; short form)")
                for line in roll["mac_verdicts"]))
            over = any(line.startswith("over ")
                       for line in host.get("omissions", ()))
            if not fitted or over:
                continue
            size = len(dumps(host).encode("utf-8"))
            self.assertLessEqual(size, cap, cap)
            # Maximal: no section still out fits in the room left.
            for key in sections:
                if key in host:
                    continue
                candidate = {**host, key: view[key], "omissions": [
                    line for line in host["omissions"]
                    if not line.startswith(f"{key}: ")]}
                self.assertGreater(
                    len(dumps(candidate).encode("utf-8")), cap, (cap, key))
            if any(key in host for key in sections):
                back.append(cap)
        # Verdicts fitted and a section back, at some caps: every section
        # is out before a verdict is touched.
        self.assertTrue(back)


class CutVerdictsStayNamedTests(unittest.TestCase):
    """Round 6: an option cut from roll_run's verdict lines is named, with
    "verify their reads before staging", in every file that lacks its line,
    through any sequence of fits."""

    CUT = re.compile(r"mac_verdicts: (\d+) due options cut to fit \((.*)\); "
                     r"verify their reads before staging$")

    @staticmethod
    def many_options():
        # Two symbols with four due options each: a symbol names no option.
        return [verdict_line(symbol, strike)
                for symbol in ("AAA", "BBB") for strike in (40, 41, 42, 43)]

    def cut_in(self, host):
        """The options the file's notes say are cut, and the lines saying so."""
        named, lines = [], []
        for line in host.get("omissions", []):
            if not line.startswith("mac_verdicts: ") or "short form" in line:
                continue
            match = self.CUT.match(line)
            self.assertTrue(match, f"a cut note without its end: {line}")
            self.assertEqual(int(match.group(1)),
                             len(match.group(2).split(", ")))
            named += match.group(2).split(", ")
            lines.append(line)
        return named, lines

    def assert_named(self, host, options, label):
        roll = next(d for d in host["duties"] if d["id"] == "roll_run")
        kept = option_heads(roll["mac_verdicts"])
        named, lines = self.cut_in(host)
        self.assertEqual(sorted(named), sorted(set(options) - set(kept)),
                         label)
        self.assertEqual(bool(lines), len(kept) < len(options), label)

    def test_every_pass_of_a_refit_sequence_names_what_it_lacks(self):
        lines = self.many_options()
        whole = with_verdicts(lines)
        options = option_heads(lines)
        bare = len(dumps({key: value for key, value in host_view(whole).items()
                          if key not in SHED_ORDER}).encode("utf-8"))
        caps = list(range(bare - 2_000, bare + 2_000, 100))
        sequences = [caps, caps[::-1], caps[::3] + caps[::-3],
                     [caps[i // 2 if i % 2 else -1 - i // 2]
                      for i in range(len(caps))]]
        cuts = set()
        for number, sequence in enumerate(sequences):
            host = host_file(whole, cap=sequence[0])
            for step, cap in enumerate(sequence):
                # The next pass fits the file the last one wrote.
                host = host_file(host if step else whole, cap=cap)
                label = f"sequence {number} step {step} cap {cap}"
                self.assert_named(host, options, label)
                cuts.add(len(self.cut_in(host)[0]))
        # The sweep reached files with nothing, some and most cut.
        self.assertIn(0, cuts)
        self.assertGreaterEqual(len(cuts), 4)
        self.assertGreater(max(cuts), 1)

    def test_a_fit_after_a_cut_keeps_the_cut_when_room_appears(self):
        lines = self.many_options()
        whole = with_verdicts(lines)
        tight = host_file(whole, cap=20_750)
        named, _ = self.cut_in(tight)
        self.assertTrue(named)
        loose = host_file(tight, cap=MAX_BYTES)
        # The cut lines are gone from the file, so the cut stays said.
        self.assertEqual(self.cut_in(loose)[0], named)
        self.assertEqual(host_file(loose, cap=MAX_BYTES), loose)
        # A full input carrying the host's own earlier notes: its lines are
        # there, and no option of them is cut.
        stale = {**whole, "omissions": list(tight["omissions"])}
        self.assertEqual(self.cut_in(host_file(stale, cap=MAX_BYTES))[0], [])

    def test_a_long_cut_note_is_split_not_clipped(self):
        heads = [f"S{number:02d} {40 + number}P 2027-01-15"
                 for number in range(40)]
        notes = cut_notes(heads)
        self.assertGreater(len(notes), 1)
        self.assertTrue(all(len(note) <= OMISSION_CHARS for note in notes))
        self.assertTrue(all(self.CUT.match(note) for note in notes))
        self.assertEqual([name for note in notes
                          for name in self.CUT.match(note).group(2).split(", ")],
                         heads)
        # Fitted at the tightest reachable cap: every option past the
        # first is named.
        symbols = [f"S{number:02d}" for number in range(25)]
        whole = with_verdicts([verdict_line(symbol, 40 + number)
                               for number, symbol in enumerate(symbols)])
        cap = tightest_fit(whole)
        host = host_file(whole, cap=cap)
        named, lines = self.cut_in(host)
        self.assertEqual(len(named), 24)
        self.assertGreater(len(lines), 1)
        self.assertEqual(host_file(host, cap=cap), host)

    def test_the_guide_names_what_the_fit_does_to_verdicts(self):
        reading = guide()["reading"]
        # The words the file shows (a short line's ending, a cut note's
        # start and end) are in the sentence that says what is trimmed.
        sentence = reading[reading.index("A section a run acts on"):]
        self.assertIn("roll_run's mac_verdicts", sentence)
        self.assertIn(SHORT_FORM, sentence)
        self.assertIn("cut to fit", sentence)
        self.assertIn("omissions", sentence)
        self.assertIn("verify their reads before staging", sentence)
        whole = with_verdicts(self.many_options())
        host = host_file(whole, cap=tightest_fit(whole))
        shown = " ".join(host["omissions"]) + " ".join(next(
            d for d in host["duties"] if d["id"] == "roll_run")["mac_verdicts"])
        for word in (SHORT_FORM, "cut to fit", "verify their reads before staging"):
            self.assertIn(word, shown)


class GuideTests(unittest.TestCase):

    def test_the_guide_keeps_the_count_word_rule_and_is_never_shed(self):
        for duty_id, text in guide()[GUIDE_DUTIES].items():
            self.assertIsNone(COUNT_WORDS.search(PER_RUN_CAP.sub("", text)),
                              duty_id)
        self.assertIn(GUIDE_SECTION, FEEDBACK_NEVER_SHED)
        self.assertEqual(MAX_BYTES, WORK_ORDER_MAX_BYTES)
        self.assertLess(TARGET_BYTES, MAX_BYTES)


class PinnedOrderTests(unittest.TestCase):
    """The size gate: the whole order run_host_cycle built from the real
    inputs of 2026-10-29 21:16Z (the Mac's read model without the sections
    the host's file omits and without the filler; all of it was published
    in NEXT_RUN or FEEDBACK). That day the old trim cut do_not_revisit,
    due_forecasts, open_cards, scan_candidates and every memory packet to
    fit. A pinned snapshot, so a data commit never turns a gate red;
    ops/decision_quality DQ10 and the brain report watch the live file."""

    def test_it_fits_the_target_and_cuts_nothing(self):
        from .privacy_boundary import scan_document, violations

        whole = pinned()
        self.assertEqual(violations(scan_document("next_run", whole)), [])
        self.assertGreater(len(dumps(whole).encode("utf-8")), MAX_BYTES)
        host = host_file(whole)
        size = len(dumps(host).encode("utf-8"))
        # 22,367 bytes on the day: under the target, so the filler has the
        # rest and the day's growth 1,500 bytes before the cap.
        self.assertLessEqual(size, TARGET_BYTES)
        self.assertEqual(omission_sections(host["omissions"]), {
            "shed": [], "moved": [], "dropped": [], "over_cap": None})
        self.assertEqual(set(host), set(whole))
        for key in ("due_forecasts", "fired_triggers",
                    "decision_ledger", "roll_queue", "session_prep",
                    "risk_flags", "premium_hints", "rules_due", "book_feed",
                    "pending_staged_candidates"):
            self.assertEqual(host[key], whole[key], key)
        said = host["continuation"]["last_decision_rationale"]
        self.assertEqual(
            {**host["continuation"], "last_decision_rationale": None},
            {**whole["continuation"], "last_decision_rationale": None})
        self.assertTrue(said == whole["continuation"][
            "last_decision_rationale"] or whole["session_prep"][
                "text"].startswith(whole["continuation"][
                    "last_decision_rationale"]))
        for key in ("do_not_revisit", "candidates", "open_cards",
                    "open_instructions", "scan_candidates", "adopted_rules"):
            self.assertEqual(len(host[key]), len(whole[key]), key)
        self.assertEqual(
            [(row["card_id"], row["status"]) for row in host["open_cards"]],
            [(row["card_id"], row["status"]) for row in whole["open_cards"]])
        self.assertEqual(
            [(row["instruction_id"], row["symbol"], row.get("record"),
              row.get("payoff")) for row in host["open_instructions"]],
            [(row["instruction_id"], row["symbol"], row.get("record"),
              row.get("payoff")) for row in whole["open_instructions"]])
        # Duties with their due detail (in the guide) and the roll verdicts:
        # a done duty says only that it is done, by whom and its result.
        left_out = lambda row: (  # noqa: E731
            ("label", "due_at") if row.get("status") == "done" else
            ("label", "mac_verdicts", "mac_verdicts_all"))
        keys = lambda rows: [  # noqa: E731
            {key: value for key, value in row.items()
             if key not in left_out(row)} for row in rows
            if row["id"] != "calibration_forecasts"]
        self.assertEqual(keys(host["duties"]), keys(whole["duties"]))
        assert_verdicts_kept(self, whole["duties"][0], host["duties"][0])
        theses, full = host["theses"], whole["theses"]
        self.assertEqual(
            [(row.get("draft_id") or Path(row["path"]).stem, row["symbol"],
              row.get("path")) for row in theses["drafts"]],
            [(row["draft_id"], row["symbol"], row.get("path"))
             for row in full["drafts"]])
        self.assertEqual(
            [(row["version_id"], row["stale"], row.get("passing_strikes"),
              row.get("latest_verdict"),
              row.get("last_results", "unknown"),
              row.get("next_results", "unknown"))
             for row in theses["versions"]],
            [(row["version_id"], row["stale"], row.get("passing_strikes"),
              row.get("latest_verdict"), row["last_results"],
              row["next_results"]) for row in full["versions"]])
        self.assertEqual([row["symbol"] for row in theses["thesis_needed"]],
                         [row["symbol"] for row in full["thesis_needed"]])
        self.assertEqual(host_file(host), host)

    def test_stress_close_worst_case_keeps_two_kilobytes_of_headroom(self):
        from .stress_close import OPTIONS_REF, REASON, SCHEMA, cached_duty, duty

        terms = [{"symbol": f"SYM{chr(65+i)}", "right": "PUT",
                  "strike": float(50+i), "expiry": "2028-01-21"}
                 for i in range(21)]
        now = datetime(2026, 11, 2, 15, 1, tzinfo=timezone.utc)
        plan = {"schema": SCHEMA, "generated_at": "2026-11-01T12:00:00+00:00",
                "valid_until": "2026-11-09T12:00:00+00:00",
                "statement_date": "2026-10-29", "reason_class": REASON,
                "options": terms}
        stress = duty({"recommendation": plan, "options": terms,
                       "completed": [], "source": "Mac"},
                      now=now, in_session=True)
        stress["label"] += DUE_DETAIL["stress_close"]
        whole = pinned()
        whole["duties"].append(stress)
        host = host_file(whole)
        self.assertLessEqual(len(dumps(host).encode()), 22_000)
        self.assertEqual(omission_sections(host["omissions"])["dropped"], [])
        row = next(row for row in host["duties"] if row["id"] == "stress_close")
        self.assertEqual(row["options"], terms)
        self.assertEqual(row["recommendation"]["options"], OPTIONS_REF)
        self.assertEqual(dumps(host_file(whole)), dumps(host_file(host)))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "NEXT_RUN.json"
            path.write_text(dumps(host))
            self.assertEqual(cached_duty(path)["recommendation"], plan)
        from .test_feedback_diet import PinnedInputsTests
        feedback = PinnedInputsTests()
        feedback.setUp()
        rules = {row["rule_id"]: row["statement"]
                 for row in feedback.inputs["rules"]["approved"]}
        for row in whole["adopted_rules"]:
            self.assertEqual(row["statement"], rules[row["rule_id"]])


class WriteTests(unittest.TestCase):

    def write(self, **kwargs):
        directory = Path(tempfile.mkdtemp(prefix="sovereign-next-run-"))
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        inputs = directory / "host_input"
        inputs.mkdir()
        return write_next_run(
            inputs, feedback={},
            now=datetime(2026, 10, 29, 3, 0, tzinfo=timezone.utc), **kwargs)

    def test_write_next_run_keeps_the_whole_order_for_the_mac(self):
        path = self.write()
        text = path.read_text(encoding="utf-8")
        host = json.loads(text)
        whole = load_read_model(path)
        self.assertTrue(read_model_path(path).is_file())
        self.assertEqual(whole["generated_at"], host["generated_at"])
        self.assertIn("idea_funnel", whole)
        self.assertNotIn("idea_funnel", host)
        self.assertEqual(text, dumps(host_file(whole)))
        self.assertEqual(len(text.splitlines()), len(host) + 2)

    def test_what_only_fills_headroom_stops_at_the_target(self):
        from . import event_probabilities, memory_packets, ownership_tags

        calls = {}

        def spy(name):
            def record(order, *args, **kwargs):
                calls[name] = kwargs.get("max_bytes")
                return False
            return record

        with mock.patch.object(memory_packets, "attach_memory_packets",
                               spy("memory_packets")), \
                mock.patch.object(ownership_tags, "attach_next_run_tags",
                                  spy("ownership_tags")), \
                mock.patch.object(event_probabilities,
                                  "attach_next_run_pointer",
                                  spy("event_probabilities")):
            self.write()
        self.assertEqual(calls, {name: TARGET_BYTES for name in FILLER})


class RealOrderGateTests(unittest.TestCase):
    """The real builder on the committed data: the host's NEXT_RUN is the
    host file of the whole order, drops nothing the host acts on and
    FEEDBACK carries the guide it points to. Its size is data, not code:
    PinnedOrderTests gates it on a snapshot and ops/decision_quality DQ10
    reports the live file, so a data commit never turns this red."""

    def test_the_real_order_is_its_host_file(self):
        from .run_host_cycle import main

        profile = Path(tempfile.mkdtemp(prefix="sovereign-real-order-"))
        self.addCleanup(shutil.rmtree, profile, ignore_errors=True)
        # Hard links for what the pass only reads (input artifacts refuse
        # symlinks); host_input and audit (it may write both) are copied.
        # A journal under an audit/ directory keeps the canonical chain
        # scope without the private book (canonical_journal is False).
        def link(source: str, target: str) -> None:
            try:
                os.link(source, target)
            except OSError:
                shutil.copy2(source, target)

        skip = shutil.ignore_patterns(".read_model", "__pycache__")
        for entry in ROOT.iterdir():
            if entry == profile or entry.resolve() in profile.resolve().parents:
                continue
            if entry.name in (".git", "host_input", "audit",
                              ".history_replay_work", "__pycache__"):
                continue
            if entry.is_dir():
                shutil.copytree(entry, profile / entry.name, ignore=skip,
                                copy_function=link)
            else:
                link(entry, profile / entry.name)
        for name in ("host_input", "audit"):
            shutil.copytree(ROOT / name, profile / name, ignore=skip)
        journal = profile / "audit" / "host-cycle.jsonl"
        self.assertIn(main([
            "--input-dir", str(profile / "host_input"),
            "--journal", str(journal), "--refresh-feedback-only"]), (0, 1))
        path = profile / "host_input" / "NEXT_RUN.json"
        text = path.read_text(encoding="utf-8")
        host = json.loads(text)
        whole = load_read_model(path)
        self.assertEqual(text, dumps(host_file(whole)))
        self.assertEqual(omission_sections(host["omissions"])["dropped"], [])
        for key in NEVER_SHED:
            self.assertEqual(key in host, key in whole, key)
        self.assertEqual([row["id"] for row in host["duties"]],
                         [row["id"] for row in whole["duties"]])
        self.assertEqual(
            [row["version_id"] for row in host["theses"]["versions"]],
            [row["version_id"] for row in whole["theses"]["versions"]])
        feedback = json.loads((profile / "host_input" / "FEEDBACK.json")
                              .read_text(encoding="utf-8"))
        # The guide also carries current risk follow-through; static guide
        # equality must not forbid those live recommendations.
        for key, value in guide().items():
            self.assertEqual(feedback[GUIDE_SECTION][key], value, key)


if __name__ == "__main__":
    unittest.main()
