"""Coordinator notes: a targeted ask from the coordinator to the host (#940).

The brief (prompts/host-task.md) holds standing rules and is nearly full;
NEXT_RUN is the host's work order. Neither carried a one-off question such
as "paste the error of the run at 02:57" or "redo today's allocation with
cards", so the only way to ask was another brief change.

``operator/coordinator_notes.json`` holds at most ``MAX_NOTES`` notes:
``{"notes": [{"id", "ask", "created_at", "until"}]}``. A note is an
ordinary NEXT_RUN duty (``coordinator_note:<id>``) from ``created_at`` to
``until``, so the host's duty rules apply. It closes the way the daily risk
digest does: an accepted candidate whose decision.rationale or
host_work.result carries the line ``note <id>: done`` or ``note <id>:
declined <reason>`` (``ANSWER``); a refused run's line proves nothing.
Ids are lower-case words and hyphens, so the line also fits a run note,
where digits are not allowed. The file is data
(ops/train.py DATA_FILES): the coordinator lands it on main directly.
A note never asks for account values; it is published like any operator
file.
"""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import re
from typing import Any, Mapping

from .timestamps import parse_iso_timestamp

PATH = Path("operator/coordinator_notes.json")
MAX_NOTES = 5
ASK_MAX_CHARS = 400
NOTE_ID = re.compile(r"[a-z][a-z-]{2,40}")
DUTY_PREFIX = "coordinator_note:"
OUTPUT_PREFIX = "note:"
ANSWER = re.compile(
    r"\bnote[ \t]+([a-z][a-z-]{2,40})[ \t]*:[ \t]*(done|declined)\b",
    re.IGNORECASE)


def load(root: Path | str) -> list[dict[str, Any]]:
    """The valid notes of ``root``'s file, at most ``MAX_NOTES``; a note
    with a bad id, ask or time is left out, never guessed."""
    try:
        data = json.loads((Path(root) / PATH).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    notes = data.get("notes") if isinstance(data, Mapping) else None
    return load_rows(notes if isinstance(notes, list) else [])[:MAX_NOTES]


def load_rows(notes: list[Any]) -> list[dict[str, Any]]:
    """The valid notes among ``notes``, in order."""
    valid = []
    for row in notes:
        if not isinstance(row, Mapping) or set(row) != {
                "id", "ask", "created_at", "until"}:
            continue
        ask, start, end = row["ask"], parse_iso_timestamp(
            row["created_at"]), parse_iso_timestamp(row["until"])
        if (not isinstance(row["id"], str) or not NOTE_ID.fullmatch(row["id"])
                or not isinstance(ask, str) or not ask.strip()
                or len(ask) > ASK_MAX_CHARS or start is None or end is None
                or end <= start):
            continue
        valid.append(dict(row))
    return valid


def answered(texts: list[str]) -> list[str]:
    """``note:<id>`` for every answer line in ``texts``."""
    return sorted({f"{OUTPUT_PREFIX}{match.group(1).lower()}"
                   for text in texts for match in ANSWER.finditer(text)})


def duty(note: Mapping[str, Any], now_utc: datetime) -> dict[str, Any] | None:
    """The note as a NEXT_RUN duty while it is open, else None."""
    start = parse_iso_timestamp(note["created_at"])
    end = parse_iso_timestamp(note["until"])
    if start is None or end is None or not start <= now_utc < end:
        return None
    return {
        "id": f"{DUTY_PREFIX}{note['id']}",
        "label": (f"Coordinator note {note['id']}: {note['ask']} Answer in "
                  "decision.rationale (host_work.result if focused) with the "
                  f"line \"note {note['id']}: done\" or \"note {note['id']}: "
                  "declined <reason>\"."),
        "due_at": note["created_at"],
        "until": note["until"],
        "status": "due_now",
    }
