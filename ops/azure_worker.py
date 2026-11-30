"""Run one optional Azure research worker into an external outbox.

The non-discovery roles (``primary_frame``, ``deep_research`` and the other
``select_target`` roles) rotate mechanically over the ledger's open
questions with a sub-1K-token prompt and no evidence. Retrospective
2026-10-28 (section D, E item 4) retired that rotation: its budget goes to
the analyst panels' thesis drafts on held names (ops/analyst_schedule.py).
``main`` exits without a model call or a record for those roles unless
``--fixed-rotation`` or ``SOVEREIGN_AZURE_FIXED_ROTATION=enabled`` asks for
it. The ``discovery`` role is unchanged.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import errno
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import ssl
import subprocess
import sys
import tempfile
from typing import Any, Callable, Mapping, Sequence
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runtime.research_inbox import (
    RESEARCH_INBOX_SCHEMA_VERSION,
    load_inbox_record,
    normalize_worker_telemetry,
    safe_worker_telemetry,
    validate_inbox_record,
)
from runtime.feedback_diet import load_read_model
from ops.azure_auth import azure_cli_environment
from runtime.privacy_boundary import worker_packet_violations
from runtime.worker_research_dispositions import (
    worker_research_finalized_verdicts,
)
from runtime.worker_role_contracts import (
    ROLE_OUTPUT_CONTRACT_VERSION,
    discovery_identity_key,
    role_result_schema,
    role_result_validation_errors,
)

DEFAULT_STALE_MINUTES = 180
DEFAULT_MAX_OUTPUT_TOKENS = 8000
MAX_RETRY_OUTPUT_TOKENS = 16000
DEFAULT_TOKEN_SCOPE = "https://ai.azure.com/.default"
REASONING_EFFORTS = ("low", "medium", "high")
DEFAULT_REASONING_EFFORT = "low"
# A non-streamed Responses call returns nothing until the model finishes.
# gpt-6-astra at high reasoning effort takes about 90 s per call, so a 90 s
# socket timeout discarded most discovery and deep_research answers. Same
# bound as the analyst panel on that deployment (MODEL_TIMEOUT_SECONDS).
DEFAULT_REQUEST_TIMEOUT_SECONDS = 240
LEAD_PRIORITIES = ("primary", "normal")
# Role that discovers NEW opportunity/strategy-family leads instead of
# investigating one of the host's existing research candidates.
DISCOVERY_ROLE = "discovery"
FIXED_ROTATION_ENV = "SOVEREIGN_AZURE_FIXED_ROTATION"
MAX_DISCOVERY_LEADS = 3
MAX_DISCOVERY_EXISTING_IDENTITIES = 60
# Roles that receive bounded worker memory: their own recent proposals plus
# the host's verdict on each, so the worker can build on adopted leads
# instead of re-proposing what the host already tested and killed.
PREVIOUS_WORK_ROLES = frozenset({DISCOVERY_ROLE, "deep_research"})
MAX_PREVIOUS_WORK_ROWS = 8
MAX_PREVIOUS_WORK_TEXT_CHARS = 200
_DEFAULT_TARGET_RECORD_FIELDS = (
    "opportunity_id",
    "identity_fingerprint",
    "opportunity_state",
    "question_id",
    "question",
    "why_it_matters",
)
_DISCOVERY_TARGET_RECORD_FIELDS = (
    "question_id",
    "question",
    "why_it_matters",
    "existing_identities",
)
ROLE_INSTRUCTIONS = {
    "primary_frame": (
        "Build the strongest decision-relevant research frame."
    ),
    "evidence_map": (
        "Map the exact primary evidence needed to resolve the question."
    ),
    "adversarial_challenge": (
        "Attack the leading thesis and prioritize disconfirming evidence."
    ),
    "independent_synthesis": (
        "Form an independent synthesis of the supplied question. No peer "
        "worker output is provided, so agreements and disagreements must "
        "be empty arrays. Do not invent a peer position; put unresolved "
        "source checks in arbitration_questions."
    ),
    "deep_research": (
        "Produce a deep, multi-step investigation: chase the strongest "
        "primary evidence, reason through second-order effects, and flag "
        "where cheaper mini workers would predictably shallow-stop. Prefer "
        "questions that advance a lead in previous_work the host used; "
        "do not repeat a question the host already rejected unless new "
        "evidence addresses its rationale."
    ),
    DISCOVERY_ROLE: (
        "Find opportunities and strategy families that are NOT already in "
        "the supplied existing_identities. Propose at most "
        f"{MAX_DISCOVERY_LEADS} leads. For each lead give: "
        "instrument_or_theme, strategy_family, mechanism_or_thesis, "
        "why_now, strongest_primary_evidence, strongest_counterevidence, "
        "cheap_test (a cheap test that would validate or kill the lead), "
        "and novelty_vs_existing (explicit reasoning for why this lead's "
        "normalized instrument and strategy_family differ from every entry "
        "in existing_identities). Never propose a lead whose normalized "
        "instrument and strategy_family match an existing identity. Do "
        "not request or reference any account, position, cash, or "
        "quantity data; this worker never receives it. Do not re-propose "
        "a lead in previous_work the host rejected unless you cite new "
        "evidence addressing its rationale; build on leads it used."
    ),
}
FORBIDDEN_TARGET_KEYS = frozenset({
    "account",
    "account_id",
    "cash",
    "net_liquidation_value",
    "positions",
    "quantity",
})
SAFE_RESPONSE_STATUSES = frozenset({
    "completed",
    "failed",
    "in_progress",
    "incomplete",
    "queued",
})
SAFE_INCOMPLETE_REASONS = frozenset({
    "content_filter",
    "max_output_tokens",
})
SAFE_ERROR_MESSAGES = {
    "auth_error": "Azure authentication failed.",
    "configuration_error": "Azure worker configuration failed.",
    "model_error": "Azure/OpenAI model request failed.",
    "quota_exhausted": "Azure/OpenAI request quota was unavailable.",
}
SAFE_ERROR_DETAIL_CODES = frozenset({
    "azure_api_key_failed",
    "azure_key_vault_secret_failed",
    "azure_token_failed",
    "azure_auth_mode_invalid",
    "azure_worker_caller_result_invalid",
    "azure_worker_max_output_tokens_invalid",
    "azure_worker_reasoning_effort_invalid",
    "azure_worker_lead_priority_invalid",
    "azure_worker_role_invalid",
    "azure_worker_target_contains_private_account_data",
    "connection_closed",
    "empty_response",
    "invalid_json",
    "invalid_response_shape",
    "invalid_structured_output",
    "io_broken_pipe",
    "io_fd_exhausted",
    "io_is_directory",
    "io_no_space",
    "io_not_directory",
    "io_not_found",
    "io_permission_denied",
    "io_timed_out",
    "io_error",
    "network",
    "quota_exhausted",
    "opportunity_ledger_truncated",
})
SAFE_METADATA_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:-]{0,159}")
# Ledger text can describe the private book: holdings, position sizes, held
# strikes, contract counts, account details. The key filter above cannot see
# it, so candidates carrying such text are skipped at selection and a request
# that still carries it is refused.
_HOLDING_NOUNS = (
    r"(?:positions?|holdings?|stakes?|exposures?|obligations?|shares|stock|"
    r"options?|calls?|puts?|strikes?|contracts?|lots?|expir(?:y|ies))"
)
_UP_TO_THREE_WORDS = r"(?:[\w$.,/'-]+\s+){0,3}?"
PRIVATE_TEXT_PATTERNS = {
    "position_size": re.compile(
        r"\b\d[\d,]*(?:\.\d+)?[\s-]*(?:shares?|contracts?|lots?)\b",
        re.IGNORECASE,
    ),
    "holding": re.compile(
        r"\b(?:held|owned)\s+" + _UP_TO_THREE_WORDS + _HOLDING_NOUNS + r"\b"
        r"|\b(?:our|my|investor'?s|user'?s|client'?s|operator'?s)\s+"
        + _UP_TO_THREE_WORDS + _HOLDING_NOUNS + r"\b"
        r"|\bexisting\s+" + _UP_TO_THREE_WORDS
        + r"(?:positions?|holdings?|stakes?|exposures?|obligations?)\b"
        r"|\bwe\s+(?:hold|own|are\s+(?:long|short))\b",
        re.IGNORECASE,
    ),
    "strike_held": re.compile(
        r"\b(?:short|long|held|our|my)\s+\$?\d+(?:\.\d+)?\s*"
        r"(?:strike|c|p|calls?|puts?)\b",
        re.IGNORECASE,
    ),
    "account": re.compile(
        r"\b(?:account\s+(?:id|number|value|balance|equity)|"
        r"(?:brokerage|our|my)\s+account|net\s+liquidation|"
        r"buying\s+power|cash\s+balance|excess\s+liquidity|"
        r"margin\s+(?:balance|requirement|call)s?|cost\s+basis|"
        r"tax[- ]lots?)\b",
        re.IGNORECASE,
    ),
}


class AzureCallError(RuntimeError):
    """An HTTP error answer: its status and, when the body names one, the
    provider's error code (``invalid_json_schema``, ``content_filter``,
    ``context_length_exceeded``, ...), never its message text."""

    def __init__(
        self,
        status: str,
        *,
        http_status: int,
        telemetry: Mapping[str, Any],
        provider_code: str | None = None,
    ) -> None:
        super().__init__(status)
        self.status = status
        self.http_status = http_status
        self.telemetry = normalize_worker_telemetry(telemetry)
        self.provider_code = provider_code


# An error body is a short JSON object; read no more than this of it.
MAX_ERROR_BODY_BYTES = 65_536
_PROVIDER_CODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}")


def provider_error_code(body: bytes) -> str | None:
    """``error.code`` (and ``error.innererror.code`` as ``code:inner``) of
    an Azure/OpenAI error body, when each is a plain code word."""
    try:
        value = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return None
    error = value.get("error") if isinstance(value, Mapping) else None
    if not isinstance(error, Mapping):
        return None
    codes = []
    for candidate in (error.get("code"), (error.get("innererror") or {}).get("code")
                      if isinstance(error.get("innererror"), Mapping) else None):
        if isinstance(candidate, str) and _PROVIDER_CODE.fullmatch(candidate):
            codes.append(candidate)
    return ":".join(codes) or None


def _az_cli() -> str:
    return os.environ.get("SOVEREIGN_AZURE_CLI_BIN", "az")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def select_target(
    feedback: Mapping[str, Any],
    *,
    target_offset: int = 0,
    rotation_index: int = 0,
) -> dict[str, Any] | None:
    ledger = feedback.get("opportunity_ledger")
    if not isinstance(ledger, Mapping):
        return None
    if int(ledger.get("not_shown") or 0) != 0:
        return None
    candidates = []
    for item in ledger.get("items") or ():
        if not isinstance(item, Mapping):
            continue
        opportunity_id = _text(item.get("opportunity_id"))
        fingerprint = _text(item.get("identity_fingerprint"))
        state = _text(item.get("state"))
        research_state = item.get("research_state")
        research_state = (
            research_state
            if isinstance(research_state, Mapping)
            else {}
        )
        for question in research_state.get("missing_information") or ():
            if (
                not isinstance(question, Mapping)
                or question.get("status") != "open"
            ):
                continue
            question_id = _text(question.get("id"))
            text = _text(question.get("question"))
            if not opportunity_id or not fingerprint or not question_id or not text:
                continue
            why = _text(question.get("why_it_matters"))
            if _has_private_text([text, why]):
                continue
            candidates.append({
                "opportunity_id": opportunity_id,
                "identity_fingerprint": fingerprint,
                "opportunity_state": state,
                "question_id": question_id,
                "question": text[:1200],
                "why_it_matters": _text(
                    question.get("why_it_matters")
                )[:800],
            })
    if not candidates:
        return None
    candidates.sort(key=lambda row: (
        row["identity_fingerprint"],
        row["question_id"],
        row["opportunity_id"],
    ))
    selected_index = (target_offset + rotation_index) % len(candidates)
    selected = dict(candidates[selected_index])
    selected["candidate_count"] = len(candidates)
    selected["selection_index"] = selected_index
    selected["selection_rule"] = (
        "rotating_offset_over_lexicographically_sorted_identity_and_question"
    )
    return selected


def _ledger_identities(
    ledger: Mapping[str, Any],
) -> list[Mapping[str, Any]] | None:
    """Every current opportunity identity, or None when the projection
    omits some. FEEDBACK items stop at a fixed count; identity_index lists
    them all, so discovery keeps its full novelty list past that count."""
    index = ledger.get("identity_index")
    total = ledger.get("total")
    if isinstance(index, list) and type(total) is int and len(index) == total:
        return [row for row in index if isinstance(row, Mapping)]
    if int(ledger.get("not_shown") or 0) != 0:
        return None
    return [
        item["identity"] for item in ledger.get("items") or ()
        if isinstance(item, Mapping)
        and isinstance(item.get("identity"), Mapping)
    ]


def select_discovery_target(
    feedback: Mapping[str, Any],
    *,
    target_offset: int = 0,
    rotation_index: int = 0,
) -> dict[str, Any] | None:
    """Build an open-ended discovery target from the ledger's existing
    opportunity identities, instead of selecting one existing candidate
    the way every other role's `select_target` does."""
    ledger = feedback.get("opportunity_ledger")
    if not isinstance(ledger, Mapping):
        return None
    identities = _ledger_identities(ledger)
    if identities is None:
        return None
    existing_identities: list[dict[str, str]] = []
    seen_keys: set[str] = set()
    for identity in identities:
        instrument = _text(identity.get("instrument"))
        strategy_family = _text(identity.get("strategy_family"))
        if not instrument or not strategy_family:
            continue
        key = discovery_identity_key(instrument, strategy_family)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        existing_identities.append({
            "instrument": instrument,
            "strategy_family": strategy_family,
        })
    existing_identities.sort(
        key=lambda row: (row["instrument"], row["strategy_family"])
    )
    existing_identities = existing_identities[
        :MAX_DISCOVERY_EXISTING_IDENTITIES
    ]
    stamp = json.dumps({
        "rotation_index": rotation_index,
        "target_offset": target_offset,
        "existing_identities": existing_identities,
    }, ensure_ascii=False, sort_keys=True)
    question_id = "discovery-" + hashlib.sha256(
        stamp.encode("utf-8")
    ).hexdigest()[:32]
    return {
        "question_id": question_id,
        "question": (
            "Find up to "
            f"{MAX_DISCOVERY_LEADS} opportunities or strategy families not "
            "already present in existing_identities."
        ),
        "why_it_matters": (
            "The host's other research workers only investigate existing "
            "candidates; discovery is the only worker role that surfaces "
            "genuinely new leads for the weaker-model market scout to "
            "screen."
        ),
        "existing_identities": existing_identities,
        "candidate_count": 1,
        "selection_index": 0,
        "selection_rule": "discovery_target_from_ledger_identities",
    }


