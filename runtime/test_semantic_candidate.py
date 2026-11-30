import copy
import json
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from .run_host_cycle import partition_validation_errors, validate_input
from .decision_repetition import validate_decision_repetition_review
from .evidence_coverage import validate_evidence_coverage
from .market_sessions import validate_market_sessions
from .opportunity_ledger import identity_fingerprint, validate_opportunity_updates
from .research_allocation import validate_research_allocation
from .schedule_ledger import validate_schedule_context
from .semantic_candidate import (
    SemanticCandidateError,
    SemanticIssue,
    build_semantic_candidate,
    main,
    probe_semantic_candidate,
    translate_pointer,
    validate_canonical_bytes,
)
from .semantic_candidate import _parse_market_timestamp
from . import semantic_candidate as semantic_candidate_module
from .admission_policy import admit_with_quarantine
from .semantic_best_effort import build_semantic_candidate_best_effort
from .test_decision_repetition import finalized_decision_records
from .test_forecasts import forecast
from .test_opportunity_ledger import event, identity, research_state
from .test_run_host_cycle import (
    add_market_scout,
    v4_post_effective_full_cycle,
)
from .test_tool_provenance import upgrade_tool_calls_to_v4
from .test_run_host_cycle import ToolInventoryRunsThroughTheRealCycleTests
from .tool_provenance import validate_tool_call_provenance
from .tool_inventory import validate_tool_manifest_report


def compact_call(call):
    provenance = call["provenance"]
    capture = provenance["capture"]
    sources = []
    for source in provenance.get("web_sources") or ():
        row = {
            key: source.get(key)
            for key in (
                "url",
                "title",
                "published_at",
                "retrieved_at",
                "excerpt",
            )
            if key in source
        }
        sources.append(row)
    return {
        "tool_call_id": call["tool_call_id"],
        "kind": call["kind"],
        "tool": call["tool"],
        "action": call["call"]["action"],
        "arguments": call["call"]["arguments"],
        "result": copy.deepcopy(call["result"]),
        "capture_origin": (
            capture.get("capture_origin")
            or "host_summary"
            if provenance["result_origin"] == "host_summary"
            else "direct_connector_response"
        ),
        "observed_at": provenance["observed_at"],
        "source_refs": copy.deepcopy(provenance["source_refs"]),
        "web_sources": sources,
        "redactions": copy.deepcopy(capture.get("redactions") or []),
        "request_redactions": copy.deepcopy(
            capture.get("request_redactions") or []
        ),
    }


def semantic_candidate():
    canonical = upgrade_tool_calls_to_v4(
        add_market_scout(v4_post_effective_full_cycle(
            cycle_id="cycle-semantic",
        ))
    )
    snapshot = canonical["snapshot"]
    snapshot.update({
        "positions": [],
        "open_orders": [],
        "trades": [],
        "order_instructions": [],
    })
    canonical["order_instructions"] = []
    evidence = [
        {
            "producer": "portfolio",
            "call": {
                "tool_call_id": "semantic-portfolio",
                "kind": "connector_lookup",
                "tool": "IBKR",
                "action": "get_portfolio",
                "arguments": {},
                "result": {
                    "net_liquidation_value":
                        snapshot["net_liquidation_value"],
                    "cash": snapshot["cash"],
                    "positions": [],
                },
                "capture_origin": "direct_connector_response",
                "observed_at": canonical["as_of"],
                "source_refs": [],
            },
        },
        {
            "producer": "saved_instructions",
            "call": {
                "tool_call_id": "semantic-instructions",
                "kind": "connector_lookup",
                "tool": "IBKR",
                "action": "get_order_instructions",
                "arguments": {},
                "result": {"order_instructions": []},
                "capture_origin": "direct_connector_response",
                "observed_at": canonical["as_of"],
                "source_refs": [],
            },
        },
        {
            "producer": "account_orders",
            "call": {
                "tool_call_id": "semantic-orders",
                "kind": "connector_lookup",
                "tool": "IBKR",
                "action": "get_account_orders",
                "arguments": {},
                "result": {"orders": []},
                "capture_origin": "direct_connector_response",
                "observed_at": canonical["as_of"],
                "source_refs": [],
            },
        },
        {
            "producer": "account_trades",
            "call": {
                "tool_call_id": "semantic-trades",
                "kind": "connector_lookup",
                "tool": "IBKR",
                "action": "get_account_trades",
                "arguments": {},
                "result": {"trades": []},
                "capture_origin": "direct_connector_response",
                "observed_at": canonical["as_of"],
                "source_refs": [],
            },
        },
    ]
    for index, market in enumerate(canonical["market_sessions"]["markets"]):
        evidence.append({
            "producer": "market_sessions",
            "market_region": market["region"],
            "call": {
                "tool_call_id": f"semantic-market-{index}",
                "kind": "connector_lookup",
                "tool": "market clock",
                "action": "get_market_session",
                "arguments": {"region": market["region"]},
                "result": {"is_open": market["is_open"]},
                "capture_origin": "direct_connector_response",
                "observed_at": canonical["as_of"],
                "source_refs": [],
            },
        })
    stages = {
        row["stage_id"]: {
            "status": row["status"],
            "tools_used": copy.deepcopy(row["tools_used"]),
            **{
                key: copy.deepcopy(value)
                for key, value in row["output"].items()
                if key not in {
                    "market_scout_report",
                    "research_agenda",
                    "decision_status",
                    "rationale",
                }
            },
        }
        for row in canonical["cognitive_stages"]
    }
    scout = next(
        row["output"]["market_scout_report"]
        for row in canonical["cognitive_stages"]
        if row["stage_id"] == "market_scout"
    )
    agenda = next(
        row["output"]["research_agenda"]
        for row in canonical["cognitive_stages"]
        if row["stage_id"] == "research_director"
    )
    semantic = {
        key: copy.deepcopy(value)
        for key, value in canonical.items()
        if key not in {
            "host_input_schema_version",
            "evidence_coverage_schema_version",
            "evidence_calls",
            "cognitive_stages",
            "research",
        }
    }
    semantic.update({
        "semantic_input_schema_version": 1,
        "market_scout_report": copy.deepcopy(scout),
        "research_agenda": copy.deepcopy(agenda),
        "stage_outputs": stages,
        "evidence_calls": evidence,
        "research": copy.deepcopy(canonical["research"]),
    })
    semantic["decision"]["change_conditions"] = [{
        "id": "reconsider",
        "condition": "New evidence changes the research premise.",
        "observation_rule": "Compare the next verified research result.",
        "evidence": ["stage:research_director"],
    }]
    semantic["market_scout_report"]["tool_calls"] = [
        compact_call(call)
        for call in semantic["market_scout_report"]["tool_calls"]
    ]
    for row in semantic["research"]:
        row["tool_calls"] = [
            compact_call(call)
            for call in row["tool_calls"]
        ]
    return semantic


def attested_semantic_candidate():
    """The #416 value-free counterpart to semantic_candidate() above: the
    same cycle, but portfolio/account_orders/account_trades are published
    as host_attestation evidence instead of raw connector_response. No
    dollar value, NLV, cash amount, or position quantity appears anywhere
    in this fixture -- saved_instructions stays raw, unchanged, per spec.
    snapshot carries the same values the attestation asserts (the common,
    recommended host shape); see
    test_a_fully_absent_snapshot_is_still_derived below for the
    absent-snapshot derivation path.
    """
    semantic = semantic_candidate()
    snapshot = semantic["snapshot"]
    del snapshot["net_liquidation_value"]
    del snapshot["cash"]
    snapshot["cash_pct"] = 100.0
    snapshot["position_count"] = 0
    snapshot["open_orders"] = []
    snapshot["trades"] = []
    by_producer = {
        row["producer"]: row for row in semantic["evidence_calls"]
    }
    by_producer["portfolio"]["call"].update({
        "tool_call_id": "semantic-portfolio-attested",
        "capture_origin": "host_attestation",
        "result": {
            "attestation_schema_version": 1,
            "position_count": 0,
            "cash_pct": 100.0,
            "positions": [],
        },
    })
    by_producer["account_orders"]["call"].update({
        "tool_call_id": "semantic-orders-attested",
        "capture_origin": "host_attestation",
        "result": {
            "attestation_schema_version": 1,
            "orders": [],
        },
    })
    by_producer["account_trades"]["call"].update({
        "tool_call_id": "semantic-trades-attested",
        "capture_origin": "host_attestation",
        "result": {
            "attestation_schema_version": 1,
            "trades": [],
        },
    })
    return semantic


def finalized_carry_records(semantic):
    built = build_semantic_candidate(
        semantic,
        filename="cycle-prior.semantic.json",
    )
    stages = built.canonical["cognitive_stages"]
    records = [{
        "record_id": "cycle-receipt:cycle-prior",
        "record_type": "cycle_receipt",
        "payload": {"cycle_id": "cycle-prior"},
    }]
    records.extend({
        "record_id": f"cycle-stage:cycle-prior:{stage['stage_id']}",
        "record_type": "cycle_stage",
        "payload": {
            "cycle_id": "cycle-prior",
            "agent_id": stage["stage_id"],
            "output": copy.deepcopy(stage["output"]),
        },
    } for stage in stages)
    records.append({
        "record_id": "cycle-finalization:cycle-prior",
        "record_type": "cycle_finalization",
        "payload": {"cycle_id": "cycle-prior"},
    })
    return records


def finalized_tool_inventory_records(report, *, count=0):
    payload = copy.deepcopy(report)
    if count:
        payload["carry_forward"] = {
            "source_cycle_id": "cycle-origin",
            "count": count,
        }
    return [
        {
            "record_id": "cycle-receipt:cycle-prior",
            "record_type": "cycle_receipt",
            "payload": {"cycle_id": "cycle-prior"},
        },
        {
            "record_id": "tool-inventory:cycle-prior",
            "record_type": "tool_inventory",
            "caused_by": ["cycle-receipt:cycle-prior"],
            "payload": payload,
        },
        {
            "record_id": "cycle-finalization:cycle-prior",
            "record_type": "cycle_finalization",
            "payload": {"cycle_id": "cycle-prior"},
        },
    ]


class AccountAttestationBuildTests(unittest.TestCase):
    """#416: the host_attestation evidence form. The hourly host refuses to
    publish raw IBKR account responses (holdings $ values, NLV, cash, P&L)
    to GitHub; this is the value-free counterpart that keeps the raw
    connector_response path fully intact for any host or replay that still
    uses it."""

    def test_a_full_attested_cycle_builds_with_no_evidence_errors(self):
        semantic = attested_semantic_candidate()
        built = build_semantic_candidate(
            semantic,
            filename="cycle-attested.semantic.json",
        )
        errors = validate_input(
            built.canonical,
            built.target_name,
            records=[],
            require_full_schema=True,
        )
        self.assertEqual(errors, [])
        self.assertEqual(
            built.canonical["snapshot"]["positions"], [],
        )
        self.assertEqual(
            built.canonical["snapshot"]["cash_pct"], 100.0,
        )
        self.assertEqual(
            built.canonical["snapshot"]["position_count"], 0,
        )
        self.assertNotIn(
            "net_liquidation_value", built.canonical["snapshot"],
        )
        self.assertNotIn("cash", built.canonical["snapshot"])

    def test_optional_research_count_never_changes_admission(self):
        for reported in (19, 29, "untracked"):
            with self.subTest(reported=reported):
                semantic = attested_semantic_candidate()
                semantic["research_call_count"] = reported
                built = build_semantic_candidate(
                    semantic,
                    filename="cycle-count-warning.semantic.json",
                )
                self.assertEqual(validate_input(
                    built.canonical,
                    built.target_name,
                    records=[],
                    require_full_schema=True,
                ), [])

    def test_a_fully_absent_snapshot_is_still_derived(self):
        semantic = attested_semantic_candidate()
        del semantic["snapshot"]["positions"]
        del semantic["snapshot"]["cash_pct"]
        del semantic["snapshot"]["position_count"]
        del semantic["snapshot"]["open_orders"]
        del semantic["snapshot"]["trades"]
        built = build_semantic_candidate(
            semantic,
            filename="cycle-attested-absent.semantic.json",
        )
        errors = validate_input(
            built.canonical,
            built.target_name,
            records=[],
            require_full_schema=True,
        )
        self.assertEqual(errors, [])
        self.assertEqual(built.canonical["snapshot"]["positions"], [])
        self.assertEqual(built.canonical["snapshot"]["cash_pct"], 100.0)
        self.assertEqual(built.canonical["snapshot"]["position_count"], 0)
        self.assertEqual(built.canonical["snapshot"]["open_orders"], [])
        self.assertEqual(built.canonical["snapshot"]["trades"], [])

    def test_canonical_bytes_carry_no_dollar_value_nlv_or_cash(self):
        semantic = attested_semantic_candidate()
        built = build_semantic_candidate(
            semantic,
            filename="cycle-attested.semantic.json",
        )
        blob = built.canonical_bytes
        # The raw counterpart's sentinel dollar amounts (#416's whole point:
        # these must never reach the repository through the attested path).
        for sentinel in (b"1000.0", b"\"net_liquidation_value\"", b"\"cash\":"):
            self.assertNotIn(sentinel, blob)

    def test_a_nonempty_attested_portfolio_carries_no_position_quantity(self):
        semantic = attested_semantic_candidate()
        del semantic["snapshot"]["positions"]
        del semantic["snapshot"]["cash_pct"]
        del semantic["snapshot"]["position_count"]
        by_producer = {
            row["producer"]: row for row in semantic["evidence_calls"]
        }
        by_producer["portfolio"]["call"]["result"] = {
            "attestation_schema_version": 1,
            "position_count": 1,
            "cash_pct": 40.0,
            "positions": [{
                "symbol": "QZXX",
                "conid": "272093",
                "asset_class": "STK",
                "side": "long",
                "weight_pct": 60.0,
            }],
        }
        built = build_semantic_candidate(
            semantic,
            filename="cycle-attested-position.semantic.json",
        )
        errors = validate_input(
            built.canonical,
            built.target_name,
            records=[],
            require_full_schema=True,
        )
        self.assertEqual(errors, [])
        self.assertNotIn(b"\"quantity\"", built.canonical_bytes)

    def test_a_forbidden_key_in_the_attestation_is_refused(self):
        semantic = attested_semantic_candidate()
        by_producer = {
            row["producer"]: row for row in semantic["evidence_calls"]
        }
        by_producer["portfolio"]["call"]["result"]["positions"] = [{
            "symbol": "QZXX",
            "asset_class": "STK",
            "side": "long",
            "weight_pct": 10.0,
            "market_value": 50_000.0,
        }]
        by_producer["portfolio"]["call"]["result"]["position_count"] = 1

        with self.assertRaises(SemanticCandidateError) as cm:
            build_semantic_candidate(
                semantic,
                filename="cycle-attested-forbidden.semantic.json",
            )
        codes = [issue.code for issue in cm.exception.issues]
        self.assertTrue(any(
            "forbidden_key:/positions/0/market_value" in code
            for code in codes
        ))

    def test_position_count_mismatch_is_refused(self):
        semantic = attested_semantic_candidate()
        by_producer = {
            row["producer"]: row for row in semantic["evidence_calls"]
        }
        by_producer["portfolio"]["call"]["result"]["position_count"] = 7

        with self.assertRaises(SemanticCandidateError) as cm:
            build_semantic_candidate(
                semantic,
                filename="cycle-attested-count.semantic.json",
            )
        self.assertTrue(any(
            issue.code
            == "account_attestation_invalid:portfolio:position_count_mismatch"
            for issue in cm.exception.issues
        ))

    def test_mixed_raw_and_attested_portfolio_is_refused(self):
        semantic = attested_semantic_candidate()
        semantic["evidence_calls"].append({
            "producer": "portfolio",
            "call": {
                "tool_call_id": "semantic-portfolio-raw",
                "kind": "connector_lookup",
                "tool": "IBKR",
                "action": "get_portfolio",
                "arguments": {},
                "result": {
                    "net_liquidation_value": 1000.0,
                    "cash": 10.0,
                    "positions": [],
                },
                "capture_origin": "direct_connector_response",
                "observed_at": semantic["as_of"],
                "source_refs": [],
            },
        })

        with self.assertRaises(SemanticCandidateError) as cm:
            build_semantic_candidate(
                semantic,
                filename="cycle-attested-mixed.semantic.json",
            )
        self.assertTrue(any(
            issue.code == "account_attestation_invalid:portfolio:mixed_origin"
            for issue in cm.exception.issues
        ))

    def test_a_conflicting_host_supplied_snapshot_is_refused(self):
        semantic = attested_semantic_candidate()
        semantic["snapshot"]["cash_pct"] = 55.0

        with self.assertRaises(SemanticCandidateError) as cm:
            build_semantic_candidate(
                semantic,
                filename="cycle-attested-conflict.semantic.json",
            )
        self.assertTrue(any(
            issue.code
            == "account_attestation_invalid:portfolio:snapshot_conflict"
            for issue in cm.exception.issues
        ))

    def test_a_raw_nlv_alongside_an_attested_portfolio_is_refused(self):
        semantic = attested_semantic_candidate()
        semantic["snapshot"]["net_liquidation_value"] = 1000.0

        with self.assertRaises(SemanticCandidateError) as cm:
            build_semantic_candidate(
                semantic,
                filename="cycle-attested-raw-nlv.semantic.json",
            )
        self.assertTrue(any(
            "raw_value_present:net_liquidation_value" in issue.code
            for issue in cm.exception.issues
        ))


def attention_attested_semantic_candidate(*, position_count=221, rows=3):
    """attested_semantic_candidate() with a v2 attention-scope portfolio:
    the account total plus only the positions this cycle references."""
    semantic = attested_semantic_candidate()
    for field in ("positions", "cash_pct", "position_count"):
        del semantic["snapshot"][field]
    by_producer = {
        row["producer"]: row for row in semantic["evidence_calls"]
    }
    by_producer["portfolio"]["call"]["result"] = {
        "attestation_schema_version": 2,
        "position_count": position_count,
        "cash_pct": 4.0,
        "positions_scope": "attention",
        "positions": [
            {
                "symbol": f"SYM{index}",
                "asset_class": "STK",
                "side": "long",
                "weight_pct": 1.0,
            }
            for index in range(rows)
        ],
    }
    return semantic


class PortfolioAttentionScopeBuildTests(unittest.TestCase):
    """v2 attention scope end to end: a subset of the 221-position account
    builds, validates, and stays complete evidence."""

    def _refusal_codes(self, semantic):
        with self.assertRaises(SemanticCandidateError) as cm:
            build_semantic_candidate(
                semantic,
                filename="cycle-attention-refused.semantic.json",
            )
        return [issue.code for issue in cm.exception.issues]

    def test_a_subset_builds_and_validates_as_complete_evidence(self):
        built = build_semantic_candidate(
            attention_attested_semantic_candidate(),
            filename="cycle-attention.semantic.json",
        )
        errors = validate_input(
            built.canonical,
            built.target_name,
            records=[],
            require_full_schema=True,
        )
        self.assertEqual(errors, [])
        self.assertEqual(
            partition_validation_errors(built.canonical, errors), ([], []),
        )
        snapshot = built.canonical["snapshot"]
        self.assertEqual(snapshot["position_count"], 221)
        self.assertEqual(len(snapshot["positions"]), 3)
        self.assertEqual(snapshot["cash_pct"], 4.0)

    def test_more_rows_than_position_count_is_refused(self):
        codes = self._refusal_codes(
            attention_attested_semantic_candidate(position_count=2),
        )
        self.assertIn(
            "account_attestation_invalid:portfolio:"
            "positions_exceed_position_count",
            codes,
        )

    def test_twenty_six_rows_is_refused(self):
        codes = self._refusal_codes(
            attention_attested_semantic_candidate(rows=26),
        )
        self.assertIn(
            "account_attestation_invalid:portfolio:"
            "attention_positions_over_max",
            codes,
        )

    def test_a_missing_or_wrong_positions_scope_is_refused(self):
        for scope in (None, "all"):
            semantic = attention_attested_semantic_candidate()
            result = next(
                row["call"]["result"] for row in semantic["evidence_calls"]
                if row["producer"] == "portfolio"
            )
            if scope is None:
                del result["positions_scope"]
            else:
                result["positions_scope"] = scope
            with self.subTest(scope=scope):
                self.assertIn(
                    "account_attestation_invalid:portfolio:"
                    "positions_scope_invalid",
                    self._refusal_codes(semantic),
                )

    def test_v1_count_mismatch_is_still_refused(self):
        semantic = attention_attested_semantic_candidate()
        result = next(
            row["call"]["result"] for row in semantic["evidence_calls"]
            if row["producer"] == "portfolio"
        )
        result["attestation_schema_version"] = 1
        del result["positions_scope"]
        self.assertIn(
            "account_attestation_invalid:portfolio:position_count_mismatch",
            self._refusal_codes(semantic),
        )

