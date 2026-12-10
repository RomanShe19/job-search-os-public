from __future__ import annotations

from dataclasses import replace

import pytest

from resume_adaptation.hh_verification_adapter import (
    HHRequirementEvidence,
    HHVerificationEvidence,
)
from resume_adaptation.models import (
    AdaptationDecision,
    ApplicationChannel,
    Fact,
    MasterSnapshot,
    OpportunityInput,
)
from resume_adaptation.semantic_planner import (
    SemanticPlannerError,
    build_planner_payload,
    validate_plan_response,
)


def _master() -> MasterSnapshot:
    facts = {
        "PROFILE-1": Fact(
            fact_id="PROFILE-1",
            text="Delivery Manager with B2B IT implementation experience.",
            source_locator="master:profile:1",
            source_revision="rev-1",
            section_id="PROFILE",
        ),
        "EXP-1": Fact(
            fact_id="EXP-1",
            text="Launched more than 600 restaurant QR-payment implementations.",
            source_locator="master:experience:1",
            source_revision="rev-1",
            section_id="EXPERIENCE",
        ),
        "EXP-2": Fact(
            fact_id="EXP-2",
            text="Standardized onboarding stages and reduced launch time by 35%.",
            source_locator="master:experience:2",
            source_revision="rev-1",
            section_id="EXPERIENCE",
        ),
        "HEADING-1": Fact(
            fact_id="HEADING-1",
            text="ОПЫТ РАБОТЫ",
            source_locator="master:heading:1",
            source_revision="rev-1",
            section_id="EXPERIENCE_HEADING",
        ),
    }
    return MasterSnapshot("doc-1", "rev-1", "sha256:master", facts)


def _evidence() -> HHVerificationEvidence:
    return HHVerificationEvidence(
        verification_id="verify-1",
        run_completed_at="2026-09-10T07:00:00+00:00",
        source_qualification_id="qual-1",
        vacancy_id="42",
        exact_url="https://hh.ru/vacancy/42",
        title="Delivery Manager",
        company_name="Example",
        source_state="PREPARATION_REQUIRED",
        vacancy_status="LIVE",
        qualification_state="ACTIONABLE",
        verified_at="2026-09-10T06:30:00+00:00",
        evidence_digest="sha256:" + "5" * 64,
        fit="APPLY",
        cv_adaptation="LIGHT",
        final_verifier=None,
        requirements=(
            HHRequirementEvidence("HHREQ-42-01", "Implementation delivery", "CONFIRMED"),
            HHRequirementEvidence("HHREQ-42-02", "Kubernetes administration", "GAP"),
        ),
        within_exact_ttl=True,
    )


def _opportunity() -> OpportunityInput:
    evidence = _evidence()
    return OpportunityInput(
        opportunity_id="OPP-0042",
        vacancy_source_url=evidence.exact_url,
        vacancy_fingerprint=evidence.evidence_digest or "",
        vacancy_evidence_checked_at=evidence.verified_at or "",
        application_channel=ApplicationChannel.HEADHUNTER,
        source_adaptation_label="LIGHT",
    )


def _payload() -> dict[str, object]:
    return build_planner_payload(_opportunity(), _evidence(), _master())


def _light_response() -> dict[str, object]:
    return {
        "decision": "LIGHT_ADAPTATION",
        "operations": [
            {
                "op_id": "OP-1",
                "type": "EMPHASIZE",
                "section_id": "EXPERIENCE",
                "fact_refs": ["EXP-1"],
                "vacancy_requirement_refs": ["HHREQ-42-01"],
                "rationale": "Directly supports implementation delivery.",
            }
        ],
        "material_gaps": [
            {
                "requirement_ref": "HHREQ-42-02",
                "severity": "MATERIAL",
                "description": "No accepted master fact supports this requirement.",
            }
        ],
        "reason": "Emphasize the existing implementation-scale evidence.",
    }


def test_payload_exposes_only_sanitized_requirements_and_plannable_master_facts() -> None:
    payload = _payload()
    fact_ids = [item["fact_id"] for item in payload["master_facts"]]
    assert "HEADING-1" not in fact_ids
    assert "EXP-1" in fact_ids
    encoded = repr(payload)
    assert "cover_letter" not in encoded
    assert "jd_evidence" not in encoded
    assert "profile_evidence" not in encoded
    assert "company_name" not in encoded


