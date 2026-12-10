from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from hh_retrieval import phase16
from hh_retrieval.phase10 import ExactSourceKind, ExactVacancyStatus, FullJDEvidence
from hh_retrieval.phase15 import Phase15ProgressStore


def _evidence() -> FullJDEvidence:
    return FullJDEvidence(
        vacancy_id="100000001",
        exact_url="https://hh.ru/vacancy/100000001",
        title="Project Manager",
        company_name="Example Co",
        description="Exact JD",
        retrieved_at=datetime(2026, 8, 26, 18, 0, tzinfo=UTC),
        vacancy_status=ExactVacancyStatus.LIVE,
        source_kind=ExactSourceKind.AUTOMATED_HH_HTML,
    )


def test_phase16_recomputes_the_exact_digest_written_by_phase15(tmp_path: Path) -> None:
    evidence = _evidence()
    input_digest = "sha256:" + "3" * 64
    store_path = tmp_path / "phase15.sqlite3"

    expected = Phase15ProgressStore(store_path).record(
        input_digest=input_digest,
        evidence=evidence,
    )
    with sqlite3.connect(store_path) as connection:
        stored_verified_at = connection.execute(
            "SELECT verified_at FROM verified_results WHERE result_digest = ?",
            (expected,),
        ).fetchone()[0]

    actual = phase16._progress_result_digest(
        input_digest=input_digest,
        vacancy_id=evidence.vacancy_id,
        evidence_digest=evidence.evidence_digest,
        vacancy_status=evidence.vacancy_status.value,
        verified_at=phase16._datetime_text(evidence.retrieved_at),
    )

    assert stored_verified_at == "2026-08-26T18:00:00Z"
    assert actual == expected
