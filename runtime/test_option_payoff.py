"""Option payoff calculator (#416, retrospective 2026-10-28 E2): the
arithmetic a premium or roll card shows, from synthetic numbers."""

import json
import math
import unittest
from datetime import date, datetime, timezone
from statistics import NormalDist

from .decision_cards import build_decision_cards, summarise
from .option_payoff import (
    ASSIGN, CALL, CLOSE, DIVIDEND_NOT_MODELLED, KEEP, MARKET_BASIS,
    NO_THESIS, NOT_FITTABLE, PUT, ROLL, THESIS_LOGNORMAL, Dividends,
    cash_secured_put, covered_call, fit_lognormal, implied_spot,
    payoff_from_evidence, read_thesis, roll, thesis_price, thesis_value,
    years_to_expiry,
)
from .test_decision_cards import create_event, cycle_receipt

AS_OF = datetime(2026, 10, 28, 15, 40, tzinfo=timezone.utc)
LEAP = date(2029, 1, 19)
# An QWJJ-like covered call: the Jan 2029 100 call sold at a 33.07 limit
# with the stock at 94.07, IV 57.9% and a chain delta of 0.69.
QWJJ = {"spot": 94.07, "strike": 100.0, "premium": 33.07, "expiry": LEAP,
        "as_of": AS_OF, "implied_vol": 0.579}
THESIS = {
    "bear": {"p": 0.25, "price": 60.0},
    "base": {"p": 0.45, "price": 120.0},
    "bull": {"p": 0.30, "price": 200.0},
    "version": "v1", "written_at": "2026-10-27T20:00:00Z",
}


class CoveredCallTests(unittest.TestCase):

    def test_the_intc_like_sale_shows_its_price_rate_and_odds(self):
        result = covered_call(**QWJJ, chain_delta=0.69)
        self.assertEqual(result["called_away_price"], 133.07)
        self.assertEqual(result["breakeven"], 61.0)
        self.assertAlmostEqual(result["called_away_annual_pct"], 17.0,
                               delta=0.5)
        self.assertAlmostEqual(result["market_odds_above_called_away_pct"],
                               23.0, delta=2.0)
        self.assertGreater(result["market_odds_above_strike_pct"],
                           result["market_odds_above_called_away_pct"])
        self.assertEqual((result["delta_sold"], result["delta_source"]),
                         (0.69, "chain"))
        self.assertEqual(result["thesis"], NO_THESIS)
        self.assertEqual(
            result["sentence"],
            "Sells shares at 133.07 (16.8% a year); market odds of "
            "finishing above: 24%; delta sold 0.69; no thesis.")

    def test_without_a_chain_delta_the_odds_use_the_given_rate(self):
        years = years_to_expiry(LEAP, AS_OF)
        spread = 0.579 * math.sqrt(years)
        for rate in (0.0, 0.04):
            with self.subTest(rate=rate):
                result = covered_call(**QWJJ, rate=rate)
                d2 = (math.log(94.07 / 133.07)
                      + (rate - 0.5 * 0.579 ** 2) * years) / spread
                self.assertAlmostEqual(
                    result["market_odds_above_called_away_pct"],
                    100 * NormalDist().cdf(d2), delta=0.06)
                self.assertEqual(result["delta_source"], "model")
        self.assertAlmostEqual(covered_call(**QWJJ, rate=0.04)[
            "market_odds_above_called_away_pct"], 23.0, delta=1.0)

    def test_without_an_iv_the_premium_implies_one(self):
        result = covered_call(**{**QWJJ, "implied_vol": None}, rate=0.04)
        self.assertIn("(premium)", result["basis"])
        self.assertAlmostEqual(result["iv_pct"], 57.9, delta=3.0)

    def test_thesis_scenarios_give_ev_odds_and_the_bull_case_given_up(self):
        result = covered_call(**QWJJ, chain_delta=0.69, thesis=THESIS)
        # 33.07 less the expected payout above 100 under the thesis
        # lognormal (39.57, checked by quadrature in LognormalTests); the
        # three prices as point masses said -5.93.
        self.assertEqual(result["thesis_ev_per_share"], -6.5)
        self.assertEqual(result["thesis_odds_above_called_away_pct"], 37.9)
        self.assertEqual(result["bull_case_upside_given_up"], 66.93)
        self.assertEqual(result["thesis_band_fit_error_pct"], 6.5)
        self.assertEqual(result["thesis"], {
            "version": "v1", "written_at": "2026-10-27T20:00:00Z"})
        self.assertTrue(result["sentence"].endswith(
            "thesis v1: EV -6.50 a share, odds above 38%, bull case gives "
            "up 66.93 (thesis lognormal, band fit error 6.5%)."))


def _numeric(price, payout):
    """E[payout(S)] over a ThesisPrice's lognormal, by quadrature."""
    mean, spread = price.dist.mean, price.dist.log_sd
    middle = math.log(mean) - spread * spread / 2
    total, steps = 0.0, 40000
    for index in range(1, steps):
        z = -8 + 16 * index / steps
        total += NormalDist().pdf(z) * 16 / steps * payout(
            math.exp(middle + spread * z))
    return total


