from __future__ import annotations

from resume_adaptation import issue130_read_only_preflight as preflight
from resume_adaptation.hh_application_surface import (
    ApplicationInspectResult,
    HHApplicationSurfaceError,
    ResumeCreateInspectResult,
    ResumeCreateNavigationResult,
)


class _FakeSurface:
    def __init__(self, **_kwargs: object) -> None:
        pass

    def __enter__(self) -> "_FakeSurface":
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def inspect_resume_create(self) -> object:
        raise HHApplicationSurfaceError("APP_RESUME_CREATE_CONTENT_UNPROVEN")

    def inspect_form(self, *, url: str, vacancy_id: str) -> ApplicationInspectResult:
        assert vacancy_id == preflight.VACANCY_ID
        assert url == preflight.VACANCY_URL
        return ApplicationInspectResult(
            request_id=1,
            state="FORM_INSPECTED",
            vacancy_id=vacancy_id,
            candidate_resume_ids=(),
            selected_resume_ids=(),
            candidate_resume_labels=(),
            cover_control_count=1,
            submit_control_count=1,
            qa_tokens=(),
            visibility_warning_text=None,
            already_applied=False,
            response_impossible=False,
            response_allowed=True,
            response_letter_required=True,
            vacancy_title="Руководитель ит-проектов (реферальная программа)",
            server_resume_ids=("abcdefgh",),
            hidden_server_resume_ids=(),
            unfinished_resume_count=0,
            resume_inconsistency_count=0,
        )


def test_create_surface_blocker_does_not_discard_other_read_only_evidence(
    monkeypatch,
) -> None:
    monkeypatch.setattr(preflight, "BrowserNativeApplicationSurface", _FakeSurface)

    report = preflight.run_issue130_read_only_preflight()

    assert report["state"] == "READ_ONLY_PREFLIGHT_COMPLETE_WITH_BLOCKERS"
    assert report["exact_current_vacancy_title"] == (
        "Руководитель ит-проектов (реферальная программа)"
    )
    assert (
        "APP_RESUME_CREATE_CONTENT_UNPROVEN"
        in report["dry_blockers"]
    )
    assert "APP_FORM_SELECTION_UNPROVEN" in report["dry_blockers"]
    assert "ITEM_BLOCKED_REQUIRED_COVER_MISSING" in report["dry_blockers"]
    assert report["hh_mutation_count"] == 0
    assert report["application_submission_count"] == 0
    assert report["pipeline_write_count"] == 0
    assert report["applicationlog_write_count"] == 0



def test_successful_create_inspection_is_not_reclassified_as_blocker(
    monkeypatch,
) -> None:
    class _SuccessfulSurface(_FakeSurface):
        def inspect_resume_create(self) -> ResumeCreateInspectResult:
            return ResumeCreateInspectResult(
                request_id=2,
                state="RESUME_CREATE_INSPECTED",
                route="/applicant/resumes/new",
                navigation_query_mode="CANONICAL_NO_QUERY",
                navigation_query_keys=(),
                form_count=1,
                forms=(("POST", "/applicant/resumes/new"),),
                control_names=("title",),
                qa_tokens=("resume-title",),
                all_qa_tokens=("resume-title",),
                headings=("Создание резюме",),
                interactive_controls=(),
            )

    monkeypatch.setattr(preflight, "BrowserNativeApplicationSurface", _SuccessfulSurface)
    report = preflight.run_issue130_read_only_preflight()

    assert report["create_surface"]["state"] == "PASS"
    assert report["create_surface"]["inspection_state"] == "RESUME_CREATE_INSPECTED"
    assert "HH_CREATE_SURFACE_UNPROVEN" not in report["dry_blockers"]



def test_navigation_drift_is_returned_as_specific_create_blocker(
    monkeypatch,
) -> None:
    class _NavigationSurface(_FakeSurface):
        def inspect_resume_create(self) -> ResumeCreateNavigationResult:
            return ResumeCreateNavigationResult(
                request_id=2,
                state="RESUME_CREATE_NAVIGATION_OBSERVED",
                route="/applicant/profile",
                navigation_query_keys=("from",),
            )

    monkeypatch.setattr(preflight, "BrowserNativeApplicationSurface", _NavigationSurface)
    report = preflight.run_issue130_read_only_preflight()

    assert report["create_surface"]["state"] == "STOPPED_SAFE"
    assert report["create_surface"]["error"] == "APP_RESUME_CREATE_NAVIGATION_DRIFT"
    assert report["create_surface"]["route"] == "/applicant/profile"
    assert report["create_surface"]["navigation_query_keys"] == ["from"]
    assert "APP_RESUME_CREATE_NAVIGATION_DRIFT" in report["dry_blockers"]
