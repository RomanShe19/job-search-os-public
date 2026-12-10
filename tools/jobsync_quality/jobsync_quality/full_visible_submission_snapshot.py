from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .submission_snapshot import (
    ResumeVersionReference,
    SubmissionSnapshotError,
    parse_resume_version_reference,
)

_SCHEMA_VERSION = 2
_OPPORTUNITY_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_SUBMISSION_ID_RE = re.compile(r"^SUB-\d{4,}$")
_VACANCY_ID_RE = re.compile(r"^[1-9][0-9]{5,15}$")
_SNAPSHOT_ID_RE = re.compile(r"^RSNAP2-[0-9a-f]{64}$")
_SHA256_REF_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_RECORD_FIELDS = frozenset(
    {
        "schema_version",
        "snapshot_id",
        "opportunity_id",
        "submission_id",
        "vacancy_id",
        "source_fork_fingerprint",
        "master_revision",
        "master_hash",
        "canonical_base_fingerprint",
        "adaptation_spec_id",
        "adaptation_spec_hash",
        "full_visible_hash",
        "content_sha256",
        "content_size",
        "frozen_at",
        "resolver_locator",
        "content_b64",
    }
)
_REQUIRED_PAYLOAD_FIELDS = frozenset(
    {
        "schema_version",
        "target_title",
        "profile",
        "portfolio",
        "skills",
        "experience",
        "education",
        "courses",
        "languages",
    }
)


@dataclass(frozen=True)
class FrozenFullVisibleSubmissionSnapshot:
    schema_version: int
    snapshot_id: str
    opportunity_id: str
    submission_id: str
    vacancy_id: str
    source_fork_fingerprint: str
    master_revision: str
    master_hash: str
    canonical_base_fingerprint: str
    adaptation_spec_id: str
    adaptation_spec_hash: str
    full_visible_hash: str
    content_sha256: str
    content_size: int
    frozen_at: str
    resolver_locator: str
    content: bytes

    @property
    def resume_version(self) -> str:
        return ResumeVersionReference(
            schema_version=_SCHEMA_VERSION,
            opportunity_id=self.opportunity_id,
            snapshot_id=self.snapshot_id,
            content_sha256=self.content_sha256,
        ).value


