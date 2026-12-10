from __future__ import annotations

import pytest

from resume_adaptation.coverage_safe_replan import (
    M9_PLANNER_RUNTIME_VERSION,
    CoverageSafeReplanError,
    build_coverage_safe_replan,
)
from resume_adaptation.models import (
    AdaptationDecision,
    AdaptationOperation,
    ApplicationChannel,
    Fact,
    MasterSnapshot,
    OperationType,
    OpportunityInput,
)
from resume_adaptation.planner import build_spec
from resume_adaptation.spec_identity import assert_spec_identity
from resume_adaptation.variant_resolver import plan_signature
from resume_adaptation.verifier import verify_spec


def _master() -> MasterSnapshot:
    return MasterSnapshot(
        master_doc_id="master-doc",
        master_revision_id="rev-1",
        master_content_hash="master-hash",
        facts={
            "skill-a": Fact(
                fact_id="skill-a",
                text="Delivery and project management.",
                source_locator="gdoc:test:1",
                source_revision="rev-1",
                section_id="SKILLS",
            ),
            "skill-b": Fact(
                fact_id="skill-b",
                text="Technical integrations and SQL.",
                source_locator="gdoc:test:2",
                source_revision="rev-1",
                section_id="SKILLS",
            ),
            "edu-a": Fact(
                fact_id="edu-a",
                text="Higher education.",
                source_locator="gdoc:test:3",
                source_revision="rev-1",
                section_id="EDUCATION",
            ),
        },
    )


def _spec(*, include_select: bool = True):
    opportunity = OpportunityInput(
        opportunity_id="OPP-0047",
        vacancy_source_url="https://hh.ru/vacancy/123",
        vacancy_fingerprint="sha256:" + "1" * 64,
        vacancy_evidence_checked_at="2026-09-11T10:00:00+00:00",
        application_channel=ApplicationChannel.HEADHUNTER,
        source_adaptation_label="LIGHT",
    )
    operation_type = OperationType.SELECT if include_select else OperationType.EMPHASIZE
    operations = (
        AdaptationOperation(
            op_id="op-skills-01",
            type=operation_type,
            section_id="SKILLS",
            fact_refs=("skill-a",),
            vacancy_requirement_refs=("REQ-1",),
            rationale="Focus project-management skills.",
        ),
        AdaptationOperation(
            op_id="op-education-01",
            type=operation_type,
            section_id="EDUCATION",
            fact_refs=("edu-a",),
            vacancy_requirement_refs=("REQ-2",),
            rationale="Keep higher education visible.",
        ),
    )
    return build_spec(
        opportunity,
        _master(),
        operations,
        decision=AdaptationDecision.LIGHT_ADAPTATION,
    )


def _decision_item(spec) -> dict[str, object]:
    return {
        "opportunity_id": spec.opportunity_id,
        "decision": "REQUEST_REPLAN",
        "coverage_review_approved": False,
        "spec_id": spec.spec_id,
        "spec_hash": spec.spec_hash,
        "plan_signature": plan_signature(spec),
    }


def test_replan_converts_coverage_operations_to_emphasize_without_new_facts() -> None:
    original = _spec()
    result = build_coverage_safe_replan(
        original,
        master=_master(),
        m8_decision_item=_decision_item(original),
    )

    assert result.transformed_operation_count == 2
    assert result.replanned_spec.spec_id != original.spec_id
    assert result.replanned_spec.spec_hash != original.spec_hash
    assert result.replanned_plan_signature != result.original_plan_signature
    assert result.replanned_spec.planner_runtime_version == M9_PLANNER_RUNTIME_VERSION
    assert [operation.type for operation in result.replanned_spec.operations] == [
        OperationType.EMPHASIZE,
        OperationType.EMPHASIZE,
    ]
    assert [operation.fact_refs for operation in result.replanned_spec.operations] == [
        ("skill-a",),
        ("edu-a",),
    ]
    assert [
        operation.vacancy_requirement_refs for operation in result.replanned_spec.operations
    ] == [("REQ-1",), ("REQ-2",)]
    assert_spec_identity(result.replanned_spec)
    verification = verify_spec(result.replanned_spec, _master())
    assert verification.passed
    assert not any("CONTENT_COVERAGE_REVIEW" in reason for reason in verification.review_reasons)


def test_replan_rejects_decision_identity_drift() -> None:
    original = _spec()
    decision = _decision_item(original)
    decision["spec_hash"] = "different"

    with pytest.raises(CoverageSafeReplanError, match="M9_DECISION_SPEC_HASH_MISMATCH"):
        build_coverage_safe_replan(
            original,
            master=_master(),
            m8_decision_item=decision,
        )


def test_replan_rejects_non_replan_decision() -> None:
    original = _spec()
    decision = _decision_item(original)
    decision["decision"] = "APPROVE_COVERAGE"
    decision["coverage_review_approved"] = True

    with pytest.raises(CoverageSafeReplanError, match="M9_DECISION_NOT_REQUEST_REPLAN"):
        build_coverage_safe_replan(
            original,
            master=_master(),
            m8_decision_item=decision,
        )


def test_replan_rejects_plan_without_coverage_sensitive_operation() -> None:
    original = _spec(include_select=False)

    with pytest.raises(
        CoverageSafeReplanError,
        match="M9_REPLAN_HAS_NO_COVERAGE_SENSITIVE_OPERATION",
    ):
        build_coverage_safe_replan(
            original,
            master=_master(),
            m8_decision_item=_decision_item(original),
        )
