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
from pathlib import Path
from typing import Protocol

from .bootstrap import SessionInputError, parse_session_input
from .phase1 import DEFAULT_TIMEOUT_SECONDS, Phase1InputError, _load_local_secret
from .phase3 import (
    DEFAULT_INTER_REQUEST_DELAY_SECONDS,
    DEFAULT_TRANSIENT_RETRIES,
    MAX_TRANSIENT_RETRIES,
    _validate_delay,
)
from .phase8 import (
    ControlOnlySelection,
    Phase8InputError,
    Phase8ScopeManifest,
    load_manifest,
    manifest_fingerprint,
    select_control_only_sample,
)
from .phase10 import (
    ExactSourceKind,
    ExactVacancyRequest,
    ExactVacancyStatus,
    FullJDEvidence,
    GroundTruthJudgment,
    GroundTruthLabel,
    GroundTruthOrigin,
    Phase10ExactFetcher,
    Phase10GroundTruthStore,
    Phase10InputError,
    Phase10StoreIntegrityError,
    fetch_and_store_evidence,
    record_ground_truth_judgment,
)
from .runtime import LiveNetworkDenied, RuntimePolicy


PHASE11_SCOPE_REVISION = "phase11-control-audit-v1"
PHASE11_EXPECTED_PHASE8_SCOPE_REVISION = "phase8-v1"
PHASE11_EXPECTED_PHASE8_MANIFEST_FINGERPRINT = (
    "sha256:5c6aa1f1496924988ffb5dda89e5d6b8a3f226821c167541be0654c73cff58ca"
)
PHASE11_EXPECTED_PHASE9_SNAPSHOT_SCOPE_REVISION = "phase9-v2"
PHASE11_EXPECTED_RUN_ID = "phase9-live-20260822-03"
PHASE11_EXPECTED_RAW_PRECISION_COUNT = 894
PHASE11_EXPECTED_RAW_CONTROL_COUNT = 360
PHASE11_EXPECTED_CONTROL_ONLY_COUNT = 254
PHASE11_EXPECTED_SAMPLE_COUNT = 100
PHASE11_EXPECTED_SAMPLE_DIGEST = (
    "sha256:3e11f610b3159603fcc06e13d053c60d3a1039a3f362694bc532f8e1f20d70de"
)
PHASE11_PRECISION_QUERY_IDS = (
    "p9-it-project-manager",
    "p9-delivery-manager",
    "p9-ru-implementation",
)
PHASE11_CONTROL_QUERY_IDS = ("c9-project_management",)
PHASE11_GEOGRAPHY_IDS = ("moscow_accepted_formats", "russia_remote")
PHASE11_RELEVANT_REASONS = frozenset(
    {"phase11-project", "phase11-delivery", "phase11-implementation"}
)
PHASE11_IRRELEVANT_REASON = "phase11-out-of-scope"
PHASE11_UNCERTAIN_REASON = "phase11-uncertain"
_PHASE11_TABLES = frozenset({"phase10_meta", "full_jd_evidence", "ground_truth_judgments"})
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")
_HTML_TAG = re.compile(r"<[^>]+>")


class Phase11Error(RuntimeError):
    """Base error for Phase 11 independent-control audit operations."""


class Phase11InputError(ValueError):
    """Raised for malformed or unsafe Phase 11 operator input."""


class Phase11IntegrityError(Phase11Error):
    """Raised when frozen Phase 11 provenance or ground truth is inconsistent."""


class Phase11AuditState(str, Enum):
    INCOMPLETE = "PHASE11_AUDIT_INCOMPLETE"
    COMPLETE = "CONTROL_AUDIT_COMPLETE"


@dataclass(frozen=True, slots=True)
class FrozenAuditContract:
    scope_revision: str = PHASE11_SCOPE_REVISION
    phase8_scope_revision: str = PHASE11_EXPECTED_PHASE8_SCOPE_REVISION
    phase8_manifest_fingerprint: str = PHASE11_EXPECTED_PHASE8_MANIFEST_FINGERPRINT
    phase9_snapshot_scope_revision: str = PHASE11_EXPECTED_PHASE9_SNAPSHOT_SCOPE_REVISION
    phase9_run_id: str = PHASE11_EXPECTED_RUN_ID
    expected_raw_precision_count: int = PHASE11_EXPECTED_RAW_PRECISION_COUNT
    expected_raw_control_count: int = PHASE11_EXPECTED_RAW_CONTROL_COUNT
    expected_control_only_count: int = PHASE11_EXPECTED_CONTROL_ONLY_COUNT
    expected_sample_count: int = PHASE11_EXPECTED_SAMPLE_COUNT
    expected_sample_digest: str = PHASE11_EXPECTED_SAMPLE_DIGEST
    precision_query_ids: tuple[str, ...] = PHASE11_PRECISION_QUERY_IDS
    control_query_ids: tuple[str, ...] = PHASE11_CONTROL_QUERY_IDS
    geography_ids: tuple[str, ...] = PHASE11_GEOGRAPHY_IDS


