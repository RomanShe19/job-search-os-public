"""Read-only orchestration of accepted Issue 147 evidence into typed intake items."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from hh_retrieval.issue147_saved_recovery import RecoveryError, snapshot
from hh_retrieval.verification_obligations import VerificationObligationError
from hh_retrieval.verification_qualification_binding import qualification_batch_cache
from hh_retrieval.verification_state import read_results_bytes, read_verification_manifest

from .issue147_intake_executor import ApprovedIntake
from .issue147_verified_intake import VerifiedIntakeHold, build_verified_intake


@dataclass(frozen=True, slots=True)
class IntakeHold:
    vacancy_id: str
    reason: str


@dataclass(frozen=True, slots=True)
class IntakeBatchReport:
    items: tuple[ApprovedIntake, ...]
    holds: tuple[IntakeHold, ...]
    skipped_existing: tuple[str, ...]
    verified_cohort_total: int
    positive_count: int
    batch_status: str


class IntakeBatchError(RuntimeError):
    """Sanitized systemic failure; caller must abort without writing."""


_OPP = re.compile(r"OPP-[0-9]{4,}")
_SYSTEMIC_PREFIXES = (
    "CURRENT_CONTEXT_DIGEST_MISMATCH", "MVP_C_CONTRACT_MISMATCH",
    "QUALIFICATION_SOURCE_BINDING_INVALID", "QUALIFICATION_CONTEXT_DIGEST_MISMATCH",
    "FULL_JD_SOURCE_EVIDENCE_MISSING_OR_INVALID",
    "FULL_JD_SOURCE_EVIDENCE_MISSING_OR_MISMATCHED",
    "FULL_JD_SOURCE_EVIDENCE_DIGEST_MISMATCH", "FULL_JD_SOURCE_FACT_MISMATCH",
)


def prepare_intake_batch(
    *, operation_id: str, operator_root: Path, qualification_root: Path,
    verification_root: Path, phase10_store_path: Path,
    expected_pipeline_digest: str, expected_policy_digest: str,
    expected_profile_digest: str, batch_id: str,
    priority: str, track: str, next_action: str,
    known_vacancy_ids: Iterable[str], existing_opportunity_ids: Iterable[str],
) -> IntakeBatchReport:
    """Build a pure dry-run report from fully resolved saved evidence and caller sets."""
    try:
        recovered = snapshot(operation_id=operation_id, operator_root=operator_root,
                             qualification_root=qualification_root, verification_root=verification_root)
    except RecoveryError as exc:
        raise IntakeBatchError(exc.reason) from None
    except VerificationObligationError:
        raise IntakeBatchError("VERIFICATION_ARTIFACT_INVALID") from None
    totals = recovered["totals"]
    if totals["never_attempted"] or totals["source_unresolved"]:
        raise IntakeBatchError("TARGETS_NOT_FULLY_RESOLVED")
    qualifications = recovered["qualifications"]
    cohort = sum(q["target_count"] for q in qualifications)
    known_values = tuple(known_vacancy_ids)
    if (any(not isinstance(value, str) or not re.fullmatch(r"[0-9]+", value) for value in known_values)
            or len(set(known_values)) != len(known_values)):
        raise IntakeBatchError("KNOWN_VACANCY_IDS_INVALID")
    known = set(known_values)
    existing = tuple(existing_opportunity_ids)
    if (any(not isinstance(value, str) or not _OPP.fullmatch(value) for value in existing)
            or len(set(existing)) != len(existing)):
        raise IntakeBatchError("EXISTING_OPPORTUNITY_ID_INVALID")
    occupied = set(existing)
    suffix = max((int(value[4:]) for value in occupied), default=0)
    rows_by_id: dict[str, tuple[str, dict[str, object]]] = {}
    with qualification_batch_cache():
        for qualification in qualifications:
            verification_id = qualification["verification_id"]
            if not verification_id:
                raise IntakeBatchError("VERIFICATION_ARTIFACT_MISSING")
            try:
                raw = read_results_bytes(verification_root, verification_id)
                rows = [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
                read_verification_manifest(verification_root, verification_id)
            except Exception:
                raise IntakeBatchError("VERIFICATION_ARTIFACT_INVALID") from None
            for row in rows:
                vacancy_id = row.get("vacancy_id") if isinstance(row, dict) else None
                if (not isinstance(vacancy_id, str) or not re.fullmatch(r"[0-9]+", vacancy_id)
                        or vacancy_id in rows_by_id):
                    raise IntakeBatchError("EFFECTIVE_LEAF_ID_INVALID_OR_DUPLICATED")
                rows_by_id[vacancy_id] = (verification_id, row)
    if (len(rows_by_id) != cohort or totals.get("targets") != cohort
            or totals.get("resolved_source") != cohort):
        raise IntakeBatchError("COHORT_ACCOUNTING_INVALID")

    items: list[ApprovedIntake] = []
    holds: list[IntakeHold] = []
    skipped: list[str] = []
    positive_count = 0
    for vacancy_id, (verification_id, row) in rows_by_id.items():
        state = row.get("state")
        if state in {"READY", "PREPARATION_REQUIRED"}:
            positive_count += 1
            if vacancy_id in known:
                skipped.append(vacancy_id)
                continue
            candidate_suffix = suffix + 1
            opportunity_id = f"OPP-{candidate_suffix:04d}"
            while opportunity_id in occupied:
                candidate_suffix += 1
                opportunity_id = f"OPP-{candidate_suffix:04d}"
            try:
                item = build_verified_intake(
                    verification_root=verification_root, qualification_root=qualification_root,
                    operator_root=operator_root, verification_id=verification_id,
                    vacancy_id=vacancy_id, opportunity_id=opportunity_id, batch_id=batch_id,
                    priority=priority, track=track, next_action=next_action,
                    phase10_store_path=phase10_store_path,
                    expected_pipeline_digest=expected_pipeline_digest,
                    expected_policy_digest=expected_policy_digest,
                    expected_profile_digest=expected_profile_digest, now=None,
                )
            except VerifiedIntakeHold as exc:
                reason = str(exc)
                if reason.startswith(_SYSTEMIC_PREFIXES):
                    raise IntakeBatchError("VERIFICATION_BINDING_INVALID") from None
                holds.append(IntakeHold(vacancy_id, reason))
                continue
            except Exception:
                raise IntakeBatchError("INTAKE_BUILDER_FAILED") from None
            items.append(item)
            occupied.add(opportunity_id)
            suffix = candidate_suffix
        else:
            holds.append(IntakeHold(vacancy_id, str(state)))

    accounted_positive = len(items) + len(skipped) + sum(
        1 for hold in holds
        if rows_by_id[hold.vacancy_id][1].get("state") in {"READY", "PREPARATION_REQUIRED"}
    )
    if (positive_count != accounted_positive or cohort != len(items) + len(skipped) + len(holds)
            or totals.get("targets") != totals.get("resolved_source")
            + totals.get("source_unresolved", 0) + totals.get("never_attempted", 0)):
        raise IntakeBatchError("COHORT_ACCOUNTING_INVALID")
    return IntakeBatchReport(tuple(items), tuple(holds), tuple(skipped), cohort,
                             positive_count, "READY" if not holds else "HOLD")
