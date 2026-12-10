from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path

from hh_retrieval.qualification_benchmark import (
    benchmark_exact_batch,
    representative_sample_ids,
)
from hh_retrieval.qualification_cohort import (
    CandidateVersionIdentity,
    load_candidate_batch_by_operation,
)
from hh_retrieval.qualification_models import SemanticDecision, SemanticDecisionKind
from hh_retrieval.qualification_semantic import SemanticAdapterResult
from hh_retrieval.qualification_state import validate_qualification_root

from tests.qualification_helpers import (
    NOW,
    establish_operator_batch,
    normalized_candidate,
    write_config,
    write_pipeline_jsonl,
    write_profile,
)


class SleepingHoldEvaluator:
    def __init__(self, delay_seconds: float = 0.01) -> None:
        self.delay_seconds = delay_seconds

    def evaluate(self, *, candidates, policy, profile):
        assert policy.digest.startswith("sha256:")
        assert profile.digest.startswith("sha256:")
        time.sleep(self.delay_seconds)
        return SemanticAdapterResult(
            adapter_ref="synthetic-benchmark",
            model_ref="synthetic-benchmark-model",
            decisions=tuple(
                SemanticDecision(
                    vacancy_id=candidate.vacancy_id,
                    decision=SemanticDecisionKind.HOLD_VERIFY,
                    reason_code="CARD_AMBIGUOUS",
                    reason="Synthetic benchmark decision.",
                    evidence_fields=("title",),
                )
                for candidate in candidates
            ),
        )


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _setup(tmp_path: Path, count: int = 4):
    operator_root, operation_id, _digest = establish_operator_batch(
        tmp_path / "operator",
        tuple(normalized_candidate(str(100000 + index)) for index in range(count)),
    )
    exact = load_candidate_batch_by_operation(operator_root, operation_id)
    qroot = validate_qualification_root(tmp_path / "qualification")
    pipeline = write_pipeline_jsonl(tmp_path / "pipeline.jsonl", (), now=NOW)
    profile = write_profile(tmp_path / "profile.txt")
    config = write_config(
        qroot / "config.json",
        pipeline_snapshot=pipeline,
        profile_context=profile,
        jit_limit=2,
    )
    return exact, qroot, config


def test_representative_sample_balances_mixed_dispositions_and_keeps_unique_ids(
    tmp_path: Path,
) -> None:
    exact, _qroot, _config = _setup(tmp_path, 6)
    mixed_versions = tuple(
        CandidateVersionIdentity(
            vacancy_id=item.vacancy_id,
            fingerprint=item.fingerprint,
            disposition="CHANGED" if index % 2 else "NEW",
        )
        for index, item in enumerate(exact.versions)
    )
    mixed = replace(exact, versions=mixed_versions)

    sample_ids, counts = representative_sample_ids(mixed, (), sample_size=4)

    assert len(sample_ids) == len(set(sample_ids)) == 4
    assert counts == {"CHANGED": 2, "NEW": 2}


def test_benchmark_uses_only_temporary_qualification_roots_and_conserves_coverage(
    tmp_path: Path,
) -> None:
    exact, qroot, config = _setup(tmp_path, 4)
    assert not (qroot / "runs").exists()

    report = benchmark_exact_batch(
        exact=exact,
        qualification_config_path=config,
        repo_root=_repo_root(),
        workers=2,
        sample_size=4,
        min_speedup=0.01,
        evaluator_factory=lambda _config: SleepingHoldEvaluator(),
    )

    assert report.sample_candidate_count == 4
    assert report.sequential.input_count == 4
    assert report.parallel.input_count == 4
    assert report.sequential.semantic_evaluated == 4
    assert report.parallel.semantic_evaluated == 4
    assert report.sequential.chunks == 2
    assert report.parallel.chunks == 2
    assert report.sequential.qualification_artifacts == 2
    assert report.parallel.qualification_artifacts == 2
    assert report.sequential.failure_markers == 0
    assert report.parallel.failure_markers == 0
    assert report.sequential.incomplete_attempts == 0
    assert report.parallel.incomplete_attempts == 0
    assert report.accepted is True
    assert not (qroot / "runs").exists()


def test_benchmark_supports_one_full_six_worker_window(tmp_path: Path) -> None:
    exact, qroot, config = _setup(tmp_path, 12)
    assert not (qroot / "runs").exists()

    report = benchmark_exact_batch(
        exact=exact,
        qualification_config_path=config,
        repo_root=_repo_root(),
        workers=6,
        sample_size=12,
        min_speedup=0.01,
        evaluator_factory=lambda _config: SleepingHoldEvaluator(),
    )

    assert report.parallel_workers == 6
    assert report.sample_candidate_count == 12
    assert report.sequential.input_count == 12
    assert report.parallel.input_count == 12
    assert report.sequential.chunks == 6
    assert report.parallel.chunks == 6
    assert report.parallel.failure_markers == 0
    assert report.parallel.incomplete_attempts == 0
    assert report.accepted is True
    assert not (qroot / "runs").exists()
