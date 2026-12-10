from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from hh_retrieval.contracts import PageCompletion, ParsedSearchPage, RawVacancyCard, SearchRequest
from hh_retrieval.phase5 import SQLiteRetrievalStore, compute_query_fingerprint
from hh_retrieval.phase18 import (
    IncrementalDisposition,
    IncrementalPartitionExpectation,
    IncrementalRunState,
    PHASE18_SORTING,
    Phase18IncrementalStore,
    Phase18InputError,
    Phase18IntegrityError,
    apply_incremental_window,
)

BASE_URL = (
    "https://hh.ru/search/vacancy?"
    "text=project&area=1&order_by=publication_time&search_period=30&items_on_page=50"
)
SCOPE = "phase18-scope-v1"
T0 = datetime(2026, 9, 1, 8, 0, tzinfo=UTC)


def card(
    vacancy_id: str,
    *,
    observed_at: datetime,
    title: str = "Project Manager",
    published_at: datetime | None = T0 - timedelta(days=1),
    updated_at: datetime | None = None,
) -> RawVacancyCard:
    return RawVacancyCard(
        vacancy_id=vacancy_id,
        title=title,
        company_name="Example",
        area="Москва",
        exact_url=f"https://hh.ru/vacancy/{vacancy_id}",
        retrieved_at=observed_at,
        source_query_ids=(),
        transport="transport_a",
        company_id="77",
        work_format="REMOTE",
        salary=None,
        published_at=published_at,
        updated_at=updated_at,
    )


def commit_partition(
    store: SQLiteRetrievalStore,
    *,
    run_id: str,
    query_id: str,
    partition_id: str,
    observed_at: datetime,
    cards: tuple[RawVacancyCard, ...],
    max_page: int = 0,
) -> None:
    fingerprint = compute_query_fingerprint(
        scope_revision=SCOPE,
        query_id=query_id,
        partition_id=partition_id,
        base_url=BASE_URL,
        sorting=PHASE18_SORTING,
        max_page=max_page,
    )
    store.register_snapshot(
        run_id=run_id,
        query_id=query_id,
        partition_id=partition_id,
        scope_revision=SCOPE,
        query_fingerprint=fingerprint,
        created_at=observed_at,
    )
    request = SearchRequest(
        query_id=query_id,
        partition_id=partition_id,
        url=BASE_URL,
        page_index=0,
    )
    normalized_cards = tuple(
        RawVacancyCard(
            vacancy_id=item.vacancy_id,
            title=item.title,
            company_name=item.company_name,
            area=item.area,
            exact_url=item.exact_url,
            retrieved_at=item.retrieved_at,
            source_query_ids=(query_id,),
            transport=item.transport,
            company_id=item.company_id,
            work_format=item.work_format,
            salary=item.salary,
            published_at=item.published_at,
            updated_at=item.updated_at,
        )
        for item in cards
    )
    page = ParsedSearchPage(
        request=request,
        cards=normalized_cards,
        completion=PageCompletion.OK,
        failure=None,
    )
    store.commit_page(
        run_id=run_id,
        scope_revision=SCOPE,
        query_fingerprint=fingerprint,
        page=page,
        committed_at=observed_at,
    )


def expectations() -> tuple[IncrementalPartitionExpectation, ...]:
    return (
        IncrementalPartitionExpectation("q-a", "moscow", 0),
        IncrementalPartitionExpectation("q-b", "remote", 0),
    )


