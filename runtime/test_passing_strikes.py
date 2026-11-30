"""Passing strikes (#416, gate DQ4): the strikes a current thesis would
sell, derived from synthetic thesis versions and synthetic chain reads."""

import json
import math
import pathlib
import shutil
import tempfile
import unittest
from datetime import date, datetime, timezone
from statistics import NormalDist

from . import passing_strikes as ps
from .decision_ledger import KIND_NO_SALE, KIND_SALE
from .decision_ledger import summarise as ledger_summary
from .option_payoff import (
    cash_secured_put, covered_call, fit_lognormal, read_thesis, thesis_price,
    years_to_expiry,
)
from .theses import RECORD_TYPE, next_run_block, summarise, work_order_inputs
from .work_order import (
    MAX_BYTES, build_work_order, chain_read_duty, option_quotes_delayed,
    write_next_run,
)
from .feedback_diet import load_read_model
from .next_run_diet import host_bytes

NOW = datetime(2026, 10, 29, 12, 0, tzinfo=timezone.utc)
LEAP = "20290119"
UNDERLYING = 1001
# Bear 60, base 100, bull 150 at the Jan 2029 horizon (a lognormal fit
# with a band error of 3.0%).
SCENARIOS = {"bear": {"p": 0.25, "price": 60.0},
             "base": {"p": 0.5, "price": 100.0},
             "bull": {"p": 0.25, "price": 150.0}}
WRITTEN = "2026-10-21T12:00:00Z"
# (right, strike, thesis value per share): run() sets each premium to the
# thesis payout at that strike (option_payoff.thesis_price, checked against
# quadrature in test_option_payoff) plus the value, so these tests are
# about which strikes pass, not about the payout arithmetic.
CHAIN = (("CALL", 80, -2.5), ("CALL", 100, 2.5), ("CALL", 120, 1.5),
         ("PUT", 80, 3.0), ("PUT", 100, 2.0), ("PUT", 110, -2.5))
FIT = "band fit error 3.0%"


def _iso(value):
    return value.isoformat().replace("+00:00", "Z")


def version(number=1, scenarios=SCENARIOS, *, views=(), symbol="XYZ",
            written=WRITTEN, **over):
    payload = {
        "schema_version": 1, "symbol": symbol, "version": number,
        "version_id": f"thesis:{symbol}:v{number}", "written_at": written,
        "horizon": "2029-01-19", "scenarios": scenarios,
        "operator_views": list(views), "kill_signals": [],
        "upgrade_signals": [],
        "supersedes": f"thesis:{symbol}:v{number - 1}" if number > 1
        else None,
    }
    payload.update(over)
    return {"record_id": f"thesis-version:{symbol}:v{number}",
            "record_type": RECORD_TYPE, "created_at": written,
            "payload": payload, "caused_by": []}


def quote(bid, ask, **extra):
    return {"bid-ask": {"bid": bid, "ask": ask}, **extra}


def premiums(chain, as_of, scenarios=SCENARIOS, written=WRITTEN):
    """(right, strike, premium) rows whose thesis value is the row's."""
    parsed, _label = read_thesis({**scenarios, "version": "v",
                                  "written_at": written,
                                  "horizon": "2029-01-19"})
    price, _problem = thesis_price(
        parsed, expiry=date(2029, 1, 19),
        as_of=datetime.fromisoformat(as_of.replace("Z", "+00:00")))
    return tuple((right, strike, price.payout(right, strike) + value)
                 for right, strike, value in chain)


