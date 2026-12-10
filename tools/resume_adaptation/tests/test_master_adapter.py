import pytest

from resume_adaptation.errors import SourceSnapshotError
from resume_adaptation.hashing import stable_hash
from resume_adaptation.master_adapter import build_master_snapshot

_PARAGRAPHS = [
    {"text": "Delivery Manager", "startIndex": 10, "endIndex": 26, "tabId": "t.0"},
    {
        "text": "Запустил 20+ проектов внедрения.",
        "startIndex": 30,
        "endIndex": 62,
        "tabId": "t.0",
    },
]

_CANONICAL_ANCHOR_PARAGRAPHS = [
    {
        "text": (
            "Delivery Manager с 4+ годами опыта в B2B IT-проектах. "
            "Специализируюсь на клиентских внедрениях, интеграциях, запуске и "
            "масштабировании технологических сервисов для retail и HoReCa. "
            "Управляю полным циклом запуска: от сбора требований и постановки задач "
            "до интеграционного тестирования и go-live. Координирую работу клиентов, "
            "разработчиков и партнёров, контролирую сроки, риски, зависимости и "
            "ожидания стейкхолдеров."
        ),
        "startIndex": 153,
        "endIndex": 568,
        "tabId": "t.0",
    },
    {
        "text": (
            "Управляю B2B-проектами по внедрению продуктов компании (CRM систем, "
            "электронных карт лояльности). Выстраиваю взаимодействие между клиентами "
            "и IT-командой, контролирую сроки, объём работ, выполнение договорных "
            "обязательств и соответствие результата ожиданиям заказчика."
        ),
        "startIndex": 1710,
        "endIndex": 1979,
        "tabId": "t.0",
    },
    {
        "text": (
            "Управлял проектами по внедрению, запуску и масштабированию сервиса "
            "QR-оплаты в ресторанах. Координировал подключение клиентов, работу "
            "команды и партнёров, собирал и формализовывал требования, ставил задачи "
            "технической команде и сопровождал клиентов после запуска (апсейл, "
            "внедрение новых функций)."
        ),
        "startIndex": 2635,
        "endIndex": 2933,
        "tabId": "t.0",
    },
]
_CANONICAL_FACTREF_ANCHORS = {
    "MASTER-153-636c263e9a",
    "MASTER-1710-60e9f6ed03",
    "MASTER-2635-af17d7aea6",
}


def test_master_snapshot_is_deterministic_and_fact_referenced() -> None:
    first = build_master_snapshot(
        document_id="doc-1",
        revision_id="rev-1",
        paragraphs=_PARAGRAPHS,
    )
    second = build_master_snapshot(
        document_id="doc-1",
        revision_id="rev-1",
        paragraphs=_PARAGRAPHS,
    )
    assert first.master_content_hash == second.master_content_hash
    assert set(first.facts) == set(second.facts)
    fact = next(item for item in first.facts.values() if "20+" in item.text)
    assert fact.source_revision == "rev-1"
    assert "range:30-62" in fact.source_locator


def test_master_sections_are_derived_without_changing_content_hash_semantics() -> None:
    paragraphs = [
        {"text": "ПРОФЕССИОНАЛЬНЫЙ ПРОФИЛЬ", "startIndex": 1, "endIndex": 25, "tabId": "t.0"},
        {"text": "Delivery Manager в B2B IT.", "startIndex": 26, "endIndex": 53, "tabId": "t.0"},
        {"text": "КЛЮЧЕВЫЕ НАВЫКИ", "startIndex": 54, "endIndex": 71, "tabId": "t.0"},
        {"text": "REST API, SQL", "startIndex": 72, "endIndex": 85, "tabId": "t.0"},
    ]
    snapshot = build_master_snapshot(
        document_id="doc-1",
        revision_id="rev-1",
        paragraphs=paragraphs,
    )
    profile = next(item for item in snapshot.facts.values() if item.text.startswith("Delivery"))
    skills = next(item for item in snapshot.facts.values() if item.text.startswith("REST"))
    assert profile.section_id == "PROFILE"
    assert skills.section_id == "SKILLS"

    normalized = [
        {
            "tab_id": item["tabId"],
            "start": item["startIndex"],
            "end": item["endIndex"],
            "text": item["text"],
        }
        for item in paragraphs
    ]
    assert snapshot.master_content_hash == stable_hash(
        {"document_id": "doc-1", "paragraphs": normalized}
    )


