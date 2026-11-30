"""Weekly ownership tags (#416, brain review item 13): ops.ownership_signals,
runtime.ownership_tags and their use in the LEAPs scan and NEXT_RUN.

Fixtures in runtime/fixtures/ownership are synthetic: every company, CIK,
CUSIP, ISIN, insider, manager and figure is invented, in the documented
shapes of the SEC insider transactions and 13F data sets, the EDGAR daily
index, Form 4 and 13F information tables, and a BaFin directors' dealings
CSV export. No test touches the network.
"""
import io
import json
import plistlib
import tempfile
import unittest
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
# Operator tooling (ops/) is not part of the shared core; these tests run where it is installed.
ls = pytest.importorskip("ops.leaps_scan")
own = pytest.importorskip("ops.ownership_signals")
from runtime.next_run_diet import host_bytes
from runtime.ownership_tags import (
    NEXT_RUN_KEY,
    attach_next_run_tags,
    latest_tag_list,
    tag_index,
)
from runtime.research_inbox import research_inbox_summary, validate_inbox_record
from runtime.test_leaps_scan import (
    NOW as SCAN_NOW,
    PARAMS as SCAN_PARAMS,
    TICKERS as SCAN_TICKERS,
    UNIVERSE as SCAN_UNIVERSE,
    FakeAlpaca,
    sec_fixture,
    series,
)
from runtime.work_order import MAX_BYTES, build_work_order, write_next_run

REPO = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).parent / "fixtures" / "ownership"
NOW = datetime(2026, 10, 31, 8, 30, tzinfo=timezone.utc)
TODAY = date(2026, 10, 31)
PARAMS = own.load_params()
UNIVERSE = ["NWT", "CTSO", "FBRK", "LITA"]
LISTS = {
    "version": "test",
    "managers": [
        {"cik": 700001, "name": "Example Long Horizon Capital LLC",
         "name_contains": "EXAMPLE LONG HORIZON"},
        {"cik": 700002, "name": "Expected Name Partners",
         "name_contains": "EXPECTED NAME"},
    ],
    "cusip_symbols": {},
    "bafin_isin_symbols": {"DE000BSPW015": "BSPW"},
}


def table(name):
    return (FIXTURES / name).read_text(encoding="utf-8").splitlines()


