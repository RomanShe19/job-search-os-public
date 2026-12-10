from __future__ import annotations

import io
import math
from email.message import Message
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request

import pytest

from hh_retrieval.bootstrap import SessionMaterial, SessionInputKind, parse_session_input
from hh_retrieval.contracts import FailureKind, SessionState
from hh_retrieval.phase1 import (
    MAX_COOKIE_HEADER_CHARS,
    Phase1InputError,
    _NoRedirectHandler,
    _build_validation_opener,
    _load_local_secret,
    validate_session_once,
)
from hh_retrieval.runtime import LiveNetworkDenied, RuntimePolicy


AUTH_BODY = b'<template id="HH-Lux-InitialState">{"applicantResumes":[],"userStats":{}}</template>'


class FakeResponse:
    def __init__(self, *, status: int, url: str, body: bytes) -> None:
        self.status = status
        self._url = url
        self._body = io.BytesIO(body)
        self.closed = False

    def read(self, size: int = -1) -> bytes:
        return self._body.read(size)

    def geturl(self) -> str:
        return self._url

    def getcode(self) -> int:
        return self.status

    def close(self) -> None:
        self.closed = True


class FakeOpener:
    def __init__(self, outcome: FakeResponse | BaseException) -> None:
        self.outcome = outcome
        self.calls: list[tuple[Request, float]] = []

    def open(self, request: Request, *, timeout: float) -> FakeResponse:
        self.calls.append((request, timeout))
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


def live_policy() -> RuntimePolicy:
    return RuntimePolicy(
        execution_mode="local",
        live_hh_enabled=True,
        platform_risk_acknowledged=True,
    )


def test_validate_session_once_ready_and_sends_exactly_one_get() -> None:
    material = parse_session_input(
        "curl 'https://hh.ru/search/vacancy?text=project' "
        "-H 'User-Agent: Example Browser' "
        "-H 'Sec-Fetch-Dest: document' "
        "-H 'Sec-Fetch-Mode: navigate' "
        "-H 'Sec-Fetch-Site: same-origin' "
        "-H 'Sec-Fetch-User: ?1' "
        "-H 'Upgrade-Insecure-Requests: 1' "
        "-H 'Cookie: hhtoken=secret-token; _xsrf=secret-xsrf'"
    )
    response = FakeResponse(
        status=200,
        url="https://hh.ru/applicant/profile/me",
        body=AUTH_BODY,
    )
    opener = FakeOpener(response)

    report = validate_session_once(material, policy=live_policy(), opener=opener)

    assert report.state is SessionState.READY
    assert report.failure is None
    assert len(opener.calls) == 1
    request, timeout = opener.calls[0]
    assert request.get_method() == "GET"
    assert request.full_url == "https://hh.ru/applicant/profile/me"
    assert request.get_header("Cookie") == "hhtoken=secret-token; _xsrf=secret-xsrf"
    assert request.get_header("User-agent") == "Example Browser"
    assert request.get_header("Sec-fetch-dest") == "document"
    assert request.get_header("Sec-fetch-mode") == "navigate"
    assert request.get_header("Sec-fetch-site") == "same-origin"
    assert request.get_header("Sec-fetch-user") == "?1"
    assert request.get_header("Upgrade-insecure-requests") == "1"
    assert request.get_header("Authorization") is None
    assert timeout == 10.0
    assert response.closed is True
    assert "secret-token" not in str(report.as_dict())
    assert "secret-xsrf" not in str(report.as_dict())


def test_validate_session_once_requires_live_gate() -> None:
    material = parse_session_input("Cookie: hhtoken=abc")
    opener = FakeOpener(
        FakeResponse(status=200, url="https://hh.ru/applicant/profile/me", body=AUTH_BODY)
    )

    with pytest.raises(LiveNetworkDenied, match="Gate R0"):
        validate_session_once(
            material,
            policy=RuntimePolicy(live_hh_enabled=True, platform_risk_acknowledged=False),
            opener=opener,
        )

    assert opener.calls == []


def test_validate_session_once_classifies_transport_failure_without_exception_text() -> None:
    material = parse_session_input("Cookie: hhtoken=abc")
    opener = FakeOpener(URLError("secret-cookie=hhtoken-super-secret"))

    report = validate_session_once(material, policy=live_policy(), opener=opener)

    assert report.state is SessionState.UNKNOWN
    assert report.failure is FailureKind.TRANSPORT_HTTP_FAILED
    assert "super-secret" not in report.reason


