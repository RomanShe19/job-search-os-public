from __future__ import annotations

from pathlib import Path

import hh_retrieval.operator_cli as cli
from hh_retrieval.contracts import FailureKind
from hh_retrieval.operator_models import OperationMode, ReasonCode


def test_progress_format_shows_percent_pages_partitions_location_and_elapsed() -> None:
    snapshot = cli._ProgressSnapshot(
        completed_pages=90,
        total_pages=360,
        completed_partitions=9,
        total_partitions=36,
        query_id="q-a",
        partition_id="remote",
        last_completed_page=4,
        max_page=9,
        elapsed_seconds=125,
    )

    assert cli._format_progress(snapshot) == (
        "[HH  25%] | pages 90/360 | partitions 9/36 | "
        "last q-a/remote page 4/9 | elapsed 02:05"
    )


def test_progress_format_marks_finalization_after_all_pages() -> None:
    snapshot = cli._ProgressSnapshot(
        completed_pages=360,
        total_pages=360,
        completed_partitions=36,
        total_partitions=36,
        query_id="q-z",
        partition_id="remote",
        last_completed_page=9,
        max_page=9,
        elapsed_seconds=600,
    )

    output = cli._format_progress(snapshot)

    assert "[HH 100%]" in output
    assert "finalizing" in output
    assert "elapsed 10:00" in output


def test_progress_snapshot_is_none_without_operator_operations(tmp_path: Path) -> None:
    assert (
        cli._read_progress_snapshot(
            tmp_path,
            mode=OperationMode.ROUTINE,
            elapsed_seconds=0,
        )
        is None
    )


def test_human_safe_failure_can_show_stable_failure_enum_without_exception_text(capsys) -> None:
    exit_code = cli._emit_safe_failure(
        ReasonCode.SOURCE_INTEGRITY_UNCERTAIN,
        machine=False,
        failure_kind=FailureKind.PAGE_PARTIAL,
    )
    output = capsys.readouterr().out

    assert exit_code == 2
    assert "Reason: SOURCE_INTEGRITY_UNCERTAIN" in output
    assert "Failure: PAGE_PARTIAL" in output
    assert "Cookie" not in output


def test_machine_safe_failure_contract_does_not_gain_failure_detail(capsys) -> None:
    exit_code = cli._emit_safe_failure(
        ReasonCode.SOURCE_INTEGRITY_UNCERTAIN,
        machine=True,
        failure_kind=FailureKind.PAGE_PARTIAL,
    )
    output = capsys.readouterr().out

    assert exit_code == 2
    assert "PAGE_PARTIAL" not in output
    assert '"reason_code": "SOURCE_INTEGRITY_UNCERTAIN"' in output
