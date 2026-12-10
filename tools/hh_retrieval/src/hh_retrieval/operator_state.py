from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from contextlib import AbstractContextManager
from pathlib import Path

from .runtime_paths import default_state_root
from typing import Mapping, Sequence

from .operator_models import CandidateBatchItem, EpochManifest, OperationMode

OPERATOR_STATE_SCHEMA_VERSION = 1
CANDIDATE_BATCH_SCHEMA_VERSION = 1
MAX_CANDIDATE_BATCH_BYTES = 16 * 1024 * 1024
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_MAX_JSON_BYTES = 1024 * 1024
_OPERATION_STATES = frozenset({"RUNNING", "COMPLETE", "STOPPED_SAFE"})


class OperatorStateError(RuntimeError):
    """Raised when local operator state is unsafe, corrupt, or inconsistent."""


class OperatorBusyError(OperatorStateError):
    """Raised when another mutating Operator process owns the local lock."""


def default_runtime_root() -> Path:
    return default_state_root() / "hh_operator"


def validate_runtime_root(root: str | Path) -> Path:
    candidate = Path(root).expanduser()
    if candidate.exists() and candidate.is_symlink():
        raise OperatorStateError("Operator runtime root must not be a symlink.")
    candidate.mkdir(parents=True, exist_ok=True)
    resolved = candidate.resolve(strict=True)
    if not resolved.is_dir():
        raise OperatorStateError("Operator runtime root must be a directory.")
    return resolved


def validate_id(value: str, label: str) -> str:
    if not isinstance(value, str) or _SAFE_ID.fullmatch(value) is None:
        raise OperatorStateError(f"Invalid {label}.")
    return value


def epoch_dir(root: Path, epoch_id: str) -> Path:
    return _safe_child(root, "epochs", validate_id(epoch_id, "epoch_id"))


def epoch_store_path(root: Path, epoch_id: str) -> Path:
    return epoch_dir(root, epoch_id) / "retrieval.sqlite3"


def operation_dir(root: Path, operation_id: str) -> Path:
    return _safe_child(root, "operations", validate_id(operation_id, "operation_id"))


def create_epoch(root: Path, epoch_id: str) -> Path:
    path = epoch_dir(root, epoch_id)
    if path.exists():
        raise OperatorStateError("Epoch already exists.")
    path.mkdir(parents=True, exist_ok=False)
    _assert_contained(root, path)
    return path


def create_operation(root: Path, operation_id: str) -> Path:
    path = operation_dir(root, operation_id)
    if path.exists():
        raise OperatorStateError("Operation already exists.")
    path.mkdir(parents=True, exist_ok=False)
    _assert_contained(root, path)
    return path


def read_active(root: Path) -> dict[str, object] | None:
    path = root / "active.json"
    if not path.exists():
        return None
    data = read_json_object(root, path)
    if data.get("schema_version") != OPERATOR_STATE_SCHEMA_VERSION:
        raise OperatorStateError("Unsupported active manifest schema version.")
    epoch_id = data.get("epoch_id")
    contract_ref = data.get("operational_contract_ref")
    if not isinstance(epoch_id, str):
        raise OperatorStateError("Active manifest epoch_id is invalid.")
    validate_id(epoch_id, "active epoch_id")
    if not _is_sha256_ref(contract_ref):
        raise OperatorStateError("Active manifest operational contract ref is invalid.")
    return data


def write_active(root: Path, *, epoch_id: str, operational_contract_ref: str) -> None:
    validate_id(epoch_id, "epoch_id")
    if not _is_sha256_ref(operational_contract_ref):
        raise OperatorStateError("Operational contract ref must be sha256.")
    payload = {
        "schema_version": OPERATOR_STATE_SCHEMA_VERSION,
        "epoch_id": epoch_id,
        "operational_contract_ref": operational_contract_ref,
    }
    atomic_write_json(root, root / "active.json", payload)
    if read_active(root) != payload:
        raise OperatorStateError("Active manifest read-back failed.")


