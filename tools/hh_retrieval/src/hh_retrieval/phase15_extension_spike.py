from __future__ import annotations

import argparse
import json
import math
import re
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from html import unescape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from .contracts import FailureKind
from .phase2 import MAX_RAW_HTML_BYTES, STRONG_CHALLENGE_MARKERS
from .phase10 import ExactVacancyRequest, _parse_exact_html
from .phase15 import Phase15IntegrityError
from .phase15_browser_spike import (
    DEFAULT_CONTROL_COUNT,
    DEFAULT_SAMPLE_SIZE,
    BrowserCapture,
    BrowserSpikeError,
    BrowserSpikeInputError,
    BrowserSpikeTransportError,
    _validate_browser_url,
    require_browser_spike_local,
    run_from_config,
)
from .runtime import LiveNetworkDenied


DEFAULT_LOOPBACK_HOST = "127.0.0.1"
DEFAULT_LOOPBACK_PORT = 9233
DEFAULT_CAPTURE_TIMEOUT_SECONDS = 45.0
MAX_CAPTURE_TIMEOUT_SECONDS = 120.0
MAX_CAPTURE_JSON_BYTES = 2 * MAX_RAW_HTML_BYTES + 512 * 1024
_CONTRACT_HEADER = "X-JobSearchOS-Phase15"
_CONTRACT_VALUE = "browser-native-v1"
_VACANCY_ACCESS_DENIED_MARKERS = (
    "вам недоступна эта вакансия",
    "доступ на просмотр",
    "работодатель, создавший эту вакансию",
)
_EXACT_VACANCY_PATH = re.compile(r"/vacancy/([1-9][0-9]*)/?")
_TERMINAL_REDIRECT_PATHS = ("/account/captcha", "/account/login")


@dataclass(frozen=True, slots=True)
class _ActiveRequest:
    request_id: int
    desired_url: str
    navigation_issued: bool


class ExtensionCaptureCoordinator:
    """In-memory one-request-at-a-time bridge between Phase15 and the local extension."""

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._next_request_id = 1
        self._active: _ActiveRequest | None = None
        self._results: dict[int, BrowserCapture] = {}
        self._counts = {
            "command_polls": 0,
            "navigation_issued": 0,
            "capture_received": 0,
            "capture_accepted": 0,
            "capture_rejected": 0,
            "capture_submitted": 0,
        }

    def begin_capture(self, desired_url: str) -> int:
        _validate_browser_url(desired_url)
        with self._condition:
            if self._active is not None:
                raise BrowserSpikeTransportError("Browser-native capture already has an active request.")
            request_id = self._next_request_id
            self._next_request_id += 1
            self._active = _ActiveRequest(request_id, desired_url, False)
            self._condition.notify_all()
            return request_id

    def command(self, current_url: str) -> dict[str, object]:
        _validate_browser_url(current_url)
        with self._condition:
            self._counts["command_polls"] += 1
            active = self._active
            if active is None:
                return {"action": "wait"}
            if not active.navigation_issued:
                if _same_page(current_url, active.desired_url):
                    self._active = _ActiveRequest(
                        active.request_id,
                        active.desired_url,
                        True,
                    )
                    return {"action": "capture", "request_id": active.request_id}
                self._active = _ActiveRequest(
                    active.request_id,
                    active.desired_url,
                    True,
                )
                self._counts["navigation_issued"] += 1
                return {
                    "action": "navigate",
                    "request_id": active.request_id,
                    "url": active.desired_url,
                }
            if _capture_url_matches_active(current_url, active.desired_url):
                return {"action": "capture", "request_id": active.request_id}
            return {"action": "wait"}

    def submit_capture(
        self,
        *,
        request_id: int,
        status_code: int,
        final_url: str,
        html: str,
    ) -> None:
        with self._condition:
            self._counts["capture_received"] += 1
        if isinstance(request_id, bool) or not isinstance(request_id, int) or request_id < 1:
            self._reject_capture()
            raise BrowserSpikeInputError("Browser-native request id is invalid.")
        if isinstance(status_code, bool) or not isinstance(status_code, int):
            self._reject_capture()
            raise BrowserSpikeInputError("Browser-native document status is missing or invalid.")
        if status_code < 100 or status_code > 599:
            self._reject_capture()
            raise BrowserSpikeInputError("Browser-native document status is outside the valid range.")
        try:
            _validate_browser_url(final_url)
        except (BrowserSpikeError, BrowserSpikeInputError):
            self._reject_capture()
            raise
        if not isinstance(html, str):
            self._reject_capture()
            raise BrowserSpikeInputError("Browser-native capture HTML must be text.")
        if len(html.encode("utf-8")) > MAX_RAW_HTML_BYTES:
            self._reject_capture()
            raise BrowserSpikeInputError("Browser-native capture HTML exceeded the parser boundary.")

        capture = BrowserCapture(status_code=status_code, final_url=final_url, html=html)
        with self._condition:
            active = self._active
            if active is None or active.request_id != request_id or not active.navigation_issued:
                self._counts["capture_rejected"] += 1
                raise BrowserSpikeInputError("Browser-native capture does not match the active request.")
            if not _capture_url_matches_active(final_url, active.desired_url):
                self._counts["capture_rejected"] += 1
                raise BrowserSpikeInputError("Browser-native capture came from an unrelated browser tab.")
            self._counts["capture_accepted"] += 1
            self._results[request_id] = capture
            self._counts["capture_submitted"] += 1
            self._active = None
            self._condition.notify_all()

    def safe_diagnostics(self) -> dict[str, int]:
        with self._condition:
            return dict(self._counts)

    def reject_invalid_capture_payload(self) -> None:
        """Count a capture rejected by the HTTP handler before coordinator validation."""
        with self._condition:
            self._counts["capture_received"] += 1
            self._counts["capture_rejected"] += 1

    def _reject_capture(self) -> None:
        with self._condition:
            self._counts["capture_rejected"] += 1

    def wait_capture(self, request_id: int, timeout_seconds: float) -> BrowserCapture:
        deadline = time.monotonic() + _validate_timeout(timeout_seconds)
        with self._condition:
            while request_id not in self._results:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    if self._active is not None and self._active.request_id == request_id:
                        self._active = None
                    raise BrowserSpikeTransportError("Browser-native capture timed out.")
                self._condition.wait(timeout=remaining)
            return self._results.pop(request_id)


