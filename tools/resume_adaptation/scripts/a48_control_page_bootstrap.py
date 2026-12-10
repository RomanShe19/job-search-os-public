from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Mapping
from pathlib import Path

_CONTROL_URL = "https://hh.ru/applicant/profile/me"
_PROFILE_PARTS = ("JobSearchOS", "hh_phase15", "chrome-cdp-profile")
_EXTENSION_NAME = "Job Search OS Phase15 Native Capture"
_EXTENSION_VERSION = "0.2.4"
_EXTENSION_ID_RE = re.compile(r"^[a-p]{32}$")
_UNPACKED_LOCATION = 4
_SETTLE_SECONDS = 1.0


class A48ControlPageBootstrapError(RuntimeError):
    """Fail-closed local browser bootstrap error."""


def _read_json_object(path: Path) -> dict[str, object] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def _profile_directories(user_data_root: Path) -> tuple[Path, ...]:
    candidates: list[Path] = []
    default = user_data_root / "Default"
    if default.is_dir() and not default.is_symlink():
        candidates.append(default)
    try:
        children = tuple(user_data_root.iterdir())
    except OSError:
        children = ()
    for child in children:
        if (
            child.is_dir()
            and not child.is_symlink()
            and child.name.startswith("Profile ")
            and child not in candidates
        ):
            candidates.append(child)
    return tuple(candidates)


def _extension_entry_is_disabled(raw_entry: Mapping[str, object]) -> bool:
    state = raw_entry.get("state")
    if state is not None and state != 1:
        return True
    disable_reasons = raw_entry.get("disable_reasons")
    if isinstance(disable_reasons, int):
        return disable_reasons != 0
    if isinstance(disable_reasons, list):
        return bool(disable_reasons)
    return disable_reasons is not None


def _discover_extension_profile(user_data_root: Path) -> str:
    matches: dict[tuple[str, str], str] = {}
    for profile_dir in _profile_directories(user_data_root):
        for preference_name in ("Secure Preferences", "Preferences"):
            payload = _read_json_object(profile_dir / preference_name)
            if payload is None:
                continue
            extensions = payload.get("extensions")
            if not isinstance(extensions, Mapping):
                continue
            settings = extensions.get("settings")
            if not isinstance(settings, Mapping):
                continue
            for extension_id, raw_entry in settings.items():
                if (
                    not isinstance(extension_id, str)
                    or _EXTENSION_ID_RE.fullmatch(extension_id) is None
                    or not isinstance(raw_entry, Mapping)
                    or raw_entry.get("location") != _UNPACKED_LOCATION
                    or _extension_entry_is_disabled(raw_entry)
                ):
                    continue
                raw_path = raw_entry.get("path")
                if not isinstance(raw_path, str) or not raw_path:
                    continue
                source_root = Path(raw_path)
                if not source_root.is_absolute():
                    continue
                try:
                    resolved_root = source_root.resolve(strict=True)
                except OSError:
                    continue
                if not resolved_root.is_dir() or resolved_root.is_symlink():
                    continue
                manifest = _read_json_object(resolved_root / "manifest.json")
                if (
                    manifest is None
                    or manifest.get("name") != _EXTENSION_NAME
                    or manifest.get("version") != _EXTENSION_VERSION
                ):
                    continue
                key = (profile_dir.name.casefold(), extension_id)
                matches[key] = profile_dir.name

    if not matches:
        raise A48ControlPageBootstrapError("A48_CONTROL_EXTENSION_NOT_FOUND")
    if len(matches) != 1:
        raise A48ControlPageBootstrapError("A48_CONTROL_EXTENSION_AMBIGUOUS")
    return next(iter(matches.values()))


def _find_chrome_executable(local_app_data: Path) -> Path:
    candidates: list[Path] = []
    for key in ("ProgramFiles", "ProgramFiles(x86)"):
        value = os.environ.get(key)
        if value:
            candidates.append(Path(value) / "Google" / "Chrome" / "Application" / "chrome.exe")
    candidates.append(local_app_data / "Google" / "Chrome" / "Application" / "chrome.exe")
    for candidate in candidates:
        if candidate.is_file() and not candidate.is_symlink():
            return candidate.resolve(strict=True)
    raise A48ControlPageBootstrapError("A48_CONTROL_CHROME_NOT_FOUND")


def _launch_control_page(
    *,
    chrome: Path,
    user_data_root: Path,
    profile_directory: str,
) -> None:
    args = [
        str(chrome),
        f"--user-data-dir={user_data_root}",
        f"--profile-directory={profile_directory}",
        "--no-first-run",
        "--no-default-browser-check",
        _CONTROL_URL,
    ]
    try:
        subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            shell=False,
        )
    except OSError as exc:
        raise A48ControlPageBootstrapError("A48_CONTROL_CHROME_START_FAILED") from exc


def main() -> int:
    if os.name != "nt":
        print("A48_CONTROL_PAGE_BOOTSTRAP_STOPPED_SAFE:A48_CONTROL_WINDOWS_REQUIRED", file=sys.stderr)
        return 2
    local_app_data_raw = os.environ.get("LOCALAPPDATA")
    if not local_app_data_raw:
        print("A48_CONTROL_PAGE_BOOTSTRAP_STOPPED_SAFE:A48_CONTROL_LOCALAPPDATA_MISSING", file=sys.stderr)
        return 2

    try:
        local_app_data = Path(local_app_data_raw).resolve(strict=True)
        user_data_root = local_app_data.joinpath(*_PROFILE_PARTS)
        if not user_data_root.is_dir() or user_data_root.is_symlink():
            raise A48ControlPageBootstrapError("A48_CONTROL_PROFILE_MISSING")
        user_data_root = user_data_root.resolve(strict=True)
        profile_directory = _discover_extension_profile(user_data_root)
        chrome = _find_chrome_executable(local_app_data)
        _launch_control_page(
            chrome=chrome,
            user_data_root=user_data_root,
            profile_directory=profile_directory,
        )
        time.sleep(_SETTLE_SECONDS)
    except (A48ControlPageBootstrapError, OSError) as exc:
        code = str(exc) if str(exc).startswith("A48_CONTROL_") else "A48_CONTROL_BOOTSTRAP_FAILED"
        print(f"A48_CONTROL_PAGE_BOOTSTRAP_STOPPED_SAFE:{code}", file=sys.stderr)
        return 2

    print("A48_CONTROL_PAGE_BOOTSTRAP=OPENED_SAME_PROFILE")
    print(f"A48_CONTROL_PAGE_BOOTSTRAP_PROFILE={profile_directory}")
    print("A48_CONTROL_PAGE_BOOTSTRAP_NAVIGATION_COUNT=1")
    print("A48_CONTROL_PAGE_BOOTSTRAP_MUTATION_AUTHORITY=FALSE")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
