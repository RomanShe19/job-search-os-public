from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from hh_retrieval.qualification_codex import (
    ADAPTER_REF,
    CONTRACT_DIGEST,
    MODEL,
    REASONING,
    VERSION,
)
from hh_retrieval.qualification_inputs import TextContext
from hh_retrieval.qualification_live_eval import (
    LiveEvalError,
    ReusableBaseline,
    evaluate_live_sample,
    write_live_eval_report,
)
from hh_retrieval.qualification_models import (
    DuplicateState,
    QualificationCandidate,
    SemanticDecision,
    SemanticDecisionKind,
)
from hh_retrieval.qualification_semantic import SemanticAdapterResult


def _candidate(index: int) -> QualificationCandidate:
    published = datetime(2026, 9, 3, 12, 0, tzinfo=UTC) - timedelta(minutes=index)
    return QualificationCandidate(
        vacancy_id=str(200000000 + index),
        company_name=f"Company {index}",
        title=f"Project Manager {index}",
        exact_url=f"https://hh.ru/vacancy/{200000000 + index}",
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


def _metadata(elapsed_ms: int = 1000) -> dict[str, object]:
    return {
        "runtime_version": VERSION,
        "model": MODEL,
        "model_identity": "REQUESTED",
        "reasoning": REASONING,
        "contract_digest": CONTRACT_DIGEST,
        "cost_usd": "UNKNOWN",
        "input_bytes": 1000,
        "elapsed_ms": elapsed_ms,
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
            adapter_ref=ADAPTER_REF,
            model_ref=MODEL,
            decisions=tuple(_decision(candidate) for candidate in candidates),
            runtime_metadata=_metadata(),
        )


def _baseline(candidates: tuple[QualificationCandidate, ...]) -> ReusableBaseline:
    return ReusableBaseline(
        qualification_id="qual-existing-20",
        decisions=tuple(_decision(candidate) for candidate in candidates[:20]),
        runtime_metadata=_metadata(),
    )


def test_live_eval_reuses_20_and_evaluates_80_in_four_bounded_calls() -> None:
    candidates = tuple(_candidate(index) for index in range(1, 101))
    evaluator = _FakeEvaluator()

    outcome = evaluate_live_sample(
        candidates=candidates,
        baseline=_baseline(candidates),
        semantic_evaluator=evaluator,
        policy=TextContext(digest="sha256:" + "1" * 64, text="policy"),
        profile=TextContext(digest="sha256:" + "2" * 64, text="profile"),
    )

    assert len(outcome.sample) == 100
    assert len(outcome.decisions) == 100
    assert len(outcome.batch_metadata) == 4
    assert [len(call) for call in evaluator.calls] == [20, 20, 20, 20]
    assert evaluator.calls[0] == tuple(candidate.vacancy_id for candidate in candidates[20:40])
    assert evaluator.calls[-1] == tuple(candidate.vacancy_id for candidate in candidates[80:100])


def test_live_eval_rejects_baseline_identity_drift_before_new_model_calls() -> None:
    candidates = tuple(_candidate(index) for index in range(1, 101))
    evaluator = _FakeEvaluator()
    wrong = ReusableBaseline(
        qualification_id="qual-wrong",
        decisions=tuple(_decision(candidate) for candidate in candidates[1:21]),
        runtime_metadata=_metadata(),
    )

    with pytest.raises(LiveEvalError, match="identity/order"):
        evaluate_live_sample(
            candidates=candidates,
            baseline=wrong,
            semantic_evaluator=evaluator,
            policy=TextContext(digest="sha256:" + "1" * 64, text="policy"),
            profile=TextContext(digest="sha256:" + "2" * 64, text="profile"),
        )

    assert evaluator.calls == []


def test_live_eval_rejects_runtime_contract_drift() -> None:
    candidates = tuple(_candidate(index) for index in range(1, 101))
    metadata = _metadata()
    metadata["contract_digest"] = "sha256:" + "0" * 64
    baseline = ReusableBaseline(
        qualification_id="qual-drift",
        decisions=tuple(_decision(candidate) for candidate in candidates[:20]),
        runtime_metadata=metadata,
    )

    with pytest.raises(LiveEvalError, match="reviewed prompt/runtime"):
        evaluate_live_sample(
            candidates=candidates,
            baseline=baseline,
            semantic_evaluator=_FakeEvaluator(),
            policy=TextContext(digest="sha256:" + "1" * 64, text="policy"),
            profile=TextContext(digest="sha256:" + "2" * 64, text="profile"),
        )


def test_live_eval_report_is_local_immutable_json(tmp_path: Path) -> None:
    report = {"schema_version": 1, "state": "COMPLETE", "reviewed": []}

    path = write_live_eval_report(
        tmp_path,
        report,
        now=datetime(2026, 9, 3, 13, 0, tzinfo=UTC),
    )

    assert path.parent == tmp_path / "evals"
    assert path.name.startswith("mvpb-live-100-20260903T130000Z-")
    assert path.suffix == ".json"
    assert '"state": "COMPLETE"' in path.read_text(encoding="utf-8")


def test_powershell_wrapper_is_ascii_only_and_calls_python_runner() -> None:
    script = Path(__file__).parents[1] / "scripts" / "mvpb-live-eval-100.ps1"
    raw = script.read_bytes()

    raw.decode("ascii")
    text = raw.decode("ascii")
    assert "mvpb-live-eval-100.py" in text
    assert "PYTHONPATH" in text