class SemanticCandidateBuilderTests(unittest.TestCase):
    def test_canonical_bytes_contract_accepts_builder_output(self):
        built = build_semantic_candidate(
            semantic_candidate(),
            filename="cycle-canonical-contract.semantic.json",
        )
        self.assertEqual(
            validate_canonical_bytes(built.canonical_bytes, built.canonical),
            [],
        )

    def test_canonical_bytes_contract_rejects_duplicate_keys(self):
        expected = {"a": 1}
        bad = b'{"a":1,"a":1}\n'
        issues = validate_canonical_bytes(bad, expected)
        self.assertIn("semantic_canonical_duplicate_json_key:a", issues)

    def test_canonical_bytes_contract_rejects_missing_single_trailing_newline(self):
        expected = {"a": 1}
        bad = b'{\n  "a": 1\n}'
        issues = validate_canonical_bytes(bad, expected)
        self.assertIn("semantic_canonical_trailing_newline", issues)

    def test_canonical_bytes_contract_rejects_long_lines(self):
        expected = {"a": "x" * 20100}
        bad = (json.dumps(expected, separators=(",", ":")) + "\n").encode()
        issues = validate_canonical_bytes(bad, expected)
        self.assertTrue(
            any(issue.startswith("semantic_canonical_line_too_long:") for issue in issues)
        )

    def test_feedback_derived_scout_keys_are_dropped_by_the_builder(self):
        """v2r108 copied a scout candidate from the FEEDBACK market_scout
        view, which adds runtime-derived identity_fingerprint and
        matching_opportunity_ids; the input validator rejects both."""
        semantic = semantic_candidate()
        candidates = semantic["market_scout_report"]["candidates"]
        self.assertTrue(candidates)
        for candidate in candidates:
            candidate["identity_fingerprint"] = "sha256:" + "0" * 64
            candidate["matching_opportunity_ids"] = ["opportunity-x"]

        built = build_semantic_candidate(
            semantic,
            filename="cycle-derived-keys.semantic.json",
        )

        scout = next(
            stage["output"]["market_scout_report"]
            for stage in built.canonical["cognitive_stages"]
            if stage["stage_id"] == "market_scout"
        )
        for candidate in scout["candidates"]:
            self.assertNotIn("identity_fingerprint", candidate)
            self.assertNotIn("matching_opportunity_ids", candidate)
            self.assertIn("identity", candidate)
        self.assertIn("identity_fingerprint", candidates[0])

    def test_connector_response_capture_origin_canonicalizes_connector_result(self):
        semantic = semantic_candidate()
        call = semantic["research"][0]["tool_calls"][0]
        call["capture_origin"] = "connector_response"
        call["result_origin"] = "connector_response"
        call["tool"] = "mcp__Interactive_Brokers__IBKR___get_price_snapshot"

        built = build_semantic_candidate(
            semantic,
            filename="cycle-connector-origin.semantic.json",
        )

        provenance = built.canonical["research"][0]["tool_calls"][0]["provenance"]
        self.assertEqual(provenance["result_origin"], "connector_response")
        self.assertEqual(
            provenance["capture"]["capture_origin"],
            "direct_connector_response",
        )

    def test_connector_response_label_on_web_tool_stays_host_summary(self):
        semantic = semantic_candidate()
        call = semantic["research"][0]["tool_calls"][0]
        call["capture_origin"] = "connector_response"
        call["result_origin"] = "connector_response"
        call["tool"] = "web.search"

        built = build_semantic_candidate(
            semantic,
            filename="cycle-web-connector-origin.semantic.json",
        )

        provenance = built.canonical["research"][0]["tool_calls"][0]["provenance"]
        self.assertEqual(provenance["result_origin"], "connector_response")
        self.assertEqual(
            provenance["capture"]["capture_origin"],
            "host_summary",
        )

    def test_web_summary_origin_aliases_downgrade_to_host_summary(self):
        for alias in ("web_search_result", "web_result_summary"):
            with self.subTest(alias=alias):
                semantic = semantic_candidate()
                call = semantic["research"][0]["tool_calls"][0]
                call["capture_origin"] = alias

                built = build_semantic_candidate(
                    semantic,
                    filename="cycle-web-alias.semantic.json",
                )

                provenance = built.canonical["research"][0]["tool_calls"][
                    0
                ]["provenance"]
                self.assertEqual(
                    provenance["result_origin"],
                    "host_summary",
                )
                self.assertEqual(
                    provenance["capture"]["capture_origin"],
                    "host_summary",
                )

    def test_exact_nested_evidence_duplicates_are_dropped(self):
        semantic = semantic_candidate()
        expected_evidence_count = len(semantic["evidence_calls"])
        scout_call = copy.deepcopy(
            semantic["market_scout_report"]["tool_calls"][0]
        )
        research_call = copy.deepcopy(
            semantic["research"][0]["tool_calls"][0]
        )
        semantic["evidence_calls"].extend([
            {"producer": "market_scout", "call": scout_call},
            {"producer": "research", "call": research_call},
        ])

        issues = probe_semantic_candidate(
            semantic,
            filename="cycle-exact-nested-duplicates.semantic.json",
        )
        self.assertNotIn(
            "semantic_evidence_producer_invalid",
            {issue.code for issue in issues},
        )
        built = build_semantic_candidate(
            semantic,
            filename="cycle-exact-nested-duplicates.semantic.json",
        )
        self.assertEqual(len(built.canonical["evidence_calls"]), expected_evidence_count)
        self.assertEqual(len(built.dropped_evidence_calls), 2)
        self.assertEqual(
            {row["reason"] for row in built.dropped_evidence_calls},
            {"exact_duplicate_of_nested_tool_call"},
        )

    def test_nested_duplicate_allows_capture_envelope_difference(self):
        semantic = semantic_candidate()
        canonical = build_semantic_candidate(
            semantic, filename="cycle-nested-base.semantic.json",
        ).canonical
        semantic["research"][0]["tool_calls"][0] = copy.deepcopy(
            canonical["research"][0]["tool_calls"][0],
        )
        research_call = copy.deepcopy(
            semantic["research"][0]["tool_calls"][0]
        )
        # The nested call may have only the canonical provenance envelope,
        # while a top-level duplicate can carry capture-v2 metadata. Those
        # metadata differences do not change the evidence-call identity.
        top_level_call = copy.deepcopy(research_call)
        top_level_call["provenance"]["capture"] = {
            "schema_version": 2,
            "representation": "host_summary_no_response",
            "redactions": [],
            "capture_origin": "host_summary",
            "request_redactions": [],
            "reconstruction_status": "locator_only",
        }
        semantic["evidence_calls"].append({
            "producer": "research",
            "call": top_level_call,
        })
        issues = probe_semantic_candidate(
            semantic,
            filename="cycle-nested-capture-envelope.semantic.json",
        )
        self.assertNotIn(
            "semantic_evidence_producer_invalid",
            {issue.code for issue in issues},
        )
        built = build_semantic_candidate(
            semantic,
            filename="cycle-nested-capture-envelope.semantic.json",
        )
        self.assertEqual(len(built.dropped_evidence_calls), 1)
        dropped = built.dropped_evidence_calls[0]
        self.assertEqual(dropped["producer"], "research")
        self.assertEqual(
            dropped["reason"],
            "exact_duplicate_of_nested_tool_call",
        )
    def test_conflicting_nested_evidence_reuse_is_not_dropped(self):
        semantic = semantic_candidate()
        research_call = copy.deepcopy(
            semantic["research"][0]["tool_calls"][0]
        )
        research_call["result"] = {"different": True}
        semantic["evidence_calls"].append({
            "producer": "research",
            "call": research_call,
        })
        issues = probe_semantic_candidate(
            semantic,
            filename="cycle-conflicting-nested-duplicate.semantic.json",
        )
        codes = {issue.code for issue in issues}
        self.assertIn("semantic_tool_call_id_conflict", codes)

    def test_probe_reports_non_projecting_evidence_call_same_pass(self):
        semantic = semantic_candidate()
        semantic["evidence_calls"].append({
            "producer": "research",
            "tool_call_id": "duplicate-research-call",
            "action": "web.search",
            "arguments": {"query": "current primary evidence"},
            "result": {"summary": "host-generated research summary"},
            "observed_at": "2026-09-23T12:59:00Z",
        })

        issues = probe_semantic_candidate(
            semantic,
            filename="cycle-duplicate-research.semantic.json",
        )

        self.assertIn(
            SemanticIssue(
                "semantic_tool_call_missing",
                "/evidence_calls/6/tool",
                "tool",
            ),
            issues,
        )
        self.assertIn(
            SemanticIssue(
                "semantic_evidence_target_missing",
                "/evidence_calls/6",
                "research",
            ),
            issues,
        )

    def test_probe_reports_invented_producer_on_host_summary_same_pass(self):
        semantic = semantic_candidate()
        semantic["evidence_calls"].append({
            "producer": "option_research",
            "call": {
                "tool_call_id": "summary-with-invented-producer",
                "kind": "external_search",
                "tool": "web.search",
                "action": "web.search",
                "arguments": {"query": "current option chain"},
                "result": "Host summary of a real search.",
                "capture_origin": "host_summary",
                "observed_at": "2026-09-23T12:59:00Z",
                "source_refs": [{"kind": "url", "value": "https://example.com/a"}],
            },
        })

        issues = probe_semantic_candidate(
            semantic, filename="cycle-invented-producer.semantic.json",
        )

        self.assertIn(
            SemanticIssue(
                "semantic_evidence_producer_invalid",
                "/evidence_calls/6/producer",
                "option_research",
            ),
            issues,
        )
        self.assertNotIn(
            "semantic_evidence_target_missing",
            {issue.code for issue in issues},
        )
        semantic["evidence_calls"][-1]["producer"] = "market_sessions"
        self.assertNotIn(
            "semantic_evidence_producer_invalid",
            {issue.code for issue in probe_semantic_candidate(
                semantic, filename="cycle-valid-producer.semantic.json",
            )},
        )

    def test_probe_exposes_conflicting_result_behind_invalid_evidence_wrapper(
        self,
    ):
        semantic = semantic_candidate()
        research_call = copy.deepcopy(
            semantic["research"][0]["tool_calls"][0]
        )
        semantic["evidence_calls"].append({
            "producer": "option_research",
            "tool_call_id": research_call["tool_call_id"],
            "action": research_call["action"],
            "arguments": research_call["arguments"],
            "result": {"observations": [{"status": "DELAYED"}]},
            "observed_at": research_call["observed_at"],
        })

        issues = probe_semantic_candidate(
            semantic,
            filename="cycle-conflicting-option.semantic.json",
        )

        self.assertIn(
            SemanticIssue(
                "semantic_tool_call_id_conflict",
                "/evidence_calls/6/tool_call_id",
                "/research/0/tool_calls/0",
            ),
            issues,
        )
        self.assertIn(
            SemanticIssue(
                "semantic_evidence_target_missing",
                "/evidence_calls/6",
                "option_research",
            ),
            issues,
        )
        self.assertIn(
            SemanticIssue(
                "semantic_tool_call_missing",
                "/evidence_calls/6/tool",
                "tool",
            ),
            issues,
        )

        semantic["evidence_calls"][-1]["result"] = research_call["result"]
        self.assertNotIn(
            "semantic_tool_call_id_conflict",
            {
                issue.code for issue in probe_semantic_candidate(
                    semantic,
                    filename="cycle-identical-option.semantic.json",
                )
            },
        )

    def test_direct_web_search_origin_downgrades_to_host_summary(self):
        semantic = semantic_candidate()
        call = semantic["research"][0]["tool_calls"][0]
        call["capture_origin"] = "direct_web_search"

        issues = probe_semantic_candidate(
            semantic,
            filename="cycle-direct-web.semantic.json",
        )
        built = build_semantic_candidate(
            semantic,
            filename="cycle-direct-web.semantic.json",
        )
        provenance = built.canonical["research"][0]["tool_calls"][0][
            "provenance"
        ]

        self.assertEqual(issues, [])
        self.assertEqual(provenance["result_origin"], "host_summary")
        self.assertEqual(
            provenance["capture"]["capture_origin"],
            "host_summary",
        )

    def test_direct_web_response_envelope_downgrades_to_host_summary(self):
        semantic = semantic_candidate()
        source = semantic["research"][0]["tool_calls"][0]
        canonical = build_semantic_candidate(
            semantic,
            filename="cycle-web-source.semantic.json",
        ).canonical["research"][0]["tool_calls"][0]
        canonical["provenance"]["result_origin"] = "web_response"
        canonical["provenance"]["capture"][
            "capture_origin"
        ] = "direct_web_response"
        source.clear()
        source.update(canonical)

        issues = probe_semantic_candidate(
            semantic,
            filename="cycle-direct-web-response.semantic.json",
        )
        built = build_semantic_candidate(
            semantic,
            filename="cycle-direct-web-response.semantic.json",
        )
        provenance = built.canonical["research"][0]["tool_calls"][0][
            "provenance"
        ]

        self.assertEqual(issues, [])
        self.assertEqual(provenance["result_origin"], "host_summary")
        self.assertEqual(
            provenance["capture"]["capture_origin"],
            "host_summary",
        )
        self.assertEqual(
            provenance["capture"]["representation"],
            "host_summary_no_response",
        )

    def test_direct_web_result_envelope_downgrades_to_host_summary(self):
        semantic = semantic_candidate()
        source = semantic["research"][0]["tool_calls"][0]
        canonical = build_semantic_candidate(
            semantic,
            filename="cycle-web-result-source.semantic.json",
        ).canonical["research"][0]["tool_calls"][0]
        canonical["provenance"]["result_origin"] = "web_source"
        canonical["provenance"]["capture"][
            "capture_origin"
        ] = "direct_web_result"
        source.clear()
        source.update(canonical)

        issues = probe_semantic_candidate(
            semantic,
            filename="cycle-direct-web-result.semantic.json",
        )
        built = build_semantic_candidate(
            semantic,
            filename="cycle-direct-web-result.semantic.json",
        )
        provenance = built.canonical["research"][0]["tool_calls"][0][
            "provenance"
        ]

        self.assertEqual(issues, [])
        self.assertEqual(provenance["result_origin"], "host_summary")
        self.assertEqual(
            provenance["capture"]["capture_origin"],
            "host_summary",
        )
        self.assertEqual(
            provenance["capture"]["representation"],
            "host_summary_no_response",
        )

    def test_direct_file_analysis_origin_downgrades_to_transcribed(self):
        semantic = semantic_candidate()
        call = semantic["research"][0]["tool_calls"][0]
        call.update({
            "kind": "file_analysis",
            "tool": "Library file",
            "action": "read_csv",
            "result": {
                "rows": 1018,
                "sha256": "a" * 64,
            },
            "capture_origin": "direct_file_analysis",
            "source_refs": [{
                "kind": "file",
                "value": "MSP-Portfolios-2026-09-20.csv",
            }],
            "web_sources": [],
        })

        issues = probe_semantic_candidate(
            semantic,
            filename="cycle-file-analysis.semantic.json",
        )
        built = build_semantic_candidate(
            semantic,
            filename="cycle-file-analysis.semantic.json",
        )
        provenance = built.canonical["research"][0]["tool_calls"][0][
            "provenance"
        ]

        self.assertEqual(issues, [])
        self.assertEqual(provenance["result_origin"], "connector_response")
        self.assertEqual(
            provenance["capture"]["capture_origin"],
            "host_transcribed_response",
        )
        self.assertEqual(
            validate_input(
                built.canonical,
                "cycle-file-analysis.json",
            ),
            [],
        )

    def test_nested_call_error_pointer_exists_in_submitted_source(self):
        semantic = semantic_candidate()
        canonical = build_semantic_candidate(
            semantic,
            filename="cycle-source.semantic.json",
        ).canonical["research"][0]["tool_calls"][0]
        canonical["provenance"]["capture"][
            "capture_origin"
        ] = "invented_origin"
        semantic["research"][0]["tool_calls"][0] = canonical

        with self.assertRaises(SemanticCandidateError) as context:
            build_semantic_candidate(
                semantic,
                filename="cycle-pointer.semantic.json",
            )

        self.assertEqual(
            context.exception.issues[0].pointer,
            "/research/0/tool_calls/0/provenance/capture/"
            "capture_origin",
        )

    def test_semantic_and_canonical_versions_are_mechanical(self):
        semantic = semantic_candidate()
        semantic.pop("semantic_input_schema_version")
        semantic["host_input_schema_version"] = 4

        built = build_semantic_candidate(
            semantic,
            filename="cycle-versions.semantic.json",
        )

        self.assertEqual(built.canonical["host_input_schema_version"], 4)
        self.assertNotIn(
            "semantic_input_schema_version",
            built.canonical,
        )

    def test_probe_enumerates_all_r112_structural_defects(self):
        root = Path(__file__).resolve().parent.parent
        matches = list(
            (root / "host_staging" / "rejected").glob(
                "*r112x9*.json"
            )
        )
        if not matches:
            self.skipTest("profile rejection corpus not present")
        path = matches[0]
        value = json.loads(path.read_text(encoding="utf-8"))

        issues = probe_semantic_candidate(
            value,
            filename=(
                path.name.split(".semantic-", 1)[0]
                + ".semantic.json"
            ),
        )

        self.assertGreaterEqual(len(issues), 30)
        self.assertIn(
            (
                "semantic_top_level_missing",
                "/learning_stage_dispositions",
            ),
            {(issue.code, issue.pointer) for issue in issues},
        )

    def test_probe_accepts_committed_semantic_example(self):
        path = (
            Path(__file__).resolve().parent.parent
            / "schemas"
            / "host_semantic_v1.example.json"
        )
        value = json.loads(path.read_text(encoding="utf-8"))

        self.assertEqual(
            probe_semantic_candidate(
                value,
                filename="example.semantic.json",
            ),
            [],
        )

    def test_minimal_evidence_call_gets_mechanical_provenance(self):
        semantic = semantic_candidate()
        source = semantic["evidence_calls"][0]
        original = source["call"]
        semantic["evidence_calls"][0] = {
            "producer": source["producer"],
            "tool_call_id": original["tool_call_id"],
            "action": original["action"],
            "arguments": original["arguments"],
            "result": original["result"],
            "observed_at": original["observed_at"],
        }

        built = build_semantic_candidate(
            semantic,
            filename="cycle-minimal.semantic.json",
        )

        call = built.canonical["evidence_calls"][0]["call"]
        self.assertEqual(call["kind"], "connector_lookup")
        self.assertEqual(call["tool"], "IBKR")
        self.assertEqual(
            call["provenance"]["result_origin"],
            "connector_response",
        )
        self.assertEqual(
            call["provenance"]["capture"],
            {
                "schema_version": 2,
                "representation": "canonical_response",
                "redactions": [],
                "capture_origin": "direct_connector_response",
                "request_redactions": [],
                "reconstruction_status": "exact_response",
            },
        )
        self.assertEqual(call["provenance"]["source_refs"], [])
        self.assertEqual(call["provenance"]["web_sources"], [])

    def test_market_scout_evidence_defaults_to_web_search_tool(self):
        semantic = semantic_candidate()
        semantic["evidence_calls"].append({
            "producer": "market_scout",
            "tool_call_id": "scout-qzxx",
            "action": "web.search",
            "arguments": {"query": "fresh QZXX evidence"},
            "result": "Fresh FixtureQzxx evidence reviewed.",
            "observed_at": semantic["as_of"],
        })

        issues = probe_semantic_candidate(
            semantic,
            filename="cycle-scout-tool.semantic.json",
        )
        built = build_semantic_candidate(
            semantic,
            filename="cycle-scout-tool.semantic.json",
        )

        self.assertEqual(issues, [SemanticIssue(
            "semantic_evidence_producer_invalid",
            "/evidence_calls/6/producer",
            "market_scout",
        )])
        call = built.canonical["evidence_calls"][-1]["call"]
        self.assertEqual(call["tool"], "web.search")
        self.assertEqual(
            call["provenance"]["result_origin"],
            "host_summary",
        )

    def test_web_prose_capture_origin_cannot_claim_connector_response(self):
        semantic = semantic_candidate()
        scout = semantic["market_scout_report"]["tool_calls"][0]
        self.assertIsInstance(scout["result"], str)
        scout["capture_origin"] = "connector_response"

        issues = probe_semantic_candidate(
            semantic, filename="cycle-web-origin.semantic.json"
        )

        self.assertIn(
            SemanticIssue(
                "semantic_capture_origin",
                "/market_scout_report/tool_calls/0/capture_origin",
                "connector_response",
            ),
            issues,
        )
        scout["capture_origin"] = "host_summary"
        built = build_semantic_candidate(
            semantic, filename="cycle-web-origin.semantic.json"
        )
        scout_stage = next(
            stage for stage in built.canonical["cognitive_stages"]
            if stage["stage_id"] == "market_scout"
        )
        call = scout_stage["output"]["market_scout_report"]["tool_calls"][0]
        self.assertEqual(
            call["provenance"]["capture"]["capture_origin"],
            "host_summary",
        )
        self.assertEqual(call["provenance"]["result_origin"], "host_summary")

    def test_prose_result_defaults_to_host_summary(self):
        semantic = semantic_candidate()
        call = semantic["evidence_calls"][0]["call"]
        call["result"] = "Portfolio was unchanged."
        del call["capture_origin"]

        built = build_semantic_candidate(
            semantic,
            filename="cycle-prose.semantic.json",
        )

        canonical = built.canonical["evidence_calls"][0]
        self.assertIsNone(canonical["projection"])
        self.assertEqual(
            canonical["call"]["provenance"]["result_origin"],
            "host_summary",
        )
        self.assertEqual(
            canonical["call"]["provenance"]["capture"]["capture_origin"],
            "host_summary",
        )

    def test_explicit_transcribed_origin_is_preserved(self):
        semantic = semantic_candidate()
        call = semantic["evidence_calls"][0]["call"]
        call["capture_origin"] = "host_transcribed_response"

        built = build_semantic_candidate(
            semantic,
            filename="cycle-transcribed.semantic.json",
        )

        self.assertEqual(
            built.canonical["evidence_calls"][0]["call"][
                "provenance"
            ]["capture"]["capture_origin"],
            "host_transcribed_response",
        )

    def test_canonical_v4_call_is_accepted_inside_semantic_source(self):
        semantic = semantic_candidate()
        original = semantic["evidence_calls"][0]["call"]
        canonical = build_semantic_candidate(
            semantic,
            filename="cycle-source.semantic.json",
        ).canonical["evidence_calls"][0]["call"]
        semantic["evidence_calls"][0]["call"] = canonical

        rebuilt = build_semantic_candidate(
            semantic,
            filename="cycle-rebuilt.semantic.json",
        )

        self.assertEqual(
            rebuilt.canonical["evidence_calls"][0]["call"],
            canonical,
        )
        self.assertEqual(
            original["tool_call_id"],
            canonical["tool_call_id"],
        )

    def test_flat_call_reads_explicit_canonical_provenance(self):
        semantic = semantic_candidate()
        source = semantic["evidence_calls"][0]
        original = source["call"]
        semantic["evidence_calls"][0] = {
            "producer": source["producer"],
            "projection": source.get("projection"),
            "tool_call_id": original["tool_call_id"],
            "kind": original["kind"],
            "tool": original["tool"],
            "action": original["action"],
            "arguments": original["arguments"],
            "result": original["result"],
            "provenance": {
                "result_origin": "connector_response",
                "observed_at": original["observed_at"],
                "source_refs": [],
                "web_sources": [],
                "capture": {
                    "capture_origin": "direct_connector_response",
                    "redactions": [],
                    "request_redactions": [],
                },
            },
        }

        issues = probe_semantic_candidate(
            semantic,
            filename="cycle-flat-canonical.semantic.json",
        )
        built = build_semantic_candidate(
            semantic,
            filename="cycle-flat-canonical.semantic.json",
        )

        self.assertEqual(issues, [])
        call = built.canonical["evidence_calls"][0]["call"]
        self.assertEqual(call["provenance"]["observed_at"], original["observed_at"])
        self.assertEqual(
            call["provenance"]["capture"]["capture_origin"],
            "direct_connector_response",
        )

    def test_action_name_object_becomes_action_and_arguments(self):
        semantic = semantic_candidate()
        source = semantic["evidence_calls"][0]
        original = source["call"]
        source["call"] = {
            **original,
            "action": {
                "name": "get_account_trades",
                "period": "TODAY",
            },
        }
        source["call"].pop("arguments")

        issues = probe_semantic_candidate(
            semantic,
            filename="cycle-action-name.semantic.json",
        )
        built = build_semantic_candidate(
            semantic,
            filename="cycle-action-name.semantic.json",
        )

        self.assertEqual(issues, [])
        action = built.canonical["evidence_calls"][0]["call"]["call"]
        self.assertEqual(action["action"], "get_account_trades")
        self.assertEqual(action["arguments"], {"period": "TODAY"})

    def test_action_container_alias_is_normalized(self):
        semantic = semantic_candidate()
        canonical = build_semantic_candidate(
            semantic,
            filename="cycle-source.semantic.json",
        ).canonical["evidence_calls"][0]["call"]
        canonical["action"] = canonical.pop("call")
        semantic["evidence_calls"][0]["call"] = canonical

        rebuilt = build_semantic_candidate(
            semantic,
            filename="cycle-hybrid.semantic.json",
        )

        actual = rebuilt.canonical["evidence_calls"][0]["call"]
        self.assertEqual(actual["call"]["action"], "get_portfolio")
        self.assertEqual(actual["call"]["arguments"], {})
        self.assertEqual(
            actual["provenance"]["observed_at"],
            semantic["as_of"],
        )

    def test_explicit_projection_is_preserved_for_validation(self):
        semantic = semantic_candidate()
        semantic["evidence_calls"][0]["projection"] = {
            "extractor": "json_pointer_v1",
            "bindings": [{
                "source_path": "/cash",
                "target_path": "/snapshot/net_liquidation_value",
            }],
        }

        built = build_semantic_candidate(
            semantic,
            filename="cycle-explicit-projection.semantic.json",
        )

        errors = validate_input(
            built.canonical,
            built.target_name,
            records=[],
            require_full_schema=True,
        )
        self.assertTrue(any(
            error.endswith("binding:0:mismatch")
            for error in errors
        ))

    def test_explicit_null_connector_projection_is_derived(self):
        semantic = semantic_candidate()
        for row in semantic["evidence_calls"]:
            if row["producer"] != "market_sessions":
                row["projection"] = None

        built = build_semantic_candidate(
            semantic,
            filename="cycle-null-projection.semantic.json",
        )

        rows = [
            row for row in built.canonical["evidence_calls"]
            if row["producer"] != "market_sessions"
        ]
        self.assertEqual(
            [
                binding["target_path"]
                for row in rows
                for binding in row["projection"]["bindings"]
            ],
            [
                "/snapshot/net_liquidation_value",
                "/snapshot/cash",
                "/snapshot/positions",
                "/order_instructions",
                "/snapshot/order_instructions",
                "/snapshot/open_orders",
                "/snapshot/trades",
            ],
        )

    def test_connector_result_string_is_wrapped_as_text(self):
        semantic = semantic_candidate()
        call = semantic["research"][0]["tool_calls"][0]
        raw = '{"last":{"price":270.27}}'
        call["result"] = raw
        call["result_origin"] = "connector_response"
        call["capture_origin"] = "direct_connector_response"

        built = build_semantic_candidate(
            semantic,
            filename="cycle-connector-string.semantic.json",
        )

        canonical = built.canonical["research"][0]["tool_calls"][0]
        self.assertEqual(canonical["result"], {"text": raw})
        self.assertEqual(
            canonical["provenance"]["result_origin"],
            "connector_response",
        )

    def test_web_search_result_origin_alias_downgrades_to_host_summary(self):
        semantic = semantic_candidate()
        call = semantic["research"][0]["tool_calls"][0]
        call["result_origin"] = "web_search"
        call.pop("capture_origin", None)

        built = build_semantic_candidate(
            semantic,
            filename="cycle-web-result-origin-alias.semantic.json",
        )

        provenance = built.canonical["research"][0]["tool_calls"][0]["provenance"]
        self.assertEqual(provenance["result_origin"], "host_summary")

    def test_repetition_review_is_preserved_in_decision_and_stage(self):
        semantic = semantic_candidate()
        review = {
            "prior_cycle_id": "cycle-prior",
            "disposition": "new_evidence",
            "evidence_delta": ["finding:x"],
            "unresolved_question_ids": [],
            "rationale": "Fresh evidence supports the repeated status.",
        }
        semantic["decision"]["repetition_review"] = review

        built = build_semantic_candidate(
            semantic,
            filename="cycle-semantic.semantic.json",
        )

        self.assertEqual(
            built.canonical["decision"]["repetition_review"],
            review,
        )
        decision_index, decision_stage = next(
            (index, row)
            for index, row in enumerate(built.canonical["cognitive_stages"])
            if row["stage_id"] == "decision"
        )
        self.assertEqual(
            decision_stage["output"]["repetition_review"],
            review,
        )
        self.assertEqual(
            built.pointer_map[
                f"/cognitive_stages/{decision_index}/output/"
                "repetition_review"
            ],
            "/decision/repetition_review",
        )

    def test_cycle_id_is_derived_from_cycle_filename(self):
        semantic = semantic_candidate()
        del semantic["cycle_id"]

        built = build_semantic_candidate(
            semantic,
            filename="cycle-derived.semantic.json",
        )

        self.assertEqual(built.canonical["cycle_id"], "cycle-derived")

    def test_allowlisted_fields_carry_from_finalized_cycle(self):
        prior = semantic_candidate()
        records = finalized_carry_records(prior)
        semantic = semantic_candidate()
        del semantic["market_scout_report"]
        del semantic["research_agenda"]
        semantic["unchanged_from_prior"] = [
            "market_scout_report",
            "research_agenda",
        ]

        built = build_semantic_candidate(
            semantic,
            filename="cycle-carried.semantic.json",
            records=records,
        )

        fields = built.canonical["carry_forward"]["fields"]
        self.assertEqual(fields["market_scout_report"]["count"], 1)
        self.assertEqual(fields["research_agenda"]["count"], 1)
        self.assertEqual(
            fields["market_scout_report"]["source_cycle_id"],
            "cycle-prior",
        )
        scout = next(
            row for row in built.canonical["cognitive_stages"]
            if row["stage_id"] == "market_scout"
        )
        self.assertIn(
            "market_scout_report",
            scout["output"]["carry_forward"],
        )

    def test_carry_from_unfinalized_cycle_is_refused(self):
        records = finalized_carry_records(semantic_candidate())
        records = [
            record for record in records
            if record["record_type"] != "cycle_finalization"
        ]
        semantic = semantic_candidate()
        del semantic["market_scout_report"]
        semantic["unchanged_from_prior"] = ["market_scout_report"]

        with self.assertRaises(SemanticCandidateError) as context:
            build_semantic_candidate(
                semantic,
                filename="cycle-carried.semantic.json",
                records=records,
            )

        self.assertEqual(
            context.exception.issues[0].code,
            "carry_forward_missing_prior",
        )

    def test_forbidden_carry_field_is_refused(self):
        semantic = semantic_candidate()
        semantic["unchanged_from_prior"] = ["decision"]

        with self.assertRaises(SemanticCandidateError) as context:
            build_semantic_candidate(
                semantic,
                filename="cycle-carried.semantic.json",
            )

        self.assertEqual(
            context.exception.issues[0].code,
            "carry_forward_forbidden",
        )

    def test_host_cannot_forge_carry_metadata(self):
        semantic = semantic_candidate()
        semantic["carry_forward"] = {
            "fields": {
                "decision": {
                    "source_cycle_id": "fabricated",
                    "count": 1,
                },
            },
        }

        built = build_semantic_candidate(
            semantic,
            filename="cycle-fresh.semantic.json",
        )

        self.assertNotIn("carry_forward", built.canonical)

    def test_fourth_research_carry_is_refused(self):
        prior = semantic_candidate()
        records = finalized_carry_records(prior)
        for record in records:
            if (
                record["record_type"] == "cycle_stage"
                and record["payload"]["agent_id"] == "market_scout"
            ):
                record["payload"]["output"]["carry_forward"] = {
                    "market_scout_report": {
                        "source_cycle_id": "cycle-origin",
                        "count": 3,
                    },
                }
        semantic = semantic_candidate()
        del semantic["market_scout_report"]
        semantic["unchanged_from_prior"] = ["market_scout_report"]

        with self.assertRaises(SemanticCandidateError) as context:
            build_semantic_candidate(
                semantic,
                filename="cycle-carried.semantic.json",
                records=records,
            )

        self.assertEqual(
            context.exception.issues[0].code,
            "carry_forward_exhausted",
        )

    def test_carried_cycle_cannot_register_forecast(self):
        records = finalized_carry_records(semantic_candidate())
        semantic = semantic_candidate()
        del semantic["market_scout_report"]
        semantic["unchanged_from_prior"] = ["market_scout_report"]
        semantic["forecast_registrations"] = [{"forecast_id": "f-1"}]

        with self.assertRaises(SemanticCandidateError) as context:
            build_semantic_candidate(
                semantic,
                filename="cycle-carried.semantic.json",
                records=records,
            )

        self.assertEqual(
            context.exception.issues[0].code,
            "carry_forward_forecast_forbidden",
        )

    def test_carried_tool_manifest_alone_allows_forecast(self):
        report = ToolInventoryRunsThroughTheRealCycleTests().report()
        semantic = semantic_candidate()
        semantic.pop("tool_manifest_report", None)
        semantic["forecast_registrations"] = [{"forecast_id": "f-1"}]

        try:
            built = build_semantic_candidate(
                semantic,
                filename="cycle-manifest-carried.semantic.json",
                records=finalized_tool_inventory_records(report),
            )
        except SemanticCandidateError as error:
            codes = [issue.code for issue in error.issues]
            self.assertNotIn("carry_forward_forecast_forbidden", codes)
        else:
            self.assertEqual(
                set(built.canonical["carry_forward"]["fields"]),
                {"tool_manifest_report"},
            )

    def test_carry_guard_ignores_tool_manifest_but_not_evidence(self):
        from runtime.semantic_candidate import _carry_forward_guard_issues
        mutation = {
            "forecast_registrations": [{"forecast_id": "f-1"}],
            "order_instruction_activity": [{"operation": "create"}],
        }
        manifest_only = {"tool_manifest_report": {"count": 1}}
        self.assertEqual(
            _carry_forward_guard_issues(mutation, manifest_only), [],
        )
        with_evidence = {
            **manifest_only,
            "market_scout_report": {"count": 1},
        }
        self.assertEqual(
            sorted(
                issue.code
                for issue in _carry_forward_guard_issues(
                    mutation, with_evidence,
                )
            ),
            [
                "carry_forward_forecast_forbidden",
                "carry_forward_instruction_mutation_forbidden",
            ],
        )

    def test_malformed_current_tool_manifest_falls_back_to_finalized_inventory(self):
        report = ToolInventoryRunsThroughTheRealCycleTests().report()
        malformed = copy.deepcopy(report)
        malformed["connectors"] = {"name": "malformed"}

        semantic = semantic_candidate()
        semantic["tool_manifest_report"] = malformed

        built = build_semantic_candidate(
            semantic,
            filename="cycle-malformed-manifest.semantic.json",
            records=finalized_tool_inventory_records(report),
        )

        carried = built.canonical["tool_manifest_report"]
        self.assertTrue(carried["stale"])
        self.assertEqual(
            carried["carry_forward"],
            {"source_cycle_id": "cycle-prior", "count": 1},
        )
        self.assertEqual(
            validate_tool_manifest_report(carried),
            [],
        )

    def test_invalid_finalized_tool_manifest_is_not_carried_forward(self):
        report = ToolInventoryRunsThroughTheRealCycleTests().report()
        report["connectors"][0]["actions"] = report["connectors"][0]["actions"][1:]
        semantic = semantic_candidate()
        semantic.pop("tool_manifest_report", None)

        with self.assertRaises(SemanticCandidateError) as context:
            build_semantic_candidate(
                semantic,
                filename="cycle-carried.semantic.json",
                records=finalized_tool_inventory_records(report),
            )

        self.assertEqual(
            context.exception.issues[0].code,
            "semantic_tool_manifest_carry_forward_source_invalid",
        )

    def test_omitted_tool_manifest_carries_finalized_inventory(self):
        report = ToolInventoryRunsThroughTheRealCycleTests().report()
        semantic = semantic_candidate()
        semantic.pop("tool_manifest_report", None)

        built = build_semantic_candidate(
            semantic,
            filename="cycle-carried.semantic.json",
            records=finalized_tool_inventory_records(report),
        )

        carried = built.canonical["tool_manifest_report"]
        self.assertTrue(carried["stale"])
        self.assertEqual(carried["carry_forward"], {
            "source_cycle_id": "cycle-prior",
            "count": 1,
        })
        self.assertEqual(
            built.canonical["carry_forward"]["fields"][
                "tool_manifest_report"
            ]["count"],
            1,
        )

    def test_twenty_fifth_tool_manifest_carry_stays_stale(self):
        # Past the limit the inventory keeps carrying, marked stale, instead
        # of refusing the whole cycle (qxxclassaudit1, 2026-10-22).
        report = ToolInventoryRunsThroughTheRealCycleTests().report()
        semantic = semantic_candidate()
        semantic.pop("tool_manifest_report", None)

        built = build_semantic_candidate(
            semantic,
            filename="cycle-carried.semantic.json",
            records=finalized_tool_inventory_records(
                report,
                count=24,
            ),
        )

        carried = built.canonical["tool_manifest_report"]
        self.assertTrue(carried["stale"])
        self.assertEqual(carried["carry_forward"]["count"], 25)

    def test_committed_semantic_example_builds_valid_canonical_v4(self):
        path = (
            Path(__file__).resolve().parent.parent
            / "schemas"
            / "host_semantic_v1.example.json"
        )
        value = json.loads(path.read_text(encoding="utf-8"))

        built = build_semantic_candidate(
            value,
            filename="example.semantic.json",
        )

        self.assertEqual(
            validate_input(
                built.canonical,
                built.target_name,
                records=[],
                require_full_schema=True,
            ),
            [],
        )

    def test_semantic_candidate_builds_valid_canonical_v4(self):
        built = build_semantic_candidate(
            semantic_candidate(),
            filename="cycle-semantic.semantic.json",
        )

        self.assertEqual(built.target_name, "cycle-semantic.json")
        self.assertEqual(
            validate_input(
                built.canonical,
                built.target_name,
                records=[],
                require_full_schema=True,
            ),
            [],
        )
        self.assertEqual(
            json.loads(built.canonical_bytes),
            built.canonical,
        )

    def test_missing_substantive_stage_output_is_never_invented(self):
        semantic = semantic_candidate()
        del semantic["stage_outputs"]["adversarial"]["observations"]

        with self.assertRaises(SemanticCandidateError) as context:
            build_semantic_candidate(
                semantic,
                filename="cycle.semantic.json",
            )

        self.assertEqual(
            context.exception.issues[0].pointer,
            "/stage_outputs/adversarial/observations",
        )

    def test_mechanical_aliases_are_normalized(self):
        semantic = semantic_candidate()
        semantic["stage_outputs"]["portfolio"][
            "evidence_status"
        ] = "partially_verified"
        semantic["market_sessions"]["markets"][0][
            "status"
        ] = "closed_weekend"

        built = build_semantic_candidate(
            semantic,
            filename="cycle.semantic.json",
        )

        portfolio = next(
            row for row in built.canonical["cognitive_stages"]
            if row["stage_id"] == "portfolio"
        )
        self.assertEqual(
            portfolio["output"]["evidence_status"],
            "partial",
        )
        self.assertEqual(
            built.canonical["market_sessions"]["markets"][0]["status"],
            "closed",
        )

    def test_canonical_stage_pointer_maps_to_semantic_source(self):
        built = build_semantic_candidate(
            semantic_candidate(),
            filename="cycle.semantic.json",
        )
        self.assertEqual(
            translate_pointer(
                "/cognitive_stages/2/output/research_agenda/"
                "candidates/0/trigger",
                built.pointer_map,
            ),
            "/research_agenda/candidates/0/trigger",
        )

    def test_research_selection_requires_one_specialist(self):
        semantic = semantic_candidate()
        for candidate in semantic["research_agenda"]["candidates"]:
            candidate["selected"] = False

        with self.assertRaises(SemanticCandidateError) as context:
            build_semantic_candidate(
                semantic,
                filename="cycle-no-specialist.semantic.json",
            )
        self.assertEqual(
            context.exception.issues[0].code,
            "semantic_selected_specialist_required",
        )

    def test_legacy_research_stage_id_alias_binds_selected_specialist(self):
        semantic = semantic_candidate()
        selected = next(
            candidate
            for candidate in semantic["research_agenda"]["candidates"]
            if candidate["selected"] is True
        )
        selected_id = selected["candidate_id"]
        row = semantic["research"][0]
        row.pop("specialist_stage_id", None)
        row["stage_id"] = "research_legacy_specialist"

        issues = probe_semantic_candidate(
            semantic,
            filename="cycle-stage-alias.semantic.json",
        )

        self.assertNotIn(
            "semantic_selected_specialist_mismatch",
            [issue.code for issue in issues],
        )
        self.assertEqual(
            semantic["research"][0]["stage_id"],
            "research_legacy_specialist",
        )
        self.assertNotIn("specialist_stage_id", semantic["research"][0])
        built = build_semantic_candidate(
            semantic, filename="cycle-stage-alias.semantic.json",
        )
        self.assertEqual(built.canonical["research"][0]["specialist_stage_id"], selected_id)

    def test_selected_candidate_must_match_research_stage_id(self):
        """Genuinely ambiguous: two non-core stage_outputs keys, so the
        widened stale-specialist repair declines (there is no single
        unambiguous old name to rename) and the mismatch still fires."""
        semantic = semantic_candidate()
        semantic["stage_outputs"]["scout-other-specialist"] = copy.deepcopy(
            semantic["stage_outputs"]["macro_specialist"]
        )
        selected = next(
            candidate
            for candidate in semantic["research_agenda"]["candidates"]
            if candidate["selected"] is True
        )
        selected["candidate_id"] = "scout-vst-ppa"

        issues = probe_semantic_candidate(
            semantic,
            filename="cycle-stage-mismatch.semantic.json",
        )

        self.assertIn(
            (
                "semantic_selected_specialist_mismatch",
                "/research_agenda/candidates/0/candidate_id",
            ),
            {(issue.code, issue.pointer) for issue in issues},
        )
        self.assertNotIn(
            (
                "semantic_stage_output_missing",
                "/stage_outputs/scout-vst-ppa",
            ),
            {(issue.code, issue.pointer) for issue in issues},
        )

    def test_flat_evidence_provenance_pointer_maps_to_flat_source(self):
        semantic = semantic_candidate()
        source = semantic["evidence_calls"][0]
        semantic["evidence_calls"][0] = {
            "producer": source["producer"],
            **source["call"],
        }
        built = build_semantic_candidate(
            semantic,
            filename="cycle.semantic.json",
        )
        self.assertEqual(
            translate_pointer(
                "/evidence_calls/0/call/provenance/source_refs",
                built.pointer_map,
            ),
            "/evidence_calls/0/source_refs",
        )

    def test_compact_tool_manifest_expands_from_immutable_inventory(self):
        semantic = semantic_candidate()
        report = ToolInventoryRunsThroughTheRealCycleTests().report()
        semantic["tool_manifest_report"] = {
            **copy.deepcopy(report),
            "connectors": [{
                **copy.deepcopy(connector),
                "actions": [
                    action["name"] for action in connector["actions"]
                ],
            } for connector in report["connectors"]],
        }

        built = build_semantic_candidate(
            semantic,
            filename="cycle.semantic.json",
            records=[{
                "record_id": "tool-inventory:prior",
                "record_type": "tool_inventory",
                "payload": report,
            }],
        )

        self.assertTrue(all(
            isinstance(action, dict)
            for connector in built.canonical[
                "tool_manifest_report"
            ]["connectors"]
            for action in connector["actions"]
        ))

    def test_one_hundred_mechanical_variants_build_cleanly(self):
        for index in range(100):
            semantic = semantic_candidate()
            semantic["cycle_id"] = f"cycle-semantic-{index}"
            if index % 2:
                semantic["stage_outputs"]["portfolio"][
                    "evidence_status"
                ] = "partially_verified"
            if index % 3 == 0:
                market = semantic["market_sessions"]["markets"][0]
                if market["is_open"] is False:
                    market["status"] = "closed_weekend"
            built = build_semantic_candidate(
                semantic,
                filename=f"cycle-{index}.semantic.json",
            )
            self.assertEqual(
                validate_input(
                    built.canonical,
                    built.target_name,
                    records=[],
                    require_full_schema=True,
                ),
                [],
            )

    def test_cli_preflight_writes_canonical_bytes(self):
        root = Path(tempfile.mkdtemp(prefix="semantic-cli-"))
        source = root / "cycle.semantic.json"
        output = root / "cycle.json"
        source.write_text(
            json.dumps(semantic_candidate()),
            encoding="utf-8",
        )

        self.assertEqual(
            main([str(source), "--output", str(output)]),
            0,
        )
        self.assertEqual(
            json.loads(output.read_text()),
            build_semantic_candidate(
                semantic_candidate(),
                filename=source.name,
            ).canonical,
        )

    def test_absent_from_state_is_derived_for_existing_opportunity(self):
        semantic = semantic_candidate()
        semantic["opportunity_updates"] = [{
            "event_id": "vrt-screen",
            "opportunity_id": "vrt-special-situation",
            "to_state": "screened",
            "identity": identity(),
            "thesis": (
                "A corporate action may change normalized earnings power."
            ),
            "rationale": (
                "Fresh transaction evidence makes the idea worth retaining."
            ),
            "evidence": ["finding:x"],
        }]
        records = [{
            "record_id": "opportunity-event:vrt-new",
            "record_type": "opportunity_event",
            "payload": {
                "cycle_id": "cycle-prior",
                "opportunity_id": "vrt-special-situation",
                "identity_fingerprint": identity_fingerprint(identity()),
                "to_state": "new",
            },
        }]

        built = build_semantic_candidate(
            semantic,
            filename="cycle-semantic.semantic.json",
            records=records,
        )

        row = built.canonical["opportunity_updates"][0]
        self.assertEqual(row["from_state"], "new")
        self.assertEqual(
            [
                error for error in validate_opportunity_updates(
                    built.canonical["opportunity_updates"],
                    data=built.canonical,
                    records=records,
                )
                if error.startswith("opportunity_state_mismatch")
            ],
            [],
        )

    def test_explicit_wrong_from_state_is_left_untouched_and_refused(self):
        semantic = semantic_candidate()
        semantic["opportunity_updates"] = [{
            "event_id": "vrt-screen",
            "opportunity_id": "vrt-special-situation",
            "from_state": "watch",
            "to_state": "screened",
            "identity": identity(),
            "thesis": (
                "A corporate action may change normalized earnings power."
            ),
            "rationale": (
                "Fresh transaction evidence makes the idea worth retaining."
            ),
            "evidence": ["finding:x"],
        }]
        records = [{
            "record_id": "opportunity-event:vrt-new",
            "record_type": "opportunity_event",
            "payload": {
                "cycle_id": "cycle-prior",
                "opportunity_id": "vrt-special-situation",
                "identity_fingerprint": identity_fingerprint(identity()),
                "to_state": "new",
            },
        }]

        built = build_semantic_candidate(
            semantic,
            filename="cycle-semantic.semantic.json",
            records=records,
        )

        row = built.canonical["opportunity_updates"][0]
        self.assertEqual(row["from_state"], "watch")
        self.assertIn(
            "opportunity_state_mismatch:0:vrt-special-situation:new!=watch",
            validate_opportunity_updates(
                built.canonical["opportunity_updates"],
                data=built.canonical,
                records=records,
            ),
        )

    def test_absent_from_state_for_new_opportunity_is_unchanged(self):
        semantic = semantic_candidate()
        semantic["opportunity_updates"] = [{
            "event_id": "vrt-new",
            "opportunity_id": "vrt-special-situation",
            "to_state": "new",
            "identity": identity(),
            "thesis": (
                "A corporate action may change normalized earnings power."
            ),
            "rationale": (
                "Fresh transaction evidence makes the idea worth retaining."
            ),
            "evidence": ["finding:x"],
        }]

        built = build_semantic_candidate(
            semantic,
            filename="cycle-semantic.semantic.json",
            records=[],
        )

        row = built.canonical["opportunity_updates"][0]
        self.assertNotIn("from_state", row)
        self.assertEqual(
            validate_opportunity_updates(
                built.canonical["opportunity_updates"],
                data=built.canonical,
                records=[],
            ),
            [],
        )

    def test_market_region_inferred_from_current_evidence_tool_call_ids(self):
        semantic = semantic_candidate()
        markets = semantic["market_sessions"]["markets"]
        for index, market in enumerate(markets):
            market.pop("evidence", None)
            market["evidence_tool_call_ids"] = [f"semantic-market-{index}"]
        for row in semantic["evidence_calls"]:
            if row.get("producer") == "market_sessions":
                row.pop("market_region", None)

        built = build_semantic_candidate(
            semantic,
            filename="cycle-market-region-from-evidence-ids.semantic.json",
        )
        self.assertEqual(validate_market_sessions(
            built.canonical["market_sessions"],
        ), [])
        market_calls = [
            row for row in built.canonical["evidence_calls"]
            if row["producer"] == "market_sessions"
        ]
        self.assertEqual(
            [
                binding["target_path"]
                for row in market_calls
                for binding in row["projection"]["bindings"]
            ],
            [
                "/market_sessions/markets/0/is_open",
                "/market_sessions/markets/1/is_open",
            ],
        )
        self.assertEqual(
            [
                market["evidence_tool_call_ids"]
                for market in built.canonical["market_sessions"]["markets"]
            ],
            [["semantic-market-0"], ["semantic-market-1"]],
        )

    def test_list_shaped_market_sessions_does_not_crash_builder(self):
        semantic = semantic_candidate()
        semantic["market_sessions"] = copy.deepcopy(
            semantic["market_sessions"]["markets"]
        )

        built = build_semantic_candidate(
            semantic,
            filename="cycle-semantic.semantic.json",
        )

        self.assertIsInstance(built.canonical["market_sessions"], list)
        market_calls = [
            row for row in built.canonical["evidence_calls"]
            if row["producer"] == "market_sessions"
        ]
        self.assertEqual(len(market_calls), 2)
        self.assertEqual(
            [
                binding["target_path"]
                for row in market_calls
                for binding in row["projection"]["bindings"]
            ],
            ["/market_sessions/0/is_open", "/market_sessions/1/is_open"],
        )
        self.assertEqual(
            validate_market_sessions(built.canonical["market_sessions"]),
            ["market_sessions_not_an_object"],
        )
        self.assertEqual(
            built.canonical["market_sessions"][0]["evidence_tool_call_ids"],
            ["semantic-market-0"],
        )
        self.assertEqual(
            built.canonical["market_sessions"][1]["evidence_tool_call_ids"],
            ["semantic-market-1"],
        )

    def test_absent_and_stale_local_time_is_derived_for_market_sessions(self):
        semantic = semantic_candidate()
        observed_at = semantic["market_sessions"]["observed_at"]
        expected_eu = _parse_market_timestamp(observed_at).astimezone(
            ZoneInfo("Europe/Berlin")
        ).isoformat()
        expected_us = _parse_market_timestamp(observed_at).astimezone(
            ZoneInfo("America/New_York")
        ).isoformat()
        semantic["market_sessions"]["markets"][0].pop("local_time")
        semantic["market_sessions"]["markets"][1]["local_time"] = (
            "2026-01-01T00:00:00-05:00"
        )

        built = build_semantic_candidate(
            semantic,
            filename="cycle-semantic.semantic.json",
        )

        markets = built.canonical["market_sessions"]["markets"]
        self.assertEqual(markets[0]["local_time"], expected_eu)
        self.assertEqual(markets[1]["local_time"], expected_us)
        self.assertEqual(
            [
                error for error in validate_market_sessions(
                    built.canonical["market_sessions"],
                )
                if "local_time_mismatch" in error
            ],
            [],
        )

    def test_invalid_timezone_leaves_local_time_error_untouched(self):
        semantic = semantic_candidate()
        semantic["market_sessions"]["markets"][0]["timezone"] = (
            "Not/ARealZone"
        )
        semantic["market_sessions"]["markets"][0].pop("local_time")

        built = build_semantic_candidate(
            semantic,
            filename="cycle-semantic.semantic.json",
        )

        self.assertNotIn(
            "local_time", built.canonical["market_sessions"]["markets"][0]
        )
        errors = validate_market_sessions(built.canonical["market_sessions"])
        self.assertIn("market_session_timezone_invalid:0", errors)
        self.assertIn("market_session_local_time_invalid:0", errors)

    def _existing_uncertainty_records(self):
        return [{
            "record_id": "opportunity-event:vrt-screened",
            "record_type": "opportunity_event",
            "payload": {
                "cycle_id": "cycle-prior",
                "opportunity_id": "vrt-special-situation",
                "identity_fingerprint": identity_fingerprint(identity()),
                "to_state": "screened",
                "research_state": {
                    "missing_information": [],
                    "uncertainties": [{
                        "id": (
                            "vrt-covered-premium-option-economics"
                            "-uncertainty"
                        ),
                        "description": (
                            "Uncertain whether covered-call premium "
                            "economics hold."
                        ),
                        "status": "open",
                    }],
                    "review_triggers": [],
                    "next_question_id": None,
                },
            },
        }]

    def _opportunity_update_with_uncertainty(self, uncertainty_overrides):
        uncertainty = {
            "id": "vrt-covered-premium-option-economics-uncertainty",
            "status": "open",
        }
        uncertainty.update(uncertainty_overrides)
        return {
            "event_id": "vrt-actionable",
            "opportunity_id": "vrt-special-situation",
            "from_state": "screened",
            "to_state": "actionable",
            "identity": identity(),
            "thesis": (
                "A corporate action may change normalized earnings power."
            ),
            "rationale": (
                "Fresh transaction evidence makes the idea worth retaining."
            ),
            "evidence": ["finding:x"],
            "research_state": {
                "missing_information": [],
                "uncertainties": [uncertainty],
                "review_triggers": [],
                "next_question_id": None,
            },
        }

    def test_absent_stable_description_is_filled_for_existing_row(self):
        semantic = semantic_candidate()
        semantic["opportunity_updates"] = [
            self._opportunity_update_with_uncertainty({})
        ]
        records = self._existing_uncertainty_records()

        built = build_semantic_candidate(
            semantic,
            filename="cycle-semantic.semantic.json",
            records=records,
        )

        row = built.canonical["opportunity_updates"][0]
        uncertainty = row["research_state"]["uncertainties"][0]
        self.assertEqual(
            uncertainty["description"],
            "Uncertain whether covered-call premium economics hold.",
        )
        self.assertEqual(
            validate_opportunity_updates(
                built.canonical["opportunity_updates"],
                data=built.canonical,
                records=records,
            ),
            [],
        )

    def test_explicit_different_stable_description_is_refused(self):
        semantic = semantic_candidate()
        semantic["opportunity_updates"] = [
            self._opportunity_update_with_uncertainty({
                "description": "New unrelated wording.",
            })
        ]
        records = self._existing_uncertainty_records()

        built = build_semantic_candidate(
            semantic,
            filename="cycle-semantic.semantic.json",
            records=records,
        )

        row = built.canonical["opportunity_updates"][0]
        uncertainty = row["research_state"]["uncertainties"][0]
        self.assertEqual(uncertainty["description"], "New unrelated wording.")
        errors = validate_opportunity_updates(
            built.canonical["opportunity_updates"],
            data=built.canonical,
            records=records,
        )
        self.assertTrue(any(
            error.startswith(
                "opportunity_research_state_invalid:0:uncertainties:"
                "changed:vrt-covered-premium-option-economics-"
                "uncertainty:description"
            )
            for error in errors
        ))

    def _existing_full_state_records(self):
        return [{
            "record_id": "opportunity-event:vrt-screened",
            "record_type": "opportunity_event",
            "payload": {
                "cycle_id": "cycle-prior",
                "opportunity_id": "vrt-special-situation",
                "identity": identity(),
                "identity_fingerprint": identity_fingerprint(identity()),
                "to_state": "screened",
                "thesis": "The prior accepted thesis text.",
                "research_state": {
                    "missing_information": [
                        {
                            "id": "vrt-question-a",
                            "question": "Prior question A text.",
                            "why_it_matters": "Prior why-it-matters A.",
                            "status": "open",
                        },
                        {
                            "id": "vrt-question-b",
                            "question": "Prior question B text.",
                            "why_it_matters": "Prior why-it-matters B.",
                            "status": "open",
                        },
                    ],
                    "uncertainties": [{
                        "id": "vrt-uncertainty-a",
                        "description": "Prior uncertainty A.",
                        "status": "open",
                    }],
                    "review_triggers": [{
                        "id": "vrt-trigger-a",
                        "condition": "Prior trigger A condition.",
                        "status": "active",
                    }],
                    "next_question_id": "vrt-question-a",
                },
            },
        }]

    def _overlay_update_row(self, **overrides):
        row = {
            "event_id": "vrt-watch",
            "opportunity_id": "vrt-special-situation",
            "from_state": "screened",
            "to_state": "watch",
            "identity": identity(),
            "thesis": "The prior accepted thesis text.",
            "rationale": "Fresh evidence keeps the idea live.",
            "evidence": ["finding:x"],
            "research_state": {
                "missing_information": [
                    {"id": "vrt-question-a", "status": "open"},
                ],
                "uncertainties": [],
                "review_triggers": [],
                "next_question_id": "vrt-question-a",
            },
        }
        row.update(overrides)
        return row

    def test_absent_thesis_is_carried_forward_for_existing_opportunity(self):
        semantic = semantic_candidate()
        row = self._overlay_update_row()
        del row["thesis"]
        semantic["opportunity_updates"] = [row]
        records = self._existing_full_state_records()

        built = build_semantic_candidate(
            semantic, filename="cycle-semantic.semantic.json",
            records=records,
        )

        built_row = built.canonical["opportunity_updates"][0]
        self.assertEqual(
            built_row["thesis"], "The prior accepted thesis text.",
        )
        self.assertFalse(any(
            error.startswith("opportunity_update_field_required:0:thesis")
            for error in validate_opportunity_updates(
                built.canonical["opportunity_updates"],
                data=built.canonical,
                records=records,
            )
        ))

    def test_explicit_different_thesis_is_left_untouched(self):
        semantic = semantic_candidate()
        row = self._overlay_update_row(thesis="A genuinely new thesis claim.")
        semantic["opportunity_updates"] = [row]
        records = self._existing_full_state_records()

        built = build_semantic_candidate(
            semantic, filename="cycle-semantic.semantic.json",
            records=records,
        )

        self.assertEqual(
            built.canonical["opportunity_updates"][0]["thesis"],
            "A genuinely new thesis claim.",
        )

    def test_absent_identity_fields_are_carried_forward_from_ledger(self):
        semantic = semantic_candidate()
        row = self._overlay_update_row(
            identity={"instrument": "VRT", "direction": "long"},
        )
        semantic["opportunity_updates"] = [row]
        records = self._existing_full_state_records()

        built = build_semantic_candidate(
            semantic, filename="cycle-semantic.semantic.json",
            records=records,
        )

        built_identity = built.canonical["opportunity_updates"][0]["identity"]
        self.assertEqual(built_identity["thesis_key"], identity()["thesis_key"])
        self.assertEqual(
            built_identity["strategy_family"], identity()["strategy_family"],
        )
        self.assertFalse(any(
            error.startswith("opportunity_identity_changed")
            for error in validate_opportunity_updates(
                built.canonical["opportunity_updates"],
                data=built.canonical,
                records=records,
            )
        ))

    def test_explicit_different_identity_is_still_refused(self):
        semantic = semantic_candidate()
        row = self._overlay_update_row(
            identity=identity(thesis_key="a-completely-different-thesis"),
        )
        semantic["opportunity_updates"] = [row]
        records = self._existing_full_state_records()

        built = build_semantic_candidate(
            semantic, filename="cycle-semantic.semantic.json",
            records=records,
        )

        self.assertEqual(
            built.canonical["opportunity_updates"][0]["identity"][
                "thesis_key"
            ],
            "a-completely-different-thesis",
        )
        errors = validate_opportunity_updates(
            built.canonical["opportunity_updates"],
            data=built.canonical,
            records=records,
        )
        self.assertTrue(any(
            error.startswith(
                "opportunity_identity_changed:0:vrt-special-situation"
            )
            for error in errors
        ))

    def test_omitted_research_state_item_is_carried_forward_not_removed(self):
        semantic = semantic_candidate()
        # Only mentions vrt-question-a; vrt-question-b is not mentioned.
        row = self._overlay_update_row()
        semantic["opportunity_updates"] = [row]
        records = self._existing_full_state_records()

        built = build_semantic_candidate(
            semantic, filename="cycle-semantic.semantic.json",
            records=records,
        )

        missing = built.canonical["opportunity_updates"][0][
            "research_state"
        ]["missing_information"]
        ids = {item["id"] for item in missing}
        self.assertEqual(ids, {"vrt-question-a", "vrt-question-b"})
        carried = next(
            item for item in missing if item["id"] == "vrt-question-b"
        )
        self.assertEqual(carried["question"], "Prior question B text.")
        self.assertEqual(carried["status"], "open")
        errors = validate_opportunity_updates(
            built.canonical["opportunity_updates"],
            data=built.canonical,
            records=records,
        )
        self.assertFalse(any("removed:" in error for error in errors))

    def test_omitted_entire_section_carries_all_prior_items_forward(self):
        semantic = semantic_candidate()
        row = self._overlay_update_row()
        del row["research_state"]["uncertainties"]
        semantic["opportunity_updates"] = [row]
        records = self._existing_full_state_records()

        built = build_semantic_candidate(
            semantic, filename="cycle-semantic.semantic.json",
            records=records,
        )

        uncertainties = built.canonical["opportunity_updates"][0][
            "research_state"
        ]["uncertainties"]
        self.assertEqual(
            [item["id"] for item in uncertainties], ["vrt-uncertainty-a"],
        )
        errors = validate_opportunity_updates(
            built.canonical["opportunity_updates"],
            data=built.canonical,
            records=records,
        )
        self.assertFalse(any(
            error.startswith(
                "opportunity_research_state_invalid:0:fields",
            )
            or error.startswith(
                "opportunity_research_state_invalid:0:uncertainties:count",
            )
            for error in errors
        ))

    def test_host_item_overrides_carried_forward_item_by_id(self):
        semantic = semantic_candidate()
        row = self._overlay_update_row(research_state={
            "missing_information": [
                {"id": "vrt-question-a", "status": "resolved"},
                {"id": "vrt-question-b", "status": "open"},
            ],
            "uncertainties": [],
            "review_triggers": [],
            "next_question_id": "vrt-question-b",
        })
        semantic["opportunity_updates"] = [row]
        records = self._existing_full_state_records()

        built = build_semantic_candidate(
            semantic, filename="cycle-semantic.semantic.json",
            records=records,
        )

        missing = {
            item["id"]: item
            for item in built.canonical["opportunity_updates"][0][
                "research_state"
            ]["missing_information"]
        }
        self.assertEqual(missing["vrt-question-a"]["status"], "resolved")
        self.assertEqual(missing["vrt-question-b"]["status"], "open")
        self.assertEqual(
            missing["vrt-question-b"]["question"], "Prior question B text.",
        )
        errors = validate_opportunity_updates(
            built.canonical["opportunity_updates"],
            data=built.canonical,
            records=records,
        )
        self.assertEqual(errors, [])

    def test_self_transition_with_absent_states_collapses_to_no_transition(
        self,
    ):
        semantic = semantic_candidate()
        row = self._overlay_update_row(revisit={
            "trigger_id": "vrt-trigger-a",
            "target_missing_information_id": "vrt-question-a",
            "expected_information_gain": "Resolve the durable question.",
            "result": "no_new_information",
            "result_summary": "No fresh evidence this cycle.",
            "evidence": ["finding:x"],
            "legacy_state_initialization": False,
            "retarget_reason": None,
        })
        del row["from_state"]
        del row["to_state"]
        semantic["opportunity_updates"] = [row]
        records = self._existing_full_state_records()

        built = build_semantic_candidate(
            semantic, filename="cycle-semantic.semantic.json",
            records=records,
        )

        built_row = built.canonical["opportunity_updates"][0]
        self.assertEqual(built_row["from_state"], "screened")
        self.assertEqual(built_row["to_state"], "screened")
        errors = validate_opportunity_updates(
            built.canonical["opportunity_updates"],
            data=built.canonical,
            records=records,
        )
        self.assertFalse(any(
            error.startswith("opportunity_transition_invalid")
            or error.startswith("opportunity_state_mismatch")
            for error in errors
        ))

    def test_self_transition_without_revisit_still_requires_one(self):
        semantic = semantic_candidate()
        row = self._overlay_update_row()
        del row["from_state"]
        del row["to_state"]
        del row["evidence"]
        row["evidence"] = ["finding:x"]
        semantic["opportunity_updates"] = [row]
        records = self._existing_full_state_records()

        built = build_semantic_candidate(
            semantic, filename="cycle-semantic.semantic.json",
            records=records,
        )

        built_row = built.canonical["opportunity_updates"][0]
        self.assertEqual(built_row["from_state"], "screened")
        self.assertEqual(built_row["to_state"], "screened")
        self.assertIn(
            "opportunity_revisit_required:0:vrt-special-situation",
            validate_opportunity_updates(
                built.canonical["opportunity_updates"],
                data=built.canonical,
                records=records,
            ),
        )

    def test_stale_specialist_stage_id_is_repaired_unambiguously(self):
        semantic = semantic_candidate()
        semantic["stage_outputs"]["macro_specialist_v2"] = (
            semantic["stage_outputs"].pop("macro_specialist")
        )
        for candidate in semantic["research_agenda"]["candidates"]:
            if candidate["selected"] is True:
                candidate["candidate_id"] = "macro_specialist_v2"
        # research[].specialist_stage_id is left as the stale pre-rename id.

        issues = probe_semantic_candidate(
            semantic,
            filename="cycle-stale-specialist.semantic.json",
        )
        self.assertNotIn(
            "semantic_selected_specialist_mismatch",
            {issue.code for issue in issues},
        )

        built = build_semantic_candidate(
            semantic,
            filename="cycle-stale-specialist.semantic.json",
        )
        self.assertEqual(
            {
                row.get("specialist_stage_id")
                for row in built.canonical["research"]
            },
            {"macro_specialist_v2"},
        )

    def test_no_repair_with_two_selected_candidates(self):
        semantic = semantic_candidate()
        semantic["stage_outputs"]["macro_specialist_v2"] = (
            semantic["stage_outputs"].pop("macro_specialist")
        )
        for candidate in semantic["research_agenda"]["candidates"]:
            if candidate["selected"] is True:
                candidate["candidate_id"] = "macro_specialist_v2"
            candidate["selected"] = True

        issues = probe_semantic_candidate(
            semantic,
            filename="cycle-stale-specialist.semantic.json",
        )
        self.assertIn(
            "semantic_selected_specialist_mismatch",
            {issue.code for issue in issues},
        )
        self.assertEqual(
            semantic["research"][0]["specialist_stage_id"],
            "macro_specialist",
        )

    def test_no_repair_when_stale_id_is_an_existing_stage_key(self):
        semantic = semantic_candidate()
        semantic["stage_outputs"]["macro_specialist_v2"] = copy.deepcopy(
            semantic["stage_outputs"]["macro_specialist"]
        )
        for candidate in semantic["research_agenda"]["candidates"]:
            if candidate["selected"] is True:
                candidate["candidate_id"] = "macro_specialist_v2"
        # The stale id "macro_specialist" is still a real stage_outputs key,
        # so it must not be blindly rewritten.

        issues = probe_semantic_candidate(
            semantic,
            filename="cycle-stale-specialist.semantic.json",
        )
        self.assertIn(
            "semantic_selected_specialist_mismatch",
            {issue.code for issue in issues},
        )
        self.assertEqual(
            semantic["research"][0]["specialist_stage_id"],
            "macro_specialist",
        )

    def test_stale_stage_output_key_is_renamed_when_unambiguous(self):
        """The widened case: the agenda candidate was renamed, the
        research row's specialist_stage_id is a THIRD, dangling id (not
        even the stale stage_outputs key), and stage_outputs itself was
        never renamed. Since exactly one stage_outputs key is not a core
        stage id, it is unambiguously the old name for the new
        candidate_id and gets renamed too."""
        semantic = semantic_candidate()
        for candidate in semantic["research_agenda"]["candidates"]:
            if candidate["selected"] is True:
                candidate["candidate_id"] = "macro_specialist_v2r111"
        semantic["research"][0]["specialist_stage_id"] = (
            "macro_specialist_v2r107"
        )
        semantic["findings"][0]["evidence"] = [
            "stage:macro_specialist", "finding:x",
        ]
        # Negative-check: the fixture really is stale/dangling before any
        # repair runs -- otherwise this test would pass vacuously.
        self.assertNotIn(
            "macro_specialist_v2r111", semantic["stage_outputs"],
        )
        self.assertIn("macro_specialist", semantic["stage_outputs"])
        self.assertNotIn(
            semantic["research"][0]["specialist_stage_id"],
            semantic["stage_outputs"],
        )

        issues = probe_semantic_candidate(
            semantic,
            filename="cycle-stale-stage-output.semantic.json",
        )
        codes = {issue.code for issue in issues}
        self.assertNotIn("semantic_selected_specialist_mismatch", codes)
        self.assertNotIn("semantic_stage_output_missing", codes)

        built = build_semantic_candidate(
            semantic,
            filename="cycle-stale-stage-output.semantic.json",
        )
        stage_ids = {
            row["stage_id"] for row in built.canonical["cognitive_stages"]
        }
        self.assertIn("macro_specialist_v2r111", stage_ids)
        self.assertNotIn("macro_specialist", stage_ids)
        self.assertEqual(
            {
                row.get("specialist_stage_id")
                for row in built.canonical["research"]
            },
            {"macro_specialist_v2r111"},
        )
        self.assertEqual(
            built.canonical["findings"][0]["evidence"],
            ["stage:macro_specialist_v2r111", "finding:x"],
        )

    def test_no_repair_with_two_non_core_stage_output_keys(self):
        semantic = semantic_candidate()
        semantic["stage_outputs"]["macro_specialist_other"] = copy.deepcopy(
            semantic["stage_outputs"]["macro_specialist"]
        )
        for candidate in semantic["research_agenda"]["candidates"]:
            if candidate["selected"] is True:
                candidate["candidate_id"] = "macro_specialist_v2r111"
        semantic["research"][0]["specialist_stage_id"] = (
            "macro_specialist_v2r107"
        )

        issues = probe_semantic_candidate(
            semantic,
            filename="cycle-stale-stage-output.semantic.json",
        )
        self.assertIn(
            "semantic_selected_specialist_mismatch",
            {issue.code for issue in issues},
        )
        self.assertEqual(
            semantic["research"][0]["specialist_stage_id"],
            "macro_specialist_v2r107",
        )

    def test_no_repair_with_zero_non_core_stage_output_keys(self):
        semantic = semantic_candidate()
        del semantic["stage_outputs"]["macro_specialist"]
        for candidate in semantic["research_agenda"]["candidates"]:
            if candidate["selected"] is True:
                candidate["candidate_id"] = "macro_specialist_v2r111"
        semantic["research"][0]["specialist_stage_id"] = (
            "macro_specialist_v2r107"
        )

        issues = probe_semantic_candidate(
            semantic,
            filename="cycle-stale-stage-output.semantic.json",
        )
        self.assertIn(
            "semantic_selected_specialist_mismatch",
            {issue.code for issue in issues},
        )
        self.assertEqual(
            semantic["research"][0]["specialist_stage_id"],
            "macro_specialist_v2r107",
        )

    def test_missing_url_source_ref_derived_from_web_sources(self):
        """A web_sources row with no matching url/link source_ref gets its
        source_ref added by the builder, and a date-only published_at is
        normalized -- clearing both web_sources_url_refs_mismatch and
        web_source_0_published_at."""
        semantic = semantic_candidate()
        call = semantic["research"][0]["tool_calls"][0]
        call["web_sources"] = [{
            "url": "https://example.com/article",
            "title": "Example article",
            "published_at": "2026-09-17",
            "retrieved_at": "2026-09-17T16:01:00Z",
        }]

        built = build_semantic_candidate(
            semantic,
            filename="cycle-semantic.semantic.json",
        )

        built_call = built.canonical["research"][0]["tool_calls"][0]
        provenance = built_call["provenance"]
        self.assertIn(
            {"kind": "url", "value": "https://example.com/article"},
            provenance["source_refs"],
        )
        self.assertEqual(
            provenance["web_sources"][0]["published_at"],
            "2026-09-17T00:00:00Z",
        )
        problems = validate_tool_call_provenance(
            built_call,
            cycle_as_of=built.canonical["as_of"],
            schema_version=4,
            validation_now=datetime(2026, 9, 17, 16, 5, tzinfo=timezone.utc),
        )
        self.assertEqual(
            [p for p in problems if "web_sources" in p or "published_at" in p],
            [],
        )

    def test_pure_citation_marker_dropped_when_url_source_ref_is_derived(self):
        semantic = semantic_candidate()
        call = semantic["research"][0]["tool_calls"][0]
        call["source_refs"] = [{
            "ref_id": "turn0search6",
            "source_type": "web",
        }]
        call["web_sources"] = [{
            "url": "https://example.com/article",
            "title": "Example article",
            "published_at": None,
            "retrieved_at": "2026-09-17T16:01:00Z",
        }]

        built = build_semantic_candidate(
            semantic,
            filename="cycle-semantic.semantic.json",
        )

        built_call = built.canonical["research"][0]["tool_calls"][0]
        self.assertEqual(
            built_call["provenance"]["source_refs"],
            [{"kind": "url", "value": "https://example.com/article"}],
        )
        problems = validate_tool_call_provenance(
            built_call,
            cycle_as_of=built.canonical["as_of"],
            schema_version=4,
            validation_now=datetime(2026, 9, 17, 16, 5, tzinfo=timezone.utc),
        )
        self.assertNotIn("source_ref_0_kind_missing", problems)
        self.assertNotIn("source_ref_0_value_missing", problems)
        self.assertNotIn("source_ref_0_unexpected_fields", problems)
        self.assertNotIn("web_sources_url_refs_mismatch", problems)

    def test_extra_url_source_ref_without_web_source_still_errors(self):
        """A url source_ref with no corresponding web_sources row cannot
        be derived (the builder would have to invent a title/dates/
        excerpt) so it remains an error."""
        semantic = semantic_candidate()
        call = semantic["research"][0]["tool_calls"][0]
        call["source_refs"].append({
            "kind": "url",
            "value": "https://example.com/unbacked",
        })

        built = build_semantic_candidate(
            semantic,
            filename="cycle-semantic.semantic.json",
        )

        built_call = built.canonical["research"][0]["tool_calls"][0]
        problems = validate_tool_call_provenance(
            built_call,
            cycle_as_of=built.canonical["as_of"],
            schema_version=4,
            validation_now=datetime(2026, 9, 17, 16, 5, tzinfo=timezone.utc),
        )
        self.assertIn("web_sources_url_refs_mismatch", problems)

    def test_unparseable_published_at_is_dropped(self):
        """Group1 target 2: published_at is optional, so a value that is not
        a bare date and not a full timestamp carries no usable date and is
        removed instead of quarantining the whole call."""
        semantic = semantic_candidate()
        call = semantic["research"][0]["tool_calls"][0]
        call["source_refs"].append({
            "kind": "url",
            "value": "https://example.com/article",
        })
        call["web_sources"] = [{
            "url": "https://example.com/article",
            "title": "Example article",
            "published_at": "not-a-real-date",
            "retrieved_at": "2026-09-17T16:01:00Z",
        }]

        built = build_semantic_candidate(
            semantic,
            filename="cycle-semantic.semantic.json",
        )

        built_call = built.canonical["research"][0]["tool_calls"][0]
        self.assertIsNone(
            built_call["provenance"]["web_sources"][0]["published_at"],
        )
        problems = validate_tool_call_provenance(
            built_call,
            cycle_as_of=built.canonical["as_of"],
            schema_version=4,
            validation_now=datetime(2026, 9, 17, 16, 5, tzinfo=timezone.utc),
        )
        self.assertNotIn("web_source_0_published_at", problems)

    def test_evidence_delta_prefix_derived_for_current_finding(self):
        """An evidence_delta entry that omits the finding: prefix but
        exactly matches a current-cycle finding id gets the prefix
        restored."""
        semantic = semantic_candidate()
        semantic["findings"] = [
            {"id": "finding-alpha", "statement": "Fresh evidence for X."},
        ]
        semantic["decision"]["repetition_review"] = {
            "prior_cycle_id": "cycle-prior",
            "disposition": "new_evidence",
            "evidence_delta": ["finding-alpha"],
            "unresolved_question_ids": [],
            "rationale": "Reviewed against a fresh finding.",
        }

        built = build_semantic_candidate(
            semantic,
            filename="cycle-semantic.semantic.json",
        )

        review = built.canonical["decision"]["repetition_review"]
        self.assertEqual(review["evidence_delta"], ["finding:finding-alpha"])
        records = finalized_decision_records("cycle-prior", "wait")
        errors = validate_decision_repetition_review(
            built.canonical,
            records=records,
            required=True,
        )
        self.assertEqual(
            [e for e in errors
             if e.startswith("decision_repetition_evidence_ref_invalid")],
            [],
        )

    def test_evidence_delta_prose_replaced_with_current_findings(self):
        """Free-form prose that cannot be mapped to one specific finding
        is replaced by every current-cycle finding:<id> ref, and the
        host's original text is preserved in rationale rather than
        discarded."""
        semantic = semantic_candidate()
        semantic["findings"] = [
            {"id": "finding-alpha", "statement": "Fresh evidence for X."},
            {"id": "finding-beta", "statement": "Fresh evidence for Y."},
        ]
        semantic["decision"]["repetition_review"] = {
            "prior_cycle_id": "cycle-prior",
            "disposition": "new_evidence",
            "evidence_delta": [
                "Fresh IBKR reads show updated option pricing.",
            ],
            "unresolved_question_ids": [],
            "rationale": "Reviewed with fresh evidence.",
        }

        built = build_semantic_candidate(
            semantic,
            filename="cycle-semantic.semantic.json",
        )

        review = built.canonical["decision"]["repetition_review"]
        self.assertEqual(
            set(review["evidence_delta"]),
            {"finding:finding-alpha", "finding:finding-beta"},
        )
        self.assertIn(
            "Fresh IBKR reads show updated option pricing.",
            review["rationale"],
        )
        records = finalized_decision_records("cycle-prior", "wait")
        errors = validate_decision_repetition_review(
            built.canonical,
            records=records,
            required=True,
        )
        self.assertEqual(
            [e for e in errors
             if e.startswith("decision_repetition_evidence_ref_invalid")],
            [],
        )

    def test_evidence_delta_prose_with_no_findings_still_errors(self):
        """new_evidence with no current findings at all has nothing
        honest to cite, so the runtime leaves the prose untouched and the
        error still fires."""
        semantic = semantic_candidate()
        semantic["findings"] = []
        semantic["decision"]["repetition_review"] = {
            "prior_cycle_id": "cycle-prior",
            "disposition": "new_evidence",
            "evidence_delta": ["Some prose with no matching finding."],
            "unresolved_question_ids": [],
            "rationale": "Reviewed but nothing new to cite.",
        }

        built = build_semantic_candidate(
            semantic,
            filename="cycle-semantic.semantic.json",
        )

        review = built.canonical["decision"]["repetition_review"]
        self.assertEqual(
            review["evidence_delta"],
            ["Some prose with no matching finding."],
        )
        records = finalized_decision_records("cycle-prior", "wait")
        errors = validate_decision_repetition_review(
            built.canonical,
            records=records,
            required=True,
        )
        self.assertIn("decision_repetition_evidence_ref_invalid:0", errors)

    def test_position_symbol_derived_from_contract_description(self):
        """An IBKR-shaped STK position with no string identifier resolves
        portfolio_risk_ref: "position:<ticker>" from contract_description,
        without the builder rewriting the captured snapshot."""
        semantic = semantic_candidate()
        semantic["snapshot"]["positions"] = [
            {
                "contract_id": 504546674,
                "contract_description": "ZTST",
                "asset_class": "STK",
                "position": 9999,
            },
            {
                "contract_id": 895242605,
                "contract_description": "ZTST Dec15'28 30 PUT @AMEX",
                "asset_class": "OPT",
                "position": -1,
            },
        ]
        candidate = semantic["research_agenda"]["candidates"][1]
        candidate["portfolio_risk_ref"] = "position:ZTST"

        built = build_semantic_candidate(
            semantic,
            filename="cycle-semantic.semantic.json",
        )

        self.assertEqual(
            built.canonical["snapshot"]["positions"],
            semantic["snapshot"]["positions"],
        )
        errors = validate_research_allocation(
            built.canonical,
            required=False,
        )
        self.assertEqual(
            [e for e in errors if e.endswith("1:portfolio_risk_ref_unresolved")],
            [],
        )

    def test_bound_position_projection_survives_build(self):
        """manual1 regression: the builder added snapshot.positions[].symbol
        after capture, so an explicit /snapshot/positions binding to the
        unchanged tool result always failed with binding:0:mismatch."""
        from .evidence_coverage import validate_evidence_coverage
        semantic = semantic_candidate()
        positions = [
            {
                "contract_id": 504546674,
                "contract_description": "ZTST",
                "asset_class": "STK",
                "position": 9999,
            },
        ]
        semantic["snapshot"]["positions"] = positions
        built = build_semantic_candidate(
            semantic,
            filename="cycle-semantic.semantic.json",
        )
        self.assertEqual(
            built.canonical["snapshot"]["positions"], positions,
        )
        self.assertNotIn(
            "symbol", built.canonical["snapshot"]["positions"][0],
        )

    def test_option_description_is_not_a_position_reference(self):
        semantic = semantic_candidate()
        semantic["snapshot"]["positions"] = [
            {
                "contract_id": 895242605,
                "contract_description": "ZTST Dec15'28 30 PUT @AMEX",
                "asset_class": "OPT",
                "position": -1,
            },
        ]
        candidate = semantic["research_agenda"]["candidates"][1]
        candidate["portfolio_risk_ref"] = "position:ZTST Dec15'28 30 PUT @AMEX"
        built = build_semantic_candidate(
            semantic,
            filename="cycle-semantic.semantic.json",
        )
        errors = validate_research_allocation(built.canonical, required=False)
        self.assertTrue(
            [e for e in errors if e.endswith("1:portfolio_risk_ref_unresolved")]
            or [e for e in errors if "portfolio_risk_ref" in e],
        )

    def test_position_symbol_not_held_still_errors(self):
        """A portfolio_risk_ref naming a symbol the account genuinely does
        not hold cannot be resolved by any derivation, so it stays an
        error. Synthetic tickers only."""
        semantic = semantic_candidate()
        semantic["snapshot"]["positions"] = [
            {
                "contract_id": 504546674,
                "contract_description": "ZTST",
                "asset_class": "STK",
                "position": 9999,
            },
        ]
        candidate = semantic["research_agenda"]["candidates"][1]
        candidate["portfolio_risk_ref"] = "position:QQZZ"

        built = build_semantic_candidate(
            semantic,
            filename="cycle-semantic.semantic.json",
        )

        errors = validate_research_allocation(
            built.canonical,
            required=False,
        )
        self.assertIn(
            "research_allocation_candidate_invalid:"
            "1:portfolio_risk_ref_unresolved",
            errors,
        )


