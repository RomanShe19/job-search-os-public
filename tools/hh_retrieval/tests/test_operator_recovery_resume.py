from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

import hh_retrieval.operator_recovery as recovery
from hh_retrieval.contracts import FailureKind, PageCompletion, ParsedSearchPage, SearchRequest
from hh_retrieval.operational_runtime import CanonicalPartition, OperationalRuntimeError, operational_contract_ref
from hh_retrieval.operator_models import EpochManifest, OperationMode, OperationState, ReasonCode
from hh_retrieval.operator_state import (
    OPERATOR_STATE_SCHEMA_VERSION,
    create_epoch,
    create_operation,
    epoch_store_path,
    read_active,
    read_operation,
    validate_runtime_root,
    write_active,
    write_epoch_manifest,
    write_operation,
)
from hh_retrieval.phase3 import build_page_url
from hh_retrieval.phase5 import SQLiteRetrievalStore, compute_query_fingerprint
from hh_retrieval.phase18 import PHASE18_SORTING, Phase18IncrementalStore, apply_incremental_window

BASE_URL = (
    "https://hh.ru/search/vacancy?text=project&area=113&work_format=REMOTE&"
    "order_by=publication_time&search_period=30&items_on_page=50"
)
PARTITIONS = (CanonicalPartition("q-recovery", "russia_remote", BASE_URL, 1),)
CONTRACT_REF = operational_contract_ref(PARTITIONS)
T0 = datetime(2026, 9, 3, 6, 0, tzinfo=UTC)


def _install_contract(monkeypatch) -> None:
    monkeypatch.setattr(recovery.service, "_current_contract", lambda: (PARTITIONS, CONTRACT_REF))
    monkeypatch.setattr(recovery.service, "_now", lambda: T0)


def _install_previous_active(root: Path) -> str:
    epoch_id = "epoch-trusted-old"
    create_epoch(root, epoch_id)
    write_epoch_manifest(
        root,
        EpochManifest(
            schema_version=OPERATOR_STATE_SCHEMA_VERSION,
            epoch_id=epoch_id,
            state=recovery.service._EPOCH_STATE_TRUSTED,
            operational_contract_ref="sha256:" + "1" * 64,
            created_at="2026-09-02T00:00:00Z",
            activated_at="2026-09-02T00:01:00Z",
            baseline_run_id="old-run",
            baseline_output_digest="sha256:" + "2" * 64,
        ),
    )
    write_active(root, epoch_id=epoch_id, operational_contract_ref="sha256:" + "1" * 64)
    return epoch_id


def _install_partial_staging(root: Path) -> tuple[str, str, str]:
    epoch_id = "epoch-staging"
    run_id = "hh-base-resume"
    operation_id = f"op-{run_id}"
    create_epoch(root, epoch_id)
    write_epoch_manifest(
        root,
        EpochManifest(
            schema_version=OPERATOR_STATE_SCHEMA_VERSION,
            epoch_id=epoch_id,
            state=recovery.service._EPOCH_STATE_STAGING,
            operational_contract_ref=CONTRACT_REF,
            created_at="2026-09-03T06:00:00Z",
            activated_at=None,
            baseline_run_id=None,
            baseline_output_digest=None,
        ),
    )
    retrieval = SQLiteRetrievalStore(epoch_store_path(root, epoch_id))
    phase18 = Phase18IncrementalStore(retrieval)
    window = phase18.begin_run(
        run_id=run_id,
        scope_revision=recovery.service.OPERATOR_PHASE18_SCOPE,
        started_at=T0,
    )
    effective_url = apply_incremental_window(PARTITIONS[0].base_url, window)
    fingerprint = compute_query_fingerprint(
        scope_revision=recovery.service.OPERATOR_PHASE18_SCOPE,
        query_id=PARTITIONS[0].query_id,
        partition_id=PARTITIONS[0].partition_id,
        base_url=effective_url,
        sorting=PHASE18_SORTING,
        max_page=PARTITIONS[0].max_page,
    )
    retrieval.register_snapshot(
        run_id=run_id,
        query_id=PARTITIONS[0].query_id,
        partition_id=PARTITIONS[0].partition_id,
        scope_revision=recovery.service.OPERATOR_PHASE18_SCOPE,
        query_fingerprint=fingerprint,
        created_at=T0,
    )
    retrieval.commit_page(
        run_id=run_id,
        scope_revision=recovery.service.OPERATOR_PHASE18_SCOPE,
        query_fingerprint=fingerprint,
        page=ParsedSearchPage(
            request=SearchRequest(
                query_id=PARTITIONS[0].query_id,
                partition_id=PARTITIONS[0].partition_id,
                url=effective_url,
                page_index=0,
            ),
            cards=(),
            completion=PageCompletion.OK,
            failure=None,
        ),
        committed_at=T0,
    )
    create_operation(root, operation_id)
    write_operation(
        root,
        operation_id,
        recovery.service._operation_document(
            mode=OperationMode.FULL_RECOVERY,
            epoch_id=epoch_id,
            run_id=run_id,
            contract_ref=CONTRACT_REF,
            state=recovery.service._OPERATION_STOPPED,
            started_at="2026-09-03T06:00:00Z",
            reason_code=ReasonCode.RETRIEVAL_FAILED_CLOSED,
        ),
    )
    return epoch_id, run_id, operation_id


