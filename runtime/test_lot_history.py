"""Pre-migration lot history (ops/import_lot_history.py), the combined lot
ages and the Czech 3-year words (ops/lot_ages.py), and their readers: the
private report and digest and the loss miner; NEXT_RUN carries none. Synthetic
data only: every symbol, quantity, price and date below is invented."""

import csv
import io
import json
import os
import re
import sqlite3
import stat
import tempfile
import unittest
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
# Operator tooling (ops/) is not part of the shared core; these tests run where it is installed.
ilh = pytest.importorskip("ops.import_lot_history")
la = pytest.importorskip("ops.lot_ages")
lrm = pytest.importorskip("ops.loss_rule_miner")
od = pytest.importorskip("ops.operator_digest")
from runtime.book_events import FEED_KIND, feed_payload
from runtime.test_call_coverage import FIXTURE_NOW
from runtime.test_put_cash_coverage_cutover import STATEMENT
from runtime.work_order import build_work_order

HEADER = [
    "Id", "Symbol", "Name", "Display Symbol", "Exchange", "Portfolio",
    "Currency", "Shares Owned", "Cost Per Share", "Commission",
    "Transaction Date", "Transaction Time", "Purchase Exchange Rate",
    "Purchase Exchange Currencies", "Type", "Accounting",
    "Accounting Execution Ids", "Notes", "OutgoingCashLink        ",
]
SNAP = "20261027"
START = "20231101"
PARAMS = la.LotAgeParams(3, 31, 1.0, 0.01)


def tx(row_id, symbol, portfolio, kind, shares, price, day, *,
       currency="USD", accounting="", ids="", commission="0",
       offset="+0100"):
    return {"Id": str(row_id), "Symbol": symbol, "Portfolio": portfolio,
            "Currency": currency, "Shares Owned": str(shares),
            "Cost Per Share": str(price), "Commission": commission,
            "Transaction Date": f"{day} GMT{offset}",
            "Transaction Time": "12:00:00", "Type": kind,
            "Accounting": accounting, "Accounting Execution Ids": ids}


def header(row_id, symbol, portfolio, currency="USD"):
    return {"Id": str(row_id), "Symbol": symbol, "Portfolio": portfolio,
            "Currency": currency}


def export_rows():
    return [
        header(1, "QQA", "Portfolio"),
        tx(2, "QQA", "Portfolio", "Buy", 10, 100, "2015-01-10",
           commission="2"),
        tx(3, "QQA", "Portfolio", "Buy", 10, 120, "2019-06-01",
           offset="+0200"),
        tx(4, "QQA", "Portfolio", "Split", 2, 1, "2020-08-31"),
        tx(5, "QQA", "Portfolio", "Dividend Reinvest", 0.5, 70,
           "2021-03-01"),
        tx(6, "QQA", "Portfolio", "Sell", 15, 80, "2021-06-01",
           accounting="FIFO"),
        tx(7, "QQA", "Portfolio", "Buy", 0.00000000001, 90, "2022-01-01"),
        {"Id": "        "},
        header(8, "ZZB.DE", "Portfolio", "EUR"),
        tx(9, "ZZB.DE", "Portfolio", "Buy", 50, 40, "2022-02-01",
           currency="EUR"),
        tx(10, "ZZB.DE", "Portfolio", "Buy", 30, 50, "2023-01-10",
           currency="EUR"),
        tx(11, "ZZB.DE", "Portfolio", "Sell", 20, 45, "2023-03-01",
           currency="EUR", accounting="LIFO"),
        {},
        header(12, "LOSR", "Sold"),
        tx(13, "LOSR", "Sold", "Buy", 100, 10, "2016-05-05"),
        tx(14, "LOSR", "Sold", "Sell All", 0, 4, "2018-01-01",
           accounting="FIFO", commission="1"),
        header(15, "BNKR", "Bankrupt"),
        tx(16, "BNKR", "Bankrupt", "Buy", 200, 5, "2017-01-01"),
        tx(17, "BNKR", "Bankrupt", "Split", 1, 10, "2019-01-01"),
        header(18, "USD=CASH", "Cash"),
        tx(19, "USD=CASH", "Cash", "Buy", 1000, 1, "2019-01-01"),
        header(20, "USD=CASH", "Options"),
        tx(21, "USD=CASH", "Options", "Sell", 1000, 1, "2022-02-01"),
        tx(22, "USD=CASH", "Options", "Sell", 500, 1, "2022-08-01"),
    ]


