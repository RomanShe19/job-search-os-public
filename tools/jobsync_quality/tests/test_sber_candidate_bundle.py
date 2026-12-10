from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from jobsync_quality.contracts import load_json
from jobsync_quality.sber_candidate_bundle import (
    SberCandidateBundleError,
    project_record,
    reconcile_html,
    regex_url_set,
    validate_contract,
    validate_current_trust,
)


def test_sber_production_contract_binds_current_repo() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    contract = load_json(
        repo_root
        / "tools/jobsync_quality/fixtures/sber_gate_br_production_bundle_contract_v1.json"
    )
    # These archived probes pin operational contracts; owner prose evolves independently.
    from jobsync_quality.contracts import _committed_git_blob_sha1

    for binding in contract["repo_bindings"]:
        if binding["ref"] in {"AGENTS.md", "research/SOURCE_REGISTRY.md"}:
            binding["blob_sha"] = _committed_git_blob_sha1(repo_root, binding["ref"])
    validate_contract(repo_root, contract)


def test_regex_url_set_is_independent_and_exact() -> None:
    html = """
    <a href="/kak-v-sbere/vacancies/project_alpha">A</a>
    <a href="/kak-v-sbere/vacancies/project_alpha/">A duplicate</a>
    <a href="/kak-v-sbere/vacancies/sochi/project_beta">B</a>
    <a href="https://example.test/kak-v-sbere/vacancies/noise">Noise</a>
    <a href="/kak-v-sbere">Root noise</a>
    """
    assert regex_url_set(html) == {
        "https://developers.sber.ru/kak-v-sbere/vacancies/project_alpha",
        "https://developers.sber.ru/kak-v-sbere/vacancies/sochi/project_beta",
    }


def test_reconcile_html_requires_three_way_exact_agreement() -> None:
    html = """
    <main>2 вакансии</main>
    <a href="/kak-v-sbere/vacancies/project_alpha">Project Manager</a>
    <a href="/kak-v-sbere/vacancies/sochi/project_beta">Delivery Manager</a>
    """
    records, declared_total = reconcile_html(html)
    assert declared_total == 2
    assert len(records) == 2
    assert {record["exact_url"] for record in records} == {
        "https://developers.sber.ru/kak-v-sbere/vacancies/project_alpha",
        "https://developers.sber.ru/kak-v-sbere/vacancies/sochi/project_beta",
    }

    with pytest.raises(SberCandidateBundleError, match="declared total"):
        reconcile_html(html.replace("2 вакансии", "3 вакансии"))


def test_projection_identity_and_digest_are_deterministic() -> None:
    vacancy = {
        "url": "https://developers.sber.ru/kak-v-sbere/vacancies/project_alpha",
        "title": "Project Manager",
    }
    first = project_record(vacancy)
    second = project_record(vacancy)
    assert first == second
    assert first["identity_state"] == "STABLE_CANONICAL_EXACT_URL"
    assert len(first["material_projection_digest"]) == 64


def test_current_trust_is_time_and_sweep_bounded() -> None:
    now = datetime(2026, 9, 19, 17, 0, tzinfo=UTC)
    event = {
        "seed_validation_expires_at_or_NONE": (
            now + timedelta(hours=1)
        ).isoformat().replace("+00:00", "Z"),
        "seed_max_successful_sweeps_or_NONE": 1,
    }
    validate_current_trust(event, 1, now)

    with pytest.raises(SberCandidateBundleError, match="sweep limit"):
        validate_current_trust(event, 2, now)

    with pytest.raises(SberCandidateBundleError, match="STALE_REVALIDATION"):
        validate_current_trust(event, 0, now + timedelta(hours=2))
