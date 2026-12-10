from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from urllib.parse import urlencode, urlunparse

from .bootstrap import SessionInputError, parse_session_input
from .contracts import FailureKind
from .phase1 import DEFAULT_TIMEOUT_SECONDS, Phase1InputError, _load_local_secret
from .phase3 import (
    DEFAULT_INTER_REQUEST_DELAY_SECONDS,
    DEFAULT_TRANSIENT_RETRIES,
    MAX_TRANSIENT_RETRIES,
    TransportACircuitBreaker,
)
from .phase5 import SQLiteRetrievalStore, StoreIntegrityError
from .phase6 import PartitionConvergenceRunner
from .phase8 import (
    Phase8InputError,
    Phase8ScopeManifest,
    assert_scope_transition,
    load_manifest,
    manifest_fingerprint,
)
from .phase9_cli import Phase9TransportAClient
from .phase11 import (
    DEFAULT_PHASE11_CONTRACT,
    Phase10ReadOnlyAuditStore,
    Phase11IntegrityError,
    Phase9ReadOnlyStore,
    reconstruct_control_sample,
)
from .phase11_miss_attribution import (
    AttributionClass,
    AttributionDecision,
    build_attribution_summary,
    collect_relevant_misses,
    load_local_attribution_state,
)
from .runtime import LiveNetworkDenied, RuntimePolicy


PHASE11_REMEDIATION_REVISION = "phase11-remediation-v1"
PHASE11_REMEDIATION_CANDIDATE_SCOPE_REVISION = "phase8-v2-remediation"
PHASE11_REMEDIATION_RUN_ID = "phase11-remediation-20260824-01"
PHASE11_REMEDIATION_RELEVANT_MISS_DIGEST = (
    "sha256:3185021e2554382261ea61587e59433df1f73e4e64f346442a4ee4f027cc4bf8"
)
PHASE11_REMEDIATION_RELEVANT_MISS_COUNT = 19
PHASE11_REMEDIATION_EXISTING_NOT_EXECUTED_COUNT = 16
PHASE11_REMEDIATION_EXISTING_EXECUTED_MISSED_COUNT = 1
PHASE11_REMEDIATION_NEW_LANE_REQUIRED_COUNT = 2
PHASE11_REMEDIATION_EXISTING_LANE_COUNTS = {
    "implementation-manager": 2,
    "it-project-manager": 1,
    "project-manager": 3,
    "ru-it-project-lead": 3,
    "ru-manager-projects": 4,
    "ru-project-lead": 2,
    "technical-project-manager": 2,
}
PHASE11_REMEDIATION_NEW_LANES = {
    "ru-project-administrator-delivery": ("delivery", "Администратор проектов"),
    "product-owner-1c-delivery": ("delivery", "Product Owner 1C"),
}
PHASE11_REMEDIATION_GEOGRAPHIES = (
    "moscow_accepted_formats",
    "russia_remote",
)
PHASE11_REMEDIATION_MAX_PAGE = 9
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class CoverageState(str, Enum):
    PASS = "PHASE11_REMEDIATION_COVERAGE_PASS"
    FAILED = "PHASE11_REMEDIATION_COVERAGE_FAILED"


