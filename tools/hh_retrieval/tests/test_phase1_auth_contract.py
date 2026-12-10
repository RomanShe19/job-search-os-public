from __future__ import annotations

import io

from hh_retrieval.bootstrap import SessionInputKind, SessionMaterial
from hh_retrieval.contracts import SessionState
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


def policy() -> RuntimePolicy:
    return RuntimePolicy(
        execution_mode="local",
        live_hh_enabled=True,
        platform_risk_acknowledged=True,
    )


def material() -> SessionMaterial:
    return SessionMaterial(
        host="hh.ru",
        source_kind=SessionInputKind.COOKIE_HEADER,
        cookies={"hhtoken": "synthetic"},
    )


def test_user_stats_without_applicant_ssr_does_not_prove_authenticated_state() -> None:
    body = b'<template id="HH-Lux-InitialState">{"userStats":{}}</template>'

    report = validate_session_once(material(), policy=policy(), opener=FakeOpener(body))

    assert report.state is SessionState.UNKNOWN


def test_authenticated_marker_after_legacy_128k_boundary_is_still_observed() -> None:
    padding = b"x" * (160 * 1024)
    body = padding + b'<template id="HH-Lux-InitialState">{"applicantResumes":[]}</template>'

    report = validate_session_once(material(), policy=policy(), opener=FakeOpener(body))

    assert report.state is SessionState.READY
