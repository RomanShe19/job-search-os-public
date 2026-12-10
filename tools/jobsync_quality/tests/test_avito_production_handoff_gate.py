from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

import jobsync_quality.avito_production_handoff_gate as gate
from jobsync_quality.avito_production_handoff_acceptance import (
    AvitoProductionHandoffError,
)
from jobsync_quality.br_candidate import jcs_sha256

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def _contract() -> dict:
    value = json.loads(
        (_FIXTURES / "avito_production_handoff_contract_v1.json").read_text(
            encoding="utf-8"
        )
    )
    assert isinstance(value, dict)
    return value


def _packet() -> dict:
    exact_url = "https://career.avito.com/vacancies/razrabotka/20551/"
    record_id = "corp-avito:url:" + hashlib.sha256(
        exact_url.encode("utf-8")
    ).hexdigest()
    return {
        "schema_version": 1,
        "contract_id": "avito-candidate-handoff-v1",
        "identity_basis": "PROVEN_CANONICAL_EXACT_URL",
        "candidate_validation_id": "cv-avito-public-career-catalog-20260918-v3",
        "candidate_validation_basis_digest": gate._V3_BASIS_DIGEST,
        "source_id": "corp-avito",
        "coverage_target_lineage_id": "avito-public-career-catalog",
        "pilot_run_id": "AVITO-TEST",
        "reconciliation_id": "AVITO-RECON-TEST",
        "received_exact_id_count": 1,
        "explicitly_excluded_observation_count": 0,
        "no_downstream_mutation": True,
        "records": [
            {
                "record_id": record_id,
                "source_id": "corp-avito",
                "vacancy_id": "20551",
                "exact_url": exact_url,
                "visible_title": "Старший менеджер проектов",
                "source_category": "Разработка",
                "identity_state": "STABLE",
                "qualification_state": "UNASSESSED",
            }
        ],
    }


def _seed_receipt(packet: dict) -> dict:
    value = {
        "schema_version": 1,
        "state": "PASS_NON_MUTATING_HANDOFF_BASELINE_SEED",
        "candidate_status": "UNVALIDATED_SHADOW_PENDING",
        "candidate_validation_id": "cv-avito-public-career-catalog-20260918-v3",
        "candidate_validation_basis_digest": gate._V3_BASIS_DIGEST,
        "candidate_start_digest": "a" * 64,
        "handoff_contract_fingerprint": gate._CANDIDATE_HANDOFF_FINGERPRINT,
        "identity_basis": "PROVEN_CANONICAL_EXACT_URL",
        "pilot_run_id": "AVITO-TEST",
        "reconciliation_id": "AVITO-RECON-TEST",
        "candidate_packet_sha256": "b" * 64,
        "reconciliation_receipt_sha256": "c" * 64,
        "handoff_packet_digest": jcs_sha256(packet),
        "handoff_manifest_digest": gate._V3_HANDOFF_MANIFEST_DIGEST,
        "candidate_baseline_digest": gate._V3_BASELINE_DIGEST,
        "received_exact_id_count": 1,
        "manifest_count": 1,
        "stable_identity_count": 1,
        "explicitly_excluded_observation_count": 0,
        "shadow_successful_window_count": 0,
        "required_shadow_window_count": 2,
        "no_downstream_mutation": True,
        "target_authority_generation": 0,
        "coverage_authority": False,
        "external_write_count": 0,
        "created_at": "2026-09-18T10:00:00Z",
    }
    value["payload_digest"] = jcs_sha256(value)
    return value


def test_v3_seed_binding_accepts_exact_self_digested_seed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gate, "_V3_OBSERVATION_COUNT", 1)
    packet = _packet()
    gate.validate_v3_seed_binding(packet, _seed_receipt(packet), _contract())


def test_v3_seed_binding_rejects_seed_receipt_drift(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gate, "_V3_OBSERVATION_COUNT", 1)
    packet = _packet()
    receipt = _seed_receipt(packet)
    receipt["candidate_baseline_digest"] = "f" * 64
    receipt["payload_digest"] = jcs_sha256(
        {key: value for key, value in receipt.items() if key != "payload_digest"}
    )
    with pytest.raises(AvitoProductionHandoffError, match="baseline_digest drifted"):
        gate.validate_v3_seed_binding(packet, receipt, _contract())
