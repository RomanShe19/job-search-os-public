from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
import time
from hh_retrieval.runtime_paths import extension_version
from collections.abc import Mapping
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .runtime_paths import default_state_root
from typing import Any
from urllib.parse import urlparse

from .browser_search_transport import _DEFAULT_PROFILE_PARTS, _find_chrome_executable
from .phase2 import MAX_RAW_HTML_BYTES
from .phase15_browser_spike import (
    BrowserCapture,
    BrowserSpikeInputError,
    BrowserSpikeTransportError,
    _validate_browser_url,
)
from .phase15_extension_spike import (
    DEFAULT_CAPTURE_TIMEOUT_SECONDS,
    DEFAULT_LOOPBACK_HOST,
    DEFAULT_LOOPBACK_PORT,
    MAX_CAPTURE_JSON_BYTES,
    _CONTRACT_HEADER,
    _CONTRACT_VALUE,
    _validate_timeout,
)

_GET_ONLY_INVENTORY_PATH = "/applicant/profile/me"
_GET_ONLY_RESUME_PATH = re.compile(r"^/resume/[A-Za-z0-9_-]{8,128}/?$")
_GET_ONLY_COMMAND_WAIT_SECONDS = 15.0
_M23_EXTENSION_NAME = "Job Search OS Phase15 Native Capture"
_M23_EXTENSION_VERSION = extension_version()
_M23_EXTENSION_WAKE_PAGE = "m23_wake.html"
_M23_EXTENSION_RELOAD_PAGE = "m23_reload.html"
_M23_WORKER_CONTRACT = "m23-get-only-worker-v1"
_M23_EXTENSION_ID_RE = re.compile(r"^[a-p]{32}$")
_M23_PAGE_READY_MAX_JSON_BYTES = 4096
_M23_UNPACKED_LOCATION = 4
_M23_EXTENSION_SOURCE_FILES = (
    "manifest.json",
    "service_worker.js",
    "m23_reload.html",
    "m23_reload.js",
    "m23_wake.html",
    "m23_wake.js",
)
_M23_EXTENSION_SOURCE_MAX_BYTES = 2 * 1024 * 1024
_M23_EXTENSION_FAILURE_CODES = frozenset(
    {
        "M23_EXTENSION_HH_FETCH_FAILED",
        "M23_EXTENSION_RESPONSE_TOO_LARGE",
        "M23_EXTENSION_RESPONSE_READ_FAILED",
        "M23_EXTENSION_RESPONSE_ENCODING_INVALID",
        "M23_EXTENSION_CAPTURE_DELIVERY_REJECTED",
        "M23_EXTENSION_COMMAND_INVALID",
    }
)


@dataclass(frozen=True, slots=True)
class _ActiveGetOnlyRequest:
    request_id: int
    desired_url: str
    dispatched: bool


@dataclass(frozen=True, slots=True)
class _InstalledM23Extension:
    extension_id: str
    root: Path
    version: str


def _validate_get_only_target(url: str) -> None:
    _validate_browser_url(url)
    parsed = urlparse(url)
    if (
        parsed.scheme.casefold() != "https"
        or (parsed.hostname or "").casefold() != "hh.ru"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.port not in {None, 443}
        or parsed.query
        or parsed.fragment
        or (
            parsed.path != _GET_ONLY_INVENTORY_PATH
            and _GET_ONLY_RESUME_PATH.fullmatch(parsed.path) is None
        )
    ):
        raise BrowserSpikeInputError("GET-only target is outside accepted HH resume boundary.")


def _read_json_object(path: Path) -> dict[str, object] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def _profile_directories(user_data_root: Path) -> tuple[Path, ...]:
    candidates: list[Path] = []
    for name in ("Default",):
        candidate = user_data_root / name
        if candidate.is_dir() and not candidate.is_symlink():
            candidates.append(candidate)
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


def _current_extension_source_root() -> Path:
    return Path(__file__).resolve().parents[2] / "browser_extension" / "phase15_native"


