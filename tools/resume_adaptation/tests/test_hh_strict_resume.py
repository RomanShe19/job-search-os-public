from __future__ import annotations

from dataclasses import replace

import pytest

from resume_adaptation.hh_strict_resume import (
    MASTER_DOCUMENT_ID,
    MASTER_SEMANTIC_REVISION,
    MASTER_V2_HASH,
    ForkTraceability,
    FullVisibleResume,
    HHStrictResumeError,
    LEGACY_SENT_RESUME_FINGERPRINT,
    VisibleCourse,
    VisibleEducation,
    VisibleExperience,
    VisibleLanguage,
    build_master_visible_projection,
    full_visible_payload,
    full_visible_resume_from_hh_applicant_resume,
    full_visible_resume_from_mapping,
    full_visible_resume_hash,
    normalize_visible_text,
    require_cover_binding,
    require_exact_vacancy_title,
    require_submission_fork,
    validate_adaptation_operations,
    validate_fact_refs,
    validate_fork_traceability,
    verify_canonical_base_mirror,
    verify_canonical_master_mirror,
    verify_vacancy_fork,
)

from resume_adaptation.models import Fact, MasterSnapshot


def _fp(char: str) -> str:
    return "sha256:" + char * 64


def _resume(title: str = "Delivery Manager") -> FullVisibleResume:
    return FullVisibleResume(
        target_title=title,
        profile=("Sentence A.", "Sentence B."),
        portfolio=("https://example.invalid/portfolio",),
        skills=("Delivery Management", "Jira", "SQL"),
        experience=tuple(
            VisibleExperience(
                company=f"Company {index}",
                location_url=f"City {index}, example{index}.invalid/",
                start_date=f"202{index}-01-01",
                end_date=None if index == 4 else f"202{index}-12-01",
                historical_title=f"Historical role {index}",
                blocks=(
                    f"Responsibility {index}.",
                    f"Metric {index}: {index + 1}x. Technology SQL.",
                ),
            )
            for index in range(5)
        ),
        education=(VisibleEducation(("University", "Degree")),),
        courses=tuple(VisibleCourse((f"Course {index}",)) for index in range(4)),
        languages=(
            VisibleLanguage(("Russian", "Native")),
            VisibleLanguage(("English", "Intermediate")),
        ),
        identity=("Candidate Name",),
        contacts=("candidate@example.invalid",),
    )


def _trace(
    *,
    opportunity_id: str = "OPP-0119",
    vacancy_id: str = "123456789",
    title: str = "Technical Project Manager",
    base: str = _fp("1"),
    fork: str = _fp("2"),
    full_hash: str | None = None,
) -> ForkTraceability:
    fork_hash = full_hash or full_visible_resume_hash(_resume("Technical Project Manager"))
    return ForkTraceability(
        opportunity_id=opportunity_id,
        vacancy_id=vacancy_id,
        current_vacancy_title=title,
        master_revision="rev-v2",
        master_hash=_fp("3"),
        canonical_base_fingerprint=base,
        canonical_base_full_visible_hash=_fp("4"),
        adaptation_spec_id="RAS-OPP-0119-test",
        adaptation_spec_hash=_fp("5"),
        fork_fingerprint=fork,
        full_visible_fork_hash=fork_hash,
        created_at="2026-10-06T10:00:00Z",
        read_back_at="2026-10-06T10:01:00Z",
        status="VERIFIED",
    )


def test_exact_title_allows_only_nbsp_replacement_and_outer_trim() -> None:
    require_exact_vacancy_title(
        fork_target_title="  Delivery\u00a0Manager  ",
        current_vacancy_title="Delivery Manager",
    )
    for wrong in ("Project Manager", "Delivery  Manager", "Менеджер проектов"):
        with pytest.raises(HHStrictResumeError, match="BLOCKED_TITLE_NOT_EXACT"):
            require_exact_vacancy_title(
                fork_target_title=wrong,
                current_vacancy_title="Delivery Manager",
            )


def test_visible_normalization_allows_only_presentation_mechanics() -> None:
    assert normalize_visible_text("  • A\u00a0B  \r\n\r\n  C  ") == "- A B\n\nC"
    assert normalize_visible_text("GMV x18") != normalize_visible_text("GMV x 18")


