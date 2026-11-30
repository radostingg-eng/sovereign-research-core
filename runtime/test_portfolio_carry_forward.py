"""Guarded, field-granular portfolio carry-forward.

The hourly ChatGPT host must publish its semantic candidate through the
GitHub connector every cycle. Every cycle currently has to republish the
full brokerage statement (220 positions, market value, cost basis, cash,
net liquidation) even when nothing could have changed -- and a full
statement is exactly the payload OpenAI's safety classifier stochastically
blocks. This carries ``portfolio_positions`` (snapshot.positions, plus
account_summary/balances if present) and ``portfolio_balances``
(snapshot.net_liquidation_value/cash) forward INDEPENDENTLY:

- positions may carry any time (72h bound while every market is closed,
  tightened to 24h the moment any market is open) as long as
  account_trades shows no new trade since the prior positions observation;
- balances may only ever carry while every market is closed (same trade
  and age guards) -- net_liquidation_value/cash must be a fresh reading
  whenever a market could move them, so decision_outcomes.py's outcome
  measurement stays meaningful.
"""
import copy
import hashlib
import json
import unittest

from .decision_outcomes import ungraded_decisions
from .evidence_coverage import validate_evidence_coverage
from .host_feedback import explain
from .semantic_candidate import (
    SemanticCandidateError,
    build_semantic_candidate,
)
from .semantic_patch import materialize_semantic_patch
from .test_semantic_candidate import (
    attested_semantic_candidate,
    semantic_candidate,
)


PRIOR_CYCLE_ID = "cycle-portfolio-prior"


def _close_all_markets(semantic):
    """Force every region closed, in both the canonical market_sessions
    projection AND the matching evidence call's own result -- the two
    must agree byte-for-byte or evidence_coverage's projection binding
    for that call fails on an unrelated ground (mismatched is_open)."""
    for market in semantic["market_sessions"]["markets"]:
        market["is_open"] = False
        market["status"] = "closed"
    for call in semantic["evidence_calls"]:
        if call["producer"] == "market_sessions":
            call["call"]["result"]["is_open"] = False


def _split_portfolio_evidence(semantic):
    """Replace the fixture's single portfolio evidence call (one result
    carrying all three targets) with the real accepted-cycle shape
    (host_input/cycle-20260926T085726Z-syn07.json): a balances
    call and a separate positions call, so a test can omit either one
    independently."""
    portfolio = next(
        call for call in semantic["evidence_calls"]
        if call["producer"] == "portfolio"
    )
    as_of = portfolio["call"]["observed_at"]
    semantic["evidence_calls"] = [
        call for call in semantic["evidence_calls"]
        if call["producer"] != "portfolio"
    ] + [
        {
            "producer": "portfolio",
            "call": {
                "tool_call_id": "semantic-portfolio-balances",
                "kind": "connector_lookup",
                "tool": "IBKR",
                "action": "get_portfolio_balances",
                "arguments": {},
                "result": {
                    "net_liquidation_value":
                        semantic["snapshot"]["net_liquidation_value"],
                    "cash": semantic["snapshot"]["cash"],
                },
                "capture_origin": "direct_connector_response",
                "observed_at": as_of,
                "source_refs": [],
            },
        },
        {
            "producer": "portfolio",
            "call": {
                "tool_call_id": "semantic-portfolio-positions",
                "kind": "connector_lookup",
                "tool": "IBKR",
                "action": "get_portfolio_positions",
                "arguments": {},
                "result": {"positions": semantic["snapshot"]["positions"]},
                "capture_origin": "direct_connector_response",
                "observed_at": as_of,
                "source_refs": [],
            },
        },
    ]


def _omit_positions(semantic):
    semantic["evidence_calls"] = [
        call for call in semantic["evidence_calls"]
        if call["call"]["tool_call_id"] != "semantic-portfolio-positions"
    ]
    for key in ("positions", "account_summary", "balances"):
        semantic["snapshot"].pop(key, None)


