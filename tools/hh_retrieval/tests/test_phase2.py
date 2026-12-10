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
    sanitize_html_text,
    sanitize_local_html_file,
    scan_sanitized_fixture,
)


FIXED_NOW = datetime(2026, 8, 20, 14, 0, tzinfo=UTC)


def request(page_index: int = 0) -> SearchRequest:
    return SearchRequest(
        query_id="q-project",
        partition_id="moscow",
        url=f"https://hh.ru/search/vacancy?text=project&page={page_index}",
        page_index=page_index,
    )


def html_with_state(state: object) -> str:
    payload = json.dumps(state, ensure_ascii=False)
    return f'<html><body><template id="HH-Lux-InitialState">{payload}</template></body></html>'


def response(state: object, *, status: int = 200, page_index: int = 0) -> TransportResponse:
    req = request(page_index)
    return TransportResponse(
        request=req,
        status_code=status,
        body=html_with_state(state),
        final_url=req.url,
    )


def sample_card(vacancy_id: str = "123") -> dict[str, object]:
    return {
        "vacancyId": int(vacancy_id),
        "name": "Project Manager",
        "area": {"name": "Москва"},
        "company": {"id": 77, "visibleName": "Example::Delivery", "name": "Example"},
        "compensation": {"from": 200000, "to": 250000, "currencyCode": "RUR", "gross": True},
        "workFormats": [{"workFormatsElement": ["REMOTE", "HYBRID"]}],
        "publicationTime": {"$": "2026-08-20T10:30:00+03:00"},
        "links": {"desktop": f"https://hh.ru/vacancy/{vacancy_id}"},
    }


def test_current_structured_ssr_schema_parses_allowlisted_card_fields() -> None:
    page = parse_search_response(
        response({"vacancySearchResult": {"vacancies": [sample_card()]}}),
        retrieved_at=FIXED_NOW,
    )

    assert page.completion is PageCompletion.OK
    assert page.failure is None
    assert len(page.cards) == 1
    card = page.cards[0]
    assert card.vacancy_id == "123"
    assert card.title == "Project Manager"
    assert card.company_name == "Example::Delivery"
    assert card.company_id == "77"
    assert card.area == "Москва"
    assert card.work_format == "REMOTE,HYBRID"
    assert card.salary == "from 200000 to 250000 RUR gross"
    assert card.exact_url == "https://hh.ru/vacancy/123"
    assert card.published_at == datetime(2026, 8, 20, 7, 30, tzinfo=UTC)
    assert card.retrieved_at == FIXED_NOW


def test_optional_fields_remain_optional_but_identity_is_required() -> None:
    raw = {"vacancyId": 124, "name": "Delivery Manager", "links": {"desktop": "https://hh.ru/vacancy/124"}}
    page = parse_search_response(
        response({"vacancySearchResult": {"vacancies": [raw]}}),
        retrieved_at=FIXED_NOW,
    )

    assert page.completion is PageCompletion.OK
    card = page.cards[0]
    assert card.company_name == ""
    assert card.area == ""
    assert card.company_id is None
    assert card.salary is None
    assert card.work_format is None


def test_valid_empty_is_page_ok_only_with_exact_known_schema() -> None:
    page = parse_search_response(response({"vacancySearchResult": {"vacancies": []}}))
    assert page.completion is PageCompletion.OK
    assert page.cards == ()
    assert page.failure is None


@pytest.mark.parametrize(
    "state",
    [
        {"unrelated": {"vacancies": []}},
        {"vacancySearch": {"vacancies": []}},
        {"vacancySearchResult": {"items": []}},
        {"vacancySearchResult": {"vacancies": {}}},
    ],
)
def test_missing_or_changed_search_schema_is_parse_drift_not_empty(state: object) -> None:
    page = parse_search_response(response(state))
    assert page.completion is PageCompletion.FAILED
    assert page.cards == ()
    assert page.failure is FailureKind.PARSE_DRIFT


def test_any_malformed_card_fails_whole_page_instead_of_silent_partial_recall() -> None:
    state = {
        "vacancySearchResult": {
            "vacancies": [sample_card("123"), {"vacancyId": 999, "foo": "schema changed"}]
        }
    }
    page = parse_search_response(response(state))
    assert page.completion is PageCompletion.FAILED
    assert page.cards == ()
    assert page.failure is FailureKind.PARSE_DRIFT


def test_malformed_or_missing_initial_state_is_parse_drift() -> None:
    req = request()
    malformed = parse_search_response(
        TransportResponse(req, 200, '<template id="HH-Lux-InitialState">{not json}</template>', req.url)
    )
    missing = parse_search_response(TransportResponse(req, 200, "<html>plain</html>", req.url))
    assert malformed.failure is FailureKind.PARSE_DRIFT
    assert missing.failure is FailureKind.PARSE_DRIFT