def zipped(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, lines in files.items():
            archive.writestr(name, "\n".join(lines) + "\n")
    return buffer.getvalue()


def insider_zip(quarter):
    """One quarter's data set: the fixture rows traded in that quarter."""
    start, end = own.quarter_bounds(quarter)
    trans = table("form345/NONDERIV_TRANS.tsv")
    keep = [row for row in trans[1:]
            if start <= own.parse_day(row.split("\t")[4]) <= end]
    accessions = {row.split("\t")[0] for row in keep}

    def rows(name):
        lines = table(f"form345/{name}")
        return [lines[0], *(r for r in lines[1:]
                            if r.split("\t")[0] in accessions)]

    return zipped({f"{quarter}_form345/SUBMISSION.tsv": rows("SUBMISSION.tsv"),
                   "REPORTINGOWNER.tsv": rows("REPORTINGOWNER.tsv"),
                   "NONDERIV_TRANS.tsv": [trans[0], *keep]})


def sec_files():
    """URL -> body of everything the job may request."""
    files = {ls.SEC_TICKERS_URL: (FIXTURES / "company_tickers.synthetic.json")
             .read_bytes()}
    for quarter in own.previous_quarters(TODAY, 13)[:-1]:
        files[own.INSIDER_DATASET_URL.format(quarter=quarter)] = insider_zip(
            quarter)
    files[own.INSIDER_DATASET_URL.format(quarter="2026q3")] = insider_zip(
        "2026q3")
    for ymd in ("20261006", "20261013", "20261021"):
        files[own.DAILY_INDEX_URL.format(year=2026, q=4, ymd=ymd)] = (
            FIXTURES / f"master.{ymd}.idx").read_bytes()
    for path in (FIXTURES / "form4").glob("*.txt"):
        cik = str(int(path.stem.split("-")[0]))
        files[own.ARCHIVES_URL.format(
            path=f"edgar/data/{cik}/{path.name}")] = path.read_bytes()
    for cik in (700001, 700002):
        files[own.SUBMISSIONS_URL.format(cik=cik)] = (
            FIXTURES / "form13f" / f"submissions_{cik}.json").read_bytes()
    folder = "000070000126000008"
    files[own.FILING_INDEX_URL.format(cik=700001, folder=folder)] = (
        FIXTURES / "form13f" / "index_700001.json").read_bytes()
    files[own.FILING_FILE_URL.format(
        cik=700001, folder=folder, name="example_infotable.xml")] = (
        FIXTURES / "form13f" / "example_infotable.xml").read_bytes()
    return files


class FakeSec:
    def __init__(self, files=None):
        self.files = sec_files() if files is None else files
        self.urls = []

    def __call__(self, url):
        self.urls.append(url)
        if url not in self.files:
            raise ls.SourceNotFound("http_404")
        return self.files[url]


def client(fetch, cache_dir=None, clock=None):
    clock = clock or [0.0]
    return own.SecFiles(
        user_agent="Test test@example.com", cache_dir=cache_dir,
        limiter=ls.RateLimiter(0.15, clock=lambda: clock[0],
                               sleep=lambda s: clock.__setitem__(
                                   0, clock[0] + s)),
        fetch=fetch, now=lambda: NOW)


def run_job(fetch=None, profile=None, bafin=True, form13f_zip=None):
    fetch = fetch or FakeSec()
    bafin_files = ([(FIXTURES / "bafin_dealings_export.synthetic.csv")
                    .read_bytes()] if bafin else [])
    result = own.run(
        client=client(fetch), now=NOW, params=PARAMS, lists=LISTS,
        universe_symbols=UNIVERSE, profile_root=profile,
        bafin_files=bafin_files, form13f_zip=form13f_zip,
        review={"first_list_on": "2026-10-31", "review_by": "2027-04-30",
                "rule": "test"})
    return result, fetch


def by_symbol(result):
    return {row["symbol"]: row for row in result["tags"]}


def publish(profile, record):
    folder = profile / "research_inbox" / record["worker_id"]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{record['record_id']}.json").write_bytes(
        ls.record_bytes(record))


def trade(person, day, *, code="P", insider=True, planned=False,
          issuer="cik:1"):
    return own.Trade(issuer, person, day, code, insider, planned, "a", "t")


class InsiderTest(unittest.TestCase):
    def test_routine_insiders_are_ignored_and_opportunistic_ones_cluster(self):
        result, fetch = run_job()
        nwt = by_symbol(result)["NWT"]
        self.assertEqual(nwt["insider_cluster"], {
            "opportunistic_buyers": 2, "since": "2026-09-15",
            "last": "2026-10-12", "routine_buyers_ignored": 1,
            "sources": ["sec_dataset", "sec_form4"]})
        self.assertIn("insider cluster: 2 opportunistic buyers since "
                      "2026-09-15", nwt["line"])
        # One buyer twice, and a 10b5-1 plan purchase, are no cluster.
        self.assertNotIn("CTSO", by_symbol(result))
        status = result["sources"]["sec_insider"]
        self.assertEqual(status["routine_check"], "complete")
        self.assertEqual(status["history_from"], "2023-07-01")
        self.assertEqual(status["form4"]["documents"], 5)
        # Only Form 4s of focus issuers, never one already in a data set.
        fetched = [u for u in fetch.urls if "/Archives/edgar/data/" in u]
        self.assertNotIn("0000900001-26-000050", " ".join(fetched))
        self.assertNotIn("900099", " ".join(fetched))
        self.assertFalse(any("000198" in u for u in fetched))  # 4/A

    def test_cluster_needs_distinct_officers_or_directors_in_the_window(self):
        rules = dict(today=TODAY, window_days=30, min_insiders=2,
                     fresh_days=30, routine_years=3)
        one_person = [trade("a", date(2026, 10, 5)), trade("a", date(2026, 10, 9))]
        self.assertEqual(own.insider_clusters(one_person, **rules), {})
        owner = [trade("a", date(2026, 10, 5)),
                 trade("b", date(2026, 10, 9), insider=False)]
        self.assertEqual(own.insider_clusters(owner, **rules), {})
        apart = [trade("a", date(2026, 9, 2)), trade("b", date(2026, 10, 20))]
        self.assertEqual(own.insider_clusters(apart, **rules), {})
        stale = [trade("a", date(2026, 9, 10)), trade("b", date(2026, 9, 20))]
        self.assertEqual(own.insider_clusters(stale, **rules), {})
        planned = [trade("a", date(2026, 10, 5)),
                   trade("b", date(2026, 10, 9), planned=True)]
        self.assertEqual(own.insider_clusters(planned, **rules), {})
        self.assertEqual(len(own.insider_clusters(
            planned, exclude_planned=False, **rules)), 1)

    def test_routine_means_the_same_month_in_each_prior_year(self):
        months = {(2023, 10), (2024, 10), (2025, 10)}
        self.assertTrue(own.is_routine(months, date(2026, 10, 20), 3))
        self.assertFalse(own.is_routine(months - {(2023, 10)},
                                        date(2026, 10, 20), 3))
        self.assertFalse(own.is_routine(months, date(2026, 11, 2), 3))

    def test_form4_parse_reads_codes_roles_and_plan_flag(self):
        text = (FIXTURES / "form4" / "0000900002-26-000202.txt").read_text()
        [row] = own.parse_form4(text, "0000900002-26-000202")
        self.assertEqual((row.issuer, row.person, row.day, row.code,
                          row.insider, row.planned),
                         ("cik:900002", "800005", date(2026, 10, 16), "P",
                          True, True))
        with self.assertRaises(ls.SourceUnavailable):
            own.parse_form4("<html>no xml</html>", "x")


