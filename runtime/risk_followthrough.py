"""Word-only links from private risk recommendations to real IBKR outcomes."""
from __future__ import annotations

from .profile_paths import local_state_dir

import hashlib
import json
import math
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Sequence

from .stress_close import aware

PLAN_NAME = "risk-followthrough.json"
DUTY_ID = "risk_followthrough"
SCOPES = frozenset({"shortfall", "concentration", "coverage", "collateral", "stress"})
STATUSES = frozenset({"open", "staged", "hold", "accepted", "rejected", "withdrawn"})
UNASSESSED_STATES = frozenset({s + "_unassessed" for s in ("staged", "accepted", "rejected", "withdrawn")})
FIELDS = frozenset({"id", "scope", "symbol", "currency", "target_ref", "status"})
IDENTIFIER = re.compile(r"^risk-[a-p]{16}$")
_LINK = re.compile(r"\brisk-link (risk-[a-p]{16})\b")
_HEX_WORDS = str.maketrans("0123456789abcdef", "abcdefghijklmnop")
STATUS_CODES = {
    "open": "o", "staged": "s", "hold": "h", "accepted": "a",
    "rejected": "r", "withdrawn": "w", "staged_unassessed": "su",
    "accepted_unassessed": "au", "rejected_unassessed": "ru",
    "withdrawn_unassessed": "wu",
}


def reference(value: str) -> str:
    return "risk-" + hashlib.sha256(value.encode()).hexdigest()[:16].translate(_HEX_WORDS)


def contract_ref(conid: Any) -> str:
    return reference("contract:" + str(conid).split("@")[0])


def links(text: Any) -> set[str]:
    return set(_LINK.findall(text)) if isinstance(text, str) else set()


def valid_row(row: Any) -> bool:
    return (isinstance(row, Mapping) and set(row) == FIELDS
            and isinstance(row["id"], str) and IDENTIFIER.fullmatch(row["id"])
            and row["scope"] in SCOPES and row["status"] in STATUSES | UNASSESSED_STATES
            and isinstance(row["currency"], str)
            and re.fullmatch(r"[A-Z]{3}", row["currency"]) is not None
            and isinstance(row["symbol"], str)
            and re.fullmatch(r"[A-Z][A-Z. -]*|book", row["symbol"]) is not None
            and isinstance(row["target_ref"], str)
            and (row["target_ref"] == "book"
                 or IDENTIFIER.fullmatch(row["target_ref"]) is not None))


def public_rows(plan: Mapping[str, Any]) -> list[dict[str, str]]:
    """An allowlist, not redaction of private values or recommendation prose."""
    out = []
    for row in plan.get("recommendations", []):
        clean = {key: row.get(key) for key in FIELDS}
        if clean["status"] == "hold" and not numeric_hold(row.get("hold_proof")):
            clean["status"] = "open"
        if ((row.get("instruction_link") or {}).get("pricing_verified") is False
                and clean["status"] in ("staged", "accepted", "rejected", "withdrawn")):
            clean["status"] += "_unassessed"
        if not valid_row(clean):
            raise ValueError("risk_followthrough_invalid_projection")
        out.append(clean)
    if len({row["id"] for row in out}) != len(out):
        raise ValueError("risk_followthrough_duplicate_link")
    return out


def compact(rows: Sequence[Mapping[str, str]]) -> list[str]:
    """Group repeated words, never truncate a recommendation."""
    groups: dict[tuple[str, ...], list[str]] = {}
    for row in rows:
        head = (row["scope"], row["symbol"], row["currency"], STATUS_CODES[row["status"]])
        link = row["id"].removeprefix("risk-") + (
            ":" + row["target_ref"].removeprefix("risk-")
            if row["target_ref"] != "book" else "")
        groups.setdefault(head, []).append(link)
    return ["|".join([*head, ",".join(refs)]) for head, refs in groups.items()]


