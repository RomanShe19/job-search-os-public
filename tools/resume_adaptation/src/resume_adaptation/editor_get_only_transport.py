from __future__ import annotations

import re
import threading
from http.server import ThreadingHTTPServer
from urllib.parse import parse_qsl, urlparse

from hh_retrieval.browser_extension_get_only import (
    ExtensionGetOnlyCaptureCoordinator,
    _ActiveGetOnlyRequest,
    _handler_factory,
    launch_dedicated_chrome_get_only,
)
from hh_retrieval.phase15_browser_spike import (
    BrowserCapture,
    BrowserSpikeInputError,
    BrowserSpikeTransportError,
    _validate_browser_url,
)
from hh_retrieval.phase15_extension_spike import (
    DEFAULT_CAPTURE_TIMEOUT_SECONDS,
    DEFAULT_LOOPBACK_HOST,
    DEFAULT_LOOPBACK_PORT,
    _validate_timeout,
)

_INVENTORY_PATH = "/applicant/profile/me"
_RESUME_CREATE_PATH = "/applicant/resumes/new"
_RESUME_CREATE_QUERY = frozenset(
    {
        ("hhtmFrom", "resume_profile_front"),
        ("hhtmFromLabel", "create_resume_header"),
    }
)
_RESUME_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
_ITEM_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_RESUME_DETAIL_RE = re.compile(r"^/resume/([A-Za-z0-9_-]{8,128})/?$")
_RESUME_EDITOR_RE = re.compile(
    r"^/resume/edit/([A-Za-z0-9_-]{8,128})/"
    r"(position|keySkills|about|certificate/[0-9]{1,6})/?$"
)
_PROFILE_EDITOR_RE = re.compile(
    r"^/profile/edit/(experience|primaryEducation|additionalEducation)/"
    r"([A-Za-z0-9_-]{1,128})/?$"
)


class EditorGetOnlyTargetError(BrowserSpikeInputError):
    """An editor GET target is outside the explicit M43 read-only boundary."""


class _ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True


def _query_pairs(query: str) -> tuple[tuple[str, str], ...]:
    try:
        return tuple(parse_qsl(query, keep_blank_values=True, strict_parsing=True))
    except ValueError as exc:
        raise EditorGetOnlyTargetError("Editor GET-only query is malformed.") from exc


def _profile_query_resume_id(query: str) -> str | None:
    pairs = _query_pairs(query)
    if len(pairs) != 1 or pairs[0][0] != "resumeFrom":
        return None
    value = pairs[0][1]
    return value if _RESUME_ID_RE.fullmatch(value) is not None else None


def classify_editor_get_only_target(url: str) -> tuple[str, str | None]:
    """Validate and classify one authorized HH GET-only observation target.

    The result contains a coarse target class and, for resume-scoped resources, the
    resume id only for in-memory controller use. Callers must not persist that id.
    """

    _validate_browser_url(url)
    parsed = urlparse(url)
    try:
        port = parsed.port
    except ValueError as exc:
        raise EditorGetOnlyTargetError("Editor GET-only port is invalid.") from exc
    if (
        parsed.scheme.casefold() != "https"
        or (parsed.hostname or "").casefold() != "hh.ru"
        or parsed.username is not None
        or parsed.password is not None
        or port not in {None, 443}
        or parsed.fragment
    ):
        raise EditorGetOnlyTargetError(
            "Editor GET-only target is outside the accepted HH host boundary."
        )

    if parsed.path == _INVENTORY_PATH and not parsed.query:
        return "INVENTORY", None

    if parsed.path == _RESUME_CREATE_PATH:
        pairs = _query_pairs(parsed.query)
        if len(pairs) == len(_RESUME_CREATE_QUERY) and frozenset(pairs) == _RESUME_CREATE_QUERY:
            return "RESUME_CREATE", None

    if parsed.path == "/profile/resume":
        pairs = _query_pairs(parsed.query)
        if len(pairs) == 1 and pairs[0][0] == "resume" and _RESUME_ID_RE.fullmatch(pairs[0][1]):
            return "RESUME_DRAFT", pairs[0][1]

    detail = _RESUME_DETAIL_RE.fullmatch(parsed.path)
    if detail is not None and not parsed.query:
        return "RESUME_DETAIL", detail.group(1)

    editor = _RESUME_EDITOR_RE.fullmatch(parsed.path)
    if editor is not None and not parsed.query:
        return "RESUME_EDITOR", editor.group(1)

    profile = _PROFILE_EDITOR_RE.fullmatch(parsed.path)
    if profile is not None:
        resume_id = _profile_query_resume_id(parsed.query)
        item_id = profile.group(2)
        if resume_id is not None and _ITEM_ID_RE.fullmatch(item_id) is not None:
            return "PROFILE_ITEM_EDITOR", resume_id

    raise EditorGetOnlyTargetError(
        "Editor GET-only target is outside the accepted M43 resume/editor boundary."
    )


