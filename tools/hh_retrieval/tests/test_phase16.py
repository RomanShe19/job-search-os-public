from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hh_retrieval.phase10 import ExactSourceKind, ExactVacancyStatus, FullJDEvidence
from hh_retrieval.phase15 import PHASE15_REVISION, Phase15ProgressStore
from hh_retrieval.phase16 import (
    PHASE16_REVISION,
    Phase16InputError,
    Phase16IntegrityError,
    export_downstream_handoff,
)

_HISTORY_ID = "100000003"


def _candidate(vacancy_id: str, *, title: str = "Project Manager") -> dict[str, object]:
    return {
        "schema_version": 1,
        "integration_revision": "phase14-sourcing-handoff-v1",
        "source": "HH",
        "source_class": "HH",
        "vacancy_id": vacancy_id,
        "company_name": "Example Co",
        "title": title,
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


def _write_handoff(tmp_path: Path) -> tuple[Path, Path, str]:
    handoff = tmp_path / "handoff.jsonl"
    rows = [_candidate("100000001"), _candidate("100000002"), _candidate(_HISTORY_ID)]
    text = "".join(
        json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
        for row in rows
    )
    handoff.write_bytes(text.encode("utf-8"))
    digest = "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
    report = tmp_path / "phase14-safe.json"
    report.write_text(
        json.dumps(
            {
                "state": "PHASE14_SOURCING_HANDOFF_EXPORTED",
                "integration_revision": "phase14-sourcing-handoff-v1",
                "run_ref_digest": "sha256:" + "2" * 64,
                "completeness_context": "MVP_BOUNDED_RETRIEVAL_ACCEPTED_WITH_KNOWN_LIMITATION",
                "candidate_count": 3,
                "active_count": 0,
                "closed_count": 0,
                "archived_count": 0,
                "unverified_count": 3,
                "full_jd_count": 0,
                "output_digest": digest,
                "pipeline_write_count": 0,
                "ready_write_count": 0,
                "network_requests_performed": 0,
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    return handoff, report, digest


def _evidence(vacancy_id: str, *, title: str = "Project Manager") -> FullJDEvidence:
    return FullJDEvidence(
        vacancy_id=vacancy_id,
        exact_url=f"https://hh.ru/vacancy/{vacancy_id}",
        title=title,
        company_name="Example Co",
        description="Full exact JD evidence for downstream sourcing review.",
        retrieved_at=datetime(2026, 8, 26, 18, 0, tzinfo=UTC),
        vacancy_status=ExactVacancyStatus.LIVE,
        source_kind=ExactSourceKind.AUTOMATED_HH_HTML,
        area="Москва",
        work_format="REMOTE",
        published_at=datetime(2026, 8, 24, 10, 0, tzinfo=UTC),
    )


def _phase10_store(path: Path, evidence: FullJDEvidence) -> Path:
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
        connection.execute(
            "INSERT INTO full_jd_evidence VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                evidence.evidence_digest,
                evidence.vacancy_id,
                evidence.exact_url,
                evidence.title,
                evidence.company_name,
                evidence.description,
                evidence.retrieved_at.isoformat(),
                evidence.vacancy_status.value,
                evidence.source_kind.value,
                evidence.area,
                evidence.work_format,
                evidence.published_at.isoformat() if evidence.published_at else None,
                None,
            ),
        )
    return path


def _progress_store(path: Path, evidence: FullJDEvidence, *, input_digest: str) -> Path:
    Phase15ProgressStore(path).record(input_digest=input_digest, evidence=evidence)
    return path


def _config(
    tmp_path: Path, handoff: Path, report: Path, phase10: Path, progress: Path
) -> Path:
    config = tmp_path / "config.json"
    config.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "handoff_path": str(handoff),
                "phase14_safe_report_path": str(report),
                "phase10_store_path": str(phase10),
                "progress_store_path": str(progress),
                "session_secret_path": str(tmp_path / "unused.dpapi"),
                "safe_report_dir": str(tmp_path / "reports"),
                "excluded_vacancy_ids": [_HISTORY_ID],
                "expected_target_count": 2,
                "inter_request_delay_seconds": 2.0,
                "reuse_ttl_hours": 24.0,
            }
        ),
        encoding="utf-8",
    )
    return config


def _write_phase15_final_report(tmp_path: Path, *, input_digest: str) -> None:
    safe_dir = tmp_path / "reports"
    safe_dir.mkdir()
    payload = {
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
        "reused_count": 0,
        "network_requests_performed": 2,
        "session_state": "SESSION_READY",
        "circuit_open": False,
        "circuit_failure": None,
        "failure_counts": {"TRANSPORT_HTTP_FAILED": 1},
        "pipeline_write_count": 0,
        "ready_write_count": 0,
        "cv_fork_count": 0,
        "cover_letter_count": 0,
        "auto_apply_count": 0,
    }
    (safe_dir / f"phase15-safe-20260826T180500000000Z-{input_digest[7:15]}.json").write_text(
        json.dumps(payload, sort_keys=True), encoding="utf-8"
    )


