"""Synthetic, fixed-clock regression cases for independent operator comparisons."""
from datetime import date, datetime, timezone

import pytest
# Operator tooling (ops/) is not part of the shared core; these tests run where it is installed.
cli = pytest.importorskip("ops.cutover_activation")
probe = pytest.importorskip("ops.operator_view_discrimination")
from runtime import cutover_activation as ca
from runtime import operator_view_comparison as comparison
from runtime import passing_strikes as ps
from runtime import option_payoff as payoff

NOW = datetime(2026, 11, 5, 15, tzinfo=timezone.utc)


def test_comparison_needs_eligibility_activation_and_reverses_on_rollback(tmp_path):
    rev = ca.revision(comparison.REVISION_ID)
    states = [ca.EMPTY_STATE, cli._simulated(None, rev, rolled_back=False),
              cli._simulated(None, rev, rolled_back=True)]
    results = []
    for state in states:
        with ca.state_override(state):
            results.append(probe.decision_probe({}, tmp_path))
            assert not comparison.applies(rev.eligible_at(), tmp_path)
    assert results[0] == results[2]
    assert results[0]["passing_call"] is None
    assert results[1]["passing_call"] == 100
    assert results[0]["best_thesis_strike"] == 120
    assert results[1]["best_thesis_strike"] == 100
    assert results[1]["thesis_positive"] and results[1]["view_negative"]
    assert results[1]["sale_verdict"] == "would sell"
    assert all(result["debit_veto"] for result in results)


def test_discrimination_uses_production_surface_and_catches_missing_enforcement(
        tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "read_journal", lambda *_: [])
    result = cli.discriminate(tmp_path, tmp_path, comparison.REVISION_ID,
                              now=NOW)
    assert result["discrimination"] == ca.PASSED
    assert result["rollback_reverses"] == ca.PASSED
    assert result["cases"][0]["change"] == "decision_changed"
    monkeypatch.setattr(comparison, "applies", lambda *_: False)
    broken = cli.discriminate(tmp_path, tmp_path, comparison.REVISION_ID, now=NOW)
    assert broken["discrimination"] == ca.FAILED


def test_thesis_failure_is_not_rescued_by_a_positive_operator_view(tmp_path):
    rev = ca.revision(comparison.REVISION_ID)
    with ca.state_override(cli._simulated(None, rev, rolled_back=False)):
        assert not ps.Valued(ps.Option(ps.CALL, 100, 2), -1, 4).passes(
            disclose=comparison.applies(NOW, tmp_path))
        assert payoff.roll_rules(payoff.PUT, 100, 110, 1, as_of=NOW) is None
        assert payoff.roll_rules(payoff.PUT, 100, 110, -1, as_of=NOW) is not None
    with ca.state_override(ca.EMPTY_STATE):
        assert payoff.roll_rules(payoff.PUT, 100, 110, 1, as_of=NOW) is not None


def test_active_record_in_another_profile_cannot_relax_this_profile(tmp_path):
    import json
    from runtime.test_cutover_activation import record_with, lifecycle

    active, inactive = tmp_path / "active", tmp_path / "inactive"
    (active / "operator").mkdir(parents=True)
    inactive.mkdir()
    (active / ca.RECORD_PATH).write_text(json.dumps(record_with(
        comparison.REVISION_ID, lifecycle(comparison.REVISION_ID))))
    with ca.state_override(None):
        assert comparison.applies(NOW, active)
        assert not comparison.applies(NOW, inactive)


def test_card_exposes_both_values_and_the_difference_only_after_activation():
    from runtime.decision_cards import staged_payoff
    from runtime.test_passing_strikes import run, version

    words = "expects XYZ above 120"
    record = version(views=[{"words": words, "at": "2026-10-22",
                             "how_treated": "test this hypothesis"}])
    evidence = run("synthetic-card", "2026-11-05T15:00:00Z")
    instruction = {"action": "SELL_TO_OPEN", "symbol": "XYZ",
                   "contract_id_ex": "5001@SMART",
                   "contract_description": "XYZ Jan 19 2029 100 Call",
                   "limit_price": 20}
    rev = ca.revision(comparison.REVISION_ID)
    with ca.state_override(ca.EMPTY_STATE):
        prior = staged_payoff(instruction, evidence, as_of=NOW, versions=[record])
    with ca.state_override(cli._simulated(None, rev, rolled_back=False)):
        active = staged_payoff(instruction, evidence, as_of=NOW, versions=[record])
    assert "operator_view_comparison" not in prior
    shown = active["operator_view_comparison"]
    assert shown["thesis_ev_per_share"] == active["thesis_ev_per_share"]
    assert shown["thesis_ev_per_share"] > 0
    assert shown["view_ev_per_share"] < 0
    assert shown["stance"] == "differs"
    assert "under his 2026-10-22 view" in active["sentence"]
    assert shown["stance"] in active["sentence"]


def test_roll_expiry_preference_cannot_hide_a_better_nearer_roll():
    from runtime import roll_verdicts as rv
    from runtime.test_roll_verdicts import put, quotes, NEW
    from runtime.test_option_payoff import lognormal_thesis

    base = quotes(10.10, 10.40, 0.3)
    read = rv.Quotes(base.cycle_id, NOW, base.spot, base.own, (
        rv.Priced("PUT", 48, date(2027, 6, 18),
                  payoff.Quote(bid=30, ask=30.2, implied_vol=0.3, option=True)),
        *base.later))
    kwargs = {"thesis": lognormal_thesis(36, 0.7, NEW),
              "thesis_label": "thesis:XYZ:v1", "quotes": read, "as_of": NOW}
    rev = ca.revision(comparison.REVISION_ID)
    with ca.state_override(ca.EMPTY_STATE):
        prior = rv.option_verdict(put(), **kwargs)
    with ca.state_override(cli._simulated(None, rev, rolled_back=False)):
        active = rv.option_verdict(put(), **kwargs)
    assert prior["roll"]["expiry"] == NEW.isoformat()
    assert active["roll"]["expiry"] == "2027-06-18"
    assert active["verdict"] == "roll"
    assert "differs from furthest-expiry preference" in rv.line(active)
