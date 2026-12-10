from __future__ import annotations

import builtins
import csv
import json
import os
import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path

from hh_retrieval.pipeline_refresh import ensure_fresh_pipeline_snapshot
from hh_retrieval.qualification_config import QualificationConfig

NOW = datetime(2026, 9, 22, 12, 0, tzinfo=UTC)
_PACKAGE_ROOT = Path(__file__).resolve().parents[1]
_PIPELINE_REFRESH = _PACKAGE_ROOT / "src" / "hh_retrieval" / "pipeline_refresh.py"
_PYPROJECT = _PACKAGE_ROOT / "pyproject.toml"
_EXAMPLE_CONFIG = _PACKAGE_ROOT / "config" / "qualification.example.json"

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
                "ID пакета": "batch-architecture-guard",
                "Компания": company,
                "Вакансия": "IT Project Manager",
                "Ссылка на вакансию": "https://hh.ru/vacancy/123456",
                "Готовность": "",
                "Этап": "",
                "Дата отклика": "",
                "Opportunity ID": "opp-architecture-guard",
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


def test_hh_runtime_has_no_google_auth_dependency() -> None:
    payload = tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))
    dependencies = payload["project"]["dependencies"]
    normalized = [str(value).casefold() for value in dependencies]

    assert all("google-auth" not in value for value in normalized)
    assert all("google-api-python-client" not in value for value in normalized)


def test_pipeline_refresh_contains_no_google_sheets_network_path() -> None:
    source = _PIPELINE_REFRESH.read_text(encoding="utf-8").casefold()
    forbidden = (
        "google.auth",
        "google.oauth",
        "googleapiclient",
        "authorizedsession",
        "sheets.googleapis.com",
        "spreadsheets.readonly",
        "urllib.request",
        "urlopen(",
        "requests.",
        "httpx.",
        "httpsconnection",
    )

    for token in forbidden:
        assert token not in source, token


def test_example_config_keeps_repo_owned_local_refresh_handoff() -> None:
    payload = json.loads(_EXAMPLE_CONFIG.read_text(encoding="utf-8"))

    assert payload["pipeline_snapshot"].endswith("pipeline.csv")
    assert payload["pipeline_refresh_source"].endswith("pipeline-source.csv")


def test_local_refresh_succeeds_even_when_google_imports_are_forbidden(
    monkeypatch,
    tmp_path: Path,
) -> None:
    target = _write_pipeline(
        tmp_path / "canonical" / "pipeline.csv",
        company="Stale",
        when=NOW - timedelta(hours=30),
    )
    source = _write_pipeline(
        tmp_path / "exports" / "pipeline-source.csv",
        company="Fresh local export",
        when=NOW - timedelta(hours=1),
    )

    real_import = builtins.__import__

    def reject_google_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "google" or name.startswith("google."):
            raise AssertionError("HH Pipeline preflight must not require Google OAuth/ADC runtime")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", reject_google_import)

    result = ensure_fresh_pipeline_snapshot(_config(target, source=source), now=NOW)

    assert result.refreshed is True
    assert result.source_kind == "LOCAL_REFRESH_SOURCE"
    assert result.snapshot.records[0].company == "Fresh local export"
