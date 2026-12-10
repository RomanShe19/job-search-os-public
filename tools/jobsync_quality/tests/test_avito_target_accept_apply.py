from __future__ import annotations

import copy
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from jobsync_quality.avito_target_accept_apply import (
    AvitoTargetAcceptApplyError,
    build_applied_event,
    commit_event,
    validate_applied_event,
    validate_apply_anchor,
)
from jobsync_quality.br_candidate import jcs_sha256

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
_REPO_ROOT = Path(__file__).resolve().parents[3]


def _anchor() -> dict:
    value = json.loads(
        (_FIXTURES / "avito_v3_genesis_target_accept_apply_anchor_v1.json").read_text(
            encoding="utf-8"
        )
    )
    assert isinstance(value, dict)
    return value


def _proposal() -> dict:
    return {
        "schema_version": 1,
        "event_type": "TARGET_ACCEPT",
        "status": "PROPOSED_NOT_APPLIED",
        "target_accept_semantic_key": _anchor()["target_accept_semantic_key"],
        "source_id": "corp-avito",
        "coverage_target_lineage_id": "avito-public-career-catalog",
        "accepted_target_ref": (
            "research/process/JOBSYNC_AVITO_GATE_BR_ENTRY_BASIS_2026-09-18.md"
            "#3-candidate-business-target"
        ),
        "accepted_target_digest": (
            "eb14714831fda9c8e2323913e5d61750bdb68f216a086220e3aef1de5016d805"
        ),
        "target_authority_generation": 1,
        "candidate_validation_ref": "candidate-event.json",
        "latest_validation_pass_ref": "candidate-event.json",
        "cutover_terminal_ref_or_GENESIS": "GENESIS",
        "lineage_mutation_fence_epoch_at_accept": 0,
        "initial_baseline_ref": "candidate-baseline.json",
        "initial_baseline_manifest_digest": (
            "c4fa29808f5815273b833ed6e04f194ad2d8c5243743a4dbdce1df8a2501477d"
        ),
        "initial_baseline_source": "CANDIDATE_BOOTSTRAP",
        "execution_plan_ref": "execution-plan",
        "execution_plan_digest": (
            "2c03f57025a2294aaad9c14f7abfcbca3e742d8c315bda9feec8af057c6e0425"
        ),
        "handoff_consumer_acceptance_ref": _anchor()[
            "production_handoff_acceptance_owner_ref"
        ],
        "seed_candidate_revalidation_ref_or_NONE": "revalidation.json",
        "seed_shadow_evidence_refs": ["shadow-1", "shadow-2"],
        "seed_validation_expires_at_or_NONE": "2026-09-19T11:45:08.191549Z",
        "seed_max_successful_sweeps_or_NONE": 1,
        "value_evidence_ref": "value-evidence",
        "coverage_reconciliation_ref": "coverage-reconciliation",
        "consumer_watermark_genesis": 0,
        "source_global_head_event_id_or_NONE": None,
        "target_transition_head_event_id_or_NONE": None,
        "accepted_at_or_NONE": None,
        "coverage_authority": False,
        "external_write_count": 0,
        "payload_digest": _anchor()["expected_proposed_target_accept_digest"],
    }


def _readiness_receipt() -> dict:
    return {
        "payload_digest": _anchor()["expected_readiness_receipt_payload_digest"],
    }


def _event() -> dict:
    return build_applied_event(
        _anchor(),
        _readiness_receipt(),
        _proposal(),
        datetime(2026, 9, 18, 13, 30, tzinfo=UTC),
    )


def test_historical_apply_anchor_fails_closed_after_source_registry_drift() -> None:
    anchor = _anchor()
    from jobsync_quality.contracts import _committed_git_blob_sha1

    # Isolate historical source-registry drift from other owner revisions.
    for binding in anchor["repo_bindings"]:
        if binding["ref"] != "research/SOURCE_REGISTRY.md":
            binding["blob_sha"] = _committed_git_blob_sha1(_REPO_ROOT, binding["ref"])
    with pytest.raises(
        AvitoTargetAcceptApplyError,
        match=r"repo binding drifted for research/SOURCE_REGISTRY\.md",
    ):
        validate_apply_anchor(_REPO_ROOT, anchor)


def test_applied_event_grants_target_and_baseline_not_downstream_mutation() -> None:
    event = _event()
    assert event["status"] == "APPLIED"
    assert event["target_authority_generation"] == 1
    assert event["initial_baseline_authority"] is True
    assert event["coverage_authority"] is True
    assert event["effective_trust_status_at_accept"] == "TRUSTED_FOR_COVERAGE"
    assert event["lineage_mutation_fence_epoch_at_accept"] == 0
    assert event["consumer_watermark_genesis"] == 0
    assert event["production_mutation_authority"] is False
    assert event["automated_source_sweep_log_authority"] is False
    assert event["production_delivery_mutation_count"] == 0
    assert event["consumer_mutation_count"] == 0
    assert event["source_sweep_log_mutation_count"] == 0
    assert event["external_write_count"] == 0
    validate_applied_event(_anchor(), _proposal(), event)


def test_target_accept_commit_is_exactly_once(tmp_path: Path) -> None:
    event = _event()
    event_dir = tmp_path / "target_transitions" / "events"
    assert commit_event(event_dir, event) == "APPLIED"
    assert commit_event(event_dir, event) == "REPLAY_NOOP"


def test_same_target_accept_id_with_different_payload_holds(tmp_path: Path) -> None:
    event = _event()
    event_dir = tmp_path / "target_transitions" / "events"
    assert commit_event(event_dir, event) == "APPLIED"

    conflict = copy.deepcopy(event)
    conflict["accepted_target_digest"] = "0" * 64
    conflict["payload_digest"] = jcs_sha256(
        {key: value for key, value in conflict.items() if key != "payload_digest"}
    )
    with pytest.raises(
        AvitoTargetAcceptApplyError,
        match="conflicting payload",
    ):
        commit_event(event_dir, conflict)


def test_non_genesis_transition_entry_holds(tmp_path: Path) -> None:
    event_dir = tmp_path / "target_transitions" / "events"
    event_dir.mkdir(parents=True)
    (event_dir / "unexpected.json").write_text("{}\n", encoding="utf-8")

    with pytest.raises(
        AvitoTargetAcceptApplyError,
        match="not genesis-empty",
    ):
        commit_event(event_dir, _event())
