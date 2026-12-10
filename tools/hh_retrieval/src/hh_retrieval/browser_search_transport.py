from __future__ import annotations

import json
import os
import re
import subprocess
import time
from collections.abc import Callable
from html.parser import HTMLParser
from pathlib import Path

from .runtime_paths import default_state_root

from .contracts import FailureKind, PageCompletion, ParsedSearchPage, SearchRequest, TransportResponse
from .phase2 import INITIAL_STATE_ID, STRONG_CHALLENGE_MARKERS, parse_search_response
from .phase3 import TransportAFetchOutcome
from .phase15_browser_spike import (
    BrowserSpikeError,
    BrowserSpikeInputError,
    BrowserSpikeTransportError,
    require_browser_spike_local,
)
from .phase15_extension_spike import BrowserNativeExtensionNavigator

_BROWSER_START_URL = "https://hh.ru/applicant/profile/me"
_DEFAULT_PROFILE_PARTS = ("JobSearchOS", "hh_phase15", "chrome-cdp-profile")
_BROWSER_SETTLE_RETRY_SECONDS = 2.0
_HIDDEN_TAGS = {"script", "style", "template", "noscript"}
_INITIAL_STATE_TEMPLATE_RE = re.compile(
    rf"<template\b[^>]*\bid=[\"']{re.escape(INITIAL_STATE_ID)}[\"'][^>]*>.*?</template\s*>",
    flags=re.IGNORECASE | re.DOTALL,
)
_RENDERED_CHALLENGE_EVIDENCE_PREFIX = "<!--JOB_SEARCH_OS_RENDERED_CHALLENGE_V1:"
_RENDERED_CHALLENGE_EVIDENCE_SUFFIX = "-->"
_MAX_RENDERED_CHALLENGE_EVIDENCE_BYTES = 1024


class BrowserSearchTransportError(RuntimeError):
    """Raised when the visible user-local browser fallback cannot be started safely."""