def test_compact_short_experience_can_never_be_full_visible_proof() -> None:
    with pytest.raises(
        HHStrictResumeError,
        match="FULL_VISIBLE_SHORTEXPERIENCE_INSUFFICIENT",
    ):
        full_visible_resume_from_mapping(
            {
                "target_title": "Delivery Manager",
                "shortExperience": [{"company": "Company 1"}],
            }
        )


def test_full_visible_mapping_requires_all_five_described_experiences() -> None:
    payload = full_visible_payload(_resume())
    payload["experience"][0]["blocks"] = []
    with pytest.raises(
        HHStrictResumeError,
        match="FULL_VISIBLE_EXPERIENCE_DESCRIPTION_MISSING",
    ):
        full_visible_resume_from_mapping(payload)

    payload = full_visible_payload(_resume())
    payload["experience"] = payload["experience"][:4]
    with pytest.raises(
        HHStrictResumeError,
        match="FULL_VISIBLE_EXPERIENCE_COUNT_INVALID",
    ):
        full_visible_resume_from_mapping(payload)


def test_canonical_master_mirror_passes_exact_normalized_master() -> None:
    master = _resume()
    observed = replace(
        master,
        profile=(" Sentence A. ", "Sentence\u00a0B."),
        experience=tuple(
            replace(
                item,
                blocks=tuple(block.replace("Technology", "Technology") for block in item.blocks),
            )
            for item in master.experience
        ),
    )
    result = verify_canonical_master_mirror(master, observed)
    assert result.passed
    assert result.diffs == ()
    assert result.full_visible_resume_hash == full_visible_resume_hash(observed)
    assert set(result.section_hashes) >= {"profile", "experience", "courses"}


def test_missing_or_shorthand_experience_text_fails_canonical_parity() -> None:
    master = _resume()
    items = list(master.experience)
    items[0] = replace(items[0], blocks=("20+ B2B projects",))
    result = verify_canonical_master_mirror(
        master,
        replace(master, experience=tuple(items)),
    )
    assert result.state == "BLOCKED_MASTER_MIRROR_MISMATCH"
    assert any(item.startswith("experience[0].blocks") for item in result.diffs)
    assert result.protected_field_diffs


def test_changed_metric_technology_employer_date_or_historical_title_fails() -> None:
    master = _resume()
    mutations = (
        {"company": "Other"},
        {"start_date": "1999-01-01"},
        {"historical_title": "Vacancy-shaped title"},
        {"blocks": ("Responsibility 0.", "Metric 0: 99x. Technology Kafka.")},
    )
    for mutation in mutations:
        items = list(master.experience)
        items[0] = replace(items[0], **mutation)
        result = verify_canonical_master_mirror(
            master,
            replace(master, experience=tuple(items)),
        )
        assert not result.passed
        assert result.protected_field_diffs


def test_extra_untraceable_skill_or_course_fails() -> None:
    master = _resume()
    result = verify_canonical_master_mirror(
        master,
        replace(master, skills=master.skills + ("Unsupported Keyword",)),
    )
    assert not result.passed
    assert any("Unsupported Keyword" in item for item in result.extra_fields)

    result = verify_canonical_master_mirror(
        master,
        replace(master, courses=master.courses + (VisibleCourse(("Fake Course",)),)),
    )
    assert not result.passed
    assert any(item.startswith("courses") for item in result.protected_field_diffs)


def test_material_platform_gap_blocks_even_when_visible_content_matches() -> None:
    master = _resume()
    result = verify_canonical_master_mirror(
        master,
        master,
        platform_representation_gaps=("portfolio",),
        platform_derived_fields={"total_experience": "12 лет 7 месяцев"},
    )
    assert result.state == "BLOCKED_PLATFORM_REPRESENTATION_GAP"
    assert result.platform_representation_gaps == ("PLATFORM_REPRESENTATION_GAP:portfolio",)
    assert result.platform_derived_fields["total_experience"] == "12 лет 7 месяцев"