def expanded(value: Any) -> list[dict[str, str]]:
    if not isinstance(value, list):
        return []
    if all(valid_row(row) for row in value):
        return list(value)
    rows = []
    for line in value:
        if not isinstance(line, str) or len(parts := line.split("|")) != 5:
            return []
        scope, symbol, currency, status, refs = parts
        status = next((word for word, code in STATUS_CODES.items() if code == status), status)
        for ref in refs.split(","):
            identifier, _, target = ref.partition(":")
            if not identifier.startswith("risk-"):
                identifier = "risk-" + identifier
            if target and target != "book" and not target.startswith("risk-"):
                target = "risk-" + target
            row = dict(id=identifier, scope=scope, symbol=symbol, currency=currency,
                       status=status, target_ref=target or "book")
            if not valid_row(row):
                return []
            rows.append(row)
    return rows if len({r["id"] for r in rows}) == len(rows) else []


def read_plan(path: Path) -> dict[str, Any] | None:
    try:
        plan = json.loads(path.read_text())
        if (plan.get("version") != 1 or aware(plan.get("generated_at")) is None
                or not isinstance(plan.get("recommendations"), list)):
            return None
        public_rows(plan)
        return plan
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def numeric_hold(proof: Any) -> bool:
    """Require a positive computed gap and complete joint-risk/funding inputs.

    Missing prices are unknown, not infeasible. An unavailable alternative
    must have a feasibility reason, not merely "no quote".
    """
    if not isinstance(proof, Mapping) or proof.get("unknowns") != []:
        return False
    values = proof.get("values")
    if not isinstance(values, Mapping) or set(values) != {"keep", "close", "roll", "coverage"}:
        return False
    finite = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
    keep = values["keep"]
    if not finite(keep):
        return False
    reasons = proof.get("infeasible", {})
    for key in ("close", "roll", "coverage"):
        value = values[key]
        if value is None:
            if not isinstance(reasons.get(key), str) or not reasons[key].strip():
                return False
        elif not finite(value) or keep <= value:
            return False
    concentration = proof.get("concentration")
    funding = proof.get("currency_funding")
    funded = (isinstance(funding, list) and bool(funding)
              and all(isinstance(r, Mapping) and finite(r.get("need"))
                      and finite(r.get("available")) and finite(r.get("gap"))
                      for r in funding))
    funded = funded and (all(r["gap"] <= 0 for r in funding)
                         or finite(proof.get("margin_buffer")) and proof["margin_buffer"] >= 0
                         and aware(proof.get("margin_as_of")) is not None)
    return (isinstance(concentration, list) and bool(concentration)
            and all(isinstance(r, Mapping) and finite(r.get("exposure"))
                    and finite(r.get("share")) and finite(r.get("stress_loss"))
                    for r in concentration)
            and finite(proof.get("concurrent_assignment"))
            and funded
            and isinstance(proof.get("source"), str) and bool(proof["source"]))


def pricing_time(data: Mapping[str, Any]) -> datetime | None:
    times = [aware(data.get("as_of"))]
    for operation in data.get("order_instruction_activity", []):
        times.append(aware(operation.get("at") or operation.get("observed_at")))
        for saved in (operation.get("result") or {}).get("instructions", []):
            times.append(aware(saved.get("creation_time") or
                               (saved.get("metadata") or {}).get("creation_time")))
    return max((t for t in times if t is not None), default=None)


def current_account(data: Mapping[str, Any]) -> bool:
    at = pricing_time(data)
    producers = set()
    for wrapper in data.get("evidence_calls", []):
        call = wrapper.get("call") or {}
        observed = aware((call.get("provenance") or {}).get("observed_at"))
        if (at is not None and observed is not None
                and 0 <= (at - observed).total_seconds() <= 900):
            producers.add(wrapper.get("producer"))
    return {"portfolio", "account_orders", "saved_instructions"} <= producers


def live_quotes(data: Mapping[str, Any], conids: set[str]) -> bool:
    from .option_payoff import _mappings, _call_parts, _result, parse_snapshot
    at = pricing_time(data)
    latest = {}
    for call in _mappings(data.get("research")):
        method, args = _call_parts(call)
        if not method.endswith("get_price_snapshot"):
            continue
        quote_id = str(args.get("contract_id") or args.get("conid") or "").split("@")[0]
        observed = aware(call.get("observed_at") or (call.get("provenance") or {}).get("observed_at"))
        if quote_id not in conids or observed is None:
            continue
        if quote_id not in latest or observed >= latest[quote_id][0]:
            latest[quote_id] = (observed, parse_snapshot(_result(call)))
    return bool(conids) and all(
        conid in latest and at is not None
        and 0 <= (at - latest[conid][0]).total_seconds() <= 900
        and (quote := latest[conid][1]) is not None
        and quote.status in ("REALTIME", "LIVE")
        and quote.bid is not None and quote.ask is not None and 0 < quote.bid <= quote.ask
        for conid in conids)