class BrowserNativeExtensionNavigator:
    """BrowserNavigator backed by a loopback-only MV3 extension bridge."""

    def __init__(
        self,
        *,
        host: str = DEFAULT_LOOPBACK_HOST,
        port: int = DEFAULT_LOOPBACK_PORT,
        timeout_seconds: float = DEFAULT_CAPTURE_TIMEOUT_SECONDS,
    ) -> None:
        if host != DEFAULT_LOOPBACK_HOST:
            raise BrowserSpikeInputError("Browser-native loopback host must be 127.0.0.1.")
        if isinstance(port, bool) or not isinstance(port, int) or not 1024 <= port <= 65535:
            raise BrowserSpikeInputError("Browser-native loopback port is outside the allowed range.")
        self._host = host
        self._port = port
        self._timeout = _validate_timeout(timeout_seconds)
        self._coordinator = ExtensionCaptureCoordinator()
        self._diagnostic_status_counts: dict[str, int] = {}
        self._diagnostic_branch_counts: dict[str, int] = {}
        handler = _handler_factory(self._coordinator, port)
        try:
            self._server = ThreadingHTTPServer((host, port), handler)
        except OSError as exc:
            raise BrowserSpikeTransportError("Browser-native loopback port is unavailable.") from exc
        self._server.daemon_threads = True
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="phase15-browser-native-loopback",
            daemon=True,
        )
        self._started = False

    def __enter__(self) -> BrowserNativeExtensionNavigator:
        self._thread.start()
        self._started = True
        return self

    def __exit__(self, _exc_type: object, _exc: object, _tb: object) -> None:
        if self._started:
            self._server.shutdown()
            self._server.server_close()
            self._thread.join(timeout=5.0)
            self._started = False

    def capture(self, url: str) -> BrowserCapture:
        if not self._started:
            raise BrowserSpikeTransportError("Browser-native loopback controller is not running.")
        request_id = self._coordinator.begin_capture(url)
        capture = self._coordinator.wait_capture(request_id, self._timeout)
        branch = _capture_diagnostic_branch(capture)
        if branch != "non_exact":
            status_key = str(capture.status_code)
            self._diagnostic_status_counts[status_key] = (
                self._diagnostic_status_counts.get(status_key, 0) + 1
            )
            self._diagnostic_branch_counts[branch] = self._diagnostic_branch_counts.get(branch, 0) + 1
        if branch == "access_denied":
            raise BrowserSpikeTransportError("Browser-native vacancy access is restricted.")
        return capture

    def safe_diagnostics(self) -> dict[str, dict[str, int]]:
        return {
            "controller_counts": self._coordinator.safe_diagnostics(),
            "vacancy_document_status_counts": dict(sorted(self._diagnostic_status_counts.items())),
            "vacancy_classification_counts": dict(sorted(self._diagnostic_branch_counts.items())),
        }


