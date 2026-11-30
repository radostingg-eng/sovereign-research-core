"""Optional standalone preflight. The Mac validates focused work (ok=None).
CLI: python3 host_tools/preflight.py candidate.json [FEEDBACK.json]
"""
from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timedelta, timezone


_ISO_TIMESTAMP = re.compile(r"^(?P<date>\d{4}-\d{2}-\d{2})" r"(?:(?P<separator>[Tt ])" r"(?P<hour>\d{2}):(?P<minute>\d{2}):(?P<second>\d{2})" r"(?P<fraction>[.,]\d+)?" r"(?P<offset>Z|z|[+-]\d{2}(?::?\d{2})?)?" r")?$")

class _DuplicateJSONKey(ValueError):
    def __init__(self, key):
        self.key = key
        super().__init__(f"duplicate JSON key: {key}")


def _reject_duplicate_json_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateJSONKey(key)
        result[key] = value
    return result


def _normalize_iso_timestamp(value):
    if not isinstance(value, str) or not value.strip(): return None
    match = _ISO_TIMESTAMP.fullmatch(value.strip())
    if match is None: return None
    if match.group("separator") is None: return match.group("date")
    fraction = match.group("fraction")
    normalized_fraction = ""
    if fraction:
        digits = fraction[1:]
        normalized_fraction = "." + (digits + "000000")[:6]
    offset = match.group("offset") or ""
    if offset in {"Z", "z"}: offset = "+00:00"
    elif offset and ":" not in offset:
        offset = (f"{offset}:00" if len(offset) == 3 else f"{offset[:3]}:{offset[3:]}")
    return (f"{match.group('date')}T{match.group('hour')}:" f"{match.group('minute')}:{match.group('second')}" f"{normalized_fraction}{offset}")

def _parse_iso_timestamp(value):
    normalized = _normalize_iso_timestamp(value)
    if normalized is None: return None
    try: return datetime.fromisoformat(normalized)
    except ValueError: return None

def _aware(value):
    parsed = _parse_iso_timestamp(value)
    if parsed is None or parsed.tzinfo is None: return None
    return parsed.astimezone(timezone.utc)

def _effective_as_of(data):
    snapshot = data.get("snapshot")
    if isinstance(snapshot, dict) and "as_of" in snapshot: return snapshot.get("as_of")
    return data.get("as_of")


REDACTION_SENTINEL = "__SOVEREIGN_REDACTED__"

def _canonical_json_bytes(value):
    return (json.dumps(value, allow_nan=False, ensure_ascii=False, separators=(",", ":"), sort_keys=True) + "\n").encode("utf-8")

def _canonical_equal(left, right):
    try: return _canonical_json_bytes(left) == _canonical_json_bytes(right)
    except (TypeError, ValueError): return False

def _pointer_tokens(path):
    if not path.startswith("/"): return None
    tokens = []
    for token in path[1:].split("/"):
        if re.search(r"~(?![01])", token): return None
        tokens.append(token.replace("~1", "/").replace("~0", "~"))
    return tokens

def _pointer_value(value, tokens):
    current = value
    for token in tokens:
        if isinstance(current, dict):
            if token not in current: raise KeyError(token)
            current = current[token]
        elif isinstance(current, list) and token.isdigit():
            index = int(token)
            if index >= len(current): raise KeyError(token)
            current = current[index]
        else: raise KeyError(token)
    return current

def _json_pointer_value(value, path):
    tokens = _pointer_tokens(path)
    if tokens is None: raise ValueError("json_pointer_invalid")
    return _pointer_value(value, tokens)

def _pointer_exists(value, path):
    try: _json_pointer_value(value, path)
    except (KeyError, ValueError): return False
    return True

def _contains_redaction(value):
    if value == REDACTION_SENTINEL: return True
    if isinstance(value, dict): return any(_contains_redaction(v) for v in value.values())
    if isinstance(value, list): return any(_contains_redaction(v) for v in value)
    return False

def _matching_source_paths(value, target, prefix=""):
    matches = []
    if _canonical_equal(value, target): matches.append(prefix or "/")
    if isinstance(value, dict):
        for key, child in value.items():
            token = str(key).replace("~", "~0").replace("/", "~1")
            matches.extend(_matching_source_paths(child, target, f"{prefix}/{token}"))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            matches.extend(_matching_source_paths(child, target, f"{prefix}/{index}"))
    return matches


def _ts(value):
    if not isinstance(value, str): return None
    try: parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError: return None
    if parsed.tzinfo is None or parsed.utcoffset() is None: return None
    return parsed

_DATE_ONLY_PUBLISHED_AT = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,119}$")
MAX_FORECAST_TEXT_CHARS = 280
def _normalized_published_at_ok(value):
    return (isinstance(value, str) and _DATE_ONLY_PUBLISHED_AT.match(value) is not None) or _ts(value) is not None

def _validate_web_sources(value, *, refs, validation_now=None):
    if not isinstance(value, list): return ["web_sources_not_list"]
    errors = []
    url_refs = { str(ref.get("value", "")).strip() for ref in refs if isinstance(ref, dict) and str(ref.get("kind", "")).strip().casefold() in {"url", "link"} }
    urls = set()
    for index, row in enumerate(value):
        if not isinstance(row, dict): continue
        url = row.get("url")
        if isinstance(url, str) and url.strip(): urls.add(url.strip())
        published_value = row.get("published_at")
        if published_value is not None and not _normalized_published_at_ok(published_value): errors.append(f"web_source_{index}_published_at")
    if url_refs - urls: errors.append("web_sources_url_refs_mismatch")
    return sorted(set(errors))

def _validate_host_summary_result(compact):
    if _result_origin(compact) != "host_summary": return []
    result = compact.get("result")
    if isinstance(result, str) and result.strip(): return []
    return ["host_summary_result_not_nonempty_string"]

def _validate_tool_call_provenance(compact, *, validation_now=None):
    refs = compact.get("source_refs")
    refs = refs if isinstance(refs, list) else []
    web_sources = compact.get("web_sources")
    web_sources = [] if web_sources is None else web_sources
    return _validate_host_summary_result(compact) + _validate_web_sources(
        web_sources, refs=refs, validation_now=validation_now
    )

def _validate_market_scout_scope(scope, *, pointer):
    if not isinstance(scope, dict):
        return [("market_scout_report_invalid:scope:not_object", pointer)]
    errors = []
    if set(scope) != {"description", "limitations"}:
        errors.append(("market_scout_report_invalid:scope:fields", pointer))
    description = scope.get("description")
    if not isinstance(description, str) or not description.strip():
        errors.append(("market_scout_report_invalid:scope:description", pointer))
    limitations = scope.get("limitations")
    if not isinstance(limitations, list) or any(
        not isinstance(item, str) or not item.strip() for item in limitations
    ):
        errors.append(("market_scout_report_invalid:scope:limitations", pointer))
    return errors

def _validate_research_agenda_drivers(agenda, *, pointer):
    if not isinstance(agenda, dict): return []
    drivers = agenda.get("drivers")
    if not isinstance(drivers, list) or not drivers:
        return [("research_agenda_invalid:drivers", f"{pointer}/drivers")]
    errors = []
    for index, driver in enumerate(drivers):
        if not isinstance(driver, dict):
            errors.append((
                f"research_agenda_invalid:driver:{index}:object",
                f"{pointer}/drivers/{index}",
            ))
            continue
        for field in ("observation", "source", "portfolio_relevance"):
            if not _text(driver.get(field)):
                errors.append((
                    f"research_agenda_invalid:driver:{index}:{field}",
                    f"{pointer}/drivers/{index}/{field}",
                ))
    return errors

def _validate_forecast_assessment(value, *, pointer, data=None, required=False):
    if value is None: return [("forecast_assessment_required", pointer)] if required else []
    if not isinstance(value, dict):
        return [("forecast_assessment_invalid:not_object", pointer)]
    expected = {"status", "material_premise", "rationale", "forecast_ids"}
    errors = []
    if set(value) != expected:
        errors.append(("forecast_assessment_invalid:fields", pointer))
    status = _text(value.get("status")).casefold()
    if status not in {"required", "not_required"}:
        errors.append(("forecast_assessment_invalid:status", pointer))
    rationale = _text(value.get("rationale"))
    if (
        not isinstance(value.get("rationale"), str)
        or not rationale
        or len(rationale) > MAX_FORECAST_TEXT_CHARS
    ):
        errors.append(("forecast_assessment_invalid:rationale", pointer))
    premise = value.get("material_premise")
    premise_text = _text(premise) if premise is not None else ""
    if premise is not None and not isinstance(premise, str):
        errors.append(("forecast_assessment_invalid:material_premise", pointer))
    raw_ids = value.get("forecast_ids")
    if (
        not isinstance(raw_ids, list)
        or any(not isinstance(item, str) for item in raw_ids)
        or len(raw_ids) != len(set(map(str, raw_ids)))
    ):
        errors.append(("forecast_assessment_invalid:forecast_ids", pointer))
        assessment_ids = []
    else:
        assessment_ids = [_text(item) for item in raw_ids]
        if any(
            not forecast_id or _SAFE_ID.fullmatch(forecast_id) is None
            for forecast_id in assessment_ids
        ):
            errors.append(("forecast_assessment_invalid:forecast_ids", pointer))
    registrations = data.get("forecast_registrations") if isinstance(data, dict) else None
    registrations = registrations if isinstance(registrations, list) else []
    registration_ids = [
        _text(row.get("forecast_id"))
        for row in registrations
        if isinstance(row, dict)
    ]
    if status == "required":
        if not premise_text or len(premise_text) > MAX_FORECAST_TEXT_CHARS:
            errors.append((
                "forecast_assessment_invalid:material_premise_required",
                pointer,
            ))
        if not assessment_ids:
            errors.append((
                "forecast_assessment_invalid:forecast_ids_required",
                pointer,
            ))
        elif not set(assessment_ids).issubset(set(registration_ids)):
            errors.append((
                "forecast_assessment_invalid:forecast_ids_mismatch",
                pointer,
            ))
    elif status == "not_required":
        if premise is not None:
            errors.append((
                "forecast_assessment_invalid:material_premise_forbidden",
                pointer,
            ))
        if assessment_ids:
            errors.append((
                "forecast_assessment_invalid:forecast_ids_forbidden",
                pointer,
            ))
    return sorted(set(errors))


