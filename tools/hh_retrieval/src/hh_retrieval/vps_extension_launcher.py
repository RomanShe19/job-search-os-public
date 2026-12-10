"""Opt-in launcher for the authorized VPS Chromium Phase15 runtime.

Operator entrypoint: export JOB_SEARCH_OS_AUTHORIZED_VPS_CHROMIUM=1 before
running HH process/verify. This enables read-only browser retrieval only.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import stat
import subprocess
from collections.abc import Mapping
from pathlib import Path

from .runtime_paths import extension_id

PROFILE = Path("/home/operator/.local/state/job-search-os-vps/chromium-profile")
XAUTHORITY = Path("/home/operator/.local/state/job-search-os-vps/desktop/Xauthority")
CHROME = Path("/usr/bin/google-chrome")
DISPLAY = ":91"
APPROVED_EXTENSION_IDS = frozenset({"elmiaomplcflnnaejelehnfilgfkhhhp"})
APPROVED_EXTENSION_NAME = "Job Search OS Phase15 Native Capture"
MIN_EXTENSION_VERSION = (0, 2, 4)
EXTENSION_ID = "elmiaomplcflnnaejelehnfilgfkhhhp"
WAKE_PAGE = "m23_wake.html"
LOOPBACK_PORT = 9233
EXTENSION_ROOT = Path(__file__).resolve().parents[2] / "browser_extension" / "phase15_native"
VPS_OPT_IN = "JOB_SEARCH_OS_AUTHORIZED_VPS_CHROMIUM"
_APPROVED_CHROME_TARGET = Path("/opt/google/chrome/google-chrome")
_APPROVED_HOME = "/home/operator"
_APPROVED_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


class VpsLauncherRefused(RuntimeError):
    """The requested VPS launch did not meet its explicit safety contract."""


def vps_chromium_opted_in(environ: Mapping[str, str] | None = None) -> bool:
    """True only for the exact documented operator value; reject malformed values."""
    value = (os.environ if environ is None else environ).get(VPS_OPT_IN)
    if value is None or value == "":
        return False
    if value != "1":
        raise VpsLauncherRefused(f"{VPS_OPT_IN} must be exactly '1'.")
    return True


def _private_owned_directory(path: Path) -> None:
    if not path.is_absolute():
        raise VpsLauncherRefused("VPS profile path must be absolute.")
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current = current / part
        if current.is_symlink():
            raise VpsLauncherRefused("VPS profile path contains a symbolic link.")
        try:
            info = current.stat(follow_symlinks=False)
        except OSError as exc:
            raise VpsLauncherRefused("VPS profile path is unavailable.") from exc
        if not stat.S_ISDIR(info.st_mode) or info.st_uid not in {0, os.getuid()} or info.st_mode & 0o022:
            raise VpsLauncherRefused("VPS profile path has an untrusted ancestor or directory.")
        if current == path and (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
        ):
            raise VpsLauncherRefused("VPS profile must be a private directory owned by this user.")


def _validate_xauthority(path: Path) -> None:
    if path != XAUTHORITY or not path.is_absolute():
        raise VpsLauncherRefused("Unexpected authorized display credential path.")
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        try:
            info = current.stat(follow_symlinks=False)
        except OSError as exc:
            raise VpsLauncherRefused("Authorized display credential path is unavailable.") from exc
        if current.is_symlink():
            raise VpsLauncherRefused("Authorized display credential path contains a symbolic link.")
        if current != path and (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid not in {0, os.getuid()}
            or info.st_mode & 0o022
        ):
            raise VpsLauncherRefused("Authorized display credential path has an untrusted ancestor.")
        if current == path:
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise VpsLauncherRefused("Display credential file must be private and owned by this user.")
        elif not stat.S_ISDIR(info.st_mode):
            raise VpsLauncherRefused("Display credential path contains a non-directory ancestor.")


def _headed_child_environment() -> dict[str, str]:
    return {"HOME": _APPROVED_HOME, "PATH": _APPROVED_PATH, "DISPLAY": DISPLAY,
            "XAUTHORITY": str(XAUTHORITY), "XDG_SESSION_TYPE": "x11"}


def _validate_native_chrome(path: Path) -> None:
    if path != CHROME:
        raise VpsLauncherRefused("Only the approved system Chrome entrypoint is allowed.")
    try:
        resolved = path.resolve(strict=True)
        info = resolved.stat(follow_symlinks=False)
    except OSError as exc:
        raise VpsLauncherRefused("Approved native Chrome executable is unavailable.") from exc
    if resolved != _APPROVED_CHROME_TARGET or not stat.S_ISREG(info.st_mode):
        raise VpsLauncherRefused("Native Chrome does not resolve to the approved package binary.")
    if info.st_uid != 0 or info.st_mode & 0o022:
        raise VpsLauncherRefused("Approved Chrome package binary has unsafe ownership or permissions.")


def _validate_vps_context(env: Mapping[str, str]) -> None:
    if not vps_chromium_opted_in(env):
        raise VpsLauncherRefused("Explicit VPS Chromium opt-in is required.")
    if os.name != "posix" or not Path("/proc").is_dir():
        raise VpsLauncherRefused("VPS browser launcher supports the authorized Linux host only.")
    ci_keys = (
        "CI", "GITHUB_ACTIONS", "GITLAB_CI", "BUILDKITE", "CIRCLECI",
        "JENKINS_URL", "TF_BUILD", "CLOUD_EXECUTION",
    )
    if any(env.get(key, "").strip().casefold() not in {"", "0", "false", "no", "off"} for key in ci_keys):
        raise VpsLauncherRefused("VPS browser launch is refused in CI/cloud execution.")
    if PROFILE != Path("/home/operator/.local/state/job-search-os-vps/chromium-profile"):
        raise VpsLauncherRefused("Unexpected authorized VPS profile path.")
    resolved_extension_id = extension_id(env)
    if EXTENSION_ID not in APPROVED_EXTENSION_IDS or resolved_extension_id not in APPROVED_EXTENSION_IDS:
        raise VpsLauncherRefused("Unexpected accepted extension identity.")
    if EXTENSION_ROOT.is_symlink() or (EXTENSION_ROOT / "manifest.json").is_symlink():
        raise VpsLauncherRefused("Repository extension source path must not be a symbolic link.")
    try:
        manifest = json.loads((EXTENSION_ROOT / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise VpsLauncherRefused("Repository extension manifest is unavailable.") from exc
    version_text = manifest.get("version")
    version_match = (
        re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", version_text)
        if isinstance(version_text, str)
        else None
    )
    if (
        not isinstance(manifest, dict)
        or manifest.get("manifest_version") != 3
        or manifest.get("name") != APPROVED_EXTENSION_NAME
        or version_match is None
        or tuple(map(int, version_match.groups())) < MIN_EXTENSION_VERSION
    ):
        raise VpsLauncherRefused("Repository extension version is not the accepted runtime version.")
    _private_owned_directory(PROFILE)
    if env.get("DISPLAY") != DISPLAY or env.get("XAUTHORITY") != str(XAUTHORITY):
        raise VpsLauncherRefused("Authorized headed VPS display context is required.")
    _validate_xauthority(XAUTHORITY)
    _validate_native_chrome(CHROME)
    for key in ("CHROME_EXTRA_FLAGS", "GOOGLE_CHROME_FLAGS", "CHROMIUM_FLAGS",
                "CHROME_USER_FLAGS", "CHROMIUM_USER_FLAGS", "CHROME_WRAPPER",
                "LD_PRELOAD", "LD_LIBRARY_PATH"):
        try:
            flags = shlex.split(env.get(key, ""))
        except ValueError as exc:
            raise VpsLauncherRefused("Malformed inherited Chromium flags are forbidden.") from exc
        if any(flag.startswith(("--no-sandbox", "--headless", "--remote-debugging", "--disable-web-security")) for flag in flags):
            raise VpsLauncherRefused("Unsafe inherited Chromium launch flags are forbidden.")


def launch_vps_phase15_browser(*, environ: Mapping[str, str] | None = None) -> subprocess.Popen[bytes]:
    """Launch headed Chrome to the Phase15 content-script start page (not M23 wake)."""
    env = os.environ if environ is None else environ
    _validate_vps_context(env)
    command = [
        str(CHROME), f"--user-data-dir={PROFILE}", "--no-first-run",
        "--no-default-browser-check", "https://hh.ru/applicant/profile/me",
    ]
    child_env = _headed_child_environment()
    return subprocess.Popen(
        command, shell=False, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, close_fds=True, env=child_env,
    )


def launch_vps_extension_wake(*, authorized: bool = False, environ: Mapping[str, str] | None = None) -> subprocess.Popen[bytes]:
    """Open the M23 wake page only for its existing profile/resume GET-only workflow."""
    env = os.environ if environ is None else environ
    if authorized is not True:
        raise VpsLauncherRefused("Explicit per-call VPS launch authorization is required.")
    _validate_vps_context({**env, VPS_OPT_IN: "1"})
    command = [str(CHROME), f"--user-data-dir={PROFILE}", f"chrome-extension://{EXTENSION_ID}/{WAKE_PAGE}"]
    child_env = _headed_child_environment()
    return subprocess.Popen(
        command, shell=False, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, close_fds=True, env=child_env,
    )


__all__ = [
    "VPS_OPT_IN", "VpsLauncherRefused", "launch_vps_extension_wake",
    "launch_vps_phase15_browser", "vps_chromium_opted_in",
]
