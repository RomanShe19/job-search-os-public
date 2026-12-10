from resume_adaptation.hh_verification_adapter import (
    HHVerificationEvidence,
    build_hh_planning_batch,
)
from resume_adaptation.models import ApplicationChannel, PipelineOpportunityRecord


def _pipeline() -> PipelineOpportunityRecord:
    return PipelineOpportunityRecord(
        row_number=100,
        company="Example",
        vacancy_title="Delivery Manager",
        source="HeadHunter",
        source_class="HH",
        vacancy_url="https://hh.ru/vacancy/42",
        checked_at="10.09.2026",
        vacancy_status="Активна",
        fit_decision="Откликаться",
        readiness="Не готова",
        adaptation_label="Лёгкая",
        resume_version="",
        stage="К отклику",
        opportunity_id="OPP-0042",
        priority="P1",
        application_channel=ApplicationChannel.HEADHUNTER,
        blockers=(),
    )


def _evidence(
    *,
    qualification_state: str,
    source_state: str = "PREPARATION_REQUIRED",
    fit: str = "APPLY",
) -> HHVerificationEvidence:
    return HHVerificationEvidence(
        verification_id="verify-1",
        run_completed_at="2026-09-10T07:00:00+00:00",
        source_qualification_id="qual-1",
        vacancy_id="42",
        exact_url="https://hh.ru/vacancy/42",
        title="Delivery Manager",
        company_name="Example",
        source_state=source_state,
        vacancy_status="LIVE",
        qualification_state=qualification_state,
        verified_at="2026-09-10T06:30:00+00:00",
        evidence_digest="sha256:" + "5" * 64,
        fit=fit,
        cv_adaptation="LIGHT",
        final_verifier=None,
        requirements=(),
        within_exact_ttl=True,
    )


def test_full_jd_apply_light_can_plan_when_upstream_qualification_was_hold_verify() -> None:
    evidence = _evidence(qualification_state="HOLD_VERIFY")

    batch = build_hh_planning_batch([_pipeline()], [evidence])

    assert batch.blocking_issue_count == 0
    assert len(batch.opportunities) == 1
    assert batch.evidence_by_opportunity["OPP-0042"].qualification_state == "HOLD_VERIFY"
    assert batch.opportunities[0].source_adaptation_label == "LIGHT"


def test_final_verification_state_remains_authoritative_blocker() -> None:
    evidence = _evidence(
        qualification_state="ACTIONABLE",
        source_state="HOLD_VERIFY",
    )

    batch = build_hh_planning_batch([_pipeline()], [evidence])

    assert batch.opportunities == ()
    assert batch.blocking_issue_count == 1
    assert batch.issues[0].code == "HH_VERIFICATION_NOT_PLANNABLE"


def test_final_fit_hold_remains_authoritative_blocker() -> None:
    evidence = _evidence(
        qualification_state="ACTIONABLE",
        fit="HOLD_VERIFY",
    )

    batch = build_hh_planning_batch([_pipeline()], [evidence])

    assert batch.opportunities == ()
    assert batch.blocking_issue_count == 1
    assert batch.issues[0].code == "HH_VERIFICATION_NOT_PLANNABLE"
