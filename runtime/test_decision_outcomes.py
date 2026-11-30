"""Thirteen decisions, none graded, while the evidence sat in the repo."""

import unittest

from .decision_outcomes import (
    observable_state,
    summarise,
    ungraded_decisions,
)


def cycle(as_of, status, *, nlv=None, qzxx=None, nested=False):
    snapshot = {}
    if nlv is not None:
        snapshot["account_summary" if nested else "net_liquidation"] = (
            {"net_liquidation": nlv} if nested else nlv)
    if qzxx is not None:
        if nested:
            snapshot["attention_positions"] = [
                {"symbol": "QZXX", "market_value": qzxx}]
        else:
            snapshot["positions"] = {"QZXX": {"market_value": qzxx}}
    return {"as_of": as_of, "snapshot": snapshot,
            "decision": {"status": status, "rationale": "because"}}


class AWaitIsADecisionWithAConsequenceTests(unittest.TestCase):
    """Declining to trim a position is a position held. An hour later it is
    worth something different, and that is attributable in exactly the way a
    fill would be."""

    def test_a_wait_is_paired_with_what_followed(self):
        rows = ungraded_decisions([cycle("t1", "wait", nlv=780.0, qzxx=142.0),
                                   cycle("t2", "wait", nlv=858.0, qzxx=156.2)])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["decision"], "wait")
        self.assertEqual(rows[0]["net_liquidation_change_pct"], 10.0)
        self.assertEqual(rows[0]["position_change_pct"]["QZXX"], 10.0)

    def test_the_latest_cycle_is_not_graded(self):
        """Nothing has happened after it, so there is nothing to compare."""
        rows = ungraded_decisions([cycle("t1", "wait", nlv=780.0),
                                   cycle("t2", "wait", nlv=858.0)])
        self.assertEqual([r["decided_at"] for r in rows], ["t1"])

    def test_one_cycle_cannot_be_graded_at_all(self):
        self.assertEqual(ungraded_decisions([cycle("t1", "wait", nlv=780.0)]), [])

    def test_a_missing_value_does_not_invent_a_change(self):
        rows = ungraded_decisions([cycle("t1", "wait"), cycle("t2", "wait")])
        self.assertIsNone(rows[0]["net_liquidation_change_pct"])
        self.assertEqual(rows[0]["position_change_pct"], {})


class BothSnapshotShapesAreReadTests(unittest.TestCase):
    """attention_positions and account_summary are what the host actually
    sends; positions and net_liquidation are what the worked example shows.
    Declaring one correct would have refused real data."""

    def test_the_nested_shape_the_host_uses(self):
        rows = ungraded_decisions([
            cycle("t1", "wait", nlv=780.0, qzxx=142.0, nested=True),
            cycle("t2", "wait", nlv=819.0, qzxx=149.1, nested=True)])
        self.assertEqual(rows[0]["net_liquidation_change_pct"], 5.0)
        self.assertEqual(rows[0]["position_change_pct"]["QZXX"], 5.0)

    def test_the_flat_shape_the_example_shows(self):
        state = observable_state(cycle("t1", "wait", nlv=780.0, qzxx=142.0))
        self.assertEqual(state["net_liquidation"], 780.0)
        self.assertEqual(state["positions"]["QZXX"], 142.0)

    def test_nested_snapshot_time_is_preserved(self):
        data = cycle("top", "wait", nlv=780.0, qzxx=142.0, nested=True)
        data["snapshot"]["as_of"] = "nested"
        state = observable_state(data)
        self.assertEqual(state["as_of"], "nested")


def attested_cycle(as_of, status, *, weight_pct=None):
    """A value-free attestation cycle (#416): no market_value anywhere,
    so net_liquidation is never observable and a position's move is a
    weight_pct percentage-point delta, not a dollar percent-of-prior."""
    snapshot = {}
    if weight_pct is not None:
        snapshot["positions"] = {
            "QZXX": {"weight_pct": weight_pct, "side": "long"},
        }
    return {"as_of": as_of, "snapshot": snapshot,
            "decision": {"status": status, "rationale": "because"}}


class AnAttestedSnapshotIsGradedByWeightNotDollarsTests(unittest.TestCase):
    """#416: an attested cycle never carries market_value or NLV, so grading
    it must use weight_pct percentage-point deltas and report net
    liquidation change as unavailable, never invented from nothing."""

    def test_weight_pct_moves_as_percentage_points(self):
        rows = ungraded_decisions([
            attested_cycle("t1", "wait", weight_pct=5.2),
            attested_cycle("t2", "wait", weight_pct=6.0)])
        self.assertEqual(len(rows), 1)
        self.assertEqual(
            rows[0]["position_weight_change_pp"]["QZXX"], 0.8)
        # A weight-of-NAV delta is not a dollar move; the dollar-based
        # field stays empty rather than misreading percent as dollars.
        self.assertEqual(rows[0]["position_change_pct"], {})

    def test_net_liquidation_change_is_unavailable_not_invented(self):
        rows = ungraded_decisions([
            attested_cycle("t1", "wait", weight_pct=5.0),
            attested_cycle("t2", "wait", weight_pct=5.0)])
        self.assertIsNone(rows[0]["net_liquidation_change_pct"])


class TheRuntimeRefusesToScoreTests(unittest.TestCase):
    """A WAIT that avoided a loss and a WAIT that missed a gain look identical
    over one hour on the one path that happened. Scoring them would encode a
    view of what good looks like, which is the host's work."""

    def test_no_verdict_field_is_produced(self):
        rows = ungraded_decisions([cycle("t1", "wait", nlv=780.0),
                                   cycle("t2", "wait", nlv=858.0)])
        for banned in ("correct", "score", "grade", "verdict", "good"):
            self.assertNotIn(banned, rows[0])

    def test_the_guidance_says_the_numbers_are_not_a_verdict(self):
        text = summarise([cycle("t1", "wait", nlv=780.0),
                          cycle("t2", "wait", nlv=858.0)])["what_this_means"]
        self.assertIn("not say whether a", text.lower())
        self.assertIn("premature", text)
