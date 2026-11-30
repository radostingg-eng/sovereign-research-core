"""#416 Phase 5 second slice: operator-approved decision rules, advisory
rule_check records, FEEDBACK ``rules`` and NEXT_RUN ``adopted_rules``."""
import copy
import json
import pathlib
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

from .audit_store import AuditJournal
from .decision_rules import (
    RULE_CHECK_TYPE,
    RULE_SHADOW_START,
    RULE_SHADOW_TYPE,
    adopted_rules_for_work_order,
    evaluate_rule,
    load_rules,
    parse_rule_dispositions,
    persist_rule_checks,
    persist_rule_shadows,
    planned_rule_checks,
    planned_rule_shadows,
    rule_states,
    shadow_rules,
    summarise,
    validate_rule,
)
from . import decision_rules
from .run_host_cycle import main
from .test_run_host_cycle import RecommendedInstructionMustBeStagedTests

REPO = pathlib.Path(__file__).resolve().parent.parent
RULES_DIR = REPO / "brain" / "rules"
TENOR = "rule-short-put-max-tenor"
CALL_ROLL = "rule-no-debit-call-roll-up"
DECIDED = datetime(2026, 11, 2, 15, 0, tzinfo=timezone.utc)


def committed_rule(rule_id):
    return json.loads((RULES_DIR / f"{rule_id}.json").read_text(encoding="utf-8"))


def approved(rule_id, at="2026-11-01T00:00:00Z"):
    return {**committed_rule(rule_id), "approved_at": at}


def check(rule_id, terms, *, decided_at=DECIDED, request=None):
    return evaluate_rule(
        approved(rule_id), terms, decided_at=decided_at, request=request)


def approval_line(rule_id, *, disposition="approve", at="2026-11-01T00:00:00Z",
                  **extra):
    return json.dumps({"rule_id": rule_id, "disposition": disposition,
                       "at": at, **extra})


class RuleFileTests(unittest.TestCase):
    def test_committed_proposals_are_valid_generic_and_unapproved(self):
        rules, warnings = load_rules(RULES_DIR)
        self.assertEqual(warnings, [])
        self.assertEqual(len(rules), 7)
        for rule in rules.values():
            self.assertEqual(rule["status"], "proposed")
            self.assertEqual(rule["action"], "require_justification")
        self.assertEqual(
            {rule_id for rule_id, rule in rules.items()
             if rule["source"] != "private_book_patterns"},
            {"rule-defer-to-market"})

    def test_defer_to_market_is_host_applied_from_mac_calibration(self):
        rule = committed_rule("rule-defer-to-market")
        self.assertEqual(rule["source"], "operator")
        self.assertEqual(rule["predicate"]["evaluable_from"],
                         "forecast_calibration")
        self.assertIsNone(rule["predicate"]["evaluator"])
        self.assertEqual(rule["evaluation_window"]["min_effective_sample"], 20)
        # Only a host-applied predicate may name forecast_calibration.
        self.assertIn("predicate_evaluable_from", validate_rule({
            **committed_rule(TENOR),
            "predicate": {**committed_rule(TENOR)["predicate"],
                          "evaluable_from": "forecast_calibration"}}))
        # Nothing is shadowed for it: the Mac has no instruction evaluator.
        self.assertEqual(
            shadow_rules({rule["rule_id"]: rule},
                         {rule["rule_id"]: {"state": "proposed"}}), [])

    def test_book_specific_text_is_refused(self):
        rule = committed_rule(TENOR)
        for statement, code in (
            ("Do not sell XYZ puts below the current strike unless justified.",
             "privacy:contains_ticker_like_token"),
            ("Do not sell puts expiring 2027-03-19 unless the decision justifies it.",
             "privacy:contains_date"),
            ("Do not sell puts with a strike at 42.5 unless the decision justifies it.",
             "privacy:contains_decimal"),
            ("Do not sell puts in account 12345678 unless the decision justifies it.",
             "privacy:contains_long_number"),
            ("Do not sell puts worth more than $5000 unless the decision justifies it.",
             "privacy:contains_amount"),
        ):
            with self.subTest(code=code):
                self.assertIn(
                    code, validate_rule({**rule, "statement": statement}))

    def test_unknown_keys_bad_action_and_filename_mismatch_are_refused(self):
        rule = committed_rule(TENOR)
        problems = validate_rule(
            {**rule, "motivating": ["episode-1"], "action": "block_staging"},
            filename="other.json",
        )
        self.assertIn("unknown_keys:motivating", problems)
        self.assertIn("action", problems)
        self.assertIn("filename_mismatch", problems)

    def test_an_invalid_file_is_skipped_with_a_warning(self):
        with tempfile.TemporaryDirectory(prefix="rules-") as directory:
            root = pathlib.Path(directory)
            shutil.copy(RULES_DIR / f"{TENOR}.json", root)
            broken = {**committed_rule(CALL_ROLL), "status": "approved"}
            (root / f"{CALL_ROLL}.json").write_text(json.dumps(broken))
            (root / "junk.json").write_text("{")
            rules, warnings = load_rules(root)
        self.assertEqual(list(rules), [TENOR])
        self.assertEqual(len(warnings), 2)


class HostCheckedTriggerTextTests(unittest.TestCase):
    """R8 (#416): host-task.md Rules defers to FEEDBACK rules for what
    each host-checked rule asks at its trigger."""

    def test_every_host_checked_rule_names_its_trigger(self):
        from .work_order import (
            ASSIGNMENT_PLAN_RULE, OVER_CAP_FLAG, QUARTERLY_REVIEW_RULE,
            SHORT_PUT_CAP_RULE)
        text = decision_rules.RULES_WHAT_THIS_MEANS
        self.assertIn("decision.rationale line beginning 'rule <rule_id> "
                      "<cycle_id>:'", text)
        # The line shapes shown are the ones rule_lines reads.
        for line in ("rule rule-assignment-plan-deadline <cycle_id>: <SYM>",
                     "rule rule-quarterly-underwater-review <cycle_id>: "
                     "<SYM> hold|repair|exit"):
            self.assertIn(line, text)
            self.assertIsNotNone(decision_rules._RULE_LINE.search(
                line.replace("<cycle_id>", "cycle-20261029T150000Z-x")
                .replace("<SYM>", "QWK")))
        for rule_id, trigger in (
                (SHORT_PUT_CAP_RULE, f"risk_flags {OVER_CAP_FLAG}"),
                (ASSIGNMENT_PLAN_RULE, "rules_due row with status due"),
                (QUARTERLY_REVIEW_RULE, "duty quarterly_underwater_review")):
            with self.subTest(rule_id=rule_id):
                self.assertIn(f"{rule_id} ", text)
                self.assertIn(trigger, text)


