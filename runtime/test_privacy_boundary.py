"""runtime.privacy_boundary: the field-path policy by record type, the
journal and feedback integrity check, the git-history scan and the worker
packet guard. Every account value, symbol and identifier below is invented."""

import json
import os
import subprocess
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from runtime import privacy_boundary as pbd
from runtime.integrity import check_privacy_boundary
from runtime.theses import placeholder_text

ROOT = Path(__file__).resolve().parent.parent
AFTER = "2026-11-02T10:00:00Z"
BEFORE = "2026-10-20T10:00:00Z"


def snapshot():
    return {
        "attestation_schema_version": 2,
        "cash_pct": 7.5,
        "position_count": 4,
        "positions": [{"symbol": "QRS", "asset_class": "STK", "side": "long",
                       "weight_pct": 12.5}],
        "open_orders": [{"order_id": "o-1", "symbol": "QRS", "side": "SELL",
                         "order_type": "LMT", "status": "Submitted",
                         "quantity": 1}],
        "trades": [{"trade_id": "t-1", "symbol": "QRS", "side": "SELL",
                    "quantity": 2, "trade_time": "2026-10-01T15:00:00Z"}],
        "order_instructions": [{"instruction_id": "i-1", "quantity": 1,
                                "limit_price": 2.15}],
    }


def stage(output, *, created_at=AFTER, record_type="cycle_stage",
          record_id="rec-1"):
    return {"record_id": record_id, "record_type": record_type,
            "created_at": created_at,
            "payload": {"stage_id": "portfolio", "output": output}}


def verdicts(hits):
    return Counter((hit.verdict, hit.category) for hit in hits)


