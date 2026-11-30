"""Business outcomes use adoption-time tests and actual filing reads only."""
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path

import pytest

from . import cutover_activation as ca
from . import thesis_premises as tp
from .admission_policy import admit_with_quarantine, quarantine_quality_errors
from .audit_store import AuditJournal
from .run_host_cycle import validate_input
from .test_buy_to_open_cutover import canonical
from .theses import next_run_block, persist_thesis_update, work_order_inputs

NOW = datetime(2026, 11, 7, 16, tzinfo=timezone.utc)
START = datetime(2026, 11, 6, tzinfo=timezone.utc)


@pytest.fixture
def case():
    return modern_case()


def modern_case():
    text = json.dumps(tp.discrimination_cases(None, ())[0])
    for before, after in (
            ("2026-09-10", "2026-10-30"), ("2026-09-16", "2026-11-04"),
            ("2026-09-17", "2026-11-07"), ("2026-06-30", "2026-09-30")):
        text = text.replace(before, after)
    return json.loads(text)


@pytest.fixture
def active():
    with ca.state_override(ca.ActivationState(
            intervals={tp.REVISION_ID: ((START, None),)})):
        yield


def journal_case(root, case):
    journal = AuditJournal(root / "journal.jsonl")
    for record in case["records"]:
        journal.append_idempotent(
            record_id=record["record_id"], record_type=record["record_type"],
            agent="synthetic", payload=record["payload"])
    return journal


def test_freeze_realistic_compound_kill_without_successor_or_horizon_prices():
    content = {"horizon": "2029-01-19", "kill_signals": [{
        "signal": "Q2 FY27 results: Azure growth below 44% cc "
                  "(guided 49 to 50%), or a Q3 FY27 Azure guide below 38%",
        "by": "2027-02-05"}], "upgrade_signals": [{
        "signal": "Cloud improves or capex is cut", "by": "2027-02-05"}]}
    frozen = tp.freeze(content, "thesis:EXM:v1", "2026-10-30T12:00:00Z")
    assert [(row["metric"], row["threshold"], row["period"]) for row in
            frozen[:2]] == [
                ("Azure growth", 44, "FY2027Q2"),
                ("Azure guide", 38, "FY2027Q3")]
    assert frozen[0]["unit"] == "% cc"
    assert "unresolvable_reason" in frozen[2]
    for observed, expected in ((43.9, "contradicted"), (44, "confirmed")):
        row = {**frozen[0], "value": observed}
        assert tp.compare(frozen[0], row)[0] == expected


def test_money_and_boolean_business_premises_use_their_frozen_units():
    content = {"horizon": "2029-01-19", "kill_signals": [{
        "signal": "Commercial RPO below $650B at 2026-12-31",
        "by": "2027-02-05"}], "upgrade_signals": [{
        "signal": "FY2027Q2: Contract signed == true boolean",
        "by": "2027-02-05"}]}
    money, boolean = tp.freeze(content, "thesis:EXM:v1", "2026-10-30T12:00:00Z")
    assert money["threshold"] == 650 and money["unit"] == "usd billion"
    assert tp.compare(money, {**money, "value": 649})[0] == "contradicted"
    assert tp.compare(boolean, {**boolean, "value": True})[0] == "confirmed"
    assert tp.compare(boolean, {**boolean, "value": 1})[0] == "unresolvable"


def test_adoption_freezes_and_a_successor_cannot_change_the_prior(tmp_path):
    from .test_theses import cycle, update

    data = cycle(update(kill_signals=[{
        "signal": "2026-12-31: Cloud growth < 25 % cc", "by": "2027-02-05"}]))
    journal = AuditJournal(tmp_path / "journal.jsonl")
    assert persist_thesis_update(data, journal, {"cycle_id": data["cycle_id"]}) == 1
    original = journal.read()[0]["payload"]
    assert original["premises"][0]["threshold"] == 25
    data2 = deepcopy(data)
    data2["cycle_id"] = "synthetic-second-thesis"
    data2["thesis_update"]["kill_signals"][0]["signal"] = (
        "2026-12-31: Cloud growth < 10 % cc")
    assert persist_thesis_update(data2, journal, {"cycle_id": data2["cycle_id"]}) == 1
    assert tp.premises(journal.read())[0]["threshold"] == 25
    assert original["premises"][0]["frozen_at"] == data["as_of"]


