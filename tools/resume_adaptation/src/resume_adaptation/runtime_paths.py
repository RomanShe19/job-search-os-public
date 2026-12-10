"""Cross-platform private state directory resolution."""
from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path


def default_state_root(env: Mapping[str, str] | None = None) -> Path:
    values = os.environ if env is None else env
    if values.get("JOB_SEARCH_OS_STATE_DIR"):
        return Path(values["JOB_SEARCH_OS_STATE_DIR"]).expanduser()
    if values.get("LOCALAPPDATA"):
        return Path(values["LOCALAPPDATA"]) / "JobSearchOS"
    if os.name == "posix":
        base = Path(values["XDG_STATE_HOME"]) if values.get("XDG_STATE_HOME") else Path.home() / ".local" / "state"
        return base / "job-search-os"
    raise RuntimeError("Private state directory cannot be resolved.")
