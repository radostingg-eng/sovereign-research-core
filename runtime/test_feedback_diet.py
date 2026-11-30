"""R8 (#416): the host reads a trimmed FEEDBACK.json; the Mac keeps the
full read model beside it (runtime/feedback_diet.py)."""

import json
from copy import deepcopy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from .feedback_diet import (
    DIET_TRIMMED,
    FEEDBACK_HOST_CAP_BYTES,
    HOST_OMITTED,
    LEARNING_SECTIONS,
    NEVER_SHED,
    OMITTED_INSTEAD,
    PLAIN_CARDS_SHOWN,
    SEMANTIC_EXAMPLE_POINTER,
    SHED_FIRST,
    SHED_LAST,
    SHED_ORDER,
    THESES_EMPTY_LIST_CUTS,
    dumps,
    host_feedback,
    load_read_model,
    read_model_path,
    size_bytes,
)
from .host_feedback import write_feedback
from .host_payload_refs import INLINE_KEYS, compact, expand

ROOT = Path(__file__).resolve().parents[1]
RETRY = {"refused_slot": "2026-10-28T20:00:00Z", "must_change_paths": [
    {"json_pointer": "/decision", "required_state": "present"}]}
REFUSED = [{"input": "c.json", "reason": "x", "what_to_fix": [
    {"code": "missing_decision", "means": "m", "fix": "f"}]}]


def payload(**extra):
    return {
        "generated_at": "2026-10-28T21:00:00+00:00",
        "retry_contract": RETRY,
        "refused": REFUSED,
        "next_candidate_template": {"instructions": "start here"},
        "expected_input_shape": {"cognitive_stages": ["x" * 50]},
        "semantic_expected_input_shape": {"decision": {}},
        "reliability": {"gate_summary": {"slot_outcomes": {}}},
        "tool_provenance": {"rows": [1, 2, 3]},
        "admission": {"quality_warnings": ["w"], "continuation": {"a": 1}},
        "host_work": {"a": 1},
        "opportunity_ledger": {"not_shown": 0, "items": [{
            "opportunity_id": "o-1", "state": "watch", "research_state": {},
            "identity_fingerprint": "f" * 64, "revisit_metrics": {"a": 1},
            "recent_history": [{"evidence_refs": ["finding:x"]}]}]},
        **extra,
    }


def refusal_guidance_payload():
    common = {
        "code": "evidence_projection_missing",
        "means": "A synthetic source is not bound to its destination.",
        "fix": "Use the observed source. Do not transmit an unverified instruction.",
        "recorded_deletion": {"proof": ["synthetic"]},
    }
    return {"refused": [{"input": "cycle-synthetic.semantic.json", "what_to_fix": [
        {**deepcopy(common), "detail": "/snapshot/one"},
        {**deepcopy(common), "detail": "/snapshot/two"},
        {**deepcopy(common), "detail": "/snapshot/two"},
        {**deepcopy(common), "detail": "/snapshot/three", "fix": "An override stays distinct."},
        {**deepcopy(common), "detail": "/snapshot/other", "means": "A different explanation."},
        {**deepcopy(common), "detail": "/snapshot/deleted", "recorded_deletion": {"proof": ["other"]}},
        {**deepcopy(common), "detail": "/snapshot/four", "acceptable_primary_record_ids": ["one"]},
        {**deepcopy(common), "detail": "/snapshot/five", "acceptable_primary_record_ids": ["two"]},
        {**deepcopy(common), "detail": "/snapshot/six", "metadata": {"revision": 1}},
        {**deepcopy(common), "detail": "/snapshot/seven", "metadata": {"revision": True}},
        deepcopy(common),
        {**deepcopy(common), "detail": ""},
        {**deepcopy(common), "detail": ""},
        "Synthetic unstructured diagnostic",
    ]}], "one": "Repeated neutral context. " * 12,
        "two": "Repeated neutral context. " * 12}


