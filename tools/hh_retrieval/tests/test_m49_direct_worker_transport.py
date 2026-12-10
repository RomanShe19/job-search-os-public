from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from hh_retrieval.m49_direct_worker_transport import (
    M49_DIRECT_CONTRACT,
    M49_SEMANTIC_SUBJECT,
    M49DirectGetOnlyCoordinator,
    M49TransportError,
    _accept_preflight,
    _discover_m49_extension,
)
from hh_retrieval.phase15_browser_spike import BrowserSpikeInputError, BrowserSpikeTransportError


def _package_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _extension_root() -> Path:
    return _package_root() / "browser_extension" / "phase15_native"


def _transport_source() -> str:
    return (
        _package_root() / "src" / "hh_retrieval" / "m49_direct_worker_transport.py"
    ).read_text(encoding="utf-8")


def _worker_source() -> str:
    return (_extension_root() / "service_worker.js").read_text(encoding="utf-8")


def _accepted_direct_start(coordinator: M49DirectGetOnlyCoordinator, *, extension_id: str) -> None:
    coordinator.submit_direct_start(
        session_id="m49-abcdefghijklmnop",
        contract=M49_DIRECT_CONTRACT,
        semantic_subject=M49_SEMANTIC_SUBJECT,
        extension_id=extension_id,
        version="0.2.4",
        status="accepted",
        reason="direct_f0_poll",
    )


def test_direct_control_poll_dispatches_exactly_once_then_waits() -> None:
    coordinator = M49DirectGetOnlyCoordinator()
    coordinator.arm_direct_session("m49-abcdefghijklmnop")

    first = coordinator.control_command("https://hh.ru/applicant/profile/me")
    second = coordinator.control_command("https://hh.ru/applicant/profile/me")

    assert first == {
        "action": "start_get_only",
        "contract": M49_DIRECT_CONTRACT,
        "semantic_subject": M49_SEMANTIC_SUBJECT,
        "session_id": "m49-abcdefghijklmnop",
    }
    assert second == {"action": "wait"}
    snapshot = coordinator.safe_snapshot()
    assert snapshot["control_poll_count"] == 2
    assert snapshot["duplicate_poll_wait_count"] == 1


def test_direct_control_poll_rejects_malformed_session_and_wrong_page() -> None:
    coordinator = M49DirectGetOnlyCoordinator()
    with pytest.raises(M49TransportError, match="M49_SESSION_ID_INVALID"):
        coordinator.arm_direct_session("bad")

    coordinator.arm_direct_session("m49-abcdefghijklmnop")
    assert coordinator.control_command("https://hh.ru/search/vacancy") == {"action": "wait"}
    assert coordinator.safe_snapshot()["control_poll_count"] == 0


def test_direct_start_ack_rejects_duplicate_and_runtime_identity_mismatch() -> None:
    coordinator = M49DirectGetOnlyCoordinator()
    coordinator.arm_direct_session("m49-abcdefghijklmnop")
    coordinator.control_command("https://hh.ru/applicant/profile/me")
    extension_id = "a" * 32
    _accepted_direct_start(coordinator, extension_id=extension_id)

    with pytest.raises(M49TransportError, match="M49_DIRECT_START_DUPLICATE"):
        _accepted_direct_start(coordinator, extension_id=extension_id)
    with pytest.raises(M49TransportError, match="M49_RUNTIME_IDENTITY_MISMATCH"):
        coordinator.wait_direct_start(expected_extension_id="b" * 32, timeout_seconds=0.1)


def test_direct_start_ack_fails_closed_on_contract_subject_or_version_drift() -> None:
    cases = (
        {"contract": "unknown-direct-command"},
        {"semantic_subject": "0" * 40},
        {"version": "0.2.3"},
    )
    for override in cases:
        coordinator = M49DirectGetOnlyCoordinator()
        coordinator.arm_direct_session("m49-abcdefghijklmnop")
        coordinator.control_command("https://hh.ru/applicant/profile/me")
        payload = {
            "session_id": "m49-abcdefghijklmnop",
            "contract": M49_DIRECT_CONTRACT,
            "semantic_subject": M49_SEMANTIC_SUBJECT,
            "extension_id": "a" * 32,
            "version": "0.2.4",
            "status": "accepted",
            "reason": "direct_f0_poll",
        }
        payload.update(override)
        with pytest.raises(M49TransportError, match="M49_DIRECT_START_ATTESTATION_MISMATCH"):
            coordinator.submit_direct_start(**payload)


