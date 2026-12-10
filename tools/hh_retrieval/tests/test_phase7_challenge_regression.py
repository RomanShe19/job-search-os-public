from __future__ import annotations

import json
from datetime import UTC, datetime

from hh_retrieval.contracts import FailureKind, PageCompletion, SearchRequest, TransportResponse
from hh_retrieval.phase2 import parse_search_response


def test_strong_challenge_marker_overrides_valid_structured_empty_result() -> None:
    request = SearchRequest(
        query_id="phase7-challenge",
        partition_id="moscow",
        url="https://hh.ru/search/vacancy?text=project",
        page_index=0,
    )
    state = json.dumps({"vacancySearchResult": {"vacancies": []}})
    body = (
        '<html><body><div data-protection="captcha_key"></div>'
        f'<template id="HH-Lux-InitialState">{state}</template></body></html>'
    )

    page = parse_search_response(
        TransportResponse(
            request=request,
            status_code=200,
            body=body,
            final_url=request.url,
        ),
        retrieved_at=datetime(2026, 8, 21, 15, 0, tzinfo=UTC),
        transport="transport_a",
    )

    assert page.completion is PageCompletion.FAILED
    assert page.cards == ()
    assert page.failure is FailureKind.SESSION_CHALLENGED
