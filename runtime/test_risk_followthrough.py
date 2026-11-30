"""Synthetic recommendation -> live draft -> IBKR action joins."""
import copy
import json
import re
import stat
from datetime import datetime, timezone

import pytest
# Operator tooling (ops/) is not part of the shared core; these tests run where it is installed.
rk = pytest.importorskip("ops.book_risk")
ms = pytest.importorskip("ops.maturity_status")
private = pytest.importorskip("ops.risk_followthrough")
from runtime import risk_followthrough as rf
from runtime.next_run_diet import host_file
from runtime.test_book_risk import build, tables, stock, option
from runtime.test_stress_close import candidate
from runtime.work_order import build_work_order

NOW = datetime(2026, 11, 2, 15, 1, tzinfo=timezone.utc)


def page():
    return build(tables([
        stock("XYZ", 100, 40),
        option("XYZ", "P", -2, 50, "20280121", 15, conid="101"),
    ], cash=1000))


def plan():
    return private.build_plan(page())


def linked_candidate(row, *, live=True, listing=True):
    data = candidate(get=listing)
    data["decision"]["rationale"] = f'risk-link {row["id"]}; close beats keeping the combined risk'
    data["research"] = {"tool_calls": [{
        "action": "get_price_snapshot", "arguments": {"contract_id": "101@SMART"},
        "observed_at": "2026-11-02T14:59:00Z",
        "result": {"bid-ask": {"bid": 1.0, "ask": 1.2},
                   "top-status": {"status": "REALTIME" if live else "DELAYED"}},
    }]}
    data["evidence_calls"] = [
        {"producer": producer, "call": {"provenance": {"observed_at": "2026-11-02T14:59:00Z"}}}
        for producer in ("portfolio", "account_orders", "saved_instructions")]
    return data


def outcome(row, data, verdict=None, *, words=""):
    return {
        "staging_cycle_id": data["cycle_id"], "staged_at": data["as_of"],
        "instruction_ids": ["draft-x"],
        "ibkr_verdict": verdict,
        "ibkr_verdict_at": "2026-11-02T15:00:30Z" if verdict else None,
        "frozen": {"staged_at": data["as_of"], "at": "2026-11-02T15:00:10Z",
                   "recommendation": f'risk-link {row["id"]}'},
        "volunteered_words": words,
    }


def test_page_links_every_expiry_and_currency_without_claiming_a_hold(tmp_path):
    report = page()
    path, _ = rk.write_page(tmp_path, report)
    value = rf.read_plan(tmp_path / "reports" / rf.PLAN_NAME)
    rows = rf.public_rows(value)
    assert {r["scope"] for r in rows} == rf.SCOPES
    assert all(r["status"] == "open" for r in rows)
    assert len([r for r in rows if r["scope"] == "shortfall"]) == len(report.model.shortfalls)
    assert all(r["id"] in path.read_text() for r in rows)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    facts = ms.collect_local_facts(tmp_path)
    assert len(facts["risk_followthrough_rows"]) == len(rows)
    assert ms.public_local_facts(facts)["risk_followthrough_rows"] == len(rows)


def test_host_duty_is_word_only_and_has_no_private_values():
    rows = rf.public_rows(plan())
    order = build_work_order(now=NOW, book_feed={"risk_followthrough": rows})
    host = host_file(order)
    duty = next(d for d in host["duties"] if d["id"] == rf.DUTY_ID)
    assert duty["status"] == "due_now"
    assert duty["label"] == "See FEEDBACK next_run_guide"
    assert rf.expanded(next(d for d in order["duties"] if d["id"] == rf.DUTY_ID)["recommendations"]) == rows
    assert not re.search(r"\d", json.dumps(duty))
    assert rf.DUTY_ID in [r["id"] for r in host["candidates"]]
    from runtime.next_run_diet import guide
    assert "never transmit" in guide()["duties"][rf.DUTY_ID]
    assert "context" not in json.dumps(duty)


def test_plain_advice_delayed_reads_or_an_unverified_create_cannot_finish():
    value = plan()
    row = value["recommendations"][0]
    for data in (linked_candidate(row, live=False), linked_candidate(row, listing=False)):
        result = rf.resolve(value, [data], [], now=NOW)
        if rf.draft_ids(data):
            assert rf.public_rows(result)[0]["status"] == "staged_unassessed"
            assert result["recommendations"][0]["instruction_link"]["pricing_verified"] is False
        else:
            assert result["recommendations"][0]["status"] == "open"
    data = linked_candidate(row)
    assert rf.verified_action(row, data)
    data["research"]["tool_calls"][0]["observed_at"] = "2026-11-01T14:59:00Z"
    assert not rf.verified_action(row, data)