class DispositionParsingTests(unittest.TestCase):
    def test_malformed_lines_are_skipped_and_named(self):
        text = "\n".join([
            "not json",
            "[1]",
            approval_line("rule-unknown-rule"),
            approval_line(TENOR, disposition="approved"),
            approval_line(TENOR, at="2026-11-01T00:00:00"),
            approval_line(TENOR, version=0),
            approval_line(TENOR, note="x" * 301),
            "",
            approval_line(TENOR, note="Adopt the tenor cap.", version=1),
        ])
        rows, warnings = parse_rule_dispositions(
            text, known_rule_ids=[TENOR])
        self.assertEqual(
            [warning.split(": ")[1] for warning in warnings],
            ["invalid_json", "not_an_object",
             "unknown_rule_id:rule-unknown-rule", "invalid_disposition",
             "invalid_at", "invalid_version", "invalid_note"],
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["at"], "2026-11-01T00:00:00Z")
        self.assertEqual(rows[0]["line_number"], 9)

    def test_last_line_wins_and_a_pinned_version_must_match(self):
        rules = {TENOR: committed_rule(TENOR), CALL_ROLL: committed_rule(CALL_ROLL)}
        rows, _ = parse_rule_dispositions("\n".join([
            approval_line(TENOR),
            approval_line(TENOR, disposition="reject", at="2026-11-03T00:00:00Z"),
            approval_line(CALL_ROLL, version=2),
        ]))
        states, warnings = rule_states(rules, rows)
        self.assertEqual(states[TENOR]["state"], "rejected")
        self.assertEqual(states[CALL_ROLL]["state"], "proposed")
        self.assertEqual(len(warnings), 1)


class TenorPredicateTests(unittest.TestCase):
    def test_ibkr_description_expiry_is_counted_from_the_decision_date(self):
        # 2026-11-02 to 2027-03-02 is exactly 120 days.
        within = {"action": "SELL", "contract_description": "XYZ Mar02'27 30 PUT @SMART"}
        beyond = {"action": "SELL", "contract_description": "XYZ Mar03'27 30 PUT @SMART"}
        self.assertEqual(
            check(TENOR, within),
            ("pass", "days_to_expiry_within_max",
             {"days_to_expiry": 120, "max_days": 120, "leg": "single"}))
        self.assertEqual(check(TENOR, beyond)[:2],
                         ("flagged", "days_to_expiry_above_max"))

    def test_explicit_fields_iso_compact_and_occ_forms(self):
        for terms in (
            {"side": "SELL", "right": "P", "expiry": "2027-12-17"},
            {"action": "SELL_TO_OPEN", "contract_description": "XYZ 20271217 40 P"},
            {"action": "SELL", "local_symbol": "XYZ   271217P00040000"},
            {"action": "SELL", "contract_description": "XYZ 17 DEC 2027 40 PUT"},
        ):
            with self.subTest(terms=terms):
                result, _reason, measured = check(TENOR, terms)
                self.assertEqual(result, "flagged")
                self.assertEqual(measured["days_to_expiry"], 410)

    def test_decision_date_is_the_utc_calendar_date(self):
        terms = {"action": "SELL", "contract_description": "XYZ Mar02'27 30 PUT"}
        late = datetime.fromisoformat("2026-11-01T23:30:00-01:00")
        self.assertEqual(check(TENOR, terms, decided_at=late)[2]["days_to_expiry"], 120)

    def test_the_instruction_good_till_expiration_is_not_a_contract_expiry(self):
        saved_row = {"side": "SELL", "right": "PUT",
                     "expiration": "2027-12-17T14:27:47.763Z"}
        self.assertEqual(check(TENOR, saved_row)[:2],
                         ("not_evaluable", "expiry_unknown"))

    def test_rules_apply_only_to_new_short_puts(self):
        for terms, reason in (
            ({"action": "BUY", "contract_description": "XYZ Dec17'27 40 PUT"},
             "not_a_short_option"),
            ({"action": "SELL", "contract_description": "XYZ Dec17'27 40 CALL"},
             "other_right"),
            ({"action": "SELL", "contract_description": "XYZ @SMART"},
             "not_an_option"),
            ({"action": "SELL_TO_CLOSE", "contract_description": "XYZ Dec17'27 40 PUT"},
             "closing_instruction"),
        ):
            with self.subTest(reason=reason):
                self.assertEqual(check(TENOR, terms)[:2], ("pass", reason))

    def test_missing_or_ambiguous_terms_are_not_evaluable(self):
        for terms, reason in (
            (None, "instruction_terms_unresolved"),
            ({"action": "SELL", "symbol": "XYZ"}, "contract_terms_missing"),
            ({"contract_description": "XYZ Dec17'27 40 PUT"}, "side_unknown"),
            ({"action": "SELL", "contract_description": "XYZ 40 PUT"}, "expiry_unknown"),
            ({"action": "SELL", "contract_description": "XYZ 40 PUT / 45 CALL"},
             "right_ambiguous"),
            ({"action": "SELL", "contract_description": "XYZ 2027-12-17 2028-01-21 40 PUT"},
             "expiry_ambiguous"),
        ):
            with self.subTest(reason=reason):
                self.assertEqual(check(TENOR, terms)[:2], ("not_evaluable", reason))
        self.assertEqual(
            check(TENOR, {"action": "SELL", "right": "P", "expiry": "2027-12-17"},
                  decided_at=None)[:2],
            ("not_evaluable", "decision_time_unknown"))

    def test_a_combo_is_judged_by_its_new_leg(self):
        def roll(open_description):
            return {
                "action": "ROLL",
                "legs": [
                    {"action": "BUY_TO_CLOSE",
                     "contract_description": "XYZ Jan21'28 40 PUT"},
                    {"action": "SELL_TO_OPEN",
                     "contract_description": open_description},
                ],
            }

        self.assertEqual(check(TENOR, roll("XYZ Dec18'26 35 PUT"))[:2],
                         ("pass", "days_to_expiry_within_max"))
        result, _reason, measured = check(TENOR, roll("XYZ Jun18'27 35 PUT"))
        self.assertEqual((result, measured["leg"]), ("flagged", "new"))
        described = {
            "action": "ROLL",
            "contract_description": (
                "XYZ roll: BUY TO CLOSE 2026-11-20 40 P / "
                "SELL TO OPEN 2027-06-18 35 P"),
        }
        self.assertEqual(check(TENOR, described)[0], "flagged")
        unlabelled = {"legs": [
            {"action": "BUY", "contract_description": "XYZ Jan21'28 40 PUT"},
            {"action": "SELL", "contract_description": "XYZ Jun18'27 35 PUT"},
        ]}
        self.assertEqual(check(TENOR, unlabelled)[:2],
                         ("not_evaluable", "combo_new_leg_unknown"))

    def test_private_book_predicates_are_never_evaluated_here(self):
        rule = approved("rule-short-put-notional-cap")
        self.assertEqual(
            evaluate_rule(rule, {"action": "SELL"}, decided_at=DECIDED)[:2],
            ("not_evaluable", "predicate_needs_private_book"))


