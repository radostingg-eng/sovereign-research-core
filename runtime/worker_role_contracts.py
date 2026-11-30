"""Strict role-specific contracts for optional research workers."""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Mapping, Sequence

from .event_probabilities import (
    EVENT_PROBABILITIES_ROLE,
    event_probabilities_digest,
)

ROLE_OUTPUT_CONTRACT_VERSION = 3
SUPPORTED_ROLE_OUTPUT_CONTRACT_VERSIONS = frozenset({1, 2, 3})
FALSIFICATION_FIELD = "falsification_conditions"
FALSIFICATION_FIELDS = frozenset({
    "claim",
    "condition",
    "evidence_needed",
})
FALSIFICATION_TEXT_LIMIT = 600
LEADS_FIELD = "leads"
MAX_LEADS = 3
LEAD_FIELDS = frozenset({
    "instrument_or_theme",
    "strategy_family",
    "mechanism_or_thesis",
    "why_now",
    "strongest_primary_evidence",
    "strongest_counterevidence",
    "cheap_test",
    "novelty_vs_existing",
})
LEAD_TEXT_LIMIT = 600
COMMON_FIELDS_V1 = frozenset({
    "summary",
    "uncertainties",
    "suggested_next_question",
})
COMMON_FIELDS = COMMON_FIELDS_V1 | {FALSIFICATION_FIELD}
ROLE_SPECIFIC_FIELDS = {
    "primary_frame": frozenset({
        "hypotheses",
        "evidence_needed",
        "counterevidence",
    }),
    "evidence_map": frozenset({
        "claims_to_verify",
        "primary_sources",
        "evidence_gaps",
        "conflict_checks",
    }),
    "adversarial_challenge": frozenset({
        "challenged_claims",
        "disconfirming_evidence_needed",
        "failure_modes",
        "alternative_explanations",
    }),
    "independent_synthesis": frozenset({
        "agreements",
        "disagreements",
        "independent_conclusion",
        "arbitration_questions",
    }),
    "deep_research": frozenset({
        "investigation_chain",
        "primary_evidence_targets",
        "second_order_effects",
        "shallow_stop_flags",
    }),
    "discovery": frozenset({LEADS_FIELD}),
}
ROLE_STRING_FIELDS = {
    "primary_frame": frozenset(),
    "evidence_map": frozenset(),
    "adversarial_challenge": frozenset(),
    "independent_synthesis": frozenset({"independent_conclusion"}),
    "deep_research": frozenset(),
    "discovery": frozenset(),
}
# Astra analyst panels (ops/astra_analysts.py, docs/ANALYSTS.md) are not a
# worker role: their result is built and grounded on the Mac, so the digest
# only bounds and reshapes it for FEEDBACK.research_inbox.
ANALYST_PANEL_ROLE = "analyst_panel"
ANALYST_PANEL_CONTRACT_VERSIONS = frozenset({1})
ANALYST_OUTCOMES = ("ruled_for_side", "resolved_pending_fact", "unadjudicated")
ANALYST_ACCEPTANCE_FIELDS = (
    "disagreements",
    "ruled_for_side",
    "ruled_for_side_after_rebuttal",
    "resolved_pending_fact",
    "unadjudicated",
    "adjudicated",
)
DECISIVE_FACT_FIELDS = (
    "fact",
    "resolves_for_bull_if",
    "resolves_for_bear_if",
    "source_url",
    "expected_date",
)
MAX_ANALYST_OUTCOMES = 3
MAX_ANALYST_SOURCES = 6


