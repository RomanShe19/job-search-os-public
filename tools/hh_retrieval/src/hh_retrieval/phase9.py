from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse

from .bootstrap import SessionInputError, SessionMaterial, parse_session_input
from .contracts import FailureKind, PartitionCompletion
from .phase1 import Phase1InputError, _load_local_secret
from .phase3 import (
    DEFAULT_INTER_REQUEST_DELAY_SECONDS,
    DEFAULT_TIMEOUT_SECONDS,
    TransportACircuitBreaker,
    TransportAClient,
)
from .phase5 import MAX_PHASE5_PAGE_INDEX, SQLiteRetrievalStore
from .phase6 import (
    CONVERGENCE_POLICY_VERSION,
    ConvergenceReason,
    PartitionConvergenceResult,
    PartitionConvergenceRunner,
)
from .phase8 import (
    CONTROL_SAMPLE_ALGORITHM,
    Phase8ScopeManifest,
    load_manifest as load_phase8_manifest,
    manifest_fingerprint as phase8_manifest_fingerprint,
    select_control_only_sample,
)
from .runtime import LiveNetworkDenied, RuntimePolicy

PHASE9_SCHEMA_VERSION = 1
PHASE9_WEB_HOST = "hh.ru"
PHASE9_WEB_PATH = "/search/vacancy"
PHASE9_SORTING = "publication_time_desc"
PHASE9_ORDER_BY = "publication_time"
PHASE9_SEARCH_PERIOD_DAYS = 30
PHASE9_ITEMS_ON_PAGE = 50
PHASE9_EVIDENCE_REVISION = "hh-current-surface-20260821-v1"
PHASE9_EVIDENCE_DATE = date(2026, 8, 21)
PHASE9_MOSCOW_AREA_ID = "1"
PHASE9_RUSSIA_AREA_ID = "113"
PHASE9_PROJECT_MANAGEMENT_ROLE_IDS = ("107",)
PHASE9_MOSCOW_WORK_FORMATS = ("ON_SITE", "HYBRID", "REMOTE")
PHASE9_REMOTE_WORK_FORMATS = ("REMOTE",)
PHASE9_REQUIRED_GEOGRAPHIES = ("moscow_accepted_formats", "russia_remote")
PHASE9_ALLOWED_PRECISION_LANES = frozenset(
    {"it-project-manager", "delivery-manager", "ru-implementation"}
)
PHASE9_ALLOWED_CONTROL_SCOPES = frozenset({"project_management"})
PHASE9_MAX_PLAN_BYTES = 1_000_000
PHASE9_MAX_REPORT_PARTITIONS = 64
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_CANONICAL_POSITIVE_ID = re.compile(r"^[1-9][0-9]*$")


class Phase9State(str, Enum):
    PASS = "PHASE9_LIVE_PASS"
    FAILED = "PHASE9_LIVE_FAILED"


class Phase9InputError(ValueError):
    """Raised when the Phase 9 pre-run or live input violates the declared contract."""


class Phase9IntegrityError(RuntimeError):
    """Raised when Phase 8/9 evidence or persisted observations disagree."""


@dataclass(frozen=True, slots=True)
class GeographyMaterialization:
    area_id: str
    work_formats: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Phase9Materialization:
    observed_on: date
    evidence_revision: str
    web_path: str
    order_by: str
    search_period_days: int
    items_on_page: int
    no_magic: bool
    geography: Mapping[str, GeographyMaterialization]
    control_professional_roles: Mapping[str, tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class Phase9RepresentativeScope:
    precision_lane_ids: tuple[str, ...]
    control_professional_scope: tuple[str, ...]
    max_page: int
    minimum_unique_ids: int
    minimum_completed_partitions: int


@dataclass(frozen=True, slots=True)
class Phase9Plan:
    schema_version: int
    plan_revision: str
    phase8_scope_revision: str
    phase8_manifest_fingerprint: str
    materialization: Phase9Materialization
    representative: Phase9RepresentativeScope


@dataclass(frozen=True, slots=True)
class MaterializedPartition:
    kind: str
    semantic_id: str
    query_id: str
    partition_id: str
    base_url: str
    max_page: int


@dataclass(frozen=True, slots=True)
class Phase9PreflightSummary:
    state: str
    plan_revision: str
    plan_fingerprint: str
    phase8_manifest_fingerprint: str
    materialization_evidence_revision: str
    materialization_observed_on: str
    precision_partition_count: int
    control_partition_count: int
    total_partition_count: int
    geography_lane_ids: tuple[str, ...]
    max_page: int
    minimum_unique_ids: int
    minimum_completed_partitions: int
    convergence_policy: str
    sample_algorithm: str

    def as_dict(self) -> dict[str, object]:
        return {
            "state": self.state,
            "plan_revision": self.plan_revision,
            "plan_fingerprint": self.plan_fingerprint,
            "phase8_manifest_fingerprint": self.phase8_manifest_fingerprint,
            "materialization_evidence_revision": self.materialization_evidence_revision,
            "materialization_observed_on": self.materialization_observed_on,
            "precision_partition_count": self.precision_partition_count,
            "control_partition_count": self.control_partition_count,
            "total_partition_count": self.total_partition_count,
            "geography_lane_ids": list(self.geography_lane_ids),
            "max_page": self.max_page,
            "minimum_unique_ids": self.minimum_unique_ids,
            "minimum_completed_partitions": self.minimum_completed_partitions,
            "convergence_policy": self.convergence_policy,
            "sample_algorithm": self.sample_algorithm,
        }


@dataclass(frozen=True, slots=True)
class Phase9PartitionSummary:
    kind: str
    semantic_id: str
    partition_id: str
    completion: str
    failure: str | None
    reason: str
    raw_card_count: int
    unique_id_count: int
    terminal_empty_page: int | None
    query_fingerprint: str
    convergence_fingerprint: str

    def as_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "semantic_id": self.semantic_id,
            "partition_id": self.partition_id,
            "completion": self.completion,
            "failure": self.failure,
            "reason": self.reason,
            "raw_card_count": self.raw_card_count,
            "unique_id_count": self.unique_id_count,
            "terminal_empty_page": self.terminal_empty_page,
            "query_fingerprint": self.query_fingerprint,
            "convergence_fingerprint": self.convergence_fingerprint,
        }