class PolicyTests(unittest.TestCase):
    def test_documented_exceptions_are_allowed_where_listed(self):
        hits = pbd.scan_document("journal:cycle_stage", stage({
            "snapshot": snapshot(),
            "ex_ante_snapshot": {"portfolio": snapshot()},
            "instruction": {"quantity": 1, "limit_price": 2.15},
        }))
        self.assertEqual(pbd.violations(hits), [])
        self.assertEqual(verdicts(hits), Counter({
            (pbd.ALLOWED, pbd.CASH_PCT): 2,
            (pbd.ALLOWED, pbd.POSITION_COUNT): 2,
            (pbd.ALLOWED, pbd.WEIGHT_PCT): 2,
            (pbd.ALLOWED, pbd.ORDER_TRADE_COUNT): 4,
            (pbd.ALLOWED, pbd.INSTRUCTION_TERMS): 6,
        }))

    def test_prohibited_fields_are_flagged_by_category(self):
        raw = snapshot()
        raw["net_liquidation_value"] = 250000
        raw["cash"] = 12000
        raw["positions"][0]["quantity"] = 300
        raw["positions"][0]["market_value"] = 9000
        hits = pbd.scan_document("journal:cycle_stage", stage({
            "ex_ante_snapshot": {"portfolio": raw},
            "account_summary": {"unrealized_pnl": -410, "account_id": "U1234567"},
            "note": "token ghp_" + "a" * 30,
        }))
        bad = Counter(hit.category for hit in pbd.violations(hits)
                      if hit.verdict == pbd.PROHIBITED)
        self.assertEqual(bad, Counter({
            pbd.NAV: 1, pbd.MONETARY_CASH: 1, pbd.POSITION_SIZE: 2,
            pbd.PNL: 1, pbd.ACCOUNT_IDENTIFIER: 1, pbd.CREDENTIAL: 1,
        }))
        for hit in hits:
            self.assertNotIn("250000", hit.pointer)

    def test_an_exception_outside_its_listed_paths_is_a_violation(self):
        hits = pbd.scan_document("journal:cycle_stage", stage(
            {"specialist_notes": {"cash_pct": 7.5}}))
        self.assertEqual(verdicts(hits), Counter({
            (pbd.UNLISTED, pbd.CASH_PCT): 1}))

    def test_lifecycle_exception_keeps_order_counts_not_position_reads(self):
        order = {"tool": "get account orders", "result": {"quantity": 1}}
        raw = {"tool": "get_account_positions",
               "result": {"positions": [{"conid": 111, "position": 2}]}}
        document = {"instruction_lifecycle_updates": [
            {"evidence": [order, raw]}]}
        hits = pbd.scan_document("host_candidate", document)
        self.assertIn((pbd.ALLOWED, pbd.ORDER_TRADE_COUNT), verdicts(hits))
        self.assertIn((pbd.PROHIBITED, pbd.POSITION_SIZE), verdicts(hits))
        projection = {"tool": "get_account_positions", "result": {
            "contract_id": "111", "presence": "present",
            "observed_at": AFTER, "raw_sha256": "a" * 64}}
        document["instruction_lifecycle_updates"][0]["evidence"][1] = projection
        self.assertEqual(pbd.violations(
            pbd.scan_document("host_candidate", document)), [])

    def test_exceptions_in_a_worker_record_are_unauthorized(self):
        record = stage({"snapshot": snapshot()},
                       record_type="worker_research_projection")
        hits = pbd.scan_document(pbd.journal_kind(record), record)
        self.assertTrue(hits)
        self.assertEqual({hit.verdict for hit in hits}, {pbd.UNAUTHORIZED})
        hits = pbd.scan_document("research_inbox", {"result": {
            "summary": "x", "weight_pct": 3.0}})
        self.assertEqual(verdicts(hits), Counter({
            (pbd.UNAUTHORIZED, pbd.WEIGHT_PCT): 1}))

    def test_semantic_candidate_rows_named_by_kind_are_attested(self):
        candidate = {"evidence_calls": [
            {"kind": "portfolio_attestation", "action": "get_account_positions",
             "result": {"cash_pct": 7.5, "position_count": 4,
                        "positions": [{"symbol": "QRS", "weight_pct": 12.5}]}},
            {"kind": "account_orders", "result": [{"quantity": 1}]},
            {"kind": "saved_instructions",
             "result": {"instructions": [{"quantity": 1,
                                          "limit_price": 2.15}]}},
        ]}
        hits = pbd.scan_document("host_candidate", candidate)
        self.assertEqual(pbd.violations(hits), [])
        self.assertEqual(len(hits), 6)

    def test_zero_placeholders_are_not_data(self):
        hits = pbd.scan_document("feedback", {"semantic_expected_input_shape": {
            "snapshot": {"net_liquidation_value": 0, "cash": 0,
                         "cash_pct": 0}}})
        self.assertEqual(hits, [])

    def test_example_blocks_may_show_exceptions_but_not_nav(self):
        hits = pbd.scan_document("feedback", {
            "expected_input_shape": {"snapshot": snapshot()}})
        self.assertEqual(Counter(hit.verdict for hit in hits),
                         Counter({pbd.ALLOWED: 7}))
        # The synthetic raw example FEEDBACK showed until 2026-10-28.
        hits = pbd.scan_document("feedback", {
            "semantic_expected_input_shape": {
                "snapshot": {"net_liquidation_value": 1000},
                "evidence_calls": [{"producer": "portfolio",
                                    "result": {"cash": 10}}]}})
        self.assertEqual(verdicts(hits), Counter({
            (pbd.PROHIBITED, pbd.NAV): 1,
            (pbd.PROHIBITED, pbd.MONETARY_CASH): 1}))

    def test_report_text(self):
        hits = pbd.scan_text("ok line\nNLV is now 250,000\n"
                             "account U1234567\nweight_pct 12.5\n")
        self.assertEqual(verdicts(hits), Counter({
            (pbd.PROHIBITED, pbd.NAV): 1,
            (pbd.PROHIBITED, pbd.ACCOUNT_IDENTIFIER): 1,
            (pbd.UNAUTHORIZED, pbd.WEIGHT_PCT): 1,
        }))

    def test_thesis_text_flags_the_account_not_the_company(self):
        hits = pbd.scan_thesis_text(
            "# QRS - Ongoing Portfolio Thesis\n- Shares: 120\n"
            "- Share market value: ~$4.9K\n- Average share cost: ~$41.5\n"
            "- Unrealized share P&L: approximately -$900\n"
            "We are short 3 QRS puts.\n"
            "The operator's 120 shares are not for sale.\n"
            "Cash and cash equivalents fell from $634 million to $435 "
            "million.\n"
            "- Our cash balance fell 31% (source: https://example.invalid/q; "
            "observed 2026-10-28)\n"
            "Unrealized losses on commodity derivative positions widened.\n"
            "A warrant covers up to 1,693,745 shares at $200.93.\n")
        self.assertEqual(verdicts(hits), Counter({
            (pbd.PROHIBITED, pbd.POSITION_SIZE): 5,
            (pbd.PROHIBITED, pbd.PNL): 1,
        }))
        self.assertEqual([hit.pointer for hit in hits],
                         [f"/line/{n}" for n in range(2, 8)])

    def test_records_flag_unsourced_holdings_at_their_file_line(self):
        record = json.dumps({
            "claims": [{"claim": "Our cash balance fell to $435 million.",
                        "quote": "our cash balance decreased",
                        "source_id": "S1"}],
            "summary": 'We hold 120 shares; S1: "our shares rose".',
            "gaps": ["A rebuilding cash balance or debt reduction."],
        }, indent=2)
        hits = pbd.scan_record_text(record)
        line = record.split("\n").index(
            '  "summary": "We hold 120 shares; S1: \\"our shares rose\\".",')
        self.assertEqual(hits, [pbd.Hit(pbd.PROHIBITED, pbd.POSITION_SIZE,
                                        f"/line/{line + 1}")])

    def test_pointers_count_newlines_only(self):
        text = "ok\x0cstill line one\u2028same line\nNLV is 250,000\n"
        for scan in (pbd.scan_text, pbd.scan_thesis_text):
            self.assertEqual([hit.pointer for hit in scan(text)],
                             ["/line/2"])


    def test_committed_theses_pass_the_thesis_scan(self):
        flagged = [path.name for path in sorted((ROOT / "theses").glob("*.md"))
                   if pbd.scan_thesis_text(path.read_text("utf-8"))]
        self.assertEqual(flagged, [])

    def test_shipped_schema_examples_pass_as_host_inputs(self):
        for path in sorted((ROOT / "schemas").glob("*.json")):
            with self.subTest(path.name):
                document = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(
                    pbd.violations(pbd.scan_document("host_input", document)),
                    [])

    def test_worker_packets_carry_no_exception_or_account_field(self):
        clean = {"opportunity_id": "op-1", "question": "Q?",
                 "why_it_matters": "valuation", "existing_identities": [
                     {"instrument": "QRS", "strategy_family": "covered_call"}]}
        self.assertEqual(pbd.worker_packet_violations(clean), [])
        for leak in ({"weight_pct": 12.5}, {"cash_pct": 7.5},
                     {"limit_price": 2.15}, {"quantity": 3},
                     {"net_liquidation": 1}):
            with self.subTest(leak):
                self.assertTrue(pbd.worker_packet_violations(
                    {**clean, "previous_work": [leak]}))


class IntegrityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "host_input").mkdir()
        (self.root / "host_staging").mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def check(self, records):
        tally = Counter()
        failures = check_privacy_boundary(records, self.root, tally)
        return failures, tally

    def test_new_records_fail_older_ones_are_counted(self):
        leak = {"ex_ante_snapshot": {"portfolio": {"cash": 12000}}}
        failures, tally = self.check([
            stage(leak, created_at=BEFORE, record_id="old"),
            stage(leak, created_at=AFTER, record_id="new"),
        ])
        self.assertEqual([f.ident for f in failures], [
            "privacy:prohibited:new:monetary_cash:"
            "/payload/output/ex_ante_snapshot/portfolio/cash"])
        self.assertEqual(tally["violating_records_before_enforcement"], 1)

    def test_allowed_exception_records_are_counted_without_a_cap(self):
        records = [stage({"snapshot": snapshot()}, record_id=f"r{i}")
                   for i in range(300)]
        failures, tally = self.check(records)
        self.assertEqual(failures, [])
        self.assertEqual(tally["allowed_exception_records"], 300)
        self.assertEqual(tally["records"], 300)

    def test_host_feedback_files_are_checked(self):
        feedback = {"generated_at": AFTER,
                    "decision_cards": {"cards": [{"instruction_states": [
                        {"quantity": 1, "limit_price": 2.15}]}]},
                    "risk": {"weight_pct": 12.5}}
        (self.root / "host_input/FEEDBACK.json").write_text(
            json.dumps(feedback))
        (self.root / "host_input/NEXT_RUN.json").write_text(json.dumps(
            {"generated_at": AFTER, "book_feed": {"buying_power": 5}}))
        failures, tally = self.check([])
        self.assertEqual(sorted(f.ident for f in failures), [
            "privacy:exception_unlisted_path:host_input/FEEDBACK.json:"
            "weight_pct:/risk/weight_pct",
            "privacy:prohibited:host_input/NEXT_RUN.json:monetary_cash:"
            "/book_feed/buying_power",
        ])
        self.assertEqual(tally["allowed_exception_records"], 1)
        feedback["generated_at"] = BEFORE
        (self.root / "host_input/FEEDBACK.json").write_text(
            json.dumps(feedback))
        failures, _ = self.check([])
        self.assertEqual(len(failures), 1)


