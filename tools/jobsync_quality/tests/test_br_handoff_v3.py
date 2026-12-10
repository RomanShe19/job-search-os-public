from __future__ import annotations

import json
from pathlib import Path

import pytest

from jobsync_quality.br_candidate import (
    derive_candidate_basis_digest,
    validate_candidate_basis,
)
from jobsync_quality.br_handoff import CandidateHandoffError, validate_contract
from jobsync_quality.br_handoff_v3 import validate_basis_for_handoff_v3

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
_REPO_ROOT = Path(__file__).resolve().parents[3]


def _load(name: str) -> dict:
    value = json.loads((_FIXTURES / name).read_text(encoding="utf-8"))
    assert isinstance(value, dict)
    return value


def test_historical_v3_basis_preserves_accepted_semantics_and_correction() -> None:
    basis = _load("avito_br_candidate_basis_v3.json")
    contract = _load("avito_candidate_handoff_contract.json")

    validate_candidate_basis(basis)

    assert basis["candidate_validation_id"] == (
        "cv-avito-public-career-catalog-20260918-v3"
    )
    assert derive_candidate_basis_digest(basis) == basis["expected_candidate_basis_digest"]
    assert basis["handoff"]["handoff_fingerprint"] == validate_contract(contract)
    assert {
        "ref": (
            "research/process/"
            "JOBSYNC_AVITO_EMPTY_TITLE_AND_SOURCE_DRIFT_CORRECTION_2026-09-18.md"
        ),
        "blob_sha": "4c27be956b95b1897626df3c27c40afc340a0156",
    } in basis["relevant_policy_digests"]


def test_historical_v3_handoff_is_not_current_after_source_registry_drift() -> None:
    basis = _load("avito_br_candidate_basis_v3.json")
    contract = _load("avito_candidate_handoff_contract.json")

    with pytest.raises(
        CandidateHandoffError,
        match=r"repo binding drifted for research/SOURCE_REGISTRY\.md",
    ):
        validate_basis_for_handoff_v3(_REPO_ROOT, basis, contract)


def test_failed_v2_epoch_cannot_be_reused_for_v3_handoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old_basis = _load("avito_br_candidate_basis_v2.json")
    contract = _load("avito_candidate_handoff_contract.json")
    monkeypatch.setattr(
        "jobsync_quality.br_handoff_v3.validate_candidate_basis_repo_bindings",
        lambda *_args: None,
    )

    with pytest.raises(CandidateHandoffError, match="v3 candidate epoch"):
        validate_basis_for_handoff_v3(_REPO_ROOT, old_basis, contract)


def test_v3_basis_remains_generation_zero_and_non_authoritative() -> None:
    basis = _load("avito_br_candidate_basis_v3.json")

    assert basis["base_target_authority_generation"] == 0
    assert basis["authority"] == {
        "authority_mode": "CANDIDATE_VALIDATION",
        "coverage_authority": False,
        "target_authority_generation": 0,
    }
    assert all(value is False for value in basis["writes"].values())