def _extension_source_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for name in _M23_EXTENSION_SOURCE_FILES:
        path = root / name
        if not path.is_file() or path.is_symlink():
            raise BrowserSpikeTransportError(
                "Dedicated Chrome profile Job Search OS extension source is not current."
            )
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise BrowserSpikeTransportError(
                "Dedicated Chrome profile Job Search OS extension source is not current."
            ) from exc
        if len(raw) > _M23_EXTENSION_SOURCE_MAX_BYTES:
            raise BrowserSpikeTransportError(
                "Dedicated Chrome profile Job Search OS extension source is not current."
            )
        # Git may materialize the same exact-head text as LF or CRLF across the
        # canonical checkout and the detached Windows acceptance worktree.
        # Normalize only line endings; every other byte remains digest-bound.
        normalized = raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        digest.update(name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(len(normalized).to_bytes(8, "big"))
        digest.update(normalized)
    return digest.hexdigest()


def _extension_entry_is_explicitly_disabled(raw_entry: Mapping[str, object]) -> bool:
    state = raw_entry.get("state")
    if state is not None and state != 1:
        return True
    disable_reasons = raw_entry.get("disable_reasons")
    if isinstance(disable_reasons, int):
        return disable_reasons != 0
    if isinstance(disable_reasons, list):
        return bool(disable_reasons)
    return disable_reasons is not None


def _discover_m23_extension(
    user_data_root: Path,
    *,
    expected_source_root: Path | None = None,
) -> _InstalledM23Extension:
    matches: dict[tuple[str, str], _InstalledM23Extension] = {}
    stale_version_seen = False
    disabled_match_seen = False
    source_mismatch_seen = False
    expected_root = (
        expected_source_root.resolve(strict=True)
        if expected_source_root is not None
        else _current_extension_source_root().resolve(strict=True)
    )
    expected_source_digest = _extension_source_digest(expected_root)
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
                    or _M23_EXTENSION_ID_RE.fullmatch(extension_id) is None
                    or not isinstance(raw_entry, Mapping)
                ):
                    continue
                if raw_entry.get("location") != _M23_UNPACKED_LOCATION:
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
                manifest = _read_json_object(resolved_root / "manifest.json")
                if manifest is None or manifest.get("name") != _M23_EXTENSION_NAME:
                    continue
                version = manifest.get("version")
                if not isinstance(version, str):
                    continue
                if version != _M23_EXTENSION_VERSION:
                    stale_version_seen = True
                    continue
                if not (resolved_root / _M23_EXTENSION_WAKE_PAGE).is_file():
                    continue
                if not (resolved_root / "m23_wake.js").is_file():
                    continue
                if _extension_entry_is_explicitly_disabled(raw_entry):
                    disabled_match_seen = True
                    continue
                if _extension_source_digest(resolved_root) != expected_source_digest:
                    source_mismatch_seen = True
                    continue
                item = _InstalledM23Extension(extension_id, resolved_root, version)
                matches[(extension_id, str(resolved_root).casefold())] = item

    if not matches:
        if disabled_match_seen:
            raise BrowserSpikeTransportError(
                "Dedicated Chrome profile Job Search OS extension is explicitly disabled."
            )
        if source_mismatch_seen:
            raise BrowserSpikeTransportError(
                "Dedicated Chrome profile Job Search OS extension source is not current."
            )
        if stale_version_seen:
            raise BrowserSpikeTransportError(
                "Dedicated Chrome profile Job Search OS extension version is not current."
            )
        raise BrowserSpikeTransportError(
            "Dedicated Chrome profile does not contain an enabled Job Search OS extension."
        )
    if len(matches) != 1:
        raise BrowserSpikeTransportError(
            "Dedicated Chrome profile contains multiple enabled Job Search OS extensions."
        )
    return next(iter(matches.values()))


