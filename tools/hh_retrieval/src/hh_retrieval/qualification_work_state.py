from __future__ import annotations

import json
import os
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Mapping, Sequence

from .qualification_state import QualificationStateError, atomic_write_json

WORK_STATE_SCHEMA_VERSION = 1
MAX_WORK_STATE_BYTES = 4 * 1024 * 1024
MAX_COHORTS = 256
MAX_CANDIDATES_PER_COHORT = 7000
_LIFECYCLE_STATES = frozenset({"ACTIVE", "SEMANTIC_COMPLETE", "STOPPED_SAFE"})
_COVERAGE_STATES = frozenset({"PENDING", "SEMANTIC_COMPLETED", "HISTORY_DUPLICATE"})


class QualificationWorkStateError(QualificationStateError):
    pass


class ProcessBusyError(QualificationWorkStateError):
    pass


def empty_work_state() -> dict[str, object]:
    return {
        "schema_version": WORK_STATE_SCHEMA_VERSION,
        "active_cohort_id": None,
        "cohorts": [],
        "network_blocker": None,
    }


def work_state_path(root: Path) -> Path:
    return root / "work_state.json"


def read_work_state(root: Path) -> dict[str, object]:
    path = work_state_path(root)
    if not path.exists():
        return empty_work_state()
    if path.is_symlink() or not path.is_file():
        raise QualificationWorkStateError("Qualification work-state target is unsafe.")
    raw = path.read_bytes()
    if not raw or len(raw) > MAX_WORK_STATE_BYTES:
        raise QualificationWorkStateError("Qualification work-state is empty or oversized.")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise QualificationWorkStateError("Qualification work-state is invalid JSON.") from exc
    if not isinstance(payload, dict):
        raise QualificationWorkStateError("Qualification work-state root must be an object.")
    return validate_work_state(payload)


def write_work_state(root: Path, payload: Mapping[str, object]) -> None:
    validated = validate_work_state(payload)
    try:
        atomic_write_json(
            root,
            work_state_path(root),
            validated,
            max_bytes=MAX_WORK_STATE_BYTES,
        )
    except QualificationStateError as exc:
        raise QualificationWorkStateError(str(exc)) from exc
    if read_work_state(root) != validated:
        raise QualificationWorkStateError("Qualification work-state read-back failed.")


def validate_work_state(payload: Mapping[str, object]) -> dict[str, object]:
    required = {"schema_version", "active_cohort_id", "cohorts", "network_blocker"}
    if set(payload) != required or payload.get("schema_version") != WORK_STATE_SCHEMA_VERSION:
        raise QualificationWorkStateError("Qualification work-state schema is invalid.")
    active = payload.get("active_cohort_id")
    if active is not None:
        active = _safe_id(active, "active_cohort_id")
    cohorts_raw = payload.get("cohorts")
    if not isinstance(cohorts_raw, Sequence) or isinstance(cohorts_raw, (str, bytes)):
        raise QualificationWorkStateError("Qualification cohorts must be an array.")
    if len(cohorts_raw) > MAX_COHORTS:
        raise QualificationWorkStateError("Qualification work-state has too many cohorts.")
    cohorts = [_validate_cohort(item) for item in cohorts_raw]
    cohort_ids = [str(item["cohort_id"]) for item in cohorts]
    if len(set(cohort_ids)) != len(cohort_ids):
        raise QualificationWorkStateError("Qualification cohort identities must be unique.")
    if active is not None and active not in cohort_ids:
        raise QualificationWorkStateError("Active qualification cohort is missing.")
    return {
        "schema_version": WORK_STATE_SCHEMA_VERSION,
        "active_cohort_id": active,
        "cohorts": cohorts,
        "network_blocker": _validate_network_blocker(payload.get("network_blocker")),
    }


