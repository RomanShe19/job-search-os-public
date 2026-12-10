from __future__ import annotations

import io
import json
from email.message import Message
from urllib.error import HTTPError, URLError
from urllib.request import Request

import pytest

from hh_retrieval.bootstrap import parse_session_input
from hh_retrieval.contracts import FailureKind, SearchRequest
from hh_retrieval.phase3 import (
    MAX_RAW_HTML_BYTES,
    Phase3InputError,
    Phase3SmokeState,
    TransportAClient,
    build_page_url,
    run_transport_a_smoke,
)
from hh_retrieval.runtime import RuntimePolicy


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

    def close(self) -> None:
        self.closed = True


class QueueOpener:
    def __init__(self, *outcomes: FakeResponse | BaseException) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[tuple[Request, float]] = []

    def open(self, request: Request, *, timeout: float) -> FakeResponse:
        self.calls.append((request, timeout))
        if not self.outcomes:
            raise AssertionError("unexpected extra HTTP request")
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def live_policy() -> RuntimePolicy:
    return RuntimePolicy(
        execution_mode="local",
        live_hh_enabled=True,
        platform_risk_acknowledged=True,
    )


def material():
    return parse_session_input("Cookie: hhtoken=super-secret; _xsrf=also-secret")


def search_url(page: int = 0) -> str:
    suffix = "" if page == 0 else f"?page={page}"
    return "https://hh.ru/vacancies/project_manager" + suffix


def html_for_ids(*ids: int) -> bytes:
    cards = [
        {
            "vacancyId": vacancy_id,
            "name": f"Project Manager {vacancy_id}",
            "company": {"id": vacancy_id + 1000, "visibleName": "Example"},
            "area": {"name": "Москва"},
            "links": {"desktop": f"https://hh.ru/vacancy/{vacancy_id}"},
        }
        for vacancy_id in ids
    ]
    payload = json.dumps({"vacancySearchResult": {"vacancies": cards}})
    return f'<template id="HH-Lux-InitialState">{payload}</template>'.encode()


def http_error(
    status: int,
    *,
    url: str | None = None,
    location: str | None = None,
    body: bytes = b"",
) -> HTTPError:
    headers = Message()
    if location is not None:
        headers["Location"] = location
    return HTTPError(
        url or search_url(),
        status,
        "synthetic",
        headers,
        io.BytesIO(body),
    )


def test_build_page_url_replaces_existing_page_and_preserves_other_query_values() -> None:
    base = "https://hh.ru/vacancies/project_manager?page=99&search_session_id=opaque&x=1&x=2"
    assert build_page_url(base, 0) == (
        "https://hh.ru/vacancies/project_manager?search_session_id=opaque&x=1&x=2"
    )
    assert build_page_url(base, 1).endswith("search_session_id=opaque&x=1&x=2&page=1")
    assert build_page_url(base, 2).endswith("search_session_id=opaque&x=1&x=2&page=2")


def test_three_distinct_pages_pass_and_report_is_secret_free() -> None:
    opener = QueueOpener(
        FakeResponse(status=200, url=search_url(0), body=html_for_ids(1, 2, 3)),
        FakeResponse(status=200, url=search_url(1), body=html_for_ids(4, 5, 6)),
        FakeResponse(status=200, url=search_url(2), body=html_for_ids(7, 8, 9)),
    )
    sleeps: list[float] = []

    report = run_transport_a_smoke(
        material(),
        base_url="https://hh.ru/vacancies/project_manager?search_session_id=do-not-echo",
        query_id="phase3-smoke",
        partition_id="moscow",
        policy=live_policy(),
        opener=opener,
        sleeper=sleeps.append,
    )

    assert report.state is Phase3SmokeState.PASS
    assert report.passed is True
    assert report.pages_completed == 3
    assert [page.card_count for page in report.pages] == [3, 3, 3]
    assert len(opener.calls) == 3
    assert sleeps == [2.0, 2.0]
    text = json.dumps(report.as_dict())
    assert "super-secret" not in text
    assert "also-secret" not in text
    assert "do-not-echo" not in text
    assert "Cookie" not in text
    for request, _timeout in opener.calls:
        assert request.get_header("Cookie") == "hhtoken=super-secret; _xsrf=also-secret"
        assert request.get_method() == "GET"


def test_http_403_opens_circuit_and_is_never_retried() -> None:
    opener = QueueOpener(
        http_error(403),
        FakeResponse(status=200, url=search_url(), body=html_for_ids(1)),
    )
    sleeps: list[float] = []

    report = run_transport_a_smoke(
        material(),
        base_url=search_url(),
        query_id="phase3-smoke",
        partition_id="moscow",
        policy=live_policy(),
        opener=opener,
        sleeper=sleeps.append,
    )

    assert report.state is Phase3SmokeState.FAILED
    assert report.stop_failure == FailureKind.SESSION_CHALLENGED.value
    assert report.circuit_open is True
    assert report.circuit_failure == FailureKind.SESSION_CHALLENGED.value
    assert len(opener.calls) == 1
    assert sleeps == []


