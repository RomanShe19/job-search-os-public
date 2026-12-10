from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from hh_retrieval import verification_service
from hh_retrieval.browser_exact_transport import BrowserNativeExactFetcher

from hh_retrieval.contracts import FailureKind
from hh_retrieval.phase10 import (
    ExactFetchOutcome,
    ExactSourceKind,
    ExactVacancyStatus,
    FullJDEvidence,
    Phase10GroundTruthStore,
)
from hh_retrieval.preparation_verifier import (
    ADAPTER_REF as FINAL_ADAPTER_REF,
    CONTRACT_DIGEST as FINAL_CONTRACT_DIGEST,
)
from hh_retrieval.qualification_codex import ADAPTER_REF as QUALIFICATION_ADAPTER_REF
from hh_retrieval.qualification_codex import CONTRACT_DIGEST as QUALIFICATION_CONTRACT_DIGEST
from hh_retrieval.qualification_codex import MODEL as QUALIFICATION_MODEL
from hh_retrieval.qualification_models import SemanticDecision, SemanticDecisionKind
from hh_retrieval.qualification_semantic import SemanticAdapterResult
from hh_retrieval.qualification_service import qualify
from hh_retrieval.verification_codex import (
    ADAPTER_REF as VERIFICATION_ADAPTER_REF,
    CONTRACT_DIGEST as VERIFICATION_CONTRACT_DIGEST,
)
from hh_retrieval.verification_models import (
    CvAdaptationDecision,
    EligibilityDecision,
    FinalVerifierDecision,
    FinalVerifierVerdict,
    FitDecision,
    FullJDSemanticDecision,
    GeographyDecision,
    RequirementAssessment,
    RequirementFit,
    ScopeDecision,
    VerificationCandidateState,
    VerificationReasonCode,
    WorkFromRussia,
)
from hh_retrieval.verification_service import VerificationServiceError, verify
from hh_retrieval.verification_state import (
    phase10_store_path,
    read_pipeline_bytes,
    read_results_bytes,
    read_verification_manifest,
    validate_verification_root,
)

from tests.qualification_helpers import (
    NOW,
    establish_operator_batch,
    normalized_candidate,
    write_config,
    write_pipeline_jsonl,
    write_profile,
)


class _QualificationEvaluator:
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
                        "CARD_SCOPE_MATCH"
                        if self.decisions[candidate.vacancy_id] is SemanticDecisionKind.ACTIONABLE
                        else "CARD_AMBIGUOUS"
                    ),
                    reason="Synthetic accepted-contract qualification decision.",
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


class _SemanticVerifier:
    def __init__(self, decisions: dict[str, FullJDSemanticDecision]) -> None:
        self.decisions = decisions
        self.calls: list[str] = []

    def __call__(self, evidence, policy, profile):
        del policy, profile
        self.calls.append(evidence.vacancy_id)
        return self.decisions[evidence.vacancy_id], {
            "runtime_version": "codex-cli 0.150.1",
            "model": QUALIFICATION_MODEL,
            "model_identity": "REQUESTED",
            "reasoning": "low",
            "adapter_ref": VERIFICATION_ADAPTER_REF,
            "contract_digest": VERIFICATION_CONTRACT_DIGEST,
            "input_bytes": 2000,
            "elapsed_ms": 1200,
            "tools_used": 0,
            "cost_usd": "UNKNOWN",
            "input_tokens": 400,
            "output_tokens": 200,
            "cached_input_tokens": 0,
        }


