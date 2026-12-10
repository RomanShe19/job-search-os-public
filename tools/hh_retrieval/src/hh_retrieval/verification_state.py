from __future__ import annotations

import hashlib
import json
import os
from contextlib import AbstractContextManager
from pathlib import Path

from .runtime_paths import default_state_root
from typing import Mapping, Sequence

from .verification_models import VerificationDecisionRow

VERIFICATION_STATE_SCHEMA_VERSION = 1
_MAX_JSON_BYTES = 1024 * 1024
_MAX_RESULTS_BYTES = 4 * 1024 * 1024
_MAX_PIPELINE_BYTES = 1024 * 1024


class VerificationStateError(RuntimeError):
    """Raised when MVP-C local state is unsafe, corrupt, or inconsistent."""


class VerificationBusyError(VerificationStateError):
    """Raised when another MVP-C writer owns the local lock."""


def default_verification_root() -> Path:
    return default_state_root() / "hh_verification"


def validate_verification_root(root: str | Path) -> Path:
    candidate = Path(root).expanduser()
    if candidate.exists() and candidate.is_symlink():
        raise VerificationStateError("Verification runtime root must not be a symlink.")
    candidate.mkdir(parents=True, exist_ok=True)
    resolved = candidate.resolve(strict=True)
    if not resolved.is_dir():
        raise VerificationStateError("Verification runtime root must be a directory.")
    return resolved


def verification_run_dir(root: Path, verification_id: str) -> Path:
    if not _safe_id(verification_id):
        raise VerificationStateError("Invalid verification_id.")
    return _safe_child(root, "runs", verification_id)


def create_verification_run(root: Path, verification_id: str) -> Path:
    path = verification_run_dir(root, verification_id)
    if path.exists():
        raise VerificationStateError("Verification run already exists.")
    path.mkdir(parents=True, exist_ok=False)
    _assert_contained(root, path)
    return path


def phase10_store_path(root: Path) -> Path:
    return _safe_child(root, "evidence", "full_jd.sqlite3")