def test_http_429_opens_circuit_and_is_never_retried() -> None:
    opener = QueueOpener(
        http_error(429),
        FakeResponse(status=200, url=search_url(), body=html_for_ids(1)),
    )

    report = run_transport_a_smoke(
        material(),
        base_url=search_url(),
        query_id="phase3-smoke",
        partition_id="moscow",
        policy=live_policy(),
        opener=opener,
        sleeper=lambda _seconds: None,
    )

    assert report.stop_failure == FailureKind.RATE_LIMITED.value
    assert report.circuit_open is True
    assert len(opener.calls) == 1


def test_login_redirect_is_expired_and_not_followed_or_retried() -> None:
    opener = QueueOpener(
        http_error(302, location="/account/login?backurl=%2Fvacancies%2Fproject_manager"),
        FakeResponse(status=200, url=search_url(), body=html_for_ids(1)),
    )

    report = run_transport_a_smoke(
        material(),
        base_url=search_url(),
        query_id="phase3-smoke",
        partition_id="moscow",
        policy=live_policy(),
        opener=opener,
        sleeper=lambda _seconds: None,
    )

    assert report.stop_failure == FailureKind.SESSION_EXPIRED.value
    assert report.circuit_open is True
    assert len(opener.calls) == 1


def test_http_401_is_invalid_and_opens_circuit() -> None:
    opener = QueueOpener(http_error(401))

    report = run_transport_a_smoke(
        material(),
        base_url=search_url(),
        query_id="phase3-smoke",
        partition_id="moscow",
        policy=live_policy(),
        opener=opener,
        sleeper=lambda _seconds: None,
    )

    assert report.stop_failure == FailureKind.SESSION_INVALID.value
    assert report.circuit_open is True
    assert len(opener.calls) == 1


def test_transient_503_retries_once_then_continues_smoke() -> None:
    opener = QueueOpener(
        http_error(503),
        FakeResponse(status=200, url=search_url(0), body=html_for_ids(1, 2)),
        FakeResponse(status=200, url=search_url(1), body=html_for_ids(3, 4)),
        FakeResponse(status=200, url=search_url(2), body=html_for_ids(5, 6)),
    )
    sleeps: list[float] = []

    report = run_transport_a_smoke(
        material(),
        base_url=search_url(),
        query_id="phase3-smoke",
        partition_id="moscow",
        policy=live_policy(),
        opener=opener,
        sleeper=sleeps.append,
    )

    assert report.passed is True
    assert report.pages[0].attempts == 2
    assert len(opener.calls) == 4
    assert sleeps == [2.0, 2.0, 2.0]


def test_transport_exception_retries_once_without_exposing_exception_text() -> None:
    opener = QueueOpener(
        URLError("Cookie: hhtoken=leak-me"),
        FakeResponse(status=200, url=search_url(0), body=html_for_ids(1)),
        FakeResponse(status=200, url=search_url(1), body=html_for_ids(2)),
        FakeResponse(status=200, url=search_url(2), body=html_for_ids(3)),
    )

    report = run_transport_a_smoke(
        material(),
        base_url=search_url(),
        query_id="phase3-smoke",
        partition_id="moscow",
        policy=live_policy(),
        opener=opener,
        sleeper=lambda _seconds: None,
    )

    assert report.passed is True
    assert "leak-me" not in json.dumps(report.as_dict())


def test_parser_drift_stops_before_page_1_without_opening_protection_circuit() -> None:
    opener = QueueOpener(
        FakeResponse(
            status=200,
            url=search_url(0),
            body=b"<html>ordinary page without state</html>",
        ),
        FakeResponse(status=200, url=search_url(1), body=html_for_ids(2)),
    )

    report = run_transport_a_smoke(
        material(),
        base_url=search_url(),
        query_id="phase3-smoke",
        partition_id="moscow",
        policy=live_policy(),
        opener=opener,
        sleeper=lambda _seconds: None,
    )

    assert report.stop_failure == FailureKind.PARSE_DRIFT.value
    assert report.circuit_open is False
    assert report.pages_completed == 1
    assert len(opener.calls) == 1


