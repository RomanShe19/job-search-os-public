from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from jobsync_quality.br_candidate import (
    CandidateValidationError,
    build_candidate_start,
    canonical_jcs_bytes,
    derive_candidate_basis_digest,
    jcs_sha256,
    validate_candidate_basis,
    validate_candidate_basis_repo_bindings,
    validate_candidate_start,
)

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_CATEGORY_PATH_RE = re.compile(r"^/vacancies/([^/]+)/$")
_DETAIL_PATH_RE = re.compile(r"^/vacancies/([^/]+)/([0-9]+)/$")
_SECRET_VALUE_RE = re.compile(
    r"(?i)(authorization\s*:|set-cookie\s*:|cookie\s*:|bearer\s+[a-z0-9._-]+)"
)
_RECORD_FIELDS = {
    "record_id",
    "source_id",
    "vacancy_id",
    "exact_url",
    "visible_title",
    "source_category",
    "identity_state",
    "qualification_state",
}
_PACKET_FIELDS = {
    "schema_version",
    "pilot_id",
    "run_id",
    "source_name",
    "source_url",
    "preselection_basis",
    "root_total",
    "category_count",
    "vacancy_count",
    "categories",
    "vacancies",
}
_CATEGORY_FIELDS = {
    "name",
    "url",
    "expected_count",
    "observed_count",
    "response_sha256",
}
_VACANCY_FIELDS = {"category", "title", "url", "vacancy_id"}
_WRITE_FIELDS = {"pipeline", "application_log", "source_sweep_log", "employer_site"}
_FORBIDDEN_FIELD_TOKENS = {
    "authorization",
    "cookie",
    "set-cookie",
    "session",
    "raw_html",
    "response_body",
    "html",
    "application_payload",
}


class CandidateHandoffError(ValueError):
    """Raised when candidate handoff/baseline evidence is unsafe or inconsistent."""


def _load_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CandidateHandoffError(f"cannot load JSON: {path}") from exc
    if not isinstance(value, dict):
        raise CandidateHandoffError(f"expected JSON object: {path}")
    return value


