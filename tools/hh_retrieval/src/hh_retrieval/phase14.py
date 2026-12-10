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
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from .runtime import is_allowed_hh_host

PHASE14_SCHEMA_VERSION = 1
PHASE14_INTEGRATION_REVISION = "phase14-sourcing-handoff-v1"
PHASE14_COMPLETENESS_CONTEXT = "MVP_BOUNDED_RETRIEVAL_ACCEPTED_WITH_KNOWN_LIMITATION"
PHASE14_SAFE_STATE = "PHASE14_SOURCING_HANDOFF_EXPORTED"

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_CANONICAL_VACANCY_ID = re.compile(r"^[1-9][0-9]*$")
_SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")
_ALLOWED_TRANSPORTS = frozenset({"transport_a", "transport_b", "manual_browser_html"})
_ALLOWED_PHASE10_STATUS = frozenset({"LIVE", "ARCHIVED", "CLOSED"})
_ALLOWED_PHASE10_SOURCE = frozenset({"AUTOMATED_HH_HTML", "MANUAL_EXACT_SOURCE"})
_REQUIRED_RETRIEVAL_TABLES = frozenset({"schema_meta", "snapshots", "observations"})
_REQUIRED_OBSERVATION_COLUMNS = frozenset(
    {
        "observation_id",
        "run_id",
        "query_id",
        "partition_id",
        "observed_at",
        "vacancy_id",
        "title",
        "company_name",
        "company_id",
        "area",
        "exact_url",
        "work_format",
        "salary",
        "published_at",
        "updated_at",
        "source_query_ids",
        "transport",
    }
)
_REQUIRED_SNAPSHOT_COLUMNS = frozenset(
    {
        "run_id",
        "query_id",
        "partition_id",
        "scope_revision",
        "query_fingerprint",
        "created_at",
    }
)
_REQUIRED_PHASE10_COLUMNS = frozenset(
    {
        "evidence_digest",
        "vacancy_id",
        "exact_url",
        "title",
        "company_name",
        "description",
        "retrieved_at",
        "vacancy_status",
        "source_kind",
        "area",
        "work_format",
        "published_at",
        "updated_at",
    }
)


class Phase14InputError(ValueError):
    """Raised when the sourcing handoff input is unsafe, ambiguous, or inconsistent."""


class Phase14IntegrityError(RuntimeError):
    """Raised when persisted retrieval/evidence state violates its accepted contract."""


@dataclass(frozen=True, slots=True)
class RetrievalLineage:
    run_id: str
    query_id: str
    partition_id: str
    scope_revision: str
    query_fingerprint: str
    observed_at: str
    source_query_ids: tuple[str, ...]
    transport: str

    def as_dict(self) -> dict[str, object]:
        return {
            "run_id": self.run_id,
            "query_id": self.query_id,
            "partition_id": self.partition_id,
            "scope_revision": self.scope_revision,
            "query_fingerprint": self.query_fingerprint,
            "observed_at": self.observed_at,
            "source_query_ids": list(self.source_query_ids),
            "transport": self.transport,
        }


@dataclass(frozen=True, slots=True)
class Phase14HandoffCandidate:
    source: str
    source_class: str
    vacancy_id: str
    company_name: str
    title: str
    exact_url: str
    retrieved_at: str
    verified_at: str | None
    live_status: str
    area: str
    work_format: str | None
    salary: str | None
    published_at: str | None
    updated_at: str | None
    full_jd: str | None
    full_jd_source_kind: str | None
    source_run_id: str
    retrieval_lineage: tuple[RetrievalLineage, ...]
    completeness_context: str
    geography_eligibility: str
    work_from_russia: str
    scope_eligibility: str
    eligibility: str
    fit: str
    duplicate_check: str
    cv_adaptation: str
    handoff_state: str

    def as_dict(self) -> dict[str, object]:
        return {
            "schema_version": PHASE14_SCHEMA_VERSION,
            "integration_revision": PHASE14_INTEGRATION_REVISION,
            "source": self.source,
            "source_class": self.source_class,
            "vacancy_id": self.vacancy_id,
            "company_name": self.company_name,
            "title": self.title,
            "exact_url": self.exact_url,
            "retrieved_at": self.retrieved_at,
            "verified_at": self.verified_at,
            "live_status": self.live_status,
            "area": self.area,
            "work_format": self.work_format,
            "salary": self.salary,
            "published_at": self.published_at,
            "updated_at": self.updated_at,
            "full_jd": self.full_jd,
            "full_jd_source_kind": self.full_jd_source_kind,
            "source_run_id": self.source_run_id,
            "retrieval_lineage": [item.as_dict() for item in self.retrieval_lineage],
            "completeness_context": self.completeness_context,
            "geography_eligibility": self.geography_eligibility,
            "work_from_russia": self.work_from_russia,
            "scope_eligibility": self.scope_eligibility,
            "eligibility": self.eligibility,
            "fit": self.fit,
            "duplicate_check": self.duplicate_check,
            "cv_adaptation": self.cv_adaptation,
            "handoff_state": self.handoff_state,
        }