def _omit_balances(semantic):
    semantic["evidence_calls"] = [
        call for call in semantic["evidence_calls"]
        if call["call"]["tool_call_id"] != "semantic-portfolio-balances"
    ]
    for key in ("net_liquidation_value", "cash"):
        semantic["snapshot"].pop(key, None)


def _base_semantic(*, close_markets):
    semantic = semantic_candidate()
    _split_portfolio_evidence(semantic)
    if close_markets:
        _close_all_markets(semantic)
    # else: leave the fixture default (EU closed, US open) -> "any
    # market open" is true.
    return semantic


def _finalized_portfolio_records(
    *,
    cycle_id=PRIOR_CYCLE_ID,
    positions=None,
    balances=None,
):
    """A minimal journal slice satisfying both:
    - runtime.semantic_candidate._latest_finalized_portfolio_field_snapshot
      (a cycle_stage record for the 'portfolio' agent carrying a
      portfolio_positions_snapshot and/or portfolio_balances_snapshot
      output), and
    - accepted_inputs.finalized_cycle_ids's stricter schema_version=1
      causally-linked cycle_finalization shape (portfolio carry-forward
      deliberately holds its prior to the stronger acceptance bar than
      market_scout_report/research_agenda use).
    """
    output = {}
    if positions is not None:
        output["portfolio_positions_snapshot"] = positions
    if balances is not None:
        output["portfolio_balances_snapshot"] = balances
    return [
        {
            "record_id": f"cycle-stage:{cycle_id}:portfolio",
            "record_type": "cycle_stage",
            "payload": {
                "cycle_id": cycle_id,
                "agent_id": "portfolio",
                "output": output,
            },
        },
        {
            "record_id": f"cycle-finalization:{cycle_id}",
            "record_type": "cycle_finalization",
            "caused_by": [f"cycle-receipt:{cycle_id}"],
            "payload": {
                "schema_version": 1,
                "cycle_id": cycle_id,
                "receipt": {"record_id": f"cycle-receipt:{cycle_id}"},
                "input": {"canonical_sha256": "a" * 64},
            },
        },
    ]


def _positions_snapshot(observed_at="2026-09-17T15:00:00Z", positions=()):
    return {"positions": list(positions), "observed_at": observed_at}


def _balances_snapshot(observed_at="2026-09-17T15:00:00Z", nlv=1000.0, cash=250.0):
    return {
        "net_liquidation_value": nlv, "cash": cash, "observed_at": observed_at,
    }


