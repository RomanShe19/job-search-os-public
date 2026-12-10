from __future__ import annotations

from pathlib import Path

import pytest

from hh_retrieval.cohort_receipt import read_cohort_receipt
from hh_retrieval.process_service import ProcessServiceError, process
from hh_retrieval.qualification_state import validate_qualification_root
from hh_retrieval import qualification_work_state as work_state_module
from hh_retrieval.qualification_work_state import (
    MAX_CANDIDATES_PER_COHORT,
    MAX_WORK_STATE_BYTES,
    QualificationWorkStateError,
    empty_work_state,
    read_work_state,
    work_state_path,
    write_work_state,
)

from tests.qualification_helpers import NOW
from tests.test_process_service import (
    _AcceptedHoldEvaluator,
    _ClosedFetcher,
    _RoutineSpy,
    _zero_delta_result,
)
from tests.test_qualification_process import _setup_structured
from tests.test_verification_progress import _append_batch


def _large_complete_cohort(count: int) -> dict[str, object]:
    operation_id = "op-hh-inc-20260905T152244-stage7scale"
    qualification_ids = [
        f"qual-stage7-{chunk_index:04d}"
        for chunk_index in range((count + 19) // 20)
    ]
    versions = []
    for index in range(count):
        qualification_id = qualification_ids[index // 20]
        versions.append(
            {
                "vacancy_id": str(136000000 + index),
                "fingerprint": "sha256:" + f"{index + 1:064x}"[-64:],
                "disposition": "NEW" if index % 2 == 0 else "CHANGED",
                "coverage_state": "SEMANTIC_COMPLETED",
                "qualification_id": qualification_id,
            }
        )
    return {
        "cohort_id": operation_id,
        "source_operation_id": operation_id,
        "source_retrieval_run_id": "hh-inc-20260905T152244-stage7scale",
        "source_epoch_id": "epoch-20260903T063958-stage7scale",
        "source_candidate_batch_ref": f"operations/{operation_id}/candidate_batch.jsonl",
        "source_candidate_batch_digest": "sha256:" + "a" * 64,
        "operational_contract_ref": "sha256:" + "b" * 64,
        "lifecycle_state": "SEMANTIC_COMPLETE",
        "candidate_versions": versions,
        "qualification_refs": qualification_ids,
        "profile_digest": "sha256:" + "c" * 64,
        "fact_pack_digest": "sha256:" + "d" * 64,
        "fact_pack_provenance_digest": "sha256:" + "e" * 64,
        "policy_digest": "sha256:" + "f" * 64,
        "adapter_ref": "codex-cli-0.150.1-mvpb-v5",
        "model_ref": "gpt-5.6-luna",
        "legacy_import": False,
    }


def test_work_state_supports_full_bounded_cohort_after_semantic_completion(
    tmp_path: Path,
) -> None:
    qroot = validate_qualification_root(tmp_path / "qualification")
    cohort = _large_complete_cohort(MAX_CANDIDATES_PER_COHORT)
    state = empty_work_state()
    state["cohorts"] = [cohort]

    write_work_state(qroot, state)

    path = work_state_path(qroot)
    assert path.stat().st_size > 1024 * 1024
    assert path.stat().st_size <= MAX_WORK_STATE_BYTES
    assert read_work_state(qroot) == state


def test_work_state_size_failure_stays_in_work_state_error_domain(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    qroot = validate_qualification_root(tmp_path / "qualification")
    state = empty_work_state()
    state["cohorts"] = [_large_complete_cohort(1)]
    monkeypatch.setattr(work_state_module, "MAX_WORK_STATE_BYTES", 128)

    with pytest.raises(QualificationWorkStateError, match="safe size limit"):
        write_work_state(qroot, state)

    assert not work_state_path(qroot).exists()


def test_receipted_history_is_pruned_before_saved_next_delta_progresses(
    tmp_path: Path,
) -> None:
    operator_root, first_operation_id, qroot, config = _setup_structured(tmp_path, 1)
    evaluator = _AcceptedHoldEvaluator()

    first = process(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=tmp_path / "verification",
        qualification_config=config,
        now=NOW,
        semantic_evaluator=evaluator,
        fetcher=_ClosedFetcher(),
        sleeper=lambda _: None,
        routine_runner=_RoutineSpy(_zero_delta_result()),
    )
    assert first.state == "COMPLETE"
    first_receipt = read_cohort_receipt(qroot, first_operation_id, completed=True)
    state_after_first = read_work_state(qroot)
    assert [item["cohort_id"] for item in state_after_first["cohorts"]] == [first_operation_id]

    second_operation_id = _append_batch(Path(operator_root), vacancy_id="903", hour=13)
    routine = _RoutineSpy(_zero_delta_result())
    second = process(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=tmp_path / "verification",
        qualification_config=config,
        now=NOW.replace(hour=13),
        semantic_evaluator=evaluator,
        fetcher=_ClosedFetcher(),
        sleeper=lambda _: None,
        routine_runner=routine,
    )

    assert second.state == "COMPLETE"
    assert second.semantic_reviewed == 1
    assert second.semantic_pending == 0
    assert routine.calls == 0
    assert read_cohort_receipt(qroot, first_operation_id, completed=True) == first_receipt
    state_after_second = read_work_state(qroot)
    cohort_ids = [item["cohort_id"] for item in state_after_second["cohorts"]]
    assert first_operation_id not in cohort_ids
    assert second_operation_id in cohort_ids


def test_process_maps_work_state_capacity_failure_to_process_service_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    operator_root, _operation_id, qroot, config = _setup_structured(tmp_path, 1)
    monkeypatch.setattr(work_state_module, "MAX_WORK_STATE_BYTES", 128)
    routine = _RoutineSpy(_zero_delta_result())

    with pytest.raises(ProcessServiceError, match="safe size limit"):
        process(
            operator_root=operator_root,
            qualification_root=qroot,
            verification_root=tmp_path / "verification",
            qualification_config=config,
            now=NOW,
            semantic_evaluator=_AcceptedHoldEvaluator(),
            fetcher=_ClosedFetcher(),
            sleeper=lambda _: None,
            routine_runner=routine,
        )

    assert routine.calls == 0
