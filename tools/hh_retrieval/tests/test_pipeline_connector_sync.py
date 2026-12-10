from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from hh_retrieval.pipeline_connector_sync import (
    PipelineConnectorSyncError,
    materialize_connector_snapshot,
)
from hh_retrieval.qualification_inputs import QualificationInputError, load_pipeline_snapshot

NOW = datetime(2026, 9, 29, 14, 0, tzinfo=UTC)


def _envelope(*, observed_at: datetime = NOW) -> dict[str, object]:
    return {
        "schema_version": 1,
        "source_kind": "CHATGPT_GOOGLE_SHEETS_CONNECTOR",
        "spreadsheet_id": "EXAMPLE_PIPELINE_SPREADSHEET_ID",
        "sheet_name": "Pipeline",
        "observed_at": observed_at.isoformat(),
        "headers": [
            "ID пакета",
            "Компания",
            "Вакансия",
            "Карьерный трек",
            "Ссылка на вакансию",
            "Готовность",
            "Этап",
            "Дата отклика",
            "Opportunity ID",
            "Заметки",
        ],
        "rows": [
            [
                "BATCH_001",
                "Example Co",
                "Project Manager",
                "Project / Delivery",
                "https://hh.ru/vacancy/123456",
                "История",
                "Отказ",
                "2026-09-01",
                "OPP-0001",
                "ignored by HH history snapshot",
            ]
        ],
    }


def test_connector_materialization_writes_only_required_pipeline_projection(tmp_path: Path) -> None:
    target = tmp_path / "inputs" / "pipeline.csv"

    result = materialize_connector_snapshot(
        _envelope(),
        target=target,
        max_age_hours=24,
        now=NOW,
    )

    assert result["state"] == "PIPELINE_ONLINE_SYNCED"
    assert result["row_count"] == 1
    snapshot = load_pipeline_snapshot(target, now=NOW, max_age_hours=24)
    assert len(snapshot.records) == 1
    assert snapshot.records[0].company == "Example Co"
    assert snapshot.records[0].vacancy == "Project Manager"
    assert snapshot.records[0].opportunity_id == "OPP-0001"
    text = target.read_text(encoding="utf-8")
    assert "Карьерный трек" not in text
    assert "Заметки" not in text

    provenance_path = target.with_name(target.name + ".connector.json")
    provenance = json.loads(provenance_path.read_text(encoding="utf-8"))
    assert provenance["source_kind"] == "CHATGPT_GOOGLE_SHEETS_CONNECTOR"
    assert provenance["sheet_name"] == "Pipeline"
    assert provenance["row_count"] == 1
    assert provenance["snapshot_digest"] == snapshot.digest


def test_connector_materialization_preserves_observation_time_as_snapshot_time(tmp_path: Path) -> None:
    target = tmp_path / "pipeline.csv"
    observed = NOW - timedelta(hours=3)

    materialize_connector_snapshot(
        _envelope(observed_at=observed),
        target=target,
        max_age_hours=24,
        now=NOW,
    )

    snapshot = load_pipeline_snapshot(target, now=NOW, max_age_hours=24)
    assert snapshot.snapshot_at == observed
    assert snapshot.age_hours == pytest.approx(3.0, abs=0.001)


def test_connector_materialization_rejects_stale_observation(tmp_path: Path) -> None:
    target = tmp_path / "pipeline.csv"

    with pytest.raises(PipelineConnectorSyncError, match="older than the freshness window"):
        materialize_connector_snapshot(
            _envelope(observed_at=NOW - timedelta(hours=25)),
            target=target,
            max_age_hours=24,
            now=NOW,
        )

    assert not target.exists()


def test_connector_materialization_rejects_wrong_sheet(tmp_path: Path) -> None:
    target = tmp_path / "pipeline.csv"
    envelope = _envelope()
    envelope["sheet_name"] = "Batch1 (история)"

    with pytest.raises(PipelineConnectorSyncError, match="must target the Pipeline sheet"):
        materialize_connector_snapshot(
            envelope,
            target=target,
            max_age_hours=24,
            now=NOW,
        )


def test_connector_materialization_rejects_missing_required_column(tmp_path: Path) -> None:
    target = tmp_path / "pipeline.csv"
    envelope = _envelope()
    envelope["headers"] = [
        header for header in envelope["headers"] if header != "Opportunity ID"
    ]

    with pytest.raises(PipelineConnectorSyncError, match="missing required columns"):
        materialize_connector_snapshot(
            envelope,
            target=target,
            max_age_hours=24,
            now=NOW,
        )


def test_invalid_connector_rows_do_not_replace_existing_canonical_snapshot(tmp_path: Path) -> None:
    target = tmp_path / "pipeline.csv"
    materialize_connector_snapshot(
        _envelope(),
        target=target,
        max_age_hours=24,
        now=NOW,
    )
    sidecar = target.with_name(target.name + ".connector.json")
    original_snapshot = target.read_bytes()
    original_sidecar = sidecar.read_bytes()
    original_mtime_ns = target.stat().st_mtime_ns

    invalid = _envelope()
    invalid_rows = invalid["rows"]
    assert isinstance(invalid_rows, list)
    invalid_row = invalid_rows[0]
    assert isinstance(invalid_row, list)
    invalid_row[1] = ""
    invalid_row[2] = ""

    with pytest.raises(QualificationInputError):
        materialize_connector_snapshot(
            invalid,
            target=target,
            max_age_hours=24,
            now=NOW,
        )

    assert target.read_bytes() == original_snapshot
    assert sidecar.read_bytes() == original_sidecar
    assert target.stat().st_mtime_ns == original_mtime_ns