class HostFeedbackTests(unittest.TestCase):

    def test_adjacent_guidance_groups_round_trip_overrides_and_duplicate_details(self):
        source = refusal_guidance_payload()
        original = deepcopy(source)
        host = compact(source)
        row = host["refused"][0]
        self.assertEqual(row["guidance_format"], "details_v1")
        self.assertEqual(row["what_to_fix"][0]["details"],
                         ["/snapshot/one", "/snapshot/two", "/snapshot/two"])
        self.assertEqual(row["what_to_fix"][0]["fix"],
                         source["refused"][0]["what_to_fix"][0]["fix"])
        self.assertNotIn("$ref", json.dumps(row))
        restored = expand(host)
        self.assertEqual(restored, source)
        self.assertEqual(json.dumps(restored, sort_keys=True), json.dumps(source, sort_keys=True))
        self.assertEqual(compact(restored), host)
        self.assertEqual(source, original)
        restored["refused"][0]["what_to_fix"][0]["recorded_deletion"]["proof"].append("changed")
        self.assertEqual(restored["refused"][0]["what_to_fix"][1]["recorded_deletion"]["proof"],
                         ["synthetic"])

    def test_unrelated_details_fields_are_not_treated_as_grouped_guidance(self):
        source = refusal_guidance_payload()
        source["refused"][0]["what_to_fix"].append(
            {"code": "synthetic", "details": ["not a generated group"]})
        host = compact(source)
        self.assertNotIn("guidance_format", host["refused"][0])
        self.assertEqual(expand(host), source)

    def test_malformed_grouped_guidance_fails_instead_of_losing_error_rows(self):
        for details in ([], ["one"], "not a list", [1, "two"]):
            with self.subTest(details=details), self.assertRaises(ValueError):
                expand({"refused": [{
                    "guidance_format": "details_v1",
                    "what_to_fix": [{"code": "synthetic", "means": "m", "fix": "f",
                                    "details": details}],
                }]})

    def test_item_warning_and_refusal_keys_stay_inline_even_on_repeated_items(self):
        neutral = "Repeated synthetic research context. " * 12
        guidance = {"message": "Synthetic correction guidance. " * 12}
        for key in INLINE_KEYS:
            with self.subTest(key=key):
                item = {"instruction_id": "synthetic", key: guidance}
                source = {"items": [item, item], key: guidance,
                          "one": neutral, "two": neutral}
                host = compact(source)
                self.assertEqual(host["items"], source["items"])
                self.assertEqual(host[key], guidance)
                self.assertEqual(expand(host), source)
                self.assertIn("shared", host)

    def test_no_do_not_transmit_text_can_be_replaced_by_a_reference(self):
        neutral = "Repeated synthetic research context. " * 12
        for message in (
            "staged against the cash-coverage rule: do not transmit",
            "Do NOT  transmit this synthetic instruction; quotes are unchecked.",
            "Synthetic instruction is unsafe: never transmit or submit it.",
        ):
            with self.subTest(message=message):
                source = {
                    "items": [{"message": message}, {"message": message}],
                    "text": [message, message],
                    "one": neutral, "two": neutral,
                }
                host = compact(source)
                self.assertEqual(host["items"], source["items"])
                self.assertEqual(host["text"], source["text"])
                self.assertEqual(expand(host), source)
                self.assertIn("shared", host)
                self.assertEqual(compact(expand(host)), host)

    def test_shared_values_expand_before_context_sensitive_privacy_redaction(self):
        from . import held_quantities as hq

        words = "Current research checks whether the existing position " \
                "sized at 1,230 shares needs a follow-up."
        source = payload(research_candidates={"items": [
            {"symbol": "QRS", "note": words},
            {"symbol": "ABC", "note": words},
            {"symbol": "QRS", "note": words}]})
        encoded = compact(source)
        self.assertIn("shared", encoded)
        book = hq.Held(by_symbol={"QRS": frozenset({1234.0})})
        with patch.object(hq, "load_held", return_value=book):
            redacted, count = hq.redact_published(encoded)
        expected, expected_count = hq.redact_document(source, book)
        self.assertEqual(expand(redacted), expected)
        self.assertEqual(count, expected_count)
        self.assertEqual(expand(encoded), source)

    def test_shared_references_stay_local_literal_and_independently_copied(self):
        value = {"rows": ["synthetic statement " * 20]}
        source = {"one": value, "two": value,
                  "external": {"$ref": "#/other/0"}}
        encoded = compact(source)
        decoded = expand(encoded)
        self.assertEqual(decoded, source)
        decoded["one"]["rows"].append("changed")
        self.assertEqual(decoded["two"], value)
        self.assertEqual(expand(encoded), source)
        self.assertEqual(compact(expand(encoded)), encoded)
        self.assertLess(size_bytes(encoded), size_bytes(source))
        with self.assertRaises(KeyError):
            expand({"shared": {}, "missing": {"$ref": "#/shared/0"}})

    def test_shared_objects_match_by_values_not_dictionary_insertion_order(self):
        value = {"reason": "synthetic explanation " * 12, "status": "open"}
        reversed_keys = {"status": "open", "reason": value["reason"]}
        source = {"one": value, "two": reversed_keys, "three": value}
        encoded = compact(source)
        self.assertEqual(expand(encoded), source)
        self.assertEqual(len(encoded["shared"]), 1)
        self.assertEqual(compact(expand(encoded)), encoded)
        self.assertLess(size_bytes(encoded), size_bytes(source))

    def test_guidance_stays_whole_and_history_leaves(self):
        host = host_feedback(payload())
        self.assertEqual(host["retry_contract"], RETRY)
        self.assertEqual(host["refused"], REFUSED)
        self.assertEqual(host["next_candidate_template"],
                         {"instructions": "start here"})
        for key in ("expected_input_shape", "reliability", "tool_provenance"):
            self.assertNotIn(key, host)
            self.assertIn(key, host["diet"]["omitted"])
        # Where to look instead, only for what a run may need.
        self.assertEqual(host["diet"]["instead"], {
            "expected_input_shape": HOST_OMITTED["expected_input_shape"]})
        self.assertEqual(host["diet"]["trimmed"], DIET_TRIMMED)
        self.assertEqual(host["semantic_expected_input_shape"],
                         SEMANTIC_EXAMPLE_POINTER)
        self.assertEqual(host["admission"], {"quality_warnings": ["w"]})
        self.assertEqual(host["opportunity_ledger"]["items"], [{
            "opportunity_id": "o-1", "state": "watch", "research_state": {},
            "identity_fingerprint": "f" * 64}])
        self.assertEqual(host["diet"]["shed"], [])

    def test_it_is_idempotent(self):
        host = host_feedback(payload())
        self.assertEqual(host_feedback(host), host)

    def test_the_cap_sheds_history_in_order_never_the_guidance(self):
        big = payload(
            execution_blockers={"recent": [{"input": "x" * 400}]},
            research_tree={"nodes": ["y" * 400]},
        )
        present = [key for key in SHED_ORDER if key in host_feedback(big)]
        cap = size_bytes(host_feedback(big)) - 300
        host = host_feedback(big, cap_bytes=cap)
        shed = host["diet"]["shed"]
        self.assertLessEqual(size_bytes(host), cap)
        self.assertTrue(shed)
        self.assertEqual(shed, present[:len(shed)])
        for key in ("retry_contract", "refused", "next_candidate_template",
                    "admission", "host_work"):
            self.assertIn(key, host)
        self.assertEqual(host_feedback(host, cap_bytes=cap), host)

    def test_one_line_per_section(self):
        host = host_feedback(payload())
        text = dumps(host)
        self.assertEqual(json.loads(text), host)
        self.assertEqual(len(text.splitlines()), len(host) + 2)

    def test_the_shed_order_spends_bulk_and_keeps_learning(self):
        # #919: the bulky sections go, the largest first; the small
        # learning sections and what a run acts on never do.
        self.assertEqual(SHED_ORDER, (*SHED_FIRST, *SHED_LAST))
        self.assertEqual(SHED_ORDER, (
            "opportunity_ledger", "research_tree",
            "worker_research_adoption", "execution_blockers"))
        for key in (*LEARNING_SECTIONS, "refused", "retry_contract",
                    "next_candidate_template", "next_work_template",
                    "theses", "decision_ledger", "admission",
                    "decision_cards"):
            self.assertIn(key, NEVER_SHED)
        self.assertFalse(set(NEVER_SHED) & set(SHED_ORDER))
        self.assertFalse(set(HOST_OMITTED) & (set(SHED_ORDER) | set(NEVER_SHED)))
        self.assertLessEqual(set(OMITTED_INSTEAD), set(HOST_OMITTED))
        sections = {key: {"rows": [key + "x" * 400]}
                    for key in (*SHED_ORDER, *LEARNING_SECTIONS)
                    if key != "opportunity_ledger"}
        big = payload(theses={"drafts": ["d" * 400]},
                      decision_ledger={"rows": ["l" * 400]}, **sections)
        full = host_feedback(big)
        # Room for all but about two sections: they go in SHED_ORDER, the
        # opportunity items first, and the rest stay.
        present = [key for key in SHED_ORDER if key in big]
        cap = size_bytes(full) - 600
        host = host_feedback(big, cap_bytes=cap)
        shed = host["diet"]["shed"]
        self.assertEqual(shed, present[:len(shed)])
        self.assertEqual(shed[0], "opportunity_ledger")
        self.assertIn("research_tree", shed)
        self.assertEqual(host["diet"]["notice"], (
            f"FEEDBACK shed: {', '.join(shed)} (over the {cap}-byte cap)"))
        for key in ("execution_blockers", *LEARNING_SECTIONS):
            self.assertIn(key, host)
        # However small the cap, the never-shed sections stay, the
        # learning sections among them.
        starved = host_feedback(big, cap_bytes=1)
        self.assertEqual(starved["diet"]["shed"], [
            key for key in SHED_ORDER if key in big])
        for key in ("retry_contract", "refused", "next_candidate_template",
                    "theses", "decision_ledger", "admission",
                    *LEARNING_SECTIONS):
            self.assertEqual(starved[key], full[key])
        self.assertNotIn("notice", full["diet"])


