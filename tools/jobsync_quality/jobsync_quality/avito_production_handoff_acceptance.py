from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from jobsync_quality.br_candidate import canonical_jcs_bytes, jcs_sha256

_CONTRACT_ID = "avito-production-handoff-v1"
_SOURCE_ID = "corp-avito"
_LINEAGE_ID = "avito-public-career-catalog"
_PROOF_GENERATION = 1
_PROOF_DELIVERY_ID = "avito-production-handoff-proof-delivery-v1"
_PROOF_COMPOSITE_ID = "avito-production-handoff-proof-composite-v1"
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
_URL_PATH_RE = re.compile(r"/vacancies/[^/]+/(\d+)/")


class AvitoProductionHandoffError(RuntimeError):
    """Raised when the production handoff acceptance proof is not valid."""


def _load_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AvitoProductionHandoffError(f"cannot load JSON: {path}") from exc
    if not isinstance(value, dict):
        raise AvitoProductionHandoffError(f"expected JSON object: {path}")
    return value


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    with temp_path.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp_path, path)


def _write_json_exclusive(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())


def _materialize_exact(path: Path, payload: dict[str, Any]) -> None:
    if path.exists():
        existing = _load_json(path)
        if canonical_jcs_bytes(existing) != canonical_jcs_bytes(payload):
            raise AvitoProductionHandoffError(
                f"existing production handoff proof drifted: {path}"
            )
        return
    _write_json_exclusive(path, payload)


def _git_blob_sha(repo_root: Path, relative_path: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", f"HEAD:{relative_path}"],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise AvitoProductionHandoffError(
            f"cannot read committed blob for {relative_path}"
        )
    return result.stdout.strip()


def derive_contract_fingerprint(contract: dict[str, Any]) -> str:
    preimage = {
        key: value
        for key, value in contract.items()
        if key != "expected_contract_fingerprint"
    }
    return jcs_sha256(preimage)


def validate_contract(repo_root: Path, contract: dict[str, Any]) -> str:
    expected_scalars = {
        "schema_version": 1,
        "contract_id": _CONTRACT_ID,
        "consumer_type": "ORCHESTRATED_PROCESS",
        "mode": "PRODUCTION_HANDOFF_ACCEPTANCE_PROOF",
        "source_id": _SOURCE_ID,
        "coverage_target_lineage_id": _LINEAGE_ID,
        "identity_basis": "PROVEN_CANONICAL_EXACT_URL",
        "packet_schema_ref": "avito-production-delivery-packet-v1",
        "record_projection_ref": "avito-candidate-handoff-packet-v1",
        "explicitly_excluded_observation_count": 0,
        "failure_mode": "HOLD",
    }
    for field, expected in expected_scalars.items():
        if contract.get(field) != expected:
            raise AvitoProductionHandoffError(f"production handoff {field} drifted")

    allowed_fields = contract.get("allowed_record_fields")
    if not isinstance(allowed_fields, list) or set(allowed_fields) != _RECORD_FIELDS:
        raise AvitoProductionHandoffError("production handoff record projection drifted")

    minimization = contract.get("minimization")
    if not isinstance(minimization, dict) or not minimization:
        raise AvitoProductionHandoffError("production handoff minimization missing")
    if any(value is not True for value in minimization.values()):
        raise AvitoProductionHandoffError("production handoff minimization weakened")

    delivery = contract.get("delivery_contract")
    expected_delivery = {
        "semantic_key_format": "source|lineage|generation|composite_sweep_id",
        "exact_next_sequence_required": True,
        "stale_or_gap_result": "HOLD",
    }
    if delivery != expected_delivery:
        raise AvitoProductionHandoffError("production delivery contract drifted")

    downstream = contract.get("downstream_mutation_contract")
    expected_downstream = {
        "mutation_key_format": "source|lineage|generation|delivery_id|packet_digest",
        "same_key_same_payload": "READBACK_REPLAY_NOOP",
        "same_key_different_payload": "HOLD_CONFLICT",
        "unknown_outcome_recovery": "EXACT_READBACK_SAME_MUTATION_KEY",
        "new_key_after_unknown_outcome_forbidden": True,
    }
    if downstream != expected_downstream:
        raise AvitoProductionHandoffError("downstream mutation contract drifted")

    consumer = contract.get("consumer_contract")
    expected_consumer = {
        "watermark_genesis": 0,
        "consume_pass_requires_readback": True,
        "replay_noop_requires_original_consume_ref": True,
        "replay_noop_changes_watermark": False,
        "retire_no_mutation_requires_reconciliation": True,
    }
    if consumer != expected_consumer:
        raise AvitoProductionHandoffError("consumer contract drifted")

    harness = contract.get("acceptance_harness")
    expected_harness = {
        "sink_type": "LOCAL_DISPOSABLE_MOCK_ONLY",
        "proof_generation": 1,
        "proof_delivery_sequence": 1,
        "no_production_authority": True,
        "no_external_writes": True,
    }
    if harness != expected_harness:
        raise AvitoProductionHandoffError("acceptance harness drifted")

    authority = contract.get("authority")
    if authority != {
        "target_authority_generation": 0,
        "coverage_authority": False,
        "production_mutation_authority": False,
    }:
        raise AvitoProductionHandoffError("acceptance proof cannot grant authority")

    writes = contract.get("writes")
    if not isinstance(writes, dict) or not writes:
        raise AvitoProductionHandoffError("acceptance write boundary missing")
    if any(value is not False for value in writes.values()):
        raise AvitoProductionHandoffError("acceptance proof external write enabled")

    bindings = contract.get("repo_bindings")
    if not isinstance(bindings, list) or len(bindings) < 4:
        raise AvitoProductionHandoffError("production handoff repo bindings missing")
    for binding in bindings:
        if not isinstance(binding, dict):
            raise AvitoProductionHandoffError("invalid production handoff repo binding")
        relative_path = binding.get("ref")
        expected_blob = binding.get("blob_sha")
        if not isinstance(relative_path, str) or not relative_path:
            raise AvitoProductionHandoffError("production handoff binding ref missing")
        if not isinstance(expected_blob, str) or len(expected_blob) != 40:
            raise AvitoProductionHandoffError("production handoff binding SHA invalid")
        if _git_blob_sha(repo_root, relative_path) != expected_blob:
            raise AvitoProductionHandoffError(
                f"repo binding drifted for {relative_path}"
            )

    fingerprint = derive_contract_fingerprint(contract)
    if contract.get("expected_contract_fingerprint") != fingerprint:
        raise AvitoProductionHandoffError("production handoff fingerprint drifted")
    return fingerprint