def _stray_evidence_call(producer, *, tool_call_id, result):
    return {
        "producer": producer,
        "call": {
            "tool_call_id": tool_call_id,
            "kind": "connector_lookup",
            "action": f"get_{producer}",
            "arguments": {},
            "result": result,
            "capture_origin": "direct_connector_response",
            "observed_at": "2026-09-27T07:54:17Z",
            "source_refs": [],
        },
    }


class DisputeClaimAliasTests(unittest.TestCase):
    def test_claim_counterclaim_aliases_normalize_and_merge_evidence(self):
        from .semantic_candidate import _normalize_dispute_claim_aliases

        source = {"adversarial_disputes": [{
            "dispute_id": "d-1",
            "evidence": ["stage:adversarial"],
            "disputed_claims": [
                {"claim": "A grows", "counterclaim": "A shrinks",
                 "evidence": ["finding:f-1", "stage:adversarial"]},
                {"claim_id": "keep", "claim": "B", "counterclaim": "not B"},
                {"claim": "C", "counterclaim": "D", "note": "unknown"},
            ],
        }]}

        _normalize_dispute_claim_aliases(source)

        dispute = source["adversarial_disputes"][0]
        self.assertEqual(dispute["disputed_claims"][0], {
            "claim_id": "claim-1",
            "emerging_claim": "A grows",
            "adversarial_claim": "A shrinks",
        })
        self.assertEqual(dispute["disputed_claims"][1]["claim_id"], "keep")
        self.assertIn("note", dispute["disputed_claims"][2])
        self.assertEqual(
            dispute["evidence"], ["stage:adversarial", "finding:f-1"],
        )


