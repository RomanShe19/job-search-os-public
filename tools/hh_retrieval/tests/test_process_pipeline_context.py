from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace

from hh_retrieval import process_pipeline_context
from hh_retrieval.process_pipeline_context import (
    PipelineProcessMode,
    inspect_pipeline_process_context,
    qualification_bound_pipeline_replay,
)


def _stub_roots(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(process_pipeline_context, "validate_runtime_root", lambda path: tmp_path)
    monkeypatch.setattr(process_pipeline_context, "validate_qualification_root", lambda path: tmp_path)
    monkeypatch.setattr(process_pipeline_context, "validate_verification_root", lambda path: tmp_path)
    monkeypatch.setattr(process_pipeline_context, "ProcessLock", lambda root: nullcontext())


def test_verification_only_backlog_uses_qualification_bound_replay(monkeypatch, tmp_path) -> None:
    _stub_roots(monkeypatch, tmp_path)
    monkeypatch.setattr(
        process_pipeline_context,
        "_backlog_snapshot",
        lambda **kwargs: SimpleNamespace(
            operation_ids=("op-test",),
            semantic_pending=0,
            verification_pending=117,
            stopped_reason=None,
        ),
    )

    context = inspect_pipeline_process_context()

    assert context.mode is PipelineProcessMode.QUALIFICATION_BOUND_REPLAY
    assert context.operation_ids == ("op-test",)


def test_semantic_backlog_still_requires_fresh_online_pipeline(monkeypatch, tmp_path) -> None:
    _stub_roots(monkeypatch, tmp_path)
    monkeypatch.setattr(
        process_pipeline_context,
        "_backlog_snapshot",
        lambda **kwargs: SimpleNamespace(
            operation_ids=("op-test",),
            semantic_pending=1,
            verification_pending=0,
            stopped_reason=None,
        ),
    )

    context = inspect_pipeline_process_context()

    assert context.mode is PipelineProcessMode.FRESH_ONLINE_REQUIRED


def test_existing_non_pipeline_stop_reason_is_not_masked_by_freshness(monkeypatch, tmp_path) -> None:
    _stub_roots(monkeypatch, tmp_path)
    monkeypatch.setattr(
        process_pipeline_context,
        "_backlog_snapshot",
        lambda **kwargs: SimpleNamespace(
            operation_ids=("op-test",),
            semantic_pending=0,
            verification_pending=0,
            stopped_reason="ACTIVE_EPOCH_DRIFT",
        ),
    )

    context = inspect_pipeline_process_context()

    assert context.mode is PipelineProcessMode.NO_PIPELINE_REQUIRED
    assert context.stopped_reason == "ACTIVE_EPOCH_DRIFT"


def test_bound_replay_relaxes_only_age_gate_and_restores_loader(monkeypatch) -> None:
    calls: list[float] = []

    def fake_loader(path, *, now=None, max_age_hours=24.0):
        del path, now
        calls.append(float(max_age_hours))
        return "snapshot"

    monkeypatch.setattr(process_pipeline_context.verification_service, "load_pipeline_snapshot", fake_loader)
    original = process_pipeline_context.verification_service.load_pipeline_snapshot

    with qualification_bound_pipeline_replay():
        assert (
            process_pipeline_context.verification_service.load_pipeline_snapshot(
                "pipeline.csv", max_age_hours=24
            )
            == "snapshot"
        )

    assert calls == [1_000_000_000.0]
    assert process_pipeline_context.verification_service.load_pipeline_snapshot is original