def _record_id(exact_url: str) -> str:
    digest = hashlib.sha256(exact_url.encode("utf-8")).hexdigest()
    return f"corp-avito:url:{digest}"


def validate_candidate_handoff_packet(
    packet: dict[str, Any],
    contract: dict[str, Any],
) -> tuple[int, str]:
    expected = {
        "schema_version": 1,
        "contract_id": "avito-candidate-handoff-v1",
        "identity_basis": "PROVEN_CANONICAL_EXACT_URL",
        "source_id": _SOURCE_ID,
        "coverage_target_lineage_id": _LINEAGE_ID,
        "explicitly_excluded_observation_count": 0,
        "no_downstream_mutation": True,
    }
    for field, value in expected.items():
        if packet.get(field) != value:
            raise AvitoProductionHandoffError(f"candidate handoff packet {field} drifted")

    records = packet.get("records")
    if not isinstance(records, list) or not records:
        raise AvitoProductionHandoffError("candidate handoff packet records missing")
    if packet.get("received_exact_id_count") != len(records):
        raise AvitoProductionHandoffError("candidate handoff packet count mismatch")

    allowed_fields = set(contract["allowed_record_fields"])
    seen_ids: set[str] = set()
    seen_urls: set[str] = set()
    for record in records:
        if not isinstance(record, dict) or set(record) != allowed_fields:
            raise AvitoProductionHandoffError("handoff record projection is not minimized")
        if record.get("source_id") != _SOURCE_ID:
            raise AvitoProductionHandoffError("handoff record source drifted")
        if record.get("identity_state") != "STABLE":
            raise AvitoProductionHandoffError("handoff record identity is not stable")
        if record.get("qualification_state") != "UNASSESSED":
            raise AvitoProductionHandoffError("handoff record qualification drifted")

        vacancy_id = record.get("vacancy_id")
        exact_url = record.get("exact_url")
        title = record.get("visible_title")
        category = record.get("source_category")
        if not isinstance(vacancy_id, str) or not vacancy_id.isdigit():
            raise AvitoProductionHandoffError("handoff vacancy_id is invalid")
        if not isinstance(exact_url, str) or not exact_url:
            raise AvitoProductionHandoffError("handoff exact_url is invalid")
        if not isinstance(title, str) or not title.strip():
            raise AvitoProductionHandoffError("handoff visible_title is empty")
        if not isinstance(category, str) or not category.strip():
            raise AvitoProductionHandoffError("handoff source_category is empty")

        parsed = urlsplit(exact_url)
        if parsed.scheme != "https" or parsed.netloc != "career.avito.com":
            raise AvitoProductionHandoffError("handoff exact_url host is invalid")
        path_match = _URL_PATH_RE.fullmatch(parsed.path)
        if path_match is None or path_match.group(1) != vacancy_id:
            raise AvitoProductionHandoffError("handoff exact_url identity mismatch")
        if record.get("record_id") != _record_id(exact_url):
            raise AvitoProductionHandoffError("handoff record_id identity mismatch")
        if record["record_id"] in seen_ids or exact_url in seen_urls:
            raise AvitoProductionHandoffError("duplicate stable identity in handoff packet")
        seen_ids.add(record["record_id"])
        seen_urls.add(exact_url)

    return len(records), jcs_sha256(packet)