class SectionTrimTests(unittest.TestCase):

    def test_large_admission_diagnostics_keep_counts_samples_and_journal_link(self):
        from .feedback_diet import ADMISSION_DIAGNOSTIC_TARGET_BYTES

        admission = {
            "cycle_id": "cycle-synthetic-diagnostics",
            "quality_warnings": [
                {"code": f"quality-{i}", "details": [
                    f"row:{n}:" + "synthetic detail " * 20 for n in range(74)],
                 "fix": "synthetic correction " * 40}
                for i in range(24)
            ],
            "quarantined": [
                {"code": f"quality-{i}", "actions": [
                    f"dropped:research[{n}]" for n in range(74)]}
                for i in range(24)
            ],
        }
        source = payload(admission=admission)
        original = json.dumps(source, sort_keys=True)
        host = host_feedback(source)
        summary = host["admission"]["diagnostics_summary"]
        self.assertEqual(summary["full_record"],
                         "cycle-receipt:cycle-synthetic-diagnostics")
        limit = summary["sample_limit_per_code"]
        self.assertGreater(limit, 0)
        diagnostics = {k: host["admission"][k]
                       for k in ("quality_warnings", "quarantined")}
        # The target bounds the samples; each code's fix text stays once.
        for row in diagnostics["quality_warnings"]:
            self.assertEqual(row["fix"], "synthetic correction " * 40)
        self.assertLessEqual(len(json.dumps({
            key: [{name: item for name, item in row.items() if name != "fix"}
                  for row in rows] for key, rows in diagnostics.items()},
            ensure_ascii=False, separators=(",", ":")).encode()),
            ADMISSION_DIAGNOSTIC_TARGET_BYTES)
        for key, field in (("quality_warnings", "details"),
                           ("quarantined", "actions")):
            self.assertEqual(len(diagnostics[key]), 24)
            for i, row in enumerate(diagnostics[key]):
                self.assertEqual(row["code"], f"quality-{i}")
                self.assertEqual(row["count"], 74)
                self.assertEqual(row["not_shown"], 74 - limit)
                self.assertEqual(len(row[field]), limit)
        self.assertEqual(json.dumps(source, sort_keys=True), original)
        self.assertEqual(host_feedback(host), host)
        with tempfile.TemporaryDirectory() as directory:
            path = write_feedback(
                Path(directory), accepted=[], refusals=[], skipped=[],
                admission=admission,
            )
            self.assertEqual(load_read_model(path)["admission"], admission)
            written = json.loads(path.read_text())
            self.assertEqual(written["admission"]["diagnostics_summary"], summary)

    def test_bookkeeping_inside_host_sections_leaves(self):
        warning = {"code": "research_agenda_invalid", "means": "m",
                   "fix": "f"}
        host = host_feedback(payload(
            admission={
                "quality_warnings": [{**warning, "detail": "selected"},
                                     {**warning, "detail": "candidate:0"}],
                "quarantined": [{"action": "dropped:x", "code": "c",
                                 "error": "c:0:long"}],
                "research_delivery": {"status": "partial",
                                      "affected": ["c:0:long"]}},
            opportunity_ledger={"not_shown": 0, "items": [{
                "opportunity_id": "o-1", "state": "watch",
                "rationale": "why it moved last", "research_state": {
                    "missing_information": [
                        {"id": "q1", "status": "open"},
                        {"id": "q0", "status": "resolved"}],
                    "review_triggers": [
                        {"id": "t1", "status": "active"},
                        {"id": "t0", "status": "retired"}],
                    "next_question_id": "q1"}}]},
            decision_cards={"cards": [{
                "card_id": "c-1", "replaced_by": None, "warnings": ["w"],
                "operator_disposition": {"disposition": "unknown",
                                         "source": "none"},
                "change_conditions": [{"id": "k1", "condition": "c",
                                       "observation_rule": "o",
                                       "evidence": ["finding:old"]}],
                "instruction_states": [{"instruction_id": "100",
                                        "destructive_actions": [{"x": 1}]}],
            }]},
            forecast_ledger={"items": [{"forecast_id": "f-1", "metric": {
                "name": "instrument_price", "baseline_value": 1.0,
                "source": {"field": "last.price"}}}]},
            rules={"approved": [{"rule_id": "r-1", "statement": "s",
                                 "checked_by": "host", "predicate": {}}]},
            goals={"recent_closed": [{"goal_id": "g-1", "status": "closed",
                                      "analysis": "a" * 500}]},
        ))
        self.assertEqual(host["admission"]["quality_warnings"], [{
            "code": "research_agenda_invalid",
            "details": ["selected", "candidate:0"], "fix": "f"}])
        self.assertEqual(host["admission"]["quarantined"],
                         [{"code": "c", "actions": ["dropped:x"]}])
        self.assertEqual(host["admission"]["research_delivery"],
                         {"status": "partial"})
        item = host["opportunity_ledger"]["items"][0]
        self.assertNotIn("rationale", item)
        self.assertEqual(item["research_state"], {
            "missing_information": [{"id": "q1", "status": "open"}],
            "review_triggers": [{"id": "t1", "status": "active"}],
            "next_question_id": "q1"})
        self.assertEqual(host["decision_cards"]["cards"], [{
            "card_id": "c-1",
            "change_conditions": [{"id": "k1", "condition": "c",
                                   "observation_rule": "o"}],
            "instruction_states": [{"instruction_id": "100"}]}])
        self.assertEqual(host["forecast_ledger"]["items"][0]["metric"], {
            "name": "instrument_price", "source": {"field": "last.price"}})
        self.assertEqual(host["rules"]["approved"], [
            {"rule_id": "r-1", "statement": "s", "checked_by": "host"}])
        self.assertEqual(host["goals"]["recent_closed"],
                         [{"goal_id": "g-1", "status": "closed"}])
        self.assertEqual(host_feedback(host), host)

    def test_defaults_and_mac_history_leave_what_a_run_reads(self):
        """2026-10-29 (#416): what diet.trimmed says a missing key means,
        and the Mac's history inside sections the host keeps."""
        from .decision_rules import RULES_PROPOSED_MEANS, RULES_WHAT_THIS_MEANS

        chain = {"opinion": "unknown", "broker": "none",
                 "accounting": "not_applicable"}
        cards = [
            {"card_id": "card:cycle:c-1", "subject": "c-1",
             "first_cycle_id": "c-1", "latest_cycle_id": "c-1",
             "change_conditions": [{"id": "k1", "condition": "Q3 lands",
                                    "observation_rule": "o"}],
             "next_trigger": "Q3 lands", "chain": chain},
            {"card_id": "card:x", "subject": "QZXX",
             "first_cycle_id": "c-0", "latest_cycle_id": "c-2",
             "next_trigger": "Gone from IBKR's saved list",
             "chain": {**chain, "broker": "absent_from_listing"}},
        ]
        long_question = "After October 27 earnings, " + "q" * 200
        host = host_feedback(payload(
            decision_cards={"cards": cards},
            forecast_ledger={"items": [
                {"forecast_id": "f-1", "thesis": "why I think so",
                 "supersedes_forecast_id": None,
                 "invalidation_condition": "halted"},
                {"forecast_id": "f-2", "supersedes_forecast_id": "f-1"}]},
            forecast_calibration={"templates": {"ibkr_last": "t"},
                                  "counters": {"last_7_days": {}},
                                  "subjects": [{"subject": "QQY"}],
                                  "defer_to_market": {"in_force": False}},
            admission={"quality_warnings": [
                {"code": "research_without_tool_calls", "fix": "f",
                 "detail": long_question},
                {"code": "research_without_tool_calls", "fix": "f",
                 "detail": "short"}],
                "quarantined": [
                    {"action": "warned_only", "code": "a"},
                    {"action": "dropped:research[1]", "code": "b"},
                    {"action": "dropped:research[2]", "code": "a"}]},
            research_tree={"nodes": [{"path": "strategy/x", "status": "open",
                                      "cycle_id": "c-1", "finding_id": "f",
                                      "latest": "l"}]},
            rules={"proposed": {"count": 0, "rule_ids": []},
                   "what_this_means": RULES_WHAT_THIS_MEANS},
            scan_candidates={"candidates": [{"symbol": "NEW"}]},
            learning_dispositions={"recent": [{"record_id": "r"}]},
        ))
        self.assertEqual(host["decision_cards"]["cards"], [
            {"card_id": "card:cycle:c-1", "subject": "c-1",
             "change_conditions": cards[0]["change_conditions"]},
            cards[1]])
        self.assertEqual(host["forecast_ledger"]["items"], [
            {"forecast_id": "f-1", "invalidation_condition": "halted"},
            {"forecast_id": "f-2", "supersedes_forecast_id": "f-1"}])
        self.assertEqual(host["forecast_calibration"], {
            "templates": {"ibkr_last": "t"},
            "defer_to_market": {"in_force": False}})
        self.assertEqual(host["admission"]["quality_warnings"], [{
            "code": "research_without_tool_calls",
            "details": [long_question[:97] + "...", "short"], "fix": "f"}])
        self.assertEqual(host["admission"]["quarantined"], [
            {"code": "a", "actions": ["warned_only", "dropped:research[2]"]},
            {"code": "b", "actions": ["dropped:research[1]"]}])
        self.assertEqual(host["research_tree"]["nodes"], [
            {"path": "strategy/x", "status": "open", "latest": "l"}])
        means = host["rules"]["what_this_means"]
        self.assertNotIn(RULES_PROPOSED_MEANS, means)
        self.assertIn("proposed rules are not binding", means)
        self.assertIn("rule_lines lists", means)
        self.assertNotIn("learning_dispositions", host)
        self.assertIn("learning_dispositions", host["diet"]["instead"])
        self.assertEqual(host["scan_candidates"]["candidates"],
                         [{"symbol": "NEW"}])
        self.assertEqual(host_feedback(host), host)
        # A proposed rule keeps the words about it.
        host = host_feedback(payload(rules={
            "proposed": {"count": 1, "rule_ids": ["rule-x"]},
            "what_this_means": RULES_WHAT_THIS_MEANS}))
        self.assertEqual(host["rules"]["what_this_means"],
                         RULES_WHAT_THIS_MEANS)




