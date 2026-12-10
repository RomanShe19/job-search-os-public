from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from .operator_state import default_runtime_root, validate_runtime_root
from .qualification_state import default_qualification_root, validate_qualification_root
from .qualification_work_state import read_work_state
from .verification_obligations import derive_verification_obligations
from .verification_state import default_verification_root, validate_verification_root


@dataclass(frozen=True, slots=True)
class ProcessProgressSnapshot:
    semantic_completed: int
    semantic_pending: int
    history_duplicates: int
    qualification_ref_count: int
    verification_resolved: int
    verification_no_target: int
    verification_pending: int
    network_blocker: str | None

    def format_status(self) -> str:
        parts = [
            "semantic "
            f"{self.semantic_completed} done / {self.semantic_pending} pending / "
            f"{self.history_duplicates} history",
            f"refs {self.qualification_ref_count}",
            "verification "
            f"{self.verification_resolved} resolved / {self.verification_no_target} no-target / "
            f"{self.verification_pending} pending",
        ]
        if self.network_blocker is not None:
            parts.append(f"blocker {self.network_blocker}")
        return " | ".join(parts)


def process_progress_status(
    *,
    operator_root: str | Path | None = None,
    qualification_root: str | Path | None = None,
    verification_root: str | Path | None = None,
) -> str | None:
    """Return a read-only canonical process heartbeat snapshot.

    This function intentionally owns no locks and performs no writes. Callers should treat
    any exception as observability-only and fall back to a generic activity heartbeat.
    """
    oroot = validate_runtime_root(operator_root or default_runtime_root())
    qroot = validate_qualification_root(qualification_root or default_qualification_root())
    vroot = validate_verification_root(verification_root or default_verification_root())
    state = read_work_state(qroot)
    snapshot = _snapshot_from_state(
        state=state,
        operator_root=oroot,
        qualification_root=qroot,
        verification_root=vroot,
    )
    return snapshot.format_status()


def _snapshot_from_state(
    *,
    state: dict[str, object],
    operator_root: Path,
    qualification_root: Path,
    verification_root: Path,
) -> ProcessProgressSnapshot:
    cohorts = state.get("cohorts")
    if not isinstance(cohorts, list):
        raise ValueError("Qualification work-state cohorts are invalid.")

    coverage = Counter[str]()
    qualification_refs: list[str] = []
    operation_ids: list[str] = []
    for cohort in cohorts:
        if not isinstance(cohort, dict):
            raise ValueError("Qualification work-state cohort is invalid.")
        cohort_id = cohort.get("cohort_id")
        versions = cohort.get("candidate_versions")
        refs = cohort.get("qualification_refs")
        if not isinstance(cohort_id, str):
            raise ValueError("Qualification work-state cohort identity is invalid.")
        if not isinstance(versions, list):
            raise ValueError("Qualification work-state candidate coverage is invalid.")
        if not isinstance(refs, list) or not all(isinstance(item, str) for item in refs):
            raise ValueError("Qualification work-state qualification refs are invalid.")
        operation_ids.append(cohort_id)
        qualification_refs.extend(refs)
        for item in versions:
            if not isinstance(item, dict) or not isinstance(item.get("coverage_state"), str):
                raise ValueError("Qualification work-state candidate coverage is invalid.")
            coverage[str(item["coverage_state"])] += 1

    if operation_ids:
        inventory = derive_verification_obligations(
            operator_root=operator_root,
            qualification_root=qualification_root,
            verification_root=verification_root,
            operation_ids=tuple(operation_ids),
        )
        resolved = inventory.resolved_count
        no_target = inventory.no_target_count
        pending = inventory.verification_pending
    else:
        resolved = 0
        no_target = 0
        pending = 0

    return ProcessProgressSnapshot(
        semantic_completed=coverage["SEMANTIC_COMPLETED"],
        semantic_pending=coverage["PENDING"],
        history_duplicates=coverage["HISTORY_DUPLICATE"],
        qualification_ref_count=len(qualification_refs),
        verification_resolved=resolved,
        verification_no_target=no_target,
        verification_pending=pending,
        network_blocker=_network_blocker_reason(state.get("network_blocker")),
    )


def _network_blocker_reason(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, str) and value:
        return value
    if isinstance(value, dict):
        for key in ("reason_code", "network_blocker_reason"):
            reason = value.get(key)
            if isinstance(reason, str) and reason:
                return reason
    return "PRESENT"
