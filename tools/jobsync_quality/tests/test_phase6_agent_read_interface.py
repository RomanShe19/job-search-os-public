from __future__ import annotations

import ast
import inspect
from collections.abc import Callable

import pytest

from jobsync_quality import phase6_agent_read_interface as agent_interface
from jobsync_quality.br_candidate import jcs_sha256

Projection = dict[str, object]
Mutator = Callable[[Projection], None]


def _projection() -> Projection:
    return {
        "schema_version": 1,
        "read_model_version": 1,
        "state": "PASS_PHASE4_CORPORATE_SOURCE_HEALTH_READ_MODEL",
        "evaluated_at": "2026-09-19T20:10:00Z",
        "read_only": True,
        "historical_program_verdict": {
            "state": "PASS_PRODUCTIONIZATION",
            "milestone": "P",
            "historical_as_of": True,
            "payload_digest": "f" * 64,
        },
        "current_operational_health": {
            "state": "CURRENT_REPRESENTATIVE_TRUSTED_2_OF_2",
            "representative_current_trusted_count": 2,
            "representative_source_count": 2,
            "historical_milestone_p_rewritten": False,
        },
        "sources": [
            {
                "source_id": "corp-avito",
                "coverage_target_lineage_id": "avito-public-career-catalog",
                "target_authority_generation": 1,
                "production_authority_historical": True,
                "historical_production_evidence_digest": "1" * 64,
                "current_effective_trust_status": "TRUSTED_FOR_COVERAGE",
                "current_health_reason": "FRESH_PASS",
                "latest_revalidation_digest_or_NONE": "a" * 64,
                "revalidation_expires_at_or_NONE": "2026-09-20T19:00:45Z",
                "manual_fallback_available": True,
                "automated_batch_coverage_authority": False,
            },
            {
                "source_id": "corp-sber",
                "coverage_target_lineage_id": "sber-public-career-catalog",
                "target_authority_generation": 1,
                "production_authority_historical": True,
                "historical_production_evidence_digest": "2" * 64,
                "current_effective_trust_status": "TRUSTED_FOR_COVERAGE",
                "current_health_reason": "FRESH_PASS",
                "latest_revalidation_digest_or_NONE": "b" * 64,
                "revalidation_expires_at_or_NONE": "2026-09-20T07:00:46Z",
                "manual_fallback_available": True,
                "automated_batch_coverage_authority": False,
            },
            {
                "source_id": "corp-yandex",
                "coverage_target_lineage_id": "yandex-project-tech-manager-filter",
                "target_authority_generation": 0,
                "production_authority_historical": False,
                "current_effective_trust_status": "PILOT_ONLY",
                "current_health_reason": "UNPROVEN_SINGLE_PAGE_TERMINAL",
                "latest_revalidation_digest_or_NONE": None,
                "accepted_pilot_evidence_digest": "c" * 64,
                "revalidation_expires_at_or_NONE": None,
                "manual_fallback_available": True,
                "automated_batch_coverage_authority": False,
            },
        ],
        "authority_boundary": {
            "source_sweep_log_authority": False,
            "pipeline_authority": False,
            "application_log_authority": False,
            "eligibility_fit_ready_authority": False,
            "employer_site_write_authority": False,
            "auto_apply_authority": False,
        },
        "source_sweep_log_mutation_count": 0,
        "pipeline_mutation_count": 0,
        "application_log_mutation_count": 0,
        "employer_site_write_count": 0,
        "external_write_count": 0,
        "projection_digest": "d" * 64,
    }


def _source(payload: Projection, source_id: str) -> dict[str, object]:
    sources = payload["sources"]
    assert isinstance(sources, list)
    for source in sources:
        assert isinstance(source, dict)
        if source.get("source_id") == source_id:
            return source
    raise AssertionError(f"missing source: {source_id}")


def _mapping(payload: Projection, field: str) -> dict[str, object]:
    value = payload[field]
    assert isinstance(value, dict)
    return value


def _set_source(source_id: str, field: str, value: object) -> Mutator:
    def mutate(projection: Projection) -> None:
        _source(projection, source_id)[field] = value

    return mutate


def _del_source(source_id: str, field: str) -> Mutator:
    def mutate(projection: Projection) -> None:
        del _source(projection, source_id)[field]

    return mutate


def _set_mapping(mapping_field: str, field: str, value: object) -> Mutator:
    def mutate(projection: Projection) -> None:
        _mapping(projection, mapping_field)[field] = value

    return mutate


def _set_top(field: str, value: object) -> Mutator:
    def mutate(projection: Projection) -> None:
        projection[field] = value

    return mutate


def _make_current_count_consistent_but_wrong(projection: Projection) -> None:
    current = _mapping(projection, "current_operational_health")
    current["representative_current_trusted_count"] = 1
    current["state"] = "CURRENT_REPRESENTATIVE_TRUSTED_1_OF_2"