CAPTURE_ORIGIN_ALIASES = {k: "host_summary" for k in ("web_source", "web_search_result", "external_search", "web_search", "search_result", "direct_web_search", "direct_web_response", "direct_web_result", "web_result_summary", "direct_web_source")}
CAPTURE_ORIGIN_ALIASES["direct_file_analysis"] = "host_transcribed_response"
RESULT_ORIGIN_ALIASES = {"web_response": "host_summary", "web_source": "host_summary", "web_search": "host_summary"}
DERIVABLE_EVIDENCE_PRODUCERS = frozenset({"portfolio", "saved_instructions", "account_orders", "account_trades", "market_sessions"})
CORE_STAGE_IDS = frozenset({"portfolio", "market_scout", "research_director", "memory_retrieval", "evidence_arbitration", "portfolio_fit", "counterfactual", "adversarial", "governance_review", "decision", "learning_audit", "meta_research", "self_improvement"})

# mirrors runtime/research_agenda_cutover.py (drift-tested)
RESEARCH_AGENDA_OPTIONAL_EFFECTIVE_AT = "2026-10-30T00:00:00Z"
def _agenda_optional(d):
    o, c = _aware(_effective_as_of(d)), _aware(RESEARCH_AGENDA_OPTIONAL_EFFECTIVE_AT)
    return bool(o and c and o > c)
def _agenda_absent(d):
    u = d.get("unchanged_from_prior")
    return _agenda_optional(d) and d.get("research_agenda") in (None, {}) and not (isinstance(u, list) and "research_agenda" in u)
def _bound_specialists(d):
    so = _stage_rows(d) if _compact_stages(d) else d.get("stage_outputs") if isinstance(d.get("stage_outputs"), dict) else {}
    ids = [_text(r.get("specialist_stage_id")) for r in d.get("research") or () if isinstance(r, dict)]
    return [s for i, s in enumerate(ids) if s and s not in CORE_STAGE_IDS and s not in ids[:i] and isinstance(so.get(s), dict)]

# mirrors runtime/compact_stage_status.py (drift-tested): protocol v2 slice 3
COMPACT_STAGE_STATUS_EFFECTIVE_AT = "2026-10-31T00:00:00Z"
def _compact_stages(d):
    o, c = _aware(_effective_as_of(d)), _aware(COMPACT_STAGE_STATUS_EFFECTIVE_AT)
    return bool(o and c and o > c) and "stage_status" in d and d.get("stage_outputs") is None
def _stage_rows(d):
    out = {}
    for i, row in enumerate(d.get("stage_status") if isinstance(d.get("stage_status"), list) else ()):
        if isinstance(row, dict) and _text(row.get("stage_id")): out.setdefault(_text(row.get("stage_id")), dict(row, _i=i))
    return out
def _check_stage_status(data):  # only what refuses; the rest is dropped and warned
    if not _compact_stages(data): return []
    if not isinstance(data.get("stage_status"), list): return [("semantic_stage_status_list", "/stage_status")]
    rows = _stage_rows(data)
    out = [("semantic_stage_status_missing:" + s, "/stage_status") for s in sorted(CORE_STAGE_IDS - set(rows))]
    return out + [("semantic_stage_status_invalid", f"/stage_status/{r['_i']}/status") for s, r in rows.items() if s in CORE_STAGE_IDS and r.get("status") not in ("completed", "blocked", "skipped", "skipped_with_reason")]

# mirrors runtime/market_scout_cutover.py (drift-tested): protocol v2 slice 4
MARKET_SCOUT_OPTIONAL_EFFECTIVE_AT = "2026-11-01T00:00:00Z"
def _scout_optional(d):
    o, c = _aware(_effective_as_of(d)), _aware(MARKET_SCOUT_OPTIONAL_EFFECTIVE_AT)
    return bool(o and c and o > c)
def _scout(d):  # None when absent or not an object
    u, r = d.get("unchanged_from_prior"), d.get("market_scout_report")
    absent = _scout_optional(d) and r in (None, {}) and not (isinstance(u, list) and "market_scout_report" in u)
    return r if isinstance(r, dict) and not absent else None

# mirrors runtime/learning_dispositions_cutover.py (drift-tested): protocol v2 slice 5
LEARNING_DISPOSITIONS_SPARSE_EFFECTIVE_AT = "2026-11-03T00:00:00Z"
def _sparse_learning(d):
    o, c = _aware(_effective_as_of(d)), _aware(LEARNING_DISPOSITIONS_SPARSE_EFFECTIVE_AT)
    return bool(o and c and o > c)

# mirrors runtime/semantic_candidate.py (drift-tested)
REQUIRED_SEMANTIC = frozenset({"semantic_input_schema_version", "cycle_id", "as_of", "source", "order_submission_used", "order_instructions", "snapshot", "market_sessions", "evidence_calls", "market_scout_report", "research_agenda", "research", "findings", "decision", "stage_outputs", "learning_stage_dispositions"})
CARRYABLE_TOP_LEVEL = frozenset({"market_scout_report", "research_agenda", "tool_manifest_report", "portfolio_positions", "portfolio_balances"})
CANONICAL_ONLY = frozenset({"cognitive_stages", "execution_receipt", "generated_at"})
def _check_top_level_shape(data):
    c = data.get("unchanged_from_prior")
    c = set(c) & CARRYABLE_TOP_LEVEL if isinstance(c, list) else set()
    if _agenda_optional(data): c = c | {"research_agenda"}
    if _compact_stages(data): c = c | {"stage_outputs"}
    if _scout_optional(data): c = c | {"market_scout_report"}
    if _sparse_learning(data): c = c | {"learning_stage_dispositions"}
    out = [{"code": "semantic_input_schema_version_required" if k == "semantic_input_schema_version" else "semantic_top_level_missing", "where": f"/{k}", "fix": f"Missing '{k}'; start from next_candidate_template."} for k in sorted(REQUIRED_SEMANTIC - c - set(data))]
    return out + [{"code": "semantic_top_level_canonical_forbidden", "where": f"/{k}", "fix": "semantic candidate must not contain canonical fields."} for k in sorted(set(data) & CANONICAL_ONLY)]

def _text(value):
    return value.strip() if isinstance(value, str) else ""

def _text_any(value):
    return str(value).strip() if value is not None else ""

def _nested_call_source(value):
    if not isinstance(value.get("provenance"), dict): return None
    if isinstance(value.get("call"), dict): return "call"
    action = value.get("action")
    if isinstance(action, dict) and ("action" in action or "arguments" in action): return "action"
    return None

def _compact_call_values(value):
    nested = _nested_call_source(value)
    nested_call = value.get(nested) if nested else None
    provenance = value.get("provenance")
    if isinstance(nested_call, dict) and isinstance(provenance, dict):
        result = {"tool_call_id": value.get("tool_call_id"), "kind": value.get("kind"), "tool": value.get("tool"), "action": nested_call.get("action"), "arguments": nested_call.get("arguments"), "result": value.get("result")}
    else: result = dict(value)
    if isinstance(provenance, dict):
        capture = provenance.get("capture")
        capture = capture if isinstance(capture, dict) else {}
        provenance_fields = {"capture_origin": capture.get("capture_origin"), "result_origin": provenance.get("result_origin"), "observed_at": provenance.get("observed_at"), "source_refs": provenance.get("source_refs"), "web_sources": provenance.get("web_sources"), "redactions": capture.get("redactions"), "request_redactions": capture.get("request_redactions")}
        for field, item in provenance_fields.items():
            if field not in result and item is not None: result[field] = item
    action = result.get("action")
    if (isinstance(action, dict) and isinstance(action.get("name"), str) and action["name"].strip() and "arguments" not in result):
        result["action"] = action["name"].strip()
        result["arguments"] = { k: v for k, v in action.items() if k != "name"}
    return result

def _capture_origin(value):
    explicit = value.get("capture_origin")
    if explicit is not None: return CAPTURE_ORIGIN_ALIASES.get(_text(explicit), _text(explicit))
    if _text(value.get("result_origin")) == "host_attestation": return "host_attestation"
    if _text(value.get("action")) and isinstance(value.get("result"), (dict, list)): return "direct_connector_response"
    return "host_summary"

def _result_origin(value):
    explicit = value.get("result_origin")
    if explicit is None:
        origin = _capture_origin(value)
        if origin == "host_summary": return "host_summary"
        if origin == "host_attestation": return "host_attestation"
        return "connector_response"
    return RESULT_ORIGIN_ALIASES.get(_text(explicit), _text(explicit))

