from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
import time
from collections.abc import Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlparse

_LOOPBACK_HOST = "127.0.0.1"
_LOOPBACK_PORT = 9233
_CONTRACT_HEADER = "X-JobSearchOS-Phase15"
_CONTRACT_VALUE = "browser-native-v1"
_CONTROL_URL = "https://hh.ru/applicant/profile/me"
_CONTROL_PATH = "/applicant/profile/me"
_PROFILE_PARTS = ("JobSearchOS", "hh_phase15", "chrome-cdp-profile")
_EXTENSION_NAME = "Job Search OS Phase15 Native Capture"
_EXTENSION_VERSION = "0.2.4"
_EXTENSION_ID_RE = re.compile(r"^[a-p]{32}$")
_UNPACKED_LOCATION = 4
_WAIT_SECONDS = 8.0
_POLL_SECONDS = 0.1
_MAX_SOURCE_BYTES = 2 * 1024 * 1024
_MAX_JSON_BYTES = 4096
_WAKE_REQUEST_ID = 2_147_000_101
_WORKER_CONTRACT = "m23-get-only-worker-v1"
_BASE_RUNTIME_FILES = (
    "manifest.json",
    "service_worker.js",
    "content.js",
    "e2e_content.js",
    "m23_reload.html",
    "m23_reload.js",
    "m23_wake.html",
    "m23_wake.js",
)
_COMPAT_WRAPPER = "service_worker_m48_compat.js"

_BASELINE_PROFILE: dict[str, str] = {
    "manifest.json": "2fd48d0f44200cf20829120ecfa9bada9ef36981",
    "service_worker.js": "87735008d7a640ed2307786fef066379f690a4f5",
    "content.js": "976ba9e8fd650a93d806345a8c8390156f04a970",
    "e2e_content.js": "2c5a31ff52bede898efbe662131ebafa0e223c55",
    "m23_reload.html": "1c0bdd784fd6fdd69c097f723cd771e19080e689",
    "m23_reload.js": "6b1e24eec91072e70f742d3d368d16744f5fbdb1",
    "m23_wake.html": "196d52d74f734337d4f0ca24e3abf2dd4f302d36",
    "m23_wake.js": "7e87a9f1c9aa26b020d684cc08a483bb31dccb5c",
}
_F0_PROFILE: dict[str, str] = {
    "manifest.json": "648562a0192ac06680b1b5793c559536da1dbf14",
    "service_worker.js": "6a5ee314bf68d3f66a6082a1b01f31b153d78651",
    "content.js": "976ba9e8fd650a93d806345a8c8390156f04a970",
    "e2e_content.js": "2c5a31ff52bede898efbe662131ebafa0e223c55",
    "m23_reload.html": "1c0bdd784fd6fdd69c097f723cd771e19080e689",
    "m23_reload.js": "6b1e24eec91072e70f742d3d368d16744f5fbdb1",
    "m23_wake.html": "196d52d74f734337d4f0ca24e3abf2dd4f302d36",
    "m23_wake.js": "7e87a9f1c9aa26b020d684cc08a483bb31dccb5c",
}
_F0_DIRECT_TAB_PROFILE: dict[str, str] = {
    **_F0_PROFILE,
    "manifest.json": "1de9ead690b61cdbd6392ec9a1c2f2d0be21cd86",
    _COMPAT_WRAPPER: "69d037f9ae4653e7b2606c99efdb4cfb12a62b8c",
}
_APPROVED_PROFILES: dict[str, dict[str, str]] = {
    "BASELINE_EXACT_HEAD": _BASELINE_PROFILE,
    "F0_HARDENED_40CFFEDC": _F0_PROFILE,
    "F0_DIRECT_TAB_B86FFD57": _F0_DIRECT_TAB_PROFILE,
}


class PreflightError(RuntimeError):
    pass


def _read_json_object(path: Path) -> dict[str, object] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def _normalized_source_bytes(path: Path) -> bytes:
    if not path.is_file() or path.is_symlink():
        raise PreflightError(f"SOURCE_FILE_INVALID:{path.name}")
    raw = path.read_bytes()
    if len(raw) > _MAX_SOURCE_BYTES:
        raise PreflightError(f"SOURCE_FILE_INVALID:{path.name}")
    return raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def _normalized_git_blob_sha(path: Path) -> str:
    raw = _normalized_source_bytes(path)
    return hashlib.sha1(f"blob {len(raw)}\0".encode("ascii") + raw).hexdigest()


def _profile_matches(root: Path, expected: Mapping[str, str]) -> bool:
    try:
        return all(_normalized_git_blob_sha(root / name) == sha for name, sha in expected.items())
    except (OSError, PreflightError):
        return False


def _match_source_profile(root: Path) -> str:
    matches = [
        profile_name
        for profile_name, expected in _APPROVED_PROFILES.items()
        if _profile_matches(root, expected)
    ]
    if len(matches) != 1:
        raise PreflightError("SOURCE_UNAPPROVED")
    return matches[0]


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