def test_fork_reorders_complete_master_backed_content_without_dropping_profile() -> None:
    master = _resume()
    experience = tuple(
        replace(item, blocks=tuple(reversed(item.blocks))) for item in master.experience
    )
    fork = replace(
        master,
        target_title="Technical Project Manager",
        profile=tuple(reversed(master.profile)),
        skills=tuple(reversed(master.skills)),
        experience=experience,
    )
    result = verify_vacancy_fork(
        master=master,
        fork=fork,
        current_vacancy_title="Technical Project Manager",
    )
    assert result.passed

    missing_profile = replace(fork, profile=("Sentence B.",))
    failed = verify_vacancy_fork(
        master=master,
        fork=missing_profile,
        current_vacancy_title="Technical Project Manager",
    )
    assert failed.state == "BLOCKED_FORK_NOT_MASTER_TRACEABLE"
    assert failed.missing_fields


def test_fork_rejects_unsupported_keyword_or_historical_mutation() -> None:
    master = _resume()
    fork = replace(
        master,
        target_title="Technical Project Manager",
        skills=master.skills + ("Unsupported Vacancy Keyword",),
    )
    result = verify_vacancy_fork(
        master=master,
        fork=fork,
        current_vacancy_title="Technical Project Manager",
    )
    assert result.state == "BLOCKED_FORK_NOT_MASTER_TRACEABLE"

    items = list(master.experience)
    items[1] = replace(items[1], historical_title="Technical Project Manager")
    result = verify_vacancy_fork(
        master=master,
        fork=replace(
            master,
            target_title="Technical Project Manager",
            experience=tuple(items),
        ),
        current_vacancy_title="Technical Project Manager",
    )
    assert result.state == "BLOCKED_FORK_NOT_MASTER_TRACEABLE"
    assert "experience[1].historical_title" in result.protected_field_diffs


def test_fork_full_visible_hash_is_deterministic() -> None:
    first = _resume("Technical Project Manager")
    second = _resume("Technical Project Manager")
    assert full_visible_resume_hash(first) == full_visible_resume_hash(second)


def test_fact_refs_are_required_and_adaptation_free_text_is_blocked() -> None:
    operations = [
        {
            "operation": "SET_EXACT_TARGET_TITLE",
            "value": "Technical Project Manager",
            "vacancy_ref": "hh-vacancy:123456789",
        },
        {
            "operation": "REORDER_SKILLS",
            "fact_refs": ["MASTER-2-b"],
        },
    ]
    assert validate_adaptation_operations(
        operations=operations,
        known_fact_refs={"MASTER-1-a", "MASTER-2-b"},
        current_vacancy_title="Technical Project Manager",
    ) == ("MASTER-2-b",)

    with pytest.raises(HHStrictResumeError, match="ADAPTATION_FREE_TEXT_NOT_ALLOWED"):
        validate_adaptation_operations(
            operations=[
                {
                    "operation": "REORDER_SKILLS",
                    "fact_refs": ["MASTER-2-b"],
                    "proposed_text": "Unsupported ATS rewrite",
                }
            ],
            known_fact_refs={"MASTER-2-b"},
            current_vacancy_title="Technical Project Manager",
        )


def test_unknown_fact_ref_fails() -> None:
    with pytest.raises(HHStrictResumeError, match="ADAPTATION_FACTREF_UNKNOWN"):
        validate_fact_refs(
            operations=[{"fact_refs": ["UNKNOWN"]}],
            known_fact_refs={"MASTER-1-a"},
        )


def test_fork_traceability_requires_exact_opportunity_vacancy_and_hashes() -> None:
    fork_resume = _resume("Technical Project Manager")
    trace = _trace(full_hash=full_visible_resume_hash(fork_resume))
    validate_fork_traceability(
        trace,
        expected_opportunity_id="OPP-0119",
        expected_vacancy_id="123456789",
        expected_current_title="Technical Project Manager",
        expected_master_revision="rev-v2",
        expected_master_hash=_fp("3"),
        expected_canonical_base_fingerprint=_fp("1"),
        expected_canonical_base_full_visible_hash=_fp("4"),
        expected_adaptation_spec_id="RAS-OPP-0119-test",
        expected_adaptation_spec_hash=_fp("5"),
        expected_fork_full_visible_hash=full_visible_resume_hash(fork_resume),
    )

    with pytest.raises(HHStrictResumeError, match="BLOCKED_FORK_BINDING_MISMATCH"):
        validate_fork_traceability(
            replace(trace, vacancy_id="987654321"),
            expected_opportunity_id="OPP-0119",
            expected_vacancy_id="123456789",
            expected_current_title="Technical Project Manager",
            expected_master_revision="rev-v2",
            expected_master_hash=_fp("3"),
            expected_canonical_base_fingerprint=_fp("1"),
            expected_canonical_base_full_visible_hash=_fp("4"),
            expected_adaptation_spec_id="RAS-OPP-0119-test",
            expected_adaptation_spec_hash=_fp("5"),
            expected_fork_full_visible_hash=full_visible_resume_hash(fork_resume),
        )


