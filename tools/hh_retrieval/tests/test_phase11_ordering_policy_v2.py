from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from hh_retrieval.contracts import PageCompletion, ParsedSearchPage, PartitionCompletion, RawVacancyCard, SearchRequest
from hh_retrieval.phase3 import TransportAFetchOutcome
from hh_retrieval.phase5 import SQLiteRetrievalStore
from hh_retrieval.phase6 import ConvergenceReason
from hh_retrieval.phase11_site_convergence import (
    CONVERGENCE_POLICY_SITE_STABLE_REREAD_V2,
    SiteStablePartitionConvergenceRunner,
)

BASE_URL = "https://hh.ru/search/vacancy?text=IT+Project+Manager&area=113&order_by=publication_time&no_magic=true"
T0 = datetime(2026, 8, 24, 7, 0, tzinfo=timezone.utc)


@dataclass(frozen=True, slots=True)
class Step:
    page: int
    ids: tuple[str, ...]
    published_minutes: tuple[int, ...]


class ScriptedFetcher:
    def __init__(self, steps: list[Step]) -> None:
        self.steps = list(steps)

    def fetch(self, request: SearchRequest) -> TransportAFetchOutcome:
        step = self.steps.pop(0)
        assert step.page == request.page_index
        cards = tuple(
            RawVacancyCard(
                vacancy_id=vacancy_id,
                title=f"PM {vacancy_id}",
                company_name="Example",
                company_id="42",
                area="Россия",
                exact_url=f"https://hh.ru/vacancy/{vacancy_id}",
                work_format="REMOTE",
                salary=None,
                published_at=T0 - timedelta(minutes=minutes),
                updated_at=None,
                retrieved_at=T0,
                source_query_ids=(request.query_id,),
                transport="transport_a",
            )
            for vacancy_id, minutes in zip(step.ids, step.published_minutes, strict=True)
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


def promoted_surface_sweep() -> list[Step]:
    # Deliberately non-monotonic by publication time: a promoted/newer vacancy can follow an older one.
    return [
        Step(0, ("10", "11"), (5, 1)),
        Step(1, ("12",), (7,)),
        Step(2, (), ()),
    ]


def test_site_stable_reread_v2_accepts_stable_non_monotonic_publication_order(tmp_path: Path) -> None:
    sweep = promoted_surface_sweep()
    fetcher = ScriptedFetcher(sweep + sweep + sweep)
    runner = SiteStablePartitionConvergenceRunner(
        fetcher=fetcher,
        store=SQLiteRetrievalStore(tmp_path / "v2.sqlite3"),
        sleeper=lambda _: None,
    )

    result = runner.run(
        run_id="run-v2",
        scope_revision="phase11-remediation-v2",
        query_id="p11r-it-project-manager",
        partition_id="russia_remote",
        base_url=BASE_URL,
        sorting="publication_time_desc",
        max_page=2,
    )

    assert result.completion is PartitionCompletion.COMPLETE
    assert result.reason is ConvergenceReason.STABLE_FULL_REREAD
    assert result.convergence_policy_version == CONVERGENCE_POLICY_SITE_STABLE_REREAD_V2
    assert result.unique_id_count == 3


def test_site_stable_reread_v2_still_requires_exact_sequence_stability(tmp_path: Path) -> None:
    traversal = promoted_surface_sweep()
    changed = [
        Step(0, ("11", "10"), (1, 5)),
        Step(1, ("12",), (7,)),
        Step(2, (), ()),
    ]
    fetcher = ScriptedFetcher(traversal + changed)
    runner = SiteStablePartitionConvergenceRunner(
        fetcher=fetcher,
        store=SQLiteRetrievalStore(tmp_path / "v2-drift.sqlite3"),
        sleeper=lambda _: None,
    )

    result = runner.run(
        run_id="run-v2-drift",
        scope_revision="phase11-remediation-v2",
        query_id="p11r-it-project-manager",
        partition_id="russia_remote",
        base_url=BASE_URL,
        sorting="publication_time_desc",
        max_page=2,
    )

    assert result.completion is PartitionCompletion.INCOMPLETE
    assert result.reason is ConvergenceReason.REORDERED_PAGE