class _FinalVerifier:
    def __init__(self, verdicts: dict[str, FinalVerifierVerdict] | None = None) -> None:
        self.verdicts = verdicts or {}
        self.calls: list[str] = []

    def __call__(self, evidence, decision, policy, profile):
        del policy, profile
        self.calls.append(evidence.vacancy_id)
        verdict = self.verdicts.get(evidence.vacancy_id, FinalVerifierVerdict.PASS)
        return FinalVerifierDecision(
            verdict=verdict,
            reason_code=(
                "PREPARATION_TRACEABLE"
                if verdict is FinalVerifierVerdict.PASS
                else "CLAIM_UNSUPPORTED"
            ),
            reason=(
                "Prepared claims are traceable to supplied evidence."
                if verdict is FinalVerifierVerdict.PASS
                else "Prepared draft contains a claim requiring revision."
            ),
        ), {
            "runtime_version": "codex-cli 0.150.1",
            "model": QUALIFICATION_MODEL,
            "model_identity": "REQUESTED",
            "reasoning": "low",
            "adapter_ref": FINAL_ADAPTER_REF,
            "contract_digest": FINAL_CONTRACT_DIGEST,
            "input_bytes": 2400,
            "elapsed_ms": 900,
            "tools_used": 0,
            "cost_usd": "UNKNOWN",
            "input_tokens": 450,
            "output_tokens": 90,
            "cached_input_tokens": 0,
        }


def _setup(
    tmp_path: Path,
    decisions: dict[str, SemanticDecisionKind],
) -> tuple[Path, Path, Path, Path, str]:
    candidates = tuple(
        normalized_candidate(
            vacancy_id,
            title=f"IT Project Manager {vacancy_id}",
            published_at=f"2026-09-02T{10 + index:02d}:00:00+00:00",
        )
        for index, vacancy_id in enumerate(decisions)
    )
    operator_root, _operation_id, digest = establish_operator_batch(
        tmp_path / "operator", candidates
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
        semantic_evaluator=_QualificationEvaluator(decisions),
    )
    assert result.adapter_ref == QUALIFICATION_ADAPTER_REF
    return operator_root, qroot, config, tmp_path / "verification", digest


def _evidence(
    vacancy_id: str,
    *,
    status: ExactVacancyStatus = ExactVacancyStatus.LIVE,
    retrieved_at: datetime = NOW,
    area: str = "Москва",
) -> FullJDEvidence:
    return FullJDEvidence(
        vacancy_id=vacancy_id,
        exact_url=f"https://hh.ru/vacancy/{vacancy_id}",
        title=f"IT Project Manager {vacancy_id}",
        company_name="Example",
        description="Lead B2B IT implementation, integrations, UAT and go-live.",
        retrieved_at=retrieved_at,
        vacancy_status=status,
        source_kind=ExactSourceKind.AUTOMATED_HH_HTML,
        area=area,
        work_format="REMOTE",
    )


def _decision(
    vacancy_id: str,
    *,
    fit: FitDecision = FitDecision.APPLY,
    cv: CvAdaptationDecision = CvAdaptationDecision.NONE,
    geography: GeographyDecision = GeographyDecision.PASS,
    wfr: WorkFromRussia = WorkFromRussia.NOT_APPLICABLE,
    eligibility: EligibilityDecision = EligibilityDecision.PASS,
    scope: ScopeDecision = ScopeDecision.PASS,
) -> FullJDSemanticDecision:
    cover = "I have relevant B2B IT delivery and integration experience." if fit in {
        FitDecision.APPLY,
        FitDecision.STRETCH,
    } else None
    return FullJDSemanticDecision(
        vacancy_id=vacancy_id,
        scope=scope,
        geography=geography,
        work_from_russia=wfr,
        eligibility=eligibility,
        fit=fit,
        cv_adaptation=cv,
        requirements=(
            RequirementFit(
                requirement="IT project delivery",
                assessment=RequirementAssessment.CONFIRMED,
                jd_evidence="B2B IT implementation",
                profile_evidence="IT project delivery and integrations",
            ),
        ),
        reason_code="FIT_SUPPORTED",
        reason="Exact JD and supplied profile support bounded verification outcome.",
        cover_letter_draft=cover,
    )


