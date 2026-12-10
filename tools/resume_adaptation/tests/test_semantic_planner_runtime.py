from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from resume_adaptation.hh_verification_adapter import (
    HHRequirementEvidence,
    HHVerificationEvidence,
)
from resume_adaptation.models import ApplicationChannel, Fact, MasterSnapshot, OpportunityInput
from resume_adaptation.semantic_planner import SemanticPlannerError, evaluate_semantic_plan


class _RuntimeError(RuntimeError):
    pass


class _Runtime:
    VERSION = "codex-cli 0.150.1"
    MODEL = "gpt-5.6-luna"
    REASONING = "low"
    SemanticAdapterError = _RuntimeError

    @staticmethod
    def encode(value: object) -> bytes:
        return json.dumps(value, ensure_ascii=False).encode("utf-8")

    @staticmethod
    def command(executable, directory):
        return [executable]

    @staticmethod
    def child_environment(directory):
        return {}

    @staticmethod
    def strict_json(text: str):
        return json.loads(text)


class _ExpectedFailureRuntime(_Runtime):
    @staticmethod
    def run_events(argv, payload, cwd, env):
        raise _RuntimeError("RUNTIME_TIMEOUT")


class _ProgrammingFailureRuntime(_Runtime):
    @staticmethod
    def run_events(argv, payload, cwd, env):
        raise TypeError("programming defect")


class _InvalidJsonRuntime(_Runtime):
    @staticmethod
    def run_events(argv, payload, cwd, env):
        return [
            {
                "type": "item.completed",
                "item": {"type": "agent_message", "text": "not-json"},
            },
            {"type": "turn.completed", "usage": {}},
        ]


def _master() -> MasterSnapshot:
    fact = Fact(
        fact_id="EXP-1",
        text="Delivered B2B IT implementations.",
        source_locator="master:experience:1",
        source_revision="rev-1",
        section_id="EXPERIENCE",
    )
    return MasterSnapshot("doc-1", "rev-1", "sha256:master", {fact.fact_id: fact})


def _evidence() -> HHVerificationEvidence:
    return HHVerificationEvidence(
        verification_id="verify-1",
        run_completed_at="2026-09-10T07:00:00+00:00",
        source_qualification_id="qual-1",
        vacancy_id="42",
        exact_url="https://hh.ru/vacancy/42",
        title="Delivery Manager",
        company_name="Example",
        source_state="PREPARATION_REQUIRED",
        vacancy_status="LIVE",
        qualification_state="ACTIONABLE",
        verified_at="2026-09-10T06:30:00+00:00",
        evidence_digest="sha256:" + "5" * 64,
        fit="APPLY",
        cv_adaptation="LIGHT",
        final_verifier=None,
        requirements=(
            HHRequirementEvidence("HHREQ-42-01", "Implementation delivery", "CONFIRMED"),
        ),
        within_exact_ttl=True,
    )


def _opportunity() -> OpportunityInput:
    evidence = _evidence()
    return OpportunityInput(
        opportunity_id="OPP-0042",
        vacancy_source_url=evidence.exact_url,
        vacancy_fingerprint=evidence.evidence_digest or "",
        vacancy_evidence_checked_at=evidence.verified_at or "",
        application_channel=ApplicationChannel.HEADHUNTER,
        source_adaptation_label="LIGHT",
    )


def _patch_runtime_identity(monkeypatch) -> None:
    monkeypatch.setattr("resume_adaptation.semantic_planner.shutil.which", lambda name: "codex")
    monkeypatch.setattr(
        "resume_adaptation.semantic_planner.subprocess.run",
        lambda *args, **kwargs: SimpleNamespace(stdout=b"codex-cli 0.150.1"),
    )


def test_expected_runtime_failure_is_normalized(monkeypatch) -> None:
    _patch_runtime_identity(monkeypatch)
    with pytest.raises(SemanticPlannerError, match="PLANNER_RUNTIME_RUNTIME_TIMEOUT"):
        evaluate_semantic_plan(
            _opportunity(),
            _evidence(),
            _master(),
            runtime_loader=lambda: _ExpectedFailureRuntime,
        )


def test_unexpected_programming_error_is_not_hidden_as_runtime_failure(monkeypatch) -> None:
    _patch_runtime_identity(monkeypatch)
    with pytest.raises(TypeError, match="programming defect"):
        evaluate_semantic_plan(
            _opportunity(),
            _evidence(),
            _master(),
            runtime_loader=lambda: _ProgrammingFailureRuntime,
        )


def test_json_decode_failure_is_normalized_without_broad_exception(monkeypatch) -> None:
    _patch_runtime_identity(monkeypatch)
    with pytest.raises(SemanticPlannerError, match="PLANNER_RUNTIME_JSON_INVALID"):
        evaluate_semantic_plan(
            _opportunity(),
            _evidence(),
            _master(),
            runtime_loader=lambda: _InvalidJsonRuntime,
        )
