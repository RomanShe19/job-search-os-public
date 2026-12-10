from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path

import pytest

from jobsync_quality.contracts import derive_corporate_targets
from jobsync_quality.pilot_safety import (
    HOLD_ROUTE_SMOKE,
    HOLD_SOURCE_REGISTRY_DRIFT,
    HOLD_SOURCE_UNMAPPED,
    PASS_SAFETY_CONTRACT,
    PilotSafetyError,
    assess_pilot_intent,
    classify_http_observation,
    derive_run_state,
    interpret_presence_observation,
    validate_run_start,
    validate_terminal_receipt,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
SOURCE_REGISTRY_BLOB = "7b25ef87c5314fbb533869c768cbb276acd4d40a"


def corporate_source_names() -> set[str]:
    registry = (REPO_ROOT / "research/SOURCE_REGISTRY.md").read_text(encoding="utf-8")
    return {target.source_name for target in derive_corporate_targets(registry)}


def safe_intent() -> dict:
    return {
        "schema_version": 1,
        "pilot_id": "SYNTHETIC-BP-001",
        "purpose": "Synthetic bounded read-only Gate BP contract test",
        "source_name": "Сбер",
        "source_registry_blob_sha": SOURCE_REGISTRY_BLOB,
        "scope": {
            "description": "Synthetic finite public listing sample",
            "stop_condition": "Stop after declared request or traversal limit",
        },
        "route_smoke": {
            "state": "PROVEN_PUBLIC",
            "url": "https://careers.example.test/jobs",
            "checked_at": "2026-09-17T19:00:00Z",
            "official_source": True,
        },
        "network": {
            "method": "GET",
            "allowed_hosts": ["careers.example.test"],
            "max_requests": 20,
            "max_traversal_steps": 20,
            "timeout_seconds": 10,
            "max_retries": 0,
            "max_redirects": 2,
            "max_response_bytes": 2_000_000,
            "allowed_content_types": ["text/html", "application/json"],
        },
        "authority": {
            "public_source_basis": "Synthetic public-source fixture",
            "requires_credentials": False,
            "requires_session": False,
        },
        "retention": {
            "commit_raw_full_site": False,
            "commit_authenticated_content": False,
            "local_retention_hours": 24,
        },
        "writes": {
            "pipeline": False,
            "application_log": False,
            "source_sweep_log": False,
            "employer_site": False,
        },
        "prohibited_features": {
            "captcha_solving": False,
            "proxy_rotation": False,
            "stealth_escalation": False,
            "webdriver_cdp": False,
            "fingerprint_spoofing": False,
        },
    }


def test_safe_synthetic_intent_passes_contract() -> None:
    assert (
        assess_pilot_intent(safe_intent(), corporate_source_names(), SOURCE_REGISTRY_BLOB)
        == PASS_SAFETY_CONTRACT
    )


def test_source_registry_drift_holds() -> None:
    assert (
        assess_pilot_intent(safe_intent(), corporate_source_names(), "0" * 40)
        == HOLD_SOURCE_REGISTRY_DRIFT
    )


def test_unmapped_source_holds_without_guessing_identity() -> None:
    intent = safe_intent()
    intent["source_name"] = "Unknown Employer"
    assert (
        assess_pilot_intent(intent, corporate_source_names(), SOURCE_REGISTRY_BLOB)
        == HOLD_SOURCE_UNMAPPED
    )


def test_unproven_route_holds_without_requiring_guessed_network() -> None:
    intent = safe_intent()
    intent["route_smoke"] = {"state": "UNPROVEN"}
    intent.pop("network")
    assert (
        assess_pilot_intent(intent, corporate_source_names(), SOURCE_REGISTRY_BLOB)
        == HOLD_ROUTE_SMOKE
    )


def test_non_get_method_is_rejected() -> None:
    intent = safe_intent()
    intent["network"]["method"] = "POST"
    with pytest.raises(PilotSafetyError, match="must be GET"):
        assess_pilot_intent(intent, corporate_source_names(), SOURCE_REGISTRY_BLOB)


def test_auth_or_session_requirement_is_rejected() -> None:
    for field in ("requires_credentials", "requires_session"):
        intent = safe_intent()
        intent["authority"][field] = True
        with pytest.raises(PilotSafetyError, match=field):
            assess_pilot_intent(intent, corporate_source_names(), SOURCE_REGISTRY_BLOB)


def test_any_write_authority_is_rejected() -> None:
    for field in ("pipeline", "application_log", "source_sweep_log", "employer_site"):
        intent = safe_intent()
        intent["writes"][field] = True
        with pytest.raises(PilotSafetyError, match=field):
            assess_pilot_intent(intent, corporate_source_names(), SOURCE_REGISTRY_BLOB)


def test_prohibited_browser_or_evasion_features_are_rejected() -> None:
    for field in (
        "captcha_solving",
        "proxy_rotation",
        "stealth_escalation",
        "webdriver_cdp",
        "fingerprint_spoofing",
    ):
        intent = safe_intent()
        intent["prohibited_features"][field] = True
        with pytest.raises(PilotSafetyError, match=field):
            assess_pilot_intent(intent, corporate_source_names(), SOURCE_REGISTRY_BLOB)


def test_challenge_and_http_blockers_fail_closed() -> None:
    intent = safe_intent()
    base = {
        "method": "GET",
        "url": "https://careers.example.test/jobs",
        "status_code": 200,
        "content_type": "text/html",
        "response_bytes": 100,
        "parser_integrity": True,
    }
    challenge = dict(base, challenge_detected=True)
    assert classify_http_observation(intent, challenge) == "STOP_CHALLENGE"
    for status, expected in (
        (401, "STOP_AUTH_REQUIRED"),
        (403, "STOP_FORBIDDEN"),
        (429, "STOP_RATE_LIMIT"),
    ):
        observation = dict(base, status_code=status)
        assert classify_http_observation(intent, observation) == expected


def test_cross_host_redirect_fails_closed() -> None:
    observation = {
        "method": "GET",
        "url": "https://careers.example.test/jobs",
        "status_code": 302,
        "redirect_url": "https://other.example.test/jobs",
    }
    assert classify_http_observation(safe_intent(), observation) == "STOP_REDIRECT_HOST"


def test_response_size_and_content_type_are_bounded() -> None:
    base = {
        "method": "GET",
        "url": "https://careers.example.test/jobs",
        "status_code": 200,
        "content_type": "text/html",
        "response_bytes": 100,
        "parser_integrity": True,
    }
    too_large = dict(base, response_bytes=2_000_001)
    assert classify_http_observation(safe_intent(), too_large) == "STOP_RESPONSE_SIZE"
    wrong_type = dict(base, content_type="application/octet-stream")
    assert classify_http_observation(safe_intent(), wrong_type) == "STOP_CONTENT_TYPE"


def test_parser_uncertainty_fails_closed() -> None:
    observation = {
        "method": "GET",
        "url": "https://careers.example.test/jobs",
        "status_code": 200,
        "content_type": "text/html; charset=utf-8",
        "response_bytes": 100,
        "parser_integrity": False,
    }
    assert classify_http_observation(safe_intent(), observation) == "STOP_INTEGRITY"


def test_not_observed_is_not_disappeared() -> None:
    assert interpret_presence_observation("NOT_OBSERVED") == "UNRESOLVED_CURRENT_PRESENCE"


def test_run_start_requires_safety_gate_and_zero_writes() -> None:
    start = {
        "schema_version": 1,
        "run_id": "RUN-001",
        "pilot_id": "SYNTHETIC-BP-001",
        "source_name": "Сбер",
        "started_at": "2026-09-17T19:00:00Z",
        "gate_state": PASS_SAFETY_CONTRACT,
        "external_write_count": 0,
    }
    validate_run_start(start, safe_intent())
    broken = dict(start, gate_state=HOLD_ROUTE_SMOKE)
    with pytest.raises(PilotSafetyError, match="PASS_SAFETY_CONTRACT"):
        validate_run_start(broken, safe_intent())


def test_terminal_receipt_enforces_limits_and_zero_writes() -> None:
    start = {
        "schema_version": 1,
        "run_id": "RUN-001",
        "pilot_id": "SYNTHETIC-BP-001",
        "source_name": "Сбер",
        "started_at": "2026-09-17T19:00:00Z",
        "gate_state": PASS_SAFETY_CONTRACT,
        "external_write_count": 0,
    }
    receipt = {
        "schema_version": 1,
        "run_id": "RUN-001",
        "pilot_id": "SYNTHETIC-BP-001",
        "terminal_state": "COMPLETED_BOUNDED",
        "ended_at": "2026-09-17T19:01:00Z",
        "request_count": 2,
        "traversal_steps": 2,
        "external_write_count": 0,
        "pipeline_write_count": 0,
        "application_log_write_count": 0,
        "source_sweep_log_write_count": 0,
        "employer_site_write_count": 0,
    }
    validate_terminal_receipt(start, receipt, safe_intent())
    too_many = deepcopy(receipt)
    too_many["request_count"] = 21
    with pytest.raises(PilotSafetyError, match="request_count"):
        validate_terminal_receipt(start, too_many, safe_intent())
    write = deepcopy(receipt)
    write["source_sweep_log_write_count"] = 1
    with pytest.raises(PilotSafetyError, match="source_sweep_log_write_count"):
        validate_terminal_receipt(start, write, safe_intent())


def test_boolean_counts_are_rejected() -> None:
    start = {
        "run_id": "RUN-001",
        "pilot_id": "RUN-PILOT",
        "started_at": "2026-09-17T19:00:00Z",
    }
    receipt = {
        "schema_version": 1,
        "run_id": "RUN-001",
        "pilot_id": "RUN-PILOT",
        "terminal_state": "STOPPED_SAFE",
        "ended_at": "2026-09-17T19:01:00Z",
        "request_count": True,
        "traversal_steps": 0,
        "external_write_count": 0,
        "pipeline_write_count": 0,
        "application_log_write_count": 0,
        "source_sweep_log_write_count": 0,
        "employer_site_write_count": 0,
    }
    pilot = safe_intent()
    pilot["pilot_id"] = "RUN-PILOT"
    with pytest.raises(PilotSafetyError, match="request_count"):
        validate_terminal_receipt(start, receipt, pilot)


def test_expired_start_without_terminal_is_orphaned() -> None:
    start = {
        "run_id": "RUN-001",
        "started_at": "2026-09-17T19:00:00Z",
    }
    now = datetime(2026, 9, 17, 19, 10, tzinfo=UTC)
    assert derive_run_state(start, None, now, orphan_after_seconds=300) == "ORPHANED"
