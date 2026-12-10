from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from hh_retrieval.operator_state import write_active
from hh_retrieval.qualification_cohort import load_candidate_batch_by_operation
from hh_retrieval.qualification_models import SemanticDecision, SemanticDecisionKind
from hh_retrieval.qualification_process import drain_semantic_backlog
from hh_retrieval.qualification_reconcile import reconcile_candidate_batch
from hh_retrieval.qualification_semantic import SemanticAdapterResult
from hh_retrieval.qualification_service import qualify
from hh_retrieval.qualification_state import validate_qualification_root
from hh_retrieval.qualification_work_state import (
    QualificationWorkStateError,
    empty_work_state,
    read_work_state,
    write_work_state,
)

from tests.qualification_helpers import (
    CONTRACT_REF,
    NOW,
    establish_operator_batch,
    normalized_candidate,
    write_config,
    write_pipeline_jsonl,
    write_profile,
)


class CountingHoldEvaluator:
    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []

    def evaluate(self, *, candidates, policy, profile):
        assert policy.digest.startswith("sha256:")
        assert profile.digest.startswith("sha256:")
        ids = tuple(candidate.vacancy_id for candidate in candidates)
        self.calls.append(ids)
        return SemanticAdapterResult(
            adapter_ref="synthetic-process",
            model_ref="synthetic-model",
            decisions=tuple(
                SemanticDecision(
                    vacancy_id=candidate.vacancy_id,
                    decision=SemanticDecisionKind.HOLD_VERIFY,
                    reason_code="CARD_AMBIGUOUS",
                    reason="Synthetic semantic process decision.",
                    evidence_fields=("title",),
                )
                for candidate in candidates
            ),
        )


def _digest(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _write_fact_pack(path: Path) -> Path:
    value = "Higher education; IT project delivery, integrations, UAT and go-live."
    payload = {
        "schema_version": 1,
        "pack_id": "career-master-test-v1",
        "facts": [
            {
                "fact_id": "career.core",
                "value": value,
                "value_digest": _digest(value),
                "source_id": "master_resume",
                "source_document_digest": "sha256:" + "a" * 64,
                "source_document_version": "master-test-v1",
                "source_locator": "profile/core",
                "verification_state": "VERIFIED",
            }
        ],
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _write_structured_config(
    qroot: Path,
    pipeline: Path,
    fact_pack: Path,
    *,
    semantic_workers: int = 1,
    jit_limit: int = 20,
) -> Path:
    path = qroot / "config.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "pipeline_snapshot": str(pipeline),
                "profile_fact_pack": str(fact_pack),
                "semantic_adapter": ["python", "unused-test-adapter.py"],
                "jit_limit": jit_limit,
                "pipeline_snapshot_max_age_hours": 24,
                "semantic_timeout_seconds": 30,
                "semantic_workers": semantic_workers,
            }
        ),
        encoding="utf-8",
    )
    return path


def _setup_structured(tmp_path: Path, count: int):
    operator_root, operation_id, _digest_ref = establish_operator_batch(
        tmp_path / "operator",
        tuple(normalized_candidate(str(100000 + index)) for index in range(count)),
    )
    qroot = validate_qualification_root(tmp_path / "qualification")
    pipeline = write_pipeline_jsonl(tmp_path / "pipeline.jsonl", (), now=NOW)
    config = _write_structured_config(
        qroot,
        pipeline,
        _write_fact_pack(tmp_path / "fact-pack.json"),
    )
    return operator_root, operation_id, qroot, config


@pytest.mark.parametrize(
    ("count", "expected_chunks"),
    ((21, 2), (40, 2), (41, 3)),
)
def test_semantic_process_drains_cohort_to_zero_and_completed_repeat_is_free(
    tmp_path: Path,
    count: int,
    expected_chunks: int,
) -> None:
    operator_root, _operation_id, qroot, config = _setup_structured(tmp_path, count)
    evaluator = CountingHoldEvaluator()

    first = drain_semantic_backlog(
        operator_root=operator_root,
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=evaluator,
    )

    assert first.state == "SEMANTIC_COMPLETE"
    assert first.reason_code == "NONE"
    assert first.chunks == expected_chunks
    assert first.semantic_processed == count
    assert first.semantic_pending == 0
    assert len(evaluator.calls) == expected_chunks
    assert all(1 <= len(call) <= 20 for call in evaluator.calls)
    flattened = [vacancy_id for call in evaluator.calls for vacancy_id in call]
    assert len(flattened) == len(set(flattened)) == count

    calls_before = list(evaluator.calls)
    second = drain_semantic_backlog(
        operator_root=operator_root,
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=evaluator,
    )
    assert second.state == "SEMANTIC_COMPLETE"
    assert second.chunks == 0
    assert second.semantic_processed == 0
    assert second.semantic_pending == 0
    assert evaluator.calls == calls_before