def run(cycle_id, as_of, *, chain=CHAIN, expiry=LEAP, listed=(LEAP,),
        spot=100.0, symbol="XYZ", underlying=UNDERLYING, base=5000,
        asked=None, extra_listed=(), priced=False, status=None):
    """An accepted input whose own IBKR reads list the name's expiries,
    read one expiry's chain and quote it (midpoints are the premiums:
    ``chain`` rows carry thesis values, or premiums when ``priced``)."""
    if not priced:
        chain = premiums(chain, as_of)
    calls = []
    if listed:
        calls.append({"tool_call_id": f"{cycle_id}-params", "call": {
            "action": "get_option_parameters",
            "arguments": {"underlying_contract_id": underlying}},
            "result": {"expirations": [
                {"id": f"{underlying}@SMART/OPT/SMART/{day}/{symbol}/0",
                 "date": day, "trading_class": symbol} for day in listed]}})
    contracts, quotes = [], []
    for index, (right, strike, premium) in enumerate(chain):
        conid = base + index
        key = "call_contract_id" if right == "CALL" else "put_contract_id"
        contracts.append({"strike": str(strike), key: conid})
        quotes.append({"tool_call_id": f"{cycle_id}-q{index}",
                       "action": "get_price_snapshot",
                       "arguments": {"contract_id": conid},
                       "result": json.dumps(quote(
                           premium - 0.5, premium + 0.5,
                           **{"option-greeks": {"delta": 0.5}},
                           **({"top-status": {"status": status}}
                              if status else {})))})
    # Strikes the chain lists without a quote.
    for index, strike in enumerate(extra_listed):
        contracts.append({"strike": str(strike),
                          "call_contract_id": base + 500 + index})
    arguments = {"expiration_id": f"{underlying}@SMART/OPT/SMART/"
                                  f"{expiry}/{symbol}/1"}
    if asked:
        arguments.update(min_strike=asked[0], max_strike=asked[1])
    calls.append({"tool_call_id": f"{cycle_id}-chain", "action":
                  "get_option_data", "arguments": arguments,
                  "result": {"contracts": contracts}})
    if spot is not None:
        calls.append({"tool_call_id": f"{cycle_id}-{symbol.lower()}-spot",
                      "action": "get_price_snapshot",
                      "arguments": {"contract_id": underlying},
                      "result": json.dumps(quote(spot - 0.05, spot + 0.05))})
    return {"cycle_id": cycle_id, "as_of": as_of,
            "evidence_calls": [*calls, *quotes]}


class ChainReadTests(unittest.TestCase):

    def test_the_lowest_call_and_highest_put_with_positive_value_pass(self):
        blocks = ps.derive([version()], now=NOW, accepted_inputs=[
            run("cycle-a", "2026-10-20T15:00:00Z")])
        block = blocks["XYZ"]
        self.assertEqual(block["line"], (
            "calls pass from 100 at 2029-01-19 (thesis EV +2.50); puts pass "
            "up to 100 (thesis EV +2.00); chain read 2026-10-20; band fit "
            "error 3.0%"))
        self.assertEqual((block["call"]["strike"],
                          block["call"]["thesis_ev_per_share"]), (100.0, 2.5))
        self.assertEqual(block["put"]["strike"], 100.0)
        self.assertEqual(block["chain_read"]["cycle_id"], "cycle-a")
        self.assertEqual(block["chain_read"]["spot"], 100.0)
        # The numbers are the payoff calculator's own thesis values.
        thesis = {**SCENARIOS, "version": "v1", "written_at": WRITTEN,
                  "horizon": "2029-01-19"}
        as_of = datetime(2026, 10, 20, 15, tzinfo=timezone.utc)
        self.assertEqual(covered_call(
            spot=100.0, strike=100.0, premium=block["call"]["premium"],
            expiry=date(2029, 1, 19), as_of=as_of,
            thesis=thesis)["thesis_ev_per_share"], 2.5)
        self.assertEqual(cash_secured_put(
            spot=100.0, strike=100.0, premium=block["put"]["premium"],
            expiry=date(2029, 1, 19), as_of=as_of,
            thesis=thesis)["thesis_ev_per_share"], 2.0)

    def test_the_newest_read_of_the_longest_listed_expiry_is_used(self):
        newer = tuple((right, strike, value + 4) for right, strike, value
                      in CHAIN)
        found = ps.latest_chain_reads([
            run("cycle-old", "2026-10-20T15:00:00Z"),
            run("cycle-new", "2026-10-25T15:00:00Z", chain=newer),
            # Newer, but at a shorter expiry while 2029-01-19 is listed.
            run("cycle-short", "2026-10-27T15:00:00Z", expiry="20270115",
                base=7000),
            # After now: not yet seen.
            run("cycle-future", "2026-10-30T15:00:00Z", base=8000),
        ], ["XYZ"], now=NOW)["XYZ"]
        self.assertEqual(found.expiry, date(2029, 1, 19))
        self.assertEqual(found.read.cycle_id, "cycle-new")
        self.assertEqual(found.last.cycle_id, "cycle-short")
        # A new chain read changes the line on the next pass.
        line = ps.derive([version()], now=NOW, accepted_inputs=[
            run("cycle-old", "2026-10-20T15:00:00Z"),
            run("cycle-new", "2026-10-25T15:00:00Z", chain=newer)])[
            "XYZ"]["line"]
        self.assertTrue(line.startswith(
            "calls pass from 80 at 2029-01-19 (thesis EV +1.50)"), line)
        self.assertTrue(line.endswith(
            f"chain read 2026-10-25; {FIT}"), line)

    def test_no_call_passing_and_no_put_read_are_said(self):
        poor = (("CALL", 80, -7.5), ("CALL", 100, -2.5))
        line = ps.derive([version()], now=NOW, accepted_inputs=[
            run("cycle-a", "2026-10-20T15:00:00Z", chain=poor)])["XYZ"]["line"]
        self.assertEqual(line, (
            "no call passes on the chain read 2026-10-20 (2 call strikes 80 "
            "to 100 at 2029-01-19; best thesis EV -2.50 at 100); no put "
            f"read; {FIT}"))

    def test_without_a_read_at_the_longest_listed_expiry_it_says_since(self):
        line = ps.derive([version()], now=NOW, accepted_inputs=[
            run("cycle-first", "2026-10-01T15:00:00Z", chain=(), listed=()),
            run("cycle-a", "2026-10-20T15:00:00Z", expiry="20270115",
                listed=("20270115", LEAP)),
        ])["XYZ"]["line"]
        self.assertEqual(line, (
            "no chain read since 2026-10-01 at the longest listed expiry "
            "2029-01-19; last read 2026-10-20 at 2027-01-15"))
        self.assertEqual(ps.derive([version()], now=NOW, accepted_inputs=[])[
            "XYZ"]["line"], "no chain read in any accepted run")

    def test_another_name_and_unnamed_quotes_are_not_this_name(self):
        other = run("cycle-b", "2026-10-25T15:00:00Z", symbol="ABC",
                    underlying=2002, base=9000)
        found = ps.latest_chain_reads(
            [run("cycle-a", "2026-10-20T15:00:00Z"), other], ["XYZ", "ABC"],
            now=NOW)
        self.assertEqual(found["XYZ"].read.cycle_id, "cycle-a")
        self.assertEqual(found["ABC"].read.cycle_id, "cycle-b")
        self.assertIsNone(ps.latest_chain_reads(
            [other], ["XYZ"], now=NOW)["XYZ"].read)


