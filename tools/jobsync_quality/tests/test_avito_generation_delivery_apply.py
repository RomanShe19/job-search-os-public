from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

from jobsync_quality.avito_generation_delivery_apply import (
    _DELIVERY_ID,
    _DELIVERY_SEMANTIC_KEY,
    build_delivery_artifacts,
    build_delivery_event,
    validate_anchor,
    validate_delivery_event,
)

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
_REPO_ROOT = Path(__file__).resolve().parents[3]


def _load(name: str) -> dict:
    value = json.loads((_FIXTURES / name).read_text(encoding="utf-8"))
    assert isinstance(value, dict)
    return value


def _record(vacancy_id: str, slug: str, title: str) -> dict:
    url = f"https://career.avito.com/vacancies/{slug}/{vacancy_id}/"
    record_id = f"corp-avito:url:{hashlib.sha256(url.encode()).hexdigest()}"
    projection = {
        "record_id": record_id,
        "source_id": "corp-avito",
        "vacancy_id": vacancy_id,
        "exact_url": url,
        "visible_title": title,
        "source_category": slug,
        "identity_state": "STABLE",
        "qualification_state": "UNASSESSED",
    }
    return {
        **projection,
        "material_projection_digest": "a" * 64,
        "change_state": "UNCHANGED",
    }


def test_current_delivery_anchor_repo_bindings_are_live() -> None:
    validate_anchor(
        _REPO_ROOT,
        _load("avito_v3_generation1_delivery_apply_anchor_v1.json"),
    )


def test_delivery_artifacts_include_every_observation_without_exclusion() -> None:
    observation = {
        "records": [
            _record("101", "engineering", "Backend Engineer"),
            _record("202", "product", "Product Manager"),
        ]
    }
    contract = _load("avito_production_handoff_contract_v1.json")

    packet, manifest = build_delivery_artifacts(observation, contract)

    assert packet["observation_count"] == 2
    assert packet["explicitly_excluded_observation_count"] == 0
    assert manifest["observation_count"] == 2
    assert manifest["explicitly_excluded_observation_count"] == 0
    assert {item["record_id"] for item in packet["records"]} == {
        item["record_id"] for item in observation["records"]
    }
    assert {item["record_id"] for item in manifest["mappings"]} == {
        item["record_id"] for item in observation["records"]
    }


def test_delivery_event_is_deterministic_and_does_not_mutate_consumer() -> None:
    packet = {"payload_digest": "a" * 64}
    manifest = {"payload_digest": "b" * 64}
    event = build_delivery_event(
        packet,
        manifest,
        datetime(2026, 9, 18, 20, 30, tzinfo=UTC),
    )

    assert event["delivery_id"] == _DELIVERY_ID
    assert event["semantic_key"] == _DELIVERY_SEMANTIC_KEY
    assert event["delivery_sequence"] == 1
    assert event["status"] == "APPLIED"
    assert event["effective_trust_status_at_delivery"] == "TRUSTED_FOR_COVERAGE"
    assert event["production_delivery_mutation_count"] == 1
    assert event["consumer_mutation_count"] == 0
    assert event["source_sweep_log_mutation_count"] == 0
    assert event["external_write_count"] == 0
    validate_delivery_event(event, packet, manifest)


def test_delivery_identity_is_expected_generation1_semantic_key() -> None:
    assert _DELIVERY_SEMANTIC_KEY == (
        "corp-avito|avito-public-career-catalog|1|"
        "composite-sweep-g1-468543a3e4c53e94"
    )
    assert _DELIVERY_ID == "delivery-g1-b52365b66fed3ffd"