class Form13FTest(unittest.TestCase):
    def test_best_ideas_are_top_three_and_five_percent_per_issuer(self):
        result, _fetch = run_job()
        tags = by_symbol(result)
        best = tags["LITA"]["best_idea_13f"]
        self.assertEqual((best["managers"], best["period"], best["filed"]),
                         (1, "2026-06-30", "2026-08-14"))
        self.assertEqual(best["holdings"][0]["rank"], 2)
        self.assertEqual(tags["NWT"]["kinds"],
                         ["insider_cluster", "best_idea_13f"])
        self.assertEqual(result["tags"][0]["symbol"], "NWT")
        self.assertNotIn("FBRK", tags)  # rank 4
        self.assertIn("13F best idea of 1 tracked manager (Example Long "
                      "Horizon Capital LLC), quarter end 2026-06-30",
                      tags["LITA"]["line"])
        [unresolved] = [r for r in result["unresolved"] if r.get("cusip")]
        self.assertEqual((unresolved["cusip"], unresolved["issuer_name"]),
                         ("99UNW0103", "UNLISTED WIDGETS CORP"))
        managers = result["sources"]["sec_13f"]["managers"]
        self.assertEqual(managers, {"700001": "ok",
                                    "700002": "manager_name_mismatch"})
        self.assertEqual(result["sources"]["sec_13f"]["status"], "partial")

    def test_options_and_principal_amounts_never_count(self):
        rows = own.parse_info_table(
            (FIXTURES / "form13f" / "example_infotable.xml").read_bytes())
        filing = own.Filing13F(1, "m", "a", None, None, rows)
        ideas = own.best_ideas(filing, top_n=3, min_weight=0.05)
        self.assertEqual([i["cusip"] for i in ideas],
                         ["99NWT0105", "99LIT0108", "99UNW0103"])
        self.assertEqual(ideas[0]["weight"], 0.51)
        self.assertEqual(own.best_ideas(filing, top_n=3, min_weight=0.2)[-1][
            "cusip"], "99LIT0108")

    def test_a_13f_dataset_gives_the_newest_original_filing(self):
        lines = {n: table(f"form13f/{n}") for n in (
            "SUBMISSION.tsv", "COVERPAGE.tsv", "INFOTABLE.tsv")}
        [filing] = own.parse_13f_dataset(zipped(lines), LISTS["managers"])
        self.assertEqual((filing.accession, filing.period, filing.filed),
                         ("0000700001-26-000008", date(2026, 6, 30),
                          date(2026, 8, 14)))
        result, fetch = run_job(form13f_zip=zipped(lines))
        self.assertFalse(any("submissions" in u for u in fetch.urls))
        self.assertIn("LITA", by_symbol(result))
        # An ambiguous issuer name stays CUSIP plus name.
        self.assertIn("DUPLICATE NAME INC", [
            r["issuer_name"] for r in result["unresolved"]])

    def test_lists_refuse_bad_check_digits_and_resolve_by_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "lists.json"
            path.write_text(json.dumps({"cusip_symbols": {"99NWT0106": "X"}}))
            with self.assertRaisesRegex(ValueError, "ownership_cusip_invalid"):
                own.load_lists(path)
            path.write_text(json.dumps(
                {"bafin_isin_symbols": {"DE000BSPW016": "X"}}))
            with self.assertRaisesRegex(ValueError, "ownership_isin_invalid"):
                own.load_lists(path)
        committed = own.load_lists()
        self.assertTrue(committed["managers"])
        tickers = own.parse_tickers(json.loads(
            (FIXTURES / "company_tickers.synthetic.json").read_text()))
        self.assertEqual(own.resolve_cusip(
            "99UNW0103", "UNLISTED WIDGETS CORP", tickers=tickers,
            overrides={"99UNW0103": "TSPN"}), 900006)
        self.assertEqual(tickers.by_cik[900005][0], "LITA")


