from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from resume_adaptation.hh_target_reconciliation import (
    COURSES_REMOVE,
    COURSES_RETAIN,
    HHReconciliationError,
    MutationCommand,
    MutationCoordinator,
    SKILLS_AFTER,
    SKILLS_BEFORE,
    TARGET_RESUME_ID_SHA256,
    TARGET_STATE_COMPLETE,
    TARGET_STATE_ONE_COURSE_PENDING,
    TARGET_STATE_SKILLS_RECONCILED_COURSES_PENDING,
    build_mutation_plan,
    classify_reconciliation_state,
    protected_projection,
    validate_authorized_derived_skill_delta,
    validate_plan,
    validate_postwrite_resume,
    validate_prewrite_resume,
)


def _target_id() -> str:
    return "resume_target_119"


def _resume(*, skills_after: bool = False, pending_courses: int = 2) -> dict[str, object]:
    retain = [
        {
            "id": 1000 + index,
            "name": name,
            "organization": organization,
            "year": year,
            "result": "preserve",
        }
        for index, (name, organization, year) in enumerate(COURSES_RETAIN, 1)
    ]
    removable = [
        {
            "id": 2000 + index,
            "name": name,
            "organization": organization,
            "year": year,
            "result": "remove-from-target-only",
        }
        for index, (name, organization, year) in enumerate(COURSES_REMOVE, 1)
    ][:pending_courses]
    skill_names = SKILLS_AFTER if skills_after else SKILLS_BEFORE
    applicant_skills = [
        {"id": 1114, "name": "Python", "category": "SKILL"},
        {"id": 1285070, "name": "системные интеграции", "category": "SKILL"},
    ]
    if skills_after:
        applicant_skills = [
            {"id": 1114, "name": "Python", "category": "SKILL"},
            {"id": 1063, "name": "PostgreSQL", "category": "SKILL"},
        ]
    return {
        "title": [{"string": "Delivery Manager"}],
        "advancedKeySkills": [
            {"id": index, "name": name, "general": False}
            for index, name in enumerate(skill_names, 1)
        ],
        "additionalEducation": retain + removable,
        "experience": [{"companyName": "protected", "position": "protected"}],
        "primaryEducation": [{"name": "protected"}],
        "language": [{"id": 34, "degree": "l1"}, {"id": 57, "degree": "b1"}],
        "accessType": [{"string": "clients"}],
        "email": [{"string": "protected@example.invalid"}],
        "phone": [{"string": "protected"}],
        "skills": [{"string": "protected about"}],
        "photoUrls": [
            {
                "id": 7,
                "state": "processed",
                "title": None,
                "avatar": "/photo/a.jpeg?volatile=one",
                "preview": "/photo/b.jpeg?volatile=one",
            }
        ],
        "resumeApplicantSkills": applicant_skills,
    }


