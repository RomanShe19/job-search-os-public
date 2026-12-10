from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlparse

_TARGET_MODULE = "resume_adaptation.current_membership_preserve_identity_probe_cli"
_SOURCE_FILES = (
    "manifest.json",
    "service_worker.js",
    "m23_reload.html",
    "m23_reload.js",
    "m23_wake.html",
    "m23_wake.js",
)
_MAX_SOURCE_BYTES = 2 * 1024 * 1024
_PHASE15_COMMAND_PATH = "/command"
_CONTROL_PATH = "/applicant/profile/me"
_WAKE_REQUEST_ID = 2_147_000_001
_RELOAD_REQUEST_ID = 2_147_000_002
_POST_CAPTURE_SETTLE_SECONDS = 0.75
_RELOAD_ISSUE_TIMEOUT_SECONDS = 5.0
_POST_RELOAD_ISSUE_SETTLE_SECONDS = 0.5
_LIFECYCLE_TRANSPORT = "CONTROL_PAGE_OWNED_TAB"

# The immutable M48 baseline profile is derived at runtime from the exact detached
# subject worktree. The separately reviewed F0 source is pinned because the user's
# installed unpacked extension is bound to that source content, even when its worktree
# HEAD is an earlier ancestor with the same extension subtree.
_F0_HARDENED_PROFILE: dict[str, str] = {
    "manifest.json": "648562a0192ac06680b1b5793c559536da1dbf14",
    "service_worker.js": "6a5ee314bf68d3f66a6082a1b01f31b153d78651",
    "m23_reload.html": "1c0bdd784fd6fdd69c097f723cd771e19080e689",
    "m23_reload.js": "6b1e24eec91072e70f742d3d368d16744f5fbdb1",
    "m23_wake.html": "196d52d74f734337d4f0ca24e3abf2dd4f302d36",
    "m23_wake.js": "7e87a9f1c9aa26b020d684cc08a483bb31dccb5c",
}


def _normalized_source_bytes(path: Path) -> bytes:
    if not path.is_file() or path.is_symlink():
        raise RuntimeError("M48_INSTALLED_EXTENSION_SOURCE_INVALID")
    raw = path.read_bytes()
    if len(raw) > _MAX_SOURCE_BYTES:
        raise RuntimeError("M48_INSTALLED_EXTENSION_SOURCE_INVALID")
    return raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def _normalized_git_blob_sha(path: Path) -> str:
    raw = _normalized_source_bytes(path)
    header = f"blob {len(raw)}\0".encode("ascii")
    return hashlib.sha1(header + raw).hexdigest()


def _source_blob_map(root: Path) -> dict[str, str]:
    return {name: _normalized_git_blob_sha(root / name) for name in _SOURCE_FILES}


def _approved_source_profiles(baseline_root: Path) -> dict[str, dict[str, str]]:
    try:
        baseline = _source_blob_map(baseline_root)
    except OSError as exc:
        raise RuntimeError("M48_BASELINE_EXTENSION_SOURCE_INVALID") from exc
    return {
        "BASELINE_EXACT_HEAD": baseline,
        "F0_HARDENED_40CFFEDC": dict(_F0_HARDENED_PROFILE),
    }


def _match_source_profile(
    actual: Mapping[str, str],
    *,
    profiles: Mapping[str, Mapping[str, str]],
) -> str:
    matches = [name for name, expected in profiles.items() if dict(actual) == dict(expected)]
    if len(matches) != 1:
        raise RuntimeError("M48_INSTALLED_EXTENSION_SOURCE_UNAPPROVED")
    return matches[0]


def _attest_source_profile(
    root: Path,
    *,
    profiles: Mapping[str, Mapping[str, str]],
) -> str:
    try:
        return _match_source_profile(_source_blob_map(root), profiles=profiles)
    except OSError as exc:
        raise RuntimeError("M48_INSTALLED_EXTENSION_SOURCE_INVALID") from exc


