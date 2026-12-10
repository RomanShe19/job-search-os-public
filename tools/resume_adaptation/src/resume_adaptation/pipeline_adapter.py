from __future__ import annotations

from collections import Counter
from urllib.parse import urlparse

from .models import ApplicationChannel, PipelineOpportunityRecord

_REQUIRED_HEADERS = (
    "Компания",
    "Вакансия",
    "Источник",
    "Класс источника",
    "Ссылка на вакансию",
    "Дата проверки",
    "Статус вакансии",
    "Решение по соответствию",
    "Готовность",
    "Адаптация резюме",
    "Резюме / версия",
    "Этап",
    "Opportunity ID",
    "Приоритет",
)
_QUALIFIED_FIT_DECISIONS = frozenset({"откликаться", "с натяжкой"})


def infer_application_channel(
    *, source: str, source_class: str, vacancy_url: str
) -> ApplicationChannel:
    source_norm = source.strip().casefold()
    class_norm = source_class.strip().casefold()
    hostname = (urlparse(vacancy_url).hostname or "").casefold()

    if source_norm == "headhunter" or hostname == "hh.ru" or hostname.endswith(".hh.ru"):
        return ApplicationChannel.HEADHUNTER
    if class_norm == "официальный":
        return ApplicationChannel.DIRECT_EMPLOYER
    return ApplicationChannel.OTHER_PORTAL


def normalize_pipeline_table(
    rows: list[list[str]], *, first_row_number: int = 1
) -> tuple[PipelineOpportunityRecord, ...]:
    if not rows:
        return ()
    if isinstance(first_row_number, bool) or not isinstance(first_row_number, int):
        raise ValueError("Pipeline first_row_number must be an integer")
    if first_row_number < 1:
        raise ValueError("Pipeline first_row_number must be positive")

    header = [str(value).strip() for value in rows[0]]
    duplicates = sorted(
        name for name, count in Counter(header).items() if name and count > 1
    )
    if duplicates:
        raise ValueError(f"Pipeline headers are ambiguous/duplicated: {duplicates!r}")

    index = {name: position for position, name in enumerate(header)}
    missing = [name for name in _REQUIRED_HEADERS if name not in index]
    if missing:
        raise ValueError(f"Pipeline headers missing required columns: {missing!r}")

    def cell(row: list[str], name: str) -> str:
        position = index[name]
        if position >= len(row):
            return ""
        value = row[position]
        return "" if value is None else str(value).strip()

    records: list[PipelineOpportunityRecord] = []
    for offset, row in enumerate(rows[1:], start=1):
        if not any(str(value).strip() for value in row):
            continue

        source = cell(row, "Источник")
        source_class = cell(row, "Класс источника")
        vacancy_url = cell(row, "Ссылка на вакансию")
        channel = infer_application_channel(
            source=source,
            source_class=source_class,
            vacancy_url=vacancy_url,
        )

        blockers: list[str] = []
        opportunity_id = cell(row, "Opportunity ID")
        vacancy_status = cell(row, "Статус вакансии")
        adaptation_label = cell(row, "Адаптация резюме")
        fit_decision = cell(row, "Решение по соответствию")
        if not opportunity_id:
            blockers.append("MISSING_OPPORTUNITY_ID")
        if not vacancy_url:
            blockers.append("MISSING_EXACT_URL")
        if vacancy_status.casefold() != "активна":
            blockers.append("VACANCY_NOT_ACTIVE")
        if fit_decision.casefold() not in _QUALIFIED_FIT_DECISIONS:
            blockers.append("FIT_DECISION_NOT_APPLICATION_QUALIFIED")
        if not adaptation_label:
            blockers.append("MISSING_ADAPTATION_LABEL")
        if channel is ApplicationChannel.OTHER_PORTAL:
            blockers.append("UNRESOLVED_CHANNEL_MATERIALIZATION")

        records.append(
            PipelineOpportunityRecord(
                row_number=first_row_number + offset,
                company=cell(row, "Компания"),
                vacancy_title=cell(row, "Вакансия"),
                source=source,
                source_class=source_class,
                vacancy_url=vacancy_url,
                checked_at=cell(row, "Дата проверки"),
                vacancy_status=vacancy_status,
                fit_decision=fit_decision,
                readiness=cell(row, "Готовность"),
                adaptation_label=adaptation_label,
                resume_version=cell(row, "Резюме / версия"),
                stage=cell(row, "Этап"),
                opportunity_id=opportunity_id,
                priority=cell(row, "Приоритет"),
                application_channel=channel,
                blockers=tuple(blockers),
            )
        )

    return tuple(records)
