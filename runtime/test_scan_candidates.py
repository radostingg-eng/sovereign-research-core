"""Scan candidates (#416, plan item 38 reframed by the 2026-10-28 redesign):
new names from the LEAPs scan, discovery leads and finalist panels stay
visible as research with why they surfaced, their thesis status and the
next step, and the view says when the weekly scan has not run. Synthetic
records only."""
import json
import pathlib
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from .audit_store import AuditJournal
from .scan_candidates import (
    RECORD_TYPE, RUN_RECORD_TYPE, persist_scan_candidates, summarise,
    view_inputs,
)
from .work_order import NEW_NAME_SLOT_LABEL, write_next_run

SCAN_ID = "mac-leaps-scan-20261031T093000Z"
# Sunday 2026-11-01 09:00 UTC, the day after the first weekly scan.
NOW = datetime(2026, 11, 1, 9, 0, tzinfo=timezone.utc)


def scan_name(symbol, rank, **quality):
    """One ``scan.names`` entry as ops/leaps_scan._compact writes it."""
    return {
        "rank": rank, "symbol": symbol, "kind": "stock",
        "sector": "Industrials", "name": f"{symbol} Corp", "score": 0.71,
        "quality": {"status": "pass", "score": 0.83,
                    "fcf_positive_years": 4, "median_fcf_margin": 0.21,
                    "revenue_cagr": 0.06, "worst_revenue_yoy": -0.03,
                    "net_debt_to_ocf": 1.2, "interest_coverage": 15.0,
                    "share_growth": -0.03, "latest_period_end": "2025-12-31",
                    "latest_accn": "0000000123-26-000007", **quality},
        "glad_to_own": {"status": "ok", "anchor": 50.0, "strike_target": 50.0,
                        "fcf_per_share": 2.5, "fcf_yield_at_spot": 0.0417},
        "market": {"spot": {"status": "ok", "value": 60.0,
                            "as_of": "2026-10-30T19:59:00Z"}},
        "options": {"status": "pass", "longest_expiry": "2029-01-19",
                    "listed_strike": 50.0, "annualized_yield": 0.07,
                    "premium": {"status": "ok", "value": 7.25},
                    "atm_iv": {"strike": 60.0, "iv": 0.28}},
        "iv_rank": {"status": "unavailable", "reason": "history_0_of_8_weeks"},
        "option_richness": 0.4,
    }


def scan_record(names, *, part=1, scan_id=SCAN_ID,
                generated="2026-10-31T09:30:00Z", observed=None,
                status="completed"):
    """A mac-leaps-scan research_inbox record (ops/leaps_scan.build_records);
    a refresh keeps the scan id and generated_at, with a later
    observed_at."""
    record = {
        "schema_version": 1, "record_id": f"{scan_id}-{part}",
        "worker_id": "mac-leaps-scan", "origin": "worker_attested",
        "status": status, "observed_at": observed or generated,
        "expires_at": "2026-11-07T09:30:00Z",
        "request": {"role": "discovery", "scan_id": scan_id},
        "scan": {"origin": "mac_scan", "scan_id": scan_id,
                 "generated_at": generated, "counts": {"ranked": 118},
                 "names": names},
    }
    if status == "no_work":
        record["error"] = {"code": "no_ranked_names", "message": (
            "The weekly LEAPs scan ranked no name. SEC: unavailable "
            "sec_user_agent_without_contact.")}
        del record["scan"]["generated_at"], record["scan"]["names"]
    return record


def discovery_record(record_id, observed, *themes):
    return {
        "record_id": record_id, "worker_id": "azure-a-discovery",
        "status": "completed", "observed_at": observed,
        "request": {"role": "discovery"},
        "result": {"leads": [{
            "instrument_or_theme": theme,
            "mechanism_or_thesis": "Recurring fee revenue with pricing power.",
            "why_now": "Shares fell after guidance."} for theme in themes]},
    }


def finalist_panel(record_id, symbol, observed, *, draft=None):
    return {
        "record_id": record_id, "worker_id": "azure-a-analysts",
        "status": "completed", "observed_at": observed,
        "request": {"role": "analyst_panel"},
        "selection": {"rule": "analyst_schedule_scan_finalist",
                      "scan_lead_record_id": f"{SCAN_ID}-1"},
        "target": {"instrument": symbol.lower()},
        "result": {
            "acceptance": {"adjudicated": True},
            "challenger": {"adjudication": {"leaning": "bull"}},
            **({"thesis_draft": {"status": "written", "record_id": draft,
                                 "symbol": symbol}} if draft else {}),
        },
    }


