from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path

import pytest

import resume_adaptation.hh_application_surface as surface
from resume_adaptation.hh_application_surface import (
    FORBIDDEN_E2E_FINGERPRINT,
    LEGACY_SENT_NONCANONICAL_FINGERPRINT,
    ApplicationCoordinator,
    HHApplicationSurfaceError,
    SubmissionReconciliationResult,
    TargetBindingResult,
    _validate_fingerprint,
)

VACANCY_ID = "136680071"
VACANCY_URL = "https://hh.ru/applicant/vacancy_response?vacancyId=136680071"
OTHER_VACANCY_ID = "136680072"
OTHER_VACANCY_URL = "https://hh.ru/applicant/vacancy_response?vacancyId=136680072"
SNAPSHOT_REFERENCE = (
    "resume-snapshot:v2:OPP-0129:RSNAP2-" + ("a" * 64) + ":sha256:" + ("b" * 64)
)


def _fingerprint(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()


def _server_state(
    raw_ids: list[str],
    *,
    hidden: list[str] | None = None,
    used: list[str] | None = None,
    applied: bool | None = False,
    allowed: bool | None = True,
    impossible: bool | None = False,
) -> dict[str, object]:
    return {
        "already_applied": applied,
        "response_impossible": impossible,
        "response_allowed": allowed,
        "response_letter_required": False,
        "complete_resume_ids": raw_ids,
        "hidden_complete_resume_ids": hidden or [],
        "used_complete_resume_ids": used or [],
        "unfinished_resume_count": 0,
        "resume_inconsistency_count": 0,
    }


def _binding_payload(
    request_id: int,
    *,
    raw_id: str,
    target: str,
    state: dict[str, object] | None = None,
    outbound: list[str] | None = None,
    cover_text: str | None = None,
    cover_required: bool | None = None,
    binding_representation: str = "DIRECT_EXACT_CONTROL",
) -> dict[str, object]:
    identity = "sha256:" + ("1" * 64)
    effective_cover_required = cover_text is not None if cover_required is None else cover_required
    return {
        "request_id": request_id,
        "action": "bound",
        "state": "TARGET_BOUND_EXACT",
        "vacancy_id": VACANCY_ID,
        "target_fingerprint": target,
        "bound_resume_id": raw_id,
        "outbound_resume_ids": [raw_id] if outbound is None else outbound,
        "binding_representation": binding_representation,
        "target_resume_material": {"hash": raw_id},
        "source_revision_id": None,
        "page_token": "bindingpagetoken0000000000000000",
        "cover_state": "BOUND_EXACT" if cover_text is not None else "N/A",
        "cover_sha256": _fingerprint(cover_text) if cover_text is not None else None,
        "cover_required": effective_cover_required,
        "submit_control_count": 1,
        "pre_server_state_identity": identity,
        "proof_server_state_identity": identity,
        "server_state": state or _server_state([raw_id]),
    }


def _bind(
    monkeypatch: pytest.MonkeyPatch,
    *,
    raw_id: str = "resume_target_01",
    submission_id: str = "SUB-1000",
    cover_text: str | None = None,
    cover_required: bool = False,
) -> tuple[ApplicationCoordinator, TargetBindingResult, str]:
    target = _fingerprint(raw_id)
    coordinator = ApplicationCoordinator(accepted_target_fingerprint=target)
    request_id = coordinator.begin_bind(
        url=VACANCY_URL,
        vacancy_id=VACANCY_ID,
        target_fingerprint=target,
        submission_id=submission_id,
        cover_text=cover_text,
        cover_required=cover_required,
    )
    assert coordinator.command()["action"] == "bind_target"
    coordinator.submit_result(
        _binding_payload(
            request_id,
            raw_id=raw_id,
            target=target,
            cover_text=cover_text,
            cover_required=cover_required or cover_text is not None,
        )
    )
    result = coordinator.wait_result(request_id, timeout_seconds=0.1)
    assert isinstance(result, TargetBindingResult)
    return coordinator, result, target


def test_only_verified_fork_target_is_armed() -> None:
    verified_fork = "sha256:" + ("1" * 64)
    _validate_fingerprint(
        verified_fork,
        accepted_target_fingerprint=verified_fork,
    )
    with pytest.raises(HHApplicationSurfaceError, match="APP_FORBIDDEN_RESUME_TARGET"):
        _validate_fingerprint(
            FORBIDDEN_E2E_FINGERPRINT,
            accepted_target_fingerprint=verified_fork,
        )
    with pytest.raises(HHApplicationSurfaceError, match="APP_LEGACY_SENT_RESUME_BLOCKED"):
        _validate_fingerprint(
            LEGACY_SENT_NONCANONICAL_FINGERPRINT,
            accepted_target_fingerprint=verified_fork,
        )
    with pytest.raises(HHApplicationSurfaceError, match="APP_VERIFIED_FORK_TARGET_REQUIRED"):
        _validate_fingerprint(verified_fork)
    with pytest.raises(HHApplicationSurfaceError, match="APP_TARGET_NOT_ACCEPTED"):
        _validate_fingerprint(
            "sha256:" + ("0" * 64),
            accepted_target_fingerprint=verified_fork,
        )


def test_binding_uses_raw_id_fingerprint(monkeypatch: pytest.MonkeyPatch) -> None:
    raw_target = "resume_target_01"
    other = "resume_other_01"
    target = _fingerprint(raw_target)
    coordinator = ApplicationCoordinator(accepted_target_fingerprint=target)
    request_id = coordinator.begin_bind(
        url=VACANCY_URL,
        vacancy_id=VACANCY_ID,
        target_fingerprint=target,
        submission_id="SUB-1001",
    )
    coordinator.command()
    coordinator.submit_result(
        _binding_payload(
            request_id,
            raw_id=raw_target,
            target=target,
            state=_server_state([raw_target, other]),
        )
    )
    result = coordinator.wait_result(request_id, timeout_seconds=0.1)
    assert isinstance(result, TargetBindingResult)
    assert result.bound_resume_id == raw_target


def test_zero_target_match_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    raw_target = "resume_target_01"
    target = _fingerprint(raw_target)
    coordinator = ApplicationCoordinator(accepted_target_fingerprint=target)
    request_id = coordinator.begin_bind(
        url=VACANCY_URL,
        vacancy_id=VACANCY_ID,
        target_fingerprint=target,
        submission_id="SUB-1002",
    )
    coordinator.command()
    payload = _binding_payload(
        request_id,
        raw_id=raw_target,
        target=target,
        state=_server_state(["resume_other_01"]),
    )
    with pytest.raises(HHApplicationSurfaceError, match="APP_TARGET_MATCH_COUNT_INVALID"):
        coordinator.submit_result(payload)


def test_multiple_target_matches_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    raw_target = "resume_target_01"
    other = "resume_other_01"
    target = _fingerprint(raw_target)
    original = surface._fingerprint

    def fake_fingerprint(value: str) -> str:
        if value in {raw_target, other}:
            return target
        return original(value)

    monkeypatch.setattr(surface, "_fingerprint", fake_fingerprint)
    coordinator = ApplicationCoordinator(accepted_target_fingerprint=target)
    request_id = coordinator.begin_bind(
        url=VACANCY_URL,
        vacancy_id=VACANCY_ID,
        target_fingerprint=target,
        submission_id="SUB-1003",
    )
    coordinator.command()
    payload = _binding_payload(
        request_id,
        raw_id=raw_target,
        target=target,
        state=_server_state([raw_target, other]),
    )
    with pytest.raises(HHApplicationSurfaceError, match="APP_TARGET_MATCH_COUNT_INVALID"):
        coordinator.submit_result(payload)


def _assert_binding_rejected(
    monkeypatch: pytest.MonkeyPatch,
    *,
    state: dict[str, object],
    expected: str,
    submission_id: str,
) -> None:
    raw_target = "resume_target_01"
    target = _fingerprint(raw_target)
    coordinator = ApplicationCoordinator(accepted_target_fingerprint=target)
    request_id = coordinator.begin_bind(
        url=VACANCY_URL,
        vacancy_id=VACANCY_ID,
        target_fingerprint=target,
        submission_id=submission_id,
    )
    coordinator.command()
    payload = _binding_payload(
        request_id,
        raw_id=raw_target,
        target=target,
        state=state,
    )
    with pytest.raises(HHApplicationSurfaceError, match=expected):
        coordinator.submit_result(payload)


def test_hidden_target_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    _assert_binding_rejected(
        monkeypatch,
        state=_server_state(["resume_target_01"], hidden=["resume_target_01"]),
        expected="APP_TARGET_HIDDEN",
        submission_id="SUB-1004",
    )


def test_response_impossible_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    _assert_binding_rejected(
        monkeypatch,
        state=_server_state(["resume_target_01"], impossible=True),
        expected="APP_RESPONSE_IMPOSSIBLE",
        submission_id="SUB-1005",
    )


def test_preused_target_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    _assert_binding_rejected(
        monkeypatch,
        state=_server_state(["resume_target_01"], used=["resume_target_01"]),
        expected="APP_TARGET_ALREADY_USED",
        submission_id="SUB-1050",
    )


def test_already_applied_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    _assert_binding_rejected(
        monkeypatch,
        state=_server_state(["resume_target_01"], applied=True),
        expected="APP_ALREADY_APPLIED",
        submission_id="SUB-1006",
    )


def test_binding_server_state_drift_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    raw_target = "resume_target_01"
    target = _fingerprint(raw_target)
    coordinator = ApplicationCoordinator(accepted_target_fingerprint=target)
    request_id = coordinator.begin_bind(
        url=VACANCY_URL,
        vacancy_id=VACANCY_ID,
        target_fingerprint=target,
        submission_id="SUB-1007",
    )
    coordinator.command()
    payload = _binding_payload(request_id, raw_id=raw_target, target=target)
    payload["proof_server_state_identity"] = "sha256:" + ("2" * 64)
    with pytest.raises(HHApplicationSurfaceError, match="APP_BINDING_STATE_DRIFT"):
        coordinator.submit_result(payload)


@pytest.mark.parametrize("outbound", [[], ["resume_target_01", "resume_other_01"]])
def test_exact_outbound_binding_required(
    monkeypatch: pytest.MonkeyPatch,
    outbound: list[str],
) -> None:
    raw_target = "resume_target_01"
    target = _fingerprint(raw_target)
    coordinator = ApplicationCoordinator(accepted_target_fingerprint=target)
    request_id = coordinator.begin_bind(
        url=VACANCY_URL,
        vacancy_id=VACANCY_ID,
        target_fingerprint=target,
        submission_id="SUB-1008",
    )
    coordinator.command()
    payload = _binding_payload(
        request_id,
        raw_id=raw_target,
        target=target,
        outbound=outbound,
    )
    with pytest.raises(HHApplicationSurfaceError, match="APP_OUTBOUND_BINDING_NOT_EXACT"):
        coordinator.submit_result(payload)


def _reconciliation_payload(
    request_id: int,
    binding: TargetBindingResult,
    *,
    state: str,
    applied: bool | None,
    target_used: bool | None,
) -> dict[str, object]:
    return {
        "request_id": request_id,
        "action": "reconciled",
        "state": state,
        "vacancy_id": binding.vacancy_id,
        "target_fingerprint": binding.target_fingerprint,
        "submission_id": binding.submission_id,
        "page_token": binding.page_token,
        "dispatch_attempted": True,
        "already_applied": applied,
        "target_used": target_used,
    }


def test_submit_requires_binding_proof() -> None:
    target = "sha256:" + ("1" * 64)
    coordinator = ApplicationCoordinator(accepted_target_fingerprint=target)
    with pytest.raises(HHApplicationSurfaceError, match="APP_SUBMIT_WITHOUT_BINDING_PROOF"):
        coordinator.begin_submit(
            url=VACANCY_URL,
            vacancy_id=VACANCY_ID,
            target_fingerprint=target,
            submission_id="SUB-1009",
            snapshot_reference=SNAPSHOT_REFERENCE,
        )


def test_submit_vacancy_drift_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    coordinator, binding, target = _bind(monkeypatch, submission_id="SUB-1010")
    with pytest.raises(HHApplicationSurfaceError, match="APP_SUBMIT_VACANCY_DRIFT"):
        coordinator.begin_submit(
            url=OTHER_VACANCY_URL,
            vacancy_id=OTHER_VACANCY_ID,
            target_fingerprint=target,
            submission_id=binding.submission_id,
            snapshot_reference=SNAPSHOT_REFERENCE,
        )


def test_submit_target_drift_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    coordinator, binding, _target = _bind(monkeypatch, submission_id="SUB-1011")
    other_target = _fingerprint("resume_other_01")
    with pytest.raises(HHApplicationSurfaceError, match="APP_TARGET_NOT_ACCEPTED"):
        coordinator.begin_submit(
            url=VACANCY_URL,
            vacancy_id=VACANCY_ID,
            target_fingerprint=other_target,
            submission_id=binding.submission_id,
            snapshot_reference=SNAPSHOT_REFERENCE,
        )


def test_submit_cover_drift_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    coordinator, binding, target = _bind(
        monkeypatch,
        submission_id="SUB-1051",
        cover_text="accepted cover",
    )
    with pytest.raises(HHApplicationSurfaceError, match="APP_SUBMIT_COVER_DRIFT"):
        coordinator.begin_submit(
            url=VACANCY_URL,
            vacancy_id=VACANCY_ID,
            target_fingerprint=target,
            submission_id=binding.submission_id,
            snapshot_reference=SNAPSHOT_REFERENCE,
            cover_text="changed cover",
        )


def test_required_cover_is_bound_as_parent_intent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    coordinator, binding, target = _bind(
        monkeypatch,
        submission_id="SUB-1052",
        cover_text="Accepted required cover",
        cover_required=True,
    )
    assert binding.cover_required is True
    assert binding.cover_state == "BOUND_EXACT"
    request_id = coordinator.begin_submit(
        url=VACANCY_URL,
        vacancy_id=VACANCY_ID,
        target_fingerprint=target,
        submission_id=binding.submission_id,
        snapshot_reference=SNAPSHOT_REFERENCE,
        cover_text="Accepted required cover",
    )
    command = coordinator.command()
    assert command["request_id"] == request_id
    assert command["cover_required"] is True


def test_required_cover_missing_blocks_before_browser_dispatch() -> None:
    target = _fingerprint("resume_target_01")
    coordinator = ApplicationCoordinator(accepted_target_fingerprint=target)
    with pytest.raises(
        HHApplicationSurfaceError,
        match="ITEM_BLOCKED_REQUIRED_COVER_UNBINDABLE",
    ):
        coordinator.begin_bind(
            url=VACANCY_URL,
            vacancy_id=VACANCY_ID,
            target_fingerprint=target,
            submission_id="SUB-1053",
            cover_required=True,
        )


def test_same_submission_identity_cannot_dispatch_twice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    coordinator, binding, target = _bind(monkeypatch, submission_id="SUB-1013")
    request_id = coordinator.begin_submit(
        url=VACANCY_URL,
        vacancy_id=VACANCY_ID,
        target_fingerprint=target,
        submission_id=binding.submission_id,
        snapshot_reference=SNAPSHOT_REFERENCE,
    )
    assert coordinator.command()["action"] == "submit_once"
    coordinator.submit_result(
        _reconciliation_payload(
            request_id,
            binding,
            state="SUBMISSION_STATE_AMBIGUOUS",
            applied=False,
            target_used=False,
        )
    )
    result = coordinator.wait_result(request_id, timeout_seconds=0.1)
    assert isinstance(result, SubmissionReconciliationResult)
    assert result.state == "SUBMISSION_STATE_AMBIGUOUS"

    with pytest.raises(HHApplicationSurfaceError, match="APP_SUBMISSION_ALREADY_DISPATCHED"):
        coordinator.begin_submit(
            url=VACANCY_URL,
            vacancy_id=VACANCY_ID,
            target_fingerprint=target,
            submission_id=binding.submission_id,
            snapshot_reference=SNAPSHOT_REFERENCE,
        )


def test_timeout_never_rearms_submission(monkeypatch: pytest.MonkeyPatch) -> None:
    coordinator, binding, target = _bind(monkeypatch, submission_id="SUB-1014")
    request_id = coordinator.begin_submit(
        url=VACANCY_URL,
        vacancy_id=VACANCY_ID,
        target_fingerprint=target,
        submission_id=binding.submission_id,
        snapshot_reference=SNAPSHOT_REFERENCE,
    )
    coordinator.command()
    with pytest.raises(HHApplicationSurfaceError, match="APP_RESULT_TIMEOUT"):
        coordinator.wait_result(request_id, timeout_seconds=0.001)

    with pytest.raises(HHApplicationSurfaceError, match="APP_SUBMISSION_ALREADY_DISPATCHED"):
        coordinator.begin_submit(
            url=VACANCY_URL,
            vacancy_id=VACANCY_ID,
            target_fingerprint=target,
            submission_id=binding.submission_id,
            snapshot_reference=SNAPSHOT_REFERENCE,
        )


def test_dispatch_alone_cannot_be_confirmed(monkeypatch: pytest.MonkeyPatch) -> None:
    coordinator, binding, target = _bind(monkeypatch, submission_id="SUB-1015")
    request_id = coordinator.begin_submit(
        url=VACANCY_URL,
        vacancy_id=VACANCY_ID,
        target_fingerprint=target,
        submission_id=binding.submission_id,
        snapshot_reference=SNAPSHOT_REFERENCE,
    )
    coordinator.command()
    payload = _reconciliation_payload(
        request_id,
        binding,
        state="SUBMITTED_CONFIRMED",
        applied=False,
        target_used=False,
    )
    with pytest.raises(HHApplicationSurfaceError, match="APP_SUBMISSION_CONFIRMATION_UNPROVEN"):
        coordinator.submit_result(payload)


def _extension_source(name: str) -> str:
    path = (
        Path(__file__).resolve().parents[2]
        / "hh_retrieval"
        / "browser_extension"
        / "phase15_native"
        / name
    )
    return path.read_text(encoding="utf-8")


def test_browser_selection_is_fingerprint_based_not_title() -> None:
    content = _extension_source("application_content.js")
    assert "sha256Ref(entry.raw_id)" in content
    assert "requireAcceptedTargetFingerprint" in content
    assert LEGACY_SENT_NONCANONICAL_FINGERPRINT in content
    assert "APP_LEGACY_SENT_RESUME_BLOCKED" in content
    assert FORBIDDEN_E2E_FINGERPRINT in content
    selection_start = content.index("async function requireExactTarget")
    selection_end = content.index("async function bindTarget", selection_start)
    assert "Delivery Manager" not in content[selection_start:selection_end]
    assert "APP_OUTBOUND_BINDING_NOT_EXACT" in content


def test_browser_submit_path_has_one_dispatch_and_fresh_reconciliation() -> None:
    wake = _extension_source("application_wake.js")
    start = wake.index("async function submitCommand")
    end = wake.index("async function reportResult", start)
    segment = wake[start:end]
    assert segment.count("tabsSendMessage(") == 1
    assert "for (" not in segment
    assert segment.index("binding.dispatched = true") < segment.index("tabsSendMessage(")
    assert "reconcileAfterDispatch(binding)" in segment
    assert "freshReconciliationRead" in wake
    assert "SUBMISSION_STATE_AMBIGUOUS" in wake


def test_challenge_and_rate_limit_signals_fail_closed() -> None:
    content = _extension_source("application_content.js")
    wake = _extension_source("application_wake.js")
    assert "APP_FORM_CHALLENGE" in content
    assert "captcha" in content
    assert "too many requests" in content
    assert "APP_SESSION_CHALLENGE" in wake
    assert "never retried" in wake


def test_no_profile_or_visibility_mutation_surface_added() -> None:
    combined = (
        _extension_source("application_content.js")
        + "\n"
        + _extension_source("application_wake.js")
    )
    assert "jsos-issue119-mutate" not in combined
    assert "/resume/edit/" not in combined
    assert "profile-layout-save-button" not in combined
    assert "resume-partial-edit-save" not in combined
    assert "chrome.scripting" not in combined


def test_stateful_binding_representation_is_accepted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw_target = "resume_target_01"
    target = _fingerprint(raw_target)
    coordinator = ApplicationCoordinator(accepted_target_fingerprint=target)
    request_id = coordinator.begin_bind(
        url=VACANCY_URL,
        vacancy_id=VACANCY_ID,
        target_fingerprint=target,
        submission_id="SUB-1090",
    )
    coordinator.command()
    coordinator.submit_result(
        _binding_payload(
            request_id,
            raw_id=raw_target,
            target=target,
            binding_representation="EXACT_ID_STATEFUL_COMPONENT_CONTROL",
        )
    )
    result = coordinator.wait_result(request_id, timeout_seconds=0.1)
    assert isinstance(result, TargetBindingResult)
    assert result.binding_representation == "EXACT_ID_STATEFUL_COMPONENT_CONTROL"
    assert (
        result.safe_summary()["binding_representation"]
        == "EXACT_ID_STATEFUL_COMPONENT_CONTROL"
    )


def test_missing_binding_representation_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw_target = "resume_target_01"
    target = _fingerprint(raw_target)
    coordinator = ApplicationCoordinator(accepted_target_fingerprint=target)
    request_id = coordinator.begin_bind(
        url=VACANCY_URL,
        vacancy_id=VACANCY_ID,
        target_fingerprint=target,
        submission_id="SUB-1091",
    )
    coordinator.command()
    payload = _binding_payload(request_id, raw_id=raw_target, target=target)
    payload.pop("binding_representation")
    with pytest.raises(
        HHApplicationSurfaceError, match="APP_BINDING_REPRESENTATION_INVALID"
    ):
        coordinator.submit_result(payload)


def test_stateful_bridge_adversarial_contract() -> None:
    node = shutil.which("node")
    assert node is not None, "Node is required for the live extension contract."
    test_file = Path(__file__).with_name("application_state_bridge_contract.test.js")
    completed = subprocess.run(
        [node, str(test_file)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "application_state_bridge contract PASS" in completed.stdout


def test_stateful_driver_uses_mutable_outbound_proof_not_initial_state_alone() -> None:
    content = _extension_source("application_content.js")
    bridge = _extension_source("application_state_bridge.js")
    manifest = _extension_source("manifest.json")

    prove_start = content.index("async function proveExactOutbound")
    prove_end = content.index("function exactCoverControls", prove_start)
    prove_segment = content[prove_start:prove_end]

    assert 'statefulBridgeRequest("prove", targetFingerprint)' in prove_segment
    assert "parseInitialApplicationState" not in prove_segment
    assert "selectedResumeId" in bridge
    assert "selected_target" in bridge
    assert "target_control_state" in bridge
    assert '"world": "MAIN"' in manifest
    assert '"application_state_bridge.js"' in manifest


def test_direct_control_path_is_preserved_and_stateful_is_not_title_based() -> None:
    content = _extension_source("application_content.js")
    bridge = _extension_source("application_state_bridge.js")

    assert "exactResumeDrivers(target)" in content
    assert '"DIRECT_EXACT_CONTROL"' in content
    assert '"EXACT_ID_STATEFUL_COMPONENT_CONTROL"' in content
    assert "appStateDecision" in bridge
    assert "ownIds.length !== 1" in bridge
    assert "Delivery Manager" not in bridge
    assert "innerText" not in bridge
    # The title element locates a React owner; its displayed text is not identity.
    selected_reader = bridge.split("function appStateSelectedIds(entries)", 1)[1]
    selected_reader = selected_reader.split("function appStateLegacySelectedIds", 1)[0]
    assert "textContent" not in selected_reader
    assert "contextText" not in bridge

    node = shutil.which("node")
    assert node is not None, "Node is required for the live extension contract."
    fixture = Path(__file__).with_name("native_current_selection.test.js")
    script = fixture.read_text(encoding="utf-8") + r"""
summary({});
state.titles[0].textContent = "synthetic-B";
rejected();
summary({resume:{hash:"synthetic-B"}});
state.titles[0].textContent = "synthetic-A";
selected("synthetic-B");
"""
    completed = subprocess.run(
        [node, "-"], input=script, cwd=fixture.parent,
        check=False, capture_output=True, text=True, timeout=15,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


def test_chooser_open_requires_unchanged_mutable_selection_state() -> None:
    content = _extension_source("application_content.js")
    bind_start = content.index("async function bindExactResumeControl")
    bind_end = content.index("function selectExactResumeDriver", bind_start)
    bind_segment = content[bind_start:bind_end]

    assert 'statefulBridgeRequest("observe", targetFingerprint)' in bind_segment
    assert "selected_state_ref" in bind_segment
    assert "APP_RESUME_CHOOSER_BINDING_DRIFT" in bind_segment
    assert bind_segment.index("chooser.click()") < bind_segment.index(
        'statefulBridgeRequest("select", targetFingerprint)'
    )



def test_inspect_returns_exact_vacancy_title_from_server_state() -> None:
    coordinator = ApplicationCoordinator()
    request_id = coordinator.begin_inspect(url=VACANCY_URL, vacancy_id=VACANCY_ID)
    assert coordinator.command()["action"] == "inspect_form"
    state = _server_state(["resume_target_01"])
    state["vacancy_title"] = "Руководитель ит-проектов (реферальная программа)"
    coordinator.submit_result(
        {
            "request_id": request_id,
            "action": "inspected",
            "state": "FORM_INSPECTED",
            "vacancy_id": VACANCY_ID,
            "candidate_resume_ids": ["resume_target_01"],
            "selected_resume_ids": ["resume_target_01"],
            "candidate_resume_labels": ["Delivery Manager"],
            "cover_control_count": 1,
            "submit_control_count": 1,
            "qa_tokens": [],
            "visibility_warning_text": None,
            "server_state": state,
        }
    )
    result = coordinator.wait_result(request_id, timeout_seconds=0.1)
    assert isinstance(result, surface.ApplicationInspectResult)
    assert result.vacancy_title == "Руководитель ит-проектов (реферальная программа)"
    assert result.safe_summary()["vacancy_title"] == result.vacancy_title


def test_submit_rejects_historical_v1_snapshot_after_issue130(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    coordinator, binding, target = _bind(monkeypatch, submission_id="SUB-1092")
    historical_v1 = (
        "resume-snapshot:v1:OPP-0129:RSNAP-"
        + ("a" * 64)
        + ":sha256:"
        + ("b" * 64)
    )
    with pytest.raises(HHApplicationSurfaceError, match="APP_SNAPSHOT_REFERENCE_INVALID"):
        coordinator.begin_submit(
            url=VACANCY_URL,
            vacancy_id=VACANCY_ID,
            target_fingerprint=target,
            submission_id=binding.submission_id,
            snapshot_reference=historical_v1,
        )



def test_coordinator_requires_explicit_verified_fork_when_no_legacy_test_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = "sha256:" + ("1" * 64)
    coordinator = ApplicationCoordinator()
    with pytest.raises(
        HHApplicationSurfaceError,
        match="APP_VERIFIED_FORK_TARGET_REQUIRED",
    ):
        coordinator.begin_bind(
            url=VACANCY_URL,
            vacancy_id=VACANCY_ID,
            target_fingerprint=target,
            submission_id="SUB-1093",
        )

    configured = ApplicationCoordinator(accepted_target_fingerprint=target)
    request_id = configured.begin_bind(
        url=VACANCY_URL,
        vacancy_id=VACANCY_ID,
        target_fingerprint=target,
        submission_id="SUB-1094",
    )
    assert request_id == 1



def test_resume_create_inspect_command_is_read_only_and_vacancy_free() -> None:
    coordinator = ApplicationCoordinator()
    request_id = coordinator.begin_resume_create_inspect()
    command = coordinator.command()
    assert command["request_id"] == request_id
    assert command["action"] == "inspect_resume_create"
    assert command["url"] == surface.RESUME_CREATE_URL
    assert "vacancy_id" not in command
    assert "submission_id" not in command
    assert "target_fingerprint" not in command


def test_resume_create_inspect_result_is_structural_only() -> None:
    coordinator = ApplicationCoordinator()
    request_id = coordinator.begin_resume_create_inspect()
    coordinator.command()
    coordinator.submit_result(
        {
            "request_id": request_id,
            "action": "resume_create_inspected",
            "state": "RESUME_CREATE_INSPECTED",
            "route": "/applicant/resumes/new",
            "navigation_query_mode": "CANONICAL_NO_QUERY",
            "navigation_query_keys": [],
            "form_count": 1,
            "forms": [{"method": "POST", "action": "/applicant/resumes/new"}],
            "control_names": ["title", "about"],
            "relevant_data_qa_tokens": ["resume-title", "resume-about", "resume-save"],
            "all_data_qa_tokens": ["resume-title", "resume-about", "resume-save"],
            "headings": ["Создание резюме"],
            "interactive_controls": [],
            "validation_messages": ["У вас уже существует резюме с такой должностью"],
        }
    )
    result = coordinator.wait_result(request_id, timeout_seconds=0.1)
    assert isinstance(result, surface.ResumeCreateInspectResult)
    summary = result.safe_summary()
    assert summary["route"] == "/applicant/resumes/new"
    assert summary["navigation_query_mode"] == "CANONICAL_NO_QUERY"
    assert summary["navigation_query_keys"] == []
    assert summary["control_names"] == ["title", "about"]
    assert summary["relevant_data_qa_tokens"] == [
        "resume-title",
        "resume-about",
        "resume-save",
    ]
    assert summary["all_data_qa_tokens"] == [
        "resume-title",
        "resume-about",
        "resume-save",
    ]
    assert summary["headings"] == ["Создание резюме"]

    assert summary["validation_messages"] == ["У вас уже существует резюме с такой должностью"]


def test_resume_create_inspect_preserves_sanitized_interactive_controls() -> None:
    coordinator = ApplicationCoordinator()
    request_id = coordinator.begin_resume_create_inspect()
    coordinator.command()
    coordinator.submit_result(
        {
            "request_id": request_id,
            "action": "resume_create_inspected",
            "state": "RESUME_CREATE_INSPECTED",
            "route": "/profile/resume/professional_role",
            "navigation_query_mode": "EXACT_TRACKING_QUERY",
            "navigation_query_keys": ["hhtmFrom", "hhtmFromLabel"],
            "form_count": 0,
            "forms": [],
            "control_names": [],
            "relevant_data_qa_tokens": [],
            "all_data_qa_tokens": ["bloko-tree-selector-popup-search"],
            "headings": ["Выберите профессиональную роль"],
            "interactive_controls": [
                {
                    "tag": "input",
                    "role": "combobox",
                    "type": "text",
                    "data_qa": "bloko-tree-selector-popup-search",
                    "name": None,
                    "id": None,
                    "aria_label": "Поиск",
                    "placeholder": "Профессиональная роль",
                    "text": None,
                    "href_path": None,
                    "href_query_keys": [],
                }
            ],
        }
    )
    result = coordinator.wait_result(request_id, timeout_seconds=0.1)
    assert isinstance(result, surface.ResumeCreateInspectResult)
    summary = result.safe_summary()
    assert summary["headings"] == ["Выберите профессиональную роль"]
    assert summary["interactive_control_count"] == 1
    assert summary["interactive_controls"][0]["role"] == "combobox"
    assert summary["interactive_controls"][0]["placeholder"] == "Профессиональная роль"


def test_resume_create_target_fails_closed_on_query_drift() -> None:
    coordinator = ApplicationCoordinator()
    with pytest.raises(
        HHApplicationSurfaceError,
        match="APP_RESUME_CREATE_TARGET_OUTSIDE_BOUNDARY",
    ):
        coordinator.begin_resume_create_inspect(
            url="https://hh.ru/applicant/resumes/new?hhtmFrom=wrong"
        )


def test_resume_create_extension_path_is_read_only() -> None:
    wake = _extension_source("application_wake.js")
    content = _extension_source("application_content.js")
    assert 'command.action === "inspect_resume_create"' in wake
    assert 'type: "jsos-resume-create-inspect"' in wake
    assert 'message.type === "jsos-resume-create-inspect"' in content
    start = content.index("function inspectResumeCreate()")
    end = content.index("async function openProfessionalRoleChooser()", start)
    segment = content[start:end]
    assert ".click()" not in segment
    assert ".value =" not in segment
    assert "dispatchEvent" not in segment
    assert "fetch(" not in segment



def test_application_extension_does_not_request_debugger_permission() -> None:
    manifest = _extension_source("manifest.json")
    assert '"webRequest"' in manifest
    assert '"debugger"' not in manifest


def test_application_extension_javascript_parses() -> None:
    node = shutil.which("node")
    assert node is not None, "Node is required for the live extension contract."
    for name in ("application_wake.js", "application_content.js"):
        path = (
            Path(__file__).resolve().parents[2]
            / "hh_retrieval"
            / "browser_extension"
            / "phase15_native"
            / name
        )
        completed = subprocess.run(
            [node, "--check", str(path)],
            check=False,
            capture_output=True,
            text=True,
        )
        assert completed.returncode == 0, name + "\n" + completed.stdout + completed.stderr



def test_application_runtime_is_reused_across_read_only_inspections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    instance = object.__new__(surface.BrowserNativeApplicationSurface)
    instance._extension_id = None
    launches: list[int] = []

    def _fake_launch(self: surface.BrowserNativeApplicationSurface) -> None:
        launches.append(1)
        self._extension_id = "extension-id"

    monkeypatch.setattr(
        surface.BrowserNativeApplicationSurface,
        "_launch_runtime",
        _fake_launch,
    )
    instance._ensure_runtime()
    instance._ensure_runtime()
    assert launches == [1]


def test_resume_create_timeout_is_action_specific() -> None:
    class _TimeoutCoordinator:
        def begin_resume_create_inspect(self, *, url: str) -> int:
            assert url == surface.RESUME_CREATE_URL
            return 1

        def wait_result(self, request_id: int, *, timeout_seconds: float) -> object:
            assert request_id == 1
            assert timeout_seconds == 0.1
            raise HHApplicationSurfaceError("APP_RESULT_TIMEOUT")

    instance = object.__new__(surface.BrowserNativeApplicationSurface)
    instance._started = True
    instance._timeout = 0.1
    instance._coordinator = _TimeoutCoordinator()
    instance._extension_id = "extension-id"

    with pytest.raises(
        HHApplicationSurfaceError,
        match="APP_RESUME_CREATE_RESULT_TIMEOUT",
    ):
        instance.inspect_resume_create()



def test_resume_create_role_selection_timeout_is_action_specific() -> None:
    class _TimeoutCoordinator:
        def begin_resume_create_role_selection_preview(
            self, *, query: str, url: str
        ) -> int:
            assert query == "Delivery Manager"
            assert url == surface.RESUME_CREATE_URL
            return 1

        def wait_result(self, request_id: int, *, timeout_seconds: float) -> object:
            assert request_id == 1
            assert timeout_seconds == 0.1
            raise HHApplicationSurfaceError("APP_RESULT_TIMEOUT")

    instance = object.__new__(surface.BrowserNativeApplicationSurface)
    instance._started = True
    instance._timeout = 0.1
    instance._coordinator = _TimeoutCoordinator()
    instance._extension_id = "extension-id"

    with pytest.raises(
        HHApplicationSurfaceError,
        match="APP_RESUME_CREATE_ROLE_SELECTION_RESULT_TIMEOUT",
    ):
        instance.inspect_resume_create_role_selection_preview(
            query="Delivery Manager"
        )


def test_resume_create_query_variant_is_sanitized_not_blocked() -> None:
    coordinator = ApplicationCoordinator()
    request_id = coordinator.begin_resume_create_inspect()
    coordinator.command()
    coordinator.submit_result(
        {
            "request_id": request_id,
            "action": "resume_create_inspected",
            "state": "RESUME_CREATE_INSPECTED",
            "route": "/applicant/resumes/new",
            "navigation_query_mode": "CANONICAL_QUERY_VARIANT",
            "navigation_query_keys": ["from", "hhtmFrom"],
            "form_count": 1,
            "forms": [{"method": "POST", "action": "/applicant/resumes/new"}],
            "control_names": ["title"],
            "relevant_data_qa_tokens": ["resume-title"],
            "all_data_qa_tokens": ["resume-title"],
            "headings": ["Создание резюме"],
            "interactive_controls": [],
        }
    )
    result = coordinator.wait_result(request_id, timeout_seconds=0.1)
    assert isinstance(result, surface.ResumeCreateInspectResult)
    assert result.navigation_query_mode == "CANONICAL_QUERY_VARIANT"
    assert result.navigation_query_keys == ("from", "hhtmFrom")



def test_resume_create_navigation_drift_is_preserved_as_sanitized_evidence() -> None:
    coordinator = ApplicationCoordinator()
    request_id = coordinator.begin_resume_create_inspect()
    coordinator.command()
    coordinator.submit_result(
        {
            "request_id": request_id,
            "action": "resume_create_navigation_observed",
            "state": "RESUME_CREATE_NAVIGATION_OBSERVED",
            "route": "/applicant/profile",
            "navigation_query_keys": ["from"],
        }
    )
    result = coordinator.wait_result(request_id, timeout_seconds=0.1)
    assert isinstance(result, surface.ResumeCreateNavigationResult)
    assert result.route == "/applicant/profile"
    assert result.navigation_query_keys == ("from",)



def test_resume_create_inspect_accepts_observed_professional_role_landing() -> None:
    coordinator = ApplicationCoordinator()
    request_id = coordinator.begin_resume_create_inspect()
    coordinator.command()
    coordinator.submit_result(
        {
            "request_id": request_id,
            "action": "resume_create_inspected",
            "state": "RESUME_CREATE_INSPECTED",
            "route": "/profile/resume/professional_role",
            "navigation_query_mode": "EXACT_TRACKING_QUERY",
            "navigation_query_keys": ["hhtmFrom", "hhtmFromLabel"],
            "form_count": 1,
            "forms": [{"method": "POST", "action": "SELF"}],
            "control_names": ["professional_role"],
            "relevant_data_qa_tokens": ["resume-professional-role"],
            "all_data_qa_tokens": ["resume-professional-role"],
            "headings": ["Профессиональная роль"],
            "interactive_controls": [],
        }
    )
    result = coordinator.wait_result(request_id, timeout_seconds=0.1)
    assert isinstance(result, surface.ResumeCreateInspectResult)
    assert result.route == "/profile/resume/professional_role"
    assert result.navigation_query_keys == ("hhtmFrom", "hhtmFromLabel")


def test_extension_create_probe_allows_only_observed_create_routes() -> None:
    wake = _extension_source("application_wake.js")
    content = _extension_source("application_content.js")
    assert 'path === "/applicant/resumes/new"' in wake
    assert 'path === "/profile/resume/professional_role"' in wake
    assert '["/applicant/resumes/new", "/profile/resume/professional_role"]' in content



def test_resume_create_role_chooser_command_is_bounded_and_submission_free() -> None:
    coordinator = ApplicationCoordinator()
    request_id = coordinator.begin_resume_create_role_chooser()
    command = coordinator.command()
    assert command["request_id"] == request_id
    assert command["action"] == "inspect_resume_create_role_chooser"
    assert command["url"] == surface.RESUME_CREATE_URL
    assert "vacancy_id" not in command
    assert "submission_id" not in command
    assert "target_fingerprint" not in command
    assert "snapshot_reference" not in command


def test_resume_create_role_chooser_result_preserves_non_get_observation() -> None:
    coordinator = ApplicationCoordinator()
    request_id = coordinator.begin_resume_create_role_chooser()
    coordinator.command()
    coordinator.submit_result(
        {
            "request_id": request_id,
            "action": "resume_create_role_chooser_inspected",
            "state": "RESUME_CREATE_ROLE_CHOOSER_INSPECTED",
            "route": "/profile/resume/professional_role",
            "navigation_query_keys": ["hhtmFrom", "hhtmFromLabel"],
            "headings": ["Выберите профессиональную роль"],
            "all_data_qa_tokens": ["resume-professional-role-search"],
            "interactive_controls": [
                {
                    "tag": "input",
                    "role": "combobox",
                    "type": "text",
                    "data_qa": "resume-professional-role-search",
                    "name": None,
                    "id": None,
                    "aria_label": "Поиск",
                    "placeholder": "Профессиональная роль",
                    "text": None,
                    "href_path": None,
                    "href_query_keys": [],
                }
            ],
            "non_get_requests": [
                {"method": "POST", "path": "/track", "query_keys": []}
            ],
        }
    )
    result = coordinator.wait_result(request_id, timeout_seconds=0.1)
    assert isinstance(result, surface.ResumeCreateRoleChooserResult)
    assert result.non_get_requests == (
        {"method": "POST", "path": "/track", "query_keys": []},
    )
    summary = result.safe_summary()
    assert summary["non_get_request_count"] == 1
    assert summary["interactive_control_count"] == 1


def test_resume_create_role_chooser_click_is_exact_and_never_saves_or_submits() -> None:
    content = _extension_source("application_content.js")
    start = content.index("async function openProfessionalRoleChooser()")
    end = content.index("function setNativeTextValue", start)
    segment = content[start:end]
    assert '[data-qa="resume-profile-card-select-job"][role="button"]' in segment
    assert "controls.length !== 1" in segment
    assert segment.count(".click()") == 1
    assert "resume-partial-edit-save" not in segment
    assert "profile-layout-save-button" not in segment
    assert "vacancy-response-submit" not in segment
    assert "fetch(" not in segment


def test_resume_create_role_chooser_observes_non_get_requests_without_body_capture() -> None:
    wake = _extension_source("application_wake.js")
    start = wake.index("function observeNonGetRequests")
    end = wake.index("async function inspectResumeCreateContent", start)
    segment = wake[start:end]
    assert "chrome.webRequest.onBeforeRequest" in segment
    assert '["POST", "PUT", "PATCH", "DELETE"]' in segment
    assert "requestBody" not in segment
    assert "details.url" in segment
    assert "query_keys" in segment



def test_resume_create_role_queries_command_is_bounded_and_submission_free() -> None:
    coordinator = ApplicationCoordinator()
    queries = ("Delivery Manager", "Менеджер проектов")
    request_id = coordinator.begin_resume_create_role_queries(queries=queries)
    command = coordinator.command()
    assert command["request_id"] == request_id
    assert command["action"] == "inspect_resume_create_role_queries"
    assert command["role_queries"] == list(queries)
    assert "vacancy_id" not in command
    assert "submission_id" not in command
    assert "target_fingerprint" not in command
    assert "snapshot_reference" not in command


def test_resume_create_role_queries_result_is_structural_only() -> None:
    coordinator = ApplicationCoordinator()
    queries = ("Delivery Manager", "Менеджер проектов")
    request_id = coordinator.begin_resume_create_role_queries(queries=queries)
    coordinator.command()
    coordinator.submit_result(
        {
            "request_id": request_id,
            "action": "resume_create_role_queries_inspected",
            "state": "RESUME_CREATE_ROLE_QUERIES_INSPECTED",
            "route": "/profile/resume/professional_role",
            "query_results": [
                {
                    "query": "Delivery Manager",
                    "all_data_qa_tokens": ["resume-profile-position-input"],
                    "interactive_controls": [],
                },
                {
                    "query": "Менеджер проектов",
                    "all_data_qa_tokens": ["resume-profile-position-input"],
                    "interactive_controls": [],
                },
            ],
            "non_get_requests": [
                {
                    "method": "POST",
                    "path": "/anatskytics",
                    "query_keys": ["event", "resumeHash"],
                }
            ],
        }
    )
    result = coordinator.wait_result(request_id, timeout_seconds=0.1)
    assert isinstance(result, surface.ResumeCreateRoleQueriesResult)
    assert [item["query"] for item in result.query_results] == list(queries)
    assert result.non_get_requests[0]["path"] == "/anatskytics"


def test_resume_create_role_queries_reject_duplicates() -> None:
    coordinator = ApplicationCoordinator()
    with pytest.raises(
        HHApplicationSurfaceError,
        match="APP_RESUME_CREATE_ROLE_QUERIES_INVALID",
    ):
        coordinator.begin_resume_create_role_queries(
            queries=("Delivery Manager", "Delivery Manager")
        )


def test_role_query_probe_never_selects_role_or_saves_resume() -> None:
    content = _extension_source("application_content.js")
    start = content.index("async function probeProfessionalRoleQueries")
    end = content.index("async function probeProfessionalRoleSingleQuery", start)
    segment = content[start:end]
    assert "openProfessionalRoleChooser()" in segment
    assert "setNativeTextValue(control, query)" in segment
    assert 'setNativeTextValue(control, "")' in segment
    assert ".click()" not in segment
    assert "resume-profile-next-screen" not in segment
    assert "resume-partial-edit-save" not in segment
    assert "profile-layout-save-button" not in segment
    assert "vacancy-response-submit" not in segment
    assert "fetch(" not in segment


def test_role_query_command_observes_non_get_requests_without_request_body() -> None:
    wake = _extension_source("application_wake.js")
    start = wake.index("async function inspectResumeCreateRoleQueriesCommand")
    end = wake.index("function validateBindCommand", start)
    segment = wake[start:end]
    assert 'type: "jsos-resume-create-probe-role-queries"' in segment
    assert "observeNonGetRequests(tabId)" in segment
    assert "requestBody" not in segment



def test_resume_create_role_selection_preview_command_is_bounded_and_submission_free() -> None:
    coordinator = ApplicationCoordinator()
    request_id = coordinator.begin_resume_create_role_selection_preview(
        query="Delivery Manager"
    )
    command = coordinator.command()
    assert command["request_id"] == request_id
    assert command["action"] == "inspect_resume_create_role_selection_preview"
    assert command["role_queries"] == ["Delivery Manager"]
    assert "vacancy_id" not in command
    assert "submission_id" not in command
    assert "target_fingerprint" not in command
    assert "snapshot_reference" not in command


def test_resume_create_role_selection_preview_result_preserves_phased_non_get() -> None:
    coordinator = ApplicationCoordinator()
    request_id = coordinator.begin_resume_create_role_selection_preview(
        query="Delivery Manager"
    )
    coordinator.command()
    coordinator.submit_result(
        {
            "request_id": request_id,
            "action": "resume_create_role_selection_previewed",
            "state": "RESUME_CREATE_ROLE_SELECTION_PREVIEWED",
            "route": "/profile/resume/professional_role",
            "query": "Delivery Manager",
            "exact_label_count": 1,
            "exact_match_count": 1,
            "selected_text": "Delivery Manager",
            "selected_radio_data_qa": "resume-profile-position-chip-popular",
            "selected_radio_checked": True,
            "next_screen_present": True,
            "next_screen_disabled": False,
            "next_control_tag": "button",
            "next_control_type": "button",
            "next_control_text": "Сохранить и продолжить",
            "next_control_form_present": False,
            "next_control_form_method": None,
            "next_control_form_action_path": None,
            "next_control_form_data_qa": None,
            "open_non_get_requests": [
                {
                    "method": "POST",
                    "path": "/anatskytics",
                    "query_keys": ["event"],
                }
            ],
            "query_non_get_requests": [
                {
                    "method": "POST",
                    "path": "/api/fl",
                    "query_keys": ["cfidsgib-w-hh", "u"],
                }
            ],
            "selection_non_get_requests": [],
            "network_observation_mode": "PHASED_PREVIEW",
        }
    )
    result = coordinator.wait_result(request_id, timeout_seconds=0.1)
    assert isinstance(result, surface.ResumeCreateRoleSelectionPreviewResult)
    assert result.selected_text == "Delivery Manager"
    assert result.selected_radio_checked is True
    assert result.next_screen_present is True
    assert result.query_non_get_requests[0]["path"] == "/api/fl"


def test_exact_role_selection_dispatch_acknowledges_before_click() -> None:
    content = _extension_source("application_content.js")
    start = content.index(
        'if (message.type === "jsos-resume-create-dispatch-exact-role-selection")'
    )
    end = content.index(
        'if (message.type === "jsos-resume-create-verify-exact-role-selection")',
        start,
    )
    segment = content[start:end]
    assert "roleSelectionDispatchEvidence(message.query)" in segment
    assert "sendResponse(" in segment
    assert "setTimeout(() => prepared.label.click(), 0)" in segment
    assert segment.index("sendResponse(") < segment.index(
        "setTimeout(() => prepared.label.click(), 0)"
    )
    assert "resume-profile-next-screen" not in segment
    assert "vacancy-response-submit" not in segment


def test_exact_role_selection_verify_never_clicks_next_or_submit() -> None:
    content = _extension_source("application_content.js")
    start = content.index("function inspectProfessionalRoleSelection")
    end = content.index(
        "async function probeRoleCategorySearchFromModal",
        start,
    )
    segment = content[start:end]
    assert "resume-profile-next-screen" in segment
    assert ".click()" not in segment
    assert "resume-partial-edit-save" not in segment
    assert "profile-layout-save-button" not in segment
    assert "vacancy-response-submit" not in segment
    assert "fetch(" not in segment


def test_role_selection_preview_command_is_bounded_by_stage() -> None:
    wake = _extension_source("application_wake.js")
    start = wake.index(
        "async function inspectResumeCreateRoleSelectionPreviewCommand"
    )
    end = wake.index("function validateBindCommand", start)
    segment = wake[start:end]
    assert 'type: "jsos-resume-create-open-professional-role"' in segment
    assert 'type: "jsos-resume-create-dispatch-role-query"' in segment
    assert 'type: "jsos-resume-create-inspect-role-query"' in segment
    assert 'type: "jsos-resume-create-dispatch-exact-role-selection"' in segment
    assert 'type: "jsos-resume-create-verify-exact-role-selection"' in segment
    assert "APP_RESUME_CREATE_ROLE_CHOOSER_CONTENT_TIMEOUT" in segment
    assert "APP_RESUME_CREATE_ROLE_QUERY_DISPATCH_TIMEOUT" in segment
    assert "APP_RESUME_CREATE_ROLE_QUERY_VERIFY_TIMEOUT" in segment
    assert "APP_RESUME_CREATE_ROLE_SELECTION_DISPATCH_TIMEOUT" in segment
    assert "APP_RESUME_CREATE_ROLE_SELECTION_VERIFY_TIMEOUT" in segment
    assert "observer.snapshot()" in segment
    assert "requestBody" not in segment



def test_role_query_exact_match_dedupes_visible_selectable_radio_identity() -> None:
    content = _extension_source("application_content.js")
    start = content.index("function exactRoleSelectableCandidates")
    end = content.index("async function probeProfessionalRoleSingleQuery", start)
    segment = content[start:end]
    assert "const seenRadios = new Set()" in segment
    assert "exactRoleLabels(query)" in segment
    assert "exactRoleRadioForLabel(label)" in segment
    assert "if (!visible(radio)) continue;" in segment
    assert "seenRadios.has(radio)" in segment
    assert "output.push({ label, radio })" in segment


def test_exact_role_candidate_filter_matches_visible_interactive_evidence() -> None:
    # Live issue130 evidence can expose duplicate exact labels while only one
    # radio is actually visible/selectable. The selection contract must follow
    # the visible control set, not raw label multiplicity.
    content = _extension_source("application_content.js")
    start = content.index("function exactRoleSelectableCandidates")
    end = content.index("async function probeProfessionalRoleSingleQuery", start)
    segment = content[start:end]
    assert "visible(radio)" in segment
    assert 'radio.type !== "radio"' in segment


def test_resume_create_role_selection_match_unproven_is_diagnostic_not_failure() -> None:
    coordinator = ApplicationCoordinator()
    request_id = coordinator.begin_resume_create_role_selection_preview(
        query="Delivery Manager"
    )
    coordinator.command()
    coordinator.submit_result(
        {
            "request_id": request_id,
            "action": "resume_create_role_selection_match_unproven",
            "state": "RESUME_CREATE_ROLE_SELECTION_MATCH_UNPROVEN",
            "route": "/profile/resume/professional_role",
            "query": "Delivery Manager",
            "exact_label_count": 2,
            "exact_match_count": 0,
            "all_data_qa_tokens": ["resume-profile-position-input"],
            "interactive_controls": [],
            "candidate_radio_data_qa": [],
            "network_observation_mode": "COMBINED_PREVIEW",
            "open_non_get_requests": [],
            "query_non_get_requests": [
                {
                    "method": "POST",
                    "path": "/api/fl",
                    "query_keys": ["cfidsgib-w-hh", "u"],
                }
            ],
            "selection_non_get_requests": [],
        }
    )
    result = coordinator.wait_result(request_id, timeout_seconds=0.1)
    assert isinstance(result, surface.ResumeCreateRoleSelectionMatchResult)
    assert result.exact_label_count == 2
    assert result.exact_match_count == 0
    assert result.query_non_get_requests[0]["path"] == "/api/fl"






def test_role_query_dispatch_acknowledges_before_input_rerender() -> None:
    content = _extension_source("application_content.js")
    start = content.index(
        'if (message.type === "jsos-resume-create-dispatch-role-query")'
    )
    end = content.index(
        'if (message.type === "jsos-resume-create-inspect-role-query")',
        start,
    )
    segment = content[start:end]
    assert "roleQueryDispatchEvidence(message.query)" in segment
    assert "sendResponse(" in segment
    assert "setTimeout(() => setNativeTextValue(prepared.control, message.query), 0)" in segment
    assert segment.index("sendResponse(") < segment.index(
        "setTimeout(() => setNativeTextValue(prepared.control, message.query), 0)"
    )


def test_role_query_inspection_is_synchronous_and_selection_free() -> None:
    content = _extension_source("application_content.js")
    start = content.index("function inspectProfessionalRoleQuery")
    end = content.index("function exactRoleLabels", start)
    segment = content[start:end]
    assert "exactRoleSelectableCandidates(query)" in segment
    assert "candidate_radio_data_qa" in segment
    assert ".click()" not in segment
    assert "fetch(" not in segment



def test_resume_create_role_commit_command_is_bounded_and_submission_free() -> None:
    coordinator = ApplicationCoordinator()
    request_id = coordinator.begin_resume_create_role_commit(
        query="Delivery Manager"
    )
    command = coordinator.command()
    assert command["request_id"] == request_id
    assert command["action"] == "commit_resume_create_role"
    assert command["role_queries"] == ["Delivery Manager"]
    assert "vacancy_id" not in command
    assert "submission_id" not in command
    assert "target_fingerprint" not in command
    assert "snapshot_reference" not in command


def test_resume_create_role_commit_result_preserves_next_wizard_surface() -> None:
    coordinator = ApplicationCoordinator()
    request_id = coordinator.begin_resume_create_role_commit(
        query="Delivery Manager"
    )
    coordinator.command()
    coordinator.submit_result(
        {
            "request_id": request_id,
            "action": "resume_create_role_committed",
            "state": "RESUME_CREATE_ROLE_COMMITTED",
            "query": "Delivery Manager",
            "selected_text": "Delivery Manager",
            "selected_radio_data_qa": "resume-profile-position-chip-popular",
            "previous_route": "/profile/resume/professional_role",
            "next_route": "/profile/resume/contact",
            "next_navigation_query_keys": [],
            "next_headings": ["Контактная информация"],
            "next_all_data_qa_tokens": ["resume-profile-screen_contact"],
            "next_interactive_controls": [],
            "open_non_get_requests": [],
            "query_non_get_requests": [
                {
                    "method": "POST",
                    "path": "/anatskytics",
                    "query_keys": ["event"],
                }
            ],
            "selection_non_get_requests": [],
            "commit_non_get_requests": [
                {
                    "method": "POST",
                    "path": "/profile/resume/save",
                    "query_keys": [],
                }
            ],
        }
    )
    result = coordinator.wait_result(request_id, timeout_seconds=0.1)
    assert isinstance(result, surface.ResumeCreateRoleCommitResult)
    assert result.query == "Delivery Manager"
    assert result.previous_route == "/profile/resume/professional_role"
    assert result.next_route == "/profile/resume/contact"
    assert result.next_headings == ("Контактная информация",)
    assert result.commit_non_get_requests[0]["path"] == "/profile/resume/save"


def test_role_commit_content_focuses_exact_role_radio_without_synthetic_click() -> None:
    content = _extension_source("application_content.js")
    start = content.index(
        'if (message.type === "jsos-resume-create-focus-exact-role-radio")'
    )
    end = content.index(
        'if (message.type === "jsos-resume-create-dispatch-exact-role-selection")',
        start,
    )
    segment = content[start:end]
    assert "focusExactProfessionalRoleRadio(message.query)" in segment
    assert "sendResponse(" in segment
    assert ".click()" not in segment
    assert "vacancy-response-submit" not in segment


def test_role_commit_content_focuses_exact_next_button_without_click() -> None:
    content = _extension_source("application_content.js")
    start = content.index(
        'if (message.type === "jsos-resume-create-focus-next-control")'
    )
    end = content.index(
        'if (message.type === "jsos-resume-create-inspect-wizard-page")',
        start,
    )
    segment = content[start:end]
    assert "focusNextControlAfterProfessionalRole(message.query)" in segment
    assert "sendResponse(" in segment
    assert ".click()" not in segment
    assert "vacancy-response-submit" not in segment


def test_role_commit_wake_uses_scoped_dom_actions_without_application_submit() -> None:
    wake = _extension_source("application_wake.js")
    start = wake.index("async function commitResumeCreateRoleCommand")
    end = wake.index("function validateBindCommand", start)
    segment = wake[start:end]
    assert 'type: "jsos-resume-create-focus-exact-role-radio"' in segment
    assert 'type: "jsos-resume-create-focus-next-control"' in segment
    assert segment.count("activateFocusedResumeControl(tabId)") == 2
    assert "APP_RESUME_CREATE_ROLE_RADIO_FOCUS_TIMEOUT" in segment
    assert "inspectResumeWizardPageWithRetry" in segment
    assert "commit_non_get_requests" in segment
    assert "jsos-application-submit-once" not in segment
    assert "vacancy-response-submit" not in segment
    assert "requestBody" not in segment


def test_role_commit_next_page_must_advance_from_professional_role() -> None:
    coordinator = ApplicationCoordinator()
    request_id = coordinator.begin_resume_create_role_commit(
        query="Delivery Manager"
    )
    coordinator.command()
    with pytest.raises(
        HHApplicationSurfaceError,
        match="APP_RESUME_CREATE_ROLE_COMMIT_ROUTE_INVALID",
    ):
        coordinator.submit_result(
            {
                "request_id": request_id,
                "action": "resume_create_role_committed",
                "state": "RESUME_CREATE_ROLE_COMMITTED",
                "query": "Delivery Manager",
                "selected_text": "Delivery Manager",
                "selected_radio_data_qa": "resume-profile-position-chip-popular",
                "previous_route": "/profile/resume/professional_role",
                "next_route": "/profile/resume/professional_role",
                "next_navigation_query_keys": [],
                "next_headings": [],
                "next_all_data_qa_tokens": [],
                "next_interactive_controls": [],
                "open_non_get_requests": [],
                "query_non_get_requests": [],
                "selection_non_get_requests": [],
                "commit_non_get_requests": [],
            }
        )



def test_focused_dom_activation_is_scoped_and_has_no_debugger() -> None:
    wake = _extension_source("application_wake.js")
    content = _extension_source("application_content.js")
    assert "chrome.debugger" not in wake
    assert "Input.dispatch" not in wake
    start = content.index('if (message.type === "jsos-resume-create-activate-focused-control")')
    end = content.index('if (message.type === "jsos-resume-create-start-role-commit-trace")', start)
    segment = content[start:end]
    assert "requireResumeCreateRoute()" in segment
    assert "exactRoleSelectableCandidates" in segment
    assert "inspectProfessionalRoleSelection" in segment
    assert "FOCUSED_CONTROL_UNSUPPORTED" in segment
    assert "control.click()" in segment
    assert "vacancy-response-submit" not in segment


def test_resume_create_role_commit_no_advance_preserves_trusted_event_trace() -> None:
    coordinator = ApplicationCoordinator()
    request_id = coordinator.begin_resume_create_role_commit(
        query="Delivery Manager"
    )
    coordinator.command()
    coordinator.submit_result(
        {
            "request_id": request_id,
            "action": "resume_create_role_commit_no_advance",
            "state": "RESUME_CREATE_ROLE_COMMIT_NO_ADVANCE",
            "query": "Delivery Manager",
            "selected_text": "Delivery Manager",
            "selected_radio_data_qa": "resume-profile-position-chip-popular",
            "previous_route": "/profile/resume/professional_role",
            "advance_error_code": "APP_RESUME_CREATE_WIZARD_ADVANCE_TIMEOUT",
            "event_trace": [
                {
                    "kind": "ROLE_CONTROL",
                    "type": "keydown",
                    "is_trusted": True,
                    "target_tag": "input",
                    "target_type": "radio",
                    "target_data_qa": "resume-profile-position-chip-popular",
                    "target_checked": False,
                    "key": " ",
                    "code": "Space",
                    "active_data_qa": "resume-profile-position-chip-popular",
                },
                {
                    "kind": "NEXT_BUTTON",
                    "type": "click",
                    "is_trusted": True,
                    "target_tag": "button",
                    "target_type": "button",
                    "target_data_qa": "resume-profile-next-screen",
                    "target_checked": None,
                    "key": None,
                    "code": None,
                    "active_data_qa": "resume-profile-next-screen",
                },
            ],
            "trace_role_checked": True,
            "trace_next_disabled": False,
            "category_probe_state": "RESUME_CREATE_ROLE_CATEGORY_SEARCHED",
            "category_query_results": [
                {
                    "query": "Менеджер проектов",
                    "all_data_qa_tokens": ["tree-selector-search-input"],
                    "interactive_controls": [],
                }
            ],
            "current_route": "/profile/resume/professional_role",
            "current_all_data_qa_tokens": ["resume-profile-next-screen"],
            "current_interactive_controls": [],
            "open_non_get_requests": [],
            "query_non_get_requests": [],
            "selection_non_get_requests": [],
            "commit_non_get_requests": [],
        }
    )
    result = coordinator.wait_result(request_id, timeout_seconds=0.1)
    assert isinstance(result, surface.ResumeCreateRoleCommitNoAdvanceResult)
    assert result.advance_error_code == "APP_RESUME_CREATE_WIZARD_ADVANCE_TIMEOUT"
    assert len(result.event_trace) == 2
    assert result.event_trace[0]["is_trusted"] is True
    assert result.event_trace[1]["kind"] == "NEXT_BUTTON"
    assert result.current_route == "/profile/resume/professional_role"


def test_role_commit_trace_is_bounded_to_role_and_next_controls() -> None:
    content = _extension_source("application_content.js")

    target_start = content.index("function roleCommitTraceTargetKind")
    target_end = content.index("function startResumeRoleCommitTrace", target_start)
    target_segment = content[target_start:target_end]
    assert '"ROLE_CONTROL"' in target_segment
    assert '"NEXT_BUTTON"' in target_segment
    assert 'resume-profile-next-screen' in target_segment
    assert "exactRoleSelectableCandidates(query)" in target_segment

    trace_start = content.index("function startResumeRoleCommitTrace")
    trace_end = content.index("function focusExactProfessionalRoleRadio", trace_start)
    trace_segment = content[trace_start:trace_end]
    assert "events.length >= 100" in trace_segment
    assert "roleCommitTraceTargetKind(target, query)" in trace_segment
    assert "event.isTrusted === true" in trace_segment
    assert "document.addEventListener(type, listener, true)" in trace_segment
    assert "document.removeEventListener(type, trace.listener, true)" in trace_segment


def test_role_commit_wake_returns_diagnostic_instead_of_throwing_on_no_advance() -> None:
    wake = _extension_source("application_wake.js")
    start = wake.index("async function commitResumeCreateRoleCommand")
    end = wake.index("function validateBindCommand", start)
    segment = wake[start:end]
    assert 'type: "jsos-resume-create-start-role-commit-trace"' in segment
    assert 'type: "jsos-resume-create-stop-role-commit-trace"' in segment
    assert '"resume_create_role_commit_no_advance"' in segment
    assert '"RESUME_CREATE_ROLE_COMMIT_NO_ADVANCE"' in segment
    assert "event_trace" in segment



def test_role_category_probe_enumerates_tree_without_selecting_or_submitting() -> None:
    content = _extension_source("application_content.js")
    start = content.index("async function probeRoleCategorySearchFromModal")
    end = content.index("async function commitObservedProjectCategory", start)
    segment = content[start:end]
    assert 'category-modal-submit' in segment
    assert 'tree-selector-search-input' in segment
    assert 'node.getAttribute("data-qa") === category.data_qa' in segment
    assert "await scan()" in segment
    assert "SCAN_INCOMPLETE" in segment
    assert "submitControls[0].click()" not in segment
    assert "vacancy-response-submit" not in segment


def test_no_advance_diagnostic_searches_role_categories_without_modal_submit() -> None:
    wake = _extension_source("application_wake.js")
    start = wake.index("async function commitResumeCreateRoleCommand")
    end = wake.index("function validateBindCommand", start)
    segment = wake[start:end]
    assert 'type: "jsos-resume-create-probe-role-category-search"' in segment
    assert '"category-modal-submit"' in segment
    assert '"tree-selector-search-input"' in segment
    assert "diagnosticPhaseRequests" in segment
    assert "category_probe_state" in segment
    assert "category_query_results" in segment
    assert "jsos-resume-create-submit-role-category" not in segment


def test_exact_category_commit_is_bound_to_proven_role_and_taxonomy() -> None:
    content = _extension_source("application_content.js")
    start = content.index("async function commitObservedProjectCategory")
    end = content.index("function focusNextControlAfterProfessionalRole", start)
    segment = content[start:end]
    assert 'query !== "Delivery Manager"' in segment
    assert "tree-selector-item-107" in segment
    assert "tree-selector-child-category-11" in segment
    assert "CATEGORY_SELECTION_UNPROVEN" in segment
    assert "saves[0].click()" in segment
    assert "vacancy-response-submit" not in segment
    wake = _extension_source("application_wake.js")
    assert "if (!proven) throw new Error" in wake



def test_issue130_canonical_title_is_unique_technical_metadata_not_master_title() -> None:
    wake = _extension_source("application_wake.js")
    issue = _extension_source("issue130_content.js")
    assert 'command.role_queries[0] !== "Delivery Manager — master"' in wake
    assert 'title !== "Delivery Manager — master"' in issue
    assert 'command.role_queries[0] !== "Delivery Manager"' not in wake
    assert 'title !== "Delivery Manager"' not in issue
    assert "vacancy-response-submit" not in issue


def test_issue130_opp0119_fork_surface_is_canonical_bound_and_exact_title_only() -> None:
    wake = _extension_source("application_wake.js")
    content = _extension_source("application_content.js")
    issue = _extension_source("issue130_content.js")
    assert "jsos-issue130-opp0119-fork-copy" in wake
    assert "jsos-issue130-opp0119-fork-copy" in content
    assert "sha256:12e92be4c77d63c0014ba88e6fd671915547403a994531538cf8e5be580bb86b" in content
    assert "jsos-issue130-opp0119-title" in wake
    assert "jsos-issue130-opp0119-title" in issue
    assert 'const exactTitle = "Руководитель ит-проектов (реферальная программа)"' in wake
    assert 'const exactTitle = "Руководитель ит-проектов (реферальная программа)"' in issue
    assert "vacancy-response-submit" not in issue


def test_issue130_opp0119_title_command_binds_url_hash_to_fork_fingerprint() -> None:
    raw_id = "forkABC123"
    fingerprint = _fingerprint(raw_id)
    coordinator = ApplicationCoordinator()
    request_id = coordinator._begin(
        action="write_issue130_opp0119_title",
        url=f"https://hh.ru/resume/edit/{raw_id}/position",
        vacancy_id=None,
        target_fingerprint=fingerprint,
        role_queries=("Руководитель ит-проектов (реферальная программа)",),
    )
    command = coordinator.command()
    assert command["request_id"] == request_id
    assert command["target_fingerprint"] == fingerprint
    assert command["role_queries"] == ["Руководитель ит-проектов (реферальная программа)"]

    with pytest.raises(HHApplicationSurfaceError, match="APP_OPP0119_TITLE_AUTHORITY_INVALID"):
        ApplicationCoordinator()._begin(
            action="write_issue130_opp0119_title",
            url=f"https://hh.ru/resume/edit/{raw_id}/position",
            vacancy_id=None,
            target_fingerprint=_fingerprint("differentFork"),
            role_queries=("Руководитель ит-проектов (реферальная программа)",),
        )
