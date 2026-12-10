from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Iterable

from .qualification_state import default_qualification_root, validate_qualification_root
from .qualification_work_state import ProcessLock, read_work_state, write_work_state
from .verification_models import VerificationReasonCode, VerificationState
from .verification_obligations import (
    VerificationObligationError,
    derive_verification_obligations,
)
from .verification_qualification_binding import qualification_batch_cache
from .verification_service import (
    ExactFetcher,
    PreparationVerifier,
    SemanticVerifier,
    VerificationServiceError,
    verify,
)
from .verification_state import default_verification_root, validate_verification_root

_NETWORK_BLOCKER_REASONS = frozenset(
    {
        VerificationReasonCode.SOURCE_FETCH_FAILED,
        VerificationReasonCode.SESSION_UNAVAILABLE,
        VerificationReasonCode.SESSION_CHALLENGED,
        VerificationReasonCode.RATE_LIMITED,
        VerificationReasonCode.PARSER_FAILURE,
        VerificationReasonCode.SOURCE_INTEGRITY_UNCERTAIN,
    }
)


class VerificationProgressError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class VerificationProgressResult:
    state: str
    reason_code: str
    resolved_this_invocation: int
    verification_pending: int
    no_target_count: int
    blocker_qualification_id: str | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "state": self.state,
            "reason_code": self.reason_code,
            "resolved_this_invocation": self.resolved_this_invocation,
            "verification_pending": self.verification_pending,
            "no_target_count": self.no_target_count,
            "blocker_qualification_id": self.blocker_qualification_id,
        }


def drain_pending_verifications(
    *,
    operator_root: str | Path | None = None,
    qualification_root: str | Path | None = None,
    verification_root: str | Path | None = None,
    qualification_config: str | Path | None = None,
    repo_root: str | Path | None = None,
    operation_ids: Iterable[str] | None = None,
    now: datetime | None = None,
    fetcher: ExactFetcher | None = None,
    semantic_verifier: SemanticVerifier | None = None,
    final_verifier: PreparationVerifier | None = None,
    semantic_workers: int | None = None,
    sourcing_only: bool = False,
    sleeper=time.sleep,
) -> VerificationProgressResult:
    qroot = validate_qualification_root(qualification_root or default_qualification_root())
    vroot = validate_verification_root(verification_root or default_verification_root())
    with ProcessLock(qroot):
        return drain_pending_verifications_locked(
            operator_root=operator_root,
            qualification_root=qroot,
            verification_root=vroot,
            qualification_config=qualification_config,
            repo_root=repo_root,
            operation_ids=operation_ids,
            now=now,
            fetcher=fetcher,
            semantic_verifier=semantic_verifier,
            final_verifier=final_verifier,
            semantic_workers=semantic_workers,
            sourcing_only=sourcing_only,
            sleeper=sleeper,
        )


def drain_pending_verifications_locked(
    *,
    operator_root: str | Path | None,
    qualification_root: Path,
    verification_root: Path,
    qualification_config: str | Path | None = None,
    repo_root: str | Path | None = None,
    operation_ids: Iterable[str] | None = None,
    now: datetime | None = None,
    fetcher: ExactFetcher | None = None,
    semantic_verifier: SemanticVerifier | None = None,
    final_verifier: PreparationVerifier | None = None,
    semantic_workers: int | None = None,
    sourcing_only: bool = False,
    sleeper=time.sleep,
) -> VerificationProgressResult:
    """Resolve oldest derived obligations until complete or first accepted source blocker."""
    with qualification_batch_cache():
        return _drain_pending_verifications_locked(
            operator_root=operator_root,
            qualification_root=qualification_root,
            verification_root=verification_root,
            qualification_config=qualification_config,
            repo_root=repo_root,
            operation_ids=operation_ids,
            now=now,
            fetcher=fetcher,
            semantic_verifier=semantic_verifier,
            final_verifier=final_verifier,
            semantic_workers=semantic_workers,
            sourcing_only=sourcing_only,
            sleeper=sleeper,
        )