def draft_ids(data: Mapping[str, Any]) -> list[str]:
    """Only this instruction's exact contract in a later saved listing."""
    from .work_order import verified_creates
    instruction = (data.get("decision") or {}).get("instruction") or {}
    contract = str(instruction.get("contract_id_ex") or instruction.get("conid") or "")
    expected = "SELL" if instruction.get("action") in ("SELL", "SELL_TO_OPEN") else "BUY"
    ids = {hit["instruction_id"] for hit in verified_creates(data.get("order_instruction_activity"))}
    matched = []
    created = set()
    for operation in data.get("order_instruction_activity", []):
        if str(operation.get("operation", "")).lower() == "create":
            created.add(str(operation.get("instruction_id") or
                            (operation.get("result") or {}).get("id")))
        if str(operation.get("operation", "")).lower() != "get":
            continue
        for saved in (operation.get("result") or {}).get("instructions", []):
            iid = str(saved.get("id"))
            saved_contract = str(saved.get("contract_id_ex") or saved.get("conid") or "")
            equal = (saved_contract == contract if contract.startswith("0;;;")
                     else saved_contract.split("@")[0] == contract.split("@")[0])
            if (iid in ids & created and equal
                    and str(saved.get("side") or "").upper() == expected):
                matched.append(iid)
    return list(dict.fromkeys(matched))


def verified_action(row: Mapping[str, Any], data: Mapping[str, Any]) -> bool:
    """Verify the linked broker draft, its target and this run's live reads."""
    decision = data.get("decision") or {}
    instruction = decision.get("instruction") or {}
    if row["id"] not in links(decision.get("rationale")):
        return False
    action = instruction.get("action")
    if action not in ("BUY_TO_CLOSE", "ROLL", "SELL", "BUY", "SELL_TO_OPEN"):
        return False
    conid = str(instruction.get("contract_id_ex") or instruction.get("conid") or "").split("@")[0]
    roll_legs = None
    if action == "ROLL":
        from .option_payoff import _roll_legs
        roll_legs = _roll_legs(instruction)
        if not roll_legs:
            return False
    target = row.get("conid")
    if target:
        if action == "ROLL":
            if roll_legs[0][1] != str(target):
                return False
        elif str(target) != conid:
            return False
        if row["scope"] in ("shortfall", "stress") and action not in ("ROLL", "BUY_TO_CLOSE"):
            return False
    if not target and row["scope"] in ("coverage", "stress"):
        allowed = {str(c) for c in row.get("allowed_conids", [])}
        if action == "ROLL":
            if roll_legs[0][1] not in allowed:
                return False
        elif action == "BUY_TO_CLOSE" and conid in allowed:
            pass
        elif (row["scope"] != "coverage" or action != "SELL"
              or conid not in row.get("funding_conids", [])):
            return False
    if not target and row["scope"] == "collateral":
        from .option_payoff import _mappings, _call_parts, _result
        eligible = conid in row.get("bill_conids", [])
        for call in _mappings(data.get("research")):
            method, _ = _call_parts(call)
            result = _result(call)
            if not method.endswith("search_contracts") or not isinstance(result, Mapping):
                continue
            for instrument in result.get("results", []):
                security = {s.get("security_type") for s in instrument.get("sections", [])}
                description = str(instrument.get("description") or "")
                if (str(instrument.get("underlying_contract_id") or
                        instrument.get("contract_id") or "").split("@")[0] == conid
                        and security & {"BILL", "BOND"}
                        and re.search(r"\b(?:treasury bill|government bill|bubill)\b",
                                      description, re.I)
                        and (instrument.get("currency") == row["currency"]
                             or re.search(rf"\b{re.escape(row['currency'])}\b", description))):
                    eligible = True
        # A put close is coverage, never evidence of choosing collateral.
        if action != "BUY" or not eligible:
            return False
    if not target and row["scope"] == "concentration":
        if instruction.get("symbol") != row["symbol"] or action not in ("SELL", "SELL_TO_OPEN"):
            return False
    if not draft_ids(data):
        return False
    if action == "ROLL":
        quote_ids = {leg_conid for _, leg_conid in roll_legs}
    else:
        quote_ids = {conid}
    return live_quotes(data, quote_ids) and current_account(data)


