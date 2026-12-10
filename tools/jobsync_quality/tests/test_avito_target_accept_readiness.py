from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from jobsync_quality.avito_target_accept_readiness import (
    AvitoTargetAcceptReadinessError,
    build_proposed_target_accept,
    build_target_accept_semantic_key,
    validate_readiness_anchor,
)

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


def _readiness_anchor() -> dict:
    return _load("avito_v3_genesis_target_accept_readiness_anchor.json")


def _event() -> dict:
    anchor = _readiness_anchor()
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
    anchor = _readiness_anchor()
    return {
        "latest_revalidation_expires_at": anchor["latest_revalidation_expires_at"],
    }


def test_current_genesis_readiness_anchor_repo_bindings_are_live() -> None:
    validate_readiness_anchor(
        _REPO_ROOT,
        _basis(),
        _pass_anchor(),
        _readiness_anchor(),
    )


def test_target_accept_semantic_key_is_deterministic_and_generation_scoped() -> None:
    anchor = _readiness_anchor()
    assert build_target_accept_semantic_key(anchor) == (
        "corp-avito|avito-public-career-catalog|"
        "cv-avito-public-career-catalog-20260918-v3|GENESIS|1"
    )


def test_proposed_genesis_target_accept_never_grants_authority_before_apply() -> None:
    proposal = build_proposed_target_accept(
        _basis(),
        _readiness_anchor(),
        _event(),
        _pass_result(),
        _EVENT_REF,
    )
    assert proposal["event_type"] == "TARGET_ACCEPT"
    assert proposal["status"] == "PROPOSED_NOT_APPLIED"
    assert proposal["target_authority_generation"] == 1
    assert proposal["candidate_validation_ref"] == _EVENT_REF
    assert proposal["latest_validation_pass_ref"] == _EVENT_REF
    assert proposal["cutover_terminal_ref_or_GENESIS"] == "GENESIS"
    assert proposal["lineage_mutation_fence_epoch_at_accept"] == 0
    assert proposal["initial_baseline_source"] == "CANDIDATE_BOOTSTRAP"
    assert proposal["consumer_watermark_genesis"] == 0
    assert proposal["coverage_authority"] is False
    assert proposal["external_write_count"] == 0
    assert proposal["accepted_at_or_NONE"] is None


def test_material_base_generation_change_invalidates_immutable_basis() -> None:
    basis = copy.deepcopy(_basis())
    basis["base_target_authority_generation"] = 1
    with pytest.raises(AvitoTargetAcceptReadinessError, match="basis digest mismatch"):
        validate_readiness_anchor(
            _REPO_ROOT,
            basis,
            _pass_anchor(),
            _readiness_anchor(),
        )


def test_material_current_target_change_invalidates_immutable_basis() -> None:
    basis = copy.deepcopy(_basis())
    basis["base_current_target_ref_or_NONE"] = "target://already-accepted"
    with pytest.raises(AvitoTargetAcceptReadinessError, match="basis digest mismatch"):
        validate_readiness_anchor(
            _REPO_ROOT,
            basis,
            _pass_anchor(),
            _readiness_anchor(),
        )


def test_readiness_anchor_rejects_non_genesis_intended_generation() -> None:
    anchor = copy.deepcopy(_readiness_anchor())
    anchor["intended_target_authority_generation"] = 2
    with pytest.raises(AvitoTargetAcceptReadinessError, match="intended generation must be 1"):
        validate_readiness_anchor(
            _REPO_ROOT,
            _basis(),
            _pass_anchor(),
            anchor,
        )


def test_proposed_target_accept_requires_exact_two_shadow_seed_refs() -> None:
    event = _event()
    event["candidate_shadow_evidence_refs"] = event["candidate_shadow_evidence_refs"][:1]
    with pytest.raises(AvitoTargetAcceptReadinessError, match="two shadow refs"):
        build_proposed_target_accept(
            _basis(),
            _readiness_anchor(),
            event,
            _pass_result(),
            _EVENT_REF,
        )