class CallRollPredicateTests(unittest.TestCase):
    def roll(self, close_price, open_price, *, right="CALL", open_strike=60):
        return {"action": "ROLL", "legs": [
            {"action": "BUY_TO_CLOSE", "limit_price": close_price,
             "contract_description": f"XYZ Nov20'26 50 {right}"},
            {"action": "SELL_TO_OPEN", "limit_price": open_price,
             "contract_description": f"XYZ Jan15'27 {open_strike} {right}"},
        ]}

    def test_a_short_call_rolled_up_for_a_debit_is_flagged(self):
        self.assertEqual(check(CALL_ROLL, self.roll(4.0, 2.5))[:2],
                         ("flagged", "call_rolled_up_for_debit"))
        self.assertEqual(check(CALL_ROLL, self.roll(2.0, 2.5))[:2],
                         ("pass", "call_rolled_up_for_credit_or_even"))

    def test_the_combo_limit_decides_when_leg_prices_are_missing(self):
        terms = self.roll(None, None)
        request = {"contract_id_ex": "0;;;1@SMART/1,2@SMART/-1", "side": "BUY"}
        self.assertEqual(
            check(CALL_ROLL, terms, request={**request, "limit_price": 0.4})[0],
            "flagged")
        self.assertEqual(
            check(CALL_ROLL, terms, request={**request, "limit_price": -1.1})[0],
            "pass")
        self.assertEqual(check(CALL_ROLL, terms)[:2],
                         ("not_evaluable", "net_price_unknown"))

    def test_other_instructions_pass(self):
        self.assertEqual(check(CALL_ROLL, self.roll(4.0, 2.5, right="PUT"))[:2],
                         ("pass", "not_a_call_roll"))
        self.assertEqual(check(CALL_ROLL, self.roll(4.0, 2.5, open_strike=50))[:2],
                         ("pass", "not_rolled_up"))
        self.assertEqual(
            check(CALL_ROLL, {"action": "SELL",
                              "contract_description": "XYZ Jan15'27 60 CALL"})[:2],
            ("pass", "not_a_roll"))


BUY_BACK = "rule-short-put-no-outright-buy-back"


def roll_out_rule(right="PUT"):
    rule = committed_rule(BUY_BACK)
    return {**rule, "rule_id": "rule-short-put-roll-lower-strike",
            "predicate": {**rule["predicate"],
                          "evaluator": "short_option_roll_out_without_strike_improvement",
                          "params": {"right": right}}}


class RollOutPredicateTests(unittest.TestCase):
    def roll(self, open_strike, open_expiry="Jun18'27", *, right="PUT"):
        return {"action": "ROLL", "legs": [
            {"action": "BUY_TO_CLOSE",
             "contract_description": f"XYZ Nov20'26 40 {right}"},
            {"action": "SELL_TO_OPEN",
             "contract_description": f"XYZ {open_expiry} {open_strike} {right}"},
        ]}

    def outcome(self, terms, right="PUT", request=None):
        return evaluate_rule(roll_out_rule(right), terms, decided_at=DECIDED,
                             request=request)

    def test_a_put_rolled_out_at_the_same_or_a_higher_strike_is_flagged(self):
        self.assertEqual(validate_rule(roll_out_rule(), filename=None), [])
        self.assertEqual(self.outcome(self.roll(40)), (
            "flagged", "rolled_out_without_strike_improvement",
            {"right": "PUT", "strike": "same", "expiry": "later"}))
        self.assertEqual(self.outcome(self.roll(45))[2]["strike"], "higher")
        self.assertEqual(self.outcome(self.roll(35))[:2],
                         ("pass", "rolled_out_with_strike_improvement"))
        self.assertEqual(self.outcome(self.roll(40, "Nov20'26"))[:2],
                         ("pass", "not_rolled_out"))

    def test_calls_mirror_and_other_instructions_pass_or_are_not_evaluable(self):
        self.assertEqual(self.outcome(self.roll(35, right="CALL"), "CALL")[:2],
                         ("flagged", "rolled_out_without_strike_improvement"))
        self.assertEqual(self.outcome(self.roll(45, right="CALL"), "CALL")[:2],
                         ("pass", "rolled_out_with_strike_improvement"))
        self.assertEqual(self.outcome(self.roll(40, right="CALL"))[:2],
                         ("pass", "other_right"))
        self.assertEqual(self.outcome(LONG_PUT)[:2], ("pass", "not_a_roll"))
        self.assertEqual(self.outcome(self.roll(40, "2027"))[:2],
                         ("not_evaluable", "expiry_unknown"))
        self.assertIn("predicate_params_right", validate_rule(
            {**roll_out_rule(), "predicate": {**roll_out_rule()["predicate"],
                                              "params": {"right": "BOTH"}}}))