def test_verify_resolves_actionable_and_hold_and_emits_only_final_ready_pipeline_rows(
    tmp_path: Path,
) -> None:
    operator_root, qroot, config, vroot, digest = _setup(
        tmp_path,
        {
            "101": SemanticDecisionKind.ACTIONABLE,
            "102": SemanticDecisionKind.HOLD_VERIFY,
            "103": SemanticDecisionKind.SKIP_SCOPE,
        },
    )
    fetcher = _Fetcher(
        {
            "101": ExactFetchOutcome(_evidence("101"), None, 1),
            "102": ExactFetchOutcome(_evidence("102"), None, 1),
        }
    )
    semantic = _SemanticVerifier(
        {
            "101": _decision("101"),
            "102": _decision(
                "102",
                fit=FitDecision.STRETCH,
                cv=CvAdaptationDecision.LIGHT,
            ),
        }
    )
    final = _FinalVerifier()

    result = verify(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=vroot,
        qualification_config=config,
        now=NOW,
        fetcher=fetcher,
        semantic_verifier=semantic,
        final_verifier=final,
        sleeper=lambda _: None,
    )

    assert result.source_candidate_batch_digest == digest
    assert result.ready_ids == ("101",)
    assert result.preparation_required_ids == ("102",)
    assert result.hold_ids == ()
    assert fetcher.calls == ["102", "101"] or fetcher.calls == ["101", "102"]
    assert set(semantic.calls) == {"101", "102"}
    assert final.calls == ["101"]
    assert result.counts["targets"] == 2
    assert result.counts["ready"] == 1
    assert result.counts["preparation_required"] == 1

    root = validate_verification_root(vroot)
    manifest = read_verification_manifest(root, result.verification_id or "")
    rows = [
        json.loads(line)
        for line in read_results_bytes(root, result.verification_id or "").decode().splitlines()
    ]
    pipeline_rows = [
        json.loads(line)
        for line in read_pipeline_bytes(root, result.verification_id or "").decode().splitlines()
    ]
    assert manifest["pipeline_write_count"] == 0
    assert manifest["auto_apply_count"] == 0
    assert manifest["pipeline_handoff_count"] == 1
    assert manifest["qualification_contract_digest"] == QUALIFICATION_CONTRACT_DIGEST
    assert manifest["runtime_summary"]["final_verifier_calls"] == 1
    assert {row["state"] for row in rows} == {
        VerificationCandidateState.READY.value,
        VerificationCandidateState.PREPARATION_REQUIRED.value,
    }
    ready_row = next(
        row for row in rows if row["state"] == VerificationCandidateState.READY.value
    )
    assert ready_row["final_verifier"]["verdict"] == "PASS"
    assert [row["vacancy_id"] for row in pipeline_rows] == ["101"]
    assert pipeline_rows[0]["readiness"] == "READY"
    assert pipeline_rows[0]["live_status"] == "LIVE"
    assert pipeline_rows[0]["geography_eligibility"] == "PASS"
    assert pipeline_rows[0]["work_from_russia"] == "NOT_APPLICABLE"
    assert pipeline_rows[0]["scope_eligibility"] == "PASS"
    assert pipeline_rows[0]["eligibility"] == "PASS"
    assert pipeline_rows[0]["duplicate_check"] == "PASS"
    assert pipeline_rows[0]["final_verifier"] == "PASS"
    assert pipeline_rows[0]["cover_letter_draft"] == (
        "I have relevant B2B IT delivery and integration experience."
    )


def test_final_verifier_fail_demotes_candidate_and_blocks_pipeline_handoff(tmp_path: Path) -> None:
    operator_root, qroot, config, vroot, _digest = _setup(
        tmp_path, {"151": SemanticDecisionKind.ACTIONABLE}
    )
    final = _FinalVerifier({"151": FinalVerifierVerdict.FAIL})

    result = verify(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=vroot,
        qualification_config=config,
        now=NOW,
        fetcher=_Fetcher({"151": ExactFetchOutcome(_evidence("151"), None, 1)}),
        semantic_verifier=_SemanticVerifier({"151": _decision("151")}),
        final_verifier=final,
        sleeper=lambda _: None,
    )

    assert result.ready_ids == ()
    assert result.preparation_required_ids == ("151",)
    assert result.pipeline_packet_ref is None
    assert result.counts["preparation_required"] == 1
    root = validate_verification_root(vroot)
    row = json.loads(read_results_bytes(root, result.verification_id or "").decode().strip())
    assert row["final_verifier"]["verdict"] == "FAIL"


