from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from jobsync_quality.avito_shadow import (
    _count_current_window,
    _projection_change_counts,
    _shadow_intent,
    _successful_windows,
    build_dynamic_binding,
    build_reconciliation_expectation,
)


def test_shadow_intent_inherits_bounded_execution_plan() -> None:
    basis = {
        "candidate_execution_plan": {
            "method": "GET",
            "allowed_hosts": ["career.avito.com"],
            "max_requests": 20,
            "max_traversal_steps": 20,
            "timeout_seconds": 20,
            "max_retries": 0,
            "max_redirects": 0,
            "max_response_bytes": 2_000_000,
            "allowed_content_types": ["text/html"],
        }
    }
    intent = _shadow_intent(basis)
    assert intent["pilot_id"] == "AVITO-BR-SHADOW-V3"
    assert intent["source_name"] == "Avito"
    assert intent["network"]["method"] == "GET"
    assert intent["network"]["allowed_hosts"] == ["career.avito.com"]
    assert intent["network"]["max_requests"] == 20
    assert intent["network"]["max_redirects"] == 0


def test_projection_change_counts_distinguish_add_missing_and_material_change() -> None:
    anchor = {
        "entries": [
            {"stable_identity": "a", "material_projection_digest": "1"},
            {"stable_identity": "b", "material_projection_digest": "2"},
            {"stable_identity": "c", "material_projection_digest": "3"},
        ]
    }
    current = {
        "entries": [
            {"stable_identity": "a", "material_projection_digest": "1"},
            {"stable_identity": "b", "material_projection_digest": "changed"},
            {"stable_identity": "d", "material_projection_digest": "4"},
        ]
    }
    assert _projection_change_counts(anchor, current) == {
        "added_identity_count": 1,
        "missing_identity_count": 1,
        "material_changed_identity_count": 1,
    }


def test_first_shadow_window_counts() -> None:
    counted, count, separation_seconds = _count_current_window(
        [],
        datetime(2026, 9, 18, 10, 0, tzinfo=UTC),
        30,
    )
    assert counted is True
    assert count == 1
    assert separation_seconds is None


def test_second_shadow_window_requires_full_thirty_minute_start_separation() -> None:
    previous = [
        {
            "window_started_at": "2026-09-18T10:00:00Z",
        }
    ]
    counted, count, separation_seconds = _count_current_window(
        previous,
        datetime(2026, 9, 18, 10, 29, 59, tzinfo=UTC),
        30,
    )
    assert counted is False
    assert count == 1
    assert separation_seconds == 1_799

    counted, count, separation_seconds = _count_current_window(
        previous,
        datetime(2026, 9, 18, 10, 30, tzinfo=UTC),
        30,
    )
    assert counted is True
    assert count == 2
    assert separation_seconds == 1_800


def test_successful_windows_ignore_uncounted_and_other_basis(tmp_path: Path) -> None:
    values = [
        {
            "state": "SHADOW_WINDOW_PASS",
            "counted": True,
            "candidate_validation_basis_digest": "basis-a",
            "window_started_at": "2026-09-18T10:00:00Z",
        },
        {
            "state": "SHADOW_WINDOW_PASS_UNCOUNTED_SEPARATION",
            "counted": False,
            "candidate_validation_basis_digest": "basis-a",
            "window_started_at": "2026-09-18T10:10:00Z",
        },
        {
            "state": "SHADOW_WINDOW_PASS",
            "counted": True,
            "candidate_validation_basis_digest": "basis-b",
            "window_started_at": "2026-09-18T11:00:00Z",
        },
    ]
    for index, value in enumerate(values):
        (tmp_path / f"window-{index}.json").write_text(
            json.dumps(value),
            encoding="utf-8",
        )
    windows = _successful_windows(tmp_path, "basis-a")
    assert len(windows) == 1
    assert windows[0]["window_started_at"] == "2026-09-18T10:00:00Z"


def test_dynamic_reconciliation_expectation_uses_current_packet_cardinality(
    tmp_path: Path,
) -> None:
    packet_path = tmp_path / "candidate_packet.json"
    terminal_path = tmp_path / "terminal_receipt.json"
    packet_path.write_text("{}", encoding="utf-8")
    terminal_path.write_text("{}", encoding="utf-8")
    packet = {
        "run_id": "AVITO-SHADOW-TEST",
        "root_total": 137,
        "category_count": 19,
        "vacancy_count": 137,
    }
    expectation = build_reconciliation_expectation(
        packet,
        packet_path,
        terminal_path,
    )
    assert expectation["expected_root_total"] == 137
    assert expectation["expected_category_count"] == 19
    assert expectation["expected_vacancy_count"] == 137
    assert expectation["network"]["max_requests"] == 20


def test_dynamic_binding_uses_exact_reconciliation_result(tmp_path: Path) -> None:
    packet_path = tmp_path / "candidate_packet.json"
    packet_path.write_text("{}", encoding="utf-8")
    packet = {
        "run_id": "AVITO-SHADOW-TEST",
        "root_total": 136,
        "category_count": 19,
        "vacancy_count": 136,
    }
    reconciliation = {
        "reconciliation_id": "AVITO-RECON-TEST",
        "reconciliation_receipt_sha256": "a" * 64,
    }
    binding = build_dynamic_binding(packet, packet_path, reconciliation)
    assert binding["pilot_run_id"] == "AVITO-SHADOW-TEST"
    assert binding["expected_root_total"] == 136
    assert binding["expected_exact_url_count"] == 136
    assert binding["expected_exact_id_count"] == 136
    assert binding["expected_missing_count"] == 0
    assert binding["expected_extra_count"] == 0
