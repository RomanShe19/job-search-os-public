from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from hh_retrieval.contracts import (
    FailureKind,
    PageCompletion,
    ParsedSearchPage,
    QueryCompletion,
    RawVacancyCard,
    SearchRequest,
)
from hh_retrieval.phase3 import TransportAFetchOutcome, build_page_url
from hh_retrieval.phase5 import (
    FingerprintMismatch,
    ObservationConflictError,
    RetrievalQueryRunner,
    SQLiteRetrievalStore,
    StoreIntegrityError,
    compute_query_fingerprint,
)

BASE_URL = "https://hh.ru/vacancies/project_manager?area=1&order_by=publication_time"
T0 = datetime(2026, 8, 21, 12, 0, tzinfo=timezone.utc)


class QueueFetcher:
    def __init__(self, outcomes: list[tuple[tuple[RawVacancyCard, ...], FailureKind | None]]) -> None:
        self.outcomes = list(outcomes)
        self.requests: list[SearchRequest] = []

    def fetch(self, request: SearchRequest) -> TransportAFetchOutcome:
        self.requests.append(request)
        if not self.outcomes:
            raise AssertionError("unexpected fetch")
        cards, failure = self.outcomes.pop(0)
        page = ParsedSearchPage(
            request=request,
            cards=cards if failure is None else (),
            completion=PageCompletion.OK if failure is None else PageCompletion.FAILED,
            failure=failure,
        )
        return TransportAFetchOutcome(page=page, attempts=1)


class FixedClock:
    def __init__(self, start: datetime = T0) -> None:
        self.value = start

    def __call__(self) -> datetime:
        current = self.value
        self.value += timedelta(seconds=1)
        return current


def card(
    vacancy_id: str,
    *,
    retrieved_at: datetime = T0,
    title: str | None = None,
    company_id: str | None = "42",
    salary: str | None = "100000",
) -> RawVacancyCard:
    return RawVacancyCard(
        vacancy_id=vacancy_id,
        title=title or f"PM {vacancy_id}",
        company_name="Example",
        company_id=company_id,
        area="Москва",
        exact_url=f"https://hh.ru/vacancy/{vacancy_id}",
        work_format="ON_SITE",
        salary=salary,
        published_at=T0 - timedelta(hours=1),
        updated_at=None,
        retrieved_at=retrieved_at,
        source_query_ids=("q1",),
        transport="transport_a",
    )


def runner(tmp_path: Path, fetcher: QueueFetcher) -> tuple[RetrievalQueryRunner, SQLiteRetrievalStore]:
    store = SQLiteRetrievalStore(tmp_path / "phase5.sqlite3")
    return RetrievalQueryRunner(fetcher=fetcher, store=store, clock=FixedClock()), store


def run_kwargs(**overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        "run_id": "run1",
        "scope_revision": "scope-v1",
        "query_id": "q1",
        "partition_id": "moscow",
        "base_url": BASE_URL,
        "sorting": "publication_time_desc",
        "max_page": 2,
    }
    values.update(overrides)
    return values


def test_interrupted_synthetic_run_resumes_from_last_completed_page(tmp_path: Path) -> None:
    first_fetcher = QueueFetcher(
        [
            ((card("1"), card("2")), None),
            ((), FailureKind.TRANSPORT_HTTP_FAILED),
        ]
    )
    first_runner, store = runner(tmp_path, first_fetcher)

    first = first_runner.run(**run_kwargs())

    assert first.completion is QueryCompletion.INCOMPLETE
    assert first.failure is FailureKind.TRANSPORT_HTTP_FAILED
    assert first.last_completed_page == 0
    assert first.pages_fetched == (0,)
    assert first.seen_id_count == 2
    assert [request.page_index for request in first_fetcher.requests] == [0, 1]

    second_fetcher = QueueFetcher(
        [
            ((card("3", retrieved_at=T0 + timedelta(seconds=3)),), None),
            ((card("4", retrieved_at=T0 + timedelta(seconds=4)),), None),
        ]
    )
    resumed = RetrievalQueryRunner(
        fetcher=second_fetcher,
        store=store,
        clock=FixedClock(T0 + timedelta(minutes=1)),
    )

    second = resumed.run(**run_kwargs())

    assert second.completion is QueryCompletion.COMPLETE
    assert second.failure is None
    assert second.resumed_from_page == 1
    assert second.last_completed_page == 2
    assert second.pages_fetched == (1, 2)
    assert second.seen_id_count == 4
    assert [request.page_index for request in second_fetcher.requests] == [1, 2]
    assert store.observation_count(run_id="run1", query_id="q1", partition_id="moscow") == 4