def test_gated_admission_discriminates_and_rollback_restores_prior(case):
    from .semantic_candidate import build_semantic_candidate

    records = case["records"]

    def admit(state):
        with ca.state_override(state):
            built = build_semantic_candidate(
                case["semantic"], records=records, filename=case["input"])
            return admit_with_quarantine(
                built.canonical, built.canonical,
                validate=lambda data: validate_input(
                data, case["input"], records=records, validation_now=NOW))

    off = admit(ca.ActivationState())
    on = admit(ca.ActivationState(intervals={tp.REVISION_ID: ((START, None),)}))
    rolled_back = admit(ca.ActivationState())
    assert not off.refused and not on.refused
    assert tp.FIELD not in off.data and tp.FIELD in on.data
    assert off.data == rolled_back.data
    assert any(tp.CODE in code for code in off.quality_warnings)


def test_activation_tool_runs_discrimination_on_production_intake(tmp_path):
    from ops.cutover_activation import discriminate

    result = discriminate(tmp_path, Path(__file__).resolve().parents[1],
                          tp.REVISION_ID, now=NOW)
    assert result["discrimination"] == "passed"
    assert result["cases"][0]["discriminates"]
    assert result["rollback_reverses"] == "passed"


def test_due_words_survive_next_run_diet_and_missing_facts_stay_due(case):
    from .next_run_diet import host_file

    inputs = work_order_inputs(case["records"], now=NOW)
    block = next_run_block(inputs, held=[], now=NOW)
    rows = block["premises_due_for_scoring"]
    assert len(rows) == 1 and "premises due for scoring" in rows[0]
    assert "2026-11-04" in rows[0]
    host = host_file({"theses": block})
    assert host["theses"]["premises_due_for_scoring"] == rows
    assert tp.calibration(case["records"])["confirmation_rate"] is None


def test_miss_persisted_once_and_cannot_be_replaced_by_refresh_or_price(
        tmp_path, case, active):
    journal = journal_case(tmp_path, case)
    value = canonical(case["semantic"])
    assert tp.errors(value, journal.read()) == []
    assert tp.persist(value, journal, {"cycle_id": value["cycle_id"]}) == 1
    score = journal.read()[-1]["payload"]
    assert score["status"] == "contradicted"
    assert tp.persist(value, journal, {"cycle_id": "later"}) == 0
    changed = deepcopy(value)
    changed[tp.FIELD][0]["value"] = 40
    assert tp.persist(changed, journal, {"cycle_id": "later"}) == 0
    assert journal.read()[-1]["payload"] == score
    assert tp.due(journal.read(), now=NOW) == []
    counts = tp.audit(journal.read(), now=NOW)
    assert counts["scored_theses"] == counts["contradicted"] == 1
    assert counts["invalid"] == []


@pytest.mark.parametrize("field,replacement,reason", [
    ("period", "2025-09-30", "metric_period_or_basis_mismatch"),
    ("unit", "% reported", "metric_period_or_basis_mismatch"),
    ("value", float("nan"), "finite_value_required"),
    ("value", True, "finite_value_required"),
    ("value", 40, "value_not_in_excerpt"),
    ("source", "https://news.example.com/article", "primary_filing_source"),
    ("source", "https://www.sec.gov/Archives/edgar/data/555/000055555526000001/x.htm",
     "filing_not_in_symbols_results"),
    ("tool_call_id", "other-run", "filing_read_unbound"),
    ("observed_at", "2026-11-07T16:01:00Z", "filing_timestamps"),
    ("published_at", "2026-10-29T21:00:00Z", "filing_timestamps"),
    ("evidence", "Cloud growth was 40%.", "excerpt_not_in_filing_read"),
])
def test_invalid_observations_cannot_change_a_frozen_test(
        case, active, field, replacement, reason):
    data = canonical(case["semantic"])
    data[tp.FIELD][0][field] = replacement
    assert tp.errors(data, case["records"]) == [f"{tp.CODE}:0:{reason}"]
    dropped, _ = quarantine_quality_errors(data, tp.errors(data, case["records"]))
    assert dropped[tp.FIELD] == []


def test_before_eligibility_same_cycle_unknown_id_and_duplicate(case, active):
    data = canonical(case["semantic"])
    data["as_of"] = "2026-11-03T16:00:00Z"
    data["snapshot"]["as_of"] = data["as_of"]
    assert tp.errors(data, case["records"]) == [f"{tp.CODE}:inactive"]
    data = canonical(case["semantic"])
    data[tp.FIELD][0]["premise_id"] = "thesis:EXM:v2:kill:0:0"
    assert "unknown_frozen_premise" in tp.errors(data, case["records"])[0]
    data = canonical(case["semantic"])
    data[tp.FIELD].append(deepcopy(data[tp.FIELD][0]))
    assert tp.errors(data, case["records"]) == [f"{tp.CODE}:1:duplicate"]