def _complete_page_one(retrieval: SQLiteRetrievalStore, *, run_id: str, window) -> None:
    partition = PARTITIONS[0]
    effective_url = apply_incremental_window(partition.base_url, window)
    checkpoint = retrieval.load_checkpoint(
        run_id=run_id,
        query_id=partition.query_id,
        partition_id=partition.partition_id,
    )
    assert checkpoint is not None
    assert checkpoint.last_completed_page == 0
    fingerprint = compute_query_fingerprint(
        scope_revision=recovery.service.OPERATOR_PHASE18_SCOPE,
        query_id=partition.query_id,
        partition_id=partition.partition_id,
        base_url=effective_url,
        sorting=PHASE18_SORTING,
        max_page=partition.max_page,
    )
    retrieval.commit_page(
        run_id=run_id,
        scope_revision=recovery.service.OPERATOR_PHASE18_SCOPE,
        query_fingerprint=fingerprint,
        page=ParsedSearchPage(
            request=SearchRequest(
                query_id=partition.query_id,
                partition_id=partition.partition_id,
                url=build_page_url(effective_url, 1),
                page_index=1,
            ),
            cards=(),
            completion=PageCompletion.OK,
            failure=None,
        ),
        committed_at=T0,
    )


def test_recover_resumes_same_staging_epoch_and_run_from_checkpoint(monkeypatch, tmp_path: Path) -> None:
    _install_contract(monkeypatch)
    root = validate_runtime_root(tmp_path)
    _install_previous_active(root)
    epoch_id, run_id, operation_id = _install_partial_staging(root)
    calls: list[str] = []

    def fake_run_retrieval(retrieval, _partitions, *, run_id: str, scope_revision: str, window):
        assert scope_revision == recovery.service.OPERATOR_PHASE18_SCOPE
        calls.append(run_id)
        _complete_page_one(retrieval, run_id=run_id, window=window)

    monkeypatch.setattr(recovery, "run_retrieval", fake_run_retrieval)

    result = recovery.recover(tmp_path)

    assert result.state is OperationState.BASELINE_ESTABLISHED
    assert result.active_epoch_id == epoch_id
    assert result.retrieval_run_id == run_id
    assert result.operation_id == operation_id
    assert calls == [run_id]
    operation = read_operation(root, operation_id)
    assert operation["state"] == recovery.service._OPERATION_COMPLETE
    assert operation["resume_count"] == 1
    assert read_active(root)["epoch_id"] == epoch_id
    with sqlite3.connect(epoch_store_path(root, epoch_id)) as connection:
        count = connection.execute("SELECT COUNT(*) FROM page_commits").fetchone()[0]
    assert count == 2


def test_recovery_persists_exact_safe_failure_then_resumes_same_run(monkeypatch, tmp_path: Path) -> None:
    _install_contract(monkeypatch)
    root = validate_runtime_root(tmp_path)
    old_epoch = _install_previous_active(root)
    epoch_id, run_id, operation_id = _install_partial_staging(root)

    def challenged(*_args, **_kwargs):
        raise OperationalRuntimeError("blocked", failure=FailureKind.SESSION_CHALLENGED)

    monkeypatch.setattr(recovery, "run_retrieval", challenged)
    with pytest.raises(OperationalRuntimeError):
        recovery.recover(tmp_path)

    stopped = read_operation(root, operation_id)
    assert stopped["state"] == recovery.service._OPERATION_STOPPED
    assert stopped["reason_code"] == ReasonCode.SESSION_CHALLENGED.value
    assert stopped["failure_kind"] == FailureKind.SESSION_CHALLENGED.value
    assert stopped["resume_count"] == 1
    assert read_active(root)["epoch_id"] == old_epoch

    def succeeds(retrieval, _partitions, *, run_id: str, scope_revision: str, window):
        assert scope_revision == recovery.service.OPERATOR_PHASE18_SCOPE
        _complete_page_one(retrieval, run_id=run_id, window=window)

    monkeypatch.setattr(recovery, "run_retrieval", succeeds)
    result = recovery.recover(tmp_path)

    assert result.active_epoch_id == epoch_id
    assert result.retrieval_run_id == run_id
    assert result.operation_id == operation_id
    completed = read_operation(root, operation_id)
    assert completed["state"] == recovery.service._OPERATION_COMPLETE
    assert completed["resume_count"] == 2
    assert "failure_kind" not in completed
