from __future__ import annotations

from datetime import UTC, datetime

import pytest

from hh_retrieval import phase16
from hh_retrieval.phase10 import ExactSourceKind, ExactVacancyStatus, FullJDEvidence


def _base() -> dict[str, object]:
    return {
        "vacancy_id": "100000001",
        "exact_url": "https://hh.ru/vacancy/100000001",
        "title": "Old search-card title",
        "company_name": "Old search-card employer",
        "retrieved_at": "2026-08-25T10:00:00Z",
        "geography_eligibility": "PENDING",
        "work_from_russia": "PENDING",
        "scope_eligibility": "PENDING",
        "eligibility": "PENDING",
        "fit": "PENDING",
        "duplicate_check": "PENDING_PIPELINE_HISTORY",
        "cv_adaptation": "PENDING",
    }


def _evidence(*, exact_url: str = "https://hh.ru/vacancy/100000001") -> FullJDEvidence:
    return FullJDEvidence(
        vacancy_id="100000001",
        exact_url=exact_url,
        title="Fresh exact-page title",
        company_name="Fresh exact-page employer",
        description="Exact JD",
        retrieved_at=datetime(2026, 8, 26, 18, 0, tzinfo=UTC),
        vacancy_status=ExactVacancyStatus.LIVE,
        source_kind=ExactSourceKind.AUTOMATED_HH_HTML,
    )


def _progress(evidence: FullJDEvidence) -> phase16._ProgressRecord:
    return phase16._ProgressRecord(
        result_digest="sha256:" + "1" * 64,
        input_digest="sha256:" + "2" * 64,
        vacancy_id=evidence.vacancy_id,
        evidence_digest=evidence.evidence_digest,
        vacancy_status=evidence.vacancy_status.value,
        verified_at=evidence.retrieved_at,
    )


def test_phase16_accepts_mutable_title_company_drift_already_accepted_by_phase15() -> None:
    evidence = _evidence()
    progress = _progress(evidence)

    phase16._validate_binding(base=_base(), progress=progress, evidence=evidence)
    row = phase16._terminal_row(_base(), progress, evidence)

    assert row["title"] == evidence.title
    assert row["company_name"] == evidence.company_name


def test_phase16_still_rejects_exact_url_identity_drift() -> None:
    evidence = _evidence(exact_url="https://spb.hh.ru/vacancy/100000001")
    progress = _progress(evidence)

    with pytest.raises(phase16.Phase16IntegrityError, match="identity"):
        phase16._validate_binding(base=_base(), progress=progress, evidence=evidence)
