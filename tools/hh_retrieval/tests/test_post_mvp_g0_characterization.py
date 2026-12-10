from __future__ import annotations

import inspect
from pathlib import Path

import pytest

from hh_retrieval.operator_models import CandidateBatchItem, OperationMode
from hh_retrieval.operator_state import (
    CANDIDATE_BATCH_SCHEMA_VERSION,
    OperatorLock,
    create_operation,
    write_candidate_batch,
    write_operation,
)
from hh_retrieval.qualification_config import QualificationConfigError, load_qualification_config
from hh_retrieval.qualification_inputs import load_latest_candidate_batch
from hh_retrieval.qualification_models import SemanticDecision, SemanticDecisionKind
from hh_retrieval.qualification_semantic import SemanticAdapterResult
from hh_retrieval.qualification_service import qualify
from hh_retrieval.qualification_state import QualificationLock
from hh_retrieval.verification_service import verify

from tests.qualification_helpers import (
    CONTRACT_REF,
    NOW,
    establish_operator_batch,
    establish_zero_delta_operator,
    normalized_candidate,
    write_config,
    write_pipeline_jsonl,
    write_profile,
)


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []

    def evaluate(self, *, candidates, policy, profile):
        del policy, profile
        ids = tuple(candidate.vacancy_id for candidate in candidates)
        self.calls.append(ids)
        return SemanticAdapterResult(
            adapter_ref="g0-characterization-adapter",
            model_ref="g0-characterization-model",
            decisions=tuple(
                SemanticDecision(
                    vacancy_id=candidate.vacancy_id,
                    decision=SemanticDecisionKind.HOLD_VERIFY,
                    reason_code="CARD_AMBIGUOUS",
                    reason="Synthetic G0 characterization decision.",
                    evidence_fields=("title",),
                )
                for candidate in candidates
            ),
        )


def _qualification_config(tmp_path: Path, *, jit_limit: int = 20) -> tuple[Path, Path]:
    qroot = tmp_path / "qualification"
    qroot.mkdir()
    pipeline = write_pipeline_jsonl(tmp_path / "pipeline.jsonl", (), now=NOW)
    profile = write_profile(tmp_path / "profile.md")
    config = write_config(
        qroot / "config.json",
        pipeline_snapshot=pipeline,
        profile_context=profile,
        jit_limit=jit_limit,
    )
    return qroot, config


def _append_completed_routine_batch(root: Path, *, vacancy_id: str) -> str:
    run_id = "hh-inc-20260902T130000-test"
    operation_id = f"op-{run_id}"
    create_operation(root, operation_id)
    item = CandidateBatchItem(
        operator_batch_schema_version=CANDIDATE_BATCH_SCHEMA_VERSION,
        operation_id=operation_id,
        retrieval_run_id=run_id,
        operational_contract_ref=CONTRACT_REF,
        disposition="NEW",
        current_fingerprint="sha256:" + "f" * 64,
        previous_fingerprint=None,
        candidate=normalized_candidate(
            vacancy_id,
            published_at="2026-09-02T13:00:00+00:00",
            retrieved_at="2026-09-02T13:00:00+00:00",
        ),
    )
    batch_ref, digest = write_candidate_batch(root, operation_id, (item,))
    write_operation(
        root,
        operation_id,
        {
            "mode": OperationMode.ROUTINE.value,
            "epoch_id": "epoch-20260902-test",
            "retrieval_run_id": run_id,
            "operational_contract_ref": CONTRACT_REF,
            "state": "COMPLETE",
            "started_at": "2026-09-02T12:59:00+00:00",
            "completed_at": "2026-09-02T13:01:00+00:00",
            "counts": {"new": 1, "changed": 0, "unchanged": 0, "ready": 1},
            "candidate_batch_ref": batch_ref,
            "output_digest": digest,
            "phase18_output_digest": "sha256:" + "d" * 64,
        },
    )
    return operation_id


def test_g0_repeated_raw_qualify_reselects_same_top_twenty(tmp_path: Path) -> None:
    candidates = tuple(
        normalized_candidate(
            str(1000 + index),
            published_at=f"2026-09-02T11:{index:02d}:00+00:00",
        )
        for index in range(21)
    )
    operator_root, _operation_id, _digest = establish_operator_batch(
        tmp_path / "operator", candidates
    )
    qroot, config = _qualification_config(tmp_path)
    first = _Recorder()
    second = _Recorder()

    first_result = qualify(
        operator_root=operator_root,
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=first,
    )
    second_result = qualify(
        operator_root=operator_root,
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=second,
    )

    assert len(first.calls) == len(second.calls) == 1
    assert len(first.calls[0]) == 20
    assert second.calls[0] == first.calls[0]
    assert first_result.counts["deferred_jit_limit"] == 1
    assert second_result.counts["deferred_jit_limit"] == 1


def test_g0_latest_completed_routine_changes_candidate_batch_owner(tmp_path: Path) -> None:
    root, first_operation_id, _digest = establish_operator_batch(
        tmp_path / "operator", (normalized_candidate("101"),)
    )
    assert load_latest_candidate_batch(root).operation_id == first_operation_id

    second_operation_id = _append_completed_routine_batch(root, vacancy_id="202")
    source = load_latest_candidate_batch(root)

    assert source.operation_id == second_operation_id
    assert [candidate.vacancy_id for candidate in source.candidates] == ["202"]


def test_g0_zero_delta_latest_routine_does_not_resurrect_older_work(tmp_path: Path) -> None:
    root, operation_id = establish_zero_delta_operator(tmp_path / "operator")

    source = load_latest_candidate_batch(root)

    assert source.operation_id == operation_id
    assert source.candidates == ()
    assert source.candidate_batch_ref is None
    assert source.candidate_batch_digest is None


def test_g4_verifier_exposes_explicit_qualification_selector_only() -> None:
    parameters = inspect.signature(verify).parameters

    assert "qualification_id" in parameters
    assert "source_qualification_id" not in parameters


def test_g0_jit_limit_above_twenty_is_rejected(tmp_path: Path) -> None:
    qroot, config = _qualification_config(tmp_path, jit_limit=21)

    with pytest.raises(QualificationConfigError):
        load_qualification_config(qroot, config)


def test_g0_owner_locks_do_not_form_a_process_wide_lock(tmp_path: Path) -> None:
    operator_root, _operation_id, _digest = establish_operator_batch(
        tmp_path / "operator", (normalized_candidate("101"),)
    )
    qroot, _config = _qualification_config(tmp_path)

    with OperatorLock(operator_root):
        # Characterizes the missing cross-owner orchestration lock before G2.
        with QualificationLock(qroot):
            pass