class _VisibleTextParser(HTMLParser):
    """Legacy conservative fallback when browser-rendered evidence is unavailable."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._hidden_depth = 0
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, _attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in _HIDDEN_TAGS:
            self._hidden_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in _HIDDEN_TAGS and self._hidden_depth > 0:
            self._hidden_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._hidden_depth == 0:
            self._parts.append(data)

    @property
    def text(self) -> str:
        return " ".join(self._parts)


class BrowserNativeSearchFetcher:
    """Fetch HH search pages through the existing visible browser-native extension boundary.

    Raw HTML remains in memory and is immediately handed to the canonical search parser.
    Chrome is never driven through CDP/WebDriver and no anti-detection behavior is added.

    A browser document that returned HTTP 200 but is classified as SESSION_CHALLENGED by
    the parser is captured once more after a short bounded settle delay. This addresses
    the empirically observed SPA/browser timing window without retrying an actual HTTP
    403 challenge or adding any bypass behavior.

    The browser extension appends bounded rendered-text challenge evidence after the
    serialized document. When that evidence is valid and reports no rendered marker,
    challenge-library strings outside the exact HH-Lux-InitialState template may be
    masked before a second canonical-parser pass. Structured search data is never
    rewritten. Missing or malformed browser evidence falls back to the prior conservative
    DOM-text classifier instead of weakening fail-closed behavior.
    """

    def __init__(
        self,
        *,
        navigator_factory: Callable[[], BrowserNativeExtensionNavigator] = BrowserNativeExtensionNavigator,
        chrome_launcher: Callable[[], None] | None = None,
        sleeper: Callable[[float], None] = time.sleep,
        settle_retry_seconds: float = _BROWSER_SETTLE_RETRY_SECONDS,
    ) -> None:
        self._navigator_factory = navigator_factory
        self._chrome_launcher = chrome_launcher or _launch_dedicated_chrome
        self._sleeper = sleeper
        self._settle_retry_seconds = float(settle_retry_seconds)
        if not 0 <= self._settle_retry_seconds <= 10:
            raise ValueError("Browser settle retry must be between 0 and 10 seconds.")
        self._navigator: BrowserNativeExtensionNavigator | None = None

    def _ensure_started(self) -> BrowserNativeExtensionNavigator:
        if self._navigator is not None:
            return self._navigator
        require_browser_spike_local()
        navigator = self._navigator_factory()
        try:
            navigator.__enter__()
            self._chrome_launcher()
        except Exception:
            try:
                navigator.__exit__(None, None, None)
            finally:
                raise
        self._navigator = navigator
        return navigator

    def fetch(self, request: SearchRequest) -> TransportAFetchOutcome:
        try:
            already_started = self._navigator is not None
            navigator = self._ensure_started()
            if already_started:
                _launch_vps_starter_for_next_capture()
            capture = navigator.capture(request.url)
        except (
            BrowserSearchTransportError,
            BrowserSpikeError,
            BrowserSpikeInputError,
            BrowserSpikeTransportError,
            OSError,
        ):
            return TransportAFetchOutcome(_failed_page(request, FailureKind.TRANSPORT_BROWSER_FAILED), 1)

        page = _parse_rendered_capture(request, capture)
        attempts = 1
        if (
            capture.status_code == 200
            and page.failure is FailureKind.SESSION_CHALLENGED
            and self._settle_retry_seconds > 0
        ):
            self._sleeper(self._settle_retry_seconds)
            try:
                _launch_vps_starter_for_next_capture()
                settled = navigator.capture(request.url)
            except (
                BrowserSearchTransportError,
                BrowserSpikeError,
                BrowserSpikeInputError,
                BrowserSpikeTransportError,
                OSError,
            ):
                return TransportAFetchOutcome(
                    _failed_page(request, FailureKind.TRANSPORT_BROWSER_FAILED),
                    2,
                )
            attempts = 2
            page = _parse_rendered_capture(request, settled)

        return TransportAFetchOutcome(page, attempts)

    def close(self) -> None:
        navigator = self._navigator
        self._navigator = None
        if navigator is not None:
            navigator.__exit__(None, None, None)


class HybridSearchFetcher:
    """Use Transport A until HH challenges it, then stay on visible browser transport.

    The switch is deliberately sticky for the logical retrieval continuation because
    Transport A's safety circuit is already open after SESSION_CHALLENGED.
    """

    def __init__(
        self,
        primary,
        *,
        fallback_factory: Callable[[], BrowserNativeSearchFetcher] = BrowserNativeSearchFetcher,
    ) -> None:
        self._primary = primary
        self._fallback_factory = fallback_factory
        self._fallback: BrowserNativeSearchFetcher | None = None
        self._browser_active = False

    @property
    def browser_active(self) -> bool:
        return self._browser_active

    def fetch(self, request: SearchRequest) -> TransportAFetchOutcome:
        if self._browser_active:
            return self._fallback_fetcher().fetch(request)
        outcome = self._primary.fetch(request)
        if outcome.page.failure is not FailureKind.SESSION_CHALLENGED:
            return outcome
        self._browser_active = True
        return self._fallback_fetcher().fetch(request)

    def close(self) -> None:
        if self._fallback is not None:
            self._fallback.close()

    def _fallback_fetcher(self) -> BrowserNativeSearchFetcher:
        if self._fallback is None:
            self._fallback = self._fallback_factory()
        return self._fallback


def _parse_rendered_capture(request: SearchRequest, capture) -> ParsedSearchPage:
    page = _parse_capture(request, capture)
    if capture.status_code != 200 or page.failure is not FailureKind.SESSION_CHALLENGED:
        return page

    evidence = _split_rendered_challenge_evidence(capture.html)
    if evidence is None:
        if _has_visible_challenge_marker(capture.html):
            return page
        document = capture.html
    else:
        document, rendered_markers = evidence
        if rendered_markers:
            return page

    masked = _mask_hidden_challenge_markers_preserving_initial_state(document)
    return parse_search_response(
        TransportResponse(
            request=request,
            status_code=capture.status_code,
            body=masked,
            final_url=capture.final_url,
        ),
        transport="transport_b",
    )


def _split_rendered_challenge_evidence(document: str) -> tuple[str, tuple[str, ...]] | None:
    stripped = document.rstrip()
    if not stripped.endswith(_RENDERED_CHALLENGE_EVIDENCE_SUFFIX):
        return None
    start = stripped.rfind(_RENDERED_CHALLENGE_EVIDENCE_PREFIX)
    if start < 0:
        return None

    base = stripped[:start].rstrip()
    if not base.lower().endswith("</html>"):
        return None

    payload_text = stripped[
        start + len(_RENDERED_CHALLENGE_EVIDENCE_PREFIX) : -len(_RENDERED_CHALLENGE_EVIDENCE_SUFFIX)
    ]
    if len(payload_text.encode("utf-8")) > _MAX_RENDERED_CHALLENGE_EVIDENCE_BYTES:
        return None
    try:
        payload = json.loads(payload_text)
    except (json.JSONDecodeError, TypeError, ValueError, RecursionError):
        return None
    if not isinstance(payload, dict) or set(payload) != {"version", "markers"}:
        return None
    version = payload.get("version")
    markers = payload.get("markers")
    if type(version) is not int or version != 1 or not isinstance(markers, list):
        return None

    allowed = set(STRONG_CHALLENGE_MARKERS)
    normalized: list[str] = []
    for marker in markers:
        if not isinstance(marker, str) or marker not in allowed or marker in normalized:
            return None
        normalized.append(marker)
    return base, tuple(normalized)


def _has_visible_challenge_marker(document: str) -> bool:
    parser = _VisibleTextParser()
    try:
        parser.feed(document)
        parser.close()
    except Exception:
        return True
    lowered = parser.text.lower()
    return any(marker in lowered for marker in STRONG_CHALLENGE_MARKERS)


def _mask_hidden_challenge_markers_preserving_initial_state(document: str) -> str:
    match = _INITIAL_STATE_TEMPLATE_RE.search(document)
    if match is None:
        return _mask_challenge_markers(document)
    return (
        _mask_challenge_markers(document[: match.start()])
        + match.group(0)
        + _mask_challenge_markers(document[match.end() :])
    )


def _mask_challenge_markers(document: str) -> str:
    masked = document
    for marker in STRONG_CHALLENGE_MARKERS:
        masked = re.sub(re.escape(marker), "browser-hidden-marker", masked, flags=re.IGNORECASE)
    return masked


def _parse_capture(request: SearchRequest, capture) -> ParsedSearchPage:
    return parse_search_response(
        TransportResponse(
            request=request,
            status_code=capture.status_code,
            body=capture.html,
            final_url=capture.final_url,
        ),
        transport="transport_b",
    )


def _launch_dedicated_chrome() -> None:
    from .vps_extension_launcher import (
        VpsLauncherRefused,
        launch_vps_phase15_browser,
        vps_chromium_opted_in,
    )

    try:
        if vps_chromium_opted_in():
            launch_vps_phase15_browser()
            return
    except VpsLauncherRefused as exc:
        raise BrowserSearchTransportError(str(exc)) from exc
    if os.name != "nt":
        raise BrowserSearchTransportError("Browser-native HH search fallback requires Windows.")
    local_app_data = str(default_state_root().parent)
    chrome = _find_chrome_executable(local_app_data)
    profile = default_state_root().joinpath(*_DEFAULT_PROFILE_PARTS[1:])
    profile.mkdir(parents=True, exist_ok=True)
    if profile.is_symlink():
        raise BrowserSearchTransportError("Dedicated Chrome profile must not be a symbolic link.")
    args = [
        str(chrome),
        f"--user-data-dir={profile.resolve(strict=True)}",
        "--no-first-run",
        "--no-default-browser-check",
        _BROWSER_START_URL,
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
        raise BrowserSearchTransportError("Could not start the dedicated visible Chrome profile.") from exc


def _launch_vps_starter_for_next_capture() -> None:
    """Replenish the extension-owned starter tab after an accepted capture closed it."""
    from .vps_extension_launcher import (
        VpsLauncherRefused,
        launch_vps_phase15_browser,
        vps_chromium_opted_in,
    )

    try:
        if vps_chromium_opted_in():
            launch_vps_phase15_browser()
    except VpsLauncherRefused as exc:
        raise BrowserSearchTransportError(str(exc)) from exc


def _find_chrome_executable(local_app_data: str) -> Path:
    candidates: list[Path] = []
    for key in ("ProgramFiles", "ProgramFiles(x86)"):
        value = os.environ.get(key)
        if value:
            candidates.append(Path(value) / "Google" / "Chrome" / "Application" / "chrome.exe")
    candidates.append(Path(local_app_data) / "Google" / "Chrome" / "Application" / "chrome.exe")
    for candidate in candidates:
        if candidate.is_file() and not candidate.is_symlink():
            return candidate.resolve(strict=True)
    raise BrowserSearchTransportError("Google Chrome executable was not found.")


def _failed_page(request: SearchRequest, failure: FailureKind) -> ParsedSearchPage:
    return ParsedSearchPage(
        request=request,
        cards=(),
        completion=PageCompletion.FAILED,
        failure=failure,
    )
