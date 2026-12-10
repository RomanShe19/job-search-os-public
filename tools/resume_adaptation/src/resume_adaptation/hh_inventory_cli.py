from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from .hh_inventory import (
    HHInventoryError,
    HHObservedResumeAvailability,
    HHObservedResumeVersion,
    KnownHHArtifactBinding,
    SubmittedHHResumeVersion,
    build_hh_inventory_snapshot,
    resolve_hh_inventory,
)
from .input_json import load_json_object

_MAX_INPUT_BYTES = 1024 * 1024
_MAX_RECORDS = 500
_TOP_LEVEL_KEYS = frozenset(
    {
        "schema_version",
        "captured_at",
        "account_scope_hash",
        "records",
        "trusted_bindings",
        "submitted_versions",
        "current_master_revision_id",
        "current_master_content_hash",
        "now",
        "max_age_seconds",
    }
)
_RECORD_KEYS = frozenset(
    {
        "hh_resume_id",
        "version_token",
        "availability",
        "is_current",
        "observed_at",
        "content_hash",
    }
)
_BINDING_KEYS = frozenset(
    {
        "account_scope_hash",
        "hh_resume_id",
        "version_token",
        "artifact_identity_key",
        "master_revision_id",
        "master_content_hash",
        "content_hash",
        "captured_at",
    }
)
_SUBMITTED_KEYS = frozenset({"account_scope_hash", "hh_resume_id", "version_token"})


def _only_keys(mapping: dict[str, Any], allowed: frozenset[str], *, label: str) -> None:
    unknown = sorted(set(mapping) - allowed)
    if unknown:
        raise ValueError(f"HH_INVENTORY_UNKNOWN_FIELD:{label}:{','.join(unknown)}")


def _required_text(mapping: dict[str, Any], name: str) -> str:
    value = mapping.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"HH_INVENTORY_REQUIRED_TEXT_INVALID:{name}")
    return value.strip()


def _optional_text(mapping: dict[str, Any], name: str) -> str | None:
    value = mapping.get(name)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"HH_INVENTORY_OPTIONAL_TEXT_INVALID:{name}")
    return value.strip()


def _required_bool(mapping: dict[str, Any], name: str) -> bool:
    value = mapping.get(name)
    if type(value) is not bool:
        raise ValueError(f"HH_INVENTORY_BOOL_INVALID:{name}")
    return value


def _required_int(mapping: dict[str, Any], name: str) -> int:
    value = mapping.get(name)
    if type(value) is not int:
        raise ValueError(f"HH_INVENTORY_INT_INVALID:{name}")
    return value


def _records(value: object) -> tuple[HHObservedResumeVersion, ...]:
    if not isinstance(value, list) or len(value) > _MAX_RECORDS:
        raise ValueError("HH_INVENTORY_RECORDS_INVALID")
    output: list[HHObservedResumeVersion] = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("HH_INVENTORY_RECORD_INVALID")
        _only_keys(item, _RECORD_KEYS, label="record")
        output.append(
            HHObservedResumeVersion(
                hh_resume_id=_required_text(item, "hh_resume_id"),
                version_token=_optional_text(item, "version_token"),
                availability=HHObservedResumeAvailability(
                    _required_text(item, "availability")
                ),
                is_current=_required_bool(item, "is_current"),
                observed_at=_required_text(item, "observed_at"),
                content_hash=_optional_text(item, "content_hash"),
            )
        )
    return tuple(output)


def _bindings(value: object) -> tuple[KnownHHArtifactBinding, ...]:
    if not isinstance(value, list) or len(value) > _MAX_RECORDS:
        raise ValueError("HH_INVENTORY_BINDINGS_INVALID")
    output: list[KnownHHArtifactBinding] = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("HH_INVENTORY_BINDING_INVALID")
        _only_keys(item, _BINDING_KEYS, label="binding")
        output.append(
            KnownHHArtifactBinding(
                account_scope_hash=_required_text(item, "account_scope_hash"),
                hh_resume_id=_required_text(item, "hh_resume_id"),
                version_token=_required_text(item, "version_token"),
                artifact_identity_key=_required_text(item, "artifact_identity_key"),
                master_revision_id=_required_text(item, "master_revision_id"),
                master_content_hash=_required_text(item, "master_content_hash"),
                content_hash=_required_text(item, "content_hash"),
                captured_at=_required_text(item, "captured_at"),
            )
        )
    return tuple(output)


