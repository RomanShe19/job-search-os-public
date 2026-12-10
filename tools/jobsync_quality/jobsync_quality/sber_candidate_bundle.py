from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import re
import subprocess
import time
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from jobsync_quality.br_candidate import canonical_jcs_bytes, jcs_sha256
from jobsync_quality.sber_pilot import parse_catalog, parse_declared_total

SOURCE = "corp-sber"
LINEAGE = "sber-public-career-catalog"
CANDIDATE_ID = "cv-sber-public-career-catalog-20260919-v1"
ROOT_URL = "https://developers.sber.ru/kak-v-sbere/vacancies"
CONTRACT_REF = (
    "tools/jobsync_quality/fixtures/sber_gate_br_production_bundle_contract_v1.json"
)
PILOT_RUN_ID = "SBER-20260919T164130Z-27f30012"
PILOT_PACKET_SHA256 = (
    "6d70465f6d1d21774d600851363c40e7227b70e028d7d10a2d51cdf571794ece"
)
PILOT_RECEIPT_SHA256 = (
    "f52de285e4610e48286a937b9f0eb342e9af9d3b624bca6dea5d3d3ffa3f9253"
)
VACANCY_PATH_RE = re.compile(
    r"^/kak-v-sbere/vacancies(?:/[A-Za-z0-9_-]+){1,2}/?$"
)
HREF_RE = re.compile(r"href\s*=\s*[\"']([^\"']+)[\"']", re.IGNORECASE)
CHALLENGE_MARKERS = (
    b"cf-chl-",
    b"challenge-platform",
    b"<title>access denied",
    b"<title>captcha",
    b"verify you are human",
)


class SberCandidateBundleError(RuntimeError):
    """Raised when Sber candidate/genesis acceptance cannot continue safely."""