def draft_record(draft_id, symbol, observed):
    return {"record_id": f"thesis-draft:{draft_id}",
            "record_type": "thesis_draft",
            "payload": {"draft_id": draft_id, "symbol": symbol,
                        "observed_at": observed, "provenance": "panel"}}


def version_record(symbol, *, written, horizon="2029-01-19", cycle_id=None):
    return {"record_id": f"thesis-version:{symbol}:v1",
            "record_type": "thesis_version",
            "payload": {
                "symbol": symbol, "version": 1,
                "version_id": f"thesis:{symbol}:v1", "written_at": written,
                "cycle_id": cycle_id or "cycle-20261031T180000Z-thesis",
                "horizon": horizon,
                "scenarios": {"bear": {"p": 0.25, "price": 40.0},
                              "base": {"p": 0.5, "price": 70.0},
                              "bull": {"p": 0.25, "price": 110.0}}}}


def rows_by_symbol(section):
    return {row["symbol"]: row for row in section["candidates"]}


class ScanStatusTests(unittest.TestCase):
    def test_a_scan_that_never_ran_says_since_when_instead_of_nothing(self):
        # 2026-10-29: the weekly job was loaded on 10-28 and runs on
        # Saturdays, so no scan record exists yet.
        now = datetime(2026, 10, 29, 0, 30, tzinfo=timezone.utc)
        section = summarise([], now=now)
        self.assertEqual(section["scan"]["status"], "not_run_since")
        self.assertEqual(section["scan"]["words"], (
            "LEAPs scan has not run since 2026-10-28 (installed that day; no "
            "scan record yet); next scheduled Saturday 2026-10-31 10:30 "
            "Prague."))
        self.assertEqual((section["count"], section["candidates"]), (0, []))
        root = pathlib.Path(tempfile.mkdtemp(prefix="scan-status-"))
        (root / "host_input").mkdir()
        order = json.loads(write_next_run(
            root / "host_input", feedback={}, now=now).read_text(
                encoding="utf-8"))
        self.assertEqual(order["scan_status"], section["scan"]["words"])
        self.assertEqual(order["scan_candidates"], [])

    def test_a_late_or_empty_scan_is_named_with_its_date(self):
        record = scan_record([scan_name("EEE", 1)])
        overdue = summarise([], now=NOW + timedelta(days=9),
                            inbox_records=[record])["scan"]
        self.assertEqual((overdue["status"], overdue["since"]),
                         ("not_run_since", "2026-10-31"))
        self.assertTrue(overdue["words"].startswith(
            "LEAPs scan has not run since 2026-10-31 (last scan "
            f"{SCAN_ID};"))
        empty = summarise([], now=NOW, inbox_records=[scan_record(
            [], scan_id="mac-leaps-scan-20261031T093100Z",
            generated="2026-10-31T09:31:00Z", status="no_work")])["scan"]
        self.assertEqual(empty["status"], "no_work")
        self.assertIn("ranked no name: The weekly LEAPs scan ranked no name. "
                      "SEC: unavailable", empty["words"])
        ran = summarise([], now=NOW, inbox_records=[record])["scan"]
        self.assertEqual(ran["words"], (
            f"LEAPs scan ran 2026-10-31 ({SCAN_ID}): 1 name published of "
            "118 ranked."))


