"""runtime.thesis_text_cutover: the gated thesis text filter on the unified
account scanner (thesis_company_figures) and its history dry run. Every
symbol, figure, id and cycle below is invented."""
from datetime import datetime, timezone
import json
from pathlib import Path

import pytest

# Operator tooling (ops/) is not part of the shared core; these tests run where it is installed.
cli = pytest.importorskip("ops.cutover_activation")
from runtime import cutover_activation as ca
from runtime import thesis_text_cutover as tc
from runtime.admission_policy import admit_with_quarantine
from runtime.run_host_cycle import validate_input
from runtime.test_run_host_cycle import full_cycle_input
from runtime.theses import draft_problem, thesis_update_errors

BEFORE = "2026-10-30T15:00:00Z"
AFTER = "2026-11-02T15:00:00Z"
COMPANY = ("Cash and cash equivalents fell from $634 million to $435 million; "
           "the smaller cash balance and $1.1 billion of unrealized losses on "
           "commodity derivative positions warrant scrutiny.")
ACCOUNT = "The operator's 300 shares, held at a cost basis of $77."
DROPPED = "thesis_update_part_dropped:/scenarios/bear/drivers/1:private_text"


def thesis(*claims):
    drivers = [{"claim": "Cloud growth slows to 20% a year",
                "source": "https://example.com/10-q",
                "observed_at": "2026-10-20"}]
    drivers += [{"claim": claim, "source": "https://example.com/10-q",
                 "observed_at": "2026-10-20"} for claim in claims]
    return {
        "symbol": "QRS", "horizon": "2029-01-19",
        "scenarios": {
            "bear": {"p": 0.25, "price": 40, "drivers": drivers},
            "base": {"p": 0.5, "price": 60, "drivers": drivers[:1]},
            "bull": {"p": 0.25, "price": 90, "drivers": drivers[:1]},
        },
        "kill_signals": [{"signal": "Cash and cash equivalents below $300 "
                                    "million", "by": "2027-01-28"}],
    }


def errors(as_of, *claims):
    return thesis_update_errors({"cycle_id": "cycle-x", "as_of": as_of,
                                 "thesis_update": thesis(*claims)}, None)


def rolled_back():
    return cli._simulated(None, ca.revision(tc.REVISION_ID), rolled_back=True)


def test_company_figures_pass_only_after_the_date_while_active():
    assert errors(BEFORE, COMPANY) == [DROPPED]
    assert errors(AFTER, COMPANY) == []
    for state in (ca.EMPTY_STATE, rolled_back()):
        with ca.state_override(state):
            assert errors(AFTER, COMPANY) == [DROPPED]


@pytest.mark.parametrize("claim", [
    ACCOUNT, "Account U1234567 at NLV 250,000.", "We hold 300 QRS shares.",
    "short 6 QRS puts",
    "- Shares: 300", "Unrealized P&L: -$900", "his account holds QRS",
])
def test_operator_account_data_is_still_dropped(claim):
    assert errors(AFTER, claim) == [DROPPED]


def test_admission_keeps_the_company_driver_and_drops_the_account_one(
        monkeypatch):
    # Before the fixture snapshot's raw account values refuse (2026-10-31).
    monkeypatch.setattr(tc, "THESIS_COMPANY_FIGURES_EFFECTIVE_AT",
                        "2026-10-01T00:00:00Z")

    def bear():
        data = full_cycle_input(cycle_id="cycle-20261020T150000Z-qrsthesis1",
                                as_of="2026-10-20T15:00:00Z",
                                thesis_update=thesis(COMPANY, ACCOUNT))
        result = admit_with_quarantine(data, data, validate=lambda d: validate_input(
            d, "x.json", records=[]))
        assert result.integrity_errors == []
        return [row["claim"] for row in
                result.data["thesis_update"]["scenarios"]["bear"]["drivers"]]

    assert bear() == ["Cloud growth slows to 20% a year", COMPANY]
    with ca.state_override(ca.EMPTY_STATE):
        assert bear() == ["Cloud growth slows to 20% a year"]


def draft(observed_at):
    return {"record_id": "thesis-draft-qrs-1", "status": "completed",
            "observed_at": observed_at,
            "request": {"role": "thesis_draft", "provenance": "panel"},
            "result": {key: value for key, value in thesis(COMPANY).items()}}