class BafinTest(unittest.TestCase):
    def test_pdmr_share_purchases_cluster_and_unmapped_isins_stay_listed(self):
        result, _fetch = run_job()
        tag = by_symbol(result)["BSPW"]
        self.assertEqual(tag["market"], "DE")
        self.assertEqual(tag["directors_dealings"]["opportunistic_buyers"], 2)
        self.assertEqual(tag["line"], "directors' dealings: 2 PDMR buyers "
                                      "since 2026-10-06 (BaFin)")
        [other] = [r for r in result["unresolved"] if r.get("isin")]
        self.assertEqual((other["isin"], other["issuer_name"]),
                         ("DE000MSTR014", "Musterstadt Energie SE"))
        self.assertEqual(result["sources"]["bafin"]["fetch"],
                         "manual_csv_export")

    def test_csv_columns_encodings_and_rows_read(self):
        trades, issuers = own.parse_bafin_csv(
            (FIXTURES / "bafin_dealings_export.synthetic.csv").read_bytes())
        self.assertEqual(len(trades), 6)  # the bond row is not a share
        self.assertEqual(issuers["DE000BSPW015"], "Beispiel Werke AG")
        associated = [t for t in trades if t.person.startswith("MUSTER BET")]
        self.assertFalse(associated[0].insider)
        self.assertEqual(sum(t.code == "S" for t in trades), 1)
        english = ("Issuer,ISIN,Name,Position,Nature of transaction,"
                   "Date of transaction\nX AG,DE000BSPW015,A B,CEO,Purchase,"
                   "2026-10-07\n").encode()
        [row] = own.parse_bafin_csv(english)[0]
        self.assertEqual((row.code, row.day), ("P", date(2026, 10, 7)))
        with self.assertRaisesRegex(ls.SourceUnavailable, "bafin_csv_missing"):
            own.parse_bafin_csv(b"Emittent;Wert\nX;1\n")


