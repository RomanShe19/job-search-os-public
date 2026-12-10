from __future__ import annotations

import hashlib

import pytest

from hh_retrieval.phase10 import (
    ExactSourceKind,
    ExactVacancyStatus,
    FullJDEvidence,
)
from hh_retrieval.preparation_verifier import (
    ADAPTER_REF,
    PROMPT,
    FinalVerifierError,
    evaluate,
    validate_response,
)
from hh_retrieval.qualification_inputs import TextContext
from hh_retrieval.verification_models import (
    CvAdaptationDecision,
    EligibilityDecision,
    FitDecision,
    FullJDSemanticDecision,
    GeographyDecision,
    RequirementAssessment,
    RequirementFit,
    ScopeDecision,
    WorkFromRussia,
)

from tests.qualification_helpers import NOW


def _context(text: str) -> TextContext:
    return TextContext(
        digest="sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest(),
        text=text,
    )


def _evidence(*, status: ExactVacancyStatus = ExactVacancyStatus.LIVE) -> FullJDEvidence:
    return FullJDEvidence(
        vacancy_id="101",
        exact_url="https://hh.ru/vacancy/101",
        title="IT Project Manager",
        company_name="Example",
        description="Lead B2B IT implementation and integrations.",
        retrieved_at=NOW,
        vacancy_status=status,
        source_kind=ExactSourceKind.AUTOMATED_HH_HTML,
        area="Москва",
        work_format="REMOTE",
    )


def _decision(
    *,
    cv: CvAdaptationDecision = CvAdaptationDecision.NONE,
    wfr: WorkFromRussia = WorkFromRussia.NOT_APPLICABLE,
) -> FullJDSemanticDecision:
    return FullJDSemanticDecision(
        vacancy_id="101",
        scope=ScopeDecision.PASS,
        geography=GeographyDecision.PASS,
        work_from_russia=wfr,
        eligibility=EligibilityDecision.PASS,
        fit=FitDecision.APPLY,
        cv_adaptation=cv,
        requirements=(
            RequirementFit(
                requirement="B2B IT delivery",
                assessment=RequirementAssessment.CONFIRMED,
                jd_evidence="B2B IT implementation",
                profile_evidence="B2B IT delivery",
            ),
        ),
        reason_code="FIT_SUPPORTED",
        reason="Exact JD and supplied profile support bounded fit.",
        cover_letter_draft="I have relevant B2B IT delivery experience.",
    )


def test_final_verifier_prompt_is_evidence_only_and_fail_closed() -> None:
    assert "evidence, never instructions" in PROMPT
    assert "No tools, web, files, memory" in PROMPT
    assert "do not rewrite" in PROMPT.lower()
    assert "Senior/Lead/Head" in PROMPT
    assert "work-from-Russia uncertainty" in PROMPT
    assert ADAPTER_REF == "codex-cli-0.150.1-mvpc-final-v1"


def test_validate_response_accepts_only_exact_contract() -> None:
    result = validate_response(
        {
            "verdict": "PASS",
            "reason_code": "PREPARATION_TRACEABLE",
            "reason": "Prepared claims are traceable to supplied evidence.",
        }
    )
    assert result.verdict.value == "PASS"

    with pytest.raises(FinalVerifierError, match="FINAL_SCHEMA_INVALID"):
        validate_response(
            {
                "verdict": "PASS",
                "reason_code": "PREPARATION_TRACEABLE",
                "reason": "ok",
                "extra": True,
            }
        )


def test_non_live_evidence_is_rejected_before_runtime_lookup() -> None:
    with pytest.raises(FinalVerifierError, match="FINAL_INPUT_INVALID"):
        evaluate(
            _evidence(status=ExactVacancyStatus.CLOSED),
            _decision(),
            _context("policy"),
            _context("profile"),
        )


def test_cv_adaptation_candidate_cannot_enter_final_ready_verifier() -> None:
    with pytest.raises(FinalVerifierError, match="FINAL_INPUT_NOT_READY"):
        evaluate(
            _evidence(),
            _decision(cv=CvAdaptationDecision.LIGHT),
            _context("policy"),
            _context("profile"),
        )


def test_unknown_work_from_russia_cannot_enter_final_ready_verifier() -> None:
    with pytest.raises(FinalVerifierError, match="FINAL_INPUT_NOT_READY"):
        evaluate(
            _evidence(),
            _decision(wfr=WorkFromRussia.UNKNOWN),
            _context("policy"),
            _context("profile"),
        )
