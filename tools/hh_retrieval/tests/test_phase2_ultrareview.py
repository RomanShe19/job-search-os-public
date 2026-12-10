from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hh_retrieval.contracts import FailureKind, PageCompletion, SearchRequest, TransportResponse
from hh_retrieval.phase2 import (
    Phase2Error,
    build_sanitized_fixture,
    parse_search_response,
    sanitize_local_html_file,
)


NOW = datetime(2026, 8, 20, 14, 0, tzinfo=UTC)


def request(*, query_id: str = "q1", partition_id: str = "p1", page_index: int = 0) -> SearchRequest:
    return SearchRequest(
        query_id=query_id,
        partition_id=partition_id,
        url="https://hh.ru/search/vacancy?text=project",
        page_index=page_index,
    )


def card(vacancy_id: int = 123, *, title: str = "Project Manager") -> dict[str, object]:
    return {
        "vacancyId": vacancy_id,
        "name": title,
        "company": {"id": 77, "visibleName": "Example"},
        "area": {"name": "Москва"},
        "links": {"desktop": f"https://hh.ru/vacancy/{vacancy_id}"},
    }


def html_with_state(state_json: str) -> str:
    return f'<html><template id="HH-Lux-InitialState">{state_json}</template></html>'


def parse_state(state: object) -> object:
    req = request()
    return parse_search_response(
        TransportResponse(
            request=req,
            status_code=200,
            body=html_with_state(json.dumps(state, ensure_ascii=False)),
            final_url=req.url,
        ),
        retrieved_at=NOW,
    )


def valid_html() -> str:
    return html_with_state(
        json.dumps({"vacancySearchResult": {"vacancies": [card()]}}, ensure_ascii=False)
    )


def test_valid_search_state_wins_over_incidental_strong_challenge_marker() -> None:
    page = parse_state(
        {
            "vacancySearchResult": {"vacancies": [card()]},
            "frontendConfig": {"captchaSid": "component-name-only"},
        }
    )
    assert page.completion is PageCompletion.OK
    assert page.failure is None


def test_unstructured_200_with_strong_challenge_marker_is_still_challenged() -> None:
    req = request()
    page = parse_search_response(
        TransportResponse(
            request=req,
            status_code=200,
            body="<html>DDoS-Guard protection page</html>",
            final_url=req.url,
        )
    )
    assert page.completion is PageCompletion.FAILED
    assert page.failure is FailureKind.SESSION_CHALLENGED


def test_conflicting_duplicate_id_is_parse_drift_not_silent_dedup() -> None:
    page = parse_state(
        {
            "vacancySearchResult": {
                "vacancies": [card(123, title="Project Manager"), card(123, title="Different Role")]
            }
        }
    )
    assert page.completion is PageCompletion.FAILED
    assert page.failure is FailureKind.PARSE_DRIFT


def test_nonfinite_json_constant_is_parse_drift() -> None:
    req = request()
    body = html_with_state('{"vacancySearchResult":{"vacancies":[]},"bad":NaN}')
    page = parse_search_response(TransportResponse(req, 200, body, req.url))
    assert page.completion is PageCompletion.FAILED
    assert page.failure is FailureKind.PARSE_DRIFT


def test_pathologically_deep_json_is_parse_drift_not_uncaught_exception() -> None:
    req = request()
    nested = '{"x":' * 1200 + "0" + "}" * 1200
    page = parse_search_response(
        TransportResponse(req, 200, html_with_state(nested), req.url)
    )
    assert page.completion is PageCompletion.FAILED
    assert page.failure is FailureKind.PARSE_DRIFT


def test_duplicate_initial_state_templates_are_parse_drift() -> None:
    req = request()
    payload = json.dumps({"vacancySearchResult": {"vacancies": []}})
    body = (
        f'<template id="HH-Lux-InitialState">{payload}</template>'
        f'<template id="HH-Lux-InitialState">{payload}</template>'
    )
    page = parse_search_response(TransportResponse(req, 200, body, req.url))
    assert page.completion is PageCompletion.FAILED
    assert page.failure is FailureKind.PARSE_DRIFT


def test_html_entities_are_decoded_once_not_twice() -> None:
    req = request()
    # Browser DOM textContent for this source is "R&amp;D Manager"; applying html.unescape again
    # would mutate the public value to "R&D Manager".
    state = (
        '{"vacancySearchResult":{"vacancies":[{"vacancyId":123,'
        '"name":"R&amp;amp;D Manager","links":{"desktop":"https://hh.ru/vacancy/123"}}]}}'
    )
    page = parse_search_response(
        TransportResponse(req, 200, html_with_state(state), req.url), retrieved_at=NOW
    )
    assert page.completion is PageCompletion.OK
    assert page.cards[0].title == "R&amp;D Manager"


