from __future__ import annotations

import json
import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .phase15 import (
    MAX_REUSE_TTL_HOURS,
    PHASE15_REVISION,
    PHASE15_STATE_COMPLETE,
    PHASE15_STATE_PARTIAL,
    default_config_path,
)

_REPORT_NAME = re.compile(
    r"^phase15-safe-(?P<stamp>[0-9]{8}T[0-9]{12}Z)-(?P<digest>[0-9a-f]{8})\.json$"
)
_ZERO_SIDE_EFFECT_KEYS = (
    "pipeline_write_count",
    "ready_write_count",
    "cv_fork_count",
    "cover_letter_count",
    "auto_apply_count",
)


class Phase16AcceptanceError(RuntimeError):
    """Raised when the accepted final Phase15 aggregate cannot be resolved locally."""


@dataclass(frozen=True, slots=True)
class Phase15AcceptanceSnapshot:
    ended_at: datetime
    reuse_ttl: timedelta
    matched_report_count: int


def resolve_phase15_acceptance(
    *,
    config_path: str | Path | None,
    expected_input_digest: str,
    expected_input_candidate_count: int,
    expected_excluded_count: int,
    expected_target_count: int,
    expected_live_count: int,
    expected_hold_verify_count: int,
) -> Phase15AcceptanceSnapshot:
    """Resolve the latest local safe report that exactly matches the accepted Phase15 partition."""
    path = _existing_file(default_config_path() if config_path is None else Path(config_path), "Phase15 config")
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise Phase16AcceptanceError("Phase15 config is unreadable while resolving acceptance.") from exc
    if not isinstance(config, Mapping):
        raise Phase16AcceptanceError("Phase15 config must be a JSON object while resolving acceptance.")

    safe_dir_raw = config.get("safe_report_dir")
    if not isinstance(safe_dir_raw, str) or not safe_dir_raw.strip():
        raise Phase16AcceptanceError("Phase15 config is missing a usable safe_report_dir.")
    safe_dir = _existing_directory(Path(safe_dir_raw), "Phase15 safe report directory")

    ttl_raw = config.get("reuse_ttl_hours")
    if isinstance(ttl_raw, bool) or not isinstance(ttl_raw, (int, float)):
        raise Phase16AcceptanceError("Phase15 reuse_ttl_hours is invalid.")
    ttl_hours = float(ttl_raw)
    if not math.isfinite(ttl_hours) or ttl_hours <= 0 or ttl_hours > MAX_REUSE_TTL_HOURS:
        raise Phase16AcceptanceError("Phase15 reuse_ttl_hours is outside the accepted bounds.")
    reuse_ttl = timedelta(hours=ttl_hours)

    workspace_raw = os.environ.get("GITHUB_WORKSPACE")
    if workspace_raw:
        workspace = Path(workspace_raw).expanduser().resolve(strict=False)
        if _is_within(path, workspace) or _is_within(safe_dir, workspace):
            raise Phase16AcceptanceError("Phase15 acceptance material must remain outside GITHUB_WORKSPACE.")

    expected_state = (
        PHASE15_STATE_PARTIAL if expected_hold_verify_count else PHASE15_STATE_COMPLETE
    )
    expected_terminal_count = expected_live_count
    expected_digest_suffix = expected_input_digest[7:15]
    matches: list[datetime] = []

    try:
        children = tuple(safe_dir.iterdir())
    except OSError as exc:
        raise Phase16AcceptanceError("Phase15 safe report directory cannot be enumerated.") from exc

    for candidate in children:
        name_match = _REPORT_NAME.fullmatch(candidate.name)
        if name_match is None:
            continue
        if name_match.group("digest") != expected_digest_suffix:
            continue
        if candidate.is_symlink():
            raise Phase16AcceptanceError("Phase15 safe report path must not be a symbolic link.")
        if not candidate.is_file():
            continue
        try:
            payload = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise Phase16AcceptanceError("A Phase15 safe report is unreadable or malformed.") from exc
        if not isinstance(payload, Mapping):
            raise Phase16AcceptanceError("A Phase15 safe report must be a JSON object.")
        if not _matches_accepted_report(
            payload,
            expected_state=expected_state,
            expected_input_digest=expected_input_digest,
            expected_input_candidate_count=expected_input_candidate_count,
            expected_excluded_count=expected_excluded_count,
            expected_target_count=expected_target_count,
            expected_terminal_count=expected_terminal_count,
            expected_live_count=expected_live_count,
            expected_hold_verify_count=expected_hold_verify_count,
        ):
            continue
        try:
            ended_at = datetime.strptime(
                name_match.group("stamp"), "%Y%m%dT%H%M%S%fZ"
            ).replace(tzinfo=UTC)
        except ValueError as exc:
            raise Phase16AcceptanceError("Phase15 safe report timestamp is malformed.") from exc
        matches.append(ended_at)

    if not matches:
        raise Phase16AcceptanceError(
            "Accepted final Phase15 safe report was not found in the configured local report directory."
        )
    return Phase15AcceptanceSnapshot(
        ended_at=max(matches),
        reuse_ttl=reuse_ttl,
        matched_report_count=len(matches),
    )