class SourcesAndCliTest(unittest.TestCase):
    def test_without_a_contact_user_agent_nothing_is_fetched_or_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            lines = []
            calls = []
            code = own.main(["--state-root", str(state), "--now",
                             NOW.isoformat(), "--sec-user-agent",
                             "SovereignResearch no-contact"],
                            out=lines.append,
                            client_factory=lambda **k: calls.append(k))
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(lines[0])["status"],
                             "user_agent_missing")
            self.assertEqual(calls, [])
            self.assertFalse(state.exists())

    def test_sec_down_is_a_status_word_and_writes_nothing(self):
        def down(url):
            raise ls.SourceUnavailable("network_error")

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            lines = []
            code = own.main(
                ["--state-root", str(state), "--now", NOW.isoformat(),
                 "--sec-user-agent", "Test test@example.com"],
                out=lines.append, client_factory=lambda **k: own.SecFiles(
                    **{**k, "limiter": ls.RateLimiter(0)}, fetch=down))
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(lines[0])["status"], "sec_unavailable")
            self.assertFalse((state / own.LATEST_RECORD).exists())

    def test_requests_are_paced_below_fair_access_and_cached(self):
        fetch = FakeSec()
        clock = [0.0]
        with tempfile.TemporaryDirectory() as tmp:
            sec = client(fetch, cache_dir=Path(tmp), clock=clock)
            url = own.DAILY_INDEX_URL.format(year=2026, q=4, ymd="20261006")
            sec.get(url, max_age=None)
            sec.get(url, max_age=None)
            self.assertEqual(fetch.urls, [url])
            missing = own.DAILY_INDEX_URL.format(year=2026, q=4,
                                                 ymd="20261012")
            for _ in range(2):
                with self.assertRaises(ls.SourceNotFound):
                    sec.get(missing, max_age=None, remember_missing=True)
            self.assertEqual(fetch.urls, [url, missing])
            self.assertEqual(sec.requests, 2)
            self.assertAlmostEqual(clock[0], 0.15)
        with self.assertRaisesRegex(ValueError, "fair_access"):
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "p.json"
                params = json.loads(json.dumps(PARAMS))
                params["sources"]["sec_min_interval_seconds"] = 0.05
                path.write_text(json.dumps(params))
                own.load_params(path)

    def test_cli_writes_a_valid_record_locally_and_publishes_on_request(self):
        fetch = FakeSec()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            seen = {}

            def factory(**kwargs):
                self.assertEqual(kwargs["limiter"].min_interval, 0.15)
                return own.SecFiles(**{**kwargs, "limiter": ls.RateLimiter(0)},
                                    fetch=fetch, now=lambda: NOW)

            def publisher(records, *, profile_root, outbox):
                seen["records"] = records
                return ["research_inbox/mac-ownership-tags/x.json"]

            lists = root / "lists.json"
            lists.write_text(json.dumps({
                "managers": [], "cusip_symbols": {},
                "bafin_isin_symbols": LISTS["bafin_isin_symbols"]}))
            universe = root / "universe.json"
            universe.write_text(json.dumps({"symbols": [
                {"symbol": s, "kind": "stock", "sector": "x"}
                for s in UNIVERSE]}))
            lines = []
            original = own.publish_records
            own.publish_records = publisher
            try:
                code = own.main([
                    "--profile-root", str(root / "profile"), "--state-root",
                    str(root / "state"), "--lists", str(lists),
                    "--universe", str(universe), "--now", NOW.isoformat(),
                    "--sec-user-agent", "Test test@example.com",
                    "--bafin-csv", str(FIXTURES /
                                       "bafin_dealings_export.synthetic.csv"),
                    "--publish"], out=lines.append, client_factory=factory)
            finally:
                own.publish_records = original
            self.assertEqual(code, 0, lines)
            summary = json.loads(lines[-1])
            self.assertEqual(summary["status"], "ok")
            self.assertEqual(summary["sources"]["sec_13f"],
                             "no_managers_listed")
            [record] = seen["records"]
            self.assertEqual(record["worker_id"], "mac-ownership-tags")
            review = json.loads((root / "state" / own.REVIEW_STATE).read_text())
            self.assertEqual(review, {"first_list_on": "2026-10-31"})
            self.assertEqual(record["result"]["review"]["review_by"],
                             "2027-04-30")
            self.assertTrue((root / "state" / own.LATEST_RECORD).is_file())

    def test_the_launchd_template_is_an_unloaded_weekly_publish(self):
        job = plistlib.loads((REPO / "ops" / (
            "com.sovereign.ownership-tags.plist")).read_bytes())
        self.assertEqual(job["Label"], "com.sovereign.ownership-tags")
        self.assertEqual(job["ProgramArguments"][1:3],
                         ["-m", "ops.ownership_signals"])
        self.assertIn("--publish", job["ProgramArguments"])
        self.assertEqual((job["StartCalendarInterval"]["Weekday"],
                          job["StartCalendarInterval"]["Hour"]), (6, 9))
        self.assertFalse(job["RunAtLoad"])
        self.assertNotIn("@", job["EnvironmentVariables"][
            "SOVEREIGN_SEC_USER_AGENT"])


