from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from hh_retrieval.phase10 import (
    ExactFetchOutcome,
    ExactSourceKind,
    ExactVacancyStatus,
    FullJDEvidence,
    Phase10GroundTruthStore,
)
from hh_retrieval.phase15 import (
    PHASE15_STATE_COMPLETE,
    Phase15IntegrityError,
    Phase15ProgressStore,
    validate_phase14_input,
    verify_candidates,
)


def _write_candidate(tmp_path: Path, *, retrieved_at: datetime):
    row = {
        "schema_version": 1,
        "integration_revision": "phase14-sourcing-handoff-v1",
        "source": "HH",
        "source_class": "HH",
        "vacancy_id": "101",
        "company_name": "Company Search Card",
        "title": "Project Manager",
        "exact_url": "https://hh.ru/vacancy/101",
        "retrieved_at": retrieved_at.isoformat().replace("+00:00", "Z"),
        "verified_at": None,
        "live_status": "UNVERIFIED",
        "area": "Москва",
        "work_format": None,
        "salary": None,
        "published_at": None,
        "updated_at": None,
        "full_jd": None,
        "full_jd_source_kind": None,
        "source_run_id": "phase14-test",
        "retrieval_lineage": [],
        "completeness_context": "MVP_BOUNDED_RETRIEVAL_ACCEPTED_WITH_KNOWN_LIMITATION",
        "geography_eligibility": "PENDING",
        "work_from_russia": "PENDING",
        "scope_eligibility": "PENDING",
        "eligibility": "PENDING",
        "fit": "PENDING",
        "duplicate_check": "PENDING_PIPELINE_HISTORY",
        "cv_adaptation": "PENDING",
        "handoff_state": "NORMALIZED",
    }
    text = json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    handoff = tmp_path / "handoff.jsonl"
    handoff.write_text(text, encoding="utf-8", newline="\n")
    digest = "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
    report = tmp_path / "safe-report.json"
    report.write_text(
        json.dumps(
            {
                "candidate_count": 1,
                "output_digest": digest,
                "pipeline_write_count": 0,
                "ready_write_count": 0,
                "network_requests_performed": 0,
            },
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    candidates, actual_digest = validate_phase14_input(
        handoff_path=handoff,
        safe_report_path=report,
    )
    assert actual_digest == digest
    return candidates[0], digest


@dataclass
class _Circuit:
    is_open: bool = False
    failure: object | None = None


class _Fetcher:
    def __init__(self, outcome: ExactFetchOutcome) -> None:
        self.outcome = outcome
        self.circuit = _Circuit()

    def fetch(self, request):
        return self.outcome


def _run(tmp_path: Path, candidate, digest: str, evidence: FullJDEvidence):
    phase10 = Phase10GroundTruthStore(tmp_path / "phase10.sqlite3")
    progress = Phase15ProgressStore((tmp_path / "progress.sqlite3").resolve())
    return verify_candidates(
        candidates=[candidate],
        input_candidate_count=1,
        excluded_count=0,
        input_digest=digest,
        phase10_store=phase10,
        progress_store=progress,
        fetcher=_Fetcher(ExactFetchOutcome(evidence, None, 1)),
        reuse_ttl=timedelta(hours=24),
        inter_request_delay_seconds=2.0,
        clock=lambda: evidence.retrieved_at,
        sleeper=lambda _: None,
    )


def test_phase15_accepts_mutable_title_and_company_drift_from_fresh_exact_source(
    tmp_path: Path,
) -> None:
    observed = datetime(2026, 8, 24, 12, 0, tzinfo=UTC)
    candidate, digest = _write_candidate(tmp_path, retrieved_at=observed)
    fresh = observed + timedelta(days=1)
    evidence = FullJDEvidence(
        vacancy_id=candidate.vacancy_id,
        exact_url=candidate.exact_url,
        title="Senior Project Manager",
        company_name="Company Legal Name LLC",
        description="<p>Current exact JD</p>",
        retrieved_at=fresh,
        vacancy_status=ExactVacancyStatus.LIVE,
        source_kind=ExactSourceKind.AUTOMATED_HH_HTML,
    )

    report = _run(tmp_path, candidate, digest, evidence)

    assert report.state == PHASE15_STATE_COMPLETE
    assert report.live_count == 1
    assert report.network_requests_performed == 1


def test_phase15_still_rejects_exact_identity_drift(tmp_path: Path) -> None:
    observed = datetime(2026, 8, 24, 12, 0, tzinfo=UTC)
    candidate, digest = _write_candidate(tmp_path, retrieved_at=observed)
    fresh = observed + timedelta(days=1)
    evidence = FullJDEvidence(
        vacancy_id=candidate.vacancy_id,
        exact_url="https://spb.hh.ru/vacancy/101",
        title=candidate.title,
        company_name=candidate.company_name,
        description="<p>Current exact JD</p>",
        retrieved_at=fresh,
        vacancy_status=ExactVacancyStatus.LIVE,
        source_kind=ExactSourceKind.AUTOMATED_HH_HTML,
    )

    with pytest.raises(Phase15IntegrityError, match="identity"):
        _run(tmp_path, candidate, digest, evidence)


def test_phase15_still_rejects_exact_evidence_predating_phase14_observation(
    tmp_path: Path,
) -> None:
    observed = datetime(2026, 8, 25, 12, 0, tzinfo=UTC)
    candidate, digest = _write_candidate(tmp_path, retrieved_at=observed)
    stale = observed - timedelta(hours=1)
    evidence = FullJDEvidence(
        vacancy_id=candidate.vacancy_id,
        exact_url=candidate.exact_url,
        title=candidate.title,
        company_name=candidate.company_name,
        description="<p>Stale exact JD</p>",
        retrieved_at=stale,
        vacancy_status=ExactVacancyStatus.LIVE,
        source_kind=ExactSourceKind.AUTOMATED_HH_HTML,
    )

    with pytest.raises(Phase15IntegrityError, match="predates"):
        _run(tmp_path, candidate, digest, evidence)
