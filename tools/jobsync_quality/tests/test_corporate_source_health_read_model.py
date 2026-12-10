from __future__ import annotations

import ast
import inspect
from datetime import UTC, datetime, timedelta

import pytest

from jobsync_quality import corporate_source_health_read_model as read_model
from jobsync_quality.br_candidate import jcs_sha256


def _pass_event(
    *,
    source: str,
    lineage: str,
    sequence: int = 1,
    expires_at: datetime,
) -> dict[str, object]:
    return {
        "schema_version": 1,
        "state": "PASS_TEST_REVALIDATION",
        "status": "PASS",
        "source_id": source,
        "coverage_target_lineage_id": lineage,
        "target_authority_generation": 1,
        "revalidation_id": f"revalidation-{sequence}",
        "revalidation_sequence": sequence,
        "full_target_status": "PASS_FULL_TARGET_RECONCILED",
        "effective_trust_status": "TRUSTED_FOR_COVERAGE",
        "expires_at": expires_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
        "payload_digest": "a" * 64,
    }


def _failed_event(
    *,
    source: str,
    lineage: str,
    sequence: int = 2,
) -> dict[str, object]:
    return {
        "schema_version": 1,
        "state": "FAILED_SAFE",
        "status": "FAIL",
        "source_id": source,
        "coverage_target_lineage_id": lineage,
        "target_authority_generation": 1,
        "revalidation_id": f"revalidation-{sequence}",
        "revalidation_sequence": sequence,
        "effective_trust_status": "STALE_REVALIDATION",
        "payload_digest": "b" * 64,
    }


def _program_receipt() -> dict[str, object]:
    receipt: dict[str, object] = {
        "schema_version": 1,
        "milestone_version": 1,
        "state": "PASS_PRODUCTIONIZATION",
        "milestone": "P",
        "evaluated_at": "2026-09-19T19:00:47.076314Z",
        "representative_adapter_count": 2,
        "simultaneously_current_trusted": True,
        "representative_adapters": [
            {"source_id": "corp-avito"},
            {"source_id": "corp-sber"},
        ],
        "common_core_checkpoint": "NO_NEW_GENERIC_EXTRACTION",
        "yandex_state": "PILOT_PARTIAL",
        "yandex_coverage_authority": False,
        "source_sweep_log_mutation_count": 0,
        "pipeline_mutation_count": 0,
        "application_log_mutation_count": 0,
        "employer_site_write_count": 0,
        "external_write_count": 0,
    }
    receipt["payload_digest"] = jcs_sha256(receipt)
    return receipt


def test_fresh_pass_is_current_trusted() -> None:
    now = datetime(2026, 9, 19, 20, 0, tzinfo=UTC)
    event = _pass_event(
        source="corp-avito",
        lineage="avito-public-career-catalog",
        expires_at=now + timedelta(hours=1),
    )

    result = read_model._classify_revalidation(
        event,
        now,
        "corp-avito",
        "avito-public-career-catalog",
    )

    assert result["current_effective_trust_status"] == "TRUSTED_FOR_COVERAGE"
    assert result["current_health_reason"] == "FRESH_PASS"
    assert result["latest_revalidation_digest_or_NONE"] == "a" * 64


def test_expired_pass_is_stale_without_rewriting_historical_state() -> None:
    now = datetime(2026, 9, 20, 20, 0, tzinfo=UTC)
    event = _pass_event(
        source="corp-avito",
        lineage="avito-public-career-catalog",
        expires_at=now - timedelta(seconds=1),
    )

    result = read_model._classify_revalidation(
        event,
        now,
        "corp-avito",
        "avito-public-career-catalog",
    )

    assert result["current_effective_trust_status"] == "STALE_REVALIDATION"
    assert result["current_health_reason"] == "REVALIDATION_EXPIRED"
    assert result["full_target_status_or_NONE"] == "PASS_FULL_TARGET_RECONCILED"