def read_epoch_manifest(root: Path, epoch_id: str) -> EpochManifest:
    path = epoch_dir(root, epoch_id) / "epoch.json"
    if not path.exists():
        raise OperatorStateError("Active epoch manifest is missing.")
    data = read_json_object(root, path)
    try:
        manifest = EpochManifest(
            schema_version=int(data["schema_version"]),
            epoch_id=str(data["epoch_id"]),
            state=str(data["state"]),
            operational_contract_ref=str(data["operational_contract_ref"]),
            created_at=str(data["created_at"]),
            activated_at=(
                None if data.get("activated_at") is None else str(data["activated_at"])
            ),
            baseline_run_id=(
                None if data.get("baseline_run_id") is None else str(data["baseline_run_id"])
            ),
            baseline_output_digest=(
                None
                if data.get("baseline_output_digest") is None
                else str(data["baseline_output_digest"])
            ),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise OperatorStateError("Epoch manifest is malformed.") from exc
    if manifest.schema_version != OPERATOR_STATE_SCHEMA_VERSION:
        raise OperatorStateError("Unsupported epoch manifest schema version.")
    if manifest.epoch_id != epoch_id:
        raise OperatorStateError("Epoch manifest identity mismatch.")
    validate_id(manifest.epoch_id, "epoch manifest id")
    if not _is_sha256_ref(manifest.operational_contract_ref):
        raise OperatorStateError("Epoch operational contract ref is invalid.")
    if manifest.baseline_output_digest is not None and not _is_sha256_ref(
        manifest.baseline_output_digest
    ):
        raise OperatorStateError("Epoch baseline digest is invalid.")
    return manifest


def write_epoch_manifest(root: Path, manifest: EpochManifest) -> None:
    validate_id(manifest.epoch_id, "epoch_id")
    target_dir = epoch_dir(root, manifest.epoch_id)
    if not target_dir.exists() or not target_dir.is_dir():
        raise OperatorStateError("Epoch directory does not exist.")
    atomic_write_json(root, target_dir / "epoch.json", manifest.as_dict())
    if read_epoch_manifest(root, manifest.epoch_id) != manifest:
        raise OperatorStateError("Epoch manifest read-back failed.")


def read_operation(root: Path, operation_id: str) -> dict[str, object]:
    path = operation_dir(root, operation_id) / "operation.json"
    if not path.exists():
        raise OperatorStateError("Operation manifest is missing.")
    data = read_json_object(root, path)
    if data.get("schema_version") != OPERATOR_STATE_SCHEMA_VERSION:
        raise OperatorStateError("Unsupported operation manifest schema version.")
    if data.get("operation_id") != operation_id:
        raise OperatorStateError("Operation manifest identity mismatch.")
    mode = data.get("mode")
    state = data.get("state")
    epoch_id = data.get("epoch_id")
    run_id = data.get("retrieval_run_id")
    contract_ref = data.get("operational_contract_ref")
    if mode not in {OperationMode.ROUTINE.value, OperationMode.FULL_RECOVERY.value}:
        raise OperatorStateError("Operation mode is invalid.")
    if state not in _OPERATION_STATES:
        raise OperatorStateError("Operation state is invalid.")
    if not isinstance(epoch_id, str) or not isinstance(run_id, str):
        raise OperatorStateError("Operation epoch/run identity is invalid.")
    validate_id(epoch_id, "operation epoch_id")
    validate_id(run_id, "operation retrieval_run_id")
    if operation_id != f"op-{run_id}":
        raise OperatorStateError("Operation-to-run identity is inconsistent.")
    if not _is_sha256_ref(contract_ref):
        raise OperatorStateError("Operation operational contract ref is invalid.")
    epoch = read_epoch_manifest(root, epoch_id)
    if epoch.operational_contract_ref != contract_ref:
        raise OperatorStateError("Operation operational contract disagrees with its epoch.")
    return data


def write_operation(root: Path, operation_id: str, payload: Mapping[str, object]) -> None:
    validate_id(operation_id, "operation_id")
    path = operation_dir(root, operation_id)
    if not path.exists() or not path.is_dir():
        raise OperatorStateError("Operation directory does not exist.")
    document = dict(payload)
    document["schema_version"] = OPERATOR_STATE_SCHEMA_VERSION
    document["operation_id"] = operation_id
    atomic_write_json(root, path / "operation.json", document)
    read_back = read_operation(root, operation_id)
    if read_back != document:
        raise OperatorStateError("Operation manifest read-back failed.")


def write_candidate_batch(
    root: Path,
    operation_id: str,
    items: Sequence[CandidateBatchItem],
) -> tuple[str | None, str | None]:
    target = operation_dir(root, operation_id) / "candidate_batch.jsonl"
    if target.exists():
        raise OperatorStateError("CandidateBatch is immutable and already exists.")
    if not items:
        return None, None
    _assert_safe_target(root, target)
    text = "".join(
        json.dumps(
            item.as_dict(),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
        for item in items
    )
    encoded = text.encode("utf-8")
    _require_candidate_batch_size(encoded)
    digest = "sha256:" + hashlib.sha256(encoded).hexdigest()
    _write_new_bytes_verified(root, target, encoded)
    read_back = target.read_bytes()
    if read_back != encoded:
        raise OperatorStateError("CandidateBatch byte read-back failed.")
    if "sha256:" + hashlib.sha256(read_back).hexdigest() != digest:
        raise OperatorStateError("CandidateBatch digest read-back failed.")
    line_count = sum(1 for line in read_back.splitlines() if line)
    if line_count != len(items):
        raise OperatorStateError("CandidateBatch row-count read-back failed.")
    return _relative_ref(root, target), digest


def read_candidate_batch_bytes(root: Path, operation_id: str) -> bytes:
    target = operation_dir(root, operation_id) / "candidate_batch.jsonl"
    if not target.exists():
        raise OperatorStateError("CandidateBatch artifact is missing.")
    _assert_safe_target(root, target)
    raw = target.read_bytes()
    _require_candidate_batch_size(raw)
    return raw


def _require_candidate_batch_size(raw: bytes) -> None:
    if len(raw) > MAX_CANDIDATE_BATCH_BYTES:
        raise OperatorStateError("CandidateBatch exceeds the safe size limit.")


def atomic_write_json(root: Path, target: Path, payload: Mapping[str, object]) -> None:
    _assert_safe_target(root, target)
    encoded = (
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")
    if len(encoded) > _MAX_JSON_BYTES:
        raise OperatorStateError("Operator manifest exceeds the safe size limit.")
    target.parent.mkdir(parents=True, exist_ok=True)
    _assert_safe_target(root, target)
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
        try:
            temp.unlink(missing_ok=True)
        finally:
            raise
    if target.read_bytes() != encoded:
        raise OperatorStateError("Atomic JSON write read-back failed.")


def read_json_object(root: Path, path: Path) -> dict[str, object]:
    _assert_safe_target(root, path)
    raw = path.read_bytes()
    if len(raw) > _MAX_JSON_BYTES:
        raise OperatorStateError("Operator manifest exceeds the safe size limit.")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise OperatorStateError("Operator manifest is not valid UTF-8 JSON.") from exc
    if not isinstance(data, dict):
        raise OperatorStateError("Operator manifest root must be an object.")
    return data


class OperatorLock(AbstractContextManager["OperatorLock"]):
    def __init__(self, root: Path) -> None:
        self.root = root
        self.path = root / "operator.lock"
        self._handle = None

    def __enter__(self) -> "OperatorLock":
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
        raise OperatorBusyError("Another HH Operator mutation is already running.") from exc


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
    mode = 0o600
    try:
        fd = os.open(target, flags, mode)
    except FileExistsError as exc:
        raise OperatorStateError("Immutable artifact already exists.") from exc
    try:
        with os.fdopen(fd, "wb", closefd=True) as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
    except Exception:
        target.unlink(missing_ok=True)
        raise


def _safe_child(root: Path, *parts: str) -> Path:
    path = root.joinpath(*parts)
    _assert_contained(root, path)
    current = root
    for part in parts[:-1]:
        current = current / part
        if current.exists() and current.is_symlink():
            raise OperatorStateError("Operator state path must not traverse a symlink.")
    if path.exists() and path.is_symlink():
        raise OperatorStateError("Operator state target must not be a symlink.")
    return path


def _assert_safe_target(root: Path, target: Path) -> None:
    _assert_contained(root, target)
    current = root
    try:
        relative = target.relative_to(root)
    except ValueError as exc:
        raise OperatorStateError("Operator state path escapes runtime root.") from exc
    for part in relative.parts:
        current = current / part
        if current.exists() and current.is_symlink():
            raise OperatorStateError("Operator state path must not traverse a symlink.")


def _assert_contained(root: Path, target: Path) -> None:
    resolved_root = root.resolve(strict=True)
    resolved_target = target.resolve(strict=False)
    try:
        resolved_target.relative_to(resolved_root)
    except ValueError as exc:
        raise OperatorStateError("Operator state path escapes runtime root.") from exc


def _relative_ref(root: Path, target: Path) -> str:
    return target.relative_to(root).as_posix()


def _is_sha256_ref(value: object) -> bool:
    if not isinstance(value, str) or not value.startswith("sha256:"):
        return False
    digest = value.removeprefix("sha256:")
    return len(digest) == 64 and all(char in "0123456789abcdef" for char in digest)
