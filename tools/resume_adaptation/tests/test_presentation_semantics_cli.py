from __future__ import annotations

import pytest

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
from resume_adaptation.presentation_semantics_cli import (
    PresentationSemanticsCliError,
    _coverage_approval_bound,
)
from resume_adaptation.variant_resolver import plan_signature


def _master() -> MasterSnapshot:
    return MasterSnapshot(
        master_doc_id="master-doc",
        master_revision_id="rev-1",
        master_content_hash="hash-1",
        facts={
            "skills-1": Fact(
                fact_id="skills-1",
                text="Skill one",
                source_locator="p1",
                source_revision="rev-1",
                section_id="SKILLS",
            ),
            "skills-2": Fact(
                fact_id="skills-2",
                text="Skill two",
                source_locator="p2",
                source_revision="rev-1",
                section_id="SKILLS",
            ),
        },
    )


def _spec(operation_type: OperationType):
    opportunity = OpportunityInput(
        opportunity_id="OPP-TEST",
        vacancy_source_url="https://hh.ru/vacancy/123",
        vacancy_fingerprint="vacancy-fingerprint",
        vacancy_evidence_checked_at="2026-09-14T00:00:00+00:00",
        application_channel=ApplicationChannel.HEADHUNTER,
        source_adaptation_label="light",
    )
    operation = AdaptationOperation(
        op_id="op-1",
        type=operation_type,
        section_id="SKILLS",
        fact_refs=("skills-1",),
        vacancy_requirement_refs=("REQ-1",),
        rationale="Verified relevance",
    )
    return build_spec(
        opportunity,
        _master(),
        (operation,),
        decision=AdaptationDecision.LIGHT_ADAPTATION,
    )


def _approval(spec) -> dict[str, object]:
    return {
        "opportunity_id": spec.opportunity_id,
        "decision": "APPROVE_COVERAGE",
        "coverage_review_approved": True,
        "spec_id": spec.spec_id,
        "spec_hash": spec.spec_hash,
        "plan_signature": plan_signature(spec),
    }


def test_exact_coverage_approval_binds_spec_and_plan_identity() -> None:
    spec = _spec(OperationType.SELECT)
    approval = _approval(spec)

    assert _coverage_approval_bound(spec, {spec.opportunity_id: approval}) is True

    drifted = dict(approval)
    drifted["plan_signature"] = "0" * 64
    with pytest.raises(
        PresentationSemanticsCliError,
        match="M10_COVERAGE_APPROVAL_PLAN_SIGNATURE_MISMATCH",
    ):
        _coverage_approval_bound(spec, {spec.opportunity_id: drifted})


def test_replanned_non_selective_spec_does_not_reuse_request_replan_as_approval() -> None:
    spec = _spec(OperationType.EMPHASIZE)
    decision = {
        "opportunity_id": spec.opportunity_id,
        "decision": "REQUEST_REPLAN",
        "coverage_review_approved": False,
        "spec_id": "old-spec",
        "spec_hash": "old-hash",
        "plan_signature": "old-plan",
    }

    assert _coverage_approval_bound(spec, {spec.opportunity_id: decision}) is False
