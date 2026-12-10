from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from jobsync_quality.kontur_pilot import (
    KonturPilotError,
    parse_catalog,
    select_handoff,
    validate_pre_pilot_bindings,
)


def test_parse_catalog_extracts_exact_vacancies_and_deduplicates() -> None:
    html = """
    <h2>Внедрение</h2>
    <a href="/career/vacancies/3348"><span>Менеджер IT-проектов</span></a>
    <a href="/career/vacancies/3348">Менеджер IT-проектов</a>
    <a href="/career/not-a-vacancy">Noise</a>
    <h2>Управление проектами</h2>
    <a href="https://kontur.ru/career/vacancies/5810">Менеджер программ</a>
    <a href="https://example.test/career/vacancies/1">External</a>
    """
    vacancies = parse_catalog(html, "https://kontur.ru/career/vacancies")
    assert vacancies == [
        {
            "section": "Внедрение",
            "title": "Менеджер IT-проектов",
            "url": "https://kontur.ru/career/vacancies/3348",
        },
        {
            "section": "Управление проектами",
            "title": "Менеджер программ",
            "url": "https://kontur.ru/career/vacancies/5810",
        },
    ]


def test_handoff_is_source_section_prefilter_not_fit() -> None:
    vacancies = [
        {"section": "Внедрение", "title": "A", "url": "https://kontur.ru/career/vacancies/1"},
        {
            "section": "Управление проектами",
            "title": "B",
            "url": "https://kontur.ru/career/vacancies/2",
        },
        {"section": "Продажи", "title": "C", "url": "https://kontur.ru/career/vacancies/3"},
    ]
    assert [item["title"] for item in select_handoff(vacancies)] == ["A", "B"]


def test_handoff_retains_specialist_titles_for_responsibility_review() -> None:
    vacancies = [
        {
            "section": "Внедрение",
            "title": "Менеджер IT-проектов внедрения",
            "url": "https://kontur.ru/career/vacancies/3348",
        },
        {
            "section": "Внедрение",
            "title": "Специалист по внедрению коннекторов",
            "url": "https://kontur.ru/career/vacancies/5620",
        },
        {
            "section": "Внедрение",
            "title": "Специалист по API-интеграциям",
            "url": "https://kontur.ru/career/vacancies/5619",
        },
        {
            "section": "Продажи",
            "title": "Специалист по внедрению",
            "url": "https://kontur.ru/career/vacancies/9999",
        },
    ]
    assert [item["url"] for item in select_handoff(vacancies)] == [
        "https://kontur.ru/career/vacancies/3348",
        "https://kontur.ru/career/vacancies/5620",
        "https://kontur.ru/career/vacancies/5619",
    ]


def test_handoff_does_not_expand_to_engineering_team_management_section() -> None:
    vacancies = [
        {
            "section": "Управление командой",
            "title": "Руководитель команды разработки",
            "url": "https://kontur.ru/career/vacancies/3728",
        },
        {
            "section": "Внедрение",
            "title": "Специалист по API-интеграциям",
            "url": "https://kontur.ru/career/vacancies/5619",
        },
    ]
    assert [item["url"] for item in select_handoff(vacancies)] == [
        "https://kontur.ru/career/vacancies/5619"
    ]


