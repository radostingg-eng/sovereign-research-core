"""Tests for deterministic derivative analytics and capital guards."""
import math
import unittest

from .derivative_risk import (
    derivative_capital_requirement,
    derive_derivative_analytics,
    equity_option_greeks,
    futures_option_greeks,
)
from .research import candidate_gate


class DerivativeRiskTests(unittest.TestCase):
    def test_equity_greeks_are_finite_and_directionally_correct(self):
        result = equity_option_greeks(
            spot=100, strike=100, time_years=1, rate=0.05,
            vol=0.20, right="C",
        )
        self.assertAlmostEqual(result["delta"], 0.6368, places=3)
        self.assertGreater(result["gamma"], 0)
        self.assertLess(result["theta_per_day"], 0)
        self.assertGreater(result["vega_per_1pct"], 0)

    def test_futures_option_uses_black76_shape(self):
        result = futures_option_greeks(
            forward=100, strike=100, time_years=1, rate=0.05,
            vol=0.20, right="C",
        )
        expected_delta = math.exp(-0.05) * (1 + math.erf(0.1 / math.sqrt(2))) / 2
        self.assertAlmostEqual(result["delta"], expected_delta, places=10)
        self.assertGreater(result["gamma"], 0)
        self.assertLess(result["theta_per_day"], 0)
        self.assertGreater(result["vega_per_1pct"], 0)

    def test_invalid_broker_iv_is_recovered_from_midpoint(self):
        result = derive_derivative_analytics(
            {
                "underlying": 100,
                "strike": 100,
                "time_years": 1,
                "right": "C",
                "implied_vol": -1,
                "bid": 9.2,
                "ask": 9.8,
            },
            model="black76",
            rate=0.05,
        )
        self.assertTrue(result["valid"])
        self.assertEqual(result["iv_source"], "midpoint_derived_iv")
        self.assertTrue(math.isfinite(result["implied_vol"]))
        self.assertGreater(result["delta"], 0)

    def test_invalid_iv_without_midpoint_fails_closed(self):
        with self.assertRaises(ValueError):
            derive_derivative_analytics(
                {
                    "underlying": 100,
                    "strike": 100,
                    "time_years": 1,
                    "right": "C",
                    "implied_vol": -1,
                },
                model="black76",
            )

    def test_defined_risk_uses_max_loss_when_broker_margin_missing(self):
        result = derivative_capital_requirement(
            {"defined_risk": True, "max_loss": 2500},
            broker_margin=None,
        )
        self.assertTrue(result["valid"])
        self.assertEqual(result["basis"], "defined_risk_max_loss")
        self.assertEqual(result["capital_reserve"], 2500)

    def test_naked_structure_stays_blocked_without_margin(self):
        result = derivative_capital_requirement(
            {"defined_risk": False, "max_loss": 2500},
            broker_margin=None,
        )
        self.assertFalse(result["valid"])
        self.assertEqual(
            result["blocker"],
            "broker_margin_unavailable_and_structure_not_proven_defined_risk",
        )

    def test_broker_margin_takes_precedence(self):
        result = derivative_capital_requirement(
            {"defined_risk": True, "max_loss": 2500},
            broker_margin=1800,
        )
        self.assertEqual(result["basis"], "broker_margin")
        self.assertEqual(result["capital_reserve"], 1800)

    def test_fop_candidate_is_ready_with_recovered_iv_and_defined_risk(self):
        ok, blockers = candidate_gate(
            {
                "candidate_id": "fop-1",
                "expected_return": 0.1,
                "risk": 0.2,
                "capital_usage": 1000,
                "evidence_status": "verified",
                "instrument_type": "FOP",
                "derivative_evidence": {
                    "model": "black76",
                    "market": {
                        "underlying": 7744.75,
                        "strike": 7750,
                        "time_years": 2 / 365,
                        "right": "C",
                        "implied_vol": -1,
                        "bid": 34.5,
                        "ask": 35.25,
                    },
                    "rate": 0.04,
                    "structure": {"defined_risk": True, "max_loss": 1000},
                },
            },
            {"capacity": {"assignment_to_nav": 0.1}},
        )
        self.assertTrue(ok, blockers)
        self.assertEqual(blockers, [])

    def test_fop_candidate_without_margin_or_defined_risk_is_blocked(self):
        ok, blockers = candidate_gate(
            {
                "candidate_id": "fop-2",
                "expected_return": 0.1,
                "risk": 0.2,
                "capital_usage": 1000,
                "evidence_status": "verified",
                "instrument_type": "FOP",
                "derivative_evidence": {
                    "model": "black76",
                    "market": {
                        "underlying": 7744.75,
                        "strike": 7750,
                        "time_years": 2 / 365,
                        "right": "C",
                        "implied_vol": -1,
                        "bid": 34.5,
                        "ask": 35.25,
                    },
                    "rate": 0.04,
                    "structure": {"defined_risk": False},
                },
            },
            {"capacity": {"assignment_to_nav": 0.1}},
        )
        self.assertFalse(ok)
        self.assertIn(
            "derivative:broker_margin_unavailable_and_structure_not_proven_defined_risk",
            blockers,
        )

if __name__ == "__main__":
    unittest.main()
