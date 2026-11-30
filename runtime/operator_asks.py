"""IBKR outcome policy and informational recommendations, without invented answers."""
from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any, Mapping

INFORMATIONAL = frozenset({"hold", "nothing", "do_not_sell", "do not sell"})
_ROW = re.compile(
    r"^\|\s*(?P<name>[^|]+?)\s*\|\s*(?P<version>thesis:[^|\s]+:v\d+)\s*\|"
    r"\s*(?P<word>[a-z]+)\s*\|\s*(?P<card>card:recommendation:[^|]+?)\s*\|\s*$")


def informational(word: Any) -> bool:
    return isinstance(word, str) and word.strip().lower() in INFORMATIONAL


def recommendation_history(reports: Path, *, before: str | None = None
                           ) -> dict[str, dict[str, str]]:
    """Latest published recommendation per name, including information
    omitted from later digests because its version and action did not change."""
    latest = {}
    for path in sorted(reports.glob("digest-*.md")):
        day = path.name[7:-3]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) or (
                before is not None and day >= before):
            continue
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if match := _ROW.fullmatch(line):
                row = match.groupdict()
                row["name"] = row["name"].upper().replace(" ", ".")
                latest[row["name"]] = {**row, "day": day}
    return latest


def recommendation_card(symbol: str, version: str, word: str,
                        previous: Mapping[str, str] | None = None) -> str:
    """Keep legacy IDs, but never let an answer to hold silence a new sale."""
    base = f"card:recommendation:{symbol}:{version}"
    if not previous or previous["version"] != version:
        return base
    if previous["word"] == word:
        return previous["card"]
    revision = re.search(r":action:[a-z]+:(\d+)$", previous["card"])
    number = int(revision.group(1)) + 1 if revision else 1
    return f"{base}:action:{word}:{number}"


def view_comparison(version: Mapping[str, Any], rationale: str) -> str:
    """Show the recorded comparison, never infer agreement from his preference."""
    views = [v for v in version.get("operator_views") or ()
             if isinstance(v, Mapping) and v.get("words") and v.get("at")]
    view = max(views, key=lambda v: str(v["at"]), default=None)
    stated = f'"{view["words"]}", {view["at"]}' if view else "none recorded"
    declared = re.search(
        r"This recommendation:\s*([^\n|]+)", rationale, re.IGNORECASE)
    comparison = (declared.group(1).strip() if declared else
                  "not assessed: no computed comparison recorded")
    return f"Your stated view: {stated} | This recommendation: {comparison}"


def comparison_status(line: str, payoff: Mapping[str, Any]) -> str:
    """A declared stance needs a named metric and a matching computed value.

    Dates and numbers in the quoted preference do not prove independence.
    Missing comparisons remain unmeasured, not agreement.
    """
    if "Your stated view: none recorded" in line:
        return "no_view"
    reason = line.partition("This recommendation:")[2].strip().lower()
    if reason.startswith("not assessed"):
        return "missing"
    fields = {"thesis_value_per_share", "thesis_ev_per_share", "delta_sold",
              "risk_neutral_above", "risk_neutral_below", "net_credit",
              "keep", "roll", "close", "assign", "margin"}
    blocks = [payoff, payoff.get("alternatives") or {}, payoff.get("payoff_numbers") or {}]
    values = [v for block in blocks if isinstance(block, Mapping)
              for k, v in block.items()
              if isinstance(v, (int, float)) and not isinstance(v, bool)
              and k in fields and math.isfinite(v)]
    numbers = [float(n) for n in re.findall(r"(?<![\w])[-+]?\d+(?:\.\d+)?", reason)]
    computed = (bool(re.search(r"\b(?:ev|value|odds|delta|credit|gap|payout)\b", reason))
                and any(abs(n - round(v, 2)) < 0.011
                        or abs(n - round(v * 100, 2)) < 0.011
                        for n in numbers for v in values))
    if reason.startswith("differs:"):
        return "differs" if computed else "missing"
    if reason.startswith("agrees by the numbers"):
        return "agrees" if computed else "deference_without_numbers"
    if re.search(r"\b(?:prefer|preference|defer|deferred|respect|agree)\b", reason):
        return "agrees" if computed else "deference_without_numbers"
    return "missing"
