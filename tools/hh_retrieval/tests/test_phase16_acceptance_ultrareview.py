from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hh_retrieval import phase16
from hh_retrieval.phase10 import ExactSourceKind, ExactVacancyStatus, FullJDEvidence
from hh_retrieval.phase15 import PHASE15_REVISION, Phase15ProgressStore
from hh_retrieval.phase16_acceptance import (
    Phase16AcceptanceError,
    resolve_phase15_acceptance,
)


def _report(input_digest: str, *, pipeline_write_count: int = 0) -> dict[str, object]:
    return {
        "state": "PHASE15_VERIFICATION_PARTIAL",
        "revision": PHASE15_REVISION,
        "input_digest": input_digest,
        "input_candidate_count": 3,
        "excluded_count": 1,
        "target_count": 2,
        "terminal_count": 1,
        "live_count": 1,
        "closed_count": 0,
        "archived_count": 0,
        "unresolved_count": 1,
        "remaining_unattempted_count": 0,
        "reused_count": 1,
        "network_requests_performed": 2,
        "session_state": "SESSION_READY",
        "circuit_open": False,
        "circuit_failure": None,
        "failure_counts": {"TRANSPORT_HTTP_FAILED": 1},
        "pipeline_write_count": pipeline_write_count,
        "ready_write_count": 0,
        "cv_fork_count": 0,
        "cover_letter_count": 0,
        "auto_apply_count": 0,
    }


def _config(tmp_path: Path, safe_dir: Path) -> Path:
    config = tmp_path / "config.json"
    config.write_text(
        json.dumps(
            {
                "safe_report_dir": str(safe_dir),
                "reuse_ttl_hours": 24.0,
            }
        ),
        encoding="utf-8",
    )
    return config


def test_phase16_acceptance_resolver_rejects_side_effectful_safe_report(tmp_path: Path) -> None:
    digest = "sha256:" + "3" * 64
    safe_dir = tmp_path / "reports"
    safe_dir.mkdir()
    (safe_dir / f"phase15-safe-20260826T180000000000Z-{digest[7:15]}.json").write_text(
        json.dumps(_report(digest, pipeline_write_count=1)), encoding="utf-8"
    )

    with pytest.raises(Phase16AcceptanceError, match="not found"):
        resolve_phase15_acceptance(
            config_path=_config(tmp_path, safe_dir),
            expected_input_digest=digest,
            expected_input_candidate_count=3,
            expected_excluded_count=1,
            expected_target_count=2,
            expected_live_count=1,
            expected_hold_verify_count=1,
        )


def _evidence(retrieved_at: datetime, description: str) -> FullJDEvidence:
    return FullJDEvidence(
        vacancy_id="100000001",
        exact_url="https://hh.ru/vacancy/100000001",
        title="Project Manager",
        company_name="Example Co",
        description=description,
        retrieved_at=retrieved_at,
        vacancy_status=ExactVacancyStatus.LIVE,
        source_kind=ExactSourceKind.AUTOMATED_HH_HTML,
    )


def test_phase16_progress_snapshot_ignores_post_acceptance_terminal_records(tmp_path: Path) -> None:
    digest = "sha256:" + "4" * 64
    store = Phase15ProgressStore(tmp_path / "phase15.sqlite3")
    before = _evidence(datetime(2026, 8, 26, 17, 0, tzinfo=UTC), "before")
    after = _evidence(datetime(2026, 8, 26, 19, 0, tzinfo=UTC), "after")
    store.record(input_digest=digest, evidence=before)
    store.record(input_digest=digest, evidence=after)

    snapshot = phase16._load_progress(
        store.path,
        expected_input_digest=digest,
        accepted_at=datetime(2026, 8, 26, 18, 0, tzinfo=UTC),
    )

    assert snapshot["100000001"].evidence_digest == before.evidence_digest
    assert snapshot["100000001"].verified_at == before.retrieved_at