@dataclass(frozen=True, slots=True)
class RemediationContract:
    revision: str = PHASE11_REMEDIATION_REVISION
    base_scope_revision: str = DEFAULT_PHASE11_CONTRACT.phase8_scope_revision
    base_manifest_fingerprint: str = DEFAULT_PHASE11_CONTRACT.phase8_manifest_fingerprint
    candidate_scope_revision: str = PHASE11_REMEDIATION_CANDIDATE_SCOPE_REVISION
    sample_digest: str = DEFAULT_PHASE11_CONTRACT.expected_sample_digest
    relevant_miss_digest: str = PHASE11_REMEDIATION_RELEVANT_MISS_DIGEST
    relevant_miss_count: int = PHASE11_REMEDIATION_RELEVANT_MISS_COUNT
    existing_not_executed_count: int = PHASE11_REMEDIATION_EXISTING_NOT_EXECUTED_COUNT
    existing_executed_but_missed_count: int = (
        PHASE11_REMEDIATION_EXISTING_EXECUTED_MISSED_COUNT
    )
    new_lane_required_count: int = PHASE11_REMEDIATION_NEW_LANE_REQUIRED_COUNT
    existing_lane_ids: tuple[str, ...] = tuple(PHASE11_REMEDIATION_EXISTING_LANE_COUNTS)
    new_lane_ids: tuple[str, ...] = tuple(PHASE11_REMEDIATION_NEW_LANES)
    geography_ids: tuple[str, ...] = PHASE11_REMEDIATION_GEOGRAPHIES
    max_page: int = PHASE11_REMEDIATION_MAX_PAGE


DEFAULT_REMEDIATION_CONTRACT = RemediationContract()


@dataclass(frozen=True, slots=True)
class CandidatePartition:
    lane_id: str
    geography_lane_id: str
    query_id: str
    partition_id: str
    base_url: str
    max_page: int


@dataclass(frozen=True, slots=True)
class CoverageReport:
    state: CoverageState
    confirmed_miss_count: int
    covered_count: int
    uncovered_count: int
    existing_lane_covered_count: int
    new_lane_covered_count: int

    @property
    def passed(self) -> bool:
        return self.state is CoverageState.PASS

    def as_dict(self) -> dict[str, object]:
        return {
            "state": self.state.value,
            "confirmed_miss_count": self.confirmed_miss_count,
            "covered_count": self.covered_count,
            "uncovered_count": self.uncovered_count,
            "existing_lane_covered_count": self.existing_lane_covered_count,
            "new_lane_covered_count": self.new_lane_covered_count,
        }


@dataclass(frozen=True, slots=True)
class RemediationPreflightReport:
    state: str
    remediation_revision: str
    base_manifest_fingerprint: str
    candidate_manifest_fingerprint: str
    sample_digest: str
    relevant_miss_digest: str
    confirmed_miss_count: int
    existing_lane_count: int
    new_lane_count: int
    scheduled_partition_count: int
    geography_lane_ids: tuple[str, ...]
    max_page: int

    def as_dict(self) -> dict[str, object]:
        return {
            "state": self.state,
            "remediation_revision": self.remediation_revision,
            "base_manifest_fingerprint": self.base_manifest_fingerprint,
            "candidate_manifest_fingerprint": self.candidate_manifest_fingerprint,
            "sample_digest": self.sample_digest,
            "relevant_miss_digest": self.relevant_miss_digest,
            "confirmed_miss_count": self.confirmed_miss_count,
            "existing_lane_count": self.existing_lane_count,
            "new_lane_count": self.new_lane_count,
            "scheduled_partition_count": self.scheduled_partition_count,
            "geography_lane_ids": list(self.geography_lane_ids),
            "max_page": self.max_page,
        }


@dataclass(frozen=True, slots=True)
class RemediationRunReport:
    state: str
    remediation_revision: str
    candidate_manifest_fingerprint: str
    sample_digest: str
    relevant_miss_digest: str
    confirmed_miss_count: int
    scheduled_partition_count: int
    attempted_partition_count: int
    completed_partition_count: int
    precision_unique_id_count: int
    covered_count: int
    uncovered_count: int
    existing_lane_covered_count: int
    new_lane_covered_count: int
    circuit_open: bool
    circuit_failure: str | None
    failure: str | None
    failure_reason: str | None

    @property
    def passed(self) -> bool:
        return self.state == "PHASE11_REMEDIATION_PASS"

    def as_dict(self) -> dict[str, object]:
        return {
            "state": self.state,
            "remediation_revision": self.remediation_revision,
            "candidate_manifest_fingerprint": self.candidate_manifest_fingerprint,
            "sample_digest": self.sample_digest,
            "relevant_miss_digest": self.relevant_miss_digest,
            "confirmed_miss_count": self.confirmed_miss_count,
            "scheduled_partition_count": self.scheduled_partition_count,
            "attempted_partition_count": self.attempted_partition_count,
            "completed_partition_count": self.completed_partition_count,
            "precision_unique_id_count": self.precision_unique_id_count,
            "covered_count": self.covered_count,
            "uncovered_count": self.uncovered_count,
            "existing_lane_covered_count": self.existing_lane_covered_count,
            "new_lane_covered_count": self.new_lane_covered_count,
            "circuit_open": self.circuit_open,
            "circuit_failure": self.circuit_failure,
            "failure": self.failure,
            "failure_reason": self.failure_reason,
        }