class PortfolioPositionsCarryDuringOpenMarketTests(unittest.TestCase):
    """Operator requirement: it must also work during market hours."""

    def test_legacy_finalized_snapshot_can_seed_first_carry(self):
        semantic = _base_semantic(close_markets=True)
        semantic["unchanged_from_prior"] = ["portfolio_positions"]
        _omit_positions(semantic)
        records = _finalized_portfolio_records()
        records[0]["payload"]["output"] = {
            "snapshot": {
                "positions": [{"symbol": "QZXX"}],
                "as_of": "2026-09-17T15:00:00Z",
            },
        }
        built = build_semantic_candidate(
            semantic, filename="cycle-legacy.semantic.json", records=records,
        )
        self.assertEqual(
            built.canonical["snapshot"]["positions"], [{"symbol": "QZXX"}],
        )
        carried = built.canonical["carry_forward"]["fields"][
            "portfolio_positions"
        ]
        self.assertEqual(carried["source_cycle_id"], PRIOR_CYCLE_ID)
        self.assertEqual(carried["observed_at"], "2026-09-17T15:00:00Z")
        self.assertEqual(validate_evidence_coverage(built.canonical), [])

    def test_legacy_snapshot_without_timestamp_cannot_seed_carry(self):
        semantic = _base_semantic(close_markets=True)
        semantic["unchanged_from_prior"] = ["portfolio_positions"]
        _omit_positions(semantic)
        records = _finalized_portfolio_records()
        records[0]["payload"]["output"] = {
            "snapshot": {"positions": [{"symbol": "QZXX"}]},
        }
        with self.assertRaisesRegex(
            SemanticCandidateError, "portfolio_carry_forward_invalid:no_prior"
        ):
            build_semantic_candidate(
                semantic, filename="cycle-legacy-no-time.semantic.json",
                records=records,
            )

    def test_open_market_no_trades_fresh_balances_positions_carried(self):
        semantic = _base_semantic(close_markets=False)
        semantic["unchanged_from_prior"] = ["portfolio_positions"]
        _omit_positions(semantic)
        # balances stay fresh (not omitted, not declared).

        records = _finalized_portfolio_records(
            positions=_positions_snapshot(
                observed_at="2026-09-17T15:00:00Z",
                positions=[{"symbol": "QZXX", "market_value": 500.0}],
            ),
        )
        built = build_semantic_candidate(
            semantic, filename="cycle-open.semantic.json", records=records,
        )
        self.assertEqual(
            built.canonical["snapshot"]["positions"],
            [{"symbol": "QZXX", "market_value": 500.0}],
        )
        self.assertNotIn(
            "portfolio_balances",
            built.canonical.get("carry_forward", {}).get("fields", {}),
        )
        carried = built.canonical["carry_forward"]["fields"]["portfolio_positions"]
        self.assertEqual(carried["source_cycle_id"], PRIOR_CYCLE_ID)
        self.assertEqual(validate_evidence_coverage(built.canonical), [])

    def test_open_market_positions_older_than_24h_refused(self):
        semantic = _base_semantic(close_markets=False)
        semantic["unchanged_from_prior"] = ["portfolio_positions"]
        _omit_positions(semantic)
        records = _finalized_portfolio_records(
            positions=_positions_snapshot(observed_at="2026-09-16T15:00:00Z"),
        )
        with self.assertRaises(SemanticCandidateError) as ctx:
            build_semantic_candidate(
                semantic, filename="cycle-open-stale.semantic.json",
                records=records,
            )
        self.assertEqual(
            ctx.exception.issues[0].code,
            "portfolio_carry_forward_invalid:prior_too_old",
        )

    def test_open_market_carried_balances_refused(self):
        semantic = _base_semantic(close_markets=False)
        semantic["unchanged_from_prior"] = ["portfolio_balances"]
        _omit_balances(semantic)
        records = _finalized_portfolio_records(
            balances=_balances_snapshot(),
        )
        with self.assertRaises(SemanticCandidateError) as ctx:
            build_semantic_candidate(
                semantic, filename="cycle-open-balances.semantic.json",
                records=records,
            )
        self.assertEqual(
            ctx.exception.issues[0].code,
            "portfolio_carry_forward_invalid:"
            "balances_must_be_fresh_while_market_open",
        )


class PortfolioBothCarriedClosedMarketTests(unittest.TestCase):
    def test_coverage_reverify_refuses_carried_positions_without_trades(self):
        semantic = _base_semantic(close_markets=True)
        semantic["unchanged_from_prior"] = [
            "portfolio_positions", "portfolio_balances",
        ]
        _omit_positions(semantic)
        _omit_balances(semantic)
        records = _finalized_portfolio_records(
            positions=_positions_snapshot(positions=[{"symbol": "QXYZ"}]),
            balances=_balances_snapshot(nlv=54321.0, cash=999.0),
        )
        built = build_semantic_candidate(
            semantic, filename="cycle-closed-notrades.semantic.json",
            records=records,
        )
        canonical = built.canonical
        canonical["snapshot"].pop("trades", None)
        self.assertIn(
            "portfolio_carry_forward_trades_unverifiable",
            " ".join(validate_evidence_coverage(canonical)),
        )

    def test_closed_market_both_carried_accepted(self):
        semantic = _base_semantic(close_markets=True)
        semantic["unchanged_from_prior"] = [
            "portfolio_positions", "portfolio_balances",
        ]
        _omit_positions(semantic)
        _omit_balances(semantic)
        records = _finalized_portfolio_records(
            positions=_positions_snapshot(positions=[{"symbol": "QXYZ"}]),
            balances=_balances_snapshot(nlv=54321.0, cash=999.0),
        )
        built = build_semantic_candidate(
            semantic, filename="cycle-closed-both.semantic.json",
            records=records,
        )
        snapshot = built.canonical["snapshot"]
        self.assertEqual(snapshot["positions"], [{"symbol": "QXYZ"}])
        self.assertEqual(snapshot["net_liquidation_value"], 54321.0)
        self.assertEqual(snapshot["cash"], 999.0)
        fields = built.canonical["carry_forward"]["fields"]
        self.assertIn("portfolio_positions", fields)
        self.assertIn("portfolio_balances", fields)
        self.assertEqual(validate_evidence_coverage(built.canonical), [])

        portfolio_stage = next(
            row for row in built.canonical["cognitive_stages"]
            if row["stage_id"] == "portfolio"
        )
        output = portfolio_stage["output"]
        self.assertEqual(
            output["portfolio_positions_snapshot"]["carry_forward"],
            {"source_cycle_id": PRIOR_CYCLE_ID, "count": 1},
        )
        self.assertEqual(
            output["portfolio_balances_snapshot"]["carry_forward"],
            {"source_cycle_id": PRIOR_CYCLE_ID, "count": 1},
        )