def test_scope_change_invalidates_existing_snapshot_before_fetch(tmp_path: Path) -> None:
    first_fetcher = QueueFetcher([((card("1"),), None)])
    first_runner, store = runner(tmp_path, first_fetcher)
    first_runner.run(**run_kwargs(max_page=0))

    second_fetcher = QueueFetcher([((card("2"),), None)])
    second_runner = RetrievalQueryRunner(fetcher=second_fetcher, store=store, clock=FixedClock())

    with pytest.raises(FingerprintMismatch):
        second_runner.run(**run_kwargs(scope_revision="scope-v2", max_page=0))

    assert second_fetcher.requests == []


def test_sorting_change_invalidates_resume(tmp_path: Path) -> None:
    first_fetcher = QueueFetcher([((card("1"),), None)])
    first_runner, store = runner(tmp_path, first_fetcher)
    first_runner.run(**run_kwargs(max_page=0))

    second_fetcher = QueueFetcher([((card("2"),), None)])
    second_runner = RetrievalQueryRunner(fetcher=second_fetcher, store=store, clock=FixedClock())

    with pytest.raises(FingerprintMismatch):
        second_runner.run(**run_kwargs(sorting="relevance", max_page=0))

    assert second_fetcher.requests == []


def test_current_record_is_wholesale_latest_snapshot_not_cross_snapshot_merge(tmp_path: Path) -> None:
    first_fetcher = QueueFetcher([((card("10", company_id="42", salary="100000"),), None)])
    first_runner, store = runner(tmp_path, first_fetcher)
    first_runner.run(**run_kwargs(run_id="snapshot-a", max_page=0))

    second_card = card(
        "10",
        retrieved_at=T0 + timedelta(hours=1),
        company_id=None,
        salary=None,
    )
    second_fetcher = QueueFetcher([((second_card,), None)])
    second_runner = RetrievalQueryRunner(
        fetcher=second_fetcher,
        store=store,
        clock=FixedClock(T0 + timedelta(hours=1)),
    )
    second_runner.run(**run_kwargs(run_id="snapshot-b", max_page=0))

    current = store.current("10")
    assert current is not None
    assert current.company_id is None
    assert current.salary is None
    assert current.retrieved_at == T0 + timedelta(hours=1)
    assert store.observation_count(query_id="q1", partition_id="moscow") == 2


def test_duplicate_vacancy_across_pages_is_stably_deduplicated(tmp_path: Path) -> None:
    same_later = card("1", retrieved_at=T0 + timedelta(seconds=10))
    fetcher = QueueFetcher(
        [
            ((card("1"),), None),
            ((same_later,), None),
        ]
    )
    query_runner, store = runner(tmp_path, fetcher)

    result = query_runner.run(**run_kwargs(max_page=1))

    assert result.completion is QueryCompletion.COMPLETE
    assert result.seen_id_count == 1
    assert store.observation_count(run_id="run1", query_id="q1", partition_id="moscow") == 1
    assert store.seen_ids(run_id="run1", query_id="q1", partition_id="moscow") == ("1",)


def test_conflicting_duplicate_rolls_back_whole_page_and_checkpoint(tmp_path: Path) -> None:
    first_fetcher = QueueFetcher(
        [
            ((card("1"),), None),
            ((), FailureKind.TRANSPORT_HTTP_FAILED),
        ]
    )
    query_runner, store = runner(tmp_path, first_fetcher)
    first = query_runner.run(**run_kwargs(max_page=1))
    assert first.completion is QueryCompletion.INCOMPLETE
    assert first.last_completed_page == 0

    conflict = card("1", retrieved_at=T0 + timedelta(seconds=5), title="Mutated title")
    second_fetcher = QueueFetcher([((card("2"), conflict), None)])
    resumed = RetrievalQueryRunner(fetcher=second_fetcher, store=store, clock=FixedClock())

    with pytest.raises(ObservationConflictError):
        resumed.run(**run_kwargs(max_page=1))

    checkpoint = store.load_checkpoint(run_id="run1", query_id="q1", partition_id="moscow")
    assert checkpoint is not None
    assert checkpoint.last_completed_page == 0
    assert store.observation_count(run_id="run1", query_id="q1", partition_id="moscow") == 1
    assert store.current("2") is None


