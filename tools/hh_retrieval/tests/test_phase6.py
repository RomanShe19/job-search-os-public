from __future__ import annotations

from dataclasses import dataclass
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
from hh_retrieval.phase5 import RetrievalQueryRunner, SQLiteRetrievalStore
from hh_retrieval.phase6 import ConvergenceReason, PartitionConvergenceRunner

BASE_URL = "https://hh.ru/vacancies/project_manager?area=1&order_by=publication_time"
T0 = datetime(2026, 8, 21, 13, 0, tzinfo=timezone.utc)


@dataclass(frozen=True, slots=True)
class Step:
    page: int
    ids: tuple[str, ...] = ()
    published_minutes: tuple[int, ...] | None = None
    failure: FailureKind | None = None


class ScriptedFetcher:
    def __init__(self, steps: list[Step]) -> None:
        self.steps = list(steps)
        self.requests: list[SearchRequest] = []

    def fetch(self, request: SearchRequest) -> TransportAFetchOutcome:
        self.requests.append(request)
        if not self.steps:
            raise AssertionError("unexpected fetch")
        step = self.steps.pop(0)
        assert request.page_index == step.page
        if step.failure is not None:
            return TransportAFetchOutcome(
                page=ParsedSearchPage(
                    request=request,
                    cards=(),
                    completion=PageCompletion.FAILED,
                    failure=step.failure,
                ),
                attempts=1,
            )

        minutes = step.published_minutes
        if minutes is None:
            minutes = tuple(int(vacancy_id) for vacancy_id in step.ids)
        assert len(minutes) == len(step.ids)
        cards = tuple(
            make_card(
                vacancy_id,
                query_id=request.query_id,
                published_at=T0 - timedelta(minutes=minute),
            )
            for vacancy_id, minute in zip(step.ids, minutes, strict=True)
        )
        return TransportAFetchOutcome(
            page=ParsedSearchPage(
                request=request,
                cards=cards,
                completion=PageCompletion.OK,
                failure=None,
            ),
            attempts=1,
        )


def make_card(
    vacancy_id: str,
    *,
    query_id: str = "q1",
    published_at: datetime | None,
) -> RawVacancyCard:
    return RawVacancyCard(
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
        source_query_ids=(query_id,),
        transport="transport_a",
    )


def stable_sweep() -> list[Step]:
    return [
        Step(0, ("6", "5"), (0, 1)),
        Step(1, ("4", "3"), (2, 3)),
        Step(2, ()),
    ]


def kwargs(**overrides: object) -> dict[str, object]:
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


def make_runner(
    tmp_path: Path,
    fetcher: ScriptedFetcher,
    *,
    store: SQLiteRetrievalStore | None = None,
) -> tuple[PartitionConvergenceRunner, SQLiteRetrievalStore, list[float]]:
    actual_store = store or SQLiteRetrievalStore(tmp_path / "phase6.sqlite3")
    sleeps: list[float] = []
    runner = PartitionConvergenceRunner(
        fetcher=fetcher,
        store=actual_store,
        sleeper=sleeps.append,
    )
    return runner, actual_store, sleeps


def test_stable_traversal_and_two_exact_rereads_complete_partition(tmp_path: Path) -> None:
    fetcher = ScriptedFetcher(stable_sweep() + stable_sweep() + stable_sweep())
    runner, store, sleeps = make_runner(tmp_path, fetcher)

    result = runner.run(**kwargs())

    assert result.completion is PartitionCompletion.COMPLETE
    assert result.failure is None
    assert result.reason is ConvergenceReason.STABLE_FULL_REREAD
    assert result.terminal_empty_page == 2
    assert result.raw_card_count == 4
    assert result.unique_id_count == 4
    assert result.duplicate_id_count == 0
    assert result.traversal_pages_fetched == (0, 1, 2)
    assert result.verification_pages == (0, 1, 2, 0, 1, 2)
    assert [page.card_count for page in result.page_evidence] == [2, 2, 0]
    assert store.seen_ids(run_id="run1", query_id="q1", partition_id="moscow") == (
        "3",
        "4",
        "5",
        "6",
    )
    assert len(fetcher.requests) == 9
    assert sleeps == [2.0] * 8