class LognormalTests(unittest.TestCase):
    """Option payouts integrate over the lognormal fitted to the bands:
    the bands are conditional means, with mass beyond bull and bear."""

    def price(self, thesis=THESIS, **over):
        parsed, _label = read_thesis({**thesis, **over})
        return thesis_price(parsed, expiry=LEAP, as_of=AS_OF)

    def test_payouts_match_quadrature_and_far_strikes_are_not_free(self):
        price, problem = self.price()
        self.assertIsNone(problem)
        for strike in (100.0, 200.0, 260.0):
            self.assertAlmostEqual(
                price.payout(CALL, strike),
                _numeric(price, lambda s: max(s - strike, 0.0)), places=3)
        for strike in (60.0, 45.0):
            self.assertAlmostEqual(
                price.payout(PUT, strike),
                _numeric(price, lambda s: max(strike - s, 0.0)), places=3)
        # A call at the bull price (200) and a put at the bear price (60)
        # pay something: as point masses both were worth nothing.
        self.assertGreater(price.payout(CALL, 200.0), 7.0)
        self.assertGreater(price.payout(PUT, 60.0), 1.0)
        self.assertLess(thesis_value(CALL, 200.0, 5.0, THESIS, expiry=LEAP,
                                     as_of=AS_OF), 0)

    def test_a_view_level_conditions_the_price_at_expiry(self):
        plain, _ = self.price()
        given, problem = self.price(given={"direction": "above",
                                           "level": 150.0})
        self.assertIsNone(problem)
        self.assertAlmostEqual(given.above(150.0), 1.0)
        tail = _numeric(plain, lambda s: max(s - 200.0, 0.0))
        odds = _numeric(plain, lambda s: float(s > 150.0))
        self.assertAlmostEqual(given.payout(CALL, 200.0), tail / odds,
                               places=3)
        self.assertEqual(self.price(given={"direction": "below",
                                           "level": 1e-6})[1],
                         "the thesis lognormal puts no weight below 0.00")

    def test_an_unfittable_thesis_has_no_value_and_says_so(self):
        falling = {**THESIS, "bear": {"p": 0.25, "price": 130.0}}
        self.assertEqual(self.price(falling)[1], NOT_FITTABLE)
        result = covered_call(**QWJJ, thesis=falling)
        self.assertNotIn("thesis_ev_per_share", result)
        self.assertEqual(result["thesis_problem"], NOT_FITTABLE)
        self.assertTrue(result["sentence"].endswith(
            "thesis v1: thesis not fittable, no thesis value."))
        self.assertIsNone(thesis_value(CALL, 100.0, 5.0, falling,
                                       expiry=LEAP, as_of=AS_OF))

    def test_another_expiry_needs_todays_price_to_move_the_thesis(self):
        dated = {**THESIS, "horizon": "2029-01-19"}
        nearer = date(2028, 1, 21)
        parsed, _label = read_thesis(dated)
        self.assertEqual(thesis_price(parsed, expiry=nearer, as_of=AS_OF)[1],
                         "no stock price to move the thesis from 2029-01-19 "
                         "to 2028-01-21")
        moved, _ = thesis_price(parsed, expiry=nearer, as_of=AS_OF,
                                spot=94.07)
        years = years_to_expiry(nearer, AS_OF) / years_to_expiry(LEAP, AS_OF)
        self.assertAlmostEqual(moved.dist.mean,
                               94.07 * (129.0 / 94.07) ** years)


class ThesisTests(unittest.TestCase):

    def test_none_is_no_thesis_and_bad_scenarios_are_unusable(self):
        self.assertEqual(read_thesis(None), (None, NO_THESIS))
        for bad, label in (
            ({**THESIS, "bull": {"p": 0.20, "price": 200.0}},
             "thesis unusable: p sums to 0.90"),
            ({**THESIS, "bear": {"p": 0.25, "price": 0}},
             "thesis unusable: bear price"),
            ({key: value for key, value in THESIS.items() if key != "base"},
             "thesis unusable: no base scenario"),
        ):
            with self.subTest(label=label):
                self.assertEqual(read_thesis(bad), (None, label))
                result = covered_call(**QWJJ, thesis=bad)
                self.assertEqual(result["thesis"], label)
                self.assertNotIn("thesis_ev_per_share", result)
                self.assertTrue(result["sentence"].endswith(f"{label}."))


class CashSecuredPutTests(unittest.TestCase):

    def test_a_put_shows_purchase_price_yield_and_assignment_odds(self):
        expiry = date(2028, 12, 15)
        years = years_to_expiry(expiry, AS_OF)
        result = cash_secured_put(spot=50.0, strike=45.0, premium=6.0,
                                  expiry=expiry, as_of=AS_OF,
                                  implied_vol=0.45)
        self.assertEqual(result["effective_purchase_price"], 39.0)
        self.assertEqual(result["assignment_cash_per_contract"], 4500.0)
        self.assertAlmostEqual(result["annual_yield_on_cash_pct"],
                               100 * ((51 / 45) ** (1 / years) - 1), delta=0.06)
        spread = 0.45 * math.sqrt(years)
        d2 = (math.log(50 / 45) - 0.5 * 0.45 ** 2 * years) / spread
        self.assertAlmostEqual(result["market_odds_assigned_pct"],
                               100 * NormalDist().cdf(-d2), delta=0.06)
        self.assertLess(result["market_odds_below_effective_price_pct"],
                        result["market_odds_assigned_pct"])
        self.assertTrue(result["sentence"].startswith(
            "Buys shares at 39.00 if assigned ("))
        self.assertTrue(result["sentence"].endswith("; no thesis."))

    def test_a_put_under_thesis_scenarios_shows_the_expected_loss(self):
        thesis = {"bear": {"p": 0.2, "price": 30.0},
                  "base": {"p": 0.5, "price": 55.0},
                  "bull": {"p": 0.3, "price": 70.0}, "version": "v2"}
        result = cash_secured_put(spot=50.0, strike=45.0, premium=6.0,
                                  expiry=date(2028, 12, 15), as_of=AS_OF,
                                  implied_vol=0.45, chain_delta=-0.28,
                                  thesis=thesis)
        # Point masses said 3.00 (the bear band alone, 0.2 x 15) and 20%.
        self.assertEqual(result["thesis_expected_loss_below_strike"], 2.82)
        self.assertEqual(result["thesis_ev_per_share"], 3.18)
        self.assertEqual(result["thesis_odds_assigned_pct"], 33.8)
        self.assertEqual(result["bear_case_loss_per_share"], 9.0)
        self.assertEqual(result["delta_sold"], 0.28)


