class ResumeAdaptationError(Exception):
    """Base error for deterministic resume-adaptation failures."""


class PlannerError(ResumeAdaptationError):
    """Planner input is missing or ambiguous."""


class ChannelRoutingError(ResumeAdaptationError):
    """Application channel mechanics are insufficient or contradictory."""


class SourceSnapshotError(ResumeAdaptationError):
    """Pinned source snapshot is missing, stale, or structurally invalid."""


class HHVerificationAdapterError(SourceSnapshotError):
    """Accepted HH verification evidence is missing, stale, or inconsistent."""


class DryRunError(ResumeAdaptationError):
    """Read-only batch orchestration cannot proceed safely."""