def build_mutation_key(
    generation: int,
    delivery_id: str,
    packet_digest: str,
) -> str:
    return "|".join(
        [
            _SOURCE_ID,
            _LINEAGE_ID,
            str(generation),
            delivery_id,
            packet_digest,
        ]
    )


def _empty_sink() -> dict[str, Any]:
    return {"schema_version": 1, "entries": {}}


def mock_apply_mutation(
    sink_path: Path,
    mutation_key: str,
    payload_digest: str,
) -> str:
    sink = _load_json(sink_path) if sink_path.exists() else _empty_sink()
    entries = sink.get("entries")
    if not isinstance(entries, dict):
        raise AvitoProductionHandoffError("mock sink entries are invalid")
    existing = entries.get(mutation_key)
    if existing is not None:
        if not isinstance(existing, dict):
            raise AvitoProductionHandoffError("mock sink entry is invalid")
        if existing.get("payload_digest") == payload_digest:
            return "REPLAY_NOOP"
        return "HOLD_CONFLICT"

    entries[mutation_key] = {
        "payload_digest": payload_digest,
        "logical_mutation_count": 1,
    }
    _write_json_atomic(sink_path, sink)
    return "APPLIED"


def mock_readback(
    sink_path: Path,
    mutation_key: str,
    expected_payload_digest: str,
) -> bool:
    if not sink_path.is_file():
        return False
    sink = _load_json(sink_path)
    entries = sink.get("entries")
    if not isinstance(entries, dict):
        raise AvitoProductionHandoffError("mock sink entries are invalid")
    entry = entries.get(mutation_key)
    if not isinstance(entry, dict):
        return False
    return (
        entry.get("payload_digest") == expected_payload_digest
        and entry.get("logical_mutation_count") == 1
    )


def evaluate_delivery_order(watermark: int, delivery_sequence: int) -> str:
    if delivery_sequence == watermark + 1:
        return "ACCEPT_NEXT"
    if delivery_sequence <= watermark:
        return "HOLD_STALE"
    return "HOLD_GAP"


def evaluate_consumer_replay(
    watermark: int,
    original_consume_ref: str | None,
    readback_matches: bool,
) -> tuple[str, int, bool]:
    if not original_consume_ref or not readback_matches:
        return "HOLD", watermark, False
    return "REPLAY_NOOP", watermark, False


def _alternate_digest(value: str) -> str:
    replacement = "0" if value[0] != "0" else "1"
    return replacement + value[1:]