class PortfolioCarryForwardGuardTests(unittest.TestCase):
    def _refuse_positions(self, semantic, records):
        semantic["unchanged_from_prior"] = ["portfolio_positions"]
        _omit_positions(semantic)
        with self.assertRaises(SemanticCandidateError) as ctx:
            build_semantic_candidate(
                semantic, filename="cycle-carry.semantic.json",
                records=records,
            )
        return ctx.exception.issues[0].code

    def test_guard_trades_since_prior_refuses(self):
        semantic = _base_semantic(close_markets=True)
        semantic["snapshot"]["trades"] = [
            {"symbol": "QXYZ", "trade_time": "2026-09-17T15:30:00Z"},
        ]
        code = self._refuse_positions(
            semantic, _finalized_portfolio_records(
                positions=_positions_snapshot(),
            ),
        )
        self.assertEqual(
            code, "portfolio_carry_forward_invalid:trades_since_prior",
        )

    def test_guard_trades_unverifiable_refuses(self):
        semantic = _base_semantic(close_markets=True)
        semantic["snapshot"]["trades"] = [{"symbol": "QXYZ"}]
        code = self._refuse_positions(
            semantic, _finalized_portfolio_records(
                positions=_positions_snapshot(),
            ),
        )
        self.assertEqual(
            code, "portfolio_carry_forward_invalid:trades_unverifiable",
        )

    def test_guard_prior_too_old_refuses_closed_market_72h(self):
        semantic = _base_semantic(close_markets=True)
        records = _finalized_portfolio_records(
            positions=_positions_snapshot(
                observed_at="2026-09-14T10:00:00Z",  # 78h before as_of
            ),
        )
        code = self._refuse_positions(semantic, records)
        self.assertEqual(
            code, "portfolio_carry_forward_invalid:prior_too_old",
        )

    def test_guard_no_prior_refuses(self):
        semantic = _base_semantic(close_markets=True)
        code = self._refuse_positions(semantic, [])
        self.assertEqual(code, "portfolio_carry_forward_invalid:no_prior")


