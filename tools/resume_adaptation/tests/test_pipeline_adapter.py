import pytest

from resume_adaptation.models import ApplicationChannel
from resume_adaptation.pipeline_adapter import infer_application_channel, normalize_pipeline_table

_HEADERS = [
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
]


def _row(*, fit: str = "Откликаться", url: str = "https://hh.ru/vacancy/42") -> list[str]:
    return [
        "RWB",
        "Менеджер проекта ИТ",
        "HeadHunter",
        "HH",
        url,
        "10.09.2026",
        "Активна",
        fit,
        "Не готова",
        "Лёгкая",
        "",
        "К отклику",
        "OPP-0036",
        "P1",
    ]


def test_hh_is_recognized_from_source_even_if_url_is_missing() -> None:
    assert infer_application_channel(
        source="HeadHunter", source_class="HH", vacancy_url=""
    ) is ApplicationChannel.HEADHUNTER


def test_official_non_hh_source_is_direct_employer() -> None:
    assert infer_application_channel(
        source="Sber Careers",
        source_class="Официальный",
        vacancy_url="https://rabota.sber.ru/search/42",
    ) is ApplicationChannel.DIRECT_EMPLOYER


def test_nonaccepted_portal_is_not_silently_treated_as_direct_employer() -> None:
    assert infer_application_channel(
        source="Хабр Карьера",
        source_class="Хабр",
        vacancy_url="https://career.habr.com/vacancies/42",
    ) is ApplicationChannel.OTHER_PORTAL


def test_pipeline_normalization_flags_missing_exact_url() -> None:
    record = normalize_pipeline_table([_HEADERS, _row(url="")], first_row_number=127)[0]
    assert record.row_number == 128
    assert record.application_channel is ApplicationChannel.HEADHUNTER
    assert "MISSING_EXACT_URL" in record.blockers


def test_pipeline_normalization_blocks_non_application_fit() -> None:
    record = normalize_pipeline_table([_HEADERS, _row(fit="Не откликаться")])[0]
    assert "FIT_DECISION_NOT_APPLICATION_QUALIFIED" in record.blockers


def test_pipeline_normalization_allows_stretch_fit() -> None:
    record = normalize_pipeline_table([_HEADERS, _row(fit="С натяжкой")])[0]
    assert "FIT_DECISION_NOT_APPLICATION_QUALIFIED" not in record.blockers


def test_duplicate_header_fails_closed_instead_of_last_column_wins() -> None:
    with pytest.raises(ValueError, match="ambiguous/duplicated"):
        normalize_pipeline_table([_HEADERS + ["Opportunity ID"], _row() + ["OPP-OTHER"]])


def test_bool_first_row_number_is_not_accepted_as_integer() -> None:
    with pytest.raises(ValueError, match="must be an integer"):
        normalize_pipeline_table([_HEADERS, _row()], first_row_number=True)
