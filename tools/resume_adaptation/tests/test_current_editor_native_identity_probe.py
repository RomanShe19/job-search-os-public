from __future__ import annotations

from resume_adaptation.current_editor_native_identity_probe import (
    _candidate_item_ids,
    _editor_evidence,
    _membership_evidence,
    _parse_editor_controls,
)


def test_editor_evidence_hashes_values_without_returning_them_in_safe_output() -> None:
    html = """
    <form>
      <input name="position" type="text" value="Delivery Manager">
      <textarea name="about">Current summary text</textarea>
      <input name="csrf" type="hidden" value="secret-token">
    </form>
    """
    safe, private, _controls = _editor_evidence(html, key=b"x" * 32)

    assert safe["control_count"] == 3
    assert safe["value_control_count"] == 2
    assert str(safe["identity_sha256"]).startswith("sha256:")
    assert "Current summary text" not in repr(safe)
    assert "Delivery Manager" not in repr(safe)
    assert "secret-token" not in repr(private)


def test_experience_item_id_candidates_require_one_exact_item_level_id() -> None:
    assert _candidate_item_ids(
        [
            {"id": 101, "company": {"id": 999}, "position": "One"},
            {"id": "202", "position": "Two"},
        ]
    ) == ("101", "202")

    assert _candidate_item_ids([{"id": "101", "experienceId": "202"}]) is None
    assert _candidate_item_ids([{"company": {"id": "999"}}]) is None


def test_membership_evidence_requires_target_resume_checked_in_same_group() -> None:
    controls = _parse_editor_controls(
        """
        <input type="checkbox" name="resumeIds" value="abcdefgh" checked>
        <input type="checkbox" name="resumeIds" value="ijklmnop" checked>
        <input type="checkbox" name="other" value="abcdefgh">
        """
    )
    evidence = _membership_evidence(controls, resume_id="abcdefgh")

    assert evidence["membership_ready"] is True
    assert evidence["target_resume_selected"] is True
    assert evidence["selected_membership_count"] == 2
    assert str(evidence["membership_set_sha256"]).startswith("sha256:")


def test_membership_evidence_fails_closed_when_two_checked_groups_match_target() -> None:
    controls = _parse_editor_controls(
        """
        <input type="checkbox" name="resumeIds" value="abcdefgh" checked>
        <input type="checkbox" name="resumeIds" value="ijklmnop" checked>
        <input type="checkbox" name="otherResumeIds" value="abcdefgh" checked>
        <input type="checkbox" name="otherResumeIds" value="qrstuvwx" checked>
        """
    )
    evidence = _membership_evidence(controls, resume_id="abcdefgh")

    assert evidence["membership_ready"] is False
    assert evidence["target_resume_selected"] is True
    assert evidence["selected_membership_count"] == 0
    assert evidence["membership_set_sha256"] is None


def test_membership_evidence_fails_closed_when_target_not_selected() -> None:
    controls = _parse_editor_controls(
        '<input type="checkbox" name="resumeIds" value="abcdefgh">'
    )
    evidence = _membership_evidence(controls, resume_id="abcdefgh")
    assert evidence["membership_ready"] is False
    assert evidence["target_resume_selected"] is False
