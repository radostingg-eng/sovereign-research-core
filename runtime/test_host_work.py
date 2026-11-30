from __future__ import annotations

import unittest

from .accepted_inputs import canonical_input_sha256, finalized_cycle_ids
from .host_work import (
    HOST_WORK_SCHEMA_VERSION,
    is_host_work,
    latest_host_work,
    research_delivery,
    validate_host_work,
)


class HostWorkTests(unittest.TestCase):
    def host_work(self, **overrides):
        value = {
            "schema_version": 1,
            "work_id": "work-1",
            "focus": "Investigate current research question.",
            "question": "What changed since the last cycle?",
            "status": "completed",
            "result": "Current-cycle research note.",
            "next_step": None,
            "evidence": [
                "stage:portfolio",
                "stage:host_work",
                "stage:decision",
                "finding:verified-finding",
            ],
            "blockers": [],
            "resumes_cycle_id": None,
        }
        value.update(overrides)
        return value

    def payload(self, **overrides):
        value = {
            "host_input_schema_version": HOST_WORK_SCHEMA_VERSION,
            "cycle_id": "cycle-current",
            "findings": [{"id": "verified-finding"}],
            "host_work": self.host_work(),
        }
        value.update(overrides)
        return value

    def finalized_records(self, *, cycle_id="cycle-prior", work_id="work-1"):
        host_work = self.host_work(work_id=work_id)
        receipt_payload = self.payload(cycle_id=cycle_id, host_work=host_work)
        receipt_record = {
            "record_id": f"cycle-receipt:{cycle_id}",
            "record_type": "cycle_receipt",
            "payload": receipt_payload,
        }
        finalization_record = {
            "record_id": f"cycle-finalization:{cycle_id}",
            "record_type": "cycle_finalization",
            "caused_by": [f"cycle-receipt:{cycle_id}"],
            "payload": {
                "schema_version": 1,
                "cycle_id": cycle_id,
                "input": {
                    "canonical_sha256": canonical_input_sha256(
                        receipt_payload
                    ),
                },
                "receipt": {
                    "record_id": f"cycle-receipt:{cycle_id}",
                },
            },
        }
        return [receipt_record, finalization_record]

    def test_is_host_work_only_accepts_exact_version_five(self):
        self.assertTrue(is_host_work({"host_input_schema_version": 5}))
        self.assertFalse(is_host_work({"host_input_schema_version": 4}))
        self.assertFalse(is_host_work({"host_input_schema_version": True}))

    def test_validate_host_work_accepts_valid_shapes_and_resume(self):
        for status, overrides in (
            ("completed", {}),
            ("in_progress", {"next_step": "Keep researching."}),
            (
                "blocked",
                {
                    "next_step": "Wait for stronger evidence.",
                    "blockers": ["Source unavailable."],
                },
            ),
        ):
            with self.subTest(status=status):
                errors = validate_host_work(
                    self.payload(
                        host_work=self.host_work(
                            status=status,
                            **overrides,
                        ),
                        opportunity_updates=[{
                            "opportunity_id": "op-1",
                        }],
                    ),
                )
                self.assertEqual(errors, [])

        records = self.finalized_records()
        self.assertEqual(finalized_cycle_ids(records), {"cycle-prior"})
        resumed = self.payload(
            host_work=self.host_work(resumes_cycle_id="cycle-prior"),
        )
        self.assertEqual(validate_host_work(resumed, records=records), [])

    def test_validate_host_work_skips_availability_only_when_disabled(self):
        missing_resume = self.payload(
            host_work=self.host_work(
                resumes_cycle_id="cycle-missing",
            ),
        )
        self.assertIn(
            "host_work_resume_invalid",
            validate_host_work(missing_resume, records=()),
        )

        data = self.payload(
            host_work=self.host_work(
                resumes_cycle_id="cycle-missing",
                evidence=["finding:not-current"],
            ),
        )
        self.assertEqual(
            validate_host_work(
                data,
                check_resume=False,
                check_evidence=False,
            ),
            [],
        )

        bad_evidence = self.payload(
            host_work=self.host_work(evidence=[1]),
        )
        self.assertIn(
            "host_work_evidence_invalid:0",
            validate_host_work(
                bad_evidence,
                check_resume=False,
                check_evidence=False,
            ),
        )

    def test_validate_host_work_rejects_noncanonical_schema_and_null_legacy(self):
        self.assertEqual(
            validate_host_work(
                self.payload(
                    host_input_schema_version=4,
                    host_work=self.host_work(),
                ),
            ),
            ["host_work_schema_required"],
        )
        self.assertEqual(
            validate_host_work(
                self.payload(
                    host_input_schema_version=4,
                    host_work=None,
                ),
            ),
            [],
        )
        self.assertEqual(
            validate_host_work(
                self.payload(
                    host_work=None,
                ),
            ),
            ["host_work_required"],
        )

    def test_validate_host_work_rejects_credentials_decision_and_full_review(self):
        credential_errors = validate_host_work(
            self.payload(
                host_work=self.host_work(
                    result=(
                        "Research note with "
                        "ghp_" "abcdefghijklmnopqrstuvwxyz inside."
                    ),
                ),
            ),
            check_resume=False,
        )
        self.assertTrue(any(
            error.startswith("host_work_credential_forbidden:")
            for error in credential_errors
        ))

        self.assertEqual(
            validate_host_work(
                self.payload(
                    decision={
                        "status": "wait",
                        "rationale": "   ",
                    },
                ),
            ),
            ["host_work_decision_rationale_required"],
        )

        for status in ("recommended", "experiment"):
            with self.subTest(status=status):
                self.assertEqual(
                    validate_host_work(
                        self.payload(
                            decision={
                                "status": status,
                                "rationale": "Keep holding.",
                            },
                        ),
                    ),
                    ["host_work_decision_requires_full_cycle"],
                )

        self.assertEqual(
            validate_host_work(
                self.payload(
                    worker_research_dispositions=[{
                        "worker_record_id": "worker-a",
                    }],
                    opportunity_updates=[{
                        "opportunity_id": "op-1",
                    }],
                ),
            ),
            ["focused_worker_metadata_not_processed"],
        )

    def test_research_delivery_reports_retained_and_degraded(self):
        unverified = research_delivery({}, warnings=(), quarantine=())
        self.assertEqual(unverified["status"], "unverified")
        self.assertIsNone(unverified["host_reported_work_status"])
        self.assertFalse(unverified["content_changed"])

        retained = research_delivery(
            self.payload(),
            warnings=["warn-a"],
            quarantine=[{"action": "kept:row"}],
        )
        self.assertEqual(retained["status"], "retained")
        self.assertEqual(retained["host_reported_work_status"], "completed")
        self.assertEqual(retained["warning_count"], 1)
        self.assertFalse(retained["content_changed"])
        self.assertEqual(retained["affected"], ["warn-a", "kept:row"])
        self.assertEqual(retained["affected_not_shown"], 0)
        self.assertIn(
            "retained does NOT prove research truth/coverage",
            retained["explanation"],
        )

        warnings = [f"warning-{index}" for index in range(21)]
        degraded = research_delivery(
            self.payload(),
            warnings=warnings,
            quarantine=[
                {"action": "kept:row"},
                {"action": "dropped:cache"},
            ],
        )
        self.assertEqual(degraded["status"], "degraded")
        self.assertEqual(degraded["warning_count"], 21)
        self.assertTrue(degraded["content_changed"])
        self.assertEqual(len(degraded["affected"]), 20)
        self.assertEqual(degraded["affected_not_shown"], 3)

        repaired = research_delivery(
            self.payload(),
            warnings=["opportunity_initial_state_invalid:0:None->watch"],
            quarantine=[{
                "action": "repaired:opportunity_updates[0]:split_initial_state",
            }],
        )
        self.assertEqual(repaired["status"], "retained")
        self.assertTrue(repaired["content_changed"])

    def test_latest_host_work_projects_latest_finalized_and_excludes_unfinalized(self):
        long_result = "R" * 1301
        long_next_step = "N" * 701
        records = self.finalized_records(
            cycle_id="cycle-finalized",
            work_id="work-latest",
        )
        records[0]["payload"]["host_work"] = self.host_work(
            work_id="work-latest",
            result=long_result,
            next_step=long_next_step,
        )
        records[0]["payload"]["findings"] = [{"id": "verified-finding"}]
        records[1]["payload"]["input"] = {
            "canonical_sha256": canonical_input_sha256(records[0]["payload"]),
        }
        records.append({
            "record_id": "cycle-receipt:cycle-unfinalized",
            "record_type": "cycle_receipt",
            "payload": self.payload(
                cycle_id="cycle-unfinalized",
                host_work=self.host_work(
                    work_id="work-unfinalized",
                    result="Unfinalized result.",
                    next_step=None,
                ),
            ),
        })

        self.assertEqual(finalized_cycle_ids(records), {"cycle-finalized"})
        projection = latest_host_work(records)
        self.assertTrue(projection["available"])
        latest = projection["latest"]
        self.assertEqual(latest["cycle_id"], "cycle-finalized")
        self.assertEqual(
            latest["receipt_record_id"],
            "cycle-receipt:cycle-finalized",
        )
        self.assertTrue(latest["finalized"])
        self.assertEqual(latest["work_id"], "work-latest")
        self.assertEqual(latest["status"], "completed")
        self.assertEqual(latest["result"], "R" * 1200)
        self.assertEqual(latest["next_step"], "N" * 600)
        self.assertEqual(
            set(latest["truncated_fields"]),
            {"result", "next_step"},
        )
        self.assertEqual(latest["source"], "host_authored")
        self.assertIsNone(latest["resumes_cycle_id"])
        self.assertEqual(
            projection["instruction"],
            "Host chooses next useful job; resume or change focus with a "
            "reason; this is not a ranking/schedule. To resume, keep "
            "the same work_id and set resumes_cycle_id to that "
            "finalized cycle; for new work, use a new work_id and "
            "resumes_cycle_id null.",
        )
        self.assertEqual(
            records[0]["payload"]["host_work"]["result"],
            long_result,
        )
        self.assertEqual(latest_host_work([]), {"available": False, "latest": None})


if __name__ == "__main__":
    unittest.main()


def test_a_resume_refusal_says_what_resumes_cycle_id_must_name():
    """Three runs this week pointed resumes_cycle_id at the latest cycle
    while starting new work; the refusal now says how to resume and how to
    start new work."""
    from .host_feedback import explain

    fix = explain("host_work_resume_invalid")["fix"]
    assert fix != explain("host_work_stage_plan")["fix"]
    assert "keep its work_id" in fix and "resumes_cycle_id to null" in fix
