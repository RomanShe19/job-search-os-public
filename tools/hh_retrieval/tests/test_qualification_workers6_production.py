from __future__ import annotations

import threading
from pathlib import Path

import pytest

from hh_retrieval import qualification_process
from hh_retrieval.qualification_cohort import load_candidate_batch_by_operation
from hh_retrieval.qualification_inputs import newest_first
from hh_retrieval.qualification_models import SemanticDecision, SemanticDecisionKind
from hh_retrieval.qualification_process import drain_semantic_backlog
from hh_retrieval.qualification_reconcile import reconcile_candidate_batch
from hh_retrieval.qualification_semantic import SemanticAdapterResult
from hh_retrieval.qualification_state import validate_qualification_root

from tests.qualification_helpers import (
    NOW,
    establish_operator_batch,
    normalized_candidate,
    write_pipeline_jsonl,
)
from tests.test_qualification_process import _write_fact_pack, _write_structured_config


class SixWorkerHoldEvaluator:
    def __init__(self) -> None:
        self._barrier = threading.Barrier(6)
        self.calls: list[tuple[str, ...]] = []
        self._lock = threading.Lock()

    def evaluate(self, *, candidates, policy, profile):
        assert policy.digest.startswith("sha256:")
        assert profile.digest.startswith("sha256:")
        ids = tuple(candidate.vacancy_id for candidate in candidates)
        assert ids
        self._barrier.wait(timeout=3.0)
        with self._lock:
            self.calls.append(ids)
        return SemanticAdapterResult(
            adapter_ref="synthetic-workers6-production",
            model_ref="synthetic-workers6-model",
            decisions=tuple(
                SemanticDecision(
                    vacancy_id=candidate.vacancy_id,
                    decision=SemanticDecisionKind.HOLD_VERIFY,
                    reason_code="CARD_AMBIGUOUS",
                    reason="Synthetic six-worker production decision.",
                    evidence_fields=("title",),
                )
                for candidate in candidates
            ),
        )


def _setup(tmp_path: Path):
    operator_root, operation_id, _digest = establish_operator_batch(
        tmp_path / "operator",
        tuple(normalized_candidate(str(100000 + index)) for index in range(240)),
    )
    qroot = validate_qualification_root(tmp_path / "qualification")
    pipeline = write_pipeline_jsonl(tmp_path / "pipeline.jsonl", (), now=NOW)
    config = _write_structured_config(
        qroot,
        pipeline,
        _write_fact_pack(tmp_path / "fact-pack.json"),
        semantic_workers=6,
        jit_limit=20,
    )
    exact = load_candidate_batch_by_operation(operator_root, operation_id)
    ordered_ids = tuple(candidate.vacancy_id for candidate in newest_first(exact.source.candidates))
    return operator_root, exact, ordered_ids, qroot, config


def _coverage(cohort: dict[str, object]) -> tuple[set[str], set[str]]:
    completed: set[str] = set()
    pending: set[str] = set()
    for item in cohort["candidate_versions"]:
        if item["coverage_state"] == "SEMANTIC_COMPLETED":
            completed.add(item["vacancy_id"])
        elif item["coverage_state"] == "PENDING":
            pending.add(item["vacancy_id"])
    return completed, pending


def test_workers6_two_full_windows_resume_without_duplicate_or_resurrection(
    monkeypatch,
    tmp_path: Path,
) -> None:
    operator_root, exact, ordered_ids, qroot, config = _setup(tmp_path)
    persisted_ids: list[str] = []
    real_persist = qualification_process.persist_parallel_candidate_chunk

    def recording_persist(evaluated, **kwargs):
        persisted_ids.extend(candidate.vacancy_id for candidate in evaluated.prepared.selected)
        return real_persist(evaluated, **kwargs)

    monkeypatch.setattr(
        qualification_process,
        "persist_parallel_candidate_chunk",
        recording_persist,
    )

    persisted_chunks = 0

    def stop_after_first_window(_qualification_id: str) -> None:
        nonlocal persisted_chunks
        persisted_chunks += 1
        if persisted_chunks == 6:
            raise RuntimeError("synthetic restart after one full six-worker window")

    with pytest.raises(RuntimeError, match="synthetic restart"):
        drain_semantic_backlog(
            operator_root=operator_root,
            qualification_root=qroot,
            config_path=config,
            now=NOW,
            semantic_evaluator=SixWorkerHoldEvaluator(),
            after_chunk=stop_after_first_window,
        )

    first = reconcile_candidate_batch(exact, qroot)
    assert first is not None
    first_completed, first_pending = _coverage(first)
    assert first_completed == set(ordered_ids[:120])
    assert first_pending == set(ordered_ids[120:])
    assert len(first["qualification_refs"]) == len(set(first["qualification_refs"])) == 6

    resumed = drain_semantic_backlog(
        operator_root=operator_root,
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=SixWorkerHoldEvaluator(),
    )
    assert resumed.state == "SEMANTIC_COMPLETE"
    assert resumed.reason_code == "NONE"
    assert resumed.chunks == 6
    assert resumed.semantic_processed == 120
    assert resumed.semantic_pending == 0

    completed = reconcile_candidate_batch(exact, qroot)
    assert completed is not None
    completed_ids, pending_ids = _coverage(completed)
    assert completed_ids == set(ordered_ids)
    assert pending_ids == set()
    assert len(completed["qualification_refs"]) == len(set(completed["qualification_refs"])) == 12
    assert persisted_ids == list(ordered_ids)

    repeated = drain_semantic_backlog(
        operator_root=operator_root,
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=SixWorkerHoldEvaluator(),
    )
    assert repeated.state == "SEMANTIC_COMPLETE"
    assert repeated.chunks == 0
    assert repeated.semantic_processed == 0
    assert repeated.semantic_pending == 0
    assert persisted_ids == list(ordered_ids)

    run_dirs = tuple(child for child in (qroot / "runs").iterdir() if child.is_dir())
    assert len(run_dirs) == 12
    assert all((run_dir / "qualification.json").is_file() for run_dir in run_dirs)
    assert all(not (run_dir / "process_failure.json").exists() for run_dir in run_dirs)