def test_stale_route_smoke_fails_closed(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    intent = {
        "source_registry_blob_sha": "a" * 40,
        "source_registry_entry_ref": f"research/SOURCE_REGISTRY.md@{'a' * 40}#Tier1:Контур",
        "route_smoke": {"checked_at": "2026-09-15T00:00:00Z"},
        "value": {
            "baseline_ref": "baseline.md",
            "baseline_blob_sha": "b" * 40,
            "manual_elapsed_seconds": 245,
            "manual_list_boundary_count": 35,
            "manual_detailed_review_count": 4,
            "manual_candidate_handoff_count": 3,
            "manual_duplicate_count": 0,
            "manual_validation_failure_count": 1,
            "avoidable_manual_waste_seconds": None,
        },
    }

    def fake_blob(_repo_root, _relative_path):
        return "b" * 40

    monkeypatch.setattr("jobsync_quality.kontur_pilot._git_blob_sha", fake_blob)
    now = datetime(2026, 9, 17, 20, 0, tzinfo=UTC)
    with pytest.raises(KonturPilotError, match="route smoke is stale"):
        validate_pre_pilot_bindings(tmp_path, intent, now)


def test_recent_route_smoke_and_null_unmeasured_waste_pass(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    intent = {
        "source_registry_blob_sha": "a" * 40,
        "source_registry_entry_ref": f"research/SOURCE_REGISTRY.md@{'a' * 40}#Tier1:Контур",
        "route_smoke": {"checked_at": "2026-09-17T19:00:00Z"},
        "value": {
            "baseline_ref": "baseline.md",
            "baseline_blob_sha": "b" * 40,
            "manual_elapsed_seconds": 245,
            "manual_list_boundary_count": 35,
            "manual_detailed_review_count": 4,
            "manual_candidate_handoff_count": 3,
            "manual_duplicate_count": 0,
            "manual_validation_failure_count": 1,
            "avoidable_manual_waste_seconds": None,
        },
    }

    def fake_blob(_repo_root, _relative_path):
        return "b" * 40

    monkeypatch.setattr("jobsync_quality.kontur_pilot._git_blob_sha", fake_blob)
    now = datetime(2026, 9, 17, 20, 0, tzinfo=UTC)
    validate_pre_pilot_bindings(tmp_path, intent, now)


def test_non_null_unmeasured_waste_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    intent = {
        "source_registry_blob_sha": "a" * 40,
        "source_registry_entry_ref": f"research/SOURCE_REGISTRY.md@{'a' * 40}#Tier1:Контур",
        "route_smoke": {"checked_at": "2026-09-17T19:00:00Z"},
        "value": {
            "baseline_ref": "baseline.md",
            "baseline_blob_sha": "b" * 40,
            "manual_elapsed_seconds": 245,
            "manual_list_boundary_count": 35,
            "manual_detailed_review_count": 4,
            "manual_candidate_handoff_count": 3,
            "manual_duplicate_count": 0,
            "manual_validation_failure_count": 1,
            "avoidable_manual_waste_seconds": 0,
        },
    }

    def fake_blob(_repo_root, _relative_path):
        return "b" * 40

    monkeypatch.setattr("jobsync_quality.kontur_pilot._git_blob_sha", fake_blob)
    now = datetime(2026, 9, 17, 20, 0, tzinfo=UTC)
    with pytest.raises(KonturPilotError, match="must remain null"):
        validate_pre_pilot_bindings(tmp_path, intent, now)


def test_future_route_smoke_fails_closed(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    intent = {
        "source_registry_blob_sha": "a" * 40,
        "source_registry_entry_ref": f"research/SOURCE_REGISTRY.md@{'a' * 40}#Tier1:Контур",
        "route_smoke": {"checked_at": "2026-09-17T20:10:01Z"},
        "value": {
            "baseline_ref": "baseline.md",
            "baseline_blob_sha": "b" * 40,
            "manual_elapsed_seconds": 245,
            "manual_list_boundary_count": 35,
            "manual_detailed_review_count": 4,
            "manual_candidate_handoff_count": 3,
            "manual_duplicate_count": 0,
            "manual_validation_failure_count": 1,
            "avoidable_manual_waste_seconds": None,
        },
    }

    def fake_blob(_repo_root, _relative_path):
        return "b" * 40

    monkeypatch.setattr("jobsync_quality.kontur_pilot._git_blob_sha", fake_blob)
    now = datetime(2026, 9, 17, 20, 0, tzinfo=UTC)
    assert now + timedelta(minutes=5) < datetime(2026, 9, 17, 20, 10, 1, tzinfo=UTC)
    with pytest.raises(KonturPilotError, match="unexpectedly in the future"):
        validate_pre_pilot_bindings(tmp_path, intent, now)
