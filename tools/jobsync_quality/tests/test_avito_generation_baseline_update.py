from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from jobsync_quality.avito_generation_baseline_update import (
    _EVENT_ID,
    _SEMANTIC_KEY,
    build_candidate_baseline,
    build_update_event,
    validate_anchor,
    validate_candidate_baseline,
    validate_update_event,
)
from jobsync_quality.br_candidate import jcs_sha256

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
_REPO_ROOT = Path(__file__).resolve().parents[3]


def _load(name: str) -> dict:
    value = json.loads((_FIXTURES / name).read_text(encoding="utf-8"))
    assert isinstance(value, dict)
    return value


def test_current_baseline_update_anchor_repo_bindings_are_live() -> None:
    validate_anchor(
        _REPO_ROOT,
        _load("avito_v3_generation1_baseline_update_anchor_v1.json"),
    )


def _parent_baseline() -> dict:
    baseline = {
        "schema_version": 1,
        "baseline_type": "CANDIDATE_BOOTSTRAP",
        "identity_basis": "PROVEN_CANONICAL_EXACT_URL",
        "candidate_validation_id": "cv-avito-public-career-catalog-20260918-v3",
        "source_id": "corp-avito",
        "coverage_target_lineage_id": "avito-public-career-catalog",
        "stable_identity_count": 3,
        "provisional_identity_count": 0,
        "unresolved_identity_count": 0,
        "entries": [
            {
                "stable_identity": "corp-avito:url:a",
                "exact_url": "https://career.avito.com/vacancies/a/1/",
                "observed_vacancy_id": "1",
                "material_projection_digest": "a" * 64,
                "change_state": "CHANGE_UNKNOWN",
            },
            {
                "stable_identity": "corp-avito:url:b",
                "exact_url": "https://career.avito.com/vacancies/b/2/",
                "observed_vacancy_id": "2",
                "material_projection_digest": "b" * 64,
                "change_state": "CHANGE_UNKNOWN",
            },
            {
                "stable_identity": "corp-avito:url:c",
                "exact_url": "https://career.avito.com/vacancies/c/3/",
                "observed_vacancy_id": "3",
                "material_projection_digest": "c" * 64,
                "change_state": "CHANGE_UNKNOWN",
            },
        ],
        "coverage_authority": False,
    }
    return baseline


def _packet() -> dict:
    return {
        "records": [
            {
                "record_id": "corp-avito:url:a",
                "exact_url": "https://career.avito.com/vacancies/a/1/",
                "vacancy_id": "1",
                "material_projection_digest": "a" * 64,
                "change_state": "UNCHANGED",
            },
            {
                "record_id": "corp-avito:url:b",
                "exact_url": "https://career.avito.com/vacancies/b/2/",
                "vacancy_id": "2",
                "material_projection_digest": "d" * 64,
                "change_state": "CHANGED",
            },
        ],
        "composite_stable": 2,
        "not_observed": 1,
    }


def _terminal() -> dict:
    return {"ended_at": "2026-09-18T20:10:00Z"}


def test_candidate_baseline_carries_not_observed_without_silent_drop() -> None:
    parent = _parent_baseline()
    packet = _packet()

    candidate = build_candidate_baseline(packet, parent, _terminal())

    assert candidate["stable_identity_count"] == 3
    assert candidate["observed_stable_identity_count"] == 2
    assert candidate["not_observed_carry_forward_count"] == 1
    carried = [
        entry
        for entry in candidate["entries"]
        if entry["stable_identity"] == "corp-avito:url:c"
    ]
    assert len(carried) == 1
    assert carried[0]["change_state"] == "NOT_OBSERVED"
    assert carried[0]["material_projection_digest"] == "c" * 64
    assert candidate["baseline_authority"] is False


def test_update_event_is_single_composite_semantic_identity_and_no_downstream_write() -> None:
    parent = _parent_baseline()
    packet = _packet()
    candidate = build_candidate_baseline(packet, parent, _terminal())
    event = build_update_event(candidate, datetime(2026, 9, 18, 20, 15, tzinfo=UTC))

    assert event["baseline_update_id"] == _EVENT_ID
    assert event["semantic_key"] == _SEMANTIC_KEY
    assert event["baseline_update_sequence"] == 1
    assert event["status"] == "APPLIED"
    assert event["candidate_baseline_digest"] == candidate["payload_digest"]
    assert event["production_delivery_mutation_count"] == 0
    assert event["consumer_mutation_count"] == 0
    assert event["source_sweep_log_mutation_count"] == 0
    assert event["external_write_count"] == 0


def test_candidate_and_event_validators_accept_constructed_contract() -> None:
    parent = _parent_baseline()
    packet = _packet()
    candidate = build_candidate_baseline(packet, parent, _terminal())

    candidate["parent_baseline_digest"] = (
        "c4fa29808f5815273b833ed6e04f194ad2d8c5243743a4dbdce1df8a2501477d"
    )
    candidate["stable_identity_count"] = 3
    candidate["observed_stable_identity_count"] = 2
    candidate["not_observed_carry_forward_count"] = 1
    candidate["payload_digest"] = jcs_sha256(
        {key: value for key, value in candidate.items() if key != "payload_digest"}
    )

    validate_candidate_baseline(candidate, packet, parent)
    event = build_update_event(candidate, datetime(2026, 9, 18, 20, 15, tzinfo=UTC))
    validate_update_event(event, candidate)
