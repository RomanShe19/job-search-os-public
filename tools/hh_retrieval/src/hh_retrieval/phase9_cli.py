from __future__ import annotations

import re
import sys
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request

from . import phase9 as _phase9
from .bootstrap import SessionMaterial
from .contracts import FailureKind, PageCompletion, PartitionCompletion, SearchRequest
from .phase3 import (
    TRANSIENT_HTTP_STATUSES,
    TransportAClient,
    TransportAFetchOutcome,
    _classify_http_error,
    _classify_response,
    _failed_page,
    _read_bounded_utf8,
    _validate_search_request,
)
from .phase5 import SQLiteRetrievalStore
from .phase6 import PartitionConvergenceResult
from .phase8 import Phase8ScopeManifest, select_control_only_sample
from .runtime import RuntimePolicy

PHASE9_V2_PLAN_REVISION = "phase9-v2"
PHASE9_V2_EVIDENCE_REVISION = "hh-current-surface-20260822-v1"
PHASE9_V2_EVIDENCE_DATE = date(2026, 8, 22)
PHASE9_HEALTH_FAILURE_THRESHOLD = 2
PHASE9_HEALTH_CIRCUIT_REASON = "REPEATED_TRANSPORT_OR_PARSE_FAILURES"
_HEALTH_FAILURES = frozenset(
    {FailureKind.TRANSPORT_HTTP_FAILED, FailureKind.PARSE_DRIFT}
)
_SAFE_DIAGNOSTIC = re.compile(r"^[a-z0-9_]{1,80}$")
_ORIGINAL_VALIDATE_PLAN = _phase9.validate_plan


@dataclass(frozen=True, slots=True)
class Phase9FetchTrace:
    stage: str
    page_index: int
    attempts: int
    failure: FailureKind | None
    diagnostic_reason: str | None


@dataclass(frozen=True, slots=True)
class Phase9PartitionSummaryV2:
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
    failed_stage: str | None
    failed_page_index: int | None
    attempts: int | None
    diagnostic_reason: str | None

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
            "failed_stage": self.failed_stage,
            "failed_page_index": self.failed_page_index,
            "attempts": self.attempts,
            "diagnostic_reason": self.diagnostic_reason,
        }


@dataclass(frozen=True, slots=True)
class Phase9SafeReportV2:
    state: _phase9.Phase9State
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
    health_circuit_open: bool
    health_circuit_reason: str | None
    health_failure_streak: int
    acceptance_failures: tuple[str, ...]
    partitions: tuple[Phase9PartitionSummaryV2, ...]

    @property
    def passed(self) -> bool:
        return self.state is _phase9.Phase9State.PASS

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
            "health_circuit_open": self.health_circuit_open,
            "health_circuit_reason": self.health_circuit_reason,
            "health_failure_streak": self.health_failure_streak,
            "acceptance_failures": list(self.acceptance_failures),
            "partitions": [partition.as_dict() for partition in self.partitions],
        }


class Phase9HealthCircuit:
    """Stop after repeated transport/parser failures without changing acceptance."""

    def __init__(self, *, threshold: int = PHASE9_HEALTH_FAILURE_THRESHOLD) -> None:
        if (
            isinstance(threshold, bool)
            or not isinstance(threshold, int)
            or not 1 <= threshold <= 8
        ):
            raise ValueError("Phase 9 health threshold must be an integer in 1..8.")
        self._threshold = threshold
        self._failure_streak = 0
        self._reason: str | None = None

    @property
    def is_open(self) -> bool:
        return self._reason is not None

    @property
    def reason(self) -> str | None:
        return self._reason

    @property
    def failure_streak(self) -> int:
        return self._failure_streak

    def observe(self, failure: FailureKind | None) -> None:
        if self.is_open:
            return
        if failure in _HEALTH_FAILURES:
            self._failure_streak += 1
        else:
            self._failure_streak = 0
        if self._failure_streak >= self._threshold:
            self._reason = PHASE9_HEALTH_CIRCUIT_REASON


