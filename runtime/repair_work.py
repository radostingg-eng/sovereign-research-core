"""Read-only repair continuation. Research choices and report judgments stay with the host."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from .book_events import canonical_underlying

REPAIR_GUIDE = (
    "A repair is not another research pass. Follow NEXT_RUN.repair for the "
    "same name: repair <cycle_id>, not a new thesis investigation. Read "
    "FEEDBACK.repair[cycle_id] for the full repair detail. Read its "
    "source only when retained; it is unaccepted evidence, not an accepted "
    "candidate. Never recover an erased privacy source from git history. "
    "Reuse public source checks and research with their original dates; "
    "rebuild with host_tools/repair.js and the strict-core helpers, changing "
    "only listed defects plus this run's identity and stale/failed reads. "
    "A thesis-only repair may use the current focused template while "
    "retaining its research and outcome; never mark an unperformed "
    "full-review dependency completed. "
    "Freshness uses quote_policy and schedule_contract, never restamp a read. "
    "Account evidence older than source_max_age_minutes must be refreshed; "
    "quotes used for an action must meet the existing quote policy through "
    "the quoteCheck callback (no checker means re-read the quote); staged "
    "option legs still require this run's DQ4 reads. A "
    "dated filing is not a new observation: reopen it only for a material "
    "new fact, newer filing or unresolved check. Keep one read retry: "
    "wait thirty seconds then retry that failed read once. No attestation "
    "from unsurfaced positions/balances. If no candidate was possible, "
    "reuse its public checkpoint or prior report; retry only failed/stale "
    "reads, not all research. Unknown failed reads stay unknown. Before "
    "a no-candidate reply, load host_tools/repair.js; send "
    "JSON.stringify(makeResearchCheckpoint(...)) via stageWrite to "
    "reports/research/checkpoints/<cycle_id>.md, never Markdown. "
    "Do not write a checkpoint after any safety-denied write. "
    "Never use a checkpoint to relay blocked content or retry a blocked write. "
    "For a repair or same-name repeat, report only '<symbol>: repair of "
    "<cycle_id>, fixed <codes>; research unchanged since <time>' and actual "
    "changed facts. Fixed means checked locally; admitted only after intake "
    "proves it. Full report only when the thesis or recommendation changed; "
    "a new run ID, refusal, missing attestation or source re-read is not "
    "such a change. Do not write another full daily report for unchanged work."
)
_ID = re.compile(r"^cycle-\d{8}T\d{6}Z-[A-Za-z0-9._-]+$")
_SYMBOL = re.compile(r"^[A-Z][A-Z0-9.:-]{0,15}$")


def _time(value: Any) -> datetime | None:
    try:
        at = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return at.astimezone(timezone.utc) if at.tzinfo else None
    except (ValueError, TypeError, AttributeError):
        return None


def _load(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def checkpoint_valid(data: Mapping[str, Any]) -> bool:
    from .privacy_boundary import account_marks, scan_text
    from .tool_artifacts import _credential_paths

    fields = {"schema_version", "cycle_id", "symbol", "research_as_of", "findings", "failed_reads"}
    if set(data) != fields or data.get("schema_version") != 1:
        return False
    if not _ID.fullmatch(str(data.get("cycle_id", ""))) or not _SYMBOL.fullmatch(str(data.get("symbol", ""))):
        return False
    if _time(data.get("research_as_of")) is None or not isinstance(data.get("findings"), list):
        return False
    if len(data["findings"]) > 6:
        return False
    if not isinstance(data.get("failed_reads"), list) or any(
        read not in {"portfolio", "balances", "account_orders", "account_trades", "saved_instructions", "market_sessions"}
        for read in data["failed_reads"]
    ):
        return False
    for row in data["findings"]:
        if not isinstance(row, dict) or set(row) != {"statement", "source", "observed_at"}:
            return False
        if not isinstance(row["statement"], str) or not row["statement"].strip() or len(row["statement"]) > 600:
            return False
        if not isinstance(row["source"], str) or not row["source"].startswith("https://") or _time(row["observed_at"]) is None:
            return False
    text = json.dumps(data)
    return not (_credential_paths(data) or account_marks(text) or scan_text(text))


def _name(data: Mapping[str, Any], cycle: str) -> str | None:
    for field in ("thesis_update", "thesis_decision"):
        row = data.get(field)
        name = row.get("symbol") if isinstance(row, Mapping) else None
        if isinstance(name, str) and _SYMBOL.fullmatch(name):
            return name
    match = re.search(r"Z-([a-z]+?)(?:q[1-4]|pre|thesis|refresh|review|recheck)\d*", cycle, re.I)
    return match[1].upper() if match else None


def _research_as_of(data: Mapping[str, Any]) -> str | None:
    stamps = []
    for row in data.get("research") or []:
        calls = row.get("tool_calls") if isinstance(row, Mapping) else None
        for call in calls if isinstance(calls, list) else []:
            if not isinstance(call, Mapping):
                continue
            provenance = call.get("provenance")
            observed = _time((provenance or {}).get("observed_at")
                             if isinstance(provenance, Mapping)
                             else call.get("observed_at"))
            if observed:
                stamps.append(observed)
    return max(stamps).isoformat() if stamps else None


def repair_plans(root: Path, *, records: Sequence[Mapping[str, Any]] = (),
                 now: datetime | None = None) -> list[dict[str, Any]]:
    """Newest unresolved failed run per name, no candidate prose or account values."""
    at = now or datetime.now(timezone.utc)
    cutoff = at - timedelta(days=2)
    conclusions: dict[str, datetime] = {}
    for record in records:
        if record.get("record_type") not in {"thesis_version", "thesis_decision"}:
            continue
        payload = record.get("payload") or {}
        stamp = _time(payload.get("written_at") or payload.get("decided_at") or record.get("created_at"))
        symbol = payload.get("symbol")
        if stamp and stamp <= at and isinstance(symbol, str):
            # #936: one spelling, so a QJZ B thesis concludes a QJZ.B repair.
            symbol = canonical_underlying(symbol) or symbol
            conclusions[symbol] = max(stamp, conclusions.get(symbol, stamp))
    failures = []
    ledger = root / "host_staging/rejected/REJECTIONS.jsonl"
    if ledger.exists():
        for line in ledger.read_text().splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            stamp = _time(row.get("refused_at"))
            if stamp and cutoff <= stamp <= at:
                codes = [str(code) for code in row.get("codes") or []]
                if codes and all(code.startswith("decision_card_invalid") for code in codes):
                    # A refused card (#914) is not a candidate; the run's
                    # own candidate or note decides any repair.
                    continue
                if codes and all(code.startswith("run_note_invalid") for code in codes):
                    # A refused note, not a candidate: the run produced none.
                    row = {**row, "codes": ["no_candidate"]}
                failures.append((stamp, row))
    for path in (root / "host_staging/run_notes").glob("cycle-*.json"):
        from .run_notes import read_note

        note = read_note(path) or {}
        stamp = _time(note.get("started_at"))
        if stamp and cutoff <= stamp <= at:
            cycle = note.get("cycle_id")
            if cycle and ((root / "host_staging" / f"{cycle}.semantic.json").exists()
                          or any((root / "host_staging/accepted_sources").glob(f"{cycle}.semantic-*.json"))):
                continue
            failures.append((stamp, {**note, "codes": ["no_candidate"]}))
    plans = {}
    # No-candidate runs per name since its last conclusion (#903): a repair
    # of a run that produced nothing is offered once. The repair attempt's
    # own note would otherwise become the next repair of the same name,
    # every hour, until the name concludes or the window ends.
    attempts: dict[str, int] = {}
    finalized = {str((r.get("payload") or {}).get("cycle_id"))
                 for r in records if r.get("record_type") == "cycle_finalization"}
    for stamp, failure in sorted(failures, key=lambda row: row[0]):
        cycle = str(failure.get("cycle_id") or "")
        if not _ID.fullmatch(cycle) or cycle in finalized:
            continue
        archive = failure.get("archive")
        source = None
        data = {}
        if isinstance(archive, str) and Path(archive).name == archive and not failure.get("erased"):
            path = root / "host_staging/rejected" / archive
            blob = path.read_bytes() if path.is_file() else b""
            if blob and hashlib.sha256(blob).hexdigest() == failure.get("sha256"):
                data = _load(path)
                source = f"host_staging/rejected/{archive}"
        # A report suffix keeps the checkpoint inside the existing report
        # privacy scan; it is JSON text, not a new unscanned artifact kind.
        checkpoint = root / "reports/research/checkpoints" / f"{cycle}.md"
        saved = _load(checkpoint)
        valid_checkpoint = checkpoint_valid(saved)
        name = saved.get("symbol") if valid_checkpoint else _name(data, cycle)
        name = (canonical_underlying(name) or name) if isinstance(name, str) else name
        started = _time((data.get("schedule_context") or {}).get("started_at")) or stamp
        if not name or conclusions.get(name, cutoff) >= started:
            continue
        plans.pop(name, None)
        if failure.get("codes") == ["no_candidate"]:
            attempts[name] = attempts.get(name, 0) + 1
            if not valid_checkpoint:
                continue    # no source and no checkpoint: nothing to repair
        else:
            attempts.pop(name, None)
        plans[name] = {
            "symbol": name, "label": f"repair {cycle}", "cycle_id": cycle,
            "source": source, "corrects_candidate_id": failure.get("candidate_id"),
            "codes": sorted(set(str(code).removeprefix(
                "semantic_candidate_invalid:").split("|", 1)[0].split(":", 1)[0]
                for code in failure.get("codes") or [])),
            "research_as_of": saved.get("research_as_of") if valid_checkpoint else _research_as_of(data),
            "checkpoint": f"reports/research/checkpoints/{cycle}.md" if valid_checkpoint else None,
            "failed_reads": saved.get("failed_reads") if valid_checkpoint else None,
            "erased": bool(failure.get("erased")),
        }
    plans = {name: plan for name, plan in plans.items()
             if not (plan["codes"] == ["no_candidate"] and attempts.get(name, 0) > 1)}
    return list(plans.values())[-3:]


def attach_repairs(order: dict[str, Any], plans: Sequence[Mapping[str, Any]]) -> None:
    """Annotate that name's existing duty, without taking priority from rolls."""
    if not plans:
        return
    order["repair"] = list(plans)
    for duty in order.get("duties") or []:
        if not isinstance(duty, dict):
            continue
        for plan in plans:
            if duty.get("symbol") == plan["symbol"] or re.search(
                rf"\b{re.escape(plan['symbol'])}\b", str(duty.get("label") or "")):
                duty["label"] = plan["label"] + "; " + str(duty.get("label") or "")
                break
