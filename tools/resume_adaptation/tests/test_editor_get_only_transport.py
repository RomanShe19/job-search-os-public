from __future__ import annotations

import pytest

from hh_retrieval.phase15_browser_spike import BrowserSpikeInputError
from resume_adaptation.editor_get_only_transport import (
    canonical_editor_target,
    classify_editor_get_only_target,
)


@pytest.mark.parametrize(
    ("url", "kind"),
    [
        ("https://hh.ru/applicant/profile/me", "INVENTORY"),
        (
            "https://hh.ru/applicant/resumes/new?hhtmFrom=resume_profile_front&hhtmFromLabel=create_resume_header",
            "RESUME_CREATE",
        ),
        ("https://hh.ru/resume/abcdefgh", "RESUME_DETAIL"),
        ("https://hh.ru/resume/edit/abcdefgh/position", "RESUME_EDITOR"),
        ("https://hh.ru/resume/edit/abcdefgh/keySkills", "RESUME_EDITOR"),
        ("https://hh.ru/resume/edit/abcdefgh/about", "RESUME_EDITOR"),
        ("https://hh.ru/resume/edit/abcdefgh/certificate/0", "RESUME_EDITOR"),
        (
            "https://hh.ru/profile/edit/experience/123?resumeFrom=abcdefgh",
            "PROFILE_ITEM_EDITOR",
        ),
        (
            "https://hh.ru/profile/edit/primaryEducation/123?resumeFrom=abcdefgh",
            "PROFILE_ITEM_EDITOR",
        ),
        (
            "https://hh.ru/profile/edit/additionalEducation/123?resumeFrom=abcdefgh",
            "PROFILE_ITEM_EDITOR",
        ),
    ],
)
def test_authorized_editor_targets_are_narrowly_accepted(url: str, kind: str) -> None:
    actual, _resume_id = classify_editor_get_only_target(url)
    assert actual == kind


@pytest.mark.parametrize(
    "url",
    [
        "http://hh.ru/resume/edit/abcdefgh/about",
        "https://www.hh.ru/resume/edit/abcdefgh/about",
        "https://hh.ru/resume/edit/abcdefgh/language",
        "https://hh.ru/resume/edit/abcdefgh/about?x=1",
        "https://hh.ru/profile/edit/experience/123",
        "https://hh.ru/profile/edit/experience/123?resumeFrom=short",
        "https://hh.ru/profile/edit/experience/123?resumeFrom=abcdefgh&x=1",
        "https://hh.ru/profile/edit/experience/123?resumeFrom=abcdefgh&resumeFrom=ijklmnop",
        "https://hh.ru/profile/edit/contact/123?resumeFrom=abcdefgh",
        "https://hh.ru/search/vacancy",
        "https://hh.ru/applicant/resumes/new",
        "https://hh.ru/applicant/resumes/new?hhtmFrom=wrong&hhtmFromLabel=create_resume_header",
        "https://hh.ru/applicant/resumes/new?hhtmFrom=resume_profile_front&hhtmFromLabel=create_resume_header&x=1",
        "https://hh.ru/resume/edit/abcdefgh/about#fragment",
    ],
)
def test_editor_target_validation_fails_closed(url: str) -> None:
    with pytest.raises(BrowserSpikeInputError):
        classify_editor_get_only_target(url)


def test_profile_editor_canonical_identity_keeps_exact_resume_membership_query() -> None:
    path, query = canonical_editor_target(
        "https://hh.ru/profile/edit/experience/123?resumeFrom=abcdefgh"
    )
    assert path == "/profile/edit/experience/123"
    assert query == (("resumeFrom", "abcdefgh"),)