class RollTests(unittest.TestCase):

    def test_a_call_roll_shows_credit_new_price_days_and_odds(self):
        result = roll(right="CALL", spot=100.0, as_of=AS_OF, net_credit=1.2,
                      close_strike=90.0, close_expiry=date(2026, 12, 18),
                      open_strike=110.0, open_expiry=LEAP, close_iv=0.40,
                      open_iv=0.45)
        self.assertEqual(result["new_called_away_price"], 111.2)
        self.assertEqual(result["days_added"], 763)
        self.assertGreater(result["market_odds_assigned_before_pct"],
                           result["market_odds_assigned_after_pct"])
        self.assertLess(result["odds_change_points"], 0)
        self.assertEqual(result["extends"], "cap to 2029-01-19 at 111.20")
        self.assertTrue(result["sentence"].startswith(
            "Roll for 1.20 credit: sells shares at 111.20 by 2029-01-19 "
            "instead of 90.00 by 2026-12-18 (763 days added, "))
        thesis = roll(right="CALL", spot=100.0, as_of=AS_OF, net_credit=1.2,
                      close_strike=90.0, close_expiry=date(2026, 12, 18),
                      open_strike=110.0, open_expiry=LEAP, close_iv=0.40,
                      open_iv=0.45, thesis=THESIS)
        self.assertEqual(thesis["bull_case_upside_given_up"], 88.8)
        # No horizon in THESIS: its prices are read at the new expiry and
        # moved to the old one along its drift, so time is priced.
        self.assertEqual(thesis["alternatives"]["decided_by"],
                         THESIS_LOGNORMAL)
        self.assertIn("the thesis names no horizon: its prices are read at "
                      "2029-01-19", thesis["alternatives"]["notes"])

    def test_a_put_roll_extends_the_purchase_obligation(self):
        result = roll(right="PUT", spot=80.0, as_of=AS_OF, net_credit=0.0,
                      close_strike=90.0, close_expiry=date(2026, 11, 20),
                      open_strike=85.0, open_expiry=date(2028, 1, 21),
                      close_iv=0.35, open_iv=0.38)
        self.assertEqual(result["new_purchase_price"], 85.0)
        self.assertEqual(result["extends"],
                         "obligation to buy at 85.00 to 2028-01-21")
        self.assertGreater(result["market_odds_assigned_before_pct"],
                           result["market_odds_assigned_after_pct"])
        self.assertTrue(result["sentence"].startswith(
            "Roll for 0.00 credit: buys shares at 85.00 by 2028-01-21 "
            "instead of 90.00 by 2026-11-20 (427 days added); "))


def lognormal_thesis(mean, vol, horizon, odds=(0.3, 0.4, 0.3)):
    """Bands whose odds and conditional means come from a lognormal with
    this mean and yearly volatility at ``horizon`` (as the drafts write
    them)."""
    spread = vol * math.sqrt(years_to_expiry(horizon, AS_OF))
    normal = NormalDist()
    low = normal.cdf(normal.inv_cdf(odds[0]) - spread)
    high = normal.cdf(normal.inv_cdf(odds[0] + odds[1]) - spread)
    prices = (mean * low / odds[0], mean * (high - low) / odds[1],
              mean * (1 - high) / odds[2])
    return {**{name: {"p": p, "price": round(price, 4)}
               for name, p, price in zip(("bear", "base", "bull"), odds,
                                         prices)},
            "version": "xyz-v1", "written_at": "2026-10-28T15:40:00Z",
            "horizon": horizon.isoformat()}


