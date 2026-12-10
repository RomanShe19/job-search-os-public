from __future__ import annotations

from copy import deepcopy

import pytest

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
from resume_adaptation.post_m20_readiness import (
    PostM20ReadinessError,
    build_post_m20_readiness_report,
)
from resume_adaptation.variant_resolver import plan_signature


_REVIEW_IDS = ("OPP-0039", "OPP-0050", "OPP-0071")
_UNIVERSAL = [
    "HH_NATIVE_CONTENT_IDENTITY_UNPROVEN",
    "HH_INVENTORY_VERSION_IDENTITY_UNPROVEN",
    "HH_WRITE_SURFACE_UNPROVEN",
    "HH_POST_WRITE_READBACK_UNPROVEN",
]


def _master() -> MasterSnapshot:
    return MasterSnapshot(
        "doc-1",
        "rev-1",
        "master-hash",
        {
            "SKILL-1": Fact(
                fact_id="SKILL-1",
                text="Delivery management",
                source_locator="master:skills:1",
                source_revision="rev-1",
                section_id="SKILLS",
            ),
            "SKILL-2": Fact(
                fact_id="SKILL-2",
                text="Stakeholder management",
                source_locator="master:skills:2",
                source_revision="rev-1",
                section_id="SKILLS",
            ),
        },
    )


def _review_spec(opportunity_id: str):
    vacancy_id = opportunity_id.split("-")[-1]
    operation = AdaptationOperation(
        op_id=f"OP-{opportunity_id}-SELECT",
        type=OperationType.SELECT,
        section_id="SKILLS",
        fact_refs=("SKILL-1",),
        vacancy_requirement_refs=(f"REQ-{opportunity_id}",),
        rationale="Relevant accepted fact.",
    )
    opportunity = OpportunityInput(
        opportunity_id=opportunity_id,
        vacancy_source_url=f"https://hh.ru/vacancy/{int(vacancy_id)}",
        vacancy_fingerprint=f"fresh-{opportunity_id}",
        vacancy_evidence_checked_at="2026-09-15T06:00:00+00:00",
        application_channel=ApplicationChannel.HEADHUNTER,
        source_adaptation_label="LIGHT",
    )
    return build_spec(
        opportunity,
        _master(),
        (operation,),
        decision=AdaptationDecision.LIGHT_ADAPTATION,
    )


def _reports():
    ids = tuple(f"OPP-{number:04d}" for number in range(33, 72))
    specs = {opportunity_id: _review_spec(opportunity_id) for opportunity_id in _REVIEW_IDS}

    m18_items: list[dict[str, object]] = []
    m17_items: list[dict[str, object]] = []
    m19_items: list[dict[str, object]] = []
    m20_items: list[dict[str, object]] = []

    for opportunity_id in ids:
        if opportunity_id in _REVIEW_IDS:
            spec = specs[opportunity_id]
            signature = plan_signature(spec)
            m18_items.append(
                {
                    "opportunity_id": opportunity_id,
                    "current_plan_origin": "M17_REPLANNED",
                    "current_effective_spec_id": spec.spec_id,
                    "current_effective_spec_hash": spec.spec_hash,
                    "current_effective_plan_signature": signature,
                    "current_evidence_digest": spec.vacancy_fingerprint,
                    "current_planning_state": "READY_REPLANNED",
                    "current_coverage_gate_state": "REVIEW_REQUIRED",
                    "current_source_projection_state": "PENDING_CURRENT_COVERAGE_REVIEW",
                    "current_source_projection_hash": None,
                    "blockers": ["CURRENT_COVERAGE_REVIEW_REQUIRED", *_UNIVERSAL],
                }
            )
            m17_items.append(
                {
                    "opportunity_id": opportunity_id,
                    "state": "LIVE_CHANGED_REPLANNED",
                    "replacement_spec": dataclass_to_dict(spec),
                }
            )
            identity = {
                "opportunity_id": opportunity_id,
                "spec_id": spec.spec_id,
                "spec_hash": spec.spec_hash,
                "plan_signature": signature,
            }
            m19_items.append(
                {
                    **identity,
                    "review_state": "PENDING_HUMAN_REVIEW",
                }
            )
            m20_items.append(
                {
                    **identity,
                    "decision": "APPROVE_COVERAGE",
                    "coverage_review_approved": True,
                }
            )
        elif opportunity_id == "OPP-0037":
            m18_items.append(
                {
                    "opportunity_id": opportunity_id,
                    "current_effective_spec_id": None,
                    "current_effective_spec_hash": None,
                    "current_effective_plan_signature": None,
                    "current_planning_state": "BLOCKED_NOT_PLANNABLE",
                    "current_coverage_gate_state": "NOT_APPLICABLE",
                    "current_source_projection_state": "NOT_APPLICABLE_CURRENT_NOT_PLANNABLE",
                    "current_source_projection_hash": None,
                    "blockers": ["CURRENT_NOT_PLANNABLE"],
                }
            )
            m17_items.append({"opportunity_id": opportunity_id})
        else:
            suffix = opportunity_id.split("-")[-1]
            m18_items.append(
                {
                    "opportunity_id": opportunity_id,
                    "current_effective_spec_id": f"RAS-{opportunity_id}-baseline",
                    "current_effective_spec_hash": suffix[-1] * 64,
                    "current_effective_plan_signature": suffix[-1] * 64,
                    "current_planning_state": "READY_REUSED",
                    "current_coverage_gate_state": "NOT_REQUIRED",
                    "current_source_projection_state": "INHERITED_ACCEPTED_M11",
                    "current_source_projection_hash": "sha256:" + suffix[-1] * 64,
                    "blockers": list(_UNIVERSAL),
                }
            )
            m17_items.append({"opportunity_id": opportunity_id})

    m18 = {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": "post-m17-current-readiness-v1",
        "write_mode": "READ_ONLY",
        "authorization_state": "ZERO_WRITE_ONLY",
        "external_write_count": 0,
        "pipeline_write_count": 0,
        "hh_mutation_count": 0,
        "materialization_authority": False,
        "mutation_authority": False,
        "current_coverage_review_required_count": 3,
        "items": m18_items,
    }
    m17 = {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": "current-hh-plan-reconciliation-v1",
        "write_mode": "READ_ONLY",
        "authorization_state": "ZERO_WRITE_ONLY",
        "external_write_count": 0,
        "pipeline_write_count": 0,
        "hh_mutation_count": 0,
        "materialization_authority": False,
        "mutation_authority": False,
        "items": m17_items,
    }
    private_hash = "d" * 64
    m19 = {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": "current-coverage-review-packet-v1",
        "write_mode": "READ_ONLY",
        "authorization_state": "ZERO_WRITE_ONLY",
        "review_case_count": 3,
        "pending_review_case_count": 3,
        "external_write_count": 0,
        "pipeline_write_count": 0,
        "hh_mutation_count": 0,
        "materialization_authority": False,
        "mutation_authority": False,
        "human_approval_authority": False,
        "private_packet_sha256": private_hash,
        "items": m19_items,
    }
    m20 = {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": "current-coverage-review-decision-v1",
        "write_mode": "READ_ONLY",
        "authorization_state": "ZERO_WRITE_ONLY",
        "source_m19_safe_report_sha256": "c" * 64,
        "source_m19_private_packet_sha256": private_hash,
        "decision_count": 3,
        "approved_coverage_count": 3,
        "rejected_plan_count": 0,
        "request_replan_count": 0,
        "all_cases_decided": True,
        "coverage_review_decision_authority": True,
        "decision_authority_scope": "EXACT_BOUND_PLAN_IDENTITIES_ONLY",
        "external_write_count": 0,
        "pipeline_write_count": 0,
        "hh_mutation_count": 0,
        "materialization_authority": False,
        "mutation_authority": False,
        "items": m20_items,
    }
    return m18, m17, m19, m20


