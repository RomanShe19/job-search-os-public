from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from jobsync_quality.contracts import load_json
from jobsync_quality.yandex_pilot import (
    YandexPilotError,
    parse_listing,
    validate_pre_pilot_bindings,
)


def test_parse_listing_extracts_exact_yandex_vacancies_and_deduplicates() -> None:
    html = """
    <a href="/jobs/vacancies/menedzher-proektov-v-fintekh-10001">
      Менеджер проектов в Финтех
    </a>
    <a href="/jobs/vacancies/menedzher-proektov-v-fintekh-10001/">
      Менеджер проектов в Финтех — duplicate card
    </a>
    <a href="https://yandex.ru/jobs/vacancies/tekhnicheskii-menedzher-10002">
      Технический менеджер проектов
    </a>
    <a href="https://example.test/jobs/vacancies/noise-1">External</a>
    <a href="/jobs/vacancies">Root</a>
    """
    vacancies = parse_listing(html, "https://yandex.ru/jobs/vacancies")
    assert vacancies == [
        {
            "title": "Менеджер проектов в Финтех — duplicate card",
            "url": "https://yandex.ru/jobs/vacancies/menedzher-proektov-v-fintekh-10001",
        },
        {
            "title": "Технический менеджер проектов",
            "url": "https://yandex.ru/jobs/vacancies/tekhnicheskii-menedzher-10002",
        },
    ]


def test_committed_intent_preserves_accepted_historical_bindings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo_root = Path(__file__).resolve().parents[3]
    intent = load_json(
        repo_root / "tools/jobsync_quality/fixtures/yandex_bounded_pilot_intent_v1.json"
    )

    def historical_blob(_repo_root: Path, relative_path: str) -> str:
        if relative_path == "research/SOURCE_REGISTRY.md":
            return intent["source_registry_blob_sha"]
        if relative_path == intent["value"]["baseline_ref"]:
            return intent["value"]["baseline_blob_sha"]
        raise AssertionError(f"unexpected historical binding: {relative_path}")

    monkeypatch.setattr("jobsync_quality.yandex_pilot._git_blob_sha", historical_blob)
    checked_at = datetime.fromisoformat(
        intent["route_smoke"]["checked_at"].replace("Z", "+00:00")
    )
    validate_pre_pilot_bindings(repo_root, intent, checked_at + timedelta(minutes=1))


def test_yandex_route_smoke_staleness_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    intent = {
        "source_registry_blob_sha": "a" * 40,
        "source_registry_entry_ref": f"research/SOURCE_REGISTRY.md@{'a' * 40}#Tier1:Яндекс",
        "route_smoke": {"checked_at": "2026-09-18T00:00:00Z"},
        "value": {
            "baseline_ref": "baseline.md",
            "baseline_blob_sha": "b" * 40,
            "baseline_coverage_state": "COMPLETE_WITH_LIMITATIONS",
            "baseline_source_specific_exact_count": None,
        },
    }

    def fake_blob(_repo_root: Path, _relative_path: str) -> str:
        return "b" * 40

    monkeypatch.setattr("jobsync_quality.yandex_pilot._git_blob_sha", fake_blob)
    now = datetime.fromisoformat("2026-09-19T12:01:00+00:00")
    with pytest.raises(YandexPilotError, match="route smoke is stale"):
        validate_pre_pilot_bindings(tmp_path, intent, now)