class PortfolioCarryForwardFreshOverrideTests(unittest.TestCase):
    def test_fresh_host_data_overrides_declaration(self):
        """A host that declares carry AND still supplies its own fresh
        evidence and snapshot fields for a field is not carrying it: the
        fresh data wins, silently, and the declaration is a no-op."""
        semantic = _base_semantic(close_markets=True)
        semantic["unchanged_from_prior"] = [
            "portfolio_positions", "portfolio_balances",
        ]
        # Neither evidence nor snapshot fields omitted -- both fresh.

        built = build_semantic_candidate(
            semantic, filename="cycle-fresh.semantic.json",
            records=_finalized_portfolio_records(
                positions=_positions_snapshot(), balances=_balances_snapshot(),
            ),
        )
        self.assertEqual(built.canonical.get("carry_forward", {}), {})
        self.assertEqual(
            built.canonical["snapshot"]["net_liquidation_value"],
            semantic["snapshot"]["net_liquidation_value"],
        )
        self.assertEqual(validate_evidence_coverage(built.canonical), [])

    def test_freshness_still_rejects_unguarded_stale_data(self):
        """No carry-forward declared at all: an old portfolio observed_at
        is refused exactly as before this feature -- unaffected."""
        semantic = semantic_candidate()
        for call in semantic["evidence_calls"]:
            if call["producer"] == "portfolio":
                call["call"]["observed_at"] = "2026-01-01T00:00:00Z"
        built = build_semantic_candidate(
            semantic, filename="cycle-stale.semantic.json",
        )
        errors = validate_evidence_coverage(built.canonical)
        self.assertTrue(
            any("observed_at_outside_cycle_window" in error for error in errors),
            errors,
        )


class AttestedPortfolioCarryTests(unittest.TestCase):
    """dailyriskdigest5 (2026-10-28), anonymized: unchanged_from_prior
    portfolio_positions beside the helper's attested portfolio row. The
    attestation binds no projection, so the declaration is not a no-op
    (unlike test_fresh_host_data_overrides_declaration): the prior
    positions are carried and conflict with the attested list."""

    def _build(self, *, declare):
        semantic = attested_semantic_candidate()
        # What assembleStrictCore leaves: no derived snapshot fields.
        for key in ("positions", "cash_pct", "position_count",
                    "open_orders", "trades"):
            semantic["snapshot"].pop(key, None)
        if declare:
            semantic["unchanged_from_prior"] = ["portfolio_positions"]
        return build_semantic_candidate(
            semantic, filename="cycle-attested-carry.semantic.json",
            records=_finalized_portfolio_records(
                positions=_positions_snapshot(positions=[{"symbol": "AAA"}]),
            ),
        )

    def test_declared_carry_beside_an_attested_row_conflicts(self):
        errors = validate_evidence_coverage(
            self._build(declare=True).canonical,
        )
        code = "account_attestation_invalid:portfolio:snapshot_conflict"
        self.assertIn(code, errors)
        fix = explain(code)["fix"]
        self.assertIn("portfolio_positions from unchanged_from_prior", fix)
        self.assertEqual(
            validate_evidence_coverage(self._build(declare=False).canonical),
            [],
        )


class PortfolioCarryForwardDownstreamTests(unittest.TestCase):
    def test_downstream_receives_complete_snapshot(self):
        semantic = _base_semantic(close_markets=True)
        semantic["unchanged_from_prior"] = [
            "portfolio_positions", "portfolio_balances",
        ]
        _omit_positions(semantic)
        _omit_balances(semantic)
        built = build_semantic_candidate(
            semantic, filename="cycle-carry.semantic.json",
            records=_finalized_portfolio_records(
                positions=_positions_snapshot(
                    positions=[{"symbol": "QZXX", "market_value": 5000.0}],
                ),
                balances=_balances_snapshot(nlv=54321.0, cash=999.0),
            ),
        )
        snapshot = built.canonical["snapshot"]
        self.assertEqual(snapshot["net_liquidation_value"], 54321.0)
        self.assertEqual(snapshot["cash"], 999.0)
        self.assertEqual(
            snapshot["positions"], [{"symbol": "QZXX", "market_value": 5000.0}],
        )
        from .decision_outcomes import observable_state
        state = observable_state(built.canonical)
        self.assertEqual(state["positions"]["QZXX"], 5000.0)
        self.assertEqual(state["net_liquidation"], 54321.0)


