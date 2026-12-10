from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
from urllib.request import Request

from .bootstrap import SessionInputError, SessionMaterial, parse_session_input
from .contracts import FailureKind, FullJDRecord
from .phase1 import (
    DEFAULT_TIMEOUT_SECONDS,
    Phase1InputError,
    _build_validation_opener,
    _load_local_secret,
    _validate_timeout,
    _validated_material_host,
)
from .phase2 import INITIAL_STATE_ID, LOGIN_MARKERS, MAX_RAW_HTML_BYTES, STRONG_CHALLENGE_MARKERS
from .phase3 import (
    DEFAULT_INTER_REQUEST_DELAY_SECONDS,
    DEFAULT_TRANSIENT_RETRIES,
    MAX_TRANSIENT_RETRIES,
    TRANSIENT_HTTP_STATUSES,
    HTTPTransport,
    TransportACircuitBreaker,
    _build_session_headers,
    _validate_delay,
    _validate_retries,
)
from .runtime import LiveNetworkDenied, RuntimePolicy, is_allowed_hh_host


_PHASE10_SCHEMA_VERSION = 1
_MAX_MANUAL_JSON_BYTES = 4 * 1024 * 1024
_MAX_TITLE_CHARS = 1_000
_MAX_COMPANY_CHARS = 1_000
_MAX_DESCRIPTION_CHARS = 2_000_000
_MAX_OPTIONAL_TEXT_CHARS = 4_000
_CANONICAL_ID = re.compile(r"^[1-9][0-9]*$")
_SAFE_REASON_CODE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")
_HTML_TAG = re.compile(r"<[^>]+>")
_REASON_SECRET_MARKERS = ("hhtoken", "_xsrf", "cookie", "authorization", "bearer")
_CREDENTIAL_PATTERNS = (
    re.compile(r"(?i)cookie\s*:"),
    re.compile(r"(?i)authorization\s*:\s*bearer"),
    re.compile(r"(?i)hhtoken\s*[=:]"),
    re.compile(r"(?i)_xsrf\s*[=:]"),
)
_MANUAL_KEYS = frozenset(
    {
        "schema_version",
        "vacancy_id",
        "exact_url",
        "title",
        "company_name",
        "description",
        "vacancy_status",
        "area",
        "work_format",
        "published_at",
        "updated_at",
    }
)
_PHASE10_TABLES = frozenset({"phase10_meta", "full_jd_evidence", "ground_truth_judgments"})


class Phase10Error(RuntimeError):
    """Base error for Phase 10 exact-source ground-truth operations."""


class Phase10FetchError(Phase10Error):
    """Stable adapter error when exact evidence cannot be produced."""


class Phase10InputError(ValueError):
    """Raised for unsafe or malformed Phase 10 input."""


class Phase10StoreIntegrityError(Phase10Error):
    """Raised when immutable Phase 10 evidence state is inconsistent."""


class ExactVacancyStatus(str, Enum):
    LIVE = "LIVE"
    ARCHIVED = "ARCHIVED"
    CLOSED = "CLOSED"
    UNRESOLVED = "UNRESOLVED"


class ExactSourceKind(str, Enum):
    AUTOMATED_HH_HTML = "AUTOMATED_HH_HTML"
    MANUAL_EXACT_SOURCE = "MANUAL_EXACT_SOURCE"


class GroundTruthOrigin(str, Enum):
    CONTROL_ONLY = "CONTROL_ONLY"
    L0_REJECT = "L0_REJECT"
    L1_REJECT = "L1_REJECT"
    CAPABILITY_SAMPLE = "CAPABILITY_SAMPLE"


class GroundTruthLabel(str, Enum):
    RELEVANT = "RELEVANT"
    IRRELEVANT = "IRRELEVANT"
    UNCERTAIN = "UNCERTAIN"


class Phase10SafeState(str, Enum):
    EVIDENCE_READY = "PHASE10_EVIDENCE_READY"
    FETCH_FAILED = "PHASE10_FETCH_FAILED"
    JUDGMENT_RECORDED = "PHASE10_JUDGMENT_RECORDED"


@dataclass(frozen=True, slots=True)
class ExactVacancyRequest:
    vacancy_id: str
    exact_url: str

    def __post_init__(self) -> None:
        _validate_vacancy_id(self.vacancy_id)
        _validate_exact_url(self.exact_url, vacancy_id=self.vacancy_id)


