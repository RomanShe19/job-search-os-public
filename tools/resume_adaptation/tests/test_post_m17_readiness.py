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
from resume_adaptation.post_m17_readiness import (
    PostM17ReadinessBlocker,
    PostM17ReadinessError,
    build_post_m17_readiness_ledger,
)
from resume_adaptation.variant_resolver import plan_signature
from resume_adaptation.verifier import verify_spec


def _master() -> MasterSnapshot:
    facts = {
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
    }
    return MasterSnapshot("doc-1", "rev-1", "master-hash", facts)


def _baseline(opportunity_id: str) -> dict[str, object]:
    suffix = opportunity_id.split("-")[-1]
    return {
        "opportunity_id": opportunity_id,
        "effective_spec_id": f"RAS-{opportunity_id}-baseline",
        "effective_spec_hash": (suffix[-1] or "0") * 64,
        "effective_plan_signature": (suffix[-1] or "1") * 64,
        "source_projection_hash": "sha256:" + (suffix[-1] or "2") * 64,
        "coverage_gate_state": "NOT_REQUIRED",
    }


def _replacement(opportunity_id: str, *, review_required: bool):
    master = _master()
    fresh_digest = f"fresh-{opportunity_id}"
    operation = AdaptationOperation(
        op_id=f"OP-{opportunity_id}",
        type=OperationType.SELECT if review_required else OperationType.EMPHASIZE,
        section_id="SKILLS",
        fact_refs=("SKILL-1",),
        vacancy_requirement_refs=(f"REQ-{opportunity_id}",),
        rationale="Relevant accepted fact.",
    )
    opportunity = OpportunityInput(
        opportunity_id=opportunity_id,
        vacancy_source_url=f"https://hh.ru/vacancy/{opportunity_id[-2:]}",
        vacancy_fingerprint=fresh_digest,
        vacancy_evidence_checked_at="2026-09-15T06:00:00+00:00",
        application_channel=ApplicationChannel.HEADHUNTER,
        source_adaptation_label="LIGHT",
    )
    spec = build_spec(
        opportunity,
        master,
        (operation,),
        decision=AdaptationDecision.LIGHT_ADAPTATION,
    )
    verification = verify_spec(spec, master)
    assert verification.passed
    return spec, verification


def _reports():
    ids = ("OPP-0033", "OPP-0039", "OPP-0051", "OPP-0037")
    m11_items = [_baseline(opportunity_id) for opportunity_id in ids]
    m11 = {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": "effective-materialization-readiness-v1",
        "write_mode": "READ_ONLY",
        "authorization_state": "ZERO_WRITE_ONLY",
        "external_write_count": 0,
        "materialization_authority": False,
        "items": m11_items,
    }

    safe_items = []
    private_items = []
    states = {
        "OPP-0033": "LIVE_UNCHANGED_REUSED",
        "OPP-0039": "LIVE_CHANGED_REPLANNED",
        "OPP-0051": "LIVE_CHANGED_REPLANNED",
        "OPP-0037": "LIVE_CHANGED_NOT_PLANNABLE",
    }
    for opportunity_id in ids:
        baseline = next(item for item in m11_items if item["opportunity_id"] == opportunity_id)
        state = states[opportunity_id]
        replacement_spec = None
        replacement_verification = None
        replacement_signature = None
        review_reasons: list[str] = []
        replacement_id = None
        if state == "LIVE_CHANGED_REPLANNED":
            replacement_spec, replacement_verification = _replacement(
                opportunity_id,
                review_required=opportunity_id == "OPP-0039",
            )
            replacement_signature = plan_signature(replacement_spec)
            review_reasons = list(replacement_verification.review_reasons)
            replacement_id = replacement_spec.spec_id
        fresh_digest = f"fresh-{opportunity_id}"
        common = {
            "opportunity_id": opportunity_id,
            "state": state,
            "baseline_effective_spec_id": baseline["effective_spec_id"],
            "baseline_effective_spec_hash": baseline["effective_spec_hash"],
            "baseline_effective_plan_signature": baseline["effective_plan_signature"],
            "baseline_evidence_digest": f"old-{opportunity_id}",
            "fresh_evidence_digest": fresh_digest,
            "fresh_checked_at": "2026-09-15T06:00:00+00:00",
            "replacement_plan_signature": replacement_signature,
            "coverage_review_reasons": review_reasons,
        }
        safe_items.append(
            {
                **common,
                "current_planning_ready": state != "LIVE_CHANGED_NOT_PLANNABLE",
                "replacement_spec_id": replacement_id,
                "external_write_count": 0,
                "materialization_authority": False,
            }
        )
        private_items.append(
            {
                **common,
                "planning_source_verification_id": f"verify-{opportunity_id}",
                "current_evidence": {
                    "evidence_digest": fresh_digest,
                },
                "replacement_spec": (
                    None if replacement_spec is None else dataclass_to_dict(replacement_spec)
                ),
                "replacement_verification": (
                    None
                    if replacement_verification is None
                    else dataclass_to_dict(replacement_verification)
                ),
                "external_write_count": 0,
                "materialization_authority": False,
            }
        )

    common_report = {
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
        "source_m11_report_sha256": "a" * 64,
        "source_m1_report_sha256": "b" * 64,
        "target_count": 4,
        "live_unchanged_reused_count": 1,
        "live_changed_count": 3,
        "live_changed_replanned_count": 2,
        "live_changed_not_plannable_count": 1,
        "terminal_count": 0,
        "current_planning_ready_count": 3,
        "replacement_review_required_count": 1,
        "replacement_no_review_required_count": 1,
    }
    safe = {**common_report, "items": safe_items}
    private = {**common_report, "items": private_items}
    guard = {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": "current-hh-plan-reuse-semantic-input-guard-v1",
        "write_mode": "READ_ONLY",
        "authorization_state": "ZERO_WRITE_ONLY",
        "reused_semantic_input_proven_count": 1,
        "reused_semantic_input_drift_count": 0,
        "external_write_count": 0,
        "pipeline_write_count": 0,
        "hh_mutation_count": 0,
        "materialization_authority": False,
        "mutation_authority": False,
        "opportunity_ids": ["OPP-0033"],
    }
    return m11, safe, private, guard


