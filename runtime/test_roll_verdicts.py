"""The Mac's roll verdict per due short option and its admission gate
(#416, QXVY instruction 100 of 2026-10-29). Synthetic numbers only: the
put struck at 50 expiring 2026-12-18 with the stock at 40 and the roll to
48 at 2028-06-16 of runtime/test_option_payoff.py."""

import dataclasses
import json
import os
import re
import stat
import tempfile
import unittest
import unittest.mock
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
# Operator tooling (ops/) is not part of the shared core; these tests run where it is installed.
so = pytest.importorskip("ops.short_options")
from runtime import roll_verdicts as rv
from runtime.admission_policy import is_strict_error
from runtime.book_events import FEED_KIND, feed_payload
from runtime import cutover_activation as ca
cr = pytest.importorskip("ops.collateral_rates")
from runtime.option_payoff import ASSIGN, KEEP, Dividends, Quote, roll
from runtime.roll_verdict_gate import (
    CODE, roll_verdict_applies, roll_verdict_errors,
)
from runtime.test_book_risk import option as book_option
from runtime.test_book_risk import stock as book_stock
from runtime.test_book_risk import tables as book_tables
from runtime.test_option_payoff import AS_OF, evidence, lognormal_thesis
from runtime.test_option_payoff import snapshot
from runtime.theses import RECORD_TYPE
from runtime.execution_preferences import LEG_READ_RULE
from runtime.next_run_diet import host_view
from runtime.work_order import (
    MAC_VERDICT_RULE, MAC_VERDICTS_NONE, NO_OUTRIGHT_BUY_BACK_RULE,
    _build_session_candidates,
    build_work_order, parse_roll_dispositions,
)

OLD, NEW = date(2026, 12, 18), date(2028, 6, 16)
STATEMENT = "2026-10-27"


def put(**over):
    row = {"symbol": "XYZ", "right": "PUT", "strike": 50.0,
           "expiry": OLD.isoformat(), "multiplier": 100.0, "currency": "USD",
           "mark": 10.1, "spot": 40.0, "vol": 0.3, "rate": 0.0,
           "model_roll": None, **over}
    return rv.ShortOption.from_row(row)


def quotes(own_ask, new_bid, iv):
    return rv.Quotes("cycle-20261028T154000Z-xyzroll1", AS_OF, 40.0,
                     Quote(bid=own_ask - 0.2, ask=own_ask, implied_vol=iv,
                           option=True),
                     (rv.Priced("PUT", 48.0, NEW, Quote(
                         bid=new_bid, ask=new_bid + 0.2, implied_vol=iv,
                         option=True)),))


