from __future__ import annotations

import io
import json
import socket
import ssl
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.request import Request

import pytest

from hh_retrieval.bootstrap import SessionInputKind, SessionMaterial
from hh_retrieval.runtime import RuntimePolicy
from resume_adaptation.hh_curl_inventory_probe import HHCurlInventoryProbeError
from resume_adaptation.hh_curl_inventory_probe_v2 import run_hh_curl_inventory_probe


@dataclass
class _FakeResponse:
    status: int
    url: str
    body: bytes

    def read(self, size: int = -1) -> bytes:
        return self.body if size < 0 else self.body[:size]

    def geturl(self) -> str:
        return self.url

    def close(self) -> None:
        return None


class _FakeTransport:
    def __init__(self, responses: dict[str, list[_FakeResponse | BaseException]]) -> None:
        self._responses = {url: list(items) for url, items in responses.items()}
        self.requests: list[Request] = []

    def open(self, request: Request, *, timeout: float) -> _FakeResponse:
        assert timeout > 0
        self.requests.append(request)
        queue = self._responses.get(request.full_url)
        if not queue:
            raise AssertionError(f"unexpected request: {request.full_url}")
        outcome = queue.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def _material() -> SessionMaterial:
    return SessionMaterial(
        host="hh.ru",
        source_kind=SessionInputKind.CURL,
        cookies={"hhtoken": "secret-cookie-value"},
        headers={"user-agent": "Mozilla/5.0"},
    )


def _policy() -> RuntimePolicy:
    return RuntimePolicy(
        execution_mode="local",
        live_hh_enabled=True,
        platform_risk_acknowledged=True,
    )


def _inventory_body(resume_id: str) -> bytes:
    state = json.dumps(
        {
            "applicantResumesStatistics": {},
            "links": [f"/resume/{resume_id}"],
        }
    )
    return (
        f'<html><template id="HH-Lux-InitialState">{state}</template>'
        f'<a href="/resume/{resume_id}">resume</a></html>'
    ).encode()


def _resume_body() -> bytes:
    return b'<html><template id="HH-Lux-InitialState">{"applicantResume":{}}</template></html>'


def test_v2_validates_on_inventory_surface_and_never_calls_profile_me() -> None:
    resume_id = "a1b2c3d4e5f6g7h8"
    inventory_url = "https://hh.ru/applicant/resumes"
    resume_url = f"https://hh.ru/resume/{resume_id}"
    transport = _FakeTransport(
        {
            inventory_url: [
                _FakeResponse(200, inventory_url, _inventory_body(resume_id)),
                _FakeResponse(200, inventory_url, _inventory_body(resume_id)),
            ],
            resume_url: [
                _FakeResponse(200, resume_url, _resume_body()),
                _FakeResponse(200, resume_url, _resume_body()),
            ],
        }
    )

    report = run_hh_curl_inventory_probe(
        _material(),
        policy=_policy(),
        sample_limit=1,
        opener=transport,
        sleeper=lambda _: None,
        run_key=b"0123456789abcdef0123456789abcdef",
    )

    assert report.authenticated_read_count == 4
    assert [request.full_url for request in transport.requests] == [
        inventory_url,
        inventory_url,
        resume_url,
        resume_url,
    ]
    assert all("/applicant/profile/me" not in request.full_url for request in transport.requests)
    assert all(request.get_method() == "GET" for request in transport.requests)


def test_v2_first_inventory_redirect_fails_closed_before_second_read() -> None:
    inventory_url = "https://hh.ru/applicant/resumes"
    headers = {"Location": "/account/login?backurl=%2Fapplicant%2Fresumes"}
    error = HTTPError(
        inventory_url,
        302,
        "Found",
        headers,
        io.BytesIO(b""),
    )
    transport = _FakeTransport({inventory_url: [error]})

    with pytest.raises(
        HHCurlInventoryProbeError,
        match="INVENTORY_VALIDATION:SESSION_EXPIRED",
    ):
        run_hh_curl_inventory_probe(
            _material(),
            policy=_policy(),
            sample_limit=1,
            opener=transport,
            sleeper=lambda _: None,
        )

    assert len(transport.requests) == 1


def test_v2_first_inventory_403_reports_stage_and_status_class() -> None:
    inventory_url = "https://hh.ru/applicant/resumes"
    error = HTTPError(inventory_url, 403, "Forbidden", {}, io.BytesIO(b""))
    transport = _FakeTransport({inventory_url: [error]})

    with pytest.raises(
        HHCurlInventoryProbeError,
        match="INVENTORY_VALIDATION:HTTP_403_CHALLENGE",
    ):
        run_hh_curl_inventory_probe(
            _material(),
            policy=_policy(),
            sample_limit=1,
            opener=transport,
            sleeper=lambda _: None,
        )


@pytest.mark.parametrize(
    ("failure", "expected_code"),
    [
        (URLError(socket.gaierror()), "DNS_FAILED"),
        (URLError(ssl.SSLError()), "TLS_FAILED"),
        (URLError(TimeoutError()), "CONNECT_TIMEOUT"),
        (URLError(ConnectionRefusedError()), "SOCKET_CONNECTION_REFUSED"),
        (URLError(ConnectionResetError()), "SOCKET_CONNECTION_RESET"),
        (URLError(OSError()), "SOCKET_CONNECT_FAILED"),
    ],
)
def test_v2_transport_failures_have_sanitized_root_cause_codes(
    failure: BaseException,
    expected_code: str,
) -> None:
    inventory_url = "https://hh.ru/applicant/resumes"
    transport = _FakeTransport({inventory_url: [failure]})

    with pytest.raises(HHCurlInventoryProbeError, match=expected_code):
        run_hh_curl_inventory_probe(
            _material(),
            policy=_policy(),
            sample_limit=1,
            opener=transport,
            sleeper=lambda _: None,
        )


def test_v2_unclassified_http_status_preserves_safe_numeric_code() -> None:
    inventory_url = "https://hh.ru/applicant/resumes"
    error = HTTPError(inventory_url, 503, "Unavailable", {}, io.BytesIO(b""))
    transport = _FakeTransport({inventory_url: [error]})

    with pytest.raises(HHCurlInventoryProbeError, match="HTTP_STATUS_503"):
        run_hh_curl_inventory_probe(
            _material(),
            policy=_policy(),
            sample_limit=1,
            opener=transport,
            sleeper=lambda _: None,
        )