def test_post_m17_readiness_routes_current_plans_and_blockers() -> None:
    m11, safe, private, guard = _reports()
    ledger = build_post_m17_readiness_ledger(m11, safe, private, guard, _master())
    by_id = {item.opportunity_id: item for item in ledger}

    reused = by_id["OPP-0033"]
    assert reused.current_plan_origin == "M17_REUSED_ACCEPTED_M11"
    assert reused.current_effective_spec_id == reused.baseline_effective_spec_id
    assert reused.current_source_projection_state == "INHERITED_ACCEPTED_M11"

    review = by_id["OPP-0039"]
    assert review.current_plan_origin == "M17_REPLANNED"
    assert review.current_coverage_gate_state == "REVIEW_REQUIRED"
    assert review.current_source_projection_hash is None
    assert PostM17ReadinessBlocker.CURRENT_COVERAGE_REVIEW_REQUIRED in review.blockers

    clear = by_id["OPP-0051"]
    assert clear.current_coverage_gate_state == "NOT_REQUIRED"
    assert clear.current_source_projection_state == "PROVEN_CURRENT_REPLAN"
    assert clear.current_source_projection_hash is not None

    blocked = by_id["OPP-0037"]
    assert blocked.current_planning_ready is False
    assert blocked.blockers == (PostM17ReadinessBlocker.CURRENT_NOT_PLANNABLE,)

    assert sum(item.current_planning_ready for item in ledger) == 3
    assert all(item.external_write_count == 0 for item in ledger)
    assert all(item.materialization_authority is False for item in ledger)


def test_reused_guard_must_cover_exact_reused_cohort() -> None:
    m11, safe, private, guard = _reports()
    guard["opportunity_ids"] = []
    guard["reused_semantic_input_proven_count"] = 0

    with pytest.raises(PostM17ReadinessError, match="M18_M17_GUARD_COHORT_MISMATCH"):
        build_post_m17_readiness_ledger(m11, safe, private, guard, _master())


def test_replanned_baseline_must_still_bind_to_m11_effective_identity() -> None:
    m11, safe, private, guard = _reports()
    changed_safe = next(item for item in safe["items"] if item["opportunity_id"] == "OPP-0051")
    changed_private = next(
        item for item in private["items"] if item["opportunity_id"] == "OPP-0051"
    )
    changed_safe["baseline_effective_spec_hash"] = "f" * 64
    changed_private["baseline_effective_spec_hash"] = "f" * 64

    with pytest.raises(PostM17ReadinessError, match="M18_.*M11_IDENTITY_DRIFT"):
        build_post_m17_readiness_ledger(m11, safe, private, guard, _master())


def test_safe_private_replacement_identity_drift_fails_closed() -> None:
    m11, safe, private, guard = _reports()
    private_item = next(
        item for item in private["items"] if item["opportunity_id"] == "OPP-0051"
    )
    private_item["replacement_plan_signature"] = "0" * 64

    with pytest.raises(
        PostM17ReadinessError,
        match="M18_M17_REPORT_PAIR_ITEM_DRIFT:OPP-0051:replacement_plan_signature",
    ):
        build_post_m17_readiness_ledger(m11, safe, private, guard, _master())


def test_private_only_not_plannable_replacement_fails_report_pair_binding() -> None:
    m11, safe, private, guard = _reports()
    private_item = next(
        item for item in private["items"] if item["opportunity_id"] == "OPP-0037"
    )
    private_item["replacement_spec"] = deepcopy(
        next(item for item in private["items"] if item["opportunity_id"] == "OPP-0051")[
            "replacement_spec"
        ]
    )

    with pytest.raises(
        PostM17ReadinessError,
        match="M18_M17_REPORT_PAIR_ITEM_DRIFT:OPP-0037:replacement_spec_id",
    ):
        build_post_m17_readiness_ledger(m11, safe, private, guard, _master())


def test_not_plannable_cannot_smuggle_replacement_spec() -> None:
    m11, safe, private, guard = _reports()
    private_item = next(
        item for item in private["items"] if item["opportunity_id"] == "OPP-0037"
    )
    safe_item = next(
        item for item in safe["items"] if item["opportunity_id"] == "OPP-0037"
    )
    replacement = deepcopy(
        next(item for item in private["items"] if item["opportunity_id"] == "OPP-0051")[
            "replacement_spec"
        ]
    )
    assert replacement is not None
    private_item["replacement_spec"] = replacement
    safe_item["replacement_spec_id"] = replacement["spec_id"]

    with pytest.raises(PostM17ReadinessError, match="M18_NOT_PLANNABLE_REPLACEMENT_PRESENT"):
        build_post_m17_readiness_ledger(m11, safe, private, guard, _master())