@dataclass(frozen=True, slots=True)
class Phase14SafeReport:
    state: str
    integration_revision: str
    run_ref_digest: str
    completeness_context: str
    candidate_count: int
    active_count: int
    closed_count: int
    archived_count: int
    unverified_count: int
    full_jd_count: int
    output_digest: str
    pipeline_write_count: int = 0
    ready_write_count: int = 0
    network_requests_performed: int = 0

    def as_dict(self) -> dict[str, object]:
        return {
            "state": self.state,
            "integration_revision": self.integration_revision,
            "run_ref_digest": self.run_ref_digest,
            "completeness_context": self.completeness_context,
            "candidate_count": self.candidate_count,
            "active_count": self.active_count,
            "closed_count": self.closed_count,
            "archived_count": self.archived_count,
            "unverified_count": self.unverified_count,
            "full_jd_count": self.full_jd_count,
            "output_digest": self.output_digest,
            "pipeline_write_count": self.pipeline_write_count,
            "ready_write_count": self.ready_write_count,
            "network_requests_performed": self.network_requests_performed,
        }


@dataclass(frozen=True, slots=True)
class _ExactEvidence:
    vacancy_id: str
    exact_url: str
    title: str
    company_name: str
    description: str
    retrieved_at: str
    vacancy_status: str
    source_kind: str
    published_at: str | None


def build_handoff_candidates(
    *,
    retrieval_store_path: str | Path,
    run_id: str,
    phase10_store_path: str | Path | None = None,
) -> tuple[Phase14HandoffCandidate, ...]:
    """Read one explicit retrieval run and produce normalized, downstream-PENDING candidates."""
    _validate_safe_id(run_id, "run_id")
    retrieval_path = _validate_existing_store(retrieval_store_path, "retrieval store")
    with _open_read_only(retrieval_path) as connection:
        _validate_retrieval_store(connection)
        run_exists = connection.execute(
            "SELECT 1 FROM snapshots WHERE run_id = ? LIMIT 1", (run_id,)
        ).fetchone()
        if run_exists is None:
            raise Phase14InputError("The requested accepted run does not exist in the retrieval store.")
        rows = connection.execute(
            """
            SELECT
                o.observation_id, o.run_id, o.query_id, o.partition_id, o.observed_at,
                o.vacancy_id, o.title, o.company_name, o.company_id, o.area, o.exact_url,
                o.work_format, o.salary, o.published_at, o.updated_at, o.source_query_ids,
                o.transport, s.scope_revision, s.query_fingerprint
            FROM observations AS o
            JOIN snapshots AS s
              ON s.run_id = o.run_id
             AND s.query_id = o.query_id
             AND s.partition_id = o.partition_id
            WHERE o.run_id = ?
            ORDER BY CAST(o.vacancy_id AS INTEGER), o.observation_id DESC
            """,
            (run_id,),
        ).fetchall()
    if not rows:
        raise Phase14InputError("The requested accepted run contains no persisted observations.")

    exact_evidence = (
        {}
        if phase10_store_path is None
        else _load_latest_phase10_evidence(
            _validate_existing_store(phase10_store_path, "Phase 10 store")
        )
    )

    grouped: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        vacancy_id = _require_vacancy_id(row["vacancy_id"])
        grouped.setdefault(vacancy_id, []).append(row)

    candidates: list[Phase14HandoffCandidate] = []
    for vacancy_id in sorted(grouped, key=int):
        vacancy_rows = grouped[vacancy_id]
        _validate_observation_group(vacancy_rows)
        # Phase18's per-run current state is the last inserted observation for a
        # vacancy. The query above returns that durable observation first so the
        # normalized candidate and Phase18 current_fingerprint describe the same
        # content even if HH mutates a vacancy during a multi-partition run.
        current = vacancy_rows[0]
        lineage = tuple(_lineage_from_row(row) for row in vacancy_rows)
        evidence = exact_evidence.get(vacancy_id)
        if evidence is not None:
            _validate_evidence_for_candidate(evidence, vacancy_id=vacancy_id)
            if not _evidence_is_current_and_compatible(evidence, current):
                evidence = None
        candidates.append(_candidate_from_rows(current, lineage=lineage, evidence=evidence))
    return tuple(candidates)


