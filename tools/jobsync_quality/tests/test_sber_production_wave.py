from __future__ import annotations

import copy
from datetime import UTC, datetime
from pathlib import Path

import pytest

from jobsync_quality.contracts import load_json
from jobsync_quality.sber_candidate_bundle import build_candidate_start, project_record
from jobsync_quality.sber_production_wave import (
    SberProductionWaveError,
    validate_candidate_start_current,
    validate_generation_result,
    validate_shadow_stability,
)


def _packet(url: str, title: str, ordinal: int) -> dict:
    record = project_record({"url": url, "title": title})
    return {
        "schema_version": 1,
        "source_id": "corp-sber",
        "coverage_target_lineage_id": "sber-public-career-catalog",
        "candidate_validation_id": "cv-sber-public-career-catalog-20260919-v1",
        "window_ordinal": ordinal,
        "declared_total": 1,
        "observation_count": 1,
        "records": [record],
    }


def test_counted_shadow_windows_require_exact_stable_identity_and_projection() -> None:
    url = "https://developers.sber.ru/kak-v-sbere/vacancies/project_alpha"
    first = _packet(url, "Project Manager", 1)
    second = _packet(url, "Project Manager", 2)
    validate_shadow_stability(first, second)

    changed_title = _packet(url, "Senior Project Manager", 2)
    with pytest.raises(SberProductionWaveError, match="material projection changed"):
        validate_shadow_stability(first, changed_title)

    changed_url = _packet(
        "https://developers.sber.ru/kak-v-sbere/vacancies/project_beta",
        "Project Manager",
        2,
    )
    with pytest.raises(SberProductionWaveError, match="identity set changed"):
        validate_shadow_stability(first, changed_url)


def test_shadow_accounting_drift_fails_closed() -> None:
    url = "https://developers.sber.ru/kak-v-sbere/vacancies/project_alpha"
    first = _packet(url, "Project Manager", 1)
    second = _packet(url, "Project Manager", 2)
    second["declared_total"] = 2
    with pytest.raises(SberProductionWaveError, match="accounting drifted"):
        validate_shadow_stability(first, second)


def test_candidate_start_must_match_current_contract_exactly() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    contract_path = (
        repo_root
        / "tools/jobsync_quality/fixtures/sber_gate_br_production_bundle_contract_v1.json"
    )
    contract = load_json(contract_path)
    start = build_candidate_start(
        repo_root,
        contract_path,
        contract,
        datetime(2026, 9, 19, 17, 30, tzinfo=UTC),
    )
    validate_candidate_start_current(repo_root, contract_path, contract, start)

    mutated = copy.deepcopy(start)
    mutated["candidate_target_digest"] = "0" * 64
    with pytest.raises(RuntimeError, match="payload digest mismatch"):
        validate_candidate_start_current(repo_root, contract_path, contract, mutated)


def test_generation_result_requires_zero_forbidden_writes_and_exact_handoff_count() -> None:
    result = {
        "state": "PASS_SBER_GENERATION1_PRODUCTION_BUNDLE",
        "source_id": "corp-sber",
        "coverage_target_lineage_id": "sber-public-career-catalog",
        "target_authority_generation": 1,
        "effective_trust_status": "TRUSTED_FOR_COVERAGE",
        "successful_production_sweeps_since_accept": 1,
        "consumer_watermark": 1,
        "downstream_readback_confirmed": True,
        "source_sweep_log_mutation_count": 0,
        "pipeline_mutation_count": 0,
        "application_log_mutation_count": 0,
        "employer_site_write_count": 0,
        "external_write_count": 0,
        "readback_confirmed": True,
        "observation_count": 56,
        "passed_to_normalization_count": 56,
    }
    validate_generation_result(result)

    mutated = copy.deepcopy(result)
    mutated["source_sweep_log_mutation_count"] = 1
    with pytest.raises(SberProductionWaveError, match="source_sweep_log_mutation_count"):
        validate_generation_result(mutated)

    mutated = copy.deepcopy(result)
    mutated["passed_to_normalization_count"] = 55
    with pytest.raises(SberProductionWaveError, match="handoff accounting drifted"):
        validate_generation_result(mutated)
