from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest

from hh_retrieval.qualification_attempt import PROCESS_FAILURE_FILE, read_process_failure
from hh_retrieval.qualification_chunk_service import qualify_candidate_chunk
from hh_retrieval.qualification_cohort import load_candidate_batch_by_operation
from hh_retrieval.qualification_inputs import load_latest_candidate_batch
from hh_retrieval.qualification_models import (
    QualificationReasonCode,
    SemanticDecision,
    SemanticDecisionKind,
)
from hh_retrieval.qualification_reconcile import reconcile_candidate_batch
from hh_retrieval.qualification_semantic import SemanticAdapterError, SemanticAdapterResult
from hh_retrieval.qualification_service import QualificationServiceError

from tests.qualification_helpers import NOW
from tests.test_qualification_process import _setup_structured


class SequenceEvaluator:
    def __init__(self, outcomes: list[str | None]) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[tuple[tuple[str, ...], str, str]] = []

    def evaluate(self, *, candidates, policy, profile):
        ids = tuple(candidate.vacancy_id for candidate in candidates)
        self.calls.append((ids, policy.digest, profile.digest))
        if not self.outcomes:
            raise AssertionError("unexpected semantic evaluator call")
        outcome = self.outcomes.pop(0)
        if outcome is not None:
            raise SemanticAdapterError(outcome)
        return SemanticAdapterResult(
            adapter_ref="synthetic-retry-adapter",
            model_ref="synthetic-retry-model",
            decisions=tuple(
                SemanticDecision(
                    vacancy_id=candidate.vacancy_id,
                    decision=SemanticDecisionKind.HOLD_VERIFY,
                    reason_code="CARD_AMBIGUOUS",
                    reason="Synthetic retry success.",
                    evidence_fields=("title",),
                )
                for candidate in candidates
            ),
        )


def _run_dirs(qroot: Path) -> list[Path]:
    return sorted(
        child
        for child in (qroot / "runs").iterdir()
        if child.is_dir() and (child / "process_attempt.json").is_file()
    )


def test_transient_runtime_failure_retries_once_on_identical_inputs_then_succeeds(
    tmp_path: Path,
) -> None:
    operator_root, operation_id, qroot, config = _setup_structured(tmp_path, 1)
    source = load_latest_candidate_batch(operator_root)
    evaluator = SequenceEvaluator(["RUNTIME_FAILED", None])

    result = qualify_candidate_chunk(
        source=source,
        candidate_ids=("100000",),
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=evaluator,
    )

    assert result.qualification_id is not None
    assert len(evaluator.calls) == 2
    assert evaluator.calls[0] == evaluator.calls[1]

    run_dirs = _run_dirs(qroot)
    assert len(run_dirs) == 1
    assert not (run_dirs[0] / PROCESS_FAILURE_FILE).exists()

    exact = load_candidate_batch_by_operation(operator_root, operation_id)
    cohort = reconcile_candidate_batch(exact, qroot)
    assert cohort is not None
    assert Counter(row["coverage_state"] for row in cohort["candidate_versions"]) == Counter(
        {"SEMANTIC_COMPLETED": 1}
    )


def test_second_transient_failure_stops_after_exactly_one_retry_and_marks_last_code(
    tmp_path: Path,
) -> None:
    operator_root, _operation_id, qroot, config = _setup_structured(tmp_path, 1)
    source = load_latest_candidate_batch(operator_root)
    evaluator = SequenceEvaluator(["RUNTIME_TIMEOUT", "RUNTIME_FAILED", None])

    with pytest.raises(QualificationServiceError) as caught:
        qualify_candidate_chunk(
            source=source,
            candidate_ids=("100000",),
            qualification_root=qroot,
            config_path=config,
            now=NOW,
            semantic_evaluator=evaluator,
        )

    assert caught.value.reason_code is QualificationReasonCode.SEMANTIC_ADAPTER_FAILED
    assert str(caught.value) == "RUNTIME_FAILED"
    assert len(evaluator.calls) == 2
    assert evaluator.calls[0] == evaluator.calls[1]

    run_dirs = _run_dirs(qroot)
    assert len(run_dirs) == 1
    failure = read_process_failure(qroot, run_dirs[0].name)
    assert failure["safe_detail_code"] == "RUNTIME_FAILED"
    assert not (run_dirs[0] / "qualification.json").exists()


def test_non_transient_semantic_failure_is_never_retried(tmp_path: Path) -> None:
    operator_root, _operation_id, qroot, config = _setup_structured(tmp_path, 1)
    source = load_latest_candidate_batch(operator_root)
    evaluator = SequenceEvaluator(["MODEL_SCHEMA_INVALID", None])

    with pytest.raises(QualificationServiceError) as caught:
        qualify_candidate_chunk(
            source=source,
            candidate_ids=("100000",),
            qualification_root=qroot,
            config_path=config,
            now=NOW,
            semantic_evaluator=evaluator,
        )

    assert caught.value.reason_code is QualificationReasonCode.SEMANTIC_ADAPTER_FAILED
    assert str(caught.value) == "MODEL_SCHEMA_INVALID"
    assert len(evaluator.calls) == 1

    run_dirs = _run_dirs(qroot)
    assert len(run_dirs) == 1
    failure = read_process_failure(qroot, run_dirs[0].name)
    assert failure["safe_detail_code"] == "MODEL_SCHEMA_INVALID"
