from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from hh_retrieval.contracts import (
    FailureKind,
    PageCompletion,
    ParsedSearchPage,
    PartitionCompletion,
    RawVacancyCard,
    SearchRequest,
)
from hh_retrieval.phase3 import TransportAFetchOutcome
from hh_retrieval.phase5 import SQLiteRetrievalStore, StoreIntegrityError
from hh_retrieval.phase6 import (
    CONVERGENCE_POLICY_VERSION,
    ConvergenceReason,
    PartitionConvergenceRunner,
    Phase6InputError,
)

BASE_URL = "https://hh.ru/vacancies/project_manager?area=1&order_by=publication_time"
T0 = datetime(2026, 8, 21, 14, 0, tzinfo=timezone.utc)


class SequenceFetcher:
    def __init__(
        self,
        pages: list[
            tuple[int, tuple[tuple[str, datetime | None], ...], FailureKind | None]
        ],
    ) -> None:
        self.pages = list(pages)
        self.requests: list[SearchRequest] = []

    def fetch(self, request: SearchRequest) -> TransportAFetchOutcome:
        self.requests.append(request)
        if not self.pages:
            raise AssertionError("unexpected fetch")
        expected_page, page_records, failure = self.pages.pop(0)
        assert request.page_index == expected_page
        if failure is not None:
            page = ParsedSearchPage(
                request=request,
                cards=(),
                completion=PageCompletion.FAILED,
                failure=failure,
            )
        else:
            cards = tuple(
                RawVacancyCard(
                    vacancy_id=vacancy_id,
                    title=f"PM {vacancy_id}",
                    company_name="Example",
                    company_id="42",
                    area="Москва",
                    exact_url=f"https://hh.ru/vacancy/{vacancy_id}",
                    work_format="ON_SITE",
                    salary=None,
                    published_at=published_at,
                    updated_at=None,
                    retrieved_at=T0,
                    source_query_ids=(request.query_id,),
                    transport="transport_a",
                )
                for vacancy_id, published_at in page_records
            )
            page = ParsedSearchPage(
                request=request,
                cards=cards,
                completion=PageCompletion.OK,
                failure=None,
            )
        return TransportAFetchOutcome(page=page, attempts=1)


class BadVerificationFetcher(SequenceFetcher):
    def __init__(self) -> None:
        super().__init__([])
        self.call_index = 0

    def fetch(self, request: SearchRequest) -> TransportAFetchOutcome:
        self.requests.append(request)
        self.call_index += 1
        if self.call_index == 1:
            cards = (_card("6", request=request, minute=0),)
        elif self.call_index == 2:
            cards = ()
        elif self.call_index == 3:
            good = _card("6", request=request, minute=0)
            cards = (
                RawVacancyCard(
                    vacancy_id=good.vacancy_id,
                    title=good.title,
                    company_name=good.company_name,
                    company_id=good.company_id,
                    area=good.area,
                    exact_url=good.exact_url,
                    work_format=good.work_format,
                    salary=good.salary,
                    published_at=good.published_at,
                    updated_at=good.updated_at,
                    retrieved_at=good.retrieved_at,
                    source_query_ids=("wrong-query",),
                    transport=good.transport,
                ),
            )
        else:
            raise AssertionError("unexpected fetch")
        return TransportAFetchOutcome(
            page=ParsedSearchPage(
                request=request,
                cards=cards,
                completion=PageCompletion.OK,
                failure=None,
            ),
            attempts=1,
        )


def _card(vacancy_id: str, *, request: SearchRequest, minute: int) -> RawVacancyCard:
    return RawVacancyCard(
        vacancy_id=vacancy_id,
        title=f"PM {vacancy_id}",
        company_name="Example",
        company_id="42",
        area="Москва",
        exact_url=f"https://hh.ru/vacancy/{vacancy_id}",
        work_format="ON_SITE",
        salary=None,
        published_at=T0 - timedelta(minutes=minute),
        updated_at=None,
        retrieved_at=T0,
        source_query_ids=(request.query_id,),
        transport="transport_a",
    )