def _matches_accepted_report(
    payload: Mapping[str, object],
    *,
    expected_state: str,
    expected_input_digest: str,
    expected_input_candidate_count: int,
    expected_excluded_count: int,
    expected_target_count: int,
    expected_terminal_count: int,
    expected_live_count: int,
    expected_hold_verify_count: int,
) -> bool:
    expected = {
        "state": expected_state,
        "revision": PHASE15_REVISION,
        "input_digest": expected_input_digest,
        "input_candidate_count": expected_input_candidate_count,
        "excluded_count": expected_excluded_count,
        "target_count": expected_target_count,
        "terminal_count": expected_terminal_count,
        "live_count": expected_live_count,
        "closed_count": 0,
        "archived_count": 0,
        "unresolved_count": expected_hold_verify_count,
        "remaining_unattempted_count": 0,
        "session_state": "SESSION_READY",
        "circuit_open": False,
        "circuit_failure": None,
    }
    if any(payload.get(key) != value for key, value in expected.items()):
        return False
    if any(payload.get(key) != 0 for key in _ZERO_SIDE_EFFECT_KEYS):
        return False

    reused = payload.get("reused_count")
    network = payload.get("network_requests_performed")
    if isinstance(reused, bool) or not isinstance(reused, int) or reused < 0:
        return False
    if isinstance(network, bool) or not isinstance(network, int) or network < 0:
        return False
    if reused > expected_terminal_count:
        return False

    failures = payload.get("failure_counts")
    if not isinstance(failures, Mapping):
        return False
    failure_total = 0
    for value in failures.values():
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return False
        failure_total += value
    if failure_total != expected_hold_verify_count:
        return False
    return True


def _existing_file(path: Path, label: str) -> Path:
    candidate = path.expanduser()
    _reject_symlink_components(candidate, label)
    candidate = candidate.resolve(strict=False)
    if not candidate.is_file():
        raise Phase16AcceptanceError(f"{label} does not exist as a regular file.")
    return candidate


def _existing_directory(path: Path, label: str) -> Path:
    candidate = path.expanduser()
    _reject_symlink_components(candidate, label)
    candidate = candidate.resolve(strict=False)
    if not candidate.is_dir():
        raise Phase16AcceptanceError(f"{label} does not exist as a directory.")
    return candidate


def _reject_symlink_components(path: Path, label: str) -> None:
    absolute = path if path.is_absolute() else Path.cwd() / path
    for component in (absolute, *absolute.parents):
        if component.is_symlink():
            raise Phase16AcceptanceError(f"{label} must not use a symlink path.")


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.resolve(strict=False).relative_to(parent.resolve(strict=False))
    except ValueError:
        return False
    return True
