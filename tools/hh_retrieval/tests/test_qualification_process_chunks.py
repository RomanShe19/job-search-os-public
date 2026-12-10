from __future__ import annotations

import json
from pathlib import Path

import pytest

from hh_retrieval.qualification_chunk_service import (
    PROCESS_CHUNK_SCOPE,
    qualify_candidate_chunk,
)
from hh_retrieval.qualification_cohort import load_candidate_batch_by_operation
from hh_retrieval.qualification_inputs import newest_first
from hh_retrieval.qualification_models import SemanticDecision, SemanticDecisionKind
from hh_retrieval.qualification_reconcile import reconcile_candidate_batch
from hh_retrieval.qualification_semantic import SemanticAdapterResult
from hh_retrieval.qualification_state import (
    read_decisions_bytes,
    read_qualification_manifest,
    validate_qualification_root,
)
from hh_retrieval.qualification_work_state import QualificationWorkStateError

from tests.qualification_helpers import (
    NOW,
    establish_operator_batch,
    normalized_candidate,
    write_config,
    write_pipeline_jsonl,
    write_profile,
)


class CountingEvaluator:
    def __init__(self, decision: SemanticDecisionKind = SemanticDecisionKind.HOLD_VERIFY) -> None:
        self.decision = decision
        self.calls: list[tuple[str, ...]] = []

    def evaluate(self, *, candidates, policy, profile):
        assert policy.digest.startswith("sha256:")
        assert profile.digest.startswith("sha256:")
        ids = tuple(candidate.vacancy_id for candidate in candidates)
        self.calls.append(ids)
        return SemanticAdapterResult(
            adapter_ref="synthetic-process-chunk",
            model_ref="synthetic-model",
            decisions=tuple(
                SemanticDecision(
                    vacancy_id=candidate.vacancy_id,
                    decision=self.decision,
                    reason_code=(
                        "CARD_SCOPE_MISMATCH"
                        if self.decision is SemanticDecisionKind.SKIP_SCOPE
                        else "CARD_AMBIGUOUS"
                    ),
                    reason="Synthetic exact-source process chunk decision.",
                    evidence_fields=("title",),
                )
                for candidate in candidates
            ),
        )


def _setup(tmp_path: Path, count: int, *, pipeline_rows=()):
    candidates = tuple(normalized_candidate(str(100000 + index)) for index in range(count))
    operator_root, operation_id, _digest = establish_operator_batch(
        tmp_path / "operator", candidates
    )
    exact = load_candidate_batch_by_operation(operator_root, operation_id)
    qroot = validate_qualification_root(tmp_path / "qualification")
    pipeline = write_pipeline_jsonl(tmp_path / "pipeline.jsonl", pipeline_rows, now=NOW)
    profile = write_profile(tmp_path / "profile.md")
    config = write_config(
        qroot / "config.json",
        pipeline_snapshot=pipeline,
        profile_context=profile,
        jit_limit=20,
    )
    return exact, qroot, config


def _pending_ids(exact, cohort) -> tuple[str, ...]:
    pending = {
        item["vacancy_id"]
        for item in cohort["candidate_versions"]
        if item["coverage_state"] == "PENDING"
    }
    ordered = newest_first(
        candidate for candidate in exact.source.candidates if candidate.vacancy_id in pending
    )
    return tuple(candidate.vacancy_id for candidate in ordered)


