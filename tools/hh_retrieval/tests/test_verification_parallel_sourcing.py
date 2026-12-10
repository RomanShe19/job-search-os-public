from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from hh_retrieval.contracts import FailureKind
from hh_retrieval.phase10 import (
    ExactFetchOutcome,
    ExactSourceKind,
    ExactVacancyStatus,
    FullJDEvidence,
)
from hh_retrieval.qualification_codex import ADAPTER_REF as QUALIFICATION_ADAPTER_REF
from hh_retrieval.qualification_codex import CONTRACT_DIGEST as QUALIFICATION_CONTRACT_DIGEST
from hh_retrieval.qualification_codex import MODEL as QUALIFICATION_MODEL
from hh_retrieval.qualification_models import SemanticDecision, SemanticDecisionKind
from hh_retrieval.qualification_semantic import SemanticAdapterResult
from hh_retrieval.qualification_service import qualify
from hh_retrieval.verification_cli import build_arg_parser
from hh_retrieval.verification_codex import (
    ADAPTER_REF as VERIFICATION_ADAPTER_REF,
    CONTRACT_DIGEST as VERIFICATION_CONTRACT_DIGEST,
    FULL_VERIFICATION_TASK,
    SOURCING_ONLY_ADAPTER_REF,
    SOURCING_ONLY_CONTRACT_DIGEST,
    SOURCING_ONLY_TASK,
    VerificationSemanticError,
    response_schema,
    validate_request,
    validate_response,
)
from hh_retrieval.verification_models import (
    CvAdaptationDecision,
    EligibilityDecision,
    FitDecision,
    FullJDSemanticDecision,
    GeographyDecision,
    RequirementAssessment,
    RequirementFit,
    ScopeDecision,
    VerificationReasonCode,
    WorkFromRussia,
)
from hh_retrieval.verification_service import VerificationServiceError, verify
from hh_retrieval.verification_state import (
    read_results_bytes,
    read_verification_manifest,
)
from tests.qualification_helpers import (
    NOW,
    establish_operator_batch,
    normalized_candidate,
    write_config,
    write_pipeline_jsonl,
    write_profile,
)


def _qual_evaluator(vacancy_ids: list[str]):
    class _Eval:
        def evaluate(self, *, candidates, policy, profile):
            del policy, profile
            return SemanticAdapterResult(
                adapter_ref=QUALIFICATION_ADAPTER_REF,
                model_ref=QUALIFICATION_MODEL,
                decisions=tuple(
                    SemanticDecision(
                        vacancy_id=c.vacancy_id,
                        decision=SemanticDecisionKind.ACTIONABLE,
                        reason_code="CARD_SCOPE_MATCH",
                        reason="Synthetic actionable card.",
                        evidence_fields=("title",),
                    )
                    for c in candidates
                    if c.vacancy_id in vacancy_ids
                ),
                runtime_metadata={
                    "runtime_version": "codex-cli 0.172.0",
                    "model": QUALIFICATION_MODEL,
                    "model_identity": "REQUESTED",
                    "reasoning": "low",
                    "contract_digest": QUALIFICATION_CONTRACT_DIGEST,
                    "input_bytes": 1000,
                    "elapsed_ms": 100,
                    "tools_used": 0,
                    "cost_usd": "UNKNOWN",
                    "input_tokens": 100,
                    "output_tokens": 50,
                    "cached_input_tokens": 0,
                },
            )

    return _Eval()


def _live_outcome(vacancy_id: str) -> ExactFetchOutcome:
    return ExactFetchOutcome(
        evidence=FullJDEvidence(
            vacancy_id=vacancy_id,
            exact_url=f"https://hh.ru/vacancy/{vacancy_id}",
            source_kind=ExactSourceKind.AUTOMATED_HH_HTML,
            vacancy_status=ExactVacancyStatus.LIVE,
            title=f"IT Project Manager {vacancy_id}",
            company_name="Acme Tech",
            description="Manage IT delivery and implementation projects in Russia.",
            area="Москва",
            work_format="REMOTE",
            published_at=NOW,
            updated_at=NOW,
            retrieved_at=NOW,
        ),
        failure=None,
        attempts=1,
    )