def ledger(total, shown):
    """An opportunity ledger as runtime/opportunity_ledger.py projects it:
    items stop at a count, identity_index (#734) lists every identity."""
    items = [{
        "opportunity_id": f"o-{i}", "state": "watch",
        "identity": {"instrument": f"T{i}", "instrument_type": "equity",
                     "strategy_family": "covered_call"},
        "identity_fingerprint": f"{i}" * 64,
        "research_state": {
            "missing_information": [{
                "id": f"q-{i}", "status": "open", "question": "Margin path?",
                "why_it_matters": "It sets the strike."}],
            "review_triggers": [{
                "id": f"t-{i}", "status": "active",
                "condition": "Q3 results on November 5, 2026"}]},
        "evidence": ["finding:earnings_playbook-1"],
        "evidence_record_ids": ["rec-1"],
        "recent_history": [{"evidence_refs": ["finding:x"],
                            "evidence_record_ids": ["rec-2"],
                            "rationale": "r" * 300}],
        "next_question_metrics": {"a": 1}, "revisit_metrics": {"b": 2},
    } for i in range(total)]
    return {
        "total": total, "counts_by_state": {"watch": total},
        "items": items[:shown], "not_shown": total - shown,
        "identity_index": [{
            "opportunity_id": row["opportunity_id"], "state": "watch",
            "instrument": row["identity"]["instrument"],
            "strategy_family": "covered_call"} for row in items],
        "what_this_means": "w",
    }


class ForecastItemTests(unittest.TestCase):

    def test_part_b_b4_fields_stay(self):
        # Part B B4: a forecast the Mac measures (measured_by mac_resolver)
        # gets no forecast_outcomes row from the host.
        item = {"forecast_id": "f-1", "measured_by": "mac_resolver",
                "registration_status": "registered", "decision": "d" * 99}
        host = host_feedback(payload(forecast_ledger={"items": [item]}))
        self.assertEqual(host["forecast_ledger"]["items"], [{
            "forecast_id": "f-1", "measured_by": "mac_resolver",
            "registration_status": "registered"}])