def private_text_reasons(value: Any) -> list[str]:
    text = value if isinstance(value, str) else ""
    return [
        name for name, pattern in PRIVATE_TEXT_PATTERNS.items()
        if pattern.search(text)
    ]


def _strings_in(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, Mapping):
        return [text for child in value.values() for text in _strings_in(child)]
    if isinstance(value, list):
        return [text for child in value for text in _strings_in(child)]
    return []


def _has_private_text(value: Any) -> bool:
    return any(private_text_reasons(text) for text in _strings_in(value))


def _target_has_forbidden_key(value: Any) -> bool:
    if isinstance(value, Mapping):
        return any(
            str(key).casefold() in FORBIDDEN_TARGET_KEYS
            or _target_has_forbidden_key(child)
            for key, child in value.items()
        )
    if isinstance(value, list):
        return any(_target_has_forbidden_key(child) for child in value)
    return False


def _truncate_digest(value: Any) -> str:
    text = _text(value)
    if len(text) <= MAX_PREVIOUS_WORK_TEXT_CHARS:
        return text
    return text[:MAX_PREVIOUS_WORK_TEXT_CHARS].rstrip()


def _discovery_proposal_digest(record: Mapping[str, Any]) -> str:
    result = record.get("result")
    result = result if isinstance(result, Mapping) else {}
    leads = result.get("leads")
    leads = leads if isinstance(leads, list) else []
    parts = []
    for lead in leads:
        if not isinstance(lead, Mapping):
            continue
        header = " / ".join(
            part
            for part in (
                _text(lead.get("instrument_or_theme")),
                _text(lead.get("strategy_family")),
            )
            if part
        )
        thesis = _text(lead.get("mechanism_or_thesis"))
        parts.append(f"{header}: {thesis}" if thesis else header)
    return _truncate_digest("; ".join(parts) or result.get("summary"))


