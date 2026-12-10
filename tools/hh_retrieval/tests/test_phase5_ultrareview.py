from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from hh_retrieval.contracts import PageCompletion, ParsedSearchPage, RawVacancyCard, SearchRequest
from hh_retrieval.phase3 import TransportAFetchOutcome
from hh_retrieval.phase5 import (
    MAX_PHASE5_PAGE_INDEX,
    FingerprintMismatch,
    Phase5InputError,
    RetrievalQueryRunner,
    SQLiteRetrievalStore,
    StoreIntegrityError,
    compute_query_fingerprint,
)

BASE_URL = "https://hh.ru/vacancies/project_manager?area=1"
NOW = datetime(2026, 8, 21, 13, 0, tzinfo=timezone.utc)


class OnePageFetcher:
    def __init__(self, page_factory=None) -> None:
        self.requests: list[SearchRequest] = []
        self._page_factory = page_factory

    def fetch(self, request: SearchRequest) -> TransportAFetchOutcome:
        self.requests.append(request)
        if self._page_factory is not None:
            page = self._page_factory(request)
        else:
            page = ParsedSearchPage(
                request=request,
                cards=(make_card(str(request.page_index + 1), request.query_id),),
                completion=PageCompletion.OK,
            )
        return TransportAFetchOutcome(page=page, attempts=1)


def make_card(vacancy_id: str, query_id: str = "q1") -> RawVacancyCard:
    return RawVacancyCard(
        vacancy_id=vacancy_id,
        title="Project Manager",
        company_name="Example",
        area="Москва",
        exact_url=f"https://hh.ru/vacancy/{vacancy_id}",
        retrieved_at=NOW,
        source_query_ids=(query_id,),
        transport="transport_a",
    )


def kwargs(**overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        "run_id": "run-ultra",
        "scope_revision": "scope-v1",
        "query_id": "q1",
        "partition_id": "moscow",
        "base_url": BASE_URL,
        "sorting": "publication_time_desc",
        "max_page": 0,
    }
    values.update(overrides)
    return values


def test_page_range_change_is_a_scope_change_and_invalidates_resume(tmp_path: Path) -> None:
    store = SQLiteRetrievalStore(tmp_path / "state.sqlite3")
    first_fetcher = OnePageFetcher()
    RetrievalQueryRunner(fetcher=first_fetcher, store=store).run(**kwargs(max_page=0))

    second_fetcher = OnePageFetcher()
    with pytest.raises(FingerprintMismatch):
        RetrievalQueryRunner(fetcher=second_fetcher, store=store).run(**kwargs(max_page=1))

    assert second_fetcher.requests == []


def test_checkpoint_last_page_tampering_is_detected_by_immutable_page_ledger(tmp_path: Path) -> None:
    store = SQLiteRetrievalStore(tmp_path / "state.sqlite3")
    RetrievalQueryRunner(fetcher=OnePageFetcher(), store=store).run(**kwargs(max_page=0))

    with sqlite3.connect(store.path) as connection:
        connection.execute(
            "UPDATE checkpoints SET last_completed_page = 99 WHERE run_id = ?",
            ("run-ultra",),
        )

    with pytest.raises(StoreIntegrityError, match="page-commit"):
        store.load_checkpoint(run_id="run-ultra", query_id="q1", partition_id="moscow")


def test_page_commit_ledger_is_database_immutable(tmp_path: Path) -> None:
    store = SQLiteRetrievalStore(tmp_path / "state.sqlite3")
    RetrievalQueryRunner(fetcher=OnePageFetcher(), store=store).run(**kwargs(max_page=0))

    with sqlite3.connect(store.path) as connection:
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            connection.execute("UPDATE page_commits SET page_index = 7")
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            connection.execute("DELETE FROM page_commits")


def test_missing_checkpoint_with_existing_page_ledger_fails_closed(tmp_path: Path) -> None:
    store = SQLiteRetrievalStore(tmp_path / "state.sqlite3")
    RetrievalQueryRunner(fetcher=OnePageFetcher(), store=store).run(**kwargs(max_page=0))

    with sqlite3.connect(store.path) as connection:
        connection.execute("DELETE FROM checkpoints WHERE run_id = ?", ("run-ultra",))

    with pytest.raises(StoreIntegrityError, match="checkpoint"):
        store.load_checkpoint(run_id="run-ultra", query_id="q1", partition_id="moscow")


def test_card_lineage_must_match_request_query_and_cannot_persist_arbitrary_secret(tmp_path: Path) -> None:
    secret = "hhtoken-super-secret-do-not-store"

    def bad_page(request: SearchRequest) -> ParsedSearchPage:
        bad = RawVacancyCard(
            vacancy_id="1",
            title="Project Manager",
            company_name="Example",
            area="Москва",
            exact_url="https://hh.ru/vacancy/1",
            retrieved_at=NOW,
            source_query_ids=(secret,),
            transport="transport_a",
        )
        return ParsedSearchPage(request=request, cards=(bad,), completion=PageCompletion.OK)

    store = SQLiteRetrievalStore(tmp_path / "state.sqlite3")
    with pytest.raises(StoreIntegrityError, match="lineage"):
        RetrievalQueryRunner(fetcher=OnePageFetcher(bad_page), store=store).run(**kwargs())

    assert secret.encode() not in store.path.read_bytes()
    assert store.observation_count() == 0