def test_builds_narrow_read_only_agent_contract() -> None:
    payload = agent_interface.build_agent_status(_projection())

    assert payload["schema_version"] == 1
    assert payload["interface_id"] == "jobsync-agent-read-v1"
    assert payload["state"] == "PASS_PHASE6_READ_ONLY_AGENT_STATUS"
    assert payload["read_only"] is True
    assert payload["projection_digest"] == "d" * 64
    assert payload["historical_program"] == {
        "state": "PASS_PRODUCTIONIZATION",
        "milestone": "P",
        "historical_as_of": True,
        "payload_digest": "f" * 64,
    }
    assert payload["current_health"] == {
        "state": "CURRENT_REPRESENTATIVE_TRUSTED_2_OF_2",
        "representative_current_trusted_count": 2,
        "representative_source_count": 2,
    }
    assert [source["source_id"] for source in payload["sources"]] == [
        "corp-avito",
        "corp-sber",
        "corp-yandex",
    ]
    assert all(value is False for value in payload["authority_boundary"].values())
    assert all(
        isinstance(value, int) and not isinstance(value, bool) and value == 0
        for value in payload["mutation_counts"].values()
    )


def test_payload_digest_is_deterministic_and_binds_exact_contract() -> None:
    first = agent_interface.build_agent_status(_projection())
    second = agent_interface.build_agent_status(_projection())
    digest = first.pop("payload_digest")

    assert first == {key: value for key, value in second.items() if key != "payload_digest"}
    assert digest == second["payload_digest"]
    assert digest == jcs_sha256(first)


def test_stale_state_is_read_through_not_recomputed() -> None:
    projection = _projection()
    avito = _source(projection, "corp-avito")
    avito["current_effective_trust_status"] = "STALE_REVALIDATION"
    avito["current_health_reason"] = "REVALIDATION_EXPIRED"
    current = _mapping(projection, "current_operational_health")
    current["state"] = "CURRENT_REPRESENTATIVE_TRUSTED_1_OF_2"
    current["representative_current_trusted_count"] = 1

    payload = agent_interface.build_agent_status(projection)

    assert _source(payload, "corp-avito")["current_effective_trust_status"] == (
        "STALE_REVALIDATION"
    )
    assert payload["current_health"]["representative_current_trusted_count"] == 1


def test_explicit_missing_revalidation_evidence_remains_none_when_stale() -> None:
    projection = _projection()
    avito = _source(projection, "corp-avito")
    avito["current_effective_trust_status"] = "STALE_REVALIDATION"
    avito["current_health_reason"] = "NO_REVALIDATION_EVIDENCE"
    avito["latest_revalidation_digest_or_NONE"] = None
    avito["revalidation_expires_at_or_NONE"] = None
    current = _mapping(projection, "current_operational_health")
    current["state"] = "CURRENT_REPRESENTATIVE_TRUSTED_1_OF_2"
    current["representative_current_trusted_count"] = 1

    payload = agent_interface.build_agent_status(projection)

    assert _source(payload, "corp-avito")["evidence_digest_or_NONE"] is None


