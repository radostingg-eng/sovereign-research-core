"""Durable research-tree nodes projected from ``TREE`` findings.

Trade opportunities persist across cycles via the opportunity ledger, but a
higher-level research thread -- "prediction markets as a venue", "the
congressional-trade strategy family", "early assignment mechanics" -- has no
durable state at all. It is a free-text ``findings`` entry one cycle and gone
the next, so a multi-cycle exploration of a venue or strategy family is lost
the moment the twenty-cycle recent window moves past it.

The convention: a finding whose ``statement`` begins with ``TREE`` (case
insensitive) names a node by a lowercase slug path and optionally updates its
status::

    TREE <path> [open|exploring|parked|blocked|promoted|retired|done] <free text>

The path is folded to lowercase before validation, so ``Strategy/GARP`` and
``strategy/garp`` name the same node. A trailing colon after the path or the
bracket is tolerated. A missing or unrecognised status leaves the node's
previous status untouched (``open`` for a brand-new node). Anything that does
not parse is simply not a node update -- never raised, never refused.

This module never decides which nodes to pursue, only makes what has already
been named and touched visible across the inputs that produced a valid
receipt, however old.
"""

from __future__ import annotations

import json
import re

from typing import Any, Mapping, Sequence

from .timestamps import effective_as_of, parse_iso_timestamp

# 50 nodes at the 400-char latest-text cap serialize to roughly 36 KB, and
# even 40 of them run to roughly 29 KB -- both well past the ~12 KB budget
# once every node actually carries a full-length ``latest``. Measured
# (runtime/research_tree.py worked example, 2026-10): a 50-node array of
# maximal nodes does not fit, so the cap stays at 40; the per-serialize
# MAX_SERIALIZED_BYTES check below is what actually protects the budget in
# the common case where most ``latest`` strings are far shorter than 400
# characters.
MAX_NODES_SHOWN = 40
MAX_SERIALIZED_BYTES = 12 * 1024
MAX_LATEST_TEXT_CHARS = 400
MAX_OMITTED_NODES_LISTED = 150

# An "effectively unlimited" window for strategy_coverage.load_accepted_inputs
# so the tree sees every accepted cycle in history rather than its usual
# twenty-cycle recent slice. See ``load_all_accepted_inputs`` below.
ALL_HISTORY_LIMIT = 1_000_000

RESEARCH_TREE_SYNTAX = (
    "TREE <path> [open|exploring|parked|blocked|promoted|retired|done] "
    "<text> as a finding statement"
)

_STATUSES = frozenset(
    {"open", "exploring", "parked", "blocked", "promoted", "retired", "done"}
)
_DONE_STATUSES = frozenset({"retired", "done"})

# Strategy families reuse snake_case ledger names (e.g. ``deep_value_fcf``),
# so the underscore belongs in the segment alphabet alongside dot and
# hyphen.
_SEGMENT = r"[a-z0-9][a-z0-9_.-]{0,63}"
# root/slug at least: a lone word is almost always a malformed statement.
_PATH_PATTERN = re.compile(rf"^{_SEGMENT}(?:/{_SEGMENT}){{1,4}}$")

# ``tree`` must be followed by whitespace, so "TREEHOUSE renovation" never
# matches: the keyword check is not just a prefix test. The path is captured
# up to the first whitespace, bracket, or colon so a bracketed status or a
# trailing colon immediately after the path is never swallowed into it.
_TREE_PATTERN = re.compile(
    r"^\s*tree\s+(?P<path>[^\s\[\]:]+)\s*"
    r"(?:\[\s*(?P<status>[^\]]*)\s*\])?\s*:?\s*"
    r"(?P<text>.*)$",
    re.IGNORECASE | re.DOTALL,
)


def _parse_tree_statement(
    statement: Any,
) -> tuple[str, str | None, str] | None:
    """Return ``(path, status_or_None, text)``, or ``None`` if not a
    well-formed ``TREE`` update. ``status`` is ``None`` when the bracket was
    absent or held a value outside the known status set."""
    if not isinstance(statement, str):
        return None
    match = _TREE_PATTERN.match(statement)
    if match is None:
        return None
    path = match.group("path").strip().lower()
    if not _PATH_PATTERN.match(path):
        return None
    status = match.group("status")
    if status is not None:
        status = status.strip().lower()
        if status not in _STATUSES:
            status = None
    return path, status, match.group("text").strip()


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit - 3] + "..."