class PortfolioCarryForwardDecisionOutcomesTests(unittest.TestCase):
    def test_carried_positions_not_double_counted(self):
        real = {
            "as_of": "2026-09-17T15:00:00Z",
            "decision": {"status": "wait", "rationale": "hold"},
            "snapshot": {
                "net_liquidation_value": 1000.0,
                "positions": [{"symbol": "QXYZ", "market_value": 100.0}],
            },
        }
        carried = {
            "as_of": "2026-09-17T16:00:00Z",
            "decision": {"status": "wait", "rationale": "still hold"},
            "snapshot": {
                "net_liquidation_value": 1000.0,
                "positions": [{"symbol": "QXYZ", "market_value": 100.0}],
            },
            "carry_forward": {
                "fields": {
                    "portfolio_positions": {
                        "source_cycle_id": "cycle-real",
                        "count": 1,
                        "observed_at": "2026-09-17T15:00:00Z",
                        "reason": "no_new_trades_since_prior_observation",
                    },
                },
            },
        }
        latest = {
            "as_of": "2026-09-17T17:00:00Z",
            "decision": {"status": "wait", "rationale": "later"},
            "snapshot": {
                "net_liquidation_value": 1100.0,
                "positions": [{"symbol": "QXYZ", "market_value": 110.0}],
            },
        }
        rows = ungraded_decisions([real, carried, latest])
        decided_ats = [row["decided_at"] for row in rows]
        self.assertIn("2026-09-17T15:00:00Z", decided_ats)
        self.assertNotIn("2026-09-17T16:00:00Z", decided_ats)


class PortfolioCarryForwardPatchRetryTests(unittest.TestCase):
    """A v2r120-shaped base: the host sent a truncated portfolio result
    (net_liquidation_value + total_cash_value + positions_count, no exact
    'cash'/'positions' subtree), so evidence_coverage cannot bind
    /snapshot/positions. Markets stay mixed open/closed in this scenario
    -- the operator requirement the original market-closed-only spec
    could not have satisfied. The minimal retry switches the declaration
    to positions carry-forward and removes ONLY the now-stale
    snapshot.positions value: the evidence call itself must be KEPT,
    because it is also the only source binding
    net_liquidation_value/cash, and balances can never be carried while
    any market is open -- dropping the whole evidence_calls entry would
    trade one refusal for another."""

    def _v2r120_shaped_base(self):
        semantic = semantic_candidate()
        semantic["unchanged_from_prior"] = []
        for call in semantic["evidence_calls"]:
            if call["producer"] == "portfolio":
                call["call"]["tool_call_id"] = "portfolio-v2r120"
                call["call"]["result"] = {
                    "net_liquidation_value": 3742838.57,
                    "total_cash_value": 2746.16,
                    "positions_count": 220,
                }
        semantic["snapshot"]["net_liquidation_value"] = 3742838.57
        semantic["snapshot"]["cash"] = 2746.16
        semantic["snapshot"]["positions"] = [{"symbol": "P"}] * 220
        # Any market open -- the operator requirement this retry proves.
        return semantic

    def test_v2r120_shaped_base_is_refused_then_patch_carries_positions(self):
        base = self._v2r120_shaped_base()
        built = build_semantic_candidate(
            base, filename="cycle-v2r120.semantic.json",
        )
        errors = validate_evidence_coverage(built.canonical)
        # /snapshot/cash happens to bind anyway here: total_cash_value's
        # VALUE matches snapshot.cash byte-for-byte (2746.16 either
        # side), same as the real archived v2r120 result --
        # _derive_projection matches by value, not key name.
        # /snapshot/positions has no such coincidental match
        # (positions_count is a scalar, not the array), so it is the one
        # target that actually stays unbound.
        self.assertIn(
            "evidence_projection_missing:portfolio:/snapshot/positions",
            errors,
        )
        self.assertNotIn(
            "evidence_projection_missing:portfolio:/snapshot/cash", errors,
        )

        source = (json.dumps(base, indent=2) + "\n").encode()
        digest = hashlib.sha256(source).hexdigest()
        name = "cycle-v2r120.semantic.json"
        archive = f"cycle-v2r120.semantic-{digest}.json"
        candidate_id = f"{name}@sha256:{digest}"
        refusal = {
            "candidate_id": candidate_id, "input": name, "sha256": digest,
            "archive": archive, "erased": False,
        }
        # Minimal: replace the declaration, remove /snapshot/positions.
        # The evidence_calls entry stays -- removing it would also
        # destroy the still-valid net_liquidation_value/cash binding,
        # which is not something positions carry-forward may touch and
        # which cannot itself be carried while any market is open.
        patch = {
            "schema_version": 2,
            "base_candidate_id": candidate_id,
            "output_filename": "cycle-v2r120-retry.semantic.json",
            "operations": [
                {
                    "op": "replace",
                    "path": "/unchanged_from_prior",
                    "expected": [],
                    "value": ["portfolio_positions"],
                    "array_guards": [],
                },
                {
                    "op": "remove",
                    "path": "/snapshot/positions",
                    "expected": [{"symbol": "P"}] * 220,
                    "array_guards": [],
                },
            ],
        }
        materialized = materialize_semantic_patch(
            json.dumps(patch).encode(),
            archive_name=archive,
            archive_bytes=source,
            refusal=refusal,
        )
        retried = json.loads(materialized.source_bytes)
        self.assertEqual(retried["unchanged_from_prior"], ["portfolio_positions"])
        self.assertTrue(
            any(
                call["producer"] == "portfolio"
                for call in retried["evidence_calls"]
            )
        )
        self.assertNotIn("positions", retried["snapshot"])

        rebuilt = build_semantic_candidate(
            retried, filename="cycle-v2r120-retry.semantic.json",
            records=_finalized_portfolio_records(
                positions=_positions_snapshot(
                    observed_at="2026-09-17T15:00:00Z",
                    positions=[{"symbol": "P"}] * 220,
                ),
            ),
        )
        self.assertEqual(
            rebuilt.canonical["snapshot"]["positions"], [{"symbol": "P"}] * 220,
        )
        self.assertEqual(
            rebuilt.canonical["snapshot"]["net_liquidation_value"], 3742838.57,
        )
        self.assertEqual(
            validate_evidence_coverage(rebuilt.canonical), [],
        )


