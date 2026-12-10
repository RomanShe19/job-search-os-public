from __future__ import annotations

import json
from pathlib import Path

import pytest

from hh_retrieval.qualification_codex import ADAPTER_REF as LOCKED_ADAPTER_REF
from hh_retrieval.qualification_codex import CONTRACT_DIGEST as LOCKED_CONTRACT_DIGEST
from hh_retrieval.qualification_codex import MODEL as LOCKED_MODEL_REF
from hh_retrieval.qualification_cohort import load_candidate_batch_by_operation
from hh_retrieval.qualification_models import SemanticDecision, SemanticDecisionKind
from hh_retrieval.qualification_reconcile import reconcile_candidate_batch
from hh_retrieval.qualification_semantic import SemanticAdapterResult
from hh_retrieval.qualification_service import qualify
from hh_retrieval.qualification_state import validate_qualification_root
from hh_retrieval.qualification_work_state import (
    MAX_WORK_STATE_BYTES,
    ProcessBusyError,
    ProcessLock,
    QualificationWorkStateError,
    empty_work_state,
    read_work_state,
    write_work_state,
)

from tests.qualification_helpers import (
    NOW,
    establish_operator_batch,
    normalized_candidate,
    write_config,
    write_pipeline_jsonl,
    write_profile,
)

HISTORICAL_ADAPTER_REF = "codex-cli-0.150.1-mvpb-pencil-v3"
HISTORICAL_CONTRACT_DIGEST = (
    "sha256:dd956e357ed0f02a8df5772745467a556a396c4aeabdbca0a16319423517258a"
)


class _HoldEvaluator:
    def evaluate(self, *, candidates, policy, profile):
        del policy, profile
        return SemanticAdapterResult(
            adapter_ref="synthetic-work-state",
            model_ref="synthetic-model",
            decisions=tuple(
                SemanticDecision(
                    vacancy_id=candidate.vacancy_id,
                    decision=SemanticDecisionKind.HOLD_VERIFY,
                    reason_code="CARD_AMBIGUOUS",
                    reason="Synthetic bounded semantic decision.",
                    evidence_fields=("title",),
                )
                for candidate in candidates
            ),
        )


class _VersionedLegacyEvaluator:
    def __init__(
        self,
        *,
        adapter_ref: str,
        contract_digest: str,
        decision: SemanticDecisionKind = SemanticDecisionKind.HOLD_VERIFY,
    ) -> None:
        self.adapter_ref = adapter_ref
        self.contract_digest = contract_digest
        self.decision = decision

    def evaluate(self, *, candidates, policy, profile):
        del policy, profile
        if self.decision is SemanticDecisionKind.ACTIONABLE:
            reason_code = "CARD_SCOPE_MATCH"
        elif self.decision is SemanticDecisionKind.SKIP_SCOPE:
            reason_code = "CARD_SCOPE_MISMATCH"
        else:
            reason_code = "CARD_AMBIGUOUS"
        return SemanticAdapterResult(
            adapter_ref=self.adapter_ref,
            model_ref=LOCKED_MODEL_REF,
            decisions=tuple(
                SemanticDecision(
                    vacancy_id=candidate.vacancy_id,
                    decision=self.decision,
                    reason_code=reason_code,
                    reason="Synthetic versioned legacy semantic decision.",
                    evidence_fields=("title",),
                )
                for candidate in candidates
            ),
            runtime_metadata={
                "runtime_version": "codex-cli 0.150.1",
                "model": LOCKED_MODEL_REF,
                "model_identity": "REQUESTED",
                "reasoning": "low",
                "contract_digest": self.contract_digest,
                "input_bytes": 1000,
                "elapsed_ms": 1000,
                "tools_used": 0,
                "input_tokens": 200,
                "output_tokens": 100,
                "cached_input_tokens": 0,
                "cost_usd": "UNKNOWN",
            },
        )


def _cohort_payload(*, count: int = 1) -> dict[str, object]:
    return {
        "cohort_id": "op-hh-inc-20260902T120000-test",
        "source_operation_id": "op-hh-inc-20260902T120000-test",
        "source_retrieval_run_id": "hh-inc-20260902T120000-test",
        "source_epoch_id": "epoch-20260902-test",
        "source_candidate_batch_ref": (
            "operations/op-hh-inc-20260902T120000-test/candidate_batch.jsonl"
        ),
        "source_candidate_batch_digest": "sha256:" + "a" * 64,
        "operational_contract_ref": "sha256:" + "b" * 64,
        "lifecycle_state": "ACTIVE",
        "candidate_versions": [
            {
                "vacancy_id": str(index + 1),
                "fingerprint": "sha256:" + f"{index + 1:064x}"[-64:],
                "disposition": "NEW",
                "coverage_state": "PENDING",
                "qualification_id": None,
            }
            for index in range(count)
        ],
        "qualification_refs": [],
        "profile_digest": None,
        "fact_pack_digest": None,
        "fact_pack_provenance_digest": None,
        "policy_digest": None,
        "adapter_ref": None,
        "model_ref": None,
        "legacy_import": False,
    }


