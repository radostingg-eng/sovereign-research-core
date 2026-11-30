"""Direct shape validation for value-free account attestation (#416)."""
import re
import unittest
from pathlib import Path

from .account_attestation import (
    ATTENTION_POSITIONS_MAX,
    ATTESTATION_RESULT_ORIGIN,
    ATTESTED_PRODUCERS,
    validate_attestation_shape,
)


def valid_portfolio_attestation():
    return {
        "attestation_schema_version": 1,
        "position_count": 2,
        "cash_pct": 3.4,
        "positions": [
            {
                "symbol": "QZXX",
                "conid": "272093",
                "asset_class": "STK",
                "side": "long",
                "weight_pct": 12.5,
            },
            {
                "symbol": "QZJ",
                "asset_class": "OPT",
                "side": "short",
                "weight_pct": 2.1,
            },
        ],
    }


def attention_portfolio_attestation(*, position_count=221, rows=3):
    """v2 attention scope: the account total plus a referenced subset."""
    return {
        "attestation_schema_version": 2,
        "position_count": position_count,
        "cash_pct": 3.4,
        "positions_scope": "attention",
        "positions": [
            {
                "symbol": f"SYM{index}",
                "asset_class": "STK",
                "side": "long",
                "weight_pct": 1.5,
            }
            for index in range(rows)
        ],
    }


def valid_orders_attestation():
    return {
        "attestation_schema_version": 1,
        "orders": [{
            "order_id": "order-1",
            "symbol": "QZJ",
            "conid": 776900613,
            "side": "BUY",
            "order_type": "LIMIT",
            "status": "Submitted",
            "quantity": 6,
        }],
    }


def valid_trades_attestation():
    return {
        "attestation_schema_version": 1,
        "trades": [{
            "trade_id": "trade-1",
            "symbol": "QZJ",
            "side": "BUY",
            "quantity": 6,
            "trade_time": "2026-09-17T15:30:00Z",
        }],
    }


class ModuleConstantsTests(unittest.TestCase):
    def test_result_origin_and_producers(self):
        self.assertEqual(ATTESTATION_RESULT_ORIGIN, "host_attestation")
        self.assertEqual(
            ATTESTED_PRODUCERS,
            frozenset({"portfolio", "account_orders", "account_trades"}),
        )


class ValidShapesAreAcceptedTests(unittest.TestCase):
    def test_a_valid_portfolio_attestation_has_no_issues(self):
        self.assertEqual(
            validate_attestation_shape("portfolio", valid_portfolio_attestation()),
            [],
        )

    def test_a_valid_orders_attestation_has_no_issues(self):
        self.assertEqual(
            validate_attestation_shape(
                "account_orders", valid_orders_attestation(),
            ),
            [],
        )

    def test_a_valid_trades_attestation_has_no_issues(self):
        self.assertEqual(
            validate_attestation_shape(
                "account_trades", valid_trades_attestation(),
            ),
            [],
        )

    def test_an_unsupported_producer_is_refused(self):
        self.assertEqual(
            validate_attestation_shape("saved_instructions", {}),
            ["unsupported_producer"],
        )