def test_saved_identity_and_current_account_reads_are_not_optional():
    row = plan()["recommendations"][0]
    data = linked_candidate(row)
    data["order_instruction_activity"][-1]["result"]["instructions"][0]["contract_id_ex"] = "102@SMART"
    assert not rf.verified_action(row, data)
    data = linked_candidate(row)
    data["evidence_calls"] = []
    assert not rf.verified_action(row, data)
    data = linked_candidate(row)
    data["decision"]["instruction"]["action"] = "BUY_TO_OPEN"
    assert not rf.verified_action(row, data)


def test_quote_freshness_uses_broker_creation_after_the_portfolio_snapshot():
    row = plan()["recommendations"][0]
    data = linked_candidate(row)
    data["research"]["tool_calls"][0]["observed_at"] = "2026-11-02T15:00:05Z"
    assert not rf.verified_action(row, data)
    data["order_instruction_activity"][-1]["result"]["instructions"][0]["creation_time"] = "2026-11-02T15:00:10Z"
    assert rf.verified_action(row, data)
    delayed = copy.deepcopy(data["research"]["tool_calls"][0])
    delayed["observed_at"] = "2026-11-02T15:00:06Z"
    delayed["result"]["top-status"]["status"] = "DELAYED"
    data["research"]["tool_calls"].append(delayed)
    assert not rf.verified_action(row, data)



def test_exact_broker_outcome_wins_and_untouched_or_host_withdrawn_stay_separate():
    value = plan()
    row = value["recommendations"][0]
    data = linked_candidate(row)
    for verdict, status in ((None, "staged"), ("transmitted", "accepted"),
                            ("filled", "accepted"), ("rejected", "rejected"),
                            ("withdrawn_by_host", "withdrawn")):
        result = rf.resolve(value, [data], [outcome(row, data, verdict, words="accepted")], now=NOW)
        assert result["recommendations"][0]["status"] == status
        assert result["recommendations"][0]["instruction_link"]["instruction_ids"] == ["draft-x"]
        assert result["recommendations"][0]["instruction_link"]["action"] == "BUY_TO_CLOSE"
    wrong = outcome(row, data, "filled")
    wrong["staging_cycle_id"] = "another epoch"
    assert rf.resolve(value, [data], [wrong], now=NOW)["recommendations"][0]["status"] == "staged"
    late = outcome(row, data, "filled")
    late["frozen"]["at"] = "2026-11-02T15:00:45Z"
    linked = rf.resolve(value, [data], [late], now=NOW)["recommendations"][0]
    assert linked["status"] == "accepted"
    assert linked["instruction_link"]["assessment"] == "unassessed"


def test_coverage_close_never_masquerades_as_collateral():
    value = plan()
    shortfall = value["recommendations"][0]
    data = linked_candidate(shortfall)
    coverage = next(r for r in value["recommendations"] if r["scope"] == "coverage")
    collateral = next(r for r in value["recommendations"] if r["scope"] == "collateral")
    data["decision"]["rationale"] += f'; risk-link {coverage["id"]}; risk-link {collateral["id"]}'
    assert rf.verified_action(coverage, data)
    assert not rf.verified_action(collateral, data)


def test_collateral_uses_the_installed_contract_search_and_live_bill_identity():
    row = next(r for r in plan()["recommendations"] if r["scope"] == "collateral")
    data = linked_candidate(row)
    data["decision"]["instruction"].update(action="BUY", contract_id_ex="5001@SMART")
    data["order_instruction_activity"][-1]["result"]["instructions"][0]["contract_id_ex"] = "5001@SMART"
    data["research"]["tool_calls"][0]["arguments"]["contract_id"] = "5001@SMART"
    data["research"]["tool_calls"].append({
        "action": "search_contracts", "arguments": {"query": "synthetic government bill"},
        "result": {"results": [{"underlying_contract_id": "5001",
                               "description": "Synthetic Treasury bill USD",
                               "sections": [{"security_type": "BOND"}]}]}})
    assert rf.verified_action(row, data)
    data["research"]["tool_calls"][-1]["result"]["results"][0]["description"] = "Synthetic corporate bond USD"
    assert not rf.verified_action(row, data)