class ExtensionGetOnlyCaptureCoordinator:
    """Coordinate explicit authenticated HH GETs through the existing local extension."""

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._next_request_id = 1
        self._active: _ActiveGetOnlyRequest | None = None
        self._results: dict[int, BrowserCapture] = {}
        self._failures: dict[int, str] = {}
        self._extension_page_ready: tuple[str, str] | None = None
        self._extension_worker_ready: tuple[str, str, str] | None = None

    def begin_capture(self, desired_url: str) -> int:
        _validate_get_only_target(desired_url)
        with self._condition:
            if self._active is not None:
                raise BrowserSpikeTransportError("Browser-native GET-only capture already active.")
            request_id = self._next_request_id
            self._next_request_id += 1
            self._active = _ActiveGetOnlyRequest(request_id, desired_url, False)
            self._condition.notify_all()
            return request_id

    def command(self, *, wait_seconds: float = 0.0) -> dict[str, object]:
        if isinstance(wait_seconds, bool) or not isinstance(wait_seconds, (int, float)):
            raise BrowserSpikeInputError("GET-only command wait must be numeric.")
        wait_seconds = float(wait_seconds)
        if not 0.0 <= wait_seconds <= 30.0:
            raise BrowserSpikeInputError("GET-only command wait is outside allowed range.")

        deadline = time.monotonic() + wait_seconds
        with self._condition:
            while True:
                active = self._active
                if active is not None and not active.dispatched:
                    self._active = _ActiveGetOnlyRequest(active.request_id, active.desired_url, True)
                    return {
                        "action": "fetch_get",
                        "request_id": active.request_id,
                        "url": active.desired_url,
                    }
                if wait_seconds == 0.0:
                    return {"action": "wait"}
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return {"action": "wait"}
                self._condition.wait(timeout=remaining)

    def submit_extension_page_ready(self, *, extension_id: object, version: object) -> None:
        if not isinstance(extension_id, str) or _M23_EXTENSION_ID_RE.fullmatch(extension_id) is None:
            raise BrowserSpikeInputError("M23 extension page id is invalid.")
        if not isinstance(version, str) or not version:
            raise BrowserSpikeInputError("M23 extension page version is invalid.")
        with self._condition:
            self._extension_page_ready = (extension_id, version)
            self._condition.notify_all()

    def wait_extension_page_ready(
        self,
        *,
        expected_extension_id: str,
        timeout_seconds: float,
    ) -> None:
        deadline = time.monotonic() + _validate_timeout(timeout_seconds)
        with self._condition:
            while self._extension_page_ready is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise BrowserSpikeTransportError("M23 extension wake page did not report ready.")
                self._condition.wait(timeout=remaining)
            extension_id, version = self._extension_page_ready
        if extension_id != expected_extension_id:
            raise BrowserSpikeTransportError(
                "M23 extension wake page identity does not match installed extension."
            )
        if version != _M23_EXTENSION_VERSION:
            raise BrowserSpikeTransportError("M23 extension wake page runtime version is not current.")

    def submit_extension_worker_ready(
        self,
        *,
        extension_id: object,
        version: object,
        contract: object,
    ) -> None:
        if not isinstance(extension_id, str) or _M23_EXTENSION_ID_RE.fullmatch(extension_id) is None:
            raise BrowserSpikeInputError("M23 extension worker id is invalid.")
        if not isinstance(version, str) or not version:
            raise BrowserSpikeInputError("M23 extension worker version is invalid.")
        if not isinstance(contract, str) or not contract:
            raise BrowserSpikeInputError("M23 extension worker contract is invalid.")
        with self._condition:
            self._extension_worker_ready = (extension_id, version, contract)
            self._condition.notify_all()

    def wait_extension_worker_ready(
        self,
        *,
        expected_extension_id: str,
        timeout_seconds: float,
    ) -> None:
        deadline = time.monotonic() + _validate_timeout(timeout_seconds)
        with self._condition:
            while self._extension_worker_ready is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise BrowserSpikeTransportError(
                        "M23 extension service worker did not report ready."
                    )
                self._condition.wait(timeout=remaining)
            extension_id, version, contract = self._extension_worker_ready
        if extension_id != expected_extension_id:
            raise BrowserSpikeTransportError(
                "M23 extension service worker identity does not match installed extension."
            )
        if version != _M23_EXTENSION_VERSION:
            raise BrowserSpikeTransportError(
                "M23 extension service worker runtime version is not current."
            )
        if contract != _M23_WORKER_CONTRACT:
            raise BrowserSpikeTransportError(
                "M23 extension service worker contract is not current."
            )

    def submit_capture(
        self,
        *,
        request_id: int,
        status_code: int,
        final_url: str,
        html: str,
    ) -> None:
        if isinstance(request_id, bool) or not isinstance(request_id, int) or request_id < 1:
            raise BrowserSpikeInputError("Browser-native GET-only request id is invalid.")
        if isinstance(status_code, bool) or not isinstance(status_code, int):
            raise BrowserSpikeInputError("Browser-native GET-only status is invalid.")
        if status_code < 100 or status_code > 599:
            raise BrowserSpikeInputError("Browser-native GET-only status is outside valid range.")
        _validate_browser_url(final_url)
        if not isinstance(html, str):
            raise BrowserSpikeInputError("Browser-native GET-only HTML must be text.")
        if len(html.encode("utf-8")) > MAX_RAW_HTML_BYTES:
            raise BrowserSpikeInputError("Browser-native GET-only HTML exceeded parser boundary.")

        capture = BrowserCapture(status_code=status_code, final_url=final_url, html=html)
        with self._condition:
            active = self._active
            if active is None or active.request_id != request_id or not active.dispatched:
                raise BrowserSpikeInputError("GET-only capture does not match active request.")
            # The service worker is bound to one dispatched request id and can fetch only the
            # exact allowlisted target. Preserve a validated HH redirect here so the observation
            # layer can classify login/challenge/host/path/query drift with its stable fail-closed
            # codes instead of collapsing the result into a loopback delivery timeout.
            self._results[request_id] = capture
            self._active = None
            self._condition.notify_all()

    def submit_extension_failure(self, *, request_id: object, error_code: object) -> None:
        if isinstance(request_id, bool) or not isinstance(request_id, int) or request_id < 1:
            raise BrowserSpikeInputError("Browser-native GET-only failure request id is invalid.")
        if not isinstance(error_code, str) or error_code not in _M23_EXTENSION_FAILURE_CODES:
            raise BrowserSpikeInputError("Browser-native GET-only failure code is invalid.")
        with self._condition:
            active = self._active
            if active is None or active.request_id != request_id or not active.dispatched:
                raise BrowserSpikeInputError("GET-only failure does not match active request.")
            self._failures[request_id] = error_code
            self._active = None
            self._condition.notify_all()

    def wait_capture(self, request_id: int, timeout_seconds: float) -> BrowserCapture:
        deadline = time.monotonic() + _validate_timeout(timeout_seconds)
        with self._condition:
            while request_id not in self._results:
                if request_id in self._failures:
                    error_code = self._failures.pop(request_id)
                    raise BrowserSpikeTransportError(
                        f"Browser-native GET-only extension reported {error_code}."
                    )
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    active = self._active
                    if active is not None and active.request_id == request_id:
                        self._active = None
                        if not active.dispatched:
                            raise BrowserSpikeTransportError(
                                "Browser-native GET-only extension did not poll the loopback controller."
                            )
                        raise BrowserSpikeTransportError(
                            "Browser-native GET-only capture timed out after extension dispatch."
                        )
                    raise BrowserSpikeTransportError(
                        "Browser-native GET-only capture result timed out."
                    )
                self._condition.wait(timeout=remaining)
            return self._results.pop(request_id)


