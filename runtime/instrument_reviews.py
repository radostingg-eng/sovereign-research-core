"""Weekly instrument-class review duty and its verdicts (#416).

Brain review item 14: in 41 days the system ran no research on ETFs, bond
funds, index options, currencies, crypto or event contracts (T-bills got
four runs, none with a verdict), and the discovery worker's ETF, bond fund,
managed-futures and gold royalty leads were never dispositioned. This duty
makes the host evaluate one instrument class beyond single stocks a week
and end it with a verdict.

Rotation: ``instrument_review_rotation.json`` (committed next to this
module), classes in review-priority order, each with the question this
operator must have answered (sells long-dated covered calls and
cash-secured puts, never buys options, EU retail client at IBKR).

Duty ``instrument_review`` (NEXT_RUN, appended by ``work_order.
write_next_run``): one instance a week, ``due_at`` Wednesday 00:00
Europe/Prague (the first off-hours run of the week's review day), always
``due_now`` until done. Its label says an off-hours run reviews structure
only and leaves pricing to a US-session run after that run's own pricing
(quota review 2026-10-28, finding 20: no run is presumed to create an
instruction), and names the answers the review owes (eligibility never
assumed). The week's class is the first rotation class with
no verdict in the 8 weeks before ``due_at`` (all reviewed: the least
recently reviewed), so a later verdict never changes the week's class.
Only an accepted run started at or after ``due_at`` whose accepted research
row carries the line ``instrument review <class_id>: adopt|watch|reject
<reason>`` for that class marks it ``done``. While due the row names the
class, its question and the verdict line, and its label names that exact
line; done, the verdict word and ``done_by``.

``not_credited`` (while due): accepted runs started in the window that wrote
an instrument-review verdict word (adopt, watch or reject after "instrument
review") somewhere in their input without the counted line for this class,
each with what it wrote. cycle-20261028T052741Z-syn14 is the case:
accepted (its finalization was recovered later, which does not matter here:
acceptance is the receipt), it wrote "Broad-equity ETF instrument review:
watch, not adopt." in a stage summary, never the line, so the duty stayed
due and the next run repeated the review. The host restates such a verdict
with the line instead of redoing the work.

Verdicts are parsed read-side from accepted research text (each research
row's question and finding); a reason shorter than 10 characters or the
template placeholder never counts. ``eligibility`` is ``stated`` when the
same row says anything about eligibility, else ``not stated`` (the brain
report shows it: eligibility must be evidenced or stated unknown). Nothing
here gates admission or trades anything; event contracts are information
only.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

ROTATION_PATH = Path(__file__).resolve().with_name(
    "instrument_review_rotation.json")
DUTY_ID = "instrument_review"
# Off-hours a review covers structure only: the 2026-10-28 ETF review
# priced puts from FROZEN quotes at 04:00-07:00Z and reported yields.
OFF_HOURS = (
    "off-hours structure only (listed expiries, contract specs, "
    "eligibility, correlation with the book), no premiums, spreads or "
    "yields from frozen quotes; pricing waits for a US-session run after "
    "its own pricing")
# R8 (#416): moved from prompts/host-task.md, which keeps the verdict line.
ANSWERS = (
    "Answer whether he can sell covered calls or cash-secured puts on it at "
    "the longest listed expiry, what it adds to the book's risk, and whether "
    "his EU retail IBKR account may trade it, from an IBKR read or an "
    "official source or stated as unknown, never assumed; event contracts "
    "are information only")
DUTY_LABEL = (
    f"Weekly instrument-class review, {OFF_HOURS}; a research row's finding "
    "ends with verdict_line")
DUE_LABEL = (
    f"Weekly instrument-class review, {OFF_HOURS}. Answer the class "
    f"question. {ANSWERS}. Only an accepted run whose research row finding ends with "
    "this exact line clears it (not_credited runs lacked it: restate their "
    "verdict with it): {line}")
VERDICTS = ("adopt", "watch", "reject")
PRAGUE_TZ = ZoneInfo("Europe/Prague")
DUE_WEEKDAY = 2  # Wednesday
SKIP_REVIEWED = timedelta(weeks=8)
MIN_REASON_CHARS = 10
MAX_REASON_CHARS = 300
MAX_NOT_CREDITED = 3
MAX_WROTE_CHARS = 120

_CLASS_ID = re.compile(r"^[a-z][a-z0-9_]{1,47}$")
_CYCLE_START = re.compile(r"^cycle-(\d{8}T\d{6})Z-")
_VERDICT_LINE = re.compile(
    r"\binstrument[ \t]+review[ \t]+[`'\"]?"
    r"(?P<class_id>[A-Za-z][A-Za-z0-9_\-]{1,47})[`'\"]?[ \t]*:[ \t]*"
    r"(?P<verdict>adopt|watch|reject)(?![|\w])(?P<reason>[^\n]*)",
    re.IGNORECASE,
)
_ELIGIBILITY = re.compile(r"\beligib", re.IGNORECASE)
# A verdict word after "instrument review" in any text of a run. The
# template placeholder "adopt|watch|reject" never matches.
_VERDICT_ATTEMPT = re.compile(
    r"\binstrument[ \t_-]*review\b[^\n]{0,80}?"
    r"(?<![|\w])(?:adopt|watch|reject)(?![|\w])",
    re.IGNORECASE,
)


def _as_list(value: Any) -> list[Any]:
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return list(value)
    return []


def _as_mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _aware(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now


def cycle_start(cycle_id: Any) -> datetime | None:
    match = _CYCLE_START.match(str(cycle_id or ""))
    if match is None:
        return None
    return datetime.strptime(match.group(1), "%Y%m%dT%H%M%S").replace(
        tzinfo=timezone.utc)


def load_rotation(path: Path | str | None = None) -> list[dict[str, Any]]:
    """The committed rotation classes, in order. Raises OSError or
    ValueError on a missing or malformed file (the duty is then named in
    NEXT_RUN omissions)."""
    text = Path(path or ROTATION_PATH).read_text(encoding="utf-8")
    data = json.loads(text)
    if not isinstance(data, Mapping) or data.get("version") != 1:
        raise ValueError("instrument review rotation: version 1 required")
    classes: list[dict[str, Any]] = []
    for raw in _as_list(data.get("classes")):
        row = _as_mapping(raw)
        class_id = _text(row.get("class_id"))
        label, question = _text(row.get("label")), _text(row.get("question"))
        if not _CLASS_ID.match(class_id) or not label or not question:
            raise ValueError(
                f"instrument review rotation: bad class {class_id or raw!r}")
        if any(c["class_id"] == class_id for c in classes):
            raise ValueError(
                f"instrument review rotation: duplicate class {class_id}")
        classes.append({
            "class_id": class_id, "label": label, "question": question,
            "information_only": row.get("information_only") is True,
        })
    if not classes:
        raise ValueError("instrument review rotation: no classes")
    return classes


def parse_verdicts(text: Any) -> list[dict[str, str]]:
    """``instrument review <class_id>: adopt|watch|reject <reason>`` lines
    in free text, class ids normalised to lower case with underscores."""
    rows = []
    for match in _VERDICT_LINE.finditer(text if isinstance(text, str) else ""):
        reason = match.group("reason").strip(" \t:;,.-")[:MAX_REASON_CHARS]
        if len(reason) < MIN_REASON_CHARS or "<reason>" in reason.lower():
            continue
        rows.append({
            "class_id": match.group("class_id").lower().replace("-", "_"),
            "verdict": match.group("verdict").lower(),
            "reason": reason,
        })
    return rows


def verdicts_from_inputs(
    inputs: Sequence[Any],
    class_ids: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """One verdict per (accepted run, class), the first in research order:
    cycle id and start, class, verdict, reason and whether that research
    row states eligibility. ``inputs`` are accepted inputs only; a run with
    several copies (canonical input and accepted source) counts once."""
    known = set(class_ids) if class_ids is not None else None
    found: dict[tuple[str, str], dict[str, Any]] = {}
    for raw in _as_list(inputs):
        data = _as_mapping(raw)
        cycle_id = _text(data.get("cycle_id"))
        started = cycle_start(cycle_id)
        if started is None:
            continue
        for row in map(_as_mapping, _as_list(data.get("research"))):
            text = "\n".join(filter(None, (
                _text(row.get("question")), _text(row.get("finding")))))
            for verdict in parse_verdicts(text):
                if known is not None and verdict["class_id"] not in known:
                    continue
                found.setdefault((cycle_id, verdict["class_id"]), {
                    "cycle_id": cycle_id, "started_at": started, **verdict,
                    "eligibility": ("stated" if _ELIGIBILITY.search(text)
                                    else "not stated"),
                })
    return sorted(found.values(),
                  key=lambda row: (row["started_at"], row["cycle_id"],
                                   row["class_id"]))


def _strings(value: Any):
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, Sequence) and not isinstance(value, bytes):
        for item in value:
            yield from _strings(item)


def not_credited(
    inputs: Sequence[Any],
    class_id: str,
    due_at: datetime,
    now: datetime,
    verdicts: Sequence[Mapping[str, Any]],
) -> list[dict[str, str]]:
    """Accepted runs started in ``[due_at, now]`` that wrote an
    instrument-review verdict word without a counted verdict for
    ``class_id``, newest last, each with the first text it wrote."""
    credited = {row["cycle_id"] for row in verdicts
                if row["class_id"] == class_id}
    found: dict[str, dict[str, str]] = {}
    for raw in _as_list(inputs):
        data = _as_mapping(raw)
        cycle_id = _text(data.get("cycle_id"))
        started = cycle_start(cycle_id)
        if (started is None or not due_at <= started <= now
                or cycle_id in credited or cycle_id in found):
            continue
        for text in _strings(data):
            match = _VERDICT_ATTEMPT.search(text)
            if match is not None:
                wrote = text[match.start():].split("\n", 1)[0]
                found[cycle_id] = {
                    "cycle_id": cycle_id,
                    "wrote": wrote[:MAX_WROTE_CHARS].strip(),
                }
                break
    return sorted(found.values(),
                  key=lambda row: row["cycle_id"])[-MAX_NOT_CREDITED:]


def week_start(now: datetime | None = None) -> datetime:
    """This week's ``due_at``: the latest Wednesday 00:00 Europe/Prague at
    or before ``now``."""
    local = _aware(now).astimezone(PRAGUE_TZ)
    day = local.date() - timedelta(days=(local.weekday() - DUE_WEEKDAY) % 7)
    return datetime.combine(day, time(0, 0), tzinfo=PRAGUE_TZ)


def select_class(
    rotation: Sequence[Mapping[str, Any]],
    verdicts: Sequence[Mapping[str, Any]],
    due_at: datetime,
) -> Mapping[str, Any]:
    """The first rotation class without a verdict in the 8 weeks before
    ``due_at``; every class reviewed: the least recently reviewed one."""
    last: dict[str, datetime] = {}
    for row in verdicts:
        started = row["started_at"]
        if started < due_at and started > last.get(
                row["class_id"], datetime.min.replace(tzinfo=timezone.utc)):
            last[row["class_id"]] = started
    for row in rotation:
        seen = last.get(row["class_id"])
        if seen is None or seen < due_at - SKIP_REVIEWED:
            return row
    return min(rotation, key=lambda row: last[row["class_id"]])


def review_week(
    rotation: Sequence[Mapping[str, Any]],
    verdicts: Sequence[Mapping[str, Any]],
    now: datetime | None = None,
) -> dict[str, Any]:
    """This week's instance: ``due_at``, the class and the verdict that
    made it done (an accepted run started in ``[due_at, now]``), or None."""
    now_utc = _aware(now)
    due_at = week_start(now_utc)
    chosen = select_class(rotation, verdicts, due_at)
    done = next((
        row for row in verdicts
        if row["class_id"] == chosen["class_id"]
        and due_at <= row["started_at"] <= now_utc), None)
    return {"due_at": due_at, "class": dict(chosen), "verdict": done}


def instrument_review_duty(
    inputs: Sequence[Any],
    *,
    now: datetime | None = None,
    rotation: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """The compact NEXT_RUN duty row for this week."""
    rotation = list(rotation) if rotation is not None else load_rotation()
    verdicts = verdicts_from_inputs(
        inputs, [row["class_id"] for row in rotation])
    now_utc = _aware(now)
    week = review_week(rotation, verdicts, now_utc)
    chosen, verdict = week["class"], week["verdict"]
    duty: dict[str, Any] = {
        "id": DUTY_ID, "label": DUTY_LABEL,
        "due_at": week["due_at"].isoformat(),
        "status": "done" if verdict else "due_now",
        "class": chosen["class_id"],
    }
    if verdict:
        duty.update(done_by=verdict["cycle_id"], verdict=verdict["verdict"])
        return duty
    line = (f"instrument review {chosen['class_id']}: adopt|watch|reject "
            "<reason>")
    duty["label"] = DUE_LABEL.format(line=line)
    duty["question"] = chosen["question"]
    if chosen.get("information_only"):
        duty["information_only"] = True
    duty["verdict_line"] = line
    missed = not_credited(inputs, chosen["class_id"], week["due_at"],
                          now_utc, verdicts)
    if missed:
        duty["not_credited"] = missed
    return duty


def attach_instrument_review_duty(
    order: dict[str, Any],
    inputs: Sequence[Any],
    *,
    now: datetime | None = None,
) -> bool:
    """Append duty ``instrument_review`` to a built NEXT_RUN order. Never
    raises: a failure is named in ``omissions``."""
    try:
        duty = instrument_review_duty(inputs, now=now)
    except Exception as error:  # noqa: BLE001 - a bad duty must not sink NEXT_RUN
        order["omissions"] = [
            *order.get("omissions", []),
            f"{DUTY_ID}: {type(error).__name__}: {error}"[:240]]
        return False
    order["duties"] = [*order.get("duties", []), duty]
    return True
