from __future__ import annotations

import json
from pathlib import Path

import pytest

from hh_retrieval.qualification_models import (
    QualificationReasonCode,
    QualificationState,
    SemanticDecision,
    SemanticDecisionKind,
)
from hh_retrieval.qualification_semantic import SemanticAdapterResult
from hh_retrieval.qualification_service import QualificationServiceError, qualify
from hh_retrieval.qualification_state import (
    read_decisions_bytes,
    read_qualification_manifest,
    validate_qualification_root,
)

from tests.qualification_helpers import (
    NOW,
    establish_operator_batch,
    establish_zero_delta_operator,
    normalized_candidate,
    write_config,
    write_pipeline_jsonl,
    write_profile,
)


class FakeEvaluator:
    def __init__(self, decisions: dict[str, SemanticDecisionKind]) -> None:
        self.decisions = decisions
        self.calls = 0
        self.seen_ids: list[str] = []

    def evaluate(self, *, candidates, policy, profile):
        self.calls += 1
        self.seen_ids = [candidate.vacancy_id for candidate in candidates]
        assert policy.digest.startswith("sha256:")
        assert profile.digest.startswith("sha256:")
        return SemanticAdapterResult(
            adapter_ref="fake-adapter-v1",
            model_ref="fake-model-v1",
            decisions=tuple(
                SemanticDecision(
                    vacancy_id=candidate.vacancy_id,
                    decision=self.decisions[candidate.vacancy_id],
                    reason_code="CARD_LEVEL_TEST",
                    reason="Synthetic card-level test decision.",
                    evidence_fields=("title",),
                )
                for candidate in candidates
            ),
        )


def _config(
    tmp_path: Path,
    *,
    pipeline_rows: tuple[dict[str, object], ...] = (),
    jit_limit: int = 20,
) -> tuple[Path, Path]:
    qroot = tmp_path / "qualification"
    qroot.mkdir()
    pipeline = write_pipeline_jsonl(tmp_path / "pipeline.jsonl", pipeline_rows, now=NOW)
    profile = write_profile(tmp_path / "profile.md")
    config = write_config(
        qroot / "config.json",
        pipeline_snapshot=pipeline,
        profile_context=profile,
        jit_limit=jit_limit,
    )
    return qroot, config


def test_zero_delta_returns_no_candidates_without_requiring_config(tmp_path: Path) -> None:
    operator_root, operation_id = establish_zero_delta_operator(tmp_path / "operator")

    result = qualify(operator_root=operator_root, qualification_root=tmp_path / "qualification", now=NOW)

    assert result.state is QualificationState.NO_CANDIDATES
    assert result.source_operation_id == operation_id
    assert result.actionable_ids == ()
    assert result.reason_code is QualificationReasonCode.NO_CANDIDATE_BATCH
    assert not (tmp_path / "qualification").exists()


def test_exact_pipeline_duplicate_is_excluded_before_semantic_call(tmp_path: Path) -> None:
    operator_root, _operation_id, _digest = establish_operator_batch(
        tmp_path / "operator",
        (normalized_candidate("101"),),
    )
    qroot, config = _config(
        tmp_path,
        pipeline_rows=(
            {
                "company": "Example",
                "vacancy": "IT Project Manager",
                "exact_url": "https://hh.ru/vacancy/101",
                "readiness": "История",
                "stage": "Отклик отправлен",
                "date_applied": "02.09.2026",
                "opportunity_id": "OPP-1001",
                "batch_id": "BATCH_010",
            },
        ),
    )
    evaluator = FakeEvaluator({})

    result = qualify(
        operator_root=operator_root,
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=evaluator,
    )

    assert evaluator.calls == 0
    assert result.state is QualificationState.RESULTS_READY
    assert result.actionable_ids == ()
    assert result.counts["exact_history_duplicates"] == 1
    assert result.counts["semantic_evaluated"] == 0
    assert result.policy_digest is None
    assert result.profile_digest is None


def test_semantic_decisions_emit_only_actionable_ids_and_preserve_newest_order(tmp_path: Path) -> None:
    operator_root, operation_id, batch_digest = establish_operator_batch(
        tmp_path / "operator",
        (
            normalized_candidate("101", published_at="2026-09-02T09:00:00+00:00"),
            normalized_candidate("102", published_at="2026-09-02T11:00:00+00:00"),
            normalized_candidate("103", published_at="2026-09-02T10:00:00+00:00"),
        ),
    )
    qroot, config = _config(tmp_path)
    evaluator = FakeEvaluator(
        {
            "101": SemanticDecisionKind.HOLD_VERIFY,
            "102": SemanticDecisionKind.ACTIONABLE,
            "103": SemanticDecisionKind.SKIP_SCOPE,
        }
    )

    result = qualify(
        operator_root=operator_root,
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=evaluator,
    )

    assert evaluator.seen_ids == ["102", "103", "101"]
    assert result.source_operation_id == operation_id
    assert result.source_candidate_batch_digest == batch_digest
    assert result.actionable_ids == ("102",)
    assert result.counts == {
        "input": 3,
        "exact_history_duplicates": 0,
        "same_role_history": 0,
        "semantic_evaluated": 3,
        "actionable": 1,
        "skip_scope": 1,
        "hold_verify": 1,
        "deferred_jit_limit": 0,
    }
    root = validate_qualification_root(qroot)
    manifest = read_qualification_manifest(root, result.qualification_id or "")
    rows = [
        json.loads(line)
        for line in read_decisions_bytes(root, result.qualification_id or "")
        .decode("utf-8")
        .splitlines()
    ]
    assert manifest["actionable_ids"] == ["102"]
    assert manifest["pipeline_write_count"] == 0
    assert manifest["hh_network_request_count"] == 0
    assert manifest["exact_live_verification_count"] == 0
    assert [row["vacancy_id"] for row in rows] == ["102", "103", "101"]
    assert result.artifact_ref == f"runs/{result.qualification_id}/qualification.json"
    assert result.output_digest and result.output_digest.startswith("sha256:")