def _diagnostic_request(capture: BrowserCapture) -> ExactVacancyRequest | None:
    parsed = urlparse(capture.final_url)
    if parsed.query or parsed.fragment:
        return None
    match = _EXACT_VACANCY_PATH.fullmatch(parsed.path)
    if match is None:
        return None
    vacancy_id = match.group(1)
    return ExactVacancyRequest(vacancy_id, f"https://hh.ru/vacancy/{vacancy_id}")


def _capture_diagnostic_branch(capture: BrowserCapture) -> str:
    request = _diagnostic_request(capture)
    if request is None:
        return "non_exact"
    if _is_vacancy_access_denied_capture(capture):
        return "access_denied"
    _evidence, parsed_failure = _parse_exact_html(
        capture.html,
        request=request,
        status_code=capture.status_code,
        retrieved_at=datetime.now(UTC),
    )
    if parsed_failure is FailureKind.SESSION_CHALLENGED:
        return "parser_session_challenged"
    if parsed_failure is FailureKind.SESSION_EXPIRED:
        return "parser_session_expired"
    if capture.status_code == 401:
        return "status_401"
    if capture.status_code == 403:
        return "status_403"
    if capture.status_code == 429:
        return "status_429"
    if parsed_failure is not None:
        return "parser_other"
    return "evidence"


def _is_vacancy_access_denied_capture(capture: BrowserCapture) -> bool:
    if capture.status_code not in {200, 403}:
        return False
    parsed = urlparse(capture.final_url)
    if _EXACT_VACANCY_PATH.fullmatch(parsed.path) is None:
        return False
    rendered_text = unescape(re.sub(r"<[^>]+>", " ", capture.html)).lower()
    rendered_text = " ".join(rendered_text.split())
    if any(marker.lower() in rendered_text for marker in STRONG_CHALLENGE_MARKERS):
        return False
    return all(marker in rendered_text for marker in _VACANCY_ACCESS_DENIED_MARKERS)


def _handler_factory(
    coordinator: ExtensionCaptureCoordinator,
    port: int,
) -> type[BaseHTTPRequestHandler]:
    expected_host = f"127.0.0.1:{port}"

    class Handler(BaseHTTPRequestHandler):
        server_version = "JobSearchOSPhase15/1"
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

        def do_GET(self) -> None:  # noqa: N802
            if not self._authorized():
                self._json_response(403, {"error": "forbidden"})
                return
            parsed = urlparse(self.path)
            if parsed.path != "/command":
                self._json_response(404, {"error": "not_found"})
                return
            values = parse_qs(parsed.query, keep_blank_values=True)
            current_values = values.get("current_url", [])
            if len(current_values) != 1:
                self._json_response(400, {"error": "invalid_request"})
                return
            try:
                command = coordinator.command(current_values[0])
            except (BrowserSpikeError, BrowserSpikeInputError):
                self._json_response(400, {"error": "invalid_request"})
                return
            self._json_response(200, command)

        def do_POST(self) -> None:  # noqa: N802
            if not self._authorized():
                self._json_response(403, {"error": "forbidden"})
                return
            parsed = urlparse(self.path)
            if parsed.path != "/capture" or parsed.query:
                self._json_response(404, {"error": "not_found"})
                return
            length_text = self.headers.get("Content-Length")
            try:
                length = int(length_text) if length_text is not None else -1
            except ValueError:
                length = -1
            if length < 0 or length > MAX_CAPTURE_JSON_BYTES:
                coordinator.reject_invalid_capture_payload()
                self._json_response(413, {"error": "payload_too_large"})
                return
            raw = self.rfile.read(length)
            try:
                payload: Any = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                coordinator.reject_invalid_capture_payload()
                self._json_response(400, {"error": "invalid_json"})
                return
            if not isinstance(payload, dict):
                coordinator.reject_invalid_capture_payload()
                self._json_response(400, {"error": "invalid_json"})
                return
            try:
                coordinator.submit_capture(
                    request_id=payload.get("request_id"),
                    status_code=payload.get("status_code"),
                    final_url=payload.get("final_url"),
                    html=payload.get("html"),
                )
            except (BrowserSpikeError, BrowserSpikeInputError):
                self._json_response(409, {"error": "capture_rejected"})
                return
            self._json_response(200, {"action": "accepted"})

    return Handler