def _deep_research_proposal_digest(record: Mapping[str, Any]) -> str:
    target = record.get("target")
    target = target if isinstance(target, Mapping) else {}
    result = record.get("result")
    result = result if isinstance(result, Mapping) else {}
    identifier = (
        _text(target.get("question_id"))
        or _text(target.get("opportunity_id"))
        or "question"
    )
    summary = _text(result.get("summary"))
    return _truncate_digest(f"{identifier}: {summary}" if summary else identifier)


def _previous_work_verdict(
    worker_record_id: str,
    *,
    adoption_rows: Mapping[str, Mapping[str, Any]],
) -> Any:
    row = adoption_rows.get(worker_record_id)
    if row is None:
        return "no_verdict"
    verdict = {
        "disposition": _text(row.get("disposition")),
        "rationale": _truncate_digest(row.get("rationale")),
        "evidence_cited": bool(row.get("evidence")),
    }
    revisit_condition = _truncate_digest(row.get("revisit_condition"))
    if revisit_condition:
        verdict["revisit_condition"] = revisit_condition
    return verdict


def _audit_records(profile_root: Path | str | None) -> list[dict[str, Any]]:
    if not profile_root:
        return []
    root = Path(profile_root) / "audit"
    records: list[dict[str, Any]] = []
    if not root.is_dir():
        return records
    from runtime.audit_store import AuditJournal

    paths = sorted(root.glob("*.jsonl")) + sorted(root.glob("*/*.jsonl"))
    for path in paths:
        try:
            records.extend(AuditJournal(path).read())
        except (OSError, ValueError):
            continue
    return records