def _handler_factory(
    coordinator: ExtensionGetOnlyCaptureCoordinator,
    port: int,
) -> type[BaseHTTPRequestHandler]:
    expected_host = f"127.0.0.1:{port}"

    class Handler(BaseHTTPRequestHandler):
        server_version = "JobSearchOSHHGetOnly/1"
        sys_version = ""

        def log_message(self, _format: str, *_args: object) -> None:
            return

        def _host_matches(self) -> bool:
            return self.headers.get("Host") == expected_host

        def _authorized(self) -> bool:
            return self._host_matches() and self.headers.get(_CONTRACT_HEADER) == _CONTRACT_VALUE

        def _json_response(self, status: int, payload: dict[str, object]) -> None:
            raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _read_json_body(self, *, max_bytes: int) -> dict[str, object] | None:
            length_text = self.headers.get("Content-Length")
            try:
                length = int(length_text) if length_text is not None else -1
            except ValueError:
                return None
            if length < 0 or length > max_bytes:
                return None
            raw = self.rfile.read(length)
            try:
                payload: Any = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return None
            return payload if isinstance(payload, dict) else None

        def do_GET(self) -> None:  # noqa: N802
            if not self._authorized():
                self._json_response(403, {"error": "forbidden"})
                return
            parsed = urlparse(self.path)
            if parsed.path != "/get-only-command" or parsed.query:
                self._json_response(404, {"error": "not_found"})
                return
            self._json_response(
                200,
                coordinator.command(wait_seconds=_GET_ONLY_COMMAND_WAIT_SECONDS),
            )

        def do_POST(self) -> None:  # noqa: N802
            if not self._authorized():
                self._json_response(403, {"error": "forbidden"})
                return
            parsed = urlparse(self.path)
            if parsed.query:
                self._json_response(404, {"error": "not_found"})
                return
            if parsed.path == "/m23-page-ready":
                payload = self._read_json_body(max_bytes=_M23_PAGE_READY_MAX_JSON_BYTES)
                if payload is None:
                    self._json_response(400, {"error": "invalid_json"})
                    return
                try:
                    coordinator.submit_extension_page_ready(
                        extension_id=payload.get("extension_id"),
                        version=payload.get("version"),
                    )
                except BrowserSpikeInputError:
                    self._json_response(409, {"error": "page_ready_rejected"})
                    return
                self._json_response(200, {"action": "accepted"})
                return
            if parsed.path == "/m23-error":
                payload = self._read_json_body(max_bytes=_M23_PAGE_READY_MAX_JSON_BYTES)
                if payload is None:
                    self._json_response(400, {"error": "invalid_json"})
                    return
                try:
                    coordinator.submit_extension_failure(
                        request_id=payload.get("request_id"),
                        error_code=payload.get("error_code"),
                    )
                except BrowserSpikeInputError:
                    self._json_response(409, {"error": "failure_rejected"})
                    return
                self._json_response(200, {"action": "accepted"})
                return
            if parsed.path == "/m23-worker-ready":
                payload = self._read_json_body(max_bytes=_M23_PAGE_READY_MAX_JSON_BYTES)
                if payload is None:
                    self._json_response(400, {"error": "invalid_json"})
                    return
                try:
                    coordinator.submit_extension_worker_ready(
                        extension_id=payload.get("extension_id"),
                        version=payload.get("version"),
                        contract=payload.get("contract"),
                    )
                except BrowserSpikeInputError:
                    self._json_response(409, {"error": "worker_ready_rejected"})
                    return
                self._json_response(200, {"action": "accepted"})
                return
            if parsed.path != "/capture":
                self._json_response(404, {"error": "not_found"})
                return
            payload = self._read_json_body(max_bytes=MAX_CAPTURE_JSON_BYTES)
            if payload is None:
                self._json_response(400, {"error": "invalid_json"})
                return
            try:
                coordinator.submit_capture(
                    request_id=payload.get("request_id"),
                    status_code=payload.get("status_code"),
                    final_url=payload.get("final_url"),
                    html=payload.get("html"),
                )
            except (BrowserSpikeInputError, BrowserSpikeTransportError):
                self._json_response(409, {"error": "capture_rejected"})
                return
            self._json_response(200, {"action": "accepted"})

    return Handler