class VerdictTests(unittest.TestCase):

    def test_a_credit_roll_behind_closing_says_close_is_best(self):
        row = rv.option_verdict(
            put(), thesis=lognormal_thesis(36.0, 0.7, NEW),
            thesis_label="thesis:XYZ:v1", quotes=quotes(10.10, 10.40, 0.30),
            as_of=AS_OF)
        self.assertEqual(row["verdict"], "close")
        self.assertEqual(row["roll"], {"expiry": "2028-06-16",
                                       "strike": 48.0, "credit": 0.3,
                                       "terms": "quoted"})
        values = row["values"]
        self.assertEqual(row["margin"], round(
            values["close"] - max(values["keep"], values["roll"]), 2))
        self.assertGreater(row["margin"], row["band"])
        self.assertFalse(row["close_call"])
        line = rv.line(row)
        self.assertTrue(line.startswith(
            f"XYZ 50P 2026-12-18: close is best by {row['margin']:.2f} "
            f"(fit spread {row['band']:.2f}) (thesis:XYZ:v1, thesis "
            "lognormal to 2028-06-16: keep "), line)
        self.assertIn("roll -", line)
        self.assertIn("[48P 2028-06-16, credit 0.30, listed]", line)
        self.assertIn("differs from his stated preference: close has higher "
                      "thesis value than roll by ", line)
        self.assertRegex(line, r"dividends: none recorded; "
                               r"funding 0\.00%; quotes: "
                               r"cycle-20261028T154000Z-xyzroll1 "
                               r"2026-10-28T15:40Z, buy-back ask 10\.10, "
                               r"new bid 10\.40, spot 40\.00 quoted\)$")

    def test_a_roll_ahead_of_every_alternative_says_roll_is_best(self):
        row = rv.option_verdict(
            put(), thesis=lognormal_thesis(44.0, 0.2, NEW),
            thesis_label="thesis:XYZ:v1", quotes=quotes(10.80, 17.50, 0.60),
            as_of=AS_OF)
        self.assertEqual(row["verdict"], "roll")
        self.assertGreater(row["margin"], 0)
        self.assertEqual(row["roll"]["credit"], 6.7)
        self.assertFalse(row["close_call"])
        self.assertIn(f": roll is best by {row['margin']:.2f} (fit spread ",
                      rv.line(row))

    def test_without_quotes_the_model_roll_or_nothing_is_valued(self):
        thesis = lognormal_thesis(40.0, 0.7, NEW)
        model = rv.option_verdict(
            put(model_roll={"expiry": NEW.isoformat(), "strike": 46.5}),
            thesis=thesis, thesis_label="thesis:XYZ:v1", quotes=None,
            as_of=AS_OF)
        self.assertEqual(model["roll"]["terms"], "model")
        # Round 4: a model strike is never passed off as a listed one.
        self.assertIn("[46.5P 2028-06-16, credit 0.00; model roll, no listed "
                      "strike checked]", rv.line(model))
        self.assertIn("buy-back Flex mark 10.10, model roll (Flex mark "
                      "volatility, no skew, zero credit), spot 40.00 Flex "
                      "mark", rv.line(model))
        bare = rv.option_verdict(put(), thesis=thesis,
                                 thesis_label="thesis:XYZ:v1", quotes=None,
                                 as_of=AS_OF)
        self.assertIsNone(bare["roll"])
        self.assertIn(bare["verdict"], ("keep", "close"))
        self.assertIn("roll not priced (no later-expiry quote or model roll)",
                      rv.line(bare))
        none = rv.option_verdict(put(), thesis=None, thesis_label="no thesis",
                                 quotes=quotes(10.10, 10.40, 0.30),
                                 as_of=AS_OF)
        self.assertEqual(rv.line(none), "XYZ 50P 2026-12-18: no comparison "
                         "(no thesis): verify this run's choice by numbers")

    def test_the_newest_accepted_chain_read_prices_the_roll(self):
        from runtime.test_passing_strikes import run

        read = run("cycle-a", "2026-10-28T15:00:00Z", spot=40.0,
                   chain=(("PUT", 45, 12.0), ("PUT", 55, 18.0),
                          ("CALL", 45, 9.0)))
        runs = rv.parsed_runs([read, {"cycle_id": "x"}], AS_OF)
        found = rv.chain_quotes(put(), runs)
        self.assertEqual((found.cycle_id, found.spot), ("cycle-a", 40.0))
        self.assertEqual([(p.right, p.strike, p.expiry.isoformat())
                          for p in found.later],
                         [("PUT", 45.0, "2029-01-19"),
                          ("PUT", 55.0, "2029-01-19")])
        row = rv.option_verdict(
            put(), thesis=lognormal_thesis(40.0, 0.7, NEW),
            thesis_label="thesis:XYZ:v1", quotes=found, as_of=AS_OF)
        # Only the lower strike meets the roll rules, at its bid against
        # the 10.10 Flex mark buy-back (no quote of the contract itself).
        bid = found.later[0].quote.bid
        self.assertEqual(row["roll"], {"expiry": "2029-01-19",
                                       "strike": 45.0,
                                       "credit": round(bid - 10.1, 2),
                                       "terms": "quoted"})
        self.assertIn(f"buy-back Flex mark 10.10, new bid {bid:,.2f}",
                      rv.line(row))
        self.assertIsNone(rv.chain_quotes(put(expiry="2029-06-15"), runs))

    def test_results_invalidate_the_old_chain_and_flex_mark(self):
        from runtime.test_passing_strikes import run

        event = datetime(2026, 10, 28, 14, 0, tzinfo=timezone.utc)
        old = run("cycle-old", "2026-10-28T13:00:00Z", spot=40.0,
                  chain=(("PUT", 45, 12.0),), priced=True)
        new = run("cycle-new", "2026-10-28T15:00:00Z", spot=40.0,
                  chain=(("PUT", 45, 11.0),), priced=True)
        self.assertIsNone(rv.chain_quotes(
            put(), rv.parsed_runs([old], AS_OF), since=event))
        found = rv.chain_quotes(
            put(), rv.parsed_runs([old, new], AS_OF), since=event)
        self.assertEqual(found.cycle_id, "cycle-new")
        terms = dict(thesis=lognormal_thesis(40.0, 0.7, NEW),
                     thesis_label="thesis:XYZ:v1", as_of=AS_OF,
                     last_results=event)
        for read in (None, found, dataclasses.replace(
                quotes(10.10, 10.40, 0.30),
                as_of=datetime(2026, 10, 28, 13, tzinfo=timezone.utc))):
            row = rv.option_verdict(put(), quotes=read, **terms)
            self.assertIsNone(row["verdict"])
            self.assertIsNone(row["values"])
            self.assertIn("post-results chain and buy-back ask needed",
                          row["why"])
        fresh = dataclasses.replace(
            quotes(10.10, 10.40, 0.30), as_of=event)
        priced = rv.option_verdict(put(), quotes=fresh, **terms)
        self.assertIsNotNone(priced["verdict"])

    def test_a_listed_debit_roll_never_becomes_a_zero_credit_model_roll(self):
        row = rv.option_verdict(
            put(model_roll={"expiry": NEW.isoformat(), "strike": 46.5}),
            thesis=lognormal_thesis(40.0, 0.7, NEW),
            thesis_label="thesis:XYZ:v1", quotes=quotes(10.10, 9.0, 0.30),
            as_of=AS_OF)
        self.assertIsNone(row["roll"])
        self.assertIn(row["verdict"], ("keep", "close"))
        line = rv.line(row)
        self.assertIn("no valid roll at a credit on checked listed strikes "
                      "48P 2028-06-16", line)
        self.assertIn("chain read cycle-20261028T154000Z-xyzroll1", line)
        self.assertIn("48P 2028-06-16 (listed in ", line)
        self.assertIn("read needed: buy-back 50P 2026-12-18", line)
        self.assertIn("never stage model terms", line)
        short = rv.short_line(row)
        self.assertTrue(short.startswith("XYZ 50P 2026-12-18: "), short)
        self.assertIn("no valid roll at a credit on checked listed strikes", short)
        self.assertIn("48P 2028-06-16 (listed in ", short)
        self.assertIn("; short form)", short)
        for cut in ("quotes:", "dividends:", "funding"):
            self.assertNotIn(cut, short)

    def test_a_listed_unquoted_strike_is_a_read_target_not_model_order_terms(self):
        from runtime.test_passing_strikes import run

        read = run("cycle-listed", "2026-10-28T15:00:00Z",
                   chain=(("PUT", 45, 9.0),), priced=True, spot=40.0)
        read["evidence_calls"] = [
            call for call in read["evidence_calls"]
            if not call["tool_call_id"].endswith("-q0")]
        found = rv.chain_quotes(put(), rv.parsed_runs([read], AS_OF))
        self.assertEqual(found.later, ())
        self.assertEqual(found.listed, ((date(2029, 1, 19), 45.0),))
        row = rv.option_verdict(
            put(model_roll={"expiry": "2029-01-19", "strike": 46.5}),
            thesis=lognormal_thesis(40.0, 0.7, NEW),
            thesis_label="thesis:XYZ:v1", quotes=found, as_of=AS_OF)
        self.assertIsNone(row["roll"])
        self.assertIn("45P 2029-01-19 (listed in cycle-listed)",
                      rv.line(row))
        self.assertNotIn("no valid roll at a credit", rv.line(row))
        self.assertNotIn("46.5P", rv.line(row))

    def test_fitting_the_host_file_keeps_the_exact_read_pointer(self):
        from runtime.next_run_diet import host_file
        from runtime.test_next_run_diet import tightest_fit

        row = rv.option_verdict(
            put(model_roll={"expiry": NEW.isoformat(), "strike": 46.5}),
            thesis=lognormal_thesis(40.0, 0.7, NEW),
            thesis_label="thesis:XYZ:v1", quotes=quotes(10.10, 9.0, 0.30),
            as_of=AS_OF)
        order = {"duties": [{
            "id": "roll_run", "label": "Roll the book",
            "status": "due_now", "mac_verdicts": [rv.line(row)]}],
            "omissions": []}
        host = host_file(order, cap=tightest_fit(order))
        line = host["duties"][0]["mac_verdicts"][0]
        self.assertIn(row["read_needed"], line)
        self.assertTrue(line.endswith("; short form)"))

    def test_no_later_roll_does_not_prevent_valuing_a_close_at_the_held_expiry(self):
        for horizon in (OLD, date(2026, 11, 20)):
            row = rv.option_verdict(
                put(), thesis=lognormal_thesis(40.0, 0.7, horizon),
                thesis_label="thesis:XYZ:v1", quotes=None, as_of=AS_OF)
            self.assertEqual(set(row["values"]), {"keep", "close"})
            self.assertIn(row["verdict"], ("keep", "close"))
            self.assertEqual(row["horizon"], OLD.isoformat())
            self.assertIsNone(row["roll"])

    def test_an_unvalued_credit_roll_never_claims_there_is_no_credit(self):
        with unittest.mock.patch.object(rv, "roll", side_effect=ValueError(
                "synthetic valuation unavailable")):
            row = rv.option_verdict(
                put(), thesis=lognormal_thesis(40.0, 0.7, NEW),
                thesis_label="thesis:XYZ:v1", quotes=quotes(10.1, 10.4, 0.3),
                as_of=AS_OF)
        self.assertIn("listed roll not valued", rv.line(row))
        self.assertNotIn("no valid roll at a credit", rv.line(row))

    def test_verdicts_go_by_risk_and_none_is_cut_silently(self):
        from runtime import work_order as wo

        def row(symbol, strike, days, depth):
            head = f"{symbol} {strike}P 2027-01-15"
            return {"symbol": symbol, "right": "PUT", "strike": strike,
                    "expiry": "2027-01-15", "days": days, "depth": depth,
                    "line": f"{head}: whole line", "short_line":
                    f"{head}: short line"}

        rows = [row("AAA", 30.0, 15, 0.10), row("BBB", 50.0, 400, 0.40),
                row("BBB", 60.0, 400, 0.50), row("CCC", 40.0, 10, 0.30),
                row("DDD", 45.0, 12, 0.05), row("EEE", 20.0, 14, 0.20),
                row("FFF", 25.0, 16, 0.25), row("GGG", 35.0, 18, 0.35),
                row("HHH", 55.0, 19, 0.15)]
        self.assertEqual(
            [(r["symbol"], r["strike"]) for r in rv.risk_order(
                rows, early=["BBB"])][:4],
            [("BBB", 60.0), ("BBB", 50.0), ("GGG", 35.0), ("CCC", 40.0)])
        summary = {"book_feed": {"status": "ok", "statement_date": STATEMENT,
                                 "reason": None},
                   "risk_flags": [{"type": "early_assignment_risk",
                                   "underlying": "BBB"}],
                   "roll_verdicts": {"statement_date": STATEMENT,
                                     "rows": rows}}
        now = datetime(2026, 10, 28, 15, 0, tzinfo=timezone.utc)
        with unittest.mock.patch.object(wo, "MAX_MAC_VERDICTS_SHORT", 2):
            order = build_work_order(now=now, book_feed=summary)
        roll = next(d for d in order["duties"] if d["id"] == "roll_run")
        # The early-assignment name's puts lead, deepest first; six whole
        # lines, then two short ones; the last one, cut, is named.
        self.assertEqual(roll["mac_verdicts"], [
            "BBB 60.0P 2027-01-15: whole line",
            "BBB 50.0P 2027-01-15: whole line",
            "GGG 35.0P 2027-01-15: whole line",
            "CCC 40.0P 2027-01-15: whole line",
            "FFF 25.0P 2027-01-15: whole line",
            "EEE 20.0P 2027-01-15: whole line",
            "HHH 55.0P 2027-01-15: short line",
            "AAA 30.0P 2027-01-15: short line"])
        self.assertIn("mac_verdicts: 2 due options in short form (HHH, AAA): "
                      "verdict, values and roll terms only",
                      order["omissions"])
        self.assertIn("mac_verdicts: 1 due options cut to fit (DDD "
                      "45.0P 2027-01-15); verify their reads before staging",
                      order["omissions"])
        whole = build_work_order(now=now, book_feed=summary)
        self.assertEqual(len(next(d for d in whole["duties"]
                                  if d["id"] == "roll_run")["mac_verdicts"]),
                         9)
        self.assertFalse(any("cut to fit" in line
                             for line in whole["omissions"]))

    def test_due_rows_follow_the_census(self):
        rows = [{"symbol": "AAA", "right": "PUT", "days": 30},
                {"symbol": "BBB", "right": "PUT", "days": 400},
                {"symbol": "CCC", "right": "CALL", "days": 15},
                {"symbol": "DDD", "right": "CALL", "days": 90},
                {"symbol": "EEE", "right": "PUT", "days": 90}]
        due = rv.due_rows(rows, early=["BBB", "DDD"], queued=["EEE"])
        self.assertEqual([row["symbol"] for row in due],
                         ["BBB", "CCC", "EEE"])

    def test_mondays_unavailable_feed_names_the_blocker_without_a_verdict(self):
        order = build_work_order(
            now=datetime(2026, 11, 2, 15, tzinfo=timezone.utc),
            executor_origin="local_primary",
            book_feed={"book_feed": {
                "status": "unavailable", "statement_date": "2026-10-30",
                "reason": "network_error"},
                "roll_verdicts": {"statement_date": "2026-10-30", "rows": []}})
        duty = next(row for row in order["duties"] if row["id"] == "roll_run")
        self.assertEqual((duty["status"], duty["due_at"]),
                         ("due_now", "2026-11-02T10:00:00-05:00"))
        self.assertIn("book feed network_error", duty["mac_verdicts"][0])
        self.assertIn("restore the Flex feed", duty["mac_verdicts"][0])
        self.assertIn("best choice by numbers", duty["mac_verdicts"][0])

    def test_an_unavailable_feed_does_not_hide_a_dated_numerical_comparison(self):
        comparison = rv.option_verdict(
            put(expiry="2026-11-13"),
            thesis=lognormal_thesis(36.0, 0.7, NEW),
            thesis_label="thesis:XYZ:v1", quotes=quotes(10.10, 10.40, 0.30),
            as_of=AS_OF)
        comparison.update(days=11, line=rv.line(comparison),
                          short_line=rv.short_line(comparison))
        order = build_work_order(
            now=datetime(2026, 11, 2, 15, tzinfo=timezone.utc),
            executor_origin="local_primary",
            book_feed={"book_feed": {
                "status": "unavailable", "statement_date": "2026-10-30",
                "reason": "network_error"},
                "roll_verdicts": {"statement_date": "2026-10-30",
                                  "rows": [comparison]}})
        host = host_view(order)
        line = next(d for d in host["duties"] if d["id"] == "roll_run")[
            "mac_verdicts"][0]
        self.assertIn("close is best", line)
        self.assertIn("differs from his stated preference", line)
        self.assertIn("reference statement 2026-10-30", line)
        self.assertIn("confirm current broker reads", line)
        self.assertEqual(host["book_feed"]["status"], "unavailable")
        self.assertEqual(host["book_feed"]["put_cash_coverage"], "unknown")