class ReaderTests(unittest.TestCase):
    """Every ops reader that may load the host's file instead of the read
    model (a fresh clone, Azure, or the window after a cloud pass) gets
    what it needs, or refuses as it does for a truncated ledger."""

    def test_identity_index_stays_whole_even_when_the_cap_sheds(self):
        from ops.azure_worker import select_discovery_target

        full = payload(opportunity_ledger=ledger(total=3, shown=1))
        index = full["opportunity_ledger"]["identity_index"]
        host = host_feedback(full)
        starved = host_feedback(full, cap_bytes=1)
        self.assertIn("opportunity_ledger", starved["diet"]["shed"])
        self.assertEqual(starved["opportunity_ledger"]["items"], [])
        self.assertEqual(starved["opportunity_ledger"]["not_shown"], 3)
        self.assertEqual(host_feedback(starved, cap_bytes=1), starved)
        expected = select_discovery_target(full)["existing_identities"]
        self.assertEqual(len(expected), 3)
        for view in (host, starved):
            self.assertEqual(view["opportunity_ledger"]["identity_index"],
                             index)
            self.assertEqual(select_discovery_target(view)[
                "existing_identities"], expected)
        # Through the file, with no read model beside it.
        directory = Path(tempfile.mkdtemp(prefix="sovereign-clone-"))
        path = directory / "FEEDBACK.json"
        path.write_text(dumps(host), encoding="utf-8")
        loaded = load_read_model(path)
        self.assertEqual(select_discovery_target(loaded)[
            "existing_identities"], expected)

    def test_the_other_readers_get_the_same_or_refuse(self):
        from datetime import datetime, timezone

        from ops.astra_analysts import select_analyst_targets
        from ops.azure_worker import select_target
        from ops.thesis_targets import ledger_event_dates

        full = payload(opportunity_ledger=ledger(total=1, shown=1))
        host = host_feedback(full)
        self.assertIsNotNone(select_target(full))
        self.assertEqual(select_target(host), select_target(full))
        self.assertTrue(ledger_event_dates(full, "T0"))
        self.assertEqual(ledger_event_dates(host, "T0"),
                         ledger_event_dates(full, "T0"))
        now = datetime(2026, 10, 29, tzinfo=timezone.utc)
        self.assertTrue(select_analyst_targets(full, now=now))
        # Its packet needs evidence the host file leaves out.
        self.assertEqual(select_analyst_targets(host, now=now), [])

    def test_draft_verdicts_and_the_ledger_freeze_are_never_trimmed(self):
        theses = {
            "drafts": [{"draft_id": "draft-1", "symbol": "QZXX"}],
            "draft_verdicts": [{"draft_id": "draft-1", "verdict": "rejected",
                                "reason": "no source check"}],
            "unchecked_adoptions": [{"version_id": "v-2", "symbol": "QKVQ"}],
        }
        decision_ledger = {
            "rows": 1,
            "frozen": {"rows": 1, "agreed": 1},
            "last_verdicts": [{"symbol": "QZXX", "verdict": "rejected",
                               "vs_frozen": "agreed", "card_id": "c-1"}],
        }
        full = payload(theses=theses, decision_ledger=decision_ledger)
        for cap in (FEEDBACK_HOST_CAP_BYTES, 1):
            with self.subTest(cap=cap):
                host = host_feedback(full, cap_bytes=cap)
                self.assertEqual(host["theses"], theses)
                self.assertEqual(host["decision_ledger"], decision_ledger)


