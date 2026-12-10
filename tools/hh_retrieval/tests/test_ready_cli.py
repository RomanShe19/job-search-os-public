from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from hh_retrieval.ready_cli import ReadySurfaceError, load_current_ready_rows
from hh_retrieval.verification_models import VerificationCandidateState, VerificationDecisionRow
from hh_retrieval.verification_state import (
    create_verification_run,
    validate_verification_root,
    write_verification_artifacts,
)

NOW = datetime(2026, 9, 9, 9, 0, tzinfo=UTC)


def _write_ready_run(root: Path, verification_id: str, *, vacancy_id: str, verified_at: datetime) -> None:
    create_verification_run(root, verification_id)
    decision = VerificationDecisionRow(
        vacancy_id=vacancy_id,
        qualification_state="ACTIONABLE",
        state=VerificationCandidateState.READY,
        exact_url=f"https://hh.ru/vacancy/{vacancy_id}",
        title="Delivery Manager",
        company_name="Example",
        vacancy_status="LIVE",
        verified_at=verified_at.isoformat(),
        evidence_digest="sha256:" + "a" * 64,
        source_failure=None,
        semantic_failure=None,
    )
    handoff = {
        "schema_version": 1,
        "verification_id": verification_id,
        "vacancy_id": vacancy_id,
        "company_name": "Example",
        "vacancy_title": "Delivery Manager",
        "exact_url": f"https://hh.ru/vacancy/{vacancy_id}",
        "source": "HH",
        "source_class": "HH",
        "live_status": "LIVE",
        "verified_at": verified_at.isoformat(),
        "geography_eligibility": "PASS",
        "work_from_russia": "CONFIRMED",
        "scope_eligibility": "PASS",
        "eligibility": "PASS",
        "fit": "APPLY",
        "duplicate_check": "PASS",
        "readiness": "READY",
        "cv_adaptation": "NONE",
        "cover_letter_draft": "Vacancy-specific synthetic draft.",
        "final_verifier": "PASS",
        "evidence_digest": "sha256:" + "a" * 64,
    }
    write_verification_artifacts(
        root,
        verification_id,
        rows=[decision],
        manifest={"state": "COMPLETE", "completed_at": verified_at.isoformat()},
        pipeline_rows=[handoff],
    )


def _write_non_ready_run(
    root: Path,
    verification_id: str,
    *,
    vacancy_id: str,
    completed_at: datetime,
) -> None:
    create_verification_run(root, verification_id)
    decision = VerificationDecisionRow(
        vacancy_id=vacancy_id,
        qualification_state="ACTIONABLE",
        state=VerificationCandidateState.SKIP_CLOSED,
        exact_url=f"https://hh.ru/vacancy/{vacancy_id}",
        title="Delivery Manager",
        company_name="Example",
        vacancy_status="CLOSED",
        verified_at=completed_at.isoformat(),
        evidence_digest="sha256:" + "b" * 64,
        source_failure=None,
        semantic_failure=None,
    )
    write_verification_artifacts(
        root,
        verification_id,
        rows=[decision],
        manifest={"state": "COMPLETE", "completed_at": completed_at.isoformat()},
        pipeline_rows=[],
    )


def test_ready_surface_returns_only_current_validated_rows(tmp_path: Path) -> None:
    root = validate_verification_root(tmp_path / "verification")
    _write_ready_run(root, "verify-20260909T080000-a1", vacancy_id="101", verified_at=NOW - timedelta(hours=1))
    _write_ready_run(root, "verify-20260908T070000-b2", vacancy_id="202", verified_at=NOW - timedelta(hours=26))

    rows = load_current_ready_rows(root, now=NOW)

    assert [row["vacancy_id"] for row in rows] == ["101"]


def test_ready_surface_deduplicates_by_newest_exact_identity(tmp_path: Path) -> None:
    root = validate_verification_root(tmp_path / "verification")
    _write_ready_run(root, "verify-20260909T070000-a1", vacancy_id="101", verified_at=NOW - timedelta(hours=2))
    _write_ready_run(root, "verify-20260909T080000-b2", vacancy_id="101", verified_at=NOW - timedelta(hours=1))

    rows = load_current_ready_rows(root, now=NOW)

    assert len(rows) == 1
    assert rows[0]["verification_id"] == "verify-20260909T080000-b2"


def test_newer_non_ready_result_invalidates_older_ready(tmp_path: Path) -> None:
    root = validate_verification_root(tmp_path / "verification")
    _write_ready_run(root, "verify-20260909T070000-a1", vacancy_id="101", verified_at=NOW - timedelta(hours=2))
    _write_non_ready_run(
        root,
        "verify-20260909T083000-b2",
        vacancy_id="101",
        completed_at=NOW - timedelta(minutes=30),
    )

    assert load_current_ready_rows(root, now=NOW) == ()


def test_ready_surface_does_not_create_missing_runtime_root(tmp_path: Path) -> None:
    missing = tmp_path / "missing"

    assert load_current_ready_rows(missing, now=NOW) == ()
    assert not missing.exists()


def test_ready_surface_fails_closed_on_tampered_handoff(tmp_path: Path) -> None:
    root = validate_verification_root(tmp_path / "verification")
    verification_id = "verify-20260909T080000-a1"
    _write_ready_run(root, verification_id, vacancy_id="101", verified_at=NOW - timedelta(hours=1))
    pipeline_path = root / "runs" / verification_id / "pipeline_handoff.jsonl"
    pipeline_path.write_text("{}\n", encoding="utf-8")

    with pytest.raises(ReadySurfaceError):
        load_current_ready_rows(root, now=NOW)
