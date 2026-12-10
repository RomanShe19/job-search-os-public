from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from hh_retrieval.phase16_objective_gates import (
    ObjectiveGateDecision,
    Phase16ObjectiveGateError,
    apply_objective_gate_decisions,
    load_phase16_reviewable_handoff,
)


@pytest.fixture(autouse=True)
def _local_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)


def _row(vacancy_id: str, state: str) -> dict[str, object]:
    base: dict[str, object] = {
        "vacancy_id": vacancy_id,
        "phase16_revision": "phase16-downstream-handoff-v1",
        "sourcing_state": state,
        "handoff_state": state,
        "geography_eligibility": "PENDING",
        "work_from_russia": "PENDING",
        "scope_eligibility": "PENDING",
        "eligibility": "PENDING",
        "fit": "PENDING",
        "duplicate_check": "PENDING_PIPELINE_HISTORY",
        "cv_adaptation": "PENDING",
    }
    if state == "VERIFIED_LIVE_PENDING_GATES":
        base.update(
            {
                "live_status": "ACTIVE",
                "external_content_trust": "UNTRUSTED_EXTERNAL_JD",
                "full_jd": "Untrusted vacancy description",
            }
        )
    elif state == "HOLD_VERIFY":
        base.update({"live_status": "UNVERIFIED", "full_jd": None})
    elif state == "HISTORY":
        base.update({"live_status": "UNVERIFIED", "full_jd": None, "duplicate_check": "HISTORY"})
    return base


def _write_jsonl(path: Path, rows: list[dict[str, object]]) -> str:
    text = "".join(
        json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
        for row in rows
    )
    path.write_bytes(text.encode("utf-8"))
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_loads_only_reviewable_rows_and_conserves_partition(tmp_path: Path) -> None:
    path = tmp_path / "phase16.jsonl"
    digest = _write_jsonl(
        path,
        [
            _row("101", "VERIFIED_LIVE_PENDING_GATES"),
            _row("102", "VERIFIED_LIVE_PENDING_GATES"),
            _row("103", "HOLD_VERIFY"),
            _row("104", "HISTORY"),
        ],
    )

    rows = load_phase16_reviewable_handoff(
        path,
        expected_digest=digest,
        expected_reviewable_count=2,
        expected_hold_verify_count=1,
        expected_history_count=1,
    )

    assert [row["vacancy_id"] for row in rows] == ["101", "102"]


def test_rejects_mutated_phase16_digest(tmp_path: Path) -> None:
    path = tmp_path / "phase16.jsonl"
    _write_jsonl(path, [_row("101", "VERIFIED_LIVE_PENDING_GATES")])

    with pytest.raises(Phase16ObjectiveGateError, match="digest"):
        load_phase16_reviewable_handoff(
            path,
            expected_digest="sha256:" + "0" * 64,
            expected_reviewable_count=1,
            expected_hold_verify_count=0,
            expected_history_count=0,
        )


def test_rejects_reviewable_row_without_untrusted_jd_marker(tmp_path: Path) -> None:
    path = tmp_path / "phase16.jsonl"
    row = _row("101", "VERIFIED_LIVE_PENDING_GATES")
    row["external_content_trust"] = "TRUSTED"
    digest = _write_jsonl(path, [row])

    with pytest.raises(Phase16ObjectiveGateError, match="UNTRUSTED_EXTERNAL_JD"):
        load_phase16_reviewable_handoff(
            path,
            expected_digest=digest,
            expected_reviewable_count=1,
            expected_hold_verify_count=0,
            expected_history_count=0,
        )


def test_rejects_real_handoff_read_in_github_actions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "phase16.jsonl"
    digest = _write_jsonl(path, [_row("101", "VERIFIED_LIVE_PENDING_GATES")])
    monkeypatch.setenv("GITHUB_ACTIONS", "true")

    with pytest.raises(Phase16ObjectiveGateError, match="user-local"):
        load_phase16_reviewable_handoff(
            path,
            expected_digest=digest,
            expected_reviewable_count=1,
            expected_hold_verify_count=0,
            expected_history_count=0,
        )


def test_rejects_objective_application_in_github_actions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    rows = [_row("101", "VERIFIED_LIVE_PENDING_GATES")]
    decisions = [
        ObjectiveGateDecision("101", "RUSSIA", "PASS", "NOT_APPLICABLE", "PASS", "geo", None, "scope")
    ]

    with pytest.raises(Phase16ObjectiveGateError, match="user-local"):
        apply_objective_gate_decisions(rows, decisions)


