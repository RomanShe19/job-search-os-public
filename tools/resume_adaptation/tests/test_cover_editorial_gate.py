from __future__ import annotations
import copy
import hashlib
import pytest
from resume_adaptation.cover_editorial_gate import (
    CANONICAL_SKILLS, PROJECT_POLICY, REDAKTURA_CHECKS, REDPOLITIKA_CHECKS,
    CoverEditorialError, verify_editorial_review
)
OPP="OPP-0068"
VAC="134901345"
COVER="Здравствуйте!\n\nВ OSMI Cards веду IT-внедрения и контролирую сроки.\n\nВ Tapper улучшал процессы подключения клиентов.\n\nБуду рад обсудить мой опыт и ваши задачи на интервью."

def review():
    return {
        "schema_version":1,"status":"PASS","opportunity_id":OPP,"vacancy_id":VAC,
        "cover_sha256":"sha256:"+hashlib.sha256(COVER.encode()).hexdigest(),
        "canonical_skills":dict(CANONICAL_SKILLS),"project_policy":PROJECT_POLICY,
        "reviewer":"assistant_editorial_manual","reviewed_at":"2026-10-08T10:00:00+00:00",
        "checks":{
          "redaktura":{k:"PASS" for k in REDAKTURA_CHECKS},
          "redpolitika":{k:"PASS" for k in REDPOLITIKA_CHECKS}},
        "evidence_note":"Reviewed exact role and accepted master facts; direct opening, readable factual sentences and matching outcome; calm professional tone, no claims invented and no mechanical vacancy swaps."
    }

def verify(record, text=COVER):
    return verify_editorial_review(opportunity_id=OPP,vacancy_id=VAC,cover_text=text,review=record)

def test_exact_two_skills_accept_valid_evidence():
    assert verify(review()) is None

@pytest.mark.parametrize("path,value,reason",[
    ("status","DRAFT","REVIEW_NOT_ACCEPTED"),
    ("opportunity_id","OPP-1111","PAYLOAD_OR_OPP_DRIFT"),
    ("cover_sha256","sha256:"+"0"*64,"PAYLOAD_OR_OPP_DRIFT"),
    ("reviewer","automatic_script","REVIEWER_UNVERIFIED"),
    ("evidence_note","OK","JUDGMENT_EVIDENCE_MISSING"),
    ("reviewed_at","2026-10-08","DATE_MISSING_TZ"),
])
def test_invalid_review_fails(path,value,reason):
    payload=copy.deepcopy(review())
    payload[path]=value
    with pytest.raises(CoverEditorialError,match=reason):
        verify(payload)

def test_missing_second_skill_fails():
    payload=review()
    payload["checks"].pop("redpolitika")
    with pytest.raises(CoverEditorialError,match="TWO_SKILLS_REQUIRED"):
        verify(payload)

def test_failed_redaktura_fails():
    payload=review()
    payload["checks"]["redaktura"]["rhythm"]="FAIL"
    with pytest.raises(CoverEditorialError,match="CHECK_FAILED"):
        verify(payload)

def test_skill_provenance_wrong_fails():
    payload=review()
    payload["canonical_skills"]["redaktura"]="different"
    with pytest.raises(CoverEditorialError,match="SKILL_PROVENANCE_MISSING"):
        verify(payload)

def test_content_change_invalidates_review():
    with pytest.raises(CoverEditorialError,match="PAYLOAD_OR_OPP_DRIFT"):
        verify(review(),COVER+" extra")

def test_absent_review_never_approved():
    with pytest.raises(CoverEditorialError,match="REVIEW_MISSING"):
        verify(None)
