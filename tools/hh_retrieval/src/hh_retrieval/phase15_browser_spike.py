from __future__ import annotations

import argparse
import hashlib
import json
import math
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol
from urllib.parse import quote, urlparse
from urllib.request import OpenerDirector, ProxyHandler, Request, build_opener

from .contracts import FailureKind, SessionState
from .phase1 import _classify_live_response
from .phase2 import MAX_RAW_HTML_BYTES
from .phase3 import MAX_INTER_REQUEST_DELAY_SECONDS, TransportACircuitBreaker
from .phase10 import ExactFetchOutcome, ExactVacancyRequest, ExactVacancyStatus, _parse_exact_html
from .phase15 import (
    Phase15Candidate,
    Phase15IntegrityError,
    Phase15ProgressStore,
    _validate_evidence_for_candidate,
    load_config,
    select_targets,
    validate_phase14_input,
)
from .runtime import LiveNetworkDenied, is_ci_environment


BROWSER_SPIKE_PASS = "PHASE15_BROWSER_SPIKE_PASS"
BROWSER_SPIKE_PARTIAL = "PHASE15_BROWSER_SPIKE_PARTIAL"
BROWSER_SPIKE_STOPPED = "PHASE15_BROWSER_SPIKE_STOPPED"
DEFAULT_DEBUG_HOST = "127.0.0.1"
DEFAULT_DEBUG_PORT = 9222
DEFAULT_TIMEOUT_SECONDS = 25.0
MAX_TIMEOUT_SECONDS = 60.0
DEFAULT_POST_LOAD_DELAY_SECONDS = 0.75
MAX_POST_LOAD_DELAY_SECONDS = 5.0
DEFAULT_SAMPLE_SIZE = 5
DEFAULT_CONTROL_COUNT = 2
MAX_SAMPLE_SIZE = 10
MAX_CDP_JSON_BYTES = 2 * MAX_RAW_HTML_BYTES + 2 * 1024 * 1024
_PROFILE_VALIDATION_URL = "https://hh.ru/applicant/profile/me"
_ALLOWED_HH_HOST = "hh.ru"
_LOOPBACK_NO_PROXY = ["127.0.0.1", "localhost", "::1"]


class BrowserSpikeError(RuntimeError):
    """Base error for the user-local Phase 15 browser spike."""


class BrowserSpikeInputError(ValueError):
    """Raised when browser-spike input violates the bounded local contract."""


class BrowserSpikeTransportError(BrowserSpikeError):
    """Raised when the local Chrome/CDP transport cannot produce a safe capture."""


class BrowserSpikeDependencyError(BrowserSpikeError):
    """Raised when the optional local WebSocket dependency is unavailable."""


@dataclass(frozen=True, slots=True)
class BrowserCapture:
    status_code: int
    final_url: str
    html: str


@dataclass(frozen=True, slots=True)
class BrowserSpikeSample:
    candidates: tuple[Phase15Candidate, ...]
    control_count: int
    unverified_count: int


@dataclass(frozen=True, slots=True)
class BrowserSpikeSafeReport:
    state: str
    input_digest: str
    sample_size: int
    control_count: int
    unverified_count: int
    attempted_count: int
    terminal_count: int
    live_count: int
    closed_count: int
    archived_count: int
    unresolved_count: int
    browser_navigation_count: int
    browser_session_state: str
    circuit_open: bool
    circuit_failure: str | None
    failure_counts: dict[str, int]
    progress_write_count: int = 0
    phase10_write_count: int = 0
    raw_html_persisted_count: int = 0

    @property
    def passed(self) -> bool:
        return self.state == BROWSER_SPIKE_PASS

    def as_dict(self) -> dict[str, object]:
        return {
            "state": self.state,
            "input_digest": self.input_digest,
            "sample_size": self.sample_size,
            "control_count": self.control_count,
            "unverified_count": self.unverified_count,
            "attempted_count": self.attempted_count,
            "terminal_count": self.terminal_count,
            "live_count": self.live_count,
            "closed_count": self.closed_count,
            "archived_count": self.archived_count,
            "unresolved_count": self.unresolved_count,
            "browser_navigation_count": self.browser_navigation_count,
            "browser_session_state": self.browser_session_state,
            "circuit_open": self.circuit_open,
            "circuit_failure": self.circuit_failure,
            "failure_counts": dict(sorted(self.failure_counts.items())),
            "progress_write_count": self.progress_write_count,
            "phase10_write_count": self.phase10_write_count,
            "raw_html_persisted_count": self.raw_html_persisted_count,
        }