def _discover_attested_extension(
    user_data_root: Path,
) -> tuple[str, str, str, Path]:
    matches: dict[tuple[str, str], tuple[str, str, str, Path]] = {}
    source_error_seen = False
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
                if not resolved_root.is_dir() or source_root.is_symlink():
                    continue
                manifest = _read_json_object(resolved_root / "manifest.json")
                if (
                    manifest is None
                    or manifest.get("name") != _EXTENSION_NAME
                    or manifest.get("version") != _EXTENSION_VERSION
                ):
                    continue
                try:
                    source_profile = _match_source_profile(resolved_root)
                except PreflightError:
                    source_error_seen = True
                    continue
                key = (profile_dir.name.casefold(), extension_id)
                matches[key] = (
                    extension_id,
                    profile_dir.name,
                    source_profile,
                    resolved_root,
                )
    if not matches:
        if source_error_seen:
            raise PreflightError("SOURCE_UNAPPROVED")
        raise PreflightError("ATTESTED_EXTENSION_NOT_FOUND")
    if len(matches) != 1:
        raise PreflightError("ATTESTED_EXTENSION_AMBIGUOUS")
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
    raise PreflightError("CHROME_NOT_FOUND")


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
        raise PreflightError("CONTROL_PAGE_START_FAILED") from exc


def _response(handler: BaseHTTPRequestHandler, status: int, payload: dict[str, object]) -> None:
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(raw)))
    handler.end_headers()
    handler.wfile.write(raw)


