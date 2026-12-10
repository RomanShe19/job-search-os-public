from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from hh_retrieval.contracts import PageCompletion, ParsedSearchPage, RawVacancyCard, SearchRequest
from hh_retrieval.phase5 import SQLiteRetrievalStore, compute_query_fingerprint
from hh_retrieval.phase18 import (
    IncrementalPartitionExpectation,
    PHASE18_SORTING,
    Phase18IncrementalStore,
)
from hh_retrieval.phase19 import (
    MissingReason,
    Phase19InputError,
    ReconciliationState,
    reconcile_runs,
)

BASE_URL = (
    "https://hh.ru/search/vacancy?"
    "text=project&area=1&order_by=publication_time&search_period=30&items_on_page=50"
)
INC_SCOPE = "phase18-scope-v1"
FULL_SCOPE = "phase19-full-reference-v1"
T0 = datetime(2026, 9, 1, 8, 0, tzinfo=UTC)


def card(
    vacancy_id: str,
    *,
    observed_at: datetime,
    published_at: datetime,
    updated_at: datetime | None = None,
) -> RawVacancyCard:
    return RawVacancyCard(
        vacancy_id=vacancy_id,
        title="Project Manager",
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
    scope_revision: str,
    run_id: str,
    query_id: str,
    partition_id: str,
    observed_at: datetime,
    cards: tuple[RawVacancyCard, ...],
) -> None:
    fingerprint = compute_query_fingerprint(
        scope_revision=scope_revision,
        query_id=query_id,
        partition_id=partition_id,
        base_url=BASE_URL,
        sorting=PHASE18_SORTING,
        max_page=0,
    )
    store.register_snapshot(
        run_id=run_id,
        query_id=query_id,
        partition_id=partition_id,
        scope_revision=scope_revision,
        query_fingerprint=fingerprint,
        created_at=observed_at,
    )
    request = SearchRequest(
        query_id=query_id,
        partition_id=partition_id,
        url=BASE_URL,
        page_index=0,
    )
    normalized = tuple(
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
    store.commit_page(
        run_id=run_id,
        scope_revision=scope_revision,
        query_fingerprint=fingerprint,
        page=ParsedSearchPage(
            request=request,
            cards=normalized,
            completion=PageCompletion.OK,
            failure=None,
        ),
        committed_at=observed_at,
    )


def expected() -> tuple[IncrementalPartitionExpectation, ...]:
    return (IncrementalPartitionExpectation("q-a", "moscow", 0),)


def prepare_second_incremental_run(store: SQLiteRetrievalStore) -> str:
    phase18 = Phase18IncrementalStore(store)
    phase18.begin_run(run_id="inc-001", scope_revision=INC_SCOPE, started_at=T0)
    commit_partition(
        store,
        scope_revision=INC_SCOPE,
        run_id="inc-001",
        query_id="q-a",
        partition_id="moscow",
        observed_at=T0,
        cards=(
            card("101", observed_at=T0, published_at=T0 - timedelta(days=2)),
            card("102", observed_at=T0, published_at=T0 - timedelta(days=1)),
        ),
    )
    phase18.finalize_run(
        run_id="inc-001",
        expected_partitions=expected(),
        completed_at=T0 + timedelta(minutes=1),
    )

    start = T0 + timedelta(days=1)
    phase18.begin_run(run_id="inc-002", scope_revision=INC_SCOPE, started_at=start)
    commit_partition(
        store,
        scope_revision=INC_SCOPE,
        run_id="inc-002",
        query_id="q-a",
        partition_id="moscow",
        observed_at=start,
        cards=(
            card("101", observed_at=start, published_at=T0 - timedelta(days=2)),
            card("102", observed_at=start, published_at=T0 - timedelta(days=1)),
            card("103", observed_at=start, published_at=start - timedelta(hours=2)),
        ),
    )
    phase18.finalize_run(
        run_id="inc-002",
        expected_partitions=expected(),
        completed_at=start + timedelta(minutes=1),
    )
    return "inc-002"


def commit_full_reference(
    store: SQLiteRetrievalStore,
    *,
    run_id: str,
    cards: tuple[RawVacancyCard, ...],
    observed_at: datetime,
) -> None:
    commit_partition(
        store,
        scope_revision=FULL_SCOPE,
        run_id=run_id,
        query_id="q-a",
        partition_id="moscow",
        observed_at=observed_at,
        cards=cards,
    )


def test_reconciliation_accepts_only_explained_outside_window_miss(tmp_path: Path) -> None:
    store = SQLiteRetrievalStore(tmp_path / "retrieval.sqlite")
    incremental_run_id = prepare_second_incremental_run(store)
    full_at = T0 + timedelta(days=1, hours=1)
    commit_full_reference(
        store,
        run_id="full-001",
        observed_at=full_at,
        cards=(
            card("101", observed_at=full_at, published_at=T0 - timedelta(days=2)),
            card("102", observed_at=full_at, published_at=T0 - timedelta(days=1)),
            card("103", observed_at=full_at, published_at=full_at - timedelta(hours=3)),
            card("105", observed_at=full_at, published_at=T0 - timedelta(days=10)),
        ),
    )

    result = reconcile_runs(
        store,
        incremental_run_id=incremental_run_id,
        full_reference_run_id="full-001",
        full_reference_scope_revision=FULL_SCOPE,
        full_reference_expected_partitions=expected(),
    )

    assert result.state is ReconciliationState.PASS
    assert result.incremental_completed_at == T0 + timedelta(days=1, minutes=1)
    assert result.full_reference_started_at == full_at
    assert result.overlap_id_count == 3
    assert result.missing_from_incremental_count == 1
    assert result.outside_window_count == 1
    assert result.after_incremental_page0_cutoff_count == 0
    assert result.unexplained_material_miss_count == 0
    assert result.newly_published_missing_count == 0
    assert result.missing_records[0].vacancy_id == "105"
    assert result.missing_records[0].reason is MissingReason.OUTSIDE_INCREMENTAL_WINDOW


def test_reconciliation_fails_closed_when_full_reference_started_too_early(
    tmp_path: Path,
) -> None:
    store = SQLiteRetrievalStore(tmp_path / "retrieval.sqlite")
    incremental_run_id = prepare_second_incremental_run(store)
    stale_at = T0 + timedelta(days=1, seconds=30)
    commit_full_reference(
        store,
        run_id="full-stale",
        observed_at=stale_at,
        cards=(
            card("101", observed_at=stale_at, published_at=T0 - timedelta(days=2)),
            card("102", observed_at=stale_at, published_at=T0 - timedelta(days=1)),
        ),
    )

    with pytest.raises(Phase19InputError, match="stale"):
        reconcile_runs(
            store,
            incremental_run_id=incremental_run_id,
            full_reference_run_id="full-stale",
            full_reference_scope_revision=FULL_SCOPE,
            full_reference_expected_partitions=expected(),
        )


def test_reconciliation_fails_closed_on_partition_contract_mismatch(tmp_path: Path) -> None:
    store = SQLiteRetrievalStore(tmp_path / "retrieval.sqlite")
    incremental_run_id = prepare_second_incremental_run(store)
    full_at = T0 + timedelta(days=1, hours=1)
    commit_full_reference(
        store,
        run_id="full-001",
        observed_at=full_at,
        cards=(card("101", observed_at=full_at, published_at=T0 - timedelta(days=2)),),
    )

    mismatched = (
        IncrementalPartitionExpectation("q-a", "moscow", 0),
        IncrementalPartitionExpectation("q-b", "remote", 0),
    )
    with pytest.raises(Phase19InputError):
        reconcile_runs(
            store,
            incremental_run_id=incremental_run_id,
            full_reference_run_id="full-001",
            full_reference_scope_revision=FULL_SCOPE,
            full_reference_expected_partitions=mismatched,
        )


def test_reconciliation_fails_on_within_window_new_miss(tmp_path: Path) -> None:
    store = SQLiteRetrievalStore(tmp_path / "retrieval.sqlite")
    incremental_run_id = prepare_second_incremental_run(store)
    start = T0 + timedelta(days=1)
    full_at = start + timedelta(hours=1)
    commit_full_reference(
        store,
        run_id="full-001",
        observed_at=full_at,
        cards=(
            card("101", observed_at=full_at, published_at=T0 - timedelta(days=2)),
            card("102", observed_at=full_at, published_at=T0 - timedelta(days=1)),
            card("103", observed_at=full_at, published_at=full_at - timedelta(hours=3)),
            card("106", observed_at=full_at, published_at=start - timedelta(seconds=1)),
        ),
    )

    result = reconcile_runs(
        store,
        incremental_run_id=incremental_run_id,
        full_reference_run_id="full-001",
        full_reference_scope_revision=FULL_SCOPE,
        full_reference_expected_partitions=expected(),
    )

    assert result.state is ReconciliationState.FAILED
    assert result.after_incremental_page0_cutoff_count == 0
    assert result.unexplained_material_miss_count == 1
    assert result.newly_published_missing_count == 1
    missing = {item.vacancy_id: item.reason for item in result.missing_records}
    assert missing["106"] is MissingReason.UNEXPLAINED_WITHIN_WINDOW


def test_reconciliation_explains_post_page0_publication_race(tmp_path: Path) -> None:
    store = SQLiteRetrievalStore(tmp_path / "retrieval.sqlite")
    incremental_run_id = prepare_second_incremental_run(store)
    start = T0 + timedelta(days=1)
    full_at = start + timedelta(hours=1)
    commit_full_reference(
        store,
        run_id="full-001",
        observed_at=full_at,
        cards=(
            card("101", observed_at=full_at, published_at=T0 - timedelta(days=2)),
            card("102", observed_at=full_at, published_at=T0 - timedelta(days=1)),
            card("103", observed_at=full_at, published_at=start - timedelta(hours=2)),
            card("108", observed_at=full_at, published_at=start + timedelta(seconds=30)),
        ),
    )

    result = reconcile_runs(
        store,
        incremental_run_id=incremental_run_id,
        full_reference_run_id="full-001",
        full_reference_scope_revision=FULL_SCOPE,
        full_reference_expected_partitions=expected(),
    )

    assert result.state is ReconciliationState.PASS
    assert result.after_incremental_page0_cutoff_count == 1
    assert result.unexplained_material_miss_count == 0
    missing = {item.vacancy_id: item.reason for item in result.missing_records}
    assert missing["108"] is MissingReason.AFTER_INCREMENTAL_PAGE0_CUTOFF


def test_reconciliation_does_not_invent_visibility_grace_before_page0(
    tmp_path: Path,
) -> None:
    store = SQLiteRetrievalStore(tmp_path / "retrieval.sqlite")
    incremental_run_id = prepare_second_incremental_run(store)
    start = T0 + timedelta(days=1)
    full_at = start + timedelta(hours=1)
    commit_full_reference(
        store,
        run_id="full-001",
        observed_at=full_at,
        cards=(
            card("101", observed_at=full_at, published_at=T0 - timedelta(days=2)),
            card("102", observed_at=full_at, published_at=T0 - timedelta(days=1)),
            card("103", observed_at=full_at, published_at=start - timedelta(hours=2)),
            card("109", observed_at=full_at, published_at=start - timedelta(seconds=1)),
        ),
    )

    result = reconcile_runs(
        store,
        incremental_run_id=incremental_run_id,
        full_reference_run_id="full-001",
        full_reference_scope_revision=FULL_SCOPE,
        full_reference_expected_partitions=expected(),
    )

    assert result.state is ReconciliationState.FAILED
    assert result.after_incremental_page0_cutoff_count == 0
    assert result.unexplained_material_miss_count == 1
    missing = {item.vacancy_id: item.reason for item in result.missing_records}
    assert missing["109"] is MissingReason.UNEXPLAINED_WITHIN_WINDOW


def test_known_closed_or_non_relevant_limitation_can_be_explicitly_explained(
    tmp_path: Path,
) -> None:
    store = SQLiteRetrievalStore(tmp_path / "retrieval.sqlite")
    incremental_run_id = prepare_second_incremental_run(store)
    full_at = T0 + timedelta(days=1, hours=1)
    commit_full_reference(
        store,
        run_id="full-001",
        observed_at=full_at,
        cards=(
            card("101", observed_at=full_at, published_at=T0 - timedelta(days=2)),
            card("102", observed_at=full_at, published_at=T0 - timedelta(days=1)),
            card("103", observed_at=full_at, published_at=full_at - timedelta(hours=3)),
            card("107", observed_at=full_at, published_at=full_at - timedelta(minutes=30)),
        ),
    )

    result = reconcile_runs(
        store,
        incremental_run_id=incremental_run_id,
        full_reference_run_id="full-001",
        full_reference_scope_revision=FULL_SCOPE,
        full_reference_expected_partitions=expected(),
        known_expected_limitations={"107": "closed/non-relevant by exact current evidence"},
    )

    assert result.state is ReconciliationState.PASS
    assert result.known_expected_limitation_count == 1
    assert result.after_incremental_page0_cutoff_count == 0
    assert result.unexplained_material_miss_count == 0
    assert result.newly_published_missing_count == 1
    assert result.missing_records[0].detail == "closed/non-relevant by exact current evidence"