def test_integrates_three_exact_approvals_and_recomputes_projections() -> None:
    m18, m17, m19, m20 = _reports()
    report = build_post_m20_readiness_report(
        m18,
        m17,
        m19,
        m20,
        master=_master(),
        actual_m19_safe_sha256="c" * 64,
    )

    assert report["candidate_count"] == 39
    assert report["current_planning_ready_count"] == 38
    assert report["current_not_plannable_count"] == 1
    assert report["current_coverage_review_required_count"] == 0
    assert report["current_source_projection_ready_count"] == 38
    assert report["recomputed_after_m20_approval_count"] == 3
    assert report["ready_for_explicit_authorization_count"] == 0

    by_id = {item["opportunity_id"]: item for item in report["items"]}
    for opportunity_id in _REVIEW_IDS:
        item = by_id[opportunity_id]
        assert item["current_coverage_gate_state"] == "SATISFIED_BY_M20_EXPLICIT_APPROVAL"
        assert item["current_source_projection_state"] == "RECOMPUTED_AFTER_M20_APPROVAL"
        assert item["current_source_projection_hash"].startswith("sha256:")
        assert "CURRENT_COVERAGE_REVIEW_REQUIRED" not in item["blockers"]
        assert item["m20_coverage_decision_bound"] is True


def test_exact_plan_identity_drift_fails_closed() -> None:
    m18, m17, m19, m20 = _reports()
    m20 = deepcopy(m20)
    m20["items"][0]["plan_signature"] = "f" * 64

    with pytest.raises(PostM20ReadinessError, match="M21_EXACT_PLAN_IDENTITY_DRIFT"):
        build_post_m20_readiness_report(
            m18,
            m17,
            m19,
            m20,
            master=_master(),
            actual_m19_safe_sha256="c" * 64,
        )


def test_non_approval_decision_fails_closed() -> None:
    m18, m17, m19, m20 = _reports()
    m20 = deepcopy(m20)
    m20["approved_coverage_count"] = 2
    m20["request_replan_count"] = 1
    m20["items"][0]["decision"] = "REQUEST_REPLAN"
    m20["items"][0]["coverage_review_approved"] = False

    with pytest.raises(PostM20ReadinessError, match="M21_M20_APPROVAL_COUNT_DRIFT"):
        build_post_m20_readiness_report(
            m18,
            m17,
            m19,
            m20,
            master=_master(),
            actual_m19_safe_sha256="c" * 64,
        )


def test_m19_hash_drift_fails_closed() -> None:
    m18, m17, m19, m20 = _reports()

    with pytest.raises(PostM20ReadinessError, match="M21_M20_M19_SAFE_HASH_DRIFT"):
        build_post_m20_readiness_report(
            m18,
            m17,
            m19,
            m20,
            master=_master(),
            actual_m19_safe_sha256="e" * 64,
        )
