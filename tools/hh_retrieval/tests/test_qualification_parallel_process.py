from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from hh_retrieval import qualification_process
from hh_retrieval.qualification_attempt import PROCESS_FAILURE_FILE, read_process_failure
from hh_retrieval.qualification_cohort import load_candidate_batch_by_operation
from hh_retrieval.qualification_inputs import newest_first
from hh_retrieval.qualification_models import SemanticDecision, SemanticDecisionKind
from hh_retrieval.qualification_parallel_process import (
    evaluate_parallel_candidate_chunk,
    persist_parallel_candidate_chunk,
    prepare_parallel_candidate_chunk,
)
from hh_retrieval.qualification_process import drain_semantic_backlog
from hh_retrieval.qualification_reconcile import reconcile_candidate_batch
from hh_retrieval.qualification_semantic import SemanticAdapterError, SemanticAdapterResult
from hh_retrieval.qualification_service import QualificationServiceError
from hh_retrieval.qualification_state import validate_qualification_root
from hh_retrieval.qualification_work_state import QualificationWorkStateError

from tests.qualification_helpers import (
    NOW,
    establish_operator_batch,
    normalized_candidate,
    write_pipeline_jsonl,
)
from tests.test_qualification_process import _write_fact_pack, _write_structured_config


def _setup_parallel(
    tmp_path: Path,
    count: int,
    *,
    workers: int,
    jit_limit: int,
):
    operator_root, operation_id, _digest = establish_operator_batch(
        tmp_path / "operator",
        tuple(normalized_candidate(str(100000 + index)) for index in range(count)),
    )
    qroot = validate_qualification_root(tmp_path / "qualification")
    pipeline = write_pipeline_jsonl(tmp_path / "pipeline.jsonl", (), now=NOW)
    config = _write_structured_config(
        qroot,
        pipeline,
        _write_fact_pack(tmp_path / "fact-pack.json"),
        semantic_workers=workers,
        jit_limit=jit_limit,
    )
    exact = load_candidate_batch_by_operation(operator_root, operation_id)
    ordered_ids = tuple(candidate.vacancy_id for candidate in newest_first(exact.source.candidates))
    return operator_root, exact, ordered_ids, qroot, config


class CoordinatedEvaluator:
    def __init__(
        self,
        parties: int,
        *,
        delayed_id: str | None = None,
        failed_id: str | None = None,
    ) -> None:
        self.barrier = threading.Barrier(parties)
        self.delayed_id = delayed_id
        self.failed_id = failed_id
        self.completed: list[str] = []
        self._lock = threading.Lock()

    def evaluate(self, *, candidates, policy, profile):
        assert policy.digest.startswith("sha256:")
        assert profile.digest.startswith("sha256:")
        ids = tuple(candidate.vacancy_id for candidate in candidates)
        assert len(ids) == 1
        vacancy_id = ids[0]
        self.barrier.wait(timeout=2.0)
        if vacancy_id == self.delayed_id:
            time.sleep(0.05)
        if vacancy_id == self.failed_id:
            raise SemanticAdapterError("MODEL_SCHEMA_INVALID")
        with self._lock:
            self.completed.append(vacancy_id)
        return SemanticAdapterResult(
            adapter_ref="synthetic-parallel-process",
            model_ref="synthetic-parallel-model",
            decisions=(
                SemanticDecision(
                    vacancy_id=vacancy_id,
                    decision=SemanticDecisionKind.HOLD_VERIFY,
                    reason_code="CARD_AMBIGUOUS",
                    reason="Synthetic parallel process decision.",
                    evidence_fields=("title",),
                ),
            ),
        )