@dataclass(frozen=True, slots=True)
class Phase9SafeReport:
    state: Phase9State
    run_id: str
    plan_revision: str
    plan_fingerprint: str
    phase8_manifest_fingerprint: str
    materialization_evidence_revision: str
    scheduled_partition_count: int
    attempted_partition_count: int
    completed_partition_count: int
    precision_unique_id_count: int
    control_unique_id_count: int
    overlap_id_count: int
    corpus_unique_id_count: int
    control_only_id_count: int
    control_only_selected_count: int
    control_only_selected_digest: str
    geography_unique_id_counts: Mapping[str, int]
    circuit_open: bool
    circuit_failure: str | None
    acceptance_failures: tuple[str, ...]
    partitions: tuple[Phase9PartitionSummary, ...]

    @property
    def passed(self) -> bool:
        return self.state is Phase9State.PASS

    def as_dict(self) -> dict[str, object]:
        return {
            "state": self.state.value,
            "run_id": self.run_id,
            "plan_revision": self.plan_revision,
            "plan_fingerprint": self.plan_fingerprint,
            "phase8_manifest_fingerprint": self.phase8_manifest_fingerprint,
            "materialization_evidence_revision": self.materialization_evidence_revision,
            "scheduled_partition_count": self.scheduled_partition_count,
            "attempted_partition_count": self.attempted_partition_count,
            "completed_partition_count": self.completed_partition_count,
            "precision_unique_id_count": self.precision_unique_id_count,
            "control_unique_id_count": self.control_unique_id_count,
            "overlap_id_count": self.overlap_id_count,
            "corpus_unique_id_count": self.corpus_unique_id_count,
            "control_only_id_count": self.control_only_id_count,
            "control_only_selected_count": self.control_only_selected_count,
            "control_only_selected_digest": self.control_only_selected_digest,
            "geography_unique_id_counts": dict(sorted(self.geography_unique_id_counts.items())),
            "circuit_open": self.circuit_open,
            "circuit_failure": self.circuit_failure,
            "acceptance_failures": list(self.acceptance_failures),
            "partitions": [partition.as_dict() for partition in self.partitions],
        }


def load_plan(path: str | Path, *, phase8_manifest: Phase8ScopeManifest) -> Phase9Plan:
    plan_path = Path(path)
    if plan_path.is_symlink() or not plan_path.is_file():
        raise Phase9InputError("Phase 9 plan must be a regular non-symlink file.")
    if plan_path.stat().st_size > PHASE9_MAX_PLAN_BYTES:
        raise Phase9InputError("Phase 9 plan exceeds the size limit.")
    try:
        raw = plan_path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise Phase9InputError("Phase 9 plan must be valid UTF-8.") from exc
    try:
        value = json.loads(raw, parse_constant=_reject_json_constant)
    except (json.JSONDecodeError, TypeError, ValueError, RecursionError) as exc:
        raise Phase9InputError("Phase 9 plan must contain strict JSON.") from exc
    plan = plan_from_mapping(value)
    validate_plan(plan, phase8_manifest=phase8_manifest)
    return plan


def plan_from_mapping(value: object) -> Phase9Plan:
    root = _require_mapping(value, "plan")
    _require_exact_keys(
        root,
        {
            "schema_version",
            "plan_revision",
            "phase8_scope_revision",
            "phase8_manifest_fingerprint",
            "materialization",
            "representative",
        },
        "plan",
    )
    return Phase9Plan(
        schema_version=_require_int(root["schema_version"], "schema_version"),
        plan_revision=_require_id(root["plan_revision"], "plan_revision"),
        phase8_scope_revision=_require_id(
            root["phase8_scope_revision"], "phase8_scope_revision"
        ),
        phase8_manifest_fingerprint=_require_digest(
            root["phase8_manifest_fingerprint"], "phase8_manifest_fingerprint"
        ),
        materialization=_materialization(root["materialization"]),
        representative=_representative(root["representative"]),
    )


