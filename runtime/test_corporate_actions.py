"""Corporate actions that change a contract's deliverable or a thesis's
share basis (#416): synthetic records only, on the QWJJ and XYZ fixtures of
the payoff and passing-strike tests."""

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from . import corporate_actions as ca
from . import passing_strikes as ps
from .option_payoff import payoff_from_evidence
from .test_option_payoff import (
    AS_OF, CHAIN_READ, OPTION_QUOTE, SELL_CALL, STOCK_QUOTE, THESIS, evidence,
    snapshot,
)
from .test_passing_strikes import NOW, run, version
from .theses import WRITE_SHAPE, clean_content, payoff_thesis

ROOT = Path(__file__).resolve().parents[1]


def action(symbol="QWJJ", deliverable=None, **over):
    return {"action_id": f"{symbol}-2027-01-stock_distribution",
            "symbol": symbol, "kind": "stock_distribution",
            "description": "one Class C share for each share",
            "ratio": {"receive": 1, "per": 1, "of": f"{symbol} Class C"},
            "post_per_pre": 2, "ex_date": None, "expected_by": "2027-01-31",
            "announced": "2026-10-25", "source": "https://example.com/8-k",
            "observed_at": "2026-10-28", "deliverable": deliverable, **over}


NEUTRAL = {"per_contract": "100 shares plus 100 Class C shares",
           "pre_action_shares": 100, "strike": "unchanged",
           "source": "https://example.com/occ-memo", "observed_at": "2026-12-01"}


def actions(*rows):
    return ca.read_actions({"actions": list(rows)})[0]


def sale(acts, thesis=None):
    return payoff_from_evidence(SELL_CALL, evidence(
        snapshot(923539139, OPTION_QUOTE), snapshot(270639, STOCK_QUOTE),
        CHAIN_READ), as_of=AS_OF, thesis=thesis, actions=acts)


class RecordTests(unittest.TestCase):

    def test_records_are_validated_and_read_from_the_profile_root(self):
        kept, dropped = ca.read_actions({"actions": [
            action(), action(kind="rename"), action(expected_by=None),
            action(deliverable={"per_contract": "?"}), "not a record"]})
        self.assertEqual([a.action_id for a in kept],
                         ["QWJJ-2027-01-stock_distribution"])
        self.assertEqual(dropped, ["1:kind", "2:ex_date", "3:deliverable",
                                   "4:not_object"])
        # Without an ex-date it counts from the first day of the month.
        self.assertEqual(kept[0].effective, date(2027, 1, 1))
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(ca.load_actions(folder), ())
            (Path(folder) / ca.FILE).write_text(json.dumps(
                {"schema_version": 1, "actions": [action("XYZ")]}))
            self.assertEqual([a.symbol for a in ca.load_actions(folder)],
                             ["XYZ"])


