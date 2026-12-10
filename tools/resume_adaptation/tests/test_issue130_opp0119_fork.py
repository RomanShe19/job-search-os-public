from dataclasses import replace

from resume_adaptation.hh_strict_resume import verify_vacancy_fork
from resume_adaptation.issue130_master_projection import load_issue130_master_projection
from resume_adaptation.issue130_opp0119_fork import build_opp0119_fork_plan


def test_opp0119_fork_changes_only_target_title_and_keeps_full_master() -> None:
    title = "Руководитель ит-проектов (реферальная программа)"
    plan = build_opp0119_fork_plan(
        exact_current_vacancy_title=title,
        vacancy_ref="hh:vacancy:137010109:read-only-preflight",
    )
    master = load_issue130_master_projection().resume

    assert plan.fork.target_title == title
    assert plan.fork.profile == master.profile
    assert plan.fork.skills == master.skills
    assert plan.fork.experience == master.experience
    assert plan.fork.education == master.education
    assert plan.fork.courses == master.courses
    assert plan.fork.languages == master.languages
    assert plan.verification.passed
    assert plan.operations == (
        {
            "operation": "SET_EXACT_TARGET_TITLE",
            "value": title,
            "vacancy_ref": "hh:vacancy:137010109:read-only-preflight",
        },
    )
    assert plan.master_fact_refs


def test_opp0119_fork_protected_fact_mutation_fails() -> None:
    title = "Руководитель ит-проектов (реферальная программа)"
    plan = build_opp0119_fork_plan(
        exact_current_vacancy_title=title,
        vacancy_ref="hh:vacancy:137010109:read-only-preflight",
    )
    master = load_issue130_master_projection().resume
    experiences = list(plan.fork.experience)
    experiences[0] = replace(experiences[0], historical_title=title)
    failed = verify_vacancy_fork(
        master=master,
        fork=replace(plan.fork, experience=tuple(experiences)),
        current_vacancy_title=title,
    )
    assert failed.state == "BLOCKED_FORK_NOT_MASTER_TRACEABLE"
    assert "experience[0].historical_title" in failed.protected_field_diffs
