from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Protocol, Sequence

from .hashing import stable_hash
from .materialization_intent import HHResumeInventoryItem, HHResumeInventoryState

SANITIZED_INVENTORY_CONTRACT_REF = "hh-inventory-sanitized-v1"
_MAX_RECORDS = 500
_FUTURE_TOLERANCE = timedelta(minutes=5)
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")


class HHInventoryError(ValueError):
    """A sanitized HH resume inventory snapshot cannot be trusted safely."""


class HHObservedResumeAvailability(StrEnum):
    ACTIVE = "ACTIVE"
    INACTIVE = "INACTIVE"
    RETIRED = "RETIRED"


class HHInventoryIssueCode(StrEnum):
    SNAPSHOT_STALE = "SNAPSHOT_STALE"
    CURRENT_VERSION_TOKEN_MISSING = "CURRENT_VERSION_TOKEN_MISSING"
    CURRENT_CONTENT_HASH_MISSING = "CURRENT_CONTENT_HASH_MISSING"
    CURRENT_VERSION_UNBOUND = "CURRENT_VERSION_UNBOUND"
    SUBMITTED_VERSION_UNBOUND = "SUBMITTED_VERSION_UNBOUND"
    BINDING_CONTENT_HASH_MISMATCH = "BINDING_CONTENT_HASH_MISMATCH"


@dataclass(frozen=True)
class HHObservedResumeVersion:
    hh_resume_id: str
    version_token: str | None
    availability: HHObservedResumeAvailability
    is_current: bool
    observed_at: str
    content_hash: str | None = None


@dataclass(frozen=True)
class KnownHHArtifactBinding:
    """Trusted local provenance for a previously verified HH-native version.

    This contract is not proof by itself. A future operational caller must source
    bindings from an accepted immutable local provenance owner, never from the
    authenticated HH page or arbitrary caller input.
    """

    account_scope_hash: str
    hh_resume_id: str
    version_token: str
    artifact_identity_key: str
    master_revision_id: str
    master_content_hash: str
    content_hash: str
    captured_at: str


@dataclass(frozen=True)
class SubmittedHHResumeVersion:
    account_scope_hash: str
    hh_resume_id: str
    version_token: str


@dataclass(frozen=True)
class HHResumeInventorySnapshot:
    schema_version: int
    source_contract_ref: str
    account_scope_hash: str
    captured_at: str
    snapshot_digest: str
    records: tuple[HHObservedResumeVersion, ...]


@dataclass(frozen=True)
class HHInventoryIssue:
    code: HHInventoryIssueCode
    hh_resume_id: str | None
    version_token: str | None
    blocking: bool


@dataclass(frozen=True)
class HHInventoryResolution:
    schema_version: int
    snapshot_digest: str
    materialization_safe: bool
    current_record_count: int
    mapped_current_count: int
    submitted_locked_count: int
    mapped_inventory: tuple[HHResumeInventoryItem, ...]
    issues: tuple[HHInventoryIssue, ...]


class HHInventoryReader(Protocol):
    """Future read-only acquisition boundary.

    Implementations must return only this sanitized snapshot and must not retain
    cookies, auth headers, raw authenticated HTML, cURL, OAuth tokens or session
    storage in repository/chat-safe artifacts.
    """

    def read_inventory(self) -> HHResumeInventorySnapshot: ...


def _required_string(value: object, *, field: str) -> str:
    if not isinstance(value, str):
        raise HHInventoryError(f"HH_INVENTORY_TEXT_INVALID:{field}")
    text = value.strip()
    if not text:
        raise HHInventoryError(f"HH_INVENTORY_TEXT_INVALID:{field}")
    return text


