from __future__ import annotations

import hashlib
import json
import os
import tempfile
from contextlib import AbstractContextManager
from pathlib import Path

from .runtime_paths import default_state_root
from typing import Mapping, Sequence

from .qualification_models import QualificationDecisionRow

QUALIFICATION_STATE_SCHEMA_VERSION = 1
_MAX_JSON_BYTES = 1024 * 1024
_MAX_ATOMIC_JSON_BYTES = 4 * 1024 * 1024
_MAX_DECISIONS_BYTES = 4 * 1024 * 1024


class QualificationStateError(RuntimeError):
    """Raised when qualification runtime state is unsafe, corrupt, or inconsistent."""


class QualificationBusyError(QualificationStateError):
    """Raised when another qualification writer owns the local lock."""


def default_qualification_root() -> Path:
    return default_state_root() / "hh_qualification"


def validate_qualification_root(root: str | Path) -> Path:
    candidate = Path(root).expanduser()
    if candidate.exists() and candidate.is_symlink():
        raise QualificationStateError("Qualification runtime root must not be a symlink.")
    candidate.mkdir(parents=True, exist_ok=True)
    resolved = candidate.resolve(strict=True)
    if not resolved.is_dir():
        raise QualificationStateError("Qualification runtime root must be a directory.")
    return resolved


def qualification_run_dir(root: Path, qualification_id: str) -> Path:
    if not _safe_id(qualification_id):
        raise QualificationStateError("Invalid qualification_id.")
    return _safe_child(root, "runs", qualification_id)


def create_qualification_run(root: Path, qualification_id: str) -> Path:
    path = qualification_run_dir(root, qualification_id)
    if path.exists():
        raise QualificationStateError("Qualification run already exists.")
    path.mkdir(parents=True, exist_ok=False)
    _assert_contained(root, path)
    return path