def test_existing_worker_ready_contract_and_version_still_fail_closed() -> None:
    coordinator = M49DirectGetOnlyCoordinator()
    extension_id = "a" * 32
    coordinator.submit_extension_worker_ready(
        extension_id=extension_id,
        version="0.2.3",
        contract="m23-get-only-worker-v1",
    )
    with pytest.raises(BrowserSpikeTransportError, match="runtime version is not current"):
        coordinator.wait_extension_worker_ready(expected_extension_id=extension_id, timeout_seconds=0.1)

    coordinator = M49DirectGetOnlyCoordinator()
    coordinator.submit_extension_worker_ready(
        extension_id=extension_id,
        version="0.2.4",
        contract="wrong-worker-contract",
    )
    with pytest.raises(BrowserSpikeTransportError, match="contract is not current"):
        coordinator.wait_extension_worker_ready(expected_extension_id=extension_id, timeout_seconds=0.1)


def test_non_allowlisted_hh_target_and_non_get_observation_are_rejected() -> None:
    coordinator = M49DirectGetOnlyCoordinator()
    with pytest.raises(BrowserSpikeInputError, match="accepted HH resume boundary"):
        coordinator.begin_capture("https://hh.ru/search/vacancy")

    coordinator.arm_direct_session("m49-abcdefghijklmnop")
    coordinator.control_command("https://hh.ru/applicant/profile/me")
    _accepted_direct_start(coordinator, extension_id="a" * 32)
    with pytest.raises(M49TransportError, match="M49_HH_NON_GET_REJECTED"):
        coordinator.submit_hh_observation(
            session_id="m49-abcdefghijklmnop",
            request_id=1,
            method="POST",
            status_code=200,
        )


def test_safe_snapshot_contains_no_raw_identity_or_session_material() -> None:
    coordinator = M49DirectGetOnlyCoordinator()
    coordinator.arm_direct_session("m49-abcdefghijklmnop")
    coordinator.control_command("https://hh.ru/applicant/profile/me")
    _accepted_direct_start(coordinator, extension_id="a" * 32)
    coordinator.submit_hh_observation(
        session_id="m49-abcdefghijklmnop",
        request_id=1,
        method="GET",
        status_code=200,
    )

    snapshot = coordinator.safe_snapshot()
    assert snapshot["authenticated_get_count"] == 1
    assert snapshot["observed_hh_method_set"] == ["GET"]
    assert snapshot["external_write_count"] == 0
    assert snapshot["pipeline_write_count"] == 0
    assert snapshot["hh_mutation_count"] == 0
    assert snapshot["materialization_authority"] is False
    assert snapshot["mutation_authority"] is False
    serialized = json.dumps(snapshot, sort_keys=True)
    assert "m49-abcdefghijklmnop" not in serialized
    assert "a" * 32 not in serialized


def _write_fake_profile(root: Path, source_root: Path, *, extension_id: str = "a" * 32) -> None:
    profile = root / "Default"
    profile.mkdir(parents=True)
    entry = {"location": 4, "path": str(source_root), "state": 1}
    (profile / "Preferences").write_text(
        json.dumps({"extensions": {"settings": {extension_id: entry}}}),
        encoding="utf-8",
    )


def _write_m49_source(root: Path, *, worker_suffix: str = "") -> Path:
    root.mkdir(parents=True)
    (root / "manifest.json").write_text(
        json.dumps(
            {
                "manifest_version": 3,
                "name": "Job Search OS Phase15 Native Capture",
                "version": "0.2.4",
            }
        ),
        encoding="utf-8",
    )
    (root / "content.js").write_text('"use strict";\n', encoding="utf-8")
    (root / "service_worker.js").write_text('"use strict";\n' + worker_suffix, encoding="utf-8")
    return root


def test_m49_source_attestation_has_no_wake_or_reload_file_prerequisite(tmp_path: Path) -> None:
    expected = _write_m49_source(tmp_path / "expected")
    installed = _write_m49_source(tmp_path / "installed")
    profile = tmp_path / "profile"
    _write_fake_profile(profile, installed)

    result = _discover_m49_extension(profile, expected_source_root=expected)

    assert result.source_sha256
    assert not (installed / "m23_wake.html").exists()
    assert not (installed / "m23_reload.html").exists()


