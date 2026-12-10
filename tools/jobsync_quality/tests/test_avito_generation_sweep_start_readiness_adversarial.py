from __future__ import annotations

import json
from pathlib import Path

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
_EXPECTED_BINDINGS = {
    (
        "research/process/"
        "JOBSYNC_AVITO_V3_GENERATION1_EFFECTIVE_TRUST_ACCEPTANCE_2026-09-18.md"
    ),
    "research/process/JOBSYNC_AVITO_V3_PRODUCTION_HANDOFF_ACCEPTANCE_2026-09-18.md",
    "research/process/JOBSYNC_CEO_COUNCIL_IMPLEMENTATION_PLAN_2026-09-17.md",
    "tools/jobsync_quality/fixtures/avito_v3_generation1_trust_anchor_v1.json",
    "tools/jobsync_quality/fixtures/avito_br_candidate_basis_v3.json",
    "tools/jobsync_quality/fixtures/avito_candidate_refresh_intent.json",
    "tools/jobsync_quality/jobsync_quality/avito_generation_trust.py",
}


def _anchor() -> dict:
    value = json.loads(
        (
            _FIXTURES
            / "avito_v3_generation1_sweep_start_readiness_anchor_v1.json"
        ).read_text(encoding="utf-8")
    )
    assert isinstance(value, dict)
    return value


def test_sweep_start_readiness_binding_set_is_exact() -> None:
    bindings = _anchor()["repo_bindings"]
    refs = {item["ref"] for item in bindings}
    assert refs == _EXPECTED_BINDINGS
    assert len(bindings) == len(_EXPECTED_BINDINGS)


def test_sweep_start_readiness_critical_refs_are_exact() -> None:
    anchor = _anchor()
    assert anchor["initial_baseline_ref"] == (
        "tools/jobsync_quality/.runtime/avito_br/"
        "cv-avito-public-career-catalog-20260918-v3/"
        "handoff_baseline_seed/candidate_baseline.json"
    )
    assert anchor["production_handoff_acceptance_owner_ref"] == (
        "research/process/"
        "JOBSYNC_AVITO_V3_PRODUCTION_HANDOFF_ACCEPTANCE_2026-09-18.md"
    )
    assert anchor["category_route_source_ref"] == (
        "tools/jobsync_quality/fixtures/avito_candidate_refresh_intent.json"
    )
    assert anchor["root_url"] == "https://career.avito.com/vacancies/"
    assert anchor["allowed_hosts"] == ["career.avito.com"]
