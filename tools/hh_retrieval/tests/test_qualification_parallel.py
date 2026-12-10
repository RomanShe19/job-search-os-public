from __future__ import annotations

import threading
import time

import pytest

from hh_retrieval.qualification_parallel import (
    ParallelSemanticError,
    evaluate_semantic_window,
    plan_semantic_window,
)


def test_plan_semantic_window_preserves_order_and_bounds() -> None:
    ids = tuple(str(index) for index in range(1, 51))
    plans = plan_semantic_window(ids, chunk_limit=20, workers=2)

    assert [plan.index for plan in plans] == [0, 1]
    assert plans[0].candidate_ids == ids[:20]
    assert plans[1].candidate_ids == ids[20:40]
    assert sum(len(plan.candidate_ids) for plan in plans) == 40
    assert all(len(plan.candidate_ids) <= 20 for plan in plans)


def test_plan_semantic_window_workers_one_matches_sequential_first_chunk() -> None:
    ids = ("1", "2", "3")
    plans = plan_semantic_window(ids, chunk_limit=2, workers=1)
    assert tuple(plan.candidate_ids for plan in plans) == (("1", "2"),)


def test_plan_semantic_window_supports_full_six_worker_window() -> None:
    ids = tuple(str(index) for index in range(1, 121))
    plans = plan_semantic_window(ids, chunk_limit=20, workers=6)

    assert tuple(plan.index for plan in plans) == tuple(range(6))
    assert tuple(candidate for plan in plans for candidate in plan.candidate_ids) == ids
    assert all(len(plan.candidate_ids) == 20 for plan in plans)


def test_evaluate_window_is_concurrent_but_returns_plan_order() -> None:
    plans = plan_semantic_window(("1", "2"), chunk_limit=1, workers=2)
    both_started = threading.Barrier(2)

    def evaluate(plan):
        both_started.wait(timeout=1.0)
        if plan.index == 0:
            time.sleep(0.05)
        return f"result-{plan.index}"

    started = time.monotonic()
    results = evaluate_semantic_window(plans, workers=2, evaluate=evaluate)
    elapsed = time.monotonic() - started

    assert results == ("result-0", "result-1")
    assert elapsed < 0.5


def test_evaluate_full_six_worker_window_is_concurrent_and_ordered() -> None:
    plans = plan_semantic_window(
        tuple(str(index) for index in range(1, 121)),
        chunk_limit=20,
        workers=6,
    )
    all_started = threading.Barrier(6)
    completion_order: list[int] = []
    lock = threading.Lock()

    def evaluate(plan):
        all_started.wait(timeout=2.0)
        if plan.index == 0:
            time.sleep(0.05)
        with lock:
            completion_order.append(plan.index)
        return plan.index

    results = evaluate_semantic_window(plans, workers=6, evaluate=evaluate)

    assert results == tuple(range(6))
    assert set(completion_order) == set(range(6))


def test_evaluate_window_fails_closed_at_deterministic_position() -> None:
    plans = plan_semantic_window(("1", "2", "3"), chunk_limit=1, workers=3)

    def evaluate(plan):
        if plan.index == 1:
            raise RuntimeError("synthetic worker failure")
        return f"ok-{plan.index}"

    with pytest.raises(ParallelSemanticError) as caught:
        evaluate_semantic_window(plans, workers=3, evaluate=evaluate)

    assert caught.value.failed_index == 1
    assert isinstance(caught.value.__cause__, RuntimeError)


@pytest.mark.parametrize(
    ("chunk_limit", "workers"),
    [(0, 1), (21, 1), (20, 0), (20, 7)],
)
def test_planner_rejects_unbounded_configuration(chunk_limit: int, workers: int) -> None:
    with pytest.raises(ValueError):
        plan_semantic_window(("1",), chunk_limit=chunk_limit, workers=workers)


def test_evaluator_rejects_workers_above_production_cap() -> None:
    plans = plan_semantic_window(("1",), chunk_limit=1, workers=1)
    with pytest.raises(ValueError, match=r"\[1, 6\]"):
        evaluate_semantic_window(plans, workers=7, evaluate=lambda plan: plan)


def test_planner_rejects_duplicate_candidate_ids() -> None:
    with pytest.raises(ValueError):
        plan_semantic_window(("1", "1"), chunk_limit=20, workers=2)