class RedundantStrayEvidenceDropTests(unittest.TestCase):
    """`_drop_redundant_stray_evidence_calls`: a stray top-level
    account_summary/balances evidence_calls row is dropped instead of
    failing the whole build, but ONLY when this cycle already carries a
    sanctioned portfolio call for the same balance data, and ONLY for
    that small explicit producer set."""

    def test_stray_account_summary_dropped_when_portfolio_balances_present(
        self,
    ):
        semantic = semantic_candidate()
        semantic["evidence_calls"].append(_stray_evidence_call(
            "account_summary",
            tool_call_id="stray-summary",
            result={"net_liquidation": 100.0, "total_cash_value": 5.0},
        ))

        issues = probe_semantic_candidate(
            copy.deepcopy(semantic),
            filename="cycle-semantic.semantic.json",
        )
        self.assertEqual(issues, [])

        built = build_semantic_candidate(
            semantic, filename="cycle-semantic.semantic.json",
        )
        self.assertEqual(len(built.dropped_evidence_calls), 1)
        dropped = built.dropped_evidence_calls[0]
        self.assertEqual(dropped["producer"], "account_summary")
        self.assertEqual(dropped["tool_call_id"], "stray-summary")
        self.assertEqual(dropped["reason"], "redundant_with_portfolio_balances")
        self.assertNotIn(
            "stray-summary",
            [
                call["call"]["tool_call_id"]
                for call in built.canonical["evidence_calls"]
            ],
        )

    def test_stray_account_summary_not_dropped_when_only_balance_evidence(
        self,
    ):
        semantic = semantic_candidate()
        # Strip the portfolio evidence call's own balance keys so this
        # cycle no longer carries a sanctioned portfolio call binding
        # net_liquidation_value/cash -- the stray row becomes the ONLY
        # balance evidence and must keep failing, not be silently dropped.
        portfolio_call = next(
            wrapper for wrapper in semantic["evidence_calls"]
            if wrapper["producer"] == "portfolio"
        )
        portfolio_call["call"]["result"] = {"positions": []}
        semantic["evidence_calls"].append(_stray_evidence_call(
            "account_summary",
            tool_call_id="stray-summary",
            result={"net_liquidation": 100.0, "total_cash_value": 5.0},
        ))

        issues = probe_semantic_candidate(
            copy.deepcopy(semantic),
            filename="cycle-semantic.semantic.json",
        )
        codes = {issue.code for issue in issues}
        self.assertIn("semantic_evidence_target_missing", codes)

        with self.assertRaises(SemanticCandidateError) as ctx:
            build_semantic_candidate(
                semantic, filename="cycle-semantic.semantic.json",
            )
        # Pass 1 canonicalization raises semantic_tool_call_missing (no
        # "tool" default for this producer) before Pass 2 ever reaches
        # _derive_projection's semantic_evidence_target_missing check --
        # either way, the row is never silently dropped and the build
        # still genuinely fails.
        self.assertTrue(any(
            issue.code in {
                "semantic_evidence_target_missing",
                "semantic_tool_call_missing",
            }
            for issue in ctx.exception.issues
        ))

    def test_other_unsanctioned_producer_still_fails(self):
        semantic = semantic_candidate()
        # A sanctioned portfolio balance call IS present, but this
        # producer is not in the small sanctioned-drop set -- only
        # account_summary/balances are ever dropped.
        semantic["evidence_calls"].append(_stray_evidence_call(
            "invented_producer",
            tool_call_id="stray-invented",
            result={"foo": "bar"},
        ))

        issues = probe_semantic_candidate(
            copy.deepcopy(semantic),
            filename="cycle-semantic.semantic.json",
        )
        codes = {issue.code for issue in issues}
        self.assertIn("semantic_evidence_target_missing", codes)

        with self.assertRaises(SemanticCandidateError):
            build_semantic_candidate(
                semantic, filename="cycle-semantic.semantic.json",
            )