class DietOf20261030Tests(unittest.TestCase):
    """DQ10, 2026-10-30: the host's file was 176,421 bytes against its
    170,000 target. Each trim keeps what a run reads or says, in
    diet.trimmed, what a missing key means."""

    def host(self, **sections):
        host = host_feedback(payload(**sections))
        self.assertEqual(host_feedback(host), host)
        return expand(host)

    def test_a_card_leaves_out_what_nearly_every_card_has(self):
        card = {"card_id": "card:cycle:c-1", "card_kind": "decision",
                "subject": "c-1", "status": "wait",
                "change_conditions": [{"id": "k", "condition": "A synchro"
                                       "nized chain returns bid and ask",
                                       "observation_rule": "o"}],
                # The Mac clipped the trigger; it still starts the condition.
                "next_trigger": "A synchronized chain returns",
                "instruction_lifecycle_state": "unknown", "is_open": True,
                "needs_action": False}
        closed = {**card, "card_id": "card:cycle:c-2", "is_open": False,
                  "needs_action": True, "next_trigger": "something else"}
        host = self.host(decision_cards={"cards": [card, closed]})
        self.assertEqual(host["decision_cards"]["cards"][0], {
            "card_id": "card:cycle:c-1", "subject": "c-1", "status": "wait",
            "change_conditions": card["change_conditions"]})
        self.assertEqual(host["decision_cards"]["cards"][1], {
            "card_id": "card:cycle:c-2", "subject": "c-1", "status": "wait",
            "change_conditions": card["change_conditions"],
            "next_trigger": "something else", "is_open": False,
            "needs_action": True})

    def test_only_the_latest_cards_with_nothing_to_do_show(self):
        plain = [{"card_id": f"card:cycle:c-{i}", "status": "wait"}
                 for i in range(PLAIN_CARDS_SHOWN + 2)]
        action = {"card_id": "card:cycle:old", "needs_action": True}
        instruction = {"card_id": "card:saved:1", "card_kind": "saved_instruction",
                       "instruction_ids": ["100"]}
        listed = [*plain[:2], action, *plain[2:], instruction]
        host = self.host(decision_cards={
            "cards": listed, "count": 99, "not_shown": 5})
        shown = [card["card_id"] for card in host["decision_cards"]["cards"]]
        self.assertEqual(shown, [
            "card:cycle:c-0", "card:cycle:c-1", "card:cycle:old",
            "card:cycle:c-2", "card:saved:1"][:len(shown)])
        # Cards that need action or carry an instruction always show.
        self.assertIn("card:cycle:old", shown)
        self.assertIn("card:saved:1", shown)
        self.assertEqual(len(shown), PLAIN_CARDS_SHOWN + 2)
        self.assertEqual(host["decision_cards"]["not_shown"], 7)
        self.assertEqual(host["decision_cards"]["count"], 99)

    def test_a_forecast_not_yet_due_or_measured_leaves_its_source(self):
        def item(name, status, target):
            return {
                "forecast_id": name, "measurement_status": status,
                "target_at": target, "registration_status": "active",
                "metric": {"name": "instrument_price", "source": {
                    "field": "last.price", "instrument_ref": "QZXX",
                    "stable_ref": "NASDAQ:QZXX", "tool": "IBKR"}},
                "expectation": {"kind": "direction", "direction": "up",
                                "lower_bound": None, "upper_bound": None},
                "invalidation_condition": "halted"}

        host = self.host(forecast_ledger={"items": [
            item("future", "open", "2026-11-04T15:00:00Z"),
            item("due", "open", "2026-10-28T15:00:00Z"),
            item("measured", "measured", "2026-10-20T15:00:00Z"),
            item("unreadable", "open", "soon")]})
        future, due, measured, unreadable = host["forecast_ledger"]["items"]
        for row in (future, measured):
            self.assertEqual(row["metric"]["source"],
                             {"instrument_ref": "QZXX"})
            self.assertNotIn("invalidation_condition", row)
        # Whole once due, and whenever the time cannot be read.
        for row in (due, unreadable):
            self.assertEqual(row["metric"]["source"]["stable_ref"],
                             "NASDAQ:QZXX")
            self.assertEqual(row["invalidation_condition"], "halted")
        for row in host["forecast_ledger"]["items"]:
            self.assertEqual(row["expectation"],
                             {"kind": "direction", "direction": "up"})
            self.assertNotIn("registration_status", row)

    def test_scan_candidates_are_nextruns_short_rows(self):
        from .scan_candidates import MAX_NEXT_RUN_ROWS, next_step

        def row(symbol, status, **extra):
            thesis = {"status": status, **extra}
            return {"symbol": symbol, "why": "w" * 300, "brief": f"b-{symbol}",
                    "metrics": {"rank": 1}, "sources": ["leaps_scan"],
                    "thesis": thesis, "next_step": next_step(thesis)}

        rows = [row("AAA", "none"), row("BBB", "adopted",
                                        version_id="thesis:BBB:v1")]
        rows += [row(f"N{i}", "none") for i in range(MAX_NEXT_RUN_ROWS)]
        host = self.host(scan_candidates={
            "scan": {"status": "ran", "words": "LEAPs scan ran"},
            "count": len(rows), "candidates": rows, "not_shown": 1,
            "what_this_means": "long"})
        scan = host["scan_candidates"]
        self.assertEqual(scan["scan"]["words"], "LEAPs scan ran")
        self.assertEqual(scan["candidates"][:2], [
            {"symbol": "AAA", "why": "b-AAA", "thesis": "none"},
            {"symbol": "BBB", "why": "b-BBB",
             "thesis": "adopted thesis:BBB:v1",
             "next_step": row("BBB", "adopted",
                              version_id="thesis:BBB:v1")["next_step"]}])
        self.assertEqual(len(scan["candidates"]), MAX_NEXT_RUN_ROWS)
        self.assertEqual(scan["not_shown"], 1 + len(rows) - MAX_NEXT_RUN_ROWS)
        self.assertNotEqual(scan["what_this_means"], "long")
        # Without a brief the why is the start of the long one.
        plain = self.host(scan_candidates={"candidates": [
            {"symbol": "CCC", "why": "x" * 400, "thesis": {"status": "none"},
             "next_step": "n"}]})
        self.assertEqual(len(plain["scan_candidates"]["candidates"][0]["why"]),
                         160)
        self.assertNotIn("scan_candidates", host["diet"]["omitted"])

    def test_history_the_host_does_not_act_on_shrinks(self):
        rows = [{"worker_record_id": f"w-{i}", "worker_id": "w",
                 "cycle_id": "c", "disposition": "deferred",
                 "question_adoptions": [], "question_adoptions_not_shown": 0}
                for i in range(2)]
        rows[1]["question_adoptions"] = [{"question_id": "q"}]
        outcome = {"decided_at": "t", "decision": "wait", "rationale": "r",
                   "position_change_pct": {}, "net_liquidation_change_pct": None}
        excluded = [f"cycle-{i}.json" for i in range(9)]
        host = self.host(
            worker_research_adoption={"recent": rows},
            decision_outcomes={"decisions": [outcome]},
            recent_input_selection={
                "inputs_considered": ["a.json"],
                "inputs_excluded_without_valid_receipt": excluded})
        self.assertEqual(host["worker_research_adoption"]["recent"], [
            {"worker_record_id": "w-0", "disposition": "deferred",
             "question_adoptions": [], "question_adoptions_not_shown": 0},
            {"worker_record_id": "w-1", "disposition": "deferred",
             "question_adoptions": [{"question_id": "q"}],
             "question_adoptions_not_shown": 0}])
        self.assertEqual(host["decision_outcomes"]["decisions"], [
            {"decided_at": "t", "decision": "wait", "rationale": "r"}])
        selection = host["recent_input_selection"]
        self.assertEqual(selection["inputs_excluded_without_valid_receipt"],
                         excluded[-5:])
        self.assertEqual(selection["inputs_excluded_not_shown"], 4)
        self.assertEqual(selection["inputs_considered"], ["a.json"])

    def test_a_repeat_of_something_else_in_the_file_says_so(self):
        line = "no chain read since 2026-09-16"
        host = self.host(
            theses={"versions": [{"version_id": "thesis:X:v1",
                                  "passing_strikes": {"line": line}},
                                 {"version_id": "thesis:Y:v1",
                                  "passing_strikes": {"line": "other"}}]},
            decision_ledger={"last_verdicts": [
                {"symbol": "X", "passing_strikes": f"thesis:X:v1: {line}"},
                {"symbol": "Y", "passing_strikes": "thesis:Y:v1: changed"},
                {"symbol": "Z"}]},
            decision_cards={"cards": [{"card_id": "card:cycle:c-1",
                                       "rationale": "QQZ: wait."}]},
            recent_reasoning={"cycles": [
                {"cycle_id": "c-1", "decision": "wait",
                 "rationale": "QQZ: wait."},
                {"cycle_id": "c-0", "decision": "wait",
                 "rationale": "QQZ: wait."}]})
        self.assertEqual(
            [row.get("passing_strikes") for row in
             host["decision_ledger"]["last_verdicts"]],
            ["thesis:X:v1: as in theses.versions", "thesis:Y:v1: changed",
             None])
        self.assertEqual(host["recent_reasoning"]["cycles"], [
            {"cycle_id": "c-1", "decision": "wait"},
            {"cycle_id": "c-0", "decision": "wait", "rationale": "QQZ: wait."}])

    def test_the_last_focused_run_loses_the_macs_quarantine_list(self):
        host = self.host(host_work={"latest": {
            "next_step": "n", "research_delivery": {
                "status": "degraded", "affected": ["tool_provenance_invalid:0"],
                "warning_count": 1}}})
        self.assertEqual(host["host_work"]["latest"], {
            "next_step": "n", "research_delivery": {
                "status": "degraded", "warning_count": 1}})

    def test_every_missing_key_is_said_in_diet_trimmed(self):
        for words in ("card_kind", "is_open", "needs_action",
                      "instruction_lifecycle_state", "not_shown",
                      "registration_status", "instrument_ref",
                      "invalidation_condition", "inputs_excluded_not_shown",
                      "worker_research_adoption", "decision_outcomes",
                      "as in theses.versions", "recent_reasoning",
                      "opportunity_ledger"):
            self.assertIn(words, DIET_TRIMMED)