def _evidence_call_input(wrapper, *, producer):
    value = wrapper.get("call")
    if value is None:
        value = { k: v for k, v in wrapper.items() if k not in {"producer", "projection", "market_region"} }
    if not isinstance(value, dict): return value
    result = dict(value)
    result.setdefault("kind", "connector_lookup")
    default_tool = {"portfolio": "IBKR", "saved_instructions": "IBKR", "account_orders": "IBKR", "account_trades": "IBKR", "market_sessions": "market clock", "market_scout": "web.search"}.get(producer)
    if default_tool: result.setdefault("tool", default_tool)
    return result

def _probe_call(value, *, pointer):
    issues = []
    if not isinstance(value, dict): return [("semantic_tool_call_object", pointer, "")]
    compact = _compact_call_values(value)
    for field in ("tool_call_id", "kind", "tool", "action", "arguments", "result", "observed_at"):
        if field not in compact: issues.append(("semantic_tool_call_missing", pointer, field))
    explicit_origin = compact.get("capture_origin")
    if explicit_origin is not None:
        origin = CAPTURE_ORIGIN_ALIASES.get(_text(explicit_origin), _text(explicit_origin))
        if origin not in {"direct_connector_response", "host_transcribed_response", "host_summary", "host_attestation"}:
            issues.append(("semantic_capture_origin", pointer, origin))
    return issues

def _probe_call_id_reuse(value, *, pointer, observed):
    if not isinstance(value, dict): return []
    compact = _compact_call_values(value)
    call_id = _text(compact.get("tool_call_id"))
    if not call_id: return []
    previous = observed.get(call_id)
    if previous is None:
        observed[call_id] = (compact, pointer)
        return []
    prior_call, prior_pointer = previous
    identity_fields = ("action", "arguments", "result", "observed_at")
    if not all(f in prior_call for f in identity_fields):
        if all(f in compact for f in identity_fields): observed[call_id] = (compact, pointer)
        return []
    if not all(f in compact for f in identity_fields): return []
    if any(f in compact and f in prior_call and not _canonical_equal(compact[f], prior_call[f]) for f in (*identity_fields, "tool", "kind")):
        return [("semantic_tool_call_id_conflict", pointer, prior_pointer)]
    return []

def _rewrite_stage_id_refs(data, *, old_id, new_id):
    old_ref, new_ref = f"stage:{old_id}", f"stage:{new_id}"
    def _rewrite(container, key):
        rows = container.get(key) if isinstance(container, dict) else None
        if not isinstance(rows, list): return
        for i, item in enumerate(rows):
            if item == old_ref: rows[i] = new_ref
    decision = data.get("decision")
    if isinstance(decision, dict): _rewrite(decision.get("repetition_review"), "evidence_delta")
    for row in data.get("learning_stage_dispositions") or ():
        _rewrite(row, "evidence")

def _normalize_stale_specialist_stage_ids(data):
    agenda = data.get("research_agenda")
    stage_outputs = data.get("stage_outputs")
    research = data.get("research")
    if (not isinstance(agenda, dict) or not isinstance(stage_outputs, dict) or not isinstance(research, list)):
        return
    selected_ids = [ _text(c.get("candidate_id")) for c in agenda.get("candidates") or () if isinstance(c, dict) and c.get("selected") is True and _text(c.get("candidate_id")) ]
    if len(selected_ids) != 1: return
    candidate_id = selected_ids[0]
    stage_keys = set(stage_outputs)
    renamed_from = None
    if candidate_id not in stage_keys:
        non_core = [k for k in stage_keys if k not in CORE_STAGE_IDS]
        if len(non_core) != 1: return
        renamed_from = non_core[0]
        stage_keys = (stage_keys - {renamed_from}) | {candidate_id}
    rows_to_fix = []
    for row in research:
        if not isinstance(row, dict): continue
        stage_id = _text(row.get("specialist_stage_id"))
        if not stage_id or stage_id == candidate_id: continue
        if stage_id in stage_keys: return
        rows_to_fix.append(row)
    if renamed_from is not None:
        stage_outputs[candidate_id] = stage_outputs.pop(renamed_from)
    for row in rows_to_fix: row["specialist_stage_id"] = candidate_id
    if renamed_from is not None:
        _rewrite_stage_id_refs(data, old_id=renamed_from, new_id=candidate_id)

def _drop_redundant_nested_evidence_calls(data):
    """Drop exact top-level duplicates already present in nested evidence."""
    calls = data.get("evidence_calls")
    if not isinstance(calls, list) or not calls:
        return
    nested = {"market_scout": [], "research": []}
    scout = data.get("market_scout_report")
    if isinstance(scout, dict) and isinstance(scout.get("tool_calls"), list):
        nested["market_scout"] = [
            call for call in scout["tool_calls"] if isinstance(call, dict)
        ]
    for row in data.get("research") or ():
        if not isinstance(row, dict) or not isinstance(row.get("tool_calls"), list):
            continue
        nested["research"].extend(
            call for call in row["tool_calls"] if isinstance(call, dict)
        )
    kept = []
    for wrapper in calls:
        producer = _text(wrapper.get("producer")) if isinstance(wrapper, dict) else ""
        if producer not in nested:
            kept.append(wrapper)
            continue
        call_input = _evidence_call_input(wrapper, producer=producer)
        if not isinstance(call_input, dict):
            kept.append(wrapper)
            continue
        compact = _compact_call_values(call_input)
        call_id = _text(compact.get("tool_call_id"))
        duplicate = False
        if call_id:
            for call in nested[producer]:
                nested_compact = _compact_call_values(call)
                if (
                    _text(nested_compact.get("tool_call_id")) == call_id
                    and _canonical_equal(compact, nested_compact)
                ):
                    duplicate = True
                    break
        if not duplicate:
            kept.append(wrapper)
    data["evidence_calls"] = kept


def _probe_structural(data):
    issues = []
    observed_call_ids = {}

    for r_index, row in enumerate(data.get("research") or ()):
        if not isinstance(row, dict): continue
        for c_index, call in enumerate(row.get("tool_calls") or ()):
            pointer = f"/research/{r_index}/tool_calls/{c_index}"
            issues.extend(_probe_call(call, pointer=pointer))
            issues.extend(_probe_call_id_reuse(call, pointer=pointer, observed=observed_call_ids))

    scout = data.get("market_scout_report")
    if isinstance(scout, dict):
        for c_index, call in enumerate(scout.get("tool_calls") or ()):
            pointer = f"/market_scout_report/tool_calls/{c_index}"
            issues.extend(_probe_call(call, pointer=pointer))
            issues.extend(_probe_call_id_reuse(call, pointer=pointer, observed=observed_call_ids))

    evidence_calls = data.get("evidence_calls")
    if isinstance(evidence_calls, list):
        for index, wrapper in enumerate(evidence_calls):
            pointer = f"/evidence_calls/{index}"
            if not isinstance(wrapper, dict):
                issues.append(("semantic_evidence_call_object", pointer, ""))
                continue
            producer = _text(wrapper.get("producer"))
            call_input = _evidence_call_input(wrapper, producer=producer)
            call_pointer = f"{pointer}/call" if "call" in wrapper else pointer
            issues.extend(_probe_call(call_input, pointer=call_pointer))
            issues.extend(_probe_call_id_reuse(call_input, pointer=call_pointer, observed=observed_call_ids))
            compact = (_compact_call_values(call_input) if isinstance(call_input, dict) else {})
            origin = _capture_origin(compact)
            if ("projection" not in wrapper and origin != "host_summary" and producer not in DERIVABLE_EVIDENCE_PRODUCERS):
                issues.append(("semantic_evidence_target_missing", pointer, producer))

    agenda = data.get("research_agenda")
    selected_rows = []
    if isinstance(agenda, dict):
        for c_index, candidate in enumerate(agenda.get("candidates") or ()):
            if (isinstance(candidate, dict) and candidate.get("selected") is True and _text(candidate.get("candidate_id"))):
                selected_rows.append((c_index, _text(candidate.get("candidate_id"))))
    research_stage_ids = { _text(row.get("specialist_stage_id")) for row in data.get("research") or () if isinstance(row, dict) and _text(row.get("specialist_stage_id")) }
    for c_index, candidate_id in selected_rows:
        if candidate_id in research_stage_ids: continue
        issues.append(("semantic_selected_specialist_mismatch", f"/research_agenda/candidates/{c_index}/candidate_id", f"candidate_id={candidate_id};specialist_stage_ids=" + "|".join(sorted(research_stage_ids))))
    return issues

def _current_evidence_refs(data):
    selected = { _text(c.get("candidate_id")) for c in ((data.get("research_agenda") or {}).get("candidates") or ()) if isinstance(c, dict) and c.get("selected") is True and _text(c.get("candidate_id")) }
    stage_outputs = _stage_rows(data) if _compact_stages(data) else data.get("stage_outputs")
    stage_keys = set(stage_outputs) if isinstance(stage_outputs, dict) else set()
    stage_ids = CORE_STAGE_IDS | (selected & stage_keys) | (selected & CORE_STAGE_IDS)
    if _agenda_absent(data): stage_ids = stage_ids | set(_bound_specialists(data))
    refs = {f"stage:{s}" for s in stage_ids}
    refs.update(f"finding:{fid}" for row in data.get("findings") or () if isinstance(row, dict) and (fid := _text(row.get("id"))))
    return refs


EVIDENCE_PRODUCERS = frozenset({"portfolio", "saved_instructions", "account_orders", "account_trades", "market_sessions"})
PROJECTION_FIELDS = frozenset({"extractor", "bindings"})

