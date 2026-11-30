"""Stable root-cause fingerprints for host input refusals."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Sequence

REFUSAL_FINGERPRINT_SCHEMA_VERSION = 1
_SIMPLE_CODE = re.compile(r"^[a-z][a-z0-9_]*$")


def _root_code(value: Any) -> str:
    raw = str(value).strip()
    if not raw:
        return ""
    name, separator, detail = raw.partition(":")
    name = name.strip()
    if (
        name == "semantic_candidate_invalid"
        and separator
        and detail
    ):
        nested = detail.split("|", 1)[0].split(":", 1)[0].strip()
        if _SIMPLE_CODE.fullmatch(nested):
            return nested
    return name


def canonical_refusal_codes(codes: Sequence[Any] | Any) -> tuple[str, ...]:
    """Return stable root-cause code names, deduplicated and sorted."""
    if isinstance(codes, (str, bytes)):
        values = [codes]
    else:
        try:
            values = list(codes)
        except TypeError:
            values = [codes]
    normalized = sorted({_root_code(value) for value in values if _root_code(value)})
    if not normalized:
        raise ValueError("refusal_fingerprint_requires_code")
    return tuple(normalized)


def refusal_fingerprint(codes: Sequence[Any] | Any) -> str:
    """Return a deterministic class fingerprint independent of candidate bytes."""
    canonical_codes = canonical_refusal_codes(codes)
    payload = {
        "schema_version": REFUSAL_FINGERPRINT_SCHEMA_VERSION,
        "codes": list(canonical_codes),
    }
    canonical_bytes = json.dumps(
        payload,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    digest = hashlib.sha256(canonical_bytes).hexdigest()
    return f"rfp-v{REFUSAL_FINGERPRINT_SCHEMA_VERSION}-{digest}"