class ForbiddenKeysAreCaughtAnywhereTests(unittest.TestCase):
    """#416's entire reason for existing: a dollar figure must never reach
    the repository, no matter how deep it hides in the attestation."""

    def test_a_forbidden_key_at_the_top_level_is_refused(self):
        attestation = valid_portfolio_attestation()
        attestation["net_liquidation_value"] = 125_000.0
        issues = validate_attestation_shape("portfolio", attestation)
        self.assertTrue(any("forbidden_key" in issue for issue in issues))
        self.assertTrue(
            any("net_liquidation_value" in issue for issue in issues)
        )

    def test_a_forbidden_key_nested_inside_a_position_row_is_refused(self):
        attestation = valid_portfolio_attestation()
        attestation["positions"][0]["market_value"] = 50_000.0
        issues = validate_attestation_shape("portfolio", attestation)
        self.assertTrue(any(
            "forbidden_key" in issue and "market_value" in issue
            for issue in issues
        ))

    def test_a_forbidden_substring_key_is_caught_case_insensitively(self):
        attestation = valid_portfolio_attestation()
        attestation["positions"][0]["AvgCost"] = 12.3
        issues = validate_attestation_shape("portfolio", attestation)
        self.assertTrue(any(
            "forbidden_key" in issue and "AvgCost" in issue
            for issue in issues
        ))

    def test_a_forbidden_key_inside_an_order_row_is_refused(self):
        attestation = valid_orders_attestation()
        attestation["orders"][0]["commission"] = 1.5
        issues = validate_attestation_shape("account_orders", attestation)
        self.assertTrue(any("forbidden_key" in issue for issue in issues))

    def test_a_forbidden_key_inside_a_trade_row_is_refused(self):
        attestation = valid_trades_attestation()
        attestation["trades"][0]["realized_pnl"] = -3.2
        issues = validate_attestation_shape("account_trades", attestation)
        self.assertTrue(any("forbidden_key" in issue for issue in issues))

    def test_quantity_is_forbidden_on_a_position_row(self):
        attestation = valid_portfolio_attestation()
        attestation["positions"][0]["quantity"] = 100
        issues = validate_attestation_shape("portfolio", attestation)
        self.assertIn("position:0:forbidden_key:quantity", issues)

    def test_quantity_is_allowed_on_an_order_row(self):
        # Unlike a position, an order genuinely keeps quantity (#416).
        self.assertEqual(
            validate_attestation_shape(
                "account_orders", valid_orders_attestation(),
            ),
            [],
        )


class StructuralViolationsAreRefusedTests(unittest.TestCase):
    def test_position_count_mismatch_is_refused(self):
        attestation = valid_portfolio_attestation()
        attestation["position_count"] = 99
        self.assertIn(
            "position_count_mismatch",
            validate_attestation_shape("portfolio", attestation),
        )

    def test_an_unknown_wrapper_key_is_refused(self):
        attestation = valid_portfolio_attestation()
        attestation["extra_field"] = "nope"
        self.assertIn(
            "attestation:unknown_field:extra_field",
            validate_attestation_shape("portfolio", attestation),
        )

    def test_a_missing_required_wrapper_key_is_refused(self):
        attestation = valid_portfolio_attestation()
        del attestation["cash_pct"]
        self.assertIn(
            "attestation:missing_field:cash_pct",
            validate_attestation_shape("portfolio", attestation),
        )

    def test_a_bad_schema_version_is_refused(self):
        attestation = valid_portfolio_attestation()
        attestation["attestation_schema_version"] = 3
        self.assertIn(
            "schema_version_invalid",
            validate_attestation_shape("portfolio", attestation),
        )

    def test_an_invalid_side_is_refused(self):
        attestation = valid_portfolio_attestation()
        attestation["positions"][0]["side"] = "LONG"
        self.assertIn(
            "position:0:side_invalid",
            validate_attestation_shape("portfolio", attestation),
        )

    def test_a_non_numeric_weight_pct_is_refused(self):
        attestation = valid_portfolio_attestation()
        attestation["positions"][0]["weight_pct"] = "12.5"
        self.assertIn(
            "position:0:weight_pct_invalid",
            validate_attestation_shape("portfolio", attestation),
        )

    def test_weight_pct_is_a_percent_of_net_liquidation(self):
        """#946: qqkvreview1 carried market values here; 0 to 100 only."""
        for weight, valid in ((0, True), (0.37, True), (100, True),
                              (100.01, False), (2157000, False)):
            attestation = valid_portfolio_attestation()
            attestation["positions"][0]["weight_pct"] = weight
            self.assertEqual(
                "position:0:weight_pct_invalid" not in validate_attestation_shape(
                    "portfolio", attestation), valid, weight)

    def test_a_non_object_position_row_is_refused(self):
        attestation = valid_portfolio_attestation()
        attestation["positions"][0] = "QZXX"
        issues = validate_attestation_shape("portfolio", attestation)
        self.assertIn("position:0:not_object", issues)

    def test_an_invalid_order_side_is_refused(self):
        attestation = valid_orders_attestation()
        attestation["orders"][0]["side"] = "long"
        self.assertIn(
            "order:0:side_invalid",
            validate_attestation_shape("account_orders", attestation),
        )

    def test_a_non_tz_aware_trade_time_is_refused(self):
        attestation = valid_trades_attestation()
        attestation["trades"][0]["trade_time"] = "2026-09-17T15:30:00"
        self.assertIn(
            "trade:0:trade_time_invalid",
            validate_attestation_shape("account_trades", attestation),
        )

    def test_a_non_numeric_order_quantity_is_refused(self):
        attestation = valid_orders_attestation()
        attestation["orders"][0]["quantity"] = "6"
        self.assertIn(
            "order:0:quantity_invalid",
            validate_attestation_shape("account_orders", attestation),
        )