class CandidateViewTests(unittest.TestCase):
    def test_a_scan_name_shows_why_in_public_numbers_and_needs_a_thesis(self):
        section = summarise([], now=NOW, inbox_records=[scan_record(
            [scan_name("EEE", 1), scan_name("FFF", 2)])])
        eee = rows_by_symbol(section)["EEE"]
        self.assertEqual(eee["why"], (
            "Weekly LEAPs scan 2026-10-31: rank 1 of 118, score 0.71. "
            "Quality 0.83: free cash flow positive 4 years, FCF margin 21.0%, "
            "revenue +6.0% a year, worst year -3.0%, net debt 1.20x operating "
            "cash flow, interest cover 15x, diluted shares -3.0%. Normalized "
            "FCF $2.50 a share, a 4.2% FCF yield at $60.00 (2026-10-30). "
            "Longest put expiry 2029-01-19, at-the-money IV 28.0%. Source: "
            "SEC XBRL year to 2025-12-31, indicative quotes."))
        # A put comes after the thesis: no strike, premium or put yield.
        self.assertNotIn("50.0", json.dumps(eee["metrics"]))
        self.assertNotIn("7.25", json.dumps(eee))
        self.assertEqual(eee["thesis"], {"status": "none"})
        self.assertEqual(eee["next_step"], (
            "write a thesis (thesis_update, off-hours) or reject the name "
            "with a reason; no put before an adopted thesis"))
        self.assertEqual([row["symbol"] for row in section["candidates"]],
                         ["EEE", "FFF"])
        self.assertEqual(section["by_thesis_status"],
                         {"none": 2, "draft": 0, "adopted": 0, "stale": 0})

    def test_thesis_status_is_none_draft_adopted_or_stale(self):
        names = [scan_name(symbol, rank) for rank, symbol in enumerate(
            ("NONE", "DRFT", "ADPT", "STAL"), 1)]
        records = [
            draft_record("thesis-draft-drft-20261031T120000Z", "DRFT",
                         "2026-10-31T12:00:00Z"),
            version_record("ADPT", written="2026-10-31T18:00:00Z"),
            # Its horizon has passed: runtime/theses.thesis_status.
            version_record("STAL", written="2026-10-31T18:00:00Z",
                           horizon="2026-11-01"),
        ]
        rows = rows_by_symbol(summarise(
            records, now=NOW, inbox_records=[scan_record(names)]))
        self.assertEqual(rows["NONE"]["thesis"], {"status": "none"})
        self.assertEqual(rows["DRFT"]["thesis"], {
            "status": "draft",
            "draft_id": "thesis-draft-drft-20261031T120000Z"})
        self.assertEqual(rows["DRFT"]["next_step"], (
            "adopt or reject draft thesis-draft-drft-20261031T120000Z "
            "(thesis_update.provenance.draft_ids), off-hours"))
        self.assertEqual(rows["ADPT"]["thesis"], {
            "status": "adopted", "version_id": "thesis:ADPT:v1"})
        self.assertTrue(rows["ADPT"]["next_step"].startswith(
            "thesis:ADPT:v1 adopted: a put only where its payoff line is "
            "positive"))
        self.assertEqual(rows["STAL"]["thesis"], {
            "status": "stale", "version_id": "thesis:STAL:v1",
            "reason": "horizon 2026-11-01 reached"})

    def test_sources_merge_per_name_and_a_panel_draft_is_named(self):
        inbox = [
            scan_record([scan_name("EEE", 1)]),
            discovery_record("azure-a-discovery-20261030T064500Z",
                             "2026-10-30T06:45:00Z", "Copart (CPRT)",
                             "Five-year U.S. TIPS", "Eee Corp (EEE)"),
            finalist_panel("azure-a-analysts-20261031T120000Z", "EEE",
                           "2026-10-31T12:00:00Z",
                           draft="thesis-draft-eee-20261031T120000Z"),
        ]
        section = summarise([], now=NOW, inbox_records=inbox)
        rows = rows_by_symbol(section)
        self.assertEqual(sorted(rows), ["CPRT", "EEE"])
        eee = rows["EEE"]
        self.assertEqual(eee["sources"],
                         ["leaps_scan", "panel_finalist", "discovery_lead"])
        self.assertEqual((eee["first_surfaced"], eee["last_surfaced"]),
                         ("2026-10-30T06:45:00Z", "2026-10-31T09:30:00Z"))
        self.assertTrue(eee["why"].startswith("Weekly LEAPs scan"))
        self.assertEqual(eee["panel"], {
            "record_id": "azure-a-analysts-20261031T120000Z",
            "ruling": "bull",
            "draft_id": "thesis-draft-eee-20261031T120000Z",
            "lead_record_id": f"{SCAN_ID}-1"})
        self.assertEqual(rows["CPRT"]["why"], (
            "azure-a-discovery discovery lead 2026-10-30: Recurring fee "
            "revenue with pricing power. Why now: Shares fell after "
            "guidance."))
        # The newest surfacing comes first.
        self.assertEqual([row["symbol"] for row in section["candidates"]],
                         ["EEE", "CPRT"])

    def test_held_and_rejected_names_leave_the_view(self):
        inbox = [scan_record([scan_name("EEE", 1), scan_name("HELD", 2),
                              scan_name("REJ", 3), scan_name("BACK", 4)])]
        dispositions = [
            {"symbol": "REJ", "disposition": "rejected",
             "cycle_id": "cycle-20261031T180000Z-slot"},
            # Rejected before this scan surfaced it again.
            {"symbol": "BACK", "disposition": "rejected",
             "cycle_id": "cycle-20261020T080000Z-slot"},
            {"symbol": "EEE", "disposition": "used",
             "cycle_id": "cycle-20261031T180000Z-slot"},
        ]
        section = summarise([], now=NOW, inbox_records=inbox, held={"HELD"},
                            dispositions=dispositions)
        self.assertEqual([row["symbol"] for row in section["candidates"]],
                         ["EEE", "BACK"])