def test_m49_source_attestation_mismatch_fails_closed(tmp_path: Path) -> None:
    expected = _write_m49_source(tmp_path / "expected")
    installed = _write_m49_source(tmp_path / "installed", worker_suffix="// drift\n")
    profile = tmp_path / "profile"
    _write_fake_profile(profile, installed)

    with pytest.raises(M49TransportError, match="M49_EXTENSION_SOURCE_ATTESTATION_MISMATCH"):
        _discover_m49_extension(profile, expected_source_root=expected)


def test_acceptance_rejects_any_write_counter_or_authority() -> None:
    base = {
        "semantic_subject": M49_SEMANTIC_SUBJECT,
        "direct_session_start_count": 1,
        "control_poll_count": 2,
        "duplicate_poll_wait_count": 1,
        "authenticated_get_count": 1,
        "observed_hh_method_set": ["GET"],
        "external_write_count": 0,
        "pipeline_write_count": 0,
        "hh_mutation_count": 0,
        "materialization_authority": False,
        "mutation_authority": False,
        "source_attestation_sha256": "a" * 64,
        "runtime_attestation_sha256": "b" * 64,
    }
    _accept_preflight(base)
    for name in ("external_write_count", "pipeline_write_count", "hh_mutation_count"):
        value = dict(base)
        value[name] = 1
        with pytest.raises(M49TransportError, match="M49_UNEXPECTED_WRITE_COUNTER"):
            _accept_preflight(value)
    value = dict(base)
    value["mutation_authority"] = True
    with pytest.raises(M49TransportError, match="M49_UNEXPECTED_MUTATION_AUTHORITY"):
        _accept_preflight(value)


def test_service_worker_direct_contract_is_bounded_replay_guarded_and_get_only() -> None:
    source = _worker_source()

    assert 'M49_DIRECT_CONTRACT = "m49-direct-worker-v1"' in source
    assert f'M49_SEMANTIC_SUBJECT = "{M49_SEMANTIC_SUBJECT}"' in source
    assert 'command.action === "start_get_only"' in source
    assert "m49AcceptedSessionIds.includes(command.session_id)" in source
    assert "m23SessionBusy || m49ActiveSessionId !== null" in source
    assert 'reportM49DirectStart(command, "rejected", "replay")' in source
    assert 'reportM49DirectStart(command, "rejected", "busy")' in source
    assert 'reportM49DirectStart(command, "accepted", "direct_f0_poll")' in source
    assert "runM23GetOnlySession()" in source
    assert 'requireM49GetMethod("GET")' in source
    assert 'credentials: "include"' in source
    assert 'target.hostname.toLowerCase() !== "hh.ru"' in source
    assert 'target.pathname === "/applicant/profile/me"' in source
    assert "GET_ONLY_PROFILE_EDITOR_PATH" in source
    assert 'method: "PUT"' not in source
    assert 'method: "PATCH"' not in source
    assert 'method: "DELETE"' not in source


def test_direct_transport_has_no_lifecycle_or_browser_automation_dependency() -> None:
    source = _transport_source()
    folded = source.casefold()
    tree = ast.parse(source)
    imported_modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported_modules.update(alias.name.split(".", 1)[0].casefold() for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_modules.add(node.module.split(".", 1)[0].casefold())

    assert "m23_wake.html" not in folded
    assert "m23_reload.html" not in folded
    assert {"selenium", "playwright", "pychrome", "webdriver", "subprocess"}.isdisjoint(
        imported_modules
    )
    assert "--remote-debugging-port" not in folded
    assert "/json/version" not in folded
    assert "devtools/browser" not in folded


def test_phase15_poll_failure_remains_wait_without_lifecycle_fallback() -> None:
    source = _worker_source()
    poll_branch = source.split('if (message.type === "phase15-poll")', 1)[1]
    poll_branch = poll_branch.split('if (message.type === "phase15-capture")', 1)[0]
    assert 'response.action === "start_get_only"' in poll_branch
    assert 'sendResponse({ action: "wait" })' in poll_branch
    assert "M23_WAKE_PAGE" not in poll_branch
    assert "m23_reload" not in poll_branch


def test_historical_m48_lifecycle_and_verifier_surfaces_remain_retained() -> None:
    extension = _extension_root()
    assert (extension / "m23_wake.html").is_file()
    assert (extension / "m23_wake.js").is_file()
    assert (extension / "m23_reload.html").is_file()
    assert (extension / "m23_reload.js").is_file()
    repo_root = _package_root().parents[1]
    assert (
        repo_root
        / "tools"
        / "resume_adaptation"
        / "scripts"
        / "verify_m48_current_membership_preserve_identity.ps1"
    ).is_file()
