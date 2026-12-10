from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import tempfile
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from hh_retrieval.qualification_cohort import load_candidate_batch_by_operation
from hh_retrieval.qualification_config import (
    default_qualification_config_path,
    load_qualification_config,
)
from hh_retrieval.qualification_inputs import (
    apply_duplicate_history,
    load_pipeline_snapshot,
    newest_first,
)
from hh_retrieval.qualification_models import DuplicateState
from hh_retrieval.qualification_parallel import evaluate_semantic_window, plan_semantic_window
from hh_retrieval.qualification_parallel_process import (
    evaluate_parallel_candidate_chunk,
    persist_parallel_candidate_chunk,
    prepare_parallel_candidate_chunk,
)
from hh_retrieval.qualification_reconcile import reconcile_candidate_batch
from hh_retrieval.qualification_state import default_qualification_root, validate_qualification_root

WORKERS = 6
JIT_LIMIT = 20
WINDOW_SIZE = WORKERS * JIT_LIMIT
SUSTAINED_SAMPLE_SIZE = WINDOW_SIZE * 2


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run exactly two full six-worker semantic windows against one saved CandidateBatch. "
            "The saved HH/operator and production qualification roots are read-only; all stress "
            "qualification attempts are written only to a temporary root."
        )
    )
    parser.add_argument("--expected-head", required=True)
    parser.add_argument("--operation-id", required=True)
    parser.add_argument("--operator-root")
    parser.add_argument("--qualification-config")
    parser.add_argument("--repo-root", default=str(_repo_root()))
    return parser


def _git_head(repo_root: Path) -> str:
    completed = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repo_root,
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()


def _tree_digest(root: Path) -> str:
    if not root.exists() or not root.is_dir():
        raise ValueError(f"production qualification root is missing: {root}")
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*"), key=lambda item: item.as_posix()):
        if path.is_symlink():
            raise ValueError(f"production qualification tree contains symlink: {path}")
        if not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        raw = path.read_bytes()
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(str(len(raw)).encode("ascii"))
        digest.update(b"\0")
        digest.update(hashlib.sha256(raw).digest())
        digest.update(b"\n")
    return "sha256:" + digest.hexdigest()


