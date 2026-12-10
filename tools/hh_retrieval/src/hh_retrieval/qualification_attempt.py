from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Mapping, Sequence

from .qualification_state import QualificationStateError, qualification_run_dir

PROCESS_ATTEMPT_SCHEMA_VERSION = 1
PROCESS_FAILURE_SCHEMA_VERSION = 1
PROCESS_ATTEMPT_FILE = "process_attempt.json"
PROCESS_FAILURE_FILE = "process_failure.json"
_MAX_ATTEMPT_BYTES = 16 * 1024
_MAX_FAILURE_BYTES = 16 * 1024
_SAFE_CODE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")


def create_process_attempt(
    root: Path,
    qualification_id: str,
    *,
    source_operation_id: str,
    source_candidate_batch_digest: str,
    created_at: datetime,
) -> Path:
    """Atomically publish a bounded incomplete-attempt marker before semantic execution."""
    target = qualification_run_dir(root, qualification_id)
    if target.exists():
        raise QualificationStateError("Qualification run already exists.")
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.parent.is_symlink() or not target.parent.is_dir():
        raise QualificationStateError("Qualification runs root is unsafe.")

    attempts = root / "attempts"
    if attempts.exists() and (attempts.is_symlink() or not attempts.is_dir()):
        raise QualificationStateError("Qualification attempts root is unsafe.")
    attempts.mkdir(parents=True, exist_ok=True)
    if attempts.is_symlink():
        raise QualificationStateError("Qualification attempts root is unsafe.")
    staging = attempts / qualification_id
    if staging.exists():
        raise QualificationStateError("Qualification attempt already exists.")
    staging.mkdir(mode=0o700)
    payload = {
        "schema_version": PROCESS_ATTEMPT_SCHEMA_VERSION,
        "qualification_id": qualification_id,
        "source_operation_id": _safe_id(source_operation_id, "source_operation_id"),
        "source_candidate_batch_digest": _sha256(source_candidate_batch_digest),
        "created_at": created_at.astimezone(UTC).isoformat(),
    }
    encoded = (json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n").encode()
    marker = staging / PROCESS_ATTEMPT_FILE
    try:
        _write_new(marker, encoded, label="Qualification process attempt marker")
        os.replace(staging, target)
    except Exception:
        if marker.exists():
            marker.unlink(missing_ok=True)
        if staging.exists():
            staging.rmdir()
        raise
    if read_process_attempt(root, qualification_id) != payload:
        raise QualificationStateError("Qualification process attempt read-back failed.")
    return target


def create_process_failure(
    root: Path,
    qualification_id: str,
    *,
    source_operation_id: str,
    source_candidate_batch_digest: str,
    candidate_ids: Sequence[str],
    qualification_reason_code: str,
    safe_detail_code: str,
    failed_at: datetime,
) -> Path:
    """Append one bounded safe failure marker to an existing incomplete attempt."""
    attempt = read_process_attempt(root, qualification_id)
    if attempt["source_operation_id"] != source_operation_id:
        raise QualificationStateError("Qualification process failure source operation mismatch.")
    if attempt["source_candidate_batch_digest"] != source_candidate_batch_digest:
        raise QualificationStateError("Qualification process failure source digest mismatch.")

    run_dir = qualification_run_dir(root, qualification_id)
    if (run_dir / "qualification.json").exists():
        raise QualificationStateError("Completed qualification cannot receive a process failure marker.")
    if run_dir.is_symlink() or not run_dir.is_dir():
        raise QualificationStateError("Qualification process failure run directory is unsafe.")

    payload = {
        "schema_version": PROCESS_FAILURE_SCHEMA_VERSION,
        "qualification_id": qualification_id,
        "source_operation_id": _safe_id(source_operation_id, "source_operation_id"),
        "source_candidate_batch_digest": _sha256(source_candidate_batch_digest),
        "candidate_ids_digest": _candidate_ids_digest(candidate_ids),
        "qualification_reason_code": _safe_code(
            qualification_reason_code, "qualification_reason_code"
        ),
        "safe_detail_code": _safe_code(safe_detail_code, "safe_detail_code"),
        "failed_at": failed_at.astimezone(UTC).isoformat(),
    }
    encoded = (json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n").encode()
    marker = run_dir / PROCESS_FAILURE_FILE
    _write_new(marker, encoded, label="Qualification process failure marker")
    if read_process_failure(root, qualification_id) != payload:
        raise QualificationStateError("Qualification process failure read-back failed.")
    return marker


def read_process_attempt(root: Path, qualification_id: str) -> dict[str, object]:
    run_dir = qualification_run_dir(root, qualification_id)
    marker = run_dir / PROCESS_ATTEMPT_FILE
    if not marker.exists() or marker.is_symlink() or not marker.is_file():
        raise QualificationStateError("Qualification process attempt marker is missing or unsafe.")
    raw = marker.read_bytes()
    if not raw or len(raw) > _MAX_ATTEMPT_BYTES:
        raise QualificationStateError("Qualification process attempt marker is invalid.")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise QualificationStateError("Qualification process attempt marker is invalid JSON.") from exc
    if not isinstance(payload, Mapping):
        raise QualificationStateError("Qualification process attempt marker root is invalid.")
    required = {
        "schema_version",
        "qualification_id",
        "source_operation_id",
        "source_candidate_batch_digest",
        "created_at",
    }
    if set(payload) != required or payload.get("schema_version") != PROCESS_ATTEMPT_SCHEMA_VERSION:
        raise QualificationStateError("Qualification process attempt marker schema is invalid.")
    if payload.get("qualification_id") != qualification_id:
        raise QualificationStateError("Qualification process attempt identity mismatch.")
    _safe_id(payload.get("source_operation_id"), "source_operation_id")
    _sha256(payload.get("source_candidate_batch_digest"))
    if not isinstance(payload.get("created_at"), str) or not payload["created_at"]:
        raise QualificationStateError("Qualification process attempt timestamp is invalid.")
    return dict(payload)


def read_process_failure(root: Path, qualification_id: str) -> dict[str, object]:
    run_dir = qualification_run_dir(root, qualification_id)
    marker = run_dir / PROCESS_FAILURE_FILE
    if not marker.exists() or marker.is_symlink() or not marker.is_file():
        raise QualificationStateError("Qualification process failure marker is missing or unsafe.")
    raw = marker.read_bytes()
    if not raw or len(raw) > _MAX_FAILURE_BYTES:
        raise QualificationStateError("Qualification process failure marker is invalid.")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise QualificationStateError("Qualification process failure marker is invalid JSON.") from exc
    if not isinstance(payload, Mapping):
        raise QualificationStateError("Qualification process failure marker root is invalid.")
    required = {
        "schema_version",
        "qualification_id",
        "source_operation_id",
        "source_candidate_batch_digest",
        "candidate_ids_digest",
        "qualification_reason_code",
        "safe_detail_code",
        "failed_at",
    }
    if set(payload) != required or payload.get("schema_version") != PROCESS_FAILURE_SCHEMA_VERSION:
        raise QualificationStateError("Qualification process failure marker schema is invalid.")
    if payload.get("qualification_id") != qualification_id:
        raise QualificationStateError("Qualification process failure identity mismatch.")
    attempt = read_process_attempt(root, qualification_id)
    if payload.get("source_operation_id") != attempt.get("source_operation_id"):
        raise QualificationStateError("Qualification process failure operation binding mismatch.")
    if payload.get("source_candidate_batch_digest") != attempt.get(
        "source_candidate_batch_digest"
    ):
        raise QualificationStateError("Qualification process failure digest binding mismatch.")
    _safe_id(payload.get("source_operation_id"), "source_operation_id")
    _sha256(payload.get("source_candidate_batch_digest"))
    _sha256(payload.get("candidate_ids_digest"))
    _safe_code(payload.get("qualification_reason_code"), "qualification_reason_code")
    _safe_code(payload.get("safe_detail_code"), "safe_detail_code")
    if not isinstance(payload.get("failed_at"), str) or not payload["failed_at"]:
        raise QualificationStateError("Qualification process failure timestamp is invalid.")
    return dict(payload)


def is_incomplete_process_attempt(root: Path, qualification_id: str) -> bool:
    run_dir = qualification_run_dir(root, qualification_id)
    if (run_dir / "qualification.json").exists():
        return False
    read_process_attempt(root, qualification_id)
    failure_marker = run_dir / PROCESS_FAILURE_FILE
    if failure_marker.exists():
        read_process_failure(root, qualification_id)
    return True


def _candidate_ids_digest(candidate_ids: Sequence[str]) -> str:
    values = tuple(candidate_ids)
    if not 1 <= len(values) <= 20 or len(set(values)) != len(values):
        raise QualificationStateError("Qualification process failure candidate identity set is invalid.")
    for value in values:
        _safe_id(value, "candidate_id")
    encoded = json.dumps(values, separators=(",", ":")).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def _write_new(path: Path, encoded: bytes, *, label: str) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    try:
        fd = os.open(path, flags, 0o600)
    except FileExistsError as exc:
        raise QualificationStateError(f"{label} already exists.") from exc
    try:
        with os.fdopen(fd, "wb", closefd=True) as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
    except Exception:
        path.unlink(missing_ok=True)
        raise
    if path.read_bytes() != encoded:
        raise QualificationStateError(f"{label} read-back failed.")


def _safe_id(value: object, label: str) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= 128:
        raise QualificationStateError(f"Qualification process attempt {label} is invalid.")
    if not value[0].isalnum() or not all(char.isalnum() or char in "._-" for char in value):
        raise QualificationStateError(f"Qualification process attempt {label} is invalid.")
    return value


def _safe_code(value: object, label: str) -> str:
    if not isinstance(value, str) or _SAFE_CODE.fullmatch(value) is None:
        raise QualificationStateError(f"Qualification process failure {label} is invalid.")
    return value


def _sha256(value: object) -> str:
    if not isinstance(value, str) or not value.startswith("sha256:"):
        raise QualificationStateError("Qualification process attempt digest is invalid.")
    digest = value.removeprefix("sha256:")
    if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
        raise QualificationStateError("Qualification process attempt digest is invalid.")
    return value