# Standalone mirror of runtime/account_attestation.py (#416).
ATTESTED_PRODUCERS = frozenset({"portfolio", "account_orders", "account_trades"})
FORBIDDEN_KEY_SUBSTRINGS = ("price", "avg", "average", "cost", "pnl", "market_value", "marketvalue", "net_liquidation", "nlv", "equity", "margin", "buying_power", "cash_value", "total_cash", "commission", "fee", "realized", "unrealized", "account", "balance", "value")
ATTESTED_SNAPSHOT_TARGETS = {"portfolio": ("/snapshot/positions", "/snapshot/cash_pct", "/snapshot/position_count"), "account_orders": ("/snapshot/open_orders",), "account_trades": ("/snapshot/trades",)}
_ATTESTED_TARGET_KEY = {"/snapshot/positions": "positions", "/snapshot/cash_pct": "cash_pct", "/snapshot/position_count": "position_count", "/snapshot/open_orders": "orders", "/snapshot/trades": "trades"}
ATTESTED_PORTFOLIO_FORBIDDEN_SNAPSHOT_FIELDS = ("net_liquidation_value", "cash")
# producer -> (rows_key, wrapper fields, row-required)
_ATTESTED_SHAPE = {
    "portfolio": ("positions", {"attestation_schema_version", "position_count", "cash_pct", "positions"}, {"symbol", "asset_class", "side", "weight_pct"}),
    "account_orders": ("orders", {"attestation_schema_version", "orders"}, {"order_id", "symbol", "side", "order_type", "status", "quantity"}),
    "account_trades": ("trades", {"attestation_schema_version", "trades"}, {"trade_id", "symbol", "side", "quantity", "trade_time"}),
}

def _attested_num(v): return isinstance(v, (int, float)) and not isinstance(v, bool)

def _attested_forbidden(value, path):
    out = []
    if isinstance(value, dict):
        for k, item in value.items():
            k = str(k); p = f"{path}/{k}"
            if any(t in k.lower() for t in FORBIDDEN_KEY_SUBSTRINGS): out.append(p)
            out += _attested_forbidden(item, p)
    elif isinstance(value, list):
        for i, item in enumerate(value): out += _attested_forbidden(item, f"{path}/{i}")
    return out

def _attested_row_invalid(producer, row):
    required = _ATTESTED_SHAPE[producer][2]
    if not isinstance(row, dict) or not required.issubset(row) or (set(row) - (required | {"conid"})): return True
    if "conid" in row and (isinstance(row["conid"], bool) or not isinstance(row["conid"], (str, int))): return True
    if producer == "portfolio":
        return (row.get("side") not in ("long", "short") or not _attested_num(row.get("weight_pct")) or row["weight_pct"] < 0
                or any(k in row for k in ("quantity", "position", "contracts")))
    if row.get("side") not in ("BUY", "SELL") or not _attested_num(row.get("quantity")): return True
    if producer == "account_trades":
        t = row.get("trade_time")
        return (_aware(t) if isinstance(t, str) else None) is None
    return False

def _validate_attestation_shape(producer, result):
    if producer not in _ATTESTED_SHAPE: return ["unsupported_producer"]
    rows_key, fields, _required = _ATTESTED_SHAPE[producer]
    if not isinstance(result, dict): return ["not_object"]
    out = []
    # v2 = portfolio "attention" subset: position_count is the total, positions <= 25 referenced rows.
    attn = producer == "portfolio" and result.get("attestation_schema_version") == 2
    if attn: fields = fields | {"positions_scope"}
    if set(result) - fields: out.append("unknown_field")
    if fields - set(result): out.append("missing_field")
    if attn and result.get("positions_scope") != "attention": out.append("positions_scope_invalid")
    if not attn and result.get("attestation_schema_version") != 1: out.append("schema_version_invalid")
    rows = result.get(rows_key)
    if not isinstance(rows, list): out.append(f"{rows_key}_not_list")
    else:
        pc = result.get("position_count")
        if attn:
            if not isinstance(pc, int) or isinstance(pc, bool) or pc < 0: out.append("position_count_invalid")
            elif len(rows) > pc: out.append("positions_exceed_position_count")
            if len(rows) > 25: out.append("attention_positions_over_max")
        elif producer == "portfolio" and pc != len(rows): out.append("position_count_mismatch")
        out += [f"row:{i}:invalid" for i, row in enumerate(rows) if _attested_row_invalid(producer, row)]
    out += [f"forbidden_key:{p}" for p in _attested_forbidden(result, "")]
    return sorted(set(out))

def _attested_snapshot_errors(producer, data, result):
    errors = [f"account_attestation_invalid:portfolio:raw_value_present:{f}" for f in ATTESTED_PORTFOLIO_FORBIDDEN_SNAPSHOT_FIELDS if producer == "portfolio" and _pointer_exists(data, f"/snapshot/{f}")]
    for target_path in ATTESTED_SNAPSHOT_TARGETS[producer]:
        value = result.get(_ATTESTED_TARGET_KEY[target_path])
        if not _pointer_exists(data, target_path):
            errors.append(f"evidence_projection_missing:{producer}:{target_path}")
            continue
        if not _canonical_equal(_json_pointer_value(data, target_path), value): errors.append(f"account_attestation_invalid:{producer}:snapshot_conflict")
    return errors

BINDING_FIELDS = frozenset({"source_path", "target_path"})
MAX_BINDINGS = 20

# semantic_candidate._SNAPSHOT_DERIVATION_TARGETS
_DERIVATION_TARGETS = {
    "portfolio": (("/snapshot/net_liquidation_value", ("net_liquidation_value",)), ("/snapshot/cash", ("cash",)), ("/snapshot/positions", ("positions",))),
    "saved_instructions": (("/snapshot/order_instructions", ("instructions", "order_instructions")), ("/order_instructions", ("instructions", "order_instructions"))),
    "account_orders": (("/snapshot/open_orders", ("orders", "open_orders")),),
    "account_trades": (("/snapshot/trades", ("trades",)),),
}

def _set_shallow(data, path, value):
    parts = path[1:].split("/")
    if len(parts) == 1: data[parts[0]] = value
    elif isinstance(data.get(parts[0]), dict): data[parts[0]][parts[1]] = value

def _derive_absent_targets(data):
    """Mirror the builder: fill ABSENT targets from this cycle's own evidence
    (key match, declared bindings, attestation) so preflight never reports a
    field the runtime will supply. Conflicting sources stay absent."""
    calls = data.get("evidence_calls")
    if not isinstance(calls, list): return
    found, key_sources = {}, {}
    for wrapper in calls:
        if not isinstance(wrapper, dict): continue
        producer = _text(wrapper.get("producer"))
        call_input = _evidence_call_input(wrapper, producer=producer)
        if not isinstance(call_input, dict): continue
        compact = _compact_call_values(call_input)
        origin, result = _capture_origin(compact), compact.get("result")
        if origin == "host_attestation" and producer in ATTESTED_SNAPSHOT_TARGETS and isinstance(result, dict):
            for path in ATTESTED_SNAPSHOT_TARGETS[producer]:
                key = _ATTESTED_TARGET_KEY[path]
                if key in result: found.setdefault(path, []).append(result[key])
            continue
        if _result_origin(compact) != "connector_response" or not isinstance(result, dict) or "$artifact" in result: continue
        for path, keys in _DERIVATION_TARGETS.get(producer, ()):
            key = next((k for k in keys if k in result), None)
            if key is not None: found.setdefault(path, []).append(result[key]); key_sources.setdefault(path, (wrapper, "/" + key.replace("~", "~0").replace("/", "~1")))
        projection = wrapper.get("projection")
        if isinstance(projection, dict) and projection.get("extractor") == "json_pointer_v1":
            for binding in projection.get("bindings") or ():
                if not isinstance(binding, dict): continue
                source, target = binding.get("source_path"), binding.get("target_path")
                if not (isinstance(source, str) and isinstance(target, str) and target.startswith("/") and "~" not in target and target.count("/") <= 2): continue
                try: resolved = _json_pointer_value(result, source)
                except (KeyError, ValueError): continue
                found.setdefault(target, []).append(resolved)
    for path, values in found.items():
        if _pointer_exists(data, path): continue
        if any(not _canonical_equal(values[0], v) for v in values[1:]): continue
        _set_shallow(data, path, json.loads(json.dumps(values[0])))
        source = key_sources.get(path)
        projection = source[0].get("projection") if source else None
        if isinstance(projection, dict) and projection.get("extractor") == "json_pointer_v1" and isinstance(projection.get("bindings"), list) and path not in {b.get("target_path") for b in projection["bindings"] if isinstance(b, dict)}:
            projection["bindings"].append({"source_path": source[1], "target_path": path})

def _present_order_instruction_paths(data):
    paths = []
    if "order_instructions" in data: paths.append("/order_instructions")
    snapshot = data.get("snapshot")
    if isinstance(snapshot, dict):
        if "order_instructions" in snapshot: paths.append("/snapshot/order_instructions")
        if "saved_order_instructions" in snapshot: paths.append("/snapshot/saved_order_instructions")
    return paths

def _required_producers(data):
    required = {"portfolio", "saved_instructions", "market_sessions"}
    snapshot = data.get("snapshot")
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    if "open_orders" in snapshot: required.add("account_orders")
    if "trades" in snapshot: required.add("account_trades")
    return required

def _required_targets(data):
    return {
        "portfolio": {"/snapshot/net_liquidation_value", "/snapshot/cash", "/snapshot/positions"},
        "saved_instructions": set(_present_order_instruction_paths(data)),
        "account_orders": {"/snapshot/open_orders"},
        "account_trades": {"/snapshot/trades"},
        "market_sessions": set(),
    }