class RollAlternativeTests(unittest.TestCase):
    """#416 R7: a roll weighed against keeping, closing and accepting
    assignment at a common horizon. Synthetic: a put struck at 50 expiring
    2026-12-18, stock at 40, rolled down to 48 and out to 2028-06-16."""

    OLD, NEW = date(2026, 12, 18), date(2028, 6, 16)

    def put_roll(self, **terms):
        return roll(right="PUT", spot=40.0, as_of=AS_OF, close_strike=50.0,
                    close_expiry=self.OLD, open_strike=48.0,
                    open_expiry=self.NEW, **terms)

    def test_the_fit_recovers_the_lognormal_behind_the_bands(self):
        thesis, _label = read_thesis(lognormal_thesis(40.0, 0.7, self.NEW))
        fit = fit_lognormal(thesis)
        spread = 0.7 * math.sqrt(years_to_expiry(self.NEW, AS_OF))
        self.assertAlmostEqual(fit.mean, 40.0, places=3)
        self.assertAlmostEqual(fit.log_sd, spread, places=4)
        self.assertLess(fit.band_error, 1e-4)
        flat, _label = read_thesis({**THESIS, "bull": {"p": 0.3,
                                                       "price": 50.0}})
        self.assertIsNone(fit_lognormal(flat))

    def test_a_credit_roll_worse_than_closing_is_not_recommended(self):
        # The market sells the 48 put at 30% vol; the thesis sees 70%, so
        # the 0.30 credit buys an obligation it values far below closing.
        result = self.put_roll(net_credit=0.30, close_price=10.10,
                               open_premium=10.40, close_iv=0.30,
                               open_iv=0.30,
                               thesis=lognormal_thesis(40.0, 0.7, self.NEW))
        alternatives = result["alternatives"]
        block = alternatives["bases"][THESIS_LOGNORMAL]
        self.assertTrue(alternatives["rules"]["met"])
        self.assertEqual(alternatives["decided_by"], THESIS_LOGNORMAL)
        self.assertEqual(result["recommendation"], CLOSE)
        self.assertEqual(block[CLOSE], -10.10)
        self.assertLess(block[ROLL], block[CLOSE])
        self.assertLess(result["thesis_roll_margin_per_share"], 0)
        self.assertGreater(block["expected_loss_change"], 0)
        self.assertEqual(alternatives["days_added"], 546)
        self.assertIn("thesis lognormal: keep ", alternatives["line"])
        self.assertIn("; close is best, roll ", alternatives["line"])
        self.assertTrue(result["sentence"].endswith(alternatives["line"]))

    def test_a_roll_better_than_keeping_and_closing_is_recommended(self):
        # The market sells the 48 put at 60% vol; the thesis sees 20% and
        # a mean of 44: the large credit buys a cheap obligation.
        result = self.put_roll(net_credit=6.70, close_price=10.80,
                               open_premium=17.50, close_iv=0.60,
                               open_iv=0.60,
                               thesis=lognormal_thesis(44.0, 0.2, self.NEW))
        block = result["alternatives"]["bases"][THESIS_LOGNORMAL]
        self.assertEqual(result["recommendation"], ROLL)
        self.assertGreater(block[ROLL], max(block[KEEP], block[CLOSE],
                                            block[ASSIGN]))
        # Keeping accepts assignment; "assign" adds a share purchase when
        # the put is not assigned, so the margin is over keep and close.
        self.assertEqual(result["thesis_roll_margin_per_share"],
                         round(block[ROLL] - max(block[KEEP], block[CLOSE]),
                               2))
        self.assertIn("; roll beats ", result["alternatives"]["line"])

    def test_no_thesis_shows_only_the_rules_and_the_market(self):
        result = self.put_roll(net_credit=0.30, close_price=10.10,
                               open_premium=10.40, close_iv=0.30,
                               open_iv=0.30)
        alternatives = result["alternatives"]
        self.assertIsNone(result["recommendation"])
        self.assertIsNone(alternatives["decided_by"])
        self.assertEqual(list(alternatives["bases"]), [MARKET_BASIS])
        self.assertNotIn("thesis_ev_per_share", result)
        self.assertTrue(alternatives["line"].startswith(
            "Per share to 2028-06-16: no thesis; rules met (credit 0.30, "
            "strike 50.00 to 48.00); market: keep "))
        self.assertIn("odds of assignment ", alternatives["line"])
        debit = self.put_roll(net_credit=-0.30, close_price=10.10,
                              open_premium=9.80, close_iv=0.30, open_iv=0.30)
        self.assertIn("rules fail (debit 0.30)",
                      debit["alternatives"]["line"])

    def test_the_legs_prices_imply_the_spot_when_no_quote_was_read(self):
        normal = NormalDist()

        def put(spot, strike, years, vol):
            spread = vol * math.sqrt(years)
            d1 = (math.log(spot / strike) + spread * spread / 2) / spread
            return (strike * normal.cdf(spread - d1)
                    - spot * normal.cdf(-d1))

        old_years = years_to_expiry(self.OLD, AS_OF)
        new_years = years_to_expiry(self.NEW, AS_OF)
        spot, vol = implied_spot("PUT", [
            (50.0, old_years, put(40.0, 50.0, old_years, 0.35)),
            (48.0, new_years, put(40.0, 48.0, new_years, 0.35))])
        self.assertAlmostEqual(spot, 40.0, places=3)
        self.assertAlmostEqual(vol, 0.35, places=4)
        self.assertIsNone(implied_spot("PUT", [(50.0, old_years, 10.0)]))


DIVIDEND = {"ex_dates": [{"date": "2027-04-20", "per_share": 1.5},
                         {"date": "2028-04-20", "per_share": 1.5}],
            "currency": "EUR", "observed_at": "2026-10-27",
            "source": "https://example.com/agm-notice"}


