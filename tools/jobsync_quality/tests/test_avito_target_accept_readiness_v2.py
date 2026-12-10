from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from jobsync_quality.avito_target_accept_readiness_v2 import (
    AvitoTargetAcceptReadinessV2Error,
    build_proposed_target_accept_v2,
    validate_production_handoff_receipt,
    validate_readiness_anchor_v2,
)
from jobsync_quality.br_candidate import jcs_sha256

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
_REPO_ROOT = Path(__file__).resolve().parents[3]
_EVENT_REF = (
    "tools/jobsync_quality/.runtime/avito_br/"
    "cv-avito-public-career-catalog-20260918-v3/"
    "candidate_events/cv-avito-public-career-catalog-20260918-v3-event-0001.json"
)


def _load(name: str) -> dict:
    value = json.loads((_FIXTURES / name).read_text(encoding="utf-8"))
    assert isinstance(value, dict)
    return value


def _basis() -> dict:
    return _load("avito_br_candidate_basis_v3.json")


def _pass_anchor() -> dict:
    return _load("avito_v3_validation_pass_anchor.json")


def _anchor() -> dict:
    return _load("avito_v3_genesis_target_accept_readiness_anchor_v2.json")


def _event() -> dict:
    anchor = _anchor()
    return {
        "candidate_event_id": anchor["candidate_event_id"],
        "candidate_baseline_ref_or_NONE": (
            "tools/jobsync_quality/.runtime/avito_br/"
            "cv-avito-public-career-catalog-20260918-v3/"
            "handoff_baseline_seed/candidate_baseline.json"
        ),
        "candidate_revalidation_ref_or_NONE": (
            "tools/jobsync_quality/.runtime/avito_br/"
            "cv-avito-public-career-catalog-20260918-v3/"
            "shadow_evidence/window-2/candidate_revalidation_receipt.json"
        ),
        "candidate_shadow_evidence_refs": [
            "tools/jobsync_quality/.runtime/avito_br/v3/shadow/window-1.json",
            "tools/jobsync_quality/.runtime/avito_br/v3/shadow/window-2.json",
        ],
        "value_evidence_ref_or_NONE": (
            "research/process/"
            "JOBSYNC_AVITO_RECONCILIATION_AND_PILOT_VERDICT_2026-09-18.md"
        ),
        "coverage_reconciliation_ref_or_NONE": (
            "tools/jobsync_quality/.runtime/avito_pilot/reconciliation.json"
        ),
    }


def _pass_result() -> dict:
    return {
        "latest_revalidation_expires_at": _anchor()["latest_revalidation_expires_at"]
    }


def _accepted_production_receipt() -> dict:
    receipt = {
        "schema_version": 1,
        "state": "PASS_PRODUCTION_HANDOFF_ACCEPTANCE_PROOF",
        "handoff_acceptance_status": "PROOF_ACCEPTED_NO_AUTHORITY",
        "contract_id": "avito-production-handoff-v1",
        "contract_fingerprint": (
            "c265a6eaaf656b4ec1062c1aa4ac42a3ac03ee266cc95cbdbcc008e4290e9453"
        ),
        "source_id": "corp-avito",
        "coverage_target_lineage_id": "avito-public-career-catalog",
        "candidate_validation_id": "cv-avito-public-career-catalog-20260918-v3",
        "candidate_validation_basis_digest": (
            "d72b059930a87635283eb7e841f0ff1d9461f911f1017812435b51a53c5c88da"
        ),
        "candidate_handoff_packet_digest": (
            "e1cb8e05bb6473ed68e26e94f6aed764635fe264c8db70cdf513af752b3c7188"
        ),
        "production_delivery_packet_digest": (
            "c2ad40c9f3c649754e8b61f7f92363312b0cc8bd5625ff4f6f710aeddb5f7916"
        ),
        "observation_count": 135,
        "explicitly_excluded_observation_count": 0,
        "minimization_and_secret_scan": "PASS",
        "proof_generation": 1,
        "proof_delivery_sequence": 1,
        "downstream_mutation_key": (
            "corp-avito|avito-public-career-catalog|1|"
            "avito-production-handoff-proof-delivery-v1|"
            "c2ad40c9f3c649754e8b61f7f92363312b0cc8bd5625ff4f6f710aeddb5f7916"
        ),
        "unknown_outcome_recovery": "READBACK_CONFIRMED_SAME_MUTATION_KEY",
        "same_key_same_payload_result": "REPLAY_NOOP",
        "same_key_different_payload_result": "HOLD_CONFLICT",
        "logical_downstream_mutation_count": 1,
        "delivery_exact_next_result": "ACCEPT_NEXT",
        "delivery_gap_result": "HOLD_GAP",
        "delivery_stale_result": "HOLD_STALE",
        "consumer_watermark_before": 0,
        "consumer_watermark_after_consume": 1,
        "consumer_replay_result": "REPLAY_NOOP",
        "consumer_watermark_after_replay": 1,
        "consumer_replay_repeated_downstream_mutation": False,
        "mock_sink_type": "LOCAL_DISPOSABLE_MOCK_ONLY",
        "no_production_authority": True,
        "target_authority_generation": 0,
        "coverage_authority": False,
        "production_mutation_authority": False,
        "external_write_count": 0,
        "accepted_at": "2026-09-18T12:37:45.995324Z",
    }
    receipt["payload_digest"] = jcs_sha256(receipt)
    return receipt


def _synthetic_anchor_for_receipt(receipt: dict) -> dict:
    anchor = copy.deepcopy(_anchor())
    anchor["production_handoff_acceptance_receipt_payload_digest"] = receipt[
        "payload_digest"
    ]
    return anchor


def test_current_v2_anchor_repo_bindings_are_live() -> None:
    validate_readiness_anchor_v2(
        _REPO_ROOT,
        _basis(),
        _pass_anchor(),
        _anchor(),
    )


def test_production_handoff_receipt_contract_is_exactly_validated() -> None:
    receipt = _accepted_production_receipt()
    validate_production_handoff_receipt(
        _synthetic_anchor_for_receipt(receipt),
        receipt,
    )


def test_production_handoff_receipt_cannot_pregrant_authority() -> None:
    receipt = _accepted_production_receipt()
    anchor = _synthetic_anchor_for_receipt(receipt)
    receipt["coverage_authority"] = True
    with pytest.raises(
        AvitoTargetAcceptReadinessV2Error,
        match="coverage_authority drifted",
    ):
        validate_production_handoff_receipt(anchor, receipt)


def test_v2_target_accept_proposal_references_production_handoff_owner() -> None:
    proposal = build_proposed_target_accept_v2(
        _basis(),
        _anchor(),
        _event(),
        _pass_result(),
        _EVENT_REF,
    )
    assert proposal["handoff_consumer_acceptance_ref"] == (
        "research/process/"
        "JOBSYNC_AVITO_V3_PRODUCTION_HANDOFF_ACCEPTANCE_2026-09-18.md"
    )
    assert proposal["handoff_consumer_acceptance_ref"] != _basis()["handoff"][
        "handoff_consumer_acceptance_ref"
    ]
    assert proposal["status"] == "PROPOSED_NOT_APPLIED"
    assert proposal["coverage_authority"] is False
    assert proposal["external_write_count"] == 0
    assert proposal["accepted_at_or_NONE"] is None