def test_parallel_process_evaluates_concurrently_but_persists_in_plan_order(
    monkeypatch,
    tmp_path: Path,
) -> None:
    operator_root, exact, ordered_ids, qroot, config = _setup_parallel(
        tmp_path,
        2,
        workers=2,
        jit_limit=1,
    )
    evaluator = CoordinatedEvaluator(2, delayed_id=ordered_ids[0])
    persisted: list[str] = []
    real_persist = qualification_process.persist_parallel_candidate_chunk

    def recording_persist(evaluated, **kwargs):
        persisted.append(evaluated.prepared.selected[0].vacancy_id)
        return real_persist(evaluated, **kwargs)

    monkeypatch.setattr(
        qualification_process,
        "persist_parallel_candidate_chunk",
        recording_persist,
    )

    result = drain_semantic_backlog(
        operator_root=operator_root,
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=evaluator,
    )

    assert evaluator.completed == [ordered_ids[1], ordered_ids[0]]
    assert persisted == list(ordered_ids)
    assert result.state == "SEMANTIC_COMPLETE"
    assert result.chunks == 2
    assert result.semantic_processed == 2
    assert result.semantic_pending == 0

    cohort = reconcile_candidate_batch(exact, qroot)
    assert cohort is not None
    refs = cohort["qualification_refs"]
    assert len(refs) == len(set(refs)) == 2
    assert all(item["coverage_state"] == "SEMANTIC_COMPLETED" for item in cohort["candidate_versions"])


def test_parallel_worker_failure_writes_no_success_artifact_from_failed_window(
    tmp_path: Path,
) -> None:
    operator_root, exact, ordered_ids, qroot, config = _setup_parallel(
        tmp_path,
        3,
        workers=3,
        jit_limit=1,
    )
    evaluator = CoordinatedEvaluator(3, failed_id=ordered_ids[1])

    with pytest.raises(QualificationWorkStateError, match="MODEL_SCHEMA_INVALID"):
        drain_semantic_backlog(
            operator_root=operator_root,
            qualification_root=qroot,
            config_path=config,
            now=NOW,
            semantic_evaluator=evaluator,
        )

    run_dirs = sorted(child for child in (qroot / "runs").iterdir() if child.is_dir())
    assert len(run_dirs) == 3
    assert all(not (run_dir / "qualification.json").exists() for run_dir in run_dirs)
    failures = [run_dir for run_dir in run_dirs if (run_dir / PROCESS_FAILURE_FILE).exists()]
    assert len(failures) == 1
    failure = read_process_failure(qroot, failures[0].name)
    assert failure["safe_detail_code"] == "MODEL_SCHEMA_INVALID"

    cohort = reconcile_candidate_batch(exact, qroot)
    assert cohort is not None
    assert cohort["qualification_refs"] == []
    assert all(item["coverage_state"] == "PENDING" for item in cohort["candidate_versions"])


def test_parallel_persistence_fails_closed_if_pipeline_digest_drifts(tmp_path: Path) -> None:
    _operator_root, exact, ordered_ids, qroot, config = _setup_parallel(
        tmp_path,
        1,
        workers=2,
        jit_limit=1,
    )
    prepared = prepare_parallel_candidate_chunk(
        source=exact.source,
        candidate_ids=(ordered_ids[0],),
        qualification_root=qroot,
        config_path=config,
        now=NOW,
    )
    evaluated = evaluate_parallel_candidate_chunk(
        prepared,
        semantic_evaluator=CoordinatedEvaluator(1),
    )

    pipeline = tmp_path / "pipeline.jsonl"
    pipeline.write_bytes(pipeline.read_bytes() + b"\n")

    with pytest.raises(QualificationServiceError, match="Pipeline snapshot drifted"):
        persist_parallel_candidate_chunk(evaluated, config_path=config)

    run_dir = qroot / "runs" / prepared.qualification_id
    assert not (run_dir / "qualification.json").exists()
    cohort = reconcile_candidate_batch(exact, qroot)
    assert cohort is not None
    assert cohort["qualification_refs"] == []
    assert cohort["candidate_versions"][0]["coverage_state"] == "PENDING"