@pytest.mark.parametrize(
    ("query_id", "partition_id", "page_index"),
    [
        ("Cookie:hhtoken=secret", "p1", 0),
        ("q1", "contains spaces", 0),
        ("q1", "p1", -1),
    ],
)
def test_fixture_metadata_is_constrained_before_persistence(
    query_id: str, partition_id: str, page_index: int
) -> None:
    req = request(query_id=query_id, partition_id=partition_id, page_index=page_index)
    page = parse_search_response(
        TransportResponse(
            req,
            200,
            html_with_state(json.dumps({"vacancySearchResult": {"vacancies": [card()]}})),
            req.url,
        ),
        retrieved_at=NOW,
    )
    assert page.completion is PageCompletion.OK
    with pytest.raises(Phase2Error):
        build_sanitized_fixture(page)


def test_fixture_card_keys_remain_explicit_allowlist() -> None:
    page = parse_state({"vacancySearchResult": {"vacancies": [card()]}})
    fixture = build_sanitized_fixture(page).as_dict()
    assert set(fixture["cards"][0]) == {
        "vacancy_id",
        "title",
        "company_name",
        "area",
        "exact_url",
        "retrieved_at",
        "source_query_ids",
        "transport",
        "company_id",
        "work_format",
        "salary",
        "published_at",
        "updated_at",
    }


def test_parser_accepts_hh_seo_vacancies_search_surface() -> None:
    url = "https://hh.ru/vacancies/project_manager"
    req = SearchRequest("q1", "p1", url, 0)
    page = parse_search_response(
        TransportResponse(req, 200, valid_html(), url),
        retrieved_at=NOW,
    )
    assert page.completion is PageCompletion.OK
    assert page.failure is None
    assert [item.vacancy_id for item in page.cards] == ["123"]


@pytest.mark.parametrize(
    "url",
    [
        "https://hh.ru/applicant/resumes",
        "https://hh.ru/vacancy/123",
        "https://hh.ru/vacancies",
        "https://hh.ru/vacancies/",
        "https://hh.ru/vacancies/project_manager/details",
        "http://hh.ru/vacancies/project_manager",
        "https://example.com/vacancies/project_manager",
    ],
)
def test_parser_rejects_non_search_request_urls(url: str) -> None:
    req = SearchRequest("q1", "p1", url, 0)
    page = parse_search_response(TransportResponse(req, 200, valid_html(), url))
    assert page.completion is PageCompletion.FAILED
    assert page.failure is FailureKind.TRANSPORT_HTTP_FAILED


def test_raw_capture_filename_must_be_gitignored_pattern(tmp_path: Path) -> None:
    raw = tmp_path / "capture.html"
    out = tmp_path / "fixture.json"
    raw.write_text(valid_html(), encoding="utf-8")
    with pytest.raises(Phase2Error, match="gitignored"):
        sanitize_local_html_file(
            raw,
            out,
            query_id="q1",
            partition_id="p1",
            page_index=0,
            source_url=request().url,
        )
    assert raw.exists()
    assert not out.exists()


def test_existing_fixture_is_never_overwritten_and_raw_is_preserved(tmp_path: Path) -> None:
    raw = tmp_path / "capture.hhraw.html"
    out = tmp_path / "fixture.json"
    raw.write_text(valid_html(), encoding="utf-8")
    out.write_text('{"existing":true}\n', encoding="utf-8")
    with pytest.raises(Phase2Error, match="overwrite"):
        sanitize_local_html_file(
            raw,
            out,
            query_id="q1",
            partition_id="p1",
            page_index=0,
            source_url=request().url,
        )
    assert raw.exists()
    assert out.read_text(encoding="utf-8") == '{"existing":true}\n'


def test_invalid_utf8_raw_capture_is_rejected_without_lossy_decode(tmp_path: Path) -> None:
    raw = tmp_path / "capture.hhraw.html"
    out = tmp_path / "fixture.json"
    raw.write_bytes(b"\xff\xfe\x00broken")
    with pytest.raises(Phase2Error, match="valid UTF-8"):
        sanitize_local_html_file(
            raw,
            out,
            query_id="q1",
            partition_id="p1",
            page_index=0,
            source_url=request().url,
        )
    assert raw.exists()
    assert not out.exists()