def _fold_text(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _fold_strategy_family(value: str) -> str:
    return re.sub(r"[\s-]+", "_", _fold_text(value))


def discovery_identity_key(instrument: Any, strategy_family: Any) -> str:
    """Normalize instrument + strategy_family the same way the opportunity
    ledger folds identities, so a discovery lead can be compared for
    duplication against existing ledger identities."""
    instrument_text = instrument.strip() if isinstance(instrument, str) else ""
    family_text = (
        strategy_family.strip() if isinstance(strategy_family, str) else ""
    )
    return f"{_fold_text(instrument_text)}::{_fold_strategy_family(family_text)}"


def _existing_identity_keys(
    existing_identities: Sequence[Mapping[str, Any]] | None,
) -> frozenset[str]:
    if not existing_identities:
        return frozenset()
    keys = set()
    for entry in existing_identities:
        if not isinstance(entry, Mapping):
            continue
        keys.add(discovery_identity_key(
            entry.get("instrument"),
            entry.get("strategy_family"),
        ))
    return frozenset(keys)


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def role_result_fields(
    role: str,
    *,
    contract_version: int = ROLE_OUTPUT_CONTRACT_VERSION,
) -> frozenset[str]:
    specific = ROLE_SPECIFIC_FIELDS.get(role)
    if specific is None:
        raise ValueError(f"azure_worker_role_invalid:{role}")
    if (
        type(contract_version) is not int
        or contract_version not in SUPPORTED_ROLE_OUTPUT_CONTRACT_VERSIONS
    ):
        raise ValueError(
            f"azure_worker_output_contract_invalid:{contract_version}"
        )
    common = COMMON_FIELDS if contract_version >= 2 else COMMON_FIELDS_V1
    return common | specific


def role_result_schema(
    role: str,
    *,
    contract_version: int = ROLE_OUTPUT_CONTRACT_VERSION,
) -> dict[str, Any]:
    fields = role_result_fields(
        role,
        contract_version=contract_version,
    )
    string_fields = {
        "summary",
        "suggested_next_question",
        *ROLE_STRING_FIELDS[role],
    }
    properties = {}
    for field in sorted(fields):
        if field in string_fields:
            properties[field] = {"type": "string"}
        elif field == FALSIFICATION_FIELD:
            properties[field] = {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        item_field: {"type": "string"}
                        for item_field in sorted(FALSIFICATION_FIELDS)
                    },
                    "required": sorted(FALSIFICATION_FIELDS),
                    "additionalProperties": False,
                },
            }
        elif field == LEADS_FIELD:
            properties[field] = {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        lead_field: {"type": "string"}
                        for lead_field in sorted(LEAD_FIELDS)
                    },
                    "required": sorted(LEAD_FIELDS),
                    "additionalProperties": False,
                },
            }
        else:
            properties[field] = {
                "type": "array",
                "items": {"type": "string"},
            }
    if role == "independent_synthesis" and contract_version >= 3:
        for field in ("agreements", "disagreements"):
            properties[field]["description"] = (
                "Must be empty: no peer worker output is supplied."
            )
    return {
        "type": "object",
        "properties": properties,
        "required": sorted(fields),
        "additionalProperties": False,
    }


