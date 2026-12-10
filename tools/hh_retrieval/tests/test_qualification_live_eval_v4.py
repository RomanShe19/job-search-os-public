from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from hh_retrieval import qualification_codex as production
from hh_retrieval import qualification_codex_eval_v4 as v4
from hh_retrieval.qualification_inputs import TextContext
from hh_retrieval.qualification_live_eval import LiveEvalError
from hh_retrieval.qualification_live_eval_v4 import evaluate_live_sample_v4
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
        "runtime_version": v4.VERSION,
        "model": v4.MODEL,
        "model_identity": "REQUESTED",
        "reasoning": v4.REASONING,
        "contract_digest": v4.CONTRACT_DIGEST,
        "cost_usd": "UNKNOWN",
        "input_bytes": 1000,
        "elapsed_ms": 1000,
        "tools_used": 0,
        "input_tokens": 200,
        "output_tokens": 100,
        "cached_input_tokens": 0,
    }


class _FakeEvaluator:
    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []

    def evaluate(self, *, candidates, policy, profile) -> SemanticAdapterResult:
        del policy, profile
        self.calls.append(tuple(candidate.vacancy_id for candidate in candidates))
        return SemanticAdapterResult(
            adapter_ref=v4.ADAPTER_REF,
            model_ref=v4.MODEL,
            decisions=tuple(_decision(candidate) for candidate in candidates),
            runtime_metadata=_metadata(),
        )


class _BadMappingEvaluator:
    def evaluate(self, *, candidates, policy, profile) -> SemanticAdapterResult:
        del policy, profile
        decisions = [_decision(candidate) for candidate in candidates]
        first = decisions[0]
        decisions[0] = SemanticDecision(
            vacancy_id=first.vacancy_id,
            decision=SemanticDecisionKind.ACTIONABLE,
            reason_code="CARD_AMBIGUOUS",
            reason="Synthetic invalid mapping.",
            evidence_fields=("title",),
        )
        return SemanticAdapterResult(
            adapter_ref=v4.ADAPTER_REF,
            model_ref=v4.MODEL,
            decisions=tuple(decisions),
            runtime_metadata=_metadata(),
        )


def test_v4_prompt_makes_validator_mapping_explicit_and_differs_from_locked_v5() -> None:
    assert "ACTIONABLE -> CARD_SCOPE_MATCH" in v4.PROMPT
    assert "SKIP_SCOPE -> CARD_SCOPE_MISMATCH" in v4.PROMPT
    assert "HOLD_VERIFY -> CARD_AMBIGUOUS, GEOGRAPHY_UNKNOWN, or MATERIAL_GAP" in v4.PROMPT
    assert v4.CONTRACT_DIGEST != production.CONTRACT_DIGEST
    assert v4.ADAPTER_REF == "codex-cli-0.150.1-mvpb-pencil-v4"
    assert production.ADAPTER_REF == "codex-cli-0.150.1-mvpb-v5"


def test_v4_fresh_eval_runs_five_bounded_calls_then_reuses_all_checkpoints(
    tmp_path: Path,
) -> None:
    candidates = tuple(_candidate(index) for index in range(1, 101))
    policy = TextContext(digest="sha256:" + "1" * 64, text="policy")
    profile = TextContext(digest="sha256:" + "2" * 64, text="profile")
    checkpoint_dir = tmp_path / "checkpoints"

    first = _FakeEvaluator()
    outcome = evaluate_live_sample_v4(
        candidates=candidates,
        semantic_evaluator=first,
        policy=policy,
        profile=profile,
        checkpoint_dir=checkpoint_dir,
        eval_identity="v4-test-identity",
    )

    assert len(outcome.decisions) == 100
    assert [len(call) for call in first.calls] == [20, 20, 20, 20, 20]
    assert outcome.batch_sources == ("LIVE_EVAL",) * 5

    second = _FakeEvaluator()
    resumed = evaluate_live_sample_v4(
        candidates=candidates,
        semantic_evaluator=second,
        policy=policy,
        profile=profile,
        checkpoint_dir=checkpoint_dir,
        eval_identity="v4-test-identity",
    )

    assert second.calls == []
    assert resumed.batch_sources == ("CHECKPOINT",) * 5
    assert resumed.decisions == outcome.decisions


def test_v4_eval_rejects_reason_code_decision_mismatch_before_checkpoint(tmp_path: Path) -> None:
    candidates = tuple(_candidate(index) for index in range(1, 101))

    with pytest.raises(LiveEvalError, match="mapping"):
        evaluate_live_sample_v4(
            candidates=candidates,
            semantic_evaluator=_BadMappingEvaluator(),
            policy=TextContext(digest="sha256:" + "1" * 64, text="policy"),
            profile=TextContext(digest="sha256:" + "2" * 64, text="profile"),
            checkpoint_dir=tmp_path / "checkpoints",
            eval_identity="bad-mapping",
        )

    assert list((tmp_path / "checkpoints").glob("*.json")) == []


def _runtime_events(request: dict, *, mismatch: bool = False) -> list[dict]:
    decisions = []
    for index, candidate in enumerate(request["candidates"]):
        decision = "HOLD_VERIFY"
        reason_code = "CARD_AMBIGUOUS"
        if mismatch and index == 0:
            decision = "ACTIONABLE"
        decisions.append(
            {
                "vacancy_id": candidate["vacancy_id"],
                "decision": decision,
                "reason_code": reason_code,
                "reason": "Card requires verification.",
                "evidence_fields": ["title"],
            }
        )
    return [
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "text": json.dumps({"decisions": decisions})},
        },
        {
            "type": "turn.completed",
            "usage": {"input_tokens": 1000, "output_tokens": 300, "cached_input_tokens": 0},
        },
    ]


def _request() -> dict[str, object]:
    policy = "policy"
    profile = "profile"
    import hashlib

    return {
        "schema_version": 1,
        "task": "HH_MVPB_CARD_LEVEL_JIT_QUALIFICATION",
        "policy": {
            "digest": "sha256:" + hashlib.sha256(policy.encode()).hexdigest(),
            "text": policy,
        },
        "profile": {
            "digest": "sha256:" + hashlib.sha256(profile.encode()).hexdigest(),
            "text": profile,
        },
        "candidates": [_candidate(1).as_semantic_dict()],
    }


def test_v4_runtime_preserves_fail_closed_mapping_validator(monkeypatch) -> None:
    request = _request()
    monkeypatch.setattr(v4.shutil, "which", lambda _: "codex")
    monkeypatch.setattr(
        v4.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess([], 0, v4.VERSION.encode()),
    )
    monkeypatch.setattr(v4.base, "child_environment", lambda _: {})
    monkeypatch.setattr(v4.base, "run_events", lambda *args: _runtime_events(request, mismatch=True))

    with pytest.raises(SemanticAdapterError, match="REASON_CODE_DECISION_MISMATCH"):
        v4.evaluate(request)


def test_cli_runner_points_to_latest_evaluation() -> None:
    script = Path(__file__).parents[1] / "scripts" / "mvpb-live-eval-100.py"
    text = script.read_text(encoding="utf-8")
    assert "qualification_live_eval_v5" in text
    assert "run_live_eval_100_v5" in text
