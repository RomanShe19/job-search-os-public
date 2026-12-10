from __future__ import annotations

from pathlib import Path

from hh_retrieval.operator_models import CandidateBatchItem, OperationMode
from hh_retrieval.operator_state import (
    CANDIDATE_BATCH_SCHEMA_VERSION,
    create_operation,
    write_candidate_batch,
    write_operation,
)
from hh_retrieval.qualification_process import drain_semantic_backlog
from hh_retrieval.qualification_reconcile import reconcile_candidate_batch
from hh_retrieval.qualification_cohort import load_candidate_batch_by_operation
from hh_retrieval.qualification_work_state import empty_work_state, read_work_state, write_work_state

from tests.qualification_helpers import CONTRACT_REF, NOW, normalized_candidate
from tests.test_qualification_process import CountingHoldEvaluator, _setup_structured


def _add_routine(
    operator_root: Path,
    *,
    run_id: str,
    vacancy_ids: tuple[str, ...],
    completed_at: str,
    disposition: str = "NEW",
    fingerprint_seed: int = 1000,
) -> str:
    operation_id = f"op-{run_id}"
    create_operation(operator_root, operation_id)
    items = []
    for index, vacancy_id in enumerate(vacancy_ids):
        candidate = normalized_candidate(vacancy_id)
        candidate["source_run_id"] = run_id
        items.append(
            CandidateBatchItem(
                operator_batch_schema_version=CANDIDATE_BATCH_SCHEMA_VERSION,
                operation_id=operation_id,
                retrieval_run_id=run_id,
                operational_contract_ref=CONTRACT_REF,
                disposition=disposition,
                current_fingerprint="sha256:" + f"{fingerprint_seed + index:064x}"[-64:],
                previous_fingerprint=(
                    "sha256:" + f"{fingerprint_seed + index - 1:064x}"[-64:]
                    if disposition == "CHANGED"
                    else None
                ),
                candidate=candidate,
            )
        )
    batch_ref, digest = write_candidate_batch(operator_root, operation_id, tuple(items))
    write_operation(
        operator_root,
        operation_id,
        {
            "mode": OperationMode.ROUTINE.value,
            "epoch_id": "epoch-20260902-test",
            "retrieval_run_id": run_id,
            "operational_contract_ref": CONTRACT_REF,
            "state": "COMPLETE",
            "started_at": "2026-09-02T12:01:10+00:00",
            "completed_at": completed_at,
            "counts": {
                "new": len(items) if disposition == "NEW" else 0,
                "changed": len(items) if disposition == "CHANGED" else 0,
                "unchanged": 0,
                "ready": len(items),
            },
            "candidate_batch_ref": batch_ref,
            "output_digest": digest,
            "phase18_output_digest": "sha256:" + "d" * 64,
        },
    )
    return operation_id


def _add_zero_delta(operator_root: Path, *, run_id: str, completed_at: str) -> str:
    operation_id = f"op-{run_id}"
    create_operation(operator_root, operation_id)
    write_operation(
        operator_root,
        operation_id,
        {
            "mode": OperationMode.ROUTINE.value,
            "epoch_id": "epoch-20260902-test",
            "retrieval_run_id": run_id,
            "operational_contract_ref": CONTRACT_REF,
            "state": "COMPLETE",
            "started_at": "2026-09-02T12:02:10+00:00",
            "completed_at": completed_at,
            "counts": {"new": 0, "changed": 0, "unchanged": 5, "ready": 0},
            "candidate_batch_ref": None,
            "output_digest": None,
            "phase18_output_digest": "sha256:" + "e" * 64,
        },
    )
    return operation_id


def test_multiple_preexisting_batches_are_drained_oldest_first(tmp_path: Path) -> None:
    operator_root, first_operation, qroot, config = _setup_structured(tmp_path, 2)
    second_operation = _add_routine(
        operator_root,
        run_id="hh-inc-20260902T120200-second",
        vacancy_ids=("200000", "200001"),
        completed_at="2026-09-02T12:03:00+00:00",
    )
    evaluator = CountingHoldEvaluator()

    result = drain_semantic_backlog(
        operator_root=operator_root,
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=evaluator,
    )

    assert result.state == "SEMANTIC_COMPLETE"
    assert result.cohorts_processed == 2
    assert result.semantic_processed == 4
    assert result.semantic_pending == 0
    assert evaluator.calls == [("100001", "100000"), ("200001", "200000")]
    state = read_work_state(qroot)
    assert [cohort["cohort_id"] for cohort in state["cohorts"]] == [
        first_operation,
        second_operation,
    ]


def test_active_unfinished_cohort_is_resumed_before_newer_preexisting_batch(tmp_path: Path) -> None:
    operator_root, first_operation, qroot, config = _setup_structured(tmp_path, 2)
    exact = load_candidate_batch_by_operation(operator_root, first_operation)
    cohort = reconcile_candidate_batch(exact, qroot)
    assert cohort is not None
    state = empty_work_state()
    state["active_cohort_id"] = first_operation
    state["cohorts"] = [cohort]
    write_work_state(qroot, state)
    _add_routine(
        operator_root,
        run_id="hh-inc-20260902T120200-newer",
        vacancy_ids=("300000", "300001"),
        completed_at="2026-09-02T12:03:00+00:00",
    )
    evaluator = CountingHoldEvaluator()

    result = drain_semantic_backlog(
        operator_root=operator_root,
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=evaluator,
    )

    assert result.semantic_pending == 0
    assert evaluator.calls[0] == ("100001", "100000")
    assert evaluator.calls[1] == ("300001", "300000")


def test_zero_delta_after_completed_batch_does_not_resurrect_old_semantic_work(tmp_path: Path) -> None:
    operator_root, _operation_id, qroot, config = _setup_structured(tmp_path, 2)
    evaluator = CountingHoldEvaluator()
    first = drain_semantic_backlog(
        operator_root=operator_root,
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=evaluator,
    )
    assert first.semantic_processed == 2
    calls_before = list(evaluator.calls)

    _add_zero_delta(
        operator_root,
        run_id="hh-inc-20260902T120400-zero",
        completed_at="2026-09-02T12:04:00+00:00",
    )
    repeated = drain_semantic_backlog(
        operator_root=operator_root,
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=evaluator,
    )

    assert repeated.semantic_processed == 0
    assert repeated.chunks == 0
    assert repeated.semantic_pending == 0
    assert evaluator.calls == calls_before


def test_same_vacancy_id_with_new_fingerprint_is_new_candidate_version(tmp_path: Path) -> None:
    operator_root, _first_operation, qroot, config = _setup_structured(tmp_path, 1)
    _add_routine(
        operator_root,
        run_id="hh-inc-20260902T120200-changed",
        vacancy_ids=("100000",),
        completed_at="2026-09-02T12:03:00+00:00",
        disposition="CHANGED",
        fingerprint_seed=9000,
    )
    evaluator = CountingHoldEvaluator()

    result = drain_semantic_backlog(
        operator_root=operator_root,
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=evaluator,
    )

    assert result.semantic_processed == 2
    assert result.semantic_pending == 0
    assert evaluator.calls == [("100000",), ("100000",)]
    state = read_work_state(qroot)
    versions = [
        cohort["candidate_versions"][0]["fingerprint"]
        for cohort in state["cohorts"]
    ]
    assert len(versions) == 2
    assert versions[0] != versions[1]