class ThesisTests(unittest.TestCase):

    def test_a_new_version_changes_the_line_and_nothing_is_stored(self):
        bullish = {"bear": {"p": 0.2, "price": 80.0},
                   "base": {"p": 0.4, "price": 120.0},
                   "bull": {"p": 0.4, "price": 200.0}}
        reads = [run("cycle-a", "2026-10-20T15:00:00Z")]
        first = ps.derive([version()], now=NOW, accepted_inputs=reads)
        second = ps.derive(
            [version(), version(2, bullish, written="2026-10-28T12:00:00Z")],
            now=NOW, accepted_inputs=reads)
        self.assertEqual(first["XYZ"]["version_id"], "thesis:XYZ:v1")
        self.assertEqual(second["XYZ"]["version_id"], "thesis:XYZ:v2")
        self.assertTrue(second["XYZ"]["line"].startswith(
            "no call passes on the chain read 2026-10-20"),
            second["XYZ"]["line"])
        self.assertIn("puts pass up to 110", second["XYZ"]["line"])

    def test_a_stale_version_derives_nothing(self):
        stale = version(kill_signals=[{"signal": "Revenue below plan",
                                       "by": "2026-10-25"}])
        block = ps.derive([stale], now=NOW, accepted_inputs=[
            run("cycle-a", "2026-10-20T15:00:00Z")])["XYZ"]
        self.assertTrue(block["line"].startswith(
            "not derived: thesis:XYZ:v1 is stale (signal dated 2026-10-25"),
            block["line"])
        self.assertNotIn("call", block)

    def test_a_read_older_than_the_latest_results_is_not_priced(self):
        found = ps.latest_chain_reads(
            [run("cycle-a", "2026-10-20T15:00:00Z")], ["XYZ"], now=NOW)
        block = ps.assess(
            version()["payload"], found["XYZ"],
            last_results=datetime(2026, 10, 21, 21, tzinfo=timezone.utc))
        self.assertIn("read before results 2026-10-21", block["line"])
        self.assertNotIn("call", block)
        self.assertNotIn("put", block)
        self.assertIn("post-results chain", block[ps.NEED]["why"])
        self.assertEqual(block[ps.NEED]["expiry"], "2029-01-19")