def test_submission_requires_dedicated_fork_not_base_or_legacy() -> None:
    full_hash = full_visible_resume_hash(_resume("Technical Project Manager"))
    trace = _trace(full_hash=full_hash)

    require_submission_fork(
        target_fingerprint=trace.fork_fingerprint,
        trace=trace,
        expected_opportunity_id="OPP-0119",
        expected_vacancy_id="123456789",
        expected_current_title="Technical Project Manager",
        canonical_base_fingerprint=trace.canonical_base_fingerprint,
        expected_full_visible_hash=full_hash,
    )

    with pytest.raises(HHStrictResumeError, match="BLOCKED_FORK_REQUIRED"):
        require_submission_fork(
            target_fingerprint=_fp("2"),
            trace=None,
            expected_opportunity_id="OPP-0119",
            expected_vacancy_id="123456789",
            expected_current_title="Technical Project Manager",
            canonical_base_fingerprint=_fp("1"),
            expected_full_visible_hash=full_hash,
        )

    with pytest.raises(
        HHStrictResumeError,
        match="BLOCKED_CANONICAL_BASE_DIRECT_SUBMISSION",
    ):
        require_submission_fork(
            target_fingerprint=_fp("1"),
            trace=trace,
            expected_opportunity_id="OPP-0119",
            expected_vacancy_id="123456789",
            expected_current_title="Technical Project Manager",
            canonical_base_fingerprint=_fp("1"),
            expected_full_visible_hash=full_hash,
        )

    with pytest.raises(HHStrictResumeError, match="BLOCKED_LEGACY_SENT_RESUME"):
        require_submission_fork(
            target_fingerprint=LEGACY_SENT_RESUME_FINGERPRINT,
            trace=trace,
            expected_opportunity_id="OPP-0119",
            expected_vacancy_id="123456789",
            expected_current_title="Technical Project Manager",
            canonical_base_fingerprint=_fp("1"),
            expected_full_visible_hash=full_hash,
        )


def test_required_or_nonblank_cover_can_never_downgrade_to_na() -> None:
    with pytest.raises(
        HHStrictResumeError,
        match="ITEM_BLOCKED_REQUIRED_COVER_UNBINDABLE",
    ):
        require_cover_binding(
            accepted_cover_required=True,
            accepted_cover_payload="Required cover",
            hh_cover_control_available=False,
        )
    with pytest.raises(
        HHStrictResumeError,
        match="ITEM_BLOCKED_REQUIRED_COVER_UNBINDABLE",
    ):
        require_cover_binding(
            accepted_cover_required=False,
            accepted_cover_payload="Accepted nonblank cover",
            hh_cover_control_available=False,
        )
    with pytest.raises(
        HHStrictResumeError,
        match="ITEM_BLOCKED_REQUIRED_COVER_UNBINDABLE",
    ):
        require_cover_binding(
            accepted_cover_required=True,
            accepted_cover_payload=None,
            hh_cover_control_available=True,
        )
    assert (
        require_cover_binding(
            accepted_cover_required=False,
            accepted_cover_payload=None,
            hh_cover_control_available=False,
        )
        == "N/A"
    )


def test_canonical_base_excludes_technical_title_from_master_parity() -> None:
    master = _resume()
    observed = replace(master, target_title="Delivery Manager — master")

    result = verify_canonical_base_mirror(master, observed)
    assert result.passed
    assert result.diffs == ()

    strict = verify_canonical_master_mirror(master, observed)
    assert strict.state == "BLOCKED_MASTER_MIRROR_MISMATCH"
    assert "target_title" in strict.diffs

    alternate_technical_title = verify_canonical_base_mirror(
        master,
        replace(observed, target_title="Another unique technical title"),
    )
    assert alternate_technical_title.passed
    assert alternate_technical_title.diffs == ()

    content_drift = verify_canonical_base_mirror(
        master,
        replace(observed, skills=("Delivery Management", "Jira")),
    )
    assert content_drift.state == "BLOCKED_MASTER_MIRROR_MISMATCH"
    assert any(item.startswith("skills") for item in content_drift.diffs)


