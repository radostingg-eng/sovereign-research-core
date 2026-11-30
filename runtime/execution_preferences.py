"""Quote policy comes from each run's option reads, not a profile setting.

NEXT_RUN carries ``auto_from_reads`` because its earlier evidence cannot
establish the next run's tier. The host resolves every leg it stages:
REALTIME uses live pricing, DELAYED uses the existing conservative check
rule, and frozen or unknown quotes are not eligible for staging.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable


AUTO_FROM_READS = "auto_from_reads"
LIVE_ONLY = "live_only"
DELAYED_OK_WITH_CHECK = "delayed_ok_with_check"
NO_STAGING = "no_staging"
QUOTE_POLICIES = (AUTO_FROM_READS, LIVE_ONLY, DELAYED_OK_WITH_CHECK)
# How NEXT_RUN's roll run may price a roll or a close (#626): its
# quote_policy decides, the same for both; the operator checks the live
# price before transmitting (prompts/host-task.md QUOTE POLICY).
QUOTE_RULE = (
    "(never frozen or off-hours; DELAYED only under delayed_ok_with_check, "
    "with its check line; resolve from this run's option reads, not "
    "NEXT_RUN's past reads or a profile setting)")
# What a staged roll or close must read so its card's market odds come from
# the chain (runtime/option_payoff odds_source; ops/decision_quality DQ4
# counts no other): the FEEDBACK roll_run guide says it whole, the NEXT_RUN
# roll_run label in short (its words paid for by a shorter label: NEXT_RUN
# is at its cap).
LEG_READ_RULE = (
    "Before staging, read each leg you stage (both legs of a roll, a "
    "close's contract) from IBKR in this run with a price snapshot of its "
    "conid that returns its IV (option-midpoint-iv), and keep that call "
    "with its "
    "result in a research row's tool_calls: the card's market odds count "
    "only from that read (DQ4), never from a volatility typed into the "
    "instruction or implied by the premium")
LEG_READ_POINTER = ", each staged leg read with its IV this run"


def quote_policy(profile_root: Path | str | None) -> tuple[str, list[str]]:
    """Compatibility entrypoint; no profile file chooses the quote tier."""
    return AUTO_FROM_READS, []


def resolve_quote_policy(quote_types: Iterable[Any]) -> str:
    """All staged legs must be known and usable; a stock read cannot vote."""
    statuses = [str(value or "").strip().upper() for value in quote_types]
    if not statuses or any(
            value not in ("LIVE", "REALTIME", "DELAYED") for value in statuses):
        return NO_STAGING
    return DELAYED_OK_WITH_CHECK if "DELAYED" in statuses else LIVE_ONLY


def quote_policy_note(quote_types: Iterable[Any]) -> dict[str, str]:
    statuses = [str(value or "").strip().upper() for value in quote_types]
    policy = resolve_quote_policy(statuses)
    tier = (("DELAYED" if policy == DELAYED_OK_WITH_CHECK else "REALTIME")
            if policy != NO_STAGING else
            "FROZEN" if any("FROZEN" in value for value in statuses) else "UNKNOWN")
    message = (
        "priced from DELAYED quotes: check the live bid/ask before transmitting"
        if policy == DELAYED_OK_WITH_CHECK else
        "priced from REALTIME quotes (live_only)" if policy == LIVE_ONLY else
        f"{tier} option quotes: not eligible for staging")
    return {"policy": policy, "tier": tier, "message": message}