def test_closed_exact_vacancy_is_terminal_skip_without_semantic_call(tmp_path: Path) -> None:
    operator_root, qroot, config, vroot, _digest = _setup(
        tmp_path, {"201": SemanticDecisionKind.ACTIONABLE}
    )
    fetcher = _Fetcher(
        {"201": ExactFetchOutcome(_evidence("201", status=ExactVacancyStatus.CLOSED), None, 1)}
    )
    semantic = _SemanticVerifier({})
    final = _FinalVerifier()

    result = verify(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=vroot,
        qualification_config=config,
        now=NOW,
        fetcher=fetcher,
        semantic_verifier=semantic,
        final_verifier=final,
        sleeper=lambda _: None,
    )

    assert result.counts["skip_closed"] == 1
    assert result.ready_ids == ()
    assert semantic.calls == []
    assert final.calls == []
    assert result.pipeline_packet_ref is None


def test_foreign_remote_unknown_stays_hold_and_never_becomes_ready(tmp_path: Path) -> None:
    operator_root, qroot, config, vroot, _digest = _setup(
        tmp_path, {"301": SemanticDecisionKind.HOLD_VERIFY}
    )
    fetcher = _Fetcher(
        {"301": ExactFetchOutcome(_evidence("301", area="Georgia"), None, 1)}
    )
    semantic = _SemanticVerifier(
        {
            "301": _decision(
                "301",
                fit=FitDecision.HOLD,
                cv=CvAdaptationDecision.NONE,
                geography=GeographyDecision.HOLD,
                wfr=WorkFromRussia.UNKNOWN,
                eligibility=EligibilityDecision.HOLD,
            )
        }
    )
    final = _FinalVerifier()

    result = verify(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=vroot,
        qualification_config=config,
        now=NOW,
        fetcher=fetcher,
        semantic_verifier=semantic,
        final_verifier=final,
        sleeper=lambda _: None,
    )

    assert result.hold_ids == ("301",)
    assert result.counts["hold_verify"] == 1
    assert result.ready_ids == ()
    assert final.calls == []


def test_ready_defense_in_depth_rejects_unknown_work_from_russia(tmp_path: Path) -> None:
    operator_root, qroot, config, vroot, _digest = _setup(
        tmp_path, {"351": SemanticDecisionKind.ACTIONABLE}
    )
    decision = _decision("351", wfr=WorkFromRussia.UNKNOWN)

    with pytest.raises(VerificationServiceError) as raised:
        verify(
            operator_root=operator_root,
            qualification_root=qroot,
            verification_root=vroot,
            qualification_config=config,
            now=NOW,
            fetcher=_Fetcher({"351": ExactFetchOutcome(_evidence("351"), None, 1)}),
            semantic_verifier=_SemanticVerifier({"351": decision}),
            final_verifier=_FinalVerifier(),
            sleeper=lambda _: None,
        )

    assert raised.value.reason_code is VerificationReasonCode.ARTIFACT_INTEGRITY_FAILED
    assert not (vroot / "runs").exists()


