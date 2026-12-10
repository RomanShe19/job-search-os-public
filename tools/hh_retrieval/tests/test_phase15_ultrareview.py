from __future__ import annotations

from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[3]
LIVE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "hh-phase15-live-self-hosted.yml"
FIXTURE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "hh-retrieval-phase0.yml"
LOCAL_SETUP = REPO_ROOT / "tools" / "hh_retrieval" / "scripts" / "phase15-local-setup.ps1"
OVERRIDE = (
    REPO_ROOT
    / "research"
    / "process"
    / "HH_RETRIEVAL_SELF_HOSTED_ORCHESTRATION_OVERRIDE_2026-08-25.md"
)


def test_phase15_live_workflow_has_no_cloud_or_secret_trigger_surface() -> None:
    text = LIVE_WORKFLOW.read_text(encoding="utf-8")
    assert "workflow_dispatch:" in text
    assert "\npush:" not in text
    assert "\npull_request:" not in text
    assert "runs-on: [self-hosted, Windows, X64, hh-live-local]" in text
    assert "permissions:\n  contents: read" in text
    assert "persist-credentials: false" in text
    assert "${{ secrets." not in text
    assert "upload-artifact" not in text
    assert "refs/heads/phase15/hh-live-verification" in text
    assert "refs/heads/main" in text


def test_phase15_live_workflow_uses_local_module_without_pypi_install() -> None:
    text = LIVE_WORKFLOW.read_text(encoding="utf-8")
    assert "pip install" not in text
    assert "PYTHONPATH" in text
    assert "py -3.11 -m hh_retrieval.phase15 --preflight" in text
    assert "py -3.11 -m hh_retrieval.phase15_runner" in text
    assert "--live --ack-platform-risk --self-hosted-actions" not in text


def test_fixture_ci_covers_phase15_without_enabling_live_hh() -> None:
    text = FIXTURE_WORKFLOW.read_text(encoding="utf-8")
    assert "- phase15/hh-live-verification" in text
    assert "hh-phase15-live-verify --help" in text
    assert "hh-phase15-bootstrap --help" in text
    assert "hh-phase15-session-seal --help" in text
    assert "tests/test_phase15*.py" in text
    assert "RUNNER_ENVIRONMENT" in text


def test_phase15_local_setup_is_bound_to_accepted_corpus_and_zero_network_preflight() -> None:
    text = LOCAL_SETUP.read_text(encoding="utf-8")
    assert "sha256:03a66c806c7d20785ddbd824104a3eeecff407d002fc6fd74e1ba61d51381444" in text
    assert "$AcceptedTargetCount = 483" in text
    assert '$HistoryVacancyId = "134371566"' in text
    assert '"--expected-input-digest", $AcceptedInputDigest' in text
    assert '"--expected-target-count", [string]$AcceptedTargetCount' in text
    assert '"--exclude-vacancy-id", $HistoryVacancyId' in text
    assert '} else {\n    $BootstrapArgs += "--replace-session-vault"\n}' in text
    assert "hh_retrieval.phase15 --preflight" in text
    assert "--live" not in text
    assert "PHASE15_LOCAL_SETUP=PASS" in text


def test_orchestration_override_preserves_secret_and_cloud_boundaries() -> None:
    text = OVERRIDE.read_text(encoding="utf-8")
    assert "GitHub-hosted" in text
    assert "CurrentUser DPAPI" in text
    assert "GitHub Secrets" in text
    assert "raw cookies" in text
    assert "workflow_dispatch" in text
    assert "hh-live-local" in text
    assert "Pipeline" in text
    assert "READY" in text
