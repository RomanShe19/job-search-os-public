from __future__ import annotations

import json
import re
import sys
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urlparse

from .browser_search_transport import (
    _INITIAL_STATE_TEMPLATE_RE,
    _VisibleTextParser,
    _launch_dedicated_chrome,
    _mask_challenge_markers,
    _split_rendered_challenge_evidence,
)
from .contracts import FailureKind
from .operational_runtime import load_session_material
from .phase10 import (
    ExactFetchOutcome,
    ExactVacancyRequest,
    ExactVacancyStatus,
    FullJDEvidence,
    Phase10ExactFetcher,
    _parse_exact_html,
    _same_exact_identity,
)
from .phase15_browser_spike import (
    BrowserSpikeError,
    BrowserSpikeInputError,
    BrowserSpikeTransportError,
    require_browser_spike_local,
)
from .phase15_extension_spike import (
    BrowserNativeExtensionNavigator,
    _VACANCY_ACCESS_DENIED_MARKERS,
)
from .phase2 import STRONG_CHALLENGE_MARKERS
from .runtime import RuntimePolicy

_JSONLD_SCRIPT_RE = re.compile(
    r"<script\b(?=[^>]*\btype=[\"']application/ld\+json[\"'])[^>]*>.*?</script\s*>",
    flags=re.IGNORECASE | re.DOTALL,
)
_TERMINAL_LOGIN_PATHS = ("/account/login", "/account/signup")
_TERMINAL_CHALLENGE_PATHS = ("/account/captcha",)
_RESTRICTED_REASON = "BROWSER_ACCESS_RESTRICTED"
_SAFE_EXCEPTION_CODES = {
    "Browser-native capture timed out.": "CAPTURE_TIMEOUT",
    "Browser-native loopback port is unavailable.": "LOOPBACK_PORT_BUSY",
    "Browser-native capture came from an unrelated browser tab.": "CAPTURE_URL_MISMATCH",
    "Browser-native document status is missing or invalid.": "CAPTURE_STATUS_INVALID",
    "Browser-native document status is outside the valid range.": "CAPTURE_STATUS_INVALID",
    "Browser-native capture HTML exceeded the parser boundary.": "CAPTURE_SIZE_EXCEEDED",
    "Browser-native capture does not match the active request.": "CAPTURE_REQUEST_MISMATCH",
    "Browser-native request id is invalid.": "CAPTURE_REQUEST_INVALID",
    "Browser-native capture HTML must be text.": "CAPTURE_CONTENT_TYPE_INVALID",
    "Browser-native capture already has an active request.": "CAPTURE_BUSY",
    "Browser-native loopback controller is not running.": "CONTROLLER_NOT_RUNNING",
}


class BrowserExactTransportError(RuntimeError):
    """Raised when the visible user-local exact-vacancy fallback cannot start safely."""


@dataclass(frozen=True, slots=True)
class ExactTerminalObservation:
    """Exact-page terminal state that deliberately carries no synthetic full-JD evidence."""

    vacancy_id: str
    exact_url: str
    vacancy_status: ExactVacancyStatus
    observed_at: datetime
    reason_code: str

    def __post_init__(self) -> None:
        ExactVacancyRequest(self.vacancy_id, self.exact_url)
        if self.vacancy_status is not ExactVacancyStatus.ARCHIVED:
            raise ValueError("Restricted terminal observation must be ARCHIVED.")
        if self.reason_code != _RESTRICTED_REASON:
            raise ValueError("Restricted terminal observation has an unknown reason code.")
        if self.observed_at.tzinfo is None or self.observed_at.utcoffset() is None:
            raise ValueError("Restricted terminal observation timestamp must be timezone-aware.")


@dataclass(frozen=True, slots=True)
class BrowserExactFetchOutcome:
    evidence: FullJDEvidence | None
    failure: FailureKind | None
    attempts: int
    terminal_observation: ExactTerminalObservation | None = None

    def __post_init__(self) -> None:
        if isinstance(self.attempts, bool) or not isinstance(self.attempts, int) or self.attempts < 1:
            raise ValueError("Browser exact attempts must be a positive integer.")
        if self.terminal_observation is not None:
            if self.evidence is not None or self.failure is not None:
                raise ValueError("Terminal observation must not carry evidence or failure.")
            return
        if (self.evidence is None) == (self.failure is None):
            raise ValueError("Browser exact outcome must carry exactly one of evidence or failure.")