def test_jit_limit_defers_oldest_nonduplicates_without_rejecting_them(tmp_path: Path) -> None:
    operator_root, _operation_id, _digest = establish_operator_batch(
        tmp_path / "operator",
        tuple(
            normalized_candidate(
                str(100 + index),
                published_at=f"2026-09-02T{index:02d}:00:00+00:00",
            )
            for index in range(1, 5)
        ),
    )
    qroot, config = _config(tmp_path, jit_limit=2)
    evaluator = FakeEvaluator(
        {
            "104": SemanticDecisionKind.ACTIONABLE,
            "103": SemanticDecisionKind.ACTIONABLE,
        }
    )

    result = qualify(
        operator_root=operator_root,
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=evaluator,
    )

    assert evaluator.seen_ids == ["104", "103"]
    assert result.actionable_ids == ("104", "103")
    assert result.counts["deferred_jit_limit"] == 2
    rows = [
        json.loads(line)
        for line in read_decisions_bytes(
            validate_qualification_root(qroot), result.qualification_id or ""
        )
        .decode("utf-8")
        .splitlines()
    ]
    deferred = [row["vacancy_id"] for row in rows if row["state"] == "DEFERRED_JIT_LIMIT"]
    assert deferred == ["102", "101"]


def test_same_role_new_identity_reaches_semantic_with_history_context(tmp_path: Path) -> None:
    operator_root, _operation_id, _digest = establish_operator_batch(
        tmp_path / "operator",
        (normalized_candidate("202", company="Example", title="IT Project Manager"),),
    )
    qroot, config = _config(
        tmp_path,
        pipeline_rows=(
            {
                "company": "Example",
                "vacancy": "IT Project Manager",
                "exact_url": "https://hh.ru/vacancy/101",
                "readiness": "История",
                "stage": "Отказ",
                "date_applied": "01.09.2026",
                "opportunity_id": "OPP-1000",
                "batch_id": "BATCH_009",
            },
        ),
    )
    evaluator = FakeEvaluator({"202": SemanticDecisionKind.ACTIONABLE})

    result = qualify(
        operator_root=operator_root,
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=evaluator,
    )

    assert evaluator.calls == 1
    assert result.actionable_ids == ("202",)
    assert result.counts["same_role_history"] == 1


def test_missing_or_stale_pipeline_snapshot_fails_closed(tmp_path: Path) -> None:
    operator_root, _operation_id, _digest = establish_operator_batch(
        tmp_path / "operator", (normalized_candidate("101"),)
    )
    qroot = tmp_path / "qualification"
    qroot.mkdir()
    profile = write_profile(tmp_path / "profile.md")
    missing = tmp_path / "missing.jsonl"
    config = write_config(
        qroot / "config.json",
        pipeline_snapshot=missing,
        profile_context=profile,
    )

    with pytest.raises(QualificationServiceError) as missing_exc:
        qualify(
            operator_root=operator_root,
            qualification_root=qroot,
            config_path=config,
            now=NOW,
            semantic_evaluator=FakeEvaluator({"101": SemanticDecisionKind.ACTIONABLE}),
        )
    assert missing_exc.value.reason_code is QualificationReasonCode.PIPELINE_SNAPSHOT_INVALID

    stale = write_pipeline_jsonl(tmp_path / "stale.jsonl", (), now=NOW)
    config = write_config(
        qroot / "config.json",
        pipeline_snapshot=stale,
        profile_context=profile,
    )
    with pytest.raises(QualificationServiceError) as stale_exc:
        qualify(
            operator_root=operator_root,
            qualification_root=qroot,
            config_path=config,
            now=NOW.replace(day=4),
            semantic_evaluator=FakeEvaluator({"101": SemanticDecisionKind.ACTIONABLE}),
        )
    assert stale_exc.value.reason_code is QualificationReasonCode.PIPELINE_SNAPSHOT_INVALID


def test_missing_profile_context_fails_before_semantic_output(tmp_path: Path) -> None:
    operator_root, _operation_id, _digest = establish_operator_batch(
        tmp_path / "operator", (normalized_candidate("101"),)
    )
    qroot = tmp_path / "qualification"
    qroot.mkdir()
    pipeline = write_pipeline_jsonl(tmp_path / "pipeline.jsonl", (), now=NOW)
    config = write_config(
        qroot / "config.json",
        pipeline_snapshot=pipeline,
        profile_context=tmp_path / "missing-profile.md",
    )

    with pytest.raises(QualificationServiceError) as exc_info:
        qualify(
            operator_root=operator_root,
            qualification_root=qroot,
            config_path=config,
            now=NOW,
            semantic_evaluator=FakeEvaluator({"101": SemanticDecisionKind.ACTIONABLE}),
        )

    assert exc_info.value.reason_code is QualificationReasonCode.PROFILE_CONTEXT_INVALID
    assert not (qroot / "runs").exists()
