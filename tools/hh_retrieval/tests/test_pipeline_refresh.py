from __future__ import annotations

import csv
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from hh_retrieval import pipeline_refresh
from hh_retrieval.pipeline_refresh import PipelineRefreshError, ensure_fresh_pipeline_snapshot
from hh_retrieval.qualification_config import QualificationConfig

NOW = datetime(2026, 9, 8, 10, 0, tzinfo=UTC)

_HEADERS = (
    "ID пакета",
    "Компания",
    "Вакансия",
    "Ссылка на вакансию",
    "Готовность",
    "Этап",
    "Дата отклика",
    "Opportunity ID",
)


def _write_pipeline(path: Path, *, company: str, when: datetime) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=_HEADERS)
        writer.writeheader()
        writer.writerow(
            {
                "ID пакета": "batch-test",
                "Компания": company,
                "Вакансия": "IT Project Manager",
                "Ссылка на вакансию": "https://hh.ru/vacancy/123456",
                "Готовность": "",
                "Этап": "",
                "Дата отклика": "",
                "Opportunity ID": "opp-test",
            }
        )
    stamp = when.timestamp()
    os.utime(path, (stamp, stamp))
    return path


def _config(target: Path, *, source: Path | None = None) -> QualificationConfig:
    return QualificationConfig(
        pipeline_snapshot=target,
        profile_context=target.parent / "profile.md",
        semantic_adapter=("python", "adapter.py"),
        pipeline_snapshot_max_age_hours=24,
        pipeline_refresh_source=source,
    )


def test_fresh_configured_snapshot_requires_no_refresh_source(tmp_path: Path) -> None:
    target = _write_pipeline(
        tmp_path / "pipeline.csv",
        company="Current",
        when=NOW - timedelta(hours=1),
    )

    result = ensure_fresh_pipeline_snapshot(_config(target), now=NOW)

    assert result.refreshed is False
    assert result.source_kind == "CONFIGURED_SNAPSHOT"
    assert result.snapshot.records[0].company == "Current"
    assert result.source_snapshot_at == result.snapshot.snapshot_at


def test_stale_target_is_atomically_refreshed_from_newer_fresh_source(tmp_path: Path) -> None:
    target = _write_pipeline(
        tmp_path / "canonical" / "pipeline.csv",
        company="Old",
        when=NOW - timedelta(hours=30),
    )
    source = _write_pipeline(
        tmp_path / "exports" / "pipeline.csv",
        company="Fresh",
        when=NOW - timedelta(hours=2),
    )
    source_mtime_ns = source.stat().st_mtime_ns
    source_bytes = source.read_bytes()

    result = ensure_fresh_pipeline_snapshot(_config(target, source=source), now=NOW)

    assert result.refreshed is True
    assert result.source_kind == "LOCAL_REFRESH_SOURCE"
    assert target.read_bytes() == source_bytes
    assert target.stat().st_mtime_ns == source_mtime_ns
    assert result.snapshot.records[0].company == "Fresh"
    assert result.snapshot.age_hours == pytest.approx(2.0, abs=0.001)


def test_newer_fresh_target_is_not_overwritten_by_older_source(tmp_path: Path) -> None:
    target = _write_pipeline(
        tmp_path / "canonical" / "pipeline.csv",
        company="Target",
        when=NOW - timedelta(hours=1),
    )
    source = _write_pipeline(
        tmp_path / "exports" / "pipeline.csv",
        company="Source",
        when=NOW - timedelta(hours=2),
    )
    before = target.read_bytes()

    result = ensure_fresh_pipeline_snapshot(_config(target, source=source), now=NOW)

    assert result.refreshed is False
    assert target.read_bytes() == before
    assert result.snapshot.records[0].company == "Target"


def test_missing_refresh_source_does_not_block_already_fresh_target(tmp_path: Path) -> None:
    target = _write_pipeline(
        tmp_path / "canonical" / "pipeline.csv",
        company="Target",
        when=NOW - timedelta(hours=1),
    )

    result = ensure_fresh_pipeline_snapshot(
        _config(target, source=tmp_path / "missing.csv"),
        now=NOW,
    )

    assert result.refreshed is False
    assert result.snapshot.records[0].company == "Target"


