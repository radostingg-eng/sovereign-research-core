"""Operator-approved decision rules (#416 Phase 5, second slice plumbing).

Rule proposals live in ``brain/rules/<rule_id>.json``. They are generic:
no symbols, strikes, expiries, sizes or account numbers. A proposal is not
binding. The operator approves or rejects it in the append-only
``operator/rule_dispositions.jsonl``; the rule file itself is never
rewritten to record approval.

Once a rule is approved, the Mac checks staged instructions of finalized
cycles decided at or after the approval against the rule's predicate when
the predicate can be evaluated from public instruction terms. Each check is
one ``rule_check`` record (``pass``, ``flagged`` or ``not_evaluable``),
appended after every cycle of the pass is finalized, caused by the
instruction event and never by a receipt directly, so no finalization
manifest changes. Admission never reads these records: a flag only asks the
host for a justification line in its next decision.

Nothing here edits ``OPERATOR_PREFERENCES.md``. FEEDBACK ``rules`` and
NEXT_RUN ``adopted_rules`` list approved rule statements; copying a rule
into the preferences file is the operator's step. FEEDBACK
``rules.rule_lines`` lists, per approved rule, the accepted decisions whose
rationale carries a ``rule <rule_id> <cycle_id>:`` line and the symbol word
after the colon, so NEXT_RUN can tell a host-checked rule's due work (an
assignment plan, the quarterly underwater review) from work already done.

A predicate ``evaluable_from`` ``forecast_calibration`` (no evaluator, like
a private-book one) is applied by the host: the Mac computes its condition
in FEEDBACK ``forecast_calibration.defer_to_market``
(runtime/calibration_forecasts.py) and writes no check or shadow record.

Stage 3 replay (``ops/rule_replay.py``) writes one numbers-free verdict per
rule to ``brain/rules/replay/<rule_id>.json``; ``validate_replay_verdict``
is the gate for that file and FEEDBACK ``rules.proposed.replay`` reads it.

Stage 4 prospective shadow: until the operator decides, every proposed rule
the Mac can evaluate from public instruction terms is evaluated the same way
on staged instructions decided at or after ``RULE_SHADOW_START``, and each
evaluation is one ``rule_shadow`` record (``would_fire``, ``would_pass`` or
``not_evaluable``). Approval hands over to ``rule_check`` at the approval
time; rejection stops the shadow. FEEDBACK ``rules.proposed.shadow`` counts
them for the operator. Nothing binds the host.
"""
from __future__ import annotations

import json
import math
import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .audit_store import AuditJournal
from .timestamps import parse_iso_timestamp

RULES_DIR = Path("brain") / "rules"
# Public replay verdicts (#416 Phase 5 stage 3), one file per rule. A
# subdirectory, so ``load_rules`` (a flat glob) never reads one as a rule.
REPLAY_DIR = RULES_DIR / "replay"
RULE_DISPOSITIONS_PATH = Path("operator") / "rule_dispositions.jsonl"
RULE_SCHEMA_VERSION = 1
RULE_CHECK_SCHEMA_VERSION = 1
RULE_CHECK_TYPE = "rule_check"
RULE_CHECK_AGENT = "runtime-rule-checks"
RESULT_PASS = "pass"
RESULT_FLAGGED = "flagged"
RESULT_NOT_EVALUABLE = "not_evaluable"
# Stage 4 prospective shadow. A new persisted record type, so it starts at a
# fixed future instant and is never backfilled over earlier decisions.
RULE_SHADOW_START = "2026-10-28T00:00:00Z"
RULE_SHADOW_SCHEMA_VERSION = 1
RULE_SHADOW_TYPE = "rule_shadow"
RULE_SHADOW_AGENT = "runtime-rule-shadow"
SHADOW_WOULD_FIRE = "would_fire"
SHADOW_WOULD_PASS = "would_pass"
SHADOW_NOT_EVALUABLE = "not_evaluable"
SHADOW_PRIVATE_ONLY = "host_or_private_only"
SHADOW_OUTCOMES = {
    RESULT_FLAGGED: SHADOW_WOULD_FIRE,
    RESULT_PASS: SHADOW_WOULD_PASS,
    RESULT_NOT_EVALUABLE: SHADOW_NOT_EVALUABLE,
}
MAX_SHADOW_FIRE_CYCLES = 5
RULE_ACTIONS = frozenset({"require_justification"})
RULE_SOURCES = frozenset({"private_book_patterns", "operator", "host_review"})
RULE_STATUSES = frozenset({"proposed"})
EVALUABLE_FROM = frozenset({"instruction_terms", "private_book",
                            "forecast_calibration"})
# Predicates no instruction-term evaluator reads: the host applies the rule
# from the private book or from the Mac's FEEDBACK forecast_calibration.
HOST_APPLIED_FROM = frozenset({"private_book", "forecast_calibration"})
RULE_DISPOSITIONS = frozenset({"approve", "reject"})
MAX_RECENT_FLAGS = 10
MAX_WARNINGS = 10
MAX_NOTE_CHARS = 300
MAX_STATEMENT_CHARS = 400
MAX_ADOPTED_RULES = 8
MAX_PENDING_PER_RULE = 3
MAX_RULE_LINES = 10
# "rule <rule_id> <cycle_id>: <SYM> ..." (JUSTIFICATION_REQUIRED shape); the
# word after the colon names the symbol of a host-checked rule line.
_RULE_LINE = re.compile(
    r"\brule[ \t]+(rule-[a-z0-9][a-z0-9-]{2,62})[ \t]+[^\s:]+[ \t]*:"
    r"[ \t]*([A-Za-z][A-Za-z0-9.\-]{0,11})?",
    re.IGNORECASE,
)
_RULE_ID = re.compile(r"rule-[a-z0-9][a-z0-9-]{2,62}")
_SNAKE = re.compile(r"[a-z][a-z0-9_]{1,63}")
_CREATE_OPERATIONS = frozenset({"create", "recovered_create"})
_RULE_KEYS = frozenset({
    "schema_version", "rule_id", "version", "statement", "predicate",
    "action", "scope", "source", "status", "evaluation_window",
    "counter_metric", "falsified_if", "expected_effect",
})
_REQUIRED_RULE_KEYS = _RULE_KEYS - {"expected_effect"}
_PREDICATE_KEYS = frozenset({"text", "evaluator", "params", "evaluable_from"})
_WINDOW_KEYS = frozenset({"days", "min_effective_sample", "clustering"})
_DISPOSITION_KEYS = frozenset({"rule_id", "disposition", "at", "note", "version"})
REPLAY_VERDICTS = frozenset({"replay_supports", "replay_neutral", "replay_against"})
EPISODE_BUCKETS = ("<10", "10-50", ">50")
# One slug per replay evaluator in ops/rule_replay.py.
REPLAY_METHODS = frozenset({
    "skip_open_counterfactual",
    "roll_path_vs_assignment",
    "buyback_vs_assignment",
    "deadline_cohort_comparison",
    "review_descriptive_only",
})
REPLAY_PENDING = "pending"
_REPLAY_KEYS = frozenset({
    "rule_id", "rule_version", "verdict", "episode_bucket", "method", "as_of",
})
_AS_OF = re.compile(r"\d{4}-\d{2}-\d{2}")
# Contract-expiry fields on public instruction terms. ``expiration`` and
# ``expires_at`` are deliberately absent: on IBKR saved instructions they
# are the instruction's own good-till date, not the option's expiry.
_EXPIRY_FIELDS = (
    "expiry", "contract_expiry", "expiry_date", "last_trade_date",
    "lastTradeDate", "maturity",
)
_MONTHS = {
    name: index for index, name in enumerate(
        ("JAN", "FEB", "MAR", "APR", "MAY", "JUN",
         "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"),
        start=1,
    )
}
_ISO_DATE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_COMPACT_DATE = re.compile(r"\b(20\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])\b")
# IBKR contract descriptions, e.g. "XYZ Dec15'28 30 PUT @AMEX".
_IBKR_DATE = re.compile(r"\b([A-Z]{3})(\d{1,2})'(\d{2})\b")
_DMY_DATE = re.compile(r"\b(\d{1,2})[ -]?([A-Z]{3})[ -]?'?(\d{4}|\d{2})\b")
_MDY_DATE = re.compile(r"\b([A-Z]{3})[ -]?(\d{1,2}),?[ -]'?(\d{4}|\d{2})\b")
_STRIKE_RIGHT = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(PUT|CALL|P|C)\b")
_RIGHT_WORD = re.compile(r"\b(PUTS?|CALLS?)\b")
# OCC option symbols, e.g. "XYZ   271217C00170000".
_OCC_SYMBOL = re.compile(r"\b[A-Z][A-Z0-9.]{0,5}\s*(\d{2})(\d{2})(\d{2})([CP])(\d{8})\b")
_OPTION_ASSETS = frozenset({"OPT", "FOP", "OPTION", "OPTIONS"})
_NON_OPTION_ASSETS = frozenset({"STK", "STOCK", "ETF", "EQUITY", "SHARES"})
_ASSET_FIELDS = ("sec_type", "secType", "asset_class", "assetClass",
                 "instrument_type")