def write_verification_artifacts(
    root: Path,
    verification_id: str,
    *,
    rows: Sequence[VerificationDecisionRow],
    manifest: Mapping[str, object],
    pipeline_rows: Sequence[Mapping[str, object]],
) -> tuple[str, str, str | None, str | None]:
    run_dir = verification_run_dir(root, verification_id)
    if not run_dir.exists() or not run_dir.is_dir():
        raise VerificationStateError("Verification run directory does not exist.")

    results_path = run_dir / "results.jsonl"
    manifest_path = run_dir / "verification.json"
    pipeline_path = run_dir / "pipeline_handoff.jsonl"
    for path in (results_path, manifest_path, pipeline_path):
        if path.exists():
            raise VerificationStateError("Verification artifacts are immutable and already exist.")

    results_bytes = "".join(
        json.dumps(row.as_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + "\n"
        for row in rows
    ).encode("utf-8")
    if len(results_bytes) > _MAX_RESULTS_BYTES:
        raise VerificationStateError("Verification results artifact exceeds safe size limit.")
    results_digest = _sha256_ref(results_bytes)
    _write_new_bytes_verified(root, results_path, results_bytes)

    pipeline_ref: str | None = None
    pipeline_digest: str | None = None
    if pipeline_rows:
        pipeline_bytes = "".join(
            json.dumps(dict(row), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            + "\n"
            for row in pipeline_rows
        ).encode("utf-8")
        if len(pipeline_bytes) > _MAX_PIPELINE_BYTES:
            raise VerificationStateError("Pipeline handoff artifact exceeds safe size limit.")
        pipeline_digest = _sha256_ref(pipeline_bytes)
        _write_new_bytes_verified(root, pipeline_path, pipeline_bytes)
        pipeline_ref = pipeline_path.relative_to(root).as_posix()

    payload = dict(manifest)
    payload["schema_version"] = VERIFICATION_STATE_SCHEMA_VERSION
    payload["verification_id"] = verification_id
    payload["results_ref"] = results_path.relative_to(root).as_posix()
    payload["results_digest"] = results_digest
    payload["pipeline_handoff_ref"] = pipeline_ref
    payload["pipeline_handoff_digest"] = pipeline_digest
    manifest_bytes = (
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")
    if len(manifest_bytes) > _MAX_JSON_BYTES:
        raise VerificationStateError("Verification manifest exceeds safe size limit.")
    _write_new_bytes_verified(root, manifest_path, manifest_bytes)

    read_back = read_verification_manifest(root, verification_id)
    if read_back != payload:
        raise VerificationStateError("Verification manifest read-back failed.")
    if read_results_bytes(root, verification_id) != results_bytes:
        raise VerificationStateError("Verification results read-back failed.")
    if pipeline_ref is not None and read_pipeline_bytes(root, verification_id) != pipeline_bytes:
        raise VerificationStateError("Pipeline handoff read-back failed.")
    return (
        manifest_path.relative_to(root).as_posix(),
        _sha256_ref(manifest_bytes),
        pipeline_ref,
        pipeline_digest,
    )


def read_verification_manifest(root: Path, verification_id: str) -> dict[str, object]:
    path = verification_run_dir(root, verification_id) / "verification.json"
    if not path.exists():
        raise VerificationStateError("Verification manifest is missing.")
    _assert_safe_target(root, path)
    raw = path.read_bytes()
    if len(raw) > _MAX_JSON_BYTES:
        raise VerificationStateError("Verification manifest exceeds safe size limit.")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise VerificationStateError("Verification manifest is not valid UTF-8 JSON.") from exc
    if not isinstance(payload, dict):
        raise VerificationStateError("Verification manifest root must be an object.")
    if payload.get("schema_version") != VERIFICATION_STATE_SCHEMA_VERSION:
        raise VerificationStateError("Unsupported verification manifest schema version.")
    if payload.get("verification_id") != verification_id:
        raise VerificationStateError("Verification manifest identity mismatch.")
    expected_results = f"runs/{verification_id}/results.jsonl"
    if payload.get("results_ref") != expected_results:
        raise VerificationStateError("Verification results reference is invalid.")
    results_digest = payload.get("results_digest")
    if not _is_sha256_ref(results_digest):
        raise VerificationStateError("Verification results digest is invalid.")
    if _sha256_ref(read_results_bytes(root, verification_id)) != results_digest:
        raise VerificationStateError("Verification results digest read-back failed.")

    pipeline_ref = payload.get("pipeline_handoff_ref")
    pipeline_digest = payload.get("pipeline_handoff_digest")
    if pipeline_ref is None:
        if pipeline_digest is not None:
            raise VerificationStateError("Pipeline handoff digest exists without an artifact.")
    else:
        if pipeline_ref != f"runs/{verification_id}/pipeline_handoff.jsonl":
            raise VerificationStateError("Pipeline handoff reference is invalid.")
        if not _is_sha256_ref(pipeline_digest):
            raise VerificationStateError("Pipeline handoff digest is invalid.")
        if _sha256_ref(read_pipeline_bytes(root, verification_id)) != pipeline_digest:
            raise VerificationStateError("Pipeline handoff digest read-back failed.")
    return payload


def read_results_bytes(root: Path, verification_id: str) -> bytes:
    path = verification_run_dir(root, verification_id) / "results.jsonl"
    if not path.exists():
        raise VerificationStateError("Verification results artifact is missing.")
    _assert_safe_target(root, path)
    raw = path.read_bytes()
    if len(raw) > _MAX_RESULTS_BYTES:
        raise VerificationStateError("Verification results artifact exceeds safe size limit.")
    return raw


def read_pipeline_bytes(root: Path, verification_id: str) -> bytes:
    path = verification_run_dir(root, verification_id) / "pipeline_handoff.jsonl"
    if not path.exists():
        raise VerificationStateError("Pipeline handoff artifact is missing.")
    _assert_safe_target(root, path)
    raw = path.read_bytes()
    if len(raw) > _MAX_PIPELINE_BYTES:
        raise VerificationStateError("Pipeline handoff artifact exceeds safe size limit.")
    return raw


class VerificationLock(AbstractContextManager["VerificationLock"]):
    def __init__(self, root: Path) -> None:
        self.root = root
        self.path = root / "verification.lock"
        self._handle = None

    def __enter__(self) -> "VerificationLock":
        _assert_safe_target(self.root, self.path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("a+b")
        try:
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            _lock_nonblocking(handle)
        except Exception:
            handle.close()
            raise
        self._handle = handle
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        if self._handle is not None:
            try:
                _unlock(self._handle)
            finally:
                self._handle.close()
                self._handle = None
        return None


def _lock_nonblocking(handle) -> None:
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (BlockingIOError, OSError) as exc:
        raise VerificationBusyError("Another verification mutation is already running.") from exc


def _unlock(handle) -> None:
    if os.name == "nt":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _write_new_bytes_verified(root: Path, target: Path, encoded: bytes) -> None:
    _assert_safe_target(root, target)
    target.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    try:
        fd = os.open(target, flags, 0o600)
    except FileExistsError as exc:
        raise VerificationStateError("Immutable verification artifact already exists.") from exc
    try:
        with os.fdopen(fd, "wb", closefd=True) as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
    except Exception:
        target.unlink(missing_ok=True)
        raise
    if target.read_bytes() != encoded:
        raise VerificationStateError("Verification artifact byte read-back failed.")


def _safe_child(root: Path, *parts: str) -> Path:
    path = root.joinpath(*parts)
    _assert_contained(root, path)
    current = root
    for part in parts[:-1]:
        current = current / part
        if current.exists() and current.is_symlink():
            raise VerificationStateError("Verification path must not traverse a symlink.")
    if path.exists() and path.is_symlink():
        raise VerificationStateError("Verification target must not be a symlink.")
    return path


def _assert_safe_target(root: Path, target: Path) -> None:
    _assert_contained(root, target)
    current = root
    try:
        relative = target.relative_to(root)
    except ValueError as exc:
        raise VerificationStateError("Verification path escapes runtime root.") from exc
    for part in relative.parts:
        current = current / part
        if current.exists() and current.is_symlink():
            raise VerificationStateError("Verification path must not traverse a symlink.")


def _assert_contained(root: Path, target: Path) -> None:
    resolved_root = root.resolve(strict=True)
    resolved_target = target.resolve(strict=False)
    try:
        resolved_target.relative_to(resolved_root)
    except ValueError as exc:
        raise VerificationStateError("Verification path escapes runtime root.") from exc


def _safe_id(value: str) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= 128
        and value[0].isalnum()
        and all(char.isalnum() or char in "._-" for char in value)
    )


def _sha256_ref(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _is_sha256_ref(value: object) -> bool:
    if not isinstance(value, str) or not value.startswith("sha256:"):
        return False
    digest = value.removeprefix("sha256:")
    return len(digest) == 64 and all(char in "0123456789abcdef" for char in digest)