def _validate_cohort(value: object) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise QualificationWorkStateError("Qualification cohort must be an object.")
    required = {
        "cohort_id", "source_operation_id", "source_retrieval_run_id", "source_epoch_id",
        "source_candidate_batch_ref", "source_candidate_batch_digest", "operational_contract_ref",
        "lifecycle_state", "candidate_versions", "qualification_refs", "profile_digest",
        "fact_pack_digest", "fact_pack_provenance_digest", "policy_digest", "adapter_ref",
        "model_ref", "legacy_import",
    }
    if set(value) != required:
        raise QualificationWorkStateError("Qualification cohort fields are invalid.")
    cohort_id = _safe_id(value.get("cohort_id"), "cohort_id")
    operation_id = _safe_id(value.get("source_operation_id"), "source_operation_id")
    if cohort_id != operation_id:
        raise QualificationWorkStateError("Qualification cohort must be owned by source operation.")
    lifecycle = value.get("lifecycle_state")
    if lifecycle not in _LIFECYCLE_STATES:
        raise QualificationWorkStateError("Qualification cohort lifecycle is invalid.")
    versions_raw = value.get("candidate_versions")
    if not isinstance(versions_raw, Sequence) or isinstance(versions_raw, (str, bytes)):
        raise QualificationWorkStateError("Qualification candidate_versions must be an array.")
    if not versions_raw or len(versions_raw) > MAX_CANDIDATES_PER_COHORT:
        raise QualificationWorkStateError("Qualification candidate_versions size is invalid.")
    versions = [_validate_candidate_version(item) for item in versions_raw]
    if len({(item["vacancy_id"], item["fingerprint"]) for item in versions}) != len(versions):
        raise QualificationWorkStateError("Qualification candidate versions must be unique.")
    refs_raw = value.get("qualification_refs")
    if not isinstance(refs_raw, Sequence) or isinstance(refs_raw, (str, bytes)):
        raise QualificationWorkStateError("Qualification refs must be an array.")
    refs = [_safe_id(item, "qualification_ref") for item in refs_raw]
    if len(set(refs)) != len(refs):
        raise QualificationWorkStateError("Qualification refs must be unique.")
    pending = sum(item["coverage_state"] == "PENDING" for item in versions)
    if lifecycle == "SEMANTIC_COMPLETE" and pending:
        raise QualificationWorkStateError("Semantic-complete cohort still has pending candidates.")
    batch_ref = value.get("source_candidate_batch_ref")
    if batch_ref != f"operations/{operation_id}/candidate_batch.jsonl":
        raise QualificationWorkStateError("Qualification CandidateBatch ref is invalid.")
    legacy_import = value.get("legacy_import")
    if not isinstance(legacy_import, bool):
        raise QualificationWorkStateError("Qualification legacy_import must be boolean.")
    return {
        "cohort_id": cohort_id,
        "source_operation_id": operation_id,
        "source_retrieval_run_id": _safe_id(value.get("source_retrieval_run_id"), "run_id"),
        "source_epoch_id": _safe_id(value.get("source_epoch_id"), "epoch_id"),
        "source_candidate_batch_ref": batch_ref,
        "source_candidate_batch_digest": _sha256(value.get("source_candidate_batch_digest")),
        "operational_contract_ref": _sha256(value.get("operational_contract_ref")),
        "lifecycle_state": lifecycle,
        "candidate_versions": versions,
        "qualification_refs": refs,
        "profile_digest": _optional_sha256(value.get("profile_digest")),
        "fact_pack_digest": _optional_sha256(value.get("fact_pack_digest")),
        "fact_pack_provenance_digest": _optional_sha256(value.get("fact_pack_provenance_digest")),
        "policy_digest": _optional_sha256(value.get("policy_digest")),
        "adapter_ref": _optional_text(value.get("adapter_ref")),
        "model_ref": _optional_text(value.get("model_ref")),
        "legacy_import": legacy_import,
    }


def _validate_candidate_version(value: object) -> dict[str, object]:
    required = {"vacancy_id", "fingerprint", "disposition", "coverage_state", "qualification_id"}
    if not isinstance(value, Mapping) or set(value) != required:
        raise QualificationWorkStateError("Qualification candidate version fields are invalid.")
    vacancy_id = value.get("vacancy_id")
    if not isinstance(vacancy_id, str) or not vacancy_id.isdigit() or vacancy_id.startswith("0"):
        raise QualificationWorkStateError("Qualification vacancy_id is invalid.")
    coverage = value.get("coverage_state")
    if coverage not in _COVERAGE_STATES:
        raise QualificationWorkStateError("Qualification coverage state is invalid.")
    disposition = value.get("disposition")
    if disposition not in {"NEW", "CHANGED"}:
        raise QualificationWorkStateError("Qualification disposition is invalid.")
    qualification_id = value.get("qualification_id")
    if qualification_id is not None:
        qualification_id = _safe_id(qualification_id, "qualification_id")
    if (coverage == "SEMANTIC_COMPLETED") != (qualification_id is not None):
        raise QualificationWorkStateError("Qualification completion binding is inconsistent.")
    return {
        "vacancy_id": vacancy_id,
        "fingerprint": _sha256(value.get("fingerprint")),
        "disposition": disposition,
        "coverage_state": coverage,
        "qualification_id": qualification_id,
    }


def _validate_network_blocker(value: object) -> dict[str, object] | None:
    if value is None:
        return None
    required = {"reason_code", "source_qualification_id", "recorded_at"}
    if not isinstance(value, Mapping) or set(value) != required:
        raise QualificationWorkStateError("Qualification network blocker fields are invalid.")
    return {
        "reason_code": _safe_id(value.get("reason_code"), "network blocker reason_code"),
        "source_qualification_id": _safe_id(
            value.get("source_qualification_id"), "network blocker source qualification"
        ),
        "recorded_at": _bounded_text(value.get("recorded_at"), "network blocker recorded_at"),
    }


class ProcessLock(AbstractContextManager["ProcessLock"]):
    def __init__(self, root: Path) -> None:
        self.root = root
        self.path = root / "process.lock"
        self._handle = None

    def __enter__(self) -> "ProcessLock":
        if self.path.exists() and self.path.is_symlink():
            raise QualificationWorkStateError("Process lock target must not be a symlink.")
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


def assert_process_available(root: Path) -> None:
    with ProcessLock(root):
        return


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
        raise ProcessBusyError("Canonical HH process is already running.") from exc


def _unlock(handle) -> None:
    if os.name == "nt":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _safe_id(value: object, label: str) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= 128:
        raise QualificationWorkStateError(f"Qualification {label} is invalid.")
    if not value[0].isalnum() or not all(char.isalnum() or char in "._-" for char in value):
        raise QualificationWorkStateError(f"Qualification {label} is invalid.")
    return value


def _sha256(value: object) -> str:
    if not isinstance(value, str) or not value.startswith("sha256:"):
        raise QualificationWorkStateError("Qualification digest is invalid.")
    digest = value.removeprefix("sha256:")
    if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
        raise QualificationWorkStateError("Qualification digest is invalid.")
    return value


def _optional_sha256(value: object) -> str | None:
    return None if value is None else _sha256(value)


def _optional_text(value: object) -> str | None:
    if value is None:
        return None
    return _bounded_text(value, "provenance text")


def _bounded_text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.encode("utf-8")) > 256:
        raise QualificationWorkStateError(f"Qualification {label} is invalid.")
    return value.strip()