def _sample_ids(exact, pipeline_records) -> tuple[tuple[str, ...], dict[str, int]]:
    with_history = apply_duplicate_history(exact.source.candidates, pipeline_records)
    eligible = tuple(
        candidate
        for candidate in newest_first(with_history)
        if candidate.duplicate_state is not DuplicateState.EXACT_HISTORY_DUPLICATE
    )
    if len(eligible) < SUSTAINED_SAMPLE_SIZE:
        raise ValueError(
            "saved CandidateBatch does not contain 240 non-history-duplicate candidates "
            "for two full six-worker windows."
        )

    disposition_by_id = {item.vacancy_id: item.disposition for item in exact.versions}
    selected: set[str] = set()
    for disposition in ("CHANGED", "NEW"):
        matching = [
            candidate.vacancy_id
            for candidate in eligible
            if disposition_by_id.get(candidate.vacancy_id) == disposition
        ]
        selected.update(matching[: SUSTAINED_SAMPLE_SIZE // 2])

    if len(selected) < SUSTAINED_SAMPLE_SIZE:
        for candidate in eligible:
            selected.add(candidate.vacancy_id)
            if len(selected) == SUSTAINED_SAMPLE_SIZE:
                break

    ordered = tuple(
        candidate.vacancy_id for candidate in eligible if candidate.vacancy_id in selected
    )
    if len(ordered) != SUSTAINED_SAMPLE_SIZE or len(set(ordered)) != SUSTAINED_SAMPLE_SIZE:
        raise ValueError("sustained stress sample identity conservation failed.")

    counts = Counter(disposition_by_id.get(vacancy_id, "UNKNOWN") for vacancy_id in ordered)
    if counts["UNKNOWN"]:
        raise ValueError("sustained stress sample contains unknown source disposition.")
    if not counts["NEW"] or not counts["CHANGED"]:
        raise ValueError("sustained stress requires a natural mixed NEW/CHANGED saved sample.")
    return ordered, {key: counts[key] for key in sorted(counts)}


def _ids_digest(candidate_ids: tuple[str, ...]) -> str:
    raw = ("\n".join(candidate_ids) + "\n").encode("utf-8")
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def _attempt_counts(qroot: Path) -> dict[str, int]:
    runs_root = qroot / "runs"
    run_dirs = (
        tuple(child for child in runs_root.iterdir() if child.is_dir())
        if runs_root.exists()
        else ()
    )
    completed = sum((child / "qualification.json").is_file() for child in run_dirs)
    failures = sum((child / "process_failure.json").is_file() for child in run_dirs)
    incomplete = len(run_dirs) - completed - failures
    return {
        "attempts": len(run_dirs),
        "qualification_artifacts": completed,
        "failure_markers": failures,
        "incomplete_attempts": max(0, incomplete),
    }


def _coverage_state(cohort: dict[str, object]) -> dict[str, str]:
    rows = cohort.get("candidate_versions")
    if not isinstance(rows, list):
        raise ValueError("reconciliation candidate_versions are invalid.")
    output: dict[str, str] = {}
    for item in rows:
        if not isinstance(item, dict):
            raise ValueError("reconciliation candidate version is invalid.")
        vacancy_id = item.get("vacancy_id")
        state = item.get("coverage_state")
        if not isinstance(vacancy_id, str) or not isinstance(state, str):
            raise ValueError("reconciliation coverage identity is invalid.")
        output[vacancy_id] = state
    return output


def _run_window(
    *,
    exact,
    candidate_ids: tuple[str, ...],
    qroot: Path,
    config_source: Path,
    repo_root: Path,
    replay_now: datetime,
) -> tuple[dict[str, object], tuple[str, ...]]:
    plans = plan_semantic_window(candidate_ids, chunk_limit=JIT_LIMIT, workers=WORKERS)
    if len(plans) != WORKERS or any(len(plan.candidate_ids) != JIT_LIMIT for plan in plans):
        raise ValueError("stress window is not a full 6 x 20 window.")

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

    started = time.perf_counter()
    evaluated = evaluate_semantic_window(
        plans,
        workers=WORKERS,
        evaluate=lambda plan: evaluate_parallel_candidate_chunk(prepared[plan.index]),
    )

    qualification_ids: list[str] = []
    semantic_evaluated = 0
    persisted_ids: list[str] = []
    for plan, item in zip(plans, evaluated, strict=True):
        if tuple(candidate.vacancy_id for candidate in item.prepared.selected) != plan.candidate_ids:
            raise ValueError("evaluated semantic chunk lost deterministic plan identity.")
        result = persist_parallel_candidate_chunk(
            item,
            config_path=config_source,
            repo_root=repo_root,
        )
        if result.qualification_id is None:
            raise ValueError("persisted stress chunk is missing qualification identity.")
        qualification_ids.append(result.qualification_id)
        semantic_evaluated += int(result.counts.get("semantic_evaluated", 0))
        persisted_ids.extend(plan.candidate_ids)

        cohort = reconcile_candidate_batch(exact, qroot)
        if cohort is None:
            raise ValueError("reconciliation lost the exact CandidateBatch.")
        coverage = _coverage_state(cohort)
        if any(coverage.get(vacancy_id) != "SEMANTIC_COMPLETED" for vacancy_id in persisted_ids):
            raise ValueError("persisted stress chunk did not survive immediate reconciliation.")

    elapsed = max(time.perf_counter() - started, 1e-9)
    attempts = _attempt_counts(qroot)
    if attempts["failure_markers"] or attempts["incomplete_attempts"]:
        raise ValueError("stress window produced failure markers or incomplete attempts.")

    return (
        {
            "wall_seconds": round(elapsed, 4),
            "chunks": len(plans),
            "input_count": sum(len(plan.candidate_ids) for plan in plans),
            "semantic_evaluated": semantic_evaluated,
            "qualification_ids": qualification_ids,
            **attempts,
        },
        tuple(persisted_ids),
    )


def main() -> int:
    args = _parser().parse_args()
    repo_root = Path(args.repo_root).expanduser().resolve(strict=True)
    actual_head = _git_head(repo_root)
    if actual_head != args.expected_head:
        raise ValueError(
            f"exact-head mismatch: expected {args.expected_head}, actual {actual_head}"
        )

    production_qroot = default_qualification_root().expanduser()
    config_source = Path(
        args.qualification_config
        if args.qualification_config is not None
        else default_qualification_config_path(production_qroot)
    ).expanduser()
    production_digest_before = _tree_digest(production_qroot)

    exact = load_candidate_batch_by_operation(args.operator_root, args.operation_id)
    if exact.source.candidate_batch_digest is None:
        raise ValueError("saved CandidateBatch digest is missing.")

    with tempfile.TemporaryDirectory(prefix="hh-workers6-sustained-stress-") as raw_root:
        qroot = validate_qualification_root(raw_root)
        if qroot == production_qroot.resolve(strict=True):
            raise ValueError("temporary stress root unexpectedly equals production qualification root.")

        config = load_qualification_config(qroot, config_source)
        if config.jit_limit != JIT_LIMIT:
            raise ValueError(f"expected jit_limit=20, got {config.jit_limit}")

        pipeline_mtime = datetime.fromtimestamp(config.pipeline_snapshot.stat().st_mtime, tz=UTC)
        pipeline = load_pipeline_snapshot(
            config.pipeline_snapshot,
            now=pipeline_mtime,
            max_age_hours=config.pipeline_snapshot_max_age_hours,
        )
        sample_ids, dispositions = _sample_ids(exact, pipeline.records)

        total_started = time.perf_counter()
        first_report, first_persisted = _run_window(
            exact=exact,
            candidate_ids=sample_ids[:WINDOW_SIZE],
            qroot=qroot,
            config_source=config_source,
            repo_root=repo_root,
            replay_now=pipeline_mtime,
        )
        if first_persisted != sample_ids[:WINDOW_SIZE]:
            raise ValueError("first stress window persistence order drifted.")

        first_cohort = reconcile_candidate_batch(exact, qroot)
        if first_cohort is None:
            raise ValueError("first-window reconciliation is missing.")
        first_coverage = _coverage_state(first_cohort)
        recovery_pending = tuple(
            vacancy_id
            for vacancy_id in sample_ids
            if first_coverage.get(vacancy_id) == "PENDING"
        )
        if recovery_pending != sample_ids[WINDOW_SIZE:]:
            raise ValueError("recovery replan did not reproduce the exact second-window pending tail.")
        if any(
            first_coverage.get(vacancy_id) != "SEMANTIC_COMPLETED"
            for vacancy_id in sample_ids[:WINDOW_SIZE]
        ):
            raise ValueError("first-window completed coverage regressed before recovery.")

        second_report, second_persisted = _run_window(
            exact=exact,
            candidate_ids=recovery_pending,
            qroot=qroot,
            config_source=config_source,
            repo_root=repo_root,
            replay_now=pipeline_mtime,
        )
        if second_persisted != sample_ids[WINDOW_SIZE:]:
            raise ValueError("second stress window persistence order drifted.")

        total_elapsed = max(time.perf_counter() - total_started, 1e-9)
        final_cohort = reconcile_candidate_batch(exact, qroot)
        if final_cohort is None:
            raise ValueError("final sustained-stress reconciliation is missing.")
        final_coverage = _coverage_state(final_cohort)
        completed_target = tuple(
            vacancy_id
            for vacancy_id in sample_ids
            if final_coverage.get(vacancy_id) == "SEMANTIC_COMPLETED"
        )
        refs = final_cohort.get("qualification_refs")
        if not isinstance(refs, list):
            raise ValueError("final qualification_refs are invalid.")

        attempts = _attempt_counts(qroot)
        exact_coverage = completed_target == sample_ids
        unique_refs = len(refs) == len(set(refs)) == 12
        integrity_pass = bool(
            exact_coverage
            and unique_refs
            and attempts["qualification_artifacts"] == 12
            and attempts["failure_markers"] == 0
            and attempts["incomplete_attempts"] == 0
        )

    production_digest_after = _tree_digest(production_qroot)
    production_unchanged = production_digest_before == production_digest_after
    integrity_pass = integrity_pass and production_unchanged

    payload = {
        "schema_version": 1,
        "stress_kind": "EXACT_SAVED_CANDIDATE_BATCH_WORKERS6_TWO_FULL_WINDOWS_NO_RETRIEVAL",
        "expected_head": args.expected_head,
        "actual_head": actual_head,
        "source_operation_id": exact.source.operation_id,
        "source_candidate_batch_digest": str(exact.source.candidate_batch_digest),
        "source_candidate_count": len(exact.source.candidates),
        "sample_candidate_count": len(sample_ids),
        "sample_candidate_ids_digest": _ids_digest(sample_ids),
        "sample_dispositions": dispositions,
        "workers": WORKERS,
        "jit_limit": config.jit_limit,
        "effective_local_config_semantic_workers": config.semantic_workers,
        "pipeline_replay_as_of": pipeline_mtime.isoformat(),
        "pipeline_snapshot_digest": pipeline.digest,
        "windows": [first_report, second_report],
        "total_wall_seconds": round(total_elapsed, 4),
        "exact_coverage": len(completed_target),
        "qualification_refs": len(refs),
        "qualification_refs_unique": unique_refs,
        "failure_markers": attempts["failure_markers"],
        "incomplete_attempts": attempts["incomplete_attempts"],
        "recovery_replanned_exact_pending": True,
        "production_qualification_tree_digest_before": production_digest_before,
        "production_qualification_tree_digest_after": production_digest_after,
        "production_qualification_tree_unchanged": production_unchanged,
        "integrity_pass": integrity_pass,
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if integrity_pass else 3


if __name__ == "__main__":
    raise SystemExit(main())
