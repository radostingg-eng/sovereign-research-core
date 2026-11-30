"""Versioned theses: record, writer path and staleness (runtime/theses.py)."""

import copy
import json
import pathlib
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
# Operator tooling (ops/) is not part of the shared core; these tests run where it is installed.
_ops_thesis_draft = pytest.importorskip("ops.thesis_draft")
build_draft_record = _ops_thesis_draft.build_draft_record

from . import engine
from . import theses as theses_module
from .admission_policy import admit_with_quarantine, classify_error
from .audit_store import AuditJournal
from .run_host_cycle import main, validate_input
from .test_fixture_clock import frozen_clock
from .test_run_host_cycle import full_cycle_input
from .theses import (
    MAX_THESIS_NEEDED,
    NOT_SHOWN_KEY,
    RECORD_TYPE,
    next_run_block,
    payoff_thesis,
    persist_thesis_drafts,
    persist_thesis_update,
    placeholder_file,
    placeholder_text,
    render,
    thesis_status,
    version_rows,
)

CYCLE = "cycle-20260916T150000Z-qzxxthesis1"
# Journal and draft tests record theses as runs do, at one fixed instant
# (frozen_clock): before thesis_record_refusal (2026-11-02), so an ignored
# review row is warned, never refused, whatever day the suite runs.
NOW = datetime(2026, 10, 31, 12, 0, tzinfo=timezone.utc)


def update(**over):
    value = {
        "symbol": "QZXX",
        "horizon": "2029-01-19",
        "scenarios": {
            "bear": {"p": 0.25, "price": 400, "drivers": [
                {"claim": "Cloud growth slows to 20% a year",
                 "source": "https://example.com/10-q", "observed_at":
                 "2026-09-10"}]},
            "base": {"p": 0.5, "price": 600, "drivers": [
                {"claim": "Operating margin holds near 45%",
                 "source": "10-Q filed 2026-07-30", "observed_at":
                 "2026-09-10"}]},
            "bull": {"p": 0.25, "price": 850, "drivers": [
                {"claim": "AI revenue doubles by fiscal 2028",
                 "source": "https://example.com/call", "observed_at":
                 "2026-09-12"}]},
        },
        "market_contrast_note": "No edge on the base case.",
        "kill_signals": [{"signal": "Cloud growth below 25%",
                          "by": "2027-01-28"}],
        "upgrade_signals": [{"signal": "Cloud backlog above 400bn",
                             "by": "2027-01-28"}],
        "operator_views": [{"words": "it will go much higher",
                            "at": "2026-09-01",
                            "how_treated": "raises the bull case odds"}],
        "challenger": {"by": "panel", "points": ["capex outruns revenue"],
                       "unresolved": ["capex payback"]},
    }
    value.update(over)
    return value


def cycle(thesis, cycle_id=CYCLE, **over):
    data = full_cycle_input(cycle_id=cycle_id, as_of="2026-09-16T15:00:00Z",
                            thesis_update=thesis, **over)
    # Value-free like a live candidate: tests that stamp as_of with NOW run
    # after the account_data cutover (2026-10-31), which refuses account
    # values in the snapshot.
    for key in ("cash", "net_liquidation_value"):
        data.get("snapshot", {}).pop(key, None)
    return data


def admit(data, records=()):
    return admit_with_quarantine(
        data, data, validate=lambda d: validate_input(
            d, "x.json", records=list(records)))


def thesis_actions(result):
    return {a["error"]: a["action"] for a in result.quarantine_actions
            if a["code"].startswith("thesis_update")}


class _Clock(datetime):
    fixed = datetime(2026, 9, 16, 15, 30, tzinfo=timezone.utc)

    @classmethod
    def now(cls, tz=None):
        return cls.fixed