class BuyBackPredicateTests(unittest.TestCase):
    def outcome(self, terms, request=None):
        return check(BUY_BACK, terms, request=request)

    def test_a_put_bought_back_on_its_own_is_flagged(self):
        self.assertEqual(
            self.outcome({"action": "BUY_TO_CLOSE",
                          "contract_description": "XYZ Nov20'26 40 PUT"}),
            ("flagged", "bought_back_outright", {"right": "PUT", "role": "close"}))
        self.assertEqual(
            self.outcome({"action": "BUY",
                          "contract_description": "XYZ Nov20'26 40 PUT"})[2],
            {"right": "PUT", "role": "unspecified"})

    def test_rolls_sales_opening_buys_and_calls_pass(self):
        for terms, request, reason in (
            (PUT_ROLL, None, "not_a_single_leg"),
            ({"action": "BUY", "contract_description": "XYZ Nov20'26 40 PUT"},
             COMBO_BUY, "not_a_single_leg"),
            (LONG_PUT, None, "not_a_buy"),
            ({"action": "BUY_TO_OPEN", "contract_description": "XYZ Nov20'26 40 PUT"},
             None, "not_a_closing_buy"),
            ({"action": "BUY", "contract_description": "XYZ Nov20'26 40 CALL"},
             None, "other_right"),
            ({"action": "BUY", "contract_description": "XYZ"}, None, "not_an_option"),
        ):
            with self.subTest(reason=reason):
                self.assertEqual(self.outcome(terms, request)[:2], ("pass", reason))
        self.assertEqual(self.outcome({"action": "BUY", "contract_description":
                                       "XYZ Nov20'26 40"})[:2],
                         ("not_evaluable", "right_unknown"))

    def test_the_proposed_buy_back_rule_is_shadowed_from_the_start(self):
        rules = {BUY_BACK: committed_rule(BUY_BACK)}
        states, _warnings = rule_states(rules, [])
        records = journal_records(
            "c-buy-back", {"action": "BUY_TO_CLOSE",
                           "contract_description": "XYZ Nov20'26 40 PUT"},
            at=RULE_SHADOW_START)
        planned = planned_rule_shadows(records, shadow_rules(rules, states))
        self.assertEqual([(payload["rule_id"], payload["outcome"], payload["reason"])
                          for _id, _causes, payload in planned],
                         [(BUY_BACK, "would_fire", "bought_back_outright")])


def journal_records(cycle_id, instruction, *, at="2026-11-02T15:00:00Z",
                    finalized=True, creates=None, rationale="r"):
    records = [
        {"record_id": f"cycle-receipt:{cycle_id}", "record_type": "cycle_receipt",
         "caused_by": [], "payload": {"cycle_id": cycle_id,
                                      "completed_at": "2026-11-02T15:05:00Z"}},
        {"record_id": f"cycle-stage:{cycle_id}:decision", "record_type": "cycle_stage",
         "caused_by": [f"cycle-receipt:{cycle_id}"],
         "payload": {"cycle_id": cycle_id, "stage_id": "decision",
                     "output": {"rationale": rationale, "instruction": instruction}}},
    ]
    for index, request in enumerate(creates or [{"contract_id_ex": "1@SMART"}]):
        records.append({
            "record_id": f"order-instruction:{cycle_id}:{index}:create",
            "record_type": "order_instruction_event",
            "caused_by": [f"cycle-receipt:{cycle_id}"],
            "payload": {"cycle_id": cycle_id, "operation": "create",
                        "verified_present": True,
                        "instruction_id": f"{cycle_id}-{index}",
                        "request": request, "instruction": request, "at": at},
        })
    if finalized:
        records.append({
            "record_id": f"cycle-finalization:{cycle_id}",
            "record_type": "cycle_finalization",
            "caused_by": [f"cycle-receipt:{cycle_id}"],
            "payload": {"cycle_id": cycle_id},
        })
    return records


LONG_PUT = {"action": "SELL", "contract_description": "XYZ Jun18'27 35 PUT"}
NOTIONAL = "rule-short-put-notional-cap"
NEAR_PUT = {"action": "SELL", "contract_description": "XYZ Dec18'26 35 PUT"}
UNDATED_PUT = {"action": "SELL", "contract_description": "XYZ 40 PUT"}
PUT_ROLL = {"action": "ROLL", "legs": [
    {"action": "BUY_TO_CLOSE", "contract_description": "XYZ Nov20'26 40 PUT"},
    {"action": "SELL_TO_OPEN", "contract_description": "XYZ Jun18'27 35 PUT"},
]}
CALL_ROLL_UP = {"action": "ROLL", "legs": [
    {"action": "BUY_TO_CLOSE", "contract_description": "XYZ Nov20'26 50 CALL"},
    {"action": "SELL_TO_OPEN", "contract_description": "XYZ Jan15'27 60 CALL"},
]}
COMBO_BUY = {"contract_id_ex": "0;;;1@SMART/1,2@SMART/-1", "side": "BUY"}


def shadowed(*lines):
    rules = {rule_id: committed_rule(rule_id)
             for rule_id in (TENOR, CALL_ROLL, NOTIONAL)}
    rows, _warnings = parse_rule_dispositions("\n".join(lines))
    states, _warnings = rule_states(rules, rows)
    return shadow_rules(rules, states)


