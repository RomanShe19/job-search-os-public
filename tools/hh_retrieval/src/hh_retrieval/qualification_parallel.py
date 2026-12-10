from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable, Sequence, TypeVar

T = TypeVar("T")

_MAX_WINDOW_WORKERS = 6


class ParallelSemanticError(RuntimeError):
    def __init__(self, failed_index: int, cause: Exception) -> None:
        super().__init__("Parallel semantic evaluation failed closed.")
        self.failed_index = failed_index
        self.__cause__ = cause


@dataclass(frozen=True, slots=True)
class PlannedSemanticChunk:
    index: int
    candidate_ids: tuple[str, ...]


def plan_semantic_window(
    pending_ids: Sequence[str],
    *,
    chunk_limit: int,
    workers: int,
) -> tuple[PlannedSemanticChunk, ...]:
    """Plan at most one bounded worker window without reordering candidate IDs."""
    if isinstance(chunk_limit, bool) or not isinstance(chunk_limit, int) or not 1 <= chunk_limit <= 20:
        raise ValueError("chunk_limit must be in [1, 20].")
    if (
        isinstance(workers, bool)
        or not isinstance(workers, int)
        or not 1 <= workers <= _MAX_WINDOW_WORKERS
    ):
        raise ValueError(f"workers must be in [1, {_MAX_WINDOW_WORKERS}].")
    ids = tuple(pending_ids)
    if len(set(ids)) != len(ids) or any(not isinstance(item, str) or not item for item in ids):
        raise ValueError("pending_ids must be unique non-empty strings.")
    planned: list[PlannedSemanticChunk] = []
    for index, start in enumerate(range(0, min(len(ids), chunk_limit * workers), chunk_limit)):
        planned.append(
            PlannedSemanticChunk(
                index=index,
                candidate_ids=ids[start : start + chunk_limit],
            )
        )
    return tuple(planned)


def evaluate_semantic_window(
    plans: Sequence[PlannedSemanticChunk],
    *,
    workers: int,
    evaluate: Callable[[PlannedSemanticChunk], T],
) -> tuple[T, ...]:
    """Evaluate one window concurrently and return only deterministic plan-order results.

    A worker exception fails the window closed. Callers own persistence and must not persist
    results after ``failed_index``. This helper performs no writes and owns no runtime state.
    """
    if (
        isinstance(workers, bool)
        or not isinstance(workers, int)
        or not 1 <= workers <= _MAX_WINDOW_WORKERS
    ):
        raise ValueError(f"workers must be in [1, {_MAX_WINDOW_WORKERS}].")
    ordered = tuple(plans)
    if tuple(plan.index for plan in ordered) != tuple(range(len(ordered))):
        raise ValueError("plans must have contiguous deterministic indexes.")
    if not ordered:
        return ()

    pool_size = min(workers, len(ordered))
    with ThreadPoolExecutor(max_workers=pool_size, thread_name_prefix="hh-semantic") as executor:
        futures: list[Future[T]] = [executor.submit(evaluate, plan) for plan in ordered]
        results: list[T] = []
        for plan, future in zip(ordered, futures, strict=True):
            try:
                results.append(future.result())
            except Exception as exc:
                for later in futures[plan.index + 1 :]:
                    later.cancel()
                raise ParallelSemanticError(plan.index, exc) from exc
    return tuple(results)
