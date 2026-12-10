from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

from .profile_fact_pack import FactPackError, load_master_fact_pack, materialize_profile_context

QUALIFICATION_CONFIG_SCHEMA_VERSION = 1
_DEFAULT_JIT_LIMIT = 20
_DEFAULT_PIPELINE_MAX_AGE_HOURS = 24.0
_DEFAULT_SEMANTIC_TIMEOUT_SECONDS = 120.0
_DEFAULT_SEMANTIC_WORKERS = 6
_MAX_CONFIG_BYTES = 64 * 1024
_FORBIDDEN_COMMAND_FRAGMENTS = (
    "--api-key",
    "api_key=",
    "apikey=",
    "authorization=",
    "bearer ",
    "password=",
    "token=",
)


class QualificationConfigError(ValueError):
    """Raised when MVP-B local configuration is missing, malformed, or unsafe."""


@dataclass(frozen=True, slots=True)
class QualificationConfig:
    pipeline_snapshot: Path
    profile_context: Path
    semantic_adapter: tuple[str, ...]
    jit_limit: int = _DEFAULT_JIT_LIMIT
    pipeline_snapshot_max_age_hours: float = _DEFAULT_PIPELINE_MAX_AGE_HOURS
    semantic_timeout_seconds: float = _DEFAULT_SEMANTIC_TIMEOUT_SECONDS
    semantic_workers: int = _DEFAULT_SEMANTIC_WORKERS
    pipeline_refresh_source: Path | None = None
    profile_fact_pack: Path | None = None
    fact_pack_digest: str | None = None
    fact_pack_provenance_digest: str | None = None
    fact_pack_count: int = 0

    @property
    def uses_structured_fact_pack(self) -> bool:
        return self.profile_fact_pack is not None


def default_qualification_config_path(qualification_root: Path) -> Path:
    return qualification_root / "config.json"


def load_qualification_config(
    qualification_root: Path,
    config_path: str | Path | None = None,
) -> QualificationConfig:
    source = Path(config_path) if config_path is not None else default_qualification_config_path(
        qualification_root
    )
    source = source.expanduser()
    if not source.exists() or not source.is_file() or source.is_symlink():
        raise QualificationConfigError(
            "Qualification config is missing. Create a local config.json before semantic qualification."
        )
    source = source.resolve(strict=True)
    raw = source.read_bytes()
    if not raw or len(raw) > _MAX_CONFIG_BYTES:
        raise QualificationConfigError("Qualification config is empty or exceeds safe size limit.")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise QualificationConfigError("Qualification config must be UTF-8 JSON.") from exc
    if not isinstance(payload, Mapping):
        raise QualificationConfigError("Qualification config root must be an object.")
    allowed = {
        "schema_version",
        "pipeline_snapshot",
        "pipeline_refresh_source",
        "profile_context",
        "profile_fact_pack",
        "semantic_adapter",
        "jit_limit",
        "pipeline_snapshot_max_age_hours",
        "semantic_timeout_seconds",
        "semantic_workers",
    }
    if set(payload) - allowed:
        raise QualificationConfigError("Qualification config contains unsupported fields.")
    if payload.get("schema_version") != QUALIFICATION_CONFIG_SCHEMA_VERSION:
        raise QualificationConfigError("Unsupported qualification config schema version.")
    base = source.parent
    pipeline_snapshot = _configured_path(payload.get("pipeline_snapshot"), base, "pipeline_snapshot")
    pipeline_refresh_source = (
        None
        if payload.get("pipeline_refresh_source") is None
        else _configured_path(
            payload.get("pipeline_refresh_source"),
            base,
            "pipeline_refresh_source",
        )
    )
    has_legacy_profile = payload.get("profile_context") is not None
    has_fact_pack = payload.get("profile_fact_pack") is not None
    if has_legacy_profile == has_fact_pack:
        raise QualificationConfigError(
            "Configure exactly one of profile_context or profile_fact_pack."
        )

    profile_fact_pack: Path | None = None
    fact_pack_digest: str | None = None
    fact_pack_provenance_digest: str | None = None
    fact_pack_count = 0
    if has_fact_pack:
        profile_fact_pack = _configured_path(
            payload.get("profile_fact_pack"), base, "profile_fact_pack"
        )
        try:
            pack = load_master_fact_pack(profile_fact_pack)
            profile_context = materialize_profile_context(pack, qualification_root)
        except FactPackError as exc:
            raise QualificationConfigError(str(exc)) from exc
        fact_pack_digest = pack.pack_digest
        fact_pack_provenance_digest = pack.provenance_digest
        fact_pack_count = len(pack.facts)
    else:
        profile_context = _configured_path(payload.get("profile_context"), base, "profile_context")

    semantic_adapter = _adapter_command(payload.get("semantic_adapter"))
    jit_limit = _bounded_int(payload.get("jit_limit", _DEFAULT_JIT_LIMIT), "jit_limit", 1, 20)
    max_age = _bounded_number(
        payload.get("pipeline_snapshot_max_age_hours", _DEFAULT_PIPELINE_MAX_AGE_HOURS),
        "pipeline_snapshot_max_age_hours",
        1,
        168,
    )
    timeout = _bounded_number(
        payload.get("semantic_timeout_seconds", _DEFAULT_SEMANTIC_TIMEOUT_SECONDS),
        "semantic_timeout_seconds",
        1,
        600,
    )
    workers = _bounded_int(
        payload.get("semantic_workers", _DEFAULT_SEMANTIC_WORKERS),
        "semantic_workers",
        1,
        6,
    )
    return QualificationConfig(
        pipeline_snapshot=pipeline_snapshot,
        profile_context=profile_context,
        semantic_adapter=semantic_adapter,
        jit_limit=jit_limit,
        pipeline_snapshot_max_age_hours=max_age,
        semantic_timeout_seconds=timeout,
        semantic_workers=workers,
        pipeline_refresh_source=pipeline_refresh_source,
        profile_fact_pack=profile_fact_pack,
        fact_pack_digest=fact_pack_digest,
        fact_pack_provenance_digest=fact_pack_provenance_digest,
        fact_pack_count=fact_pack_count,
    )


def _configured_path(value: object, base: Path, label: str) -> Path:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise QualificationConfigError(f"{label} must be a non-empty local path string.")
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = base / path
    return path


def _adapter_command(value: object) -> tuple[str, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise QualificationConfigError("semantic_adapter must be a JSON argv array.")
    if not value or len(value) > 16:
        raise QualificationConfigError("semantic_adapter argv must contain 1 to 16 items.")
    parts: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip() or len(item) > 512 or "\x00" in item:
            raise QualificationConfigError("semantic_adapter contains an invalid argv item.")
        lowered = item.casefold()
        if any(fragment in lowered for fragment in _FORBIDDEN_COMMAND_FRAGMENTS):
            raise QualificationConfigError(
                "Provider credentials must not be embedded in semantic_adapter argv."
            )
        parts.append(item.strip())
    return tuple(parts)


def _bounded_int(value: object, label: str, lower: int, upper: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not lower <= value <= upper:
        raise QualificationConfigError(f"{label} must be an integer in [{lower}, {upper}].")
    return value


def _bounded_number(value: object, label: str, lower: float, upper: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise QualificationConfigError(f"{label} must be numeric.")
    number = float(value)
    if not lower <= number <= upper:
        raise QualificationConfigError(f"{label} must be in [{lower}, {upper}].")
    return number
