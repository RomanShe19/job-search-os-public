from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from jobsync_quality.contracts import load_json
from jobsync_quality.sber_pilot import (
    SberPilotError,
    _challenge_detected,
    parse_catalog,
    parse_declared_total,
    reconcile_catalog,
    validate_pre_pilot_bindings,
)


def test_parse_catalog_extracts_exact_sber_links_and_deduplicates() -> None:
    html = """
    <div>3 вакансии</div>
    <a href="/kak-v-sbere/vacancies/project_alpha">Project Manager</a>
    <a href="/kak-v-sbere/vacancies/project_alpha/">Project Manager</a>
    <a href="/kak-v-sbere/vacancies/sochi/project_beta">Delivery Manager</a>
    <a href="https://developers.sber.ru/kak-v-sbere/vacancies/implementation_gamma">
      Implementation Manager
    </a>
    <a href="https://example.test/kak-v-sbere/vacancies/noise">External</a>
    <a href="/kak-v-sbere">Noise</a>
    """
    vacancies = parse_catalog(html, "https://developers.sber.ru/kak-v-sbere/vacancies")
    assert vacancies == [
        {
            "title": "Implementation Manager",
            "url": "https://developers.sber.ru/kak-v-sbere/vacancies/implementation_gamma",
        },
        {
            "title": "Project Manager",
            "url": "https://developers.sber.ru/kak-v-sbere/vacancies/project_alpha",
        },
        {
            "title": "Delivery Manager",
            "url": "https://developers.sber.ru/kak-v-sbere/vacancies/sochi/project_beta",
        },
    ]


def test_declared_total_is_independent_from_link_parser() -> None:
    html = "<main><strong>56 вакансий</strong><a href='/noise'>x</a></main>"
    assert parse_declared_total(html) == 56


def test_declared_total_ambiguity_fails_closed() -> None:
    with pytest.raises(SberPilotError, match="missing or ambiguous"):
        parse_declared_total("<div>56 вакансий</div><div>57 вакансий</div>")


def test_reconciliation_requires_exact_cardinality() -> None:
    vacancies = [
        {"title": "A", "url": "https://developers.sber.ru/kak-v-sbere/vacancies/a"},
        {"title": "B", "url": "https://developers.sber.ru/kak-v-sbere/vacancies/b"},
    ]
    reconcile_catalog(vacancies, 2)
    with pytest.raises(SberPilotError, match="reconciliation failed"):
        reconcile_catalog(vacancies, 3)


def test_normal_smartcaptcha_form_text_is_not_access_challenge() -> None:
    body = "принимаю условия обработки данных SmartCaptcha".encode()
    assert _challenge_detected(body) is False
    assert _challenge_detected(b"<title>Captcha</title>") is True


def test_committed_intent_preserves_accepted_historical_bindings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo_root = Path(__file__).resolve().parents[3]
    intent = load_json(
        repo_root / "tools/jobsync_quality/fixtures/sber_bounded_pilot_intent_v1.json"
    )

    def historical_blob(_repo_root: Path, relative_path: str) -> str:
        if relative_path == "research/SOURCE_REGISTRY.md":
            return intent["source_registry_blob_sha"]
        if relative_path == intent["value"]["baseline_ref"]:
            return intent["value"]["baseline_blob_sha"]
        raise AssertionError(f"unexpected historical binding: {relative_path}")

    monkeypatch.setattr("jobsync_quality.sber_pilot._git_blob_sha", historical_blob)
    checked_at = datetime.fromisoformat(
        intent["route_smoke"]["checked_at"].replace("Z", "+00:00")
    )
    validate_pre_pilot_bindings(repo_root, intent, checked_at + timedelta(minutes=1))


def test_stale_route_smoke_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    intent = {
        "source_registry_blob_sha": "a" * 40,
        "source_registry_entry_ref": f"research/SOURCE_REGISTRY.md@{'a' * 40}#Tier1:Сбер",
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

    monkeypatch.setattr("jobsync_quality.sber_pilot._git_blob_sha", fake_blob)
    now = datetime(2026, 9, 19, 12, 1, tzinfo=UTC)
    with pytest.raises(SberPilotError, match="route smoke is stale"):
        validate_pre_pilot_bindings(tmp_path, intent, now)