DEFAULT_PHASE11_CONTRACT = FrozenAuditContract()


@dataclass(frozen=True, slots=True)
class Phase11PreflightReport:
    state: str
    scope_revision: str
    phase8_manifest_fingerprint: str
    phase9_run_id: str
    raw_precision_count: int
    raw_control_count: int
    control_only_count: int
    sample_count: int
    sample_digest: str

    def as_dict(self) -> dict[str, object]:
        return {
            "state": self.state,
            "scope_revision": self.scope_revision,
            "phase8_manifest_fingerprint": self.phase8_manifest_fingerprint,
            "phase9_run_id": self.phase9_run_id,
            "raw_precision_count": self.raw_precision_count,
            "raw_control_count": self.raw_control_count,
            "control_only_count": self.control_only_count,
            "sample_count": self.sample_count,
            "sample_digest": self.sample_digest,
        }


@dataclass(frozen=True, slots=True)
class Phase11AuditReport:
    state: Phase11AuditState
    scope_revision: str
    phase8_manifest_fingerprint: str
    phase9_run_id: str
    sample_count: int
    sample_digest: str
    evidence_ready_count: int
    control_judgment_count: int
    relevant_miss_count: int
    irrelevant_count: int
    uncertain_count: int
    missing_evidence_count: int
    missing_judgment_count: int
    ambiguous_judgment_count: int
    invalid_reason_count: int
    project_miss_count: int
    delivery_miss_count: int
    implementation_miss_count: int
    relevant_miss_digest: str
    matrix_action_required: bool
    blocking_reasons: tuple[str, ...]

    @property
    def passed(self) -> bool:
        return self.state is Phase11AuditState.COMPLETE

    def as_dict(self) -> dict[str, object]:
        return {
            "state": self.state.value,
            "scope_revision": self.scope_revision,
            "phase8_manifest_fingerprint": self.phase8_manifest_fingerprint,
            "phase9_run_id": self.phase9_run_id,
            "sample_count": self.sample_count,
            "sample_digest": self.sample_digest,
            "evidence_ready_count": self.evidence_ready_count,
            "control_judgment_count": self.control_judgment_count,
            "relevant_miss_count": self.relevant_miss_count,
            "irrelevant_count": self.irrelevant_count,
            "uncertain_count": self.uncertain_count,
            "missing_evidence_count": self.missing_evidence_count,
            "missing_judgment_count": self.missing_judgment_count,
            "ambiguous_judgment_count": self.ambiguous_judgment_count,
            "invalid_reason_count": self.invalid_reason_count,
            "project_miss_count": self.project_miss_count,
            "delivery_miss_count": self.delivery_miss_count,
            "implementation_miss_count": self.implementation_miss_count,
            "relevant_miss_digest": self.relevant_miss_digest,
            "matrix_action_required": self.matrix_action_required,
            "blocking_reasons": list(self.blocking_reasons),
        }


@dataclass(frozen=True, slots=True)
class Phase11ReviewSessionResult:
    processed_count: int
    already_judged_count: int
    remaining_count: int
    stopped_by_user: bool
    failure: str | None
    circuit_open: bool
    circuit_failure: str | None

    def as_dict(self) -> dict[str, object]:
        return {
            "state": (
                "PHASE11_REVIEW_SESSION_COMPLETE"
                if self.remaining_count == 0 and self.failure is None
                else "PHASE11_REVIEW_SESSION_STOPPED"
            ),
            "processed_count": self.processed_count,
            "already_judged_count": self.already_judged_count,
            "remaining_count": self.remaining_count,
            "stopped_by_user": self.stopped_by_user,
            "failure": self.failure,
            "circuit_open": self.circuit_open,
            "circuit_failure": self.circuit_failure,
        }


class SeenIdStore(Protocol):
    def snapshot_scope_revision(
        self, *, run_id: str, query_id: str, partition_id: str
    ) -> str | None: ...

    def seen_ids(
        self, *, run_id: str, query_id: str, partition_id: str
    ) -> tuple[str, ...]: ...


class GroundTruthStoreReader(Protocol):
    def latest_evidence(self, vacancy_id: str) -> FullJDEvidence | None: ...

    def evidence_by_digest(self, evidence_digest: str) -> FullJDEvidence | None: ...

    def judgments(self, vacancy_id: str) -> tuple[GroundTruthJudgment, ...]: ...