class FullVisibleSubmissionSnapshotStore:
    """Immutable v2 snapshot store for complete recruiter-visible HH fork material."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def freeze(
        self,
        *,
        opportunity_id: str,
        submission_id: str,
        vacancy_id: str,
        source_fork_fingerprint: str,
        master_revision: str,
        master_hash: str,
        canonical_base_fingerprint: str,
        adaptation_spec_id: str,
        adaptation_spec_hash: str,
        full_visible_payload: Mapping[str, object],
        full_visible_hash: str,
        frozen_at: str | None = None,
    ) -> FrozenFullVisibleSubmissionSnapshot:
        _validate_identity(opportunity_id, submission_id, vacancy_id)
        _require_text(master_revision, "MASTER_REVISION")
        _require_text(adaptation_spec_id, "ADAPTATION_SPEC_ID")
        for value, label in (
            (source_fork_fingerprint, "SOURCE_FORK_FINGERPRINT"),
            (master_hash, "MASTER_HASH"),
            (canonical_base_fingerprint, "CANONICAL_BASE_FINGERPRINT"),
            (adaptation_spec_hash, "ADAPTATION_SPEC_HASH"),
            (full_visible_hash, "FULL_VISIBLE_HASH"),
        ):
            _require_sha256_ref(value, label)
        if source_fork_fingerprint == canonical_base_fingerprint:
            raise SubmissionSnapshotError(
                "FULL_VISIBLE_SNAPSHOT_CANONICAL_BASE_NOT_SUBMITTABLE"
            )

        payload = _validate_full_visible_payload(full_visible_payload)
        content = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        content_sha256 = hashlib.sha256(content).hexdigest()
        if full_visible_hash != "sha256:" + content_sha256:
            raise SubmissionSnapshotError("FULL_VISIBLE_SNAPSHOT_HASH_MISMATCH")

        snapshot_id = _snapshot_id(opportunity_id, submission_id)
        path = self.root / f"{snapshot_id}.json"
        expected = {
            "opportunity_id": opportunity_id,
            "submission_id": submission_id,
            "vacancy_id": vacancy_id,
            "source_fork_fingerprint": source_fork_fingerprint,
            "master_revision": master_revision,
            "master_hash": master_hash,
            "canonical_base_fingerprint": canonical_base_fingerprint,
            "adaptation_spec_id": adaptation_spec_id,
            "adaptation_spec_hash": adaptation_spec_hash,
            "full_visible_hash": full_visible_hash,
            "content_sha256": content_sha256,
            "content": content,
        }
        if path.exists():
            existing = self._resolve_path(path)
            _assert_retry_equivalent(existing, expected)
            return existing

        record = {
            "schema_version": _SCHEMA_VERSION,
            "snapshot_id": snapshot_id,
            **{key: value for key, value in expected.items() if key != "content"},
            "content_size": len(content),
            "frozen_at": _normalize_frozen_at(frozen_at),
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
            _assert_retry_equivalent(existing, expected)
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
    ) -> FrozenFullVisibleSubmissionSnapshot:
        parsed = parse_resume_version_reference(reference)
        if parsed.schema_version != _SCHEMA_VERSION:
            raise SubmissionSnapshotError("FULL_VISIBLE_SNAPSHOT_SCHEMA_UNSUPPORTED")
        _validate_opportunity_submission(
            expected_opportunity_id,
            expected_submission_id,
        )
        if parsed.opportunity_id != expected_opportunity_id:
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_OPPORTUNITY_MISMATCH")
        path = self.root / f"{parsed.snapshot_id}.json"
        if not path.is_file():
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_MISSING")
        resolved = self._resolve_path(path)
        if resolved.opportunity_id != expected_opportunity_id:
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_OPPORTUNITY_MISMATCH")
        if resolved.submission_id != expected_submission_id:
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_SUBMISSION_MISMATCH")
        if resolved.content_sha256 != parsed.content_sha256:
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_REFERENCE_HASH_MISMATCH")
        if resolved.resume_version != reference:
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_REFERENCE_IDENTITY_MISMATCH")
        return resolved

    def _resolve_path(self, path: Path) -> FrozenFullVisibleSubmissionSnapshot:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_BROKEN_RECORD") from exc
        if not isinstance(raw, dict) or frozenset(raw) != _RECORD_FIELDS:
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_BROKEN_RECORD")
        if raw.get("schema_version") != _SCHEMA_VERSION:
            raise SubmissionSnapshotError("FULL_VISIBLE_SNAPSHOT_SCHEMA_UNSUPPORTED")

        snapshot_id = raw.get("snapshot_id")
        opportunity_id = raw.get("opportunity_id")
        submission_id = raw.get("submission_id")
        vacancy_id = raw.get("vacancy_id")
        if not all(
            isinstance(value, str)
            for value in (snapshot_id, opportunity_id, submission_id, vacancy_id)
        ):
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_BROKEN_RECORD")
        if not _SNAPSHOT_ID_RE.fullmatch(snapshot_id):
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_BROKEN_RECORD")
        _validate_identity(opportunity_id, submission_id, vacancy_id)

        text_fields = {
            "source_fork_fingerprint": raw.get("source_fork_fingerprint"),
            "master_revision": raw.get("master_revision"),
            "master_hash": raw.get("master_hash"),
            "canonical_base_fingerprint": raw.get("canonical_base_fingerprint"),
            "adaptation_spec_id": raw.get("adaptation_spec_id"),
            "adaptation_spec_hash": raw.get("adaptation_spec_hash"),
            "full_visible_hash": raw.get("full_visible_hash"),
        }
        if not all(isinstance(value, str) for value in text_fields.values()):
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_BROKEN_RECORD")
        _require_text(text_fields["master_revision"], "MASTER_REVISION")
        _require_text(text_fields["adaptation_spec_id"], "ADAPTATION_SPEC_ID")
        for key in (
            "source_fork_fingerprint",
            "master_hash",
            "canonical_base_fingerprint",
            "adaptation_spec_hash",
            "full_visible_hash",
        ):
            _require_sha256_ref(text_fields[key], key.upper())
        if text_fields["source_fork_fingerprint"] == text_fields[
            "canonical_base_fingerprint"
        ]:
            raise SubmissionSnapshotError(
                "FULL_VISIBLE_SNAPSHOT_CANONICAL_BASE_NOT_SUBMITTABLE"
            )

        content_sha256 = raw.get("content_sha256")
        content_size = raw.get("content_size")
        frozen_at = raw.get("frozen_at")
        resolver_locator = raw.get("resolver_locator")
        content_b64 = raw.get("content_b64")
        if not isinstance(content_sha256, str) or not _SHA256_RE.fullmatch(
            content_sha256
        ):
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_BROKEN_RECORD")
        if (
            not isinstance(content_size, int)
            or isinstance(content_size, bool)
            or content_size <= 0
        ):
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
        if text_fields["full_visible_hash"] != "sha256:" + content_sha256:
            raise SubmissionSnapshotError("FULL_VISIBLE_SNAPSHOT_HASH_MISMATCH")
        try:
            payload = json.loads(content.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SubmissionSnapshotError("FULL_VISIBLE_SNAPSHOT_CONTENT_INVALID") from exc
        _validate_full_visible_payload(payload)
        if _snapshot_id(opportunity_id, submission_id) != snapshot_id:
            raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_IDENTITY_MISMATCH")

        return FrozenFullVisibleSubmissionSnapshot(
            schema_version=_SCHEMA_VERSION,
            snapshot_id=snapshot_id,
            opportunity_id=opportunity_id,
            submission_id=submission_id,
            vacancy_id=vacancy_id,
            source_fork_fingerprint=text_fields["source_fork_fingerprint"],
            master_revision=text_fields["master_revision"],
            master_hash=text_fields["master_hash"],
            canonical_base_fingerprint=text_fields["canonical_base_fingerprint"],
            adaptation_spec_id=text_fields["adaptation_spec_id"],
            adaptation_spec_hash=text_fields["adaptation_spec_hash"],
            full_visible_hash=text_fields["full_visible_hash"],
            content_sha256=content_sha256,
            content_size=content_size,
            frozen_at=frozen_at,
            resolver_locator=resolver_locator,
            content=content,
        )


def _validate_full_visible_payload(
    value: Mapping[str, object] | object,
) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise SubmissionSnapshotError("FULL_VISIBLE_SNAPSHOT_CONTENT_INVALID")
    if "shortExperience" in value:
        raise SubmissionSnapshotError("FULL_VISIBLE_SHORTEXPERIENCE_INSUFFICIENT")
    missing = _REQUIRED_PAYLOAD_FIELDS - set(value)
    if missing:
        raise SubmissionSnapshotError(
            "FULL_VISIBLE_SNAPSHOT_FIELD_MISSING:" + ",".join(sorted(missing))
        )
    if value.get("schema_version") != _SCHEMA_VERSION:
        raise SubmissionSnapshotError("FULL_VISIBLE_SNAPSHOT_PAYLOAD_SCHEMA_INVALID")
    experience = value.get("experience")
    if not isinstance(experience, list) or len(experience) != 5:
        raise SubmissionSnapshotError("FULL_VISIBLE_SNAPSHOT_EXPERIENCE_COUNT_INVALID")
    for index, item in enumerate(experience):
        if not isinstance(item, Mapping):
            raise SubmissionSnapshotError("FULL_VISIBLE_SNAPSHOT_EXPERIENCE_INVALID")
        blocks = item.get("blocks")
        if (
            not isinstance(blocks, list)
            or not blocks
            or not all(isinstance(block, str) and block.strip() for block in blocks)
        ):
            raise SubmissionSnapshotError(
                f"FULL_VISIBLE_SNAPSHOT_EXPERIENCE_DESCRIPTION_MISSING:{index}"
            )
    for name in ("profile", "skills", "education", "courses", "languages"):
        section = value.get(name)
        if not isinstance(section, list) or not section:
            raise SubmissionSnapshotError("FULL_VISIBLE_SNAPSHOT_FIELD_EMPTY:" + name)
    return dict(value)


def _snapshot_id(opportunity_id: str, submission_id: str) -> str:
    payload = json.dumps(
        {
            "schema_version": _SCHEMA_VERSION,
            "opportunity_id": opportunity_id,
            "submission_id": submission_id,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return "RSNAP2-" + hashlib.sha256(payload).hexdigest()


def _validate_opportunity_submission(
    opportunity_id: str,
    submission_id: str,
) -> None:
    if not isinstance(opportunity_id, str) or not _OPPORTUNITY_ID_RE.fullmatch(
        opportunity_id
    ):
        raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_OPPORTUNITY_ID_INVALID")
    if not isinstance(submission_id, str) or not _SUBMISSION_ID_RE.fullmatch(
        submission_id
    ):
        raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_SUBMISSION_ID_INVALID")


def _validate_identity(opportunity_id: str, submission_id: str, vacancy_id: str) -> None:
    _validate_opportunity_submission(opportunity_id, submission_id)
    if not isinstance(vacancy_id, str) or not _VACANCY_ID_RE.fullmatch(vacancy_id):
        raise SubmissionSnapshotError("FULL_VISIBLE_SNAPSHOT_VACANCY_ID_INVALID")


def _require_text(value: str, label: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise SubmissionSnapshotError("FULL_VISIBLE_SNAPSHOT_" + label + "_INVALID")


def _require_sha256_ref(value: str, label: str) -> None:
    if not isinstance(value, str) or not _SHA256_REF_RE.fullmatch(value):
        raise SubmissionSnapshotError("FULL_VISIBLE_SNAPSHOT_" + label + "_INVALID")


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


def _assert_retry_equivalent(
    existing: FrozenFullVisibleSubmissionSnapshot,
    expected: Mapping[str, object],
) -> None:
    actual = {
        "opportunity_id": existing.opportunity_id,
        "submission_id": existing.submission_id,
        "vacancy_id": existing.vacancy_id,
        "source_fork_fingerprint": existing.source_fork_fingerprint,
        "master_revision": existing.master_revision,
        "master_hash": existing.master_hash,
        "canonical_base_fingerprint": existing.canonical_base_fingerprint,
        "adaptation_spec_id": existing.adaptation_spec_id,
        "adaptation_spec_hash": existing.adaptation_spec_hash,
        "full_visible_hash": existing.full_visible_hash,
        "content_sha256": existing.content_sha256,
        "content": existing.content,
    }
    if actual != dict(expected):
        raise SubmissionSnapshotError("SUBMISSION_SNAPSHOT_IDENTITY_CONFLICT")


__all__ = [
    "FrozenFullVisibleSubmissionSnapshot",
    "FullVisibleSubmissionSnapshotStore",
]
