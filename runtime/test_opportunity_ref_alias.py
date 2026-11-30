import json
import unittest
from pathlib import Path

from .opportunity_ledger import identity_fingerprint
from .research_allocation import validate_research_allocation
from .semantic_candidate import build_semantic_candidate


MSFTMACRO3_FILENAME = "cycle-20261015T045816Z-qzxxmacro3.semantic.json"


def _qzxxmacro3_source_path() -> Path:
    root = Path(__file__).resolve().parents[1]
    matches = sorted(
        path
        for path in (root / "host_staging" / "accepted_sources").glob(
            "cycle-20261015T045816Z-qzxxmacro3.semantic-*.json"
        )
        if not path.name.endswith(".build.json")
    )
    if len(matches) != 1:
        raise AssertionError(
            f"expected exactly one qzxxmacro3 source, found {len(matches)}"
        )
    return matches[0]


def _qzxxmacro3_source() -> dict[str, object]:
    return json.loads(_qzxxmacro3_source_path().read_text(encoding="utf-8"))


def _qzxxmacro3_records(source: dict[str, object]) -> list[dict[str, object]]:
    by_opportunity: dict[str, list[str]] = {}
    for candidate in source["research_agenda"]["candidates"]:
        if not isinstance(candidate, dict):
            continue
        opportunity_id = candidate.get("opportunity_id")
        target_id = candidate.get("target_missing_information_id")
        if (
            isinstance(opportunity_id, str)
            and opportunity_id
            and isinstance(target_id, str)
            and target_id
        ):
            by_opportunity.setdefault(opportunity_id, []).append(target_id)

    records: list[dict[str, object]] = []
    for index, (opportunity_id, target_ids) in enumerate(by_opportunity.items()):
        records.append({
            "record_id": f"opportunity-event:qzxxmacro3-{index}",
            "record_type": "opportunity_event",
            "created_at": "2026-10-14T23:59:00Z",
            "payload": {
                "opportunity_id": opportunity_id,
                "identity_fingerprint": identity_fingerprint({
                    "instrument": opportunity_id,
                    "instrument_type": "equity",
                    "strategy_family": "follow_up",
                    "direction": "long",
                    "thesis_key": target_ids[0],
                }),
                "to_state": "researching",
                "cycle_id": f"cycle-qzxxmacro3-prior-{index}",
                "observed_at": "2026-10-14T23:59:00Z",
                "research_state": {
                    "missing_information": [
                        {
                            "id": target_id,
                            "question": f"Question for {target_id}",
                            "why_it_matters": (
                                "Needed so follow-up normalization can "
                                "resolve this opportunity cleanly."
                            ),
                            "status": "open",
                        }
                        for target_id in target_ids
                    ],
                    "uncertainties": [],
                    "review_triggers": [],
                    "next_question_id": target_ids[0],
                },
            },
        })
    return records


def _built_agenda(source: dict[str, object], records: list[dict[str, object]]):
    built = build_semantic_candidate(
        source,
        filename=MSFTMACRO3_FILENAME,
        records=records,
    )
    agenda = next(
        row["output"]["research_agenda"]
        for row in built.canonical["cognitive_stages"]
        if row["stage_id"] == "research_director"
    )
    return built, agenda


class OpportunityRefAliasTests(unittest.TestCase):
    def test_bare_qzxxmacro3_follow_up_refs_are_prefixed_and_validate(self):
        source = _qzxxmacro3_source()
        records = _qzxxmacro3_records(source)

        built, agenda = _built_agenda(source, records)
        source_candidates = {
            candidate["candidate_id"]: candidate
            for candidate in source["research_agenda"]["candidates"]
        }
        built_candidates = {
            candidate["candidate_id"]: candidate
            for candidate in agenda["candidates"]
        }

        self.assertEqual(set(source_candidates), set(built_candidates))
        for candidate_id, original in source_candidates.items():
            rebuilt = built_candidates[candidate_id]
            for field in (
                "selected",
                "selection_reason",
                "rejection_reason",
                "opportunity_id",
                "target_missing_information_id",
            ):
                self.assertEqual(original.get(field), rebuilt.get(field))
            follow_up_ref = original.get("follow_up_ref")
            if follow_up_ref is None:
                self.assertIsNone(rebuilt.get("follow_up_ref"))
            else:
                self.assertEqual(
                    rebuilt.get("follow_up_ref"),
                    f"opportunity:{follow_up_ref}",
                )

        self.assertEqual(
            validate_research_allocation(
                built.canonical,
                required=True,
                records=records,
            ),
            [],
        )

    def test_already_prefixed_follow_up_ref_is_left_unchanged(self):
        source = _qzxxmacro3_source()
        records = _qzxxmacro3_records(source)
        target = source["research_agenda"]["candidates"][1]
        target["follow_up_ref"] = (
            "opportunity:opportunity-gnrc-amazon-data-center-power-20260918"
        )

        built, agenda = _built_agenda(source, records)
        built_candidates = {
            candidate["candidate_id"]: candidate
            for candidate in agenda["candidates"]
        }

        self.assertEqual(
            built_candidates[target["candidate_id"]]["follow_up_ref"],
            "opportunity:opportunity-gnrc-amazon-data-center-power-20260918",
        )
        self.assertEqual(
            validate_research_allocation(
                built.canonical,
                required=True,
                records=records,
            ),
            [],
        )

    def test_unknown_bare_follow_up_ref_stays_invalid(self):
        source = _qzxxmacro3_source()
        records = _qzxxmacro3_records(source)
        target = source["research_agenda"]["candidates"][1]
        target["follow_up_ref"] = "opportunity-does-not-exist"

        built, agenda = _built_agenda(source, records)
        built_candidates = {
            candidate["candidate_id"]: candidate
            for candidate in agenda["candidates"]
        }

        self.assertEqual(
            built_candidates[target["candidate_id"]]["follow_up_ref"],
            "opportunity-does-not-exist",
        )
        errors = validate_research_allocation(
            built.canonical,
            required=True,
            records=records,
        )
        self.assertIn(
            "research_allocation_candidate_invalid:1:follow_up_ref_unresolved",
            errors,
        )
