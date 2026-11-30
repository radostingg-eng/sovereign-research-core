"""Run notes (runtime/run_notes.py): the validator and the staged intake.
Synthetic notes only; ZZZ is not a real ticker."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from .host_feedback import explain
from .run_notes import FEEDBACK_SECTION, note_problems, read_note
from .staged_intake import process_staging

CYCLE = "cycle-20261030T185702Z-zzzrun1"
NAME = f"{CYCLE}.json"


def note(**changes):
    value = {"cycle_id": CYCLE, "started_at": "2026-10-30T18:57:02Z",
             "outcome": "write_blocked",
             "summary": "A safety check blocked the stage write. ZZZ stays "
                        "a wait; next run retries the review."}
    value.update(changes)
    return {key: item for key, item in value.items() if item is not None}


def raw(value):
    return json.dumps(value).encode()


@pytest.mark.parametrize(("relative", "data", "problems"), [
    (NAME, raw(note()), []),
    (NAME, raw(note(started_at="2026-10-30T19:57:02.123+01:00")), []),
    (f"sub/{NAME}", raw(note()), ["path"]),
    ("notes.txt", b"plain words", ["path"]),
    ("x.semantic.json", raw(note()), ["name"]),
    (NAME, b"{" + b" " * 5000 + b"}", ["size"]),
    (NAME, b'{"cycle_id": "a", "cycle_id": "b"}', ["json"]),
    (NAME, b"[]", ["json"]),
    (NAME, raw(note(summary="Held 300 shares at the strike.")),
     ["digits:summary", "private_words:summary"]),
    (NAME, raw(note(summary="The write returned error #.")), []),
    (NAME, raw(note(net_liquidation="none")),
     ["account_field:net_liquidation"]),
    (NAME, raw(note(account_id="none", extra="words")),
     ["account_field:account_id", "keys"]),
    (NAME, raw(note(summary=None)), ["keys"]),
    (NAME, raw(note(outcome=["write_blocked"])), ["type:outcome"]),
    (NAME, raw(note(cycle_id="cycle-20261030T185702Z-other")), ["cycle_id"]),
    (NAME, raw(note(started_at="today")), ["started_at"]),
    (NAME, raw(note(outcome="blocked 2")), ["outcome"]),
    (NAME, raw(note(outcome="my_position")), ["outcome"]),
    (NAME, raw(note(summary="Held three hundred shares.")),
     ["number_words:summary"]),
    (NAME, raw(note(summary="A dozen contracts were left.")),
     ["number_words:summary"]),
    (NAME, raw(note(summary="Three hundred shares of ZZZ stay put.")),
     ["number_words:summary", "private_words:summary"]),
    (NAME, raw(note(summary="The quarter results land after a half-day "
                            "session.")), []),
    (NAME, raw(note(summary="Sold half my shares of ZZZ.")),
     ["private_words:summary"]),
    (NAME, raw(note(summary="My position in ZZZ is unchanged.")),
     ["private_words:summary"]),
    (NAME, raw(note(summary="We hold ZZZ through the print.")),
     ["private_words:summary"]),
    (NAME, raw(note(summary="Net liquidation fell after the open.")),
     ["private_words:summary"]),
    (NAME, raw(note(summary="word " * 130)), ["summary"]),
])
def test_note_rules(relative, data, problems):
    assert note_problems(relative, data) == problems


@pytest.fixture
def staging(tmp_path, monkeypatch):
    class NoteClock(datetime):
        @classmethod
        def now(cls, tz=None):
            fixed = datetime(2026, 10, 30, 20, tzinfo=timezone.utc)
            return fixed if tz is None else fixed.astimezone(tz)

    # A random receipt microsecond can contain the forbidden example digits.
    monkeypatch.setattr("runtime.staged_intake.datetime", NoteClock)
    staging = tmp_path / "host_staging"
    inputs = tmp_path / "host_input"
    (staging / "run_notes").mkdir(parents=True)
    inputs.mkdir()
    (inputs / ".promotion_policy.json").write_text(
        json.dumps({"schema_version": 1, "legacy_files": []}),
        encoding="utf-8")
    return staging, inputs


def test_valid_note_stays_and_is_not_refused(staging):
    staging_dir, inputs = staging
    path = staging_dir / "run_notes" / NAME
    path.write_bytes(raw(note()))
    promoted, refusals = process_staging(staging_dir, inputs, records=[])
    assert (promoted, refusals) == ([], [])
    assert read_note(path) == note()
    assert not (staging_dir / "rejected").exists()


def test_spelled_out_holdings_are_refused_erased_and_never_read(staging):
    """Adversarial round 5: words, not digits, carried the holding."""
    staging_dir, inputs = staging
    path = staging_dir / "run_notes" / NAME
    path.write_bytes(raw(note(
        summary="Held three hundred shares; my position in ZZZ is flat.")))
    assert read_note(path) is None
    _, refusals = process_staging(staging_dir, inputs, records=[])
    assert [row["reason"] for row in refusals] == [
        f"ValueError: run_note_invalid:run_notes/{NAME}:"
        "number_words:summary;private_words:summary"]
    assert not path.exists() and refusals[0]["erased"]
    ledger = (staging_dir / "rejected/REJECTIONS.jsonl").read_text()
    assert "hundred" not in ledger and "position in" not in ledger


def test_note_with_digits_or_account_field_is_refused_and_erased(staging):
    staging_dir, inputs = staging
    notes = staging_dir / "run_notes"
    (notes / NAME).write_bytes(raw(note(summary="Held 300 shares.")))
    other = "cycle-20261030T195702Z-zzzrun2.json"
    (notes / other).write_bytes(raw(note(
        cycle_id=other[:-5], buying_power="none")))
    _, refusals = process_staging(staging_dir, inputs, records=[])
    assert [row["reason"] for row in refusals] == [
        f"ValueError: run_note_invalid:run_notes/{NAME}:digits:summary;"
        "private_words:summary",
        f"ValueError: run_note_invalid:run_notes/{other}:"
        "account_field:buying_power"]
    assert all(row["erased"] and row["archive"] is None for row in refusals)
    assert list(notes.iterdir()) == []
    ledger = [json.loads(line) for line in (
        staging_dir / "rejected/REJECTIONS.jsonl").read_text().splitlines()]
    assert [row["codes"] for row in ledger] == [
        ["run_note_invalid:digits:summary;private_words:summary"],
        ["run_note_invalid:account_field:buying_power"]]
    assert [row["cycle_id"] for row in ledger] == [CYCLE, other[:-5]]
    assert sorted(path.name for path in (staging_dir / "rejected").iterdir()) \
        == ["REJECTIONS.jsonl"]
    assert "300" not in (staging_dir / "rejected/REJECTIONS.jsonl").read_text()
    again = process_staging(staging_dir, inputs, records=[])
    assert again == ([], [])


def test_candidates_are_admitted_and_refused_as_before(staging):
    """A candidate staged under run_notes/ is still refused (and erased);
    a valid note beside a top-level candidate changes nothing about it."""
    staging_dir, inputs = staging
    candidate = b'{"a": 1}'
    (staging_dir / "run_notes" / "x.semantic.json").write_bytes(candidate)
    _, refusals = process_staging(staging_dir, inputs, records=[])
    assert [row["reason"] for row in refusals] == [
        "ValueError: run_note_invalid:run_notes/x.semantic.json:name"]

    top = "cycle-20261030T185702Z-zzzrun1.semantic.json"
    results = []
    for with_note in (False, True):
        root = staging_dir.parent / f"pass-{with_note}"
        staged, given = root / "host_staging", root / "host_input"
        staged.mkdir(parents=True)
        given.mkdir()
        (given / ".promotion_policy.json").write_text(
            json.dumps({"schema_version": 1, "legacy_files": []}),
            encoding="utf-8")
        (staged / top).write_bytes(candidate)
        if with_note:
            (staged / "run_notes").mkdir()
            (staged / "run_notes" / NAME).write_bytes(raw(note()))
        promoted, refused = process_staging(staged, given, records=[])
        results.append((promoted, [row["reason"] for row in refused]))
    assert results[0] == results[1] and results[0][1]


def test_refusal_guidance_points_to_feedback_run_note():
    entry = explain("run_note_invalid:digits:summary")
    assert "FEEDBACK run_note" in entry["fix"]
    assert entry["detail"] == "digits:summary"
    assert FEEDBACK_SECTION["path"] == "host_staging/run_notes/<cycle_id>.json"


def test_the_host_check_matches_the_mac_on_every_rule():
    """host_tools/run_note_check.js gives note_problems' codes before the
    write, except the wording check only the Mac runs (29 notes were erased
    for digits before the host could check one)."""
    import subprocess
    from pathlib import Path

    cycle = "cycle-20261122T115456Z-syn22"
    good = {"cycle_id": cycle, "started_at": "2026-11-22T11:54:56.000Z",
            "outcome": "other", "summary": "Staged nothing: the helper threw."}
    cases = [
        (good, None), (good, f"{cycle}.json"), (good, f"x/{cycle}.json"),
        (good, "cycle-x.json"), (good, f"{cycle}.txt"),
        ({**good, "summary": "Error code 403 from the write."}, None),
        ({**good, "summary": "Error code \uff14\uff10\uff13."}, None),
        ({**good, "summary": "Three reads failed."}, None),
        ({**good, "summary": "A half-day session; quarter results due."}, None),
        ({**good, "summary": "x" * 600}, None),
        ({**good, "summary": "x" * 601}, None),
        ({**good, "summary": "\U0001f4c8" * 600}, None),
        ({**good, "summary": "   "}, None),
        ({**good, "outcome": "failed"}, None),
        ({**good, "started_at": "2026-11-22 11:54"}, None),
        ({**good, "started_at": "2026-11-31T11:54:00Z"}, None),
        ({**good, "started_at": "2026-11-22T25:54:00Z"}, None),
        ({**good, "started_at": "2026-11-22T11:54:00"}, None),
        ({**good, "cycle_id": "cycle-20261122T115456Z-other"}, None),
        ({**good, "summary": 7}, None),
        ({k: v for k, v in good.items() if k != "summary"}, None),
        ({**good, "extra": "x"}, None),
        ({**good, "cash_balance": "x"}, None),
        ({**good, "summary": "y" * 4100}, None),
        ([good], f"{cycle}.json"),
        ({**good, "cycle_id": "cycle-20261122T115456Z-one"},
         "cycle-20261122T115456Z-one.json"),
    ]
    program = """
const fs=require('node:fs');
const check=new Function(fs.readFileSync('host_tools/run_note_check.js','utf8')+';return runNoteCheck')();
const rows=JSON.parse(fs.readFileSync(0,'utf8'));
console.log(JSON.stringify(rows.map(([n,f])=>check(n,f))));
"""
    root = Path(__file__).resolve().parents[1]
    run = subprocess.run(["node", "-e", program], cwd=root, check=True,
                         input=json.dumps(cases), capture_output=True,
                         text=True)
    for (note, name), host in zip(cases, json.loads(run.stdout)):
        name = name or f"{note['cycle_id']}.json"
        mac = [code for code in note_problems(name, json.dumps(
            note, ensure_ascii=False, separators=(",", ":")).encode())
               if not code.startswith("private_words")]
        assert sorted(host) == sorted(mac), (note, name, host, mac)
    assert json.loads(run.stdout)[0] == []
    assert "run_note_check.js" in FEEDBACK_SECTION["rules"]
