"""Value-free Mac stress-close recommendations, revalidated by the host.

Private reports hold the decision and account figures. This projection carries
only option terms and a reason class. Cached terms survive an offline Mac;
they never replace this run's live holdings, orders and quotes.
"""
from __future__ import annotations

from .profile_paths import local_state_dir

import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping
from zoneinfo import ZoneInfo

from .book_events import canonical_underlying
from .timestamps import effective_as_of, parse_iso_timestamp

SCHEMA = "sovereign.stress_close.v1"
DUTY_ID = "stress_close"
REASON = "stress: margin deficit before -35% tech-led"
PLAN_FIELDS = frozenset({
    "schema", "generated_at", "valid_until", "statement_date",
    "reason_class", "options",
})
TERM_FIELDS = frozenset({"symbol", "right", "strike", "expiry"})
PLAN_NAME = "stress-close-recommendations.json"
OPTIONS_REF = "as duty.options"
_DESCRIPTION = re.compile(
    r"^(.+?)\s+(\d{4}-\d{2}-\d{2})\s+(\d+(?:\.\d+)?)\s+(?:Put|PUT|P)$")
_OUTCOME = re.compile(
    r"^stress-close (.+?) (\d{4}-\d{2}-\d{2}) "
    r"(\d+(?:\.\d+)?) Put: (keep|deferred)\b", re.M)
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CONID = re.compile(r"^([1-9]\d*)(?:@[^@\s]+)?$")


def aware(value: Any) -> datetime | None:
    parsed = (value if isinstance(value, datetime) else
              parse_iso_timestamp(value) if isinstance(value, str) else None)
    return (parsed.astimezone(timezone.utc) if isinstance(parsed, datetime)
            and parsed.tzinfo is not None else None)


def valid_term(row: Any) -> bool:
    if not isinstance(row, Mapping) or set(row) != TERM_FIELDS:
        return False
    strike = row["strike"]
    if not isinstance(row["expiry"], str) or not _DATE.fullmatch(row["expiry"]):
        return False
    try:
        datetime.strptime(row["expiry"], "%Y-%m-%d")
    except (TypeError, ValueError):
        return False
    return (isinstance(row["symbol"], str) and bool(row["symbol"])
            and canonical_underlying(row["symbol"]) == row["symbol"]
            and row["right"] == "PUT"
            and isinstance(strike, (int, float)) and not isinstance(strike, bool)
            and math.isfinite(strike) and strike > 0)


def key(row: Mapping[str, Any]) -> tuple[str, str, float, str]:
    return row["symbol"], row["right"], float(row["strike"]), row["expiry"]


def valid_outcome(row: Any) -> bool:
    return (isinstance(row, Mapping) and set(row) == TERM_FIELDS | {"status"}
            and row["status"] in ("staged", "keep", "deferred")
            and valid_term({k: row[k] for k in TERM_FIELDS}))


def valid_plan(value: Any) -> bool:
    if not isinstance(value, Mapping) or set(value) != PLAN_FIELDS:
        return False
    issued, until = aware(value["generated_at"]), aware(value["valid_until"])
    if (not isinstance(value["statement_date"], str)
            or not _DATE.fullmatch(value["statement_date"])):
        return False
    try:
        datetime.strptime(value["statement_date"], "%Y-%m-%d")
    except (TypeError, ValueError):
        return False
    rows = value["options"]
    return (value["schema"] == SCHEMA and value["reason_class"] == REASON
            and issued is not None and until is not None and issued < until
            and isinstance(rows, list) and all(valid_term(row) for row in rows)
            and len({key(row) for row in rows}) == len(rows))