class RollDividendTests(unittest.TestCase):
    """#416 row 97: dividends only from a sourced, dated record. The put
    roll of RollAlternativeTests, with two invented 1.50 ex-dates between
    the old expiry (2026-12-18) and the new one (2028-06-16)."""

    def put_roll(self, thesis, **terms):
        return roll(right="PUT", spot=40.0, as_of=AS_OF, net_credit=0.30,
                    close_strike=50.0, close_expiry=RollAlternativeTests.OLD,
                    open_strike=48.0, open_expiry=RollAlternativeTests.NEW,
                    close_price=10.10, open_premium=10.40, close_iv=0.30,
                    open_iv=0.30, thesis=thesis, **terms)["alternatives"]

    def test_a_thesis_estimate_pays_owned_shares_and_lowers_the_forward(self):
        plain = lognormal_thesis(40.0, 0.3, RollAlternativeTests.NEW)
        without = self.put_roll(plain)
        paid = self.put_roll({**plain, "dividend": DIVIDEND})
        before = without["bases"][THESIS_LOGNORMAL]
        after = paid["bases"][THESIS_LOGNORMAL]
        # Shares owned from the old expiry receive both dividends; the
        # thesis's own prices already are share prices after them.
        self.assertAlmostEqual(after[ASSIGN] - before[ASSIGN], 3.0,
                               delta=0.011)
        self.assertAlmostEqual(
            after[KEEP] - before[KEEP],
            3.0 * after["assignment_odds_before_pct"] / 100, delta=0.011)
        self.assertEqual((after[ROLL], after[CLOSE]),
                         (before[ROLL], before[CLOSE]))
        # The market's forward falls by the dividends: the new put is worth
        # more, so selling it at the same premium is worth less.
        self.assertLess(paid["bases"][MARKET_BASIS][ROLL],
                        without["bases"][MARKET_BASIS][ROLL])
        self.assertEqual(paid["dividend"]["source"], "thesis xyz-v1")
        self.assertIn("dividends 0.00 a share to the old expiry and 3.00 "
                      "from it to 2028-06-16 (thesis xyz-v1, 2026-10-27)",
                      paid["line"])
        self.assertNotIn("dividend", without["line"])

    def test_the_thesis_estimate_comes_before_a_declared_record(self):
        declared = Dividends("Flex dividend record (declared)", "2026-10-20",
                             ((date(2027, 4, 20), 1.0),))
        plain = lognormal_thesis(40.0, 0.3, RollAlternativeTests.NEW)
        used = self.put_roll({**plain, "dividend": DIVIDEND},
                             dividends=declared)
        self.assertEqual(used["dividend"]["source"], "thesis xyz-v1")
        fallback = self.put_roll(plain, dividends=declared)
        self.assertEqual(fallback["dividend"]["source"],
                         "Flex dividend record (declared)")
        self.assertEqual(fallback["dividend"]["old_to_new_expiry"], 1.0)

    def test_a_yearly_yield_is_taken_on_the_price(self):
        plain = lognormal_thesis(40.0, 0.3, RollAlternativeTests.NEW)
        paid = self.put_roll({**plain, "dividend": {
            "yield_per_year": 0.05, "observed_at": "2026-10-27",
            "source": "https://example.com/policy"}})["dividend"]
        # 5% of 40 a year over the 546 days from the old expiry.
        self.assertEqual(paid["old_to_new_expiry"],
                         round(0.05 * 40.0 * 546 / 365, 2))
        self.assertEqual(paid["basis"],
                         "yearly yield on today's price, spread evenly")

    def test_without_a_record_the_flag_names_it_and_changes_nothing(self):
        plain = lognormal_thesis(40.0, 0.3, RollAlternativeTests.NEW)
        flagged = self.put_roll(plain, dividend_flag="paid one in May")
        self.assertEqual(flagged["bases"], self.put_roll(plain)["bases"])
        self.assertEqual(flagged["dividend"],
                         {"modelled": False, "note": DIVIDEND_NOT_MODELLED,
                          "why": "paid one in May"})
        self.assertTrue(flagged["line"].endswith(
            "; dividend not modelled (paid one in May)."))

    def test_a_short_call_before_an_ex_date_is_named_never_priced(self):
        def call_roll(dividend):
            return roll(right="CALL", spot=100.0, as_of=AS_OF,
                        net_credit=1.2, close_strike=90.0,
                        close_expiry=date(2026, 12, 18), open_strike=110.0,
                        open_expiry=LEAP, close_price=11.0,
                        open_premium=12.2, close_iv=0.25, open_iv=0.3,
                        thesis={**THESIS, "dividend": dividend})[
                "alternatives"]["dividend"]["early_exercise"]

        dated = call_roll({"ex_dates": [{"date": "2026-12-01",
                                         "per_share": 3.0}],
                           "observed_at": "2026-10-27",
                           "source": "https://example.com/declared"})
        self.assertEqual(len(dated), 1)
        self.assertTrue(dated[0].startswith(
            "old call: early exercise likely just before 2026-12-01 "
            "(dividend 3.00 above the "))
        self.assertTrue(dated[0].endswith(
            "; not in these values (European model)"))
        yearly = call_roll({"per_share_per_year": 3.0,
                            "observed_at": "2026-10-27",
                            "source": "https://example.com/policy"})
        self.assertEqual(yearly, ["early exercise before ex-dates not "
                                  "assessed: the dividend record names no "
                                  "ex-dates"])


# A run's own IBKR reads, in the two shapes candidates carry.
def snapshot(conid, result, *, nested=False, call_id="quote"):
    text = json.dumps(result)
    if nested:
        return {"tool_call_id": call_id, "call": {
            "action": "get_price_snapshot",
            "arguments": {"contract_id": conid}}, "result": {"text": text}}
    return {"tool_call_id": call_id, "action": "get_price_snapshot",
            "arguments": {"contract_id": conid}, "result": text}


OPTION_QUOTE = {
    "bid-ask": {"bid": 32.4, "ask": 33.3},
    "option-midpoint-iv": {"annualIv": 0.579, "isValid": True},
    "option-greeks": {"delta": 0.69},
}
STOCK_QUOTE = {"last": {"price": 94.09},
               "bid-ask": {"bid": 94.06, "ask": 94.08}}