def test_valid_empty_partition_is_complete_only_after_two_stable_empty_reads(tmp_path: Path) -> None:
    fetcher = ScriptedFetcher([Step(0, ()), Step(0, ()), Step(0, ())])
    runner, _store, sleeps = make_runner(tmp_path, fetcher)

    result = runner.run(**kwargs(max_page=0))

    assert result.completion is PartitionCompletion.COMPLETE
    assert result.terminal_empty_page == 0
    assert result.raw_card_count == 0
    assert result.unique_id_count == 0
    assert result.reason is ConvergenceReason.STABLE_FULL_REREAD
    assert sleeps == [2.0, 2.0]


def test_dropped_page_never_completes_partition(tmp_path: Path) -> None:
    fetcher = ScriptedFetcher(
        [
            Step(0, ("6", "5"), (0, 1)),
            Step(1, failure=FailureKind.PAGE_PARTIAL),
        ]
    )
    runner, _store, _sleeps = make_runner(tmp_path, fetcher)

    result = runner.run(**kwargs())

    assert result.completion is PartitionCompletion.INCOMPLETE
    assert result.failure is FailureKind.PAGE_PARTIAL
    assert result.reason is ConvergenceReason.TRAVERSAL_FAILED
    assert len(fetcher.requests) == 2


def test_duplicate_page_is_convergence_failure(tmp_path: Path) -> None:
    duplicate = [
        Step(0, ("6", "5"), (0, 1)),
        Step(1, ("6", "5"), (0, 1)),
        Step(2, ()),
    ]
    fetcher = ScriptedFetcher(duplicate + duplicate)
    runner, _store, _sleeps = make_runner(tmp_path, fetcher)

    result = runner.run(**kwargs())

    assert result.completion is PartitionCompletion.INCOMPLETE
    assert result.failure is FailureKind.CONVERGENCE_FAILED
    assert result.reason is ConvergenceReason.DUPLICATE_ID_ACROSS_PAGES
    assert result.duplicate_id_count == 2


def test_reordered_page_between_traversal_and_reread_fails_closed(tmp_path: Path) -> None:
    traversal = [
        Step(0, ("6", "5"), (0, 0)),
        Step(1, ("4", "3"), (1, 2)),
        Step(2, ()),
    ]
    reread = [
        Step(0, ("5", "6"), (0, 0)),
        Step(1, ("4", "3"), (1, 2)),
        Step(2, ()),
    ]
    fetcher = ScriptedFetcher(traversal + reread)
    runner, _store, _sleeps = make_runner(tmp_path, fetcher)

    result = runner.run(**kwargs())

    assert result.completion is PartitionCompletion.INCOMPLETE
    assert result.failure is FailureKind.CONVERGENCE_FAILED
    assert result.reason is ConvergenceReason.REORDERED_PAGE


def test_inserted_records_mid_run_are_detected_by_exact_reread(tmp_path: Path) -> None:
    changed = [
        Step(0, ("7", "6"), (0, 1)),
        Step(1, ("5", "4"), (2, 3)),
        Step(2, ()),
    ]
    fetcher = ScriptedFetcher(stable_sweep() + changed)
    runner, _store, _sleeps = make_runner(tmp_path, fetcher)

    result = runner.run(**kwargs())

    assert result.completion is PartitionCompletion.INCOMPLETE
    assert result.failure is FailureKind.CONVERGENCE_FAILED
    assert result.reason is ConvergenceReason.PAGE_BOUNDARY_DRIFT


def test_deleted_records_mid_run_are_detected_by_exact_reread(tmp_path: Path) -> None:
    changed = [
        Step(0, ("6",), (0,)),
        Step(1, ("4", "3"), (2, 3)),
        Step(2, ()),
    ]
    fetcher = ScriptedFetcher(stable_sweep() + changed)
    runner, _store, _sleeps = make_runner(tmp_path, fetcher)

    result = runner.run(**kwargs())

    assert result.completion is PartitionCompletion.INCOMPLETE
    assert result.failure is FailureKind.CONVERGENCE_FAILED
    assert result.reason is ConvergenceReason.PAGE_BOUNDARY_DRIFT


def test_nonempty_after_empty_boundary_is_never_complete(tmp_path: Path) -> None:
    unstable = [
        Step(0, ("6", "5"), (0, 1)),
        Step(1, ()),
        Step(2, ("4",), (2,)),
    ]
    fetcher = ScriptedFetcher(unstable + unstable)
    runner, _store, _sleeps = make_runner(tmp_path, fetcher)

    result = runner.run(**kwargs())

    assert result.completion is PartitionCompletion.INCOMPLETE
    assert result.failure is FailureKind.CONVERGENCE_FAILED
    assert result.reason is ConvergenceReason.NONEMPTY_AFTER_EMPTY_BOUNDARY


