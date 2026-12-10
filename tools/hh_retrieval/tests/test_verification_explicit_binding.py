from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from hh_retrieval.operator_models import CandidateBatchItem, OperationMode
from hh_retrieval.operator_state import (
    CANDIDATE_BATCH_SCHEMA_VERSION,
    create_operation,
    write_candidate_batch,
    write_operation,
)
from hh_retrieval.phase10 import ExactFetchOutcome, ExactSourceKind, ExactVacancyStatus, FullJDEvidence
from hh_retrieval.qualification_chunk_service import qualify_candidate_chunk
from hh_retrieval.qualification_codex import ADAPTER_REF as QUALIFICATION_ADAPTER_REF
from hh_retrieval.qualification_codex import CONTRACT_DIGEST as QUALIFICATION_CONTRACT_DIGEST
from hh_retrieval.qualification_codex import MODEL as QUALIFICATION_MODEL
from hh_retrieval.qualification_cohort import load_candidate_batch_by_operation
from hh_retrieval.qualification_models import SemanticDecision, SemanticDecisionKind
from hh_retrieval.qualification_semantic import SemanticAdapterResult
from hh_retrieval.qualification_service import qualify
from hh_retrieval.verification_models import VerificationReasonCode, VerificationState
from hh_retrieval.verification_service import VerificationServiceError, verify

from tests.qualification_helpers import (
    CONTRACT_REF,
    NOW,
    establish_operator_batch,
    normalized_candidate,
    write_config,
    write_pipeline_jsonl,
    write_profile,
)


