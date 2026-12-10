from datetime import UTC, datetime

import pytest

from hh_retrieval.artifacts import SafeRunReport, UnsafeArtifactValue, sanitize_vacancy_fields
from hh_retrieval.contracts import FailureKind


def test_sanitize_vacancy_fields_drops_account_and_secret_data() -> None:
    sanitized = sanitize_vacancy_fields(
        {
            "vacancy_id": "123",
            "title": "Project Manager",
            "company_name": "Example",
            "cookie": "hhtoken=secret",
            "profile": {"email": "private@example.com"},
            "experiments": {"bucket": "x"},
        }
    )

    assert sanitized == {
        "vacancy_id": "123",
        "title": "Project Manager",
        "company_name": "Example",
    }


def test_sanitize_vacancy_fields_rejects_nested_payload_under_allowed_key() -> None:
    with pytest.raises(UnsafeArtifactValue, match="company_name"):
        sanitize_vacancy_fields(
            {
                "vacancy_id": "123",
                "company_name": {"profile": {"email": "private@example.com"}},
            }
        )


def test_source_query_ids_are_normalized_to_strings_only() -> None:
    sanitized = sanitize_vacancy_fields(
        {"vacancy_id": "123", "source_query_ids": ["q1", "q2"]}
    )
    assert sanitized["source_query_ids"] == ("q1", "q2")

    with pytest.raises(UnsafeArtifactValue, match="source_query_ids"):
        sanitize_vacancy_fields({"source_query_ids": ["q1", {"secret": "x"}]})


def test_safe_run_report_contains_aggregate_failure_codes_only() -> None:
    report = SafeRunReport(
        run_id="run-1",
        scope_revision="v1",
        generated_at=datetime(2026, 8, 20, tzinfo=UTC),
        pages_requested=10,
        pages_ok=9,
        raw_cards=900,
        unique_vacancy_ids=700,
        failures=(FailureKind.PAGE_PARTIAL,),
    ).as_safe_dict()

    assert report["raw_cards"] == 900
    assert report["failures"] == ("PAGE_PARTIAL",)
    assert "cookie" not in report
    assert "body" not in report
    assert "headers" not in report
