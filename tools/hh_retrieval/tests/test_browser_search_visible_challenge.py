from __future__ import annotations

import json
from dataclasses import dataclass

import hh_retrieval.browser_search_transport as browser
from hh_retrieval.contracts import FailureKind, PageCompletion, SearchRequest


@dataclass
class _Capture:
    status_code: int
    final_url: str
    html: str


def _request() -> SearchRequest:
    url = (
        "https://hh.ru/search/vacancy?text=IT+Project+Manager&area=113&"
        "work_format=REMOTE&order_by=publication_time&search_period=30&"
        "items_on_page=50&no_magic=true&page=5"
    )
    return SearchRequest("q", "p", url, 5)


def _body(*, visible: str = "", hidden: str = "", title: str = "IT Project Manager") -> str:
    state = {
        "vacancySearchResult": {
            "vacancies": [
                {
                    "vacancyId": 123,
                    "name": title,
                    "links": {"desktop": "https://hh.ru/vacancy/123"},
                }
            ]
        }
    }
    payload = json.dumps(state)
    return (
        "<html><body>"
        f"{visible}"
        f'<template id="HH-Lux-InitialState">{payload}</template>'
        f"<script>{hidden}</script>"
        "</body></html>"
    )


def test_hidden_challenge_library_marker_does_not_override_valid_rendered_search_schema() -> None:
    request = _request()
    capture = _Capture(200, request.url, _body(hidden="window.asset='ddos-guard'"))

    page = browser._parse_rendered_capture(request, capture)

    assert page.completion is PageCompletion.OK
    assert page.failure is None
    assert [card.vacancy_id for card in page.cards] == ["123"]
    assert page.cards[0].transport == "transport_b"


def test_hidden_marker_filter_does_not_mutate_structured_card_data() -> None:
    request = _request()
    title = "DDoS-Guard Project Manager"
    capture = _Capture(
        200,
        request.url,
        _body(hidden="window.asset='ddos-guard'", title=title),
    )

    page = browser._parse_rendered_capture(request, capture)

    assert page.completion is PageCompletion.OK
    assert page.failure is None
    assert page.cards[0].title == title


def test_visible_challenge_marker_still_fails_closed() -> None:
    request = _request()
    capture = _Capture(
        200,
        request.url,
        _body(visible="Подтвердите, что вы не робот", hidden="ddos-guard"),
    )

    page = browser._parse_rendered_capture(request, capture)

    assert page.completion is PageCompletion.FAILED
    assert page.failure is FailureKind.SESSION_CHALLENGED


def test_http_403_never_uses_rendered_dom_override() -> None:
    request = _request()
    capture = _Capture(403, request.url, _body(hidden="ddos-guard"))

    page = browser._parse_rendered_capture(request, capture)

    assert page.completion is PageCompletion.FAILED
    assert page.failure is FailureKind.SESSION_CHALLENGED