def write_csv(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=HEADER)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, "") for key in HEADER})
        handle.write(",,,\n")


def parse(rows=None, known=("QQA", "ZZB", "LOSR")):
    parsed = ilh.parse_rows(rows or export_rows(), known=known)
    counts = Counter(parsed.counts)
    return parsed, ilh.build_lots(parsed.transactions, counts), counts


class ParsingTests(unittest.TestCase):
    def test_rows_dates_cash_and_symbols(self):
        parsed, _tables, counts = parse()
        self.assertEqual((counts["blank_rows"], counts["holding_rows"],
                          counts["transaction_rows"]), (2, 6, 16))
        first = parsed.transactions[0]
        self.assertEqual((first["trade_date"], first["utc_offset"],
                          first["source"], first["date_quality"]),
                         ("20150110", "+0100", "portfolio_app_export",
                          "approximate"))
        status = Counter(r["status"] for r in parsed.transactions)
        self.assertEqual((status["skipped:cash"],
                          status["skipped:bad_quantity"]), (3, 1))
        self.assertEqual((counts["options_portfolio_cash_rows"],
                          counts["options_portfolio_cash_holding_rows"]),
                         (2, 1))
        mapped = {r["symbol"]: (r["underlying"], r["matched"])
                  for r in parsed.transactions if r["kind"] == "stock"}
        self.assertEqual(mapped["ZZB.DE"], ("ZZB", 1))
        self.assertEqual(mapped["BNKR"], ("BNKR", 0))
        self.assertEqual(ilh.map_symbol("QJZ-B", {"QJZ B"}), ("QJZ B", True))
        self.assertEqual(ilh.map_symbol("OLD", {"NEW"}, {"OLD": "NEW"}),
                         ("NEW", True))
        self.assertEqual(ilh.symbol_kind("AAPL240119C00150000"), "option")
        self.assertIsNone(ilh.parse_date("2019-02-30 GMT+0100"))

    def test_splits_reinvestment_fifo_lifo_and_episodes(self):
        _parsed, tables, counts = parse()
        lots = {row["lot_id"]: row for row in tables["manual_lots"]}
        # 2:1 split doubles both buys; the FIFO sale takes 15 of the first.
        self.assertEqual((lots["2"]["remaining"], lots["3"]["remaining"],
                          lots["5"]["remaining"]), (5.0, 20.0, 0.5))
        self.assertAlmostEqual(lots["2"]["cost_per_share"], 1002 / 20)
        self.assertEqual(lots["5"]["origin"], "dividend_reinvest")
        # LIFO takes the newer ZZB lot.
        self.assertEqual((lots["9"]["remaining"], lots["10"]["remaining"]),
                         (50.0, 10.0))
        # A 1-for-10 reverse split.
        self.assertEqual(lots["16"]["remaining"], 20.0)
        episodes = {row["symbol"]: row
                    for row in tables["manual_stock_episodes"]}
        self.assertEqual((episodes["LOSR"]["kind"], episodes["LOSR"]["outcome"]),
                         ("sold", "loss"))
        self.assertAlmostEqual(episodes["LOSR"]["realized"], -601.0)
        self.assertEqual(episodes["BNKR"]["kind"], "written_off")
        self.assertAlmostEqual(episodes["BNKR"]["realized"], -1000.0)
        self.assertEqual(episodes["QQA"]["kind"], "open")
        self.assertEqual((counts["splits_applied"],
                          counts["sells_over_position"]), (2, 0))

    def test_named_lots_and_an_oversell(self):
        rows = [header(1, "QQA", "Portfolio"),
                tx(2, "QQA", "Portfolio", "Buy", 10, 1, "2015-01-01"),
                tx(3, "QQA", "Portfolio", "Buy", 10, 1, "2016-01-01"),
                tx(4, "QQA", "Portfolio", "Sell", 5, 1, "2017-01-01",
                   accounting="Specific", ids="3"),
                tx(5, "QQA", "Portfolio", "Sell", 40, 1, "2018-01-01")]
        _parsed, tables, counts = parse(rows)
        disposals = [(d["lot_id"], d["qty"]) for d in
                     tables["manual_disposals"]]
        self.assertEqual(disposals, [("3", 5.0), ("2", 10.0), ("3", 5.0)])
        self.assertEqual(counts["sells_over_position"], 1)