_PRIVACY_PATTERNS = (
    ("contains_date", re.compile(
        r"\b\d{4}-\d{2}-\d{2}\b|\b[A-Za-z]{3}\d{1,2}'\d{2}\b")),
    ("contains_amount", re.compile(
        r"[$\u20ac\u00a3]\s?\d|\b\d[\d,.]*\s?(?:USD|EUR|GBP|CHF)\b")),
    ("contains_long_number", re.compile(r"\d{5,}")),
    ("contains_decimal", re.compile(r"\b\d+\.\d+\b")),
)
_UPPER_TOKEN = re.compile(r"\b[A-Z][A-Z.]{1,5}\b")
_UPPER_ALLOWED = frozenset({"IBKR", "DTE", "NAV", "TWS", "ITM", "OTM", "ATM",
                            "US", "OK"})


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _positive_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _aware(value: Any) -> datetime | None:
    parsed = parse_iso_timestamp(value)
    if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


# ---------------------------------------------------------------------------
# Rule files: brain/rules/<rule_id>.json
# ---------------------------------------------------------------------------

def privacy_problems(text: str) -> list[str]:
    """Why ``text`` may carry book-specific detail. Generic rules only:
    no dates, amounts, contract or account numbers, prices or tickers."""
    problems = [code for code, pattern in _PRIVACY_PATTERNS
                if pattern.search(text)]
    if any(token not in _UPPER_ALLOWED
           for token in _UPPER_TOKEN.findall(text)):
        problems.append("contains_ticker_like_token")
    return problems


def _evaluator_param_problems(evaluator: str, params: Mapping[str, Any]) -> list[str]:
    if evaluator == "short_option_open_days_to_expiry_above":
        problems = []
        if set(params) != {"right", "max_days"}:
            problems.append("predicate_params_keys")
        if params.get("right") not in ("PUT", "CALL"):
            problems.append("predicate_params_right")
        if not _positive_int(params.get("max_days")):
            problems.append("predicate_params_max_days")
        return problems
    if evaluator == "call_roll_up_for_debit":
        return [] if not params else ["predicate_params_keys"]
    if evaluator in ("short_option_roll_out_without_strike_improvement",
                     "short_option_bought_back_outright"):
        problems = []
        if set(params) != {"right"}:
            problems.append("predicate_params_keys")
        if params.get("right") not in ("PUT", "CALL"):
            problems.append("predicate_params_right")
        return problems
    return ["predicate_evaluator_unknown"]


def validate_rule(data: Any, *, filename: str | None = None) -> list[str]:
    """Problems with one rule file; empty when valid."""
    if not isinstance(data, Mapping):
        return ["not_an_object"]
    problems: list[str] = []
    unknown = sorted(set(data) - _RULE_KEYS)
    if unknown:
        problems.append("unknown_keys:" + ",".join(unknown))
    missing = sorted(_REQUIRED_RULE_KEYS - set(data))
    if missing:
        problems.append("missing_keys:" + ",".join(missing))
    if data.get("schema_version") != RULE_SCHEMA_VERSION:
        problems.append("schema_version")
    rule_id = data.get("rule_id")
    if not isinstance(rule_id, str) or not _RULE_ID.fullmatch(rule_id):
        problems.append("rule_id")
    elif filename is not None and filename != f"{rule_id}.json":
        problems.append("filename_mismatch")
    if not _positive_int(data.get("version")):
        problems.append("version")
    statement = data.get("statement")
    if (not isinstance(statement, str) or len(statement.strip()) < 20
            or len(statement) > MAX_STATEMENT_CHARS):
        problems.append("statement")
    if data.get("action") not in RULE_ACTIONS:
        problems.append("action")
    if data.get("source") not in RULE_SOURCES:
        problems.append("source")
    if data.get("status") not in RULE_STATUSES:
        problems.append("status")
    scope = data.get("scope")
    if (
        not isinstance(scope, Mapping)
        or set(scope) != {"strategy_family", "variants"}
        or not isinstance(scope.get("strategy_family"), str)
        or not _SNAKE.fullmatch(scope["strategy_family"])
        or not isinstance(scope.get("variants"), list)
        or not scope["variants"]
        or not all(isinstance(item, str) and _SNAKE.fullmatch(item)
                   for item in scope["variants"])
    ):
        problems.append("scope")
    predicate = data.get("predicate")
    if not isinstance(predicate, Mapping) or set(predicate) != _PREDICATE_KEYS:
        problems.append("predicate")
    else:
        if not _text(predicate.get("text")):
            problems.append("predicate_text")
        evaluator = predicate.get("evaluator")
        params = predicate.get("params")
        source = predicate.get("evaluable_from")
        if source not in EVALUABLE_FROM:
            problems.append("predicate_evaluable_from")
        if not isinstance(params, Mapping):
            problems.append("predicate_params")
        elif evaluator is None:
            if source not in HOST_APPLIED_FROM:
                problems.append("predicate_evaluable_from")
            if params:
                problems.append("predicate_params_keys")
        elif not isinstance(evaluator, str):
            problems.append("predicate_evaluator")
        else:
            if source != "instruction_terms":
                problems.append("predicate_evaluable_from")
            problems.extend(_evaluator_param_problems(evaluator, params))
    window = data.get("evaluation_window")
    if (
        not isinstance(window, Mapping)
        or set(window) != _WINDOW_KEYS
        or not _positive_int(window.get("days"))
        or not _positive_int(window.get("min_effective_sample"))
        or not _text(window.get("clustering"))
    ):
        problems.append("evaluation_window")
    for key in ("counter_metric", "falsified_if"):
        if not _text(data.get(key)):
            problems.append(key)
    if "expected_effect" in data and not _text(data.get("expected_effect")):
        problems.append("expected_effect")
    texts = [
        _text(statement),
        _text(_mapping(predicate).get("text")),
        _text(_mapping(window).get("clustering")),
        _text(data.get("counter_metric")),
        _text(data.get("falsified_if")),
        _text(data.get("expected_effect")),
    ]
    for code in sorted({code for text in texts for code in privacy_problems(text)}):
        problems.append(f"privacy:{code}")
    return problems


