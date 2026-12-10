from __future__ import annotations

from pathlib import Path

import pytest

from hh_retrieval import qualification_chunk_service as chunk_module
from hh_retrieval import qualification_process as process_module
from hh_retrieval.qualification_process import drain_semantic_backlog
from hh_retrieval.qualification_state import QualificationStateError
from hh_retrieval.qualification_work_state import QualificationWorkStateError

from tests.qualification_helpers import NOW
from tests.test_qualification_process import CountingHoldEvaluator, _setup_structured


def test_crash_after_durable_chunk_before_work_state_does_not_repeat_semantic(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    operator_root, _operation_id, qroot, config = _setup_structured(tmp_path, 21)
    evaluator = CountingHoldEvaluator()
    real_write = process_module.write_work_state
    writes = 0

    def fail_after_first_durable_chunk(root, payload):
        nonlocal writes
        writes += 1
        if writes == 3:
            raise QualificationWorkStateError("synthetic crash after durable chunk")
        return real_write(root, payload)

    monkeypatch.setattr(process_module, "write_work_state", fail_after_first_durable_chunk)
    with pytest.raises(QualificationWorkStateError, match="synthetic crash"):
        drain_semantic_backlog(
            operator_root=operator_root,
            qualification_root=qroot,
            config_path=config,
            now=NOW,
            semantic_evaluator=evaluator,
        )
    assert [len(call) for call in evaluator.calls] == [20]

    monkeypatch.setattr(process_module, "write_work_state", real_write)
    recovered = drain_semantic_backlog(
        operator_root=operator_root,
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=evaluator,
    )

    assert recovered.state == "SEMANTIC_COMPLETE"
    assert recovered.semantic_pending == 0
    assert [len(call) for call in evaluator.calls] == [20, 1]
    flattened = [vacancy_id for call in evaluator.calls for vacancy_id in call]
    assert len(flattened) == len(set(flattened)) == 21


def test_crash_after_model_before_durable_artifact_may_repeat_same_chunk(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    operator_root, _operation_id, qroot, config = _setup_structured(tmp_path, 21)
    evaluator = CountingHoldEvaluator()
    real_write_artifacts = chunk_module.write_qualification_artifacts

    def fail_before_artifact(*args, **kwargs):
        del args, kwargs
        raise QualificationStateError("synthetic crash before durable artifact")

    monkeypatch.setattr(chunk_module, "write_qualification_artifacts", fail_before_artifact)
    with pytest.raises(QualificationWorkStateError, match="synthetic crash"):
        drain_semantic_backlog(
            operator_root=operator_root,
            qualification_root=qroot,
            config_path=config,
            now=NOW,
            semantic_evaluator=evaluator,
        )
    assert [len(call) for call in evaluator.calls] == [20]
    incomplete = [
        child
        for child in (qroot / "runs").iterdir()
        if child.is_dir() and not (child / "qualification.json").exists()
    ]
    assert len(incomplete) == 1
    assert (incomplete[0] / "process_attempt.json").is_file()

    monkeypatch.setattr(chunk_module, "write_qualification_artifacts", real_write_artifacts)
    recovered = drain_semantic_backlog(
        operator_root=operator_root,
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=evaluator,
    )

    assert recovered.state == "SEMANTIC_COMPLETE"
    assert recovered.semantic_pending == 0
    assert [len(call) for call in evaluator.calls] == [20, 20, 1]
    assert evaluator.calls[0] == evaluator.calls[1]


def test_corrupted_incomplete_attempt_fails_closed_before_new_semantic_call(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    operator_root, _operation_id, qroot, config = _setup_structured(tmp_path, 21)
    evaluator = CountingHoldEvaluator()
    real_write_artifacts = chunk_module.write_qualification_artifacts

    def fail_before_artifact(*args, **kwargs):
        del args, kwargs
        raise QualificationStateError("synthetic crash before durable artifact")

    monkeypatch.setattr(chunk_module, "write_qualification_artifacts", fail_before_artifact)
    with pytest.raises(QualificationWorkStateError):
        drain_semantic_backlog(
            operator_root=operator_root,
            qualification_root=qroot,
            config_path=config,
            now=NOW,
            semantic_evaluator=evaluator,
        )
    assert len(evaluator.calls) == 1

    marker = next((qroot / "runs").glob("*/process_attempt.json"))
    marker.write_text("not-json", encoding="utf-8")
    monkeypatch.setattr(chunk_module, "write_qualification_artifacts", real_write_artifacts)

    with pytest.raises(QualificationWorkStateError, match="attempt failed integrity"):
        drain_semantic_backlog(
            operator_root=operator_root,
            qualification_root=qroot,
            config_path=config,
            now=NOW,
            semantic_evaluator=evaluator,
        )
    assert len(evaluator.calls) == 1