def _patch_target(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    monkeypatch.setattr(
        "resume_adaptation.hh_target_reconciliation.TARGET_RESUME_ID_SHA256",
        hashlib.sha256(raw.encode()).hexdigest(),
    )


def test_prewrite_accepts_exact_authorized_delta() -> None:
    validate_prewrite_resume(_resume())


def test_prewrite_rejects_unexpected_old_skill_value() -> None:
    resume = _resume()
    resume["advancedKeySkills"][14]["name"] = "системная интеграция"
    with pytest.raises(HHReconciliationError, match="I119_SKILL_STATE_UNEXPECTED"):
        validate_prewrite_resume(resume)


def test_prewrite_rejects_duplicate_skill() -> None:
    resume = _resume()
    resume["advancedKeySkills"].append(dict(resume["advancedKeySkills"][0]))
    with pytest.raises(HHReconciliationError, match="I119_SKILL_DUPLICATE"):
        validate_prewrite_resume(resume)


def test_state_rejects_missing_master_backed_course() -> None:
    resume = _resume()
    resume["additionalEducation"] = resume["additionalEducation"][1:]
    with pytest.raises(HHReconciliationError, match="I119_MASTER_BACKED_COURSE_MISSING"):
        classify_reconciliation_state(resume)


def test_build_plan_rejects_wrong_target_before_any_commands() -> None:
    wrong = _target_id()
    assert hashlib.sha256(wrong.encode()).hexdigest() != TARGET_RESUME_ID_SHA256
    with pytest.raises(HHReconciliationError, match="I119_TARGET_RESUME_MISMATCH"):
        build_mutation_plan(wrong, _resume())


def test_full_plan_is_exact_three_operations(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = _target_id()
    _patch_target(monkeypatch, raw)
    plan = build_mutation_plan(raw, _resume())
    validate_plan(plan)
    assert [item.action for item in plan] == [
        "reconcile_skills",
        "detach_course_target",
        "detach_course_target",
    ]
    assert {item.expected["name"] for item in plan[1:]} == {x[0] for x in COURSES_REMOVE}


def test_partial_skills_reconciled_plan_skips_skill_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = _target_id()
    _patch_target(monkeypatch, raw)
    resume = _resume(skills_after=True)
    assert (
        classify_reconciliation_state(resume)
        == TARGET_STATE_SKILLS_RECONCILED_COURSES_PENDING
    )
    plan = build_mutation_plan(raw, resume)
    validate_plan(plan)
    assert [item.action for item in plan] == [
        "detach_course_target",
        "detach_course_target",
    ]


def test_one_course_pending_resumes_only_missing_detach(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = _target_id()
    _patch_target(monkeypatch, raw)
    resume = _resume(skills_after=True, pending_courses=1)
    assert classify_reconciliation_state(resume) == TARGET_STATE_ONE_COURSE_PENDING
    plan = build_mutation_plan(raw, resume)
    assert len(plan) == 1
    assert plan[0].action == "detach_course_target"


def test_complete_state_generates_no_mutation_plan(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = _target_id()
    _patch_target(monkeypatch, raw)
    resume = _resume(skills_after=True, pending_courses=0)
    assert classify_reconciliation_state(resume) == TARGET_STATE_COMPLETE
    plan = build_mutation_plan(raw, resume)
    validate_plan(plan)
    assert plan == ()


def test_validate_plan_rejects_wrong_target_command(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = _target_id()
    _patch_target(monkeypatch, raw)
    plan = list(build_mutation_plan(raw, _resume(skills_after=True)))
    plan[0] = MutationCommand(
        action="detach_course_target",
        url="https://hh.ru/profile/edit/additionalEducation/2001?resumeFrom=other_resume",
        expected={
            "name": COURSES_REMOVE[0][0],
            "organization": COURSES_REMOVE[0][1],
            "year": str(COURSES_REMOVE[0][2]),
        },
    )
    with pytest.raises(HHReconciliationError, match="I119_COURSE_TARGET_INVALID"):
        validate_plan(tuple(plan))


def test_failed_command_is_fail_closed_and_does_not_dispatch_followup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = _target_id()
    _patch_target(monkeypatch, raw)
    plan = build_mutation_plan(raw, _resume(skills_after=True))
    coordinator = MutationCoordinator()
    request_id = coordinator.begin(plan[0])
    command = coordinator.command()
    assert command["mutation_action"] == "detach_course_target"
    coordinator.submit_result(
        request_id=request_id,
        state="FAILED",
        action="detach_course_target",
        error_code="I119_COURSE_MEMBERSHIP_PRECONDITION_MISMATCH",
    )
    result = coordinator.wait_result(request_id, 0.01)
    assert result.state == "FAILED"
    assert coordinator.command() == {"action": "wait"}


def test_postwrite_requires_exact_reconciliation() -> None:
    before = _resume()
    protected = protected_projection(before)
    after = _resume(skills_after=True, pending_courses=0)
    validate_postwrite_resume(after, protected_before=protected)


def test_postwrite_rejects_protected_field_drift() -> None:
    before = _resume()
    protected = protected_projection(before)
    after = _resume(skills_after=True, pending_courses=0)
    after["accessType"] = [{"string": "no_one"}]
    with pytest.raises(HHReconciliationError, match="I119_PROTECTED_FIELD_DRIFT"):
        validate_postwrite_resume(after, protected_before=protected)


def test_photo_url_query_churn_is_not_protected_drift() -> None:
    before = _resume()
    after = _resume(skills_after=True, pending_courses=0)
    after["photoUrls"][0]["avatar"] = "/photo/a.jpeg?volatile=two"
    after["photoUrls"][0]["preview"] = "/photo/b.jpeg?volatile=two"
    assert protected_projection(before) == protected_projection(after)


def test_derived_skill_delta_accepts_only_authorized_catalog_change() -> None:
    before = _resume()
    after = _resume(skills_after=True, pending_courses=0)
    validate_authorized_derived_skill_delta(before, after, skills_mutated=True)


def test_derived_skill_delta_rejects_unrelated_catalog_change() -> None:
    before = _resume()
    after = _resume(skills_after=True, pending_courses=0)
    after["resumeApplicantSkills"].append(
        {"id": 999999, "name": "Unexpected", "category": "SKILL"}
    )
    with pytest.raises(HHReconciliationError, match="I119_DERIVED_SKILL_ADDITION_DRIFT"):
        validate_authorized_derived_skill_delta(before, after, skills_mutated=True)


def test_issue119_extension_uses_target_membership_detach_not_global_delete() -> None:
    root = Path(__file__).resolve().parents[2]
    source = (
        root
        / "hh_retrieval"
        / "browser_extension"
        / "phase15_native"
        / "issue119_content.js"
    ).read_text(encoding="utf-8")
    assert 'before.drivers.get("Delivery Manager")' in source
    assert 'label[data-interactive="true"]' in source
    assert 'data-qa="profile-layout-save-button"' in source
    assert "profile-partial-edit-additional-education-delete" not in source
    assert "detach_course_target" in source
