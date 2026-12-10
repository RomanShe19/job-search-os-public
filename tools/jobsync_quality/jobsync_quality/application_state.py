from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from .contracts import QualityContractError
from .submission_snapshot import (
    FrozenSubmissionSnapshot,
    SubmissionSnapshotError,
    is_resume_version_reference,
)


@dataclass(frozen=True)
class SubmissionRow:
    submission_id: str
    opportunity_id: str
    submitted_at: str
    channel: str
    resume_version: str
    cover_payload: str
    extra_payload: str
    capture_basis: str
    supersedes_submission_id: str = ""


class ResumeVersionResolver(Protocol):
    def resolve(
        self,
        reference: str,
        *,
        expected_opportunity_id: str,
        expected_submission_id: str,
    ) -> FrozenSubmissionSnapshot: ...


_ALLOWED_CAPTURE_BASIS = {
    "CONFIRMED_EXACT",
    "PRE_SEND_SNAPSHOT",
    "USER_REPORTED_PARTIAL",
}


def _valid_timestamp(value: str) -> bool:
    try:
        if len(value) == 10:
            datetime.strptime(value, "%Y-%m-%d")
            return True
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.tzinfo is not None
    except ValueError:
        return False


def validate_application_log(
    rows: Iterable[SubmissionRow],
    *,
    resume_version_resolver: ResumeVersionResolver | None = None,
) -> None:
    seen: dict[str, SubmissionRow] = {}
    for row in rows:
        if not row.submission_id.startswith("SUB-") or not row.submission_id[4:].isdigit():
            raise QualityContractError("invalid submission_id")
        if row.submission_id in seen:
            raise QualityContractError("duplicate submission_id")
        if not row.opportunity_id:
            raise QualityContractError("submission without stable opportunity_id")
        if not _valid_timestamp(row.submitted_at):
            raise QualityContractError("invalid submitted_at precision/timezone")
        required = (
            row.channel,
            row.resume_version,
            row.cover_payload,
            row.extra_payload,
            row.capture_basis,
        )
        if any(not item for item in required):
            raise QualityContractError("submission row contains ambiguous blank")
        if row.capture_basis not in _ALLOWED_CAPTURE_BASIS:
            raise QualityContractError("unknown capture_basis")
        if not is_resume_version_reference(row.resume_version):
            raise QualityContractError("resume_version is not an exact snapshot reference")
        if resume_version_resolver is None:
            raise QualityContractError("resume_version resolver is required")
        try:
            resume_version_resolver.resolve(
                row.resume_version,
                expected_opportunity_id=row.opportunity_id,
                expected_submission_id=row.submission_id,
            )
        except SubmissionSnapshotError as exc:
            raise QualityContractError(f"resume_version resolution failed: {exc}") from exc
        if row.supersedes_submission_id:
            if row.supersedes_submission_id not in seen:
                raise QualityContractError("correction must supersede an earlier existing row")
            if seen[row.supersedes_submission_id].opportunity_id != row.opportunity_id:
                raise QualityContractError("correction cannot cross opportunity identity")
        seen[row.submission_id] = row


def assert_no_false_submission(event_kind: str, row_created: bool) -> None:
    if row_created and event_kind != "ACTUAL_SUBMISSION_ATTEMPT":
        raise QualityContractError(
            "false submission: preparation/evidence cannot create ApplicationLog row"
        )


def assert_sent_payload_immutable(before: SubmissionRow, after: SubmissionRow) -> None:
    if before != after:
        raise QualityContractError(
            "sent submission history is immutable; use correction/supersession"
        )
