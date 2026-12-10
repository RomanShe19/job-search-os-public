from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

_GIT_SHA1_RE = re.compile(r"^[0-9a-f]{40}$")

PASS_SAFETY_CONTRACT = "PASS_SAFETY_CONTRACT"
HOLD_SOURCE_UNMAPPED = "HOLD_SOURCE_UNMAPPED"
HOLD_SOURCE_REGISTRY_DRIFT = "HOLD_SOURCE_REGISTRY_DRIFT"
HOLD_ROUTE_SMOKE = "HOLD_ROUTE_SMOKE"

_LIMIT_CEILINGS = {
    "max_requests": 200,
    "max_traversal_steps": 200,
    "timeout_seconds": 30,
    "max_retries": 1,
    "max_redirects": 5,
    "max_response_bytes": 10 * 1024 * 1024,
}
_REQUIRED_WRITE_FLAGS = {
    "pipeline",
    "application_log",
    "source_sweep_log",
    "employer_site",
}
_REQUIRED_PROHIBITED_FLAGS = {
    "captcha_solving",
    "proxy_rotation",
    "stealth_escalation",
    "webdriver_cdp",
    "fingerprint_spoofing",
}
_TERMINAL_STATES = {"COMPLETED_BOUNDED", "STOPPED_SAFE", "FAILED_SAFE"}


class PilotSafetyError(ValueError):
    """Raised when a pilot packet violates the bounded read-only safety contract."""


