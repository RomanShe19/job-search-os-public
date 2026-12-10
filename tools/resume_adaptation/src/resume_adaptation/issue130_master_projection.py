from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from .hh_strict_resume import (
    FullVisibleResume,
    VisibleCourse,
    VisibleEducation,
    VisibleExperience,
    VisibleLanguage,
)
from .master_adapter import build_master_snapshot
from .models import MasterSnapshot

MASTER_DOCUMENT_ID = "EXAMPLE_MASTER_DOCUMENT_ID"
MASTER_REVISION_ID = (
    "ANLCKQn8ODahgixKLsSn8HlBGNr_AWBhkGXeWU9CgmjRLH4NQecNTZ8wpA8-bClRvhGvMMMpChrQ25kL0XfT_hntiu-iMSFl5JyLunx48Zk"
)
MASTER_V2_HASH = "sha256:642547badc468d724b436c17828ee59f5f0802809c4cb9c77796ae8fa434b05d"

_SKILLS = (
    "Delivery Management",
    "внедрение IT-решений",
    "управление сроками, рисками и зависимостями",
    "сбор и анализ требований",
    "постановка задач команде разработки",
    "go-live",
    "Stakeholder Management",
    "клиентский onboarding",
    "Kanban",
    "Bitrix24",
    "Jira",
    "YouTrack",
    "REST API",
    "SQL",
    "принципы системных интеграций",
    "PostgreSQL",
    "Docker",
    "Python",
    "Telegram-боты",
    "aiogram",
    "Telethon",
    "RAG",
    "AI-ассистенты",
    "Mindbox",
    "iiko",
    "R-Keeper",
    "POS-системы",
    "платёжные шлюзы",
)


@dataclass(frozen=True, slots=True)
class Issue130MasterProjection:
    snapshot: MasterSnapshot
    resume: FullVisibleResume
    fact_refs_by_field: dict[str, tuple[str, ...]]


def _fixture_path() -> Path:
    return Path(__file__).resolve().parents[2] / "fixtures" / "master_v2_exact_structure_2026-10-06.json"


def _fact_by_start(snapshot: MasterSnapshot, start: int):
    matches = [
        fact for fact in snapshot.facts.values()
        if f":range:{start}-" in fact.source_locator
    ]
    if len(matches) != 1:
        raise ValueError(f"ISSUE130_MASTER_FACT_START_NOT_UNIQUE:{start}")
    return matches[0]


def _text(snapshot: MasterSnapshot, start: int) -> str:
    return _fact_by_start(snapshot, start).text


def _refs(snapshot: MasterSnapshot, *starts: int) -> tuple[str, ...]:
    return tuple(_fact_by_start(snapshot, start).fact_id for start in starts)