class PortfolioAttentionScopeTests(unittest.TestCase):
    """v2 portfolio attestation: position_count is the account total and
    positions is an at-most-25-row subset, because publishing every held
    position trips the ChatGPT publication safety block."""

    def test_a_subset_of_the_total_is_valid(self):
        self.assertEqual(
            validate_attestation_shape(
                "portfolio", attention_portfolio_attestation(),
            ),
            [],
        )

    def test_more_rows_than_position_count_is_refused(self):
        attestation = attention_portfolio_attestation(position_count=2)
        self.assertIn(
            "positions_exceed_position_count",
            validate_attestation_shape("portfolio", attestation),
        )

    def test_more_than_the_attention_max_is_refused(self):
        attestation = attention_portfolio_attestation(
            rows=ATTENTION_POSITIONS_MAX + 1,
        )
        self.assertIn(
            "attention_positions_over_max",
            validate_attestation_shape("portfolio", attestation),
        )

    def test_a_missing_positions_scope_is_refused(self):
        attestation = attention_portfolio_attestation()
        del attestation["positions_scope"]
        reasons = validate_attestation_shape("portfolio", attestation)
        self.assertIn("attestation:missing_field:positions_scope", reasons)
        self.assertIn("positions_scope_invalid", reasons)

    def test_a_non_attention_positions_scope_is_refused(self):
        attestation = attention_portfolio_attestation()
        attestation["positions_scope"] = "all"
        self.assertIn(
            "positions_scope_invalid",
            validate_attestation_shape("portfolio", attestation),
        )

    def test_v1_rejects_positions_scope_and_still_requires_equal_count(self):
        attestation = valid_portfolio_attestation()
        attestation["positions_scope"] = "attention"
        attestation["position_count"] = 221
        reasons = validate_attestation_shape("portfolio", attestation)
        self.assertIn("attestation:unknown_field:positions_scope", reasons)
        self.assertIn("position_count_mismatch", reasons)

    def test_v2_is_portfolio_only(self):
        attestation = valid_orders_attestation()
        attestation["attestation_schema_version"] = 2
        self.assertIn(
            "schema_version_invalid",
            validate_attestation_shape("account_orders", attestation),
        )

    def test_v2_rows_keep_the_v1_row_rules(self):
        attestation = attention_portfolio_attestation()
        attestation["positions"][0]["quantity"] = 10
        self.assertIn(
            "position:0:forbidden_key:quantity",
            validate_attestation_shape("portfolio", attestation),
        )