def records(*items: tuple[str, int]) -> tuple[tuple[str, datetime], ...]:
    return tuple((vacancy_id, T0 - timedelta(minutes=minute)) for vacancy_id, minute in items)


def stable() -> list[tuple[int, tuple[tuple[str, datetime], ...], FailureKind | None]]:
    return [
        (0, records(("6", 0), ("5", 1)), None),
        (1, (), None),
    ]


def make_runner(
    tmp_path: Path,
    fetcher,
    *,
    store: SQLiteRetrievalStore | None = None,
) -> tuple[PartitionConvergenceRunner, SQLiteRetrievalStore]:
    actual_store = store or SQLiteRetrievalStore(tmp_path / "phase6-ultra.sqlite3")
    return (
        PartitionConvergenceRunner(
            fetcher=fetcher,
            store=actual_store,
            sleeper=lambda _seconds: None,
        ),
        actual_store,
    )


def run(
    tmp_path: Path,
    fetcher,
    *,
    store: SQLiteRetrievalStore | None = None,
    base_url: str = BASE_URL,
    sorting: str = "publication_time_desc",
    max_page: int = 1,
):
    runner, actual_store = make_runner(tmp_path, fetcher, store=store)
    result = runner.run(
        run_id="run-ultra",
        scope_revision="scope-v1",
        query_id="q1",
        partition_id="moscow",
        base_url=base_url,
        sorting=sorting,
        max_page=max_page,
    )
    return result, actual_store


def test_stale_empty_boundary_is_classified_and_cannot_complete(tmp_path: Path) -> None:
    stale_second_reread = [
        (0, records(("6", 0), ("5", 1)), None),
        (1, records(("4", 2)), None),
    ]
    fetcher = SequenceFetcher(stable() + stable() + stale_second_reread)

    result, _store = run(tmp_path, fetcher)

    assert result.completion is PartitionCompletion.INCOMPLETE
    assert result.failure is FailureKind.CONVERGENCE_FAILED
    assert result.reason is ConvergenceReason.STALE_EMPTY_BOUNDARY
    assert result.complete is False


def test_missing_publication_order_evidence_fails_closed(tmp_path: Path) -> None:
    missing = [
        (0, (("6", None),), None),
        (1, (), None),
    ]
    fetcher = SequenceFetcher(missing + missing)

    result, _store = run(tmp_path, fetcher)

    assert result.completion is PartitionCompletion.INCOMPLETE
    assert result.reason is ConvergenceReason.ORDERING_EVIDENCE_MISSING


def test_unrecognized_sorting_is_rejected_before_fetch_or_snapshot_write(tmp_path: Path) -> None:
    fetcher = SequenceFetcher([])

    with pytest.raises(Phase6InputError, match="publication_time_desc"):
        run(tmp_path, fetcher, sorting="relevance")

    assert fetcher.requests == []


def test_missing_stable_order_query_parameter_is_rejected_before_fetch(tmp_path: Path) -> None:
    fetcher = SequenceFetcher([])

    with pytest.raises(Phase6InputError, match="order_by=publication_time"):
        run(
            tmp_path,
            fetcher,
            base_url="https://hh.ru/vacancies/project_manager?area=1",
        )

    assert fetcher.requests == []


def test_parser_drift_during_second_reread_never_inherits_first_reread_pass(tmp_path: Path) -> None:
    second = [(0, (), FailureKind.PARSE_DRIFT)]
    fetcher = SequenceFetcher(stable() + stable() + second)

    result, _store = run(tmp_path, fetcher)

    assert result.completion is PartitionCompletion.INCOMPLETE
    assert result.failure is FailureKind.PARSE_DRIFT
    assert result.reason is ConvergenceReason.VERIFICATION_FETCH_FAILED


