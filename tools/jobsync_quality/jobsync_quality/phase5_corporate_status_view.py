from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from jobsync_quality import corporate_source_health_read_model as health_read_model

_SOURCE_ORDER = ("corp-avito", "corp-sber", "corp-yandex")
_SOURCE_LABELS = {
    "corp-avito": "Avito",
    "corp-sber": "Сбер",
    "corp-yandex": "Яндекс",
}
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
_TRANSPORT_STATE = "PASS_PHASE5_CORPORATE_STATUS_TRANSPORT"


class Phase5CorporateStatusViewError(RuntimeError):
    """Raised when the accepted Phase-4 projection cannot be surfaced safely."""


def _require_dict(value: Any, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise Phase5CorporateStatusViewError(f"{field} must be an object")
    return value


def _source_map(projection: dict[str, Any]) -> dict[str, dict[str, Any]]:
    sources = projection.get("sources")
    if not isinstance(sources, list):
        raise Phase5CorporateStatusViewError("sources must be a list")
    result: dict[str, dict[str, Any]] = {}
    for item in sources:
        source = _require_dict(item, "sources[]")
        source_id = source.get("source_id")
        if not isinstance(source_id, str) or not source_id:
            raise Phase5CorporateStatusViewError("source_id is invalid")
        if source_id in result:
            raise Phase5CorporateStatusViewError(f"duplicate source_id: {source_id}")
        result[source_id] = source
    if set(result) != set(_SOURCE_ORDER):
        raise Phase5CorporateStatusViewError("accepted source set drifted")
    return result


def validate_projection(projection: dict[str, Any]) -> None:
    if projection.get("state") != "PASS_PHASE4_CORPORATE_SOURCE_HEALTH_READ_MODEL":
        raise Phase5CorporateStatusViewError("Phase-4 projection state is not accepted")
    if projection.get("read_only") is not True:
        raise Phase5CorporateStatusViewError("Phase-4 projection is not read-only")

    historical = _require_dict(
        projection.get("historical_program_verdict"),
        "historical_program_verdict",
    )
    if historical.get("state") != "PASS_PRODUCTIONIZATION":
        raise Phase5CorporateStatusViewError("historical Milestone P verdict drifted")
    if historical.get("historical_as_of") is not True:
        raise Phase5CorporateStatusViewError("historical Milestone P lost as-of semantics")

    authority = _require_dict(projection.get("authority_boundary"), "authority_boundary")
    for field in _AUTHORITY_FIELDS:
        if authority.get(field) is not False:
            raise Phase5CorporateStatusViewError(f"unexpected Phase-5 authority: {field}")
    for field in _MUTATION_FIELDS:
        if projection.get(field) != 0:
            raise Phase5CorporateStatusViewError(f"unexpected mutation count: {field}")

    sources = _source_map(projection)
    for source_id, source in sources.items():
        if source.get("automated_batch_coverage_authority") is not False:
            raise Phase5CorporateStatusViewError(
                f"{source_id} unexpectedly has automated batch coverage authority"
            )

    yandex = sources["corp-yandex"]
    if yandex.get("current_effective_trust_status") != "PILOT_ONLY":
        raise Phase5CorporateStatusViewError("Yandex must remain pilot-only in Phase 5")
    if yandex.get("production_authority_historical") is not False:
        raise Phase5CorporateStatusViewError("Yandex production authority drifted")


def _source_status_line(source: dict[str, Any]) -> str:
    source_id = source["source_id"]
    label = _SOURCE_LABELS[source_id]
    status = source.get("current_effective_trust_status")
    if status == "TRUSTED_FOR_COVERAGE":
        expiry = source.get("revalidation_expires_at_or_NONE")
        if not isinstance(expiry, str) or not expiry:
            raise Phase5CorporateStatusViewError(f"{source_id} trusted state has no expiry")
        return f"[OK] {label} — работает; свежесть до {expiry}."
    if status == "STALE_REVALIDATION":
        return f"[STALE] {label} — требует перепроверки; использовать ручной sweep."
    if status == "PILOT_ONLY":
        return f"[PILOT] {label} — пилот; полнота не доказана; использовать ручной sweep."
    raise Phase5CorporateStatusViewError(f"unsupported current source status: {status}")


def _evidence_digest(source: dict[str, Any]) -> str | None:
    digest = source.get("latest_revalidation_digest_or_NONE")
    if digest is None:
        digest = source.get("accepted_pilot_evidence_digest")
    if digest is None:
        return None
    if not isinstance(digest, str) or len(digest) != 64:
        raise Phase5CorporateStatusViewError(
            f"{source.get('source_id')} evidence digest is invalid"
        )
    return digest


def build_status_lines(
    projection: dict[str, Any],
    *,
    details: bool = False,
) -> list[str]:
    validate_projection(projection)
    sources = _source_map(projection)
    current = _require_dict(
        projection.get("current_operational_health"),
        "current_operational_health",
    )
    trusted_count = current.get("representative_current_trusted_count")
    representative_count = current.get("representative_source_count")
    if not isinstance(trusted_count, int) or not isinstance(representative_count, int):
        raise Phase5CorporateStatusViewError("representative health counters are invalid")
    if not 0 <= trusted_count <= representative_count:
        raise Phase5CorporateStatusViewError("representative health counters are inconsistent")

    lines = [
        "JobSync — корпоративные источники",
        "Программа: productionization принят как исторический факт (Milestone P).",
        (
            "Сейчас: "
            f"{trusted_count}/{representative_count} production-источников "
            "с актуальным доверием."
        ),
        "",
    ]
    for source_id in _SOURCE_ORDER:
        lines.append(_source_status_line(sources[source_id]))

    lines.extend(
        [
            "",
            "Покрытие batch: эта команда ничего не засчитывает автоматически.",
            (
                "Записи: SOURCE_SWEEP_LOG / Pipeline / ApplicationLog / "
                "employer-site / auto-apply отключены."
            ),
        ]
    )

    if details:
        lines.extend(["", "Детали:"])
        for source_id in _SOURCE_ORDER:
            source = sources[source_id]
            reason = source.get("current_health_reason")
            digest = _evidence_digest(source)
            lines.append(
                "- "
                f"{source_id}: generation={source.get('target_authority_generation')}; "
                f"reason={reason}; evidence_digest={digest or 'NONE'}"
            )
        lines.append(f"- projection_digest={projection.get('projection_digest')}")
    return lines


def render_status(projection: dict[str, Any], *, details: bool = False) -> str:
    return "\n".join(build_status_lines(projection, details=details))


def render_transport_json(projection: dict[str, Any], *, details: bool = False) -> str:
    payload = {
        "state": _TRANSPORT_STATE,
        "lines": build_status_lines(projection, details=details),
    }
    return json.dumps(payload, ensure_ascii=True, separators=(",", ":"))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", required=True, type=Path)
    parser.add_argument("--avito-br-runtime-root", required=True, type=Path)
    parser.add_argument("--sber-br-runtime-root", required=True, type=Path)
    parser.add_argument("--details", action="store_true")
    parser.add_argument("--transport-json", action="store_true")
    args = parser.parse_args()
    try:
        projection = health_read_model.build_read_model(
            args.repo_root.resolve(),
            args.avito_br_runtime_root.resolve(),
            args.sber_br_runtime_root.resolve(),
        )
        if args.transport_json:
            print(render_transport_json(projection, details=args.details))
        else:
            print(render_status(projection, details=args.details))
    except (RuntimeError, OSError, KeyError, TypeError, ValueError) as exc:
        print(
            json.dumps(
                {"state": "FAILED_SAFE", "error": str(exc)},
                ensure_ascii=True,
                separators=(",", ":"),
            )
        )
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