def _discover_attested_installed_extension(
    browser: Any,
    profile_root: Path,
    *,
    profiles: Mapping[str, Mapping[str, str]],
) -> tuple[str, str, str]:
    matches: dict[tuple[str, str, str], tuple[str, str, str]] = {}
    stale_version_seen = False
    disabled_match_seen = False
    source_mismatch_seen = False

    for profile_dir in browser._profile_directories(profile_root):
        profile_name = profile_dir.name
        for preference_name in ("Secure Preferences", "Preferences"):
            payload = browser._read_json_object(profile_dir / preference_name)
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
                    or browser._M23_EXTENSION_ID_RE.fullmatch(extension_id) is None
                    or not isinstance(raw_entry, Mapping)
                ):
                    continue
                if raw_entry.get("location") != browser._M23_UNPACKED_LOCATION:
                    continue
                raw_path = raw_entry.get("path")
                if not isinstance(raw_path, str) or not raw_path:
                    continue
                extension_root = Path(raw_path)
                if not extension_root.is_absolute():
                    continue
                try:
                    resolved_root = extension_root.resolve(strict=True)
                except OSError:
                    continue
                if not resolved_root.is_dir() or resolved_root.is_symlink():
                    continue

                manifest = browser._read_json_object(resolved_root / "manifest.json")
                if manifest is None or manifest.get("name") != browser._M23_EXTENSION_NAME:
                    continue
                version = manifest.get("version")
                if not isinstance(version, str):
                    continue
                if version != browser._M23_EXTENSION_VERSION:
                    stale_version_seen = True
                    continue
                if browser._extension_entry_is_explicitly_disabled(raw_entry):
                    disabled_match_seen = True
                    continue

                try:
                    source_profile = _attest_source_profile(
                        resolved_root,
                        profiles=profiles,
                    )
                except RuntimeError:
                    source_mismatch_seen = True
                    continue

                key = (
                    extension_id,
                    str(resolved_root).casefold(),
                    profile_name.casefold(),
                )
                matches[key] = (extension_id, source_profile, profile_name)

    if not matches:
        if disabled_match_seen:
            raise RuntimeError("M48_INSTALLED_EXTENSION_DISABLED")
        if source_mismatch_seen:
            raise RuntimeError("M48_INSTALLED_EXTENSION_SOURCE_UNAPPROVED")
        if stale_version_seen:
            raise RuntimeError("M48_INSTALLED_EXTENSION_VERSION_MISMATCH")
        raise RuntimeError("M48_INSTALLED_EXTENSION_NOT_FOUND")
    if len(matches) != 1:
        raise RuntimeError("M48_INSTALLED_EXTENSION_AMBIGUOUS")
    return next(iter(matches.values()))


def _is_control_url(value: str) -> bool:
    try:
        target = urlparse(value)
        port = target.port
    except (TypeError, ValueError):
        return False
    hostname = (target.hostname or "").casefold()
    return (
        target.scheme.casefold() == "https"
        and (hostname == "hh.ru" or hostname.endswith(".hh.ru"))
        and target.username is None
        and target.password is None
        and port in {None, 443}
        and target.path.rstrip("/") == _CONTROL_PATH
    )


class _OwnedTabLifecycleBridge:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._extension_id: str | None = None
        self._wake_dispatched = False
        self._reload_armed = False
        self._reload_dispatched = False
        self.wake_issued = threading.Event()
        self.reload_issued = threading.Event()

    def configure_extension(self, extension_id: str) -> None:
        with self._lock:
            if self._extension_id is not None and self._extension_id != extension_id:
                raise RuntimeError("M48_EXTENSION_IDENTITY_CHANGED")
            self._extension_id = extension_id

    def control_command(self, current_url: str) -> dict[str, object]:
        if not _is_control_url(current_url):
            return {"action": "wait"}
        with self._lock:
            extension_id = self._extension_id
            if extension_id is None:
                return {"action": "wait"}
            if not self._wake_dispatched:
                self._wake_dispatched = True
                self.wake_issued.set()
                return {
                    "action": "navigate",
                    "request_id": _WAKE_REQUEST_ID,
                    "url": f"chrome-extension://{extension_id}/m23_wake.html",
                }
            if self._reload_armed and not self._reload_dispatched:
                self._reload_dispatched = True
                self.reload_issued.set()
                return {
                    "action": "navigate",
                    "request_id": _RELOAD_REQUEST_ID,
                    "url": f"chrome-extension://{extension_id}/m23_reload.html",
                }
            return {"action": "wait"}

    def arm_reload(self) -> None:
        with self._lock:
            if not self.wake_issued.is_set():
                raise RuntimeError("M48_EXTENSION_WAKE_NOT_ISSUED")
            self._reload_armed = True

    def wait_for_reload_issue(self, timeout_seconds: float) -> bool:
        return self.reload_issued.wait(timeout_seconds)

    @property
    def wake_navigation_count(self) -> int:
        return int(self.wake_issued.is_set())

    @property
    def reload_navigation_count(self) -> int:
        return int(self.reload_issued.is_set())


