from __future__ import annotations

from urllib.request import Request

import pytest

import hh_retrieval.phase9 as phase9
import hh_retrieval.phase9_cli as phase9_cli
from hh_retrieval.bootstrap import parse_session_input
from hh_retrieval.contracts import FailureKind, SearchRequest
from hh_retrieval.phase9_cli import Phase9TransportAClient
from hh_retrieval.runtime import CI_ENV_KEYS, RuntimePolicy


class ReadErrorResponse:
    status = 200

    def __init__(self, url: str, *, close_raises: bool = False) -> None:
        self._url = url
        self.close_raises = close_raises
        self.closed = False

    def read(self, size: int = -1) -> bytes:
        raise OSError("synthetic response read failure")

    def geturl(self) -> str:
        return self._url

    def close(self) -> None:
        self.closed = True
        if self.close_raises:
            raise OSError("synthetic close failure")


class QueueOpener:
    def __init__(self, *responses: ReadErrorResponse) -> None:
        self.responses = list(responses)
        self.calls: list[Request] = []

    def open(self, request: Request, *, timeout: float) -> ReadErrorResponse:
        self.calls.append(request)
        if not self.responses:
            raise AssertionError("unexpected extra request")
        return self.responses.pop(0)


def _policy() -> RuntimePolicy:
    return RuntimePolicy(
        execution_mode="local",
        live_hh_enabled=True,
        platform_risk_acknowledged=True,
    )


def _request() -> SearchRequest:
    url = (
        "https://hh.ru/search/vacancy?text=Project+Manager&area=1"
        "&work_format=REMOTE&order_by=publication_time&search_period=30"
        "&items_on_page=50&no_magic=true"
    )
    return SearchRequest(
        query_id="phase9-read-error",
        partition_id="moscow_accepted_formats",
        url=url,
        page_index=0,
    )


def _allow_synthetic_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    # The production CI guard must remain fail-closed. These tests use an injected
    # in-memory opener and deliberately clear CI markers only inside the test process
    # so the TransportAClient constructor can exercise response-read classification.
    for key in CI_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def test_response_read_oserror_is_bounded_transport_failure_not_uncaught_oserror(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _allow_synthetic_transport(monkeypatch)
    request = _request()
    first = ReadErrorResponse(request.url)
    second = ReadErrorResponse(request.url)
    opener = QueueOpener(first, second)
    sleeps: list[float] = []
    client = Phase9TransportAClient(
        parse_session_input("Cookie: hhtoken=synthetic"),
        policy=_policy(),
        opener=opener,
        sleeper=sleeps.append,
    )

    outcome = client.fetch(request)

    assert outcome.page.failure is FailureKind.TRANSPORT_HTTP_FAILED
    assert outcome.attempts == 2
    assert len(opener.calls) == 2
    assert sleeps == [2.0]
    assert first.closed and second.closed


def test_response_close_oserror_does_not_replace_classified_transport_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _allow_synthetic_transport(monkeypatch)
    request = _request()
    opener = QueueOpener(
        ReadErrorResponse(request.url, close_raises=True),
        ReadErrorResponse(request.url, close_raises=True),
    )
    client = Phase9TransportAClient(
        parse_session_input("Cookie: hhtoken=synthetic"),
        policy=_policy(),
        opener=opener,
        sleeper=lambda _seconds: None,
    )

    outcome = client.fetch(request)

    assert outcome.page.failure is FailureKind.TRANSPORT_HTTP_FAILED
    assert outcome.attempts == 2


def test_phase9_cli_routes_canonical_main_through_hardened_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_transport = phase9.TransportAClient
    observed_transport: list[object] = []

    def fake_phase9_main(argv: list[str] | None = None) -> int:
        observed_transport.append(phase9.TransportAClient)
        assert argv == ["preflight"]
        return 17

    monkeypatch.setattr(phase9, "main", fake_phase9_main)

    assert phase9_cli.main(["preflight"]) == 17
    assert observed_transport == [Phase9TransportAClient]
    assert phase9.TransportAClient is original_transport
