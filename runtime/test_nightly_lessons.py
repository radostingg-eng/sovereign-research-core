"""runtime.nightly_lessons.standing_lessons (#963): active nightly lessons
that name no ticker reach no per-name packet, so NEXT_RUN and FEEDBACK
carry up to three of them. Synthetic lesson books only."""
import json

from runtime import nightly_lessons as nl


def row(n, *, status="active", names=(), since="2026-11-2{n}", kind="lesson",
        sources=None, text=None):
    return {"lesson_id": f"nightly-lesson-2026112{n}-0000000{n}", "kind": kind,
            "status": status, "names": list(names),
            "text": text or f"Process lesson {n}.",
            "episodes": ["2026-11-20", "2026-11-21"],
            "sources": sources if sources is not None else [
                f"cycle-receipt:cycle-a{n}", f"host-input-refusal:cycle-b{n}:ab#code"],
            "active_since": since.format(n=n)}


def book(*rows):
    return {"contract_version": 1, "night": "2026-11-25", "lessons": list(rows)}


def test_only_active_name_less_lessons_newest_first_capped_at_three():
    rows = [row(1), row(2), row(3), row(4), row(5, status="candidate"),
            row(6, status="retired"), row(7, names=["AAA"])]
    got = nl.standing_lessons(book(*rows))
    assert [r["lesson_id"] for r in got] == [
        "nightly-lesson-20261124-00000004", "nightly-lesson-20261123-00000003",
        "nightly-lesson-20261122-00000002"]
    first = got[0]
    assert first == {"lesson_id": "nightly-lesson-20261124-00000004",
                     "kind": "lesson", "active_since": "2026-11-24",
                     "episodes": 2, "text": "Process lesson 4.",
                     "cite": "host-input-refusal:cycle-b4:ab"}


def test_text_is_clipped_as_in_packets_and_bad_books_give_nothing():
    long = row(1, text="word " * 60)
    assert len(nl.standing_lessons(book(long))[0]["text"]) <= nl.PACKET_TEXT_CHARS
    assert nl.standing_lessons(None) == []
    assert nl.standing_lessons({"lessons": "x"}) == []
    assert nl.standing_lessons(book(row(1, sources=[]))) == []


def test_feedback_lessons_carry_the_standing_ones(tmp_path):
    from runtime.run_host_cycle import _with_standing_lessons

    assert _with_standing_lessons({"count": 0}, tmp_path) == {"count": 0}
    folder = tmp_path / "research_inbox" / nl.WORKER_ID
    folder.mkdir(parents=True)
    record = {
        "schema_version": 1, "status": "completed",
        "record_id": "mac-nightly-consolidation-20261125T220505Z",
        "worker_id": nl.WORKER_ID, "origin": "worker_attested",
        "observed_at": "2026-10-28T03:00:00Z",
        "expires_at": "2099-01-01T00:00:00Z",
        "deployment": {}, "selection": {}, "target": {},
        "request": {"role": nl.ROLE}, "result": book(row(1), row(2, names=["AAA"]))}
    (folder / f"{record['record_id']}.json").write_text(json.dumps(record))
    out = _with_standing_lessons({"count": 0}, tmp_path)
    assert [r["lesson_id"] for r in out["standing"]] == [
        "nightly-lesson-20261121-00000001"]
    assert out["count"] == 0