CHAIN_READ = {
    "tool_call_id": "chain", "call": {
        "action": "get_option_data",
        "arguments": {"expiration_id": "270639@SMART/OPT/SMART/20290119/X/1"}},
    "result": {"contracts": [{"strike": "100", "call_contract_id": 923539139,
                              "put_contract_id": 923540000}]},
}
SELL_CALL = {
    "action": "SELL_TO_OPEN", "symbol": "QWJJ",
    "contract_description": "QWJJ Jan 19 2029 $100 Call",
    "contract_id_ex": "923539139@SMART", "quantity": 1,
    "order_type": "LIMIT", "limit_price": 33.07,
}


def evidence(*calls):
    return {"ex_ante_snapshot": {"evidence": [{"tool_calls": list(calls)}]}}


class EvidenceTests(unittest.TestCase):

    def test_the_chain_and_underlying_come_from_the_runs_reads(self):
        for nested in (False, True):
            with self.subTest(nested=nested):
                result = payoff_from_evidence(SELL_CALL, evidence(
                    snapshot(923539139, OPTION_QUOTE, nested=nested),
                    snapshot(270639, STOCK_QUOTE, nested=nested),
                    snapshot(111, {"last": {"price": 5.0}}), CHAIN_READ,
                ), as_of=AS_OF)
                self.assertEqual(result["spot"], 94.07)
                self.assertEqual(result["called_away_price"], 133.07)
                self.assertEqual(result["delta_sold"], 0.69)
                self.assertEqual(result["iv_pct"], 57.9)
                self.assertEqual(result["odds_source"], "chain read")

    def test_the_payoff_says_where_its_market_odds_come_from(self):
        """Adversarial round 2: odds from the premium's own volatility (or
        one typed into the instruction) are not the chain read's."""
        no_iv = {"bid-ask": OPTION_QUOTE["bid-ask"]}
        sale = payoff_from_evidence(SELL_CALL, evidence(
            snapshot(923539139, no_iv), snapshot(270639, STOCK_QUOTE),
            CHAIN_READ), as_of=AS_OF)
        self.assertEqual((sale["odds_source"], sale["iv_source"]),
                         ("premium", "premium"))
        self.assertIn("(premium)", sale["basis"])
        legs = [
            {"action": "BUY_TO_CLOSE", "contract_id_ex": "700@SMART",
             "contract_description": "QWJJ Nov20'26 90 CALL",
             "limit_price": 5.0},
            {"action": "SELL_TO_OPEN", "contract_id_ex": "923539139@SMART",
             "contract_description": "QWJJ Jan19'29 100 CALL",
             "limit_price": 6.1, "bid": 6.1, "ask": 6.5,
             "implied_vol": 0.5}]
        roll = {"action": "ROLL", "symbol": "QWJJ", "limit_price": 1.1,
                "contract_id_ex": "0;;;700@SMART/1,923539139@SMART/-1",
                "legs": legs}
        stock = (snapshot(270639, STOCK_QUOTE), CHAIN_READ)
        sold_read = snapshot(923539139, OPTION_QUOTE)
        bought_read = snapshot(700, {"bid-ask": {"bid": 4.9, "ask": 5.0},
                                     "option-midpoint-iv": {
                                         "annualIv": 0.6, "isValid": True}})
        for reads, source, legs in (
                ((), "instruction quote", ("instruction quote", "premium")),
                ((sold_read, bought_read), "chain read",
                 ("chain read", "chain read")),
                # Adversarial round 3: the buy-back leg unread.
                ((sold_read,), "premium", ("chain read", "premium")),
                ((snapshot(923539139, no_iv), bought_read), "premium",
                 ("premium", "chain read"))):
            with self.subTest(reads=len(reads), source=source):
                result = payoff_from_evidence(
                    roll, evidence(*reads, *stock), as_of=AS_OF)
                self.assertEqual(result["odds_source"], source)
                self.assertEqual(result["odds_legs"],
                                 dict(zip(("sold", "bought"), legs)))

    def test_a_stock_position_or_a_named_read_finds_the_underlying(self):
        position = {"positions": [{"asset_class": "STK", "conid": "270639",
                                   "symbol": "QWJJ"}]}
        for calls in (
            (snapshot(270639, STOCK_QUOTE), snapshot(111, STOCK_QUOTE),
             position),
            (snapshot(270639, STOCK_QUOTE, call_id="scout-qwjj-spot-1"),
             snapshot(111, STOCK_QUOTE, call_id="scout-qwj-spot-1")),
        ):
            with self.subTest(calls=len(calls)):
                result = payoff_from_evidence(SELL_CALL, evidence(
                    snapshot(923539139, OPTION_QUOTE), *calls), as_of=AS_OF)
                self.assertEqual(result["spot"], 94.07)

    def test_two_unnamed_stock_quotes_leave_the_payoff_unavailable(self):
        result = payoff_from_evidence(SELL_CALL, evidence(
            snapshot(923539139, OPTION_QUOTE), snapshot(270639, STOCK_QUOTE),
            snapshot(111, STOCK_QUOTE)), as_of=AS_OF)
        self.assertEqual(result, {
            "unavailable": "no QWJJ quote in this run's reads",
            "sentence": "Payoff not computed: no QWJJ quote in this run's "
                        "reads."})

    def test_other_instructions_and_unparsed_terms_have_no_payoff(self):
        reads = evidence(snapshot(270639, STOCK_QUOTE), CHAIN_READ)
        for instruction in (
            {**SELL_CALL, "action": "BUY_TO_OPEN"},
            {**SELL_CALL, "action": "BUY_TO_CLOSE",
             "contract_description": "QWJJ"},
            {"action": "ROLL", "symbol": "QQY"},
            {**SELL_CALL, "contract_description": "QWJJ"},
            None,
        ):
            with self.subTest(instruction=instruction):
                self.assertIsNone(payoff_from_evidence(
                    instruction, reads, as_of=AS_OF))

    def test_a_roll_reads_its_legs_and_the_credit_sign(self):
        instruction = {
            "action": "ROLL", "symbol": "QWJJ", "limit_price": -1.1,
            "contract_description": "QWJJ roll: BUY TO CLOSE 2026-11-20 90 "
                                    "CALL / SELL TO OPEN 2029-01-19 100 CALL",
            "contract_id_ex": "0;;;700@SMART/1,923539139@SMART/-1",
            "legs": [
                {"action": "BUY_TO_CLOSE", "contract_id_ex": "700@SMART",
                 "contract_description": "QWJJ Nov20'26 90 CALL",
                 "limit_price": 5.0},
                {"action": "SELL_TO_OPEN", "contract_id_ex": "923539139@SMART",
                 "contract_description": "QWJJ Jan19'29 100 CALL",
                 "limit_price": 6.1},
            ],
        }
        result = payoff_from_evidence(instruction, evidence(
            snapshot(923539139, OPTION_QUOTE), snapshot(270639, STOCK_QUOTE),
            CHAIN_READ), as_of=AS_OF)
        self.assertEqual(result["kind"], "roll_call")
        self.assertEqual(result["net_credit"], 1.1)
        self.assertEqual(result["new_called_away_price"], 101.1)
        self.assertEqual(result["days_added"], 791)
        self.assertEqual(result["delta_sold"], 0.69)

    def test_an_expired_option_is_unavailable_not_an_error(self):
        result = payoff_from_evidence(SELL_CALL, evidence(
            snapshot(923539139, OPTION_QUOTE), snapshot(270639, STOCK_QUOTE),
            CHAIN_READ), as_of=datetime(2029, 2, 1, tzinfo=timezone.utc))
        self.assertEqual(result["unavailable"], "option_expired")