# A put struck at 45 expiring 2027-01-15, stock at 40, its model roll to
# 37.7 at 2029-01-19 for zero credit, under bands of 30, 45 and 60.
BANDS = {"bear": {"p": 0.25, "price": 30.0},
         "base": {"p": 0.5, "price": 45.0},
         "bull": {"p": 0.25, "price": 60.0}, "version": "xyz-v2",
         "written_at": "2026-10-27T12:00:00Z", "horizon": "2029-01-19"}
PAYS = Dividends("0.375 quarterly, assumed to continue", "",
                 per_year=1.5, currency="USD")


def held_put(rate):
    return put(strike=45.0, expiry="2027-01-15", mark=6.5, vol=0.35,
               rate=rate, model_roll={"expiry": "2029-01-19",
                                      "strike": 37.7})


def tiered_rates(cash_rate=0.03):
    """IBKR's shape: a higher rate on the first 100,000 borrowed."""
    dated = {"as_of": "2026-10-20", "source": "synthetic"}
    return cr.parse_rates({
        "params_version": "test",
        "cash_interest": {**dated, "by_currency": {
            "USD": {"rate": cash_rate, "zero_rate_up_to": 0}}},
        "margin_loan": {**dated, "by_currency": {"USD": [
            {"from": 0, "rate": 0.0538}, {"from": 100000, "rate": 0.0488}]}},
        "bills": {**dated, "by_currency": {"USD": [
            {"months": 3, "yield": 0.04}]}},
        "bill_haircuts": {**dated, "verified": False, "tiers": [
            {"under_months": 6, "haircut": 0.01}]},
        "bill_commission": {**dated, "fraction_of_face": 0.0}})


