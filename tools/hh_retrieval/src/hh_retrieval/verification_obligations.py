from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable

from .qualification_inputs import QualificationInputError, QualificationIntegrityError
from .qualification_reconcile import reconcile_candidate_batch
from .qualification_state import QualificationStateError, read_qualification_manifest
from .qualification_work_state import QualificationWorkStateError
from .verification_qualification_binding import (
    VerificationQualificationBindingError,
    load_cached_candidate_batch,
    load_explicit_qualification_binding,
    qualification_batch_cache,
)
from .verification_state import (
    VerificationStateError,
    read_results_bytes,
    read_verification_manifest,
)

_TARGET_STATES = frozenset({"ACTIONABLE", "HOLD_VERIFY"})


class VerificationObligationError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class VerificationObligation:
    qualification_id: str
    source_operation_id: str
    source_candidate_batch_digest: str
    completed_at: datetime
    target_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class VerificationObligationInventory:
    pending: tuple[VerificationObligation, ...]
    resolved_count: int
    no_target_count: int

    @property
    def verification_pending(self) -> int:
        return len(self.pending)


def derive_verification_obligations(
    *,
    operator_root: str | Path | None,
    qualification_root: Path,
    verification_root: Path,
    operation_ids: Iterable[str] | None = None,
) -> VerificationObligationInventory:
    """Derive exact verification obligations from immutable qualification/verification evidence."""
    with qualification_batch_cache():
        return _derive_verification_obligations(
            operator_root=operator_root,
            qualification_root=qualification_root,
            verification_root=verification_root,
            operation_ids=operation_ids,
        )


def _derive_verification_obligations(
    *,
    operator_root: str | Path | None,
    qualification_root: Path,
    verification_root: Path,
    operation_ids: Iterable[str] | None = None,
) -> VerificationObligationInventory:
    allowed_operations = None if operation_ids is None else frozenset(operation_ids)
    active_qualification_ids = _active_qualification_ids(
        operator_root=operator_root,
        qualification_root=qualification_root,
        operation_ids=allowed_operations,
    )
    resolved = _verification_artifacts_by_qualification(verification_root)
    runs_root = qualification_root / "runs"
    if not runs_root.exists():
        return VerificationObligationInventory((), 0, 0)
    if runs_root.is_symlink() or not runs_root.is_dir():
        raise VerificationObligationError("Qualification runs root is unsafe.")

    pending: list[VerificationObligation] = []
    resolved_count = 0
    no_target_count = 0
    for child in sorted(runs_root.iterdir(), key=lambda item: item.name):
        if child.is_symlink() or not child.is_dir():
            raise VerificationObligationError("Qualification runs contain an unsafe entry.")
        manifest_path = child / "qualification.json"
        if not manifest_path.exists():
            continue
        if manifest_path.is_symlink() or not manifest_path.is_file():
            raise VerificationObligationError("Qualification manifest target is unsafe.")
        try:
            manifest = read_qualification_manifest(qualification_root, child.name)
        except QualificationStateError as exc:
            raise VerificationObligationError(
                "Qualification artifact integrity validation failed."
            ) from exc
        if manifest.get("state") != "COMPLETE":
            continue
        operation_id = manifest.get("source_operation_id")
        if not isinstance(operation_id, str):
            raise VerificationObligationError("Qualification source operation is invalid.")
        if allowed_operations is not None and operation_id not in allowed_operations:
            continue
        if active_qualification_ids is not None and child.name not in active_qualification_ids:
            continue
        try:
            binding = load_explicit_qualification_binding(
                qroot=qualification_root,
                operator_root=operator_root,
                qualification_id=child.name,
            )
        except VerificationQualificationBindingError as exc:
            raise VerificationObligationError(str(exc)) from exc
        target_ids = tuple(
            str(row["vacancy_id"])
            for row in binding.decision_rows
            if row.get("state") in _TARGET_STATES
        )
        if not target_ids:
            no_target_count += 1
            continue
        completed_at = _timestamp(manifest.get("completed_at"), "qualification completed_at")
        candidate_digest = binding.source.candidate_batch_digest
        if candidate_digest is None:
            raise VerificationObligationError(
                "Verification target qualification is missing CandidateBatch digest."
            )
        obligation = VerificationObligation(
            qualification_id=child.name,
            source_operation_id=operation_id,
            source_candidate_batch_digest=candidate_digest,
            completed_at=completed_at,
            target_ids=target_ids,
        )
        matches = resolved.get(child.name, ())
        if matches:
            for verification_id, verification_manifest in matches:
                _validate_resolution(
                    verification_root=verification_root,
                    verification_id=verification_id,
                    manifest=verification_manifest,
                    obligation=obligation,
                    binding_manifest=binding.manifest,
                )
            resolved_count += 1
        else:
            pending.append(obligation)

    pending.sort(key=lambda item: (item.completed_at, item.qualification_id))
    return VerificationObligationInventory(
        pending=tuple(pending),
        resolved_count=resolved_count,
        no_target_count=no_target_count,
    )