def test_latest_failure_supersedes_older_pass_for_current_health() -> None:
    now = datetime(2026, 9, 19, 20, 0, tzinfo=UTC)
    older = _pass_event(
        source="corp-avito",
        lineage="avito-public-career-catalog",
        expires_at=now + timedelta(hours=1),
    )
    latest = _failed_event(
        source="corp-avito",
        lineage="avito-public-career-catalog",
    )

    older_result = read_model._classify_revalidation(
        older,
        now,
        "corp-avito",
        "avito-public-career-catalog",
    )
    latest_result = read_model._classify_revalidation(
        latest,
        now,
        "corp-avito",
        "avito-public-career-catalog",
    )

    assert older_result["current_effective_trust_status"] == "TRUSTED_FOR_COVERAGE"
    assert latest_result["current_effective_trust_status"] == "STALE_REVALIDATION"
    assert latest_result["current_health_reason"] == "LATEST_REVALIDATION_FAILED"


def test_missing_revalidation_never_elevates_current_trust() -> None:
    now = datetime(2026, 9, 19, 20, 0, tzinfo=UTC)

    result = read_model._classify_revalidation(
        None,
        now,
        "corp-sber",
        "sber-public-career-catalog",
    )

    assert result["current_effective_trust_status"] == "STALE_REVALIDATION"
    assert result["current_health_reason"] == "NO_REVALIDATION_EVIDENCE"
    assert result["latest_revalidation_digest_or_NONE"] is None


def test_pass_without_full_target_fails_closed() -> None:
    now = datetime(2026, 9, 19, 20, 0, tzinfo=UTC)
    event = _pass_event(
        source="corp-sber",
        lineage="sber-public-career-catalog",
        expires_at=now + timedelta(hours=1),
    )
    event["full_target_status"] = "PENDING"

    with pytest.raises(
        read_model.CorporateSourceHealthReadModelError,
        match="lacks FULL_TARGET",
    ):
        read_model._classify_revalidation(
            event,
            now,
            "corp-sber",
            "sber-public-career-catalog",
        )


def test_yandex_partial_never_gains_coverage_authority() -> None:
    projection = read_model._yandex_projection(
        {
            "state": "PILOT_PARTIAL",
            "coverage_authority": False,
            "pagination_completeness": "UNPROVEN_SINGLE_PAGE_TERMINAL",
            "payload_digest": "c" * 64,
        }
    )

    assert projection["production_authority_historical"] is False
    assert projection["current_effective_trust_status"] == "PILOT_ONLY"
    assert projection["automated_batch_coverage_authority"] is False
    assert projection["accepted_pilot_evidence_digest"] == "c" * 64


def test_program_receipt_rejects_wrong_accepted_digest() -> None:
    receipt = _program_receipt()

    with pytest.raises(
        read_model.CorporateSourceHealthReadModelError,
        match="accepted digest drifted",
    ):
        read_model._validate_program_receipt_payload(receipt)


def test_program_receipt_accepts_exact_historical_digest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    receipt = _program_receipt()
    expected = receipt["payload_digest"]
    monkeypatch.setattr(read_model, "_PROGRAM_RECEIPT_DIGEST", expected)

    observed = read_model._validate_program_receipt_payload(receipt)

    assert observed["state"] == "PASS_PRODUCTIONIZATION"
    assert observed["simultaneously_current_trusted"] is True


def test_read_model_module_has_no_write_primitives() -> None:
    tree = ast.parse(inspect.getsource(read_model))
    forbidden_names = {
        "_write_exact",
        "materialize_exact",
        "open",
    }
    forbidden_attributes = {
        "mkdir",
        "rename",
        "unlink",
        "write_bytes",
        "write_text",
    }
    observed: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name) and node.func.id in forbidden_names:
            observed.append(node.func.id)
        if (
            isinstance(node.func, ast.Attribute)
            and node.func.attr in forbidden_attributes
        ):
            observed.append(node.func.attr)

    assert observed == []


def test_historical_program_projection_is_independent_of_current_ttl() -> None:
    receipt = _program_receipt()
    historical = read_model._historical_program_projection(receipt)
    now = datetime(2026, 9, 20, 20, 0, tzinfo=UTC)
    expired = _pass_event(
        source="corp-avito",
        lineage="avito-public-career-catalog",
        expires_at=now - timedelta(seconds=1),
    )

    current = read_model._classify_revalidation(
        expired,
        now,
        "corp-avito",
        "avito-public-career-catalog",
    )

    assert historical["state"] == "PASS_PRODUCTIONIZATION"
    assert historical["historical_as_of"] is True
    assert current["current_effective_trust_status"] == "STALE_REVALIDATION"
