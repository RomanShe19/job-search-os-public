from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from jobsync_quality.avito_generation_sweep_start_apply import (
    AvitoGenerationCompositeStartApplyError,
    build_started_event,
    commit_start,
    validate_apply_anchor,
    validate_started_event,
)

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
_REPO_ROOT = Path(__file__).resolve().parents[3]


def _load(name: str) -> dict:
    value = json.loads((_FIXTURES / name).read_text(encoding="utf-8"))
    assert isinstance(value, dict)
    return value


def _anchor() -> dict:
    return _load("avito_v3_generation1_composite_start_apply_anchor_v1.json")


def _readiness_anchor() -> dict:
    return _load("avito_v3_generation1_sweep_start_readiness_anchor_v1.json")


def _routes() -> list[str]:
    readiness = _readiness_anchor()
    refresh = _load("avito_candidate_refresh_intent.json")
    categories = refresh["categories"]
    return [readiness["root_url"], *sorted(item["url"] for item in categories)]


def _fresh() -> dict:
    anchor = _anchor()
    return {
        "schema_version": 1,
        "readiness_version": 1,
        "state": "PASS_GENERATION_SWEEP_START_READINESS",
        "sweep_start_status": "READY_NOT_STARTED",
        "source_id": "corp-avito",
        "coverage_target_lineage_id": "avito-public-career-catalog",
        "target_authority_generation": 1,
        "effective_trust_status": "TRUSTED_FOR_COVERAGE",
        "target_accept_event_id": "target-accept-g1-a0700a54160d656e",
        "target_accept_event_digest": (
            "b279097ef491b513faa9f20c616f586c0f25144e1e947705492d52067f1395a1"
        ),
        "lineage_mutation_fence_epoch": 0,
        "initial_baseline_ref": anchor["initial_baseline_ref"],
        "initial_baseline_digest": anchor["initial_baseline_digest"],
        "required_route_count": 20,
        "proposed_composite_sweep_id": "composite-sweep-g1-468543a3e4c53e94",
        "proposed_composite_sweep_digest": "a" * 64,
        "fresh_trust_payload_digest": "b" * 64,
        "seed_revalidation_expires_at": "2026-09-19T11:45:08.191549Z",
        "successful_production_sweeps_since_accept": 0,
        "seed_max_successful_sweeps": 1,
        "network_request_count": 0,
        "production_delivery_mutation_count": 0,
        "consumer_mutation_count": 0,
        "source_sweep_log_mutation_count": 0,
        "external_write_count": 0,
        "evaluated_at": "2026-09-18T14:40:18.229419Z",
    }


def _event() -> dict:
    return build_started_event(
        _anchor(),
        _readiness_anchor(),
        _fresh(),
        _routes(),
        datetime(2026, 9, 18, 14, 41, tzinfo=UTC),
    )


def test_current_composite_start_apply_anchor_repo_bindings_are_live() -> None:
    validate_apply_anchor(_REPO_ROOT, _anchor())


def test_started_event_preserves_zero_network_and_downstream_writes() -> None:
    event = _event()
    validate_started_event(_anchor(), _readiness_anchor(), event, _routes())
    assert event["status"] == "STARTED"
    assert event["network_request_count"] == 0
    assert event["production_delivery_mutation_count"] == 0
    assert event["consumer_mutation_count"] == 0
    assert event["source_sweep_log_mutation_count"] == 0
    assert event["external_write_count"] == 0
    assert event["production_mutation_authority"] is False
    assert event["automated_source_sweep_log_authority"] is False


def test_commit_start_is_idempotent_for_same_payload(tmp_path: Path) -> None:
    start_dir = tmp_path / "starts"
    event = _event()
    assert commit_start(start_dir, event) == "APPLIED"
    assert commit_start(start_dir, event) == "REPLAY_NOOP"


def test_commit_start_rejects_same_id_with_conflicting_payload(tmp_path: Path) -> None:
    start_dir = tmp_path / "starts"
    event = _event()
    assert commit_start(start_dir, event) == "APPLIED"
    conflicting = dict(event)
    conflicting["fresh_trust_payload_digest"] = "c" * 64
    with pytest.raises(AvitoGenerationCompositeStartApplyError):
        commit_start(start_dir, conflicting)


def test_started_event_rejects_nonzero_network_count() -> None:
    event = _event()
    event["network_request_count"] = 1
    with pytest.raises(AvitoGenerationCompositeStartApplyError):
        validate_started_event(_anchor(), _readiness_anchor(), event, _routes())