def test_convergence_failure_poison_prevents_later_laundering_to_pass(tmp_path: Path) -> None:
    changed = [
        (0, records(("7", 0), ("6", 1)), None),
        (1, (), None),
    ]
    first_fetcher = SequenceFetcher(stable() + changed)
    first, store = run(tmp_path, first_fetcher)
    assert first.failure is FailureKind.CONVERGENCE_FAILED
    assert first.reason is ConvergenceReason.PAGE_BOUNDARY_DRIFT

    second_fetcher = SequenceFetcher(stable() + stable())
    second, _store = run(tmp_path, second_fetcher, store=store)

    assert second.completion is PartitionCompletion.INCOMPLETE
    assert second.failure is FailureKind.CONVERGENCE_FAILED
    assert second.reason is ConvergenceReason.PRIOR_CONVERGENCE_FAILURE_REQUIRES_NEW_RUN
    assert second.prior_failure_reason == ConvergenceReason.PAGE_BOUNDARY_DRIFT.value
    assert second_fetcher.requests == []


def test_convergence_failure_ledger_is_database_immutable(tmp_path: Path) -> None:
    changed = [
        (0, records(("7", 0), ("6", 1)), None),
        (1, (), None),
    ]
    result, store = run(tmp_path, SequenceFetcher(stable() + changed))
    assert result.failure is FailureKind.CONVERGENCE_FAILED

    with sqlite3.connect(store.path) as connection:
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            connection.execute(
                "UPDATE phase6_poisoned_snapshots SET reason = 'fake-pass'"
            )
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            connection.execute("DELETE FROM phase6_poisoned_snapshots")


def test_verification_cards_reuse_phase5_lineage_validation(tmp_path: Path) -> None:
    fetcher = BadVerificationFetcher()
    runner, _store = make_runner(tmp_path, fetcher)

    with pytest.raises(StoreIntegrityError, match="query lineage"):
        runner.run(
            run_id="run-ultra",
            scope_revision="scope-v1",
            query_id="q1",
            partition_id="moscow",
            base_url=BASE_URL,
            sorting="publication_time_desc",
            max_page=1,
        )


def test_safe_result_does_not_echo_query_values(tmp_path: Path) -> None:
    secret_marker = "DO_NOT_ECHO_ABC123"
    base_url = BASE_URL + f"&search_session_id={secret_marker}"
    fetcher = SequenceFetcher(stable() + stable() + stable())

    result, _store = run(tmp_path, fetcher, base_url=base_url)
    text = json.dumps(result.as_dict(), ensure_ascii=False, default=str)

    assert result.completion is PartitionCompletion.COMPLETE
    assert secret_marker not in text
    assert result.convergence_policy_version == CONVERGENCE_POLICY_VERSION
    assert result.convergence_fingerprint.startswith("sha256:")


def test_poison_fingerprint_mismatch_is_integrity_error_before_network(tmp_path: Path) -> None:
    fetcher = SequenceFetcher([])
    runner, store = make_runner(tmp_path, fetcher)
    with sqlite3.connect(store.path) as connection:
        connection.execute(
            """
            INSERT INTO phase6_poisoned_snapshots(
                run_id, query_id, partition_id, query_fingerprint,
                convergence_fingerprint, reason, terminal_empty_page,
                raw_card_count, unique_id_count, duplicate_id_count,
                verification_digest, detected_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "run-ultra",
                "q1",
                "moscow",
                "sha256:" + "0" * 64,
                "sha256:" + "1" * 64,
                ConvergenceReason.PAGE_BOUNDARY_DRIFT.value,
                1,
                2,
                2,
                0,
                None,
                "2026-08-21T14:00:00Z",
            ),
        )

    with pytest.raises(StoreIntegrityError, match="fingerprint"):
        runner.run(
            run_id="run-ultra",
            scope_revision="scope-v1",
            query_id="q1",
            partition_id="moscow",
            base_url=BASE_URL,
            sorting="publication_time_desc",
            max_page=1,
        )

    assert fetcher.requests == []
