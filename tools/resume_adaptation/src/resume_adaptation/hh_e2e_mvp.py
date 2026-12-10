from __future__ import annotations

import hashlib
import json
import os
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from hh_retrieval.browser_extension_get_only import (
    _discover_m23_extension,
    _restart_dedicated_chrome_headless,
    launch_dedicated_chrome_get_only,
)
from hh_retrieval.browser_search_transport import _DEFAULT_PROFILE_PARTS, _find_chrome_executable
from hh_retrieval.phase15_browser_spike import (
    BrowserCapture,
    BrowserSpikeInputError,
    BrowserSpikeTransportError,
)
from hh_retrieval.phase15_extension_spike import (
    DEFAULT_CAPTURE_TIMEOUT_SECONDS,
    DEFAULT_LOOPBACK_HOST,
    DEFAULT_LOOPBACK_PORT,
    _CONTRACT_HEADER,
    _CONTRACT_VALUE,
    _validate_timeout,
)

from hh_retrieval.runtime_paths import extension_version

from .runtime_paths import default_state_root
from .current_editor_native_identity_probe import (
    _normalized_control_value,
    _parse_editor_controls,
)
from .editor_get_only_transport import (
    BrowserNativeEditorGetOnlyFetcher,
    canonical_editor_target,
)
from .hashing import stable_hash
from .hh_curl_inventory_probe import _discover_resume_ids

E2E_MVP_CONTRACT_REF = "hh-resume-e2e-mvp-live-write-v1"
E2E_AUTHORIZATION_REF = (
    "research/process/RESUME_ADAPTATION_RUNTIME_E2E_MVP_LIVE_WRITE_AUTHORIZATION_2026-09-16.md"
)
TARGET_RESUME_ID_SHA256 = "c87b2ad980e520e36e9d4eca3b3aa67bb5c513428b25fecf707bd9f935253c34"
TARGET_RESUME_TITLE = "Менеджер по работе с клиентами"
E2E_EXTENSION_VERSION = extension_version()
E2E_PAGE_CONTRACT = "resume-e2e-write-page-v1"
E2E_EXTENSION_PAGE = "e2e_wake.html"
E2E_SOURCE_FILES = ("manifest.json", "e2e_wake.html", "e2e_wake.js", "e2e_content.js")
E2E_MAX_BODY_BYTES = 64 * 1024
E2E_COMMAND_WAIT_SECONDS = 15.0
INVENTORY_URL = "https://hh.ru/applicant/profile/me"
LOGIN_MARKERS = ('"/account/login"', "hh.ru/account/login")
CHALLENGE_MARKERS = (
    "captcha_key",
    "captchasid",
    "подтвердите, что вы не робот",
    "проверка не пройдена",
)
SURFACE_SUFFIX = {
    "position": "position",
    "about": "about",
    "keySkills": "keySkills",
}