def put_book(cash=None):
    """Two in-the-money short puts whose assignment would take 150,000:
    45 x 100 x 20 and 50 x 100 x 12."""
    day = "20261027"
    return book_tables([
        book_stock("XYZ", 100, 40.0, day=day),
        book_option("XYZ", "P", -20, 45.0, "20270115", 6.5, conid="71",
                    day=day),
        book_option("XYZ", "P", -12, 50.0, "20261218", 10.4, conid="72",
                    day=day)], cash=cash, day=day)


def dividend_rows(paid=(("2026-01-15", 0.35), ("2026-04-15", 0.35),
                        ("2026-07-15", 0.375), ("2026-10-15", 0.375),
                        ("2027-01-15", 0.375))):
    return [{"kind": "dividend", "underlying": "XYZ", "symbol": "XYZ",
             "ex_date": day, "date": day, "currency": "USD",
             "description": f"XYZ CASH DIVIDEND USD {amount} PER SHARE"}
            for day, amount in paid]


class SecondOpinionTests(unittest.TestCase):
    """Second opinion of 2026-10-30 on the roll verdicts: the shares'
    dividends, the margin loan rate that finances an assignment, and an
    assignment path that buys shares nobody asked for. Synthetic."""

    def verdict(self, rate, dividends=None):
        return rv.option_verdict(
            held_put(rate), thesis=BANDS, thesis_label="thesis:XYZ:v2",
            quotes=None, as_of=AS_OF, dividends=dividends,
            funding="synthetic tiers")

    def test_the_dividends_of_the_shares_turn_a_roll_into_a_keep(self):
        bare = self.verdict(0.04)
        paid = self.verdict(0.04, dataclasses.replace(PAYS, per_year=1.92))
        self.assertEqual((bare["verdict"], bare["close_call"]),
                         ("roll", False))
        self.assertEqual((paid["verdict"], paid["close_call"]),
                         ("keep", False))
        # The roll's obligation runs to the horizon: no shares, no
        # dividends; keeping owns them from the old expiry if assigned.
        self.assertEqual(paid["values"]["roll"], bare["values"]["roll"])
        self.assertGreater(paid["values"]["keep"],
                           bare["values"]["keep"] + 3)
        self.assertEqual(bare["dividends"], "none recorded")
        line = rv.line(paid)
        self.assertIn(f": keep (accept assignment) is best by "
                      f"{paid['margin']:.2f} (fit spread ", line)
        self.assertIn("; dividends: 0.375 quarterly, assumed to continue; "
                      "funding 4.00% (synthetic tiers); ", line)

    def test_the_tiered_loan_rate_decides_a_thin_verdict(self):
        payload = so.payload_of(put_book(), {}, rates=tiered_rates(),
                                flex=[])
        # 100,000 at 5.38% and 50,000 at 4.88% over the 150,000: private,
        # beside the public first tier that published lines use.
        self.assertEqual(payload["funding"], {"USD": {
            "rate": 0.052133,
            "basis": "IBKR USD margin loan tiers 2026-10-20, blended "
                     "(private)",
            "public_rate": 0.0538, "public_low": 0.0488,
            "public_basis": "IBKR USD margin loan first tier 2026-10-20"}})
        self.assertEqual({row["rate"] for row in payload["options"]},
                         {0.052133})
        uniform = self.verdict(0.04, PAYS)
        tiered = self.verdict(payload["funding"]["USD"]["rate"], PAYS)
        self.assertEqual((uniform["verdict"], uniform["close_call"]),
                         ("keep", True))
        self.assertIn("close call, execution terms decide (keep ahead by ",
                      rv.line(uniform))
        self.assertEqual((tiered["verdict"], tiered["close_call"]),
                         ("roll", False))
        self.assertLess(tiered["values"]["keep"], uniform["values"]["keep"])
        # Cash that covers every assignment earns the credit rate instead,
        # a public table rate.
        covered = so.payload_of(put_book(cash=1_000_000.0), {
            "base_currency": "USD"}, rates=tiered_rates(), flex=[])
        self.assertEqual(covered["funding"]["USD"], {
            "rate": 0.03, "basis": "IBKR USD credit rate 2026-10-20",
            "public_rate": 0.03, "public_low": 0.03,
            "public_basis": "IBKR USD credit rate 2026-10-20"})

    def pass_over(self, funding, rate=None):
        """The verdict pass over a sidecar of the held 45 put with this
        funding and a 1.50 yearly dividend."""
        version = {"record_id": "thesis-version:XYZ:v2",
                   "record_type": RECORD_TYPE,
                   "created_at": "2026-10-27T12:00:00Z", "payload": {
                       "symbol": "XYZ", "version": 2,
                       "version_id": "thesis:XYZ:v2",
                       "written_at": "2026-10-27T12:00:00Z",
                       "horizon": "2029-01-19", "scenarios": {
                           name: BANDS[name]
                           for name in ("bear", "base", "bull")},
                       "kill_signals": [], "upgrade_signals": []}}
        feed = {"record_type": FEED_KIND, "payload": feed_payload(
            "ok", STATEMENT, None,
            datetime(2026, 10, 28, 5, tzinfo=timezone.utc))}
        row = {"symbol": "XYZ", "right": "PUT", "strike": 45.0,
               "expiry": "2027-01-15", "multiplier": 100.0,
               "currency": "USD", "mark": 6.5, "spot": 40.0, "vol": 0.35,
               "rate": funding["rate"] if funding else rate,
               "model_roll": {"expiry": "2029-01-19", "strike": 37.7}}
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            rv.write_short_options(state, rv.short_options_payload(
                STATEMENT, [row],
                funding={"USD": funding} if funding else {},
                dividends={"XYZ": {
                    "declared": [], "per_share": 0.375, "frequency": 4,
                    "currency": "USD"}}))
            rates = rv.private_funding_rates(state)
            [verdict] = rv.roll_verdicts_summary(
                [feed, version], state_dir=state, accepted_inputs=[],
                now=AS_OF, actions=())["rows"]
        return verdict, rates

    def test_the_published_line_never_depends_on_the_private_rate(self):
        # Rounds 3 and 4: the blend over the private assignment cash
        # recovers that cash, and so does anything that depends on it (a
        # value computed at it; a close call it alone caused). Published
        # lines are valued at the public first tier and checked at the
        # lowest public tier, between which any blend lies.
        public = {"basis": "IBKR USD margin loan tiers 2026-10-20, blended "
                  "(private)", "public_rate": 0.0538, "public_low": 0.0488,
                  "public_basis": "IBKR USD margin loan first tier "
                                  "2026-10-20"}
        seen = set()
        for blend in (0.0488, 0.0505, 0.052133, 0.0538, 0.04):
            verdict, rates = self.pass_over({**public, "rate": blend})
            seen.add(verdict["line"])
            self.assertEqual(rv.private_rate_pointers(
                {"mac_verdicts": [verdict["line"]]}, rates), [])
        [line] = seen
        self.assertIn("; funding 5.38% (IBKR USD margin loan first tier "
                      "2026-10-20), checked at the lowest tier 4.88%; ",
                      line)
        for private in ("private", "blended", "5.21"):
            self.assertNotIn(private, line)
        # The values are the first tier's: the same row valued directly.
        direct = rv.option_verdict(
            held_put(0.0538), thesis=BANDS, thesis_label="thesis:XYZ:v2",
            quotes=None, as_of=AS_OF, dividends=PAYS)
        self.assertEqual(verdict["values"], direct["values"])
        # Roll leads at the first tier and is a close call at the lowest:
        # a close call in public terms, whatever the blend.
        self.assertEqual((verdict["tier_order"], verdict["close_call"]),
                         (rv.TIER_CLOSE, True))
        self.assertIn("; a close call at the lowest loan tier)", line)
        # What #794 would have published is found, by its basis and, on
        # the Mac, by the sidecar's private rate.
        old = ("XYZ 45P 2027-01-15: roll is best by 0.84 (...; funding "
               "5.21% (IBKR loan tiers 2026-10-20, blended); quotes: ...)")
        self.assertEqual(rv.private_rate_pointers(
            {"mac_verdicts": [old]}), ["/mac_verdicts/0"])
        self.assertEqual(rv.private_rate_pointers(
            {"note": "carried at 5.21% a year"}, {0.052133}), ["/note"])

    def test_without_a_funding_entry_the_rows_rate_is_never_read(self):
        # Round 5: a valid sidecar with no funding entry for the currency
        # valued the published line at the row's own rate, which may be
        # the private blend. Without a public rate: no carry, and the line
        # says funding was not checked, whatever the row's rate.
        seen = set()
        for blend in (0.04, 0.0488, 0.052133, 0.0538, 0.09):
            verdict, rates = self.pass_over(None, rate=blend)
            seen.add(verdict["line"])
            self.assertEqual(rates, frozenset())
        [line] = seen
        self.assertIn("; funding not checked (no public rate recorded; no "
                      "carry); ", line)
        direct = rv.option_verdict(
            held_put(0.0), thesis=BANDS, thesis_label="thesis:XYZ:v2",
            quotes=None, as_of=AS_OF, dividends=PAYS)
        self.assertEqual(verdict["values"], direct["values"])
        self.assertNotIn("tier_order", verdict)

    def test_an_order_that_changes_within_the_tiers_is_a_close_call(self):
        # Valued at a first tier of 5.21%, the roll leads; at a lowest tier
        # of 4% the keep would: a close call, said in public terms.
        verdict, _rates = self.pass_over({
            "rate": 0.045, "basis": "private", "public_rate": 0.052133,
            "public_low": 0.04, "public_basis": "synthetic first tier"})
        self.assertEqual((verdict["verdict"], verdict["tier_order"],
                          verdict["close_call"]),
                         ("roll", rv.TIER_DIFFERS, True))
        self.assertIn(": close call, execution terms decide (roll ahead by ",
                      verdict["line"])
        self.assertIn("; the order changes within the loan tiers)",
                      verdict["line"])
        self.assertIn("funding 5.21% (synthetic first tier), checked at the "
                      "lowest tier 4.00%; ", verdict["line"])
        self.assertNotIn("4.50", verdict["line"])

    def test_keeping_accepts_assignment_and_never_buys_shares(self):
        # A thesis far above the market makes "keep and buy if not
        # assigned" the highest value: a purchase nobody asked for.
        result = roll(right="PUT", spot=40.0, as_of=AS_OF, net_credit=0.5,
                      close_price=4.0, open_premium=4.5, close_strike=42.0,
                      close_expiry=date(2026, 12, 18), open_strike=40.0,
                      open_expiry=NEW, close_iv=0.4, open_iv=0.4,
                      thesis=lognormal_thesis(70.0, 0.3, NEW))
        block = result["alternatives"]["bases"]["thesis_lognormal"]
        self.assertEqual(max(("keep", "roll", "close", "assign"),
                             key=block.get), ASSIGN)
        self.assertEqual(result["recommendation"], KEEP)
        self.assertIn("keep and buy if not assigned",
                      result["alternatives"]["line"])
        row = rv.option_verdict(
            put(strike=42.0, mark=4.0), thesis=lognormal_thesis(
                70.0, 0.3, NEW), thesis_label="thesis:XYZ:v1",
            quotes=None, as_of=AS_OF)
        self.assertEqual(set(row["values"]), {"keep", "close"})
        self.assertEqual(row["verdict"], "keep")
        line = rv.line(row)
        self.assertIn(": keep (accept assignment) is best by ", line)
        self.assertNotIn("assign ", line)
        self.assertNotIn("buy", line.split("; read needed:")[0]
                         .split("; quotes: ")[0])

    def test_the_sidecar_carries_funding_and_assumed_dividends(self):
        tables = {**put_book(), "cash_transactions": dividend_rows()}
        payload = so.payload_of(tables, {}, rates=tiered_rates())
        self.assertEqual(payload["schema"], rv.SCHEMA)
        self.assertEqual(payload["dividends"], {"XYZ": {
            "declared": [["2027-01-15", 0.375]], "per_share": 0.375,
            "frequency": 4, "currency": "USD"}})
        record = rv.dividend_record(payload["dividends"]["XYZ"])
        self.assertEqual((record.per_year, record.label()), (
            1.5, "0.375 quarterly, assumed to continue"))
        text = json.dumps(payload)
        for private in ("acct", "position", "150000", "1000000"):
            self.assertNotIn(private, text)
        # A version 1 sidecar (no funding, no dividends) still reads.
        old = {key: payload[key] for key in ("statement_date", "options")}
        self.assertTrue(rv.valid_short_options(
            {**old, "schema": rv.SCHEMA_V1}))
        self.assertFalse(rv.valid_short_options({**old, "schema": rv.SCHEMA}))
        # A version 2 sidecar labelled dividends with his count of
        # payments: never read again.
        self.assertFalse(rv.valid_short_options({
            **payload, "schema": "sovereign.short_options.v2"}))
        self.assertFalse(rv.valid_short_options({**payload, "dividends": {
            "XYZ": {"declared": [], "expected_per_year": 1.5,
                    "currency": "USD", "basis": "x 4 a year"}}}))

    def test_two_ex_dates_held_or_four_publish_the_same_dividend(self):
        # The label and the valuation say the dividend in public terms (the
        # latest declared amount, its regular frequency): never how many
        # payments his Flex records hold, which tells how long he held it.
        entries, labels = [], []
        for paid in ((("2026-07-15", 0.375), ("2026-10-15", 0.375)),
                     (("2026-01-15", 0.35), ("2026-04-15", 0.35),
                      ("2026-07-15", 0.375), ("2026-10-15", 0.375))):
            payload = so.payload_of(
                {**put_book(), "cash_transactions": dividend_rows(paid)},
                {}, rates=tiered_rates())
            entries.append(payload["dividends"])
            record = rv.dividend_record(payload["dividends"]["XYZ"])
            labels.append((record.label(), record.per_year))
            line = rv.line(rv.option_verdict(
                held_put(0.0538), thesis=BANDS, thesis_label="thesis:XYZ:v2",
                quotes=None, as_of=AS_OF, dividends=record))
            labels.append(line)
        self.assertEqual(entries[0], entries[1])
        self.assertEqual(labels[0], ("0.375 quarterly, assumed to continue",
                                     1.5))
        self.assertEqual(labels[0:2], labels[2:4])
        self.assertIn("; dividends: 0.375 quarterly, assumed to continue; ",
                      labels[1])
        said = labels[1].split("; dividends: ")[1].split("; funding")[0]
        self.assertEqual(said, "0.375 quarterly, assumed to continue")
        # A declared amount sets the rate from its ex-date on; one ex-date
        # alone gives no frequency, so only the declared one is used.
        lone = so.payload_of({**put_book(), "cash_transactions":
                              dividend_rows((("2026-10-15", 0.375),
                                             ("2027-01-15", 0.4)))},
                             {}, rates=tiered_rates())["dividends"]["XYZ"]
        self.assertEqual(rv.dividend_record(lone).label(),
                         "0.4 quarterly, assumed to continue")
        single = so.payload_of({**put_book(), "cash_transactions":
                                dividend_rows((("2027-01-15", 0.4),))},
                               {}, rates=tiered_rates())["dividends"]["XYZ"]
        self.assertEqual(single, {"declared": [["2027-01-15", 0.4]],
                                  "per_share": None, "frequency": None,
                                  "currency": "USD"})
        self.assertEqual(rv.dividend_record(single).label(),
                         "0.4 declared, ex 2027-01-15")
        self.assertFalse(rv.valid_short_options({**payload, "funding": {
            "USD": {"rate": 0.05, "basis": "x", "amount": 150000}}}))


