from __future__ import annotations

import copy

import pytest

from resume_adaptation.reusable_variant_proposal import (
    ReusableVariantProposalError,
    build_reusable_variant_groups,
)


def _m1_item(
    opportunity_id: str,
    signature: str,
    *,
    severities: tuple[str, ...] = (),
) -> dict[str, object]:
    return {
        "opportunity_id": opportunity_id,
        "state": "PLANNED",
        "runtime_decision": "LIGHT_ADAPTATION",
        "plan_signature": signature,
        "material_gaps": [
            {
                "requirement_ref": f"REQ-{index}",
                "severity": severity,
                "description": "local-only prose ignored by M12",
            }
            for index, severity in enumerate(severities, start=1)
        ],
    }


def _m11_item(
    opportunity_id: str,
    signature: str,
    *,
    origin: str = "M1_ACCEPTED",
    coverage_state: str = "NOT_REQUIRED",
) -> dict[str, object]:
    return {
        "opportunity_id": opportunity_id,
        "spec_origin": origin,
        "effective_plan_signature": signature,
        "semantic_identity_state": "PROVEN_BY_ACCEPTED_M10",
        "source_projection_state": "PROVEN_BY_ACCEPTED_M10",
        "coverage_gate_state": coverage_state,
        "reusable_variant_state": "NOT_APPROVED",
        "external_write_count": 0,
        "materialization_authority": False,
    }


def _reports() -> tuple[dict[str, object], dict[str, object]]:
    signature = "a" * 64
    singleton_signature = "b" * 64
    m1_items = [
        _m1_item("OPP-0001", signature),
        _m1_item("OPP-0002", signature, severities=("MINOR",)),
        _m1_item("OPP-0003", singleton_signature),
    ]
    m11_items = [
        _m11_item("OPP-0001", signature),
        _m11_item("OPP-0002", signature, coverage_state="SATISFIED"),
        _m11_item("OPP-0003", singleton_signature),
    ]
    m1 = {
        "schema_version": 1,
        "write_mode": "READ_ONLY",
        "external_write_count": 0,
        "candidate_count": len(m1_items),
        "items": m1_items,
    }
    m11 = {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": "effective-materialization-readiness-v1",
        "write_mode": "READ_ONLY",
        "authorization_state": "ZERO_WRITE_ONLY",
        "external_write_count": 0,
        "materialization_authority": False,
        "master_revision_id": "rev-1",
        "master_content_hash": "master-hash",
        "effective_candidate_count": len(m11_items),
        "items": m11_items,
    }
    return m11, m1


def test_exact_repeated_gap_safe_group_becomes_unapproved_human_review_candidate() -> None:
    m11, m1 = _reports()

    groups = build_reusable_variant_groups(m11, m1)

    repeated = next(group for group in groups if group.member_count == 2)
    singleton = next(group for group in groups if group.member_count == 1)
    assert repeated.opportunity_ids == ("OPP-0001", "OPP-0002")
    assert repeated.eligible_for_human_variant_review is True
    assert repeated.requires_human_approval is True
    assert repeated.proposal_id is not None
    assert repeated.reusable_variant_approved is False
    assert repeated.approved_variant_ref is None
    assert repeated.blockers == ()
    assert singleton.eligible_for_human_variant_review is False
    assert singleton.blockers == ("SINGLETON_TRANSFORMATION",)


def test_material_or_unknown_gap_blocks_repeated_group() -> None:
    m11, m1 = _reports()
    m1["items"][1]["material_gaps"] = [  # type: ignore[index]
        {"requirement_ref": "REQ-X", "severity": "MATERIAL", "description": "gap"}
    ]

    repeated = next(
        group
        for group in build_reusable_variant_groups(m11, m1)
        if group.member_count == 2
    )

    assert repeated.eligible_for_human_variant_review is False
    assert repeated.proposal_id is None
    assert repeated.material_or_unknown_gap_member_count == 1
    assert repeated.blockers == ("MATERIAL_OR_UNKNOWN_GAP",)


def test_coverage_not_clear_blocks_repeated_group() -> None:
    m11, m1 = _reports()
    m11["items"][1]["coverage_gate_state"] = "PENDING"  # type: ignore[index]

    repeated = next(
        group
        for group in build_reusable_variant_groups(m11, m1)
        if group.member_count == 2
    )

    assert repeated.eligible_for_human_variant_review is False
    assert repeated.coverage_gate_clear_count == 1
    assert repeated.blockers == ("COVERAGE_GATE_NOT_CLEAR",)


def test_m9_replanned_member_requires_changed_effective_signature() -> None:
    m11, m1 = _reports()
    m11["items"][2]["spec_origin"] = "M9_REPLANNED"  # type: ignore[index]

    with pytest.raises(ReusableVariantProposalError, match="M12_REPLAN_SIGNATURE_NOT_CHANGED"):
        build_reusable_variant_groups(m11, m1)


def test_m1_accepted_member_rejects_signature_drift() -> None:
    m11, m1 = _reports()
    m11["items"][2]["effective_plan_signature"] = "c" * 64  # type: ignore[index]

    with pytest.raises(ReusableVariantProposalError, match="M12_UNEXPECTED_PLAN_SIGNATURE_DRIFT"):
        build_reusable_variant_groups(m11, m1)


def test_unknown_gap_severity_fails_closed() -> None:
    m11, m1 = _reports()
    m1["items"][0]["material_gaps"] = [  # type: ignore[index]
        {"requirement_ref": "REQ-X", "severity": "CRITICAL", "description": "gap"}
    ]

    with pytest.raises(ReusableVariantProposalError, match="M12_M1_GAP_SEVERITY_UNSUPPORTED"):
        build_reusable_variant_groups(m11, m1)


def test_duplicate_m11_opportunity_fails_closed() -> None:
    m11, m1 = _reports()
    duplicate = copy.deepcopy(m11["items"][0])  # type: ignore[index]
    m11["items"].append(duplicate)  # type: ignore[union-attr]
    m11["effective_candidate_count"] = 4

    with pytest.raises(ReusableVariantProposalError, match="M12_M1_M11_COHORT_COUNT_MISMATCH"):
        build_reusable_variant_groups(m11, m1)


def test_preexisting_variant_approval_state_is_not_accepted() -> None:
    m11, m1 = _reports()
    m11["items"][0]["reusable_variant_state"] = "APPROVED"  # type: ignore[index]

    with pytest.raises(ReusableVariantProposalError, match="M12_PREEXISTING_VARIANT_STATE_INVALID"):
        build_reusable_variant_groups(m11, m1)
