from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

from .bootstrap import SessionInputError, parse_session_input
from .contracts import FailureKind, SessionState
from .phase1 import validate_session_once
from .phase3 import MAX_INTER_REQUEST_DELAY_SECONDS, MIN_INTER_REQUEST_DELAY_SECONDS
from .phase10 import (
    ExactVacancyRequest,
    ExactVacancyStatus,
    FullJDEvidence,
    Phase10ExactFetcher,
    Phase10GroundTruthStore,
    Phase10InputError,
    Phase10StoreIntegrityError,
)
from .phase15_secret import (
    Phase15SecretError,
    default_phase15_home,
    unseal_session_secret,
)
from .runtime import LiveNetworkDenied, RuntimePolicy


PHASE15_SCHEMA_VERSION = 1
PHASE15_CONFIG_SCHEMA_VERSION = 1
PHASE15_REVISION = "phase15-self-hosted-live-verification-v1"
PHASE15_STATE_COMPLETE = "PHASE15_VERIFICATION_COMPLETE"
PHASE15_STATE_PARTIAL = "PHASE15_VERIFICATION_PARTIAL"
PHASE15_STATE_STOPPED = "PHASE15_VERIFICATION_STOPPED"
PHASE15_STATE_PREFLIGHT = "PHASE15_PREFLIGHT_PASS"
DEFAULT_REUSE_TTL_HOURS = 24.0
MAX_REUSE_TTL_HOURS = 168.0
_FUTURE_TOLERANCE = timedelta(minutes=5)
_SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")
_CANONICAL_ID = re.compile(r"^[1-9][0-9]*$")
_PHASE14_REVISION = "phase14-sourcing-handoff-v1"
_PHASE15_TABLES = frozenset({"phase15_meta", "verified_results"})
_CONFIG_KEYS = frozenset(
    {
        "schema_version",
        "handoff_path",
        "phase14_safe_report_path",
        "phase10_store_path",
        "progress_store_path",
        "session_secret_path",
        "safe_report_dir",
        "excluded_vacancy_ids",
        "expected_target_count",
        "inter_request_delay_seconds",
        "reuse_ttl_hours",
    }
)
_DOWNSTREAM_PENDING = {
    "geography_eligibility": "PENDING",
    "work_from_russia": "PENDING",
    "scope_eligibility": "PENDING",
    "eligibility": "PENDING",
    "fit": "PENDING",
    "duplicate_check": "PENDING_PIPELINE_HISTORY",
    "cv_adaptation": "PENDING",
}
_TERMINAL_STATUSES = frozenset(
    {ExactVacancyStatus.LIVE, ExactVacancyStatus.CLOSED, ExactVacancyStatus.ARCHIVED}
)


class Phase15InputError(ValueError):
    """Raised when Phase 15 local configuration/input is unsafe or inconsistent."""


class Phase15IntegrityError(RuntimeError):
    """Raised when persisted Phase 14/10/15 evidence violates its immutable contract."""


@dataclass(frozen=True, slots=True)
class Phase15Candidate:
    vacancy_id: str
    exact_url: str
    title: str
    company_name: str
    retrieved_at: datetime


@dataclass(frozen=True, slots=True)
class Phase15Config:
    handoff_path: Path
    phase14_safe_report_path: Path
    phase10_store_path: Path
    progress_store_path: Path
    session_secret_path: Path
    safe_report_dir: Path
    excluded_vacancy_ids: tuple[str, ...]
    expected_target_count: int
    inter_request_delay_seconds: float
    reuse_ttl: timedelta


@dataclass(frozen=True, slots=True)
class Phase15ProgressRecord:
    result_digest: str
    input_digest: str
    vacancy_id: str
    evidence_digest: str
    vacancy_status: str
    verified_at: datetime


@dataclass(frozen=True, slots=True)
class Phase15SafeReport:
    state: str
    revision: str
    input_digest: str
    input_candidate_count: int
    excluded_count: int
    target_count: int
    terminal_count: int
    live_count: int
    closed_count: int
    archived_count: int
    unresolved_count: int
    remaining_unattempted_count: int
    reused_count: int
    network_requests_performed: int
    session_state: str
    circuit_open: bool
    circuit_failure: str | None
    failure_counts: dict[str, int]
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
            "excluded_count": self.excluded_count,
            "target_count": self.target_count,
            "terminal_count": self.terminal_count,
            "live_count": self.live_count,
            "closed_count": self.closed_count,
            "archived_count": self.archived_count,
            "unresolved_count": self.unresolved_count,
            "remaining_unattempted_count": self.remaining_unattempted_count,
            "reused_count": self.reused_count,
            "network_requests_performed": self.network_requests_performed,
            "session_state": self.session_state,
            "circuit_open": self.circuit_open,
            "circuit_failure": self.circuit_failure,
            "failure_counts": dict(sorted(self.failure_counts.items())),
            "pipeline_write_count": self.pipeline_write_count,
            "ready_write_count": self.ready_write_count,
            "cv_fork_count": self.cv_fork_count,
            "cover_letter_count": self.cover_letter_count,
            "auto_apply_count": self.auto_apply_count,
        }