def role_result_validation_errors(
    value: Any,
    *,
    role: str,
    contract_version: int = ROLE_OUTPUT_CONTRACT_VERSION,
    existing_identities: Sequence[Mapping[str, Any]] | None = None,
) -> list[str]:
    if not isinstance(value, Mapping):
        return ["not_object"]
    expected = role_result_fields(
        role,
        contract_version=contract_version,
    )
    errors = []
    if set(value) != expected:
        errors.append("fields")
    string_fields = {
        "summary",
        "suggested_next_question",
        *ROLE_STRING_FIELDS[role],
    }
    for field in string_fields:
        if not _text(value.get(field)):
            errors.append(field)
    list_fields = (
        expected - string_fields - {FALSIFICATION_FIELD, LEADS_FIELD}
    )
    for field in list_fields:
        items = value.get(field)
        if (
            not isinstance(items, list)
            or any(not _text(item) for item in items)
        ):
            errors.append(field)
    if LEADS_FIELD in expected:
        leads = value.get(LEADS_FIELD)
        if not isinstance(leads, list) or len(leads) > MAX_LEADS:
            errors.append(LEADS_FIELD)
        else:
            existing_keys = _existing_identity_keys(existing_identities)
            seen_keys: set[str] = set()
            for index, lead in enumerate(leads):
                if (
                    not isinstance(lead, Mapping)
                    or set(lead) != LEAD_FIELDS
                    or any(
                        not _text(lead.get(field))
                        or len(str(lead[field])) > LEAD_TEXT_LIMIT
                        for field in LEAD_FIELDS
                    )
                ):
                    errors.append(f"{LEADS_FIELD}:{index}")
                    continue
                key = discovery_identity_key(
                    lead["instrument_or_theme"],
                    lead["strategy_family"],
                )
                if key in seen_keys:
                    errors.append(f"{LEADS_FIELD}:{index}:duplicate")
                seen_keys.add(key)
                if key in existing_keys:
                    errors.append(
                        f"{LEADS_FIELD}:{index}:duplicate_of_existing"
                    )
    if role == "independent_synthesis" and contract_version >= 3:
        if any(
            isinstance(value.get(field), list) and value[field]
            for field in ("agreements", "disagreements")
        ):
            errors.append("unattributed_peer_comparison")
    if contract_version >= 2:
        conditions = value.get(FALSIFICATION_FIELD)
        if not isinstance(conditions, list) or not conditions:
            errors.append(FALSIFICATION_FIELD)
        else:
            for index, condition in enumerate(conditions):
                if (
                    not isinstance(condition, Mapping)
                    or set(condition) != FALSIFICATION_FIELDS
                    or any(
                        not _text(condition.get(field))
                        or len(str(condition[field])) >
                        FALSIFICATION_TEXT_LIMIT
                        for field in FALSIFICATION_FIELDS
                    )
                ):
                    errors.append(
                        f"{FALSIFICATION_FIELD}:{index}"
                    )
    return sorted(set(errors))