def _derivable_target_paths(producer, data):
    if producer == "portfolio":
        candidates = ("/snapshot/net_liquidation_value", "/snapshot/cash", "/snapshot/positions")
    elif producer == "saved_instructions": candidates = tuple(_present_order_instruction_paths(data))
    elif producer == "account_orders": candidates = ("/snapshot/open_orders",)
    elif producer == "account_trades": candidates = ("/snapshot/trades",)
    else: return ()
    return tuple(path for path in candidates if _pointer_exists(data, path))

def _market_region_for_evidence_call(wrapper, compact, sessions):
    """Match the builder's explicit region or unique current-call identity."""
    explicit_region = _text(wrapper.get("market_region"))
    if explicit_region: return explicit_region.upper()
    call_id = _text(compact.get("tool_call_id"))
    if not call_id: return ""
    markets = sessions.get("markets") if isinstance(sessions, dict) else None
    if not isinstance(markets, list): return ""
    matches = [_text(m.get("region")).upper() for m in markets if isinstance(m, dict) and isinstance(m.get("evidence_tool_call_ids"), list) and call_id in m["evidence_tool_call_ids"] and _text(m.get("region"))]
    return matches[0] if len(matches) == 1 else ""

def _market_session_target_path(wrapper, compact, data):
    region = _market_region_for_evidence_call(wrapper, compact, data.get("market_sessions"))
    if not region: return ()
    sessions = data.get("market_sessions")
    markets = sessions.get("markets") if isinstance(sessions, dict) else None
    if not isinstance(markets, list): return ()
    index = next((i for i, m in enumerate(markets) if isinstance(m, dict) and _text(m.get("region")).upper() == region), None)
    if index is None: return ()
    return (f"/market_sessions/markets/{index}/is_open",)

def _check_evidence_coverage(data, *, validation_now):
    calls = data.get("evidence_calls")
    problems = []
    if not isinstance(calls, list): return problems

    captured, targets, market_ids = {}, {}, set()
    attested_results, raw_origin_producers = {}, set()
    sessions = data.get("market_sessions")
    markets = sessions.get("markets") if isinstance(sessions, dict) else None
    region_names = set()
    if isinstance(markets, list):
        for market in markets:
            if not isinstance(market, dict): continue
            region_names.add(_text(market.get("region")).upper())
            for value in market.get("evidence_tool_call_ids") or ():
                if isinstance(value, str) and value.strip(): market_ids.add(value.strip())
    for wrapper in calls:
        if not isinstance(wrapper, dict) or _text(wrapper.get("producer")) != "market_sessions": continue
        call_input = _evidence_call_input(wrapper, producer="market_sessions")
        compact = _compact_call_values(call_input) if isinstance(call_input, dict) else {}
        call_id = _text(compact.get("tool_call_id"))
        region = _market_region_for_evidence_call(wrapper, compact, sessions)
        if region and region in region_names and call_id: market_ids.add(call_id)

    for index, wrapper in enumerate(calls):
        prefix = f"evidence_call_invalid:{index}"
        pointer = f"/evidence_calls/{index}"

        def add(suffix, ptr=None):
            problems.append((f"{prefix}:{suffix}", ptr or pointer))

        if not isinstance(wrapper, dict):
            add("not_object")
            continue
        producer = _text(wrapper.get("producer"))
        if producer not in EVIDENCE_PRODUCERS: add("producer", f"{pointer}/producer")
        call_input = _evidence_call_input(wrapper, producer=producer)
        if not isinstance(call_input, dict):
            add("call")
            continue
        compact = _compact_call_values(call_input)
        tool = compact.get("tool")
        if not isinstance(tool, str) or not tool.strip(): add("tool")
        call_id = compact.get("tool_call_id")
        call_id = call_id.strip() if isinstance(call_id, str) else ""
        if not call_id: add("tool_call_id")
        else: captured.setdefault(producer, set()).add(call_id)

        for problem in _validate_tool_call_provenance(compact, validation_now=validation_now):
            add(f"provenance:{problem}")

        origin = _capture_origin(compact)
        projection = wrapper.get("projection")
        if origin == "host_summary":
            if projection is not None: add("host_summary_projection")
            continue
        if origin == "host_attestation":
            if projection is not None: add("host_attestation_projection")
            if producer in ATTESTED_PRODUCERS:
                attested_results[producer] = compact.get("result")
                for reason in _validate_attestation_shape(producer, compact.get("result")):
                    problems.append((f"account_attestation_invalid:{producer}:{reason}", pointer))
            continue
        if producer in ATTESTED_PRODUCERS: raw_origin_producers.add(producer)
        if projection is None:
            # _derive_projection: no target path -> target_missing; a path exists but none match -> None projection.
            if producer == "market_sessions": candidate_paths = _market_session_target_path(wrapper, compact, data)
            else: candidate_paths = _derivable_target_paths(producer, data)
            if not candidate_paths:
                problems.append(("semantic_evidence_target_missing", pointer))
                continue
            bound_any = False
            for path in candidate_paths:
                try: target_value = _json_pointer_value(data, path)
                except (KeyError, ValueError): continue
                if _matching_source_paths(compact.get("result"), target_value):
                    targets.setdefault(producer, set()).add(path)
                    bound_any = True
            if not bound_any: add("projection")
            continue
        if not isinstance(projection, dict):
            add("projection")
            continue
        if set(projection) != PROJECTION_FIELDS: add("projection_fields", f"{pointer}/projection")
        if projection.get("extractor") != "json_pointer_v1": add("extractor", f"{pointer}/projection/extractor")
        bindings = projection.get("bindings")
        if not isinstance(bindings, list) or not bindings:
            add("bindings", f"{pointer}/projection/bindings")
            continue
        if len(bindings) > MAX_BINDINGS: add("bindings_too_many", f"{pointer}/projection/bindings")
        for b_index, binding in enumerate(bindings):
            b_suffix = f"binding:{b_index}"
            b_pointer = f"{pointer}/projection/bindings/{b_index}"
            if not isinstance(binding, dict):
                add(f"{b_suffix}:not_object", b_pointer)
                continue
            if set(binding) != BINDING_FIELDS: add(f"{b_suffix}:fields", b_pointer)
            source_path = binding.get("source_path")
            target_path = binding.get("target_path")
            if not isinstance(source_path, str):
                add(f"{b_suffix}:source_path", b_pointer)
                continue
            if not isinstance(target_path, str):
                add(f"{b_suffix}:target_path", b_pointer)
                continue
            try:
                source = _json_pointer_value(compact.get("result"), source_path); target = _json_pointer_value(data, target_path)
            except (KeyError, ValueError): add(f"{b_suffix}:unresolved", b_pointer); continue
            if _contains_redaction(source) or _contains_redaction(target): add(f"{b_suffix}:redacted", b_pointer)
            elif not _canonical_equal(source, target): add(f"{b_suffix}:mismatch", b_pointer)
            targets.setdefault(producer, set()).add(target_path)

    for producer in sorted(set(attested_results) & raw_origin_producers):
        problems.append((f"account_attestation_invalid:{producer}:mixed_origin", "/evidence_calls"))

    required_producers = _required_producers(data)
    for producer in sorted(required_producers - set(captured)): problems.append((f"evidence_producer_missing:{producer}", "/evidence_calls"))
    required_targets = _required_targets(data)
    for producer in sorted(required_producers):
        if producer == "market_sessions":
            if not market_ids: problems.append(("market_session_evidence_tool_call_ids_required", "/market_sessions"))
            elif not market_ids.issubset(captured.get(producer, set())): problems.append(("market_session_evidence_tool_call_id_unresolved", "/market_sessions"))
            continue
        if producer in attested_results:
            if producer not in raw_origin_producers:
                for error in _attested_snapshot_errors(producer, data, attested_results[producer]):
                    problems.append((error, f"/evidence_calls"))
            continue
        missing = required_targets.get(producer, set()) - targets.get(producer, set())
        for path in sorted(missing): problems.append((f"evidence_projection_missing:{producer}:{path}", path))
    return problems


MAX_OBSERVATION_SKEW_SECONDS = 15 * 60

def _check_market_sessions(data):
    value = data.get("market_sessions")
    if not isinstance(value, dict): return []
    observed_at = _ts(value.get("observed_at"))
    expected = _ts(_effective_as_of(data))
    if (observed_at is not None and expected is not None and abs((observed_at - expected).total_seconds()) > MAX_OBSERVATION_SKEW_SECONDS):
        return [("market_sessions_observed_at_mismatch", "/market_sessions/observed_at")]
    return []


MARKET_SCOUT_BUDGET_FIELDS = ("specialist_investigations", "external_searches", "deep_dives", "opportunity_updates")

def _selected_specialist_count(data):
    if _agenda_absent(data):
        return len({" ".join(_text(r.get("question")).casefold().split()) for r in data.get("research") or () if isinstance(r, dict)} - {""})
    agenda = data.get("research_agenda")
    candidates = agenda.get("candidates") if isinstance(agenda, dict) else None
    if not isinstance(candidates, list): return 0
    return sum(1 for row in candidates if isinstance(row, dict) and row.get("selected") is True)

