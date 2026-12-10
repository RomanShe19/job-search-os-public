from __future__ import annotations

import hashlib
import hmac
import html
import json
import re
import secrets
import socket
import ssl
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
from urllib.request import Request

from hh_retrieval.bootstrap import SessionMaterial
from hh_retrieval.contracts import SessionState
from hh_retrieval.phase1 import (
    DEFAULT_TIMEOUT_SECONDS,
    _build_cookie_header,
    _build_validation_opener,
    _validate_timeout,
    _validated_material_host,
    _validated_request_headers,
    validate_session_once,
)
from hh_retrieval.runtime import RuntimePolicy, require_live_hh_allowed

CURL_INVENTORY_PROBE_CONTRACT_REF = "hh-web-curl-inventory-probe-v1"
INVENTORY_PATH = "/applicant/resumes"
MAX_SAMPLE_RESUMES = 3
MAX_AUTHENTICATED_GETS = 8
MAX_BODY_BYTES = 4 * 1024 * 1024
REPEATED_READ_DELAY_SECONDS = 2.0

_RESUME_PATH = re.compile(r"^/resume/([A-Za-z0-9_-]{8,128})/?$")
_INITIAL_STATE_TEMPLATE = re.compile(
    r"<template\b[^>]*\bid=[\"']HH-Lux-InitialState[\"'][^>]*>(.*?)</template\s*>",
    flags=re.IGNORECASE | re.DOTALL,
)
_LOGIN_PATHS = ("/account/login", "/account/signup")
_STRONG_CHALLENGE_MARKERS = (
    "ddos-guard",
    "ddos_g_",
    "captcha_key",
    "captchasid",
    "подтвердите, что вы не робот",
)
_AUTHENTICATED_INVENTORY_MARKERS = (
    "applicantresumes",
    "applicantresumesstatistics",
    "mainmenu_resumes",
)