def _legacy_setup(tmp_path: Path, *, count: int = 21):
    candidates = tuple(normalized_candidate(str(100000 + index)) for index in range(count))
    operator_root, operation_id, _digest = establish_operator_batch(
        tmp_path / "operator", candidates
    )
    qroot = validate_qualification_root(tmp_path / "qualification")
    pipeline = write_pipeline_jsonl(tmp_path / "pipeline.jsonl", (), now=NOW)
    profile = write_profile(tmp_path / "profile.md")
    config = write_config(
        qroot / "config.json",
        pipeline_snapshot=pipeline,
        profile_context=profile,
        jit_limit=20,
    )
    return operator_root, operation_id, qroot, config


def test_work_state_roundtrip_contains_only_bounded_identity_and_provenance(tmp_path: Path) -> None:
    root = validate_qualification_root(tmp_path / "qualification")
    cohort = _cohort_payload(count=41)
    state = empty_work_state()
    state["active_cohort_id"] = cohort["cohort_id"]
    state["cohorts"] = [cohort]

    write_work_state(root, state)
    read_back = read_work_state(root)

    assert read_back == state
    serialized = json.dumps(read_back).casefold()
    for forbidden in ("card_excerpt", "full_jd", "semantic_decision", "profile_text", "pipeline_notes"):
        assert forbidden not in serialized


def test_work_state_rejects_corruption_oversize_symlink_and_extra_fields(tmp_path: Path) -> None:
    root = validate_qualification_root(tmp_path / "qualification")
    path = root / "work_state.json"
    path.write_text("not-json", encoding="utf-8")
    with pytest.raises(QualificationWorkStateError):
        read_work_state(root)

    path.write_bytes(b"x" * (MAX_WORK_STATE_BYTES + 1))
    with pytest.raises(QualificationWorkStateError, match="oversized"):
        read_work_state(root)

    path.unlink()
    target = tmp_path / "outside.json"
    target.write_text("{}", encoding="utf-8")
    try:
        path.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation unavailable")
    with pytest.raises(QualificationWorkStateError, match="unsafe"):
        read_work_state(root)


def test_work_state_rejects_unbounded_blocker_and_private_payload_fields(tmp_path: Path) -> None:
    root = validate_qualification_root(tmp_path / "qualification")
    cohort = _cohort_payload()
    cohort["card_text"] = "must never enter state"
    state = empty_work_state()
    state["cohorts"] = [cohort]
    with pytest.raises(QualificationWorkStateError, match="cohort fields"):
        write_work_state(root, state)

    state = empty_work_state()
    state["network_blocker"] = {
        "reason_code": "SESSION_CHALLENGED",
        "source_qualification_id": "qual-20260904T120000-test",
        "recorded_at": "2026-09-04T12:00:00+00:00",
        "raw_html": "private",
    }
    with pytest.raises(QualificationWorkStateError, match="blocker fields"):
        write_work_state(root, state)


def test_process_lock_is_process_wide_and_nonblocking(tmp_path: Path) -> None:
    root = validate_qualification_root(tmp_path / "qualification")

    with ProcessLock(root):
        with pytest.raises(ProcessBusyError):
            with ProcessLock(root):
                pass


def test_exact_source_loader_preserves_candidate_version_fingerprint(tmp_path: Path) -> None:
    operator_root, operation_id, digest = establish_operator_batch(
        tmp_path / "operator",
        (normalized_candidate("101"), normalized_candidate("102")),
    )

    exact = load_candidate_batch_by_operation(operator_root, operation_id)

    assert exact.source.operation_id == operation_id
    assert exact.source.candidate_batch_digest == digest
    assert exact.epoch_id == "epoch-20260902-test"
    assert [item.vacancy_id for item in exact.versions] == ["101", "102"]
    assert all(item.fingerprint.startswith("sha256:") for item in exact.versions)