class RecordAndNextRunTest(unittest.TestCase):
    def setUp(self):
        result, _fetch = run_job()
        self.record = own.build_record(result, NOW, PARAMS)

    def test_record_is_a_valid_account_free_inbox_record(self):
        record = self.record
        self.assertEqual(validate_inbox_record(
            record, byte_length=len(ls.record_bytes(record))), [])
        text = json.dumps(record).lower()
        for word in ('"positions"', '"quantity"', '"cash"', "account",
                     "net_liquidation"):
            self.assertNotIn(word, text)
        self.assertLess(len(ls.record_bytes(record)), 16_000)
        with tempfile.TemporaryDirectory() as tmp:
            publish(Path(tmp), record)
            summary = research_inbox_summary(tmp, now=NOW + timedelta(hours=1))
        self.assertEqual(summary["invalid_count"], 0)
        self.assertEqual(summary["worker_alerts"], [])
        # No digest: the list takes none of FEEDBACK's lead budget and gives
        # the idea funnel no leads; NEXT_RUN ownership_tags carries it.
        self.assertEqual(summary["items"], [])

    def test_runtime_reads_the_newest_fresh_list_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            profile = Path(tmp)
            publish(profile, self.record)
            found = latest_tag_list(profile, now=NOW + timedelta(days=1))
            self.assertEqual(found["record_id"], self.record["record_id"])
            self.assertTrue(found["path"].startswith(
                "research_inbox/mac-ownership-tags/"))
            self.assertIsNone(latest_tag_list(profile, now=NOW - timedelta(
                minutes=1)))
            self.assertIsNone(latest_tag_list(profile, now=NOW + timedelta(
                days=8)))
            self.assertEqual(set(tag_index(found)), {"NWT", "LITA", "BSPW"})

    def test_next_run_shows_one_line_per_tagged_name(self):
        order = {
            "candidates": [{"kind": "premium", "id": "premium-NWT"}],
            "duties": [{"id": "new_name_slot", "suggestions": [
                {"symbol": "LITA", "lead_record_id": "r"}]}],
            "roll_queue": [{"underlying": "CTSO"}],
        }
        with tempfile.TemporaryDirectory() as tmp:
            publish(Path(tmp), self.record)
            self.assertTrue(attach_next_run_tags(
                order, tmp, now=NOW + timedelta(hours=2), max_bytes=MAX_BYTES))
        section = order[NEXT_RUN_KEY]
        self.assertEqual(set(section["names"]), {"NWT", "LITA"})
        self.assertTrue(section["names"]["NWT"].startswith(
            "insider cluster: 2 opportunistic buyers since 2026-09-15; 13F"))
        self.assertIn("never a reason to trade", section["note"])

    def test_next_run_budget_holds_with_tags_present(self):
        names = [f"N{i:02d}" for i in range(20)]
        result = {**self.record["result"], "tags": [
            {"symbol": n, "issuer": f"cik:{i}", "name": "x" * 60,
             "market": "US", "kinds": ["insider_cluster"],
             "line": ("insider cluster: 9 opportunistic buyers since "
                      "2026-10-01; " + "y" * 170)} for i, n in enumerate(names)]}
        record = {**self.record, "result": result}
        # Room for the tags under the 24,000-byte host budget (DQ10).
        order = build_work_order(
            now=NOW, open_cards=[{"card_id": f"card-{i}", "subject": n,
                                  "status": "open", "next_trigger": "t" * 500}
                                 for i, n in enumerate(names)])
        size = host_bytes(order)
        with tempfile.TemporaryDirectory() as tmp:
            publish(Path(tmp), record)
            fits = attach_next_run_tags(order, tmp, now=NOW + timedelta(hours=1),
                                        max_bytes=MAX_BYTES)
            tight = json.loads(json.dumps(order))
            tight.pop(NEXT_RUN_KEY, None)
            self.assertFalse(attach_next_run_tags(
                tight, tmp, now=NOW + timedelta(hours=1), max_bytes=size + 50))
        self.assertTrue(fits)
        self.assertLessEqual(
            host_bytes(order),
            MAX_BYTES)
        self.assertEqual(len(order[NEXT_RUN_KEY]["names"]), 12)
        self.assertGreater(order[NEXT_RUN_KEY]["names_not_shown"], 0)
        self.assertNotIn(NEXT_RUN_KEY, tight)

    def test_write_next_run_carries_the_tags_within_the_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            profile = Path(tmp)
            inputs = profile / "host_input"
            inputs.mkdir()
            publish(profile, self.record)
            path = write_next_run(inputs, now=NOW + timedelta(hours=3),
                                  feedback={"decision_cards": {"cards": [{
                                      "card_id": "card-nwt", "subject": "NWT",
                                      "status": "open",
                                      "needs_action": True}]}})
            body = path.read_bytes()
        order = json.loads(body)
        self.assertLessEqual(len(body), MAX_BYTES)
        self.assertEqual(list(order[NEXT_RUN_KEY]["names"]), ["NWT"])