def test_baseline_then_overlap_filters_unchanged_and_queues_new_and_changed(
    tmp_path: Path,
) -> None:
    retrieval = SQLiteRetrievalStore(tmp_path / "retrieval.sqlite")
    phase18 = Phase18IncrementalStore(retrieval)

    first = phase18.begin_run(
        run_id="inc-001",
        scope_revision=SCOPE,
        started_at=T0,
    )
    assert first.state is IncrementalRunState.RUNNING
    assert first.is_baseline
    assert first.lookback_days == 30

    commit_partition(
        retrieval,
        run_id="inc-001",
        query_id="q-a",
        partition_id="moscow",
        observed_at=T0,
        cards=(card("101", observed_at=T0), card("102", observed_at=T0)),
    )
    commit_partition(
        retrieval,
        run_id="inc-001",
        query_id="q-b",
        partition_id="remote",
        observed_at=T0 + timedelta(minutes=1),
        cards=(
            card("102", observed_at=T0 + timedelta(minutes=1)),
            card("104", observed_at=T0 + timedelta(minutes=1)),
        ),
    )
    baseline = phase18.finalize_run(
        run_id="inc-001",
        expected_partitions=expectations(),
        completed_at=T0 + timedelta(minutes=2),
    )
    assert baseline.current_unique_id_count == 3
    assert baseline.candidate_count == 3
    assert baseline.new_count == 3
    assert baseline.changed_count == 0
    assert baseline.unchanged_count == 0
    assert baseline.duplicate_observation_count == 1

    second_start = T0 + timedelta(days=1)
    second = phase18.begin_run(
        run_id="inc-002",
        scope_revision=SCOPE,
        started_at=second_start,
    )
    assert second.lookback_days == 3
    assert not second.is_baseline
    rewritten = apply_incremental_window(BASE_URL, second)
    assert "order_by=publication_time" in rewritten
    assert "search_period=3" in rewritten
    assert "search_period=30" not in rewritten

    changed_update = T0 + timedelta(hours=20)
    commit_partition(
        retrieval,
        run_id="inc-002",
        query_id="q-a",
        partition_id="moscow",
        observed_at=second_start,
        cards=(
            card("101", observed_at=second_start),
            card("102", observed_at=second_start, updated_at=changed_update),
            card(
                "103",
                observed_at=second_start,
                published_at=second_start - timedelta(hours=2),
            ),
        ),
    )
    commit_partition(
        retrieval,
        run_id="inc-002",
        query_id="q-b",
        partition_id="remote",
        observed_at=second_start + timedelta(minutes=1),
        cards=(
            card(
                "102",
                observed_at=second_start + timedelta(minutes=1),
                updated_at=changed_update,
            ),
            card(
                "103",
                observed_at=second_start + timedelta(minutes=1),
                published_at=second_start - timedelta(hours=2),
            ),
            card("104", observed_at=second_start + timedelta(minutes=1)),
        ),
    )
    result = phase18.finalize_run(
        run_id="inc-002",
        expected_partitions=expectations(),
        completed_at=second_start + timedelta(minutes=2),
    )
    assert result.current_unique_id_count == 4
    assert result.candidate_count == 2
    assert result.new_count == 1
    assert result.changed_count == 1
    assert result.unchanged_count == 2
    assert result.duplicate_observation_count == 2
    assert [(item.vacancy_id, item.disposition) for item in result.candidates] == [
        ("102", IncrementalDisposition.CHANGED),
        ("103", IncrementalDisposition.NEW),
    ]


def test_valid_empty_incremental_run_is_a_safe_complete_result(tmp_path: Path) -> None:
    retrieval = SQLiteRetrievalStore(tmp_path / "retrieval.sqlite")
    phase18 = Phase18IncrementalStore(retrieval)
    phase18.begin_run(run_id="inc-empty", scope_revision=SCOPE, started_at=T0)
    for item in expectations():
        commit_partition(
            retrieval,
            run_id="inc-empty",
            query_id=item.query_id,
            partition_id=item.partition_id,
            observed_at=T0,
            cards=(),
        )

    result = phase18.finalize_run(
        run_id="inc-empty",
        expected_partitions=expectations(),
        completed_at=T0 + timedelta(minutes=1),
    )

    assert result.current_unique_id_count == 0
    assert result.candidate_count == 0
    assert result.new_count == 0
    assert result.changed_count == 0
    assert result.unchanged_count == 0


def test_resume_keeps_original_window_and_blocks_parallel_same_scope(tmp_path: Path) -> None:
    retrieval = SQLiteRetrievalStore(tmp_path / "retrieval.sqlite")
    phase18 = Phase18IncrementalStore(retrieval)
    first = phase18.begin_run(
        run_id="inc-001",
        scope_revision=SCOPE,
        started_at=T0,
    )
    resumed = phase18.begin_run(
        run_id="inc-001",
        scope_revision=SCOPE,
        started_at=T0,
    )
    assert resumed == first

    with pytest.raises(Phase18IntegrityError):
        phase18.begin_run(
            run_id="inc-other",
            scope_revision=SCOPE,
            started_at=T0 + timedelta(hours=1),
        )

    with pytest.raises(Phase18IntegrityError):
        phase18.begin_run(
            run_id="inc-001",
            scope_revision=SCOPE,
            started_at=T0 + timedelta(minutes=1),
        )

    with sqlite3.connect(retrieval.path) as connection:
        indexes = {row[1] for row in connection.execute("PRAGMA index_list(phase18_runs)")}
    assert "phase18_one_running_per_scope" in indexes


def test_gap_beyond_safe_recency_requires_full_recovery(tmp_path: Path) -> None:
    retrieval = SQLiteRetrievalStore(tmp_path / "retrieval.sqlite")
    phase18 = Phase18IncrementalStore(retrieval)
    phase18.begin_run(run_id="inc-001", scope_revision=SCOPE, started_at=T0)
    commit_partition(
        retrieval,
        run_id="inc-001",
        query_id="q-a",
        partition_id="moscow",
        observed_at=T0,
        cards=(card("101", observed_at=T0),),
    )
    commit_partition(
        retrieval,
        run_id="inc-001",
        query_id="q-b",
        partition_id="remote",
        observed_at=T0,
        cards=(card("101", observed_at=T0),),
    )
    phase18.finalize_run(
        run_id="inc-001",
        expected_partitions=expectations(),
        completed_at=T0,
    )

    late = phase18.begin_run(
        run_id="inc-002",
        scope_revision=SCOPE,
        started_at=T0 + timedelta(days=40),
    )
    assert late.state is IncrementalRunState.FULL_RECOVERY_REQUIRED
    with pytest.raises(Phase18InputError):
        apply_incremental_window(BASE_URL, late)