def validate_plan(plan: Phase9Plan, *, phase8_manifest: Phase8ScopeManifest) -> None:
    if plan.schema_version != PHASE9_SCHEMA_VERSION:
        raise Phase9InputError("Unsupported Phase 9 plan schema version.")
    _require_id(plan.plan_revision, "plan_revision")
    if plan.phase8_scope_revision != phase8_manifest.scope_revision:
        raise Phase9IntegrityError("Phase 9 plan scope revision disagrees with Phase 8.")
    actual_manifest_fingerprint = phase8_manifest_fingerprint(phase8_manifest)
    if plan.phase8_manifest_fingerprint != actual_manifest_fingerprint:
        raise Phase9IntegrityError("Phase 9 plan fingerprint disagrees with Phase 8 manifest.")

    materialization = plan.materialization
    if materialization.evidence_revision != PHASE9_EVIDENCE_REVISION:
        raise Phase9InputError("Phase 9 current-HH evidence revision is not accepted.")
    if materialization.observed_on != PHASE9_EVIDENCE_DATE:
        raise Phase9InputError(
            "Phase 9 materialization evidence date must match the accepted evidence revision."
        )
    if materialization.web_path != PHASE9_WEB_PATH:
        raise Phase9InputError("Phase 9 must use the declared HH HTML search path.")
    if materialization.order_by != PHASE9_ORDER_BY:
        raise Phase9InputError("Phase 9 order_by must remain publication_time.")
    if materialization.search_period_days != PHASE9_SEARCH_PERIOD_DAYS:
        raise Phase9InputError("Phase 9 representative recency must remain 30 days.")
    if materialization.items_on_page != PHASE9_ITEMS_ON_PAGE:
        raise Phase9InputError("Phase 9 items_on_page must remain 50.")
    if materialization.no_magic is not True:
        raise Phase9InputError("Phase 9 precision materialization requires no_magic=true.")

    if set(materialization.geography) != set(PHASE9_REQUIRED_GEOGRAPHIES):
        raise Phase9InputError("Phase 9 geography materialization must be exact and complete.")
    moscow = materialization.geography["moscow_accepted_formats"]
    if (
        moscow.area_id != PHASE9_MOSCOW_AREA_ID
        or tuple(moscow.work_formats) != PHASE9_MOSCOW_WORK_FORMATS
    ):
        raise Phase9InputError("Moscow materialization does not match the accepted contract.")
    remote = materialization.geography["russia_remote"]
    if (
        remote.area_id != PHASE9_RUSSIA_AREA_ID
        or tuple(remote.work_formats) != PHASE9_REMOTE_WORK_FORMATS
    ):
        raise Phase9InputError("Russia-remote materialization does not match the accepted contract.")

    roles = materialization.control_professional_roles
    if set(roles) != PHASE9_ALLOWED_CONTROL_SCOPES:
        raise Phase9InputError("Phase 9 control role materialization must use only verified scopes.")
    if tuple(roles["project_management"]) != PHASE9_PROJECT_MANAGEMENT_ROLE_IDS:
        raise Phase9InputError("Phase 9 project-management professional_role mapping is unverified.")

    representative = plan.representative
    precision_ids = tuple(representative.precision_lane_ids)
    if len(precision_ids) != len(set(precision_ids)):
        raise Phase9InputError("Phase 9 representative precision lanes must be unique.")
    if set(precision_ids) != PHASE9_ALLOWED_PRECISION_LANES:
        raise Phase9InputError("Phase 9 representative precision lane set changed.")
    phase8_lane_ids = {lane.lane_id for lane in phase8_manifest.precision_lanes}
    if not set(precision_ids).issubset(phase8_lane_ids):
        raise Phase9IntegrityError("Phase 9 precision lane is missing from Phase 8 scope.")

    control_scopes = tuple(representative.control_professional_scope)
    if len(control_scopes) != len(set(control_scopes)):
        raise Phase9InputError("Phase 9 representative control scopes must be unique.")
    if set(control_scopes) != PHASE9_ALLOWED_CONTROL_SCOPES:
        raise Phase9InputError("Phase 9 representative control scope changed.")
    if not set(control_scopes).issubset(set(phase8_manifest.control.professional_scope)):
        raise Phase9IntegrityError("Phase 9 control scope is missing from Phase 8 control design.")

    max_page = representative.max_page
    if (
        isinstance(max_page, bool)
        or not isinstance(max_page, int)
        or max_page < 0
        or max_page > phase8_manifest.max_page
        or max_page > MAX_PHASE5_PAGE_INDEX
    ):
        raise Phase9InputError("Phase 9 representative max_page exceeds the accepted bounded cap.")
    if (
        isinstance(representative.minimum_unique_ids, bool)
        or not isinstance(representative.minimum_unique_ids, int)
        or representative.minimum_unique_ids < 1
        or representative.minimum_unique_ids > 10_000
    ):
        raise Phase9InputError("Phase 9 minimum_unique_ids is outside the bounded contract.")
    scheduled = (
        len(precision_ids) * len(PHASE9_REQUIRED_GEOGRAPHIES)
        + len(control_scopes) * len(PHASE9_REQUIRED_GEOGRAPHIES)
    )
    if (
        isinstance(representative.minimum_completed_partitions, bool)
        or not isinstance(representative.minimum_completed_partitions, int)
        or representative.minimum_completed_partitions < 1
        or representative.minimum_completed_partitions > scheduled
    ):
        raise Phase9InputError("Phase 9 minimum_completed_partitions is outside the schedule.")