def test_applies_gate_order_and_preserves_later_pending_fields() -> None:
    rows = [
        _row("101", "VERIFIED_LIVE_PENDING_GATES"),
        _row("102", "VERIFIED_LIVE_PENDING_GATES"),
        _row("103", "VERIFIED_LIVE_PENDING_GATES"),
        _row("104", "VERIFIED_LIVE_PENDING_GATES"),
    ]
    decisions = [
        ObjectiveGateDecision("101", "RUSSIA", "PASS", "NOT_APPLICABLE", "PASS", "geo", None, "scope"),
        ObjectiveGateDecision("102", "FOREIGN", "PASS", "UNKNOWN", "PASS", "geo", "unknown", "scope"),
        ObjectiveGateDecision("103", "FOREIGN", "FAIL", "NO", "PASS", "relocation", "no", "scope"),
        ObjectiveGateDecision("104", "RUSSIA", "PASS", "NOT_APPLICABLE", "FAIL", "geo", None, "sales"),
    ]

    qualified = apply_objective_gate_decisions(rows, decisions)
    by_id = {str(row["vacancy_id"]): row for row in qualified}

    assert by_id["101"]["sourcing_state"] == "OBJECTIVE_GATES_PASS_PENDING_ELIGIBILITY"
    assert by_id["102"]["sourcing_state"] == "HOLD_VERIFY"
    assert by_id["103"]["sourcing_state"] == "SKIP_GEO"
    assert by_id["104"]["sourcing_state"] == "SKIP_SCOPE"
    for row in qualified:
        assert row["eligibility"] == "PENDING"
        assert row["fit"] == "PENDING"
        assert row["duplicate_check"] == "PENDING_PIPELINE_HISTORY"
        assert row["cv_adaptation"] == "PENDING"
        assert row.get("ready") is None


def test_ambiguous_geography_holds_instead_of_forcing_pass_or_fail() -> None:
    rows = [_row("101", "VERIFIED_LIVE_PENDING_GATES")]
    decisions = [
        ObjectiveGateDecision(
            "101",
            "RUSSIA",
            "UNKNOWN",
            "NOT_APPLICABLE",
            "PASS",
            "location wording is ambiguous",
            None,
            "scope",
        )
    ]

    qualified = apply_objective_gate_decisions(rows, decisions)

    assert qualified[0]["geography_eligibility"] == "UNKNOWN"
    assert qualified[0]["sourcing_state"] == "HOLD_VERIFY"


def test_unknown_geo_class_holds_without_guessing_country() -> None:
    rows = [_row("101", "VERIFIED_LIVE_PENDING_GATES")]
    decisions = [
        ObjectiveGateDecision(
            "101",
            "UNKNOWN",
            "UNKNOWN",
            "UNKNOWN",
            "PASS",
            "country cannot be resolved from exact evidence",
            "work from Russia cannot be resolved until country is known",
            "scope",
        )
    ]

    qualified = apply_objective_gate_decisions(rows, decisions)

    assert qualified[0]["geo_class"] == "UNKNOWN"
    assert qualified[0]["sourcing_state"] == "HOLD_VERIFY"


def test_requires_exact_decision_coverage() -> None:
    rows = [_row("101", "VERIFIED_LIVE_PENDING_GATES"), _row("102", "VERIFIED_LIVE_PENDING_GATES")]
    decisions = [
        ObjectiveGateDecision("101", "RUSSIA", "PASS", "NOT_APPLICABLE", "PASS", "geo", None, "scope")
    ]

    with pytest.raises(Phase16ObjectiveGateError, match="coverage"):
        apply_objective_gate_decisions(rows, decisions)


def test_rejects_foreign_not_applicable_work_from_russia() -> None:
    rows = [_row("101", "VERIFIED_LIVE_PENDING_GATES")]
    decisions = [
        ObjectiveGateDecision("101", "FOREIGN", "PASS", "NOT_APPLICABLE", "PASS", "geo", None, "scope")
    ]

    with pytest.raises(Phase16ObjectiveGateError, match="foreign"):
        apply_objective_gate_decisions(rows, decisions)
