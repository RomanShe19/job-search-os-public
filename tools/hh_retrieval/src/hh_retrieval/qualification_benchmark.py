from __future__ import annotations

import hashlib
import tempfile
import time
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Callable

from .qualification_chunk_service import qualify_candidate_chunk
from .qualification_cohort import ExactCandidateBatch, load_candidate_batch_by_operation
from .qualification_config import (
    QualificationConfig,
    default_qualification_config_path,
    load_qualification_config,
)
from .qualification_inputs import apply_duplicate_history, load_pipeline_snapshot, newest_first
from .qualification_models import DuplicateState
from .qualification_parallel import evaluate_semantic_window, plan_semantic_window
from .qualification_parallel_process import (
    evaluate_parallel_candidate_chunk,
    persist_parallel_candidate_chunk,
    prepare_parallel_candidate_chunk,
)
from .qualification_service import SemanticEvaluator
from .qualification_state import default_qualification_root, validate_qualification_root

EvaluatorFactory = Callable[[QualificationConfig], SemanticEvaluator]

_DEFAULT_MIN_SPEEDUP = 1.30
_MAX_SAMPLE_SIZE = 120


class QualificationBenchmarkError(RuntimeError):
    """Raised when an isolated replay benchmark cannot produce trustworthy evidence."""


@dataclass(frozen=True, slots=True)
class BenchmarkModeResult:
    mode: str
    wall_seconds: float
    chunks: int
    input_count: int
    semantic_evaluated: int
    qualification_artifacts: int
    failure_markers: int
    incomplete_attempts: int
    adapter_refs: tuple[str, ...]
    model_refs: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class BenchmarkReport:
    schema_version: int
    benchmark_kind: str
    source_operation_id: str
    source_candidate_batch_digest: str
    source_candidate_count: int
    replay_as_of: str
    pipeline_snapshot_digest: str
    sample_candidate_count: int
    sample_candidate_ids_digest: str
    sample_candidate_ids: tuple[str, ...]
    sample_dispositions: dict[str, int]
    jit_limit: int
    parallel_workers: int
    min_speedup: float
    sequential: BenchmarkModeResult
    parallel: BenchmarkModeResult
    speedup: float
    wall_clock_reduction_pct: float
    accepted: bool

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def benchmark_exact_operation(
    *,
    operation_id: str,
    operator_root: str | Path | None = None,
    qualification_config_path: str | Path | None = None,
    repo_root: str | Path | None = None,
    workers: int = 2,
    sample_size: int | None = None,
    min_speedup: float = _DEFAULT_MIN_SPEEDUP,
    evaluator_factory: EvaluatorFactory | None = None,
) -> BenchmarkReport:
    """Benchmark sequential vs bounded-parallel semantics without HH retrieval or prod writes.

    The exact saved CandidateBatch, Pipeline snapshot, policy and profile are read-only inputs.
    Qualification attempts/artifacts are written only under temporary roots and deleted when
    each benchmark mode finishes.
    """
    exact = load_candidate_batch_by_operation(operator_root, operation_id)
    return benchmark_exact_batch(
        exact=exact,
        qualification_config_path=qualification_config_path,
        repo_root=repo_root,
        workers=workers,
        sample_size=sample_size,
        min_speedup=min_speedup,
        evaluator_factory=evaluator_factory,
    )


