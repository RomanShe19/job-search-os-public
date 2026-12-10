from __future__ import annotations

import json
from pathlib import Path

import pytest

from hh_retrieval.phase10 import ExactFetchOutcome, ExactSourceKind, ExactVacancyStatus, FullJDEvidence
from hh_retrieval.qualification_codex import ADAPTER_REF as QUALIFICATION_ADAPTER_REF
from hh_retrieval.qualification_codex import CONTRACT_DIGEST as QUALIFICATION_CONTRACT_DIGEST
from hh_retrieval.qualification_codex import MODEL as QUALIFICATION_MODEL
from hh_retrieval.qualification_models import SemanticDecision, SemanticDecisionKind
from hh_retrieval.qualification_semantic import SemanticAdapterResult
from hh_retrieval.qualification_service import qualify
from hh_retrieval.verification_obligations import (
    VerificationObligationError,
    derive_verification_obligations,
)
from hh_retrieval.verification_service import verify
from hh_retrieval.verification_state import validate_verification_root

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


class _AcceptedEvaluator:
    def __init__(self, decision: SemanticDecisionKind) -> None:
        self.decision = decision
        self.calls = 0

    def evaluate(self, *, candidates, policy, profile):
        del policy, profile
        self.calls += 1
        return SemanticAdapterResult(
            adapter_ref=QUALIFICATION_ADAPTER_REF,
            model_ref=QUALIFICATION_MODEL,
            decisions=tuple(
                SemanticDecision(
                    vacancy_id=candidate.vacancy_id,
                    decision=self.decision,
                    reason_code=(
                        "CARD_SCOPE_MISMATCH"
                        if self.decision is SemanticDecisionKind.SKIP_SCOPE
                        else "CARD_SCOPE_MATCH"
                    ),
                    reason="Synthetic verification-obligation decision.",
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


class _VersionedEvaluator:
    def __init__(self, *, adapter_ref: str, contract_digest: str) -> None:
        self.adapter_ref = adapter_ref
        self.contract_digest = contract_digest

    def evaluate(self, *, candidates, policy, profile):
        del policy, profile
        return SemanticAdapterResult(
            adapter_ref=self.adapter_ref,
            model_ref=QUALIFICATION_MODEL,
            decisions=tuple(
                SemanticDecision(
                    vacancy_id=candidate.vacancy_id,
                    decision=SemanticDecisionKind.ACTIONABLE,
                    reason_code="CARD_SCOPE_MATCH",
                    reason="Synthetic versioned legacy verification-obligation decision.",
                    evidence_fields=("title",),
                )
                for candidate in candidates
            ),
            runtime_metadata={
                "runtime_version": "codex-cli 0.150.1",
                "model": QUALIFICATION_MODEL,
                "model_identity": "REQUESTED",
                "reasoning": "low",
                "contract_digest": self.contract_digest,
                "input_bytes": 1000,
                "elapsed_ms": 1000,
                "tools_used": 0,
                "cost_usd": "UNKNOWN",
                "input_tokens": 200,
                "output_tokens": 100,
                "cached_input_tokens": 0,
            },
        )


class _Fetcher:
    def __init__(self, vacancy_id: str) -> None:
        self.vacancy_id = vacancy_id
        self.calls: list[str] = []

    def fetch(self, request):
        self.calls.append(request.vacancy_id)
        assert request.vacancy_id == self.vacancy_id
        return ExactFetchOutcome(
            FullJDEvidence(
                vacancy_id=self.vacancy_id,
                exact_url=f"https://hh.ru/vacancy/{self.vacancy_id}",
                title=f"IT Project Manager {self.vacancy_id}",
                company_name="Example",
                description="Synthetic archived evidence.",
                retrieved_at=NOW,
                vacancy_status=ExactVacancyStatus.CLOSED,
                source_kind=ExactSourceKind.AUTOMATED_HH_HTML,
                area="Москва",
                work_format="REMOTE",
            ),
            None,
            1,
        )


def _setup(tmp_path: Path, *, vacancy_id: str, decision: SemanticDecisionKind):
    operator_root, operation_id, _digest = establish_operator_batch(
        tmp_path / "operator", (normalized_candidate(vacancy_id),)
    )
    qroot = tmp_path / "qualification"
    qroot.mkdir()
    pipeline = write_pipeline_jsonl(tmp_path / "pipeline.jsonl", (), now=NOW)
    profile = write_profile(tmp_path / "profile.md")
    config = write_config(
        qroot / "config.json",
        pipeline_snapshot=pipeline,
        profile_context=profile,
    )
    evaluator = _AcceptedEvaluator(decision)
    result = qualify(
        operator_root=operator_root,
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=evaluator,
    )
    assert result.qualification_id is not None
    vroot = validate_verification_root(tmp_path / "verification")
    return operator_root, operation_id, qroot, config, vroot, evaluator, result.qualification_id


def test_obligation_is_derived_then_resolved_without_semantic_recall(tmp_path: Path) -> None:
    operator_root, operation_id, qroot, config, vroot, evaluator, qualification_id = _setup(
        tmp_path,
        vacancy_id="501",
        decision=SemanticDecisionKind.ACTIONABLE,
    )

    before = derive_verification_obligations(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=vroot,
        operation_ids=(operation_id,),
    )
    assert before.verification_pending == 1
    assert before.pending[0].qualification_id == qualification_id
    assert before.pending[0].target_ids == ("501",)
    assert before.resolved_count == 0
    assert evaluator.calls == 1

    fetcher = _Fetcher("501")
    verify(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=vroot,
        qualification_config=config,
        qualification_id=qualification_id,
        now=NOW,
        fetcher=fetcher,
        sleeper=lambda _: None,
    )

    after = derive_verification_obligations(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=vroot,
        operation_ids=(operation_id,),
    )
    assert after.verification_pending == 0
    assert after.resolved_count == 1
    assert after.no_target_count == 0
    assert fetcher.calls == ["501"]
    assert evaluator.calls == 1


def test_no_target_qualification_is_terminal_without_verification_artifact(tmp_path: Path) -> None:
    operator_root, operation_id, qroot, _config, vroot, evaluator, _qualification_id = _setup(
        tmp_path,
        vacancy_id="601",
        decision=SemanticDecisionKind.SKIP_SCOPE,
    )

    inventory = derive_verification_obligations(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=vroot,
        operation_ids=(operation_id,),
    )

    assert inventory.verification_pending == 0
    assert inventory.resolved_count == 0
    assert inventory.no_target_count == 1
    assert evaluator.calls == 1
    assert not (vroot / "runs").exists()


def test_incomplete_verification_attempt_does_not_resolve_obligation(tmp_path: Path) -> None:
    operator_root, operation_id, qroot, _config, vroot, _evaluator, qualification_id = _setup(
        tmp_path,
        vacancy_id="701",
        decision=SemanticDecisionKind.HOLD_VERIFY,
    )
    crashed = vroot / "runs" / "verify-20260902T120000-crashed"
    crashed.mkdir(parents=True)
    (crashed / "results.jsonl").write_text("", encoding="utf-8")

    inventory = derive_verification_obligations(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=vroot,
        operation_ids=(operation_id,),
    )

    assert inventory.verification_pending == 1
    assert inventory.pending[0].qualification_id == qualification_id


def test_resolution_source_tamper_fails_closed(tmp_path: Path) -> None:
    operator_root, operation_id, qroot, config, vroot, _evaluator, qualification_id = _setup(
        tmp_path,
        vacancy_id="801",
        decision=SemanticDecisionKind.ACTIONABLE,
    )
    result = verify(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=vroot,
        qualification_config=config,
        qualification_id=qualification_id,
        now=NOW,
        fetcher=_Fetcher("801"),
        sleeper=lambda _: None,
    )
    assert result.verification_id is not None
    manifest_path = vroot / "runs" / result.verification_id / "verification.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["source_operation_id"] = "op-wrong-source"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(VerificationObligationError, match="source_operation_id"):
        derive_verification_obligations(
            operator_root=operator_root,
            qualification_root=qroot,
            verification_root=vroot,
            operation_ids=(operation_id,),
        )


def test_multiple_legacy_artifacts_keep_only_locked_v5_verification_obligation(
    tmp_path: Path,
) -> None:
    operator_root, operation_id, qroot, config, vroot, _evaluator, accepted_id = _setup(
        tmp_path,
        vacancy_id="901",
        decision=SemanticDecisionKind.ACTIONABLE,
    )
    historical = qualify(
        operator_root=operator_root,
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=_VersionedEvaluator(
            adapter_ref=HISTORICAL_ADAPTER_REF,
            contract_digest=HISTORICAL_CONTRACT_DIGEST,
        ),
    )
    assert historical.qualification_id is not None

    inventory = derive_verification_obligations(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=vroot,
        operation_ids=(operation_id,),
    )

    assert inventory.verification_pending == 1
    assert inventory.pending[0].qualification_id == accepted_id
    assert inventory.pending[0].target_ids == ("901",)
    assert historical.qualification_id != accepted_id


def test_multiple_locked_v5_legacy_obligations_fail_closed_as_ambiguous(tmp_path: Path) -> None:
    operator_root, operation_id, qroot, config, vroot, _evaluator, _accepted_id = _setup(
        tmp_path,
        vacancy_id="902",
        decision=SemanticDecisionKind.ACTIONABLE,
    )
    duplicate = qualify(
        operator_root=operator_root,
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=_AcceptedEvaluator(SemanticDecisionKind.ACTIONABLE),
    )
    assert duplicate.qualification_id is not None

    with pytest.raises(
        VerificationObligationError,
        match="exactly one locked production v5 artifact",
    ):
        derive_verification_obligations(
            operator_root=operator_root,
            qualification_root=qroot,
            verification_root=vroot,
            operation_ids=(operation_id,),
        )