def read_plan(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return dict(value) if valid_plan(value) else None


def cached_duty(next_run: Path) -> dict[str, Any] | None:
    """Read only the strict value-free plan, never copy other NEXT_RUN data."""
    try:
        order = json.loads(next_run.read_text(encoding="utf-8"))
        duties = order.get("duties", [])
    except (OSError, ValueError, AttributeError):
        return None
    for duty in duties if isinstance(duties, list) else []:
        if isinstance(duty, Mapping) and duty.get("id") == DUTY_ID:
            plan = duty.get("recommendation")
            if isinstance(plan, Mapping) and plan.get("options") == OPTIONS_REF:
                plan = {**plan, "options": duty.get("options")}
            completed = duty.get("completed", [])
            if (valid_plan(plan) and isinstance(completed, list)
                    and all(valid_term(row) for row in completed)):
                return {"recommendation": dict(plan), "completed": completed}
            return None
    return None


def _term(description: Any) -> dict[str, Any] | None:
    match = _DESCRIPTION.fullmatch(description) if isinstance(description, str) else None
    if match is None:
        return None
    symbol, expiry, strike = match.groups()
    row = {"symbol": symbol, "right": "PUT", "expiry": expiry,
           "strike": float(strike)}
    return row if valid_term(row) else None


def _contract(value: Any) -> str | None:
    match = _CONID.fullmatch(str(value or ""))
    return match.group(1) if match else None


def candidate_outcomes(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    """A verified single BUY-to-close draft completes that exact contract.

    A rationale or a create without a later listing cannot complete it.
    Quantity is deliberately never projected.
    """
    from .work_order import verified_creates

    decision = data.get("decision")
    instruction = decision.get("instruction") if isinstance(decision, Mapping) else None
    outcomes = []
    if isinstance(instruction, Mapping) and instruction.get("action") == "BUY_TO_CLOSE":
        row = _term(instruction.get("contract_description"))
        conid = _contract(instruction.get("contract_id_ex") or instruction.get("conid"))
        creates = verified_creates(data.get("order_instruction_activity"))
        for hit in creates:
            if row is None or hit.get("combo") or hit.get("symbol") != row["symbol"]:
                continue
            activity = data.get("order_instruction_activity") or []
            if not isinstance(activity, list):
                continue
            created_at = next((i for i, operation in enumerate(activity)
                if isinstance(operation, Mapping)
                and str(operation.get("operation") or "").lower() == "create"
                and str(operation.get("instruction_id") or
                    (operation["result"].get("id") if isinstance(
                        operation.get("result"), Mapping) else None))
                == hit["instruction_id"]), None)
            for operation in activity[created_at + 1:] if created_at is not None else []:
                if (not isinstance(operation, Mapping)
                        or str(operation.get("operation") or "").lower() != "get"):
                    continue
                result = operation.get("result")
                listed = result.get("instructions", []) if isinstance(result, Mapping) else []
                for saved in listed if isinstance(listed, list) else []:
                    if (isinstance(saved, Mapping)
                            and str(saved.get("id")) == hit["instruction_id"]
                            and _contract(saved.get("contract_id_ex") or saved.get("conid")) == conid
                            and conid is not None
                            and str(saved.get("side") or saved.get("action") or "").upper()
                            in ("BUY", "BUY_TO_CLOSE")):
                        outcomes.append({**row, "status": "staged"})
    texts = [decision.get("rationale") if isinstance(decision, Mapping) else None]
    work = data.get("host_work")
    if isinstance(work, Mapping):
        texts.append(work.get("result"))
    for text in texts:
        for match in _OUTCOME.finditer(text if isinstance(text, str) else ""):
            symbol, expiry, strike, status = match.groups()
            row = _term(f"{symbol} {expiry} {strike} Put")
            if row is not None:
                outcomes.append({**row, "status": status})
    return outcomes


def pending_options(plan: Mapping[str, Any], accepted_inputs: Iterable[Any],
                    now: datetime) -> list[dict[str, Any]]:
    """Staged drafts stay done even after deletion; keep lasts this session.

    A new Mac recommendation has its own generation time. Deferred quote
    reads never clear a recommendation.
    """
    ny = ZoneInfo("America/New_York")

    done = set()
    deferred = {}
    issued = aware(plan["generated_at"])
    for data in accepted_inputs:
        if not isinstance(data, Mapping):
            continue
        at = aware(effective_as_of(data))
        if at is None or not issued <= at <= now:
            continue
        for row in candidate_outcomes(data):
            if row["status"] == "staged" or (
                    row["status"] == "keep"
                    and at.astimezone(ny).date() == now.astimezone(ny).date()):
                done.add(key(row))
            elif row["status"] == "deferred" and at.astimezone(ny).date() == now.astimezone(ny).date():
                deferred[row["symbol"]] = max(at, deferred.get(row["symbol"], at))
    pending = [dict(row) for row in plan["options"]
               if key(row) not in done and row["expiry"] >= now.date().isoformat()]
    return sorted(pending, key=lambda row: deferred.get(row["symbol"], issued))


def summary(*, state_dir: Path | None, next_run: Path,
            accepted_inputs: Iterable[Any], now: datetime,
            recommendation_path: Path | None = None) -> dict[str, Any] | None:
    """Local private report first; a fallback uses only cached public terms."""
    now = aware(now)
    if now is None:
        return None
    cached = cached_duty(next_run)
    if state_dir is not None:
        path = recommendation_path or (
            local_state_dir(Path.home() / ".local/share/sovereign-private")
            / "reports" / PLAN_NAME)
        plan = read_plan(path)
    else:
        plan = cached["recommendation"] if cached else None
    if plan is None or not aware(plan["generated_at"]) <= now < aware(plan["valid_until"]):
        return None
    inputs = list(accepted_inputs)
    completed = (cached["completed"] if cached
                 and cached["recommendation"] == plan else [])
    issued = aware(plan["generated_at"])
    for data in inputs:
        if not isinstance(data, Mapping):
            continue
        at = aware(effective_as_of(data))
        if at is not None and issued <= at <= now:
            completed.extend({k: row[k] for k in TERM_FIELDS}
                             for row in candidate_outcomes(data)
                             if row["status"] == "staged")
    done = {key(row) for row in completed}
    completed = [dict(row) for row in plan["options"] if key(row) in done]
    return {"recommendation": plan, "completed": completed,
            "options": [row for row in pending_options(plan, inputs, now)
                        if key(row) not in done],
            "source": "Mac" if state_dir is not None else "cached Mac"}


def duty(value: Any, *, now: datetime, in_session: bool,
         outcomes: Iterable[Mapping[str, Any]] = ()) -> dict[str, Any] | None:
    if not isinstance(value, Mapping) or set(value) != {
            "recommendation", "options", "completed", "source"}:
        return None
    plan, rows = value["recommendation"], value["options"]
    completed_rows = value["completed"]
    if (not valid_plan(plan) or not isinstance(rows, list)
            or not all(valid_term(row) for row in rows)
            or not isinstance(completed_rows, list)
            or not all(valid_term(row) for row in completed_rows)
            or not aware(plan["generated_at"]) <= now < aware(plan["valid_until"])
            or value["source"] not in ("Mac", "cached Mac")):
        return None
    allowed = {key(row) for row in plan["options"]}
    outcomes = list(outcomes)
    completed = {key(row) for row in completed_rows}
    completed.update(key(row) for row in outcomes
                     if valid_outcome(row) and row["status"] == "staged")
    reviewed = completed | {key(row) for row in outcomes
                 if valid_outcome(row) and row["status"] in ("staged", "keep")}
    pending = [row for row in rows if key(row) in allowed and key(row) not in reviewed]
    deferred = {row["symbol"]: index for index, row in enumerate(outcomes)
                if valid_outcome(row) and row["status"] == "deferred"}
    pending.sort(key=lambda row: deferred.get(row["symbol"], -1))
    names = list(dict.fromkeys(row["symbol"] for row in pending))
    return {
        "id": DUTY_ID, "status": "due_now" if in_session and pending else
        "upcoming" if pending else "done",
        "label": "Re-price the Mac's stressed-exposure put closes",
        "reason_class": REASON, "source": value["source"],
        "recommendation": dict(plan), "options": pending,
        "completed": [dict(row) for row in plan["options"] if key(row) in completed],
        "next_name": names[0] if names else None,
    }