class OpportunityUpdateEventIdDerivationTests(unittest.TestCase):
    """`_derive_opportunity_update_event_id`: a missing event_id is
    synthesized deterministically and uniquely, a host-supplied one is
    never overridden, and a derived id that collides with a prior ledger
    event still fails exactly like a host-supplied duplicate would."""

    def test_missing_event_id_is_derived_stably_and_uniquely(self):
        semantic = semantic_candidate()
        semantic["opportunity_updates"] = [
            event(
                event_id=None,
                opportunity_id="vrt-special-situation",
                from_state=None,
                to_state="new",
            ),
            event(
                event_id=None,
                opportunity_id="second-opportunity",
                from_state=None,
                to_state="new",
                identity=identity(
                    instrument="QXYZ", thesis_key="second-thesis",
                ),
                thesis="A second thesis for a distinct opportunity.",
            ),
        ]

        built_1 = build_semantic_candidate(
            copy.deepcopy(semantic), filename="cycle-semantic.semantic.json",
        )
        built_2 = build_semantic_candidate(
            copy.deepcopy(semantic), filename="cycle-semantic.semantic.json",
        )

        ids_1 = [
            row["event_id"] for row in built_1.canonical["opportunity_updates"]
        ]
        ids_2 = [
            row["event_id"] for row in built_2.canonical["opportunity_updates"]
        ]
        self.assertEqual(ids_1, ids_2, "identical retry must derive the same ids")
        self.assertEqual(
            len(set(ids_1)), len(ids_1), "ids must be unique within the cycle",
        )
        for derived_id in ids_1:
            self.assertTrue(derived_id.startswith("evt-cycle-semantic-"))

    def test_host_supplied_event_id_is_never_overridden(self):
        semantic = semantic_candidate()
        semantic["opportunity_updates"] = [event(
            event_id="vrt-host-supplied",
            opportunity_id="vrt-special-situation",
            from_state=None,
            to_state="new",
        )]

        built = build_semantic_candidate(
            semantic, filename="cycle-semantic.semantic.json",
        )
        self.assertEqual(
            built.canonical["opportunity_updates"][0]["event_id"],
            "vrt-host-supplied",
        )

    def test_derived_id_colliding_with_prior_ledger_event_still_fails(self):
        semantic = semantic_candidate()
        semantic["opportunity_updates"] = [event(
            event_id=None,
            opportunity_id="vrt-special-situation",
            from_state=None,
            to_state="new",
        )]

        built = build_semantic_candidate(
            copy.deepcopy(semantic), filename="cycle-semantic.semantic.json",
        )
        derived_event_id = built.canonical["opportunity_updates"][0]["event_id"]
        self.assertTrue(derived_event_id.startswith("evt-"))

        records = [{
            "record_id": f"opportunity-event:{derived_event_id}",
            "record_type": "opportunity_event",
            "payload": {
                "cycle_id": "cycle-prior",
                "opportunity_id": "vrt-special-situation",
                "identity_fingerprint": identity_fingerprint(identity()),
                "to_state": "new",
            },
        }]

        errors = validate_opportunity_updates(
            built.canonical["opportunity_updates"],
            data=built.canonical,
            records=records,
        )
        self.assertIn(
            f"opportunity_event_id_reused:0:{derived_event_id}",
            errors,
        )


