from __future__ import annotations

import json
from pathlib import Path

import pytest

from hh_retrieval.qualification_state import validate_qualification_root
from hh_retrieval.qualification_work_state import (
    MAX_CANDIDATES_PER_COHORT,
    MAX_WORK_STATE_BYTES,
    QualificationWorkStateError,
    read_work_state,
    validate_work_state,
    write_work_state,
)

SAVED_OPERATION_ID = "op-hh-inc-20260920T120116-7a30193f59"
SAVED_RUN_ID = "hh-inc-20260920T120116-7a30193f59"
SAVED_EPOCH_ID = "epoch-20260920-capacity-test"
SAVED_BATCH_COUNT = 6216
EXPECTED_6216_PENDING_BYTES = 1_642_078


def _state(*, count: int, wide_vacancy_ids: bool = False) -> dict[str, object]:
    candidate_versions = []
    for index in range(count):
        vacancy_id = (
            f"{index + 1}{'9' * 600}"
            if wide_vacancy_ids
            else str(100_000_000 + index)
        )
        candidate_versions.append(
            {
                "vacancy_id": vacancy_id,
                "fingerprint": "sha256:" + f"{index + 1:064x}"[-64:],
                "disposition": "NEW",
                "coverage_state": "PENDING",
                "qualification_id": None,
            }
        )
    cohort = {
        "cohort_id": SAVED_OPERATION_ID,
        "source_operation_id": SAVED_OPERATION_ID,
        "source_retrieval_run_id": SAVED_RUN_ID,
        "source_epoch_id": SAVED_EPOCH_ID,
        "source_candidate_batch_ref": (
            f"operations/{SAVED_OPERATION_ID}/candidate_batch.jsonl"
        ),
        "source_candidate_batch_digest": "sha256:" + "a" * 64,
        "operational_contract_ref": "sha256:" + "b" * 64,
        "lifecycle_state": "ACTIVE",
        "candidate_versions": candidate_versions,
        "qualification_refs": [],
        "profile_digest": None,
        "fact_pack_digest": None,
        "fact_pack_provenance_digest": None,
        "policy_digest": None,
        "adapter_ref": None,
        "model_ref": None,
        "legacy_import": False,
    }
    return {
        "schema_version": 1,
        "active_cohort_id": SAVED_OPERATION_ID,
        "cohorts": [cohort],
        "network_blocker": None,
    }


def _serialized_bytes(payload: dict[str, object]) -> bytes:
    return (
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")


def test_saved_6216_shape_fits_exact_work_state_serialization_budget() -> None:
    validated = validate_work_state(_state(count=SAVED_BATCH_COUNT))
    serialized = _serialized_bytes(validated)

    assert len(serialized) == EXPECTED_6216_PENDING_BYTES
    assert len(serialized) < MAX_WORK_STATE_BYTES
    assert MAX_WORK_STATE_BYTES - len(serialized) == 2_552_226


def test_candidate_count_boundary_accepts_7000_and_rejects_7001() -> None:
    assert MAX_CANDIDATES_PER_COHORT == 7000
    assert len(validate_work_state(_state(count=7000))["cohorts"]) == 1

    with pytest.raises(QualificationWorkStateError, match="candidate_versions size"):
        validate_work_state(_state(count=7001))


def test_work_state_byte_budget_remains_authoritative_below_count_cap(
    tmp_path: Path,
) -> None:
    root = validate_qualification_root(tmp_path / "qualification")
    oversized = _state(count=SAVED_BATCH_COUNT, wide_vacancy_ids=True)
    validated = validate_work_state(oversized)

    assert len(validated["cohorts"][0]["candidate_versions"]) == SAVED_BATCH_COUNT
    assert len(_serialized_bytes(validated)) > MAX_WORK_STATE_BYTES
    with pytest.raises(QualificationWorkStateError, match="exceeds safe size limit"):
        write_work_state(root, oversized)


def test_saved_6216_work_state_roundtrip_is_resume_safe(tmp_path: Path) -> None:
    root = validate_qualification_root(tmp_path / "qualification")
    state = _state(count=SAVED_BATCH_COUNT)

    write_work_state(root, state)
    resumed = read_work_state(root)

    assert resumed == state
    assert resumed["active_cohort_id"] == SAVED_OPERATION_ID
    cohort = resumed["cohorts"][0]
    assert cohort["source_operation_id"] == SAVED_OPERATION_ID
    assert cohort["source_candidate_batch_ref"] == (
        f"operations/{SAVED_OPERATION_ID}/candidate_batch.jsonl"
    )
    assert len(cohort["candidate_versions"]) == SAVED_BATCH_COUNT