def benchmark_exact_batch(
    *,
    exact: ExactCandidateBatch,
    qualification_config_path: str | Path | None = None,
    repo_root: str | Path | None = None,
    workers: int = 2,
    sample_size: int | None = None,
    min_speedup: float = _DEFAULT_MIN_SPEEDUP,
    evaluator_factory: EvaluatorFactory | None = None,
) -> BenchmarkReport:
    if not 1 <= workers <= 6:
        raise QualificationBenchmarkError("workers must be in [1, 6].")
    if workers == 1:
        raise QualificationBenchmarkError("parallel benchmark requires workers >= 2.")
    if min_speedup <= 0:
        raise QualificationBenchmarkError("min_speedup must be positive.")
    if not exact.source.candidates or exact.source.candidate_batch_digest is None:
        raise QualificationBenchmarkError("benchmark requires a non-empty exact CandidateBatch.")

    config_source = Path(
        qualification_config_path
        if qualification_config_path is not None
        else default_qualification_config_path(default_qualification_root())
    ).expanduser()

    with tempfile.TemporaryDirectory(prefix="hh-semantic-benchmark-probe-") as raw_probe:
        probe_root = validate_qualification_root(raw_probe)
        config = load_qualification_config(probe_root, config_source)
        requested = sample_size if sample_size is not None else config.jit_limit * workers
        if not 2 <= requested <= _MAX_SAMPLE_SIZE:
            raise QualificationBenchmarkError(
                f"sample_size must be in [2, {_MAX_SAMPLE_SIZE}]."
            )
        if requested < config.jit_limit * workers:
            raise QualificationBenchmarkError(
                "sample_size must fill at least one complete parallel worker window."
            )

        pipeline_mtime = datetime.fromtimestamp(config.pipeline_snapshot.stat().st_mtime, tz=UTC)
        pipeline = load_pipeline_snapshot(
            config.pipeline_snapshot,
            now=pipeline_mtime,
            max_age_hours=config.pipeline_snapshot_max_age_hours,
        )
        sample_ids, disposition_counts = representative_sample_ids(
            exact,
            pipeline.records,
            sample_size=requested,
        )

    sequential = _run_sequential(
        exact=exact,
        candidate_ids=sample_ids,
        config=config,
        config_source=config_source,
        repo_root=repo_root,
        replay_now=pipeline_mtime,
        evaluator_factory=evaluator_factory,
    )
    parallel = _run_parallel(
        exact=exact,
        candidate_ids=sample_ids,
        config=config,
        config_source=config_source,
        repo_root=repo_root,
        replay_now=pipeline_mtime,
        workers=workers,
        evaluator_factory=evaluator_factory,
    )

    if sequential.input_count != requested or parallel.input_count != requested:
        raise QualificationBenchmarkError("benchmark lost exact candidate coverage.")
    speedup = sequential.wall_seconds / parallel.wall_seconds
    reduction = (1.0 - parallel.wall_seconds / sequential.wall_seconds) * 100.0
    healthy = all(
        (
            result.failure_markers == 0,
            result.incomplete_attempts == 0,
            result.qualification_artifacts == result.chunks,
        )
        for result in (sequential, parallel)
    )
    # all(tuple[bool, ...]) above yields bool per mode; require every invariant explicitly.
    no_artifact_regression = all(
        result.failure_markers == 0
        and result.incomplete_attempts == 0
        and result.qualification_artifacts == result.chunks
        for result in (sequential, parallel)
    )
    accepted = bool(healthy and no_artifact_regression and speedup >= min_speedup)

    return BenchmarkReport(
        schema_version=1,
        benchmark_kind="EXACT_SAVED_CANDIDATE_BATCH_NO_RETRIEVAL",
        source_operation_id=exact.source.operation_id,
        source_candidate_batch_digest=str(exact.source.candidate_batch_digest),
        source_candidate_count=len(exact.source.candidates),
        replay_as_of=pipeline_mtime.isoformat(),
        pipeline_snapshot_digest=pipeline.digest,
        sample_candidate_count=requested,
        sample_candidate_ids_digest=_ids_digest(sample_ids),
        sample_candidate_ids=sample_ids,
        sample_dispositions=disposition_counts,
        jit_limit=config.jit_limit,
        parallel_workers=workers,
        min_speedup=min_speedup,
        sequential=sequential,
        parallel=parallel,
        speedup=round(speedup, 4),
        wall_clock_reduction_pct=round(reduction, 2),
        accepted=accepted,
    )


def representative_sample_ids(
    exact: ExactCandidateBatch,
    pipeline_records,
    *,
    sample_size: int,
) -> tuple[tuple[str, ...], dict[str, int]]:
    """Choose a deterministic mixed NEW/CHANGED replay sample in production order."""
    if not 2 <= sample_size <= _MAX_SAMPLE_SIZE:
        raise QualificationBenchmarkError("sample_size is outside benchmark bounds.")

    with_history = apply_duplicate_history(exact.source.candidates, pipeline_records)
    eligible = tuple(
        candidate
        for candidate in newest_first(with_history)
        if candidate.duplicate_state is not DuplicateState.EXACT_HISTORY_DUPLICATE
    )
    if len(eligible) < sample_size:
        raise QualificationBenchmarkError(
            f"only {len(eligible)} non-duplicate candidates are available for sample_size={sample_size}."
        )

    disposition_by_id = {item.vacancy_id: item.disposition for item in exact.versions}
    source_dispositions = {item.disposition for item in exact.versions}
    target_changed = sample_size // 2
    target_new = sample_size - target_changed

    selected: set[str] = set()
    for disposition, target in (("CHANGED", target_changed), ("NEW", target_new)):
        matching = [
            candidate.vacancy_id
            for candidate in eligible
            if disposition_by_id.get(candidate.vacancy_id) == disposition
        ]
        selected.update(matching[:target])

    if len(selected) < sample_size:
        for candidate in eligible:
            selected.add(candidate.vacancy_id)
            if len(selected) == sample_size:
                break

    ordered = tuple(candidate.vacancy_id for candidate in eligible if candidate.vacancy_id in selected)
    if len(ordered) != sample_size or len(set(ordered)) != sample_size:
        raise QualificationBenchmarkError("representative sample identity conservation failed.")

    counts = Counter(disposition_by_id.get(vacancy_id, "UNKNOWN") for vacancy_id in ordered)
    if {"NEW", "CHANGED"}.issubset(source_dispositions) and not (
        counts["NEW"] > 0 and counts["CHANGED"] > 0
    ):
        raise QualificationBenchmarkError("mixed source did not produce a mixed benchmark sample.")
    if counts["UNKNOWN"]:
        raise QualificationBenchmarkError("benchmark sample contains unknown source disposition.")
    return ordered, {key: counts[key] for key in sorted(counts)}


