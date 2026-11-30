"""Synthetic admission coverage for touched-only agendas and rollback."""
from contextlib import contextmanager
from unittest.mock import patch

import pytest

from . import candidate_agenda_cutover as gate
from .admission_policy import admit_with_quarantine
from .cutover_activation import state_override, validate_record
from .research_allocation import validate_research_allocation
from .run_host_cycle import validate_input
from .semantic_candidate import build_semantic_candidate
from .test_cutover_activation import lifecycle, record_with, seed
from .test_research_allocation import (
    agenda, two_open_opportunity_records, valid_input,
)
from .test_semantic_candidate import semantic_candidate

REVISION = "candidate_agenda_delta"


@contextmanager
def activation(*, active=True, rolled_back=False):
    with patch.object(
        gate, "CANDIDATE_AGENDA_DELTA_EFFECTIVE_AT", "2026-09-01T00:00:00Z",
    ):
        record = record_with(REVISION, lifecycle(
            REVISION, rollback_at=120 if rolled_back else None,
        )) if active else seed()
        problems, state = validate_record(record)
        assert not problems, problems
        with state_override(state):
            yield


@pytest.mark.parametrize("active,rolled_back", [(False, False), (True, True)])
def test_untouched_question_coverage_stays_required_when_off(active, rolled_back):
    data = valid_input()
    with activation(active=active, rolled_back=rolled_back):
        errors = validate_research_allocation(
            data, required=True, records=two_open_opportunity_records(),
        )
    assert "research_direction_open_question_unaddressed" in errors
    assert any(e.startswith(
        "research_direction_committed_question_unaddressed:") for e in errors)


def test_active_agenda_can_cover_only_the_actual_work():
    data = valid_input()
    with activation():
        assert validate_research_allocation(
            data, required=True, records=two_open_opportunity_records(),
        ) == []
        rejected = agenda(data)["candidates"][1]
        rejected["opportunity_id"] = "vrt-special-situation"
        rejected["target_missing_information_id"] = "valuation-bridge"
        assert validate_research_allocation(
            data, required=True, records=two_open_opportunity_records(),
        ) == []
        rejected["target_missing_information_id"] = "invented"
        assert (
            "research_allocation_candidate_invalid:"
            "1:target_missing_information_unresolved"
        ) in validate_research_allocation(
            data, required=True, records=two_open_opportunity_records(),
        )


def test_eligibility_alone_never_relaxes_or_backdates_coverage():
    with activation():
        assert not gate.candidate_agenda_delta_applies(
            {"as_of": "2026-09-01T00:00:00Z"})
        assert not gate.candidate_agenda_delta_applies({
            "as_of": "2026-11-01T00:00:00Z",
            "snapshot": {"as_of": "2026-08-31T23:59:59Z"},
        })
    with activation(active=False):
        assert not gate.candidate_agenda_delta_applies(
            {"as_of": "2026-11-01T00:00:00Z"})


def test_active_agenda_keeps_follow_up_chronology():
    data = valid_input()
    data["as_of"] = "2026-09-02T00:00:00Z"
    data["snapshot"]["as_of"] = data["as_of"]
    selected = agenda(data)["candidates"][0]
    selected["portfolio_risk_ref"] = None
    selected["follow_up_ref"] = "opportunity:vrt-special-situation"
    with activation():
        errors = validate_research_allocation(
            data, required=True, records=two_open_opportunity_records(),
        )
    assert (
        "research_allocation_candidate_invalid:0:follow_up_ref_not_prior"
    ) in errors


def test_touched_agenda_admits_without_losing_strict_core_evidence():
    source = semantic_candidate()
    with activation():
        built = build_semantic_candidate(
            source, filename="cycle-semantic.semantic.json",
        )
        admitted = admit_with_quarantine(
            built.canonical, built.canonical,
            validate=lambda value: validate_input(
                value, built.target_name, records=two_open_opportunity_records(),
                require_full_schema=True,
            ),
        )
    assert not admitted.refused, admitted.integrity_errors
    assert admitted.data["evidence_calls"] == built.canonical["evidence_calls"]
    assert admitted.data["market_sessions"] == built.canonical["market_sessions"]
    assert not any(w.startswith("research_direction_")
                   for w in admitted.quality_warnings)
