from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from jobsync_quality.br_candidate import (
    CandidateValidationError,
    assert_candidate_event_idempotent,
    assert_candidate_start_idempotent,
    build_candidate_event,
    build_candidate_start,
    canonical_jcs_bytes,
    derive_candidate_basis_digest,
    derive_candidate_target_digest,
    derive_execution_plan_digest,
    jcs_sha256,
    replay_candidate_status,
    validate_candidate_basis,
    validate_candidate_event,
    validate_candidate_start,
    validate_jcs_vectors,
)

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def _load(name: str) -> dict:
    data = json.loads((_FIXTURES / name).read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _basis() -> dict:
    return _load("avito_br_candidate_basis.json")


def _start() -> dict:
    return build_candidate_start(_basis(), "2026-09-18T09:00:00Z")


def test_jcs_vectors_match_expected_bytes_and_sha256() -> None:
    vectors = _load("jcs_sha256_vectors.json")
    validate_jcs_vectors(vectors)
    first = vectors["vectors"][0]
    assert canonical_jcs_bytes(first["value"]) == first["canonical_utf8"].encode("utf-8")
    assert jcs_sha256(first["value"]) == first["sha256"]


def test_jcs_subset_rejects_float_and_unsafe_integer() -> None:
    with pytest.raises(CandidateValidationError, match="floats are forbidden"):
        canonical_jcs_bytes({"value": 1.5})
    with pytest.raises(CandidateValidationError, match="safe range"):
        canonical_jcs_bytes({"value": 9_007_199_254_740_992})


def test_pinned_avito_basis_digests_are_stable() -> None:
    basis = _basis()
    validate_candidate_basis(basis)
    assert derive_candidate_basis_digest(basis) == basis["expected_candidate_basis_digest"]
    assert derive_candidate_target_digest(basis) == basis["expected_candidate_target_digest"]
    assert derive_execution_plan_digest(basis) == basis["expected_execution_plan_digest"]


def test_material_target_mutation_changes_basis_and_target_digest() -> None:
    basis = _basis()
    original_basis_digest = derive_candidate_basis_digest(basis)
    original_target_digest = derive_candidate_target_digest(basis)
    mutated = copy.deepcopy(basis)
    mutated["candidate_target"]["geography_and_work_format_scope"] = "MUTATED"
    assert derive_candidate_basis_digest(mutated) != original_basis_digest
    assert derive_candidate_target_digest(mutated) != original_target_digest
    with pytest.raises(CandidateValidationError, match="candidate basis digest drifted"):
        validate_candidate_basis(mutated)


def test_candidate_start_is_immutable_and_idempotent() -> None:
    basis = _basis()
    start = build_candidate_start(basis, "2026-09-18T09:00:00Z")
    validate_candidate_start(start, basis)
    assert start["target_authority_generation"] == 0
    assert start["coverage_authority"] is False
    assert start["external_write_count"] == 0
    assert replay_candidate_status(start, []) == "UNVALIDATED"
    assert_candidate_start_idempotent(start, copy.deepcopy(start))


def test_same_candidate_start_id_with_changed_payload_is_integrity_failure() -> None:
    start = _start()
    mutated = copy.deepcopy(start)
    mutated["created_at"] = "2026-09-18T09:00:01Z"
    mutated["start_payload_digest"] = jcs_sha256(
        {key: value for key, value in mutated.items() if key != "start_payload_digest"}
    )
    with pytest.raises(CandidateValidationError, match="different start digest"):
        assert_candidate_start_idempotent(start, mutated)


def test_candidate_start_self_digest_tampering_fails_before_event_append() -> None:
    start = _start()
    start["source_id"] = "tampered-source"
    with pytest.raises(CandidateValidationError, match="start payload digest mismatch"):
        build_candidate_event(
            start,
            None,
            "VALIDATION_FAIL",
            "2026-09-18T09:05:00Z",
            "MUST_FAIL_BEFORE_APPEND",
        )


def test_validation_pass_requires_complete_candidate_evidence() -> None:
    start = _start()
    with pytest.raises(CandidateValidationError, match="VALIDATION_PASS requires"):
        build_candidate_event(
            start,
            None,
            "VALIDATION_PASS",
            "2026-09-18T09:05:00Z",
            "INCOMPLETE_EVIDENCE",
        )


def test_candidate_event_chain_can_pass_without_granting_authority() -> None:
    start = _start()
    first = build_candidate_event(
        start,
        None,
        "VALIDATION_FAIL",
        "2026-09-18T09:05:00Z",
        "HANDOFF_NOT_YET_VALIDATED",
    )
    second = build_candidate_event(
        start,
        first,
        "VALIDATION_PASS",
        "2026-09-18T10:00:00Z",
        "CURRENT_BASIS_EVIDENCE_COMPLETE",
        candidate_baseline_ref_or_NONE="local://candidate-baseline/avito/v1",
        candidate_baseline_digest_or_NONE="a" * 64,
        candidate_revalidation_ref_or_NONE="local://revalidation/avito/v1",
        candidate_shadow_evidence_refs=["local://shadow/avito/window-1"],
        candidate_handoff_validation_ref_or_NONE="local://handoff/avito/v1",
        value_evidence_ref_or_NONE=(
            "research/process/"
            "JOBSYNC_AVITO_RECONCILIATION_AND_PILOT_VERDICT_2026-09-18.md"
        ),
        coverage_reconciliation_ref_or_NONE="local://reconciliation/avito/v1",
    )
    assert replay_candidate_status(start, [first, second]) == (
        "CANDIDATE_VALIDATED_NO_AUTHORITY"
    )
    assert second["coverage_authority"] is False
    assert second["target_authority_generation"] == 0
    assert second["external_write_count"] == 0
    assert_candidate_event_idempotent(second, copy.deepcopy(second))


def test_candidate_event_parent_digest_tampering_fails_closed() -> None:
    start = _start()
    first = build_candidate_event(
        start,
        None,
        "VALIDATION_FAIL",
        "2026-09-18T09:05:00Z",
        "INITIAL_FAIL",
    )
    second = build_candidate_event(
        start,
        first,
        "VALIDATION_FAIL",
        "2026-09-18T09:06:00Z",
        "SECOND_FAIL",
    )
    tampered = copy.deepcopy(second)
    tampered["expected_previous_candidate_event_digest_or_NONE"] = "b" * 64
    tampered["payload_digest"] = jcs_sha256(
        {key: value for key, value in tampered.items() if key != "payload_digest"}
    )
    with pytest.raises(CandidateValidationError, match="previous digest mismatch"):
        validate_candidate_event(start, tampered, first)


def test_same_candidate_event_id_with_changed_payload_is_integrity_failure() -> None:
    start = _start()
    event = build_candidate_event(
        start,
        None,
        "VALIDATION_FAIL",
        "2026-09-18T09:05:00Z",
        "INITIAL_FAIL",
    )
    mutated = copy.deepcopy(event)
    mutated["reason_code"] = "MUTATED"
    mutated["payload_digest"] = jcs_sha256(
        {key: value for key, value in mutated.items() if key != "payload_digest"}
    )
    with pytest.raises(CandidateValidationError, match="different digest"):
        assert_candidate_event_idempotent(event, mutated)


def test_stale_base_terminates_candidate_epoch() -> None:
    start = _start()
    stale = build_candidate_event(
        start,
        None,
        "STALE_BASE",
        "2026-09-18T09:05:00Z",
        "BASE_GENERATION_CHANGED",
    )
    assert replay_candidate_status(start, [stale]) == "STALE_BASE"
    with pytest.raises(CandidateValidationError, match="terminal"):
        build_candidate_event(
            start,
            stale,
            "VALIDATION_PASS",
            "2026-09-18T10:00:00Z",
            "MUST_NOT_APPEND",
            candidate_baseline_ref_or_NONE="local://baseline",
            candidate_baseline_digest_or_NONE="a" * 64,
            candidate_revalidation_ref_or_NONE="local://revalidation",
            candidate_shadow_evidence_refs=["local://shadow"],
            candidate_handoff_validation_ref_or_NONE="local://handoff",
            value_evidence_ref_or_NONE="local://value",
            coverage_reconciliation_ref_or_NONE="local://coverage",
        )


def test_candidate_basis_cannot_enable_writes_or_coverage_authority() -> None:
    basis = _basis()
    basis["writes"]["source_sweep_log"] = True
    with pytest.raises(CandidateValidationError, match="write flags"):
        validate_candidate_basis(basis)

    basis = _basis()
    basis["authority"]["coverage_authority"] = True
    with pytest.raises(CandidateValidationError, match="cannot grant coverage authority"):
        validate_candidate_basis(basis)