def export_handoff(
    *,
    retrieval_store_path: str | Path,
    run_id: str,
    output_jsonl: str | Path,
    safe_report_path: str | Path,
    phase10_store_path: str | Path | None = None,
) -> Phase14SafeReport:
    """Export local normalized candidates and an identity-free aggregate report."""
    output = _validate_runtime_output(output_jsonl, "handoff output")
    report_path = _validate_runtime_output(safe_report_path, "safe report")
    if output == report_path:
        raise Phase14InputError("Handoff output and safe report must be different files.")
    if output.exists() or report_path.exists():
        raise Phase14InputError("Phase 14 export outputs are immutable and must not already exist.")

    candidates = build_handoff_candidates(
        retrieval_store_path=retrieval_store_path,
        run_id=run_id,
        phase10_store_path=phase10_store_path,
    )
    jsonl_text = "".join(
        json.dumps(candidate.as_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + "\n"
        for candidate in candidates
    )
    output_digest = _digest_bytes(jsonl_text.encode("utf-8"))
    report = Phase14SafeReport(
        state=PHASE14_SAFE_STATE,
        integration_revision=PHASE14_INTEGRATION_REVISION,
        run_ref_digest=_digest_bytes(run_id.encode("utf-8")),
        completeness_context=PHASE14_COMPLETENESS_CONTEXT,
        candidate_count=len(candidates),
        active_count=sum(candidate.live_status == "ACTIVE" for candidate in candidates),
        closed_count=sum(candidate.live_status == "CLOSED" for candidate in candidates),
        archived_count=sum(candidate.live_status == "ARCHIVED" for candidate in candidates),
        unverified_count=sum(candidate.live_status == "UNVERIFIED" for candidate in candidates),
        full_jd_count=sum(candidate.full_jd is not None for candidate in candidates),
        output_digest=output_digest,
    )
    report_text = json.dumps(report.as_dict(), ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    _write_verified_pair(
        output=output,
        output_text=jsonl_text,
        report_path=report_path,
        report_text=report_text,
        expected_candidate_count=len(candidates),
        expected_output_digest=output_digest,
        expected_report=report,
    )
    return report


def _candidate_from_rows(
    row: sqlite3.Row,
    *,
    lineage: tuple[RetrievalLineage, ...],
    evidence: _ExactEvidence | None,
) -> Phase14HandoffCandidate:
    vacancy_id = _require_vacancy_id(row["vacancy_id"])
    exact_url = _validate_exact_url(row["exact_url"], vacancy_id=vacancy_id)
    retrieved_at = _require_timestamp(row["observed_at"], "observed_at")
    published_at = _optional_timestamp(row["published_at"], "published_at")
    updated_at = _optional_timestamp(row["updated_at"], "updated_at")
    title = _require_text(row["title"], "title")
    company_name = _require_text(row["company_name"], "company_name")
    area = _require_text(row["area"], "area")
    work_format = _optional_text(row["work_format"], "work_format")
    salary = _optional_text(row["salary"], "salary")

    if evidence is None:
        live_status = "UNVERIFIED"
        verified_at = None
        full_jd = None
        full_jd_source_kind = None
        handoff_state = "NORMALIZED"
    else:
        if evidence.exact_url != exact_url:
            raise Phase14IntegrityError("Phase 10 exact evidence URL disagrees with retrieval identity.")
        live_status = {"LIVE": "ACTIVE", "CLOSED": "CLOSED", "ARCHIVED": "ARCHIVED"}[
            evidence.vacancy_status
        ]
        verified_at = evidence.retrieved_at
        full_jd = evidence.description
        full_jd_source_kind = evidence.source_kind
        handoff_state = (
            "VERIFIED_LIVE_PENDING_GATES"
            if live_status == "ACTIVE"
            else f"NORMALIZED_{live_status}"
        )

    return Phase14HandoffCandidate(
        source="HH",
        source_class="HH",
        vacancy_id=vacancy_id,
        company_name=company_name,
        title=title,
        exact_url=exact_url,
        retrieved_at=retrieved_at,
        verified_at=verified_at,
        live_status=live_status,
        area=area,
        work_format=work_format,
        salary=salary,
        published_at=published_at,
        updated_at=updated_at,
        full_jd=full_jd,
        full_jd_source_kind=full_jd_source_kind,
        source_run_id=_require_safe_id(row["run_id"], "row run_id"),
        retrieval_lineage=lineage,
        completeness_context=PHASE14_COMPLETENESS_CONTEXT,
        geography_eligibility="PENDING",
        work_from_russia="PENDING",
        scope_eligibility="PENDING",
        eligibility="PENDING",
        fit="PENDING",
        duplicate_check="PENDING_PIPELINE_HISTORY",
        cv_adaptation="PENDING",
        handoff_state=handoff_state,
    )


def _lineage_from_row(row: sqlite3.Row) -> RetrievalLineage:
    query_id = _require_safe_id(row["query_id"], "query_id")
    source_query_ids = _parse_source_query_ids(row["source_query_ids"])
    if source_query_ids != (query_id,):
        raise Phase14IntegrityError("Observation query lineage is inconsistent with Phase 5 contract.")
    query_fingerprint = _require_text(row["query_fingerprint"], "query_fingerprint")
    if _SHA256.fullmatch(query_fingerprint) is None:
        raise Phase14IntegrityError("Observation query fingerprint is not a sha256 digest.")
    transport = _require_text(row["transport"], "transport")
    if transport not in _ALLOWED_TRANSPORTS:
        raise Phase14IntegrityError("Observation transport is outside the accepted retrieval contract.")
    return RetrievalLineage(
        run_id=_require_safe_id(row["run_id"], "run_id"),
        query_id=query_id,
        partition_id=_require_safe_id(row["partition_id"], "partition_id"),
        scope_revision=_require_safe_id(row["scope_revision"], "scope_revision"),
        query_fingerprint=query_fingerprint,
        observed_at=_require_timestamp(row["observed_at"], "observed_at"),
        source_query_ids=source_query_ids,
        transport=transport,
    )


def _validate_observation_group(rows: Sequence[sqlite3.Row]) -> None:
    if not rows:
        raise Phase14IntegrityError("Vacancy observation group must not be empty.")
    for row in rows:
        _validate_observation_row(row)

    first = rows[0]
    vacancy_id = _require_vacancy_id(first["vacancy_id"])
    expected_url = _validate_exact_url(first["exact_url"], vacancy_id=vacancy_id)
    previous_observation_id = first["observation_id"]
    if not isinstance(previous_observation_id, int):
        raise Phase14IntegrityError("Observation durable order identity is invalid.")

    for row in rows[1:]:
        if _require_vacancy_id(row["vacancy_id"]) != vacancy_id:
            raise Phase14IntegrityError("Duplicate vacancy group contains mixed vacancy identities.")
        if _validate_exact_url(row["exact_url"], vacancy_id=vacancy_id) != expected_url:
            raise Phase14IntegrityError("Duplicate vacancy identity has conflicting canonical URLs.")
        observation_id = row["observation_id"]
        if not isinstance(observation_id, int) or observation_id >= previous_observation_id:
            raise Phase14IntegrityError(
                "Vacancy observation group is not newest-first by durable observation order."
            )
        previous_observation_id = observation_id

    # Mutable vacancy content may legitimately change while one multi-partition
    # retrieval is running. Phase18 already resolves that case by durable
    # observation order and fingerprints the latest observation. Phase14 keeps
    # all immutable lineage rows but must not reinterpret title/company/area/
    # work format/salary/publication/update drift as identity corruption.


def _validate_observation_row(row: sqlite3.Row) -> None:
    vacancy_id = _require_vacancy_id(row["vacancy_id"])
    _validate_exact_url(row["exact_url"], vacancy_id=vacancy_id)
    _lineage_from_row(row)
    _require_text(row["title"], "title")
    _require_text(row["company_name"], "company_name")
    _require_text(row["area"], "area")
    _optional_text(row["work_format"], "work_format")
    _optional_text(row["salary"], "salary")
    _optional_timestamp(row["published_at"], "published_at")
    _optional_timestamp(row["updated_at"], "updated_at")


def _load_latest_phase10_evidence(path: Path) -> dict[str, _ExactEvidence]:
    with _open_read_only(path) as connection:
        _validate_phase10_store(connection)
        rows = connection.execute(
            """
            SELECT * FROM full_jd_evidence
            ORDER BY CAST(vacancy_id AS INTEGER), retrieved_at DESC, evidence_digest DESC
            """
        ).fetchall()
    evidence_by_id: dict[str, _ExactEvidence] = {}
    for row in rows:
        vacancy_id = _require_vacancy_id(row["vacancy_id"])
        if vacancy_id in evidence_by_id:
            continue
        digest = _require_text(row["evidence_digest"], "evidence_digest")
        if _SHA256.fullmatch(digest) is None:
            raise Phase14IntegrityError("Phase 10 evidence digest is malformed.")
        exact_url = _validate_exact_url(row["exact_url"], vacancy_id=vacancy_id)
        status = _require_text(row["vacancy_status"], "vacancy_status")
        if status not in _ALLOWED_PHASE10_STATUS:
            raise Phase14IntegrityError("Phase 10 evidence contains an unsupported vacancy status.")
        source_kind = _require_text(row["source_kind"], "source_kind")
        if source_kind not in _ALLOWED_PHASE10_SOURCE:
            raise Phase14IntegrityError("Phase 10 evidence contains an unsupported source kind.")
        evidence_by_id[vacancy_id] = _ExactEvidence(
            vacancy_id=vacancy_id,
            exact_url=exact_url,
            title=_require_text(row["title"], "title"),
            company_name=_require_text(row["company_name"], "company_name"),
            description=_require_text(row["description"], "description"),
            retrieved_at=_require_timestamp(row["retrieved_at"], "retrieved_at"),
            vacancy_status=status,
            source_kind=source_kind,
            published_at=_optional_timestamp(row["published_at"], "published_at"),
        )
    return evidence_by_id


def _validate_evidence_for_candidate(evidence: _ExactEvidence, *, vacancy_id: str) -> None:
    if evidence.vacancy_id != vacancy_id:
        raise Phase14IntegrityError("Phase 10 exact evidence identity does not match candidate.")


def _evidence_is_current_and_compatible(evidence: _ExactEvidence, row: sqlite3.Row) -> bool:
    vacancy_id = _require_vacancy_id(row["vacancy_id"])
    exact_url = _validate_exact_url(row["exact_url"], vacancy_id=vacancy_id)
    if evidence.exact_url != exact_url:
        raise Phase14IntegrityError("Phase 10 exact evidence URL disagrees with retrieval identity.")
    observed_at = _timestamp_value(row["observed_at"], "observed_at")
    evidence_at = _timestamp_value(evidence.retrieved_at, "retrieved_at")
    if evidence_at < observed_at:
        return False
    if _normalized_public_text(evidence.title) != _normalized_public_text(
        _require_text(row["title"], "title")
    ):
        return False
    if _normalized_public_text(evidence.company_name) != _normalized_public_text(
        _require_text(row["company_name"], "company_name")
    ):
        return False
    retrieval_published_at = _optional_timestamp(row["published_at"], "published_at")
    if (
        evidence.published_at is not None
        and retrieval_published_at is not None
        and evidence.published_at != retrieval_published_at
    ):
        return False
    return True


def _normalized_public_text(value: str) -> str:
    return " ".join(value.split()).casefold()


def _validate_retrieval_store(connection: sqlite3.Connection) -> None:
    tables = _table_names(connection)
    if not _REQUIRED_RETRIEVAL_TABLES.issubset(tables):
        raise Phase14IntegrityError("Retrieval store is missing required Phase 5/9 tables.")
    row = connection.execute(
        "SELECT value FROM schema_meta WHERE key = 'schema_version'"
    ).fetchone()
    if row is None or str(row["value"]) != "1":
        raise Phase14IntegrityError("Retrieval store schema version is not accepted.")
    if not _REQUIRED_OBSERVATION_COLUMNS.issubset(_table_columns(connection, "observations")):
        raise Phase14IntegrityError("Retrieval observations schema is incomplete.")
    if not _REQUIRED_SNAPSHOT_COLUMNS.issubset(_table_columns(connection, "snapshots")):
        raise Phase14IntegrityError("Retrieval snapshots schema is incomplete.")


def _validate_phase10_store(connection: sqlite3.Connection) -> None:
    tables = _table_names(connection)
    if not {"phase10_meta", "full_jd_evidence"}.issubset(tables):
        raise Phase14IntegrityError("Phase 10 store is missing exact-evidence tables.")
    row = connection.execute(
        "SELECT value FROM phase10_meta WHERE key = 'schema_version'"
    ).fetchone()
    if row is None or str(row["value"]) != "1":
        raise Phase14IntegrityError("Phase 10 store schema version is not accepted.")
    if not _REQUIRED_PHASE10_COLUMNS.issubset(_table_columns(connection, "full_jd_evidence")):
        raise Phase14IntegrityError("Phase 10 exact-evidence schema is incomplete.")


def _table_names(connection: sqlite3.Connection) -> frozenset[str]:
    rows = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return frozenset(str(row["name"]) for row in rows)


def _table_columns(connection: sqlite3.Connection, table: str) -> frozenset[str]:
    rows = connection.execute(f"PRAGMA table_info({table})").fetchall()
    return frozenset(str(row["name"]) for row in rows)


def _validate_existing_store(value: str | Path, label: str) -> Path:
    path = Path(value)
    if path.is_symlink() or not path.is_file():
        raise Phase14InputError(f"{label} must be an existing regular non-symlink file.")
    return path.resolve()


def _open_read_only(path: Path) -> sqlite3.Connection:
    uri = path.as_uri() + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    return connection


def _validate_runtime_output(value: str | Path, label: str) -> Path:
    path = Path(value)
    if path.is_symlink():
        raise Phase14InputError(f"{label} must not be a symbolic link.")
    resolved_parent = path.parent.resolve()
    if ".runtime" not in resolved_parent.parts:
        raise Phase14InputError(f"{label} must be stored under a local .runtime directory.")
    if not resolved_parent.is_dir() or resolved_parent.is_symlink():
        raise Phase14InputError(f"{label} parent must be an existing regular directory.")
    return resolved_parent / path.name


def _validate_exact_url(value: object, *, vacancy_id: str) -> str:
    url = _require_text(value, "exact_url")
    parsed = urlparse(url)
    try:
        port = parsed.port
    except ValueError as exc:
        raise Phase14InputError("exact URL contains an invalid port.") from exc
    if (
        parsed.scheme.lower() != "https"
        or not is_allowed_hh_host(parsed.hostname or "")
        or parsed.username is not None
        or parsed.password is not None
        or port not in {None, 443}
        or parsed.path != f"/vacancy/{vacancy_id}"
        or parsed.query
        or parsed.fragment
        or parsed.params
    ):
        raise Phase14InputError("Candidate must have a canonical HH vacancy URL.")
    return url


def _parse_source_query_ids(value: object) -> tuple[str, ...]:
    text = _require_text(value, "source_query_ids")
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise Phase14IntegrityError("Observation source_query_ids is not valid JSON.") from exc
    if not isinstance(raw, list) or not raw:
        raise Phase14IntegrityError("Observation source_query_ids must be a non-empty list.")
    result: list[str] = []
    for item in raw:
        result.append(_require_safe_id(item, "source_query_id"))
    if len(result) != len(set(result)):
        raise Phase14IntegrityError("Observation source_query_ids contains duplicates.")
    return tuple(result)


def _require_vacancy_id(value: object) -> str:
    text = _require_text(value, "vacancy_id")
    if _CANONICAL_VACANCY_ID.fullmatch(text) is None:
        raise Phase14IntegrityError("Vacancy ID is not canonical numeric identity.")
    return text


def _validate_safe_id(value: object, label: str) -> None:
    _require_safe_id(value, label)


def _require_safe_id(value: object, label: str) -> str:
    text = _require_text(value, label)
    if _SAFE_ID.fullmatch(text) is None:
        raise Phase14InputError(f"{label} must be a short safe identifier.")
    return text


def _require_text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise Phase14IntegrityError(f"{label} must be non-empty text.")
    return value.strip()


def _optional_text(value: object, label: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise Phase14IntegrityError(f"{label} must be null or non-empty text.")
    return value.strip()


def _timestamp_value(value: object, label: str) -> datetime:
    text = _require_text(value, label)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise Phase14IntegrityError(f"{label} must be ISO-8601 timestamp evidence.") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise Phase14IntegrityError(f"{label} must be timezone-aware.")
    return parsed


def _require_timestamp(value: object, label: str) -> str:
    return _timestamp_value(value, label).isoformat()


def _optional_timestamp(value: object, label: str) -> str | None:
    if value is None:
        return None
    return _require_timestamp(value, label)


def _digest_bytes(value: bytes) -> str:
    return "sha256:" + hashlib.sha256(value).hexdigest()


def _write_verified_pair(
    *,
    output: Path,
    output_text: str,
    report_path: Path,
    report_text: str,
    expected_candidate_count: int,
    expected_output_digest: str,
    expected_report: Phase14SafeReport,
) -> None:
    output_temp: Path | None = None
    report_temp: Path | None = None
    output_published = False
    try:
        output_temp = _write_temp(output.parent, ".phase14-handoff-", output_text)
        report_temp = _write_temp(report_path.parent, ".phase14-safe-", report_text)
        read_output = output_temp.read_bytes()
        if _digest_bytes(read_output) != expected_output_digest:
            raise Phase14IntegrityError("Handoff read-back digest does not match the written payload.")
        lines = [line for line in read_output.decode("utf-8").splitlines() if line]
        if len(lines) != expected_candidate_count:
            raise Phase14IntegrityError("Handoff read-back candidate count drifted.")
        for line in lines:
            value = json.loads(line)
            if not isinstance(value, Mapping):
                raise Phase14IntegrityError("Handoff read-back contains a non-object record.")
        read_report = json.loads(report_temp.read_text(encoding="utf-8"))
        if read_report != expected_report.as_dict():
            raise Phase14IntegrityError("Safe-report read-back does not match expected aggregates.")
        os.replace(output_temp, output)
        output_published = True
        output_temp = None
        os.replace(report_temp, report_path)
        report_temp = None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise Phase14IntegrityError("Phase 14 durable export write/read-back failed.") from exc
    finally:
        for temp_path in (output_temp, report_temp):
            if temp_path is not None and temp_path.exists():
                temp_path.unlink()
        if output_published and not report_path.exists() and output.exists():
            output.unlink()


def _write_temp(directory: Path, prefix: str, content: str) -> Path:
    with tempfile.NamedTemporaryFile(
        mode="wb",
        dir=directory,
        prefix=prefix,
        suffix=".tmp",
        delete=False,
    ) as handle:
        handle.write(content.encode("utf-8"))
        handle.flush()
        os.fsync(handle.fileno())
        temp_path = Path(handle.name)
    try:
        os.chmod(temp_path, 0o600)
    except OSError:
        pass
    return temp_path


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hh-phase14-sourcing-handoff",
        description="Read-only local HH retrieval to sourcing v2.1 normalized handoff.",
    )
    parser.add_argument("--retrieval-store", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--phase10-store")
    parser.add_argument("--output-jsonl", required=True)
    parser.add_argument("--safe-report", required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        report = export_handoff(
            retrieval_store_path=args.retrieval_store,
            run_id=args.run_id,
            phase10_store_path=args.phase10_store,
            output_jsonl=args.output_jsonl,
            safe_report_path=args.safe_report,
        )
    except (Phase14InputError, Phase14IntegrityError, sqlite3.Error, OSError) as exc:
        print(f"PHASE14_SOURCING_HANDOFF_ERROR: {exc}", file=sys.stderr)
        return 3
    print(json.dumps(report.as_dict(), ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())