def test_partition_contract_drift_requires_new_scope_or_full_recovery(tmp_path: Path) -> None:
    retrieval = SQLiteRetrievalStore(tmp_path / "retrieval.sqlite")
    phase18 = Phase18IncrementalStore(retrieval)
    phase18.begin_run(run_id="inc-001", scope_revision=SCOPE, started_at=T0)
    for item in expectations():
        commit_partition(
            retrieval,
            run_id="inc-001",
            query_id=item.query_id,
            partition_id=item.partition_id,
            observed_at=T0,
            cards=(card("101", observed_at=T0),),
        )
    phase18.finalize_run(
        run_id="inc-001",
        expected_partitions=expectations(),
        completed_at=T0,
    )

    start = T0 + timedelta(days=1)
    phase18.begin_run(run_id="inc-002", scope_revision=SCOPE, started_at=start)
    commit_partition(
        retrieval,
        run_id="inc-002",
        query_id="q-a",
        partition_id="moscow",
        observed_at=start,
        cards=(card("101", observed_at=start),),
    )
    with pytest.raises(Phase18IntegrityError):
        phase18.finalize_run(
            run_id="inc-002",
            expected_partitions=(
                IncrementalPartitionExpectation("q-a", "moscow", 0),
            ),
            completed_at=start,
        )


def test_terminal_phase18_run_is_immutable(tmp_path: Path) -> None:
    retrieval = SQLiteRetrievalStore(tmp_path / "retrieval.sqlite")
    phase18 = Phase18IncrementalStore(retrieval)
    phase18.begin_run(run_id="inc-001", scope_revision=SCOPE, started_at=T0)
    for item in expectations():
        commit_partition(
            retrieval,
            run_id="inc-001",
            query_id=item.query_id,
            partition_id=item.partition_id,
            observed_at=T0,
            cards=(card("101", observed_at=T0),),
        )
    phase18.finalize_run(
        run_id="inc-001",
        expected_partitions=expectations(),
        completed_at=T0 + timedelta(minutes=1),
    )

    with sqlite3.connect(retrieval.path) as connection, pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "UPDATE phase18_runs SET candidate_count = 999 WHERE run_id = 'inc-001'"
        )


def test_phase18_output_is_safe_and_contains_no_vacancy_text_or_raw_material(
    tmp_path: Path,
) -> None:
    retrieval = SQLiteRetrievalStore(tmp_path / "retrieval.sqlite")
    phase18 = Phase18IncrementalStore(retrieval)
    phase18.begin_run(run_id="inc-001", scope_revision=SCOPE, started_at=T0)
    special = card("101", observed_at=T0, title="SECRET JD TEXT SHOULD NOT APPEAR")
    commit_partition(
        retrieval,
        run_id="inc-001",
        query_id="q-a",
        partition_id="moscow",
        observed_at=T0,
        cards=(special,),
    )
    commit_partition(
        retrieval,
        run_id="inc-001",
        query_id="q-b",
        partition_id="remote",
        observed_at=T0,
        cards=(special,),
    )
    result = phase18.finalize_run(
        run_id="inc-001",
        expected_partitions=expectations(),
        completed_at=T0,
    )
    serialized = json.dumps(result.as_dict(), ensure_ascii=False)
    assert "SECRET JD TEXT" not in serialized
    assert "hh.ru/vacancy" not in serialized
    assert "cookie" not in serialized.lower()
    assert "authorization" not in serialized.lower()

    with sqlite3.connect(retrieval.path) as connection:
        columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(phase18_runs)").fetchall()
        }
    assert "raw_html" not in columns
    assert "cookie" not in columns
    assert "authorization" not in columns


def test_window_rejects_non_publication_ordering(tmp_path: Path) -> None:
    retrieval = SQLiteRetrievalStore(tmp_path / "retrieval.sqlite")
    phase18 = Phase18IncrementalStore(retrieval)
    window = phase18.begin_run(run_id="inc-001", scope_revision=SCOPE, started_at=T0)
    with pytest.raises(Phase18InputError):
        apply_incremental_window(
            "https://hh.ru/search/vacancy?text=project&order_by=relevance&search_period=30",
            window,
        )


def test_window_rejects_nondefault_https_port(tmp_path: Path) -> None:
    retrieval = SQLiteRetrievalStore(tmp_path / "retrieval.sqlite")
    phase18 = Phase18IncrementalStore(retrieval)
    window = phase18.begin_run(run_id="inc-001", scope_revision=SCOPE, started_at=T0)
    with pytest.raises(Phase18InputError):
        apply_incremental_window(
            "https://hh.ru:8443/search/vacancy?"
            "text=project&order_by=publication_time&search_period=30",
            window,
        )