def test_profile_selection_operation_is_forbidden_and_title_requires_vacancy_ref() -> None:
    with pytest.raises(HHStrictResumeError, match="ADAPTATION_OPERATION_NOT_ALLOWED"):
        validate_adaptation_operations(
            operations=[
                {
                    "operation": "SELECT_PROFILE_SENTENCES",
                    "fact_refs": ["MASTER-1-a"],
                }
            ],
            known_fact_refs={"MASTER-1-a"},
            current_vacancy_title="Technical Project Manager",
        )

    with pytest.raises(HHStrictResumeError, match="ADAPTATION_VACANCY_REF_REQUIRED"):
        validate_adaptation_operations(
            operations=[
                {
                    "operation": "SET_EXACT_TARGET_TITLE",
                    "value": "Technical Project Manager",
                }
            ],
            known_fact_refs=set(),
            current_vacancy_title="Technical Project Manager",
        )


def _accepted_master_snapshot() -> MasterSnapshot:
    facts: dict[str, Fact] = {}
    start = 10

    def add(text: str, section: str) -> None:
        nonlocal start
        fact_id = f"MASTER-{start}-aaaaaaaaaa"
        facts[fact_id] = Fact(
            fact_id=fact_id,
            text=text,
            source_locator=f"gdoc:{MASTER_DOCUMENT_ID}:tab:t.0:range:{start}-{start + 5}",
            source_revision=MASTER_SEMANTIC_REVISION,
            section_id=section,
        )
        start += 10

    add("Delivery Manager", "HEADER")
    add("Profile sentence A.", "PROFILE")
    add("Profile sentence B.", "PROFILE")
    add("(Портфолио и код: github.com/RomanShe19).", "PROFILE")
    add(
        "Delivery и управление проектами: Delivery Management, внедрение IT-решений, "
        "управление сроками, рисками и зависимостями.",
        "SKILLS",
    )
    add(
        "Внедрение и взаимодействие: сбор и анализ требований, постановка задач команде "
        "разработки, go-live, Stakeholder Management, клиентский onboarding.",
        "SKILLS",
    )
    add("Методологии и инструменты: Kanban, Bitrix24, Jira, YouTrack.", "SKILLS")
    add(
        "Техническая грамотность: REST API, SQL, принципы системных интеграций, "
        "PostgreSQL, Docker.",
        "SKILLS",
    )
    add(
        "Практические проекты: Python, Telegram-боты, aiogram, Telethon, RAG, AI-ассистенты.",
        "SKILLS",
    )
    add(
        "Интеграции: Mindbox, iiko, R-Keeper, POS-системы, платёжные шлюзы.",
        "SKILLS",
    )

    date_rows = (
        ("Октябрь 2025 — настоящее время", "11 месяцев"),
        ("Июль 2022 — Сентябрь 2025", "3 года 3 месяца"),
        ("Июнь 2020 — Июль 2022", "2 года 2 месяца"),
        ("Август 2015 — Июнь 2018", "2 года 11 месяцев"),
        ("Март 2012 — Сентябрь 2013", "1 год 7 месяцев"),
    )
    for index, (date_row, duration) in enumerate(date_rows):
        add(date_row, "EXPERIENCE")
        add(duration, "EXPERIENCE")
        add(f"Company {index}", "EXPERIENCE")
        add(f"City {index}, company{index}.invalid/", "EXPERIENCE")
        add(f"Historical role {index}", "EXPERIENCE")
        add(f"Full description {index}. Metric {index}: {index + 1}x.", "EXPERIENCE")

    add("2011\x0bВысшее", "EDUCATION")
    add("University", "EDUCATION")
    add("Institute, Degree", "EDUCATION")

    for year, name, detail in (
        ("2026", "Course A", "Provider A"),
        ("2025", "Course B", "Provider B, Result B"),
        ("2013", "Course C", "Provider C, Result C"),
        ("2011", "Course D", "Provider D, Result D"),
    ):
        add(year, "COURSES")
        add(name, "COURSES")
        add(detail, "COURSES")

    add("Русский — Родной", "LANGUAGES")
    add("Английский – Intermediate", "LANGUAGES")

    while len(facts) < 75:
        add(f"Non-resume header filler {len(facts)}", "HEADER")

    return MasterSnapshot(
        master_doc_id=MASTER_DOCUMENT_ID,
        master_revision_id=MASTER_SEMANTIC_REVISION,
        master_content_hash=MASTER_V2_HASH,
        facts=facts,
    )