def _own_worker_records(
    profile_root: Path | str | None,
    worker_id: str,
) -> list[dict[str, Any]]:
    if not profile_root or not worker_id:
        return []
    directory = Path(profile_root) / "research_inbox" / worker_id
    if not directory.is_dir():
        return []
    records = []
    for path in sorted(directory.glob("*.json")):
        try:
            record = load_inbox_record(path)
        except (OSError, ValueError):
            continue
        if record.get("status") == "completed":
            records.append(record)
    records.sort(key=lambda row: _text(row.get("observed_at")), reverse=True)
    return records[:MAX_PREVIOUS_WORK_ROWS]


def build_previous_work(
    feedback: Mapping[str, Any],
    *,
    profile_root: Path | str | None,
    worker_id: str,
    role: str,
) -> list[dict[str, Any]]:
    """Bounded memory of this worker's own recent proposals and the host's
    verdict on each, so discovery/deep_research can build on adopted leads
    instead of re-proposing what the host already tested and rejected."""
    if role not in PREVIOUS_WORK_ROLES:
        return []
    records = _own_worker_records(profile_root, worker_id)
    if not records:
        return []
    adoption_rows = worker_research_finalized_verdicts(
        _audit_records(profile_root)
    )
    if not adoption_rows:
        adoption = feedback.get("worker_research_adoption")
        adoption = adoption if isinstance(adoption, Mapping) else {}
        adoption_rows = {
            _text(row.get("worker_record_id")): row
            for row in adoption.get("recent") or ()
            if isinstance(row, Mapping) and _text(row.get("worker_record_id"))
        }
    digest_fn = (
        _discovery_proposal_digest
        if role == DISCOVERY_ROLE
        else _deep_research_proposal_digest
    )
    entries = []
    for record in records:
        record_id = _text(record.get("record_id"))
        if not record_id:
            continue
        entry = {
            "worker_record_id": record_id,
            "observed_at": _text(record.get("observed_at")),
            "proposed": digest_fn(record),
            "host_verdict": _previous_work_verdict(
                record_id, adoption_rows=adoption_rows,
            ),
        }
        if not _has_private_text(entry):
            entries.append(entry)
    return entries


def build_request(
    target: Mapping[str, Any],
    *,
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
    role: str = "primary_frame",
    reasoning_effort: str = DEFAULT_REASONING_EFFORT,
    lead_priority: str = "normal",
) -> dict[str, Any]:
    # worker_packet_violations: no attestation percentage, order count or
    # instruction term either (docs/PRIVACY_BOUNDARY.md); a worker gets
    # references and coverage words.
    if _target_has_forbidden_key(target) or worker_packet_violations(
            target) or _has_private_text([
        target.get("question"),
        target.get("why_it_matters"),
        target.get("previous_work") or [],
    ]):
        raise ValueError("azure_worker_target_contains_private_account_data")
    if max_output_tokens <= 0:
        raise ValueError("azure_worker_max_output_tokens_invalid")
    if reasoning_effort not in REASONING_EFFORTS:
        raise ValueError("azure_worker_reasoning_effort_invalid")
    role_instruction = ROLE_INSTRUCTIONS.get(role)
    if role_instruction is None:
        raise ValueError(f"azure_worker_role_invalid:{role}")
    instructions = (
        "You are an independent investment research worker with no broker "
        "access and no authority to create, modify, delete, or transmit "
        "orders. Analyze only the supplied research question. Separate "
        "durable reasoning from facts requiring fresh external evidence. "
        f"{role_instruction} Return concise strict JSON. Keep each list to "
        "the highest-value findings and avoid repeating the question."
    )
    previous_work = (
        {"previous_work": target.get("previous_work") or []}
        if role in PREVIOUS_WORK_ROLES
        else {}
    )
    if role == DISCOVERY_ROLE:
        prompt = json.dumps({
            "question_id": target.get("question_id"),
            "question": target.get("question"),
            "why_it_matters": target.get("why_it_matters"),
            "existing_identities": target.get("existing_identities"),
            **previous_work,
            **({"source_packet": target["source_packet"]}
               if target.get("source_packet") else {}),
            "task": (
                "Propose only leads whose normalized instrument and "
                "strategy_family do not match any entry in "
                "existing_identities. Do not claim current market facts "
                "without cited fresh evidence."
            ),
        }, ensure_ascii=False, sort_keys=True)
    else:
        prompt = json.dumps({
            "opportunity_id": target.get("opportunity_id"),
            "question_id": target.get("question_id"),
            "question": target.get("question"),
            "why_it_matters": target.get("why_it_matters"),
            **previous_work,
            **({"source_packet": target["source_packet"]}
               if target.get("source_packet") else {}),
            "task": (
                "Develop a bounded research frame that could change the decision. "
                "Do not claim current market facts without cited fresh evidence."
            ),
        }, ensure_ascii=False, sort_keys=True)
    return {
        "instructions": instructions,
        "input": prompt,
        "max_output_tokens": max_output_tokens,
        "reasoning": {"effort": reasoning_effort},
        "text": {
            "format": {
                "type": "json_schema",
                "name": f"sovereign_research_{role}",
                "schema": role_result_schema(role),
                "strict": True,
            },
        },
    }



