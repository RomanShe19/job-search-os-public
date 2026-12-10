from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from hh_retrieval.phase10 import ExactSourceKind, ExactVacancyStatus, FullJDEvidence
from hh_retrieval.phase15 import PHASE15_REVISION, Phase15ProgressStore
from hh_retrieval.phase16 import export_downstream_handoff

_HISTORY_ID = "100000004"


def _candidate(vacancy_id: str) -> dict[str, object]:
    return {
        "schema_version": 1,
        "integration_revision": "phase14-sourcing-handoff-v1",
        "source": "HH",
        "source_class": "HH",
        "vacancy_id": vacancy_id,
        "company_name": "Example Co",
        "title": "Project Manager",
        "exact_url": f"https://hh.ru/vacancy/{vacancy_id}",
        "retrieved_at": "2026-08-25T10:00:00+00:00",
        "verified_at": None,
        "live_status": "UNVERIFIED",
        "area": "Москва",
        "work_format": "REMOTE",
        "salary": None,
        "published_at": "2026-08-24T10:00:00+00:00",
        "updated_at": None,
        "full_jd": None,
        "full_jd_source_kind": None,
        "source_run_id": "phase14-test-run",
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


def _evidence(vacancy_id: str, retrieved_at: datetime) -> FullJDEvidence:
    return FullJDEvidence(
        vacancy_id=vacancy_id,
        exact_url=f"https://hh.ru/vacancy/{vacancy_id}",
        title="Fresh exact title",
        company_name="Fresh exact employer",
        description="Exact JD",
        retrieved_at=retrieved_at,
        vacancy_status=ExactVacancyStatus.LIVE,
        source_kind=ExactSourceKind.AUTOMATED_HH_HTML,
        area="Москва",
        work_format="REMOTE",
    )


def _phase10_store(path: Path, evidence: list[FullJDEvidence]) -> Path:
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE phase10_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        connection.execute("INSERT INTO phase10_meta VALUES ('schema_version', '1')")
        connection.execute(
            """CREATE TABLE full_jd_evidence (
                evidence_digest TEXT PRIMARY KEY, vacancy_id TEXT NOT NULL,
                exact_url TEXT NOT NULL, title TEXT NOT NULL, company_name TEXT NOT NULL,
                description TEXT NOT NULL, retrieved_at TEXT NOT NULL,
                vacancy_status TEXT NOT NULL, source_kind TEXT NOT NULL,
                area TEXT, work_format TEXT, published_at TEXT, updated_at TEXT
            )"""
        )
        for item in evidence:
            connection.execute(
                "INSERT INTO full_jd_evidence VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    item.evidence_digest,
                    item.vacancy_id,
                    item.exact_url,
                    item.title,
                    item.company_name,
                    item.description,
                    item.retrieved_at.isoformat(),
                    item.vacancy_status.value,
                    item.source_kind.value,
                    item.area,
                    item.work_format,
                    None,
                    None,
                ),
            )
    return path


def test_phase16_uses_final_phase15_partition_not_any_historical_terminal_progress(
    tmp_path: Path,
) -> None:
    rows = [_candidate("100000001"), _candidate("100000002"), _candidate("100000003"), _candidate(_HISTORY_ID)]
    handoff_text = "".join(
        json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
        for row in rows
    )
    handoff = tmp_path / "handoff.jsonl"
    handoff.write_bytes(handoff_text.encode("utf-8"))
    input_digest = "sha256:" + hashlib.sha256(handoff_text.encode("utf-8")).hexdigest()
    phase14_report = tmp_path / "phase14-safe.json"
    phase14_report.write_text(
        json.dumps(
            {
                "state": "PHASE14_SOURCING_HANDOFF_EXPORTED",
                "integration_revision": "phase14-sourcing-handoff-v1",
                "run_ref_digest": "sha256:" + "2" * 64,
                "completeness_context": "MVP_BOUNDED_RETRIEVAL_ACCEPTED_WITH_KNOWN_LIMITATION",
                "candidate_count": 4,
                "active_count": 0,
                "closed_count": 0,
                "archived_count": 0,
                "unverified_count": 4,
                "full_jd_count": 0,
                "output_digest": input_digest,
                "pipeline_write_count": 0,
                "ready_write_count": 0,
                "network_requests_performed": 0,
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )

    stale = _evidence("100000002", datetime(2026, 8, 26, 12, 0, tzinfo=UTC))
    fresh = _evidence("100000001", datetime(2026, 8, 26, 17, 30, tzinfo=UTC))
    phase10 = _phase10_store(tmp_path / "phase10.sqlite3", [fresh, stale])
    progress_path = tmp_path / "phase15.sqlite3"
    progress = Phase15ProgressStore(progress_path)
    progress.record(input_digest=input_digest, evidence=fresh)
    progress.record(input_digest=input_digest, evidence=stale)

    safe_dir = tmp_path / "phase15-reports"
    safe_dir.mkdir()
    final_report = {
        "state": "PHASE15_VERIFICATION_PARTIAL",
        "revision": PHASE15_REVISION,
        "input_digest": input_digest,
        "input_candidate_count": 4,
        "excluded_count": 1,
        "target_count": 3,
        "terminal_count": 1,
        "live_count": 1,
        "closed_count": 0,
        "archived_count": 0,
        "unresolved_count": 2,
        "remaining_unattempted_count": 0,
        "reused_count": 0,
        "network_requests_performed": 3,
        "session_state": "SESSION_READY",
        "circuit_open": False,
        "circuit_failure": None,
        "failure_counts": {"TRANSPORT_HTTP_FAILED": 2},
        "pipeline_write_count": 0,
        "ready_write_count": 0,
        "cv_fork_count": 0,
        "cover_letter_count": 0,
        "auto_apply_count": 0,
    }
    (safe_dir / f"phase15-safe-20260826T180000000000Z-{input_digest[7:15]}.json").write_text(
        json.dumps(final_report, sort_keys=True), encoding="utf-8"
    )

    config = tmp_path / "config.json"
    config.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "handoff_path": str(handoff),
                "phase14_safe_report_path": str(phase14_report),
                "phase10_store_path": str(phase10),
                "progress_store_path": str(progress_path),
                "session_secret_path": str(tmp_path / "unused.dpapi"),
                "safe_report_dir": str(safe_dir),
                "excluded_vacancy_ids": [_HISTORY_ID],
                "expected_target_count": 3,
                "inter_request_delay_seconds": 2.0,
                "reuse_ttl_hours": 1.0,
            }
        ),
        encoding="utf-8",
    )

    output = tmp_path / "phase16.jsonl"
    report = export_downstream_handoff(
        phase15_config_path=config,
        output_jsonl=output,
        safe_report_path=tmp_path / "phase16-safe.json",
        expected_input_digest=input_digest,
        history_vacancy_ids=(_HISTORY_ID,),
        expected_input_candidate_count=4,
        expected_live_count=1,
        expected_hold_verify_count=2,
        expected_history_count=1,
    )

    by_id = {
        row["vacancy_id"]: row
        for row in (json.loads(line) for line in output.read_text(encoding="utf-8").splitlines())
    }
    assert report.live_reviewable_count == 1
    assert report.hold_verify_count == 2
    assert by_id["100000001"]["sourcing_state"] == "VERIFIED_LIVE_PENDING_GATES"
    assert by_id["100000002"]["sourcing_state"] == "HOLD_VERIFY"
    assert by_id["100000002"]["full_jd"] is None
    assert by_id["100000003"]["sourcing_state"] == "HOLD_VERIFY"
