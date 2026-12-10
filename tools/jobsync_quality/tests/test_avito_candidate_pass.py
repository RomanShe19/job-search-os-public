from __future__ import annotations

import copy
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from jobsync_quality.avito_candidate_pass import (
    AvitoCandidatePassError,
    validate_coverage_reconciliation,
    validate_empty_blocker_namespace,
    validate_revalidation,
    validate_shadow_pair,
    validate_validation_anchor,
)
from jobsync_quality.br_candidate import jcs_sha256
from jobsync_quality.br_handoff import CandidateHandoffError

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
_REPO_ROOT = Path(__file__).resolve().parents[3]


def _load(name: str) -> dict:
    value = json.loads((_FIXTURES / name).read_text(encoding="utf-8"))
    assert isinstance(value, dict)
    return value


def _anchor() -> dict:
    return _load("avito_v3_validation_pass_anchor.json")


def _contract() -> dict:
    return _load("avito_candidate_handoff_contract.json")


def _window(
    *,
    window_id: str,
    started_at: str,
    count: int,
    status: str,
    separation_seconds: int | None,
) -> dict:
    anchor = _anchor()
    return {
        "schema_version": 1,
        "state": "SHADOW_WINDOW_PASS",
        "counted": True,
        "shadow_policy_id": "avito-candidate-shadow-policy-v1",
        "shadow_window_id": window_id,
        "candidate_status": status,
        "candidate_validation_id": "cv-avito-public-career-catalog-20260918-v3",
        "candidate_validation_basis_digest": anchor["candidate_validation_basis_digest"],
        "window_started_at": started_at,
        "window_ended_at": started_at,
        "minimum_start_separation_minutes": 30,
        "separation_from_previous_counted_window_seconds": separation_seconds,
        "successful_shadow_window_count": count,
        "required_shadow_window_count": 2,
        "pilot_run_id": "AVITO-SHADOW-TEST",
        "root_total": 135,
        "category_count": 19,
        "exact_identity_count": 135,
        "candidate_packet_sha256": "a" * 64,
        "reconciliation_id": "AVITO-RECON-TEST",
        "reconciliation_receipt_sha256": "b" * 64,
        "handoff_manifest_digest": anchor["handoff_manifest_digest"],
        "candidate_baseline_digest": anchor["candidate_baseline_digest"],
        "added_identity_count": 0,
        "missing_identity_count": 0,
        "material_changed_identity_count": 0,
        "baseline_rebase_required": False,
        "latest_revalidation_ref": "shadow_evidence/test/candidate_revalidation_receipt.json",
        "latest_revalidation_digest": anchor["latest_revalidation_digest"],
        "latest_revalidation_expires_at": "2026-09-19T11:45:08Z",
        "no_downstream_mutation": True,
        "target_authority_generation": 0,
        "coverage_authority": False,
        "external_write_count": 0,
    }


def _shadow_pair() -> tuple[dict, dict]:
    anchor = _anchor()
    first = _window(
        window_id=anchor["shadow_window_1_id"],
        started_at="2026-09-18T10:00:00Z",
        count=1,
        status="UNVALIDATED_SHADOW_PENDING",
        separation_seconds=None,
    )
    second = _window(
        window_id=anchor["shadow_window_2_id"],
        started_at="2026-09-18T10:30:00Z",
        count=2,
        status="SHADOW_COMPLETE_REVALIDATION_FRESH",
        separation_seconds=1800,
    )
    return first, second


def _revalidation() -> dict:
    anchor = _anchor()
    value = {
        "schema_version": 1,
        "state": "REVALIDATION_PASS",
        "policy_id": "avito-candidate-revalidation-policy-v1",
        "candidate_validation_id": "cv-avito-public-career-catalog-20260918-v3",
        "candidate_validation_basis_digest": anchor["candidate_validation_basis_digest"],
        "reconciliation_id": anchor["latest_coverage_reconciliation_id"],
        "reconciliation_receipt_sha256": anchor[
            "latest_coverage_reconciliation_receipt_sha256"
        ],
        "revalidated_at": "2026-09-18T11:45:08Z",
        "expires_at": "2026-09-19T11:45:08Z",
        "successful_source_local_sweeps_after_anchor": 0,
        "max_successful_sweeps_after_anchor": 1,
        "missing_count": 0,
        "extra_count": 0,
        "external_write_count": 0,
    }
    value["payload_digest"] = jcs_sha256(value)
    return value


