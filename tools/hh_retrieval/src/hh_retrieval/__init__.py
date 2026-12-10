"""Local-only HH retrieval adapter contracts and safety primitives."""

from .bootstrap import (
    SessionInputError,
    SessionInputKind,
    SessionMaterial,
    SessionValidationResult,
    classify_validation_response,
    parse_session_input,
    read_restricted_secret_file,
    read_secret_input,
)
from .contracts import (
    Checkpoint,
    ControlAuditCompletion,
    FailureKind,
    FullJDRecord,
    Observation,
    PageCompletion,
    PartitionCompletion,
    PrecisionMatrixCompletion,
    QueryCompletion,
    RawVacancyCard,
    ScopeCompletion,
    SessionState,
)
from .runtime import LiveNetworkDenied, RuntimePolicy, require_live_hh_allowed

__all__ = [
    "Checkpoint",
    "ControlAuditCompletion",
    "FailureKind",
    "FullJDRecord",
    "LiveNetworkDenied",
    "Observation",
    "PageCompletion",
    "PartitionCompletion",
    "PrecisionMatrixCompletion",
    "QueryCompletion",
    "RawVacancyCard",
    "RuntimePolicy",
    "ScopeCompletion",
    "SessionInputError",
    "SessionInputKind",
    "SessionMaterial",
    "SessionState",
    "SessionValidationResult",
    "classify_validation_response",
    "parse_session_input",
    "read_restricted_secret_file",
    "read_secret_input",
    "require_live_hh_allowed",
]
