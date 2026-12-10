from __future__ import annotations

import io

import pytest

from hh_retrieval.bootstrap import SessionInputKind, SessionMaterial
from hh_retrieval.phase1 import (
    MAX_FORWARD_HEADER_CHARS,
    Phase1InputError,
    validate_session_once,
)
from hh_retrieval.runtime import RuntimePolicy


AUTH_BODY = b'<template id="HH-Lux-InitialState">{"applicantResumes":[]}</template>'


class FakeResponse:
    status = 200

    def __init__(self) -> None:
        self.body = io.BytesIO(AUTH_BODY)

    def read(self, size: int = -1) -> bytes:
        return self.body.read(size)

    def geturl(self) -> str:
        return "https://hh.ru/applicant/resumes"

    def getcode(self) -> int:
        return self.status

    def close(self) -> None:
        self.body.close()


class FakeOpener:
    def __init__(self) -> None:
        self.calls = 0

    def open(self, _request, *, timeout: float):
        self.calls += 1
        assert timeout > 0
        return FakeResponse()


def policy() -> RuntimePolicy:
    return RuntimePolicy(
        execution_mode="local",
        live_hh_enabled=True,
        platform_risk_acknowledged=True,
    )


def test_phase1_rejects_oversized_forwarded_headers_before_network() -> None:
    material = SessionMaterial(
        host="hh.ru",
        source_kind=SessionInputKind.COOKIE_HEADER,
        cookies={"hhtoken": "abc"},
        headers={"User-Agent": "x" * (MAX_FORWARD_HEADER_CHARS + 1)},
    )
    opener = FakeOpener()

    with pytest.raises(Phase1InputError, match="headers exceed"):
        validate_session_once(material, policy=policy(), opener=opener)

    assert opener.calls == 0


def test_phase1_rejects_non_string_cookie_values_before_network() -> None:
    material = SessionMaterial(
        host="hh.ru",
        source_kind=SessionInputKind.COOKIE_HEADER,
        cookies={"hhtoken": 123},  # type: ignore[dict-item]
    )
    opener = FakeOpener()

    with pytest.raises(Phase1InputError, match="must be strings"):
        validate_session_once(material, policy=policy(), opener=opener)

    assert opener.calls == 0