def _operator_tool(module: str) -> bool:
    """Whether the operator's Mac tooling is installed. Only its absence
    is tolerated; a broken install still raises."""
    import importlib.util

    try:
        return importlib.util.find_spec(module) is not None
    except ModuleNotFoundError:
        return False


def resolve(plan: Mapping[str, Any], candidates: Sequence[Any],
            ledger: Sequence[Mapping[str, Any]], *, now: datetime,
            records: Sequence[Any] = ()) -> dict[str, Any]:
    """Read-only projection. A draft is not a fill or reduced exposure."""
    from .decision_ledger import ibkr_rows

    result = {**plan, "recommendations": [dict(row) for row in plan["recommendations"]]}
    issued = aware(plan["generated_at"])
    live_hold = None
    if _operator_tool("ops.risk_followthrough"):
        from ops.risk_followthrough import live_hold
    for row in result["recommendations"]:
        for data in candidates if live_hold is not None else ():
            at = aware(data.get("as_of")) if isinstance(data, Mapping) else None
            if at is not None and issued <= at <= now and row["id"] in links(
                    (data.get("decision") or {}).get("rationale")):
                proof = live_hold(row, data, records=records)
                if proof is not None:
                    row["hold_proof"] = proof
        row["status"] = "hold" if numeric_hold(row.get("hold_proof")) else "open"
        row.pop("instruction_link", None)
        for data in candidates:
            at = aware(data.get("as_of")) if isinstance(data, Mapping) else None
            if (at is None or not issued <= at <= now
                    or row["id"] not in links((data.get("decision") or {}).get("rationale"))
                    or not draft_ids(data)):
                continue
            instruction = (data.get("decision") or {}).get("instruction") or {}
            if instruction.get("action") not in ("BUY_TO_CLOSE", "ROLL", "SELL", "BUY", "SELL_TO_OPEN"):
                continue
            if row["target_ref"] != "book":
                from .option_payoff import _roll_legs
                legs = _roll_legs(instruction) if instruction.get("action") == "ROLL" else None
                conid = legs[0][1] if legs else (
                    instruction.get("contract_id_ex") or instruction.get("conid"))
                if contract_ref(conid) != row["target_ref"]:
                    continue
            ids = draft_ids(data)
            row["status"] = "staged"
            row["instruction_link"] = {
                "cycle_id": data["cycle_id"],
                "instruction_ids": ids,
                "at": at.isoformat(),
                "action": data["decision"]["instruction"]["action"],
                "contract": data["decision"]["instruction"].get("contract_description"),
                "rationale": data["decision"].get("rationale"),
                "pricing_verified": verified_action(row, data),
            }
            for outcome in ibkr_rows(ledger):
                freeze = outcome.get("frozen") or {}
                if (outcome.get("staging_cycle_id") != data["cycle_id"]
                        or not set(ids) & set(outcome.get("instruction_ids") or [])):
                    continue
                verdict_at = aware(outcome.get("verdict_at"))
                frozen_at = aware(freeze.get("at"))
                if verdict_at is None or not at <= verdict_at <= now:
                    continue
                verdict = outcome.get("verdict")
                row["status"] = ("accepted" if verdict in ("filled", "transmitted")
                                 else "rejected" if verdict == "rejected"
                                 else "withdrawn" if verdict == "withdrawn_by_host"
                                 else "staged")
                row["instruction_link"].update(verdict=verdict, verdict_at=verdict_at.isoformat())
                row["instruction_link"]["card_id"] = outcome.get("card_id")
                row["instruction_link"]["assessment"] = (
                    "frozen_before_verdict" if frozen_at is not None
                    and at <= frozen_at < verdict_at
                    and row["id"] in links(freeze.get("recommendation"))
                    else "unassessed")
    return result