class Phase9ReadOnlyStore:
    """Read accepted Phase 9 observations without schema initialization or writes."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        _require_existing_regular_file(self.path, "Phase 9 store")
        self._validate_schema()

    def _connect(self) -> sqlite3.Connection:
        uri = self.path.resolve().as_uri() + "?mode=ro"
        connection = sqlite3.connect(uri, uri=True)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
        return connection

    def _validate_schema(self) -> None:
        required = {"schema_meta", "snapshots", "observations"}
        with self._connect() as connection:
            tables = {
                str(row["name"])
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            if not required.issubset(tables):
                raise Phase11IntegrityError("Phase 9 store is missing required retrieval tables.")
            row = connection.execute(
                "SELECT value FROM schema_meta WHERE key = 'schema_version'"
            ).fetchone()
            if row is None or str(row["value"]) != "1":
                raise Phase11IntegrityError("Unsupported Phase 9 store schema version.")

    def snapshot_scope_revision(
        self, *, run_id: str, query_id: str, partition_id: str
    ) -> str | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT scope_revision FROM snapshots
                WHERE run_id = ? AND query_id = ? AND partition_id = ?
                """,
                (run_id, query_id, partition_id),
            ).fetchone()
        return None if row is None else str(row["scope_revision"])

    def seen_ids(
        self, *, run_id: str, query_id: str, partition_id: str
    ) -> tuple[str, ...]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT DISTINCT vacancy_id FROM observations
                WHERE run_id = ? AND query_id = ? AND partition_id = ?
                """,
                (run_id, query_id, partition_id),
            ).fetchall()
        values = tuple(str(row["vacancy_id"]) for row in rows)
        _validate_vacancy_ids(values)
        return tuple(sorted(values, key=int))

    def exact_url_for(self, *, run_id: str, vacancy_id: str) -> str:
        _validate_vacancy_id(vacancy_id)
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT DISTINCT exact_url FROM observations
                WHERE run_id = ? AND vacancy_id = ?
                """,
                (run_id, vacancy_id),
            ).fetchall()
        urls = {str(row["exact_url"]) for row in rows}
        if len(urls) != 1:
            raise Phase11IntegrityError(
                "Accepted Phase 9 sample vacancy does not have one canonical exact URL."
            )
        return next(iter(urls))


