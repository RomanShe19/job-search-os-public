from __future__ import annotations

from dataclasses import dataclass
from urllib.request import Request

import pytest

from hh_retrieval.bootstrap import SessionInputKind, SessionMaterial
from hh_retrieval.runtime import RuntimePolicy
from resume_adaptation.hh_curl_inventory_probe import (
    MAX_BODY_BYTES,
    HHCurlInventoryProbeError,
    run_hh_curl_inventory_probe,
)


@dataclass
class _Response:
    status: int
    url: str
    body: bytes

    def read(self, size: int = -1) -> bytes:
        return self.body if size < 0 else self.body[:size]

    def geturl(self) -> str:
        return self.url

    def close(self) -> None:
        return None


class _Transport:
    def __init__(self, responses: dict[str, list[_Response]]) -> None:
        self._responses = {key: list(value) for key, value in responses.items()}

    def open(self, request: Request, *, timeout: float) -> _Response:
        assert timeout > 0
        return self._responses[request.full_url].pop(0)


def _material() -> SessionMaterial:
    return SessionMaterial(
        host="hh.ru",
        source_kind=SessionInputKind.CURL,
        cookies={"hhtoken": "secret"},
        headers={"user-agent": "Mozilla/5.0"},
    )


def _policy() -> RuntimePolicy:
    return RuntimePolicy(
        execution_mode="local",
        live_hh_enabled=True,
        platform_risk_acknowledged=True,
    )


def _validation() -> _Response:
    body = '<template id="HH-Lux-InitialState">{"applicantResumes":[]}</template>'.encode()
    return _Response(200, "https://hh.ru/applicant/profile/me", body)


def test_probe_rejects_response_that_leaves_exact_session_host() -> None:
    inventory = (
        '<template id="HH-Lux-InitialState">'
        '{"applicantResumes":["/resume/abcdef0123456789"]}'
        "</template>"
    ).encode()
    transport = _Transport(
        {
            "https://hh.ru/applicant/profile/me": [_validation()],
            "https://hh.ru/applicant/resumes": [
                _Response(200, "https://evil.example/applicant/resumes", inventory)
            ],
        }
    )

    with pytest.raises(HHCurlInventoryProbeError, match="RESPONSE_LEFT_HH_HOST"):
        run_hh_curl_inventory_probe(
            _material(),
            policy=_policy(),
            opener=transport,
            sleeper=lambda _: None,
        )


def test_probe_rejects_authenticated_body_over_hard_size_cap() -> None:
    oversized = b"x" * (MAX_BODY_BYTES + 1)
    transport = _Transport(
        {
            "https://hh.ru/applicant/profile/me": [_validation()],
            "https://hh.ru/applicant/resumes": [
                _Response(200, "https://hh.ru/applicant/resumes", oversized)
            ],
        }
    )

    with pytest.raises(HHCurlInventoryProbeError, match="RESPONSE_BODY_TOO_LARGE"):
        run_hh_curl_inventory_probe(
            _material(),
            policy=_policy(),
            opener=transport,
            sleeper=lambda _: None,
        )