class Phase9RemediationReadOnlyStore(Phase9ReadOnlyStore):
    def control_geographies(
        self,
        *,
        run_id: str,
        vacancy_id: str,
    ) -> tuple[str, ...]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT DISTINCT partition_id
                FROM observations
                WHERE run_id = ?
                  AND vacancy_id = ?
                  AND query_id = ?
                ORDER BY partition_id
                """,
                (run_id, vacancy_id, DEFAULT_PHASE11_CONTRACT.control_query_ids[0]),
            ).fetchall()
        geographies = tuple(str(row["partition_id"]) for row in rows)
        if not geographies:
            raise Phase11IntegrityError(
                "Confirmed miss is absent from its accepted Phase 9 control observations."
            )
        if not set(geographies).issubset(set(DEFAULT_REMEDIATION_CONTRACT.geography_ids)):
            raise Phase11IntegrityError("Confirmed miss has an unexpected control geography.")
        return geographies


def validate_candidate_manifest(
    *,
    base: Phase8ScopeManifest,
    candidate: Phase8ScopeManifest,
    contract: RemediationContract = DEFAULT_REMEDIATION_CONTRACT,
) -> None:
    if base.scope_revision != contract.base_scope_revision:
        raise ValueError("frozen Phase 8 scope revision drifted")
    if manifest_fingerprint(base) != contract.base_manifest_fingerprint:
        raise ValueError("frozen Phase 8 manifest fingerprint drifted")
    if candidate.scope_revision != contract.candidate_scope_revision:
        raise ValueError("candidate Phase 8 scope revision drifted")
    assert_scope_transition(base, candidate)

    if candidate.control != base.control:
        raise ValueError("Phase 11 remediation must not change the frozen control design")
    if candidate.geography_lanes != base.geography_lanes:
        raise ValueError("Phase 11 remediation must not change geography semantics")
    if candidate.sorting != base.sorting:
        raise ValueError("Phase 11 remediation must preserve sorting")
    if candidate.max_page != base.max_page or candidate.max_page != contract.max_page:
        raise ValueError("Phase 11 remediation max_page must remain the accepted Phase 8 cap")
    if candidate.convergence_policy != base.convergence_policy:
        raise ValueError("Phase 11 remediation must preserve convergence policy")
    if candidate.control_only_stage != base.control_only_stage:
        raise ValueError("Phase 11 remediation must preserve raw control-only semantics")
    if candidate.control_ground_truth_destination != base.control_ground_truth_destination:
        raise ValueError("Phase 11 remediation must preserve ground-truth destination")

    base_lanes = {lane.lane_id: (lane.family, lane.search_text) for lane in base.precision_lanes}
    candidate_lanes = {
        lane.lane_id: (lane.family, lane.search_text) for lane in candidate.precision_lanes
    }
    if any(candidate_lanes.get(lane_id) != semantics for lane_id, semantics in base_lanes.items()):
        raise ValueError("existing Phase 8 precision lane semantics drifted")
    added = {key: value for key, value in candidate_lanes.items() if key not in base_lanes}
    if added != PHASE11_REMEDIATION_NEW_LANES:
        raise ValueError("candidate remediation must add exactly the two measured delivery lanes")


def build_precision_base_url(*, search_text: str, geography_lane_id: str) -> str:
    if not isinstance(search_text, str) or not search_text.strip() or len(search_text) > 200:
        raise ValueError("search_text must be a non-empty bounded string")
    if geography_lane_id == "moscow_accepted_formats":
        area_id = "1"
        work_formats = ("ON_SITE", "HYBRID", "REMOTE")
    elif geography_lane_id == "russia_remote":
        area_id = "113"
        work_formats = ("REMOTE",)
    else:
        raise ValueError("unknown remediation geography")

    pairs: list[tuple[str, str]] = [
        ("text", search_text),
        ("area", area_id),
    ]
    pairs.extend(("work_format", value) for value in work_formats)
    pairs.extend(
        [
            ("search_period", "30"),
            ("items_on_page", "50"),
            ("order_by", "publication_time"),
            ("no_magic", "true"),
        ]
    )
    return urlunparse(("https", "hh.ru", "/search/vacancy", "", urlencode(pairs), ""))


def build_schedule(
    *,
    decisions: Sequence[AttributionDecision],
    geographies_by_vacancy: Mapping[str, Sequence[str]],
    candidate_manifest: Phase8ScopeManifest,
    contract: RemediationContract = DEFAULT_REMEDIATION_CONTRACT,
) -> tuple[CandidatePartition, ...]:
    lane_by_id = {lane.lane_id: lane for lane in candidate_manifest.precision_lanes}
    pairs: set[tuple[str, str]] = set()
    for decision in decisions:
        geographies = tuple(geographies_by_vacancy.get(decision.vacancy_id, ()))
        if not geographies:
            raise ValueError("confirmed miss has no accepted control geography")
        if not set(geographies).issubset(set(contract.geography_ids)):
            raise ValueError("confirmed miss has an unsupported geography")
        if decision.attribution_class is AttributionClass.NEW_LANE_REQUIRED:
            lane_ids = contract.new_lane_ids
        else:
            if decision.lane_id is None or decision.lane_id not in contract.existing_lane_ids:
                raise ValueError("existing-lane attribution is outside measured remediation lanes")
            lane_ids = (decision.lane_id,)
        for lane_id in lane_ids:
            if lane_id not in lane_by_id:
                raise ValueError("remediation lane is absent from candidate manifest")
            for geography in geographies:
                pairs.add((lane_id, geography))

    result: list[CandidatePartition] = []
    for lane_id, geography in sorted(pairs):
        lane = lane_by_id[lane_id]
        result.append(
            CandidatePartition(
                lane_id=lane_id,
                geography_lane_id=geography,
                query_id=f"p11r-{lane_id}",
                partition_id=geography,
                base_url=build_precision_base_url(
                    search_text=lane.search_text,
                    geography_lane_id=geography,
                ),
                max_page=contract.max_page,
            )
        )
    return tuple(result)


def evaluate_coverage(
    *,
    decisions: Sequence[AttributionDecision],
    geographies_by_vacancy: Mapping[str, Sequence[str]],
    seen_ids_by_partition: Mapping[tuple[str, str], frozenset[str]],
    contract: RemediationContract = DEFAULT_REMEDIATION_CONTRACT,
) -> CoverageReport:
    seen_vacancies: set[str] = set()
    existing_covered = 0
    new_covered = 0
    for decision in decisions:
        if decision.vacancy_id in seen_vacancies:
            raise ValueError("duplicate remediation decision identity")
        seen_vacancies.add(decision.vacancy_id)
        geographies = tuple(geographies_by_vacancy.get(decision.vacancy_id, ()))
        if not geographies:
            raise ValueError("confirmed miss has no accepted control geography")
        if not set(geographies).issubset(set(contract.geography_ids)):
            raise ValueError("confirmed miss has an unsupported geography")

        if decision.attribution_class is AttributionClass.NEW_LANE_REQUIRED:
            lane_ids = contract.new_lane_ids
            covered = any(
                decision.vacancy_id in seen_ids_by_partition.get((lane_id, geography), frozenset())
                for lane_id in lane_ids
                for geography in geographies
            )
            if covered:
                new_covered += 1
        else:
            if decision.lane_id is None or decision.lane_id not in contract.existing_lane_ids:
                raise ValueError("existing-lane attribution is outside measured remediation lanes")
            covered = any(
                decision.vacancy_id
                in seen_ids_by_partition.get((decision.lane_id, geography), frozenset())
                for geography in geographies
            )
            if covered:
                existing_covered += 1

    covered_count = existing_covered + new_covered
    total = len(seen_vacancies)
    state = CoverageState.PASS if covered_count == total else CoverageState.FAILED
    return CoverageReport(
        state=state,
        confirmed_miss_count=total,
        covered_count=covered_count,
        uncovered_count=total - covered_count,
        existing_lane_covered_count=existing_covered,
        new_lane_covered_count=new_covered,
    )


def _prepare_context(
    *,
    phase9_store_path: str | Path,
    phase10_store_path: str | Path,
    base_manifest_path: str | Path,
    candidate_manifest_path: str | Path,
    attribution_state_path: str | Path,
) -> tuple[
    Phase9RemediationReadOnlyStore,
    Phase8ScopeManifest,
    Phase8ScopeManifest,
    tuple[AttributionDecision, ...],
    dict[str, tuple[str, ...]],
    tuple[CandidatePartition, ...],
]:
    base = load_manifest(base_manifest_path)
    candidate = load_manifest(candidate_manifest_path)
    validate_candidate_manifest(base=base, candidate=candidate)

    phase9_store = Phase9RemediationReadOnlyStore(phase9_store_path)
    selection = reconstruct_control_sample(
        seen_store=phase9_store,
        manifest=base,
        run_id=DEFAULT_PHASE11_CONTRACT.phase9_run_id,
    )
    phase10_store = Phase10ReadOnlyAuditStore(phase10_store_path)
    misses, sample_digest, relevant_miss_digest = collect_relevant_misses(
        selection=selection,
        phase10_store=phase10_store,
    )
    if sample_digest != DEFAULT_REMEDIATION_CONTRACT.sample_digest:
        raise Phase11IntegrityError("Frozen sample digest drifted before remediation.")
    if relevant_miss_digest != DEFAULT_REMEDIATION_CONTRACT.relevant_miss_digest:
        raise Phase11IntegrityError("Relevant-miss digest drifted before remediation.")
    if len(misses) != DEFAULT_REMEDIATION_CONTRACT.relevant_miss_count:
        raise Phase11IntegrityError("Relevant-miss count drifted before remediation.")

    attribution_state = load_local_attribution_state(attribution_state_path)
    attribution_summary = build_attribution_summary(
        state=attribution_state,
        misses=misses,
        manifest=base,
        sample_digest=sample_digest,
        relevant_miss_digest=relevant_miss_digest,
    )
    if not attribution_summary.complete:
        raise Phase11IntegrityError("Miss attribution is incomplete.")
    if attribution_summary.existing_lane_not_executed_count != (
        DEFAULT_REMEDIATION_CONTRACT.existing_not_executed_count
    ):
        raise Phase11IntegrityError("Existing-not-executed attribution count drifted.")
    if attribution_summary.existing_lane_executed_but_missed_count != (
        DEFAULT_REMEDIATION_CONTRACT.existing_executed_but_missed_count
    ):
        raise Phase11IntegrityError("Executed-but-missed attribution count drifted.")
    if attribution_summary.new_lane_required_count != (
        DEFAULT_REMEDIATION_CONTRACT.new_lane_required_count
    ):
        raise Phase11IntegrityError("New-lane attribution count drifted.")
    if attribution_summary.lane_counts != PHASE11_REMEDIATION_EXISTING_LANE_COUNTS:
        raise Phase11IntegrityError("Measured existing-lane attribution counts drifted.")

    miss_by_id = {miss.vacancy_id: miss for miss in misses}
    decisions = tuple(attribution_state.decisions)
    if {decision.vacancy_id for decision in decisions} != set(miss_by_id):
        raise Phase11IntegrityError("Attribution decisions no longer match confirmed misses.")

    geographies = {
        decision.vacancy_id: phase9_store.control_geographies(
            run_id=DEFAULT_PHASE11_CONTRACT.phase9_run_id,
            vacancy_id=decision.vacancy_id,
        )
        for decision in decisions
    }
    schedule = build_schedule(
        decisions=decisions,
        geographies_by_vacancy=geographies,
        candidate_manifest=candidate,
    )
    return phase9_store, base, candidate, decisions, geographies, schedule


def build_preflight_report(
    *,
    phase9_store_path: str | Path,
    phase10_store_path: str | Path,
    base_manifest_path: str | Path,
    candidate_manifest_path: str | Path,
    attribution_state_path: str | Path,
) -> RemediationPreflightReport:
    _, base, candidate, decisions, geographies, schedule = _prepare_context(
        phase9_store_path=phase9_store_path,
        phase10_store_path=phase10_store_path,
        base_manifest_path=base_manifest_path,
        candidate_manifest_path=candidate_manifest_path,
        attribution_state_path=attribution_state_path,
    )
    used_geographies = tuple(
        sorted({geo for values in geographies.values() for geo in values})
    )
    return RemediationPreflightReport(
        state="PHASE11_REMEDIATION_PREFLIGHT_PASS",
        remediation_revision=DEFAULT_REMEDIATION_CONTRACT.revision,
        base_manifest_fingerprint=manifest_fingerprint(base),
        candidate_manifest_fingerprint=manifest_fingerprint(candidate),
        sample_digest=DEFAULT_REMEDIATION_CONTRACT.sample_digest,
        relevant_miss_digest=DEFAULT_REMEDIATION_CONTRACT.relevant_miss_digest,
        confirmed_miss_count=len(decisions),
        existing_lane_count=len(DEFAULT_REMEDIATION_CONTRACT.existing_lane_ids),
        new_lane_count=len(DEFAULT_REMEDIATION_CONTRACT.new_lane_ids),
        scheduled_partition_count=len(schedule),
        geography_lane_ids=used_geographies,
        max_page=DEFAULT_REMEDIATION_CONTRACT.max_page,
    )


def run_remediation(
    *,
    phase9_store_path: str | Path,
    phase10_store_path: str | Path,
    base_manifest_path: str | Path,
    candidate_manifest_path: str | Path,
    attribution_state_path: str | Path,
    output_store_path: str | Path,
    session_material,
    run_id: str,
    policy: RuntimePolicy,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    inter_page_delay_seconds: float = DEFAULT_INTER_REQUEST_DELAY_SECONDS,
    transient_retries: int = DEFAULT_TRANSIENT_RETRIES,
) -> RemediationRunReport:
    _require_safe_id(run_id, "run_id")
    _, _, candidate, decisions, geographies, schedule = _prepare_context(
        phase9_store_path=phase9_store_path,
        phase10_store_path=phase10_store_path,
        base_manifest_path=base_manifest_path,
        candidate_manifest_path=candidate_manifest_path,
        attribution_state_path=attribution_state_path,
    )
    store_path = _validate_runtime_store_path(output_store_path)
    store = SQLiteRetrievalStore(store_path)
    circuit = TransportACircuitBreaker()
    client = Phase9TransportAClient(
        session_material,
        policy=policy,
        timeout_seconds=timeout_seconds,
        retry_delay_seconds=inter_page_delay_seconds,
        transient_retries=transient_retries,
        circuit=circuit,
    )

    attempted = 0
    completed = 0
    stop_failure: str | None = None
    stop_reason: str | None = None
    for index, partition in enumerate(schedule, start=1):
        if circuit.is_open:
            stop_failure = FailureKind.CIRCUIT_OPEN.value
            stop_reason = "SHARED_CIRCUIT_OPEN"
            break
        print(
            "PHASE11_REMEDIATION_PROGRESS "
            f"partition={index}/{len(schedule)} lane={partition.lane_id} "
            f"geography={partition.geography_lane_id}",
            file=sys.stderr,
        )
        attempted += 1
        runner = PartitionConvergenceRunner(
            fetcher=client,
            store=store,
            inter_page_delay_seconds=inter_page_delay_seconds,
        )
        result = runner.run(
            run_id=run_id,
            scope_revision=DEFAULT_REMEDIATION_CONTRACT.revision,
            query_id=partition.query_id,
            partition_id=partition.partition_id,
            base_url=partition.base_url,
            sorting=candidate.sorting,
            max_page=partition.max_page,
        )
        if not result.complete:
            stop_failure = result.failure.value if result.failure is not None else "INCOMPLETE"
            stop_reason = result.reason.value
            break
        completed += 1

    seen_ids_by_partition: dict[tuple[str, str], frozenset[str]] = {}
    precision_union: set[str] = set()
    for partition in schedule:
        ids = frozenset(
            store.seen_ids(
                run_id=run_id,
                query_id=partition.query_id,
                partition_id=partition.partition_id,
            )
        )
        seen_ids_by_partition[(partition.lane_id, partition.geography_lane_id)] = ids
        precision_union.update(ids)

    coverage = evaluate_coverage(
        decisions=decisions,
        geographies_by_vacancy=geographies,
        seen_ids_by_partition=seen_ids_by_partition,
    )
    if stop_failure is not None:
        state = "PHASE11_REMEDIATION_RUN_STOPPED"
    elif coverage.passed and completed == len(schedule):
        state = "PHASE11_REMEDIATION_PASS"
    else:
        state = "PHASE11_REMEDIATION_COVERAGE_FAILED"

    return RemediationRunReport(
        state=state,
        remediation_revision=DEFAULT_REMEDIATION_CONTRACT.revision,
        candidate_manifest_fingerprint=manifest_fingerprint(candidate),
        sample_digest=DEFAULT_REMEDIATION_CONTRACT.sample_digest,
        relevant_miss_digest=DEFAULT_REMEDIATION_CONTRACT.relevant_miss_digest,
        confirmed_miss_count=coverage.confirmed_miss_count,
        scheduled_partition_count=len(schedule),
        attempted_partition_count=attempted,
        completed_partition_count=completed,
        precision_unique_id_count=len(precision_union),
        covered_count=coverage.covered_count,
        uncovered_count=coverage.uncovered_count,
        existing_lane_covered_count=coverage.existing_lane_covered_count,
        new_lane_covered_count=coverage.new_lane_covered_count,
        circuit_open=circuit.is_open,
        circuit_failure=circuit.failure.value if circuit.failure is not None else None,
        failure=stop_failure,
        failure_reason=stop_reason,
    )


def _validate_runtime_store_path(path: str | Path) -> Path:
    output = Path(path)
    if ".." in output.parts:
        raise ValueError("remediation store must not escape .runtime")
    runtime_positions = [index for index, part in enumerate(output.parts) if part == ".runtime"]
    if len(runtime_positions) != 1:
        raise ValueError("remediation store must live under exactly one .runtime directory")
    runtime_index = runtime_positions[0]
    runtime_root = Path(*output.parts[: runtime_index + 1])
    if runtime_root.is_symlink():
        raise ValueError("remediation .runtime must not be a symbolic link")
    current = runtime_root
    for part in output.parts[runtime_index + 1 : -1]:
        current = current / part
        if current.is_symlink():
            raise ValueError("remediation store path must not traverse a symbolic link")
    try:
        output.resolve(strict=False).relative_to(runtime_root.resolve(strict=False))
    except ValueError as exc:
        raise ValueError("remediation store must not escape .runtime") from exc
    if output.is_symlink():
        raise ValueError("remediation store must not be a symbolic link")
    if output.exists() and not output.is_file():
        raise ValueError("remediation store path must be a regular file")
    return output


def _require_safe_id(value: str, name: str) -> None:
    if not isinstance(value, str) or not _SAFE_ID.fullmatch(value):
        raise ValueError(f"invalid {name}")


def _write_safe_json(path: str | Path, payload: Mapping[str, object]) -> None:
    output = Path(path)
    if output.is_symlink():
        raise ValueError("safe remediation report must not be a symbolic link")
    if output.exists():
        raise ValueError("refusing to overwrite existing safe remediation report")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(dict(payload), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _add_common_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--phase9-store", required=True)
    parser.add_argument("--phase10-store", required=True)
    parser.add_argument("--phase8-manifest", required=True)
    parser.add_argument(
        "--candidate-manifest",
        default="config/phase8_scope_v2_remediation.json",
    )
    parser.add_argument(
        "--attribution-state",
        default=".runtime/phase11-miss-attribution-local.json",
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hh-phase11-remediate",
        description="User-local Phase 11 precision-matrix remediation and confirmed-miss coverage.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    preflight = sub.add_parser("preflight", help="Validate measured remediation scope without network.")
    _add_common_arguments(preflight)

    run = sub.add_parser("run", help="Rerun only affected precision partitions user-locally.")
    _add_common_arguments(run)
    run.add_argument("--store", required=True)
    run.add_argument("--run-id", default=PHASE11_REMEDIATION_RUN_ID)
    source = run.add_mutually_exclusive_group()
    source.add_argument("--input-file")
    source.add_argument("--hidden-cookie-prompt", action="store_true")
    run.add_argument("--host", default="hh.ru")
    run.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS)
    run.add_argument("--delay", type=float, default=DEFAULT_INTER_REQUEST_DELAY_SECONDS)
    run.add_argument(
        "--transient-retries",
        type=int,
        choices=range(MAX_TRANSIENT_RETRIES + 1),
        default=DEFAULT_TRANSIENT_RETRIES,
    )
    run.add_argument("--live", action="store_true")
    run.add_argument("--ack-platform-risk", action="store_true")
    run.add_argument("--output-json")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        common = {
            "phase9_store_path": args.phase9_store,
            "phase10_store_path": args.phase10_store,
            "base_manifest_path": args.phase8_manifest,
            "candidate_manifest_path": args.candidate_manifest,
            "attribution_state_path": args.attribution_state,
        }
        if args.command == "preflight":
            report = build_preflight_report(**common)
            print(json.dumps(report.as_dict(), ensure_ascii=False, sort_keys=True))
            return 0

        if args.input_file is None and not args.hidden_cookie_prompt:
            raise ValueError("live remediation requires --hidden-cookie-prompt or restricted input file")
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
        report = run_remediation(
            **common,
            output_store_path=args.store,
            session_material=material,
            run_id=args.run_id,
            policy=policy,
            timeout_seconds=args.timeout,
            inter_page_delay_seconds=args.delay,
            transient_retries=args.transient_retries,
        )
        payload = report.as_dict()
        if args.output_json:
            _write_safe_json(args.output_json, payload)
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return 0 if report.passed else 3
    except (
        ValueError,
        Phase1InputError,
        Phase8InputError,
        SessionInputError,
        StoreIntegrityError,
    ) as exc:
        print(f"PHASE11_REMEDIATION_INPUT_ERROR: {exc}", file=sys.stderr)
        return 2
    except (Phase11IntegrityError, LiveNetworkDenied) as exc:
        print(f"PHASE11_REMEDIATION_INTEGRITY_ERROR: {exc}", file=sys.stderr)
        return 3
    except OSError:
        print("PHASE11_REMEDIATION_ERROR: local file operation failed safely.", file=sys.stderr)
        return 2
    except Exception:
        print("PHASE11_REMEDIATION_ERROR: remediation failed safely.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