def _sourcing_decision(vacancy_id: str) -> FullJDSemanticDecision:
    return FullJDSemanticDecision(
        vacancy_id=vacancy_id,
        scope=ScopeDecision.PASS,
        geography=GeographyDecision.PASS,
        work_from_russia=WorkFromRussia.NOT_APPLICABLE,
        eligibility=EligibilityDecision.PASS,
        fit=FitDecision.APPLY,
        cv_adaptation=CvAdaptationDecision.NONE,
        requirements=(
            RequirementFit(
                requirement="IT project delivery",
                assessment=RequirementAssessment.CONFIRMED,
                jd_evidence="Manage IT delivery projects",
                profile_evidence="Confirmed IT delivery background",
            ),
        ),
        reason_code="STRONG_FIT",
        reason="Strong confirmed match in sourcing-only mode.",
        cover_letter_draft=None,
    )


def _sourcing_metadata() -> dict[str, object]:
    return {
        "runtime_version": "codex-cli 0.172.0",
        "model": QUALIFICATION_MODEL,
        "model_identity": "REQUESTED",
        "reasoning": "low",
        "adapter_ref": SOURCING_ONLY_ADAPTER_REF,
        "contract_digest": SOURCING_ONLY_CONTRACT_DIGEST,
        "input_bytes": 900,
        "elapsed_ms": 50,
        "tools_used": 0,
        "cost_usd": "UNKNOWN",
        "input_tokens": 200,
        "output_tokens": 80,
        "cached_input_tokens": 0,
    }


def _setup_workspace(tmp_path: Path, vacancy_ids: list[str]) -> tuple[Path, Path, Path, Path, str]:
    oroot = tmp_path / "operator"
    qroot = tmp_path / "qualification"
    qroot.mkdir(parents=True, exist_ok=True)
    vroot = tmp_path / "verification"
    pipeline = write_pipeline_jsonl(tmp_path / "pipeline.jsonl", (), now=NOW)
    profile = write_profile(tmp_path / "profile.md")
    config = write_config(qroot / "config.json", pipeline_snapshot=pipeline, profile_context=profile)
    establish_operator_batch(
        oroot,
        [normalized_candidate(vid, title=f"IT Project Manager {vid}") for vid in vacancy_ids],
    )
    qual = qualify(
        operator_root=oroot,
        qualification_root=qroot,
        config_path=config,
        now=NOW,
        semantic_evaluator=_qual_evaluator(vacancy_ids),
    )
    assert qual.qualification_id is not None
    return oroot, qroot, vroot, config, qual.qualification_id


def test_response_schema_and_validate_response_sourcing_only_contract() -> None:
    schema = response_schema(sourcing_only=True)
    branches = schema["properties"]["result"]["anyOf"]
    assert isinstance(branches, list)
    apply_branch = branches[-1]
    assert apply_branch["properties"]["cover_letter_draft"] == {"type": "null"}
    assert apply_branch["properties"]["requirements"]["minItems"] == 1

    payload = {
        "vacancy_id": "101",
        "scope": "PASS",
        "geography": "PASS",
        "work_from_russia": "NOT_APPLICABLE",
        "eligibility": "PASS",
        "fit": "APPLY",
        "cv_adaptation": "NONE",
        "requirements": [
            {
                "requirement": "IT delivery",
                "assessment": "CONFIRMED",
                "jd_evidence": "Manage IT delivery",
                "profile_evidence": "Confirmed IT delivery",
            }
        ],
        "reason_code": "STRONG_FIT",
        "reason": "Strong confirmed match.",
        "cover_letter_draft": None,
    }
    decision = validate_response(payload, expected_id="101", sourcing_only=True)
    assert decision.cover_letter_draft is None
    assert decision.fit is FitDecision.APPLY

    with pytest.raises(VerificationSemanticError, match="MODEL_PREPARATION_MISSING"):
        validate_response(payload, expected_id="101", sourcing_only=False)

    with pytest.raises(VerificationSemanticError, match="MODEL_PREPARATION_UNSAFE"):
        validate_response(
            {**payload, "cover_letter_draft": "Should be rejected in sourcing-only mode."},
            expected_id="101",
            sourcing_only=True,
        )

    with pytest.raises(VerificationSemanticError, match="MODEL_REQUIREMENTS_MISSING"):
        validate_response(
            {**payload, "requirements": []},
            expected_id="101",
            sourcing_only=True,
        )


