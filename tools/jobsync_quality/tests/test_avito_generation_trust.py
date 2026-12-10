from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from jobsync_quality.avito_generation_trust import (
    AvitoGenerationTrustHold,
    validate_apply_receipt,
    validate_empty_runtime_namespace,
    validate_generation_trust_anchor,
    validate_seed_clock,
)
from jobsync_quality.br_candidate import jcs_sha256

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
_REPO_ROOT = Path(__file__).resolve().parents[3]


def _anchor() -> dict:
    value = json.loads(
        (_FIXTURES / "avito_v3_generation1_trust_anchor_v1.json").read_text(
            encoding="utf-8"
        )
    )
    assert isinstance(value, dict)
    return value


def _event() -> dict:
    anchor = _anchor()
    return {
        "payload_digest": anchor["expected_target_accept_event_digest"],
        "accepted_at": anchor["expected_accepted_at"],
        "seed_validation_expires_at_or_NONE": anchor[
            "expected_seed_revalidation_expires_at"
        ],
        "seed_max_successful_sweeps_or_NONE": anchor[
            "expected_seed_max_successful_sweeps"
        ],
    }


def _apply_receipt() -> dict:
    anchor = _anchor()
    payload = {
        "schema_version": 1,
        "apply_version": 1,
        "state": "PASS_GENESIS_TARGET_ACCEPT_APPLY",
        "target_accept_status": "APPLIED",
        "source_id": "corp-avito",
        "coverage_target_lineage_id": "avito-public-career-catalog",
        "candidate_validation_id": "cv-avito-public-career-catalog-20260918-v3",
        "target_accept_semantic_key": anchor["target_accept_semantic_key"],
        "target_accept_event_id": anchor["target_accept_event_id"],
        "target_accept_event_ref": anchor["target_accept_event_ref"],
        "target_accept_event_digest": anchor["expected_target_accept_event_digest"],
        "proposal_payload_digest": anchor["expected_proposed_target_accept_digest"],
        "readiness_receipt_payload_digest": anchor[
            "expected_readiness_receipt_payload_digest"
        ],
        "target_authority_generation": 1,
        "initial_baseline_authority": True,
        "lineage_mutation_fence_epoch": 0,
        "consumer_watermark": 0,
        "effective_trust_status_at_apply": "TRUSTED_FOR_COVERAGE",
        "coverage_authority": True,
        "production_mutation_authority": False,
        "automated_source_sweep_log_authority": False,
        "production_delivery_mutation_count": 0,
        "consumer_mutation_count": 0,
        "source_sweep_log_mutation_count": 0,
        "external_write_count": 0,
        "accepted_at": anchor["expected_accepted_at"],
        "readback_confirmed": True,
    }
    payload["payload_digest"] = jcs_sha256(payload)
    return payload


def test_current_generation_trust_anchor_repo_bindings_are_live() -> None:
    validate_generation_trust_anchor(_REPO_ROOT, _anchor())


def test_apply_receipt_fixture_matches_accepted_digest() -> None:
    receipt = _apply_receipt()
    assert receipt["payload_digest"] == _anchor()["expected_apply_receipt_payload_digest"]
    validate_apply_receipt(_anchor(), receipt, _event())


def test_nonempty_source_runtime_namespace_holds(tmp_path: Path) -> None:
    namespace = tmp_path / "source_global" / "corp-avito" / "events"
    namespace.mkdir(parents=True)
    (namespace / "unexpected.json").write_text("{}\n", encoding="utf-8")

    with pytest.raises(AvitoGenerationTrustHold) as exc:
        validate_empty_runtime_namespace(
            tmp_path,
            "source_global/corp-avito/events",
            "HOLD_STATE_DIVERGENCE",
            "blocker replay required",
        )
    assert exc.value.status == "HOLD_STATE_DIVERGENCE"


def test_seed_clock_passes_before_expiry() -> None:
    expiry = validate_seed_clock(
        _event(),
        datetime(2026, 9, 18, 14, 0, tzinfo=UTC),
        0,
    )
    assert expiry == datetime(2026, 9, 19, 11, 45, 8, 191549, tzinfo=UTC)


def test_seed_clock_expiry_downgrades_to_stale_revalidation() -> None:
    with pytest.raises(AvitoGenerationTrustHold) as exc:
        validate_seed_clock(
            _event(),
            datetime(2026, 9, 19, 11, 45, 8, 191549, tzinfo=UTC),
            0,
        )
    assert exc.value.status == "STALE_REVALIDATION"


def test_seed_sweep_limit_downgrades_to_stale_revalidation() -> None:
    with pytest.raises(AvitoGenerationTrustHold) as exc:
        validate_seed_clock(
            _event(),
            datetime(2026, 9, 18, 14, 0, tzinfo=UTC),
            2,
        )
    assert exc.value.status == "STALE_REVALIDATION"
