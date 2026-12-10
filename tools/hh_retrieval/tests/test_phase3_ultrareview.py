from __future__ import annotations

import io
import json
import math
from email.message import Message
from urllib.error import HTTPError
from urllib.request import Request

import pytest

from hh_retrieval.bootstrap import parse_session_input
from hh_retrieval.contracts import FailureKind
from hh_retrieval.phase3 import Phase3InputError, run_transport_a_smoke
from hh_retrieval.runtime import RuntimePolicy


class FakeResponse:
    def __init__(self, *, status: int, url: str, body: bytes) -> None:
        self.status = status
        self._url = url
        self._body = io.BytesIO(body)

    def read(self, size: int = -1) -> bytes:
        return self._body.read(size)

    def geturl(self) -> str:
        return self._url

    def close(self) -> None:
        return None


class QueueOpener:
    def __init__(self, *outcomes: FakeResponse | BaseException) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[Request] = []

    def open(self, request: Request, *, timeout: float) -> FakeResponse:
        self.calls.append(request)
        if not self.outcomes:
            raise AssertionError("unexpected extra request")
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def policy() -> RuntimePolicy:
    return RuntimePolicy(
        execution_mode="local",
        live_hh_enabled=True,
        platform_risk_acknowledged=True,
    )


def material():
    return parse_session_input("Cookie: hhtoken=secret; _xsrf=secret-xsrf")


def url(page: int = 0) -> str:
    return "https://hh.ru/vacancies/project_manager" + ("" if page == 0 else f"?page={page}")


def html(*ids: int, extra: str = "") -> bytes:
    cards = [
        {
            "vacancyId": value,
            "name": f"PM {value}",
            "links": {"desktop": f"https://hh.ru/vacancy/{value}"},
        }
        for value in ids
    ]
    payload = json.dumps({"vacancySearchResult": {"vacancies": cards}})
    return f'<template id="HH-Lux-InitialState">{payload}</template>{extra}'.encode()


def http_error(status: int, *, location: str | None = None) -> HTTPError:
    headers = Message()
    if location is not None:
        headers["Location"] = location
    return HTTPError(url(), status, "synthetic", headers, io.BytesIO())


def run(opener: QueueOpener, **kwargs):
    return run_transport_a_smoke(
        material(),
        base_url=kwargs.pop("base_url", url()),
        query_id=kwargs.pop("query_id", "q1"),
        partition_id=kwargs.pop("partition_id", "p1"),
        policy=policy(),
        opener=opener,
        sleeper=kwargs.pop("sleeper", lambda _seconds: None),
        **kwargs,
    )


def test_distinct_but_excessively_overlapping_sets_do_not_manufacture_pass() -> None:
    opener = QueueOpener(
        FakeResponse(status=200, url=url(0), body=html(1, 2, 3, 4)),
        FakeResponse(status=200, url=url(1), body=html(1, 2, 3, 5)),
        FakeResponse(status=200, url=url(2), body=html(6, 7, 8, 9)),
    )

    report = run(opener)

    assert report.acceptance_failure == "PAGE_SETS_EXCESSIVE_OVERLAP"
    overlap = next(item for item in report.overlaps if (item.page_a, item.page_b) == (0, 1))
    assert overlap.identical_set is False
    assert overlap.overlap_ratio == 0.75


def test_exactly_half_overlap_is_allowed_by_smoke_boundary() -> None:
    opener = QueueOpener(
        FakeResponse(status=200, url=url(0), body=html(1, 2, 3, 4)),
        FakeResponse(status=200, url=url(1), body=html(1, 2, 5, 6)),
        FakeResponse(status=200, url=url(2), body=html(7, 8, 9, 10)),
    )

    report = run(opener)

    assert report.passed is True
    assert max(item.overlap_ratio for item in report.overlaps) == 0.5


def test_strong_200_challenge_without_search_state_stops_and_opens_circuit() -> None:
    opener = QueueOpener(
        FakeResponse(status=200, url=url(), body=b"<html>DDoS-Guard protection page</html>"),
        FakeResponse(status=200, url=url(1), body=html(2)),
    )

    report = run(opener)

    assert report.stop_failure == FailureKind.SESSION_CHALLENGED.value
    assert report.circuit_open is True
    assert len(opener.calls) == 1


def test_200_login_body_stops_and_opens_circuit() -> None:
    opener = QueueOpener(
        FakeResponse(status=200, url=url(), body=b'<html>"/account/login"</html>'),
        FakeResponse(status=200, url=url(1), body=html(2)),
    )

    report = run(opener)

    assert report.stop_failure == FailureKind.SESSION_EXPIRED.value
    assert report.circuit_open is True
    assert len(opener.calls) == 1


def test_external_redirect_is_not_followed_and_never_gets_cookie() -> None:
    opener = QueueOpener(http_error(302, location="https://example.com/steal"))

    report = run(opener)

    assert report.stop_failure == FailureKind.TRANSPORT_HTTP_FAILED.value
    assert len(opener.calls) == 1
    assert opener.calls[0].full_url.startswith("https://hh.ru/")
    assert opener.calls[0].get_header("Cookie") == "hhtoken=secret; _xsrf=secret-xsrf"


def test_two_server_errors_exhaust_retry_budget_and_stop() -> None:
    opener = QueueOpener(http_error(503), http_error(503), http_error(503))
    sleeps: list[float] = []

    report = run(opener, sleeper=sleeps.append)

    assert report.stop_failure == FailureKind.TRANSPORT_HTTP_FAILED.value
    assert len(opener.calls) == 2
    assert sleeps == [2.0]


@pytest.mark.parametrize("delay", [0.0, 1.999, math.nan, math.inf])
def test_non_conservative_or_nonfinite_delay_is_rejected_before_network(delay: float) -> None:
    opener = QueueOpener(FakeResponse(status=200, url=url(), body=html(1)))

    with pytest.raises(Phase3InputError, match="delay"):
        run(opener, inter_request_delay_seconds=delay)

    assert opener.calls == []


def test_userinfo_url_is_rejected_before_cookie_request_is_built() -> None:
    opener = QueueOpener(FakeResponse(status=200, url=url(), body=html(1)))

    with pytest.raises(Phase3InputError, match="userinfo"):
        run(opener, base_url="https://attacker@hh.ru/vacancies/project_manager")

    assert opener.calls == []


def test_report_never_echoes_search_query_values_or_cookie_material() -> None:
    opener = QueueOpener(
        FakeResponse(status=200, url=url(0), body=html(1, 2)),
        FakeResponse(status=200, url=url(1), body=html(3, 4)),
        FakeResponse(status=200, url=url(2), body=html(5, 6)),
    )

    report = run(
        opener,
        base_url="https://hh.ru/vacancies/project_manager?search_session_id=opaque-123&text=secret-query",
    )
    serialized = json.dumps(report.as_dict(), sort_keys=True)

    assert report.passed is True
    assert "opaque-123" not in serialized
    assert "secret-query" not in serialized
    assert "hhtoken" not in serialized.lower()
    assert "xsrf" not in serialized.lower()
