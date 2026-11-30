"""Run notes: what a host run that staged nothing leaves for the Mac (#416).

A run whose candidate never reaches GitHub (a safety block on the write,
an unverified write, a preflight or helper error, a failed read, a crash in
a code step) used to leave the host chat as its only record. host-task.md
section 5 RUN NOTE now has such a run write, before its chat reply, one
small JSON file: ``host_staging/run_notes/<cycle_id>.json`` with exactly
the keys of ``NOTE_KEYS``, as FEEDBACK ``run_note`` (``FEEDBACK_SECTION``)
says.

A note is not a candidate: admission never reads it and it changes no
candidate's admission. The staged intake (runtime/staged_intake.py) checks
every file under run_notes/ with ``note_problems``; a valid note stays in
place for ops.host_report and ops.watch_tick, any other file is refused
(``run_note_invalid``) and erased, never archived, because a note that
breaks the rules may hold account detail and the host's write already
published it once.

The rules, so a note can never carry account detail:

* only the four keys, each a string; nothing nested;
* ``cycle_id`` is the file's own name and a cycle id; ``started_at`` an ISO
  time with an offset: the only places a digit may appear;
* ``outcome`` one of ``OUTCOMES``;
* ``summary`` words only, at most ``SUMMARY_MAX_CHARS``: no digit at all;
* no field holds a number word (``NUMBER_WORD``: one, three hundred, a
  dozen, ...) or what ops/answer.py ``private_words`` refuses in a recorded
  answer: an ownership or position statement ("my position in X", "shares
  of X", "I hold X", "half my shares"), account wording or an account
  value (adversarial round 5: spelled-out holdings passed the digit rule).
  Half and quarter are no number words here: a half-day session and a
  quarter's results are ordinary, and an erased note is a lost diagnosis;
* a key naming an account field (account_data_cutover's id and value keys,
  account_attestation's forbidden key substrings) is reported as such.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping

from .account_attestation import FORBIDDEN_KEY_SUBSTRINGS
from .account_data_cutover import private_account_data_paths
from .timestamps import parse_iso_timestamp

RUN_NOTES_DIRECTORY = "run_notes"
RUN_NOTE_CODE = "run_note_invalid"
NOTE_KEYS = ("cycle_id", "started_at", "outcome", "summary")
SUMMARY_MAX_CHARS = 600
NOTE_MAX_BYTES = 4096
CYCLE_ID = re.compile(r"cycle-\d{8}T\d{6}Z-[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
DIGIT = re.compile(r"\d")
NUMBER_WORD = re.compile(
    r"\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|"
    r"twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|"
    r"twenty|thirty|forty|fourty|fifty|sixty|seventy|eighty|ninety|"
    r"hundreds?|thousands?|millions?|billions?|trillions?|dozens?)\b",
    re.IGNORECASE)
ISO_TIME = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:\d{2})")
OUTCOMES = ("write_blocked", "unverified", "preflight_failed", "helper_error",
            "read_failed", "code_error", "other")

FEEDBACK_SECTION: dict[str, Any] = {
    "what_this_means": (
        "A run that stages nothing (write blocked or unverified, preflight "
        "or a helper threw, a read failed, a code step crashed) leaves one "
        "note so the Mac sees the run; otherwise the chat is its only "
        "record. Write it even when FEEDBACK is unavailable, using the "
        "brief's fallback shape. This section lives in host_input/FEEDBACK.json, "
        "not the staging validator receipt. It is a new write, never a resend: none of the blocked "
        "text, one create_file, never retried. If the note's own write is "
        "blocked or fails, stop: chat only."),
    "path": f"host_staging/{RUN_NOTES_DIRECTORY}/<cycle_id>.json",
    "shape": {
        "cycle_id": "<this run's cycle_id>",
        "started_at": "<ISO time with offset>",
        "outcome": "|".join(OUTCOMES),
        "summary": ("<words: the failing step and its error, what the run "
                    f"found and decided; at most {SUMMARY_MAX_CHARS} "
                    "characters>"),
    },
    "rules": (
        "JSON.stringify of exactly these four string keys, in a separate "
        "try/catch code step before the chat "
        "reply. Words only: no digit outside cycle_id and started_at and no "
        "number word anywhere (leave numbers out; write an error's digits "
        "as #); no account field, account wording or ownership or position "
        "statement (what he owns or holds, is long or short of, his "
        "position). Before create_file run host_tools/run_note_check.js "
        "runNoteCheck(note, '<cycle_id>.json'); fix every code it returns "
        "([] passes every rule but the wording one, which the Mac alone "
        "checks). It never writes or retries. The Mac erases a note that "
        f"breaks a rule and lists it in refused as {RUN_NOTE_CODE}."),
}


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate key")
        value[key] = item
    return value


def _decode(data: bytes) -> Any:
    # host_input_validator.decode_json imports host_feedback, which imports
    # this module for FEEDBACK run_note: the same duplicate-key rule here.
    return json.loads(data.decode("utf-8"), object_pairs_hook=_pairs)


def _account_key(key: str) -> bool:
    lower = key.lower()
    return bool(private_account_data_paths({key: "1"})) or any(
        token in lower for token in FORBIDDEN_KEY_SUBSTRINGS)


def note_problems(relative: str, data: bytes) -> list[str]:
    """Why the file at ``relative`` (under run_notes/) is not a valid note,
    as short words (never a value from the file); ``[]`` when it is."""
    parts = relative.split("/")
    name = parts[-1]
    if len(parts) != 1 or not name.endswith(".json"):
        return ["path"]
    stem = name[:-len(".json")]
    if not CYCLE_ID.fullmatch(stem):
        return ["name"]
    if len(data) > NOTE_MAX_BYTES:
        return ["size"]
    try:
        value = _decode(data)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return ["json"]
    if not isinstance(value, Mapping):
        return ["json"]
    problems = [f"account_field:{key}" for key in value
                if key not in NOTE_KEYS and _account_key(str(key))]
    extra = [key for key in value
             if key not in NOTE_KEYS and not _account_key(str(key))]
    if extra or any(key not in value for key in NOTE_KEYS):
        problems.append("keys")
    for key in NOTE_KEYS:
        if key in value and not isinstance(value[key], str):
            problems.append(f"type:{key}")
    if problems:
        return problems
    if value["cycle_id"] != stem:
        problems.append("cycle_id")
    started = value["started_at"]
    if not ISO_TIME.fullmatch(started) or parse_iso_timestamp(started) is None:
        problems.append("started_at")
    if value["outcome"] not in OUTCOMES:
        problems.append("outcome")
    summary = value["summary"]
    if DIGIT.search(summary):
        problems.append("digits:summary")
    if not summary.strip() or len(summary) > SUMMARY_MAX_CHARS:
        problems.append("summary")
    from .private_words import private_words

    for key in NOTE_KEYS:
        if NUMBER_WORD.search(value[key]):
            problems.append(f"number_words:{key}")
        if private_words(value[key]) is not None:
            problems.append(f"private_words:{key}")
    return problems


def read_note(path: Path) -> dict[str, str] | None:
    """A valid note's fields, else None (for the readers in ops/)."""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if note_problems(path.name, data):
        return None
    return dict(_decode(data))


__all__ = [
    "FEEDBACK_SECTION", "NOTE_KEYS", "RUN_NOTE_CODE", "RUN_NOTES_DIRECTORY",
    "note_problems", "read_note",
]