class RepositoryScanTests(unittest.TestCase):
    def git(self, *args, when=None):
        env = dict(os.environ)
        if when:
            env.update(GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when)
        subprocess.run(["git", "-C", str(self.repo), *args], check=True,
                       capture_output=True, env=env)

    def commit(self, files, when):
        for name, text in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        self.git("add", "-A")
        self.git("-c", "user.name=t", "-c", "user.email=t@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-q", "-m", "x",
                 when=when)

    def test_counts_by_record_type_since_a_date(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.repo = Path(tmp)
            self.git("init", "-q")
            (self.repo / "audit").mkdir()
            line = json.dumps(stage({"snapshot": snapshot()},
                                    created_at=AFTER))
            old = json.dumps({"created_at": BEFORE, "payload": {}})
            (self.repo / "audit/host-cycle.jsonl").write_text(
                old + "\n" + line + "\n")
            self.commit({"host_input/FEEDBACK.json": json.dumps(
                {"x": {"net_liquidation": 5}})}, "2026-10-01T00:00:00Z")
            self.commit({"host_input/FEEDBACK.json": json.dumps({"ok": 1}),
                         "runs/LOG.jsonl": '{"a": 1}\n',
                         "research_inbox/w/r.json": json.dumps(
                             {"result": {"cash_pct": 2.0}})},
                        "2026-10-15T00:00:00Z")
            self.commit({"runs/LOG.jsonl": '{"a": 1}\n{"b": 2}\n',
                         "reports/brain/d.md": "NLV 250,000\n",
                         "theses/QRS.md": "# QRS\n- Shares: 120\n"},
                        "2026-10-16T00:00:00Z")
            self.commit({"theses/QRS.md": placeholder_text("QRS")},
                        "2026-10-17T00:00:00Z")
            report = pbd.scan_repository(self.repo, "2026-10-14T00:00:00Z")
        rows = report["by_record_type"]
        self.assertEqual(rows["journal:cycle_stage"]["units"], 1)
        self.assertEqual(
            rows["journal:cycle_stage"]["units_with_allowed_exceptions"], 1)
        self.assertEqual(rows["feedback"]["units"], 1)
        self.assertEqual(rows["feedback"]["units_with_violations"], 0)
        self.assertEqual(rows["runs"]["units"], 2)
        self.assertEqual(rows["research_inbox"]["violation_fields"], {
            "exception_unauthorized_recipient:cash_pct": 1})
        self.assertEqual(rows["report"]["violation_fields"], {
            "prohibited:nav": 1})
        self.assertEqual((rows["thesis"]["units"],
                          rows["thesis"]["violation_fields"]),
                         (2, {"prohibited:position_size": 1}))
        self.assertEqual(report["totals"]["units_with_violations"], 3)
        self.assertNotIn("250", json.dumps(report))


if __name__ == "__main__":
    unittest.main()


def test_a_weight_above_a_hundred_is_a_prohibited_account_value():
    """#946: a market value written as weight_pct; counted before the rule's
    enforcement time, failed after it."""
    from runtime import privacy_boundary as pb

    def stage(created, weight):
        return {"record_id": f"cycle-stage:{created}:portfolio",
                "record_type": "cycle_stage", "created_at": created,
                "payload": {"stage_id": "portfolio", "output": {"snapshot": {
                    "positions": [{"symbol": "X", "asset_class": "STK",
                                   "side": "long", "weight_pct": weight}]}}}}

    record = stage("2026-11-23T00:00:00Z", 2157000)
    hits = pb.violations(pb.scan_document("journal:cycle_stage", record))
    assert [(h.verdict, h.category) for h in hits] == [
        (pb.PROHIBITED, "weight_pct_scale")]
    assert pb.violations(pb.scan_document(
        "journal:cycle_stage", stage("2026-11-23T00:00:00Z", 61.2))) == []
    from pathlib import Path
    before = stage("2026-11-22T08:00:00Z", 2157000)
    findings, tally = pb.integrity_findings([before, record], Path("."))
    assert [key.split(":")[1] for key, _d, _v in findings] == ["2026-11-23T00"]
    assert tally["scale_violations_before_enforcement"] == 1