def proof():
    return {
        "values": {"keep": 8.0, "close": 2.0, "roll": 5.0, "coverage": 3.0},
        "unknowns": [], "source": "synthetic common-horizon computation",
        "concentration": [{"exposure": 3000.0, "share": 0.4, "stress_loss": 900.0}],
        "concurrent_assignment": 700.0,
        "currency_funding": [{"need": 700.0, "available": 1000.0, "gap": -300.0}],
    }


def test_numeric_hold_requires_every_alternative_and_joint_funding():
    value = proof()
    assert rf.numeric_hold(value)
    for modify in (
        lambda p: p["values"].update(roll=9.0),
        lambda p: p["values"].update(close=None),
        lambda p: p.update(unknowns=["live quote unavailable"]),
        lambda p: p["currency_funding"][0].update(gap=10.0),
        lambda p: p.update(concentration=[]),
    ):
        bad = copy.deepcopy(value)
        modify(bad)
        assert not rf.numeric_hold(bad)


def test_private_margin_context_keeps_assignment_and_concentration_losses_together():
    from datetime import date
    from ops.coverage_memo import MarginRead
    report = page()
    low = private.build_plan(report, margin_read=MarginRead(
        date(2026, 10, 26), "USD", 500.0, "synthetic captured margin"))
    high = private.build_plan(report, margin_read=MarginRead(
        date(2026, 10, 26), "USD", 50000.0, "synthetic captured margin"))
    assert low["recommendations"][0]["context"]["margin_buffer"] < 0
    assert high["recommendations"][0]["context"]["margin_buffer"] > 0
    stale = private.build_plan(report, margin_read=MarginRead(
        date(2026, 10, 20), "USD", 50000.0, "synthetic old margin"))
    assert "margin_buffer" not in stale["recommendations"][0]["context"]


def test_numeric_hold_cannot_reuse_a_stale_thesis_even_with_live_quotes(monkeypatch):
    from types import SimpleNamespace
    from runtime import decision_cards, option_payoff
    row = plan()["recommendations"][0]
    data = linked_candidate(row, listing=False)
    data["decision"]["instruction"] = {
        "action": "ROLL", "symbol": "XYZ",
        "contract_id_ex": "0;;;101@SMART/1,102@SMART/-1",
        "legs": [
            {"action": "BUY_TO_CLOSE", "contract_id_ex": "101@SMART",
             "contract_description": "XYZ Jan15'27 50 PUT"},
            {"action": "SELL_TO_OPEN", "contract_id_ex": "102@SMART",
             "contract_description": "XYZ Jan19'29 45 PUT"}]}
    for conid in ("102", "201"):
        call = copy.deepcopy(data["research"]["tool_calls"][0])
        call["arguments"]["contract_id"] = conid + "@SMART"
        data["research"]["tool_calls"].append(call)
    for conid in ("101", "102"):
        data["research"]["tool_calls"].append({
            "action": "get_option_data",
            "arguments": {"expiration_id": "201@SMART/OPT/SMART/20290119/X/1"},
            "result": {"contracts": [{"put_contract_id": conid}]}})
    belief = SimpleNamespace(usable=True)
    monkeypatch.setattr(private.sa, "load_beliefs", lambda *_: {"XYZ": belief})
    monkeypatch.setattr(decision_cards, "staged_payoff", lambda *_args, **_kw: {
        "alternatives": {"bases": {option_payoff.THESIS_LOGNORMAL: {
            "keep": 8.0, "close": 2.0, "roll": 5.0}},
            "rules": {"met": True}, "line": "Synthetic common-horizon comparison"}})
    assert private.live_hold(row, data, records=[]) is not None
    belief.usable = False
    assert private.live_hold(row, data, records=[]) is None


def test_a_hold_keyword_or_private_status_is_not_numeric_proof():
    value = plan()
    row = value["recommendations"][0]
    row["status"] = "hold"
    assert rf.public_rows(value)[0]["status"] == "open"
    row["hold_proof"] = proof()
    assert rf.public_rows(value)[0]["status"] == "hold"
    data = linked_candidate(row, listing=False)
    data["decision"]["rationale"] += "; keep is best"
    row["hold_proof"] = None
    assert rf.resolve(value, [data], [], now=NOW)["recommendations"][0]["status"] == "open"


