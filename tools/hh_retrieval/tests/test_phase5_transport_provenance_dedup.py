from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from hh_retrieval.contracts import (
    PageCompletion,
    ParsedSearchPage,
    RawVacancyCard,
    SearchRequest,
)
from hh_retrieval.phase5 import (
    ObservationConflictError,
    SQLiteRetrievalStore,
    compute_query_fingerprint,
)

T0 = datetime(2026, 9, 3, 10, 0, tzinfo=timezone.utc)
BASE_URL = (
    "https://hh.ru/search/vacancy?"
    "text=Technical+Project+Manager&area=1&order_by=publication_time"
)


def _card(
    vacancy_id: str,
    *,
    transport: str,
    title: str = "Technical Project Manager",
    retrieved_at: datetime = T0,
) -> RawVacancyCard:
    return RawVacancyCard(
        vacancy_id=vacancy_id,
        title=title,
        company_name="Example",
        company_id="42",
        area="Москва",
        exact_url=f"https://hh.ru/vacancy/{vacancy_id}",
        work_format="HYBRID",
        salary="200000",
        published_at=T0 - timedelta(hours=1),
        updated_at=None,
        retrieved_at=retrieved_at,
        source_query_ids=("q1",),
        transport=transport,
    )


def _page(page_index: int, *cards: RawVacancyCard) -> ParsedSearchPage:
    request = SearchRequest(
        query_id="q1",
        partition_id="moscow",
        url=f"{BASE_URL}&page={page_index}",
        page_index=page_index,
    )
    return ParsedSearchPage(
        request=request,
        cards=tuple(cards),
        completion=PageCompletion.OK,
        failure=None,
    )


def _store(tmp_path: Path) -> tuple[SQLiteRetrievalStore, str]:
    store = SQLiteRetrievalStore(tmp_path / "phase5.sqlite3")
    fingerprint = compute_query_fingerprint(
        scope_revision="scope-v1",
        query_id="q1",
        partition_id="moscow",
        base_url=BASE_URL,
        sorting="publication_time_desc",
        max_page=1,
    )
    store.register_snapshot(
        run_id="run1",
        query_id="q1",
        partition_id="moscow",
        scope_revision="scope-v1",
        query_fingerprint=fingerprint,
        created_at=T0,
    )
    return store, fingerprint


def _commit(
    store: SQLiteRetrievalStore,
    fingerprint: str,
    page: ParsedSearchPage,
    *,
    seconds: int,
) -> None:
    store.commit_page(
        run_id="run1",
        scope_revision="scope-v1",
        query_fingerprint=fingerprint,
        page=page,
        committed_at=T0 + timedelta(seconds=seconds),
    )


def test_duplicate_with_same_vacancy_content_but_different_transport_is_deduplicated(
    tmp_path: Path,
) -> None:
    store, fingerprint = _store(tmp_path)
    _commit(
        store,
        fingerprint,
        _page(0, _card("100", transport="transport_a")),
        seconds=1,
    )

    _commit(
        store,
        fingerprint,
        _page(
            1,
            _card(
                "100",
                transport="transport_b",
                retrieved_at=T0 + timedelta(seconds=2),
            ),
            _card(
                "101",
                transport="transport_b",
                retrieved_at=T0 + timedelta(seconds=2),
            ),
        ),
        seconds=3,
    )

    checkpoint = store.load_checkpoint(
        run_id="run1",
        query_id="q1",
        partition_id="moscow",
    )
    assert checkpoint is not None
    assert checkpoint.last_completed_page == 1
    assert store.seen_ids(
        run_id="run1",
        query_id="q1",
        partition_id="moscow",
    ) == ("100", "101")
    assert store.observation_count(
        run_id="run1",
        query_id="q1",
        partition_id="moscow",
    ) == 2

    first_observation = store.current("100")
    assert first_observation is not None
    assert first_observation.transport == "transport_a"


def test_cross_transport_duplicate_with_mutated_vacancy_content_still_fails_closed(
    tmp_path: Path,
) -> None:
    store, fingerprint = _store(tmp_path)
    _commit(
        store,
        fingerprint,
        _page(0, _card("100", transport="transport_a")),
        seconds=1,
    )

    with pytest.raises(ObservationConflictError, match="Conflicting content"):
        _commit(
            store,
            fingerprint,
            _page(
                1,
                _card(
                    "100",
                    transport="transport_b",
                    title="Mutated title",
                    retrieved_at=T0 + timedelta(seconds=2),
                ),
                _card(
                    "101",
                    transport="transport_b",
                    retrieved_at=T0 + timedelta(seconds=2),
                ),
            ),
            seconds=3,
        )

    checkpoint = store.load_checkpoint(
        run_id="run1",
        query_id="q1",
        partition_id="moscow",
    )
    assert checkpoint is not None
    assert checkpoint.last_completed_page == 0
    assert store.seen_ids(
        run_id="run1",
        query_id="q1",
        partition_id="moscow",
    ) == ("100",)
    assert store.current("101") is None
