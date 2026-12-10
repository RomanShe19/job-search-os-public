from __future__ import annotations

from pathlib import Path

import pytest

from hh_retrieval.contracts import FailureKind
from hh_retrieval.operator_models import OperationMode, OperationResult, OperationState, ReasonCode
from hh_retrieval.phase10 import ExactFetchOutcome, ExactSourceKind, ExactVacancyStatus, FullJDEvidence
from hh_retrieval.process_service import process
from hh_retrieval.qualification_codex import ADAPTER_REF as QUALIFICATION_ADAPTER_REF
from hh_retrieval.qualification_codex import CONTRACT_DIGEST as QUALIFICATION_CONTRACT_DIGEST
from hh_retrieval.qualification_codex import MODEL as QUALIFICATION_MODEL
from hh_retrieval.qualification_models import SemanticDecision, SemanticDecisionKind
from hh_retrieval.qualification_semantic import SemanticAdapterResult
from hh_retrieval.qualification_work_state import (
    ProcessBusyError,
    ProcessLock,
    read_work_state,
)
from hh_retrieval.verification_state import validate_verification_root

from tests.qualification_helpers import NOW, establish_zero_delta_operator, write_pipeline_jsonl
from tests.test_qualification_process import (
    _setup_structured,
    _write_fact_pack,
    _write_structured_config,
)
from tests.test_verification_progress import _append_batch


class _AcceptedHoldEvaluator:
    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []

    def evaluate(self, *, candidates, policy, profile):
        del policy, profile
        ids = tuple(candidate.vacancy_id for candidate in candidates)
        self.calls.append(ids)
        return SemanticAdapterResult(
            adapter_ref=QUALIFICATION_ADAPTER_REF,
            model_ref=QUALIFICATION_MODEL,
            decisions=tuple(
                SemanticDecision(
                    vacancy_id=candidate.vacancy_id,
                    decision=SemanticDecisionKind.HOLD_VERIFY,
                    reason_code="CARD_AMBIGUOUS",
                    reason="Synthetic process-service HOLD decision.",
                    evidence_fields=("title",),
                )
                for candidate in candidates
            ),
            runtime_metadata={
                "runtime_version": "codex-cli 0.150.1",
                "model": QUALIFICATION_MODEL,
                "model_identity": "REQUESTED",
                "reasoning": "low",
                "contract_digest": QUALIFICATION_CONTRACT_DIGEST,
                "input_bytes": 1000,
                "elapsed_ms": 1000,
                "tools_used": 0,
                "cost_usd": "UNKNOWN",
                "input_tokens": 200,
                "output_tokens": 100,
                "cached_input_tokens": 0,
            },
        )


class _ClosedFetcher:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def fetch(self, request):
        self.calls.append(request.vacancy_id)
        return ExactFetchOutcome(
            FullJDEvidence(
                vacancy_id=request.vacancy_id,
                exact_url=request.exact_url,
                title=f"IT Project Manager {request.vacancy_id}",
                company_name="Example",
                description="Synthetic closed vacancy.",
                retrieved_at=NOW,
                vacancy_status=ExactVacancyStatus.CLOSED,
                source_kind=ExactSourceKind.AUTOMATED_HH_HTML,
                area="Москва",
                work_format="REMOTE",
            ),
            None,
            1,
        )


class _BlockFirstFetcher:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def fetch(self, request):
        self.calls.append(request.vacancy_id)
        return ExactFetchOutcome(None, FailureKind.SESSION_CHALLENGED, 1)


class _RoutineSpy:
    def __init__(self, result: OperationResult) -> None:
        self.result = result
        self.calls = 0

    def __call__(self, runtime_root):
        del runtime_root
        self.calls += 1
        return self.result


class _NonZeroRoutine:
    def __init__(self) -> None:
        self.calls = 0
        self.operation_id: str | None = None

    def __call__(self, runtime_root):
        self.calls += 1
        self.operation_id = _append_batch(Path(runtime_root), vacancy_id="903", hour=13)
        return OperationResult(
            operation_id=self.operation_id,
            mode=OperationMode.ROUTINE,
            state=OperationState.RESULTS_READY,
            retrieval_run_id=self.operation_id.removeprefix("op-"),
            counts={"new": 1, "changed": 0, "unchanged": 10, "ready": 1},
            reason_code=ReasonCode.NONE,
            active_epoch_id="epoch-20260902-test",
        )


def _zero_delta_result() -> OperationResult:
    return OperationResult(
        operation_id="op-hh-inc-20260902T130000-zero",
        mode=OperationMode.ROUTINE,
        state=OperationState.NO_CHANGES,
        retrieval_run_id="hh-inc-20260902T130000-zero",
        counts={"new": 0, "changed": 0, "unchanged": 10, "ready": 0},
        reason_code=ReasonCode.NONE,
        active_epoch_id="epoch-20260902-test",
    )


def _zero_setup(tmp_path: Path):
    operator_root, _operation_id = establish_zero_delta_operator(tmp_path / "operator")
    qroot = tmp_path / "qualification"
    qroot.mkdir()
    pipeline = write_pipeline_jsonl(tmp_path / "pipeline.jsonl", (), now=NOW)
    config = _write_structured_config(
        qroot,
        pipeline,
        _write_fact_pack(tmp_path / "fact-pack.json"),
    )
    return operator_root, qroot, config


