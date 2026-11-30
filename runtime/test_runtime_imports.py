"""Regression tests for the runtime import graph."""

import subprocess
import sys
import unittest
from pathlib import Path


class RuntimeImportGraphTests(unittest.TestCase):
    def test_high_risk_runtime_modules_import_without_cycle(self):
        root = Path(__file__).resolve().parent.parent
        modules = (
            "runtime.decision_change_conditions",
            "runtime.decision_repetition",
            "runtime.accepted_inputs",
            "runtime.cycle_receipt",
        )
        for module in modules:
            with self.subTest(module=module):
                result = subprocess.run(
                    [sys.executable, "-c", f"import {module}"],
                    cwd=root,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(
                    result.returncode,
                    0,
                    msg=result.stderr or result.stdout,
                )


if __name__ == "__main__":
    unittest.main()