class _AcceptedEvaluator:
    def __init__(self, decisions: dict[str, SemanticDecisionKind]) -> None:
        self.decisions = decisions

    def evaluate(self, *, candidates, policy, profile):
        del policy, profile
        return SemanticAdapterResult(
            adapter_ref=QUALIFICATION_ADAPTER_REF,
            model_ref=QUALIFICATION_MODEL,
            decisions=tuple(
                SemanticDecision(
                    vacancy_id=candidate.vacancy_id,
                    decision=self.decisions[candidate.vacancy_id],
                    reason_code=(
                        "CARD_SCOPE_MISMATCH"
                        if self.decisions[candidate.vacancy_id] is SemanticDecisionKind.SKIP_SCOPE
                        else "CARD_SCOPE_MATCH"
                    ),
                    reason="Synthetic accepted explicit-binding decision.",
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


class _Fetcher:
    def __init__(self, outcomes: dict[str, ExactFetchOutcome]) -> None:
        self.outcomes = outcomes
        self.calls: list[str] = []

    def fetch(self, request):
        self.calls.append(request.vacancy_id)
        return self.outcomes[request.vacancy_id]


def _closed_evidence(vacancy_id: str) -> FullJDEvidence:
    return FullJDEvidence(
        vacancy_id=vacancy_id,
        exact_url=f"https://hh.ru/vacancy/{vacancy_id}",
        title=f"IT Project Manager {vacancy_id}",
        company_name="Example",
        description="Closed synthetic vacancy.",
        retrieved_at=NOW,
        vacancy_status=ExactVacancyStatus.CLOSED,
        source_kind=ExactSourceKind.AUTOMATED_HH_HTML,
        area="Москва",
        work_format="REMOTE",
    )


def _legacy_setup(tmp_path: Path, vacancy_id: str):
    operator_root, operation_id, digest = establish_operator_batch(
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
    result = qualify(
        operator_root=operator_root,
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=_AcceptedEvaluator({vacancy_id: SemanticDecisionKind.ACTIONABLE}),
    )
    assert result.qualification_id is not None
    return operator_root, operation_id, digest, qroot, config, result.qualification_id


def _append_completed_routine(root: Path, vacancy_id: str) -> str:
    run_id = "hh-inc-20260902T130000-explicit-binding"
    operation_id = f"op-{run_id}"
    create_operation(root, operation_id)
    item = CandidateBatchItem(
        operator_batch_schema_version=CANDIDATE_BATCH_SCHEMA_VERSION,
        operation_id=operation_id,
        retrieval_run_id=run_id,
        operational_contract_ref=CONTRACT_REF,
        disposition="NEW",
        current_fingerprint="sha256:" + "f" * 64,
        previous_fingerprint=None,
        candidate=normalized_candidate(
            vacancy_id,
            published_at="2026-09-02T13:00:00+00:00",
            retrieved_at="2026-09-02T13:00:00+00:00",
        ),
    )
    batch_ref, digest = write_candidate_batch(root, operation_id, (item,))
    write_operation(
        root,
        operation_id,
        {
            "mode": OperationMode.ROUTINE.value,
            "epoch_id": "epoch-20260902-test",
            "retrieval_run_id": run_id,
            "operational_contract_ref": CONTRACT_REF,
            "state": "COMPLETE",
            "started_at": "2026-09-02T12:59:00+00:00",
            "completed_at": "2026-09-02T13:01:00+00:00",
            "counts": {"new": 1, "changed": 0, "unchanged": 0, "ready": 1},
            "candidate_batch_ref": batch_ref,
            "output_digest": digest,
            "phase18_output_digest": "sha256:" + "d" * 64,
        },
    )
    return operation_id


def _digest(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()


def _write_fact_pack(path: Path, *, source_version: str) -> Path:
    value = "IT project delivery, integrations, UAT and go-live."
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "pack_id": "career-master-v1",
                "facts": [
                    {
                        "fact_id": "experience.it_delivery",
                        "value": value,
                        "value_digest": _digest(value),
                        "source_id": "master_resume",
                        "source_document_digest": "sha256:" + "a" * 64,
                        "source_document_version": source_version,
                        "source_locator": "experience/it-delivery",
                        "verification_state": "VERIFIED",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return path


def _write_fact_pack_config(path: Path, *, pipeline: Path, fact_pack: Path) -> Path:
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "pipeline_snapshot": str(pipeline),
                "profile_fact_pack": str(fact_pack),
                "semantic_adapter": ["python", "unused-test-adapter.py"],
                "jit_limit": 20,
                "pipeline_snapshot_max_age_hours": 24,
                "semantic_timeout_seconds": 30,
            }
        ),
        encoding="utf-8",
    )
    return path


def test_explicit_qualification_uses_older_exact_source_after_newer_routine_exists(
    tmp_path: Path,
) -> None:
    operator_root, _operation_id, first_digest, qroot, config, qualification_id = _legacy_setup(
        tmp_path, "101"
    )
    _append_completed_routine(operator_root, "202")
    fetcher = _Fetcher({"101": ExactFetchOutcome(_closed_evidence("101"), None, 1)})

    result = verify(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=tmp_path / "verification",
        qualification_config=config,
        qualification_id=qualification_id,
        now=NOW,
        fetcher=fetcher,
        sleeper=lambda _: None,
    )

    assert result.source_qualification_id == qualification_id
    assert result.source_candidate_batch_digest == first_digest
    assert result.counts["skip_closed"] == 1
    assert fetcher.calls == ["101"]


def test_explicit_qualification_rejects_source_binding_tamper_before_network(tmp_path: Path) -> None:
    operator_root, _operation_id, _digest, qroot, config, qualification_id = _legacy_setup(
        tmp_path, "201"
    )
    manifest_path = qroot / "runs" / qualification_id / "qualification.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["source_candidate_batch_digest"] = "sha256:" + "0" * 64
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    fetcher = _Fetcher({})

    with pytest.raises(VerificationServiceError) as raised:
        verify(
            operator_root=operator_root,
            qualification_root=qroot,
            verification_root=tmp_path / "verification",
            qualification_config=config,
            qualification_id=qualification_id,
            now=NOW,
            fetcher=fetcher,
        )

    assert raised.value.reason_code is VerificationReasonCode.QUALIFICATION_ARTIFACT_INVALID
    assert fetcher.calls == []


def test_explicit_process_chunk_skip_scope_is_zero_target_and_zero_network(tmp_path: Path) -> None:
    operator_root, operation_id, _digest = establish_operator_batch(
        tmp_path / "operator", (normalized_candidate("301"), normalized_candidate("302"))
    )
    exact = load_candidate_batch_by_operation(operator_root, operation_id)
    qroot = tmp_path / "qualification"
    qroot.mkdir()
    pipeline = write_pipeline_jsonl(tmp_path / "pipeline.jsonl", (), now=NOW)
    profile = write_profile(tmp_path / "profile.md")
    config = write_config(
        qroot / "config.json",
        pipeline_snapshot=pipeline,
        profile_context=profile,
    )
    qualification = qualify_candidate_chunk(
        source=exact.source,
        candidate_ids=("301",),
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=_AcceptedEvaluator({"301": SemanticDecisionKind.SKIP_SCOPE}),
    )
    assert qualification.qualification_id is not None
    fetcher = _Fetcher({})

    result = verify(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=tmp_path / "verification",
        qualification_config=config,
        qualification_id=qualification.qualification_id,
        now=NOW,
        fetcher=fetcher,
    )

    assert result.state is VerificationState.NO_TARGETS
    assert result.source_qualification_id == qualification.qualification_id
    assert result.counts == {"targets": 0}
    assert fetcher.calls == []


def test_explicit_process_chunk_fact_pack_provenance_drift_fails_before_network(
    tmp_path: Path,
) -> None:
    operator_root, operation_id, _digest = establish_operator_batch(
        tmp_path / "operator", (normalized_candidate("401"),)
    )
    exact = load_candidate_batch_by_operation(operator_root, operation_id)
    qroot = tmp_path / "qualification"
    qroot.mkdir()
    pipeline = write_pipeline_jsonl(tmp_path / "pipeline.jsonl", (), now=NOW)
    first_pack = _write_fact_pack(tmp_path / "facts-v1.json", source_version="master-v1")
    config = _write_fact_pack_config(
        qroot / "config.json", pipeline=pipeline, fact_pack=first_pack
    )
    qualification = qualify_candidate_chunk(
        source=exact.source,
        candidate_ids=("401",),
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=_AcceptedEvaluator({"401": SemanticDecisionKind.ACTIONABLE}),
    )
    assert qualification.qualification_id is not None

    second_pack = _write_fact_pack(tmp_path / "facts-v2.json", source_version="master-v2")
    _write_fact_pack_config(config, pipeline=pipeline, fact_pack=second_pack)
    fetcher = _Fetcher({})

    with pytest.raises(VerificationServiceError) as raised:
        verify(
            operator_root=operator_root,
            qualification_root=qroot,
            verification_root=tmp_path / "verification",
            qualification_config=config,
            qualification_id=qualification.qualification_id,
            now=NOW,
            fetcher=fetcher,
        )

    assert raised.value.reason_code is VerificationReasonCode.QUALIFICATION_INPUT_DRIFT
    assert fetcher.calls == []
