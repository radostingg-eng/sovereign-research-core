"""Phase 6A Azure always-on tooling stays inert without approval (#416).

ops/azure_always_on.sh prints az commands by default and may call az only
with --apply AND a matching operator/azure_always_on_approval.json. A fake
az on PATH records every call; nothing touches Azure or the network.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "ops" / "azure_always_on.sh"
STAGES = (
    "base", "image", "job", "measure", "live", "shadow", "status", "teardown",
)
SUBSCRIPTION = "00000000-0000-4000-8000-000000000000"


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class AzureAlwaysOnScriptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="azure-always-on-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        fake_bin = self.tmp / "bin"
        fake_bin.mkdir()
        self.az_log = self.tmp / "az.log"
        az = fake_bin / "az"
        az.write_text(
            '#!/bin/sh\nprintf "%s\\n" "$*" >> "$FAKE_AZ_LOG"\n'
            "echo fake-value\n",
            encoding="utf-8",
        )
        az.chmod(0o755)
        self.env = {
            **os.environ,
            "PATH": f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}",
            "HOME": str(self.tmp / "home"),
            "PYTHON_BIN": sys.executable,
            "FAKE_AZ_LOG": str(self.az_log),
        }
        # A copy of the script in a scratch checkout: the approval file under
        # test never depends on the real checkout, where only the operator
        # may create it.
        self.root = self.tmp / "checkout"
        (self.root / "ops").mkdir(parents=True)
        shutil.copy2(SCRIPT, self.root / "ops" / SCRIPT.name)

    def run_script(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(self.root / "ops" / SCRIPT.name), *args],
            capture_output=True, text=True, env=self.env, timeout=30,
            check=False,
        )

    def approve(self, **overrides) -> None:
        approval = {
            "scope": "azure_always_on_executor",
            "approved_by": "operator",
            "approved_at": "2026-10-28T09:00:00+01:00",
            "subscription_sha256": _sha256(SUBSCRIPTION),
            "resource_group": "example-rg",
            "max_mode": "shadow",
            "monthly_cap_eur": 25,
        }
        approval.update(overrides)
        path = self.root / "operator" / "azure_always_on_approval.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(approval), encoding="utf-8")

    def az_calls(self) -> list[str]:
        if not self.az_log.exists():
            return []
        return self.az_log.read_text(encoding="utf-8").splitlines()

    def files(self) -> list[str]:
        return sorted(str(p.relative_to(self.tmp)) for p in self.tmp.rglob("*"))

    def test_dry_run_is_the_default_prints_commands_and_creates_nothing(self):
        before = self.files()
        for stage in STAGES:
            with self.subTest(stage=stage):
                result = self.run_script(
                    stage, "--subscription", SUBSCRIPTION,
                    "--registry", "acrtest",
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("DRY RUN (default)", result.stdout)
                self.assertIn("\n  az ", result.stdout)
        base = self.run_script("base").stdout
        self.assertIn("az group create --subscription '<subscription-id>'", base)
        job = self.run_script("job").stdout
        self.assertIn("--trigger-type Schedule --cron-expression '7,27,47 * * * *'", job)
        self.assertIn("FALLBACK_MODE=shadow", job)
        self.assertEqual(self.az_calls(), [])
        self.assertEqual(self.files(), before)

    def test_apply_without_the_approval_file_refuses_with_exit_1(self):
        result = self.run_script(
            "--apply", "base", "--subscription", SUBSCRIPTION,
            "--registry", "acrtest",
        )
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("operator/azure_always_on_approval.json", result.stderr)
        self.assertEqual(self.az_calls(), [])

    def test_apply_refuses_an_approval_that_does_not_match(self):
        cases = {
            "other subscription": ({"subscription_sha256": _sha256("x")}, "base"),
            "other resource group": ({"resource_group": "elsewhere"}, "base"),
            "live beyond a shadow approval": ({"max_mode": "shadow"}, "live"),
            "timestamp without offset": (
                {"approved_at": "2026-10-28T09:00:00"}, "base",
            ),
        }
        for name, (overrides, stage) in cases.items():
            with self.subTest(name):
                self.approve(**overrides)
                result = self.run_script(
                    "--apply", stage, "--subscription", SUBSCRIPTION,
                    "--registry", "acrtest",
                )
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("REFUSED", result.stderr)
        self.assertEqual(self.az_calls(), [])

    def test_approved_apply_names_the_subscription_on_every_call(self):
        self.approve()
        result = self.run_script(
            "--apply", "base", "--subscription", SUBSCRIPTION,
            "--registry", "acrtest",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.az_calls()
        self.assertTrue(calls[0].startswith("group create "), calls[:1])
        for call in calls:
            if call.startswith("ad signed-in-user show"):
                continue  # FixtureQzxx Graph has no subscription scope.
            self.assertIn(f"--subscription {SUBSCRIPTION}", call)


if __name__ == "__main__":
    unittest.main()