def _derived_market_scout_usage(data):
    report = data.get("market_scout_report")
    report = report if isinstance(report, dict) else {}
    calls = report.get("tool_calls")
    calls = calls if isinstance(calls, list) else []
    kinds = {}
    for call in calls:
        if isinstance(call, dict):
            kind = _text_any(call.get("kind"))
            kinds[kind] = kinds.get(kind, 0) + 1
    updates = data.get("opportunity_updates")
    updates = updates if isinstance(updates, list) else []
    opportunity_ids = { _text_any(row.get("opportunity_id")) for row in updates if isinstance(row, dict) and _text_any(row.get("opportunity_id")) }
    return {"specialist_investigations": _selected_specialist_count(data), "external_searches": kinds.get("external_search", 0), "deep_dives": kinds.get("deep_dive", 0), "opportunity_updates": len(opportunity_ids)}

def _check_market_scout_links(data):
    report = _scout(data)
    if report is None:
        return []
    problems = []

    calls = report.get("tool_calls")
    call_ids = {
        _text(_compact_call_values(call).get("tool_call_id"))
        for call in (calls if isinstance(calls, list) else [])
        if isinstance(call, dict)
    }

    scout_candidates = report.get("candidates")
    scout_candidates = (
        scout_candidates if isinstance(scout_candidates, list) else []
    )
    scout_identities = {}
    for candidate_index, candidate in enumerate(scout_candidates):
        if not isinstance(candidate, dict):
            continue
        candidate_id = _text(candidate.get("candidate_id"))
        identity = candidate.get("identity")
        if candidate_id and isinstance(identity, dict):
            scout_identities[candidate_id] = identity

        evidence_ids = candidate.get("evidence_tool_call_ids")
        if not isinstance(evidence_ids, list):
            continue
        for evidence_id in evidence_ids:
            value = _text(evidence_id)
            if value not in call_ids:
                problems.append((
                    "market_scout_candidate_evidence_invalid:"
                    f"{candidate_index}:dangling:{value}",
                    "/market_scout_report",
                ))

    agenda = data.get("research_agenda")
    agenda = agenda if isinstance(agenda, dict) else {}
    agenda_candidates = agenda.get("candidates")
    agenda_candidates = (
        agenda_candidates if isinstance(agenda_candidates, list) else []
    )
    for index, candidate in enumerate(agenda_candidates):
        if not isinstance(candidate, dict):
            continue
        scout_id = candidate.get("scout_candidate_id")
        if scout_id is None:
            continue
        scout_id = _text(scout_id)
        if scout_id not in scout_identities:
            problems.append((
                f"market_scout_agenda_link_invalid:{index}:unknown",
                f"/research_agenda/candidates/{index}/scout_candidate_id",
            ))
            continue
        identity = scout_identities[scout_id]
        if _text(candidate.get("instrument")).casefold() != _text(
            identity.get("instrument")
        ).casefold():
            problems.append((
                f"market_scout_agenda_link_invalid:{index}:instrument",
                f"/research_agenda/candidates/{index}/instrument",
            ))
        if _text(candidate.get("strategy_family")).casefold() != _text(
            identity.get("strategy_family")
        ).casefold():
            problems.append((
                f"market_scout_agenda_link_invalid:{index}:strategy_family",
                f"/research_agenda/candidates/{index}/strategy_family",
            ))
    return problems


def _check_market_scout(data, *, validation_now):
    report = _scout(data)
    if report is None: return []
    problems = []
    if set(report) != {"scope", "budget", "tool_calls", "candidates", "budget_variance"}:
        problems.append(("market_scout_report_invalid:fields", "/market_scout_report"))
    problems.extend(_validate_market_scout_scope(
        report.get("scope"),
        pointer="/market_scout_report/scope",
    ))
    calls = report.get("tool_calls")
    if isinstance(calls, list):
        for index, call in enumerate(calls):
            if not isinstance(call, dict): continue
            compact = _compact_call_values(call)
            for problem in _validate_tool_call_provenance(compact, validation_now=validation_now):
                problems.append((f"market_scout_tool_provenance_invalid:{index}:{problem}", f"/market_scout_report/tool_calls/{index}"))
    budget = report.get("budget")
    budget = budget if isinstance(budget, dict) else {}
    usage = _derived_market_scout_usage(data)
    exceeded = sorted(field for field in MARKET_SCOUT_BUDGET_FIELDS if isinstance(budget.get(field), int) and not isinstance(budget.get(field), bool) and usage[field] > int(budget[field]))
    variance = report.get("budget_variance")
    pointer = "/market_scout_report/budget_variance"
    if not exceeded:
        if variance is not None: problems.append(("market_scout_budget_variance_invalid:unexpected", pointer))
    elif not isinstance(variance, dict): problems.append(("market_scout_budget_variance_invalid:required", pointer))
    else:
        if set(variance) != {"exceeded", "rationale"}: problems.append(("market_scout_budget_variance_invalid:fields", pointer))
        declared = variance.get("exceeded")
        if (not isinstance(declared, list) or sorted(map(_text_any, declared)) != exceeded):
            problems.append(("market_scout_budget_variance_invalid:exceeded", pointer))
        rationale = variance.get("rationale")
        if not isinstance(rationale, str) or not rationale.strip(): problems.append(("market_scout_budget_variance_invalid:rationale", pointer))
    return problems


def _portfolio_risk_references(data):
    snapshot = data.get("snapshot")
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    references = set()
    if snapshot: references.add("portfolio:account")
    for field in ("cash", "total_cash_value", "balances", "cash_pct"):
        if field in snapshot: references.add("portfolio:cash")
    for field, reference in (("positions", "portfolio:positions"), ("open_orders", "portfolio:open_orders"), ("order_instructions", "portfolio:instructions")):
        if field in snapshot: references.add(reference)
    for position in snapshot.get("positions") or ():
        if not isinstance(position, dict): continue
        identifier_fields = ("symbol", "contract_id_ex", "contract_id", "conid", "contractId")
        for field in identifier_fields:
            value = _text_any(position.get(field))
            if value: references.add(f"position:{value}".casefold())
        if _text_any(position.get("asset_class")).upper() == "STK" and not any(_text(position.get(f)) for f in identifier_fields):
            d = _text_any(position.get("contract_description"))
            if d: references.add(f"position:{d}".casefold())
    return {r.casefold() for r in references}

def _check_research_allocation(data):
    agenda = data.get("research_agenda")
    if not isinstance(agenda, dict): return []
    problems = []
    portfolio_references = _portfolio_risk_references(data)
    candidates = agenda.get("candidates")
    candidates = candidates if isinstance(candidates, list) else []
    for index, candidate in enumerate(candidates):
        if not isinstance(candidate, dict): continue
        pointer = f"/research_agenda/candidates/{index}/portfolio_risk_ref"
        ref = _text_any(candidate.get("portfolio_risk_ref"))
        if ref and ref.casefold() not in portfolio_references: problems.append((f"research_allocation_candidate_invalid:{index}:portfolio_risk_ref_unresolved", pointer))

    plan = agenda.get("allocation_plan")
    report = data.get("market_scout_report")
    budget = report.get("budget") if isinstance(report, dict) else None
    if isinstance(plan, dict) and isinstance(budget, dict):
        specialist_budget = budget.get("specialist_investigations")
        categories = ("new_opportunity", "existing_opportunity", "portfolio_risk", "follow_up")
        planned = [plan.get(c) for c in categories]
        if (isinstance(specialist_budget, int) and not isinstance(specialist_budget, bool) and all(isinstance(v, int) and not isinstance(v, bool) for v in planned) and sum(planned) > specialist_budget):
            problems.append(("research_allocation_plan_invalid:exceeds_specialist_investigations", "/research_agenda/allocation_plan"))
    return problems


def _check_decision_repetition_refs(data):
    decision = data.get("decision")
    if not isinstance(decision, dict): return []
    review = decision.get("repetition_review")
    if not isinstance(review, dict) or _text(review.get("disposition")) != "new_evidence": return []
    current_refs = _current_evidence_refs(data)
    evidence_delta = review.get("evidence_delta")
    if not isinstance(evidence_delta, list): return []
    finding_ids = {r[8:] for r in current_refs if r[:8] == "finding:"}
    bare_ids = {r.split(":", 1)[1] for r in current_refs}
    problems = []
    for index, ref in enumerate(evidence_delta):
        text = _text(ref)
        if text in current_refs or text in bare_ids: continue
        if not finding_ids: problems.append((f"decision_repetition_evidence_ref_invalid:{index}", f"/decision/repetition_review/evidence_delta/{index}"))
    return problems

_EVIDENCE_REF = re.compile(r"^(stage|finding):[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$")
_MAX_REF_CHARS = 160

def _check_learning_dispositions(data):
    rows = data.get("learning_stage_dispositions")
    stages = ("learning_audit", "meta_research", "self_improvement")
    missing = [] if _sparse_learning(data) else [
        (f"semantic_learning_disposition_missing:{stage}", "/learning_stage_dispositions")
        for stage in stages
        if not any(isinstance(row, dict) and _text(row.get("stage_id")) == stage for row in (rows if isinstance(rows, list) else ()))
    ]
    if not isinstance(rows, list): return missing
    current_refs = _current_evidence_refs(data)
    problems = missing
    for index, row in enumerate(rows):
        if not isinstance(row, dict): continue
        if _text(row.get("disposition")) == "no_change" and row.get("artifact_refs"):
            problems.append((f"learning_disposition_artifact_invalid:{index}:forbidden_for_no_change", f"/learning_stage_dispositions/{index}/artifact_refs"))
        evidence = row.get("evidence")
        if not isinstance(evidence, list): continue
        for ref_index, raw_ref in enumerate(evidence):
            ref = _text(raw_ref)
            if not ref or len(ref) > _MAX_REF_CHARS or _EVIDENCE_REF.fullmatch(ref) is None:
                problems.append((f"learning_disposition_evidence_invalid:{index}:invalid_ref:{ref_index}", f"/learning_stage_dispositions/{index}/evidence/{ref_index}"))
                continue
            if ref not in current_refs:
                problems.append((f"learning_disposition_evidence_invalid:{index}:dangling_ref:{ref}", f"/learning_stage_dispositions/{index}/evidence/{ref_index}"))
    return problems

