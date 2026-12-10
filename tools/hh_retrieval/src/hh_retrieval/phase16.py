from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .phase10 import ExactSourceKind, ExactVacancyStatus, FullJDEvidence
from .phase15 import (
    Phase15InputError,
    Phase15IntegrityError,
    default_config_path,
    validate_phase14_input,
)
from .phase16_acceptance import Phase16AcceptanceError, resolve_phase15_acceptance

PHASE16_REVISION = "phase16-downstream-handoff-v1"
PHASE16_STATE = "PHASE16_DOWNSTREAM_HANDOFF_EXPORTED"
ACCEPTED_PHASE14_DIGEST = "sha256:03a66c806c7d20785ddbd824104a3eeecff407d002fc6fd74e1ba61d51381444"
ACCEPTED_INPUT_CANDIDATE_COUNT = 484
ACCEPTED_TARGET_COUNT = 483
ACCEPTED_LIVE_COUNT = 471
ACCEPTED_HOLD_VERIFY_COUNT = 12
ACCEPTED_HISTORY_VACANCY_IDS = ("134371566",)
_SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")
_VACANCY_ID = re.compile(r"^[1-9][0-9]*$")
_TERMINAL = frozenset({"LIVE", "CLOSED", "ARCHIVED"})
_REQUIRED_PENDING = {
    "geography_eligibility": "PENDING",
    "work_from_russia": "PENDING",
    "scope_eligibility": "PENDING",
    "eligibility": "PENDING",
    "fit": "PENDING",
    "duplicate_check": "PENDING_PIPELINE_HISTORY",
    "cv_adaptation": "PENDING",
}


class Phase16InputError(ValueError):
    """Raised when Phase16 local input/output configuration is unsafe or malformed."""


class Phase16IntegrityError(RuntimeError):
    """Raised when Phase14/15/10 evidence cannot be bound without ambiguity."""


@dataclass(frozen=True, slots=True)
class Phase16Paths:
    handoff_path: Path
    phase14_safe_report_path: Path
    phase10_store_path: Path
    progress_store_path: Path
    excluded_vacancy_ids: tuple[str, ...]
    expected_target_count: int


@dataclass(frozen=True, slots=True)
class _ProgressRecord:
    result_digest: str
    input_digest: str
    vacancy_id: str
    evidence_digest: str
    vacancy_status: str
    verified_at: datetime


@dataclass(frozen=True, slots=True)
class Phase16SafeReport:
    state: str
    revision: str
    input_digest: str
    input_candidate_count: int
    target_count: int
    live_reviewable_count: int
    hold_verify_count: int
    history_count: int
    closed_count: int
    archived_count: int
    output_digest: str
    full_jd_local_count: int
    network_requests_performed: int = 0
    pipeline_write_count: int = 0
    ready_write_count: int = 0
    cv_fork_count: int = 0
    cover_letter_count: int = 0
    auto_apply_count: int = 0

    def as_dict(self) -> dict[str, object]:
        return {
            "state": self.state,
            "revision": self.revision,
            "input_digest": self.input_digest,
            "input_candidate_count": self.input_candidate_count,
            "target_count": self.target_count,
            "live_reviewable_count": self.live_reviewable_count,
            "hold_verify_count": self.hold_verify_count,
            "history_count": self.history_count,
            "closed_count": self.closed_count,
            "archived_count": self.archived_count,
            "output_digest": self.output_digest,
            "full_jd_local_count": self.full_jd_local_count,
            "network_requests_performed": self.network_requests_performed,
            "pipeline_write_count": self.pipeline_write_count,
            "ready_write_count": self.ready_write_count,
            "cv_fork_count": self.cv_fork_count,
            "cover_letter_count": self.cover_letter_count,
            "auto_apply_count": self.auto_apply_count,
        }


