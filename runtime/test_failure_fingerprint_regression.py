import unittest

from .self_improvement import failure_fingerprint


class FailureFingerprintCorpusTests(unittest.TestCase):
    """Regression corpus for recurrence identity.

    Occurrence-specific evidence must not change the identity of the same
    failure class/symptom. Otherwise repeated failures cannot be grouped
    and a reliability fix cannot be shown to stop recurrence.
    """

    def test_same_failure_with_different_evidence_has_one_identity(self):
        first = failure_fingerprint(
            stage="research",
            failure_class="stale_data",
            symptom="source timestamp older than allowed",
            evidence=("record-001", "record-002"),
        )
        later = failure_fingerprint(
            stage="research",
            failure_class="stale_data",
            symptom="source timestamp older than allowed",
            evidence=("record-117", "record-118"),
        )
        self.assertEqual(first, later)

    def test_material_failure_dimensions_change_identity(self):
        base = failure_fingerprint(
            stage="research",
            failure_class="stale_data",
            symptom="source timestamp older than allowed",
        )
        other_stage = failure_fingerprint(
            stage="decision",
            failure_class="stale_data",
            symptom="source timestamp older than allowed",
        )
        other_class = failure_fingerprint(
            stage="research",
            failure_class="schema_error",
            symptom="source timestamp older than allowed",
        )
        other_symptom = failure_fingerprint(
            stage="research",
            failure_class="stale_data",
            symptom="source timestamp is in the future",
        )
        self.assertNotEqual(base, other_stage)
        self.assertNotEqual(base, other_class)
        self.assertNotEqual(base, other_symptom)


if __name__ == "__main__":
    unittest.main()
