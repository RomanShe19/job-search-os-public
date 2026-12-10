"""Canonical private state and repository extension identity paths."""
from __future__ import annotations

import json
import os
import re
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


def extension_version() -> str:
    manifest = Path(__file__).resolve().parents[2] / "browser_extension" / "phase15_native" / "manifest.json"
    version = json.loads(manifest.read_text(encoding="utf-8"))["version"]
    if not isinstance(version, str) or not version:
        raise ValueError("Invalid extension version")
    return version


def extension_id(env: Mapping[str, str] | None = None) -> str:
    values = os.environ if env is None else env
    identity = values.get("JOB_SEARCH_OS_EXTENSION_ID", "elmiaomplcflnnaejelehnfilgfkhhhp")
    if re.fullmatch(r"[a-p]{32}", identity) is None:
        raise ValueError("Invalid extension identity")
    return identity
