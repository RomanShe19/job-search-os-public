from __future__ import annotations

import pytest

from hh_retrieval.qualification_chunk_service import _evaluate_semantic_with_bounded_retry
from hh_retrieval.qualification_semantic import SemanticAdapterError, SemanticAdapterResult


RETRYABLE_MODEL_OUTPUT_CODES = (
    "REASON_CODE_DECISION_MISMATCH",
    "SCOPE_REJECT_EVIDENCE_MISSING",
    "EVIDENCE_FIELD_ABSENT",
    "SEMANTIC_RESPONSE_IDENTITY_DUPLICATE",
    "SEMANTIC_RESPONSE_IDENTITY_INCOMPLETE",
    "SEMANTIC_RESPONSE_EVIDENCE_FIELDS_DUPLICATE",
)


class SequenceEvaluator:
    def __init__(self, outcomes: list[object]) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[tuple[object, object, object]] = []

    def evaluate(self, *, candidates, policy, profile):
        self.calls.append((candidates, policy, profile))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def _success() -> SemanticAdapterResult:
    return SemanticAdapterResult(
        adapter_ref="synthetic-retry-adapter",
        model_ref="synthetic-retry-model",
        decisions=(),
    )


@pytest.mark.parametrize("detail_code", RETRYABLE_MODEL_OUTPUT_CODES)
def test_reviewed_model_output_failure_retries_once_on_identical_inputs(detail_code: str) -> None:
    success = _success()
    evaluator = SequenceEvaluator([SemanticAdapterError(detail_code), success])
    candidates = ("candidate",)
    policy = object()
    profile = object()

    result = _evaluate_semantic_with_bounded_retry(
        evaluator,
        candidates=candidates,
        policy=policy,
        profile=profile,
    )

    assert result is success
    assert evaluator.calls == [
        (candidates, policy, profile),
        (candidates, policy, profile),
    ]


@pytest.mark.parametrize("detail_code", RETRYABLE_MODEL_OUTPUT_CODES)
def test_second_reviewed_model_output_failure_still_fails_closed(detail_code: str) -> None:
    evaluator = SequenceEvaluator(
        [
            SemanticAdapterError(detail_code),
            SemanticAdapterError(detail_code),
            _success(),
        ]
    )
    candidates = ("candidate",)
    policy = object()
    profile = object()

    with pytest.raises(SemanticAdapterError, match=detail_code):
        _evaluate_semantic_with_bounded_retry(
            evaluator,
            candidates=candidates,
            policy=policy,
            profile=profile,
        )

    assert evaluator.calls == [
        (candidates, policy, profile),
        (candidates, policy, profile),
    ]


def test_unreviewed_model_schema_failure_is_not_retried() -> None:
    evaluator = SequenceEvaluator(
        [SemanticAdapterError("MODEL_SCHEMA_INVALID"), _success()]
    )
    candidates = ("candidate",)
    policy = object()
    profile = object()

    with pytest.raises(SemanticAdapterError, match="MODEL_SCHEMA_INVALID"):
        _evaluate_semantic_with_bounded_retry(
            evaluator,
            candidates=candidates,
            policy=policy,
            profile=profile,
        )

    assert evaluator.calls == [(candidates, policy, profile)]