class CardTests(unittest.TestCase):
    """A premium card carries the payoff; its open instruction row the
    sentence."""

    def records(self):
        output = {
            "rationale": "r", "instruction": SELL_CALL,
            "instruction_staged": True, "ibkr_instruction_id": "102",
            **evidence(snapshot(923539139, OPTION_QUOTE),
                       snapshot(270639, STOCK_QUOTE), CHAIN_READ),
        }
        return [
            cycle_receipt("c1", status="recommended",
                          at="2026-10-28T15:40:00Z"),
            {"record_type": "cycle_stage", "payload": {
                "cycle_id": "c1", "stage_id": "decision", "output": output}},
            create_event("c1", "102", instruction=SELL_CALL,
                         at="2026-10-28T15:33:20Z"),
        ]

    def test_the_card_and_its_open_instruction_show_the_payoff(self):
        [card] = build_decision_cards(self.records())
        self.assertEqual(card["payoff"]["called_away_price"], 133.07)
        sentence = card["payoff"]["sentence"]
        self.assertTrue(sentence.startswith("Sells shares at 133.07 ("))
        summary = summarise(self.records())
        self.assertEqual(summary["cards"][0]["payoff"]["sentence"], sentence)
        [row] = summary["open_instructions"]
        self.assertEqual((row["instruction_id"], row["payoff"]),
                         ("102", sentence))
        self.assertIn("payoff (SELL_TO_OPEN and ROLL cards",
                      summary["what_this_means"])

    def test_a_card_without_a_premium_instruction_has_no_payoff(self):
        records = [cycle_receipt("c1", status="wait")]
        [card] = build_decision_cards(records)
        self.assertNotIn("payoff", card)

    def roll_records(self, *, thesis_at=None):
        """A put roll whose run kept the underlying quote and each leg's
        quote in the instruction (no IBKR read of either), with the name's
        thesis version recorded at ``thesis_at`` (none when ``None``)."""
        instruction = {
            "action": "ROLL", "symbol": "XYZ", "limit_price": 0.3,
            "contract_description": "XYZ roll: BUY TO CLOSE 2026-12-18 50 "
                                    "PUT / SELL TO OPEN 2028-06-16 48 PUT",
            "contract_id_ex": "0;;;801@SMART/1,802@SMART/-1",
            "underlying_quote": {"bid": 39.95, "ask": 40.05,
                                 "quote_type": "DELAYED"},
            "legs": [
                {"action": "BUY_TO_CLOSE", "contract_id_ex": "801@SMART",
                 "contract_description": "XYZ Dec18'26 50 PUT",
                 "limit_price": 10.1, "bid": 9.9, "ask": 10.1,
                 "implied_vol": 0.3},
                {"action": "SELL_TO_OPEN", "contract_id_ex": "802@SMART",
                 "contract_description": "XYZ Jun16'28 48 PUT",
                 "limit_price": 10.4, "bid": 10.4, "ask": 10.8,
                 "implied_vol": 0.3}],
            "priced_alternatives": [
                {"right": "P", "strike": 46, "expiry": "2029-01-19",
                 "bid": 10.6, "ask": 11.0, "implied_vol": 0.3}],
        }
        records = [
            cycle_receipt("c1", status="recommended",
                          at="2026-10-28T15:40:00Z"),
            {"record_type": "cycle_stage", "payload": {
                "cycle_id": "c1", "stage_id": "decision", "output": {
                    "rationale": "r", "instruction": instruction,
                    "instruction_staged": True,
                    "ibkr_instruction_id": "104"}}},
            create_event("c1", "104", instruction=instruction,
                         at="2026-10-28T15:33:20Z"),
        ]
        if thesis_at is not None:
            scenarios = lognormal_thesis(40.0, 0.7, date(2028, 6, 16))
            records.insert(0, {
                "record_type": "thesis_version", "created_at": thesis_at,
                "payload": {
                    "symbol": "XYZ", "version": 1, "version_id": "xyz-v1",
                    "written_at": "2026-10-27T20:00:00Z",
                    "horizon": "2028-06-16",
                    "scenarios": {name: scenarios[name] for name in (
                        "bear", "base", "bull")}}})
        return records

    def test_a_roll_card_shows_the_four_alternatives_in_one_line(self):
        summary = summarise(self.roll_records(
            thesis_at="2026-10-28T09:00:00Z"))
        payoff = summary["cards"][0]["payoff"]
        line = payoff["alternatives"]["line"]
        self.assertEqual(payoff["thesis"]["version"], "xyz-v1")
        self.assertEqual(payoff["spot"], 40.0)
        self.assertEqual(payoff["recommendation"], CLOSE)
        self.assertRegex(line, r"thesis lognormal: keep -?\d+\.\d\d, roll "
                               r"-?\d+\.\d\d, close -10\.10, keep and buy "
                               r"if not assigned -?\d+\.\d\d; close is "
                               r"best")
        self.assertIn("Other expiries priced: 1; furthest meeting the "
                      "rules: 2029-01-19 46.00 at 0.50", payoff["sentence"])
        [row] = summary["open_instructions"]
        self.assertEqual(row["payoff"], payoff["sentence"])
        self.assertIn(line, row["payoff"])

    def test_a_thesis_recorded_after_the_run_is_not_used(self):
        for thesis_at in (None, "2026-10-28T16:00:00Z"):
            with self.subTest(thesis_at=thesis_at):
                [card] = build_decision_cards(self.roll_records(
                    thesis_at=thesis_at))
                self.assertEqual(card["payoff"]["thesis"], NO_THESIS)
                self.assertIn("Per share to 2028-06-16: no thesis; rules "
                              "met (credit 0.30, strike 50.00 to 48.00); "
                              "market: keep ",
                              card["payoff"]["sentence"])

    def close_records(self, *, thesis=True):
        """The Mac's "close is best" staged as a single BUY_TO_CLOSE: the
        put of ``roll_records`` bought back at the ask, nothing sold."""
        instruction = {
            "action": "BUY_TO_CLOSE", "symbol": "XYZ", "quantity": 1,
            "contract_description": "XYZ 2026-12-18 50 PUT",
            "contract_id_ex": "801@SMART", "order_type": "LIMIT",
            "limit_price": 10.1, "time_in_force": "DAY",
            "bid": 9.9, "ask": 10.1, "implied_vol": 0.3,
            "underlying_quote": {"bid": 39.95, "ask": 40.05,
                                 "quote_type": "LIVE"},
        }
        records = self.roll_records(
            thesis_at="2026-10-28T09:00:00Z" if thesis else None)
        records[-2]["payload"]["output"]["instruction"] = instruction
        records[-1] = create_event("c1", "104", instruction=instruction,
                                   at="2026-10-28T15:33:20Z")
        return records

    def test_a_close_card_weighs_close_against_keep(self):
        from .roll_verdicts import ShortOption, option_verdict

        summary = summarise(self.close_records())
        payoff = summary["cards"][0]["payoff"]
        self.assertEqual((payoff["kind"], payoff["buy_price"],
                          payoff["recommendation"], payoff["horizon"]),
                         ("close_put", 10.1, CLOSE, "2028-06-16"))
        self.assertEqual(payoff["thesis"]["version"], "xyz-v1")
        self.assertGreater(payoff["close_margin_per_share"], 0)
        # The same keep and close values as the Mac's verdict line for
        # this option (runtime/roll_verdicts.py, no roll priced).
        verdict = option_verdict(
            ShortOption.from_row({
                "symbol": "XYZ", "right": "PUT", "strike": 50.0,
                "expiry": "2026-12-18", "multiplier": 100.0,
                "currency": "USD", "mark": 10.1, "spot": 40.0, "vol": 0.3,
                "rate": 0.0, "model_roll": None}),
            thesis=lognormal_thesis(40.0, 0.7, date(2028, 6, 16)),
            thesis_label="thesis:XYZ:v1", quotes=None,
            as_of=datetime(2026, 10, 28, 15, 40, tzinfo=timezone.utc))
        self.assertEqual(verdict["verdict"], CLOSE)
        self.assertEqual(payoff["values"], verdict["values"])
        self.assertRegex(payoff["sentence"], (
            r"^Close: buys back the 50\.00 PUT of 2026-12-18 at 10\.10 a "
            r"share; market odds of assignment \d+%; delta bought \d\.\d\d\. "
            r"Per share to 2028-06-16 under xyz-v1, thesis lognormal: keep "
            r"-\d+\.\d\d, "
            r"close -10\.10; close beats keep by \d+\.\d\d\.$"))
        [row] = summary["open_instructions"]
        self.assertEqual(row["payoff"], payoff["sentence"])
        self.assertIn("a BUY_TO_CLOSE card weighs close against keep",
                      summary["what_this_means"])

    def test_a_close_card_without_a_thesis_weighs_nothing(self):
        [card] = build_decision_cards(self.close_records(thesis=False))
        self.assertIsNone(card["payoff"]["recommendation"])
        self.assertTrue(card["payoff"]["sentence"].endswith(
            "Keep and close not weighed: no thesis."))


if __name__ == "__main__":
    unittest.main()
