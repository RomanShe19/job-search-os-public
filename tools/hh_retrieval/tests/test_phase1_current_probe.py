from __future__ import annotations

import io
from urllib.request import Request

from hh_retrieval.bootstrap import parse_session_input
from hh_retrieval.contracts import SessionState
from hh_retrieval.phase1 import validate_session_once
from hh_retrieval.runtime import RuntimePolicy


_AUTH_BODY = (
    b'<template id="HH-Lux-InitialState">'
    b'{"applicantResumes":[],"userStats":{}}'
    b'</template>'
)


class _Response:
    status = 200

    def __init__(self) -> None:
        self._body = io.BytesIO(_AUTH_BODY)
        self.closed = False

    def read(self, size: int = -1) -> bytes:
        return self._body.read(size)

    def geturl(self) -> str:
        return "https://hh.ru/applicant/profile/me"

    def getcode(self) -> int:
        return self.status

    def close(self) -> None:
        self.closed = True


class _Opener:
    def __init__(self) -> None:
        self.response = _Response()
        self.calls: list[tuple[Request, float]] = []

    def open(self, request: Request, *, timeout: float) -> _Response:
        self.calls.append((request, timeout))
        return self.response


def test_phase1_uses_current_applicant_profile_probe_and_still_requires_authenticated_200() -> None:
    material = parse_session_input("Cookie: hhtoken=synthetic")
    opener = _Opener()
    policy = RuntimePolicy(
        execution_mode="local",
        live_hh_enabled=True,
        platform_risk_acknowledged=True,
    )

    report = validate_session_once(material, policy=policy, opener=opener)

    assert report.state is SessionState.READY
    assert len(opener.calls) == 1
    request, timeout = opener.calls[0]
    assert request.get_method() == "GET"
    assert request.full_url == "https://hh.ru/applicant/profile/me"
    assert timeout == 10.0
    assert opener.response.closed is True
