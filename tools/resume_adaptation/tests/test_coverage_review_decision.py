from __future__ import annotations

import json

import pytest

from resume_adaptation.coverage_review_decision import (
    CoverageDecisionInput,
    CoverageReviewDecision,
    CoverageReviewDecisionError,
    build_coverage_decision_artifacts,
    validate_m7_review_artifacts,
)


PRIVATE_SHA = "1" * 64
SAFE_SHA = "2" * 64


def _safe_report() -> dict[str, object]:
    return {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": "coverage-review-packet-v1",
        "write_mode": "READ_ONLY",
        "authorization_state": "ZERO_WRITE_ONLY",
        "external_write_count": 0,
        "materialization_authority": False,
        "human_approval_authority": False,
        "review_case_count": 2,
        "pending_review_case_count": 2,
        "private_packet_sha256": PRIVATE_SHA,
        "source_m1_report_sha256": "3" * 64,
        "source_p1_input_sha256": "4" * 64,
        "master_document_id": "master-doc",
        "master_revision_id": "master-rev",
        "master_content_hash": "5" * 64,
        "items": [
            {
                "opportunity_id": "OPP-1",
                "vacancy_id": "101",
                "spec_id": "RAS-OPP-1-aaaa",
                "spec_hash": "a" * 64,
                "plan_signature": "plan-1",
                "review_state": "PENDING_HUMAN_REVIEW",
            },
            {
                "opportunity_id": "OPP-2",
                "vacancy_id": "102",
                "spec_id": "RAS-OPP-2-bbbb",
                "spec_hash": "b" * 64,
                "plan_signature": "plan-2",
                "review_state": "PENDING_HUMAN_REVIEW",
            },
        ],
    }


def _private_packet() -> dict[str, object]:
    return {
        "schema_version": 1,
        "source_contract_ref": "coverage-review-packet-v1",
        "classification": "LOCAL_PRIVATE_HUMAN_REVIEW",
        "shareable": False,
        "write_mode": "READ_ONLY",
        "external_write_count": 0,
        "materialization_authority": False,
        "human_approval_authority": False,
        "review_case_count": 2,
        "review_state": "PENDING_HUMAN_REVIEW",
        "source_m1_report_sha256": "3" * 64,
        "source_p1_input_sha256": "4" * 64,
        "master_document_id": "master-doc",
        "master_revision_id": "master-rev",
        "master_content_hash": "5" * 64,
        "items": [
            {
                "opportunity_id": "OPP-1",
                "vacancy_id": "101",
                "company_name": "Private Company One",
                "vacancy_title": "Private Role One",
                "spec_id": "RAS-OPP-1-aaaa",
                "plan_signature": "plan-1",
                "review_state": "PENDING_HUMAN_REVIEW",
            },
            {
                "opportunity_id": "OPP-2",
                "vacancy_id": "102",
                "company_name": "Private Company Two",
                "vacancy_title": "Private Role Two",
                "spec_id": "RAS-OPP-2-bbbb",
                "plan_signature": "plan-2",
                "review_state": "PENDING_HUMAN_REVIEW",
            },
        ],
    }


def _decisions() -> tuple[CoverageDecisionInput, ...]:
    return (
        CoverageDecisionInput(
            opportunity_id="OPP-1",
            decision=CoverageReviewDecision.APPROVE_COVERAGE,
            decided_at="2026-09-14T08:00:00+00:00",
        ),
        CoverageDecisionInput(
            opportunity_id="OPP-2",
            decision=CoverageReviewDecision.REQUEST_REPLAN,
            decided_at="2026-09-14T08:01:00+00:00",
        ),
    )


def test_validates_exact_m7_safe_private_binding() -> None:
    assert validate_m7_review_artifacts(
        _safe_report(),
        _private_packet(),
        actual_private_packet_sha256=PRIVATE_SHA,
    ) == ("OPP-1", "OPP-2")


def test_rejects_private_packet_hash_mismatch() -> None:
    with pytest.raises(CoverageReviewDecisionError, match="M8_M7_PRIVATE_PACKET_HASH_MISMATCH"):
        validate_m7_review_artifacts(
            _safe_report(),
            _private_packet(),
            actual_private_packet_sha256="9" * 64,
        )


def test_rejects_case_identity_drift() -> None:
    private = _private_packet()
    private["items"][0]["plan_signature"] = "drifted"
    with pytest.raises(CoverageReviewDecisionError, match="M8_M7_CASE_IDENTITY_MISMATCH"):
        validate_m7_review_artifacts(
            _safe_report(),
            private,
            actual_private_packet_sha256=PRIVATE_SHA,
        )


def test_builds_narrow_coverage_authority_without_materialization_authority() -> None:
    result = build_coverage_decision_artifacts(
        _safe_report(),
        _private_packet(),
        actual_private_packet_sha256=PRIVATE_SHA,
        decisions=_decisions(),
        source_m7_safe_report_sha256=SAFE_SHA,
    )
    safe = result.safe_report
    assert safe["state"] == "PASS"
    assert safe["decision_count"] == 2
    assert safe["approved_coverage_count"] == 1
    assert safe["rejected_plan_count"] == 0
    assert safe["request_replan_count"] == 1
    assert safe["coverage_gate_clear_count"] == 1
    assert safe["coverage_review_decision_authority"] is True
    assert safe["materialization_authority"] is False
    assert safe["external_write_count"] == 0
    assert safe["items"][0]["coverage_review_approved"] is True
    assert safe["items"][1]["coverage_review_approved"] is False

    serialized = json.dumps(safe, ensure_ascii=False, sort_keys=True)
    assert "Private Company" not in serialized
    assert "Private Role" not in serialized


def test_private_record_may_keep_local_identity_labels_only() -> None:
    result = build_coverage_decision_artifacts(
        _safe_report(),
        _private_packet(),
        actual_private_packet_sha256=PRIVATE_SHA,
        decisions=_decisions(),
        source_m7_safe_report_sha256=SAFE_SHA,
    )
    private = result.private_record
    assert private["classification"] == "LOCAL_PRIVATE_HUMAN_DECISION"
    assert private["shareable"] is False
    assert private["items"][0]["company_name"] == "Private Company One"
    assert private["items"][1]["vacancy_title"] == "Private Role Two"


def test_incomplete_decision_set_is_rejected() -> None:
    with pytest.raises(CoverageReviewDecisionError, match="M8_DECISION_COUNT_MISMATCH"):
        build_coverage_decision_artifacts(
            _safe_report(),
            _private_packet(),
            actual_private_packet_sha256=PRIVATE_SHA,
            decisions=(_decisions()[0],),
            source_m7_safe_report_sha256=SAFE_SHA,
        )


def test_non_pending_m7_case_is_rejected() -> None:
    safe = _safe_report()
    safe["items"][0]["review_state"] = "APPROVED"
    with pytest.raises(CoverageReviewDecisionError, match="M8_M7_SAFE_CASE_NOT_PENDING"):
        validate_m7_review_artifacts(
            safe,
            _private_packet(),
            actual_private_packet_sha256=PRIVATE_SHA,
        )