def test_unresolvable_kept_without_resolved_denominator(tmp_path, case, active):
    journal = journal_case(tmp_path, case)
    data = canonical(case["semantic"])
    row = data[tp.FIELD][0]
    row.update(value=None, unresolvable_reason="not_disclosed",
               evidence="The quarterly filing does not disclose Cloud growth.")
    data["research"][0]["tool_calls"][-1]["result"] = {"text": row["evidence"]}
    assert tp.persist(data, journal, {"cycle_id": data["cycle_id"]}) == 1
    counts = tp.calibration(journal.read())
    assert counts["unresolvable"] == 1 and counts["resolved"] == 0
    assert counts["confirmation_rate"] is None
    audited = tp.audit(journal.read(), now=NOW)
    assert audited["scored_theses"] == 0 and audited["pending_events"] == 0
    assert audited["unresolvable_events"] == 1


def test_ambiguous_test_written_unresolvable_by_executor_without_new_forecast(
        tmp_path, case):
    from .thesis_scores import run_scores

    case["records"][0]["payload"]["kill_signals"][0]["signal"] = (
        "Cloud improves materially")
    journal = journal_case(tmp_path, case)
    written = run_scores(journal, now=NOW)
    assert len(written) == 1
    assert journal.read()[-1]["payload"]["status"] == "unresolvable"
    assert journal.read()[-1]["record_type"] == tp.RECORD_TYPE
    assert run_scores(journal, now=NOW) == []
    assert all(row["record_type"] != "forecast_registered" for row in journal.read())


def test_automatic_unresolvable_waits_for_timed_release_instead_of_calendar_close(
        tmp_path, case):
    version = case["records"][0]["payload"]
    version["kill_signals"][0].update(signal="Cloud improves materially", by="2026-11-05")
    reported = case["records"][1]["payload"]["reported"][0]
    reported.pop("at")
    journal = journal_case(tmp_path, case)
    before_release = datetime(2026, 11, 4, 21, 9, tzinfo=timezone.utc)

    assert tp.run_unresolvable(journal, now=before_release) == []

    timed = {**reported, "at": "2026-11-04T21:30:23Z"}
    journal.append_idempotent(
        record_id="results-calendar:EXM:timed", record_type="results_calendar",
        agent="synthetic", payload={"symbol": "EXM", "reported": [timed]})
    assert tp.run_unresolvable(journal, now=before_release) == []
    after_release = datetime(2026, 11, 4, 21, 31, tzinfo=timezone.utc)
    assert len(tp.run_unresolvable(journal, now=after_release)) == 1
    score = journal.read()[-1]["payload"]
    assert score["scored_at"] == after_release.isoformat()
    assert tp.audit(journal.read(), now=after_release)["invalid"] == []
    assert tp.run_unresolvable(journal, now=NOW) == []
    assert journal.read()[-1]["payload"] == score


def test_automatic_unresolvable_keeps_original_deadline_when_release_time_is_unknown(
        tmp_path, case):
    case["records"][0]["payload"]["kill_signals"][0].update(
        signal="Cloud improves materially", by="2026-11-05")
    case["records"][1]["payload"]["reported"][0].pop("at")
    journal = journal_case(tmp_path, case)

    assert tp.run_unresolvable(
        journal, now=datetime(2026, 11, 5, 20, 59, tzinfo=timezone.utc)) == []
    deadline = datetime(2026, 11, 5, 21, tzinfo=timezone.utc)
    assert len(tp.run_unresolvable(journal, now=deadline)) == 1
    assert journal.read()[-1]["payload"]["scored_at"] == deadline.isoformat()


def test_late_adoption_does_not_score_past_results_and_wrong_period_not_due(case):
    case["records"][0]["payload"]["written_at"] = "2026-11-05T12:00:00Z"
    assert tp.due(case["records"], now=NOW) == []
    case["records"][0]["payload"]["written_at"] = "2026-10-30T12:00:00Z"
    case["records"][0]["payload"]["kill_signals"][0]["by"] = "2026-11-09"
    case["records"][1]["payload"]["reported"][0]["period"] = "2026-06-30"
    assert tp.due(case["records"], now=NOW) == []


def test_delayed_results_still_bind_the_original_period_and_deadline(case):
    result = case["records"][1]["payload"]["reported"][0]
    result.update(date="2026-11-05", at="2026-11-05T15:00:00Z")
    row = tp.premises(case["records"])[0]
    assert tp.due_at(row, case["records"]) == datetime(
        2026, 11, 5, 15, tzinfo=timezone.utc)
    assert "2026-11-05" in tp.due(case["records"], now=NOW)[0]["line"]