class ViewTests(unittest.TestCase):
    WORDS = "expects it to go much higher than 120"

    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp(prefix="passing-"))
        self.addCleanup(shutil.rmtree, self.root)
        (self.root / "OPERATOR_PREFERENCES.md").write_text(
            "## Strikes\n\n- His dated views (inputs to that judgment, not "
            f"rules): XYZ, 2026-10-22: {self.WORDS};\n", encoding="utf-8")
        self.reads = [run("cycle-a", "2026-10-20T15:00:00Z")]

    def derive(self, views):
        return ps.derive([version(views=views)], now=NOW,
                         accepted_inputs=self.reads, profile_root=self.root)[
            "XYZ"]

    def test_an_untreated_view_is_unquantified_and_the_thesis_decides(self):
        block = self.derive([])
        self.assertEqual(block["line"], (
            "calls pass from 100 at 2029-01-19 (thesis EV +2.50); puts pass "
            f"up to 100 (thesis EV +2.00); chain read 2026-10-20; {FIT}; his "
            "2026-10-22 view unquantified: not treated in the thesis"))
        self.assertEqual(block["view"]["quantified"], False)

    def test_a_treated_view_with_a_level_must_pass_too(self):
        block = self.derive([{"words": self.WORDS, "at": "2026-10-22",
                              "how_treated": "disagree on the odds; the "
                                             "bull case already covers it"}])
        # Above 120 the conditioned lognormal pays far more above every
        # call strike: every call loses under his view.
        self.assertIsNone(block["call"])
        self.assertTrue(block["line"].startswith(
            "no call passes on the chain read 2026-10-20 (3 call strikes 80 "
            "to 120 at 2029-01-19; best thesis EV +1.50, under his "
            "2026-10-22 view -"), block["line"])
        self.assertTrue(block["line"].endswith(
            f"{FIT}; his 2026-10-22 view read as above 120 at expiry"),
            block["line"])
        # A put struck below his level pays nothing under his view: its
        # value there is its whole premium.
        self.assertEqual((block["put"]["strike"],
                          block["put"]["thesis_ev_per_share"],
                          block["put"]["view_ev_per_share"]),
                         (100.0, 2.0, block["put"]["premium"]))

    def test_a_treated_view_without_a_level_is_unquantified(self):
        (self.root / "OPERATOR_PREFERENCES.md").write_text(
            "- His dated views: XYZ, 2026-10-22: no view yet;\n",
            encoding="utf-8")
        block = self.derive([{"words": "no view yet", "at": "2026-10-22",
                              "how_treated": "nothing to weigh"}])
        self.assertTrue(block["line"].endswith(
            "his 2026-10-22 view unquantified: his words name no level"),
            block["line"])


