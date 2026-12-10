from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from jobsync_quality.br_candidate import (
    derive_candidate_basis_digest,
    validate_candidate_basis,
)
from jobsync_quality.br_handoff import (
    CandidateHandoffError,
    build_bundle,
    build_candidate_baseline,
    build_handoff_manifest,
    build_handoff_packet,
    materialize_bundle,
    validate_basis_for_handoff,
    validate_candidate_packet,
    validate_contract,
    validate_reconciliation,
)

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
_REPO_ROOT = Path(__file__).resolve().parents[3]


def _load(name: str) -> dict:
    value = json.loads((_FIXTURES / name).read_text(encoding="utf-8"))
    assert isinstance(value, dict)
    return value


def _basis() -> dict:
    return _load("avito_br_candidate_basis_v2.json")


def _contract() -> dict:
    return _load("avito_candidate_handoff_contract.json")


def _binding() -> dict:
    return {
        "schema_version": 1,
        "pilot_run_id": "AVITO-TEST-RUN",
        "reconciliation_id": "AVITO-TEST-RECON",
        "candidate_packet_sha256": "a" * 64,
        "reconciliation_receipt_sha256": "b" * 64,
        "expected_root_total": 2,
        "expected_category_count": 2,
        "expected_exact_url_count": 2,
        "expected_exact_id_count": 2,
        "expected_missing_count": 0,
        "expected_extra_count": 0,
        "expected_external_write_count": 0,
    }


def _packet() -> dict:
    return {
        "schema_version": 1,
        "pilot_id": "AVITO-TEST-PILOT",
        "run_id": "AVITO-TEST-RUN",
        "source_name": "Avito",
        "source_url": "https://career.avito.com/vacancies/",
        "preselection_basis": (
            "no semantic prefilter; all exact vacancies retained for downstream "
            "responsibility review"
        ),
        "root_total": 2,
        "category_count": 2,
        "vacancy_count": 2,
        "categories": [
            {
                "name": "Управление продуктом",
                "url": "https://career.avito.com/vacancies/upravlenie-produktom/",
                "expected_count": 1,
                "observed_count": 1,
                "response_sha256": "1" * 64,
            },
            {
                "name": "Клиентский сервис",
                "url": "https://career.avito.com/vacancies/klientskiy-servis/",
                "expected_count": 1,
                "observed_count": 1,
                "response_sha256": "2" * 64,
            },
        ],
        "vacancies": [
            {
                "category": "Управление продуктом",
                "title": "Старший менеджер проектов",
                "url": "https://career.avito.com/vacancies/upravlenie-produktom/20551/",
                "vacancy_id": "20551",
            },
            {
                "category": "Клиентский сервис",
                "title": "Менеджер проектов клиентского сервиса",
                "url": "https://career.avito.com/vacancies/klientskiy-servis/20385/",
                "vacancy_id": "20385",
            },
        ],
    }


def _reconciliation() -> dict:
    return {
        "schema_version": 1,
        "reconciliation_id": "AVITO-TEST-RECON",
        "pilot_run_id": "AVITO-TEST-RUN",
        "state": "RECONCILED_EXACT",
        "candidate_packet_sha256": "a" * 64,
        "root_total": 2,
        "category_count": 2,
        "exact_url_count": 2,
        "exact_id_count": 2,
        "missing_count": 0,
        "extra_count": 0,
        "external_write_count": 0,
        "ended_at": "2026-09-18T09:00:00Z",
    }


def test_historical_v2_basis_preserves_semantics_but_is_not_current() -> None:
    basis = _basis()
    contract = _contract()
    validate_candidate_basis(basis)
    fingerprint = validate_contract(contract)
    assert basis["handoff"]["handoff_fingerprint"] == fingerprint
    assert derive_candidate_basis_digest(basis) == basis["expected_candidate_basis_digest"]
    with pytest.raises(
        CandidateHandoffError,
        match=r"repo binding drifted for research/SOURCE_REGISTRY\.md",
    ):
        validate_basis_for_handoff(_REPO_ROOT, basis, contract)


def test_handoff_preserves_all_exact_identities_without_semantic_pruning() -> None:
    basis = _basis()
    packet = _packet()
    binding = _binding()
    vacancies = validate_candidate_packet(packet, binding)
    handoff = build_handoff_packet(vacancies, basis, binding)
    manifest = build_handoff_manifest(handoff)
    baseline = build_candidate_baseline(handoff, manifest)

    assert handoff["received_exact_id_count"] == 2
    assert handoff["explicitly_excluded_observation_count"] == 0
    assert [record["vacancy_id"] for record in handoff["records"]] == ["20385", "20551"]
    assert all(record["qualification_state"] == "UNASSESSED" for record in handoff["records"])
    assert manifest["manifest_count"] == 2
    assert manifest["provisional_identity_count"] == 0
    assert manifest["unresolved_identity_count"] == 0
    assert baseline["stable_identity_count"] == 2
    assert all(entry["change_state"] == "CHANGE_UNKNOWN" for entry in baseline["entries"])
    assert baseline["coverage_authority"] is False