def _check_stage_id_collisions(data):
    agenda = data.get("research_agenda")
    if not isinstance(agenda, dict) or not isinstance(agenda.get("candidates"), list): return []
    return [
        (f"cognitive_plan:duplicate_job:{_text(row.get('candidate_id'))}", f"/research_agenda/candidates/{index}/candidate_id")
        for index, row in enumerate(agenda["candidates"])
        if isinstance(row, dict) and row.get("selected") is True
        and _text(row.get("candidate_id")) in CORE_STAGE_IDS
    ]

CORE_STAGE_DEPENDENCIES = {
    "portfolio": [],
    "market_scout": ["portfolio"],
    "research_director": ["market_scout"],
    "memory_retrieval": ["research_director"],
    "evidence_arbitration": [],
    "portfolio_fit": ["evidence_arbitration"],
    "counterfactual": ["portfolio_fit"],
    "adversarial": ["counterfactual"],
    "governance_review": ["adversarial"],
    "decision": ["governance_review"],
    "learning_audit": ["decision"],
    "meta_research": ["learning_audit"],
    "self_improvement": ["meta_research"],
}

def _check_stage_dependencies(data):
    outputs = data.get("stage_outputs")
    stages = outputs if isinstance(outputs, dict) else {
        row.get("stage_id"): row for row in data.get("stage_status") or ()
        if isinstance(row, dict) and isinstance(row.get("stage_id"), str)
    }
    if _agenda_absent(data):
        specialists = _bound_specialists(data)
    else:
        agenda = data.get("research_agenda")
        specialists = [
            _text(row.get("candidate_id"))
            for row in (agenda.get("candidates") or ()) if isinstance(row, dict)
            and row.get("selected") is True
        ] if isinstance(agenda, dict) else []
    problems = []
    for stage, row in stages.items():
        if stage not in CORE_STAGE_IDS and stage not in specialists:
            continue
        if not isinstance(row, dict) or row.get("status") != "completed":
            continue
        dependencies = (
            specialists or ["memory_retrieval"]
            if stage == "evidence_arbitration"
            else CORE_STAGE_DEPENDENCIES.get(stage, ["memory_retrieval"])
        )
        blocked = sorted(
            dependency for dependency in dependencies
            if isinstance(stages.get(dependency), dict)
            and stages[dependency].get("status") != "completed"
        )
        if blocked:
            problems.append((
                f"cognitive_stage_completed_after_noncompleted_dependency:{stage}:{'|'.join(blocked)}",
                f"/stage_outputs/{stage}" if isinstance(outputs, dict) else "/stage_status",
            ))
    return problems

# schedule_ledger.py
INTERVENTIONS = frozenset({"none", "operator", "automation"})
TRIGGERS = frozenset({"scheduled", "manual", "recovery"})

# Fallback SCHEDULE.json; FEEDBACK.schedule_contract wins if present.
SCHEDULE_CONTRACT_FALLBACK = {"task_id": "Sovereign Research IBKR hourly v2", "anchor_at": "2026-09-20T12:57:00+00:00", "cadence_minutes": 60, "grace_minutes": 30}

def _schedule_contract(feedback):
    if isinstance(feedback, dict):
        contract = feedback.get("schedule_contract")
        if isinstance(contract, dict) and {"task_id", "anchor_at", "cadence_minutes", "grace_minutes"} <= set(contract): return contract
    return SCHEDULE_CONTRACT_FALLBACK