_ADVERSARIAL_CASES: list[tuple[str, Mutator, str]] = [
    ("schema-bool", _set_top("schema_version", True), "schema_version"),
    ("read-model-float", _set_top("read_model_version", 1.0), "read_model_version"),
    ("evaluated-at-null", _set_top("evaluated_at", None), "evaluated_at"),
    ("projection-digest-null", _set_top("projection_digest", None), "projection_digest"),
    ("projection-digest-nonhex", _set_top("projection_digest", "z" * 64), "projection_digest"),
    (
        "historical-milestone-missing",
        _set_mapping("historical_program_verdict", "milestone", None),
        "historical milestone drifted",
    ),
    (
        "historical-digest-nonhex",
        _set_mapping("historical_program_verdict", "payload_digest", "z" * 64),
        "historical_program_verdict.payload_digest",
    ),
    (
        "historical-rewrite-flag-numeric-zero",
        _set_mapping("current_operational_health", "historical_milestone_p_rewritten", 0),
        "rewrite flag drifted",
    ),
    (
        "trusted-count-bool",
        _set_mapping("current_operational_health", "representative_current_trusted_count", False),
        "representative_current_trusted_count",
    ),
    (
        "representative-count-float",
        _set_mapping("current_operational_health", "representative_source_count", 2.0),
        "representative_source_count",
    ),
    (
        "representative-count-three",
        _set_mapping("current_operational_health", "representative_source_count", 3),
        "representative source count drifted",
    ),
    (
        "current-count-source-mismatch",
        _make_current_count_consistent_but_wrong,
        "current trusted count is inconsistent with sources",
    ),
    (
        "current-state-counter-mismatch",
        _set_mapping(
            "current_operational_health",
            "state",
            "CURRENT_REPRESENTATIVE_TRUSTED_1_OF_2",
        ),
        "current health state is inconsistent with counters",
    ),
    (
        "write-authority-true",
        _set_mapping("authority_boundary", "application_log_authority", True),
        "unexpected authority: application_log_authority",
    ),
    (
        "write-authority-numeric-zero",
        _set_mapping("authority_boundary", "application_log_authority", 0),
        "unexpected authority: application_log_authority",
    ),
    ("mutation-one", _set_top("pipeline_mutation_count", 1), "pipeline_mutation_count"),
    ("mutation-bool-false", _set_top("pipeline_mutation_count", False), "pipeline_mutation_count"),
    ("mutation-float-zero", _set_top("pipeline_mutation_count", 0.0), "pipeline_mutation_count"),
    (
        "lineage-empty",
        _set_source("corp-avito", "coverage_target_lineage_id", ""),
        "coverage_target_lineage_id",
    ),
    (
        "generation-bool",
        _set_source("corp-avito", "target_authority_generation", True),
        "target_authority_generation",
    ),
    (
        "generation-negative",
        _set_source("corp-avito", "target_authority_generation", -1),
        "target_authority_generation",
    ),
    (
        "generation-over-safe-json",
        _set_source("corp-avito", "target_authority_generation", 9_007_199_254_740_992),
        "target_authority_generation",
    ),
    (
        "representative-generation-zero",
        _set_source("corp-avito", "target_authority_generation", 0),
        "target authority generation is inconsistent",
    ),
    (
        "yandex-generation-one",
        _set_source("corp-yandex", "target_authority_generation", 1),
        "Yandex target authority generation must remain zero",
    ),
    (
        "production-authority-numeric",
        _set_source("corp-avito", "production_authority_historical", 1),
        "production_authority_historical must be a boolean",
    ),
    (
        "representative-production-authority-false",
        _set_source("corp-avito", "production_authority_historical", False),
        "historical production authority drifted",
    ),
    (
        "current-status-unknown",
        _set_source("corp-avito", "current_effective_trust_status", "UNKNOWN"),
        "current effective trust status is invalid",
    ),
    (
        "current-reason-null",
        _set_source("corp-avito", "current_health_reason", None),
        "current_health_reason",
    ),
    (
        "manual-fallback-numeric-one",
        _set_source("corp-sber", "manual_fallback_available", 1),
        "manual fallback is unavailable",
    ),
    (
        "coverage-authority-numeric-zero",
        _set_source("corp-sber", "automated_batch_coverage_authority", 0),
        "automated batch coverage authority",
    ),
    (
        "historical-evidence-digest-null",
        _set_source("corp-avito", "historical_production_evidence_digest", None),
        "historical_production_evidence_digest",
    ),
    (
        "current-evidence-digest-nonhex",
        _set_source("corp-avito", "latest_revalidation_digest_or_NONE", "z" * 64),
        "latest_revalidation_digest_or_NONE",
    ),
    (
        "current-evidence-field-missing",
        _del_source("corp-avito", "latest_revalidation_digest_or_NONE"),
        "latest_revalidation_digest_or_NONE is missing",
    ),
    (
        "expiry-field-missing",
        _del_source("corp-avito", "revalidation_expires_at_or_NONE"),
        "revalidation_expires_at_or_NONE is missing",
    ),
    (
        "trusted-without-evidence",
        _set_source("corp-avito", "latest_revalidation_digest_or_NONE", None),
        "trusted status lacks revalidation evidence",
    ),
    (
        "trusted-without-expiry",
        _set_source("corp-avito", "revalidation_expires_at_or_NONE", None),
        "trusted status lacks revalidation expiry",
    ),
    (
        "yandex-elevated",
        _set_source("corp-yandex", "current_effective_trust_status", "TRUSTED_FOR_COVERAGE"),
        "Yandex must remain pilot-only",
    ),
    (
        "yandex-production-revalidation",
        _set_source("corp-yandex", "latest_revalidation_digest_or_NONE", "e" * 64),
        "pilot-only state cannot carry production revalidation state",
    ),
    (
        "yandex-pilot-evidence-null",
        _set_source("corp-yandex", "accepted_pilot_evidence_digest", None),
        "accepted_pilot_evidence_digest",
    ),
]


@pytest.mark.parametrize(
    ("case_name", "mutate", "match"),
    [pytest.param(name, mutate, match, id=name) for name, mutate, match in _ADVERSARIAL_CASES],
)
def test_schema_critical_malformed_projection_fails_closed(
    case_name: str,
    mutate: Mutator,
    match: str,
) -> None:
    projection = _projection()
    mutate(projection)

    with pytest.raises(agent_interface.Phase6AgentReadInterfaceError, match=match):
        agent_interface.build_agent_status(projection)

    assert case_name


def test_non_object_projection_fails_with_contract_error() -> None:
    with pytest.raises(
        agent_interface.Phase6AgentReadInterfaceError,
        match="projection must be an object",
    ):
        agent_interface.build_agent_status([])  # type: ignore[arg-type]


def test_phase6_module_has_no_write_primitives() -> None:
    tree = ast.parse(inspect.getsource(agent_interface))
    forbidden_names = {"open", "materialize_exact", "_write_exact"}
    forbidden_attributes = {
        "mkdir",
        "rename",
        "replace",
        "unlink",
        "write_bytes",
        "write_text",
    }
    observed: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name) and node.func.id in forbidden_names:
            observed.append(node.func.id)
        if isinstance(node.func, ast.Attribute) and node.func.attr in forbidden_attributes:
            observed.append(node.func.attr)

    assert observed == []
