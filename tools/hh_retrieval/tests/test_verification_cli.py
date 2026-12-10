from __future__ import annotations

import json
from pathlib import Path

from hh_retrieval import verification_cli
from hh_retrieval.browser_exact_transport import BrowserNativeExactFetcher
from hh_retrieval.verification_models import (
    VerificationReasonCode,
    VerificationResult,
    VerificationState,
)
from hh_retrieval.verification_service import VerificationServiceError


def test_verification_cli_json_success_is_machine_clean(monkeypatch, capsys) -> None:
    def run_verification(**kwargs):
        assert isinstance(kwargs["fetcher"], BrowserNativeExactFetcher)
        return VerificationResult(
            state=VerificationState.RESULTS_READY,
            verification_id="verify-test",
            source_qualification_id="qual-test",
            source_candidate_batch_digest="sha256:" + "a" * 64,
            counts={
                "targets": 3,
                "ready": 1,
                "preparation_required": 1,
                "hold_verify": 1,
            },
            ready_ids=("101",),
            preparation_required_ids=("102",),
            hold_ids=("103",),
            pipeline_packet_ref="runs/verify-test/pipeline_handoff.jsonl",
        )

    monkeypatch.setattr(verification_cli, "verify", run_verification)

    assert verification_cli.main(["--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["state"] == VerificationState.RESULTS_READY.value
    assert payload["ready_ids"] == ["101"]
    assert payload["preparation_required_ids"] == ["102"]
    assert payload["hold_ids"] == ["103"]


def test_verification_cli_failure_suppresses_internal_exception_text(monkeypatch, capsys) -> None:
    def fail(**kwargs):
        del kwargs
        raise VerificationServiceError(
            "sensitive local path or runtime detail",
            VerificationReasonCode.SESSION_CHALLENGED,
        )

    monkeypatch.setattr(verification_cli, "verify", fail)
    assert verification_cli.main([]) == 2
    output = capsys.readouterr().out
    assert "SESSION_CHALLENGED" in output
    assert "sensitive local path" not in output
    assert "No READY/Pipeline handoff was emitted" in output


def test_qualification_contract_failure_tells_user_to_refresh_qualification(monkeypatch, capsys) -> None:
    def fail(**kwargs):
        del kwargs
        raise VerificationServiceError(
            "old adapter",
            VerificationReasonCode.QUALIFICATION_CONTRACT_STALE,
        )

    monkeypatch.setattr(verification_cli, "verify", fail)
    assert verification_cli.main([]) == 2
    output = capsys.readouterr().out
    assert "Run .\\hh.ps1 qualify" in output


def test_root_powershell_routes_verify_without_embedding_mvpc_business_logic() -> None:
    script = Path(__file__).resolve().parents[3] / "hh.ps1"
    text = script.read_text(encoding="utf-8")
    assert 'delegateArgs[0] -eq "verify"' in text
    assert 'hh_retrieval.verification_cli' in text
    assert "full_jd" not in text.lower()
    assert "pipeline_handoff" not in text.lower()
    assert "codex" not in text.lower()