class BrowserNativeExactNavigator(BrowserNativeExtensionNavigator):
    """Exact-only capture path that preserves restricted pages for terminal classification.

    The historical Phase15 ``capture`` method continues to reject access-restricted pages.
    MVP-C needs the actual capture so the exact transport can distinguish the accepted
    employer-restricted terminal page from a genuine anti-bot challenge.
    """

    def capture_exact(self, url: str):
        if not self._started:
            raise BrowserSpikeTransportError("Browser-native loopback controller is not running.")
        request_id = self._coordinator.begin_capture(url)
        return self._coordinator.wait_capture(request_id, self._timeout)


class BrowserNativeExactFetcher:
    """Fetch one exact HH vacancy through the existing visible browser-native bridge.

    The browser path is only a transport fallback. The canonical Phase10 exact parser
    still produces live/full-JD evidence. The one accepted non-JD terminal exception is
    HH's explicit employer-restricted vacancy page: it becomes an ARCHIVED terminal
    observation and never fabricates/stores a FullJDEvidence record.

    HTTP 429 and real rendered challenge evidence remain fail-closed. A rendered-empty
    marker suffix may neutralize only challenge-library strings outside exact structured
    evidence; if a marker occurs inside InitialState or JobPosting JSON-LD, the capture
    remains challenged rather than mutating evidence.
    """

    def __init__(
        self,
        *,
        navigator_factory: Callable[[], BrowserNativeExtensionNavigator] = BrowserNativeExactNavigator,
        chrome_launcher: Callable[[], None] = _launch_dedicated_chrome,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._navigator_factory = navigator_factory
        self._chrome_launcher = chrome_launcher
        self._clock = clock or (lambda: datetime.now(UTC))


    def fetch(self, request: ExactVacancyRequest) -> ExactFetchOutcome | BrowserExactFetchOutcome:
        started = time.monotonic()
        _safe_transport_event("fetch_begin", stage="begin", reason="ATTEMPTED")
        stage = "authorization"
        navigator = None
        try:
            try:
                require_browser_spike_local()
                stage = "navigator_start"
                with self._navigator_factory() as navigator:
                    stage = "browser_launch"
                    self._chrome_launcher()
                    stage = "capture_wait"
                    capture_exact = getattr(navigator, "capture_exact", None)
                    capture = (
                        capture_exact(request.exact_url)
                        if callable(capture_exact)
                        else navigator.capture(request.exact_url)
                    )
                    stage = "navigator_stop"
            except (
                BrowserExactTransportError,
                BrowserSpikeError,
                BrowserSpikeInputError,
                BrowserSpikeTransportError,
                OSError,
            ) as exc:
                cause_code = _safe_cause_code(exc)
                _safe_transport_event(
                    "fetch_end", stage=stage, reason=cause_code,
                    duration=time.monotonic() - started, exception=exc,
                    controller_counts=_safe_controller_counts(navigator),
                )
                return ExactFetchOutcome(None, FailureKind.TRANSPORT_BROWSER_FAILED, 1)
            stage = "parse_capture"
            outcome = _parse_browser_exact_capture(request, capture, retrieved_at=self._clock())
        except Exception as exc:
            _safe_transport_event(
                "fetch_end", stage=stage, reason="UNEXPECTED_EXCEPTION",
                duration=time.monotonic() - started, exception=exc,
                controller_counts=_safe_controller_counts(navigator),
            )
            raise
        reason = "CAPTURE_ACCEPTED" if outcome.failure is None else outcome.failure.value
        _safe_transport_event(
            "fetch_end", stage=stage, reason=reason, duration=time.monotonic() - started,
            controller_counts=_safe_controller_counts(navigator),
        )
        return outcome


def _safe_controller_counts(navigator: object | None) -> dict[str, int]:
    allowed = {
        "command_polls", "navigation_issued", "capture_received", "capture_accepted",
        "capture_rejected", "capture_submitted",
    }
    try:
        diagnostics = navigator.safe_diagnostics() if navigator is not None else {}  # type: ignore[attr-defined]
        counts = diagnostics.get("controller_counts", {})
        return {
            key: value
            for key, value in counts.items()
            if key in allowed and isinstance(value, int) and not isinstance(value, bool) and value >= 0
        }
    except Exception:
        return {}


def _safe_cause_code(exception: BaseException) -> str:
    current: BaseException | None = exception
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        # Repository transport errors use a single literal message. Do not
        # invoke another exception's formatting while handling a failure.
        args = current.args
        if len(args) == 1 and type(args[0]) is str:
            code = _SAFE_EXCEPTION_CODES.get(args[0])
            if code is not None:
                return code
        current = current.__cause__ or current.__context__
    return "TRANSPORT_BROWSER_FAILED"


def _safe_transport_event(
    event: str, *, stage: str, reason: str, duration: float | None = None,
    exception: BaseException | None = None, controller_counts: dict[str, int] | None = None,
) -> None:
    """Emit allowlisted metadata only; exception messages and traceback text are forbidden."""
    record: dict[str, object] = {
        "event": event,
        "utc": datetime.now(UTC).isoformat(),
        "monotonic_duration_seconds": duration,
        "stage": stage,
        "reason": reason,
    }
    if controller_counts is not None:
        record["controller_counts"] = controller_counts
    if exception is not None:
        chain: list[dict[str, object]] = []
        cause_code = _safe_cause_code(exception)
        current: BaseException | None = exception
        seen: set[int] = set()
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            frame = traceback.extract_tb(current.__traceback__)[-1] if current.__traceback__ else None
            chain.append({
                "exception_type": type(current).__name__,
                "exception_module": type(current).__module__,
                "basename": None if frame is None else frame.filename.rsplit("/", 1)[-1],
                "function": None if frame is None else frame.name,
                "line": None if frame is None else frame.lineno,
            })
            # Match exact known repository messages only; never serialize the message.
            current = current.__cause__ or current.__context__
        record["exception_chain"] = chain
        record["cause_code"] = cause_code
    print("HH_BROWSER_TRANSPORT=" + json.dumps(record, sort_keys=True), file=sys.stderr, flush=True)


class HybridExactFetcher:
    """Use direct Phase10 transport until challenged, then stay on visible browser transport."""

    def __init__(
        self,
        primary=None,
        *,
        fallback_factory: Callable[[], BrowserNativeExactFetcher] = BrowserNativeExactFetcher,
    ) -> None:
        self._primary = primary
        self._fallback_factory = fallback_factory
        self._fallback: BrowserNativeExactFetcher | None = None
        self._browser_active = False

    @property
    def browser_active(self) -> bool:
        return self._browser_active

    def fetch(self, request: ExactVacancyRequest) -> ExactFetchOutcome | BrowserExactFetchOutcome:
        from .vps_extension_launcher import VpsLauncherRefused, vps_chromium_opted_in

        try:
            if vps_chromium_opted_in():
                self._browser_active = True
                return self._fallback_fetcher().fetch(request)
        except VpsLauncherRefused:
            return ExactFetchOutcome(None, FailureKind.TRANSPORT_BROWSER_FAILED, 1)
        if self._browser_active:
            return self._fallback_fetcher().fetch(request)
        outcome = self._primary_fetcher().fetch(request)
        if outcome.failure is not FailureKind.SESSION_CHALLENGED:
            return outcome
        self._browser_active = True
        return self._fallback_fetcher().fetch(request)

    def _primary_fetcher(self):
        if self._primary is None:
            material = load_session_material()
            policy = RuntimePolicy(
                execution_mode="local",
                live_hh_enabled=True,
                platform_risk_acknowledged=True,
            )
            self._primary = Phase10ExactFetcher(material, policy=policy)
        return self._primary

    def _fallback_fetcher(self) -> BrowserNativeExactFetcher:
        if self._fallback is None:
            self._fallback = self._fallback_factory()
        return self._fallback


def _parse_browser_exact_capture(
    request: ExactVacancyRequest,
    capture,
    *,
    retrieved_at: datetime,
) -> ExactFetchOutcome | BrowserExactFetchOutcome:
    attempts = 1
    status = int(capture.status_code)
    final_url = str(capture.final_url)
    parsed = urlparse(final_url)
    path = parsed.path.rstrip("/") or "/"

    if status == 401 or path in _TERMINAL_LOGIN_PATHS:
        return ExactFetchOutcome(None, FailureKind.SESSION_EXPIRED, attempts)
    if status == 429:
        return ExactFetchOutcome(None, FailureKind.RATE_LIMITED, attempts)
    if path in _TERMINAL_CHALLENGE_PATHS:
        return ExactFetchOutcome(None, FailureKind.SESSION_CHALLENGED, attempts)

    expected_host = (urlparse(request.exact_url).hostname or "").lower()
    if not _same_exact_identity(final_url, request=request, expected_host=expected_host):
        return ExactFetchOutcome(None, FailureKind.TRANSPORT_BROWSER_FAILED, attempts)
    if status not in {200, 403, 404, 410}:
        return ExactFetchOutcome(None, FailureKind.TRANSPORT_BROWSER_FAILED, attempts)

    document = capture.html
    rendered = _split_rendered_challenge_evidence(document)
    rendered_markers: tuple[str, ...] | None = None
    if rendered is not None:
        document, rendered_markers = rendered

    # A real rendered challenge wins over the product-level terminal classification.
    if rendered_markers:
        return ExactFetchOutcome(None, FailureKind.SESSION_CHALLENGED, attempts)

    if status in {200, 403} and _is_explicit_restricted_vacancy(document):
        return BrowserExactFetchOutcome(
            evidence=None,
            failure=None,
            attempts=attempts,
            terminal_observation=ExactTerminalObservation(
                vacancy_id=request.vacancy_id,
                exact_url=request.exact_url,
                vacancy_status=ExactVacancyStatus.ARCHIVED,
                observed_at=retrieved_at.astimezone(UTC),
                reason_code=_RESTRICTED_REASON,
            ),
        )

    if status == 403:
        return ExactFetchOutcome(None, FailureKind.SESSION_CHALLENGED, attempts)

    parsed_evidence, failure = _parse_exact_html(
        document,
        request=request,
        status_code=status,
        retrieved_at=retrieved_at.astimezone(UTC),
    )
    if (
        status == 200
        and failure is FailureKind.SESSION_CHALLENGED
        and rendered_markers == ()
        and not _structured_contains_challenge_marker(document)
    ):
        parsed_evidence, failure = _parse_exact_html(
            _mask_challenge_markers(document),
            request=request,
            status_code=status,
            retrieved_at=retrieved_at.astimezone(UTC),
        )

    if parsed_evidence is not None:
        if status in {404, 410} and parsed_evidence.vacancy_status not in {
            ExactVacancyStatus.ARCHIVED,
            ExactVacancyStatus.CLOSED,
        }:
            return ExactFetchOutcome(None, FailureKind.TRANSPORT_HTTP_FAILED, attempts)
        return ExactFetchOutcome(parsed_evidence, None, attempts)
    return ExactFetchOutcome(None, failure or FailureKind.PARSE_DRIFT, attempts)


def _is_explicit_restricted_vacancy(document: str) -> bool:
    # The three-marker conjunction is deliberately narrow and corresponds to HH's
    # explicit employer-restricted vacancy notice accepted by the product decision.
    parser = _VisibleTextParser()
    try:
        parser.feed(document)
        parser.close()
    except Exception:
        return False
    visible_text = " ".join(parser.text.lower().split())
    return all(marker in visible_text for marker in _VACANCY_ACCESS_DENIED_MARKERS)


def _structured_contains_challenge_marker(document: str) -> bool:
    segments = [match.group(0) for match in _INITIAL_STATE_TEMPLATE_RE.finditer(document)]
    segments.extend(match.group(0) for match in _JSONLD_SCRIPT_RE.finditer(document))
    lowered = " ".join(segments).lower()
    return any(marker in lowered for marker in STRONG_CHALLENGE_MARKERS)