def test_valid_light_plan_can_only_reference_existing_master_facts() -> None:
    plan = validate_plan_response(_light_response(), payload=_payload(), master=_master())
    assert plan.decision is AdaptationDecision.LIGHT_ADAPTATION
    assert plan.operations[0].fact_refs == ("EXP-1",)
    assert plan.operations[0].proposed_text is None
    assert plan.has_material_or_unknown_gap is True


def test_unknown_fact_ref_fails_closed() -> None:
    response = _light_response()
    response["operations"][0]["fact_refs"] = ["EXP-INVENTED"]
    with pytest.raises(SemanticPlannerError, match="UNKNOWN_FACT_REF"):
        validate_plan_response(response, payload=_payload(), master=_master())


def test_cross_section_fact_move_fails_closed() -> None:
    response = _light_response()
    response["operations"][0]["section_id"] = "PROFILE"
    with pytest.raises(SemanticPlannerError, match="CROSS_SECTION_FACT"):
        validate_plan_response(response, payload=_payload(), master=_master())


def test_paraphrase_or_freeform_candidate_text_is_not_accepted() -> None:
    response = _light_response()
    response["operations"][0]["type"] = "PARAPHRASE_WITHIN_FACT"
    response["operations"][0]["proposed_text"] = "Invented Kubernetes claim"
    with pytest.raises(SemanticPlannerError, match="OPERATION_SCHEMA_INVALID"):
        validate_plan_response(response, payload=_payload(), master=_master())


def test_master_sufficient_cannot_hide_operations() -> None:
    response = _light_response()
    response["decision"] = "MASTER_SUFFICIENT"
    with pytest.raises(SemanticPlannerError, match="MASTER_SUFFICIENT_HAS_OPERATIONS"):
        validate_plan_response(response, payload=_payload(), master=_master())


def test_light_requires_at_least_one_operation() -> None:
    response = _light_response()
    response["operations"] = []
    with pytest.raises(SemanticPlannerError, match="ADAPTATION_REQUIRES_OPERATION"):
        validate_plan_response(response, payload=_payload(), master=_master())


def test_material_gap_must_reference_known_requirement() -> None:
    response = _light_response()
    response["material_gaps"][0]["requirement_ref"] = "HHREQ-42-99"
    with pytest.raises(SemanticPlannerError, match="GAP_REQUIREMENT_INVALID"):
        validate_plan_response(response, payload=_payload(), master=_master())


def test_gap_requirement_cannot_be_used_to_justify_candidate_emphasis() -> None:
    response = _light_response()
    response["operations"][0]["vacancy_requirement_refs"] = ["HHREQ-42-02"]
    with pytest.raises(SemanticPlannerError, match="CITES_GAP_REQUIREMENT"):
        validate_plan_response(response, payload=_payload(), master=_master())


def test_every_upstream_gap_must_remain_explicit() -> None:
    response = _light_response()
    response["material_gaps"] = []
    with pytest.raises(SemanticPlannerError, match="GAP_ASSESSMENT_NOT_RECORDED"):
        validate_plan_response(response, payload=_payload(), master=_master())


def test_confirmed_requirement_cannot_be_relabelled_as_gap() -> None:
    response = _light_response()
    response["material_gaps"] = [
        {
            "requirement_ref": "HHREQ-42-01",
            "severity": "MATERIAL",
            "description": "Contradictory model output.",
        },
        response["material_gaps"][0],
    ]
    with pytest.raises(SemanticPlannerError, match="CONTRADICTS_CONFIRMED"):
        validate_plan_response(response, payload=_payload(), master=_master())


def test_evidence_fingerprint_mismatch_fails_before_model_call() -> None:
    opportunity = replace(_opportunity(), vacancy_fingerprint="sha256:" + "9" * 64)
    with pytest.raises(SemanticPlannerError, match="FINGERPRINT_MISMATCH"):
        build_planner_payload(opportunity, _evidence(), _master())
