from __future__ import annotations

from pathlib import Path

from .operator_state import default_runtime_root, validate_runtime_root
from .process_service import _backlog_snapshot, _write_lifecycle_receipts
from .qualification_state import default_qualification_root, validate_qualification_root
from .qualification_work_state import ProcessLock
from .verification_state import default_verification_root, validate_verification_root


def refresh_lifecycle_receipts_after_failure(
    *,
    operator_root: str | Path | None = None,
    qualification_root: str | Path | None = None,
    verification_root: str | Path | None = None,
) -> None:
    """Refresh lifecycle indexes from the latest persisted process work-state after failure.

    This helper performs no retrieval, browser navigation, semantic evaluation, or exact
    verification. It is intentionally invoked only after the canonical process has already
    unwound and released its process-wide lock. A later process invocation remains the owner
    of any semantic/work-state reconciliation that is still required.
    """
    oroot = validate_runtime_root(operator_root or default_runtime_root())
    qroot = validate_qualification_root(qualification_root or default_qualification_root())
    vroot = validate_verification_root(verification_root or default_verification_root())

    with ProcessLock(qroot):
        snapshot = _backlog_snapshot(
            operator_root=oroot,
            qualification_root=qroot,
            verification_root=vroot,
        )
        _write_lifecycle_receipts(
            operator_root=oroot,
            qualification_root=qroot,
            verification_root=vroot,
            operation_ids=snapshot.operation_ids,
        )