class Phase10ReadOnlyAuditStore:
    """Read Phase 10 evidence/judgments without running schema initialization."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        _require_existing_regular_file(self.path, "Phase 10 store")
        self._validate_schema()

    def _connect(self) -> sqlite3.Connection:
        uri = self.path.resolve().as_uri() + "?mode=ro"
        connection = sqlite3.connect(uri, uri=True)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
        return connection

    def _validate_schema(self) -> None:
        with self._connect() as connection:
            tables = {
                str(row["name"])
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
                if str(row["name"]) != "sqlite_sequence"
            }
            if tables != _PHASE11_TABLES:
                raise Phase11IntegrityError(
                    "Phase 10 audit store schema is not the accepted dedicated schema."
                )
            row = connection.execute(
                "SELECT value FROM phase10_meta WHERE key = 'schema_version'"
            ).fetchone()
            if row is None or str(row["value"]) != "1":
                raise Phase11IntegrityError("Unsupported Phase 10 store schema version.")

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
        try:
            return tuple(
                GroundTruthJudgment(
                    vacancy_id=str(row["vacancy_id"]),
                    evidence_digest=str(row["evidence_digest"]),
                    origin=GroundTruthOrigin(str(row["origin"])),
                    label=GroundTruthLabel(str(row["label"])),
                    reason_code=str(row["reason_code"]),
                    adjudicated_at=_datetime_from_text(str(row["adjudicated_at"])),
                )
                for row in rows
            )
        except (ValueError, Phase10InputError) as exc:
            raise Phase11IntegrityError("Stored Phase 10 judgment is invalid.") from exc


def open_existing_phase10_review_store(path: str | Path) -> Phase10GroundTruthStore:
    """Open an existing dedicated Phase 10 store; never create one from a typo."""
    resolved = Path(path)
    _require_existing_regular_file(resolved, "Phase 10 store")
    Phase10ReadOnlyAuditStore(resolved)
    return Phase10GroundTruthStore(resolved)


def reconstruct_control_sample(
    *,
    seen_store: SeenIdStore,
    manifest: Phase8ScopeManifest,
    run_id: str,
    contract: FrozenAuditContract = DEFAULT_PHASE11_CONTRACT,
) -> ControlOnlySelection:
    _validate_contract(contract)
    if run_id != contract.phase9_run_id:
        raise Phase11InputError("Phase 11 requires the frozen accepted Phase 9 run identity.")
    if manifest.scope_revision != contract.phase8_scope_revision:
        raise Phase11IntegrityError(
            "Phase 8 scope revision does not match the frozen Phase 11 contract."
        )
    fingerprint = manifest_fingerprint(manifest)
    if fingerprint != contract.phase8_manifest_fingerprint:
        raise Phase11IntegrityError("Phase 8 manifest fingerprint does not match the frozen contract.")

    precision_ids: set[str] = set()
    control_ids: set[str] = set()
    for query_id in (*contract.precision_query_ids, *contract.control_query_ids):
        for partition_id in contract.geography_ids:
            scope_revision = seen_store.snapshot_scope_revision(
                run_id=run_id,
                query_id=query_id,
                partition_id=partition_id,
            )
            if scope_revision is None:
                raise Phase11IntegrityError("Expected Phase 9 snapshot is missing from the local store.")
            if scope_revision != contract.phase9_snapshot_scope_revision:
                raise Phase11IntegrityError(
                    "Phase 9 snapshot scope revision differs from frozen Phase 9 plan."
                )
            values = seen_store.seen_ids(
                run_id=run_id,
                query_id=query_id,
                partition_id=partition_id,
            )
            if query_id in contract.precision_query_ids:
                precision_ids.update(values)
            else:
                control_ids.update(values)

    selection = select_control_only_sample(
        raw_precision_ids=precision_ids,
        raw_control_ids=control_ids,
        control=manifest.control,
    )
    _validate_selection(selection, contract=contract)
    return selection


def build_preflight_report(
    selection: ControlOnlySelection,
    *,
    contract: FrozenAuditContract = DEFAULT_PHASE11_CONTRACT,
) -> Phase11PreflightReport:
    _validate_selection(selection, contract=contract)
    summary = selection.safe_summary()
    return Phase11PreflightReport(
        state="PHASE11_PREFLIGHT_PASS",
        scope_revision=contract.scope_revision,
        phase8_manifest_fingerprint=contract.phase8_manifest_fingerprint,
        phase9_run_id=contract.phase9_run_id,
        raw_precision_count=selection.raw_precision_count,
        raw_control_count=selection.raw_control_count,
        control_only_count=selection.control_only_count,
        sample_count=selection.selected_count,
        sample_digest=str(summary["selected_ids_digest"]),
    )


def build_audit_report(
    *,
    selection: ControlOnlySelection,
    phase10_store: GroundTruthStoreReader,
    contract: FrozenAuditContract = DEFAULT_PHASE11_CONTRACT,
) -> Phase11AuditReport:
    _validate_selection(selection, contract=contract)

    evidence_ready = 0
    control_judgment_count = 0
    relevant_ids: list[str] = []
    irrelevant_count = 0
    uncertain_count = 0
    missing_evidence_count = 0
    missing_judgment_count = 0
    ambiguous_judgment_count = 0
    invalid_reason_count = 0
    project_miss_count = 0
    delivery_miss_count = 0
    implementation_miss_count = 0

    for vacancy_id in selection.selected_ids:
        evidence = phase10_store.latest_evidence(vacancy_id)
        if evidence is None:
            missing_evidence_count += 1
        else:
            evidence_ready += 1

        control_judgments = _control_judgments(phase10_store, vacancy_id)
        control_judgment_count += len(control_judgments)
        if not control_judgments:
            missing_judgment_count += 1
            continue
        if len(control_judgments) > 1:
            ambiguous_judgment_count += 1
            continue

        judgment = control_judgments[0]
        bound_evidence = phase10_store.evidence_by_digest(judgment.evidence_digest)
        if bound_evidence is None or bound_evidence.vacancy_id != vacancy_id:
            raise Phase11IntegrityError("CONTROL_ONLY judgment is not bound to its exact evidence.")

        if not _reason_matches_label(judgment):
            invalid_reason_count += 1

        if judgment.label is GroundTruthLabel.RELEVANT:
            relevant_ids.append(vacancy_id)
            if judgment.reason_code == "phase11-project":
                project_miss_count += 1
            elif judgment.reason_code == "phase11-delivery":
                delivery_miss_count += 1
            elif judgment.reason_code == "phase11-implementation":
                implementation_miss_count += 1
        elif judgment.label is GroundTruthLabel.IRRELEVANT:
            irrelevant_count += 1
        else:
            uncertain_count += 1

    blocking: list[str] = []
    if missing_evidence_count:
        blocking.append("MISSING_EXACT_SOURCE_EVIDENCE")
    if missing_judgment_count:
        blocking.append("MISSING_CONTROL_JUDGMENT")
    if ambiguous_judgment_count:
        blocking.append("AMBIGUOUS_CONTROL_JUDGMENTS")
    if uncertain_count:
        blocking.append("UNCERTAIN_JUDGMENTS")
    if invalid_reason_count:
        blocking.append("INVALID_REASON_CODES")

    state = Phase11AuditState.COMPLETE if not blocking else Phase11AuditState.INCOMPLETE
    return Phase11AuditReport(
        state=state,
        scope_revision=contract.scope_revision,
        phase8_manifest_fingerprint=contract.phase8_manifest_fingerprint,
        phase9_run_id=contract.phase9_run_id,
        sample_count=selection.selected_count,
        sample_digest=str(selection.safe_summary()["selected_ids_digest"]),
        evidence_ready_count=evidence_ready,
        control_judgment_count=control_judgment_count,
        relevant_miss_count=len(relevant_ids),
        irrelevant_count=irrelevant_count,
        uncertain_count=uncertain_count,
        missing_evidence_count=missing_evidence_count,
        missing_judgment_count=missing_judgment_count,
        ambiguous_judgment_count=ambiguous_judgment_count,
        invalid_reason_count=invalid_reason_count,
        project_miss_count=project_miss_count,
        delivery_miss_count=delivery_miss_count,
        implementation_miss_count=implementation_miss_count,
        relevant_miss_digest=_digest_ids(relevant_ids),
        matrix_action_required=bool(relevant_ids),
        blocking_reasons=tuple(blocking),
    )


def review_pending_sample(
    *,
    selection: ControlOnlySelection,
    phase9_store: object,
    phase10_store: Phase10GroundTruthStore,
    fetcher: Phase10ExactFetcher | None,
    run_id: str,
    max_items: int,
    inter_request_delay_seconds: float,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
    sleeper: Callable[[float], None] = time.sleep,
    clock: Callable[[], datetime] | None = None,
) -> Phase11ReviewSessionResult:
    if isinstance(max_items, bool) or not isinstance(max_items, int) or not 1 <= max_items <= 100:
        raise Phase11InputError("Phase 11 review max_items must be an integer from 1 to 100.")
    delay = _validate_delay(inter_request_delay_seconds)
    adjudication_clock = clock or (lambda: datetime.now(UTC))

    processed = 0
    already_judged = 0
    network_fetches = 0
    stopped_by_user = False
    failure: str | None = None
    circuit_open = False
    circuit_failure: str | None = None

    for vacancy_id in selection.selected_ids:
        existing = _control_judgments(phase10_store, vacancy_id)
        if len(existing) > 1:
            raise Phase11IntegrityError(
                "Multiple CONTROL_ONLY judgments already exist for one sample item."
            )
        if len(existing) == 1:
            already_judged += 1
            continue
        if processed >= max_items:
            break

        item = phase10_store.latest_evidence(vacancy_id)
        if item is None:
            if fetcher is None:
                raise Phase11InputError(
                    "Exact evidence is missing; review requires hidden local session input."
                )
            if network_fetches:
                sleeper(delay)
            exact_url_getter = getattr(phase9_store, "exact_url_for", None)
            if not callable(exact_url_getter):
                raise Phase11IntegrityError("Phase 9 store cannot resolve exact vacancy URL.")
            exact_url = exact_url_getter(run_id=run_id, vacancy_id=vacancy_id)
            fetch_report = fetch_and_store_evidence(
                fetcher=fetcher,
                request=ExactVacancyRequest(vacancy_id, exact_url),
                store=phase10_store,
            )
            network_fetches += 1
            circuit_open = fetch_report.circuit_open
            circuit_failure = fetch_report.circuit_failure
            if not fetch_report.passed or fetch_report.evidence_digest is None:
                failure = fetch_report.failure or "UNRESOLVED"
                break
            item = phase10_store.evidence_by_digest(fetch_report.evidence_digest)
            if item is None:
                raise Phase11IntegrityError(
                    "Stored exact evidence disappeared after Phase 10 fetch."
                )

        _render_local_evidence(item, output_fn=output_fn)
        choice = _prompt_review_choice(input_fn=input_fn, output_fn=output_fn)
        if choice == "q":
            stopped_by_user = True
            break
        if choice == "u":
            output_fn("Запись оставлена pending; CONTROL_ONLY judgment не создан.")
            continue
        label, reason = _choice_to_judgment(choice)
        record_ground_truth_judgment(
            store=phase10_store,
            vacancy_id=vacancy_id,
            evidence_digest=item.evidence_digest,
            origin=GroundTruthOrigin.CONTROL_ONLY,
            label=label,
            reason_code=reason,
            adjudicated_at=adjudication_clock(),
        )
        processed += 1

    remaining = _remaining_control_judgments(selection, phase10_store)
    if fetcher is not None:
        circuit_open = fetcher.circuit.is_open
        circuit_failure = fetcher.circuit.failure.value if fetcher.circuit.failure else None
    return Phase11ReviewSessionResult(
        processed_count=processed,
        already_judged_count=already_judged,
        remaining_count=remaining,
        stopped_by_user=stopped_by_user,
        failure=failure,
        circuit_open=circuit_open,
        circuit_failure=circuit_failure,
    )


def write_safe_report(
    path: str | Path,
    report: Phase11PreflightReport | Phase11AuditReport,
) -> None:
    output = Path(path)
    if output.is_symlink():
        raise Phase11InputError("Phase 11 safe report output must not be a symbolic link.")
    if output.exists():
        raise Phase11InputError("Refusing to overwrite an existing Phase 11 safe report.")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(report.as_dict(), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _validate_contract(contract: FrozenAuditContract) -> None:
    for value, name in (
        (contract.scope_revision, "scope_revision"),
        (contract.phase8_scope_revision, "phase8_scope_revision"),
        (contract.phase9_snapshot_scope_revision, "phase9_snapshot_scope_revision"),
        (contract.phase9_run_id, "phase9_run_id"),
    ):
        if not _SAFE_ID.fullmatch(value):
            raise Phase11InputError(f"Invalid Phase 11 {name}.")
    _validate_digest(contract.phase8_manifest_fingerprint, "phase8_manifest_fingerprint")
    _validate_digest(contract.expected_sample_digest, "expected_sample_digest")
    for value, name in (
        (contract.expected_raw_precision_count, "expected_raw_precision_count"),
        (contract.expected_raw_control_count, "expected_raw_control_count"),
        (contract.expected_control_only_count, "expected_control_only_count"),
        (contract.expected_sample_count, "expected_sample_count"),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise Phase11InputError(f"Invalid Phase 11 {name}.")
    if contract.expected_sample_count < 1:
        raise Phase11InputError("Phase 11 expected sample must not be empty.")
    for values, name in (
        (contract.precision_query_ids, "precision_query_ids"),
        (contract.control_query_ids, "control_query_ids"),
        (contract.geography_ids, "geography_ids"),
    ):
        if not values or len(set(values)) != len(values):
            raise Phase11InputError(f"Phase 11 {name} must be non-empty and unique.")
        if any(not _SAFE_ID.fullmatch(value) for value in values):
            raise Phase11InputError(f"Phase 11 {name} contains an invalid identifier.")


def _validate_selection(
    selection: ControlOnlySelection,
    *,
    contract: FrozenAuditContract,
) -> None:
    _validate_contract(contract)
    summary = selection.safe_summary()
    checks = (
        (
            selection.raw_precision_count,
            contract.expected_raw_precision_count,
            "raw precision count",
        ),
        (selection.raw_control_count, contract.expected_raw_control_count, "raw control count"),
        (
            selection.control_only_count,
            contract.expected_control_only_count,
            "control-only count",
        ),
        (selection.selected_count, contract.expected_sample_count, "sample count"),
    )
    for actual, expected, name in checks:
        if actual != expected:
            raise Phase11IntegrityError(
                f"Frozen Phase 11 {name} does not match accepted evidence."
            )
    if str(summary["selected_ids_digest"]) != contract.expected_sample_digest:
        raise Phase11IntegrityError(
            "Frozen Phase 11 sample digest does not match accepted evidence."
        )


def _control_judgments(
    store: GroundTruthStoreReader,
    vacancy_id: str,
) -> tuple[GroundTruthJudgment, ...]:
    return tuple(
        item
        for item in store.judgments(vacancy_id)
        if item.origin is GroundTruthOrigin.CONTROL_ONLY
    )


def _remaining_control_judgments(
    selection: ControlOnlySelection,
    store: GroundTruthStoreReader,
) -> int:
    remaining = 0
    for vacancy_id in selection.selected_ids:
        judgments = _control_judgments(store, vacancy_id)
        if len(judgments) > 1:
            raise Phase11IntegrityError(
                "Multiple CONTROL_ONLY judgments exist for one sample item."
            )
        if not judgments:
            remaining += 1
    return remaining


def _reason_matches_label(judgment: GroundTruthJudgment) -> bool:
    if judgment.label is GroundTruthLabel.RELEVANT:
        return judgment.reason_code in PHASE11_RELEVANT_REASONS
    if judgment.label is GroundTruthLabel.IRRELEVANT:
        return judgment.reason_code == PHASE11_IRRELEVANT_REASON
    return judgment.reason_code == PHASE11_UNCERTAIN_REASON


def _digest_ids(values: Sequence[str]) -> str:
    normalized = tuple(sorted(set(values), key=int))
    encoded = json.dumps(normalized, separators=(",", ":")).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def _require_existing_regular_file(path: Path, name: str) -> None:
    if path.is_symlink() or not path.is_file():
        raise Phase11InputError(f"{name} must be an existing regular non-symlink file.")


def _validate_vacancy_id(value: str) -> None:
    if not value.isascii() or not value.isdigit() or value.startswith("0"):
        raise Phase11IntegrityError("Stored vacancy identity is not canonical.")


def _validate_vacancy_ids(values: Sequence[str]) -> None:
    for value in values:
        _validate_vacancy_id(value)


def _validate_digest(value: str, name: str) -> None:
    if not _SHA256.fullmatch(value):
        raise Phase11InputError(f"Invalid {name}.")


def _datetime_from_text(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise Phase11IntegrityError("Stored Phase 10 datetime is invalid.") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise Phase11IntegrityError("Stored Phase 10 datetime must be timezone-aware.")
    return parsed.astimezone(UTC)


def _evidence_from_row(row: Mapping[str, object]) -> FullJDEvidence:
    try:
        return FullJDEvidence(
            vacancy_id=str(row["vacancy_id"]),
            exact_url=str(row["exact_url"]),
            title=str(row["title"]),
            company_name=str(row["company_name"]),
            description=str(row["description"]),
            retrieved_at=_datetime_from_text(str(row["retrieved_at"])),
            vacancy_status=ExactVacancyStatus(str(row["vacancy_status"])),
            source_kind=ExactSourceKind(str(row["source_kind"])),
            area=None if row["area"] is None else str(row["area"]),
            work_format=None if row["work_format"] is None else str(row["work_format"]),
            published_at=(
                None
                if row["published_at"] is None
                else _datetime_from_text(str(row["published_at"]))
            ),
            updated_at=(
                None
                if row["updated_at"] is None
                else _datetime_from_text(str(row["updated_at"]))
            ),
        )
    except (ValueError, Phase10InputError, KeyError) as exc:
        raise Phase11IntegrityError("Stored Phase 10 evidence is invalid.") from exc


def _render_local_evidence(
    evidence: FullJDEvidence,
    *,
    output_fn: Callable[[str], None],
) -> None:
    plain_jd = " ".join(_HTML_TAG.sub(" ", unescape(evidence.description)).split())
    output_fn("")
    output_fn("=" * 72)
    output_fn("PHASE 11 — локальная ground-truth проверка")
    output_fn(f"Вакансия: {evidence.title}")
    output_fn(f"Компания: {evidence.company_name}")
    output_fn(f"Статус exact source: {evidence.vacancy_status.value}")
    if evidence.area:
        output_fn(f"География: {evidence.area}")
    if evidence.work_format:
        output_fn(f"Формат: {evidence.work_format}")
    output_fn("")
    output_fn(plain_jd)
    output_fn("")
    output_fn(
        "Выберите только функциональный Search Scope, НЕ fit кандидата: "
        "p=Project, d=Delivery, i=Implementation, x=out-of-scope, "
        "u=оставить pending, q=остановить сессию"
    )


def _prompt_review_choice(
    *,
    input_fn: Callable[[str], str],
    output_fn: Callable[[str], None],
) -> str:
    while True:
        value = input_fn("Phase11 label [p/d/i/x/u/q]: ").strip().lower()
        if value in {"p", "d", "i", "x", "u", "q"}:
            return value
        output_fn("Некорректный выбор. Допустимы: p, d, i, x, u, q.")


def _choice_to_judgment(choice: str) -> tuple[GroundTruthLabel, str]:
    mapping = {
        "p": (GroundTruthLabel.RELEVANT, "phase11-project"),
        "d": (GroundTruthLabel.RELEVANT, "phase11-delivery"),
        "i": (GroundTruthLabel.RELEVANT, "phase11-implementation"),
        "x": (GroundTruthLabel.IRRELEVANT, PHASE11_IRRELEVANT_REASON),
    }
    try:
        return mapping[choice]
    except KeyError as exc:
        raise Phase11InputError("Unknown Phase 11 review choice.") from exc


def _needs_network_fetch(
    selection: ControlOnlySelection,
    store: Phase10GroundTruthStore,
) -> bool:
    for vacancy_id in selection.selected_ids:
        control = _control_judgments(store, vacancy_id)
        if len(control) > 1:
            raise Phase11IntegrityError("Multiple CONTROL_ONLY judgments already exist.")
        if control:
            continue
        if store.latest_evidence(vacancy_id) is None:
            return True
    return False


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hh-phase11-control-audit",
        description="Independent Phase 11 control-only full-JD audit helper.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    preflight = sub.add_parser("preflight", help="Verify the frozen Phase 11 control sample.")
    preflight.add_argument("--phase9-store", required=True)
    preflight.add_argument("--phase8-manifest", required=True)
    preflight.add_argument("--run-id", default=PHASE11_EXPECTED_RUN_ID)
    preflight.add_argument("--output-json")

    review = sub.add_parser("review", help="Review pending control-only records locally.")
    review.add_argument("--phase9-store", required=True)
    review.add_argument("--phase10-store", required=True)
    review.add_argument("--phase8-manifest", required=True)
    review.add_argument("--run-id", default=PHASE11_EXPECTED_RUN_ID)
    source = review.add_mutually_exclusive_group()
    source.add_argument("--input-file")
    source.add_argument("--hidden-cookie-prompt", action="store_true")
    review.add_argument("--host", default="hh.ru")
    review.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS)
    review.add_argument("--delay", type=float, default=DEFAULT_INTER_REQUEST_DELAY_SECONDS)
    review.add_argument(
        "--transient-retries",
        type=int,
        default=DEFAULT_TRANSIENT_RETRIES,
        choices=range(MAX_TRANSIENT_RETRIES + 1),
    )
    review.add_argument("--max-items", type=int, default=100)
    review.add_argument("--live", action="store_true")
    review.add_argument("--ack-platform-risk", action="store_true")

    summarize = sub.add_parser("summarize", help="Build a safe aggregate Phase 11 report.")
    summarize.add_argument("--phase9-store", required=True)
    summarize.add_argument("--phase10-store", required=True)
    summarize.add_argument("--phase8-manifest", required=True)
    summarize.add_argument("--run-id", default=PHASE11_EXPECTED_RUN_ID)
    summarize.add_argument("--output-json", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        manifest = load_manifest(args.phase8_manifest)
        phase9_store = Phase9ReadOnlyStore(args.phase9_store)
        selection = reconstruct_control_sample(
            seen_store=phase9_store,
            manifest=manifest,
            run_id=args.run_id,
        )

        if args.command == "preflight":
            report = build_preflight_report(selection)
            if args.output_json:
                write_safe_report(args.output_json, report)
            print(json.dumps(report.as_dict(), ensure_ascii=False, sort_keys=True))
            return 0

        if args.command == "summarize":
            report = build_audit_report(
                selection=selection,
                phase10_store=Phase10ReadOnlyAuditStore(args.phase10_store),
            )
            write_safe_report(args.output_json, report)
            print(json.dumps({"state": report.state.value}, sort_keys=True))
            return 0 if report.passed else 3

        if args.command != "review":
            raise AssertionError("unknown Phase 11 command")

        phase10_store = open_existing_phase10_review_store(args.phase10_store)
        fetcher: Phase10ExactFetcher | None = None
        if _needs_network_fetch(selection, phase10_store):
            if args.input_file is None and not args.hidden_cookie_prompt:
                raise Phase11InputError(
                    "Pending exact evidence requires --hidden-cookie-prompt or restricted input file."
                )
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

        result = review_pending_sample(
            selection=selection,
            phase9_store=phase9_store,
            phase10_store=phase10_store,
            fetcher=fetcher,
            run_id=args.run_id,
            max_items=args.max_items,
            inter_request_delay_seconds=args.delay,
        )
        print(json.dumps(result.as_dict(), ensure_ascii=False, sort_keys=True))
        if result.failure is not None:
            return 3
        return 0
    except (Phase11InputError, Phase8InputError, SessionInputError, Phase1InputError) as exc:
        print(f"PHASE11_INPUT_ERROR: {exc}", file=sys.stderr)
        return 2
    except LiveNetworkDenied as exc:
        print(f"PHASE11_RUNTIME_BLOCKED: {exc}", file=sys.stderr)
        return 2
    except (Phase11IntegrityError, Phase10StoreIntegrityError, sqlite3.DatabaseError) as exc:
        print(f"PHASE11_INTEGRITY_ERROR: {exc}", file=sys.stderr)
        return 3
    except Phase10InputError as exc:
        print(f"PHASE11_INPUT_ERROR: {exc}", file=sys.stderr)
        return 2
    except OSError:
        print("PHASE11_ERROR: local file operation failed safely.", file=sys.stderr)
        return 2
    except Exception:
        print("PHASE11_ERROR: control audit failed safely.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