def test_heading_detection_does_not_treat_prose_prefix_as_heading() -> None:
    paragraphs = [
        {"text": "КЛЮЧЕВЫЕ НАВЫКИ", "startIndex": 1, "endIndex": 18},
        {"text": "Опыт работы с интеграциями и API", "startIndex": 19, "endIndex": 52},
        {"text": "REST API, SQL", "startIndex": 53, "endIndex": 66},
    ]
    snapshot = build_master_snapshot(
        document_id="doc-1",
        revision_id="rev-1",
        paragraphs=paragraphs,
    )
    prose = next(item for item in snapshot.facts.values() if item.text.startswith("Опыт работы"))
    following = next(item for item in snapshot.facts.values() if item.text.startswith("REST"))
    assert prose.section_id == "SKILLS"
    assert following.section_id == "SKILLS"


def test_hh_experience_heading_with_duration_starts_experience_section() -> None:
    paragraphs = [
        {"text": "КЛЮЧЕВЫЕ НАВЫКИ", "startIndex": 1, "endIndex": 18},
        {
            "text": "ОПЫТ РАБОТЫ — 12 ЛЕТ 7 МЕСЯЦЕВ",
            "startIndex": 19,
            "endIndex": 55,
        },
        {"text": "Октябрь 2025 — настоящее время", "startIndex": 56, "endIndex": 89},
    ]
    snapshot = build_master_snapshot(
        document_id="doc-1",
        revision_id="rev-1",
        paragraphs=paragraphs,
    )

    heading = next(item for item in snapshot.facts.values() if item.text.startswith("ОПЫТ"))
    dated_fact = next(item for item in snapshot.facts.values() if item.text.startswith("Октябрь"))
    assert heading.section_id == "EXPERIENCE_HEADING"
    assert dated_fact.section_id == "EXPERIENCE"


def test_combined_hh_training_heading_starts_courses_section() -> None:
    paragraphs = [
        {"text": "ОБРАЗОВАНИЕ", "startIndex": 1, "endIndex": 12},
        {
            "text": "ПОВЫШЕНИЕ КВАЛИФИКАЦИИ, КУРСЫ",
            "startIndex": 13,
            "endIndex": 47,
        },
        {"text": "2026 — курс", "startIndex": 48, "endIndex": 59},
    ]
    snapshot = build_master_snapshot(
        document_id="doc-1",
        revision_id="rev-1",
        paragraphs=paragraphs,
    )

    heading = next(item for item in snapshot.facts.values() if item.text.startswith("ПОВЫШЕНИЕ"))
    course = next(item for item in snapshot.facts.values() if item.text.startswith("2026"))
    assert heading.section_id == "COURSES_HEADING"
    assert course.section_id == "COURSES"


def test_end_index_participates_in_factref_and_content_hash() -> None:
    exact = build_master_snapshot(
        document_id="doc-1",
        revision_id="rev-1",
        paragraphs=_PARAGRAPHS,
    )
    changed_paragraphs = [dict(item) for item in _PARAGRAPHS]
    changed_paragraphs[1]["endIndex"] += 1
    changed = build_master_snapshot(
        document_id="doc-1",
        revision_id="rev-1",
        paragraphs=changed_paragraphs,
    )

    exact_fact_id = next(
        fact_id for fact_id, fact in exact.facts.items() if "20+" in fact.text
    )
    changed_fact_id = next(
        fact_id for fact_id, fact in changed.facts.items() if "20+" in fact.text
    )

    assert exact_fact_id != changed_fact_id
    assert exact.master_content_hash != changed.master_content_hash