def test_no_empty_boundary_within_declared_range_is_not_complete(tmp_path: Path) -> None:
    no_empty = [
        Step(0, ("6", "5"), (0, 1)),
        Step(1, ("4", "3"), (2, 3)),
        Step(2, ("2", "1"), (4, 5)),
    ]
    fetcher = ScriptedFetcher(no_empty + no_empty)
    runner, _store, _sleeps = make_runner(tmp_path, fetcher)

    result = runner.run(**kwargs())

    assert result.completion is PartitionCompletion.INCOMPLETE
    assert result.failure is FailureKind.CONVERGENCE_FAILED
    assert result.reason is ConvergenceReason.NO_EMPTY_BOUNDARY_WITHIN_DECLARED_RANGE


def test_inconsistent_publication_order_is_not_complete(tmp_path: Path) -> None:
    bad_order = [
        Step(0, ("6", "5"), (2, 0)),
        Step(1, ("4", "3"), (3, 4)),
        Step(2, ()),
    ]
    fetcher = ScriptedFetcher(bad_order + bad_order)
    runner, _store, _sleeps = make_runner(tmp_path, fetcher)

    result = runner.run(**kwargs())

    assert result.completion is PartitionCompletion.INCOMPLETE
    assert result.failure is FailureKind.CONVERGENCE_FAILED
    assert result.reason is ConvergenceReason.ORDERING_INCONSISTENT


def test_parser_drift_in_traversal_is_partition_incomplete(tmp_path: Path) -> None:
    fetcher = ScriptedFetcher([Step(0, failure=FailureKind.PARSE_DRIFT)])
    runner, _store, _sleeps = make_runner(tmp_path, fetcher)

    result = runner.run(**kwargs())

    assert result.completion is PartitionCompletion.INCOMPLETE
    assert result.failure is FailureKind.PARSE_DRIFT
    assert result.reason is ConvergenceReason.TRAVERSAL_FAILED


def test_session_expiry_during_verification_is_partition_incomplete(tmp_path: Path) -> None:
    fetcher = ScriptedFetcher(stable_sweep() + [Step(0, failure=FailureKind.SESSION_EXPIRED)])
    runner, _store, _sleeps = make_runner(tmp_path, fetcher)

    result = runner.run(**kwargs())

    assert result.completion is PartitionCompletion.INCOMPLETE
    assert result.failure is FailureKind.SESSION_EXPIRED
    assert result.reason is ConvergenceReason.VERIFICATION_FETCH_FAILED


def test_resumed_phase5_snapshot_can_converge_via_two_full_rereads(tmp_path: Path) -> None:
    store = SQLiteRetrievalStore(tmp_path / "phase6.sqlite3")
    first_fetcher = ScriptedFetcher(
        [
            Step(0, ("6", "5"), (0, 1)),
            Step(1, failure=FailureKind.TRANSPORT_HTTP_FAILED),
        ]
    )
    first_runner = RetrievalQueryRunner(fetcher=first_fetcher, store=store, sleeper=lambda _: None)
    interrupted = first_runner.run(**kwargs())
    assert interrupted.last_completed_page == 0

    resume_steps = [
        Step(1, ("4", "3"), (2, 3)),
        Step(2, ()),
    ]
    fetcher = ScriptedFetcher(resume_steps + stable_sweep() + stable_sweep())
    runner, _store, _sleeps = make_runner(tmp_path, fetcher, store=store)

    result = runner.run(**kwargs())

    assert result.completion is PartitionCompletion.COMPLETE
    assert result.traversal_pages_fetched == (1, 2)
    assert result.reason is ConvergenceReason.STABLE_FULL_REREAD


@pytest.mark.parametrize(
    "failure",
    [
        FailureKind.PAGE_PARTIAL,
        FailureKind.PARSE_DRIFT,
        FailureKind.SESSION_EXPIRED,
        FailureKind.SESSION_CHALLENGED,
        FailureKind.RATE_LIMITED,
        FailureKind.CIRCUIT_OPEN,
        FailureKind.TRANSPORT_HTTP_FAILED,
    ],
)
def test_no_partial_or_stop_failure_can_yield_partition_complete(
    tmp_path: Path,
    failure: FailureKind,
) -> None:
    fetcher = ScriptedFetcher([Step(0, failure=failure)])
    runner, _store, _sleeps = make_runner(tmp_path, fetcher)

    result = runner.run(**kwargs())

    assert result.completion is PartitionCompletion.INCOMPLETE
    assert result.complete is False
    assert result.failure is failure
