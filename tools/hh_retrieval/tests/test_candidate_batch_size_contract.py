from __future__ import annotations

from pathlib import Path

import pytest

import hh_retrieval.operator_state as operator_state
from hh_retrieval.operator_models import CandidateBatchItem
from hh_retrieval.operator_state import (
    MAX_CANDIDATE_BATCH_BYTES,
    OperatorStateError,
    create_operation,
    operation_dir,
    read_candidate_batch_bytes,
    validate_runtime_root,
    write_candidate_batch,
)
from hh_retrieval.qualification_cohort import load_candidate_batch_by_operation
from hh_retrieval.qualification_inputs import (
    _MAX_CANDIDATE_BATCH_BYTES as QUALIFICATION_MAX_CANDIDATE_BATCH_BYTES,
    load_latest_candidate_batch,
)

from tests.qualification_helpers import (
    CONTRACT_REF,
    establish_operator_batch,
    normalized_candidate,
)

_LEGACY_DOWNSTREAM_LIMIT = 8 * 1024 * 1024


def _item(operation_id: str) -> CandidateBatchItem:
    return CandidateBatchItem(
        operator_batch_schema_version=1,
        operation_id=operation_id,
        retrieval_run_id="run-size-test",
        operational_contract_ref=CONTRACT_REF,
        disposition="NEW",
        current_fingerprint="sha256:" + "b" * 64,
        previous_fingerprint=None,
        candidate=normalized_candidate("101"),
    )


def test_candidate_batch_size_contract_is_aligned() -> None:
    assert MAX_CANDIDATE_BATCH_BYTES == 16 * 1024 * 1024
    assert QUALIFICATION_MAX_CANDIDATE_BATCH_BYTES == MAX_CANDIDATE_BATCH_BYTES


def test_candidate_batch_writer_and_reader_enforce_shared_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = validate_runtime_root(tmp_path / "runtime")
    operation_id = "op-size-test"
    create_operation(root, operation_id)

    monkeypatch.setattr(operator_state, "MAX_CANDIDATE_BATCH_BYTES", 1)
    with pytest.raises(OperatorStateError, match="safe size limit"):
        write_candidate_batch(root, operation_id, (_item(operation_id),))
    assert not (operation_dir(root, operation_id) / "candidate_batch.jsonl").exists()

    monkeypatch.setattr(operator_state, "MAX_CANDIDATE_BATCH_BYTES", 1024 * 1024)
    write_candidate_batch(root, operation_id, (_item(operation_id),))
    monkeypatch.setattr(operator_state, "MAX_CANDIDATE_BATCH_BYTES", 1)
    with pytest.raises(OperatorStateError, match="safe size limit"):
        read_candidate_batch_bytes(root, operation_id)


def test_exact_and_latest_loaders_accept_batch_above_legacy_8mib(
    tmp_path: Path,
) -> None:
    large_title = "T" * 2500
    candidates = tuple(
        normalized_candidate(str(100000 + index), title=large_title)
        for index in range(2600)
    )
    operator_root, operation_id, digest = establish_operator_batch(
        tmp_path / "operator",
        candidates,
    )

    raw = read_candidate_batch_bytes(operator_root, operation_id)
    assert _LEGACY_DOWNSTREAM_LIMIT < len(raw) < MAX_CANDIDATE_BATCH_BYTES

    latest = load_latest_candidate_batch(operator_root)
    exact = load_candidate_batch_by_operation(operator_root, operation_id)

    assert latest.candidate_batch_digest == digest
    assert exact.source.candidate_batch_digest == digest
    assert len(latest.candidates) == 2600
    assert len(exact.source.candidates) == 2600
    assert len(exact.versions) == 2600