class BrowserNavigator(Protocol):
    def capture(self, url: str) -> BrowserCapture: ...


class CdpSocket(Protocol):
    def send(self, payload: str) -> object: ...

    def recv(self) -> str | bytes: ...

    def settimeout(self, timeout: float) -> None: ...

    def close(self) -> None: ...


SocketFactory = Callable[[str, float], CdpSocket]


def require_browser_spike_local(*, environ: dict[str, str] | None = None) -> None:
    """Keep this visible-browser experiment out of all CI/Actions runtimes."""
    if is_ci_environment(environ):
        raise LiveNetworkDenied("Phase15 browser spike is forbidden in CI/cloud execution.")


def validate_debug_endpoint(host: str, port: int) -> tuple[str, int]:
    if host != DEFAULT_DEBUG_HOST:
        raise BrowserSpikeInputError("Chrome debugging must be bound to the IPv4 loopback address.")
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise BrowserSpikeInputError("Chrome debugging port must be an integer from 1 to 65535.")
    return host, port


def select_spike_sample(
    candidates: Sequence[Phase15Candidate],
    *,
    is_terminal: Callable[[str], bool],
    sample_size: int = DEFAULT_SAMPLE_SIZE,
    control_count: int = DEFAULT_CONTROL_COUNT,
) -> BrowserSpikeSample:
    if isinstance(sample_size, bool) or not isinstance(sample_size, int):
        raise BrowserSpikeInputError("Browser spike sample_size must be an integer.")
    if sample_size < 2 or sample_size > MAX_SAMPLE_SIZE:
        raise BrowserSpikeInputError("Browser spike sample_size is outside the bounded pilot range.")
    if isinstance(control_count, bool) or not isinstance(control_count, int):
        raise BrowserSpikeInputError("Browser spike control_count must be an integer.")
    if control_count < 1 or control_count >= sample_size:
        raise BrowserSpikeInputError("Browser spike requires both terminal controls and unverified targets.")

    controls: list[Phase15Candidate] = []
    unverified: list[Phase15Candidate] = []
    for candidate in candidates:
        if is_terminal(candidate.vacancy_id):
            controls.append(candidate)
        else:
            unverified.append(candidate)

    needed_unverified = sample_size - control_count
    if len(controls) < control_count:
        raise BrowserSpikeInputError("Browser spike does not have enough terminal controls.")
    if len(unverified) < needed_unverified:
        raise BrowserSpikeInputError("Browser spike does not have enough unverified targets.")

    selected = tuple(controls[:control_count] + unverified[:needed_unverified])
    return BrowserSpikeSample(
        candidates=selected,
        control_count=control_count,
        unverified_count=needed_unverified,
    )