def test_master_v2_projection_builds_all_required_resume_surfaces() -> None:
    projection = build_master_visible_projection(_accepted_master_snapshot())
    resume = projection.resume

    assert resume.target_title == "Delivery Manager"
    assert resume.profile == ("Profile sentence A.", "Profile sentence B.")
    assert resume.portfolio == ("github.com/RomanShe19",)
    assert len(resume.skills) == 28
    assert len(resume.experience) == 5
    assert resume.experience[0].start_date == "2025-10-01"
    assert resume.experience[0].end_date is None
    assert resume.experience[1].end_date == "2025-09-01"
    assert len(resume.courses) == 4
    assert resume.languages[1].blocks == ("Английский", "Intermediate")
    assert projection.fact_refs["target_title"]


def test_authenticated_hh_applicant_resume_can_full_visible_match_master_v2() -> None:
    master = build_master_visible_projection(_accepted_master_snapshot()).resume
    hh_state = {
        "title": [{"string": master.target_title}],
        "resume_about": "\n".join(master.profile),
        "portfolioUrls": [{"url": "https://" + master.portfolio[0] + "/"}],
        "advancedKeySkills": [{"name": item} for item in master.skills],
        "experience": [
            {
                "companyName": item.company,
                "companyArea": {"name": f"City {index}"},
                "companyUrl": f"https://company{index}.invalid/",
                "startDate": item.start_date,
                "endDate": item.end_date,
                "position": item.historical_title,
                "description": "\n".join(item.blocks),
            }
            for index, item in enumerate(master.experience)
        ],
        "primaryEducation": [
            {
                "year": 2011,
                "level": "Высшее",
                "name": "University",
                "organization": "Institute",
                "result": "Degree",
            }
        ],
        "additionalEducation": [
            {
                "year": int(item.blocks[0]),
                "name": item.blocks[1],
                "organization": item.blocks[2],
            }
            for item in master.courses
        ],
        "language": [
            {"name": item.blocks[0], "level": {"name": item.blocks[1]}} for item in master.languages
        ],
        "totalExperience": "platform-derived",
    }
    observed = full_visible_resume_from_hh_applicant_resume(hh_state)
    result = verify_canonical_master_mirror(
        master,
        observed.resume,
        platform_representation_gaps=observed.platform_representation_gaps,
        platform_derived_fields=observed.platform_derived_fields,
    )
    assert result.passed
    assert result.platform_derived_fields["total_experience"] == "platform-derived"


