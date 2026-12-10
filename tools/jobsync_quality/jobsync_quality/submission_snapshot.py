from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

_REFERENCE_PREFIX: Final = "resume-snapshot:v1"
_OPPORTUNITY_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_SUBMISSION_ID_RE = re.compile(r"^SUB-\d{4,}$")
_SNAPSHOT_ID_RE = re.compile(r"^RSNAP-[0-9a-f]{64}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_REFERENCE_RE = re.compile(
    r"^resume-snapshot:v(?P<schema_version>[12]):"
    r"(?P<opportunity_id>[A-Za-z0-9][A-Za-z0-9._-]*):"
    r"(?P<snapshot_id>(?:RSNAP|RSNAP2)-[0-9a-f]{64}):"
    r"sha256:(?P<content_sha256>[0-9a-f]{64})$"
)
_RECORD_FIELDS: Final = frozenset(
    {
        "schema_version",
        "snapshot_id",
        "opportunity_id",
        "submission_id",
        "source_resume_id",
        "source_revision_id",
        "content_sha256",
        "content_size",
        "frozen_at",
        "resolver_locator",
        "content_b64",
    }
)


class SubmissionSnapshotError(ValueError):
    """Frozen submitted-resume snapshot cannot be created or resolved safely."""


@dataclass(frozen=True)
class ResumeVersionReference:
    schema_version: int
    opportunity_id: str
    snapshot_id: str
    content_sha256: str

    @property
    def value(self) -> str:
        prefix = f"resume-snapshot:v{self.schema_version}"
        return (
            f"{prefix}:{self.opportunity_id}:{self.snapshot_id}:"
            f"sha256:{self.content_sha256}"
        )


@dataclass(frozen=True)
class FrozenSubmissionSnapshot:
    schema_version: int
    snapshot_id: str
    opportunity_id: str
    submission_id: str
    source_resume_id: str
    source_revision_id: str | None
    content_sha256: str
    content_size: int
    frozen_at: str
    resolver_locator: str
    content: bytes

    @property
    def resume_version(self) -> str:
        return ResumeVersionReference(
            schema_version=self.schema_version,
            opportunity_id=self.opportunity_id,
            snapshot_id=self.snapshot_id,
            content_sha256=self.content_sha256,
        ).value