class _CdpConnection:
    def __init__(self, socket: CdpSocket, *, timeout_seconds: float) -> None:
        self._socket = socket
        self._timeout = _validate_timeout(timeout_seconds)
        self._next_id = 1
        self._events: list[dict[str, object]] = []

    @property
    def events(self) -> tuple[dict[str, object], ...]:
        return tuple(self._events)

    def clear_events(self) -> None:
        self._events.clear()

    def call(self, method: str, params: Mapping[str, object] | None = None) -> Mapping[str, object]:
        message_id = self._next_id
        self._next_id += 1
        payload: dict[str, object] = {"id": message_id, "method": method}
        if params is not None:
            payload["params"] = dict(params)
        try:
            self._socket.send(json.dumps(payload, separators=(",", ":")))
        except Exception as exc:
            raise BrowserSpikeTransportError("Chrome CDP send failed.") from exc

        deadline = time.monotonic() + self._timeout
        while True:
            message = self._receive(deadline)
            if message.get("id") == message_id:
                if "error" in message:
                    raise BrowserSpikeTransportError("Chrome CDP returned an error response.")
                result = message.get("result", {})
                if not isinstance(result, Mapping):
                    raise BrowserSpikeTransportError("Chrome CDP returned a malformed result.")
                return result
            if "id" not in message:
                self._events.append(dict(message))

    def wait_event(self, method: str) -> Mapping[str, object]:
        for index, event in enumerate(self._events):
            if event.get("method") == method:
                return self._events.pop(index)
        deadline = time.monotonic() + self._timeout
        while True:
            message = self._receive(deadline)
            if "id" not in message:
                if message.get("method") == method:
                    return message
                self._events.append(dict(message))

    def _receive(self, deadline: float) -> dict[str, object]:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise BrowserSpikeTransportError("Chrome CDP timed out.")
        try:
            self._socket.settimeout(remaining)
            raw = self._socket.recv()
        except Exception as exc:
            raise BrowserSpikeTransportError("Chrome CDP receive failed.") from exc
        if isinstance(raw, bytes):
            try:
                raw = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise BrowserSpikeTransportError("Chrome CDP returned non-UTF-8 data.") from exc
        if not isinstance(raw, str) or len(raw.encode("utf-8")) > MAX_CDP_JSON_BYTES:
            raise BrowserSpikeTransportError("Chrome CDP message exceeded the bounded size limit.")
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise BrowserSpikeTransportError("Chrome CDP returned malformed JSON.") from exc
        if not isinstance(parsed, dict):
            raise BrowserSpikeTransportError("Chrome CDP returned a non-object message.")
        return parsed


