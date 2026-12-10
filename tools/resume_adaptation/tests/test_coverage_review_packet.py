from __future__ import annotations

import json

import pytest

from resume_adaptation.coverage_review_packet import (
    CoverageReviewPacketError,
    build_coverage_review_packet,
)
from resume_adaptation.hh_verification_adapter import (
    HHRequirementEvidence,
    HHVerificationEvidence,
)
from resume_adaptation.models import (
    AdaptationDecision,
    AdaptationOperation,
    ApplicationChannel,
    Fact,
    MasterSnapshot,
    OperationType,
    OpportunityInput,
    dataclass_to_dict,
)
from resume_adaptation.planner import build_spec
from resume_adaptation.variant_resolver import plan_signature
from resume_adaptation.verifier import verify_spec


def _master() -> MasterSnapshot:
    facts = {
        "skill-a": Fact(
            fact_id="skill-a",
            text="Verified skill A.",
            source_locator="gdoc:test:1",
            source_revision="rev-1",
            section_id="SKILLS",
        ),
        "skill-b": Fact(
            fact_id="skill-b",
            text="Verified skill B.",
            source_locator="gdoc:test:2",
            source_revision="rev-1",
            section_id="SKILLS",
        ),
        "skill-c": Fact(
            fact_id="skill-c",
            text="Verified skill C that must remain visible to the reviewer.",
            source_locator="gdoc:test:3",
            source_revision="rev-1",
            section_id="SKILLS",
        ),
    }
    return MasterSnapshot(
        master_doc_id="master-doc",
        master_revision_id="rev-1",
        master_content_hash="master-hash",
        facts=facts,
    )


def _spec(
    *,
    channel: ApplicationChannel = ApplicationChannel.HEADHUNTER,
    operation_type: OperationType = OperationType.SELECT,
):
    opportunity = OpportunityInput(
        opportunity_id="OPP-0001",
        vacancy_source_url="https://hh.ru/vacancy/123",
        vacancy_fingerprint="sha256:" + "1" * 64,
        vacancy_evidence_checked_at="2026-09-11T10:00:00+00:00",
        application_channel=channel,
        source_adaptation_label="LIGHT",
    )
    operation = AdaptationOperation(
        op_id="op-coverage",
        type=operation_type,
        section_id="SKILLS",
        fact_refs=("skill-a", "skill-b"),
        vacancy_requirement_refs=("REQ-1",),
        rationale="Focus the skills section on the verified vacancy requirement.",
    )
    return build_spec(
        opportunity,
        _master(),
        (operation,),
        decision=AdaptationDecision.LIGHT_ADAPTATION,
    )


def _evidence() -> HHVerificationEvidence:
    return HHVerificationEvidence(
        verification_id="verification-1",
        run_completed_at="2026-09-11T10:01:00+00:00",
        source_qualification_id="qualification-1",
        vacancy_id="123",
        exact_url="https://hh.ru/vacancy/123",
        title="Synthetic role",
        company_name="Synthetic company",
        source_state="READY",
        vacancy_status="LIVE",
        qualification_state="QUALIFIED",
        verified_at="2026-09-11T10:00:00+00:00",
        evidence_digest="sha256:" + "1" * 64,
        fit="APPLY",
        cv_adaptation="LIGHT",
        final_verifier="PASS",
        requirements=(
            HHRequirementEvidence(
                requirement_ref="REQ-1",
                requirement="Synthetic requirement text that is local-private.",
                assessment="CONFIRMED",
            ),
        ),
        within_exact_ttl=False,
    )


def _report(
    *,
    channel: ApplicationChannel = ApplicationChannel.HEADHUNTER,
    operation_type: OperationType = OperationType.SELECT,
):
    spec = _spec(channel=channel, operation_type=operation_type)
    verification = verify_spec(spec, _master())
    return {
        "write_mode": "READ_ONLY",
        "external_write_count": 0,
        "items": [
            {
                "opportunity_id": spec.opportunity_id,
                "vacancy_id": "123",
                "state": "PLANNED",
                "spec": dataclass_to_dict(spec),
                "verification": dataclass_to_dict(verification),
                "plan_signature": plan_signature(spec),
                "material_gaps": [],
            }
        ],
    }