def test_observation_rows_are_database_immutable(tmp_path: Path) -> None:
    fetcher = QueueFetcher([((card("1"),), None)])
    query_runner, store = runner(tmp_path, fetcher)
    query_runner.run(**run_kwargs(max_page=0))

    with sqlite3.connect(store.path) as connection:
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            connection.execute("UPDATE observations SET title = 'changed'")
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            connection.execute("DELETE FROM observations")


def test_checkpoint_detects_seen_id_state_tampering(tmp_path: Path) -> None:
    fetcher = QueueFetcher([((card("1"),), None)])
    query_runner, store = runner(tmp_path, fetcher)
    query_runner.run(**run_kwargs(max_page=0))

    with sqlite3.connect(store.path) as connection:
        connection.execute(
            "UPDATE checkpoints SET seen_ids_ref = ? WHERE run_id = ?",
            ("sha256:" + "0" * 64, "run1"),
        )

    with pytest.raises(StoreIntegrityError, match="seen-ID"):
        store.load_checkpoint(run_id="run1", query_id="q1", partition_id="moscow")


def test_fingerprint_is_stable_for_query_parameter_order_and_strips_page() -> None:
    first = compute_query_fingerprint(
        scope_revision="scope-v1",
        query_id="q1",
        partition_id="moscow",
        base_url="https://hh.ru/search/vacancy?area=1&text=PM&page=9",
        sorting="publication_time_desc",
        max_page=2,
    )
    second = compute_query_fingerprint(
        scope_revision="scope-v1",
        query_id="q1",
        partition_id="moscow",
        base_url="https://hh.ru/search/vacancy?text=PM&area=1",
        sorting="publication_time_desc",
        max_page=2,
    )
    changed = compute_query_fingerprint(
        scope_revision="scope-v1",
        query_id="q1",
        partition_id="moscow",
        base_url="https://hh.ru/search/vacancy?text=PM&area=2",
        sorting="publication_time_desc",
        max_page=2,
    )

    assert first == second
    assert changed != first


def test_completed_resume_performs_no_network(tmp_path: Path) -> None:
    fetcher = QueueFetcher([((card("1"),), None)])
    query_runner, store = runner(tmp_path, fetcher)
    query_runner.run(**run_kwargs(max_page=0))

    no_calls_fetcher = QueueFetcher([])
    resumed = RetrievalQueryRunner(fetcher=no_calls_fetcher, store=store, clock=FixedClock())
    result = resumed.run(**run_kwargs(max_page=0))

    assert result.completion is QueryCompletion.COMPLETE
    assert result.pages_fetched == ()
    assert no_calls_fetcher.requests == []


def test_runner_uses_phase3_page_url_builder_for_contiguous_pages(tmp_path: Path) -> None:
    fetcher = QueueFetcher([((card("1"),), None), ((card("2"),), None)])
    query_runner, _store = runner(tmp_path, fetcher)
    query_runner.run(**run_kwargs(max_page=1))

    assert [request.url for request in fetcher.requests] == [
        build_page_url(BASE_URL, 0),
        build_page_url(BASE_URL, 1),
    ]



def test_manual_browser_html_transport_is_accepted_for_persisted_manual_evidence(
    tmp_path: Path,
) -> None:
    manual_card = RawVacancyCard(
        vacancy_id="900001",
        title="IT Project Manager",
        company_name="Example",
        company_id="42",
        area="??????",
        exact_url="https://hh.ru/vacancy/900001",
        work_format="REMOTE",
        salary=None,
        published_at=T0 - timedelta(hours=1),
        updated_at=None,
        retrieved_at=T0,
        source_query_ids=("q1",),
        transport="manual_browser_html",
    )

    fetcher = QueueFetcher([((manual_card,), None)])
    query_runner, store = runner(tmp_path, fetcher)

    result = query_runner.run(**run_kwargs(max_page=0))

    assert result.completion is QueryCompletion.COMPLETE
    current = store.current("900001")
    assert current is not None
    assert current.transport == "manual_browser_html"