def _expected_slot_for_started_at(contract, started_at):
    anchor = _aware(contract.get("anchor_at"))
    if anchor is None: return None
    cadence = timedelta(minutes=int(contract["cadence_minutes"]))
    grace = timedelta(minutes=int(contract["grace_minutes"]))
    if started_at < anchor: return anchor if anchor - started_at <= grace else None
    slot_number = int((started_at - anchor).total_seconds() // cadence.total_seconds())
    preceding = anchor + slot_number * cadence
    following = preceding + cadence
    if following - started_at <= grace: return following
    return preceding

# Mirrors schedule_ledger.platform_run_id_errors' present-but-wrong checks
# only -- an ABSENT schema_version/task_id/platform_run_id_status is left
# alone because the real builder (semantic_candidate._fill_schedule_context_
# mechanics) fills each of those from the active schedule contract. task_id
# is compared against the CURRENT contract only for schema_version 2 (or
# absent, which the builder fills to 2); explicit legacy schema_version 1
# predates the current task_id and is not compared, matching committed
# pre-cutover accepted history.
def _check_schedule_context_identity(context, *, contract):
    problems = []
    version = context.get("schema_version")
    has_version = "schema_version" in context
    if has_version and (type(version) is not int or version not in (1, 2)):
        problems.append(("schedule_context_schema_version", "/schedule_context/schema_version"))
    legacy_v1 = has_version and version == 1
    if not legacy_v1 and "task_id" in context and context.get("task_id") != contract.get("task_id"):
        problems.append(("schedule_context_task_id", "/schedule_context/task_id"))
    run_id = context.get("platform_run_id")
    status = context.get("platform_run_id_status")
    if legacy_v1:
        if "platform_run_id_status" in context: problems.append(("schedule_context_platform_run_id_status", "/schedule_context/platform_run_id_status"))
        if "platform_run_id" in context and (not isinstance(run_id, str) or not run_id.strip()): problems.append(("schedule_context_platform_run_id", "/schedule_context/platform_run_id"))
    elif "platform_run_id_status" in context:
        if status not in ("observed", "unavailable"): problems.append(("schedule_context_platform_run_id_status", "/schedule_context/platform_run_id_status"))
        elif status == "unavailable" and run_id is not None: problems.append(("schedule_context_platform_run_id", "/schedule_context/platform_run_id"))
        elif status == "observed" and (not isinstance(run_id, str) or not run_id.strip()): problems.append(("schedule_context_platform_run_id", "/schedule_context/platform_run_id"))
    return problems

def _check_schedule_context(data, *, feedback):
    context = data.get("schedule_context")
    if not isinstance(context, dict): return []
    problems = []
    if context.get("intervention") not in INTERVENTIONS: problems.append(("schedule_context_intervention", "/schedule_context/intervention"))
    if context.get("trigger") not in TRIGGERS: problems.append(("schedule_context_trigger", "/schedule_context/trigger"))
    contract = _schedule_contract(feedback)
    expected = _aware(context.get("expected_slot"))
    started = _aware(context.get("started_at"))
    if expected is not None and started is not None:
        derived = _expected_slot_for_started_at(contract, started)
        if derived is not None and expected != derived: problems.append(("schedule_context_expected_slot_mismatch", "/schedule_context/expected_slot"))
    problems.extend(_check_schedule_context_identity(context, contract=contract))
    return problems


def _check_research_tool_provenance(data, *, validation_now):
    problems = []
    for r_index, row in enumerate(data.get("research") or ()):
        if not isinstance(row, dict): continue
        calls = row.get("tool_calls")
        if not isinstance(calls, list): continue
        for c_index, call in enumerate(calls):
            if not isinstance(call, dict): continue
            compact = _compact_call_values(call)
            for problem in _validate_tool_call_provenance(compact, validation_now=validation_now):
                problems.append((f"tool_provenance_invalid:{r_index}:{c_index}:{problem}", f"/research/{r_index}/tool_calls/{c_index}"))
    return problems

def _check_research_agenda(data):
    return _validate_research_agenda_drivers(
        data.get("research_agenda"),
        pointer="/research_agenda",
    )

def _check_forecast_assessment(data):
    decision = data.get("decision")
    assessment = decision.get("forecast_assessment") if isinstance(decision, dict) else None
    if assessment is None: return []
    return _validate_forecast_assessment(
        assessment,
        pointer="/decision/forecast_assessment",
        data=data,
        required=False,
    )

def _fix_for(base_code, code=""):
    if "web_sources_url_refs_mismatch" in code:
        return _FIXES["web_sources_url_refs_mismatch"]
    if "host_summary_result_not_nonempty_string" in code:
        return "For host_summary results, call.result must be a plain non-empty prose string."
    return _FIXES.get(base_code, "See runtime/host_feedback.py.")

_FIXES = {
    "web_sources_url_refs_mismatch": "Make source_refs (url/link) match web_sources.",
    "portfolio_risk_ref_unresolved": "Use portfolio:account/cash/positions/open_orders/instructions or position:<sym>.",
    "semantic_tool_call_missing": "Keep the helper row {producer, call:{tool_call_id,kind,tool,call:{action,arguments},result,provenance}} unchanged. call_id is not tool_call_id; do not flatten or rebuild the row.",
    "semantic_evidence_target_missing": "Add projection {extractor:'json_pointer_v1', bindings:[...]} or host_summary.",
    "semantic_capture_origin": "capture_origin: direct_connector_response/host_transcribed_response/host_summary.",
    "market_scout_report_invalid": "Keep market_scout_report scope/budget/tool_calls/candidates/budget_variance exact.",
    "research_agenda_invalid": "Keep research_agenda drivers shaped as dicts with observation/source/portfolio_relevance.",
    "forecast_assessment_invalid": "Use forecast_assessment with status/material_premise/rationale/forecast_ids and safe forecast IDs.",
    "evidence_call_invalid": "Check producer/tool/tool_call_id and projection. Binding keys are source_path and target_path, not source_pointer/target_pointer; each is a JSON pointer. Keep strict-core helper output unchanged.",
    "semantic_learning_disposition_missing": "Keep one row for learning_audit, meta_research and self_improvement, even no_change, until FEEDBACK permits sparse rows.",
    "cognitive_plan": "A selected specialist candidate_id must not reuse a core stage ID; use its own ID in stage_outputs and research[].specialist_stage_id.",
    "semantic_tool_call_id_conflict": "Two calls reuse one tool_call_id with different bodies; use a fresh id.",
    "schedule_context_intervention": "intervention: none/operator/automation",
    "research_allocation_plan_invalid": "allocation_plan counts must not exceed budget.specialist_investigations.",
    "market_scout_tool_provenance_invalid": "Fix web_sources (published_at<=retrieved_at, url in source_refs).",
    "evidence_projection_missing": "Add a call/projection whose result has this required snapshot target.",
    "semantic_selected_specialist_mismatch": "Selected candidate_id must equal a research[].specialist_stage_id.",
    "market_scout_budget_variance_invalid": "Raise the budget or add budget_variance {exceeded, rationale}.",
    "learning_disposition_evidence_invalid": "Ref must be stage:<id> (core/selected) or finding:<id> here.",
    "market_sessions_observed_at_mismatch": "observed_at must be within 15 minutes of as_of.",
    "decision_repetition_evidence_ref_invalid": "evidence_delta ref must be stage:<id> or finding:<id> here.",
    "schedule_context_expected_slot_mismatch": "Use copyScheduleContext(host_input FEEDBACK,{started_at,source_observed_at,trigger,intervention}); expected_slot is derived from this run, not copied from anchor_at or a prior candidate.",
    "cognitive_stage_completed_after_noncompleted_dependency": "A completed stage needs completed dependencies. Record blocked/skipped work honestly; if a pass ran and found gaps, use completed with partial evidence and blockers, not skipped. Do not fabricate a pass.",
    "tool_provenance_invalid": "Fix this research[] tool call's provenance (see detail suffix).",
    "decision_change_conditions_required": "Add 1-8 current-cycle change_conditions with exact id, condition, observation_rule, and stage:<id>/finding:<id> evidence refs.",
    "decision_repetition_review_required": "For an exact repeat, copy the required prior_cycle_id/disposition/evidence_delta/unresolved_question_ids/rationale contract from FEEDBACK.",
    "opportunity_event_id_reused": "Generate a new opportunity event_id for this cycle; never reuse a prior event_id.",
    "opportunity_state_mismatch": "Copy the opportunity's exact current ledger state into from_state and use only a legal transition.",
    "opportunity_transition_invalid": "Do not emit a same-state transition; use the documented revisit form or a legal lifecycle transition.",
    "opportunity_revisit_invalid": "Use an active ledger trigger_id and exact target_missing_information_id with current-cycle evidence.",
    "research_direction_committed_question_unaddressed": "Add the durable committed question to the current agenda and explicitly select or reject it with evidence-backed reasoning.",
    "research_binding_invalid": "Set specialist_stage_id to a candidate selected by the current research agenda; do not bind unselected work.",
    "worker_research_disposition_invalid": "Use one exact projected worker record ID with the allowed disposition/evidence/rationale/revisit_condition shape.",
    "worker_research_test_required": "Test one permitted primary worker record with non-empty current-cycle stage: or finding: evidence when the test is due.",
    "schedule_context_trigger": "trigger: scheduled/manual/recovery",
    "schedule_context_schema_version": "If present, schema_version must be 1 or 2 (int); omit it and the builder fills 2.",
    "schedule_context_task_id": "task_id must equal the schedule contract's task_id exactly.",
    "schedule_context_platform_run_id": "platform_run_id must be null (status unavailable) or a non-empty string (status observed); v1 requires a non-empty string.",
    "schedule_context_platform_run_id_status": "platform_run_id_status must be observed/unavailable; omit it on v1.",
    "semantic_stage_status_missing": "One stage_status row per core stage; if it did not run, say blocked/skipped.",
    "semantic_stage_status_invalid": "status: completed (only work you did), blocked or skipped.",
    "semantic_stage_status_list": "stage_status: list of {stage_id,status,summary,evidence,blockers,confidence}.",
}

def _base_code(code):
    prefix = code.split(":", 1)[0]
    return {"research_allocation_candidate_invalid": "portfolio_risk_ref_unresolved"}.get(prefix, prefix)

_ACCT = {"portfolio","account_orders","account_trades","saved_instructions","account_summary","balances"}
_SPTR = ("/snapshot","/order_instruction","/instruction_","/schedule_context","/decision/status","/cycle_id","/as_of","/source","/semantic_input_schema_version","/corrects_candidate_id","/unchanged_from_prior","/carry_forward","/learning_stage_dispositions","/mutation")
_SCODE = ("cognitive_stage_completed_after_noncompleted_dependency", "cognitive_plan:duplicate_job", "semantic_learning_disposition_missing", "semantic_stage_status_missing", "semantic_stage_status_invalid", "semantic_stage_status_list", "account_attestation","carry_forward_","semantic_attestation_","semantic_portfolio_","schedule_context","learning_disposition","duplicate_json_key","invalid_json","semantic_schema_version","credential","decision_status")

def _blocking(code, ptr, data):  # runtime strict core (#511); rest is warn-only
    if code.startswith(_SCODE) or ptr in ("", "/", "/decision") or ptr.startswith(_SPTR): return True
    head = code.split(":")
    if head[0] in ("evidence_producer_missing", "evidence_projection_missing"): return len(head) > 1 and head[1] in _ACCT
    m, rows = re.match(r"/evidence_calls/(\d+)", ptr), data.get("evidence_calls") or []
    if m and int(m.group(1)) < len(rows) and isinstance(rows[int(m.group(1))], dict): return _text(rows[int(m.group(1))].get("producer")) in _ACCT
    return False

def preflight(candidate_text, feedback_text=None):
    try:
        candidate = json.loads(
            candidate_text,
            object_pairs_hook=_reject_duplicate_json_keys,
        )
    except _DuplicateJSONKey as exc:
        return {
            "ok": False,
            "problems": [{
                "code": "duplicate_json_key",
                "where": "/",
                "fix": f"duplicate JSON key: {exc.key}; emit each object key exactly once.",
            }],
        }
    except (TypeError, ValueError) as exc:
        return {
            "ok": False,
            "problems": [{
                "code": "invalid_json",
                "where": "/",
                "fix": f"invalid JSON: {exc}",
            }],
        }
    if not isinstance(candidate, dict): return {"ok": False, "problems": [{"code": "invalid_json", "where": "/", "fix": "Top-level must be a JSON object."}]}
    candidate.setdefault("snapshot", {})
    if candidate.get("host_work") is not None:
        return {"ok": None, "problems": [], "validation_required": "Focused work requires Mac validation; this optional check does not certify it."}

    shape = _check_top_level_shape(candidate)
    if shape: return {"ok": False, "problems": sorted(shape, key=lambda p: (p["where"], p["code"]))}
    feedback = None
    if feedback_text:
        try: feedback = json.loads(feedback_text)
        except (TypeError, ValueError): feedback = None
        if not isinstance(feedback, dict): feedback = None

    validation_now = datetime.now(timezone.utc)
    _normalize_stale_specialist_stage_ids(candidate)
    _drop_redundant_nested_evidence_calls(candidate)
    _derive_absent_targets(candidate)
    raw = [(code, pointer) for code, pointer, _detail in _probe_structural(candidate)]
    raw.extend(_check_evidence_coverage(candidate, validation_now=validation_now))
    raw.extend(_check_market_sessions(candidate))
    raw.extend(_check_market_scout(candidate, validation_now=validation_now))
    raw.extend(_check_market_scout_links(candidate))
    raw.extend(_check_research_agenda(candidate))
    raw.extend(_check_research_allocation(candidate))
    raw.extend(_check_forecast_assessment(candidate))
    raw.extend(_check_decision_repetition_refs(candidate))
    raw.extend(_check_learning_dispositions(candidate))
    raw.extend(_check_stage_id_collisions(candidate))
    raw.extend(_check_stage_status(candidate))
    raw.extend(_check_stage_dependencies(candidate))
    raw.extend(_check_schedule_context(candidate, feedback=feedback))
    raw.extend(_check_research_tool_provenance(candidate, validation_now=validation_now))

    seen, problems = set(), []
    for code, pointer in raw:
        key = (code, pointer)
        if key in seen: continue
        seen.add(key)
        problems.append({"code": code, "where": pointer, "blocking": _blocking(code, pointer, candidate), "fix": _fix_for(_base_code(code), code)})
    problems.sort(key=lambda p: (p["where"], p["code"]))
    return {"ok": not any(p["blocking"] for p in problems), "problems": problems}

def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        print("usage: preflight.py candidate.json [FEEDBACK.json]", file=sys.stderr)
        return 2
    candidate_text = open(argv[0], encoding="utf-8").read()
    feedback_text = open(argv[1], encoding="utf-8").read() if len(argv) > 1 else None
    print(json.dumps(preflight(candidate_text, feedback_text), indent=1))
    return 0

if __name__ == "__main__": raise SystemExit(main())

# NOTES: research_direction_committed_question_unaddressed and decision_repetition's
# "required" gate need a FEEDBACK.json journal projection this profile never produced;
# validate_capture and market_scout stage/candidate-identity checks yield no requested code.