def write_book(root, snapshots, lots, meta):
    root.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(root / "book.sqlite")
    columns = {"position_snapshots": ("account", "conid", "symbol",
                                      "underlying", "asset_category",
                                      "report_date", "position",
                                      "mark_price", "fx", "currency"),
               "position_lots": ("account", "conid", "symbol", "underlying",
                                 "asset_category", "report_date", "position",
                                 "open_date", "cost_basis_money"),
               "stock_lots": ("symbol", "remaining")}
    for name, rows in (("position_snapshots", snapshots),
                       ("position_lots", lots), ("stock_lots", [])):
        connection.execute(f"CREATE TABLE {name} ({', '.join(columns[name])})")
        connection.executemany(
            f"INSERT INTO {name} VALUES ({', '.join('?' for _ in columns[name])})",
            [tuple(row.get(c) for c in columns[name]) for row in rows])
    connection.execute("CREATE TABLE meta (key, value)")
    connection.executemany("INSERT INTO meta VALUES (?, ?)", meta.items())
    connection.commit()
    connection.close()


CONIDS = {"AAA": "11", "BBB": "12", "CCC": "13", "DDD": "14", "EEE": "15",
          "FFF": "16", "GGG": "17", "QQA": "18", "ZZB": "19",
          "HHH": "20"}


def held(symbol, shares, mark=50.0):
    return {"account": "acct", "conid": CONIDS[symbol], "symbol": symbol,
            "underlying": symbol, "asset_category": "STK",
            "report_date": SNAP, "position": float(shares),
            "mark_price": mark, "fx": 1.0, "currency": "USD"}


def flex_lot(symbol, shares, opened, cost=1000.0):
    return {"account": "acct", "conid": CONIDS[symbol], "symbol": symbol,
            "underlying": symbol, "asset_category": "STK",
            "report_date": SNAP, "position": float(shares),
            "open_date": opened, "cost_basis_money": cost}


def export_lot(symbol, remaining, opened, lot_id):
    return {"lot_id": lot_id, "underlying": symbol, "remaining": remaining,
            "open_date": opened, "cost_per_share": 10.0,
            "portfolio": "Portfolio", "currency": "USD"}


def book_tables():
    snapshots = [held("AAA", 150), held("BBB", 100), held("CCC", 100),
                 held("DDD", 100), held("EEE", 100), held("FFF", 100),
                 held("GGG", 100), held("HHH", 100)]
    lots = [flex_lot("AAA", 50, "20250110"), flex_lot("AAA", 100, "20190301"),
            flex_lot("BBB", 100, "20160101"), flex_lot("CCC", 100, "20240601"),
            flex_lot("DDD", 100, "20231001"), flex_lot("EEE", 100, "20180101"),
            flex_lot("FFF", 100, "20190101"),
            # IBKR lot detail short of the position.
            flex_lot("HHH", 50, "20190101")]
    return {"position_snapshots": snapshots, "position_lots": lots,
            "stock_lots": []}


def history():
    return {"manual_lots": [
        export_lot("AAA", 60, "20180101", "a1"),
        export_lot("AAA", 40, "20200501", "a2"),
        export_lot("AAA", 50, "20250109", "a3"),
        export_lot("BBB", 100, "20160201", "b1"),
        # 3-year date 17 days before the snapshot: inside the margin.
        export_lot("DDD", 100, "20231010", "d1"),
        export_lot("EEE", 70, "20180201", "e1"),
        export_lot("HHH", 100, "20231010", "h1"),
        export_lot("FFF", 99.5, "20190201", "f1"),
        export_lot("ZZZ", 5, "20190201", "z1"),
    ]}