def _canonical_exact_time(value: str, *, field: str) -> str:
    text = _required_string(value, field=field)
    if "T" not in text:
        raise HHInventoryError(f"HH_INVENTORY_TIME_INVALID:{field}")
    normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise HHInventoryError(f"HH_INVENTORY_TIME_INVALID:{field}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise HHInventoryError(f"HH_INVENTORY_TIME_OFFSET_REQUIRED:{field}")
    return parsed.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _parse_utc(value: str, *, field: str) -> datetime:
    canonical = _canonical_exact_time(value, field=field)
    return datetime.fromisoformat(canonical.replace("Z", "+00:00"))


def _required_safe_id(value: str, *, field: str) -> str:
    text = _required_string(value, field=field)
    if not _SAFE_ID.fullmatch(text):
        raise HHInventoryError(f"HH_INVENTORY_ID_INVALID:{field}")
    return text


def _required_sha256(value: str, *, field: str) -> str:
    text = _required_string(value, field=field).casefold()
    if not _SHA256.fullmatch(text):
        raise HHInventoryError(f"HH_INVENTORY_SHA256_INVALID:{field}")
    return text


def _required_hash_identity(value: str, *, field: str) -> str:
    text = _required_string(value, field=field).casefold()
    if not (_HEX64.fullmatch(text) or _SHA256.fullmatch(text)):
        raise HHInventoryError(f"HH_INVENTORY_HASH_IDENTITY_INVALID:{field}")
    return text


def _normalize_observed_record(record: HHObservedResumeVersion) -> HHObservedResumeVersion:
    if not isinstance(record, HHObservedResumeVersion):
        raise HHInventoryError("HH_INVENTORY_RECORD_TYPE_INVALID")
    if type(record.is_current) is not bool:
        raise HHInventoryError("HH_INVENTORY_BOOL_INVALID:is_current")
    version_token = None
    if record.version_token is not None:
        version_token = _required_safe_id(record.version_token, field="version_token")
    content_hash = None
    if record.content_hash is not None:
        content_hash = _required_sha256(record.content_hash, field="content_hash")
    try:
        availability = HHObservedResumeAvailability(record.availability)
    except ValueError as exc:
        raise HHInventoryError("HH_INVENTORY_AVAILABILITY_INVALID") from exc
    return HHObservedResumeVersion(
        hh_resume_id=_required_safe_id(record.hh_resume_id, field="hh_resume_id"),
        version_token=version_token,
        availability=availability,
        is_current=record.is_current,
        observed_at=_canonical_exact_time(record.observed_at, field="observed_at"),
        content_hash=content_hash,
    )


def build_hh_inventory_snapshot(
    records: Sequence[HHObservedResumeVersion],
    *,
    account_scope_hash: str,
    captured_at: str,
    source_contract_ref: str = SANITIZED_INVENTORY_CONTRACT_REF,
) -> HHResumeInventorySnapshot:
    if source_contract_ref != SANITIZED_INVENTORY_CONTRACT_REF:
        raise HHInventoryError("HH_INVENTORY_SOURCE_CONTRACT_UNACCEPTED")
    if isinstance(records, (str, bytes)) or len(records) > _MAX_RECORDS:
        raise HHInventoryError("HH_INVENTORY_RECORD_COUNT_INVALID")

    normalized_scope = _required_sha256(account_scope_hash, field="account_scope_hash")
    normalized_captured = _canonical_exact_time(captured_at, field="captured_at")
    captured_dt = _parse_utc(normalized_captured, field="captured_at")
    normalized_records = tuple(_normalize_observed_record(record) for record in records)

    seen_versions: set[tuple[str, str | None]] = set()
    observed_resume_ids: set[str] = set()
    current_by_resume: set[str] = set()
    for record in normalized_records:
        observed_resume_ids.add(record.hh_resume_id)
        key = (record.hh_resume_id, record.version_token)
        if key in seen_versions:
            raise HHInventoryError("HH_INVENTORY_DUPLICATE_VERSION_RECORD")
        seen_versions.add(key)
        if _parse_utc(record.observed_at, field="observed_at") > captured_dt + _FUTURE_TOLERANCE:
            raise HHInventoryError("HH_INVENTORY_OBSERVED_AFTER_CAPTURE")
        if record.is_current:
            if record.hh_resume_id in current_by_resume:
                raise HHInventoryError("HH_INVENTORY_MULTIPLE_CURRENT_VERSIONS")
            current_by_resume.add(record.hh_resume_id)
    if observed_resume_ids != current_by_resume:
        raise HHInventoryError("HH_INVENTORY_CURRENT_VERSION_MISSING")

    ordered = tuple(
        sorted(
            normalized_records,
            key=lambda item: (
                item.hh_resume_id,
                item.version_token or "",
                0 if item.is_current else 1,
            ),
        )
    )
    digest = "sha256:" + stable_hash(
        {
            "schema_version": 1,
            "source_contract_ref": source_contract_ref,
            "account_scope_hash": normalized_scope,
            "captured_at": normalized_captured,
            "records": [
                {
                    "hh_resume_id": record.hh_resume_id,
                    "version_token": record.version_token,
                    "availability": record.availability.value,
                    "is_current": record.is_current,
                    "observed_at": record.observed_at,
                    "content_hash": record.content_hash,
                }
                for record in ordered
            ],
        }
    )
    return HHResumeInventorySnapshot(
        schema_version=1,
        source_contract_ref=source_contract_ref,
        account_scope_hash=normalized_scope,
        captured_at=normalized_captured,
        snapshot_digest=digest,
        records=ordered,
    )


def _normalize_binding(binding: KnownHHArtifactBinding) -> KnownHHArtifactBinding:
    if not isinstance(binding, KnownHHArtifactBinding):
        raise HHInventoryError("HH_INVENTORY_BINDING_TYPE_INVALID")
    return KnownHHArtifactBinding(
        account_scope_hash=_required_sha256(
            binding.account_scope_hash,
            field="binding.account_scope_hash",
        ),
        hh_resume_id=_required_safe_id(binding.hh_resume_id, field="binding.hh_resume_id"),
        version_token=_required_safe_id(binding.version_token, field="binding.version_token"),
        artifact_identity_key=_required_hash_identity(
            binding.artifact_identity_key,
            field="binding.artifact_identity_key",
        ),
        master_revision_id=_required_safe_id(
            binding.master_revision_id,
            field="binding.master_revision_id",
        ),
        master_content_hash=_required_hash_identity(
            binding.master_content_hash,
            field="binding.master_content_hash",
        ),
        content_hash=_required_sha256(binding.content_hash, field="binding.content_hash"),
        captured_at=_canonical_exact_time(binding.captured_at, field="binding.captured_at"),
    )


def _normalize_submitted(
    submitted: SubmittedHHResumeVersion,
) -> SubmittedHHResumeVersion:
    if not isinstance(submitted, SubmittedHHResumeVersion):
        raise HHInventoryError("HH_INVENTORY_SUBMITTED_TYPE_INVALID")
    return SubmittedHHResumeVersion(
        account_scope_hash=_required_sha256(
            submitted.account_scope_hash,
            field="submitted.account_scope_hash",
        ),
        hh_resume_id=_required_safe_id(submitted.hh_resume_id, field="submitted.hh_resume_id"),
        version_token=_required_safe_id(submitted.version_token, field="submitted.version_token"),
    )


def resolve_hh_inventory(
    snapshot: HHResumeInventorySnapshot,
    *,
    trusted_bindings: Sequence[KnownHHArtifactBinding],
    submitted_versions: Sequence[SubmittedHHResumeVersion],
    current_master_revision_id: str,
    current_master_content_hash: str,
    now: str,
    max_age_seconds: int,
) -> HHInventoryResolution:
    if not isinstance(snapshot, HHResumeInventorySnapshot):
        raise HHInventoryError("HH_INVENTORY_SNAPSHOT_TYPE_INVALID")
    if snapshot.schema_version != 1:
        raise HHInventoryError("HH_INVENTORY_SNAPSHOT_SCHEMA_UNSUPPORTED")
    if snapshot.source_contract_ref != SANITIZED_INVENTORY_CONTRACT_REF:
        raise HHInventoryError("HH_INVENTORY_SOURCE_CONTRACT_UNACCEPTED")
    if type(max_age_seconds) is not int or max_age_seconds <= 0:
        raise HHInventoryError("HH_INVENTORY_MAX_AGE_INVALID")
    current_revision = _required_safe_id(
        current_master_revision_id,
        field="current_master_revision_id",
    )
    current_master_hash = _required_hash_identity(
        current_master_content_hash,
        field="current_master_content_hash",
    )

    rebuilt = build_hh_inventory_snapshot(
        snapshot.records,
        account_scope_hash=snapshot.account_scope_hash,
        captured_at=snapshot.captured_at,
        source_contract_ref=snapshot.source_contract_ref,
    )
    if rebuilt.snapshot_digest != snapshot.snapshot_digest:
        raise HHInventoryError("HH_INVENTORY_SNAPSHOT_DIGEST_MISMATCH")

    captured_dt = _parse_utc(snapshot.captured_at, field="captured_at")
    normalized_bindings = tuple(_normalize_binding(binding) for binding in trusted_bindings)
    binding_by_version: dict[tuple[str, str], KnownHHArtifactBinding] = {}
    binding_by_artifact: dict[str, KnownHHArtifactBinding] = {}
    for binding in normalized_bindings:
        if binding.account_scope_hash != snapshot.account_scope_hash:
            raise HHInventoryError("HH_INVENTORY_BINDING_ACCOUNT_SCOPE_MISMATCH")
        if _parse_utc(binding.captured_at, field="binding.captured_at") > (
            captured_dt + _FUTURE_TOLERANCE
        ):
            raise HHInventoryError("HH_INVENTORY_BINDING_AFTER_SNAPSHOT")
        key = (binding.hh_resume_id, binding.version_token)
        if key in binding_by_version:
            raise HHInventoryError("HH_INVENTORY_DUPLICATE_TRUSTED_BINDING")
        existing_artifact = binding_by_artifact.get(binding.artifact_identity_key)
        if existing_artifact is not None and (
            existing_artifact.master_revision_id != binding.master_revision_id
            or existing_artifact.master_content_hash != binding.master_content_hash
            or existing_artifact.content_hash != binding.content_hash
        ):
            raise HHInventoryError("HH_INVENTORY_ARTIFACT_IDENTITY_CONFLICT")
        binding_by_version[key] = binding
        binding_by_artifact.setdefault(binding.artifact_identity_key, binding)

    normalized_submitted = tuple(_normalize_submitted(item) for item in submitted_versions)
    for submitted in normalized_submitted:
        if submitted.account_scope_hash != snapshot.account_scope_hash:
            raise HHInventoryError("HH_INVENTORY_SUBMITTED_ACCOUNT_SCOPE_MISMATCH")
    submitted_keys = {(item.hh_resume_id, item.version_token) for item in normalized_submitted}
    if len(submitted_keys) != len(normalized_submitted):
        raise HHInventoryError("HH_INVENTORY_DUPLICATE_SUBMITTED_VERSION")

    issues: list[HHInventoryIssue] = []
    now_dt = _parse_utc(now, field="now")
    if captured_dt > now_dt + _FUTURE_TOLERANCE:
        raise HHInventoryError("HH_INVENTORY_CAPTURED_IN_FUTURE")
    if now_dt - captured_dt > timedelta(seconds=max_age_seconds):
        issues.append(
            HHInventoryIssue(
                code=HHInventoryIssueCode.SNAPSHOT_STALE,
                hh_resume_id=None,
                version_token=None,
                blocking=True,
            )
        )

    mapped: list[HHResumeInventoryItem] = []
    current_count = 0
    mapped_current_count = 0
    submitted_locked_count = 0
    for record in snapshot.records:
        if record.is_current:
            current_count += 1
        if record.version_token is None:
            if record.is_current:
                issues.append(
                    HHInventoryIssue(
                        code=HHInventoryIssueCode.CURRENT_VERSION_TOKEN_MISSING,
                        hh_resume_id=record.hh_resume_id,
                        version_token=None,
                        blocking=True,
                    )
                )
            continue

        key = (record.hh_resume_id, record.version_token)
        submitted_expected = key in submitted_keys
        if record.content_hash is None:
            if record.is_current:
                issues.append(
                    HHInventoryIssue(
                        code=HHInventoryIssueCode.CURRENT_CONTENT_HASH_MISSING,
                        hh_resume_id=record.hh_resume_id,
                        version_token=record.version_token,
                        blocking=True,
                    )
                )
            if submitted_expected:
                issues.append(
                    HHInventoryIssue(
                        code=HHInventoryIssueCode.SUBMITTED_VERSION_UNBOUND,
                        hh_resume_id=record.hh_resume_id,
                        version_token=record.version_token,
                        blocking=True,
                    )
                )
            continue

        binding = binding_by_version.get(key)
        if binding is None:
            if record.is_current:
                issues.append(
                    HHInventoryIssue(
                        code=HHInventoryIssueCode.CURRENT_VERSION_UNBOUND,
                        hh_resume_id=record.hh_resume_id,
                        version_token=record.version_token,
                        blocking=True,
                    )
                )
            if submitted_expected:
                issues.append(
                    HHInventoryIssue(
                        code=HHInventoryIssueCode.SUBMITTED_VERSION_UNBOUND,
                        hh_resume_id=record.hh_resume_id,
                        version_token=record.version_token,
                        blocking=True,
                    )
                )
            continue
        if binding.content_hash != record.content_hash:
            issues.append(
                HHInventoryIssue(
                    code=HHInventoryIssueCode.BINDING_CONTENT_HASH_MISMATCH,
                    hh_resume_id=record.hh_resume_id,
                    version_token=record.version_token,
                    blocking=True,
                )
            )
            continue

        submitted_locked = submitted_expected
        if submitted_locked:
            submitted_locked_count += 1
        if record.availability is not HHObservedResumeAvailability.ACTIVE:
            state = HHResumeInventoryState.RETIRED
        elif (
            binding.master_revision_id != current_revision
            or binding.master_content_hash != current_master_hash
        ):
            state = HHResumeInventoryState.STALE
        else:
            state = HHResumeInventoryState.ACTIVE

        mapped.append(
            HHResumeInventoryItem(
                hh_resume_id=record.hh_resume_id,
                version_token=record.version_token,
                artifact_identity_key=binding.artifact_identity_key,
                master_revision_id=binding.master_revision_id,
                master_content_hash=binding.master_content_hash,
                content_hash=binding.content_hash,
                state=state,
                submitted_locked=submitted_locked,
            )
        )
        if record.is_current:
            mapped_current_count += 1

    blocking = any(issue.blocking for issue in issues)
    return HHInventoryResolution(
        schema_version=1,
        snapshot_digest=snapshot.snapshot_digest,
        materialization_safe=not blocking and mapped_current_count == current_count,
        current_record_count=current_count,
        mapped_current_count=mapped_current_count,
        submitted_locked_count=submitted_locked_count,
        mapped_inventory=tuple(
            sorted(mapped, key=lambda item: (item.hh_resume_id, item.version_token))
        ),
        issues=tuple(issues),
    )


__all__ = [
    "HHInventoryError",
    "HHInventoryIssue",
    "HHInventoryIssueCode",
    "HHInventoryReader",
    "HHInventoryResolution",
    "HHObservedResumeAvailability",
    "HHObservedResumeVersion",
    "HHResumeInventorySnapshot",
    "KnownHHArtifactBinding",
    "SANITIZED_INVENTORY_CONTRACT_REF",
    "SubmittedHHResumeVersion",
    "build_hh_inventory_snapshot",
    "resolve_hh_inventory",
]