class PublishTests(unittest.TestCase):

    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp(prefix="passing-order-"))
        self.addCleanup(shutil.rmtree, self.root)

    def blocks(self):
        return ps.derive([version()], now=NOW, accepted_inputs=[
            run("cycle-a", "2026-10-20T15:00:00Z")])

    def test_feedback_and_next_run_theses_rows_carry_the_line(self):
        blocks = self.blocks()
        records = [version()]
        feedback = summarise(records, now=NOW, profile_root=self.root,
                             passing=blocks)
        row = feedback["versions"][0]
        self.assertEqual(row["passing_strikes"]["line"], blocks["XYZ"]["line"])
        block = next_run_block(work_order_inputs(
            records, now=NOW, passing=ps.feedback_blocks(feedback)),
            held=["XYZ"])
        self.assertEqual(block["versions"][0]["passing_strikes"],
                         blocks["XYZ"]["line"])

    def test_staged_and_do_not_sell_cards_show_the_line(self):
        blocks = self.blocks()
        line = f"thesis:XYZ:v1: {blocks['XYZ']['line']}"
        rows = ps.annotate_ledger([
            {"card_id": "card:sale", "symbol": "XYZ", "kind": KIND_SALE,
             "verdict": "rejected", "verdict_at": "2026-10-28T10:00:00Z"},
            {"card_id": "card:none", "symbol": "XYZ", "kind": KIND_NO_SALE},
            {"card_id": "card:other", "symbol": "ABC", "kind": KIND_SALE},
        ], blocks)
        self.assertEqual([row.get("passing_strikes") for row in rows],
                         [line, line, None])
        last = ledger_summary(rows, now=NOW)["last_verdicts"][0]
        self.assertEqual(last["passing_strikes"], line)
        summary = {"cards": [{"card_id": "card:sale"}, {"card_id": "card:none"},
                             {"card_id": "card:other"}],
                   "open_instructions": [{"card_id": "card:sale",
                                          "instruction_id": "7"}],
                   "not_shown": 0}
        ps.annotate_cards(summary, rows, blocks)
        self.assertEqual([card.get("passing_strikes")
                          for card in summary["cards"]], [line, line, None])
        self.assertEqual(summary["open_instructions"][0]["passing_strikes"],
                         line)
        # The FEEDBACK section budget still holds: cards drop from the end.
        ps.annotate_cards(summary, rows, blocks, max_bytes=len(json.dumps(
            summary, indent=2)) - 1)
        self.assertEqual(len(summary["cards"]), 2)
        self.assertEqual(summary["not_shown"], 1)

    def test_next_run_takes_the_line_from_feedback(self):
        blocks = self.blocks()
        line = f"thesis:XYZ:v1: {blocks['XYZ']['line']}"
        inputs = self.root / "host_input"
        inputs.mkdir()
        card = {"card_id": "card:sale", "needs_action": True,
                "passing_strikes": line}
        path = write_next_run(inputs, now=NOW, records=[version()], feedback={
            "theses": summarise([version()], now=NOW, profile_root=self.root,
                                passing=blocks),
            "decision_cards": {"cards": [card], "open_instructions": [{
                "instruction_id": "7", "symbol": "XYZ", "state": "staged",
                "card_id": "card:sale", "passing_strikes": line}]}})
        order = load_read_model(path)
        self.assertEqual(order["theses"]["versions"][0]["passing_strikes"],
                         blocks["XYZ"]["line"])
        self.assertEqual(order["open_cards"][0]["passing_strikes"], line)
        self.assertEqual(order["open_instructions"][0]["passing_strikes"],
                         line)
        # The host's file says the same line once, in theses.versions
        # (runtime/next_run_diet.py).
        host = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(host["theses"]["versions"][0]["passing_strikes"],
                         blocks["XYZ"]["line"])
        for key in ("open_cards", "open_instructions"):
            self.assertEqual(host[key][0]["passing_strikes"],
                             "thesis:XYZ:v1: as in theses.versions")


# A read DQ4 might ask for (the duty tests use it as given).
CALL_GRID = [100.0, 112.5, 125.0, 137.5, 150.0]
PUT_GRID = [60.0, 70.0, 80.0, 90.0, 100.0]
# Under SCENARIOS the asked calls run from about 96 (the fitted median) to
# about 174 (its 95% quantile), the puts from about 53 (its 5% quantile) to
# 100: the sign change brackets within a grid step on both sides here.
SPANNING = (("CALL", 100, -2.5), ("CALL", 112.5, 1.5), ("CALL", 180, 0.5),
            ("PUT", 60, 3.0), ("PUT", 70, 1.5), ("PUT", 80, -0.5))
AFTER = "2026-10-22T15:00:00Z"