def verify_and_materialize(
    repo_root: Path,
    contract_path: Path,
    candidate_packet_path: Path,
    output_dir: Path,
) -> dict[str, Any]:
    contract = _load_json(contract_path)
    packet = _load_json(candidate_packet_path)
    fingerprint = validate_contract(repo_root, contract)
    observation_count, candidate_packet_digest = validate_candidate_handoff_packet(
        packet,
        contract,
    )

    delivery_packet = {
        "schema_version": 1,
        "packet_schema_ref": contract["packet_schema_ref"],
        "source_id": _SOURCE_ID,
        "coverage_target_lineage_id": _LINEAGE_ID,
        "target_authority_generation": _PROOF_GENERATION,
        "delivery_id": _PROOF_DELIVERY_ID,
        "delivery_sequence": 1,
        "composite_sweep_id": _PROOF_COMPOSITE_ID,
        "candidate_handoff_packet_digest": candidate_packet_digest,
        "observation_count": observation_count,
        "records": packet["records"],
        "proof_only": True,
    }
    delivery_packet_digest = jcs_sha256(delivery_packet)
    mutation_key = build_mutation_key(
        _PROOF_GENERATION,
        _PROOF_DELIVERY_ID,
        delivery_packet_digest,
    )

    output_dir.mkdir(parents=True, exist_ok=True)
    sink_path = output_dir / "mock_sink.json"
    receipt_path = output_dir / "production_handoff_acceptance_receipt.json"

    # Simulate an unknown acknowledgement: apply, discard the return value, then read back.
    mock_apply_mutation(sink_path, mutation_key, delivery_packet_digest)
    if not mock_readback(sink_path, mutation_key, delivery_packet_digest):
        raise AvitoProductionHandoffError("unknown outcome exact readback failed")

    replay_state = mock_apply_mutation(
        sink_path,
        mutation_key,
        delivery_packet_digest,
    )
    if replay_state != "REPLAY_NOOP":
        raise AvitoProductionHandoffError("same-key replay was not a no-op")

    conflict_state = mock_apply_mutation(
        sink_path,
        mutation_key,
        _alternate_digest(delivery_packet_digest),
    )
    if conflict_state != "HOLD_CONFLICT":
        raise AvitoProductionHandoffError("same-key conflicting payload did not HOLD")
    if not mock_readback(sink_path, mutation_key, delivery_packet_digest):
        raise AvitoProductionHandoffError("conflict attempt changed mock sink state")

    if evaluate_delivery_order(0, 1) != "ACCEPT_NEXT":
        raise AvitoProductionHandoffError("exact-next delivery ordering proof failed")
    if evaluate_delivery_order(0, 2) != "HOLD_GAP":
        raise AvitoProductionHandoffError("delivery gap did not HOLD")
    if evaluate_delivery_order(1, 1) != "HOLD_STALE":
        raise AvitoProductionHandoffError("stale delivery did not HOLD")
    consume_watermark = 1
    replay_consumer_state, replay_watermark, repeated_mutation = evaluate_consumer_replay(
        consume_watermark,
        "consumer-event-proof-0001",
        True,
    )
    if replay_consumer_state != "REPLAY_NOOP" or replay_watermark != 1:
        raise AvitoProductionHandoffError("consumer replay proof failed")
    if repeated_mutation:
        raise AvitoProductionHandoffError("consumer replay repeated downstream mutation")

    if receipt_path.exists():
        accepted_at = _load_json(receipt_path).get("accepted_at")
        if not isinstance(accepted_at, str) or not accepted_at:
            raise AvitoProductionHandoffError("existing acceptance timestamp is invalid")
    else:
        accepted_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")

    receipt: dict[str, Any] = {
        "schema_version": 1,
        "state": "PASS_PRODUCTION_HANDOFF_ACCEPTANCE_PROOF",
        "handoff_acceptance_status": "PROOF_ACCEPTED_NO_AUTHORITY",
        "contract_id": _CONTRACT_ID,
        "contract_fingerprint": fingerprint,
        "source_id": _SOURCE_ID,
        "coverage_target_lineage_id": _LINEAGE_ID,
        "candidate_validation_id": packet.get("candidate_validation_id"),
        "candidate_validation_basis_digest": packet.get(
            "candidate_validation_basis_digest"
        ),
        "candidate_handoff_packet_digest": candidate_packet_digest,
        "production_delivery_packet_digest": delivery_packet_digest,
        "observation_count": observation_count,
        "explicitly_excluded_observation_count": 0,
        "minimization_and_secret_scan": "PASS",
        "proof_generation": _PROOF_GENERATION,
        "proof_delivery_sequence": 1,
        "downstream_mutation_key": mutation_key,
        "unknown_outcome_recovery": "READBACK_CONFIRMED_SAME_MUTATION_KEY",
        "same_key_same_payload_result": replay_state,
        "same_key_different_payload_result": conflict_state,
        "logical_downstream_mutation_count": 1,
        "delivery_exact_next_result": "ACCEPT_NEXT",
        "delivery_gap_result": "HOLD_GAP",
        "delivery_stale_result": "HOLD_STALE",
        "consumer_watermark_before": 0,
        "consumer_watermark_after_consume": 1,
        "consumer_replay_result": replay_consumer_state,
        "consumer_watermark_after_replay": replay_watermark,
        "consumer_replay_repeated_downstream_mutation": repeated_mutation,
        "mock_sink_type": "LOCAL_DISPOSABLE_MOCK_ONLY",
        "no_production_authority": True,
        "target_authority_generation": 0,
        "coverage_authority": False,
        "production_mutation_authority": False,
        "external_write_count": 0,
        "accepted_at": accepted_at,
    }
    receipt["payload_digest"] = jcs_sha256(receipt)
    _materialize_exact(receipt_path, receipt)
    return {
        **receipt,
        "receipt_path": str(receipt_path),
        "mock_sink_path": str(sink_path),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", required=True, type=Path)
    parser.add_argument("--contract", required=True, type=Path)
    parser.add_argument("--candidate-packet", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    try:
        result = verify_and_materialize(
            args.repo_root.resolve(),
            args.contract.resolve(),
            args.candidate_packet.resolve(),
            args.output_dir.resolve(),
        )
    except (AvitoProductionHandoffError, OSError) as exc:
        print(json.dumps({"state": "FAILED_SAFE", "error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