def staging_candidates(next_run: Path, identifiers: set[str]) -> list[Mapping[str, Any]]:
    out = []
    staging = next_run.parent.parent / "host_staging"
    for folder in (staging, staging / "rejected"):
        for path in folder.glob("cycle-*.json"):
            if path.name.endswith(".build.json"):
                continue
            try:
                data = json.loads(path.read_text())
                if identifiers & links((data.get("decision") or {}).get("rationale")):
                    out.append(data)
            except (OSError, ValueError, AttributeError):
                continue
    return out


def summary(*, state_dir: Path | None, next_run: Path,
            candidates: Sequence[Any], records: Sequence[Any], now: datetime,
            private_root: Path | None = None) -> list[dict[str, str]]:
    if state_dir is None:
        try:
            cached = json.loads(next_run.read_text())
            duties = cached.get("duties", [])
            work = next((d for d in duties if d.get("id") == DUTY_ID), {})
            refs = work.get("recommendations")
            if refs is None and work:
                feedback = json.loads((next_run.parent / "FEEDBACK.json").read_text())
                from .host_payload_refs import expand
                feedback = expand(feedback)
                refs = (feedback.get("next_run_guide") or {}).get("risk_recommendations", [])
            rows = expanded(refs)
            issued = aware(cached.get("generated_at"))
            candidates = [*candidates, *staging_candidates(next_run, {r["id"] for r in rows})]
            for row in rows:
                if row["status"].removesuffix("_unassessed") in ("accepted", "rejected", "staged"):
                    continue
                for data in candidates:
                    at = aware(data.get("as_of"))
                    if at is None or at > now or issued is not None and at < issued:
                        continue
                    decision = data.get("decision") or {}
                    if row["id"] not in links(decision.get("rationale")) or not draft_ids(data):
                        continue
                    instruction = decision.get("instruction") or {}
                    if row["target_ref"] != "book":
                        from .option_payoff import _roll_legs
                        legs = _roll_legs(instruction) if instruction.get("action") == "ROLL" else None
                        conid = legs[0][1] if legs else (
                            instruction.get("contract_id_ex") or instruction.get("conid"))
                        if contract_ref(conid) != row["target_ref"]:
                            continue
                    row["status"] = "staged"
            return [{**r, "status": "open" if r["status"] == "hold" else r["status"]}
                    for r in rows] if isinstance(rows, list) and all(valid_row(r) for r in rows) else []
        except (OSError, ValueError, AttributeError):
            return []
    root = private_root or local_state_dir(Path.home() / ".local/share/sovereign-private")
    plan = read_plan(root / "reports" / PLAN_NAME)
    if not _operator_tool("ops.risk_followthrough"):
        return []  # shared core: the follow-through needs the Mac's book
    from ops.risk_followthrough import from_private_book, refresh
    if plan is None:
        plan = from_private_book(root, records, now=now, profile_root=next_run.parent.parent)
    if plan is None:
        return []
    # A refused intake can still have saved a real broker draft. Keep it
    # queued for reconciliation, not for another create after its deletion.
    candidates = list(candidates)
    identifiers = {row["id"] for row in plan["recommendations"]}
    candidates.extend(staging_candidates(next_run, identifiers))
    return public_rows(refresh(root, plan, candidates=candidates, records=records,
                               now=now, profile_root=next_run.parent.parent))


def duty(rows: Any, *, in_session: bool) -> dict[str, Any] | None:
    if not isinstance(rows, list) or not rows or not all(valid_row(r) for r in rows):
        return None
    pending = [row for row in rows if row["status"] in ("open", "withdrawn")
               or row["status"] in UNASSESSED_STATES]
    return {"id": DUTY_ID, "status": "due_now" if pending and in_session else
            "upcoming" if pending else "done",
            "label": "Follow through on linked book risk recommendations",
            "recommendations": rows, "next_name": pending[0]["symbol"] if pending else "book"}