def load_rules(rules_dir: Path | str) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Valid rule files by rule_id, and warnings for the rest. A missing
    directory is no rules, not an error."""
    rules_dir = Path(rules_dir)
    rules: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []
    if not rules_dir.is_dir():
        return rules, warnings
    for path in sorted(rules_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
            warnings.append(f"{path.name}: unreadable: {type(error).__name__}")
            continue
        problems = validate_rule(data, filename=path.name)
        if problems:
            warnings.append(f"{path.name}: invalid: {';'.join(problems)}")
            continue
        rules[data["rule_id"]] = dict(data)
    return rules, warnings


# ---------------------------------------------------------------------------
# Replay verdicts: brain/rules/replay/<rule_id>.json
# ---------------------------------------------------------------------------

def episode_bucket(count: int) -> str:
    """The public bucket for a count of episodes where a predicate fired."""
    if count < 10:
        return EPISODE_BUCKETS[0]
    return EPISODE_BUCKETS[1] if count <= 50 else EPISODE_BUCKETS[2]


def validate_replay_verdict(data: Any, *, filename: str | None = None) -> list[str]:
    """Problems with one public replay verdict; empty when valid. Exactly
    the six keys, every value from a fixed vocabulary except ``as_of`` (the
    replay run's date), so no count, amount or symbol can ride along."""
    if not isinstance(data, Mapping):
        return ["not_an_object"]
    problems: list[str] = []
    unknown = sorted(set(data) - _REPLAY_KEYS)
    if unknown:
        problems.append("unknown_keys:" + ",".join(unknown))
    missing = sorted(_REPLAY_KEYS - set(data))
    if missing:
        problems.append("missing_keys:" + ",".join(missing))
    rule_id = data.get("rule_id")
    if not isinstance(rule_id, str) or not _RULE_ID.fullmatch(rule_id):
        problems.append("rule_id")
    elif filename is not None and filename != f"{rule_id}.json":
        problems.append("filename_mismatch")
    if not _positive_int(data.get("rule_version")):
        problems.append("rule_version")
    if data.get("verdict") not in REPLAY_VERDICTS:
        problems.append("verdict")
    if data.get("episode_bucket") not in EPISODE_BUCKETS:
        problems.append("episode_bucket")
    if data.get("method") not in REPLAY_METHODS:
        problems.append("method")
    as_of = data.get("as_of")
    try:
        if not isinstance(as_of, str) or not _AS_OF.fullmatch(as_of):
            raise ValueError
        date.fromisoformat(as_of)
    except ValueError:
        problems.append("as_of")
    texts = [value for key, value in data.items()
             if key != "as_of" and isinstance(value, str)]
    for code in sorted({code for text in texts for code in privacy_problems(text)}):
        problems.append(f"privacy:{code}")
    return problems


def load_replay_verdicts(
    replay_dir: Path | str,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Valid verdict files by rule_id, and warnings for the rest. A missing
    directory is no verdicts."""
    replay_dir = Path(replay_dir)
    verdicts: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []
    if not replay_dir.is_dir():
        return verdicts, warnings
    for path in sorted(replay_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
            warnings.append(f"replay/{path.name}: unreadable: {type(error).__name__}")
            continue
        problems = validate_replay_verdict(data, filename=path.name)
        if problems:
            warnings.append(f"replay/{path.name}: invalid: {';'.join(problems)}")
            continue
        verdicts[data["rule_id"]] = dict(data)
    return verdicts, warnings


def replay_status(
    rule: Mapping[str, Any],
    verdict: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """A rule's replay verdict and bucket, or ``pending`` when no verdict
    exists for the rule's current version."""
    if verdict is None or verdict.get("rule_version") != rule.get("version"):
        return {"rule_id": rule["rule_id"], "replay": REPLAY_PENDING}
    return {
        "rule_id": rule["rule_id"],
        "replay": verdict["verdict"],
        "episode_bucket": verdict["episode_bucket"],
        "as_of": verdict["as_of"],
    }


def shadow_status(
    rule: Mapping[str, Any],
    shadows: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """A proposed rule's shadow counts and its latest ``would_fire`` cycle
    ids (newest decision first, at most ``MAX_SHADOW_FIRE_CYCLES``), from
    the ``rule_shadow`` payloads of its current version. A private-book
    predicate is ``host_or_private_only``."""
    if _text(_mapping(rule.get("predicate")).get("evaluator")) not in EVALUATORS:
        return {"rule_id": rule["rule_id"], "shadow": SHADOW_PRIVATE_ONLY}
    counts = {SHADOW_WOULD_FIRE: 0, SHADOW_WOULD_PASS: 0, SHADOW_NOT_EVALUABLE: 0}
    fired: list[tuple[datetime, int, str]] = []
    for index, payload in enumerate(shadows):
        outcome = payload.get("outcome")
        if outcome in counts:
            counts[outcome] += 1
        decided_at = _aware(payload.get("decided_at"))
        if outcome == SHADOW_WOULD_FIRE and decided_at is not None:
            fired.append((decided_at, index, _text(payload.get("cycle_id"))))
    cycles: list[str] = []
    for _decided_at, _index, cycle_id in sorted(fired, reverse=True):
        if cycle_id and cycle_id not in cycles:
            cycles.append(cycle_id)
        if len(cycles) == MAX_SHADOW_FIRE_CYCLES:
            break
    return {
        "rule_id": rule["rule_id"],
        "shadow": counts,
        "recent_would_fire_cycles": cycles,
    }


# ---------------------------------------------------------------------------
# Approval channel: operator/rule_dispositions.jsonl
# ---------------------------------------------------------------------------

def parse_rule_dispositions(
    text: str,
    *,
    known_rule_ids: Sequence[str] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Parse the append-only rule approval log. A malformed line is skipped
    and named in ``warnings``; it never drops the lines after it."""
    rows: list[dict[str, Any]] = []
    warnings: list[str] = []
    known = set(known_rule_ids) if known_rule_ids is not None else None
    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            warnings.append(f"line {line_number}: invalid_json")
            continue
        if not isinstance(parsed, Mapping):
            warnings.append(f"line {line_number}: not_an_object")
            continue
        rule_id = parsed.get("rule_id")
        if not isinstance(rule_id, str) or not _RULE_ID.fullmatch(rule_id):
            warnings.append(f"line {line_number}: invalid_rule_id")
            continue
        if known is not None and rule_id not in known:
            warnings.append(f"line {line_number}: unknown_rule_id:{rule_id}")
            continue
        disposition = parsed.get("disposition")
        if disposition not in RULE_DISPOSITIONS:
            warnings.append(f"line {line_number}: invalid_disposition")
            continue
        at = _aware(parsed.get("at"))
        if at is None:
            warnings.append(f"line {line_number}: invalid_at")
            continue
        version = parsed.get("version")
        if version is not None and not _positive_int(version):
            warnings.append(f"line {line_number}: invalid_version")
            continue
        note = parsed.get("note")
        if note is not None and (
            not isinstance(note, str) or len(note) > MAX_NOTE_CHARS
        ):
            warnings.append(f"line {line_number}: invalid_note")
            continue
        unknown = sorted(set(parsed) - _DISPOSITION_KEYS)
        if unknown:
            warnings.append(
                f"line {line_number}: ignored_keys:{','.join(unknown)}")
        rows.append({
            "rule_id": rule_id,
            "disposition": disposition,
            "at": _iso(at),
            "version": version,
            "note": _text(note) or None,
            "line_number": line_number,
        })
    return rows, warnings


def load_rule_dispositions(
    path: Path | str,
    *,
    known_rule_ids: Sequence[str] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Read the log from disk. A missing file is no dispositions."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return [], []
    except (OSError, UnicodeDecodeError) as error:
        return [], [f"{path.name}: {type(error).__name__}"]
    return parse_rule_dispositions(text, known_rule_ids=known_rule_ids)


def rule_states(
    rules: Mapping[str, Mapping[str, Any]],
    dispositions: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Current state per rule from the last valid line for it (a later line
    corrects an earlier one). A line pinned to another version than the
    rule file's current one does not apply: an edited rule needs a new
    approval."""
    latest: dict[str, Mapping[str, Any]] = {}
    for row in dispositions:
        if row.get("rule_id") in rules:
            latest[row["rule_id"]] = row
    states: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []
    for rule_id, rule in rules.items():
        row = latest.get(rule_id)
        state = {"state": "proposed", "at": None}
        if row is not None:
            pinned = row.get("version")
            if pinned is not None and pinned != rule.get("version"):
                warnings.append(
                    f"{rule_id}: disposition for version {pinned} does not "
                    f"apply to version {rule.get('version')}")
            else:
                state = {
                    "state": "approved" if row["disposition"] == "approve"
                    else "rejected",
                    "at": row["at"],
                }
        states[rule_id] = state
    return states, warnings


def load_rule_context(
    profile_root: Path | str,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], list[str]]:
    """``(rules, states, warnings)`` for a profile checkout."""
    root = Path(profile_root)
    rules, warnings = load_rules(root / RULES_DIR)
    rows, disposition_warnings = load_rule_dispositions(
        root / RULE_DISPOSITIONS_PATH, known_rule_ids=sorted(rules),
    )
    states, state_warnings = rule_states(rules, rows)
    return rules, states, [
        *warnings,
        *(f"rule_dispositions.jsonl {item}" for item in disposition_warnings),
        *state_warnings,
    ]


def approved_rules(
    rules: Mapping[str, Mapping[str, Any]],
    states: Mapping[str, Mapping[str, Any]],
    *,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Approved rules whose approval time has arrived, by rule_id."""
    rows = []
    for rule_id in sorted(rules):
        state = states.get(rule_id) or {}
        approved_at = _aware(state.get("at"))
        if state.get("state") != "approved" or approved_at is None:
            continue
        if now is not None and approved_at > now:
            continue
        rows.append({**rules[rule_id], "approved_at": _iso(approved_at)})
    return rows


# ---------------------------------------------------------------------------
# Public instruction terms
# ---------------------------------------------------------------------------

def _two_digit_year(text: str) -> int:
    year = int(text)
    return 2000 + year if year < 100 else year


def _safe_date(year: int, month: int | None, day: int) -> date | None:
    if month is None:
        return None
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _description_dates(text: str) -> set[date]:
    upper = text.upper()
    found: set[date] = set()
    for year, month, day in _ISO_DATE.findall(upper):
        found.add(_safe_date(int(year), int(month), int(day)))
    for year, month, day in _COMPACT_DATE.findall(upper):
        found.add(_safe_date(int(year), int(month), int(day)))
    for month, day, year in _IBKR_DATE.findall(upper):
        found.add(_safe_date(_two_digit_year(year), _MONTHS.get(month), int(day)))
    for day, month, year in _DMY_DATE.findall(upper):
        found.add(_safe_date(_two_digit_year(year), _MONTHS.get(month), int(day)))
    for month, day, year in _MDY_DATE.findall(upper):
        found.add(_safe_date(_two_digit_year(year), _MONTHS.get(month), int(day)))
    found.discard(None)
    return found


def _field_date(value: Any) -> date | None:
    text = _text(value)
    if not text:
        return None
    parsed = parse_iso_timestamp(text)
    if parsed is not None:
        return parsed.date()
    dates = _description_dates(text)
    return next(iter(dates)) if len(dates) == 1 else None


def _right(value: Any) -> str | None:
    text = _text(value).upper()
    if text in ("P", "PUT"):
        return "PUT"
    if text in ("C", "CALL"):
        return "CALL"
    return None


def _normalize_right(token: str) -> str:
    return "PUT" if token.startswith("P") else "CALL"


def parse_leg(terms: Mapping[str, Any]) -> dict[str, Any]:
    """One leg's public terms: side, opening or closing role, option right,
    contract expiry, strike and limit price. Unknown stays ``None``."""
    action = _text(terms.get("action") or terms.get("side")).upper()
    action = action.replace("-", "_").replace(" ", "_")
    side = "SELL" if "SELL" in action else "BUY" if "BUY" in action else None
    role = (
        "open" if "OPEN" in action
        else "close" if "CLOSE" in action
        else None
    )
    description = _text(
        terms.get("contract_description") or terms.get("description")
        or terms.get("local_symbol")
    )
    upper = description.upper()
    pairs = _STRIKE_RIGHT.findall(upper)
    occ = _OCC_SYMBOL.findall(upper)
    pairs.extend((str(int(strike) / 1000), right) for *_d, right, strike in occ)
    rights = {_normalize_right(token) for _strike, token in pairs}
    rights |= {_normalize_right(token) for token in _RIGHT_WORD.findall(upper)}
    explicit_right = _right(terms.get("right"))
    right_ambiguous = False
    if explicit_right is not None:
        right = explicit_right
    elif len(rights) == 1:
        right = next(iter(rights))
    else:
        right = None
        right_ambiguous = len(rights) > 1
    strike = _finite(terms.get("strike"))
    if strike is None:
        strikes = {float(value) for value, _token in pairs}
        strike = next(iter(strikes)) if len(strikes) == 1 else None
    expiry = None
    for field in _EXPIRY_FIELDS:
        expiry = _field_date(terms.get(field))
        if expiry is not None:
            break
    expiry_ambiguous = False
    if expiry is None and description:
        dates = _description_dates(description)
        dates |= {
            _safe_date(2000 + int(year), int(month), int(day))
            for year, month, day, _right_token, _strike in occ
        }
        dates.discard(None)
        if len(dates) == 1:
            expiry = next(iter(dates))
        expiry_ambiguous = len(dates) > 1
    asset = next(
        (_text(terms.get(field)).upper() for field in _ASSET_FIELDS
         if _text(terms.get(field))),
        "",
    )
    if asset in _OPTION_ASSETS:
        option: bool | None = True
    elif asset in _NON_OPTION_ASSETS:
        option = False
    elif (right is not None or right_ambiguous or expiry is not None
          or expiry_ambiguous):
        option = True
    elif description and not any(char.isdigit() for char in description):
        # A bare underlying such as "XYZ" or "XYZ @EXCH": shares, not an
        # option. A description with digits that did not parse stays unknown.
        option = False
    else:
        option = None
    return {
        "side": side,
        "role": role,
        "option": option,
        "right": right,
        "right_ambiguous": right_ambiguous,
        "expiry": expiry,
        "expiry_ambiguous": expiry_ambiguous,
        "strike": strike,
        "limit_price": _finite(terms.get("limit_price")),
        "described": bool(description),
    }


def instruction_legs(terms: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Legs of one staged instruction. A combo lists ``legs``; a roll
    without them may describe both legs in one ``contract_description``
    ("... BUY TO CLOSE ... / SELL TO OPEN ...")."""
    legs = terms.get("legs")
    if isinstance(legs, list) and legs:
        return [parse_leg(_mapping(leg)) for leg in legs]
    description = _text(terms.get("contract_description"))
    upper = description.upper()
    if "TO OPEN" in upper and "TO CLOSE" in upper:
        segments = [
            segment.strip() for segment in description.split("/")
            if "TO OPEN" in segment.upper() or "TO CLOSE" in segment.upper()
        ]
        if len(segments) == 2:
            parsed = []
            for segment in segments:
                segment_upper = segment.upper()
                action = (
                    ("SELL" if "SELL" in segment_upper else "BUY")
                    + ("_TO_OPEN" if "TO OPEN" in segment_upper
                       else "_TO_CLOSE")
                )
                parsed.append(parse_leg({
                    "action": action, "contract_description": segment,
                }))
            return parsed
    return [parse_leg(terms)]


def _is_combo_request(request: Mapping[str, Any]) -> bool:
    return _text(request.get("contract_id_ex")).startswith("0;;;")


# ---------------------------------------------------------------------------
# Evaluators: (rule params, legs, request, decided_at) -> (result, reason, measured)
# ---------------------------------------------------------------------------

Outcome = tuple[str, str, dict[str, Any]]


def _new_legs(legs: Sequence[Mapping[str, Any]]) -> tuple[list[Mapping[str, Any]], str | None]:
    if len(legs) == 1:
        return list(legs), None
    opening = [leg for leg in legs if leg.get("role") == "open"]
    if not opening:
        return [], "combo_new_leg_unknown"
    return opening, None


def _short_option_dte(
    params: Mapping[str, Any],
    legs: Sequence[Mapping[str, Any]],
    _request: Mapping[str, Any],
    decided_at: datetime,
) -> Outcome:
    max_days = int(params["max_days"])
    wanted = params["right"]
    new_legs, problem = _new_legs(legs)
    if problem:
        return RESULT_NOT_EVALUABLE, problem, {}
    outcomes: list[Outcome] = []
    for leg in new_legs:
        leg_role = "new" if len(legs) > 1 else "single"
        if leg.get("role") == "close":
            outcomes.append((RESULT_PASS, "closing_instruction", {}))
            continue
        if leg.get("side") is None:
            outcomes.append((RESULT_NOT_EVALUABLE, "side_unknown", {}))
            continue
        if leg["side"] != "SELL":
            outcomes.append((RESULT_PASS, "not_a_short_option", {}))
            continue
        if leg.get("option") is False:
            outcomes.append((RESULT_PASS, "not_an_option", {}))
            continue
        if leg.get("right") is None:
            if leg.get("right_ambiguous"):
                reason = "right_ambiguous"
            elif leg.get("option") is True:
                reason = "right_unknown"
            elif leg.get("described"):
                reason = "contract_terms_unparsed"
            else:
                reason = "contract_terms_missing"
            outcomes.append((RESULT_NOT_EVALUABLE, reason, {}))
            continue
        if leg["right"] != wanted:
            outcomes.append((RESULT_PASS, "other_right", {}))
            continue
        if leg.get("expiry") is None:
            reason = (
                "expiry_ambiguous" if leg.get("expiry_ambiguous")
                else "expiry_unknown"
            )
            outcomes.append((RESULT_NOT_EVALUABLE, reason, {}))
            continue
        days = (leg["expiry"] - decided_at.astimezone(timezone.utc).date()).days
        measured = {
            "days_to_expiry": days,
            "max_days": max_days,
            "leg": leg_role,
        }
        if days > max_days:
            outcomes.append((RESULT_FLAGGED, "days_to_expiry_above_max", measured))
        else:
            outcomes.append((RESULT_PASS, "days_to_expiry_within_max", measured))
    for result in (RESULT_FLAGGED, RESULT_NOT_EVALUABLE, RESULT_PASS):
        for outcome in outcomes:
            if outcome[0] == result:
                return outcome
    return RESULT_NOT_EVALUABLE, "no_leg", {}


def _call_roll_up_for_debit(
    _params: Mapping[str, Any],
    legs: Sequence[Mapping[str, Any]],
    request: Mapping[str, Any],
    _decided_at: datetime,
) -> Outcome:
    if len(legs) < 2:
        return RESULT_PASS, "not_a_roll", {}
    closing = [leg for leg in legs if leg.get("role") == "close"]
    opening = [leg for leg in legs if leg.get("role") == "open"]
    if len(legs) != 2 or len(closing) != 1 or len(opening) != 1:
        return RESULT_NOT_EVALUABLE, "roll_legs_unknown", {}
    close_leg, open_leg = closing[0], opening[0]
    rights = (close_leg.get("right"), open_leg.get("right"))
    if "PUT" in rights:
        return RESULT_PASS, "not_a_call_roll", {}
    if None in rights:
        return RESULT_NOT_EVALUABLE, "right_unknown", {}
    if close_leg.get("side") != "BUY" or open_leg.get("side") != "SELL":
        return RESULT_PASS, "not_a_short_call_roll", {}
    if close_leg.get("strike") is None or open_leg.get("strike") is None:
        return RESULT_NOT_EVALUABLE, "strike_unknown", {}
    if open_leg["strike"] <= close_leg["strike"]:
        return RESULT_PASS, "not_rolled_up", {}
    close_price = close_leg.get("limit_price")
    open_price = open_leg.get("limit_price")
    if close_price is not None and open_price is not None:
        net_debit = close_price - open_price
        basis = "leg_limit_prices"
    elif (
        _is_combo_request(request)
        and _text(request.get("side")).upper() == "BUY"
        and _finite(request.get("limit_price")) is not None
    ):
        # A BUY combo's limit is the net paid per share: negative is a credit.
        net_debit = float(request["limit_price"])
        basis = "combo_limit_price"
    else:
        return RESULT_NOT_EVALUABLE, "net_price_unknown", {}
    measured = {"net": "debit" if net_debit > 0 else "credit_or_even",
                "basis": basis}
    if net_debit > 0:
        return RESULT_FLAGGED, "call_rolled_up_for_debit", measured
    return RESULT_PASS, "call_rolled_up_for_credit_or_even", measured


def _roll_out_without_strike_improvement(
    params: Mapping[str, Any],
    legs: Sequence[Mapping[str, Any]],
    _request: Mapping[str, Any],
    _decided_at: datetime,
) -> Outcome:
    """A roll of a short option of ``params["right"]`` to a later expiry
    whose strike is not better for the seller: a put kept or raised, a call
    kept or lowered."""
    wanted = params["right"]
    if len(legs) < 2:
        return RESULT_PASS, "not_a_roll", {}
    closing = [leg for leg in legs if leg.get("role") == "close"]
    opening = [leg for leg in legs if leg.get("role") == "open"]
    if len(legs) != 2 or len(closing) != 1 or len(opening) != 1:
        return RESULT_NOT_EVALUABLE, "roll_legs_unknown", {}
    close_leg, open_leg = closing[0], opening[0]
    rights = (close_leg.get("right"), open_leg.get("right"))
    if None in rights:
        return RESULT_NOT_EVALUABLE, "right_unknown", {}
    if rights != (wanted, wanted):
        return RESULT_PASS, "other_right", {}
    if close_leg.get("side") != "BUY" or open_leg.get("side") != "SELL":
        return RESULT_PASS, "not_a_short_option_roll", {}
    if close_leg.get("expiry") is None or open_leg.get("expiry") is None:
        return RESULT_NOT_EVALUABLE, "expiry_unknown", {}
    if open_leg["expiry"] <= close_leg["expiry"]:
        return RESULT_PASS, "not_rolled_out", {}
    if close_leg.get("strike") is None or open_leg.get("strike") is None:
        return RESULT_NOT_EVALUABLE, "strike_unknown", {}
    if open_leg["strike"] == close_leg["strike"]:
        strike = "same"
    elif open_leg["strike"] > close_leg["strike"]:
        strike = "higher"
    else:
        strike = "lower"
    measured = {"right": wanted, "strike": strike, "expiry": "later"}
    improved = "lower" if wanted == "PUT" else "higher"
    if strike == improved:
        return RESULT_PASS, "rolled_out_with_strike_improvement", measured
    return RESULT_FLAGGED, "rolled_out_without_strike_improvement", measured


def _bought_back_outright(
    params: Mapping[str, Any],
    legs: Sequence[Mapping[str, Any]],
    request: Mapping[str, Any],
    _decided_at: datetime,
) -> Outcome:
    """A single-leg instruction that buys an option of ``params["right"]``
    and is not marked as an opening buy: for a seller, a short option closed
    on its own instead of rolled, assigned or called away."""
    wanted = params["right"]
    if len(legs) != 1 or _is_combo_request(request):
        return RESULT_PASS, "not_a_single_leg", {}
    leg = legs[0]
    if leg.get("side") is None:
        return RESULT_NOT_EVALUABLE, "side_unknown", {}
    if leg["side"] != "BUY":
        return RESULT_PASS, "not_a_buy", {}
    if leg.get("option") is False:
        return RESULT_PASS, "not_an_option", {}
    if leg.get("right") is None:
        if leg.get("right_ambiguous"):
            reason = "right_ambiguous"
        elif leg.get("option") is True:
            reason = "right_unknown"
        elif leg.get("described"):
            reason = "contract_terms_unparsed"
        else:
            reason = "contract_terms_missing"
        return RESULT_NOT_EVALUABLE, reason, {}
    if leg["right"] != wanted:
        return RESULT_PASS, "other_right", {}
    if leg.get("role") == "open":
        return RESULT_PASS, "not_a_closing_buy", {}
    return RESULT_FLAGGED, "bought_back_outright", {
        "right": wanted, "role": leg.get("role") or "unspecified"}


EVALUATORS: dict[str, Callable[..., Outcome]] = {
    "short_option_open_days_to_expiry_above": _short_option_dte,
    "call_roll_up_for_debit": _call_roll_up_for_debit,
    "short_option_roll_out_without_strike_improvement":
        _roll_out_without_strike_improvement,
    "short_option_bought_back_outright": _bought_back_outright,
}


def evaluate_rule(
    rule: Mapping[str, Any],
    terms: Mapping[str, Any] | None,
    *,
    decided_at: datetime | None,
    request: Mapping[str, Any] | None = None,
) -> Outcome:
    """Evaluate one rule's predicate on one staged instruction's terms."""
    predicate = _mapping(rule.get("predicate"))
    evaluator = EVALUATORS.get(_text(predicate.get("evaluator")))
    if evaluator is None:
        return RESULT_NOT_EVALUABLE, "predicate_needs_private_book", {}
    if not isinstance(terms, Mapping) or not terms:
        return RESULT_NOT_EVALUABLE, "instruction_terms_unresolved", {}
    if decided_at is None:
        return RESULT_NOT_EVALUABLE, "decision_time_unknown", {}
    return evaluator(
        _mapping(predicate.get("params")),
        instruction_legs(terms),
        _mapping(request),
        decided_at,
    )


# ---------------------------------------------------------------------------
# Staged instructions of finalized cycles
# ---------------------------------------------------------------------------

def _has_contract_terms(terms: Mapping[str, Any]) -> bool:
    return any(
        terms.get(key) for key in
        ("legs", "contract_description", "description", "right", *_EXPIRY_FIELDS)
    )


def staged_instructions(
    records: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Verified staged instructions of finalized cycles, in journal order,
    with the public terms each one is checked against."""
    finalized: set[str] = set()
    receipts: dict[str, Mapping[str, Any]] = {}
    decisions: dict[str, Mapping[str, Any]] = {}
    events: list[Mapping[str, Any]] = []
    for record in records:
        if not isinstance(record, Mapping):
            continue
        record_type = record.get("record_type")
        payload = _mapping(record.get("payload"))
        cycle_id = _text(payload.get("cycle_id"))
        if record_type == "cycle_finalization" and cycle_id:
            finalized.add(cycle_id)
        elif record_type == "cycle_receipt" and cycle_id:
            receipts.setdefault(cycle_id, payload)
        elif (
            record_type == "cycle_stage" and cycle_id
            and _text(payload.get("stage_id")) == "decision"
            and isinstance(payload.get("output"), Mapping)
        ):
            decisions[cycle_id] = payload["output"]
        elif (
            record_type == "order_instruction_event"
            and payload.get("operation") in _CREATE_OPERATIONS
            and payload.get("verified_present") is True
            and _text(record.get("record_id"))
        ):
            events.append(record)
    creates: dict[str, int] = {}
    for record in events:
        cycle_id = _text(_mapping(record.get("payload")).get("cycle_id"))
        creates[cycle_id] = creates.get(cycle_id, 0) + 1
    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for record in events:
        payload = _mapping(record.get("payload"))
        cycle_id = _text(payload.get("cycle_id"))
        if cycle_id not in finalized:
            continue
        instruction_id = _text(payload.get("instruction_id"))
        key = (cycle_id, instruction_id or _text(record.get("record_id")))
        if key in seen:
            continue
        seen.add(key)
        decided_at = _aware(payload.get("at")) or _aware(
            _mapping(receipts.get(cycle_id)).get("completed_at"))
        own = _mapping(payload.get("instruction"))
        request = _mapping(payload.get("request"))
        decision = _mapping(_mapping(decisions.get(cycle_id)).get("instruction"))
        terms: Mapping[str, Any] | None = None
        if _has_contract_terms(own):
            terms = own
        elif decision and creates.get(cycle_id) == 1:
            terms = decision
        elif decision and isinstance(decision.get("legs"), list):
            contract = _text(request.get("contract_id_ex") or own.get("contract_id_ex"))
            matches = [
                leg for leg in decision["legs"]
                if isinstance(leg, Mapping) and contract
                and _text(leg.get("contract_id_ex")) == contract
            ]
            terms = matches[0] if len(matches) == 1 else None
        rows.append({
            "record_id": _text(record.get("record_id")),
            "cycle_id": cycle_id,
            "instruction_id": instruction_id or None,
            "decided_at": decided_at,
            "terms": terms,
            "request": request or own,
        })
    return rows


def rule_check_id(rule: Mapping[str, Any], instruction_record_id: str) -> str:
    return (
        f"rule-check:{rule['rule_id']}:v{rule['version']}:"
        f"{instruction_record_id}"
    )


def planned_rule_checks(
    records: Sequence[Mapping[str, Any]],
    rules: Sequence[Mapping[str, Any]],
) -> list[tuple[str, list[str], dict[str, Any]]]:
    """``(record_id, caused_by, payload)`` for every approved, instruction-term
    rule and every staged instruction decided at or after its approval."""
    planned = []
    checkable = [
        rule for rule in rules
        if _text(_mapping(rule.get("predicate")).get("evaluator")) in EVALUATORS
        and _aware(rule.get("approved_at")) is not None
    ]
    if not checkable:
        return planned
    for row in staged_instructions(records):
        decided_at = row["decided_at"]
        for rule in checkable:
            if decided_at is None or decided_at < _aware(rule["approved_at"]):
                continue
            result, reason, measured = evaluate_rule(
                rule, row["terms"], decided_at=decided_at, request=row["request"],
            )
            planned.append((
                rule_check_id(rule, row["record_id"]),
                [row["record_id"]],
                {
                    "schema_version": RULE_CHECK_SCHEMA_VERSION,
                    "rule_id": rule["rule_id"],
                    "rule_version": rule["version"],
                    "action": rule["action"],
                    "cycle_id": row["cycle_id"],
                    "instruction_id": row["instruction_id"],
                    "decided_at": _iso(decided_at),
                    "result": result,
                    "reason": reason,
                    "measured": measured,
                },
            ))
    return planned


def _append_planned(
    journal: AuditJournal,
    records: Sequence[Mapping[str, Any]],
    planned: Sequence[tuple[str, list[str], dict[str, Any]]],
    *,
    record_type: str,
    agent: str,
    report: dict[str, list[str]],
) -> None:
    """Append each planned record once. An existing record with another
    meaning is a conflict in ``report``, never a rewrite."""
    existing = {
        _text(record.get("record_id")): record
        for record in records
        if record.get("record_type") == record_type
    }
    for record_id, caused_by, payload in planned:
        prior = existing.get(record_id)
        if prior is not None:
            if not (
                prior.get("payload") == payload
                and prior.get("caused_by") == caused_by
                and prior.get("agent") == agent
            ):
                report["conflicts"].append(record_id)
            continue
        try:
            _record, created = journal.append_idempotent(
                record_id=record_id,
                record_type=record_type,
                agent=agent,
                caused_by=caused_by,
                payload=payload,
            )
        except ValueError:
            report["conflicts"].append(record_id)
            continue
        if created:
            report["created"].append(record_id)


def persist_rule_checks(
    journal: AuditJournal,
    *,
    profile_root: Path | str,
) -> dict[str, list[str]]:
    """Append each newly supported rule check once. Run by the executor
    pass after every cycle is finalized; never part of admission. Without an
    approved instruction-term rule it reads nothing from the journal and
    writes nothing. An existing record is never rewritten."""
    report: dict[str, list[str]] = {"created": [], "conflicts": [], "warnings": []}
    rules, states, warnings = load_rule_context(profile_root)
    report["warnings"] = warnings
    # No clock here: a check needs a decision at or after the approval time,
    # so a future-dated approval simply matches nothing yet.
    approved = approved_rules(rules, states)
    if not any(
        _text(_mapping(rule.get("predicate")).get("evaluator")) in EVALUATORS
        for rule in approved
    ):
        return report
    records = journal.read()
    _append_planned(
        journal, records, planned_rule_checks(records, approved),
        record_type=RULE_CHECK_TYPE, agent=RULE_CHECK_AGENT, report=report,
    )
    return report


# ---------------------------------------------------------------------------
# Stage 4: prospective shadow of proposed rules
# ---------------------------------------------------------------------------

def shadow_rules(
    rules: Mapping[str, Mapping[str, Any]],
    states: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Rules the Mac shadows, by rule_id: instruction-term predicates that
    are not rejected. An approved rule carries ``shadow_until``, its approval
    time: ``rule_check`` covers decisions from then on, so each staged
    instruction gets a shadow record or a check, never both."""
    rows = []
    for rule_id in sorted(rules):
        rule = rules[rule_id]
        if _text(_mapping(rule.get("predicate")).get("evaluator")) not in EVALUATORS:
            continue
        state = states.get(rule_id) or {}
        if state.get("state") == "rejected":
            continue
        until = None
        if state.get("state") == "approved":
            until = _aware(state.get("at"))
            if until is None:
                continue
        rows.append({**rule, "shadow_until": _iso(until) if until else None})
    return rows


def rule_shadow_id(rule: Mapping[str, Any], instruction_record_id: str) -> str:
    return (
        f"rule-shadow:{rule['rule_id']}:v{rule['version']}:"
        f"{instruction_record_id}"
    )


def planned_rule_shadows(
    records: Sequence[Mapping[str, Any]],
    rules: Sequence[Mapping[str, Any]],
    *,
    start: str | None = None,
) -> list[tuple[str, list[str], dict[str, Any]]]:
    """``(record_id, caused_by, payload)`` for every shadowed rule (see
    ``shadow_rules``) and every staged instruction decided at or after the
    shadow start and before the rule's approval, if any. The payload depends
    only on the instruction and the rule version, never on the approval."""
    planned: list[tuple[str, list[str], dict[str, Any]]] = []
    start_at = _aware(start or RULE_SHADOW_START)
    shadowed = [
        rule for rule in rules
        if _text(_mapping(rule.get("predicate")).get("evaluator")) in EVALUATORS
    ]
    if not shadowed or start_at is None:
        return planned
    for row in staged_instructions(records):
        decided_at = row["decided_at"]
        if decided_at is None or decided_at < start_at:
            continue
        for rule in shadowed:
            until = _aware(rule.get("shadow_until"))
            if until is not None and decided_at >= until:
                continue
            result, reason, measured = evaluate_rule(
                rule, row["terms"], decided_at=decided_at, request=row["request"],
            )
            planned.append((
                rule_shadow_id(rule, row["record_id"]),
                [row["record_id"]],
                {
                    "schema_version": RULE_SHADOW_SCHEMA_VERSION,
                    "rule_id": rule["rule_id"],
                    "rule_version": rule["version"],
                    "action": rule["action"],
                    "cycle_id": row["cycle_id"],
                    "instruction_id": row["instruction_id"],
                    "decided_at": _iso(decided_at),
                    "outcome": SHADOW_OUTCOMES[result],
                    "reason": reason,
                    "measured": measured,
                },
            ))
    return planned


def persist_rule_shadows(
    journal: AuditJournal,
    *,
    profile_root: Path | str,
) -> dict[str, list[str]]:
    """Append each newly supported shadow evaluation once, after every
    cycle of the pass is finalized, like ``persist_rule_checks``. Without a
    shadowed rule it reads nothing from the journal and writes nothing. An
    existing record is never rewritten; a different recomputation is a
    conflict."""
    report: dict[str, list[str]] = {"created": [], "conflicts": [], "warnings": []}
    rules, states, warnings = load_rule_context(profile_root)
    report["warnings"] = warnings
    shadowed = shadow_rules(rules, states)
    if not shadowed:
        return report
    records = journal.read()
    _append_planned(
        journal, records, planned_rule_shadows(records, shadowed),
        record_type=RULE_SHADOW_TYPE, agent=RULE_SHADOW_AGENT, report=report,
    )
    return report


# ---------------------------------------------------------------------------
# FEEDBACK ``rules`` and NEXT_RUN ``adopted_rules``
# ---------------------------------------------------------------------------

JUSTIFICATION_REQUIRED = (
    "A flagged instruction requires a justification line in the next "
    "decision: add one line to decision.rationale beginning "
    "'rule <rule_id> <cycle_id>:' that says why the exception is justified, "
    "or withdraw the instruction under Part B B7. Flags are advisory: they "
    "never refuse a cycle or block staging."
)
# What proposed.replay and proposed.shadow say; the host's FEEDBACK leaves
# it out while no rule is proposed (runtime/feedback_diet.py).
RULES_PROPOSED_MEANS = (
    "proposed.replay gives each proposed rule's private-book replay verdict "
    "(replay_supports, replay_neutral or replay_against) and the bucket of "
    "historical episodes where its predicate fired, or 'pending' when no "
    "replay exists for the rule's current version. A replay is descriptive "
    "evidence for the operator, not an approval. proposed.shadow counts, per "
    "proposed rule the Mac can evaluate, the staged instructions decided "
    "since shadow_start where the predicate would_fire, would_pass or was "
    "not_evaluable, with the latest would_fire cycle ids; "
    "'host_or_private_only' means the Mac cannot evaluate it. Shadow hits "
    "are for the operator's decision: they bind nothing and need no "
    "justification line. ")
RULES_WHAT_THIS_MEANS = (
    "approved lists the operator-approved decision rules: follow each "
    "statement when choosing and staging instructions. checked_by 'mac' "
    "means the Mac checks every staged instruction against the predicate "
    "after the cycle is accepted; 'host' means only you can apply it. "
    "proposed rules are not binding and must not be applied. "
    + RULES_PROPOSED_MEANS + "rule_lines lists, per approved rule, the newest "
    "accepted decisions carrying a 'rule <rule_id> <cycle_id>:' line and "
    "the symbol word after the colon; for host-checked rules NEXT_RUN "
    "rules_due and duties read it to tell due work from done work. "
    # R8 (#416): the rule lines and host-checked triggers, moved from
    # prompts/host-task.md (which points here).
    "If an instruction you stage falls under an approved rule, or NEXT_RUN "
    "adopted_rules lists a flagged cycle for it, add a decision.rationale "
    "line beginning 'rule <rule_id> <cycle_id>:' saying why the exception "
    "is justified, or withdraw it under B7. Host-checked rules use the same "
    "line with this run's own cycle_id, one line per name, names and status "
    "words only (PRIVATE BOOK): rule-short-put-notional-cap before staging "
    "a new short put on a NEXT_RUN risk_flags short_put_over_cap name (its "
    "premium row is calls_only); rule-assignment-plan-deadline in the next "
    "off-hours full review, or after the create in a US-session run, for "
    "each NEXT_RUN rules_due row with status due: 'rule "
    "rule-assignment-plan-deadline <cycle_id>: <SYM>' and the plan "
    "(covered call, exit trigger or reason to hold); "
    "rule-quarterly-underwater-review in the full review doing NEXT_RUN "
    "duty quarterly_underwater_review (off US hours): 'rule "
    "rule-quarterly-underwater-review <cycle_id>: <SYM> hold|repair|exit' "
    "and why for every position held over 90 days below its cost basis, or "
    "'<cycle_id>: none'."
)


def _justified(
    decisions: Sequence[tuple[str, Mapping[str, Any]]],
    rule_id: str,
    cycle_id: str,
) -> bool:
    token = f"rule {rule_id} {cycle_id}".casefold()
    started = False
    for decided_cycle, output in decisions:
        if decided_cycle == cycle_id:
            started = True
        if started and token in _text(output.get("rationale")).casefold():
            return True
    return False


def rule_lines(
    decisions: Sequence[tuple[str, Mapping[str, Any]]],
    rule_ids: Sequence[str],
) -> dict[str, list[dict[str, Any]]]:
    """Per rule id, the decisions (newest first, at most MAX_RULE_LINES)
    whose rationale carries a ``rule <rule_id> <cycle_id>:`` line: the
    deciding cycle id and the upper-cased symbol word after the colon, or
    None. One row per cycle and word."""
    wanted = {rule_id.casefold(): rule_id for rule_id in rule_ids}
    found: dict[str, list[dict[str, Any]]] = {rule_id: [] for rule_id in rule_ids}
    for cycle_id, output in reversed(decisions):
        if not cycle_id:
            continue
        for match in _RULE_LINE.finditer(_text(output.get("rationale"))):
            rule_id = wanted.get(match.group(1).casefold())
            if rule_id is None or len(found[rule_id]) >= MAX_RULE_LINES:
                continue
            word = (match.group(2) or "").rstrip(".-").upper() or None
            row = {"cycle_id": cycle_id, "underlying": word}
            if row not in found[rule_id]:
                found[rule_id].append(row)
    return {rule_id: rows for rule_id, rows in found.items() if rows}


def summarise(
    records: Sequence[Mapping[str, Any]],
    *,
    profile_root: Path | str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """The FEEDBACK ``rules`` section. Never raises."""
    try:
        return _summarise(records, profile_root=profile_root, now=now)
    except Exception as error:  # noqa: BLE001 - FEEDBACK must still be written
        return {
            "what_this_means": RULES_WHAT_THIS_MEANS,
            "approved": [],
            "proposed": {"count": 0, "rule_ids": [], "replay": [],
                         "shadow_start": RULE_SHADOW_START, "shadow": []},
            "rejected_rule_ids": [],
            "check_counts": {},
            "recent_flags": [],
            "rule_lines": {},
            "justification_required": JUSTIFICATION_REQUIRED,
            "warnings": [f"rules_summary_failed:{type(error).__name__}"],
        }


def _summarise(
    records: Sequence[Mapping[str, Any]],
    *,
    profile_root: Path | str,
    now: datetime | None,
) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    rules, states, warnings = load_rule_context(profile_root)
    verdicts, replay_warnings = load_replay_verdicts(
        Path(profile_root) / REPLAY_DIR)
    warnings = [
        *warnings,
        *replay_warnings,
        *(f"replay/{rule_id}.json: unknown_rule_id"
          for rule_id in sorted(set(verdicts) - set(rules))),
    ]
    approved = approved_rules(rules, states, now=now)
    current = {(rule["rule_id"], rule["version"]) for rule in approved}
    approved_ids = {rule["rule_id"] for rule in approved}
    proposed = sorted(
        rule_id for rule_id, state in states.items()
        if state.get("state") == "proposed"
        or (state.get("state") == "approved" and rule_id not in approved_ids)
    )
    shadow_versions = {(rule_id, rules[rule_id]["version"]) for rule_id in proposed}
    shadow_start = _aware(RULE_SHADOW_START)
    decisions: list[tuple[str, Mapping[str, Any]]] = []
    checks: list[Mapping[str, Any]] = []
    shadows: dict[str, list[Mapping[str, Any]]] = {}
    for record in records:
        if not isinstance(record, Mapping):
            continue
        payload = _mapping(record.get("payload"))
        if (
            record.get("record_type") == "cycle_stage"
            and _text(payload.get("stage_id")) == "decision"
            and isinstance(payload.get("output"), Mapping)
        ):
            decisions.append((_text(payload.get("cycle_id")), payload["output"]))
        elif (
            record.get("record_type") == RULE_CHECK_TYPE
            and (payload.get("rule_id"), payload.get("rule_version")) in current
        ):
            checks.append({**payload, "check_id": record.get("record_id")})
        elif (
            record.get("record_type") == RULE_SHADOW_TYPE
            and (payload.get("rule_id"), payload.get("rule_version"))
            in shadow_versions
        ):
            decided_at = _aware(payload.get("decided_at"))
            if decided_at is not None and decided_at >= shadow_start:
                shadows.setdefault(payload["rule_id"], []).append(payload)
    counts: dict[str, dict[str, int]] = {}
    for check in checks:
        row = counts.setdefault(check["rule_id"], {
            RESULT_PASS: 0, RESULT_FLAGGED: 0, RESULT_NOT_EVALUABLE: 0,
        })
        if check.get("result") in row:
            row[check["result"]] += 1
    flags = [
        {
            "rule_id": check["rule_id"],
            "rule_version": check.get("rule_version"),
            "cycle_id": check.get("cycle_id"),
            "instruction_id": check.get("instruction_id"),
            "decided_at": check.get("decided_at"),
            "reason": check.get("reason"),
            "measured": check.get("measured"),
            "check_id": check.get("check_id"),
            "justified": _justified(
                decisions, check["rule_id"], _text(check.get("cycle_id"))),
        }
        for check in checks if check.get("result") == RESULT_FLAGGED
    ]
    flags.reverse()
    return {
        "what_this_means": RULES_WHAT_THIS_MEANS,
        "approved": [
            {
                "rule_id": rule["rule_id"],
                "version": rule["version"],
                "statement": rule["statement"],
                "predicate": rule["predicate"]["text"],
                "action": rule["action"],
                "scope": rule["scope"],
                "approved_at": rule["approved_at"],
                "checked_by": (
                    "mac" if rule["predicate"].get("evaluator") in EVALUATORS
                    else "host"
                ),
            }
            for rule in approved
        ],
        "proposed": {
            "count": len(proposed),
            "rule_ids": proposed,
            "replay": [
                replay_status(rules[rule_id], verdicts.get(rule_id))
                for rule_id in proposed
            ],
            "shadow_start": RULE_SHADOW_START,
            "shadow": [
                shadow_status(rules[rule_id], shadows.get(rule_id, ()))
                for rule_id in proposed
            ],
        },
        "rejected_rule_ids": sorted(
            rule_id for rule_id, state in states.items()
            if state.get("state") == "rejected"
        ),
        "check_counts": counts,
        "recent_flags": flags[:MAX_RECENT_FLAGS],
        "flags_not_shown": max(0, len(flags) - MAX_RECENT_FLAGS),
        "rule_lines": rule_lines(
            decisions, [rule["rule_id"] for rule in approved]),
        "justification_required": JUSTIFICATION_REQUIRED,
        "warnings": warnings[:MAX_WARNINGS],
    }


def adopted_rules_for_work_order(feedback_rules: Any) -> list[dict[str, Any]]:
    """NEXT_RUN ``adopted_rules`` from the FEEDBACK ``rules`` section: each
    approved statement plus the flagged cycles still awaiting a
    justification line."""
    section = _mapping(feedback_rules)
    pending: dict[str, list[str]] = {}
    for flag in section.get("recent_flags") or ():
        flag = _mapping(flag)
        if flag.get("justified") is True:
            continue
        cycles = pending.setdefault(_text(flag.get("rule_id")), [])
        cycle_id = _text(flag.get("cycle_id"))
        if cycle_id and cycle_id not in cycles:
            cycles.append(cycle_id)
    rows = []
    for rule in list(section.get("approved") or ())[:MAX_ADOPTED_RULES]:
        rule = _mapping(rule)
        rule_id = _text(rule.get("rule_id"))
        if not rule_id:
            continue
        rows.append({
            "rule_id": rule_id,
            "version": rule.get("version"),
            "statement": _text(rule.get("statement"))[:MAX_STATEMENT_CHARS],
            "action": rule.get("action"),
            "approved_at": rule.get("approved_at"),
            "flagged_cycles_needing_justification":
                pending.get(rule_id, [])[:MAX_PENDING_PER_RULE],
        })
    return rows