def test_existing_backlog_drains_progressively_without_starting_new_retrieval(tmp_path: Path) -> None:
    operator_root, _operation_id, qroot, config = _setup_structured(tmp_path, 41)
    evaluator = _AcceptedHoldEvaluator()
    fetcher = _ClosedFetcher()
    routine = _RoutineSpy(_zero_delta_result())

    result = process(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=tmp_path / "verification",
        qualification_config=config,
        now=NOW,
        semantic_evaluator=evaluator,
        fetcher=fetcher,
        sleeper=lambda _: None,
        routine_runner=routine,
    )

    assert result.state == "COMPLETE"
    assert result.reason_code == "NONE"
    assert result.semantic_reviewed == 41
    assert result.semantic_pending == 0
    assert result.chunks == 3
    assert result.verification_resolved == 3
    assert result.verification_pending == 0
    assert routine.calls == 0
    assert [len(call) for call in evaluator.calls] == [20, 20, 1]
    assert len(fetcher.calls) == 41


def test_network_blocker_stops_network_but_semantic_drain_continues_to_zero(tmp_path: Path) -> None:
    operator_root, _operation_id, qroot, config = _setup_structured(tmp_path, 41)
    evaluator = _AcceptedHoldEvaluator()
    fetcher = _BlockFirstFetcher()
    routine = _RoutineSpy(_zero_delta_result())

    result = process(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=tmp_path / "verification",
        qualification_config=config,
        now=NOW,
        semantic_evaluator=evaluator,
        fetcher=fetcher,
        sleeper=lambda _: None,
        routine_runner=routine,
    )

    assert result.state == "STOPPED_SAFE"
    assert result.reason_code == "SESSION_CHALLENGED"
    assert result.network_blocker == "SESSION_CHALLENGED"
    assert result.semantic_reviewed == 41
    assert result.semantic_pending == 0
    assert result.verification_pending == 3
    assert result.verification_resolved == 0
    assert len(fetcher.calls) == 1
    assert [len(call) for call in evaluator.calls] == [20, 20, 1]
    assert routine.calls == 0
    blocker = read_work_state(qroot)["network_blocker"]
    assert isinstance(blocker, dict)
    assert blocker["reason_code"] == "SESSION_CHALLENGED"


def test_zero_backlog_runs_exactly_one_routine_and_does_no_semantic_work(tmp_path: Path) -> None:
    operator_root, qroot, config = _zero_setup(tmp_path)
    evaluator = _AcceptedHoldEvaluator()
    routine = _RoutineSpy(_zero_delta_result())

    result = process(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=validate_verification_root(tmp_path / "verification"),
        qualification_config=config,
        now=NOW,
        semantic_evaluator=evaluator,
        fetcher=_ClosedFetcher(),
        sleeper=lambda _: None,
        routine_runner=routine,
    )

    assert result.state == "COMPLETE"
    assert result.retrieval_state == OperationState.NO_CHANGES.value
    assert result.retrieval_new == 0
    assert result.retrieval_changed == 0
    assert result.semantic_reviewed == 0
    assert result.semantic_pending == 0
    assert result.verification_pending == 0
    assert evaluator.calls == []
    assert routine.calls == 1


def test_zero_backlog_nonzero_routine_processes_only_new_delta_in_same_invocation(
    tmp_path: Path,
) -> None:
    operator_root, qroot, config = _zero_setup(tmp_path)
    evaluator = _AcceptedHoldEvaluator()
    fetcher = _ClosedFetcher()
    routine = _NonZeroRoutine()

    result = process(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=tmp_path / "verification",
        qualification_config=config,
        now=NOW.replace(hour=13),
        semantic_evaluator=evaluator,
        fetcher=fetcher,
        sleeper=lambda _: None,
        routine_runner=routine,
    )

    assert result.state == "COMPLETE"
    assert result.retrieval_state == OperationState.RESULTS_READY.value
    assert result.retrieval_new == 1
    assert result.retrieval_changed == 0
    assert result.semantic_reviewed == 1
    assert result.semantic_pending == 0
    assert result.verification_resolved == 1
    assert result.verification_pending == 0
    assert evaluator.calls == [("903",)]
    assert fetcher.calls == ["903"]
    assert routine.calls == 1


def test_repeated_process_with_zero_delta_never_reprocesses_completed_semantics(tmp_path: Path) -> None:
    operator_root, _operation_id, qroot, config = _setup_structured(tmp_path, 1)
    evaluator = _AcceptedHoldEvaluator()
    first = process(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=tmp_path / "verification",
        qualification_config=config,
        now=NOW,
        semantic_evaluator=evaluator,
        fetcher=_ClosedFetcher(),
        sleeper=lambda _: None,
        routine_runner=_RoutineSpy(_zero_delta_result()),
    )
    assert first.semantic_pending == 0
    assert len(evaluator.calls) == 1

    routine = _RoutineSpy(_zero_delta_result())
    second = process(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=tmp_path / "verification",
        qualification_config=config,
        now=NOW,
        semantic_evaluator=evaluator,
        fetcher=_ClosedFetcher(),
        sleeper=lambda _: None,
        routine_runner=routine,
    )

    assert second.state == "COMPLETE"
    assert second.semantic_reviewed == 0
    assert second.semantic_pending == 0
    assert second.verification_pending == 0
    assert len(evaluator.calls) == 1
    assert routine.calls == 1


def test_second_process_start_is_busy(tmp_path: Path) -> None:
    operator_root, _operation_id, qroot, config = _setup_structured(tmp_path, 1)

    with ProcessLock(qroot):
        with pytest.raises(ProcessBusyError):
            process(
                operator_root=operator_root,
                qualification_root=qroot,
                verification_root=tmp_path / "verification",
                qualification_config=config,
                now=NOW,
                semantic_evaluator=_AcceptedHoldEvaluator(),
                fetcher=_ClosedFetcher(),
                sleeper=lambda _: None,
                routine_runner=_RoutineSpy(_zero_delta_result()),
            )
