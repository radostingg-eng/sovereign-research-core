from .semantic_candidate import _source_path_for_target


def test_direct_connector_field_wins_over_nested_duplicate():
    result = {
        "net_liquidation_value": 3657603.1071,
        "cash": 6234.1565,
        "balances": [
            {
                "currency": "BASE",
                "cash_balance": 6234.1565,
                "net_liquidation_value": 3657603.1071,
            },
            {
                "currency": "USD",
                "cash_balance": 6215.8394,
                "net_liquidation_value": 3510143.5525,
            },
        ],
    }

    assert (
        _source_path_for_target(
            result,
            3657603.1071,
            "/snapshot/net_liquidation_value",
        )
        == "/net_liquidation_value"
    )


def test_nested_source_is_still_used_when_direct_field_does_not_match():
    result = {
        "net_liquidation_value": 100,
        "balances": [
            {
                "currency": "BASE",
                "net_liquidation_value": 200,
            },
        ],
    }

    assert (
        _source_path_for_target(
            result,
            200,
            "/snapshot/net_liquidation_value",
        )
        == "/balances/0/net_liquidation_value"
    )