class SemanticPatchRemoveArrayItemTests(unittest.TestCase):
    """The 'remove' op also needs to work for an array item -- e.g.
    dropping a stale/duplicate evidence_calls entry entirely, which
    add/replace cannot do (they can only overwrite a value at an
    existing index, never delete one and shift the rest)."""

    def test_remove_deletes_an_evidence_calls_array_item(self):
        base = {
            "semantic_input_schema_version": 1,
            "cycle_id": "cycle-remove-array",
            "evidence_calls": [
                {"call": {"tool_call_id": "call-a", "result": {"ok": 1}}},
                {"call": {"tool_call_id": "call-b", "result": {"ok": 2}}},
                {"call": {"tool_call_id": "call-c", "result": {"ok": 3}}},
            ],
            "stage_outputs": {},
        }
        source = (json.dumps(base, indent=2) + "\n").encode()
        digest = hashlib.sha256(source).hexdigest()
        name = "cycle-remove-array.semantic.json"
        archive = f"cycle-remove-array.semantic-{digest}.json"
        candidate_id = f"{name}@sha256:{digest}"
        refusal = {
            "candidate_id": candidate_id, "input": name, "sha256": digest,
            "archive": archive, "erased": False,
        }
        patch = {
            "schema_version": 2,
            "base_candidate_id": candidate_id,
            "output_filename": "cycle-remove-array-v2.semantic.json",
            "operations": [{
                "op": "remove",
                "path": "/evidence_calls/1",
                "expected": {
                    "call": {"tool_call_id": "call-b", "result": {"ok": 2}},
                },
                "array_guards": [{
                    "array_item_path": "/evidence_calls/1",
                    "identity_path": "/evidence_calls/1/call/tool_call_id",
                    "expected": "call-b",
                }],
            }],
        }
        materialized = materialize_semantic_patch(
            json.dumps(patch).encode(),
            archive_name=archive,
            archive_bytes=source,
            refusal=refusal,
        )
        result = json.loads(materialized.source_bytes)
        self.assertEqual(
            [
                call["call"]["tool_call_id"]
                for call in result["evidence_calls"]
            ],
            ["call-a", "call-c"],
        )


if __name__ == "__main__":
    unittest.main()