class PayoffTests(unittest.TestCase):

    def test_no_deliverable_means_no_verdict_and_a_recorded_one_prices(self):
        plain = sale(())
        missing = sale(actions(action()), THESIS)
        self.assertEqual(missing["unavailable"],
                         "deliverable adjustment not recorded: "
                         "QWJJ-2027-01-stock_distribution (one Class C share "
                         "for each share; expected by 2027-01-31)")
        self.assertNotIn("thesis_ev_per_share", missing)
        # 100 shares plus 100 Class C for the same aggregate strike is what
        # 100 shares were worth: priced as before.
        self.assertEqual(sale(actions(action(deliverable=NEUTRAL))), plain)
        half = sale(actions(action(deliverable={
            **NEUTRAL, "per_contract": "100 Class A shares only",
            "pre_action_shares": 50})))
        self.assertTrue(half["unavailable"].startswith(
            "deliverable recorded but not modelled (100 Class A shares "
            "only): QWJJ-2027-01"), half)
        # An action after the expiry, or another name's, changes nothing.
        self.assertEqual(sale(actions(action(expected_by="2029-03-31"))),
                         plain)
        self.assertEqual(sale(actions(action("XYZ"))), plain)

    def test_a_thesis_is_read_on_its_share_basis(self):
        recorded = actions(action(deliverable=NEUTRAL))
        written = {**THESIS, "written_at": "2026-10-27T10:00:00Z",
                   "horizon": "2029-01-19"}
        # Written after the announcement with no basis: not used.
        unstated = sale(recorded, written)
        self.assertEqual(unstated["thesis_not_used"],
                         "thesis share basis not stated: "
                         "QWJJ-2027-01-stock_distribution (one Class C share "
                         "for each share; expected by 2027-01-31)")
        self.assertNotIn("thesis_ev_per_share", unstated)
        self.assertTrue(unstated["sentence"].endswith(
            "Thesis not used: " + unstated["thesis_not_used"] + "."))
        # Written before it was announced: today's shares, used as is.
        before = {**written, "written_at": "2026-10-20T10:00:00Z"}
        self.assertEqual(sale(recorded, before)["thesis_ev_per_share"],
                         sale((), before)["thesis_ev_per_share"])
        # Prices per post-distribution share: two of them are one share
        # today (post_per_pre 2).
        post = {**written, "share_basis": {"as_of": "2027-02-01",
                                           "note": "one post-split share"}}
        doubled = {**written, **{name: {**THESIS[name],
                                        "price": THESIS[name]["price"] * 2}
                                 for name in ("bear", "base", "bull")}}
        self.assertEqual(sale(recorded, post)["thesis_ev_per_share"],
                         sale((), doubled)["thesis_ev_per_share"])
        # Without the ratio from the source it cannot be converted.
        bare = actions(action(deliverable=NEUTRAL, post_per_pre=None))
        self.assertTrue(sale(bare, post)["thesis_not_used"].startswith(
            "thesis share basis not convertible (no post_per_pre recorded)"))
        # A basis stated before the action is today's shares.
        pre = {**written, "share_basis": {"as_of": "2026-10-27"}}
        self.assertEqual(sale(recorded, pre)["thesis_ev_per_share"],
                         sale((), pre)["thesis_ev_per_share"])

    def test_a_roll_into_an_unrecorded_deliverable_gets_no_verdict(self):
        instruction = {
            "action": "ROLL", "symbol": "QWJJ", "limit_price": -1.1,
            "contract_id_ex": "0;;;700@SMART/1,923539139@SMART/-1",
            "legs": [
                {"action": "BUY_TO_CLOSE", "contract_id_ex": "700@SMART",
                 "contract_description": "QWJJ Nov20'26 90 CALL",
                 "limit_price": 5.0},
                {"action": "SELL_TO_OPEN", "contract_id_ex": "923539139@SMART",
                 "contract_description": "QWJJ Jan19'29 100 CALL",
                 "limit_price": 6.1}]}
        result = payoff_from_evidence(instruction, evidence(
            snapshot(923539139, OPTION_QUOTE), snapshot(270639, STOCK_QUOTE),
            CHAIN_READ), as_of=AS_OF, actions=actions(action()))
        self.assertTrue(result["unavailable"].startswith(
            "deliverable adjustment not recorded: QWJJ-2027-01"), result)
        self.assertNotIn("recommendation", result)


class PassingStrikeTests(unittest.TestCase):

    def block(self, acts, payload=None):
        found = ps.latest_chain_reads(
            [run("cycle-a", "2026-10-28T15:00:00Z")], ["XYZ"], now=NOW)
        return ps.assess(payload or version()["payload"], found["XYZ"],
                         actions=acts)

    def test_the_longest_expiry_is_not_derived_without_its_deliverable(self):
        plain = self.block(())
        self.assertEqual(self.block(actions(action("XYZ")))["line"],
                         "not derived at 2029-01-19: deliverable adjustment "
                         "not recorded: XYZ-2027-01-stock_distribution (one "
                         "Class C share for each share; expected by "
                         "2027-01-31)")
        recorded = actions(action("XYZ", deliverable=NEUTRAL))
        self.assertEqual(self.block(recorded)["line"], plain["line"])
        # A version written after the announcement must state its basis.
        later = version(written="2026-10-27T12:00:00Z")["payload"]
        self.assertTrue(self.block(recorded, later)["line"].startswith(
            "not derived at 2029-01-19: thesis share basis not stated"))
        stated = {**later, "share_basis": {"as_of": "2026-10-27"}}
        # Derived as if no action were recorded (the written time places
        # the thesis lognormal, so compare the same version).
        self.assertEqual(self.block(recorded, stated)["line"],
                         self.block((), stated)["line"])


class ThesisFieldTests(unittest.TestCase):

    def test_the_share_basis_is_a_thesis_field_writers_see(self):
        cleaned, parts = clean_content({"share_basis": {
            "as_of": "2027-02-01", "note": "one Class A share after the "
                                           "Class C distribution"}},
            date(2026, 10, 29))
        self.assertEqual(parts, [])
        self.assertEqual(cleaned["share_basis"]["as_of"], "2027-02-01")
        self.assertEqual(payoff_thesis({"share_basis": cleaned[
            "share_basis"]})["share_basis"], cleaned["share_basis"])
        _cleaned, parts = clean_content({"share_basis": {"note": "x"}},
                                        date(2026, 10, 29))
        self.assertEqual(parts, [("/share_basis", "as_of")])
        self.assertEqual(set(WRITE_SHAPE["share_basis"]), {"as_of", "note"})
        self.assertIn("corporate_actions.json",
                      WRITE_SHAPE["share_basis"]["as_of"])


if __name__ == "__main__":
    unittest.main()
