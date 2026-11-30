"""Operator switches committed in ``operator/protocol_switches.json`` (#416).

Every FEEDBACK writer (the Mac primary and the Actions fallback) reads the same
committed file, so turning a template switch on is one reviewed commit rather
than a launchd and workflow environment edit. An explicitly set executor
environment variable still wins, so a canary or the parity harness can force a
switch either way. Any problem in the file turns every switch off: the old
template is always the safe side, because admission keeps accepting it.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Mapping


SWITCHES_PATH = Path("operator/protocol_switches.json")
SCHEMA_VERSION = 1
KNOWN_SWITCHES = frozenset({
    "SOVEREIGN_PROTOCOL_V2_SLICE1_TEMPLATE",
    "SOVEREIGN_PROTOCOL_V2_SLICE2_TEMPLATE",
    "SOVEREIGN_PROTOCOL_V2_SLICE3_TEMPLATE",
    "SOVEREIGN_PROTOCOL_V2_SLICE4_TEMPLATE",
    "SOVEREIGN_PROTOCOL_V2_SLICE5_TEMPLATE",
})
_ON = frozenset({"1", "true", "yes", "on"})


def validate_switches(data: Any) -> list[str]:
    if not isinstance(data, Mapping) or set(data) != {"schema_version", "switches"}:
        return ["schema_invalid"]
    if type(data["schema_version"]) is not int or data["schema_version"] != SCHEMA_VERSION:
        return ["schema_version_invalid"]
    switches = data["switches"]
    if not isinstance(switches, Mapping):
        return ["switches_not_object"]
    problems = []
    for name, value in switches.items():
        if name not in KNOWN_SWITCHES:
            problems.append(f"unknown_switch:{name}")
        elif type(value) is not bool:
            problems.append(f"value_not_bool:{name}")
    return problems


def load_switches(profile_root: Path | str) -> tuple[dict[str, bool], list[str]]:
    path = Path(profile_root) / SWITCHES_PATH
    if not path.exists():
        return {}, []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        return {}, [f"unreadable:{type(error).__name__}"]
    problems = validate_switches(data)
    if problems:
        return {}, problems
    return dict(data["switches"]), []


def switch_on(
    name: str,
    *,
    environ: Mapping[str, str] | None = None,
    profile_root: Path | str | None = None,
) -> bool:
    if name not in KNOWN_SWITCHES:
        raise ValueError(f"unknown operator switch: {name}")
    env = os.environ if environ is None else environ
    explicit = str(env.get(name, "")).strip().lower()
    if explicit:
        return explicit in _ON
    if profile_root is None:
        return False
    return load_switches(profile_root)[0].get(name, False)