class HHCurlInventoryProbeError(RuntimeError):
    """A bounded authenticated HH web probe stopped safely."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class HTTPResponse(Protocol):
    status: int

    def read(self, size: int = -1) -> bytes: ...

    def geturl(self) -> str: ...

    def close(self) -> None: ...


class HTTPTransport(Protocol):
    def open(self, request: Request, *, timeout: float) -> HTTPResponse: ...


class _ResumeHrefParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.hrefs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.casefold() != "a":
            return
        for name, value in attrs:
            if name.casefold() == "href" and value:
                self.hrefs.append(value)


@dataclass(frozen=True, slots=True)
class HHCurlProbeRead:
    status_code: int
    body_sha256: str
    initial_state_present: bool
    initial_state_sha256: str | None

    def as_dict(self) -> dict[str, object]:
        return {
            "status_code": self.status_code,
            "body_sha256": self.body_sha256,
            "initial_state_present": self.initial_state_present,
            "initial_state_sha256": self.initial_state_sha256,
        }


@dataclass(frozen=True, slots=True)
class HHCurlProbeResumeSample:
    resume_ref: str
    reads: tuple[HHCurlProbeRead, HHCurlProbeRead]

    def as_dict(self) -> dict[str, object]:
        first, second = self.reads
        return {
            "resume_ref": self.resume_ref,
            "reads": [first.as_dict(), second.as_dict()],
            "body_equal": first.body_sha256 == second.body_sha256,
            "initial_state_equal": first.initial_state_sha256 == second.initial_state_sha256,
        }


@dataclass(frozen=True, slots=True)
class HHCurlInventoryProbeReport:
    schema_version: int
    source_contract_ref: str
    state: str
    acquisition_mode: str
    host: str
    inventory_path: str
    discovered_resume_count: int
    sampled_resume_count: int
    authenticated_read_count: int
    http_methods: tuple[str, ...]
    external_write_count: int
    materialization_authority: bool
    version_identity_state: str
    samples: tuple[HHCurlProbeResumeSample, ...]

    def as_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "source_contract_ref": self.source_contract_ref,
            "state": self.state,
            "acquisition_mode": self.acquisition_mode,
            "host": self.host,
            "inventory_path": self.inventory_path,
            "discovered_resume_count": self.discovered_resume_count,
            "sampled_resume_count": self.sampled_resume_count,
            "authenticated_read_count": self.authenticated_read_count,
            "http_methods": list(self.http_methods),
            "external_write_count": self.external_write_count,
            "materialization_authority": self.materialization_authority,
            "version_identity_state": self.version_identity_state,
            "samples": [sample.as_dict() for sample in self.samples],
        }


class _BoundedApplicantGetClient:
    def __init__(
        self,
        material: SessionMaterial,
        *,
        policy: RuntimePolicy,
        timeout_seconds: float,
        opener: HTTPTransport,
    ) -> None:
        require_live_hh_allowed(policy)
        self._host = _validated_material_host(material.host)
        self._timeout = _validate_timeout(timeout_seconds)
        self._opener = opener
        headers = _validated_request_headers(material.headers)
        headers["Cookie"] = _build_cookie_header(material.cookies)
        headers.setdefault("accept", "text/html,application/xhtml+xml")
        headers.setdefault("user-agent", "Mozilla/5.0")
        self._headers = headers

    @property
    def host(self) -> str:
        return self._host

    def get(self, path: str) -> tuple[int, bytes]:
        _validate_allowed_path(path)
        request = Request(
            f"https://{self._host}{path}",
            headers=dict(self._headers),
            method="GET",
        )
        try:
            response = self._opener.open(request, timeout=self._timeout)
        except HTTPError as exc:
            try:
                status = int(exc.code)
                final_url = str(exc.geturl())
                location = exc.headers.get("Location") if exc.headers is not None else None
            finally:
                exc.close()
            _raise_for_http_failure(
                status,
                final_url=final_url,
                location=location,
                expected_host=self._host,
            )
            raise AssertionError("HTTP failure classifier returned unexpectedly")
        except (URLError, TimeoutError, OSError) as exc:
            raise HHCurlInventoryProbeError(_classify_transport_exception(exc)) from exc

        try:
            status = int(response.status)
            final_url = str(response.geturl())
            body = response.read(MAX_BODY_BYTES + 1)
        except (URLError, TimeoutError, OSError) as exc:
            raise HHCurlInventoryProbeError(_classify_transport_exception(exc)) from exc
        finally:
            response.close()

        _require_exact_same_host_response(
            status,
            final_url=final_url,
            expected_host=self._host,
            requested_path=path,
        )
        if len(body) > MAX_BODY_BYTES:
            raise HHCurlInventoryProbeError("RESPONSE_BODY_TOO_LARGE")
        return status, body


def run_hh_curl_inventory_probe(
    material: SessionMaterial,
    *,
    policy: RuntimePolicy,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    sample_limit: int = MAX_SAMPLE_RESUMES,
    opener: HTTPTransport | None = None,
    sleeper: Callable[[float], None] = time.sleep,
    run_key: bytes | None = None,
) -> HHCurlInventoryProbeReport:
    if type(sample_limit) is not int or sample_limit < 1 or sample_limit > MAX_SAMPLE_RESUMES:
        raise HHCurlInventoryProbeError("SAMPLE_LIMIT_INVALID")
    if run_key is not None and (not isinstance(run_key, bytes) or len(run_key) < 16):
        raise HHCurlInventoryProbeError("RUN_KEY_INVALID")

    transport = opener if opener is not None else _build_validation_opener()
    session_report = validate_session_once(
        material,
        policy=policy,
        timeout_seconds=timeout_seconds,
        opener=transport,
    )
    if session_report.state is not SessionState.READY:
        failure = session_report.failure.value if session_report.failure is not None else "UNKNOWN"
        raise HHCurlInventoryProbeError(f"SESSION_NOT_READY:{failure}")

    client = _BoundedApplicantGetClient(
        material,
        policy=policy,
        timeout_seconds=timeout_seconds,
        opener=transport,
    )
    request_count = 1
    _assert_request_budget(request_count)

    inventory_status, inventory_body = client.get(INVENTORY_PATH)
    request_count += 1
    _assert_request_budget(request_count)
    inventory_text = _decode_html(inventory_body)
    _require_authenticated_page(
        inventory_status,
        path=INVENTORY_PATH,
        body=inventory_text,
        require_inventory_marker=True,
    )

    resume_ids = _discover_resume_ids(inventory_text, expected_host=client.host)
    if not resume_ids:
        raise HHCurlInventoryProbeError("INVENTORY_RESUME_ID_NOT_FOUND")

    key = run_key if run_key is not None else secrets.token_bytes(32)
    samples: list[HHCurlProbeResumeSample] = []
    for resume_id in resume_ids[:sample_limit]:
        reads: list[HHCurlProbeRead] = []
        path = f"/resume/{resume_id}"
        for read_index in range(2):
            if read_index > 0:
                sleeper(REPEATED_READ_DELAY_SECONDS)
            status, body = client.get(path)
            request_count += 1
            _assert_request_budget(request_count)
            text = _decode_html(body)
            _require_authenticated_page(
                status,
                path=path,
                body=text,
                require_inventory_marker=False,
            )
            reads.append(_summarize_read(status, body=body, text=text))
        samples.append(
            HHCurlProbeResumeSample(
                resume_ref=_opaque_resume_ref(resume_id, key=key),
                reads=(reads[0], reads[1]),
            )
        )

    return HHCurlInventoryProbeReport(
        schema_version=1,
        source_contract_ref=CURL_INVENTORY_PROBE_CONTRACT_REF,
        state="PASS",
        acquisition_mode="USER_LOCAL_CURL_SESSION_GET_ONLY",
        host=client.host,
        inventory_path=INVENTORY_PATH,
        discovered_resume_count=len(resume_ids),
        sampled_resume_count=len(samples),
        authenticated_read_count=request_count,
        http_methods=("GET",),
        external_write_count=0,
        materialization_authority=False,
        version_identity_state="UNPROVEN",
        samples=tuple(samples),
    )


def stopped_safe_report(
    code: str,
    *,
    diagnostics: Mapping[str, object] | None = None,
) -> dict[str, object]:
    report: dict[str, object] = {
        "schema_version": 1,
        "source_contract_ref": CURL_INVENTORY_PROBE_CONTRACT_REF,
        "state": "STOPPED_SAFE",
        "acquisition_mode": "USER_LOCAL_CURL_SESSION_GET_ONLY",
        "error": code,
        "http_methods": ["GET"],
        "external_write_count": 0,
        "materialization_authority": False,
        "version_identity_state": "UNPROVEN",
    }
    if diagnostics is not None:
        report["sanitized_diagnostics"] = dict(diagnostics)
    return report


def _validate_allowed_path(path: str) -> None:
    if not isinstance(path, str) or not path.startswith("/"):
        raise HHCurlInventoryProbeError("REQUEST_PATH_INVALID")
    parsed = urlparse(path)
    if parsed.scheme or parsed.netloc or parsed.params or parsed.query or parsed.fragment:
        raise HHCurlInventoryProbeError("REQUEST_PATH_INVALID")
    if path == INVENTORY_PATH:
        return
    if _RESUME_PATH.fullmatch(path):
        return
    raise HHCurlInventoryProbeError("REQUEST_PATH_NOT_ALLOWLISTED")


def _raise_for_http_failure(
    status: int,
    *,
    final_url: str,
    expected_host: str,
    location: str | None = None,
) -> None:
    effective_url = urljoin(final_url, location) if location else final_url
    parsed = urlparse(effective_url)
    path = parsed.path.rstrip("/") or "/"
    if parsed.scheme.lower() != "https" or (parsed.hostname or "").lower() != expected_host:
        raise HHCurlInventoryProbeError("RESPONSE_LEFT_HH_HOST")
    if status in {301, 302, 303, 307, 308}:
        if path.startswith(_LOGIN_PATHS):
            raise HHCurlInventoryProbeError("SESSION_EXPIRED")
        raise HHCurlInventoryProbeError("REDIRECT_REJECTED")
    if status == 401:
        raise HHCurlInventoryProbeError("SESSION_INVALID")
    if status == 403:
        raise HHCurlInventoryProbeError("HTTP_403_CHALLENGE")
    if status == 429:
        raise HHCurlInventoryProbeError("RATE_LIMITED")
    raise HHCurlInventoryProbeError(f"HTTP_STATUS_{status}")


def _classify_transport_exception(exc: BaseException) -> str:
    reason: object = exc.reason if isinstance(exc, URLError) else exc
    if isinstance(reason, socket.gaierror):
        return "DNS_FAILED"
    if isinstance(reason, ssl.SSLError):
        return "TLS_FAILED"
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return "CONNECT_TIMEOUT"
    if isinstance(reason, ConnectionRefusedError):
        return "SOCKET_CONNECTION_REFUSED"
    if isinstance(reason, ConnectionResetError):
        return "SOCKET_CONNECTION_RESET"
    if isinstance(reason, OSError):
        return "SOCKET_CONNECT_FAILED"
    return "TRANSPORT_HTTP_FAILED"


def _require_exact_same_host_response(
    status: int,
    *,
    final_url: str,
    expected_host: str,
    requested_path: str,
) -> None:
    if status != 200:
        _raise_for_http_failure(status, final_url=final_url, expected_host=expected_host)
    parsed = urlparse(final_url)
    if parsed.scheme.lower() != "https" or (parsed.hostname or "").lower() != expected_host:
        raise HHCurlInventoryProbeError("RESPONSE_LEFT_HH_HOST")
    final_path = parsed.path.rstrip("/") or "/"
    expected_path = requested_path.rstrip("/") or "/"
    if final_path != expected_path:
        if final_path.startswith(_LOGIN_PATHS):
            raise HHCurlInventoryProbeError("SESSION_EXPIRED")
        raise HHCurlInventoryProbeError("RESPONSE_PATH_MISMATCH")


def _decode_html(body: bytes) -> str:
    try:
        return body.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise HHCurlInventoryProbeError("RESPONSE_NOT_UTF8") from exc


def _require_authenticated_page(
    status: int,
    *,
    path: str,
    body: str,
    require_inventory_marker: bool,
) -> None:
    if status != 200:
        raise HHCurlInventoryProbeError("UNEXPECTED_STATUS")
    lowered = body.casefold()
    if any(marker in lowered for marker in ('"/account/login"', "hh.ru/account/login")):
        raise HHCurlInventoryProbeError("SESSION_EXPIRED")

    has_initial_state = "hh-lux-initialstate" in lowered
    has_inventory_evidence = any(
        marker in lowered for marker in _AUTHENTICATED_INVENTORY_MARKERS
    )
    if has_initial_state and (not require_inventory_marker or has_inventory_evidence):
        if path != INVENTORY_PATH and _RESUME_PATH.fullmatch(path) is None:
            raise HHCurlInventoryProbeError("REQUEST_PATH_NOT_ALLOWLISTED")
        return

    if any(marker in lowered for marker in _STRONG_CHALLENGE_MARKERS):
        raise HHCurlInventoryProbeError("BODY_CHALLENGE_DETECTED")
    if not has_initial_state:
        raise HHCurlInventoryProbeError("AUTHENTICATED_SSR_MARKER_MISSING")
    raise HHCurlInventoryProbeError("INVENTORY_SSR_MARKER_MISSING")


def _discover_resume_ids(body: str, *, expected_host: str) -> tuple[str, ...]:
    discovered: set[str] = set()

    parser = _ResumeHrefParser()
    try:
        parser.feed(body)
        parser.close()
    except Exception as exc:
        raise HHCurlInventoryProbeError("INVENTORY_HTML_PARSE_FAILED") from exc
    for href in parser.hrefs:
        resume_id = _resume_id_from_url(href, expected_host=expected_host)
        if resume_id is not None:
            discovered.add(resume_id)

    initial_state = _extract_initial_state(body)
    if initial_state is not None:
        try:
            parsed = json.loads(initial_state)
        except json.JSONDecodeError as exc:
            raise HHCurlInventoryProbeError("INVENTORY_INITIAL_STATE_INVALID") from exc
        for value in _walk_strings(parsed):
            resume_id = _resume_id_from_url(value, expected_host=expected_host)
            if resume_id is not None:
                discovered.add(resume_id)

    return tuple(sorted(discovered))


def _resume_id_from_url(value: str, *, expected_host: str) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    parsed = urlparse(value)
    if parsed.username is not None or parsed.password is not None or parsed.fragment:
        return None
    if parsed.scheme or parsed.netloc:
        if parsed.scheme.lower() != "https" or (parsed.hostname or "").lower() != expected_host:
            return None
    elif not value.startswith("/"):
        return None
    path = parsed.path.rstrip("/") or "/"
    match = _RESUME_PATH.fullmatch(path)
    return match.group(1) if match is not None else None


def _walk_strings(value: object) -> Sequence[str]:
    found: list[str] = []
    stack: list[object] = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, str):
            found.append(current)
        elif isinstance(current, Mapping):
            stack.extend(current.values())
        elif isinstance(current, Sequence) and not isinstance(current, (str, bytes, bytearray)):
            stack.extend(current)
    return found


def _extract_initial_state(body: str) -> str | None:
    match = _INITIAL_STATE_TEMPLATE.search(body)
    if match is None:
        return None
    return html.unescape(match.group(1)).strip()


def _summarize_read(status: int, *, body: bytes, text: str) -> HHCurlProbeRead:
    initial_state = _extract_initial_state(text)
    initial_digest = None
    if initial_state is not None:
        initial_digest = "sha256:" + hashlib.sha256(initial_state.encode("utf-8")).hexdigest()
    return HHCurlProbeRead(
        status_code=status,
        body_sha256="sha256:" + hashlib.sha256(body).hexdigest(),
        initial_state_present=initial_state is not None,
        initial_state_sha256=initial_digest,
    )


def _opaque_resume_ref(resume_id: str, *, key: bytes) -> str:
    digest = hmac.new(key, resume_id.encode("utf-8"), hashlib.sha256).hexdigest()
    return "hmac-sha256:" + digest


def _assert_request_budget(count: int) -> None:
    if count > MAX_AUTHENTICATED_GETS:
        raise HHCurlInventoryProbeError("REQUEST_BUDGET_EXCEEDED")