def _submitted(value: object) -> tuple[SubmittedHHResumeVersion, ...]:
    if not isinstance(value, list) or len(value) > _MAX_RECORDS:
        raise ValueError("HH_INVENTORY_SUBMITTED_VERSIONS_INVALID")
    output: list[SubmittedHHResumeVersion] = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("HH_INVENTORY_SUBMITTED_VERSION_INVALID")
        _only_keys(item, _SUBMITTED_KEYS, label="submitted_version")
        output.append(
            SubmittedHHResumeVersion(
                account_scope_hash=_required_text(item, "account_scope_hash"),
                hh_resume_id=_required_text(item, "hh_resume_id"),
                version_token=_required_text(item, "version_token"),
            )
        )
    return tuple(output)


def run(input_path: Path) -> dict[str, object]:
    payload = load_json_object(input_path, max_bytes=_MAX_INPUT_BYTES)
    _only_keys(payload, _TOP_LEVEL_KEYS, label="root")
    if _required_int(payload, "schema_version") != 1:
        raise ValueError("HH_INVENTORY_SCHEMA_VERSION_INVALID")
    max_age_seconds = _required_int(payload, "max_age_seconds")
    if max_age_seconds <= 0:
        raise ValueError("HH_INVENTORY_MAX_AGE_INVALID")

    snapshot = build_hh_inventory_snapshot(
        _records(payload.get("records")),
        account_scope_hash=_required_text(payload, "account_scope_hash"),
        captured_at=_required_text(payload, "captured_at"),
    )
    resolution = resolve_hh_inventory(
        snapshot,
        trusted_bindings=_bindings(payload.get("trusted_bindings")),
        submitted_versions=_submitted(payload.get("submitted_versions")),
        current_master_revision_id=_required_text(payload, "current_master_revision_id"),
        current_master_content_hash=_required_text(payload, "current_master_content_hash"),
        now=_required_text(payload, "now"),
        max_age_seconds=max_age_seconds,
    )
    state_counts = Counter(item.state.value for item in resolution.mapped_inventory)
    issue_counts = Counter(issue.code.value for issue in resolution.issues)
    return {
        "schema_version": 1,
        "write_mode": "READ_ONLY",
        "external_write_count": 0,
        "authorization_state": "SANITIZED_LOCAL_INPUT_ONLY",
        "source_contract_ref": snapshot.source_contract_ref,
        "snapshot_digest": snapshot.snapshot_digest,
        "snapshot_captured_at": snapshot.captured_at,
        "materialization_safe": resolution.materialization_safe,
        "current_record_count": resolution.current_record_count,
        "mapped_current_count": resolution.mapped_current_count,
        "mapped_inventory_count": len(resolution.mapped_inventory),
        "submitted_locked_count": resolution.submitted_locked_count,
        "inventory_state_counts": dict(sorted(state_counts.items())),
        "issue_counts": dict(sorted(issue_counts.items())),
    }


def _render(payload: dict[str, object]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Validate a sanitized local HH-native resume inventory snapshot. "
            "This command performs no HH or Google access and no external writes."
        )
    )
    parser.add_argument("input", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()

    try:
        report = run(args.input)
        rendered = _render(report)
        if args.output:
            args.output.write_text(rendered, encoding="utf-8")
        else:
            sys.stdout.write(rendered)
        return 0
    except (HHInventoryError, ValueError, OSError) as exc:
        sys.stderr.write(
            _render(
                {
                    "schema_version": 1,
                    "state": "STOPPED_SAFE",
                    "write_mode": "READ_ONLY",
                    "external_write_count": 0,
                    "authorization_state": "SANITIZED_LOCAL_INPUT_ONLY",
                    "error": str(exc),
                }
            )
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
