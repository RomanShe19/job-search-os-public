"""Accepted 70% growth-role contract: fail if canonical repo decisions drift."""
from __future__ import annotations

from pathlib import Path
import pytest
from resume_adaptation.issue144_policy_guard import (
    AcceptedPolicyDrift,
    assert_accepted_policy_sources, split_fit_gaps,
)


def test_real_sources_locked_at_repo_revision() -> None:
    assert_accepted_policy_sources()


@pytest.mark.parametrize("opportunity_id,decision", [("OPP-9001", "APPLY"), ("OPP-9002", "STRETCH")])
def test_growth_gap_is_not_automatic_hard_blocker(
    opportunity_id: str, decision: str,
) -> None:
    result = split_fit_gaps(
        opportunity_id, decision, ("accepted_additional_practice_not_proven",),
        accepted_decisions={opportunity_id: decision},
    )
    assert result["accepted_fit"] == decision
    assert result["accepted_growth_gaps"] == ["accepted_additional_practice_not_proven"]
    assert result["unsupported_central"] == []
    assert result["is_objectively_blocked"] is False


def test_real_objective_blocker_remains_a_blocker_even_for_stretch() -> None:
    evidence = split_fit_gaps(
        "OPP-0099", "STRETCH", ("capacity_planning_unproven",),
        accepted_decisions={"OPP-0099": "STRETCH"},
        objective_blockers=("required_certificate_absent",),
    )
    assert evidence["unsupported_central"] == ["required_certificate_absent"]
    assert evidence["is_objectively_blocked"] is True


def test_silent_reversal_of_accepted_fit_is_refused() -> None:
    with pytest.raises(AcceptedPolicyDrift, match="FIT_ACCEPTED_DECISION_DRIFT"):
        split_fit_gaps("OPP-0054", "SKIP", (), accepted_decisions={"OPP-0054": "APPLY"})


def test_missing_or_changed_source_fails_before_any_hh(tmp_path: Path) -> None:
    with pytest.raises(AcceptedPolicyDrift, match="POLICY_SOURCE_MISSING"):
        assert_accepted_policy_sources(root=tmp_path)
    source = tmp_path / "research"
    (source / "process").mkdir(parents=True)
    (source / "SOURCING_GATES.md").write_text("Unapproved 100% requirement", encoding="utf8")
    with pytest.raises(AcceptedPolicyDrift, match="POLICY_SOURCE_CHANGED"):
        assert_accepted_policy_sources(root=tmp_path)


def test_missing_acceptance_is_not_inferred():
    with pytest.raises(AcceptedPolicyDrift, match="FIT_ACCEPTED_DECISION_DRIFT"):
        split_fit_gaps("OPP-9001", "APPLY", (), accepted_decisions={})