def test_validate_request_accepts_full_and_sourcing_only_tasks() -> None:
    import hashlib

    policy_text = "policy"
    profile_text = "profile"
    base = {
        "schema_version": 1,
        "policy": {
            "digest": "sha256:" + hashlib.sha256(policy_text.encode()).hexdigest(),
            "text": policy_text,
        },
        "profile": {
            "digest": "sha256:" + hashlib.sha256(profile_text.encode()).hexdigest(),
            "text": profile_text,
        },
        "vacancy": {
            "vacancy_id": "101",
            "exact_url": "https://hh.ru/vacancy/101",
            "title": "IT PM",
            "company_name": "Acme",
            "description": "Manage IT projects",
            "area": "Москва",
            "work_format": "Удалённо",
            "published_at": None,
            "updated_at": None,
        },
    }
    assert validate_request({**base, "task": FULL_VERIFICATION_TASK})["task"] == FULL_VERIFICATION_TASK
    assert validate_request({**base, "task": SOURCING_ONLY_TASK})["task"] == SOURCING_ONLY_TASK
    with pytest.raises(VerificationSemanticError, match="REQUEST_SCHEMA_INVALID"):
        validate_request({**base, "task": "UNKNOWN_TASK"})


def test_verify_parallel_semantic_workers_preserves_serial_fetch_and_deterministic_order(
    tmp_path: Path,
) -> None:
    vacancy_ids = ["101", "102", "103", "104"]
    oroot, qroot, vroot, config, qual_id = _setup_workspace(tmp_path, vacancy_ids)

    fetch_order: list[str] = []
    fetch_finished = threading.Event()
    semantic_started_before_fetch_done = False

    class _SerialFetcher:
        def fetch(self, request):
            fetch_order.append(request.vacancy_id)
            if len(fetch_order) == len(vacancy_ids):
                fetch_finished.set()
            return _live_outcome(request.vacancy_id)

    lock = threading.Lock()
    active = 0
    max_active = 0
    barrier = threading.Barrier(2, timeout=5.0)
    final_called = 0

    def _parallel_semantic(evidence, policy, profile):
        nonlocal active, max_active, semantic_started_before_fetch_done
        del policy, profile
        if not fetch_finished.is_set():
            semantic_started_before_fetch_done = True
        with lock:
            active += 1
            if active > max_active:
                max_active = active
        if evidence.vacancy_id in {"101", "102"}:
            barrier.wait()
        # Reverse sleep durations so workers finish out of order.
        time.sleep(0.02 * (5 - int(evidence.vacancy_id[-1])))
        with lock:
            active -= 1
        return _sourcing_decision(evidence.vacancy_id), _sourcing_metadata()

    def _forbidden_final(*args, **kwargs):
        nonlocal final_called
        del args, kwargs
        final_called += 1
        raise AssertionError("final_verifier must never be called in sourcing_only mode")

    result = verify(
        operator_root=oroot,
        qualification_root=qroot,
        verification_root=vroot,
        qualification_config=config,
        qualification_id=qual_id,
        now=NOW,
        fetcher=_SerialFetcher(),
        semantic_verifier=_parallel_semantic,
        final_verifier=_forbidden_final,
        semantic_workers=4,
        sourcing_only=True,
        sleeper=lambda _: None,
    )

    assert set(fetch_order) == set(vacancy_ids)
    assert len(fetch_order) == len(vacancy_ids)
    assert semantic_started_before_fetch_done is False
    assert max_active >= 2
    assert final_called == 0
    assert result.ready_ids == ()
    assert result.pipeline_packet_ref is None
    assert result.preparation_required_ids == tuple(fetch_order)

    assert result.verification_id is not None
    raw_rows = read_results_bytes(vroot, result.verification_id).decode("utf-8").splitlines()
    persisted_ids = [json.loads(line)["vacancy_id"] for line in raw_rows]
    assert persisted_ids == fetch_order

    manifest = read_verification_manifest(vroot, result.verification_id)
    assert manifest["verification_adapter_ref"] == SOURCING_ONLY_ADAPTER_REF
    assert manifest["verification_contract_digest"] == SOURCING_ONLY_CONTRACT_DIGEST
    assert manifest["final_verifier_adapter_ref"] is None
    assert manifest["final_verifier_contract_digest"] is None
    assert manifest["runtime_summary"]["semantic_workers"] == 4
    assert manifest["runtime_summary"]["sourcing_only"] is True
    assert manifest["runtime_summary"]["final_verifier_calls"] == 0


