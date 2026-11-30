"""Regression coverage for immutable refusal class fingerprints."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from .feedback_diet import load_read_model
from .audit_store import AuditJournal
from .host_feedback import (
    REFUSAL_IDENTITY_LIMIT,
    bounded_refusal_classes,
    refusal_class_summary,
    refusal_correction_join,
    refusal_pattern_summary,
    refusal_recurrence_from_history,
    write_feedback,
)
from .integrity import verify_chain
from .refusal_audit import sync_rejection_ledger
from .refusal_fingerprint import (
    canonical_refusal_codes,
    refusal_fingerprint,
)


class RefusalFingerprintTests(unittest.TestCase):
    def test_fingerprint_is_order_and_detail_independent(self):
        first = [
            "semantic_candidate_invalid:semantic_capture_origin|"
            "/research/0/tool_calls/0/capture_origin|direct_web_source",
            "semantic_candidate_invalid:semantic_capture_origin|"
            "/market_scout_report/tool_calls/0/capture_origin|direct_web_source",
        ]
        second = [
            "semantic_candidate_invalid:semantic_capture_origin|"
            "/different/path|direct_web_source",
        ]

        self.assertEqual(
            canonical_refusal_codes(first),
            ("semantic_capture_origin",),
        )
        self.assertEqual(
            refusal_fingerprint(first),
            refusal_fingerprint(second),
        )

    def test_different_root_cause_sets_have_different_fingerprints(self):
        self.assertNotEqual(
            refusal_fingerprint(["semantic_tool_call_missing:tool"]),
            refusal_fingerprint(["semantic_evidence_target_missing:account_summary"]),
        )
        self.assertNotEqual(
            refusal_fingerprint([
                "semantic_tool_call_missing:tool",
                "semantic_evidence_target_missing:account_summary",
            ]),
            refusal_fingerprint(["semantic_tool_call_missing:tool"]),
        )

    def test_empty_refusal_has_no_class(self):
        with self.assertRaisesRegex(
            ValueError, "refusal_fingerprint_requires_code"
        ):
            refusal_fingerprint([])

    def test_audit_persists_the_same_class_across_candidate_retries(self):
        root = Path(tempfile.mkdtemp(prefix="refusal-fingerprint-"))
        ledger = root / "REJECTIONS.jsonl"
        journal = AuditJournal(root / "journal.jsonl")
        codes_a = [
            "semantic_candidate_invalid:semantic_capture_origin|"
            "/a|direct_web_source",
        ]
        codes_b = [
            "semantic_candidate_invalid:semantic_capture_origin|"
            "/b|direct_web_source",
        ]
        rows = [
            {
                "candidate_id": "cycle-a@sha256:" + "a" * 64,
                "input": "cycle-a.semantic.json",
                "sha256": "a" * 64,
                "refused_at": "2026-09-27T17:00:00Z",
                "codes": codes_a,
            },
            {
                "candidate_id": "cycle-b@sha256:" + "b" * 64,
                "input": "cycle-b.semantic.json",
                "sha256": "b" * 64,
                "refused_at": "2026-09-27T18:00:00Z",
                "codes": codes_b,
            },
        ]
        ledger.write_text(
            "".join(json.dumps(row) + "\n" for row in rows),
            encoding="utf-8",
        )

        self.assertEqual(sync_rejection_ledger(ledger, journal), 2)
        records = journal.read()
        self.assertEqual(
            records[0]["payload"]["refusal_fingerprint"],
            records[1]["payload"]["refusal_fingerprint"],
        )
        self.assertEqual(verify_chain(records), [])
        self.assertEqual(sync_rejection_ledger(ledger, journal), 0)

    def test_feedback_groups_retries_by_class_not_candidate_id(self):
        rows = [
            {
                "input": "cycle-a.semantic.json",
                "candidate_id": "cycle-a",
                "reason": (
                    "ValueError: invalid_host_input:cycle-a.semantic.json:"
                    "semantic_candidate_invalid:semantic_capture_origin|"
                    "/a|direct_web_source"
                ),
                "first_seen_this_pass": True,
            },
            {
                "input": "cycle-b.semantic.json",
                "candidate_id": "cycle-b",
                "reason": (
                    "ValueError: invalid_host_input:cycle-b.semantic.json:"
                    "semantic_candidate_invalid:semantic_capture_origin|"
                    "/b|direct_web_source"
                ),
                "first_seen_this_pass": True,
            },
        ]

        summary = refusal_class_summary(rows)
        self.assertEqual(len(summary["counts_by_fingerprint"]), 1)
        self.assertEqual(
            next(iter(summary["counts_by_fingerprint"].values())),
            2,
        )
        pattern = refusal_pattern_summary(rows)
        self.assertEqual(
            len(pattern["repeated_fingerprints"]),
            1,
        )
        self.assertEqual(
            pattern["repeated_fingerprints"][0]["occurrences"],
            2,
        )

    def test_fingerprint_is_not_derived_from_candidate_bytes(self):
        a = refusal_fingerprint([
            "semantic_candidate_invalid:semantic_evidence_target_missing|"
            "/evidence_calls/5|account_summary",
        ])
        b = refusal_fingerprint([
            "semantic_candidate_invalid:semantic_evidence_target_missing|"
            "/evidence_calls/17|account_summary",
        ])
        self.assertEqual(a, b)


def _ledger_event(index: int, code: str, *, day: int, name: str = "") -> dict:
    input_name = name or f"cycle-{code}-{index}.semantic.json"
    return {
        "candidate_id": f"{input_name}@sha256:{index:064x}",
        "input": input_name,
        "codes": [code],
        "reason": f"ValueError: invalid_host_input:{input_name}:{code}",
        "refused_at": f"2026-10-{day:02d}T00:00:{index % 60:02d}+00:00",
    }


class BoundedRefusalHistoryTests(unittest.TestCase):
    def setUp(self):
        # Seven byte-distinct candidates over five input names recur on a
        # recent code; one old code and one old class fall outside the
        # detail window but must keep their exact counts.
        self.history = [
            _ledger_event(
                index, "missing_as_of", day=20 + index,
                name=f"cycle-recent-{index % 5}.json",
            )
            for index in range(7)
        ] + [
            _ledger_event(100 + index, "missing_research", day=1)
            for index in range(2)
        ]

    def test_code_view_keeps_exact_counts_and_newest_identities(self):
        recurrence = refusal_recurrence_from_history(self.history)

        self.assertEqual(recurrence["counts_by_code"]["missing_as_of"], 7)
        self.assertEqual(
            recurrence["input_counts_by_code"]["missing_as_of"], 5)
        self.assertEqual(
            recurrence["candidate_ids_by_code"]["missing_as_of"],
            [self.history[i]["candidate_id"] for i in (4, 5, 6)],
        )
        self.assertEqual(
            recurrence["inputs_by_code"]["missing_as_of"],
            ["cycle-recent-4.json", "cycle-recent-0.json",
             "cycle-recent-1.json"],
        )
        self.assertEqual(
            recurrence["repeated"][0]["latest_candidate_id"],
            self.history[6]["candidate_id"],
        )
        # Stale code: exact counts survive, identity detail does not.
        self.assertEqual(recurrence["counts_by_code"]["missing_research"], 2)
        self.assertEqual(
            recurrence["input_counts_by_code"]["missing_research"], 2)
        self.assertNotIn("missing_research", recurrence["inputs_by_code"])
        self.assertNotIn(
            "missing_research", recurrence["candidate_ids_by_code"])
        self.assertEqual(
            [row["code"] for row in recurrence["repeated"]],
            ["missing_as_of"],
        )
        self.assertEqual(recurrence["codes_not_shown"], 1)

    def test_class_view_keeps_exact_counts_and_is_idempotent(self):
        summary = refusal_class_summary(self.history)

        self.assertEqual(
            sorted(summary["counts_by_fingerprint"].values()), [2, 7])
        self.assertEqual(len(summary["classes_by_fingerprint"]), 1)
        (group,) = summary["classes_by_fingerprint"].values()
        self.assertEqual(group["occurrences"], 7)
        self.assertEqual(group["candidate_id_count"], 7)
        self.assertEqual(group["input_count"], 5)
        self.assertLessEqual(
            len(group["candidate_ids"]), REFUSAL_IDENTITY_LIMIT)
        self.assertEqual(
            group["candidate_ids"][-1], self.history[6]["candidate_id"])
        self.assertEqual(summary["classes_not_shown"], 1)
        self.assertEqual(summary["occurrences_not_shown"], 2)
        self.assertEqual(bounded_refusal_classes(summary), summary)
        self.assertEqual(
            bounded_refusal_classes(json.loads(json.dumps(summary))),
            summary,
        )

    def test_unbounded_published_classes_migrate_with_exact_counts(self):
        ids = [f"cycle-{index}@sha256:{index:064x}" for index in range(9)]
        legacy = {
            "refusal_fingerprint_schema_version": 1,
            "counts_by_fingerprint": {"rfp-v1-a": 9},
            "classes_by_fingerprint": {"rfp-v1-a": {
                "codes": ["missing_as_of"],
                "occurrences": 9,
                "candidate_ids": ids,
                "inputs": [f"cycle-{index}" for index in range(9)],
                "latest_candidate_id": ids[-1],
                "latest_input": "cycle-8",
                "latest_refused_at": "2026-10-01T00:00:00+00:00",
            }},
        }

        bounded = bounded_refusal_classes(legacy)

        group = bounded["classes_by_fingerprint"]["rfp-v1-a"]
        self.assertEqual(group["candidate_id_count"], 9)
        self.assertEqual(group["input_count"], 9)
        self.assertEqual(group["candidate_ids"], ids[-REFUSAL_IDENTITY_LIMIT:])
        self.assertEqual(bounded["counts_by_fingerprint"], {"rfp-v1-a": 9})



def _refusal(name: str, codes: list[str], at: str, **extra) -> dict:
    payload = {
        "candidate_id": f"{name}@sha256:{name}",
        "input": name,
        "codes": codes,
        "reason": f"ValueError: invalid_host_input:{name}:{','.join(codes)}",
        "at": at,
        **extra,
    }
    return {"record_type": "host_input_refusal",
            "record_id": f"host-input-refusal:{name}", "created_at": at,
            "payload": payload}


def _receipt(cycle_id: str, at: str, corrects: str | None) -> dict:
    return {"record_type": "cycle_receipt",
            "record_id": f"cycle-receipt:{cycle_id}", "created_at": at,
            "payload": {"cycle_id": cycle_id,
                        "corrects_candidate_id": corrects}}


class RefusalCorrectionJoinTests(unittest.TestCase):
    def setUp(self):
        self.as_of = refusal_fingerprint(["missing_as_of"])
        self.research = refusal_fingerprint(["missing_research"])
        stored = _refusal("cycle-a.json", ["missing_as_of"],
                          "2026-10-20T00:00:00+00:00",
                          refusal_fingerprint=self.as_of)
        # Older journal refusals carry no stored fingerprint.
        legacy = _refusal("cycle-b.json", ["missing_research"],
                          "2026-10-20T01:00:00+00:00")
        never = _refusal("cycle-c.json", ["missing_decision"],
                         "2026-10-21T00:00:00+00:00")
        self.records = [
            stored, legacy, never,
            # Naming a refusal recorded after the receipt is no correction.
            _receipt("cycle-early", "2026-10-19T00:00:00+00:00",
                     "cycle-a.json@sha256:cycle-a.json"),
            _receipt("cycle-a", "2026-10-20T02:00:00+00:00",
                     "cycle-a.json@sha256:cycle-a.json"),
            _receipt("cycle-b", "2026-10-20T03:00:00+00:00",
                     "cycle-b.json@sha256:cycle-b.json"),
            _receipt("cycle-x", "2026-10-22T00:00:00+00:00", None),
        ]

    def test_each_fingerprint_links_to_its_later_correction(self):
        join = refusal_correction_join(self.records)

        self.assertEqual(join["refused_fingerprints"], 3)
        self.assertEqual(join["corrected_fingerprints"], 2)
        self.assertEqual(join["corrected_refusals"], 2)
        self.assertEqual(join["corrected_by"], {
            self.as_of: "cycle-a", self.research: "cycle-b",
        })
        self.assertEqual(join["recent"][0], {
            "fingerprint": self.as_of,
            "corrects_candidate_id": "cycle-a.json@sha256:cycle-a.json",
            "corrected_by": "cycle-a",
            "corrected_at": "2026-10-20T02:00:00+00:00",
        })
        self.assertEqual(join["recent_not_shown"], 0)

    def test_refreshed_feedback_links_shown_classes_to_corrections(self):
        with tempfile.TemporaryDirectory() as tmp:
            input_dir = Path(tmp) / "host_input"
            input_dir.mkdir()
            write_feedback(input_dir, accepted=[], skipped=[], refusals=[{
                "input": "cycle-a.json",
                "reason": (
                    "ValueError: invalid_host_input:cycle-a.json:"
                    "missing_as_of"
                ),
                "first_seen_this_pass": True,
            }])
            join = refusal_correction_join(self.records)
            path = write_feedback(
                input_dir, accepted=[], refusals=[], skipped=[],
                refresh_only=True, refusal_corrections=join,
            )
            patterns = load_read_model(
                path)["refusal_patterns"]

        self.assertEqual(patterns["correction_join"], join)
        self.assertEqual(
            patterns["classes_by_fingerprint"][self.as_of]["corrected_by"],
            "cycle-a",
        )
        self.assertEqual(patterns["counts_by_fingerprint"], {self.as_of: 1})


if __name__ == "__main__":
    unittest.main()