def _bounded_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item)[:600] for item in value[:3]]


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _texts(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [_text(item) for item in value if _text(item)]


def _interleaved(*values: Any, limit: int = 3) -> list[str]:
    columns = [_texts(value) for value in values]
    merged = [
        column[index][:600]
        for index in range(max((len(column) for column in columns), default=0))
        for column in columns
        if index < len(column)
    ]
    return merged[:limit]


def _analyst_citation(rows: Any) -> list[dict[str, str]]:
    for row in rows if isinstance(rows, list) else ():
        if (
            isinstance(row, Mapping)
            and row.get("grounded") is True
            and _text(row.get("quote"))
        ):
            return [{
                "source_id": _text(row.get("source_id"))[:16],
                "url": _text(row.get("url"))[:300],
                "quote": _text(row.get("quote"))[:300],
            }]
    return []


def _decisive_fact_digest(value: Any) -> dict[str, str] | None:
    fact = _mapping(value)
    if fact.get("valid") is not True:
        return None
    return {field: _text(fact.get(field))[:300] for field in DECISIVE_FACT_FIELDS}


def _analyst_outcome(
    outcome: Mapping[str, Any],
    *,
    disagreements: Sequence[Any],
    rulings: Mapping[str, Any],
) -> dict[str, Any]:
    index = outcome.get("disagreement_index")
    round_ = outcome.get("round")
    if round_ == 2:
        decided = _mapping(rulings.get(_text(outcome.get("point_id"))))
    elif type(index) is int and 0 <= index < len(disagreements):
        decided = _mapping(disagreements[index])
    else:
        decided = {}
    return {
        "point_id": _text(outcome.get("point_id"))[:16] or None,
        "topic": _text(outcome.get("topic"))[:300],
        "outcome": outcome["outcome"],
        "verdict": _text(outcome.get("verdict"))[:20],
        "round": round_ if round_ in (1, 2) else None,
        "reasoning": _text(decided.get("reasoning"))[:600],
        "citations": _analyst_citation(decided.get("citations")),
        "decisive_fact": (
            _decisive_fact_digest(outcome.get("decisive_fact"))
            if outcome["outcome"] == "resolved_pending_fact"
            else None
        ),
    }


def analyst_panel_digest(
    value: Any,
    *,
    contract_version: int,
) -> dict[str, Any] | None:
    """Bounded FEEDBACK view of an analyst panel: the final ruling or the
    challenger's summary, both sides' cases and every adjudicated point with
    one verified citation or its dated decisive fact."""
    if (
        type(contract_version) is not int
        or contract_version not in ANALYST_PANEL_CONTRACT_VERSIONS
        or not isinstance(value, Mapping)
    ):
        return None
    packet = value.get("packet")
    acceptance = value.get("acceptance")
    outcomes = value.get("outcomes")
    bull = value.get("bull")
    bear = value.get("bear")
    if (
        not isinstance(packet, Mapping)
        or not isinstance(acceptance, Mapping)
        or not isinstance(acceptance.get("adjudicated"), bool)
        or not isinstance(outcomes, list)
        or not isinstance(bull, Mapping)
        or not isinstance(bear, Mapping)
        or any(
            not isinstance(row, Mapping)
            or row.get("outcome") not in ANALYST_OUTCOMES
            for row in outcomes
        )
    ):
        return None
    challenger = _mapping(value.get("challenger"))
    rebuttal = _mapping(value.get("rebuttal"))
    ruling = (
        _mapping(rebuttal.get("ruling"))
        if rebuttal.get("status") == "completed"
        else {}
    )
    summary = _text(ruling.get("summary")) or _text(challenger.get("summary"))
    if not summary:
        return None
    disagreements = challenger.get("disagreements")
    rulings = {
        _text(row.get("point_id")): row
        for row in ruling.get("rulings") or ()
        if isinstance(row, Mapping)
    }
    rows = [
        _analyst_outcome(
            outcome,
            disagreements=(
                disagreements if isinstance(disagreements, list) else []
            ),
            rulings=rulings,
        )
        for outcome in sorted(
            outcomes,
            key=lambda row: ANALYST_OUTCOMES.index(row["outcome"]),
        )
    ]
    facts = [row for row in rows if row["decisive_fact"]]
    next_evidence = _texts(challenger.get("next_evidence"))
    leaning = (
        _text(_mapping(ruling.get("adjudication")).get("leaning"))
        or _text(_mapping(challenger.get("adjudication")).get("leaning"))
    )
    event = _mapping(packet.get("event"))
    sources = [
        {
            "source_id": _text(source.get("source_id"))[:16],
            "kind": _text(source.get("kind"))[:40],
            "url": _text(source.get("url"))[:300],
        }
        for source in packet.get("sources") or ()
        if isinstance(source, Mapping)
    ]
    return {
        "role": ANALYST_PANEL_ROLE,
        "output_contract_version": contract_version,
        "summary": summary[:1200],
        "suggested_next_question": (
            (facts[0]["decisive_fact"]["fact"] if facts else "")
            or (next_evidence[0] if next_evidence else "")
            or _text(packet.get("question"))
        )[:600],
        "hypotheses": _bounded_list(
            _texts([bull.get("summary"), bear.get("summary")])
        ),
        "evidence_needed": _bounded_list(next_evidence),
        "counterevidence": _interleaved(
            bull.get("would_change_view"), bear.get("would_change_view"),
        ),
        "uncertainties": _interleaved(bull.get("gaps"), bear.get("gaps")),
        FALSIFICATION_FIELD: [
            {
                "claim": row["topic"] or row["decisive_fact"]["fact"],
                "condition": (
                    "bull if " + row["decisive_fact"]["resolves_for_bull_if"]
                    + "; bear if " + row["decisive_fact"]["resolves_for_bear_if"]
                )[:FALSIFICATION_TEXT_LIMIT],
                "evidence_needed": (
                    row["decisive_fact"]["fact"]
                    + " (" + row["decisive_fact"]["source_url"]
                    + ", expected " + row["decisive_fact"]["expected_date"] + ")"
                )[:FALSIFICATION_TEXT_LIMIT],
            }
            for row in facts[:3]
        ],
        "role_output": {
            "event": (
                {
                    "date": _text(event.get("date"))[:10],
                    "description": _text(event.get("description"))[:300],
                }
                if event else None
            ),
            "leaning": leaning[:40] or None,
            "acceptance": {
                field: (
                    acceptance.get(field)
                    if isinstance(acceptance.get(field), (bool, int))
                    else None
                )
                for field in ANALYST_ACCEPTANCE_FIELDS
            },
            "outcomes": rows[:MAX_ANALYST_OUTCOMES],
            "outcomes_not_shown": max(0, len(rows) - MAX_ANALYST_OUTCOMES),
            "sources": sources[:MAX_ANALYST_SOURCES],
        },
    }


def role_result_digest(
    value: Any,
    *,
    role: str,
    contract_version: int = ROLE_OUTPUT_CONTRACT_VERSION,
) -> dict[str, Any] | None:
    if role == ANALYST_PANEL_ROLE:
        return analyst_panel_digest(value, contract_version=contract_version)
    if role == EVENT_PROBABILITIES_ROLE:
        return event_probabilities_digest(
            value, contract_version=contract_version)
    if role not in ROLE_SPECIFIC_FIELDS:
        return None
    if role_result_validation_errors(
        value,
        role=role,
        contract_version=contract_version,
    ):
        return None
    assert isinstance(value, Mapping)
    role_output = {}
    for field in sorted(ROLE_SPECIFIC_FIELDS[role]):
        if field == LEADS_FIELD:
            role_output[field] = [
                {
                    lead_field: str(lead[lead_field])[:LEAD_TEXT_LIMIT]
                    for lead_field in sorted(LEAD_FIELDS)
                }
                for lead in value[field][:MAX_LEADS]
            ]
        elif field in ROLE_STRING_FIELDS[role]:
            role_output[field] = str(value[field])[:1200]
        else:
            role_output[field] = _bounded_list(value[field])
    if role == "primary_frame":
        compatibility = {
            "hypotheses": value["hypotheses"],
            "evidence_needed": value["evidence_needed"],
            "counterevidence": value["counterevidence"],
        }
    elif role == "evidence_map":
        compatibility = {
            "hypotheses": value["claims_to_verify"],
            "evidence_needed": [
                *value["primary_sources"],
                *value["evidence_gaps"],
            ],
            "counterevidence": value["conflict_checks"],
        }
    elif role == "adversarial_challenge":
        compatibility = {
            "hypotheses": value["challenged_claims"],
            "evidence_needed": value["disconfirming_evidence_needed"],
            "counterevidence": [
                *value["failure_modes"],
                *value["alternative_explanations"],
            ],
        }
    elif role == "independent_synthesis":
        compatibility = {
            "hypotheses": value["agreements"],
            "evidence_needed": value["arbitration_questions"],
            "counterevidence": value["disagreements"],
        }
    elif role == "deep_research":
        compatibility = {
            "hypotheses": [],
            "evidence_needed": value["primary_evidence_targets"],
            "counterevidence": [],
        }
    elif role == "discovery":
        compatibility = {
            "hypotheses": [
                f"{lead['instrument_or_theme']} / {lead['strategy_family']}"
                for lead in value[LEADS_FIELD]
            ],
            "evidence_needed": [
                lead["cheap_test"] for lead in value[LEADS_FIELD]
            ],
            "counterevidence": [
                lead["strongest_counterevidence"]
                for lead in value[LEADS_FIELD]
            ],
        }
    else:
        return None
    digest = {
        "role": role,
        "output_contract_version": contract_version,
        "summary": str(value["summary"])[:1200],
        "suggested_next_question": str(
            value["suggested_next_question"]
        )[:600],
        "hypotheses": _bounded_list(compatibility["hypotheses"]),
        "evidence_needed": _bounded_list(
            compatibility["evidence_needed"]
        ),
        "counterevidence": _bounded_list(
            compatibility["counterevidence"]
        ),
        "uncertainties": _bounded_list(value["uncertainties"]),
        "role_output": role_output,
    }
    if contract_version >= 2:
        digest[FALSIFICATION_FIELD] = [
            {
                field: str(condition[field])[:FALSIFICATION_TEXT_LIMIT]
                for field in sorted(FALSIFICATION_FIELDS)
            }
            for condition in value[FALSIFICATION_FIELD][:3]
        ]
    return digest