def test_end_index_only_drift_fails_expected_content_hash_closed() -> None:
    exact = build_master_snapshot(
        document_id="doc-1",
        revision_id="rev-1",
        paragraphs=_PARAGRAPHS,
    )
    off_by_one = [dict(item) for item in _PARAGRAPHS]
    off_by_one[1]["endIndex"] -= 1

    with pytest.raises(SourceSnapshotError, match="accepted pinned snapshot"):
        build_master_snapshot(
            document_id="doc-1",
            revision_id="rev-1",
            paragraphs=off_by_one,
            expected_content_hash="sha256:" + exact.master_content_hash,
        )


def test_canonical_factref_anchors_reproduce_exact_structure_v2() -> None:
    snapshot = build_master_snapshot(
        document_id="canonical-master",
        revision_id="accepted-semantic-revision",
        paragraphs=_CANONICAL_ANCHOR_PARAGRAPHS,
    )

    assert set(snapshot.facts) == _CANONICAL_FACTREF_ANCHORS


def test_master_snapshot_rejects_wrong_pinned_revision() -> None:
    with pytest.raises(SourceSnapshotError, match="pinned revision"):
        build_master_snapshot(
            document_id="doc-1",
            revision_id="rev-2",
            expected_revision_id="rev-1",
            paragraphs=_PARAGRAPHS,
        )


def test_master_snapshot_accepts_matching_pinned_content_hash() -> None:
    baseline = build_master_snapshot(
        document_id="doc-1",
        revision_id="rev-1",
        paragraphs=_PARAGRAPHS,
    )
    verified = build_master_snapshot(
        document_id="doc-1",
        revision_id="rev-1",
        paragraphs=_PARAGRAPHS,
        expected_content_hash="sha256:" + baseline.master_content_hash,
    )
    assert verified.master_content_hash == baseline.master_content_hash


def test_master_snapshot_rejects_tampered_content_with_same_document_revision() -> None:
    baseline = build_master_snapshot(
        document_id="doc-1",
        revision_id="rev-1",
        paragraphs=_PARAGRAPHS,
    )
    tampered = [dict(item) for item in _PARAGRAPHS]
    tampered[1]["text"] = "Запустил 200+ проектов внедрения."
    with pytest.raises(SourceSnapshotError, match="accepted pinned snapshot"):
        build_master_snapshot(
            document_id="doc-1",
            revision_id="rev-1",
            paragraphs=tampered,
            expected_content_hash="sha256:" + baseline.master_content_hash,
        )


def test_master_snapshot_rejects_invalid_expected_content_hash() -> None:
    with pytest.raises(SourceSnapshotError, match="content hash is invalid"):
        build_master_snapshot(
            document_id="doc-1",
            revision_id="rev-1",
            paragraphs=_PARAGRAPHS,
            expected_content_hash="sha256:not-a-digest",
        )


def test_master_snapshot_rejects_empty_source() -> None:
    with pytest.raises(SourceSnapshotError, match="no non-empty paragraphs"):
        build_master_snapshot(
            document_id="doc-1",
            revision_id="rev-1",
            paragraphs=[],
        )


def test_master_snapshot_rejects_bool_index_instead_of_coercing_to_int() -> None:
    with pytest.raises(SourceSnapshotError, match="integer startIndex/endIndex"):
        build_master_snapshot(
            document_id="doc-1",
            revision_id="rev-1",
            paragraphs=[{"text": "Delivery Manager", "startIndex": True, "endIndex": 20}],
        )


def test_master_snapshot_rejects_non_string_text_instead_of_stringifying() -> None:
    with pytest.raises(SourceSnapshotError, match="text must be a string"):
        build_master_snapshot(
            document_id="doc-1",
            revision_id="rev-1",
            paragraphs=[{"text": {"unexpected": "object"}, "startIndex": 1, "endIndex": 20}],
        )


def test_master_snapshot_rejects_non_string_tab_id() -> None:
    with pytest.raises(SourceSnapshotError, match="tabId must be a string"):
        build_master_snapshot(
            document_id="doc-1",
            revision_id="rev-1",
            paragraphs=[{"text": "Delivery Manager", "startIndex": 1, "endIndex": 20, "tabId": 7}],
        )