class HHE2EMVPError(RuntimeError):
    """The designated-resume E2E operation stopped safely."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class E2EWriteResult:
    request_id: int
    surface: str
    state: str


@dataclass(frozen=True, slots=True)
class _ActiveWrite:
    request_id: int
    url: str
    surface: str
    mode: str
    value: str
    dispatched: bool


class E2EWriteCoordinator:
    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._next_request_id = 1
        self._active: _ActiveWrite | None = None
        self._results: dict[int, E2EWriteResult] = {}
        self._page_ready: tuple[str, str] | None = None
        self._worker_ready: tuple[str, str, str] | None = None

    def begin_write(self, *, url: str, surface: str, mode: str, value: str) -> int:
        _validate_write_target(url, surface=surface, mode=mode, value=value)
        with self._condition:
            if self._active is not None:
                raise HHE2EMVPError("E2E_WRITE_ALREADY_ACTIVE")
            request_id = self._next_request_id
            self._next_request_id += 1
            self._active = _ActiveWrite(request_id, url, surface, mode, value, False)
            self._condition.notify_all()
            return request_id

    def command(self, *, wait_seconds: float = 0.0) -> dict[str, object]:
        deadline = time.monotonic() + wait_seconds
        with self._condition:
            while True:
                active = self._active
                if active is not None and not active.dispatched:
                    self._active = _ActiveWrite(
                        active.request_id,
                        active.url,
                        active.surface,
                        active.mode,
                        active.value,
                        True,
                    )
                    return {
                        "action": "write_editor",
                        "request_id": active.request_id,
                        "url": active.url,
                        "surface": active.surface,
                        "mode": active.mode,
                        "value": active.value,
                    }
                if wait_seconds <= 0:
                    return {"action": "wait"}
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return {"action": "wait"}
                self._condition.wait(timeout=remaining)

    def submit_page_ready(self, *, extension_id: object, version: object) -> None:
        if not isinstance(extension_id, str) or not extension_id:
            raise HHE2EMVPError("E2E_EXTENSION_ID_INVALID")
        if version != E2E_EXTENSION_VERSION:
            raise HHE2EMVPError("E2E_EXTENSION_VERSION_INVALID")
        with self._condition:
            self._page_ready = (extension_id, str(version))
            self._condition.notify_all()

    def submit_worker_ready(
        self,
        *,
        extension_id: object,
        version: object,
        contract: object,
    ) -> None:
        if not isinstance(extension_id, str) or not extension_id:
            raise HHE2EMVPError("E2E_EXTENSION_ID_INVALID")
        if version != E2E_EXTENSION_VERSION or contract != E2E_PAGE_CONTRACT:
            raise HHE2EMVPError("E2E_EXTENSION_CONTRACT_INVALID")
        with self._condition:
            self._worker_ready = (extension_id, str(version), str(contract))
            self._condition.notify_all()

    def wait_ready(self, *, extension_id: str, timeout_seconds: float = 15.0) -> None:
        deadline = time.monotonic() + timeout_seconds
        with self._condition:
            while self._page_ready is None or self._worker_ready is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise HHE2EMVPError("E2E_EXTENSION_READY_TIMEOUT")
                self._condition.wait(timeout=remaining)
            page_id, page_version = self._page_ready
            worker_id, worker_version, worker_contract = self._worker_ready
        if page_id != extension_id or worker_id != extension_id:
            raise HHE2EMVPError("E2E_EXTENSION_IDENTITY_MISMATCH")
        if page_version != E2E_EXTENSION_VERSION or worker_version != E2E_EXTENSION_VERSION:
            raise HHE2EMVPError("E2E_EXTENSION_VERSION_MISMATCH")
        if worker_contract != E2E_PAGE_CONTRACT:
            raise HHE2EMVPError("E2E_EXTENSION_CONTRACT_MISMATCH")

    def submit_result(self, *, request_id: object, state: object, surface: object) -> None:
        if not isinstance(request_id, int) or request_id < 1:
            raise HHE2EMVPError("E2E_RESULT_REQUEST_ID_INVALID")
        if state not in {"ISSUED", "FAILED"}:
            raise HHE2EMVPError("E2E_RESULT_STATE_INVALID")
        if not isinstance(surface, str):
            surface = ""
        with self._condition:
            active = self._active
            if active is None or active.request_id != request_id or not active.dispatched:
                raise HHE2EMVPError("E2E_RESULT_NOT_ACTIVE")
            effective_surface = active.surface if not surface else surface
            if effective_surface != active.surface:
                raise HHE2EMVPError("E2E_RESULT_SURFACE_MISMATCH")
            self._results[request_id] = E2EWriteResult(
                request_id=request_id,
                surface=active.surface,
                state=str(state),
            )
            self._active = None
            self._condition.notify_all()

    def wait_result(self, request_id: int, timeout_seconds: float) -> E2EWriteResult:
        deadline = time.monotonic() + timeout_seconds
        with self._condition:
            while request_id not in self._results:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    if self._active is not None and self._active.request_id == request_id:
                        self._active = None
                    raise HHE2EMVPError("E2E_WRITE_RESULT_TIMEOUT")
                self._condition.wait(timeout=remaining)
            return self._results.pop(request_id)


def _handler_factory(
    coordinator: E2EWriteCoordinator,
    port: int,
) -> type[BaseHTTPRequestHandler]:
    expected_host = f"127.0.0.1:{port}"

    class Handler(BaseHTTPRequestHandler):
        server_version = "JobSearchOSE2E/1"
        sys_version = ""

        def log_message(self, _format: str, *_args: object) -> None:
            return

        def _authorized(self) -> bool:
            return (
                self.headers.get("Host") == expected_host
                and self.headers.get(_CONTRACT_HEADER) == _CONTRACT_VALUE
            )

        def _json_response(self, status: int, payload: dict[str, object]) -> None:
            raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _payload(self) -> dict[str, object]:
            length_text = self.headers.get("Content-Length")
            try:
                length = int(length_text) if length_text is not None else -1
            except ValueError as exc:
                raise HHE2EMVPError("E2E_LOOPBACK_LENGTH_INVALID") from exc
            if length < 0 or length > E2E_MAX_BODY_BYTES:
                raise HHE2EMVPError("E2E_LOOPBACK_BODY_TOO_LARGE")
            try:
                payload: Any = json.loads(self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise HHE2EMVPError("E2E_LOOPBACK_JSON_INVALID") from exc
            if not isinstance(payload, dict):
                raise HHE2EMVPError("E2E_LOOPBACK_JSON_INVALID")
            return payload

        def do_GET(self) -> None:  # noqa: N802
            if not self._authorized():
                self._json_response(403, {"error": "forbidden"})
                return
            parsed = urlparse(self.path)
            if parsed.path != "/e2e-command" or parsed.query:
                self._json_response(404, {"error": "not_found"})
                return
            self._json_response(
                200,
                coordinator.command(wait_seconds=E2E_COMMAND_WAIT_SECONDS),
            )

        def do_POST(self) -> None:  # noqa: N802
            if not self._authorized():
                self._json_response(403, {"error": "forbidden"})
                return
            parsed = urlparse(self.path)
            if parsed.query:
                self._json_response(404, {"error": "not_found"})
                return
            try:
                payload = self._payload()
                if parsed.path == "/e2e-page-ready":
                    coordinator.submit_page_ready(
                        extension_id=payload.get("extension_id"),
                        version=payload.get("version"),
                    )
                elif parsed.path == "/e2e-worker-ready":
                    coordinator.submit_worker_ready(
                        extension_id=payload.get("extension_id"),
                        version=payload.get("version"),
                        contract=payload.get("contract"),
                    )
                elif parsed.path == "/e2e-result":
                    coordinator.submit_result(
                        request_id=payload.get("request_id"),
                        state=payload.get("state"),
                        surface=payload.get("surface"),
                    )
                else:
                    self._json_response(404, {"error": "not_found"})
                    return
            except HHE2EMVPError:
                self._json_response(409, {"error": "rejected"})
                return
            self._json_response(200, {"action": "accepted"})

    return Handler


class BrowserNativeE2EWriter:
    def __init__(
        self,
        *,
        host: str = DEFAULT_LOOPBACK_HOST,
        port: int = DEFAULT_LOOPBACK_PORT,
        timeout_seconds: float = DEFAULT_CAPTURE_TIMEOUT_SECONDS,
    ) -> None:
        if host != DEFAULT_LOOPBACK_HOST:
            raise BrowserSpikeInputError("E2E loopback host must be 127.0.0.1.")
        if isinstance(port, bool) or not isinstance(port, int) or not 1024 <= port <= 65535:
            raise BrowserSpikeInputError("E2E loopback port is outside allowed range.")
        self._timeout = _validate_timeout(timeout_seconds)
        self._coordinator = E2EWriteCoordinator()
        handler = _handler_factory(self._coordinator, port)
        try:
            self._server = ThreadingHTTPServer((host, port), handler)
        except OSError as exc:
            raise BrowserSpikeTransportError("E2E loopback port is unavailable.") from exc
        self._server.daemon_threads = True
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="hh-resume-e2e-loopback",
            daemon=True,
        )
        self._started = False

    def __enter__(self) -> BrowserNativeE2EWriter:
        self._thread.start()
        self._started = True
        return self

    def __exit__(self, _exc_type: object, _exc: object, _tb: object) -> None:
        if self._started:
            self._server.shutdown()
            self._server.server_close()
            self._thread.join(timeout=5.0)
            self._started = False

    @property
    def coordinator(self) -> E2EWriteCoordinator:
        return self._coordinator

    def write(self, *, url: str, surface: str, mode: str, value: str) -> E2EWriteResult:
        if not self._started:
            raise HHE2EMVPError("E2E_CONTROLLER_NOT_RUNNING")
        request_id = self._coordinator.begin_write(
            url=url,
            surface=surface,
            mode=mode,
            value=value,
        )
        result = self._coordinator.wait_result(request_id, self._timeout)
        if result.state != "ISSUED":
            raise HHE2EMVPError(f"E2E_WRITE_FAILED:{surface}")
        return result


def _extension_source_root() -> Path:
    return Path(__file__).resolve().parents[4] / "tools" / "hh_retrieval" / "browser_extension" / "phase15_native"


def _e2e_source_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for name in E2E_SOURCE_FILES:
        path = root / name
        if not path.is_file() or path.is_symlink():
            raise HHE2EMVPError("E2E_EXTENSION_SOURCE_MISSING")
        raw = path.read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        digest.update(name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(len(raw).to_bytes(8, "big"))
        digest.update(raw)
    return digest.hexdigest()


def launch_dedicated_chrome_e2e(*, port: int = DEFAULT_LOOPBACK_PORT) -> str:
    if os.name != "nt":
        raise HHE2EMVPError("E2E_WINDOWS_REQUIRED")
    state_root = default_state_root()
    chrome = _find_chrome_executable(str(state_root.parent))
    profile = state_root.joinpath(*_DEFAULT_PROFILE_PARTS[1:])
    profile.mkdir(parents=True, exist_ok=True)
    if profile.is_symlink():
        raise HHE2EMVPError("E2E_PROFILE_SYMLINK_REJECTED")
    profile_root = profile.resolve(strict=True)
    expected_root = _extension_source_root().resolve(strict=True)
    installed = _discover_m23_extension(profile_root, expected_source_root=expected_root)
    if _e2e_source_digest(installed.root) != _e2e_source_digest(expected_root):
        raise HHE2EMVPError("E2E_EXTENSION_SOURCE_NOT_CURRENT")
    wake_url = f"chrome-extension://{installed.extension_id}/{E2E_EXTENSION_PAGE}"
    try:
        _restart_dedicated_chrome_headless(chrome, profile_root, wake_url)
    except OSError as exc:
        raise HHE2EMVPError("E2E_CHROME_LAUNCH_FAILED") from exc
    return installed.extension_id


def _validate_write_target(url: str, *, surface: str, mode: str, value: str) -> None:
    parsed = urlparse(url)
    if surface not in SURFACE_SUFFIX or SURFACE_SUFFIX[surface] != surface:
        raise HHE2EMVPError("E2E_SURFACE_INVALID")
    expected_suffix = SURFACE_SUFFIX[surface]
    parts = parsed.path.rstrip("/").split("/")
    if (
        parsed.scheme != "https"
        or parsed.hostname != "hh.ru"
        or parsed.port not in {None, 443}
        or parsed.query
        or parsed.fragment
        or len(parts) != 5
        or parts[1:3] != ["resume", "edit"]
        or parts[4] != expected_suffix
    ):
        raise HHE2EMVPError("E2E_WRITE_TARGET_INVALID")
    if hashlib.sha256(parts[3].encode("utf-8")).hexdigest() != TARGET_RESUME_ID_SHA256:
        raise HHE2EMVPError("E2E_TARGET_RESUME_MISMATCH")
    if mode != ("append_skill" if surface == "keySkills" else "replace"):
        raise HHE2EMVPError("E2E_WRITE_MODE_INVALID")
    if not value or len(value) > 10000:
        raise HHE2EMVPError("E2E_WRITE_VALUE_INVALID")


def _require_capture(capture: BrowserCapture, *, expected_url: str) -> str:
    if capture.status_code != 200:
        if capture.status_code == 401:
            raise HHE2EMVPError("E2E_SESSION_INVALID")
        if capture.status_code == 403:
            raise HHE2EMVPError("E2E_HTTP_403_CHALLENGE")
        if capture.status_code == 429:
            raise HHE2EMVPError("E2E_RATE_LIMITED")
        raise HHE2EMVPError(f"E2E_HTTP_STATUS_{capture.status_code}")
    try:
        expected = canonical_editor_target(expected_url)
        actual = canonical_editor_target(capture.final_url)
    except Exception as exc:
        raise HHE2EMVPError("E2E_RESPONSE_TARGET_INVALID") from exc
    if expected != actual:
        raise HHE2EMVPError("E2E_RESPONSE_TARGET_MISMATCH")
    lowered = capture.html.casefold()
    if any(marker in lowered for marker in LOGIN_MARKERS):
        raise HHE2EMVPError("E2E_SESSION_NOT_READY")
    if any(marker in lowered for marker in CHALLENGE_MARKERS):
        raise HHE2EMVPError("E2E_BODY_CHALLENGE_DETECTED")
    return capture.html


def _target_resume_id(inventory_html: str) -> str:
    resume_ids = _discover_resume_ids(inventory_html, expected_host="hh.ru")
    matches = [
        resume_id
        for resume_id in resume_ids
        if hashlib.sha256(resume_id.encode("utf-8")).hexdigest() == TARGET_RESUME_ID_SHA256
    ]
    if len(matches) != 1:
        raise HHE2EMVPError("E2E_DESIGNATED_RESUME_NOT_UNIQUE")
    return matches[0]


def _control_score(name: str | None, data_qa: str | None, *, surface: str, tag: str) -> int:
    identity = " ".join(item for item in (name, data_qa) if isinstance(item, str)).casefold()
    tokens = {
        "position": ("position", "title"),
        "about": ("about", "summary", "description"),
        "keySkills": ("keyskill", "key-skill", "skill"),
    }[surface]
    score = sum(4 for token in tokens if token in identity)
    if surface == "about" and tag == "textarea":
        score += 3
    if data_qa:
        score += 1
    return score


def _editor_primary_value(html: str, *, surface: str) -> str:
    controls = []
    for control in _parse_editor_controls(html):
        if control.tag not in {"input", "textarea"}:
            continue
        if control.input_type in {"hidden", "checkbox", "radio", "submit", "button"}:
            continue
        value = _normalized_control_value(control)
        if value is None:
            continue
        controls.append((control, value, _control_score(control.name, control.data_qa, surface=surface, tag=control.tag)))
    if not controls:
        raise HHE2EMVPError(f"E2E_PREFLIGHT_CONTROL_NOT_FOUND:{surface}")
    best_score = max(item[2] for item in controls)
    best = [item for item in controls if item[2] == best_score]
    if best_score <= 0:
        if surface == "about":
            textareas = [item for item in controls if item[0].tag == "textarea"]
            if len(textareas) == 1:
                return textareas[0][1]
        if len(controls) == 1:
            return controls[0][1]
        raise HHE2EMVPError(f"E2E_PREFLIGHT_CONTROL_IDENTITY_UNPROVEN:{surface}")
    if len(best) != 1:
        raise HHE2EMVPError(f"E2E_PREFLIGHT_CONTROL_AMBIGUOUS:{surface}")
    return best[0][1]


def _key_skill_marker_present(html: str, marker: str) -> bool:
    if marker in html:
        return True
    return any(_normalized_control_value(control) == marker for control in _parse_editor_controls(html))


def _capture_editor(
    fetcher: BrowserNativeEditorGetOnlyFetcher,
    *,
    url: str,
) -> str:
    return _require_capture(fetcher.capture(url), expected_url=url)


def run_designated_resume_e2e_mvp() -> tuple[dict[str, object], dict[str, object]]:
    operation_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(3)
    position_after = TARGET_RESUME_TITLE + " · JSOS E2E TEST"
    about_after = (
        f"JSOS E2E TEST {operation_id}. Техническая проверка записи и read-back; "
        "профессиональные факты не утверждаются."
    )
    key_skill_marker = f"JSOS E2E TEST {operation_id}"
    hh_get_count = 0
    hh_mutation_count = 0
    write_results: list[dict[str, object]] = []

    with BrowserNativeEditorGetOnlyFetcher() as fetcher:
        extension_id = launch_dedicated_chrome_get_only()
        fetcher.wait_extension_ready(extension_id=extension_id)
        fetcher.wait_extension_worker_ready(extension_id=extension_id)
        inventory = fetcher.capture(INVENTORY_URL)
        hh_get_count += 1
        inventory_html = _require_capture(inventory, expected_url=INVENTORY_URL)
        resume_id = _target_resume_id(inventory_html)
        editor_urls = {
            surface: f"https://hh.ru/resume/edit/{resume_id}/{suffix}"
            for surface, suffix in SURFACE_SUFFIX.items()
        }
        preflight_html = {}
        for surface, url in editor_urls.items():
            preflight_html[surface] = _capture_editor(fetcher, url=url)
            hh_get_count += 1

    position_before = _editor_primary_value(preflight_html["position"], surface="position")
    about_before = _editor_primary_value(preflight_html["about"], surface="about")
    private = {
        "schema_version": 1,
        "operation_id": operation_id,
        "target_resume_id_sha256": TARGET_RESUME_ID_SHA256,
        "prewrite_diff": {
            "position": {"before": position_before, "after": position_after},
            "about": {"before": about_before, "after": about_after},
            "keySkills": {"before": "PRESERVE_CURRENT_AND_APPEND", "after_append": key_skill_marker},
        },
    }

    with BrowserNativeE2EWriter() as writer:
        extension_id = launch_dedicated_chrome_e2e()
        writer.coordinator.wait_ready(extension_id=extension_id)
        operations = (
            ("position", "replace", position_after),
            ("about", "replace", about_after),
            ("keySkills", "append_skill", key_skill_marker),
        )
        for surface, mode, value in operations:
            result = writer.write(
                url=editor_urls[surface],
                surface=surface,
                mode=mode,
                value=value,
            )
            hh_mutation_count += 1
            write_results.append({"surface": surface, "state": result.state})

    with BrowserNativeEditorGetOnlyFetcher() as fetcher:
        extension_id = launch_dedicated_chrome_get_only()
        fetcher.wait_extension_ready(extension_id=extension_id)
        fetcher.wait_extension_worker_ready(extension_id=extension_id)
        readback_html = {}
        for surface, url in editor_urls.items():
            readback_html[surface] = _capture_editor(fetcher, url=url)
            hh_get_count += 1

    position_ok = _editor_primary_value(readback_html["position"], surface="position") == position_after
    about_ok = _editor_primary_value(readback_html["about"], surface="about") == about_after
    key_skills_ok = _key_skill_marker_present(readback_html["keySkills"], key_skill_marker)
    if not position_ok:
        raise HHE2EMVPError("E2E_READBACK_MISMATCH:position")
    if not about_ok:
        raise HHE2EMVPError("E2E_READBACK_MISMATCH:about")
    if not key_skills_ok:
        raise HHE2EMVPError("E2E_READBACK_MISMATCH:keySkills")

    report = {
        "schema_version": 1,
        "source_contract_ref": E2E_MVP_CONTRACT_REF,
        "authorization_ref": E2E_AUTHORIZATION_REF,
        "state": "PASS",
        "operation_id": operation_id,
        "target_resume_id_sha256": TARGET_RESUME_ID_SHA256,
        "target_resume_title": TARGET_RESUME_TITLE,
        "writable_surfaces": ["position", "about", "keySkills"],
        "prewrite_diff_sha256": "sha256:" + stable_hash(private["prewrite_diff"]),
        "hh_get_count": hh_get_count,
        "hh_mutation_count": hh_mutation_count,
        "pipeline_write_count": 0,
        "application_write_count": 0,
        "master_resume_write_count": 0,
        "write_results": write_results,
        "readback": {
            "position": position_ok,
            "about": about_ok,
            "keySkills": key_skills_ok,
        },
        "application_submission_possible": False,
    }
    return report, private


def stopped_safe_report(code: str, *, hh_mutation_count: int = 0) -> dict[str, object]:
    return {
        "schema_version": 1,
        "source_contract_ref": E2E_MVP_CONTRACT_REF,
        "authorization_ref": E2E_AUTHORIZATION_REF,
        "state": "STOPPED_SAFE",
        "error": code,
        "target_resume_id_sha256": TARGET_RESUME_ID_SHA256,
        "hh_mutation_count": hh_mutation_count,
        "pipeline_write_count": 0,
        "application_write_count": 0,
        "master_resume_write_count": 0,
        "application_submission_possible": False,
    }


__all__ = [
    "BrowserNativeE2EWriter",
    "E2E_AUTHORIZATION_REF",
    "E2E_MVP_CONTRACT_REF",
    "HHE2EMVPError",
    "TARGET_RESUME_ID_SHA256",
    "TARGET_RESUME_TITLE",
    "run_designated_resume_e2e_mvp",
    "stopped_safe_report",
]