def _read_json_body(handler: BaseHTTPRequestHandler) -> dict[str, object] | None:
    raw_length = handler.headers.get("Content-Length")
    try:
        length = int(raw_length) if raw_length is not None else -1
    except ValueError:
        return None
    if length < 0 or length > _MAX_JSON_BYTES:
        return None
    try:
        payload = json.loads(handler.rfile.read(length).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _print_zero_authority() -> None:
    print("A48_LIFECYCLE_PREFLIGHT_HH_MUTATION_COUNT=0")
    print("A48_LIFECYCLE_PREFLIGHT_MUTATION_AUTHORITY=FALSE")


def main() -> int:
    if os.name != "nt":
        print("A48_LIFECYCLE_PREFLIGHT=STOPPED_SAFE")
        print("A48_LIFECYCLE_PREFLIGHT_ERROR=WINDOWS_REQUIRED")
        _print_zero_authority()
        return 2
    local_raw = os.environ.get("LOCALAPPDATA")
    if not local_raw:
        print("A48_LIFECYCLE_PREFLIGHT=STOPPED_SAFE")
        print("A48_LIFECYCLE_PREFLIGHT_ERROR=LOCALAPPDATA_MISSING")
        _print_zero_authority()
        return 2

    try:
        local_app_data = Path(local_raw).resolve(strict=True)
        user_data_root = local_app_data.joinpath(*_PROFILE_PARTS).resolve(strict=True)
        if not user_data_root.is_dir() or user_data_root.is_symlink():
            raise PreflightError("PROFILE_MISSING")
        extension_id, profile_directory, source_profile, _source_root = (
            _discover_attested_extension(user_data_root)
        )
        chrome = _find_chrome_executable(local_app_data)
    except (OSError, PreflightError) as exc:
        print("A48_LIFECYCLE_PREFLIGHT=STOPPED_SAFE")
        print(f"A48_LIFECYCLE_PREFLIGHT_ERROR={str(exc) or 'DISCOVERY_FAILED'}")
        _print_zero_authority()
        return 2

    state = {
        "command": 0,
        "control": 0,
        "non_control": 0,
        "wake_issued": 0,
        "page_ready": 0,
        "worker_ready": 0,
        "get_only_command": 0,
        "unexpected_post": 0,
    }
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _format: str, *_args: object) -> None:
            return

        def _authorized(self) -> bool:
            return self.headers.get(_CONTRACT_HEADER) == _CONTRACT_VALUE

        def do_GET(self) -> None:  # noqa: N802
            if not self._authorized():
                _response(self, 403, {"error": "forbidden"})
                return
            parsed = urlparse(self.path)
            if parsed.path == "/get-only-command":
                with lock:
                    state["get_only_command"] += 1
                _response(self, 200, {"action": "wait"})
                return
            if parsed.path != "/command":
                _response(self, 404, {"error": "not_found"})
                return
            try:
                pairs = tuple(parse_qsl(parsed.query, keep_blank_values=True, strict_parsing=True))
            except ValueError:
                _response(self, 404, {"error": "not_found"})
                return
            if len(pairs) != 1 or pairs[0][0] != "current_url":
                _response(self, 404, {"error": "not_found"})
                return
            current_url = pairs[0][1]
            with lock:
                state["command"] += 1
                if _is_control_url(current_url):
                    state["control"] += 1
                    if state["wake_issued"] == 0:
                        state["wake_issued"] = 1
                        payload: dict[str, object] = {
                            "action": "navigate",
                            "request_id": _WAKE_REQUEST_ID,
                            "url": f"chrome-extension://{extension_id}/m23_wake.html",
                        }
                    else:
                        payload = {"action": "wait"}
                else:
                    state["non_control"] += 1
                    payload = {"action": "wait"}
            _response(self, 200, payload)

        def do_POST(self) -> None:  # noqa: N802
            if not self._authorized():
                _response(self, 403, {"error": "forbidden"})
                return
            parsed = urlparse(self.path)
            payload = _read_json_body(self)
            if payload is None:
                with lock:
                    state["unexpected_post"] += 1
                _response(self, 400, {"error": "invalid_json"})
                return
            if parsed.path == "/m23-page-ready":
                valid = (
                    payload.get("extension_id") == extension_id
                    and payload.get("version") == _EXTENSION_VERSION
                )
                if valid:
                    with lock:
                        state["page_ready"] += 1
                    _response(self, 200, {"accepted": True})
                else:
                    with lock:
                        state["unexpected_post"] += 1
                    _response(self, 409, {"error": "identity_mismatch"})
                return
            if parsed.path == "/m23-worker-ready":
                valid = (
                    payload.get("extension_id") == extension_id
                    and payload.get("version") == _EXTENSION_VERSION
                    and payload.get("contract") == _WORKER_CONTRACT
                )
                if valid:
                    with lock:
                        state["worker_ready"] += 1
                    _response(self, 200, {"accepted": True})
                else:
                    with lock:
                        state["unexpected_post"] += 1
                    _response(self, 409, {"error": "identity_mismatch"})
                return
            with lock:
                state["unexpected_post"] += 1
            _response(self, 405, {"error": "method_not_allowed"})

    try:
        server = ThreadingHTTPServer((_LOOPBACK_HOST, _LOOPBACK_PORT), Handler)
    except OSError:
        print("A48_LIFECYCLE_PREFLIGHT=STOPPED_SAFE")
        print("A48_LIFECYCLE_PREFLIGHT_ERROR=LOOPBACK_PORT_PREOCCUPIED")
        _print_zero_authority()
        return 2

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        _launch_control_page(
            chrome=chrome,
            user_data_root=user_data_root,
            profile_directory=profile_directory,
        )
        deadline = time.monotonic() + _WAIT_SECONDS
        while time.monotonic() < deadline:
            with lock:
                if state["worker_ready"] > 0 or state["unexpected_post"] > 0:
                    break
            time.sleep(_POLL_SECONDS)
    except PreflightError as exc:
        print("A48_LIFECYCLE_PREFLIGHT=STOPPED_SAFE")
        print(f"A48_LIFECYCLE_PREFLIGHT_ERROR={exc}")
        _print_zero_authority()
        return 2
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)

    with lock:
        snapshot = dict(state)

    print(f"A48_LIFECYCLE_PREFLIGHT_SOURCE_PROFILE={source_profile}")
    print(f"A48_LIFECYCLE_PREFLIGHT_PROFILE={profile_directory}")
    print("A48_LIFECYCLE_PREFLIGHT_LOOPBACK_LISTENING=TRUE")
    print("A48_LIFECYCLE_PREFLIGHT_BOOTSTRAP_NAVIGATION_COUNT=1")
    print(f"A48_LIFECYCLE_PREFLIGHT_COMMAND_POLL_COUNT={snapshot['command']}")
    print(f"A48_LIFECYCLE_PREFLIGHT_CONTROL_URL_POLL_COUNT={snapshot['control']}")
    print(f"A48_LIFECYCLE_PREFLIGHT_NON_CONTROL_URL_POLL_COUNT={snapshot['non_control']}")
    print(f"A48_LIFECYCLE_PREFLIGHT_WAKE_NAVIGATION_COUNT={snapshot['wake_issued']}")
    print(f"A48_LIFECYCLE_PREFLIGHT_PAGE_READY_COUNT={snapshot['page_ready']}")
    print(f"A48_LIFECYCLE_PREFLIGHT_WORKER_READY_COUNT={snapshot['worker_ready']}")
    print(f"A48_LIFECYCLE_PREFLIGHT_GET_ONLY_COMMAND_COUNT={snapshot['get_only_command']}")
    print(f"A48_LIFECYCLE_PREFLIGHT_UNEXPECTED_POST_COUNT={snapshot['unexpected_post']}")
    _print_zero_authority()

    if snapshot["unexpected_post"] > 0:
        print("A48_LIFECYCLE_PREFLIGHT=UNEXPECTED_POST")
        return 7
    if snapshot["control"] <= 0:
        if snapshot["command"] > 0:
            print("A48_LIFECYCLE_PREFLIGHT=NON_CONTROL_URL_ONLY")
            return 3
        print("A48_LIFECYCLE_PREFLIGHT=NO_COMMAND_POLL")
        return 4
    if snapshot["wake_issued"] != 1 or snapshot["page_ready"] != 1:
        print("A48_LIFECYCLE_PREFLIGHT=WAKE_PAGE_NOT_READY")
        return 5
    if snapshot["worker_ready"] != 1:
        print("A48_LIFECYCLE_PREFLIGHT=WORKER_NOT_READY")
        return 6
    print("A48_LIFECYCLE_PREFLIGHT=PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