class AdmissionTests(unittest.TestCase):
    def test_p_not_summing_to_one_drops_the_section_with_a_warning(self):
        thesis = update()
        thesis["scenarios"]["bull"]["p"] = 0.4
        result = admit(cycle(thesis))
        self.assertFalse(any(e.startswith("thesis")
                             for e in result.integrity_errors))
        self.assertNotIn("thesis_update", result.data)
        self.assertEqual(thesis_actions(result), {
            "thesis_update_invalid:p_sum": "dropped:thesis_update"})
        self.assertEqual(classify_error("thesis_update_invalid:p_sum"),
                         "quality")

    def test_driver_without_source_is_dropped_and_the_rest_kept(self):
        thesis = update()
        thesis["scenarios"]["bear"]["drivers"].append(
            {"claim": "Margins compress", "observed_at": "2026-09-01"})
        result = admit(cycle(thesis))
        self.assertEqual(thesis_actions(result), {
            "thesis_update_part_dropped:/scenarios/bear/drivers/1:source":
                "dropped:thesis_update.scenarios.bear.drivers.1"})
        kept = result.data["thesis_update"]["scenarios"]["bear"]["drivers"]
        self.assertEqual([d["claim"] for d in kept],
                         ["Cloud growth slows to 20% a year"])
        again = admit(result.data)
        self.assertEqual(thesis_actions(again), {})

    def test_a_dividend_estimate_is_kept_and_a_bad_one_only_dropped(self):
        dividend = {"per_share_per_year": 3.4, "currency": "usd",
                    "ex_dates": [{"date": "2026-11-19", "per_share": 0.85}],
                    "observed_at": "2026-09-10",
                    "source": "https://example.com/dividend-declaration"}
        result = admit(cycle(update(dividend=dividend)))
        self.assertEqual(thesis_actions(result), {})
        self.assertEqual(result.data["thesis_update"]["dividend"], dividend)
        for bad, reason in (({**dividend, "source": ""}, "source"),
                            ({**dividend, "observed_at": "2026-12-01"},
                             "observed_at_future"),
                            ({"observed_at": "2026-09-10",
                              "source": "https://example.com/x"}, "amount")):
            with self.subTest(reason=reason):
                result = admit(cycle(update(dividend=bad)))
                self.assertEqual(thesis_actions(result), {
                    f"thesis_update_part_dropped:/dividend:{reason}":
                        "dropped:thesis_update.dividend"})
                self.assertIn("scenarios", result.data["thesis_update"])

    def test_the_shape_writers_read_names_the_dividend_field(self):
        from .theses import summarise

        feedback = summarise((), profile_root=self.enterContext(
            tempfile.TemporaryDirectory()))
        shape = feedback["write_shape"]["dividend"]
        self.assertEqual(
            {key for key in shape if key != "note"},
            {"ex_dates", "per_share_per_year", "yield_per_year", "currency",
             "share_class", "period", "observed_at", "source"})
        self.assertIn("dividend: required for a name that pays dividends",
                      shape["note"])
        self.assertIn("never a guess", shape["note"])
        # A yearly yield instead of an amount is a valid estimate too.
        result = admit(cycle(update(dividend={
            "yield_per_year": 0.031, "currency": "EUR",
            "observed_at": "2026-09-10",
            "source": "https://example.com/dividend-policy"})))
        self.assertEqual(thesis_actions(result), {})
        bad = admit(cycle(update(dividend={
            "yield_per_year": 3.1, "observed_at": "2026-09-10",
            "source": "https://example.com/dividend-policy"})))
        self.assertEqual(thesis_actions(bad), {
            "thesis_update_part_dropped:/dividend:yield_per_year":
                "dropped:thesis_update.dividend"})

    def test_a_scenario_with_no_sourced_driver_drops_the_section(self):
        thesis = update()
        thesis["scenarios"]["base"]["drivers"] = [
            {"claim": "Margins hold", "source": "", "observed_at":
             "2026-09-01"}]
        result = admit(cycle(thesis))
        self.assertEqual(thesis_actions(result), {
            "thesis_update_invalid:base_no_sourced_driver":
                "dropped:thesis_update"})

    def test_malformed_sections_never_refuse(self):
        private = update(market_contrast_note="Cost basis 212 on our book")
        future = update()
        future["scenarios"]["bull"]["drivers"][0]["observed_at"] = (
            "2026-12-01")
        cases = {
            "not_object": "the bull case",
            "strike": update(strike=700, sell_price=720),
            "private": private,
            "future_driver": future,
            "bad_dates": update(horizon="2026-09-01",
                                kill_signals=[{"signal": "x"}]),
            "instruction_run": update(),
        }
        for name, thesis in cases.items():
            with self.subTest(name=name):
                over = {}
                if name == "instruction_run":
                    over["order_instruction_activity"] = [
                        {"operation": "create"}]
                data = cycle(thesis, **over)
                codes = [e for e in validate_input(data, "x.json",
                                                   records=[])
                         if e.startswith("thesis")]
                self.assertTrue(codes)
                self.assertTrue(all(classify_error(code) == "quality"
                                    for code in codes))
                result = admit(data)
                self.assertFalse(any(e.startswith("thesis")
                                     for e in result.integrity_errors))
        self.assertEqual(thesis_actions(admit(cycle(update(strike=700)))), {
            "thesis_update_part_dropped:/strike:action_field":
                "dropped:thesis_update.strike"})
        # A run that creates an instruction never edits a thesis.
        self.assertIn(
            "thesis_update_invalid:same_run_as_instruction",
            validate_input(cycle(update(), order_instruction_activity=[
                {"operation": "create"}]), "x.json", records=[]))


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(frozen_clock(NOW, engine, theses_module))
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="thesis-"))
        self.addCleanup(shutil.rmtree, self.tmp)
        self.journal = AuditJournal(self.tmp / "journal.jsonl")

    def persist(self, thesis, cycle_id, as_of):
        self.journal.append(record_id=f"cycle-receipt:{cycle_id}",
                            record_type="cycle_receipt", agent="test",
                            payload={"cycle_id": cycle_id})
        data = full_cycle_input(cycle_id=cycle_id, as_of=as_of,
                                thesis_update=thesis)
        return data, persist_thesis_update(data, self.journal,
                                           {"cycle_id": cycle_id})

    def test_supersedes_chain(self):
        now = NOW
        first = "cycle-20261001T120000Z-qzxxthesis1"
        second = "cycle-20261020T120000Z-qzxxthesis2"
        self.assertEqual(self.persist(update(), first,
                                      _iso(now - timedelta(hours=2)))[1], 1)
        data, added = self.persist(update(supersedes="thesis:QZXX:v1"),
                                   second, _iso(now + timedelta(seconds=5)))
        self.assertEqual(added, 1)
        self.assertEqual(persist_thesis_update(
            data, self.journal, {"cycle_id": second}), 0)
        rows = [r for r in self.journal.read()
                if r["record_type"] == RECORD_TYPE]
        self.assertEqual([r["record_id"] for r in rows],
                         ["thesis-version:QZXX:v1", "thesis-version:QZXX:v2"])
        v1, v2 = (r["payload"] for r in rows)
        self.assertIsNone(v1["supersedes"])
        self.assertEqual((v2["version"], v2["version_id"], v2["supersedes"]),
                         (2, "thesis:QZXX:v2", "thesis:QZXX:v1"))
        self.assertEqual(rows[1]["caused_by"], [
            f"cycle-receipt:{second}", "thesis-version:QZXX:v1"])
        self.assertTrue(self.journal.validate()["valid"])
        stale_claim = cycle(update(supersedes="thesis:QZXX:v1"),
                            cycle_id="cycle-20261021T120000Z-qzxxthesis3")
        stale_claim["as_of"] = _iso(now + timedelta(minutes=1))
        self.assertIn(
            "thesis_update_part_dropped:/supersedes:supersedes_mismatch",
            validate_input(stale_claim, "x.json",
                           records=self.journal.read()))

    def test_a_version_carries_its_dividend_estimate_to_the_payoff(self):
        dividend = {"per_share_per_year": 3.4, "currency": "USD",
                    "observed_at": "2026-09-10",
                    "source": "https://example.com/dividend-policy"}
        now = NOW
        self.persist(update(dividend=dividend),
                     "cycle-20261001T120000Z-qzxxthesis1",
                     _iso(now - timedelta(hours=2)))
        [row] = [r for r in self.journal.read()
                 if r["record_type"] == RECORD_TYPE]
        self.assertEqual(row["payload"]["dividend"], dividend)
        self.assertEqual(payoff_thesis(row["payload"])["dividend"], dividend)
        self.assertIn("## Dividend estimate", render(row["payload"]))

    def test_a_draft_is_adopted_by_id(self):
        now = NOW
        draft = update()
        record, problems = build_draft_record(
            draft, worker_id="bootstrap-agent", provenance="bootstrap_agent",
            now=now - timedelta(days=1))
        self.assertEqual(problems, [])
        inbox = self.tmp / "research_inbox" / "bootstrap-agent"
        inbox.mkdir(parents=True)
        (inbox / f"{record['record_id']}.json").write_text(
            json.dumps(record), encoding="utf-8")
        self.assertEqual(persist_thesis_drafts(self.tmp, self.journal), 1)
        self.assertEqual(persist_thesis_drafts(self.tmp, self.journal), 0)
        cited = {"symbol": "QZXX", "provenance": {
            "kind": "bootstrap_agent",
            "draft_ids": [record["record_id"], "thesis-draft-invented"]}}
        data = cycle(cited, cycle_id="cycle-20261028T120000Z-qzxxadopt1")
        data["as_of"] = _iso(now + timedelta(seconds=5))
        result = admit(data, self.journal.read())
        self.assertEqual(thesis_actions(result), {
            "thesis_update_draft_dropped:1:draft_unknown:"
            "thesis-draft-invented":
                "dropped:thesis_update.provenance.draft_ids.1"})
        _data, added = self.persist(result.data["thesis_update"],
                                    "cycle-20261028T120000Z-qzxxadopt1",
                                    data["as_of"])
        self.assertEqual(added, 1)
        version = next(r for r in self.journal.read()
                       if r["record_type"] == RECORD_TYPE)
        payload = version["payload"]
        self.assertEqual(payload["provenance"]["kind"], "bootstrap_agent")
        self.assertEqual(payload["provenance"]["adopted_draft_id"],
                         record["record_id"])
        self.assertEqual(payload["scenarios"]["bull"]["price"], 850.0)
        self.assertIn(f"thesis-draft:{record['record_id']}",
                      version["caused_by"])
        unbacked = cycle({"symbol": "QZXX", **update(), "provenance": {
            "kind": "panel", "draft_ids": ["thesis-draft-invented"]}})
        unbacked["as_of"] = _iso(now + timedelta(seconds=5))
        self.assertIn(
            "thesis_update_part_dropped:/provenance/kind:kind_unbacked",
            validate_input(unbacked, "x.json", records=self.journal.read()))

    def test_executor_pass_records_renders_and_reports(self):
        inputs = self.tmp / "host_input"
        inputs.mkdir()
        journal_path = self.tmp / "audit" / "journal.jsonl"
        argv = ["--input-dir", str(inputs), "--journal", str(journal_path)]
        thesis = update()
        thesis["scenarios"]["bear"]["drivers"].append(
            {"claim": "No source", "observed_at": "2026-09-01"})
        data = cycle(thesis)
        data["market_sessions"]["observed_at"] = "2026-09-16T15:00:00Z"
        (inputs / "a.json").write_text(json.dumps(data), encoding="utf-8")
        # Placeholders where legacy notes were removed: QZXX's is adopted
        # over, QRS's waits; a legacy note is still listed.
        theses = self.tmp / "theses"
        theses.mkdir()
        for name in ("QZXX", "QRS"):
            (theses / f"{name}.md").write_text(placeholder_text(name),
                                               encoding="utf-8")
        (theses / "LEG.md").write_text("A pre-record note.\n", "utf-8")
        with patch("runtime.engine.datetime", _Clock):
            self.assertEqual(main(argv), 0)
            self.assertEqual(main(argv), 0)
        records = AuditJournal(journal_path).read()
        rows = [r for r in records if r["record_type"] == RECORD_TYPE]
        self.assertEqual([r["record_id"] for r in rows],
                         ["thesis-version:QZXX:v1"])
        payload = rows[0]["payload"]
        self.assertEqual(payload["written_at"], "2026-09-16T15:00:00Z")
        self.assertEqual(len(payload["scenarios"]["bear"]["drivers"]), 1)
        receipt = next(r["payload"] for r in records
                       if r["record_id"] == f"cycle-receipt:{CYCLE}")
        self.assertIn(
            "thesis_update_part_dropped:/scenarios/bear/drivers/1:source",
            receipt["admission_warnings"])
        rendered = (self.tmp / "theses" / "QZXX.md").read_text("utf-8")
        self.assertEqual(rendered, render(payload))
        self.assertIn("### Bull: p 0.25, price 850", rendered)
        feedback = json.loads((inputs / "FEEDBACK.json").read_text("utf-8"))
        self.assertEqual(feedback["theses"]["versions"][0]["version_id"],
                         "thesis:QZXX:v1")
        self.assertEqual(feedback["theses"]["legacy_files"], ["theses/LEG.md"])
        self.assertIn("observation_shape", feedback["theses"]["premise_outcomes"])
        self.assertIsNone(feedback["theses"]["premise_outcomes"]["calibration"][
            "confirmation_rate"])
        from .feedback_diet import load_read_model

        full_feedback = load_read_model(inputs / "FEEDBACK.json")
        self.assertIsNone(full_feedback["empirical_calibration"]["thesis_premises"][
            "confirmation_rate"])
        order = json.loads((inputs / "NEXT_RUN.json").read_text("utf-8"))
        self.assertEqual(order["theses"]["versions"][0]["version_id"],
                         "thesis:QZXX:v1")
        self.assertIn("stale", order["theses"]["versions"][0])
        # runtime/passing_strikes.py: derived this pass, the same line in
        # both files (this run read no option chain).
        line = feedback["theses"]["versions"][0]["passing_strikes"]["line"]
        self.assertIn(line, ("no chain read since 2026-09-16",
                             "not derived: thesis:QZXX:v1 is stale "
                             "(signal dated 2027-01-28 reached: Cloud growth "
                             "below 25%)"))
        self.assertEqual(order["theses"]["versions"][0]["passing_strikes"],
                         line)

    def test_committed_placeholders_say_what_the_generator_says(self):
        directory = pathlib.Path(__file__).resolve().parent.parent / "theses"
        stale = [path.name for path in sorted(directory.glob("*.md"))
                 if placeholder_file(path)
                 and path.read_text("utf-8") != placeholder_text(path.stem)]
        self.assertEqual(stale, [])

    def test_no_thesis_decision_is_recorded_by_accepted_cycle_not_adopted(self):
        inputs = self.tmp / "host_input"
        inputs.mkdir()
        journal_path = self.tmp / "audit" / "journal.jsonl"
        data = cycle(None)
        data.pop("thesis_update")
        data["thesis_decision"] = {
            "symbol": "QZXX", "verdict": "no_thesis_yet",
            "reason": "The sources do not establish a defensible scenario.",
            "revisit_at": "2026-09-17T15:00:00Z",
        }
        (inputs / "a.json").write_text(json.dumps(data), encoding="utf-8")
        argv = ["--input-dir", str(inputs), "--journal", str(journal_path)]
        with patch("runtime.engine.datetime", _Clock):
            self.assertEqual(main(argv), 0)
            self.assertEqual(main(argv), 0)
        records = AuditJournal(journal_path).read()
        decisions = theses_module.thesis_decisions(records)
        self.assertEqual(len(decisions), 1)
        self.assertEqual(decisions[0]["symbol"], "QZXX")
        self.assertEqual(theses_module.current_versions(records), {})
        feedback = json.loads((inputs / "FEEDBACK.json").read_text())
        self.assertEqual(feedback["theses"]["decisions"][0]["verdict"],
                         "no_thesis_yet")

    def test_no_thesis_defers_gap_until_revisit_or_new_evidence(self):
        from .theses import (
            persist_thesis_decision, refresh_duty, refresh_queue,
            work_order_inputs,
        )
        at = NOW
        cid = "cycle-20261031T120000Z-qqqdecision1"
        data = cycle(None, cycle_id=cid)
        data.pop("thesis_update")
        data["as_of"] = _iso(at)
        data["snapshot"]["as_of"] = _iso(at)
        data["thesis_decision"] = {
            "symbol": "QQQ", "verdict": "no_thesis_yet",
            "reason": "The draft lacks sourced business drivers.",
            "revisit_at": _iso(at + timedelta(days=2)),
        }
        self.assertEqual(persist_thesis_decision(
            data, self.journal, {"cycle_id": cid}), 1)
        self.assertEqual(persist_thesis_decision(
            data, self.journal, {"cycle_id": cid}), 0)
        inputs = work_order_inputs(self.journal.read(), now=at)
        args = dict(held=["QQQ", "AAA"], coverage=["QQQ", "AAA"])
        queue = refresh_queue(inputs, now=at, **args)
        self.assertEqual(queue[0]["status"], "deferred")
        self.assertEqual(refresh_duty(queue)["symbol"], "AAA")
        self.assertEqual(refresh_duty(refresh_queue(
            inputs, now=at.replace(tzinfo=None), **args))["symbol"], "AAA")
        block = next_run_block(inputs, now=at, **args)
        self.assertEqual(block["thesis_needed"][0]["symbol"], "AAA")
        self.assertEqual(block["thesis_needed"][1]["deferred_until"],
                         data["thesis_decision"]["revisit_at"])
        block["drafts"] = [{"symbol": "QQQ", "draft_id": "old-draft"}]
        self.assertIsNone(theses_module.review_duty(block))
        self.assertEqual(refresh_duty(refresh_queue(
            inputs, now=at + timedelta(days=2), **args))["symbol"], "QQQ")
        for changed in (
            {**inputs, "results": {"QQQ": {
                "last_results": "2026-10-31 host_reported"}}},
            {**inputs, "drafts": [{"symbol": "QQQ", "draft_id": "new-draft"}]},
            {**inputs, "versions": [{"symbol": "QQQ", "version_id": "new",
                                    "stale": True}]},
        ):
            with self.subTest(changed=changed):
                self.assertEqual(refresh_duty(refresh_queue(
                    changed, now=at, **args))["symbol"], "QQQ")

    def test_private_or_conflicting_no_thesis_decision_clears_nothing(self):
        from .theses import persist_thesis_decision
        data = cycle(None)
        data.pop("thesis_update")
        base = {"symbol": "QQQ", "verdict": "no_thesis_yet",
                "reason": "Sources are insufficient.",
                "revisit_at": "2026-09-17T15:00:00Z"}
        for change in (
            {"reason": "Our position cannot support the thesis."},
            {"revisit_at": "2026-09-15T15:00:00Z"},
            {"revisit_at": "2026-09-17T15:00:00"},
            {"verdict": "adopted"},
        ):
            data["thesis_decision"] = {**base, **change}
            self.assertEqual(persist_thesis_decision(
                data, self.journal, {"cycle_id": CYCLE}), 0)
        data["thesis_decision"] = base
        data["thesis_update"] = update()
        self.assertEqual(persist_thesis_decision(
            data, self.journal, {"cycle_id": CYCLE}), 0)
        self.assertEqual(theses_module.thesis_decisions(self.journal.read()), [])
        result = admit(data)
        self.assertFalse(result.refused)
        self.assertIn("thesis_decision_invalid:conflicting_thesis_update",
                      result.quality_warnings)


