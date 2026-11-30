"""Decision cards: the host's decision, written before it acts (#914).

From 2026-11-16 the host's decisions kept vanishing with the one large
candidate that carries them: a run finished its research and stopped before
the full preflight and staging (gldthesis1), or was refused on one field
after deleting a saved IBKR instruction (qzjrollreview1). Saved
instructions were created and deleted with no admitted record, so DQ7 and
DQ17 could not see who decided what.

So each real decision is first one small file,
``host_staging/cards/<card_id>.json`` (``card_id`` is the cycle id plus
``.c<n>``), written with one create_file and read back BEFORE any IBKR
instruction is created or deleted and before the candidate. FEEDBACK
``decision_card`` (``FEEDBACK_SECTION``) gives the shape.

A card is not a candidate: it changes no candidate's admission. The staged
intake checks every file under cards/ with ``card_problems``; an invalid
file is refused and erased, never archived (like a run note, it may hold
account detail). The executor pass freezes every valid card it has not
seen as one ``decision_card`` journal record (``freeze_cards``), write-once:
different bytes under a frozen card id are a conflict, never a rewrite. The
record keeps the host's ``written_at``, the git commit time of the file
(``committed_at``, the evidence that the card existed before a later IBKR
action) and when the Mac froze it. It is host intent, not the DQ17 freeze
of an admitted staging run (runtime/decision_ledger.py).

Privacy: numbers appear only in typed fields (instruction terms, the
contract's strike, the quote's bid and ask, dates and ids); ``rationale``
and ``mac_verdict`` follow the run-note word rules (no digit, no number
word, no ownership, position or account wording).
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from .book_events import canonical_underlying
from .run_notes import CYCLE_ID, DIGIT, ISO_TIME, NUMBER_WORD, _account_key, _decode
from .timestamps import parse_iso_timestamp

DIRECTORY = "cards"
CODE = "decision_card_invalid"
RECORD_TYPE = "decision_card"
RECORD_PREFIX = "decision-card"
AGENT = "sovereign-executor"
MAX_BYTES = 4096
RATIONALE_MAX_CHARS = 600
VERDICT_MAX_CHARS = 160
CARD_ID = re.compile(CYCLE_ID.pattern + r"\.c[1-8]")
KEYS = ("card_id", "cycle_id", "written_at", "subject", "action", "contract",
        "target", "instruction", "quote", "mac_verdict", "rationale",
        "deadline")
ACTIONS = ("close", "roll", "keep", "let_expire", "sell", "buy",
           "delete_instruction", "no_action")
# An action that puts terms into IBKR, and one that never does.
TRADING_ACTIONS = ("close", "roll", "sell", "buy")
QUIET_ACTIONS = ("keep", "let_expire", "no_action")
QUOTE_STATUSES = ("REALTIME", "DELAYED", "FROZEN", "NONE")
INSTRUCTION_REQUIRED = ("action", "quantity", "order_type", "time_in_force",
                        "contract_id_ex")
INSTRUCTION_OPTIONAL = ("limit_price",)
SIDES = ("BUY", "SELL")
ORDER_TYPES = ("LMT", "LIMIT", "MKT", "MARKET")
TIFS = ("DAY", "GTC")
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
INSTRUCTION_ID = re.compile(r"[1-9]\d{0,11}")
# One contract (``776900613@SMART``) or a rollCheck combo
# (``0;;;<leg>/1,<leg>/-1``), as the saved instructions carry them.
_LEG = r"[1-9]\d{0,11}(?:@[^@\s/,;]{1,16})?"
CONTRACT_ID_EX = re.compile(_LEG)
COMBO_ID_EX = re.compile(
    rf"0;;;{_LEG}/-?[1-9]\d?(?:,{_LEG}/-?[1-9]\d?){{1,3}}")

FEEDBACK_SECTION: dict[str, Any] = {
    "what_this_means": (
        "Each real decision (close, roll, keep, let expire, sell, buy, "
        "delete a saved instruction, or no action on a due item) is first "
        "one small card, so it is recorded even if the run stops or the "
        "candidate is refused. Write it with one create_file and read it "
        "back BEFORE any IBKR instruction create or delete and before the "
        "candidate; no card read back, no IBKR instruction. A card never "
        "changes a candidate's admission; the Mac freezes it once."),
    "path": f"host_staging/{DIRECTORY}/<cycle_id>.c<n>.json, n 1 to 8",
    "shape": {
        "card_id": "<cycle_id>.c<n>, the file name without .json",
        "cycle_id": "<this run's cycle_id>",
        "written_at": "<ISO time with offset>",
        "subject": "<ticker, e.g. XYZ or ABC B>",
        "action": "|".join(ACTIONS),
        "contract": ("null for the stock, else {right: P|C, strike: "
                     "<number>, expiry: <YYYY-MM-DD>}"),
        "target": ("null, or the saved instruction acted on: "
                   "{instruction_id: <id>, creation_time: <ISO from the "
                   "saved-instructions read>}; required for "
                   "delete_instruction"),
        "instruction": ("null, or the terms you will save: {action: BUY|SELL, "
                        "quantity, order_type: LMT|MKT, time_in_force: "
                        "DAY|GTC, limit_price, contract_id_ex: the contract, "
                        "or rollCheck's combo contract_id_ex and limit_price "
                        "for a roll}; only for " + ", ".join(TRADING_ACTIONS)),
        "quote": ("null, or {at: <ISO>, status: "
                  + "|".join(QUOTE_STATUSES) + ", bid, ask}"),
        "mac_verdict": ("<words: the NEXT_RUN or FEEDBACK verdict you rely "
                        "on or disagree with, or none>"),
        "rationale": f"<words, at most {RATIONALE_MAX_CHARS} characters>",
        "deadline": "<YYYY-MM-DD or null>",
    },
    "rules": (
        "JSON.stringify of exactly these twelve keys. Numbers only in "
        "contract, instruction, quote and the ids and dates; rationale and "
        "mac_verdict are words: no digit, no number word, no account "
        "field, account wording or ownership or position statement. One "
        "card per decision and file; never rewrite a card (a new decision "
        "is a new n). Before create_file run host_tools/card_check.js "
        "cardCheck(card): [] leaves only the Mac's ownership and account "
        "wording check. The Mac erases a card that breaks a rule and lists "
        f"it in refused as {CODE}."),
}


def _number(value: Any, *, positive: bool = True) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return value > 0 if positive else value >= 0


def _words_problems(key: str, value: Any, limit: int) -> list[str]:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        return [key]
    problems = []
    if DIGIT.search(value):
        problems.append(f"digits:{key}")
    if NUMBER_WORD.search(value):
        problems.append(f"number_words:{key}")
    from .private_words import private_words

    if private_words(value) is not None:
        problems.append(f"private_words:{key}")
    return problems


def _iso(value: Any) -> bool:
    return (isinstance(value, str) and ISO_TIME.fullmatch(value) is not None
            and parse_iso_timestamp(value) is not None)


def _date(value: Any) -> bool:
    if not isinstance(value, str) or not DATE.fullmatch(value):
        return False
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        return False
    return True


def _contract_problems(value: Any) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, Mapping) or set(value) != {
            "right", "strike", "expiry"}:
        return ["contract"]
    problems = []
    if value["right"] not in ("P", "C"):
        problems.append("contract:right")
    if not _number(value["strike"]):
        problems.append("contract:strike")
    if not _date(value["expiry"]):
        problems.append("contract:expiry")
    return problems


def _target_problems(value: Any) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, Mapping) or set(value) != {
            "instruction_id", "creation_time"}:
        return ["target"]
    problems = []
    if not isinstance(value["instruction_id"], str) or not \
            INSTRUCTION_ID.fullmatch(value["instruction_id"]):
        problems.append("target:instruction_id")
    if not _iso(value["creation_time"]):
        problems.append("target:creation_time")
    return problems


def _instruction_problems(value: Any) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, Mapping) or any(
            key not in value for key in INSTRUCTION_REQUIRED) or any(
            key not in INSTRUCTION_REQUIRED + INSTRUCTION_OPTIONAL
            for key in value):
        return ["instruction"]
    problems = []
    if value["action"] not in SIDES:
        problems.append("instruction:action")
    if not _number(value["quantity"]):
        problems.append("instruction:quantity")
    order_type = value["order_type"]
    if order_type not in ORDER_TYPES:
        problems.append("instruction:order_type")
    if value["time_in_force"] not in TIFS:
        problems.append("instruction:time_in_force")
    contract = value.get("contract_id_ex")
    combo = isinstance(contract, str) and COMBO_ID_EX.fullmatch(contract)
    if not isinstance(contract, str) or not (
            combo or CONTRACT_ID_EX.fullmatch(contract)):
        problems.append("instruction:contract_id_ex")
    limit = value.get("limit_price")
    if order_type in ("LMT", "LIMIT"):
        # A credit roll's combo is a BUY at zero or below (rollCheck).
        if isinstance(limit, bool) or not isinstance(limit, (int, float)) \
                or (limit < 0 and not combo):
            problems.append("instruction:limit_price")
    elif limit is not None:
        problems.append("instruction:limit_price")
    return problems


def _quote_problems(value: Any) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, Mapping) or set(value) != {
            "at", "status", "bid", "ask"}:
        return ["quote"]
    problems = []
    if not _iso(value["at"]):
        problems.append("quote:at")
    if value["status"] not in QUOTE_STATUSES:
        problems.append("quote:status")
    for side in ("bid", "ask"):
        if value[side] is not None and not _number(value[side],
                                                    positive=False):
            problems.append(f"quote:{side}")
    return problems


def card_problems(relative: str, data: bytes) -> list[str]:
    """Why the file at ``relative`` (under cards/) is not a valid card, as
    short words (never a value from the file); ``[]`` when it is."""
    parts = relative.split("/")
    name = parts[-1]
    if len(parts) != 1 or not name.endswith(".json"):
        return ["path"]
    stem = name[:-len(".json")]
    if not CARD_ID.fullmatch(stem):
        return ["name"]
    if len(data) > MAX_BYTES:
        return ["size"]
    try:
        value = _decode(data)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return ["json"]
    if not isinstance(value, Mapping):
        return ["json"]
    problems = [f"account_field:{key}" for key in value
                if key not in KEYS and _account_key(str(key))]
    if set(value) != set(KEYS):
        problems.append("keys")
    if problems:
        return problems
    if value["card_id"] != stem:
        problems.append("card_id")
    if value["cycle_id"] != stem.rsplit(".", 1)[0]:
        problems.append("cycle_id")
    if not _iso(value["written_at"]):
        problems.append("written_at")
    subject = value["subject"]
    if not isinstance(subject, str) or canonical_underlying(subject) != subject:
        problems.append("subject")
    action = value["action"]
    if action not in ACTIONS:
        problems.append("action")
    problems += _contract_problems(value["contract"])
    problems += _target_problems(value["target"])
    problems += _instruction_problems(value["instruction"])
    problems += _quote_problems(value["quote"])
    if value["deadline"] is not None and not _date(value["deadline"]):
        problems.append("deadline")
    problems += _words_problems("mac_verdict", value["mac_verdict"],
                                VERDICT_MAX_CHARS)
    problems += _words_problems("rationale", value["rationale"],
                                RATIONALE_MAX_CHARS)
    from .privacy_boundary import scan_document, violations

    problems += sorted({f"privacy:{hit.category}" for hit in violations(
        scan_document(RECORD_TYPE, value))})
    if action == "delete_instruction" and value["target"] is None:
        problems.append("target_required")
    if value["instruction"] is not None and action not in TRADING_ACTIONS:
        problems.append("instruction_not_allowed")
    return problems


def _committed_at(profile_root: Path, path: Path) -> str | None:
    """When the card first reached the repository (git), else None."""
    try:
        result = subprocess.run(
            ["git", "-C", str(profile_root), "log", "--diff-filter=A",
             "--format=%cI", "-1", "--",
             path.relative_to(profile_root).as_posix()],
            capture_output=True, text=True, timeout=20, check=False)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    stamp = result.stdout.strip()
    return stamp if result.returncode == 0 and _iso(stamp) else None


def freeze_cards(profile_root: Path, journal: Any, *,
                 now: datetime | None = None) -> dict[str, Any]:
    """Freeze every valid, unfrozen card under host_staging/cards/ as one
    write-once ``decision_card`` record. The bytes are checked again here:
    the staged intake runs as its own process. Different bytes under a
    frozen card id are a conflict, never a rewrite."""
    folder = Path(profile_root) / "host_staging" / DIRECTORY
    result: dict[str, Any] = {"appended": 0, "conflicts": [], "invalid": 0}
    if not folder.is_dir():
        return result
    frozen = {
        str(record.get("record_id")): (record.get("payload") or {}).get(
            "sha256")
        for record in journal.read()
        if isinstance(record, Mapping)
        and record.get("record_type") == RECORD_TYPE}
    observed = (now or datetime.now(timezone.utc)).isoformat()
    for path in sorted(folder.glob("*.json")):
        data = path.read_bytes()
        if card_problems(path.name, data):
            result["invalid"] += 1
            continue
        card_id = path.name[:-len(".json")]
        record_id = f"{RECORD_PREFIX}:{card_id}"
        digest = hashlib.sha256(data).hexdigest()
        if record_id in frozen:
            if frozen[record_id] != digest:
                result["conflicts"].append(card_id)
            continue
        card = json.loads(data.decode("utf-8"))
        journal.append_idempotent(
            record_id=record_id, record_type=RECORD_TYPE, agent=AGENT,
            caused_by=[], payload={
                "card": card, "sha256": digest,
                "committed_at": _committed_at(Path(profile_root), path),
                "frozen_at": observed})
        frozen[record_id] = digest
        result["appended"] += 1
    return result
