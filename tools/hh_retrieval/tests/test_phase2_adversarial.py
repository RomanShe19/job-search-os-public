from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hh_retrieval.contracts import PageCompletion, SearchRequest, TransportResponse
from hh_retrieval.phase2 import Phase2Error, parse_search_response, sanitize_local_html_file


def req() -> SearchRequest:
    return SearchRequest(
        query_id="q1",
        partition_id="p1",
        url="https://hh.ru/search/vacancy?text=project",
        page_index=0,
    )


def html_with_state(state: object) -> str:
    return f'<html><template id="HH-Lux-InitialState">{json.dumps(state, ensure_ascii=False)}</template></html>'


def card(url: str = "https://hh.ru/vacancy/123?from=tracking&hhtmFrom=vacancy_search_list") -> dict[str, object]:
    return {
        "vacancyId": 123,
        "name": "Project Manager",
        "company": {"visibleName": "Example"},
        "area": {"name": "Москва"},
        "links": {"desktop": url},
    }


def test_valid_structured_search_wins_over_incidental_login_bundle_text() -> None:
    state = {
        "vacancySearchResult": {"vacancies": [card()]},
        "frontendBundleText": 'navigation route "/account/login" exists in JS config',
    }
    request = req()
    page = parse_search_response(
        TransportResponse(request, 200, html_with_state(state), request.url),
        retrieved_at=datetime(2026, 8, 20, 14, 0, tzinfo=UTC),
    )
    assert page.completion is PageCompletion.OK
    assert len(page.cards) == 1


def test_tracking_query_is_removed_from_exact_vacancy_url() -> None:
    request = req()
    page = parse_search_response(
        TransportResponse(
            request,
            200,
            html_with_state({"vacancySearchResult": {"vacancies": [card()]}}),
            request.url,
        )
    )
    assert page.cards[0].exact_url == "https://hh.ru/vacancy/123"
    assert "tracking" not in page.cards[0].exact_url


def test_non_hh_or_wrong_vacancy_link_fails_whole_page() -> None:
    request = req()
    for bad_url in (
        "https://evil.example/vacancy/123",
        "https://hh.ru/vacancy/999",
        "https://hh.ru/vacancy/1234",
    ):
        page = parse_search_response(
            TransportResponse(
                request,
                200,
                html_with_state({"vacancySearchResult": {"vacancies": [card(bad_url)]}}),
                request.url,
            )
        )
        assert page.completion.value == "PAGE_FAILED"


def test_local_sanitizer_rejects_same_input_and_output_path(tmp_path: Path) -> None:
    raw = tmp_path / "same.hhraw.html"
    raw.write_text(
        html_with_state({"vacancySearchResult": {"vacancies": [card()]}}),
        encoding="utf-8",
    )
    with pytest.raises(Phase2Error):
        sanitize_local_html_file(
            raw,
            raw,
            query_id="q1",
            partition_id="p1",
            page_index=0,
            source_url=req().url,
        )
    assert raw.exists()
    assert "HH-Lux-InitialState" in raw.read_text(encoding="utf-8")


def test_output_symlink_is_rejected_when_supported(tmp_path: Path) -> None:
    raw = tmp_path / "capture.hhraw.html"
    target = tmp_path / "target.json"
    link = tmp_path / "out.json"
    raw.write_text(
        html_with_state({"vacancySearchResult": {"vacancies": [card()]}}),
        encoding="utf-8",
    )
    target.write_text("keep", encoding="utf-8")
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")

    with pytest.raises(Phase2Error, match="symbolic link"):
        sanitize_local_html_file(
            raw,
            link,
            query_id="q1",
            partition_id="p1",
            page_index=0,
            source_url=req().url,
        )
    assert target.read_text(encoding="utf-8") == "keep"
