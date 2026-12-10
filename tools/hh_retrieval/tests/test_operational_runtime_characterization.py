from __future__ import annotations

from types import SimpleNamespace

import pytest

import hh_retrieval.phase18_acceptance as acceptance
from hh_retrieval.contracts import FailureKind, QueryCompletion
from hh_retrieval.phase18 import PHASE18_SORTING


PARTITION = acceptance.CanonicalPartition(
    query_id="q-characterization",
    partition_id="moscow",
    base_url=(
        "https://hh.ru/search/vacancy?text=project&area=1&"
        "order_by=publication_time&search_period=30&items_on_page=50"
    ),
    max_page=3,
)


def test_canonical_partition_materialization_is_deterministic_and_complete() -> None:
    first = acceptance.load_canonical_partitions()
    second = acceptance.load_canonical_partitions()

    assert first == second
    assert len(first) == 36
    assert len({(item.query_id, item.partition_id) for item in first}) == len(first)
    assert all(item.base_url.startswith("https://hh.ru/search/vacancy?") for item in first)
    assert all("order_by=publication_time" in item.base_url for item in first)
    assert all("search_period=30" in item.base_url for item in first)
    assert {item.max_page for item in first} == {9}
    assert acceptance.expected_partitions(first) == tuple(
        acceptance.IncrementalPartitionExpectation(
            item.query_id,
            item.partition_id,
            item.max_page,
        )
        for item in first
    )


def test_session_material_boundary_unseals_then_parses_once() -> None:
    raw = "Cookie: session=characterization-only"
    sentinel = object()
    calls: list[str] = []

    from hh_retrieval.operational_runtime import load_session_material

    def fake_parse(value: str):
        calls.append(value)
        return sentinel

    assert load_session_material(unseal=lambda: raw, parse=fake_parse) is sentinel
    assert calls == [raw]


def _install_fake_runtime(monkeypatch, outcomes):
    calls: list[dict[str, object]] = []

    class FakeRunner:
        def __init__(self, *, fetcher, store):
            self._outcomes = list(outcomes)

        def run(self, **kwargs):
            calls.append(kwargs)
            if not self._outcomes:
                raise AssertionError("unexpected extra retrieval attempt")
            return self._outcomes.pop(0)

    monkeypatch.setattr(acceptance, "RetrievalQueryRunner", FakeRunner)
    return calls


def test_transient_resume_reuses_exact_run_and_partition_with_accepted_backoff(
    monkeypatch,
) -> None:
    outcomes = [
        SimpleNamespace(
            completion=QueryCompletion.INCOMPLETE,
            failure=FailureKind.TRANSPORT_HTTP_FAILED,
        ),
        SimpleNamespace(
            completion=QueryCompletion.INCOMPLETE,
            failure=FailureKind.TRANSPORT_HTTP_FAILED,
        ),
        SimpleNamespace(completion=QueryCompletion.COMPLETE, failure=None),
    ]
    calls = _install_fake_runtime(monkeypatch, outcomes)
    sleeps: list[float] = []
    monkeypatch.setattr(acceptance.time, "sleep", sleeps.append)

    acceptance._run_retrieval(
        object(),
        (PARTITION,),
        run_id="run-characterization",
        scope_revision="scope-characterization",
        window=None,
    )

    assert len(calls) == 3
    assert sleeps == [4.0, 8.0]
    assert {call["run_id"] for call in calls} == {"run-characterization"}
    assert {call["scope_revision"] for call in calls} == {"scope-characterization"}
    assert {call["query_id"] for call in calls} == {PARTITION.query_id}
    assert {call["partition_id"] for call in calls} == {PARTITION.partition_id}
    assert {call["sorting"] for call in calls} == {PHASE18_SORTING}
    assert {call["max_page"] for call in calls} == {PARTITION.max_page}


@pytest.mark.parametrize(
    "failure",
    [
        FailureKind.SESSION_EXPIRED,
        FailureKind.SESSION_INVALID,
        FailureKind.SESSION_CHALLENGED,
        FailureKind.RATE_LIMITED,
        FailureKind.PARSE_DRIFT,
        FailureKind.CONVERGENCE_FAILED,
    ],
)
def test_non_transient_failures_are_not_retried(monkeypatch, failure: FailureKind) -> None:
    calls = _install_fake_runtime(
        monkeypatch,
        [SimpleNamespace(completion=QueryCompletion.INCOMPLETE, failure=failure)],
    )
    sleeps: list[float] = []
    monkeypatch.setattr(acceptance.time, "sleep", sleeps.append)

    with pytest.raises(acceptance.Phase18AcceptanceError, match=failure.value):
        acceptance._run_retrieval(
            object(),
            (PARTITION,),
            run_id="run-characterization",
            scope_revision="scope-characterization",
            window=None,
        )

    assert len(calls) == 1
    assert sleeps == []