@pytest.mark.parametrize("bad_workers", [0, -1, 7, True])
def test_verify_rejects_out_of_bounds_semantic_workers(tmp_path: Path, bad_workers: object) -> None:
    oroot, qroot, vroot, config, qual_id = _setup_workspace(tmp_path, ["101"])
    with pytest.raises(VerificationServiceError) as exc:
        verify(
            operator_root=oroot,
            qualification_root=qroot,
            verification_root=vroot,
            qualification_config=config,
            qualification_id=qual_id,
            now=NOW,
            fetcher=type("_F", (), {"fetch": lambda self, req: _live_outcome(req.vacancy_id)})(),
            semantic_verifier=lambda e, p, pr: (_sourcing_decision(e.vacancy_id), _sourcing_metadata()),
            semantic_workers=bad_workers,  # type: ignore[arg-type]
            sourcing_only=True,
            sleeper=lambda _: None,
        )
    assert exc.value.reason_code is VerificationReasonCode.LOCAL_STATE_INVALID


def test_verify_sourcing_only_rejects_full_mode_metadata_drift(tmp_path: Path) -> None:
    oroot, qroot, vroot, config, qual_id = _setup_workspace(tmp_path, ["101"])
    drifted_meta = {
        **_sourcing_metadata(),
        "adapter_ref": VERIFICATION_ADAPTER_REF,
        "contract_digest": VERIFICATION_CONTRACT_DIGEST,
    }
    with pytest.raises(VerificationServiceError) as exc:
        verify(
            operator_root=oroot,
            qualification_root=qroot,
            verification_root=vroot,
            qualification_config=config,
            qualification_id=qual_id,
            now=NOW,
            fetcher=type("_F", (), {"fetch": lambda self, req: _live_outcome(req.vacancy_id)})(),
            semantic_verifier=lambda e, p, pr: (_sourcing_decision(e.vacancy_id), drifted_meta),
            sourcing_only=True,
            sleeper=lambda _: None,
        )
    assert exc.value.reason_code is VerificationReasonCode.SEMANTIC_RESPONSE_INVALID


def test_verify_sourcing_only_source_recovery_enforces_mode_parity(tmp_path: Path) -> None:
    vacancy_ids = ["101", "102"]
    oroot, qroot, vroot, config, qual_id = _setup_workspace(tmp_path, vacancy_ids)

    class _PartialFetcher:
        def fetch(self, request):
            if request.vacancy_id == "102":
                return ExactFetchOutcome(
                    evidence=None,
                    failure=FailureKind.TRANSPORT_HTTP_FAILED,
                    attempts=1,
                )
            return _live_outcome(request.vacancy_id)

    parent = verify(
        operator_root=oroot,
        qualification_root=qroot,
        verification_root=vroot,
        qualification_config=config,
        qualification_id=qual_id,
        now=NOW,
        fetcher=_PartialFetcher(),
        semantic_verifier=lambda e, p, pr: (_sourcing_decision(e.vacancy_id), _sourcing_metadata()),
        sourcing_only=True,
        sleeper=lambda _: None,
    )
    assert parent.verification_id is not None
    assert parent.hold_ids == ("102",)

    # Mixing sourcing_only=False recovery against sourcing_only=True parent must fail closed.
    with pytest.raises(VerificationServiceError) as exc:
        verify(
            operator_root=oroot,
            qualification_root=qroot,
            verification_root=vroot,
            qualification_config=config,
            qualification_id=qual_id,
            recover_source_unresolved_from=parent.verification_id,
            now=NOW,
            fetcher=type("_F", (), {"fetch": lambda self, req: _live_outcome(req.vacancy_id)})(),
            semantic_verifier=lambda e, p, pr: (_sourcing_decision(e.vacancy_id), _sourcing_metadata()),
            sourcing_only=False,
            sleeper=lambda _: None,
        )
    assert exc.value.reason_code is VerificationReasonCode.ARTIFACT_INTEGRITY_FAILED

    # Same-mode sourcing_only=True recovery succeeds cleanly.
    recovered = verify(
        operator_root=oroot,
        qualification_root=qroot,
        verification_root=vroot,
        qualification_config=config,
        qualification_id=qual_id,
        recover_source_unresolved_from=parent.verification_id,
        now=NOW,
        fetcher=type("_F", (), {"fetch": lambda self, req: _live_outcome(req.vacancy_id)})(),
        semantic_verifier=lambda e, p, pr: (_sourcing_decision(e.vacancy_id), _sourcing_metadata()),
        sourcing_only=True,
        sleeper=lambda _: None,
    )
    assert recovered.ready_ids == ()
    assert recovered.hold_ids == ()
    assert recovered.preparation_required_ids == ("101", "102")