def test_validate_session_once_classifies_403_as_challenge_and_closes_error_body() -> None:
    material = parse_session_input("Cookie: hhtoken=abc")
    body = io.BytesIO(b"CAPTCHA")
    error = HTTPError(
        "https://hh.ru/applicant/profile/me",
        403,
        "Forbidden",
        Message(),
        body,
    )

    report = validate_session_once(material, policy=live_policy(), opener=FakeOpener(error))

    assert report.state is SessionState.CHALLENGED
    assert report.failure is FailureKind.SESSION_CHALLENGED
    assert body.closed is True


def test_validation_200_login_body_is_expired_not_ready() -> None:
    material = parse_session_input("Cookie: hhtoken=abc")
    opener = FakeOpener(
        FakeResponse(
            status=200,
            url="https://hh.ru/applicant/profile/me",
            body='{"accountLogin":true,"next":"/account/login"}'.encode(),
        )
    )

    report = validate_session_once(material, policy=live_policy(), opener=opener)

    assert report.state is SessionState.EXPIRED
    assert report.failure is FailureKind.SESSION_EXPIRED


def test_validation_200_without_authenticated_marker_is_unknown_not_ready() -> None:
    material = parse_session_input("Cookie: hhtoken=abc")
    opener = FakeOpener(
        FakeResponse(
            status=200,
            url="https://hh.ru/applicant/profile/me",
            body=b"<html>generic page</html>",
        )
    )

    report = validate_session_once(material, policy=live_policy(), opener=opener)

    assert report.state is SessionState.UNKNOWN
    assert report.failure is None


def test_validation_redirect_to_login_is_expired_without_following_redirect() -> None:
    material = parse_session_input("Cookie: hhtoken=abc")
    headers = Message()
    headers["Location"] = "/account/login?backurl=%2Fapplicant%2Fprofile%2Fme"
    error = HTTPError(
        "https://hh.ru/applicant/profile/me",
        302,
        "Found",
        headers,
        io.BytesIO(b""),
    )
    opener = FakeOpener(error)

    report = validate_session_once(material, policy=live_policy(), opener=opener)

    assert report.state is SessionState.EXPIRED
    assert report.failure is FailureKind.SESSION_EXPIRED
    assert len(opener.calls) == 1


def test_redirect_to_expected_path_never_proves_ready_without_final_200() -> None:
    material = parse_session_input("Cookie: hhtoken=abc")
    headers = Message()
    headers["Location"] = "/applicant/profile/me?from=canonical"
    error = HTTPError(
        "https://hh.ru/applicant/profile/me",
        302,
        "Found",
        headers,
        io.BytesIO(b""),
    )

    report = validate_session_once(material, policy=live_policy(), opener=FakeOpener(error))

    assert report.state is SessionState.UNKNOWN
    assert report.failure is None


def test_validation_redirect_outside_original_host_fails_closed() -> None:
    material = parse_session_input("Cookie: hhtoken=abc")
    headers = Message()
    headers["Location"] = "https://evil.example/collect"
    error = HTTPError(
        "https://hh.ru/applicant/profile/me",
        302,
        "Found",
        headers,
        io.BytesIO(b""),
    )

    report = validate_session_once(material, policy=live_policy(), opener=FakeOpener(error))

    assert report.state is SessionState.UNKNOWN
    assert report.failure is FailureKind.TRANSPORT_HTTP_FAILED


def test_validation_redirect_to_authenticated_applicant_profile_is_not_unknown() -> None:
    material = parse_session_input("Cookie: hhtoken=abc")
    headers = Message()
    headers["Location"] = "/applicant/profile/me"
    error = HTTPError(
        "https://hh.ru/applicant/resumes",
        302,
        "Found",
        headers,
        io.BytesIO(b""),
    )

    report = validate_session_once(material, policy=live_policy(), opener=FakeOpener(error))

    assert report.state is SessionState.UNKNOWN
    assert report.failure is not FailureKind.TRANSPORT_HTTP_FAILED


def test_phase1_rejects_header_control_characters_before_network() -> None:
    material = SessionMaterial(
        host="hh.ru",
        source_kind=SessionInputKind.COOKIE_HEADER,
        cookies={"hhtoken": "abc\r\nX-Leak: yes"},
    )
    opener = FakeOpener(
        FakeResponse(status=200, url="https://hh.ru/applicant/profile/me", body=AUTH_BODY)
    )

    with pytest.raises(Phase1InputError, match="control characters"):
        validate_session_once(material, policy=live_policy(), opener=opener)

    assert opener.calls == []