class DirectorySubmissionSnapshotStore:
    """Content-verifying, non-overwriting store for exact submitted resume snapshots.

    The caller chooses the durable root. The store owns only immutable snapshot records;
    it does not create ApplicationLog rows or application state.
    """

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def freeze(
        self,
        *,
        opportunity_id: str,
        submission_id: str,
        source_resume_id: str,
        source_revision_id: str | None,
        content: bytes,
        frozen_at: str | None = None,
    ) -> FrozenSubmissionSnapshot:
        _validate_opportunity_id(opportunity_id)
        _validate_submission_id(submission_id)
        _validate_source_identity(source_resume_id, source_revision_id)
        if not isinstance(content, bytes) or not content:
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_CONTENT_REQUIRED")

        content_sha256 = hashlib.sha256(content).hexdigest()
        snapshot_id = _snapshot_id(opportunity_id, submission_id)
        path = self.root / f"{snapshot_id}.json"

        if path.exists():
            existing = self._resolve_path(path)
            _assert_retry_equivalent(
                existing,
                opportunity_id=opportunity_id,
                submission_id=submission_id,
                source_resume_id=source_resume_id,
                source_revision_id=source_revision_id,
                content=content,
                content_sha256=content_sha256,
            )
            return existing

        freeze_time = _normalize_frozen_at(frozen_at)
        record = {
            "schema_version": 1,
            "snapshot_id": snapshot_id,
            "opportunity_id": opportunity_id,
            "submission_id": submission_id,
            "source_resume_id": source_resume_id,
            "source_revision_id": source_revision_id,
            "content_sha256": content_sha256,
            "content_size": len(content),
            "frozen_at": freeze_time,
            "resolver_locator": f"{snapshot_id}.json",
            "content_b64": base64.b64encode(content).decode("ascii"),
        }
        encoded = json.dumps(
            record,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")

        self.root.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            existing = self._resolve_path(path)
            _assert_retry_equivalent(
                existing,
                opportunity_id=opportunity_id,
                submission_id=submission_id,
                source_resume_id=source_resume_id,
                source_revision_id=source_revision_id,
                content=content,
                content_sha256=content_sha256,
            )
            return existing

        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
        except Exception:
            path.unlink(missing_ok=True)
            raise

        return self._resolve_path(path)

    def resolve(
        self,
        reference: str,
        *,
        expected_opportunity_id: str,
        expected_submission_id: str,
    ) -> FrozenSubmissionSnapshot:
        parsed = parse_resume_version_reference(reference)
        if parsed.schema_version != 1:
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_SCHEMA_UNSUPPORTED")
        _validate_opportunity_id(expected_opportunity_id)
        _validate_submission_id(expected_submission_id)
        if parsed.opportunity_id != expected_opportunity_id:
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_OPPORTUNITY_MISMATCH")

        path = self.root / f"{parsed.snapshot_id}.json"
        if not path.is_file():
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_MISSING")
        resolved = self._resolve_path(path)
        if resolved.opportunity_id != parsed.opportunity_id:
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_OPPORTUNITY_MISMATCH")
        if resolved.submission_id != expected_submission_id:
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_SUBMISSION_MISMATCH")
        if resolved.content_sha256 != parsed.content_sha256:
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_REFERENCE_HASH_MISMATCH")
        if resolved.resume_version != reference:
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_REFERENCE_IDENTITY_MISMATCH")
        return resolved

    def _resolve_path(self, path: Path) -> FrozenSubmissionSnapshot:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_BROKEN_RECORD") from exc
        if not isinstance(raw, dict) or frozenset(raw) != _RECORD_FIELDS:
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_BROKEN_RECORD")
        if raw.get("schema_version") != 1:
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_SCHEMA_UNSUPPORTED")

        snapshot_id = raw.get("snapshot_id")
        opportunity_id = raw.get("opportunity_id")
        submission_id = raw.get("submission_id")
        source_resume_id = raw.get("source_resume_id")
        source_revision_id = raw.get("source_revision_id")
        content_sha256 = raw.get("content_sha256")
        content_size = raw.get("content_size")
        frozen_at = raw.get("frozen_at")
        resolver_locator = raw.get("resolver_locator")
        content_b64 = raw.get("content_b64")

        if not isinstance(snapshot_id, str) or not _SNAPSHOT_ID_RE.fullmatch(snapshot_id):
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_BROKEN_RECORD")
        if not isinstance(opportunity_id, str):
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_BROKEN_RECORD")
        _validate_opportunity_id(opportunity_id)
        if not isinstance(submission_id, str):
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_BROKEN_RECORD")
        _validate_submission_id(submission_id)
        if not isinstance(source_resume_id, str):
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_BROKEN_RECORD")
        if source_revision_id is not None and not isinstance(source_revision_id, str):
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_BROKEN_RECORD")
        _validate_source_identity(source_resume_id, source_revision_id)
        if not isinstance(content_sha256, str) or not _SHA256_RE.fullmatch(content_sha256):
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_BROKEN_RECORD")
        if not isinstance(content_size, int) or isinstance(content_size, bool) or content_size <= 0:
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_BROKEN_RECORD")
        if not isinstance(frozen_at, str):
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_BROKEN_RECORD")
        _normalize_frozen_at(frozen_at)
        if resolver_locator != f"{snapshot_id}.json" or path.name != resolver_locator:
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_LOCATOR_MISMATCH")
        if not isinstance(content_b64, str):
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_BROKEN_RECORD")
        try:
            content = base64.b64decode(content_b64.encode("ascii"), validate=True)
        except (UnicodeEncodeError, ValueError) as exc:
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_BROKEN_RECORD") from exc
        if len(content) != content_size:
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_CONTENT_SIZE_MISMATCH")
        if hashlib.sha256(content).hexdigest() != content_sha256:
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_CONTENT_HASH_MISMATCH")
        if _snapshot_id(opportunity_id, submission_id) != snapshot_id:
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_IDENTITY_MISMATCH")

        return FrozenSubmissionSnapshot(
            schema_version=1,
            snapshot_id=snapshot_id,
            opportunity_id=opportunity_id,
            submission_id=submission_id,
            source_resume_id=source_resume_id,
            source_revision_id=source_revision_id,
            content_sha256=content_sha256,
            content_size=content_size,
            frozen_at=frozen_at,
            resolver_locator=resolver_locator,
            content=content,
        )


def parse_resume_version_reference(value: str) -> ResumeVersionReference:
    if not isinstance(value, str):
        raise SubmissionSnapshotError("RESUME_VERSION_REFERENCE_INVALID")
    match = _REFERENCE_RE.fullmatch(value)
    if match is None:
        raise SubmissionSnapshotError("RESUME_VERSION_REFERENCE_INVALID")
    schema_version = int(match.group("schema_version"))
    snapshot_id = match.group("snapshot_id")
    if schema_version == 1 and not snapshot_id.startswith("RSNAP-"):
        raise SubmissionSnapshotError("RESUME_VERSION_REFERENCE_INVALID")
    if schema_version == 2 and not snapshot_id.startswith("RSNAP2-"):
        raise SubmissionSnapshotError("RESUME_VERSION_REFERENCE_INVALID")
    return ResumeVersionReference(
        schema_version=schema_version,
        opportunity_id=match.group("opportunity_id"),
        snapshot_id=snapshot_id,
        content_sha256=match.group("content_sha256"),
    )


def is_resume_version_reference(value: str) -> bool:
    try:
        parse_resume_version_reference(value)
    except SubmissionSnapshotError:
        return False
    return True


def _snapshot_id(opportunity_id: str, submission_id: str) -> str:
    payload = json.dumps(
        {
            "schema_version": 1,
            "opportunity_id": opportunity_id,
            "submission_id": submission_id,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return f"RSNAP-{hashlib.sha256(payload).hexdigest()}"


def _normalize_frozen_at(value: str | None) -> str:
    if value is None:
        return datetime.now(UTC).isoformat().replace("+00:00", "Z")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_FROZEN_AT_INVALID") from exc
    if parsed.tzinfo is None:
        raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_FROZEN_AT_INVALID")
    return value


def _validate_opportunity_id(value: str) -> None:
    if not isinstance(value, str) or _OPPORTUNITY_ID_RE.fullmatch(value) is None:
        raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_OPPORTUNITY_ID_INVALID")


def _validate_submission_id(value: str) -> None:
    if not isinstance(value, str) or _SUBMISSION_ID_RE.fullmatch(value) is None:
        raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_SUBMISSION_ID_INVALID")


def _validate_source_identity(source_resume_id: str, source_revision_id: str | None) -> None:
    if not isinstance(source_resume_id, str) or not source_resume_id.strip():
        raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_SOURCE_ID_REQUIRED")
    if source_revision_id is not None and not source_revision_id.strip():
        raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_SOURCE_REVISION_INVALID")


def _assert_retry_equivalent(
    existing: FrozenSubmissionSnapshot,
    *,
    opportunity_id: str,
    submission_id: str,
    source_resume_id: str,
    source_revision_id: str | None,
    content: bytes,
    content_sha256: str,
) -> None:
    expected = (
        opportunity_id,
        submission_id,
        source_resume_id,
        source_revision_id,
        content_sha256,
        len(content),
        content,
    )
    actual = (
        existing.opportunity_id,
        existing.submission_id,
        existing.source_resume_id,
        existing.source_revision_id,
        existing.content_sha256,
        existing.content_size,
        existing.content,
    )
    if actual != expected:
        raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_IDENTITY_CONFLICT")


__all__ = [
    "DirectorySubmissionSnapshotStore",
    "FrozenSubmissionSnapshot",
    "ResumeVersionReference",
    "SubmissionSnapshotError",
    "is_resume_version_reference",
    "parse_resume_version_reference",
]