def _export(tmp_path: Path, *, evidence: FullJDEvidence, progress_digest: str | None = None):
    handoff, phase14_report, input_digest = _write_handoff(tmp_path)
    phase10 = _phase10_store(tmp_path / "phase10.sqlite3", evidence)
    progress = _progress_store(
        tmp_path / "phase15.sqlite3",
        evidence,
        input_digest=progress_digest or input_digest,
    )
    _write_phase15_final_report(tmp_path, input_digest=input_digest)
    config = _config(tmp_path, handoff, phase14_report, phase10, progress)
    kwargs = dict(
        phase15_config_path=config,
        expected_input_digest=input_digest,
        history_vacancy_ids=(_HISTORY_ID,),
        expected_input_candidate_count=3,
        expected_live_count=1,
        expected_hold_verify_count=1,
        expected_history_count=1,
    )
    return input_digest, config, kwargs


def test_phase16_materializes_live_hold_and_history_without_downstream_promotion(
    tmp_path: Path,
) -> None:
    evidence = _evidence("100000001")
    _, _, kwargs = _export(tmp_path, evidence=evidence)
    output = tmp_path / "phase16.jsonl"
    safe = tmp_path / "phase16-safe.json"

    report = export_downstream_handoff(output_jsonl=output, safe_report_path=safe, **kwargs)

    rows = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
    by_id = {row["vacancy_id"]: row for row in rows}
    assert PHASE16_REVISION == "phase16-downstream-handoff-v1"
    assert by_id["100000001"]["sourcing_state"] == "VERIFIED_LIVE_PENDING_GATES"
    assert by_id["100000001"]["full_jd"] == evidence.description
    assert by_id["100000001"]["phase15_evidence_digest"] == evidence.evidence_digest
    assert by_id["100000002"]["sourcing_state"] == "HOLD_VERIFY"
    assert by_id["100000002"]["full_jd"] is None
    assert by_id[_HISTORY_ID]["sourcing_state"] == "HISTORY"
    assert by_id[_HISTORY_ID]["duplicate_check"] == "HISTORY"
    for row in rows:
        if row["sourcing_state"] == "VERIFIED_LIVE_PENDING_GATES":
            assert row["geography_eligibility"] == "PENDING"
            assert row["work_from_russia"] == "PENDING"
            assert row["scope_eligibility"] == "PENDING"
            assert row["eligibility"] == "PENDING"
            assert row["fit"] == "PENDING"
            assert row["cv_adaptation"] == "PENDING"
    assert (report.live_reviewable_count, report.hold_verify_count, report.history_count) == (1, 1, 1)
    assert report.target_count == 2
    assert report.pipeline_write_count == report.ready_write_count == 0
    assert report.cv_fork_count == report.cover_letter_count == report.auto_apply_count == 0
    assert report.network_requests_performed == 0
    safe_text = safe.read_text(encoding="utf-8")
    assert "100000001" not in safe_text
    assert evidence.description not in safe_text


def test_phase16_rejects_phase10_content_tampering_against_evidence_digest(tmp_path: Path) -> None:
    evidence = _evidence("100000001")
    _, config, kwargs = _export(tmp_path, evidence=evidence)
    config_data = json.loads(config.read_text(encoding="utf-8"))
    with sqlite3.connect(config_data["phase10_store_path"]) as connection:
        connection.execute("UPDATE full_jd_evidence SET description = 'tampered'")
    with pytest.raises(Phase16IntegrityError, match="digest"):
        export_downstream_handoff(
            output_jsonl=tmp_path / "out.jsonl", safe_report_path=tmp_path / "safe.json", **kwargs
        )


def test_phase16_accepts_mutable_title_drift_and_uses_fresh_exact_title(tmp_path: Path) -> None:
    evidence = _evidence("100000001", title="Fresh exact-page role")
    _, _, kwargs = _export(tmp_path, evidence=evidence)
    output = tmp_path / "out.jsonl"

    export_downstream_handoff(
        output_jsonl=output,
        safe_report_path=tmp_path / "safe.json",
        **kwargs,
    )

    rows = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
    by_id = {row["vacancy_id"]: row for row in rows}
    assert by_id["100000001"]["title"] == evidence.title


def test_phase16_rejects_foreign_phase15_input_digest(tmp_path: Path) -> None:
    evidence = _evidence("100000001")
    _, _, kwargs = _export(tmp_path, evidence=evidence, progress_digest="sha256:" + "9" * 64)
    with pytest.raises(Phase16IntegrityError, match="input digest"):
        export_downstream_handoff(
            output_jsonl=tmp_path / "out.jsonl", safe_report_path=tmp_path / "safe.json", **kwargs
        )


def test_phase16_refuses_existing_output_and_workspace_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    evidence = _evidence("100000001")
    _, _, kwargs = _export(tmp_path, evidence=evidence)
    existing = tmp_path / "existing.jsonl"
    existing.write_text("do-not-overwrite", encoding="utf-8")
    with pytest.raises(Phase16InputError, match="already exist"):
        export_downstream_handoff(output_jsonl=existing, safe_report_path=tmp_path / "safe.json", **kwargs)

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setenv("GITHUB_WORKSPACE", str(workspace))
    with pytest.raises(Phase16InputError, match="GITHUB_WORKSPACE"):
        export_downstream_handoff(
            output_jsonl=workspace / "out.jsonl", safe_report_path=tmp_path / "safe2.json", **kwargs
        )