def test_newer_malformed_refresh_source_blocks_fresh_older_target(tmp_path: Path) -> None:
    target = _write_pipeline(
        tmp_path / "canonical" / "pipeline.csv",
        company="Target",
        when=NOW - timedelta(hours=1),
    )
    source = tmp_path / "exports" / "pipeline.csv"
    source.parent.mkdir(parents=True)
    source.write_text("not,a,valid,pipeline\n", encoding="utf-8")
    stamp = (NOW - timedelta(minutes=30)).timestamp()
    os.utime(source, (stamp, stamp))
    before = target.read_bytes()

    with pytest.raises(PipelineRefreshError, match="not trustworthy"):
        ensure_fresh_pipeline_snapshot(_config(target, source=source), now=NOW)

    assert target.read_bytes() == before


def test_same_timestamp_different_digest_fails_closed(tmp_path: Path) -> None:
    stamp = NOW - timedelta(hours=1)
    target = _write_pipeline(
        tmp_path / "canonical" / "pipeline.csv",
        company="Target",
        when=stamp,
    )
    source = _write_pipeline(
        tmp_path / "exports" / "pipeline.csv",
        company="Source",
        when=stamp,
    )

    with pytest.raises(PipelineRefreshError, match="same timestamp but different digests"):
        ensure_fresh_pipeline_snapshot(_config(target, source=source), now=NOW)


def test_stale_target_and_stale_source_fail_closed_without_touching_target(tmp_path: Path) -> None:
    target = _write_pipeline(
        tmp_path / "canonical" / "pipeline.csv",
        company="Target",
        when=NOW - timedelta(hours=30),
    )
    source = _write_pipeline(
        tmp_path / "exports" / "pipeline.csv",
        company="Source",
        when=NOW - timedelta(hours=28),
    )
    before_mtime = target.stat().st_mtime_ns
    before = target.read_bytes()

    with pytest.raises(PipelineRefreshError, match="Neither the Pipeline snapshot"):
        ensure_fresh_pipeline_snapshot(_config(target, source=source), now=NOW)

    assert target.read_bytes() == before
    assert target.stat().st_mtime_ns == before_mtime


def test_stale_target_without_refresh_source_fails_closed(tmp_path: Path) -> None:
    target = _write_pipeline(
        tmp_path / "pipeline.csv",
        company="Old",
        when=NOW - timedelta(hours=30),
    )

    with pytest.raises(PipelineRefreshError, match="no local refresh source"):
        ensure_fresh_pipeline_snapshot(_config(target), now=NOW)


def test_future_dated_refresh_source_cannot_create_false_freshness(tmp_path: Path) -> None:
    target = _write_pipeline(
        tmp_path / "canonical" / "pipeline.csv",
        company="Old",
        when=NOW - timedelta(hours=30),
    )
    source = _write_pipeline(
        tmp_path / "exports" / "pipeline.csv",
        company="Future",
        when=NOW + timedelta(hours=1),
    )
    before = target.read_bytes()

    with pytest.raises(PipelineRefreshError, match="Neither the Pipeline snapshot"):
        ensure_fresh_pipeline_snapshot(_config(target, source=source), now=NOW)

    assert target.read_bytes() == before


def test_refresh_rejects_cross_format_copy(tmp_path: Path) -> None:
    target = tmp_path / "canonical" / "pipeline.jsonl"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("{}\n", encoding="utf-8")
    old = (NOW - timedelta(hours=30)).timestamp()
    os.utime(target, (old, old))
    source = _write_pipeline(
        tmp_path / "exports" / "pipeline.csv",
        company="Fresh",
        when=NOW - timedelta(hours=1),
    )

    with pytest.raises(PipelineRefreshError, match="formats do not match"):
        ensure_fresh_pipeline_snapshot(_config(target, source=source), now=NOW)


def test_atomic_publication_os_error_maps_to_stable_refresh_failure(
    monkeypatch,
    tmp_path: Path,
) -> None:
    target = _write_pipeline(
        tmp_path / "canonical" / "pipeline.csv",
        company="Old",
        when=NOW - timedelta(hours=30),
    )
    source = _write_pipeline(
        tmp_path / "exports" / "pipeline.csv",
        company="Fresh",
        when=NOW - timedelta(hours=1),
    )
    before = target.read_bytes()

    def fail_replace(source_path, target_path) -> None:
        del source_path, target_path
        raise OSError("synthetic publication failure")

    monkeypatch.setattr(pipeline_refresh.os, "replace", fail_replace)

    with pytest.raises(PipelineRefreshError, match="atomic publication failed"):
        ensure_fresh_pipeline_snapshot(_config(target, source=source), now=NOW)

    assert target.read_bytes() == before
