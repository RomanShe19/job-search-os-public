"""Fail-closed synthetic adversarial HH server visibility diagnosis."""
import hashlib
import pytest

from resume_adaptation.batch_execution import BatchSystemicStop
from resume_adaptation.semantic_hh_cross_source import diagnose


ID = "a" * 38
REF = "sha256:" + hashlib.sha256(ID.encode()).hexdigest()


def source():
    detail = {"accessType": [{"string": "clients"}],
              "_attributes": {"status": "approved", "percent": 100,
                              "hasPublicVisibility": False},
              "isIncomplete": False}
    form = {"server_resume_refs": [REF],
            "hidden_server_resume_refs": [REF],
            "server_resume_count": 1,
            "hidden_server_resume_count": 1,
            "already_applied": False,
            "response_allowed": True,
            "response_impossible": True,
            "candidate_resume_count": 0}
    return detail, form


def test_approved_clients_visible_but_form_hidden_does_not_fake_ready():
    detail, form = source()
    proof = diagnose(raw_resume_id=ID, vacancy_id="136958019",
                     detail=detail, form=form)
    assert proof.case == "HH_FORM_EXCLUDES_CLIENTS_VISIBLE_COMPLETE_ID"
    assert proof.server_form_hidden and proof.hh_form_response_impossible
    assert proof.moderator_approved_now
    assert not proof.ready_allowed and not proof.send_allowed
    assert proof.hh_id_ref == REF


def test_modified_after_visibility_change_not_false_moderation_pass():
    detail, form = source()
    detail["_attributes"]["status"] = "modified"
    proof = diagnose(raw_resume_id=ID, vacancy_id="136958019",
                     detail=detail, form=form)
    assert not proof.moderator_approved_now
    assert proof.moderation_status_current == "modified"
    assert not proof.ready_allowed


def test_target_absent_or_wrong_server_count_fails():
    detail, form = source()
    form["hidden_server_resume_refs"] = []
    form["server_resume_count"] = 2
    with pytest.raises(BatchSystemicStop, match="FORM_IDENTITY_DRIFT"):
        diagnose(raw_resume_id=ID, vacancy_id="136958019",
                 detail=detail, form=form)
    detail, form = source()
    with pytest.raises(BatchSystemicStop, match="FORM_IDENTITY_DRIFT"):
        diagnose(raw_resume_id="b" * 38, vacancy_id="136958019",
                 detail=detail, form=form)


def test_unverified_server_flags_or_access_are_not_diagnoses():
    detail, form = source()
    form["response_allowed"] = None
    with pytest.raises(BatchSystemicStop, match="RESPONSE_FLAGS_UNPROVEN"):
        diagnose(raw_resume_id=ID, vacancy_id="136958019",
                 detail=detail, form=form)
    detail, form = source()
    detail["accessType"] = []
    with pytest.raises(BatchSystemicStop, match="ACCESS_TYPE_UNVERIFIED"):
        diagnose(raw_resume_id=ID, vacancy_id="136958019",
                 detail=detail, form=form)


def test_no_hidden_server_state_never_implies_ready():
    detail, form = source()
    form["hidden_server_resume_refs"] = []
    form["hidden_server_resume_count"] = 0
    form["response_impossible"] = False
    form["candidate_resume_count"] = 1
    proof = diagnose(raw_resume_id=ID, vacancy_id="136958019",
                     detail=detail, form=form)
    assert proof.case == "FURTHER_EXACT_SELECTOR_BINDING_REQUIRED"
    assert not proof.ready_allowed


def test_incomplete_remains_blocked():
    detail, form = source()
    detail["isIncomplete"] = True
    proof = diagnose(raw_resume_id=ID, vacancy_id="136958019",
                     detail=detail, form=form)
    assert proof.case == "INCOMPLETE_NOT_ELIGIBLE"
    assert not proof.ready_allowed