def test_identical_page_sets_fail_distinguishability_gate() -> None:
    same = html_for_ids(1, 2, 3)
    opener = QueueOpener(
        FakeResponse(status=200, url=search_url(0), body=same),
        FakeResponse(status=200, url=search_url(1), body=same),
        FakeResponse(status=200, url=search_url(2), body=html_for_ids(7, 8, 9)),
    )

    report = run_transport_a_smoke(
        material(),
        base_url=search_url(),
        query_id="phase3-smoke",
        partition_id="moscow",
        policy=live_policy(),
        opener=opener,
        sleeper=lambda _seconds: None,
    )

    assert report.state is Phase3SmokeState.FAILED
    assert report.acceptance_failure == "PAGE_SETS_NOT_DISTINGUISHABLE"
    assert any(item.identical_set for item in report.overlaps)
    assert report.stop_failure is None


def test_empty_page_fails_three_page_acceptance_even_when_parser_says_page_ok() -> None:
    opener = QueueOpener(
        FakeResponse(status=200, url=search_url(0), body=html_for_ids(1)),
        FakeResponse(status=200, url=search_url(1), body=html_for_ids()),
        FakeResponse(status=200, url=search_url(2), body=html_for_ids(3)),
    )

    report = run_transport_a_smoke(
        material(),
        base_url=search_url(),
        query_id="phase3-smoke",
        partition_id="moscow",
        policy=live_policy(),
        opener=opener,
        sleeper=lambda _seconds: None,
    )

    assert report.acceptance_failure == "EMPTY_PAGE_IN_THREE_PAGE_SMOKE"


def test_non_default_https_port_is_rejected_before_network() -> None:
    opener = QueueOpener(FakeResponse(status=200, url=search_url(), body=html_for_ids(1)))
    with pytest.raises(Phase3InputError, match="default HTTPS port"):
        run_transport_a_smoke(
            material(),
            base_url="https://hh.ru:444/vacancies/project_manager",
            query_id="phase3-smoke",
            partition_id="moscow",
            policy=live_policy(),
            opener=opener,
            sleeper=lambda _seconds: None,
        )
    assert opener.calls == []


def test_search_host_must_exactly_match_session_host() -> None:
    subdomain_material = parse_session_input("Cookie: hhtoken=x", default_host="spb.hh.ru")
    opener = QueueOpener(FakeResponse(status=200, url=search_url(), body=html_for_ids(1)))
    with pytest.raises(Phase3InputError, match="exactly match"):
        run_transport_a_smoke(
            subdomain_material,
            base_url=search_url(),
            query_id="phase3-smoke",
            partition_id="moscow",
            policy=live_policy(),
            opener=opener,
            sleeper=lambda _seconds: None,
        )
    assert opener.calls == []


def test_oversized_body_is_page_partial_and_stops() -> None:
    opener = QueueOpener(
        FakeResponse(
            status=200,
            url=search_url(),
            body=b"x" * (MAX_RAW_HTML_BYTES + 1),
        )
    )

    report = run_transport_a_smoke(
        material(),
        base_url=search_url(),
        query_id="phase3-smoke",
        partition_id="moscow",
        policy=live_policy(),
        opener=opener,
        sleeper=lambda _seconds: None,
    )

    assert report.stop_failure == FailureKind.PAGE_PARTIAL.value
    assert report.pages_completed == 1


def test_invalid_utf8_is_parse_drift() -> None:
    opener = QueueOpener(FakeResponse(status=200, url=search_url(), body=b"\xff\xfe"))

    report = run_transport_a_smoke(
        material(),
        base_url=search_url(),
        query_id="phase3-smoke",
        partition_id="moscow",
        policy=live_policy(),
        opener=opener,
        sleeper=lambda _seconds: None,
    )

    assert report.stop_failure == FailureKind.PARSE_DRIFT.value


def test_open_circuit_blocks_a_followup_fetch_without_touching_network() -> None:
    opener = QueueOpener(http_error(429))
    client = TransportAClient(
        material(),
        policy=live_policy(),
        opener=opener,
        sleeper=lambda _seconds: None,
    )
    first = client.fetch(SearchRequest("q1", "p1", search_url(0), 0))
    second = client.fetch(SearchRequest("q1", "p1", search_url(1), 1))

    assert first.page.failure is FailureKind.RATE_LIMITED
    assert second.page.failure is FailureKind.CIRCUIT_OPEN
    assert second.attempts == 0
    assert len(opener.calls) == 1


def test_same_host_non_search_final_url_is_not_accepted_as_search_page() -> None:
    opener = QueueOpener(
        FakeResponse(
            status=200,
            url="https://hh.ru/employer/123",
            body=html_for_ids(1, 2),
        )
    )

    report = run_transport_a_smoke(
        material(),
        base_url=search_url(),
        query_id="phase3-smoke",
        partition_id="moscow",
        policy=live_policy(),
        opener=opener,
        sleeper=lambda _seconds: None,
    )

    assert report.stop_failure == FailureKind.TRANSPORT_HTTP_FAILED.value
    assert report.pages_completed == 1
