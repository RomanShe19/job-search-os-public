from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

import resume_adaptation.hh_e2e_mvp as e2e
from resume_adaptation.hh_e2e_readback import (
    editor_primary_value_exact,
    key_skill_marker_present_exact,
)
from resume_adaptation.hh_e2e_write_channel import E2EWriteCoordinator as DiagnosticWriteCoordinator


def test_validate_write_target_requires_designated_resume_and_surface(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resume_id = "testresume12345"
    monkeypatch.setattr(
        e2e,
        "TARGET_RESUME_ID_SHA256",
        hashlib.sha256(resume_id.encode("utf-8")).hexdigest(),
    )

    e2e._validate_write_target(
        f"https://hh.ru/resume/edit/{resume_id}/position",
        surface="position",
        mode="replace",
        value="JSOS E2E TEST",
    )

    with pytest.raises(e2e.HHE2EMVPError, match="E2E_TARGET_RESUME_MISMATCH"):
        e2e._validate_write_target(
            "https://hh.ru/resume/edit/otherresume12345/position",
            surface="position",
            mode="replace",
            value="JSOS E2E TEST",
        )

    with pytest.raises(e2e.HHE2EMVPError, match="E2E_WRITE_MODE_INVALID"):
        e2e._validate_write_target(
            f"https://hh.ru/resume/edit/{resume_id}/keySkills",
            surface="keySkills",
            mode="replace",
            value="JSOS E2E TEST",
        )


def test_target_resume_is_selected_only_by_fingerprint(monkeypatch: pytest.MonkeyPatch) -> None:
    resume_id = "testresume12345"
    monkeypatch.setattr(
        e2e,
        "TARGET_RESUME_ID_SHA256",
        hashlib.sha256(resume_id.encode("utf-8")).hexdigest(),
    )
    html = (
        '<html><body><a href="https://hh.ru/resume/otherresume67890">Other</a>'
        f'<a href="https://hh.ru/resume/{resume_id}">Target</a></body></html>'
    )

    assert e2e._target_resume_id(html) == resume_id


def test_target_resume_fails_closed_when_designated_resume_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(e2e, "TARGET_RESUME_ID_SHA256", "0" * 64)

    with pytest.raises(e2e.HHE2EMVPError, match="E2E_DESIGNATED_RESUME_NOT_UNIQUE"):
        e2e._target_resume_id(
            '<html><a href="https://hh.ru/resume/testresume12345">Resume</a></html>'
        )


def test_e2e_write_coordinator_is_single_writer_and_exact_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    coordinator = e2e.E2EWriteCoordinator()
    resume_id = "testresume12345"
    monkeypatch.setattr(
        e2e,
        "TARGET_RESUME_ID_SHA256",
        hashlib.sha256(resume_id.encode("utf-8")).hexdigest(),
    )

    request_id = coordinator.begin_write(
        url=f"https://hh.ru/resume/edit/{resume_id}/about",
        surface="about",
        mode="replace",
        value="JSOS E2E TEST",
    )
    command = coordinator.command()
    assert command["action"] == "write_editor"
    assert command["request_id"] == request_id
    assert command["surface"] == "about"

    with pytest.raises(e2e.HHE2EMVPError, match="E2E_WRITE_ALREADY_ACTIVE"):
        coordinator.begin_write(
            url=f"https://hh.ru/resume/edit/{resume_id}/position",
            surface="position",
            mode="replace",
            value="JSOS E2E TEST",
        )

    coordinator.submit_result(request_id=request_id, state="ISSUED", surface="about")
    result = coordinator.wait_result(request_id, 0.1)
    assert result.state == "ISSUED"
    assert result.surface == "about"


def test_diagnostic_write_channel_preserves_bounded_failure_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resume_id = "testresume12345"
    monkeypatch.setattr(
        e2e,
        "TARGET_RESUME_ID_SHA256",
        hashlib.sha256(resume_id.encode("utf-8")).hexdigest(),
    )
    coordinator = DiagnosticWriteCoordinator()
    request_id = coordinator.begin_write(
        url=f"https://hh.ru/resume/edit/{resume_id}/position",
        surface="position",
        mode="replace",
        value="JSOS E2E TEST",
    )
    assert coordinator.command()["action"] == "write_editor"

    coordinator.submit_result(
        request_id=request_id,
        state="FAILED",
        surface="position",
        error_code="E2E_SUBMIT_CONTROL_NOT_FOUND",
    )
    result = coordinator.wait_result(request_id, 0.1)
    assert result.state == "FAILED"
    assert result.error_code == "E2E_SUBMIT_CONTROL_NOT_FOUND"


def test_editor_exact_readback_preserves_position_and_about_case() -> None:
    position_html = (
        '<form><input name="resumeTitle" data-qa="resume-title" '
        'value="Менеджер по работе с клиентами · JSOS E2E TEST"></form>'
    )
    about_html = '<form><textarea name="about">JSOS E2E TEST Проверка</textarea></form>'

    assert (
        editor_primary_value_exact(position_html, surface="position")
        == "Менеджер по работе с клиентами · JSOS E2E TEST"
    )
    assert editor_primary_value_exact(about_html, surface="about") == "JSOS E2E TEST Проверка"


def test_legacy_correlation_helper_remains_casefolded() -> None:
    position_html = (
        '<form><input name="resumeTitle" data-qa="resume-title" '
        'value="Менеджер по работе с клиентами"></form>'
    )

    assert e2e._editor_primary_value(position_html, surface="position") == (
        "менеджер по работе с клиентами"
    )


def test_key_skill_marker_readback_accepts_exact_marker() -> None:
    marker = "JSOS E2E TEST 20260916T000000Z-abc123"

    assert key_skill_marker_present_exact(f"<html><body>{marker}</body></html>", marker)
    assert not key_skill_marker_present_exact("<html><body>Python</body></html>", marker)


def test_extension_e2e_surface_is_separate_from_m23_get_only_worker() -> None:
    extension_root = (
        Path(__file__).resolve().parents[2]
        / "hh_retrieval"
        / "browser_extension"
        / "phase15_native"
    )
    manifest = (extension_root / "manifest.json").read_text(encoding="utf-8")
    wake = (extension_root / "e2e_wake.js").read_text(encoding="utf-8")
    content = (extension_root / "e2e_content.js").read_text(encoding="utf-8")
    service_worker = (extension_root / "service_worker.js").read_text(encoding="utf-8")

    scripts = json.loads(manifest)["content_scripts"]
    assert any("content.js" in item["js"] and "e2e_content.js" in item["js"] for item in scripts)
    assert 'E2E_WORKER_CONTRACT = "resume-e2e-write-page-v1"' in wake
    assert "MAX_COMMANDS_PER_WAKE = 3" in wake
    assert 'command.action !== "write_editor"' in wake
    assert 'type: "resume-e2e-write-editor"' in wake
    assert 'message.type !== "resume-e2e-write-editor"' in content
    assert e2e.TARGET_RESUME_ID_SHA256 in content
    assert 'crypto.subtle.digest("SHA-256"' in content
    assert "E2E_TARGET_RESUME_MISMATCH" in content
    assert "e2eSubmitEditor" in content
    assert '"сохран"' in content
    assert "error_code: e2eSafeErrorCode(error)" in content
    assert "error_code: safeErrorCode(error)" in wake
    assert 'message.type === "m23-wake"' in service_worker
    assert 'method: "GET"' in service_worker
    assert "resume-e2e-write-editor" not in service_worker