class BrowserNativeExtensionGetOnlyFetcher:
    """Explicit GET-only authenticated HH capture via the existing MV3 loopback extension."""

    def __init__(
        self,
        *,
        host: str = DEFAULT_LOOPBACK_HOST,
        port: int = DEFAULT_LOOPBACK_PORT,
        timeout_seconds: float = DEFAULT_CAPTURE_TIMEOUT_SECONDS,
    ) -> None:
        if host != DEFAULT_LOOPBACK_HOST:
            raise BrowserSpikeInputError("GET-only loopback host must be 127.0.0.1.")
        if isinstance(port, bool) or not isinstance(port, int) or not 1024 <= port <= 65535:
            raise BrowserSpikeInputError("GET-only loopback port is outside allowed range.")
        self._timeout = _validate_timeout(timeout_seconds)
        self._coordinator = ExtensionGetOnlyCaptureCoordinator()
        handler = _handler_factory(self._coordinator, port)
        try:
            self._server = ThreadingHTTPServer((host, port), handler)
        except OSError as exc:
            raise BrowserSpikeTransportError("GET-only loopback port is unavailable.") from exc
        self._server.daemon_threads = True
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="hh-browser-native-get-only-loopback",
            daemon=True,
        )
        self._started = False

    def __enter__(self) -> BrowserNativeExtensionGetOnlyFetcher:
        self._thread.start()
        self._started = True
        return self

    def __exit__(self, _exc_type: object, _exc: object, _tb: object) -> None:
        if self._started:
            self._server.shutdown()
            self._server.server_close()
            self._thread.join(timeout=5.0)
            self._started = False

    def wait_extension_ready(self, *, extension_id: str, timeout_seconds: float = 10.0) -> None:
        if not self._started:
            raise BrowserSpikeTransportError("GET-only loopback controller is not running.")
        self._coordinator.wait_extension_page_ready(
            expected_extension_id=extension_id,
            timeout_seconds=timeout_seconds,
        )

    def capture(self, url: str) -> BrowserCapture:
        if not self._started:
            raise BrowserSpikeTransportError("GET-only loopback controller is not running.")
        request_id = self._coordinator.begin_capture(url)
        return self._coordinator.wait_capture(request_id, self._timeout)

    def wait_extension_worker_ready(
        self,
        *,
        extension_id: str,
        timeout_seconds: float = 10.0,
    ) -> None:
        if not self._started:
            raise BrowserSpikeTransportError("GET-only loopback controller is not running.")
        self._coordinator.wait_extension_worker_ready(
            expected_extension_id=extension_id,
            timeout_seconds=timeout_seconds,
        )


