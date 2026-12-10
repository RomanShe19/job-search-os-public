from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from hh_retrieval.cohort_receipt import read_cohort_receipt
from hh_retrieval.process_service import ProcessServiceError, process

from tests.qualification_helpers import NOW
from tests.test_process_service import (
    _AcceptedHoldEvaluator,
    _BlockFirstFetcher,
    _ClosedFetcher,
    _RoutineSpy,
    _zero_delta_result,
)
from tests.test_qualification_process import _setup_structured


class _ReceiptAwareRoutine:
    def __init__(self, qroot: Path, operation_id: str) -> None:
        self.qroot = qroot
        self.operation_id = operation_id
        self.calls = 0
        self.receipt_seen: dict[str, object] | None = None

    def __call__(self, runtime_root):
        del runtime_root
        self.calls += 1
        self.receipt_seen = read_cohort_receipt(
            self.qroot,
            self.operation_id,
            completed=True,
        )
        return _zero_delta_result()


def test_process_complete_writes_matching_index_and_immutable_receipt(tmp_path: Path) -> None:
    operator_root, operation_id, qroot, config = _setup_structured(tmp_path, 1)

    result = process(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=tmp_path / "verification",
        qualification_config=config,
        now=NOW,
        semantic_evaluator=_AcceptedHoldEvaluator(),
        fetcher=_ClosedFetcher(),
        sleeper=lambda _: None,
        routine_runner=_RoutineSpy(_zero_delta_result()),
    )

    assert result.state == "COMPLETE"
    index = read_cohort_receipt(qroot, operation_id, completed=False)
    completed = read_cohort_receipt(qroot, operation_id, completed=True)
    assert index == completed
    assert completed["lifecycle_state"] == "COMPLETE"
    assert completed["source_candidate_count"] == 1
    assert completed["semantic_completed"] == 1
    assert completed["semantic_pending"] == 0
    assert completed["verification_resolved"] == 1
    assert completed["verification_pending"] == 0


def test_process_network_blocker_writes_stopped_safe_index_only(tmp_path: Path) -> None:
    operator_root, operation_id, qroot, config = _setup_structured(tmp_path, 21)

    result = process(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=tmp_path / "verification",
        qualification_config=config,
        now=NOW,
        semantic_evaluator=_AcceptedHoldEvaluator(),
        fetcher=_BlockFirstFetcher(),
        sleeper=lambda _: None,
        routine_runner=_RoutineSpy(_zero_delta_result()),
    )

    assert result.state == "STOPPED_SAFE"
    assert result.semantic_pending == 0
    assert result.verification_pending == 2
    index = read_cohort_receipt(qroot, operation_id, completed=False)
    assert index["lifecycle_state"] == "STOPPED_SAFE"
    assert index["semantic_completed"] == 21
    assert index["verification_pending"] == 2
    assert index["network_blocker_reason"] == "SESSION_CHALLENGED"
    assert not (qroot / "receipts" / "completed" / f"{operation_id}.json").exists()


def test_completed_receipt_excludes_old_cohort_from_next_backlog(tmp_path: Path) -> None:
    operator_root, operation_id, qroot, config = _setup_structured(tmp_path, 1)
    evaluator = _AcceptedHoldEvaluator()
    first_routine = _RoutineSpy(_zero_delta_result())
    first = process(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=tmp_path / "verification",
        qualification_config=config,
        now=NOW,
        semantic_evaluator=evaluator,
        fetcher=_ClosedFetcher(),
        sleeper=lambda _: None,
        routine_runner=first_routine,
    )
    assert first.state == "COMPLETE"
    original = read_cohort_receipt(qroot, operation_id, completed=True)
    assert first_routine.calls == 0

    second_routine = _RoutineSpy(_zero_delta_result())
    second = process(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=tmp_path / "verification",
        qualification_config=config,
        now=NOW,
        semantic_evaluator=evaluator,
        fetcher=_ClosedFetcher(),
        sleeper=lambda _: None,
        routine_runner=second_routine,
    )

    assert second.state == "COMPLETE"
    assert second.semantic_reviewed == 0
    assert second.cohorts == 0
    assert second_routine.calls == 1
    assert len(evaluator.calls) == 1
    assert read_cohort_receipt(qroot, operation_id, completed=True) == original


def test_missing_legacy_receipt_is_finalized_before_fresh_routine(tmp_path: Path) -> None:
    operator_root, operation_id, qroot, config = _setup_structured(tmp_path, 1)
    evaluator = _AcceptedHoldEvaluator()
    process(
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
    shutil.rmtree(qroot / "receipts")
    routine = _ReceiptAwareRoutine(qroot, operation_id)

    result = process(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=tmp_path / "verification",
        qualification_config=config,
        now=NOW,
        semantic_evaluator=evaluator,
        fetcher=_ClosedFetcher(),
        sleeper=lambda _: None,
        routine_runner=routine,
    )

    assert result.state == "COMPLETE"
    assert result.semantic_reviewed == 0
    assert routine.calls == 1
    assert routine.receipt_seen is not None
    assert routine.receipt_seen["lifecycle_state"] == "COMPLETE"
    assert len(evaluator.calls) == 1


def test_tampered_completed_receipt_stops_before_new_retrieval(tmp_path: Path) -> None:
    operator_root, operation_id, qroot, config = _setup_structured(tmp_path, 1)
    process(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=tmp_path / "verification",
        qualification_config=config,
        now=NOW,
        semantic_evaluator=_AcceptedHoldEvaluator(),
        fetcher=_ClosedFetcher(),
        sleeper=lambda _: None,
        routine_runner=_RoutineSpy(_zero_delta_result()),
    )
    path = qroot / "receipts" / "completed" / f"{operation_id}.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["source_candidate_count"] = 2
    path.write_text(json.dumps(payload), encoding="utf-8")
    routine = _RoutineSpy(_zero_delta_result())

    with pytest.raises(ProcessServiceError):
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
