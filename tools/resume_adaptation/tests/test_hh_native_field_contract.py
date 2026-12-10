from __future__ import annotations

from dataclasses import replace

import pytest

from resume_adaptation.hh_native_field_contract import (
    HHFieldFamily,
    HHFieldOwnership,
    HHNativeFieldBlocker,
    HHNativeFieldContractError,
    assess_hh_native_field_contract,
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


def _master() -> MasterSnapshot:
    facts = {
        "experience-a": Fact(
            fact_id="experience-a",
            text="Verified experience fact.",
            source_locator="gdoc:test:1",
            source_revision="rev-1",
            section_id="EXPERIENCE",
        ),
        "skills-a": Fact(
            fact_id="skills-a",
            text="Verified skill fact.",
            source_locator="gdoc:test:2",
            source_revision="rev-1",
            section_id="SKILLS",
        ),
        "profile-a": Fact(
            fact_id="profile-a",
            text="Verified profile fact.",
            source_locator="gdoc:test:3",
            source_revision="rev-1",
            section_id="PROFILE",
        ),
    }
    return MasterSnapshot(
        master_doc_id="master-doc",
        master_revision_id="rev-1",
        master_content_hash="master-hash",
        facts=facts,
    )


def _spec(
    section_id: str,
    fact_ref: str,
    *,
    channel: ApplicationChannel = ApplicationChannel.HEADHUNTER,
):
    opportunity = OpportunityInput(
        opportunity_id="OPP-0001",
        vacancy_source_url="https://hh.ru/vacancy/1",
        vacancy_fingerprint="vacancy-hash",
        vacancy_evidence_checked_at="2026-09-14T00:00:00+00:00",
        application_channel=channel,
        source_adaptation_label="LIGHT",
    )
    operation = AdaptationOperation(
        op_id="op-1",
        type=OperationType.EMPHASIZE,
        section_id=section_id,
        fact_refs=(fact_ref,),
        vacancy_requirement_refs=("req-1",),
    )
    return build_spec(
        opportunity,
        _master(),
        (operation,),
        decision=AdaptationDecision.LIGHT_ADAPTATION,
    )


def test_experience_is_profile_shared_and_requires_isolation() -> None:
    assessment = assess_hh_native_field_contract(
        _spec("EXPERIENCE", "experience-a"),
        _master(),
    )

    operation = assessment.operations[0]
    assert operation.field_family is HHFieldFamily.WORK_EXPERIENCE
    assert operation.ownership is HHFieldOwnership.PROFILE_SHARED_WITH_RESUME_VISIBILITY
    assert HHNativeFieldBlocker.SHARED_PROFILE_ISOLATION_REQUIRED in operation.blockers
    assert HHNativeFieldBlocker.HH_FIELD_KEY_UNPROVEN in operation.blockers
    assert HHNativeFieldBlocker.HH_WRITE_SURFACE_UNPROVEN in assessment.blockers
    assert HHNativeFieldBlocker.HH_NATIVE_CONTENT_IDENTITY_UNPROVEN in assessment.blockers
    assert assessment.expected_content_hash is None
    assert assessment.external_write_count == 0
    assert assessment.materialization_authority is False
    assert assessment.isolation_ready is False


def test_skills_is_resume_local_but_machine_field_key_remains_unproven() -> None:
    assessment = assess_hh_native_field_contract(
        _spec("SKILLS", "skills-a"),
        _master(),
    )

    operation = assessment.operations[0]
    assert operation.field_family is HHFieldFamily.SKILLS
    assert operation.ownership is HHFieldOwnership.RESUME_LOCAL_OR_OVERRIDE
    assert HHNativeFieldBlocker.SHARED_PROFILE_ISOLATION_REQUIRED not in operation.blockers
    assert operation.blockers == (HHNativeFieldBlocker.HH_FIELD_KEY_UNPROVEN,)


def test_profile_target_stays_unresolved_instead_of_assuming_about_field() -> None:
    assessment = assess_hh_native_field_contract(
        _spec("PROFILE", "profile-a"),
        _master(),
    )

    operation = assessment.operations[0]
    assert operation.field_family is HHFieldFamily.UNRESOLVED
    assert operation.ownership is HHFieldOwnership.UNRESOLVED
    assert operation.blockers == (HHNativeFieldBlocker.HH_FIELD_TARGET_UNRESOLVED,)


def test_baseline_master_sections_are_assessed_even_without_matching_operations() -> None:
    assessment = assess_hh_native_field_contract(
        _spec("SKILLS", "skills-a"),
        _master(),
    )
    by_section = {item.section_id: item for item in assessment.sections}

    assert assessment.section_count == 3
    assert by_section["EXPERIENCE"].ownership is HHFieldOwnership.PROFILE_SHARED_WITH_RESUME_VISIBILITY
    assert by_section["SKILLS"].ownership is HHFieldOwnership.RESUME_LOCAL_OR_OVERRIDE
    assert by_section["PROFILE"].ownership is HHFieldOwnership.UNRESOLVED
    assert by_section["PROFILE"].blockers == (HHNativeFieldBlocker.HH_FIELD_TARGET_UNRESOLVED,)


def test_non_hh_channel_is_rejected_by_low_level_contract() -> None:
    with pytest.raises(HHNativeFieldContractError, match="REQUIRES_HEADHUNTER_CHANNEL"):
        assess_hh_native_field_contract(
            _spec(
                "SKILLS",
                "skills-a",
                channel=ApplicationChannel.DIRECT_EMPLOYER,
            ),
            _master(),
        )


def test_tampered_spec_identity_is_rejected() -> None:
    spec = _spec("SKILLS", "skills-a")
    tampered = replace(spec, spec_hash="0" * 64)

    with pytest.raises(HHNativeFieldContractError, match="HH_FIELD_SPEC_IDENTITY_FAILED"):
        assess_hh_native_field_contract(tampered, _master())


def test_stale_master_is_rejected() -> None:
    master = _master()
    stale = replace(master, master_content_hash="stale-hash")

    with pytest.raises(HHNativeFieldContractError, match="HH_FIELD_SPEC_VERIFICATION_FAILED"):
        assess_hh_native_field_contract(_spec("SKILLS", "skills-a"), stale)


def test_master_sufficient_still_assesses_baseline_and_is_not_materialization_ready() -> None:
    opportunity = OpportunityInput(
        opportunity_id="OPP-0002",
        vacancy_source_url="https://hh.ru/vacancy/2",
        vacancy_fingerprint="vacancy-hash-2",
        vacancy_evidence_checked_at="2026-09-14T00:00:00+00:00",
        application_channel=ApplicationChannel.HEADHUNTER,
        source_adaptation_label="master",
    )
    spec = build_spec(
        opportunity,
        _master(),
        (),
        decision=AdaptationDecision.MASTER_SUFFICIENT,
    )
    assessment = assess_hh_native_field_contract(spec, _master())

    assert assessment.section_count == 3
    assert assessment.operation_count == 0
    assert assessment.operations == ()
    assert HHNativeFieldBlocker.HH_FIELD_KEY_UNPROVEN in assessment.blockers
    assert HHNativeFieldBlocker.HH_FIELD_TARGET_UNRESOLVED in assessment.blockers
    assert HHNativeFieldBlocker.HH_WRITE_SURFACE_UNPROVEN in assessment.blockers
    assert HHNativeFieldBlocker.HH_NATIVE_CONTENT_IDENTITY_UNPROVEN in assessment.blockers
    assert assessment.isolation_ready is False
