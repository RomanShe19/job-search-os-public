from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from hh_retrieval import process_cli
from hh_retrieval.cohort_receipt import (
    build_cohort_receipt,
    read_cohort_receipt,
    write_cohort_receipt,
)
from hh_retrieval.process_failure_recovery import refresh_lifecycle_receipts_after_failure
from hh_retrieval.process_pipeline_context import PipelineProcessMode
from hh_retrieval.process_service import ProcessServiceError
from hh_retrieval.qualification_cohort import load_candidate_batch_by_operation
from hh_retrieval.qualification_process import drain_semantic_backlog
from hh_retrieval.qualification_reconcile import reconcile_candidate_batch
from hh_retrieval.qualification_semantic import SemanticAdapterError
from hh_retrieval.qualification_work_state import (
    QualificationWorkStateError,
    empty_work_state,
    write_work_state,
)

from tests.qualification_helpers import NOW
from tests.test_process_service import _AcceptedHoldEvaluator
from tests.test_qualification_process import _setup_structured


@pytest.fixture(autouse=True)
def _stub_process_context(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep process-cli unit tests isolated from user-local HH runtime state."""
    monkeypatch.setattr(
        process_cli,
        "inspect_pipeline_process_context",
        lambda **kwargs: SimpleNamespace(mode=PipelineProcessMode.FRESH_ONLINE_REQUIRED),
    )


class _FailSecondEvaluator(_AcceptedHoldEvaluator):
    def __init__(self) -> None:
        super().__init__()
        self.invocations = 0

    def evaluate(self, *, candidates, policy, profile):
        self.invocations += 1
        if self.invocations == 2:
            raise SemanticAdapterError("SYNTHETIC_TRANSIENT_RUNTIME_FAILURE")
        return super().evaluate(candidates=candidates, policy=policy, profile=profile)


def test_failure_refresh_reconciles_partial_durable_progress_into_receipt(tmp_path: Path) -> None:
    operator_root, operation_id, qroot, config = _setup_structured(tmp_path, 41)
    exact = load_candidate_batch_by_operation(operator_root, operation_id)
    initial = reconcile_candidate_batch(exact, qroot)
    assert initial is not None

    schema_version = empty_work_state()["schema_version"]
    write_work_state(
        qroot,
        {
            "schema_version": schema_version,
            "active_cohort_id": operation_id,
            "cohorts": [initial],
            "network_blocker": None,
        },
    )
    write_cohort_receipt(
        qroot,
        build_cohort_receipt(
            initial,
            verification_resolved=0,
            verification_pending=0,
            verification_no_target=0,
        ),
    )
    stale = read_cohort_receipt(qroot, operation_id, completed=False)
    assert stale["semantic_completed"] == 0
    assert stale["semantic_pending"] == 41

    evaluator = _FailSecondEvaluator()
    with pytest.raises(QualificationWorkStateError):
        drain_semantic_backlog(
            operator_root=operator_root,
            qualification_root=qroot,
            config_path=config,
            now=NOW,
            semantic_evaluator=evaluator,
        )
    assert evaluator.invocations == 2
    assert len(evaluator.calls) == 1

    still_stale = read_cohort_receipt(qroot, operation_id, completed=False)
    assert still_stale["semantic_completed"] == 0
    assert still_stale["semantic_pending"] == 41

    refresh_lifecycle_receipts_after_failure(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=tmp_path / "verification",
    )

    refreshed = read_cohort_receipt(qroot, operation_id, completed=False)
    assert refreshed["lifecycle_state"] == "ACTIVE"
    assert refreshed["semantic_completed"] == 20
    assert refreshed["semantic_pending"] == 21
    assert refreshed["verification_pending"] == 1
    assert refreshed["verification_resolved"] == 0
    assert not (qroot / "receipts" / "completed" / f"{operation_id}.json").exists()


def test_process_cli_refreshes_receipts_before_emitting_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    called: dict[str, object] = {}

    def fail_process(**kwargs):
        del kwargs
        raise ProcessServiceError("synthetic process failure")

    def record_refresh(**kwargs):
        called.update(kwargs)

    monkeypatch.setattr(process_cli, "_preflight_pipeline", lambda args, now: None)
    monkeypatch.setattr(process_cli, "process", fail_process)
    monkeypatch.setattr(process_cli, "BrowserNativeExactFetcher", lambda: object())
    monkeypatch.setattr(
        process_cli,
        "refresh_lifecycle_receipts_after_failure",
        record_refresh,
    )

    assert process_cli.main(["--json"]) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "reason_code": "PROCESS_FAILED_CLOSED",
        "state": "STOPPED_SAFE",
    }
    assert called == {
        "operator_root": None,
        "qualification_root": None,
        "verification_root": None,
    }


def test_process_cli_preserves_original_failure_if_receipt_refresh_also_fails(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail_process(**kwargs):
        del kwargs
        raise ProcessServiceError("synthetic process failure")

    def fail_refresh(**kwargs):
        del kwargs
        raise RuntimeError("synthetic receipt refresh failure")

    monkeypatch.setattr(process_cli, "_preflight_pipeline", lambda args, now: None)
    monkeypatch.setattr(process_cli, "process", fail_process)
    monkeypatch.setattr(process_cli, "BrowserNativeExactFetcher", lambda: object())
    monkeypatch.setattr(
        process_cli,
        "refresh_lifecycle_receipts_after_failure",
        fail_refresh,
    )

    assert process_cli.main(["--json"]) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "reason_code": "PROCESS_FAILED_CLOSED",
        "state": "STOPPED_SAFE",
    }