class ChromeCdpNavigator:
    """One-tab loopback controller for an externally launched visible local Chrome."""

    def __init__(
        self,
        *,
        host: str = DEFAULT_DEBUG_HOST,
        port: int = DEFAULT_DEBUG_PORT,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        post_load_delay_seconds: float = DEFAULT_POST_LOAD_DELAY_SECONDS,
        opener: OpenerDirector | None = None,
        socket_factory: SocketFactory | None = None,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self._host, self._port = validate_debug_endpoint(host, port)
        self._timeout = _validate_timeout(timeout_seconds)
        self._post_load_delay = _validate_post_load_delay(post_load_delay_seconds)
        self._opener = opener if opener is not None else build_opener(ProxyHandler({}))
        self._socket_factory = socket_factory or _default_socket_factory
        self._sleeper = sleeper

    def capture(self, url: str) -> BrowserCapture:
        _validate_browser_url(url)
        ws_url = self._page_websocket_url()
        socket = self._socket_factory(ws_url, self._timeout)
        connection = _CdpConnection(socket, timeout_seconds=self._timeout)
        try:
            connection.call("Page.enable")
            connection.call("Runtime.enable")
            connection.call("Network.enable")
            connection.clear_events()
            navigation = connection.call("Page.navigate", {"url": url})
            error_text = navigation.get("errorText")
            if isinstance(error_text, str) and error_text:
                raise BrowserSpikeTransportError("Chrome could not navigate to the requested HH page.")
            loader_id = navigation.get("loaderId")
            connection.wait_event("Page.loadEventFired")
            if self._post_load_delay:
                self._sleeper(self._post_load_delay)
            final_url = _runtime_string(connection, "window.location.href")
            html = _runtime_string(connection, "document.documentElement.outerHTML")
            _validate_browser_url(final_url)
            if len(html.encode("utf-8")) > MAX_RAW_HTML_BYTES:
                raise BrowserSpikeTransportError("Captured HH HTML exceeded the parser size boundary.")
            status_code = _document_status(
                connection.events,
                loader_id=str(loader_id) if isinstance(loader_id, str) else None,
                final_url=final_url,
            )
            return BrowserCapture(status_code=status_code, final_url=final_url, html=html)
        finally:
            try:
                socket.close()
            except Exception:
                pass

    def _page_websocket_url(self) -> str:
        payload = self._debug_json("/json/list")
        page_targets: list[tuple[str | None, str]] = []
        if isinstance(payload, list):
            for item in payload:
                if not isinstance(item, Mapping) or item.get("type") != "page":
                    continue
                ws_url = item.get("webSocketDebuggerUrl")
                page_url = item.get("url")
                if isinstance(ws_url, str):
                    page_targets.append((page_url if isinstance(page_url, str) else None, ws_url))
            for page_url, ws_url in page_targets:
                if page_url is not None and _is_hh_https_url(page_url):
                    return _validate_websocket_url(ws_url, self._port)
            if page_targets:
                return _validate_websocket_url(page_targets[0][1], self._port)

        created = self._debug_json(
            "/json/new?" + quote("about:blank", safe=""),
            method="PUT",
        )
        if not isinstance(created, Mapping):
            raise BrowserSpikeTransportError("Chrome did not expose a controllable page target.")
        ws_url = created.get("webSocketDebuggerUrl")
        if not isinstance(ws_url, str):
            raise BrowserSpikeTransportError("Chrome page target is missing its local WebSocket URL.")
        return _validate_websocket_url(ws_url, self._port)

    def _debug_json(self, path: str, *, method: str = "GET") -> object:
        request = Request(f"http://{self._host}:{self._port}{path}", method=method)
        try:
            response = self._opener.open(request, timeout=self._timeout)
            try:
                raw = response.read(1024 * 1024 + 1)
            finally:
                response.close()
        except OSError as exc:
            raise BrowserSpikeTransportError("Local Chrome debugging endpoint is unavailable.") from exc
        if len(raw) > 1024 * 1024:
            raise BrowserSpikeTransportError("Local Chrome debugging metadata exceeded the size limit.")
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise BrowserSpikeTransportError("Local Chrome debugging metadata is malformed.") from exc


class BrowserPhase15Fetcher:
    """Phase15-compatible exact fetch boundary backed by visible Chrome captures."""

    def __init__(
        self,
        navigator: BrowserNavigator,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        circuit: TransportACircuitBreaker | None = None,
    ) -> None:
        self._navigator = navigator
        self._clock = clock
        self._circuit = circuit if circuit is not None else TransportACircuitBreaker()

    @property
    def circuit(self) -> TransportACircuitBreaker:
        return self._circuit

    def fetch(self, request: ExactVacancyRequest) -> ExactFetchOutcome:
        if self._circuit.is_open:
            return ExactFetchOutcome(None, FailureKind.CIRCUIT_OPEN, 0)
        try:
            capture = self._navigator.capture(request.exact_url)
            _validate_capture(capture)
        except (BrowserSpikeError, BrowserSpikeInputError, OSError):
            return ExactFetchOutcome(None, FailureKind.TRANSPORT_HTTP_FAILED, 1)

        evidence, parsed_failure = _parse_exact_html(
            capture.html,
            request=request,
            status_code=capture.status_code,
            retrieved_at=_utc_now(self._clock()),
        )
        if parsed_failure in {FailureKind.SESSION_CHALLENGED, FailureKind.SESSION_EXPIRED}:
            self._circuit.observe(parsed_failure)
            return ExactFetchOutcome(None, parsed_failure, 1)
        if capture.status_code == 401:
            failure = FailureKind.SESSION_INVALID
            self._circuit.observe(failure)
            return ExactFetchOutcome(None, failure, 1)
        if capture.status_code == 403:
            failure = FailureKind.SESSION_CHALLENGED
            self._circuit.observe(failure)
            return ExactFetchOutcome(None, failure, 1)
        if capture.status_code == 429:
            failure = FailureKind.RATE_LIMITED
            self._circuit.observe(failure)
            return ExactFetchOutcome(None, failure, 1)
        if capture.status_code not in {200, 404, 410}:
            return ExactFetchOutcome(None, FailureKind.TRANSPORT_HTTP_FAILED, 1)
        if not _same_exact_identity(capture.final_url, request):
            return ExactFetchOutcome(None, FailureKind.TRANSPORT_HTTP_FAILED, 1)
        if evidence is None:
            failure = parsed_failure or FailureKind.PARSE_DRIFT
            self._circuit.observe(failure)
            return ExactFetchOutcome(None, failure, 1)
        return ExactFetchOutcome(evidence, None, 1)


def run_browser_spike(
    *,
    sample: BrowserSpikeSample,
    input_digest: str,
    navigator: BrowserNavigator,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    sleeper: Callable[[float], None] = time.sleep,
    inter_navigation_delay_seconds: float = 0.0,
) -> BrowserSpikeSafeReport:
    delay = _validate_navigation_delay(inter_navigation_delay_seconds)
    session_capture = navigator.capture(_PROFILE_VALIDATION_URL)
    _validate_capture(session_capture)
    session_result = _classify_live_response(
        status_code=session_capture.status_code,
        final_url=session_capture.final_url,
        body=session_capture.html,
    )
    if session_result.state is not SessionState.READY:
        failure_counts = (
            {session_result.failure.value: 1} if session_result.failure is not None else {}
        )
        circuit_open = session_result.failure in {
            FailureKind.SESSION_CHALLENGED,
            FailureKind.SESSION_EXPIRED,
            FailureKind.SESSION_INVALID,
            FailureKind.RATE_LIMITED,
        }
        return BrowserSpikeSafeReport(
            state=BROWSER_SPIKE_STOPPED,
            input_digest=input_digest,
            sample_size=len(sample.candidates),
            control_count=sample.control_count,
            unverified_count=sample.unverified_count,
            attempted_count=0,
            terminal_count=0,
            live_count=0,
            closed_count=0,
            archived_count=0,
            unresolved_count=0,
            browser_navigation_count=1,
            browser_session_state=session_result.state.value,
            circuit_open=circuit_open,
            circuit_failure=session_result.failure.value if session_result.failure else None,
            failure_counts=failure_counts,
        )

    fetcher = BrowserPhase15Fetcher(navigator, clock=clock)
    live = 0
    closed = 0
    archived = 0
    unresolved = 0
    attempted = 0
    failure_counts: dict[str, int] = {}

    for candidate in sample.candidates:
        if delay:
            sleeper(delay)
        outcome = fetcher.fetch(ExactVacancyRequest(candidate.vacancy_id, candidate.exact_url))
        attempted += 1
        if outcome.evidence is not None:
            _validate_evidence_for_candidate(
                outcome.evidence,
                candidate=candidate,
                now=_utc_now(clock()),
            )
            if outcome.evidence.vacancy_status is ExactVacancyStatus.LIVE:
                live += 1
            elif outcome.evidence.vacancy_status is ExactVacancyStatus.CLOSED:
                closed += 1
            elif outcome.evidence.vacancy_status is ExactVacancyStatus.ARCHIVED:
                archived += 1
            else:
                raise Phase15IntegrityError("Browser spike produced non-terminal exact evidence.")
        else:
            unresolved += 1
            failure = outcome.failure or FailureKind.PARSE_DRIFT
            failure_counts[failure.value] = failure_counts.get(failure.value, 0) + 1
        if fetcher.circuit.is_open:
            break

    terminal = live + closed + archived
    if fetcher.circuit.is_open:
        state = BROWSER_SPIKE_STOPPED
    elif attempted == len(sample.candidates) and unresolved == 0:
        state = BROWSER_SPIKE_PASS
    else:
        state = BROWSER_SPIKE_PARTIAL

    return BrowserSpikeSafeReport(
        state=state,
        input_digest=input_digest,
        sample_size=len(sample.candidates),
        control_count=sample.control_count,
        unverified_count=sample.unverified_count,
        attempted_count=attempted,
        terminal_count=terminal,
        live_count=live,
        closed_count=closed,
        archived_count=archived,
        unresolved_count=unresolved,
        browser_navigation_count=1 + attempted,
        browser_session_state=SessionState.READY.value,
        circuit_open=fetcher.circuit.is_open,
        circuit_failure=(fetcher.circuit.failure.value if fetcher.circuit.failure else None),
        failure_counts=failure_counts,
    )


def run_from_config(
    *,
    config_path: str | Path | None,
    navigator: BrowserNavigator,
    sample_size: int,
    control_count: int,
) -> BrowserSpikeSafeReport:
    config = load_config(config_path)
    if not config.progress_store_path.is_file():
        raise BrowserSpikeInputError("Phase15 progress store must already exist for the browser spike.")
    if not config.phase10_store_path.is_file():
        raise BrowserSpikeInputError("Phase10 evidence store must already exist for the browser spike.")
    progress_before = _file_digest(config.progress_store_path)
    phase10_before = _file_digest(config.phase10_store_path)

    try:
        candidates, input_digest = validate_phase14_input(
            handoff_path=config.handoff_path,
            safe_report_path=config.phase14_safe_report_path,
        )
        targets = select_targets(
            candidates,
            excluded_vacancy_ids=config.excluded_vacancy_ids,
            expected_target_count=config.expected_target_count,
        )
        progress = Phase15ProgressStore(config.progress_store_path)
        sample = select_spike_sample(
            targets,
            is_terminal=lambda vacancy_id: progress.latest(
                input_digest=input_digest,
                vacancy_id=vacancy_id,
            )
            is not None,
            sample_size=sample_size,
            control_count=control_count,
        )
        return run_browser_spike(
            sample=sample,
            input_digest=input_digest,
            navigator=navigator,
            inter_navigation_delay_seconds=config.inter_request_delay_seconds,
        )
    finally:
        if _file_digest(config.progress_store_path) != progress_before:
            raise Phase15IntegrityError("Browser spike unexpectedly changed the Phase15 progress store.")
        if _file_digest(config.phase10_store_path) != phase10_before:
            raise Phase15IntegrityError("Browser spike unexpectedly changed the Phase10 evidence store.")


def _runtime_string(connection: _CdpConnection, expression: str) -> str:
    result = connection.call(
        "Runtime.evaluate",
        {"expression": expression, "returnByValue": True},
    )
    inner = result.get("result")
    if not isinstance(inner, Mapping):
        raise BrowserSpikeTransportError("Chrome runtime evaluation result is malformed.")
    value = inner.get("value")
    if not isinstance(value, str):
        raise BrowserSpikeTransportError("Chrome runtime evaluation did not return text.")
    return value


def _document_status(
    events: Sequence[Mapping[str, object]],
    *,
    loader_id: str | None,
    final_url: str,
) -> int:
    fallback: int | None = None
    for event in events:
        if event.get("method") != "Network.responseReceived":
            continue
        params = event.get("params")
        if not isinstance(params, Mapping) or params.get("type") != "Document":
            continue
        response = params.get("response")
        if not isinstance(response, Mapping):
            continue
        status = response.get("status")
        response_url = response.get("url")
        if isinstance(status, bool) or not isinstance(status, (int, float)):
            continue
        status_int = int(status)
        if status_int < 100 or status_int > 599:
            continue
        if isinstance(response_url, str) and response_url == final_url:
            fallback = status_int
        if loader_id is not None and params.get("loaderId") == loader_id:
            fallback = status_int
    if fallback is None:
        raise BrowserSpikeTransportError("Chrome did not expose the main document HTTP status.")
    return fallback


def _default_socket_factory(ws_url: str, timeout_seconds: float) -> CdpSocket:
    try:
        import websocket  # type: ignore[import-not-found]
    except ImportError as exc:
        raise BrowserSpikeDependencyError(
            "Optional browser-spike dependency is missing; install the browser-spike extra."
        ) from exc
    try:
        return websocket.create_connection(
            ws_url,
            timeout=timeout_seconds,
            suppress_origin=True,
            enable_multithread=False,
            http_no_proxy=list(_LOOPBACK_NO_PROXY),
        )
    except Exception as exc:
        raise BrowserSpikeTransportError("Could not connect to local Chrome CDP WebSocket.") from exc


def _validate_websocket_url(value: str, expected_port: int) -> str:
    parsed = urlparse(value)
    if parsed.scheme != "ws" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise BrowserSpikeTransportError("Chrome exposed a non-loopback debugging WebSocket.")
    try:
        port = parsed.port
    except ValueError as exc:
        raise BrowserSpikeTransportError("Chrome exposed a malformed debugging WebSocket.") from exc
    if port != expected_port or not parsed.path.startswith("/devtools/page/"):
        raise BrowserSpikeTransportError("Chrome exposed an unexpected debugging WebSocket target.")
    if parsed.username is not None or parsed.password is not None:
        raise BrowserSpikeTransportError("Chrome debugging WebSocket contains credentials.")
    return value


def _validate_browser_url(value: str) -> None:
    if not isinstance(value, str):
        raise BrowserSpikeInputError("Browser spike navigation URL must be text.")
    parsed = urlparse(value)
    host = (parsed.hostname or "").lower()
    if parsed.scheme.lower() != "https" or not (host == _ALLOWED_HH_HOST or host.endswith(".hh.ru")):
        raise BrowserSpikeInputError("Browser spike navigation must stay on an HH HTTPS host.")
    if host == "api.hh.ru" or parsed.username is not None or parsed.password is not None:
        raise BrowserSpikeInputError("Browser spike navigation violates the accepted HH host boundary.")
    try:
        port = parsed.port
    except ValueError as exc:
        raise BrowserSpikeInputError("Browser spike URL has an invalid port.") from exc
    if port not in {None, 443}:
        raise BrowserSpikeInputError("Browser spike URL uses a non-standard HTTPS port.")


def _is_hh_https_url(value: str) -> bool:
    try:
        _validate_browser_url(value)
    except BrowserSpikeInputError:
        return False
    return True


def _same_exact_identity(final_url: str, request: ExactVacancyRequest) -> bool:
    parsed = urlparse(final_url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme.lower() != "https" or not (host == "hh.ru" or host.endswith(".hh.ru")):
        return False
    if host == "api.hh.ru" or parsed.query or parsed.fragment:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    try:
        port = parsed.port
    except ValueError:
        return False
    if port not in {None, 443}:
        return False
    return parsed.path.rstrip("/") == f"/vacancy/{request.vacancy_id}"


def _validate_capture(capture: BrowserCapture) -> None:
    if not isinstance(capture, BrowserCapture):
        raise BrowserSpikeInputError("Browser navigator returned an invalid capture object.")
    if isinstance(capture.status_code, bool) or not isinstance(capture.status_code, int):
        raise BrowserSpikeInputError("Browser capture HTTP status must be an integer.")
    if capture.status_code < 100 or capture.status_code > 599:
        raise BrowserSpikeInputError("Browser capture HTTP status is outside the valid range.")
    _validate_browser_url(capture.final_url)
    if not isinstance(capture.html, str):
        raise BrowserSpikeInputError("Browser capture HTML must be text.")
    if len(capture.html.encode("utf-8")) > MAX_RAW_HTML_BYTES:
        raise BrowserSpikeInputError("Browser capture HTML exceeded the parser size boundary.")


def _validate_timeout(value: float) -> float:
    timeout = float(value)
    if not math.isfinite(timeout) or timeout <= 0 or timeout > MAX_TIMEOUT_SECONDS:
        raise BrowserSpikeInputError("Browser spike timeout is outside the bounded range.")
    return timeout


def _validate_post_load_delay(value: float) -> float:
    delay = float(value)
    if not math.isfinite(delay) or delay < 0 or delay > MAX_POST_LOAD_DELAY_SECONDS:
        raise BrowserSpikeInputError("Browser spike post-load delay is outside the bounded range.")
    return delay


def _validate_navigation_delay(value: float) -> float:
    delay = float(value)
    if not math.isfinite(delay) or delay < 0 or delay > MAX_INTER_REQUEST_DELAY_SECONDS:
        raise BrowserSpikeInputError("Browser spike navigation delay is outside the bounded range.")
    return delay


def _utc_now(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise BrowserSpikeInputError("Browser spike clock must return a timezone-aware datetime.")
    return value.astimezone(UTC)


def _file_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hh-phase15-browser-spike",
        description="Run a bounded zero-progress-write external-Chrome Phase15 browser pilot.",
    )
    parser.add_argument("--config", help="Absolute local Phase15 config path.")
    parser.add_argument("--debug-host", default=DEFAULT_DEBUG_HOST)
    parser.add_argument("--debug-port", type=int, default=DEFAULT_DEBUG_PORT)
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS)
    parser.add_argument("--post-load-delay", type=float, default=DEFAULT_POST_LOAD_DELAY_SECONDS)
    parser.add_argument("--sample-size", type=int, default=DEFAULT_SAMPLE_SIZE)
    parser.add_argument("--control-count", type=int, default=DEFAULT_CONTROL_COUNT)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        require_browser_spike_local()
        navigator = ChromeCdpNavigator(
            host=args.debug_host,
            port=args.debug_port,
            timeout_seconds=args.timeout,
            post_load_delay_seconds=args.post_load_delay,
        )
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
        print(f"PHASE15_BROWSER_SPIKE_ERROR={type(exc).__name__}")
        return 2
    print(json.dumps(report.as_dict(), ensure_ascii=False, sort_keys=True))
    return 0 if report.passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