def _lifecycle_handler_factory(
    base_factory: Any,
    bridge: _OwnedTabLifecycleBridge,
) -> Any:
    def factory(coordinator: Any, port: int) -> Any:
        base_handler = base_factory(coordinator, port)

        class Handler(base_handler):
            def do_GET(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                if parsed.path != _PHASE15_COMMAND_PATH:
                    super().do_GET()
                    return
                if not self._authorized():
                    self._json_response(403, {"error": "forbidden"})
                    return
                try:
                    pairs = tuple(
                        parse_qsl(
                            parsed.query,
                            keep_blank_values=True,
                            strict_parsing=True,
                        )
                    )
                except ValueError:
                    self._json_response(404, {"error": "not_found"})
                    return
                if len(pairs) != 1 or pairs[0][0] != "current_url":
                    self._json_response(404, {"error": "not_found"})
                    return
                self._json_response(200, bridge.control_command(pairs[0][1]))

        return Handler

    return factory


def _installed_attested_extension_launcher(
    bridge: _OwnedTabLifecycleBridge,
    *,
    port: int | None = None,
) -> str:
    from hh_retrieval import browser_extension_get_only as browser
    from hh_retrieval.phase15_browser_spike import BrowserSpikeTransportError

    if os.name != "nt":
        raise BrowserSpikeTransportError("Attested M48 extension reuse requires Windows.")
    if port is None:
        port = browser.DEFAULT_LOOPBACK_PORT
    if port != browser.DEFAULT_LOOPBACK_PORT:
        raise BrowserSpikeTransportError(
            "Attested M48 extension reuse requires the accepted loopback port."
        )

    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        raise BrowserSpikeTransportError(
            "LOCALAPPDATA is required for attested M48 extension reuse."
        )
    profile = Path(local_app_data).joinpath(*browser._DEFAULT_PROFILE_PARTS)
    profile.mkdir(parents=True, exist_ok=True)
    if profile.is_symlink():
        raise BrowserSpikeTransportError("Dedicated Chrome profile must not be symbolic link.")

    try:
        baseline_root = browser._current_extension_source_root().resolve(strict=True)
        profiles = _approved_source_profiles(baseline_root)
        profile_root = profile.resolve(strict=True)
        extension_id, source_profile, profile_directory = (
            _discover_attested_installed_extension(
                browser,
                profile_root,
                profiles=profiles,
            )
        )
        bridge.configure_extension(extension_id)
    except (OSError, RuntimeError) as exc:
        raise BrowserSpikeTransportError(str(exc)) from exc

    print("M48_EXTENSION_LAUNCH_MODE=INSTALLED_ATTESTED_OWNED_TAB")
    print(f"M48_EXTENSION_SOURCE_PROFILE={source_profile}")
    print(f"M48_EXTENSION_CHROME_PROFILE={profile_directory}")
    print(f"M48_EXTENSION_WAKE_TRANSPORT={_LIFECYCLE_TRANSPORT}")
    return extension_id


def _argument_path(argv: list[str], flag: str) -> Path | None:
    matches: list[str] = []
    for index, value in enumerate(argv):
        if value == flag and index + 1 < len(argv):
            matches.append(argv[index + 1])
    if len(matches) != 1:
        return None
    return Path(matches[0]).resolve()


def _write_json(path: Path, value: dict[str, object]) -> None:
    raw = (
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    ).encode("utf-8")
    temporary = path.with_name(path.name + ".m48-dispatch.tmp")
    temporary.write_bytes(raw)
    temporary.replace(path)


def _rewrite_lifecycle_outputs(
    argv: list[str],
    bridge: _OwnedTabLifecycleBridge,
) -> dict[str, object] | None:
    safe_path = _argument_path(argv, "--safe-output")
    private_path = _argument_path(argv, "--private-output")
    lifecycle = {
        "extension_wake_navigation_count": bridge.wake_navigation_count,
        "extension_reload_navigation_count": bridge.reload_navigation_count,
        "extension_lifecycle_transport": _LIFECYCLE_TRANSPORT,
    }

    if private_path is not None and private_path.is_file():
        private_value = json.loads(private_path.read_text(encoding="utf-8"))
        if not isinstance(private_value, dict):
            raise RuntimeError("M48_PRIVATE_OUTPUT_INVALID")
        private_value.update(lifecycle)
        _write_json(private_path, private_value)

    safe_value: dict[str, object] | None = None
    if safe_path is not None and safe_path.is_file():
        raw_safe = json.loads(safe_path.read_text(encoding="utf-8"))
        if not isinstance(raw_safe, dict):
            raise RuntimeError("M48_SAFE_OUTPUT_INVALID")
        safe_value = raw_safe
        safe_value.update(lifecycle)
        if private_path is not None and private_path.is_file():
            safe_value["private_packet_sha256"] = hashlib.sha256(
                private_path.read_bytes()
            ).hexdigest()
        _write_json(safe_path, safe_value)

    return safe_value


def _run_target(argv: list[str]) -> int:
    from hh_retrieval.phase15_browser_spike import BrowserSpikeTransportError
    from resume_adaptation import current_membership_preserve_identity_probe_cli as cli
    from resume_adaptation import editor_get_only_transport as editor_transport

    bridge = _OwnedTabLifecycleBridge()
    original_handler_factory = editor_transport._handler_factory
    original_probe = cli.run_current_membership_preserve_identity_probe
    original_launcher = cli.launch_dedicated_chrome_get_only

    editor_transport._handler_factory = _lifecycle_handler_factory(
        original_handler_factory,
        bridge,
    )

    def launcher(*, port: int | None = None) -> str:
        return _installed_attested_extension_launcher(bridge, port=port)

    def probe_with_post_session_reload(*args: Any, **kwargs: Any) -> Any:
        result = original_probe(*args, **kwargs)
        time.sleep(_POST_CAPTURE_SETTLE_SECONDS)
        bridge.arm_reload()
        if not bridge.wait_for_reload_issue(_RELOAD_ISSUE_TIMEOUT_SECONDS):
            raise BrowserSpikeTransportError(
                "M48 extension-owned reload navigation was not issued."
            )
        time.sleep(_POST_RELOAD_ISSUE_SETTLE_SECONDS)
        return result

    cli.launch_dedicated_chrome_get_only = launcher
    cli.run_current_membership_preserve_identity_probe = probe_with_post_session_reload

    captured_stdout = io.StringIO()
    try:
        try:
            with contextlib.redirect_stdout(captured_stdout):
                exit_code = int(cli.main(argv))
        except BaseException:
            preserved = captured_stdout.getvalue()
            if preserved:
                print(preserved, end="")
            raise

        safe_value = _rewrite_lifecycle_outputs(argv, bridge)
        for line in captured_stdout.getvalue().splitlines():
            if line.startswith("M48_EXTENSION_"):
                print(line)
        if safe_value is not None:
            print(json.dumps(safe_value, ensure_ascii=False, sort_keys=True))
        else:
            preserved = captured_stdout.getvalue()
            if preserved:
                print(preserved, end="")
        return exit_code
    finally:
        editor_transport._handler_factory = original_handler_factory
        cli.launch_dedicated_chrome_get_only = original_launcher
        cli.run_current_membership_preserve_identity_probe = original_probe


def main() -> int:
    args = sys.argv[1:]
    if len(args) >= 2 and args[0] == "-m" and args[1] == _TARGET_MODULE:
        return _run_target(args[2:])

    real_python = os.environ.get("JOB_SEARCH_OS_M48_REAL_PYTHON", "").strip()
    if not real_python:
        raise RuntimeError("M48_REAL_PYTHON_MISSING")
    completed = subprocess.run([real_python, *args], check=False)
    return int(completed.returncode)


if __name__ == "__main__":
    raise SystemExit(main())