def test_current_844_legacy_shape_imports_20_and_semantically_drains_only_remaining_824(
    tmp_path: Path,
) -> None:
    candidates = tuple(normalized_candidate(str(100000 + index)) for index in range(844))
    operator_root, _operation_id, _digest_ref = establish_operator_batch(
        tmp_path / "operator", candidates
    )
    qroot = validate_qualification_root(tmp_path / "qualification")
    pipeline = write_pipeline_jsonl(tmp_path / "pipeline.jsonl", (), now=NOW)
    legacy_profile = write_profile(tmp_path / "legacy-profile.md")
    legacy_config = write_config(
        qroot / "config.json",
        pipeline_snapshot=pipeline,
        profile_context=legacy_profile,
        jit_limit=20,
    )
    legacy_evaluator = CountingHoldEvaluator()
    legacy = qualify(
        operator_root=operator_root,
        qualification_root=qroot,
        config_path=legacy_config,
        now=NOW,
        semantic_evaluator=legacy_evaluator,
    )
    assert legacy.counts["semantic_evaluated"] == 20
    assert legacy.counts["deferred_jit_limit"] == 824

    structured_config = _write_structured_config(
        qroot,
        pipeline,
        _write_fact_pack(tmp_path / "fact-pack.json"),
    )
    process_evaluator = CountingHoldEvaluator()
    result = drain_semantic_backlog(
        operator_root=operator_root,
        qualification_root=qroot,
        config_path=structured_config,
        now=NOW,
        semantic_evaluator=process_evaluator,
    )

    assert result.state == "SEMANTIC_COMPLETE"
    assert result.semantic_processed == 824
    assert result.semantic_pending == 0
    assert result.chunks == 42
    assert [len(call) for call in process_evaluator.calls[:-1]] == [20] * 41
    assert len(process_evaluator.calls[-1]) == 4
    assert all(len(call) <= 20 for call in process_evaluator.calls)
    legacy_ids = {vacancy_id for call in legacy_evaluator.calls for vacancy_id in call}
    process_ids = {vacancy_id for call in process_evaluator.calls for vacancy_id in call}
    assert legacy_ids.isdisjoint(process_ids)
    assert len(legacy_ids) == 20
    assert len(process_ids) == 824

    state = read_work_state(qroot)
    cohort = state["cohorts"][0]
    assert cohort["legacy_import"] is True
    assert cohort["fact_pack_digest"] is not None
    assert state["active_cohort_id"] is None


def test_process_refuses_legacy_profile_context_before_any_semantic_call(tmp_path: Path) -> None:
    operator_root, _operation_id, qroot, _structured = _setup_structured(tmp_path, 1)
    pipeline = write_pipeline_jsonl(tmp_path / "legacy-pipeline.jsonl", (), now=NOW)
    legacy = write_config(
        qroot / "legacy-config.json",
        pipeline_snapshot=pipeline,
        profile_context=write_profile(tmp_path / "legacy.md"),
        jit_limit=20,
    )
    evaluator = CountingHoldEvaluator()

    with pytest.raises(QualificationWorkStateError, match="Structured Master Fact Pack"):
        drain_semantic_backlog(
            operator_root=operator_root,
            qualification_root=qroot,
            config_path=legacy,
            now=NOW,
            semantic_evaluator=evaluator,
        )
    assert evaluator.calls == []


def test_active_epoch_drift_stops_safe_without_losing_pending_or_calling_model(
    tmp_path: Path,
) -> None:
    operator_root, operation_id, qroot, config = _setup_structured(tmp_path, 21)
    exact = load_candidate_batch_by_operation(operator_root, operation_id)
    cohort = reconcile_candidate_batch(exact, qroot)
    assert cohort is not None
    state = empty_work_state()
    state["active_cohort_id"] = operation_id
    state["cohorts"] = [cohort]
    write_work_state(qroot, state)

    write_active(
        operator_root,
        epoch_id="epoch-20260904-recovery",
        operational_contract_ref=CONTRACT_REF,
    )
    evaluator = CountingHoldEvaluator()
    stopped = drain_semantic_backlog(
        operator_root=operator_root,
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=evaluator,
    )

    assert stopped.state == "STOPPED_SAFE"
    assert stopped.reason_code == "ACTIVE_EPOCH_DRIFT"
    assert stopped.semantic_pending == 21
    assert evaluator.calls == []
    saved = read_work_state(qroot)
    assert saved["active_cohort_id"] == operation_id
    assert saved["cohorts"][0]["lifecycle_state"] == "STOPPED_SAFE"

    repeated = drain_semantic_backlog(
        operator_root=operator_root,
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=evaluator,
    )
    assert repeated.state == "STOPPED_SAFE"
    assert repeated.reason_code == "EXPLICIT_RECONCILIATION_REQUIRED"
    assert evaluator.calls == []
