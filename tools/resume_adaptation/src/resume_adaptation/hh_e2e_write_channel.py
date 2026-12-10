from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlparse

from hh_retrieval.phase15_browser_spike import BrowserSpikeInputError, BrowserSpikeTransportError
from hh_retrieval.phase15_extension_spike import (
    DEFAULT_CAPTURE_TIMEOUT_SECONDS,
    DEFAULT_LOOPBACK_HOST,
    DEFAULT_LOOPBACK_PORT,
    _CONTRACT_HEADER,
    _CONTRACT_VALUE,
    _validate_timeout,
)

from .hh_e2e_mvp import (
    E2E_EXTENSION_VERSION,
    E2E_PAGE_CONTRACT,
    E2E_MAX_BODY_BYTES,
    HHE2EMVPError,
    _validate_write_target,
)

_ERROR_CODE_RE = re.compile(r"^E2E_[A-Z0-9_:.-]{1,120}$")
_COMMAND_WAIT_SECONDS = 15.0


@dataclass(frozen=True, slots=True)
class E2EWriteResult:
    request_id: int
    surface: str
    state: str
    error_code: str | None = None


@dataclass(frozen=True, slots=True)
class _ActiveWrite:
    request_id: int
    url: str
    surface: str
    mode: str
    value: str
    dispatched: bool


def _safe_error_code(value: object) -> str | None:
    if isinstance(value, str) and _ERROR_CODE_RE.fullmatch(value):
        return value
    return None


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

    def submit_result(
        self,
        *,
        request_id: object,
        state: object,
        surface: object,
        error_code: object = None,
    ) -> None:
        if not isinstance(request_id, int) or request_id < 1:
            raise HHE2EMVPError("E2E_RESULT_REQUEST_ID_INVALID")
        if state not in {"ISSUED", "FAILED"}:
            raise HHE2EMVPError("E2E_RESULT_STATE_INVALID")
        if not isinstance(surface, str):
            surface = ""
        safe_error = _safe_error_code(error_code)
        if state == "FAILED" and safe_error is None:
            safe_error = "E2E_EXTENSION_WRITE_FAILED"
        if state == "ISSUED" and safe_error is not None:
            raise HHE2EMVPError("E2E_RESULT_ERROR_ON_SUCCESS")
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
                error_code=safe_error,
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
        server_version = "JobSearchOSE2E/2"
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
            self._json_response(200, coordinator.command(wait_seconds=_COMMAND_WAIT_SECONDS))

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
                        error_code=payload.get("error_code"),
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
            name="hh-resume-e2e-loopback-v2",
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
            code = result.error_code or "E2E_EXTENSION_WRITE_FAILED"
            raise HHE2EMVPError(f"E2E_WRITE_FAILED:{surface}:{code}")
        return result


__all__ = ["BrowserNativeE2EWriter", "E2EWriteCoordinator", "E2EWriteResult"]
