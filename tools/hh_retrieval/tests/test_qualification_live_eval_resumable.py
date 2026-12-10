from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from hh_retrieval.qualification_codex import ADAPTER_REF, CONTRACT_DIGEST, MODEL, REASONING, VERSION
from hh_retrieval.qualification_inputs import TextContext
from hh_retrieval.qualification_live_eval import LiveEvalError, ReusableBaseline
from hh_retrieval.qualification_live_eval_resumable import evaluate_live_sample_resumable
from hh_retrieval.qualification_models import (
    DuplicateState,
    QualificationCandidate,
    SemanticDecision,
    SemanticDecisionKind,
)
from hh_retrieval.qualification_semantic import SemanticAdapterError, SemanticAdapterResult


def _candidate(index: int) -> QualificationCandidate:
    published = datetime(2026, 9, 3, 12, 0, tzinfo=UTC) - timedelta(minutes=index)
    return QualificationCandidate(
        vacancy_id=str(300000000 + index),
        company_name=f"Company {index}",
        title=f"Project Manager {index}",
        exact_url=f"https://hh.ru/vacancy/{300000000 + index}",
        area="Moscow",
        work_format="REMOTE",
        salary=None,
        published_at=published.isoformat(),
        updated_at=None,
        retrieved_at=published.isoformat(),
        disposition="NEW",
        duplicate_state=DuplicateState.CLEAR,
    )


def _decision(candidate: QualificationCandidate) -> SemanticDecision:
    return SemanticDecision(
        vacancy_id=candidate.vacancy_id,
        decision=SemanticDecisionKind.HOLD_VERIFY,
        reason_code="CARD_AMBIGUOUS",
        reason="Full vacancy duties are required before exact verification.",
        evidence_fields=("title",),
    )


def _metadata() -> dict[str, object]:
    return {
        "runtime_version": VERSION,
        "model": MODEL,
        "model_identity": "REQUESTED",
        "reasoning": REASONING,
        "contract_digest": CONTRACT_DIGEST,
        "cost_usd": "UNKNOWN",
        "input_bytes": 1000,
        "elapsed_ms": 1000,
        "tools_used": 0,
        "input_tokens": 200,
        "output_tokens": 100,
        "cached_input_tokens": 0,
    }


def _baseline(candidates: tuple[QualificationCandidate, ...]) -> ReusableBaseline:
    return ReusableBaseline(
        qualification_id="qual-existing-20",
        decisions=tuple(_decision(candidate) for candidate in candidates[:20]),
        runtime_metadata=_metadata(),
    )


class _FailingEvaluator:
    def __init__(self, *, fail_call: int | None = None) -> None:
        self.fail_call = fail_call
        self.calls: list[tuple[str, ...]] = []

    def evaluate(self, *, candidates, policy, profile) -> SemanticAdapterResult:
        del policy, profile
        self.calls.append(tuple(candidate.vacancy_id for candidate in candidates))
        if self.fail_call is not None and len(self.calls) == self.fail_call:
            raise SemanticAdapterError("RUNTIME_TIMEOUT")
        return SemanticAdapterResult(
            adapter_ref=ADAPTER_REF,
            model_ref=MODEL,
            decisions=tuple(_decision(candidate) for candidate in candidates),
            runtime_metadata=_metadata(),
        )


def _contexts() -> tuple[TextContext, TextContext]:
    return (
        TextContext(digest="sha256:" + "1" * 64, text="policy"),
        TextContext(digest="sha256:" + "2" * 64, text="profile"),
    )


def test_resumable_eval_checkpoints_successful_chunks_before_safe_failure(tmp_path: Path) -> None:
    candidates = tuple(_candidate(index) for index in range(1, 101))
    evaluator = _FailingEvaluator(fail_call=3)
    policy, profile = _contexts()

    with pytest.raises(LiveEvalError, match=r"Semantic batch 61-80 failed safely: RUNTIME_TIMEOUT"):
        evaluate_live_sample_resumable(
            candidates=candidates,
            baseline=_baseline(candidates),
            semantic_evaluator=evaluator,
            policy=policy,
            profile=profile,
            checkpoint_dir=tmp_path,
            eval_identity="a" * 64,
        )

    assert len(evaluator.calls) == 3
    assert (tmp_path / "chunk-021-040.json").is_file()
    assert (tmp_path / "chunk-041-060.json").is_file()
    assert not (tmp_path / "chunk-061-080.json").exists()


def test_resumable_eval_reuses_checkpoints_and_only_retries_remaining_chunks(tmp_path: Path) -> None:
    candidates = tuple(_candidate(index) for index in range(1, 101))
    policy, profile = _contexts()
    first = _FailingEvaluator(fail_call=3)

    with pytest.raises(LiveEvalError):
        evaluate_live_sample_resumable(
            candidates=candidates,
            baseline=_baseline(candidates),
            semantic_evaluator=first,
            policy=policy,
            profile=profile,
            checkpoint_dir=tmp_path,
            eval_identity="b" * 64,
        )

    second = _FailingEvaluator()
    outcome = evaluate_live_sample_resumable(
        candidates=candidates,
        baseline=_baseline(candidates),
        semantic_evaluator=second,
        policy=policy,
        profile=profile,
        checkpoint_dir=tmp_path,
        eval_identity="b" * 64,
    )

    assert len(outcome.decisions) == 100
    assert outcome.batch_sources == ("CHECKPOINT", "CHECKPOINT", "LIVE_EVAL", "LIVE_EVAL")
    assert len(second.calls) == 2
    assert second.calls[0] == tuple(candidate.vacancy_id for candidate in candidates[60:80])
    assert second.calls[1] == tuple(candidate.vacancy_id for candidate in candidates[80:100])


def test_resumable_eval_fails_closed_on_checkpoint_identity_drift(tmp_path: Path) -> None:
    candidates = tuple(_candidate(index) for index in range(1, 101))
    policy, profile = _contexts()
    first = _FailingEvaluator(fail_call=2)

    with pytest.raises(LiveEvalError):
        evaluate_live_sample_resumable(
            candidates=candidates,
            baseline=_baseline(candidates),
            semantic_evaluator=first,
            policy=policy,
            profile=profile,
            checkpoint_dir=tmp_path,
            eval_identity="c" * 64,
        )

    checkpoint = tmp_path / "chunk-021-040.json"
    text = checkpoint.read_text(encoding="utf-8")
    checkpoint.write_text(
        text.replace(
            '"eval_identity": "' + "c" * 64 + '"',
            '"eval_identity": "' + "d" * 64 + '"',
        ),
        encoding="utf-8",
    )

    second = _FailingEvaluator()
    with pytest.raises(LiveEvalError, match="checkpoint provenance"):
        evaluate_live_sample_resumable(
            candidates=candidates,
            baseline=_baseline(candidates),
            semantic_evaluator=second,
            policy=policy,
            profile=profile,
            checkpoint_dir=tmp_path,
            eval_identity="c" * 64,
        )

    assert second.calls == []