@dataclass(frozen=True, slots=True)
class FullJDEvidence:
    vacancy_id: str
    exact_url: str
    title: str
    company_name: str
    description: str
    retrieved_at: datetime
    vacancy_status: ExactVacancyStatus
    source_kind: ExactSourceKind
    area: str | None = None
    work_format: str | None = None
    published_at: datetime | None = None
    updated_at: datetime | None = None

    def __post_init__(self) -> None:
        _validate_vacancy_id(self.vacancy_id)
        _validate_exact_url(self.exact_url, vacancy_id=self.vacancy_id)
        _validate_required_text(self.title, "title", max_chars=_MAX_TITLE_CHARS)
        _validate_required_text(self.company_name, "company_name", max_chars=_MAX_COMPANY_CHARS)
        _validate_required_text(self.description, "description", max_chars=_MAX_DESCRIPTION_CHARS)
        _validate_optional_text(self.area, "area")
        _validate_optional_text(self.work_format, "work_format")
        _datetime_to_text(self.retrieved_at)
        if self.published_at is not None:
            _datetime_to_text(self.published_at)
        if self.updated_at is not None:
            _datetime_to_text(self.updated_at)
        if self.vacancy_status is ExactVacancyStatus.UNRESOLVED:
            raise Phase10InputError("Unresolved state cannot be persisted as exact evidence.")

    @property
    def is_live(self) -> bool:
        return self.vacancy_status is ExactVacancyStatus.LIVE

    @property
    def evidence_digest(self) -> str:
        encoded = json.dumps(
            _evidence_payload(self),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return "sha256:" + hashlib.sha256(encoded).hexdigest()

    def as_full_jd_record(self) -> FullJDRecord:
        return FullJDRecord(
            vacancy_id=self.vacancy_id,
            exact_url=self.exact_url,
            title=self.title,
            company_name=self.company_name,
            description=self.description,
            retrieved_at=self.retrieved_at,
            is_live=self.is_live,
        )


@dataclass(frozen=True, slots=True)
class GroundTruthJudgment:
    vacancy_id: str
    evidence_digest: str
    origin: GroundTruthOrigin
    label: GroundTruthLabel
    reason_code: str
    adjudicated_at: datetime

    def __post_init__(self) -> None:
        _validate_vacancy_id(self.vacancy_id)
        _validate_digest(self.evidence_digest, "evidence_digest")
        _validate_reason_code(self.reason_code)
        _datetime_to_text(self.adjudicated_at)


@dataclass(frozen=True, slots=True)
class ExactFetchOutcome:
    evidence: FullJDEvidence | None
    failure: FailureKind | None
    attempts: int


@dataclass(frozen=True, slots=True)
class Phase10SafeReport:
    state: Phase10SafeState
    vacancy_ref_digest: str
    source_kind: str | None
    vacancy_status: str
    evidence_digest: str | None
    jd_char_count: int
    attempts: int | None
    failure: str | None
    circuit_open: bool
    circuit_failure: str | None
    judgment_origin: str | None = None
    judgment_label: str | None = None
    reason_code: str | None = None

    @property
    def passed(self) -> bool:
        return self.state in {
            Phase10SafeState.EVIDENCE_READY,
            Phase10SafeState.JUDGMENT_RECORDED,
        }

    def as_dict(self) -> dict[str, object]:
        return {
            "state": self.state.value,
            "vacancy_ref_digest": self.vacancy_ref_digest,
            "source_kind": self.source_kind,
            "vacancy_status": self.vacancy_status,
            "evidence_digest": self.evidence_digest,
            "jd_char_count": self.jd_char_count,
            "attempts": self.attempts,
            "failure": self.failure,
            "circuit_open": self.circuit_open,
            "circuit_failure": self.circuit_failure,
            "judgment_origin": self.judgment_origin,
            "judgment_label": self.judgment_label,
            "reason_code": self.reason_code,
        }


class _ExactHTMLParser(HTMLParser):
    """Capture canonical structured evidence while scanning protection only outside it."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.initial_state_parts: list[str] = []
        self.jsonld_parts: list[list[str]] = []
        self.outside_parts: list[str] = []
        self.initial_state_count = 0
        self._initial_depth = 0
        self._jsonld_depth = 0
        self._script_depth = 0
        self._current_jsonld: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lowered = tag.lower()
        attrs_map = {name.lower(): value for name, value in attrs}
        if self._initial_depth:
            self._initial_depth += 1
            return
        if self._jsonld_depth:
            self._jsonld_depth += 1
            return
        if self._script_depth:
            self._script_depth += 1
            return
        if lowered == "template" and attrs_map.get("id") == INITIAL_STATE_ID:
            self.initial_state_count += 1
            self._initial_depth = 1
            return
        if lowered == "script":
            if (attrs_map.get("type") or "").strip().lower() == "application/ld+json":
                self._jsonld_depth = 1
                self._current_jsonld = []
            else:
                self._script_depth = 1
            return
        self.outside_parts.append(lowered)
        for name, value in attrs:
            self.outside_parts.append(name)
            if value is not None:
                self.outside_parts.append(value)

    def handle_endtag(self, tag: str) -> None:
        if self._initial_depth:
            self._initial_depth -= 1
            return
        if self._jsonld_depth:
            self._jsonld_depth -= 1
            if self._jsonld_depth == 0 and self._current_jsonld is not None:
                self.jsonld_parts.append(self._current_jsonld)
                self._current_jsonld = None
            return
        if self._script_depth:
            self._script_depth -= 1
            return
        self.outside_parts.append(tag.lower())

    def handle_data(self, data: str) -> None:
        if self._initial_depth:
            self.initial_state_parts.append(data)
        elif self._jsonld_depth and self._current_jsonld is not None:
            self._current_jsonld.append(data)
        elif not self._script_depth:
            self.outside_parts.append(data)


class Phase10ExactFetcher:
    """Detailed user-local exact vacancy fetcher with Phase 3 circuit/retry semantics."""

    def __init__(
        self,
        material: SessionMaterial,
        *,
        policy: RuntimePolicy,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        retry_delay_seconds: float = DEFAULT_INTER_REQUEST_DELAY_SECONDS,
        transient_retries: int = DEFAULT_TRANSIENT_RETRIES,
        opener: HTTPTransport | None = None,
        sleeper: Callable[[float], None] = time.sleep,
        circuit: TransportACircuitBreaker | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        from .runtime import require_live_hh_allowed

        require_live_hh_allowed(policy)
        self._host = _validated_material_host(material.host)
        self._headers = dict(_build_session_headers(material))
        self._timeout = _validate_timeout(timeout_seconds)
        self._retry_delay = _validate_delay(retry_delay_seconds)
        self._transient_retries = _validate_retries(transient_retries)
        self._opener = opener if opener is not None else _build_validation_opener()
        self._sleeper = sleeper
        self._circuit = circuit if circuit is not None else TransportACircuitBreaker()
        self._clock = clock or (lambda: datetime.now(UTC))

    @property
    def circuit(self) -> TransportACircuitBreaker:
        return self._circuit

    def fetch(self, request: ExactVacancyRequest) -> ExactFetchOutcome:
        _validate_exact_url(
            request.exact_url,
            vacancy_id=request.vacancy_id,
            expected_host=self._host,
        )
        if self._circuit.is_open:
            return ExactFetchOutcome(None, FailureKind.CIRCUIT_OPEN, 0)

        max_attempts = self._transient_retries + 1
        for attempt in range(1, max_attempts + 1):
            http_request = Request(request.exact_url, headers=dict(self._headers), method="GET")
            try:
                response = self._opener.open(http_request, timeout=self._timeout)
            except HTTPError as exc:
                outcome = self._handle_http_error(exc, request=request, attempt=attempt)
                if outcome is None:
                    self._sleeper(self._retry_delay)
                    continue
                self._circuit.observe(outcome.failure)
                return outcome
            except (URLError, TimeoutError, OSError):
                if attempt < max_attempts:
                    self._sleeper(self._retry_delay)
                    continue
                return ExactFetchOutcome(None, FailureKind.TRANSPORT_HTTP_FAILED, attempt)

            should_retry = False
            try:
                try:
                    status = int(response.status)
                    final_url = str(response.geturl())
                    body, body_failure = _read_bounded_utf8(response)
                except (TimeoutError, OSError):
                    if attempt < max_attempts:
                        should_retry = True
                        status = 0
                        final_url = request.exact_url
                        body = None
                        body_failure = None
                    else:
                        return ExactFetchOutcome(None, FailureKind.TRANSPORT_HTTP_FAILED, attempt)
            finally:
                _close_quietly(response)
            if should_retry:
                self._sleeper(self._retry_delay)
                continue
            if body_failure is not None:
                self._circuit.observe(body_failure)
                return ExactFetchOutcome(None, body_failure, attempt)
            if status in TRANSIENT_HTTP_STATUSES:
                if attempt < max_attempts:
                    self._sleeper(self._retry_delay)
                    continue
                return ExactFetchOutcome(None, FailureKind.TRANSPORT_HTTP_FAILED, attempt)
            if status == 401:
                failure = FailureKind.SESSION_INVALID
                self._circuit.observe(failure)
                return ExactFetchOutcome(None, failure, attempt)
            if status == 403:
                failure = FailureKind.SESSION_CHALLENGED
                self._circuit.observe(failure)
                return ExactFetchOutcome(None, failure, attempt)
            if status == 429:
                failure = FailureKind.RATE_LIMITED
                self._circuit.observe(failure)
                return ExactFetchOutcome(None, failure, attempt)
            if not _same_exact_identity(final_url, request=request, expected_host=self._host):
                return ExactFetchOutcome(None, FailureKind.TRANSPORT_HTTP_FAILED, attempt)
            if status != 200:
                return ExactFetchOutcome(None, FailureKind.TRANSPORT_HTTP_FAILED, attempt)
            evidence, failure = _parse_exact_html(
                body or "",
                request=request,
                status_code=status,
                retrieved_at=_ensure_utc(self._clock()),
            )
            self._circuit.observe(failure)
            return ExactFetchOutcome(evidence, failure, attempt)
        raise AssertionError("bounded Phase 10 attempt loop exhausted")

    def _handle_http_error(
        self,
        exc: HTTPError,
        *,
        request: ExactVacancyRequest,
        attempt: int,
    ) -> ExactFetchOutcome | None:
        status = int(exc.code)
        if status in TRANSIENT_HTTP_STATUSES and attempt <= self._transient_retries:
            _close_quietly(exc)
            return None
        if 300 <= status < 400:
            location = exc.headers.get("Location") if exc.headers is not None else None
            final_url = str(exc.geturl())
            _close_quietly(exc)
            if location:
                redirect_url = urljoin(final_url, location)
                parsed = urlparse(redirect_url)
                if (
                    parsed.scheme.lower() == "https"
                    and (parsed.hostname or "").lower() == self._host
                    and (
                        parsed.path.startswith("/account/login")
                        or parsed.path.startswith("/account/signup")
                    )
                ):
                    return ExactFetchOutcome(None, FailureKind.SESSION_EXPIRED, attempt)
            return ExactFetchOutcome(None, FailureKind.TRANSPORT_HTTP_FAILED, attempt)
        if status == 401:
            _close_quietly(exc)
            return ExactFetchOutcome(None, FailureKind.SESSION_INVALID, attempt)
        if status == 403:
            _close_quietly(exc)
            return ExactFetchOutcome(None, FailureKind.SESSION_CHALLENGED, attempt)
        if status == 429:
            _close_quietly(exc)
            return ExactFetchOutcome(None, FailureKind.RATE_LIMITED, attempt)

        final_url = str(exc.geturl())
        try:
            try:
                body, body_failure = _read_bounded_utf8(exc)
            except (TimeoutError, OSError):
                return ExactFetchOutcome(None, FailureKind.TRANSPORT_HTTP_FAILED, attempt)
        finally:
            _close_quietly(exc)
        if body_failure is not None:
            return ExactFetchOutcome(None, body_failure, attempt)
        if status in {404, 410} and _same_exact_identity(
            final_url,
            request=request,
            expected_host=self._host,
        ):
            evidence, failure = _parse_exact_html(
                body or "",
                request=request,
                status_code=status,
                retrieved_at=_ensure_utc(self._clock()),
            )
            if evidence is not None and evidence.vacancy_status in {
                ExactVacancyStatus.ARCHIVED,
                ExactVacancyStatus.CLOSED,
            }:
                return ExactFetchOutcome(evidence, None, attempt)
            if failure in {FailureKind.SESSION_EXPIRED, FailureKind.SESSION_CHALLENGED}:
                return ExactFetchOutcome(None, failure, attempt)
        return ExactFetchOutcome(None, FailureKind.TRANSPORT_HTTP_FAILED, attempt)


class Phase10FullJDFetcher:
    """Adapter satisfying the repository FullJDFetcher protocol."""

    def __init__(self, detailed_fetcher: Phase10ExactFetcher) -> None:
        self._detailed_fetcher = detailed_fetcher

    def fetch(self, vacancy_id: str, exact_url: str) -> FullJDRecord:
        outcome = self._detailed_fetcher.fetch(ExactVacancyRequest(vacancy_id, exact_url))
        if outcome.evidence is None:
            failure = outcome.failure.value if outcome.failure is not None else "UNRESOLVED"
            raise Phase10FetchError(f"Exact JD fetch did not produce evidence: {failure}.")
        return outcome.evidence.as_full_jd_record()


class Phase10GroundTruthStore:
    """Dedicated additive Phase 10 store; pre-existing foreign DBs are rejected."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        _validate_store_path(self.path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            existing_tables = {
                str(row["name"])
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
                if str(row["name"]) != "sqlite_sequence"
            }
            if existing_tables and "phase10_meta" not in existing_tables:
                raise Phase10StoreIntegrityError(
                    "Phase 10 requires a dedicated store and refuses an existing foreign database."
                )
            foreign_tables = existing_tables - _PHASE10_TABLES
            if foreign_tables:
                raise Phase10StoreIntegrityError(
                    "Phase 10 requires a dedicated store without foreign application tables."
                )

            if "phase10_meta" not in existing_tables:
                connection.execute(
                    """
                    CREATE TABLE phase10_meta (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL
                    )
                    """
                )
                connection.execute(
                    "INSERT INTO phase10_meta(key, value) VALUES ('schema_version', ?)",
                    (str(_PHASE10_SCHEMA_VERSION),),
                )
            else:
                row = connection.execute(
                    "SELECT value FROM phase10_meta WHERE key = 'schema_version'"
                ).fetchone()
                if row is None or row["value"] != str(_PHASE10_SCHEMA_VERSION):
                    raise Phase10StoreIntegrityError(
                        "Unsupported Phase 10 store schema version."
                    )

            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS full_jd_evidence (
                    evidence_digest TEXT PRIMARY KEY,
                    vacancy_id TEXT NOT NULL,
                    exact_url TEXT NOT NULL,
                    title TEXT NOT NULL,
                    company_name TEXT NOT NULL,
                    description TEXT NOT NULL,
                    retrieved_at TEXT NOT NULL,
                    vacancy_status TEXT NOT NULL,
                    source_kind TEXT NOT NULL,
                    area TEXT,
                    work_format TEXT,
                    published_at TEXT,
                    updated_at TEXT
                );
                CREATE INDEX IF NOT EXISTS full_jd_evidence_vacancy_time
                ON full_jd_evidence(vacancy_id, retrieved_at DESC);
                CREATE TABLE IF NOT EXISTS ground_truth_judgments (
                    judgment_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    vacancy_id TEXT NOT NULL,
                    evidence_digest TEXT NOT NULL,
                    origin TEXT NOT NULL,
                    label TEXT NOT NULL,
                    reason_code TEXT NOT NULL,
                    adjudicated_at TEXT NOT NULL,
                    UNIQUE(vacancy_id, evidence_digest, origin),
                    FOREIGN KEY(evidence_digest) REFERENCES full_jd_evidence(evidence_digest)
                );
                CREATE TRIGGER IF NOT EXISTS full_jd_evidence_immutable_update
                BEFORE UPDATE ON full_jd_evidence
                BEGIN
                    SELECT RAISE(ABORT, 'full JD evidence is immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS full_jd_evidence_immutable_delete
                BEFORE DELETE ON full_jd_evidence
                BEGIN
                    SELECT RAISE(ABORT, 'full JD evidence is immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS ground_truth_judgments_immutable_update
                BEFORE UPDATE ON ground_truth_judgments
                BEGIN
                    SELECT RAISE(ABORT, 'ground truth judgments are immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS ground_truth_judgments_immutable_delete
                BEFORE DELETE ON ground_truth_judgments
                BEGIN
                    SELECT RAISE(ABORT, 'ground truth judgments are immutable');
                END;
                """
            )

    def store_evidence(self, evidence: FullJDEvidence) -> str:
        digest = evidence.evidence_digest
        values = _evidence_db_values(evidence)
        with self._connect() as connection:
            existing = connection.execute(
                "SELECT * FROM full_jd_evidence WHERE evidence_digest = ?",
                (digest,),
            ).fetchone()
            if existing is not None:
                if _row_evidence_values(existing) != values:
                    raise Phase10StoreIntegrityError(
                        "Evidence digest collision or immutable evidence mismatch."
                    )
                return digest
            connection.execute(
                """
                INSERT INTO full_jd_evidence(
                    evidence_digest, vacancy_id, exact_url, title, company_name,
                    description, retrieved_at, vacancy_status, source_kind, area,
                    work_format, published_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (digest, *values),
            )
        return digest

    def latest_evidence(self, vacancy_id: str) -> FullJDEvidence | None:
        _validate_vacancy_id(vacancy_id)
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM full_jd_evidence
                WHERE vacancy_id = ?
                ORDER BY retrieved_at DESC, evidence_digest DESC
                LIMIT 1
                """,
                (vacancy_id,),
            ).fetchone()
        return None if row is None else _evidence_from_row(row)

    def evidence_by_digest(self, evidence_digest: str) -> FullJDEvidence | None:
        _validate_digest(evidence_digest, "evidence_digest")
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM full_jd_evidence WHERE evidence_digest = ?",
                (evidence_digest,),
            ).fetchone()
        return None if row is None else _evidence_from_row(row)

    def record_judgment(self, judgment: GroundTruthJudgment) -> None:
        with self._connect() as connection:
            evidence = connection.execute(
                "SELECT vacancy_id FROM full_jd_evidence WHERE evidence_digest = ?",
                (judgment.evidence_digest,),
            ).fetchone()
            if evidence is None or evidence["vacancy_id"] != judgment.vacancy_id:
                raise Phase10StoreIntegrityError(
                    "Ground-truth judgment evidence digest does not match vacancy evidence."
                )
            existing = connection.execute(
                """
                SELECT label, reason_code, adjudicated_at
                FROM ground_truth_judgments
                WHERE vacancy_id = ? AND evidence_digest = ? AND origin = ?
                """,
                (
                    judgment.vacancy_id,
                    judgment.evidence_digest,
                    judgment.origin.value,
                ),
            ).fetchone()
            adjudicated = _datetime_to_text(judgment.adjudicated_at)
            if existing is not None:
                if (
                    existing["label"] != judgment.label.value
                    or existing["reason_code"] != judgment.reason_code
                    or existing["adjudicated_at"] != adjudicated
                ):
                    raise Phase10StoreIntegrityError(
                        "Existing ground-truth judgment cannot be laundered under the same origin/evidence."
                    )
                return
            connection.execute(
                """
                INSERT INTO ground_truth_judgments(
                    vacancy_id, evidence_digest, origin, label, reason_code, adjudicated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    judgment.vacancy_id,
                    judgment.evidence_digest,
                    judgment.origin.value,
                    judgment.label.value,
                    judgment.reason_code,
                    adjudicated,
                ),
            )

    def judgments(self, vacancy_id: str) -> tuple[GroundTruthJudgment, ...]:
        _validate_vacancy_id(vacancy_id)
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT vacancy_id, evidence_digest, origin, label, reason_code, adjudicated_at
                FROM ground_truth_judgments
                WHERE vacancy_id = ?
                ORDER BY judgment_id
                """,
                (vacancy_id,),
            ).fetchall()
        return tuple(
            GroundTruthJudgment(
                vacancy_id=row["vacancy_id"],
                evidence_digest=row["evidence_digest"],
                origin=GroundTruthOrigin(row["origin"]),
                label=GroundTruthLabel(row["label"]),
                reason_code=row["reason_code"],
                adjudicated_at=_datetime_from_text(row["adjudicated_at"]),
            )
            for row in rows
        )


def fetch_and_store_evidence(
    *,
    fetcher: Phase10ExactFetcher,
    request: ExactVacancyRequest,
    store: Phase10GroundTruthStore,
) -> Phase10SafeReport:
    outcome = fetcher.fetch(request)
    if outcome.evidence is None:
        return Phase10SafeReport(
            state=Phase10SafeState.FETCH_FAILED,
            vacancy_ref_digest=_vacancy_ref_digest(request.vacancy_id),
            source_kind=None,
            vacancy_status=ExactVacancyStatus.UNRESOLVED.value,
            evidence_digest=None,
            jd_char_count=0,
            attempts=outcome.attempts,
            failure=(
                outcome.failure.value if outcome.failure is not None else FailureKind.PARSE_DRIFT.value
            ),
            circuit_open=fetcher.circuit.is_open,
            circuit_failure=(fetcher.circuit.failure.value if fetcher.circuit.failure else None),
        )
    digest = store.store_evidence(outcome.evidence)
    return Phase10SafeReport(
        state=Phase10SafeState.EVIDENCE_READY,
        vacancy_ref_digest=_vacancy_ref_digest(outcome.evidence.vacancy_id),
        source_kind=outcome.evidence.source_kind.value,
        vacancy_status=outcome.evidence.vacancy_status.value,
        evidence_digest=digest,
        jd_char_count=len(outcome.evidence.description),
        attempts=outcome.attempts,
        failure=None,
        circuit_open=fetcher.circuit.is_open,
        circuit_failure=(fetcher.circuit.failure.value if fetcher.circuit.failure else None),
    )


def build_manual_evidence(
    payload: Mapping[str, object],
    *,
    reviewed_at: datetime,
    ack_exact_source_reviewed: bool,
) -> FullJDEvidence:
    if not ack_exact_source_reviewed:
        raise Phase10InputError("Manual fallback requires explicit exact-source review acknowledgment.")
    if not isinstance(payload, Mapping):
        raise Phase10InputError("Manual evidence payload must be an object.")
    keys = set(payload)
    missing = _MANUAL_KEYS - keys
    extra = keys - _MANUAL_KEYS
    if missing:
        raise Phase10InputError("Manual evidence payload is missing required fields.")
    if extra:
        raise Phase10InputError("Manual evidence payload contains an unexpected field.")
    if payload["schema_version"] != 1:
        raise Phase10InputError("Unsupported manual evidence schema version.")

    vacancy_id = _require_string(payload["vacancy_id"], "vacancy_id", max_chars=128)
    exact_url = _require_string(payload["exact_url"], "exact_url", max_chars=2_048)
    title = _require_string(payload["title"], "title", max_chars=_MAX_TITLE_CHARS)
    company = _require_string(
        payload["company_name"], "company_name", max_chars=_MAX_COMPANY_CHARS
    )
    description = _require_string(
        payload["description"], "description", max_chars=_MAX_DESCRIPTION_CHARS
    )
    for value in (vacancy_id, exact_url, title, company, description):
        _reject_credential_like(value)
    _validate_vacancy_id(vacancy_id)
    _validate_exact_url(exact_url, vacancy_id=vacancy_id)
    try:
        status = ExactVacancyStatus(str(payload["vacancy_status"]))
    except ValueError as exc:
        raise Phase10InputError("Manual vacancy_status is not supported.") from exc
    if status is ExactVacancyStatus.UNRESOLVED:
        raise Phase10InputError("Manual exact-source evidence cannot persist UNRESOLVED status.")
    area = _manual_optional_string(payload["area"], "area")
    work_format = _manual_optional_string(payload["work_format"], "work_format")
    published_at = _manual_optional_datetime(payload["published_at"], "published_at")
    updated_at = _manual_optional_datetime(payload["updated_at"], "updated_at")
    for value in (area, work_format):
        if value is not None:
            _reject_credential_like(value)
    return FullJDEvidence(
        vacancy_id=vacancy_id,
        exact_url=exact_url,
        title=title,
        company_name=company,
        description=description,
        retrieved_at=_ensure_utc(reviewed_at),
        vacancy_status=status,
        source_kind=ExactSourceKind.MANUAL_EXACT_SOURCE,
        area=area,
        work_format=work_format,
        published_at=published_at,
        updated_at=updated_at,
    )


def record_ground_truth_judgment(
    *,
    store: Phase10GroundTruthStore,
    vacancy_id: str,
    evidence_digest: str,
    origin: GroundTruthOrigin,
    label: GroundTruthLabel,
    reason_code: str,
    adjudicated_at: datetime,
) -> Phase10SafeReport:
    judgment = GroundTruthJudgment(
        vacancy_id=vacancy_id,
        evidence_digest=evidence_digest,
        origin=origin,
        label=label,
        reason_code=reason_code,
        adjudicated_at=_ensure_utc(adjudicated_at),
    )
    evidence = store.evidence_by_digest(evidence_digest)
    if evidence is None or evidence.vacancy_id != vacancy_id:
        raise Phase10StoreIntegrityError(
            "Ground-truth judgment evidence digest does not match vacancy evidence."
        )
    store.record_judgment(judgment)
    return Phase10SafeReport(
        state=Phase10SafeState.JUDGMENT_RECORDED,
        vacancy_ref_digest=_vacancy_ref_digest(vacancy_id),
        source_kind=evidence.source_kind.value,
        vacancy_status=evidence.vacancy_status.value,
        evidence_digest=evidence_digest,
        jd_char_count=len(evidence.description),
        attempts=None,
        failure=None,
        circuit_open=False,
        circuit_failure=None,
        judgment_origin=origin.value,
        judgment_label=label.value,
        reason_code=reason_code,
    )


def write_safe_report(path: str | Path, report: Phase10SafeReport) -> None:
    output = Path(path)
    if output.is_symlink():
        raise Phase10InputError("Safe report output must not be a symbolic link.")
    if output.exists():
        raise Phase10InputError("Refusing to overwrite an existing Phase 10 safe report.")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(report.as_dict(), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _parse_exact_html(
    document: str,
    *,
    request: ExactVacancyRequest,
    status_code: int,
    retrieved_at: datetime,
) -> tuple[FullJDEvidence | None, FailureKind | None]:
    parser = _ExactHTMLParser()
    try:
        parser.feed(document)
        parser.close()
    except Exception:
        return None, FailureKind.PARSE_DRIFT

    outside = " ".join(parser.outside_parts).lower()
    if any(marker in outside for marker in STRONG_CHALLENGE_MARKERS):
        return None, FailureKind.SESSION_CHALLENGED
    if any(marker in outside for marker in LOGIN_MARKERS):
        return None, FailureKind.SESSION_EXPIRED

    structured: list[FullJDEvidence] = []
    if parser.initial_state_count == 1 and parser.initial_state_parts:
        try:
            state = json.loads(
                "".join(parser.initial_state_parts).strip(),
                parse_constant=_reject_json_constant,
            )
        except (json.JSONDecodeError, TypeError, ValueError, RecursionError):
            return None, FailureKind.PARSE_DRIFT
        if not isinstance(state, Mapping):
            return None, FailureKind.PARSE_DRIFT
        try:
            structured = _distinct_evidence(
                _structured_candidates(state, request=request, retrieved_at=retrieved_at)
            )
        except RecursionError:
            return None, FailureKind.PARSE_DRIFT
        if len(structured) > 1:
            return None, FailureKind.PARSE_DRIFT
    elif parser.initial_state_count > 1:
        return None, FailureKind.PARSE_DRIFT

    jsonld: list[FullJDEvidence] = []
    for parts in parser.jsonld_parts:
        text = "".join(parts).strip()
        if not text:
            continue
        try:
            raw = json.loads(text, parse_constant=_reject_json_constant)
        except (json.JSONDecodeError, TypeError, ValueError, RecursionError):
            continue
        try:
            jsonld.extend(
                _jsonld_candidates(raw, request=request, retrieved_at=retrieved_at)
            )
        except RecursionError:
            return None, FailureKind.PARSE_DRIFT
    jsonld = _distinct_evidence(jsonld)
    if len(jsonld) > 1:
        return None, FailureKind.PARSE_DRIFT

    if structured and jsonld and not _compatible_exact_evidence(structured[0], jsonld[0]):
        return None, FailureKind.PARSE_DRIFT

    if structured:
        evidence = structured[0]
        if status_code in {404, 410} and evidence.vacancy_status is ExactVacancyStatus.LIVE:
            return None, FailureKind.TRANSPORT_HTTP_FAILED
        return evidence, None
    if jsonld:
        if status_code != 200:
            return None, FailureKind.TRANSPORT_HTTP_FAILED
        return jsonld[0], None
    return None, FailureKind.PARSE_DRIFT


def _structured_candidates(
    node: object,
    *,
    request: ExactVacancyRequest,
    retrieved_at: datetime,
) -> list[FullJDEvidence]:
    candidates: list[FullJDEvidence] = []

    def visit(value: object) -> None:
        if isinstance(value, Mapping):
            candidate = _structured_candidate(value, request=request, retrieved_at=retrieved_at)
            if candidate is not None:
                candidates.append(candidate)
            for child in value.values():
                visit(child)
        elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
            for child in value:
                visit(child)

    visit(node)
    return _distinct_evidence(candidates)


def _structured_candidate(
    value: Mapping[str, object],
    *,
    request: ExactVacancyRequest,
    retrieved_at: datetime,
) -> FullJDEvidence | None:
    raw_id = _scalar(value.get("vacancyId"))
    if raw_id is None or raw_id != request.vacancy_id:
        return None
    title = _first_text(value, "name", "title")
    description = _first_text(value, "description", "vacancyDescription")
    company = _company_name(value.get("company")) or _company_name(value.get("employer"))
    if title is None or description is None or company is None:
        return None
    exact_value = _desktop_url(value) or request.exact_url
    try:
        _validate_exact_url(exact_value, vacancy_id=request.vacancy_id)
    except Phase10InputError:
        return None
    status = ExactVacancyStatus.LIVE
    if _truthy_flag(value, "archived", "isArchived"):
        status = ExactVacancyStatus.ARCHIVED
    elif _truthy_flag(value, "closed", "isClosed"):
        status = ExactVacancyStatus.CLOSED
    return FullJDEvidence(
        vacancy_id=request.vacancy_id,
        exact_url=request.exact_url,
        title=title,
        company_name=company,
        description=description,
        retrieved_at=retrieved_at,
        vacancy_status=status,
        source_kind=ExactSourceKind.AUTOMATED_HH_HTML,
        area=_area_name(value),
        work_format=_work_format(value),
        published_at=_first_datetime(value, "publicationTime", "publishedAt", "datePosted"),
        updated_at=_first_datetime(value, "lastChangeTime", "updatedAt", "dateModified"),
    )


def _jsonld_candidates(
    node: object,
    *,
    request: ExactVacancyRequest,
    retrieved_at: datetime,
) -> list[FullJDEvidence]:
    candidates: list[FullJDEvidence] = []

    def visit(value: object) -> None:
        if isinstance(value, Mapping):
            types = value.get("@type")
            is_job = types == "JobPosting" or (
                isinstance(types, Sequence)
                and not isinstance(types, (str, bytes, bytearray))
                and "JobPosting" in types
            )
            if is_job:
                candidate = _jsonld_candidate(value, request=request, retrieved_at=retrieved_at)
                if candidate is not None:
                    candidates.append(candidate)
            graph = value.get("@graph")
            if graph is not None:
                visit(graph)
        elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
            for child in value:
                visit(child)

    visit(node)
    return _distinct_evidence(candidates)


def _jsonld_candidate(
    value: Mapping[str, object],
    *,
    request: ExactVacancyRequest,
    retrieved_at: datetime,
) -> FullJDEvidence | None:
    identifier = _jsonld_identifier(value.get("identifier"))
    if identifier is not None and identifier != request.vacancy_id:
        return None
    title = _text(value.get("title"))
    description = _text(value.get("description"))
    company = _company_name(value.get("hiringOrganization"))
    if title is None or description is None or company is None:
        return None
    return FullJDEvidence(
        vacancy_id=request.vacancy_id,
        exact_url=request.exact_url,
        title=title,
        company_name=company,
        description=description,
        retrieved_at=retrieved_at,
        vacancy_status=ExactVacancyStatus.LIVE,
        source_kind=ExactSourceKind.AUTOMATED_HH_HTML,
        area=_jsonld_area(value.get("jobLocation")),
        work_format=_text(value.get("jobLocationType")),
        published_at=_parse_optional_datetime(value.get("datePosted")),
        updated_at=_parse_optional_datetime(value.get("dateModified")),
    )


def _compatible_exact_evidence(left: FullJDEvidence, right: FullJDEvidence) -> bool:
    return (
        left.vacancy_id == right.vacancy_id
        and _normalized_public_text(left.title) == _normalized_public_text(right.title)
        and _normalized_public_text(left.company_name) == _normalized_public_text(right.company_name)
        and _normalized_public_text(left.description) == _normalized_public_text(right.description)
    )


def _normalized_public_text(value: str) -> str:
    without_tags = _HTML_TAG.sub(" ", unescape(value))
    return " ".join(without_tags.split()).casefold()


def _distinct_evidence(values: Sequence[FullJDEvidence]) -> list[FullJDEvidence]:
    by_payload: dict[str, FullJDEvidence] = {}
    for value in values:
        comparison = dict(_evidence_payload(value))
        comparison.pop("retrieved_at", None)
        key = json.dumps(comparison, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        by_payload.setdefault(key, value)
    return list(by_payload.values())


def _read_bounded_utf8(response: object) -> tuple[str | None, FailureKind | None]:
    data = response.read(MAX_RAW_HTML_BYTES + 1)  # type: ignore[attr-defined]
    if len(data) > MAX_RAW_HTML_BYTES:
        return None, FailureKind.PAGE_PARTIAL
    try:
        return data.decode("utf-8"), None
    except UnicodeDecodeError:
        return None, FailureKind.PARSE_DRIFT


def _same_exact_identity(
    final_url: str,
    *,
    request: ExactVacancyRequest,
    expected_host: str,
) -> bool:
    try:
        _validate_exact_url(final_url, vacancy_id=request.vacancy_id, expected_host=expected_host)
    except Phase10InputError:
        return False
    return True


def _validate_exact_url(
    url: str,
    *,
    vacancy_id: str,
    expected_host: str | None = None,
) -> None:
    _validate_vacancy_id(vacancy_id)
    if not isinstance(url, str) or not url or len(url) > 2_048:
        raise Phase10InputError("Exact vacancy URL must be a bounded HTTPS HH URL.")
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme.lower() != "https" or not is_allowed_hh_host(host):
        raise Phase10InputError("Exact vacancy URL must use an allowed HH HTTPS host.")
    if expected_host is not None and host != expected_host:
        raise Phase10InputError("Exact vacancy URL host must match the local session host.")
    if parsed.username is not None or parsed.password is not None:
        raise Phase10InputError("Exact vacancy URL must not contain userinfo.")
    try:
        port = parsed.port
    except ValueError as exc:
        raise Phase10InputError("Exact vacancy URL contains an invalid port.") from exc
    if port not in {None, 443}:
        raise Phase10InputError("Exact vacancy URL must use the default HTTPS port.")
    if parsed.query or parsed.fragment:
        raise Phase10InputError("Exact vacancy URL must not contain query or fragment data.")
    if parsed.path.rstrip("/") != f"/vacancy/{vacancy_id}":
        raise Phase10InputError("Exact vacancy URL does not match the vacancy identity.")


def _validate_vacancy_id(value: str) -> None:
    if not isinstance(value, str) or _CANONICAL_ID.fullmatch(value) is None:
        raise Phase10InputError("Vacancy ID must be a canonical positive decimal identity.")


def _vacancy_ref_digest(vacancy_id: str) -> str:
    _validate_vacancy_id(vacancy_id)
    return "sha256:" + hashlib.sha256(f"hh-vacancy:{vacancy_id}".encode("ascii")).hexdigest()


def _evidence_payload(evidence: FullJDEvidence) -> dict[str, object]:
    return {
        "vacancy_id": evidence.vacancy_id,
        "exact_url": evidence.exact_url,
        "title": evidence.title,
        "company_name": evidence.company_name,
        "description": evidence.description,
        "retrieved_at": _datetime_to_text(evidence.retrieved_at),
        "vacancy_status": evidence.vacancy_status.value,
        "source_kind": evidence.source_kind.value,
        "area": evidence.area,
        "work_format": evidence.work_format,
        "published_at": _optional_datetime_to_text(evidence.published_at),
        "updated_at": _optional_datetime_to_text(evidence.updated_at),
    }


def _evidence_db_values(evidence: FullJDEvidence) -> tuple[object, ...]:
    payload = _evidence_payload(evidence)
    return (
        payload["vacancy_id"],
        payload["exact_url"],
        payload["title"],
        payload["company_name"],
        payload["description"],
        payload["retrieved_at"],
        payload["vacancy_status"],
        payload["source_kind"],
        payload["area"],
        payload["work_format"],
        payload["published_at"],
        payload["updated_at"],
    )


def _row_evidence_values(row: sqlite3.Row) -> tuple[object, ...]:
    return (
        row["vacancy_id"],
        row["exact_url"],
        row["title"],
        row["company_name"],
        row["description"],
        row["retrieved_at"],
        row["vacancy_status"],
        row["source_kind"],
        row["area"],
        row["work_format"],
        row["published_at"],
        row["updated_at"],
    )


def _evidence_from_row(row: sqlite3.Row) -> FullJDEvidence:
    return FullJDEvidence(
        vacancy_id=row["vacancy_id"],
        exact_url=row["exact_url"],
        title=row["title"],
        company_name=row["company_name"],
        description=row["description"],
        retrieved_at=_datetime_from_text(row["retrieved_at"]),
        vacancy_status=ExactVacancyStatus(row["vacancy_status"]),
        source_kind=ExactSourceKind(row["source_kind"]),
        area=row["area"],
        work_format=row["work_format"],
        published_at=(
            _datetime_from_text(row["published_at"]) if row["published_at"] else None
        ),
        updated_at=_datetime_from_text(row["updated_at"]) if row["updated_at"] else None,
    )


def _validate_store_path(path: Path) -> None:
    if path.is_symlink():
        raise Phase10InputError("Phase 10 store path must not be a symbolic link.")
    if path.exists() and not path.is_file():
        raise Phase10InputError("Phase 10 store path must be a regular file.")


def _validate_digest(value: str, label: str) -> None:
    if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
        raise Phase10InputError(f"{label} must be a sha256 digest.")


def _validate_reason_code(value: str) -> None:
    if not isinstance(value, str) or _SAFE_REASON_CODE.fullmatch(value) is None:
        raise Phase10InputError("reason_code must be a bounded safe identifier.")
    lowered = value.casefold()
    if any(marker in lowered for marker in _REASON_SECRET_MARKERS):
        raise Phase10InputError("reason_code must not contain credential-like markers.")


def _validate_required_text(value: str, label: str, *, max_chars: int) -> None:
    if not isinstance(value, str) or not value.strip() or len(value) > max_chars:
        raise Phase10InputError(f"{label} must be bounded non-empty text.")


def _validate_optional_text(value: str | None, label: str) -> None:
    if value is not None and (
        not isinstance(value, str) or not value.strip() or len(value) > _MAX_OPTIONAL_TEXT_CHARS
    ):
        raise Phase10InputError(f"{label} must be bounded text when present.")


def _require_string(value: object, label: str, *, max_chars: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > max_chars:
        raise Phase10InputError(f"Manual {label} must be bounded non-empty text.")
    return value.strip()


def _manual_optional_string(value: object, label: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > _MAX_OPTIONAL_TEXT_CHARS:
        raise Phase10InputError(f"Manual {label} must be bounded text or null.")
    return value.strip()


def _manual_optional_datetime(value: object, label: str) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise Phase10InputError(f"Manual {label} must be an ISO datetime or null.")
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise Phase10InputError(f"Manual {label} must be a valid ISO datetime.") from exc
    if parsed.tzinfo is None:
        raise Phase10InputError(f"Manual {label} must be timezone-aware.")
    return parsed.astimezone(UTC)


def _reject_credential_like(value: str) -> None:
    if any(pattern.search(value) for pattern in _CREDENTIAL_PATTERNS):
        raise Phase10InputError("Manual evidence contains credential-like material.")


def _datetime_to_text(value: datetime) -> str:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise Phase10InputError("Phase 10 datetimes must be timezone-aware.")
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _datetime_from_text(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise Phase10StoreIntegrityError("Stored Phase 10 datetime is malformed.") from exc
    if parsed.tzinfo is None:
        raise Phase10StoreIntegrityError("Stored Phase 10 datetime is not timezone-aware.")
    return parsed.astimezone(UTC)


def _optional_datetime_to_text(value: datetime | None) -> str | None:
    return None if value is None else _datetime_to_text(value)


def _ensure_utc(value: datetime) -> datetime:
    if not isinstance(value, datetime):
        raise Phase10InputError("Phase 10 datetime must be a datetime value.")
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _scalar(value: object) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (str, int)):
        text = str(value).strip()
        return text or None
    return None


def _text(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _first_text(value: Mapping[str, object], *keys: str) -> str | None:
    for key in keys:
        result = _text(value.get(key))
        if result is not None:
            return result
    return None


def _company_name(value: object) -> str | None:
    if isinstance(value, str):
        return _text(value)
    if not isinstance(value, Mapping):
        return None
    return _first_text(value, "visibleName", "name", "legalName")


def _desktop_url(value: Mapping[str, object]) -> str | None:
    links = value.get("links")
    if isinstance(links, Mapping):
        return _text(links.get("desktop"))
    return None


def _truthy_flag(value: Mapping[str, object], *keys: str) -> bool:
    for key in keys:
        raw = value.get(key)
        if raw is True:
            return True
        if isinstance(raw, str) and raw.strip().lower() in {"true", "1", "yes"}:
            return True
    return False


def _area_name(value: Mapping[str, object]) -> str | None:
    area = value.get("area")
    if isinstance(area, Mapping):
        return _first_text(area, "name")
    return None


def _work_format(value: Mapping[str, object]) -> str | None:
    direct = _first_text(value, "workFormat", "work_format")
    if direct is not None:
        return direct
    raw = value.get("workFormats")
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes, bytearray)):
        return None
    result: list[str] = []
    for item in raw:
        if isinstance(item, str):
            normalized = item.strip()
            if normalized and normalized not in result:
                result.append(normalized)
            continue
        if not isinstance(item, Mapping):
            continue
        elements = item.get("workFormatsElement")
        if isinstance(elements, Sequence) and not isinstance(elements, (str, bytes, bytearray)):
            for element in elements:
                if isinstance(element, str) and element.strip() and element.strip() not in result:
                    result.append(element.strip())
    return ",".join(result) or None


def _first_datetime(value: Mapping[str, object], *keys: str) -> datetime | None:
    for key in keys:
        parsed = _parse_optional_datetime(value.get(key))
        if parsed is not None:
            return parsed
    return None


def _parse_optional_datetime(value: object) -> datetime | None:
    raw = value.get("$") if isinstance(value, Mapping) else value
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _jsonld_identifier(value: object) -> str | None:
    if isinstance(value, Mapping):
        for key in ("value", "@id", "id"):
            candidate = _scalar(value.get(key))
            if candidate is not None:
                return candidate
    return _scalar(value)


def _jsonld_area(value: object) -> str | None:
    values: Sequence[object]
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        values = value
    else:
        values = (value,)
    for item in values:
        if not isinstance(item, Mapping):
            continue
        address = item.get("address")
        if isinstance(address, Mapping):
            for key in ("addressLocality", "addressRegion", "addressCountry"):
                text = _text(address.get(key))
                if text is not None:
                    return text
    return None


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"Non-finite JSON constant is not allowed: {value}")


def _close_quietly(response: object) -> None:
    try:
        close = getattr(response, "close")
        close()
    except (AttributeError, OSError):
        return


def _read_manual_json(path: Path) -> Mapping[str, object]:
    if path.is_symlink() or not path.is_file():
        raise Phase10InputError("Manual evidence input must be a regular non-symlink file.")
    if path.stat().st_size > _MAX_MANUAL_JSON_BYTES:
        raise Phase10InputError("Manual evidence JSON exceeds the bounded size limit.")
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise Phase10InputError("Manual evidence JSON must be valid UTF-8.") from exc
    try:
        value = json.loads(text, parse_constant=_reject_json_constant)
    except (json.JSONDecodeError, TypeError, ValueError, RecursionError) as exc:
        raise Phase10InputError("Manual evidence JSON is invalid.") from exc
    if not isinstance(value, Mapping):
        raise Phase10InputError("Manual evidence JSON must contain one object.")
    return value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hh-phase10-ground-truth",
        description="User-local exact HH vacancy evidence and ground-truth helper.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    fetch = sub.add_parser("fetch", help="Fetch one exact vacancy through authenticated HH HTML.")
    source = fetch.add_mutually_exclusive_group()
    source.add_argument("--input-file")
    source.add_argument("--hidden-cookie-prompt", action="store_true")
    fetch.add_argument("--host", default="hh.ru")
    fetch.add_argument("--vacancy-id", required=True)
    fetch.add_argument("--exact-url", required=True)
    fetch.add_argument("--store", required=True)
    fetch.add_argument("--output-json", required=True)
    fetch.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS)
    fetch.add_argument("--delay", type=float, default=DEFAULT_INTER_REQUEST_DELAY_SECONDS)
    fetch.add_argument(
        "--transient-retries",
        type=int,
        default=DEFAULT_TRANSIENT_RETRIES,
        choices=range(MAX_TRANSIENT_RETRIES + 1),
    )
    fetch.add_argument("--live", action="store_true")
    fetch.add_argument("--ack-platform-risk", action="store_true")

    manual = sub.add_parser("manual", help="Store manually reviewed exact-source evidence.")
    manual.add_argument("--input-json", required=True)
    manual.add_argument("--store", required=True)
    manual.add_argument("--output-json", required=True)
    manual.add_argument("--ack-exact-source-reviewed", action="store_true")

    judge = sub.add_parser("judge", help="Record a ground-truth judgment tied to evidence digest.")
    judge.add_argument("--store", required=True)
    judge.add_argument("--vacancy-id", required=True)
    judge.add_argument("--evidence-digest", required=True)
    judge.add_argument("--origin", required=True, choices=[item.value for item in GroundTruthOrigin])
    judge.add_argument("--label", required=True, choices=[item.value for item in GroundTruthLabel])
    judge.add_argument("--reason-code", required=True)
    judge.add_argument("--output-json", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "fetch":
            policy = RuntimePolicy(
                execution_mode="local",
                live_hh_enabled=bool(args.live),
                platform_risk_acknowledged=bool(args.ack_platform_risk),
            )
            raw = _load_local_secret(
                input_file=args.input_file,
                hidden_cookie_prompt=args.hidden_cookie_prompt,
                stdin=sys.stdin,
            )
            material = parse_session_input(raw, default_host=args.host)
            fetcher = Phase10ExactFetcher(
                material,
                policy=policy,
                timeout_seconds=args.timeout,
                retry_delay_seconds=args.delay,
                transient_retries=args.transient_retries,
            )
            report = fetch_and_store_evidence(
                fetcher=fetcher,
                request=ExactVacancyRequest(args.vacancy_id, args.exact_url),
                store=Phase10GroundTruthStore(args.store),
            )
        elif args.command == "manual":
            evidence = build_manual_evidence(
                _read_manual_json(Path(args.input_json)),
                reviewed_at=datetime.now(UTC),
                ack_exact_source_reviewed=bool(args.ack_exact_source_reviewed),
            )
            store = Phase10GroundTruthStore(args.store)
            digest = store.store_evidence(evidence)
            report = Phase10SafeReport(
                state=Phase10SafeState.EVIDENCE_READY,
                vacancy_ref_digest=_vacancy_ref_digest(evidence.vacancy_id),
                source_kind=evidence.source_kind.value,
                vacancy_status=evidence.vacancy_status.value,
                evidence_digest=digest,
                jd_char_count=len(evidence.description),
                attempts=None,
                failure=None,
                circuit_open=False,
                circuit_failure=None,
            )
        elif args.command == "judge":
            report = record_ground_truth_judgment(
                store=Phase10GroundTruthStore(args.store),
                vacancy_id=args.vacancy_id,
                evidence_digest=args.evidence_digest,
                origin=GroundTruthOrigin(args.origin),
                label=GroundTruthLabel(args.label),
                reason_code=args.reason_code,
                adjudicated_at=datetime.now(UTC),
            )
        else:
            raise AssertionError("unknown Phase 10 command")
        write_safe_report(args.output_json, report)
        print(
            json.dumps(
                {"state": report.state.value, "output": str(Path(args.output_json))},
                sort_keys=True,
            )
        )
        return 0 if report.passed else 3
    except (SessionInputError, Phase1InputError, Phase10InputError) as exc:
        print(f"PHASE10_INPUT_ERROR: {exc}", file=sys.stderr)
        return 2
    except LiveNetworkDenied as exc:
        print(f"PHASE10_RUNTIME_BLOCKED: {exc}", file=sys.stderr)
        return 2
    except (Phase10StoreIntegrityError, sqlite3.DatabaseError):
        print("PHASE10_ERROR: local ground-truth store failed safely.", file=sys.stderr)
        return 3
    except OSError:
        print("PHASE10_ERROR: local file operation failed safely.", file=sys.stderr)
        return 2
    except Exception:
        print("PHASE10_ERROR: exact-source operation failed safely.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
