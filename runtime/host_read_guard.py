"""Keep journal citations, but never publish a host-readable audit locator."""
from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Any, Mapping
from urllib.parse import unquote, urlsplit



def audit_locator(value: str) -> bool:
    text = value.strip().replace("\\", "/")
    if not text or (
        any(character.isspace() for character in text)
        and not text.startswith(("/", "./", "../", "audit/"))
    ):
        return False
    try:
        parsed = urlsplit(text)
    except ValueError:
        return False
    if parsed.scheme in {"http", "https"}:
        path = unquote(parsed.path)
        # Any profile repository: core does not know which one is attached,
        # so only the path inside the repository is judged, never its name.
        repository = (
            r"^/repos/[^/]+/[^/]+(?=/)" if parsed.hostname == "api.github.com"
            else r"^/[^/]+/[^/]+(?=/)"
        )
        inside = re.match(repository, path)
        if parsed.hostname not in {
            "github.com", "api.github.com", "raw.githubusercontent.com",
        } or not inside:
            return False
        path = path[inside.end():]
    elif parsed.scheme in {"file", "repo"}:
        path = unquote("/" + parsed.netloc + parsed.path)
    elif re.match(r"^[A-Za-z]:/", text):
        path = unquote(text)
    elif parsed.scheme:
        return False
    else:
        path = unquote(parsed.path)
    return any(part.casefold() == "audit" for part in PurePosixPath(path).parts)


def hide_audit_locators(value: Any) -> tuple[Any, list[str]]:
    """Copy a read projection, replacing forbidden file locators with null."""
    hidden: list[str] = []

    def visit(item: Any, pointer: str) -> Any:
        if isinstance(item, str) and audit_locator(item):
            hidden.append(f"blocked_audit_read:{pointer or '/'}")
            return None
        if isinstance(item, Mapping):
            result = {}
            for key, child in item.items():
                if isinstance(key, str) and audit_locator(key):
                    hidden.append(f"blocked_audit_read_key:{pointer or '/'}")
                    continue
                result[key] = visit(
                    child, pointer + "/" + str(key).replace("~", "~0").replace("/", "~1"),
                )
            return result
        if isinstance(item, list):
            return [visit(child, f"{pointer}/{index}") for index, child in enumerate(item)]
        return item

    return visit(value, ""), sorted(hidden)


def protect_host_reads(payload: Mapping[str, Any]) -> dict[str, Any]:
    result, hidden = hide_audit_locators(payload)
    if hidden:
        previous = result.get("host_read_warnings")
        previous = previous if isinstance(previous, list) else []
        result["host_read_warnings"] = sorted(set(
            [value for value in previous if isinstance(value, str)] + hidden
        ))
    return result
