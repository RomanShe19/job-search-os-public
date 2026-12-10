from __future__ import annotations

import csv
import io
import os
from datetime import timedelta
from pathlib import Path

import pytest

from hh_retrieval.qualification_inputs import (
    QualificationInputError,
    apply_duplicate_history,
    canonicalize_url,
    load_latest_candidate_batch,
    load_pipeline_snapshot,
    newest_first,
)
from hh_retrieval.qualification_models import DuplicateState, PipelineHistoryRecord

from tests.qualification_helpers import (
    NOW,
    establish_operator_batch,
    establish_zero_delta_operator,
    normalized_candidate,
    write_pipeline_jsonl,
)


def test_load_latest_candidate_batch_binds_operation_digest_and_schema(tmp_path: Path) -> None:
    operator_root, operation_id, digest = establish_operator_batch(
        tmp_path / "operator",
        (normalized_candidate("101"), normalized_candidate("102", title="Delivery Manager")),
    )

    source = load_latest_candidate_batch(operator_root)

    assert source.operation_id == operation_id
    assert source.candidate_batch_digest == digest
    assert [candidate.vacancy_id for candidate in source.candidates] == ["101", "102"]
    assert all(candidate.disposition == "NEW" for candidate in source.candidates)


def test_zero_delta_latest_routine_is_not_replaced_by_older_batch(tmp_path: Path) -> None:
    operator_root, operation_id = establish_zero_delta_operator(tmp_path / "operator")

    source = load_latest_candidate_batch(operator_root)

    assert source.operation_id == operation_id
    assert source.candidates == ()
    assert source.candidate_batch_ref is None
    assert source.candidate_batch_digest is None


def test_pipeline_jsonl_snapshot_enforces_freshness(tmp_path: Path) -> None:
    path = write_pipeline_jsonl(
        tmp_path / "pipeline.jsonl",
        (
            {
                "company": "Example",
                "vacancy": "IT Project Manager",
                "exact_url": "https://hh.ru/vacancy/101",
                "readiness": "История",
                "stage": "Отклик отправлен",
                "date_applied": "02.09.2026",
                "opportunity_id": "OPP-1001",
                "batch_id": "BATCH_010",
            },
        ),
        now=NOW,
    )

    snapshot = load_pipeline_snapshot(path, now=NOW + timedelta(hours=23), max_age_hours=24)
    assert snapshot.records[0].opportunity_id == "OPP-1001"

    with pytest.raises(QualificationInputError, match="older than"):
        load_pipeline_snapshot(path, now=NOW + timedelta(hours=25), max_age_hours=24)


def test_pipeline_csv_accepts_real_pipeline_header_contract(tmp_path: Path) -> None:
    headers = [
        "ID пакета",
        "Компания",
        "Вакансия",
        "Карьерный трек",
        "Источник",
        "Класс источника",
        "Ссылка на вакансию",
        "Дата проверки",
        "География / формат",
        "География подходит",
        "Работа из России",
        "Статус вакансии",
        "В рамках поиска",
        "Допуск",
        "Решение по соответствию",
        "Проверка дубля",
        "Готовность",
        "Адаптация резюме",
        "Резюме / версия",
        "Сопроводительное письмо",
        "Этап",
        "Дата отклика",
        "Следующее действие / результат",
        "Заметки",
        "Opportunity ID",
    ]
    stream = io.StringIO()
    writer = csv.DictWriter(stream, fieldnames=headers)
    writer.writeheader()
    writer.writerow(
        {
            "ID пакета": "BATCH_010",
            "Компания": "Example",
            "Вакансия": "IT Project Manager",
            "Ссылка на вакансию": "https://hh.ru/vacancy/101?from=search",
            "Готовность": "История",
            "Этап": "Отклик отправлен",
            "Дата отклика": "02.09.2026",
            "Opportunity ID": "OPP-1001",
        }
    )
    path = tmp_path / "pipeline.csv"
    path.write_text(stream.getvalue(), encoding="utf-8")
    timestamp = NOW.timestamp()
    os.utime(path, (timestamp, timestamp))

    snapshot = load_pipeline_snapshot(path, now=NOW, max_age_hours=24)

    assert len(snapshot.records) == 1
    assert snapshot.records[0].company == "Example"
    assert snapshot.records[0].exact_url == "https://hh.ru/vacancy/101?from=search"