def load_issue130_master_projection() -> Issue130MasterProjection:
    raw = json.loads(_fixture_path().read_text(encoding="utf-8"))
    authority = raw.get("authority")
    paragraphs = raw.get("paragraphs")
    if not isinstance(authority, dict) or not isinstance(paragraphs, list):
        raise ValueError("ISSUE130_MASTER_FIXTURE_INVALID")
    if (
        authority.get("document_id") != MASTER_DOCUMENT_ID
        or authority.get("revision_id") != MASTER_REVISION_ID
        or authority.get("content_hash") != MASTER_V2_HASH
    ):
        raise ValueError("ISSUE130_MASTER_AUTHORITY_MISMATCH")

    snapshot = build_master_snapshot(
        document_id=MASTER_DOCUMENT_ID,
        revision_id=MASTER_REVISION_ID,
        paragraphs=paragraphs,
        expected_document_id=MASTER_DOCUMENT_ID,
        expected_revision_id=MASTER_REVISION_ID,
        expected_content_hash=MASTER_V2_HASH,
    )

    electric_title = _text(snapshot, 4003).split("\x0b")[-1].strip()
    education_year_level = tuple(
        item.strip() for item in _text(snapshot, 4563).split("\x0b") if item.strip()
    )

    resume = FullVisibleResume(
        identity=(_text(snapshot, 5),),
        contacts=(_text(snapshot, 36), _text(snapshot, 104)),
        target_title=_text(snapshot, 19),
        profile=(_text(snapshot, 153), _text(snapshot, 568)),
        portfolio=("github.com/RomanShe19",),
        skills=_SKILLS,
        experience=(
            VisibleExperience(
                company=_text(snapshot, 1639),
                location_url=_text(snapshot, 1650),
                start_date="2025-10-01",
                end_date=None,
                historical_title=_text(snapshot, 1673),
                blocks=tuple(
                    _text(snapshot, start)
                    for start in (1710, 1979, 1991, 2118, 2272, 2433)
                ),
            ),
            VisibleExperience(
                company=_text(snapshot, 2590),
                location_url=_text(snapshot, 2597),
                start_date="2022-07-01",
                end_date="2025-09-01",
                historical_title=_text(snapshot, 2616),
                blocks=tuple(
                    _text(snapshot, start)
                    for start in (2635, 2933, 2945, 3015, 3291)
                ),
            ),
            VisibleExperience(
                company=_text(snapshot, 3531),
                location_url=_text(snapshot, 3559),
                start_date="2020-06-01",
                end_date="2022-07-01",
                historical_title=_text(snapshot, 3586),
                blocks=(_text(snapshot, 3628),),
            ),
            VisibleExperience(
                company=_text(snapshot, 3946),
                location_url=_text(snapshot, 3978),
                start_date="2015-08-01",
                end_date="2018-06-01",
                historical_title=electric_title,
                blocks=(_text(snapshot, 4045),),
            ),
            VisibleExperience(
                company=_text(snapshot, 4247),
                location_url=_text(snapshot, 4269),
                start_date="2012-03-01",
                end_date="2013-09-01",
                historical_title=_text(snapshot, 4294),
                blocks=(_text(snapshot, 4354),),
            ),
        ),
        education=(
            VisibleEducation(
                blocks=education_year_level
                + (_text(snapshot, 4576), _text(snapshot, 4654))
            ),
        ),
        courses=(
            VisibleCourse(tuple(_text(snapshot, start) for start in (4735, 4741, 4795))),
            VisibleCourse(tuple(_text(snapshot, start) for start in (4810, 4816, 4849))),
            VisibleCourse(tuple(_text(snapshot, start) for start in (4909, 4915, 4954))),
            VisibleCourse(tuple(_text(snapshot, start) for start in (4988, 4994, 5005))),
        ),
        languages=(
            VisibleLanguage(("Русский", "Родной")),
            VisibleLanguage(("Английский", "Intermediate")),
        ),
    )

    refs = {
        "identity": _refs(snapshot, 5),
        "contacts": _refs(snapshot, 36, 104),
        "target_title": _refs(snapshot, 19),
        "profile": _refs(snapshot, 153, 568),
        "portfolio": _refs(snapshot, 932),
        "skills": _refs(snapshot, 990, 1111, 1258, 1319, 1410, 1494),
        "experience.0": _refs(snapshot, 1596, 1639, 1650, 1673, 1710, 1979, 1991, 2118, 2272, 2433),
        "experience.1": _refs(snapshot, 2547, 2590, 2597, 2616, 2635, 2933, 2945, 3015, 3291),
        "experience.2": _refs(snapshot, 3492, 3531, 3559, 3586, 3628),
        "experience.3": _refs(snapshot, 3903, 3946, 3978, 4003, 4045),
        "experience.4": _refs(snapshot, 4204, 4247, 4269, 4294, 4354),
        "education": _refs(snapshot, 4563, 4576, 4654),
        "courses.0": _refs(snapshot, 4735, 4741, 4795),
        "courses.1": _refs(snapshot, 4810, 4816, 4849),
        "courses.2": _refs(snapshot, 4909, 4915, 4954),
        "courses.3": _refs(snapshot, 4988, 4994, 5005),
        "languages": _refs(snapshot, 5134, 5151),
    }
    return Issue130MasterProjection(snapshot=snapshot, resume=resume, fact_refs_by_field=refs)


__all__ = [
    "Issue130MasterProjection",
    "MASTER_DOCUMENT_ID",
    "MASTER_REVISION_ID",
    "MASTER_V2_HASH",
    "load_issue130_master_projection",
]