class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp(prefix="scan-retain-"))
        self.journal = AuditJournal(self.root / "journal.jsonl")

    def test_names_outlive_their_inbox_record_through_the_journal(self):
        first = scan_record([scan_name("EEE", 1), scan_name("FFF", 2)])
        # Monday's refresh of the same scan moves the next name up.
        refresh = scan_record([scan_name("FFF", 2), scan_name("GGG", 4)],
                              observed="2026-11-02T07:50:00Z")
        self.assertEqual(persist_scan_candidates(
            [first], self.journal, now=NOW), 3)
        self.assertEqual(persist_scan_candidates(
            [first], self.journal, now=NOW), 0)
        later = datetime(2026, 11, 2, 9, 0, tzinfo=timezone.utc)
        self.assertEqual(persist_scan_candidates(
            [first, refresh], self.journal, now=later), 1)
        records = self.journal.read()
        self.assertEqual(sorted(
            record["record_id"] for record in records), [
            f"leaps-scan-run:{SCAN_ID}",
            f"scan-candidate:{SCAN_ID}:EEE", f"scan-candidate:{SCAN_ID}:FFF",
            f"scan-candidate:{SCAN_ID}:GGG"])
        self.assertEqual({record["record_type"] for record in records},
                         {RECORD_TYPE, RUN_RECORD_TYPE})
        # Two weeks on, the records are pruned from research_inbox; the
        # journal keeps the names, and the scan reads as late.
        view = view_inputs(records, now=NOW + timedelta(days=14))
        self.assertEqual([row["symbol"] for row in view["candidates"]],
                         ["EEE", "FFF", "GGG"])
        self.assertEqual(view["scan"]["since"], "2026-10-31")
        # After the retention window only a name with thesis work stays.
        records.append(draft_record("thesis-draft-fff-20261125T120000Z",
                                    "FFF", "2026-11-25T12:00:00Z"))
        view = view_inputs(records, now=NOW + timedelta(days=30))
        self.assertEqual([(row["symbol"], row["thesis"]["status"])
                          for row in view["candidates"]], [("FFF", "draft")])

    def test_next_run_lists_short_rows_from_the_journal(self):
        persist_scan_candidates([scan_record([
            scan_name(symbol, rank) for rank, symbol in enumerate(
                ("AAA", "BBB", "CCC", "DDD", "EEE", "FFF"), 1)])],
            self.journal, now=NOW)
        records = [*self.journal.read(),
                   draft_record("thesis-draft-bbb-20261031T120000Z", "BBB",
                                "2026-10-31T12:00:00Z")]
        (self.root / "host_input").mkdir()
        order = json.loads(write_next_run(
            self.root / "host_input", feedback={}, now=NOW,
            records=records).read_text(encoding="utf-8"))
        self.assertEqual(order["scan_status"], (
            f"LEAPs scan ran 2026-10-31 ({SCAN_ID}): 6 names published of "
            "118 ranked."))
        rows = order["scan_candidates"]
        self.assertEqual([row["symbol"] for row in rows],
                         ["AAA", "BBB", "CCC", "DDD", "EEE"])
        self.assertEqual(rows[1], {
            "symbol": "BBB",
            "why": ("scan 2026-10-31 #2/118, quality 0.83, FCF margin 21.0%, "
                    "revenue +6.0%/yr, net debt 1.2x OCF, FCF yield 4.2%, "
                    "IV 28.0%"),
            "thesis": "draft thesis-draft-bbb-20261031T120000Z",
            "next_step": ("adopt or reject draft "
                          "thesis-draft-bbb-20261031T120000Z "
                          "(thesis_update.provenance.draft_ids), off-hours"),
        })