class SidecarTests(unittest.TestCase):

    def test_the_hook_writes_terms_and_marks_only(self):
        class Book:
            day = "20261027"
            tables = book_tables([
                book_stock("XYZ", 100, 40.0, day=day),
                book_option("XYZ", "P", -3, 50.0, "20261218", 10.4,
                            conid="61", day=day),
                book_option("XYZ", "P", -1, 45.0, "20280616", 9.0,
                            conid="62", day=day),
                book_option("XYZ", "C", -1, 60.0, "20261218", 0.5,
                            conid="63", day=day)], day=day)
            meta = {}

        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / "state"
            line = so.write_after_rebuild((Book(),), date(2026, 10, 27),
                                          state)
            self.assertEqual(line, "short options sidecar written: 3 "
                                   "contracts")
            path = rv.sidecar_path(state, STATEMENT)
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            payload = rv.load_short_options(state, STATEMENT)
            self.assertEqual(so.write_after_rebuild(
                (Book(),), date(2026, 10, 28), state),
                "short options skipped: snapshot_not_current")
        self.assertTrue(rv.valid_short_options(payload))
        text = json.dumps(payload)
        for private in ("acct", "position", "quantity", '"61"'):
            self.assertNotIn(private, text)
        self.assertEqual([(row["right"], row["strike"], row["expiry"])
                          for row in payload["options"]],
                         [("CALL", 60.0, "2026-12-18"),
                          ("PUT", 45.0, "2028-06-16"),
                          ("PUT", 50.0, "2026-12-18")])
        held = next(row for row in payload["options"]
                    if row["strike"] == 50.0)
        # The in-the-money 50 put gets the risk page's model roll to the
        # furthest expiry the book holds (2028-06-16).
        self.assertEqual(held["model_roll"]["expiry"], "2028-06-16")
        self.assertLess(held["model_roll"]["strike"], 50.0)
        self.assertFalse(rv.valid_short_options(
            {**payload, "options": [{**held, "quantity": 3}]}))

    def test_the_pass_reads_the_current_statement_and_names_due_puts(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            rv.write_short_options(state, rv.short_options_payload(
                STATEMENT, [
                    {"symbol": "XYZ", "right": "PUT", "strike": 50.0,
                     "expiry": OLD.isoformat(), "multiplier": 100.0,
                     "currency": "USD", "mark": 10.1, "spot": 40.0,
                     "vol": 0.3, "rate": 0.0,
                     "model_roll": {"expiry": NEW.isoformat(),
                                    "strike": 46.5}},
                    {"symbol": "XYZ", "right": "PUT", "strike": 30.0,
                     "expiry": OLD.isoformat(), "multiplier": 100.0,
                     "currency": "USD", "mark": 0.2, "spot": 40.0,
                     "vol": 0.3, "rate": 0.0, "model_roll": None}]))
            feed = {"record_type": FEED_KIND, "payload": feed_payload(
                "ok", STATEMENT, None,
                datetime(2026, 10, 28, 5, tzinfo=timezone.utc))}
            version = {"record_id": "thesis-version:XYZ:v1",
                       "record_type": RECORD_TYPE,
                       "created_at": "2026-10-27T12:00:00Z", "payload": {
                           "symbol": "XYZ", "version": 1,
                           "version_id": "thesis:XYZ:v1",
                           "written_at": "2026-10-27T12:00:00Z",
                           "horizon": NEW.isoformat(), "scenarios": {
                               name: {"p": row["p"], "price": row["price"]}
                               for name, row in lognormal_thesis(
                                   40.0, 0.7, NEW).items()
                               if name in ("bear", "base", "bull")},
                           "kill_signals": [], "upgrade_signals": []}}
            summary = rv.roll_verdicts_summary(
                [feed, version], state_dir=state, accepted_inputs=[],
                now=AS_OF, actions=())
            self.assertIsNone(rv.roll_verdicts_summary(
                [feed], state_dir=None, accepted_inputs=[], now=AS_OF))
        # The out-of-the-money 30 put is no roll candidate.
        self.assertEqual([(row["strike"], row["verdict"])
                          for row in summary["rows"]], [(50.0, "close")])
        self.assertEqual(summary["option_symbols"], ["XYZ"])
        order = build_work_order(
            now=datetime(2026, 10, 28, 15, 0, tzinfo=timezone.utc),
            book_feed={
                "book_feed": {"status": "ok", "statement_date": STATEMENT,
                              "reason": None},
                "risk_flags": [{"type": "early_assignment_risk",
                                "underlying": "XYZ"}],
                "roll_verdicts": summary})
        roll = next(d for d in order["duties"] if d["id"] == "roll_run")
        self.assertEqual(roll["mac_verdicts"], [summary["rows"][0]["line"]])
        self.assertTrue(roll["label"].endswith(MAC_VERDICT_RULE))
        # A close follows NEXT_RUN quote_policy like a roll (#626): the
        # operator checks the live price before transmitting.
        self.assertIn("stage a BUY_TO_CLOSE LIMIT (never a ROLL) at no more "
                      "than the ask, from regular-session bid/ask as "
                      "quote_policy allows (never frozen or off-hours; "
                      "DELAYED only under delayed_ok_with_check, with its "
                      "check line; resolve from this run's option reads",
                      roll["label"])
        self.assertNotIn("never DELAYED", roll["label"])
        # Each staged leg is read with its IV in the run (adversarial round
        # 2): the guide says it whole, the host's label in short.
        self.assertIn(LEG_READ_RULE, roll["label"])
        host = host_view(order)
        label = next(d for d in host["duties"] if d["id"] == "roll_run")[
            "label"]
        self.assertIn("stage the best choice by numbers, roll or close", label)
        self.assertIn("each staged leg read with its IV this run, from "
                      "regular-session bid/ask", label)
        self.assertIn("differs from his stated preference: <why>", roll["label"])
        self.assertIn("roll is not mandatory", roll["label"])
        self.assertIn("option-derived quote_policy sixth", roll["label"])
        self.assertIn("captured bid/ask read time, never the last-trade time",
                      roll["label"])
        self.assertIn("Roll census: no due short options", roll["label"])
        self.assertNotIn("roll_verdicts", order["book_feed"])
        # Another executor reads no sidecar: no verdict, so no roll.
        bare = build_work_order(
            now=datetime(2026, 10, 28, 15, 0, tzinfo=timezone.utc),
            book_feed={"book_feed": {"status": "ok",
                                     "statement_date": STATEMENT,
                                     "reason": None}})
        roll = next(d for d in bare["duties"] if d["id"] == "roll_run")
        self.assertEqual(roll["mac_verdicts"], [MAC_VERDICTS_NONE])

    def test_the_queued_roll_carries_its_verdict(self):
        def queued(verdicts):
            rows = _build_session_candidates(
                duties=[{"id": "roll_run", "status": "done"}],
                roll_queue=[{"underlying": "XYZ", "options": "puts",
                             "disposition": "queued",
                             "source_cycle_id": "cycle-a"}],
                premium_hints=[], risk_flags=[], staged_today=[],
                now_utc=datetime(2026, 10, 28, 15, 0, tzinfo=timezone.utc),
                roll_verdicts=verdicts)
            return next(row for row in rows if row["kind"] == "queued_roll")

        line = "XYZ 50P 2026-12-18: close is best (...)"
        self.assertTrue(queued({"by_symbol": {"XYZ": [line]}})[
            "reason"].endswith(f"Mac verdict: {line}."))
        self.assertTrue(queued({"by_symbol": {}})["reason"].endswith(
            "Mac verdict: none for this underlying: verify current quotes "
            "and the best choice by numbers."))

    def test_keep_and_assignment_are_dispositions(self):
        self.assertEqual(parse_roll_dispositions(
            "XYZ short puts: keep\nABC short puts: accept assignment"),
            [{"underlying": "XYZ", "options": "puts", "disposition": "keep"},
             {"underlying": "ABC", "options": "puts",
              "disposition": "accept-assignment"}])
        self.assertIsNone(re.search(
            r"\b(?:up to|at least|exactly)\s+(?:\d+|one|two|three)\b",
            MAC_VERDICT_RULE))

    def test_a_close_carries_the_line_that_answers_the_buy_back_rule(self):
        """A "close is best" verdict is staged as a single BUY_TO_CLOSE put,
        which the operator's approved rule flags unless the decision says
        why closing is better: the line the guide asks for says it."""
        from runtime.decision_rules import (
            _justified, approved_rules, evaluate_rule, load_rule_context,
            rule_lines,
        )
        now = datetime(2026, 10, 30, 14, tzinfo=timezone.utc)
        rules, states, _ = load_rule_context(Path(__file__).resolve().parents[1])
        rule = {row["rule_id"]: row for row in approved_rules(
            rules, states, now=now)}[NO_OUTRIGHT_BUY_BACK_RULE]
        close = {"action": "BUY_TO_CLOSE", "symbol": "XYZ",
                 "contract_description": "XYZ 2026-12-18 50 PUT",
                 "contract_id_ex": "801@SMART", "limit_price": 10.1}
        self.assertEqual(evaluate_rule(rule, close, decided_at=now)[:2],
                         ("flagged", "bought_back_outright"))
        line = re.search(r'the line "(rule [^"]+)"', MAC_VERDICT_RULE).group(
            1).replace("<this cycle_id>", "cycle-x").replace("<SYM>", "XYZ")
        decisions = [("cycle-x", {"rationale": "XYZ short puts: staged\n"
                                               + line})]
        self.assertTrue(_justified(decisions, NO_OUTRIGHT_BUY_BACK_RULE,
                                   "cycle-x"))
        self.assertEqual(rule_lines(decisions, [NO_OUTRIGHT_BUY_BACK_RULE]),
                         {NO_OUTRIGHT_BUY_BACK_RULE: [
                             {"cycle_id": "cycle-x", "underlying": "XYZ"}]})
        self.assertEqual(parse_roll_dispositions(decisions[0][1]["rationale"]),
                         [{"underlying": "XYZ", "options": "puts",
                           "disposition": "staged"}])


ROLL = {
    "action": "ROLL", "symbol": "XYZ", "limit_price": 0.3,
    "contract_id_ex": "0;;;700@SMART/1,701@SMART/-1",
    "legs": [
        {"action": "BUY_TO_CLOSE", "contract_id_ex": "700@SMART",
         "contract_description": "XYZ Dec18'26 50 PUT", "limit_price": 10.1},
        {"action": "SELL_TO_OPEN", "contract_id_ex": "701@SMART",
         "contract_description": "XYZ Jun16'28 48 PUT",
         "limit_price": 10.4}]}


def candidate(as_of):
    return {**evidence(snapshot(5001, {"last": {"price": 40.0}},
                                call_id="xyz-spot")),
            "cycle_id": "cycle-x", "as_of": as_of,
            "decision": {"status": "recommended", "instruction": ROLL}}


def thesis_record(thesis):
    return {"record_id": "thesis-version:XYZ:v1",
            "record_type": RECORD_TYPE, "created_at": "2026-10-27T12:00:00Z",
            "payload": {"symbol": "XYZ", "version": 1,
                        "version_id": "thesis:XYZ:v1", "cycle_id": "cycle-w",
                        "written_at": "2026-10-27T12:00:00Z",
                        "horizon": NEW.isoformat(), "scenarios": {
                            name: {"p": thesis[name]["p"],
                                   "price": thesis[name]["price"]}
                            for name in ("bear", "base", "bull")},
                        "kill_signals": [], "upgrade_signals": []}}


class GateTests(unittest.TestCase):

    def test_a_roll_behind_closing_warns_now_and_refuses_once_active(self):
        data = candidate("2026-11-02T15:00:00Z")
        behind = [thesis_record(lognormal_thesis(40.0, 0.7, NEW))]
        errors = roll_verdict_errors(data, behind)
        self.assertEqual(errors, [f"{CODE}:close:XYZ"])
        with ca.state_override(ca.EMPTY_STATE):
            self.assertFalse(roll_verdict_applies(data))
            self.assertFalse(is_strict_error(errors[0], data))
        start = datetime(2026, 11, 1, 0, 1, tzinfo=timezone.utc)
        active = ca.ActivationState(intervals={
            "roll_against_mac_verdict": ((start, None),)})
        with ca.state_override(active):
            self.assertTrue(is_strict_error(errors[0], data))
            # Before its eligibility the code never refuses.
            early = candidate("2026-10-31T15:00:00Z")
            self.assertFalse(is_strict_error(errors[0], early))
        self.assertEqual(roll_verdict_errors(data, []),
                         [f"{CODE}:no_thesis:XYZ"])
        sale = {**data, "decision": {"status": "recommended", "instruction": {
            "action": "SELL_TO_OPEN", "symbol": "XYZ"}}}
        self.assertEqual(roll_verdict_errors(sale, behind), [])


class LegReadTests(unittest.TestCase):
    """The read the roll_run guide asks for (LEG_READ_RULE): a price
    snapshot of the sold leg with its IV, kept in a research row's
    tool_calls, is the chain read the card's market odds use."""

    def test_a_leg_read_kept_in_a_research_row_prices_the_odds(self):
        from runtime.option_payoff import payoff_from_evidence

        legs = [{**leg, "bid": None, "ask": None} for leg in ROLL["legs"]]
        roll_ = {**ROLL, "legs": legs,
                 "underlying_quote": {"bid": 39.95, "ask": 40.05}}
        read = snapshot(701, {"bid-ask": {"bid": 10.4, "ask": 10.8},
                              "option-midpoint-iv": {"annualIv": 0.33,
                                                     "isValid": True}},
                        call_id="xyz-new-leg")
        as_of = datetime(2026, 11, 2, 15, 0, tzinfo=timezone.utc)
        kept = payoff_from_evidence(roll_, {"research": [
            {"question": "XYZ roll legs", "tool_calls": [read]}]},
            as_of=as_of)
        self.assertIn("IV 33.0% (chain)", kept["basis"])
        bare = payoff_from_evidence(roll_, {"research": []}, as_of=as_of)
        self.assertIn("(premium)", bare["basis"])


if __name__ == "__main__":
    unittest.main()