def test_offline_duty_preserves_links_but_rejects_extra_private_keys(tmp_path):
    rows = rf.public_rows(plan())
    path = tmp_path / "NEXT_RUN.json"
    path.write_text(json.dumps({"duties": [rf.duty(rows, in_session=False)]}))
    assert rf.summary(state_dir=None, next_run=path, candidates=[], records=[], now=NOW) == rows
    rows[0]["position_quantity"] = 9999
    path.write_text(json.dumps({"duties": [{"id": rf.DUTY_ID, "recommendations": rows}]}))
    assert rf.summary(state_dir=None, next_run=path, candidates=[], records=[], now=NOW) == []


def test_every_reference_survives_the_real_feedback_writer_and_cached_duty(tmp_path):
    from runtime.host_feedback import write_feedback
    from runtime.feedback_diet import host_feedback, load_read_model
    rows = rf.public_rows(plan())
    path = write_feedback(tmp_path, accepted=[], refusals=[], skipped=[],
                          risk_followthrough=rows)
    model = load_read_model(path)
    assert rf.expanded(model["next_run_guide"]["risk_recommendations"]) == rows
    tiny = host_feedback(model, cap_bytes=100)
    assert rf.expanded(tiny["next_run_guide"]["risk_recommendations"]) == rows
    next_run = tmp_path / "NEXT_RUN.json"
    next_run.write_text(json.dumps({"duties": [{
        "id": rf.DUTY_ID, "status": "upcoming",
        "label": "See FEEDBACK next_run_guide"}]}))
    cached = rf.summary(state_dir=None, next_run=next_run,
                        candidates=[], records=[], now=NOW)
    assert cached == rows
    draft = linked_candidate(plan()["recommendations"][0])
    cached = rf.summary(state_dir=None, next_run=next_run,
                        candidates=[draft], records=[], now=NOW)
    assert cached[0]["status"] == "staged"


def test_unchanged_risk_keeps_its_reference_instead_of_reasking_each_snapshot():
    first = plan()
    report = page()
    report.snapshot_date = "2026-10-27"
    later = private.build_plan(report)
    assert [r["id"] for r in first["recommendations"]] == [r["id"] for r in later["recommendations"]]


def test_new_snapshot_cannot_claim_follow_through_from_an_older_instruction(tmp_path):
    from datetime import date
    def on_day(day):
        stamp = day.strftime("%Y%m%d")
        return build(tables([
            stock("XYZ", 100, 40, day=stamp),
            option("XYZ", "P", -2, 50, "20280121", 15, conid="101", day=stamp),
        ], cash=1000, day=stamp), today=day)
    rk.write_page(tmp_path, on_day(date(2026, 11, 2)))
    first = rf.read_plan(tmp_path / "reports" / rf.PLAN_NAME)
    data = linked_candidate(first["recommendations"][0])
    ledger = [outcome(first["recommendations"][0], data, "rejected")]
    assert rf.resolve(first, [data], ledger, now=NOW)["recommendations"][0]["status"] == "rejected"
    rk.write_page(tmp_path, on_day(date(2026, 11, 3)))
    newer = rf.read_plan(tmp_path / "reports" / rf.PLAN_NAME)
    tomorrow = datetime(2026, 11, 3, 15, 1, tzinfo=timezone.utc)
    assert rf.resolve(newer, [data], ledger, now=tomorrow)["recommendations"][0]["status"] == "open"


def test_compression_keeps_every_link_and_is_idempotent():
    rows = rf.public_rows(plan())
    assert rf.expanded(rf.compact(rows)) == rows
    assert rf.compact(rf.expanded(rf.compact(rows))) == rf.compact(rows)
    for status in rf.STATUSES | rf.UNASSESSED_STATES:
        changed = [{**row, "status": status} for row in rows]
        assert rf.expanded(rf.compact(changed)) == changed
    legacy = ["|".join([r["scope"], r["symbol"], r["currency"], r["status"],
               r["id"] + (":" + r["target_ref"] if r["target_ref"] != "book" else "")])
              for r in rows]
    assert rf.expanded(legacy) == rows
    assert rf.expanded(["shortfall|XYZ|USD|open|risk-invalid"]) == []
    closed = [{**r, "status": "rejected"} for r in rows]
    work = rf.duty(closed, in_session=True)
    served = host_file({"duties": [work]})
    assert served["duties"][0]["status"] == "done"
    assert "recommendations" not in served["duties"][0]
    assert work["recommendations"] == closed