class ContractDescriptionPositionsTests(unittest.TestCase):
    """2026-10-30: IBKR names positions only by contract_description
    (cycle-20261030T020157Z-qzjoutcome2 left the held names out of the
    attention projection) and the roll census at 15:52Z
    (cycle-20261030T155211Z-syn21) sent no attention row at all: the
    brief's helper call said "<=25 referenced" and nothing about IBKR's
    row shape. The call site now points to FEEDBACK next_run_guide.positions,
    which says which rows and how each field comes from IBKR's row; the
    Mac side accepts rows built that way. Synthetic names and figures."""

    # IBKR's position rows (the shape of a get_account_positions response):
    # no symbol, side or weight.
    IBKR_ROWS = [
        {"contract_description": "XYZ Jan15'27 50 PUT @AMEX",
         "asset_class": "OPT", "position": -2, "market_value": -900.0,
         "contract_id": 1001},
        {"contract_description": "XYZ Jan15'27 45 PUT @AMEX",
         "asset_class": "OPT", "position": -1, "market_value": -300.0,
         "contract_id": 1002},
        {"contract_description": "XYZ", "asset_class": "STK",
         "position": 100, "market_value": 4000.0, "contract_id": 1000},
        {"contract_description": "QRS IBIS Dec18'26 52 PUT @EUREX",
         "asset_class": "OPT", "position": -1, "market_value": -200.0,
         "contract_id": 2001},
        {"contract_description": "QRS @IBIS", "asset_class": "STK",
         "position": 50, "market_value": 2500.0, "contract_id": 2000},
        {"contract_description": "AB C Jan15'27 30 PUT (ABC) @AMEX",
         "asset_class": "OPT", "position": -1, "market_value": -100.0,
         "contract_id": 3001},
        {"contract_description": "oldco.OLD", "asset_class": "STK",
         "position": 10, "market_value": 50.0, "contract_id": 4000},
    ]
    NET_LIQUIDATION = 100_000.0
    _EXPIRY = re.compile(r"^[A-Z][a-z]{2}\d{2}'\d{2}$")

    @classmethod
    def symbol(cls, row):
        """FEEDBACK next_run_guide.positions' rule: the words before an
        exchange, a venue word or the option's expiry."""
        from .book_events import canonical_underlying

        words = []
        for word in row["contract_description"].split():
            if word.startswith("@") or word == "IBIS" or cls._EXPIRY.match(
                    word):
                break
            words.append(word)
        return canonical_underlying(" ".join(words))

    def rows(self):
        return [
            {"symbol": self.symbol(row), "asset_class": row["asset_class"],
             "side": "long" if row["position"] > 0 else "short",
             "weight_pct": abs(row["market_value"]) / self.NET_LIQUIDATION
             * 100, "conid": row["contract_id"]}
            for row in self.IBKR_ROWS]

    def test_the_guide_says_which_rows_and_how_each_field_is_read(self):
        from .next_run_diet import guide

        self.assertEqual([row["symbol"] for row in self.rows()],
                         ["XYZ", "XYZ", "XYZ", "QRS", "QRS", "AB C",
                          "OLDCO"])
        self.assertEqual([row["side"] for row in self.rows()][:3],
                         ["short", "short", "long"])
        text = guide()["positions"]
        for words in ("held position this run names",
                      "a roll census names each due option and the shares",
                      "[] only when it names none", "contract_description",
                      ".OLD", "never the strike or expiry", "IBIS",
                      "side long when position is above 0, else short",
                      "|market_value| as a percent of net liquidation",
                      "conid = contract_id"):
            self.assertIn(words, text)
        # The brief's helper call points there, and a gate keeps it.
        brief = (Path(__file__).resolve().parents[1] / "prompts"
                 / "host-task.md").read_text(encoding="utf-8")
        call = next(line for line in brief.splitlines()
                    if line.startswith("A=buildAccountEvidence("))
        self.assertIn("positions:[<=25 held rows as FEEDBACK "
                      "next_run_guide.positions says]", call)
        from .prompt_invariants import check_host_task
        self.assertIn("host_task_attention_positions", " ".join(
            check_host_task(brief.replace("next_run_guide.positions", ""))))

    def test_admission_and_preflight_accept_the_derived_rows(self):
        import importlib.util

        from .research_allocation import _portfolio_risk_references

        rows = self.rows()
        result = {"attestation_schema_version": 2,
                  "positions_scope": "attention", "position_count": 40,
                  "cash_pct": 1.0, "positions": rows}
        self.assertEqual(validate_attestation_shape("portfolio", result), [])
        path = (Path(__file__).resolve().parents[1] / "host_tools"
                / "preflight.py")
        spec = importlib.util.spec_from_file_location("preflight_pos", path)
        preflight = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(preflight)
        data = {"snapshot": {"positions": rows}}
        for references in (_portfolio_risk_references(data),
                           preflight._portfolio_risk_references(data)):
            self.assertLessEqual({"position:xyz", "position:qrs",
                                  "position:ab c", "position:oldco"},
                                 references)
        # The raw rows: an option named only by its description resolves
        # to nothing, which is how the held name went missing.
        raw = {"snapshot": {"positions": [
            {key: value for key, value in row.items()
             if key != "contract_id"} for row in self.IBKR_ROWS]}}
        self.assertNotIn("position:qrs", _portfolio_risk_references(raw))
        self.assertNotIn("position:qrs",
                         preflight._portfolio_risk_references(raw))


if __name__ == "__main__":
    unittest.main()