class DietOf20261031Tests(unittest.TestCase):
    """DQ10 follow-up, 2026-10-31: the first live FEEDBACK after the 160 KB
    target was 159,779 bytes. What describes nothing this run has, and what
    the host wrote itself, leaves; the fix of a warning code never does."""

    def host(self, **sections):
        host = host_feedback(payload(**sections))
        self.assertEqual(host_feedback(host), host)
        return host

    def test_the_cards_legend_keeps_what_staging_asks_until_an_instruction_exists(self):
        from .decision_cards import (
            CARDS_MEANS, CARDS_MEANS_FLEX, CARDS_MEANS_HEAD,
            CARDS_MEANS_LIFECYCLE, CARDS_MEANS_PAYOFF, FOLLOW_UP_ROWS,
            FOLLOW_UP_STATES, STAGING_ROWS)

        self.assertEqual(FOLLOW_UP_ROWS, FOLLOW_UP_STATES + STAGING_ROWS)
        plain = {"card_id": "card:cycle:c-1", "status": "wait"}
        idle = self.host(decision_cards={
            "cards": [plain], "what_this_means": CARDS_MEANS,
            "open_instructions": [], "needs_action_count": 0,
            "flex_fills": []})["decision_cards"]["what_this_means"]
        self.assertEqual(idle, CARDS_MEANS_HEAD + STAGING_ROWS)
        # The roll's shape and what flags a card stay: a run stages from them.
        for words in ("A roll's decision.instruction", "legs [BUY_TO_CLOSE",
                      "withdrawn in your next run (B7)"):
            self.assertIn(words, idle)
        # With flex_fills, what they are.
        flex = self.host(decision_cards={
            "cards": [plain], "what_this_means": CARDS_MEANS,
            "open_instructions": [], "needs_action_count": 0,
            "flex_fills": [{"instruction_id": "1"}]}
        )["decision_cards"]["what_this_means"]
        self.assertEqual(flex, CARDS_MEANS_HEAD + CARDS_MEANS_FLEX
                         + STAGING_ROWS)
        # Whole when an instruction is open, a card carries one or needs
        # action, and when the Mac's legend is not the one this knows.
        for cards in (
                {"cards": [plain], "open_instructions": [{"instruction_id": "1"}]},
                {"cards": [{**plain, "instruction_ids": ["1"]}]},
                {"cards": [{**plain, "card_kind": "saved_instruction"}]},
                {"cards": [plain], "needs_action_count": 1}):
            with self.subTest(cards=cards):
                words = self.host(decision_cards={
                    "what_this_means": CARDS_MEANS, **cards}
                )["decision_cards"]["what_this_means"]
                self.assertEqual(words, CARDS_MEANS)
        other = self.host(decision_cards={
            "cards": [plain], "what_this_means": "older words"}
        )["decision_cards"]["what_this_means"]
        self.assertEqual(other, "older words")
        for part in (CARDS_MEANS_LIFECYCLE, CARDS_MEANS_PAYOFF,
                     FOLLOW_UP_STATES):
            self.assertNotIn(part, idle)

    def test_the_hosts_own_last_scouting_pass_keeps_its_counts(self):
        host = self.host(market_scout={
            "available": True, "cycle_id": "c-1",
            "scope": {"description": "d", "limitations": ["l"]},
            "budget": {"deep_dives": 1, "rationale": "why"},
            "usage": {"deep_dives": 0}, "candidate_count": 1,
            "candidates": [{"candidate_id": "scout-x", "trigger": "t",
                            "identity": {"instrument": "qyzw",
                                         "thesis_key": "k"},
                            "identity_fingerprint": "f" * 64,
                            "rationale": "r"}],
            "report_ceremony": {"status": "active"}})["market_scout"]
        self.assertEqual(host, {
            "available": True, "cycle_id": "c-1", "budget": {"deep_dives": 1},
            "usage": {"deep_dives": 0}, "candidate_count": 1,
            "candidates": [{"candidate_id": "scout-x", "instrument": "qyzw"}],
            "report_ceremony": {"status": "active"}})

    def test_a_legend_loses_what_describes_nothing_this_run_has(self):
        from .feedback_diet import (
            ADOPTION_MEANS, INBOX_CEREMONY_CUT, INBOX_LEGEND_CUTS)

        inbox = ("Optional leads." + INBOX_LEGEND_CUTS[0]
                 + INBOX_CEREMONY_CUT + " They never establish evidence.")
        theses_means = ("Versions."
                        + THESES_EMPTY_LIST_CUTS["unchecked_adoptions"]
                        + THESES_EMPTY_LIST_CUTS["legacy_files"] + " Done.")
        adoption = {"what_this_means": "These measure host handling of "
                    "optional worker leads. long", "disposition_ceremony": {
                        "status": "retired"}}
        host = self.host(
            research_inbox={"what_this_means": inbox, "items": []},
            worker_research_adoption=adoption,
            theses={"what_this_means": theses_means, "versions": [],
                    "unchecked_adoptions": [{"version_id": "v-1"}]},
            decision_ledger={"thesis_scores": {
                "count": 0, "recent": [], "pending": [],
                "what_this_means": "scores"}},
            instruction_expiry={"due_count": 0, "items": [],
                                "what_this_means": "expiry"})
        self.assertEqual(host["research_inbox"]["what_this_means"],
                         "Optional leads. They never establish evidence.")
        self.assertEqual(host["worker_research_adoption"]["what_this_means"],
                         ADOPTION_MEANS)
        # The sentence about a list stays while the list has rows.
        self.assertEqual(
            host["theses"]["what_this_means"],
            "Versions." + THESES_EMPTY_LIST_CUTS["unchecked_adoptions"]
            + " Done.")
        self.assertNotIn("what_this_means",
                         host["decision_ledger"]["thesis_scores"])
        self.assertNotIn("what_this_means", host["instruction_expiry"])
        # With a score, an expiring instruction or a live ceremony, they stay.
        host = self.host(
            worker_research_adoption={**adoption, "disposition_ceremony": {
                "status": "active"}},
            decision_ledger={"thesis_scores": {
                "count": 1, "what_this_means": "scores"}},
            instruction_expiry={"due_count": 1, "what_this_means": "expiry"})
        self.assertEqual(host["worker_research_adoption"]["what_this_means"],
                         adoption["what_this_means"])
        self.assertEqual(
            host["decision_ledger"]["thesis_scores"]["what_this_means"],
            "scores")
        self.assertEqual(host["instruction_expiry"]["what_this_means"],
                         "expiry")

    def test_a_forecasts_rule_is_derived_and_a_failed_worker_is_no_lead(self):
        def item(name, **expectation):
            return {"forecast_id": name, "measurement_status": "open",
                    "target_at": "2026-10-01T00:00:00Z",
                    "expectation": expectation}

        host = self.host(forecast_ledger={"items": [
            item("up", kind="direction", direction="up",
                 resolution_rule="strictly_above_baseline_ties_false"),
            item("down", kind="direction", direction="down",
                 resolution_rule="strictly_below_baseline_ties_false"),
            item("range", kind="range", lower_bound=1, upper_bound=2,
                 resolution_rule="inside_inclusive_range"),
            # A rule its kind and direction do not give stays.
            item("odd", kind="direction", direction="up",
                 resolution_rule="strictly_below_baseline_ties_false")]},
            research_inbox={"not_shown": 2, "items": [
                {"record_id": "ok", "status": "completed"},
                {"record_id": "bad", "status": "auth_error",
                 "error": {"code": "auth_error"}}]})
        self.assertEqual(
            [row["expectation"] for row in host["forecast_ledger"]["items"]],
            [{"kind": "direction", "direction": "up"},
             {"kind": "direction", "direction": "down"},
             {"kind": "range", "lower_bound": 1, "upper_bound": 2},
             {"kind": "direction", "direction": "up",
              "resolution_rule": "strictly_below_baseline_ties_false"}])
        self.assertEqual(
            [row["record_id"] for row in host["research_inbox"]["items"]],
            ["ok"])
        self.assertEqual(host["research_inbox"]["not_shown"], 3)

    def test_a_version_does_not_repeat_its_id_and_an_outcome_is_named_not_told(self):
        host = self.host(
            theses={"versions": [
                {"version_id": "thesis:X:v1", "passing_strikes": {
                    "version_id": "thesis:X:v1", "line": "no chain read"}},
                {"version_id": "thesis:Y:v1", "passing_strikes": {
                    "version_id": "thesis:Z:v9", "line": "other"}}]},
            decision_outcomes={"decisions": [
                {"decided_at": "t", "decision": "wait",
                 "rationale": "x" * 200}]})
        self.assertEqual(host["theses"]["versions"][0]["passing_strikes"],
                         {"line": "no chain read"})
        # Another version's block is not this row's own: it stays whole.
        self.assertEqual(host["theses"]["versions"][1]["passing_strikes"], {
            "version_id": "thesis:Z:v9", "line": "other"})
        rationale = host["decision_outcomes"]["decisions"][0]["rationale"]
        self.assertEqual(len(rationale), 80)
        self.assertTrue(rationale.endswith("..."))

    def test_compacted_admission_warnings_keep_the_fix_of_their_code(self):
        warnings = [{"code": f"code-{i}", "fix": f"fix {i} " * 30,
                     "details": [f"d{n}" * 30 for n in range(40)]}
                    for i in range(6)]
        host = host_feedback(payload(admission={
            "cycle_id": "c-1", "quality_warnings": warnings}))
        rows = host["admission"]["quality_warnings"]
        self.assertIn("diagnostics_summary", host["admission"])
        self.assertEqual([row["fix"] for row in rows],
                         [row["fix"] for row in warnings])
        self.assertEqual([row["count"] for row in rows], [40] * 6)
        self.assertEqual(host_feedback(host), host)