def _sha256_file(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as exc:
        raise CandidateHandoffError(f"cannot hash file: {path}") from exc


def _require_string(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CandidateHandoffError(f"{field} must be a non-empty string")
    return value.strip()


def _require_int(value: Any, field: str, *, minimum: int = 0) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise CandidateHandoffError(f"{field} must be an integer >= {minimum}")
    return value


def _require_sha256(value: Any, field: str) -> str:
    text = _require_string(value, field)
    if _SHA256_RE.fullmatch(text) is None:
        raise CandidateHandoffError(f"{field} must be a SHA-256 digest")
    return text


def _write_json_exclusive(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())


def _validate_minimized_input(value: Any, field: str = "$") -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            lowered = str(key).casefold()
            if lowered in _FORBIDDEN_FIELD_TOKENS:
                raise CandidateHandoffError(f"forbidden field in handoff input: {field}.{key}")
            _validate_minimized_input(item, f"{field}.{key}")
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _validate_minimized_input(item, f"{field}[{index}]")
        return
    if isinstance(value, str) and _SECRET_VALUE_RE.search(value):
        raise CandidateHandoffError(f"secret-like value in handoff input: {field}")


def _exact_url_record_id(url: str) -> str:
    digest = hashlib.sha256(url.encode("utf-8", errors="strict")).hexdigest()
    return f"corp-avito:url:{digest}"


def validate_contract(contract: dict[str, Any]) -> str:
    expected_scalars = {
        "schema_version": 1,
        "contract_id": "avito-candidate-handoff-v1",
        "consumer_type": "ORCHESTRATED_PROCESS",
        "mode": "NON_MUTATING_CANDIDATE_VALIDATION",
        "source_id": "corp-avito",
        "coverage_target_lineage_id": "avito-public-career-catalog",
        "identity_basis": "PROVEN_CANONICAL_EXACT_URL",
        "record_id_format": "corp-avito:url:<sha256(exact_url UTF-8)>",
        "identity_state": "STABLE",
        "qualification_state": "UNASSESSED",
        "explicitly_excluded_observation_count": 0,
        "no_downstream_mutation": True,
    }
    for field, expected in expected_scalars.items():
        if contract.get(field) != expected:
            raise CandidateHandoffError(f"handoff contract {field} drifted")

    allowed = contract.get("allowed_record_fields")
    if (
        not isinstance(allowed, list)
        or len(allowed) != len(_RECORD_FIELDS)
        or set(allowed) != _RECORD_FIELDS
    ):
        raise CandidateHandoffError("handoff record field allowlist drifted")

    writes = contract.get("writes")
    if not isinstance(writes, dict) or set(writes) != _WRITE_FIELDS:
        raise CandidateHandoffError("candidate handoff write fields drifted")
    if any(writes[field] is not False for field in _WRITE_FIELDS):
        raise CandidateHandoffError("candidate handoff write flags must all be false")

    shadow = contract.get("shadow_policy")
    if not isinstance(shadow, dict):
        raise CandidateHandoffError("shadow_policy must be an object")
    if shadow.get("policy_id") != "avito-candidate-shadow-policy-v1":
        raise CandidateHandoffError("unexpected shadow policy")
    if shadow.get("required_successful_windows") != 2:
        raise CandidateHandoffError("shadow policy must require two windows")
    if shadow.get("minimum_start_separation_minutes") != 30:
        raise CandidateHandoffError("shadow separation must remain 30 minutes")

    revalidation = contract.get("revalidation_policy")
    if not isinstance(revalidation, dict):
        raise CandidateHandoffError("revalidation_policy must be an object")
    if revalidation.get("policy_id") != "avito-candidate-revalidation-policy-v1":
        raise CandidateHandoffError("unexpected revalidation policy")
    if revalidation.get("ttl_minutes") != 1440:
        raise CandidateHandoffError("revalidation TTL must remain 1440 minutes")
    if revalidation.get("max_successful_sweeps_after_anchor") != 1:
        raise CandidateHandoffError("revalidation sweep limit must remain one")

    expected = _require_sha256(
        contract.get("expected_contract_fingerprint"),
        "expected_contract_fingerprint",
    )
    preimage = {
        key: value
        for key, value in contract.items()
        if key != "expected_contract_fingerprint"
    }
    observed = jcs_sha256(preimage)
    if observed != expected:
        raise CandidateHandoffError("handoff contract fingerprint drifted")
    return observed


def validate_basis_for_handoff(
    repo_root: Path,
    basis: dict[str, Any],
    contract: dict[str, Any],
) -> None:
    try:
        validate_candidate_basis(basis)
        validate_candidate_basis_repo_bindings(repo_root, basis)
    except CandidateValidationError as exc:
        raise CandidateHandoffError(str(exc)) from exc
    fingerprint = validate_contract(contract)
    if basis.get("candidate_validation_id") != (
        "cv-avito-public-career-catalog-20260918-v2"
    ):
        raise CandidateHandoffError("candidate handoff requires the v2 candidate epoch")
    handoff = basis.get("handoff")
    if not isinstance(handoff, dict):
        raise CandidateHandoffError("basis handoff must be an object")
    if handoff.get("handoff_fingerprint") != fingerprint:
        raise CandidateHandoffError("candidate basis handoff fingerprint mismatch")
    if handoff.get("identity_basis") != "PROVEN_CANONICAL_EXACT_URL":
        raise CandidateHandoffError("candidate basis identity basis mismatch")
    if handoff.get("explicitly_excluded_observation_count") != 0:
        raise CandidateHandoffError("candidate basis cannot exclude observations")


def validate_binding(
    binding: dict[str, Any],
    packet_path: Path,
    reconciliation_path: Path,
) -> None:
    if binding.get("schema_version") != 1:
        raise CandidateHandoffError("reconciled packet binding schema_version must be 1")
    if _sha256_file(packet_path) != binding.get("candidate_packet_sha256"):
        raise CandidateHandoffError("candidate packet file digest mismatch")
    if _sha256_file(reconciliation_path) != binding.get("reconciliation_receipt_sha256"):
        raise CandidateHandoffError("reconciliation receipt file digest mismatch")


def validate_reconciliation(
    reconciliation: dict[str, Any],
    binding: dict[str, Any],
) -> None:
    if reconciliation.get("state") != "RECONCILED_EXACT":
        raise CandidateHandoffError("reconciliation state must be RECONCILED_EXACT")
    scalar_fields = {
        "pilot_run_id": "pilot_run_id",
        "reconciliation_id": "reconciliation_id",
        "candidate_packet_sha256": "candidate_packet_sha256",
        "root_total": "expected_root_total",
        "category_count": "expected_category_count",
        "exact_url_count": "expected_exact_url_count",
        "exact_id_count": "expected_exact_id_count",
        "missing_count": "expected_missing_count",
        "extra_count": "expected_extra_count",
        "external_write_count": "expected_external_write_count",
    }
    for receipt_field, binding_field in scalar_fields.items():
        if reconciliation.get(receipt_field) != binding.get(binding_field):
            raise CandidateHandoffError(
                f"reconciliation {receipt_field} does not match accepted binding"
            )
    _require_string(reconciliation.get("ended_at"), "reconciliation.ended_at")


def _validate_category_url(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname != "career.avito.com":
        raise CandidateHandoffError("candidate category URL is not official HTTPS")
    match = _CATEGORY_PATH_RE.fullmatch(parsed.path)
    if match is None or parsed.query or parsed.fragment:
        raise CandidateHandoffError("candidate category URL is not canonical")
    return match.group(1)


def _validate_detail_url(url: str, vacancy_id: str, expected_slug: str) -> None:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname != "career.avito.com":
        raise CandidateHandoffError("vacancy URL must use official Avito HTTPS host")
    match = _DETAIL_PATH_RE.fullmatch(parsed.path)
    if match is None or match.group(2) != vacancy_id:
        raise CandidateHandoffError("vacancy URL does not match vacancy_id")
    if match.group(1) != expected_slug:
        raise CandidateHandoffError("vacancy URL category route mismatch")
    if parsed.query or parsed.fragment:
        raise CandidateHandoffError("vacancy URL must be canonical without query/fragment")


def validate_candidate_packet(
    packet: dict[str, Any],
    binding: dict[str, Any],
) -> list[dict[str, str]]:
    _validate_minimized_input(packet)
    if set(packet) != _PACKET_FIELDS:
        raise CandidateHandoffError("candidate packet top-level fields drifted")
    if packet.get("schema_version") != 1:
        raise CandidateHandoffError("candidate packet schema_version must be 1")
    if packet.get("run_id") != binding.get("pilot_run_id"):
        raise CandidateHandoffError("candidate packet run_id mismatch")
    if packet.get("source_name") != "Avito":
        raise CandidateHandoffError("candidate packet source_name mismatch")
    if packet.get("source_url") != "https://career.avito.com/vacancies/":
        raise CandidateHandoffError("candidate packet source_url mismatch")
    preselection = _require_string(packet.get("preselection_basis"), "preselection_basis")
    if "no semantic prefilter" not in preselection:
        raise CandidateHandoffError("candidate packet unexpectedly applies semantic prefilter")

    root_total = _require_int(packet.get("root_total"), "root_total", minimum=1)
    category_count = _require_int(packet.get("category_count"), "category_count", minimum=1)
    vacancy_count = _require_int(packet.get("vacancy_count"), "vacancy_count", minimum=1)
    if root_total != binding.get("expected_root_total"):
        raise CandidateHandoffError("candidate packet root_total mismatch")
    if category_count != binding.get("expected_category_count"):
        raise CandidateHandoffError("candidate packet category_count mismatch")
    if vacancy_count != binding.get("expected_exact_id_count"):
        raise CandidateHandoffError("candidate packet vacancy_count mismatch")

    categories = packet.get("categories")
    if not isinstance(categories, list) or len(categories) != category_count:
        raise CandidateHandoffError("candidate packet categories cardinality mismatch")
    category_expected: dict[str, int] = {}
    category_slug: dict[str, str] = {}
    for category in categories:
        if not isinstance(category, dict) or set(category) != _CATEGORY_FIELDS:
            raise CandidateHandoffError("candidate packet category fields drifted")
        name = _require_string(category.get("name"), "category.name")
        if name in category_expected:
            raise CandidateHandoffError("candidate packet category names must be unique")
        expected = _require_int(category.get("expected_count"), "expected_count", minimum=1)
        observed = _require_int(category.get("observed_count"), "observed_count", minimum=1)
        if expected != observed:
            raise CandidateHandoffError("candidate packet category count mismatch")
        _require_sha256(category.get("response_sha256"), "category.response_sha256")
        url = _require_string(category.get("url"), "category.url")
        category_slug[name] = _validate_category_url(url)
        category_expected[name] = observed

    vacancies = packet.get("vacancies")
    if not isinstance(vacancies, list) or len(vacancies) != vacancy_count:
        raise CandidateHandoffError("candidate packet vacancies cardinality mismatch")
    seen_ids: set[str] = set()
    seen_urls: set[str] = set()
    category_actual = {name: 0 for name in category_expected}
    normalized: list[dict[str, str]] = []
    for vacancy in vacancies:
        if not isinstance(vacancy, dict) or set(vacancy) != _VACANCY_FIELDS:
            raise CandidateHandoffError("candidate vacancy fields drifted")
        category = _require_string(vacancy.get("category"), "vacancy.category")
        if category not in category_expected:
            raise CandidateHandoffError("candidate vacancy references unknown category")
        title = _require_string(vacancy.get("title"), "vacancy.title")
        url = _require_string(vacancy.get("url"), "vacancy.url")
        vacancy_id = _require_string(vacancy.get("vacancy_id"), "vacancy.vacancy_id")
        if not vacancy_id.isdigit():
            raise CandidateHandoffError("vacancy_id must contain digits only")
        _validate_detail_url(url, vacancy_id, category_slug[category])
        if vacancy_id in seen_ids or url in seen_urls:
            raise CandidateHandoffError("candidate packet contains duplicate exact identity")
        seen_ids.add(vacancy_id)
        seen_urls.add(url)
        category_actual[category] += 1
        normalized.append(
            {
                "category": category,
                "title": title,
                "url": url,
                "vacancy_id": vacancy_id,
            }
        )
    if category_actual != category_expected:
        raise CandidateHandoffError("candidate packet category accounting does not reconcile")
    if len(seen_ids) != root_total or len(seen_urls) != root_total:
        raise CandidateHandoffError("candidate packet exact identity union mismatch")
    return sorted(normalized, key=lambda item: item["url"])


def build_handoff_packet(
    vacancies: list[dict[str, str]],
    basis: dict[str, Any],
    binding: dict[str, Any],
) -> dict[str, Any]:
    records = []
    for vacancy in vacancies:
        record = {
            "record_id": _exact_url_record_id(vacancy["url"]),
            "source_id": "corp-avito",
            "vacancy_id": vacancy["vacancy_id"],
            "exact_url": vacancy["url"],
            "visible_title": vacancy["title"],
            "source_category": vacancy["category"],
            "identity_state": "STABLE",
            "qualification_state": "UNASSESSED",
        }
        if set(record) != _RECORD_FIELDS:
            raise CandidateHandoffError("handoff record projection drifted")
        records.append(record)
    return {
        "schema_version": 1,
        "contract_id": "avito-candidate-handoff-v1",
        "identity_basis": "PROVEN_CANONICAL_EXACT_URL",
        "candidate_validation_id": basis["candidate_validation_id"],
        "candidate_validation_basis_digest": derive_candidate_basis_digest(basis),
        "source_id": basis["source_id"],
        "coverage_target_lineage_id": basis["coverage_target_lineage_id"],
        "pilot_run_id": binding["pilot_run_id"],
        "reconciliation_id": binding["reconciliation_id"],
        "received_exact_id_count": len(records),
        "explicitly_excluded_observation_count": 0,
        "no_downstream_mutation": True,
        "records": records,
    }


def build_handoff_manifest(handoff_packet: dict[str, Any]) -> dict[str, Any]:
    mappings = [
        {
            "record_id": record["record_id"],
            "handoff_projection_digest": jcs_sha256(record),
        }
        for record in handoff_packet["records"]
    ]
    return {
        "schema_version": 1,
        "candidate_validation_id": handoff_packet["candidate_validation_id"],
        "source_id": handoff_packet["source_id"],
        "identity_basis": handoff_packet["identity_basis"],
        "manifest_count": len(mappings),
        "stable_identity_count": len(mappings),
        "provisional_identity_count": 0,
        "unresolved_identity_count": 0,
        "explicitly_excluded_observation_count": 0,
        "mappings": mappings,
    }


def build_candidate_baseline(
    handoff_packet: dict[str, Any],
    manifest: dict[str, Any],
) -> dict[str, Any]:
    digest_by_record = {
        mapping["record_id"]: mapping["handoff_projection_digest"]
        for mapping in manifest["mappings"]
    }
    entries = [
        {
            "stable_identity": record["record_id"],
            "exact_url": record["exact_url"],
            "observed_vacancy_id": record["vacancy_id"],
            "material_projection_digest": digest_by_record[record["record_id"]],
            "change_state": "CHANGE_UNKNOWN",
        }
        for record in handoff_packet["records"]
    ]
    return {
        "schema_version": 1,
        "baseline_type": "CANDIDATE_BOOTSTRAP",
        "identity_basis": "PROVEN_CANONICAL_EXACT_URL",
        "candidate_validation_id": handoff_packet["candidate_validation_id"],
        "source_id": handoff_packet["source_id"],
        "coverage_target_lineage_id": handoff_packet["coverage_target_lineage_id"],
        "stable_identity_count": len(entries),
        "provisional_identity_count": 0,
        "unresolved_identity_count": 0,
        "entries": entries,
        "coverage_authority": False,
    }


def build_validation_receipt(
    basis: dict[str, Any],
    contract: dict[str, Any],
    binding: dict[str, Any],
    candidate_start: dict[str, Any],
    handoff_packet: dict[str, Any],
    manifest: dict[str, Any],
    baseline: dict[str, Any],
    created_at: str,
) -> dict[str, Any]:
    receipt = {
        "schema_version": 1,
        "state": "PASS_NON_MUTATING_HANDOFF_BASELINE_SEED",
        "candidate_status": "UNVALIDATED_SHADOW_PENDING",
        "candidate_validation_id": basis["candidate_validation_id"],
        "candidate_validation_basis_digest": derive_candidate_basis_digest(basis),
        "candidate_start_digest": candidate_start["start_payload_digest"],
        "handoff_contract_fingerprint": contract["expected_contract_fingerprint"],
        "identity_basis": "PROVEN_CANONICAL_EXACT_URL",
        "pilot_run_id": binding["pilot_run_id"],
        "reconciliation_id": binding["reconciliation_id"],
        "candidate_packet_sha256": binding["candidate_packet_sha256"],
        "reconciliation_receipt_sha256": binding["reconciliation_receipt_sha256"],
        "handoff_packet_digest": jcs_sha256(handoff_packet),
        "handoff_manifest_digest": jcs_sha256(manifest),
        "candidate_baseline_digest": jcs_sha256(baseline),
        "received_exact_id_count": handoff_packet["received_exact_id_count"],
        "manifest_count": manifest["manifest_count"],
        "stable_identity_count": baseline["stable_identity_count"],
        "explicitly_excluded_observation_count": 0,
        "shadow_successful_window_count": 0,
        "required_shadow_window_count": contract["shadow_policy"][
            "required_successful_windows"
        ],
        "no_downstream_mutation": True,
        "target_authority_generation": 0,
        "coverage_authority": False,
        "external_write_count": 0,
        "created_at": created_at,
    }
    receipt["payload_digest"] = jcs_sha256(receipt)
    return receipt


def build_bundle(
    basis: dict[str, Any],
    contract: dict[str, Any],
    binding: dict[str, Any],
    packet: dict[str, Any],
    reconciliation: dict[str, Any],
    created_at: str,
) -> dict[str, dict[str, Any]]:
    validate_contract(contract)
    try:
        validate_candidate_basis(basis)
    except CandidateValidationError as exc:
        raise CandidateHandoffError(str(exc)) from exc
    vacancies = validate_candidate_packet(packet, binding)
    validate_reconciliation(reconciliation, binding)
    candidate_start = build_candidate_start(basis, created_at)
    validate_candidate_start(candidate_start, basis)
    handoff_packet = build_handoff_packet(vacancies, basis, binding)
    manifest = build_handoff_manifest(handoff_packet)
    baseline = build_candidate_baseline(handoff_packet, manifest)
    receipt = build_validation_receipt(
        basis,
        contract,
        binding,
        candidate_start,
        handoff_packet,
        manifest,
        baseline,
        created_at,
    )
    return {
        "candidate_start": candidate_start,
        "handoff_packet": handoff_packet,
        "handoff_manifest": manifest,
        "candidate_baseline": baseline,
        "validation_receipt": receipt,
    }


def _artifact_paths(output_dir: Path) -> dict[str, Path]:
    return {
        "candidate_start": output_dir / "candidate_start.json",
        "handoff_packet": output_dir / "candidate_handoff_packet.json",
        "handoff_manifest": output_dir / "candidate_handoff_manifest.json",
        "candidate_baseline": output_dir / "candidate_baseline.json",
        "validation_receipt": output_dir / "handoff_validation_receipt.json",
    }


def _load_existing_created_at(paths: dict[str, Path]) -> str | None:
    receipt_path = paths["validation_receipt"]
    if not receipt_path.exists():
        return None
    receipt = _load_json(receipt_path)
    return _require_string(receipt.get("created_at"), "existing receipt created_at")


def _assert_existing_matches(
    paths: dict[str, Path],
    bundle: dict[str, dict[str, Any]],
) -> None:
    for name, path in paths.items():
        if not path.is_file():
            raise CandidateHandoffError(f"partial existing handoff artifact set: missing {path}")
        existing = _load_json(path)
        if canonical_jcs_bytes(existing) != canonical_jcs_bytes(bundle[name]):
            raise CandidateHandoffError(f"existing handoff artifact drifted: {path}")


def materialize_bundle(
    output_dir: Path,
    bundle: dict[str, dict[str, Any]],
) -> None:
    paths = _artifact_paths(output_dir)
    if any(path.exists() for path in paths.values()):
        _assert_existing_matches(paths, bundle)
        return
    for name, path in paths.items():
        _write_json_exclusive(path, bundle[name])


def verify_and_materialize(
    repo_root: Path,
    basis_path: Path,
    contract_path: Path,
    binding_path: Path,
    packet_path: Path,
    reconciliation_path: Path,
    output_dir: Path,
) -> dict[str, Any]:
    basis = _load_json(basis_path)
    contract = _load_json(contract_path)
    binding = _load_json(binding_path)
    packet = _load_json(packet_path)
    reconciliation = _load_json(reconciliation_path)
    validate_basis_for_handoff(repo_root, basis, contract)
    validate_binding(binding, packet_path, reconciliation_path)

    paths = _artifact_paths(output_dir)
    created_at = _load_existing_created_at(paths)
    if created_at is None:
        created_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    bundle = build_bundle(
        basis,
        contract,
        binding,
        packet,
        reconciliation,
        created_at,
    )
    materialize_bundle(output_dir, bundle)
    receipt = bundle["validation_receipt"]
    return {
        "state": receipt["state"],
        "candidate_status": receipt["candidate_status"],
        "candidate_validation_id": receipt["candidate_validation_id"],
        "candidate_validation_basis_digest": receipt[
            "candidate_validation_basis_digest"
        ],
        "candidate_start_digest": receipt["candidate_start_digest"],
        "identity_basis": receipt["identity_basis"],
        "received_exact_id_count": receipt["received_exact_id_count"],
        "manifest_count": receipt["manifest_count"],
        "stable_identity_count": receipt["stable_identity_count"],
        "candidate_baseline_digest": receipt["candidate_baseline_digest"],
        "handoff_manifest_digest": receipt["handoff_manifest_digest"],
        "shadow_successful_window_count": receipt["shadow_successful_window_count"],
        "required_shadow_window_count": receipt["required_shadow_window_count"],
        "no_downstream_mutation": receipt["no_downstream_mutation"],
        "target_authority_generation": receipt["target_authority_generation"],
        "coverage_authority": receipt["coverage_authority"],
        "external_write_count": receipt["external_write_count"],
        "output_dir": str(output_dir),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", required=True, type=Path)
    parser.add_argument("--basis", required=True, type=Path)
    parser.add_argument("--contract", required=True, type=Path)
    parser.add_argument("--binding", required=True, type=Path)
    parser.add_argument("--candidate-packet", required=True, type=Path)
    parser.add_argument("--reconciliation-receipt", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    try:
        result = verify_and_materialize(
            args.repo_root.resolve(),
            args.basis.resolve(),
            args.contract.resolve(),
            args.binding.resolve(),
            args.candidate_packet.resolve(),
            args.reconciliation_receipt.resolve(),
            args.output_dir.resolve(),
        )
    except (CandidateHandoffError, CandidateValidationError) as exc:
        print(json.dumps({"state": "FAILED_SAFE", "error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