def test_first_release_without_period_is_due_before_the_later_10q(case):
    case["records"][1]["payload"]["reported"][0].pop("period")
    assert "2026-11-04" in tp.due(case["records"], now=NOW)[0]["line"]


def test_issuer_filing_uses_the_calendar_domain(case, active):
    data = canonical(case["semantic"])
    row = data[tp.FIELD][0]
    row.update(source="https://ir.example.com/q3.pdf", source_kind="issuer_filing")
    data["research"][0]["tool_calls"][-1]["call"]["arguments"] = {
        "url": row["source"]}
    assert "issuer_not_in_results_calendar" in tp.errors(data, case["records"])[0]
    case["records"][1]["payload"]["scheduled"] = [{
        "source": "ir_calendar", "date": "2026-11-04",
        "ref": "https://ir.example.com/calendar"}]
    assert tp.errors(data, case["records"]) == []


def test_issuer_authority_reuses_shared_calendar_facts(case, active, monkeypatch):
    from . import results_calendar

    monkeypatch.setattr(results_calendar, "load_sources", lambda: {
        "EXM": {"ir_domains": ["issuer.example.com"],
                "confirmed_events": [{
                    "date": "2026-11-04",
                    "ref": "https://issuer.example.com/results"}]}})
    data = canonical(case["semantic"])
    row = data[tp.FIELD][0]
    row.update(source="https://reports.issuer.example.com/q3.pdf",
               source_kind="issuer_filing")
    data["research"][0]["tool_calls"][-1]["call"]["arguments"] = {
        "url": row["source"]}
    assert tp.errors(data, case["records"]) == []


def test_shared_confirmed_event_drives_scoring_when_ir_read_is_blocked(
        tmp_path, case, monkeypatch):
    from . import results_calendar

    case["records"] = case["records"][:1]
    journal = journal_case(tmp_path, case)
    url = "https://issuer.example.com/results"
    sources = {"EXM": {
        "sec": False, "ir_calendar_url": url,
        "ir_domains": ["issuer.example.com"], "confirmed_events": [{
            "source": "ir_calendar", "date": "2026-11-03", "ref": url}]}}
    monkeypatch.setattr(results_calendar, "load_sources", lambda: sources)

    def blocked_read(_url):
        raise results_calendar.ResolverSourceError("http_403")

    result = results_calendar.run_results_calendar(
        journal, now=NOW, fetch=blocked_read, sleep=lambda _: None,
        cache_dir=tmp_path / "calendar-cache", option_symbols=["EXM"])
    assert result["observed"]["EXM"]["reported"][0]["date"] == "2026-11-03"
    assert result["failures"] == [{"symbol": "EXM", "reason": "http_403"}]
    assert tp.due(journal.read(), now=NOW)[0]["results_date"] == "2026-11-03"


def test_calendar_call_time_does_not_reject_an_earlier_same_day_filing(case, active):
    data = canonical(case["semantic"])
    data[tp.FIELD][0]["published_at"] = "2026-11-04T20:30:00Z"
    assert tp.errors(data, case["records"]) == []


def test_mixed_batch_keeps_a_valid_observation_after_bad_row_quarantine(case, active):
    from .semantic_candidate import build_semantic_candidate

    case["records"][0]["payload"]["kill_signals"].append({
        "signal": "2026-09-30: Cloud growth < 30 % cc", "by": "2026-11-04"})
    value = deepcopy(case["semantic"])
    valid = deepcopy(value[tp.FIELD][0])
    valid["premise_id"] = "thesis:EXM:v1:kill:1:0"
    value[tp.FIELD][0]["value"] = 50
    value[tp.FIELD].append(valid)
    data = build_semantic_candidate(
        value, filename=case["input"], records=case["records"]).canonical
    admitted = admit_with_quarantine(
        data, data, validate=lambda data: validate_input(
            data, case["input"], records=case["records"], validation_now=NOW))
    assert not admitted.refused
    assert admitted.data[tp.FIELD] == [valid]
    lines = tp.due_lines(tp.due(case["records"], now=NOW))
    assert len(lines) == 1
    assert "premises due for scoring" in lines[0]


def test_filing_unavailable_needs_an_actual_failed_read(case, active):
    data = canonical(case["semantic"])
    data[tp.FIELD][0].update(value=None, unresolvable_reason="filing_unavailable")
    assert tp.errors(data, case["records"]) == [
        f"{tp.CODE}:0:filing_read_did_not_fail"]
    data["research"][0]["tool_calls"][-1]["result"] = "HTTP 404: filing not found"
    assert tp.errors(data, case["records"]) == []