def test_handoff_projection_digest_changes_when_material_title_changes() -> None:
    basis = _basis()
    binding = _binding()
    packet = _packet()
    first = build_handoff_manifest(
        build_handoff_packet(validate_candidate_packet(packet, binding), basis, binding)
    )
    mutated = copy.deepcopy(packet)
    mutated["vacancies"][0]["title"] = "Изменённый заголовок"
    second = build_handoff_manifest(
        build_handoff_packet(validate_candidate_packet(mutated, binding), basis, binding)
    )
    assert first != second


def test_candidate_packet_rejects_duplicate_identity_and_raw_payload_fields() -> None:
    packet = _packet()
    packet["vacancies"][1]["vacancy_id"] = "20551"
    with pytest.raises(CandidateHandoffError, match="vacancy URL does not match vacancy_id"):
        validate_candidate_packet(packet, _binding())

    packet = _packet()
    packet["raw_html"] = "<html>secret</html>"
    with pytest.raises(CandidateHandoffError, match="forbidden field"):
        validate_candidate_packet(packet, _binding())


def test_candidate_packet_rejects_semantic_prefilter_and_noncanonical_url() -> None:
    packet = _packet()
    packet["preselection_basis"] = "project manager titles only"
    with pytest.raises(CandidateHandoffError, match="semantic prefilter"):
        validate_candidate_packet(packet, _binding())

    packet = _packet()
    packet["vacancies"][0]["url"] += "?tracking=1"
    with pytest.raises(CandidateHandoffError, match="without query"):
        validate_candidate_packet(packet, _binding())


def test_reconciliation_must_remain_exact_and_zero_write() -> None:
    receipt = _reconciliation()
    validate_reconciliation(receipt, _binding())

    receipt = _reconciliation()
    receipt["missing_count"] = 1
    with pytest.raises(CandidateHandoffError, match="missing_count"):
        validate_reconciliation(receipt, _binding())

    receipt = _reconciliation()
    receipt["external_write_count"] = 1
    with pytest.raises(CandidateHandoffError, match="external_write_count"):
        validate_reconciliation(receipt, _binding())


def test_bundle_remains_candidate_only_and_shadow_pending() -> None:
    basis = _basis()
    bundle = build_bundle(
        basis,
        _contract(),
        _binding(),
        _packet(),
        _reconciliation(),
        "2026-09-18T10:00:00Z",
    )
    receipt = bundle["validation_receipt"]
    assert receipt["state"] == "PASS_NON_MUTATING_HANDOFF_BASELINE_SEED"
    assert receipt["candidate_status"] == "UNVALIDATED_SHADOW_PENDING"
    assert receipt["shadow_successful_window_count"] == 0
    assert receipt["required_shadow_window_count"] == 2
    assert receipt["target_authority_generation"] == 0
    assert receipt["coverage_authority"] is False
    assert receipt["no_downstream_mutation"] is True
    assert receipt["external_write_count"] == 0


def test_bundle_materialization_is_replay_idempotent_and_drift_safe(tmp_path: Path) -> None:
    bundle = build_bundle(
        _basis(),
        _contract(),
        _binding(),
        _packet(),
        _reconciliation(),
        "2026-09-18T10:00:00Z",
    )
    materialize_bundle(tmp_path, bundle)
    materialize_bundle(tmp_path, bundle)

    receipt_path = tmp_path / "handoff_validation_receipt.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt["manifest_count"] = 1
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
    with pytest.raises(CandidateHandoffError, match="artifact drifted"):
        materialize_bundle(tmp_path, bundle)


def test_v1_candidate_epoch_cannot_be_reused_for_v2_handoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old_basis = _load("avito_br_candidate_basis.json")
    monkeypatch.setattr(
        "jobsync_quality.br_handoff.validate_candidate_basis_repo_bindings",
        lambda *_args: None,
    )
    with pytest.raises(CandidateHandoffError, match="v2 candidate epoch"):
        validate_basis_for_handoff(_REPO_ROOT, old_basis, _contract())


def test_contract_cannot_enable_candidate_writes_or_weaken_shadow_policy() -> None:
    contract = _contract()
    contract["writes"]["source_sweep_log"] = True
    with pytest.raises(CandidateHandoffError, match="write flags"):
        validate_contract(contract)

    contract = _contract()
    contract["shadow_policy"]["required_successful_windows"] = 1
    with pytest.raises(CandidateHandoffError, match="two windows"):
        validate_contract(contract)
