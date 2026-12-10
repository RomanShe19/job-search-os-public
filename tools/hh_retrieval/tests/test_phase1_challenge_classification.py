from __future__ import annotations

import io

from hh_retrieval.bootstrap import parse_session_input
from hh_retrieval.contracts import FailureKind, SessionState
from hh_retrieval.phase1 import validate_session_once
from hh_retrieval.runtime import RuntimePolicy


class FakeResponse:
    status = 200

    def __init__(self, body: bytes) -> None:
        self._body = io.BytesIO(body)

    def read(self, size: int = -1) -> bytes:
        return self._body.read(size)

    def geturl(self) -> str:
        return "https://hh.ru/applicant/profile/me"

    def getcode(self) -> int:
        return self.status

    def close(self) -> None:
        self._body.close()


class FakeOpener:
    def __init__(self, body: bytes) -> None:
        self.body = body

    def open(self, _request, *, timeout: float) -> FakeResponse:
        assert timeout > 0
        return FakeResponse(self.body)


def _policy() -> RuntimePolicy:
    return RuntimePolicy(
        execution_mode="local",
        live_hh_enabled=True,
        platform_risk_acknowledged=True,
    )


def test_authenticated_200_with_incidental_generic_captcha_word_is_ready() -> None:
    body = (
        b'<template id="HH-Lux-InitialState">'
        b'{"applicantResumes":[],"assetText":"captcha helper loaded"}'
        b'</template>'
    )
    report = validate_session_once(
        parse_session_input("Cookie: hhtoken=abc"),
        policy=_policy(),
        opener=FakeOpener(body),
    )

    assert report.state is SessionState.READY
    assert report.failure is None


def test_200_strong_ddos_guard_marker_without_applicant_state_is_challenged() -> None:
    body = b"<html><script>window.ddos_guard='ddg1'</script></html>"
    report = validate_session_once(
        parse_session_input("Cookie: hhtoken=abc"),
        policy=_policy(),
        opener=FakeOpener(body),
    )

    assert report.state is SessionState.CHALLENGED
    assert report.failure is FailureKind.SESSION_CHALLENGED


def test_200_generic_captcha_word_without_applicant_state_is_unknown_not_challenged() -> None:
    body = b"<html><script>const captchaLabel='captcha';</script></html>"
    report = validate_session_once(
        parse_session_input("Cookie: hhtoken=abc"),
        policy=_policy(),
        opener=FakeOpener(body),
    )

    assert report.state is SessionState.UNKNOWN
    assert report.failure is None