def write_qualification_artifacts(
    root: Path,
    qualification_id: str,
    *,
    decisions: Sequence[QualificationDecisionRow],
    manifest: Mapping[str, object],
) -> tuple[str, str]:
    run_dir = qualification_run_dir(root, qualification_id)
    if not run_dir.exists() or not run_dir.is_dir():
        raise QualificationStateError("Qualification run directory does not exist.")
    decisions_path = run_dir / "decisions.jsonl"
    manifest_path = run_dir / "qualification.json"
    if decisions_path.exists() or manifest_path.exists():
        raise QualificationStateError("Qualification artifacts are immutable and already exist.")

    decisions_text = "".join(
        json.dumps(row.as_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + "\n"
        for row in decisions
    )
    decisions_bytes = decisions_text.encode("utf-8")
    if len(decisions_bytes) > _MAX_DECISIONS_BYTES:
        raise QualificationStateError("Qualification decisions artifact exceeds safe size limit.")
    decisions_digest = _sha256_ref(decisions_bytes)
    _write_new_bytes_verified(root, decisions_path, decisions_bytes)

    payload = dict(manifest)
    payload["schema_version"] = QUALIFICATION_STATE_SCHEMA_VERSION
    payload["qualification_id"] = qualification_id
    payload["decisions_ref"] = decisions_path.relative_to(root).as_posix()
    payload["decisions_digest"] = decisions_digest
    manifest_bytes = (
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")
    if len(manifest_bytes) > _MAX_JSON_BYTES:
        raise QualificationStateError("Qualification manifest exceeds safe size limit.")
    _write_new_bytes_verified(root, manifest_path, manifest_bytes)

    read_manifest = read_qualification_manifest(root, qualification_id)
    if read_manifest != payload:
        raise QualificationStateError("Qualification manifest read-back failed.")
    if read_decisions_bytes(root, qualification_id) != decisions_bytes:
        raise QualificationStateError("Qualification decisions read-back failed.")
    return manifest_path.relative_to(root).as_posix(), _sha256_ref(manifest_bytes)


def read_qualification_manifest(root: Path, qualification_id: str) -> dict[str, object]:
    path = qualification_run_dir(root, qualification_id) / "qualification.json"
    if not path.exists():
        raise QualificationStateError("Qualification manifest is missing.")
    _assert_safe_target(root, path)
    raw = path.read_bytes()
    if len(raw) > _MAX_JSON_BYTES:
        raise QualificationStateError("Qualification manifest exceeds safe size limit.")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise QualificationStateError("Qualification manifest is not valid UTF-8 JSON.") from exc
    if not isinstance(payload, dict):
        raise QualificationStateError("Qualification manifest root must be an object.")
    if payload.get("schema_version") != QUALIFICATION_STATE_SCHEMA_VERSION:
        raise QualificationStateError("Unsupported qualification manifest schema version.")
    if payload.get("qualification_id") != qualification_id:
        raise QualificationStateError("Qualification manifest identity mismatch.")
    decisions_ref = payload.get("decisions_ref")
    decisions_digest = payload.get("decisions_digest")
    if decisions_ref != f"runs/{qualification_id}/decisions.jsonl":
        raise QualificationStateError("Qualification decisions reference is invalid.")
    if not _is_sha256_ref(decisions_digest):
        raise QualificationStateError("Qualification decisions digest is invalid.")
    if _sha256_ref(read_decisions_bytes(root, qualification_id)) != decisions_digest:
        raise QualificationStateError("Qualification decisions digest read-back failed.")
    return payload


def read_decisions_bytes(root: Path, qualification_id: str) -> bytes:
    path = qualification_run_dir(root, qualification_id) / "decisions.jsonl"
    if not path.exists():
        raise QualificationStateError("Qualification decisions artifact is missing.")
    _assert_safe_target(root, path)
    raw = path.read_bytes()
    if len(raw) > _MAX_DECISIONS_BYTES:
        raise QualificationStateError("Qualification decisions artifact exceeds safe size limit.")
    return raw


class QualificationLock(AbstractContextManager["QualificationLock"]):
    def __init__(self, root: Path) -> None:
        self.root = root
        self.path = root / "qualification.lock"
        self._handle = None

    def __enter__(self) -> "QualificationLock":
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
        raise QualificationBusyError("Another qualification mutation is already running.") from exc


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
        raise QualificationStateError("Immutable qualification artifact already exists.") from exc
    try:
        with os.fdopen(fd, "wb", closefd=True) as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
    except Exception:
        target.unlink(missing_ok=True)
        raise
    if target.read_bytes() != encoded:
        raise QualificationStateError("Qualification artifact byte read-back failed.")


def atomic_write_json(
    root: Path,
    target: Path,
    payload: Mapping[str, object],
    *,
    max_bytes: int = _MAX_JSON_BYTES,
) -> None:
    if (
        isinstance(max_bytes, bool)
        or not isinstance(max_bytes, int)
        or not 0 < max_bytes <= _MAX_ATOMIC_JSON_BYTES
    ):
        raise QualificationStateError("Qualification JSON size limit is invalid.")
    _assert_safe_target(root, target)
    encoded = (
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")
    if len(encoded) > max_bytes:
        raise QualificationStateError("Qualification JSON exceeds safe size limit.")
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
    temp = Path(temp_name)
    try:
        if os.name != "nt":
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb", closefd=True) as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, target)
    except Exception:
        temp.unlink(missing_ok=True)
        raise
    if target.read_bytes() != encoded:
        raise QualificationStateError("Qualification JSON read-back failed.")


def _safe_child(root: Path, *parts: str) -> Path:
    path = root.joinpath(*parts)
    _assert_contained(root, path)
    current = root
    for part in parts[:-1]:
        current = current / part
        if current.exists() and current.is_symlink():
            raise QualificationStateError("Qualification state path must not traverse a symlink.")
    if path.exists() and path.is_symlink():
        raise QualificationStateError("Qualification state target must not be a symlink.")
    return path


def _assert_safe_target(root: Path, target: Path) -> None:
    _assert_contained(root, target)
    current = root
    try:
        relative = target.relative_to(root)
    except ValueError as exc:
        raise QualificationStateError("Qualification state path escapes runtime root.") from exc
    for part in relative.parts:
        current = current / part
        if current.exists() and current.is_symlink():
            raise QualificationStateError("Qualification state path must not traverse a symlink.")


def _assert_contained(root: Path, target: Path) -> None:
    resolved_root = root.resolve(strict=True)
    resolved_target = target.resolve(strict=False)
    try:
        resolved_target.relative_to(resolved_root)
    except ValueError as exc:
        raise QualificationStateError("Qualification state path escapes runtime root.") from exc


def _safe_id(value: str) -> bool:
    if not isinstance(value, str) or not 1 <= len(value) <= 128:
        return False
    return value[0].isalnum() and all(char.isalnum() or char in "._-" for char in value)


def _sha256_ref(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _is_sha256_ref(value: object) -> bool:
    if not isinstance(value, str) or not value.startswith("sha256:"):
        return False
    digest = value.removeprefix("sha256:")
    return len(digest) == 64 and all(char in "0123456789abcdef" for char in digest)
