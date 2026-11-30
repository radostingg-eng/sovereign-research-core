"""Assignments and exercises the broker statement settles (#416,
2026-10-30): the host stops reconciling them from the trade feed. Synthetic
Flex statements only: every symbol, strike, quantity and price is
invented."""

import json
import re
import unittest
from datetime import date, datetime, timezone

import pytest
# Operator tooling (ops/) is not part of the shared core; these tests run where it is installed.
fd = pytest.importorskip("ops.flex_daily")
from runtime.book_events import (
    EVENT_KIND, FEED_KIND, SETTLED_LOOKBACK_DAYS, event_payload, feed_payload,
    settled_events,
)
from runtime.next_run_diet import NEVER_SHED, host_file
from runtime.opportunity_ledger import with_broker_settled
from runtime.test_flex_daily import ACCOUNT, eae, element, statement
from runtime.work_order import build_work_order

# A put assigned on 2026-10-27: 3 contracts of the 2027-01-15 47.5 put, the
# 300 shares bought at 47.5 under the same order and time.
ASSIGNED = {**eae("Assignment", "QRX", day="20261027"), "quantity": "3",
            "strike": "47.5", "expiry": "20270115",
            "symbol": "QRX   270115P00047500",
            "description": "QRX 15JAN27 47.5 P"}
SHARES = {"accountId": ACCOUNT, "assetCategory": "STK", "symbol": "QRX",
          "underlyingSymbol": "QRX", "conid": "4242", "quantity": "300",
          "transactionType": "Buy", "date": "20261027", "tradePrice": "47.5",
          "description": "QRX"}
PRIVATE = ("47.5", "47,5", "300", "270115", "2027-01-15", ACCOUNT, "4242")


def journal(statement_bytes, day, *, feed_day="2026-10-29"):
    """The journal records ops.flex_daily and runtime.book_events would
    write for one statement."""
    events, _unresolved = fd.derive_book_events(statement_bytes, day)
    records = [{"record_type": EVENT_KIND, "payload": event_payload(
        day.isoformat(), row["event_type"], row["underlying"])}
        for row in events]
    records.append({"record_type": FEED_KIND, "payload": feed_payload(
        "ok", feed_day, None, datetime(2026, 10, 30, 5, 30,
                                       tzinfo=timezone.utc))})
    return records


def ledger_item(instrument, state="watch"):
    return {"opportunity_id": f"opportunity-{instrument}-assignment-repair",
            "state": state, "identity": {"instrument": instrument},
            "research_state": {"missing_information": [{
                "id": "reconcile", "question": "Which put closed?",
                "status": "open"}]}}


class SettledTests(unittest.TestCase):

    def test_a_put_assignment_settles_with_name_event_and_date_only(self):
        payload = statement(to_date="20261027",
                            eae_rows=[ASSIGNED, SHARES])
        records = journal(payload, date(2026, 10, 27))
        self.assertEqual(settled_events(records), [{
            "underlying": "QRX", "event_type": "assignment",
            "statement_date": "2026-10-27"}])
        order = build_work_order(
            now=datetime(2026, 10, 30, 6, 0, tzinfo=timezone.utc),
            book_feed={"book_feed": {"status": "ok",
                                     "statement_date": "2026-10-29",
                                     "reason": None},
                       "settled_events": settled_events(records)})
        [line] = order["settled_by_broker"]
        self.assertTrue(line.startswith(
            "QRX assignment 2026-10-27: settled from the broker statement; "
            "resolve a watch item"), line)
        ledger = with_broker_settled(
            {"items": [ledger_item("qrx"), ledger_item("abc"),
                       ledger_item("qrx", state="rejected")],
             "what_this_means": "Ledger."},
            settled_events(records))
        self.assertEqual([item.get("broker_settled") for item in
                          ledger["items"]],
                         [["QRX assignment 2026-10-27: settled from the "
                           "broker statement"], None, None])
        self.assertIn("broker_settled:", ledger["what_this_means"])
        # The host's file keeps it, and nothing private is in either text.
        self.assertIn("settled_by_broker", NEVER_SHED)
        host = host_file(order)
        self.assertEqual(host["settled_by_broker"], [line])
        for text in (json.dumps(host["settled_by_broker"]),
                     json.dumps(ledger)):
            for private in PRIVATE:
                self.assertNotIn(private, text)
            # No digit but the event's date.
            self.assertIsNone(re.search(
                r"\d", re.sub(r"\d{4}-\d{2}-\d{2}", "", text)), text)

    def test_an_unmatched_trade_settles_nothing(self):
        # A stock purchase with no OptionEAE row: the trade feed's kind of
        # evidence, which names no option event.
        trade = element("Trade", {**SHARES, "buySell": "BUY",
                                  "levelOfDetail": "EXECUTION"})
        payload = statement(to_date="20261027").replace(
            b"<Trades>", b"<Trades>" + trade.encode())
        records = journal(payload, date(2026, 10, 27))
        self.assertEqual(settled_events(records), [])
        self.assertEqual(with_broker_settled(
            {"items": [ledger_item("qrx")]}, []),
            {"items": [ledger_item("qrx")]})
        order = build_work_order(
            now=datetime(2026, 10, 30, 6, 0, tzinfo=timezone.utc),
            book_feed={"book_feed": {"status": "ok",
                                     "statement_date": "2026-10-29",
                                     "reason": None},
                       "settled_events": settled_events(records)})
        self.assertEqual(order["settled_by_broker"], [])

    def test_only_recent_assignments_and_exercises_settle(self):
        old = date(2026, 10, 29).toordinal() - SETTLED_LOOKBACK_DAYS
        records = [
            {"record_type": EVENT_KIND, "payload": event_payload(
                "2026-10-28", "exercise", "ABC")},
            {"record_type": EVENT_KIND, "payload": event_payload(
                "2026-10-28", "expiry_worthless", "DEF")},
            {"record_type": EVENT_KIND, "payload": event_payload(
                date.fromordinal(old).isoformat(), "assignment", "GHI")},
            {"record_type": FEED_KIND, "payload": feed_payload(
                "ok", "2026-10-29", None,
                datetime(2026, 10, 30, 5, 30, tzinfo=timezone.utc))}]
        self.assertEqual(settled_events(records), [{
            "underlying": "ABC", "event_type": "exercise",
            "statement_date": "2026-10-28"}])
        self.assertEqual(settled_events(records[:3]), [])


if __name__ == "__main__":
    unittest.main()