class ShadowPlanningTests(unittest.TestCase):
    def test_only_proposed_instruction_term_rules_from_the_start_are_shadowed(self):
        self.assertEqual([rule["rule_id"] for rule in shadowed()], [CALL_ROLL, TENOR])
        self.assertEqual(
            [rule["rule_id"] for rule in shadowed(
                approval_line(CALL_ROLL, disposition="reject"))],
            [TENOR])
        records = [
            *journal_records("cycle-before", LONG_PUT, at="2026-10-27T23:59:59Z"),
            *journal_records("cycle-start", LONG_PUT, at=RULE_SHADOW_START),
            *journal_records("cycle-open", LONG_PUT, finalized=False),
        ]
        planned = planned_rule_shadows(records, shadowed())
        self.assertEqual(
            [(record_id, causes, payload["outcome"])
             for record_id, causes, payload in planned],
            [(f"rule-shadow:{CALL_ROLL}:v1:order-instruction:cycle-start:0:create",
              ["order-instruction:cycle-start:0:create"], "would_pass"),
             (f"rule-shadow:{TENOR}:v1:order-instruction:cycle-start:0:create",
              ["order-instruction:cycle-start:0:create"], "would_fire")],
        )
        self.assertEqual(planned[1][2], {
            "schema_version": 1, "rule_id": TENOR, "rule_version": 1,
            "action": "require_justification", "cycle_id": "cycle-start",
            "instruction_id": "cycle-start-0",
            "decided_at": "2026-10-28T00:00:00Z", "outcome": "would_fire",
            "reason": "days_to_expiry_above_max",
            "measured": {"days_to_expiry": 233, "max_days": 120, "leg": "single"},
        })
        # An approved rule is shadowed only for decisions before its approval.
        approved_tenor = shadowed(approval_line(TENOR, at="2026-10-28T00:00:00Z"))
        self.assertEqual(
            [payload["rule_id"] for _id, _causes, payload
             in planned_rule_shadows(records, approved_tenor)],
            [CALL_ROLL])

    def test_would_fire_would_pass_and_not_evaluable_for_both_evaluators(self):
        cases = {
            "c-long-put": (LONG_PUT, None),
            "c-near-put": (NEAR_PUT, None),
            "c-undated-put": (UNDATED_PUT, None),
            "c-put-roll": (PUT_ROLL, None),
            "c-debit-roll": (CALL_ROLL_UP, {**COMBO_BUY, "limit_price": 0.4}),
            "c-credit-roll": (CALL_ROLL_UP, {**COMBO_BUY, "limit_price": -1.1}),
            "c-unpriced-roll": (CALL_ROLL_UP, COMBO_BUY),
        }
        records = []
        for cycle_id, (instruction, request) in cases.items():
            records.extend(journal_records(
                cycle_id, instruction, creates=[request] if request else None))
        got = {
            (payload["cycle_id"], payload["rule_id"]):
                (payload["outcome"], payload["reason"])
            for _id, _causes, payload in planned_rule_shadows(records, shadowed())
        }
        self.assertEqual(got, {
            ("c-long-put", TENOR): ("would_fire", "days_to_expiry_above_max"),
            ("c-long-put", CALL_ROLL): ("would_pass", "not_a_roll"),
            ("c-near-put", TENOR): ("would_pass", "days_to_expiry_within_max"),
            ("c-near-put", CALL_ROLL): ("would_pass", "not_a_roll"),
            ("c-undated-put", TENOR): ("not_evaluable", "expiry_unknown"),
            ("c-undated-put", CALL_ROLL): ("would_pass", "not_a_roll"),
            ("c-put-roll", TENOR): ("would_fire", "days_to_expiry_above_max"),
            ("c-put-roll", CALL_ROLL): ("would_pass", "not_a_call_roll"),
            ("c-debit-roll", TENOR): ("would_pass", "other_right"),
            ("c-debit-roll", CALL_ROLL): ("would_fire", "call_rolled_up_for_debit"),
            ("c-credit-roll", TENOR): ("would_pass", "other_right"),
            ("c-credit-roll", CALL_ROLL):
                ("would_pass", "call_rolled_up_for_credit_or_even"),
            ("c-unpriced-roll", TENOR): ("would_pass", "other_right"),
            ("c-unpriced-roll", CALL_ROLL): ("not_evaluable", "net_price_unknown"),
        })


class PlanningTests(unittest.TestCase):
    def test_only_finalized_cycles_decided_after_approval_are_checked(self):
        records = [
            *journal_records("cycle-before", LONG_PUT, at="2026-10-31T23:59:59Z"),
            *journal_records("cycle-open", LONG_PUT, finalized=False),
            *journal_records("cycle-after", LONG_PUT),
        ]
        planned = planned_rule_checks(records, [approved(TENOR)])
        self.assertEqual(
            [(record_id, causes, payload["cycle_id"], payload["result"])
             for record_id, causes, payload in planned],
            [(f"rule-check:{TENOR}:v1:order-instruction:cycle-after:0:create",
              ["order-instruction:cycle-after:0:create"], "cycle-after", "flagged")],
        )
        self.assertEqual(planned_rule_checks(records, []), [])

    def test_two_leg_creates_resolve_terms_by_contract_identity(self):
        decision = {"action": "ROLL", "legs": [
            {"action": "BUY_TO_CLOSE", "contract_id_ex": "11@EUREX",
             "contract_description": "XYZ Nov20'26 40 PUT"},
            {"action": "SELL_TO_OPEN", "contract_id_ex": "22@EUREX",
             "contract_description": "XYZ Jun18'27 35 PUT"},
        ]}
        records = journal_records("cycle-legs", decision, creates=[
            {"contract_id_ex": "11@EUREX", "side": "BUY"},
            {"contract_id_ex": "22@EUREX", "side": "SELL"},
            {"contract_id_ex": "33@EUREX", "side": "SELL"},
        ])
        results = [
            (payload["instruction_id"], payload["result"], payload["reason"])
            for _id, _causes, payload in planned_rule_checks(records, [approved(TENOR)])
        ]
        self.assertEqual(results, [
            ("cycle-legs-0", "pass", "closing_instruction"),
            ("cycle-legs-1", "flagged", "days_to_expiry_above_max"),
            ("cycle-legs-2", "not_evaluable", "instruction_terms_unresolved"),
        ])


class ProfileTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="decision-rules-")
        self.addCleanup(temporary.cleanup)
        self.root = pathlib.Path(temporary.name)
        (self.root / "brain" / "rules").mkdir(parents=True)
        (self.root / "operator").mkdir()
        for rule_id in (TENOR, CALL_ROLL, "rule-short-put-notional-cap"):
            shutil.copy(RULES_DIR / f"{rule_id}.json", self.root / "brain" / "rules")
        self.journal = AuditJournal(self.root / "journal.jsonl")
        self.add(*journal_records(
            "cycle-a", LONG_PUT,
            rationale="Staged. rule rule-short-put-max-tenor cycle-a: event premium."),
            *journal_records("cycle-b", LONG_PUT))

    def add(self, *records, journal=None):
        for record in records:
            (journal or self.journal).append(
                record_id=record["record_id"], record_type=record["record_type"],
                agent="test", caused_by=record["caused_by"],
                payload=record["payload"])

    def approve(self, *lines):
        (self.root / "operator" / "rule_dispositions.jsonl").write_text(
            "\n".join(lines) + "\n", encoding="utf-8")

    def rule_checks(self):
        return [record for record in self.journal.read()
                if record["record_type"] == RULE_CHECK_TYPE]

    def rule_shadows(self):
        return [record for record in self.journal.read()
                if record["record_type"] == RULE_SHADOW_TYPE]

    def shadowed_cycles(self, rule_id):
        return sorted(record["payload"]["cycle_id"] for record in self.rule_shadows()
                      if record["payload"]["rule_id"] == rule_id)

    def shadow_rows(self, **kwargs):
        section = summarise(self.journal.read(), profile_root=self.root, **kwargs)
        return {row["rule_id"]: row for row in section["proposed"]["shadow"]}

    def test_nothing_happens_without_an_approval(self):
        report = persist_rule_checks(self.journal, profile_root=self.root)
        self.assertEqual((report["created"], report["conflicts"]), ([], []))
        self.assertEqual(self.rule_checks(), [])
        section = summarise(self.journal.read(), profile_root=self.root)
        self.assertEqual(section["approved"], [])
        self.assertEqual(section["proposed"]["count"], 3)
        self.assertEqual({row["replay"] for row in section["proposed"]["replay"]},
                         {"pending"})
        self.assertEqual(adopted_rules_for_work_order(section), [])

    def test_approved_checks_are_appended_once_and_summarised(self):
        self.approve(approval_line(TENOR, version=1),
                     approval_line("rule-short-put-notional-cap"))
        first = persist_rule_checks(self.journal, profile_root=self.root)
        self.assertEqual(len(first["created"]), 2)
        second = persist_rule_checks(self.journal, profile_root=self.root)
        self.assertEqual((second["created"], second["conflicts"]), ([], []))
        self.assertEqual(len(self.rule_checks()), 2)
        record = self.rule_checks()[0]
        self.assertEqual(record["caused_by"], ["order-instruction:cycle-a:0:create"])
        self.assertEqual(record["payload"]["measured"]["days_to_expiry"], 228)

        section = summarise(self.journal.read(), profile_root=self.root,
                            now=DECIDED)
        self.assertEqual(
            [(row["rule_id"], row["checked_by"]) for row in section["approved"]],
            [("rule-short-put-max-tenor", "mac"),
             ("rule-short-put-notional-cap", "host")])
        self.assertEqual(section["check_counts"][TENOR]["flagged"], 2)
        self.assertEqual(
            [(flag["cycle_id"], flag["justified"]) for flag in section["recent_flags"]],
            [("cycle-b", False), ("cycle-a", True)])
        self.assertIn("justification line", section["justification_required"])
        adopted = adopted_rules_for_work_order(section)
        self.assertEqual(adopted[0]["statement"], committed_rule(TENOR)["statement"])
        self.assertEqual(adopted[0]["flagged_cycles_needing_justification"], ["cycle-b"])
        self.assertEqual(adopted[1]["flagged_cycles_needing_justification"], [])

    def test_rule_lines_name_the_deciding_cycle_and_symbol_of_approved_rules(self):
        # Round 2 L15: host-checked rules need a readable record of the
        # line the host wrote, so NEXT_RUN can tell due work from done.
        cap = "rule-short-put-notional-cap"
        self.add(
            *journal_records(
                "cycle-c", LONG_PUT,
                rationale=("Staged.\nRule rule-short-put-notional-cap "
                           "cycle-c: tln. assignment risk accepted.")),
            *journal_records(
                "cycle-d", LONG_PUT,
                rationale="rule rule-unknown-rule cycle-d: XYZ"))
        self.assertEqual(summarise(
            self.journal.read(), profile_root=self.root)["rule_lines"], {})
        self.approve(approval_line(TENOR), approval_line(cap))
        section = summarise(self.journal.read(), profile_root=self.root,
                            now=DECIDED)
        self.assertEqual(section["rule_lines"], {
            cap: [{"cycle_id": "cycle-c", "underlying": "TLN"}],
            TENOR: [{"cycle_id": "cycle-a", "underlying": "EVENT"}],
        })

    def test_a_changed_rule_without_a_version_bump_is_a_conflict_not_a_rewrite(self):
        self.approve(approval_line(TENOR))
        persist_rule_checks(self.journal, profile_root=self.root)
        before = copy.deepcopy(self.rule_checks())
        path = self.root / "brain" / "rules" / f"{TENOR}.json"
        rule = json.loads(path.read_text())
        rule["predicate"]["params"]["max_days"] = 400
        path.write_text(json.dumps(rule))
        report = persist_rule_checks(self.journal, profile_root=self.root)
        self.assertEqual(len(report["conflicts"]), 2)
        self.assertEqual(self.rule_checks(), before)

    def test_a_rejection_withdraws_the_rule_from_feedback(self):
        self.approve(approval_line(TENOR),
                     approval_line(TENOR, disposition="reject",
                                   at="2026-11-01T01:00:00Z"))
        self.assertEqual(
            persist_rule_checks(self.journal, profile_root=self.root)["created"], [])
        section = summarise(self.journal.read(), profile_root=self.root)
        self.assertEqual(section["approved"], [])
        self.assertEqual(section["rejected_rule_ids"], [TENOR])

    def test_proposed_rules_show_their_replay_verdict_or_pending(self):
        replay = self.root / "brain" / "rules" / "replay"
        replay.mkdir()
        verdict = {"rule_id": TENOR, "rule_version": 1,
                   "verdict": "replay_neutral", "episode_bucket": ">50",
                   "method": "skip_open_counterfactual", "as_of": "2026-10-27"}
        (replay / f"{TENOR}.json").write_text(json.dumps(verdict))
        # A verdict for another rule version, and one carrying a count.
        (replay / f"{CALL_ROLL}.json").write_text(json.dumps(
            {**verdict, "rule_id": CALL_ROLL, "rule_version": 2}))
        (replay / "rule-short-put-notional-cap.json").write_text(json.dumps(
            {**verdict, "rule_id": "rule-short-put-notional-cap", "episodes": 12}))
        section = summarise(self.journal.read(), profile_root=self.root)
        self.assertEqual(section["proposed"]["replay"], [
            {"rule_id": CALL_ROLL, "replay": "pending"},
            {"rule_id": TENOR, "replay": "replay_neutral",
             "episode_bucket": ">50", "as_of": "2026-10-27"},
            {"rule_id": "rule-short-put-notional-cap", "replay": "pending"},
        ])
        self.assertTrue(any("unknown_keys:episodes" in warning
                            for warning in section["warnings"]))
        self.assertEqual(load_rules(self.root / "brain" / "rules")[1], [])

    def test_proposed_rules_are_shadowed_once_and_never_rewritten(self):
        first = persist_rule_shadows(self.journal, profile_root=self.root)
        self.assertEqual((len(first["created"]), first["conflicts"]), (4, []))
        second = persist_rule_shadows(self.journal, profile_root=self.root)
        self.assertEqual((second["created"], second["conflicts"]), ([], []))
        self.assertEqual(self.shadowed_cycles(TENOR), ["cycle-a", "cycle-b"])
        self.assertEqual(self.shadowed_cycles(CALL_ROLL), ["cycle-a", "cycle-b"])
        self.assertEqual(self.shadowed_cycles(NOTIONAL), [])
        self.assertEqual(self.rule_checks(), [])
        record = next(record for record in self.rule_shadows()
                      if record["payload"]["rule_id"] == TENOR)
        self.assertEqual(
            (record["record_id"], record["caused_by"], record["agent"]),
            (f"rule-shadow:{TENOR}:v1:order-instruction:cycle-a:0:create",
             ["order-instruction:cycle-a:0:create"], "runtime-rule-shadow"))
        self.assertEqual(record["payload"]["outcome"], "would_fire")
        before = copy.deepcopy(self.rule_shadows())
        path = self.root / "brain" / "rules" / f"{TENOR}.json"
        rule = json.loads(path.read_text())
        rule["predicate"]["params"]["max_days"] = 400
        path.write_text(json.dumps(rule))
        report = persist_rule_shadows(self.journal, profile_root=self.root)
        self.assertEqual((report["created"], len(report["conflicts"])), ([], 2))
        self.assertEqual(self.rule_shadows(), before)

    def test_approval_hands_later_decisions_over_to_rule_check(self):
        persist_rule_shadows(self.journal, profile_root=self.root)
        self.approve(approval_line(TENOR, at="2026-11-03T00:00:00Z", version=1))
        self.add(*journal_records("cycle-c", LONG_PUT, at="2026-11-04T10:00:00Z"),
                 # Decided before the approval, finalized after it.
                 *journal_records("cycle-late", LONG_PUT, at="2026-11-02T18:00:00Z"))
        persist_rule_checks(self.journal, profile_root=self.root)
        report = persist_rule_shadows(self.journal, profile_root=self.root)
        self.assertEqual(report["conflicts"], [])
        self.assertEqual([record["payload"]["cycle_id"] for record in self.rule_checks()],
                         ["cycle-c"])
        self.assertEqual(self.shadowed_cycles(TENOR),
                         ["cycle-a", "cycle-b", "cycle-late"])
        self.assertEqual(self.shadowed_cycles(CALL_ROLL),
                         ["cycle-a", "cycle-b", "cycle-c", "cycle-late"])
        # Until the approval time arrives the rule is still proposed.
        before = self.shadow_rows(now=datetime(2026, 11, 2, 20, tzinfo=timezone.utc))
        self.assertEqual(before[TENOR]["shadow"]["would_fire"], 3)
        section = summarise(self.journal.read(), profile_root=self.root,
                            now=datetime(2026, 11, 5, tzinfo=timezone.utc))
        self.assertEqual([row["rule_id"] for row in section["approved"]], [TENOR])
        self.assertEqual(section["check_counts"][TENOR]["flagged"], 1)
        self.assertEqual([row["rule_id"] for row in section["proposed"]["shadow"]],
                         [CALL_ROLL, NOTIONAL])

    def test_a_rejected_rule_writes_no_new_shadow(self):
        persist_rule_shadows(self.journal, profile_root=self.root)
        self.approve(approval_line(TENOR, disposition="reject",
                                   at="2026-11-03T00:00:00Z"))
        self.add(*journal_records("cycle-c", LONG_PUT, at="2026-11-04T10:00:00Z"))
        report = persist_rule_shadows(self.journal, profile_root=self.root)
        self.assertEqual(
            report["created"],
            [f"rule-shadow:{CALL_ROLL}:v1:order-instruction:cycle-c:0:create"])
        self.assertEqual(self.shadowed_cycles(TENOR), ["cycle-a", "cycle-b"])
        section = summarise(self.journal.read(), profile_root=self.root)
        self.assertEqual(section["rejected_rule_ids"], [TENOR])
        self.assertNotIn(TENOR, self.shadow_rows())

    def test_feedback_counts_cap_recent_hits_and_bind_nothing(self):
        # Appended out of decision order: recency follows the decision time.
        days = ["09", "03", "08", "04", "07", "05", "06"]
        for index, day in enumerate(days):
            self.add(*journal_records(f"cycle-f{index}", LONG_PUT,
                                      at=f"2026-11-{day}T15:00:00Z"))
        self.add(*journal_records("cycle-x", UNDATED_PUT, at="2026-11-10T15:00:00Z"))
        persist_rule_shadows(self.journal, profile_root=self.root)
        section = summarise(self.journal.read(), profile_root=self.root,
                            now=datetime(2026, 11, 11, tzinfo=timezone.utc))
        self.assertEqual(section["proposed"]["shadow_start"], RULE_SHADOW_START)
        self.assertEqual(section["proposed"]["shadow"], [
            {"rule_id": CALL_ROLL,
             "shadow": {"would_fire": 0, "would_pass": 10, "not_evaluable": 0},
             "recent_would_fire_cycles": []},
            {"rule_id": TENOR,
             "shadow": {"would_fire": 9, "would_pass": 0, "not_evaluable": 1},
             "recent_would_fire_cycles":
                 ["cycle-f0", "cycle-f2", "cycle-f4", "cycle-f6", "cycle-f5"]},
            {"rule_id": NOTIONAL, "shadow": "host_or_private_only"},
        ])
        self.assertEqual((section["approved"], section["check_counts"],
                          section["recent_flags"]), ([], {}, []))
        self.assertEqual(adopted_rules_for_work_order(section), [])

    def test_decisions_before_the_start_are_never_shadowed(self):
        history = AuditJournal(self.root / "history.jsonl")
        self.add(*journal_records("cycle-old", LONG_PUT, at="2026-10-20T15:00:00Z"),
                 *journal_records("cycle-eve", LONG_PUT, at="2026-10-27T23:59:59Z"),
                 journal=history)
        report = persist_rule_shadows(history, profile_root=self.root)
        self.assertEqual((report["created"], report["conflicts"]), ([], []))
        # Even a record dated before the start would not be counted.
        history.append(
            record_id=f"rule-shadow:{TENOR}:v1:order-instruction:cycle-old:0:create",
            record_type=RULE_SHADOW_TYPE, agent="runtime-rule-shadow",
            caused_by=["order-instruction:cycle-old:0:create"],
            payload={"rule_id": TENOR, "rule_version": 1, "cycle_id": "cycle-old",
                     "decided_at": "2026-10-20T15:00:00Z", "outcome": "would_fire"})
        section = summarise(history.read(), profile_root=self.root)
        rows = {row["rule_id"]: row for row in section["proposed"]["shadow"]}
        self.assertEqual(rows[TENOR], {
            "rule_id": TENOR,
            "shadow": {"would_fire": 0, "would_pass": 0, "not_evaluable": 0},
            "recent_would_fire_cycles": []})


class RunnerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="decision-rules-run-")
        self.addCleanup(temporary.cleanup)
        self.root = pathlib.Path(temporary.name)
        self.inputs = self.root / "host_input"
        self.inputs.mkdir()
        (self.root / "brain" / "rules").mkdir(parents=True)
        shutil.copy(RULES_DIR / f"{TENOR}.json", self.root / "brain" / "rules")
        (self.root / "operator").mkdir()
        self.journal_path = self.root / "journal.jsonl"
        data = RecommendedInstructionMustBeStagedTests.recommended_input(
            self, full_cycle=True)
        data["decision"]["instruction"]["contract_description"] = (
            "QZXX Jun18'27 400 PUT @SMART")
        (self.inputs / "cycle.json").write_text(json.dumps(data), encoding="utf-8")

    def run_pass(self):
        return main(["--input-dir", str(self.inputs),
                     "--journal", str(self.journal_path)])

    def output(self, name):
        return json.loads((self.inputs / name).read_text(encoding="utf-8"))

    def rule_checks(self):
        return [record for record in AuditJournal(self.journal_path).read()
                if record["record_type"] == RULE_CHECK_TYPE]

    def rule_shadows(self):
        return [record for record in AuditJournal(self.journal_path).read()
                if record["record_type"] == RULE_SHADOW_TYPE]

    def test_without_approval_the_pass_writes_no_rule_records(self):
        self.assertEqual(self.run_pass(), 0)
        self.assertEqual(self.rule_checks(), [])
        # The fixture decision predates RULE_SHADOW_START: history stays as is.
        self.assertEqual(self.rule_shadows(), [])
        rules = self.output("FEEDBACK.json")["rules"]
        self.assertEqual(rules["proposed"]["count"], 1)
        self.assertEqual(rules["proposed"]["shadow"], [{
            "rule_id": TENOR,
            "shadow": {"would_fire": 0, "would_pass": 0, "not_evaluable": 0},
            "recent_would_fire_cycles": []}])
        self.assertEqual(self.output("NEXT_RUN.json")["adopted_rules"], [])

    def test_a_proposed_rule_is_shadowed_after_finalization_and_binds_nothing(self):
        with mock.patch.object(decision_rules, "RULE_SHADOW_START",
                               "2026-09-01T00:00:00Z"):
            self.assertEqual(self.run_pass(), 0)
            self.assertEqual(self.run_pass(), 0)
            shadows = self.rule_shadows()
            self.assertEqual(len(shadows), 1)
            payload = shadows[0]["payload"]
            self.assertEqual((payload["outcome"], payload["measured"]["days_to_expiry"]),
                             ("would_fire", 275))
            records = AuditJournal(self.journal_path).read()
            finalization_index = next(
                index for index, record in enumerate(records)
                if record["record_id"] == f"cycle-finalization:{payload['cycle_id']}")
            self.assertGreater(records.index(shadows[0]), finalization_index)
            self.assertEqual(self.rule_checks(), [])
            rules = self.output("FEEDBACK.json")["rules"]
            self.assertEqual(rules["proposed"]["shadow"][0]["recent_would_fire_cycles"],
                             [payload["cycle_id"]])
            self.assertEqual(rules["recent_flags"], [])
            self.assertEqual(self.output("NEXT_RUN.json")["adopted_rules"], [])

    def test_an_approved_rule_flags_the_staged_put_after_finalization(self):
        (self.root / "operator" / "rule_dispositions.jsonl").write_text(
            approval_line(TENOR, at="2026-09-01T00:00:00Z", version=1) + "\n",
            encoding="utf-8")
        self.assertEqual(self.run_pass(), 0)
        self.assertEqual(self.run_pass(), 0)
        checks = self.rule_checks()
        self.assertEqual(len(checks), 1)
        payload = checks[0]["payload"]
        self.assertEqual((payload["result"], payload["measured"]["days_to_expiry"]),
                         ("flagged", 275))
        records = AuditJournal(self.journal_path).read()
        finalization_index = next(
            index for index, record in enumerate(records)
            if record["record_id"] == f"cycle-finalization:{payload['cycle_id']}")
        self.assertGreater(records.index(checks[0]), finalization_index)
        rules = self.output("FEEDBACK.json")["rules"]
        self.assertEqual(rules["recent_flags"][0]["cycle_id"], payload["cycle_id"])
        adopted = self.output("NEXT_RUN.json")["adopted_rules"]
        self.assertEqual([row["rule_id"] for row in adopted], [TENOR])
        self.assertEqual(adopted[0]["flagged_cycles_needing_justification"],
                         [payload["cycle_id"]])


if __name__ == "__main__":
    unittest.main()
