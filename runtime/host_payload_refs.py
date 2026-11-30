"""Lossless host references and inline grouping of repeated refusal guidance."""
from __future__ import annotations

import copy
import json
import re
from collections import Counter
from typing import Any, Mapping

POOL = "shared"
PREFIX = f"#/{POOL}/"
GUIDANCE_FORMAT = "details_v1"
# Keep refusal guidance, the guide and JS preflight directly readable.
INLINE = frozenset({"retry_contract", "refused", "admission",
                    "schedule_contract", "next_run_guide", "diet"})
INLINE_KEYS = INLINE | frozenset({
    "warning", "warnings", "quality_warnings", "admission_warnings",
    "receipt_warnings", "operator_warning", "operator_warnings",
    "safety_warning", "safety_warnings", "what_to_fix", "fix", "means",
    "refusal", "refusals", "refusal_reason", "refusal_reasons",
    "refused_candidates", "transmit_flag", "do_not_transmit_if",
    "operator_brief", "preflight",
})
SAFETY_TEXT = re.compile(
    r"\b(?:do\s+not|never)\s+(?:submit|transmit)\b", re.IGNORECASE)


def _encoded(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def has_encoding(payload: Any) -> bool:
    return isinstance(payload, Mapping) and (
        POOL in payload or isinstance(payload.get("refused"), list)
        and any(isinstance(row, Mapping) and row.get("guidance_format") == GUIDANCE_FORMAT
                for row in payload["refused"]))


def _group_refusals(payload: Mapping[str, Any]) -> dict[str, Any]:
    rows = payload.get("refused")
    if not isinstance(rows, list):
        return dict(payload)
    result = []
    for row in rows:
        entries = row.get("what_to_fix") if isinstance(row, Mapping) else None
        if (not isinstance(entries, list) or "guidance_format" in row
                or any(isinstance(entry, Mapping) and "details" in entry for entry in entries)):
            result.append(row)
            continue
        grouped = []
        index = 0
        while index < len(entries):
            entry = entries[index]
            if not isinstance(entry, Mapping) or not all(
                    isinstance(entry.get(key), str) for key in ("code", "means", "fix", "detail")):
                grouped.append(entry)
                index += 1
                continue
            base = {key: value for key, value in entry.items() if key != "detail"}
            signature = _encoded(base)
            details = [entry["detail"]]
            end = index + 1
            while end < len(entries):
                other = entries[end]
                if (not isinstance(other, Mapping) or not isinstance(other.get("detail"), str)
                        or _encoded({key: value for key, value in other.items()
                                     if key != "detail"}) != signature):
                    break
                details.append(other["detail"])
                end += 1
            grouped.append({**base, "details": details} if len(details) > 1 else entry)
            index = end
        candidate = {**row, "guidance_format": GUIDANCE_FORMAT, "what_to_fix": grouped}
        result.append(candidate if len(grouped) < len(entries)
                      and len(_encoded(candidate).encode("utf-8")) < len(_encoded(row).encode("utf-8"))
                      else row)
    return {**payload, "refused": result}


def _expand_refusals(payload: Mapping[str, Any]) -> dict[str, Any]:
    rows = payload.get("refused")
    if not isinstance(rows, list):
        return dict(payload)
    result = []
    for row in rows:
        if not isinstance(row, Mapping) or row.get("guidance_format") != GUIDANCE_FORMAT:
            result.append(row)
            continue
        entries = row.get("what_to_fix")
        if not isinstance(entries, list):
            raise ValueError("Invalid grouped refusal guidance")
        restored = []
        for entry in entries:
            if isinstance(entry, Mapping) and "details" in entry:
                details = entry["details"]
                if ("detail" in entry or not isinstance(details, list) or len(details) < 2
                        or not all(isinstance(value, str) for value in details)
                        or not all(isinstance(entry.get(key), str) for key in ("code", "means", "fix"))):
                    raise ValueError("Invalid grouped refusal details")
                base = {key: value for key, value in entry.items() if key != "details"}
                restored.extend({**copy.deepcopy(base), "detail": detail} for detail in details)
            else:
                restored.append(copy.deepcopy(entry))
        result.append({**{key: value for key, value in row.items()
                          if key != "guidance_format"}, "what_to_fix": restored})
    return {**payload, "refused": result}


def _protects_item(value: Any) -> bool:
    """A warning must stay on its item, even if the whole item repeats."""
    if isinstance(value, str):
        return SAFETY_TEXT.search(value) is not None
    if isinstance(value, Mapping):
        return any(key in INLINE_KEYS or _protects_item(item)
                   for key, item in value.items())
    if isinstance(value, list):
        return any(_protects_item(item) for item in value)
    return False


def expand(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Restore host references and inline guidance to their original rows."""
    pool = payload.get(POOL)
    if not isinstance(pool, Mapping):
        return _expand_refusals(payload)

    def visit(value: Any) -> Any:
        if isinstance(value, Mapping):
            if set(value) == {"$ref"}:
                ref = value["$ref"]
                if isinstance(ref, str) and ref.startswith(PREFIX):
                    return copy.deepcopy(pool[ref[len(PREFIX):]])
            return {key: visit(item) for key, item in value.items()}
        if isinstance(value, list):
            return [visit(item) for item in value]
        return value

    return _expand_refusals({
        key: visit(value) for key, value in payload.items() if key != POOL})


def compact(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Factor neutral values; identical refusal fixes stay inline per group."""
    original = expand(payload)
    payload = _group_refusals(original)
    counts: Counter[str] = Counter()

    def count(value: Any) -> None:
        encoded = _encoded(value)
        if len(encoded) > 40 and not _protects_item(value):
            counts[encoded] += 1
        if isinstance(value, Mapping):
            for key, item in value.items():
                if key not in INLINE_KEYS:
                    count(item)
        elif isinstance(value, list):
            for item in value:
                count(item)

    for key, value in payload.items():
        if key not in INLINE_KEYS:
            count(value)
    pool: dict[str, Any] = {}
    refs: dict[str, dict[str, str]] = {}

    def visit(value: Any, *, inline: bool = False, root: bool = False) -> Any:
        encoded = _encoded(value)
        if not inline and not root and not _protects_item(value):
            if encoded in refs:
                return refs[encoded]
            name = str(len(pool))
            ref = {"$ref": PREFIX + name}
            occurrences = counts[encoded]
            size = len(encoded.encode("utf-8"))
            if (occurrences > 1 and size * occurrences
                    > size + len(_encoded(ref)) * occurrences
                    + len(_encoded(name)) + 2):
                pool[name] = copy.deepcopy(value)
                refs[encoded] = ref
                return ref
        if isinstance(value, Mapping):
            return {key: visit(item, inline=inline or key in INLINE_KEYS)
                    for key, item in value.items()}
        if isinstance(value, list):
            return [visit(item, inline=inline) for item in value]
        return value

    result = {key: value if key in INLINE_KEYS else visit(
                  value, root=key == "next_candidate_template")
              for key, value in payload.items()}
    if pool:
        diet = result.pop("diet", None)
        result[POOL] = pool
        if "diet" in payload:
            result["diet"] = diet
    # An ancestor replaced by a reference can suppress repetitions below it.
    # Compare actual bytes rather than relying on the initial occurrence count.
    return result if len(_encoded(result).encode("utf-8")) < len(
        _encoded(original).encode("utf-8")) else dict(original)