class Phase9TransportAClient(TransportAClient):
    """Phase 9 transport with bounded, allowlisted response diagnostics."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._safe_diagnostics: dict[tuple[str, str, int], str] = {}

    def safe_diagnostic_for(self, request: SearchRequest) -> str | None:
        return self._safe_diagnostics.get(_request_key(request))

    def _remember(self, request: SearchRequest, reason: object) -> None:
        self._safe_diagnostics[_request_key(request)] = _sanitize_diagnostic(reason)

    def fetch(self, request: SearchRequest) -> TransportAFetchOutcome:
        _validate_search_request(request, expected_host=self._host)
        if self._circuit.is_open:
            self._remember(request, "shared_circuit_open")
            return TransportAFetchOutcome(
                _failed_page(request, FailureKind.CIRCUIT_OPEN), 0
            )

        max_attempts = self._transient_retries + 1
        for attempt in range(1, max_attempts + 1):
            http_request = Request(request.url, headers=dict(self._headers), method="GET")
            try:
                response = self._opener.open(http_request, timeout=self._timeout)
            except HTTPError as exc:
                try:
                    status = int(exc.code)
                    if status in TRANSIENT_HTTP_STATUSES and attempt < max_attempts:
                        self._sleeper(self._retry_delay)
                        continue
                    try:
                        page = _classify_http_error(
                            exc,
                            request=request,
                            expected_host=self._host,
                        )
                    except TimeoutError:
                        if attempt < max_attempts:
                            self._sleeper(self._retry_delay)
                            continue
                        page = _failed_page(request, FailureKind.TRANSPORT_HTTP_FAILED)
                        self._remember(request, "http_error_body_read_timeout")
                    except OSError:
                        if attempt < max_attempts:
                            self._sleeper(self._retry_delay)
                            continue
                        page = _failed_page(request, FailureKind.TRANSPORT_HTTP_FAILED)
                        self._remember(request, "http_error_body_read_oserror")
                    else:
                        self._remember(
                            request,
                            _diagnostic_for_failure(page.failure, status=status),
                        )
                finally:
                    _close_response_quietly(exc)
                self._circuit.observe(page.failure)
                return TransportAFetchOutcome(page, attempt)
            except TimeoutError:
                if attempt < max_attempts:
                    self._sleeper(self._retry_delay)
                    continue
                self._remember(request, "transport_open_timeout")
                return TransportAFetchOutcome(
                    _failed_page(request, FailureKind.TRANSPORT_HTTP_FAILED), attempt
                )
            except URLError:
                if attempt < max_attempts:
                    self._sleeper(self._retry_delay)
                    continue
                self._remember(request, "transport_open_urlerror")
                return TransportAFetchOutcome(
                    _failed_page(request, FailureKind.TRANSPORT_HTTP_FAILED), attempt
                )
            except OSError:
                if attempt < max_attempts:
                    self._sleeper(self._retry_delay)
                    continue
                self._remember(request, "transport_open_oserror")
                return TransportAFetchOutcome(
                    _failed_page(request, FailureKind.TRANSPORT_HTTP_FAILED), attempt
                )

            try:
                try:
                    status = int(response.status)
                    final_url = str(response.geturl())
                    body, body_failure = _read_bounded_utf8(response)
                except TimeoutError:
                    if attempt < max_attempts:
                        self._sleeper(self._retry_delay)
                        continue
                    self._remember(request, "transport_read_timeout")
                    return TransportAFetchOutcome(
                        _failed_page(request, FailureKind.TRANSPORT_HTTP_FAILED), attempt
                    )
                except OSError:
                    if attempt < max_attempts:
                        self._sleeper(self._retry_delay)
                        continue
                    self._remember(request, "transport_read_oserror")
                    return TransportAFetchOutcome(
                        _failed_page(request, FailureKind.TRANSPORT_HTTP_FAILED), attempt
                    )
            finally:
                _close_response_quietly(response)

            if body_failure is not None:
                page = _failed_page(request, body_failure)
                self._remember(request, f"response_body_{body_failure.value.lower()}")
                self._circuit.observe(page.failure)
                return TransportAFetchOutcome(page, attempt)

            if status in TRANSIENT_HTTP_STATUSES and attempt < max_attempts:
                self._sleeper(self._retry_delay)
                continue

            page = _classify_response(
                request=request,
                status_code=status,
                body=body or "",
                final_url=final_url,
                expected_host=self._host,
            )
            if page.failure is not None:
                self._remember(
                    request,
                    _diagnostic_for_failure(page.failure, status=status),
                )
            self._circuit.observe(page.failure)
            return TransportAFetchOutcome(page, attempt)

        raise AssertionError("bounded attempt loop exhausted without returning")


class _InstrumentedFetcher:
    def __init__(
        self,
        inner: object,
        *,
        partition: _phase9.MaterializedPartition,
        ordinal: int,
        total: int,
        max_page: int,
        initial_stage: str,
        progress: Callable[[str], None],
    ) -> None:
        self._inner = inner
        self._partition = partition
        self._ordinal = ordinal
        self._total = total
        self._max_page = max_page
        self._stage = initial_stage
        self._progress = progress
        self.traces: list[Phase9FetchTrace] = []

    def fetch(self, request: SearchRequest) -> TransportAFetchOutcome:
        stage = self._stage
        self._progress(
            "PHASE9_PROGRESS "
            f"partition={self._ordinal}/{self._total} "
            f"kind={self._partition.kind} semantic={self._partition.semantic_id} "
            f"geography={self._partition.partition_id} stage={stage} "
            f"page={request.page_index}"
        )
        outcome = self._inner.fetch(request)  # type: ignore[attr-defined]
        diagnostic_getter = getattr(self._inner, "safe_diagnostic_for", None)
        raw_diagnostic = (
            diagnostic_getter(request) if callable(diagnostic_getter) else None
        )
        diagnostic: str | None = None
        if raw_diagnostic is not None:
            diagnostic = _sanitize_diagnostic(raw_diagnostic)
        elif outcome.page.failure is not None:
            diagnostic = _sanitize_diagnostic(
                _diagnostic_for_failure(outcome.page.failure)
            )
        self.traces.append(
            Phase9FetchTrace(
                stage=stage,
                page_index=request.page_index,
                attempts=outcome.attempts,
                failure=outcome.page.failure,
                diagnostic_reason=diagnostic,
            )
        )
        if outcome.page.failure is not None:
            self._progress(
                "PHASE9_PROGRESS "
                f"partition={self._ordinal}/{self._total} stage={stage} "
                f"page={request.page_index} failure={outcome.page.failure.value} "
                f"attempts={outcome.attempts}"
            )
        elif (
            outcome.page.completion is PageCompletion.OK
            and request.page_index == self._max_page
        ):
            self._stage = _next_stage(stage)
        return outcome


def validate_plan_v2(
    plan: _phase9.Phase9Plan, *, phase8_manifest: Phase8ScopeManifest
) -> None:
    with _patched_evidence_constants():
        _ORIGINAL_VALIDATE_PLAN(plan, phase8_manifest=phase8_manifest)
    if plan.plan_revision != PHASE9_V2_PLAN_REVISION:
        raise _phase9.Phase9InputError(
            "Phase 9 v2 live runner requires plan_revision=phase9-v2."
        )


def load_plan_v2(
    path: str | Path, *, phase8_manifest: Phase8ScopeManifest
) -> _phase9.Phase9Plan:
    original_validate = _phase9.validate_plan
    with _patched_evidence_constants():
        _phase9.validate_plan = validate_plan_v2
        try:
            return _phase9.load_plan(path, phase8_manifest=phase8_manifest)
        finally:
            _phase9.validate_plan = original_validate


def run_representative_corpus_v2(
    *,
    plan: _phase9.Phase9Plan,
    phase8_manifest: Phase8ScopeManifest,
    session_material: SessionMaterial,
    run_id: str,
    store: SQLiteRetrievalStore,
    policy: RuntimePolicy,
    timeout_seconds: float = _phase9.DEFAULT_TIMEOUT_SECONDS,
    inter_page_delay_seconds: float = _phase9.DEFAULT_INTER_REQUEST_DELAY_SECONDS,
    current_date: date | None = None,
    progress: Callable[[str], None] | None = None,
) -> Phase9SafeReportV2:
    validate_plan_v2(plan, phase8_manifest=phase8_manifest)
    _phase9._require_id(run_id, "run_id")
    _phase9._validate_live_evidence_freshness(
        plan, current_date=current_date or date.today()
    )
    with _patched_evidence_constants():
        partitions = _phase9.materialize_partitions(
            plan, phase8_manifest=phase8_manifest
        )
    fingerprint = _phase9.plan_fingerprint(plan)
    shared_circuit = _phase9.TransportACircuitBreaker()
    health_circuit = Phase9HealthCircuit()
    client = Phase9TransportAClient(
        session_material,
        policy=policy,
        timeout_seconds=timeout_seconds,
        retry_delay_seconds=inter_page_delay_seconds,
        circuit=shared_circuit,
    )
    emit = progress or _stderr_progress
    emit(
        "PHASE9_PROGRESS "
        f"start partitions={len(partitions)} max_page={plan.representative.max_page} "
        f"health_threshold={PHASE9_HEALTH_FAILURE_THRESHOLD}"
    )

    results: list[tuple[_phase9.MaterializedPartition, PartitionConvergenceResult]] = []
    traced_results: list[
        tuple[
            _phase9.MaterializedPartition,
            PartitionConvergenceResult,
            tuple[Phase9FetchTrace, ...],
        ]
    ] = []
    precision_ids: set[str] = set()
    control_ids: set[str] = set()
    geography_ids: dict[str, set[str]] = {
        geography_id: set() for geography_id in _phase9.PHASE9_REQUIRED_GEOGRAPHIES
    }
    per_precision_lane_ids: dict[str, set[str]] = {
        lane_id: set() for lane_id in plan.representative.precision_lane_ids
    }
    per_control_geography_ids: dict[str, set[str]] = {
        geography_id: set() for geography_id in _phase9.PHASE9_REQUIRED_GEOGRAPHIES
    }

    for ordinal, partition in enumerate(partitions, start=1):
        if shared_circuit.is_open or health_circuit.is_open:
            break
        checkpoint = store.load_checkpoint(
            run_id=run_id,
            query_id=partition.query_id,
            partition_id=partition.partition_id,
        )
        initial_stage = (
            "verification_a"
            if checkpoint is not None
            and checkpoint.last_completed_page >= partition.max_page
            else "traversal"
        )
        instrumented = _InstrumentedFetcher(
            client,
            partition=partition,
            ordinal=ordinal,
            total=len(partitions),
            max_page=partition.max_page,
            initial_stage=initial_stage,
            progress=emit,
        )
        runner = _phase9.PartitionConvergenceRunner(
            fetcher=instrumented,
            store=store,
            inter_page_delay_seconds=inter_page_delay_seconds,
        )
        result = runner.run(
            run_id=run_id,
            scope_revision=plan.plan_revision,
            query_id=partition.query_id,
            partition_id=partition.partition_id,
            base_url=partition.base_url,
            sorting=_phase9.PHASE9_SORTING,
            max_page=partition.max_page,
        )
        results.append((partition, result))
        traced_results.append((partition, result, tuple(instrumented.traces)))
        ids = set(
            store.seen_ids(
                run_id=run_id,
                query_id=partition.query_id,
                partition_id=partition.partition_id,
            )
        )
        _phase9._validate_raw_id_set(ids)
        geography_ids[partition.partition_id].update(ids)
        if partition.kind == "precision":
            precision_ids.update(ids)
            per_precision_lane_ids[partition.semantic_id].update(ids)
        else:
            control_ids.update(ids)
            per_control_geography_ids[partition.partition_id].update(ids)

        health_circuit.observe(result.failure)
        emit(
            "PHASE9_PROGRESS "
            f"partition={ordinal}/{len(partitions)} result={result.completion.value} "
            f"failure={result.failure.value if result.failure else 'NONE'}"
        )
        if health_circuit.is_open:
            emit(
                "PHASE9_PROGRESS "
                f"health_circuit=open reason={health_circuit.reason} "
                f"failure_streak={health_circuit.failure_streak}"
            )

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
    failures = _phase9._acceptance_failures(
        plan=plan,
        scheduled=partitions,
        results=results,
        circuit=shared_circuit,
        corpus_ids=corpus_ids,
        control_only_count=control_selection.control_only_count,
        completed_partition_count=completed,
        per_precision_lane_ids=per_precision_lane_ids,
        per_control_geography_ids=per_control_geography_ids,
        geography_ids=geography_ids,
    )
    if health_circuit.is_open:
        failures = _phase9._stable_unique(["HEALTH_CIRCUIT_OPEN", *failures])

    report = Phase9SafeReportV2(
        state=_phase9.Phase9State.PASS if not failures else _phase9.Phase9State.FAILED,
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
        circuit_open=shared_circuit.is_open,
        circuit_failure=(
            shared_circuit.failure.value if shared_circuit.failure else None
        ),
        health_circuit_open=health_circuit.is_open,
        health_circuit_reason=health_circuit.reason,
        health_failure_streak=health_circuit.failure_streak,
        acceptance_failures=tuple(failures),
        partitions=tuple(
            _partition_summary_v2(partition, result, traces)
            for partition, result, traces in traced_results
        ),
    )
    emit(
        "PHASE9_PROGRESS "
        f"finish state={report.state.value} attempted={report.attempted_partition_count}/"
        f"{report.scheduled_partition_count}"
    )
    return report


def _partition_summary_v2(
    partition: _phase9.MaterializedPartition,
    result: PartitionConvergenceResult,
    traces: tuple[Phase9FetchTrace, ...],
) -> Phase9PartitionSummaryV2:
    base = _phase9._partition_summary(partition, result)
    failed_trace = next(
        (trace for trace in reversed(traces) if trace.failure is not None), None
    )
    failed_stage: str | None = None
    failed_page_index: int | None = None
    attempts: int | None = None
    diagnostic_reason: str | None = None
    if failed_trace is not None:
        failed_stage = failed_trace.stage
        failed_page_index = failed_trace.page_index
        attempts = failed_trace.attempts
        diagnostic_reason = _sanitize_diagnostic(failed_trace.diagnostic_reason)
    elif result.failure is FailureKind.CONVERGENCE_FAILED:
        failed_stage = "convergence"
        diagnostic_reason = "convergence_validation_failed"
    elif result.failure is not None:
        diagnostic_reason = _sanitize_diagnostic(
            _diagnostic_for_failure(result.failure)
        )

    return Phase9PartitionSummaryV2(
        kind=base.kind,
        semantic_id=base.semantic_id,
        partition_id=base.partition_id,
        completion=base.completion,
        failure=base.failure,
        reason=base.reason,
        raw_card_count=base.raw_card_count,
        unique_id_count=base.unique_id_count,
        terminal_empty_page=base.terminal_empty_page,
        query_fingerprint=base.query_fingerprint,
        convergence_fingerprint=base.convergence_fingerprint,
        failed_stage=failed_stage,
        failed_page_index=failed_page_index,
        attempts=attempts,
        diagnostic_reason=diagnostic_reason,
    )


def _diagnostic_for_failure(
    failure: FailureKind | None, *, status: int | None = None
) -> str:
    if failure is None:
        return "page_ok"
    if failure is FailureKind.PARSE_DRIFT:
        return "search_schema_parse_drift"
    if failure is FailureKind.TRANSPORT_HTTP_FAILED:
        return f"http_status_{status}" if status is not None else "bounded_transport_failed"
    if failure is FailureKind.SESSION_CHALLENGED:
        return "session_challenged"
    if failure is FailureKind.SESSION_EXPIRED:
        return "session_expired"
    if failure is FailureKind.SESSION_INVALID:
        return "session_invalid"
    if failure is FailureKind.RATE_LIMITED:
        return "rate_limited"
    if failure is FailureKind.CIRCUIT_OPEN:
        return "shared_circuit_open"
    if failure is FailureKind.CONVERGENCE_FAILED:
        return "convergence_validation_failed"
    return "diagnostic_unclassified"


def _sanitize_diagnostic(value: object) -> str:
    if isinstance(value, str) and _SAFE_DIAGNOSTIC.fullmatch(value):
        return value
    return "diagnostic_unclassified"


def _request_key(request: SearchRequest) -> tuple[str, str, int]:
    return request.query_id, request.partition_id, request.page_index


def _next_stage(stage: str) -> str:
    if stage == "traversal":
        return "verification_a"
    if stage == "verification_a":
        return "verification_b"
    return "verification_complete"


def _stderr_progress(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def _close_response_quietly(response: object) -> None:
    try:
        close = getattr(response, "close")
        close()
    except OSError:
        return


@contextmanager
def _patched_evidence_constants():
    original_revision = _phase9.PHASE9_EVIDENCE_REVISION
    original_date = _phase9.PHASE9_EVIDENCE_DATE
    _phase9.PHASE9_EVIDENCE_REVISION = PHASE9_V2_EVIDENCE_REVISION
    _phase9.PHASE9_EVIDENCE_DATE = PHASE9_V2_EVIDENCE_DATE
    try:
        yield
    finally:
        _phase9.PHASE9_EVIDENCE_REVISION = original_revision
        _phase9.PHASE9_EVIDENCE_DATE = original_date


def main(argv: list[str] | None = None) -> int:
    """Run Phase 9 v2 while restoring the immutable base module afterward."""
    original_transport = _phase9.TransportAClient
    original_runner = _phase9.run_representative_corpus
    original_validate = _phase9.validate_plan
    with _patched_evidence_constants():
        _phase9.TransportAClient = Phase9TransportAClient
        _phase9.run_representative_corpus = run_representative_corpus_v2
        _phase9.validate_plan = validate_plan_v2
        try:
            return _phase9.main(argv)
        finally:
            _phase9.TransportAClient = original_transport
            _phase9.run_representative_corpus = original_runner
            _phase9.validate_plan = original_validate


if __name__ == "__main__":
    raise SystemExit(main())