def test_refused_saved_draft_is_not_recreated_after_operator_deletion(tmp_path):
    report = page()
    rk.write_page(tmp_path / "private", report)
    value = rf.read_plan(tmp_path / "private/reports" / rf.PLAN_NAME)
    row = value["recommendations"][0]
    root = tmp_path / "profile"
    path = root / "host_staging/rejected/source.json"
    path.parent.mkdir(parents=True)
    data = linked_candidate(row)
    path = path.with_name(data["cycle_id"] + ".semantic-test.json")
    path.write_text(json.dumps(data))
    result = rf.summary(state_dir=tmp_path, private_root=tmp_path / "private",
                        next_run=root / "host_input/NEXT_RUN.json",
                        candidates=[], records=[], now=NOW)
    assert result[0]["status"] == "staged"
    queue = rf.read_plan(tmp_path / "private/reports" / rf.PLAN_NAME)
    assert queue["recommendations"][0]["instruction_link"]["instruction_ids"] == ["draft-x"]


def test_live_budget_keeps_all_synthetic_risk_links_without_figures():
    from pathlib import Path
    from runtime.next_run_diet import MAX_BYTES, dumps
    from runtime.work_order import DUE_DETAIL
    source = Path(__file__).parent / "fixtures/next_run_diet/next_run_order_20261029.json"
    order = json.loads(source.read_text())
    base = rf.public_rows(plan())[0]
    rows = [{**base,
             "id": rf.reference(f"synthetic-risk-{i}"),
             "target_ref": rf.contract_ref(str(100 + i))}
            for i in range(23)]
    work = rf.duty(rows, in_session=True)
    work["label"] += DUE_DETAIL[rf.DUTY_ID]
    order["duties"].append(work)
    host = host_file(order)
    result = next(r for r in host["duties"] if r["id"] == rf.DUTY_ID)
    assert result["label"] == "See FEEDBACK next_run_guide"
    assert len(next(r for r in order["duties"] if r["id"] == rf.DUTY_ID)["recommendations"]) == len(rows)
    assert len(dumps(host).encode()) <= MAX_BYTES
    assert not re.search(r"\d", json.dumps(result))
    from runtime.test_feedback_diet import PinnedInputsTests
    from runtime.feedback_diet import host_feedback, size_bytes
    feedback = PinnedInputsTests()
    feedback.setUp()
    feedback.inputs["next_run_guide"]["risk_recommendations"] = rf.compact(rows)
    served = host_feedback(feedback.inputs)
    assert size_bytes(served) <= 154000
    assert served["diet"]["shed"] == []
    assert rf.expanded(served["next_run_guide"]["risk_recommendations"]) == rows


def test_existing_caption_savings_pay_for_the_duty_and_candidate_without_data_loss():
    from runtime.next_run_diet import (
        _LEGACY_STRESS_POINTER, _LEGACY_ROLL_HEAD, LEG_READ_POINTER, QUOTE_RULE, dumps)
    original = {"duties": [
        {"id": "stress_close", "status": "due_now",
         "label": "Re-price the Mac's stressed-exposure put closes" + _LEGACY_STRESS_POINTER,
         "options": [{"symbol": "XYZ", "right": "PUT", "strike": 50, "expiry": "2028-01-21"}]},
        {"id": "roll_run", "status": "due_now",
         "label": "Expiring in-the-money short options roll (whole book)"
         + _LEGACY_ROLL_HEAD + LEG_READ_POINTER
         + ", from regular-session bid/ask as quote_policy allows " + QUOTE_RULE}],
        "candidates": [],
        "decision_ledger": {"line": "synthetic rejected instruction stays rejected"}}
    changed = {**original, "duties": [*original["duties"],
               rf.duty(rf.public_rows(plan()), in_session=True)],
               "candidates": [{"kind": "duty", "id": rf.DUTY_ID, "reason": "See its duty."}]}
    host = host_file(changed)
    assert len(dumps(host).encode()) <= len(dumps(original).encode())
    assert host["decision_ledger"] == original["decision_ledger"]
    assert host["duties"][0]["options"] == original["duties"][0]["options"]
    assert host_file(host) == host
