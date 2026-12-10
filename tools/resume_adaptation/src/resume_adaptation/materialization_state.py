from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from .materialization_intent import HHMaterializationAction, HHMaterializationIntent


class MaterializationStateError(ValueError):
    """A materialization execution-state transition is not allowed."""


class MaterializationExecutionState(StrEnum):
    PLANNED = "PLANNED"
    PRECONDITION_BLOCKED = "PRECONDITION_BLOCKED"
    PRECONDITIONS_VERIFIED = "PRECONDITIONS_VERIFIED"
    INVENTORY_RESOLVED = "INVENTORY_RESOLVED"
    WRITE_REQUIRED = "WRITE_REQUIRED"
    REUSE_SELECTED = "REUSE_SELECTED"
    WRITE_EXECUTED = "WRITE_EXECUTED"
    READBACK_VERIFIED = "READBACK_VERIFIED"
    RECONCILIATION_REQUIRED = "RECONCILIATION_REQUIRED"
    PROVENANCE_CAPTURED = "PROVENANCE_CAPTURED"
    PIPELINE_LINK_INTENT_READY = "PIPELINE_LINK_INTENT_READY"
    SUPERSEDED = "SUPERSEDED"
    FAILED = "FAILED"


_TERMINAL_STATES = frozenset(
    {
        MaterializationExecutionState.PRECONDITION_BLOCKED,
        MaterializationExecutionState.SUPERSEDED,
        MaterializationExecutionState.FAILED,
    }
)

_ALLOWED_TRANSITIONS: dict[
    MaterializationExecutionState,
    frozenset[MaterializationExecutionState],
] = {
    MaterializationExecutionState.PLANNED: frozenset(
        {
            MaterializationExecutionState.PRECONDITION_BLOCKED,
            MaterializationExecutionState.PRECONDITIONS_VERIFIED,
            MaterializationExecutionState.FAILED,
        }
    ),
    MaterializationExecutionState.PRECONDITIONS_VERIFIED: frozenset(
        {
            MaterializationExecutionState.INVENTORY_RESOLVED,
            MaterializationExecutionState.FAILED,
        }
    ),
    MaterializationExecutionState.INVENTORY_RESOLVED: frozenset(
        {
            MaterializationExecutionState.WRITE_REQUIRED,
            MaterializationExecutionState.REUSE_SELECTED,
            MaterializationExecutionState.RECONCILIATION_REQUIRED,
            MaterializationExecutionState.FAILED,
        }
    ),
    MaterializationExecutionState.WRITE_REQUIRED: frozenset(
        {
            MaterializationExecutionState.WRITE_EXECUTED,
            MaterializationExecutionState.FAILED,
        }
    ),
    MaterializationExecutionState.REUSE_SELECTED: frozenset(
        {
            MaterializationExecutionState.READBACK_VERIFIED,
            MaterializationExecutionState.RECONCILIATION_REQUIRED,
            MaterializationExecutionState.FAILED,
        }
    ),
    MaterializationExecutionState.WRITE_EXECUTED: frozenset(
        {
            MaterializationExecutionState.READBACK_VERIFIED,
            MaterializationExecutionState.RECONCILIATION_REQUIRED,
            MaterializationExecutionState.FAILED,
        }
    ),
    MaterializationExecutionState.READBACK_VERIFIED: frozenset(
        {
            MaterializationExecutionState.PROVENANCE_CAPTURED,
            MaterializationExecutionState.FAILED,
        }
    ),
    MaterializationExecutionState.RECONCILIATION_REQUIRED: frozenset(
        {
            MaterializationExecutionState.READBACK_VERIFIED,
            MaterializationExecutionState.SUPERSEDED,
            MaterializationExecutionState.FAILED,
        }
    ),
    MaterializationExecutionState.PROVENANCE_CAPTURED: frozenset(
        {
            MaterializationExecutionState.PIPELINE_LINK_INTENT_READY,
            MaterializationExecutionState.SUPERSEDED,
            MaterializationExecutionState.FAILED,
        }
    ),
    MaterializationExecutionState.PIPELINE_LINK_INTENT_READY: frozenset(
        {
            MaterializationExecutionState.SUPERSEDED,
            MaterializationExecutionState.FAILED,
        }
    ),
}


@dataclass(frozen=True)
class MaterializationStateTransition:
    from_state: MaterializationExecutionState
    to_state: MaterializationExecutionState
    reason: str


def initial_state_for_intent(intent: HHMaterializationIntent) -> MaterializationExecutionState:
    if intent.action is HHMaterializationAction.BLOCKED:
        return MaterializationExecutionState.PRECONDITION_BLOCKED
    return MaterializationExecutionState.PRECONDITIONS_VERIFIED


def transition_materialization_state(
    current: MaterializationExecutionState,
    target: MaterializationExecutionState,
    *,
    reason: str,
) -> MaterializationStateTransition:
    if not reason.strip():
        raise MaterializationStateError("MATERIALIZATION_STATE_REASON_REQUIRED")
    if current in _TERMINAL_STATES:
        raise MaterializationStateError(
            f"MATERIALIZATION_STATE_TERMINAL:{current.value}->{target.value}"
        )
    allowed = _ALLOWED_TRANSITIONS.get(current, frozenset())
    if target not in allowed:
        raise MaterializationStateError(
            f"MATERIALIZATION_STATE_TRANSITION_INVALID:{current.value}->{target.value}"
        )
    return MaterializationStateTransition(
        from_state=current,
        to_state=target,
        reason=reason.strip(),
    )


def state_after_inventory_resolution(
    intent: HHMaterializationIntent,
) -> MaterializationExecutionState:
    if not intent.ready:
        raise MaterializationStateError("MATERIALIZATION_INTENT_NOT_READY")
    if intent.action is HHMaterializationAction.CREATE_REQUIRED:
        return MaterializationExecutionState.WRITE_REQUIRED
    if intent.action is HHMaterializationAction.REUSE_EXISTING:
        return MaterializationExecutionState.REUSE_SELECTED
    raise MaterializationStateError("MATERIALIZATION_INTENT_ACTION_INVALID")


__all__ = [
    "MaterializationExecutionState",
    "MaterializationStateError",
    "MaterializationStateTransition",
    "initial_state_for_intent",
    "state_after_inventory_resolution",
    "transition_materialization_state",
]
