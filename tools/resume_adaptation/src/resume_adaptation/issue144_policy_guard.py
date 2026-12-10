"""Accepted career decision lock for Issue #144; not a new scoring system.

Read source-of-truth files from exactly the same pinned git worktree as P7.
No "percentage gate", automatic must-have absolutism, or removal of real
objective blockers is introduced.
"""
from __future__ import annotations

from pathlib import Path
from typing import Mapping

_POLICY_ROOT = Path(__file__).resolve().parents[4]
SOURCE_ANCHORS = {
    "research/SOURCING_GATES.md": (
        "Growth-role principle — ACCEPTED 06.09.2026.",
        "STRETCH` является полноценным положительным решением",
        "`Material gap` и `critical unknown`",
    ),
    "research/process/APPLICATION_PRE_SEND_GATE.md": (
        "не требует 100% совпадения с JD",
        "Growth-role check",
        "Критическое неизвестное",
    ),
}


class AcceptedPolicyDrift(RuntimeError):
    """Previously signed decisions changed or were not loaded."""


def assert_accepted_policy_sources(*, root: Path = _POLICY_ROOT) -> None:
    for rel, anchors in SOURCE_ANCHORS.items():
        path = root / rel
        if not path.is_file() or path.is_symlink():
            raise AcceptedPolicyDrift("POLICY_SOURCE_MISSING:" + rel)
        source = path.read_text(encoding="utf-8")
        if any(anchor not in source for anchor in anchors):
            raise AcceptedPolicyDrift("POLICY_SOURCE_CHANGED_REVIEW_REQUIRED:" + rel)


def split_fit_gaps(
    opp: str, accepted_decision: str, accepted_growth_gaps: tuple[str, ...],
    *, accepted_decisions: Mapping[str, str], objective_blockers: tuple[str, ...] = (),
) -> dict:
    """A known accepted growth gap is not itself an unknown hard blocker.

    Explicitly proven objective blockers always win, regardless of accepted
    APPLY/STRETCH or 70% heuristic. Do not invent blocker proof from missing
    keywords. Caller supplies exact accepted decisions; no historical wave is authoritative.
    Actual fresh JD/HH/Sheets gates are checked downstream.
    """
    expected = accepted_decisions.get(opp)
    if expected not in {"APPLY", "STRETCH"} or accepted_decision != expected:
        raise AcceptedPolicyDrift("FIT_ACCEPTED_DECISION_DRIFT:" + opp)
    if not isinstance(accepted_growth_gaps, tuple) or any(
        not isinstance(x, str) or not x for x in accepted_growth_gaps
    ):
        raise AcceptedPolicyDrift("FIT_GAP_EVIDENCE_INVALID:" + opp)
    if not isinstance(objective_blockers, tuple) or any(
        not isinstance(x, str) or not x for x in objective_blockers
    ):
        raise AcceptedPolicyDrift("OBJECTIVE_BLOCKER_EVIDENCE_INVALID:" + opp)
    return {
        "accepted_fit": accepted_decision,
        "accepted_growth_gaps": list(accepted_growth_gaps),
        "unsupported_central": list(objective_blockers),
        "is_objectively_blocked": bool(objective_blockers),
    }