class CombinedLotAgesTests(unittest.TestCase):
    def setUp(self):
        self.ages = la.combine(book_tables(), {"history_start": START},
                               history(), PARAMS)
        self.by = {name.symbol: name for name in self.ages.names}

    def test_words_reconciliation_and_sources(self):
        rows = {symbol: (n.word, n.status, n.pre_source, n.flex_word)
                for symbol, n in self.by.items()}
        self.assertEqual(rows, {
            "AAA": ("some", "agree", "export", "some"),
            "BBB": ("all", "agree", "export", "all"),
            "CCC": ("none", "not_in_export", "none_needed", "none"),
            # Too close to the mark to decide; IBKR's exact date decides.
            "DDD": ("all", "agree", "flex_pre_history", "all"),
            "EEE": ("all", "differ", "flex_pre_history", "all"),
            "FFF": ("all", "agree", "export", "all"),
            "GGG": ("unknown", "not_in_export", "undated", "unknown"),
            "HHH": ("unknown", "agree", "export", "unknown"),
        })
        # FIFO keeps the newest pre-history export lots.
        self.assertEqual([(lot.opened, lot.shares) for lot in
                          self.by["AAA"].lots if lot.source == "export"],
                         [(date(2020, 5, 1), 40.0), (date(2018, 1, 1), 60.0)])
        # Within tolerance the oldest lot used takes the gap.
        self.assertEqual(self.by["FFF"].lots[0].shares, 100.0)
        counts = self.ages.counts()
        self.assertEqual((counts["status_differ"], counts["export_only_holdings"],
                          counts["word_differs_from_ibkr_dates"],
                          counts["refined_by_ibkr"]), (1, 1, 0, 1))
        line = la.summary_line(self.ages)
        self.assertNotRegex(line, "|".join(CONIDS))

    def test_without_an_import_ibkr_dates_decide(self):
        ages = la.combine(book_tables(), {"history_start": START}, None,
                          PARAMS)
        self.assertEqual({n.symbol: n.word for n in ages.names}["DDD"], "all")
        self.assertEqual({n.status for n in ages.names}, {"no_export"})

    def test_params_file_loads_and_rejects_bad_values(self):
        params = la.load_params()
        self.assertEqual(params.tax_test_years, 3)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "p.json"
            path.write_text(json.dumps({
                "tax_test_years": 0, "approximate_date_margin_days": 1,
                "share_tolerance": {"absolute": 1, "fraction_of_position": 0}}))
            with self.assertRaisesRegex(ValueError, "tax_test_years"):
                la.load_params(path)

    def test_next_run_premium_rows_carry_no_lot_age_word(self):
        """Published per name each run, the word told how long he had held
        the name and, by the day it changed, when a lot was bought (#416
        round 4). An old executor's lot_ages summary is ignored."""
        feed = {
            "book_feed": {"status": "ok", "statement_date": STATEMENT,
                          "reason": None},
            "premium_hints": [
                {"type": "covered_call_capacity", "underlying": "AAA"},
                {"type": "assigned_stock_plan_due", "underlying": "CCC"}],
            "lot_ages": {"statement_date": STATEMENT, "underlyings": {
                "AAA": "all", "CCC": "some"}}}
        order = build_work_order(now=FIXTURE_NOW, book_feed=feed)
        self.assertEqual([row["underlying"] for row in order["premium_hints"]],
                         ["AAA", "CCC"])
        published = json.dumps(order)
        for word in ("lots_over_three_years", "lot_ages"):
            self.assertNotIn(word, published)


class ImporterCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="lot-history-")
        self.base = Path(self.temp.name)
        self.root = self.base / "private"
        write_book(self.root, [held("QQA", 25.5), held("ZZB", 70)],
                   [flex_lot("QQA", 25.5, "20150110"),
                    flex_lot("ZZB", 70, "20220201")],
                   {"history_start": START})
        self.download = self.base / "export.csv"
        write_csv(self.download, export_rows())

    def tearDown(self):
        self.temp.cleanup()

    def run_main(self, *argv):
        lines: list[str] = []
        code = ilh.main(["--root", str(self.root), *argv],
                        out=lines.append)
        return code, lines

    def test_stage_import_reconcile_and_counts_only(self):
        code, lines = self.run_main("--stage", str(self.download))
        self.assertEqual(code, 0, lines)
        staged = self.root / "imports" / "export.csv"
        self.assertEqual(stat.S_IMODE(staged.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(staged.parent.stat().st_mode), 0o700)
        database = self.root / "lot_history.sqlite"
        self.assertEqual(stat.S_IMODE(database.stat().st_mode), 0o600)
        text = "\n".join(lines)
        self.assertIn("blank skipped 3", text)
        self.assertIn("options portfolio: cash_holding_rows 1, cash_rows 2; "
                      "option lots 0", text)
        self.assertIn("agree 1, differ 1, not in export 0", text)
        self.assertIn("disagreeing names: ZZB", text)
        # The private report's path holds this test's random temp directory
        # name, which can contain a digit secret by chance (train123 gate:
        # "lot-history-sjsu3450"); the scan is about what the importer says.
        said = text.replace(str(self.base), "<tmp>")
        for secret in ("QQA", "LOSR", "BNKR", "2015", "100", "45"):
            self.assertNotIn(secret, said)
        connection = sqlite3.connect(database)
        sources = connection.execute(
            "SELECT DISTINCT source, date_quality FROM manual_transactions"
        ).fetchall()
        connection.close()
        self.assertEqual(sources, [("portfolio_app_export", "approximate")])
        self.assertFalse(any("sidecar" in line for line in lines))
        report = la.report_path(self.root, "2026-10-27")
        self.assertEqual(stat.S_IMODE(report.stat().st_mode), 0o600)
        self.assertIn("| ZZB | differ |", report.read_text())

    def test_reads_exports_from_imports_only(self):
        code, lines = self.run_main("--csv", str(self.download))
        self.assertEqual(code, 2)
        self.assertFalse((self.root / "lot_history.sqlite").exists())
        code, lines = self.run_main()
        self.assertEqual((code, lines), (1, [
            "no export under <root>/imports; nothing imported"]))


class DigestAndMinerTests(unittest.TestCase):
    def test_digest_tax_lots_use_the_export_dates(self):
        tables = {"position_snapshots": [held("AAA", 100)],
                  # A migration stamp on the history start itself.
                  "position_lots": [flex_lot("AAA", 100, START)]}
        meta = {"history_start": START, "base_currency": "USD"}
        view = od.BookView(tables, meta, {}, None)
        before, _ = od.tax_lots(view, None, PARAMS)
        ages = la.combine(tables, meta, {"manual_lots": [
            export_lot("AAA", 100, "20160301", "a1")]}, PARAMS)
        after, facts = od.tax_lots(view, ages, PARAMS)
        self.assertIn("| AAA | 1 | 100 | 0 | 100 |", "\n".join(before.lines))
        text = "\n".join(after.lines)
        self.assertIn("| AAA | 1 | 100 | 100 | 0 | 0 | 2016-03-01 |", text)
        self.assertIn("portfolio-app export", facts["lot_source"])
        self.assertEqual(facts["lot_history_reconciliation"],
                         "agree 1, differ 0, not in export 0")

    def test_miner_reads_export_stock_losses(self):
        episodes = [
            {"episode_id": "s#1", "underlying": "LOSR", "kind": "sold",
             "realized": -600.0, "currency": "USD", "first_open": "20160505"},
            {"episode_id": "s#2", "underlying": "GAIN", "kind": "sold",
             "realized": 50.0, "currency": "USD", "first_open": "20160505"},
            {"episode_id": "b#1", "underlying": "BNKR", "kind": "written_off",
             "realized": -100.0, "currency": "EUR", "first_open": "20170101"},
            {"episode_id": "o#1", "underlying": "OPEN", "kind": "open",
             "realized": -5.0, "currency": "USD", "first_open": "20170101"},
            {"episode_id": "c#1", "underlying": "CZK", "kind": "sold",
             "realized": -5.0, "currency": "CZK", "first_open": "20170101"},
        ]
        book = lrm.MinerBook({"manual_stock_episodes": episodes,
                              "conversion_rates": [
                                  {"report_date": "20261026",
                                   "from_currency": "EUR", "rate": 1.0},
                                  {"report_date": "20261027",
                                   "from_currency": "EUR", "rate": 1.1}]},
                             {"base_currency": "USD"})
        events = lrm.detect_export_stock_losses(book)
        self.assertEqual({e.underlying: round(e.amount.realized, 2)
                          for e in events},
                         {"LOSR": -600.0, "GAIN": 50.0, "BNKR": -110.0})
        [result] = lrm.mine(book, [p for p in lrm.PATTERNS
                                   if p.pattern_id == "stock_closed_at_loss"])
        self.assertEqual((len(result.events), result.template_id), (2, None))
        self.assertIn("BNKR", book.symbols())


if __name__ == "__main__":
    unittest.main()