def test_builds_safe_summary_and_private_packet_without_approval() -> None:
    result = build_coverage_review_packet(
        _report(),
        master=_master(),
        verification_evidence=(_evidence(),),
    )

    safe = result.safe_report
    private = result.private_packet
    assert safe["state"] == "PASS"
    assert safe["review_case_count"] == 1
    assert safe["triggering_operation_count"] == 1
    assert safe["triggering_operation_type_counts"] == {"SELECT": 1}
    assert safe["human_approval_authority"] is False
    assert safe["materialization_authority"] is False
    assert safe["external_write_count"] == 0
    assert safe["items"][0]["review_state"] == "PENDING_HUMAN_REVIEW"
    assert safe["items"][0]["human_approval_authority"] is False
    assert safe["items"][0]["operations"][0]["non_targeted_baseline_fact_count"] == 1
    assert safe["items"][0]["review_reasons"] == [
        "op-coverage:CONTENT_COVERAGE_REVIEW"
    ]

    safe_serialized = json.dumps(safe, ensure_ascii=False, sort_keys=True)
    assert "Verified skill A" not in safe_serialized
    assert "Synthetic requirement text" not in safe_serialized
    assert "Synthetic company" not in safe_serialized
    assert "Focus the skills section" not in safe_serialized

    private_serialized = json.dumps(private, ensure_ascii=False, sort_keys=True)
    assert "Verified skill A" in private_serialized
    assert "Verified skill C" in private_serialized
    assert "Synthetic requirement text" in private_serialized
    assert "Synthetic company" in private_serialized
    assert private["human_approval_authority"] is False
    assert private["review_state"] == "PENDING_HUMAN_REVIEW"
    assert "APPROVE_COVERAGE" in private["items"][0]["allowed_decisions"]


def test_select_non_targeted_facts_are_not_described_as_omitted() -> None:
    result = build_coverage_review_packet(
        _report(operation_type=OperationType.SELECT),
        master=_master(),
        verification_evidence=(_evidence(),),
    )
    operation = result.private_packet["items"][0]["operations"][0]
    assert "NOT presumed omitted" in operation["semantic_warning"]
    assert [item["fact_id"] for item in operation["non_targeted_baseline_facts"]] == [
        "skill-c"
    ]


def test_omit_targets_are_distinguished_from_non_targeted_baseline() -> None:
    result = build_coverage_review_packet(
        _report(operation_type=OperationType.OMIT),
        master=_master(),
        verification_evidence=(_evidence(),),
    )
    operation = result.private_packet["items"][0]["operations"][0]
    assert "explicit OMIT candidates" in operation["semantic_warning"]
    assert [item["fact_id"] for item in operation["targeted_facts"]] == [
        "skill-a",
        "skill-b",
    ]
    assert [item["fact_id"] for item in operation["non_targeted_baseline_facts"]] == [
        "skill-c"
    ]


def test_reported_review_reason_drift_is_rejected() -> None:
    report = _report()
    report["items"][0]["verification"]["review_reasons"] = []

    with pytest.raises(CoverageReviewPacketError, match="M7_REVIEW_REASON_DRIFT"):
        build_coverage_review_packet(
            report,
            master=_master(),
            verification_evidence=(_evidence(),),
        )


def test_reported_extra_noncoverage_review_reason_is_preserved_and_must_match() -> None:
    report = _report()
    report["items"][0]["verification"]["review_reasons"].append("EXTRA_REVIEW")

    with pytest.raises(CoverageReviewPacketError, match="M7_REVIEW_REASON_DRIFT"):
        build_coverage_review_packet(
            report,
            master=_master(),
            verification_evidence=(_evidence(),),
        )


def test_non_hh_spec_is_rejected() -> None:
    with pytest.raises(CoverageReviewPacketError, match="M7_NON_HH_SPEC"):
        build_coverage_review_packet(
            _report(channel=ApplicationChannel.DIRECT_EMPLOYER),
            master=_master(),
            verification_evidence=(_evidence(),),
        )


def test_evidence_binding_drift_is_rejected() -> None:
    evidence = _evidence()
    drifted = HHVerificationEvidence(
        **{
            **evidence.__dict__,
            "evidence_digest": "sha256:" + "2" * 64,
        }
    )
    with pytest.raises(CoverageReviewPacketError, match="M7_EVIDENCE_DIGEST_MISMATCH"):
        build_coverage_review_packet(
            _report(),
            master=_master(),
            verification_evidence=(drifted,),
        )
