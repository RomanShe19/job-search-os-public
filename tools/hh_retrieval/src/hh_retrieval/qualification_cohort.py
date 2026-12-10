from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Mapping

from .operator_models import OperationMode
from .operator_state import (
    OperatorStateError,
    default_runtime_root,
    operation_dir,
    read_candidate_batch_bytes,
    read_operation,
    validate_runtime_root,
)
from .qualification_inputs import (
    CandidateBatchSource,
    QualificationInputError,
    QualificationIntegrityError,
    _parse_candidate_batch,
)


@dataclass(frozen=True, slots=True)
class CandidateVersionIdentity:
    vacancy_id: str
    fingerprint: str
    disposition: str


@dataclass(frozen=True, slots=True)
class ExactCandidateBatch:
    epoch_id: str
    source: CandidateBatchSource
    versions: tuple[CandidateVersionIdentity, ...]
    completed_at: datetime


def load_candidate_batch_by_operation(
    operator_root: str | Path | None,
    operation_id: str,
) -> ExactCandidateBatch:
    root = validate_runtime_root(operator_root or default_runtime_root())
    try:
        operation = read_operation(root, operation_id)
    except OperatorStateError as exc:
        raise QualificationIntegrityError(
            "HH operation failed exact-source provenance validation."
        ) from exc
    if operation.get("mode") != OperationMode.ROUTINE.value:
        raise QualificationInputError("Exact qualification source must be a ROUTINE operation.")
    if operation.get("state") != "COMPLETE":
        raise QualificationInputError("Exact qualification source is not complete.")

    epoch_id = _safe_text(operation.get("epoch_id"), "epoch_id")
    run_id = _safe_text(operation.get("retrieval_run_id"), "retrieval_run_id")
    contract_ref = _sha256(operation.get("operational_contract_ref"), "operational contract")
    completed_at = _timestamp(operation.get("completed_at"), "completed_at")
    counts = operation.get("counts")
    if not isinstance(counts, Mapping):
        raise QualificationIntegrityError("HH operation counts are malformed.")
    ready = counts.get("ready")
    if isinstance(ready, bool) or not isinstance(ready, int) or ready < 0:
        raise QualificationIntegrityError("HH operation ready count is malformed.")

    batch_ref = operation.get("candidate_batch_ref")
    batch_digest = operation.get("output_digest")
    if batch_ref is None and batch_digest is None:
        if ready != 0:
            raise QualificationIntegrityError("Non-zero HH delta is missing CandidateBatch metadata.")
        return ExactCandidateBatch(
            epoch_id=epoch_id,
            source=CandidateBatchSource(
                operation_id=operation_id,
                retrieval_run_id=run_id,
                operational_contract_ref=contract_ref,
                candidate_batch_ref=None,
                candidate_batch_digest=None,
                candidates=(),
            ),
            versions=(),
            completed_at=completed_at,
        )
    if batch_ref != f"operations/{operation_id}/candidate_batch.jsonl":
        raise QualificationIntegrityError("HH CandidateBatch reference is not canonical.")
    batch_digest = _sha256(batch_digest, "CandidateBatch digest")
    expected_path = operation_dir(root, operation_id) / "candidate_batch.jsonl"
    if expected_path.relative_to(root).as_posix() != batch_ref:
        raise QualificationIntegrityError("HH CandidateBatch path/ref binding failed.")
    try:
        raw = read_candidate_batch_bytes(root, operation_id)
    except OperatorStateError as exc:
        raise QualificationIntegrityError("HH CandidateBatch failed artifact validation.") from exc
    if _sha256_ref(raw) != batch_digest:
        raise QualificationIntegrityError("HH CandidateBatch digest disagrees with operation manifest.")
    candidates = _parse_candidate_batch(
        raw,
        operation_id=operation_id,
        run_id=run_id,
        contract_ref=contract_ref,
    )
    versions = _parse_versions(raw, operation_id=operation_id, run_id=run_id)
    if len(candidates) != ready or len(versions) != ready:
        raise QualificationIntegrityError("HH CandidateBatch row count disagrees with operation count.")
    if [candidate.vacancy_id for candidate in candidates] != [item.vacancy_id for item in versions]:
        raise QualificationIntegrityError("HH CandidateBatch candidate/version identity mismatch.")
    return ExactCandidateBatch(
        epoch_id=epoch_id,
        source=CandidateBatchSource(
            operation_id=operation_id,
            retrieval_run_id=run_id,
            operational_contract_ref=contract_ref,
            candidate_batch_ref=batch_ref,
            candidate_batch_digest=batch_digest,
            candidates=candidates,
        ),
        versions=versions,
        completed_at=completed_at,
    )


