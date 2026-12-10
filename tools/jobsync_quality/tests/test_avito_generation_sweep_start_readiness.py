from __future__ import annotations

import json
from pathlib import Path

from jobsync_quality.avito_generation_sweep_start_readiness import (
    build_proposed_composite_start,
    validate_readiness_anchor,
    validate_route_plan,
)

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
_REPO_ROOT = Path(__file__).resolve().parents[3]


def _json(name: str) -> dict:
    value = json.loads((_FIXTURES / name).read_text(encoding="utf-8"))
    assert isinstance(value, dict)
    return value


def _anchor() -> dict:
    return _json("avito_v3_generation1_sweep_start_readiness_anchor_v1.json")


def _basis() -> dict:
    return _json("avito_br_candidate_basis_v3.json")


def _refresh() -> dict:
    return _json("avito_candidate_refresh_intent.json")


def _trust() -> dict:
    return {
        "effective_trust_status": "TRUSTED_FOR_COVERAGE",
        "payload_digest": "d40f623b3ecc72a4b957bcb9155dc038c840f4837a8065e65cb485f73fa8a1bf",
    }


def test_current_sweep_start_readiness_anchor_repo_bindings_are_live() -> None:
    validate_readiness_anchor(_REPO_ROOT, _anchor())


def test_route_plan_binds_root_plus_exactly_19_category_routes() -> None:
    routes = validate_route_plan(_basis(), _refresh(), _anchor())
    assert len(routes) == 20
    assert routes[0] == "https://career.avito.com/vacancies/"
    assert len(set(routes[1:])) == 19


def test_production_start_uses_stricter_accepted_execution_limit() -> None:
    anchor = _anchor()
    assert _refresh()["network"]["max_response_bytes"] == 3_000_000
    assert _basis()["candidate_execution_plan"]["max_response_bytes"] == 2_000_000
    routes = validate_route_plan(_basis(), _refresh(), anchor)
    proposed = build_proposed_composite_start(anchor, _trust(), routes)
    assert proposed["network"]["max_response_bytes"] == 2_000_000


def test_proposed_start_is_generation_scoped_and_non_mutating() -> None:
    anchor = _anchor()
    routes = validate_route_plan(_basis(), _refresh(), anchor)
    proposed = build_proposed_composite_start(anchor, _trust(), routes)
    assert proposed["status"] == "PROPOSED_NOT_STARTED"
    assert proposed["authority_mode"] == "ACCEPTED_GENERATION"
    assert proposed["target_authority_generation"] == 1
    assert proposed["composite_sweep_sequence"] == 1
    assert proposed["previous_composite_sweep_id_or_NONE"] is None
    assert proposed["expected_lineage_mutation_fence_epoch"] == 0
    assert proposed["expected_source_global_head_event_id_or_NONE"] is None
    assert proposed["expected_cutover_head_event_id_or_NONE"] is None
    assert proposed["started_at_or_NONE"] is None
    assert proposed["network_request_count"] == 0
    assert proposed["production_delivery_mutation_count"] == 0
    assert proposed["consumer_mutation_count"] == 0
    assert proposed["source_sweep_log_mutation_count"] == 0
    assert proposed["external_write_count"] == 0


def test_proposed_start_identity_is_deterministic() -> None:
    anchor = _anchor()
    routes = validate_route_plan(_basis(), _refresh(), anchor)
    first = build_proposed_composite_start(anchor, _trust(), routes)
    second = build_proposed_composite_start(anchor, _trust(), routes)
    assert first == second
    assert first["composite_sweep_id"] == "composite-sweep-g1-468543a3e4c53e94"