def test_a_draft_follows_its_own_instant():
    problem, payload = draft_problem(draft(AFTER))
    assert problem is None and payload["parts_dropped"] == []
    problem, payload = draft_problem(draft(BEFORE))
    assert payload["parts_dropped"] == ["/scenarios/bear/drivers/1:private_text"]


def test_dry_run_names_parts_and_claim_ids_never_words(tmp_path, capsys):
    (tmp_path / "host_input").mkdir()
    rejected = tmp_path / "host_staging" / "rejected"
    rejected.mkdir(parents=True)
    accepted = full_cycle_input(cycle_id="cycle-a", as_of=BEFORE,
                                thesis_update=thesis(COMPANY, ACCOUNT))
    (tmp_path / "host_input" / "cycle-a.json").write_text(json.dumps(accepted))
    refused = json.dumps({"as_of": BEFORE, "thesis_update": thesis(ACCOUNT)})
    digest = __import__("hashlib").sha256(refused.encode()).hexdigest()
    (rejected / f"cycle-b.semantic-{digest}.json").write_text(refused)
    panels = tmp_path / "research_inbox" / "azure-a-analysts"
    panels.mkdir(parents=True)
    (panels / "thesis-draft-qrs-1.json").write_text(json.dumps(draft(BEFORE)))
    (panels / "panel-1.json").write_text(json.dumps({
        "record_id": "panel-1", "request": {"role": "analyst_panel"},
        "target": {"instrument": "QRS"},
        "result": {"bull": {"claims": [{"claim_id": "bull-1", "claim": COMPANY}],
                            "scenario": {"drivers": [
                                {"claim_id": "bull-1", "driver": "Margins hold"}]}},
                   "bear": {"claims": [{"claim_id": "bear-1", "claim": ACCOUNT}]}}}))
    records = [
        {"record_type": "cycle_receipt", "payload": {
            "cycle_id": "cycle-a", "status": "completed",
            "mode": tc.FULL_REVIEW_MODE, "host": {"input": "cycle-a.json"}}},
        {"record_type": "host_input_refusal", "payload": {
            "candidate_id": f"cycle-b.semantic.json@sha256:{digest}"}},
        {"record_type": "host_input_refusal", "payload": {
            "candidate_id": "cycle-c.json@sha256:" + "0" * 64}},
    ]
    result = tc.dry_run(tmp_path, records)
    assert result["scanned"] == {
        "accepted": 1, "refused": 2, "refused_archive_missing": 1,
        "with_thesis_update": 2, "drafts": 1, "panels": 1, "panel_texts": 3}
    assert result["drivers"] == {"now_kept": 2, "still_dropped": 2,
                                 "newly_dropped": 0}
    assert result["panel_claims"] == {"now_kept": 1, "still_dropped": 1,
                                      "newly_dropped": 0}
    assert {(row["kind"], row["id"], row["symbol"]): (
        row["now_kept"], row["still_dropped"]) for row in result["rows"]} == {
        ("accepted", "cycle-a", "QRS"): (["/scenarios/bear/drivers/1"],
                                         ["/scenarios/bear/drivers/2"]),
        ("refused", "cycle-b.semantic", "QRS"): ([], ["/scenarios/bear/drivers/1"]),
        ("draft", "thesis-draft-qrs-1", "QRS"): (["/scenarios/bear/drivers/1"], []),
        ("panel", "panel-1", "QRS"): (["bull-1"], ["bear-1"]),
    }
    text = json.dumps(result)
    assert "cash balance" not in text and "300" not in text
    # One dry-run command: this revision replays history, an admission
    # revision replays the candidate window.
    journal = tmp_path / "audit" / "host-cycle.jsonl"
    journal.parent.mkdir()
    journal.write_text("")
    merged = cli.dry_run(tmp_path, tmp_path, [tc.REVISION_ID, "manifest_best_effort"],
                         now=datetime(2026, 11, 2, tzinfo=timezone.utc))
    assert [block["revision"] for block in merged["history"]] == [tc.REVISION_ID]
    assert [block["revision"] for block in merged["revisions"]] == [
        "manifest_best_effort"]
    assert cli.main(["dry-run", "--revision", tc.REVISION_ID,
                     "--profile", str(tmp_path), "--repo", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert out.startswith("dry run at ") and "thesis drivers: now_kept 1" in out