def _access_token(
    subscription_id: str,
    scope: str,
) -> str:
    result = subprocess.run(
        [
            _az_cli(),
            "account",
            "get-access-token",
            "--subscription",
            subscription_id,
            "--scope",
            scope,
            "--query",
            "accessToken",
            "-o",
            "tsv",
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
        env=azure_cli_environment(),
    )
    token = result.stdout.strip()
    if result.returncode != 0 or not token:
        raise PermissionError("azure_token_failed")
    return token


def _api_key(
    subscription_id: str,
    resource_group: str,
    account_name: str,
) -> str:
    if not resource_group or not account_name:
        raise ValueError("azure_api_key_resource_required")
    result = subprocess.run(
        [
            _az_cli(),
            "cognitiveservices",
            "account",
            "keys",
            "list",
            "--subscription",
            subscription_id,
            "--resource-group",
            resource_group,
            "--name",
            account_name,
            "--query",
            "key1",
            "-o",
            "tsv",
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
        env=azure_cli_environment(),
    )
    key = result.stdout.strip()
    if result.returncode != 0 or not key:
        raise PermissionError("azure_api_key_failed")
    return key


def _key_vault_secret(
    *,
    vault_name: str,
    secret_name: str,
    subscription_id: str,
) -> str:
    if not vault_name or not secret_name or not subscription_id:
        raise ValueError("azure_key_vault_configuration_required")
    result = subprocess.run(
        [
            _az_cli(),
            "keyvault",
            "secret",
            "show",
            "--vault-name",
            vault_name,
            "--name",
            secret_name,
            "--subscription",
            subscription_id,
            "--query",
            "value",
            "-o",
            "tsv",
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
        env=azure_cli_environment(),
    )
    key = result.stdout.strip()
    if result.returncode != 0 or not key:
        raise PermissionError("azure_key_vault_secret_failed")
    return key


def _response_text(value: Mapping[str, Any]) -> str:
    parts = []
    for output in value.get("output") or ():
        if not isinstance(output, Mapping):
            continue
        for content in output.get("content") or ():
            if (
                isinstance(content, Mapping)
                and isinstance(content.get("text"), str)
            ):
                parts.append(content["text"])
    return "".join(parts).strip()


def _result_validation_errors(
    value: Any,
    *,
    role: str = "primary_frame",
    existing_identities: Sequence[Mapping[str, Any]] | None = None,
) -> list[str]:
    return role_result_validation_errors(
        value,
        role=role,
        existing_identities=existing_identities,
    )


def _parse_model_result(
    text: str,
    *,
    role: str = "primary_frame",
) -> dict[str, Any] | None:
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return None
    if _result_validation_errors(value, role=role):
        return None
    return dict(value)


def _safe_metadata_id(value: Any) -> str | None:
    text = _text(value)
    if not text or SAFE_METADATA_ID.fullmatch(text) is None:
        return None
    return text


def _safe_response_status(value: Any) -> str | None:
    text = _text(value)
    return text if text in SAFE_RESPONSE_STATUSES else None


def _safe_incomplete_reason(value: Any) -> str:
    text = _text(value)
    return text if text in SAFE_INCOMPLETE_REASONS else "unknown"


def _safe_error_detail_code(error: BaseException) -> str:
    if isinstance(error, json.JSONDecodeError):
        return "invalid_json"
    text = str(error)
    for code in SAFE_ERROR_DETAIL_CODES:
        if text == code or text.startswith(code + ":"):
            return code
        if text.startswith("model_error:" + code):
            return code
    if isinstance(error, URLError):
        return "network"
    if isinstance(error, TimeoutError):
        # Socket timeouts carry errno None, not ETIMEDOUT.
        return "io_timed_out"
    if isinstance(error, OSError):
        # Keep diagnostics useful without persisting the OS exception text,
        # which can contain usernames, local paths, or configured endpoints.
        errno_code = getattr(error, "errno", None)
        if errno_code == errno.ENOENT:
            return "io_not_found"
        if errno_code in {errno.EACCES, errno.EPERM}:
            return "io_permission_denied"
        if errno_code == errno.ENOTDIR:
            return "io_not_directory"
        if errno_code == errno.EISDIR:
            return "io_is_directory"
        if errno_code == errno.ENOSPC:
            return "io_no_space"
        if errno_code in {errno.EMFILE, errno.ENFILE}:
            return "io_fd_exhausted"
        if errno_code == getattr(errno, "ETIMEDOUT", object()):
            return "io_timed_out"
        if errno_code == errno.EPIPE:
            return "io_broken_pipe"
        return "io_error"
    return "model_error"


# The analyst panel records the same sanitized word for a failed call.
safe_error_detail_code = _safe_error_detail_code


def call_azure(
    *,
    endpoint: str,
    deployment: str,
    subscription_id: str,
    token_scope: str,
    request_body: Mapping[str, Any],
    auth_mode: str = "entra",
    resource_group: str = "",
    account_name: str = "",
    key_vault_name: str = "",
    key_secret_name: str = "",
    key_vault_subscription: str = "",
    role: str = "primary_frame",
    timeout_seconds: int = DEFAULT_REQUEST_TIMEOUT_SECONDS,
    parser: Callable[[str], dict[str, Any] | None] | None = None,
) -> tuple[
    dict[str, Any] | None,
    Mapping[str, Any],
    Mapping[str, Any],
]:
    """POST one Responses API request.

    ``parser`` replaces the role-contract parse for callers whose output
    contract is not a worker role (the Astra analyst panel)."""
    body = dict(request_body)
    body["model"] = deployment
    if auth_mode == "entra":
        headers = {
            "Authorization": (
                "Bearer "
                + _access_token(subscription_id, token_scope)
            ),
        }
    elif auth_mode == "azure_cli_key":
        headers = {
            "api-key": _api_key(
                subscription_id,
                resource_group,
                account_name,
            ),
        }
    elif auth_mode == "key_vault":
        headers = {
            "api-key": _key_vault_secret(
                vault_name=key_vault_name,
                secret_name=key_secret_name,
                subscription_id=key_vault_subscription,
            ),
        }
    else:
        raise ValueError(f"azure_auth_mode_invalid:{auth_mode}")
    headers["Content-Type"] = "application/json"
    request = Request(
        endpoint.rstrip("/") + "/openai/v1/responses",
        data=json.dumps(body).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urlopen(request, timeout=timeout_seconds) as response:
            raw = response.read()
            response_headers = response.headers
    except HTTPError as error:
        status = (
            "quota_exhausted" if error.code == 429
            else "auth_error" if error.code in {401, 403}
            else "model_error"
        )
        try:
            code = provider_error_code(error.read(MAX_ERROR_BODY_BYTES))
        except (OSError, ValueError, http.client.HTTPException):
            code = None
        raise AzureCallError(
            status,
            http_status=error.code,
            telemetry=safe_worker_telemetry(
                response_headers=error.headers,
            ),
            provider_code=code,
        ) from error
    except URLError as error:
        raise RuntimeError("model_error:network") from error
    except TimeoutError as error:
        # urllib wraps connect timeouts in URLError but lets a read timeout
        # while waiting for the model escape as a bare OSError, which the
        # worker used to record as configuration_error/io_error.
        raise RuntimeError("model_error:io_timed_out") from error
    except (ConnectionError, ssl.SSLError, http.client.HTTPException) as error:
        # The service closed the connection before or while answering
        # (RemoteDisconnected, a reset, a truncated body): a model-side
        # failure, not the Mac's configuration.
        raise RuntimeError("model_error:connection_closed") from error
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as error:
        raise RuntimeError("model_error:invalid_json") from error
    if not isinstance(value, Mapping):
        raise RuntimeError("model_error:invalid_response_shape")
    text = _response_text(value)
    if not text and value.get("status") != "incomplete":
        raise RuntimeError("model_error:empty_response")
    parse = parser or (lambda raw_text: _parse_model_result(
        raw_text, role=role,
    ))
    return (
        parse(text) if text else None,
        value,
        safe_worker_telemetry(
            response_headers=response_headers,
            response_usage=value.get("usage"),
        ),
    )


def _record_id(worker_id: str, observed_at: datetime) -> str:
    stamp = observed_at.strftime("%Y%m%dT%H%M%SZ")
    return f"{worker_id}-{stamp}"


def _write_record(outbox: Path, record: Mapping[str, Any]) -> Path:
    outbox.mkdir(parents=True, exist_ok=True)
    content = (
        json.dumps(record, indent=2, ensure_ascii=False, sort_keys=True)
        + "\n"
    ).encode("utf-8")
    errors = validate_inbox_record(record, byte_length=len(content))
    if errors:
        raise ValueError(
            "azure_worker_record_invalid:" + ",".join(errors)
        )
    target = outbox / f"{record['record_id']}.json"
    with tempfile.NamedTemporaryFile(
        dir=outbox,
        prefix=f".{target.name}.",
        delete=False,
    ) as handle:
        temp = Path(handle.name)
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp, target)
    return target


def _call_result(
    value: Any,
) -> tuple[
    dict[str, Any] | None,
    Mapping[str, Any],
    dict[str, Any],
]:
    if not isinstance(value, tuple) or len(value) not in {2, 3}:
        raise ValueError("azure_worker_caller_result_invalid")
    result, raw = value[:2]
    if result is not None and not isinstance(result, Mapping):
        raise ValueError("azure_worker_caller_result_invalid")
    if not isinstance(raw, Mapping):
        raise ValueError("azure_worker_caller_result_invalid")
    telemetry = (
        normalize_worker_telemetry(value[2])
        if len(value) == 3
        else safe_worker_telemetry(response_usage=raw.get("usage"))
    )
    return (
        dict(result) if isinstance(result, Mapping) else None,
        raw,
        telemetry,
    )


def _quality(
    attempts: Sequence[Mapping[str, Any]],
    *,
    result_schema_complete: bool | None,
) -> dict[str, Any]:
    return {
        "result_schema_complete": result_schema_complete,
        "attempt_count": len(attempts),
        "completed_attempt_count": sum(
            attempt.get("outcome") == "completed"
            for attempt in attempts
        ),
        "retried": len(attempts) > 1,
        "truncated": any(
            str(attempt.get("outcome", "")).startswith("incomplete:")
            for attempt in attempts
        ),
    }


def _request_summary(
    *,
    attempts: Sequence[Mapping[str, Any]],
    role: str,
    request_sha: str = "",
    max_output_tokens: Any = None,
) -> dict[str, Any]:
    value: dict[str, Any] = {
        "attempts": list(attempts),
        "role": role,
        "output_contract": {
            "schema_version": ROLE_OUTPUT_CONTRACT_VERSION,
            "role": role,
        },
    }
    if request_sha:
        value["sha256"] = request_sha
    if isinstance(max_output_tokens, int):
        value["max_output_tokens"] = max_output_tokens
    return value


def run_worker(
    *,
    feedback_path: Path | str,
    outbox_dir: Path | str,
    worker_id: str,
    endpoint: str,
    deployment: str,
    subscription_id: str,
    token_scope: str = DEFAULT_TOKEN_SCOPE,
    auth_mode: str = "entra",
    resource_group: str = "",
    account_name: str = "",
    key_vault_name: str = "",
    key_secret_name: str = "",
    key_vault_subscription: str = "",
    stale_minutes: int = DEFAULT_STALE_MINUTES,
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
    target_offset: int = 0,
    role: str = "primary_frame",
    reasoning_effort: str = DEFAULT_REASONING_EFFORT,
    lead_priority: str = "normal",
    profile_root: Path | str | None = None,
    target_override: Mapping[str, Any] | None = None,
    now: datetime | None = None,
    caller: Callable[
        ...,
        tuple[
            dict[str, Any] | None,
            Mapping[str, Any],
        ] | tuple[
            dict[str, Any] | None,
            Mapping[str, Any],
            Mapping[str, Any],
        ],
    ] = (
        call_azure
    ),
) -> Path:
    if lead_priority not in LEAD_PRIORITIES:
        raise ValueError("azure_worker_lead_priority_invalid")
    resolved_profile_root = (
        profile_root
        if profile_root is not None
        else Path(feedback_path).parent.parent
    )
    observed_at = now or _utc_now()
    record_id = _record_id(worker_id, observed_at)
    base = {
        "schema_version": RESEARCH_INBOX_SCHEMA_VERSION,
        "record_id": record_id,
        "worker_id": worker_id,
        "origin": "worker_attested",
        "lead_priority": lead_priority,
        "observed_at": _iso(observed_at),
        "expires_at": _iso(
            observed_at + timedelta(minutes=stale_minutes)
        ),
        "deployment": {
            "deployment": deployment,
            "subscription_id": subscription_id,
            "auth_mode": auth_mode,
        },
    }
    attempts: list[dict[str, Any]] = []
    latest_telemetry = safe_worker_telemetry()
    result_schema_complete: bool | None = None
    request_body: dict[str, Any] = {}
    request_sha = ""
    provider_code: str | None = None
    try:
        feedback = load_read_model(feedback_path)
        ledger = feedback.get("opportunity_ledger")
        if target_override is None and isinstance(ledger, Mapping) and "not_shown" in ledger:
            omitted = ledger["not_shown"]
            if type(omitted) is not int or omitted < 0:
                raise ValueError("opportunity_ledger_not_shown_invalid")
            if omitted and (
                role != DISCOVERY_ROLE or _ledger_identities(ledger) is None
            ):
                raise ValueError("opportunity_ledger_truncated")
        target = dict(target_override) if target_override is not None else (
            select_discovery_target(
                feedback,
                target_offset=target_offset,
                rotation_index=int(observed_at.timestamp() // 3600),
            )
            if role == DISCOVERY_ROLE
            else select_target(
                feedback,
                target_offset=target_offset,
                rotation_index=int(observed_at.timestamp() // 3600),
            )
        )
        if target is None:
            return _write_record(Path(outbox_dir), {
                **base,
                "status": "no_work",
                "error": {
                    "code": "no_complete_open_target",
                    "message": (
                        "No usable opportunity ledger projection was "
                        "available for discovery."
                        if role == DISCOVERY_ROLE
                        else (
                            "No complete bounded open missing-information "
                            "projection was available."
                        )
                    ),
                },
                "request": _request_summary(
                    attempts=attempts,
                    role=role,
                ),
                "quality": _quality(
                    attempts,
                    result_schema_complete=None,
                ),
                "telemetry": latest_telemetry,
            })
        if role in PREVIOUS_WORK_ROLES:
            target = {
                **target,
                "previous_work": build_previous_work(
                    feedback,
                    profile_root=resolved_profile_root,
                    worker_id=worker_id,
                    role=role,
                ),
            }
        ceilings = (
            max_output_tokens,
            min(max_output_tokens * 2, MAX_RETRY_OUTPUT_TOKENS),
        )
        result = None
        raw: Mapping[str, Any] = {}
        for attempt_number, ceiling in enumerate(dict.fromkeys(ceilings), 1):
            request_body = build_request(
                target,
                max_output_tokens=ceiling,
                role=role,
                reasoning_effort=reasoning_effort,
            )
            request_sha = hashlib.sha256(
                json.dumps(
                    request_body,
                    ensure_ascii=False,
                    sort_keys=True,
                ).encode("utf-8")
            ).hexdigest()
            attempt = {
                "attempt": attempt_number,
                "max_output_tokens": ceiling,
                "request_sha256": request_sha,
                "outcome": "unknown",
                "telemetry": safe_worker_telemetry(),
            }
            attempts.append(attempt)
            try:
                result, raw, latest_telemetry = _call_result(caller(
                    endpoint=endpoint,
                    deployment=deployment,
                    subscription_id=subscription_id,
                    token_scope=token_scope,
                    request_body=request_body,
                    auth_mode=auth_mode,
                    resource_group=resource_group,
                    account_name=account_name,
                    key_vault_name=key_vault_name,
                    key_secret_name=key_secret_name,
                    key_vault_subscription=key_vault_subscription,
                    role=role,
                ))
            except AzureCallError as error:
                latest_telemetry = error.telemetry
                attempt["outcome"] = error.status
                attempt["telemetry"] = latest_telemetry
                raise
            except PermissionError:
                attempt["outcome"] = "auth_error"
                raise
            except RuntimeError as error:
                error_status = str(error).split(":", 1)[0]
                attempt["outcome"] = (
                    error_status
                    if error_status in {
                        "quota_exhausted",
                        "auth_error",
                        "model_error",
                    }
                    else "model_error"
                )
                raise
            except OSError as error:
                # The outer handler persists a sanitized detail code. Preserve
                # it on the attempt as well instead of leaving "unknown".
                attempt["outcome"] = _safe_error_detail_code(error)
                raise
            except ValueError:
                attempt["outcome"] = "configuration_error"
                raise
            attempt["telemetry"] = latest_telemetry
            response_status = _safe_response_status(
                raw.get("status")
            ) or "completed"
            incomplete = raw.get("incomplete_details")
            incomplete = (
                incomplete
                if isinstance(incomplete, Mapping)
                else {}
            )
            reason = _safe_incomplete_reason(incomplete.get("reason"))
            validation_errors = _result_validation_errors(
                result,
                role=role,
                existing_identities=(
                    target.get("existing_identities")
                    if role == DISCOVERY_ROLE
                    else None
                ),
            )
            if (
                role == DISCOVERY_ROLE and target.get("exclude_covered_instruments")
                and isinstance(result, Mapping)
            ):
                covered = {
                    discovery_identity_key(row["instrument"], "instrument")
                    for row in target.get("existing_identities") or ()
                }
                if any(
                    discovery_identity_key(_text(lead.get("instrument_or_theme")), "instrument") in covered
                    for lead in result.get("leads") or () if isinstance(lead, Mapping)
                ):
                    validation_errors.append("covered_instrument")
            outcome = (
                f"incomplete:{reason}"
                if response_status == "incomplete"
                else (
                    "invalid_structured_output"
                    if validation_errors
                    else "completed"
                )
            )
            attempt["outcome"] = outcome
            result_schema_complete = not validation_errors
            if outcome == "completed":
                break
        else:
            raise RuntimeError(
                "model_error:"
                + str(attempts[-1]["outcome"])
            )
        response_sha = hashlib.sha256(
            json.dumps(
                raw,
                ensure_ascii=False,
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()
        return _write_record(Path(outbox_dir), {
            **base,
            "status": "completed",
            "deployment": {
                "deployment": deployment,
                "subscription_id": subscription_id,
                "auth_mode": auth_mode,
            },
            "selection": {
                "rule": target["selection_rule"],
                "index": target["selection_index"],
                "target_offset": target_offset,
                "candidate_count": target["candidate_count"],
                "projection_complete": True,
            },
            "target": {
                key: target[key]
                for key in (
                    _DISCOVERY_TARGET_RECORD_FIELDS
                    if role == DISCOVERY_ROLE
                    else _DEFAULT_TARGET_RECORD_FIELDS
                )
            },
            "request": _request_summary(
                attempts=attempts,
                role=role,
                request_sha=request_sha,
                max_output_tokens=request_body.get("max_output_tokens"),
            ),
            "result": result,
            "quality": _quality(
                attempts,
                result_schema_complete=result_schema_complete,
            ),
            "telemetry": latest_telemetry,
            "response": {
                "sha256": response_sha,
                "response_id": _safe_metadata_id(raw.get("id")),
                "model": _safe_metadata_id(raw.get("model")),
                "status": _safe_response_status(raw.get("status")),
                "usage": latest_telemetry["usage"],
            },
        })
    except AzureCallError as error:
        status = error.status
        detail_code = status
        http_status = error.http_status
        provider_code = error.provider_code
    except PermissionError as error:
        status = "auth_error"
        detail_code = _safe_error_detail_code(error)
        http_status = None
    except RuntimeError as error:
        status = (
            str(error).split(":", 1)[0]
            if str(error).split(":", 1)[0] in {
                "quota_exhausted",
                "auth_error",
                "model_error",
            }
            else "model_error"
        )
        detail_code = _safe_error_detail_code(error)
        http_status = None
    except (OSError, ValueError, json.JSONDecodeError) as error:
        status = "configuration_error"
        detail_code = _safe_error_detail_code(error)
        http_status = None
    error_record = {
        **base,
        "status": status,
        "request": _request_summary(
            attempts=attempts,
            role=role,
            request_sha=request_sha,
            max_output_tokens=request_body.get("max_output_tokens"),
        ),
        "quality": _quality(
            attempts,
            result_schema_complete=result_schema_complete,
        ),
        "telemetry": latest_telemetry,
        "error": {
            "code": status,
            "detail_code": detail_code,
            "message": SAFE_ERROR_MESSAGES[status],
        },
    }
    if http_status is not None:
        error_record["error"]["http_status"] = http_status
    if provider_code:
        error_record["error"]["provider_code"] = provider_code
    return _write_record(Path(outbox_dir), error_record)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--feedback", required=True)
    parser.add_argument("--outbox-dir", required=True)
    parser.add_argument("--worker-id", required=True)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--deployment", required=True)
    parser.add_argument("--subscription", required=True)
    parser.add_argument(
        "--token-scope",
        default=DEFAULT_TOKEN_SCOPE,
    )
    parser.add_argument(
        "--auth-mode",
        choices=("entra", "azure_cli_key", "key_vault"),
        default="entra",
    )
    parser.add_argument("--resource-group", default="")
    parser.add_argument("--account-name", default="")
    parser.add_argument("--key-vault-name", default="")
    parser.add_argument("--key-secret-name", default="")
    parser.add_argument("--key-vault-subscription", default="")
    parser.add_argument(
        "--stale-minutes",
        type=int,
        default=DEFAULT_STALE_MINUTES,
    )
    parser.add_argument(
        "--max-output-tokens",
        type=int,
        default=DEFAULT_MAX_OUTPUT_TOKENS,
    )
    parser.add_argument("--target-offset", type=int, default=0)
    parser.add_argument(
        "--role",
        choices=tuple(ROLE_INSTRUCTIONS),
        default="primary_frame",
    )
    parser.add_argument(
        "--reasoning-effort",
        choices=REASONING_EFFORTS,
        default=DEFAULT_REASONING_EFFORT,
    )
    parser.add_argument(
        "--lead-priority",
        choices=LEAD_PRIORITIES,
        default="normal",
    )
    parser.add_argument("--profile-root", default=None)
    parser.add_argument(
        "--fixed-rotation",
        action="store_true",
        help=(
            "run the retired fixed question rotation for a non-discovery "
            "role (also SOVEREIGN_AZURE_FIXED_ROTATION=enabled)"
        ),
    )
    args = parser.parse_args(
        sys.argv[1:] if argv is None else list(argv)
    )
    if args.role != DISCOVERY_ROLE and not (
        args.fixed_rotation
        or os.environ.get(FIXED_ROTATION_ENV, "").strip() == "enabled"
    ):
        print(json.dumps({
            "action": "skip",
            "reason": "fixed_rotation_retired",
            "worker_id": args.worker_id,
            "role": args.role,
            "model_calls": 0,
        }, sort_keys=True))
        return 0
    path = run_worker(
        feedback_path=args.feedback,
        outbox_dir=args.outbox_dir,
        worker_id=args.worker_id,
        endpoint=args.endpoint,
        deployment=args.deployment,
        subscription_id=args.subscription,
        token_scope=args.token_scope,
        auth_mode=args.auth_mode,
        resource_group=args.resource_group,
        account_name=args.account_name,
        key_vault_name=args.key_vault_name,
        key_secret_name=args.key_secret_name,
        key_vault_subscription=args.key_vault_subscription,
        stale_minutes=args.stale_minutes,
        max_output_tokens=args.max_output_tokens,
        target_offset=args.target_offset,
        role=args.role,
        reasoning_effort=args.reasoning_effort,
        lead_priority=args.lead_priority,
        profile_root=args.profile_root,
    )
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
