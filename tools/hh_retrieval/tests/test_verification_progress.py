from __future__ import annotations

from pathlib import Path

from hh_retrieval.contracts import FailureKind
from hh_retrieval.operator_models import CandidateBatchItem, OperationMode
from hh_retrieval.operator_state import (
    CANDIDATE_BATCH_SCHEMA_VERSION,
    create_operation,
    write_candidate_batch,
    write_operation,
)
from hh_retrieval.phase10 import ExactFetchOutcome, ExactSourceKind, ExactVacancyStatus, FullJDEvidence
from hh_retrieval.qualification_codex import ADAPTER_REF as QUALIFICATION_ADAPTER_REF
from hh_retrieval.qualification_codex import CONTRACT_DIGEST as QUALIFICATION_CONTRACT_DIGEST
from hh_retrieval.qualification_codex import MODEL as QUALIFICATION_MODEL
from hh_retrieval.qualification_models import SemanticDecision, SemanticDecisionKind
from hh_retrieval.qualification_semantic import SemanticAdapterResult
from hh_retrieval.qualification_service import qualify
from hh_retrieval.qualification_work_state import read_work_state
from hh_retrieval.verification_obligations import derive_verification_obligations
from hh_retrieval.verification_progress import drain_pending_verifications
from hh_retrieval.verification_state import validate_verification_root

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
    def __init__(self) -> None:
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
                    decision=SemanticDecisionKind.ACTIONABLE,
                    reason_code="CARD_SCOPE_MATCH",
                    reason="Synthetic accepted verification-progress decision.",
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


class _BlockFirstFetcher:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def fetch(self, request):
        self.calls.append(request.vacancy_id)
        return ExactFetchOutcome(None, FailureKind.SESSION_CHALLENGED, 1)


class _ClosedFetcher:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def fetch(self, request):
        self.calls.append(request.vacancy_id)
        return ExactFetchOutcome(
            FullJDEvidence(
                vacancy_id=request.vacancy_id,
                exact_url=request.exact_url,
                title=f"IT Project Manager {request.vacancy_id}",
                company_name="Example",
                description="Synthetic closed vacancy.",
                retrieved_at=NOW,
                vacancy_status=ExactVacancyStatus.CLOSED,
                source_kind=ExactSourceKind.AUTOMATED_HH_HTML,
                area="Москва",
                work_format="REMOTE",
            ),
            None,
            1,
        )


def _append_batch(root: Path, *, vacancy_id: str, hour: int) -> str:
    run_id = f"hh-inc-20260902T{hour:02d}0000-progress"
    operation_id = f"op-{run_id}"
    create_operation(root, operation_id)
    item = CandidateBatchItem(
        operator_batch_schema_version=CANDIDATE_BATCH_SCHEMA_VERSION,
        operation_id=operation_id,
        retrieval_run_id=run_id,
        operational_contract_ref=CONTRACT_REF,
        disposition="NEW",
        current_fingerprint="sha256:" + f"{int(vacancy_id):064x}"[-64:],
        previous_fingerprint=None,
        candidate=normalized_candidate(
            vacancy_id,
            published_at=f"2026-09-02T{hour:02d}:00:00+00:00",
            retrieved_at=f"2026-09-02T{hour:02d}:00:00+00:00",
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
            "started_at": f"2026-09-02T{hour:02d}:00:00+00:00",
            "completed_at": f"2026-09-02T{hour:02d}:01:00+00:00",
            "counts": {"new": 1, "changed": 0, "unchanged": 0, "ready": 1},
            "candidate_batch_ref": batch_ref,
            "output_digest": digest,
            "phase18_output_digest": "sha256:" + "d" * 64,
        },
    )
    return operation_id


def test_first_network_blocker_stops_all_further_verification_until_next_invocation(
    tmp_path: Path,
) -> None:
    operator_root, first_operation, _digest = establish_operator_batch(
        tmp_path / "operator", (normalized_candidate("901"),)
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
    evaluator = _AcceptedEvaluator()
    first = qualify(
        operator_root=operator_root,
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=evaluator,
    )
    assert first.qualification_id is not None

    second_operation = _append_batch(operator_root, vacancy_id="902", hour=13)
    second = qualify(
        operator_root=operator_root,
        qualification_root=qroot,
        config_path=config,
        now=NOW.replace(hour=13),
        semantic_evaluator=evaluator,
    )
    assert second.qualification_id is not None
    assert evaluator.calls == 2
    vroot = validate_verification_root(tmp_path / "verification")
    scope = (first_operation, second_operation)
    inventory = derive_verification_obligations(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=vroot,
        operation_ids=scope,
    )
    assert inventory.verification_pending == 2
    expected_first = inventory.pending[0]

    blocked_fetcher = _BlockFirstFetcher()
    blocked = drain_pending_verifications(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=vroot,
        qualification_config=config,
        operation_ids=scope,
        now=NOW.replace(hour=14),
        fetcher=blocked_fetcher,
        sleeper=lambda _: None,
    )

    assert blocked.state == "STOPPED_SAFE"
    assert blocked.reason_code == "SESSION_CHALLENGED"
    assert blocked.verification_pending == 2
    assert blocked.blocker_qualification_id == expected_first.qualification_id
    assert blocked_fetcher.calls == [expected_first.target_ids[0]]
    saved = read_work_state(qroot)["network_blocker"]
    assert saved == {
        "reason_code": "SESSION_CHALLENGED",
        "source_qualification_id": expected_first.qualification_id,
        "recorded_at": NOW.replace(hour=14).isoformat(),
    }
    assert evaluator.calls == 2

    healthy_fetcher = _ClosedFetcher()
    recovered = drain_pending_verifications(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=vroot,
        qualification_config=config,
        operation_ids=scope,
        now=NOW.replace(hour=15),
        fetcher=healthy_fetcher,
        sleeper=lambda _: None,
    )

    assert recovered.state == "COMPLETE"
    assert recovered.verification_pending == 0
    assert recovered.resolved_this_invocation == 2
    assert len(healthy_fetcher.calls) == 2
    assert read_work_state(qroot)["network_blocker"] is None
    assert evaluator.calls == 2