class LeapsScanBoostTest(unittest.TestCase):
    def tag_list(self, *symbols):
        return {"record_id": "mac-ownership-tags-x", "as_of": "2026-10-30",
                "review": {"review_by": "2027-04-30"},
                "tags": [{"symbol": s, "kinds": ["insider_cluster"],
                          "line": "insider cluster: 2 opportunistic buyers "
                                  "since 2026-10-05"} for s in symbols]}

    def scan(self, tag_list):
        companies = {i: series(ocf=[900, 1000, 1100, 1200 + 40 * i])
                     for i in range(1, 10)}
        companies[8] = series(capex=[200, 200, 250, 1300])  # WEAK fails
        status = ({"status": "ok", "record_id": tag_list["record_id"],
                   "as_of": tag_list["as_of"], "review_by": "2027-04-30"}
                  if tag_list else None)
        return ls.run_scan(
            universe=SCAN_UNIVERSE, universe_version="t", params=SCAN_PARAMS,
            now=SCAN_NOW, sec=sec_fixture(companies, SCAN_TICKERS),
            exclusions=ls.Exclusions(), alpaca=FakeAlpaca(),
            alpaca_status={"status": "ok"}, ownership=tag_list,
            ownership_status=status)

    def test_a_tag_boosts_a_ranked_name_but_never_gates(self):
        plain = self.scan(None)
        stocks = [r for r in plain["ranked"] if r["kind"] == "stock"]
        last = stocks[-1]["symbol"]
        boosted = self.scan(self.tag_list(last, "WEAK"))
        row = next(r for r in boosted["ranked"] if r["symbol"] == last)
        self.assertEqual(row["score"], round(row["base_score"] + 0.05, 4))
        self.assertEqual(row["base_score"], stocks[-1]["score"])
        self.assertLess(row["rank"], stocks[-1]["rank"])
        self.assertNotIn("WEAK", [r["symbol"] for r in boosted["ranked"]])
        self.assertEqual(plain["sources"]["ownership"]["status"],
                         "unavailable")
        self.assertEqual(ls.ownership_shadow_rows(plain), [])
        shadow = ls.ownership_shadow_rows(boosted)
        self.assertEqual(len(shadow), len(boosted["ranked"]))
        self.assertEqual(sum(r["tagged"] for r in shadow), 1)
        self.assertEqual({r["review_by"] for r in shadow}, {"2027-04-30"})

    def test_the_published_lead_carries_the_tag_line(self):
        plain = self.scan(None)
        first = plain["top"][0]
        scan = self.scan(self.tag_list(first))
        record = ls.build_records(scan, SCAN_PARAMS, SCAN_NOW)[0]
        lead = record["result"]["leads"][0]
        self.assertIn("Ownership tag: insider cluster: 2 opportunistic "
                      "buyers since 2026-10-05.", lead["novelty_vs_existing"])
        self.assertIn("ownership tags add a small boost",
                      record["result"]["summary"])
        self.assertEqual(record["scan"]["names"][0]["ownership"]["kinds"],
                         ["insider_cluster"])

    def test_params_keep_the_boost_below_option_richness(self):
        params = json.loads(json.dumps(SCAN_PARAMS))
        params["ownership"]["tag_boost"] = 0.2
        with self.assertRaisesRegex(ValueError, "ownership_boost"):
            ls.validate_params(params)
        del params["ownership"]
        ls.validate_params(params)

    def test_the_scan_reads_a_record_file_and_refuses_an_expired_one(self):
        result, _fetch = run_job()
        record = own.build_record(result, NOW, PARAMS)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tags.json"
            path.write_bytes(ls.record_bytes(record))
            tags, status = ls.load_ownership(path, None, NOW + timedelta(days=1))
            self.assertEqual(status["status"], "ok")
            self.assertIn("NWT", tag_index(tags))
            _tags, status = ls.load_ownership(path, None,
                                              NOW + timedelta(days=9))
            self.assertEqual(status["reason"], "tag_list_expired")
        _tags, status = ls.load_ownership(None, None, NOW)
        self.assertEqual(status["reason"], "no_tag_list")


if __name__ == "__main__":
    unittest.main()