def load_phase16_paths(phase15_config_path: str | Path | None = None) -> Phase16Paths:
    config_path = _existing_file(
        default_config_path() if phase15_config_path is None else Path(phase15_config_path),
        "Phase15 config",
    )
    try:
        payload = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise Phase16InputError("Phase15 config is unreadable or malformed.") from exc
    if not isinstance(payload, Mapping):
        raise Phase16InputError("Phase15 config must be a JSON object.")
    required = {
        "handoff_path",
        "phase14_safe_report_path",
        "phase10_store_path",
        "progress_store_path",
        "excluded_vacancy_ids",
        "expected_target_count",
    }
    if not required.issubset(payload):
        raise Phase16InputError("Phase15 config is missing Phase16-required keys.")
    excluded_raw = payload["excluded_vacancy_ids"]
    if not isinstance(excluded_raw, list):
        raise Phase16InputError("excluded_vacancy_ids must be a JSON array.")
    excluded = tuple(_require_vacancy_id(value) for value in excluded_raw)
    if len(set(excluded)) != len(excluded):
        raise Phase16InputError("excluded_vacancy_ids contains duplicates.")
    target = payload["expected_target_count"]
    if isinstance(target, bool) or not isinstance(target, int) or target < 0:
        raise Phase16InputError("expected_target_count must be a non-negative integer.")
    return Phase16Paths(
        handoff_path=_existing_file(Path(_require_string(payload["handoff_path"])), "Phase14 handoff"),
        phase14_safe_report_path=_existing_file(
            Path(_require_string(payload["phase14_safe_report_path"])), "Phase14 safe report"
        ),
        phase10_store_path=_existing_file(
            Path(_require_string(payload["phase10_store_path"])), "Phase10 store"
        ),
        progress_store_path=_existing_file(
            Path(_require_string(payload["progress_store_path"])), "Phase15 progress store"
        ),
        excluded_vacancy_ids=excluded,
        expected_target_count=target,
    )


