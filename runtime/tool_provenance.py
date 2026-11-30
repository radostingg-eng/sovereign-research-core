"""Bounded provenance for host-authored research and discovery results.

Hashes bind the result committed by the host to the journal. They do not prove
that a connector returned that value, and source references remain host
assertions.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Sequence
from urllib.parse import parse_qsl, urlparse

from .schema_versions import CAPTURE_HOST_INPUT_VERSIONS
from .tool_artifacts import (
    MAX_ARTIFACT_BYTES,
    canonical_json_bytes,
    content_sha256,
    iter_tool_calls,
    validate_capture,
)

PROVENANCE_REQUIRED_FROM = datetime(
    2026, 9, 17, 15, 33, 44, tzinfo=timezone.utc)
OBSERVATION_WINDOW = timedelta(hours=48)
PROVENANCE_FIELDS = frozenset({
    "result_origin",
    "observed_at",
    "source_refs",
})
V4_PROVENANCE_FIELDS = PROVENANCE_FIELDS | {
    "capture",
    "web_sources",
}
SOURCE_REF_FIELDS = frozenset({"kind", "value"})
WEB_SOURCE_FIELDS = frozenset({
    "url",
    "title",
    "published_at",
    "retrieved_at",
})
WEB_SOURCE_V2_FIELDS = WEB_SOURCE_FIELDS | {
    "excerpt",
    "excerpt_sha256",
    "reconstruction_status",
}
RESULT_ORIGINS = frozenset({
    "connector_response", "host_summary", "host_attestation",
})
TOOL_PROVENANCE_INDEX_SCHEMA_VERSION = 2
SUPPORTED_TOOL_PROVENANCE_INDEX_SCHEMA_VERSIONS = frozenset({2})
EXPLICIT_TOOL_CALL_ID_WRITER_FROM = datetime(
    2026, 9, 18, 21, 2, tzinfo=timezone.utc,
)
STABLE_LOCATOR_KINDS = frozenset({
    "url",
    "uri",
    "link",
    "response_id",
    "document_id",
    "accession_id",
})
_UNSAFE_URL_QUERY_KEYS = frozenset({
    "access_token",
    "token",
    "api_key",
    "apikey",
    "sig",
    "signature",
    "auth",
    "password",
    "secret",
    "account",
    "account_id",
})
MAX_PROVENANCE_FUTURE_SKEW = timedelta(minutes=5)


def _timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(
            value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed


def provenance_required(cycle_as_of: Any) -> bool:
    observed = _timestamp(cycle_as_of)
    return observed is not None and observed >= PROVENANCE_REQUIRED_FROM


def canonical_result_hash(result: Any) -> str:
    encoded = json.dumps(
        result,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def result_hash_for_call(
    data: Mapping[str, Any],
    call: Mapping[str, Any],
) -> str:
    """Hash one result using the storage contract for its writer era."""
    provenance = call.get("provenance")
    if (
        data.get("host_input_schema_version") in CAPTURE_HOST_INPUT_VERSIONS
        and isinstance(provenance, Mapping)
        and provenance.get("result_origin") == "connector_response"
    ):
        return content_sha256(canonical_json_bytes(call.get("result")))
    return canonical_result_hash(call.get("result"))


def machine_witnessed(row: Mapping[str, Any]) -> bool:
    origin = row.get("result_origin")
    capture_origin = row.get("capture_origin")
    if origin == "connector_response":
        return capture_origin in {None, "direct_connector_response"}
    if origin == "host_attestation":
        return capture_origin in {None, "host_attestation"}
    return False


def validate_tool_call_id_consistency(
    data: Mapping[str, Any],
) -> list[str]:
    """Allow repeated references only when they describe one exact call."""
    observed: dict[str, bytes] = {}
    errors = []
    for descriptor in iter_tool_calls(data):
        call = descriptor["call"]
        call_id = call.get("tool_call_id")
        if not isinstance(call_id, str) or not call_id.strip():
            continue
        call_id = call_id.strip()
        try:
            encoded = canonical_json_bytes(call)
        except (TypeError, ValueError):
            continue
        previous = observed.get(call_id)
        if previous is not None and previous != encoded:
            errors.append(f"tool_call_id_conflict:{call_id}")
        else:
            observed[call_id] = encoded
    return sorted(set(errors))


def validate_tool_call_provenance(
    call: Mapping[str, Any],
    *,
    cycle_as_of: Any,
    schema_version: int | None = None,
    validation_now: datetime | None = None,
) -> list[str]:
    """Validate a flexible provenance envelope before cycle execution."""
    problems = []
    provenance = call.get("provenance")
    if not isinstance(provenance, Mapping):
        return ["provenance_missing"]
    expected_provenance = (
        V4_PROVENANCE_FIELDS
        if schema_version in CAPTURE_HOST_INPUT_VERSIONS
        else PROVENANCE_FIELDS
    )
    if set(provenance) - expected_provenance:
        problems.append("provenance_unexpected_fields")
    if schema_version in CAPTURE_HOST_INPUT_VERSIONS and set(provenance) != expected_provenance:
        problems.append("provenance_v4_fields")
    origin = provenance.get("result_origin")
    if origin not in RESULT_ORIGINS:
        problems.append("result_origin_invalid")

    observed_at = provenance.get("observed_at")
    if observed_at is None or observed_at == "":
        problems.append("observed_at_missing")
        observed = None
    elif not isinstance(observed_at, str):
        problems.append("observed_at_not_string")
        observed = None
    else:
        observed = _timestamp(observed_at)
        if observed is None:
            problems.append("observed_at_timezone_required")
    cycle_time = _timestamp(cycle_as_of)
    if observed is not None and cycle_time is not None:
        if abs(observed - cycle_time) > OBSERVATION_WINDOW:
            problems.append("observed_at_outside_cycle_window")
    if (
        schema_version in CAPTURE_HOST_INPUT_VERSIONS
        and observed is not None
    ):
        now = validation_now or datetime.now(timezone.utc)
        if observed > now and (cycle_time is None or observed > cycle_time):
            problems.append("observed_at_in_future")

    refs = provenance.get("source_refs")
    stable_locator_found = False
    if not isinstance(refs, list):
        problems.append("source_refs_not_list")
        refs = []
    elif len(refs) > 10:
        problems.append("source_refs_too_many")
    seen = set()
    for index, ref in enumerate(refs):
        if not isinstance(ref, Mapping):
            problems.append(f"source_ref_{index}_not_object")
            continue
        if set(ref) - SOURCE_REF_FIELDS:
            problems.append(f"source_ref_{index}_unexpected_fields")
        raw_kind = ref.get("kind")
        raw_value = ref.get("value")
        kind = raw_kind.strip() if isinstance(raw_kind, str) else ""
        value = raw_value.strip() if isinstance(raw_value, str) else ""
        if raw_kind is not None and not isinstance(raw_kind, str):
            problems.append(f"source_ref_{index}_kind_not_string")
        elif not kind:
            problems.append(f"source_ref_{index}_kind_missing")
        if raw_value is not None and not isinstance(raw_value, str):
            problems.append(f"source_ref_{index}_value_not_string")
        elif not value:
            problems.append(f"source_ref_{index}_value_missing")
        elif len(value) > 1000:
            problems.append(f"source_ref_{index}_value_too_long")
        normalized = (kind.casefold(), value)
        if kind and value and normalized in seen:
            problems.append(f"source_ref_{index}_duplicate")
        seen.add(normalized)
        normalized_kind = kind.casefold()
        if normalized_kind in STABLE_LOCATOR_KINDS and value:
            stable_locator_found = True
        if normalized_kind in {"url", "link"} and value:
            parsed = urlparse(value)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                problems.append(f"source_ref_{index}_url_invalid")
        if normalized_kind == "uri" and value:
            if not urlparse(value).scheme:
                problems.append(f"source_ref_{index}_uri_invalid")

    result = call.get("result")
    if origin == "host_summary":
        if not isinstance(result, str) or not result.strip():
            problems.append("host_summary_result_not_nonempty_string")
        if not stable_locator_found:
            problems.append("host_summary_stable_ref_required")
    elif origin == "connector_response":
        if not isinstance(result, (Mapping, list)) and not stable_locator_found:
            problems.append("scalar_connector_stable_ref_required")
    elif origin == "host_attestation":
        if not isinstance(result, Mapping):
            problems.append("attestation_result_not_object")
    try:
        canonical_result_hash(result)
    except (TypeError, ValueError):
        problems.append("result_not_canonical_json")

    if schema_version in CAPTURE_HOST_INPUT_VERSIONS:
        call_id = call.get("tool_call_id")
        if not isinstance(call_id, str) or not call_id.strip():
            problems.append("tool_call_id_required")
        kind = call.get("kind")
        if not isinstance(kind, str) or not kind.strip():
            problems.append("tool_call_kind_required")
        request = call.get("call")
        if not isinstance(request, Mapping):
            problems.append("call_not_object")
        else:
            if set(request) != {"action", "arguments"}:
                problems.append("call_fields")
            action = request.get("action")
            if not isinstance(action, str) or not action.strip():
                problems.append("call_action_required")
            arguments = request.get("arguments")
            if arguments is not None and not isinstance(arguments, Mapping):
                problems.append("call_arguments_invalid")
            try:
                canonical_result_hash(request)
            except (TypeError, ValueError):
                problems.append("call_not_canonical_json")
        if origin == "connector_response" and isinstance(result, str):
            problems.append("connector_result_string_invalid")
        if origin == "connector_response":
            try:
                artifact_size = len(canonical_json_bytes(result))
            except (TypeError, ValueError):
                artifact_size = 0
            if artifact_size > MAX_ARTIFACT_BYTES:
                problems.append("capture_artifact_too_large")
        problems.extend(validate_capture(
            result,
            provenance.get("capture"),
            result_origin=origin,
            request=request if isinstance(request, Mapping) else None,
        ))
        problems.extend(_validate_web_sources(
            provenance.get("web_sources"),
            refs=refs,
            validation_now=validation_now,
            capture_version=(
                provenance.get("capture", {}).get("schema_version")
                if isinstance(provenance.get("capture"), Mapping)
                else None
            ),
        ))
    return sorted(set(problems))


def _validate_web_sources(
    value: Any,
    *,
    refs: Sequence[Mapping[str, Any]],
    validation_now: datetime | None,
    capture_version: int | None = None,
) -> list[str]:
    if not isinstance(value, list):
        return ["web_sources_not_list"]
    if len(value) > 10:
        return ["web_sources_too_many"]
    errors = []
    url_refs = {
        str(ref.get("value", "")).strip()
        for ref in refs
        if isinstance(ref, Mapping)
        and str(ref.get("kind", "")).strip().casefold() in {"url", "link"}
    }
    urls = set()
    now = validation_now or datetime.now(timezone.utc)
    excerpt_total = 0
    for index, row in enumerate(value):
        prefix = f"web_source_{index}"
        if not isinstance(row, Mapping):
            errors.append(f"{prefix}_not_object")
            continue
        expected_fields = (
            WEB_SOURCE_V2_FIELDS
            if capture_version == 2
            else WEB_SOURCE_FIELDS
        )
        if set(row) != expected_fields:
            errors.append(f"{prefix}_fields")
        url = row.get("url")
        if not isinstance(url, str) or not url.strip():
            errors.append(f"{prefix}_url")
            continue
        url = url.strip()
        parsed = urlparse(url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
        ):
            errors.append(f"{prefix}_url")
        if parsed.username is not None or parsed.password is not None:
            errors.append(f"{prefix}_url_credentials")
        query_keys = {
            key.casefold()
            for key, _ in parse_qsl(parsed.query, keep_blank_values=True)
        }
        if query_keys & _UNSAFE_URL_QUERY_KEYS:
            errors.append(f"{prefix}_url_sensitive_query")
        if url in urls:
            errors.append(f"{prefix}_duplicate")
        urls.add(url)
        title = row.get("title")
        if not isinstance(title, str) or not title.strip():
            errors.append(f"{prefix}_title")
        retrieved = _timestamp(row.get("retrieved_at"))
        if retrieved is None:
            errors.append(f"{prefix}_retrieved_at")
        elif retrieved > now + MAX_PROVENANCE_FUTURE_SKEW:
            errors.append(f"{prefix}_retrieved_at_future")
        published_value = row.get("published_at")
        published = (
            None
            if published_value is None
            else _timestamp(published_value)
        )
        if published_value is not None and published is None:
            errors.append(f"{prefix}_published_at")
        if (
            published is not None
            and retrieved is not None
            and published > retrieved
        ):
            errors.append(f"{prefix}_publication_after_retrieval")
        if capture_version == 2:
            status = row.get("reconstruction_status")
            excerpt = row.get("excerpt")
            excerpt_hash = row.get("excerpt_sha256")
            if status not in {
                "bounded_source_excerpt",
                "locator_only",
                "exact_response",
            }:
                errors.append(f"{prefix}_reconstruction_status")
            if status == "locator_only":
                if excerpt is not None or excerpt_hash is not None:
                    errors.append(f"{prefix}_locator_has_excerpt")
            elif status == "bounded_source_excerpt":
                if (
                    not isinstance(excerpt, str)
                    or not excerpt.strip()
                    or len(excerpt) > 500
                ):
                    errors.append(f"{prefix}_excerpt")
                else:
                    excerpt_total += len(excerpt)
                    expected_hash = hashlib.sha256(
                        excerpt.encode("utf-8")
                    ).hexdigest()
                    if excerpt_hash != expected_hash:
                        errors.append(f"{prefix}_excerpt_sha256")
            elif status == "exact_response":
                if excerpt is not None or excerpt_hash is not None:
                    errors.append(f"{prefix}_exact_has_excerpt")
            if isinstance(excerpt, str) and re.search(
                r"(?:gh[pousr]_[A-Za-z0-9]{20,}|"
                r"sk-[A-Za-z0-9_-]{16,}|AKIA[0-9A-Z]{16})",
                excerpt,
            ):
                errors.append(f"{prefix}_excerpt_credential")
    if excerpt_total > 2000:
        errors.append("web_sources_excerpt_total_too_large")
    if urls != url_refs:
        errors.append("web_sources_url_refs_mismatch")
    return sorted(set(errors))


def build_tool_provenance_index(
    data: Mapping[str, Any],
    *,
    cycle_id: str,
    artifact_specs: Mapping[
        tuple[str, int, int], Mapping[str, Any]
    ] | None = None,
) -> dict[str, Any]:
    """Build the fully validated post-receipt index."""
    rows = []
    version = data.get("host_input_schema_version")
    specs = artifact_specs or {}
    for descriptor in iter_tool_calls(data):
        call = descriptor["call"]
        provenance = call.get("provenance")
        if not isinstance(provenance, Mapping):
            raise ValueError("tool_provenance_missing_after_validation")
        refs = provenance.get("source_refs")
        if not isinstance(refs, list):
            raise ValueError("tool_source_refs_invalid_after_validation")
        call_id = call.get("tool_call_id")
        if not isinstance(call_id, str) or not call_id.strip():
            call_id = (
                f"research:{descriptor['research_index']}:"
                f"{descriptor['call_index']}"
            )
        row = {
            "scope": descriptor["scope"],
            "tool_call_id": call_id,
            "research_index": descriptor["research_index"],
            "call_index": descriptor["call_index"],
            "specialist_stage_id": descriptor["specialist_stage_id"],
            "tool": call.get("tool"),
            "result_origin": provenance.get("result_origin"),
            "observed_at": provenance.get("observed_at"),
            "source_refs": [
                {
                    "kind": str(ref.get("kind", "")).strip(),
                    "value": str(ref.get("value", "")).strip(),
                }
                for ref in refs
                if isinstance(ref, Mapping)
            ],
            "result_sha256": result_hash_for_call(data, call),
        }
        if version in CAPTURE_HOST_INPUT_VERSIONS:
            request = call.get("call")
            capture = provenance.get("capture")
            capture = capture if isinstance(capture, Mapping) else {}
            key = (
                descriptor["scope"],
                descriptor["research_index"],
                descriptor["call_index"],
            )
            spec = specs.get(key)
            if provenance.get("result_origin") == "connector_response":
                if not isinstance(spec, Mapping):
                    raise ValueError(
                        f"tool_artifact_spec_missing:{call_id}"
                    )
                row["result_sha256"] = spec["result_sha256"]
                artifact_ref = spec["artifact_ref"]
                artifact_bytes = spec["artifact_byte_length"]
            else:
                artifact_ref = None
                artifact_bytes = 0
            row.update({
                "action": request.get("action"),
                "request_sha256": canonical_result_hash(request),
                "interpretation_ref": descriptor["interpretation_ref"],
                "capture_representation": capture.get("representation"),
                "redaction_count": len(capture.get("redactions") or ()),
                "web_source_count": len(
                    provenance.get("web_sources") or ()),
                "artifact_ref": artifact_ref,
                "artifact_byte_length": artifact_bytes,
            })
            if capture.get("schema_version") == 2:
                row.update({
                    "capture_origin": capture.get("capture_origin"),
                    "reconstruction_status": capture.get(
                        "reconstruction_status"),
                    "request_redaction_count": len(
                        capture.get("request_redactions") or ()),
                    "source_excerpt_count": sum(
                        bool(source.get("excerpt"))
                        for source in provenance.get("web_sources") or ()
                        if isinstance(source, Mapping)
                    ),
                })
            if descriptor["scope"] == "evidence":
                projection = descriptor.get("projection")
                projection = (
                    projection
                    if isinstance(projection, Mapping)
                    else {}
                )
                row.update({
                    "producer": descriptor.get("producer"),
                    "projection_extractor": projection.get(
                        "extractor"),
                    "projection_bindings": list(
                        projection.get("bindings") or ()
                    ),
                })
        rows.append(row)
    payload = {
        "schema_version": TOOL_PROVENANCE_INDEX_SCHEMA_VERSION,
        "cycle_id": cycle_id,
        "calls": rows,
    }
    if data.get("evidence_coverage_schema_version") == 1:
        from .evidence_coverage import evidence_coverage_summary

        payload["evidence_coverage"] = evidence_coverage_summary(data)
    return payload


def resolve_tool_call(
    data: Mapping[str, Any],
    tool_call_id: str,
) -> tuple[Mapping[str, Any], Mapping[str, Any]] | None:
    """Return validated index metadata and the corresponding raw call."""
    matches = []
    for descriptor in iter_tool_calls(data):
        call = descriptor["call"]
        candidate = call.get("tool_call_id")
        if not isinstance(candidate, str) or not candidate.strip():
            candidate = (
                f"research:{descriptor['research_index']}:"
                f"{descriptor['call_index']}"
            )
        if candidate != tool_call_id:
            continue
        matches.append((descriptor, call, candidate))
    if not matches:
        return None
    canonical = None
    for _descriptor, call, _candidate in matches:
        try:
            encoded = canonical_json_bytes(call)
        except (TypeError, ValueError):
            return None
        if canonical is None:
            canonical = encoded
        elif canonical != encoded:
            raise ValueError(f"tool_call_id_conflict:{tool_call_id}")
    descriptor, call, candidate = matches[0]
    provenance = call.get("provenance")
    if not isinstance(provenance, Mapping):
        return None
    row = {
        "scope": descriptor["scope"],
        "tool_call_id": candidate,
        "research_index": descriptor["research_index"],
        "call_index": descriptor["call_index"],
        "specialist_stage_id": descriptor["specialist_stage_id"],
        "tool": call.get("tool"),
        "result_origin": provenance.get("result_origin"),
        "observed_at": provenance.get("observed_at"),
        "source_refs": provenance.get("source_refs"),
        "result_sha256": result_hash_for_call(data, call),
    }
    capture = provenance.get("capture")
    if isinstance(capture, Mapping):
        row["capture_origin"] = capture.get("capture_origin")
        row["reconstruction_status"] = capture.get(
            "reconstruction_status")
    return row, call


def _validate_index_payload(payload: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    allowed_payload_fields = {
        frozenset({"cycle_id", "calls"}),
        frozenset({"schema_version", "cycle_id", "calls"}),
        frozenset({
            "schema_version",
            "cycle_id",
            "calls",
            "evidence_coverage",
        }),
    }
    if frozenset(payload) not in allowed_payload_fields:
        raise ValueError("tool_provenance_record_invalid:payload_fields")
    if (
        "schema_version" in payload
        and payload.get("schema_version")
        not in SUPPORTED_TOOL_PROVENANCE_INDEX_SCHEMA_VERSIONS
    ):
        raise ValueError("tool_provenance_record_invalid:schema_version")
    if not isinstance(payload.get("cycle_id"), str) or not payload["cycle_id"]:
        raise ValueError("tool_provenance_record_invalid:cycle_id")
    calls = payload.get("calls")
    if not isinstance(calls, list):
        raise ValueError("tool_provenance_record_invalid:calls")
    legacy_required = {
        "research_index",
        "call_index",
        "specialist_stage_id",
        "tool",
        "result_origin",
        "observed_at",
        "source_refs",
        "result_sha256",
    }
    current_required = legacy_required | {"scope", "tool_call_id"}
    capture_required = current_required | {
        "action",
        "request_sha256",
        "interpretation_ref",
        "capture_representation",
        "redaction_count",
        "web_source_count",
        "artifact_ref",
        "artifact_byte_length",
    }
    evidence_required = capture_required | {
        "producer",
        "projection_extractor",
        "projection_bindings",
    }
    capture_v2_required = capture_required | {
        "capture_origin",
        "reconstruction_status",
        "request_redaction_count",
        "source_excerpt_count",
    }
    evidence_v2_required = evidence_required | (
        capture_v2_required - capture_required
    )
    for index, row in enumerate(calls):
        prefix = f"tool_provenance_record_invalid:call_{index}"
        if (
            not isinstance(row, Mapping)
            or set(row) not in (
                legacy_required,
                current_required,
                capture_required,
                evidence_required,
                capture_v2_required,
                evidence_v2_required,
            )
        ):
            raise ValueError(f"{prefix}_fields")
        if "scope" in row and row["scope"] not in {
            "research", "market_scout", "evidence",
        }:
            raise ValueError(f"{prefix}_scope")
        if "tool_call_id" in row and (
            not isinstance(row["tool_call_id"], str)
            or not row["tool_call_id"].strip()
        ):
            raise ValueError(f"{prefix}_tool_call_id")
        if (
            not isinstance(row["research_index"], int)
            or isinstance(row["research_index"], bool)
            or row["research_index"] < 0
            or not isinstance(row["call_index"], int)
            or isinstance(row["call_index"], bool)
            or row["call_index"] < 0
        ):
            raise ValueError(f"{prefix}_coordinates")
        if not isinstance(row["tool"], str) or not row["tool"].strip():
            raise ValueError(f"{prefix}_tool")
        # Focused host work (#515) runs research without a specialist
        # stage, so its research calls carry null (qqqq3, 2026-10-21).
        focused_research = (
            row.get("scope") == "research"
            and row["specialist_stage_id"] is None
        )
        if not focused_research and (
            not isinstance(row["specialist_stage_id"], str)
            or not row["specialist_stage_id"].strip()
        ):
            raise ValueError(f"{prefix}_specialist_stage_id")
        if row["result_origin"] not in RESULT_ORIGINS:
            raise ValueError(f"{prefix}_result_origin")
        if _timestamp(row["observed_at"]) is None:
            raise ValueError(f"{prefix}_observed_at")
        if (
            not isinstance(row["result_sha256"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", row["result_sha256"])
        ):
            raise ValueError(f"{prefix}_result_sha256")
        if set(row) in (
            capture_required,
            evidence_required,
            capture_v2_required,
            evidence_v2_required,
        ):
            if (
                not isinstance(row["action"], str)
                or not row["action"].strip()
            ):
                raise ValueError(f"{prefix}_action")
            if (
                not isinstance(row["request_sha256"], str)
                or not re.fullmatch(
                    r"[0-9a-f]{64}",
                    row["request_sha256"],
                )
            ):
                raise ValueError(f"{prefix}_request_sha256")
            if (
                not isinstance(row["interpretation_ref"], str)
                or not row["interpretation_ref"].strip()
            ):
                raise ValueError(f"{prefix}_interpretation_ref")
            if row["capture_representation"] not in {
                "canonical_response",
                "redacted_canonical_response",
                "host_summary_no_response",
                "host_attestation_response",
            }:
                raise ValueError(f"{prefix}_capture_representation")
            for field in (
                "redaction_count",
                "web_source_count",
                "artifact_byte_length",
            ):
                if (
                    not isinstance(row[field], int)
                    or isinstance(row[field], bool)
                    or row[field] < 0
                ):
                    raise ValueError(f"{prefix}_{field}")
            if row["result_origin"] == "connector_response":
                if (
                    not isinstance(row["artifact_ref"], str)
                    or not row["artifact_ref"].strip()
                    or row["artifact_byte_length"] <= 0
                ):
                    raise ValueError(f"{prefix}_artifact")
            elif (
                row["artifact_ref"] is not None
                or row["artifact_byte_length"] != 0
            ):
                raise ValueError(f"{prefix}_host_summary_artifact")
        if set(row) in (evidence_required, evidence_v2_required):
            if row["scope"] != "evidence":
                raise ValueError(f"{prefix}_evidence_scope")
            if row["producer"] not in {
                "portfolio",
                "saved_instructions",
                "account_orders",
                "account_trades",
                "market_sessions",
            }:
                raise ValueError(f"{prefix}_producer")
            if row["projection_extractor"] not in {
                None,
                "json_pointer_v1",
            }:
                raise ValueError(f"{prefix}_projection_extractor")
            if not isinstance(row["projection_bindings"], list):
                raise ValueError(f"{prefix}_projection_bindings")
        if set(row) in (capture_v2_required, evidence_v2_required):
            if row["capture_origin"] not in {
                "direct_connector_response",
                "host_transcribed_response",
                "host_summary",
                "host_attestation",
            }:
                raise ValueError(f"{prefix}_capture_origin")
            if row["reconstruction_status"] not in {
                "exact_response",
                "bounded_source_excerpt",
                "locator_only",
                "host_attestation_exact",
            }:
                raise ValueError(f"{prefix}_reconstruction_status")
            for field in (
                "request_redaction_count",
                "source_excerpt_count",
            ):
                if (
                    not isinstance(row[field], int)
                    or isinstance(row[field], bool)
                    or row[field] < 0
                ):
                    raise ValueError(f"{prefix}_{field}")
        refs = row["source_refs"]
        if not isinstance(refs, list) or len(refs) > 10:
            raise ValueError(f"{prefix}_source_refs")
        for ref_index, ref in enumerate(refs):
            if (
                not isinstance(ref, Mapping)
                or set(ref) != SOURCE_REF_FIELDS
                or not isinstance(ref["kind"], str)
                or not ref["kind"].strip()
                or not isinstance(ref["value"], str)
                or not ref["value"].strip()
            ):
                raise ValueError(
                    f"{prefix}_source_ref_{ref_index}")
    coverage = payload.get("evidence_coverage")
    if coverage is not None:
        if (
            not isinstance(coverage, Mapping)
            or coverage.get("schema_version") != 1
            or not isinstance(coverage.get("required_producers"), list)
            or not isinstance(coverage.get("captured_producers"), list)
            or not isinstance(coverage.get("missing_producers"), list)
            or not isinstance(coverage.get("producer_call_ids"), Mapping)
        ):
            raise ValueError(
                "tool_provenance_record_invalid:evidence_coverage"
            )
    return calls


def persisted_tool_provenance_errors(
    data: Mapping[str, Any],
    payload: Mapping[str, Any],
    *,
    cycle_id: str | None = None,
    recorded_at: Any = None,
    artifact_specs: Mapping[
        tuple[str, int, int], Mapping[str, Any]
    ] | None = None,
) -> list[str]:
    """Verify an immutable index using only fields its writer persisted."""
    try:
        calls = _validate_index_payload(payload)
    except ValueError as error:
        return [str(error)]
    expected_cycle_id = (
        cycle_id
        if cycle_id is not None
        else str(data.get("cycle_id", "")).strip()
    )
    if payload.get("cycle_id") != expected_cycle_id:
        return ["tool_provenance_cycle_id_mismatch"]
    if "evidence_coverage" in payload:
        from .evidence_coverage import evidence_coverage_summary

        if payload["evidence_coverage"] != evidence_coverage_summary(data):
            return ["tool_provenance_evidence_coverage_mismatch"]

    descriptors = {
        (
            descriptor["scope"],
            descriptor["research_index"],
            descriptor["call_index"],
        ): descriptor
        for descriptor in iter_tool_calls(data)
    }
    scoped = any("scope" in row for row in calls)
    expected_coordinates = {
        coordinates
        for coordinates in descriptors
        if scoped or coordinates[0] == "research"
    }
    observed_coordinates: set[tuple[str, int, int]] = set()
    errors: list[str] = []
    specs = artifact_specs or {}
    recorded = _timestamp(recorded_at)

    for index, row in enumerate(calls):
        scope = str(row.get("scope", "research"))
        coordinates = (
            scope,
            row["research_index"],
            row["call_index"],
        )
        descriptor = descriptors.get(coordinates)
        if descriptor is None:
            errors.append(f"call_{index}:coordinates")
            continue
        if coordinates in observed_coordinates:
            errors.append(f"call_{index}:duplicate_coordinates")
        observed_coordinates.add(coordinates)
        call = descriptor["call"]
        provenance = call.get("provenance")
        if not isinstance(provenance, Mapping):
            errors.append(f"call_{index}:provenance")
            continue
        refs = provenance.get("source_refs")
        expected_refs = [
            {
                "kind": str(ref.get("kind", "")).strip(),
                "value": str(ref.get("value", "")).strip(),
            }
            for ref in refs or ()
            if isinstance(ref, Mapping)
        ]
        expected = {
            "research_index": descriptor["research_index"],
            "call_index": descriptor["call_index"],
            "specialist_stage_id": descriptor["specialist_stage_id"],
            "tool": call.get("tool"),
            "result_origin": provenance.get("result_origin"),
            "observed_at": provenance.get("observed_at"),
            "source_refs": expected_refs,
            "result_sha256": canonical_result_hash(call.get("result")),
        }
        if "scope" in row:
            expected["scope"] = descriptor["scope"]
        if "tool_call_id" in row:
            explicit = call.get("tool_call_id")
            coordinate_id = (
                f"research:{descriptor['research_index']}:"
                f"{descriptor['call_index']}"
            )
            aliases = set()
            if isinstance(explicit, str) and explicit.strip():
                aliases.add(explicit.strip())
                if (
                    recorded is not None
                    and recorded < EXPLICIT_TOOL_CALL_ID_WRITER_FROM
                ):
                    aliases.add(coordinate_id)
            else:
                aliases.add(coordinate_id)
            if row["tool_call_id"] not in aliases:
                errors.append(f"call_{index}:tool_call_id")
        if "artifact_ref" in row:
            spec = specs.get(coordinates)
            if (
                provenance.get("result_origin") == "connector_response"
                and not isinstance(spec, Mapping)
            ):
                errors.append(f"call_{index}:artifact_spec")
                continue
            request = call.get("call")
            if not isinstance(request, Mapping):
                errors.append(f"call_{index}:request")
                continue
            capture = provenance.get("capture")
            capture = capture if isinstance(capture, Mapping) else {}
            expected.update({
                "action": request.get("action"),
                "request_sha256": canonical_result_hash(request),
                "interpretation_ref": descriptor["interpretation_ref"],
                "capture_representation": capture.get("representation"),
                "redaction_count": len(capture.get("redactions") or ()),
                "web_source_count": len(
                    provenance.get("web_sources") or ()),
                "artifact_ref": (
                    spec.get("artifact_ref")
                    if isinstance(spec, Mapping)
                    else None
                ),
                "artifact_byte_length": (
                    spec.get("artifact_byte_length")
                    if isinstance(spec, Mapping)
                    else 0
                ),
                "result_sha256": (
                    spec.get("result_sha256")
                    if isinstance(spec, Mapping)
                    else expected["result_sha256"]
                ),
            })
            if "capture_origin" in row:
                expected.update({
                    "capture_origin": capture.get("capture_origin"),
                    "reconstruction_status": capture.get(
                        "reconstruction_status"),
                    "request_redaction_count": len(
                        capture.get("request_redactions") or ()),
                    "source_excerpt_count": sum(
                        bool(source.get("excerpt"))
                        for source in provenance.get("web_sources") or ()
                        if isinstance(source, Mapping)
                    ),
                })
        if "producer" in row:
            projection = descriptor.get("projection")
            projection = (
                projection
                if isinstance(projection, Mapping)
                else {}
            )
            expected.update({
                "producer": descriptor.get("producer"),
                "projection_extractor": projection.get("extractor"),
                "projection_bindings": list(
                    projection.get("bindings") or ()
                ),
            })
        for field in row:
            if field == "tool_call_id":
                continue
            if field not in expected or row.get(field) != expected.get(field):
                errors.append(f"call_{index}:{field}")

    for coordinates in sorted(expected_coordinates - observed_coordinates):
        errors.append(
            "missing_call:"
            f"{coordinates[0]}:{coordinates[1]}:{coordinates[2]}"
        )
    return sorted(set(errors))


def latest_tool_provenance(
    records: Sequence[Mapping[str, Any]],
    *,
    row_limit: int = 10,
    ref_limit: int = 3,
) -> dict[str, Any]:
    """Bounded feedback view of the latest provenance index."""
    payload = None
    for record in records:
        if record.get("record_type") != "tool_provenance":
            continue
        candidate = record.get("payload")
        if not isinstance(candidate, Mapping):
            raise ValueError(
                "tool_provenance_record_invalid:payload_not_object")
        _validate_index_payload(candidate)
        cycle_id = candidate["cycle_id"]
        if record.get("record_id") != f"tool-provenance:{cycle_id}":
            raise ValueError(
                "tool_provenance_record_invalid:record_id")
        if list(record.get("caused_by") or ()) != [
            f"cycle-receipt:{cycle_id}",
        ]:
            raise ValueError(
                "tool_provenance_record_invalid:caused_by")
        payload = candidate
    if payload is None:
        return {
            "cycle_id": None,
            "call_count": 0,
            "connector_response_count": 0,
            "host_summary_count": 0,
            "host_attestation_count": 0,
            "rows": [],
            "not_shown": 0,
            "what_this_means": (
                "No research tool provenance index exists in the supplied "
                "records."
            ),
        }
    calls = _validate_index_payload(payload)

    def bounded_ref(ref: Mapping[str, Any]) -> dict[str, Any]:
        value = str(ref.get("value", ""))
        if str(ref.get("kind", "")).casefold() in {"url", "link"}:
            parsed = urlparse(value)
            value = parsed._replace(query="", fragment="").geturl()
        return {
            "kind": ref.get("kind"),
            "value": value[:200],
            "value_truncated": len(value) > 200,
        }

    rows = []
    for row in calls[:row_limit]:
        refs = [
            bounded_ref(ref)
            for ref in (row.get("source_refs") or ())[:ref_limit]
            if isinstance(ref, Mapping)
        ]
        projected = {
            "scope": row.get("scope", "research"),
            "tool_call_id": row.get(
                "tool_call_id",
                f"research:{row.get('research_index')}:{row.get('call_index')}",
            ),
            "research_index": row.get("research_index"),
            "call_index": row.get("call_index"),
            "specialist_stage_id": row.get("specialist_stage_id"),
            "tool": row.get("tool"),
            "result_origin": row.get("result_origin"),
            "observed_at": row.get("observed_at"),
            "source_refs": refs,
            "source_refs_not_shown": max(
                0, len(row.get("source_refs") or ()) - ref_limit),
            "result_sha256": row.get("result_sha256"),
        }
        if "artifact_ref" in row:
            projected.update({
                "action": row.get("action"),
                "request_sha256": row.get("request_sha256"),
                "interpretation_ref": row.get("interpretation_ref"),
                "capture_representation": row.get(
                    "capture_representation"),
                "redaction_count": row.get("redaction_count"),
                "web_source_count": row.get("web_source_count"),
                "artifact_ref": row.get("artifact_ref"),
                "artifact_byte_length": row.get(
                    "artifact_byte_length"),
            })
        if "producer" in row:
            projected.update({
                "producer": row.get("producer"),
                "projection_extractor": row.get(
                    "projection_extractor"),
                "projection_binding_count": len(
                    row.get("projection_bindings") or ()),
            })
        if "capture_origin" in row:
            projected.update({
                "capture_origin": row.get("capture_origin"),
                "reconstruction_status": row.get(
                    "reconstruction_status"),
                "request_redaction_count": row.get(
                    "request_redaction_count"),
                "source_excerpt_count": row.get(
                    "source_excerpt_count"),
            })
        rows.append(projected)
    return {
        "cycle_id": payload.get("cycle_id"),
        "call_count": len(calls),
        "connector_response_count": sum(
            1 for row in calls
            if row.get("result_origin") == "connector_response"
        ),
        "host_summary_count": sum(
            1 for row in calls
            if row.get("result_origin") == "host_summary"
        ),
        "host_attestation_count": sum(
            1 for row in calls
            if row.get("result_origin") == "host_attestation"
        ),
        "rows": rows,
        "evidence_coverage": payload.get("evidence_coverage") or {},
        "not_shown": max(0, len(calls) - row_limit),
        "what_this_means": (
            "This covers declared consequential evidence, Market Scout, and "
            "research tool calls. Hashes identify "
            "the canonical result committed by the host and detect later "
            "edits; they do "
            "not prove the connector returned it or detect fabrication at "
            "capture time. Schema-v4 connector responses also reference "
            "private content-addressed artifacts; host summaries explicitly "
            "have no response artifact. Declared redactions cannot hide "
            "investment-evidence paths, but connector-specific silent "
            "omission cannot be detected without a connector schema. Source "
            "references are host-asserted locators for external evidence, "
            "not independent verification."
        ),
    }