def test_unknown_transport_label_is_rejected_before_persistence(tmp_path: Path) -> None:
    def bad_page(request: SearchRequest) -> ParsedSearchPage:
        base = make_card("1", request.query_id)
        bad = RawVacancyCard(
            vacancy_id=base.vacancy_id,
            title=base.title,
            company_name=base.company_name,
            area=base.area,
            exact_url=base.exact_url,
            retrieved_at=base.retrieved_at,
            source_query_ids=base.source_query_ids,
            transport="Cookie:hhtoken=secret",
        )
        return ParsedSearchPage(request=request, cards=(bad,), completion=PageCompletion.OK)

    store = SQLiteRetrievalStore(tmp_path / "state.sqlite3")
    with pytest.raises(StoreIntegrityError, match="transport"):
        RetrievalQueryRunner(fetcher=OnePageFetcher(bad_page), store=store).run(**kwargs())

    assert b"hhtoken=secret" not in store.path.read_bytes()


def test_inconsistent_fetcher_success_failure_contract_fails_closed(tmp_path: Path) -> None:
    def inconsistent(request: SearchRequest) -> ParsedSearchPage:
        from hh_retrieval.contracts import FailureKind

        return ParsedSearchPage(
            request=request,
            cards=(make_card("1", request.query_id),),
            completion=PageCompletion.OK,
            failure=FailureKind.PARSE_DRIFT,
        )

    store = SQLiteRetrievalStore(tmp_path / "state.sqlite3")
    with pytest.raises(StoreIntegrityError, match="completion/failure"):
        RetrievalQueryRunner(fetcher=OnePageFetcher(inconsistent), store=store).run(**kwargs())

    assert store.observation_count() == 0


def test_fingerprint_rejects_userinfo_and_non_default_https_port() -> None:
    with pytest.raises(Phase5InputError):
        compute_query_fingerprint(
            scope_revision="scope-v1",
            query_id="q1",
            partition_id="moscow",
            base_url="https://user:password@hh.ru/vacancies/project_manager",
            sorting="publication_time_desc",
            max_page=0,
        )
    with pytest.raises(Phase5InputError):
        compute_query_fingerprint(
            scope_revision="scope-v1",
            query_id="q1",
            partition_id="moscow",
            base_url="https://hh.ru:444/vacancies/project_manager",
            sorting="publication_time_desc",
            max_page=0,
        )


def test_store_schema_has_no_raw_or_credential_columns(tmp_path: Path) -> None:
    store = SQLiteRetrievalStore(tmp_path / "state.sqlite3")
    with sqlite3.connect(store.path) as connection:
        rows = connection.execute("SELECT sql FROM sqlite_master WHERE type = 'table'").fetchall()
    schema = "\n".join(str(row[0]).lower() for row in rows if row[0])
    for forbidden in ("raw_html", "response_body", "cookie", "authorization", "hhtoken", "curl"):
        assert forbidden not in schema


def test_store_rejects_symlink_database_path(tmp_path: Path) -> None:
    if not hasattr(os, "symlink"):
        pytest.skip("symlink unsupported")
    target = tmp_path / "target.sqlite3"
    target.write_bytes(b"")
    link = tmp_path / "linked.sqlite3"
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("symlink creation unavailable")

    with pytest.raises(Phase5InputError, match="symbolic link"):
        SQLiteRetrievalStore(link)


def test_query_runner_preserves_inter_page_pacing(tmp_path: Path) -> None:
    store = SQLiteRetrievalStore(tmp_path / "state.sqlite3")
    sleeps: list[float] = []
    fetcher = OnePageFetcher()
    result = RetrievalQueryRunner(
        fetcher=fetcher,
        store=store,
        inter_page_delay_seconds=2,
        sleeper=sleeps.append,
    ).run(**kwargs(max_page=2))

    assert result.pages_fetched == (0, 1, 2)
    assert [request.page_index for request in fetcher.requests] == [0, 1, 2]
    assert sleeps == [2.0, 2.0]


def test_phase5_rejects_wide_page_scope_before_phase6(tmp_path: Path) -> None:
    store = SQLiteRetrievalStore(tmp_path / "state.sqlite3")
    fetcher = OnePageFetcher()
    with pytest.raises(Phase5InputError, match="max_page"):
        RetrievalQueryRunner(fetcher=fetcher, store=store).run(
            **kwargs(max_page=MAX_PHASE5_PAGE_INDEX + 1)
        )
    assert fetcher.requests == []
