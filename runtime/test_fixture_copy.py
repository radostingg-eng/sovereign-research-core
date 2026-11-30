"""Copy a read-only test template into a separate writable tree."""

import shutil
import subprocess
import sys
from pathlib import Path


def copy_fixture_tree(template: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin":
        # APFS clonefile uses copy-on-write; hard links would leak edits.
        copied = subprocess.run(
            ["cp", "-c", "-R", f"{template}/.", str(destination)],
            capture_output=True,
        )
        if copied.returncode == 0:
            return
    shutil.copytree(template, destination, dirs_exist_ok=True)