def test_authenticated_hh_applicant_resume_resolves_native_language_uids_without_positional_inference() -> (
    None
):
    master = build_master_visible_projection(_accepted_master_snapshot()).resume
    applicant_resume = {
        "title": master.target_title,
        "resume_about": "\n".join(master.profile),
        "portfolioUrls": [{"url": "https://" + master.portfolio[0] + "/"}],
        "advancedKeySkills": [{"name": item} for item in master.skills],
        "experience": [
            {
                "companyName": item.company,
                "companyArea": {"name": f"City {index}"},
                "companyUrl": f"https://company{index}.invalid/",
                "startDate": item.start_date,
                "endDate": item.end_date,
                "position": item.historical_title,
                "description": "\n".join(item.blocks),
            }
            for index, item in enumerate(master.experience)
        ],
        "primaryEducation": [
            {
                "year": 2011,
                "level": "Высшее",
                "name": "University",
                "organization": "Institute",
                "result": "Degree",
            }
        ],
        "additionalEducation": [
            {
                "year": int(item.blocks[0]),
                "name": item.blocks[1],
                "organization": item.blocks[2],
            }
            for item in master.courses
        ],
        "language": [
            {"id": 34, "degree": "l1"},
            {"id": 57, "degree": "b1"},
        ],
    }
    observed = full_visible_resume_from_hh_applicant_resume(
        applicant_resume,
        hh_state={"resumeLanguages": ["EN", "RU"]},
    )
    assert observed.resume.languages[0].blocks == ("Русский", "Родной")
    assert observed.resume.languages[1].blocks == ("Английский", "B1 — Средний")
    applicant_resume.update(
        firstName="Candidate",
        lastName="Synthetic",
        email="synthetic@example.invalid",
        preferredContact="cell_phone",
        phone=[
            {
                "country": "7",
                "city": "999",
                "number": "0000000",
                "comment": "Telegram @synthetic_handle\nWhatsApp",
            }
        ],
    )
    complete = full_visible_resume_from_hh_applicant_resume(
        applicant_resume, hh_state={"resumeLanguages": ["EN", "RU"]}
    )
    assert complete.resume.contacts
    assert "shared_contact_routing_hash" in complete.platform_derived_fields
    applicant_resume["phone"][0]["comment"] += "\nSenior Architect"
    unsupported = full_visible_resume_from_hh_applicant_resume(
        applicant_resume, hh_state={"resumeLanguages": ["EN", "RU"]}
    )
    assert not verify_canonical_base_mirror(complete.resume, unsupported.resume).passed


def test_authenticated_hh_applicant_resume_resolves_language_ids_from_state_catalog() -> None:
    master = build_master_visible_projection(_accepted_master_snapshot()).resume
    applicant_resume = {
        "title": master.target_title,
        "resume_about": "\n".join(master.profile),
        "portfolioUrls": [{"url": "https://" + master.portfolio[0] + "/"}],
        "advancedKeySkills": [{"name": item} for item in master.skills],
        "experience": [
            {
                "companyName": item.company,
                "companyArea": {"name": f"City {index}"},
                "companyUrl": f"https://company{index}.invalid/",
                "startDate": item.start_date,
                "endDate": item.end_date,
                "position": item.historical_title,
                "description": "\n".join(item.blocks),
            }
            for index, item in enumerate(master.experience)
        ],
        "primaryEducation": [
            {
                "year": 2011,
                "level": "Высшее",
                "name": "University",
                "organization": "Institute",
                "result": "Degree",
            }
        ],
        "additionalEducation": [
            {
                "year": int(item.blocks[0]),
                "name": item.blocks[1],
                "organization": item.blocks[2],
            }
            for item in master.courses
        ],
        "language": [
            {"id": "rus", "degree": {"id": "l1"}},
            {"id": "eng", "degree": {"id": "b1"}},
        ],
    }
    hh_state = {
        "resumeLanguages": {
            "languages": [
                {"id": "rus", "name": "Русский"},
                {"id": "eng", "name": "Английский"},
            ],
            "levels": [
                {"id": "l1", "name": "Родной"},
                {"id": "b1", "name": "Intermediate"},
            ],
        }
    }

    observed = full_visible_resume_from_hh_applicant_resume(
        applicant_resume,
        hh_state=hh_state,
    )
    assert observed.resume.languages == master.languages


def test_hh_applicant_resume_missing_summary_reports_platform_gap() -> None:
    master = build_master_visible_projection(_accepted_master_snapshot()).resume
    hh_state = {
        "title": master.target_title,
        "advancedKeySkills": [{"name": item} for item in master.skills],
        "experience": [
            {
                "companyName": item.company,
                "startDate": item.start_date,
                "endDate": item.end_date,
                "position": item.historical_title,
                "description": "\n".join(item.blocks),
            }
            for item in master.experience
        ],
        "primaryEducation": [
            {
                "year": 2011,
                "level": "Высшее",
                "name": "University",
                "result": "Institute, Degree",
            }
        ],
        "additionalEducation": [
            {"year": int(item.blocks[0]), "name": item.blocks[1], "organization": item.blocks[2]}
            for item in master.courses
        ],
        "language": [
            {"name": item.blocks[0], "level": {"name": item.blocks[1]}} for item in master.languages
        ],
    }
    observed = full_visible_resume_from_hh_applicant_resume(hh_state)
    assert observed.platform_representation_gaps == ("profile",)