def test_historical_validation_pass_fails_closed_after_source_registry_drift() -> None:
    with pytest.raises(
        CandidateHandoffError,
        match=r"repo binding drifted for research/SOURCE_REGISTRY\.md",
    ):
        validate_validation_anchor(
            _REPO_ROOT,
            _load("avito_br_candidate_basis_v3.json"),
            _contract(),
            _anchor(),
        )


def test_two_counted_shadow_windows_satisfy_exact_policy() -> None:
    first, second = _shadow_pair()
    validate_shadow_pair(first, second, _anchor())


def test_shadow_pair_rejects_short_start_separation() -> None:
    first, second = _shadow_pair()
    second["window_started_at"] = "2026-09-18T10:29:59Z"
    second["separation_from_previous_counted_window_seconds"] = 1799
    with pytest.raises(AvitoCandidatePassError, match="separation"):
        validate_shadow_pair(first, second, _anchor())


def test_shadow_pair_rejects_baseline_rebase_or_material_change() -> None:
    first, second = _shadow_pair()
    second["material_changed_identity_count"] = 1
    second["baseline_rebase_required"] = True
    with pytest.raises(AvitoCandidatePassError, match="material changes"):
        validate_shadow_pair(first, second, _anchor())


def test_latest_revalidation_must_be_fresh_exact_and_zero_write() -> None:
    _first, second = _shadow_pair()
    value = _revalidation()
    anchor = _anchor()
    anchor["latest_revalidation_digest"] = value["payload_digest"]
    second["latest_revalidation_digest"] = value["payload_digest"]
    validate_revalidation(
        value,
        second,
        anchor,
        _contract(),
        datetime(2026, 9, 18, 12, 0, tzinfo=UTC),
    )

    expired = copy.deepcopy(value)
    with pytest.raises(AvitoCandidatePassError, match="expired"):
        validate_revalidation(
            expired,
            second,
            anchor,
            _contract(),
            datetime(2026, 9, 19, 11, 45, 8, tzinfo=UTC),
        )


def test_revalidation_rejects_sweep_limit_breach() -> None:
    _first, second = _shadow_pair()
    value = _revalidation()
    value["successful_source_local_sweeps_after_anchor"] = 2
    value["payload_digest"] = jcs_sha256(
        {key: item for key, item in value.items() if key != "payload_digest"}
    )
    anchor = _anchor()
    anchor["latest_revalidation_digest"] = value["payload_digest"]
    second["latest_revalidation_digest"] = value["payload_digest"]
    with pytest.raises(AvitoCandidatePassError, match="sweep limit exceeded"):
        validate_revalidation(
            value,
            second,
            anchor,
            _contract(),
            datetime(2026, 9, 18, 12, 0, tzinfo=UTC),
        )


def test_coverage_reconciliation_must_match_latest_counted_window() -> None:
    _first, second = _shadow_pair()
    anchor = _anchor()
    second["pilot_run_id"] = anchor["latest_pilot_run_id"]
    second["reconciliation_id"] = anchor["latest_coverage_reconciliation_id"]
    reconciliation = {
        "state": "RECONCILED_EXACT",
        "pilot_run_id": anchor["latest_pilot_run_id"],
        "reconciliation_id": anchor["latest_coverage_reconciliation_id"],
        "candidate_packet_sha256": second["candidate_packet_sha256"],
        "exact_url_count": 135,
        "exact_id_count": 135,
        "missing_count": 0,
        "extra_count": 0,
        "external_write_count": 0,
    }
    validate_coverage_reconciliation(reconciliation, second, anchor)
    reconciliation["missing_count"] = 1
    with pytest.raises(AvitoCandidatePassError, match="missing_count"):
        validate_coverage_reconciliation(reconciliation, second, anchor)


def test_empty_blocker_genesis_is_verifiable_and_nonempty_namespace_holds(
    tmp_path: Path,
) -> None:
    proof = validate_empty_blocker_namespace(tmp_path, "source_global/corp-avito/events")
    assert proof["head_event_id_or_NONE"] is None
    assert proof["head_sequence"] == 0
    assert proof["active_blocker_count"] == 0

    namespace = tmp_path / "source_global/corp-avito/events"
    namespace.mkdir(parents=True)
    (namespace / "event-0001.json").write_text("{}", encoding="utf-8")
    with pytest.raises(AvitoCandidatePassError, match="requires blocker replay"):
        validate_empty_blocker_namespace(tmp_path, "source_global/corp-avito/events")