def test_fresh_exact_evidence_is_reused_without_hh_network(tmp_path: Path) -> None:
    operator_root, qroot, config, vroot, _digest = _setup(
        tmp_path, {"401": SemanticDecisionKind.ACTIONABLE}
    )
    root = validate_verification_root(vroot)
    store = Phase10GroundTruthStore(phase10_store_path(root))
    store.store_evidence(_evidence("401", retrieved_at=NOW - timedelta(hours=1)))
    fetcher = _Fetcher({})
    semantic = _SemanticVerifier({"401": _decision("401")})
    final = _FinalVerifier()

    result = verify(
        operator_root=operator_root,
        qualification_root=qroot,
        verification_root=vroot,
        qualification_config=config,
        now=NOW,
        fetcher=fetcher,
        semantic_verifier=semantic,
        final_verifier=final,
        sleeper=lambda _: None,
    )

    assert result.ready_ids == ("401",)
    assert fetcher.calls == []
    assert final.calls == ["401"]
    manifest = read_verification_manifest(root, result.verification_id or "")
    assert manifest["runtime_summary"]["exact_network_requests"] == 0
    assert manifest["runtime_summary"]["exact_evidence_reused"] == 1


def test_session_challenge_fails_closed_before_ready_artifact(tmp_path: Path, monkeypatch) -> None:
    operator_root, qroot, config, vroot, _digest = _setup(
        tmp_path, {"501": SemanticDecisionKind.ACTIONABLE}
    )
    def forbidden_direct_session():
        pytest.fail("operational verification must not load direct HTTP session material")

    def challenge(self, request):
        assert request.vacancy_id == "501"
        return ExactFetchOutcome(None, FailureKind.SESSION_CHALLENGED, 1)

    monkeypatch.setattr(
        verification_service, "load_session_material", forbidden_direct_session, raising=False
    )
    monkeypatch.setattr(BrowserNativeExactFetcher, "fetch", challenge)

    with pytest.raises(VerificationServiceError) as raised:
        verify(
            operator_root=operator_root,
            qualification_root=qroot,
            verification_root=vroot,
            qualification_config=config,
            now=NOW,
            semantic_verifier=_SemanticVerifier({}),
            final_verifier=_FinalVerifier(),
            sleeper=lambda _: None,
        )

    assert raised.value.reason_code is VerificationReasonCode.SESSION_CHALLENGED
    assert not (vroot / "runs").exists()


def test_old_qualification_adapter_requires_new_v5_qualification(tmp_path: Path) -> None:
    operator_root, qroot, config, vroot, _digest = _setup(
        tmp_path, {"601": SemanticDecisionKind.ACTIONABLE}
    )
    run_dirs = list((qroot / "runs").iterdir())
    manifest_path = run_dirs[0] / "qualification.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["adapter_ref"] = "codex-cli-0.150.1-mvpb-pencil-v3"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(VerificationServiceError) as raised:
        verify(
            operator_root=operator_root,
            qualification_root=qroot,
            verification_root=vroot,
            qualification_config=config,
            now=NOW,
            fetcher=_Fetcher({}),
            semantic_verifier=_SemanticVerifier({}),
            final_verifier=_FinalVerifier(),
        )

    assert raised.value.reason_code in {
        VerificationReasonCode.QUALIFICATION_ARTIFACT_INVALID,
        VerificationReasonCode.QUALIFICATION_CONTRACT_STALE,
    }


def test_qualification_runtime_contract_drift_requires_requalification(tmp_path: Path) -> None:
    operator_root, qroot, config, vroot, _digest = _setup(
        tmp_path, {"701": SemanticDecisionKind.ACTIONABLE}
    )
    run_dirs = list((qroot / "runs").iterdir())
    manifest_path = run_dirs[0] / "qualification.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["runtime_metadata"]["contract_digest"] = "sha256:" + "0" * 64
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(VerificationServiceError) as raised:
        verify(
            operator_root=operator_root,
            qualification_root=qroot,
            verification_root=vroot,
            qualification_config=config,
            now=NOW,
            fetcher=_Fetcher({}),
            semantic_verifier=_SemanticVerifier({}),
            final_verifier=_FinalVerifier(),
        )

    assert raised.value.reason_code is VerificationReasonCode.QUALIFICATION_CONTRACT_STALE
