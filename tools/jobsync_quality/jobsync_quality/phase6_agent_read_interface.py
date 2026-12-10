from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

from jobsync_quality import corporate_source_health_read_model as health_read_model
from jobsync_quality.br_candidate import jcs_sha256

_SOURCE_ORDER = ("corp-avito", "corp-sber", "corp-yandex")
_REPRESENTATIVE_SOURCES = ("corp-avito", "corp-sber")
_PRODUCTION_TRUST_STATUSES = {"TRUSTED_FOR_COVERAGE", "STALE_REVALIDATION"}
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_MAX_SAFE_INTEGER = 9_007_199_254_740_991
_AUTHORITY_FIELDS = (
    "source_sweep_log_authority",
    "pipeline_authority",
    "application_log_authority",
    "eligibility_fit_ready_authority",
    "employer_site_write_authority",
    "auto_apply_authority",
)
_MUTATION_FIELDS = (
    "source_sweep_log_mutation_count",
    "pipeline_mutation_count",
    "application_log_mutation_count",
    "employer_site_write_count",
    "external_write_count",
)


class Phase6AgentReadInterfaceError(RuntimeError):
    """Raised when a structured read cannot be derived safely."""


def _require_dict(value: Any, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise Phase6AgentReadInterfaceError(f"{field} must be an object")
    return value


def _require_non_empty_string(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise Phase6AgentReadInterfaceError(f"{field} must be a non-empty string")
    return value


def _require_sha256(value: Any, field: str) -> str:
    text = _require_non_empty_string(value, field)
    if _SHA256_RE.fullmatch(text) is None:
        raise Phase6AgentReadInterfaceError(f"{field} must be a SHA-256 digest")
    return text


def _is_plain_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _require_non_negative_int(value: Any, field: str) -> int:
    if not _is_plain_int(value) or not 0 <= value <= _MAX_SAFE_INTEGER:
        raise Phase6AgentReadInterfaceError(
            f"{field} must be a non-negative interoperable JSON integer"
        )
    return value


def _require_present(mapping: dict[str, Any], key: str, field: str) -> Any:
    if key not in mapping:
        raise Phase6AgentReadInterfaceError(f"{field} is missing")
    return mapping[key]


def _source_map(projection: dict[str, Any]) -> dict[str, dict[str, Any]]:
    raw_sources = projection.get("sources")
    if not isinstance(raw_sources, list):
        raise Phase6AgentReadInterfaceError("sources must be a list")
    result: dict[str, dict[str, Any]] = {}
    for raw_source in raw_sources:
        source = _require_dict(raw_source, "sources[]")
        source_id = _require_non_empty_string(source.get("source_id"), "source_id")
        if source_id in result:
            raise Phase6AgentReadInterfaceError(f"duplicate source_id: {source_id}")
        result[source_id] = source
    if set(result) != set(_SOURCE_ORDER):
        raise Phase6AgentReadInterfaceError("accepted source set drifted")
    return result


def _validate_source(source_id: str, source: dict[str, Any]) -> None:
    _require_non_empty_string(
        source.get("coverage_target_lineage_id"),
        f"{source_id}.coverage_target_lineage_id",
    )
    generation = _require_non_negative_int(
        source.get("target_authority_generation"),
        f"{source_id}.target_authority_generation",
    )

    production_authority = source.get("production_authority_historical")
    if not isinstance(production_authority, bool):
        raise Phase6AgentReadInterfaceError(
            f"{source_id}.production_authority_historical must be a boolean"
        )
    if source_id in _REPRESENTATIVE_SOURCES:
        if production_authority is not True:
            raise Phase6AgentReadInterfaceError(
                f"{source_id} historical production authority drifted"
            )
        if generation < 1:
            raise Phase6AgentReadInterfaceError(
                f"{source_id} target authority generation is inconsistent"
            )

    current_status = _require_non_empty_string(
        source.get("current_effective_trust_status"),
        f"{source_id}.current_effective_trust_status",
    )
    _require_non_empty_string(
        source.get("current_health_reason"),
        f"{source_id}.current_health_reason",
    )
    if (
        source_id in _REPRESENTATIVE_SOURCES
        and current_status not in _PRODUCTION_TRUST_STATUSES
    ):
        raise Phase6AgentReadInterfaceError(
            f"{source_id} current effective trust status is invalid"
        )

    if source.get("automated_batch_coverage_authority") is not False:
        raise Phase6AgentReadInterfaceError(
            f"{source_id} unexpectedly has automated batch coverage authority"
        )
    if source.get("manual_fallback_available") is not True:
        raise Phase6AgentReadInterfaceError(f"{source_id} manual fallback is unavailable")

    current_evidence_digest = _require_present(
        source,
        "latest_revalidation_digest_or_NONE",
        f"{source_id}.latest_revalidation_digest_or_NONE",
    )
    if current_evidence_digest is not None:
        _require_sha256(
            current_evidence_digest,
            f"{source_id}.latest_revalidation_digest_or_NONE",
        )
    revalidation_expires_at = _require_present(
        source,
        "revalidation_expires_at_or_NONE",
        f"{source_id}.revalidation_expires_at_or_NONE",
    )
    if revalidation_expires_at is not None:
        _require_non_empty_string(
            revalidation_expires_at,
            f"{source_id}.revalidation_expires_at_or_NONE",
        )

    if source_id in _REPRESENTATIVE_SOURCES:
        _require_sha256(
            source.get("historical_production_evidence_digest"),
            f"{source_id}.historical_production_evidence_digest",
        )
        if current_status == "TRUSTED_FOR_COVERAGE":
            if current_evidence_digest is None:
                raise Phase6AgentReadInterfaceError(
                    f"{source_id} trusted status lacks revalidation evidence"
                )
            if revalidation_expires_at is None:
                raise Phase6AgentReadInterfaceError(
                    f"{source_id} trusted status lacks revalidation expiry"
                )
    else:
        if production_authority is not False:
            raise Phase6AgentReadInterfaceError("Yandex production authority drifted")
        if generation != 0:
            raise Phase6AgentReadInterfaceError(
                "Yandex target authority generation must remain zero"
            )
        if current_status != "PILOT_ONLY":
            raise Phase6AgentReadInterfaceError("Yandex must remain pilot-only")
        if current_evidence_digest is not None or revalidation_expires_at is not None:
            raise Phase6AgentReadInterfaceError(
                "Yandex pilot-only state cannot carry production revalidation state"
            )
        _require_sha256(
            source.get("accepted_pilot_evidence_digest"),
            "corp-yandex.accepted_pilot_evidence_digest",
        )


def _validate_projection(projection: dict[str, Any]) -> None:
    if not isinstance(projection, dict):
        raise Phase6AgentReadInterfaceError("projection must be an object")
    if (
        not _is_plain_int(projection.get("schema_version"))
        or projection.get("schema_version") != 1
    ):
        raise Phase6AgentReadInterfaceError("Phase-4 schema_version is invalid")
    if (
        not _is_plain_int(projection.get("read_model_version"))
        or projection.get("read_model_version") != 1
    ):
        raise Phase6AgentReadInterfaceError("Phase-4 read_model_version is invalid")
    if projection.get("state") != "PASS_PHASE4_CORPORATE_SOURCE_HEALTH_READ_MODEL":
        raise Phase6AgentReadInterfaceError("Phase-4 projection state is not accepted")
    if projection.get("read_only") is not True:
        raise Phase6AgentReadInterfaceError("Phase-4 projection is not read-only")
    _require_non_empty_string(projection.get("evaluated_at"), "evaluated_at")
    _require_sha256(projection.get("projection_digest"), "projection_digest")

    historical = _require_dict(
        projection.get("historical_program_verdict"),
        "historical_program_verdict",
    )
    if historical.get("state") != "PASS_PRODUCTIONIZATION":
        raise Phase6AgentReadInterfaceError("historical Milestone P verdict drifted")
    if historical.get("milestone") != "P":
        raise Phase6AgentReadInterfaceError("historical milestone drifted")
    if historical.get("historical_as_of") is not True:
        raise Phase6AgentReadInterfaceError("historical Milestone P lost as-of semantics")
    _require_sha256(
        historical.get("payload_digest"),
        "historical_program_verdict.payload_digest",
    )

    current = _require_dict(
        projection.get("current_operational_health"),
        "current_operational_health",
    )
    current_state = _require_non_empty_string(
        current.get("state"),
        "current_operational_health.state",
    )
    current_trusted_count = _require_non_negative_int(
        current.get("representative_current_trusted_count"),
        "current_operational_health.representative_current_trusted_count",
    )
    representative_source_count = _require_non_negative_int(
        current.get("representative_source_count"),
        "current_operational_health.representative_source_count",
    )
    if representative_source_count != len(_REPRESENTATIVE_SOURCES):
        raise Phase6AgentReadInterfaceError("representative source count drifted")
    if current.get("historical_milestone_p_rewritten") is not False:
        raise Phase6AgentReadInterfaceError("historical Milestone P rewrite flag drifted")

    authority = _require_dict(projection.get("authority_boundary"), "authority_boundary")
    for field in _AUTHORITY_FIELDS:
        if authority.get(field) is not False:
            raise Phase6AgentReadInterfaceError(f"unexpected authority: {field}")
    for field in _MUTATION_FIELDS:
        value = projection.get(field)
        if not _is_plain_int(value) or value != 0:
            raise Phase6AgentReadInterfaceError(f"unexpected mutation count: {field}")

    sources = _source_map(projection)
    for source_id, source in sources.items():
        _validate_source(source_id, source)

    derived_trusted_count = sum(
        sources[source_id]["current_effective_trust_status"] == "TRUSTED_FOR_COVERAGE"
        for source_id in _REPRESENTATIVE_SOURCES
    )
    if current_trusted_count != derived_trusted_count:
        raise Phase6AgentReadInterfaceError("current trusted count is inconsistent with sources")
    expected_current_state = (
        f"CURRENT_REPRESENTATIVE_TRUSTED_{derived_trusted_count}_OF_"
        f"{representative_source_count}"
    )
    if current_state != expected_current_state:
        raise Phase6AgentReadInterfaceError("current health state is inconsistent with counters")


def _evidence_digest(source: dict[str, Any]) -> str | None:
    value = source["latest_revalidation_digest_or_NONE"]
    if value is None and source["source_id"] == "corp-yandex":
        value = source["accepted_pilot_evidence_digest"]
    if value is None:
        return None
    return _require_sha256(value, f"{source['source_id']} evidence digest")


def build_agent_status(projection: dict[str, Any]) -> dict[str, Any]:
    _validate_projection(projection)
    sources = _source_map(projection)
    historical = _require_dict(
        projection["historical_program_verdict"],
        "historical_program_verdict",
    )
    current = _require_dict(
        projection["current_operational_health"],
        "current_operational_health",
    )
    authority = _require_dict(projection["authority_boundary"], "authority_boundary")

    source_rows: list[dict[str, Any]] = []
    for source_id in _SOURCE_ORDER:
        source = sources[source_id]
        source_rows.append(
            {
                "source_id": source_id,
                "coverage_target_lineage_id": source["coverage_target_lineage_id"],
                "target_authority_generation": source["target_authority_generation"],
                "production_authority_historical": source[
                    "production_authority_historical"
                ],
                "current_effective_trust_status": source[
                    "current_effective_trust_status"
                ],
                "current_health_reason": source["current_health_reason"],
                "revalidation_expires_at_or_NONE": source[
                    "revalidation_expires_at_or_NONE"
                ],
                "manual_fallback_available": source["manual_fallback_available"],
                "automated_batch_coverage_authority": source[
                    "automated_batch_coverage_authority"
                ],
                "evidence_digest_or_NONE": _evidence_digest(source),
            }
        )

    payload: dict[str, Any] = {
        "schema_version": 1,
        "interface_id": "jobsync-agent-read-v1",
        "state": "PASS_PHASE6_READ_ONLY_AGENT_STATUS",
        "read_only": True,
        "evaluated_at": projection["evaluated_at"],
        "projection_digest": projection["projection_digest"],
        "historical_program": {
            "state": historical["state"],
            "milestone": historical["milestone"],
            "historical_as_of": historical["historical_as_of"],
            "payload_digest": historical["payload_digest"],
        },
        "current_health": {
            "state": current["state"],
            "representative_current_trusted_count": current[
                "representative_current_trusted_count"
            ],
            "representative_source_count": current["representative_source_count"],
        },
        "sources": source_rows,
        "authority_boundary": {field: authority[field] for field in _AUTHORITY_FIELDS},
        "mutation_counts": {field: projection[field] for field in _MUTATION_FIELDS},
    }
    payload["payload_digest"] = jcs_sha256(payload)
    return payload


def build_from_runtime(
    repo_root: Path,
    avito_br_runtime_root: Path,
    sber_br_runtime_root: Path,
) -> dict[str, Any]:
    projection = health_read_model.build_read_model(
        repo_root.resolve(),
        avito_br_runtime_root.resolve(),
        sber_br_runtime_root.resolve(),
    )
    return build_agent_status(projection)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", required=True, type=Path)
    parser.add_argument("--avito-br-runtime-root", required=True, type=Path)
    parser.add_argument("--sber-br-runtime-root", required=True, type=Path)
    args = parser.parse_args()
    try:
        payload = build_from_runtime(
            args.repo_root,
            args.avito_br_runtime_root,
            args.sber_br_runtime_root,
        )
        print(json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True))
    except (RuntimeError, OSError, KeyError, TypeError, ValueError) as exc:
        print(
            json.dumps(
                {"state": "FAILED_SAFE", "error": str(exc)},
                ensure_ascii=True,
                separators=(",", ":"),
                sort_keys=True,
            )
        )
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