class ReadNeededTests(unittest.TestCase):

    def need(self, *reads):
        return ps.derive([version()], now=NOW, accepted_inputs=list(reads))[
            "XYZ"].get(ps.NEED)

    def test_no_read_since_the_thesis_asks_for_one_from_its_fit(self):
        need = self.need(run("cycle-a", "2026-10-20T15:00:00Z"))
        self.assertEqual((need["why"], need["expiry"]), (
            "no chain read since the thesis (2026-10-21)", "2029-01-19"))
        # The far ends are the fitted lognormal's 95% and 5% quantiles at
        # the expiry, seen from the read: past the bull and bear prices.
        fit = fit_lognormal(read_thesis(SCENARIOS)[0])
        as_of = datetime(2026, 10, 20, 15, tzinfo=timezone.utc)
        written = datetime(2026, 10, 21, 12, tzinfo=timezone.utc)
        spread = fit.log_sd * (years_to_expiry(date(2029, 1, 19), as_of)
                               / years_to_expiry(date(2029, 1, 19),
                                                 written)) ** 0.5
        median = fit.mean * math.exp(-spread ** 2 / 2)
        top = median * math.exp(spread * NormalDist().inv_cdf(0.95))
        bottom = median * math.exp(-spread * NormalDist().inv_cdf(0.95))
        self.assertAlmostEqual(need["calls"][-1], top, places=1)
        self.assertAlmostEqual(need["puts"][0], bottom, places=1)
        self.assertGreater(need["calls"][-1], 150.0)
        self.assertLess(need["puts"][0], 60.0)
        self.assertEqual(need["span"], [need["puts"][0], need["calls"][-1]])
        # Calls start at the lower of the median and the stock price, puts
        # end at the higher; each side in quarters.
        self.assertAlmostEqual(need["calls"][0], median, places=1)
        self.assertEqual(need["puts"][-1], 100.0)
        self.assertEqual(len(need["calls"]), 5)
        lower = self.need(run("cycle-a", "2026-10-20T15:00:00Z", spot=90.0))
        self.assertEqual((lower["calls"][0], lower["puts"][-1]),
                         (90.0, round(median, 2)))
        self.assertEqual(self.need()["expiry"], None)

    def test_a_read_since_the_thesis_that_brackets_the_change_settles(self):
        block = ps.derive([version()], now=NOW, accepted_inputs=[
            run("cycle-b", AFTER, chain=SPANNING)])["XYZ"]
        self.assertNotIn(ps.NEED, block)
        self.assertTrue(block["line"].startswith(
            "calls pass from 112.5 at 2029-01-19 (thesis EV +1.50); puts "
            "pass up to 70 (thesis EV +1.50)"), block["line"])

    def test_strikes_that_leave_the_change_open_ask_again(self):
        narrow = (("CALL", 80, -7.5), ("CALL", 90, -6.0))
        self.assertEqual(self.need(run(
            "cycle-b", AFTER, chain=narrow, asked=(80, 90)))["why"],
            "no call passes within the strikes read (80 to 90); no put read")
        # Asked only up to the bull price: the fitted 95% quantile lies
        # beyond it, so the calls are not settled yet.
        self.assertEqual(self.need(run(
            "cycle-b", AFTER, chain=narrow, asked=(50, 150)))["why"],
            "no call passes within the strikes read (80 to 90); no put read")
        # The run asked past the high quantile and the chain lists nothing
        # above 90: nothing passes there is the answer for calls.
        self.assertEqual(self.need(run(
            "cycle-b", AFTER, chain=narrow, asked=(50, 180)))["why"],
            "no put read")
        # A pass far from the last failing strike, with listed strikes
        # between them, is not yet where the value turns positive.
        wide = (("CALL", 80, -2.5), ("CALL", 150, 1.0), *SPANNING[3:])
        self.assertEqual(self.need(run(
            "cycle-b", AFTER, chain=wide, extra_listed=(100, 125)))["why"],
            "the calls read (80 to 150) do not bracket where the thesis "
            "value turns positive")



