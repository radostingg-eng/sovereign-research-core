"""An Azure CLI profile owned by Sovereign, never the interactive work profile."""
from __future__ import annotations

import os
from pathlib import Path

from runtime.profile_paths import local_state_dir


def azure_cli_environment() -> dict[str, str]:
    # Per profile once one is attached, so two profiles never share a login.
    configured = os.environ.get("SOVEREIGN_AZURE_CONFIG_DIR", "").strip()
    return {
        **os.environ,
        "AZURE_CONFIG_DIR": str(
            Path(configured).expanduser() if configured
            else local_state_dir(Path.home() / ".azure-sovereign")),
    }