class Phase15ProgressStore:
    """Dedicated additive store binding terminal Phase 15 results to Phase 10 evidence."""

    def __init__(self, path: str | Path) -> None:
        self.path = _target_file_path(Path(path), "Phase 15 progress store")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            existing = {
                str(row["name"])
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
                if str(row["name"]) != "sqlite_sequence"
            }
            if existing and "phase15_meta" not in existing:
                raise Phase15IntegrityError(
                    "Phase 15 requires a dedicated progress store and refuses a foreign SQLite."
                )
            foreign = existing - _PHASE15_TABLES
            if foreign:
                raise Phase15IntegrityError(
                    "Phase 15 requires a dedicated progress store without foreign tables."
                )
            if "phase15_meta" not in existing:
                connection.execute(
                    "CREATE TABLE phase15_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
                )
                connection.execute(
                    "INSERT INTO phase15_meta(key, value) VALUES ('schema_version', ?)",
                    (str(PHASE15_SCHEMA_VERSION),),
                )
            else:
                row = connection.execute(
                    "SELECT value FROM phase15_meta WHERE key = 'schema_version'"
                ).fetchone()
                if row is None or row["value"] != str(PHASE15_SCHEMA_VERSION):
                    raise Phase15IntegrityError("Unsupported Phase 15 progress schema version.")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS verified_results (
                    result_digest TEXT PRIMARY KEY,
                    input_digest TEXT NOT NULL,
                    vacancy_id TEXT NOT NULL,
                    evidence_digest TEXT NOT NULL,
                    vacancy_status TEXT NOT NULL,
                    verified_at TEXT NOT NULL,
                    UNIQUE(input_digest, vacancy_id, evidence_digest)
                );
                CREATE INDEX IF NOT EXISTS verified_results_lookup
                ON verified_results(input_digest, vacancy_id, verified_at DESC);
                CREATE TRIGGER IF NOT EXISTS verified_results_immutable_update
                BEFORE UPDATE ON verified_results
                BEGIN
                    SELECT RAISE(ABORT, 'phase15 verified results are immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS verified_results_immutable_delete
                BEFORE DELETE ON verified_results
                BEGIN
                    SELECT RAISE(ABORT, 'phase15 verified results are immutable');
                END;
                """
            )

    def record(self, *, input_digest: str, evidence: FullJDEvidence) -> str:
        _validate_digest(input_digest, "input_digest")
        if evidence.vacancy_status not in _TERMINAL_STATUSES:
            raise Phase15InputError("Phase 15 progress may persist only terminal exact-source evidence.")
        verified_at = _datetime_text(evidence.retrieved_at)
        payload = json.dumps(
            {
                "input_digest": input_digest,
                "vacancy_id": evidence.vacancy_id,
                "evidence_digest": evidence.evidence_digest,
                "vacancy_status": evidence.vacancy_status.value,
                "verified_at": verified_at,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        result_digest = "sha256:" + hashlib.sha256(payload).hexdigest()
        values = (
            result_digest,
            input_digest,
            evidence.vacancy_id,
            evidence.evidence_digest,
            evidence.vacancy_status.value,
            verified_at,
        )
        with self._connect() as connection:
            existing = connection.execute(
                "SELECT * FROM verified_results WHERE result_digest = ?", (result_digest,)
            ).fetchone()
            if existing is not None:
                stored = tuple(existing[key] for key in existing.keys())
                if stored != values:
                    raise Phase15IntegrityError("Phase 15 progress digest collision detected.")
                return result_digest
            same_binding = connection.execute(
                """
                SELECT result_digest, vacancy_status, verified_at
                FROM verified_results
                WHERE input_digest = ? AND vacancy_id = ? AND evidence_digest = ?
                """,
                (input_digest, evidence.vacancy_id, evidence.evidence_digest),
            ).fetchone()
            if same_binding is not None:
                if (
                    same_binding["result_digest"] != result_digest
                    or same_binding["vacancy_status"] != evidence.vacancy_status.value
                    or same_binding["verified_at"] != verified_at
                ):
                    raise Phase15IntegrityError("Existing Phase 15 progress binding conflicts.")
                return str(same_binding["result_digest"])
            connection.execute(
                """
                INSERT INTO verified_results(
                    result_digest, input_digest, vacancy_id, evidence_digest,
                    vacancy_status, verified_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                values,
            )
        return result_digest

    def latest(self, *, input_digest: str, vacancy_id: str) -> Phase15ProgressRecord | None:
        _validate_digest(input_digest, "input_digest")
        _validate_vacancy_id(vacancy_id)
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT result_digest, input_digest, vacancy_id, evidence_digest,
                       vacancy_status, verified_at
                FROM verified_results
                WHERE input_digest = ? AND vacancy_id = ?
                ORDER BY verified_at DESC, result_digest DESC
                LIMIT 1
                """,
                (input_digest, vacancy_id),
            ).fetchone()
        if row is None:
            return None
        if row["vacancy_status"] not in {status.value for status in _TERMINAL_STATUSES}:
            raise Phase15IntegrityError("Stored Phase 15 progress contains a non-terminal status.")
        return Phase15ProgressRecord(
            result_digest=str(row["result_digest"]),
            input_digest=str(row["input_digest"]),
            vacancy_id=str(row["vacancy_id"]),
            evidence_digest=str(row["evidence_digest"]),
            vacancy_status=str(row["vacancy_status"]),
            verified_at=_parse_datetime(str(row["verified_at"]), "verified_at"),
        )


def default_config_path() -> Path:
    return default_phase15_home() / "config.json"


def load_config(path: str | Path | None = None) -> Phase15Config:
    config_path = _existing_file(
        default_config_path() if path is None else Path(path), "Phase 15 config"
    )
    try:
        payload = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise Phase15InputError("Phase 15 config is unreadable or malformed.") from exc
    if not isinstance(payload, Mapping):
        raise Phase15InputError("Phase 15 config must be a JSON object.")
    keys = set(payload)
    if keys != _CONFIG_KEYS:
        raise Phase15InputError("Phase 15 config keys do not match the accepted schema.")
    if payload["schema_version"] != PHASE15_CONFIG_SCHEMA_VERSION:
        raise Phase15InputError("Unsupported Phase 15 config schema version.")

    handoff = _existing_file(_path_value(payload["handoff_path"], "handoff_path"), "handoff")
    phase14_report = _existing_file(
        _path_value(payload["phase14_safe_report_path"], "phase14_safe_report_path"),
        "Phase 14 safe report",
    )
    phase10 = _existing_file(
        _path_value(payload["phase10_store_path"], "phase10_store_path"),
        "Phase 10 store",
    )
    session = _existing_file(
        _path_value(payload["session_secret_path"], "session_secret_path"),
        "Phase 15 session vault",
    )
    progress = _target_file_path(
        _path_value(payload["progress_store_path"], "progress_store_path"),
        "progress_store_path",
    )
    safe_report_dir = _target_directory_path(
        _path_value(payload["safe_report_dir"], "safe_report_dir"), "safe_report_dir"
    )

    excluded_raw = payload["excluded_vacancy_ids"]
    if not isinstance(excluded_raw, list):
        raise Phase15InputError("excluded_vacancy_ids must be a JSON array.")
    excluded = tuple(_require_vacancy_id(value) for value in excluded_raw)
    if len(set(excluded)) != len(excluded):
        raise Phase15InputError("excluded_vacancy_ids contains duplicates.")

    expected = payload["expected_target_count"]
    if isinstance(expected, bool) or not isinstance(expected, int) or expected < 0:
        raise Phase15InputError("expected_target_count must be a non-negative integer.")
    delay = _bounded_number(
        payload["inter_request_delay_seconds"],
        "inter_request_delay_seconds",
        minimum=MIN_INTER_REQUEST_DELAY_SECONDS,
        maximum=MAX_INTER_REQUEST_DELAY_SECONDS,
    )
    ttl_hours = _bounded_number(
        payload["reuse_ttl_hours"],
        "reuse_ttl_hours",
        minimum=0.000001,
        maximum=MAX_REUSE_TTL_HOURS,
    )

    workspace = os.environ.get("GITHUB_WORKSPACE")
    if workspace:
        workspace_path = Path(workspace).expanduser().resolve(strict=False)
        for candidate in (
            config_path,
            handoff,
            phase14_report,
            phase10,
            progress,
            session,
            safe_report_dir,
        ):
            if _is_within(candidate, workspace_path):
                raise Phase15InputError(
                    "Phase 15 live material must remain outside GITHUB_WORKSPACE."
                )

    return Phase15Config(
        handoff_path=handoff,
        phase14_safe_report_path=phase14_report,
        phase10_store_path=phase10,
        progress_store_path=progress,
        session_secret_path=session,
        safe_report_dir=safe_report_dir,
        excluded_vacancy_ids=excluded,
        expected_target_count=expected,
        inter_request_delay_seconds=delay,
        reuse_ttl=timedelta(hours=ttl_hours),
    )


def validate_phase14_input(
    *,
    handoff_path: str | Path,
    safe_report_path: str | Path,
) -> tuple[tuple[Phase15Candidate, ...], str]:
    handoff = _existing_file(Path(handoff_path), "Phase 14 handoff")
    report_path = _existing_file(Path(safe_report_path), "Phase 14 safe report")
    try:
        handoff_bytes = handoff.read_bytes()
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise Phase15InputError("Phase 14 input pair is unreadable or malformed.") from exc
    if not isinstance(report, Mapping):
        raise Phase15InputError("Phase 14 safe report must be a JSON object.")
    actual_digest = "sha256:" + hashlib.sha256(handoff_bytes).hexdigest()
    expected_digest = report.get("output_digest")
    if not isinstance(expected_digest, str) or _SHA256.fullmatch(expected_digest) is None:
        raise Phase15InputError("Phase 14 safe report output_digest is invalid.")
    if actual_digest != expected_digest:
        raise Phase15IntegrityError("Phase 14 handoff digest does not match the safe report.")
    for key in ("pipeline_write_count", "ready_write_count", "network_requests_performed"):
        if report.get(key) != 0:
            raise Phase15IntegrityError("Phase 14 safe report contains forbidden side effects.")
    try:
        text = handoff_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise Phase15InputError("Phase 14 handoff must be UTF-8 JSONL.") from exc

    candidates: list[Phase15Candidate] = []
    seen: set[str] = set()
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise Phase15InputError("Phase 14 handoff contains malformed JSONL.") from exc
        candidate = _candidate_from_phase14_row(row)
        if candidate.vacancy_id in seen:
            raise Phase15IntegrityError("Phase 14 handoff contains duplicate vacancy identities.")
        seen.add(candidate.vacancy_id)
        candidates.append(candidate)
    if not candidates:
        raise Phase15InputError("Phase 14 handoff contains no candidates.")
    candidate_count = report.get("candidate_count")
    if isinstance(candidate_count, bool) or not isinstance(candidate_count, int):
        raise Phase15InputError("Phase 14 safe report candidate_count is invalid.")
    if candidate_count != len(candidates):
        raise Phase15IntegrityError("Phase 14 candidate_count disagrees with the handoff payload.")
    return tuple(candidates), actual_digest


def select_targets(
    candidates: Sequence[Phase15Candidate],
    *,
    excluded_vacancy_ids: Sequence[str],
    expected_target_count: int,
) -> tuple[Phase15Candidate, ...]:
    by_id = {candidate.vacancy_id: candidate for candidate in candidates}
    excluded = tuple(_require_vacancy_id(value) for value in excluded_vacancy_ids)
    missing = sorted(set(excluded) - set(by_id), key=int)
    if missing:
        raise Phase15IntegrityError("Phase 15 exclusion set is not a subset of the input corpus.")
    excluded_set = set(excluded)
    targets = tuple(candidate for candidate in candidates if candidate.vacancy_id not in excluded_set)
    if len(targets) != expected_target_count:
        raise Phase15IntegrityError("Phase 15 target count does not match the accepted local config.")
    return targets


def verify_candidates(
    *,
    candidates: Sequence[Phase15Candidate],
    input_candidate_count: int,
    excluded_count: int,
    input_digest: str,
    phase10_store: Phase10GroundTruthStore,
    progress_store: Phase15ProgressStore,
    fetcher: object,
    reuse_ttl: timedelta,
    inter_request_delay_seconds: float,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    sleeper: Callable[[float], None] = time.sleep,
    initial_network_requests: int = 0,
    session_state: str = SessionState.READY.value,
) -> Phase15SafeReport:
    _validate_digest(input_digest, "input_digest")
    delay = _bounded_number(
        inter_request_delay_seconds,
        "inter_request_delay_seconds",
        minimum=MIN_INTER_REQUEST_DELAY_SECONDS,
        maximum=MAX_INTER_REQUEST_DELAY_SECONDS,
    )
    if reuse_ttl <= timedelta(0) or reuse_ttl > timedelta(hours=MAX_REUSE_TTL_HOURS):
        raise Phase15InputError("Phase 15 reuse TTL is outside the accepted bounds.")
    if input_candidate_count < len(candidates) or excluded_count < 0:
        raise Phase15InputError("Phase 15 aggregate input counts are inconsistent.")
    if input_candidate_count - excluded_count != len(candidates):
        raise Phase15InputError("Phase 15 target accounting is inconsistent.")

    live = closed = archived = unresolved = reused = 0
    network = int(initial_network_requests)
    failure_counts: dict[str, int] = {}
    processed = 0
    need_delay_before_network = False

    for candidate in candidates:
        now = _ensure_utc(clock())
        reusable = _load_reusable_evidence(
            candidate=candidate,
            input_digest=input_digest,
            phase10_store=phase10_store,
            progress_store=progress_store,
            now=now,
            reuse_ttl=reuse_ttl,
        )
        if reusable is not None:
            live, closed, archived = _count_terminal(
                reusable.vacancy_status,
                live=live,
                closed=closed,
                archived=archived,
            )
            reused += 1
            processed += 1
            continue

        if need_delay_before_network:
            sleeper(delay)
        outcome = fetcher.fetch(ExactVacancyRequest(candidate.vacancy_id, candidate.exact_url))
        need_delay_before_network = True
        attempts = getattr(outcome, "attempts", None)
        if isinstance(attempts, bool) or not isinstance(attempts, int) or attempts < 0:
            raise Phase15IntegrityError("Exact-source fetch returned an invalid attempt count.")
        network += attempts
        evidence = getattr(outcome, "evidence", None)
        failure = getattr(outcome, "failure", None)
        processed += 1

        if evidence is not None:
            if not isinstance(evidence, FullJDEvidence):
                raise Phase15IntegrityError("Exact-source fetch returned an invalid evidence object.")
            _validate_evidence_for_candidate(evidence, candidate=candidate, now=_ensure_utc(clock()))
            phase10_store.store_evidence(evidence)
            progress_store.record(input_digest=input_digest, evidence=evidence)
            live, closed, archived = _count_terminal(
                evidence.vacancy_status,
                live=live,
                closed=closed,
                archived=archived,
            )
        else:
            unresolved += 1
            failure_name = (
                failure.value if isinstance(failure, FailureKind) else FailureKind.PARSE_DRIFT.value
            )
            failure_counts[failure_name] = failure_counts.get(failure_name, 0) + 1

        circuit = getattr(fetcher, "circuit", None)
        if circuit is not None and bool(getattr(circuit, "is_open", False)):
            break

    terminal = live + closed + archived
    remaining = len(candidates) - processed
    circuit = getattr(fetcher, "circuit", None)
    circuit_open = bool(getattr(circuit, "is_open", False)) if circuit is not None else False
    circuit_failure_raw = getattr(circuit, "failure", None) if circuit is not None else None
    circuit_failure = (
        circuit_failure_raw.value
        if isinstance(circuit_failure_raw, FailureKind)
        else (str(circuit_failure_raw) if circuit_failure_raw is not None else None)
    )
    if circuit_open:
        state = PHASE15_STATE_STOPPED
    elif unresolved or remaining:
        state = PHASE15_STATE_PARTIAL
    else:
        state = PHASE15_STATE_COMPLETE
    return Phase15SafeReport(
        state=state,
        revision=PHASE15_REVISION,
        input_digest=input_digest,
        input_candidate_count=input_candidate_count,
        excluded_count=excluded_count,
        target_count=len(candidates),
        terminal_count=terminal,
        live_count=live,
        closed_count=closed,
        archived_count=archived,
        unresolved_count=unresolved,
        remaining_unattempted_count=remaining,
        reused_count=reused,
        network_requests_performed=network,
        session_state=session_state,
        circuit_open=circuit_open,
        circuit_failure=circuit_failure,
        failure_counts=failure_counts,
    )


def run_preflight(config: Phase15Config) -> Phase15SafeReport:
    candidates, input_digest = validate_phase14_input(
        handoff_path=config.handoff_path,
        safe_report_path=config.phase14_safe_report_path,
    )
    targets = select_targets(
        candidates,
        excluded_vacancy_ids=config.excluded_vacancy_ids,
        expected_target_count=config.expected_target_count,
    )
    Phase10GroundTruthStore(config.phase10_store_path)
    Phase15ProgressStore(config.progress_store_path)
    raw = unseal_session_secret(path=config.session_secret_path)
    try:
        parse_session_input(raw)
    finally:
        raw = ""
    return Phase15SafeReport(
        state=PHASE15_STATE_PREFLIGHT,
        revision=PHASE15_REVISION,
        input_digest=input_digest,
        input_candidate_count=len(candidates),
        excluded_count=len(config.excluded_vacancy_ids),
        target_count=len(targets),
        terminal_count=0,
        live_count=0,
        closed_count=0,
        archived_count=0,
        unresolved_count=0,
        remaining_unattempted_count=len(targets),
        reused_count=0,
        network_requests_performed=0,
        session_state="LOCAL_SESSION_PARSED",
        circuit_open=False,
        circuit_failure=None,
        failure_counts={},
    )


def run_live(config: Phase15Config, *, self_hosted_actions: bool, ack_platform_risk: bool) -> Phase15SafeReport:
    candidates, input_digest = validate_phase14_input(
        handoff_path=config.handoff_path,
        safe_report_path=config.phase14_safe_report_path,
    )
    targets = select_targets(
        candidates,
        excluded_vacancy_ids=config.excluded_vacancy_ids,
        expected_target_count=config.expected_target_count,
    )
    phase10_store = Phase10GroundTruthStore(config.phase10_store_path)
    progress_store = Phase15ProgressStore(config.progress_store_path)
    raw = unseal_session_secret(path=config.session_secret_path)
    try:
        material = parse_session_input(raw)
    finally:
        raw = ""
    policy = RuntimePolicy(
        execution_mode="self_hosted_actions" if self_hosted_actions else "local",
        live_hh_enabled=True,
        platform_risk_acknowledged=ack_platform_risk,
        self_hosted_actions_allowed=self_hosted_actions,
    )
    session_report = validate_session_once(material, policy=policy)
    if session_report.state is not SessionState.READY:
        failure_counts: dict[str, int] = {}
        if session_report.failure is not None:
            failure_counts[session_report.failure.value] = 1
        return Phase15SafeReport(
            state=PHASE15_STATE_STOPPED,
            revision=PHASE15_REVISION,
            input_digest=input_digest,
            input_candidate_count=len(candidates),
            excluded_count=len(config.excluded_vacancy_ids),
            target_count=len(targets),
            terminal_count=0,
            live_count=0,
            closed_count=0,
            archived_count=0,
            unresolved_count=0,
            remaining_unattempted_count=len(targets),
            reused_count=0,
            network_requests_performed=1,
            session_state=session_report.state.value,
            circuit_open=session_report.failure in {
                FailureKind.SESSION_EXPIRED,
                FailureKind.SESSION_INVALID,
                FailureKind.SESSION_CHALLENGED,
                FailureKind.RATE_LIMITED,
            },
            circuit_failure=session_report.failure.value if session_report.failure else None,
            failure_counts=failure_counts,
        )
    fetcher = Phase10ExactFetcher(
        material,
        policy=policy,
        retry_delay_seconds=config.inter_request_delay_seconds,
    )
    return verify_candidates(
        candidates=targets,
        input_candidate_count=len(candidates),
        excluded_count=len(config.excluded_vacancy_ids),
        input_digest=input_digest,
        phase10_store=phase10_store,
        progress_store=progress_store,
        fetcher=fetcher,
        reuse_ttl=config.reuse_ttl,
        inter_request_delay_seconds=config.inter_request_delay_seconds,
        initial_network_requests=1,
        session_state=session_report.state.value,
    )


def write_safe_report(config: Phase15Config, report: Phase15SafeReport) -> Path:
    directory = config.safe_report_dir
    directory.mkdir(parents=True, exist_ok=True)
    if directory.is_symlink():
        raise Phase15InputError("Phase 15 safe report directory must not be a symbolic link.")
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    path = directory / f"phase15-safe-{stamp}-{report.input_digest[7:15]}.json"
    text = json.dumps(report.as_dict(), ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=directory,
            prefix=".phase15-safe-",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temp_path = Path(handle.name)
            handle.write(text.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        if path.exists():
            raise Phase15IntegrityError("Phase 15 safe report path collision detected.")
        os.replace(temp_path, path)
        if path.read_bytes() != text.encode("utf-8"):
            raise Phase15IntegrityError("Phase 15 safe report read-back verification failed.")
    except OSError as exc:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise Phase15IntegrityError("Phase 15 safe report could not be written safely.") from exc
    return path


def _candidate_from_phase14_row(raw: object) -> Phase15Candidate:
    if not isinstance(raw, Mapping):
        raise Phase15InputError("Phase 14 handoff row must be a JSON object.")
    if raw.get("schema_version") != 1 or raw.get("integration_revision") != _PHASE14_REVISION:
        raise Phase15InputError("Phase 14 handoff row schema/revision is unsupported.")
    if raw.get("source") != "HH" or raw.get("source_class") != "HH":
        raise Phase15InputError("Phase 15 accepts only HH Phase 14 candidates.")
    if raw.get("live_status") != "UNVERIFIED" or raw.get("handoff_state") != "NORMALIZED":
        raise Phase15InputError("Phase 15 input must be NORMALIZED and UNVERIFIED.")
    if raw.get("verified_at") is not None or raw.get("full_jd") is not None:
        raise Phase15InputError("Phase 15 input unexpectedly contains exact/live evidence.")
    for key, expected in _DOWNSTREAM_PENDING.items():
        if raw.get(key) != expected:
            raise Phase15InputError("Phase 14 handoff contains a downstream decision.")
    vacancy_id = _require_vacancy_id(raw.get("vacancy_id"))
    exact_url = _require_exact_url(raw.get("exact_url"), vacancy_id=vacancy_id)
    title = _required_text(raw.get("title"), "title")
    company = _required_text(raw.get("company_name"), "company_name")
    retrieved_at = _parse_datetime(raw.get("retrieved_at"), "retrieved_at")
    return Phase15Candidate(
        vacancy_id=vacancy_id,
        exact_url=exact_url,
        title=title,
        company_name=company,
        retrieved_at=retrieved_at,
    )


def _load_reusable_evidence(
    *,
    candidate: Phase15Candidate,
    input_digest: str,
    phase10_store: Phase10GroundTruthStore,
    progress_store: Phase15ProgressStore,
    now: datetime,
    reuse_ttl: timedelta,
) -> FullJDEvidence | None:
    progress = progress_store.latest(input_digest=input_digest, vacancy_id=candidate.vacancy_id)
    if progress is None:
        return None
    evidence = phase10_store.evidence_by_digest(progress.evidence_digest)
    if evidence is None:
        raise Phase15IntegrityError("Phase 15 progress references missing Phase 10 evidence.")
    if evidence.vacancy_id != candidate.vacancy_id:
        raise Phase15IntegrityError("Phase 15 progress evidence identity is inconsistent.")
    if evidence.evidence_digest != progress.evidence_digest:
        raise Phase15IntegrityError("Phase 15 progress evidence digest is inconsistent.")
    if evidence.vacancy_status.value != progress.vacancy_status:
        raise Phase15IntegrityError("Phase 15 progress status disagrees with Phase 10 evidence.")
    _validate_evidence_for_candidate(evidence, candidate=candidate, now=now)
    age = now - evidence.retrieved_at.astimezone(UTC)
    if age < -_FUTURE_TOLERANCE:
        raise Phase15IntegrityError("Phase 10 evidence timestamp is implausibly in the future.")
    if age > reuse_ttl:
        return None
    return evidence


def _validate_evidence_for_candidate(
    evidence: FullJDEvidence,
    *,
    candidate: Phase15Candidate,
    now: datetime,
) -> None:
    if evidence.vacancy_status not in _TERMINAL_STATUSES:
        raise Phase15IntegrityError("Phase 15 received non-terminal exact-source evidence.")
    if evidence.vacancy_id != candidate.vacancy_id or evidence.exact_url != candidate.exact_url:
        raise Phase15IntegrityError("Phase 10 exact evidence identity disagrees with Phase 14.")
    # Title and employer display text are mutable HH metadata. Fresh exact-source evidence
    # is authoritative for those fields; Phase 15 binds integrity to canonical identity and time,
    # not to yesterday's search-card presentation text.
    evidence_time = evidence.retrieved_at.astimezone(UTC)
    if evidence_time < candidate.retrieved_at.astimezone(UTC):
        raise Phase15IntegrityError("Phase 10 exact evidence predates the Phase 14 observation.")
    if evidence_time > now.astimezone(UTC) + _FUTURE_TOLERANCE:
        raise Phase15IntegrityError("Phase 10 exact evidence timestamp is implausibly in the future.")


def _count_terminal(
    status: ExactVacancyStatus,
    *,
    live: int,
    closed: int,
    archived: int,
) -> tuple[int, int, int]:
    if status is ExactVacancyStatus.LIVE:
        live += 1
    elif status is ExactVacancyStatus.CLOSED:
        closed += 1
    elif status is ExactVacancyStatus.ARCHIVED:
        archived += 1
    else:
        raise Phase15IntegrityError("Unexpected non-terminal Phase 15 status.")
    return live, closed, archived


def _required_text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 2_000_000:
        raise Phase15InputError(f"Phase 14 {label} must be bounded non-empty text.")
    return value.strip()


def _require_vacancy_id(value: object) -> str:
    if not isinstance(value, str) or _CANONICAL_ID.fullmatch(value) is None:
        raise Phase15InputError("Vacancy ID must be a canonical positive decimal identity.")
    return value


def _validate_vacancy_id(value: str) -> None:
    _require_vacancy_id(value)


def _require_exact_url(value: object, *, vacancy_id: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 2_048:
        raise Phase15InputError("Phase 14 exact URL must be a bounded HH HTTPS URL.")
    parsed = urlparse(value)
    host = (parsed.hostname or "").lower()
    if parsed.scheme.lower() != "https" or not (host == "hh.ru" or host.endswith(".hh.ru")):
        raise Phase15InputError("Phase 14 exact URL must use an HH HTTPS host.")
    if host == "api.hh.ru" or parsed.username is not None or parsed.password is not None:
        raise Phase15InputError("Phase 14 exact URL violates the accepted host boundary.")
    try:
        port = parsed.port
    except ValueError as exc:
        raise Phase15InputError("Phase 14 exact URL has an invalid port.") from exc
    if port not in {None, 443} or parsed.query or parsed.fragment:
        raise Phase15InputError("Phase 14 exact URL contains disallowed URL components.")
    if parsed.path.rstrip("/") != f"/vacancy/{vacancy_id}":
        raise Phase15InputError("Phase 14 exact URL disagrees with vacancy identity.")
    return value


def _parse_datetime(value: object, label: str) -> datetime:
    if not isinstance(value, str):
        raise Phase15InputError(f"{label} must be an ISO datetime.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise Phase15InputError(f"{label} must be a valid ISO datetime.") from exc
    if parsed.tzinfo is None:
        raise Phase15InputError(f"{label} must be timezone-aware.")
    return parsed.astimezone(UTC)


def _datetime_text(value: datetime) -> str:
    return _ensure_utc(value).isoformat().replace("+00:00", "Z")


def _ensure_utc(value: datetime) -> datetime:
    if not isinstance(value, datetime):
        raise Phase15InputError("Phase 15 clock must return datetime values.")
    if value.tzinfo is None:
        raise Phase15InputError("Phase 15 datetimes must be timezone-aware.")
    return value.astimezone(UTC)


def _normalized_text(value: str) -> str:
    return " ".join(value.split()).casefold()


def _validate_digest(value: str, label: str) -> None:
    if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
        raise Phase15InputError(f"{label} must be a sha256 digest.")


def _bounded_number(value: object, label: str, *, minimum: float, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise Phase15InputError(f"{label} must be numeric.")
    number = float(value)
    if not math.isfinite(number) or number < minimum or number > maximum:
        raise Phase15InputError(f"{label} is outside the accepted bounds.")
    return number


def _path_value(value: object, label: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise Phase15InputError(f"{label} must be an absolute local path.")
    return Path(value).expanduser()


def _absolute_unresolved(path: Path, label: str) -> Path:
    expanded = path.expanduser()
    if not expanded.is_absolute():
        raise Phase15InputError(f"{label} must be an absolute local path.")
    return expanded


def _target_file_path(path: Path, label: str) -> Path:
    expanded = _absolute_unresolved(path, label)
    if expanded.is_symlink():
        raise Phase15InputError(f"{label} must not be a symbolic link.")
    if expanded.exists() and not expanded.is_file():
        raise Phase15InputError(f"{label} must be a regular file path.")
    return expanded.resolve(strict=False)


def _target_directory_path(path: Path, label: str) -> Path:
    expanded = _absolute_unresolved(path, label)
    if expanded.is_symlink():
        raise Phase15InputError(f"{label} must not be a symbolic link.")
    if expanded.exists() and not expanded.is_dir():
        raise Phase15InputError(f"{label} must be a directory path.")
    return expanded.resolve(strict=False)


def _existing_file(path: Path, label: str) -> Path:
    expanded = _absolute_unresolved(path, label)
    if expanded.is_symlink() or not expanded.is_file():
        raise Phase15InputError(f"{label} must be an existing regular non-symlink file.")
    return expanded.resolve(strict=True)


def _is_within(path: Path, root: Path) -> bool:
    resolved = path.resolve(strict=False)
    try:
        resolved.relative_to(root)
    except ValueError:
        return False
    return True


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hh-phase15-live-verify",
        description="Run bounded user-local Phase 15 exact/live HH verification.",
    )
    parser.add_argument("--config", help="Absolute local Phase 15 config path.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preflight", action="store_true", help="Run zero-network local preflight.")
    mode.add_argument("--live", action="store_true", help="Execute bounded live exact-source GETs.")
    parser.add_argument("--ack-platform-risk", action="store_true")
    parser.add_argument(
        "--self-hosted-actions",
        action="store_true",
        help="Assert the live process is orchestrated by the dedicated user-local Actions runner.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        config = load_config(args.config)
        if args.preflight:
            report = run_preflight(config)
        else:
            if not args.ack_platform_risk:
                raise Phase15InputError("Live Phase 15 requires explicit platform-risk acknowledgment.")
            report = run_live(
                config,
                self_hosted_actions=bool(args.self_hosted_actions),
                ack_platform_risk=bool(args.ack_platform_risk),
            )
        write_safe_report(config, report)
    except (
        Phase15InputError,
        Phase15IntegrityError,
        Phase15SecretError,
        SessionInputError,
        Phase10InputError,
        Phase10StoreIntegrityError,
        LiveNetworkDenied,
    ):
        print("PHASE15_ERROR: verification stopped safely; no sensitive diagnostic was emitted.", file=sys.stderr)
        return 2
    except Exception:
        print("PHASE15_UNEXPECTED_ERROR: verification failed safely.", file=sys.stderr)
        return 1

    print(json.dumps(report.as_dict(), ensure_ascii=False, sort_keys=True))
    return 0 if report.state in {PHASE15_STATE_PREFLIGHT, PHASE15_STATE_COMPLETE} else 3


if __name__ == "__main__":
    raise SystemExit(main())