class DraftReviewTests(unittest.TestCase):
    """runtime/thesis_draft_review.py: the host's verdict on a draft."""

    def setUp(self):
        self.enterContext(frozen_clock(NOW, engine, theses_module))
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="draft-review-"))
        self.addCleanup(shutil.rmtree, self.tmp)
        self.journal = AuditJournal(self.tmp / "journal.jsonl")
        for symbol in ("QKVQ", "QZXX"):
            self.journal.append(
                record_id=f"thesis-draft:d-{symbol.lower()}",
                record_type="thesis_draft", agent="test", payload={
                    "draft_id": f"d-{symbol.lower()}", "symbol": symbol,
                    "worker_id": "bootstrap-agent", "provenance": "panel",
                    "observed_at": _iso(NOW)})
        self.as_of = _iso(NOW + timedelta(seconds=5))

    def review(self, rows, cycle_id, thesis_update=None, **over):
        data = cycle(thesis_update, cycle_id=cycle_id,
                     thesis_draft_review=rows, **over)
        if thesis_update is None:
            del data["thesis_update"]
        data["as_of"] = self.as_of
        return data

    def persist(self, data):
        from .thesis_draft_review import persist_draft_reviews

        inputs = self.tmp / "host_input"
        inputs.mkdir(exist_ok=True)
        (inputs / f"{data['cycle_id']}.json").write_text(
            json.dumps(data), encoding="utf-8")
        self.journal.append_idempotent(
            record_id=f"cycle-receipt:{data['cycle_id']}",
            record_type="cycle_receipt", agent="test",
            payload={"cycle_id": data["cycle_id"]})
        persist_thesis_update(data, self.journal,
                              {"cycle_id": data["cycle_id"]})
        return persist_draft_reviews(data, self.journal,
                                     {"cycle_id": data["cycle_id"]})

    def test_rejected_draft_then_checked_host_thesis_moves_refresh_on(self):
        from .theses import refresh_duty, refresh_queue, work_order_inputs

        cid = "cycle-20261031T120005Z-qzxxhost1"
        data = self.review(
            [{"draft_id": "d-qzxx", "verdict": "rejected",
              "reason": "The draft's drivers do not support its scenarios."}],
            cid, thesis_update=update(provenance={"kind": "host",
                                                 "draft_ids": []}))
        data["research"][0]["question"] = "QZXX results source check"
        self.assertEqual(self.persist(data), 1)
        version = theses_module.current_versions(self.journal.read())["QZXX"]
        self.assertEqual(version["provenance"]["draft_ids"], [])
        self.assertTrue(version["source_check"]["recorded"])
        self.assertEqual(version["version_id"], "thesis:QZXX:v1")
        inputs = work_order_inputs(self.journal.read(), now=NOW,
                                   profile_root=self.tmp)
        queue = refresh_queue(inputs, held=["QZXX", "QQQ"], now=NOW,
                              coverage=["QZXX", "QQQ"])
        self.assertEqual(refresh_duty(queue)["symbol"], "QQQ")
        self.assertEqual([d["symbol"] for d in inputs["drafts"]], ["QKVQ"])

    def test_unchecked_host_coverage_precedes_other_results_and_rechecks(self):
        from .theses import refresh_queue, work_order_inputs
        from .work_order import build_work_order

        data = self.review(
            None, "cycle-20261031T120005Z-unchecked",
            thesis_update=update(provenance={"kind": "host", "draft_ids": []}))
        data["research"] = []
        self.persist(data)
        records = copy.deepcopy(self.journal.read())
        # Metadata cannot hide the missing canonical read.
        for record in records:
            if record["record_type"] == "thesis_version":
                record["payload"]["source_check"] = {"recorded": True}
        now = datetime(2026, 10, 31, 23, 30, tzinfo=timezone.utc)
        inputs = work_order_inputs(records, now=now, profile_root=self.tmp)
        inputs["results"]["AAA"] = {"last_results": "2026-10-29 sec_8k"}
        args = {"held": ["AAA", "QZXX"], "now": now, "coverage": ["QZXX"]}
        queue = refresh_queue(inputs, **args)
        self.assertEqual([row["symbol"] for row in queue], ["QZXX", "AAA"])
        order = build_work_order(
            now=now, theses=inputs,
            coverage_order=["QZXX"])
        duty = next(d for d in order["duties"] if d["id"] == "thesis_refresh")
        self.assertEqual(duty["symbol"], "QZXX")
        self.assertEqual(duty["why"], "adopted, sources unchecked")
        self.assertIn("Check QZXX's thesis sources first", duty["label"])
        self.assertIn("research[].tool_calls (tool_call_id, call, nonempty "
                      "result)", duty["label"])
        self.assertIn("supersedes thesis:QZXX:v1", duty["label"])
        self.assertNotIn("draft was rejected", duty["label"])
        self.assertNotIn("rank", duty)
        self.assertEqual(order["candidates"][0]["id"], "thesis_refresh")

    def test_source_checks_use_canonical_inputs_for_every_author(self):
        from .thesis_draft_review import input_loader, unchecked_rows

        for index, kind in enumerate(("host", "panel", "bootstrap_agent")):
            name = ("AAA", "BBB", "CCC")[index]
            data = self.review(
                None, f"cycle-20261031T120005Z-{name.lower()}",
                thesis_update=update(
                    symbol=name, provenance={"kind": kind, "draft_ids": []}))
            data["research"] = []
            self.persist(data)
        records = self.journal.read()
        load = input_loader(self.tmp)
        self.assertEqual({row["symbol"] for row in unchecked_rows(records, load)},
                         {"AAA", "BBB", "CCC"})
        path = self.tmp / "host_input/cycle-20261031T120005Z-aaa.json"
        data = json.loads(path.read_text())
        data["research"] = [{
            "question": "AAA primary source check",
            "tool_calls": [{"tool_call_id": "aaa-primary", "result": "Read."}],
        }]
        path.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual({row["symbol"] for row in unchecked_rows(records, load)},
                         {"BBB", "CCC"})
        path.unlink()
        self.assertEqual({row["symbol"] for row in unchecked_rows(records, load)},
                         {"AAA", "BBB", "CCC"})

    def test_an_unchecked_adoption_is_rechecked_by_an_off_hours_duty(self):
        """QXVY 10-29 (cycle-20261029T020147Z-qxvythesis1): adopted from a
        bootstrap draft with research[0].tool_calls []; no review record,
        so the check is computed from its accepted input."""
        from ops.decision_quality import COUNT_WORDS, PER_RUN_CAP
        from .theses import recheck_duty, summarise, work_order_inputs
        from .work_order import build_work_order

        draft_id = "thesis-draft-qxvy-20261028T224911Z"
        content = update(symbol="QXVY")
        content["scenarios"]["base"]["drivers"][0]["source"] = (
            "SEC 8-K item 2.02 accession 0001463101-26-000101 exhibit 99.1; "
            "https://finance.yahoo.com/markets/stocks/articles/"
            "fixtureqxvy-nasdaq-qxvy-misses-q3-203929853.html")
        content["scenarios"]["bear"]["drivers"][0]["source"] = (
            "SEC 10-Q accession 0001463101-26-000102 (AMPTC note, MD&A); "
            "https://seia.org/research-resources/"
            "solar-market-insight-report-q3-2026/ (FEOC tables pending)")
        self.journal.append(
            record_id=f"thesis-draft:{draft_id}", record_type="thesis_draft",
            agent="test", payload={
                "draft_id": draft_id, "symbol": "QXVY",
                "worker_id": "bootstrap-agent",
                "provenance": "bootstrap_agent", "content": content,
                "observed_at": _iso(NOW)})
        adopted = self.review(None, "cycle-20261029T020147Z-qxvythesis1",
                              thesis_update={
                                  "symbol": "QXVY", "provenance": {
                                      "kind": "bootstrap_agent",
                                      "draft_ids": [draft_id]}})
        del adopted["thesis_draft_review"]
        adopted["as_of"] = _iso(NOW + timedelta(seconds=5))
        adopted["research"] = [{
            "question": "What does QXVY's post-Q3 evidence imply for its "
                        "thesis through 2029-01-19?",
            "finding": "Adopt the bootstrap draft as a working thesis. "
                       "Official filings confirm a steep revenue decline.",
            "specialist_stage_id": "agenda-thesis-review-qxvy-20261029",
            "tool_calls": []}]
        self.journal.append(
            record_id=f"cycle-receipt:{adopted['cycle_id']}",
            record_type="cycle_receipt", agent="test",
            payload={"cycle_id": adopted["cycle_id"]})
        self.assertEqual(persist_thesis_update(
            adopted, self.journal, {"cycle_id": adopted["cycle_id"]}), 1)
        (self.tmp / "host_input").mkdir()
        (self.tmp / "host_input" / f"{adopted['cycle_id']}.json").write_text(
            json.dumps(adopted), encoding="utf-8")
        now = NOW + timedelta(minutes=1)
        inputs = work_order_inputs(self.journal.read(), now=now,
                                   profile_root=self.tmp)
        duty = recheck_duty(inputs)
        self.assertEqual(
            (duty["id"], duty["status"], duty["symbol"], duty["version_id"],
             duty["draft_id"]),
            ("thesis_recheck", "due_now", "QXVY", "thesis:QXVY:v1", draft_id))
        for source in (
                "SEC accession 0001463101-26-000101",
                "SEC accession 0001463101-26-000102",
                "https://finance.yahoo.com/markets/stocks/articles/"
                "fixtureqxvy-nasdaq-qxvy-misses-q3-203929853.html",
                "https://seia.org/research-resources/"
                "solar-market-insight-report-q3-2026/"):
            self.assertIn(source, duty["sources"])
        for words in ("re-check thesis:QXVY:v1", "theses/QXVY.md",
                      "research[].tool_calls of a research row on QXVY",
                      "supersedes thesis:QXVY:v1", "corrected version"):
            self.assertIn(words, duty["label"])
        self.assertIsNone(COUNT_WORDS.search(PER_RUN_CAP.sub(
            "", duty["label"])))
        # Off-hours (a Saturday night: no other duty crowds the
        # candidates), after a due thesis_review.
        order = build_work_order(
            now=datetime(2026, 10, 31, 23, 30, tzinfo=timezone.utc),
            theses=inputs)
        ids = [d["id"] for d in order["duties"]]
        self.assertLess(ids.index("thesis_review"), ids.index("thesis_recheck"))
        ids = [c["id"] for c in order["candidates"]]
        self.assertLess(ids.index("thesis_review"), ids.index("thesis_recheck"))
        # The re-check run: re-adopts the draft and records its reads.
        recheck = self.review(None, "cycle-20261030T010000Z-qxvyrecheck1",
                              thesis_update={
                                  "symbol": "QXVY",
                                  "supersedes": "thesis:QXVY:v1",
                                  "provenance": {"kind": "bootstrap_agent",
                                                 "draft_ids": [draft_id]}})
        del recheck["thesis_draft_review"]
        recheck["as_of"] = _iso(NOW + timedelta(seconds=10))
        recheck["research"] = [{
            "question": "Do the QXVY v1 drivers hold against the filings?",
            "finding": "The 10-Q confirms the AMPTC line.",
            "tool_calls": [{"tool_call_id": "qxvy-10q", "tool": "Web",
                            "call": {"action": "open", "arguments": {
                                "url": "https://www.sec.gov/Archives/edgar/"
                                       "data/1463101/000146310126000102/"}},
                            "result": "10-Q opened"}]}]
        self.assertFalse([e for e in validate_input(
            recheck, "x.json", records=self.journal.read())
            if e.startswith("thesis_adoption")])
        self.assertEqual(self.persist(recheck), 1)
        version = next(r["payload"] for r in self.journal.read()
                       if r["record_id"] == "thesis-version:QXVY:v2")
        self.assertEqual(version["provenance"]["rechecks"], "thesis:QXVY:v1")
        records = self.journal.read()
        self.assertIsNone(recheck_duty(work_order_inputs(
            records, now=now, profile_root=self.tmp)))
        self.assertEqual(summarise(records, profile_root=self.tmp)[
            "unchecked_adoptions"], [])

    def test_next_run_and_the_duty_name_the_draft_body_path(self):
        """The host's connector cannot list research_inbox: NEXT_RUN and the
        duty label give the body's path, from the record or where it is."""
        from ops.decision_quality import COUNT_WORDS, PER_RUN_CAP
        from .theses import review_duty, work_order_inputs

        for folder, draft in (("bootstrap-agent", "d-hood"),
                              ("panel-worker", "d-qzxx")):
            (self.tmp / "research_inbox" / folder).mkdir(parents=True)
            (self.tmp / "research_inbox" / folder / f"{draft}.json"
             ).write_text("{}", encoding="utf-8")
        now = NOW
        inputs = work_order_inputs(self.journal.read(), now=now,
                                   profile_root=self.tmp)
        block = next_run_block(inputs, held=["QKVQ", "QZXX"])
        self.assertEqual({r["draft_id"]: r["path"] for r in block["drafts"]},
                         {"d-hood": "research_inbox/bootstrap-agent/d-hood.json",
                          "d-qzxx": "research_inbox/panel-worker/d-qzxx.json"})
        self.assertEqual(
            {r["draft_id"]: r["path"] for r in work_order_inputs(
                self.journal.read(), now=now)["drafts"]}["d-qzxx"],
            "research_inbox/bootstrap-agent/d-qzxx.json")
        label = review_duty({**block, "thesis_needed": [
            {"symbol": "QKVQ"}]})["label"]
        for words in ("open research_inbox/bootstrap-agent/d-hood.json;",
                      "write draft_unreadable in decision.rationale and do "
                      "not reject (the duty stays due)",
                      "as a tool call in research[].tool_calls of a research "
                      "row on QKVQ", "prose alone rejects nothing"):
            self.assertIn(words, label)
        self.assertIsNone(COUNT_WORDS.search(PER_RUN_CAP.sub("", label)))

    def test_a_rejection_in_rationale_prose_leaves_the_draft_offered(self):
        """cycle-20261029T025327Z-qwkthesis1: rejected only in prose."""
        from .theses import open_drafts, review_duty

        data = cycle(None, cycle_id="cycle-20261029T025327Z-qwkthesis1")
        del data["thesis_update"]
        data["as_of"] = self.as_of
        data["decision"]["rationale"] = (
            "Rejected draft d-hood: the repository-visible inputs contain "
            "only metadata, not the draft body or challenger points, so its "
            "sources and assumptions cannot be checked.")
        self.assertFalse([e for e in validate_input(
            data, "x.json", records=self.journal.read())
            if e.startswith(("thesis_draft_review", "thesis_adoption"))])
        self.assertEqual(self.persist(data), 0)
        records = self.journal.read()
        self.assertFalse([r for r in records
                          if r["record_type"] == "thesis_draft_review"])
        self.assertIn("d-hood", [r["draft_id"] for r in open_drafts(records)])
        duty = review_duty({"drafts": [
            {"draft_id": r["draft_id"], "symbol": r["symbol"]}
            for r in open_drafts(records)], "thesis_needed": [
                {"symbol": "QKVQ"}]})
        self.assertEqual(duty["draft_id"], "d-hood")

    def test_a_rejection_is_recorded_and_the_next_draft_offered(self):
        from .theses import open_drafts, review_duty, summarise

        rows = [{"draft_id": "d-hood", "verdict": "rejected",
                 "reason": "Bull case rests on a buyback the 10-Q cancelled."},
                {"draft_id": "d-invented", "verdict": "rejected",
                 "reason": "x"},
                {"draft_id": "d-qzxx", "verdict": "maybe", "reason": "x"}]
        data = self.review(rows, "cycle-20261029T230000Z-review1")
        result = admit(data, self.journal.read())
        warnings = {a["error"]: a["action"]
                    for a in result.quarantine_actions
                    if a["code"].startswith("thesis_draft_review")}
        self.assertEqual(warnings, {
            "thesis_draft_review_row_ignored:1:draft_unknown": "warned_only",
            "thesis_draft_review_row_ignored:2:verdict": "warned_only"})
        self.assertEqual(classify_error(next(iter(warnings))), "quality")
        self.assertFalse(result.integrity_errors)
        self.assertEqual(result.data["thesis_draft_review"], rows)
        self.assertEqual(self.persist(result.data), 1)
        self.assertEqual(self.persist(result.data), 0)
        records = self.journal.read()
        self.assertEqual([r["draft_id"] for r in open_drafts(records)],
                         ["d-qzxx"])
        duty = review_duty({"drafts": [
            {"draft_id": r["draft_id"], "symbol": r["symbol"]}
            for r in open_drafts(records)], "thesis_needed": []})
        self.assertEqual(duty["draft_id"], "d-qzxx")
        self.assertIn('"verdict": "rejected"', duty["label"])
        [verdict] = summarise(records, profile_root=self.tmp)[
            "draft_verdicts"]
        self.assertEqual(
            (verdict["draft_id"], verdict["symbol"], verdict["verdict"],
             verdict["reason"]),
            ("d-hood", "QKVQ", "rejected",
             "Bull case rests on a buyback the 10-Q cancelled."))
        # A pricing run reviews no draft.
        pricing = self.review(rows[:1], "cycle-20261029T230500Z-price1",
                              order_instruction_activity=[
                                  {"operation": "create"}])
        self.assertIn("thesis_draft_review_invalid:same_run_as_instruction",
                      validate_input(pricing, "x.json",
                                     records=self.journal.read()))

    def test_reject_is_recorded_as_rejected(self):
        """2026-10-30 QXX review wrote verdict reject. That word is the
        rejection; it is recorded, not ignored."""
        rows = [{"draft_id": "d-hood", "verdict": "reject",
                 "reason": "The draft copies market percentiles."}]
        data = self.review(rows, "cycle-20261030T100004Z-review1")
        result = admit(data, self.journal.read())
        self.assertFalse([item for item in result.quarantine_actions
                          if item["code"].startswith(
                              "thesis_draft_review_row_ignored")])
        self.assertEqual(self.persist(result.data), 1)
        recorded = [row["payload"] for row in self.journal.read()
                    if row["record_type"] == "thesis_draft_review"]
        self.assertEqual(recorded[0]["verdict"], "rejected")
        self.assertEqual(classify_error(
            "thesis_draft_review_row_ignored:0:verdict", data), "quality")

    def test_an_ignored_review_refuses_only_while_the_revision_is_active(self):
        from runtime.thesis_record_refusal import thesis_record_refusal_applies

        code = "thesis_draft_review_row_ignored:0:verdict"
        before = {"as_of": "2026-10-31T12:00:00Z"}
        after = {"as_of": "2026-11-03T12:00:00Z"}
        self.assertFalse(thesis_record_refusal_applies(before))
        self.assertEqual(classify_error(code, before), "quality")
        self.assertTrue(thesis_record_refusal_applies(after))
        self.assertEqual(classify_error(code, after), "integrity")
        self.assertEqual(classify_error(
            "thesis_update_invalid:scenarios", after), "integrity")

    def test_an_adoption_records_whether_its_run_checked_a_source(self):
        """QXVY 10-29: adopted with research.tool_calls []. Warned only,
        recorded with source_check none and listed in FEEDBACK."""
        from .thesis_draft_review import cited_sources, source_check
        from .theses import summarise

        row = {"draft_id": "d-qzxx", "verdict": "adopted",
               "reason": "Sources check out against the 10-Q."}
        alone = self.review([row], "cycle-20261029T231000Z-adopt0")
        self.assertIn("thesis_draft_review_row_ignored:0:adopted_not_cited",
                      validate_input(alone, "x.json",
                                     records=self.journal.read()))
        cited = {"symbol": "QZXX", **update(), "provenance": {
            "kind": "panel", "draft_ids": ["d-qzxx"]}}
        unchecked = self.review([], "cycle-20261029T231500Z-adopt1",
                                thesis_update=cited)
        result = admit(unchecked, self.journal.read())
        self.assertEqual(
            {(a["error"], a["action"]) for a in result.quarantine_actions
             if a["code"] == "thesis_adoption_unchecked"},
            {("thesis_adoption_unchecked:d-qzxx", "warned_only")})
        self.assertFalse(result.integrity_errors)
        self.assertEqual(self.persist(result.data), 1)
        record = self.journal.read()[-1]["payload"]
        self.assertEqual(
            (record["verdict"], record["version_id"], record["reason"],
             record["source_check"]["recorded"]),
            ("adopted", "thesis:QZXX:v1", None, False))
        feedback = summarise(self.journal.read(), profile_root=self.tmp)
        self.assertEqual(feedback["unchecked_adoptions"], [
            "thesis:QZXX:v1 adopted draft d-qzxx without a recorded source "
            "check: re-check its cited sources (NEXT_RUN duty thesis_recheck)"
        ])
        self.assertEqual(feedback["draft_verdicts"][0]["source_check"],
                         "none")
        # The next version adopts it after opening the filing.
        checked = self.review([row], "cycle-20261029T232000Z-adopt2",
                              thesis_update={**cited,
                                             "supersedes": "thesis:QZXX:v1"})
        checked["as_of"] = _iso(NOW + timedelta(seconds=10))
        checked["research"] = [{
            "question": "Do the QZXX draft's drivers hold?",
            "finding": "The 10-Q confirms the margin line.",
            "tool_calls": [{"tool_call_id": "qzxx-10q", "tool": "Web",
                            "result": "10-Q opened"}]}]
        self.assertFalse([e for e in validate_input(
            checked, "x.json", records=self.journal.read())
            if e.startswith(("thesis_draft_review", "thesis_adoption"))])
        self.assertEqual(self.persist(checked), 1)
        record = self.journal.read()[-1]["payload"]
        self.assertEqual(
            (record["version_id"], record["reason"], record["source_check"]),
            ("thesis:QZXX:v2", row["reason"],
             {"recorded": True, "tool_calls": 1, "via": "thesis_research",
              "tool_call_ids": ["qzxx-10q"]}))
        feedback = summarise(self.journal.read(), profile_root=self.tmp)
        self.assertEqual(feedback["unchecked_adoptions"], [])
        self.assertEqual(
            [(v["version_id"], v["source_check"], v["reason"])
             for v in feedback["draft_verdicts"]],
            [("thesis:QZXX:v2", "recorded", row["reason"]),
             ("thesis:QZXX:v1", "none", None)])
        # A call reaching a source the draft cites counts too.
        reached = {"evidence_calls": [{"call": {
            "tool_call_id": "open-call", "result": "transcript",
            "call": {"action": "open",
                     "arguments": {"url": "https://example.com/call"}}}}]}
        self.assertEqual(source_check(reached, "ZZZ",
                                      cited_sources(update()))["via"],
                         "cited_sources")