class HostCycleTests(unittest.TestCase):
    def test_a_host_cycle_journals_scan_names_and_shows_them(self):
        from .run_host_cycle import main
        from .test_run_host_cycle import full_cycle_input

        root = pathlib.Path(tempfile.mkdtemp(prefix="scan-cycle-"))
        inputs = root / "host_input"
        inputs.mkdir()
        (inputs / "a-accepted.json").write_text(json.dumps(full_cycle_input(
            cycle_id="cycle-scan-candidates-1", as_of="2026-09-16T14:00:00Z",
        )), encoding="utf-8")
        generated = (datetime.now(timezone.utc) - timedelta(days=1)).replace(
            microsecond=0)
        stamp = generated.strftime("%Y%m%dT%H%M%SZ")
        scan_id = f"mac-leaps-scan-{stamp}"
        record = scan_record([scan_name("EEE", 1)], scan_id=scan_id,
                             generated=generated.isoformat().replace(
                                 "+00:00", "Z"))
        record.update({
            "lead_priority": "primary",
            "expires_at": (generated + timedelta(days=7)).isoformat().replace(
                "+00:00", "Z"),
            "deployment": {"deployment": "mac_scan", "origin": "mac_scan",
                           "auth_mode": "none", "subscription_id": "none"},
            "selection": {"rule": "mac_scan_weekly_leaps_premium",
                          "origin": "mac_scan"},
            "target": {"question_id": f"{scan_id}-part-1",
                       "origin": "mac_scan", "question": "Weekly LEAPs scan."},
            "result": {"summary": "Scan."},
        })
        folder = root / "research_inbox" / "mac-leaps-scan"
        folder.mkdir(parents=True)
        (folder / f"{record['record_id']}.json").write_text(
            json.dumps(record), encoding="utf-8")
        journal_path = root / "journal.jsonl"
        main(["--input-dir", str(inputs), "--journal", str(journal_path)])

        journaled = [row["record_id"] for row in AuditJournal(
            journal_path).read() if row["record_type"] in (
                RECORD_TYPE, RUN_RECORD_TYPE)]
        self.assertEqual(sorted(journaled), [
            f"leaps-scan-run:{scan_id}", f"scan-candidate:{scan_id}:EEE"])
        from .feedback_diet import load_read_model

        # The Mac's read model has the rows with their metrics; the host's
        # file has NEXT_RUN's short rows (#416, DQ10 2026-10-30).
        feedback = load_read_model(inputs / "FEEDBACK.json")[
            "scan_candidates"]
        host = json.loads((inputs / "FEEDBACK.json").read_text(
            encoding="utf-8"))["scan_candidates"]
        self.assertEqual(feedback["scan"]["status"], "ran")
        self.assertEqual([(row["symbol"], row["thesis"]["status"])
                          for row in feedback["candidates"]],
                         [("EEE", "none")])
        order = json.loads((inputs / "NEXT_RUN.json").read_text(
            encoding="utf-8"))
        self.assertEqual([row["symbol"] for row in order["scan_candidates"]],
                         ["EEE"])
        self.assertTrue(order["scan_status"].startswith(
            f"LEAPs scan ran {generated.date().isoformat()}"))
        # Where NEXT_RUN has the section it is the host's FEEDBACK section
        # row for row, so a pointer either way finds the same names; and the
        # new_name_slot label says where to look.
        self.assertEqual(host["candidates"], order["scan_candidates"])
        self.assertEqual(host["scan"]["words"], order["scan_status"])
        self.assertEqual(host["not_shown"], 0)
        self.assertIn("FEEDBACK scan_candidates first", NEW_NAME_SLOT_LABEL)
        # NEXT_RUN's book_reconcile and fill_observations have a home in
        # FEEDBACK too, for when NEXT_RUN leaves them out over its cap.
        feedback_file = json.loads((inputs / "FEEDBACK.json").read_text(
            encoding="utf-8"))
        self.assertEqual(feedback_file["book_reconcile"],
                         order["book_reconcile"])
        self.assertEqual(feedback_file["fill_observations"],
                         order["fill_observations"])


if __name__ == "__main__":
    unittest.main()