class ListedChainTests(unittest.TestCase):
    """2026-10-29, cycle-20261029T190657Z-qzxxchain3: the chain listed
    strikes only through 800 although the duty asked to 1180.77, three call
    targets mapped to that 800 call and every option quote was DELAYED."""

    def block(self, *reads, now=NOW):
        return ps.derive([version()], now=now,
                         accepted_inputs=list(reads))["XYZ"]

    def test_delayed_quotes_value_the_line_and_say_so(self):
        block = self.block(run("cycle-b", AFTER, status="DELAYED"))
        self.assertIn("; option quotes delayed (not for staging); ",
                      block["line"])
        self.assertEqual(block["chain_read"]["quote_status"], ["DELAYED"])
        self.assertEqual(block["call"]["thesis_ev_per_share"], 2.5)
        live = self.block(run("cycle-b", AFTER, status="REALTIME"))
        self.assertNotIn("delayed", live["line"])

    def test_a_chain_that_ends_short_settles_at_its_last_strike(self):
        # Asked from 50 to 180 (past the fitted quantiles near 53 and 174):
        # the chain lists 80 to 120 only, every one quoted.
        block = self.block(run("cycle-b", AFTER, asked=(50, 180)))
        self.assertEqual(block["line"], (
            "calls pass from 100 at 2029-01-19 (thesis EV +2.50); highest "
            "listed strike 120; puts pass up to 100 (thesis EV +2.00); "
            "lowest listed strike 80; chain read 2026-10-22; band fit error "
            "3.0%"))
        self.assertNotIn(ps.NEED, block)
        losing = self.block(run(
            "cycle-b", AFTER, chain=(("CALL", 80, -7.5), ("CALL", 90, -6.0)),
            asked=(50, 180)))
        self.assertTrue(losing["line"].startswith(
            "no call passes on the chain read 2026-10-22 (2 call strikes 80 "
            "to 90 at 2029-01-19; best thesis EV -6.00 at 90); highest "
            "listed strike 90; no put read"), losing["line"])
        self.assertEqual(losing[ps.NEED]["why"], "no put read")
        # Without an explicit bound the read proves nothing about the rest
        # of the chain: no end is named.
        self.assertNotIn("listed strike",
                         self.block(run("cycle-b", AFTER))["line"])

    def test_targets_map_to_listed_strikes_each_once(self):
        chain = (("CALL", 80, -7.5), ("CALL", 100, -2.5), ("PUT", 60, 3.0),
                 ("PUT", 70, 1.5), ("PUT", 80, -0.5))
        need = self.block(run("cycle-b", AFTER, chain=chain, asked=(50, 180),
                              extra_listed=(120, 140)))[ps.NEED]
        self.assertEqual(need["why"], "no call passes within the strikes "
                                      "read (80 to 100)")
        self.assertEqual(need["calls"], [100.0, 120.0, 140.0])
        self.assertEqual(need["puts"], [60.0, 80.0, 100.0])
        self.assertEqual(need["span"][1], max(need["span"]))
        # The chain lists nothing past 140 or below 60 although the run
        # asked from 50 to 180: the targets beyond are read at the ends,
        # and the block says so.
        self.assertEqual(need["clamped"], (
            "at 2029-01-19 (chain read 2026-10-22): call targets above 140 "
            "read at 140, the highest strike listed; put targets below 60 "
            "read at 60, the lowest strike listed"))
        # Asked no further than the strikes it read: nothing is known past
        # them, so nothing is clamped.
        narrow = self.block(run("cycle-b", AFTER, chain=chain,
                                asked=(60, 100)))[ps.NEED]
        self.assertNotIn("clamped", narrow)