@pytest.mark.parametrize(
    ("status", "body", "failure"),
    [
        (403, "blocked", FailureKind.SESSION_CHALLENGED),
        (200, "<html>DDoS-Guard</html>", FailureKind.SESSION_CHALLENGED),
        (200, '<html>{"accountLogin":true,"next":"/account/login"}</html>', FailureKind.SESSION_EXPIRED),
        (429, "too many", FailureKind.RATE_LIMITED),
        (500, "server", FailureKind.TRANSPORT_HTTP_FAILED),
    ],
)
def test_challenge_login_error_never_becomes_false_empty(status: int, body: str, failure: FailureKind) -> None:
    req = request()
    page = parse_search_response(TransportResponse(req, status, body, req.url))
    assert page.completion is PageCompletion.FAILED
    assert page.cards == ()
    assert page.failure is failure


def test_cross_host_final_url_fails_transport_boundary() -> None:
    req = request()
    page = parse_search_response(
        TransportResponse(req, 200, html_with_state({"vacancySearchResult": {"vacancies": []}}), "https://spb.hh.ru/search/vacancy")
    )
    assert page.failure is FailureKind.TRANSPORT_HTTP_FAILED


def test_duplicate_vacancy_ids_are_deduplicated_stably() -> None:
    state = {"vacancySearchResult": {"vacancies": [sample_card("123"), sample_card("123"), sample_card("124")]}}
    page = parse_search_response(response(state), retrieved_at=FIXED_NOW)
    assert [card.vacancy_id for card in page.cards] == ["123", "124"]


def test_fixture_contains_only_safe_normalized_contract_and_no_raw_ssr() -> None:
    page = parse_search_response(
        response({"vacancySearchResult": {"vacancies": [sample_card()]}}),
        retrieved_at=FIXED_NOW,
    )
    fixture = build_sanitized_fixture(page).as_dict()

    assert set(fixture) == {"schema_version", "query_id", "partition_id", "page_index", "result_count", "cards"}
    card = fixture["cards"][0]
    assert set(card) == {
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
    serialized = json.dumps(fixture, ensure_ascii=False)
    assert "HH-Lux-InitialState" not in serialized
    assert "experiments" not in serialized
    assert "userTargeting" not in serialized


def test_secret_and_personal_material_is_rejected_from_sanitized_fixture() -> None:
    for unsafe in (
        {"cookie": "secret"},
        {"nested": {"applicantEmail": "user@example.com"}},
        {"safe": "Cookie: hhtoken=secret"},
        {"safe": "Authorization: Bearer secret"},
        {"userTargeting": {"age": "30-35"}},
        {"experiments": {"x": "enabled"}},
    ):
        with pytest.raises(Phase2Error):
            scan_sanitized_fixture(unsafe)


def test_plain_word_captcha_inside_valid_ssr_does_not_create_false_challenge() -> None:
    state = {
        "vacancySearchResult": {"vacancies": [sample_card()]},
        "staticJsText": "captcha component bundle name only",
    }
    page = parse_search_response(response(state), retrieved_at=FIXED_NOW)
    assert page.completion is PageCompletion.OK


def test_local_sanitizer_writes_safe_fixture_and_deletes_raw_html_on_success(tmp_path: Path) -> None:
    raw = tmp_path / "capture.hhraw.html"
    out = tmp_path / "fixture.json"
    raw.write_text(html_with_state({"vacancySearchResult": {"vacancies": [sample_card()]}}), encoding="utf-8")

    page = sanitize_local_html_file(
        raw,
        out,
        query_id="q1",
        partition_id="p1",
        page_index=0,
        source_url="https://hh.ru/search/vacancy?text=project",
    )

    assert page.completion is PageCompletion.OK
    assert out.exists()
    assert not raw.exists()
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved["cards"][0]["vacancy_id"] == "123"
    assert "HH-Lux-InitialState" not in out.read_text(encoding="utf-8")


def test_failed_sanitize_does_not_write_misleading_fixture(tmp_path: Path) -> None:
    raw = tmp_path / "capture.hhraw.html"
    out = tmp_path / "fixture.json"
    raw.write_text("<html>schema drift</html>", encoding="utf-8")

    page = sanitize_local_html_file(
        raw,
        out,
        query_id="q1",
        partition_id="p1",
        page_index=0,
        source_url="https://hh.ru/search/vacancy?text=project",
    )

    assert page.failure is FailureKind.PARSE_DRIFT
    assert not out.exists()
    assert raw.exists()  # local-only diagnostic evidence remains until operator deletes it


def test_stdin_style_sanitize_emits_only_safe_json() -> None:
    text = sanitize_html_text(
        html_with_state({"vacancySearchResult": {"vacancies": [sample_card()]}}),
        request=request(),
        final_url=request().url,
        retrieved_at=FIXED_NOW,
    )
    payload = json.loads(text)
    assert payload["result_count"] == 1
    assert payload["cards"][0]["vacancy_id"] == "123"
    assert "cookie" not in text.lower()
