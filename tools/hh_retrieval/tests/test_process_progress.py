from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace

from hh_retrieval import process_progress
from hh_retrieval.activity_progress import activity_progress


def test_process_progress_snapshot_reports_canonical_counts(monkeypatch) -> None:
    captured: dict[str, object] = {}

    def fake_inventory(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(
            resolved_count=5,
            no_target_count=2,
            verification_pending=1,
        )

    monkeypatch.setattr(process_progress, "derive_verification_obligations", fake_inventory)
    state = {
        "schema_version": 1,
        "active_cohort_id": "op-test",
        "cohorts": [
            {
                "cohort_id": "op-test",
                "candidate_versions": [
                    {"vacancy_id": "1", "coverage_state": "SEMANTIC_COMPLETED"},
                    {"vacancy_id": "2", "coverage_state": "SEMANTIC_COMPLETED"},
                    {"vacancy_id": "3", "coverage_state": "PENDING"},
                    {"vacancy_id": "4", "coverage_state": "HISTORY_DUPLICATE"},
                ],
                "qualification_refs": ["qual-1", "qual-2"],
            }
        ],
        "network_blocker": {"reason_code": "RATE_LIMITED"},
    }

    snapshot = process_progress._snapshot_from_state(
        state=state,
        operator_root=Path("operator"),
        qualification_root=Path("qualification"),
        verification_root=Path("verification"),
    )

    assert snapshot.semantic_completed == 2
    assert snapshot.semantic_pending == 1
    assert snapshot.history_duplicates == 1
    assert snapshot.qualification_ref_count == 2
    assert snapshot.verification_resolved == 5
    assert snapshot.verification_no_target == 2
    assert snapshot.verification_pending == 1
    assert snapshot.network_blocker == "RATE_LIMITED"
    assert captured["operation_ids"] == ("op-test",)
    assert snapshot.format_status() == (
        "semantic 2 done / 1 pending / 1 history | refs 2 | "
        "verification 5 resolved / 2 no-target / 1 pending | blocker RATE_LIMITED"
    )


def test_process_progress_empty_state_avoids_verification_scan(monkeypatch) -> None:
    def should_not_run(**kwargs):
        del kwargs
        raise AssertionError("verification scan should not run without active cohorts")

    monkeypatch.setattr(process_progress, "derive_verification_obligations", should_not_run)
    snapshot = process_progress._snapshot_from_state(
        state={"cohorts": [], "network_blocker": None},
        operator_root=Path("operator"),
        qualification_root=Path("qualification"),
        verification_root=Path("verification"),
    )

    assert snapshot.format_status() == (
        "semantic 0 done / 0 pending / 0 history | refs 0 | "
        "verification 0 resolved / 0 no-target / 0 pending"
    )


def test_activity_progress_uses_canonical_status_reader(capsys) -> None:
    with activity_progress(
        operation="process",
        label="Processing...",
        enabled=True,
        heartbeat_seconds=0.05,
        status_reader=lambda: "semantic 20 done / 1 pending",
    ):
        time.sleep(0.07)

    lines = capsys.readouterr().out.strip().splitlines()
    assert lines[0] == "Processing..."
    assert any(
        line.startswith(
            "[HH process] | semantic 20 done / 1 pending | elapsed "
        )
        for line in lines[1:]
    )


def test_activity_progress_reader_failure_falls_back_to_working(capsys) -> None:
    def fail() -> str:
        raise RuntimeError("observability only")

    with activity_progress(
        operation="process",
        label="Processing...",
        enabled=True,
        heartbeat_seconds=0.05,
        status_reader=fail,
    ):
        time.sleep(0.07)

    lines = capsys.readouterr().out.strip().splitlines()
    assert lines[0] == "Processing..."
    assert any(line.startswith("[HH process] | working | elapsed ") for line in lines[1:])
