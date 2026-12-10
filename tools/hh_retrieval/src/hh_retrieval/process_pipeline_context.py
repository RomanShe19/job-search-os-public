from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Iterator

from . import verification_service
from .operator_state import default_runtime_root, validate_runtime_root
from .process_service import ProcessServiceError, _backlog_snapshot
from .qualification_state import default_qualification_root, validate_qualification_root
from .qualification_work_state import ProcessLock
from .verification_state import default_verification_root, validate_verification_root


class PipelineProcessMode(str, Enum):
    FRESH_ONLINE_REQUIRED = "FRESH_ONLINE_REQUIRED"
    QUALIFICATION_BOUND_REPLAY = "QUALIFICATION_BOUND_REPLAY"
    NO_PIPELINE_REQUIRED = "NO_PIPELINE_REQUIRED"


@dataclass(frozen=True, slots=True)
class PipelineProcessContext:
    mode: PipelineProcessMode
    operation_ids: tuple[str, ...]
    semantic_pending: int
    verification_pending: int
    stopped_reason: str | None


def inspect_pipeline_process_context(
    *,
    operator_root: str | Path | None = None,
    qualification_root: str | Path | None = None,
    verification_root: str | Path | None = None,
) -> PipelineProcessContext:
    """Classify whether canonical process needs current online Pipeline evidence.

    A verification-only saved backlog is already bound to immutable qualification artifacts.
    Requiring a new live Pipeline read before finishing those exact obligations can only create
    mutable-input drift; the historical snapshot is instead accepted solely by exact digest
    binding during that replay. Semantic progression or a possible fresh ROUTINE still requires
    current Pipeline evidence.
    """
    oroot = validate_runtime_root(operator_root or default_runtime_root())
    qroot = validate_qualification_root(qualification_root or default_qualification_root())
    vroot = validate_verification_root(verification_root or default_verification_root())

    with ProcessLock(qroot):
        try:
            snapshot = _backlog_snapshot(
                operator_root=oroot,
                qualification_root=qroot,
                verification_root=vroot,
            )
        except ProcessServiceError:
            raise
        except Exception as exc:
            raise ProcessServiceError("Pipeline process-context inspection failed closed.") from exc

    if snapshot.stopped_reason is not None:
        mode = PipelineProcessMode.NO_PIPELINE_REQUIRED
    elif snapshot.semantic_pending == 0 and snapshot.verification_pending > 0:
        mode = PipelineProcessMode.QUALIFICATION_BOUND_REPLAY
    else:
        mode = PipelineProcessMode.FRESH_ONLINE_REQUIRED

    return PipelineProcessContext(
        mode=mode,
        operation_ids=snapshot.operation_ids,
        semantic_pending=snapshot.semantic_pending,
        verification_pending=snapshot.verification_pending,
        stopped_reason=snapshot.stopped_reason,
    )


@contextmanager
def qualification_bound_pipeline_replay() -> Iterator[None]:
    """Allow stale Pipeline bytes only for verification bound to their exact digest.

    verification_service still performs its normal qualification-context digest check. This
    context changes only the age gate, not content/provenance equality. It is intentionally
    process-local and restored immediately after the verification-only invocation.
    """
    original = verification_service.load_pipeline_snapshot

    def load_bound_snapshot(path, *, now=None, max_age_hours=24.0):
        del max_age_hours
        return original(path, now=now, max_age_hours=1_000_000_000.0)

    verification_service.load_pipeline_snapshot = load_bound_snapshot
    try:
        yield
    finally:
        verification_service.load_pipeline_snapshot = original
