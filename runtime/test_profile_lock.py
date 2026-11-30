import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from ops.profile_lock import ProfileLockTimeout, profile_lock


class ProfileLockTests(unittest.TestCase):
    def test_second_writer_times_out_while_lock_is_held(self):
        root = Path(tempfile.mkdtemp(prefix="profile-lock-"))
        self.addCleanup(shutil.rmtree, root, True)
        lock = root / "profile.lock"
        release = root / "release"
        command = [
            sys.executable,
            "-m",
            "ops.profile_lock",
            "--lock",
            str(lock),
            "--timeout",
            "2",
            "--",
            sys.executable,
            "-c",
            "from pathlib import Path\n"
            "import time\n"
            f"release = Path({str(release)!r})\n"
            "while not release.exists(): time.sleep(0.02)\n",
        ]
        first = subprocess.Popen(command)
        self.addCleanup(lambda: first.poll() is None and first.kill())
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if (
                lock.exists()
                and f"pid={first.pid} " in lock.read_text()
            ):
                break
            if first.poll() is not None:
                self.fail(
                    f"first lock holder exited early: {first.returncode}"
                )
            time.sleep(0.01)
        else:
            self.fail("first writer did not acquire the lock")

        with self.assertRaises(ProfileLockTimeout):
            with profile_lock(lock, timeout_seconds=0.1):
                self.fail("second writer acquired a held lock")

        release.touch()
        self.assertEqual(first.wait(timeout=20), 0)