def _drain_pending_verifications_locked(
    *,
    operator_root: str | Path | None,
    qualification_root: Path,
    verification_root: Path,
    qualification_config: str | Path | None = None,
    repo_root: str | Path | None = None,
    operation_ids: Iterable[str] | None = None,
    now: datetime | None = None,
    fetcher: ExactFetcher | None = None,
    semantic_verifier: SemanticVerifier | None = None,
    final_verifier: PreparationVerifier | None = None,
    semantic_workers: int | None = None,
    sourcing_only: bool = False,
    sleeper=time.sleep,
) -> VerificationProgressResult:
    current = (now or datetime.now(UTC)).astimezone(UTC)
    operation_scope = None if operation_ids is None else tuple(operation_ids)
    try:
        inventory = derive_verification_obligations(
            operator_root=operator_root,
            qualification_root=qualification_root,
            verification_root=verification_root,
            operation_ids=operation_scope,
        )
    except VerificationObligationError as exc:
        raise VerificationProgressError(str(exc)) from exc

    if not inventory.pending:
        _write_blocker(qualification_root, None)
        return VerificationProgressResult(
            state="COMPLETE",
            reason_code="NONE",
            resolved_this_invocation=0,
            verification_pending=0,
            no_target_count=inventory.no_target_count,
        )

    resolved = 0
    for obligation in inventory.pending:
        try:
            result = verify(
                operator_root=operator_root,
                qualification_root=qualification_root,
                verification_root=verification_root,
                qualification_config=qualification_config,
                qualification_id=obligation.qualification_id,
                repo_root=repo_root,
                now=now,
                fetcher=fetcher,
                semantic_verifier=semantic_verifier,
                final_verifier=final_verifier,
                semantic_workers=semantic_workers,
                sourcing_only=sourcing_only,
                sleeper=sleeper,
            )
        except VerificationServiceError as exc:
            if exc.reason_code in _NETWORK_BLOCKER_REASONS:
                _write_blocker(
                    qualification_root,
                    {
                        "reason_code": exc.reason_code.value,
                        "source_qualification_id": obligation.qualification_id,
                        "recorded_at": current.isoformat(),
                    },
                )
                remaining = _inventory(
                    operator_root=operator_root,
                    qualification_root=qualification_root,
                    verification_root=verification_root,
                    operation_ids=operation_scope,
                )
                return VerificationProgressResult(
                    state="STOPPED_SAFE",
                    reason_code=exc.reason_code.value,
                    resolved_this_invocation=resolved,
                    verification_pending=remaining.verification_pending,
                    no_target_count=remaining.no_target_count,
                    blocker_qualification_id=obligation.qualification_id,
                )
            raise VerificationProgressError(str(exc)) from exc
        if (
            result.state is not VerificationState.RESULTS_READY
            or result.verification_id is None
            or result.source_qualification_id != obligation.qualification_id
        ):
            raise VerificationProgressError(
                "Verification obligation did not produce an exact durable resolution artifact."
            )
        resolved += 1

    final_inventory = _inventory(
        operator_root=operator_root,
        qualification_root=qualification_root,
        verification_root=verification_root,
        operation_ids=operation_scope,
    )
    if final_inventory.verification_pending:
        raise VerificationProgressError(
            "Verification progression finished without resolving all attempted obligations."
        )
    _write_blocker(qualification_root, None)
    return VerificationProgressResult(
        state="COMPLETE",
        reason_code="NONE",
        resolved_this_invocation=resolved,
        verification_pending=0,
        no_target_count=final_inventory.no_target_count,
    )


def _inventory(
    *,
    operator_root: str | Path | None,
    qualification_root: Path,
    verification_root: Path,
    operation_ids: tuple[str, ...] | None,
):
    try:
        return derive_verification_obligations(
            operator_root=operator_root,
            qualification_root=qualification_root,
            verification_root=verification_root,
            operation_ids=operation_ids,
        )
    except VerificationObligationError as exc:
        raise VerificationProgressError(str(exc)) from exc


def _write_blocker(qualification_root: Path, blocker: dict[str, object] | None) -> None:
    state = read_work_state(qualification_root)
    updated = dict(state)
    updated["network_blocker"] = blocker
    write_work_state(qualification_root, updated)
