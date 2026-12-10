from __future__ import annotations

from types import SimpleNamespace

import pytest

import hh_retrieval.phase18_acceptance as acceptance
from hh_retrieval.contracts import FailureKind, QueryCompletion


PARTITION = acceptance.CanonicalPartition(
    query_id="q-a",
    partition_id="moscow",
    base_url=(
        "https://hh.ru/search/vacancy?text=project&area=1&"
        "order_by=publication_time&search_period=30&items_on_page=50"
    ),
    max_page=0,
)


def _install_fake_runner(monkeypatch, outcomes):
    calls = []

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


def test_run_retrieval_resumes_transient_partition_failures_with_bounded_backoff(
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
    calls = _install_fake_runner(monkeypatch, outcomes)
    sleeps = []
    monkeypatch.setattr(acceptance.time, "sleep", sleeps.append)

    acceptance._run_retrieval(
        object(),
        (PARTITION,),
        run_id="run-001",
        scope_revision="scope-001",
        window=None,
    )

    assert len(calls) == 3
    assert sleeps == [4.0, 8.0]
    assert all(call["query_id"] == "q-a" for call in calls)
    assert all(call["partition_id"] == "moscow" for call in calls)


def test_run_retrieval_does_not_retry_session_or_protection_failure(monkeypatch) -> None:
    outcomes = [
        SimpleNamespace(
            completion=QueryCompletion.INCOMPLETE,
            failure=FailureKind.SESSION_CHALLENGED,
        ),
    ]
    calls = _install_fake_runner(monkeypatch, outcomes)
    sleeps = []
    monkeypatch.setattr(acceptance.time, "sleep", sleeps.append)

    with pytest.raises(acceptance.Phase18AcceptanceError, match="SESSION_CHALLENGED"):
        acceptance._run_retrieval(
            object(),
            (PARTITION,),
            run_id="run-001",
            scope_revision="scope-001",
            window=None,
        )

    assert len(calls) == 1
    assert sleeps == []