def _require_mapping(value: Any, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise PilotSafetyError(f"{field} must be an object")
    return value


def _require_non_empty_string(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PilotSafetyError(f"{field} must be a non-empty string")
    return value.strip()


def _parse_aware_timestamp(value: Any, field: str) -> datetime:
    text = _require_non_empty_string(value, field)
    normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise PilotSafetyError(f"{field} must be ISO 8601") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise PilotSafetyError(f"{field} must include an explicit offset or Z")
    return parsed


def _validate_zero_write_flags(value: Any, field: str, required: set[str]) -> None:
    flags = _require_mapping(value, field)
    missing = required - flags.keys()
    if missing:
        raise PilotSafetyError(f"{field} missing flags: {sorted(missing)}")
    for name in required:
        if flags[name] is not False:
            raise PilotSafetyError(f"{field}.{name} must be false")


def _validate_limits(network: dict[str, Any]) -> None:
    for field, ceiling in _LIMIT_CEILINGS.items():
        value = network.get(field)
        minimum = 0 if field in {"max_retries", "max_redirects"} else 1
        if not isinstance(value, int) or isinstance(value, bool):
            raise PilotSafetyError(f"network.{field} must be an integer")
        if value < minimum or value > ceiling:
            raise PilotSafetyError(
                f"network.{field} must be between {minimum} and {ceiling}"
            )


def _validate_hosts(network: dict[str, Any]) -> set[str]:
    raw_hosts = network.get("allowed_hosts")
    if not isinstance(raw_hosts, list) or not raw_hosts:
        raise PilotSafetyError("network.allowed_hosts must be a non-empty list")
    hosts: set[str] = set()
    for raw_host in raw_hosts:
        host = _require_non_empty_string(raw_host, "network.allowed_hosts[]").lower()
        if "*" in host or "://" in host or "/" in host:
            raise PilotSafetyError("network.allowed_hosts entries must be exact hostnames")
        hosts.add(host)
    if len(hosts) != len(raw_hosts):
        raise PilotSafetyError("network.allowed_hosts must be unique")
    return hosts


def _validate_network(network: dict[str, Any]) -> set[str]:
    if network.get("method") != "GET":
        raise PilotSafetyError("network.method must be GET")
    _validate_limits(network)
    allowed_hosts = _validate_hosts(network)
    content_types = network.get("allowed_content_types")
    if not isinstance(content_types, list) or not content_types:
        raise PilotSafetyError("network.allowed_content_types must be a non-empty list")
    if any(not isinstance(item, str) or not item.strip() for item in content_types):
        raise PilotSafetyError("network.allowed_content_types entries must be strings")
    return allowed_hosts


def _validate_count(value: Any, maximum: int, field: str) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= maximum:
        raise PilotSafetyError(f"terminal receipt {field} exceeds declared scope")


def assess_pilot_intent(
    intent: dict[str, Any],
    corporate_source_names: set[str],
    expected_source_registry_blob_sha: str,
) -> str:
    if intent.get("schema_version") != 1:
        raise PilotSafetyError("pilot intent schema_version must be 1")
    _require_non_empty_string(intent.get("pilot_id"), "pilot_id")
    _require_non_empty_string(intent.get("purpose"), "purpose")
    source_name = _require_non_empty_string(intent.get("source_name"), "source_name")

    source_blob = _require_non_empty_string(
        intent.get("source_registry_blob_sha"), "source_registry_blob_sha"
    )
    if not _GIT_SHA1_RE.fullmatch(source_blob):
        raise PilotSafetyError("source_registry_blob_sha must be a Git SHA-1")
    if source_blob != expected_source_registry_blob_sha:
        return HOLD_SOURCE_REGISTRY_DRIFT

    scope = _require_mapping(intent.get("scope"), "scope")
    _require_non_empty_string(scope.get("description"), "scope.description")
    _require_non_empty_string(scope.get("stop_condition"), "scope.stop_condition")

    authority = _require_mapping(intent.get("authority"), "authority")
    _require_non_empty_string(authority.get("public_source_basis"), "authority.public_source_basis")
    if authority.get("requires_credentials") is not False:
        raise PilotSafetyError("authority.requires_credentials must be false")
    if authority.get("requires_session") is not False:
        raise PilotSafetyError("authority.requires_session must be false")

    retention = _require_mapping(intent.get("retention"), "retention")
    if retention.get("commit_raw_full_site") is not False:
        raise PilotSafetyError("retention.commit_raw_full_site must be false")
    if retention.get("commit_authenticated_content") is not False:
        raise PilotSafetyError("retention.commit_authenticated_content must be false")
    hours = retention.get("local_retention_hours")
    if not isinstance(hours, int) or isinstance(hours, bool) or not 0 <= hours <= 168:
        raise PilotSafetyError("retention.local_retention_hours must be in 0..168")

    _validate_zero_write_flags(intent.get("writes"), "writes", _REQUIRED_WRITE_FLAGS)
    _validate_zero_write_flags(
        intent.get("prohibited_features"),
        "prohibited_features",
        _REQUIRED_PROHIBITED_FLAGS,
    )

    if source_name not in corporate_source_names:
        return HOLD_SOURCE_UNMAPPED

    smoke = _require_mapping(intent.get("route_smoke"), "route_smoke")
    smoke_state = smoke.get("state")
    if smoke_state not in {"UNPROVEN", "PROVEN_PUBLIC"}:
        raise PilotSafetyError("route_smoke.state must be UNPROVEN or PROVEN_PUBLIC")
    if smoke_state == "UNPROVEN":
        return HOLD_ROUTE_SMOKE

    network = _require_mapping(intent.get("network"), "network")
    allowed_hosts = _validate_network(network)
    if smoke.get("official_source") is not True:
        raise PilotSafetyError("proven route smoke must be official_source=true")
    route_url = _require_non_empty_string(smoke.get("url"), "route_smoke.url")
    parsed = urlsplit(route_url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise PilotSafetyError("route_smoke.url must be an HTTPS URL")
    if parsed.hostname.lower() not in allowed_hosts:
        raise PilotSafetyError("route_smoke.url host is outside network.allowed_hosts")
    _parse_aware_timestamp(smoke.get("checked_at"), "route_smoke.checked_at")
    return PASS_SAFETY_CONTRACT


def classify_http_observation(intent: dict[str, Any], observation: dict[str, Any]) -> str:
    network = _require_mapping(intent.get("network"), "network")
    _validate_limits(network)
    allowed_hosts = _validate_hosts(network)
    method = observation.get("method")
    if method != "GET":
        return "STOP_METHOD"

    url = _require_non_empty_string(observation.get("url"), "observation.url")
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname:
        return "STOP_URL"
    if parsed.hostname.lower() not in allowed_hosts:
        return "STOP_HOST"

    if observation.get("challenge_detected") is True:
        return "STOP_CHALLENGE"
    if observation.get("session_required") is True:
        return "STOP_SESSION_REQUIRED"

    status_code = observation.get("status_code")
    if not isinstance(status_code, int) or isinstance(status_code, bool):
        raise PilotSafetyError("observation.status_code must be an integer")
    if status_code == 401:
        return "STOP_AUTH_REQUIRED"
    if status_code == 403:
        return "STOP_FORBIDDEN"
    if status_code == 429:
        return "STOP_RATE_LIMIT"
    if status_code in {404, 410}:
        return "STOP_NOT_OBSERVED"
    if status_code >= 500:
        return "STOP_UPSTREAM"
    if status_code >= 400:
        return "STOP_HTTP_ERROR"

    if 300 <= status_code < 400:
        redirect_url = observation.get("redirect_url")
        if not isinstance(redirect_url, str) or not redirect_url:
            return "STOP_REDIRECT_UNRESOLVED"
        redirect = urlsplit(redirect_url)
        if redirect.scheme != "https" or not redirect.hostname:
            return "STOP_REDIRECT_URL"
        if redirect.hostname.lower() not in allowed_hosts:
            return "STOP_REDIRECT_HOST"
        return "ALLOW_REDIRECT"

    response_bytes = observation.get("response_bytes")
    if not isinstance(response_bytes, int) or isinstance(response_bytes, bool):
        raise PilotSafetyError("observation.response_bytes must be an integer")
    if response_bytes < 0 or response_bytes > network["max_response_bytes"]:
        return "STOP_RESPONSE_SIZE"

    content_type = _require_non_empty_string(
        observation.get("content_type"), "observation.content_type"
    ).split(";", maxsplit=1)[0].strip()
    if content_type not in network["allowed_content_types"]:
        return "STOP_CONTENT_TYPE"
    if observation.get("parser_integrity") is not True:
        return "STOP_INTEGRITY"
    return "ALLOW_READ"


def validate_run_start(start: dict[str, Any], pilot_intent: dict[str, Any]) -> None:
    if start.get("schema_version") != 1:
        raise PilotSafetyError("run start schema_version must be 1")
    _require_non_empty_string(start.get("run_id"), "run_id")
    if start.get("pilot_id") != pilot_intent.get("pilot_id"):
        raise PilotSafetyError("run start pilot_id mismatch")
    if start.get("source_name") != pilot_intent.get("source_name"):
        raise PilotSafetyError("run start source_name mismatch")
    _parse_aware_timestamp(start.get("started_at"), "started_at")
    if start.get("gate_state") != PASS_SAFETY_CONTRACT:
        raise PilotSafetyError("run start requires PASS_SAFETY_CONTRACT")
    if start.get("external_write_count") != 0:
        raise PilotSafetyError("run start external_write_count must be 0")


def validate_terminal_receipt(
    start: dict[str, Any],
    receipt: dict[str, Any],
    pilot_intent: dict[str, Any],
) -> None:
    if receipt.get("schema_version") != 1:
        raise PilotSafetyError("terminal receipt schema_version must be 1")
    if receipt.get("run_id") != start.get("run_id"):
        raise PilotSafetyError("terminal receipt run_id mismatch")
    if receipt.get("pilot_id") != start.get("pilot_id"):
        raise PilotSafetyError("terminal receipt pilot_id mismatch")
    if receipt.get("terminal_state") not in _TERMINAL_STATES:
        raise PilotSafetyError("terminal receipt has invalid terminal_state")

    started_at = _parse_aware_timestamp(start.get("started_at"), "started_at")
    ended_at = _parse_aware_timestamp(receipt.get("ended_at"), "ended_at")
    if ended_at < started_at:
        raise PilotSafetyError("terminal receipt ended_at precedes started_at")

    network = _require_mapping(pilot_intent.get("network"), "network")
    _validate_count(receipt.get("request_count"), network["max_requests"], "request_count")
    _validate_count(
        receipt.get("traversal_steps"),
        network["max_traversal_steps"],
        "traversal_steps",
    )

    for field in (
        "external_write_count",
        "pipeline_write_count",
        "application_log_write_count",
        "source_sweep_log_write_count",
        "employer_site_write_count",
    ):
        if receipt.get(field) != 0:
            raise PilotSafetyError(f"terminal receipt {field} must be 0")


def derive_run_state(
    start: dict[str, Any],
    terminal: dict[str, Any] | None,
    now: datetime,
    orphan_after_seconds: int,
) -> str:
    if terminal is not None:
        if terminal.get("run_id") != start.get("run_id"):
            raise PilotSafetyError("terminal receipt run_id mismatch")
        state = terminal.get("terminal_state")
        if state not in _TERMINAL_STATES:
            raise PilotSafetyError("terminal receipt has invalid terminal_state")
        return str(state)
    if now.tzinfo is None or now.utcoffset() is None:
        raise PilotSafetyError("now must be timezone-aware")
    if not isinstance(orphan_after_seconds, int) or isinstance(orphan_after_seconds, bool):
        raise PilotSafetyError("orphan_after_seconds must be a positive integer")
    if orphan_after_seconds <= 0:
        raise PilotSafetyError("orphan_after_seconds must be a positive integer")
    started_at = _parse_aware_timestamp(start.get("started_at"), "started_at")
    if (now - started_at).total_seconds() > orphan_after_seconds:
        return "ORPHANED"
    return "RUNNING"


def interpret_presence_observation(state: str) -> str:
    if state == "OBSERVED":
        return "OBSERVED_CURRENT"
    if state == "NOT_OBSERVED":
        return "UNRESOLVED_CURRENT_PRESENCE"
    raise PilotSafetyError(f"unknown presence observation state: {state}")
