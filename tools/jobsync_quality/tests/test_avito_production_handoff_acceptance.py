from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest

from jobsync_quality.avito_production_handoff_acceptance import (
    AvitoProductionHandoffError,
    build_mutation_key,
    derive_contract_fingerprint,
    evaluate_consumer_replay,
    evaluate_delivery_order,
    mock_apply_mutation,
    mock_readback,
    validate_candidate_handoff_packet,
    validate_contract,
)

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
_REPO_ROOT = Path(__file__).resolve().parents[3]


def _contract() -> dict:
    value = json.loads(
        (_FIXTURES / "avito_production_handoff_contract_v1.json").read_text(
            encoding="utf-8"
        )
    )
    assert isinstance(value, dict)
    return value


def _sample_packet() -> dict:
    exact_url = "https://career.avito.com/vacancies/razrabotka/20551/"
    record_id = "corp-avito:url:" + hashlib.sha256(
        exact_url.encode("utf-8")
    ).hexdigest()
    return {
        "schema_version": 1,
        "contract_id": "avito-candidate-handoff-v1",
        "identity_basis": "PROVEN_CANONICAL_EXACT_URL",
        "candidate_validation_id": "cv-avito-public-career-catalog-20260918-v3",
        "candidate_validation_basis_digest": "d" * 64,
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


def test_current_production_handoff_contract_is_live_and_fingerprinted() -> None:
    contract = _contract()
    fingerprint = validate_contract(_REPO_ROOT, contract)
    assert fingerprint == contract["expected_contract_fingerprint"]
    assert derive_contract_fingerprint(contract) == fingerprint


def test_candidate_handoff_projection_is_accepted_without_pruning() -> None:
    count, digest = validate_candidate_handoff_packet(_sample_packet(), _contract())
    assert count == 1
    assert len(digest) == 64


def test_candidate_handoff_rejects_extra_secret_or_raw_field() -> None:
    packet = _sample_packet()
    packet["records"][0]["raw_html"] = "<html>secret</html>"
    with pytest.raises(AvitoProductionHandoffError, match="not minimized"):
        validate_candidate_handoff_packet(packet, _contract())


def test_downstream_mutation_key_is_exact_and_generation_scoped() -> None:
    key = build_mutation_key(1, "delivery-1", "a" * 64)
    assert key == (
        "corp-avito|avito-public-career-catalog|1|delivery-1|" + "a" * 64
    )


def test_mock_sink_replay_and_unknown_outcome_readback_are_idempotent(
    tmp_path: Path,
) -> None:
    sink = tmp_path / "mock_sink.json"
    key = build_mutation_key(1, "delivery-1", "a" * 64)
    assert mock_apply_mutation(sink, key, "a" * 64) == "APPLIED"
    assert mock_readback(sink, key, "a" * 64) is True
    assert mock_apply_mutation(sink, key, "a" * 64) == "REPLAY_NOOP"
    assert mock_readback(sink, key, "a" * 64) is True


def test_mock_sink_same_key_different_payload_holds_without_overwrite(
    tmp_path: Path,
) -> None:
    sink = tmp_path / "mock_sink.json"
    key = build_mutation_key(1, "delivery-1", "a" * 64)
    assert mock_apply_mutation(sink, key, "a" * 64) == "APPLIED"
    assert mock_apply_mutation(sink, key, "b" * 64) == "HOLD_CONFLICT"
    assert mock_readback(sink, key, "a" * 64) is True
    assert mock_readback(sink, key, "b" * 64) is False


def test_consumer_ordering_and_replay_do_not_skip_or_repeat_mutation() -> None:
    assert evaluate_delivery_order(0, 1) == "ACCEPT_NEXT"
    assert evaluate_delivery_order(0, 2) == "HOLD_GAP"
    assert evaluate_delivery_order(1, 1) == "HOLD_STALE"

    state, watermark, repeated = evaluate_consumer_replay(1, "consume-1", True)
    assert state == "REPLAY_NOOP"
    assert watermark == 1
    assert repeated is False

    state, watermark, repeated = evaluate_consumer_replay(1, None, True)
    assert state == "HOLD"
    assert watermark == 1
    assert repeated is False


def test_acceptance_contract_cannot_pregrant_authority_or_external_writes() -> None:
    contract = copy.deepcopy(_contract())
    contract["authority"]["coverage_authority"] = True
    with pytest.raises(AvitoProductionHandoffError, match="cannot grant authority"):
        validate_contract(_REPO_ROOT, contract)

    contract = copy.deepcopy(_contract())
    contract["writes"]["external_sink"] = True
    with pytest.raises(AvitoProductionHandoffError, match="external write enabled"):
        validate_contract(_REPO_ROOT, contract)
