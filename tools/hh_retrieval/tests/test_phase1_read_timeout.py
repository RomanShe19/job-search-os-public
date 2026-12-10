from __future__ import annotations

from urllib.request import Request

from hh_retrieval.bootstrap import parse_session_input
from hh_retrieval.contracts import FailureKind, SessionState
from hh_retrieval.phase1 import validate_session_once
from hh_retrieval.runtime import RuntimePolicy


class TimeoutReadResponse:
    status = 200

    def __init__(self) -> None:
        self.closed = False

    def read(self, size: int = -1) -> bytes:
        raise TimeoutError("synthetic read timeout")

    def geturl(self) -> str:
        return "https://hh.ru/applicant/profile/me"

    def getcode(self) -> int:
        return self.status

    def close(self) -> None:
        self.closed = True


class TimeoutReadOpener:
    def __init__(self, response: TimeoutReadResponse) -> None:
        self.response = response
        self.calls: list[tuple[Request, float]] = []

    def open(self, request: Request, *, timeout: float) -> TimeoutReadResponse:
        self.calls.append((request, timeout))
        return self.response


def test_validate_session_once_classifies_read_timeout_as_transport_failure() -> None:
    material = parse_session_input("Cookie: hhtoken=abc")
    response = TimeoutReadResponse()
    opener = TimeoutReadOpener(response)
    policy = RuntimePolicy(
        execution_mode="local",
        live_hh_enabled=True,
        platform_risk_acknowledged=True,
    )

    report = validate_session_once(material, policy=policy, opener=opener)

    assert report.state is SessionState.UNKNOWN
    assert report.failure is FailureKind.TRANSPORT_HTTP_FAILED
    assert report.reason == "Bounded validation transport failed."
    assert len(opener.calls) == 1
    assert response.closed is True