def test_legacy_reconciliation_counts_semantic_only_not_deferred(tmp_path: Path) -> None:
    candidates = tuple(normalized_candidate(str(100000 + index)) for index in range(844))
    operator_root, operation_id, _digest = establish_operator_batch(
        tmp_path / "operator", candidates
    )
    qroot = validate_qualification_root(tmp_path / "qualification")
    pipeline = write_pipeline_jsonl(tmp_path / "pipeline.jsonl", (), now=NOW)
    profile = write_profile(tmp_path / "profile.md")
    config = write_config(
        qroot / "config.json",
        pipeline_snapshot=pipeline,
        profile_context=profile,
        jit_limit=20,
    )

    result = qualify(
        operator_root=operator_root,
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=_HoldEvaluator(),
    )
    exact = load_candidate_batch_by_operation(operator_root, operation_id)
    cohort = reconcile_candidate_batch(exact, qroot)

    assert result.counts["semantic_evaluated"] == 20
    assert result.counts["deferred_jit_limit"] == 824
    assert cohort is not None
    versions = cohort["candidate_versions"]
    assert isinstance(versions, list)
    assert sum(item["coverage_state"] == "SEMANTIC_COMPLETED" for item in versions) == 20
    assert sum(item["coverage_state"] == "PENDING" for item in versions) == 824
    assert cohort["legacy_import"] is True
    assert cohort["qualification_refs"] == [result.qualification_id]


def test_multiple_legacy_artifacts_select_locked_v5_and_preserve_historical_evidence(
    tmp_path: Path,
) -> None:
    operator_root, operation_id, qroot, config = _legacy_setup(tmp_path, count=844)
    historical = qualify(
        operator_root=operator_root,
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=_VersionedLegacyEvaluator(
            adapter_ref=HISTORICAL_ADAPTER_REF,
            contract_digest=HISTORICAL_CONTRACT_DIGEST,
            decision=SemanticDecisionKind.ACTIONABLE,
        ),
    )
    accepted = qualify(
        operator_root=operator_root,
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=_VersionedLegacyEvaluator(
            adapter_ref=LOCKED_ADAPTER_REF,
            contract_digest=LOCKED_CONTRACT_DIGEST,
            decision=SemanticDecisionKind.HOLD_VERIFY,
        ),
    )

    assert historical.qualification_id is not None
    assert accepted.qualification_id is not None
    exact = load_candidate_batch_by_operation(operator_root, operation_id)
    cohort = reconcile_candidate_batch(exact, qroot)

    assert cohort is not None
    assert cohort["legacy_import"] is True
    assert cohort["qualification_refs"] == [accepted.qualification_id]
    assert historical.qualification_id not in cohort["qualification_refs"]
    assert cohort["adapter_ref"] == LOCKED_ADAPTER_REF
    assert cohort["model_ref"] == LOCKED_MODEL_REF
    versions = cohort["candidate_versions"]
    assert len(versions) == 844
    assert sum(item["coverage_state"] == "SEMANTIC_COMPLETED" for item in versions) == 20
    assert sum(item["coverage_state"] == "PENDING" for item in versions) == 824
    assert {
        item["qualification_id"]
        for item in versions
        if item["coverage_state"] == "SEMANTIC_COMPLETED"
    } == {accepted.qualification_id}
    assert (qroot / "runs" / historical.qualification_id / "qualification.json").is_file()


def test_multiple_legacy_artifacts_without_locked_v5_fail_closed(tmp_path: Path) -> None:
    operator_root, operation_id, qroot, config = _legacy_setup(tmp_path)
    for adapter_ref, contract_digest in (
        (HISTORICAL_ADAPTER_REF, HISTORICAL_CONTRACT_DIGEST),
        ("codex-cli-0.149.0-mvpb-v2", "sha256:" + "1" * 64),
    ):
        qualify(
            operator_root=operator_root,
            qualification_root=qroot,
            config_path=config,
            now=NOW,
            semantic_evaluator=_VersionedLegacyEvaluator(
                adapter_ref=adapter_ref,
                contract_digest=contract_digest,
            ),
        )

    exact = load_candidate_batch_by_operation(operator_root, operation_id)
    with pytest.raises(
        QualificationWorkStateError,
        match="exactly one locked production v5 artifact",
    ):
        reconcile_candidate_batch(exact, qroot)


def test_multiple_locked_v5_legacy_artifacts_fail_closed_as_ambiguous(tmp_path: Path) -> None:
    operator_root, operation_id, qroot, config = _legacy_setup(tmp_path)
    for _ in range(2):
        qualify(
            operator_root=operator_root,
            qualification_root=qroot,
            config_path=config,
            now=NOW,
            semantic_evaluator=_VersionedLegacyEvaluator(
                adapter_ref=LOCKED_ADAPTER_REF,
                contract_digest=LOCKED_CONTRACT_DIGEST,
            ),
        )

    exact = load_candidate_batch_by_operation(operator_root, operation_id)
    with pytest.raises(
        QualificationWorkStateError,
        match="exactly one locked production v5 artifact",
    ):
        reconcile_candidate_batch(exact, qroot)
