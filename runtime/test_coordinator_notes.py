import json
from datetime import datetime, timezone

from runtime import coordinator_notes as cn
from runtime.work_order import _build_duties, staged_candidate_summary

NOW = datetime(2026, 11, 22, 10, 0, tzinfo=timezone.utc)
NOTE = {"id": "allocation-cards", "ask": "Write each allocation decision as a card.",
        "created_at": "2026-11-22T08:00:00Z", "until": "2026-11-23T08:00:00Z"}


def write(root, notes):
    path = root / cn.PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"notes": notes}), encoding="utf-8")


def test_only_valid_notes_load(tmp_path):
    write(tmp_path, [NOTE, {**NOTE, "id": "Bad Id"}, {**NOTE, "ask": ""},
                     {**NOTE, "until": NOTE["created_at"]}, {**NOTE, "x": 1}])
    assert [n["id"] for n in cn.load(tmp_path)] == ["allocation-cards"]
    assert cn.load(tmp_path / "absent") == []


def test_a_note_is_a_duty_only_while_open():
    assert cn.duty(NOTE, NOW)["id"] == "coordinator_note:allocation-cards"
    assert 'note allocation-cards: done' in cn.duty(NOTE, NOW)["label"]
    assert cn.duty(NOTE, datetime(2026, 11, 23, 9, tzinfo=timezone.utc)) is None
    assert cn.duty(NOTE, datetime(2026, 11, 22, 7, tzinfo=timezone.utc)) is None


def test_done_or_declined_lines_answer_and_others_do_not():
    assert cn.answered(["Wait.\nnote allocation-cards: done"]) == [
        "note:allocation-cards"]
    assert cn.answered(["Note Allocation-Cards: declined no IBKR read"]) == [
        "note:allocation-cards"]
    assert cn.answered(["note allocation-cards: later"]) == []


def run(cycle, answer, admission):
    data = {"cycle_id": cycle, "decision": {
        "status": "wait", "rationale": f"Weighed the book. {answer}"}}
    return {**staged_candidate_summary(data, admission), "cycle_id": cycle,
            "admission": admission}


def note_status(staged):
    duties = _build_duties(NOW, staged_today=staged, notes=[NOTE])
    return next(d for d in duties if d["id"] == "coordinator_note:allocation-cards")


def test_an_accepted_answer_closes_the_note_and_a_refused_one_does_not():
    line = "note allocation-cards: done"
    assert note_status([])["status"] == "due_now"
    refused = run("cycle-20261122T090000Z-alloc1", line, "refused")
    assert note_status([refused])["status"] == "due_now"
    accepted = run("cycle-20261122T093000Z-alloc2", line, "accepted")
    closed = note_status([refused, accepted])
    assert (closed["status"], closed["done_by"]) == (
        "done", "cycle-20261122T093000Z-alloc2")


def test_the_published_next_run_carries_an_open_note(tmp_path):
    from runtime.host_feedback import write_feedback
    from runtime.work_order import write_next_run

    write(tmp_path, [NOTE])
    inputs = tmp_path / "host_input"
    inputs.mkdir()
    feedback = json.loads(write_feedback(
        inputs, accepted=[], refusals=[], skipped=[]).read_text())
    published = json.loads(write_next_run(
        inputs, feedback=feedback, now=NOW).read_text())
    assert [d["status"] for d in published["duties"]
            if d["id"] == "coordinator_note:allocation-cards"] == ["due_now"]


def test_the_cli_adds_a_note_and_drops_expired_ones(tmp_path):
    from ops.coordinator_note import add

    write(tmp_path, [{**NOTE, "id": "old-note", "until": "2026-11-21T00:00:00Z",
                      "created_at": "2026-11-20T00:00:00Z"}])
    add(tmp_path, "errors-paste", "Paste the error of a run that wrote nothing.",
        24, NOW)
    assert [n["id"] for n in cn.load(tmp_path)] == ["errors-paste"]
    try:
        add(tmp_path, "Bad Id", "x", 24, NOW)
    except ValueError:
        pass
    else:
        raise AssertionError("an invalid id was written")
