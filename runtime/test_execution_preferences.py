import json
from pathlib import Path
import tempfile
import unittest

from runtime.execution_preferences import (
    AUTO_FROM_READS, DELAYED_OK_WITH_CHECK, LIVE_ONLY, NO_STAGING,
    quote_policy, quote_policy_note, resolve_quote_policy,
)


class ExecutionPreferencesTests(unittest.TestCase):
    def test_next_run_never_uses_legacy_profile_setting(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "operator/execution_preferences.json"
            path.parent.mkdir()
            for value in (None, True, False, "invalid"):
                with self.subTest(value=value):
                    if value is not None:
                        path.write_text(json.dumps({
                            "schema_version": 1,
                            "allow_delayed_option_quotes_for_staging": value}))
                    self.assertEqual(quote_policy(root), (AUTO_FROM_READS, []))
            self.assertEqual(quote_policy(None), (AUTO_FROM_READS, []))

    def test_tier_changes_with_each_runs_option_reads(self):
        for statuses, expected in (
            (["REALTIME"], LIVE_ONLY),
            (["DELAYED"], DELAYED_OK_WITH_CHECK),
            (["REALTIME", "DELAYED"], DELAYED_OK_WITH_CHECK),
            ([" live ", "realtime"], LIVE_ONLY),
            (["REALTIME", "FROZEN"], NO_STAGING),
            (["FROZEN_DELAYED"], NO_STAGING),
            (["DELAYED_FROZEN"], NO_STAGING),
            (["REALTIME", None], NO_STAGING),
            (["unknown"], NO_STAGING),
            ([], NO_STAGING),
        ):
            with self.subTest(statuses=statuses):
                self.assertEqual(resolve_quote_policy(statuses), expected)

    def test_card_states_actual_tier_and_delayed_check(self):
        note = quote_policy_note(["REALTIME", "DELAYED"])
        self.assertEqual(note["tier"], "DELAYED")
        self.assertEqual(note["policy"], DELAYED_OK_WITH_CHECK)
        self.assertEqual(note["message"],
            "priced from DELAYED quotes: check the live bid/ask before transmitting")
        self.assertEqual(quote_policy_note(["REALTIME"])["tier"], "REALTIME")
        self.assertEqual(quote_policy_note(["FROZEN_DELAYED"])["tier"], "FROZEN")
        self.assertEqual(quote_policy_note([])["tier"], "UNKNOWN")


if __name__ == "__main__":
    unittest.main()