def test_pipeline_snapshot_helper_is_windows_powershell_51_encoding_safe() -> None:
    script = Path(__file__).resolve().parents[1] / "scripts" / "mvpb-export-pipeline-snapshot.ps1"
    raw = script.read_bytes()

    # Windows PowerShell 5.1 treats UTF-8 source without BOM as the active ANSI
    # code page. Keeping the helper ASCII-only prevents source-level mojibake.
    assert raw.isascii()
    text = raw.decode("ascii")
    assert "Import-Csv -LiteralPath $source -Encoding UTF8" in text
    assert "ConvertFrom-Utf8Base64" in text


def test_exact_history_duplicate_wins_over_same_role_context(tmp_path: Path) -> None:
    operator_root, _operation_id, _digest = establish_operator_batch(
        tmp_path / "operator",
        (normalized_candidate("101"),),
    )
    candidate = load_latest_candidate_batch(operator_root).candidates[0]
    records = (
        PipelineHistoryRecord(
            company="Example",
            vacancy="IT Project Manager",
            exact_url="https://hh.ru/vacancy/101?from=old#fragment",
            readiness="История",
            stage="Отклик отправлен",
            date_applied="02.09.2026",
            opportunity_id="OPP-1001",
            batch_id="BATCH_010",
        ),
    )

    result = apply_duplicate_history((candidate,), records)

    assert result[0].duplicate_state is DuplicateState.EXACT_HISTORY_DUPLICATE
    assert result[0].duplicate_context == ("opportunity:OPP-1001",)


def test_same_company_title_new_exact_identity_is_not_rejected(tmp_path: Path) -> None:
    operator_root, _operation_id, _digest = establish_operator_batch(
        tmp_path / "operator",
        (normalized_candidate("202", company="Example", title="IT Project Manager"),),
    )
    candidate = load_latest_candidate_batch(operator_root).candidates[0]
    records = (
        PipelineHistoryRecord(
            company="example",
            vacancy="IT PROJECT-MANAGER",
            exact_url="https://hh.ru/vacancy/101",
            readiness="История",
            stage="Отказ",
            date_applied="01.09.2026",
            opportunity_id="OPP-1000",
            batch_id="BATCH_009",
        ),
    )

    result = apply_duplicate_history((candidate,), records)

    assert result[0].duplicate_state is DuplicateState.SAME_ROLE_NEW_ID_HISTORY
    assert result[0].vacancy_id == "202"


def test_newest_first_uses_max_updated_published_then_retrieved(tmp_path: Path) -> None:
    operator_root, _operation_id, _digest = establish_operator_batch(
        tmp_path / "operator",
        (
            normalized_candidate(
                "101",
                published_at="2026-09-02T08:00:00+00:00",
                updated_at="2026-09-02T11:00:00+00:00",
            ),
            normalized_candidate(
                "102",
                published_at="2026-09-02T10:00:00+00:00",
                updated_at=None,
            ),
            normalized_candidate(
                "103",
                published_at=None,
                updated_at=None,
                retrieved_at="2026-09-02T09:00:00+00:00",
            ),
        ),
    )
    candidates = load_latest_candidate_batch(operator_root).candidates

    ordered = newest_first(candidates)

    assert [candidate.vacancy_id for candidate in ordered] == ["101", "102", "103"]


def test_canonical_url_removes_query_fragment_and_default_port() -> None:
    assert canonicalize_url("HTTPS://HH.RU:443/vacancy/101/?a=1#x") == "https://hh.ru/vacancy/101"