def _run_sequential(
    *,
    exact: ExactCandidateBatch,
    candidate_ids: tuple[str, ...],
    config: QualificationConfig,
    config_source: Path,
    repo_root: str | Path | None,
    replay_now: datetime,
    evaluator_factory: EvaluatorFactory | None,
) -> BenchmarkModeResult:
    with tempfile.TemporaryDirectory(prefix="hh-semantic-benchmark-sequential-") as raw_root:
        qroot = validate_qualification_root(raw_root)
        results = []
        started = time.perf_counter()
        for start in range(0, len(candidate_ids), config.jit_limit):
            ids = candidate_ids[start : start + config.jit_limit]
            evaluator = evaluator_factory(config) if evaluator_factory is not None else None
            results.append(
                qualify_candidate_chunk(
                    source=exact.source,
                    candidate_ids=ids,
                    qualification_root=qroot,
                    config_path=config_source,
                    repo_root=repo_root,
                    now=replay_now,
                    semantic_evaluator=evaluator,
                )
            )
        elapsed = max(time.perf_counter() - started, 1e-9)
        return _mode_result("sequential", elapsed, qroot, results)


def _run_parallel(
    *,
    exact: ExactCandidateBatch,
    candidate_ids: tuple[str, ...],
    config: QualificationConfig,
    config_source: Path,
    repo_root: str | Path | None,
    replay_now: datetime,
    workers: int,
    evaluator_factory: EvaluatorFactory | None,
) -> BenchmarkModeResult:
    with tempfile.TemporaryDirectory(prefix="hh-semantic-benchmark-parallel-") as raw_root:
        qroot = validate_qualification_root(raw_root)
        results = []
        offset = 0
        started = time.perf_counter()
        while offset < len(candidate_ids):
            plans = plan_semantic_window(
                candidate_ids[offset:],
                chunk_limit=config.jit_limit,
                workers=workers,
            )
            prepared = tuple(
                prepare_parallel_candidate_chunk(
                    source=exact.source,
                    candidate_ids=plan.candidate_ids,
                    qualification_root=qroot,
                    config_path=config_source,
                    repo_root=repo_root,
                    now=replay_now,
                )
                for plan in plans
            )

            def evaluate(plan):
                evaluator = evaluator_factory(config) if evaluator_factory is not None else None
                return evaluate_parallel_candidate_chunk(
                    prepared[plan.index],
                    semantic_evaluator=evaluator,
                )

            evaluated = evaluate_semantic_window(plans, workers=workers, evaluate=evaluate)
            for item in evaluated:
                results.append(
                    persist_parallel_candidate_chunk(
                        item,
                        config_path=config_source,
                        repo_root=repo_root,
                    )
                )
            offset += sum(len(plan.candidate_ids) for plan in plans)

        elapsed = max(time.perf_counter() - started, 1e-9)
        return _mode_result("parallel", elapsed, qroot, results)


def _mode_result(mode: str, elapsed: float, qroot: Path, results) -> BenchmarkModeResult:
    runs_root = qroot / "runs"
    run_dirs = tuple(
        child for child in runs_root.iterdir() if child.is_dir()
    ) if runs_root.exists() else ()
    completed = sum((child / "qualification.json").is_file() for child in run_dirs)
    failures = sum((child / "process_failure.json").is_file() for child in run_dirs)
    incomplete = len(run_dirs) - completed - failures
    return BenchmarkModeResult(
        mode=mode,
        wall_seconds=round(elapsed, 4),
        chunks=len(results),
        input_count=sum(int(result.counts.get("input", 0)) for result in results),
        semantic_evaluated=sum(
            int(result.counts.get("semantic_evaluated", 0)) for result in results
        ),
        qualification_artifacts=completed,
        failure_markers=failures,
        incomplete_attempts=max(0, incomplete),
        adapter_refs=tuple(sorted({str(result.adapter_ref) for result in results if result.adapter_ref})),
        model_refs=tuple(sorted({str(result.model_ref) for result in results if result.model_ref})),
    )


def _ids_digest(candidate_ids: tuple[str, ...]) -> str:
    raw = ("\n".join(candidate_ids) + "\n").encode("utf-8")
    return "sha256:" + hashlib.sha256(raw).hexdigest()