def plan_fingerprint(plan: Phase9Plan) -> str:
    encoded = json.dumps(
        _canonical_plan_payload(plan),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def materialize_partitions(
    plan: Phase9Plan, *, phase8_manifest: Phase8ScopeManifest
) -> tuple[MaterializedPartition, ...]:
    validate_plan(plan, phase8_manifest=phase8_manifest)
    lane_by_id = {lane.lane_id: lane for lane in phase8_manifest.precision_lanes}
    result: list[MaterializedPartition] = []

    for lane_id in sorted(plan.representative.precision_lane_ids):
        lane = lane_by_id[lane_id]
        for geography_id in PHASE9_REQUIRED_GEOGRAPHIES:
            result.append(
                MaterializedPartition(
                    kind="precision",
                    semantic_id=lane_id,
                    query_id=f"p9-{lane_id}",
                    partition_id=geography_id,
                    base_url=_build_base_url(
                        plan,
                        geography_id=geography_id,
                        text=lane.search_text,
                        professional_role_ids=(),
                    ),
                    max_page=plan.representative.max_page,
                )
            )

    for control_scope in sorted(plan.representative.control_professional_scope):
        role_ids = plan.materialization.control_professional_roles[control_scope]
        for geography_id in PHASE9_REQUIRED_GEOGRAPHIES:
            result.append(
                MaterializedPartition(
                    kind="control",
                    semantic_id=control_scope,
                    query_id=f"c9-{control_scope}",
                    partition_id=geography_id,
                    base_url=_build_base_url(
                        plan,
                        geography_id=geography_id,
                        text=None,
                        professional_role_ids=role_ids,
                    ),
                    max_page=plan.representative.max_page,
                )
            )

    if len(result) > PHASE9_MAX_REPORT_PARTITIONS:
        raise Phase9IntegrityError("Phase 9 partition schedule exceeds the safe report bound.")
    for partition in result:
        _validate_materialized_url(partition)
    return tuple(result)


def build_preflight_summary(
    plan: Phase9Plan, *, phase8_manifest: Phase8ScopeManifest
) -> Phase9PreflightSummary:
    partitions = materialize_partitions(plan, phase8_manifest=phase8_manifest)
    precision_count = sum(partition.kind == "precision" for partition in partitions)
    control_count = sum(partition.kind == "control" for partition in partitions)
    return Phase9PreflightSummary(
        state="PHASE9_PREFLIGHT_PASS",
        plan_revision=plan.plan_revision,
        plan_fingerprint=plan_fingerprint(plan),
        phase8_manifest_fingerprint=plan.phase8_manifest_fingerprint,
        materialization_evidence_revision=plan.materialization.evidence_revision,
        materialization_observed_on=plan.materialization.observed_on.isoformat(),
        precision_partition_count=precision_count,
        control_partition_count=control_count,
        total_partition_count=len(partitions),
        geography_lane_ids=PHASE9_REQUIRED_GEOGRAPHIES,
        max_page=plan.representative.max_page,
        minimum_unique_ids=plan.representative.minimum_unique_ids,
        minimum_completed_partitions=plan.representative.minimum_completed_partitions,
        convergence_policy=CONVERGENCE_POLICY_VERSION,
        sample_algorithm=CONTROL_SAMPLE_ALGORITHM,
    )


def run_representative_corpus(
    *,
    plan: Phase9Plan,
    phase8_manifest: Phase8ScopeManifest,
    session_material: SessionMaterial,
    run_id: str,
    store: SQLiteRetrievalStore,
    policy: RuntimePolicy,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    inter_page_delay_seconds: float = DEFAULT_INTER_REQUEST_DELAY_SECONDS,
    current_date: date | None = None,
) -> Phase9SafeReport:
    _require_id(run_id, "run_id")
    _validate_live_evidence_freshness(plan, current_date=current_date or date.today())
    partitions = materialize_partitions(plan, phase8_manifest=phase8_manifest)
    fingerprint = plan_fingerprint(plan)
    circuit = TransportACircuitBreaker()
    client = TransportAClient(
        session_material,
        policy=policy,
        timeout_seconds=timeout_seconds,
        retry_delay_seconds=inter_page_delay_seconds,
        circuit=circuit,
    )

    results: list[tuple[MaterializedPartition, PartitionConvergenceResult]] = []
    precision_ids: set[str] = set()
    control_ids: set[str] = set()
    geography_ids: dict[str, set[str]] = {
        geography_id: set() for geography_id in PHASE9_REQUIRED_GEOGRAPHIES
    }
    per_precision_lane_ids: dict[str, set[str]] = {
        lane_id: set() for lane_id in plan.representative.precision_lane_ids
    }
    per_control_geography_ids: dict[str, set[str]] = {
        geography_id: set() for geography_id in PHASE9_REQUIRED_GEOGRAPHIES
    }

    for partition in partitions:
        if circuit.is_open:
            break
        runner = PartitionConvergenceRunner(
            fetcher=client,
            store=store,
            inter_page_delay_seconds=inter_page_delay_seconds,
        )
        result = runner.run(
            run_id=run_id,
            scope_revision=plan.plan_revision,
            query_id=partition.query_id,
            partition_id=partition.partition_id,
            base_url=partition.base_url,
            sorting=PHASE9_SORTING,
            max_page=partition.max_page,
        )
        results.append((partition, result))
        ids = set(
            store.seen_ids(
                run_id=run_id,
                query_id=partition.query_id,
                partition_id=partition.partition_id,
            )
        )
        _validate_raw_id_set(ids)
        geography_ids[partition.partition_id].update(ids)
        if partition.kind == "precision":
            precision_ids.update(ids)
            per_precision_lane_ids[partition.semantic_id].update(ids)
        else:
            control_ids.update(ids)
            per_control_geography_ids[partition.partition_id].update(ids)

    control_selection = select_control_only_sample(
        raw_precision_ids=sorted(precision_ids, key=int),
        raw_control_ids=sorted(control_ids, key=int),
        control=phase8_manifest.control,
    )
    selection_summary = control_selection.safe_summary()
    completed = sum(
        result.completion is PartitionCompletion.COMPLETE for _, result in results
    )
    corpus_ids = precision_ids | control_ids
    overlap_ids = precision_ids & control_ids
    failures = _acceptance_failures(
        plan=plan,
        scheduled=partitions,
        results=results,
        circuit=circuit,
        corpus_ids=corpus_ids,
        control_only_count=control_selection.control_only_count,
        completed_partition_count=completed,
        per_precision_lane_ids=per_precision_lane_ids,
        per_control_geography_ids=per_control_geography_ids,
        geography_ids=geography_ids,
    )
    return Phase9SafeReport(
        state=Phase9State.PASS if not failures else Phase9State.FAILED,
        run_id=run_id,
        plan_revision=plan.plan_revision,
        plan_fingerprint=fingerprint,
        phase8_manifest_fingerprint=plan.phase8_manifest_fingerprint,
        materialization_evidence_revision=plan.materialization.evidence_revision,
        scheduled_partition_count=len(partitions),
        attempted_partition_count=len(results),
        completed_partition_count=completed,
        precision_unique_id_count=len(precision_ids),
        control_unique_id_count=len(control_ids),
        overlap_id_count=len(overlap_ids),
        corpus_unique_id_count=len(corpus_ids),
        control_only_id_count=control_selection.control_only_count,
        control_only_selected_count=control_selection.selected_count,
        control_only_selected_digest=str(selection_summary["selected_ids_digest"]),
        geography_unique_id_counts={key: len(value) for key, value in geography_ids.items()},
        circuit_open=circuit.is_open,
        circuit_failure=circuit.failure.value if circuit.failure else None,
        acceptance_failures=tuple(failures),
        partitions=tuple(
            _partition_summary(partition, result) for partition, result in results
        ),
    )


def _acceptance_failures(
    *,
    plan: Phase9Plan,
    scheduled: tuple[MaterializedPartition, ...],
    results: list[tuple[MaterializedPartition, PartitionConvergenceResult]],
    circuit: TransportACircuitBreaker,
    corpus_ids: set[str],
    control_only_count: int,
    completed_partition_count: int,
    per_precision_lane_ids: Mapping[str, set[str]],
    per_control_geography_ids: Mapping[str, set[str]],
    geography_ids: Mapping[str, set[str]],
) -> list[str]:
    failures: list[str] = []
    if circuit.is_open:
        failures.append("PROTECTION_OR_SESSION_CIRCUIT_OPEN")
    if len(results) != len(scheduled):
        failures.append("NOT_ALL_REPRESENTATIVE_PARTITIONS_ATTEMPTED")

    for _, result in results:
        if result.completion is PartitionCompletion.COMPLETE:
            if result.failure is not None:
                failures.append("COMPLETE_PARTITION_HAS_FAILURE")
            continue
        if (
            result.failure is FailureKind.CONVERGENCE_FAILED
            and result.reason is ConvergenceReason.NO_EMPTY_BOUNDARY_WITHIN_DECLARED_RANGE
        ):
            continue
        failures.append(f"UNACCEPTED_PARTITION_FAILURE:{result.reason.value}")

    if completed_partition_count < plan.representative.minimum_completed_partitions:
        failures.append("INSUFFICIENT_STRICTLY_COMPLETE_PARTITIONS")
    if not all(per_precision_lane_ids[lane_id] for lane_id in per_precision_lane_ids):
        failures.append("PRECISION_LANE_WITHOUT_RAW_OBSERVATIONS")
    if not all(per_control_geography_ids[geo] for geo in PHASE9_REQUIRED_GEOGRAPHIES):
        failures.append("CONTROL_GEOGRAPHY_WITHOUT_RAW_OBSERVATIONS")
    if not all(geography_ids[geo] for geo in PHASE9_REQUIRED_GEOGRAPHIES):
        failures.append("GEOGRAPHY_WITHOUT_RAW_OBSERVATIONS")
    all_scheduled_complete = len(results) == len(scheduled) and all(
        result.completion is PartitionCompletion.COMPLETE for _, result in results
    )
    if len(corpus_ids) < plan.representative.minimum_unique_ids and not all_scheduled_complete:
        failures.append("REPRESENTATIVE_CORPUS_TOO_SMALL")
    if control_only_count < 1:
        failures.append("NO_RAW_CONTROL_ONLY_EVIDENCE")
    return _stable_unique(failures)


def _partition_summary(
    partition: MaterializedPartition, result: PartitionConvergenceResult
) -> Phase9PartitionSummary:
    return Phase9PartitionSummary(
        kind=partition.kind,
        semantic_id=partition.semantic_id,
        partition_id=partition.partition_id,
        completion=result.completion.value,
        failure=result.failure.value if result.failure else None,
        reason=result.reason.value,
        raw_card_count=result.raw_card_count,
        unique_id_count=result.unique_id_count,
        terminal_empty_page=result.terminal_empty_page,
        query_fingerprint=result.query_fingerprint,
        convergence_fingerprint=result.convergence_fingerprint,
    )


def _build_base_url(
    plan: Phase9Plan,
    *,
    geography_id: str,
    text: str | None,
    professional_role_ids: Sequence[str],
) -> str:
    geography = plan.materialization.geography.get(geography_id)
    if geography is None:
        raise Phase9InputError("Unknown Phase 9 geography.")
    pairs: list[tuple[str, str]] = []
    if text is not None:
        normalized_text = text.strip()
        if not normalized_text or len(normalized_text) > 200:
            raise Phase9InputError("Phase 9 precision text must be bounded and non-empty.")
        pairs.append(("text", normalized_text))
    for role_id in professional_role_ids:
        if role_id != "107":
            raise Phase9InputError("Unverified professional_role cannot enter Phase 9.")
        pairs.append(("professional_role", role_id))
    pairs.append(("area", geography.area_id))
    for work_format in geography.work_formats:
        pairs.append(("work_format", work_format))
    pairs.extend(
        [
            ("order_by", plan.materialization.order_by),
            ("search_period", str(plan.materialization.search_period_days)),
            ("items_on_page", str(plan.materialization.items_on_page)),
            ("no_magic", "true"),
        ]
    )
    return f"https://{PHASE9_WEB_HOST}{PHASE9_WEB_PATH}?{urlencode(pairs, doseq=True)}"


def _validate_materialized_url(partition: MaterializedPartition) -> None:
    parsed = urlparse(partition.base_url)
    if (
        parsed.scheme != "https"
        or (parsed.hostname or "").lower() != PHASE9_WEB_HOST
        or parsed.path != PHASE9_WEB_PATH
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        raise Phase9IntegrityError("Phase 9 materialized URL left the declared HH search surface.")
    pairs = parse_qsl(parsed.query, keep_blank_values=True)
    keys = [key for key, _ in pairs]
    allowed = {
        "text",
        "professional_role",
        "area",
        "work_format",
        "order_by",
        "search_period",
        "items_on_page",
        "no_magic",
    }
    if any(key not in allowed for key in keys):
        raise Phase9IntegrityError("Unknown HH query parameter entered materialized Phase 9 URL.")
    values_by_key: dict[str, list[str]] = {}
    for key, value in pairs:
        values_by_key.setdefault(key, []).append(value)
    if values_by_key.get("order_by") != [PHASE9_ORDER_BY]:
        raise Phase9IntegrityError("Phase 9 URL lost stable publication ordering.")
    if values_by_key.get("search_period") != ["30"]:
        raise Phase9IntegrityError("Phase 9 URL lost the declared 30-day recency.")
    if values_by_key.get("items_on_page") != ["50"]:
        raise Phase9IntegrityError("Phase 9 URL lost the declared page size.")
    if values_by_key.get("no_magic") != ["true"]:
        raise Phase9IntegrityError("Phase 9 URL lost no_magic=true.")

    if partition.kind == "precision":
        if len(values_by_key.get("text", [])) != 1 or "professional_role" in values_by_key:
            raise Phase9IntegrityError("Precision partition selector semantics drifted.")
    elif partition.kind == "control":
        if "text" in values_by_key or values_by_key.get("professional_role") != ["107"]:
            raise Phase9IntegrityError("Control partition is not independent professional-role scope.")
    else:
        raise Phase9IntegrityError("Unknown Phase 9 partition kind.")

    if partition.partition_id == "moscow_accepted_formats":
        if values_by_key.get("area") != ["1"]:
            raise Phase9IntegrityError("Moscow Phase 9 area mapping drifted.")
        if values_by_key.get("work_format") != list(PHASE9_MOSCOW_WORK_FORMATS):
            raise Phase9IntegrityError("Moscow accepted-format mapping drifted.")
    elif partition.partition_id == "russia_remote":
        if values_by_key.get("area") != ["113"]:
            raise Phase9IntegrityError("Russia Phase 9 area mapping drifted.")
        if values_by_key.get("work_format") != ["REMOTE"]:
            raise Phase9IntegrityError("Russia-remote work-format mapping drifted.")
    else:
        raise Phase9IntegrityError("Unknown Phase 9 geography partition.")


def _validate_live_evidence_freshness(plan: Phase9Plan, *, current_date: date) -> None:
    if current_date != plan.materialization.observed_on:
        raise Phase9InputError(
            "Phase 9 current-HH materialization evidence is stale for this live run; "
            "refresh and version the evidence before network access."
        )


def _materialization(value: object) -> Phase9Materialization:
    item = _require_mapping(value, "materialization")
    _require_exact_keys(
        item,
        {
            "observed_on",
            "evidence_revision",
            "web_path",
            "order_by",
            "search_period_days",
            "items_on_page",
            "no_magic",
            "geography",
            "control_professional_roles",
        },
        "materialization",
    )
    geography_raw = _require_mapping(item["geography"], "materialization geography")
    geography: dict[str, GeographyMaterialization] = {}
    for key, raw_geo in geography_raw.items():
        geo_id = _require_id(key, "geography id")
        geo = _require_mapping(raw_geo, f"geography {geo_id}")
        _require_exact_keys(geo, {"area_id", "work_formats"}, f"geography {geo_id}")
        formats_raw = _require_sequence(geo["work_formats"], f"geography {geo_id} work_formats")
        geography[geo_id] = GeographyMaterialization(
            area_id=_require_decimal_id(geo["area_id"], f"geography {geo_id} area_id"),
            work_formats=tuple(
                _require_id(part, f"geography {geo_id} work_format") for part in formats_raw
            ),
        )

    roles_raw = _require_mapping(
        item["control_professional_roles"], "control_professional_roles"
    )
    roles: dict[str, tuple[str, ...]] = {}
    for key, raw_ids in roles_raw.items():
        scope = _require_id(key, "control professional scope")
        role_ids = _require_sequence(raw_ids, f"control role ids {scope}")
        roles[scope] = tuple(
            _require_decimal_id(role_id, f"control role id {scope}") for role_id in role_ids
        )
    return Phase9Materialization(
        observed_on=_require_date(item["observed_on"], "materialization observed_on"),
        evidence_revision=_require_id(item["evidence_revision"], "evidence_revision"),
        web_path=_require_text(item["web_path"], "web_path", max_chars=128),
        order_by=_require_id(item["order_by"], "order_by"),
        search_period_days=_require_int(item["search_period_days"], "search_period_days"),
        items_on_page=_require_int(item["items_on_page"], "items_on_page"),
        no_magic=_require_bool(item["no_magic"], "no_magic"),
        geography=geography,
        control_professional_roles=roles,
    )


def _representative(value: object) -> Phase9RepresentativeScope:
    item = _require_mapping(value, "representative")
    _require_exact_keys(
        item,
        {
            "precision_lane_ids",
            "control_professional_scope",
            "max_page",
            "minimum_unique_ids",
            "minimum_completed_partitions",
        },
        "representative",
    )
    precision_raw = _require_sequence(item["precision_lane_ids"], "precision_lane_ids")
    control_raw = _require_sequence(
        item["control_professional_scope"], "control_professional_scope"
    )
    return Phase9RepresentativeScope(
        precision_lane_ids=tuple(
            _require_id(part, "precision lane id") for part in precision_raw
        ),
        control_professional_scope=tuple(
            _require_id(part, "control professional scope") for part in control_raw
        ),
        max_page=_require_int(item["max_page"], "representative max_page"),
        minimum_unique_ids=_require_int(item["minimum_unique_ids"], "minimum_unique_ids"),
        minimum_completed_partitions=_require_int(
            item["minimum_completed_partitions"], "minimum_completed_partitions"
        ),
    )


def _canonical_plan_payload(plan: Phase9Plan) -> dict[str, object]:
    return {
        "schema_version": plan.schema_version,
        "plan_revision": plan.plan_revision,
        "phase8_scope_revision": plan.phase8_scope_revision,
        "phase8_manifest_fingerprint": plan.phase8_manifest_fingerprint,
        "materialization": {
            "observed_on": plan.materialization.observed_on.isoformat(),
            "evidence_revision": plan.materialization.evidence_revision,
            "web_path": plan.materialization.web_path,
            "order_by": plan.materialization.order_by,
            "search_period_days": plan.materialization.search_period_days,
            "items_on_page": plan.materialization.items_on_page,
            "no_magic": plan.materialization.no_magic,
            "geography": {
                key: {"area_id": value.area_id, "work_formats": list(value.work_formats)}
                for key, value in sorted(plan.materialization.geography.items())
            },
            "control_professional_roles": {
                key: list(value)
                for key, value in sorted(
                    plan.materialization.control_professional_roles.items()
                )
            },
        },
        "representative": {
            "precision_lane_ids": sorted(plan.representative.precision_lane_ids),
            "control_professional_scope": sorted(
                plan.representative.control_professional_scope
            ),
            "max_page": plan.representative.max_page,
            "minimum_unique_ids": plan.representative.minimum_unique_ids,
            "minimum_completed_partitions": plan.representative.minimum_completed_partitions,
        },
    }


def _validate_raw_id_set(values: set[str]) -> None:
    if any(not _CANONICAL_POSITIVE_ID.fullmatch(value) for value in values):
        raise Phase9IntegrityError("Stored Phase 9 raw vacancy identity is not canonical.")


def _stable_unique(values: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if value not in seen:
            seen.add(value)
            result.append(value)
    return result


def _require_mapping(value: object, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or any(not isinstance(key, str) for key in value):
        raise Phase9InputError(f"{label} must be a JSON object with string keys.")
    return value


def _require_sequence(value: object, label: str) -> Sequence[object]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise Phase9InputError(f"{label} must be a JSON array.")
    return value


def _require_exact_keys(value: Mapping[str, Any], expected: set[str], label: str) -> None:
    actual = set(value)
    if actual != expected:
        missing = sorted(expected - actual)
        extra = sorted(actual - expected)
        raise Phase9InputError(f"{label} keys mismatch; missing={missing}, extra={extra}.")


def _require_id(value: object, label: str) -> str:
    if not isinstance(value, str) or not _SAFE_ID.fullmatch(value):
        raise Phase9InputError(f"{label} must be a short safe identifier.")
    return value


def _require_decimal_id(value: object, label: str) -> str:
    if not isinstance(value, str) or not _CANONICAL_POSITIVE_ID.fullmatch(value):
        raise Phase9InputError(f"{label} must be a canonical positive decimal ID.")
    return value


def _require_digest(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.startswith("sha256:") or len(value) != 71:
        raise Phase9InputError(f"{label} must be a sha256 digest.")
    try:
        int(value.removeprefix("sha256:"), 16)
    except ValueError as exc:
        raise Phase9InputError(f"{label} must be a sha256 digest.") from exc
    return value


def _require_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise Phase9InputError(f"{label} must be an integer.")
    return value


def _require_bool(value: object, label: str) -> bool:
    if not isinstance(value, bool):
        raise Phase9InputError(f"{label} must be boolean.")
    return value


def _require_text(value: object, label: str, *, max_chars: int) -> str:
    if not isinstance(value, str):
        raise Phase9InputError(f"{label} must be text.")
    text = value.strip()
    if not text or len(text) > max_chars:
        raise Phase9InputError(f"{label} must contain 1..{max_chars} characters.")
    return text


def _require_date(value: object, label: str) -> date:
    if not isinstance(value, str):
        raise Phase9InputError(f"{label} must be an ISO date.")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise Phase9InputError(f"{label} must be an ISO date.") from exc


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"Non-finite JSON constant is not allowed: {value}")


def _validate_new_output_path(path: Path) -> None:
    if path.is_symlink():
        raise Phase9InputError("Phase 9 output path must not be a symbolic link.")
    if path.exists():
        raise Phase9InputError("Refusing to overwrite an existing Phase 9 report.")


def _write_report(path: Path, report: Phase9SafeReport) -> None:
    _validate_new_output_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(report.as_dict(), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hh-phase9-corpus",
        description=(
            "Validate the Phase 9 representative plan or run the bounded user-local "
            "authenticated HH corpus."
        ),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    preflight = subparsers.add_parser("preflight")
    preflight.add_argument("--plan", required=True)
    preflight.add_argument("--phase8-manifest", required=True)

    run = subparsers.add_parser("run")
    source = run.add_mutually_exclusive_group()
    source.add_argument(
        "--input-file",
        help="POSIX 0600 file containing Copy-as-cURL, Cookie header, or Netscape cookie jar.",
    )
    source.add_argument(
        "--hidden-cookie-prompt",
        action="store_true",
        help="Read one-line Cookie header with terminal echo disabled.",
    )
    run.add_argument("--host", default="hh.ru")
    run.add_argument("--plan", required=True)
    run.add_argument("--phase8-manifest", required=True)
    run.add_argument("--run-id", required=True)
    run.add_argument("--store", required=True)
    run.add_argument("--output-json", required=True)
    run.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS)
    run.add_argument("--delay", type=float, default=DEFAULT_INTER_REQUEST_DELAY_SECONDS)
    run.add_argument("--live", action="store_true")
    run.add_argument("--ack-platform-risk", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        phase8_manifest = load_phase8_manifest(args.phase8_manifest)
        plan = load_plan(args.plan, phase8_manifest=phase8_manifest)
        if args.command == "preflight":
            summary = build_preflight_summary(plan, phase8_manifest=phase8_manifest)
            print(json.dumps(summary.as_dict(), ensure_ascii=False, sort_keys=True))
            return 0

        raw = _load_local_secret(
            input_file=args.input_file,
            hidden_cookie_prompt=args.hidden_cookie_prompt,
            stdin=sys.stdin,
        )
        material = parse_session_input(raw, default_host=args.host)
        policy = RuntimePolicy(
            execution_mode="local",
            live_hh_enabled=bool(args.live),
            platform_risk_acknowledged=bool(args.ack_platform_risk),
        )
        output_path = Path(args.output_json)
        _validate_new_output_path(output_path)
        report = run_representative_corpus(
            plan=plan,
            phase8_manifest=phase8_manifest,
            session_material=material,
            run_id=args.run_id,
            store=SQLiteRetrievalStore(Path(args.store)),
            policy=policy,
            timeout_seconds=args.timeout,
            inter_page_delay_seconds=args.delay,
        )
        _write_report(output_path, report)
        print(
            json.dumps(
                {"state": report.state.value, "output": str(output_path)},
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        return 0 if report.passed else 3
    except (SessionInputError, Phase1InputError, Phase9InputError, Phase9IntegrityError) as exc:
        print(f"PHASE9_ERROR: {exc}", file=sys.stderr)
        return 3
    except LiveNetworkDenied as exc:
        print(f"RUNTIME_BLOCKED: {exc}", file=sys.stderr)
        return 2
    except OSError:
        print("PHASE9_ERROR: local file operation failed safely.", file=sys.stderr)
        return 2
    except Exception:
        print("PHASE9_ERROR: representative corpus failed safely.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