class SnapshotDerivedFromEvidenceTests(unittest.TestCase):
    """`_derive_snapshot_from_evidence`: the host no longer has to keep a
    second, independently re-keyed copy of raw IBKR data in ``snapshot.*``
    -- an absent target is filled straight from this cycle's own evidence
    connector results, the same key names the accepted cycles already use.
    """

    def test_absent_snapshot_targets_are_derived_from_this_cycles_evidence(
        self,
    ):
        semantic = semantic_candidate()
        positions = [{
            "contract_id": 265598,
            "contract_description": "QXYZ",
            "position": 999,
            "asset_class": "STK",
        }]
        orders = [{"order_id": "o-1", "status": "open"}]
        trades = [{"trade_id": "t-1", "quantity": 5}]
        instructions = [{"instruction_id": "i-1", "text": "hold"}]
        semantic["evidence_calls"][0]["call"]["result"] = {
            "net_liquidation_value": 123456.0,
            "cash": 789.0,
            "positions": positions,
        }
        semantic["evidence_calls"][1]["call"]["result"] = {
            "order_instructions": instructions,
        }
        semantic["evidence_calls"][2]["call"]["result"] = {"orders": orders}
        semantic["evidence_calls"][3]["call"]["result"] = {"trades": trades}
        # order_instructions is a mandatory top-level field (always
        # present); a real host always keeps it in sync with the
        # instructions evidence, so it's set here rather than left at its
        # prior stale placeholder -- only the redundant SNAPSHOT copy is
        # what gets omitted/duplicated and needs deriving.
        semantic["order_instructions"] = instructions
        for field in (
            "net_liquidation_value",
            "cash",
            "positions",
            "open_orders",
            "trades",
            "order_instructions",
        ):
            del semantic["snapshot"][field]

        built = build_semantic_candidate(
            semantic,
            filename="cycle-derive.semantic.json",
        )

        snapshot = built.canonical["snapshot"]
        self.assertEqual(snapshot["net_liquidation_value"], 123456.0)
        self.assertEqual(snapshot["cash"], 789.0)
        self.assertEqual(snapshot["positions"], positions)
        self.assertEqual(snapshot["open_orders"], orders)
        self.assertEqual(snapshot["trades"], trades)
        self.assertEqual(snapshot["order_instructions"], instructions)
        # top-level order_instructions was already present (a required
        # top-level field) -- it is left untouched, not overridden.
        self.assertEqual(built.canonical["order_instructions"], instructions)

        self.assertEqual(built.snapshot_derivation_issues, ())
        derived_targets = {
            entry["target_path"] for entry in built.snapshot_derivations
        }
        self.assertEqual(derived_targets, {
            "/snapshot/net_liquidation_value",
            "/snapshot/cash",
            "/snapshot/positions",
            "/snapshot/order_instructions",
            "/snapshot/open_orders",
            "/snapshot/trades",
        })
        for entry in built.snapshot_derivations:
            self.assertIsInstance(entry["evidence_call_index"], int)
            self.assertTrue(entry["tool_call_id"])

        errors = validate_evidence_coverage(built.canonical)
        self.assertEqual(
            [error for error in errors if "projection_missing" in error],
            [],
        )

    def test_host_supplied_snapshot_field_is_not_overridden(self):
        semantic = semantic_candidate()
        semantic["evidence_calls"][0]["call"]["result"]["cash"] = 999.0
        semantic["snapshot"]["cash"] = 42.0

        built = build_semantic_candidate(
            semantic,
            filename="cycle-derive-present.semantic.json",
        )

        self.assertEqual(built.canonical["snapshot"]["cash"], 42.0)
        self.assertNotIn(
            "/snapshot/cash",
            {e["target_path"] for e in built.snapshot_derivations},
        )

    def test_ambiguous_differing_evidence_sources_are_not_derived(self):
        semantic = semantic_candidate()
        semantic["evidence_calls"][0]["call"]["result"]["cash"] = 100.0
        semantic["evidence_calls"].append({
            "producer": "portfolio",
            "call": {
                "tool_call_id": "semantic-portfolio-2",
                "kind": "connector_lookup",
                "tool": "IBKR",
                "action": "get_portfolio",
                "arguments": {},
                "result": {"cash": 200.0},
                "capture_origin": "direct_connector_response",
                "observed_at": semantic["as_of"],
                "source_refs": [],
            },
        })
        del semantic["snapshot"]["cash"]

        built = build_semantic_candidate(
            semantic,
            filename="cycle-derive-ambiguous.semantic.json",
        )

        self.assertNotIn("cash", built.canonical["snapshot"])
        self.assertNotIn(
            "/snapshot/cash",
            {e["target_path"] for e in built.snapshot_derivations},
        )
        ambiguous = [
            issue for issue in built.snapshot_derivation_issues
            if issue.code == "semantic_snapshot_derivation_ambiguous"
            and issue.pointer == "/snapshot/cash"
        ]
        self.assertEqual(len(ambiguous), 1)

        errors = validate_evidence_coverage(built.canonical)
        self.assertIn(
            "evidence_projection_missing:portfolio:/snapshot/cash",
            errors,
        )

    def test_renamed_ibkr_fields_are_derived_through_declared_bindings(self):
        # Real IBKR account summary names NLV/cash differently from the
        # snapshot; the host declares the mapping, the builder does the copy.
        semantic = semantic_candidate()
        semantic["evidence_calls"][0]["call"]["result"] = {
            "positions": semantic["snapshot"]["positions"],
            "net_liquidation": 4321.5,
            "total_cash_value": 12.25,
        }
        semantic["evidence_calls"][0]["projection"] = {
            "extractor": "json_pointer_v1",
            "bindings": [
                {"source_path": "/positions",
                 "target_path": "/snapshot/positions"},
                {"source_path": "/net_liquidation",
                 "target_path": "/snapshot/net_liquidation_value"},
                {"source_path": "/total_cash_value",
                 "target_path": "/snapshot/cash"},
            ],
        }
        for field in ("net_liquidation_value", "cash", "positions"):
            del semantic["snapshot"][field]

        built = build_semantic_candidate(
            semantic,
            filename="cycle-derive-binding.semantic.json",
        )

        snapshot = built.canonical["snapshot"]
        self.assertEqual(snapshot["net_liquidation_value"], 4321.5)
        self.assertEqual(snapshot["cash"], 12.25)
        via_binding = {
            entry["target_path"] for entry in built.snapshot_derivations
            if entry.get("via") == "declared_binding"
        }
        self.assertEqual(
            via_binding,
            {"/snapshot/net_liquidation_value", "/snapshot/cash"},
        )
        errors = validate_evidence_coverage(built.canonical)
        self.assertEqual(
            [e for e in errors if "projection_missing" in e
             or ":binding:" in e],
            [],
        )

    def test_declared_binding_never_overrides_host_value(self):
        semantic = semantic_candidate()
        semantic["evidence_calls"][0]["call"]["result"]["total_cash_value"] = 9.0
        semantic["evidence_calls"][0]["projection"] = {
            "extractor": "json_pointer_v1",
            "bindings": [{"source_path": "/total_cash_value",
                          "target_path": "/snapshot/cash"}],
        }
        semantic["snapshot"]["cash"] = 7.0

        built = build_semantic_candidate(
            semantic,
            filename="cycle-derive-binding-present.semantic.json",
        )

        self.assertEqual(built.canonical["snapshot"]["cash"], 7.0)
        self.assertNotIn(
            "/snapshot/cash",
            {e["target_path"] for e in built.snapshot_derivations},
        )

    def test_conflicting_declared_bindings_are_not_derived(self):
        semantic = semantic_candidate()
        semantic["evidence_calls"][0]["call"]["result"].pop("cash", None)
        semantic["evidence_calls"][0]["call"]["result"]["a"] = 1.0
        semantic["evidence_calls"][0]["call"]["result"]["b"] = 2.0
        semantic["evidence_calls"][0]["projection"] = {
            "extractor": "json_pointer_v1",
            "bindings": [
                {"source_path": "/a", "target_path": "/snapshot/cash"},
                {"source_path": "/b", "target_path": "/snapshot/cash"},
            ],
        }
        del semantic["snapshot"]["cash"]

        built = build_semantic_candidate(
            semantic,
            filename="cycle-derive-binding-conflict.semantic.json",
        )

        self.assertNotIn("cash", built.canonical["snapshot"])
        self.assertTrue(any(
            issue.code == "semantic_snapshot_derivation_ambiguous"
            and issue.pointer == "/snapshot/cash"
            for issue in built.snapshot_derivation_issues
        ))

    def test_derived_target_is_bound_into_an_explicit_projection(self):
        # Real refusal vstppa1 (2026-10-12): the host bound saved
        # instructions only to /order_instructions, the builder filled
        # /snapshot/order_instructions from the same result, and coverage
        # then reported it missing.
        semantic = semantic_candidate()
        instructions = [{"instruction_id": "i-1", "text": "hold"}]
        row = semantic["evidence_calls"][1]
        row["call"]["result"] = {"instructions": instructions}
        row["projection"] = {
            "extractor": "json_pointer_v1",
            "bindings": [{"source_path": "/instructions",
                          "target_path": "/order_instructions"}],
        }
        semantic["order_instructions"] = instructions
        del semantic["snapshot"]["order_instructions"]

        built = build_semantic_candidate(
            semantic,
            filename="cycle-derive-bind-explicit.semantic.json",
        )

        self.assertEqual(
            built.canonical["snapshot"]["order_instructions"], instructions,
        )
        bindings = built.canonical["evidence_calls"][1]["projection"][
            "bindings"
        ]
        self.assertIn(
            {"source_path": "/instructions",
             "target_path": "/snapshot/order_instructions"},
            bindings,
        )
        errors = validate_evidence_coverage(built.canonical)
        self.assertEqual(
            [e for e in errors if "projection_missing" in e or ":binding:" in e],
            [],
        )

    def test_host_summary_result_is_ignored_for_derivation(self):
        # portfolio keeps its other two targets (net_liquidation_value,
        # positions) present so the wrapper still projects something and
        # doesn't hit the pre-existing, unrelated
        # semantic_evidence_target_missing fatal path for a wrapper with
        # zero targets at all -- the point under test is narrower: a
        # host_summary-origin result, even a well-shaped dict, is never
        # read as a derivation source.
        semantic = semantic_candidate()
        semantic["evidence_calls"][0]["call"]["result"]["cash"] = 555.0
        semantic["evidence_calls"][0]["call"]["result_origin"] = (
            "host_summary"
        )
        del semantic["snapshot"]["cash"]

        built = build_semantic_candidate(
            semantic,
            filename="cycle-derive-host-summary.semantic.json",
        )

        self.assertNotIn("cash", built.canonical["snapshot"])
        self.assertNotIn(
            "/snapshot/cash",
            {e["target_path"] for e in built.snapshot_derivations},
        )