def test_verification_cli_parses_sourcing_only_and_semantic_workers() -> None:
    args = build_arg_parser().parse_args(["--sourcing-only", "--semantic-workers", "4", "--json"])
    assert args.sourcing_only is True
    assert args.semantic_workers == 4
    assert args.json is True


def test_verify_sourcing_only_rejects_invalid_injected_decision(tmp_path: Path) -> None:
    oroot, qroot, vroot, config, qual_id = _setup_workspace(tmp_path, ["101"])
    fetcher = type("_F", (), {"fetch": lambda self, req: _live_outcome(req.vacancy_id)})()

    missing_requirements = FullJDSemanticDecision(
        vacancy_id="101",
        scope=ScopeDecision.PASS,
        geography=GeographyDecision.PASS,
        work_from_russia=WorkFromRussia.NOT_APPLICABLE,
        eligibility=EligibilityDecision.PASS,
        fit=FitDecision.APPLY,
        cv_adaptation=CvAdaptationDecision.NONE,
        requirements=(),
        reason_code="STRONG_FIT",
        reason="Missing requirements must fail closed at service boundary.",
        cover_letter_draft=None,
    )
    with pytest.raises(VerificationServiceError) as exc:
        verify(
            operator_root=oroot,
            qualification_root=qroot,
            verification_root=vroot,
            qualification_config=config,
            qualification_id=qual_id,
            now=NOW,
            fetcher=fetcher,
            semantic_verifier=lambda e, p, pr: (missing_requirements, _sourcing_metadata()),
            sourcing_only=True,
            sleeper=lambda _: None,
        )
    assert exc.value.reason_code is VerificationReasonCode.SEMANTIC_RESPONSE_INVALID

    unexpected_cover = FullJDSemanticDecision(
        vacancy_id="101",
        scope=ScopeDecision.PASS,
        geography=GeographyDecision.PASS,
        work_from_russia=WorkFromRussia.NOT_APPLICABLE,
        eligibility=EligibilityDecision.PASS,
        fit=FitDecision.APPLY,
        cv_adaptation=CvAdaptationDecision.NONE,
        requirements=_sourcing_decision("101").requirements,
        reason_code="STRONG_FIT",
        reason="Cover letter must be rejected in sourcing-only mode.",
        cover_letter_draft="Unexpected draft",
    )
    with pytest.raises(VerificationServiceError) as exc:
        verify(
            operator_root=oroot,
            qualification_root=qroot,
            verification_root=vroot,
            qualification_config=config,
            qualification_id=qual_id,
            now=NOW,
            fetcher=fetcher,
            semantic_verifier=lambda e, p, pr: (unexpected_cover, _sourcing_metadata()),
            sourcing_only=True,
            sleeper=lambda _: None,
        )
    assert exc.value.reason_code is VerificationReasonCode.SEMANTIC_RESPONSE_INVALID

    wrong_identity = _sourcing_decision("999")
    with pytest.raises(VerificationServiceError) as exc:
        verify(
            operator_root=oroot,
            qualification_root=qroot,
            verification_root=vroot,
            qualification_config=config,
            qualification_id=qual_id,
            now=NOW,
            fetcher=fetcher,
            semantic_verifier=lambda e, p, pr: (wrong_identity, _sourcing_metadata()),
            sourcing_only=True,
            sleeper=lambda _: None,
        )
    assert exc.value.reason_code is VerificationReasonCode.SEMANTIC_RESPONSE_INVALID