def iso(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise SberCandidateBundleError("timestamp must be timezone-aware")
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def parse_timestamp(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise SberCandidateBundleError(f"{field} must be a timestamp")
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise SberCandidateBundleError(f"{field} must be ISO 8601") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise SberCandidateBundleError(f"{field} must be timezone-aware")
    return parsed.astimezone(UTC)


def load_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SberCandidateBundleError(f"cannot read JSON: {path}") from exc
    if not isinstance(payload, dict):
        raise SberCandidateBundleError(f"JSON object required: {path}")
    return payload


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def git_blob_sha(repo_root: Path, relative_path: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", f"HEAD:{relative_path}"],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise SberCandidateBundleError(
            f"cannot read committed blob for {relative_path}"
        )
    return result.stdout.strip()


def runtime_ref(repo_root: Path, path: Path) -> str:
    try:
        relative = path.resolve().relative_to(repo_root.resolve())
    except ValueError as exc:
        raise SberCandidateBundleError("runtime artifact is outside repository") from exc
    return relative.as_posix()


def self_digest(payload: dict[str, Any]) -> str:
    preimage = {
        key: value for key, value in payload.items() if key != "payload_digest"
    }
    return jcs_sha256(preimage)


def validate_self_digest(payload: dict[str, Any], label: str) -> None:
    digest = payload.get("payload_digest")
    if not isinstance(digest, str) or len(digest) != 64:
        raise SberCandidateBundleError(f"{label} payload digest missing")
    if self_digest(payload) != digest:
        raise SberCandidateBundleError(f"{label} payload digest mismatch")


def materialize_exact(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = canonical_jcs_bytes(payload) + b"\n"
    if path.exists():
        if path.read_bytes() != encoded:
            raise SberCandidateBundleError(f"existing artifact conflicts: {path}")
        return
    temporary = path.with_suffix(path.suffix + f".tmp-{os.getpid()}")
    try:
        with temporary.open("xb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.link(temporary, path)
    except FileExistsError as exc:
        if path.read_bytes() != encoded:
            raise SberCandidateBundleError(
                f"concurrent artifact conflict: {path}"
            ) from exc
    finally:
        with suppress(FileNotFoundError):
            temporary.unlink()


def assert_empty(path: Path, label: str) -> None:
    if not path.exists():
        return
    if not path.is_dir() or any(path.iterdir()):
        raise SberCandidateBundleError(f"{label} must be empty")


def validate_contract(repo_root: Path, contract: dict[str, Any]) -> None:
    expected = {
        "schema_version": 1,
        "contract_id": "sber-gate-br-production-bundle-v1",
        "digest_contract_id": "rfc8785-jcs-sha256-v1",
        "source_id": SOURCE,
        "coverage_target_lineage_id": LINEAGE,
        "candidate_validation_id": CANDIDATE_ID,
        "root_url": ROOT_URL,
    }
    for field, wanted in expected.items():
        if contract.get(field) != wanted:
            raise SberCandidateBundleError(f"contract {field} drifted")

    execution = contract.get("execution_plan")
    shadow = contract.get("shadow_policy")
    revalidation = contract.get("revalidation_policy")
    authority = contract.get("authority")
    if not isinstance(execution, dict):
        raise SberCandidateBundleError("execution plan missing")
    if execution.get("required_routes") != [ROOT_URL]:
        raise SberCandidateBundleError("required Sber route drifted")
    if execution.get("method") != "GET":
        raise SberCandidateBundleError("Sber execution must remain GET-only")
    if execution.get("requires_credentials") is not False:
        raise SberCandidateBundleError("Sber execution cannot require credentials")
    if execution.get("requires_session") is not False:
        raise SberCandidateBundleError("Sber execution cannot require session")
    if not isinstance(shadow, dict) or shadow.get("required_windows") != 2:
        raise SberCandidateBundleError("Sber shadow policy drifted")
    separation = shadow.get("minimum_separation_seconds")
    if not isinstance(separation, int) or separation < 300:
        raise SberCandidateBundleError("Sber shadow separation is too weak")
    if not isinstance(revalidation, dict):
        raise SberCandidateBundleError("Sber revalidation policy missing")
    if revalidation.get("ttl_seconds") != 43200:
        raise SberCandidateBundleError("Sber revalidation TTL drifted")
    if revalidation.get("max_successful_production_sweeps") != 1:
        raise SberCandidateBundleError("Sber sweep limit drifted")
    if not isinstance(authority, dict):
        raise SberCandidateBundleError("Sber authority packet missing")
    for field in (
        "source_sweep_log_mutation_authority",
        "pipeline_mutation_authority",
        "application_log_mutation_authority",
        "employer_site_write_authority",
        "external_write_authority",
    ):
        if authority.get(field) is not False:
            raise SberCandidateBundleError(f"unexpected Sber authority: {field}")

    bindings = contract.get("repo_bindings")
    if not isinstance(bindings, list) or not bindings:
        raise SberCandidateBundleError("Sber repo bindings missing")
    seen: set[str] = set()
    for binding in bindings:
        if not isinstance(binding, dict):
            raise SberCandidateBundleError("invalid Sber repo binding")
        ref = binding.get("ref")
        blob = binding.get("blob_sha")
        if not isinstance(ref, str) or not ref:
            raise SberCandidateBundleError("Sber binding ref missing")
        if not isinstance(blob, str) or len(blob) != 40:
            raise SberCandidateBundleError("Sber binding SHA invalid")
        if ref in seen:
            raise SberCandidateBundleError(f"duplicate Sber repo binding: {ref}")
        seen.add(ref)
        if git_blob_sha(repo_root, ref) != blob:
            raise SberCandidateBundleError(f"Sber repo binding drifted: {ref}")


def validate_pilot_evidence(repo_root: Path, contract: dict[str, Any]) -> None:
    run_root = (
        repo_root
        / "tools/jobsync_quality/.runtime/sber_pilot"
        / PILOT_RUN_ID
    )
    packet_path = run_root / "candidate_packet.json"
    receipt_path = run_root / "terminal_receipt.json"
    if not packet_path.is_file() or not receipt_path.is_file():
        raise SberCandidateBundleError("accepted Sber pilot evidence is missing")
    if sha256_file(packet_path) != PILOT_PACKET_SHA256:
        raise SberCandidateBundleError("accepted Sber pilot packet drifted")
    if sha256_file(receipt_path) != PILOT_RECEIPT_SHA256:
        raise SberCandidateBundleError("accepted Sber pilot receipt drifted")
    packet = load_json(packet_path)
    receipt = load_json(receipt_path)
    accepted = contract["accepted_pilot_evidence"]
    if packet.get("run_id") != PILOT_RUN_ID:
        raise SberCandidateBundleError("accepted Sber pilot packet run ID drifted")
    if receipt.get("run_id") != PILOT_RUN_ID:
        raise SberCandidateBundleError("accepted Sber pilot receipt run ID drifted")
    if packet.get("vacancy_count") != accepted["vacancy_count"]:
        raise SberCandidateBundleError("accepted Sber pilot count drifted")
    if receipt.get("pilot_verdict") != accepted["verdict"]:
        raise SberCandidateBundleError("accepted Sber pilot verdict drifted")
    if receipt.get("value_verdict") != accepted["value_verdict"]:
        raise SberCandidateBundleError("accepted Sber pilot value verdict drifted")
    for field in (
        "pipeline_write_count",
        "application_log_write_count",
        "source_sweep_log_write_count",
        "employer_site_write_count",
        "external_write_count",
    ):
        if receipt.get(field) != 0:
            raise SberCandidateBundleError(f"pilot unexpectedly mutated {field}")


def regex_url_set(html: str) -> set[str]:
    urls: set[str] = set()
    for href in HREF_RE.findall(html):
        absolute = urljoin(ROOT_URL, href)
        parsed = urlsplit(absolute)
        if parsed.scheme != "https" or parsed.hostname != "developers.sber.ru":
            continue
        if not VACANCY_PATH_RE.fullmatch(parsed.path):
            continue
        urls.add(f"https://developers.sber.ru{parsed.path.rstrip('/')}")
    return urls


def project_record(vacancy: dict[str, str]) -> dict[str, Any]:
    url = vacancy["url"]
    title = vacancy["title"]
    vacancy_id = urlsplit(url).path.rstrip("/").split("/")[-1]
    record: dict[str, Any] = {
        "record_id": "sber-" + hashlib.sha256(url.encode()).hexdigest()[:24],
        "source_id": SOURCE,
        "vacancy_id": vacancy_id,
        "exact_url": url,
        "visible_title": title,
        "source_category": "all",
        "identity_state": "STABLE_CANONICAL_EXACT_URL",
        "qualification_state": "UNQUALIFIED",
    }
    record["material_projection_digest"] = jcs_sha256(
        {"exact_url": url, "visible_title": title}
    )
    return record


def reconcile_html(html: str) -> tuple[list[dict[str, Any]], int]:
    primary = parse_catalog(html, ROOT_URL)
    declared_total = parse_declared_total(html)
    primary_urls = {item["url"] for item in primary}
    independent_urls = regex_url_set(html)
    if not primary_urls:
        raise SberCandidateBundleError("Sber exact vacancy set is empty")
    if primary_urls != independent_urls:
        raise SberCandidateBundleError("independent Sber exact URL set disagrees")
    if declared_total != len(primary_urls):
        raise SberCandidateBundleError(
            "Sber declared total differs from independently reconciled URL set"
        )
    records = [project_record(item) for item in primary]
    records.sort(key=lambda item: item["record_id"])
    if len({item["record_id"] for item in records}) != len(records):
        raise SberCandidateBundleError("Sber record identity collision")
    return records, declared_total


def challenge_detected(body: bytes) -> bool:
    lowered = body.lower()
    return any(marker in lowered for marker in CHALLENGE_MARKERS)


def fetch_html(contract: dict[str, Any]) -> tuple[dict[str, Any], str]:
    execution = contract["execution_plan"]
    parsed = urlsplit(ROOT_URL)
    connection = http.client.HTTPSConnection(
        parsed.hostname,
        port=parsed.port,
        timeout=execution["timeout_seconds"],
    )
    try:
        connection.request(
            "GET",
            parsed.path,
            headers={
                "Accept": "text/html",
                "User-Agent": "JobSearchOS-Sber-GateBR/1.0",
            },
        )
        response = connection.getresponse()
        body = response.read(execution["max_response_bytes"] + 1)
        content_type = (
            response.getheader("Content-Type") or ""
        ).split(";", maxsplit=1)[0].strip()
        if response.status != 200:
            raise SberCandidateBundleError(
                f"Sber GET returned HTTP {response.status}"
            )
        if response.getheader("Location") is not None:
            raise SberCandidateBundleError("Sber GET redirected")
        if len(body) > execution["max_response_bytes"]:
            raise SberCandidateBundleError("Sber response exceeded byte ceiling")
        if content_type not in execution["allowed_content_types"]:
            raise SberCandidateBundleError("Sber content type is not allowed")
        if challenge_detected(body):
            raise SberCandidateBundleError("Sber access challenge detected")
        charset = response.headers.get_content_charset() or "utf-8"
        try:
            html = body.decode(charset, errors="strict")
        except (LookupError, UnicodeDecodeError) as exc:
            raise SberCandidateBundleError("Sber response decoding failed") from exc
        observation = {
            "status_code": response.status,
            "response_bytes": len(body),
            "response_sha256": hashlib.sha256(body).hexdigest(),
            "content_type": content_type,
        }
        return observation, html
    finally:
        connection.close()


def candidate_root(br_root: Path) -> Path:
    return br_root / "candidate_epochs" / SOURCE / LINEAGE / CANDIDATE_ID


def window_paths(br_root: Path, ordinal: int) -> dict[str, Path]:
    root = candidate_root(br_root) / "shadow_windows" / f"window-{ordinal}"
    return {
        "composite_start": root / "composite_start.json",
        "route_start": root / "route_start.json",
        "packet": root / "observation_packet.json",
        "route_terminal": root / "route_terminal.json",
        "composite_terminal": root / "composite_terminal.json",
    }


def build_candidate_start(
    repo_root: Path,
    contract_path: Path,
    contract: dict[str, Any],
    created_at: datetime,
) -> dict[str, Any]:
    contract_digest = jcs_sha256(contract)
    event: dict[str, Any] = {
        "candidate_validation_schema_version": 1,
        "candidate_validation_id": CANDIDATE_ID,
        "candidate_validation_basis_digest": contract_digest,
        "semantic_key": f"{SOURCE}|{LINEAGE}|{contract_digest}",
        "source_id": SOURCE,
        "coverage_target_lineage_id": LINEAGE,
        "candidate_target_ref": runtime_ref(repo_root, contract_path),
        "candidate_target_digest": jcs_sha256(contract["target"]),
        "base_target_authority_generation": 0,
        "base_current_target_ref_or_NONE": None,
        "base_current_baseline_ref_or_NONE": None,
        "base_current_baseline_digest_or_NONE": None,
        "candidate_execution_plan_ref": runtime_ref(repo_root, contract_path),
        "candidate_execution_plan_digest": jcs_sha256(contract["execution_plan"]),
        "observation_schema_ref": contract["observation_contract"]["schema_ref"],
        "identity_contract_ref": contract["identity_contract"]["schema_ref"],
        "change_detection_contract_ref": contract["change_detection_contract"][
            "schema_ref"
        ],
        "material_projection_schema_ref": contract["change_detection_contract"][
            "schema_ref"
        ],
        "handoff_consumer_acceptance_ref": runtime_ref(repo_root, contract_path),
        "handoff_fingerprint": jcs_sha256(contract["handoff_contract"]),
        "shadow_validation_policy_ref": runtime_ref(repo_root, contract_path),
        "revalidation_policy_ref": runtime_ref(repo_root, contract_path),
        "authority_mode": "CANDIDATE_VALIDATION",
        "target_authority_generation": 0,
        "coverage_authority": False,
        "external_write_count": 0,
        "created_at": iso(created_at),
    }
    event["payload_digest"] = self_digest(event)
    return event


def load_pass_window(
    br_root: Path,
    ordinal: int,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    paths = window_paths(br_root, ordinal)
    if not paths["composite_terminal"].exists():
        return None
    if not paths["packet"].is_file():
        raise SberCandidateBundleError("shadow terminal exists without packet")
    packet = load_json(paths["packet"])
    terminal = load_json(paths["composite_terminal"])
    validate_self_digest(packet, "shadow packet")
    validate_self_digest(terminal, "shadow terminal")
    if terminal.get("status") != "PASS_FULL_RECONCILED":
        raise SberCandidateBundleError("stored shadow window is not PASS")
    if terminal.get("observation_packet_digest") != packet.get("payload_digest"):
        raise SberCandidateBundleError("stored shadow packet binding drifted")
    return packet, terminal


def run_shadow_window(
    repo_root: Path,
    br_root: Path,
    contract: dict[str, Any],
    ordinal: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    stored = load_pass_window(br_root, ordinal)
    if stored is not None:
        return stored

    paths = window_paths(br_root, ordinal)
    if any(path.exists() for path in paths.values()):
        raise SberCandidateBundleError(
            f"shadow window {ordinal} contains unresolved partial state"
        )

    candidate_start = load_json(candidate_root(br_root) / "candidate_start.json")
    started = datetime.now(UTC)
    composite_start: dict[str, Any] = {
        "schema_version": 1,
        "status": "STARTED",
        "authority_mode": "CANDIDATE_VALIDATION",
        "candidate_validation_id": CANDIDATE_ID,
        "window_ordinal": ordinal,
        "candidate_basis_digest": candidate_start[
            "candidate_validation_basis_digest"
        ],
        "required_routes": [ROOT_URL],
        "started_at": iso(started),
        "network_request_count": 0,
        "external_write_count": 0,
    }
    composite_start["payload_digest"] = self_digest(composite_start)
    materialize_exact(paths["composite_start"], composite_start)

    route_start: dict[str, Any] = {
        "schema_version": 1,
        "status": "STARTED",
        "candidate_validation_id": CANDIDATE_ID,
        "window_ordinal": ordinal,
        "route_url": ROOT_URL,
        "attempt_ordinal": 1,
        "retry_ordinal": 0,
        "started_at": iso(started),
        "lease_expires_at": iso(started + timedelta(seconds=120)),
        "network_request_count": 0,
        "external_write_count": 0,
    }
    route_start["payload_digest"] = self_digest(route_start)
    materialize_exact(paths["route_start"], route_start)

    try:
        observation, html = fetch_html(contract)
        records, declared_total = reconcile_html(html)
    except (RuntimeError, OSError, http.client.HTTPException, ValueError) as exc:
        failed_at = iso(datetime.now(UTC))
        route_terminal = {
            "schema_version": 1,
            "status": "FAILED_SAFE",
            "window_ordinal": ordinal,
            "ended_at": failed_at,
            "network_request_count": 1,
            "error": f"{type(exc).__name__}: {exc}",
            "external_write_count": 0,
        }
        route_terminal["payload_digest"] = self_digest(route_terminal)
        materialize_exact(paths["route_terminal"], route_terminal)
        terminal = {
            "schema_version": 1,
            "status": "FAILED_SAFE",
            "window_ordinal": ordinal,
            "ended_at": failed_at,
            "network_request_count": 1,
            "external_write_count": 0,
        }
        terminal["payload_digest"] = self_digest(terminal)
        materialize_exact(paths["composite_terminal"], terminal)
        raise SberCandidateBundleError(
            f"shadow window {ordinal} failed safely: {exc}"
        ) from exc

    packet: dict[str, Any] = {
        "schema_version": 1,
        "source_id": SOURCE,
        "coverage_target_lineage_id": LINEAGE,
        "candidate_validation_id": CANDIDATE_ID,
        "window_ordinal": ordinal,
        "declared_total": declared_total,
        "observation_count": len(records),
        "records": records,
    }
    packet["payload_digest"] = self_digest(packet)
    materialize_exact(paths["packet"], packet)

    ended = datetime.now(UTC)
    route_terminal: dict[str, Any] = {
        "schema_version": 1,
        "status": "PASS",
        "window_ordinal": ordinal,
        "route_url": ROOT_URL,
        "ended_at": iso(ended),
        "network_request_count": 1,
        "status_code": observation["status_code"],
        "response_bytes": observation["response_bytes"],
        "response_sha256": observation["response_sha256"],
        "observation_packet_digest": packet["payload_digest"],
        "external_write_count": 0,
    }
    route_terminal["payload_digest"] = self_digest(route_terminal)
    materialize_exact(paths["route_terminal"], route_terminal)

    terminal: dict[str, Any] = {
        "schema_version": 1,
        "status": "PASS_FULL_RECONCILED",
        "candidate_validation_id": CANDIDATE_ID,
        "window_ordinal": ordinal,
        "started_at": composite_start["started_at"],
        "ended_at": iso(ended),
        "declared_total": declared_total,
        "observation_count": len(records),
        "observation_packet_ref": runtime_ref(repo_root, paths["packet"]),
        "observation_packet_digest": packet["payload_digest"],
        "independent_reconciliation": "PASS_EXACT_SET_AND_DECLARED_TOTAL",
        "network_request_count": 1,
        "external_write_count": 0,
    }
    terminal["payload_digest"] = self_digest(terminal)
    materialize_exact(paths["composite_terminal"], terminal)
    return packet, terminal


def enforce_shadow_separation(
    first_terminal: dict[str, Any],
    contract: dict[str, Any],
) -> None:
    first_ended = parse_timestamp(first_terminal["ended_at"], "shadow1.ended_at")
    seconds = contract["shadow_policy"]["minimum_separation_seconds"]
    eligible_at = first_ended + timedelta(seconds=seconds)
    now = datetime.now(UTC)
    if now < eligible_at:
        time.sleep((eligible_at - now).total_seconds())


def artifact_paths(br_root: Path) -> dict[str, Path]:
    root = candidate_root(br_root)
    return {
        "baseline": root / "candidate_baseline.json",
        "handoff": root / "handoff_validation.json",
        "revalidation": root / "independent_revalidation.json",
        "coverage": root / "coverage_reconciliation.json",
        "value": root / "value_evidence.json",
        "event": root / "candidate_events" / "validation-pass-0001.json",
    }


def build_candidate_artifacts(
    repo_root: Path,
    br_root: Path,
    contract: dict[str, Any],
    first: tuple[dict[str, Any], dict[str, Any]],
    second: tuple[dict[str, Any], dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    first_packet, first_terminal = first
    second_packet, second_terminal = second
    if first_packet["observation_count"] <= 0:
        raise SberCandidateBundleError("first Sber shadow window is empty")
    end1 = parse_timestamp(first_terminal["ended_at"], "shadow1.ended_at")
    end2 = parse_timestamp(second_terminal["ended_at"], "shadow2.ended_at")
    minimum = contract["shadow_policy"]["minimum_separation_seconds"]
    if (end2 - end1).total_seconds() < minimum:
        raise SberCandidateBundleError("counted Sber shadow windows are too close")

    records = second_packet["records"]
    baseline_records = [
        {
            "record_id": item["record_id"],
            "exact_url": item["exact_url"],
            "visible_title": item["visible_title"],
            "material_projection_digest": item["material_projection_digest"],
        }
        for item in records
    ]
    baseline: dict[str, Any] = {
        "schema_version": 1,
        "source_id": SOURCE,
        "coverage_target_lineage_id": LINEAGE,
        "candidate_validation_id": CANDIDATE_ID,
        "stable_identity_count": len(baseline_records),
        "records": baseline_records,
    }
    baseline["payload_digest"] = self_digest(baseline)

    handoff: dict[str, Any] = {
        "schema_version": 1,
        "status": "PASS_NON_MUTATING_HANDOFF_ACCEPTANCE",
        "source_id": SOURCE,
        "coverage_target_lineage_id": LINEAGE,
        "candidate_validation_id": CANDIDATE_ID,
        "consumer_type": contract["handoff_contract"]["consumer_type"],
        "downstream_owner_id": contract["handoff_contract"][
            "downstream_owner_id"
        ],
        "handoff_fingerprint": jcs_sha256(contract["handoff_contract"]),
        "packet_schema_ref": contract["handoff_contract"]["schema_ref"],
        "observation_count": len(records),
        "explicitly_excluded_observation_count": 0,
        "downstream_mutation_count": 0,
        "external_write_count": 0,
    }
    handoff["payload_digest"] = self_digest(handoff)

    ttl = contract["revalidation_policy"]["ttl_seconds"]
    revalidation: dict[str, Any] = {
        "schema_version": 1,
        "status": "PASS",
        "source_id": SOURCE,
        "coverage_target_lineage_id": LINEAGE,
        "candidate_validation_id": CANDIDATE_ID,
        "anchor_shadow_window": 2,
        "anchor_shadow_terminal_digest": second_terminal["payload_digest"],
        "revalidated_at": second_terminal["ended_at"],
        "expires_at": iso(end2 + timedelta(seconds=ttl)),
        "max_successful_production_sweeps": 1,
        "independence_basis": (
            "HTMLParser exact URLs vs regex exact URLs vs source-declared total"
        ),
        "observation_count": second_packet["observation_count"],
        "external_write_count": 0,
    }
    revalidation["payload_digest"] = self_digest(revalidation)

    coverage: dict[str, Any] = {
        "schema_version": 1,
        "status": "PASS_FULL_TARGET_RECONCILIATION",
        "source_id": SOURCE,
        "coverage_target_lineage_id": LINEAGE,
        "candidate_validation_id": CANDIDATE_ID,
        "required_route_count": 1,
        "declared_total": second_packet["declared_total"],
        "exact_identity_count": second_packet["observation_count"],
        "shadow_window_count": 2,
        "shadow_terminal_refs": [
            runtime_ref(repo_root, window_paths(br_root, 1)["composite_terminal"]),
            runtime_ref(repo_root, window_paths(br_root, 2)["composite_terminal"]),
        ],
        "external_write_count": 0,
    }
    coverage["payload_digest"] = self_digest(coverage)

    value: dict[str, Any] = {
        "schema_version": 1,
        "status": "PASS_MEASURABLE_COVERAGE_SIGNAL",
        "source_id": SOURCE,
        "accepted_pilot_run_id": PILOT_RUN_ID,
        "accepted_pilot_packet_sha256": PILOT_PACKET_SHA256,
        "accepted_pilot_receipt_sha256": PILOT_RECEIPT_SHA256,
        "current_exact_identity_count": second_packet["observation_count"],
        "external_write_count": 0,
    }
    value["payload_digest"] = self_digest(value)

    paths = artifact_paths(br_root)
    artifacts = {
        "baseline": baseline,
        "handoff": handoff,
        "revalidation": revalidation,
        "coverage": coverage,
        "value": value,
    }
    for name, payload in artifacts.items():
        materialize_exact(paths[name], payload)

    start = load_json(candidate_root(br_root) / "candidate_start.json")
    event: dict[str, Any] = {
        "candidate_event_schema_version": 1,
        "candidate_event_id": f"{CANDIDATE_ID}-event-0001",
        "candidate_event_sequence": 1,
        "previous_candidate_event_id_or_NONE": None,
        "expected_previous_candidate_event_digest_or_NONE": None,
        "candidate_validation_id": CANDIDATE_ID,
        "event_type": "VALIDATION_PASS",
        "candidate_validation_basis_digest": start[
            "candidate_validation_basis_digest"
        ],
        "candidate_baseline_ref_or_NONE": runtime_ref(repo_root, paths["baseline"]),
        "candidate_baseline_digest_or_NONE": baseline["payload_digest"],
        "candidate_revalidation_ref_or_NONE": runtime_ref(
            repo_root,
            paths["revalidation"],
        ),
        "candidate_shadow_evidence_refs": coverage["shadow_terminal_refs"],
        "candidate_handoff_validation_ref_or_NONE": runtime_ref(
            repo_root,
            paths["handoff"],
        ),
        "value_evidence_ref_or_NONE": runtime_ref(repo_root, paths["value"]),
        "coverage_reconciliation_ref_or_NONE": runtime_ref(
            repo_root,
            paths["coverage"],
        ),
        "reason_code": "PASS_CURRENT_EXACT_BASIS_FULL_RECONCILIATION",
        "created_at": second_terminal["ended_at"],
        "coverage_authority": False,
        "target_authority_generation": 0,
        "external_write_count": 0,
    }
    event["payload_digest"] = self_digest(event)
    materialize_exact(paths["event"], event)
    artifacts["event"] = event
    return artifacts


def target_event_path(br_root: Path, event_id: str) -> Path:
    return (
        br_root
        / "target_transitions"
        / SOURCE
        / LINEAGE
        / "events"
        / f"{event_id}.json"
    )


def apply_target_accept(
    repo_root: Path,
    br_root: Path,
    contract: dict[str, Any],
    artifacts: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any], Path]:
    semantic_key = f"{SOURCE}|{LINEAGE}|{CANDIDATE_ID}|GENESIS|1"
    suffix = hashlib.sha256(semantic_key.encode()).hexdigest()[:16]
    event_id = f"target-accept-g1-{suffix}"
    path = target_event_path(br_root, event_id)
    if path.is_file():
        event = load_json(path)
        validate_self_digest(event, "Sber TARGET_ACCEPT")
        if event.get("semantic_key") != semantic_key:
            raise SberCandidateBundleError("TARGET_ACCEPT semantic key drifted")
        return event, path

    assert_empty(
        br_root / "source_global" / SOURCE / "events",
        "Sber source-global stream",
    )
    assert_empty(
        br_root / "cutovers" / SOURCE / LINEAGE / "events",
        "Sber cutover stream",
    )
    if path.parent.exists() and any(path.parent.iterdir()):
        raise SberCandidateBundleError("Sber target stream is not genesis-empty")

    accepted_at = datetime.now(UTC)
    expiry = parse_timestamp(
        artifacts["revalidation"]["expires_at"],
        "revalidation.expires_at",
    )
    if accepted_at >= expiry:
        raise SberCandidateBundleError("Sber revalidation expired before TARGET_ACCEPT")

    paths = artifact_paths(br_root)
    start = load_json(candidate_root(br_root) / "candidate_start.json")
    event: dict[str, Any] = {
        "schema_version": 1,
        "event_type": "TARGET_ACCEPT",
        "status": "APPLIED",
        "target_accept_event_id": event_id,
        "semantic_key": semantic_key,
        "source_id": SOURCE,
        "coverage_target_lineage_id": LINEAGE,
        "candidate_validation_id": CANDIDATE_ID,
        "candidate_validation_basis_digest": start[
            "candidate_validation_basis_digest"
        ],
        "accepted_target_ref": CONTRACT_REF,
        "accepted_target_digest": jcs_sha256(contract["target"]),
        "target_authority_generation": 1,
        "latest_validation_pass_ref": runtime_ref(repo_root, paths["event"]),
        "latest_validation_pass_digest": artifacts["event"]["payload_digest"],
        "cutover_terminal_ref_or_GENESIS": "GENESIS",
        "lineage_mutation_fence_epoch_at_accept": 0,
        "initial_baseline_ref": runtime_ref(repo_root, paths["baseline"]),
        "initial_baseline_manifest_digest": artifacts["baseline"][
            "payload_digest"
        ],
        "initial_baseline_source": "CANDIDATE_BOOTSTRAP",
        "execution_plan_ref": CONTRACT_REF,
        "execution_plan_digest": jcs_sha256(contract["execution_plan"]),
        "handoff_consumer_acceptance_ref": runtime_ref(
            repo_root,
            paths["handoff"],
        ),
        "handoff_fingerprint": artifacts["handoff"]["handoff_fingerprint"],
        "seed_candidate_revalidation_ref_or_NONE": runtime_ref(
            repo_root,
            paths["revalidation"],
        ),
        "seed_shadow_evidence_refs": artifacts["event"][
            "candidate_shadow_evidence_refs"
        ],
        "seed_validation_expires_at_or_NONE": artifacts["revalidation"][
            "expires_at"
        ],
        "seed_max_successful_sweeps_or_NONE": 1,
        "value_evidence_ref": runtime_ref(repo_root, paths["value"]),
        "coverage_reconciliation_ref": runtime_ref(repo_root, paths["coverage"]),
        "accepted_at": iso(accepted_at),
        "coverage_authority": True,
        "production_mutation_authority": False,
        "automated_source_sweep_log_authority": False,
        "external_write_count": 0,
    }
    event["payload_digest"] = self_digest(event)
    materialize_exact(path, event)
    readback = load_json(path)
    if canonical_jcs_bytes(readback) != canonical_jcs_bytes(event):
        raise SberCandidateBundleError("Sber TARGET_ACCEPT read-back failed")
    return readback, path


def validate_current_heads(
    br_root: Path,
    target_event: dict[str, Any],
    target_path: Path,
) -> None:
    assert_empty(
        br_root / "source_global" / SOURCE / "events",
        "Sber source-global stream",
    )
    assert_empty(
        br_root / "cutovers" / SOURCE / LINEAGE / "events",
        "Sber cutover stream",
    )
    if not target_path.parent.is_dir():
        raise SberCandidateBundleError("Sber target stream missing")
    if sorted(target_path.parent.iterdir()) != [target_path]:
        raise SberCandidateBundleError("Sber target transition head drifted")
    observed = load_json(target_path)
    validate_self_digest(observed, "Sber TARGET_ACCEPT")
    if observed.get("payload_digest") != target_event.get("payload_digest"):
        raise SberCandidateBundleError("Sber TARGET_ACCEPT digest drifted")
    if observed.get("lineage_mutation_fence_epoch_at_accept") != 0:
        raise SberCandidateBundleError("Sber lineage mutation fence drifted")


def validate_current_trust(
    target_event: dict[str, Any],
    successful_sweeps: int,
    now: datetime,
) -> None:
    expiry = parse_timestamp(
        target_event["seed_validation_expires_at_or_NONE"],
        "target.seed_validation_expires_at_or_NONE",
    )
    if now.astimezone(UTC) >= expiry:
        raise SberCandidateBundleError("Sber effective trust is STALE_REVALIDATION")
    maximum = target_event["seed_max_successful_sweeps_or_NONE"]
    if successful_sweeps > maximum:
        raise SberCandidateBundleError("Sber seed successful-sweep limit exceeded")


def receipt_path(br_root: Path) -> Path:
    return br_root / "bundle_receipts" / "sber_candidate_genesis_v1.json"


def evaluate_and_apply(
    repo_root: Path,
    contract_path: Path,
    br_root: Path,
    apply: bool,
) -> dict[str, Any]:
    contract = load_json(contract_path)
    validate_contract(repo_root, contract)
    validate_pilot_evidence(repo_root, contract)

    final_path = receipt_path(br_root)
    if final_path.is_file():
        receipt = load_json(final_path)
        validate_self_digest(receipt, "Sber candidate bundle receipt")
        return {
            **receipt,
            "execution_result": "READBACK_NOOP",
            "receipt_path": str(final_path),
        }

    start_path = candidate_root(br_root) / "candidate_start.json"
    if start_path.is_file():
        observed_start = load_json(start_path)
        validate_self_digest(observed_start, "Sber candidate start")
    elif not apply:
        return {
            "schema_version": 1,
            "state": "READY_TO_APPLY_NOT_APPLIED",
            "candidate_validation_id": CANDIDATE_ID,
            "coverage_authority": False,
            "external_write_count": 0,
        }
    else:
        proposed_start = build_candidate_start(
            repo_root,
            contract_path,
            contract,
            datetime.now(UTC),
        )
        materialize_exact(start_path, proposed_start)

    if not apply:
        return {
            "schema_version": 1,
            "state": "READY_TO_APPLY_NOT_APPLIED",
            "candidate_validation_id": CANDIDATE_ID,
            "coverage_authority": False,
            "external_write_count": 0,
        }

    first = run_shadow_window(repo_root, br_root, contract, 1)
    enforce_shadow_separation(first[1], contract)
    second = run_shadow_window(repo_root, br_root, contract, 2)
    artifacts = build_candidate_artifacts(
        repo_root,
        br_root,
        contract,
        first,
        second,
    )
    target_event, target_path = apply_target_accept(
        repo_root,
        br_root,
        contract,
        artifacts,
    )
    validate_current_heads(br_root, target_event, target_path)
    validate_current_trust(target_event, 0, datetime.now(UTC))

    receipt: dict[str, Any] = {
        "schema_version": 1,
        "bundle_version": 1,
        "state": "PASS_SBER_CANDIDATE_GENESIS_BUNDLE",
        "source_id": SOURCE,
        "coverage_target_lineage_id": LINEAGE,
        "candidate_validation_id": CANDIDATE_ID,
        "candidate_validation_status": "VALIDATION_PASS",
        "shadow_window_count": 2,
        "target_accept_status": "APPLIED",
        "target_authority_generation": 1,
        "target_accept_event_id": target_event["target_accept_event_id"],
        "target_accept_event_digest": target_event["payload_digest"],
        "effective_trust_status": "TRUSTED_FOR_COVERAGE",
        "lineage_mutation_fence_epoch": 0,
        "coverage_authority": True,
        "production_delivery_mutation_count": 0,
        "consumer_mutation_count": 0,
        "source_sweep_log_mutation_count": 0,
        "pipeline_mutation_count": 0,
        "application_log_mutation_count": 0,
        "employer_site_write_count": 0,
        "external_write_count": 0,
        "readback_confirmed": True,
    }
    receipt["payload_digest"] = self_digest(receipt)
    materialize_exact(final_path, receipt)
    return {
        **receipt,
        "execution_result": "APPLIED",
        "receipt_path": str(final_path),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", required=True, type=Path)
    parser.add_argument("--contract", required=True, type=Path)
    parser.add_argument("--br-runtime-root", required=True, type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        result = evaluate_and_apply(
            args.repo_root.resolve(),
            args.contract.resolve(),
            args.br_runtime_root.resolve(),
            args.apply,
        )
    except (RuntimeError, OSError, KeyError, TypeError, ValueError) as exc:
        print(
            json.dumps(
                {"state": "FAILED_SAFE", "error": str(exc)},
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )
        return 2
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