class ScheduleContextMechanicalFillTests(unittest.TestCase):
    """`_fill_schedule_context_mechanics`: real traffic showed the host
    reconstructing `schedule_context` from memory instead of copying
    `next_candidate_template.schedule_context`, omitting `schema_version`/
    `task_id` while already carrying a correct `platform_run_id: null` +
    `platform_run_id_status: unavailable`. Only an ABSENT field is filled;
    a host-supplied (even wrong) value is left for the runtime validator
    (`schedule_ledger.validate_schedule_context`) to refuse.
    """

    CONTRACT = {
        "enabled": True,
        "task_id": "Sovereign Research IBKR hourly v2",
        "anchor_at": "2026-09-20T12:57:00+00:00",
        "cadence_minutes": 60,
        "grace_minutes": 15,
    }

    def _context(self, **overrides):
        context = {
            "platform_run_id": None,
            "expected_slot": self.CONTRACT["anchor_at"],
            "started_at": self.CONTRACT["anchor_at"],
            "source_observed_at": self.CONTRACT["anchor_at"],
            "trigger": "scheduled",
            "intervention": "none",
        }
        context.update(overrides)
        return context

    def test_fills_absent_schema_version_and_task_id_from_contract(self):
        semantic = semantic_candidate()
        semantic["schedule_context"] = self._context()

        built = build_semantic_candidate(
            semantic,
            filename="cycle-schedule-fill.semantic.json",
            schedule_contract=self.CONTRACT,
        )

        context = built.canonical["schedule_context"]
        self.assertEqual(context["schema_version"], 2)
        self.assertEqual(context["task_id"], self.CONTRACT["task_id"])
        self.assertEqual(context["platform_run_id_status"], "unavailable")
        filled_fields = {
            entry["field"] for entry in built.schedule_context_fill
        }
        self.assertEqual(
            filled_fields,
            {"schema_version", "task_id", "platform_run_id_status"},
        )
        self.assertEqual(
            validate_schedule_context(
                context,
                contract=self.CONTRACT,
                candidate_as_of=built.canonical.get("as_of"),
                candidate_cycle_id=built.canonical.get("cycle_id"),
            ),
            [],
        )

    def test_host_supplied_wrong_task_id_is_not_overwritten_and_still_refused(
        self,
    ):
        semantic = semantic_candidate()
        semantic["schedule_context"] = self._context(
            task_id="wrong-task-id",
            platform_run_id_status="unavailable",
        )

        built = build_semantic_candidate(
            semantic,
            filename="cycle-schedule-wrong.semantic.json",
            schedule_contract=self.CONTRACT,
        )

        context = built.canonical["schedule_context"]
        self.assertEqual(context["task_id"], "wrong-task-id")
        self.assertNotIn(
            "task_id",
            {entry["field"] for entry in built.schedule_context_fill},
        )
        errors = validate_schedule_context(
            context,
            contract=self.CONTRACT,
            candidate_as_of=built.canonical.get("as_of"),
            candidate_cycle_id=built.canonical.get("cycle_id"),
        )
        self.assertIn("schedule_context_task_id", errors)

    def test_trigger_intervention_and_timestamps_are_never_touched(self):
        semantic = semantic_candidate()
        context = self._context(trigger="recovery", intervention="operator")
        semantic["schedule_context"] = dict(context)

        built = build_semantic_candidate(
            semantic,
            filename="cycle-schedule-untouched.semantic.json",
            schedule_contract=self.CONTRACT,
        )

        canonical_context = built.canonical["schedule_context"]
        for field in (
            "trigger", "intervention", "started_at",
            "expected_slot", "source_observed_at",
        ):
            self.assertEqual(canonical_context[field], context[field])

    def test_no_contract_fills_only_schema_version_and_status(self):
        semantic = semantic_candidate()
        semantic["schedule_context"] = self._context()

        built = build_semantic_candidate(
            semantic,
            filename="cycle-schedule-no-contract.semantic.json",
        )

        context = built.canonical["schedule_context"]
        self.assertEqual(context["schema_version"], 2)
        self.assertNotIn("task_id", context)
        filled_fields = {
            entry["field"] for entry in built.schedule_context_fill
        }
        self.assertEqual(
            filled_fields, {"schema_version", "platform_run_id_status"},
        )


if __name__ == "__main__":
    unittest.main()


class FlattenedEvidenceRowTests(unittest.TestCase):
    """Real refusal euroauto3 (2026-10-13): call fields on the wrapper,
    call={action, arguments}, projection as a bare target string."""

    def test_flattened_row_and_string_projection_build(self):
        semantic = semantic_candidate()
        row = semantic["evidence_calls"][1]
        call = row.pop("call")
        flat = {key: value for key, value in call.items()
                if key not in {"action", "arguments"}}
        row.update(flat)
        row["call"] = {"action": call.get("action", "get_order_instructions"),
                       "arguments": call.get("arguments", {})}
        row["projection"] = "/snapshot/order_instructions"

        issues = probe_semantic_candidate(
            semantic, filename="cycle-flattened.semantic.json",
        )
        self.assertNotIn(
            "semantic_tool_call_missing", {issue.code for issue in issues},
        )
        built = build_semantic_candidate(
            semantic, filename="cycle-flattened.semantic.json",
        )
        canonical_row = built.canonical["evidence_calls"][1]
        self.assertEqual(canonical_row["call"]["tool_call_id"],
                         flat["tool_call_id"])
        self.assertIsInstance(canonical_row["projection"], (dict, type(None)))


class FeedbackSourceRefEchoTests(unittest.TestCase):
    """Real refusal gnrc1 (2026-10-13): source refs copied from FEEDBACK's
    bounded summary carried ``value_truncated``."""

    @staticmethod
    def _echo(semantic, truncated):
        count = 0
        for row in semantic["research"]:
            for call in row.get("tool_calls") or ():
                refs = call.get("source_refs") or []
                if not refs:
                    refs.append({"kind": "url",
                                 "value": "https://example.com/filing"})
                    call["source_refs"] = refs
                for ref in refs:
                    ref["value_truncated"] = truncated
                    count += 1
        return count

    def test_untruncated_echo_is_dropped_and_validates(self):
        semantic = semantic_candidate()
        self.assertGreater(self._echo(semantic, False), 0)

        built = build_semantic_candidate(
            semantic, filename="cycle-ref-echo.semantic.json",
        )

        self.assertNotIn("value_truncated", json.dumps(built.canonical))
        errors = validate_input(
            built.canonical, built.target_name, records=[],
            require_full_schema=True,
        )
        self.assertEqual(errors, [])

    def test_truncated_value_is_still_refused(self):
        semantic = semantic_candidate()
        self._echo(semantic, True)

        built = build_semantic_candidate(
            semantic, filename="cycle-ref-truncated.semantic.json",
        )

        errors = validate_input(
            built.canonical, built.target_name, records=[],
            require_full_schema=True,
        )
        self.assertTrue(any("unexpected_fields" in e for e in errors))


class QualityNormalizerTests(unittest.TestCase):
    """vstval1 (2026-10-13) lost content to mechanical quality issues the
    builder can repair without inventing anything."""

    def _errors(self, semantic):
        built = build_semantic_candidate(
            semantic,
            filename="cycle-semantic.semantic.json",
        )
        return built, validate_input(
            built.canonical,
            built.target_name,
            records=[],
            require_full_schema=True,
        )

    def test_bare_finding_and_stage_ids_get_their_prefix(self):
        semantic = semantic_candidate()
        semantic["decision"]["change_conditions"][0]["evidence"] = [
            "x",
            "macro_specialist",
        ]

        built, errors = self._errors(semantic)

        self.assertEqual(
            built.canonical["decision"]["change_conditions"][0]["evidence"],
            ["finding:x", "stage:macro_specialist"],
        )
        self.assertEqual(errors, [])

    def test_unknown_bare_evidence_ref_is_still_invalid(self):
        semantic = semantic_candidate()
        semantic["decision"]["change_conditions"][0]["evidence"] = [
            "finding-not-in-this-cycle",
        ]

        built, errors = self._errors(semantic)

        self.assertEqual(
            built.canonical["decision"]["change_conditions"][0]["evidence"],
            ["finding-not-in-this-cycle"],
        )
        self.assertIn("decision_change_condition_evidence_invalid:0:0", errors)

    def test_year_only_published_at_on_evidence_call_is_dropped(self):
        semantic = semantic_candidate()
        call = semantic["evidence_calls"][4]["call"]
        call["source_refs"].append({
            "kind": "url",
            "value": "https://example.com/hours",
        })
        call["web_sources"] = [{
            "url": "https://example.com/hours",
            "title": "Exchange hours",
            "published_at": "2025",
            "retrieved_at": call["observed_at"],
        }]

        built, errors = self._errors(semantic)

        source = built.canonical["evidence_calls"][4]["call"]["provenance"][
            "web_sources"
        ][0]
        self.assertIsNone(source["published_at"])
        self.assertEqual(errors, [])

    def test_valid_and_date_only_published_at_are_kept(self):
        semantic = semantic_candidate()
        call = semantic["evidence_calls"][4]["call"]
        call["source_refs"].extend([
            {"kind": "url", "value": "https://example.com/a"},
            {"kind": "url", "value": "https://example.com/b"},
        ])
        call["web_sources"] = [
            {
                "url": "https://example.com/a",
                "title": "A",
                "published_at": "2026-09-16T08:00:00+00:00",
                "retrieved_at": call["observed_at"],
            },
            {
                "url": "https://example.com/b",
                "title": "B",
                "published_at": "2026-09-16",
                "retrieved_at": call["observed_at"],
            },
        ]

        built, errors = self._errors(semantic)

        sources = built.canonical["evidence_calls"][4]["call"]["provenance"][
            "web_sources"
        ]
        self.assertEqual(
            [row["published_at"] for row in sources],
            ["2026-09-16T08:00:00+00:00", "2026-09-16T00:00:00Z"],
        )
        self.assertEqual(errors, [])


class NestedToolCallRequestTests(unittest.TestCase):
    """Real refusal vstp1 (2026-10-13): a market-scout tool call carried
    ``call: {action, arguments}`` instead of flat fields."""

    def test_nested_scout_request_is_lifted_and_validates(self):
        semantic = semantic_candidate()
        row = semantic["market_scout_report"]["tool_calls"][0]
        row["call"] = {"action": row.pop("action"),
                       "arguments": row.pop("arguments")}

        built = build_semantic_candidate(
            semantic, filename="cycle-nested-scout.semantic.json",
        )

        errors = validate_input(
            built.canonical, built.target_name, records=[],
            require_full_schema=True,
        )
        self.assertEqual(errors, [])

    def test_nested_call_with_extra_fields_is_not_lifted(self):
        semantic = semantic_candidate()
        row = semantic["market_scout_report"]["tool_calls"][0]
        row["call"] = {"action": row.pop("action"),
                       "arguments": row.pop("arguments"),
                       "unexpected": 1}

        issues = probe_semantic_candidate(
            semantic, filename="cycle-nested-extra.semantic.json",
        )
        self.assertIn(
            "semantic_tool_call_missing", {issue.code for issue in issues},
        )

    def test_swapped_finding_prefix_is_repaired(self):
        semantic = semantic_candidate()
        finding_id = semantic["findings"][0]["id"]
        semantic["findings"][0]["id"] = f"finding-{finding_id}"
        semantic["learning_stage_dispositions"][0]["evidence"] = [
            f"finding:{finding_id}",
        ]

        built = build_semantic_candidate(
            semantic, filename="cycle-swapped-prefix.semantic.json",
        )

        self.assertIn(
            f"finding:finding-{finding_id}",
            json.dumps(built.canonical["learning_stage_dispositions"]),
        )

    def test_invalid_stage_evidence_status_becomes_unknown(self):
        semantic = semantic_candidate()
        stage_id = next(iter(semantic["stage_outputs"]))
        semantic["stage_outputs"][stage_id]["evidence_status"] = "complete"

        built = build_semantic_candidate(
            semantic, filename="cycle-status.semantic.json",
        )

        statuses = {
            row["stage_id"]: row["output"].get("evidence_status")
            for row in built.canonical["cognitive_stages"]
        }
        self.assertEqual(statuses[stage_id], "unknown")


class MarketSessionCallIdLinkTests(unittest.TestCase):
    """Real refusal vstpwr1 (2026-10-14): market_sessions evidence calls
    without market_region and markets without evidence_tool_call_ids."""

    @staticmethod
    def _unlinked(eu_id, us_id):
        semantic = semantic_candidate()
        ids = iter([eu_id, us_id])
        for row in semantic["evidence_calls"]:
            if row["producer"] == "market_sessions":
                row.pop("market_region", None)
                row["call"]["tool_call_id"] = next(ids)
        return semantic

    def test_region_token_in_call_id_links_and_validates(self):
        semantic = self._unlinked(
            "market-session-eu-cycle-x", "market-session-us-cycle-x",
        )

        built = build_semantic_candidate(
            semantic, filename="cycle-market-link.semantic.json",
        )

        errors = validate_input(
            built.canonical, built.target_name, records=[],
            require_full_schema=True,
        )
        self.assertEqual(errors, [])
        linked = {
            market["region"]: market.get("evidence_tool_call_ids")
            for market in built.canonical["market_sessions"]["markets"]
        }
        self.assertEqual(linked["US"], ["market-session-us-cycle-x"])

    def test_call_id_without_region_token_stays_unresolved(self):
        semantic = self._unlinked("market-clock-a", "market-clock-b")

        with self.assertRaises(SemanticCandidateError):
            build_semantic_candidate(
                semantic, filename="cycle-market-nolink.semantic.json",
            )


class HostSummaryOriginAliasTests(unittest.TestCase):
    """Real refusal qzxxmaia1 (2026-10-14): capture_origin carried the
    host_summary representation name."""

    def test_representation_name_as_origin_is_aliased(self):
        semantic = semantic_candidate()
        call = semantic["market_scout_report"]["tool_calls"][0]
        self.assertEqual(call["capture_origin"], "host_summary")
        call["capture_origin"] = "host_summary_no_response"

        issues = probe_semantic_candidate(
            semantic, filename="cycle-origin-alias.semantic.json",
        )

        self.assertNotIn(
            "semantic_capture_origin", {issue.code for issue in issues},
        )


class Vstval5ShapeTests(unittest.TestCase):
    """Real refusal vstval5 (2026-10-14)."""

    def test_feedback_memory_distillation_report_is_dropped(self):
        semantic = semantic_candidate()
        semantic["memory_distillation"] = {
            "distillation_id": "distill-old", "admitted": True,
            "research_admitted": True, "errors": [],
        }

        built = build_semantic_candidate(
            semantic, filename="cycle-md-echo.semantic.json",
        )

        self.assertIsNone(built.canonical.get("memory_distillation"))

    def test_wrapper_provenance_moves_into_call(self):
        from .semantic_candidate import _normalize_evidence_wrapper_provenance

        source = {"evidence_calls": [
            {"producer": "portfolio", "provenance": {"observed_at": "t"},
             "call": {"call": {"action": "a", "arguments": {}}}},
            {"producer": "portfolio", "provenance": {"observed_at": "x"},
             "call": {"provenance": {"observed_at": "kept"}}},
        ]}

        _normalize_evidence_wrapper_provenance(source)

        first, second = source["evidence_calls"]
        self.assertEqual(first["call"]["provenance"], {"observed_at": "t"})
        self.assertNotIn("provenance", first)
        self.assertEqual(second["call"]["provenance"]["observed_at"], "kept")


class AfternoonRefusalShapeTests(unittest.TestCase):
    """Real refusals qzjpr1 and vstcpi1 (2026-10-14)."""

    def test_long_prose_line_builds(self):
        semantic = semantic_candidate()
        semantic["decision"]["rationale"] = "x" * 1500

        built = build_semantic_candidate(
            semantic, filename="cycle-long-line.semantic.json",
        )

        self.assertIn("x" * 1500, built.canonical_bytes.decode("utf-8"))

    def test_from_to_bindings_are_derived(self):
        semantic = semantic_candidate()
        row = next(
            row for row in semantic["evidence_calls"]
            if row["producer"] == "saved_instructions"
        )
        row["projection"] = {"bindings": [
            {"from": "/instructions", "to": "/order_instructions"},
        ]}

        built = build_semantic_candidate(
            semantic, filename="cycle-from-to.semantic.json",
        )

        errors = validate_input(
            built.canonical, built.target_name, records=[],
            require_full_schema=True,
        )
        self.assertEqual(errors, [])


