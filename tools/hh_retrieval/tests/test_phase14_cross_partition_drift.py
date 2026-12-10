from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from hh_retrieval.phase5 import SQLiteRetrievalStore
from hh_retrieval.phase14 import Phase14IntegrityError, build_handoff_candidates
from hh_retrieval.phase18 import unique_run_cards

RUN_ID = "phase14-cross-partition-drift"
SCOPE = "hh-operator-v1"
VACANCY_ID = "136953155"


def _install_snapshot(connection: sqlite3.Connection, *, query_id: str, partition_id: str) -> None:
    connection.execute(
        """
        INSERT INTO snapshots(
            run_id, query_id, partition_id, scope_revision,
            query_fingerprint, created_at
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            RUN_ID,
            query_id,
            partition_id,
            SCOPE,
            "sha256:" + ("a" if query_id.endswith("a") else "b") * 64,
            "2026-09-03T12:00:00+00:00",
        ),
    )


def _install_observation(
    connection: sqlite3.Connection,
    *,
    query_id: str,
    partition_id: str,
    observed_at: str,
    title: str,
    company_name: str,
    area: str,
    exact_url: str,
    work_format: str | None,
    salary: str | None,
    published_at: str | None,
    updated_at: str | None,
) -> None:
    connection.execute(
        """
        INSERT INTO observations(
            run_id, query_id, partition_id, observed_at, vacancy_id, title,
            company_name, company_id, area, exact_url, work_format, salary,
            published_at, updated_at, source_query_ids, transport
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            RUN_ID,
            query_id,
            partition_id,
            observed_at,
            VACANCY_ID,
            title,
            company_name,
            "42",
            area,
            exact_url,
            work_format,
            salary,
            published_at,
            updated_at,
            json.dumps([query_id], separators=(",", ":")),
            "transport_a",
        ),
    )


def _store_with_two_partitions(path: Path) -> SQLiteRetrievalStore:
    store = SQLiteRetrievalStore(path)
    with sqlite3.connect(path) as connection:
        _install_snapshot(connection, query_id="query-a", partition_id="partition-a")
        _install_snapshot(connection, query_id="query-b", partition_id="partition-b")
    return store


def test_phase14_uses_same_latest_durable_observation_as_phase18_when_content_mutates(
    tmp_path: Path,
) -> None:
    store = _store_with_two_partitions(tmp_path / "retrieval.sqlite3")
    url = f"https://hh.ru/vacancy/{VACANCY_ID}"

    with sqlite3.connect(store.path) as connection:
        _install_observation(
            connection,
            query_id="query-a",
            partition_id="partition-a",
            observed_at="2026-09-03T12:05:00+00:00",
            title="Initial title",
            company_name="Initial company",
            area="Москва",
            exact_url=url,
            work_format="REMOTE",
            salary="100000",
            published_at="2026-09-03T11:10:01+00:00",
            updated_at=None,
        )
        _install_observation(
            connection,
            query_id="query-b",
            partition_id="partition-b",
            observed_at="2026-09-03T12:18:00+00:00",
            title="Updated title",
            company_name="Updated company",
            area="Санкт-Петербург",
            exact_url=url,
            work_format="HYBRID",
            salary="150000",
            published_at="2026-09-03T11:11:01+00:00",
            updated_at="2026-09-03T12:17:00+00:00",
        )

    candidate = build_handoff_candidates(
        retrieval_store_path=store.path,
        run_id=RUN_ID,
    )[0]
    phase18_card = unique_run_cards(
        store,
        run_id=RUN_ID,
        scope_revision=SCOPE,
    )[0]

    assert candidate.vacancy_id == phase18_card.vacancy_id == VACANCY_ID
    assert candidate.title == phase18_card.title == "Updated title"
    assert candidate.company_name == phase18_card.company_name == "Updated company"
    assert candidate.area == phase18_card.area == "Санкт-Петербург"
    assert candidate.work_format == phase18_card.work_format == "HYBRID"
    assert candidate.salary == phase18_card.salary == "150000"
    assert candidate.published_at == phase18_card.published_at.isoformat()
    assert candidate.updated_at == phase18_card.updated_at.isoformat()
    assert len(candidate.retrieval_lineage) == 2
    assert candidate.retrieval_lineage[0].query_id == "query-b"
    assert candidate.retrieval_lineage[1].query_id == "query-a"


def test_phase14_still_fails_closed_when_one_vacancy_id_has_conflicting_canonical_urls(
    tmp_path: Path,
) -> None:
    store = _store_with_two_partitions(tmp_path / "retrieval.sqlite3")

    with sqlite3.connect(store.path) as connection:
        _install_observation(
            connection,
            query_id="query-a",
            partition_id="partition-a",
            observed_at="2026-09-03T12:05:00+00:00",
            title="Project Manager",
            company_name="Example",
            area="Москва",
            exact_url=f"https://hh.ru/vacancy/{VACANCY_ID}",
            work_format="REMOTE",
            salary=None,
            published_at="2026-09-03T11:10:01+00:00",
            updated_at=None,
        )
        _install_observation(
            connection,
            query_id="query-b",
            partition_id="partition-b",
            observed_at="2026-09-03T12:18:00+00:00",
            title="Project Manager",
            company_name="Example",
            area="Москва",
            exact_url=f"https://spb.hh.ru/vacancy/{VACANCY_ID}",
            work_format="REMOTE",
            salary=None,
            published_at="2026-09-03T11:10:01+00:00",
            updated_at=None,
        )

    with pytest.raises(Phase14IntegrityError, match="conflicting canonical URLs"):
        build_handoff_candidates(
            retrieval_store_path=store.path,
            run_id=RUN_ID,
        )