def _iso(value):
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _record(record_id, record_type, payload, created_at):
    return {"record_id": record_id, "record_type": record_type,
            "created_at": created_at, "payload": payload, "caused_by": []}


class StalenessTests(unittest.TestCase):
    version = {"symbol": "QZXX", "version": 1, "version_id": "thesis:QZXX:v1",
               "written_at": "2026-10-20T12:00:00Z", "horizon": "2029-01-19",
               "scenarios": {"bear": {"p": 0.25, "price": 400},
                             "base": {"p": 0.5, "price": 600},
                             "bull": {"p": 0.25, "price": 850}}}

    def journal(self, *extra):
        return [
            _record("thesis-version:QZXX:v1", RECORD_TYPE, self.version,
                    "2026-10-20T12:00:01Z"),
            _record("opportunity-event:qzxx-1", "opportunity_event", {
                "identity": {"instrument": "qzxx"},
                "research_state": {"review_triggers": [{
                    "status": "active",
                    "condition": "FixtureQzxx reports fiscal Q1 results on "
                                 "October 28, 2026."}]}},
                "2026-10-10T09:00:00Z"),
            *extra,
        ]

    def rows(self, records, when):
        return {row["symbol"]: row for row in version_rows(records,
                                                           now=when)}

    def test_stale_after_a_newer_results_date(self):
        before = self.rows(self.journal(), datetime(
            2026, 10, 27, tzinfo=timezone.utc))["QZXX"]
        self.assertEqual((before["stale"], before["reason"]), (False, None))
        after = self.rows(self.journal(), datetime(
            2026, 10, 29, tzinfo=timezone.utc))["QZXX"]
        self.assertTrue(after["stale"])
        self.assertEqual(after["reason"],
                         "results 2026-10-28 (idea_trigger) after "
                         "written 2026-10-20")
        self.assertEqual(after["last_results"], "2026-10-28 idea_trigger")
        rewritten = dict(self.version, written_at="2026-10-29T08:00:00Z")
        status = thesis_status(
            rewritten, now=datetime(2026, 10, 30, tzinfo=timezone.utc),
            results=[(datetime(2026, 10, 28, 21, tzinfo=timezone.utc),
                      "idea_trigger")])
        self.assertFalse(status["stale"])
        signalled = dict(rewritten, kill_signals=[
            {"signal": "Cloud growth below 25%", "by": "2027-01-28"}])
        status = thesis_status(signalled, now=datetime(
            2027, 1, 29, tzinfo=timezone.utc))
        self.assertEqual(status["reason"], "signal dated 2027-01-28 "
                         "reached: Cloud growth below 25%")

    def test_stale_when_a_price_leaves_the_band(self):
        price = _record("forecast:qzxx-price", "forecast_registered", {
            "forecast_id": "qzxx-price", "metric": {
                "name": "instrument_price", "baseline_value": 380.5,
                "baseline_observed_at": "2026-10-22T15:00:00Z",
                "source": {"instrument_ref": "QZXX"}}},
            "2026-10-22T15:00:01Z")
        row = self.rows(self.journal(price), datetime(
            2026, 10, 23, tzinfo=timezone.utc))["QZXX"]
        self.assertTrue(row["stale"])
        self.assertIn("price 380.5 on 2026-10-22 outside", row["reason"])

    def test_thesis_needed_ranks_held_names_by_exposure_then_event(self):
        block = next_run_block(
            {"versions": [{"symbol": "QKVQ", "version_id": "thesis:QKVQ:v1",
                           "written_at": "2026-10-29T08:00:00Z",
                           "stale": False, "reason": None}],
             "results": {"QWJJ": {"next_results": "2026-10-29 idea_trigger"},
                         "QZJ": {"next_results": "2027-01-27 ir_calendar"}}},
            held=["QZXX", "QKVQ", "QWJJ", "QZJ", "QVZZ"],
            premium_hints=[{"type": "covered_call_capacity",
                            "underlying": "QZXX"},
                           {"type": "covered_call_capacity",
                            "underlying": "QWJJ"}],
            risk_flags=[{"type": "concentration", "underlying": "QZXX"},
                        {"type": "early_assignment_risk",
                         "underlying": "QZJ"}])
        self.assertEqual(
            [(row["symbol"], row["why"]) for row in block["thesis_needed"]],
            [("QZXX", "no thesis"), ("QWJJ", "no thesis"),
             ("QZJ", "no thesis"), ("QVZZ", "no thesis")])
        self.assertEqual(block["versions"][0]["version_id"],
                         "thesis:QKVQ:v1")


    def test_thesis_needed_ranks_results_urgency_before_the_alphabet(self):
        """2026-10-30 07:10Z: with next_results mostly unknown the 15-row
        cut was alphabetical and left out two held names that reported the
        day before (DQ11: refresh within 5 trading days). Synthetic
        names, results words only."""
        now = datetime(2026, 10, 30, 11, 10, tzinfo=timezone.utc)  # Fri
        filler = [f"A{chr(65 + i)}{chr(65 + i)}" for i in range(16)]
        stale_results = ("results 2026-10-28 (sec_8k) after written "
                         "2026-10-20")
        block = next_run_block(
            {"versions": [
                # Older than its last results: refresh due like no thesis.
                {"symbol": "VVV", "version_id": "thesis:VVV:v1",
                 "written_at": "2026-10-20T08:00:00Z", "stale": True,
                 "reason": stale_results},
                # Written after its results, stale for its band: not.
                {"symbol": "WWW", "version_id": "thesis:WWW:v2",
                 "written_at": "2026-10-29T23:00:00Z", "stale": True,
                 "reason": "price 9 on 2026-10-30 outside the bear to bull "
                           "band 10 to 20"}],
             "results": {
                 "ZZZ": {"last_results": "2026-10-29 sec_8k"},
                 "VVV": {"last_results": "2026-10-28 sec_8k"},
                 "WWW": {"last_results": "2026-10-29 sec_8k"},
                 # Seven trading days ago: its refresh was due 10-28,
                 # before DQ11's first day, so it waits with the rest.
                 "XXX": {"last_results": "2026-10-21 sec_8k"},
                 # Three trading days ahead, and one far off.
                 "YYY": {"next_results": "2026-11-04 ir_calendar"},
                 "UUU": {"next_results": "2026-12-15 ir_calendar"}}},
            held=[*filler, "ZZZ", "VVV", "WWW", "XXX", "YYY", "UUU", "CCC"],
            risk_flags=[{"type": "concentration", "underlying": "CCC"}],
            now=now)
        symbols = [row["symbol"] for row in block["thesis_needed"]]
        self.assertEqual(len(symbols), MAX_THESIS_NEEDED)
        # A results event on or after 2026-10-29 (ZZZ) before a
        # concentration flag, then an older refresh due (VVV), then
        # results in 3 trading days.
        self.assertEqual(symbols[:4], ["ZZZ", "CCC", "VVV", "YYY"])
        self.assertEqual(symbols[4:],
                         ["UUU", *filler[:MAX_THESIS_NEEDED - 5]])
        self.assertEqual(block[NOT_SHOWN_KEY], 23 - MAX_THESIS_NEEDED)
        for name in ("WWW", "XXX"):
            self.assertNotIn(name, symbols)
        # The host's file keeps the count (runtime/next_run_diet.py).
        from .next_run_diet import host_view
        self.assertEqual(host_view({"theses": block})["theses"][NOT_SHOWN_KEY],
                         23 - MAX_THESIS_NEEDED)
        # Without the urgency those two were cut for the alphabet.
        plain = next_run_block(
            {"results": {"ZZZ": {"last_results": "2026-10-29 sec_8k"},
                         "YYY": {"next_results": "2026-11-04 ir_calendar"}}},
            held=[*filler, "ZZZ", "YYY"])
        self.assertNotIn("ZZZ", [row["symbol"]
                                 for row in plain["thesis_needed"]])
        # Results in 3 trading days rank ahead of none; uncut, no count.
        short = next_run_block(
            {"results": {"YYY": {"next_results": "2026-11-04 ir_calendar"}}},
            held=["AAA", "YYY"], now=now)
        self.assertEqual([row["symbol"] for row in short["thesis_needed"]],
                         ["YYY", "AAA"])
        self.assertNotIn(NOT_SHOWN_KEY, short)

    def test_an_overdue_refresh_stays_first_and_is_never_cut(self):
        """Replayed at 2026-11-06, two held names that reported on 10-29
        and were never refreshed fell past their 5th trading day (11-05)
        into the alphabetical rest and out of the 15 rows. Overdue is more
        urgent: first, oldest deadline first, never cut, and every row
        carries the deadline facts the host reasons its order from.
        Synthetic names, results words only."""
        from ops import decision_quality, thesis_targets

        from .next_run_diet import guide, host_view
        from .theses import (
            OVERDUE_KEY, REFRESH_SINCE, REFRESH_TRADING_DAYS,
            SOON_TRADING_DAYS)

        # The windows are the gates' and the panels', not a judgement.
        self.assertEqual(REFRESH_TRADING_DAYS,
                         decision_quality.REFRESH_TRADING_DAYS)
        self.assertEqual(REFRESH_TRADING_DAYS,
                         thesis_targets.NEAR_BEHIND_TRADING_DAYS)
        self.assertEqual(SOON_TRADING_DAYS,
                         thesis_targets.NEAR_AHEAD_TRADING_DAYS)
        self.assertEqual(REFRESH_SINCE, decision_quality.DQ_START)
        now = datetime(2026, 11, 6, 15, 0, tzinfo=timezone.utc)  # Fri
        filler = [f"A{chr(65 + i)}{chr(65 + i)}" for i in range(16)]
        results = {
            # Due 11-05 (10-29 plus 5 trading days), one day past.
            "ZZZ": {"last_results": "2026-10-29 sec_8k"},
            "VVV": {"last_results": "2026-10-29 ir_calendar"},
            # Due 11-03: the oldest deadline leads.
            "WWW": {"last_results": "2026-10-27 sec_8k"},
            # Due 11-11, still open; results in 3 trading days.
            "RRR": {"last_results": "2026-11-04 sec_8k"},
            "SSS": {"next_results": "2026-11-11 ir_calendar"},
        }
        stale = {"symbol": "VVV", "version_id": "thesis:VVV:v1",
                 "written_at": "2026-10-20T08:00:00Z", "stale": True,
                 "reason": "results 2026-10-29 (ir_calendar) after "
                           "written 2026-10-20"}
        block = next_run_block(
            {"versions": [stale], "results": results},
            held=[*filler, "ZZZ", "VVV", "WWW", "RRR", "SSS", "CCC"],
            risk_flags=[{"type": "concentration", "underlying": "CCC"}],
            now=now)
        rows = block["thesis_needed"]
        symbols = [row["symbol"] for row in rows]
        self.assertEqual(symbols[:6], ["WWW", "VVV", "ZZZ", "RRR", "CCC",
                                       "SSS"])
        self.assertEqual(len(symbols), MAX_THESIS_NEEDED)
        self.assertEqual(block[NOT_SHOWN_KEY], 22 - MAX_THESIS_NEEDED)
        facts = {row["symbol"]: {key: row[key] for key in (
            "refresh_due_by", OVERDUE_KEY, "results_in_trading_days")
            if key in row} for row in rows}
        self.assertEqual(facts["WWW"], {"refresh_due_by": "2026-11-03",
                                        OVERDUE_KEY: 3})
        self.assertEqual(facts["ZZZ"], {"refresh_due_by": "2026-11-05",
                                        OVERDUE_KEY: 1})
        self.assertEqual(facts["VVV"], facts["ZZZ"])
        self.assertEqual(facts["RRR"], {"refresh_due_by": "2026-11-11"})
        self.assertEqual(facts["SSS"], {"results_in_trading_days": 3})
        self.assertEqual(facts["CCC"], {})
        # The host's file keeps the facts, and the guide says to reason
        # the order from them.
        host = host_view({"theses": block})["theses"]["thesis_needed"]
        self.assertEqual(host[0]["refresh_due_by"], "2026-11-03")
        self.assertEqual(host[0][OVERDUE_KEY], 3)
        for word in ("refresh_due_by", OVERDUE_KEY,
                     "results_in_trading_days", "never cut"):
            self.assertIn(word, guide()["theses"])
        # More overdue names than the cap: every one is shown.
        overdue = [f"Z{chr(65 + i)}{chr(65 + i)}" for i in range(17)]
        many = next_run_block(
            {"results": {name: {"last_results": "2026-10-29 sec_8k"}
                         for name in overdue}},
            held=[*filler, *overdue], now=now)
        self.assertEqual([row["symbol"] for row in many["thesis_needed"]],
                         overdue)
        self.assertEqual(many[NOT_SHOWN_KEY], len(filler))

    def test_a_waiting_draft_is_a_due_review_duty_for_the_neediest_name(self):
        from .theses import review_duty
        from .work_order import build_work_order
        self.assertIsNone(review_duty({"drafts": [], "thesis_needed": []}))
        drafts = [{"draft_id": "thesis-draft-hood-1", "symbol": "QKVQ"},
                  {"draft_id": "thesis-draft-qzxx-1", "symbol": "QZXX"}]
        duty = review_duty({"drafts": drafts, "thesis_needed": [
            {"symbol": "QZXX"}, {"symbol": "QKVQ"}]})
        self.assertEqual((duty["symbol"], duty["draft_id"], duty["status"]),
                         ("QZXX", "thesis-draft-qzxx-1", "due_now"))
        self.assertNotIn("strike ", duty["label"].replace(
            "sell price or strike", ""))
        order = build_work_order(
            now=datetime(2026, 10, 28, 23, 30, tzinfo=timezone.utc),
            theses={"versions": [], "results": {}, "drafts": drafts})
        self.assertIn("thesis_review", [d["id"] for d in order["duties"]])
        self.assertIn("thesis_review", [c["id"] for c in order["candidates"]])
        empty = build_work_order(
            now=datetime(2026, 10, 28, 23, 30, tzinfo=timezone.utc),
            theses={"versions": [], "results": {}, "drafts": []})
        self.assertNotIn("thesis_review", [d["id"] for d in empty["duties"]])

    def test_refresh_queue_takes_results_names_in_thesis_needed_order(self):
        """DQ11: a held name overdue or refresh due after results, or with
        results in the next 2 trading days and no current thesis, is
        thesis_refresh work, an overdue one first; results 3 trading days
        out, a window that closed before DQ11's first day or a current
        version are not. Synthetic names, results words only."""
        from .theses import refresh_duty, refresh_queue
        now = datetime(2026, 10, 30, 9, 10, tzinfo=timezone.utc)  # Fri
        inputs = {
            "versions": [
                {"symbol": "VVV", "version_id": "thesis:VVV:v1",
                 "stale": True,
                 "reason": "results 2026-10-28 (sec_8k) after written "
                           "2026-10-20"},
                {"symbol": "CUR", "version_id": "thesis:CUR:v2",
                 "stale": False, "reason": None}],
            "results": {
                "ZZZ": {"last_results": "2026-10-29 sec_8k"},
                "VVV": {"last_results": "2026-10-28 sec_8k"},
                # Due 10-29, DQ11's first day, and passed: overdue.
                "OLD": {"last_results": "2026-10-22 sec_8k"},
                # Due 10-28, before thesis-first: not refresh work.
                "PAST": {"last_results": "2026-10-21 sec_8k"},
                "PRE": {"next_results": "2026-11-02 ir_calendar"},
                "FAR": {"next_results": "2026-11-04 ir_calendar"},
                "CUR": {"next_results": "2026-11-02 ir_calendar"}}}
        held = ["ZZZ", "VVV", "OLD", "PAST", "PRE", "FAR", "CUR", "AAA"]
        queue = refresh_queue(inputs, held=held, now=now)
        self.assertEqual(queue, [
            {"symbol": "OLD", "by": "2026-10-29",
             "why": "results 2026-10-22 sec_8k came, no thesis, overdue"},
            {"symbol": "ZZZ", "by": "2026-11-05",
             "why": "results 2026-10-29 sec_8k came, no thesis"},
            {"symbol": "VVV", "by": "2026-11-04",
             "why": "results 2026-10-28 sec_8k came, thesis:VVV:v1 is "
                    "older"},
            {"symbol": "PRE", "by": "2026-11-02",
             "why": "results 2026-11-02 ir_calendar ahead, no thesis"}])
        duty = refresh_duty(queue)
        self.assertEqual(
            (duty["id"], duty["status"], duty["symbol"], duty["by"],
             duty["then"]),
            ("thesis_refresh", "due_now", "OLD", "2026-10-29",
             ["ZZZ", "VVV", "PRE"]))
        self.assertIsNone(refresh_duty([]))
        self.assertEqual(refresh_queue(inputs, held=held, now=None), [])

    def test_gate_names_with_a_draft_lead_and_carry_sources(self):
        """DQ11 events on or after 2026-10-29, a draft before none, then a
        coverage-list name with no thesis, before an older refresh. The
        duty carries the path and public refs. No rank is published."""
        from .theses import (
            COVERAGE_BY, next_run_block, refresh_duty, refresh_queue)

        now = datetime(2026, 10, 30, 9, 10, tzinfo=timezone.utc)
        inputs = {
            "versions": [],
            "results": {
                "QYZW": {"last_results": "2026-10-27 sec_8k"},
                "QQY": {"last_results": "2026-10-29 ir_calendar"},
                "QWQQ": {"last_results": "2026-10-29 sec_8k"},
                "QYY": {"last_results": "2026-10-29 ir_calendar"},
                "QYKX": {"last_results": "2026-10-21 sec_8k"},
            },
            "drafts": [
                {"symbol": "QWQQ", "draft_id": "thesis-draft-qwqq-1",
                 "path": "research_inbox/x/thesis-draft-qwqq-1.json",
                 "sources": ["https://example.com/qwqq"]},
                {"symbol": "QQY", "draft_id": "thesis-draft-vow-1",
                 "path": "research_inbox/x/thesis-draft-vow-1.json",
                 "sources": ["https://example.com/vow"]},
            ],
            "result_refs": {
                "QYY": ["https://example.com/ads"],
                "QQY": ["https://example.com/qqy-results"],
                "QYKX": ["0001628280-26-066700"],
            },
            "rejections": {
                "QQY": "market quantiles, not a fundamental driver",
                "QYKX": "Class C distribution not in the scenario prices"},
        }
        held = ["QYZW", "QQY", "QWQQ", "QYY", "QYKX"]
        coverage = ["QZXX", "QJQV", "QWK", "QYKX", "QQY"]
        queue = refresh_queue(inputs, held=held, now=now, coverage=coverage)
        self.assertEqual([row["symbol"] for row in queue],
                         ["QQY", "QWQQ", "QYY", "QYKX", "QYZW"])
        self.assertEqual(queue[3]["by"], COVERAGE_BY)
        duty = refresh_duty(queue, inputs)
        self.assertEqual(duty["symbol"], "QQY")
        self.assertIn("research_inbox/x/thesis-draft-vow-1.json",
                      duty["label"])
        self.assertIn("thesis-draft-vow-1", duty["label"])
        self.assertIn("earlier draft, not this one", duty["label"])
        self.assertNotIn("do not re-adopt", duty["label"])
        self.assertIn("prose records neither outcome", duty["label"])
        self.assertEqual(duty["sources"][:2], [
            "https://example.com/qqy-results", "https://example.com/vow"])
        self.assertNotIn("rank", duty)
        self.assertNotIn("coverage", duty)
        block = next_run_block(inputs, held=held, now=now, coverage=coverage)
        self.assertEqual(block["thesis_needed"][0]["symbol"], "QQY")
        self.assertNotIn("coverage", block)
        self.assertNotIn("result_refs", block)
        meta = refresh_duty(
            [row for row in queue if row["symbol"] == "QYKX"], inputs)
        self.assertIn("do not re-adopt", meta["label"])
        self.assertEqual(meta["prior_rejection"],
                         "Class C distribution not in the scenario prices")
        self.assertIn("0001628280-26-066700", meta["sources"])

if __name__ == "__main__":
    unittest.main()


class ShareClassSpellingTests(unittest.TestCase):
    def test_a_dotted_held_name_matches_its_spaced_thesis(self):
        """#932: snapshots held QJZ.B, the thesis was QJZ B, and NEXT_RUN
        asked for the existing thesis on every run."""
        versions = [{"symbol": "QJZ B", "version_id": "thesis:QJZ.B:v3",
                     "stale": False}]
        for held in ("QJZ.B", "QJZ-B", "QJZ B"):
            self.assertEqual(theses_module.thesis_needed(
                [held], versions=versions), [], held)
        self.assertEqual([row["symbol"] for row in theses_module.thesis_needed(
            ["QJZ.B"], versions=[])], ["QJZ B"])