def canonical_editor_target(url: str) -> tuple[str, tuple[tuple[str, str], ...]]:
    """Return the exact path/query identity after M43 target validation."""

    classify_editor_get_only_target(url)
    parsed = urlparse(url)
    path = parsed.path.rstrip("/") or "/"
    return path, _query_pairs(parsed.query)


class EditorGetOnlyCaptureCoordinator(ExtensionGetOnlyCaptureCoordinator):
    """M43 controller that can dispatch only the newly authorized editor GETs."""

    def begin_capture(self, desired_url: str) -> int:
        classify_editor_get_only_target(desired_url)
        with self._condition:
            if self._active is not None:
                raise BrowserSpikeTransportError(
                    "Browser-native editor GET-only capture already active."
                )
            request_id = self._next_request_id
            self._next_request_id += 1
            self._active = _ActiveGetOnlyRequest(request_id, desired_url, False)
            self._condition.notify_all()
            return request_id


class BrowserNativeEditorGetOnlyFetcher:
    """Explicit authenticated GET-only capture over the accepted M43 target set."""

    def __init__(
        self,
        *,
        host: str = DEFAULT_LOOPBACK_HOST,
        port: int = DEFAULT_LOOPBACK_PORT,
        timeout_seconds: float = DEFAULT_CAPTURE_TIMEOUT_SECONDS,
    ) -> None:
        if host != DEFAULT_LOOPBACK_HOST:
            raise BrowserSpikeInputError("Editor GET-only loopback host must be 127.0.0.1.")
        if isinstance(port, bool) or not isinstance(port, int) or not 1024 <= port <= 65535:
            raise BrowserSpikeInputError("Editor GET-only loopback port is outside allowed range.")
        self._timeout = _validate_timeout(timeout_seconds)
        self._coordinator = EditorGetOnlyCaptureCoordinator()
        handler = _handler_factory(self._coordinator, port)
        try:
            self._server = _ReusableThreadingHTTPServer((host, port), handler)
        except OSError as exc:
            raise BrowserSpikeTransportError(
                "Editor GET-only loopback port is unavailable."
            ) from exc
        self._server.daemon_threads = True
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="hh-browser-native-editor-get-only-loopback",
            daemon=True,
        )
        self._started = False

    def __enter__(self) -> BrowserNativeEditorGetOnlyFetcher:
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
            raise BrowserSpikeTransportError("Editor GET-only loopback controller is not running.")
        request_id = self._coordinator.begin_capture(url)
        return self._coordinator.wait_capture(request_id, self._timeout)

    def wait_extension_ready(
        self,
        *,
        extension_id: str,
        timeout_seconds: float = 10.0,
    ) -> None:
        if not self._started:
            raise BrowserSpikeTransportError("Editor GET-only loopback controller is not running.")
        self._coordinator.wait_extension_page_ready(
            expected_extension_id=extension_id,
            timeout_seconds=timeout_seconds,
        )

    def wait_extension_worker_ready(
        self,
        *,
        extension_id: str,
        timeout_seconds: float = 10.0,
    ) -> None:
        if not self._started:
            raise BrowserSpikeTransportError("Editor GET-only loopback controller is not running.")
        self._coordinator.wait_extension_worker_ready(
            expected_extension_id=extension_id,
            timeout_seconds=timeout_seconds,
        )


__all__ = [
    "BrowserNativeEditorGetOnlyFetcher",
    "EditorGetOnlyCaptureCoordinator",
    "EditorGetOnlyTargetError",
    "canonical_editor_target",
    "classify_editor_get_only_target",
    "launch_dedicated_chrome_get_only",
]