def test_phase1_rejects_manual_cookie_delimiter_injection() -> None:
    material = SessionMaterial(
        host="hh.ru",
        source_kind=SessionInputKind.COOKIE_HEADER,
        cookies={"hhtoken": "abc; attacker=1"},
    )
    opener = FakeOpener(
        FakeResponse(status=200, url="https://hh.ru/applicant/profile/me", body=AUTH_BODY)
    )

    with pytest.raises(Phase1InputError, match="delimiter"):
        validate_session_once(material, policy=live_policy(), opener=opener)

    assert opener.calls == []


def test_phase1_drops_untrusted_manual_headers_before_network() -> None:
    material = SessionMaterial(
        host="hh.ru",
        source_kind=SessionInputKind.COOKIE_HEADER,
        cookies={"hhtoken": "abc"},
        headers={
            "Host": "evil.example",
            "Authorization": "Bearer secret",
            "X-Custom": "secret-value",
            "User-Agent": "Safe Browser",
        },
    )
    opener = FakeOpener(
        FakeResponse(status=200, url="https://hh.ru/applicant/profile/me", body=AUTH_BODY)
    )

    report = validate_session_once(material, policy=live_policy(), opener=opener)

    assert report.state is SessionState.READY
    request, _timeout = opener.calls[0]
    assert request.get_header("Host") is None
    assert request.get_header("Authorization") is None
    assert request.get_header("X-custom") is None
    assert request.get_header("User-agent") == "Safe Browser"


def test_phase1_rejects_oversized_cookie_header_before_network() -> None:
    material = SessionMaterial(
        host="hh.ru",
        source_kind=SessionInputKind.COOKIE_HEADER,
        cookies={"hhtoken": "x" * (MAX_COOKIE_HEADER_CHARS + 1)},
    )
    opener = FakeOpener(
        FakeResponse(status=200, url="https://hh.ru/applicant/profile/me", body=AUTH_BODY)
    )

    with pytest.raises(Phase1InputError, match="size limit"):
        validate_session_once(material, policy=live_policy(), opener=opener)

    assert opener.calls == []


@pytest.mark.parametrize("timeout", [0, -1, 30.1, 1000, math.inf, -math.inf, math.nan])
def test_phase1_rejects_unsafe_timeout(timeout: float) -> None:
    material = parse_session_input("Cookie: hhtoken=abc")
    opener = FakeOpener(
        FakeResponse(status=200, url="https://hh.ru/applicant/profile/me", body=AUTH_BODY)
    )

    with pytest.raises(Phase1InputError, match="timeout"):
        validate_session_once(
            material,
            policy=live_policy(),
            timeout_seconds=timeout,
            opener=opener,
        )
    assert opener.calls == []


def test_validation_opener_disables_ambient_proxies_and_redirects() -> None:
    opener = _build_validation_opener()
    proxy_handlers = [handler for handler in opener.handlers if isinstance(handler, ProxyHandler)]
    redirect_handlers = [
        handler for handler in opener.handlers if isinstance(handler, _NoRedirectHandler)
    ]

    # Passing ProxyHandler({}) suppresses urllib's default env-proxy handler; because the
    # empty handler has no open methods, build_opener does not retain it in .handlers.
    assert proxy_handlers == []
    assert len(redirect_handlers) == 1


def test_no_redirect_handler_never_creates_a_second_request() -> None:
    handler = _NoRedirectHandler()
    request = Request("https://hh.ru/applicant/profile/me", headers={"Cookie": "hhtoken=secret"})

    redirected = handler.redirect_request(
        request,
        io.BytesIO(b""),
        302,
        "Found",
        {"Location": "https://evil.example/"},
        "https://evil.example/",
    )

    assert redirected is None


class TtyInput(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_local_secret_loader_refuses_echoed_tty_stdin() -> None:
    with pytest.raises(Exception, match="Refusing echoed interactive stdin"):
        _load_local_secret(
            input_file=None,
            hidden_cookie_prompt=False,
            stdin=TtyInput("Cookie: hhtoken=secret"),
        )


def test_local_secret_loader_can_use_hidden_prompt_without_echo() -> None:
    value = _load_local_secret(
        input_file=None,
        hidden_cookie_prompt=True,
        stdin=TtyInput(),
        secret_prompt=lambda _prompt: "Cookie: hhtoken=secret",
    )

    assert value == "Cookie: hhtoken=secret"
