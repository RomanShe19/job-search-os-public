from __future__ import annotations

from dataclasses import replace

import pytest

from resume_adaptation.hh_verification_adapter import HHVerificationEvidence
from resume_adaptation.materialization_from_m1 import (
    M1MaterializationBridgeError,
    candidates_from_m1_report,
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


def _master() -> MasterSnapshot:
    fact = Fact(
        fact_id="EXP-1",
        text="Verified delivery fact.",
        source_locator="master:1",
        source_revision="rev-1",
        section_id="EXPERIENCE",
    )
    return MasterSnapshot("doc-1", "rev-1", "master-hash", {fact.fact_id: fact})


def _spec():
    master = _master()
    opportunity = OpportunityInput(
        opportunity_id="OPP-0042",
        vacancy_source_url="https://hh.ru/vacancy/42",
        vacancy_fingerprint="sha256:evidence",
        vacancy_evidence_checked_at="2026-09-11T08:00:00+00:00",
        application_channel=ApplicationChannel.HEADHUNTER,
        source_adaptation_label="LIGHT",
    )
    operation = AdaptationOperation(
        op_id="OP-1",
        type=OperationType.EMPHASIZE,
        section_id="EXPERIENCE",
        fact_refs=("EXP-1",),
        vacancy_requirement_refs=("REQ-1",),
        rationale="Verified relevance.",
    )
    return build_spec(
        opportunity,
        master,
        (operation,),
        decision=AdaptationDecision.LIGHT_ADAPTATION,
    )


def _evidence(*, within_ttl: bool = False) -> HHVerificationEvidence:
    return HHVerificationEvidence(
        verification_id="verify-1",
        run_completed_at="2026-09-11T08:05:00+00:00",
        source_qualification_id="qual-1",
        vacancy_id="42",
        exact_url="https://hh.ru/vacancy/42",
        title="Synthetic",
        company_name="Synthetic",
        source_state="PREPARATION_REQUIRED",
        vacancy_status="LIVE",
        qualification_state="ACTIONABLE",
        verified_at="2026-09-11T08:00:00+00:00",
        evidence_digest="sha256:evidence",
        fit="APPLY",
        cv_adaptation="LIGHT",
        final_verifier=None,
        requirements=(),
        within_exact_ttl=within_ttl,
    )


def _report(spec=None):
    accepted = spec or _spec()
    return {
        "write_mode": "READ_ONLY",
        "external_write_count": 0,
        "items": [
            {
                "opportunity_id": "OPP-0042",
                "vacancy_id": "42",
                "state": "PLANNED",
                "spec": dataclass_to_dict(accepted),
                "plan_signature": plan_signature(accepted),
            }
        ],
    }


def test_bridge_preserves_expired_freshness_as_zero_write_precondition() -> None:
    candidates = candidates_from_m1_report(
        _report(),
        master=_master(),
        verification_evidence=(_evidence(within_ttl=False),),
    )
    assert len(candidates) == 1
    assert candidates[0].freshness.within_materialization_ttl is False
    assert candidates[0].expected_content_hash is None
    assert candidates[0].inventory == ()
    assert candidates[0].human_gates.reusable_variant_approved is False


def test_bridge_rejects_tampered_spec_identity() -> None:
    tampered = replace(_spec(), spec_hash="tampered")
    with pytest.raises(M1MaterializationBridgeError, match="SPEC_IDENTITY_FAILED"):
        candidates_from_m1_report(
            _report(tampered),
            master=_master(),
            verification_evidence=(_evidence(),),
        )


def test_bridge_rejects_changed_verification_digest() -> None:
    with pytest.raises(M1MaterializationBridgeError, match="EVIDENCE_DIGEST_MISMATCH"):
        candidates_from_m1_report(
            _report(),
            master=_master(),
            verification_evidence=(replace(_evidence(), evidence_digest="sha256:changed"),),
        )


def test_bridge_rejects_partial_or_failed_m1_report() -> None:
    report = _report()
    report["items"][0]["state"] = "PLANNER_FAILED"
    with pytest.raises(M1MaterializationBridgeError, match="ITEM_NOT_PLANNED"):
        candidates_from_m1_report(
            report,
            master=_master(),
            verification_evidence=(_evidence(),),
        )