@pytest.mark.parametrize(
    ("count", "expected_sizes"),
    ((21, [20, 1]), (40, [20, 20]), (41, [20, 20, 1])),
)
def test_process_chunks_drain_exact_cohort_without_repeating_completed_semantics(
    tmp_path: Path,
    count: int,
    expected_sizes: list[int],
) -> None:
    exact, qroot, config = _setup(tmp_path, count)
    evaluator = CountingEvaluator()
    cohort = reconcile_candidate_batch(exact, qroot)
    assert cohort is not None

    qualification_ids: list[str] = []
    while cohort["lifecycle_state"] != "SEMANTIC_COMPLETE":
        pending = _pending_ids(exact, cohort)
        result = qualify_candidate_chunk(
            source=exact.source,
            candidate_ids=pending[:20],
            qualification_root=qroot,
            config_path=config,
            now=NOW,
            semantic_evaluator=evaluator,
        )
        assert result.qualification_id is not None
        qualification_ids.append(result.qualification_id)
        cohort = reconcile_candidate_batch(exact, qroot)
        assert cohort is not None

    assert [len(call) for call in evaluator.calls] == expected_sizes
    assert all(len(call) <= 20 for call in evaluator.calls)
    flattened = [vacancy_id for call in evaluator.calls for vacancy_id in call]
    assert len(flattened) == len(set(flattened)) == count
    assert _pending_ids(exact, cohort) == ()
    assert cohort["legacy_import"] is False
    assert set(cohort["qualification_refs"]) == set(qualification_ids)

    first = read_qualification_manifest(qroot, qualification_ids[0])
    first_rows = [
        json.loads(line)
        for line in read_decisions_bytes(qroot, qualification_ids[0]).decode("utf-8").splitlines()
    ]
    assert first["artifact_scope"] == PROCESS_CHUNK_SCOPE
    assert len(first["selected_candidate_ids"]) == expected_sizes[0]
    assert len(first_rows) == expected_sizes[0]
    assert all(row["state"] != "DEFERRED_JIT_LIMIT" for row in first_rows)

    calls_before_recovery = list(evaluator.calls)
    recovered = reconcile_candidate_batch(exact, qroot)
    assert recovered is not None
    assert recovered["lifecycle_state"] == "SEMANTIC_COMPLETE"
    assert _pending_ids(exact, recovered) == ()
    assert evaluator.calls == calls_before_recovery


def test_process_chunk_exact_history_duplicate_spends_zero_semantic_budget_for_duplicate(
    tmp_path: Path,
) -> None:
    pipeline_rows = (
        {
            "company": "Example",
            "vacancy": "IT Project Manager",
            "exact_url": "https://hh.ru/vacancy/100000",
            "readiness": "История",
            "stage": "Отклик отправлен",
            "date_applied": "02.09.2026",
            "opportunity_id": "OPP-1000",
            "batch_id": "BATCH-001",
        },
    )
    exact, qroot, config = _setup(tmp_path, 2, pipeline_rows=pipeline_rows)
    evaluator = CountingEvaluator()

    qualify_candidate_chunk(
        source=exact.source,
        candidate_ids=("100001", "100000"),
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=evaluator,
    )
    cohort = reconcile_candidate_batch(exact, qroot)
    assert cohort is not None
    by_id = {item["vacancy_id"]: item for item in cohort["candidate_versions"]}

    assert evaluator.calls == [("100001",)]
    assert by_id["100001"]["coverage_state"] == "SEMANTIC_COMPLETED"
    assert by_id["100000"]["coverage_state"] == "HISTORY_DUPLICATE"
    assert cohort["lifecycle_state"] == "SEMANTIC_COMPLETE"


def test_process_chunk_reconciliation_rejects_scope_identity_tampering(tmp_path: Path) -> None:
    exact, qroot, config = _setup(tmp_path, 2)
    evaluator = CountingEvaluator()
    result = qualify_candidate_chunk(
        source=exact.source,
        candidate_ids=("100001",),
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=evaluator,
    )
    assert result.qualification_id is not None
    manifest_path = qroot / "runs" / result.qualification_id / "qualification.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["selected_candidate_ids"] = ["100000"]
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(QualificationWorkStateError, match="decisions do not match"):
        reconcile_candidate_batch(exact, qroot)


def test_process_chunk_reconciliation_rejects_conflicting_immutable_semantic_decisions(
    tmp_path: Path,
) -> None:
    exact, qroot, config = _setup(tmp_path, 1)
    qualify_candidate_chunk(
        source=exact.source,
        candidate_ids=("100000",),
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=CountingEvaluator(SemanticDecisionKind.HOLD_VERIFY),
    )
    qualify_candidate_chunk(
        source=exact.source,
        candidate_ids=("100000",),
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=CountingEvaluator(SemanticDecisionKind.SKIP_SCOPE),
    )

    with pytest.raises(QualificationWorkStateError, match="Conflicting immutable"):
        reconcile_candidate_batch(exact, qroot)
