from __future__ import annotations

from pathlib import Path

from jobsync_quality.sber_generation_bundle import (
    baseline_paths,
    delivery_paths,
    production_paths,
    production_semantic_key,
)


def _target_event() -> dict:
    return {"target_accept_event_id": "target-accept-g1-test"}


def test_production_semantic_key_is_generation_scoped() -> None:
    assert production_semantic_key(_target_event()) == (
        "corp-sber|sber-public-career-catalog|1|target-accept-g1-test|sweep-1"
    )


def test_production_paths_are_deterministic_and_generation_scoped(
    tmp_path: Path,
) -> None:
    composite_id = "composite-sweep-g1-test"
    first = production_paths(tmp_path, composite_id)
    second = production_paths(tmp_path, composite_id)
    assert first == second
    assert str(first["composite_start"]).endswith(
        "accepted_generations\\corp-sber\\sber-public-career-catalog\\1"
        "\\composite_sweeps\\starts\\composite-sweep-g1-test.json"
    ) or first["composite_start"].as_posix().endswith(
        "accepted_generations/corp-sber/sber-public-career-catalog/1/"
        "composite_sweeps/starts/composite-sweep-g1-test.json"
    )


def test_baseline_update_identity_is_deterministic(tmp_path: Path) -> None:
    first = baseline_paths(tmp_path, "composite-sweep-g1-test")
    second = baseline_paths(tmp_path, "composite-sweep-g1-test")
    assert first == second
    baseline_path, event_path, update_id = first
    assert update_id.startswith("baseline-update-g1-")
    assert baseline_path.name == f"{update_id}.baseline.json"
    assert event_path.name == f"{update_id}.json"


def test_delivery_identity_is_deterministic(tmp_path: Path) -> None:
    first_paths, first_id = delivery_paths(tmp_path, "composite-sweep-g1-test")
    second_paths, second_id = delivery_paths(tmp_path, "composite-sweep-g1-test")
    assert first_id == second_id
    assert first_paths == second_paths
    assert first_id.startswith("delivery-g1-")
    assert first_paths["packet"].name == f"{first_id}.packet.json"
    assert first_paths["manifest"].name == f"{first_id}.manifest.json"
    assert first_paths["event"].name == f"{first_id}.json"