def test_verified_native_uids_do_not_depend_on_catalog_order() -> None:
    from resume_adaptation.hh_strict_resume import (
        _language_name_overrides,
        _hh_language,
        _catalog_label_for_id,
    )

    rows = [{"id": 57, "degree": "b1"}, {"id": 34, "degree": "l1"}]
    assert _language_name_overrides(rows, ["EN", "RU"]) == {0: "Английский", 1: "Русский"}
    assert _language_name_overrides([{"id": 1}, {"id": 2}], ["EN", "RU"]) == {}
    assert _language_name_overrides([{"id": 999}], ["EN", "RU"]) == {}
    dictionary = [
        {"id": "rus", "name": "Русский", "uid": "34"},
        {"id": "eng", "name": "Английский", "uid": "57"},
    ]
    assert _catalog_label_for_id(dictionary, "34") == "Русский"
    assert _catalog_label_for_id(dictionary, "57") == "Английский"
    with pytest.raises(HHStrictResumeError, match="AMBIGUOUS"):
        _hh_language({"id": 34, "name": "Английский", "degree": "l1"}, 0, catalog_name="Русский")


def test_b1_representation_is_scoped_and_observed_hash_is_preserved() -> None:
    master = _resume()
    observed = replace(
        master, languages=(master.languages[0], VisibleLanguage(("English", "B1 — Средний")))
    )
    assert verify_canonical_base_mirror(master, observed).passed
    assert full_visible_resume_hash(master) != full_visible_resume_hash(observed)
    assert verify_vacancy_fork(
        master=master,
        fork=replace(observed, target_title="Vacancy"),
        current_vacancy_title="Vacancy",
    ).passed
    for level in ("B2 — Средне-продвинутый", "A2 — Элементарный", "B1 — Средний plus"):
        drift = replace(
            observed, languages=(master.languages[0], VisibleLanguage(("English", level)))
        )
        assert not verify_canonical_base_mirror(master, drift).passed
        assert not verify_vacancy_fork(
            master=master, fork=drift, current_vacancy_title=drift.target_title
        ).passed


def test_cancelled_canonical_target_title_gap_cannot_block_review():
    master = _resume()
    base = replace(master, target_title="Unique technical base")
    assert verify_canonical_base_mirror(
        master, base, platform_representation_gaps=("target_title",)
    ).passed
    assert not verify_canonical_base_mirror(
        master, base, platform_representation_gaps=("courses",)
    ).passed
    assert not verify_canonical_base_mirror(master, replace(base, target_title=" ")).passed


@pytest.mark.parametrize("summary_field", ["about", "skills"])
@pytest.mark.parametrize("portfolio_text", [
    "Портфолио и код\ngithub.com/RomanShe19",
    "(Портфолио и код: github.com/RomanShe19).",
])
def test_about_portfolio_extracted_without_profile_residue(summary_field, portfolio_text):
    master = build_master_visible_projection(_accepted_master_snapshot()).resume
    hh_state = {
        "title": [{"string": master.target_title}],
        summary_field: "\n".join((*master.profile, portfolio_text)),
        "advancedKeySkills": [{"name": item} for item in master.skills],
        "experience": [
            {
                "companyName": item.company,
                "companyArea": {"name": f"City {index}"},
                "companyUrl": f"https://company{index}.invalid/",
                "startDate": item.start_date,
                "endDate": item.end_date,
                "position": item.historical_title,
                "description": "\n".join(item.blocks),
            }
            for index, item in enumerate(master.experience)
        ],
        "primaryEducation": [
            {
                "year": 2011,
                "level": "Высшее",
                "name": "University",
                "organization": "Institute",
                "result": "Degree",
            }
        ],
        "additionalEducation": [
            {
                "year": int(item.blocks[0]),
                "name": item.blocks[1],
                "organization": item.blocks[2],
            }
            for item in master.courses
        ],
        "language": [
            {"name": item.blocks[0], "level": {"name": item.blocks[1]}} for item in master.languages
        ],
        "totalExperience": "platform-derived",
    }
    observed = full_visible_resume_from_hh_applicant_resume(hh_state)
    assert observed.resume.portfolio == master.portfolio
    assert observed.resume.profile == master.profile
    assert verify_canonical_master_mirror(master, observed.resume).passed