def export_downstream_handoff(
    *,
    phase15_config_path: str | Path | None = None,
    output_jsonl: str | Path,
    safe_report_path: str | Path,
    expected_input_digest: str = ACCEPTED_PHASE14_DIGEST,
    history_vacancy_ids: Sequence[str] = ACCEPTED_HISTORY_VACANCY_IDS,
    expected_input_candidate_count: int = ACCEPTED_INPUT_CANDIDATE_COUNT,
    expected_live_count: int = ACCEPTED_LIVE_COUNT,
    expected_hold_verify_count: int = ACCEPTED_HOLD_VERIFY_COUNT,
    expected_history_count: int = 1,
) -> Phase16SafeReport:
    """Materialize the accepted final Phase15 partition into a local sourcing review handoff."""
    _validate_digest(expected_input_digest, "expected_input_digest")
    expected_input_candidate_count = _non_negative_int(
        expected_input_candidate_count, "expected_input_candidate_count"
    )
    expected_live_count = _non_negative_int(expected_live_count, "expected_live_count")
    expected_hold_verify_count = _non_negative_int(
        expected_hold_verify_count, "expected_hold_verify_count"
    )
    expected_history_count = _non_negative_int(expected_history_count, "expected_history_count")
    history_ids = tuple(_require_vacancy_id(value) for value in history_vacancy_ids)
    if len(set(history_ids)) != len(history_ids):
        raise Phase16InputError("history_vacancy_ids contains duplicates.")

    paths = load_phase16_paths(phase15_config_path)
    output = _new_output_path(Path(output_jsonl), "Phase16 handoff output")
    safe = _new_output_path(Path(safe_report_path), "Phase16 safe report")
    if output == safe:
        raise Phase16InputError("Phase16 output and safe report must be different files.")
    _deny_workspace_material(
        (
            paths.handoff_path,
            paths.phase14_safe_report_path,
            paths.phase10_store_path,
            paths.progress_store_path,
            output,
            safe,
        )
    )

    if set(paths.excluded_vacancy_ids) != set(history_ids):
        raise Phase16IntegrityError(
            "Phase15 exclusions and explicitly accepted history vacancy ids disagree."
        )

    try:
        candidates, actual_input_digest = validate_phase14_input(
            handoff_path=paths.handoff_path,
            safe_report_path=paths.phase14_safe_report_path,
        )
    except (Phase15InputError, Phase15IntegrityError) as exc:
        raise Phase16IntegrityError("Phase14 handoff failed the accepted Phase15 contract.") from exc
    if actual_input_digest != expected_input_digest:
        raise Phase16IntegrityError("Phase14 handoff input digest disagrees with the accepted digest.")
    if len(candidates) != expected_input_candidate_count:
        raise Phase16IntegrityError("Phase14 candidate count disagrees with Phase16 acceptance.")
    if paths.expected_target_count != len(candidates) - len(history_ids):
        raise Phase16IntegrityError("Phase15 target count does not conserve the Phase14 corpus.")

    try:
        acceptance = resolve_phase15_acceptance(
            config_path=phase15_config_path,
            expected_input_digest=actual_input_digest,
            expected_input_candidate_count=expected_input_candidate_count,
            expected_excluded_count=len(history_ids),
            expected_target_count=paths.expected_target_count,
            expected_live_count=expected_live_count,
            expected_hold_verify_count=expected_hold_verify_count,
        )
    except Phase16AcceptanceError as exc:
        raise Phase16IntegrityError(str(exc)) from exc

    raw_rows = _load_handoff_rows(paths.handoff_path)
    candidate_by_id = {candidate.vacancy_id: candidate for candidate in candidates}
    if set(raw_rows) != set(candidate_by_id):
        raise Phase16IntegrityError("Phase14 parsed/raw candidate identities disagree.")
    if not set(history_ids).issubset(raw_rows):
        raise Phase16IntegrityError("Accepted history vacancy is absent from Phase14 handoff.")

    progress = _load_progress(
        paths.progress_store_path,
        expected_input_digest=actual_input_digest,
        accepted_at=acceptance.ended_at,
    )
    if set(progress) & set(history_ids):
        raise Phase16IntegrityError("Excluded history vacancy unexpectedly has Phase15 terminal progress.")
    target_ids = set(raw_rows) - set(history_ids)
    if not set(progress).issubset(target_ids):
        raise Phase16IntegrityError("Phase15 progress contains a vacancy outside the accepted target set.")

    phase10 = _open_read_only(paths.phase10_store_path)
    try:
        _validate_phase10_store(phase10)
        output_rows: list[dict[str, object]] = []
        counts = {"LIVE": 0, "CLOSED": 0, "ARCHIVED": 0, "HOLD_VERIFY": 0, "HISTORY": 0}
        for vacancy_id in sorted(raw_rows, key=int):
            base = dict(raw_rows[vacancy_id])
            if vacancy_id in history_ids:
                row = _history_row(base)
                counts["HISTORY"] += 1
            else:
                progress_record = progress.get(vacancy_id)
                if progress_record is None:
                    row = _hold_verify_row(base)
                    counts["HOLD_VERIFY"] += 1
                else:
                    evidence = _evidence_by_digest(phase10, progress_record.evidence_digest)
                    _validate_binding(base=base, progress=progress_record, evidence=evidence)
                    fresh_through_acceptance = (
                        progress_record.verified_at + acceptance.reuse_ttl >= acceptance.ended_at
                    )
                    if fresh_through_acceptance:
                        row = _terminal_row(base, progress_record, evidence)
                        counts[progress_record.vacancy_status] += 1
                    else:
                        row = _hold_verify_row(base)
                        counts["HOLD_VERIFY"] += 1
            output_rows.append(row)
    finally:
        phase10.close()

    expected_counts = {
        "LIVE": expected_live_count,
        "CLOSED": 0,
        "ARCHIVED": 0,
        "HOLD_VERIFY": expected_hold_verify_count,
        "HISTORY": expected_history_count,
    }
    if counts != expected_counts:
        diagnostic = {
            "actual": counts,
            "expected": expected_counts,
            "input_candidate_count": expected_input_candidate_count,
            "target_count": paths.expected_target_count,
        }
        raise Phase16IntegrityError(
            "Phase16 aggregate mismatch: "
            + json.dumps(diagnostic, sort_keys=True, separators=(",", ":"))
        )

    output_text = "".join(
        json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
        for row in output_rows
    )
    output_digest = _digest_bytes(output_text.encode("utf-8"))
    report = Phase16SafeReport(
        state=PHASE16_STATE,
        revision=PHASE16_REVISION,
        input_digest=actual_input_digest,
        input_candidate_count=expected_input_candidate_count,
        target_count=paths.expected_target_count,
        live_reviewable_count=counts["LIVE"],
        hold_verify_count=counts["HOLD_VERIFY"],
        history_count=counts["HISTORY"],
        closed_count=counts["CLOSED"],
        archived_count=counts["ARCHIVED"],
        output_digest=output_digest,
        full_jd_local_count=counts["LIVE"],
    )
    safe_text = json.dumps(report.as_dict(), ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    _write_verified_pair(output, output_text, safe, safe_text, report)
    return report


def _load_handoff_rows(path: Path) -> dict[str, dict[str, object]]:
    rows: dict[str, dict[str, object]] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise Phase16InputError("Phase14 handoff cannot be read.") from exc
    for line in lines:
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
        except json.JSONDecodeError as exc:
            raise Phase16InputError("Phase14 handoff contains malformed JSONL.") from exc
        if not isinstance(raw, dict):
            raise Phase16InputError("Phase14 handoff row must be a JSON object.")
        vacancy_id = _require_vacancy_id(raw.get("vacancy_id"))
        if vacancy_id in rows:
            raise Phase16IntegrityError("Phase14 handoff contains duplicate vacancy ids.")
        rows[vacancy_id] = raw
    return rows


def _load_progress(
    path: Path,
    *,
    expected_input_digest: str,
    accepted_at: datetime | None = None,
) -> dict[str, _ProgressRecord]:
    connection = _open_read_only(path)
    try:
        tables = _table_names(connection)
        if not {"phase15_meta", "verified_results"}.issubset(tables):
            raise Phase16IntegrityError("Phase15 progress store schema is incomplete.")
        version = connection.execute(
            "SELECT value FROM phase15_meta WHERE key = 'schema_version'"
        ).fetchone()
        if version is None or str(version[0]) != "1":
            raise Phase16IntegrityError("Phase15 progress schema version is unsupported.")
        rows = connection.execute(
            """SELECT result_digest, input_digest, vacancy_id, evidence_digest,
                      vacancy_status, verified_at
               FROM verified_results
               ORDER BY vacancy_id, verified_at, result_digest"""
        ).fetchall()
    except sqlite3.Error as exc:
        raise Phase16IntegrityError("Phase15 progress store cannot be queried safely.") from exc
    finally:
        connection.close()

    latest: dict[str, _ProgressRecord] = {}
    cutoff = accepted_at.astimezone(UTC) if accepted_at is not None else None
    for row in rows:
        input_digest = str(row["input_digest"])
        if input_digest != expected_input_digest:
            raise Phase16IntegrityError("Phase15 progress contains a foreign input digest.")
        vacancy_id = _require_vacancy_id(row["vacancy_id"])
        evidence_digest = _require_digest(row["evidence_digest"], "evidence_digest")
        status = str(row["vacancy_status"])
        if status not in _TERMINAL:
            raise Phase16IntegrityError("Phase15 progress contains a non-terminal status.")
        verified_at = _parse_datetime(row["verified_at"], "verified_at")
        canonical_verified_at = _datetime_text(verified_at)
        if str(row["verified_at"]) != canonical_verified_at:
            raise Phase16IntegrityError("Phase15 progress verified_at is not canonical.")
        result_digest = _require_digest(row["result_digest"], "result_digest")
        expected_result = _progress_result_digest(
            input_digest=input_digest,
            vacancy_id=vacancy_id,
            evidence_digest=evidence_digest,
            vacancy_status=status,
            verified_at=canonical_verified_at,
        )
        if result_digest != expected_result:
            raise Phase16IntegrityError("Phase15 progress result digest is inconsistent.")
        record = _ProgressRecord(
            result_digest=result_digest,
            input_digest=input_digest,
            vacancy_id=vacancy_id,
            evidence_digest=evidence_digest,
            vacancy_status=status,
            verified_at=verified_at,
        )
        if cutoff is not None and record.verified_at > cutoff:
            continue
        previous = latest.get(vacancy_id)
        if previous is None or (record.verified_at, record.result_digest) > (
            previous.verified_at,
            previous.result_digest,
        ):
            latest[vacancy_id] = record
    return latest


def _validate_phase10_store(connection: sqlite3.Connection) -> None:
    try:
        tables = _table_names(connection)
        if not {"phase10_meta", "full_jd_evidence"}.issubset(tables):
            raise Phase16IntegrityError("Phase10 store schema is incomplete.")
        version = connection.execute(
            "SELECT value FROM phase10_meta WHERE key = 'schema_version'"
        ).fetchone()
    except sqlite3.Error as exc:
        raise Phase16IntegrityError("Phase10 store cannot be queried safely.") from exc
    if version is None or str(version[0]) != "1":
        raise Phase16IntegrityError("Phase10 schema version is unsupported.")


def _evidence_by_digest(connection: sqlite3.Connection, digest: str) -> FullJDEvidence:
    try:
        row = connection.execute(
            """SELECT evidence_digest, vacancy_id, exact_url, title, company_name, description,
                      retrieved_at, vacancy_status, source_kind, area, work_format,
                      published_at, updated_at
               FROM full_jd_evidence WHERE evidence_digest = ?""",
            (digest,),
        ).fetchone()
    except sqlite3.Error as exc:
        raise Phase16IntegrityError("Phase10 evidence lookup failed safely.") from exc
    if row is None:
        raise Phase16IntegrityError("Phase15 progress references missing Phase10 evidence.")
    try:
        evidence = FullJDEvidence(
            vacancy_id=str(row["vacancy_id"]),
            exact_url=str(row["exact_url"]),
            title=str(row["title"]),
            company_name=str(row["company_name"]),
            description=str(row["description"]),
            retrieved_at=_parse_datetime(row["retrieved_at"], "retrieved_at"),
            vacancy_status=ExactVacancyStatus(str(row["vacancy_status"])),
            source_kind=ExactSourceKind(str(row["source_kind"])),
            area=None if row["area"] is None else str(row["area"]),
            work_format=None if row["work_format"] is None else str(row["work_format"]),
            published_at=(
                None
                if row["published_at"] is None
                else _parse_datetime(row["published_at"], "published_at")
            ),
            updated_at=(
                None
                if row["updated_at"] is None
                else _parse_datetime(row["updated_at"], "updated_at")
            ),
        )
    except (TypeError, ValueError) as exc:
        raise Phase16IntegrityError("Phase10 evidence row is malformed.") from exc
    stored_digest = _require_digest(row["evidence_digest"], "evidence_digest")
    if stored_digest != evidence.evidence_digest:
        raise Phase16IntegrityError("Phase10 evidence digest does not match its persisted content.")
    return evidence


def _validate_binding(
    *, base: Mapping[str, object], progress: _ProgressRecord, evidence: FullJDEvidence
) -> None:
    # Phase15 intentionally binds immutable vacancy identity to canonical id + exact URL only.
    # HH title/employer display text may change between search-card observation and fresh exact page.
    expected_identity = (str(base.get("vacancy_id")), str(base.get("exact_url")))
    actual_identity = (evidence.vacancy_id, evidence.exact_url)
    if expected_identity != actual_identity:
        raise Phase16IntegrityError("Phase14/Phase10 vacancy identity binding is inconsistent.")
    if progress.evidence_digest != evidence.evidence_digest:
        raise Phase16IntegrityError("Phase15 progress evidence digest is inconsistent.")
    if progress.vacancy_status != evidence.vacancy_status.value:
        raise Phase16IntegrityError("Phase15 progress status disagrees with Phase10 evidence.")
    if progress.verified_at != evidence.retrieved_at.astimezone(UTC):
        raise Phase16IntegrityError("Phase15 verified_at disagrees with Phase10 evidence time.")
    phase14_observed_at = _parse_datetime(base.get("retrieved_at"), "Phase14 retrieved_at")
    if evidence.retrieved_at.astimezone(UTC) < phase14_observed_at:
        raise Phase16IntegrityError("Phase10 evidence predates the Phase14 observation.")


def _terminal_row(
    base: dict[str, object], progress: _ProgressRecord, evidence: FullJDEvidence
) -> dict[str, object]:
    row = dict(base)
    status = progress.vacancy_status
    row.update(
        {
            "phase16_revision": PHASE16_REVISION,
            "phase15_vacancy_status": status,
            "phase15_result_digest": progress.result_digest,
            "phase15_evidence_digest": progress.evidence_digest,
            "title": evidence.title,
            "company_name": evidence.company_name,
            "verified_at": _datetime_text(progress.verified_at),
            "live_status": {"LIVE": "ACTIVE", "CLOSED": "CLOSED", "ARCHIVED": "ARCHIVED"}[status],
            "full_jd": evidence.description,
            "full_jd_source_kind": evidence.source_kind.value,
            "external_content_trust": "UNTRUSTED_EXTERNAL_JD",
            "area": evidence.area if evidence.area is not None else row.get("area"),
            "work_format": (
                evidence.work_format if evidence.work_format is not None else row.get("work_format")
            ),
            "published_at": (
                _datetime_text(evidence.published_at)
                if evidence.published_at is not None
                else row.get("published_at")
            ),
            "updated_at": (
                _datetime_text(evidence.updated_at)
                if evidence.updated_at is not None
                else row.get("updated_at")
            ),
            "sourcing_state": (
                "VERIFIED_LIVE_PENDING_GATES" if status == "LIVE" else f"SKIP_{status}"
            ),
            "handoff_state": (
                "VERIFIED_LIVE_PENDING_GATES" if status == "LIVE" else f"NORMALIZED_{status}"
            ),
        }
    )
    for key, expected in _REQUIRED_PENDING.items():
        if row.get(key) != expected:
            raise Phase16IntegrityError("Phase16 refuses a pre-existing downstream decision.")
    return row


def _hold_verify_row(base: dict[str, object]) -> dict[str, object]:
    row = dict(base)
    row.update(
        {
            "phase16_revision": PHASE16_REVISION,
            "phase15_vacancy_status": "HOLD_VERIFY",
            "phase15_result_digest": None,
            "phase15_evidence_digest": None,
            "verified_at": None,
            "live_status": "UNVERIFIED",
            "full_jd": None,
            "full_jd_source_kind": None,
            "external_content_trust": "NO_EXACT_JD",
            "sourcing_state": "HOLD_VERIFY",
            "handoff_state": "HOLD_VERIFY",
        }
    )
    return row


def _history_row(base: dict[str, object]) -> dict[str, object]:
    row = dict(base)
    row.update(
        {
            "phase16_revision": PHASE16_REVISION,
            "phase15_vacancy_status": "EXCLUDED_HISTORY",
            "phase15_result_digest": None,
            "phase15_evidence_digest": None,
            "full_jd": None,
            "full_jd_source_kind": None,
            "external_content_trust": "NO_EXACT_JD",
            "duplicate_check": "HISTORY",
            "sourcing_state": "HISTORY",
            "handoff_state": "HISTORY",
        }
    )
    return row


def _progress_result_digest(
    *, input_digest: str, vacancy_id: str, evidence_digest: str, vacancy_status: str, verified_at: str
) -> str:
    payload = json.dumps(
        {
            "input_digest": input_digest,
            "vacancy_id": vacancy_id,
            "evidence_digest": evidence_digest,
            "vacancy_status": vacancy_status,
            "verified_at": verified_at,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return _digest_bytes(payload)


def _write_verified_pair(
    output: Path, output_text: str, safe: Path, safe_text: str, report: Phase16SafeReport
) -> None:
    output_created = False
    safe_created = False
    try:
        _atomic_write(output, output_text)
        output_created = True
        _atomic_write(safe, safe_text)
        safe_created = True
        try:
            if _digest_bytes(output.read_bytes()) != report.output_digest:
                raise Phase16IntegrityError("Phase16 output read-back digest mismatch.")
            persisted = json.loads(safe.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise Phase16IntegrityError("Phase16 output read-back failed.") from exc
        if persisted != report.as_dict():
            raise Phase16IntegrityError("Phase16 safe report read-back mismatch.")
    except (Phase16InputError, Phase16IntegrityError):
        try:
            if output_created:
                output.unlink(missing_ok=True)
            if safe_created:
                safe.unlink(missing_ok=True)
        except OSError as cleanup_exc:
            raise Phase16IntegrityError("Phase16 partial-output cleanup failed.") from cleanup_exc
        raise


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        newline="\n",
        delete=False,
        dir=path.parent,
        prefix=f".{path.name}.",
    )
    temp_path = Path(handle.name)
    try:
        with handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if path.exists():
            raise Phase16IntegrityError("Phase16 output collision detected during atomic write.")
        temp_path.replace(path)
    except (OSError, Phase16IntegrityError) as exc:
        temp_path.unlink(missing_ok=True)
        if isinstance(exc, Phase16IntegrityError):
            raise
        raise Phase16InputError("Phase16 output could not be persisted.") from exc


def _reject_symlink_components(path: Path, label: str) -> None:
    candidate = path.expanduser()
    absolute = candidate if candidate.is_absolute() else Path.cwd() / candidate
    for component in (absolute, *absolute.parents):
        if component.is_symlink():
            raise Phase16InputError(f"{label} must not use a symlink path.")


def _new_output_path(path: Path, label: str) -> Path:
    candidate = path.expanduser()
    _reject_symlink_components(candidate, label)
    candidate = candidate.resolve(strict=False)
    if candidate.exists():
        raise Phase16InputError(f"{label} already exists; Phase16 outputs are immutable.")
    return candidate


def _existing_file(path: Path, label: str) -> Path:
    candidate = path.expanduser()
    _reject_symlink_components(candidate, label)
    candidate = candidate.resolve(strict=False)
    if not candidate.is_file():
        raise Phase16InputError(f"{label} does not exist as a regular file.")
    return candidate


def _deny_workspace_material(values: Sequence[Path]) -> None:
    workspace_raw = os.environ.get("GITHUB_WORKSPACE")
    if not workspace_raw:
        return
    workspace = Path(workspace_raw).expanduser().resolve(strict=False)
    for value in values:
        if _is_within(value, workspace):
            raise Phase16InputError("Phase16 local evidence/output must remain outside GITHUB_WORKSPACE.")


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.resolve(strict=False).relative_to(parent.resolve(strict=False))
    except ValueError:
        return False
    return True


def _open_read_only(path: Path) -> sqlite3.Connection:
    try:
        connection = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        raise Phase16InputError("Local evidence store could not be opened read-only.") from exc
    connection.row_factory = sqlite3.Row
    return connection


def _table_names(connection: sqlite3.Connection) -> set[str]:
    return {
        str(row[0])
        for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        if str(row[0]) != "sqlite_sequence"
    }


def _parse_datetime(value: object, label: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise Phase16IntegrityError(f"{label} must be a timezone-aware timestamp.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise Phase16IntegrityError(f"{label} is not a valid timestamp.") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise Phase16IntegrityError(f"{label} must be timezone-aware.")
    return parsed.astimezone(UTC)


def _datetime_text(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _digest_bytes(value: bytes) -> str:
    return "sha256:" + hashlib.sha256(value).hexdigest()


def _require_digest(value: object, label: str) -> str:
    if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
        raise Phase16IntegrityError(f"{label} must be a sha256 digest.")
    return value


def _validate_digest(value: str, label: str) -> None:
    if _SHA256.fullmatch(value) is None:
        raise Phase16InputError(f"{label} must be a sha256 digest.")


def _require_vacancy_id(value: object) -> str:
    if not isinstance(value, str) or _VACANCY_ID.fullmatch(value) is None:
        raise Phase16InputError("vacancy_id must be a canonical positive integer string.")
    return value


def _require_string(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise Phase16InputError("Phase15 config path value must be a non-empty string.")
    return value


def _non_negative_int(value: int, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise Phase16InputError(f"{label} must be a non-negative integer.")
    return value


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Materialize Phase15 terminal evidence into local sourcing v2.1 review input."
    )
    parser.add_argument("--phase15-config", type=Path, default=None)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--safe-report", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    if os.environ.get("GITHUB_ACTIONS", "").lower() == "true":
        print("Phase16 production export is denied inside GitHub Actions.", file=sys.stderr)
        return 2
    args = _build_parser().parse_args(argv)
    try:
        report = export_downstream_handoff(
            phase15_config_path=args.phase15_config,
            output_jsonl=args.output,
            safe_report_path=args.safe_report,
        )
    except (Phase16InputError, Phase16IntegrityError) as exc:
        print(f"Phase16 failed safely: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report.as_dict(), sort_keys=True))
    print(f"PHASE16_DOWNSTREAM_HANDOFF={args.output}")
    print(f"PHASE16_SAFE_REPORT={args.safe_report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
