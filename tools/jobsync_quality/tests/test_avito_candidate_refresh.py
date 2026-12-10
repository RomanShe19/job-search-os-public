from __future__ import annotations

import copy

import pytest

from jobsync_quality.avito_candidate_refresh import (
    AvitoCandidateRefreshError,
    build_reconciliation_expectation,
    validate_packet_title_integrity,
)


def _packet() -> dict:
    return {
        "vacancy_count": 2,
        "vacancies": [
            {
                "url": "https://career.avito.com/vacancies/upravlenie-produktom/20551/",
                "title": "Старший менеджер проектов",
            },
            {
                "url": "https://career.avito.com/vacancies/razrabotka/99999/",
                "title": "Backend-разработчик",
            },
        ],
    }


def _intent() -> dict:
    return {
        "value": {
            "expected_root_total": 135,
            "expected_category_count": 19,
        }
    }


def _pilot_result() -> dict:
    return {
        "state": "COMPLETED_BOUNDED",
        "run_id": "AVITO-20260918T100000Z-deadbeef",
        "root_total": 135,
        "category_count": 19,
        "vacancy_count": 135,
        "candidate_packet_sha256": "a" * 64,
        "terminal_receipt_sha256": "b" * 64,
    }


def test_title_integrity_accepts_only_non_empty_visible_titles() -> None:
    assert validate_packet_title_integrity(_packet()) == 2


def test_title_integrity_fails_closed_with_exact_url_for_blank_title() -> None:
    packet = _packet()
    packet["vacancies"][1]["title"] = "   "
    with pytest.raises(AvitoCandidateRefreshError, match="razrabotka/99999"):
        validate_packet_title_integrity(packet)


def test_title_integrity_rejects_duplicate_exact_url() -> None:
    packet = _packet()
    packet["vacancies"][1]["url"] = packet["vacancies"][0]["url"]
    with pytest.raises(AvitoCandidateRefreshError, match="duplicate exact URL"):
        validate_packet_title_integrity(packet)


def test_reconciliation_expectation_binds_fresh_exact_packet() -> None:
    expectation = build_reconciliation_expectation(_intent(), _pilot_result())
    assert expectation["expected_root_total"] == 135
    assert expectation["expected_category_count"] == 19
    assert expectation["expected_vacancy_count"] == 135
    assert expectation["candidate_packet_sha256"] == "a" * 64
    assert expectation["terminal_receipt_sha256"] == "b" * 64
    assert expectation["network"] == {
        "allowed_host": "career.avito.com",
        "max_requests": 20,
        "timeout_seconds": 20,
        "max_response_bytes": 2_000_000,
        "allowed_content_type": "text/html",
    }


def test_reconciliation_expectation_rejects_count_drift() -> None:
    result = copy.deepcopy(_pilot_result())
    result["vacancy_count"] = 134
    with pytest.raises(AvitoCandidateRefreshError, match="vacancy_count mismatch"):
        build_reconciliation_expectation(_intent(), result)