def _capture_url_matches_active(current_url: str, desired_url: str) -> bool:
    return _same_page(current_url, desired_url) or _is_terminal_redirect(current_url)


def _is_terminal_redirect(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    path = parsed.path.rstrip("/")
    return any(path == candidate or path.startswith(candidate + "/") for candidate in _TERMINAL_REDIRECT_PATHS)


def _same_page(left: str, right: str) -> bool:
    try:
        left_parsed = urlparse(left)
        right_parsed = urlparse(right)
    except ValueError:
        return False
    return (
        left_parsed.scheme.lower(),
        (left_parsed.hostname or "").lower(),
        left_parsed.path.rstrip("/"),
        left_parsed.query,
    ) == (
        right_parsed.scheme.lower(),
        (right_parsed.hostname or "").lower(),
        right_parsed.path.rstrip("/"),
        right_parsed.query,
    )


def _validate_timeout(value: float) -> float:
    timeout = float(value)
    if not math.isfinite(timeout) or not 0 < timeout <= MAX_CAPTURE_TIMEOUT_SECONDS:
        raise BrowserSpikeInputError("Browser-native capture timeout is outside the bounded range.")
    return timeout


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hh-phase15-extension-spike",
        description="Run a bounded zero-write Phase15 pilot through a browser-native Chrome extension.",
    )
    parser.add_argument("--config", help="Absolute local Phase15 config path.")
    parser.add_argument("--loopback-port", type=int, default=DEFAULT_LOOPBACK_PORT)
    parser.add_argument("--timeout", type=float, default=DEFAULT_CAPTURE_TIMEOUT_SECONDS)
    parser.add_argument("--sample-size", type=int, default=DEFAULT_SAMPLE_SIZE)
    parser.add_argument("--control-count", type=int, default=DEFAULT_CONTROL_COUNT)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    navigator: BrowserNativeExtensionNavigator | None = None
    try:
        require_browser_spike_local()
        navigator = BrowserNativeExtensionNavigator(
            port=args.loopback_port,
            timeout_seconds=args.timeout,
        )
        with navigator:
            report = run_from_config(
                config_path=args.config,
                navigator=navigator,
                sample_size=args.sample_size,
                control_count=args.control_count,
            )
    except (
        BrowserSpikeError,
        BrowserSpikeInputError,
        LiveNetworkDenied,
        Phase15IntegrityError,
        OSError,
    ) as exc:
        if navigator is not None:
            print(
                "PHASE15_EXTENSION_DIAGNOSTIC="
                + json.dumps(navigator.safe_diagnostics(), sort_keys=True)
            )
        print(f"PHASE15_EXTENSION_SPIKE_ERROR={type(exc).__name__}")
        return 2
    print(
        "PHASE15_EXTENSION_DIAGNOSTIC="
        + json.dumps(navigator.safe_diagnostics(), sort_keys=True)
    )
    print(json.dumps(report.as_dict(), ensure_ascii=False, sort_keys=True))
    return 0 if report.passed else 2


if __name__ == "__main__":
    raise SystemExit(main())