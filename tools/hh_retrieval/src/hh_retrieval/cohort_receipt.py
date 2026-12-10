from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

from .qualification_state import atomic_write_json
from .qualification_work_state import QualificationWorkStateError

RECEIPT_SCHEMA_VERSION = 1
MAX_RECEIPT_BYTES = 64 * 1024
_LIFECYCLE_STATES = frozenset({"ACTIVE", "SEMANTIC_COMPLETE", "STOPPED_SAFE", "COMPLETE"})


class CohortReceiptError(QualificationWorkStateError):
    pass


@dataclass(frozen=True, slots=True)
class CohortReceiptWrite:
    index_ref: str
    receipt_digest: str
    completed_ref: str | None


def build_cohort_receipt(
    cohort: Mapping[str, object],
    *,
    verification_resolved: int,
    verification_pending: int,
    verification_no_target: int,
    network_blocker_reason: str | None = None,
) -> dict[str, object]:
    versions_raw = cohort.get("candidate_versions")
    if not isinstance(versions_raw, Sequence) or isinstance(versions_raw, (str, bytes)):
        raise CohortReceiptError("Cohort receipt candidate_versions are invalid.")
    versions = tuple(versions_raw)
    source_count = len(versions)
    if source_count <= 0:
        raise CohortReceiptError("Cohort receipt requires a non-empty CandidateBatch.")
    semantic_completed = sum(
        isinstance(item, Mapping) and item.get("coverage_state") == "SEMANTIC_COMPLETED"
        for item in versions
    )
    semantic_pending = sum(
        isinstance(item, Mapping) and item.get("coverage_state") == "PENDING"
        for item in versions
    )
    history_exclusions = sum(
        isinstance(item, Mapping) and item.get("coverage_state") == "HISTORY_DUPLICATE"
        for item in versions
    )
    if semantic_completed + semantic_pending + history_exclusions != source_count:
        raise CohortReceiptError("Cohort receipt failed semantic conservation.")
    for label, value in (
        ("verification_resolved", verification_resolved),
        ("verification_pending", verification_pending),
        ("verification_no_target", verification_no_target),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise CohortReceiptError(f"Cohort receipt {label} is invalid.")

    saved_lifecycle = cohort.get("lifecycle_state")
    if saved_lifecycle == "STOPPED_SAFE":
        lifecycle = "STOPPED_SAFE"
    elif semantic_pending:
        lifecycle = "ACTIVE"
    elif verification_pending:
        lifecycle = "STOPPED_SAFE" if network_blocker_reason is not None else "SEMANTIC_COMPLETE"
    else:
        lifecycle = "COMPLETE"

    payload: dict[str, object] = {
        "schema_version": RECEIPT_SCHEMA_VERSION,
        "cohort_id": _safe_id(cohort.get("cohort_id"), "cohort_id"),
        "source_operation_id": _safe_id(
            cohort.get("source_operation_id"), "source_operation_id"
        ),
        "source_retrieval_run_id": _safe_id(
            cohort.get("source_retrieval_run_id"), "source_retrieval_run_id"
        ),
        "source_epoch_id": _safe_id(cohort.get("source_epoch_id"), "source_epoch_id"),
        "source_candidate_batch_ref": _bounded_text(
            cohort.get("source_candidate_batch_ref"), "source_candidate_batch_ref"
        ),
        "source_candidate_batch_digest": _sha256(cohort.get("source_candidate_batch_digest")),
        "operational_contract_ref": _sha256(cohort.get("operational_contract_ref")),
        "source_candidate_count": source_count,
        "exact_history_exclusions": history_exclusions,
        "semantic_completed": semantic_completed,
        "semantic_pending": semantic_pending,
        "verification_resolved": verification_resolved,
        "verification_pending": verification_pending,
        "verification_no_target": verification_no_target,
        "qualification_ref_count": _qualification_ref_count(cohort.get("qualification_refs")),
        "profile_digest": _optional_sha256(cohort.get("profile_digest")),
        "fact_pack_digest": _optional_sha256(cohort.get("fact_pack_digest")),
        "fact_pack_provenance_digest": _optional_sha256(
            cohort.get("fact_pack_provenance_digest")
        ),
        "policy_digest": _optional_sha256(cohort.get("policy_digest")),
        "adapter_ref": _optional_text(cohort.get("adapter_ref")),
        "model_ref": _optional_text(cohort.get("model_ref")),
        "legacy_import": _boolean(cohort.get("legacy_import"), "legacy_import"),
        "network_blocker_reason": (
            None
            if network_blocker_reason is None
            else _safe_id(network_blocker_reason, "network_blocker_reason")
        ),
        "lifecycle_state": lifecycle,
    }
    if payload["cohort_id"] != payload["source_operation_id"]:
        raise CohortReceiptError("Cohort receipt ownership is inconsistent.")
    expected_ref = f"operations/{payload['source_operation_id']}/candidate_batch.jsonl"
    if payload["source_candidate_batch_ref"] != expected_ref:
        raise CohortReceiptError("Cohort receipt CandidateBatch ref is invalid.")
    payload["receipt_digest"] = _receipt_digest(payload)
    return validate_cohort_receipt(payload)


def write_cohort_receipt(root: Path, payload: Mapping[str, object]) -> CohortReceiptWrite:
    validated = validate_cohort_receipt(payload)
    operation_id = str(validated["source_operation_id"])
    completed_ref: str | None = None
    completed_path: Path | None = None

    if validated["lifecycle_state"] == "COMPLETE":
        completed_path = _safe_child(root, "receipts", "completed", f"{operation_id}.json")
        if completed_path.exists():
            existing = read_cohort_receipt(root, operation_id, completed=True)
            if existing != validated:
                raise CohortReceiptError(
                    "Immutable completed cohort receipt disagrees with proposed lifecycle index."
                )
            completed_ref = completed_path.relative_to(root).as_posix()

    index_path = _safe_child(root, "receipts", "index", f"{operation_id}.json")
    atomic_write_json(root, index_path, validated)
    if read_cohort_receipt(root, operation_id, completed=False) != validated:
        raise CohortReceiptError("Cohort lifecycle index read-back failed.")

    if completed_path is not None and completed_ref is None:
        encoded = _encode(validated)
        _write_new_bytes_verified(root, completed_path, encoded)
        if read_cohort_receipt(root, operation_id, completed=True) != validated:
            raise CohortReceiptError("Completed cohort receipt read-back failed.")
        completed_ref = completed_path.relative_to(root).as_posix()

    return CohortReceiptWrite(
        index_ref=index_path.relative_to(root).as_posix(),
        receipt_digest=str(validated["receipt_digest"]),
        completed_ref=completed_ref,
    )


def read_cohort_receipt(root: Path, operation_id: str, *, completed: bool) -> dict[str, object]:
    operation_id = _safe_id(operation_id, "operation_id")
    bucket = "completed" if completed else "index"
    path = _safe_child(root, "receipts", bucket, f"{operation_id}.json")
    if not path.exists() or not path.is_file():
        raise CohortReceiptError("Cohort receipt is missing.")
    raw = path.read_bytes()
    if not raw or len(raw) > MAX_RECEIPT_BYTES:
        raise CohortReceiptError("Cohort receipt is empty or oversized.")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CohortReceiptError("Cohort receipt is invalid JSON.") from exc
    if not isinstance(payload, dict):
        raise CohortReceiptError("Cohort receipt root must be an object.")
    validated = validate_cohort_receipt(payload)
    if validated["source_operation_id"] != operation_id:
        raise CohortReceiptError("Cohort receipt operation identity mismatch.")
    if completed and validated["lifecycle_state"] != "COMPLETE":
        raise CohortReceiptError("Completed cohort receipt is not terminal.")
    return validated


def validate_cohort_receipt(payload: Mapping[str, object]) -> dict[str, object]:
    required = {
        "schema_version",
        "cohort_id",
        "source_operation_id",
        "source_retrieval_run_id",
        "source_epoch_id",
        "source_candidate_batch_ref",
        "source_candidate_batch_digest",
        "operational_contract_ref",
        "source_candidate_count",
        "exact_history_exclusions",
        "semantic_completed",
        "semantic_pending",
        "verification_resolved",
        "verification_pending",
        "verification_no_target",
        "qualification_ref_count",
        "profile_digest",
        "fact_pack_digest",
        "fact_pack_provenance_digest",
        "policy_digest",
        "adapter_ref",
        "model_ref",
        "legacy_import",
        "network_blocker_reason",
        "lifecycle_state",
        "receipt_digest",
    }
    if set(payload) != required or payload.get("schema_version") != RECEIPT_SCHEMA_VERSION:
        raise CohortReceiptError("Cohort receipt schema is invalid.")
    lifecycle = payload.get("lifecycle_state")
    if lifecycle not in _LIFECYCLE_STATES:
        raise CohortReceiptError("Cohort receipt lifecycle is invalid.")
    normalized: dict[str, object] = {
        "schema_version": RECEIPT_SCHEMA_VERSION,
        "cohort_id": _safe_id(payload.get("cohort_id"), "cohort_id"),
        "source_operation_id": _safe_id(
            payload.get("source_operation_id"), "source_operation_id"
        ),
        "source_retrieval_run_id": _safe_id(
            payload.get("source_retrieval_run_id"), "source_retrieval_run_id"
        ),
        "source_epoch_id": _safe_id(payload.get("source_epoch_id"), "source_epoch_id"),
        "source_candidate_batch_ref": _bounded_text(
            payload.get("source_candidate_batch_ref"), "source_candidate_batch_ref"
        ),
        "source_candidate_batch_digest": _sha256(payload.get("source_candidate_batch_digest")),
        "operational_contract_ref": _sha256(payload.get("operational_contract_ref")),
        "source_candidate_count": _count(payload.get("source_candidate_count"), "source_candidate_count"),
        "exact_history_exclusions": _count(
            payload.get("exact_history_exclusions"), "exact_history_exclusions"
        ),
        "semantic_completed": _count(payload.get("semantic_completed"), "semantic_completed"),
        "semantic_pending": _count(payload.get("semantic_pending"), "semantic_pending"),
        "verification_resolved": _count(
            payload.get("verification_resolved"), "verification_resolved"
        ),
        "verification_pending": _count(
            payload.get("verification_pending"), "verification_pending"
        ),
        "verification_no_target": _count(
            payload.get("verification_no_target"), "verification_no_target"
        ),
        "qualification_ref_count": _count(
            payload.get("qualification_ref_count"), "qualification_ref_count"
        ),
        "profile_digest": _optional_sha256(payload.get("profile_digest")),
        "fact_pack_digest": _optional_sha256(payload.get("fact_pack_digest")),
        "fact_pack_provenance_digest": _optional_sha256(
            payload.get("fact_pack_provenance_digest")
        ),
        "policy_digest": _optional_sha256(payload.get("policy_digest")),
        "adapter_ref": _optional_text(payload.get("adapter_ref")),
        "model_ref": _optional_text(payload.get("model_ref")),
        "legacy_import": _boolean(payload.get("legacy_import"), "legacy_import"),
        "network_blocker_reason": (
            None
            if payload.get("network_blocker_reason") is None
            else _safe_id(payload.get("network_blocker_reason"), "network_blocker_reason")
        ),
        "lifecycle_state": lifecycle,
        "receipt_digest": _sha256(payload.get("receipt_digest")),
    }
    if normalized["cohort_id"] != normalized["source_operation_id"]:
        raise CohortReceiptError("Cohort receipt ownership is inconsistent.")
    source_count = int(normalized["source_candidate_count"])
    conservation = (
        int(normalized["exact_history_exclusions"])
        + int(normalized["semantic_completed"])
        + int(normalized["semantic_pending"])
    )
    if source_count <= 0 or conservation != source_count:
        raise CohortReceiptError("Cohort receipt failed semantic conservation.")
    if lifecycle in {"SEMANTIC_COMPLETE", "COMPLETE"} and normalized["semantic_pending"] != 0:
        raise CohortReceiptError("Terminal semantic receipt still has semantic pending.")
    if lifecycle == "COMPLETE" and normalized["verification_pending"] != 0:
        raise CohortReceiptError("Completed cohort receipt still has verification pending.")
    if normalized["receipt_digest"] != _receipt_digest(normalized):
        raise CohortReceiptError("Cohort receipt digest is invalid.")
    if len(_encode(normalized)) > MAX_RECEIPT_BYTES:
        raise CohortReceiptError("Cohort receipt exceeds safe size limit.")
    return normalized


def _receipt_digest(payload: Mapping[str, object]) -> str:
    canonical = {key: value for key, value in payload.items() if key != "receipt_digest"}
    raw = json.dumps(
        canonical,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def _encode(payload: Mapping[str, object]) -> bytes:
    return (json.dumps(dict(payload), ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )


def _write_new_bytes_verified(root: Path, target: Path, encoded: bytes) -> None:
    _assert_safe_target(root, target)
    target.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    try:
        fd = os.open(target, flags, 0o600)
    except FileExistsError as exc:
        raise CohortReceiptError("Immutable completed cohort receipt already exists.") from exc
    try:
        with os.fdopen(fd, "wb", closefd=True) as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
    except Exception:
        target.unlink(missing_ok=True)
        raise
    if target.read_bytes() != encoded:
        raise CohortReceiptError("Cohort receipt byte read-back failed.")


def _safe_child(root: Path, *parts: str) -> Path:
    path = root.joinpath(*parts)
    _assert_safe_target(root, path)
    return path


def _assert_safe_target(root: Path, target: Path) -> None:
    resolved_root = root.resolve(strict=True)
    resolved_target = target.resolve(strict=False)
    try:
        resolved_target.relative_to(resolved_root)
    except ValueError as exc:
        raise CohortReceiptError("Cohort receipt path escapes qualification root.") from exc
    current = root
    try:
        relative = target.relative_to(root)
    except ValueError as exc:
        raise CohortReceiptError("Cohort receipt path escapes qualification root.") from exc
    for part in relative.parts:
        current = current / part
        if current.exists() and current.is_symlink():
            raise CohortReceiptError("Cohort receipt path must not traverse a symlink.")


def _safe_id(value: object, label: str) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= 128:
        raise CohortReceiptError(f"Cohort receipt {label} is invalid.")
    if not value[0].isalnum() or not all(char.isalnum() or char in "._-" for char in value):
        raise CohortReceiptError(f"Cohort receipt {label} is invalid.")
    return value


def _sha256(value: object) -> str:
    if not isinstance(value, str) or not value.startswith("sha256:"):
        raise CohortReceiptError("Cohort receipt digest field is invalid.")
    digest = value.removeprefix("sha256:")
    if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
        raise CohortReceiptError("Cohort receipt digest field is invalid.")
    return value


def _optional_sha256(value: object) -> str | None:
    return None if value is None else _sha256(value)


def _optional_text(value: object) -> str | None:
    if value is None:
        return None
    return _bounded_text(value, "provenance text")


def _bounded_text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.encode("utf-8")) > 256:
        raise CohortReceiptError(f"Cohort receipt {label} is invalid.")
    return value.strip()


def _count(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise CohortReceiptError(f"Cohort receipt {label} is invalid.")
    return value


def _boolean(value: object, label: str) -> bool:
    if not isinstance(value, bool):
        raise CohortReceiptError(f"Cohort receipt {label} is invalid.")
    return value


def _qualification_ref_count(value: object) -> int:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise CohortReceiptError("Cohort receipt qualification refs are invalid.")
    return len(value)