class ChainReadDutyTests(unittest.TestCase):
    SESSION = datetime(2026, 10, 29, 14, 0, tzinfo=timezone.utc)
    EVENING = datetime(2026, 10, 29, 22, 0, tzinfo=timezone.utc)
    CLAMPED = None

    def theses(self):
        need = {"why": "no chain read since the thesis (2026-10-21)",
                "expiry": "2029-01-19", "span": [60.0, 150.0],
                "calls": CALL_GRID, "puts": PUT_GRID,
                **({"clamped": self.CLAMPED} if self.CLAMPED else {})}
        names = ("AAA", "BBB", "CCC", "DDD", "EEE")
        return {
            "versions": [{"symbol": name, "stale": name == "EEE"}
                         for name in names],
            "passing": {name: {"line": "x", **({} if name == "DDD"
                                               else {ps.NEED: need})}
                        for name in names},
        }

    def duty(self, now, **over):
        args = {"held": set(), "premium_hints": [
            {"type": "covered_call_capacity", "underlying": "BBB"},
            {"type": "covered_call_capacity", "underlying": "AAA"},
            {"type": "covered_call_capacity", "underlying": "EEE"},
            {"type": "covered_call_capacity", "underlying": "DDD"}],
            "risk_flags": [
            {"type": "short_put_deep_itm", "underlying": "BBB"},
            {"type": "concentration", "underlying": "AAA"}]}
        args.update(over)
        return chain_read_duty(self.theses(), now_utc=now, **args)

    def test_delayed_quotes_make_the_read_due_twenty_minutes_in(self):
        """2026-10-30, qzxxchain4: read at 09:37 New York, the delayed
        option quotes showed the pre-open state."""
        early = datetime(2026, 10, 29, 13, 37, tzinfo=timezone.utc)
        later = datetime(2026, 10, 29, 13, 50, tzinfo=timezone.utc)
        wait = self.duty(early, option_quotes_delayed=True)
        self.assertEqual((wait["status"], wait["due_at"]),
                         ("upcoming", "2026-10-29T09:50:00-04:00"))
        self.assertIn("; from 09:50 New York: option quotes are delayed, so "
                      "an earlier read shows the pre-open state",
                      wait["label"])
        self.assertEqual(self.duty(later, option_quotes_delayed=True)[
            "status"], "due_now")
        live = self.duty(early)
        self.assertEqual((live["status"], live["due_at"]),
                         ("due_now", "2026-10-29T09:30:00-04:00"))

    def test_option_quotes_are_delayed_until_one_reads_realtime(self):
        def read(status, *, quoted=9000001):
            chain = {"tool_call_id": "chain", "tool": "IBKR", "call": {
                "action": "get_option_data", "arguments": {}},
                "result": {"contracts": [{"strike": "100",
                                          "call_contract_id": 9000001,
                                          "put_contract_id": 9000002}]}}
            quote = {"tool_call_id": "quote", "tool": "IBKR", "call": {
                "action": "get_price_snapshot",
                "arguments": {"contract_id": quoted}},
                "result": {"text": json.dumps(
                    {"top-status": {"status": status}})}}
            return {"research": [{"tool_calls": [chain, quote]}]}

        self.assertTrue(option_quotes_delayed([read("DELAYED")]))
        # A newer run that quoted only its stock says nothing of options.
        self.assertTrue(option_quotes_delayed(
            [read("DELAYED"), read("REALTIME", quoted=272093)]))
        self.assertFalse(option_quotes_delayed(
            [read("DELAYED"), read("REALTIME")]))
        self.assertFalse(option_quotes_delayed([]))

    def test_a_clamped_target_is_said_on_the_label(self):
        self.CLAMPED = ("at 2029-01-19 (chain read 2026-10-22): call targets "
                        "above 140 read at 140, the highest strike listed")
        duty = self.duty(self.SESSION)
        self.assertTrue(duty["label"].endswith(f". Clamped: {self.CLAMPED}"))

    def test_one_name_largest_exposure_first_in_the_us_session(self):
        duty = self.duty(self.SESSION)
        self.assertEqual((duty["id"], duty["symbol"], duty["status"]),
                         ("chain_read", "AAA", "due_now"))
        self.assertEqual(duty["calls"], "100, 112.5, 125, 137.5, 150")
        self.assertEqual(duty["puts"], "60, 70, 80, 90, 100")
        self.assertIn("At 2029-01-19, get_option_data from 60 to 150",
                      duty["label"])
        self.assertIn("capture_origin direct_connector_response",
                      duty["label"])
        self.assertIn("each strike once", duty["label"])
        # The DQ scanner is operator tooling (ops/); checked where installed.
        try:
            from ops.decision_quality import COUNT_WORDS, PER_RUN_CAP
        except ImportError:
            pass
        else:
            self.assertIsNone(COUNT_WORDS.search(PER_RUN_CAP.sub(
                "", duty["label"])), duty["label"])
        # Without the concentration flag the most flagged name comes next;
        # an unexposed, settled or stale name never.
        self.assertEqual(self.duty(self.SESSION, risk_flags=[
            {"type": "short_put_deep_itm", "underlying": "BBB"}])["symbol"],
            "BBB")
        self.assertIsNone(self.duty(self.SESSION, premium_hints=[
            {"type": "covered_call_capacity", "underlying": name}
            for name in ("DDD", "EEE")], risk_flags=[]))
        self.assertEqual(self.duty(self.SESSION, premium_hints=[],
                                   risk_flags=[], held={"CCC"})["symbol"],
                         "CCC")

    def test_outside_the_session_it_waits_for_the_next_one(self):
        duty = self.duty(self.EVENING)
        self.assertEqual((duty["status"], duty["due_at"]),
                         ("upcoming", "2026-10-30T09:30:00-04:00"))
        self.assertTrue(duty["label"].endswith("; in the next US session"))

    def test_next_run_lists_the_duty_and_its_candidate_within_budget(self):
        blocks = ps.derive([version()], now=NOW, accepted_inputs=[
            run("cycle-a", "2026-10-20T15:00:00Z")])
        order = build_work_order(
            now=self.SESSION,
            book_feed={"book_feed": {
                "status": "ok", "statement_date": "2026-10-28",
                "reason": None, "checked_at": "2026-10-29T05:30:00Z"},
                "premium_hints": [{"type": "covered_call_capacity",
                                   "underlying": "XYZ"}]},
            theses=work_order_inputs([version()], now=self.SESSION,
                                     passing=blocks))
        duty = next(d for d in order["duties"] if d["id"] == "chain_read")
        self.assertEqual((duty["symbol"], duty["status"]), ("XYZ", "due_now"))
        self.assertIn({"kind": "duty", "id": "chain_read",
                       "reason": f"Due now: {duty['label']}."},
                      order["candidates"])
        self.assertLessEqual(host_bytes(order), MAX_BYTES)


if __name__ == "__main__":
    unittest.main()
