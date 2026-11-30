from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest

from runtime.compact_stage_status import (
    PROTOCOL_V2_SLICE3_TEMPLATE_ENV, compact_stage_template_enabled,
)
from runtime.learning_dispositions_cutover import (
    PROTOCOL_V2_SLICE5_TEMPLATE_ENV, learning_dispositions_template_sparse,
)
from runtime.market_scout_cutover import (
    PROTOCOL_V2_SLICE4_TEMPLATE_ENV, market_scout_template_retired,
)
from runtime.operator_switches import (
    KNOWN_SWITCHES, SWITCHES_PATH, load_switches, switch_on, validate_switches,
)
from runtime.research_agenda_cutover import (
    PROTOCOL_V2_SLICE2_TEMPLATE_ENV, research_agenda_template_retired,
)
from runtime.worker_research_dispositions import (
    PROTOCOL_V2_SLICE1_TEMPLATE_ENV, worker_ceremony_template_retired,
)


ROOT = Path(__file__).resolve().parents[1]
SLICE1 = PROTOCOL_V2_SLICE1_TEMPLATE_ENV
SLICE2 = PROTOCOL_V2_SLICE2_TEMPLATE_ENV
SLICE3 = PROTOCOL_V2_SLICE3_TEMPLATE_ENV
SLICE4 = PROTOCOL_V2_SLICE4_TEMPLATE_ENV
SLICE5 = PROTOCOL_V2_SLICE5_TEMPLATE_ENV


class OperatorSwitchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def commit(self, switches, **extra):
        path = self.root / SWITCHES_PATH
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"schema_version": 1, "switches": switches, **extra}))

    def test_committed_file_turns_template_on_only_after_its_cutover(self):
        self.commit({
            SLICE1: True, SLICE2: True, SLICE3: True, SLICE4: True, SLICE5: True,
        })
        for retired, before, after in (
            (worker_ceremony_template_retired,
             datetime(2026, 10, 28, 23, tzinfo=timezone.utc),
             datetime(2026, 10, 29, 1, tzinfo=timezone.utc)),
            (research_agenda_template_retired,
             datetime(2026, 10, 29, 23, tzinfo=timezone.utc),
             datetime(2026, 10, 30, 1, tzinfo=timezone.utc)),
            (compact_stage_template_enabled,
             datetime(2026, 10, 30, 23, tzinfo=timezone.utc),
             datetime(2026, 10, 31, 1, tzinfo=timezone.utc)),
            (market_scout_template_retired,
             datetime(2026, 10, 31, 23, tzinfo=timezone.utc),
             datetime(2026, 11, 1, 1, tzinfo=timezone.utc)),
            (learning_dispositions_template_sparse,
             datetime(2026, 11, 2, 23, tzinfo=timezone.utc),
             datetime(2026, 11, 3, 1, tzinfo=timezone.utc)),
        ):
            with self.subTest(retired.__name__):
                self.assertTrue(retired(after, environ={}, profile_root=self.root))
                self.assertFalse(retired(before, environ={}, profile_root=self.root))
                self.assertFalse(retired(after, environ={}))

    def test_explicit_environment_wins_over_the_file_either_way(self):
        self.commit({SLICE1: True, SLICE2: False})
        self.assertFalse(switch_on(SLICE1, environ={SLICE1: "0"}, profile_root=self.root))
        self.assertTrue(switch_on(SLICE2, environ={SLICE2: "1"}, profile_root=self.root))
        # An empty value (an unset workflow variable) is not explicit.
        self.assertTrue(switch_on(SLICE1, environ={SLICE1: " "}, profile_root=self.root))
        self.assertFalse(switch_on(SLICE2, environ={}, profile_root=self.root))

    def test_any_problem_in_the_file_turns_every_switch_off(self):
        for switches, extra, problem in (
            ({SLICE1: True, "SOVEREIGN_TYPO": True}, {}, "unknown_switch:SOVEREIGN_TYPO"),
            ({SLICE1: "true"}, {}, f"value_not_bool:{SLICE1}"),
            ({SLICE1: True}, {"note": "x"}, "schema_invalid"),
        ):
            with self.subTest(problem):
                self.commit(switches, **extra)
                self.assertEqual(load_switches(self.root), ({}, [problem]))
                self.assertFalse(switch_on(SLICE1, environ={}, profile_root=self.root))
        (self.root / SWITCHES_PATH).write_text("{")
        self.assertEqual(load_switches(self.root)[1], ["unreadable:JSONDecodeError"])
        self.assertFalse(switch_on(SLICE1, environ={}, profile_root=self.root))
        with self.assertRaises(ValueError):
            switch_on("SOVEREIGN_UNKNOWN", environ={})

    def test_committed_switch_file_is_valid(self):
        path = ROOT / SWITCHES_PATH
        if not path.exists():
            self.skipTest("no committed switch file")
        data = json.loads(path.read_text())
        self.assertEqual(validate_switches(data), [])
        self.assertLessEqual(set(data["switches"]), KNOWN_SWITCHES)


if __name__ == "__main__":
    unittest.main()