def _hidden_chrome_process_kwargs() -> dict[str, object]:
    kwargs: dict[str, object] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if os.name == "nt":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 0
        kwargs["startupinfo"] = startupinfo
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return kwargs


def _restart_dedicated_chrome_headless(
    chrome: Path,
    profile_root: Path,
    wake_url: str,
) -> None:
    """Restart only the dedicated JobSearchOS Chromium profile in background mode."""

    if os.name != "nt":
        raise BrowserSpikeTransportError("Background Chromium runtime requires Windows.")
    env = os.environ.copy()
    env["JSOS_CHROME_PROFILE"] = str(profile_root)
    stop_script = (
        "$p=$env:JSOS_CHROME_PROFILE;"
        "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
        "Where-Object { $_.CommandLine -and $_.CommandLine.Contains($p) } | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue };"
        "Start-Sleep -Milliseconds 600"
    )
    stopped = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", stop_script],
        check=False,
        env=env,
        **_hidden_chrome_process_kwargs(),
    )
    if stopped.returncode != 0:
        raise BrowserSpikeTransportError(
            "Could not stop the previous dedicated Chromium background runtime."
        )

    subprocess.Popen(
        [
            str(chrome),
            f"--user-data-dir={profile_root}",
            *(["--start-minimized"] if os.environ.get("JSOS_CHROME_NATIVE_WINDOW") == "1" else ["--headless=new"]),
            "--disable-background-timer-throttling",
            "--disable-backgrounding-occluded-windows",
            "--disable-renderer-backgrounding",
            "--no-first-run",
            "--no-default-browser-check",
            wake_url,
        ],
        shell=False,
        **_hidden_chrome_process_kwargs(),
    )


def launch_dedicated_chrome_get_only(*, port: int = DEFAULT_LOOPBACK_PORT) -> str:
    """Start the dedicated profile on the installed extension's own M23 wake page."""

    if os.name != "nt":
        raise BrowserSpikeTransportError("Browser-native HH GET-only capture requires Windows.")
    if isinstance(port, bool) or not isinstance(port, int) or not 1024 <= port <= 65535:
        raise BrowserSpikeInputError("GET-only loopback port is outside allowed range.")
    local_app_data = str(default_state_root().parent)
    local_root = Path(local_app_data).resolve(strict=True)
    chrome = _find_chrome_executable(str(local_root))
    profile = default_state_root().joinpath(*_DEFAULT_PROFILE_PARTS[1:])
    profile.mkdir(parents=True, exist_ok=True)
    if profile.is_symlink():
        raise BrowserSpikeTransportError("Dedicated Chrome profile must not be symbolic link.")
    profile_root = profile.resolve(strict=True)
    installed = _discover_m23_extension(profile_root)
    wake_url = f"chrome-extension://{installed.extension_id}/{_M23_EXTENSION_WAKE_PAGE}"
    try:
        _restart_dedicated_chrome_headless(chrome, profile_root, wake_url)
    except OSError as exc:
        raise BrowserSpikeTransportError(
            "Could not start dedicated background Chromium profile."
        ) from exc
    return installed.extension_id


__all__ = [
    "BrowserNativeExtensionGetOnlyFetcher",
    "ExtensionGetOnlyCaptureCoordinator",
    "launch_dedicated_chrome_get_only",
]