def _active_qualification_ids(
    *,
    operator_root: str | Path | None,
    qualification_root: Path,
    operation_ids: frozenset[str] | None,
) -> frozenset[str] | None:
    if operation_ids is None:
        return None
    active: set[str] = set()
    for operation_id in sorted(operation_ids):
        try:
            exact = load_cached_candidate_batch(operator_root, operation_id)
        except QualificationInputError as exc:
            raise VerificationObligationError(
                "Verification obligation source CandidateBatch is unavailable."
            ) from exc
        except QualificationIntegrityError as exc:
            raise VerificationObligationError(
                "Verification obligation source CandidateBatch failed integrity validation."
            ) from exc
        try:
            cohort = reconcile_candidate_batch(exact, qualification_root)
        except QualificationWorkStateError as exc:
            raise VerificationObligationError(str(exc)) from exc
        if cohort is None:
            continue
        refs = cohort.get("qualification_refs")
        if not isinstance(refs, list) or not all(isinstance(item, str) for item in refs):
            raise VerificationObligationError(
                "Reconciled qualification refs are invalid for verification progression."
            )
        active.update(refs)
    return frozenset(active)


def _verification_artifacts_by_qualification(
    verification_root: Path,
) -> dict[str, tuple[tuple[str, dict[str, object]], ...]]:
    runs_root = verification_root / "runs"
    if not runs_root.exists():
        return {}
    if runs_root.is_symlink() or not runs_root.is_dir():
        raise VerificationObligationError("Verification runs root is unsafe.")
    found: dict[str, list[tuple[str, dict[str, object]]]] = {}
    for child in sorted(runs_root.iterdir(), key=lambda item: item.name):
        if child.is_symlink() or not child.is_dir():
            raise VerificationObligationError("Verification runs contain an unsafe entry.")
        manifest_path = child / "verification.json"
        if not manifest_path.exists():
            continue
        if manifest_path.is_symlink() or not manifest_path.is_file():
            raise VerificationObligationError("Verification manifest target is unsafe.")
        try:
            manifest = read_verification_manifest(verification_root, child.name)
        except VerificationStateError as exc:
            raise VerificationObligationError(
                "Verification artifact integrity validation failed."
            ) from exc
        if manifest.get("state") != "COMPLETE":
            continue
        qualification_id = manifest.get("source_qualification_id")
        if not isinstance(qualification_id, str) or not qualification_id:
            raise VerificationObligationError(
                "Verification artifact source qualification is invalid."
            )
        found.setdefault(qualification_id, []).append((child.name, manifest))
    return {key: tuple(value) for key, value in found.items()}


def _validate_resolution(
    *,
    verification_root: Path,
    verification_id: str,
    manifest: dict[str, object],
    obligation: VerificationObligation,
    binding_manifest: dict[str, object],
) -> None:
    expected = {
        "source_qualification_id": obligation.qualification_id,
        "source_operation_id": obligation.source_operation_id,
        "source_retrieval_run_id": binding_manifest.get("source_retrieval_run_id"),
        "source_candidate_batch_digest": obligation.source_candidate_batch_digest,
        "source_operational_contract_ref": binding_manifest.get("source_operational_contract_ref"),
    }
    for field, value in expected.items():
        if manifest.get(field) != value:
            raise VerificationObligationError(
                f"Verification resolution exact-source mismatch: {field}."
            )
    counts = manifest.get("counts")
    if not isinstance(counts, dict) or counts.get("targets") != len(obligation.target_ids):
        raise VerificationObligationError("Verification target accounting is inconsistent.")
    try:
        raw = read_results_bytes(verification_root, verification_id).decode("utf-8")
    except (VerificationStateError, UnicodeDecodeError) as exc:
        raise VerificationObligationError("Verification results are unreadable.") from exc
    result_ids: list[str] = []
    for line in raw.split("\n"):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise VerificationObligationError("Verification results contain malformed JSONL.") from exc
        if not isinstance(row, dict) or not isinstance(row.get("vacancy_id"), str):
            raise VerificationObligationError("Verification result row is malformed.")
        result_ids.append(str(row["vacancy_id"]))
    if len(result_ids) != len(set(result_ids)) or set(result_ids) != set(obligation.target_ids):
        raise VerificationObligationError(
            "Verification results do not cover their exact qualification targets."
        )


def _timestamp(value: object, label: str) -> datetime:
    if not isinstance(value, str):
        raise VerificationObligationError(f"{label} is invalid.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise VerificationObligationError(f"{label} is invalid.") from exc
    if parsed.tzinfo is None:
        raise VerificationObligationError(f"{label} must include timezone.")
    return parsed