def list_completed_routine_batches(
    operator_root: str | Path | None,
) -> tuple[ExactCandidateBatch, ...]:
    root = validate_runtime_root(operator_root or default_runtime_root())
    operations_root = root / "operations"
    if not operations_root.exists():
        return ()
    if operations_root.is_symlink() or not operations_root.is_dir():
        raise QualificationIntegrityError("HH operations root is unsafe.")
    batches: list[ExactCandidateBatch] = []
    for child in sorted(operations_root.iterdir(), key=lambda item: item.name):
        if child.is_symlink() or not child.is_dir():
            raise QualificationIntegrityError("HH operation state contains an unsafe entry.")
        try:
            operation = read_operation(root, child.name)
        except OperatorStateError as exc:
            raise QualificationIntegrityError("HH operation state failed provenance validation.") from exc
        if operation.get("mode") == OperationMode.ROUTINE.value and operation.get("state") == "COMPLETE":
            batches.append(load_candidate_batch_by_operation(root, child.name))
    return tuple(sorted(batches, key=lambda item: (item.completed_at, item.source.operation_id)))


def _parse_versions(
    raw: bytes,
    *,
    operation_id: str,
    run_id: str,
) -> tuple[CandidateVersionIdentity, ...]:
    try:
        lines = raw.decode("utf-8").split("\n")
    except UnicodeDecodeError as exc:
        raise QualificationIntegrityError("CandidateBatch is not UTF-8.") from exc
    versions: list[CandidateVersionIdentity] = []
    for line in lines:
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise QualificationIntegrityError("CandidateBatch contains malformed JSONL.") from exc
        if not isinstance(item, dict):
            raise QualificationIntegrityError("CandidateBatch row must be an object.")
        if item.get("operation_id") != operation_id or item.get("retrieval_run_id") != run_id:
            raise QualificationIntegrityError("CandidateBatch exact source identity mismatch.")
        candidate = item.get("candidate")
        if not isinstance(candidate, dict):
            raise QualificationIntegrityError("CandidateBatch normalized candidate is malformed.")
        vacancy_id = candidate.get("vacancy_id")
        if not isinstance(vacancy_id, str) or not vacancy_id.isdigit() or vacancy_id.startswith("0"):
            raise QualificationIntegrityError("CandidateBatch vacancy_id is invalid.")
        fingerprint = _sha256(item.get("current_fingerprint"), "current fingerprint")
        disposition = item.get("disposition")
        if disposition not in {"NEW", "CHANGED"}:
            raise QualificationIntegrityError("CandidateBatch disposition is invalid.")
        versions.append(
            CandidateVersionIdentity(
                vacancy_id=vacancy_id,
                fingerprint=fingerprint,
                disposition=disposition,
            )
        )
    return tuple(versions)


def _timestamp(value: object, label: str) -> datetime:
    if not isinstance(value, str):
        raise QualificationIntegrityError(f"HH {label} is malformed.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise QualificationIntegrityError(f"HH {label} is malformed.") from exc
    if parsed.tzinfo is None:
        raise QualificationIntegrityError(f"HH {label} must include timezone.")
    return parsed


def _safe_text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 128:
        raise QualificationIntegrityError(f"HH {label} is malformed.")
    if not value[0].isalnum() or not all(char.isalnum() or char in "._-" for char in value):
        raise QualificationIntegrityError(f"HH {label} is malformed.")
    return value


def _sha256(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.startswith("sha256:"):
        raise QualificationIntegrityError(f"HH {label} is malformed.")
    digest = value.removeprefix("sha256:")
    if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
        raise QualificationIntegrityError(f"HH {label} is malformed.")
    return value


def _sha256_ref(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()
