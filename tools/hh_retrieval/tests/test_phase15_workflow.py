from __future__ import annotations

from pathlib import Path


WORKFLOW = Path(__file__).resolve().parents[3] / ".github" / "workflows" / "hh-phase15-live-self-hosted.yml"


def _workflow_text() -> str:
    return WORKFLOW.read_text(encoding="utf-8")


def test_phase15_self_hosted_workflow_uses_cmd_without_powershell_wrapper() -> None:
    text = _workflow_text()

    assert text.count("shell: cmd") == 4
    assert "shell: powershell" not in text
    assert "ExecutionPolicy" not in text
    assert "Set-ExecutionPolicy" not in text
    assert "{0}" not in text
    assert "|| exit /b 1" in text


def test_phase15_self_hosted_workflow_preserves_live_security_boundary() -> None:
    text = _workflow_text()

    assert "workflow_dispatch:" in text
    assert "runs-on: [self-hosted, Windows, X64, hh-live-local]" in text
    assert 'if /I not "%RUNNER_ENVIRONMENT%"=="self-hosted"' in text
    assert "RUNNER_BOUNDARY=PASS" in text
    assert "persist-credentials: false" in text
    assert "upload-artifact" not in text
    assert "secrets." not in text
    assert "--preflight" in text
    assert "py -3.11 -m hh_retrieval.phase15_runner" in text
    assert "--live --ack-platform-risk --self-hosted-actions" not in text