def _priority_key(node: Mapping[str, Any]) -> tuple[int, float, str]:
    """Active nodes first, most recently touched first within each group."""
    active = 0 if node.get("status") not in _DONE_STATUSES else 1
    parsed = parse_iso_timestamp(str(node.get("last_touched") or ""))
    recency = -parsed.timestamp() if parsed is not None else float("inf")
    return (active, recency, str(node.get("path")))


def research_tree_summary(
    inputs: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Project every ``TREE`` node touched across ``inputs`` (chronological,
    already-accepted cycles) into a bounded FEEDBACK block.

    Each cycle is folded once per path before touching the running node: a
    cycle that names the same path twice only counts as one touch, and its
    last statement for that path wins.
    """
    nodes: dict[str, dict[str, Any]] = {}
    for data in inputs:
        if not isinstance(data, Mapping):
            continue
        findings = data.get("findings")
        if not isinstance(findings, Sequence) or isinstance(
            findings, (str, bytes),
        ):
            continue
        as_of = effective_as_of(data)
        cycle_id = data.get("cycle_id")
        per_cycle: dict[str, tuple[str | None, str, Any]] = {}
        for finding in findings:
            if not isinstance(finding, Mapping):
                continue
            parsed = _parse_tree_statement(finding.get("statement"))
            if parsed is None:
                continue
            path, status, text = parsed
            per_cycle[path] = (status, text, finding.get("id"))
        for path, (status, text, finding_id) in per_cycle.items():
            node = nodes.get(path)
            if node is None:
                node = {
                    "path": path,
                    "depth": path.count("/") + 1,
                    "root": path.split("/", 1)[0],
                    "status": "open",
                    "touches": 0,
                    "first_seen": as_of,
                }
                nodes[path] = node
            node["touches"] += 1
            node["last_touched"] = as_of
            node["cycle_id"] = cycle_id
            node["finding_id"] = finding_id
            if status is not None:
                node["status"] = status
            node["latest"] = _truncate(text, MAX_LATEST_TEXT_CHARS)

    ordered = sorted(nodes.values(), key=_priority_key)
    shown: list[dict[str, Any]] = []
    for node in ordered:
        if len(shown) >= MAX_NODES_SHOWN:
            break
        candidate = shown + [node]
        # The first node is always kept even if it alone exceeds the budget;
        # dropping it would return an empty list despite a touched node
        # existing, which is worse than one oversized entry.
        if shown and len(json.dumps(candidate)) > MAX_SERIALIZED_BYTES:
            break
        shown.append(node)

    # A node dropped by the cap or the budget must not vanish without a
    # trace: list it by path and status (never its full ``latest`` text, or
    # the omitted list would itself blow the budget it exists to protect).
    # Past MAX_OMITTED_NODES_LISTED the running ``omitted`` count below is
    # the only remaining trace, which is the point at which itemising adds
    # more bytes than it tells the host.
    omitted_nodes = [
        f"{node['path']} [{node['status']}]"
        for node in ordered[len(shown):]
    ][:MAX_OMITTED_NODES_LISTED]

    return {
        "syntax": RESEARCH_TREE_SYNTAX,
        "node_count": len(nodes),
        "shown": len(shown),
        "omitted": len(nodes) - len(shown),
        "nodes": shown,
        "omitted_nodes": omitted_nodes,
    }


def load_all_accepted_inputs(
    input_dir: Any,
    records: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Every accepted input across the full admitted history.

    Research-tree nodes are meant to persist across many cycles, so capping
    to the same twenty-cycle recent window ``recent_reasoning`` and
    ``strategy_coverage`` use would make a node's second mention invisible
    the moment the twentieth later accepted cycle lands.
    ``strategy_coverage.load_accepted_inputs`` already determines acceptance
    from a causal cycle-receipt match (refused, malformed, pending, or
    rewritten inputs are excluded); this only removes its recent-window cap.
    """
    from .strategy_coverage import load_accepted_inputs

    selected, _selection = load_accepted_inputs(
        input_dir, records, limit=ALL_HISTORY_LIMIT,
    )
    return selected