class ReadModelTests(unittest.TestCase):

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="sovereign-diet-")
        self.addCleanup(temporary.cleanup)
        self.dir = Path(temporary.name)

    def test_write_feedback_keeps_the_full_model_for_the_mac(self):
        path = write_feedback(
            self.dir, accepted=[], refusals=[], skipped=[],
            reliability={"scope": {"kind": "r8"}},
            tool_provenance={"rows": [1]})
        host = json.loads(path.read_text(encoding="utf-8"))
        model = load_read_model(path)
        self.assertNotIn("reliability", host)
        self.assertEqual(model["reliability"], {"scope": {"kind": "r8"}})
        self.assertEqual(model["generated_at"], host["generated_at"])
        self.assertTrue(read_model_path(path).is_file())
        # An idle pass rewrites neither file.
        before = path.read_text(encoding="utf-8")
        write_feedback(self.dir, accepted=[], refusals=[], skipped=[],
                       reliability={"scope": {"kind": "r8"}},
                       tool_provenance={"rows": [1]}, refresh_only=True)
        self.assertEqual(path.read_text(encoding="utf-8"), before)

    def test_a_model_from_another_pass_is_never_used(self):
        path = self.dir / "FEEDBACK.json"
        path.write_text(json.dumps({"generated_at": "b", "x": 1}))
        read_model_path(path).parent.mkdir()
        read_model_path(path).write_text(
            json.dumps({"generated_at": "a", "x": 2}))
        self.assertEqual(load_read_model(path)["x"], 1)
        read_model_path(path).write_text(
            json.dumps({"generated_at": "b", "x": 3}))
        self.assertEqual(load_read_model(path)["x"], 3)

    def test_grouped_refusals_restore_full_rows_with_missing_or_stale_read_model(self):
        source = payload(**refusal_guidance_payload())
        host = host_feedback(source)
        self.assertEqual(host["refused"][0]["guidance_format"], "details_v1")
        path = self.dir / "FEEDBACK.json"
        path.write_text(dumps(host))
        self.assertEqual(load_read_model(path)["refused"], source["refused"])
        model = {**source, "generated_at": "stale", "full_only": True}
        read_model_path(path).parent.mkdir()
        read_model_path(path).write_text(json.dumps(model))
        self.assertEqual(load_read_model(path)["refused"], source["refused"])
        self.assertNotIn("full_only", load_read_model(path))
        model["generated_at"] = source["generated_at"]
        read_model_path(path).write_text(json.dumps(model))
        self.assertEqual(load_read_model(path), model)


if __name__ == "__main__":
    unittest.main()