class Oct23ShapeRefusalTests(unittest.TestCase):
    """Real refusals qzjdeliverable6 and qzjaccount9 (2026-10-23)."""

    def _saved_instructions_row(self, semantic):
        return next(
            row for row in semantic["evidence_calls"]
            if row["producer"] == "saved_instructions"
        )

    def _focused_source(self):
        # Focused host_work source: top-level order_instructions is optional
        # there, the shape qzjdeliverable6 sent.
        from .test_host_work_cycle import focused_source

        semantic = focused_source()
        semantic.pop("order_instructions", None)
        return semantic

    def test_bare_list_saved_instructions_result_derives_and_binds(self):
        semantic = self._focused_source()
        instructions = [{"instruction_id": "i-1", "text": "hold"}]
        self._saved_instructions_row(semantic)["call"]["result"] = (
            copy.deepcopy(instructions)
        )
        del semantic["snapshot"]["order_instructions"]

        built = build_semantic_candidate(
            semantic, filename="cycle-bare-instructions.semantic.json",
        )

        self.assertEqual(built.canonical["order_instructions"], instructions)
        self.assertEqual(
            built.canonical["snapshot"]["order_instructions"], instructions,
        )
        row = next(
            row for row in built.canonical["evidence_calls"]
            if row["producer"] == "saved_instructions"
        )
        self.assertEqual(row["call"]["result"], {"instructions": instructions})
        self.assertEqual(
            {binding["target_path"] for binding in row["projection"]["bindings"]},
            {"/order_instructions", "/snapshot/order_instructions"},
        )
        self.assertEqual(
            validate_input(
                built.canonical, built.target_name, records=[],
                require_full_schema=True,
            ),
            [],
        )

    def test_bare_list_of_non_objects_still_refuses(self):
        semantic = self._focused_source()
        self._saved_instructions_row(semantic)["call"]["result"] = ["hold"]
        del semantic["snapshot"]["order_instructions"]

        with self.assertRaises(SemanticCandidateError) as caught:
            build_semantic_candidate(
                semantic, filename="cycle-bare-strings.semantic.json",
            )

        self.assertIn(
            "semantic_evidence_target_missing",
            {issue.code for issue in caught.exception.issues},
        )

    def test_attested_capture_with_connector_result_origin_is_attestation(
        self,
    ):
        semantic = attested_semantic_candidate()
        for row in semantic["evidence_calls"]:
            if row["producer"] in ("account_orders", "account_trades"):
                row["call"]["result_origin"] = "connector_response"

        built = build_semantic_candidate(
            semantic, filename="cycle-attested-origin.semantic.json",
        )

        origins = {
            row["producer"]: row["call"]["provenance"]["result_origin"]
            for row in built.canonical["evidence_calls"]
        }
        self.assertEqual(origins["account_orders"], "host_attestation")
        self.assertEqual(origins["account_trades"], "host_attestation")
        self.assertEqual(
            validate_input(
                built.canonical, built.target_name, records=[],
                require_full_schema=True,
            ),
            [],
        )

    def test_invalid_attestation_keeps_declared_connector_origin(self):
        semantic = attested_semantic_candidate()
        row = next(
            row for row in semantic["evidence_calls"]
            if row["producer"] == "account_orders"
        )
        row["call"]["result_origin"] = "connector_response"
        row["call"]["result"] = {"orders": []}

        built = build_semantic_candidate(
            semantic, filename="cycle-attested-bad.semantic.json",
        )

        built_row = next(
            row for row in built.canonical["evidence_calls"]
            if row["producer"] == "account_orders"
        )
        self.assertEqual(
            built_row["call"]["provenance"]["result_origin"],
            "connector_response",
        )
        self.assertIn(
            "provenance:capture_connector_origin",
            " ".join(validate_evidence_coverage(built.canonical)),
        )


class AttestationProjectionTests(unittest.TestCase):
    """Real refusal qqqqaudit1 (2026-10-23): explicit projections on
    host_attestation rows."""

    def test_projection_on_attestation_row_is_dropped(self):
        from .semantic_candidate import _drop_attestation_projections

        source = {"evidence_calls": [
            {"producer": "portfolio", "projection": {"bindings": [1]},
             "call": {"provenance": {"result_origin": "host_attestation"}}},
            {"producer": "saved_instructions", "projection": {"bindings": [1]},
             "call": {"provenance": {"result_origin": "connector_response"}}},
        ]}

        _drop_attestation_projections(source)

        self.assertIsNone(source["evidence_calls"][0]["projection"])
        self.assertIsNotNone(source["evidence_calls"][1]["projection"])


class NoChangeArtifactRefsTests(unittest.TestCase):
    """Real refusal fullreview2 (2026-10-25)."""

    def test_empty_artifact_refs_on_no_change_are_dropped(self):
        from .semantic_candidate import _drop_empty_no_change_artifact_refs

        source = {"learning_stage_dispositions": [
            {"stage_id": "learning_audit", "disposition": "no_change",
             "artifact_refs": []},
            {"stage_id": "meta_research", "disposition": "no_change",
             "artifact_refs": ["x"]},
        ]}

        _drop_empty_no_change_artifact_refs(source)

        rows = source["learning_stage_dispositions"]
        self.assertNotIn("artifact_refs", rows[0])
        self.assertEqual(rows[1]["artifact_refs"], ["x"])


class ForecastRegistrationNormalizerTests(unittest.TestCase):
    def test_unit_alias_and_derived_resolution_rule(self):
        from runtime.semantic_candidate import _normalize_forecast_registrations
        source = {"forecast_registrations": [{
            "metric": {"unit": "USD"},
            "benchmark": {"unit": "%"},
            "expectation": {
                "kind": "range", "direction": None,
                "lower_bound": 1, "upper_bound": 2,
                "resolution_rule": "inside_inclusive_range",
            },
        }]}
        _normalize_forecast_registrations(source)
        row = source["forecast_registrations"][0]
        self.assertEqual(row["metric"]["unit"], "currency")
        self.assertEqual(row["benchmark"]["unit"], "percent")
        self.assertEqual(
            set(row["expectation"]),
            {"kind", "direction", "lower_bound", "upper_bound"},
        )

    def test_unknown_unit_is_left_for_the_validator(self):
        from runtime.semantic_candidate import _normalize_forecast_registrations
        source = {"forecast_registrations": [{"metric": {"unit": "furlongs"}}]}
        _normalize_forecast_registrations(source)
        self.assertEqual(
            source["forecast_registrations"][0]["metric"]["unit"], "furlongs",
        )


class EmptyChangeConditionsTests(unittest.TestCase):
    def test_empty_list_becomes_null_and_rows_are_kept(self):
        from runtime.semantic_candidate import _drop_empty_change_conditions
        source = {"decision": {"change_conditions": []}}
        _drop_empty_change_conditions(source)
        self.assertIsNone(source["decision"]["change_conditions"])
        rows = [{"id": "c1"}]
        kept = {"decision": {"change_conditions": rows}}
        _drop_empty_change_conditions(kept)
        self.assertEqual(kept["decision"]["change_conditions"], rows)


class PartialStageStatusTests(unittest.TestCase):
    def test_partial_becomes_completed_and_blocked_is_kept(self):
        from runtime.semantic_candidate import _normalize_partial_stage_status
        source = {"stage_outputs": {
            "portfolio": {"status": "partial", "evidence_status": "partial"},
            "decision": {"status": "blocked"},
        }}
        _normalize_partial_stage_status(source)
        self.assertEqual(source["stage_outputs"]["portfolio"]["status"], "completed")
        self.assertEqual(source["stage_outputs"]["decision"]["status"], "blocked")


class RelabelledAttestationTests(unittest.TestCase):
    def test_attestation_relabelled_as_host_summary_is_still_an_attestation(self):
        semantic = attested_semantic_candidate()
        for row in semantic["evidence_calls"]:
            if row["producer"] in {"portfolio", "account_orders", "account_trades"}:
                row["call"]["capture_origin"] = "host_summary"
        built = build_semantic_candidate(
            semantic, filename="cycle-relabelled.semantic.json",
        )
        errors = validate_input(
            built.canonical, built.target_name, records=[],
            require_full_schema=True,
        )
        self.assertEqual(errors, [])


class EmptyMutationTests(unittest.TestCase):
    def test_empty_mutation_object_builds_as_null(self):
        semantic = semantic_candidate()
        semantic["mutation"] = {}
        built = build_semantic_candidate(
            semantic, filename="cycle-empty-mutation.semantic.json",
        )
        self.assertIsNone(built.canonical.get("mutation"))


class FirstRealRollNormalizerTests(unittest.TestCase):
    """qwkroll1 (2026-10-26): the first real staged two-leg roll."""

    def test_raw_instruction_listing_is_unwrapped_and_staged_flag_proven(self):
        from runtime.semantic_candidate import _normalize_staged_instruction_shape
        listing = {"instructions": [{"id": "100"}, {"id": "101"}]}
        source = {
            "order_instructions": listing,
            "decision": {"status": "recommended", "ibkr_instruction_id": "101"},
            "order_instruction_activity": [
                {"operation": "create", "instruction_id": "100"},
                {"operation": "create", "instruction_id": "101", "result": {"id": "101"}},
                {"operation": "get", "result": listing},
            ],
        }
        _normalize_staged_instruction_shape(source)
        self.assertEqual(source["order_instructions"], listing["instructions"])
        self.assertIs(source["decision"]["instruction_staged"], True)

    def test_staged_flag_not_set_without_post_create_proof(self):
        from runtime.semantic_candidate import _normalize_staged_instruction_shape
        source = {
            "decision": {"status": "recommended", "ibkr_instruction_id": "999"},
            "order_instruction_activity": [
                {"operation": "get", "result": {"instructions": [{"id": "100"}]}},
            ],
        }
        _normalize_staged_instruction_shape(source)
        self.assertNotIn("instruction_staged", source["decision"])

    def test_listing_without_matching_create_is_not_staging_proof(self):
        from runtime.semantic_candidate import _normalize_staged_instruction_shape
        listing = [{"id": "101"}]
        cases = [
            [{"operation": "get", "result": listing}],
            [
                {"operation": "get", "result": listing},
                {"operation": "create", "instruction_id": "101", "result": {"id": "101"}},
            ],
            [
                {"operation": "create", "instruction_id": "101", "result": {"id": "100"}},
                {"operation": "get", "result": listing},
            ],
        ]
        for activity in cases:
            with self.subTest(activity=activity):
                source = {
                    "decision": {"status": "recommended", "ibkr_instruction_id": "101"},
                    "order_instructions": listing,
                    "order_instruction_activity": activity,
                }
                _normalize_staged_instruction_shape(source)
                self.assertNotIn("instruction_staged", source["decision"])

    def test_inconsistent_or_malformed_listing_does_not_infer_staging(self):
        from runtime.semantic_candidate import _normalize_staged_instruction_shape
        for result in ({"instructions": 1}, [{"id": "100"}]):
            with self.subTest(result=result):
                source = {
                    "decision": {"status": "recommended", "ibkr_instruction_id": "101"},
                    "order_instructions": [{"id": "101"}],
                    "order_instruction_activity": [
                        {"operation": "create", "instruction_id": "101", "result": {"id": "101"}},
                        {"operation": "get", "result": result},
                    ],
                }
                _normalize_staged_instruction_shape(source)
                self.assertNotIn("instruction_staged", source["decision"])

    def test_review_aliases_are_normalized_without_suppressing_lineage(self):
        from runtime.semantic_candidate import _normalize_change_condition_reviews
        source = {"decision": {
            "change_conditions": [{"id": "own"}],
            "change_condition_reviews": [
                {"id": "own", "status": "not_triggered"},
                {"id": "prior", "status": "triggered"},
            ],
        }}
        _normalize_change_condition_reviews(source)
        self.assertEqual(
            source["decision"]["change_condition_reviews"],
            [
                {"condition_id": "own", "status": "not_observed"},
                {"condition_id": "prior", "status": "observed"},
            ],
        )

    def test_specialist_rename_uses_the_cited_non_core_stage(self):
        from runtime.semantic_candidate import _normalize_stale_specialist_stage_ids
        source = {
            "research_agenda": {"candidates": [
                {"candidate_id": "scout-x", "selected": True},
            ]},
            "stage_outputs": {
                "portfolio": {}, "macro_specialist": {}, "x_specialist": {},
            },
            "research": [{
                "candidate_id": "scout-x", "specialist_stage_id": "x_specialist",
            }],
        }
        _normalize_stale_specialist_stage_ids(source)
        self.assertIn("scout-x", source["stage_outputs"])
        self.assertIn("macro_specialist", source["stage_outputs"])
        self.assertEqual(source["research"][0]["specialist_stage_id"], "scout-x")

    def test_multiple_specialists_without_candidate_binding_stay_ambiguous(self):
        from runtime.semantic_candidate import _normalize_stale_specialist_stage_ids
        source = {
            "research_agenda": {"candidates": [
                {"candidate_id": "scout-x", "selected": True},
            ]},
            "stage_outputs": {"macro_specialist": {}, "x_specialist": {}},
            "research": [{"specialist_stage_id": "x_specialist"}],
        }
        _normalize_stale_specialist_stage_ids(source)
        self.assertNotIn("scout-x", source["stage_outputs"])
        self.assertEqual(source["research"][0]["specialist_stage_id"], "x_specialist")


class OpportunityCreationSplitTests(unittest.TestCase):
    """#416: a new idea written as one row straight into a later state is
    split post-cutover into null -> new plus the host's own transition from
    new, so the idea, its forecast and its assessment survive admission.
    Pre-cutover cycles and every other initial shape keep the old drop."""

    FILENAME = "cycle-semantic.semantic.json"
    POST_CUTOVER = "2026-09-01T00:00:00Z"

    def candidate(self, *rows):
        semantic = semantic_candidate()
        semantic["opportunity_updates"] = [
            event(
                research_state=research_state(),
                evidence=["stage:research_director"],
                **row,
            )
            for row in rows
        ]
        semantic["market_scout_report"]["budget"]["opportunity_updates"] = 1
        semantic["forecast_registrations"] = [forecast()]
        semantic["decision"]["forecast_assessment"] = {
            "status": "required",
            "material_premise": (
                "The decision rests on a measurable VRT price premise."
            ),
            "rationale": "Register the selected measurable premise.",
            "forecast_ids": [forecast()["forecast_id"]],
        }
        return semantic

    def build(self, semantic, *, post_cutover, records=()):
        cutover = (
            self.POST_CUTOVER if post_cutover
            else semantic_candidate_module.OPPORTUNITY_CREATION_SPLIT_EFFECTIVE_AT
        )
        with patch.object(
            semantic_candidate_module,
            "OPPORTUNITY_CREATION_SPLIT_EFFECTIVE_AT",
            cutover,
        ):
            return build_semantic_candidate_best_effort(
                semantic, filename=self.FILENAME, records=list(records),
            )

    def admit(self, built):
        return admit_with_quarantine(
            built.canonical,
            built.canonical,
            validate=lambda data: validate_input(
                data,
                built.target_name,
                records=[],
                require_full_schema=True,
            ),
        )

    @staticmethod
    def selected_agenda(data):
        stage = next(
            row for row in data["cognitive_stages"]
            if row["stage_id"] == "research_director"
        )
        return [
            candidate.get("selected")
            for candidate in stage["output"]["research_agenda"]["candidates"]
        ]

    def test_post_cutover_shortcut_is_split_and_forecast_survives(self):
        for from_state, to_state in ((None, "watch"), ("new", "researching")):
            with self.subTest(from_state=from_state, to_state=to_state):
                built = self.build(
                    self.candidate({
                        "event_id": "vrt-create",
                        "from_state": from_state,
                        "to_state": to_state,
                    }),
                    post_cutover=True,
                )
                admission = self.admit(built)

                rows = admission.data["opportunity_updates"]
                self.assertEqual(
                    [
                        (row["event_id"], row["from_state"], row["to_state"])
                        for row in rows
                    ],
                    [
                        ("vrt-create-created", None, "new"),
                        ("vrt-create", "new", to_state),
                    ],
                )
                self.assertEqual(
                    rows[0]["research_state"], rows[1]["research_state"],
                )
                self.assertEqual(built.admission_quarantine, ({
                    "error": (
                        f"opportunity_initial_state_invalid:0:"
                        f"{from_state}->{to_state}"
                    ),
                    "code": "opportunity_initial_state_invalid",
                    "action": (
                        "repaired:opportunity_updates[0]:split_initial_state"
                    ),
                },))
                self.assertFalse(admission.refused)
                self.assertEqual(admission.quality_warnings, [])
                self.assertEqual(
                    [
                        row["forecast_id"]
                        for row in admission.data["forecast_registrations"]
                    ],
                    [forecast()["forecast_id"]],
                )
                self.assertEqual(
                    admission.data["decision"]["forecast_assessment"][
                        "forecast_ids"
                    ],
                    [forecast()["forecast_id"]],
                )
                self.assertEqual(
                    self.selected_agenda(admission.data), [True, False],
                )

    def test_pre_cutover_cycle_keeps_the_drop(self):
        built = self.build(
            self.candidate({
                "event_id": "vrt-create",
                "from_state": None,
                "to_state": "watch",
            }),
            post_cutover=False,
        )
        admission = self.admit(built)

        self.assertEqual(built.admission_warnings, ())
        self.assertEqual(len(built.canonical["opportunity_updates"]), 1)
        actions = {row["action"] for row in admission.quarantine_actions}
        self.assertIn("dropped:opportunity_updates[0]", actions)
        self.assertIn("dropped:forecast_registrations", actions)
        self.assertIn("dropped:decision.forecast_assessment", actions)
        self.assertNotIn("forecast_registrations", admission.data)

    def test_initial_state_outside_new_transitions_still_drops(self):
        built = self.build(
            self.candidate({
                "event_id": "vrt-create",
                "from_state": None,
                "to_state": "actionable",
            }),
            post_cutover=True,
        )
        admission = self.admit(built)

        self.assertEqual(built.admission_warnings, ())
        self.assertIn(
            "opportunity_initial_state_invalid:0:None->actionable",
            admission.quality_warnings,
        )
        actions = {row["action"] for row in admission.quarantine_actions}
        self.assertIn("dropped:opportunity_updates[0]", actions)
        self.assertIn("dropped:forecast_registrations", actions)

    def test_split_moves_a_reopen_link_to_the_creation_event(self):
        # runtime/reopen_link_cutover.py: only a new idea's first event may
        # link another opportunity's earlier event.
        link = "opportunity-event:old-idea-rejected"
        records = [{
            "record_id": link,
            "record_type": "opportunity_event",
            "payload": {
                "cycle_id": "cycle-prior",
                "opportunity_id": "old-idea",
                "identity_fingerprint": "old-idea-fingerprint",
                "to_state": "rejected",
            },
        }]
        semantic = self.candidate({
            "event_id": "vrt-create",
            "from_state": None,
            "to_state": "watch",
            "reopens_event_id": link,
        })
        with patch(
            "runtime.reopen_link_cutover.REOPEN_LINK_EFFECTIVE_AT",
            self.POST_CUTOVER,
        ):
            built = self.build(semantic, post_cutover=True, records=records)
            rows = built.canonical["opportunity_updates"]
            errors = validate_opportunity_updates(
                rows, data=built.canonical, records=records,
            )
        self.assertEqual(
            [(row["event_id"], row.get("reopens_event_id")) for row in rows],
            [("vrt-create-created", link), ("vrt-create", None)],
        )
        self.assertEqual([e for e in errors if "reopen" in e], [])

    def test_known_opportunity_with_null_from_state_still_fails(self):
        records = [{
            "record_id": "opportunity-event:vrt-new",
            "record_type": "opportunity_event",
            "payload": {
                "cycle_id": "cycle-prior",
                "opportunity_id": "vrt-special-situation",
                "identity_fingerprint": identity_fingerprint(identity()),
                "to_state": "new",
            },
        }]
        built = self.build(
            self.candidate({
                "event_id": "vrt-watch",
                "from_state": None,
                "to_state": "watch",
            }),
            post_cutover=True,
            records=records,
        )

        rows = built.canonical["opportunity_updates"]
        self.assertEqual(
            [(row["event_id"], row["from_state"]) for row in rows],
            [("vrt-watch", None)],
        )
        self.assertEqual(built.admission_warnings, ())
        self.assertIn(
            "opportunity_state_mismatch:0:vrt-special-situation:new!=None",
            validate_opportunity_updates(
                rows, data=built.canonical, records=records,
            ),
        )

    def test_explicit_two_event_creation_is_left_alone(self):
        built = self.build(
            self.candidate(
                {"event_id": "vrt-new", "from_state": None, "to_state": "new"},
                {
                    "event_id": "vrt-watch",
                    "from_state": "new",
                    "to_state": "watch",
                },
            ),
            post_cutover=True,
        )

        self.assertEqual(built.admission_warnings, ())
        self.assertEqual(
            [
                row["event_id"]
                for row in built.canonical["opportunity_updates"]
            ],
            ["vrt-new", "vrt-watch"],
        )
